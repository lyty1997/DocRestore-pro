# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""从原始 Markdown 和 HTML 恢复物理表格，再与现有导出网格交叉核对。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

from markdown_it.token import Token

from docrestore.output.exporters.html_table import (
    RawCell, build_grid, grid_dimensions, parse_one_table,
)

from .spans import Cell, Lines, Span, Table

_MAX_AREA = 100_000


class AmbiguousTable(ValueError):
    """结构不能唯一还原，调用方只保留整表锚点。"""


@dataclass
class Physical:
    element: Span
    value: Span
    header: bool
    row_header: bool = False


def _bounded(rows: list[list[RawCell]], spans: list[list[Physical]]) -> None:
    if not rows or len(rows) != len(spans):
        raise AmbiguousTable
    area = 0
    for i, row in enumerate(rows):
        if not row or len(row) != len(spans[i]):
            raise AmbiguousTable
        for _, height, width in row:
            area += height * width
            if i + height > len(rows) or area > _MAX_AREA:
                raise AmbiguousTable


def _occupied(
    rows: list[list[RawCell]],
) -> tuple[list[list[int]], list[tuple[int, int]]]:
    cells, merges = build_grid(rows)
    height, width = grid_dimensions(cells, merges)
    if height * width > _MAX_AREA:
        raise AmbiguousTable
    grid = [[0] * width for _ in range(height)]
    positions = list(cells)
    raw = [item for row in rows for item in row]
    for n, ((r, c), (_, h, w)) in enumerate(zip(positions, raw, strict=True), 1):
        for i in range(r, r + h):
            for j in range(c, c + w):
                if grid[i][j]:
                    raise AmbiguousTable
                grid[i][j] = n
    if any(0 in row for row in grid):
        raise AmbiguousTable
    return grid, positions


def _build(rows: list[list[RawCell]], spans: list[list[Physical]]) -> Table:
    _bounded(rows, spans)
    grid, positions = _occupied(rows)
    head = 0
    for line in spans:
        if not all(item.header and not item.row_header for item in line):
            break
        head += 1
    raw = [cell for row in rows for cell in row]
    physical = [cell for row in spans for cell in row]
    if head * len(physical) > 10 * _MAX_AREA:
        raise AmbiguousTable
    row_keys: list[list[int]] = []
    for i, occupied in enumerate(grid):
        declared = [number for number in dict.fromkeys(occupied)
                    if physical[number - 1].row_header]
        row_keys.append(declared or ([occupied[0]] if head and i >= head else []))
    if sum(len(keys) for keys in row_keys) * len(grid[0]) > 10 * _MAX_AREA:
        raise AmbiguousTable
    result: list[Cell] = []
    for n, (r, c) in enumerate(positions):
        item = physical[n]
        _, h, w = raw[n]
        # 贯穿表头和数据区的格子无法唯一归类。
        if r < head < r + h:
            raise AmbiguousTable
        headers = dict.fromkeys(
            grid[i][j] for i in range(min(head, r)) for j in range(c, c + w)
        )
        keys = dict.fromkeys(
            number for i in range(r, r + h) for number in row_keys[i]
            if not item.header and number != n + 1
        )
        result.append(Cell(
            number=n + 1, row=r + 1, column=c + 1, rowspan=h, colspan=w,
            element=item.element, value=item.value, header=item.header,
            headers=list(headers), row_keys=list(keys),
        ))
    return Table(cells=result, grid=grid)


def _columns(raw: bytes) -> list[tuple[int, int]]:
    """遵循 markdown-it 的转义竖线规则，用原字节而非解除转义后的文本计数。"""
    bars = [m.start() for m in re.finditer(rb"(?<!\\)\|", raw)]
    starts = [0, *(p + 1 for p in bars)]
    ends = [*bars, len(raw)]
    intervals = list(zip(starts, ends, strict=True))
    if intervals and not raw[:intervals[0][1]].strip():
        intervals.pop(0)
    if intervals and not raw[intervals[-1][0]:].strip():
        intervals.pop()
    return intervals


def markdown_table(
    lines: Lines, tokens: list[Token],
) -> Table:
    """逐行核对语法单元数。补齐或截断的语法行不提供看似精确的列。"""
    rows: list[list[RawCell]] = []
    cells: list[list[Physical]] = []
    values: list[tuple[int, int]] = []
    base = 0
    for token in tokens:
        if token.type == "tr_open" and token.map:
            span = lines.rows(*token.map)
            # 容器前缀不属于首个单元格。按实际原文后缀复核，保留 UTF-8 字节坐标。
            row = token.meta.get("source_row")
            if not isinstance(row, str) or not lines.read(span).endswith(row):
                raise AmbiguousTable
            raw_row = row.encode()
            base = span.end - len(raw_row)
            values = _columns(raw_row)
            rows.append([])
            cells.append([])
        elif token.type == "inline":
            if not rows or len(rows[-1]) >= len(values):
                raise AmbiguousTable
            a, b = values[len(rows[-1])]
            element = lines.span(base + a, base + b)
            raw = lines.read(element)
            if raw.replace(r"\|", "|").strip() != token.content:
                raise AmbiguousTable
            start = element.start + len(raw[:len(raw) - len(raw.lstrip())].encode())
            value = lines.span(start, start + len(raw.strip().encode()))
            rows[-1].append((token.content, 1, 1))
            cells[-1].append(Physical(element, value, len(rows) == 1))
        elif token.type == "tr_close" and len(rows[-1]) != len(values):
            raise AmbiguousTable
    return _build(rows, cells)


class _Tags(HTMLParser):
    def __init__(self, lines: Lines, span: Span, html: str) -> None:
        super().__init__(convert_charrefs=False)
        self.source = lines
        self.base = span.start
        self.html = html
        self.line_offsets = [0, *(m.end() for m in re.finditer("\n", html))]
        self.cursor = 0
        self.byte_cursor = self.base
        self.inside = False
        self.finished = False
        self.head = False
        self.row = False
        self.cell: tuple[str, int, int, bool] | None = None
        self.rows: list[list[Physical]] = []
        self.number = 0
        self.header_ids: dict[str, int | None] = {}
        self.explicit: dict[int, list[str]] = {}
        self.row_headers: set[int] = set()

    def _position(self) -> tuple[int, int]:
        row, column = self.getpos()
        current = self.line_offsets[row - 1] + column
        self.byte_cursor += len(self.html[self.cursor:current].encode())
        self.cursor = current
        return current, self.byte_cursor

    def _attributes(self, attrs: list[tuple[str, str | None]]) -> bool:
        values = dict(attrs)
        if len(values) != len(attrs):
            raise AmbiguousTable
        for name in ("rowspan", "colspan"):
            value = values.get(name, "1")
            if not value or not re.fullmatch(r"[1-9][0-9]{0,4}", value.strip()):
                raise AmbiguousTable
        scope = (values.get("scope") or "").lower()
        if scope not in ("", "row", "col"):
            # 行组与列组的范围不能用单格所占的行列近似。
            raise AmbiguousTable
        self.number += 1
        if "headers" in values:
            self.explicit[self.number] = (values["headers"] or "").split()
        if scope == "row":
            self.row_headers.add(self.number)
        return scope == "row"

    def resolve_headers(self, table: Table) -> None:
        """显式关联覆盖位置推断，引用必须唯一指向同表内的其他 th。"""
        for number, names in self.explicit.items():
            cell = table.cells[number - 1]
            cell.headers.clear()
            cell.row_keys.clear()
            for name in dict.fromkeys(names):
                target = self.header_ids.get(name)
                if not target or target == number:
                    raise AmbiguousTable
                if target in self.row_headers:
                    cell.row_keys.append(target)
                else:
                    cell.headers.append(target)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if name := dict(attrs).get("id"):
            self.header_ids[name] = (
                self.number + 1 if tag == "th" and name not in self.header_ids else None
            )
        if tag == "table":
            if self.inside or self.finished:
                raise AmbiguousTable
            self.inside = True
        elif tag == "thead":
            self.head = True
        elif tag == "tr":
            if not self.inside or self.row:
                raise AmbiguousTable
            self.row = True
            self.rows.append([])
        elif tag in ("td", "th"):
            if not self.row or self.cell is not None:
                raise AmbiguousTable
            _, start = self._position()
            value = start + len((self.get_starttag_text() or "").encode())
            self.cell = tag, start, value, self._attributes(attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            if not self.inside or self.row:
                raise AmbiguousTable
            self.inside, self.finished = False, True
        elif tag == "thead":
            self.head = False
        elif tag == "tr":
            if not self.row or self.cell:
                raise AmbiguousTable
            self.row = False
        elif tag in ("td", "th"):
            self._end_cell(tag)

    def _end_cell(self, tag: str) -> None:
        if not self.cell or self.cell[0] != tag:
            raise AmbiguousTable
        _, start, value, row_header = self.cell
        char, end = self._position()
        close = self.html.find(">", char)
        if close < 0 or self.html[char:close].lower().strip() != "</" + tag:
            raise AmbiguousTable
        stop = end + len(self.html[char:close + 1].encode())
        self.rows[-1].append(Physical(
            element=self.source.span(start, stop), value=self.source.span(value, end),
            header=tag == "th" or self.head, row_header=row_header,
        ))
        self.cell = None


def html_table(lines: Lines, span: Span) -> Table:
    html = lines.read(span)
    parser = _Tags(lines, span, html)
    parser.feed(html)
    parser.close()
    if not parser.finished or parser.cell is not None or parser.inside:
        raise AmbiguousTable
    table = _build(parse_one_table(html), parser.rows)
    parser.resolve_headers(table)
    return table
