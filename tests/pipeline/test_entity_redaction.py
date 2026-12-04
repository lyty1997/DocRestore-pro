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

"""全链路实体脱敏前置（人名/机构名）单测。

覆盖 `docs/zh/backend/privacy.md` + `pii-local-ner.md` 的设计与验收：
- 核心：`_refine_segment_with_cache` 在送精修器前按原文位置检查实体；检测失败
  按请求策略阻断，旧词表不能证明新来源已完成检查。
- 助手：`_detect_entities` 在 name 开关关时返回 None（不调本地 NER）、开时建词表。
- PPT 集成：`_ppt_pipeline` 开脱敏 → 最终输出不含人名（输出兜底）；关脱敏 →
  原样保留且不调实体检测。

S3：实体检测改本地 NER（`guard.detect_entities` → `get_detector`），故用注入的
`_CountingDetector` 拦截 `get_detector`（不依赖 spaCy 是否安装）；refiner 只管精修。
合成 stub，断言从构造输入派生，不写死数据集标识符。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest

from docrestore.llm.base import LLMRefiner
from docrestore.llm.cache import LLMCache
from docrestore.llm.cloud import CloudLLMRefiner
from docrestore.llm.egress_gate import CloudEgressPolicy, egress_scope
from docrestore.models import Gap, PageOCR, RefineContext, RefinedResult
from docrestore.pipeline.config import LLMConfig, PIIConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.quality_report import QualityReport
from docrestore.privacy import guard as guard_mod
from docrestore.privacy import document as document_mod
from docrestore.privacy.guard import PIIGuard
from docrestore.privacy.ner import EntityKind, EntityOccurrence, NERUnavailableError
from docrestore.privacy.redactor import EntityLexicon

#: 测试用人名 / 机构名（仅本测试内构造，非数据集标识符）
_PERSON = "张三"
_ORG = "某科技公司"


async def test_missing_policy_rejects_transport_and_reports_fallback(
    tmp_path: Path,
) -> None:
    """错误的直调入口不能发送，并且调用方可观察到精修回退。"""
    text = "需要保护的合成文本"
    llm = LLMConfig(model="m", api_key="fixture", enable_cache=False)
    quality = QualityReport(include_document_excerpts=False)
    with patch(
        "docrestore.llm.base.litellm.acompletion", new_callable=AsyncMock,
    ) as send:
        result, used = await Pipeline._refine_segment_with_cache(
            CloudLLMRefiner(llm), text, 0, 1, LLMCache(tmp_path, enabled=False),
            llm, quality,
        )
    send.assert_not_awaited()
    assert not used
    assert result.markdown == text
    assert [issue.code for issue in quality.issues] == ["llm.seg_fallback_to_raw"]


async def test_disabled_refiner_does_not_reuse_cached_output(tmp_path: Path) -> None:
    """检测失败停用精修器后，旧缓存不能绕过本次回退。"""
    source = "本次已检查的来源"
    cached_text = "上一轮未经当前策略检查的输出"
    llm = LLMConfig(model="m", api_base="https://model.invalid", enable_cache=True)
    cache = LLMCache(tmp_path, enabled=True)
    cache.put_segment(
        model=llm.model, api_base=llm.api_base, text=source,
        result=RefinedResult(markdown=cached_text),
    )
    assert cache.get_segment(model=llm.model, api_base=llm.api_base, text=source)
    result, used = await Pipeline._refine_segment_with_cache(
        None, source, 0, 1, cache, llm,
    )
    assert not used
    assert result.markdown == source


@pytest.mark.parametrize("fail", [False, True])
async def test_gap_reocr_and_reply_are_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, fail: bool,
) -> None:
    """新识别页、缺口上下文和补全回复都不是已检查来源。"""
    name = "Rowan Alder"
    person = f"A colleague met {name} yesterday."
    technical = f"The {name} protocol is enabled."
    generated = f"A colleague met {name} yesterday."

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if fail and person in text:
                raise NERUnavailableError("fixture")
            start = text.find(person)
            if start < 0:
                return ()
            start += person.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    guard = PIIGuard(PIIConfig(enable=True, redact_org_name=False))
    policy = CloudEgressPolicy(guard=guard, pii_enabled=True, document_mode=True)
    pipe = Pipeline(PipelineConfig())
    monkeypatch.setattr(pipe, "_reocr_cached", AsyncMock(side_effect=[
        f"{person}\n\n{technical}", "Next page.",
    ]))
    refiner = _RecordingRefiner()
    refiner.fill_gap = AsyncMock(return_value=generated)  # type: ignore[method-assign]
    gap = Gap(after_image="page.img", context_before=person, context_after="after")
    pages = {"page.img": tmp_path / "a", "next.img": tmp_path / "b"}
    with egress_scope(policy):
        if fail:
            with pytest.raises(RuntimeError, match="实体检查未完成"):
                await pipe._fill_one_gap(
                    gap, pages, list(pages), {}, None, refiner, pii_guard=guard,
                )
        else:
            filled = await pipe._fill_one_gap(
                gap, pages, list(pages), {}, None, refiner, pii_guard=guard,
            )
            assert person not in filled
            awaited = refiner.fill_gap.await_args
            assert awaited is not None
            passed = awaited.args
            assert person not in passed[0].context_before
            assert person not in passed[1]
            assert technical in passed[1]
    assert policy.entity_check_incomplete is fail
    if fail:
        refiner.fill_gap.assert_not_awaited()


async def test_cache_hit_is_rechecked_and_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """即使命中已污染条目，返回和磁盘内容也先按当前策略检查。"""
    name = "Rowan Alder"
    person = f"A colleague met {name} yesterday."
    technical = f"The {name} protocol is enabled."

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(person)
            if start < 0:
                return ()
            start += person.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    source = "Stable source content."
    llm = LLMConfig(model="m", api_base="https://model.invalid")
    cache = LLMCache(tmp_path, enabled=True)
    cache.put_segment(
        model=llm.model, api_base=llm.api_base, text=source,
        result=RefinedResult(markdown=f"{source}\n\n{person}\n\n{technical}"),
    )
    entry, = tmp_path.glob("*.json")
    assert person in entry.read_text("utf-8")
    guard = PIIGuard(PIIConfig(enable=True, redact_org_name=False))
    refiner = _RecordingRefiner()
    with egress_scope(CloudEgressPolicy(
        guard=guard, pii_enabled=True, document_mode=True,
    )):
        result, used = await Pipeline._refine_segment_with_cache(
            _as_refiner(refiner), source, 0, 1, cache, llm, guard=guard,
        )
    assert not used
    assert not refiner.received
    assert person not in result.markdown
    assert person not in entry.read_text("utf-8")
    assert technical in result.markdown


@pytest.mark.parametrize("with_ner", [False, True])
async def test_model_cannot_move_checked_text_into_a_new_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, with_ner: bool,
) -> None:
    """相同字节出现在新字段时不继承原文的检查结论。"""
    source = "fixture-value"

    class Refiner(_RecordingRefiner):
        async def refine(self, text: str, context: RefineContext) -> RefinedResult:
            del context
            return RefinedResult(markdown=f"password={text}\n{text}")

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            del text
            return ()

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    guard = PIIGuard(PIIConfig(
        enable=True, ner_backend="spacy" if with_ner else "none",
    ))
    policy = CloudEgressPolicy(guard=guard, pii_enabled=True, document_mode=True)
    with egress_scope(policy):
        result, used = await Pipeline._refine_segment_with_cache(
            _as_refiner(Refiner()), source, 0, 1, LLMCache(tmp_path, enabled=False),
            LLMConfig(model="stub"), guard=guard,
        )
    assert not used
    assert result.markdown == source
    assert policy.redaction_projection_failed


@pytest.mark.parametrize("field_only", [False, True])
async def test_reply_entity_evidence_survives_overlapping_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, field_only: bool,
) -> None:
    """回复中的姓名命中即使与凭据范围重叠，来源回退仍须遮盖。"""
    name, trigger = "Morgan", "met the team"
    source = f"## {name}"

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(name)
            if start < 0 or trigger not in text:
                return ()
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    class Refiner(_RecordingRefiner):
        async def refine(self, text: str, context: RefineContext) -> RefinedResult:
            del text, context
            return RefinedResult(markdown=(
                f"Author: {name}" if field_only else f"password={name}\n{trigger}"
            ))

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    pii = PIIConfig(enable=True, ner_backend="none" if field_only else "spacy")
    guard = PIIGuard(pii)
    policy = CloudEgressPolicy(guard=guard, pii_enabled=True, document_mode=True)
    reply = f"Author: {name}" if field_only else f"password={name}\n{trigger}"
    checked = guard.check_source_text(reply)
    assert any(edit.kind == "person_name" for edit in checked.entity_evidence)
    if not field_only:
        assert any(edit.kind == "credential" for edit in checked.applied_spans)
    with egress_scope(policy):
        result, used = await Pipeline._refine_segment_with_cache(
            _as_refiner(Refiner()), source, 0, 1, LLMCache(tmp_path, enabled=False),
            LLMConfig(model="stub"), guard=guard,
        )
    assert not used
    assert name not in result.markdown
    assert pii.person_name_placeholder in result.markdown


class _RecordingRefiner:
    """stub：记录 refine 收到的文本，原样回显（未脱敏则人名会出现在收到文本里）。

    实体检测走本地 NER（由注入的 _CountingDetector 拦截 guard.get_detector），
    本 stub 不实现 detect。
    """

    def __init__(self) -> None:
        """记录 refine 收到的文本。"""
        self.received: list[str] = []

    async def refine(
        self, text: str, context: RefineContext,
    ) -> RefinedResult:
        """原样回显（便于断言：未脱敏则人名会出现在收到的文本/输出里）。"""
        del context
        self.received.append(text)
        return RefinedResult(markdown=text)

    async def fill_gap(
        self, gap: Gap, current_page_text: str,
        next_page_text: str | None = None,
        next_page_name: str | None = None,
    ) -> str:
        """gap 填充 stub（空）。"""
        del gap, current_page_text, next_page_text, next_page_name
        return ""

    async def final_refine(
        self, markdown: str, *,
        chunk_index: int = 1, total_chunks: int = 1,
        retry_hint: str = "",
    ) -> RefinedResult:
        """最终精修 stub（空）。"""
        del markdown, chunk_index, total_chunks, retry_hint
        return RefinedResult(markdown="")


class _CountingDetector:
    """假本地 NER detector：返回预置实体 / 抛异常，并统计 detect 调用次数。"""

    def __init__(
        self,
        persons: tuple[str, ...] = (),
        orgs: tuple[str, ...] = (),
        *,
        raises: Exception | None = None,
    ) -> None:
        """记录预置实体与待抛异常，calls 计数置 0。"""
        self.calls = 0
        self._persons = persons
        self._orgs = orgs
        self._raises = raises

    def detect(self, text: str) -> tuple[list[str], list[str]]:
        """计数并返回预置实体；配置了 raises 则抛出。"""
        del text
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        return list(self._persons), list(self._orgs)

    def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        groups: tuple[tuple[EntityKind, tuple[str, ...]], ...] = (
            ("person_name", self._persons), ("org_name", self._orgs),
        )
        return tuple(
            EntityOccurrence(match.start(), match.end(), kind)
            for kind, values in groups
            for value in values for match in re.finditer(re.escape(value), text)
        )


def _patch_detector(
    monkeypatch: pytest.MonkeyPatch, detector: _CountingDetector,
) -> None:
    """把 guard.get_detector 替换为返回指定 detector（拦截本地 NER 检测）。"""
    monkeypatch.setattr(guard_mod, "get_detector", lambda models: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda models: detector)


def _as_refiner(fake: _RecordingRefiner) -> LLMRefiner:
    """显式 cast 满足 mypy strict（部分实现的结构性匹配不足）。"""
    return cast("LLMRefiner", fake)


def _make_page(output_dir: Path, stem: str, raw_text: str) -> PageOCR:
    """构造一页 PageOCR（OCR 目录建在 output_dir 下，与生产一致）。"""
    ocr_dir = output_dir / f"{stem}_OCR"
    (ocr_dir / "images").mkdir(parents=True, exist_ok=True)
    return PageOCR(
        image_path=output_dir / f"{stem}.jpg",
        image_size=(800, 600),
        raw_text=raw_text,
        cleaned_text=raw_text,
        output_dir=ocr_dir,
    )


async def _queue_of(
    pages: list[PageOCR],
) -> asyncio.Queue[PageOCR | None]:
    queue: asyncio.Queue[PageOCR | None] = asyncio.Queue()
    for page in pages:
        await queue.put(page)
    await queue.put(None)
    return queue


def _report(
    stage: str, current: int, total: int, message: str = "",
    *, message_key: str = "", message_params: dict[str, str] | None = None,
) -> None:
    del stage, current, total, message, message_key, message_params


def _disabled_cache(tmp_path: Path) -> LLMCache:
    return LLMCache(tmp_path / ".llm_cache", enabled=False)


# ---------------- 核心：段级精修前脱敏 ----------------


@pytest.mark.asyncio
async def test_segment_checks_entity_occurrence_before_refine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本地检测到的原文人名在送精修器前被替换，不依赖已安装模型。"""
    detector = _CountingDetector(persons=(_PERSON,))
    _patch_detector(monkeypatch, detector)
    refiner = _RecordingRefiner()
    guard = PIIGuard(PIIConfig(enable=True, redact_person_name=True))

    result, used = await Pipeline._refine_segment_with_cache(
        _as_refiner(refiner), f"联系人 {_PERSON} 负责", 0, 1,
        _disabled_cache(tmp_path), LLMConfig(model="m", api_key="k"), None,
        guard=guard, entity_lexicon=None,
    )

    assert used is True
    assert detector.calls > 0
    # 送精修器的文本已不含人名
    assert _PERSON not in refiner.received[0]
    # 精修结果（echo）也不含人名
    assert _PERSON not in result.markdown


@pytest.mark.asyncio
async def test_segment_no_lexicon_leaves_text_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """词表缺失不能放行未完成的来源检查。"""
    refiner = _RecordingRefiner()
    guard = PIIGuard(PIIConfig(enable=True, redact_person_name=True))
    _patch_detector(
        monkeypatch, _CountingDetector(raises=NERUnavailableError("fixture")),
    )

    await Pipeline._refine_segment_with_cache(
        _as_refiner(refiner), f"联系人 {_PERSON} 负责", 0, 1,
        _disabled_cache(tmp_path), LLMConfig(model="m", api_key="k"), None,
        guard=guard, entity_lexicon=None,
    )

    assert not refiner.received


# ---------------- 助手：实体检测（本地 NER） ----------------


@pytest.mark.asyncio
async def test_detect_entities_off_returns_none_no_detector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两 name 开关都关 → 返回 None，且不调用本地 NER detector。"""
    pipe = Pipeline(PipelineConfig(llm=LLMConfig(model="m")))
    detector = _CountingDetector(persons=(_PERSON,), orgs=(_ORG,))
    _patch_detector(monkeypatch, detector)

    lex = await pipe._detect_entities(
        "正文",
        PIIConfig(
            enable=True, redact_person_name=False, redact_org_name=False,
        ),
    )

    assert lex is None
    assert detector.calls == 0


@pytest.mark.asyncio
async def test_detect_entities_on_builds_lexicon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开 name 开关 → 调本地 NER 建词表。"""
    pipe = Pipeline(PipelineConfig(llm=LLMConfig(model="m")))
    detector = _CountingDetector(persons=(_PERSON,), orgs=(_ORG,))
    _patch_detector(monkeypatch, detector)

    lex = await pipe._detect_entities(
        "正文", PIIConfig(enable=True, redact_person_name=True),
    )

    assert lex is not None
    assert _PERSON in lex.person_names
    assert detector.calls == 1


# ---------------- PPT 集成：输出兜底 + 关开关零改动 ----------------


@pytest.mark.asyncio
async def test_ppt_output_redacts_entities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PPT 开脱敏：最终输出不含人名/机构名（短 PPT 走输出兜底）。"""
    detector = _CountingDetector(persons=(_PERSON,), orgs=(_ORG,))
    _patch_detector(monkeypatch, detector)
    out = tmp_path / "out"
    pages = [_make_page(out, "p1", f"报告人 {_PERSON} 代表 {_ORG} 发言")]
    pipe = Pipeline(
        PipelineConfig(llm=LLMConfig(model="m", enable_cache=False)),
    )
    stub = _RecordingRefiner()
    pipe.set_refiner(_as_refiner(stub))

    queue = await _queue_of(pages)
    result = await pipe._ppt_pipeline(
        queue, out, _report, llm=None, total=1,
        pii_cfg=PIIConfig(
            enable=True, redact_person_name=True, redact_org_name=True,
        ),
    )

    assert detector.calls >= 1  # 开脱敏 → 调了本地 NER
    assert _PERSON not in result.markdown
    assert _ORG not in result.markdown


@pytest.mark.asyncio
async def test_ppt_pii_off_preserves_and_skips_detect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PPT 关脱敏：原样保留人名，且不调实体检测（零改动）。"""
    detector = _CountingDetector(persons=(_PERSON,), orgs=())
    _patch_detector(monkeypatch, detector)
    out = tmp_path / "out"
    pages = [_make_page(out, "p1", f"报告人 {_PERSON} 发言")]
    pipe = Pipeline(
        PipelineConfig(llm=LLMConfig(model="m", enable_cache=False)),
    )
    stub = _RecordingRefiner()
    pipe.set_refiner(_as_refiner(stub))

    queue = await _queue_of(pages)
    result = await pipe._ppt_pipeline(
        queue, out, _report, llm=None, total=1,
        pii_cfg=PIIConfig(enable=False),
    )

    assert _PERSON in result.markdown  # 未脱敏
    assert detector.calls == 0  # 关 PII → 不调实体检测


# ------- fail-closed：检测失败阻断云端（block_cloud_on_detect_failure） -------


def test_should_block_cloud_true_on_detect_failure() -> None:
    """检测失败（lexicon=None）+ 开人名脱敏 + flag=True → 阻断云端。"""
    cfg = PIIConfig(
        enable=True, redact_person_name=True,
        block_cloud_on_detect_failure=True,
    )
    assert Pipeline._should_block_cloud(None, cfg) is True


def test_should_block_cloud_false_when_flag_off() -> None:
    """flag=False → 不阻断（保持旧行为）。"""
    cfg = PIIConfig(
        enable=True, redact_person_name=True,
        block_cloud_on_detect_failure=False,
    )
    assert Pipeline._should_block_cloud(None, cfg) is False


def test_should_block_cloud_false_when_lexicon_present() -> None:
    """检测成功（非 None，含查无实体的空词表）→ 不阻断。"""
    cfg = PIIConfig(
        enable=True, redact_person_name=True,
        block_cloud_on_detect_failure=True,
    )
    empty = EntityLexicon(person_names=(), org_names=())
    assert Pipeline._should_block_cloud(empty, cfg) is False


def test_should_block_cloud_false_when_name_redaction_off() -> None:
    """未开人名/机构名脱敏 → lexicon=None 属正常（无需检测），不算失败。"""
    cfg = PIIConfig(
        enable=True, redact_person_name=False, redact_org_name=False,
        block_cloud_on_detect_failure=True,
    )
    assert Pipeline._should_block_cloud(None, cfg) is False


def test_should_block_cloud_false_when_backend_none() -> None:
    """S3：ner_backend="none"（知情放弃本地 NER）→ lexicon=None 不算失败，不阻断。"""
    cfg = PIIConfig(
        enable=True, redact_person_name=True, ner_backend="none",
        block_cloud_on_detect_failure=True,
    )
    assert Pipeline._should_block_cloud(None, cfg) is False


@pytest.mark.asyncio
async def test_ppt_detect_failure_blocks_cloud_when_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PPT：实体检测抛错 + fail-closed → 该页不送云端精修（refine 未收到文本）。"""
    import docrestore.pipeline.pipeline as pipeline_mod

    # 阈值降到 1：单页即触发实体检测（在按页精修之前），便于断言阻断生效
    monkeypatch.setattr(pipeline_mod, "_PII_DETECT_THRESHOLD", 1)
    detector = _CountingDetector(raises=RuntimeError("stub：模拟检测失败"))
    _patch_detector(monkeypatch, detector)

    out = tmp_path / "out"
    pages = [_make_page(out, "p1", f"报告人 {_PERSON} 代表 {_ORG} 发言")]
    pipe = Pipeline(
        PipelineConfig(llm=LLMConfig(model="m", enable_cache=False)),
    )
    stub = _RecordingRefiner()
    pipe.set_refiner(_as_refiner(stub))

    queue = await _queue_of(pages)
    result = await pipe._ppt_pipeline(
        queue, out, _report, llm=None, total=1,
        pii_cfg=PIIConfig(
            enable=True, redact_person_name=True, redact_org_name=True,
            block_cloud_on_detect_failure=True,
        ),
    )

    assert detector.calls >= 1  # 检测被尝试
    assert stub.received == []  # 该页未送云端精修（fail-closed 生效）
    # 名字未外发到云端；输出退原文（仍含名字，但留在本地，未传第三方）
    assert _PERSON in result.markdown


@pytest.mark.asyncio
async def test_ppt_detect_failure_still_refines_when_flag_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PPT：检测抛错但 flag=False → 仍按页精修（不改旧行为，refine 收到文本）。"""
    import docrestore.pipeline.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "_PII_DETECT_THRESHOLD", 1)
    detector = _CountingDetector(raises=RuntimeError("stub：模拟检测失败"))
    _patch_detector(monkeypatch, detector)

    out = tmp_path / "out"
    pages = [_make_page(out, "p1", f"报告人 {_PERSON} 发言")]
    pipe = Pipeline(
        PipelineConfig(llm=LLMConfig(model="m", enable_cache=False)),
    )
    stub = _RecordingRefiner()
    pipe.set_refiner(_as_refiner(stub))

    queue = await _queue_of(pages)
    await pipe._ppt_pipeline(
        queue, out, _report, llm=None, total=1,
        pii_cfg=PIIConfig(
            enable=True, redact_person_name=True,
            block_cloud_on_detect_failure=False,
        ),
    )

    assert detector.calls >= 1
    # flag=False：检测失败不阻断 → 该页仍送云端精修（旧行为）
    assert any(_PERSON in r for r in stub.received)
