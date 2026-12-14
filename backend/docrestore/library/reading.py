# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""解析一次成稿。只使用原始字节和同版证据，不从渲染文字反搜位置。"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_block.table import getLine, table as parse_table
from markdown_it.token import Token
from pydantic import JsonValue

from docrestore.output.markdown_refs import rendered_images, rendered_tables

from .candidate import Candidate, Format, Unit
from .contracts import LibraryError, digest
from .spans import Anchor, Block, Lines, Reading, ReadingBudget, Span, Table
from .store import Store
from .tables import AmbiguousTable, html_table, markdown_table

def _table_with_rows(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """在列表、引用的缩进信息被还原前，记录解析器实际使用的每一行。"""
    first = len(state.tokens)
    matched = parse_table(state, start, end, silent)
    if matched and not silent:
        for token in state.tokens[first:]:
            if token.type == "tr_open" and token.map:
                token.meta["source_row"] = getLine(state, token.map[0])
    return matched


_MARKDOWN = MarkdownIt("commonmark").enable("table")
_MARKDOWN.block.ruler.at("table", _table_with_rows, {"alt": ["paragraph", "reference"]})
_FOOTNOTE = re.compile(rb"^[ \t]{0,3}\[\^[^\]\r\n]+\]:")
_INLINE = re.compile(
    rb"(?<!\\)(?:\$\$[\s\S]+?\$\$|\$[^$\r\n]+\$|"
    rb"\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\]|\[\^[^\]\r\n]+\])"
)
_TAG = re.compile(r"^\s*<table(?:\s|>)", re.I)


@dataclass
class Part:
    span: Span
    kind: str
    level: int = 0
    tokens: list[Token] | None = None


def _special(raw: bytes) -> str:
    if _FOOTNOTE.match(raw):
        return "footnote"
    if raw.startswith((b"$$", b"\\[")) and _INLINE.fullmatch(raw.strip()):
        return "formula"
    return "paragraph"


def _unmapped(lines: Lines, first: int, stop: int) -> Iterator[Part]:
    """补回 Markdown 解析器当作引用定义隐藏的行，不能遗漏正文。"""
    for row in range(first, stop):
        span = lines.rows(row, row + 1)
        raw = lines.data[span.start:span.end]
        if raw.strip():
            yield Part(span, "footnote" if _FOOTNOTE.match(raw) else "text")


def _html_ranges(text: str, lines: Lines) -> dict[int, Span]:
    """连续表和含空行的表可能跨越解析器块。只合并能按整行核对的外层表。"""
    result: dict[int, Span] = {}
    char = offset = 0
    for match in rendered_tables(text):
        start = offset + len(text[char:match.start()].encode())
        offset = start + len(match[0].encode())
        char = match.end()
        span = lines.span(start, offset)
        rows = lines.rows(span.first_line - 1, span.last_line)
        if lines.read(rows).strip() == match[0]:
            result[span.first_line - 1] = span
    return result


def _part(lines: Lines, span: Span, tokens: list[Token], index: int) -> Part:
    token = tokens[index]
    raw = lines.data[span.start:span.end]
    kind = token.type.removesuffix("_open")
    if kind == "heading":
        return Part(span, kind, int(token.tag[1:]) if token.level == 0 else 0)
    if kind == "table":
        end = next((k for k in range(index + 1, len(tokens))
                    if tokens[k].type == "table_close"), len(tokens))
        return Part(span, "markdown_table", tokens=tokens[index:end])
    if kind == "html_block" and _TAG.match(token.content):
        return Part(span, "html_table")
    if kind == "paragraph":
        return Part(span, _special(raw))
    return Part(span, kind)


def _markdown_parts(lines: Lines) -> Iterator[Part]:
    text = lines.data.decode()
    tokens = _MARKDOWN.parse(text)
    tables = _html_ranges(text, lines)
    first = 0
    for index, token in enumerate(tokens):
        # 容器本身与子节点行范围重叠。按叶块消费原文，表格仍一次消费整张表。
        if not token.map or token.type in {
            "blockquote_open", "ordered_list_open", "bullet_list_open",
            "list_item_open", "inline",
        }:
            continue
        start, stop = token.map
        if stop <= first:
            continue
        if stop > len(lines.starts) or start >= stop:
            raise LibraryError("READING_INVALID", 422)
        start = max(first, start)
        yield from _unmapped(lines, first, start)
        if token.type == "html_block" and start in tables:
            while start < stop and start in tables:
                table_span = tables[start]
                yield Part(table_span, "html_table")
                start = table_span.last_line
            first = start
            if start >= stop:
                continue
        first = stop
        yield _part(lines, lines.rows(start, stop), tokens, index)
    yield from _unmapped(lines, first, len(lines.starts))


def _parts(lines: Lines, fmt: Format) -> Iterator[Part]:
    if fmt in ("code", "txt"):
        for i, start in enumerate(lines.starts):
            if start == len(lines.data) and i:
                break
            span = lines.rows(i, i + 1)
            if fmt == "code" or lines.read(span).strip():
                yield Part(span, "code_line" if fmt == "code" else "text")
    else:
        yield from _markdown_parts(lines)


def _page_ranges(lines: Lines, pages: JsonValue) -> list[Anchor]:
    if not isinstance(pages, list):
        return []
    result: list[Anchor] = []
    end = 0
    for entry in pages:
        if not isinstance(entry, dict):
            return []
        a, b, page = entry.get("start"), entry.get("end"), entry.get("page")
        if (
            not isinstance(a, int) or not isinstance(b, int)
            or not end <= a < b <= len(lines.data) or not isinstance(page, str)
            or any((lines.data[p] & 0xC0) == 0x80
                   for p in (a, b) if p < len(lines.data))
        ):
            return []
        result.append(Anchor(
            kind="candidate", span=lines.span(a, b), detail={"page": page},
        ))
        end = b
    return result


def _outside_code(raw: bytes) -> Iterator[tuple[int, int]]:
    """同长度反引号组成行内代码。其余文字中的公式和脚注仍有原文位置。"""
    ticks = list(re.finditer(rb"\x60+", raw))
    following: dict[int, int] = {}
    next_close: dict[int, int] = {}
    for match in reversed(ticks):
        width = len(match[0])
        if width in following:
            next_close[match.start()] = following[width]
        following[width] = match.end()
    cursor = 0
    for match in ticks:
        begin = match.start()
        if begin < cursor or begin not in next_close:
            continue
        yield cursor, begin
        cursor = next_close[begin]
    yield cursor, len(raw)


class Mapping:
    """已核过同版的证据按区间相交。不能据有框推断另有可供校对的文字。"""

    def __init__(self, unit: Unit, lines: Lines) -> None:
        self.lines = lines
        self.by_line: dict[int, list[Anchor]] = {}
        self.pages: list[Anchor] = []
        self.ends: list[int] = []
        attachments = {a.name for a in unit.assets if a.ref.role == "attachment"}
        if attachments:
            for index, path in rendered_images(lines.data.decode()):
                if (path in attachments and index is not None
                        and index < len(lines.starts)):
                    self.by_line.setdefault(index + 1, []).append(Anchor(
                        kind="attachment", span=lines.rows(index, index + 1),
                        detail={"name": path},
                    ))
        if unit.evidence.get("aligned_body") != unit.body.sha256:
            return
        self.pages = _page_ranges(lines, unit.evidence.get("pages"))
        self.ends = [page.span.end for page in self.pages]
        boxes = unit.evidence.get("boxes")
        if isinstance(boxes, list):
            for box in boxes:
                if isinstance(box, dict) and isinstance(line := box.get("line"), int):
                    if 1 <= line <= len(lines.starts):
                        self.by_line.setdefault(line, []).append(Anchor(
                            kind="line_box", span=lines.rows(line - 1, line),
                            detail={**box, "space": "ocr_input_pixels"},
                        ))

    def for_part(self, part: Part) -> Iterator[Anchor]:
        span = part.span
        yield Anchor(
            kind="file_line" if part.kind == "code_line" else "text", span=span,
        )
        for line in range(span.first_line, span.last_line + 1):
            yield from self.by_line.get(line, [])
        for i in range(bisect_right(self.ends, span.start), len(self.pages)):
            candidate = self.pages[i]
            if candidate.span.start >= span.end:
                break
            yield Anchor(
                kind="candidate",
                span=self.lines.span(max(candidate.span.start, span.start),
                                     min(candidate.span.end, span.end)),
                detail=candidate.detail,
            )
        if part.kind in ("formula", "footnote"):
            yield Anchor(kind="footnote" if part.kind == "footnote" else "formula",
                         span=span)
        elif part.kind in ("paragraph", "heading"):
            raw = self.lines.data[span.start:span.end]
            for start, stop in _outside_code(raw):
                for match in _INLINE.finditer(raw, start, stop):
                    yield Anchor(
                        kind="footnote" if match[0].startswith(b"[^") else "formula",
                        span=self.lines.span(span.start + match.start(),
                                             span.start + match.end()),
                    )


def _table(lines: Lines, part: Part) -> tuple[Table | None, str | None]:
    try:
        if part.kind == "markdown_table":
            return markdown_table(lines, part.tokens or []), None
        if part.kind == "html_table":
            return html_table(lines, part.span), None
    except AmbiguousTable:
        return None, "TABLE_UNALIGNED"
    return None, None


def parse_reading(
    unit: Unit, data: bytes, fmt: Format, *, budget: ReadingBudget | None = None,
) -> Reading:
    if digest(data) != unit.body.sha256 or len(data) != unit.body.size:
        raise LibraryError("OBJECT_DIGEST_MISMATCH")
    budget = budget or ReadingBudget()
    budget.take_lines(data)
    lines = Lines(data)
    mapping = Mapping(unit, lines)
    headings: list[tuple[int, int]] = []
    blocks: list[Block] = []
    for i, part in enumerate(_parts(lines, fmt)):
        budget.blocks -= 1
        budget.check()
        if part.level:
            while headings and headings[-1][0] >= part.level:
                headings.pop()
        table, reason = _table(lines, part)
        anchors = []
        for anchor in mapping.for_part(part):
            budget.anchors -= 1
            budget.check()
            anchors.append(anchor)
        if table:
            budget.anchors -= len(table.cells)
            budget.check()
            anchors.extend(
                Anchor(kind="cell", span=cell.value, detail={"number": cell.number})
                for cell in table.cells
            )
        blocks.append(Block(
            ordinal=i, kind=part.kind, parent=headings[-1][1] if headings else None,
            headings=[position for _, position in headings], span=part.span,
            anchors=anchors, table=table, reason=reason,
        ))
        if part.level:
            headings.append((part.level, i))
    if not blocks:
        raise LibraryError("READING_INVALID", 422)
    return Reading(body_sha256=unit.body.sha256,
                   line_starts=lines.starts, blocks=blocks)


def freeze_readings(store: Store, item: Candidate) -> Candidate:
    if item.decision.isolated:
        return item
    units = []
    budget = ReadingBudget()
    for unit in item.units:
        data = store.objects.read(item.attempt.holder, unit.body)
        reading = parse_reading(unit, data, item.format, budget=budget)
        units.append(unit.model_copy(update={"reading": reading}))
    return item.model_copy(update={"units": units})
