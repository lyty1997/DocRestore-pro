# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""markdown/HTML/LaTeX「结构跨度」识别——实体脱敏保护区的单一真相源。

实体（人名/机构名）替换只应作用于正文，不得改动结构：图片 ``src`` / 链接目标、
HTML 标签属性、行内/围栏代码、LaTeX 数学、URL。本模块把这些跨度集中定义一处，
供两端复用，避免两处正则漂移：

- ``redactor`` 用 :func:`split_protected` 把替换限制在自由文本段（保护段原样保留）；
- ``ner`` 用 :func:`mask_structure` 在检测前抹掉结构内容，避免把 ``x.jpg`` / ``;'>`` /
  ``\\mu`` 之类碎片误检为人名/机构名。

设计见 ``docs/zh/backend/pii-entity-overredaction-fix.md`` §3。
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_block.fence import make_fence_rule
from markdown_it.rules_block.reference import reference
from markdown_it.token import Token

from docrestore.output.markdown_refs import configure_html_tables, markdown_lines

_TABLE_PIPE_RE = re.compile(r"\\[^\r\n]|\|")
_TABLE_ALIGNMENT_RE = re.compile(r"[ \t]*:?-+:?[ \t]*")
_SOURCE_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n|$)")
_FOOTNOTE_LABEL = re.compile(r"\[\^(?:\\[\[\]\\]|\\(?![\[\]\\])|[^\[\]\\ \t\r\n])+\]:")


def _table_separators(line: str) -> Iterator[int]:
    """返回 GFM 单元格分隔符，反斜杠成对时不转义后面的竖线。"""
    return (m.start() for m in _TABLE_PIPE_RE.finditer(line) if m.group() == "|")


def _block_line(state: StateBlock, line: int) -> str:
    start = state.bMarks[line] + state.tShift[line]
    return state.src[start:state.eMarks[line]].strip(" \t")


def _table_head_matches(state: StateBlock, divider: int) -> bool:
    """对齐行的列数必须与其上一行匹配，两行遵守当前容器的缩进规则。"""
    if divider == 0 or state.sCount[divider] < state.blkIndent:
        return False
    start = divider - 1
    if state.is_code_block(start) or state.is_code_block(divider):
        return False
    if state.sCount[start] < 0:
        # blockquote 将延迟续行的 sCount 设为 -1。表头仍须使用它的实际缩进列。
        begin = state.bMarks[start]
        indent = state.src[begin:begin + state.tShift[start]]
        if len(indent.expandtabs(4)) >= state.blkIndent + 4:
            return False
    alignment = _block_line(state, divider)
    # 单列纯横线是 Setext 标题；带竖线或对齐冒号才是表格。
    if not alignment or not ("|" in alignment or ":" in alignment):
        return False
    cells = alignment.removeprefix("|").removesuffix("|").split("|")
    if not all(_TABLE_ALIGNMENT_RE.fullmatch(cell) for cell in cells):
        return False
    header = _block_line(state, start)
    pipes = list(_table_separators(header))
    columns = len(pipes) + 1 - (pipes[:1] == [0]) - (pipes[-1:] == [len(header) - 1])
    return bool(header) and len(cells) == columns


def _table_block(
    state: StateBlock, divider: int, _end: int, silent: bool,
) -> bool:
    """从当前容器的分隔行确认表格，把前一段的最后一行转为表头。"""
    if not _table_head_matches(state, divider):
        return False
    start = divider - 1
    # GFM 会把退出容器时的首行先交给原表体尝试延迟续行；失败后本行只能
    # 开普通段落。空行或已开启的新容器具有自己的块起点。
    i = len(state.tokens) - 1
    if not silent and i >= 2 and state.tokens[i].type == "paragraph_close":
        i -= 3
    while i >= 0 and state.tokens[i].nesting == -1:
        i -= 1
    if i >= 0:
        previous = state.tokens[i]
        if (previous.type == "table_source" and previous.map
                and previous.map[1] == start and previous.level > state.level):
            return False
    if silent:
        return True

    # 延迟续行可以充当列表或引用里的表头。只有当前层实际产生的段落才拥有它，
    # 在探测表头时提前终止段落会把本属于容器的表格提升到顶层。
    if len(state.tokens) < 3 or state.tokens[-1].type != "paragraph_close":
        return False
    paragraph, inline = state.tokens[-3:-1]
    if (
        paragraph.map is None or paragraph.map[1] != divider
        or paragraph.level != state.level
    ):
        return False
    first = paragraph.map[0]
    if first == start:
        del state.tokens[-3:]
    else:
        paragraph.map = [first, start]
        inline.map = [first, start]
        inline.content = state.getLines(first, start, state.blkIndent, False).strip()

    token = state.push("table_source", "table", 0)
    token.map = [start, divider + 1]
    # 容器退出后 bMarks 会还原。按行尾记录正文宽度，可映射回 CRLF 原文。
    token.meta["content_widths"] = [
        state.eMarks[i] - state.bMarks[i] - state.tShift[i] for i in (start, divider)
    ]
    state.line = divider + 1
    return True


def _open_table(state: StateBlock, line: int) -> Token | None:
    """只有同一容器中紧接上一表行的位置才有资格续行。"""
    token = state.tokens[-1] if state.tokens else None
    if (token and token.type == "table_source" and token.level == state.level
            and token.map and token.map[1] == line):
        return token
    return None


def _table_row(state: StateBlock, start: int, _end: int, silent: bool) -> bool:
    """GFM 表体是普通流块均未认领本行时的选择，优先于段落和 Setext 标题。"""
    table = _open_table(state, start)
    if silent or table is None or table.map is None:
        return False
    table.map[1] = state.line = start + 1
    table.meta["content_widths"].append(
        state.eMarks[start] - state.bMarks[start] - state.tShift[start],
    )
    return True


def _link_definition(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """GFM 表格中的普通链接定义是单元格文字，脚注定义有自己的流块规则。"""
    return _open_table(state, start) is None and reference(state, start, end, silent)


def _footnote_block(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """GFM 脚注的首行去标签，续行按所属容器内四列缩进继续解析块。"""
    pos = state.bMarks[start] + state.tShift[start]
    label = _FOOTNOTE_LABEL.match(state.src, pos, min(pos + 1003, state.eMarks[start]))
    if state.is_code_block(start) or label is None:
        return False
    if silent:
        return True
    old_mark, old_shift = state.bMarks[start], state.tShift[start]
    old_count, old_indent = state.sCount[start], state.blkIndent
    state.bMarks[start] = state.skipSpaces(label.end())
    state.tShift[start] = 0
    state.blkIndent += 4
    state.sCount[start] = state.blkIndent
    token = state.push("footnote_open", "", 1)
    token.map = [start, end]
    try:
        state.md.block.tokenize(state, start, end)
    finally:
        state.bMarks[start], state.tShift[start] = old_mark, old_shift
        state.sCount[start], state.blkIndent = old_count, old_indent
    state.push("footnote_close", "", -1)
    token.map[1] = state.line
    return True


_BLOCKS = configure_html_tables(MarkdownIt("commonmark").disable("inline"))
_BLOCKS.block.ruler.before(
    "fence", "math_flow",
    make_fence_rule(markers=("$",), min_markers=2, disallow_marker_in_info=("$",),
                    token_type="math_flow"),  # noqa: S106 — Markdown token 类型
    {"alt": ["paragraph", "reference", "blockquote", "list"]},
)
_BLOCKS.block.ruler.before(
    "reference", "footnote", _footnote_block,
    {"alt": ["paragraph", "reference", "blockquote", "list"]},
)
_BLOCKS.block.ruler.at("reference", _link_definition)
# 列表等块起始符优先。合法分隔行才能将当前容器的段尾转成表头。
_BLOCKS.block.ruler.before(
    "lheading", "table_source", _table_block, {"alt": ["paragraph", "reference"]},
)
_BLOCKS.block.ruler.before("table_source", "table_row", _table_row)


@dataclass(frozen=True)
class MarkdownTableRow:
    """表格行的原文范围和真实单元格分隔位置。"""

    start: int
    end: int
    separators: tuple[int, ...]
    is_header: bool


@dataclass(frozen=True)
class MarkdownBlocks:
    """脱敏需要的块类型和原文坐标。"""

    table_rows: tuple[MarkdownTableRow, ...]
    literal_ranges: tuple[tuple[int, int], ...]
    quoted_blocks: tuple[tuple[int, int, Literal["shell", "escaped"]], ...] = ()

    def quote_style(self, position: int) -> Literal["shell", "escaped"] | None:
        """返回覆盖此位置且显式声明的单引号词法。"""
        index = bisect_right(self.quoted_blocks, position, key=lambda item: item[0]) - 1
        if index >= 0 and position < self.quoted_blocks[index][1]:
            return self.quoted_blocks[index][2]
        return None


def _quote_style(language: str) -> Literal["shell", "escaped"] | None:
    """仅在代码作者明确声明词法时区分两种单引号。"""
    if language in {"sh", "bash", "dash", "zsh", "ksh", "shell"}:
        return "shell"
    if language in {"py", "python", "python3", "js", "javascript", "ts", "typescript"}:
        return "escaped"
    return None


def markdown_blocks(text: str, *, page_names: Collection[str] = ()) -> MarkdownBlocks:
    """让凭据和实体字段复用同一份块解析结果。"""
    return _page_blocks(text, 0, page_names=page_names)[0]


class MarkdownPageContext:
    """以相邻清洗原页及外层块起始行构造检查窗口。所有编辑使用同一份原文坐标。"""

    def __init__(self) -> None:
        self._prefix = ""

    def window(
        self, page: str, following: str | None, overlap: int,
    ) -> tuple[str, MarkdownBlocks, int, int]:
        """保留上一页上下文和下一页证据，返回本页实际负责发布的区间。"""
        start = len(self._prefix)
        if overlap:
            kept = "".join(markdown_lines(page, keepends=True)[:-overlap])
            body = kept.removesuffix("\n").removesuffix("\r")
        else:
            body = page
            kept = page + ("\n\n" if following is not None else "")
        source = self._prefix + kept + (following or "")
        blocks, carry = _page_blocks(source, start)
        if body.strip():
            self._prefix = carry + kept
        elif not overlap and self._prefix:
            self._prefix = self._prefix.rstrip("\r\n") + "\n\n"
        return source, blocks, start, start + len(body)


def _table_source_rows(
    token: Token, first: int, after: int, lines: list[re.Match[str]],
) -> Iterator[MarkdownTableRow]:
    """把容器中的单元格分隔位置换算到检查窗口原文。"""
    for index in range(first, after):
        line = lines[index]
        if index == first + 1:
            continue
        start = line.start()
        content = line.group().rstrip("\r\n")
        indent = len(content) - token.meta["content_widths"][index - first]
        separators = (start + indent + p for p in _table_separators(content[indent:]))
        yield MarkdownTableRow(start, start + len(content), tuple(separators),
                               is_header=index == first)


_CONTAINER_PREFIX = re.compile(
    r"^(?:[ \t]*(?:>[ \t]?|(?:[-*+]|\d{1,9}[.)])[ \t]+|\[\^[^\]]+\]:[ \t]*))+"
)


def _carry_block(
    carry: dict[int, str], kind: str, lines: list[re.Match[str]], first: int,
    offset: int,
) -> None:
    """只保留穿过页首的容器和叶块的起始语法，空间随嵌套深度增长。"""
    if kind in {"list_item_open", "blockquote_open", "footnote_open"}:
        marker = _CONTAINER_PREFIX.match(lines[first].group())
        if marker:
            carry.setdefault(first, marker.group() + "x\n")
    elif kind in {"fence", "math_flow", "table_source", "html_block"}:
        last = first + (2 if kind == "table_source" else 1)
        for i in range(first, last):
            if lines[i].start() < offset:
                carry[i] = lines[i].group()


_PAGE_ANCHOR_LINE = re.compile(r"<!-- page: ([^\r\n]+?) -->[ \t]*(?:\r\n?|\n)?")


class DocumentBody:
    """去掉登记页锚点的连续阅读视图。每段正文保留原文起点以双向投影编辑。"""

    def __init__(self, source: str, page_names: Collection[str]) -> None:
        self.runs: list[tuple[int, int, int]] = []
        parts: list[str] = []
        cursor = offset = 0
        for line in _SOURCE_LINE_RE.finditer(source):
            marker = _PAGE_ANCHOR_LINE.fullmatch(line.group())
            if marker is None or marker[1] not in page_names:
                continue
            if cursor < line.start():
                parts.append(source[cursor:line.start()])
                self.runs.append((cursor, line.start(), offset))
                offset += line.start() - cursor
            cursor = line.end()
        if cursor < len(source):
            self.runs.append((cursor, len(source), offset))
            parts.append(source[cursor:])
        self.text = "".join(parts)

    def offset(self, source_offset: int) -> int:
        """锚点本身在正文视图中占零个字符。"""
        i = bisect_right(self.runs, source_offset, key=lambda run: run[0]) - 1
        if i < 0:
            return 0
        start, end, visible = self.runs[i]
        return visible + min(end, source_offset) - start

    def visible_ranges(
        self, ranges: Sequence[tuple[int, int]],
    ) -> tuple[tuple[int, int], ...]:
        projected = ((self.offset(a), self.offset(b)) for a, b in ranges)
        return tuple((a, b) for a, b in projected if a < b)

    def ranges(self, left: int, right: int) -> Iterator[tuple[int, int]]:
        """一个可见范围可落到多个页上；锚点始终归属本地预览。"""
        i = max(0, bisect_right(self.runs, left, key=lambda run: run[2]) - 1)
        while i < len(self.runs):
            start, end, visible = self.runs[i]
            if visible >= right:
                break
            yield start + max(0, left - visible), min(end, start + right - visible)
            i += 1


def _document_lines(
    text: str, page_names: Collection[str],
) -> tuple[str, list[re.Match[str]]]:
    """按下载正文解析块，只剥离任务已知的页锚点，同时保留原文行坐标。"""
    lines = list(_SOURCE_LINE_RE.finditer(text))
    if not page_names or "<!-- page: " not in text:
        return text, lines
    visible = [line for line in lines
               if not ((m := _PAGE_ANCHOR_LINE.fullmatch(line.group()))
                       and m[1] in page_names)]
    return "".join(line.group() for line in visible), visible


def _page_blocks(
    text: str, offset: int, *, page_names: Collection[str] = (),
) -> tuple[MarkdownBlocks, str]:
    """解析整份输入，另取跨过指定切点的容器及叶块语法供下一页续接。"""
    parse_text, lines = _document_lines(text, page_names)
    rows: list[MarkdownTableRow] = []
    literals: list[tuple[int, int]] = []
    quoted: list[tuple[int, int, Literal["shell", "escaped"]]] = []
    carry: dict[int, str] = {}
    for token in _BLOCKS.parse(parse_text):
        if token.map is None:
            continue
        first, after = token.map
        left, right = lines[first].start(), lines[after - 1].end()
        if left < offset < right:
            _carry_block(carry, token.type, lines, first, offset)
        if token.type in ("code_block", "fence", "math_flow"):
            extent = (left, right)
            literals.append(extent)
            language = token.info.split() if token.type == "fence" else []
            style = _quote_style(language[0].lower()) if language else None
            if style is not None:
                quoted.append((*extent, style))
        if token.type == "table_source":
            rows.extend(_table_source_rows(token, first, after, lines))
    if text.startswith("#!"):
        interpreter = re.match(r"^\#![^\r\n]*?[/ \t](\w+)[ \t]*(?:-|[\r\n]|$)", text)
        style = _quote_style(interpreter[1]) if interpreter else None
        if style is not None:
            quoted = [(0, len(text), style)]
    prefix = "".join(carry[i] for i in sorted(carry))
    return MarkdownBlocks(tuple(rows), tuple(literals), tuple(quoted)), prefix


def structured_blocks(text: str) -> MarkdownBlocks:
    """单纯扫描正文时，只有潜在表格或有歧义的引号才需要完整块解析。"""
    marked_quotes = "'" in text and (
        "```" in text or "~~~" in text or text.startswith("#!")
    )
    if "|" in text or ":-" in text or "-:" in text or marked_quotes:
        return markdown_blocks(text)
    return MarkdownBlocks((), ())


def structured_value_ranges(
    rows: Sequence[MarkdownTableRow], start: int, end: int,
) -> Iterator[tuple[int, int]]:
    """结构化规则共同的扫描范围。普通文本可跨行，表格中的值限制在实际单元格。"""
    cursor = start
    index = bisect_left(rows, start + 1, key=lambda row: row.end)
    while index < len(rows) and rows[index].start < end:
        row = rows[index]
        if cursor < row.start:
            yield cursor, row.start
            cursor = row.start
        for pipe in row.separators:
            if pipe < cursor:
                continue
            if pipe >= end:
                break
            if cursor < pipe:
                yield cursor, pipe
            cursor = pipe + 1
        row_end = min(row.end, end)
        if cursor < row_end:
            yield cursor, row_end
            cursor = row_end
        index += 1
    if cursor < end:
        yield cursor, end


_LINE_CONTENT = re.compile(r"[^\r\n]+")
_BLOCK_PREFIX = re.compile(
    r"(?:[ \t]*(?:>[ \t]?|(?:#{1,6}|[-*+]|[0-9]{1,9}[.)])(?:[ \t]+|$)))+"
)


_FIELD_INLINE = MarkdownIt("commonmark", {"strikethrough_single_tilde": True})
_FIELD_INLINE.enable("strikethrough")
_FIELD_INLINE.inline.ruler.enableOnly(["text", "escape", "emphasis", "strikethrough"])


@dataclass(frozen=True)
class VisibleFieldLine:
    """字段行的可见文字、每个字符的原文位置，以及已解析的格式定界符。"""

    text: str
    positions: Sequence[int]
    delimiters: tuple[tuple[int, int], ...] = ()

    def ranges(self, start: int, end: int) -> Iterator[tuple[int, int]]:
        """跨格式的名称只编辑可见文字，保留各段边缘的空白和定界符。"""
        left = start
        for index in range(start + 1, end + 1):
            if index < end and self.positions[index] == self.positions[index - 1] + 1:
                continue
            part = self.text[left:index]
            if part.strip():
                begin = left + len(part) - len(part.lstrip())
                last = left + len(part.rstrip()) - 1
                yield self.positions[begin], self.positions[last] + 1
            left = index


def visible_field_line(line: str, offset: int) -> VisibleFieldLine:
    """读取块前缀之后的字段。只移除解析器实际配对的强调和删除线标记。"""
    prefix = _BLOCK_PREFIX.match(line)
    if prefix:
        offset += prefix.end()
        line = line[prefix.end():]
    literal = VisibleFieldLine(line, range(offset, offset + len(line)))
    if not any(marker in line for marker in "*_~"):
        return literal
    parts: list[str] = []
    positions: list[int] = []
    marks: list[tuple[int, int]] = []
    cursor = 0
    for token in _FIELD_INLINE.inline.parse(line, _FIELD_INLINE, {}, []):
        is_markup = token.nesting or token.type == "text_special"
        spelling = token.markup if is_markup else token.content
        if not line.startswith(spelling, cursor):
            return literal
        end = cursor + len(spelling)
        if token.nesting:
            marks.append((offset + cursor, offset + end))
        else:
            parts.append(spelling)
            positions.extend(range(offset + cursor, offset + end))
        cursor = end
    if cursor != len(line):
        return literal
    return VisibleFieldLine("".join(parts), positions, tuple(marks))


def multiline_content_ranges(
    text: str, start: int, end: int,
) -> Iterator[tuple[int, int]]:
    """跨行自动命中只编辑每行的内容，保留换行、空行、缩进和块前缀。"""
    for line in _LINE_CONTENT.finditer(text, start, end):
        left, right = line.span()
        if left == 0 or text[left - 1] in "\r\n":
            prefix = _BLOCK_PREFIX.match(text, left, right)
            if prefix:
                left = prefix.end()
        value = text[left:right]
        first = left + len(value) - len(value.lstrip())
        last = left + len(value.rstrip())
        if first < last:
            yield first, last


def mask_source_ranges(text: str, ranges: Sequence[tuple[int, int]]) -> str:
    """遮掩已知块的内容并保留字符偏移和换行。"""
    if not ranges:
        return text
    parts: list[str] = []
    cursor = 0
    for start, end in sorted(ranges):
        if end <= cursor:
            continue
        start = max(start, cursor)
        parts.extend((text[cursor:start], re.sub(r"[^\r\n]", " ", text[start:end])))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def contains_source_range(
    ranges: Sequence[tuple[int, int]], start: int, end: int,
) -> bool:
    """判断命中是否完全落在某个已排序、互不相交的原文区间内。"""
    index = bisect_right(ranges, start, key=lambda span: span[0]) - 1
    return index >= 0 and end <= ranges[index][1]


def editable_source_ranges(
    length: int, protected: Sequence[tuple[int, int]],
) -> Iterator[tuple[int, int]]:
    """在有序的内部元数据区间之间划出可扫描的原文区间。"""
    cursor = 0
    for start, end in protected:
        if cursor < start:
            yield cursor, start
        cursor = max(cursor, end)
    if cursor < length:
        yield cursor, length

#: 结构跨度模式，顺序即匹配优先级（代码段最先——其内可能含 ``< $`` 等结构字符，
#: 须整体保护；再标签 / 图片 / 链接目标 / 数学 / URL）。各分支均不含捕获组，
#: 故 ``re.split`` 只产出唯一外层捕获组（奇数段=保护段）。
#:
#: 两处与隐私正确性强相关的顺序约束：
#: 1. 链接只保护 ``](目标)``、放出可见 label —— label 是正文，可能含人名/机构名，
#:    必须进入脱敏/NER；图片仍整段保护（alt 多为 OCR 文件名，放出反易误检为人名）。
#:    图片分支须列在链接分支前（图片以 ``!`` 起首，二者起始字符不同，顺序为冗余防御）。
#: 2. 独立公式 ``$$...$$`` 须列在行内 ``$...$`` 前，否则起始 ``$$`` 会被行内分支
#:    当作一对空 ``$$`` 先吃掉，导致公式正文落入自由段被替换/暴露给云端 NER。
_STRUCTURE_PATTERNS: tuple[str, ...] = (
    r"```.*?```",                 # 围栏代码块（DOTALL 跨行）
    r"`[^`]*`",                   # 行内代码
    r"<[^>]+>",                   # HTML 标签（含 <img src=...> / <td ...> / </td>）
    r"!\[[^\]]*\]\([^)]*\)",      # markdown 图片：alt+src 整段保护
    r"\]\([^)]*\)",               # markdown 链接：只保护 ](目标)，放出 label
    r"\$\$.*?\$\$",               # LaTeX 独立公式 $$...$$（须先于行内 $...$）
    r"\$[^$]*\$",                 # LaTeX 行内数学（含 OCR 产的 `$ ... $`）
    r"https?://\S+",              # 裸 URL
)

#: 外层单捕获组：``re.split`` 后偶数下标=自由文本，奇数下标=保护段。
STRUCTURE_SPAN_RE: re.Pattern[str] = re.compile(
    "(" + "|".join(_STRUCTURE_PATTERNS) + ")",
    re.DOTALL,
)


def split_protected(text: str) -> list[str]:
    """按结构跨度切分：返回交替的 [自由, 保护, 自由, ...]（偶数下标=自由文本）。

    无任何结构时返回 ``[text]``（单个自由段）。供实体替换只改自由段、保护段原样拼回。
    """
    return STRUCTURE_SPAN_RE.split(text)


def mask_structure(text: str, fill: str = " ", *, preserve_lines: bool = False) -> str:
    """把结构跨度替换为等长填充字符（默认空格），保持其余偏移不变。

    供 NER 检测前清洗：结构内容被抹成空白后，spaCy 不会把图片名 / 标签碎片 /
    LaTeX 当成实体；正文（含表格单元格文本）原样保留以维持人名/机构名召回。
    """
    if preserve_lines:
        return STRUCTURE_SPAN_RE.sub(
            lambda m: re.sub(r"[^\r\n]", lambda _: fill, m.group()), text,
        )
    return STRUCTURE_SPAN_RE.sub(lambda m: fill * len(m.group(0)), text)
