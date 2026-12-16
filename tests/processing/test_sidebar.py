# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""导航清理覆盖几何、文字对齐、跨页及需保留的同名正文。"""

import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from docrestore.models import LayoutRegion, PageOCR, TextLine
from docrestore.pipeline.config import LLMConfig, OCRConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.processing.sidebar import SidebarFilter

_NAV = ["首页", "搜索", "校准手册", "接线流程", "误差曲线", "验收规程", "版本记录"]


def _page(
    items: list[str], *, packed: str = "", body: str = "正文中的仪器校准参数。",
) -> PageOCR:
    """合成带左右独立栏的坐标，左栏可以是多个标签或单一 OCR 块。"""
    if packed == "table":
        rows = "".join(f"<tr><td>{s}</td></tr>" for s in items)
        regions = [LayoutRegion((20, 200, 250, 650), "table", f"<table>{rows}</table>")]
    elif packed:
        regions = [LayoutRegion((20, 200, 250, 650), packed, "\n".join(items))]
    else:
        regions = [
            LayoutRegion((20, 200 + 44*i, 250, 225 + 44*i), "text", s)
            for i, s in enumerate(items)
        ]
    regions.append(LayoutRegion((320, 240, 910, 735), "text", body))
    text = "\n\n".join(r.content for r in regions)
    return PageOCR(Path("sample.png"), (1000, 1000), text, layout_regions=regions)


@pytest.mark.parametrize("packed", ["", "algorithm", "table"])
@pytest.mark.parametrize("right", [False, True])
def test_menu_removed_preserving_geometry_and_original(
    packed: str, right: bool,
) -> None:
    page = _page(_NAV, packed=packed)
    if packed == "table":
        page.raw_text = page.raw_text.replace("<td>", "<td style='text-align:center'>")
    if right:
        for region in page.layout_regions:
            x, y, end, bottom = region.bbox
            region.bbox = 1000 - end, y, 1000 - x, bottom
    original = page.raw_text
    indices, count = SidebarFilter().clean(page)
    assert indices == list(range(len(page.layout_regions) - 1))
    assert count > 0
    assert page.raw_text == original
    assert page.text == page.layout_regions[-1].content


@pytest.mark.parametrize("mirror", [False, True])
def test_menu_does_not_claim_reading_in_an_independent_column(mirror: bool) -> None:
    page = _page(_NAV[:5])
    for region in page.layout_regions[:-1]:
        _, y, _, bottom = region.bbox
        region.bbox = (20, y, 120, bottom)
    reading = LayoutRegion((190, 280, 280, 305), "text", "0.8 mV")
    page.layout_regions.insert(2, reading)
    if mirror:
        for region in page.layout_regions:
            x, y, right, bottom = region.bbox
            region.bbox = 1000 - right, y, 1000 - x, bottom
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    assert SidebarFilter().clean(page)[1] == len(_NAV[:5])
    assert page.text.splitlines()[0] == reading.content


def test_repeated_anchors_require_separate_body_and_task_local_history() -> None:
    filter_ = SidebarFilter()
    filter_.clean(_page(_NAV))
    labels = _NAV[2:]
    next_page = _page(labels)
    assert SidebarFilter().clean(next_page) == ([], 0)
    assert filter_.clean(next_page)[1] == len(labels)
    assert filter_.clean(_page(list(reversed(labels)))) == ([], 0)
    standalone = _page(labels)
    standalone.layout_regions.pop()
    assert filter_.clean(standalone) == ([], 0)


def test_body_title_code_table_and_unmatched_menu_spelling_survive() -> None:
    # 同名标题和围栏代码里引用了同名菜单，清理不能删除它们。
    title = _NAV[2]
    table = "<table><tr><td>位置</td><td>读数</td></tr></table>"
    body = f"# {title}\n\n```text\n{_NAV[3]}\n```\n\n{table}"
    page = _page(_NAV, body=body)
    page.raw_text = page.raw_text.replace(_NAV[-1], _NAV[-1] + "更新", 1)
    assert SidebarFilter().clean(page)[1] == 4
    assert page.text.endswith(body)
    assert _NAV[-1] + "更新" in page.text
    assert page.text.count(title) == 2


def test_body_table_with_second_column_and_menu_like_labels_is_preserved() -> None:
    page = _page(_NAV, packed="table")
    region = page.layout_regions[0]
    region.content = region.content.replace("</td></tr>", "</td><td>数值</td></tr>")
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    assert SidebarFilter().clean(page) == ([], 0)
    assert page.text == page.raw_text


def _packed_right_outline() -> PageOCR:
    """合成左侧菜单、独立正文与被标成算法的右侧界面大纲。"""
    page = _page(_NAV, body="正文和代码保留。")
    page.layout_regions[-1].bbox = (320, 240, 730, 735)
    page.layout_regions.append(LayoutRegion(
        (780, 150, 970, 890), "algorithm",
        "大纲 🔍 ✏️\n" + "\n".join(f"导航章节 {i}" for i in range(10)),
    ))
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    return page


def test_packed_algorithm_outline_requires_paired_controls() -> None:
    page = _packed_right_outline()
    outline = page.layout_regions[-1].content
    selected, _ = SidebarFilter().clean(page)
    assert len(page.layout_regions) - 1 in selected
    assert outline not in page.text
    assert "正文和代码保留。" in page.text


def _cropped_outline_with_pp_evidence() -> tuple[PageOCR, list[TextLine]]:
    """裁图内只剩独立正文和大纲，左侧菜单已由同轮画布核对。"""
    page = _packed_right_outline()
    page.layout_regions = page.layout_regions[-2:]
    page.raw_text = "\n\n".join(region.content for region in page.layout_regions)
    evidence = [TextLine((800, 160, 900, 180), "大纲", 0.99)]
    evidence.extend(
        TextLine((800, 200 + 50 * i, 920, 225 + 50 * i), f"导航章节 {i}", 0.99)
        for i in range(10)
    )
    return page, evidence


def test_cropped_outline_requires_same_page_text_and_position_evidence() -> None:
    page, evidence = _cropped_outline_with_pp_evidence()
    original = page.raw_text
    assert SidebarFilter().clean(page) == ([], 0)
    assert page.text == original
    selected, count = SidebarFilter().clean(page, outline_evidence=evidence)
    assert selected == [1]
    assert count == 11
    assert "正文和代码保留。" in page.text
    assert "导航章节 0" not in page.text


@pytest.mark.parametrize("failure", ["too_few", "wrong_position", "overlap"])
def test_cropped_outline_keeps_ambiguous_content(failure: str) -> None:
    page, evidence = _cropped_outline_with_pp_evidence()
    if failure == "too_few":
        evidence = evidence[:7]
    elif failure == "wrong_position":
        evidence = [
            TextLine((10, 10, 20, 20), line.text, line.score) for line in evidence
        ]
    else:
        page.layout_regions.append(LayoutRegion((760, 100, 980, 900), "image", ""))
    assert SidebarFilter().clean(page, outline_evidence=evidence) == ([], 0)
    assert page.text == page.raw_text


def test_cropped_outline_preserves_same_text_in_body() -> None:
    page, evidence = _cropped_outline_with_pp_evidence()
    page.layout_regions.append(LayoutRegion((330, 400, 650, 430), "text", "导航章节 0"))
    page.raw_text += "\n\n导航章节 0"
    selected, count = SidebarFilter().clean(page, outline_evidence=evidence)
    assert selected == [1]
    assert count == 10
    assert page.text.count("导航章节 0") == 2


@pytest.mark.parametrize(
    "case", ["no_controls", "code", "unknown_icons", "repeated_label"],
)
def test_packed_algorithm_outline_keeps_ambiguous_content(case: str) -> None:
    page = _packed_right_outline()
    outline = page.layout_regions[-1]
    if case == "no_controls":
        page.layout_regions = page.layout_regions[-2:]
    elif case == "code":
        outline.content += "\nkey = 42;"
    elif case == "repeated_label":
        outline.content = "大纲 🔍 ✏️\n" + "\n".join(["相同标签"] * 10)
    else:
        outline.content = outline.content.replace("🔍 ✏️", "⚠️")
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    SidebarFilter().clean(page)
    assert outline.content in page.text


def _merged_control_navigation() -> PageOCR:
    """合成控件表与分块识别的侧栏，正文和数据表位于独立主栏。"""
    controls = (
        "<table><tr><td>Q 搜索</td><td>⌘+J</td><td>+</td></tr>"
        "<tr><td colspan='3'>▣ 首页</td></tr>"
        "<tr><td colspan='2'>▣ 目录</td><td>☰</td></tr></table>"
    )
    menu = "\n".join(f"目录项目 {number}..." for number in range(6))
    rows = "".join(f"<tr><td>配置项 {number}</td></tr>" for number in range(8))
    data = "<table><tr><td>通道</td><td>3.3 V</td></tr></table>"
    body = "实际正文的两个记录必须保留。"
    regions = [
        LayoutRegion((10, 120, 240, 230), "table", controls),
        LayoutRegion((60, 245, 190, 270), "paragraph_title", "目录标题"),
        LayoutRegion((40, 280, 90, 300), "paragraph_title", "分类"),
        LayoutRegion((50, 320, 230, 640), "text", menu),
        LayoutRegion((40, 650, 80, 680), "paragraph_title", "配置"),
        LayoutRegion((1, 680, 230, 990), "table", f"<table>{rows}</table>"),
        LayoutRegion((310, 180, 710, 920), "text", body),
        LayoutRegion((310, 930, 710, 980), "table", data),
    ]
    text = "\n\n".join(region.content for region in regions)
    return PageOCR(Path("sample.png"), (1000, 1000), text, layout_regions=regions)


def test_merged_ui_controls_seed_navigation_without_removing_body() -> None:
    page = _merged_control_navigation()
    original = page.raw_text
    expected_body = page.layout_regions[-2].content
    expected_table = page.layout_regions[-1].content
    indices, removed = SidebarFilter().clean(page)
    assert indices == list(range(6))
    assert removed > 0
    assert page.text == f"{expected_body}\n\n{expected_table}"
    assert page.raw_text == original


@pytest.mark.parametrize("confirmed", [False, True])
def test_outline_title_with_extra_text_needs_full_line_support(confirmed: bool) -> None:
    page, evidence = _cropped_outline_with_pp_evidence()
    heading = "大纲 实验剂量 5mg"
    region = page.layout_regions[-1]
    region.content = heading + "\n" + region.content.split("\n", 1)[1]
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    if confirmed:
        evidence[0] = TextLine(evidence[0].bbox, heading, 0.99)
    sidebar = SidebarFilter()
    assert sidebar.clean(page, outline_evidence=evidence) == ([1], 10 + int(confirmed))
    assert (heading in page.text) is not confirmed
    assert sidebar.unverified_outline_lines == int(not confirmed)


@pytest.mark.parametrize(("vl", "pp"), [
    ("电压 5 mV", "电压 5 MV"), ("> 5 mg", "5 mg"), ("A ≥ 5", "a ≥ 5"),
    ("阈值 5 mg\n阈值 5 mg", "阈值 5 mg"),
])
def test_outline_requires_exact_and_unique_support_per_line(vl: str, pp: str) -> None:
    page, evidence = _cropped_outline_with_pp_evidence()
    page.layout_regions[-1].content += "\n" + vl
    page.raw_text = "\n\n".join(region.content for region in page.layout_regions)
    evidence.append(TextLine((810, 765, 910, 775), pp, 0.99))
    sidebar = SidebarFilter()
    selected, count = sidebar.clean(page, outline_evidence=evidence)
    assert selected == [1]
    assert vl in page.text
    assert count == 11
    assert sidebar.unverified_outline_lines == len(vl.splitlines())


@pytest.mark.parametrize("kind", ["low_score", "same_position"])
def test_outline_needs_independent_reliable_positions(kind: str) -> None:
    page, evidence = _cropped_outline_with_pp_evidence()
    for line in evidence:
        if kind == "low_score":
            line.score = 0.01
        else:
            line.bbox = evidence[0].bbox
    assert SidebarFilter().clean(page, outline_evidence=evidence) == ([], 0)
    assert page.text == page.raw_text


@pytest.mark.parametrize("context", [
    "<pre>\n{line}\n</pre>", "1. ~~~\n   {line}\n   ~~~",
    "$$\n{line}\n$$", "例 $x\n{line}\n+y$ 结束",
    "例 `x\n{line}\n尾`", "前文\u2028{line}", "前文\u2029{line}", "前文\x85{line}",
])
def test_unique_outline_text_inside_an_example_is_preserved(context: str) -> None:
    page, evidence = _cropped_outline_with_pp_evidence()
    code = context.format(line="导航章节 0")
    page.raw_text = page.raw_text.replace("导航章节 0", code)
    SidebarFilter().clean(page, outline_evidence=evidence)
    assert code in page.text


def test_cropped_outline_keeps_lines_not_supported_by_pp() -> None:
    """整块大纲中的额外短文本不能只因多数标签匹配而被删除。"""
    page, evidence = _cropped_outline_with_pp_evidence()
    page.layout_regions[-1].content += "\n测量值 123"
    page.raw_text = "\n\n".join(region.content for region in page.layout_regions)
    selected, count = SidebarFilter().clean(page, outline_evidence=evidence)
    assert selected == [1]
    assert count == 11
    assert "测量值 123" in page.text


def test_merged_table_with_data_is_not_a_navigation_control() -> None:
    page = _merged_control_navigation()
    region = page.layout_regions[0]
    region.content = region.content.replace("<td>+</td>", "<td>3.3 V</td>")
    page.raw_text = "\n\n".join(item.content for item in page.layout_regions)
    assert SidebarFilter().clean(page) == ([], 0)
    assert page.text == page.raw_text


def test_merged_controls_also_in_main_content_are_preserved() -> None:
    page = _merged_control_navigation()
    table = page.layout_regions[0].content
    page.layout_regions.append(LayoutRegion((310, 10, 710, 100), "table", table))
    page.raw_text += "\n\n" + table
    SidebarFilter().clean(page)
    assert page.text.count(table) == 2


def test_merged_control_with_changed_span_is_not_removed() -> None:
    page = _merged_control_navigation()
    original = page.layout_regions[0].content
    changed = original.replace("colspan='3'", "colspan='2'", 1)
    page.raw_text = page.raw_text.replace(original, changed, 1)
    SidebarFilter().clean(page)
    assert changed in page.text


def _two_column_navigation() -> PageOCR:
    """合成含空图标列及单元格换行的完整界面菜单表。"""
    labels = ["首页", "搜索", "目录", "条目甲", "条目乙\n条目丙", "条目丁"]
    symbols = ["", "+", "三", "", "", ""]
    rows = "".join(
        f"<tr><td>{label}</td><td>{symbol}</td></tr>"
        for label, symbol in zip(labels, symbols, strict=True)
    )
    page = _page([], packed="table", body="与菜单相邻的正文。")
    page.layout_regions[0].content = f"<table>{rows}</table>"
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    return page


def test_multiline_two_column_ui_table_is_removed_atomically() -> None:
    page = _two_column_navigation()
    original = page.raw_text
    indices, count = SidebarFilter().clean(page)
    assert (indices, count) == ([0], len(page.layout_regions[0].content.splitlines()))
    assert page.text == page.layout_regions[-1].content
    assert page.raw_text == original


def test_two_column_navigation_does_not_claim_body_values_or_fenced_copy() -> None:
    page = _two_column_navigation()
    sidebar = page.layout_regions[0].content
    body_table = sidebar.replace("<td>+</td>", "<td>2</td>")
    page.layout_regions[-1].content += "\n\n" + body_table
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    assert SidebarFilter().clean(page) == (
        [0], len(page.layout_regions[0].content.splitlines()),
    )
    assert body_table in page.text

    duplicate = _two_column_navigation()
    duplicate.layout_regions[-1].content += "\n\n```html\n" + sidebar + "\n```"
    duplicate.raw_text = "\n\n".join(r.content for r in duplicate.layout_regions)
    assert SidebarFilter().clean(duplicate)[1] == 0
    assert duplicate.text == duplicate.raw_text


def test_ui_table_with_nonempty_data_column_is_preserved() -> None:
    page = _two_column_navigation()
    region = page.layout_regions[0]
    region.content = region.content.replace("<td></td>", "<td>度量值</td>", 1)
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    assert SidebarFilter().clean(page) == ([], 0)


def _paired_outline_table() -> PageOCR:
    page = _two_column_navigation()
    labels = ["大纲", *[f"章节条目 {i}" for i in range(10)]]
    rows = "".join(f"<tr><td>{label}</td></tr>" for label in labels)
    page.layout_regions.append(LayoutRegion(
        (850, 120, 990, 800), "table", f"<table>{rows}</table>",
    ))
    page.layout_regions[1].bbox = (320, 200, 790, 735)
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    return page


def test_outline_table_requires_same_page_navigation_and_preserves_body() -> None:
    page = _paired_outline_table()
    body = page.layout_regions[1].content
    indices, count = SidebarFilter().clean(page)
    assert indices == [0, 2]
    assert count > 0
    assert page.text.rstrip() == body

    standalone = _paired_outline_table()
    standalone.layout_regions.pop(0)
    standalone.raw_text = "\n\n".join(r.content for r in standalone.layout_regions)
    assert SidebarFilter().clean(standalone) == ([], 0)


def test_outline_inside_figure_is_not_removed_even_with_opposite_navigation() -> None:
    page = _paired_outline_table()
    outline = page.layout_regions[-1]
    page.layout_regions.append(LayoutRegion(outline.bbox, "image", ""))
    indices, _ = SidebarFilter().clean(page)
    assert indices == [0]
    assert outline.content in page.text


def test_compact_outline_lines_need_separate_same_page_ui_evidence() -> None:
    page = _two_column_navigation()
    page.layout_regions[1].bbox = (320, 200, 790, 735)
    labels = ["大纲二", *[f"章节条目 {i}" for i in range(10)]]
    page.layout_regions.extend(
        LayoutRegion((850, 110 + 40 * i, 960, 138 + 40 * i), "text", label)
        for i, label in enumerate(labels)
    )
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    indices, _ = SidebarFilter().clean(page)
    assert indices == [0, *range(2, 13)]
    assert page.text.rstrip() == page.layout_regions[1].content

    page = _right_outline("大纲二")
    assert SidebarFilter().clean(page) == ([], 0)


def test_compact_outline_cannot_borrow_heading_inside_illustration() -> None:
    page = _two_column_navigation()
    page.layout_regions[1].bbox = (320, 200, 790, 735)
    labels = ["大纲二", *[f"章节条目 {i}" for i in range(10)]]
    page.layout_regions.extend(
        LayoutRegion((850, 110 + 40 * i, 960, 138 + 40 * i), "text", label)
        for i, label in enumerate(labels)
    )
    heading = page.layout_regions[2]
    page.layout_regions.append(LayoutRegion(heading.bbox, "image", ""))
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions if r.content)
    indices, _ = SidebarFilter().clean(page)
    assert indices == [0]
    assert all(label in page.text for label in labels)


def test_existing_outline_evidence_still_removes_leading_ui_buttons() -> None:
    page = _two_column_navigation()
    page.layout_regions[1].bbox = (320, 200, 790, 735)
    labels = ["分享", "编辑", "大纲：≡", *[f"章节条目 {i}" for i in range(9)]]
    page.layout_regions.extend(
        LayoutRegion((850, 100 + 40 * i, 960, 128 + 40 * i), "text", label)
        for i, label in enumerate(labels)
    )
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    indices, _ = SidebarFilter().clean(page)
    assert indices == [0, *range(2, 14)]
    assert page.text.rstrip() == page.layout_regions[1].content


def test_compact_outline_finds_title_below_several_toolbar_items() -> None:
    page = _two_column_navigation()
    page.layout_regions[1].bbox = (320, 200, 790, 735)
    toolbar = ["操作项甲", "操作项乙", "操作项丙"]
    labels = ["大纲二", *[f"章节条目 {i}" for i in range(10)]]
    positions = [40, 65, 90, *[115 + 40 * i for i in range(len(labels))]]
    page.layout_regions.extend(
        LayoutRegion((850, y, 960, y + 20), "text", label)
        for label, y in zip(toolbar + labels, positions, strict=True)
    )
    page.raw_text = "\n\n".join(r.content for r in page.layout_regions)
    indices, _ = SidebarFilter().clean(page)
    assert indices == [0, *range(5, 16)]
    assert all(label in page.text for label in toolbar)
    assert all(label not in page.text for label in labels)


def test_embedded_ui_illustration_is_part_of_body() -> None:
    page = _page(_NAV)
    page.layout_regions.append(LayoutRegion((10, 180, 260, 600), "image", ""))
    filter_ = SidebarFilter()
    assert filter_.clean(page) == ([], 0)
    assert page.text == page.raw_text


def test_two_column_chapter_contents_have_no_menu_evidence() -> None:
    labels = ["目录", "仪器选择", "频率响应", "观测方法", "误差分析", "结果比较"]
    page = _page(labels)
    assert SidebarFilter().clean(page) == ([], 0)


def test_icon_home_and_contents_can_identify_navigation() -> None:
    items = ["🔓 首页", "目录", *[f"流程条目 {i}" for i in range(5)]]
    page = _page(items)
    assert SidebarFilter().clean(page)[1] == len(items)
    assert page.text == page.layout_regions[-1].content


def _right_outline(title: str) -> PageOCR:
    entries = [title, *[f"检查步骤 {i}" for i in range(8)]]
    regions = [
        LayoutRegion((830, 200 + 40*i, 970, 225 + 40*i), "text", value)
        for i, value in enumerate(entries)
    ]
    # 正文靠近大纲但不与大纲同栏；它在纵向上夹在菜单项中。
    regions.append(LayoutRegion((700, 280, 770, 305), "text", "相邻的正文标签"))
    regions.append(LayoutRegion((30, 240, 680, 735), "text", "正文中的仪器参数。"))
    text = "\n\n".join(r.content for r in regions)
    return PageOCR(Path("outline.png"), (1000, 1000), text, layout_regions=regions)


def test_right_outline_keeps_nearby_independent_body() -> None:
    page = _right_outline("大纲：≡")
    indices, count = SidebarFilter().clean(page)
    assert indices == list(range(9))
    assert count == 9
    assert page.text == "相邻的正文标签\n\n正文中的仪器参数。"


def test_indented_outline_items_need_only_overlap_the_heading() -> None:
    page = _right_outline("大纲：≡")
    for i, region in enumerate(page.layout_regions[1:9]):
        _, top, _, bottom = region.bbox
        region.bbox = (845, top, 880, bottom) if i % 2 else (895, top, 945, bottom)
    assert SidebarFilter().clean(page) == (list(range(9)), 9)
    assert page.layout_regions[9].content in page.text


def test_right_outline_keeps_a_title_also_present_in_body() -> None:
    page = _right_outline("大纲：≡")
    title = page.layout_regions[1].content
    page.layout_regions.append(LayoutRegion((80, 500, 400, 525), "text", title))
    page.raw_text += "\n\n" + title
    assert SidebarFilter().clean(page)[1] == 8
    assert page.text.count(title) == 2


def test_outline_cue_does_not_classify_a_left_document_column() -> None:
    page = _right_outline("大纲：≡")
    for region in page.layout_regions:
        x, y, end, bottom = region.bbox
        region.bbox = 1000 - end, y, 1000 - x, bottom
    assert SidebarFilter().clean(page) == ([], 0)


@pytest.mark.parametrize("title", ["大纲", "大纲：", "目录"])
def test_plain_outline_heading_alone_does_not_prove_ui(title: str) -> None:
    page = _right_outline(title)
    assert SidebarFilter().clean(page) == ([], 0)
    assert page.text == page.raw_text


def test_controls_inside_illustration_cannot_classify_nearby_captions() -> None:
    page = _page(_NAV)
    first, second = page.layout_regions[:2]
    page.layout_regions.append(LayoutRegion(
        (10, first.bbox[1], 260, second.bbox[3]), "image", "",
    ))
    assert SidebarFilter().clean(page) == ([], 0)
    assert page.text == page.raw_text


@pytest.mark.parametrize("pdf", [True, False])
async def test_published_document_and_quality_report(
    tmp_path: Path, pdf: bool, stub_canvas_stages: None,
) -> None:
    """正常入口在归并前清理，输出正文干净，原始布局与质量报告仍能审计。"""
    source, output = tmp_path / "in", tmp_path / "out"
    source.mkdir()
    if pdf:
        (source / ".render_done.json").write_text("{}")
    page = _page(_NAV)
    page.image_path = source / page.image_path
    Image.new("RGB", page.image_size, "white").save(page.image_path)
    page.geometry_image_path = page.image_path
    page.coordinate_space = "input"
    page.geometry_sha256 = hashlib.sha256(page.image_path.read_bytes()).hexdigest()
    engine = AsyncMock()
    engine.ocr.return_value = page
    pipeline = Pipeline(PipelineConfig(
        llm=LLMConfig(model="", enable_gap_fill=False),
        ocr=OCRConfig(paddle_pipeline="vl", enable_content_crop=False),
    ))
    pipeline.set_ocr_engine(engine)
    try:
        result = await pipeline.process_many(source, output)
    finally:
        await pipeline.shutdown()
    assert page.layout_regions[-1].content in result.output_path.read_text()
    report = json.loads((output / ".quality_report.json").read_text())
    if pdf:
        assert not (output / ".ppvl_runs").exists()
        assert all(s in result.markdown for s in _NAV)
        assert all(i["code"] != "cleaner.sidebar_navigation" for i in report["issues"])
        return
    assert any(item["code"] == "ppvl.audit" for item in report["issues"])
    assert all(s not in result.markdown for s in _NAV)
    issue = next(
        i for i in report["issues"] if i["code"] == "cleaner.sidebar_navigation"
    )
    assert issue["metadata"]["removed_lines"] == len(_NAV)
    assert issue["metadata"]["region_indices"] == list(range(len(_NAV)))
