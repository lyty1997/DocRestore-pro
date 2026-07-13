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

"""#19 回归：流式分段 backward overlap 在非 LLM 路径的段边界重复。

覆盖：
- ``_split_overlap_head`` 按行数切分（含 n=0 / 不足 N 行退化边界）
- ``_refine_segment_with_cache`` 在 refiner=None / 精修异常回退时剥除段首 overlap
- LLM 路径把段首 overlap 作为 ``overlap_before`` 定位串告知模型
- 端到端：真实 ``StreamSegmentExtractor`` + refiner=None 多段文档，reassemble 后
  逐行与输入派生断言「无重复、无丢失」（对照旧行为不剥除必有重复，证明修复承载）
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from docrestore.models import MergedDocument, RefineContext, RefinedResult
from docrestore.pipeline.config import LLMConfig
from docrestore.pipeline.pipeline import Pipeline, _split_overlap_head
from docrestore.processing.segmenter import StreamSegmentExtractor
from docrestore.llm.cache import LLMCache


def _llm() -> LLMConfig:
    return LLMConfig(
        model="openai/glm-5",
        api_base="https://example.test/v1",
    )


class TestSplitOverlapHead:
    """段首 overlap 与正文按行数切分的纯函数边界。"""

    def test_zero_overlap_returns_whole_text_as_body(self) -> None:
        head, body = _split_overlap_head("a\nb\nc", 0)
        assert head == ""
        assert body == "a\nb\nc"

    def test_negative_overlap_treated_as_zero(self) -> None:
        head, body = _split_overlap_head("a\nb", -3)
        assert head == ""
        assert body == "a\nb"

    def test_splits_first_n_lines_as_head(self) -> None:
        # 前 2 行是 overlap，其后是正文
        head, body = _split_overlap_head("o1\no2\nreal1\nreal2", 2)
        assert head == "o1\no2"
        assert body == "real1\nreal2"

    def test_head_has_no_trailing_newline(self) -> None:
        head, _ = _split_overlap_head("o1\no2\nx", 2)
        assert not head.endswith("\n")

    def test_body_preserves_remaining_exactly(self) -> None:
        # 正文本身含多行/空行时，切分点之后原样保留
        text = "o1\nreal1\n\nreal3"
        head, body = _split_overlap_head(text, 1)
        assert head == "o1"
        assert body == "real1\n\nreal3"

    def test_fewer_lines_than_overlap_is_all_overlap(self) -> None:
        # 退化：整段不足 N 行 → 全部视作 overlap、正文空（不把正文误当 overlap 漏切）
        head, body = _split_overlap_head("only\ntwo", 5)
        assert head == "only\ntwo"
        assert body == ""

    def test_exactly_n_lines_leaves_empty_body(self) -> None:
        head, body = _split_overlap_head("a\nb\nc", 3)
        assert head == "a\nb\nc"
        assert body == ""


class TestRefineSegmentOverlapStrip:
    """_refine_segment_with_cache 非 LLM 路径剥除段首 overlap；LLM 路径告知模型。"""

    @pytest.mark.asyncio
    async def test_refiner_none_strips_leading_overlap(
        self, tmp_path: Path,
    ) -> None:
        cache = LLMCache(tmp_path / ".llm_cache", enabled=False)
        # 前 2 行是上一段末尾的 backward overlap，正文是 real1/real2
        text = "ov1\nov2\nreal1\nreal2"
        result, used = await Pipeline._refine_segment_with_cache(
            None, text, 1, 0, cache, _llm(), overlap_lines=2,
        )
        assert used is False
        # 段首 overlap 已剥除，只剩正文 → reassemble join 后不会重复上一段末尾
        assert result.markdown == "real1\nreal2"

    @pytest.mark.asyncio
    async def test_exception_fallback_strips_leading_overlap(
        self, tmp_path: Path,
    ) -> None:
        cache = LLMCache(tmp_path / ".llm_cache", enabled=False)
        refiner = AsyncMock()
        refiner.refine = AsyncMock(side_effect=RuntimeError("熔断/网络故障"))
        text = "ov1\nov2\nbody-a\nbody-b"
        result, used = await Pipeline._refine_segment_with_cache(
            refiner, text, 1, 0, cache, _llm(), overlap_lines=2,
        )
        # 精修异常回退原文，但仍剥除段首 overlap（#19）
        assert used is False
        assert result.markdown == "body-a\nbody-b"

    @pytest.mark.asyncio
    async def test_overlap_lines_zero_is_noop(
        self, tmp_path: Path,
    ) -> None:
        cache = LLMCache(tmp_path / ".llm_cache", enabled=False)
        text = "line1\nline2\nline3"
        result, _ = await Pipeline._refine_segment_with_cache(
            None, text, 0, 0, cache, _llm(), overlap_lines=0,
        )
        # 首段无 overlap（overlap_lines=0）→ 原样返回，不丢内容
        assert result.markdown == text

    @pytest.mark.asyncio
    async def test_llm_path_receives_overlap_before(
        self, tmp_path: Path,
    ) -> None:
        cache = LLMCache(tmp_path / ".llm_cache", enabled=False)
        captured: list[RefineContext] = []

        async def _refine(_raw: str, ctx: RefineContext) -> RefinedResult:
            captured.append(ctx)
            return RefinedResult(markdown="refined")

        refiner = AsyncMock()
        refiner.refine = AsyncMock(side_effect=_refine)
        text = "tail1\ntail2\nseg-body"
        await Pipeline._refine_segment_with_cache(
            refiner, text, 1, 0, cache, _llm(), overlap_lines=2,
        )
        # LLM 路径把段首 overlap 作为 overlap_before 定位串告知模型（#19 fix#2）
        assert len(captured) == 1
        assert captured[0].overlap_before == "tail1\ntail2"


async def _run_no_llm_stream(
    doc: str, *, target: int, overlap: int, tmp_path: Path,
) -> tuple[list[RefinedResult], list[str]]:
    """复刻 _stream_process 的「切段 → refiner=None 精修 → 收集」循环。

    返回 (refined_results, seg_texts_with_overlap)。后者是未剥除段首 overlap 的
    原始段文本，用于对照旧行为（直接 join 必有重复）。
    """
    ex = StreamSegmentExtractor(overlap_lines=overlap)
    cache = LLMCache(tmp_path / ".llm_cache", enabled=False)
    results: list[RefinedResult] = []
    raw_segs: list[str] = []
    offset = 0
    idx = 0
    while True:
        seg = ex.try_extract(doc, offset, target)
        if seg is None:
            break
        seg_text, new_offset = seg
        n = ex.last_overlap_lines
        raw_segs.append(seg_text)
        result, _ = await Pipeline._refine_segment_with_cache(
            None, seg_text, idx, 0, cache, _llm(), overlap_lines=n,
        )
        results.append(result)
        offset = new_offset
        idx += 1
    if offset < len(doc):
        remaining, _ = ex.extract_remaining(doc, offset)
        n = ex.last_overlap_lines
        if remaining.strip():
            raw_segs.append(remaining)
            result, _ = await Pipeline._refine_segment_with_cache(
                None, remaining, idx, 0, cache, _llm(), overlap_lines=n,
            )
            results.append(result)
    return results, raw_segs


def _content_lines(markdown: str) -> list[str]:
    """派生断言用：非空内容行（忽略空行差异）。"""
    return [ln for ln in markdown.split("\n") if ln.strip()]


class TestEndToEndNoLlmNoDuplication:
    """端到端：enable_refine=False 多段文档，reassemble 后无段边界重复。"""

    @staticmethod
    def _make_doc(n_lines: int) -> str:
        # 每行唯一内容且足够长，凑够多段；断言全部从该输入派生，不写死正文关键字
        return "\n".join(
            f"L{i:03d} 唯一正文内容 unique-body-token-{i} " + "x" * 20
            for i in range(n_lines)
        )

    @pytest.mark.asyncio
    async def test_multi_segment_document_no_boundary_duplication(
        self, tmp_path: Path,
    ) -> None:
        doc = self._make_doc(60)
        results, raw_segs = await _run_no_llm_stream(
            doc, target=800, overlap=5, tmp_path=tmp_path,
        )
        # 前提校验：确实切出多段且触发了 overlap（否则测试没覆盖到 bug 场景）
        assert len(results) >= 2, "文档应切成多段"
        assert len(raw_segs) >= 2

        reassembled = Pipeline._reassemble(
            results, MergedDocument(markdown=doc),
        )
        out = _content_lines(reassembled.markdown)
        expected = _content_lines(doc)
        # 逐行从输入派生：输出内容行的多重集合 == 输入 → 无重复、无丢失
        assert Counter(out) == Counter(expected)

    @pytest.mark.asyncio
    async def test_old_behavior_without_strip_would_duplicate(
        self, tmp_path: Path,
    ) -> None:
        # 对照：不剥除段首 overlap（旧行为）直接 join → 段边界逐行重复，
        # 证明剥除逻辑是承载修复的关键（非无关改动）。
        doc = self._make_doc(60)
        _results, raw_segs = await _run_no_llm_stream(
            doc, target=800, overlap=5, tmp_path=tmp_path,
        )
        old_joined = _content_lines("\n".join(raw_segs))
        counts = Counter(old_joined)
        assert any(c >= 2 for c in counts.values()), (
            "旧行为（不剥除 overlap）应在段边界产生逐行重复"
        )
        assert Counter(old_joined) != Counter(_content_lines(doc))
