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


@pytest.mark.parametrize("text", [
    "~~~text\n3. 上项\n\n2. 下项\n~~~",
    "<div>\n3. 上项\n\n2. 下项\n</div>",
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
