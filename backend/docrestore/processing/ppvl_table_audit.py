# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""用前置文字的视觉列核查 VL 表格，不推断或改写单元格。"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Literal

from docrestore.models import LayoutRegion
from docrestore.processing.ppvl_evidence import LineEvidence, PageEvidence
from docrestore.processing.preocr_experiment import Box

_IDENTIFIER = re.compile(r"[A-Z][A-Z0-9 ]{2,23}\Z")
_MAX_TABLE_CHARS = 500_000
_MAX_TABLE_CELLS = 1000
_MAX_TABLE_LINES = 1024
_MAX_GROUPS = 128


@dataclass(frozen=True)
class TableColumnClue:
    """画布上的可疑表格及作为证据的前置文字行索引。"""

    region_index: int
    bbox: Box
    line_indices: tuple[int, ...]
    code: Literal["table_column_disagreement", "table_column_check_unavailable"] = (
        "table_column_disagreement"
    )


@dataclass
class _Cell:
    row: int
    column: int
    width: int
    height: int
    text: str = ""


class _TableParser(HTMLParser):
    """保留表格单元格逻辑列；复杂或非法表格不参与判断。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.row = -1
        self.column = 0
        self.depth = 0
        self.in_row = False
        self.invalid = False
        self.limited = False
        self.occupied: dict[int, int] = {}
        self.cells: list[_Cell] = []
        self.current: _Cell | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self.depth += 1
            if self.depth > 1:
                self.invalid = True
        elif tag == "tr":
            if self.in_row or self.depth != 1:
                self.invalid = True
            self.in_row = True
            self.row += 1
            self.column = 0
            if self.row >= 1000:
                self.invalid = True
                self.limited = True
        elif tag in {"td", "th"}:
            self._start_cell(attrs)
        elif tag == "br" and self.current is not None:
            self.current.text += " "

    def _start_cell(self, attrs: list[tuple[str, str | None]]) -> None:
        if self.current is not None or not self.in_row:
            self.invalid = True
            return
        while self.occupied.get(self.column, 0) > self.row:
            self.column += 1
        values = dict(attrs)
        try:
            width = int(values.get("colspan") or "1")
            height = int(values.get("rowspan") or "1")
        except ValueError:
            self.invalid = True
            return
        if not (1 <= width <= 30 and 1 <= height <= 200
                and self.column + width <= 30
                and len(self.cells) < _MAX_TABLE_CELLS):
            self.invalid = True
            self.limited = True
            return
        start = self.column
        if any(self.occupied.get(col, 0) > self.row
               for col in range(start, start + width)):
            self.invalid = True
            return
        for col in range(start, start + width):
            self.occupied[col] = self.row + height
        self.current = _Cell(self.row, start, width, height)
        self.column += width

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"}:
            if self.current is None:
                self.invalid = True
            else:
                self.cells.append(self.current)
                self.current = None
        elif tag == "tr":
            if not self.in_row or self.current is not None:
                self.invalid = True
            self.in_row = False
        elif tag == "table":
            if self.in_row or self.current is not None:
                self.invalid = True
            self.depth -= 1
            if self.depth < 0:
                self.invalid = True

    def handle_data(self, data: str) -> None:
        if self.current is not None:
            self.current.text += f" {data} "


def _text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _identifier_pattern(identifier: str) -> re.Pattern[str]:
    """允许模型把相邻文件名和大写标识符粘连；不折叠大小写或数字。"""
    compact = identifier.replace(" ", "")
    body = r"\s*".join(re.escape(char) for char in compact)
    pattern = rf"(?<![A-Z0-9_]){body}(?![A-Z0-9_])"
    return re.compile(pattern)


def _inside(x: float, y: float, box: Box) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _separate_lines(items: list[tuple[int, LineEvidence]]) -> list[int]:
    """合并高度重叠的检测，防止同一条文字被算成多行。"""
    distinct: list[tuple[int, LineEvidence]] = []
    for index, line in sorted(items, key=lambda item: item[1].bbox[1]):
        if not distinct:
            distinct.append((index, line))
            continue
        previous = distinct[-1][1].bbox
        box = line.bbox
        previous_center = (previous[1] + previous[3]) / 2
        center = (box[1] + box[3]) / 2
        height = max(previous[3] - previous[1], box[3] - box[1])
        if center - previous_center >= height * 0.6:
            distinct.append((index, line))
    return [item[0] for item in distinct]


_TableLine = tuple[int, LineEvidence, float, float]


def _header_anchors(
    parser: _TableParser, table: Box, lines: list[_TableLine],
) -> list[tuple[float, float]] | None:
    heads = [cell for cell in parser.cells if cell.row == 0]
    if (len(heads) < 3 or any(cell.width != 1 or cell.height != 1 for cell in heads)
            or [cell.column for cell in heads] != list(range(len(heads)))):
        return None
    anchors: list[tuple[float, float]] = []
    for cell in heads:
        header = _text(cell.text)
        if not 2 <= len(header) <= 20:
            return None
        header_matches = [(x, y) for _, line, x, y in lines
                          if _text(line.text) == header
                          and y <= table[1] + (table[3] - table[1]) * 0.18]
        if len(header_matches) != 1:
            return None
        anchors.append(header_matches[0])
    if any(left[0] >= right[0]
           for left, right in zip(anchors, anchors[1:], strict=False)):
        return None
    ys = [y for _, y in anchors]
    if max(ys) - min(ys) > max(12, (table[3] - table[1]) * 0.025):
        return None
    return anchors


def _suspicious_columns(
    parser: _TableParser, lines: list[_TableLine], anchors: list[tuple[float, float]],
) -> list[tuple[int, ...]] | None:
    boundaries = [(left[0] + right[0]) / 2
                  for left, right in zip(anchors, anchors[1:], strict=False)]
    header_bottom = max(y for _, y in anchors)
    groups: dict[tuple[int, str], list[tuple[int, LineEvidence]]] = defaultdict(list)
    for index, line, x, y in lines:
        identifier = _text(line.text).replace(" ", "")
        if y <= header_bottom or not _IDENTIFIER.fullmatch(identifier):
            continue
        if any(line.bbox[0] < edge < line.bbox[2] for edge in boundaries):
            continue
        column = sum(x > edge for edge in boundaries)
        groups[column, identifier].append((index, line))
    if len(groups) > _MAX_GROUPS:
        return None

    suspicious: dict[int, list[list[int]]] = defaultdict(list)
    cells = [(cell, _text(cell.text)) for cell in parser.cells if cell.row > 0]
    for (column, identifier), items in groups.items():
        indices = _separate_lines(items)
        if len(indices) < 2:
            continue
        pattern = _identifier_pattern(identifier)
        same = other = 0
        for cell, text in cells:
            count = sum(1 for _ in pattern.finditer(text))
            if cell.column <= column < cell.column + cell.width:
                same += count
            else:
                other += count
        if same < len(indices) and other:
            suspicious[column].append(indices)
    return [
        tuple(sorted({i for group in entries for i in group}))
        for entries in suspicious.values() if len(entries) >= 2
    ]


def _table_clues(
    region_index: int, region: LayoutRegion, table: Box,
    evidence: PageEvidence, excluded: list[Box],
) -> list[TableColumnClue]:
    unavailable = TableColumnClue(
        region_index, table, (), "table_column_check_unavailable",
    )
    if len(region.content) > _MAX_TABLE_CHARS:
        return [unavailable]
    parser = _TableParser()
    parser.feed(region.content)
    parser.close()
    if parser.limited:
        return [unavailable]
    if (parser.invalid or parser.depth != 0 or parser.in_row
            or parser.current is not None):
        return []
    lines: list[_TableLine] = []
    for index, line in enumerate(evidence.lines):
        x = (line.bbox[0] + line.bbox[2]) / 2
        y = (line.bbox[1] + line.bbox[3]) / 2
        if (line.score >= 0.95 and _inside(x, y, table)
                and not any(_inside(x, y, box) for box in excluded)):
            lines.append((index, line, x, y))
        if len(lines) > _MAX_TABLE_LINES:
            return [unavailable]
    anchors = _header_anchors(parser, table, lines)
    if anchors is None:
        return []
    suspicious = _suspicious_columns(parser, lines, anchors)
    if suspicious is None:
        return [unavailable]
    return [TableColumnClue(region_index, table, indices) for indices in suspicious]


def find_table_column_clues(
    evidence: PageEvidence, crop: Box, regions: list[LayoutRegion], excluded: list[Box],
) -> list[TableColumnClue]:
    """仅对表头和多条重复标识符有明确证据的表格提出可追溯线索。"""
    clues = []
    for index, region in enumerate(regions):
        if region.label != "table":
            continue
        x0, y0, x1, y1 = region.bbox
        table = (x0 + crop[0], y0 + crop[1], x1 + crop[0], y1 + crop[1])
        clues.extend(_table_clues(index, region, table, evidence, excluded))
    return clues
