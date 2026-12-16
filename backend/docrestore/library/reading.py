# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""解析一次成稿。只使用原始字节和同版证据，不从渲染文字反搜位置。"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_block.table import getLine, table as parse_table
from markdown_it.token import Token
from pydantic import JsonValue

from docrestore.output.markdown_refs import (
    MATH_PATTERN, configure_markdown, html_example_ranges, image_locations,
    inline_text_ranges, rendered_tables,
)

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


_MARKDOWN = configure_markdown(
    MarkdownIt("commonmark", {"inline_definitions": True}).enable("table"),
)
_MARKDOWN.block.ruler.at("table", _table_with_rows, {"alt": ["paragraph", "reference"]})
_NOTE_LABEL = rb"\[\^(?:[^\[\]\\\r\n]++|\\[^\r\n])++\]"
_FOOTNOTE = re.compile(rb"^[ \t]{0,3}" + _NOTE_LABEL + rb":")
_INLINE = re.compile(
    MATH_PATTERN + rb"|(?P<note>" + _NOTE_LABEL + rb")|\\[\s\S]|\$\$"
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
    mark = _INLINE.match(raw)
    if mark and mark.lastgroup == "display" and mark.end() == len(raw.rstrip()):
        return "formula"
    return "paragraph"


def _unmapped(lines: Lines, first: int, stop: int) -> Iterator[Part]:
    """补回 Markdown 解析器当作引用定义隐藏的行，不能遗漏正文。"""
    for row in range(first, stop):
        span = lines.rows(row, row + 1)
        raw = lines.data[span.start:span.end]
        if raw.strip():
            yield Part(span, "footnote" if _FOOTNOTE.match(raw) else "text")


def _source_spans(
    text: str, lines: Lines, ranges: Iterator[tuple[int, int]],
) -> Iterator[Span]:
    """有序、不交叠的字符区间只顺序转换一次，包含原始行分隔符。"""
    char = offset = 0
    for left, right in ranges:
        start = offset + len(text[char:left].encode())
        offset = start + len(text[left:right].encode())
        char = right
        yield lines.span(start, offset)


def _html_ranges(text: str, lines: Lines) -> dict[int, list[Span]]:
    """连续表和含空行的表可能跨越解析器块，共用一行的相邻表一起消费。"""
    result: dict[int, list[Span]] = {}
    group: list[Span] = []
    tables = (match.span() for match in rendered_tables(text))
    for span in _source_spans(text, lines, tables):
        if not group or span.first_line != group[-1].last_line:
            group = result[span.first_line - 1] = []
        group.append(span)
    return result


def _part(lines: Lines, span: Span, tokens: list[Token], index: int) -> Part:
    token = tokens[index]
    raw = lines.data[span.start:span.end]
    kind = token.type.removesuffix("_open")
    if kind == "math_flow":
        return Part(span, "formula")
    if kind == "heading":
        return Part(span, kind, int(token.tag[1:]) if token.level == 0 else 0)
    if kind == "table":
        end = next((k for k in range(index + 1, len(tokens))
                    if tokens[k].type == "table_close"), len(tokens))
        return Part(span, "markdown_table", tokens=tokens[index:end])
    if kind == "definition":
        label = token.meta.get("label", "")
        return Part(span, "footnote" if label.startswith("^") and len(label) > 1
                    else "text")
    if kind == "paragraph":
        # 含空格的脚注内容常被解析为段落。inline 已去除列表或引用前缀。
        inline = tokens[index + 1]
        if inline.type == "inline" and _FOOTNOTE.match(inline.content.encode()):
            return Part(span, "footnote")
        return Part(span, _special(raw))
    return Part(span, kind)


def _fragment(lines: Lines, left: int, right: int) -> Iterator[Part]:
    raw = lines.data[left:right]
    if raw.strip():
        yield Part(lines.span(left, right), _special(raw))


def _html_parts(
    lines: Lines, token: Token, start: int, stop: int, tables: dict[int, list[Span]],
) -> Iterator[Part]:
    """表与表之间、末张表之后的正文可能共享一个 HTML 块，按实际剩余范围分类。"""
    first = token.map[0] if token.map else start
    # 解析器只从行首移除了容器标记；坐标始终取未经剥离的原文。
    content = token.content.split("\n")

    def remainder(end: int) -> Part:
        span = lines.rows(start, end)
        head = content[start - first]
        if not head.lstrip().startswith("<"):
            return Part(span, _special(lines.data[span.start:span.end]))
        return Part(span, "html_table" if _TAG.match(head) else "html_block")

    for row in range(start, stop):
        group = tables.get(row)
        if not group or row < start:
            continue
        end = lines.rows(row, row + 1).end
        cursor = group[0].start
        if start < row:
            yield remainder(row)
        # 只略去解析器剥离的纯容器前缀。同行前文和包装标签各自保留原始区间。
        if content[row - first].lstrip().encode() != lines.data[cursor:end]:
            yield from _fragment(lines, lines.starts[row], cursor)
        for table in group:
            yield from _fragment(lines, cursor, table.start)
            yield Part(table, "html_table")
            cursor = table.end
        start = group[-1].last_line
        yield from _fragment(lines, cursor, lines.rows(start - 1, start).end)
    if start < stop:
        yield remainder(stop)


def _markdown_parts(text: str, lines: Lines, env: dict[str, object]) -> Iterator[Part]:
    tokens = _MARKDOWN.parse(text, env)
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
        if token.type == "paragraph_open" and any(
            r in tables for r in range(start, stop)
        ):
            token = tokens[index + 1]
        if token.type in ("html_block", "inline"):
            for part in _html_parts(lines, token, start, stop, tables):
                yield part
                first = part.span.last_line
            continue
        first = stop
        yield _part(lines, lines.rows(start, stop), tokens, index)
    yield from _unmapped(lines, first, len(lines.starts))


def _parts(lines: Lines, fmt: Format, env: dict[str, object]) -> Iterator[Part]:
    if fmt in ("code", "txt"):
        for i, start in enumerate(lines.starts):
            if start == len(lines.data) and i:
                break
            span = lines.rows(i, i + 1)
            if fmt == "code" or lines.read(span).strip():
                yield Part(span, "code_line" if fmt == "code" else "text")
        return
    text = lines.data.decode()
    examples = _source_spans(text, lines, html_example_ranges(text, tables=False))
    example = next(examples, None)
    for part in _markdown_parts(text, lines, env):
        span = part.span
        while example and example.end <= span.start:
            example = next(examples, None)
        if (example is None or example.start >= span.end
                or (span.start <= example.start and part.kind != "html_block")):
            # 普通段落和标题由行内解析器保护。HTML 块可能在同一行还包含闭合后的说明。
            yield part
            continue
        # 解析器遇空行会另起 Markdown 块。示例内的结构只保留原文和来源。
        end = min(example.end, span.end)
        yield Part(lines.span(span.start, end), "html_block")
        yield from _fragment(lines, end, span.end)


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


class Mapping:
    """已核过同版的证据按区间相交。不能据有框推断另有可供校对的文字。"""

    def __init__(self, unit: Unit, lines: Lines) -> None:
        self.lines = lines
        self.env: dict[str, object] = {}
        self.by_line: dict[int, list[Anchor]] = {}
        self.image_starts: list[int] = []
        self.images: list[tuple[int, str]] = []
        self.pages: list[Anchor] = []
        self.ends: list[int] = []
        attachments = {a.name for a in unit.assets if a.ref.role == "attachment"}
        if attachments:
            text = lines.data.decode()
            cursor = offset = 0
            for index, start, path, _ in image_locations(text):
                if (path in attachments and index is not None and start is not None
                        and start >= cursor and index < len(lines.starts)):
                    offset += len(text[cursor:start].encode())
                    cursor = start
                    self.image_starts.append(offset)
                    self.images.append((index, path))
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

    def for_part(self, part: Part, table: Table | None) -> Iterator[Anchor]:
        span = part.span
        yield Anchor(
            kind="file_line" if part.kind == "code_line" else "text", span=span,
        )
        for line in range(span.first_line, span.last_line + 1):
            yield from self.by_line.get(line, [])
        left = bisect_left(self.image_starts, span.start)
        right = bisect_left(self.image_starts, span.end)
        for index, path in self.images[left:right]:
            row = self.lines.rows(index, index + 1)
            yield Anchor(
                kind="attachment", detail={"name": path},
                span=self.lines.span(
                    max(row.start, span.start), min(row.end, span.end),
                ),
            )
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
        if part.kind in ("paragraph", "heading", "footnote"):
            yield from self.inline(span, definition=part.kind == "footnote")
        if table:
            for cell in table.cells:
                yield Anchor(
                    kind="cell", span=cell.value, detail={"number": cell.number},
                )
                if part.kind == "markdown_table":
                    yield from self.inline(cell.value)

    def inline(self, span: Span, *, definition: bool = False) -> Iterator[Anchor]:
        """按语法单元定位，避免跨单元格配对或重复登记脚注定义的标签。"""
        raw = self.lines.data[span.start:span.end]
        if not any(marker in raw for marker in (b"$", rb"\(", rb"\[", b"[^")):
            return
        for start, stop in inline_text_ranges(raw, self.env):
            for match in _INLINE.finditer(raw, start, stop):
                if not match.lastgroup:
                    continue
                note = match.lastgroup == "note"
                if note and definition:
                    definition = False
                    continue
                yield Anchor(
                    kind="footnote" if note else "formula",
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
    for i, part in enumerate(_parts(lines, fmt, mapping.env)):
        budget.blocks -= 1
        budget.check()
        if part.level:
            while headings and headings[-1][0] >= part.level:
                headings.pop()
        table, reason = _table(lines, part)
        anchors = []
        for anchor in mapping.for_part(part, table):
            budget.anchors -= 1
            budget.check()
            anchors.append(anchor)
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
