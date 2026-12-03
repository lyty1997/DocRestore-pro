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
import re
import zipfile
from collections.abc import Callable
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
from docrestore.models import Gap, LayoutRegion, PageOCR, RefineContext, RefinedResult
from docrestore.output.doc_meta_sidecar import load_doc_meta
from docrestore.output.layout_sidecar import DOC_LAYOUT_FILENAME, load_doc_layout
from docrestore.output.ppt_layout import load_ppt_layout
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME
from docrestore.pipeline.config import (
    CustomWord,
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PipelineConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.rate_controller import RateController
from docrestore.pipeline.task_manager import Task, TaskStatus
from docrestore.privacy import document as document_mod
from docrestore.privacy import guard as guard_mod
from docrestore.privacy import markup as markup_mod
from docrestore.privacy.ner import EntityOccurrence, NERUnavailableError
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


def _patch_detector(
    monkeypatch: pytest.MonkeyPatch, persons: list[str],
) -> None:
    """注入本地 NER detector（返回固定人名），拦截 guard.get_detector。"""
    monkeypatch.setattr(
        guard_mod, "get_detector", lambda models: _FakeDetector(persons),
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
    assert len(visited) == 1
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
            start = text.rindex(person)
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
        caches = list((out / ".llm_cache").glob("*.json"))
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
    intro = " ".join(["introductory"] * 110)
    line = "abcde " * 247 + "abcd" + word + " lorem" * 480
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
    assert len(seen) == 1
    assert signature in seen[0]
    assert word in seen[0]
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


async def test_local_document_duplicate_report_publishes_counts_and_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    """同名不同段、被移除章节和重复表三类信号均不能将正文摘录带回质量报告。"""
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
    await pipeline.process_many(tmp_path, out, llm=cfg.llm, pii=pii)
    saved = (out / ".quality_report.json").read_text("utf-8")
    issues = {issue["code"]: issue for issue in json.loads(saved)["issues"]}
    assert private not in saved
    assert issues["llm.final_duplicate_h2"]["metadata"] == {"count": 1}
    for code in ("llm.final_duplicate_table_removed", "llm.final_duplicate_h2_removed"):
        metadata = issues[code]["metadata"]
        assert metadata["count"] == 1
        assert set(metadata["details"][0]) == {"kept_index", "removed_index"}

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


async def test_late_slide_field_shared_by_request_layout_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """早窗结束后出现署名；模型还追加另一条署名。分别核对请求、缓存和定位。"""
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
    files = [result.output_path, *list((out / ".llm_cache").glob("*.json"))]
    assert len(files) > 1
    for path in files:
        text = path.read_text("utf-8")
        assert person not in text
        assert added not in text


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_review_image_identity_across_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, *,
    ppt: bool, refine: bool,
) -> None:
    """验证发布文件、真实压缩包、正文和定位索引共同指向原裁图。"""
    out = tmp_path / "out"
    word, code = "Orchid", "Flower"
    crop_source = "images/71.png"
    page = _make_page(out, word, f"# {word} overview\n\n![drawing]({crop_source})")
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
    assert len(sent) == int(refine)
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
    intro = "initial paragraph " * 80
    # 第一次自然切到长行边界，第二次在图片目录或后缀附近硬切。
    long_line = "abcde " * 245 + "x" * (11 + delta) + "![](images/0.png)"
    page = _make_page(out, phone, intro + "\n\n" + long_line + " trailing" * 300)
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

    def observe(text: str, offset: int) -> tuple[markup_mod.MarkdownBlocks, str]:
        offsets.append(offset)
        return original(text, offset)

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
    page = _make_page(out, "source", "prefix " * 180 + f"![{word}]({raw}) end")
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
    body = "prefix " * 180 + left + separator + right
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
    source = "# intro\n" + "prefix " * 176 + "\n\n```python\ndef f():\nreturn 42\n```"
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
