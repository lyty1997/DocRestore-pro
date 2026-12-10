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

"""PIIGuard：PII 脱敏统一闸口。

把原本分散在 producer / 代码路径 / 各云端边界的脱敏逻辑收进**单一抽象**，模式
分支（文档/代码/PPT）里不再各写各的脱敏代码——#36 的三个洞正是「散」的代价。
设计见 ``docs/zh/backend/pii-unification.md``。

``profile="full"`` 包住现有 ``PIIRedactor`` 的行为（与现状逐字节一致）；
``profile="tokens_only"``（**S2** 落地）给代码正文用，仅拦高置信密钥
（``sk-``/``gh?_``/``AKIA``/JWT）+ 自定义词，零误伤正常代码；本地 NER 取代
云端实体检测在 **S3** 落地。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from typing import Literal

from docrestore.pipeline.config import PIIConfig
from docrestore.privacy.aliases import CodeRequestAliases, source_aliases
from docrestore.privacy.document import (
    DocumentRedaction, check_source_fields, check_source_text, redact_document,
)
from docrestore.privacy.markup import MarkdownBlocks, markdown_blocks
from docrestore.privacy.ner import NERUnavailableError, get_detector
from docrestore.privacy.patterns import RedactionSpan, apply_redaction_spans
from docrestore.privacy.redactor import EntityLexicon, PIIRedactor

logger = logging.getLogger(__name__)

#: 结构化脱敏档位。``full``=全量正则+自定义词（文档/PPT、代码头部）；
#: ``tokens_only``=仅高置信密钥+自定义词（代码正文，S2 落地，零误伤代码）。
RedactProfile = Literal["full", "tokens_only"]


class PIIGuard:
    """PII 脱敏统一闸口。请求级 ``pii_cfg`` 构造，贯穿整个任务。

    三个职责：
    - ``redact_structured(text, profile)``：纯本地正则结构化脱敏（不调用 LLM/NER）。
    - ``redact_for_cloud(text, lexicon, profile)``：送任何云端调用前的统一闸口
      （结构化 + 可选实体替换；实体词典预先由 ``detect_entities`` 算好后传入）。
    - ``detect_entities(text)``：人名/机构名检测，S3 起走**本地 NER**（spaCy，
      ``privacy/ner.py``），取代原云端 ``refiner.detect_pii_entities``——名字不出本机。
    """

    def __init__(
        self, pii_cfg: PIIConfig, *,
        reference_ranges: Callable[[str], tuple[tuple[int, int], ...]] | None = None,
    ) -> None:
        """用请求级 PII 配置构造。"""
        self._cfg = pii_cfg
        self._redactor = PIIRedactor(pii_cfg)
        self._reference_ranges = reference_ranges

    @property
    def enabled(self) -> bool:
        """是否启用 PII 脱敏（``pii_cfg.enable``）。"""
        return self._cfg.enable

    @property
    def block_missing_entity_lexicon(self) -> bool:
        """按请求配置判断旧词表缺失时是否阻断；词表存在不代表覆盖所有文本。"""
        cfg = self._cfg
        return bool(
            cfg.enable and cfg.block_cloud_on_detect_failure
            and cfg.ner_backend != "none"
            and (cfg.redact_person_name or cfg.redact_org_name)
        )

    def redact_structured(
        self, text: str, *, profile: RedactProfile = "full",
        blocks: MarkdownBlocks | None = None,
    ) -> str:
        """本地正则结构化脱敏（+ 自定义敏感词），不调用 LLM/NER，幂等。

        ``profile="full"``：全量（手机/邮箱/证件/卡/凭据/host/内链 + 自定义词），
        给文档/PPT producer 逐页与代码头部注释用。
        ``profile="tokens_only"``：仅高置信密钥（``sk-``/``AKIA``/JWT）+ 自定义词，
        给代码正文用——绝不误伤 ``password = get_secret()`` 这类正常代码。
        """
        if profile == "tokens_only":
            text_out, _ = self._redactor.redact_tokens_only(text)
            return text_out
        protected = self._reference_ranges(text) if self._reference_ranges else ()
        text_out, _ = self._redactor.redact_regex_only(
            text, blocks=blocks, protected_ranges=protected,
        )
        return text_out

    def redact_for_cloud(
        self,
        text: str,
        lexicon: EntityLexicon | None = None,
        *,
        profile: RedactProfile = "full",
        request_aliases: CodeRequestAliases | None = None,
        page_names: Collection[str] = (),
    ) -> str:
        """送云端调用前的统一脱敏闸口：结构化（按 profile）+ 实体（lexicon 非空）。

        所有云端调用点（分段精修 / gap-fill / PPT 每页 / code refine·repair·audit /
        file_path·片段·诊断）都应只走此闸口。幂等：对已脱敏文本再调安全（占位符不
        被二次匹配）。``lexicon=None`` 时退化为仅结构化（代码路径用，正文不替实体以
        保护标识符）。
        """
        edits: list[RedactionSpan] | None = [] if request_aliases is not None else None
        if request_aliases is not None:
            text = request_aliases.protected_text(text)
        if profile == "tokens_only":
            # tokens_only 不做实体替换（保护标识符），lexicon 被忽略
            text_out, _ = self._redactor.redact_tokens_only(
                text, applied_spans=edits,
            )
        else:
            # 在本地还原已配置的原词，再统一决定整名和较短显式词的覆盖范围。
            if lexicon is not None and (lexicon.person_names or lexicon.org_names):
                text = source_aliases(text)
            blocks = (
                markdown_blocks(text, page_names=page_names) if page_names else None
            )
            protected = self._reference_ranges(text) if self._reference_ranges else ()
            checked = check_source_fields(
                text, self._cfg, self._redactor, blocks, protected, lexicon,
            )
            text_out = checked.text
            if edits is not None:
                edits.extend(checked.applied_spans)
        if request_aliases is not None and edits:
            return request_aliases.encode(
                text, ((e.start, e.end, e.placeholder) for e in edits),
            )
        return text_out

    def redact_document(
        self, text: str, *, for_review: bool = False,
        protected_ranges: tuple[tuple[int, int], ...] = (),
        page_names: Collection[str] = (),
    ) -> DocumentRedaction:
        """按原文位置脱敏。保留本地调用方声明的有序内部元数据区间。"""
        return redact_document(
            text, self._cfg, self._redactor, for_review=for_review,
            protected_ranges=protected_ranges,
            page_names=page_names,
        )

    def redact_checked_segment(
        self, text: str, lexicon: EntityLexicon,
    ) -> str:
        """页正文已有结构化检查，实体匹配仍以本地恢复的原词为准。"""
        source = source_aliases(text)
        protected = self._reference_ranges(source) if self._reference_ranges else ()
        return self._redactor.redact_checked_segment(source, lexicon, protected)

    def redact_page_range(
        self, text: str, blocks: MarkdownBlocks, start: int, end: int,
        *, extra_spans: tuple[RedactionSpan, ...] = (),
        applied_spans: list[RedactionSpan] | None = None,
    ) -> tuple[str, bool]:
        """在连续原文上确认命中，可回传相对完整窗口的实际编辑。"""
        checked = self.check_source_text(text, blocks)
        applied = list(checked.applied_spans)
        if extra_spans:
            applied = []
            output, _ = apply_redaction_spans(
                text, [*checked.applied_spans, *extra_spans], applied_spans=applied,
            )
        else:
            output = checked.text

        def project(offset: int) -> int:
            shift = 0
            for edit in applied:
                if edit.start >= offset:
                    break
                shift += len(edit.placeholder) - (min(edit.end, offset) - edit.start)
            return offset + shift

        if applied_spans is not None:
            applied_spans.extend(applied)
        return output[project(start):project(end)], checked.status == "incomplete"

    def check_source_text(
        self, text: str, blocks: MarkdownBlocks | None = None,
        *, lexicon: EntityLexicon | None = None,
        protected_ranges: tuple[tuple[int, int], ...] = (),
        markdown: bool = True,
    ) -> DocumentRedaction:
        """对当前来源文字及其上下文执行模型检查并保留原文坐标。"""
        references = self._reference_ranges(text) if self._reference_ranges else ()
        protected = tuple(sorted((*references, *protected_ranges)))
        return check_source_text(
            text, self._cfg, self._redactor, blocks, protected, lexicon,
            markdown=markdown,
        )

    def check_source_fields(
        self, text: str, blocks: MarkdownBlocks | None = None,
        *, lexicon: EntityLexicon | None = None, markdown: bool = True,
    ) -> DocumentRedaction:
        """只使用输入已有的字段和规则证据，可在本地 NER 就绪前执行。"""
        protected = self._reference_ranges(text) if self._reference_ranges else ()
        return check_source_fields(
            text, self._cfg, self._redactor, blocks, protected, lexicon,
            markdown=markdown,
        )

    def redact_entities_only(
        self, text: str, lexicon: EntityLexicon | None,
    ) -> str:
        """仅实体（人名/机构名）替换，**不跑结构化正则**——供出云闸口（#67）统一兜底。

        精确串替换，对代码标识符 / import 路径安全（只替 ``lexicon`` 里的人名/机构串）。
        未启用 PII 或 ``lexicon`` 为空 → 原样返回。幂等（占位符不被二次匹配）。
        与 ``redact_for_cloud`` 的区别：后者含结构化 regex（会改坏代码正文），
        本方法只做实体替换，故可对任何出云文本（含代码诊断/正文）无差别施加。
        """
        if not self._cfg.enable or lexicon is None:
            return text
        text_out, _ = self._redactor.apply_lexicon(text, lexicon)
        return text_out

    def detect_entities(self, text: str) -> EntityLexicon | None:
        """本地 NER 检测人名/机构名 → EntityLexicon；不检测 / 检测失败 → None。

        取代原 ``refiner.detect_pii_entities`` 的云端检测（名字不再出本机）。返回
        None 的三种情形：① 未请求实体脱敏（``redact_person_name``/``org`` 全 False）；
        ② ``ner_backend="none"``（用户显式关本地 NER，属知情放弃——上层不应据此阻断
        云端）；③ 检测异常（库不可用 / 模型崩溃）——上层据此按
        ``block_cloud_on_detect_failure`` fail-closed，绝不放未脱敏名字上云。检测成功
        （含没找到任何实体）→ ``EntityLexicon``（person/org 可能为空元组）。
        """
        cfg = self._cfg
        if not (cfg.redact_person_name or cfg.redact_org_name):
            return None
        if cfg.ner_backend == "none":
            return None
        try:
            persons, orgs = get_detector(cfg.ner_models).detect(source_aliases(text))
        except NERUnavailableError:
            logger.warning("本地 NER 不可用，实体检测跳过（上层将 fail-closed）")
            return None
        except Exception:  # 运行期模型异常 → 同失败处理，fail-closed
            logger.warning("本地 NER 检测异常，实体检测跳过", exc_info=True)
            return None
        return EntityLexicon(
            person_names=tuple(persons), org_names=tuple(orgs),
        )
