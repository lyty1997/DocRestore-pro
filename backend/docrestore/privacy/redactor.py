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
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""PIIRedactor 核心逻辑：结构化 regex + 自定义敏感词 + 实体词表替换 → 不可逆替换。

实体词表由外部本地 NER（``PIIGuard.detect_entities``）提供，
本模块只按词表替换，不再调用云端 LLM 检测。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import chain

from docrestore.models import RedactionRecord
from docrestore.pipeline.config import PIIConfig
from docrestore.privacy.aliases import active_aliases
from docrestore.privacy.markup import (
    MarkdownBlocks,
    contains_source_range,
    editable_source_ranges,
    split_protected,
)
from docrestore.privacy.patterns import (
    RedactionSpan,
    apply_redaction_spans,
    redact_structured_pii,
    redact_tokens_only_pii,
)

logger = logging.getLogger(__name__)

# 实体替换安全阈值（issue #13）：NER 偶发会吐出单字、纯标点、文件名碎片或
# 整句作为"实体名"，一旦无差别全局替换会把正文/结构打碎，且不可逆。
_MIN_ENTITY_LEN = 2  # 短于此（单字"的"/"人"、单符号）一律跳过
_HIGH_FREQ_WARN = 50  # 单实体替换次数超此 → 疑似误检，告警（仍执行）
_MAX_ENTITY_LEN = 64  # 实体长度超此 → 疑似把整句当实体，**丢弃**（误检净化）

#: 真结构字符：实体名含任一即非"名字"（如 `;>kcat` / `U<` / `L)-aspartate`），用于词表
#: 净化把结构碎片挡在替换之外（详见 pii-entity-overredaction-fix.md §3-B2）。
#: 撇号 `'` 与双引号 `"` 是西文人名内合法标点（`O'Brien` / `d'Angelo`），故**不**列入——
#: 否则含撇号真实人名被整条丢弃、确定性放走出云（#95）。它们落自由文本，已由
#: :func:`split_protected` 结构保护与 ASCII 词边界安全替换。
_MARKUP_CHARS = frozenset("/\\<>${};()[]|=`")

#: 以常见文件扩展名收尾的候选（如 `xxx.jpg`）一律丢弃——图片标识符不是人名/机构名。
_FILE_EXT_RE = re.compile(
    r"\.(?:jpe?g|png|gif|svg|bmp|tiff?|webp|pdf|md|txt)$", re.IGNORECASE,
)


@dataclass(frozen=True)
class EntityLexicon:
    """本地 NER 检测到的实体词典，用于复用（如 re-OCR 文本脱敏）"""

    person_names: tuple[str, ...]
    org_names: tuple[str, ...]


def _is_safe_entity(name: str) -> bool:
    """实体名是否可安全用于全局替换。

    过滤会把正文打碎的坏输出（issue #13）：空 / 过短（单字单符号）/
    纯标点。``str.isalnum()`` 对中文/日文等返回 True，故可借它排除纯标点。
    """
    if len(name) < _MIN_ENTITY_LEN:
        return False
    return any(ch.isalnum() for ch in name)


def _looks_like_name(name: str) -> bool:
    """词表净化：候选是否"像"人名/机构名，挡掉 NER 在结构/科技文本上的误检。

    在 :func:`_is_safe_entity` 基础上额外要求：长度不过整句、不含 markup/结构字符、
    不以文件扩展名收尾、字母（含 CJK，``str.isalpha`` 对中日韩返回 True）占非空白
    字符比例 ≥ 0.5。取舍为「召回换精度」：带数字/符号的真实机构名（极少见）会被放过，
    换取零结构误伤（详见 pii-entity-overredaction-fix.md §3-B2、§7-R2）。
    """
    if not _is_safe_entity(name):
        return False
    if len(name) > _MAX_ENTITY_LEN:
        return False
    if any(ch in _MARKUP_CHARS for ch in name):
        return False
    if _FILE_EXT_RE.search(name):
        return False
    non_space = [ch for ch in name if not ch.isspace()]
    if not non_space:
        return False
    letterish = sum(1 for ch in non_space if ch.isalpha())
    return letterish / len(non_space) >= 0.5


def _is_ascii_token(name: str) -> bool:
    """实体是否为纯 ASCII 词形（决定是否启用词边界匹配，CJK 无词边界故走精确串）。"""
    return name.isascii() and any(ch.isalnum() for ch in name)


def _entity_spans(
    text: str, names: tuple[str, ...], kind: str, placeholder: str,
) -> Iterator[RedactionSpan]:
    """在自由正文中定位词表命中，保留词边界和相对整份输入的偏移。"""
    candidates = {name.strip() for name in names if name.strip()}
    clean = sorted(
        (name for name in candidates if _looks_like_name(name)), key=len, reverse=True,
    )
    if len(clean) < len(candidates):
        logger.debug("实体词表净化丢弃 %d 个候选", len(candidates) - len(clean))
    if not clean:
        return
    parts = split_protected(text)
    for name in clean:
        literal = re.escape(name)
        if _is_ascii_token(name):
            literal = r"(?<![0-9A-Za-z])" + literal + r"(?![0-9A-Za-z])"
        pattern = re.compile(literal)
        offset = count = 0
        for i, part in enumerate(parts):
            if i % 2 == 0 and name in part:
                for match in pattern.finditer(part):
                    yield RedactionSpan(
                        offset + match.start(), offset + match.end(),
                        kind, placeholder, method="llm",
                    )
                    count += 1
            offset += len(part)
        if count > _HIGH_FREQ_WARN:
            logger.warning("实体命中次数异常高（%d 次），疑似 NER 误检", count)


class PIIRedactor:
    """PII 脱敏器：regex 结构化 PII + LLM 实体检测"""

    def __init__(self, config: PIIConfig) -> None:
        """初始化脱敏器。"""
        self._config = config

    def redact_regex_only(
        self,
        text: str,
        *,
        extra_spans: Iterable[RedactionSpan] = (),
        applied_spans: list[RedactionSpan] | None = None,
        blocks: MarkdownBlocks | None = None,
        protected_ranges: tuple[tuple[int, int], ...] = (),
    ) -> tuple[str, list[RedactionRecord]]:
        """仅做结构化 regex（手机/邮箱/身份证/银行卡）+ 自定义敏感词。

        不调用 LLM，不依赖 EntityLexicon。用于流式 Pipeline 的 OCR Producer
        逐页调用（此时实体检测尚未发生，lexicon 还没拿到）。
        """
        return redact_structured_pii(
            text, self._config,
            extra_spans=chain(
                self._custom_word_spans(text, protected_ranges), extra_spans,
            ),
            applied_spans=applied_spans,
            blocks=blocks,
            protected_ranges=protected_ranges,
        )

    def redact_tokens_only(
        self,
        text: str,
        *, applied_spans: list[RedactionSpan] | None = None,
    ) -> tuple[str, list[RedactionRecord]]:
        """代码正文档位：仅高置信密钥 token + 自定义敏感词，零误伤正常代码。

        不跑 KV / 手机 / 邮箱 / 卡 / host / url 全量正则（会把 ``password =
        get_secret()`` 改坏），不做实体替换（保护 import 路径 / 标识符）。幂等。
        """
        return redact_tokens_only_pii(
            text, self._config, extra_spans=self._custom_word_spans(text),
            applied_spans=applied_spans,
        )

    def redact_snippet(
        self,
        text: str,
        lexicon: EntityLexicon | None,
        *, applied_spans: list[RedactionSpan] | None = None,
        blocks: MarkdownBlocks | None = None,
        protected_ranges: tuple[tuple[int, int], ...] = (),
        extra_spans: Iterable[RedactionSpan] = (),
    ) -> tuple[str, list[RedactionRecord]]:
        """轻量脱敏（regex + 复用 lexicon），用于 re-OCR 文本。

        不调用 LLM。
        """
        return self.redact_regex_only(
            text, extra_spans=chain(extra_spans, self._lexicon_spans(text, lexicon)),
            applied_spans=applied_spans, blocks=blocks,
            protected_ranges=protected_ranges,
        )

    def apply_lexicon(
        self,
        text: str,
        lexicon: EntityLexicon,
    ) -> tuple[str, list[RedactionRecord]]:
        """仅按实体词典替换人名/机构名，**不跑结构化 regex**，返回 (文本, 记录)。

        供出云闸口（#67）统一兜底用。实体替换经词表净化 + 结构保护区切分 + ASCII
        词边界（:func:`_entity_spans`），对代码标识符 / import 路径 / 图片 src /
        HTML 标签 / LaTeX 等结构化文本安全（不会改坏结构，只在自由正文段替 lexicon 里的
        人名/机构串）。遵循 ``redact_person_name`` / ``redact_org_name`` 开关，
        幂等（占位符不被二次匹配）。
        """
        return apply_redaction_spans(text, list(self._lexicon_spans(text, lexicon)))

    def redact_checked_segment(
        self, text: str, lexicon: EntityLexicon,
        protected_ranges: tuple[tuple[int, int], ...] = (),
    ) -> str:
        """页级生成的安全引用随分段传递，正文的整名与自定义词按原文合并。"""
        editable = tuple(editable_source_ranges(len(text), protected_ranges))
        spans = chain(self._custom_word_spans(text, protected_ranges), (
            hit for hit in self._lexicon_spans(text, lexicon)
            if contains_source_range(editable, hit.start, hit.end)
        ))
        return apply_redaction_spans(text, list(spans))[0]

    def _custom_word_spans(
        self, text: str, protected_ranges: tuple[tuple[int, int], ...] = (),
    ) -> Iterator[RedactionSpan]:
        """按原文位置匹配显式敏感词，保护已插入的自定义代号（#61）。"""
        aliases = active_aliases.get()
        for entry in self._config.custom_sensitive_words:
            if not entry.word:
                continue
            code = entry.code or self._config.custom_words_placeholder
            placeholder = aliases.by_entry[entry.word, code] if aliases else code
            pattern = re.compile(re.escape(entry.word))
            for start, end in editable_source_ranges(len(text), protected_ranges):
                for match in pattern.finditer(text, start, end):
                    yield RedactionSpan(
                        match.start(), match.end(), "custom_word", placeholder,
                        method="exact_match",
                    )

    def _lexicon_spans(
        self, text: str, lexicon: EntityLexicon | None,
    ) -> Iterator[RedactionSpan]:
        """词表与规则读取同一份原文，一次写回所有确认的编辑。"""
        if lexicon is None:
            return
        cfg = self._config
        if cfg.redact_person_name:
            yield from _entity_spans(
                text, lexicon.person_names, "person_name", cfg.person_name_placeholder,
            )
        if cfg.redact_org_name:
            yield from _entity_spans(
                text, lexicon.org_names, "org_name", cfg.org_name_placeholder,
            )
