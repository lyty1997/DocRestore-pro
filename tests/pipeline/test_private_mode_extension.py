# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""代码、PPT 与 PDF 的私有处理边界。"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from PIL import Image

from docrestore.pipeline.config import (
    CodeRestoreConfig, CustomWord, LLMConfig, OCRConfig, PIIConfig, PipelineConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.pipeline import Pipeline, _check_code_metadata_text
from docrestore.pipeline import private_canvas
from docrestore.pipeline.scheduler import PipelineScheduler
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus
from docrestore.api import routes
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage
from docrestore.privacy import document as document_mod
from docrestore.privacy import guard as guard_mod
from docrestore.privacy.ner import EntityOccurrence, NERUnavailableError
from docrestore.processing import slide_rectify
from docrestore.processing import code_file_grouping
from docrestore.output import code_renderer
from docrestore.ocr.base import (
    OCRWorkerRecoveredTimeout, WorkerBackedOCREngine, private_ocr_write_scope,
)
from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
from docrestore.ocr.paddle_ocr import PaddleOCREngine
from docrestore.processing.ide_meta_extract import PathCandidate
from tests.pipeline.test_code_pii_header import _build_source
from tests.pipeline.test_code_crop_geometry import _BasicLineEngine
from tests.pipeline.test_pii_early_window import _make_page, _review_pipeline
from docrestore.models import LayoutRegion, PageOCR, TextLine
from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE, load_doc_meta
from docrestore.llm.egress_gate import (
    CloudEgressBlockedError, CloudEgressPolicy, egress_checked_code_request,
    egress_scope, enforce_egress, register_checked_code_source,
)
from docrestore.llm.prompts import CODE_REFINE_SYSTEM_PROMPT
from docrestore.llm.code_repair import _redact_diag_dict, _redact_path_candidate
from docrestore.privacy.guard import PIIGuard
from docrestore.privacy.redactor import EntityLexicon
from docrestore.supervisor.base import ProcessTerminationError, SupervisedProcess


async def test_code_header_entity_is_redacted_only_at_detected_occurrence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一个注释里的署名不能改写别处同形术语，其他文件也应独立检查。"""
    name = "Cedar Ridge"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if f"Author: {name}" in text else [], [])

        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            return tuple(
                EntityOccurrence(match.end() - len(name), match.end(), "person_name")
                for match in re.finditer(re.escape(f"Author: {name}"), text)
            )

    monkeypatch.setattr(guard_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    first = _build_source(
        f"// Author: {name}\n// Protocol: {name}\nint value = 1;\n", "one.cc",
    )
    second = _build_source(f"// Protocol: {name}\nint value = 2;\n", "two.cc")
    pii = PIIConfig(enable=True, redact_org_name=False)

    blocked, _ = await Pipeline.__new__(Pipeline)._redact_code_pii([first, second], pii)

    assert not blocked
    assert f"Author: {pii.person_name_placeholder}" in first.merged_text
    assert f"Protocol: {name}" in first.merged_text
    assert f"Protocol: {name}" in second.merged_text


def test_code_comment_positions_survive_markup_and_out_of_order_masks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """使用真实的 spaCy 适配器核对送模窗口和原始编辑坐标。"""
    from docrestore.pipeline.pipeline import _project_code
    from docrestore.privacy.ner import SpacyEntityDetector

    name, email = "Cedar Ridge", "contact@example.invalid"
    licence = "    // Licensed under the MIT License.\r\n"
    header = (licence + f"\t// Contact: {email}\r\n"
              f"    // Author: `{name}` and <{name}>\r\n")
    body = f'const char* tag = "{name}";\r\n'
    seen: list[str] = []

    class Model:
        max_length = 1000

        def __call__(self, text: str) -> SimpleNamespace:
            seen.append(text)
            return SimpleNamespace(ents=[
                SimpleNamespace(label_="PERSON", start_char=m.start(), end_char=m.end())
                for m in re.finditer(re.escape(name), text)
            ])

    detector = SpacyEntityDetector(["fixture"])
    monkeypatch.setattr("docrestore.privacy.ner._load_models", lambda _: [Model()])
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    cfg = PIIConfig(enable=True, redact_org_name=False)
    checked = _project_code(header + body, PIIGuard(cfg), None)
    expected = header.replace(email, cfg.email_placeholder).replace(
        name, cfg.person_name_placeholder,
    )
    assert checked == expected + body
    assert [len(s) for s in seen] == [len(header)]
    assert email not in seen[0]
    assert "MIT License" not in seen[0]


@pytest.mark.parametrize("mode", ["single", "multi", "warmup"])
async def test_manager_reports_private_worker_termination_failure_on_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, api_client: AsyncClient,
) -> None:
    """子文档、冷启动及任务取消都应交付真实收尾错误。"""
    images = tmp_path / "images"
    for folder in ([images] if mode == "single" else [images / "a", images / "b"]):
        folder.mkdir(parents=True)
        Image.new("RGB", (16, 16), "white").save(folder / "p.png")
    pipe = Pipeline(PipelineConfig(llm=LLMConfig(model="")))
    started = asyncio.Event()
    async def process_leaf(*args: Any, **kwargs: Any) -> Any:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise ProcessTerminationError(42) from None

    monkeypatch.setattr(pipe, "process_many", process_leaf)
    monkeypatch.setattr(pipe, "_will_stream_refine", lambda *args: mode == "warmup")
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path / "outputs",
        StorageArea.UPLOADS: tmp_path / "uploads",
    })
    manager = TaskManager(pipeline=pipe, storage=storage)
    monkeypatch.setattr(routes, "_get_manager", lambda: manager)
    task = manager.create_task(str(images), pii=PIIConfig(enable=True))
    bg = asyncio.create_task(manager.run_task(task.task_id))
    manager.register_running_task(task.task_id, bg)
    try:
        await asyncio.wait_for(started.wait(), 5)
        response = await api_client.post(f"/api/v1/tasks/{task.task_id}/cancel")
        assert response.status_code == 409
        assert ProcessTerminationError.code in response.text
        assert task.status is TaskStatus.FAILED
        assert task.error == ProcessTerminationError.code
    finally:
        await manager.shutdown()


@pytest.mark.parametrize("custom", [False, True])
async def test_code_license_reference_does_not_disable_identity_or_custom_word(
    monkeypatch: pytest.MonkeyPatch, *, custom: bool,
) -> None:
    """许可证名称保留，署名与用户指定的同词仍必须遮盖。"""
    acronym = "BSD"

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            return tuple(EntityOccurrence(m.start(), m.end(), "org_name")
                         for m in re.finditer(acronym, text))

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    source = _build_source(
        f"// Released under a {acronym}-style license.\n"
        f"// Author: {acronym}\nint value = 1;\n", "one.cc",
    )
    pii = PIIConfig(
        enable=True, redact_person_name=False,
        custom_sensitive_words=[CustomWord(word=acronym)] if custom else [],
    )
    await Pipeline.__new__(Pipeline)._redact_code_pii([source], pii)
    assert f"Author: {acronym}" not in source.merged_text
    assert (f"{acronym}-style license" in source.merged_text) is not custom


@pytest.mark.parametrize("header", [
    "    // Author: Cedar Ridge\r// Licensed under the MIT License.\r",
    "/* Author: Cedar Ridge */ // Licensed under the MIT License.\n",
])
def test_code_license_identity_context_ends_with_previous_comment(
    header: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上一条注释中的署名不能使独立许可证短语被当成机构。"""
    from docrestore.pipeline.pipeline import _project_code

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            return tuple(EntityOccurrence(m.start(), m.end(), "org_name")
                         for m in re.finditer("MIT License", text))

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PIIConfig(enable=True)
    source = header + "int main();"
    assert _project_code(source, PIIGuard(cfg), None) == source.replace(
        "Cedar Ridge", cfg.person_name_placeholder,
    )


async def test_license_name_does_not_exempt_a_named_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """许可证家族后附加的机构名仍按独立模型位置遮盖。"""
    organization = "WillowLabs"
    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            start = text.index(organization)
            return (EntityOccurrence(start, start + len(organization), "org_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    source = _build_source(f"// BSD-{organization} license\nint value = 1;\n")
    await Pipeline.__new__(Pipeline)._redact_code_pii(
        [source], PIIConfig(enable=True, redact_person_name=False),
    )
    assert organization not in source.merged_text
    assert "BSD-" in source.merged_text


def test_filename_extension_does_not_hide_identity_or_fail_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """扩展名不会制造跨界命中，路径其他部分仍按身份和结构化规则检查。"""
    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            matches = re.finditer(r"main\.cpp|Cedar|Willow", text)
            return tuple(
                EntityOccurrence(m.start(), m.end(), "org_name") for m in matches
            )

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    guard = PIIGuard(PIIConfig(enable=True))
    plain = _check_code_metadata_text("main.cpp", guard)
    spaced = _check_code_metadata_text("My Project/main.cpp", guard)
    identified = _check_code_metadata_text("Cedar Project/Willow.cpp", guard)
    email = _check_code_metadata_text("fixture@example.invalid.cpp", guard)
    assert plain.status == "complete"
    assert plain.text == "main.cpp"
    assert spaced.status == "complete"
    assert spaced.text == "My Project/main.cpp"
    assert identified.status == "complete"
    assert "Cedar" not in identified.text
    assert "Willow" not in identified.text
    assert "fixture@example.invalid" not in email.text
    custom = PIIGuard(PIIConfig(
        enable=True, custom_sensitive_words=[CustomWord(word=".cpp")],
    ))
    assert ".cpp" not in _check_code_metadata_text("main.cpp", custom).text


async def test_full_license_phrase_does_not_hide_other_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """整段许可证误命中不会阻断，许可证外机构仍需遮盖。"""
    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            matches = re.finditer(r"the MIT License|Licensed|Cedar Labs", text)
            return tuple(
                EntityOccurrence(m.start(), m.end(), "org_name") for m in matches
            )

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    source = _build_source(
        "// Licensed under the MIT License.\n// Author: Cedar Labs\nint value = 1;\n",
    )
    incomplete: list[bool] = []
    blocked, _ = await Pipeline.__new__(Pipeline)._redact_code_pii(
        [source], PIIConfig(enable=True), incomplete_sink=incomplete,
    )
    assert not blocked
    assert not incomplete
    assert "Licensed under the MIT License" in source.merged_text
    assert "Cedar Labs" not in source.merged_text


async def test_license_like_signature_is_not_exempted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """技术词出现在署名位置时不能因字面相同而放行。"""
    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            match = re.search("MIT License", text)
            if match is None:
                return ()
            return (EntityOccurrence(match.start(), match.end(), "org_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    source = _build_source("// By: MIT License\nint value = 1;\n")
    await Pipeline.__new__(Pipeline)._redact_code_pii(
        [source], PIIConfig(enable=True),
    )
    assert "MIT License" not in source.merged_text


def _capture_code_refine(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """在传输边界捕获真实请求并回显源码。"""
    sent: list[dict[str, Any]] = []

    async def echo(**kwargs: Any) -> SimpleNamespace:
        sent.append(kwargs)
        request = kwargs["messages"][1]["content"]
        body = request.split("---\n", 1)[1]
        response = json.dumps({
            "corrected_code": body, "corrections": [], "unresolved": [],
        })
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=response), finish_reason="stop",
        )])

    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", echo)
    return sent


async def test_private_code_default_models_keep_common_filename_and_license(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """安装默认模型时，真实代码入口可交付完整的源码和许可证。"""
    if any(importlib.util.find_spec(name) is None for name in (
        "spacy", "en_core_web_md", "zh_core_web_md",
    )):
        pytest.skip("本机未安装可选的默认实体模型")
    name = "Cedar Ridge"
    text = (f"    // Author: {name}\n"
            "// Licensed under the MIT License.\nint main() { return 0; }\n")
    source = _build_source(text, "main.cpp")
    monkeypatch.setattr(code_file_grouping, "group_into_files", lambda *args: [source])
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "out"
    sent = _capture_code_refine(monkeypatch)
    llm = LLMConfig(model="stub", enable_refine=True, enable_cache=False)
    pii = PIIConfig(enable=True)
    pipe = Pipeline(PipelineConfig(debug=False, llm=llm))
    pipe.set_ocr_engine(_BasicLineEngine())
    result = await pipe.process_many(
        images, output, llm=llm, pii=pii, code=CodeRestoreConfig(enable=True),
    )
    assert not result.entity_check_incomplete
    assert len(sent) == 1
    assert name not in json.dumps(sent[0]["messages"], ensure_ascii=False)
    assert (output / "files" / "main.cpp").read_text("utf-8") == text.replace(
        name, pii.person_name_placeholder,
    )
    assert (output / "files-index.json").is_file()


@pytest.mark.parametrize("unavailable", [False, True])
async def test_code_private_pipeline_keeps_raw_ocr_out_of_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
    *, unavailable: bool,
) -> None:
    """源码、Markdown、状态和磁盘交付必须共享隐私处理结果。"""
    email = "fixture@example.invalid"
    source = _build_source(f"// Contact: {email}\nint value = 1;\n", "one.cc")
    source.language = email
    source.pages[0].meta.language = email
    source.pages[0].meta.path_candidates = [PathCandidate(
        path="one.cc", filename="one.cc", language=email, source="tab",
        confidence=1.0, raw_text=f"OCR: {email}",
    )]
    source.flags.append(f"code.refine.rewrite_summary={email}")

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            del text
            if unavailable:
                raise NERUnavailableError("synthetic failure")
            return ()

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> Any:
            cache = output_dir / f"{image_path.stem}_OCR"
            cache.mkdir(parents=True, exist_ok=True)
            (cache / "result.mmd").write_text(f"// Contact: {email}", encoding="utf-8")
            return await super().ocr(image_path, output_dir)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(code_file_grouping, "group_into_files", lambda *args: [source])
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "out"
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(Engine())

    result = await pipe.process_many(
        images, output, pii=PIIConfig(enable=True, redact_org_name=False),
        code=CodeRestoreConfig(enable=True),
    )

    markdown = result.output_path.read_text("utf-8")
    assert markdown.startswith(INCOMPLETE_ENTITY_NOTICE) is unavailable
    assert result.entity_check_incomplete is unavailable
    assert email not in markdown
    if unavailable:
        assert not (output / "files").exists()
        assert not (output / "files-index.json").exists()
        assert "暂不交付独立源码文件" in markdown
        manager = routes._get_manager()
        monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
            StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
        }))
        task = Task("partial-code", TaskStatus.COMPLETED, str(images), str(output),
                    pii=PIIConfig(enable=True))
        task.results = [result]
        monkeypatch.setitem(manager._tasks, task.task_id, task)
        url = "/api/v1/tasks/partial-code"
        api_result = await api_client.get(url + "/result")
        assert api_result.status_code == 200
        assert api_result.json()["markdown"].startswith(INCOMPLETE_ENTITY_NOTICE)
        assert (await api_client.get(url + "/files/one.cc")).status_code == 404
        assert (await api_client.get(url + "/result.json")).status_code == 404
        assert (await api_client.get(url + "/results/0/result.json")).status_code == 404
        download = await api_client.get(url + "/download?formats=json")
        assert download.status_code == 200
        with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
            markdown = archive.read("document.md").decode()
            assert markdown.startswith(INCOMPLETE_ENTITY_NOTICE)
            assert not any(name.startswith("files/") for name in archive.namelist())
            assert "document.json" not in archive.namelist()
    else:
        assert email not in (output / "files" / "one.cc").read_text("utf-8")
    for path in output.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".mmd", ".json", ".cc"}:
            assert email not in path.read_text("utf-8")


async def test_private_code_rejects_unverified_old_files_without_removing_them(
    tmp_path: Path,
) -> None:
    """历史裁图可能含原始像素，不能与新的脱敏交付混用或自动删除。"""
    output = tmp_path / "output"
    old = output / ".old_crop" / "page.png"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"synthetic previous image")
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(_BasicLineEngine())
    with pytest.raises(ValueError, match="脱敏任务"):
        await pipe.process_many(
            tmp_path, output, pii=PIIConfig(enable=True),
            code=CodeRestoreConfig(enable=True),
        )
    assert old.read_bytes() == b"synthetic previous image"


async def test_private_code_can_retry_after_failure_before_first_page(
    tmp_path: Path,
) -> None:
    """首轮空几何目录允许续跑，未知旧产物仍由入口校验拒绝。"""
    class FailingEngine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> Any:
            raise RuntimeError("synthetic OCR failure")

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "out"
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(FailingEngine())
    pii = PIIConfig(enable=True, ner_backend="none")
    code = CodeRestoreConfig(enable=True)
    with pytest.raises(RuntimeError):
        await pipe.process_many(images, output, pii=pii, code=code)
    geometry = output / ".ocr_geometry"
    assert geometry.is_dir()
    assert not any(geometry.iterdir())
    pipe.set_ocr_engine(_BasicLineEngine())
    result = await pipe.process_many(images, output, pii=pii, code=code)
    assert result.output_path.is_file()


async def test_private_code_publishes_mode_before_marking_delivery_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """其他读取者在源码索引写入时仍见待处理状态，且模式已可识别。"""
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "out"
    source = _build_source("int value = 1;\n", "one.cc")
    monkeypatch.setattr(code_file_grouping, "group_into_files", lambda *args: [source])
    replace_original = Path.replace
    seen: list[tuple[bool, bool]] = []

    def observe_replace(path: Path, target: Path) -> Path:
        if target == output / "files-index.json":
            report = json.loads((output / ".quality_report.json").read_text("utf-8"))
            pending = any(
                i["code"] == "privacy.processing_pending" for i in report["issues"]
            )
            marker = (output / code_renderer.CODE_MODE_MARKER_FILENAME).is_file()
            seen.append((marker, pending))
        return replace_original(path, target)

    monkeypatch.setattr(Path, "replace", observe_replace)
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(_BasicLineEngine())
    await pipe.process_many(
        images, output, pii=PIIConfig(enable=True, ner_backend="none"),
        code=CodeRestoreConfig(enable=True),
    )
    assert seen == [(True, True)]


@pytest.mark.parametrize("kind", ["content", "file", "symlink"])
def test_private_code_rejects_unverified_geometry(
    tmp_path: Path, *, kind: str,
) -> None:
    """只放行真正的空目录；未知文件、普通文件和链接均不删除。"""
    output = tmp_path / "output"
    output.mkdir()
    geometry = output / ".ocr_geometry"
    if kind == "content":
        geometry.mkdir()
        (geometry / "unknown.json").write_text("unverified", encoding="utf-8")
    elif kind == "file":
        geometry.write_text("unverified", encoding="utf-8")
    else:
        target = tmp_path / "outside"
        target.mkdir()
        geometry.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="脱敏任务"):
        private_canvas.validate_private_code_leaf(output)
    assert geometry.exists() or geometry.is_symlink()


def test_private_photo_rejects_stale_code_mode_marker(tmp_path: Path) -> None:
    """旧模式标记不能让新照片结果被 JSON 导出器误认为代码。"""
    (tmp_path / code_renderer.CODE_MODE_MARKER_FILENAME).touch()
    with pytest.raises(ValueError, match="脱敏任务"):
        private_canvas.validate_private_photo_leaf(tmp_path)


@pytest.mark.parametrize("wait_for_lock", [True, False])
async def test_private_code_cancel_interrupts_lock_and_async_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, wait_for_lock: bool,
) -> None:
    """等待 GPU 和可取消的异步 OCR 都不应让任务等到它们自然结束。"""
    started = asyncio.Event()
    release_ocr = asyncio.Event()
    entered = asyncio.Event()

    class WaitingEngine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> Any:
            started.set()
            await release_ocr.wait()
            return await super().ocr(image_path, output_dir)

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(WaitingEngine())
    original = pipe._run_ocr_pages

    async def tracked(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        return await original(*args, **kwargs)

    monkeypatch.setattr(pipe, "_run_ocr_pages", tracked)
    lock = asyncio.Lock()
    if wait_for_lock:
        await lock.acquire()
    task = asyncio.create_task(pipe.process_many(
        images, tmp_path / "out", gpu_lock=lock,
        pii=PIIConfig(enable=True, ner_backend="none"),
        code=CodeRestoreConfig(enable=True),
    ))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if not wait_for_lock:
            await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.5)
        cancelled_promptly = task in done
        started_before_release = started.is_set()
    finally:
        if wait_for_lock and lock.locked():
            lock.release()
        release_ocr.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cancelled_promptly
    if wait_for_lock:
        assert not started_before_release


async def test_task_manager_cancel_does_not_wait_for_held_gpu_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任务管理器的取消接口也须在锁仍被其他任务持有时完成。"""
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    entered = asyncio.Event()
    started = asyncio.Event()

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> Any:
            started.set()
            return await super().ocr(image_path, output_dir)

    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(Engine())
    original = pipe._run_ocr_pages

    async def tracked(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        return await original(*args, **kwargs)

    monkeypatch.setattr(pipe, "_run_ocr_pages", tracked)
    scheduler = PipelineScheduler()
    await scheduler.gpu_lock.acquire()
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path / "outputs",
        StorageArea.UPLOADS: tmp_path / "uploads",
    })
    manager = TaskManager(pipeline=pipe, scheduler=scheduler, storage=storage)
    task = manager.create_task(
        str(images), pii=PIIConfig(enable=True, ner_backend="none"),
        code=CodeRestoreConfig(enable=True),
    )
    running = asyncio.create_task(manager.run_task(task.task_id))
    manager.register_running_task(task.task_id, running)
    cancelling: asyncio.Task[str | None] | None = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        cancelling = asyncio.create_task(manager.cancel_task(task.task_id))
        done, _ = await asyncio.wait({cancelling}, timeout=1)
        completed_with_lock_held = cancelling in done
        started_before_release = started.is_set()
    finally:
        scheduler.gpu_lock.release()
        if cancelling is not None:
            result = await cancelling
        else:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            result = None
        await manager.shutdown()
    assert result == ""
    assert task.status is TaskStatus.FAILED
    assert completed_with_lock_held
    assert not started_before_release


@pytest.mark.parametrize("engine_kind", ["paddle", "deepseek"])
@pytest.mark.parametrize("command", ["ocr", "ocr_batch"])
async def test_private_ocr_waits_for_started_worker_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine_kind: str, command: str,
) -> None:
    """任务取消两次时，已发出的 worker 写入仍须先结束。"""
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    engine: WorkerBackedOCREngine = (
        PaddleOCREngine(OCRConfig()) if engine_kind == "paddle"
        else DeepSeekOCR2Engine(OCRConfig())
    )

    def worker_write() -> dict[str, object]:
        started.set()
        release.wait(5)
        (tmp_path / "worker-result").write_text("synthetic", encoding="utf-8")
        finished.set()
        return {"ok": True}

    async def send(cmd: dict[str, object]) -> dict[str, object]:
        assert cmd["cmd"] == command
        return await asyncio.to_thread(worker_write)

    monkeypatch.setattr(engine, "_send_command_unprotected", send)
    with private_ocr_write_scope(True):
        task = asyncio.create_task(engine._send_command({"cmd": command}))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.1)
        returned_while_writing = task in done
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.wait(5)
    assert not returned_while_writing


async def test_private_ocr_drains_real_worker_response_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实子进程在取消后写盘时，工作区不能先释放。"""
    script = (
        "import json, pathlib, sys, time\n"
        "root = pathlib.Path(sys.argv[1])\n"
        "req = json.loads(sys.stdin.readline())\n"
        "print(json.dumps({'ok': True}), flush=True)\n"
        "(root / 'started').touch()\n"
        "while not (root / 'release').exists(): time.sleep(0.01)\n"
        "(root / 'late').write_text('synthetic')\n"
        "print(json.dumps({'ok': True, 'seq': req['seq']}), flush=True)\n"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c", script, str(tmp_path),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    engine = PaddleOCREngine(OCRConfig())
    monkeypatch.setattr(engine, "_process", process)
    with private_ocr_write_scope(True):
        task = asyncio.create_task(engine._send_command({"cmd": "ocr"}))
    try:
        async with asyncio.timeout(5):
            while not (tmp_path / "started").exists():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        task.cancel()
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.1)
        returned_while_writing = task in done
        (tmp_path / "release").touch()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (tmp_path / "late").read_text("utf-8") == "synthetic"
        assert not returned_while_writing
    finally:
        (tmp_path / "release").touch(exist_ok=True)
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            process.kill()
            await process.wait()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_private_ocr_command_timeout_restarts_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """整个私有命令受超时约束，包括 stdin drain 与连续的无效响应。"""
    engine = PaddleOCREngine(OCRConfig())
    restarted = asyncio.Event()

    async def stuck(cmd: dict[str, object]) -> dict[str, object]:
        del cmd
        await asyncio.Event().wait()
        return {}

    async def restart() -> None:
        restarted.set()

    monkeypatch.setattr(engine, "_process", object())
    monkeypatch.setattr(engine, "_get_timeout", lambda: 0.05)
    monkeypatch.setattr(engine, "_send_command_unprotected", stuck)
    monkeypatch.setattr(engine, "_restart_worker", restart)
    with (
        private_ocr_write_scope(True),
        pytest.raises(OCRWorkerRecoveredTimeout, match="响应超时"),
    ):
        await engine._send_command({"cmd": "ocr"})
    assert restarted.is_set()


async def test_private_ocr_unconfirmed_termination_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 终止结果未知时保留原异常，不能直接尝试重建。"""
    engine = PaddleOCREngine(OCRConfig())
    restarted = False

    async def failed(cmd: dict[str, object]) -> dict[str, object]:
        del cmd
        raise ProcessTerminationError(123)

    async def restart() -> None:
        nonlocal restarted
        restarted = True

    monkeypatch.setattr(engine, "_process", object())
    monkeypatch.setattr(engine, "_send_command_unprotected", failed)
    monkeypatch.setattr(engine, "_restart_worker", restart)
    with private_ocr_write_scope(True), pytest.raises(ProcessTerminationError):
        await engine._send_command({"cmd": "ocr"})
    assert not restarted


async def test_cancel_keeps_private_directory_until_worker_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取消后的真实写者仍在运行时，下一项任务也不能回收它的目录。"""
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    script = (
        "import json, pathlib, sys, time\n"
        "control = pathlib.Path(sys.argv[1])\n"
        "out = pathlib.Path(json.loads(sys.stdin.readline())['output_dir'])\n"
        "(control / 'started').touch()\n"
        "while not (control / 'release').exists(): time.sleep(0.01)\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'late').write_text('synthetic')\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c", script, str(tmp_path),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    engine = PaddleOCREngine(OCRConfig())
    restarting, unavailable = asyncio.Event(), asyncio.Event()

    async def cannot_terminate() -> None:
        restarting.set()
        await unavailable.wait()
        raise ProcessTerminationError(proc.pid)

    monkeypatch.setattr(engine, "_process", SupervisedProcess(proc, isolate_group=True))
    monkeypatch.setattr(engine, "_get_timeout", lambda: 1.0)
    monkeypatch.setattr(engine, "_restart_worker", cannot_terminate)

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> Any:
            await engine._send_command({"cmd": "ocr", "output_dir": str(output_dir)})
            return await super().ocr(image_path, output_dir)

    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(Engine())
    output = tmp_path / "out"
    task = asyncio.create_task(pipe.process_many(
        images, output, code=CodeRestoreConfig(enable=True),
        pii=PIIConfig(enable=True, ner_backend="none"),
    ))
    try:
        await asyncio.wait_for(restarting.wait(), 8)
        assert (tmp_path / "started").exists()
        work, = tmp_path.glob("docrestore-private-*/run-*")
        identity = work.stat()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        unavailable.set()
        with pytest.raises(ProcessTerminationError, match=ProcessTerminationError.code):
            await task
        with private_canvas.document_work_directory(output, private_canvas=True):
            assert work.stat().st_ino == identity.st_ino
            assert work.stat().st_mode & 0o777 == 0o700
        (tmp_path / "release").touch()
        await asyncio.wait_for(proc.wait(), 5)
        assert list(work.rglob("late"))
        # 其他命名空间看不见此 PID，不能把这一点当作退出证据。
        with monkeypatch.context() as other:
            other.setattr("docrestore.utils.workspace_writers.current_pid_scope",
                          lambda: None)
            with private_canvas.document_work_directory(output, private_canvas=True):
                assert work.is_dir()
        with private_canvas.document_work_directory(output, private_canvas=True):
            assert not work.exists()
        report = (output / ".quality_report.json").read_text("utf-8")
        assert ProcessTerminationError.code in report
        assert not list(output.rglob("late"))
    finally:
        unavailable.set()
        (tmp_path / "release").touch(exist_ok=True)
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        await asyncio.gather(task, return_exceptions=True)


class _PrivateRetryEngine(_BasicLineEngine):
    def __init__(
        self, worker: PaddleOCREngine, retry_kind: str, size: tuple[int, int],
    ) -> None:
        super().__init__()
        self.worker = worker
        self.retry_kind = retry_kind
        self.size = size

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        is_retry = (
            ".code_column_ocr" in output_dir.parts
            or output_dir.name.startswith(".code-meta-ocr-")
        )
        if is_retry:
            await self.worker._send_command({
                "cmd": "ocr", "output_dir": str(output_dir),
            })
            if self.retry_kind == "metadata":
                return PageOCR(image_path, (100, 100), "")
        if self.retry_kind == "metadata":
            lines = [TextLine(
                (30, 30, 360, 55),
                "src > left.cc > symbol  src > right.h", 0.99,
            )]
            for line_no in range(1, 7):
                y = 80 + (line_no - 1) * 20
                lines.extend((
                    TextLine((40, y, 55, y + 10), str(line_no), 0.99),
                    TextLine((80, y, 170, y + 10), "left();", 0.99),
                    TextLine((220, y, 235, y + 10), str(line_no), 0.99),
                    TextLine((260, y, 350, y + 10), "right();", 0.99),
                ))
            return PageOCR(image_path, self.size, "", text_lines=lines)
        return await super().ocr(image_path, output_dir)


@pytest.mark.parametrize("termination_failed", [False, True])
@pytest.mark.parametrize("retry_kind", ["column", "metadata"])
async def test_private_code_secondary_ocr_owns_late_worker_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, termination_failed: bool,
    retry_kind: str,
) -> None:
    """代码复识取消后，写者退出或确认存活前不能销毁工作区。"""
    images = tmp_path / "images"
    images.mkdir()
    size = (400, 200) if retry_kind == "metadata" else (80, 40)
    Image.new("RGB", size, "white").save(images / "page.png")
    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    script = (
        "import json, pathlib, sys, time\n"
        "control = pathlib.Path(sys.argv[1])\n"
        "req = json.loads(sys.stdin.readline())\n"
        "out = pathlib.Path(req['output_dir'])\n"
        "(control / 'secondary-started').touch()\n"
        "while not (control / 'release').exists(): time.sleep(0.01)\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'late').write_text('synthetic')\n"
        "print(json.dumps({'ok': True, 'seq': req['seq']}), flush=True)\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c", script, str(tmp_path),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    worker = PaddleOCREngine(OCRConfig())
    monkeypatch.setattr(worker, "_process", SupervisedProcess(proc, isolate_group=True))
    monkeypatch.setattr(
        worker, "_get_timeout", lambda: 0.6 if termination_failed else 5.0,
    )

    async def cannot_terminate() -> None:
        raise ProcessTerminationError(proc.pid)

    monkeypatch.setattr(worker, "_restart_worker", cannot_terminate)

    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(_PrivateRetryEngine(worker, retry_kind, size))
    output = tmp_path / "out"
    task = asyncio.create_task(pipe.process_many(
        images, output, pii=PIIConfig(enable=True, ner_backend="none"),
        code=CodeRestoreConfig(
            enable=True, secondary_column_ocr=retry_kind == "column",
        ),
    ))
    try:
        async with asyncio.timeout(5):
            while not (tmp_path / "secondary-started").exists():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        work, = tmp_path.glob("docrestore-private-*/run-*")
        identity = work.stat().st_ino
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.15)
        assert task not in done
        assert work.stat().st_ino == identity
        assert list(work.glob(".ocr-writer-*"))
        if retry_kind == "metadata":
            assert list(work.glob(".code-meta-ocr-*"))
        if termination_failed:
            with pytest.raises(ProcessTerminationError):
                await task
            with private_canvas.document_work_directory(output, private_canvas=True):
                assert work.stat().st_ino == identity
        (tmp_path / "release").touch()
        if not termination_failed:
            with pytest.raises(asyncio.CancelledError):
                await task
        await asyncio.wait_for(proc.wait(), 5)
        if termination_failed:
            assert list(work.rglob("late"))
            with private_canvas.document_work_directory(output, private_canvas=True):
                assert not work.exists()
        else:
            assert not work.exists()
        assert not list(output.rglob("late"))
    finally:
        (tmp_path / "release").touch(exist_ok=True)
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_secondary_ocr_cancel_api_reports_unconfirmed_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    """真实代码二次 OCR 的取消接口不得把终止未确认报告成成功。"""
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    script = (
        "import json, pathlib, sys, time\n"
        "control = pathlib.Path(sys.argv[1])\n"
        "out = pathlib.Path(json.loads(sys.stdin.readline())['output_dir'])\n"
        "(control / 'started').touch()\n"
        "while not (control / 'release').exists(): time.sleep(0.01)\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'late').write_text('synthetic')\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c", script, str(tmp_path),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    worker = PaddleOCREngine(OCRConfig())
    monkeypatch.setattr(worker, "_process", SupervisedProcess(proc, isolate_group=True))
    monkeypatch.setattr(worker, "_get_timeout", lambda: 0.4)

    async def cannot_terminate() -> None:
        raise ProcessTerminationError(proc.pid)

    monkeypatch.setattr(worker, "_restart_worker", cannot_terminate)

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            if ".code_column_ocr" in output_dir.parts:
                await worker._send_command({
                    "cmd": "ocr", "output_dir": str(output_dir),
                })
            return await super().ocr(image_path, output_dir)

    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(Engine())
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path / "outputs",
        StorageArea.UPLOADS: tmp_path / "uploads",
    })
    manager = TaskManager(pipeline=pipe, storage=storage)
    monkeypatch.setattr(routes, "_get_manager", lambda: manager)
    task = manager.create_task(
        str(images), pii=PIIConfig(enable=True, ner_backend="none"),
        code=CodeRestoreConfig(enable=True, secondary_column_ocr=True),
    )
    bg = asyncio.create_task(manager.run_task(task.task_id))
    manager.register_running_task(task.task_id, bg)
    try:
        async with asyncio.timeout(5):
            while not (tmp_path / "started").exists():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        work, = tmp_path.glob("docrestore-private-*/run-*")
        response = await api_client.post(f"/api/v1/tasks/{task.task_id}/cancel")
        assert response.status_code == 409
        assert ProcessTerminationError.code in response.text
        assert task.error == ProcessTerminationError.code
        assert work.is_dir()
        (tmp_path / "release").touch()
        await asyncio.wait_for(proc.wait(), 5)
        assert list(work.rglob("late"))
        with private_canvas.document_work_directory(
            Path(task.output_dir), private_canvas=True,
        ):
            assert not work.exists()
    finally:
        (tmp_path / "release").touch(exist_ok=True)
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        await asyncio.gather(bg, return_exceptions=True)
        await manager.shutdown()


@pytest.mark.parametrize("registration_fails", [False, True])
async def test_private_canvas_keeps_unconfirmed_child_writer(  # noqa: C901
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, registration_fails: bool,
) -> None:
    """画布子进程终止未确认时，也不能回收仍可被它写入的私有目录。"""
    from docrestore.pipeline import canvas_ocr

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    script = (
        "import pathlib, sys, time\n"
        "control, out = map(pathlib.Path, sys.argv[1:])\n"
        "(control / 'canvas-started').touch()\n"
        "while not (control / 'release').exists(): time.sleep(0.01)\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'late').write_text('synthetic')\n"
    )
    processes: list[asyncio.subprocess.Process] = []

    class Supervisor:
        async def spawn(self, argv: list[str], **kwargs: Any) -> SupervisedProcess:
            del kwargs
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            processes.append(proc)
            return SupervisedProcess(proc, isolate_group=True)

        async def terminate_tree(
            self, process: SupervisedProcess, **kwargs: Any,
        ) -> None:
            del kwargs
            raise ProcessTerminationError(process.pid)

    async def prepare(
        images: list[Path], output_dir: Path, *args: Any, **kwargs: Any,
    ) -> Any:
        del images, args, kwargs
        await canvas_ocr._command(
            [sys.executable, "-u", "-c", script, str(tmp_path), str(output_dir)],
            output_dir / "canvas.log", 5,
        )
        raise AssertionError("不应完成画布识别")

    monkeypatch.setattr(canvas_ocr, "default_supervisor", lambda: Supervisor())
    monkeypatch.setattr(canvas_ocr, "validate_canvas_request", lambda _: None)
    monkeypatch.setattr(canvas_ocr, "prepare_canvas", prepare)
    if registration_fails:
        @contextmanager
        def fail_registration(*args: object) -> Iterator[None]:
            del args
            raise OSError("synthetic registration failure")
            yield  # pragma: no cover

        monkeypatch.setattr(canvas_ocr, "record_workspace_writer", fail_registration)
    output = tmp_path / "out"
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(_BasicLineEngine())
    task = asyncio.create_task(pipe.process_many(
        images, output, pii=PIIConfig(enable=True, ner_backend="none"),
    ))
    try:
        if not registration_fails:
            async with asyncio.timeout(5):
                while not (tmp_path / "canvas-started").exists():  # noqa: ASYNC110
                    if task.done():
                        task.result()
                    await asyncio.sleep(0.01)
            task.cancel()
        else:
            async with asyncio.timeout(5):
                while not processes:  # noqa: ASYNC110
                    await asyncio.sleep(0.01)
        work, = tmp_path.glob("docrestore-private-*/run-*")
        identity = work.stat().st_ino
        with pytest.raises(ProcessTerminationError):
            await task
        assert work.stat().st_ino == identity
        assert list(work.glob(".ocr-writer-*"))
        with private_canvas.document_work_directory(output, private_canvas=True):
            assert work.stat().st_ino == identity
        (tmp_path / "release").touch()
        await asyncio.wait_for(processes[0].wait(), 5)
        assert (work / "late").is_file()
        with private_canvas.document_work_directory(output, private_canvas=True):
            assert work.exists() is registration_fails
        if registration_fails:
            # 未知身份不能自动回收；测试已直接确认其唯一子进程退出。
            shutil.rmtree(work)
    finally:
        (tmp_path / "release").touch(exist_ok=True)
        for proc in processes:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_canvas_registration_failure_releases_confirmed_dead_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """身份登记失败但子进程已确认终止时，未知标记不能永久占用目录。"""
    from docrestore.pipeline import canvas_ocr

    processes: list[asyncio.subprocess.Process] = []

    class Supervisor:
        async def spawn(self, argv: list[str], **kwargs: Any) -> SupervisedProcess:
            del kwargs
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            processes.append(proc)
            return SupervisedProcess(proc, isolate_group=True)

        async def terminate_tree(
            self, process: SupervisedProcess, **kwargs: Any,
        ) -> None:
            del kwargs
            process.raw.kill()
            await process.raw.wait()

    @contextmanager
    def fail_registration(*args: object) -> Iterator[None]:
        del args
        raise OSError("synthetic registration failure")
        yield  # pragma: no cover

    monkeypatch.setattr(canvas_ocr, "default_supervisor", lambda: Supervisor())
    monkeypatch.setattr(canvas_ocr, "record_workspace_writer", fail_registration)
    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    output = tmp_path / "output"
    with private_canvas.document_work_directory(output, private_canvas=True) as work:
        with (
            private_ocr_write_scope(True, workspace=work),
            pytest.raises(OSError, match="synthetic registration failure"),
        ):
            await canvas_ocr._command(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                work / "canvas.log", 5,
            )
        assert processes[0].returncode is not None
        assert not list(work.glob(".ocr-writer-*"))
    assert not work.exists()


@pytest.mark.parametrize("private", [False, True])
async def test_canvas_snapshot_cancel_waits_only_for_private_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool,
) -> None:
    """私有画布快照线程结束前不得清理目录；普通任务保持及时取消。"""
    from docrestore.pipeline import canvas_ocr

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def snapshot(files: list[Path], destination: Path) -> dict[Path, str]:
        started.set()
        release.wait(5)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "late").write_text("synthetic", encoding="utf-8")
        finished.set()
        return {files[0]: "fixture"}

    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(canvas_ocr, "validate_canvas_request", lambda _: None)
    monkeypatch.setattr(canvas_ocr, "_snapshot", snapshot)
    config = PipelineConfig(
        debug=False, llm=LLMConfig(model=""),
        ocr=OCRConfig(paddle_python=sys.executable),
    )
    pipe = Pipeline(config)
    pipe.set_ocr_engine(_BasicLineEngine())
    output = tmp_path / "out"
    task = asyncio.create_task(pipe.process_many(
        images, output, pii=PIIConfig(enable=private, ner_backend="none"),
    ))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.15)
        assert (task not in done) is private
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(finished.wait, 5)
    if private:
        assert not list(tmp_path.glob("docrestore-private-*/run-*"))


async def test_incomplete_code_quality_report_does_not_expose_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    """实体检查失败时，报告磁盘、质量接口及 ZIP 均不能独立泄露路径。"""
    name = "Cedar Ridge"
    source = _build_source("def broken(:\n    pass\n", f"{name}/main.py")
    source.filename = "main.py"
    source.language = "python"
    source.pages[0].page_stem = name
    source.pages[0].meta.filename = "main.py"
    source.pages[0].meta.language = "python"
    source.flags.append("code.grouping.large_gap_collapsed")

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            del text
            raise NERUnavailableError("synthetic failure")

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(code_file_grouping, "group_into_files", lambda *args: [source])
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "out"
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(_BasicLineEngine())
    pii = PIIConfig(enable=True, redact_org_name=False)
    result = await pipe.process_many(
        images, output, pii=pii, code=CodeRestoreConfig(enable=True),
    )
    assert result.entity_check_incomplete
    report_bytes = (output / ".quality_report.json").read_bytes()
    assert name.encode() not in report_bytes
    report = json.loads(report_bytes)
    codes = {issue["code"] for issue in report["issues"]}
    assert "privacy.entity_check_incomplete" in codes
    assert "code.diagnostic.syntax_dirty" in codes
    assert "code.grouping.large_gap_collapsed" in codes

    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("partial-quality", TaskStatus.COMPLETED, str(images), str(output),
                pii=pii, code=CodeRestoreConfig(enable=True))
    task.results = [result]
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    url = f"/api/v1/tasks/{task.task_id}"
    response = await api_client.get(url + "/quality")
    assert response.status_code == 200
    assert name not in response.text
    assert "privacy.entity_check_incomplete" in response.text
    download = await api_client.get(url + "/download")
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        saved = archive.read(".quality_report.json").decode()
        assert name not in saved
        assert "privacy.entity_check_incomplete" in saved

    # 旧报告已落盘时，不能假设它按新规则生成；读取时保护且不改写原件。
    old_issues: list[dict[str, object]] = [{
        "stage": "code_diagnostic", "code": "code.diagnostic.syntax_dirty",
        "severity": "warn", "message": name, "page": name,
        "metadata": {
            "path": f"{name}/main.py", "summary": name, "failing_lines": [1],
            "count": name, "line_no_range": [1, name],
        },
    }]
    old_report: dict[str, object] = {
        "include_document_excerpts": False,
        "summary": {"total": 1},
        "issues": old_issues,
    }
    old_bytes = json.dumps(old_report, ensure_ascii=False).encode()
    (output / ".quality_report.json").write_bytes(old_bytes)
    task.code = None  # 旧任务缺少代码配置时依靠质量代码和模式标记识别。
    response = await api_client.get(url + "/quality")
    assert response.status_code == 200
    assert name not in response.text
    issues = response.json()["issues"]
    assert issues[0]["metadata"] == {"failing_lines": [1]}
    assert any(item["code"] == "privacy.entity_check_incomplete" for item in issues)
    download = await api_client.get(url + "/download")
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        saved = archive.read(".quality_report.json").decode()
        assert name not in saved
        assert "privacy.entity_check_incomplete" in saved
    assert (output / ".quality_report.json").read_bytes() == old_bytes

    # 旧结果状态缺失但报告自己仍记录失败时，也不得把报告原样打包。
    old_issues.append({
        "stage": "privacy", "code": "privacy.entity_check_incomplete",
        "severity": "warn", "message": name, "metadata": {},
    })
    old_bytes = json.dumps(old_report, ensure_ascii=False).encode()
    (output / ".quality_report.json").write_bytes(old_bytes)
    result.warnings = []
    (output / code_renderer.CODE_MODE_MARKER_FILENAME).unlink()
    response = await api_client.get(url + "/quality")
    assert response.status_code == 200
    assert name not in response.text
    download = await api_client.get(url + "/download")
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        saved = archive.read(".quality_report.json").decode()
        assert name not in saved
        assert "privacy.entity_check_incomplete" in saved
    assert (output / ".quality_report.json").read_bytes() == old_bytes


async def test_incomplete_code_reports_are_isolated_per_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    """多文档仅隐藏未完成叶子的报告，已完成的诊断保持原样。"""
    from docrestore.models import PipelineResult, PipelineWarning

    root = tmp_path / "output"
    partial_name, complete_name = "Cedar Ridge", "Larch Bird"
    results = []
    for directory, name, incomplete in (
        ("partial", partial_name, True), ("complete", complete_name, False),
    ):
        leaf = root / directory
        leaf.mkdir(parents=True)
        (leaf / "document.md").write_text("synthetic", encoding="utf-8")
        (leaf / code_renderer.CODE_MODE_MARKER_FILENAME).touch()
        report = {
            "include_document_excerpts": False, "summary": {"total": 1},
            "issues": [{
                "stage": "code_diagnostic", "code": "code.diagnostic.syntax_dirty",
                "severity": "warn", "message": name,
                "metadata": {"path": f"{name}/main.py", "failing_lines": [2]},
            }],
        }
        (leaf / ".quality_report.json").write_text(json.dumps(report), encoding="utf-8")
        results.append(PipelineResult(
            leaf / "document.md", "synthetic", doc_dir=directory,
            warnings=(
                [PipelineWarning("pii_entity_check_incomplete")] if incomplete else []
            ),
        ))
    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("multiple-quality", TaskStatus.COMPLETED, str(tmp_path), str(root),
                pii=PIIConfig(enable=True), code=CodeRestoreConfig(enable=True))
    task.results = results
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    url = f"/api/v1/tasks/{task.task_id}"
    response = await api_client.get(url + "/quality")
    assert response.status_code == 200
    assert partial_name not in response.text
    assert complete_name in response.text
    assert "privacy.entity_check_incomplete" in response.text
    download = await api_client.get(url + "/download")
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        partial = archive.read("partial/.quality_report.json").decode()
        complete = archive.read("complete/.quality_report.json").decode()
        assert partial_name not in partial
        assert "privacy.entity_check_incomplete" in partial
        assert complete_name in complete


async def test_private_ocr_does_not_retry_after_worker_restart_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重建阶段的超时不等于已恢复的 OCR 超时，不能再使用失效 worker。"""
    engine = PaddleOCREngine(OCRConfig())
    calls = 0

    async def send(*args: Any, **kwargs: Any) -> dict[str, object]:
        del args, kwargs
        nonlocal calls
        calls += 1
        raise RuntimeError("worker 初始化响应超时")

    monkeypatch.setattr(engine, "_send_ocr_cmd", send)
    with (
        private_ocr_write_scope(True),
        pytest.raises(RuntimeError, match="初始化响应超时"),
    ):
        await engine.ocr(tmp_path / "page.png", tmp_path / "work")
    assert calls == 1


async def test_private_ocr_retries_after_worker_was_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """受管重启成功后保留已有的一次 OCR 重试。"""
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"))
    calls, restarts = 0, 0

    async def send(cmd: dict[str, object]) -> dict[str, object]:
        del cmd
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("worker 响应超时")
        return {"ok": True, "raw_text": "int value = 1;", "image_size": [80, 40]}

    async def restart() -> None:
        nonlocal restarts
        restarts += 1

    monkeypatch.setattr(engine, "_process", object())
    monkeypatch.setattr(engine, "_send_command_unprotected", send)
    monkeypatch.setattr(engine, "_restart_worker", restart)
    with private_ocr_write_scope(True):
        page = await engine.ocr(tmp_path / "page.png", tmp_path / "work")
    assert page.raw_text == "int value = 1;"
    assert calls == 2
    assert restarts == 1


def test_code_egress_rejects_unchecked_dynamic_payload() -> None:
    """空词表仅说明来源检查已就绪，不能证明任意新请求也已检查。"""
    pii = PIIConfig(enable=True)
    policy = CloudEgressPolicy(
        guard=PIIGuard(pii), pii_enabled=True, document_mode=False,
        lexicon=EntityLexicon((), ()),
    )
    policy.code_mode_scoped = True
    payload: dict[str, object] = {
        "messages": [{"role": "user", "content": "Author: Cedar Ridge"}],
    }
    with egress_scope(policy), pytest.raises(CloudEgressBlockedError):
        enforce_egress(payload, "local")


def test_code_request_binding_rejects_changed_or_extra_fields() -> None:
    """检查标记只能用于同一模板和字节，新增 prediction 不得被忽略。"""
    policy = CloudEgressPolicy(
        guard=PIIGuard(PIIConfig(enable=True)), pii_enabled=True,
        document_mode=False, lexicon=EntityLexicon((), ()), code_mode_scoped=True,
    )
    payload: dict[str, Any] = {"messages": [
        {"role": "system", "content": CODE_REFINE_SYSTEM_PROMPT},
        {"role": "user", "content": "checked code"},
    ]}
    with egress_scope(policy), egress_checked_code_request(payload):
        enforce_egress(payload, "local")
        payload["messages"][1]["content"] = "changed code"
        with pytest.raises(CloudEgressBlockedError):
            enforce_egress(payload, "local")
        payload["messages"][1]["content"] = "checked code"
        payload["prediction"] = {"type": "content", "content": "unchecked"}
        with pytest.raises(CloudEgressBlockedError):
            enforce_egress(payload, "local")


async def test_code_refiner_rejects_unchecked_or_changed_source() -> None:
    """请求模板本身不能证明调用方传入的源码和路径已检查。"""
    from unittest.mock import AsyncMock

    from docrestore.llm.base import BaseLLMRefiner
    from docrestore.llm.code_refine import CodeLLMRefiner

    source = _build_source("// Author: Cedar Ridge\nint value = 1;\n")
    base = BaseLLMRefiner(LLMConfig(model="stub"))
    response = json.dumps({
        "corrected_code": source.merged_text, "corrections": [], "unresolved": [],
    })
    transport = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=response), finish_reason="stop",
    )]))
    base._call_llm = transport  # type: ignore[method-assign]
    policy = CloudEgressPolicy(
        guard=PIIGuard(PIIConfig(enable=True)), pii_enabled=True,
        document_mode=False, lexicon=EntityLexicon((), ()), code_mode_scoped=True,
    )
    with egress_scope(policy):
        refiner = CodeLLMRefiner(base, redact=lambda value: value)
        with pytest.raises(CloudEgressBlockedError, match="尚未检查"):
            await refiner.refine(source)
        register_checked_code_source(source.merged_text)
        with pytest.raises(CloudEgressBlockedError, match="尚未检查"):
            await CodeLLMRefiner(base).refine(source)
        await refiner.refine(source)
        source.merged_text += "// changed"
        with pytest.raises(CloudEgressBlockedError, match="尚未检查"):
            await refiner.refine(source)
    assert transport.await_count == 1


def test_code_diagnostics_check_nested_free_text() -> None:
    """路径候选原始 OCR、诊断来源及嵌套标记均通过请求级检查。"""
    email = "fixture@example.invalid"
    def redact(text: str) -> str:
        return text.replace(email, "[masked]")
    candidate: dict[str, object] = {
        "path": "one.cc", "raw_text": email, "flags": [email],
    }
    diagnostic: dict[str, object] = {
        "summary": email, "items": [{"source": email, "code": email}],
    }
    assert email not in json.dumps(_redact_path_candidate(candidate, redact))
    assert email not in json.dumps(_redact_diag_dict(diagnostic, redact))
    assert candidate["raw_text"] == email


def test_code_extension_protection_does_not_hide_structured_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保护扩展名只约束 NER；重叠邮箱仍必须整体遮盖。"""
    value = "fixture@example.cc"

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            start = text.find("cc")
            if start < 0:
                return ()
            return (EntityOccurrence(start, start + 2, "org_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    checked = _check_code_metadata_text(value, PIIGuard(PIIConfig(enable=True)))
    assert value not in checked.text
    assert "[邮箱]" in checked.text
    assert checked.status == "complete"


@pytest.mark.parametrize("api_base", ["", "http://127.0.0.1:9000", "https://example.invalid"])
@pytest.mark.parametrize("metadata_failure", [False, True])
async def test_code_refine_checks_source_and_new_request_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_base: str,
    *, metadata_failure: bool,
) -> None:
    """真实代码精修入口对所有目标检查源码与新增字段，失败时不传输。"""
    name = "Cedar Ridge"
    source = _build_source(
        f"    // Author: {name}\n    // Protocol: {name}\nint value = 1;\n", "one.cc",
    )

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            if metadata_failure and text.startswith("one"):
                raise NERUnavailableError("synthetic metadata failure")
            return ()

    sent = _capture_code_refine(monkeypatch)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(code_file_grouping, "group_into_files", lambda *args: [source])
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "out"
    llm = LLMConfig(
        provider="local", model="stub", api_base=api_base, api_key="fixture",
        enable_refine=True, enable_prediction=True, enable_cache=False,
    )
    pipe = Pipeline(PipelineConfig(debug=False, llm=llm))
    pipe.set_ocr_engine(_BasicLineEngine())

    result = await pipe.process_many(
        images, output, llm=llm, pii=PIIConfig(enable=True, redact_org_name=False),
        code=CodeRestoreConfig(enable=True),
    )
    if metadata_failure:
        assert not sent
        assert result.entity_check_incomplete
        markdown = result.output_path.read_text("utf-8")
        assert markdown.startswith(INCOMPLETE_ENTITY_NOTICE)
    else:
        assert len(sent) == 1
        request = sent[0]["messages"][1]["content"]
        assert f"Author: {name}" not in request
        assert f"Protocol: {name}" in request
        assert "file_path: one.cc" in request
        assert "prediction" not in sent[0]
        delivered = (output / "files" / "one.cc").read_text("utf-8")
        assert f"Author: {name}" not in delivered
        assert f"Protocol: {name}" in delivered
        assert delivered.startswith("    // Author: ")


async def test_generated_code_is_checked_before_next_file_reuses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型新文本不能未经检查就成为另一个文件的修复上下文。"""
    from docrestore.llm.code_refine import CodeLLMRefiner, CodeRefineResult
    from docrestore.llm.code_repair import (
        CodeConsistencyAuditor, DiagnosticCodeRepairer,
    )

    name = "Cedar Ridge"
    sources = [
        _build_source("// Original header\nint first = 1;\n", "one.cc"),
        _build_source("// Original header\nint second = 2;\n", "two.cc"),
    ]
    seen: list[str] = []

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            match = re.search(re.escape(f"Author: {name}"), text)
            if match is None:
                return ()
            return (EntityOccurrence(
                match.end() - len(name), match.end(), "person_name",
            ),)

    async def refine(self: Any, source: Any) -> CodeRefineResult:
        return CodeRefineResult(refined_text=source.merged_text.replace(
            "Original header", f"Author: {name}",
        ))

    async def repair(self: Any, source: Any, diagnostics: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["related_sources"][0].merged_text)
        return CodeRefineResult(refined_text=source.merged_text)

    async def audit(self: Any, source: Any, diagnostics: Any, **kwargs: Any) -> Any:
        return CodeRefineResult(refined_text=source.merged_text)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(code_file_grouping, "group_into_files", lambda *args: sources)
    monkeypatch.setattr(
        "docrestore.processing.code_diagnostics.diagnose_source_files",
        lambda _: [SimpleNamespace(path="two.cc")],
    )
    monkeypatch.setattr(
        "docrestore.pipeline.pipeline._has_syntax_dirty_diagnostic", bool,
    )
    monkeypatch.setattr(CodeLLMRefiner, "refine", refine)
    monkeypatch.setattr(DiagnosticCodeRepairer, "repair", repair)
    monkeypatch.setattr(CodeConsistencyAuditor, "audit", audit)
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    llm = LLMConfig(model="stub", enable_refine=True, enable_cache=False)
    pipe = Pipeline(PipelineConfig(debug=False, llm=llm))
    pipe.set_ocr_engine(_BasicLineEngine())

    await pipe.process_many(
        images, tmp_path / "out", llm=llm,
        pii=PIIConfig(enable=True, redact_org_name=False),
        code=CodeRestoreConfig(enable=True),
    )

    assert len(seen) == 1
    assert name not in seen[0]


@pytest.mark.parametrize("ppt", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_unmapped_model_evidence_delivers_labelled_partial_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ppt: bool, refine: bool,
) -> None:
    """模型证据无法对应重复正文时，拒绝定位和发送，交付有提示的部分遮盖稿。"""
    name, email = "Cedar Ridge", "test@example.invalid"
    layout = f"Presentation by {name}"
    source = f"First {name}.\n\nSecond {name}.\n\nEmail: {email}"

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            return ([name] if layout in text else [], [])

        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            if layout not in text:
                return ()
            start = text.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    monkeypatch.setattr(guard_mod, "get_detector", lambda _: Detector())
    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    output = tmp_path / "out"
    page = _make_page(output, "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    pipeline, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=refine)
    if not ppt:
        from docrestore.pipeline.render.pdf import _SENTINEL_NAME

        (tmp_path / _SENTINEL_NAME).touch()

    result = await pipeline.process_many(
        tmp_path, output, llm=llm,
        pii=PIIConfig(enable=True, redact_org_name=False),
        ppt=PowerPointRestoreConfig(enable=ppt, rectify=False),
    )

    text = result.output_path.read_text("utf-8")
    assert text.startswith(INCOMPLETE_ENTITY_NOTICE)
    assert email not in text
    assert not sent
    assert result.entity_check_incomplete
    assert any(w.code == "pii_layout_unavailable" for w in result.warnings)
    meta = load_doc_meta(output)
    assert meta is not None
    assert any(w.code == "pii_entity_check_incomplete" for w in meta.warnings)
    for filename in (".layout.json", ".ppt_layout.json"):
        sidecar = output / filename
        if sidecar.exists():
            assert name not in sidecar.read_text("utf-8")


async def test_partial_layout_keeps_previously_mapped_field_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """另一实体有歧义时，已经唯一映射的可靠署名仍须遮盖。"""
    mapped, ambiguous = "Larch Bird", "Cedar Ridge"
    source = (
        f"Presentation by {mapped}.\n\nFirst {ambiguous}.\n\n"
        f"Second {ambiguous}."
    )
    output = tmp_path / "out"
    page = _make_page(output, "page", source)
    page.layout_regions = [
        LayoutRegion((0, 0, 100, 20), "text", f"Author: {mapped}"),
        LayoutRegion((0, 30, 100, 50), "text", f"Author: {ambiguous}"),
    ]
    pipe, llm, sent, _ = _review_pipeline([page], monkeypatch, refine=True)
    result = await pipe.process_many(
        tmp_path, output, llm=llm,
        pii=PIIConfig(enable=True, ner_backend="none", redact_org_name=False),
        ppt=PowerPointRestoreConfig(enable=True, rectify=False),
    )
    delivered = result.output_path.read_text("utf-8")
    assert delivered.startswith(INCOMPLETE_ENTITY_NOTICE)
    assert mapped not in delivered
    assert ambiguous in delivered
    assert result.entity_check_incomplete
    assert not sent


@pytest.mark.parametrize("multiple", [False, True])
@pytest.mark.parametrize("unavailable", [False, True])
async def test_private_pdf_ingest_checks_real_rendered_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, multiple: bool,
    unavailable: bool,
) -> None:
    """从 PDF 真实摄取入口覆盖单份、多份及模型故障的交付。"""
    from tests.support.pdf_fixtures import make_pdf

    email = "fixture@example.invalid"

    class Detector:
        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            del text
            raise NERUnavailableError("synthetic failure")

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            return PageOCR(
                image_path=image_path, image_size=(100, 100),
                raw_text=f"Contact: {email}", cleaned_text=f"Contact: {email}",
            )

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    inputs = tmp_path / "input"
    inputs.mkdir()
    make_pdf(inputs / "first.pdf", ["first"])
    if multiple:
        make_pdf(inputs / "second.pdf", ["second"])
    output = tmp_path / "out"
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(Engine())
    pii = PIIConfig(enable=True, ner_backend="spacy" if unavailable else "none")

    results = await pipe.process_tree(inputs, output, pii=pii)

    assert len(results) == (2 if multiple else 1)
    assert len(list(inputs.rglob("*_page_*.png"))) == len(results)
    for result in results:
        assert not result.error
        markdown = result.output_path.read_text("utf-8")
        assert email not in markdown
        assert result.entity_check_incomplete is unavailable
        assert markdown.startswith(INCOMPLETE_ENTITY_NOTICE) is unavailable
    assert not list(output.rglob("result.mmd"))


@pytest.mark.parametrize("private", [False, True])
async def test_pdf_render_cancel_waits_only_for_private_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool,
) -> None:
    """普通任务及时返回，私有任务在写者退出后才交还控制权。"""
    from docrestore.pipeline.render.pdf import PdfRenderResult

    (tmp_path / "source.pdf").write_bytes(b"synthetic PDF")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def render(pdf: Path, out: Path, **kwargs: Any) -> PdfRenderResult:
        del pdf, kwargs
        started.set()
        release.wait(10)
        (out / "rendered.png").write_bytes(b"synthetic pixels")
        finished.set()
        return PdfRenderResult(rendered=1, expected=1)

    monkeypatch.setattr("docrestore.pipeline.render.render_pdf_to_dir", render)
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    task = asyncio.create_task(pipe._expand_pdfs(tmp_path, private=private))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    try:
        done, _ = await asyncio.wait({task}, timeout=0.2)
        returned = task in done
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(finished.wait, 5)
    assert returned is not private


async def test_private_pptx_direct_ingest_fails_before_creating_outputs(
    tmp_path: Path,
) -> None:
    """PPT 照片可脱敏不代表 PPTX 直解析已覆盖图文与预览。"""
    from tests.support.pptx_fixtures import make_pptx

    inputs = tmp_path / "input"
    inputs.mkdir()
    make_pptx(inputs / "slides.pptx", ["test"])
    output = tmp_path / "out"
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    with pytest.raises(ValueError, match="PPTX 直解析尚不支持"):
        await pipe.process_tree(inputs, output, pii=PIIConfig(enable=True))
    assert not (output / "document.md").exists()


@pytest.mark.parametrize("failure", ["consumer", "cancel"])
async def test_private_ppt_waits_for_preprocessing_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    """消费者失败或多次取消时，线程不能在私有目录销毁后重建原图。"""
    images = tmp_path / "input"
    images.mkdir()
    (images / "page.jpg").write_bytes(b"synthetic image")
    output = tmp_path / "output"
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def rectify(image_path: Path, output_dir: Path, **kwargs: Any) -> Path:
        del image_path, kwargs
        started.set()
        release.wait(10)
        target = output_dir / ".rectified" / "page.jpg"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"synthetic private pixels")
        finished.set()
        return target

    async def consume(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        assert await asyncio.to_thread(started.wait, 5)
        if failure == "consumer":
            raise RuntimeError("synthetic consumer failure")
        await asyncio.Event().wait()

    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(slide_rectify, "_rectify_sync", rectify)
    pipe = Pipeline(PipelineConfig(llm=LLMConfig(model="")))
    monkeypatch.setattr(pipe, "_ocr_engine", object())
    monkeypatch.setattr(pipe, "_ppt_pipeline", consume)
    task = asyncio.create_task(pipe.process_many(
        images, output, pii=PIIConfig(enable=True, ner_backend="none"),
        ppt=PowerPointRestoreConfig(enable=True, rectify=True),
    ))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        if failure == "cancel":
            task.cancel()
            await asyncio.sleep(0.02)
            task.cancel()
        await asyncio.sleep(0.05)
        returned_while_writing = task.done()
    finally:
        release.set()
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(RuntimeError, match="pipeline_failed"):
            await task
    assert finished.wait(5)
    private_root = tmp_path / f"docrestore-private-{os.getuid()}"
    assert not returned_while_writing
    assert not list(private_root.glob("run-*"))
    if failure == "consumer":
        assert "已清理" not in (output / ".quality_report.json").read_text("utf-8")


async def test_private_code_waits_for_renderer_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """渲染器的后台写入未结束时，取消不能先销毁私有工作区。"""
    source = _build_source("// heading\nint value = 1;\n", "one.cc")
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    async def render(sources: Any, output_dir: Path, **kwargs: Any) -> None:
        del sources, kwargs
        def write() -> None:
            started.set()
            release.wait(10)
            target = output_dir / "files" / "late.cc"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("synthetic private code", encoding="utf-8")
            finished.set()
        await asyncio.to_thread(write)

    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(code_file_grouping, "group_into_files", lambda *args: [source])
    monkeypatch.setattr(code_renderer, "render_code_files", render)
    pipe = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipe.set_ocr_engine(_BasicLineEngine())
    task = asyncio.create_task(pipe.process_many(
        images, tmp_path / "output", pii=PIIConfig(enable=True, ner_backend="none"),
        code=CodeRestoreConfig(enable=True),
    ))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.05)
        returned_while_writing = task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.wait(5)
    assert not returned_while_writing
    assert not list((tmp_path / f"docrestore-private-{os.getuid()}").glob("run-*"))
