# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""同页列表错序的坐标、来源和受保护结构反例。"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.models import LayoutRegion, PageOCR
from docrestore.processing.numbered_order import repair_numbered_order


def _page(text: str = "3. 上项\n\n2. 下项") -> PageOCR:
    regions = [
        LayoutRegion((100, 300, 500, 330), "text", "3. 上项"),
        LayoutRegion((101, 250, 510, 280), "text", "2. 下项"),
    ]
    return PageOCR(Path("page.png"), (1000, 600), text, layout_regions=regions)


def test_repairs_only_unique_same_column_numbered_blocks() -> None:
    page = _page("标题\n\n3. 上项\n\n2. 下项\n\n结尾")
    assert repair_numbered_order(page) == (1, 0)
    assert page.text == "标题\n\n2. 下项\n\n3. 上项\n\n结尾"
    assert page.raw_text == "标题\n\n3. 上项\n\n2. 下项\n\n结尾"
    assert [region.bbox[1] for region in page.layout_regions] == [250, 300]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_numbered_items_following_a_table(newline: str) -> None:
    first = "<table><tr><td>表</td></tr></table>" + newline
    page = _page(first + "3. 上项" + newline * 2 + "2. 下项")
    assert repair_numbered_order(page) == (1, 0)
    assert page.text == first + "2. 下项" + newline * 2 + "3. 上项"


@pytest.mark.parametrize("partial", [True, False])
def test_reverse_sequence_is_verified_as_a_whole(partial: bool) -> None:
    page = _page("3. 上项\n\n2. 下项\n\n1. 首项" + ("续文" if partial else ""))
    page.layout_regions.append(LayoutRegion((100, 180, 500, 220), "text", "1. 首项"))
    positions = [r.bbox for r in page.layout_regions]
    corrected, unresolved = repair_numbered_order(page)
    if partial:
        assert corrected == 0
        assert unresolved > 0
        assert page.text == page.raw_text
        assert positions == [r.bbox for r in page.layout_regions]
    else:
        assert corrected > 0
        assert unresolved == 0
        assert page.text == "1. 首项\n\n2. 下项\n\n3. 上项"
        assert positions[::-1] == [r.bbox for r in page.layout_regions]


def test_distinct_list_markers_do_not_prove_a_shared_sequence() -> None:
    page = _page("3. 上项\n\n2) 下项")
    page.layout_regions[1].content = "2) 下项"
    assert repair_numbered_order(page) == (0, 0)
    assert page.text == page.raw_text


@pytest.mark.parametrize("text", [
    "~~~text\n3. 上项\n\n2. 下项\n~~~",
    "$$\n\n3. 上项\n\n2. 下项\n\n$$",
    "<code>\n\n3. 上项\n\n2. 下项\n\n</code>",
    "<div>\n3. 上项\n\n2. 下项\n</div>",
    "<table><tr><td>\n\n3. 上项\n\n2. 下项\n\n</td></tr></table>",
])
def test_literal_and_html_blocks_are_not_reordered(text: str) -> None:
    page = _page(text)
    assert repair_numbered_order(page) == (0, 0)
    assert page.text == text


def test_ambiguous_source_mapping_is_preserved_and_reported() -> None:
    page = _page("3. 上项\n\n2. 下项\n\n2. 下项")
    assert repair_numbered_order(page) == (0, 1)
    assert page.text == page.raw_text


@pytest.mark.parametrize("text", [
    "13. 上项\n\n2. 下项", "3. 上项\n\n2. 下项附注",
    "3. 上项\n2. 下项\n续行", "3. 上项\n2. 下项\n\n   同项下一段",
])
def test_partial_numbered_blocks_are_kept_for_review(text: str) -> None:
    page = _page(text)
    before = list(page.layout_regions)
    assert repair_numbered_order(page) == (0, 1)
    assert page.text == text
    assert page.layout_regions == before


def test_different_columns_and_intervening_content_are_not_reordered() -> None:
    page = _page()
    page.layout_regions[1].bbox = (550, 250, 960, 280)
    assert repair_numbered_order(page) == (0, 0)
    assert page.text == page.raw_text

    page = _page("3. 上项\n\n独立内容\n\n2. 下项")
    assert repair_numbered_order(page) == (0, 1)
    assert page.text == page.raw_text
