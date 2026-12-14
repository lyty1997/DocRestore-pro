# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");

"""代码模式按编辑器 column 裁剪增强后进行二次 OCR。"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from docrestore.models import TextLine
from docrestore.processing.ide_layout import IDELayout

if TYPE_CHECKING:
    from docrestore.models import PageOCR
    from docrestore.ocr.base import OCREngine


@dataclass(frozen=True)
class ColumnOCRConfig:
    """代码 column 二次 OCR 裁剪/增强配置。"""

    enabled: bool = False
    scale: int = 2
    padding_px: int = 6
    contrast: float = 1.35
    sharpness: float = 1.4
    grayscale: bool = True


@dataclass(frozen=True)
class ColumnCrop:
    """单个 column crop 元数据。"""

    column_index: int
    bbox: tuple[int, int, int, int]
    path: Path
    scale: int


def verified_ocr_image(page: PageOCR) -> Image.Image | None:
    """只解码通过首轮摘要校验的同一份字节，避免校验和二次打开之间换图。"""
    if not page.geometry_sha256:
        return None
    try:
        data = (page.ocr_input_path or page.image_path).read_bytes()
        if hashlib.sha256(data).hexdigest() != page.geometry_sha256:
            return None
        with BytesIO(data) as stream, Image.open(stream) as image:
            if image.size == page.image_size:
                return image.copy()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return None


async def rerun_column_ocr(
    page: PageOCR,
    layout: IDELayout,
    ocr_engine: OCREngine,
    output_dir: Path,
    config: ColumnOCRConfig,
) -> IDELayout:
    """对 layout 的每个代码 column 裁剪增强后重跑 OCR，并回映射 bbox。

    二次结果只用于与首轮的文字及回映位置对照；来源不足以证明哪一轮更准确，
    因此始终保留首轮 columns。空结果、缺少裁图或差异均逐栏标记待复核。
    """
    if not config.enabled or not layout.anchors:
        return layout

    crop_dir = output_dir / ".code_column_ocr" / page.image_path.stem
    crop_dir.mkdir(parents=True, exist_ok=True)
    # 发布阶段会把 image_path 恢复为原图以保留来源标识；首轮 bbox 与
    # image_size 则仍属于实际 OCR 输入图（可能是任务级手动裁剪图）。
    image = await asyncio.to_thread(verified_ocr_image, page)
    crops = []
    if image is not None:
        with image:
            crops = _crop_columns(image, layout, page.image_size, crop_dir, config)
    flags = list(layout.flags)
    cropped_indices = {crop.column_index for crop in crops}
    for index in range(min(len(layout.anchors), len(layout.columns))):
        if index not in cropped_indices:
            flags.append(f"code.column_ocr.unavailable=col{index}")
    for crop in crops:
        if not 0 <= crop.column_index < len(layout.columns):
            # 锚点多于 columns 时可能出现越界 crop，跳过。
            continue
        crop_ocr = await ocr_engine.ocr(crop.path, crop_dir)
        if not crop_ocr.text_lines:
            flags.append(f"code.column_ocr.empty=col{crop.column_index}")
            continue
        remapped = [
            remap_crop_text_line(line, crop.bbox, crop.scale)
            for line in crop_ocr.text_lines
        ]
        remapped.sort(key=lambda line: (line.bbox[1], line.bbox[0]))
        if not _same_observations(layout.columns[crop.column_index], remapped):
            flags.append(f"code.column_ocr.difference=col{crop.column_index}")

    return IDELayout(
        anchors=layout.anchors,
        columns=layout.columns,
        above_code=layout.above_code,
        below_code=layout.below_code,
        sidebar=layout.sidebar,
        other=layout.other,
        flags=flags,
    )


def _same_observations(first: list[TextLine], second: list[TextLine]) -> bool:
    """同序逐项比较原文及位置；只用于发现分歧，不作为准确性证明。"""
    if len(first) != len(second):
        return False
    ordered_first = sorted(first, key=lambda line: (line.bbox[1], line.bbox[0]))
    ordered_second = sorted(second, key=lambda line: (line.bbox[1], line.bbox[0]))
    return all(
        left.text == right.text and _boxes_overlap(left.bbox, right.bbox)
        for left, right in zip(ordered_first, ordered_second, strict=True)
    )


def _boxes_overlap(
    first: tuple[int, int, int, int], second: tuple[int, int, int, int],
) -> bool:
    """两个轴的交叠至少覆盖较长边的一半，退化框不作为位置证据。"""
    for start, end in ((0, 2), (1, 3)):
        first_width = first[end] - first[start]
        second_width = second[end] - second[start]
        intersection = min(first[end], second[end]) - max(first[start], second[start])
        if (min(first_width, second_width) <= 0
                or intersection * 2 < max(first_width, second_width)):
            return False
    return True


def create_column_crops(
    image_path: Path,
    layout: IDELayout,
    image_size: tuple[int, int],
    output_dir: Path,
    config: ColumnOCRConfig,
) -> list[ColumnCrop]:
    """创建增强后的 per-column crop 图片。"""
    with Image.open(image_path) as image:
        return _crop_columns(image, layout, image_size, output_dir, config)


def _crop_columns(
    image: Image.Image, layout: IDELayout, image_size: tuple[int, int],
    output_dir: Path, config: ColumnOCRConfig,
) -> list[ColumnCrop]:
    boxes = compute_column_crop_boxes(layout, image_size, config.padding_px)
    crops: list[ColumnCrop] = []
    if not boxes:
        return crops

    output_dir.mkdir(parents=True, exist_ok=True)
    for column_index, bbox in boxes:
        path = output_dir / f"column_{column_index}.png"
        with image.crop(bbox) as raw, enhance_column_crop(raw, config) as crop:
            crop.save(path)
        crops.append(ColumnCrop(
            column_index=column_index,
            bbox=bbox,
            path=path,
            scale=max(1, config.scale),
        ))
    return crops


def compute_column_crop_boxes(
    layout: IDELayout,
    image_size: tuple[int, int],
    padding_px: int,
) -> list[tuple[int, tuple[int, int, int, int]]]:
    """基于行号锚点和 column OCR 行计算裁剪边界。

    返回 ``(column_index, bbox)`` 列表，``column_index`` 为锚点/栏的原始索引。
    退化（零宽/零高）裁剪框会被跳过，因此返回项数可能少于锚点数——调用方必须
    依赖 ``column_index`` 而非位置来对齐 ``layout.columns``，否则会发生错位。
    """
    if not layout.anchors:
        return []
    width = image_size[0]
    boxes: list[tuple[int, tuple[int, int, int, int]]] = []
    for index, anchor in enumerate(layout.anchors):
        col_lines = layout.columns[index] if index < len(layout.columns) else []
        x1 = anchor.x1_min
        if index + 1 < len(layout.anchors):
            x2 = layout.anchors[index + 1].x1_min - 1
        elif col_lines:
            x2 = max(line.bbox[2] for line in col_lines)
        else:
            x2 = width
        y1 = anchor.y_top
        y2 = anchor.y_bottom
        if col_lines:
            y1 = min(y1, *(line.bbox[1] for line in col_lines))
            y2 = max(y2, *(line.bbox[3] for line in col_lines))
        box = _clamp_bbox(
            (
                x1 - padding_px,
                y1 - padding_px,
                x2 + padding_px,
                y2 + padding_px,
            ),
            image_size,
        )
        if box[2] > box[0] and box[3] > box[1]:
            boxes.append((index, box))
    return boxes


def enhance_column_crop(
    image: Image.Image,
    config: ColumnOCRConfig,
) -> Image.Image:
    """灰度、对比度、锐化、放大，提升小字号代码 OCR 可读性。"""
    out = image
    if config.grayscale:
        out = ImageOps.grayscale(out)
        out = ImageOps.autocontrast(out)
    if config.contrast != 1.0:
        out = ImageEnhance.Contrast(out).enhance(config.contrast)
    if config.sharpness != 1.0:
        out = ImageEnhance.Sharpness(out).enhance(config.sharpness)
    out = out.filter(ImageFilter.SHARPEN)
    scale = max(1, config.scale)
    if scale > 1:
        out = out.resize(
            (out.width * scale, out.height * scale),
            Image.Resampling.LANCZOS,
        )
    return out


def remap_crop_text_line(
    line: TextLine,
    crop_bbox: tuple[int, int, int, int],
    scale: int,
) -> TextLine:
    """把 crop OCR 的 bbox 映射回原图坐标系。"""
    factor = max(1, scale)
    x1, y1, x2, y2 = line.bbox
    crop_x1, crop_y1, _, _ = crop_bbox
    return TextLine(
        bbox=(
            crop_x1 + round(x1 / factor),
            crop_y1 + round(y1 / factor),
            crop_x1 + round(x2 / factor),
            crop_y1 + round(y2 / factor),
        ),
        text=line.text,
        score=line.score,
    )


def _clamp_bbox(
    bbox: tuple[int, int, int, int],
    image_size: tuple[int, int],
) -> tuple[int, int, int, int]:
    width, height = image_size
    x1, y1, x2, y2 = bbox
    return (
        max(0, min(width, x1)),
        max(0, min(height, y1)),
        max(0, min(width, x2)),
        max(0, min(height, y2)),
    )
