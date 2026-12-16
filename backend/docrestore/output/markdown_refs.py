# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""按 Markdown 的实际块类型定位可展示的表、图片和归并器插入的页锚。"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from copy import copy
from heapq import merge
from html.parser import HTMLParser
from io import StringIO
from urllib.parse import unquote
from uuid import uuid4

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markdown_it.rules_block import StateBlock, html_block
from markdown_it.rules_block.fence import make_fence_rule
from markdown_it.rules_inline import (
    StateInline, autolink, backtick, html_inline, image, link,
)
from markdown_it.token import Token

from docrestore.source_formats import preview_key


def _with_position(
    rule: Callable[[StateInline, bool], bool],
) -> Callable[[StateInline, bool], bool]:
    """语法识别成功时记下起点，避免行内代码等节点吞掉的换行造成后续漂移。"""
    def tracked(state: StateInline, silent: bool) -> bool:
        start, count = state.pos, len(state.tokens)
        matched = rule(state, silent)
        # 未配对的反引号也会消费输入，但不产生代码节点。
        if matched and not silent and len(state.tokens) > count:
            if rule is link:
                # 只排除目标和标题，保留链接文字内的证据。
                start = state.md.helpers.parseLinkLabel(state, start, True) + 1
            state.tokens[-1].meta["source_start"] = start
            state.tokens[-1].meta["source_end"] = state.pos
        return matched

    return tracked


# 与阅读锚点共用定界规则。逐对消费转义，只到首个未转义的结束符。
# 阅读侧按 UTF-8 字节定位，行内解析器按字符定位，两者都按 ASCII 判断空白和数字。
MATH_PATTERN = (
    rb"(?P<display>\$\$(?:[^$\\]++|\\[\s\S]|\$(?!\$))++\$\$"
    rb"|\\\[(?:[^\\]++|\\[^\[\]])++\\\])"
    rb"|(?P<inline>\$(?![\s$])(?:[^$\\\r\n]++|\\[^\r\n]"
    rb"|(?:\r\n?+|\n)(?![ \t]*[\r\n]))++(?<!\s)\$(?!\d)"
    rb"|\\\((?:[^\\]++|\\[^()])++\\\))"
)
_MATH = re.compile(MATH_PATTERN.decode("ascii"), re.ASCII)


def _inline_formula(state: StateInline, silent: bool) -> bool:
    """连同定界符消费已配对的公式，避免内部示例先被解析成图片或标签。"""
    if state.src[state.pos] not in "$\\":
        return False
    match = _MATH.match(state.src, state.pos, state.posMax)
    if not match:
        return False
    if not silent:
        state.push("math_inline", "", 0).content = match[0]
    state.pos = match.end()
    return True


_MATH_FENCE = make_fence_rule(
    markers=("$",), min_markers=2, exact_match=True,
    token_type="math_flow", disallow_marker_in_info=("$",),  # noqa: S106
)


def _display_formula(state: StateBlock, start: int, stop: int, silent: bool) -> bool:
    """复用围栏的缩进、容器和行号判定，只接受顶层成对的独占行双美元号。"""
    pos = state.bMarks[start] + state.tShift[start]
    if state.level or not state.src.startswith("$$", pos):
        return False
    if state.src[pos:state.eMarks[start]].rstrip(" \t") != "$$":
        return False
    # 普通代码围栏允许文末自动闭合。用独立的令牌列表试读，不能让残缺公式吃掉后文。
    trial = copy(state)
    trial.tokens = []
    if not _MATH_FENCE(trial, start, stop, False):
        return False
    last = trial.line - 1
    if (last <= start + 1 or state.is_code_block(last)
            or not trial.tokens[0].content.strip()):
        return False
    end = state.bMarks[last] + state.tShift[last]
    if state.src[end:state.eMarks[last]].rstrip(" \t") != "$$":
        return False
    if not silent:
        state.line = trial.line
        state.tokens.extend(trial.tokens)
    return True


_TABLE_START = re.compile(r"<table(?=[\t >]|$)", re.I)


def _table_limit(state: StateBlock, start: int, stop: int) -> int | None:
    """只限制表格最后一段的终点。空行和独立页标仍由原解析器分块。"""
    if state.tokens:
        pending = state.tokens[-1].meta.get("table_limit")
        if isinstance(pending, int) and start < pending <= stop:
            return pending
    pos = state.bMarks[start] + state.tShift[start]
    if not _TABLE_START.match(state.src, pos, state.eMarks[start]):
        return None
    tags = _HTMLSpans()
    for row in range(start, stop):
        if state.isEmpty(row):
            continue
        if state.sCount[row] < state.blkIndent:
            break
        # 空行后重新起表由下一块处理，不能重复扫描后续全文或越过普通正文和围栏。
        if row > start and state.isEmpty(row - 1):
            pos = state.bMarks[row] + state.tShift[row]
            if (_TABLE_START.match(state.src, pos, state.eMarks[row])
                    or not html_block(state, row, stop, True)):
                break
        tags.feed(state.getLines(row, row + 1, state.blkIndent, True))
        if tags.finished and not tags.stack and not tags.literal:
            return row + 1
    return None


def _complete_table(state: StateBlock, start: int, stop: int, silent: bool) -> bool:
    """独立的 OCR 表格以最外层闭合行结束。其余 HTML 仍遵循原解析器。"""
    if silent or state.is_code_block(start):
        return False
    limit = _table_limit(state, start, stop)
    if limit is None or not html_block(state, start, limit, False):
        return False
    if state.line < limit:
        state.tokens[-1].meta["table_limit"] = limit
    elif state.line < stop and not state.isEmpty(state.line):
        state.tokens[-1].meta["separate_after"] = True
    return True


def configure_html_tables(parser: MarkdownIt) -> MarkdownIt:
    """独立的 OCR 表格只消费到闭合行。跨页脱敏窗口另有未闭合围栏的处理。"""
    parser.block.ruler.before("html_block", "complete_table", _complete_table)
    return parser


def configure_markdown(parser: MarkdownIt) -> MarkdownIt:
    """精修、资料库和导出共用表格与公式范围，不把公式正文解析为 HTML。"""
    parser.inline.ruler.before("escape", "math_inline", _inline_formula)
    parser.add_render_rule("math_inline", RendererHTML.text)
    parser.block.ruler.before(
        "fence", "math_flow", _display_formula, {"alt": ["paragraph", "reference"]},
    )
    parser.add_render_rule("math_flow", RendererHTML.code_block)
    return configure_html_tables(parser)


_PARSER = configure_markdown(
    MarkdownIt("commonmark", {"store_labels": True}).enable("table"),
)
_PARSER.inline.ruler.at("image", _with_position(image))
_PARSER.inline.ruler.at("link", _with_position(link))
_PARSER.inline.ruler.at("html_inline", _with_position(html_inline))
_PARSER.inline.ruler.at("backticks", _with_position(backtick))
_PARSER.inline.ruler.at("math_inline", _with_position(_inline_formula))
_EVIDENCE = configure_markdown(MarkdownIt("commonmark"))
for _name, _rule in (
    ("backticks", backtick), ("autolink", autolink), ("html_inline", html_inline),
    ("link", link), ("image", image),
):
    _EVIDENCE.inline.ruler.at(_name, _with_position(_rule))
_LITERAL = re.compile(r"^<(/?)(code|pre|textarea|template|title|script|style)\b", re.I)
_TABLE_CLOSE = r"</table[ \t\r\n\f]*>"
TABLE_RE = re.compile(r"<table\b[^>]*>.*?" + _TABLE_CLOSE, re.DOTALL | re.IGNORECASE)
_NEWLINE = re.compile(r"\r\n?|\n")
_TABLE_BOUNDARY = re.compile(r"<table(?=[\s>/])|" + _TABLE_CLOSE, re.I)
# 冒号后的第一格是分隔符。再往后的空格和普通大于号都可能属于真实页名。
_PAGE_LINE = re.compile(
    r"(?<![^\r\n])<!--[ \t]*page:[ \t]?"
    r"((?:(?!-->)[^\r\n])+?)[ \t]*-->[ \t]*(?=[\r\n]|\Z)",
)


def html_image_attributes(attrs: list[tuple[str, str | None]]) -> dict[str, str | None]:
    """同名属性只取首个。引号内的首尾 ASCII 空白不属于图片地址。"""
    values = dict(reversed(attrs))
    if src := values.get("src"):
        values["src"] = src.strip(" \t\n\r\f")
    return values


class VisibleHTMLText(HTMLParser):
    """取得渲染后 HTML 的可见文字，用于忽略纯格式差异。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.parts.append(" ")
        elif tag == "img":
            self.parts.append(html_image_attributes(attrs).get("alt") or "")

    def text(self) -> str:
        return " ".join("".join(self.parts).split())


def rendered_inline_text(text: str, *, env: dict[str, object] | None = None) -> str:
    """以整篇文档的引用定义解析行内格式，再比较实际显示文本。"""
    parser = VisibleHTMLText()
    parser.feed(_PARSER.renderInline(text, env))
    parser.close()
    return parser.text()


def inline_text_ranges(
    raw: bytes, env: dict[str, object],
) -> Iterator[tuple[int, int]]:
    """按解析器消费的字符区间推进原文字节坐标，保留 CRLF 和容器缩进。"""
    if not any(mark in raw for mark in (b"\x60", b"<", b"]")):
        yield 0, len(raw)
        return
    text = raw.decode()
    tokens: list[Token] = []
    _EVIDENCE.inline.parse(text, _EVIDENCE, env, tokens)
    cursor = offset = 0
    literal: list[str] = []
    for token in tokens:
        if "source_start" not in token.meta:
            continue
        start, end = token.meta["source_start"], token.meta["source_end"]
        if end <= start:
            continue
        begin = offset + len(text[cursor:start].encode())
        if not literal and begin > offset:
            yield offset, begin
        if token.type == "html_inline" and (tag := _LITERAL.match(token.content)):
            name = tag[2].lower()
            if not tag[1]:
                literal.append(name)
            elif literal and name == literal[-1]:
                literal.pop()
        offset = begin + len(text[start:end].encode())
        cursor = end
    if not literal and offset < len(raw):
        yield offset, len(raw)


def markdown_lines(text: str, *, keepends: bool = False) -> list[str]:
    """对齐 Markdown 行号。只认 CR、LF、CRLF，保留原文中的 Unicode 分隔符。"""
    lines = StringIO(text, newline="")
    return lines.readlines() if keepends else [line.rstrip("\r\n") for line in lines]


def markdown_blocks(
    text: str, kinds: Collection[str],
) -> Iterator[tuple[int, int, Token]]:
    """将 Markdown 块的行区间转换为原文字符区间，半开区间包含行末换行。"""
    starts = [0, *(m.end() for m in _NEWLINE.finditer(text)), len(text)]
    for token in _PARSER.parse(text):
        if token.type in kinds and token.map:
            yield starts[token.map[0]], starts[token.map[1]], token


def page_marker_candidates(text: str) -> Iterator[re.Match[str]]:
    """独立页标行可能位于跨页结构内。候选仅供比较、避让，不能证明来源。"""
    return _PAGE_LINE.finditer(text)


def page_marker_names(text: str) -> set[str]:
    """独立页标行的名称候选，其中也可能含有代码示例。"""
    return {m[1] for m in page_marker_candidates(text)}


def registered_page_names(
    text: str, page_keys: Collection[str] | None,
) -> list[str] | None:
    """按行序仅返回本册登记且当前唯一的页名。None 表示历史未登记。"""
    if page_keys is None:
        return None
    counts = Counter(m[1] for m in page_marker_candidates(text))
    return [name for name, count in counts.items()
            if count == 1 and preview_key(name) in page_keys]


def page_marker_sections(text: str) -> tuple[list[str], list[str]]:
    """仅比较成稿前后的页标行和间隔文字，保留开头、空页、重复及跨围栏的候选。"""
    parts = _PAGE_LINE.split(text)
    return parts[1::2], parts[::2]


def iter_page_markers(
    text: str, page_names: Collection[str] = (), *, unique_only: bool = False,
) -> Iterator[re.Match[str]]:
    """登记的独立锚行可跨越围栏。没有名单的历史文本才按顶层 HTML 注释识别。"""
    candidates = list(page_marker_candidates(text))
    if not candidates:
        return
    counts = Counter(candidate[1] for candidate in candidates)
    if page_names:
        for candidate in candidates:
            name = candidate[1]
            if name not in page_names:
                continue
            if counts[name] > 1:
                if unique_only:
                    continue
                raise ValueError("登记页锚与同名示例无法区分")
            yield candidate
        return
    starts = [0, *(m.end() for m in _NEWLINE.finditer(text))]
    examples = html_example_rows(text)
    html_lines = {starts[token.map[0]] for token in _PARSER.parse(text)
                  if token.type == "html_block" and token.level == 0 and token.map
                  and token.map[0] not in examples
                  and token.map[1] == token.map[0] + 1
                  and token.content.lstrip().startswith("<!--")}
    for candidate in candidates:
        if unique_only and counts[candidate[1]] != 1:
            continue
        if candidate.start() in html_lines:
            yield candidate


class _HTMLSpans(HTMLParser):
    """从临时渲染结果取回通过 Markdown 和 HTML 语法识别的最外层区间。"""

    def __init__(
        self, marker: str | None = None, targets: tuple[str, ...] = ("table",),
    ) -> None:
        super().__init__()
        self.marker = marker
        self.targets = targets
        self.finished = False
        self.stack: list[tuple[str, int | None]] = []
        self.literal: list[str] = []
        self.closed: int | None = None
        self.spans: list[tuple[int, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.targets and not self.literal:
            offset = dict(attrs).get(self.marker) if self.marker else None
            self.stack.append((tag, int(offset) if offset else None))
        elif tag in {"code", "pre", "textarea", "template", "title", "script", "style"}:
            self.literal.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.literal:
            if tag == self.literal[-1]:
                self.literal.pop()
        elif self.stack and tag == self.stack[-1][0]:
            _, start = self.stack.pop()
            self.finished = not self.stack
            self.closed = None if self.stack else start
        elif self.marker and tag.startswith(self.marker) and self.closed is not None:
            end = int(tag.removeprefix(self.marker))
            self.spans.append((self.closed, end))
            self.closed = None


def _html_spans(
    text: str, boundaries: re.Pattern[str], targets: tuple[str, ...],
) -> Iterator[tuple[int, int]]:
    """仅在副本标记原始偏移，围栏、公式、属性和注释中的标签不能参与配对。"""
    marker = "drspan-" + uuid4().hex + "-"

    def mark(boundary: re.Match[str]) -> str:
        # 无引号属性和空结束标签既不闭合引用/注释，也不改变原表的块类型。
        if boundary[0].startswith("</"):
            return f"{boundary[0]}</{marker}{boundary.end()}>"
        return f"{boundary[0]} {marker}={boundary.start()} "

    parser = _HTMLSpans(marker, targets)
    parser.feed(_PARSER.render(boundaries.sub(mark, text)))
    parser.close()
    yield from parser.spans


def rendered_tables(text: str) -> Iterator[re.Match[str]]:
    """返回可以按原文回查的实际外层表格。"""
    if "<table" not in text.lower():
        return
    for start, end in _html_spans(text, _TABLE_BOUNDARY, ("table",)):
        match = TABLE_RE.fullmatch(text, start, end)
        if match is not None:
            yield match


def exact_table_span(text: str, table: str) -> tuple[int, int] | None:
    """表在实际展示位置唯一出现时才允许替换或消解。"""
    spans = [match.span() for match in rendered_tables(text) if match[0] == table]
    return spans[0] if len(spans) == 1 else None


class _HTMLImages(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.images: list[tuple[int, int, int, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = html_image_attributes(attrs)
        src = values.get("src")
        if tag == "img" and src:
            row, column = self.getpos()
            width = len(self.get_starttag_text() or "")
            self.images.append((row - 1, column, width, src, values.get("alt") or ""))


def _image_tokens(token: Token) -> Iterator[tuple[int, int, int, str, str]]:
    if token.type == "image":
        src = token.attrGet("src")
        if isinstance(src, str) and src:
            width = token.meta["source_end"] - token.meta["source_start"]
            yield 0, 0, width, src, token.content
    elif token.type in ("html_inline", "html_block"):
        html = _HTMLImages()
        html.feed(token.content)
        html.close()
        yield from html.images


def _image_path(src: str) -> str:
    return unquote(src) if local_image_reference(src) else src


def _image_offsets(
    block: Token, starts: list[int],
) -> Iterator[tuple[int, int, str, str]]:
    """给出 Markdown 块内的起止字符位置，行内节点与原生 HTML 走同一映射。"""
    for token in block.children or [block]:
        if token.type not in {"image", "html_inline", "html_block"}:
            continue
        start = token.meta.get("source_start", 0)
        row = bisect_right(starts, start) - 1
        for offset, column, width, src, alt in _image_tokens(token):
            first = (starts[row + offset] if offset else start) + column
            yield first, first + width, src, alt


class _SourceRows:
    """按解析器的行序核对原文后缀，跳过容器前缀，还原表格里的转义竖线。"""

    def __init__(self, text: str) -> None:
        self.rows = _NEWLINE.split(text)
        self.starts = [0, *(m.end() for m in _NEWLINE.finditer(text))]
        self.cursor = 0

    def align(self, row: int, line: str, cell: bool) -> int | None:
        if row >= len(self.rows) or not (fragment := line.strip()):
            return None
        if cell:
            fragment = fragment.replace("|", r"\|")
        start = self.starts[row]
        at = self.rows[row].find(fragment, max(0, self.cursor - start))
        if at < 0:
            return None
        self.cursor = start + at + len(fragment)
        return start + at - (len(line) - len(line.lstrip()))

    def positions(
        self, token: Token, cell: bool,
    ) -> tuple[list[int], Callable[[int], tuple[int | None, int | None]]]:
        lines = _NEWLINE.split(token.content)
        starts = [0, *(m.end() for m in _NEWLINE.finditer(token.content))]
        # 空间上先出现的代码示例也消耗单元格，不能在更早的格子里找真实图片。
        first = token.map[0] if token.map else len(self.rows)
        bases = [self.align(first + i, line, cell) for i, line in enumerate(lines)]
        pipes = [i for i, ch in enumerate(token.content) if ch == "|"] if cell else []

        def locate(pos: int) -> tuple[int | None, int | None]:
            offset = bisect_right(starts, pos) - 1
            base = bases[offset]
            if base is None:
                return None, None
            return first + offset, base + pos - starts[offset] + bisect_left(pipes, pos)

        return starts, locate

    def block(
        self, token: Token, cell: bool,
    ) -> Iterator[tuple[int | None, int | None, int | None, str, str]]:
        starts, locate = self.positions(token, cell)
        for start, end, src, alt in _image_offsets(token, starts):
            row, left = locate(start)
            _, right = locate(end - 1)
            stop = right + 1 if right is not None else None
            yield row, left, stop, _image_path(src), alt


def _markdown_literals(text: str, html_blocks: bool) -> Iterator[tuple[int, int]]:
    """清理时保护完整代码和数学块，行内字面量仅保护实际定界范围。"""
    rows = _SourceRows(text)
    cell = False
    for block in _PARSER.parse(text):
        if block.type in ("tr_open", "tr_close"):
            cell = block.type == "tr_open"
        if not block.map:
            continue
        start, stop = block.map
        end = rows.starts[stop] if stop < len(rows.starts) else len(text)
        if block.type in ("code_block", "fence", "math_flow") or (
            html_blocks and block.type == "html_block"
        ):
            yield rows.starts[start], end
        elif block.type == "inline":
            literals = [t for t in block.children or ()
                        if t.type in ("code_inline", "math_inline")]
            if not literals:
                continue
            _, locate = rows.positions(block, cell)
            ranges = []
            for token in literals:
                _, left = locate(token.meta["source_start"])
                _, right = locate(token.meta["source_end"] - 1)
                if left is None or right is None or left > right:
                    # 解析器消化了容器前缀等字符，无法定位时不从本块删字。
                    yield rows.starts[start], end
                    break
                ranges.append((left, right + 1))
            else:
                yield from ranges


_HTML_CODE = re.compile(r"<(?:pre|code)(?=[\s>/])|</(?:pre|code)[ \t\r\n\f]*>", re.I)


def html_example_ranges(
    text: str, *, tables: bool = True,
) -> Iterator[tuple[int, int]]:
    """跨空行的 HTML 代码和表格可能同时含有普通的 Markdown 令牌。"""
    cells = (m.span() for m in rendered_tables(text)) if tables else iter(())
    if _HTML_CODE.search(text):
        yield from merge(_html_spans(text, _HTML_CODE, ("pre", "code")), cells)
    else:
        yield from cells


def html_example_rows(text: str) -> set[int]:
    """只排除行首处于完整 HTML 示例内的块，保留带有行内代码的真实标题。"""
    starts: list[int] = []
    rows: set[int] = set()
    for start, end in html_example_ranges(text):
        if not starts:
            starts = [0, *(m.end() for m in _NEWLINE.finditer(text))]
        rows.update(range(bisect_left(starts, start), bisect_left(starts, end)))
    return rows


def literal_ranges(
    text: str, *, tables: bool = False, html_blocks: bool = False,
) -> Iterator[tuple[int, int]]:
    """按原文顺序返回代码、公式及所需的 HTML 范围。交叠区间只保护一次。"""
    cursor = 0
    parts = html_example_ranges(text, tables=tables)
    for start, end in merge(_markdown_literals(text, html_blocks), parts):
        if end > cursor:
            yield max(cursor, start), end
            cursor = end


class PageImageLabels:
    """按篇登记引用定义。单页里已绑定的裁图不能被前页同名定义覆盖。"""

    def __init__(self) -> None:
        self._targets: dict[str, tuple[str, str]] = {}

    def _new_label(self, label: str, href: str, defined: Collection[str]) -> str:
        """只在同一成稿内区分图片，生成可重复的名称供批量和流式归并共用。"""
        digest = hashlib.sha256(href.encode()).hexdigest()[:16].upper()
        number = len(self._targets)
        while True:
            prefix = f"DR-IMG-{digest}-{number}"
            # 标签可跨行，优先仅加前缀。接近 CommonMark 的字符上限才改用短名。
            alias = f"{prefix} {label}"
            if len(alias) > 999:
                alias = prefix
            if alias not in self._targets and alias not in defined:
                return alias
            number += 1

    def bind(self, text: str) -> str:
        if "]:" not in text:
            return text
        env: dict[str, object] = {}
        blocks = _PARSER.parse(text, env)
        definitions = env.get("references")
        if not isinstance(definitions, dict):
            return text
        aliases: dict[str, str] = {}
        for label, ref in definitions.items():
            target = ref["href"], ref["title"]
            prior = self._targets.setdefault(label, target)
            if prior == target or not any(
                local_image_reference(unquote(href), include_ocr=True)
                for href in (prior[0], target[0])
            ):
                continue
            alias = self._new_label(label, target[0], definitions)
            aliases[label] = alias
            self._targets[alias] = target
        if not aliases:
            return text

        rows = _SourceRows(text)
        edits: list[tuple[int, int, str]] = []
        for label, alias in aliases.items():
            row = definitions[label]["map"][0]
            start = rows.starts[row] + rows.rows[row].index("[")
            match = re.compile(r"\[(?:\\[\s\S]|[^\\\]])*+\](?=:)").match(text, start)
            if match is None:
                raise ValueError("无法定位本页插图引用定义")
            edits.append((start, match.end(), self._renamed(match[0], alias)))
        edits.extend(self._usage_edits(text, blocks, rows, aliases))
        parts: list[str] = []
        cursor = 0
        for start, stop, replacement in sorted(edits):
            parts.extend((text[cursor:start], replacement))
            cursor = stop
        parts.append(text[cursor:])
        return "".join(parts)

    @staticmethod
    def _renamed(raw: str, alias: str, *, cell: bool = False) -> str:
        """保留原有多行标签的换行与容器。快捷和折叠引用需显式补上新标签。"""
        if len(raw) > 2 and " " in alias:
            return f"[{alias.partition(' ')[0]} {raw[1:]}"
        if cell:
            alias = alias.replace("|", r"\|")
        return f"[{alias}]"

    def _usage_edits(
        self, text: str, blocks: list[Token], rows: _SourceRows,
        aliases: dict[str, str],
    ) -> Iterator[tuple[int, int, str]]:
        """按解析器定位到实际引用；行内代码、围栏和同名普通文字均不改写。"""
        cell = False
        for block in blocks:
            if block.type in ("tr_open", "tr_close"):
                cell = block.type == "tr_open"
            elif block.type == "inline":
                _, locate = rows.positions(block, cell)
                for start, stop, alias in self._references(block, aliases):
                    _, left = locate(start - 1)
                    _, right = locate(stop - 1)
                    if (left is None or right is None
                            or text[left] != "]" or text[right] != "]"):
                        raise ValueError("无法定位本页插图引用")
                    raw = text[left + 1:right + 1]
                    yield left + 1, right + 1, self._renamed(raw, alias, cell=cell)

    def _references(
        self, block: Token, aliases: dict[str, str], base: int = 0,
    ) -> Iterator[tuple[int, int, str]]:
        """保留链接文字和图注，完整、折叠和快捷引用均只替换末尾的标签。"""
        link_alias = None
        for token in block.children or ():
            label = token.meta.get("label", "")
            if token.type == "link_open":
                link_alias = aliases.get(label)
            elif token.type == "link_close" and link_alias:
                start = base + token.meta["source_start"]
                yield start, base + token.meta["source_end"], link_alias
                link_alias = None
            elif token.type == "image":
                # 图注的行内令牌以 ![ 后的第一个字符为原点。
                inner = base + token.meta["source_start"] + len("![")
                yield from self._references(token, aliases, inner)
                if label in aliases:
                    start = inner + len(token.content) + 1
                    yield start, base + token.meta["source_end"], aliases[label]


def placed_images(
    text: str, env: dict[str, object] | None = None,
) -> Iterator[tuple[int | None, int | None, int | None, str, str]]:
    """产出原文行、字符起止、路径和替代文字。无法定位也保留清单所需的引用。"""
    rows = _SourceRows(text)
    cell = False
    for block in _PARSER.parse(text, env):
        if block.type in ("tr_open", "tr_close"):
            cell = block.type == "tr_open"
        elif block.type in ("inline", "html_block"):
            if cell or "![" in block.content or "<img" in block.content.lower():
                yield from rows.block(block, cell)


def image_locations(
    text: str, env: dict[str, object] | None = None,
) -> Iterator[tuple[int | None, int | None, str, str]]:
    """按原文顺序返回能核实的零基行号、字符起点和图片引用。"""
    for row, start, _, src, alt in placed_images(text, env):
        yield row, start, src, alt


def image_spans(
    text: str, env: dict[str, object] | None = None,
) -> Iterator[tuple[int, int, str]]:
    """仅导出已从解析节点两端映射回原文的完整区间。"""
    for _, start, end, src, _ in placed_images(text, env):
        if start is not None and end is not None and end > start:
            yield start, end, src


def image_references(
    text: str, env: dict[str, object] | None = None,
) -> Iterator[tuple[int | None, str, str]]:
    """保留引用定义解析结果、替代文字和可核实的原文行。"""
    for row, _, src, alt in image_locations(text, env):
        yield row, src, alt


def rendered_images(text: str) -> Iterator[tuple[int | None, str]]:
    """按阅读序返回实际图片和本地路径。找不到对应原文行时只保留关联。"""
    if "images/" not in text and "&" not in text:
        return
    for index, src, _ in image_references(text):
        if local_image_reference(src):
            yield index, src


def local_image_reference(src: str, *, include_ocr: bool = False) -> bool:
    """判断是否指向成稿插图或待绑定的单页 OCR 裁图。"""
    return src.startswith("images/") or (
        include_ocr and re.fullmatch(r"[^/\\]+_OCR/images/[^/\\]+", src) is not None
    )


def rendered_image_matches(
    text: str, candidates: Iterable[re.Match[str]],
) -> Iterator[re.Match[str]]:
    """在临时解析视图中给每个目标编号，将真正展示的图片映射回精确原文位置。

    相同路径可在同一行的代码示例与正文中同时出现。按路径或行号筛选会错认，
    Markdown token 又不提供行内源坐标，因此只在副本里标记候选的 target。
    """
    matches: list[re.Match[str]] = []
    parts: list[str] = []
    cursor = 0
    marker = f"images/{uuid4().hex}/"
    for match in candidates:
        start, end = match.span("target")
        if start < cursor:
            continue
        # 只加前缀。替换掉原文会使含空格等无效目标变成有效图片。
        parts.extend((text[cursor:start], f"{marker}{len(matches)}/", text[start:end]))
        cursor = end
        matches.append(match)
    if matches:
        parts.append(text[cursor:])
        visible = {src[len(marker):].split("/", 1)[0] for _, src in
                   rendered_images("".join(parts)) if src.startswith(marker)}
        yield from (match for i, match in enumerate(matches) if str(i) in visible)
