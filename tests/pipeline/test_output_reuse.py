# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""验证任务复用目录时的隐私准入和画布失败状态。"""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from docrestore.api import routes
from docrestore.pipeline import canvas_ocr
from docrestore.pipeline.config import (
    CanvasOCRConfig,
    OCRConfig,
    PIIConfig,
    PipelineConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.private_canvas import document_work_directory
from docrestore.pipeline.task_manager import Task, TaskStatus
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage
from tests.support.pptx_fixtures import make_pptx


@pytest.mark.parametrize("registered", [True, False])
async def test_photo_pending_blocks_disk_deliverables(
    tmp_path: Path, api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
    *, registered: bool,
) -> None:
    from docrestore.models import PipelineResult

    manager = routes._get_manager()
    output = tmp_path / "out"
    (output / "images").mkdir(parents=True)
    doc = output / "document.md"
    doc.write_text("unverified draft")
    (output / "images/draft.png").write_bytes(b"unchecked crop")
    pending = {"summary": {"total": 1}, "issues": [{"code": "ppvl.audit_pending"}]}
    (output / ".quality_report.json").write_text(json.dumps(pending))
    task = Task("photo", TaskStatus.COMPLETED if registered else TaskStatus.PROCESSING,
                str(tmp_path / "input"), str(output))
    if registered:
        task.results = [PipelineResult(output_path=doc, markdown=doc.read_text())]
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    for item in ("assets/document.md", "assets/images/draft.png",
                 "download?formats=json"):
        res = await api_client.get(f"/api/v1/tasks/photo/{item}")
        assert res.status_code == 409
    quality = await api_client.get("/api/v1/tasks/photo/quality")
    assert quality.json()["issues"] == pending["issues"]
    if registered:
        for item in ("result", "result.json", "results/0/result.json"):
            blocked = await api_client.get(f"/api/v1/tasks/photo/{item}")
            assert blocked.status_code == 409
        saved = await api_client.put(
            "/api/v1/tasks/photo/results/0", json={"markdown": "未核验不可覆盖"},
        )
        assert saved.status_code == 409
        assert doc.read_text() == "unverified draft"
        assert task.results[0].markdown == "unverified draft"
        assert not (output / ".document.anchored.md").exists()
    else:
        report_path = output / ".quality_report.json"
        report_path.unlink()
        never_started = await api_client.get("/api/v1/tasks/photo/assets/document.md")
        assert never_started.status_code == 409
        task.status = TaskStatus.FAILED
        report_path.write_text(json.dumps({"issues": [{"code": "ppvl.audit"}]}))
        unregistered = await api_client.get("/api/v1/tasks/photo/download")
        assert unregistered.status_code == 409


@pytest.mark.parametrize("private", [False, True])
async def test_alternative_photo_delivery_is_explicitly_unverified(
    tmp_path: Path, api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
    private: bool,
) -> None:
    from docrestore.models import PipelineResult

    output = tmp_path / "out"
    output.mkdir()
    document = output / "document.md"
    document.write_text("synthetic document")
    if not private:
        (output / ".ppvl_runs").mkdir()
    report = {
        "include_document_excerpts": False,
        "summary": {"total": 1},
        "issues": [{"code": "ppvl.audit_unavailable", "severity": "warn"}],
    }
    (output / ".quality_report.json").write_text(json.dumps(report))
    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("alternative", TaskStatus.PROCESSING, str(tmp_path), str(output),
                pii=PIIConfig(enable=private))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    url = "/api/v1/tasks/alternative/assets/document.md"
    assert (await api_client.get(url)).status_code in {404, 409}
    task.status = TaskStatus.COMPLETED
    task.results = [PipelineResult(output_path=document, markdown=document.read_text())]
    delivered = await api_client.get(url)
    assert delivered.status_code == 200
    assert delivered.text == "synthetic document"
    quality = await api_client.get("/api/v1/tasks/alternative/quality")
    assert quality.status_code == 200
    assert quality.json()["issues"][0]["code"] == "ppvl.audit_unavailable"


async def test_photo_download_preserves_ready_sibling(
    tmp_path: Path, api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docrestore.models import PipelineResult

    manager = routes._get_manager()
    output = tmp_path / "out"
    task = Task("photo", TaskStatus.COMPLETED, str(tmp_path), str(output))
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    for name, code in [("a", "ppvl.audit_pending"), ("b", "ppvl.audit"), ("c", "")]:
        leaf = output / name
        leaf.mkdir(parents=True)
        doc = leaf / "document.md"
        doc.write_text(f"document {name}")
        if code:
            report = {"issues": [{"code": code}]}
            (leaf / ".quality_report.json").write_text(json.dumps(report))
        task.results.append(PipelineResult(
            output_path=doc, markdown=doc.read_text(), doc_dir=name,
        ))
    response = await api_client.get("/api/v1/tasks/photo/download")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert "b/document.md" in archive.namelist()
        assert "c/document.md" in archive.namelist()
        assert not any(name.startswith("a/") for name in archive.namelist())
    visible = await api_client.get("/api/v1/tasks/photo/results")
    assert visible.status_code == 200
    a, b, c = visible.json()["results"]
    assert a["error"]
    assert not a["markdown"]
    assert b["markdown"] == task.results[1].markdown
    assert c["markdown"] == task.results[2].markdown
    for index, status in enumerate((409, 200, 200)):
        saved = await api_client.put(
            f"/api/v1/tasks/photo/results/{index}", json={"markdown": "编辑"},
        )
        assert saved.status_code == status
        expected = "document a" if index == 0 else "编辑"
        assert task.results[index].output_path.read_text() == expected


def test_private_workspace_recovers_killed_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docrestore.pipeline import private_canvas

    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    public = tmp_path / "out"
    script = (
        "from pathlib import Path\n"
        "import os, signal\n"
        "from docrestore.pipeline.private_canvas import document_work_directory\n"
        "with document_work_directory(Path('output'), private_canvas=True) as work:\n"
        "    (work / 'test').write_text('private evidence')\n"
        "    print(work, flush=True)\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    with document_work_directory(public, private_canvas=True) as active:
        result = subprocess.run(  # noqa: S603 — 固定本地解释器和合成宿主退出程序。
            [sys.executable, "-c", script], capture_output=True, text=True,
            env={**os.environ, "TMPDIR": str(tmp_path)}, timeout=15, check=False,
        )
        assert result.returncode == -signal.SIGKILL, result.stderr
        abandoned = Path(result.stdout.strip())
        assert abandoned.is_relative_to(tmp_path)
        assert (abandoned / "test").is_file()
        with document_work_directory(public, private_canvas=True) as other:
            assert active.is_dir()
            assert other.is_dir()
            assert not abandoned.exists()
    assert not active.exists()


@pytest.mark.parametrize("residue", ["files/export.txt", "old_OCR/result.mmd",
                                     "document.md"])
async def test_private_photo_rejects_unverified_historical_deliverables(
    tmp_path: Path, residue: str,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "page.png").touch()
    previous = tmp_path / "output" / residue
    previous.parent.mkdir(parents=True)
    previous.write_text("private evidence")
    with pytest.raises(ValueError, match="不能复用"):
        await Pipeline(PipelineConfig()).process_many(
            source, tmp_path / "output", pii=PIIConfig(enable=True),
        )
    assert previous.read_text() == "private evidence"
    assert not (tmp_path / "output/.quality_report.json").exists()


async def test_private_delivery_checks_actual_result_and_current_output_policy(
    tmp_path: Path, api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docrestore.models import PipelineResult

    manager = routes._get_manager()
    output = tmp_path / "result"
    output.mkdir()
    draft = output / "document.md"
    draft.write_text("earlier unverified text")
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("private", TaskStatus.FAILED, str(tmp_path), str(output),
                pii=PIIConfig(enable=True))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    urls = ("assets/document.md", "download", "result.json")
    for url in urls:
        response = await api_client.get(f"/api/v1/tasks/private/{url}")
        assert response.status_code == 404
    task.status = TaskStatus.COMPLETED
    task.results = [PipelineResult(output_path=draft, markdown="old checked text")]
    (output / ".quality_report.json").write_text(json.dumps({
        "include_document_excerpts": False, "summary": {"total": 1},
        "issues": [{"code": "ppvl.audit_pending"}],
    }))
    pending = await api_client.get("/api/v1/tasks/private/download")
    assert pending.status_code == 409
    assert "核验" in pending.text
    (output / ".ppvl_runs").mkdir()
    for url in (*urls, "result", "results"):
        response = await api_client.get(f"/api/v1/tasks/private/{url}")
        assert response.status_code == 409
        assert draft.read_text() not in response.text


@pytest.mark.parametrize("source_type", ["exclude", "pptx", "direct"])
async def test_private_entry_rejects_previous_evidence_before_dispatch(
    tmp_path: Path, source_type: str,
) -> None:
    source = tmp_path / "input"
    source.mkdir()
    if source_type == "pptx":
        (source / "slides.pptx").touch()
    else:
        for name in ("included", "excluded"):
            (source / name).mkdir()
            (source / name / "page.png").touch()
    evidence = tmp_path / "out/excluded/deeper/.ppvl_runs/example/raw"
    evidence.parent.mkdir(parents=True)
    evidence.write_bytes(b"previous run")
    pipeline = Pipeline(PipelineConfig(profiling_enable=True))
    entry = pipeline.process_many if source_type == "direct" else pipeline.process_tree
    with pytest.raises(ValueError, match="不能复用"):
        await entry(
            source, tmp_path / "out", pii=PIIConfig(enable=True),
            ocr=OCRConfig(exclude_images=["excluded/page.png"]),
        )
    assert evidence.read_bytes() == b"previous run"
    assert list((tmp_path / "out").iterdir()) == [tmp_path / "out/excluded"]


@pytest.mark.parametrize("failure", ["unwarp", "worker", "engine"])
async def test_canvas_failure_exposes_only_new_pending_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    failure: str, api_client: AsyncClient,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "page.png").touch()
    output = tmp_path / "out"
    old_refs = output / ".ocr_geometry"
    old_refs.mkdir(parents=True)
    (old_refs / "page.json").write_text("{}")
    layout = output / ".layout.json"
    layout.write_text('{"previous": true}')
    (output / ".quality_report.json").write_text('{"previous": true}')
    historical = output / ".ppvl_runs/previous/report"
    historical.parent.mkdir(parents=True)
    historical.write_bytes(b"original review")
    pipeline = Pipeline(PipelineConfig(canvas_ocr=CanvasOCRConfig(enable=True)))
    if failure != "engine":
        pipeline.set_ocr_engine(AsyncMock())
    prepare = AsyncMock(side_effect=TimeoutError("worker timeout"))
    monkeypatch.setattr(canvas_ocr, "prepare_canvas", prepare)
    ocr = OCRConfig(paddle_use_doc_unwarping=failure == "unwarp")
    with pytest.raises((RuntimeError, ValueError, TimeoutError)):
        await pipeline.process_many(source, output, ocr=ocr)
    assert prepare.await_count == int(failure == "worker")
    assert json.loads((output / ".quality_report.json").read_text())["issues"][0][
        "code"
    ] == "ppvl.audit_pending"
    assert not layout.exists()
    assert old_refs.is_dir()
    assert not list(old_refs.iterdir())
    assert historical.read_bytes() == b"original review"
    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("canvas", TaskStatus.FAILED, str(source), str(output))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    quality = await api_client.get("/api/v1/tasks/canvas/quality")
    assert quality.status_code == 200
    assert [item["code"] for item in quality.json()["issues"]] == ["ppvl.audit_pending"]
    assert (await api_client.get("/api/v1/tasks/canvas/layout")).status_code == 404


async def test_pptx_cannot_publish_unchecked_private_slides(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.mkdir()
    deck = source / "deck.pptx"
    make_pptx(deck, ["sample@invalid.example"])
    output = tmp_path / "private"
    with pytest.raises(ValueError, match="PPTX.*脱敏"):
        await Pipeline(PipelineConfig(profiling_enable=True)).process_tree(
            source, output, pii=PIIConfig(enable=True),
        )
    assert not output.exists()
    assert list(source.iterdir()) == [deck]


async def test_failed_private_task_quality_excludes_old_raw_reports(
    tmp_path: Path, api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = routes._get_manager()
    outputs = tmp_path / "outputs"
    output = outputs / "result"
    leaf = output / "excluded"
    leaf.mkdir(parents=True)
    report = leaf / ".quality_report.json"
    excerpt = "previous raw excerpt"
    raw = {"summary": {"total": 1}, "issues": [{"message": excerpt}]}
    report.write_text(json.dumps(raw))
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: outputs, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("private", TaskStatus.FAILED, str(tmp_path / "input"), str(output),
                pii=PIIConfig(enable=True))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    submitted = await api_client.post("/api/v1/tasks", json={
        "image_dir": str(tmp_path / "input"), "output_dir": str(output),
        "pii": {"enable": True, "ner_backend": "none"},
    })
    assert submitted.status_code == 409
    assert set(manager._tasks) == {task.task_id}
    old_export = leaf / ".exports/document.pdf"
    old_export.parent.mkdir()
    old_export.write_bytes(b"previous export")
    resumed = await api_client.post("/api/v1/tasks/private/resume")
    assert resumed.status_code == 409
    assert set(manager._tasks) == {task.task_id}
    assert old_export.read_bytes() == b"previous export"
    response = await api_client.get("/api/v1/tasks/private/quality")
    assert response.status_code == 409
    assert excerpt not in response.text
    safe = {"summary": {"total": 0}, "issues": []}
    report.write_text(json.dumps(safe))
    response = await api_client.get("/api/v1/tasks/private/quality")
    assert response.status_code == 200
    assert response.json() == safe
    # 有摘要而无摘录的上一轮脱敏报告仍可通过同一个任务 API 读取。
    report.write_text(json.dumps({
        "include_document_excerpts": False, "summary": {"total": 1},
        "issues": [{"code": "cleaner.high_garbage_ratio",
                    "metadata": {"removed_ratio": 0.8}}],
    }))
    response = await api_client.get("/api/v1/tasks/private/quality")
    assert response.status_code == 200
    assert response.json() == json.loads(report.read_text())
    (leaf / ".ppvl_runs").mkdir()
    (leaf / ".ppvl_runs/evidence").touch()
    response = await api_client.get("/api/v1/tasks/private/quality")
    assert response.status_code == 409
