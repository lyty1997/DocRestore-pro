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

"""Pipeline gap fill 阶段测试"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

from docrestore.models import Gap, MergedDocument, PageOCR
from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
from docrestore.output.renderer import PageReferences
from docrestore.pipeline.config import LLMConfig, PIIConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.quality_report import QualityReport
from scripts.deepseek_ocr_worker import Worker


def _make_pipeline(
    enable_gap_fill: bool = True,
) -> Pipeline:
    """构造带 mock 引擎的 Pipeline。"""
    config = PipelineConfig(
        llm=LLMConfig(
            model="test-model",
            enable_gap_fill=enable_gap_fill,
        ),
    )
    return Pipeline(config)


def _make_doc_with_markers(pages: list[str]) -> str:
    """构造带 page marker 的 markdown。"""
    parts: list[str] = []
    for page in pages:
        parts.append(f"<!-- page: {page} -->")
        parts.append(f"{page} 的内容")
    return "\n".join(parts)


def _make_gap(
    after_image: str = "page1.jpg",
    context_before: str = "前文",
    context_after: str = "后文",
) -> Gap:
    """构造测试用 Gap。"""
    return Gap(
        after_image=after_image,
        context_before=context_before,
        context_after=context_after,
    )


def _make_mock_ocr_engine(
    reocr_result: str = "re-OCR 文本",
    has_reocr: bool = True,
) -> MagicMock:
    """构造支持 reocr_page 的 mock OCR 引擎。"""
    engine = MagicMock()
    if has_reocr:
        engine.reocr_page = AsyncMock(return_value=reocr_result)
    else:
        # 不设置 reocr_page 属性，模拟不支持的引擎
        if hasattr(engine, "reocr_page"):
            delattr(engine, "reocr_page")
    return engine


def _make_mock_refiner(
    fill_result: str = "补充的内容",
    has_fill_gap: bool = True,
) -> MagicMock:
    """构造支持 fill_gap 的 mock refiner。"""
    refiner = MagicMock()
    if has_fill_gap:
        refiner.fill_gap = AsyncMock(return_value=fill_result)
    else:
        if hasattr(refiner, "fill_gap"):
            delattr(refiner, "fill_gap")
    return refiner


@pytest.mark.parametrize("change", ["first", "next", "missing", "none"])
@pytest.mark.parametrize("locked", [True, False])
async def test_reocr_must_match_first_pass_before_filling(
    tmp_path: Path, change: str, locked: bool,
) -> None:
    """在 worker 读取期间换版再还原，不能把另一页的正文送去补缺。"""
    pipeline = _make_pipeline()
    engine = DeepSeekOCR2Engine(pipeline.config.ocr)
    pipeline.set_ocr_engine(engine)
    refiner = _make_mock_refiner("补入正确证据")
    pipeline.set_refiner(refiner)
    pages = []
    for name in ("first", "next"):
        image = tmp_path / f"{name}.png"
        Image.new("RGB", (30, 30), "white").save(image)
        pages.append(PageOCR(
            tmp_path / f"{name}.jpg", (30, 30), "首遍", ocr_input_path=image,
            ocr_input_sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
        ))
    worker = Worker()
    worker._engine = object()
    worker._preprocessor = MagicMock()
    worker._preprocessor.load_image.side_effect = lambda f: Image.open(f).convert("RGB")

    async def predict(image: Image.Image, stem: str) -> str:
        return stem if image.getpixel((0, 0)) == (255, 255, 255) else "其他版本"

    async def send(cmd: dict[str, object]) -> dict[str, object]:
        path = Path(str(cmd["image_path"]))
        before = path.read_bytes()
        if path.stem == change:
            Image.new("RGB", (30, 30), "black").save(path)
        try:
            result = await worker.handle_reocr_page(str(path))
            if change == "missing":
                result.pop("input_sha256", None)
            return result
        finally:
            path.write_bytes(before)

    gap = _make_gap(after_image="first.jpg")
    doc = MergedDocument(markdown=_make_doc_with_markers(["first.jpg", "next.jpg"]))
    quality = QualityReport()
    with (
        patch.object(worker, "_reocr", side_effect=predict),
        patch.object(engine, "_send_command", side_effect=send),
    ):
        result = await pipeline._maybe_fill_gaps(
            doc, [gap], pages, tmp_path, None, asyncio.Lock() if locked else None,
            lambda *_args, **_kwargs: None, pii_cfg=PIIConfig(), quality=quality,
        )
    if change == "none":
        assert gap.filled
        assert refiner.fill_gap.await_args.args[1:3] == ("first", "next")
    else:
        refiner.fill_gap.assert_not_awaited()
        assert not gap.filled
        assert result.markdown == doc.markdown
        assert [issue.code for issue in quality.issues] == ["llm.gap_input_changed"]


@pytest.mark.parametrize("problem", ["gap_marker", "lost_boundary", "none"])
async def test_gap_needs_a_verified_insertion_point(
    tmp_path: Path, problem: str,
) -> None:
    names = ["first.jpg", "middle.jpg", "last.jpg"]
    markdown = _make_doc_with_markers(names)
    if problem == "lost_boundary":
        markdown = markdown.replace("<!-- page: middle.jpg -->", "")
    pipeline = _make_pipeline()
    pipeline.set_ocr_engine(_make_mock_ocr_engine())
    refiner = _make_mock_refiner()
    first_fill = "第一页补文"
    if problem == "gap_marker":
        first_fill += "\n<!-- page: unexpected.jpg -->"
    refiner.fill_gap = AsyncMock(side_effect=[first_fill, "末页补文"])
    gaps = [_make_gap(after_image=names[i]) for i in (0, 2)]
    report = QualityReport()
    result, filled = await pipeline._fill_gaps(
        MergedDocument(markdown), gaps, {n: tmp_path / n for n in names},
        names, None, refiner, lambda *_a, **_kw: None,
        pii_cfg=PIIConfig(), quality=report,
    )
    assert result.markdown.rstrip().endswith("末页补文")
    assert gaps[1].filled
    if problem == "none":
        assert filled == 2
        assert result.markdown.index(first_fill) < result.markdown.index("middle.jpg")
        assert not report.issues
    else:
        assert filled == 1
        assert not gaps[0].filled
        assert first_fill not in result.markdown
        assert [issue.code for issue in report.issues] == ["llm.gap_page_mismatch"]


@pytest.mark.asyncio
async def test_reocr_rejects_non_text_before_caching(tmp_path: Path) -> None:
    """异常返回不得污染缓存，后续有效结果仍可复用。"""
    pipe = _make_pipeline()
    engine = _make_mock_ocr_engine()
    page = tmp_path / "page.jpg"
    engine.reocr_page = AsyncMock(side_effect=[None, page.stem])
    pipe._ocr_engine = engine
    cache: dict[str, str] = {}
    with pytest.raises(TypeError, match="重识别结果必须为文本"):
        await pipe._reocr_cached(page.name, {page.name: page}, cache, None)
    assert not cache
    for _ in range(2):
        result = await pipe._reocr_cached(page.name, {page.name: page}, cache, None)
        assert result == page.stem
    assert engine.reocr_page.await_count == 2


class TestFillGaps:
    """Pipeline._fill_gaps() + _maybe_fill_gaps() 测试"""

    async def test_reocr_uses_selected_pixels_and_cleans_context(
        self, tmp_path: Path,
    ) -> None:
        """缺口的两页来源名保留，重识别只读选中像素，缓存文本仍走脱敏。"""
        pipeline = _make_pipeline()
        unit, email = "/demo_path/item", "sensor@example.org"
        crop = tmp_path / "crop.png"
        pages = [
            PageOCR(tmp_path / "first.jpg", (800, 600), "", ocr_input_path=crop),
            PageOCR(tmp_path / "legacy.jpg", (800, 600), ""),
        ]
        texts = {
            pages[0].image_path: "原图菜单",
            crop: f"正文 {unit}。联系 {email}",
            pages[1].image_path: "下一页的说明",
        }
        engine = _make_mock_ocr_engine()
        engine.reocr_page = AsyncMock(side_effect=texts.__getitem__)
        refiner = _make_mock_refiner()
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)
        refs = PageReferences(private=True)
        names = [refs.register(page)[0] for page in pages]
        gap = _make_gap(after_image=names[0])
        doc = MergedDocument(markdown=_make_doc_with_markers(names))
        # 本例核验重识别来源与结构化规则；实体模型行为由独立用例覆盖。
        pii = PIIConfig(enable=True, ner_backend="none")
        filled = await pipeline._maybe_fill_gaps(
            doc, [gap], pages, tmp_path, None, None, lambda *_a, **_kw: None,
            pii_cfg=pii, references=refs,
        )
        assert [c.args[0] for c in engine.reocr_page.await_args_list] == [
            crop, pages[1].image_path,
        ]
        _, current, following, name = refiner.fill_gap.await_args.args
        assert "正文" in current
        assert unit in current
        assert email not in current
        assert pii.email_placeholder in current
        assert name == names[1]
        assert following == texts[pages[1].image_path]
        assert gap.filled
        assert filled.markdown.index(gap.filled_content) < (
            filled.markdown.index(f"<!-- page: {names[1]} -->")
        )

    @pytest.mark.asyncio
    async def test_content_inserted_at_correct_position(
        self,
    ) -> None:
        """填充内容应插入到下一页 marker 之前，
        且 fill_gap 必须拿到 gap.after_image 的 re-OCR 文本作为当前页，
        gap 之后那一页的 re-OCR 文本作为下一页上下文。"""
        pipeline = _make_pipeline()
        engine = _make_mock_ocr_engine()

        async def _reocr_by_name(path: Path) -> str:
            return f"reocr-of-{path.name}"

        engine.reocr_page = AsyncMock(side_effect=_reocr_by_name)
        refiner = _make_mock_refiner(fill_result="缺失段落")
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        markdown = _make_doc_with_markers(
            ["page1.jpg", "page2.jpg", "page3.jpg"]
        )
        doc = MergedDocument(markdown=markdown)
        gap = _make_gap(after_image="page1.jpg")

        page_map = {
            "page1.jpg": Path("/imgs/page1.jpg"),
            "page2.jpg": Path("/imgs/page2.jpg"),
            "page3.jpg": Path("/imgs/page3.jpg"),
        }
        page_order = ["page1.jpg", "page2.jpg", "page3.jpg"]

        result_doc, filled = await pipeline._fill_gaps(
            doc, [gap], page_map, page_order,
            None, refiner, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        assert filled == 1
        assert gap.filled is True
        assert gap.filled_content == "缺失段落"
        # 内容应在 page2 marker 之前、page1 marker 之后
        md = result_doc.markdown
        page1_marker = "<!-- page: page1.jpg -->"
        page2_marker = "<!-- page: page2.jpg -->"
        page3_marker = "<!-- page: page3.jpg -->"
        p1_pos = md.index(page1_marker)
        p2_pos = md.index(page2_marker)
        p3_pos = md.index(page3_marker)
        content_pos = md.index("缺失段落")
        assert p1_pos < content_pos < p2_pos < p3_pos

        # fill_gap 签名：(gap, current_text, next_page_text, next_page_name)
        refiner.fill_gap.assert_awaited_once()
        call_args = refiner.fill_gap.await_args
        assert call_args.args[0] is gap
        assert call_args.args[1] == "reocr-of-page1.jpg"
        assert call_args.args[2] == "reocr-of-page2.jpg"
        assert call_args.args[3] == "page2.jpg"

    @pytest.mark.asyncio
    async def test_unknown_after_image_skipped(self) -> None:
        """after_image 不在 page_map 中时跳过。"""
        pipeline = _make_pipeline()
        refiner = _make_mock_refiner()

        doc = MergedDocument(markdown="some text")
        gap = _make_gap(after_image="unknown.jpg")

        result_doc, filled = await pipeline._fill_gaps(
            doc, [gap], {}, [],
            None, refiner, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        assert filled == 0
        assert gap.filled is False

    @pytest.mark.asyncio
    async def test_reocr_exception_skips_gap(self) -> None:
        """re-OCR 异常时跳过该 gap，不崩溃。"""
        pipeline = _make_pipeline()
        engine = _make_mock_ocr_engine()
        engine.reocr_page = AsyncMock(
            side_effect=RuntimeError("GPU 错误")
        )
        refiner = _make_mock_refiner()
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        doc = MergedDocument(
            markdown=_make_doc_with_markers(["p1.jpg"])
        )
        gap = _make_gap(after_image="p1.jpg")

        result_doc, filled = await pipeline._fill_gaps(
            doc, [gap],
            {"p1.jpg": Path("/imgs/p1.jpg")},
            ["p1.jpg"],
            None, refiner, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        assert filled == 0
        assert gap.filled is False

    @pytest.mark.asyncio
    async def test_llm_empty_result_not_filled(self) -> None:
        """LLM 返回空字符串时 gap 不标记为 filled。"""
        pipeline = _make_pipeline()
        engine = _make_mock_ocr_engine()
        refiner = _make_mock_refiner(fill_result="")
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        doc = MergedDocument(
            markdown=_make_doc_with_markers(["p1.jpg", "p2.jpg"])
        )
        gap = _make_gap(after_image="p1.jpg")

        result_doc, filled = await pipeline._fill_gaps(
            doc, [gap],
            {"p1.jpg": Path("/p1.jpg"), "p2.jpg": Path("/p2.jpg")},
            ["p1.jpg", "p2.jpg"],
            None, refiner, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        assert filled == 0
        assert gap.filled is False

    @pytest.mark.asyncio
    async def test_reocr_cache_avoids_duplicate_calls(
        self,
    ) -> None:
        """同一页多个 gap：每页只 re-OCR 一次，第二个 gap 的 fill_gap
        必须收到与第一次相同（且唯一）的文本，证明命中的是缓存而非重新 OCR。

        用每次调用返回递增编号的 side_effect：
        - 若缓存生效 → 每路径仅执行一次，两个 gap 的 fill_gap 收到同一文本
        - 若缓存失效 → 每次调用产出不同编号，两个 gap 的 fill_gap 文本不同
        """
        pipeline = _make_pipeline()
        engine = _make_mock_ocr_engine()

        ocr_call_log: list[Path] = []

        async def _reocr_unique(path: Path) -> str:
            ocr_call_log.append(path)
            # 编号自 1 起：缓存命中不会再触发 side_effect
            return f"OCR-{path.name}-#{len(ocr_call_log)}"

        engine.reocr_page = AsyncMock(side_effect=_reocr_unique)
        refiner = _make_mock_refiner(fill_result="补充")
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        doc = MergedDocument(
            markdown=_make_doc_with_markers(
                ["p1.jpg", "p2.jpg"]
            )
        )
        gap1 = _make_gap(after_image="p1.jpg", context_before="a")
        gap2 = _make_gap(after_image="p1.jpg", context_before="b")

        p1_path = Path("/p1.jpg")
        p2_path = Path("/p2.jpg")
        page_map = {"p1.jpg": p1_path, "p2.jpg": p2_path}
        page_order = ["p1.jpg", "p2.jpg"]

        await pipeline._fill_gaps(
            doc, [gap1, gap2], page_map, page_order,
            None, refiner, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        # 每个独立路径只 re-OCR 一次
        assert ocr_call_log.count(p1_path) == 1
        assert ocr_call_log.count(p2_path) == 1
        assert engine.reocr_page.await_count == 2  # = 独立页数

        # 两个 gap 都触发 fill_gap，但 current/next 文本必须相同（命中缓存）
        assert refiner.fill_gap.await_count == 2
        first, second = refiner.fill_gap.await_args_list
        # fill_gap(gap, current_text, next_page_text, next_page_name)
        assert first.args[1] == second.args[1]
        assert first.args[2] == second.args[2]
        assert first.args[3] == "p2.jpg"
        # 且文本来自那仅有的两次 OCR 产出（不是第 3、4 次）
        assert first.args[1] == "OCR-p1.jpg-#1"
        assert first.args[2] == "OCR-p2.jpg-#2"

    @pytest.mark.asyncio
    async def test_enable_gap_fill_false_skips(self) -> None:
        """enable_gap_fill=False 时跳过整个阶段。"""
        pipeline = _make_pipeline(enable_gap_fill=False)
        engine = _make_mock_ocr_engine()
        refiner = _make_mock_refiner()
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        from docrestore.models import PageOCR

        pages = [
            PageOCR(
                image_path=Path("/p1.jpg"),
                image_size=(100, 100),
                raw_text="text",
            )
        ]

        doc = MergedDocument(markdown="content")
        gap = _make_gap(after_image="p1.jpg")

        result = await pipeline._maybe_fill_gaps(
            doc, [gap], pages, Path("/out"),
            None, None, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        # 直接返回原文档
        assert result.markdown == "content"
        engine.reocr_page.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_reocr_method_skips(self) -> None:
        """OCR 引擎不支持 reocr_page 时跳过。"""
        pipeline = _make_pipeline()
        engine = _make_mock_ocr_engine(has_reocr=False)
        refiner = _make_mock_refiner()
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        from docrestore.models import PageOCR

        pages = [
            PageOCR(
                image_path=Path("/p1.jpg"),
                image_size=(100, 100),
                raw_text="text",
            )
        ]

        doc = MergedDocument(markdown="content")
        gap = _make_gap(after_image="p1.jpg")

        result = await pipeline._maybe_fill_gaps(
            doc, [gap], pages, Path("/out"),
            None, None, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        assert result.markdown == "content"

    @pytest.mark.asyncio
    async def test_last_page_gap_appends_to_end(self) -> None:
        """最后一页的 gap 填充内容追加到文档末尾。"""
        pipeline = _make_pipeline()
        engine = _make_mock_ocr_engine()
        refiner = _make_mock_refiner(fill_result="末尾补充")
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        doc = MergedDocument(
            markdown=_make_doc_with_markers(["last.jpg"])
        )
        gap = _make_gap(after_image="last.jpg")

        result_doc, filled = await pipeline._fill_gaps(
            doc, [gap],
            {"last.jpg": Path("/last.jpg")},
            ["last.jpg"],
            None, refiner, lambda *_a, **_kw: None,
            pii_cfg=PIIConfig(),
        )

        assert filled == 1
        assert result_doc.markdown.rstrip().endswith("末尾补充")

    @pytest.mark.asyncio
    async def test_request_level_pii_redacts_reocr_text(self) -> None:
        """#36：请求级开 PII 时，gap 补全的 re-OCR 文本送 fill_gap 云端前必须脱敏。

        关键场景：启动级 ``self._config.pii.enable=False``（标准部署默认），用户
        为单次任务在前端开 PII → 走请求级 ``pii_cfg``。旧 bug 在 _fill_one_gap
        读 self._config.pii（恒 False），re-OCR 产生的全新文本（绕过 producer 逐页
        regex）带结构化 PII 裸送云端。修复后用请求级 pii_cfg 脱敏。
        """
        pipeline = _make_pipeline()
        # 前提：启动级 PII 关闭——旧 bug 读它则恒不脱敏
        assert pipeline.config.pii.enable is False

        # 构造含结构化 PII 的 re-OCR 文本（断言从输入派生，不写死占位符字面量）
        raw_phone = "13800138000"
        raw_email = "dev@corp.example"
        reocr_text = f"联系 {raw_phone} 邮箱 {raw_email}"

        engine = _make_mock_ocr_engine(reocr_result=reocr_text)
        refiner = _make_mock_refiner(fill_result="补充")
        pipeline.set_ocr_engine(engine)
        pipeline.set_refiner(refiner)

        doc = MergedDocument(markdown=_make_doc_with_markers(["p1.jpg"]))
        gap = _make_gap(after_image="p1.jpg")
        cfg = PIIConfig(enable=True, ner_backend="none")

        await pipeline._fill_gaps(
            doc, [gap],
            {"p1.jpg": Path("/p1.jpg")},
            ["p1.jpg"],
            None, refiner, lambda *_a, **_kw: None,
            pii_cfg=cfg,  # 请求级开 PII；本用例只核对结构化规则
        )

        # fill_gap(gap, current_text, next_page_text, next_page_name)
        refiner.fill_gap.assert_awaited_once()
        sent_current = refiner.fill_gap.await_args.args[1]
        # 原始结构化 PII 不得出现在送云端的文本里
        assert raw_phone not in sent_current
        assert raw_email not in sent_current
        # 已替换为请求级 PIIConfig 的占位符（派生自配置，非硬编码字面量）
        assert cfg.phone_placeholder in sent_current
        assert cfg.email_placeholder in sent_current
