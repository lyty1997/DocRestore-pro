# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""比较精修前后的正文段落和冲突字段，保留来源次数与顺序。"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from html.parser import HTMLParser

from markdown_it import MarkdownIt

_PARSER = MarkdownIt("commonmark").enable("table")
_VOID_TAGS = frozenset({"area", "base", "br", "embed", "hr", "img", "input", "link",
                        "meta", "param", "source", "track", "wbr"})
_NON_TEXT_TAGS = frozenset({"script", "style", "template", "head", "title", "iframe"})
_FIELD = re.compile(r"^\s*([^:：|<>]{1,32})\s*[:：]\s*(\S.{0,200})\s*$")
_Section = tuple[str, int] | None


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
        attributes = dict(attrs)
        hidden = tag in _NON_TEXT_TAGS or (
            self.output and (
                tag in {"code", "details"}
                or any(name in attributes for name in ("hidden", "style", "class"))
                or (attributes.get("aria-hidden") or "").lower() == "true"
            )
        )
        self.stack.append((tag, hidden))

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
    """只读取真实段落；标题、表格和代码块不能冒充正文。"""
    env: dict[str, object] = {}
    tokens = _PARSER.parse(markdown, env)
    result: list[tuple[str, str, bool, int]] = []
    parser = _VisibleProse(output=output)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        parser.feed(_PARSER.renderer.render([token], _PARSER.options, env))
        if (token.type == "paragraph_open" and index + 1 < len(tokens)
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
    """每个来源段落须由不同的输出段落按序承接。"""
    if source == output:
        return True
    remaining = iter(_paragraphs(output, output=True))
    return all(
        any(available and (raw == source_raw or visible == source_visible)
            for raw, visible, available, _ in remaining)
        for source_raw, source_visible, _, _ in _paragraphs(source, output=False)
    )


def _visible_inline(markdown: str) -> str:
    """读取行内可见文字，隐藏节点、代码和图片不能冒充记录字段。"""
    parser = _VisibleProse(output=True)
    parser.feed(_PARSER.renderInline(markdown))
    parser.close()
    return parser.text()


def _h2_sections(markdown: str) -> tuple[list[int], list[_Section]]:
    """同名 H2 按出现顺序区分，避免字段被移动到其他记录。"""
    env: dict[str, object] = {}
    tokens = _PARSER.parse(markdown, env)
    parser = _VisibleProse(output=True)
    counts: Counter[str] = Counter()
    lines: list[int] = []
    sections: list[_Section] = []
    for index, token in enumerate(tokens[:-1]):
        parser.feed(_PARSER.renderer.render([token], _PARSER.options, env))
        if (token.type != "heading_open" or token.tag != "h2" or token.map is None
                or tokens[index + 1].type != "inline"
                or any(hidden for _, hidden in parser.stack)):
            continue
        title = _visible_inline(tokens[index + 1].content).casefold()
        if not title:
            continue
        counts[title] += 1
        lines.append(token.map[0])
        sections.append((title, counts[title]))
    parser.close()
    return lines, sections


def _record_fields(markdown: str, *, output: bool) -> list[tuple[_Section, str, str]]:
    headings, sections = _h2_sections(markdown)
    fields: list[tuple[_Section, str, str]] = []
    for raw, _, available, line_no in _paragraphs(markdown, output=output):
        if not available:
            continue
        section_index = bisect_right(headings, line_no) - 1
        section = sections[section_index] if section_index >= 0 else None
        for line in raw.splitlines():
            if ":" not in line and "：" not in line:
                continue
            match = _FIELD.fullmatch(_visible_inline(line))
            if match is None:
                continue
            key = " ".join(match.group(1).split()).casefold()
            value = match.group(2).strip()
            if any(char.isalpha() for char in key) and not value.startswith("//"):
                fields.append((section, key, value))
    return fields


def preserves_distinct_record_fields(source: str, output: str) -> bool:
    """同名异值字段须在原 H2 和顺序中保留；普通正文仍可精修。"""
    if source == output:
        return True
    source_fields = _record_fields(source, output=False)
    values: dict[str, set[str]] = defaultdict(set)
    for _, key, value in source_fields:
        values[key].add(value)
    conflicting = {key for key, seen in values.items() if len(seen) > 1}
    if not conflicting:
        return True
    by_section: dict[_Section, list[tuple[str, str]]] = defaultdict(list)
    for section, key, value in _record_fields(output, output=True):
        by_section[section].append((key, value))
    remaining = {section: iter(fields) for section, fields in by_section.items()}
    for section, key, value in source_fields:
        if key not in conflicting:
            continue
        candidates = remaining.get(section)
        if candidates is None or not any(pair == (key, value) for pair in candidates):
            return False
    return True
