# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Production runtime 日志、任务错误和 API 暴露边界的定向回归。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import numpy as np

from docrestore.api.routes import router, set_task_manager
from docrestore.llm.base import BaseLLMRefiner
from docrestore.llm.code_refine import CodeLLMRefiner, CodeRefineResult
from docrestore.llm.code_repair import (
    CodeConsistencyAuditor,
    DiagnosticCodeRepairer,
)
from docrestore.models import MergedDocument, PipelineResult
from docrestore.ocr.base import _drain_stream_to_logger
from docrestore.ocr.column_filter import ColumnFilter
from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
from docrestore.ocr.engine_manager import EngineManager
from docrestore.ocr import region_color as region_color_module
from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.config import LLMConfig, OCRConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus
from docrestore.privacy.sanitization import (
    opaque_text_metadata,
    stable_failure_summary,
)
from docrestore.processing.code_assembly import CodeColumn, CodeLine
from docrestore.processing.code_file_grouping import PageColumn, SourceFile
from docrestore.processing.code_diagnostics import CodeDiagnostic
from docrestore.processing.ide_meta_extract import IDEMeta
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage

_BODY_SENTINEL = "PRIVATE_OCR_BODY_SENTINEL_7f4b"
_PATH_SENTINEL = "/srv/customers/acme/private-contract-7f4b/page.png"
_TOKEN_SENTINEL = "sk-live-private-token-7f4b"  # noqa: S105 - 测试假 token
_RAW_DETAIL = (
    f"body={_BODY_SENTINEL}; path={_PATH_SENTINEL}; "
    f"api_token={_TOKEN_SENTINEL}"
)
_STABLE_ERROR_RE = re.compile(
    r"^[A-Z][A-Z0-9_]*; ref=hmac-sha256:[0-9a-f]{64}$",
)
_OPAQUE_METADATA_RE = re.compile(
    r"^length=\d+, hmac-sha256=[0-9a-f]{64}$",
)


def _assert_sentinels_absent(value: object) -> None:
    """断言正文、路径和 token 三类 sentinel 均未外溢。"""
    text = str(value)
    assert _BODY_SENTINEL not in text
    assert _PATH_SENTINEL not in text
    assert _TOKEN_SENTINEL not in text


def _make_source(text: str) -> SourceFile:
    """构造最小代码文件输入。"""
    line_count = text.count("\n") + 1 if text else 0
    page = PageColumn(
        page_stem="page1",
        column_index=0,
        meta=IDEMeta(
            column_index=0,
            filename="private.cc",
            path=_PATH_SENTINEL,
            language="cpp",
        ),
        column=CodeColumn(
            column_index=0,
            bbox=(0, 0, 1, 1),
            code_text=text,
            lines=[CodeLine(line_no=1, text=text, indent=0)],
            char_width=12.0,
            avg_line_height=30,
        ),
    )
    return SourceFile(
        path=_PATH_SENTINEL,
        filename="private.cc",
        language="cpp",
        pages=[page],
        merged_text=text,
        line_count=line_count,
        line_no_range=(1, line_count or 1),
    )


def _mock_llm_response(
    content: str,
    *,
    finish_reason: str = "stop",
) -> SimpleNamespace:
    """构造 CodeLLMRefiner 所需的最小响应形状。"""
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason=finish_reason,
            ),
        ],
    )


def _make_storage(root: Path) -> LocalFileSystemStorage:
    return LocalFileSystemStorage({
        StorageArea.OUTPUTS: root / "outputs",
        StorageArea.UPLOADS: root / "uploads",
    })


def _make_production_manager(
    root: Path,
    *,
    db: TaskDatabase | None = None,
) -> TaskManager:
    pipeline = MagicMock()
    pipeline.config = PipelineConfig(
        ocr=OCRConfig(
            production_runtime=True,
            allowed_providers=("paddle-ocr",),
        ),
        debug=True,
    )
    return TaskManager(
        pipeline=pipeline,
        db=db,
        storage=_make_storage(root),
    )


def test_sanitization_uses_process_hmac_without_raw_text() -> None:
    """短文本摘要可进程内关联，但不能被日志持有者离线字典枚举。"""
    first = opaque_text_metadata(_RAW_DETAIL)
    second = opaque_text_metadata(_RAW_DETAIL)
    other = opaque_text_metadata(_RAW_DETAIL + "-other")

    assert first == second
    assert first != other
    assert _OPAQUE_METADATA_RE.fullmatch(first)
    _assert_sentinels_absent(first)

    failure = stable_failure_summary(
        "TASK_PROCESSING_FAILED",
        RuntimeError(_RAW_DETAIL),
    )
    assert _STABLE_ERROR_RE.fullmatch(failure)
    assert stable_failure_summary("TASK_FAILED", failure) == failure
    _assert_sentinels_absent(failure)

    legacy = f"TASK_FAILED; ref=sha256:{'a' * 64}"
    assert stable_failure_summary("TASK_FAILED", legacy) == legacy


def test_stable_failure_summary_survives_exception_str_baseexception() -> None:
    """第三方异常的 __str__ 即使抛 BaseException，也只能退化为类型身份摘要。"""

    class UnrenderableError(Exception):
        def __str__(self) -> str:
            raise KeyboardInterrupt

    failure = stable_failure_summary(
        "TASK_PROCESSING_FAILED",
        UnrenderableError(),
    )

    assert _STABLE_ERROR_RE.fullmatch(failure)


def test_stable_failure_summary_survives_hostile_str_encode() -> None:
    """字符串子类覆盖 encode 也不能越过中央稳定摘要边界。"""

    class UnencodableDetail(str):
        def encode(
            self,
            _encoding: str = "utf-8",
            _errors: str = "strict",
        ) -> bytes:
            raise KeyboardInterrupt

    failure = stable_failure_summary(
        "TASK_PROCESSING_FAILED",
        UnencodableDetail("customer detail"),
    )

    assert _STABLE_ERROR_RE.fullmatch(failure)


@pytest.mark.asyncio
async def test_code_refiner_logs_no_source_or_response_fragments(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """异常、截断、坏 JSON 与行数变化都只能记长度/HMAC。"""
    caplog.set_level(logging.DEBUG)
    source = _make_source(f"{_BODY_SENTINEL}\nreturn 0;")

    failure_base = BaseLLMRefiner(LLMConfig())
    failure_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError(_RAW_DETAIL),
    )
    await CodeLLMRefiner(failure_base).refine(source)

    truncated_base = BaseLLMRefiner(LLMConfig())
    truncated_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        return_value=_mock_llm_response(
            _RAW_DETAIL,
            finish_reason="length",
        ),
    )
    await CodeLLMRefiner(truncated_base).refine(source)

    invalid_base = BaseLLMRefiner(LLMConfig())
    invalid_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        return_value=_mock_llm_response(_RAW_DETAIL),
    )
    await CodeLLMRefiner(invalid_base).refine(source)

    mismatch_base = BaseLLMRefiner(LLMConfig())
    mismatch_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        return_value=_mock_llm_response(json.dumps({
            "corrected_code": _RAW_DETAIL,
            "corrections": [],
            "unresolved": [],
        })),
    )
    await CodeLLMRefiner(mismatch_base).refine(source)

    _assert_sentinels_absent(caplog.text)
    assert "hmac-sha256" in caplog.text


@pytest.mark.asyncio
async def test_pipeline_duplicate_heading_log_omits_document_content(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重复 H2 仅记录数量，标题里的正文、token 和路径均不得落日志。"""
    caplog.set_level(logging.INFO, logger="docrestore.pipeline.pipeline")
    private_heading = f"{_BODY_SENTINEL} {_TOKEN_SENTINEL} {_PATH_SENTINEL}"
    document = MergedDocument(
        markdown=(
            f"## {private_heading}\nfirst\n"
            f"## {private_heading}\nsecond\n"
        ),
    )

    async def _retry_without_private_heading(
        *_args: object,
        **_kwargs: object,
    ) -> tuple[MergedDocument, bool]:
        return MergedDocument(markdown="## cleaned\ncontent\n"), False

    monkeypatch.setattr(Pipeline, "_do_final_refine", _retry_without_private_heading)
    await Pipeline._maybe_retry_final_refine_on_dup_h2(
        Pipeline.__new__(Pipeline),
        document,
        Path("/unused"),
        None,
        lambda *_args, **_kwargs: None,
        MagicMock(),
        LLMConfig(),
        None,
        initial_truncated=False,
    )

    _assert_sentinels_absent(caplog.text)
    assert "final_refine 重复 H2 重试 (1 个)" in caplog.text


def _private_code_diagnostic() -> CodeDiagnostic:
    """构造同时携带正文、路径和 token 的诊断，验证异常边界不回显。"""
    return CodeDiagnostic(
        path=_PATH_SENTINEL,
        language="cpp",
        status="syntax_dirty",
        category="syntax",
        summary=_RAW_DETAIL,
        failing_lines=[1],
        syntax_errors=1,
    )


@pytest.mark.asyncio
async def test_production_code_repair_logs_stable_failure_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """repair/audit 的 production LLM 异常只暴露稳定码和 HMAC ref。"""
    caplog.set_level(logging.WARNING, logger="docrestore.llm.code_repair")
    source = _make_source(f"int main() {{ /* {_BODY_SENTINEL} */")
    diagnostic = _private_code_diagnostic()

    repair_base = BaseLLMRefiner(LLMConfig(api_key=_TOKEN_SENTINEL))
    repair_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError(_RAW_DETAIL),
    )
    repair_result = await DiagnosticCodeRepairer(
        repair_base,
        production_runtime=True,
    ).repair(source, [diagnostic])

    audit_base = BaseLLMRefiner(LLMConfig(api_key=_TOKEN_SENTINEL))
    audit_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError(_RAW_DETAIL),
    )
    audit_result = await CodeConsistencyAuditor(
        audit_base,
        production_runtime=True,
    ).audit(
        source,
        [diagnostic],
        previous_result=CodeRefineResult(refined_text=source.merged_text),
    )

    _assert_sentinels_absent(caplog.text)
    assert "CODE_REPAIR_LLM_FAILED; ref=hmac-sha256:" in caplog.text
    assert "CODE_AUDIT_LLM_FAILED; ref=hmac-sha256:" in caplog.text
    assert repair_result.flags == ["code.repair.llm_error"]
    assert audit_result.flags == ["code.audit.llm_error"]
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.asyncio
async def test_development_code_repair_keeps_original_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """开发入口继续保留原始 LLM 诊断与 traceback，便于本地排障。"""
    caplog.set_level(logging.WARNING, logger="docrestore.llm.code_repair")
    source = _make_source("int main() {")
    diagnostic = _private_code_diagnostic()

    repair_base = BaseLLMRefiner(LLMConfig())
    repair_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError(_RAW_DETAIL),
    )
    await DiagnosticCodeRepairer(repair_base).repair(source, [diagnostic])

    audit_base = BaseLLMRefiner(LLMConfig())
    audit_base._call_llm = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError(_RAW_DETAIL),
    )
    await CodeConsistencyAuditor(audit_base).audit(
        source,
        [diagnostic],
        previous_result=CodeRefineResult(refined_text=source.merged_text),
    )

    assert caplog.text.count(_RAW_DETAIL) >= 2
    assert caplog.text.count("Traceback (most recent call last)") >= 2


@pytest.mark.asyncio
async def test_production_worker_streams_are_opaque_but_progress_can_parse(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """worker 原始 stdout/stderr 不进 logger/tail，固定进度模式仍可内部解析。"""
    caplog.set_level(logging.DEBUG)

    stderr = asyncio.StreamReader()
    stderr.feed_data((_RAW_DETAIL + "\n").encode())
    stderr.feed_eof()
    tail: deque[str] = deque(maxlen=5)
    internal_lines: list[str] = []
    await _drain_stream_to_logger(
        stderr,
        "[worker stderr]",
        tail=tail,
        on_line=internal_lines.append,
        opaque_content=True,
    )
    assert internal_lines == [_RAW_DETAIL]
    assert len(tail) == 1
    assert _OPAQUE_METADATA_RE.fullmatch(tail[0])

    stdout = asyncio.StreamReader()
    stdout.feed_data(b'{"ok": true}\n')
    stdout.feed_eof()
    engine = DeepSeekOCR2Engine(OCRConfig(production_runtime=True))
    response = await engine._read_response(
        (_RAW_DETAIL + "\n").encode(),
        stdout,
        1,
    )
    assert response == {"ok": True}

    progress_stderr = asyncio.StreamReader()
    progress_stderr.feed_data(
        (f"Loading checkpoint shards: 50% {_RAW_DETAIL}\n").encode(),
    )
    progress_stderr.feed_eof()
    proc = SimpleNamespace(stderr=progress_stderr, returncode=7)
    stderr_buffer: list[str] = []
    progress: list[str] = []
    await EngineManager._collect_stderr_progress(
        proc,  # type: ignore[arg-type]
        stderr_buffer,
        progress.append,
        production_runtime=True,
    )
    assert progress == ["加载模型权重... 50%"]
    _assert_sentinels_absent(stderr_buffer)

    with pytest.raises(RuntimeError) as exited:
        EngineManager._check_process_alive(
            proc,  # type: ignore[arg-type]
            stderr_buffer,
            production_runtime=True,
        )
    assert _STABLE_ERROR_RE.fullmatch(str(exited.value))
    _assert_sentinels_absent(exited.value)
    _assert_sentinels_absent(caplog.text)


@pytest.mark.asyncio
async def test_production_ocr_exceptions_are_stable_and_dev_keeps_detail(
    tmp_path: Path,
) -> None:
    """production 阻断任意 init/worker error 原文，开发入口仍保留诊断。"""
    production = DeepSeekOCR2Engine(OCRConfig(production_runtime=True))
    production._start_worker_process = AsyncMock(  # type: ignore[method-assign]
        side_effect=OSError(_RAW_DETAIL),
    )
    with pytest.raises(RuntimeError) as init_error:
        await production.initialize()
    assert _STABLE_ERROR_RE.fullmatch(str(init_error.value))
    _assert_sentinels_absent(init_error.value)

    class UnrenderableInitializeError(Exception):
        def __str__(self) -> str:
            raise KeyboardInterrupt

    production = DeepSeekOCR2Engine(OCRConfig(production_runtime=True))
    production._start_worker_process = AsyncMock(  # type: ignore[method-assign]
        side_effect=UnrenderableInitializeError(),
    )
    with pytest.raises((RuntimeError, KeyboardInterrupt)) as unrenderable_error:
        await production.initialize()
    assert type(unrenderable_error.value) is RuntimeError
    assert _STABLE_ERROR_RE.fullmatch(str(unrenderable_error.value))

    production = DeepSeekOCR2Engine(OCRConfig(production_runtime=True))
    production._send_command = AsyncMock(  # type: ignore[method-assign]
        return_value={"ok": False, "error": _RAW_DETAIL},
    )
    with pytest.raises(RuntimeError) as worker_error:
        await production.ocr(Path(_PATH_SENTINEL), tmp_path)
    assert _STABLE_ERROR_RE.fullmatch(str(worker_error.value))
    _assert_sentinels_absent(worker_error.value)

    development = DeepSeekOCR2Engine(OCRConfig(production_runtime=False))
    development._send_command = AsyncMock(  # type: ignore[method-assign]
        return_value={"ok": False, "error": _RAW_DETAIL},
    )
    with pytest.raises(RuntimeError) as development_error:
        await development.ocr(Path(_PATH_SENTINEL), tmp_path)
    assert _RAW_DETAIL in str(development_error.value)


def test_production_ocr_auxiliary_logs_hide_content_and_exceptions(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """侧栏坏坐标与区域采样异常也不得形成 production 日志旁路。"""
    caplog.set_level(logging.DEBUG)
    raw_grounding = (
        f"<|ref|>text<|/ref|><|det|>{_RAW_DETAIL}<|/det|>\n"
        f"{_BODY_SENTINEL}"
    )
    assert ColumnFilter(
        production_runtime=True,
    ).parse_grounding_regions(raw_grounding) == []

    def fail_sampling(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(_RAW_DETAIL)

    monkeypatch.setattr(
        region_color_module,
        "_extract_samples",
        fail_sampling,
    )
    image = np.zeros((4, 4, 3), dtype=np.uint8)
    assert region_color_module.sample_region_color(
        image,
        (0, 0, 4, 4),
        opaque_diagnostics=True,
    ) is None

    _assert_sentinels_absent(caplog.text)
    assert "hmac-sha256" in caplog.text


@pytest.mark.asyncio
async def test_production_task_error_logger_and_persistence_are_sanitized(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """异常只以稳定摘要进入 task、DB 和日志，且不落 debug traceback。"""
    caplog.set_level(logging.DEBUG)
    db = MagicMock(spec=TaskDatabase)
    db.update_status = AsyncMock()
    db.complete_task_with_results = AsyncMock()
    manager = _make_production_manager(tmp_path, db=db)
    output_dir = tmp_path / "outputs" / "task-privacy"
    task = Task(
        task_id="privacy-task",
        status=TaskStatus.PENDING,
        image_dir=str(tmp_path / "uploads" / "images"),
        output_dir=str(output_dir),
    )
    manager._tasks[task.task_id] = task  # noqa: SLF001

    await manager._handle_unexpected_failure(  # noqa: SLF001
        task.task_id,
        task,
        RuntimeError(_RAW_DETAIL),
    )

    assert task.status is TaskStatus.FAILED
    assert task.error is not None
    assert _STABLE_ERROR_RE.fullmatch(task.error)
    _assert_sentinels_absent(task.error)
    _assert_sentinels_absent(caplog.text)
    assert not (output_dir / "debug" / "error.txt").exists()

    update_status_call = db.update_status.await_args
    assert update_status_call is not None
    persisted_error = update_status_call.kwargs["error"]
    assert isinstance(persisted_error, str)
    assert _STABLE_ERROR_RE.fullmatch(persisted_error)
    _assert_sentinels_absent(persisted_error)

    result = PipelineResult(
        output_path=output_dir / "document.md",
        markdown="safe result",
        error=_RAW_DETAIL,
    )
    await manager._persist_results(  # noqa: SLF001
        task.task_id,
        [result],
        status="failed",
        error=_RAW_DETAIL,
    )
    _assert_sentinels_absent(db.complete_task_with_results.await_args)


@pytest.mark.asyncio
async def test_production_task_api_never_returns_raw_error(
    tmp_path: Path,
) -> None:
    """历史/注入的原始 task 与文档错误也在 GET/list/results 边界净化。"""
    manager = _make_production_manager(tmp_path)
    output_dir = tmp_path / "outputs" / "api-privacy"
    task = Task(
        task_id="api-privacy",
        status=TaskStatus.FAILED,
        image_dir=str(tmp_path / "uploads" / "images"),
        output_dir=str(output_dir),
        error=_RAW_DETAIL,
        results=[
            PipelineResult(
                output_path=output_dir / "document.md",
                markdown="safe result",
                error=_RAW_DETAIL,
            ),
        ],
    )
    manager._tasks[task.task_id] = task  # noqa: SLF001
    set_task_manager(manager)

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            responses = [
                await client.get(f"/api/v1/tasks/{task.task_id}"),
                await client.get(f"/api/v1/tasks/{task.task_id}/results"),
                await client.get("/api/v1/tasks"),
            ]
    finally:
        set_task_manager(None)

    for response in responses:
        assert response.status_code == 200
        _assert_sentinels_absent(response.text)
        assert "hmac-sha256" in response.text


@pytest.mark.asyncio
async def test_production_ocr_warmup_logger_redacts_background_failure(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``/ocr/warmup`` 后台旁路也不得用 ``exc_info`` 打出 worker 异常。"""
    caplog.set_level(logging.DEBUG)
    manager = _make_production_manager(tmp_path)
    engine_manager = MagicMock()
    engine_manager.is_ready = False
    engine_manager.is_switching = False
    engine_manager.current_model = ""
    engine_manager.current_gpu = ""
    runtime_ocr = OCRConfig(
        model="paddle-ocr/docrestore-paddle-suite",
        paddle_profile_id="docrestore-paddle-suite",
        allowed_providers=("paddle-ocr",),
        production_runtime=True,
    )
    engine_manager.current_config = runtime_ocr
    engine_manager.default_config = runtime_ocr
    engine_manager.ensure = AsyncMock(side_effect=RuntimeError(_RAW_DETAIL))

    set_task_manager(manager)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.engine_manager = engine_manager
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/ocr/warmup",
                json={"gpu_id": "0"},
            )
        assert response.status_code == 200
        assert response.json()["status"] == "accepted"
        for _ in range(20):
            if engine_manager.ensure.await_count == 1:
                break
            await asyncio.sleep(0)
        engine_manager.ensure.assert_awaited_once()
        await asyncio.sleep(0)
    finally:
        await manager.shutdown()
        set_task_manager(None)

    _assert_sentinels_absent(caplog.text)
    assert "OCR_WARMUP_FAILED; ref=hmac-sha256:" in caplog.text
