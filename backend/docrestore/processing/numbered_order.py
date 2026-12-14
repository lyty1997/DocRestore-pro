# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""用同页编号和版面证据修正可唯一定位的列表错序。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from markdown_it import MarkdownIt

if TYPE_CHECKING:
    from docrestore.models import LayoutRegion, PageOCR

_NUMBERED = re.compile(r"^\s*(\d{1,3})[.、)]\s+\S")
_PARSER = MarkdownIt("commonmark").enable("table")
_PROTECTED = {"fence", "code_block", "html_block", "table_open"}


def repair_numbered_order(page: PageOCR) -> tuple[int, int]:
    """修正连续倒序且正文唯一映射的列表对，返回修正数和待核数。"""
    regions = list(page.layout_regions)
    text = page.text
    corrected = 0
    unresolved = 0
    for index in range(len(regions) - 1):
        left, right = regions[index:index + 2]
        if not _is_inverted_pair(left, right, page.image_size):
            continue
        start = text.find(left.content)
        following = text.find(right.content)
        if (not left.content or not right.content
                or text.count(left.content) != 1 or text.count(right.content) != 1
                or start < 0 or following < start + len(left.content)):
            unresolved += 1
            continue
        between = text[start + len(left.content):following]
        if between.strip():
            unresolved += 1
            continue
        end = following + len(right.content)
        spans = _paragraph_spans(text, start, end)
        if spans is None:
            continue
        if not {(start, start + len(left.content)), (following, end)} <= spans:
            unresolved += 1
            continue
        text = (
            text[:start] + right.content + between + left.content + text[end:]
        )
        regions[index], regions[index + 1] = right, left
        corrected += 1
    if corrected:
        page.cleaned_text = text
        page.layout_regions = regions
    return corrected, unresolved


def _is_inverted_pair(
    first: LayoutRegion, second: LayoutRegion, image_size: tuple[int, int],
) -> bool:
    if first.label != "text" or second.label != "text":
        return False
    first_num = _NUMBERED.match(first.content)
    second_num = _NUMBERED.match(second.content)
    if first_num is None or second_num is None:
        return False
    if int(first_num[1]) != int(second_num[1]) + 1:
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
    first_line = text.count("\n", 0, start)
    last_line = text.count("\n", 0, end) + 1
    lines = text.split("\n")
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    spans: set[tuple[int, int]] = set()
    for token in _PARSER.parse(text):
        if token.map is None:
            continue
        lo, hi = token.map
        if lo >= last_line or first_line >= hi:
            continue
        if token.type in _PROTECTED:
            return None
        # 列表内部段落可能只是首段，必须连同续行、嵌套项一起核对。
        if (token.type == "list_item_open" and token.level == 1
                or token.type == "paragraph_open" and token.level == 0):
            if hi > len(lines):
                continue
            while hi > lo and not lines[hi - 1].strip():
                hi -= 1
            if hi > lo:
                stop = offsets[hi] - 1 - int(lines[hi - 1].endswith("\r"))
                spans.add((offsets[lo], stop))
    return spans
