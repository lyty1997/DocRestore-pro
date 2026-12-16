# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""用同页编号和版面证据修正可唯一定位的列表错序。"""

from __future__ import annotations

import re
from itertools import accumulate
from typing import TYPE_CHECKING

from markdown_it import MarkdownIt

from docrestore.output.markdown_refs import (
    configure_markdown, html_example_ranges, markdown_lines,
)

if TYPE_CHECKING:
    from docrestore.models import LayoutRegion, PageOCR

_NUMBERED = re.compile(r"^\s*(\d{1,3})([.、)])\s+\S")
_PARSER = configure_markdown(MarkdownIt("commonmark").enable("table"))
_PROTECTED = {"fence", "code_block", "html_block", "table_open", "math_flow"}


def repair_numbered_order(page: PageOCR) -> tuple[int, int]:
    """逐组核对倒序项，返回已修正和待复核的相邻边界数。"""
    regions = list(page.layout_regions)
    text = page.text
    corrected = unresolved = 0
    index = 0
    while index + 1 < len(regions):
        first = index
        while index + 1 < len(regions) and _is_inverted_pair(
            regions[index], regions[index + 1], page.image_size,
        ):
            index += 1
        length = index - first
        index += 1
        if not length:
            continue
        group = regions[first:index]
        bounds = _locate_group(text, group)
        if not bounds:
            unresolved += length
            continue
        spans = _paragraph_spans(text, bounds[0][0], bounds[-1][1])
        if spans is None:
            continue
        if not spans.issuperset(bounds):
            unresolved += length
            continue
        # 从后向前替换各项，保持分隔和前置字节位置不变。
        for (start, stop), item in zip(reversed(bounds), group, strict=True):
            text = text[:start] + item.content + text[stop:]
        regions[first:index] = reversed(group)
        corrected += length
    if corrected:
        page.cleaned_text = text
        page.layout_regions = regions
    return corrected, unresolved


def _locate_group(
    text: str, group: list[LayoutRegion],
) -> list[tuple[int, int]]:
    """整段都要可唯一定位，按版面序列紧邻出现，不在残段上局部交换。"""
    result: list[tuple[int, int]] = []
    for region in group:
        start = text.find(region.content)
        if start < 0 or text.rfind(region.content) != start:
            return []
        if result:
            previous = result[-1][1]
            if start < previous or text[previous:start].strip():
                return []
        result.append((start, start + len(region.content)))
    return result


def _is_inverted_pair(
    first: LayoutRegion, second: LayoutRegion, image_size: tuple[int, int],
) -> bool:
    if first.label != "text" or second.label != "text":
        return False
    first_num = _NUMBERED.match(first.content)
    second_num = _NUMBERED.match(second.content)
    if first_num is None or second_num is None:
        return False
    if first_num[2] != second_num[2] or int(first_num[1]) != int(second_num[1]) + 1:
        return False
    width, height = image_size
    x0, y0, x1, y1 = first.bbox
    a0, b0, a1, b1 = second.bbox
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
            and 0 <= a0 < a1 <= width and 0 <= b0 < b1 <= height):
        return False
    overlap = min(x1, a1) - max(x0, a0)
    return (
        b1 < y0 and abs(x0 - a0) <= 0.03 * width
        and overlap >= 0.5 * max(x1 - x0, a1 - a0)
    )


def _paragraph_spans(text: str, start: int, end: int) -> set[tuple[int, int]] | None:
    """按 Markdown 原文行界取完整列表项或独立段落。受保护结构不参与修正。"""
    if any(lo < end and start < hi for lo, hi in html_example_ranges(text)):
        return None
    lines = markdown_lines(text, keepends=True)
    offsets = [0, *accumulate(map(len, lines))]
    spans: set[tuple[int, int]] = set()
    for token in _PARSER.parse(text):
        if token.map is None:
            continue
        lo, hi = token.map
        if hi > len(lines) or offsets[lo] >= end or start >= offsets[hi]:
            continue
        if token.type in _PROTECTED:
            return None
        # 列表内部段落可能只是首段，必须连同续行、嵌套项一起核对。
        if (token.type == "list_item_open" and token.level == 1
                or token.type == "paragraph_open" and token.level == 0):
            while hi > lo and not lines[hi - 1].strip():
                hi -= 1
            if hi > lo:
                stop = offsets[hi - 1] + len(lines[hi - 1].rstrip("\r\n"))
                spans.add((offsets[lo], stop))
    return spans
