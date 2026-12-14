# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""按 Markdown 的实际块类型定位可展示的表、图片和归并器插入的页锚。"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from html.parser import HTMLParser
from urllib.parse import unquote
from uuid import uuid4

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline, html_inline, image
from markdown_it.token import Token


def _with_start(
    rule: Callable[[StateInline, bool], bool],
) -> Callable[[StateInline, bool], bool]:
    """语法识别成功时记下起点，避免行内代码等节点吞掉的换行造成后续漂移。"""
    def tracked(state: StateInline, silent: bool) -> bool:
        start = state.pos
        matched = rule(state, silent)
        if matched and not silent:
            state.tokens[-1].meta["source_start"] = start
        return matched

    return tracked


_PARSER = MarkdownIt("commonmark").enable("table")
_PARSER.inline.ruler.at("image", _with_start(image))
_PARSER.inline.ruler.at("html_inline", _with_start(html_inline))
TABLE_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.DOTALL | re.IGNORECASE)
_NEWLINE = re.compile(r"\r\n?|\n")
_TABLE_BOUNDARY = re.compile(r"<table(?=[\s>/])|</table>", re.I)
_PAGE_LINE = re.compile(
    r"^<!--[ \t]*page:[ \t]*([^\r\n>]+?)[ \t]*-->[ \t]*(?=\r?$)", re.M,
)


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
            self.parts.append(dict(attrs).get("alt") or "")

    def text(self) -> str:
        return " ".join("".join(self.parts).split())


def rendered_inline_text(text: str, *, env: dict[str, object] | None = None) -> str:
    """以整篇文档的引用定义解析行内格式，再比较实际显示文本。"""
    parser = VisibleHTMLText()
    parser.feed(_PARSER.renderInline(text, env))
    parser.close()
    return parser.text()


def iter_page_markers(
    text: str, page_names: Collection[str] = (),
) -> Iterator[re.Match[str]]:
    """登记的独立锚行可跨越围栏；其余只接受独立的顶层 HTML 注释。"""
    candidates = list(_PAGE_LINE.finditer(text))
    if not candidates:
        return
    starts = [0, *(m.end() for m in _NEWLINE.finditer(text))]
    html_lines = {starts[token.map[0]] for token in _PARSER.parse(text)
                  if token.type == "html_block" and token.level == 0 and token.map
                  and token.map[1] == token.map[0] + 1
                  and token.content.lstrip().startswith("<!--")}
    counts = Counter(candidate[1] for candidate in candidates)
    for candidate in candidates:
        if (candidate[1] in page_names and counts[candidate[1]] > 1
                and candidate.start() not in html_lines):
            raise ValueError("登记页锚与块内同名示例无法区分")
        if candidate.start() in html_lines or candidate[1] in page_names:
            yield candidate


class _HTMLTableSpans(HTMLParser):
    """从临时渲染结果取回通过 HTML 和 Markdown 语法识别的外层表区间。"""

    def __init__(self, marker: str) -> None:
        super().__init__()
        self.marker = marker
        self.stack: list[int | None] = []
        self.literal: list[str] = []
        self.closed: int | None = None
        self.spans: list[tuple[int, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"code", "pre", "textarea", "template", "title", "script", "style"}:
            self.literal.append(tag)
        elif tag == "table" and not self.literal:
            offset = dict(attrs).get(self.marker)
            self.stack.append(int(offset) if offset else None)

    def handle_endtag(self, tag: str) -> None:
        if self.literal:
            if tag == self.literal[-1]:
                self.literal.pop()
        elif tag == "table" and self.stack:
            start = self.stack.pop()
            self.closed = None if self.stack else start
        elif tag.startswith(self.marker) and self.closed is not None:
            end = int(tag.removeprefix(self.marker))
            self.spans.append((self.closed, end))
            self.closed = None


def rendered_tables(text: str) -> Iterator[re.Match[str]]:
    """在副本里标记原始偏移，让 Markdown 与 HTML 解析器识别真正的表格。"""
    if "<table" not in text.lower():
        return
    marker = "drtable-" + uuid4().hex + "-"

    def mark(boundary: re.Match[str]) -> str:
        # 无引号属性和空结束标签既不闭合引用/注释，也不改变原表的块类型。
        if boundary[0].startswith("</"):
            return f"{boundary[0]}</{marker}{boundary.end()}>"
        return f"{boundary[0]} {marker}={boundary.start()} "

    parser = _HTMLTableSpans(marker)
    parser.feed(_PARSER.render(_TABLE_BOUNDARY.sub(mark, text)))
    parser.close()
    for start, end in parser.spans:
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
        self.images: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        src = dict(attrs).get("src")
        if tag == "img" and src and local_image_reference(src):
            self.images.append((self.getpos()[0] - 1, unquote(src)))


def _image_offsets(block: Token) -> Iterator[tuple[int, str]]:
    """在解析器保留的块内定位 Markdown 图片或 HTML 标签起始行。"""
    starts = [0, *(m.end() for m in _NEWLINE.finditer(block.content))]
    for token in block.children or [block]:
        if token.type not in {"image", "html_inline", "html_block"}:
            continue
        start = token.meta.get("source_start", 0)
        row = bisect_right(starts, start) - 1
        if token.type == "image":
            src = token.attrGet("src")
            if isinstance(src, str) and local_image_reference(src):
                yield row, unquote(src)
        else:
            html = _HTMLImages()
            html.feed(token.content)
            html.close()
            for offset, src in html.images:
                yield row + offset, src


def rendered_images(text: str) -> Iterator[tuple[int | None, str]]:
    """按阅读序返回实际图片和本地路径。找不到对应原文行时只保留关联。"""
    if "images/" not in text:
        return
    rows = _NEWLINE.split(text)
    for block in _PARSER.parse(text):
        if block.type not in {"inline", "html_block"}:
            continue
        source = _NEWLINE.split(block.content)
        for offset, src in _image_offsets(block):
            index = None
            if block.map and 0 <= offset < len(source):
                row = block.map[0] + offset
                fragment = source[offset].strip()
                if (row < min(block.map[1], len(rows))
                        and fragment and fragment in rows[row]):
                    index = row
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
        parts.extend((text[cursor:start], f"{marker}{len(matches)}/"))
        cursor = end
        matches.append(match)
    if matches:
        parts.append(text[cursor:])
        visible = {src[len(marker):].split("/", 1)[0] for _, src in
                   rendered_images("".join(parts)) if src.startswith(marker)}
        yield from (match for i, match in enumerate(matches) if str(i) in visible)
