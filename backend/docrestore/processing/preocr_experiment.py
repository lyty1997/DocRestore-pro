# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""文档画布和导航候选的像素与版面判据。

亮色四边形并不能证明对象是屏幕，导航文字也可能与正文相似。调用方必须保留
原图与处理坐标的对应关系，用逐页证据核验候选中的正文。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

import cv2
import numpy as np
from numpy.typing import NDArray

from docrestore.models import LayoutRegion, PageOCR, TextLine
from docrestore.processing.sidebar import SidebarFilter

Image = NDArray[np.uint8]
Point = tuple[float, float]
Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class ScreenProposal:
    """输入图中的候选亮区四角，顺序为左上、右上、右下、左下。"""

    quad: tuple[Point, Point, Point, Point]
    area_ratio: float


def detect_bright_quad(image: Image) -> ScreenProposal | None:
    """检测试验用亮区；返回候选不表示已经识别出物理屏幕。"""
    if image.ndim != 3 or image.shape[2] != 3 or image.size == 0:
        return None
    height, width = image.shape[:2]
    if width < 32 or height < 32:
        return None
    scale = 1000 / width
    scaled_height = max(1, round(height * scale))
    small = cv2.resize(image, (1000, scaled_height))
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(contour) / (scaled_height * 1000)
    if not 0.45 <= area <= 0.82:
        return None
    points = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
    if points.shape[0] != 4:
        return None
    points = points.reshape(-1, 2).astype(np.float32)
    points = points[np.argsort(points[:, 1])]
    top = points[:2][np.argsort(points[:2, 0])]
    bottom = points[2:][np.argsort(points[2:, 0])]
    quad = np.array([top[0], top[1], bottom[1], bottom[0]], dtype=np.float32)
    tl, tr, br, bl = quad
    if not (
        tr[0] - tl[0] >= 800 and br[0] - bl[0] >= 800
        and min(bl[1] - tl[1], br[1] - tr[1]) >= 0.38 * scaled_height
        and min(tl[1], tr[1]) >= 0.07 * scaled_height
        and max(bl[1], br[1]) <= 0.92 * scaled_height
    ):
        return None
    above: list[int] = []
    inside: list[int] = []
    for fraction in np.linspace(0.15, 0.85, 30):
        x = int(tl[0] * (1 - fraction) + tr[0] * fraction)
        y = int(tl[1] * (1 - fraction) + tr[1] * fraction)
        x = max(0, min(999, x))
        offset = int(0.018 * scaled_height)
        above.append(int(gray[max(0, y - offset), x]))
        inside.append(int(gray[min(scaled_height - 1, y + offset), x]))
    if not (
        np.median(above) < 80 and np.median(inside) - np.median(above) > 35
        and np.mean(gray[int(0.95 * scaled_height):, 100:900]) < 115
    ):
        return None
    center = quad.mean(axis=0)
    quad = center + (quad - center) * 1.025
    quad[:, 0] = np.clip(quad[:, 0], 0, 999)
    quad[:, 1] = np.clip(quad[:, 1], 0, scaled_height - 1)
    quad /= scale
    result: tuple[Point, Point, Point, Point] = (
        (float(quad[0, 0]), float(quad[0, 1])),
        (float(quad[1, 0]), float(quad[1, 1])),
        (float(quad[2, 0]), float(quad[2, 1])),
        (float(quad[3, 0]), float(quad[3, 1])),
    )
    return ScreenProposal(result, float(area))


def apply_screen_proposal(
    image: Image, proposal: ScreenProposal, *, perspective: bool,
) -> Image:
    """生成试验输入，不覆盖原图；坐标属于返回图而非输入图。"""
    quad = np.asarray(proposal.quad, dtype=np.float32)
    if not perspective:
        height, width = image.shape[:2]
        x0 = max(0, int(quad[:, 0].min()))
        y0 = max(0, int(quad[:, 1].min()))
        x1 = min(width, int(quad[:, 0].max()) + 1)
        y1 = min(height, int(quad[:, 1].max()) + 1)
        return image[y0:y1, x0:x1].copy()
    tl, tr, br, bl = quad
    width = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    height = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    if width < 2 or height < 2:
        raise ValueError("候选四边形退化")
    dest = np.array(
        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(quad, dest)
    return cast(Image, cv2.warpPerspective(image, matrix, (width, height)))


def detect_navigation_boxes(
    image_size: tuple[int, int], lines: list[TextLine], layout: list[LayoutRegion],
) -> list[Box]:
    """组合行识别与 PP 版面锚点寻找候选；坐标必须来自同一张图。"""
    width, height = image_size
    if width <= 0 or height <= 0:
        return []
    regions = [
        LayoutRegion(line.bbox, "text", line.text)
        for line in lines
        if line.score >= 0.45
        and 0 <= line.bbox[0] < line.bbox[2] <= width
        and 0 <= line.bbox[1] < line.bbox[3] <= height
    ]
    line_count = len(regions)
    for region in layout:
        x0, y0, x1, y1 = region.bbox
        if (
            0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
            and x1 - x0 > 0.23 * width and x0 < 0.64 * width and x1 > 0.36 * width
        ):
            regions.append(LayoutRegion(region.bbox, "layout_anchor", "正文候选"))
    page = PageOCR(
        Path("."), image_size, "\n".join(r.content for r in regions[:line_count]),
        layout_regions=regions,
    )
    selected, _ = SidebarFilter().clean(page)
    return [regions[i].bbox for i in selected if i < line_count]


def blank_navigation_boxes(image: Image, boxes: list[Box]) -> Image:
    """以邻域中位色遮盖候选文字，仍可能误删或生成伪影，仅供实验。"""
    height, width = image.shape[:2]
    output = image.copy()
    for x0, y0, x1, y1 in boxes:
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise ValueError("候选文字框超出输入图")
        pad = max(2, round((y1 - y0) * 0.18))
        xa, ya = max(0, x0 - pad), max(0, y0 - pad)
        xb, yb = min(width, x1 + pad), min(height, y1 + pad)
        lo, hi = max(0, xa - 3 * pad), min(width, xb + 3 * pad)
        samples = np.concatenate((
            image[ya:yb, lo:xa].reshape(-1, 3),
            image[ya:yb, xb:hi].reshape(-1, 3),
        ))
        if len(samples):
            output[ya:yb, xa:xb] = np.median(samples, axis=0).astype(np.uint8)
    return output
