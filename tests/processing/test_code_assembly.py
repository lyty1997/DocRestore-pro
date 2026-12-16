# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""栏代码组装单测（AGE-8 Phase 1.3 v2）"""

from __future__ import annotations


import pytest

from docrestore.models import TextLine
from docrestore.processing.code_assembly import (
    CodeColumn,
    CodeLine,
    assemble_columns,
)
from docrestore.processing.ide_layout import IDELayout
from docrestore.processing.ide_layout import analyze_layout


# ---------- 合成 fixture ----------

def _line(
    bbox: tuple[int, int, int, int], text: str, score: float = 0.95,
) -> TextLine:
    return TextLine(bbox=bbox, text=text, score=score)


def _make_simple_column_layout(
    *, indent_levels: list[int] | None = None,
    line_count: int | None = None,
) -> IDELayout:
    """构造单栏 layout：行号 1-N + 对应代码（可指定缩进层级）。

    行号: x=[100, 130], 代码起点: x=200, 字符宽 ≈ 12px
    缩进 1 层 = 4 字符 = 48px（模拟 4 空格缩进）

    注：行号 anchor 至少需 5 行才合格（LayoutConfig.min_anchor_lines）。
    """
    if indent_levels is None:
        indent_levels = [0] * (line_count or 5)
    if line_count is None:
        line_count = len(indent_levels)
    # 行号锚点至少 5 行（min_anchor_lines）；不足 5 行 fixture 用 padding
    if line_count < 5:
        indent_levels = list(indent_levels) + [0] * (5 - line_count)
        line_count = 5
    lines: list[TextLine] = []
    char_width = 12
    code_start = 200
    line_height = 30
    for i in range(line_count):
        y_top = 100 + i * line_height
        y_bot = y_top + line_height - 5
        # 行号
        lines.append(_line((100, y_top, 130, y_bot), str(i + 1)))
        # 代码（缩进 = indent_levels[i] 个 4-空格 = 4 * indent_levels[i] 字符）
        indent_chars = 4 * indent_levels[i]
        x1 = code_start + indent_chars * char_width
        # 代码内容固定 10 字符（与 bbox 宽度严格匹配，让 char_width 估算精确）
        text = f"line{i + 1:02d}_X_"   # 10 字符固定
        x2 = x1 + len(text) * char_width
        lines.append(_line((x1, y_top, x2, y_bot), text))
    return analyze_layout(lines, image_size=(800, line_height * line_count + 200))


# ---------- 测试 ----------

class TestAssemblyBasic:
    def test_simple_column(self) -> None:
        layout = _make_simple_column_layout(indent_levels=[0] * 5)
        columns = assemble_columns(layout)
        assert len(columns) == 1
        col = columns[0]
        assert isinstance(col, CodeColumn)
        assert len(col.lines) == 5
        # 所有行无缩进
        for line in col.lines:
            assert isinstance(line, CodeLine)
            assert line.indent == 0

    def test_indent_recovered(self) -> None:
        """缩进按字符宽度推算，0/1/2 三档应正确恢复"""
        # 显式给 5 个 indent 层级（≥ min_anchor_lines=5）
        layout = _make_simple_column_layout(indent_levels=[0, 1, 2, 0, 0])
        columns = assemble_columns(layout)
        col = columns[0]
        assert col.lines[0].indent == 0
        assert col.lines[1].indent == 4   # 1 层 = 4 字符
        assert col.lines[2].indent == 8

    def test_code_text_includes_indent(self) -> None:
        """code_text 输出包含前导空格"""
        layout = _make_simple_column_layout(indent_levels=[0, 1, 2, 0, 0])
        columns = assemble_columns(layout)
        col = columns[0]
        lines = col.code_text.splitlines()
        assert lines[0] == "line01_X_"
        assert lines[1] == "    line02_X_"
        assert lines[2] == "        line03_X_"

    def test_line_numbers_in_order(self) -> None:
        layout = _make_simple_column_layout(line_count=8)
        columns = assemble_columns(layout)
        col = columns[0]
        nos = [ln.line_no for ln in col.lines]
        assert nos == [1, 2, 3, 4, 5, 6, 7, 8]


class TestEmpty:
    def test_no_anchor_returns_empty(self) -> None:
        # 制造无 anchor 的输入：纯代码 line 没有行号
        lines = [
            _line((100, 100, 800, 130), "no line numbers"),
            _line((100, 140, 800, 170), "no anchor"),
        ]
        layout = analyze_layout(lines, (800, 200))
        columns = assemble_columns(layout)
        assert columns == []

    def test_empty_input(self) -> None:
        layout = analyze_layout([], image_size=(800, 600))
        assert assemble_columns(layout) == []


class TestUnpairedNotInserted:
    """unpaired_codes 当前策略：只标 flag 不插入（避免污染代码）"""

    def test_unpaired_marked_but_not_inserted(self) -> None:
        """有未配对代码 → 标 flag，不插入到 assembled"""
        lines: list[TextLine] = []
        line_height = 50
        char_w = 12
        for i in range(5):
            y = 100 + i * line_height
            lines.append(_line((100, y, 130, y + 25), str(i + 1)))
            lines.append(_line(
                (200, y, 200 + char_w * 8, y + 25), f"line{i + 1}_X",
            ))
        # 游离代码：y_center=235，距任何行号 y_center > 容差
        lines.append(_line((200, 222, 200 + char_w * 10, 248), "FLOATER_X"))
        layout = analyze_layout(lines, image_size=(800, 600))
        col = assemble_columns(layout)[0]
        # 不应有 inferred line
        assert not any(ln.is_inferred_line_no for ln in col.lines)
        # 但应有 quality flag 记录
        assert any("unpaired_codes=" in f for f in col.flags)
        # FLOATER 不在 code_text 中
        assert "FLOATER" not in col.code_text


class TestGapDetection:
    def test_detects_missing_line_numbers(self) -> None:
        """OCR 行号集合与 anchor.num_range 不一致 → line_gaps 列出缺失"""
        # 构造行号 1, 2, 4, 5（缺 3）+ 代码
        lines = [
            _line((100, 100, 130, 125), "1"),
            _line((200, 100, 400, 125), "code_a"),
            _line((100, 140, 130, 165), "2"),
            _line((200, 140, 400, 165), "code_b"),
            _line((100, 180, 130, 205), "4"),
            _line((200, 180, 400, 205), "code_c"),
            _line((100, 220, 130, 245), "5"),
            _line((200, 220, 400, 245), "code_d"),
            _line((100, 260, 130, 285), "6"),
            _line((200, 260, 400, 285), "code_e"),
        ]
        layout = analyze_layout(lines, (800, 400))
        if not layout.anchors:
            pytest.skip("anchor 阈值不允许 5 个行号；用更长 fixture")
        col = assemble_columns(layout)[0]
        # 期望 anchor.num_range = (1, 6)，actual {1,2,4,5,6}
        assert 3 in col.line_gaps


def test_unpaired_low_confidence_number_outside_column_is_not_anchor() -> None:
    """跨栏顶部的低置信数字不制造千行缺口，有配对正文时不丢弃。"""
    from docrestore.processing.code_assembly import assemble_columns
    from docrestore.processing.ide_layout import LineNumberAnchor

    anchor = LineNumberAnchor(
        x1_center=100, x1_min=100, x2_max=130,
        y_top=100, y_bottom=260, line_count=5,
        num_range=(1138, 1142), monotonic_ratio=1.0,
    )
    noisy = _line((100, 70, 120, 80), "22", 0.5)
    lines = [noisy]
    for i in range(5):
        y = 100 + i * 30
        lines.extend([
            _line((100, y, 130, y + 20), str(1138 + i)),
            _line((200, y, 300, y + 20), f"code_{i}"),
        ])
    layout = IDELayout([anchor], [lines], [], [], [])
    column = assemble_columns(layout)[0]
    assert [line.line_no for line in column.lines] == list(range(1138, 1143))
    assert not column.line_gaps
    assert "code.assembly.suspect_line_number=1" in column.flags

    lines.append(_line((200, 70, 300, 80), "keep_source_text"))
    column = assemble_columns(layout)[0]
    assert any(line.line_no == 22 and line.text == "keep_source_text"
               for line in column.lines)
    assert not any(flag.startswith("code.assembly.suspect_line_number")
                   for flag in column.flags)


def test_split_recovers_code_line_left_of_anchor_right_edge() -> None:
    """x1 落在行号列右缘左侧的非数字行应收录为代码，不被静默丢弃（B4 G2）。"""
    from docrestore.processing.code_assembly import _split_line_numbers_and_code
    from docrestore.processing.ide_layout import LineNumberAnchor

    anchor = LineNumberAnchor(
        x1_center=110, x1_min=100, x2_max=130,
        y_top=20, y_bottom=200, line_count=5, num_range=(1, 5),
        monotonic_ratio=1.0,
    )
    x_tol = 10  # 右缘阈值 = x2_max - x_tol//2 = 125
    lines = [
        _line((100, 20, 128, 36), "1"),           # 行号
        _line((200, 20, 320, 36), "int x = 1;"),  # 常规代码
        _line((118, 40, 300, 56), "foo();"),       # x1=118<125：旧实现静默丢弃
    ]
    line_no_lines, code_lines = _split_line_numbers_and_code(lines, anchor, x_tol)
    assert [ln.text for ln in line_no_lines] == ["1"]
    code_texts = [ln.text for ln in code_lines]
    assert "foo();" in code_texts  # 已恢复，不再丢失
    assert "int x = 1;" in code_texts


def test_visual_width_counts_fullwidth_as_two() -> None:
    """东亚全角字符按 2 计，避免含中文行把 char_width 拉小（B4 G4）。"""
    from docrestore.processing.code_assembly import _visual_width

    assert _visual_width("abc") == 3
    assert _visual_width("中文") == 4
    assert _visual_width("a中b") == 4


def test_detect_gaps_ignores_trailing_outlier() -> None:
    """单个尾部高离群行号（如 8→88 误读）不应制造大量虚假缺号（B4 G6）。"""
    from docrestore.processing.code_assembly import _detect_line_number_gaps
    from docrestore.processing.ide_layout import LineNumberAnchor

    nums = [1, 2, 3, 4, 5, 6, 7, 8, 88]
    lines = [
        _line((100, 20 * i, 130, 20 * i + 16), str(n))
        for i, n in enumerate(nums, 1)
    ]
    anchor = LineNumberAnchor(
        x1_center=110, x1_min=100, x2_max=130, y_top=20, y_bottom=200,
        line_count=len(nums), num_range=(1, 88), monotonic_ratio=1.0,
    )
    assert _detect_line_number_gaps(lines, anchor) == []  # 88 被剔除，1-8 连续

    # 真实缺号仍能检出
    real = [
        _line((100, 20 * i, 130, 20 * i + 16), str(n))
        for i, n in enumerate([1, 2, 4, 5], 1)
    ]
    assert _detect_line_number_gaps(real, anchor) == [3]


def test_split_drops_far_left_gutter_crossing_noise() -> None:
    """x1 远左于行号列左界的跨 gutter 噪声行不应入代码（自审 followup）。"""
    from docrestore.processing.code_assembly import _split_line_numbers_and_code
    from docrestore.processing.ide_layout import LineNumberAnchor

    anchor = LineNumberAnchor(
        x1_center=110, x1_min=100, x2_max=130,
        y_top=20, y_bottom=200, line_count=5, num_range=(1, 5),
        monotonic_ratio=1.0,
    )
    x_tol = 10  # 下界 = x1_min - x_tol = 90
    lines = [
        _line((100, 20, 128, 36), "1"),            # 行号
        _line((200, 20, 320, 36), "int x = 1;"),   # 常规代码
        _line((20, 40, 480, 56), "EXPLORER tree noise"),  # x1=20<90 跨 gutter 噪声
    ]
    _, code_lines = _split_line_numbers_and_code(lines, anchor, x_tol)
    code_texts = [ln.text for ln in code_lines]
    assert "int x = 1;" in code_texts                       # 正常代码保留
    assert all("EXPLORER" not in t for t in code_texts)     # 噪声被丢弃


def test_ordered_line_numbers_sorts_by_y_not_misread_value() -> None:
    """#21：行号被误读成更小值不应按值重排到列顶；按物理 y 序 + 单调修正。"""
    from docrestore.processing.code_assembly import _ordered_line_numbers
    from docrestore.processing.ide_layout import LineNumberAnchor

    anchor = LineNumberAnchor(
        x1_center=110, x1_min=100, x2_max=130, y_top=10, y_bottom=200,
        line_count=5, num_range=(10, 50), monotonic_ratio=1.0,
    )
    # 物理 y 升序 5 行；第 3 行（应 ~30）被 OCR 误读成 "8"
    lines = [
        _line((100, 10, 130, 26), "10"),
        _line((100, 40, 130, 56), "20"),
        _line((100, 70, 130, 86), "8"),
        _line((100, 100, 130, 116), "40"),
        _line((100, 130, 130, 146), "50"),
    ]
    out = _ordered_line_numbers(lines, anchor)
    # 顺序按 y：误读行仍在第 3 位，未跳列顶（旧实现按 int 排序会把 8 排到顶）
    assert [ln.text for ln, _, _ in out] == ["10", "20", "8", "40", "50"]
    # 误读 8 ≤ 前值 20 → 单调修正为 21 并标 inferred
    assert [v for _, v, _ in out] == [10, 20, 21, 40, 50]
    assert [inf for _, _, inf in out] == [False, False, True, False, False]


def test_ordered_line_numbers_handles_unparsable() -> None:
    """#21：非数字行号（防御性 try/except）不抛 ValueError，按邻值推断并标 inferred。

    NUMERIC_RE 在上游已保证行号纯数字，此处验证 helper 自身对脏输入鲁棒。
    """
    from docrestore.processing.code_assembly import _ordered_line_numbers
    from docrestore.processing.ide_layout import LineNumberAnchor

    anchor = LineNumberAnchor(
        x1_center=110, x1_min=100, x2_max=130, y_top=10, y_bottom=200,
        line_count=3, num_range=(10, 30), monotonic_ratio=1.0,
    )
    lines = [
        _line((100, 10, 130, 26), "10"),
        _line((100, 40, 130, 56), "O"),   # 字母 O：int() 会抛 ValueError
        _line((100, 70, 130, 86), "30"),
    ]
    out = _ordered_line_numbers(lines, anchor)
    assert [v for _, v, _ in out] == [10, 11, 30]
    assert [inf for _, _, inf in out] == [False, True, False]
