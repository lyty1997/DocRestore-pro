# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""成稿核验与交付回归。用真实任务库和 Storage 核对预览、保存与下载实物。"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from docrestore.api import routes
from docrestore.library.contracts import LibraryError, Principal
from docrestore.library.store import Store
from docrestore.models import PipelineResult, PipelineWarning
from docrestore.output.doc_meta_sidecar import (
    INCOMPLETE_ENTITY_NOTICE, DocMeta, WarningEntry, write_doc_meta,
)
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME, PPTX_IMAGES_FILENAME, PUBLIC_IMAGES_FILENAME,
)
from docrestore.persistence.database import ResultRow, TaskDatabase
from docrestore.pipeline import quality_report
from docrestore.pipeline.config import PIIConfig
from docrestore.pipeline.task_manager import TaskManager, TaskStatus
from docrestore.source_formats import preview_key
from tests.pipeline.test_pdf_ingest import _build_pipeline

from .code_support import code_task
from .task_support import fixture_task


@pytest.mark.parametrize("source", ["warning", "body", "meta", "report", "clean"])
@pytest.mark.parametrize("operation", ["preview", "edit", "download", "code"])
async def test_partial_draft_signals_survive_the_delivery_path(
    tmp_path: Path, api_client: AsyncClient, store: Store, owner: Principal,
    source: str, operation: str,
) -> None:
    """旧任务只保留一种未完成信号，也不能经编辑或另一下载格式解除原限制。"""
    fx = await code_task(tmp_path) if operation == "code" else fixture_task(tmp_path)
    path = fx.sample.result
    notice = INCOMPLETE_ENTITY_NOTICE
    warning = "pii_entity_check_incomplete"
    flags = [w.to_dict() for w in fx.task.results[0].warnings]
    if source == "warning":
        flags.append({"code": warning})
    if source == "meta":
        write_doc_meta(path.parent, DocMeta(warnings=[WarningEntry(warning)]))
    if source == "body":
        path.write_text(notice + "\n\n" + path.read_text())
    if source == "report":
        path.with_name(".quality_report.json").write_text(json.dumps({
            "include_document_excerpts": False, "summary": {"total": 1},
            "issues": [{"code": "privacy.entity_check_incomplete"}],
        }))
    limited = source != "clean"
    original = path.read_bytes()
    task_id = fx.task.task_id
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()

    async def load() -> TaskManager:
        manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        return manager

    try:
        await db.insert_task(
            task_id, "completed", fx.task.image_dir, fx.task.output_dir,
            pii=PIIConfig(enable=True),
        )
        await db.insert_results(task_id, [(str(path), "", "", "", json.dumps(flags))])
        fx.manager = await load()
        url = f"/api/v1/tasks/{task_id}"
        with patch.object(routes, "_get_manager", return_value=fx.manager):
            if operation == "preview":
                item = (await api_client.get(url + "/result")).json()
                assert (warning in [w["code"] for w in item["warnings"]]) is limited
                assert item["markdown"].count(notice) == int(limited)
                asset = await api_client.get(url + "/assets/document.md")
                assert asset.text.count(notice) == int(limited)
            elif operation == "edit":
                assert (await fx.prepare(store, owner)).decision.isolated is limited
                reply = await api_client.put(
                    url + "/results/0", json={"markdown": "v2"},
                )
                assert reply.status_code == 200
                fx.manager = await load()
                assert (await fx.prepare(store, owner)).decision.isolated is limited
                expected = notice + "\n\nv2" if limited else "v2"
                assert path.read_text() == expected
                assert reply.json().get("markdown", "v2") == expected
                return
            elif operation == "download":
                reply = await api_client.get(url + "/download?formats=json")
                with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
                    body = archive.read("document.md").decode()
                    data = json.loads(archive.read("document.json"))
                    assert data["document"]["markdown"] == body
                    assert body.count(notice) == int(limited)
                    assert (warning in [w["code"] for w in data["warnings"]]) is limited
            else:
                reply = await api_client.get(url + "/download")
                with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
                    assert ("files-index.json" in archive.namelist()) is not limited
                    assert ("files/src/m.py" in archive.namelist()) is not limited
                for endpoint in ("/files-index", "/files/src/m.py", "/code-layout"):
                    response = await api_client.get(url + endpoint)
                    assert response.status_code == (404 if limited else 200)
            assert path.read_bytes() == original
    finally:
        await db.close()


@pytest.mark.parametrize("registered", [False, True])
async def test_notice_after_first_registered_page_counts_once(
    tmp_path: Path, api_client: AsyncClient, *, registered: bool,
) -> None:
    fx = fixture_task(tmp_path)
    marker = f"<!-- page: {fx.photo.name} -->\n"
    body = INCOMPLETE_ENTITY_NOTICE + "\n\n保留原文\n"
    result = fx.task.results[0]
    result.page_keys = {preview_key(fx.photo.name)} if registered else None
    result.markdown = marker + body
    result.warnings = [PipelineWarning("pii_entity_check_incomplete")]
    result.output_path.write_text(body)
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        url = f"/api/v1/tasks/{fx.task.task_id}"
        single = (await api_client.get(url + "/result")).json()
        many = (await api_client.get(url + "/results")).json()["results"]
        assert many == [single]
        assert single["markdown"] == marker + body
        assert (await api_client.get(url + "/assets/document.md")).text == body


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("notice_at", ["marker", "top", "omitted", "new", "clean"])
async def test_internal_page_markers_do_not_duplicate_a_partial_notice(
    tmp_path: Path, api_client: AsyncClient, store: Store, owner: Principal,
    notice_at: str, *, registered: bool,
) -> None:
    """人工保存时移动、删除或新添说明，分册重载前后核对可见次数与隔离状态。"""
    fx = fixture_task(tmp_path)
    task_id = fx.task.task_id
    path = fx.sample.result
    preview = path.with_name(ANCHORED_DOCUMENT_FILENAME)
    marker = f"<!-- page: {fx.photo.name} -->\n"
    notice = INCOMPLETE_ENTITY_NOTICE + "\n\n"
    warning = "pii_entity_check_incomplete"
    before = notice_at not in {"new", "clean"}
    after = notice_at != "clean"
    path.write_text((notice if before else "") + "before\n")
    preview.write_text(marker + path.read_text())
    keys = json.dumps([preview_key(fx.photo.name)]) if registered else None
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        await db.insert_task(
            task_id, "pending", fx.task.image_dir, fx.task.output_dir,
            pii=PIIConfig(enable=True),
        )
        await db.complete_task_with_results(task_id, "completed", [
            (str(path), "", "", "", "[]", None, keys),
        ])
        url = f"/api/v1/tasks/{task_id}"
        for phase in ("edit", "read"):
            fx.manager = TaskManager(
                _build_pipeline(), db=db, storage=fx.manager.storage,
            )
            assert await fx.manager.load_persisted_tasks() == 1
            with patch.object(routes, "_get_manager", return_value=fx.manager):
                if phase == "edit":
                    draft = {
                        "top": notice + marker, "marker": marker + notice,
                        "new": marker + notice,
                    }.get(notice_at, marker) + "after\n"
                    receipt = await api_client.put(
                        url + "/results/0", json={"markdown": draft},
                    )
                    assert receipt.status_code == 200
                    effective = receipt.json().get("markdown", draft)
                    assert effective.count(INCOMPLETE_ENTITY_NOTICE) == int(after)
                data = (await api_client.get(url + "/result")).json()
                assert data["markdown"].count(INCOMPLETE_ENTITY_NOTICE) == int(after)
                assert data["markdown"].count(marker) == 1
                assert data["markdown"] == preview.read_text()
                assert (warning in [w["code"] for w in data["warnings"]]) is after
                assert path.read_text() == (notice if after else "") + "after\n"
                assert (await fx.prepare(store, owner)).decision.isolated is after
    finally:
        await db.close()


@pytest.mark.parametrize("record", [
    "truncated", "object", "empty", "meta", "report", "clean", "legacy", "structured",
])
async def test_history_requires_readable_warning_receipts(
    tmp_path: Path, api_client: AsyncClient, caplog: pytest.LogCaptureFixture,
    record: str,
) -> None:
    """单册告警损坏时不能交付或覆盖该册，旧式有效警告和其他分册仍可读。"""
    fx = fixture_task(tmp_path)
    a, b = (fx.sample.result.parent / part / "document.md" for part in ("a", "b"))
    for path in (a, b):
        path.parent.mkdir()
        path.write_text(path.parent.name)
    sample = "SyntheticWarning"
    warning = {"code": "pii_entity_check_incomplete", "params": {"text": sample}}
    raw = {
        "truncated": json.dumps([warning])[:-1], "object": json.dumps(warning),
        "empty": "", "legacy": '["旧任务中文警告"]',
        "structured": json.dumps([warning]),
    }.get(record, "[]")
    if record == "meta":
        a.with_name(".doc_meta.json").write_text(json.dumps({
            "version": 1, "warnings": warning,
        }))
    issue = {"code": "privacy.entity_check_incomplete", "message": sample}
    a.with_name(".quality_report.json").write_text(json.dumps({
        "summary": {"total": 1},
        "issues": issue if record == "report" else [
            {"code": "ocr.sample", "message": sample},
        ],
    }))
    task_id = fx.task.task_id
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        await db.insert_task(
            task_id, "pending", fx.task.image_dir, fx.task.output_dir,
            pii=PIIConfig(enable=False),
        )
        await db.complete_task_with_results(task_id, "completed", [
            (str(a), sample, "a", "", raw), (str(b), "B", "b"),
        ])
        manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        assert sample not in caplog.text
        url = f"/api/v1/tasks/{task_id}"
        valid = record in {"clean", "legacy", "structured"}
        with patch.object(routes, "_get_manager", return_value=manager):
            listing = (await api_client.get(url + "/results")).json()["results"]
            assert listing[1]["markdown"] == "b"
            assert (await api_client.get(url + "/result")).status_code == (
                200 if valid else 409
            )
            if not valid:
                assert listing[0]["markdown"] == listing[0]["doc_title"] == ""
                assert listing[0]["error"]
                assert sample not in (await api_client.get(url + "/quality")).text
            elif record == "legacy":
                assert "旧任务中文警告" in str(listing[0]["warnings"])
            elif record == "structured":
                assert listing[0]["markdown"].startswith(INCOMPLETE_ENTITY_NOTICE)
            saved = await api_client.put(url + "/results/0", json={"markdown": "A"})
            assert saved.status_code == (200 if valid else 409)
            assert a.read_text().endswith("A" if valid else "a")
            assert b.read_text() == "b"
            response = await api_client.get(url + "/download")
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                assert archive.read("b/document.md") == b"b"
                assert ("a/document.md" in archive.namelist()) is valid
    finally:
        await db.close()


@pytest.mark.parametrize("restrict", [True, False])
async def test_waiting_code_save_rechecks_the_current_delivery(
    tmp_path: Path, api_client: AsyncClient, *, restrict: bool,
) -> None:
    """另一个保存占用索引写锁时，先完成兼容稿编辑，释放后核对源码和索引。"""
    fx = await code_task(tmp_path)
    root = fx.sample.result.parent
    file = root / "files/src/m.py"
    index = root / "files-index.json"
    previous = file.read_bytes(), index.read_bytes()
    waiting = asyncio.Event()

    class WriteQueue(asyncio.Lock):
        async def acquire(self) -> Literal[True]:
            if self.locked():
                waiting.set()
            return await super().acquire()

    queue = WriteQueue()
    url = f"/api/v1/tasks/{fx.task.task_id}"
    line = "print(7)"
    with (
        patch.object(routes, "_get_manager", return_value=fx.manager),
        patch.object(routes, "_CODE_FILE_WRITE_LOCK", queue),
    ):
        async with queue:
            pending = asyncio.create_task(api_client.put(
                url + "/files/src/m.py", json={"content": line},
            ))
            await asyncio.wait_for(waiting.wait(), 5)
            text = (INCOMPLETE_ENTITY_NOTICE + "\n\n" if restrict else "") + "手工稿"
            edited = await api_client.put(url + "/results/0", json={"markdown": text})
            assert edited.status_code == 200
            assert fx.task.code_available("") is not restrict
        written = await asyncio.wait_for(pending, 5)
        if restrict:
            assert (file.read_bytes(), index.read_bytes()) == previous
        else:
            assert file.read_text() == line
            assert index.read_bytes() != previous[1]
        assert written.status_code == (404 if restrict else 200)


@pytest.mark.parametrize("private", [True, False])
async def test_partial_code_summary_applies_without_a_mode_snapshot(
    tmp_path: Path, api_client: AsyncClient, *, private: bool,
) -> None:
    """旧任务没有代码模式字段时也能按分册登记保护未检查的报告。"""
    fx = await code_task(tmp_path)
    fx.task.pii = PIIConfig(enable=private)
    fx.task.code = None
    fx.task.results[0].warnings.append(PipelineWarning("pii_entity_check_incomplete"))
    raw = "synthetic file name"
    path = fx.sample.result.with_name(".quality_report.json")
    path.write_text(json.dumps({
        "include_document_excerpts": False, "summary": {"total": 1},
        "issues": [{"code": "ocr.sample", "message": raw}],
    }))
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        url = f"/api/v1/tasks/{fx.task.task_id}"
        quality = await api_client.get(url + "/quality")
        assert quality.status_code == 200
        assert raw not in quality.text
        assert "privacy.entity_check_incomplete" in quality.text
        response = await api_client.get(url + "/download")
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert json.loads(archive.read(path.name)) == quality.json()
            assert "left/files/src/m.py" in archive.namelist()
            assert "files/src/m.py" not in archive.namelist()


async def test_new_delivery_rejects_a_misplaced_result_before_publication(
    tmp_path: Path, api_client: AsyncClient,
) -> None:
    fx = fixture_task(tmp_path)
    pipe = _build_pipeline()
    pipe.config.ocr.production_runtime = True
    manager = TaskManager(pipe, storage=fx.manager.storage)
    task = manager.create_task(fx.task.image_dir, fx.task.output_dir)
    wrong = PipelineResult(fx.sample.result, "wrong", doc_dir="other")
    with patch.object(pipe, "process_tree", return_value=[wrong, *fx.task.results]):
        await manager.run_task(task.task_id)
    assert task.status is TaskStatus.FAILED
    with patch.object(routes, "_get_manager", return_value=manager):
        url = f"/api/v1/tasks/{task.task_id}"
        first, second = (await api_client.get(url + "/results")).json()["results"]
        assert first["error"] == quality_report.DOCUMENT_NOT_READY
        assert not first["markdown"]
        assert second["markdown"] == fx.sample.result.read_text()
        saved = await api_client.put(url + "/results/1", json={"markdown": "edited"})
        assert saved.status_code == 200
        assert fx.sample.result.read_text() == "edited"


@pytest.mark.parametrize("fault", ["io", "truncated", "none"])
async def test_history_lookup_failure_never_grants_legacy_root_access(
    tmp_path: Path, api_client: AsyncClient, fault: str,
) -> None:
    """缺分册记录的旧任务仍可访问。装载失败不能把分册任务误当成这样的旧任务。"""
    fx = fixture_task(tmp_path)
    path = fx.sample.result
    current = path.parent / "current" / "document.md"
    current.parent.mkdir()
    current.write_text("current")
    old = path.parent.parent / "legacy"
    old.mkdir()
    (old / "document.md").write_text("legacy")
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        for task_id, directory in (("legacy", old), ("multi", path.parent)):
            await db.insert_task(
                task_id, "completed", fx.task.image_dir, str(directory),
                pii=PIIConfig(enable=False),
            )
        await db.insert_results("multi", [(str(current), "", "current")])
        get_results = db.get_results

        async def load(task_id: str) -> list[ResultRow]:
            if task_id == "multi":
                if fault == "io":
                    raise OSError("synthetic")
                if fault == "truncated":
                    return []
            return await get_results(task_id)

        manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
        url = "/api/v1/tasks/multi"
        with patch.object(routes, "_get_manager", return_value=manager):
            with patch.object(db, "get_results", side_effect=load):
                await manager.load_persisted_tasks()
            legacy = await api_client.get("/api/v1/tasks/legacy/assets/document.md")
            assert legacy.text == "legacy"
            root = await api_client.get(url + "/assets/document.md")
            assert root.status_code == 404
            # 临时失败后可以重新装入原任务，不需要删除现有的历史记录。
            await manager.load_persisted_tasks()
            listing = await api_client.get(url + "/results")
            assert listing.json()["results"][0]["markdown"] == "current"
    finally:
        await db.close()


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("condition", ["delete", "unreadable", "empty"])
async def test_unavailable_markdown_is_not_an_editable_empty_result(
    tmp_path: Path, api_client: AsyncClient, *, restart: bool, condition: str,
) -> None:
    """物理删除和读取失败都不能伪装成合法空稿。重试清理或重新读取须能收敛。"""
    fx = fixture_task(tmp_path)
    path = fx.sample.result
    db = TaskDatabase(str(tmp_path / "history.db"))
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    await db.initialize()
    try:
        task = manager.create_task(fx.task.image_dir, fx.task.output_dir)
        if condition == "empty":
            path.write_bytes(b"")
            fx.task.results[0].markdown = ""
        with patch.object(
            manager.pipeline, "process_tree", return_value=fx.task.results,
        ):
            await manager.run_task(task.task_id)
        assert task.status == TaskStatus.COMPLETED
        if condition == "delete":
            with patch.object(db, "delete_task", side_effect=OSError("synthetic")):
                assert await manager.delete_task(task.task_id)
            assert not path.exists()
            assert await db.get_task(task.task_id)
        if condition == "unreadable":
            path.write_bytes(b"\xff")
        if restart:
            await db.close()
            await db.initialize()
            manager = TaskManager(manager.pipeline, db=db, storage=manager.storage)
            assert await manager.load_persisted_tasks() == 1

        root = f"/api/v1/tasks/{task.task_id}"
        with patch.object(routes, "_get_manager", return_value=manager):
            item, = (await api_client.get(root + "/results")).json()["results"]
            single = await api_client.get(root + "/result")
            saved = await api_client.put(root + "/results/0", json={"markdown": "edit"})
            if condition == "empty":
                assert single.status_code == saved.status_code == 200
                assert not item["error"]
                assert not item["markdown"]
                assert path.read_text() == "edit"
                return
            assert (single.status_code, saved.status_code) == (409, 409)
            assert item["error"] == quality_report.DOCUMENT_NOT_READY
            assert not item["markdown"]
            assert not item["doc_title"]
            if condition == "unreadable":
                assert path.read_bytes() == b"\xff"
                path.write_text("recovered")
                recovered = await api_client.get(root + "/result")
                assert recovered.json()["markdown"] == "recovered"
            else:
                assert not path.parent.exists()
                assert await manager.delete_task(task.task_id) == ""
                assert await db.get_task(task.task_id) is None
                assert (await api_client.get(root + "/results")).status_code == 404
    finally:
        await db.close()


@pytest.mark.parametrize("missing", [True, False])
async def test_compatibility_markdown_and_source_delivery_are_independent(
    tmp_path: Path, api_client: AsyncClient, *, missing: bool,
) -> None:
    """代码分册保留文档视图，包括只能在文档视图打开的子目录。"""
    fx = await code_task(tmp_path)
    root = f"/api/v1/tasks/{fx.task.task_id}"
    if missing:
        fx.task.results[0].output_path.unlink()
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        assert (await api_client.get(root + "/files-index")).status_code == 200
        assert (await api_client.get(root + "/files/src/m.py")).status_code == 200
        items = (await api_client.get(root + "/results")).json()["results"]
        assert bool(items[0]["error"]) is missing
        for item, result in zip(items, fx.task.results, strict=True):
            if result.output_path.is_file():
                assert item["markdown"] == result.output_path.read_text()
        assert (await api_client.get(root + "/result")).status_code == (
            409 if missing else 200
        )


@pytest.mark.parametrize("target", ["crop", "assets", "download", "json"])
@pytest.mark.parametrize("condition", ["missing", "invalid", "valid"])
async def test_body_state_applies_to_dependent_deliveries(
    tmp_path: Path, api_client: AsyncClient, condition: str, target: str,
) -> None:
    """已有分册的图片和导出必须随本册交付，不能借用另一册的成稿。"""
    fx = fixture_task(tmp_path)
    root = f"/api/v1/tasks/{fx.task.task_id}"
    directory = fx.sample.result.parent
    other = directory / "other" / "document.md"
    other.parent.mkdir()
    other.write_text("other")
    fx.task.results.append(PipelineResult(other, "other", doc_dir="other"))
    image = directory / "images" / "available.jpg"
    image.write_bytes(fx.photo.read_bytes())
    if condition == "missing":
        fx.sample.result.unlink()
    if condition == "invalid":
        fx.sample.result.write_bytes(b"\xff")
    valid = condition == "valid"
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        current, sibling = (await api_client.get(root + "/results")).json()["results"]
        assert bool(current["error"]) is not valid
        assert sibling["markdown"] == "other"
        if target == "crop":
            response = await api_client.post(root + "/crop-figure", json={
                "source_filename": fx.photo.name,
                "box": {"x0": 0, "y0": 0, "x1": 8, "y1": 8},
            })
            assert response.status_code == (200 if valid else 409)
            assert (image.parent / "manual_1.jpg").exists() is valid
        elif target == "assets":
            response = await api_client.get(root + "/assets/images/available.jpg")
            assert response.status_code == (200 if valid else 409)
        elif target == "download":
            for suffix in ("", "?formats=json"):
                response = await api_client.get(root + "/download" + suffix)
                assert response.status_code == 200
                with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                    assert archive.read("other/document.md") == b"other"
                    assert ("images/available.jpg" in archive.namelist()) is valid
                    assert ("document.md" in archive.namelist()) is valid
        else:
            for url in ("/result.json", "/results/0/result.json"):
                response = await api_client.get(root + url)
                expected = {"missing": 404, "invalid": 409, "valid": 200}
                assert response.status_code == expected[condition]


async def test_manual_figure_publish_failure_removes_only_the_new_crop(
    tmp_path: Path, api_client: AsyncClient,
) -> None:
    fx = fixture_task(tmp_path)
    directory = fx.sample.result.parent
    image = directory / "images" / "manual_1.jpg"
    image.write_bytes(fx.photo.read_bytes())
    manifest = directory / PUBLIC_IMAGES_FILENAME
    manifest.write_text("images/manual_1.jpg\n")
    root = f"/api/v1/tasks/{fx.task.task_id}"
    with (
        patch.object(routes, "_get_manager", return_value=fx.manager),
        patch("docrestore.output.renderer.publish_manual_image", side_effect=OSError),
    ):
        response = await api_client.post(root + "/crop-figure", json={
            "source_filename": fx.photo.name,
            "box": {"x0": 0, "y0": 0, "x1": 8, "y1": 8},
        })
        assert response.status_code == 500
        assert image.read_bytes() == fx.photo.read_bytes()
        assert manifest.read_text() == "images/manual_1.jpg\n"
        assert not (image.parent / "manual_2.jpg").exists()


@pytest.mark.parametrize("record", ["manifest", "overlap", "anchor", "good", "no_lf"])
@pytest.mark.parametrize("entry", ["asset", "crop", "json", "zip", "prepare"])
async def test_sidecar_failures_preserve_independent_deliveries(
    tmp_path: Path, api_client: AsyncClient, store: Store, owner: Principal,
    record: str, entry: str,
) -> None:
    """损坏的插图清单不再接收裁图，损坏的页标不影响不依赖它的下载。"""
    fx = fixture_task(tmp_path)
    directory = fx.sample.result.parent
    image = directory / "images" / "sample.jpg"
    image.write_bytes(fx.photo.read_bytes())
    manifest = directory / PUBLIC_IMAGES_FILENAME
    listing = b"images/sample.jpg" + (b"" if record == "no_lf" else b"\n")
    if record == "manifest":
        listing += b"interrupted"
    manifest.write_bytes(listing)
    if record == "overlap":
        (directory / PPTX_IMAGES_FILENAME).write_bytes(b"")
    if record == "anchor":
        (directory / ANCHORED_DOCUMENT_FILENAME).write_bytes(b"\xff")
    other = directory / "other" / "document.md"
    other.parent.mkdir()
    other.write_text("other")
    fx.task.results.append(PipelineResult(other, "other", doc_dir="other"))
    root = f"/api/v1/tasks/{fx.task.task_id}"
    images_ready = record not in {"manifest", "overlap"}
    json_ready = images_ready and record != "anchor"
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        assert (await api_client.get(root + "/result")).status_code == 200
        if entry == "asset":
            response = await api_client.get(root + "/assets/images/sample.jpg")
            assert response.status_code == (200 if images_ready else 409)
        elif entry == "crop":
            await _verify_crop(
                api_client, root, fx.photo, image, manifest, listing,
                ready=images_ready,
            )
        elif entry == "json":
            for suffix in ("/result.json", "/results/0/result.json"):
                got = await api_client.get(root + suffix)
                assert got.status_code == (200 if json_ready else 409)
        elif entry == "zip":
            await _verify_zip(
                api_client, root, json_ready=json_ready, images_ready=images_ready,
            )
            fx.task.results.pop()
            direct = await api_client.get(root + "/download?formats=json")
            assert direct.status_code == (200 if json_ready else 409)
        elif not json_ready:
            with pytest.raises(LibraryError, match="RESULT_NOT_DELIVERED"):
                await fx.prepare(store, owner)
        else:
            await fx.prepare(store, owner)


async def _verify_crop(
    api_client: AsyncClient, root: str, photo: Path, image: Path, manifest: Path,
    listing: bytes, *, ready: bool,
) -> None:
    response = await api_client.post(root + "/crop-figure", json={
        "source_filename": photo.name,
        "box": {"x0": 0, "y0": 0, "x1": 8, "y1": 8},
    })
    if not ready:
        assert response.status_code == 409
        assert not list(image.parent.glob("manual_*.jpg"))
        assert manifest.read_bytes() == listing
    else:
        assert response.status_code == 200
        for name in (response.json()["asset_path"], "images/sample.jpg"):
            asset = await api_client.get(f"{root}/assets/{name}")
            assert asset.status_code == 200


async def _verify_zip(
    api_client: AsyncClient, root: str, *, json_ready: bool, images_ready: bool,
) -> None:
    for suffix in ("", "?formats=json"):
        included = json_ready if suffix else images_ready
        download = await api_client.get(root + "/download" + suffix)
        assert download.status_code == 200
        with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
            names = archive.namelist()
            assert "other/document.md" in names
            assert ("document.md" in names) is included
            assert ("images/sample.jpg" in names) is included
            if suffix:
                assert "other/document.json" in names
                assert ("document.json" in names) is included


@pytest.mark.parametrize("source", ["normal", "partial", "damaged"])
@pytest.mark.parametrize("first", ["preview", "save"])
async def test_delayed_delivery_after_restoring_historical_alias(
    tmp_path: Path, api_client: AsyncClient, source: str, first: str,
) -> None:
    """旧分册的落点与登记暂时不符。恢复后仍须核验隐私提示和检查记录。"""
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    alias, other = root.with_name("alias"), root.with_name("other")
    original, unrelated = (folder / "a/document.md" for folder in (root, other))
    for document in (original, unrelated):
        document.parent.mkdir(parents=True)
        document.write_text(document.parent.parent.name)
    if source != "normal":
        original.with_name(".quality_report.json").write_text(
            json.dumps({"issues": [{"code": "privacy.entity_check_incomplete"}]})
            if source == "partial" else "{",
        )
    alias.symlink_to(root, target_is_directory=True)
    db = TaskDatabase(str(tmp_path / "restore.db"))
    await db.initialize()
    try:
        await db.insert_task(
            "old", "pending", fx.task.image_dir, str(alias),
            pii=PIIConfig(enable=False),
        )
        await db.complete_task_with_results(
            "old", "completed", [(str(original), "原稿", "a")],
        )
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
        storage = manager.storage
        url = "/api/v1/tasks/old"
        with (
            patch.object(routes, "_get_manager", return_value=manager),
            patch.object(storage, "get_bytes", wraps=storage.get_bytes) as read,
        ):
            assert await manager.load_persisted_tasks() == 1
            assert (await api_client.get(url + "/result")).status_code == 409
            read.assert_not_awaited()
            alias.unlink()
            alias.symlink_to(root, target_is_directory=True)
            if first == "preview":
                replies = await asyncio.gather(*(
                    api_client.get(url + "/result") for _ in range(3)
                ))
                if source == "damaged":
                    assert all(reply.status_code == 409 for reply in replies)
                else:
                    notice = INCOMPLETE_ENTITY_NOTICE if source == "partial" else ""
                    for reply in replies:
                        assert reply.status_code == 200
                        assert reply.json()["markdown"] == (
                            f"{notice}\n\n{root.name}" if notice else root.name
                        )
            saved = await api_client.put(url + "/results/0", json={"markdown": "新稿"})
            assert saved.status_code == (409 if source == "damaged" else 200)
            assert unrelated.read_text() == other.name
            expected = {
                "normal": "新稿", "partial": INCOMPLETE_ENTITY_NOTICE + "\n\n新稿",
                "damaged": root.name,
            }
            assert original.read_text() == expected[source]
    finally:
        await db.close()


@pytest.mark.parametrize("record", ["sibling", "duplicate", "normal", "alias"])
@pytest.mark.parametrize("entry", ["load", "preview", "json", "save", "zip", "crop"])
async def test_history_requires_one_result_per_registered_leaf(
    tmp_path: Path, api_client: AsyncClient, record: str, entry: str,
) -> None:
    """历史分册有重复或结果路径错位时，不能让同批次其它分册代为交付。"""
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    a, b = (root / part / "document.md" for part in ("a", "b"))
    for path in (a, b):
        path.parent.mkdir()
        path.write_text(path.parent.name)
    registered = root
    if record == "alias":
        registered = root.with_name("alias")
        registered.symlink_to(root, target_is_directory=True)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        task_id = fx.task.task_id
        await db.insert_task(
            task_id, "pending", fx.task.image_dir, str(registered),
            pii=PIIConfig(enable=False),
        )
        rows = [(str(b if record == "sibling" else a), "A", "a"), (str(b), "B", "b")]
        if record == "duplicate":
            rows.append((str(a), "A2", "a"))
        await db.complete_task_with_results(task_id, "completed", rows)
        manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        task = manager.get_task(task_id)
        assert task is not None
        url = f"/api/v1/tasks/{task_id}"
        valid = record in {"normal", "alias"}
        with patch.object(routes, "_get_manager", return_value=manager):
            if entry == "load":
                assert task.results[0].markdown == ("a" if valid else "")
                assert task.results[1].markdown == "b"
            elif entry == "preview":
                listing = (await api_client.get(url + "/results")).json()["results"]
                assert listing[1]["markdown"] == "b"
                assert listing[0]["markdown"] == ("a" if valid else "")
                assert bool(listing[0]["error"]) is not valid
                assert (await api_client.get(url + "/result")).status_code == (
                    200 if valid else 409
                )
            elif entry == "json":
                for endpoint in ("/result.json", "/results/0/result.json"):
                    got = await api_client.get(url + endpoint)
                    assert got.status_code == (200 if valid else 409)
            elif entry == "save":
                saved = await api_client.put(url + "/results/0", json={"markdown": "A"})
                assert b.read_text() == "b"
                assert a.read_text() == ("A" if valid else "a")
                assert saved.status_code == (200 if valid else 409)
            elif entry == "crop":
                cropped = await api_client.post(url + "/crop-figure", json={
                    "source_filename": fx.photo.name, "doc_dir": "a",
                    "box": {"x0": 0, "y0": 0, "x1": 8, "y1": 8},
                })
                assert cropped.status_code == (200 if valid else 409)
            else:
                response = await api_client.get(url + "/download")
                with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                    assert archive.read("b/document.md") == b"b"
                    assert ("a/document.md" in archive.namelist()) is valid
    finally:
        await db.close()
