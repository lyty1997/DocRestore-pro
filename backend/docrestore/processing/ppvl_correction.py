# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""基于同页 PP 文字行的保守表格局部纠错；调用方先校验证据来源。"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, replace
from html.parser import HTMLParser

from docrestore.models import LayoutRegion
from docrestore.output.markdown_refs import rendered_tables
from docrestore.processing.ppvl_evidence import LineEvidence, PageEvidence
from docrestore.processing.ppvl_table_audit import (
    TableColumnClue,
    _header_anchors,
    _inside,
    _separate_lines,
    _TableParser,
    _text,
    find_table_column_clues,
)
from docrestore.processing.preocr_experiment import Box

_TABLE = re.compile(r"<table\b[^>]*>(?P<body>.*?)</table>\Z", re.I | re.S)
_ROW = re.compile(r"<tr\b[^>]*>(?P<body>.*?)</tr>", re.I | re.S)
_CELL = re.compile(r"<t[dh]\b[^>]*>(?P<text>[^<>]*)</t[dh]>", re.I | re.S)
_IDENTIFIER = re.compile(r"[A-Z][A-Z0-9]{2,23}\Z")
_SOURCE_TEXT = re.compile(r"[A-Za-z0-9_. \-]{1,4096}\Z")
_FILE_TOKEN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.[A-Za-z0-9_]{1,12}\Z")
_MAX_LINES = 128


@dataclass(frozen=True)
class CorrectionAttempt:
    """单条异常的候选、证据及决定；HTML 仅写入私有证据目录。"""

    region_index: int
    line_indices: tuple[int, ...]
    status: str
    reason: str
    before: str = ""
    after: str = ""
    row: int = -1
    unmatched_line_indices: tuple[int, ...] = ()

    @property
    def before_sha256(self) -> str:
        return hashlib.sha256(self.before.encode()).hexdigest()

    @property
    def after_sha256(self) -> str:
        return hashlib.sha256(self.after.encode()).hexdigest()


@dataclass(frozen=True)
class CorrectionResult:
    """候选成稿和定位块；原始 VL 结果不被修改。"""

    text: str
    regions: list[LayoutRegion]
    attempts: list[CorrectionAttempt]


@dataclass(frozen=True)
class _SimpleTable:
    parser: _TableParser
    rows: list[re.Match[str]]
    cells: list[list[re.Match[str]]]


def _only_whitespace_between(text: str, matches: list[re.Match[str]]) -> bool:
    previous = 0
    for item in matches:
        if text[previous : item.start()].strip():
            return False
        previous = item.end()
    return not text[previous:].strip()


def _parse_table(table: str) -> _SimpleTable | None:
    """不处理嵌套标签、实体和非单元格内容，防止改动未知 HTML。"""
    if len(table) > 500_000 or "&" in table:
        return None
    outer = _TABLE.fullmatch(table)
    if outer is None:
        return None
    body = outer.group("body")
    rows = list(_ROW.finditer(body))
    if not rows or len(rows) > 200 or not _only_whitespace_between(body, rows):
        return None
    cells = [list(_CELL.finditer(row.group("body"))) for row in rows]
    if any(
        not row or not _only_whitespace_between(match.group("body"), row)
        for match, row in zip(rows, cells, strict=True)
    ):
        return None
    parser = _TableParser()
    parser.feed(table)
    parser.close()
    if (
        parser.invalid
        or parser.limited
        or parser.depth
        or parser.in_row
        or parser.current is not None
        or len(parser.cells) != sum(map(len, cells))
    ):
        return None
    return _SimpleTable(parser, rows, cells)


def _signature(table: _SimpleTable) -> list[tuple[int, int, int, int, str]]:
    return [
        (c.row, c.column, c.width, c.height, _text(c.text)) for c in table.parser.cells
    ]


def _row_cells(table: _SimpleTable, row: int, columns: int) -> bool:
    items = [c for c in table.parser.cells if c.row == row]
    return (
        len(items) == columns
        and [c.column for c in items] == list(range(columns))
        and all(c.width == c.height == 1 for c in items)
    )


def _column(line: LineEvidence, boundaries: list[float]) -> int | None:
    if any(line.bbox[0] <= edge <= line.bbox[2] for edge in boundaries):
        return None
    center = (line.bbox[0] + line.bbox[2]) / 2
    return sum(center > edge for edge in boundaries)


def _anchor(
    text: str,
    lines: list[tuple[int, LineEvidence, float, float]],
    boundaries: list[float],
) -> LineEvidence | None:
    matches = [
        line
        for _, line, _, _ in lines
        if line.score >= 0.98
        and _column(line, boundaries) == 0
        and _text(line.text) == _text(text)
    ]
    return matches[0] if len(matches) == 1 else None


def _left_aligned_boundaries(
    lines: list[tuple[int, LineEvidence, float, float]],
    anchors: list[tuple[float, float]],
) -> list[float] | None:
    """只对多条正文和表头左起点一致的栏估计边界。"""
    headers: list[LineEvidence] = []
    for anchor in anchors:
        matches = [line for _, line, x, y in lines if (x, y) == anchor]
        if len(matches) != 1:
            return None
        headers.append(matches[0])
    header_bottom = max(line.bbox[3] for line in headers)
    for header in headers:
        height = header.bbox[3] - header.bbox[1]
        tolerance = max(12, height)
        support = [
            (index, line)
            for index, line, _, _ in lines
            if line.bbox[1] > header_bottom
            and abs(line.bbox[0] - header.bbox[0]) <= tolerance
        ]
        if len(_separate_lines(support)) < 2:
            return None
    boundaries = [
        header.bbox[0] - max(4, (header.bbox[3] - header.bbox[1]) / 2)
        for header in headers[1:]
    ]
    if any(a >= b for a, b in zip(boundaries, boundaries[1:], strict=False)):
        return None
    return boundaries


def _segment(
    source: str,
    available: list[tuple[int, LineEvidence, int]],
    target: int,
) -> list[tuple[str, int, LineEvidence, int]] | None:
    """每次恰有一个 PP 行能消费原单元格前缀，否则拒绝。"""
    if not _SOURCE_TEXT.fullmatch(source) or len(available) > _MAX_LINES:
        return None
    remaining = list(available)
    result: list[tuple[str, int, LineEvidence, int]] = []
    position = 0
    while position < len(source):
        matches: list[tuple[str, int, LineEvidence, int]] = []
        for index, line, column in remaining:
            word = line.text
            compact = "".join(word.split())
            if column == target:
                if not _IDENTIFIER.fullmatch(compact):
                    continue
                pattern = r"\s*".join(map(re.escape, compact))
                found = re.match(pattern, source[position:])
                token = found.group(0) if found else ""
            else:
                token = word if word and source.startswith(word, position) else ""
            if token:
                matches.append((token, index, line, column))
        if len(matches) != 1:
            return None
        token, index, line, column = matches[0]
        if result:
            previous = result[-1][2].bbox
            # 同一视觉行的两列文字可能上下相差几个像素。
            if line.bbox[3] < previous[1]:
                return None
        result.append((token, index, line, column))
        remaining = [item for item in remaining if item[0] != index]
        position += len(token)
    return result


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain(table: str) -> str:
    parser = _PlainText()
    parser.feed(table)
    return "".join(parser.parts)


def _align_columns(
    existing: str,
    existing_line: LineEvidence,
    target: int,
    source: int,
    segments: list[tuple[str, int, LineEvidence, int]],
    missing: list[tuple[int, LineEvidence, int]],
) -> tuple[str, str] | None:
    """按 PP 文字框的垂直重叠对齐两列，缺失项只留空位。"""
    placed = [(existing, existing_line, target)]
    placed.extend((token, line, col) for token, _, line, col in segments)
    placed.extend(("", line, col) for _, line, col in missing)
    placed.sort(key=lambda item: (item[1].bbox[1], item[1].bbox[0]))
    groups: list[tuple[int, int, dict[int, str]]] = []
    for text, line, col in placed:
        top, bottom = line.bbox[1], line.bbox[3]
        if not groups or top >= groups[-1][1]:
            groups.append((top, bottom, {col: text}))
            continue
        previous_top, previous_bottom, values = groups[-1]
        overlap = min(bottom, previous_bottom) - max(top, previous_top)
        if (
            col in values
            or overlap < min(bottom - top, previous_bottom - previous_top) / 2
        ):
            return None
        values[col] = text
        groups[-1] = (max(top, previous_top), min(bottom, previous_bottom), values)
    target_parts = [values.get(target, "") for _, _, values in groups]
    source_parts = [values.get(source, "") for _, _, values in groups]
    expected_target = [
        existing,
        *(text for text, _, _, col in segments if col == target),
    ]
    expected_source = [text for text, _, _, col in segments if col == source]
    if [part for part in target_parts if part] != expected_target or [
        part for part in source_parts if part
    ] != expected_source:
        return None
    return "<br>".join(target_parts), "<br>".join(source_parts)


def _rewrite(
    table: str,
    parsed: _SimpleTable,
    row: int,
    target: int,
    source: int,
    target_text: str,
    source_text: str,
) -> str:
    body = parsed.rows[row].group("body")
    cells = parsed.cells[row]
    for cell, value in sorted(
        ((cells[target], target_text), (cells[source], source_text)),
        key=lambda item: item[0].start(),
        reverse=True,
    ):
        begin, end = cell.span("text")
        body = body[:begin] + value + body[end:]
    outer = _TABLE.fullmatch(table)
    assert outer is not None
    row_match = parsed.rows[row]
    begin = outer.start("body") + row_match.start("body")
    end = outer.start("body") + row_match.end("body")
    return table[:begin] + body + table[end:]


def _candidate(  # noqa: C901 — 逐行、逐栏约束须联合判定唯一候选。
    table: str,
    parsed: _SimpleTable,
    evidence: PageEvidence,
    clue: TableColumnClue,
    excluded: list[Box],
) -> tuple[str, int, tuple[int, ...], tuple[int, ...]] | None:
    lines = []
    for index, line in enumerate(evidence.lines):
        x = (line.bbox[0] + line.bbox[2]) / 2
        y = (line.bbox[1] + line.bbox[3]) / 2
        if (
            line.score >= 0.98
            and _inside(x, y, clue.bbox)
            and not any(_inside(x, y, box) for box in excluded)
        ):
            lines.append((index, line, x, y))
    anchors = _header_anchors(parsed.parser, clue.bbox, lines)
    if anchors is None:
        return None
    boundaries = _left_aligned_boundaries(lines, anchors)
    if boundaries is None:
        return None
    columns = len(anchors)
    candidates: list[tuple[str, int, tuple[int, ...], tuple[int, ...]]] = []
    for row in range(1, len(parsed.rows) - 1):
        if not (
            _row_cells(parsed, row, columns) and _row_cells(parsed, row + 1, columns)
        ):
            continue
        cells = parsed.cells[row]
        next_cells = parsed.cells[row + 1]
        first = _anchor(cells[0].group("text"), lines, boundaries)
        following = _anchor(next_cells[0].group("text"), lines, boundaries)
        if first is None or following is None or first.bbox[3] >= following.bbox[1]:
            continue
        first_margin = max(4, (first.bbox[3] - first.bbox[1]) // 4)
        next_margin = max(4, (following.bbox[3] - following.bbox[1]) // 4)
        top = first.bbox[1] - first_margin
        bottom = following.bbox[1] - next_margin
        row_lines = [
            (i, line, col)
            for i, line, _, _ in lines
            if top <= line.bbox[1]
            and line.bbox[3] <= bottom
            and (col := _column(line, boundaries)) is not None
        ]
        for target in range(1, columns - 1):
            source = target + 1
            existing = cells[target].group("text")
            target_matches = [
                line
                for _, line, col in row_lines
                if col == target and line.text == existing
            ]
            if len(target_matches) != 1:
                continue
            available = [
                (i, line, col)
                for i, line, col in row_lines
                if col == source or (col == target and i in clue.line_indices)
            ]
            segments = _segment(cells[source].group("text"), available, target)
            if segments is None:
                continue
            moved = [
                (token, i, line) for token, i, line, col in segments if col == target
            ]
            kept = [item for item in segments if item[3] == source]
            if (
                len({"".join(token.split()) for token, _, _ in moved}) < 2
                or not kept
                or any(line.bbox[1] < target_matches[0].bbox[1] for _, _, line in moved)
            ):
                continue
            used = {i for _, i, _, _ in segments}
            missing = [
                (i, line, col)
                for i, line, col in available
                if col == source
                and i not in used
                and _FILE_TOKEN.fullmatch(line.text)
                and line.text not in cells[source].group("text")
            ]
            aligned = _align_columns(
                existing,
                target_matches[0],
                target,
                source,
                segments,
                missing,
            )
            if aligned is None:
                continue
            corrected = _rewrite(table, parsed, row, target, source, *aligned)
            if Counter(_plain(table)) != Counter(_plain(corrected)):
                continue
            unmatched = tuple(i for i, _, _ in missing)
            candidates.append(
                (corrected, row, tuple(i for _, i, _ in moved), unmatched)
            )
    return candidates[0] if len(candidates) == 1 else None


def correct_table_columns(
    evidence: PageEvidence,
    crop: Box,
    regions: list[LayoutRegion],
    text: str,
    excluded: list[Box],
) -> CorrectionResult:
    """只移动已检出且字节可追溯的相邻列标识符；任何歧义均保留原文。"""
    clues = find_table_column_clues(evidence, crop, regions, excluded)
    updated_regions = list(regions)
    attempts: list[CorrectionAttempt] = []
    for clue in clues:
        if clue.code != "table_column_disagreement":
            continue
        region = regions[clue.region_index]
        region_table = _parse_table(region.content)
        if region_table is None:
            attempts.append(
                CorrectionAttempt(
                    clue.region_index, clue.line_indices, "review", "unsupported_table"
                )
            )
            continue
        matches: list[tuple[re.Match[str], _SimpleTable]] = []
        for match in rendered_tables(text):
            raw = match.group(0)
            parsed_match = _parse_table(raw)
            if parsed_match is not None and _signature(parsed_match) == _signature(
                region_table
            ):
                matches.append((match, parsed_match))
        if len(matches) != 1:
            attempts.append(
                CorrectionAttempt(
                    clue.region_index, clue.line_indices, "review", "table_not_unique"
                )
            )
            continue
        match, parsed = matches[0]
        before = match[0]
        candidate = _candidate(before, parsed, evidence, clue, excluded)
        if candidate is None:
            attempts.append(
                CorrectionAttempt(
                    clue.region_index,
                    clue.line_indices,
                    "review",
                    "insufficient_evidence",
                    before,
                )
            )
            continue
        after, row, moved, unmatched = candidate
        new_region = replace(region, content=after)
        check = list(updated_regions)
        check[clue.region_index] = new_region
        remaining = find_table_column_clues(evidence, crop, check, excluded)
        if any(
            item.region_index == clue.region_index for item in remaining
        ):
            attempts.append(
                CorrectionAttempt(
                    clue.region_index,
                    clue.line_indices,
                    "review",
                    "candidate_not_verified",
                    before,
                    after,
                    row,
                )
            )
            continue
        text = text[:match.start()] + after + text[match.end():]
        updated_regions = check
        attempts.append(
            CorrectionAttempt(
                clue.region_index,
                moved,
                "corrected",
                "exact_pp_lines",
                before,
                after,
                row,
                unmatched,
            )
        )
    return CorrectionResult(text, updated_regions, attempts)
