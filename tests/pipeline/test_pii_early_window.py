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

"""早窗口防泄漏：开 PII 实体脱敏时，词表就绪前不送任何分段/页去云端精修。

注入一个本地 NER detector（返回固定人名）+ stub refiner（``refine`` 记录每次收到
的文本）。断言所有送进云端精修的文本里都不含未脱敏的人名（即词表就绪后才精修）。
S3：检测改本地 NER，故 monkeypatch ``guard.get_detector`` 注入 detector（不依赖
spaCy 是否安装）。不写死数据集标识符，断言从构造输入派生。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import zipfile
from collections.abc import Callable, Collection
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from PIL import Image

from docrestore.api import routes
from docrestore.llm.base import LLMRefiner
from docrestore.llm.cache import LLMCache
from docrestore.llm.egress_gate import CloudEgressPolicy, egress_scope
from docrestore.models import (
    Gap, LayoutRegion, MergedDocument, PageOCR, RefineContext, RefinedResult, Region,
)
from docrestore.output.doc_meta_sidecar import load_doc_meta
from docrestore.output.layout_sidecar import DOC_LAYOUT_FILENAME, load_doc_layout
from docrestore.output.ppt_layout import load_ppt_layout
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME, PageReferences
from docrestore.pipeline import pipeline as pipeline_mod
from docrestore.pipeline.config import (
    CustomWord,
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PipelineConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.pipeline import (
    Pipeline, _check_slide_source, _local_edit_ranges,
)
from docrestore.pipeline.rate_controller import RateController
from docrestore.pipeline.task_manager import Task, TaskStatus
from docrestore.privacy import document as document_mod
from docrestore.privacy import guard as guard_mod
from docrestore.privacy import markup as markup_mod
from docrestore.privacy.guard import PIIGuard
from docrestore.privacy.ner import EntityOccurrence, NERUnavailableError
from docrestore.privacy.patterns import RedactionSpan
from docrestore.processing.cleaner import OCRCleaner
from docrestore.processing.dedup import IncrementalMerger
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage

pytestmark = pytest.mark.usefixtures("stub_canvas_stages")

_NAME = "张三"  # 仅出现在 producer 之后、需 LLM 检测的人名（正则兜不住）


class _RecordingRefiner:
    """stub：refine 记录收到的文本（实体检测走注入的 _FakeDetector，不在此 stub）。"""

    def __init__(self) -> None:
        self.refine_inputs: list[str] = []

    async def refine(
        self, text: str, context: RefineContext,
    ) -> RefinedResult:
        """记录送云端精修的文本（断言不含未脱敏人名）。"""
        del context
        self.refine_inputs.append(text)
        return RefinedResult(markdown=text)

    async def final_refine(
        self, markdown: str, *,
        chunk_index: int = 1, total_chunks: int = 1, retry_hint: str = "",
    ) -> RefinedResult:
        """整篇精修也记录输入（应已脱敏）。"""
        del chunk_index, total_chunks, retry_hint
        self.refine_inputs.append(markdown)
        return RefinedResult(markdown=markdown)

    async def fill_gap(
        self, gap: Gap, current_page_text: str,
        next_page_text: str | None = None,
        next_page_name: str | None = None,
    ) -> str:
        """stub：不补缺口。"""
        del gap, current_page_text, next_page_text, next_page_name
        return ""


def _as_refiner(fake: _RecordingRefiner) -> LLMRefiner:
    """cast stub 为 LLMRefiner（结构性匹配，mypy strict 需显式）。"""
    return cast("LLMRefiner", fake)


class _FakeDetector:
    """假本地 NER detector：返回固定人名词表（替代 refiner.detect_pii_entities）。"""

    def __init__(self, persons: list[str]) -> None:
        """记录固定人名。"""
        self._persons = persons

    def detect(self, text: str) -> tuple[list[str], list[str]]:
        """返回固定人名（org 空）。"""
        del text
        return list(self._persons), []

    def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
        """返回实际出现在输入中的位置，模拟带原文坐标的模型。"""
        return tuple(
            EntityOccurrence(match.start(), match.end(), "person_name")
            for person in self._persons
            for match in re.finditer(re.escape(person), text)
        )


def _patch_detector(
    monkeypatch: pytest.MonkeyPatch, persons: list[str],
) -> None:
    """注入本地 NER detector（返回固定人名），拦截 guard.get_detector。"""
    monkeypatch.setattr(
        guard_mod, "get_detector", lambda models: _FakeDetector(persons),
    )
    monkeypatch.setattr(
        document_mod, "get_detector", lambda models: _FakeDetector(persons),
    )


def _make_page(output_dir: Path, stem: str, raw_text: str) -> PageOCR:
    """构造一张尚未清洗的 OCR 页。"""
    ocr_dir = output_dir / f"{stem}_OCR"
    (ocr_dir / "images").mkdir(parents=True, exist_ok=True)
    source = output_dir / f"{stem}.jpg"
    with Image.new("RGB", (800, 600), "white") as image:
        image.save(source)
    return PageOCR(
        image_path=source,
        image_size=(800, 600),
        raw_text=raw_text,
        output_dir=ocr_dir,
        coordinate_space="input", geometry_image_path=source,
        geometry_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
    )


def _report(
    stage: str, current: int, total: int, message: str = "",
    *, message_key: str = "", message_params: dict[str, str] | None = None,
) -> None:
    """no-op 进度回调。"""
    del stage, current, total, message, message_key, message_params


async def _queue_of(
    pages: list[PageOCR],
) -> asyncio.Queue[PageOCR | None]:
    """构造已填充 + None 哨兵的队列。"""
    queue: asyncio.Queue[PageOCR | None] = asyncio.Queue()
    for page in pages:
        await queue.put(page)
    await queue.put(None)
    return queue


def _pii() -> PIIConfig:
    """开 PII + 人名脱敏（机构名关，聚焦人名）。"""
    return PIIConfig(enable=True, redact_person_name=True, redact_org_name=False)


def test_entity_redaction_pending_gate() -> None:
    """门控：开 PII 且要求人名/机构名脱敏才推迟早窗口精修。"""
    assert Pipeline._entity_redaction_pending(_pii()) is True
    assert (
        Pipeline._entity_redaction_pending(
            PIIConfig(enable=True, redact_person_name=False, redact_org_name=False),
        )
        is False
    )
    assert Pipeline._entity_redaction_pending(PIIConfig(enable=False)) is False


async def test_ppt_early_window_redacts_name_before_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PPT：早窗口页的人名在送云端精修前已被词表脱敏（不外发）。"""
    _patch_detector(monkeypatch, [_NAME])
    out = tmp_path / "out"
    pages = [
        _make_page(out, "pageA", f"项目负责人{_NAME}介绍ALPHA"),
        _make_page(out, "pageB", "技术细节BETA"),
    ]
    cfg = PipelineConfig(
        llm=LLMConfig(model="stub", enable_refine=True, enable_cache=False),
        pii=_pii(),
    )
    pipeline = Pipeline(cfg)
    fake = _RecordingRefiner()
    pipeline.set_refiner(_as_refiner(fake))

    queue = await _queue_of(pages)
    result = await pipeline._ppt_pipeline(
        queue, out, _report, llm=None, total=len(pages), pii_cfg=cfg.pii,
    )

    assert fake.refine_inputs, "应发生按页精修"
    for text in fake.refine_inputs:
        assert _NAME not in text, f"人名上云前未脱敏: {text!r}"
    assert any(
        cfg.pii.person_name_placeholder in t for t in fake.refine_inputs
    ), "词表应已应用（出现人名占位符）"
    assert _NAME not in result.markdown


async def test_doc_early_window_redacts_name_before_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文档：早窗口分段的人名在送云端精修前已被词表脱敏（不外发）。"""
    _patch_detector(monkeypatch, [_NAME])
    out = tmp_path / "out"
    # 单页 >1500 字符且含换行（供 segmenter 切点）→ 不开防护时会在词表就绪前
    # 就切段送云端，暴露开头的人名。
    filler = "技术细节说明内容。\n" * 220
    pages = [_make_page(out, "pageA", f"负责人{_NAME}。\n{filler}")]
    cfg = PipelineConfig(
        llm=LLMConfig(model="stub", enable_refine=True, enable_cache=False),
        pii=_pii(),
    )
    pipeline = Pipeline(cfg)
    fake = _RecordingRefiner()
    pipeline.set_refiner(_as_refiner(fake))
    controller = RateController(cfg.llm)

    queue = await _queue_of(pages)
    pages_ref: list[PageOCR] = []
    result = await pipeline._stream_process(
        queue, pages_ref, out, None, None, cfg.pii, controller, _report,
        refiner=_as_refiner(fake),
    )

    assert fake.refine_inputs, "应发生分段/整篇精修"
    for text in fake.refine_inputs:
        assert _NAME not in text, f"人名上云前未脱敏: {text!r}"
    assert _NAME not in result.markdown


async def test_source_check_receipt_does_not_cross_task_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """相同文字的旧任务检查标记不能被新任务直接采信。"""
    _patch_detector(monkeypatch, [_NAME])
    out = tmp_path / "out"
    page = _make_page(out, "page", f"负责人{_NAME}。")
    page.pii_checked_sha256 = PageReferences(private=True).source_check_digest(
        page.text,
    )
    current = PageReferences(private=True)
    assert page.pii_checked_sha256 != current.source_check_digest(page.text)
    cfg = PipelineConfig(llm=LLMConfig(model="stub", enable_cache=False), pii=_pii())
    pipeline = Pipeline(cfg)
    fake = _RecordingRefiner()
    result = await pipeline._stream_process(
        await _queue_of([page]), [page], out, None, None, cfg.pii,
        RateController(cfg.llm), _report, refiner=_as_refiner(fake), references=current,
    )
    assert fake.refine_inputs
    assert all(_NAME not in text for text in fake.refine_inputs)
    assert _NAME not in result.output_path.read_text("utf-8")


def test_slide_check_failure_remains_visible_after_later_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正文首次失败后，即使版面及正文重查成功也不能抹去未完成状态。"""
    name = "Morgan Reed"

    class Detector:
        calls = 0

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            self.calls += 1
            if self.calls == 1:
                raise NERUnavailableError("fixture")
            return ()

    detector = Detector()
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    page = _make_page(tmp_path, "page", f"Speaker {name}")
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", f"Author: {name}")]
    checked = _check_slide_source(page, PIIGuard(PIIConfig(enable=True)))
    assert detector.calls >= 2
    assert checked.pii_check_incomplete
    assert checked.pii_layout_unavailable


async def test_finalize_output_uses_request_pii_when_startup_off(
    tmp_path: Path,
) -> None:
    """#36：终结化输出实体兜底用请求级 pii_cfg，不回落 self._config.pii。

    标准部署启动级 ``self._config.pii.enable=False``；直接喂一个含未脱敏人名的
    refined_result 和请求级开 PII，断言 _finalize_single_doc 遮盖可靠署名字段。
    """
    out = tmp_path / "out"
    out.mkdir()
    # 启动级 PII 关闭（标准部署默认）；精修/gap-fill 全关，聚焦输出兜底脱敏
    cfg = PipelineConfig(
        llm=LLMConfig(
            model="", enable_refine=False,
            enable_final_refine=False, enable_gap_fill=False,
            enable_cache=False,
        ),
        pii=PIIConfig(enable=False),
    )
    pipeline = Pipeline(cfg)
    merger = IncrementalMerger(cfg.dedup)
    refined = [RefinedResult(markdown=f"姓名：{_NAME}\n\n报告正文。")]
    request_pii = PIIConfig(enable=True, redact_person_name=True, ner_backend="none")
    cache = LLMCache(out / ".llm_cache", enabled=False)

    result = await pipeline._finalize_single_doc(
        merger, [], refined, [], out, None, None, _report, None,
        cache, cfg.llm, None, pii_cfg=request_pii, local_document=True,
    )

    # 最终输出里人名已被请求级配置脱敏（占位符派生自配置，非硬编码）
    assert _NAME not in result.markdown
    assert request_pii.person_name_placeholder in result.markdown


@pytest.mark.parametrize(
    ("missing_model", "legacy_hit", "with_layout"),
    [
        (False, False, False), (False, False, True), (False, True, True),
        (True, True, True),
    ],
)
async def test_no_refine_document_occurrence_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    *, missing_model: bool, legacy_hit: bool, with_layout: bool,
) -> None:
    """关闭精修时走生产入口，保留同形术语并回传实际检查状态。"""
    name = "Morgan Reed"
    technical = f"协议标识：{name}"
    signature = f"作者：{name}。保留说明。"
    content = f"{signature}\n\n{technical}"
    visited = []

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            visited.append(len(text))
            if missing_model:
                raise NERUnavailableError("fixture")
            return ()

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    legacy = MagicMock(return_value=([name] if legacy_hit else [], []))
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: MagicMock(detect=legacy))
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(enable_refine=False, enable_cache=True),
    )
    pipeline = Pipeline(cfg)
    out = tmp_path / "out"
    page = _make_page(out, "fixture", content)
    stale_dump = out / "debug" / "reassembled.md"
    stale_dump.parent.mkdir(parents=True)
    stale_dump.write_text(signature, encoding="utf-8")
    stale_page = stale_dump.with_name(f"{page.image_path.stem}_cleaned.md")
    stale_page.write_text(signature, encoding="utf-8")
    stale_merge = stale_dump.with_name("merged_raw.md")
    stale_merge.write_text(signature, encoding="utf-8")
    stale_layout = out / DOC_LAYOUT_FILENAME
    stale_layout.write_text(signature, encoding="utf-8")
    if with_layout:
        page.layout_regions = [
            LayoutRegion((0, 0, 100, 50), "text", signature),
            LayoutRegion((0, 60, 100, 100), "text", technical),
            LayoutRegion((0, 105, 100, 140), "text", name),
            LayoutRegion((0, 145, 100, 190), "text", f"未能对齐的署名 {name}"),
            LayoutRegion((0, 195, 100, 240), "text", signature[:signature.index(" ")]),
        ]
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=page)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path],
    ))
    send = AsyncMock(side_effect=AssertionError("关闭精修时不得外发"))
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    cache_read = MagicMock(side_effect=AssertionError("本地成稿不得复用精修段"))
    monkeypatch.setattr(LLMCache, "get_segment", cache_read)

    pii = PIIConfig(enable=True)
    result = await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    rendered = result.output_path.read_text(encoding="utf-8")
    redacted_signature = signature.replace(name, pii.person_name_placeholder)
    assert redacted_signature in rendered
    assert technical in rendered
    assert len(visited) == 1 + int(with_layout)
    legacy.assert_not_called()
    cache_read.assert_not_called()
    assert not stale_dump.exists()
    assert not stale_page.exists()
    assert not stale_merge.exists()
    if with_layout and not missing_model:
        layout = load_doc_layout(out)
        assert layout is not None
        assert [block.text for block in layout.pages[0].blocks] == [
            redacted_signature, technical,
        ]
    else:
        assert not stale_layout.exists()
    assert any(w.code == "pii_entity_check_incomplete" for w in result.warnings) == (
        missing_model
    )
    meta = load_doc_meta(out)
    assert meta is not None
    assert any(w.code == "pii_entity_check_incomplete" for w in meta.warnings) == (
        missing_model
    )
    send.assert_not_awaited()


@pytest.mark.parametrize("html_image", [False, True])
async def test_no_refine_protects_local_references_and_redacts_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, html_image: bool,
) -> None:
    """渲染后的锚点、版面索引和插图与原图关联，正文仍遮盖凭据。"""
    stem = "token=overview"
    content = "Password: fixture-value|fixture-tail"
    relative_image = "images/0.png"
    image_ref = (
        f'<img src="{relative_image}">' if html_image else f"![]({relative_image})"
    )
    out = tmp_path / "out"
    page = _make_page(out, stem, f"{content}\n\n{image_ref}\n\n保留图后说明。")
    assert page.output_dir is not None
    source_image = page.output_dir / relative_image
    with Image.new("RGB", (5, 3), "blue") as figure:
        figure.save(source_image)
    page.layout_regions = [LayoutRegion((0, 0, 100, 50), "text", content)]
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(enable_refine=False),
    )
    pipeline = Pipeline(cfg)
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=page)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path],
    ))

    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    anchor = f"<!-- page: {page.image_path.name} -->"
    rendered = result.output_path.read_text(encoding="utf-8")
    expect_body = content.split(": ", 1)[0] + f": {pii.credential_placeholder}"
    copied, = (out / "images").iterdir()
    output_image = copied.relative_to(out).as_posix()
    assert stem not in output_image
    assert result.markdown.startswith(anchor + "\n")
    assert (out / ANCHORED_DOCUMENT_FILENAME).read_text("utf-8") == result.markdown
    assert anchor not in rendered
    assert rendered.splitlines()[::2] == [
        expect_body, image_ref.replace(relative_image, output_image), "保留图后说明。",
    ]
    assert (out / output_image).read_bytes() == source_image.read_bytes()
    layout = load_doc_layout(out)
    assert layout is not None
    assert layout.pages[0].filename == page.image_path.name
    assert [block.text for block in layout.pages[0].blocks] == [expect_body]


@pytest.mark.parametrize(("prefix", "value", "suffix"), [
    ("Password\u3000=\u3000", "fixture-value|fixture-tail", "\n\n保留说明。"),
    ('Password:\n  "', "fixture value", '" # 保留注释'),
    ('Field | Notes\n--- | ---\nOne cell\nPassword="', "fixture-value", " | 保留"),
    ('- intro\nA | B\n  --- | ---\nPassword: "', "prefix|suffix", '"'),
    ("password='", "fixture\\", "' make TARGET='demo'"),
    ("$$\na|b\n---|---\npassword=", "secret|suffix", "\n$$"),
    ("A|B\n---|---\n[^note]: Password: ", "sample|tail", ""),
    ("A|B\n---|---\n$$\nPassword: ", "sample|tail", "\n$$"),
    ('A|B\n---|---\n<img src="asset.png">\nPassword=', "fixture|tail", ""),
    ("A|B\n---|---\n</x-widget>\nPassword=", "fixture|tail", ""),
    ("A|B\n---|---\n<span>inline</span>\nPassword=", "fixture", "|column"),
])
@pytest.mark.parametrize("refine", [False, True])
async def test_structured_credential_in_actual_refine_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    prefix: str, value: str, suffix: str, *, refine: bool,
) -> None:
    """从 OCR 入口核对精修消息、prediction 和最终下载正文。"""
    out = tmp_path / "out"
    page = _make_page(out, "source", prefix + value + suffix)
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(
            provider="cloud", model="stub", api_key="fixture", enable_refine=refine,
            enable_prediction=True, enable_final_refine=False, enable_cache=False,
        ),
    )
    pii = PIIConfig(enable=True, ner_backend="none")
    expected = prefix + pii.credential_placeholder + suffix
    sent: list[tuple[str, str]] = []

    async def echo(
        *, messages: list[dict[str, str]], prediction: dict[str, str],
        **_kwargs: object,
    ) -> SimpleNamespace:
        prompt = "\n".join(m["content"] for m in messages if m["role"] == "user")
        sent.append((prompt, prediction["content"]))
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=prediction["content"]),
            finish_reason="stop",
        )])

    pipeline = Pipeline(cfg)
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=page)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path],
    ))
    send = AsyncMock(side_effect=echo)
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    result = await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    assert send.await_count == len(sent) == int(refine)
    for pair in sent:
        for text in pair:
            assert expected in text
            assert value not in text
    assert result.output_path.read_text(encoding="utf-8") == expected + "\n"


@pytest.mark.parametrize("marker", ["$$", "```sh"])
@pytest.mark.parametrize("overlap", [False, True])
@pytest.mark.parametrize(("with_ner", "long_table", "refine"), [
    (False, False, True), (True, False, True),
    (True, True, True), (False, False, False),
])
async def test_refine_keeps_block_context_across_ocr_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: str, *,
    overlap: bool, with_ner: bool, long_table: bool, refine: bool,
) -> None:
    """围栏内遮盖整个值，围栏关闭后跨页真实表格内的备注保留。"""
    out = tmp_path / "out"
    header = "A|B\n---|---"
    first = marker + "\n" + (header if overlap else "formula")
    second = header + "\npassword=fixture|confidentialtail"
    closing = marker.removesuffix("sh")
    last = "password=fixture|moretail\n" + closing + "\n\n" + header
    if long_table:
        last += "".join(f"\nrecord{i}|public measurement {i}" for i in range(120))
        monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1500)
    rows = "Apples|first row\nPears|second row"
    pages = [_make_page(out, f"page{i}", part) for i, part in enumerate(
        (first, second, last + "\n" + rows, rows + "\npassword=fixture|keep-note"),
    )]
    llm = LLMConfig(
        provider="cloud", model="stub", api_key="fixture",
        enable_refine=refine, enable_prediction=True, enable_final_refine=False,
        enable_cache=False, segment_overlap_lines=0,
    )
    pipeline = Pipeline(PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False), llm=llm,
    ))
    engine = MagicMock()
    engine.ocr = AsyncMock(side_effect=pages)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[p.image_path for p in pages],
    ))
    sent: list[str] = []

    async def echo(
        *, messages: list[dict[str, str]], prediction: dict[str, str], **_: object,
    ) -> SimpleNamespace:
        sent.extend(m["content"] for m in messages if m["role"] == "user")
        sent.append(prediction["content"])
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=prediction["content"]),
            finish_reason="stop",
        )])

    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", echo)
    _patch_detector(monkeypatch, ["Morgan Reed"])
    pii = PIIConfig(enable=True, ner_backend="spacy" if with_ner else "none")
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    if long_table:
        assert len(sent) > 2
    else:
        assert len(sent) == int(refine) * 2
    views = [result.output_path.read_text("utf-8")]
    if refine:
        views.extend(("\n".join(sent[::2]), "\n".join(sent[1::2])))
    for view in views:
        assert "confidentialtail" not in view
        assert "moretail" not in view
        assert f"password={pii.credential_placeholder}|keep-note" in view


@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("slides", [False, True])
async def test_generated_alias_and_real_author_across_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool, slides: bool,
) -> None:
    """经 OCR 入队、拼接和落盘后仍能区分作者与代号，缓存续跑复用相同的结果。"""
    word, person = "Project Orchid", "Morgan Reed"
    lines = [f"Project code: {word}", f"Author: {person}", f"Met {person}."]
    content = "\n\n".join(lines)
    pii = PIIConfig(
        enable=True, custom_sensitive_words=[CustomWord(word=word, code=person)],
    )
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(
            provider="cloud", model="stub", api_key="fixture", enable_refine=refine,
            enable_prediction=True, enable_final_refine=False, enable_cache=True,
        ),
    )

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.rfind(person)
            if start < 0:
                return ()
            return (EntityOccurrence(start, start + len(person), "person_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: MagicMock(
        detect=MagicMock(return_value=([person], [])),
    ))
    sent: list[str] = []

    async def echo(
        *, messages: list[dict[str, str]], prediction: dict[str, str], **_: object,
    ) -> SimpleNamespace:
        sent.extend(m["content"] for m in messages if m["role"] == "user")
        sent.append(prediction["content"])
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=prediction["content"]),
            finish_reason="stop",
        )])

    send = AsyncMock(side_effect=echo)
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    expected = [s.replace(person, pii.person_name_placeholder).replace(word, person)
                for s in lines]
    out = tmp_path / "out"
    for _ in range(2 if refine else 1):
        pipeline = Pipeline(cfg)
        page = _make_page(out, "source", content)
        if slides:
            with Image.new("RGB", page.image_size, "white") as slide:
                slide.save(page.image_path)
            page.geometry_image_path = page.image_path
            page.geometry_sha256 = hashlib.sha256(
                page.image_path.read_bytes(),
            ).hexdigest()
            page.coordinate_space = "input"
        page.layout_regions = [
            LayoutRegion((0, i * 20, 100, (i + 1) * 20), "text", line)
            for i, line in enumerate(lines)
        ]
        engine = MagicMock()
        engine.ocr = AsyncMock(return_value=page)
        pipeline.set_ocr_engine(engine)
        monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
            return_value=[page.image_path],
        ))
        result = await pipeline.process_many(
            tmp_path, out, llm=cfg.llm, pii=pii,
            ppt=PowerPointRestoreConfig(enable=slides, rectify=False),
        )
        assert result.output_path.read_text("utf-8").strip() == "\n\n".join(expected)
        if slides:
            ppt_layout = load_ppt_layout(out)
            assert ppt_layout is not None
            assert [r.content for r in ppt_layout.pages[0].regions] == expected
        else:
            layout = load_doc_layout(out)
            assert layout is not None
            assert [b.text for b in layout.pages[0].blocks] == expected
    if refine:
        send.assert_awaited_once()
        assert len(sent) == 2
        for payload in sent:
            assert person not in payload
            assert word not in payload
            assert expected[1] in payload
        caches = list((out / ".llm_cache_private_v2").glob("*/*.json"))
        assert caches
        assert all(person not in path.read_text("utf-8") for path in caches)
    else:
        send.assert_not_awaited()


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("overlap_lines", [0, 4])
async def test_streaming_refine_preserves_alias_and_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overlap_lines: int, *,
    fallback: bool,
) -> None:
    """默认分段长度遇到长行，成功回显和精修失败都能交付完整代号及其插图。"""
    word, code = "Project Orchid", "[图组]"
    intro = "".join(f"p{i:05d} " for i in range(200))
    line = (
        "".join(f"{i:05x} " for i in range(247)) + "abcd" + word
        + "".join(f" {i:05x}" for i in range(480))
    )
    caption = f"![{word}](images/0.png)"
    source = "\n\n".join([intro, line, caption])
    out = tmp_path / "out"
    page = _make_page(out, "source", source)
    assert page.output_dir is not None
    figure = page.output_dir / "images/0.png"
    with Image.new("RGB", (3, 5), "blue") as img:
        img.save(figure)
    llm = LLMConfig(
        provider="cloud", model="stub", api_key="fixture", enable_prediction=True,
        enable_cache=False, enable_final_refine=False,
        segment_overlap_lines=overlap_lines,
    )
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False), llm=llm,
    )
    pipeline = Pipeline(cfg)
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=page)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path],
    ))
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1500)
    requests: list[str] = []

    async def echo(*, prediction: dict[str, str], **_: object) -> SimpleNamespace:
        requests.append(prediction["content"])
        if fallback:
            raise RuntimeError("模拟精修失败")
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=prediction["content"]),
            finish_reason="stop",
        )])

    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", echo)
    pii = PIIConfig(enable=True, ner_backend="none",
                    custom_sensitive_words=[CustomWord(word=word, code=code)])
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert len(requests) >= 2
    assert all(word not in request and code not in request for request in requests)
    delivered = result.output_path.read_text("utf-8")
    copied, = (out / "images").iterdir()
    image_path = copied.relative_to(out).as_posix()
    expected = source.replace(word, code).replace("images/0.png", image_path)
    assert delivered == expected + "\n"
    assert (out / image_path).read_bytes() == figure.read_bytes()


@pytest.mark.parametrize("code", ["Figure", "[图组]"])
async def test_local_document_uses_one_original_for_all_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str,
) -> None:
    """切段处的代号、与姓名相交的显式词和图片文字均使用原文编辑及文件映射。"""
    name, word = "Morgan Stone", "Project Orchid"
    signature = f"Author: {name}"
    intro = " ".join(["introductory"] * 110)
    long_line = "abcde " * 247 + "abcd" + word + " lorem" * 480
    caption = f"![{word}](images/0.png)"
    source = "\n\n".join([intro, long_line, signature, caption])
    out = tmp_path / "out"
    page = _make_page(out, "source", source)
    assert page.output_dir is not None
    source_image = page.output_dir / "images/0.png"
    with Image.new("RGB", (6, 4), "blue") as image:
        image.save(source_image)
    page.layout_regions = [LayoutRegion((0, 0, 100, 50), "text", signature)]
    seen: list[str] = []

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            seen.append(text)
            return ()

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(enable_refine=False),
    )
    pii = PIIConfig(enable=True, custom_sensitive_words=[
        CustomWord(word=word, code=code),
        CustomWord(word=name.split()[0], code="Jordan"),
    ])
    pipeline = Pipeline(cfg)
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=page)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path],
    ))
    send = AsyncMock(side_effect=AssertionError("本地成稿不调用模型传输"))
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)

    result = await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    assert len(seen) == 2
    assert signature in seen[-1]
    assert word in seen[-1]
    copied, = (out / "images").iterdir()
    output_image = copied.relative_to(out).as_posix()
    expected = source.replace(word, code).replace(name, pii.person_name_placeholder)
    expected = expected.replace("images/0.png", output_image)
    assert result.output_path.read_text("utf-8") == expected + "\n"
    assert result.markdown.endswith(expected + "\n")
    assert (out / output_image).read_bytes() == source_image.read_bytes()
    layout = load_doc_layout(out)
    assert layout is not None
    assert [block.text for block in layout.pages[0].blocks] == [
        signature.replace(name, pii.person_name_placeholder),
    ]
    send.assert_not_awaited()


async def test_local_document_duplicate_report_avoids_unproven_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    """同页相同内容缺少重拍证据，保留原样且质量报告不发布正文摘录。"""
    private = "Morgan Reed"
    heading = f"## Author: {private}"
    cells = (private, "a second cell", "a third cell")
    row = "".join(f"<td>{cell}</td>" for cell in cells)
    table = f"<table><tr>{row}</tr></table>"
    paragraph = "Independent observations from the same synthetic sample. " * 8
    source = "\n\n".join([
        heading, paragraph, heading, paragraph, heading, "Different record.",
        table, "Separate the tables.", table,
    ])
    out = tmp_path / "outputs" / "out"
    page = _make_page(out, "source", source)
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(enable_refine=False),
    )
    pipeline = Pipeline(cfg)
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=page)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path],
    ))
    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    assert delivered.count("<table>") == 2
    assert delivered.count("## Author:") == 3
    saved = (out / ".quality_report.json").read_text("utf-8")
    issues = {issue["code"]: issue for issue in json.loads(saved)["issues"]}
    assert private not in saved
    assert issues["llm.final_duplicate_h2"]["metadata"] == {"count": 1}
    for code in ("llm.final_duplicate_table_removed", "llm.final_duplicate_h2_removed"):
        assert code not in issues

    manager = routes._get_manager()
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: out.parent, StorageArea.UPLOADS: tmp_path / "uploads",
    })
    monkeypatch.setattr(manager, "_storage", storage)
    task = Task(
        "offline-review", TaskStatus.COMPLETED, str(tmp_path), str(out), pii=pii,
    )
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    response = await api_client.get(f"/api/v1/tasks/{task.task_id}/quality")
    assert response.status_code == 200
    assert response.json() == json.loads(saved)


@pytest.mark.parametrize("same_record", [False, True])
async def test_local_page_overlap_is_decided_on_source_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, same_record: bool,
) -> None:
    """重复拍摄合并，只有联系方式和项目代号不同的两条记录独立保留。"""
    projects = ["Project Orchard", "Project Alpine"]
    phones = ["13800001111", "13800002222"]
    source_records = [
        f"项目：{project}\n电话：{phone}"
        for project, phone in zip(projects, phones, strict=True)
    ]
    out = tmp_path / "out"
    first = _make_page(out, "first", "开篇\n\n" + source_records[0])
    second = _make_page(
        out, "second", source_records[0 if same_record else 1] + "\n\n结束",
    )
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(enable_refine=False),
    )
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=project, code="P") for project in projects
    ])
    pipeline = Pipeline(cfg)
    engine = MagicMock()
    engine.ocr = AsyncMock(side_effect=[first, second])
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[first.image_path, second.image_path],
    ))
    result = await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    expected = source_records[0].replace(projects[0], "P").replace(
        phones[0], pii.phone_placeholder,
    )
    count = result.output_path.read_text("utf-8").count(expected)
    assert count == (1 if same_record else 2)


async def test_gap_warning_uses_published_filename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型返回的缺口只展开一次，结果和落盘警告都能按展示文件名定位。"""
    word, code = "Orchid", "Flower copy"
    out = tmp_path / "out"
    page = _make_page(out, "source", f"代号={word}")
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=word, code=code),
    ])
    cfg = PipelineConfig(
        ocr=OCRConfig(enable_content_crop=False),
        llm=LLMConfig(
            provider="cloud", model="stub", api_key="fixture", enable_prediction=True,
            enable_final_refine=False, enable_cache=False, enable_gap_fill=False,
        ),
    )
    pipeline = Pipeline(cfg)
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=page)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path],
    ))

    async def echo(*, prediction: dict[str, str], **_: object) -> SimpleNamespace:
        content = prediction["content"]
        alias = content.rsplit("=", 1)[1].strip()
        gap = (
            f'<!-- GAP: after_image={alias}.jpg, context_before="a", '
            'context_after="b" -->'
        )
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=content + "\n" + gap), finish_reason="stop",
        )])

    send = AsyncMock(side_effect=echo)
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    result = await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    send.assert_awaited_once()
    meta = load_doc_meta(out)
    assert meta is not None
    expected = [f"{code}.jpg"]
    for record in (result, meta):
        assert [gap.after_image for gap in record.gaps] == expected
        assert [
            w.params["after_image"] for w in record.warnings if w.code == "gap_unfilled"
        ] == expected


def _review_pipeline(
    pages: list[PageOCR], monkeypatch: pytest.MonkeyPatch, *,
    refine: bool = True, transform: Callable[[str], str] = str,
    overlap_lines: int = 0,
) -> tuple[Pipeline, LLMConfig, list[tuple[str, str]], MagicMock]:
    """从 OCR 到真实提示构造与传输参数，仅用本地回显替换传输。"""
    llm = LLMConfig(
        provider="cloud", model="stub", api_key="fixture", enable_refine=refine,
        enable_prediction=True, enable_cache=False, enable_final_refine=False,
        segment_overlap_lines=overlap_lines,
    )
    pipeline = Pipeline(PipelineConfig(
        llm=llm, ocr=OCRConfig(enable_content_crop=False),
    ))
    engine = MagicMock()
    engine.ocr = AsyncMock(side_effect=pages)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(pipeline, "_scan_task_images", AsyncMock(
        return_value=[page.image_path for page in pages],
    ))
    sent: list[tuple[str, str]] = []

    async def echo(
        *, messages: list[dict[str, str]], prediction: dict[str, str], **_: object,
    ) -> SimpleNamespace:
        text = prediction["content"]
        sent.append(("\n".join(m["content"] for m in messages), text))
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=transform(text)), finish_reason="stop",
        )])

    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", echo)
    return pipeline, llm, sent, engine


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("record", ["heading", "table", "html_table"])
@pytest.mark.parametrize("partial_layout", [False, True])
async def test_reply_context_redaction_survives_record_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
    ppt: bool, record: str, partial_layout: bool,
) -> None:
    """回复新增的上下文识别来源中的姓名，成稿和定位均须保留该次遮盖。"""
    name, trigger = "Rowan Alder", "met with the team"
    if record == "heading":
        source = f"## {name}\n\nNotes."
    elif record == "table":
        source = f"| Item | Value |\n| --- | --- |\n| member | {name} |"
    else:
        source = f"<table><tr><td>member</td><td>{name}</td></tr></table>"
    repeated = "Yes"
    source += f"\n\n{repeated}\n\nOther text.\n\n{repeated}"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if trigger in text and name in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(name)
            if trigger not in text or start < 0:
                return ()
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    layout_text = name[1:5] if partial_layout else name
    page.layout_regions = [
        LayoutRegion((0, i * 20, 200, (i + 1) * 20), "text", content)
        for i, content in enumerate((layout_text, repeated, repeated))
    ]
    pipeline, llm, sent, engine = _review_pipeline(
        [page], monkeypatch, transform=lambda text: f"{text}\n\n{trigger}",
    )
    llm.enable_cache = True
    pii = PIIConfig(enable=True, redact_person_name=True, redact_org_name=False)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert sent
    assert name not in result.markdown
    assert name not in result.output_path.read_text("utf-8")
    assert pii.person_name_placeholder in result.markdown
    layout = load_ppt_layout(out) if ppt else load_doc_layout(out)
    assert layout is None or name not in str(layout)
    assert (layout is None) is (ppt and partial_layout)
    if layout is not None:
        assert str(layout).count(repeated) == 2
        assert (pii.person_name_placeholder in str(layout)) is not partial_layout
    meta = load_doc_meta(out)
    assert meta is not None
    for warnings in (result.warnings, meta.warnings):
        assert any(w.code == "pii_reply_redaction_fallback" for w in warnings)
        assert (
            any(w.code == "pii_layout_unavailable" for w in warnings) is partial_layout
        )
    assert not list((out / ".llm_cache_private_v2").glob("*/*.json"))
    fresh = _make_page(out, "page", source)
    fresh.layout_regions = [
        LayoutRegion((0, i * 20, 200, (i + 1) * 20), "text", content)
        for i, content in enumerate((layout_text, repeated, repeated))
    ]
    engine.ocr = AsyncMock(return_value=fresh)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert len(sent) == 2
    assert name not in result.output_path.read_text("utf-8")
    if ppt and partial_layout:
        from pptx import Presentation

        from docrestore.output.exporters.pptx import PptxExporter

        exported = out / "checked.pptx"
        PptxExporter().export(result.output_path, out, exported)
        presentation = Presentation(str(exported))
        text = "\n".join(
            [str(shape.text) for slide in presentation.slides for shape in slide.shapes
             if shape.has_text_frame]
            + [cell.text for slide in presentation.slides for shape in slide.shapes
               if shape.has_table for row in shape.table.rows for cell in row.cells]
        )
        assert name not in text
        assert pii.person_name_placeholder in text
        assert text.count(repeated) == 2


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("block_failure", [False, True])
async def test_reply_redaction_ambiguous_source_blocks_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
    ppt: bool, partial: bool, block_failure: bool,
) -> None:
    """重复同形词或只匹配实体的一部分时，无法定位来源须阻止交付。"""
    name, trigger = "Rowan Alder", "met with the team"
    source = ("## Rowan\n\nNotes." if partial else
              f"## {name}\n\nThe {name} protocol is enabled.")

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if trigger in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(name)
            if start < 0 or trigger not in text:
                return ()
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    pipeline, llm, _, _ = _review_pipeline(
        [page], monkeypatch,
        transform=lambda text: (text.replace("## Rowan", f"## {name}", 1)
                                if partial else text) + f"\n\n{trigger}",
    )
    from docrestore.pipeline.pipeline import PrivateProcessingFailure

    with pytest.raises(PrivateProcessingFailure, match="pii_reply_mapping_ambiguous"):
        await pipeline.process_many(
            tmp_path, out, llm=llm,
            pii=PIIConfig(enable=True, block_cloud_on_detect_failure=block_failure),
            ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
        )
    assert not (out / "document.md").exists()
    report = json.loads((out / ".quality_report.json").read_text("utf-8"))
    assert name not in json.dumps(report)


async def test_ppt_reply_redaction_cannot_spread_to_another_slide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后页的新命中不能静默扩散到此前幻灯片中的同形词。"""
    name, trigger = "Rowan Alder", "met with the team"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if trigger in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(name)
            if start < 0 or trigger not in text:
                return ()
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    pages = [
        _make_page(out, "first", f"## {name}\n\nFirst slide."),
        _make_page(out, "second", f"## {name}\n\nSecond slide."),
    ]
    pipeline, llm, _, _ = _review_pipeline(
        pages, monkeypatch,
        transform=lambda text: (
            f"{text}\n\n{trigger}" if "Second slide" in text else text
        ),
    )
    from docrestore.pipeline.pipeline import PrivateProcessingFailure

    with pytest.raises(PrivateProcessingFailure, match="pii_reply_mapping_ambiguous"):
        await pipeline.process_many(
            tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
            ppt=PowerPointRestoreConfig(enable=True, rectify=False),
        )
    assert not (out / "document.md").exists()


async def test_final_reply_redaction_survives_document_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """整篇精修的新上下文识别来源标题，回退和最终记录校验仍保留遮盖。"""
    name, trigger = "Rowan Alder", "met with the team"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if trigger in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(name)
            if start < 0 or trigger not in text:
                return ()
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    calls = 0

    def transform(text: str) -> str:
        nonlocal calls
        calls += 1
        return f"{text}\n\n{trigger}" if calls > 1 else text

    out = tmp_path / "out"
    page = _make_page(out, "page", f"## {name}\n\nNotes.")
    page.layout_regions = [LayoutRegion((0, 0, 200, 20), "text", name)]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, transform=transform)
    llm.enable_final_refine = True
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
    )
    assert len(sent) >= 2
    assert name not in result.markdown
    assert PIIConfig().person_name_placeholder in result.markdown
    layout = load_doc_layout(out)
    assert layout is not None
    assert name not in str(layout)
    assert PIIConfig().person_name_placeholder in str(layout)
    assert any(w.code == "pii_reply_redaction_fallback" for w in result.warnings)


async def test_final_check_failure_keeps_already_discovered_source_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """最后检查同时发现来源编辑和无法使用的回复时，回退仍须遮盖。"""
    from docrestore.pipeline import pipeline as pipeline_mod
    from docrestore.privacy.patterns import RedactionSpan

    name = "Rowan Alder"
    line = f"## {name}"
    pii = PIIConfig(enable=True, ner_backend="none")
    config = PipelineConfig(llm=LLMConfig(enable_final_refine=False))
    pipeline = Pipeline(config)
    merger = IncrementalMerger(config.dedup)
    page = _make_page(tmp_path, "page", line)
    merger.add_page(page)
    source = merger.get_markdown()
    policy = CloudEgressPolicy(
        guard=PIIGuard(pii), pii_enabled=True, document_mode=True,
    )

    def incomplete(
        reply: RefinedResult, guard: PIIGuard | None, *,
        slide: bool = False, trusted_text: str = "",
    ) -> tuple[RefinedResult | None, bool]:
        del reply, guard, slide, trusted_text
        policy.reply_source_edits.append((
            line, RedactionSpan(
                3, len(line), "person_name", pii.person_name_placeholder,
            ),
        ))
        policy.entity_check_incomplete = True
        return None, True

    monkeypatch.setattr(pipeline_mod, "_check_untrusted_reply", incomplete)
    with egress_scope(policy):
        result = await pipeline._finalize_single_doc(
            merger, [], [RefinedResult(markdown=source)], [], tmp_path,
            None, None, _report, None, LLMCache(tmp_path / "cache", enabled=False),
            config.llm, pii_cfg=pii, local_document=False, block_cloud=True,
        )
    assert name not in result.output_path.read_text("utf-8")
    assert pii.person_name_placeholder in result.markdown
    assert any(w.code == "pii_entity_check_incomplete" for w in result.warnings)
    assert name not in repr(policy)


@pytest.mark.parametrize("encoded", [
    "Rowan&nbsp;Alder", "Rowan&#32;Alder", "Rowan%20Alder", "Rowan **Alder**",
    "ROWAN ALDER", "Rowan\u200b Alder",
])
async def test_formatted_known_reply_edit_cannot_leak_from_another_segment(
    tmp_path: Path, encoded: str,
) -> None:
    """已确认的实体若被另一段改成等价的展示格式，无法映回时须拒绝交付。"""
    from docrestore.pipeline.pipeline import PrivateProcessingFailure
    from docrestore.privacy.patterns import RedactionSpan

    name = "Rowan Alder"
    line = f"A colleague met {name} yesterday."
    start = line.index(name)
    pii = PIIConfig(enable=True, ner_backend="none")
    config = PipelineConfig(llm=LLMConfig(enable_final_refine=False))
    pipeline = Pipeline(config)
    merger = IncrementalMerger(config.dedup)
    merger.add_page(_make_page(tmp_path, "page", line))
    policy = CloudEgressPolicy(
        guard=PIIGuard(pii), pii_enabled=True, document_mode=True,
        reply_source_edits=[(
            line, RedactionSpan(
                start, start + len(name), "person_name", pii.person_name_placeholder,
            ),
        )],
    )
    refined = RefinedResult(markdown=merger.get_markdown().replace(name, encoded))
    with egress_scope(policy), pytest.raises(
        PrivateProcessingFailure, match="pii_reply_mapping_ambiguous",
    ):
        await pipeline._finalize_single_doc(
            merger, [], [refined], [], tmp_path, None, None, _report, None,
            LLMCache(tmp_path / "cache", enabled=False), config.llm,
            pii_cfg=pii, local_document=False, block_cloud=True,
        )
    assert not (tmp_path / "document.md").exists()


def test_known_reply_edit_does_not_match_a_longer_technical_word() -> None:
    """短姓名的大小写归一不能把技术词中的同形片段当成姓名。"""
    from docrestore.pipeline.pipeline import _protect_reply_source
    from docrestore.privacy.patterns import RedactionSpan

    line = "Member: Li"
    policy = CloudEgressPolicy(reply_source_edits=[(
        line, RedactionSpan(8, len(line), "person_name", "[name]"),
    )])
    text = "The client is online."
    with egress_scope(policy):
        assert _protect_reply_source(text) == text


async def test_late_reply_edit_survives_cross_segment_record_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后续跨段表格缺行触发整篇回退时，不得恢复先前新识别的姓名。"""
    from docrestore.processing.segmenter import StreamSegmentExtractor

    name, trigger = "Rowan Alder", "met with the team"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if trigger in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(name)
            if start < 0 or trigger not in text:
                return ()
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    rows = [f"<tr><td>record {i}</td><td>value {i}</td></tr>\n" for i in range(60)]
    victim = rows[45]
    out = tmp_path / "out"
    page = _make_page(
        out, "page", f"## {name}\n\n<table>\n" + "".join(rows) + "</table>",
    )

    def transform(text: str) -> str:
        return f"{text}\n{trigger}" if name in text else text.replace(victim, "")

    def cut(self: object, text: str, offset: int, target: int) -> int:
        del self, target
        boundary = text.index(rows[30]) + len(rows[30])
        return boundary if offset < boundary else len(text)

    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 500)
    monkeypatch.setattr(StreamSegmentExtractor, "_find_cut_position", cut)
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, transform=transform)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
    )
    assert len(sent) >= 2
    assert name not in result.output_path.read_text("utf-8")
    assert victim.strip() in result.markdown
    assert any(w.code == "pii_reply_redaction_fallback" for w in result.warnings)
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)


@pytest.mark.parametrize("trigger_first", [False, True])
@pytest.mark.parametrize("partial_layout", [False, True])
async def test_cross_page_context_edits_only_affected_layout_regions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
    trigger_first: bool, partial_layout: bool,
) -> None:
    """相邻页上下文新增姓名编辑时，重复的无关区域仍能定位。"""
    name, trigger, repeated = "Rowan Alder", "met with the team", "Yes"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if trigger in text and name in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(name)
            if start < 0 or trigger not in text:
                return ()
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    body = f"{name}\n\n{repeated}\n\nOther.\n\n{repeated}"
    texts = (trigger, body) if trigger_first else (body, trigger)
    pages = [_make_page(out, f"page{i}", text) for i, text in enumerate(texts)]
    name_index = int(trigger_first)
    pages[name_index].layout_regions = [
        LayoutRegion((0, i * 20, 200, (i + 1) * 20), "text", content)
        for i, content in enumerate((name, repeated, repeated))
    ]
    if partial_layout:
        pages[name_index].layout_regions.append(
            LayoutRegion((0, 80, 200, 100), "text", "Contact Rowan"),
        )
    pipeline, llm, _, _ = _review_pipeline(pages, monkeypatch)
    pii = PIIConfig(enable=True)
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert name not in result.markdown
    layout = load_doc_layout(out)
    assert layout is not None
    assert [block.text for block in layout.pages[name_index].blocks] == [
        pii.person_name_placeholder, repeated, repeated,
    ]
    assert (
        any(w.code == "pii_layout_unavailable" for w in result.warnings)
        is partial_layout
    )


async def test_refined_document_retains_checked_repeated_layout_regions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """其他区域有脱敏编辑时，两个重复文字块仍能分别定位。"""
    repeated, email = "Yes", "person@example.org"
    out = tmp_path / "out"
    page = _make_page(
        out, "page", f"{repeated}\n\nOther text.\n\n{repeated}\n\n{email}",
    )
    page.layout_regions = [
        LayoutRegion((0, i * 20, 200, (i + 1) * 20), "text", content)
        for i, content in enumerate((repeated, repeated, email))
    ]
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch)
    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert result.markdown.count(repeated) == 2
    layout = load_doc_layout(out)
    assert layout is not None
    assert [block.text for block in layout.pages[0].blocks] == [
        repeated, repeated, pii.email_placeholder,
    ]
    assert not any(w.code == "pii_layout_unavailable" for w in result.warnings)


@pytest.mark.parametrize("sensitive", [False, True])
async def test_local_document_retains_identical_layout_occurrences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, sensitive: bool,
) -> None:
    """本地成稿中同文区域逐次保留，重复署名均已遮盖时不应误报。"""
    name = "Avery Vale"
    paragraph = f"Author: {name}" if sensitive else "An identical paragraph."
    out = tmp_path / "out"
    page = _make_page(out, "page", f"{paragraph}\n\n{paragraph}")
    page.layout_regions = [
        LayoutRegion((0, i * 20, 200, (i + 1) * 20), "text", paragraph)
        for i in range(2)
    ]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=False)
    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)

    expected = f"Author: {pii.person_name_placeholder}" if sensitive else paragraph
    assert result.markdown.count(expected) == 2
    assert not result.entity_check_incomplete
    assert not sent
    layout = load_doc_layout(out)
    assert layout is not None
    assert [block.text for block in layout.pages[0].blocks] == [expected, expected]
    assert not any(w.code == "pii_layout_unavailable" for w in result.warnings)
    if sensitive:
        assert name not in result.markdown
        assert name not in (out / DOC_LAYOUT_FILENAME).read_text("utf-8")


@pytest.mark.parametrize("refine", [False, True])
async def test_document_reports_unprojectable_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """局部版面跨入姓名编辑时，结果和语义 sidecar 均报告定位缺失。"""
    name = "Rowan Alder"
    source = f"A colleague met {name} yesterday."

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if source in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(source)
            if start < 0:
                return ()
            start += source.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", name[1:5])]
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=refine)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
    )
    meta = load_doc_meta(out)
    assert meta is not None
    for warnings in (result.warnings, meta.warnings):
        assert any(w.code == "pii_layout_unavailable" and w.params == {"count": 1}
                   for w in warnings)
    assert name not in result.output_path.read_text("utf-8")
    layout = load_doc_layout(out)
    assert layout is None or not layout.pages[0].blocks


@pytest.mark.parametrize("ppt", [False, True])
async def test_disabled_privacy_ignores_stale_layout_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool,
) -> None:
    """复用 OCR 页但关闭隐私时，不得沿用旧任务的定位降级标记。"""
    out = tmp_path / "out"
    text = "Ordinary content."
    page = _make_page(out, "page", text)
    page.layout_regions = [LayoutRegion((0, 0, 200, 20), "text", text)]
    page.pii_layout_unavailable = True
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    layout = load_ppt_layout(out) if ppt else load_doc_layout(out)
    assert layout is not None
    assert text in str(layout)
    assert not any(w.code == "pii_layout_unavailable" for w in result.warnings)


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_disabled_privacy_ignores_stale_entity_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool, refine: bool,
) -> None:
    """关闭隐私时不能继承旧页的失败状态或因此停用精修。"""
    out = tmp_path / "out"
    page = _make_page(out, "page", "Ordinary content for this document.")
    page.pii_check_incomplete = True
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert bool(sent) is refine
    assert not any(w.code == "pii_entity_check_incomplete" for w in result.warnings)


@pytest.mark.parametrize("refine", [False, True])
async def test_enabled_privacy_still_reports_entity_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """启用隐私时，不完整状态仍须报告并阻断精修传输。"""
    out = tmp_path / "out"
    page = _make_page(out, "page", "Ordinary content for this document.")
    page.pii_check_incomplete = True
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert not sent
    assert any(w.code == "pii_entity_check_incomplete" for w in result.warnings)


@pytest.mark.parametrize("ppt", [False, True])
async def test_late_ner_occurrence_is_checked_without_masking_homonym(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool,
) -> None:
    """首窗以后的新实体按出现位置保护，同形技术术语保持原位。"""
    name = "Rowan Alder"
    person_context = f"A colleague met {name} yesterday."
    technical_context = f"The {name} protocol is enabled."

    class ContextDetector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(person_context)
            if start < 0:
                return ()
            start += person_context.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if person_context in text else [], [])

    detector = ContextDetector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _models: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _models: detector)
    out = tmp_path / "out"
    pages = [
        _make_page(out, f"page{i}", f"Page {i}\n\n" + "Ordinary text.\n" * 160)
        for i in range(5)
    ]
    pages.append(_make_page(out, "late", f"{person_context}\n\n{technical_context}"))
    pages[-1].layout_regions = [
        LayoutRegion((0, 0, 300, 20), "text", person_context),
        LayoutRegion((0, 20, 300, 40), "text", technical_context),
    ]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch)
    pii = PIIConfig(enable=True, redact_person_name=True, redact_org_name=False)

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert sent
    for prompt, prediction in sent:
        assert person_context not in prompt
        assert person_context not in prediction
    assert person_context not in result.output_path.read_text("utf-8")
    assert technical_context in result.output_path.read_text("utf-8")
    assert any(technical_context in prediction for _, prediction in sent)
    if ppt:
        layout = load_ppt_layout(out)
        assert layout is not None
        values = [region.content for region in layout.pages[-1].regions]
    else:
        doc_layout = load_doc_layout(out)
        assert doc_layout is not None
        values = [block.text for block in doc_layout.pages[-1].blocks]
    assert person_context not in values
    assert technical_context in values


@pytest.mark.parametrize("ppt", [False, True])
async def test_model_reply_is_checked_before_cache_and_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool,
) -> None:
    """模型追加的新实体按位置检查，缓存及续跑不能引入新明文。"""
    name = "Rowan Alder"
    person_context = f"A colleague met {name} yesterday."
    technical_context = f"The {name} protocol is enabled."

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if person_context in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(person_context)
            if start < 0:
                return ()
            start += person_context.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", "Stable source content.")
    pipeline, llm, sent, engine = _review_pipeline(
        [page], monkeypatch,
        transform=lambda text: f"{text}\n\n{person_context}\n\n{technical_context}",
    )
    llm.enable_cache = True
    pii = PIIConfig(enable=True, redact_person_name=True, redact_org_name=False)
    options = PowerPointRestoreConfig(enable=ppt, rectify=False)
    for _ in range(2):
        fresh = _make_page(out, "page", "Stable source content.")
        engine.ocr = AsyncMock(return_value=fresh)
        result = await pipeline.process_many(
            tmp_path, out, llm=llm, pii=pii, ppt=options,
        )
        delivered = result.output_path.read_text("utf-8")
        assert person_context not in delivered
        assert technical_context in delivered
    assert len(sent) == 1
    files = list((out / ".llm_cache_private_v2").glob("*/*.json"))
    assert files
    assert all(person_context not in path.read_text("utf-8") for path in files)


async def test_legacy_cache_is_not_a_private_output(
    tmp_path: Path,
) -> None:
    """旧明文缓存留给用户，脱敏重跑在任何写入前拒绝复用目录。"""
    from docrestore.pipeline.quality_report import validate_private_output_tree

    cache = tmp_path / "nested" / ".llm_cache"
    cache.mkdir(parents=True)
    stale = cache / "seg_stale.json"
    original = '{"markdown": "Sensitive cached material"}'
    stale.write_text(original, encoding="utf-8")
    with pytest.raises(ValueError, match="脱敏任务不能复用"):
        validate_private_output_tree(tmp_path)
    assert stale.read_text("utf-8") == original


@pytest.mark.parametrize("ppt", [False, True])
async def test_private_resume_ignores_file_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool,
) -> None:
    """正文和幻灯片续跑均不从缓存目录内的软链接读取或覆盖目录外文件。"""
    source = "Synthetic source content."
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    pipeline, llm, sent, engine = _review_pipeline([page], monkeypatch)
    llm.enable_cache = True
    pii = PIIConfig(enable=True, ner_backend="none")
    options = PowerPointRestoreConfig(enable=ppt, rectify=False)
    first = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii, ppt=options)
    paths = list((out / ".llm_cache_private_v2").glob("*/*.json"))
    assert len(paths) == 1
    path = paths[0]
    outside = tmp_path / "outside.json"
    original = path.read_text("utf-8")
    outside.write_text(original, encoding="utf-8")
    path.unlink()
    path.symlink_to(outside)

    engine.ocr = AsyncMock(return_value=_make_page(out, "page", source))
    resumed = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii, ppt=options)

    assert len(sent) == 2
    assert resumed.markdown == first.markdown
    assert path.is_symlink()
    assert outside.read_text("utf-8") == original


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("private", [False, True])
async def test_ocr_fallback_log_respects_private_source_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, ppt: bool, private: bool,
) -> None:
    """隐私任务仍报告 OCR 回退，但不能在日志中泄露来源文件名。"""
    marker = "SYNTHETIC_PRIVATE_FILENAME"
    out = tmp_path / "out"
    page = _make_page(out, marker, "Synthetic document.")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=private, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert result.markdown
    assert "回退使用 raw_text" in caplog.text
    assert (marker in caplog.text) is not private


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("failure", ["incomplete", "publish", "tombstone", "cleanup"])
async def test_geometry_warning_respects_private_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, ppt: bool, private: bool, failure: str,
) -> None:
    """几何异常对隐私任务仅报告页序号，非隐私任务保留文件名和异常。"""
    marker = "SYNTHETIC_PRIVATE_FILENAME"
    error = "SYNTHETIC_PRIVATE_EXCEPTION"
    out = tmp_path / "out"
    page = _make_page(out, marker, "Synthetic document.")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    monkeypatch.setattr(pipeline_mod, "_engine_provides_geometry", lambda _: True)

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(error)

    if failure == "incomplete":
        page.geometry_sha256 = None
    elif failure in {"publish", "tombstone"}:
        monkeypatch.setattr(pipeline_mod, "publish_geometry_reference", fail)
        if failure == "tombstone":
            monkeypatch.setattr(
                pipeline_mod, "publish_unavailable_geometry_reference", fail,
            )
    else:
        monkeypatch.setattr(pipeline_mod, "remove_legacy_geometry_image", fail)

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=private, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert result.markdown
    records = [
        rec for rec in caplog.records if rec.name == pipeline_mod.__name__
        and ("geometry" in rec.getMessage() or "清理旧 OCR" in rec.getMessage())
    ]
    assert records
    geometry_log = "\n".join(caplog.handler.format(rec) for rec in records)
    assert (marker in geometry_log) is not private
    if failure != "incomplete":
        assert (error in geometry_log) is not private
    if failure == "tombstone":
        assert len(records) == 2


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("private", [False, True])
async def test_quality_report_log_respects_private_output_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, ppt: bool, private: bool,
) -> None:
    marker = "SYNTHETIC_PRIVATE_OUTPUT_DIR"
    out = tmp_path / marker
    page = _make_page(out, "page", "Synthetic document.")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    caplog.set_level(logging.INFO)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=private, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert result.markdown
    assert "质量报告写入" in caplog.text
    assert (marker in caplog.text) is not private


@pytest.mark.parametrize("private", [False, True])
async def test_code_input_geometry_errors_respect_private_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, private: bool,
) -> None:
    marker = "SYNTHETIC_PRIVATE_FILENAME"
    error = "SYNTHETIC_PRIVATE_EXCEPTION"
    out = tmp_path / "out"
    page = _make_page(out, marker, "Synthetic document.")
    pipeline = Pipeline(PipelineConfig())

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(error)

    monkeypatch.setattr(pipeline_mod, "publish_geometry_reference", fail)
    monkeypatch.setattr(pipeline_mod, "publish_unavailable_geometry_reference", fail)
    queue: asyncio.Queue[PageOCR | None] = asyncio.Queue()
    await pipeline._publish_ocr_page(
        page=page, original_image=page.image_path, ocr_input=page.image_path,
        output_dir=out, engine_geometry_references=False,
        input_geometry_references=True,
        cleaner=OCRCleaner(), sidebar=None,
        guard=PIIGuard(PIIConfig(enable=True, ner_backend="none")) if private else None,
        quality=None, controller=RateController(), pages_ref=[], queue=queue,
        report_fn=_report, started_at=0.0, current=1, total=1,
    )
    assert await queue.get() is page
    records = [
        rec for rec in caplog.records if rec.name == pipeline_mod.__name__
        and "geometry" in rec.getMessage()
    ]
    assert len(records) == 2
    geometry_log = "\n".join(caplog.handler.format(rec) for rec in records)
    assert (marker in geometry_log) is not private
    assert (error in geometry_log) is not private


@pytest.mark.parametrize("ppt", [False, True])
async def test_detector_failure_in_model_reply_stops_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool,
) -> None:
    """回复中途检查失败时回退已检查来源，不能写缓存或掩盖未完成状态。"""
    marker = "synthetic detector failure"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if marker in text:
                raise NERUnavailableError("fixture")
            return ()

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", "Stable source content.")
    pipeline, llm, sent, _ = _review_pipeline(
        [page], monkeypatch, transform=lambda text: f"{text}\n\n{marker}",
    )
    llm.enable_cache = True
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert len(sent) == 1
    assert marker not in result.output_path.read_text("utf-8")
    assert any(w.code == "pii_entity_check_incomplete" for w in result.warnings)
    assert not list((out / ".llm_cache_private_v2").glob("*/*.json"))


@pytest.mark.parametrize("ppt", [False, True])
async def test_later_page_detection_failure_blocks_subsequent_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool,
) -> None:
    """首窗成功不掩盖后续来源检查失败，已有发送与后续阻断分别核验。"""
    marker = "synthetic later failure"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if marker in text:
                raise NERUnavailableError("fixture")
            return ()

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    pages = [
        _make_page(out, f"page{i}", f"Page {i}\n\n" + "Ordinary text.\n" * 160)
        for i in range(7)
    ]
    pages.append(_make_page(out, "failure", marker))
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert sent
    assert all(marker not in field for pair in sent for field in pair)
    assert any(w.code == "pii_entity_check_incomplete" for w in result.warnings)


async def test_ppt_unprojectable_redaction_exports_checked_vertical_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """区域切入实体替换范围时不交付半个姓名，实际 PPTX 使用已检查正文。"""
    from pptx import Presentation

    from docrestore.output.exporters.pptx import PptxExporter

    name = "Rowan Alder"
    source = f"A colleague met {name} yesterday."

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if source in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(source)
            if start < 0:
                return ()
            start += source.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", name[1:5])]
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
        ppt=PowerPointRestoreConfig(enable=True, rectify=False),
    )
    assert any(w.code == "pii_layout_unavailable" for w in result.warnings)
    exported = out / "checked.pptx"
    PptxExporter().export(result.output_path, out, exported)
    presentation = Presentation(str(exported))
    text = "\n".join(
        str(shape.text) for slide in presentation.slides for shape in slide.shapes
        if shape.has_text_frame
    )
    assert name not in text
    assert PIIConfig().person_name_placeholder in text


@pytest.mark.parametrize("refine", [False, True])
async def test_distinct_sensitive_table_records_survive_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """来源值不同的两张长表遮盖后相同，不能仅凭相似度删除。"""
    phones = ("13800000001", "13800000002")
    rows = "".join(
        f"<tr><td>Item {i}</td><td>measurement {i} units</td></tr>"
        for i in range(18)
    )
    tables = [
        f"<table>{rows}<tr><td>Contact</td><td>{phone}</td></tr></table>"
        for phone in phones
    ]
    out = tmp_path / "out"
    pages = [_make_page(out, f"p{i}", table) for i, table in enumerate(tables)]
    pipeline, llm, _, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    assert delivered.count("<table>") == len(tables)
    assert delivered.count(pii.phone_placeholder) == len(tables)
    assert all(phone not in delivered for phone in phones)


@pytest.mark.parametrize("refine", [False, True])
async def test_distinct_long_tables_survive_distinct_temporary_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """长表只有关键值不同且替换成不同临时代号时，仍交付两张来源表。"""
    names = ("Project Orchard", "Project Alpine")
    aliases = ("TEMP-A", "TEMP-B")
    rows = "".join(
        f"<tr><td>Item {i}</td><td>measurement {i} units</td></tr>"
        for i in range(18)
    )
    tables = [
        f"<table>{rows}<tr><td>Approval</td><td>{name}</td></tr></table>"
        for name in names
    ]
    out = tmp_path / "out"
    pages = [_make_page(out, f"p{i}", table) for i, table in enumerate(tables)]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=name, code=alias)
        for name, alias in zip(names, aliases, strict=True)
    ])
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    assert delivered.count("<table>") == 2
    assert all(delivered.count(alias) == 1 for alias in aliases)
    assert all(name not in delivered for name in names)
    assert all(name not in part for name in names for event in sent for part in event)


@pytest.mark.parametrize("refine", [False, True])
async def test_plain_document_preserves_distinct_source_tables_and_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """不脱敏时，关键值不同的相似来源表不能被全文去重吞掉。"""
    from docrestore.output.markdown_refs import rendered_images

    rows = "".join(
        f"<tr><td>Item {i}</td><td>measurement {i} units</td></tr>"
        for i in range(18)
    )
    first = f"<table>{rows}<tr><td>Approval</td><td>TEAM-A</td></tr></table>"
    second = f"<table>{rows}<tr><td>Approval</td><td>TEAM-B</td></tr></table>"
    out = tmp_path / "out"
    page = _make_page(out, "source", (
        f"{first}\n\nFirst note.\n\n{second}\n\nSecond note.\n\n{first}\n\n"
        "![figure](source_OCR/images/0.png)"
    ))
    assert page.output_dir is not None
    source_image = page.output_dir / "images" / "0.png"
    with Image.new("RGB", (12, 8), "blue") as image:
        image.save(source_image)
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert bool(sent) is refine
    assert delivered.count(first) == 2
    assert delivered.count(second) == 1
    assert "First note." in delivered
    assert "Second note." in delivered
    images = [path for _, path in rendered_images(delivered)]
    assert len(images) == 1
    assert (out / images[0]).read_bytes() == source_image.read_bytes()
    if refine:
        report = json.loads((out / ".quality_report.json").read_text("utf-8"))
        assert any(issue["code"] == "llm.final_duplicate_table_unverified"
                   for issue in report["issues"])


async def test_plain_no_refine_restores_source_when_cleanup_drops_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非隐私直接成稿的后处理不能静默删除来源记录。"""
    from docrestore.pipeline import pipeline as pipeline_mod

    target = "This distinct observation must remain in the document."
    out = tmp_path / "out"
    page = _make_page(out, "source", f"First paragraph.\n\n{target}\n\nLast paragraph.")
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=False)
    monkeypatch.setattr(
        pipeline_mod, "strip_residual_ui_noise",
        lambda text: (text.replace(target, ""), 1),
    )
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    assert not sent
    assert target in result.output_path.read_text("utf-8")
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)


@pytest.mark.parametrize("refine", [False, True])
async def test_plain_document_preserves_distinct_source_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """相同标题与前缀并不能证明来源中的两个章节为同一记录。"""
    out = tmp_path / "out"
    source = (
        "## Status\n\nCommon opening.\n\n"
        "## Status\n\nCommon opening.\n\nAdditional independent observation.\n"
    )
    page = _make_page(out, "source", source)
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=refine)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert delivered.count("## Status") == 2
    assert "Additional independent observation." in delivered
    if refine:
        report = json.loads((out / ".quality_report.json").read_text("utf-8"))
        assert any(issue["code"] == "llm.final_duplicate_h2_unverified"
                   for issue in report["issues"])


@pytest.mark.parametrize("kind", ["phone", "name"])
@pytest.mark.parametrize("shape", ["single_page", "adjacent_pages"])
async def test_refinement_preserves_distinct_long_heading_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, kind: str, shape: str,
) -> None:
    """长 H2 记录仅关键字段不同时，遮盖和模型回显不能合并来源记录。"""
    if kind == "phone":
        values = ("13800001111", "13800002222")
        label = "联系方式"
        pii = PIIConfig(enable=True, ner_backend="none")
        placeholder = pii.phone_placeholder
    else:
        values = ("Rowan Alder", "Morgan Birch")
        label = "Author"
        _patch_detector(monkeypatch, list(values))
        pii = _pii()
        placeholder = pii.person_name_placeholder
    filler = "\n".join(
        f"共同说明第 {i} 项经过验证且按固定顺序保存。" for i in range(36)
    )
    sections = [f"## 巡检记录\n\n{filler}\n\n{label}: {value}" for value in values]
    out = tmp_path / "out"
    if shape == "single_page":
        pages = [_make_page(out, "first", "\n\n".join(sections))]
    else:
        pages = [_make_page(out, f"page{i}", section)
                 for i, section in enumerate(sections)]
    # 把两个长章节放进同一次模拟请求，覆盖模型看到两个相同占位符的情况。
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _self: 12000)
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch)
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text(encoding="utf-8")
    assert sent
    assert max(prediction.count(placeholder) for _, prediction in sent) == 2
    assert delivered.count("## 巡检记录") == 2
    assert delivered.count(placeholder) == 2
    assert all(value not in delivered for value in values)
    assert all(
        value not in part for value in values for event in sent for part in event
    )


@pytest.mark.parametrize("kind", ["phone", "name"])
@pytest.mark.parametrize(
    "change", ["drop", "replace", "move", "hidden", "code", "prose"],
)
async def test_plain_refinement_preserves_conflicting_source_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, kind: str, change: str,
) -> None:
    """无脱敏精修不得保留标题却丢失或移动不同记录的字段。"""
    values = (("13800001111", "13800002222") if kind == "phone"
              else ("Rowan Alder", "Morgan Birch"))
    label = "Contact" if kind == "phone" else "Author"
    first, second = (f"{label}: {value}" for value in values)
    filler = "\n".join(f"共同说明第 {i} 项。" for i in range(36))
    sections = [f"## 记录\n\n{filler}\n\n{field}" for field in (first, second)]
    out = tmp_path / "out"
    page = _make_page(out, "page", "\n\n".join(sections))
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _self: 12000)

    def transform(text: str) -> str:
        if change == "drop":
            return text.replace(second, "")
        if change == "replace":
            return text.replace(second, first)
        if change == "move":
            return text.replace(second, "").replace(first, f"{first}\n\n{second}", 1)
        if change == "hidden":
            return text.replace(second, "") + f"\n\n<div hidden>\n\n{second}\n\n</div>"
        if change == "code":
            return text.replace(second, "") + f"\n\n```text\n{second}\n```"
        return text.replace("共同说明第 0 项。", "普通说明第 0 项。")

    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, transform=transform)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert sent
    assert any(first in prediction and second in prediction for _, prediction in sent)
    assert delivered.count("## 记录") == 2
    assert delivered.count(first) == delivered.count(second) == 1
    fallback = any(
        w.code == "pii_record_preservation_fallback" for w in result.warnings
    )
    assert fallback is (change != "prose")
    if change == "prose":
        assert "普通说明第 0 项。" in delivered


async def test_plain_final_refinement_cannot_drop_conflicting_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """整篇精修保留两个标题但删去一个字段时，同样回退并报告。"""
    from docrestore.llm.prompts import FINAL_REFINE_SYSTEM_PROMPT

    first, second = "Contact: 13800001111", "Contact: 13800002222"
    filler = "\n".join(f"共同说明第 {i} 项。" for i in range(36))
    sections = [f"## 记录\n\n{filler}\n\n{field}" for field in (first, second)]
    out = tmp_path / "out"
    page = _make_page(out, "page", "\n\n".join(sections))
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _self: 12000)
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch)
    llm.enable_final_refine = True
    llm.enable_cache = True
    final_requests = 0

    async def send(
        *, messages: list[dict[str, str]], prediction: dict[str, str], **_: object,
    ) -> SimpleNamespace:
        nonlocal final_requests
        content = prediction["content"]
        if messages[0]["content"] == FINAL_REFINE_SYSTEM_PROMPT:
            final_requests += 1
            content = content.replace(second, "")
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=content), finish_reason="stop",
        )])

    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert final_requests > 0
    assert delivered.count("## 记录") == 2
    assert delivered.count(first) == delivered.count(second) == 1
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)
    assert not list((out / ".llm_cache").glob("final_*.json"))


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("damage", [
    "swap", "drop_image", "drop_value", "after_table", "in_formula",
])
async def test_model_cannot_reassign_source_records_or_lose_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool, damage: str,
) -> None:
    """从模型实际收到的正文制造缺失，下载稿与 ZIP 中的记录及原图须恢复。"""
    from docrestore.output.markdown_refs import rendered_images

    out = tmp_path / "out"
    values = ("Station Alder", "Station Cedar")
    tables = tuple(f"<table><tr><td>{value}</td></tr></table>" for value in values)
    records = [f"## Entry\n\n{table}\n\n{value}"
               for table, value in zip(tables, values, strict=True)]
    figure = "![curve](images/7.png)"
    if damage == "after_table":
        records[0] = records[0].replace(tables[0], tables[0] + "\n" + figure)
    else:
        records.insert(1, figure)
    page = _make_page(out, "frame", "\n\n".join(records))
    assert page.output_dir is not None
    crop = page.output_dir / "images/7.png"
    with Image.new("RGB", (4, 6), "navy") as picture:
        picture.save(crop)

    def damage_reply(body: str) -> str:
        if damage == "swap":
            switched = body.replace(tables[0], "TABLE_SLOT")
            switched = switched.replace(tables[1], tables[0])
            return switched.replace("TABLE_SLOT", tables[1])
        if damage == "in_formula":
            return re.sub(r"!\[curve\]\([^)]+\)", r"$\\text{\g<0>}$", body)
        if damage in ("drop_image", "after_table"):
            return re.sub(r"!\[curve\]\([^)]+\)", "", body)
        return body.replace("\n\n" + values[1], "")

    pipeline, llm, sent, _ = _review_pipeline(
        [page], monkeypatch, transform=damage_reply,
    )
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=PIIConfig(
        enable=private, ner_backend="none",
    ))
    assert any(damage_reply(prediction) != prediction for _, prediction in sent)
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)
    payload = routes._build_result_zip_bytes(out, [])
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        body = archive.read("document.md").decode()
        _, first, second = body.split("## Entry")
        for section, table, value in zip((first, second), tables, values, strict=True):
            assert table in section
            assert value in section.split("</table>", 1)[1]
        (_, reference), = rendered_images(first)
        assert archive.read(reference) == crop.read_bytes()


@pytest.mark.parametrize("ppt", [False, True])
async def test_private_metadata_failure_withholds_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, ppt: bool,
) -> None:
    from docrestore.pipeline.quality_report import document_delivery_ready

    out = tmp_path / "out"
    page = _make_page(out, "frame", "Public source text.")
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=False)
    marker = "synthetic private path"
    monkeypatch.setattr("docrestore.output.doc_meta_sidecar.write_doc_meta",
                        MagicMock(side_effect=OSError(marker)))
    with pytest.raises(RuntimeError, match="pii_metadata_write_failed"):
        await pipeline.process_many(
            tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
            ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
        )
    assert not sent
    assert not (out / "document.md").exists()
    assert not document_delivery_ready(out, private=True, registered=True)
    report = (out / ".quality_report.json").read_text()
    assert "pii_metadata_write_failed" in report
    assert marker not in report
    assert marker not in caplog.text


async def test_missing_source_crop_is_reported_once_without_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    out = tmp_path / "out"
    figure = "![plot](images/27.png)"
    page = _make_page(out, "SensitiveSourceName", f"## Results\n\n{figure}\n\n{figure}")
    pii = PIIConfig(enable=True, ner_backend="none")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: out.parent, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("missing-figure", TaskStatus.COMPLETED, str(tmp_path),
                str(out), pii=pii)
    task.results = [result]
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    response = await api_client.get(f"/api/v1/tasks/{task.task_id}/quality")
    assert response.status_code == 200
    assert page.image_path.stem not in response.text
    saved = json.loads((out / ".quality_report.json").read_text())
    for report in (saved, response.json()):
        issue, = [item for item in report["issues"]
                  if item["code"] == "render.source_image_missing"]
        assert issue["metadata"] == {"page_number": 1, "count": 1}


@pytest.mark.parametrize("ppt", [False, True])
async def test_private_layout_write_failure_reports_page_and_keeps_checked_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, ppt: bool,
) -> None:
    out = tmp_path / "out"
    text = "Public description."
    page = _make_page(out, "frame", text)
    page.layout_regions = [LayoutRegion((0, 10, 100, 30), "text", text)]
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    module = "ppt_layout.write_ppt_layout" if ppt else "layout_sidecar.write_doc_layout"
    marker = "PrivateFixturePath"
    monkeypatch.setattr("docrestore.output." + module,
                        MagicMock(side_effect=OSError(marker)))
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert text in result.markdown
    meta = load_doc_meta(out)
    assert meta is not None
    for warnings in (result.warnings, meta.warnings):
        assert any(w.code == "pii_layout_unavailable" and w.params == {"count": 1}
                   for w in warnings)
    assert marker not in caplog.text


async def test_plain_final_refinement_discards_incomplete_existing_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧整篇缓存若丢失独立字段，续跑时回退并移除该缓存。"""
    first, second = "Contact: 13800001111", "Contact: 13800002222"
    filler = "\n".join(f"共同说明第 {i} 项。" for i in range(36))
    sections = [f"## 记录 {i}\n\n{filler}\n\n{field}"
                for i, field in enumerate((first, second), 1)]
    out = tmp_path / "out"
    page = _make_page(out, "page", "\n\n".join(sections))
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _self: 12000)
    pipeline, llm, sent, engine = _review_pipeline([page], monkeypatch)
    llm.enable_final_refine = True
    llm.enable_cache = True
    first_result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    assert first in first_result.markdown
    assert second in first_result.markdown
    paths = list((out / ".llm_cache").glob("final_*.json"))
    assert len(paths) == 1
    cache_path = paths[0]
    cached = json.loads(cache_path.read_text("utf-8"))
    assert second in cached["markdown"]
    cached["markdown"] = cached["markdown"].replace(second, "")
    cache_path.write_text(json.dumps(cached, ensure_ascii=False), "utf-8")
    previous_requests = len(sent)
    engine.ocr = AsyncMock(side_effect=[page])

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    assert len(sent) == previous_requests
    delivered = result.output_path.read_text("utf-8")
    assert delivered.count(first) == delivered.count(second) == 1
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)
    assert not cache_path.exists()


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("kind", ["seg", "final"])
async def test_cached_refinement_cannot_exchange_page_markers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool, kind: str,
) -> None:
    """模拟旧精修缓存交换两页的页签，保留真实正文并检查下一轮可重新精修。"""
    out = tmp_path / "out"
    pii = PIIConfig(enable=private, ner_backend="none")

    def pages() -> list[PageOCR]:
        return [_make_page(out, "left", "第一页文字。"),
                _make_page(out, "right", "第二页独立说明。")]

    pipe, llm, sent, engine = _review_pipeline(pages(), monkeypatch)
    llm.enable_cache = True
    llm.enable_final_refine = kind == "final"
    first = await pipe.process_many(tmp_path, out, llm=llm, pii=pii)
    cache_dir = out / (".llm_cache_private_v2" if private else ".llm_cache")
    path, = cache_dir.rglob(f"{kind}_*.json")
    payload = json.loads(path.read_text("utf-8"))
    left, right = re.findall(r"<!-- page: .+? -->", payload["markdown"])
    payload["markdown"] = (
        payload["markdown"].replace(left, "slot").replace(right, left)
        .replace("slot", right)
    )
    path.write_text(json.dumps(payload), "utf-8")
    engine.ocr = AsyncMock(side_effect=pages())
    cached = await pipe.process_many(tmp_path, out, llm=llm, pii=pii)
    assert cached.markdown == first.markdown
    assert "pii_record_preservation_fallback" in {w.code for w in cached.warnings}
    assert not path.exists()
    previous = len(sent)
    engine.ocr = AsyncMock(side_effect=pages())
    restored = await pipe.process_many(tmp_path, out, llm=llm, pii=pii)
    assert len(sent) > previous
    assert restored.markdown == first.markdown
    assert path.is_file()


@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("private", [False, True])
async def test_inline_separator_cannot_delete_a_neighbor_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool, refine: bool,
) -> None:
    """正文字符不能制造按钮、代码行号或两条相同的重叠记录。"""
    out = tmp_path / "out"
    prose = "说明\u2028复制代码"
    example = "1 a\u20292 b\u20293 c"
    inline = "原始记录\x85数值 2"
    distinct = "原始记录\n数值 2"
    overlap = "附注\n样本\u2028末行"
    pages = [
        _make_page(out, "first", f"{prose}\n~~~\n{example}\n~~~\n{inline}"),
        _make_page(out, "second", f"{distinct}\n{overlap}"),
        _make_page(out, "third", f"{overlap}\n收尾"),
    ]
    pipe, llm, _, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    result = await pipe.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=private, ner_backend="none"),
    )
    body = result.output_path.read_bytes().decode()
    for record in (prose, example, inline, distinct, overlap, "收尾"):
        assert body.count(record) == 1
    assert [p.source_overlap_before for p in pages[1:]] == [0, 2]


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("separator", ["\n", "\n\n"])
async def test_structured_examples_survive_both_cleanup_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, separator: str, *,
    private: bool, refine: bool,
) -> None:
    examples = [
        "$$\n复制代码\n$$", "例 $x\n复制代码\n+y$ 结尾",
        "~~~\n复制代码\n~~~", "<table><tr><td>\n复制代码\n</td></tr></table>",
        "~~~markdown\n```\n1 a\n2 b\n3 c\n```\n~~~",
    ]
    source = "\n\n".join(examples) + separator + "Python 复制代码\n\n尾段"
    out = tmp_path / "out"
    pipe, llm, sent, _ = _review_pipeline(
        [_make_page(out, "source", source)], monkeypatch, refine=refine,
    )
    await pipe.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=private, ner_backend="none"),
    )
    assert all("Python 复制代码" not in text for _, text in sent)
    payload = routes._build_result_zip_bytes(out, [], export_formats=["json"])
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        md = archive.read("document.md").decode()
        assert md == json.loads(archive.read("document.json"))["document"]["markdown"]
        for example in examples:
            assert example in md
        assert "Python 复制代码" not in md
        assert "尾段" in md


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_cross_page_cleanup_waits_for_complete_structure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool, refine: bool,
) -> None:
    out = tmp_path / "out"
    literal = "Bash 复制代码\n\n\n\n示例中段"
    parts = [
        "开篇\n复制代码\n段尾\n\n$$\n公式起始",
        literal + "\n公式结束\n$$\n\n~~~\n代码开头",
        literal + "\n~~~\n\n<table><tr><td>\n单元格开头",
        literal + "\n</td></tr></table>\n\n正文\nPython 复制代码\n\n\n\n结束",
    ]
    pages = [_make_page(out, f"page{n}", raw) for n, raw in enumerate(parts)]
    pipe, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    result = await pipe.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=private, ner_backend="none"),
    )
    md = result.output_path.read_bytes().decode()
    assert md.count(literal) == md.count("复制代码") == 3
    assert "开篇\n段尾" in md
    assert "正文\n\n结束" in md
    assert "pii_record_preservation_fallback" not in {w.code for w in result.warnings}
    assert len(sent) == int(refine)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("cached", [False, True])
async def test_ui_removal_must_keep_source_examples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool, cached: bool,
) -> None:
    out = tmp_path / "out"
    source = "前言\n\n~~~\nBash 复制代码\n~~~\n\n末尾"

    def damage(text: str) -> str:
        return text.replace("Bash 复制代码", "")

    def page() -> PageOCR:
        return _make_page(out, "p", source)

    pii = PIIConfig(enable=private, ner_backend="none")
    pipe, llm, _, engine = _review_pipeline(
        [page()], monkeypatch, transform=str if cached else damage,
    )
    llm.enable_cache = True
    cache_dir = out / (".llm_cache_private_v2" if private else ".llm_cache")
    if cached:
        await pipe.process_many(tmp_path, out, llm=llm, pii=pii)
        path, = cache_dir.rglob("seg_*.json")
        payload = json.loads(path.read_text("utf-8"))
        payload["markdown"] = damage(payload["markdown"])
        path.write_text(json.dumps(payload), "utf-8")
        engine.ocr = AsyncMock(side_effect=[page()])
    result = await pipe.process_many(tmp_path, out, llm=llm, pii=pii)
    assert source in result.output_path.read_text("utf-8")
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)
    assert not list(cache_dir.rglob("seg_*.json"))


async def test_plain_no_refine_still_merges_verified_photo_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """直接成稿仍复用来源照片之间的既有重叠判定。"""
    from docrestore.pipeline.config import DedupConfig

    out = tmp_path / "out"
    overlap = "shared line A\nshared line B\nshared line C"
    pages = [
        _make_page(out, "first", f"first unique\n{overlap}"),
        _make_page(out, "second", f"{overlap}\nsecond unique"),
    ]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=False)
    pipeline.config.dedup = DedupConfig(similarity_threshold=0.5, search_ratio=0.5)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert not sent
    assert delivered.count("shared line A") == 1
    assert "first unique" in delivered
    assert "second unique" in delivered


@pytest.mark.parametrize("refine", [False, True])
async def test_plain_document_does_not_match_past_the_previous_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """中间页整体重拍后，真实成稿不得删除第三页的独立记录。"""
    out = tmp_path / "out"
    first = "independent record\nshared first\nshared second"
    pages = [
        _make_page(out, "first", first),
        _make_page(out, "second", "shared first\nshared second"),
        _make_page(out, "third", f"{first}\nthird page detail"),
    ]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert bool(sent) is refine
    assert delivered.count("independent record") == 2
    assert delivered.count("shared first") == 2
    assert "third page detail" in delivered


@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("same_record", [False, True])
async def test_private_document_preserves_context_across_a_repeated_middle_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool, same_record: bool,
) -> None:
    """启用脱敏时，保留上下文冲突的两条记录及各自的共同正文。"""
    out = tmp_path / "out"
    following_name = "AliceMarker" if same_record else "BobMarker"
    pages = [
        _make_page(out, "first", "姓名: AliceMarker\n共同甲\n共同乙"),
        _make_page(out, "second", "共同甲\n共同乙"),
        _make_page(out, "third", f"共同甲\n共同乙\n姓名: {following_name}"),
    ]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word="AliceMarker", code="甲"),
        CustomWord(word="BobMarker", code="乙"),
    ])
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    assert bool(sent) is refine
    expected = 1 if same_record else 2
    assert delivered.count("共同甲") == expected
    assert delivered.count("共同乙") == expected
    assert "AliceMarker" not in delivered
    assert "BobMarker" not in delivered
    assert all("AliceMarker" not in field and "BobMarker" not in field
               for request in sent for field in request)


def test_local_projection_uses_the_accepted_overlap_decision(tmp_path: Path) -> None:
    """原页文本可匹配、但字段冲突被拒绝时，不得借用邻页定位。"""
    pages = [
        _make_page(tmp_path, "first", "姓名: 甲\n共同甲\n共同乙"),
        _make_page(tmp_path, "second", "共同甲\n共同乙"),
        _make_page(tmp_path, "third", "共同甲\n共同乙\n姓名: 乙"),
    ]
    merger = IncrementalMerger(PipelineConfig().dedup)
    for page in pages:
        merger.add_page(page)
    ranges = {page.image_path.name: (i * 10, (i + 1) * 10)
              for i, page in enumerate(pages)}
    edit = RedactionSpan(0, len("共同甲"), "person_name", "[人名]")
    assert _local_edit_ranges(pages[1], edit, 1, pages, ranges) == [
        ranges[pages[1].image_path.name], ranges[pages[0].image_path.name],
    ]
    assert _local_edit_ranges(pages[2], edit, 2, pages, ranges) == [
        ranges[pages[2].image_path.name],
    ]
    pages[1].source_overlap_before = None
    assert _local_edit_ranges(pages[1], edit, 1, pages, ranges) == [
        ranges[pages[1].image_path.name],
    ]


def test_local_projection_stops_an_ambiguous_overlap_chain(tmp_path: Path) -> None:
    """中间重叠区同一实体出现多次时，不能猜测下一跳位置。"""
    source = "Avery Vale\nfirst\nAvery Vale\nsecond"
    pages = [_make_page(tmp_path, f"page{index}", source) for index in range(3)]
    merger = IncrementalMerger(PipelineConfig().dedup)
    for page in pages:
        merger.add_page(page)
    ranges = {page.image_path.name: (index * 10, (index + 1) * 10)
              for index, page in enumerate(pages)}
    edit = RedactionSpan(0, len("Avery Vale"), "person_name", "[人名]")
    assert _local_edit_ranges(pages[0], edit, 0, pages, ranges) == [
        ranges[pages[0].image_path.name], ranges[pages[1].image_path.name],
    ]


def test_local_projection_follows_unique_overlap_chain_both_ways(
    tmp_path: Path,
) -> None:
    """连续重拍的原文唯一对应时，可找到链条两侧实际保留的来源。"""
    source = "Avery Vale\nshared detail"
    pages = [_make_page(tmp_path, f"page{index}", source) for index in range(3)]
    merger = IncrementalMerger(PipelineConfig().dedup)
    for page in pages:
        merger.add_page(page)
    ranges = {page.image_path.name: (index * 10, (index + 1) * 10)
              for index, page in enumerate(pages)}
    edit = RedactionSpan(0, len("Avery Vale"), "person_name", "[人名]")
    expected = [ranges[page.image_path.name] for page in pages]
    assert _local_edit_ranges(pages[0], edit, 0, pages, ranges) == expected
    assert _local_edit_ranges(pages[2], edit, 2, pages, ranges) == list(
        reversed(expected),
    )


@pytest.mark.parametrize("refine_after", [False, True])
async def test_reused_ocr_pages_do_not_reuse_previous_task_joins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine_after: bool,
) -> None:
    """先开启脱敏精修再关闭脱敏时，OCR 页不能继承上次归并分隔。"""
    out = tmp_path / "out"
    shared = "共同第一行\n共同第二行"
    pages = [
        _make_page(out, "first", f"开始\n{shared}"),
        _make_page(out, "second", f"{shared}\n结束"),
    ]
    pipeline, llm, _, engine = _review_pipeline(pages, monkeypatch)
    await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert pages[1].source_join is not None
    engine.ocr = AsyncMock(side_effect=pages)
    llm.enable_refine = refine_after
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert delivered.count("共同第一行") == 1
    assert "开始" in delivered
    assert "结束" in delivered


async def test_plain_refinement_can_remove_model_added_duplicate_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有来源计数证明时，仍可清理模型额外生成的重复表。"""
    table = "<table><tr><td>A</td><td>B</td><td>C</td></tr></table>"
    out = tmp_path / "out"
    page = _make_page(out, "source", table)
    pipeline, llm, sent, _ = _review_pipeline(
        [page], monkeypatch, transform=lambda text: f"{text}\n\n{table}",
    )
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=False),
    )
    assert sent
    assert result.output_path.read_text("utf-8").count(table) == 1


async def test_refinement_cannot_remove_an_independent_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模拟模型删除一张脱敏后同形的表，任务须回退并报告。"""
    phones = ("13800000001", "13800000002")
    rows = "".join(
        f"<tr><td>Item {i}</td><td>measurement {i}</td></tr>" for i in range(8)
    )
    pages = [_make_page(
        tmp_path / "out", f"p{i}",
        f"<table>{rows}<tr><td>Contact</td><td>{phone}</td></tr></table>",
    ) for i, phone in enumerate(phones)]

    def drop_second(text: str) -> str:
        tables = list(re.finditer(r"<table>.*?</table>", text, re.DOTALL))
        if len(tables) < 2:
            return text
        second = tables[1]
        return text[:second.start()] + text[second.end():]

    pipeline, llm, _, _ = _review_pipeline(pages, monkeypatch, transform=drop_second)
    result = await pipeline.process_many(
        tmp_path, tmp_path / "out", llm=llm,
        pii=PIIConfig(enable=True, ner_backend="none"),
    )
    delivered = result.output_path.read_text("utf-8")
    assert delivered.count("<table>") == len(phones)
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)


async def test_refinement_cannot_remove_a_markdown_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型删除 Markdown 表格时回退，但正文仍可正常精修。"""
    table = "| Item | Value |\n| --- | --- |\n| voltage | 3.3 V |"
    body = f"## Measurements\n\n{table}\n\nEnd of record."
    out = tmp_path / "out"
    page = _make_page(out, "page", body)
    pipeline, llm, sent, _ = _review_pipeline(
        [page], monkeypatch, transform=lambda text: text.replace(table, ""),
    )
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert sent
    assert table in result.output_path.read_text("utf-8")
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)


@pytest.mark.parametrize("shape", ["single_page", "adjacent_pages", "slide"])
@pytest.mark.parametrize("reply", ["echo", "drop", "hide_in_code", "hide_in_html"])
async def test_refinement_preserves_distinct_plain_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, shape: str, reply: str,
) -> None:
    """来源电话不同的普通记录即使遮盖后同形，也必须逐条交付。"""
    pii = PIIConfig(enable=True, ner_backend="none")
    phones = ("13800001111", "13800002222")
    records = [f"例行巡检记录\n联系方式：{phone}" for phone in phones]
    filler = "\n".join(f"普通背景说明项目 {i} 保持原样。" for i in range(30))
    out = tmp_path / "out"
    if shape == "adjacent_pages":
        pages = [
            _make_page(out, "first", f"{filler}\n\n{records[0]}"),
            _make_page(out, "second", f"{records[1]}\n\n{filler}"),
        ]
    else:
        pages = [_make_page(out, "first", f"{filler}\n\n" + "\n\n".join(records))]
    protected = f"例行巡检记录\n联系方式：{pii.phone_placeholder}"
    seen: list[int] = []

    def transform(text: str) -> str:
        seen.append(text.count(protected))
        if reply == "echo" or text.count(protected) < 2:
            return text
        changed = text.replace(protected, "", 1)
        if reply == "drop":
            return changed
        if reply == "hide_in_code":
            return f"{changed}\n\n```text\n{protected}\n```"
        return f"{changed}\n\n<div hidden>\n\n{protected}\n\n</div>"

    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, transform=transform)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=shape == "slide", rectify=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert sent
    assert max(seen) >= 2
    assert delivered.count(protected) == len(records)
    assert all(phone not in delivered for phone in phones)
    has_warning = any(
        w.code == "pii_record_preservation_fallback" for w in result.warnings
    )
    assert has_warning == (reply != "echo")
    if reply == "hide_in_code":
        assert "```text" not in delivered
    if reply == "hide_in_html":
        assert "<div hidden>" not in delivered


@pytest.mark.parametrize("kind", ["seg", "slide", "final"])
async def test_bad_plain_record_cache_is_rejected_and_invalidated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, kind: str,
) -> None:
    """旧缓存删掉一条记录时回退并失效，续跑可重新调用精修。"""
    pii = PIIConfig(enable=True, ner_backend="none")
    phones = ("13800001111", "13800002222")
    record = f"巡检记录\n联系方式：{pii.phone_placeholder}"
    source = "\n\n".join(f"巡检记录\n联系方式：{phone}" for phone in phones)
    out = tmp_path / "out"
    page = _make_page(out, "source", source)
    pipeline, llm, sent, engine = _review_pipeline([page], monkeypatch)
    llm.enable_cache = True
    llm.enable_final_refine = kind == "final"
    llm.final_refine_min_chars = 1
    ppt = PowerPointRestoreConfig(enable=kind == "slide", rectify=False)

    first = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii, ppt=ppt)
    assert first.markdown.count(record) == 2
    paths = list((out / ".llm_cache_private_v2").rglob(f"{kind}_*.json"))
    assert len(paths) == 1
    path = paths[0]
    payload = json.loads(path.read_text("utf-8"))
    assert isinstance(payload["markdown"], str)
    assert payload["markdown"].count(record) == 2
    payload["markdown"] = payload["markdown"].replace(record, "", 1)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    engine.ocr = AsyncMock(side_effect=[_make_page(out, "source", source)])
    second = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii, ppt=ppt)
    assert second.markdown.count(record) == 2
    assert any(w.code == "pii_record_preservation_fallback" for w in second.warnings)
    assert not path.exists()

    previous_calls = len(sent)
    engine.ocr = AsyncMock(side_effect=[_make_page(out, "source", source)])
    third = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii, ppt=ppt)
    assert len(sent) > previous_calls
    assert third.markdown.count(record) == 2
    assert not any(w.code == "pii_record_preservation_fallback" for w in third.warnings)


@pytest.mark.parametrize("drop", [False, True])
async def test_final_refine_preserves_plain_records(
    tmp_path: Path, *, drop: bool,
) -> None:
    """整篇精修删除普通记录时，同样必须回退完整来源。"""
    record = "巡检记录\n联系方式：[手机号]"
    source = f"开篇说明。\n\n{record}\n\n{record}\n\n结束说明。"
    config = LLMConfig(model="stub", enable_final_refine=True, final_refine_min_chars=1)
    pipeline = Pipeline(PipelineConfig(llm=config))
    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))
    policy = CloudEgressPolicy(guard=guard, pii_enabled=True, document_mode=True)
    refiner = AsyncMock()

    async def refine(text: str, **kwargs: object) -> RefinedResult:
        del kwargs
        return RefinedResult(markdown=text.replace(record, "", 1) if drop else text)

    refiner.final_refine = AsyncMock(side_effect=refine)
    with egress_scope(policy):
        result, truncated = await pipeline._final_refine(
            refiner, MergedDocument(markdown=source, images=[], gaps=[]),
            tmp_path, _report, LLMCache(tmp_path / "cache", enabled=False), config,
        )
    assert refiner.final_refine.await_count == 1
    assert not truncated
    assert result.markdown.count(record) == 2
    assert policy.record_preservation_failed is drop


async def test_refinement_allows_heading_level_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """仅修正标题层级时保留精修结果，不能误判为章节丢失。"""
    body = "## Subsection\n\nOriginal text."
    out = tmp_path / "out"
    page = _make_page(out, "page", body)
    pipeline, llm, sent, _ = _review_pipeline(
        [page], monkeypatch,
        transform=lambda text: text.replace("## Subsection", "### Subsection")
        .replace("Original text.", "**Original text.**"),
    )
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    delivered = result.output_path.read_text("utf-8")
    assert sent
    assert "### Subsection" in delivered
    assert "**Original text.**" in delivered
    assert not any(
        w.code == "pii_record_preservation_fallback" for w in result.warnings
    )


async def test_split_html_table_is_checked_against_complete_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """逐段均不含完整表时，重组结果仍须与完整来源逐表核对。"""
    from docrestore.processing.segmenter import StreamSegmentExtractor

    rows = [
        f"<tr><td>record {i}</td><td>value {i} units</td></tr>\n"
        for i in range(100)
    ]
    victim = rows[70]
    body = "<table>\n" + "".join(rows) + "</table>\n"
    out = tmp_path / "out"
    page = _make_page(out, "page", body)
    deleting = True
    pipeline, llm, sent, engine = _review_pipeline(
        [page], monkeypatch,
        transform=lambda text: text.replace(victim, "") if deleting else text,
    )
    llm.enable_cache = True
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1200)

    def cut(self: object, text: str, offset: int, target: int) -> int:
        del self
        first = text.index(rows[35]) + len(rows[35])
        if offset < first:
            return first
        next_line = text.find("\n", offset + target)
        return len(text) if next_line < 0 else next_line + 1

    monkeypatch.setattr(StreamSegmentExtractor, "_find_cut_position", cut)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert len(sent) > 1
    assert all(not ("<table>" in text and "</table>" in text) for _, text in sent)
    assert victim.strip() in result.output_path.read_text("utf-8")
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)

    # 恢复模型后复用输出目录，未通过整表核验的段缓存不能让任务永久回退。
    previous_calls = len(sent)
    deleting = False
    engine.ocr = AsyncMock(side_effect=[page])
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert len(sent) > previous_calls
    assert victim.strip() in result.output_path.read_text("utf-8")
    assert not any(
        w.code == "pii_record_preservation_fallback" for w in result.warnings
    )


async def test_gap_insertion_cannot_damage_cross_page_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """补缺口内容若提前闭合跨页表，交付前仍须回退完整来源。"""
    first = "<tr><td>first record</td></tr>"
    second = "<tr><td>second record</td></tr>"
    out = tmp_path / "out"
    pages = [
        _make_page(out, "first", f"<table>\n{first}\n\n"),
        _make_page(out, "second", f"{second}\n</table>\n"),
    ]
    pipeline, llm, _, _ = _review_pipeline(pages, monkeypatch)

    async def fill(
        doc: MergedDocument, *args: object, **kwargs: object,
    ) -> MergedDocument:
        del args, kwargs
        damaged = Pipeline._insert_gap_content(
            doc.markdown, "page-000001.img",
            ["page-000001.img", "page-000002.img"], "</table>",
        )
        return replace(doc, markdown=damaged)

    monkeypatch.setattr(pipeline, "_maybe_fill_gaps", fill)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    delivered = result.output_path.read_text("utf-8")
    assert first in delivered
    assert second in delivered
    assert delivered.count("</table>") == 1
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("frame", ["table", "fence", "math", "example"])
async def test_final_refine_chunks_follow_registered_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool, frame: str,
) -> None:
    """实际发送的切点取自归并页名，示例不会代替真实下一页。"""
    from docrestore.llm.prompts import FINAL_REFINE_SYSTEM_PROMPT

    out = tmp_path / "out"
    opening, closing = {
        "table": ("<table><tr><td>", "</td></tr></table>"),
        "fence": ("~~~md", "~~~"),
        "math": ("$$", "$$"),
        "example": ("示例", "说明"),
    }[frame]
    first = f"{opening}\n第一页开头"
    if frame == "example":
        first += "\n\n<!-- page: example -->\n\n" + "示例后的一段说明。" * 4
    pages = [
        _make_page(out, "left", first),
        _make_page(out, "right", f"第二区间\n{closing}"),
    ]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch)
    llm.enable_final_refine = True
    llm.final_refine_chunks = 2
    llm.final_refine_min_chars = 1
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=private, ner_backend="none"),
    )
    left, right = [part for msg, part in sent if FINAL_REFINE_SYSTEM_PROMPT in msg]
    name = "page-000002.img" if private else "right.jpg"
    assert right.startswith(f"<!-- page: {name} -->")
    assert "第二区间" in right
    assert "第一页开头" in left
    if private:
        assert "right.jpg" not in right
    if frame == "example":
        assert "<!-- page: example -->" in left
        assert "<!-- page: example -->" in result.output_path.read_text("utf-8")


@pytest.mark.parametrize("chunks", [1, 2])
async def test_final_refine_preserves_literal_spacing_and_chunk_boundaries(
    tmp_path: Path, chunks: int,
) -> None:
    source = (
        "<!-- page: a -->\n~~~\nA\n\n\n\nB\n~~~\n行末  \n\n"
        "<!-- page: b -->\n\n$$\nx\n\n\n\ny\n$$\n结尾  "
    )
    config = LLMConfig(
        model="stub", enable_final_refine=True, final_refine_chunks=chunks,
        final_refine_min_chars=1,
    )
    pipeline = Pipeline(PipelineConfig(llm=config))
    refiner = AsyncMock()

    async def refine(text: str, **kwargs: object) -> RefinedResult:
        return RefinedResult(markdown=text)

    refiner.final_refine = AsyncMock(side_effect=refine)
    cache = LLMCache(tmp_path / "cache", enabled=True)
    for _ in range(2):
        result, truncated = await pipeline._final_refine(
            refiner, MergedDocument(markdown=source),
            tmp_path, _report, cache, config,
        )
        assert not truncated
        assert result.markdown == source
    assert refiner.final_refine.await_count == chunks


@pytest.mark.parametrize("drop", [False, True])
async def test_final_refine_compares_complete_table_across_page_chunks(
    tmp_path: Path, *, drop: bool,
) -> None:
    """整篇精修在页锚处分块后，也要以完整表格验证拼接结果。"""
    first = "<tr><td>first record</td></tr>"
    second = "<tr><td>second record</td></tr>"
    source = (
        f"<!-- page: a -->\n\n<table>\n{first}\n\n"
        f"<!-- page: b -->\n\n{second}\n</table>\n"
    )
    config = LLMConfig(
        model="stub", enable_final_refine=True, final_refine_chunks=2,
        final_refine_min_chars=1,
    )
    pipeline = Pipeline(PipelineConfig(llm=config))
    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))
    policy = CloudEgressPolicy(guard=guard, pii_enabled=True, document_mode=True)
    refiner = AsyncMock()

    async def refine(text: str, **kwargs: object) -> RefinedResult:
        del kwargs
        return RefinedResult(markdown=text.replace(second, "") if drop else text)

    refiner.final_refine = AsyncMock(side_effect=refine)
    cache = LLMCache(tmp_path / "cache", enabled=False)
    with egress_scope(policy):
        result, truncated = await pipeline._final_refine(
            refiner, MergedDocument(markdown=source, images=[], gaps=[]),
            tmp_path, _report, cache, config,
        )
    assert refiner.final_refine.await_count == 2
    assert not truncated
    assert first in result.markdown
    assert second in result.markdown
    assert policy.record_preservation_failed is drop
    if drop:
        assert result.markdown == source


@pytest.mark.parametrize("mode", ["pdf", "ppt", "photo"])
async def test_private_result_images_reference_published_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    """私有工作区清理后，返回的插图路径仍指向本轮实际交付的文件。"""
    source = tmp_path / "source"
    source.mkdir()
    if mode == "pdf":
        (source / ".render_done.json").write_text("{}", encoding="utf-8")
    image_path = source / "page.png"
    Image.new("RGB", (8, 8), "white").save(image_path)
    out = tmp_path / "output"
    crop_ref = "images/7.png"
    crop_bytes = b"synthetic figure bytes"
    workspaces: list[Path] = []

    async def ocr(path: Path, work: Path) -> PageOCR:
        workspaces.append(work)
        page_dir = work / f"{path.stem}_OCR"
        (page_dir / "images").mkdir(parents=True)
        crop = page_dir / crop_ref
        crop.write_bytes(crop_bytes)
        return PageOCR(
            image_path=path, image_size=(8, 8),
            raw_text=f"Figure:\n\n![chart]({crop_ref})", output_dir=page_dir,
            regions=[Region((0, 0, 8, 8), "image", crop)],
        )

    llm = LLMConfig(enable_refine=False)
    pipeline = Pipeline(PipelineConfig(
        llm=llm, ocr=OCRConfig(enable_content_crop=False),
    ))
    engine = MagicMock()
    engine.ocr = AsyncMock(side_effect=ocr)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(
        pipeline, "_scan_task_images", AsyncMock(return_value=[image_path]),
    )
    result = await pipeline.process_many(
        source, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=mode == "ppt", rectify=False),
    )
    assert len(result.images) == 1
    path = result.images[0].cropped_path
    assert path is not None
    assert path.is_file()
    assert path.is_relative_to(out)
    assert path.read_bytes() == crop_bytes
    assert path.relative_to(out).as_posix() in result.output_path.read_text("utf-8")
    assert workspaces
    assert not workspaces[0].exists()


async def test_final_refinement_cannot_remove_an_independent_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """整篇精修仍以已检查的来源数量为准，不能靠占位符相同删除表格。"""
    from docrestore.llm.prompts import FINAL_REFINE_SYSTEM_PROMPT

    phones = ("13800000001", "13800000002")
    rows = "".join(f"<tr><td>Item {i}</td><td>value {i}</td></tr>" for i in range(8))
    pages = [_make_page(
        tmp_path / "out", f"p{i}",
        f"<table>{rows}<tr><td>Contact</td><td>{phone}</td></tr></table>",
    ) for i, phone in enumerate(phones)]
    pipeline, llm, _, _ = _review_pipeline(pages, monkeypatch)
    llm.enable_final_refine = True

    async def send(
        *, messages: list[dict[str, str]], prediction: dict[str, str], **_: object,
    ) -> SimpleNamespace:
        content = prediction["content"]
        if messages[0]["content"] == FINAL_REFINE_SYSTEM_PROMPT:
            tables = list(re.finditer(r"<table>.*?</table>", content, re.DOTALL))
            if len(tables) >= 2:
                content = content[:tables[1].start()] + content[tables[1].end():]
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=content), finish_reason="stop",
        )])

    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    result = await pipeline.process_many(
        tmp_path, tmp_path / "out", llm=llm,
        pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert result.output_path.read_text("utf-8").count("<table>") == len(phones)
    assert any(w.code == "pii_record_preservation_fallback" for w in result.warnings)


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("fail", [False, True])
async def test_private_non_photo_ocr_isolated_from_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, ppt: bool, fail: bool,
) -> None:
    """PDF 渲染页和 PPT 的原始 OCR 只进入私有工作区，成功及失败均清理。"""
    source_dir = tmp_path / "input"
    source_dir.mkdir()
    if not ppt:
        (source_dir / ".render_done.json").write_text("{}", encoding="utf-8")
    image_path = source_dir / "page.png"
    with Image.new("RGB", (400, 300), "white") as image:
        image.save(image_path)
    name = "Morgan Reed"
    raw = f"Author: {name}\n\nRetained document text."
    output = tmp_path / "output"
    observed_roots: list[Path] = []

    async def ocr(path: Path, work: Path) -> PageOCR:
        from docrestore.pipeline.quality_report import document_delivery_ready

        assert not document_delivery_ready(output, private=True, registered=True)
        observed_roots.append(work)
        page_dir = work / f"{path.stem}_OCR"
        page_dir.mkdir(parents=True, exist_ok=True)
        (page_dir / "result.mmd").write_text(raw, encoding="utf-8")
        if fail:
            raise RuntimeError(f"synthetic OCR failure: {name}")
        return PageOCR(
            image_path=path, image_size=(400, 300), raw_text=raw,
            output_dir=page_dir,
        )

    llm = LLMConfig(enable_refine=False)
    pipeline = Pipeline(PipelineConfig(
        llm=llm, ocr=OCRConfig(enable_content_crop=False),
    ))
    engine = MagicMock()
    engine.ocr = AsyncMock(side_effect=ocr)
    pipeline.set_ocr_engine(engine)
    monkeypatch.setattr(
        pipeline, "_scan_task_images", AsyncMock(return_value=[image_path]),
    )
    pii = PIIConfig(enable=True, ner_backend="none")
    options = PowerPointRestoreConfig(enable=ppt, rectify=False)
    if fail:
        with pytest.raises(RuntimeError, match="ocr_failed"):
            await pipeline.process_many(
                source_dir, output, llm=llm, pii=pii, ppt=options,
            )
        assert name not in caplog.text
    else:
        result = await pipeline.process_many(
            source_dir, output, llm=llm, pii=pii, ppt=options,
        )
        assert name not in result.output_path.read_text("utf-8")
    assert len(observed_roots) == 1
    assert not observed_roots[0].exists()
    assert not list(output.glob("*_OCR/result.mmd"))
    for path in output.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".json", ".mmd"}:
            assert name not in path.read_text("utf-8")


async def test_private_llm_failure_and_profile_do_not_publish_raw_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """异常和性能跟踪均不得把合成敏感值写入任务日志或交付目录。"""
    name = "Morgan Reed"
    out = tmp_path / "out"
    page = _make_page(out, "page", f"Author: {name}\n\nStable source.")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch)
    pipeline._config.profiling_enable = True
    monkeypatch.setattr(
        "docrestore.llm.base.litellm.acompletion",
        AsyncMock(side_effect=RuntimeError(f"provider echoed {name}")),
    )
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert name not in caplog.text
    assert not (out / "profile.json").exists()
    assert name not in result.output_path.read_text("utf-8")
    assert any(w.code == "pii_profiling_disabled" for w in result.warnings)


async def test_private_delivery_failure_reports_safe_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """发布阶段异常也不能把其文件名或内容写入结果、质量报告和日志。"""
    name = "Morgan Reed"
    out = tmp_path / "out"
    page = _make_page(out, "page", "Stable source.")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    monkeypatch.setattr(
        "docrestore.pipeline.pipeline.publish_private_document",
        AsyncMock(side_effect=OSError(f"synthetic path contains {name}")),
    )
    with pytest.raises(RuntimeError, match="pipeline_failed") as error:
        await pipeline.process_many(
            tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
        )
    assert name not in str(error.value)
    assert name not in caplog.text
    assert name not in (out / ".quality_report.json").read_text("utf-8")


async def test_html_comment_entities_are_not_sent_or_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非代码 HTML 注释仍属于发送与发布文本，实体须按原位遮盖。"""
    name = "Rowan Alder"
    person = f"A colleague met {name} yesterday."
    technical = f"The {name} protocol is enabled."

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if person in text else [], [])

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(person)
            if start < 0:
                return ()
            start += person.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", f"<!-- {person} -->\n\n{technical}")
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm,
        pii=PIIConfig(enable=True, redact_person_name=True, redact_org_name=False),
    )
    assert sent
    assert all(person not in field for pair in sent for field in pair)
    delivered = result.output_path.read_text("utf-8")
    assert person not in delivered
    assert technical in delivered
    assert "<!-- " in delivered
    assert " -->" in delivered


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize(("unavailable", "block"), [
    (True, True), (True, False), (False, True),
])
async def test_entity_failure_is_visible_and_raw_debug_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, *,
    ppt: bool, unavailable: bool, block: bool,
) -> None:
    """检测失败、查无命中与显式放行分别核对传输、产物状态和旧调试稿。"""
    from pptx import Presentation

    name = "Aster Brooks"
    email = "aster@example.test"
    notice = "脱敏检查未完成。"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            del text
            if unavailable:
                raise NERUnavailableError("fixture")
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            del text
            if unavailable:
                raise NERUnavailableError("fixture")
            return ()

    monkeypatch.setattr(guard_mod, "get_detector", lambda _models: Detector())
    monkeypatch.setattr(document_mod, "get_detector", lambda _models: Detector())
    out = tmp_path / "out"
    page = _make_page(out, "page", f"The colleague {name} arrived. Contact {email}.")
    debug = out / "debug"
    debug.mkdir()
    stale = [debug / "old_cleaned.md", debug / "merged_raw.md"]
    for path in stale:
        path.write_text(name, encoding="utf-8")
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch)
    pipeline._config.debug = True
    cache_read = MagicMock(return_value=RefinedResult(markdown=name))
    if unavailable and block:
        llm.enable_cache = True
        monkeypatch.setattr(LLMCache, "get_segment", cache_read)
    pii = PIIConfig(
        enable=True, redact_person_name=True, redact_org_name=False,
        block_cloud_on_detect_failure=block,
    )

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert bool(sent) is not (unavailable and block)
    assert all(notice not in field for request in sent for field in request)
    if unavailable and block:
        cache_read.assert_not_called()
    assert any(
        w.code == "pii_entity_check_incomplete" for w in result.warnings
    ) is unavailable
    meta = load_doc_meta(out)
    assert meta is not None
    assert any(
        w.code == "pii_entity_check_incomplete" for w in meta.warnings
    ) is unavailable
    for path in (result.output_path, out / ".document.anchored.md"):
        body = path.read_text(encoding="utf-8")
        assert body.startswith(notice) is unavailable
        assert email not in body
    assert all(not path.exists() for path in stale)
    assert all(name not in path.read_text("utf-8") for path in debug.glob("*.md"))
    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: out.parent, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("pii-check", TaskStatus.COMPLETED, str(tmp_path), str(out), pii=pii)
    task.results = [result]
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    for suffix in ("result", "results"):
        response = await api_client.get(f"/api/v1/tasks/{task.task_id}/{suffix}")
        assert response.status_code == 200
        payload = response.json()
        item = payload["results"][0] if suffix == "results" else payload
        assert any(
            warning["code"] == "pii_entity_check_incomplete"
            for warning in item["warnings"]
        ) is unavailable
        assert item["markdown"].startswith(notice) is unavailable

    url = f"/api/v1/tasks/{task.task_id}"
    asset = await api_client.get(url + "/assets/document.md")
    assert asset.status_code == 200
    assert asset.text.startswith(notice) is unavailable
    response = await api_client.get(url + "/download?formats=json,pptx")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read("document.md").decode().startswith(notice) is unavailable
        structured = json.loads(archive.read("document.json"))
        assert structured["document"]["markdown"].startswith(notice) is unavailable
        slides = Presentation(io.BytesIO(archive.read("document.pptx"))).slides
        front = "\n".join(shape.text for shape in slides[0].shapes
                          if shape.has_text_frame)
        assert (notice in front) is unavailable


async def test_legacy_partial_draft_survives_edit_and_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    """旧任务只有持久化告警时，导出临时加注；用户编辑后持久保留说明。"""
    from pptx import Presentation

    from docrestore.models import PipelineResult, PipelineWarning

    notice = "脱敏检查未完成。"
    legacy = "Public legacy paragraph."
    out = tmp_path / "out"
    out.mkdir()
    for file in ("document.md", ".document.anchored.md"):
        (out / file).write_text(legacy, encoding="utf-8")
    task = Task("legacy-partial", TaskStatus.COMPLETED, str(tmp_path), str(out),
                pii=PIIConfig(enable=True))
    result = PipelineResult(out / "document.md", legacy, warnings=[
        PipelineWarning("pii_entity_check_incomplete"),
    ])
    task.results = [result]
    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: out.parent, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    url = f"/api/v1/tasks/{task.task_id}"
    asset = await api_client.get(url + "/assets/document.md")
    assert asset.status_code == 200
    assert asset.text.startswith(notice)
    structured = await api_client.get(url + "/result.json")
    assert structured.status_code == 200
    assert structured.json()["document"]["markdown"].startswith(notice)
    response = await api_client.get(url + "/download?formats=pptx,json")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read("document.md").decode().startswith(notice)
        structured_doc = json.loads(archive.read("document.json"))["document"]
        assert structured_doc["title"] == "document"
        assert structured_doc["markdown"].startswith(notice)
        slides = Presentation(io.BytesIO(archive.read("document.pptx"))).slides
        assert any(notice in shape.text for shape in slides[0].shapes
                   if shape.has_text_frame)
    assert (out / "document.md").read_text() == legacy
    assert not list(out.glob(".partial-*"))
    for _ in range(2):
        request_markdown = result.markdown
        saved = await api_client.put(
            url + "/results/0", json={"markdown": request_markdown},
        )
        assert saved.status_code == 200
        # 界面确认保存时也要看到实际交付的说明，原样保存无需再传整份正文。
        receipt = saved.json()
        assert receipt.get("markdown", request_markdown) == result.markdown
        assert ("markdown" in receipt) == (result.markdown != request_markdown)
    assert result.markdown.count(notice) == 1
    assert (out / "document.md").read_text() == result.markdown


async def test_late_slide_field_shared_by_request_layout_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """早窗结束后出现署名；模型还追加另一条署名。分别核对请求、缓存和定位。"""
    from pptx import Presentation

    from docrestore.output.exporters.pptx import PptxExporter

    out = tmp_path / "out"
    person, added = "Arden Vale", "Sorrel Wren"
    title = "Presentation"
    page = _make_page(out, "later", f"{title}\n\nPresenter:\n{person}")
    page.layout_regions = [
        LayoutRegion((0, 0, 60, 12), "header", "A running header"),
        LayoutRegion((0, 14, 60, 26), "text", "Presenter:"),
        LayoutRegion((0, 28, 60, 40), "text", person),
    ]
    with Image.new("RGB", page.image_size, "white") as image:
        image.save(page.image_path)
    page.geometry_image_path = page.image_path
    page.geometry_sha256 = hashlib.sha256(page.image_path.read_bytes()).hexdigest()
    page.coordinate_space = "input"
    pages = [_make_page(out, f"earlier{i}", f"Slide {i}") for i in range(5)] + [page]
    cfg = PIIConfig(enable=True, ner_backend="none")
    pipeline, llm, sent, _ = _review_pipeline(
        pages, monkeypatch, transform=lambda text: f"{text}\n\nSpeaker: {added}",
    )
    llm.enable_cache = True
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=cfg,
        ppt=PowerPointRestoreConfig(enable=True, rectify=False),
    )
    assert len(sent) == len(pages)
    assert all(person not in content for pair in sent for content in pair)
    [presentation] = [prediction for _, prediction in sent if title in prediction]
    assert f"Presenter:\n{cfg.person_name_placeholder}" in presentation
    layout = load_ppt_layout(out)
    assert layout is not None
    assert [r.content for r in layout.pages[-1].regions] == [
        "A running header", "Presenter:", cfg.person_name_placeholder,
    ]
    files = [
        result.output_path, *list((out / ".llm_cache_private_v2").glob("*/*.json")),
    ]
    assert len(files) > 1
    for path in files:
        text = path.read_text("utf-8")
        assert person not in text
        assert added not in text
    exported = out / "checked-split-field.pptx"
    PptxExporter().export(result.output_path, out, exported)
    presentation_file = Presentation(str(exported))
    slide_text = "\n".join(
        str(shape.text) for slide in presentation_file.slides for shape in slide.shapes
        if shape.has_text_frame
    )
    assert person not in slide_text
    assert added not in slide_text
    assert "Presenter:" in slide_text
    assert cfg.person_name_placeholder in slide_text


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_layout_only_signature_reaches_document_and_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool, refine: bool,
) -> None:
    """版面中的署名为正文提供上下文；下载稿和请求均须使用同一处编辑。"""
    person = "Avery Vale"
    source = f"Presentation by {person}.\n\nFurther technical discussion."
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}")]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none")

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )

    assert person not in result.output_path.read_text("utf-8")
    assert pii.person_name_placeholder in result.markdown
    assert bool(sent) is refine
    assert all(person not in content for pair in sent for content in pair)


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("form", ["html", "inline", "url", "mixed"])
async def test_layout_entity_encoded_in_source_never_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
    ppt: bool, refine: bool, form: str,
) -> None:
    """版面姓名有等价写法时，不外发并只交付标记未完成的正文。"""
    person = "Avery Vale"
    variants = {
        "html": person.replace(" ", "&#32;"),
        "inline": person.replace("Vale", "**Vale**"),
        "url": person.replace(" ", "%20"),
        "mixed": f"{person} and {person.replace(' ', '&#32;')}",
    }
    out = tmp_path / "out"
    page = _make_page(out, "page", f"Presentation by {variants[form]}.")
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}")]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert not sent
    assert result.entity_check_incomplete
    assert result.output_path.read_text("utf-8").startswith("脱敏检查未完成。")
    assert any(w.code == "pii_layout_unavailable" for w in result.warnings)
    assert person not in (out / ".quality_report.json").read_text("utf-8")


async def test_already_masked_encoded_layout_entity_can_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """等价写法已被显式敏感词覆盖时，不应再次误报映射歧义。"""
    person = "Avery Vale"
    encoded = person.replace(" ", "&#32;")
    out = tmp_path / "out"
    page = _make_page(out, "page", f"Presentation by {encoded}.")
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}")]
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    pii = PIIConfig(
        enable=True, ner_backend="none",
        custom_sensitive_words=[CustomWord(word=encoded)],
    )

    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    assert encoded not in delivered
    assert pii.custom_words_placeholder in delivered


def test_layout_variant_does_not_join_text_across_redacted_span() -> None:
    """已遮盖范围不能删除后拼接成一个原本不存在的版面实体。"""
    from docrestore.pipeline.pipeline import _has_unmapped_layout_variant

    source = "AverySECRET Vale"
    pii = PIIConfig(
        enable=True, ner_backend="none",
        custom_sensitive_words=[CustomWord(word="SECRET")],
    )
    checked = PIIGuard(pii).check_source_fields(source)
    assert checked.applied_spans
    assert not _has_unmapped_layout_variant(source, "Avery Vale", checked)


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("block", [False, True])
async def test_ambiguous_layout_signature_never_publishes_raw_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool, refine: bool,
    block: bool,
) -> None:
    """无法确定署名位置时禁止发送，并明确标记部分遮盖稿。"""
    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}."
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}")]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    pii = PIIConfig(
        enable=True, ner_backend="none", block_cloud_on_detect_failure=block,
    )

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )

    assert not sent
    assert result.entity_check_incomplete
    assert result.output_path.read_text("utf-8").startswith("脱敏检查未完成。")
    assert any(w.code == "pii_layout_unavailable" for w in result.warnings)
    report = (out / ".quality_report.json").read_text("utf-8")
    assert person not in report


@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("evidence_first", [False, True])
async def test_layout_signature_survives_overlapping_document_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
    evidence_first: bool,
) -> None:
    """首张照片的已确认署名位于重叠区时，后页留存的原文也须遮盖。"""
    person = "Avery Vale"
    shared = f"Presenter {person}\nShared explanation"
    out = tmp_path / "out"
    pages = [
        _make_page(out, "first", f"Opening paragraph.\n\n{shared}"),
        _make_page(out, "second", f"{shared}\n\nClosing paragraph."),
    ]
    pages[1].layout_regions = [
        LayoutRegion((0, 30, 100, 50), "text", shared.splitlines()[0]),
    ]
    pages[0 if evidence_first else 1].layout_regions.append(
        LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}"),
    )
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none")

    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)

    delivered = result.output_path.read_text("utf-8")
    assert person not in delivered
    assert delivered.count(pii.person_name_placeholder) == 1
    assert bool(sent) is refine
    assert all(person not in content for pair in sent for content in pair)
    if (out / DOC_LAYOUT_FILENAME).exists():
        assert person not in (out / DOC_LAYOUT_FILENAME).read_text("utf-8")


@pytest.mark.parametrize("refine", [False, True])
async def test_layout_signature_survives_three_repeated_source_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """连续重拍三次时，首张的署名证据应到达最终保留的第三张。"""
    person = "Avery Vale"
    shared = f"Presenter {person}\nShared explanation"
    out = tmp_path / "out"
    pages = [
        _make_page(out, "first", f"Opening paragraph.\n\n{shared}"),
        _make_page(out, "second", shared),
        _make_page(out, "third", f"{shared}\n\nClosing paragraph."),
    ]
    pages[0].layout_regions = [
        LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}"),
    ]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none")

    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)

    delivered = result.output_path.read_text("utf-8")
    assert person not in delivered
    assert delivered.count(pii.person_name_placeholder) == 1
    assert bool(sent) is refine
    assert all(person not in content for pair in sent for content in pair)


@pytest.mark.parametrize("ppt", [False, True])
async def test_partly_redacted_duplicate_still_requires_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool,
) -> None:
    """正文命中一处同名项不能证明版面署名恰好对应那一处。"""
    person = "Avery Vale"
    out = tmp_path / "out"
    page = _make_page(out, "page", f"Author: {person}\n\nMention {person}.")
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", f"Speaker: {person}")]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch)

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert not sent
    assert result.entity_check_incomplete
    delivered = result.output_path.read_text("utf-8")
    assert delivered.startswith("脱敏检查未完成。")
    assert "Author: [人名]" in delivered


@pytest.mark.parametrize("refine", [False, True])
async def test_layout_evidence_cannot_rewrite_cross_page_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """跨页代码围栏内的同形内容不能被只在版面出现的署名误改。"""
    person = "Avery Vale"
    out = tmp_path / "out"
    pages = [
        _make_page(out, "first", "Example:\n\n```text\n"),
        _make_page(out, "second", f"{person}\n```\n\nEnd of example."),
    ]
    pages[1].layout_regions = [
        LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}"),
    ]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    if refine:
        with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
            await pipeline.process_many(
                tmp_path, out, llm=llm,
                pii=PIIConfig(enable=True, ner_backend="none"),
            )
        assert not (out / "document.md").exists()
    else:
        result = await pipeline.process_many(
            tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
        )
        delivered = result.output_path.read_text("utf-8")
        assert result.entity_check_incomplete
        assert delivered.startswith("脱敏检查未完成。")
        assert re.search(r"```text\s+" + re.escape(person) + r"\n```", delivered)
    assert all(person not in content for pair in sent for content in pair)


@pytest.mark.parametrize("refine", [False, True])
async def test_unprojectable_layout_keeps_its_body_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    """某个定位块切入姓名时放弃该定位，不得同时丢失正文里的脱敏编辑。"""
    person = "Avery Vale"
    out = tmp_path / "out"
    page = _make_page(out, "page", f"Presentation by {person}.")
    page.layout_regions = [
        LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}"),
        LayoutRegion((0, 30, 100, 50), "text", person[1:5]),
    ]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, ner_backend="none"),
    )
    assert person not in result.output_path.read_text("utf-8")
    assert all(person not in content for pair in sent for content in pair)


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_layout_partial_context_locates_only_its_occurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool, refine: bool,
) -> None:
    """整块有 OCR 差异时，唯一局部上下文仍可定位而不改同形术语。"""
    person = "Avery Vale"
    occurrence = f"Recorded by {person} for the committee"
    technical = f"The {person} protocol remains enabled."
    layout_text = f"{occurrence}; layout-only suffix"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if layout_text not in text:
                return ()
            start = text.index(person)
            return (EntityOccurrence(start, start + len(person), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", f"{occurrence}.\n\n{technical}")
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout_text)]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, redact_org_name=False)

    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert occurrence not in delivered
    assert occurrence.replace(person, pii.person_name_placeholder) in delivered
    assert technical in delivered
    assert all(occurrence not in item for pair in sent for item in pair)


@pytest.mark.parametrize("all_checked", [False, True])
async def test_local_ambiguous_layout_requires_all_occurrences_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, all_checked: bool,
) -> None:
    """无法证明所有候选已检查时，只能交付带提示的部分遮盖稿。"""
    person = "Avery Vale"
    repeated = f"Recorded by {person} for the committee."
    source = (
        f"{repeated}\n\nFirst independent note.\n\n"
        f"{repeated}\n\nSecond independent note."
    )

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            matches = list(re.finditer(re.escape(person), text))
            if len(matches) > 1 and not all_checked:
                matches = matches[:1]
            return tuple(
                EntityOccurrence(m.start(), m.end(), "person_name") for m in matches
            )

    detector = Detector()
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", repeated)]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=False)
    pii = PIIConfig(enable=True, redact_org_name=False)
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    if all_checked:
        assert delivered.count(pii.person_name_placeholder) == 2
        assert person not in delivered
        assert not result.entity_check_incomplete
    else:
        assert delivered.startswith("脱敏检查未完成。")
        assert result.entity_check_incomplete
        assert person in delivered
    assert not sent


async def test_local_layout_ner_respects_exact_reviewed_occurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """人工放行的精确正文命中不能被同一处版面 NER 命中重新遮盖。"""
    person = "Avery Vale"
    occurrence = f"Recorded by {person} for the committee"
    source = f"{occurrence}.\n\nThe {person} protocol remains enabled."
    layout_text = f"{occurrence}; layout-only suffix"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if occurrence not in text:
                return ()
            start = text.index(person)
            return (EntityOccurrence(start, start + len(person), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout_text)]
    pii = PIIConfig(enable=True, redact_org_name=False)
    anchored = f"<!-- page: {page.image_path.name} -->\n{source}"
    review = PIIGuard(pii).redact_document(
        anchored, for_review=True, page_names={page.image_path.name},
    )
    assert len(review.review_ids) == 1
    pii.reviewed_local_entities = frozenset(review.review_ids)
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=False)

    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    assert occurrence in delivered
    assert pii.person_name_placeholder not in delivered
    assert not sent


async def test_local_review_cannot_override_layout_signature_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """用户放行正文模型误检，不会放行版面中确定的署名字段。"""
    person = "Avery Vale"
    source = f"{person} described the procedure."

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if person not in text:
                return ()
            start = text.index(person)
            return (EntityOccurrence(start, start + len(person), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}")]
    pii = PIIConfig(enable=True, redact_org_name=False)
    anchored = f"<!-- page: {page.image_path.name} -->\n{source}"
    review = PIIGuard(pii).redact_document(
        anchored, for_review=True, page_names={page.image_path.name},
    )
    assert len(review.review_ids) == 1
    pii.reviewed_local_entities = frozenset(review.review_ids)
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)

    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    delivered = result.output_path.read_text("utf-8")
    assert person not in delivered
    assert pii.person_name_placeholder in delivered


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_unique_layout_context_preserves_homonymous_technical_term(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool, refine: bool,
) -> None:
    """块上下文可定位某一处人名时，另一处同形技术术语不得被全局替换。"""
    person = "Avery Vale"
    mention = f"By {person}"
    technical = f"The {person} protocol remains enabled."
    layout_context = f"Author\n{mention}"
    source = f"Author\n\n{mention}\n\n{technical}"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(layout_context)
            if start < 0:
                return ()
            start += layout_context.index(person)
            return (EntityOccurrence(start, start + len(person), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    page = _make_page(out, "page", source)
    page.layout_regions = [
        LayoutRegion((0, 0, 100, 20), "text", "Author"),
        LayoutRegion((0, 30, 100, 50), "text", mention),
    ]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, redact_org_name=False)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert technical in delivered
    assert mention not in delivered
    assert f"By {pii.person_name_placeholder}" in delivered
    assert all(mention not in content for pair in sent for content in pair)


async def test_page_entity_hit_is_not_lost_when_window_ner_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """页内模型命中不能因为相邻页改变模型上下文而在窗口检查时消失。"""
    person = "Avery Vale"
    first = f"Colleague {person} contributed."

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return [], []

        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            if text != first:
                return ()
            start = text.index(person)
            return (EntityOccurrence(start, start + len(person), "person_name"),)

    detector = Detector()
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    pages = [
        _make_page(out, "first", first),
        _make_page(out, "second", "Unrelated following page."),
    ]
    pages[0].layout_regions = [LayoutRegion((0, 0, 100, 20), "text", first)]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch)
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=PIIConfig(enable=True, redact_org_name=False),
    )
    assert person not in result.output_path.read_text("utf-8")
    assert all(person not in content for pair in sent for content in pair)


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("has_repeat", [False, True])
async def test_review_image_identity_across_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, *,
    ppt: bool, refine: bool, has_repeat: bool,
) -> None:
    """验证发布文件、真实压缩包、正文和定位索引共同指向原裁图。"""
    out = tmp_path / "out"
    word, code = "Orchid", "Flower"
    crop_source = "images/71.png"
    page = _make_page(out, word, f"# {word} overview\n\n![drawing]({crop_source})")
    if has_repeat:
        page.raw_text += "\n" + "wm" * 6000
    with Image.new("RGB", page.image_size, "white") as original:
        original.save(page.image_path)
    page.geometry_image_path = page.image_path
    page.geometry_sha256 = hashlib.sha256(page.image_path.read_bytes()).hexdigest()
    page.coordinate_space = "input"
    page.layout_regions = [
        LayoutRegion((0, 0, 8, 2), "text", "overview"),
        LayoutRegion((0, 2, 8, 6), "image", "", image_ref=crop_source),
    ]
    assert page.output_dir is not None
    figure = page.output_dir / crop_source
    with Image.new("RGB", (3, 5), "red") as image:
        image.save(figure)
    (out / "images").mkdir()
    stale = f"images/{word}_7.png"
    (out / stale).write_bytes(b"previous conversion")
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=word, code=code),
    ])
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    md = result.output_path.read_text("utf-8")
    ref = re.search(r"!\[drawing\]\(([^)]+)\)", md)
    assert ref
    assert word not in md
    assert code in md
    assert (out / ref[1]).read_bytes() == figure.read_bytes()
    assert len(sent) == int(refine and not has_repeat)
    if has_repeat:
        assert "wm" * 6000 in md
    assert all(word not in part for pair in sent for part in pair)
    if ppt:
        slides = load_ppt_layout(out)
        assert slides
        regions = slides.pages[0].regions
        assert [r.image_ref for r in regions if r.image_ref] == [ref[1]]
    else:
        layout = load_doc_layout(out)
        assert layout
        assert [b.image_ref for b in layout.pages[0].blocks if b.image_ref] == [ref[1]]
        assert result.doc_title == f"{code} overview"
    assert f"<!-- page: {page.image_path.name} -->" in result.markdown
    payload = routes._build_result_zip_bytes(out, [], export_formats=["json"])
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert [n for n in archive.namelist() if n.startswith("images/")] == [ref[1]]
        assert archive.read("document.md").decode() == md
        assert archive.read(ref[1]) == figure.read_bytes()
        public_json = archive.read("document.json")
        assert word.encode() not in public_json
        exported = json.loads(public_json)
        page_id = exported["pages"][0]["filename"]
        assert page_id == exported["layout"]["pages"][0]["filename"]
        page_ids = {b["geometry"]["page"] for b in exported["document"]["blocks"]}
        assert page_ids == {page_id}
        assert not exported["unreferenced_assets"]
        report = json.loads(archive.read(".quality_report.json"))
        if has_repeat:
            assert any(issue["page"] for issue in report["issues"])
        assert word not in json.dumps(report)

    manager = routes._get_manager()
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: out.parent, StorageArea.UPLOADS: tmp_path / "uploads",
    })
    monkeypatch.setattr(manager, "_storage", storage)
    task = Task("image-review", TaskStatus.COMPLETED, str(out), str(out), pii=pii)
    task.results = [result]
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    url = f"/api/v1/tasks/{task.task_id}"
    assert (await api_client.get(f"{url}/result.json")).json() == exported
    served = await api_client.get(f"{url}/assets/{ref[1]}")
    assert served.content == figure.read_bytes()
    assert (await api_client.get(f"{url}/assets/{stale}")).status_code == 404
    manual = await api_client.post(f"{url}/crop-figure", json={
        "source_filename": page.image_path.name,
        "box": {"x0": 1, "y0": 1, "x1": 30, "y1": 20},
    })
    assert manual.status_code == 200
    manual_path = manual.json()["asset_path"]
    assert (await api_client.get(f"{url}/assets/{manual_path}")).status_code == 200
    payload = routes._build_result_zip_bytes(out, [], export_formats=["json"])
    with zipfile.ZipFile(io.BytesIO(payload)) as updated:
        assert set(updated.namelist()) - set(archive.namelist()) == {manual_path}
        assets = json.loads(updated.read("document.json"))["unreferenced_assets"]
        assert [asset["path"] for asset in assets] == [manual_path]


@pytest.mark.parametrize("delta", [-4, 0, 4])
async def test_review_cut_inside_generated_image_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delta: int,
) -> None:
    out = tmp_path / "out"
    phone = "13812345678"
    intro = "".join(f"p{i:05d} " for i in range(200))
    # 第一次自然切到长行边界，第二次在图片目录或后缀附近硬切。
    long_line = (
        "".join(f"{i:05x} " for i in range(245))
        + "x" * (11 + delta) + "![](images/0.png)"
    )
    tail = "".join(f" {i:07x}" for i in range(300))
    page = _make_page(out, phone, intro + "\n\n" + long_line + tail)
    assert page.output_dir is not None
    figure = page.output_dir / "images/0.png"
    figure.write_bytes(b"figure bytes")
    _patch_detector(monkeypatch, [])
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch)
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1500)
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=_pii())
    assert len(sent) >= 3
    assert all(phone not in part for pair in sent for part in pair)
    ref = re.search(r"!\[\]\(([^)]+)\)", result.output_path.read_text("utf-8"))
    assert ref
    assert phone not in ref[1]
    assert (out / ref[1]).read_bytes() == figure.read_bytes()


@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("check", ["empty", "range"])
async def test_review_empty_projection_and_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: str, *, refine: bool,
) -> None:
    out = tmp_path / "out"
    mail = "person@example.test"
    addresses = ("10.0.0.1", "10.0.0.9")
    public = "node-10.0.0.9.example.test"
    pages = [_make_page(out, "first", mail),
             _make_page(out, "second", "-".join(addresses) + "\n" + public)]
    _patch_detector(monkeypatch, [])
    pii = PIIConfig(enable=True, email_placeholder="")
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert bool(sent) == refine
    texts = [part for pair in sent for part in pair]
    for text in [*texts, result.output_path.read_text("utf-8")]:
        if check == "empty":
            assert mail not in text
        else:
            assert public in text
            assert "-".join([pii.internal_url_placeholder] * 2) in text
            assert all(ip not in text.replace(public, "") for ip in addresses)


async def test_review_title_matches_delivered_heading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    word, code = "Orchid", "Flower"
    out = tmp_path / "out"
    page = _make_page(out, "source", f"# {word} overview")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch)
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=word, code=code),
    ])
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert result.doc_title == f"{code} overview"
    assert f"# {result.doc_title}" == result.output_path.read_text("utf-8").strip()


async def test_review_gap_resolves_source_and_request_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "out"
    words = ["Orchid", "Magnolia"]
    pages = [_make_page(out, word, f"# {word} overview") for word in words]

    def add_gap(text: str) -> str:
        page_name = re.findall(r"<!-- page: (.*?) -->", text)[0]
        gap = (f'<!-- GAP: after_image={page_name}, '
               'context_before="a", context_after="b" -->')
        return text + "\n" + gap

    pipeline, llm, _, engine = _review_pipeline(pages, monkeypatch, transform=add_gap)
    llm.enable_gap_fill = True
    engine.reocr_page = AsyncMock(side_effect=["first body", "next body"])
    fill = AsyncMock(return_value="recovered paragraph")
    monkeypatch.setattr("docrestore.llm.base.BaseLLMRefiner.fill_gap", fill)
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=word, code=word) for word in words
    ])
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert [call.args[0] for call in engine.reocr_page.await_args_list] == [
        page.image_path for page in pages
    ]
    assert fill.await_args is not None
    gap, current, following, next_name = fill.await_args.args
    assert (current, following) == ("first body", "next body")
    assert all(w not in name for name in (gap.after_image, next_name) for w in words)
    assert result.gaps[0].filled
    assert result.gaps[0].after_image == pages[0].image_path.name
    assert result.markdown.index(fill.return_value) < result.markdown.index(words[1])


async def test_review_overlap_uses_source_and_later_table_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "out"
    repeated = "Notes\nPassword=example|Remarks"
    pages = [_make_page(out, "a", "# First\n" + repeated),
             _make_page(out, "b", repeated + "\n---|---\nitem|keep")]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch)
    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    for text in (sent[0][1], result.output_path.read_text("utf-8")):
        assert text.count("Notes") == text.count("Password=") == 1
        assert f"Password={pii.credential_placeholder}|Remarks\n---|---" in text


async def test_review_bounded_container_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "out"
    pages = [_make_page(out, f"p{i}", "\n".join(
        f"- list item {i}.{j} has a paragraph" for j in range(32)
    )) for i in range(60)]
    offsets: list[int] = []
    original = markup_mod._page_blocks

    def observe(
        text: str, offset: int, *, page_names: Collection[str] | None = None,
    ) -> tuple[markup_mod.MarkdownBlocks, str]:
        if page_names is None:
            offsets.append(offset)
        return original(text, offset, page_names=page_names or ())

    monkeypatch.setattr(markup_mod, "_page_blocks", observe)
    pipeline, llm, _, _ = _review_pipeline(pages, monkeypatch)
    result = await pipeline.process_many(tmp_path, out, llm=llm,
                                         pii=PIIConfig(enable=True, ner_backend="none"))
    assert pages[-1].raw_text.splitlines()[-1] in result.output_path.read_text("utf-8")
    assert max(offsets) < 2 * max(len(p.raw_text) for p in pages)


@pytest.mark.parametrize("repeat", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_review_value_with_label_on_previous_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, repeat: bool, refine: bool,
) -> None:
    """重拍区域只含值时也读取前页的标签，检查请求、记录数及保留下来的说明。"""
    out = tmp_path / "out"
    head, tail = "cross-page-private-head", "cross-page-private-tail"
    value = f"{head}|{tail}"
    repeated = value + "\nRetained note"
    label = "Password:"
    pages = [_make_page(out, "a", label + ("\n" + repeated if repeat else "")),
             _make_page(out, "b", repeated + "\nAdditional note")]
    pipeline, llm, sent, _ = _review_pipeline(pages, monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert len(sent) == int(refine)
    delivered = result.output_path.read_text("utf-8")
    for text in [delivered, *(s for pair in sent for s in pair)]:
        assert head not in text
        assert tail not in text
        assert pii.credential_placeholder in text
    assert delivered.count("Retained note") == 1


@pytest.mark.parametrize("refine", [False, True])
async def test_unavailable_refiner_uses_local_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    out = tmp_path / "out"
    name = "Morgan Reed"
    page = _make_page(out, "page", f"Author: {name}\n\nRetained note")
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none")
    result = await pipeline.process_many(
        tmp_path, out, llm=llm.model_copy(update={"model": ""}), pii=pii,
    )
    assert not sent
    delivered = result.output_path.read_text("utf-8")
    assert f"Author: {pii.person_name_placeholder}" in delivered
    assert name not in result.markdown
    assert not (out / "debug/reassembled.md").exists()


@pytest.mark.parametrize("refine", [False, True])
async def test_clean_transcript_container_exit_and_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refine: bool,
) -> None:
    out = tmp_path / "out"
    domain = "corp.example"
    suffix = "private-fixture-suffix"
    value = f"fixture|{suffix}"
    table = "A|B\n---|---"
    ipv6 = "[fd00::1]-[fd00::3]"
    source = (f"> A|B\n> ---|---\n{table}\nPassword={value}\n\n{table}\n"
              f"Password=fixture|retain\n\nNO_PROXY=.{domain},*.{domain}\n{ipv6}")
    page = _make_page(out, "page", source)
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    pii = PIIConfig(enable=True, ner_backend="none", sensitive_url_domains=[domain])
    result = await pipeline.process_many(tmp_path, out, llm=llm, pii=pii)
    assert bool(sent) == refine
    delivered = result.output_path.read_text("utf-8")
    for text in [delivered, *(s for pair in sent for s in pair)]:
        assert suffix not in text
        assert f"Password={pii.credential_placeholder}|retain" in text
        assert domain not in text
        assert "-".join([pii.internal_url_placeholder] * 2) in text


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("word", ["figure", "images"])
async def test_registered_figure_reference_survives_body_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: str, *, ppt: bool,
) -> None:
    from docrestore.processing.segmenter import StreamSegmentExtractor

    out = tmp_path / "out"
    display = "drawing"
    index = "0" if word == "figure" else "13812345678"
    raw = f"images/{index}.png"
    prefix = "".join(f"p{i:05d} " for i in range(180))
    page = _make_page(out, "source", prefix + f"![{word}]({raw}) end")
    assert page.output_dir
    crop = page.output_dir / raw
    crop.write_bytes(b"registered crop")
    _patch_detector(monkeypatch, [])
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch)
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1200)
    monkeypatch.setattr(
        StreamSegmentExtractor, "_find_cut_position",
        lambda self, text, offset, target: (
            text.index("_OCR/images") + 1 if "_OCR/images" in text
            else min(offset + target, len(text))
        ),
    )
    pii = PIIConfig(enable=True, custom_sensitive_words=[
        CustomWord(word=word, code=display),
    ])
    result = await pipeline.process_many(
        tmp_path, out, llm=llm, pii=pii,
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )
    assert any("figure_000001_OCR/images/0.png" in prediction for _, prediction in sent)
    delivered = result.output_path.read_text("utf-8")
    if word == "images":
        assert all(index not in field for pair in sent for field in pair)
        assert index not in delivered
    link = re.search(rf"!\[{display}\]\(([^)]+)\)", delivered)
    assert link
    assert (out / link[1]).read_bytes() == crop.read_bytes()


@pytest.mark.parametrize(("separator", "cut_at", "keep_left", "keep_right"), [
    ("\n\n", 2, "", ""), ("\n\n", 2, "\n", ""), ("\n\n", 1, "", "\n"),
    (" ", 0, "", ""), (" ", 1, "", ""), ("  ", 1, " ", ""),
])
async def test_refined_paragraph_and_word_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, separator: str, cut_at: int,
    keep_left: str, keep_right: str,
) -> None:
    from docrestore.processing.segmenter import StreamSegmentExtractor

    out = tmp_path / "out"
    left, right = "first clause ends", "second clause starts"
    body = "".join(f"p{i:05d} " for i in range(180)) + left + separator + right
    page = _make_page(out, "page", body)

    def trim(text: str) -> str:
        return (text.rstrip() + keep_left if left in text
                else keep_right + text.lstrip())

    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, transform=trim)
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1200)
    monkeypatch.setattr(
        StreamSegmentExtractor, "_find_cut_position",
        lambda self, text, offset, target: text.index(left) + len(left) + cut_at,
    )
    result = await pipeline.process_many(tmp_path, out, llm=llm,
                                         pii=PIIConfig(enable=True, ner_backend="none"))
    assert len(sent) == 2
    assert left + separator + right in result.output_path.read_text("utf-8")


async def test_review_retain_corrected_indentation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "out"
    # 保持原长度，避免周期性填充触发整页长重复保护，跳过本例要核验的精修。
    prefix = "".join(f"p{i:05d} " for i in range(176))
    source = f"# intro\n{prefix}\n\n```python\ndef f():\nreturn 42\n```"
    page = _make_page(out, "source", source)
    line = "return 42"
    pipeline, llm, sent, _ = _review_pipeline(
        [page], monkeypatch, transform=lambda s: s.replace(line, "    " + line),
    )
    # 固定切点以独立核验重组语义，真实传输与缓存调用保留。
    from docrestore.processing.segmenter import StreamSegmentExtractor

    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1150)
    monkeypatch.setattr(StreamSegmentExtractor, "_find_cut_position",
                        lambda self, text, offset, target: text.index(line))
    result = await pipeline.process_many(tmp_path, out, llm=llm,
                                         pii=PIIConfig(enable=True, ner_backend="none"))
    assert len(sent) == 2
    assert sent[1][1].startswith(line)
    assert "def f():\n    " + line in result.output_path.read_text("utf-8")
