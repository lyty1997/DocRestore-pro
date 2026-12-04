# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""隐私任务的多文档调度与报告失败日志。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from PIL import Image

from docrestore.api import routes
from docrestore.models import PipelineResult
from docrestore.pipeline import quality_report as report_mod
from docrestore.pipeline.config import LLMConfig, OCRConfig, PIIConfig, PipelineConfig
from docrestore.pipeline.config import PowerPointRestoreConfig
from docrestore.pipeline.pipeline import (
    Pipeline, PrivateProcessingFailure, PrivateValidationFailure,
)
from docrestore.pipeline.quality_report import (
    PRIVATE_LEGACY_DEBUG_CONFLICT, validate_private_output_tree,
)
from docrestore.pipeline.task_manager import TaskManager, TaskStatus
from tests.pipeline.test_pii_early_window import _make_page, _review_pipeline
from tests.pipeline.test_task_manager import _make_storage

pytestmark = pytest.mark.usefixtures("stub_canvas_stages")


@pytest.mark.parametrize("private", [False, True])
async def test_multi_document_logs_and_task_names_respect_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, private: bool,
) -> None:
    marker = "SYNTHETIC_PRIVATE_DIRECTORY"
    source = tmp_path / "source"
    for name in (marker, "other"):
        directory = source / name
        directory.mkdir(parents=True)
        with Image.new("RGB", (1, 1), "white") as image:
            image.save(directory / "page.png")
    pipeline = Pipeline(PipelineConfig(llm=LLMConfig(enable_refine=False)))
    task_names: list[str] = []

    async def fake(*args: object, **kwargs: object) -> PipelineResult:
        task = asyncio.current_task()
        assert task is not None
        task_names.append(task.get_name())
        return PipelineResult(output_path=tmp_path / "fake.md", markdown="synthetic")

    monkeypatch.setattr(pipeline, "process_many", AsyncMock(side_effect=fake))
    caplog.set_level(logging.INFO)
    result = await pipeline.process_tree(
        source, tmp_path / "output", pii=PIIConfig(enable=private, ner_backend="none"),
    )
    assert len(result) == 2
    assert (marker in caplog.text) is not private
    assert any(marker in name for name in task_names) is not private


@pytest.mark.parametrize("private", [False, True])
async def test_failed_ppt_quality_report_log_respects_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, private: bool,
) -> None:
    marker = "SYNTHETIC_PRIVATE_EXCEPTION"
    out = tmp_path / "out"
    page = _make_page(out, "page", "Synthetic document.")
    pipeline, llm, _, _ = _review_pipeline([page], monkeypatch, refine=False)
    original = report_mod._publish_report

    def publish(path: Path, content: str) -> None:
        if not private or path.parent != out:
            raise OSError(marker)
        original(path, content)

    monkeypatch.setattr(report_mod, "_publish_report", publish)
    options = PowerPointRestoreConfig(enable=True, rectify=False)
    pii = PIIConfig(enable=private, ner_backend="none")
    if private:
        with pytest.raises(PrivateValidationFailure) as error:
            await pipeline.process_many(tmp_path, out, llm=llm, pii=pii, ppt=options)
        assert marker not in str(error.value)
    else:
        await pipeline.process_many(tmp_path, out, llm=llm, pii=pii, ppt=options)
    assert "质量报告写入失败" in caplog.text
    assert (marker in caplog.text) is not private


@pytest.mark.parametrize(("override", "private"), [
    (True, True), (None, True), (False, False),
])
async def test_task_failure_respects_effective_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    api_client: AsyncClient, *, override: bool | None, private: bool,
) -> None:
    """空输入在任务 API、日志和调试落盘均遵守实际的隐私开关。"""
    marker = "SYNTHETIC_PRIVATE_INPUT"
    source = tmp_path / marker
    source.mkdir()
    pipeline = Pipeline(PipelineConfig(debug=True, pii=PIIConfig(enable=True)))
    manager = TaskManager(pipeline=pipeline, storage=_make_storage(tmp_path))
    pii = None if override is None else PIIConfig(enable=override)
    task = manager.create_task(image_dir=str(source), pii=pii)
    caplog.set_level(logging.INFO)
    await manager.run_task(task.task_id)
    assert task.status is TaskStatus.FAILED
    assert task.error is not None
    assert (marker in task.error) is not private
    if private:
        assert task.error.startswith("TASK_FILE_NOT_FOUND;")
    assert (marker in caplog.text) is not private
    debug = Path(task.output_dir) / "debug" / "error.txt"
    assert debug.exists() is not private

    monkeypatch.setattr(routes, "_get_manager", lambda: manager)
    response = await api_client.get(f"/api/v1/tasks/{task.task_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert (marker in response.json()["error"]) is not private


@pytest.mark.parametrize("excluded", [False, True])
@pytest.mark.parametrize("private", [False, True])
async def test_direct_tree_preflight_error_respects_privacy(
    tmp_path: Path, *, excluded: bool, private: bool,
) -> None:
    marker = "SYNTHETIC_PRIVATE_INPUT"
    source = tmp_path / marker
    source.mkdir()
    if excluded:
        with Image.new("RGB", (1, 1), "white") as image:
            image.save(source / "page.png")
    pipeline = Pipeline(PipelineConfig())
    ocr = OCRConfig(exclude_images=["page.png"] if excluded else [])
    with pytest.raises(FileNotFoundError) as error:
        await pipeline.process_tree(
            source, tmp_path / "output", pii=PIIConfig(enable=private), ocr=ocr,
        )
    assert (marker in str(error.value)) is not private
    assert ("全部被排除" in str(error.value)) is excluded


@pytest.mark.parametrize("known", [False, True])
async def test_private_task_only_publishes_known_failure_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    *, known: bool,
) -> None:
    marker = "SYNTHETIC_PRIVATE_EXCEPTION"
    reason = "pii_layout_review_required" if known else marker
    pipeline = Pipeline(PipelineConfig(debug=True, pii=PIIConfig(enable=True)))
    monkeypatch.setattr(
        pipeline, "process_tree",
        AsyncMock(side_effect=PrivateProcessingFailure(reason)),
    )
    manager = TaskManager(pipeline=pipeline, storage=_make_storage(tmp_path))
    task = manager.create_task(image_dir=str(tmp_path / "source"))
    await manager.run_task(task.task_id)
    assert task.status is TaskStatus.FAILED
    assert task.error is not None
    assert marker not in task.error
    assert marker not in caplog.text
    assert ("pii_layout_review_required" in task.error) is known
    assert not (Path(task.output_dir) / "debug" / "error.txt").exists()


async def test_private_unrenderable_exception_still_finishes_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "SYNTHETIC_PRIVATE_EXCEPTION"

    class Detail:
        def __str__(self) -> str:
            raise RuntimeError(marker)

    pipeline = Pipeline(PipelineConfig(debug=True, pii=PIIConfig(enable=True)))
    monkeypatch.setattr(
        pipeline, "process_tree", AsyncMock(side_effect=ValueError(Detail())),
    )
    manager = TaskManager(pipeline=pipeline, storage=_make_storage(tmp_path))
    task = manager.create_task(image_dir=str(tmp_path / "source"))
    await manager.run_task(task.task_id)
    assert task.status is TaskStatus.FAILED
    assert task.error is not None
    assert task.error.startswith("TASK_PROCESSING_FAILED;")
    assert marker not in caplog.text
    assert not (Path(task.output_dir) / "debug" / "error.txt").exists()


@pytest.mark.parametrize("linked", [False, True])
def test_private_output_rejects_legacy_error_dump_without_deleting_it(
    tmp_path: Path, *, linked: bool,
) -> None:
    out = tmp_path / "out"
    debug = out / "debug"
    debug.mkdir(parents=True)
    target = tmp_path / "previous-error.txt" if linked else debug / "error.txt"
    original = "Synthetic unverified diagnostic"
    target.write_text(original, encoding="utf-8")
    dump = debug / "error.txt"
    if linked:
        dump.symlink_to(target)
    with pytest.raises(ValueError, match="调试"):
        validate_private_output_tree(out)
    assert target.read_text("utf-8") == original
    assert dump.is_symlink() is linked


async def test_private_task_reports_legacy_error_dump_without_overwriting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
) -> None:
    out = tmp_path / "outputs" / "existing"
    debug = out / "debug"
    debug.mkdir(parents=True)
    dump = debug / "error.txt"
    original = "Synthetic unverified diagnostic"
    dump.write_text(original, encoding="utf-8")
    source = tmp_path / "source"
    source.mkdir()
    pipeline = Pipeline(PipelineConfig(debug=True, pii=PIIConfig(enable=True)))
    manager = TaskManager(pipeline=pipeline, storage=_make_storage(tmp_path))
    task = manager.create_task(image_dir=str(source), output_dir=str(out))
    await manager.run_task(task.task_id)
    assert task.status is TaskStatus.FAILED
    assert task.error == PRIVATE_LEGACY_DEBUG_CONFLICT
    assert dump.read_text("utf-8") == original
    monkeypatch.setattr(routes, "_get_manager", lambda: manager)
    response = await api_client.get(f"/api/v1/tasks/{task.task_id}")
    assert response.status_code == 200
    assert response.json()["error"] == PRIVATE_LEGACY_DEBUG_CONFLICT
