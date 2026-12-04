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

"""Pipeline._refine_segment_with_cache 集成测试

覆盖 (result, used_refiner) 契约：
- miss → 调 refiner，成功则写缓存，used_refiner=True
- hit → 跳过 refiner 调用，used_refiner=False
- refiner 抛异常/熔断 → 回退原文，不写缓存，used_refiner=False（不喂 controller，#45）
- truncated=True 的 refiner 结果 → 不写缓存（与 LLMCache 协作）
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from docrestore.llm.cache import LLMCache
from docrestore.models import Gap, RefinedResult
from docrestore.pipeline.config import LLMConfig
from docrestore.pipeline.pipeline import Pipeline


def _llm() -> LLMConfig:
    return LLMConfig(
        model="openai/glm-5",
        api_base="https://example.test/v1",
    )


@pytest.mark.asyncio
async def test_miss_calls_refiner_and_persists(tmp_path: Path) -> None:
    cache = LLMCache(tmp_path / ".llm_cache")
    refiner = AsyncMock()
    refiner.refine = AsyncMock(
        return_value=RefinedResult(markdown="refined out", gaps=[]),
    )

    result, used = await Pipeline._refine_segment_with_cache(
        refiner, "raw seg", 0, 1, cache, _llm(),
    )
    assert used is True
    assert result.markdown == "refined out"
    refiner.refine.assert_awaited_once()

    # 二次请求同文本 → 命中，不调 refiner
    refiner.refine.reset_mock()
    result2, used2 = await Pipeline._refine_segment_with_cache(
        refiner, "raw seg", 0, 1, cache, _llm(),
    )
    assert used2 is False
    assert result2.markdown == "refined out"
    refiner.refine.assert_not_awaited()


@pytest.mark.asyncio
async def test_refiner_exception_does_not_persist(
    tmp_path: Path,
) -> None:
    cache = LLMCache(tmp_path / ".llm_cache")
    refiner = AsyncMock()
    refiner.refine = AsyncMock(side_effect=RuntimeError("network down"))

    result, used = await Pipeline._refine_segment_with_cache(
        refiner, "raw seg", 0, 1, cache, _llm(),
    )
    # 异常/熔断回退原文 → used_refiner=False（#45）：未拿到真实模型输出，
    # 调用方据此**不**把"失败的极短耗时"喂 RateController，避免污染吞吐桶。
    assert used is False
    assert result.markdown == "raw seg"

    # 下次 resume 必须再次尝试（未写缓存）
    refiner.refine.reset_mock()
    refiner.refine = AsyncMock(
        return_value=RefinedResult(markdown="recovered"),
    )
    result2, used2 = await Pipeline._refine_segment_with_cache(
        refiner, "raw seg", 0, 1, cache, _llm(),
    )
    assert used2 is True
    assert result2.markdown == "recovered"


@pytest.mark.asyncio
async def test_truncated_not_cached(tmp_path: Path) -> None:
    cache = LLMCache(tmp_path / ".llm_cache")
    refiner = AsyncMock()
    refiner.refine = AsyncMock(
        return_value=RefinedResult(
            markdown="half", gaps=[], truncated=True,
        ),
    )

    result, _ = await Pipeline._refine_segment_with_cache(
        refiner, "long seg", 0, 1, cache, _llm(),
    )
    assert result.truncated is True
    # 截断结果不得写缓存：下次 resume 应重试
    refiner.refine.reset_mock()
    refiner.refine = AsyncMock(
        return_value=RefinedResult(markdown="full second try"),
    )
    result2, used2 = await Pipeline._refine_segment_with_cache(
        refiner, "long seg", 0, 1, cache, _llm(),
    )
    assert used2 is True
    assert result2.markdown == "full second try"


@pytest.mark.asyncio
async def test_refiner_none_returns_raw(tmp_path: Path) -> None:
    cache = LLMCache(tmp_path / ".llm_cache")
    result, used = await Pipeline._refine_segment_with_cache(
        None, "raw", 0, 1, cache, _llm(),
    )
    assert result.markdown == "raw"
    assert used is False


@pytest.mark.asyncio
async def test_disabled_cache_always_calls_refiner(
    tmp_path: Path,
) -> None:
    cache = LLMCache(tmp_path / ".llm_cache", enabled=False)
    refiner = AsyncMock()
    refiner.refine = AsyncMock(
        return_value=RefinedResult(markdown="ok"),
    )

    for _ in range(3):
        await Pipeline._refine_segment_with_cache(
            refiner, "same input", 0, 1, cache, _llm(),
        )
    assert refiner.refine.await_count == 3


@pytest.mark.asyncio
async def test_gaps_roundtrip_through_cache(tmp_path: Path) -> None:
    cache = LLMCache(tmp_path / ".llm_cache")
    refiner = AsyncMock()
    refiner.refine = AsyncMock(
        return_value=RefinedResult(
            markdown="done",
            gaps=[
                Gap(
                    after_image="p1.jpg",
                    context_before="hello",
                    context_after="world",
                ),
            ],
        ),
    )
    await Pipeline._refine_segment_with_cache(
        refiner, "raw", 0, 1, cache, _llm(),
    )

    result, _ = await Pipeline._refine_segment_with_cache(
        refiner, "raw", 0, 1, cache, _llm(),
    )
    assert len(result.gaps) == 1
    assert result.gaps[0].after_image == "p1.jpg"
    assert result.gaps[0].context_before == "hello"


@pytest.mark.asyncio
async def test_latched_detection_failure_bypasses_later_segment_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前一段回复检测失败后，后一段即使命中缓存也必须回退本次来源。"""
    from docrestore.llm.egress_gate import CloudEgressPolicy, egress_scope
    from docrestore.pipeline.config import PIIConfig
    from docrestore.privacy import document as document_mod
    from docrestore.privacy.guard import PIIGuard
    from docrestore.privacy.ner import EntityOccurrence, NERUnavailableError

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if "failed reply" in text:
                raise NERUnavailableError("synthetic transient failure")
            return ()

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    guard = PIIGuard(PIIConfig(enable=True))
    policy = CloudEgressPolicy(guard=guard, pii_enabled=True, document_mode=True)
    cache = LLMCache(tmp_path / "cache")
    config = _llm()
    second = "second source"
    cache.put_segment(model=config.model, api_base=config.api_base, text=second,
                      result=RefinedResult(markdown="old cached revision"))
    refiner = AsyncMock()
    refiner.refine = AsyncMock(return_value=RefinedResult(markdown="failed reply"))

    with egress_scope(policy):
        first, _ = await Pipeline._refine_segment_with_cache(
            refiner, "first source", 0, 2, cache, config, guard=guard,
            source_checked=True,
        )
        assert policy.block_cloud
        later, used = await Pipeline._refine_segment_with_cache(
            refiner, second, 1, 2, cache, config, guard=guard,
            source_checked=True,
        )

    assert first.markdown == "first source"
    assert later.markdown == second
    assert not used
    refiner.refine.assert_awaited_once()


@pytest.mark.asyncio
async def test_block_during_cache_recheck_discards_cached_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缓存复查等待期间任务被锁存，不能返回已经取得的旧结果。"""
    from docrestore.llm.egress_gate import CloudEgressPolicy, egress_scope
    from docrestore.pipeline.config import PIIConfig
    from docrestore.privacy.guard import PIIGuard

    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))
    policy = CloudEgressPolicy(guard=guard, pii_enabled=True, document_mode=True)
    cache = LLMCache(tmp_path / "cache")
    config = _llm()
    cache.put_segment(model=config.model, api_base=config.api_base, text="source",
                      result=RefinedResult(markdown="cached"))

    def lock_during_check(
        reply: RefinedResult, guard: PIIGuard | None, *,
        slide: bool = False, trusted_text: str = "",
    ) -> tuple[RefinedResult | None, bool]:
        del guard, slide, trusted_text
        policy.block_cloud = True
        return reply, False

    monkeypatch.setattr(
        "docrestore.pipeline.pipeline._check_untrusted_reply", lock_during_check,
    )
    refiner = AsyncMock()
    with egress_scope(policy):
        result, used = await Pipeline._refine_segment_with_cache(
            refiner, "source", 0, 1, cache, config, guard=guard, source_checked=True,
        )
    assert result.markdown == "source"
    assert not used
    refiner.refine.assert_not_awaited()
