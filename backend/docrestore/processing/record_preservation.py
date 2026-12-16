# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""比较精修前后的正文段落和冲突字段，保留来源次数与顺序。"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from html.parser import HTMLParser
from itertools import zip_longest
from urllib.parse import unquote

from markdown_it import MarkdownIt

from docrestore.output.markdown_refs import (
    configure_markdown, html_image_attributes, local_image_reference, markdown_lines,
    page_marker_sections, rendered_inline_text,
)
from docrestore.processing.cleaner import ui_button_lines
from docrestore.processing.table_dedup import HTMLTableRecords

_PARSER = configure_markdown(MarkdownIt("commonmark").enable("table"))
_VOID_TAGS = frozenset({"area", "base", "br", "embed", "hr", "img", "input", "link",
                        "meta", "param", "source", "track", "wbr"})
_NON_TEXT_TAGS = frozenset({"script", "style", "template", "head", "title", "iframe"})
_FIELD = re.compile(r"^\s*([^:：|<>]{1,32})\s*[:：]\s*(\S.{0,200})\s*$")
_Section = tuple[str, int] | None
_Asset = tuple[_Section, str, str]
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|"
    r"opacity\s*:\s*0(?:\.0+)?)\s*(?:!important\s*)?(?:;|$)", re.I,
)


class _VisibleProse(HTMLParser):
    """图片替代文字、隐藏节点和代码不能冒充模型保留的普通正文。"""

    def __init__(self, *, output: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.output = output
        self.stack: list[tuple[str, bool]] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_TAGS:
            if tag == "br" and not any(hidden for _, hidden in self.stack):
                self.parts.append(" ")
            return
        self.stack.append((tag, self.hidden_tag(tag, dict(reversed(attrs)))))

    def hidden_tag(self, tag: str, attributes: dict[str, str | None]) -> bool:
        return tag in _NON_TEXT_TAGS or (
            self.output and (
                tag in {"code", "details"}
                or any(name in attributes for name in ("hidden", "style", "class"))
                or (attributes.get("aria-hidden") or "").lower() == "true"
            )
        )

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if not any(hidden for _, hidden in self.stack):
            self.parts.append(data)

    def text(self) -> str:
        return " ".join("".join(self.parts).split())


def _paragraphs(markdown: str, *, output: bool) -> list[tuple[str, str, bool, int]]:
    """读取真实段落和展示公式，标题、表格和代码块不能冒充正文。"""
    env: dict[str, object] = {}
    tokens = _PARSER.parse(markdown, env)
    result: list[tuple[str, str, bool, int]] = []
    parser = _VisibleProse(output=output)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        parser.feed(_PARSER.renderer.render([token], _PARSER.options, env))
        if token.type == "math_flow" and token.map:
            # 完整公式算一条记录。内部图片或标题写法不能再作为独立证据。
            raw = f"$$\n{token.content}$$"
            available = not any(hidden for _, hidden in parser.stack)
            result.append((raw, raw, available, token.map[0]))
        elif (token.type == "paragraph_open" and index + 1 < len(tokens)
              and tokens[index + 1].type == "inline"):
            index += 1
            raw = tokens[index].content
            available = not any(hidden for _, hidden in parser.stack)
            parser.parts.clear()
            parser.feed(_PARSER.renderer.render([tokens[index]], _PARSER.options, env))
            visible = parser.text()
            if visible or output:
                result.append((raw, visible, available, (tokens[index].map or [0])[0]))
        index += 1
    parser.close()
    return result


def preserves_prose_paragraphs(source: str, output: str) -> bool:
    """每个来源段落须由原所属标题下的不同输出段落按序承接。"""
    if source == output:
        return True
    source_lines, source_titles = _sections(source, h2_only=False)
    titles = {title for title, _ in source_titles}
    lines, sections = _sections(output, h2_only=False, titles=titles)
    remaining = iter(_paragraphs(output, output=True))
    for source_raw, source_visible, _, line in _paragraphs(source, output=False):
        pos = bisect_right(source_lines, line) - 1
        section = source_titles[pos] if pos >= 0 else None
        for raw, visible, available, row in remaining:
            index = bisect_right(lines, row) - 1
            actual = sections[index] if index >= 0 else None
            if (available and section == actual
                    and (raw == source_raw or visible == source_visible)):
                break
        else:
            return False
    return True


def _visible_inline(markdown: str) -> str:
    """读取行内可见文字，隐藏节点、代码和图片不能冒充记录字段。"""
    parser = _VisibleProse(output=True)
    parser.feed(_PARSER.renderInline(markdown))
    parser.close()
    return parser.text()


def _sections(
    markdown: str, *, h2_only: bool, titles: set[str] | None = None,
) -> tuple[list[int], list[tuple[str, int]]]:
    """同名标题按出现次序区分，只接受可见标题作为位置依据。"""
    env: dict[str, object] = {}
    tokens = _PARSER.parse(markdown, env)
    parser = _VisibleProse(output=True)
    counts: Counter[str] = Counter()
    lines: list[int] = []
    sections: list[tuple[str, int]] = []
    for index, token in enumerate(tokens[:-1]):
        parser.feed(_PARSER.renderer.render([token], _PARSER.options, env))
        if (token.type != "heading_open" or (h2_only and token.tag != "h2")
                or token.map is None
                or tokens[index + 1].type != "inline"
                or any(hidden or tag == "table" for tag, hidden in parser.stack)):
            continue
        title = rendered_inline_text(tokens[index + 1].content, env=env)
        if not title or (titles is not None and title not in titles):
            continue
        counts[title] += 1
        lines.append(token.map[0])
        sections.append((title, counts[title]))
    parser.close()
    return lines, sections


class _ReadingOrder(_VisibleProse):
    """在一次渲染中读取标题、段落、表和插图，保留同一行和表内的先后关系。"""

    def __init__(self) -> None:
        super().__init__(output=True)
        self.records: list[_Asset] = []
        self.titles: Counter[str] = Counter()
        self.section: _Section = None
        self.table: HTMLTableRecords | None = None

    def hidden_tag(self, tag: str, attributes: dict[str, str | None]) -> bool:
        return (tag in _NON_TEXT_TAGS or tag == "textarea" or "hidden" in attributes
                or (tag == "details" and "open" not in attributes)
                or (attributes.get("aria-hidden") or "").lower() == "true"
                or bool(_HIDDEN_STYLE.search(attributes.get("style") or "")))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        super().handle_starttag(tag, attrs)
        if any(hidden for _, hidden in self.stack):
            return
        if tag == "table" and self.table is None:
            self.table = HTMLTableRecords()
            self.records.append((self.section, "table_start", ""))
        if self.table is not None:
            self.table.handle_starttag(tag, attrs)
        if tag in _HEADINGS or tag == "p":
            self.parts.clear()
        elif tag == "img":
            attributes = html_image_attributes(attrs)
            src = attributes.get("src") or ""
            if (local_image_reference(src, include_ocr=True)
                    and not self.hidden_tag(tag, attributes)):
                self.records.append((self.section, "image", unquote(src)))

    def handle_endtag(self, tag: str) -> None:
        visible = not any(hidden for _, hidden in self.stack)
        super().handle_endtag(tag)
        if not visible:
            return
        if self.table is not None:
            self.table.handle_endtag(tag)
            if self.table.depth == 0:
                self.records.append((self.section, "table", self.table.signature()))
                self.table = None
        elif tag in _HEADINGS and (title := self.text()):
            self.titles[title] += 1
            self.section = title, self.titles[title]
        elif tag == "p" and (paragraph := self.text()):
            self.records.append((self.section, "paragraph", paragraph))

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self.table is not None and not any(hidden for _, hidden in self.stack):
            self.table.handle_data(data)

    @classmethod
    def read(cls, markdown: str) -> list[_Asset]:
        parser = cls()
        parser.feed(_PARSER.render(markdown))
        parser.close()
        return parser.records


def preserves_tables_and_images(source: str, output: str) -> bool:
    """每张来源表及插图在原来的标题下按序出现，同形记录分次匹配。"""
    if (source == output or ("|" not in source and "images/" not in source
                             and "<table" not in source.lower())):
        return True
    records = _ReadingOrder.read(source)
    if not any(kind != "paragraph" for _, kind, _ in records):
        return True
    proposed = _ReadingOrder.read(output)
    anchors = {r for r in proposed if r[1] == "paragraph"}
    remaining = iter(proposed)
    return all(r in remaining for r in records if r[1] != "paragraph" or r in anchors)


_Paragraphs = dict[_Section, list[tuple[str, str]]]


def _section_paragraphs(
    markdown: str, *, output: bool, titles: set[str] | None = None,
) -> _Paragraphs:
    headings, sections = _sections(markdown, h2_only=titles is None, titles=titles)
    paragraphs: _Paragraphs = {section: [] for section in sections}
    paragraphs[None] = []
    for raw, visible, available, line_no in _paragraphs(markdown, output=output):
        if not available:
            continue
        section_index = bisect_right(headings, line_no) - 1
        section = sections[section_index] if section_index >= 0 else None
        field = _FIELD.fullmatch(visible)
        if field is not None:
            visible = f"{field[1].strip().casefold()}: {field[2].strip()}"
        paragraphs[section].append((raw, visible))
    return paragraphs


def _field_lines(raw: str) -> list[str]:
    """同一段落中，独占一行的字段标签可与下一行的值配对。"""
    lines = [_visible_inline(line) for line in markdown_lines(raw)]
    return [
        f"{line} {lines[index + 1]}"
        if line.endswith((":", "：")) and index + 1 < len(lines)
        and not _FIELD.fullmatch(lines[index + 1]) else line
        for index, line in enumerate(lines)
    ]


def _record_fields(paragraphs: _Paragraphs) -> list[tuple[_Section, str, str]]:
    fields: list[tuple[_Section, str, str]] = []
    for section, blocks in paragraphs.items():
        for line in (value for raw, _ in blocks if ":" in raw or "：" in raw
                     for value in _field_lines(raw)):
            match = _FIELD.fullmatch(line)
            if match is None:
                continue
            key = " ".join(match.group(1).split()).casefold()
            value = match.group(2).strip()
            if any(char.isalpha() for char in key) and not value.startswith("//"):
                fields.append((section, key, value))
    return fields


def _keeps_different_rows(
    source: _Paragraphs, output: _Paragraphs, sections: list[tuple[str, int]],
) -> bool:
    """只有尾段能区分记录时保留其值；已各自定位的记录允许改写附加说明。"""
    remaining = [iter(output.get(section, [])) for section in sections]
    identified = False
    for row in zip_longest(*(source[key] for key in sections), fillvalue=("", "")):
        values = {visible for _, visible in row}
        if len(values) == 1 or (identified and "" in values):
            continue
        for (raw, visible), candidates in zip(row, remaining, strict=True):
            if visible and not any(r == raw or v == visible for r, v in candidates):
                return False
        identified = identified or ("" not in values and len(values) == len(sections))
    return True


def _keeps_paragraph_order(
    source: list[tuple[str, str]], output: list[tuple[str, str]],
) -> bool:
    """已对齐的正文按序承接；新增副本或隐藏段落不能补足独立记录。"""
    by_raw = dict(source)
    before = [visible for _, visible in source]
    after = [value for raw, visible in output if (value := visible or by_raw.get(raw))]
    anchors = set(after)
    if len(after) < len(before) or len(anchors) < len(set(before)):
        return False
    remaining = iter(after)
    return all(value in remaining for value in before if value in anchors)


def _preserves_repeated_sections(source: _Paragraphs, output: _Paragraphs) -> bool:
    """对照同名 H2 的对应段落；差异值可跨行或没有字段标签。"""
    groups: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for section in source:
        if section is not None:
            groups[section[0]].append(section)
    return all(_keeps_different_rows(source, output, group)
               for group in groups.values() if len(group) > 1)


def preserves_distinct_record_fields(source: str, output: str) -> bool:
    """同名异值字段须在原 H2 和顺序中保留；普通正文仍可精修。"""
    if source == output:
        return True
    original = _section_paragraphs(source, output=False)
    proposed = _section_paragraphs(
        output, output=True, titles={s[0] for s in original if s is not None},
    )
    if any(section not in proposed
           or not _keeps_paragraph_order(blocks, proposed[section])
           for section, blocks in original.items()):
        return False
    if not _preserves_repeated_sections(original, proposed):
        return False
    source_fields = _record_fields(original)
    values: dict[str, set[str]] = defaultdict(set)
    for _, key, value in source_fields:
        values[key].add(value)
    conflicting = {key for key, seen in values.items() if len(seen) > 1}
    if not conflicting:
        return True
    by_section: dict[_Section, list[tuple[str, str]]] = defaultdict(list)
    for section, key, value in _record_fields(proposed):
        by_section[section].append((key, value))
    remaining = {section: iter(fields) for section, fields in by_section.items()}
    for section, key, value in source_fields:
        if key not in conflicting:
            continue
        candidates = remaining.get(section)
        if candidates is None or not any(pair == (key, value) for pair in candidates):
            return False
    return True


def _line_pages(parts: list[str]) -> dict[str, set[int]]:
    """保留同形行的全部来源位置。行内加粗、链接等格式变化也能核对可见内容。"""
    positions: dict[str, set[int]] = defaultdict(set)
    for index, part in enumerate(parts):
        for raw in markdown_lines(part):
            line = raw.strip()
            if not any(c.isalnum() for c in line):
                continue
            if any(mark in line for mark in "*_`[<&\\"):
                line = rendered_inline_text(line) or line
            positions[" ".join(line.split())].add(index)
    return positions


def preserves_page_positions(source: str, output: str) -> bool:
    """核对完整页标序列和能在两份稿件中对照的正文行，允许同页内编辑。"""
    if source == output:
        return True
    names, original = page_marker_sections(source)
    proposed, revised = page_marker_sections(output)
    if names != proposed:
        return False
    if not names:
        return True
    before = _line_pages(original)
    return all(
        text not in before or pages <= before[text]
        for text, pages in _line_pages(revised).items()
    )


def preserves_ui_examples(source: str, output: str) -> bool:
    """保留结构内复制按钮示例的次数和顺序，独立的同名按钮不能顶替示例。"""
    if source == output or "复制代码" not in source:
        return True
    remaining = (
        m[0].strip() for _, m, protected in ui_button_lines(output) if protected
    )
    return all(
        m[0].strip() in remaining
        for _, m, protected in ui_button_lines(source) if protected
    )


def preserves_plain_records(source: str, output: str) -> bool:
    """普通精修保留来源表格及冲突记录，允许改写其他说明。"""
    return (
        preserves_page_positions(source, output)
        and preserves_ui_examples(source, output)
        and preserves_tables_and_images(source, output)
        and preserves_distinct_record_fields(source, output)
    )
