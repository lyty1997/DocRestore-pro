# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""根据画布、PP-Structure 版面和行框提出正文裁图候选。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np

from docrestore.models import LayoutRegion, TextLine
from docrestore.processing.preocr_experiment import (
    Box,
    Image,
    ScreenProposal,
    detect_bright_quad,
    detect_navigation_boxes,
)

_BODY_LABELS = frozenset({
    "text", "paragraph_title", "doc_title", "table", "image", "figure_title",
    "chart", "formula",
})
_OUTLINE_TITLE = re.compile(r"^(?:大纲|outline)", re.I)
_UI_CONTROL = re.compile(r"^(?:[☆★♡♥☰🔒🔓＋+]|分享$|编辑$|share$|edit$)", re.I)


def figure_candidates(
    size: tuple[int, int], layout: list[LayoutRegion],
) -> list[LayoutRegion]:
    """返回可供人工核对的完整图像框；标签可能把界面误判为插图。"""
    width, height = size
    return [
        region for region in layout
        if region.label in {"image", "chart"}
        and 0 <= region.bbox[0] < region.bbox[2] <= width
        and 0 <= region.bbox[1] < region.bbox[3] <= height
    ]


@dataclass(frozen=True)
class StructureCropDecision:
    """一张原图坐标中的候选框和可核查依据。"""

    box: Box | None
    reason: Literal["candidate", "no_screen", "no_body", "small_or_full"]
    screen: ScreenProposal | None
    left_lines: int = 0
    right_lines: int = 0
    body_blocks: int = 0
    navigation_boxes: tuple[Box, ...] = ()
    outline_boxes: tuple[Box, ...] = ()
    toolbar_boxes: tuple[Box, ...] = ()
    header_boxes: tuple[Box, ...] = ()


def _right_outline_lines(
    lines: list[TextLine], width: int, height: int,
    *, canvas_stage: bool = False,
) -> list[TextLine]:
    """从右侧标题和纵向条目组合推断候选大纲；不能证明其语义。"""
    heads = [
        line for line in lines
        if line.bbox[0] > 0.70 * width
        and line.bbox[1] > (0.03 if canvas_stage else 0.14) * height
        and _OUTLINE_TITLE.match(line.text.strip())
        and len(line.text.strip()) <= (
            6 if line.text.strip().startswith("大纲") else 12
        )
    ]
    for head in sorted(heads, key=lambda line: line.bbox[1]):
        items = [
            line for line in lines
            if line.bbox[0] > head.bbox[0] - 0.025 * width
            and head.bbox[1] <= line.bbox[1]
            and len(line.text) < 56
        ]
        min_items = 4 if canvas_stage else 8
        if len(items) < min_items:
            continue
        min_span = 0.06 if canvas_stage else 0.20
        span = max(line.bbox[3] for line in items) - head.bbox[1]
        narrow = all(line.bbox[2] - line.bbox[0] < 0.25 * width for line in items)
        if span > min_span * height and (not canvas_stage or narrow):
            return items
    return []


def _right_toolbar(
    line: TextLine, right: list[TextLine], body: list[LayoutRegion], width: int,
) -> bool:
    """右栏标题上方独立的图标控件不应把正文裁框扩进整栏。"""
    if not right or not _UI_CONTROL.match(line.text.strip()):
        return False
    outline_top = min(item.bbox[1] for item in right)
    outline_left = min(item.bbox[0] for item in right)
    x0, y0, x1, y1 = line.bbox
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if y0 >= outline_top or cx < outline_left - 0.03 * width:
        return False
    return not any(
        region.bbox[0] <= cx <= region.bbox[2]
        and region.bbox[1] <= cy <= region.bbox[3]
        for region in body
    )


def _top_toolbar_boxes(
    lines: list[TextLine], body: list[LayoutRegion], width: int, height: int,
) -> list[Box]:
    """仅在顶部同行控件成组且不属于正文框时提出工具栏文字候选。"""
    controls = []
    for line in lines:
        x0, y0, x1, y1 = line.bbox
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if (cx < 0.55 * width or y1 > 0.16 * height
                or not _UI_CONTROL.match(line.text.strip())):
            continue
        if any(r.bbox[0] <= cx <= r.bbox[2] and r.bbox[1] <= cy <= r.bbox[3]
               for r in body):
            continue
        controls.append(line)
    return [
        item.bbox for item in controls
        if any(
            other is not item
            and abs((item.bbox[1] + item.bbox[3]) - (other.bbox[1] + other.bbox[3]))
            <= 0.08 * height
            and abs(item.bbox[0] - other.bbox[0]) >= 0.03 * width
            for other in controls
        )
    ]


def propose_structure_crop(
    image: Image, layout: list[LayoutRegion], text_lines: list[TextLine],
    *, canvas_stage: bool = False,
) -> StructureCropDecision:
    """组合亮区、PP 版面及独立行检测，输出待比较的矩形，歧义时不裁剪。

    版面标签和亮区都可能误判；返回候选不是内容完整或屏幕识别正确的保证。
    原始图像不修改，调用方须保留来源并验证候选图与坐标的绑定。
    """
    height, width = image.shape[:2]
    screen = (
        ScreenProposal(
            ((0.0, 0.0), (float(width - 1), 0.0),
             (float(width - 1), float(height - 1)), (0.0, float(height - 1))),
            1.0,
        )
        if canvas_stage else detect_bright_quad(image)
    )
    if screen is None:
        return StructureCropDecision(None, "no_screen", None)
    screen_top = max(0, int(min(point[1] for point in screen.quad)))
    screen_bottom = min(height, int(max(point[1] for point in screen.quad)))
    polygon = np.asarray(screen.quad, dtype=np.float32)
    lines = [
        line for line in text_lines
        if line.score >= 0.45
        and 0 <= line.bbox[0] < line.bbox[2] <= width
        and 0 <= line.bbox[1] < line.bbox[3] <= height
        and cv2.pointPolygonTest(
            polygon,
            ((line.bbox[0] + line.bbox[2]) / 2, (line.bbox[1] + line.bbox[3]) / 2),
            False,
        ) >= 0
    ]
    valid_layout = [
        region for region in layout
        if 0 <= region.bbox[0] < region.bbox[2] <= width
        and 0 <= region.bbox[1] < region.bbox[3] <= height
    ]
    navigation = detect_navigation_boxes((width, height), lines, valid_layout)
    left = [
        box for box in navigation if box[2] < 0.5 * width and box[1] > 0.20 * height
    ]
    left_limit = max((box[2] for box in left), default=0)
    right = _right_outline_lines(
        lines, width, height, canvas_stage=canvas_stage,
    )
    right_limit = min((line.bbox[0] for line in right), default=width)
    body = [
        region for region in valid_layout
        if region.label in _BODY_LABELS
        and left_limit < (region.bbox[0] + region.bbox[2]) / 2 < right_limit
        and region.bbox[3] > screen_top + 0.02 * height
        and region.bbox[1] < screen_bottom
        and region.bbox[2] - region.bbox[0] >= 0.015 * width
        and region.bbox[3] - region.bbox[1] >= 0.006 * height
    ]
    if left:
        anchors = [
            region for region in body
            if left_limit < region.bbox[0] < 0.6 * width
            and region.bbox[2] > 0.45 * width
        ]
        left_bound = (
            max(
                left_limit + 0.004 * width,
                min(r.bbox[0] for r in anchors) - 0.02 * width,
            )
            if anchors else left_limit + 0.02 * width
        )
        body = [region for region in body if region.bbox[2] > left_bound]
    else:
        left_bound = 0.0
    right_bound = right_limit - 0.008 * width if right else float(width)
    body = [
        region for region in body
        if region.bbox[0] < right_bound and region.bbox[2] > left_bound
    ]
    excluded_toolbar = [
        line.bbox for line in lines if _right_toolbar(line, right, body, width)
    ]
    toolbar = excluded_toolbar
    if canvas_stage:
        toolbar = list(dict.fromkeys([
            *toolbar, *_top_toolbar_boxes(lines, body, width, height),
        ]))
    headers = [
        region.bbox for region in valid_layout
        if canvas_stage and region.label in {"header", "header_image"}
        and region.bbox[1] < 0.15 * height
    ]
    evidence = {
        "navigation_boxes": tuple(left),
        "outline_boxes": tuple(line.bbox for line in right),
        "toolbar_boxes": tuple(toolbar),
        "header_boxes": tuple(headers),
    }
    if not body:
        return StructureCropDecision(
            None, "no_body", screen, len(left), len(right), 0, **evidence,
        )

    x0 = max(0, int(min(r.bbox[0] for r in body) - 0.025 * width))
    x1 = min(width, int(max(r.bbox[2] for r in body) + 0.025 * width))
    if left:
        x0 = max(x0, int(left_bound))
    if right:
        x1 = min(x1, int(right_bound))
    # 被正文判据选中的框，无论是图表、表格还是文字，均不允许被边界截断。
    for region in body:
        x0 = min(x0, max(0, int(region.bbox[0] - 0.015 * width)))
        x1 = max(x1, min(width, int(region.bbox[2] + 0.015 * width)))

    excluded = set(navigation) | {line.bbox for line in right}
    body_lines = [
        line.bbox for line in lines
        if line.bbox not in excluded
        and left_bound < (line.bbox[0] + line.bbox[2]) / 2 < right_bound
        and line.bbox not in excluded_toolbar
    ]
    # 版面可能只检测到一角；正文栏中与版面块不相交的独立文字也须保护。
    for line_box in body_lines:
        x0 = min(x0, max(0, int(line_box[0] - 0.005 * width)))
        x1 = max(x1, min(width, int(line_box[2] + 0.005 * width)))
    y0 = max(0, int(min(
        [r.bbox[1] for r in body] + [box[1] for box in body_lines],
    ) - 0.035 * height))
    y1 = min(height, int(max(
        [r.bbox[3] for r in body] + [box[3] for box in body_lines],
    ) + 0.025 * height))
    large_enough = 0.18 * width < x1 - x0 and 0.20 * height < y1 - y0
    useful = (
        (x1 - x0 <= 0.98 * width or y1 - y0 <= 0.95 * height)
        if canvas_stage else
        (x1 - x0 <= 0.98 * width and y1 - y0 <= 0.95 * height)
    )
    if not (large_enough and useful):
        return StructureCropDecision(
            None, "small_or_full", screen, len(left), len(right), len(body),
            **evidence,
        )
    return StructureCropDecision(
        (x0, y0, x1, y1), "candidate", screen, len(left), len(right), len(body),
        **evidence,
    )
