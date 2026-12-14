# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");

"""代码 column 裁剪增强二次 OCR 测试。"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

from docrestore.models import PageOCR, TextLine
from docrestore.ocr.base import ProgressFn
from docrestore.pipeline.quality_report import (
    QualityReport, detect_code_mode_quality, protect_incomplete_code_report,
)
from docrestore.processing.code_assembly import assemble_columns
from docrestore.processing.code_column_ocr import (
    ColumnOCRConfig,
    compute_column_crop_boxes,
    create_column_crops,
    remap_crop_text_line,
    rerun_column_ocr,
)
from docrestore.processing.code_file_grouping import PageColumn, group_into_files
from docrestore.processing.ide_layout import IDELayout, LineNumberAnchor
from docrestore.processing.ide_meta_extract import IDEMeta


def _anchor(
    x1: int,
    x2: int,
    *,
    y_top: int = 20,
    y_bottom: int = 140,
) -> LineNumberAnchor:
    return LineNumberAnchor(
        x1_center=x1,
        x1_min=x1,
        x2_max=x2,
        y_top=y_top,
        y_bottom=y_bottom,
        line_count=5,
        num_range=(1, 5),
        monotonic_ratio=1.0,
    )


def _layout() -> IDELayout:
    left_lines = [
        TextLine((30, 30, 45, 45), "1", 0.99),
        TextLine((70, 30, 170, 45), "left();", 0.98),
    ]
    right_lines = [
        TextLine((230, 30, 245, 45), "1", 0.99),
        TextLine((270, 30, 360, 45), "right();", 0.98),
    ]
    return IDELayout(
        anchors=[_anchor(30, 45), _anchor(230, 245)],
        columns=[left_lines, right_lines],
        above_code=[TextLine((30, 0, 200, 12), "tab", 0.9)],
        below_code=[],
        sidebar=[],
    )


class FakeColumnOCREngine:
    """返回 crop 坐标系下的行级 OCR。"""

    async def initialize(
        self, on_progress: ProgressFn | None = None,
    ) -> None:
        del on_progress

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        del output_dir
        if image_path.name == "column_0.png":
            text = "LEFT_FIXED();"
        else:
            text = "RIGHT_FIXED();"
        return PageOCR(
            image_path=image_path,
            image_size=(200, 100),
            raw_text=text,
            text_lines=[
                TextLine((80, 20, 180, 44), text, 0.99),
            ],
        )

    async def ocr_batch(
        self,
        image_paths: list[Path],
        output_dir: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[PageOCR]:
        results = []
        for index, path in enumerate(image_paths, start=1):
            results.append(await self.ocr(path, output_dir))
            if on_progress is not None:
                on_progress(index, len(image_paths))
        return results

    async def shutdown(self) -> None:
        return None

    @property
    def is_ready(self) -> bool:
        return True


class _CandidateEngine(FakeColumnOCREngine):
    def __init__(self, lines: list[TextLine]) -> None:
        self.lines = lines

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        del output_dir
        return PageOCR(image_path=image_path, image_size=(200, 150), raw_text="",
                       text_lines=self.lines)


def test_compute_column_crop_boxes_clamps_and_splits_columns() -> None:
    boxes = compute_column_crop_boxes(_layout(), (400, 200), padding_px=8)
    # 返回 (column_index, bbox)，column_index 为锚点/栏的原始索引。
    assert boxes == [
        (0, (22, 12, 237, 148)),
        (1, (222, 12, 368, 148)),
    ]


def test_create_column_crops_enhances_and_scales(tmp_path: Path) -> None:
    image_path = tmp_path / "page.jpg"
    Image.new("RGB", (400, 200), color=(30, 30, 30)).save(image_path)
    crops = create_column_crops(
        image_path,
        _layout(),
        (400, 200),
        tmp_path / "crops",
        ColumnOCRConfig(enabled=True, scale=2),
    )
    assert len(crops) == 2
    with Image.open(crops[0].path) as crop:
        assert crop.size == (
            (crops[0].bbox[2] - crops[0].bbox[0]) * 2,
            (crops[0].bbox[3] - crops[0].bbox[1]) * 2,
        )


def test_remap_crop_text_line_to_original_coordinates() -> None:
    line = TextLine((20, 10, 60, 30), "x", 0.9)
    remapped = remap_crop_text_line(line, (100, 200, 300, 400), scale=2)
    assert remapped.bbox == (110, 205, 130, 215)
    assert remapped.text == "x"


@pytest.mark.asyncio
async def test_rerun_column_ocr_reports_dual_column_differences(
    tmp_path: Path,
) -> None:
    image_path = tmp_path / "page.jpg"
    Image.new("RGB", (400, 200), color=(30, 30, 30)).save(image_path)
    page = PageOCR(
        image_path=image_path,
        geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        image_size=(400, 200),
        raw_text="",
        text_lines=[line for column in _layout().columns for line in column],
    )
    refined = await rerun_column_ocr(
        page,
        _layout(),
        FakeColumnOCREngine(),
        tmp_path / "out",
        ColumnOCRConfig(enabled=True, scale=2),
    )
    assert refined.columns == _layout().columns
    assert refined.above_code[0].text == "tab"
    assert "code.column_ocr.difference=col0" in refined.flags
    assert "code.column_ocr.difference=col1" in refined.flags


@pytest.mark.asyncio
async def test_rerun_column_ocr_crops_from_actual_ocr_input(
    tmp_path: Path,
) -> None:
    """手动裁剪后必须从 crop 取列像素，并回映射到首轮 crop 坐标空间。"""
    original_path = tmp_path / "page.png"
    crop_path = tmp_path / "page_crop.png"
    Image.new("RGB", (400, 200), color=(255, 0, 0)).save(original_path)
    Image.new("RGB", (400, 200), color=(0, 0, 255)).save(crop_path)
    page = PageOCR(
        image_path=original_path,
        ocr_input_path=crop_path,
        geometry_sha256=hashlib.sha256(crop_path.read_bytes()).hexdigest(),
        image_size=(400, 200),
        raw_text="",
        text_lines=[line for column in _layout().columns for line in column],
    )

    refined = await rerun_column_ocr(
        page,
        _layout(),
        FakeColumnOCREngine(),
        tmp_path / "out",
        ColumnOCRConfig(
            enabled=True,
            scale=1,
            grayscale=False,
            contrast=1.0,
            sharpness=1.0,
        ),
    )

    first_column = tmp_path / "out" / ".code_column_ocr" / "page" / "column_0.png"
    with Image.open(first_column) as image:
        pixel = image.getpixel((image.width // 2, image.height // 2))
    assert isinstance(pixel, tuple)
    red, green, blue = pixel
    assert blue > 240
    assert red < 15
    assert green < 15
    # secondary crop 坐标回映射仍落在首轮 OCR 输入的 400x200 平面。
    assert refined.columns[0][0].bbox[2] <= page.image_size[0]
    assert refined.columns[0][0].bbox[3] <= page.image_size[1]


@pytest.mark.asyncio
async def test_rerun_column_ocr_survives_crop_column_count_mismatch(
    tmp_path: Path,
) -> None:
    """裁剪框数量少于 columns 时不得崩溃，缺裁剪框的栏回退原 columns。

    旧实现用 zip(crops, columns, strict=True)，crops 因退化框/越界被丢弃后
    与 columns 长度不一致会抛 ValueError，整任务崩溃（B7 C1）。
    """
    image_path = tmp_path / "page.jpg"
    Image.new("RGB", (400, 200), color=(30, 30, 30)).save(image_path)
    base = _layout()
    extra_column = [TextLine((380, 30, 395, 45), "x", 0.9)]
    # columns 比 anchors 多一栏：compute_column_crop_boxes 只按锚点产框，
    # crops 数量 < columns，命中长度不一致路径。
    layout = IDELayout(
        anchors=base.anchors,
        columns=[*base.columns, extra_column],
        above_code=base.above_code,
        below_code=base.below_code,
        sidebar=base.sidebar,
    )
    page = PageOCR(
        image_path=image_path,
        geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        image_size=(400, 200),
        raw_text="",
        text_lines=[line for column in layout.columns for line in column],
    )
    refined = await rerun_column_ocr(
        page,
        layout,
        FakeColumnOCREngine(),
        tmp_path / "out",
        ColumnOCRConfig(enabled=True, scale=2),
    )
    assert len(refined.columns) == 3
    assert refined.columns[:2] == base.columns
    # 多出的第三栏没有对应裁剪框，回退首轮 columns 不丢失。
    assert refined.columns[2] == extra_column


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["missing", "changed", "empty", "shifted", "wide", "same"],
)
async def test_secondary_ocr_preserves_first_pass_and_reports_unverified_changes(
    tmp_path: Path, case: str,
) -> None:
    """同一来源栏经组装和归类后，二次 OCR 不得凭非空替换首轮。"""
    image_path = tmp_path / "page.png"
    Image.new("RGB", (300, 180), "white").save(image_path)
    first = [
        item
        for number in range(1, 4)
        for item in (
            TextLine((30, 10 + 25 * number, 45, 25 + 25 * number), str(number), 0.99),
            TextLine((70, 10 + 25 * number, 170, 25 + 25 * number),
                     f"value_{number}();", 0.99),
        )
    ]
    layout = IDELayout([_anchor(30, 45)], [first], [], [], [])
    page = PageOCR(image_path=image_path, image_size=(300, 180), raw_text="",
                   geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
                   text_lines=first)
    # padding=0、scale=1：裁图起点为 (30, 20)。
    candidate = [TextLine((x1 - 30, y1 - 20, x2 - 30, y2 - 20), line.text, line.score)
                 for line in first for x1, y1, x2, y2 in [line.bbox]]
    if case == "missing":
        candidate = candidate[:-2]
    elif case == "changed":
        line = candidate[-1]
        candidate[-1] = TextLine(line.bbox, line.text.replace("3", "8"), line.score)
    elif case == "empty":
        candidate = []
    elif case == "shifted":
        line = candidate[-1]
        x1, y1, x2, y2 = line.bbox
        candidate[-1] = TextLine((x1, y1 + 30, x2, y2 + 30), line.text, line.score)
    elif case == "wide":
        line = candidate[0]
        x1, y1, _x2, y2 = line.bbox
        candidate[0] = TextLine((x1, y1, x1 + 60, y2), line.text, line.score)

    observed = await rerun_column_ocr(
        page, layout, _CandidateEngine(candidate), tmp_path / "out",
        ColumnOCRConfig(enabled=True, scale=1, padding_px=0),
    )
    column, = assemble_columns(observed)
    meta = IDEMeta(column_index=0, filename="example.cpp", path="example.cpp")
    source, = group_into_files([PageColumn("page", 0, meta, column)])
    assert source.merged_text == assemble_columns(layout)[0].code_text
    report = QualityReport()
    await detect_code_mode_quality(report, [source])
    codes = {issue.code for issue in report.issues}
    expected = (
        "code.column_ocr.empty" if case == "empty" else "code.column_ocr.difference"
    )
    assert (expected in codes) is (case != "same")
    if case != "same":
        protected = protect_incomplete_code_report(report.to_dict())
        issues = protected["issues"]
        assert isinstance(issues, list)
        issue, = [item for item in issues if item["code"] == expected]
        assert issue["metadata"]["count"] == 1
        assert "source_pages" not in issue["metadata"]
        assert "affected_columns" not in issue["metadata"]
        assert "example.cpp" not in str(issue)


@pytest.mark.asyncio
async def test_unavailable_crop_is_reported_for_the_affected_column(
    tmp_path: Path,
) -> None:
    """裁图未创建时也不能静默宣称完成二次对照。"""
    image_path = tmp_path / "page.png"
    Image.new("RGB", (400, 200), "white").save(image_path)
    layout = _layout()
    page = PageOCR(image_path=image_path, image_size=(400, 200), raw_text="",
                   geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
                   text_lines=[line for column in layout.columns for line in column])
    Image.new("RGB", page.image_size, "black").save(image_path)
    observed = await rerun_column_ocr(
        page, layout, FakeColumnOCREngine(), tmp_path / "out",
        ColumnOCRConfig(enabled=True),
    )
    assert observed.columns == layout.columns
    columns = assemble_columns(observed)
    assert all("code.column_ocr.unavailable" in column.flags for column in columns)
