# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""记录替换的来源，使原文、已生成的代号和缓存中的代号引用可以区分。"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from docrestore.pipeline.config import PIIConfig


class RedactedText(str):
    """可直接复用的字符串结果，附带这份结果中实际写入的区间。"""

    generated: tuple[tuple[int, int], ...]

    def __new__(
        cls, value: str, generated: Sequence[tuple[int, int]] = (),
    ) -> RedactedText:
        obj = super().__new__(cls, value)
        obj.generated = tuple(generated)
        return obj


_REF_PREFIX = "DRalias"
_REF_WIDTH = len(_REF_PREFIX) + 32
_REF_RE = re.compile(_REF_PREFIX + r"[0-9a-f]{32}")


class CodeRequestAliases:
    """仅在本次代码任务内保存请求引用及其原值；本地修复始终使用源码行号。"""

    _pattern = re.compile(r"DRcode[0-9a-f]{32}")

    def __init__(self) -> None:
        self._by_value: dict[tuple[str, str], str] = {}
        self._by_ref: dict[str, tuple[str, str]] = {}

    @property
    def has_references(self) -> bool:
        return bool(self._by_ref)

    def encode(self, text: str, spans: Iterator[tuple[int, int, str]]) -> str:
        """用语法中性的引用投影已确认的编辑，逐行保留缩进和换行。"""
        parts: list[str] = []
        cursor = 0
        for left, right, display in spans:
            parts.append(text[cursor:left])
            for line in re.split(r"(\r\n|\r|\n)", text[left:right]):
                value = line.strip()
                if value:
                    key = (self.restore(value), display)
                    if key not in self._by_value:
                        ref = "DRcode" + uuid4().hex
                        self._by_value[key] = ref
                        self._by_ref[ref] = key
                    line = line.replace(value, self._by_value[key], 1)
                    display = ""
                parts.append(line)
            cursor = right
        parts.append(text[cursor:])
        return "".join(parts)

    def protected_text(self, text: str) -> str:
        """同一份请求材料重复经过规则时保留已签发的引用。"""
        spans = [m.span() for m in self._pattern.finditer(text)
                 if m.group() in self._by_ref]
        return RedactedText(text, spans) if spans else text

    def restore(self, text: str) -> str:
        """只为本地诊断恢复源码。"""
        return self._pattern.sub(lambda m: self._by_ref[m.group()][0]
                                 if m.group() in self._by_ref else m.group(), text)

    def request_column(self, line: str, column: int) -> int:
        """从本机诊断的一基列号映射到请求行。零表示该列无法精确定位。"""
        if column < 1:
            return 0
        delta = 0
        for match in self._pattern.finditer(line):
            entry = self._by_ref.get(match.group())
            if entry is None:
                continue
            original = entry[0]
            offset = match.start() - delta
            # 各诊断器对制表符和非 ASCII 采用的列单位不同。
            if (not original.isascii() or "\t" in original
                    or not line.isascii() or "\t" in line):
                return 0
            if column - 1 <= offset:
                break
            if column - 1 < offset + len(original):
                return 0
            delta += len(match.group()) - len(original)
        projected = column + delta
        return projected if projected <= len(line) + 1 else 0

    def display(self, text: str) -> str:
        """模型即使将引用移到别处，发布时也只取该次命中的展示值。"""
        return self._pattern.sub(lambda m: self._by_ref[m.group()][1]
                                 if m.group() in self._by_ref else m.group(), text)


class TaskAliases:
    """拼段、JSON 提示词和模型回显均传递任务内引用，展示时才展开用户代号。"""

    def __init__(self, entries: tuple[tuple[str, str], ...]) -> None:
        self.entries = entries
        self.refs = tuple(_REF_PREFIX + uuid4().hex for _ in entries)
        self.by_entry = dict(zip(entries, self.refs, strict=True))
        self.slots = {ref: i for i, ref in enumerate(self.refs)}

    def matches(self, text: str) -> Iterator[re.Match[str]]:
        """仅本任务分配的引用拥有来源证据。"""
        return (m for m in _REF_RE.finditer(text) if m.group() in self.slots)

    def pack(self, text: str) -> str | list[str | int]:
        """缓存只记录字面片段与代号序号，续跑可以绑定到新任务的引用。"""
        parts: list[str | int] = []
        pos = 0
        for match in self.matches(text):
            parts.extend((text[pos:match.start()], self.slots[match.group()]))
            pos = match.end()
        if not parts:
            return text
        parts.append(text[pos:])
        return parts

    def unpack(self, packed: object) -> str:
        """读取缓存的字面文本或交替的文本与引用，拒绝无效的序号和数据类型。"""
        if isinstance(packed, str):
            return packed
        if not isinstance(packed, list) or not packed or len(packed) % 2 != 1:
            raise ValueError("代号缓存片段格式无效")
        parts: list[str] = []
        for i, part in enumerate(packed):
            if i % 2 == 0 and isinstance(part, str):
                parts.append(part)
            elif i % 2 and type(part) is int and 0 <= part < len(self.refs):
                parts.append(self.refs[part])
            else:
                raise ValueError("代号缓存引用无效")
        return "".join(parts)


active_aliases: ContextVar[TaskAliases | None] = ContextVar("pii_aliases", default=None)


@contextmanager
def alias_scope(config: PIIConfig | None) -> Iterator[None]:
    """一份文档独享代号引用，包括在当前任务中新建的协程与工作线程。"""
    entries = tuple(sorted({
        (word.word, word.code or config.custom_words_placeholder)
        for word in config.custom_sensitive_words if word.word
    })) if config is not None and config.enable else ()
    token = active_aliases.set(TaskAliases(entries) if entries else None)
    try:
        yield
    finally:
        active_aliases.reset(token)


def _expand_aliases(text: str, *, source: bool) -> str:
    aliases = active_aliases.get()
    if aliases is None or _REF_PREFIX not in text:
        return text
    return _REF_RE.sub(
        lambda m: aliases.entries[aliases.slots[m.group()]][0 if source else 1]
        if m.group() in aliases.slots
        else m.group(), text,
    )


def display_aliases(text: str) -> str:
    """成稿、定位和报告只展开本任务引用的展示值。"""
    return _expand_aliases(text, source=False)


def source_aliases(text: str) -> str:
    """仅供本地分析或应用模型补丁，恢复本任务引用的原词。"""
    return _expand_aliases(text, source=True)


def complete_alias_at_cut(text: str, cut: int) -> int:
    """在目标切点附近检查一个引用宽度，保证左右两段均能独立还原。"""
    aliases = active_aliases.get()
    if aliases is not None:
        start = max(0, cut - _REF_WIDTH + 1)
        for match in _REF_RE.finditer(text, start, cut + _REF_WIDTH):
            if match.start() < cut < match.end() and match.group() in aliases.slots:
                return match.end()
    return cut


def generated_ranges(text: str) -> tuple[tuple[int, int], ...]:
    """当次内存结果带位置，经过字符串拼接的流水线结果带任务引用。"""
    existing = text.generated if isinstance(text, RedactedText) else ()
    aliases = active_aliases.get()
    if aliases is None or _REF_PREFIX not in text:
        return existing
    refs = [m.span() for m in aliases.matches(text)]
    # 内存结果中的引用本身也是一次替换，区间可能重复。
    return tuple(sorted(set(existing).union(refs)))
