# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""用真实任务库核对共享输出归属。新旧双方分别删除，并重新水合。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import zipfile
from collections.abc import Awaitable, Collection
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import pytest
from httpx import AsyncClient
from PIL import Image
from starlette.websockets import WebSocket

from docrestore.api import routes
from docrestore.api.errors import ApiBusinessError
from docrestore.api.schemas import CropBox, CropFigureRequest, UpdateMarkdownRequest
from docrestore.library.candidate import Attempt
from docrestore.library.contracts import LibraryError, Principal, digest, new_id
from docrestore.library.delivery import TaskInput, current_delivery, prepare_task
from docrestore.library.store import Store
from docrestore.models import PageOCR, PipelineResult, PipelineWarning
from docrestore.output.exporters.json_exporter import build_document_json
from docrestore.persistence.database import OutputOwner, TaskDatabase
from docrestore.pipeline.config import (
    CodeRestoreConfig, PIIConfig, PipelineConfig, PowerPointRestoreConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline import quality_report
from docrestore.pipeline.quality_report import QualityIssue, QualityReport
from docrestore.pipeline.render import render_pdf_to_dir
from docrestore.pipeline.task_manager import (
    OutputDirectoryBusyError, Task, TaskManager, TaskStatus,
)
from docrestore.source_formats import preview_key
from tests.pipeline.test_pdf_ingest import _build_pipeline
from tests.support.pdf_fixtures import make_pdf

from .code_support import code_task
from .task_support import fixture_task


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("pdf", [True, False])
@pytest.mark.parametrize("kind", ["fence", "comment"])
async def test_registered_page_names_survive_edits_and_restart(
    tmp_path: Path, store: Store, owner: Principal, *, pdf: bool, kind: str,
) -> None:
    """顶层的普通注释仍在原文，跨过代码的真实页界可以用于源图列表。"""
    fx = fixture_task(tmp_path)
    root = tmp_path / "source"
    root.mkdir()
    output = fx.sample.result.parent.parent / "book"
    names = ["left.png", "right.png"]
    if pdf:
        make_pdf(root / "book.pdf", ["one", "two"])
        names = ["book_page_0001.png", "book_page_0002.png"]
    else:
        for name in names:
            Image.new("RGB", (64, 64), "blue").save(root / name)
    example = "<!-- page: demo.png -->"
    texts = (f"标题\n\n~~~md\n内容\n{example}", "余下内容\n~~~\n\n第二页说明")
    if kind == "comment":
        texts = (f"标题\n\n{example}\n\n第一页说明", "第二页说明")

    async def ocr(path: Path, target: Path) -> PageOCR:
        return PageOCR(
            path, (64, 64), texts[names.index(path.name)], output_dir=target,
            ocr_input_sha256=digest(path.read_bytes()),
        )

    pipe = _build_pipeline()
    engine = MagicMock()
    engine.ocr = AsyncMock(side_effect=ocr)
    pipe.set_ocr_engine(engine)
    db = TaskDatabase(str(tmp_path / "db.sqlite"))
    await db.initialize()
    manager = TaskManager(pipe, db=db, storage=fx.manager.storage)
    try:
        task = manager.create_task(str(root), str(output))
        await manager.run_task(task.task_id)
        assert task.status is TaskStatus.COMPLETED, task.error
        doc = output / "document.md"
        assert example in doc.read_text("utf-8")
        data = build_document_json(doc, output / "images")["document"]
        assert isinstance(data, dict)
        assert data["blocks"][-1]["geometry"]["page"] == names[1]
        if pdf:
            item = await prepare_task(
                store, owner, manager,
                TaskInput(kind="task_result", task_id=task.task_id, result_index=0),
                Attempt(operation_id=new_id(), item_id=new_id()),
            )
            original, = item.units[0].assets
            assert original.name == "book.pdf"
        for current in (manager, TaskManager(pipe, db=db, storage=manager.storage)):
            if current is not manager:
                assert await current.load_persisted_tasks() == 1
            with patch.object(routes, "_get_manager", return_value=current):
                one = await routes.get_result(task.task_id)
                many = await routes.get_results(task.task_id)
                first = await routes.get_result_json(task.task_id)
                indexed = await routes.get_result_index_json(task.task_id, 0)
                zipped = await routes.download_task_result(task.task_id, formats="json")
            with zipfile.ZipFile(io.BytesIO(bytes(zipped.body))) as archive:
                exported = json.loads(archive.read("document.json"))["document"]
                assert archive.read("document.md").decode() == exported["markdown"]
            assert json.loads(bytes(first.body))["document"] == exported
            assert json.loads(bytes(indexed.body))["document"] == exported
            assert exported["blocks"][-1]["geometry"]["page"] == names[1]
            assert example in json.dumps(exported["blocks"])
            assert one.model_dump()["page_names"] == names
            assert many.results[0].model_dump()["page_names"] == names
            if current is manager:
                edited = one.markdown + "\n<!-- page: added.png -->\n补记\n"
                error = await current.update_result_markdown(task.task_id, 0, edited)
                assert error is None
            else:
                assert "补记" in one.markdown
                assert "<!-- page: added.png -->" in json.dumps(exported["blocks"])
                assert all(name not in exported["markdown"] for name in names)
                assert example in exported["markdown"]
    finally:
        await db.close()


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("duplicate", [True, False])
async def test_private_edit_keeps_original_filename_out_of_download(
    tmp_path: Path, *, duplicate: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "photos"
    root.mkdir()
    name = "private-filename.png"
    Image.new("RGB", (40, 40)).save(root / name)
    output = fx.sample.result.parent.parent / "new"
    pipe = _build_pipeline()
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=PageOCR(root / name, (40, 40), "Body"))
    pipe.set_ocr_engine(engine)
    manager = TaskManager(pipe, storage=fx.manager.storage)
    task = manager.create_task(
        str(root), str(output), pii=PIIConfig(enable=True, ner_backend="none"),
    )
    await manager.run_task(task.task_id)
    assert task.status is TaskStatus.COMPLETED, task.error
    marker = f"<!-- page: {name} -->"
    with patch.object(routes, "_get_manager", return_value=manager):
        original = (await routes.get_result(task.task_id)).markdown
        assert marker in original
        edited = original + "\n补记\n" + (marker if duplicate else "")
        error = await manager.update_result_markdown(task.task_id, 0, edited)
        current = (await routes.get_result(task.task_id)).markdown
        reply = await routes.download_task_result(task.task_id, formats="json")
        if duplicate:
            assert error
            assert name not in error
            assert current == original
        else:
            assert error is None
            assert current == edited
        assert (output / ".document.anchored.md").read_text() == current
        with zipfile.ZipFile(io.BytesIO(bytes(reply.body))) as archive:
            download = archive.read("document.md").decode()
            assert ("补记" in download) is not duplicate
            assert download == (output / "document.md").read_text()
            assert name not in download
            assert name not in archive.read("document.json").decode()


@pytest.mark.parametrize("consumer", ["restart", "library", "json"])
async def test_registered_photos_cannot_borrow_a_new_preview(
    tmp_path: Path, store: Store, owner: Principal, consumer: str,
) -> None:
    fx = fixture_task(tmp_path)
    original = fx.photo.name
    neighbor = fx.photo.with_name("neighbor.png")
    Image.new("RGB", (12, 9)).save(neighbor)
    sidecar = fx.sample.result.with_name(".document.anchored.md")
    sidecar.write_text(sidecar.read_text().replace(original, neighbor.name))
    fx.task.results[0].page_keys = {preview_key(original)}
    if consumer == "library":
        unit, = (await fx.prepare(store, owner)).units
        assert not unit.assets
        assert not unit.evidence["pages"]
        assert "ORIGINAL_MISSING" in unit.missing
    elif consumer == "json":
        with patch.object(routes, "_get_manager", return_value=fx.manager):
            reply = await routes.get_result_json(fx.task.task_id)
        assert neighbor.name not in bytes(reply.body).decode()
    else:
        db = TaskDatabase(str(tmp_path / "history.sqlite"))
        await db.initialize()
        try:
            await db.insert_task(
                fx.task.task_id, "pending", fx.task.image_dir, fx.task.output_dir,
            )
            keys = json.dumps([preview_key(original)])
            await db.complete_task_with_results(fx.task.task_id, "completed", [
                (str(fx.sample.result), "", "", "", "[]", None, keys),
            ])
            manager = TaskManager(
                fx.manager.pipeline, db=db, storage=fx.manager.storage,
            )
            await manager.load_persisted_tasks()
            with patch.object(routes, "_get_manager", return_value=manager):
                result = await routes.get_result(fx.task.task_id)
            assert result.markdown == fx.sample.result.read_text()
        finally:
            await db.close()


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\r", "\u2028", "\u2029", "\x85"])
async def test_edit_page_lines_follow_markdown(
    tmp_path: Path, api_client: AsyncClient, separator: str,
) -> None:
    fx = fixture_task(tmp_path)
    fx.task.results[0].page_keys = {preview_key(fx.photo.name)}
    url = f"/api/v1/tasks/{fx.task.task_id}/results"
    marker = f"<!-- page: {fx.photo.name} -->"
    source = separator.join(("第一段", marker, "第二段")) + "\n"
    standalone = separator in {"\n", "\r\n", "\r"}
    pages = [fx.photo.name] if standalone else []
    expected = source.replace(marker + separator, "") if standalone else source
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        saved = await api_client.put(url + "/0", json={"markdown": source})
        assert saved.status_code == 200
        assert saved.json().get("page_names") == pages
        assert fx.sample.result.read_bytes() == expected.encode()
        current = (await api_client.get(url)).json()["results"][0]
        assert current["page_names"] == pages
        assert current["markdown"] == source


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("incomplete", [True, False])
async def test_edited_document_bytes_reach_every_consumer(
    tmp_path: Path, store: Store, owner: Principal, newline: str, *, incomplete: bool,
) -> None:
    """保留段内硬换行与空行，JSON、压缩包和暂存页证据均须对应成稿。"""
    fx = fixture_task(tmp_path)
    task, name = fx.task, fx.photo.name
    result, = task.results
    result.page_keys = {preview_key(name)}
    if incomplete:
        result.warnings.append(PipelineWarning("pii_entity_check_incomplete"))
    source = newline.join((
        f"<!-- page: {name} -->", "第一段  ", "第二行", "", "另一段", " \t", "尾段", "",
    ))
    assert await fx.manager.update_result_markdown(task.task_id, 0, source) is None
    body = fx.sample.result.read_bytes()
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        reply = await routes.get_result_json(task.task_id)
        zipped = await routes.download_task_result(task.task_id, formats="json")
    document = json.loads(bytes(reply.body))["document"]
    with zipfile.ZipFile(io.BytesIO(bytes(zipped.body))) as archive:
        assert archive.read("document.md") == body
        assert json.loads(archive.read("document.json"))["document"] == document
    assert document["markdown"].encode() == body
    first, second, third = document["blocks"][-3:]
    assert first["text"] == "第一段  " + newline + "第二行"
    assert second["text"] == "另一段"
    assert third["text"] == "尾段"
    assert third["geometry"]["page"] == name
    candidate = await fx.prepare(store, owner)
    unit, = candidate.units
    assert store.objects.read(candidate.attempt.holder, unit.body) == body
    assert unit.evidence["pages"] == [{
        "page": name, "precision": "candidate", "start": body.index("第一段".encode()),
        "end": len(body.rstrip(b"\r\n")),
    }]
    if not incomplete:
        assert [asset.name for asset in unit.assets] == [name]


async def test_edit_receipt_tracks_only_registered_pages(
    tmp_path: Path, api_client: AsyncClient,
) -> None:
    fx = fixture_task(tmp_path)
    fx.task.results[0].page_keys = {preview_key(fx.photo.name)}
    url = f"/api/v1/tasks/{fx.task.task_id}/results"
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        for pages in ([], [fx.photo.name], []):
            markdown = "".join(f"<!-- page: {p} -->\n" for p in pages)
            markdown += "\n<!-- page: demo.jpg -->\n\n说明\n"
            saved = await api_client.put(url + "/0", json={"markdown": markdown})
            assert saved.status_code == 200
            current = (await api_client.get(url)).json()["results"][0]
            assert current["page_names"] == pages
            assert saved.json().get("page_names") == pages
            assert "markdown" not in saved.json()
            assert current["markdown"] == markdown
            assert fx.photo.name not in fx.sample.result.read_text()


@pytest.mark.parametrize("aligned", [False, True])
async def test_legacy_edit_only_strips_verified_preview_markers(
    tmp_path: Path, *, aligned: bool,
) -> None:
    fx = fixture_task(tmp_path)
    result, = fx.task.results
    sidecar = result.output_path.with_name(".document.anchored.md")
    prior = sidecar.read_text()
    if not aligned:
        result.output_path.write_text(prior)
    result.markdown = prior
    edited = prior + "\n<!-- page: example.jpg -->\n追加\n"
    assert await fx.manager.update_result_markdown(fx.task.task_id, 0, edited) is None
    assert sidecar.read_text() == edited
    body = result.output_path.read_text()
    assert (fx.photo.name in body) is not aligned
    assert "<!-- page: example.jpg -->" in body


@pytest.mark.parametrize(
    "comment", ["", "<!-- 版本说明 -->", "<!-- page: example.jpg -->"],
)
async def test_legacy_edit_with_no_remaining_markers_keeps_exact_download(
    tmp_path: Path, comment: str,
) -> None:
    fx = fixture_task(tmp_path)
    result, = fx.task.results
    sidecar = result.output_path.with_name(".document.anchored.md")
    result.markdown = sidecar.read_text()
    edited = "\n\n" + comment + "\n\n改写的正文"
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        await routes.update_result_markdown(
            fx.task.task_id, 0, UpdateMarkdownRequest(markdown=edited),
        )
        assert (await routes.get_result(fx.task.task_id)).markdown == edited
        reply = await routes.download_task_result(fx.task.task_id, formats="json")
    with zipfile.ZipFile(io.BytesIO(bytes(reply.body))) as archive:
        assert archive.read("document.md").decode() == edited
        document = json.loads(archive.read("document.json"))["document"]
        assert document["markdown"] == edited
    assert sidecar.read_text() == result.output_path.read_text() == edited


async def test_edit_failure_preserves_published_pair(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    path = fx.sample.result
    sidecar = path.with_name(".document.anchored.md")
    sidecar.write_text("<!-- page: p1.jpg -->\n" + path.read_text())
    pair = path.read_bytes(), sidecar.read_bytes()
    storage = fx.manager.storage
    put = storage.put
    calls = 0

    async def fail_second(key: str, data: bytes | Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("合成第二份文件写入失败")
        await put(key, data)

    with patch.object(storage, "put", side_effect=fail_second):
        with pytest.raises(OSError, match="合成第二份文件写入失败"):
            await fx.manager.update_result_markdown(fx.task.task_id, 0, "新内容")
    assert (path.read_bytes(), sidecar.read_bytes()) == pair
    assert fx.task.results[0].markdown.encode() == pair[0]


@pytest.mark.parametrize("during", ["hydrate", "delete"])
async def test_deleted_task_is_never_republished(tmp_path: Path, during: str) -> None:
    fx = fixture_task(tmp_path)
    task = fx.task
    task_id = task.task_id
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
    entered, release = asyncio.Event(), asyncio.Event()
    try:
        await db.insert_task(task_id, "pending", task.image_dir, task.output_dir)
        await db.complete_task_with_results(task_id, "completed", [
            (str(fx.sample.result), "", ""),
        ])
        if during == "hydrate":
            original = manager.storage.get_bytes

            async def pause_read(key: str) -> bytes:
                content = await original(key)
                entered.set()
                await asyncio.wait_for(release.wait(), 10)
                return content

            with patch.object(manager.storage, "get_bytes", side_effect=pause_read):
                loading = asyncio.create_task(manager.load_persisted_tasks())
                await asyncio.wait_for(entered.wait(), 5)
                assert await manager.delete_task(task_id) == ""
                release.set()
                await loading
        else:
            assert await manager.load_persisted_tasks() == 1
            delete = db.delete_task

            async def pause_delete(key: str) -> bool:
                ok = await delete(key)
                entered.set()
                await asyncio.wait_for(release.wait(), 10)
                return ok

            with patch.object(db, "delete_task", side_effect=pause_delete):
                deleting = asyncio.create_task(manager.delete_task(task_id))
                await asyncio.wait_for(entered.wait(), 5)
                deleting.cancel()
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await deleting
        assert await db.get_task(task_id) is None
        assert manager.get_task(task_id) is None
        assert await manager.update_result_markdown(task_id, 0, "禁止复活")
        assert not fx.sample.result.exists()
    finally:
        release.set()
        await db.close()


@pytest.mark.parametrize("outcome", ["abort", "failed", "partial"])
async def test_published_quality_survives_restart(
    tmp_path: Path, outcome: str,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    root = fx.sample.result.parent
    task = manager.create_task(fx.task.image_dir, str(root))
    stale = root / "excluded" / ".quality_report.json"
    stale.parent.mkdir()
    stale.write_text('{"summary":{"total":1},"issues":[{"code":"previous"}]}')
    current = QualityReport(include_document_excerpts=False)
    await current.add(QualityIssue(
        code="current", stage="ocr", severity="error", message="本轮失败",
    ))

    async def process(**kwargs: object) -> list[PipelineResult]:
        if outcome == "abort":
            raise ValueError("处理前中止")
        await current.dump_to_file(root / ".quality_report.json")
        if outcome == "failed":
            raise ValueError("发布本轮报告后中止")
        return [
            PipelineResult(fx.sample.result, "ok"),
            PipelineResult(stale.parent / "document.md", "", doc_dir="excluded",
                           error="未能处理"),
        ]

    try:
        with patch.object(manager.pipeline, "process_tree", side_effect=process):
            await manager.run_task(task.task_id)
        assert task.status is TaskStatus.FAILED
        with patch.object(routes, "_get_manager", return_value=manager):
            before = await routes.get_task_quality_report(task.task_id)
        assert before["issues"] == (
            [] if outcome == "abort" else current.to_dict()["issues"]
        )
        restarted = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        assert await restarted.load_persisted_tasks() == 1
        with patch.object(routes, "_get_manager", return_value=restarted):
            assert await routes.get_task_quality_report(task.task_id) == before
    finally:
        await db.close()


@pytest.mark.parametrize("collision", [True, False])
async def test_cancel_before_registration_uses_only_own_record(
    tmp_path: Path, collision: bool,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    key = fx.task.task_id
    try:
        if collision:
            await db.insert_task(
                key, "completed", fx.task.image_dir, fx.task.output_dir,
            )
        with patch.object(manager, "_generate_task_id", return_value=key):
            task = manager.create_task(fx.task.image_dir)
        assert await manager.cancel_task(key) == ""
        assert task.registration is not None
        await task.registration
        stored = await db.get_task(key)
        assert stored is not None
        assert task.error == "用户取消"
        if collision:
            assert task.registration_failed
            assert stored.status == "completed"
            assert stored.error is None
        else:
            assert stored.status == "failed"
            assert stored.error == task.error == "用户取消"
    finally:
        await db.close()


async def test_registration_cancelled_after_commit_recognizes_own_row(
    tmp_path: Path,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
    try:
        committed = asyncio.Event()
        commit = db._get_db().commit

        async def pause_after_commit() -> None:
            await commit()
            committed.set()
            await asyncio.Future[None]()

        with patch.object(db._get_db(), "commit", side_effect=pause_after_commit):
            task = manager.create_task(fx.task.image_dir)
            assert task.registration is not None
            await asyncio.wait_for(committed.wait(), 5)
            task.registration.cancel()
            await asyncio.gather(task.registration, return_exceptions=True)
        assert await manager.cancel_task(task.task_id) == ""
        stored = await db.get_task(task.task_id)
        assert stored is not None
        assert stored.status == "failed"
        assert stored.error == "用户取消"
        assert not stored.output_claimed
        assert await manager.delete_task(task.task_id) == ""
        assert await db.get_task(task.task_id) is None
    finally:
        await db.close()


@pytest.mark.parametrize("action", ["read", "delete", "cancel"])
async def test_incomplete_registration_never_masks_existing_owner(
    tmp_path: Path, action: str,
) -> None:
    """尚未水合的任务与新建任务同 ID。暂停新登记，检查读取、删除与取消。"""
    fx = fixture_task(tmp_path)
    old = fx.task
    key = new_id()
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
    try:
        for year, task_id in enumerate((old.task_id, key), start=2024):
            await db.insert_task(task_id, "completed", old.image_dir, old.output_dir,
                                 created_at=f"{year}-01-01T00:00:00")
            await db.insert_results(task_id, [(str(fx.sample.result), "", "")])
        previous = await manager.get_task_async(old.task_id)
        assert previous is not None
        entered = asyncio.Event()

        async def blocked(*args: object, **kwargs: object) -> None:
            entered.set()
            await asyncio.Future[None]()

        with (
            patch.object(manager, "_generate_task_id", return_value=key),
            patch.object(db, "insert_task", side_effect=blocked),
        ):
            new = manager.create_task(old.image_dir)
            assert new.registration is not None
            try:
                await asyncio.wait_for(entered.wait(), 2)
                if action == "read":
                    with pytest.raises(OutputDirectoryBusyError):
                        async with manager.hold_delivery(previous):
                            pytest.fail("旧任务读到了同目录后继的正文")
                elif action == "delete":
                    assert await manager.delete_task(old.task_id) == ""
                    assert fx.sample.result.is_file()
            finally:
                new.registration.cancel()
                await asyncio.gather(new.registration, return_exceptions=True)
        if action == "cancel":
            assert await manager.cancel_task(key) == ""
            assert await manager.delete_task(key) == ""
        stored = await db.get_task(key)
        assert stored is not None
        assert stored.status == "completed"
        restarted = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        await restarted.load_persisted_tasks()
        with patch.object(routes, "_get_manager", return_value=restarted):
            assert (await routes.get_results(key)).results[0].markdown
    finally:
        await db.close()


async def test_cancel_while_publishing_records_final_report(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    task = manager.create_task(fx.task.image_dir, pii=PIIConfig(enable=False))
    original = quality_report._publish_report
    entered, release = Event(), Event()

    def paused(path: Path, data: str) -> None:
        entered.set()
        assert release.wait(10)
        original(path, data)

    try:
        with patch.object(quality_report, "_publish_report", side_effect=paused):
            running = asyncio.create_task(manager.run_task(task.task_id))
            manager.register_running_task(task.task_id, running)
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                cancelling = asyncio.create_task(manager.cancel_task(task.task_id))
                await asyncio.wait({cancelling}, timeout=0.1)
                assert running.cancelling()
            finally:
                release.set()
                await running
            assert await cancelling == ""
        assert task.published_reports == {".quality_report.json"}
        with patch.object(routes, "_get_manager", return_value=manager):
            before = await routes.get_task_quality_report(task.task_id)
            assert before["issues"]
        restarted = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        assert await restarted.load_persisted_tasks() == 1
        with patch.object(routes, "_get_manager", return_value=restarted):
            assert await routes.get_task_quality_report(task.task_id) == before
    finally:
        await db.close()


async def test_cancel_while_publishing_pending_holds_output(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    manager = TaskManager(_build_pipeline(), storage=fx.manager.storage)
    task = manager.create_task(fx.task.image_dir)
    original = quality_report._publish_report
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = Event()

    def paused(path: Path, data: str) -> None:
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        original(path, data)

    with patch.object(quality_report, "_publish_report", side_effect=paused):
        running = asyncio.create_task(manager.run_task(task.task_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            running.cancel()
            done, _ = await asyncio.wait({running}, timeout=0.2)
            assert not done
            with pytest.raises(OutputDirectoryBusyError):
                manager.create_task(task.image_dir, task.output_dir)
        finally:
            release.set()
            await running
        assert task.status is TaskStatus.FAILED
        assert manager.create_task(task.image_dir, task.output_dir)


@pytest.mark.parametrize("entry", ["index", "file", "quality", "layout"])
async def test_read_holds_output_until_bytes_are_acquired(
    tmp_path: Path, entry: str,
) -> None:
    fx = await code_task(tmp_path)
    manager, task = fx.manager, fx.task
    root = Path(task.output_dir)
    (root / ".quality_report.json").write_text('{"summary":{},"issues":[]}')
    storage = manager.storage
    read, exists = storage.get_bytes, storage.exists
    blocked: list[str] = []

    def reuse(key: str) -> None:
        with pytest.raises(OutputDirectoryBusyError):
            manager.create_task(task.image_dir, task.output_dir)
        blocked.append(key)

    async def read_during_reuse(key: str) -> bytes:
        reuse(key)
        return await read(key)

    async def probe_during_reuse(key: str) -> bool:
        reuse(key)
        return await exists(key)

    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(storage, "get_bytes", side_effect=read_during_reuse),
        patch.object(storage, "exists", side_effect=probe_during_reuse),
    ):
        if entry == "index":
            assert await routes.get_task_files_index(task.task_id)
        elif entry == "file":
            response = await routes.get_task_code_file(task.task_id, "src/m.py")
            assert response.body == (root / "files/src/m.py").read_bytes()
            assert blocked[-1].endswith("src/m.py")
        elif entry == "quality":
            await routes.get_task_quality_report(task.task_id)
        else:
            assert await routes.get_task_code_layout(task.task_id)
    assert blocked
    assert manager.create_task(task.image_dir, task.output_dir)


async def test_parallel_preview_snapshot_and_download_are_complete(
    tmp_path: Path, store: Store,
) -> None:
    fx = await code_task(tmp_path)
    task, manager = fx.task, fx.manager
    task.results.pop(0)
    root = manager._output_prefix(task.output_dir)
    leaves = {f"{root}/{r.doc_dir}" for r in task.results}
    with patch.object(routes, "_get_manager", return_value=manager):
        async with manager.hold_result_batch(task, root, leaves):
            results = await routes.get_results(task.task_id)
            assert not any(r.error for r in results.results)
            with pytest.raises(OutputDirectoryBusyError):
                manager.create_task(task.image_dir, task.output_dir)
        async with current_delivery(store, manager, fx.request()):
            reply = await routes.download_task_result(task.task_id)
            with zipfile.ZipFile(io.BytesIO(bytes(reply.body))) as archive:
                for result in task.results:
                    assert f"{result.doc_dir}/files/src/m.py" in archive.namelist()
            assert await manager.delete_task(task.task_id)
            assert await manager.update_result_markdown(task.task_id, 0, "edit")
        async with manager.hold_delivery(
            task, task.results[0].output_path.parent, write=True,
        ):
            with pytest.raises(ApiBusinessError) as busy:
                await routes.download_task_result(task.task_id)
            assert busy.value.status_code == 409


async def test_cancelled_read_waits_for_source_and_releases_claim(
    tmp_path: Path,
) -> None:
    fx = await code_task(tmp_path)
    manager, task = fx.manager, fx.task
    reading, release = asyncio.Event(), asyncio.Event()
    original = manager.storage.get_bytes

    async def delayed(key: str) -> bytes:
        if key.endswith("src/m.py"):
            reading.set()
            await asyncio.wait_for(release.wait(), 5)
        return await original(key)

    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(manager.storage, "get_bytes", side_effect=delayed),
    ):
        get = asyncio.create_task(routes.get_task_code_file(task.task_id, "src/m.py"))
        try:
            await asyncio.wait_for(reading.wait(), 5)
            get.cancel()
            await asyncio.sleep(0)
            with pytest.raises(OutputDirectoryBusyError):
                manager.create_task(task.image_dir, task.output_dir)
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await get
        assert manager.create_task(task.image_dir, task.output_dir)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("action", ["read", "delete"])
async def test_cancelled_registration_does_not_take_ownership_during_status_write(
    tmp_path: Path, nested: bool, action: str,
) -> None:
    """暂停未启动任务的取消落库。上个任务仍应可读，最后一次删除不能留下正文。"""
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    leaf = root / "a" if nested else root
    leaf.mkdir(exist_ok=True)
    document = leaf / "document.md"
    initial = fx.sample.result.read_bytes()
    if nested:
        document.write_bytes(initial)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        old = fx.task
        await db.insert_task(old.task_id, "pending", old.image_dir, str(root),
                             created_at=old.created_at.isoformat())
        await db.complete_task_with_results(old.task_id, "completed", [
            (str(document), "", "a" if nested else ""),
        ])
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        task = manager.get_task(old.task_id)
        assert task is not None
        new = manager.create_task(task.image_dir, str(leaf))
        assert new.registration is not None
        await new.registration
        writing, release = asyncio.Event(), asyncio.Event()
        update = db.update_status

        async def pause(
            task_id: str, status: str, error: str | None = None,
            *, published_reports: set[str] | None = None,
        ) -> None:
            writing.set()
            await asyncio.wait_for(release.wait(), 10)
            await update(task_id, status, error, published_reports=published_reports)

        with patch.object(db, "update_status", side_effect=pause):
            cancellation = asyncio.create_task(manager.cancel_task(new.task_id))
            try:
                await asyncio.wait_for(writing.wait(), 5)
                assert new.status == TaskStatus.FAILED
                assert not new.output_claimed
                if action == "read":
                    async with manager.hold_delivery(task, leaf):
                        assert document.read_bytes() == initial
                else:
                    assert await manager.delete_task(task.task_id) == ""
            finally:
                release.set()
                assert await cancellation == ""
        assert await manager.delete_task(new.task_id) == ""
        if action == "read":
            assert await manager.delete_task(task.task_id) == ""
        assert not await db.output_owners()
        assert not document.exists()
    finally:
        await db.close()


@pytest.mark.parametrize("action", ["edit", "probe", "delete"])
async def test_pending_writer_starts_before_other_operations(
    tmp_path: Path, action: str,
) -> None:
    fx = fixture_task(tmp_path)
    manager, old = fx.manager, fx.task
    new = manager.create_task(old.image_dir, old.output_dir)
    with patch.object(
        manager.pipeline, "process_tree", return_value=old.results,
    ) as run:
        attempt: Awaitable[object]
        if action == "probe":
            attempt = manager.recovery_modes(old)
        elif action == "delete":
            attempt = manager.delete_task(old.task_id)
        else:
            attempt = manager.update_result_markdown(old.task_id, 0, "stale")
        result, _ = await asyncio.gather(attempt, manager.run_task(new.task_id))
        assert new.status is TaskStatus.COMPLETED
        if action == "probe":
            assert result == (None, None)
        else:
            assert result
        run.assert_awaited_once()


@pytest.mark.parametrize("initial", [True, False, None])
async def test_default_privacy_survives_restart(
    tmp_path: Path, store: Store, owner: Principal, initial: bool | None,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        if initial is None:
            await db.insert_task(fx.task.task_id, "pending", fx.task.image_dir,
                                 fx.task.output_dir)
            await db.complete_task_with_results(fx.task.task_id, "completed", [
                (str(fx.sample.result), "", ""),
            ])
        else:
            manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
            manager.pipeline.config.pii.enable = initial
            manager.pipeline.config.pii.redact_person_name = False
            manager.pipeline.config.pii.redact_org_name = False
            task = manager.create_task(
                fx.task.image_dir,
                ppt=PowerPointRestoreConfig(enable=True, rectify=False),
            )
            manager.pipeline.config.pii.enable = not initial
            await manager.run_task(task.task_id)
            assert task.status is TaskStatus.COMPLETED
            fx.manager, fx.task = manager, task
            assert (await fx.prepare(store, owner)).decision.private_task == initial
        config = PipelineConfig()
        config.pii.enable = initial is False
        fx.manager = TaskManager(Pipeline(config), db=db, storage=fx.manager.storage)
        assert await fx.manager.load_persisted_tasks() == 1
        item = await fx.prepare(store, owner)
        private = initial is not False
        assert item.decision.private_task == private
        assert item.decision.policy.local_only == private
        assert ("ORIGINAL_RESTRICTED" in item.units[0].missing) == private
        assert bool(item.units[0].assets) != private
    finally:
        await db.close()


@pytest.mark.parametrize("nested", [False, True])
async def test_hydration_ignores_rolled_back_exclusions(
    tmp_path: Path, nested: bool,
) -> None:
    """历史加载恰好撞上归属变更。事务回滚后成功旧册不能从此读空。"""
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    old = fx.task
    root = fx.sample.result.parent
    leaf = root / "a" if nested else root
    leaf.mkdir(exist_ok=True)
    document = leaf / "document.md"
    if nested:
        document.write_bytes(fx.sample.result.read_bytes())
    try:
        await db.insert_task(old.task_id, "completed", old.image_dir, old.output_dir,
                             created_at=old.created_at.isoformat())
        await db.insert_results(old.task_id, [
            (str(document), "", "a" if nested else ""),
        ])
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        new = manager.create_task(old.image_dir, str(leaf))
        assert new.registration is not None
        await new.registration
        entered, release = asyncio.Event(), asyncio.Event()
        exclude = db._exclude_outputs

        async def pause(
            connection: object, superseded: tuple[str, ...],
            exclusions: tuple[tuple[str, str], ...],
        ) -> None:
            assert connection is db._get_db()
            await exclude(db._get_db(), superseded, exclusions)
            entered.set()
            await asyncio.wait_for(release.wait(), 5)

        with patch.object(db, "_exclude_outputs", side_effect=pause):
            running = asyncio.create_task(manager.run_task(new.task_id))
            await asyncio.wait_for(entered.wait(), 5)
            loading = asyncio.create_task(manager.load_persisted_tasks())
            try:
                await asyncio.wait({loading}, timeout=0.1)
                running.cancel()
            finally:
                release.set()
            await running
            assert await loading == 1
        assert not new.output_claimed
        stored = await db.get_task(old.task_id)
        assert stored is not None
        assert not stored.output_superseded
        assert not stored.excluded_outputs
        with patch.object(routes, "_get_manager", return_value=manager):
            assert (await routes.get_results(old.task_id)).results[0].markdown
    finally:
        await db.close()


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("phase", ["lock", "exclude"])
async def test_cancel_before_claim_commit_keeps_previous_delivery(
    tmp_path: Path, private: bool, phase: str,
) -> None:
    """等任务库写锁或正在撤销旧归属时取消，旧成稿可用，删除后继也不得丢失。"""
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    old = fx.task
    try:
        await db.insert_task(old.task_id, "completed", old.image_dir, old.output_dir,
                             created_at=old.created_at.isoformat())
        await db.insert_results(old.task_id, [(str(fx.sample.result), "", "")])
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        new = manager.create_task(old.image_dir, old.output_dir,
                                  pii=PIIConfig(enable=private))
        assert new.registration is not None
        await new.registration
        entered, release = asyncio.Event(), asyncio.Event()
        method = "claim_output" if phase == "lock" else "_exclude_outputs"
        operation = getattr(db, method)

        async def pause(*args: object, **kwargs: object) -> None:
            if phase == "lock":
                await db._write_lock.acquire()
            entered.set()
            if phase == "exclude":
                await asyncio.wait_for(release.wait(), 5)
            await operation(*args, **kwargs)

        with (
            patch.object(db, method, side_effect=pause),
            patch.object(manager.pipeline, "process_tree") as run,
        ):
            bg = asyncio.create_task(manager.run_task(new.task_id))
            manager.register_running_task(new.task_id, bg)
            try:
                await asyncio.wait_for(entered.wait(), 5)
                cancel = asyncio.create_task(manager.cancel_task(new.task_id))
                await asyncio.wait({cancel}, timeout=0.05)
                assert bg.cancelling()
            finally:
                if phase == "lock" and entered.is_set():
                    db._write_lock.release()
                release.set()
            assert await asyncio.wait_for(cancel, 5) == ""
            run.assert_not_awaited()
        stored = await db.get_task(new.task_id)
        assert stored is not None
        assert stored.status == "failed"
        assert await manager.delete_task(new.task_id) == ""
        restarted = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        assert await restarted.load_persisted_tasks() == 1
        for current in (manager, restarted):
            with patch.object(routes, "_get_manager", return_value=current):
                assert (await routes.get_results(old.task_id)).results[0].markdown
        assert not stored.output_claimed
        assert not new.output_claimed
    finally:
        await db.close()


@pytest.mark.parametrize("private", [False, True])
async def test_cancel_during_owner_check_keeps_previous_claim(
    tmp_path: Path, private: bool,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        old = fx.task
        await db.insert_task(old.task_id, "completed", old.image_dir, old.output_dir,
                             created_at=old.created_at.isoformat())
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        manager.pipeline.config.pii.enable = private
        new = manager.create_task(old.image_dir, old.output_dir)
        checking, cancelled = asyncio.Event(), asyncio.Event()
        owners, update = db.output_owners, db.update_status

        async def wait_for_cancel(known: Collection[str]) -> list[OutputOwner]:
            checking.set()
            await asyncio.wait_for(cancelled.wait(), 5)
            return await owners(known)

        async def record(
            task_id: str, status: str, error: str | None = None,
            *, published_reports: set[str] | None = None,
        ) -> None:
            await update(task_id, status, error, published_reports=published_reports)
            if status == "failed":
                cancelled.set()

        with (
            patch.object(db, "output_owners", side_effect=wait_for_cancel),
            patch.object(db, "update_status", side_effect=record),
            patch.object(manager.pipeline, "process_tree") as run,
        ):
            bg = asyncio.create_task(manager.run_task(new.task_id))
            manager.register_running_task(new.task_id, bg)
            try:
                await asyncio.wait_for(checking.wait(), 5)
                assert await manager.cancel_task(new.task_id) == ""
            finally:
                cancelled.set()
                await bg
            run.assert_not_called()
        stored = await db.get_task(new.task_id)
        previous = await db.get_task(old.task_id)
        assert stored is not None
        assert stored.status == new.status.value == "failed"
        assert not stored.output_claimed
        assert not new.output_claimed
        assert previous is not None
        assert not previous.output_superseded
        with pytest.raises(RuntimeError):
            await db.claim_output(new.task_id, old.output_dir, (old.task_id,), ())
    finally:
        await db.close()


async def test_result_batch_checks_owners_once(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    fx.task.results.clear()
    for i in range(6):
        path = root / f"part{i}" / "document.md"
        path.parent.mkdir()
        path.write_text(path.parent.name)
        fx.task.results.append(PipelineResult(
            path, path.parent.name, doc_dir=path.parent.name,
        ))
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        await db.insert_task(
            new_id(), "completed", fx.task.image_dir, str(root / "part1"),
        )
        owners = db.output_owners

        async def during_read(known: Collection[str]) -> list[OutputOwner]:
            with pytest.raises(OutputDirectoryBusyError):
                fx.manager.create_task(fx.task.image_dir, str(root / "part0"))
            return await owners(known)

        with (
            patch.object(fx.manager, "_db", db),
            patch.object(db, "output_owners", side_effect=during_read) as query,
            patch.object(routes, "_get_manager", return_value=fx.manager),
        ):
            reply = await routes.get_results(fx.task.task_id)
            assert [i for i, item in enumerate(reply.results) if item.error] == [1]
            assert query.await_count == 1
            query.reset_mock()
            await routes.download_task_result(fx.task.task_id)
            assert query.await_count == 1
        assert fx.manager.create_task(fx.task.image_dir, str(root / "part0"))
    finally:
        await db.close()


@pytest.mark.parametrize("operation", ["edit", "report", "zip"])
async def test_recheck_registered_directory_after_owner_query(
    tmp_path: Path, operation: str,
) -> None:
    """等候数据库时别名改指，必须在动用原目录的文件前发现。"""
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    alias, other = root.with_name("latest"), root.with_name("other")
    other.mkdir()
    alias.symlink_to(root, target_is_directory=True)
    fx.task.output_dir = str(alias)
    before = fx.sample.result.read_bytes()
    db = TaskDatabase(str(tmp_path / "tasks.db"))
    await db.initialize()
    owners = db.output_owners

    async def rotate(known: Collection[str]) -> list[OutputOwner]:
        found = await owners(known)
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        return found

    try:
        with (
            patch.object(fx.manager, "_db", db),
            patch.object(db, "output_owners", side_effect=rotate),
            patch.object(routes, "_get_manager", return_value=fx.manager),
        ):
            task_id = fx.task.task_id
            if operation == "edit":
                assert await fx.manager.update_result_markdown(task_id, 0, "新稿")
            else:
                get = (routes.get_task_quality_report if operation == "report"
                       else routes.download_task_result)
                with pytest.raises(ApiBusinessError) as error:
                    await get(task_id)
                assert error.value.status_code == 409
            assert alias.resolve() == other
            assert fx.sample.result.read_bytes() == before
            assert not list(other.iterdir())
    finally:
        await db.close()


async def test_batch_reader_yields_to_registered_writer(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    task = fx.manager.create_task(fx.task.image_dir, fx.task.output_dir)
    prefix = fx.manager._output_prefix(fx.task.output_dir)
    with patch.object(
        fx.manager.pipeline, "process_tree", return_value=fx.task.results,
    ):
        with pytest.raises(OutputDirectoryBusyError):
            async with fx.manager.hold_result_batch(fx.task, prefix, {prefix}):
                pytest.fail("登记写者须优先")
        await fx.manager.run_task(task.task_id)
        assert task.status is TaskStatus.COMPLETED


@pytest.mark.parametrize("second", [".", "leaf", ".."])
async def test_first_pending_writer_has_priority(tmp_path: Path, second: str) -> None:
    fx = fixture_task(tmp_path)
    manager = fx.manager
    root = fx.sample.result.parent / "branch"
    accepted = manager.create_task(fx.task.image_dir, str(root))
    with pytest.raises(OutputDirectoryBusyError):
        manager.create_task(fx.task.image_dir, str(root / second))
    with patch.object(manager.pipeline, "process_tree", return_value=[]) as run:
        await manager.run_task(accepted.task_id)
        run.assert_awaited_once()
    assert accepted.status == TaskStatus.COMPLETED


@pytest.mark.parametrize("private", [False, True])
async def test_live_photo_report_before_canvas(
    tmp_path: Path, private: bool,
) -> None:
    """真实照片入口已发布核验状态，停在启动画布识别之前。"""
    fx = fixture_task(tmp_path)
    manager = TaskManager(_build_pipeline(), storage=fx.manager.storage)
    task = manager.create_task(fx.task.image_dir, pii=PIIConfig(enable=private))
    entered, release = asyncio.Event(), asyncio.Event()
    dump = QualityReport.dump_to_file

    async def pause(report: QualityReport, path: Path, **kwargs: bool) -> None:
        await dump(report, path, **kwargs)
        entered.set()
        await asyncio.wait_for(release.wait(), 10)

    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(QualityReport, "dump_to_file", pause),
        patch("docrestore.pipeline.canvas_ocr.validate_canvas_request",
              side_effect=ValueError("合成中断")),
    ):
        running = asyncio.create_task(manager.run_task(task.task_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert (await routes.get_task(task.task_id)).status == "processing"
            current = await routes.get_task_quality_report(task.task_id)
            summary = current["summary"]
            assert isinstance(summary, dict)
            assert summary["by_code"] == {"ppvl.audit_pending": 1}
        finally:
            release.set()
            await running
        assert task.status == TaskStatus.FAILED


async def test_only_running_owner_sees_current_quality(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    manager, old = fx.manager, fx.task
    root = fx.sample.result.parent
    previous = root / ".quality_report.json"
    previous.write_text('{"summary":{"total":1},"issues":[{"code":"old"}]}')
    leaf = root / "leaf" / previous.name
    report = QualityReport(include_document_excerpts=False)
    issue = QualityIssue(stage="ocr", code="ppvl.audit_pending",
                         severity="error", message="合成核验")
    await report.add(issue)
    await report.dump_to_file(leaf)
    stamp = leaf.stat().st_mtime_ns
    new = manager.create_task(old.image_dir, old.output_dir)
    entered, release = asyncio.Event(), asyncio.Event()
    publish, ready = asyncio.Event(), asyncio.Event()

    async def process(**kwargs: object) -> list[PipelineResult]:
        entered.set()
        await asyncio.wait_for(publish.wait(), 10)
        await report.dump_to_file(leaf)
        await report.dump_to_file(leaf)
        os.utime(leaf, ns=(stamp, stamp))
        ready.set()
        await asyncio.wait_for(release.wait(), 10)
        return []

    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(manager.pipeline, "process_tree", side_effect=process),
    ):
        running = asyncio.create_task(manager.run_task(new.task_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert new.output_claimed
            assert not (await routes.get_task_quality_report(new.task_id))["issues"]
            # 两轮核验可有完全相同的内容与文件时间，但必须能识别本轮原子替换。
            publish.set()
            await asyncio.wait_for(ready.wait(), 5)
            assert await routes.get_task_quality_report(new.task_id) == report.to_dict()
            os.utime(previous, ns=(stamp, stamp + 1_000_000_000))
            assert await routes.get_task_quality_report(new.task_id) == report.to_dict()
            with pytest.raises(ApiBusinessError) as denied:
                await routes.get_task_quality_report(old.task_id)
            assert denied.value.status_code == 409
            prefix = manager._output_prefix(new.output_dir)
            with pytest.raises(OutputDirectoryBusyError):
                async with manager.hold_result_batch(new, prefix, {prefix}):
                    pytest.fail("运行中不可读取普通结果")
        finally:
            publish.set()
            release.set()
            await running


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("restart", [False, True])
async def test_save_delivered_leaf_and_reopen(
    tmp_path: Path, api_client: AsyncClient, *, partial: bool, restart: bool,
) -> None:
    """详情可编辑的成功分册能独立保存，失败占位及其同名旧文件保持不变。"""
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "task.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    task = manager.create_task(fx.task.image_dir, fx.task.output_dir)
    root = f"/api/v1/tasks/{task.task_id}"
    leaves = []
    for name in ("left", "right"):
        path = fx.sample.result.parent / name / "document.md"
        path.parent.mkdir()
        path.write_text(name)
        leaves.append(PipelineResult(path, name, doc_dir=name))
    if partial:
        leaves[0].markdown = ""
        leaves[0].error = "failed"

    async def reopen() -> TaskManager:
        await db.close()
        await db.initialize()
        current = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        assert await current.load_persisted_tasks() == 1
        return current

    try:
        with patch.object(manager.pipeline, "process_tree", return_value=leaves):
            await manager.run_task(task.task_id)
        assert task.status == (TaskStatus.FAILED if partial else TaskStatus.COMPLETED)
        if restart:
            manager = await reopen()
        with patch.object(routes, "_get_manager", return_value=manager):
            before = (await api_client.get(root + "/results")).json()["results"]
            assert before[1]["markdown"] == "right"
            if partial:
                assert before[0]["error"]
                assert not before[0]["markdown"]
                bad = await api_client.put(root + "/results/0", json={"markdown": "no"})
                assert bad.status_code == 409
            saved = await api_client.put(
                root + "/results/1", json={"markdown": "edited"},
            )
            assert saved.status_code == 200, saved.text
        assert leaves[0].output_path.read_text() == "left"
        assert leaves[1].output_path.read_text() == "edited"
        for current in (manager, await reopen()):
            with patch.object(routes, "_get_manager", return_value=current):
                info = (await api_client.get(root)).json()
                assert info["status"] == task.status.value
                after = (await api_client.get(root + "/results")).json()["results"]
                assert after[1]["markdown"] == "edited"
                assert after[0] == before[0]
    finally:
        await db.close()


@pytest.mark.parametrize("route", ["results/0/result.json", "assets/a/document.md"])
async def test_leaf_readable_during_result_persistence(
    tmp_path: Path, api_client: AsyncClient, route: str,
) -> None:
    fx = fixture_task(tmp_path)
    manager = TaskManager(_build_pipeline(), storage=fx.manager.storage)
    new = manager.create_task(fx.task.image_dir, fx.task.output_dir)
    leaf = fx.sample.result.parent / "a" / "document.md"
    leaf.parent.mkdir()
    leaf.write_text("# book")
    result = PipelineResult(leaf, leaf.read_text(), doc_dir="a")
    entered, release = asyncio.Event(), asyncio.Event()

    async def persist(*args: object, **kwargs: object) -> None:
        entered.set()
        await asyncio.wait_for(release.wait(), 10)

    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(manager.pipeline, "process_tree", return_value=[result]),
        patch.object(manager, "_persist_results", side_effect=persist),
    ):
        running = asyncio.create_task(manager.run_task(new.task_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            root = f"/api/v1/tasks/{new.task_id}"
            assert (await api_client.get(root)).json()["status"] == "completed"
            assert (await api_client.get(root + "/results")).status_code == 200
            reply = await api_client.get(f"{root}/{route}")
            assert reply.status_code == 200, reply.text
            assert result.markdown in reply.text
        finally:
            release.set()
            await running


@pytest.mark.parametrize(("action", "case"), [
    ("create", "single"), ("retry", "multiple"), ("resume", "single"),
    ("retry", "photo"), ("create", "changed"), ("resume", "extra"),
])
async def test_legacy_pdf_guard_proves_pages_before_registering(
    tmp_path: Path, api_client: AsyncClient, action: str, case: str,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "input"
    root.mkdir()
    pipeline = _build_pipeline()
    pipeline.config.pdf.dpi = 72
    manager = TaskManager(pipeline, storage=fx.manager.storage)
    old = fx.task
    old.image_dir = str(root)
    old.status = TaskStatus.FAILED
    manager._tasks[old.task_id] = old
    multiple = case == "multiple"
    for n, name in enumerate(["a b.pdf", "a_b.pdf"] if multiple else ["a b.pdf"]):
        pdf = root / name
        make_pdf(pdf, [f"one {n}", f"two {n}"])
        stem = "a_b_2" if n else "a_b"
        leaf = root / stem if multiple else root
        render_pdf_to_dir(pdf, leaf, cfg=pipeline.config.pdf, name_prefix=f"{stem}_")
        marker = leaf / ".render_done.json"
        legacy = json.loads(marker.read_bytes())
        del legacy["pages"], legacy["previous_pages"], legacy["from_snapshot"]
        marker.write_text(json.dumps(legacy))
    if case == "photo":
        Image.new("RGB", (40, 30)).save(root / "a_b_page_0002.png")
    elif case == "changed":
        make_pdf(root / "a b.pdf", ["replacement"])
    elif case == "extra":
        Image.new("RGB", (40, 30)).save(root / "extra.png")
    saved = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(manager, "run_task", return_value=None),
    ):
        if action == "create":
            reply = await api_client.post(
                "/api/v1/tasks", json={"image_dir": str(root)},
            )
        else:
            reply = await api_client.post(f"/api/v1/tasks/{old.task_id}/{action}")
        assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == saved
        if case in ("photo", "changed", "extra"):
            assert reply.status_code == 400
            assert list(manager._tasks) == [old.task_id]
            return
        assert reply.status_code == 200, reply.text
        new = manager.get_task(reply.json()["task_id"])
        assert new is not None
    await manager.run_task(new.task_id)
    assert new.status is TaskStatus.COMPLETED
    assert len(new.results) == (2 if multiple else 1)
    assert all(r.markdown.count("<!-- page:") == 2 for r in new.results)
    assert all(p.read_bytes() == content for p, content in saved.items()
               if p.suffix == ".png")


@pytest.mark.parametrize("action", ["retry", "resume"])
async def test_recovery_rechecks_changed_input_kind(
    tmp_path: Path, api_client: AsyncClient, action: str,
) -> None:
    fx = fixture_task(tmp_path)
    fx.task.status = TaskStatus.FAILED
    make_pdf(fx.photo.parent / "another.pdf", ["synthetic"])
    with (
        patch.object(routes, "_get_manager", return_value=fx.manager),
        patch.object(fx.manager, "run_task", return_value=None),
    ):
        create = await api_client.post(
            "/api/v1/tasks", json={"image_dir": fx.task.image_dir},
        )
        assert create.status_code == 400
        reply = await api_client.post(f"/api/v1/tasks/{fx.task.task_id}/{action}")
        assert reply.status_code == create.status_code
        assert reply.json() == create.json()
        assert list(fx.manager._tasks) == [fx.task.task_id]


@pytest.mark.parametrize("action", ["retry", "resume"])
async def test_recovery_does_not_guess_mode_on_ownership_read_error(
    tmp_path: Path, api_client: AsyncClient, action: str,
) -> None:
    fx = fixture_task(tmp_path)
    old = fx.task
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    try:
        (fx.sample.result.parent / "files-index.json").write_text("[]")
        await db.insert_task(old.task_id, "failed", old.image_dir, old.output_dir)
        await manager.load_persisted_tasks()
        with (
            patch.object(routes, "_get_manager", return_value=manager),
            patch.object(db, "output_owners", side_effect=sqlite3.OperationalError()),
            patch.object(manager, "run_task", return_value=None),
        ):
            reply = await api_client.post(f"/api/v1/tasks/{old.task_id}/{action}")
            assert reply.status_code == 503
            assert list(manager._tasks) == [old.task_id]
            assert not manager._resuming_output_prefixes
    finally:
        await manager.shutdown()
        await db.close()


@pytest.mark.parametrize("action", ["resume", "retry"])
@pytest.mark.parametrize("mode", ["code", "ppt"])
@pytest.mark.parametrize("artifact", [True, False])
async def test_recovery_excludes_conflicting_service_default(
    tmp_path: Path, api_client: AsyncClient, mode: str, action: str, artifact: bool,
) -> None:
    fx = fixture_task(tmp_path)
    manager = TaskManager(_build_pipeline(), storage=fx.manager.storage)
    manager.pipeline.config.code.enable = mode == "ppt"
    manager.pipeline.config.ppt.enable = mode == "code"
    old = Task(
        fx.task.task_id, TaskStatus.FAILED, fx.task.image_dir, fx.task.output_dir,
        pii=fx.task.pii,
    )
    if artifact:
        if mode == "code":
            (fx.sample.result.parent / "files-index.json").write_text("[]")
        else:
            (fx.sample.result.parent / ".rectified").mkdir()
    elif mode == "code":
        old.code = CodeRestoreConfig(enable=True)
    else:
        old.ppt = PowerPointRestoreConfig(enable=True)
    manager._tasks[old.task_id] = old
    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(manager, "run_task", return_value=None),
    ):
        reply = await api_client.post(f"/api/v1/tasks/{old.task_id}/{action}")
        assert reply.status_code == 200, reply.text
        new = manager.get_task(reply.json()["task_id"])
        assert new is not None
        assert bool(new.code and new.code.enable) == (mode == "code")
        assert bool(new.ppt and new.ppt.enable) == (mode == "ppt")


@pytest.mark.parametrize("action", ["resume", "retry"])
@pytest.mark.parametrize("mode", ["doc", "ppt", "explicit"])
async def test_registered_modes_outrank_stale_artifacts(
    tmp_path: Path, mode: str, action: str,
) -> None:
    fx = fixture_task(tmp_path)
    manager = TaskManager(_build_pipeline(), storage=fx.manager.storage)
    (fx.sample.result.parent / "files-index.json").write_text("[]")
    ppt = PowerPointRestoreConfig(enable=True, rectify=False) if mode != "doc" else None
    task = manager.create_task(
        fx.task.image_dir, fx.task.output_dir, ppt=ppt,
        code=CodeRestoreConfig(enable=False) if mode == "explicit" else None,
    )
    with patch.object(manager.pipeline, "process_tree", side_effect=ValueError("中断")):
        await manager.run_task(task.task_id)
    recovery = manager.resume_task if action == "resume" else manager.retry_task
    retry = await recovery(task.task_id)
    assert isinstance(retry, Task)
    assert not (retry.code and retry.code.enable)
    assert retry.ppt == ppt


async def test_cancel_during_resume_keeps_exclusive_output(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    manager, task = fx.manager, fx.task
    task.status = TaskStatus.FAILED
    task.pii = PIIConfig(enable=False)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()

    def clear(path: Path) -> int:
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return 0

    with patch(
        "docrestore.pipeline.task_manager.clear_export_caches", side_effect=clear,
    ):
        resuming = asyncio.create_task(manager.resume_task(task.task_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            resuming.cancel()
            done, _ = await asyncio.wait({resuming}, timeout=0.2)
            assert not done
            with pytest.raises(OutputDirectoryBusyError):
                manager.create_task(task.image_dir, task.output_dir)
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await resuming
    assert manager.create_task(task.image_dir, task.output_dir)


async def test_shutdown_during_debug_write_keeps_failure_and_claim(
    tmp_path: Path,
) -> None:
    """开发入口写诊断期间关停，重启仍可查原失败，交还目录后不再写入。"""
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    manager.pipeline.config.debug = True
    task = manager.create_task(fx.task.image_dir, fx.task.output_dir)
    entered, release = asyncio.Event(), asyncio.Event()
    put = manager.storage.put

    async def put_debug(key: str, data: bytes | Path) -> None:
        if key.endswith("/debug/error.txt"):
            entered.set()
            await asyncio.wait_for(release.wait(), 5)
        await put(key, data)

    try:
        with (
            patch.object(
                manager.pipeline, "process_tree", side_effect=ValueError("合成异常"),
            ),
            patch.object(manager.storage, "put", side_effect=put_debug),
        ):
            running = asyncio.create_task(manager.run_task(task.task_id))
            manager.register_running_task(task.task_id, running)
            await asyncio.wait_for(entered.wait(), 5)
            closing = asyncio.create_task(manager.shutdown())
            try:
                await asyncio.wait({closing}, timeout=0.1)
                with pytest.raises(OutputDirectoryBusyError):
                    manager.create_task(task.image_dir, task.output_dir)
            finally:
                release.set()
                await closing
        debug = Path(task.output_dir) / "debug/error.txt"
        assert "ValueError: 合成异常" in debug.read_text("utf-8")
        saved = await db.get_task(task.task_id)
        assert saved is not None
        assert saved.status == "failed"
        assert saved.error == task.error
    finally:
        await db.close()


@pytest.mark.parametrize("registration", [True, False])
async def test_disconnected_cancel_persists_and_notifies(
    tmp_path: Path, registration: bool,
) -> None:
    """取消已生效，调用方在登记或更新被阻塞时离开，终态仍应可重读。"""
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        task = manager.create_task(fx.task.image_dir)
        assert task.registration is not None
        if not registration:
            await task.registration
        queue = await manager.subscribe_progress(task.task_id)
        assert queue is not None
        with patch.object(routes, "_get_manager", return_value=manager):
            async with db._write_lock:
                await asyncio.sleep(0)
                assert task.registration.done() != registration
                call = asyncio.create_task(routes.cancel_task(task.task_id))
                await asyncio.wait({call}, timeout=0.05)
                assert task.status is TaskStatus.FAILED
                call.cancel("client gone")
                await asyncio.sleep(0)
            with pytest.raises(asyncio.CancelledError, match="client gone"):
                await call
        await task.registration
        stored = await db.get_task(task.task_id)
        assert stored is not None
        assert stored.status == task.status.value == "failed"
        assert stored.error == task.error == "用户取消"
        assert task.progress is not None
        assert task.progress.stage == "failed"
        assert queue.get_nowait() is task.progress
        await manager.unsubscribe_progress(task.task_id, queue)
    finally:
        await db.close()


async def _terminal_snapshot(manager: TaskManager, task: Task) -> None:
    ws = AsyncMock(spec=WebSocket)
    with patch.object(routes, "_get_manager", return_value=manager):
        await asyncio.wait_for(routes.ws_task_progress(task.task_id, ws), 2)
    ws.send_json.assert_awaited_once()
    assert ws.send_json.await_args.args[0]["stage"] == task.status.value
    ws.close.assert_awaited_once()


@pytest.mark.parametrize("partial", [False, True])
async def test_shutdown_during_delivery_keeps_published_results(
    tmp_path: Path, partial: bool,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db, storage=fx.manager.storage)
    task = manager.create_task(fx.task.image_dir, fx.task.output_dir)
    queue = await manager.subscribe_progress(task.task_id)
    assert queue is not None
    results = list(fx.task.results)
    if partial:
        results.append(PipelineResult(fx.sample.result, "", doc_dir="bad", error="bad"))
    entered, release = asyncio.Event(), asyncio.Event()
    complete = db.complete_task_with_results

    async def persist(
        task_id: str, status: str, results: list[tuple[str, str, str, str, str]],
        error: str | None = None, *, published_reports: set[str] | None = None,
    ) -> None:
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        await complete(
            task_id, status, results, error, published_reports=published_reports,
        )

    try:
        with (
            patch.object(manager.pipeline, "process_tree", return_value=results),
            patch.object(db, "complete_task_with_results", side_effect=persist),
        ):
            running = asyncio.create_task(manager.run_task(task.task_id))
            manager.register_running_task(task.task_id, running)
            await asyncio.wait_for(entered.wait(), 5)
            closing = asyncio.create_task(manager.shutdown())
            try:
                await asyncio.wait({closing}, timeout=0.1)
            finally:
                release.set()
                await closing
        await db.close()
        await db.initialize()
        restarted = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        assert await restarted.load_persisted_tasks() == 1
        saved = restarted.get_task(task.task_id)
        assert saved is not None
        assert saved.status == task.status
        assert len(saved.results) == len(results)
        await _terminal_snapshot(restarted, saved)
        assert queue.get_nowait().stage == task.status.value
        await manager.unsubscribe_progress(task.task_id, queue)
    finally:
        await db.close()


@pytest.mark.parametrize("partial", [False, True])
async def test_published_results_readable_during_persistence(
    tmp_path: Path, partial: bool,
) -> None:
    fx = fixture_task(tmp_path)
    manager, old = fx.manager, fx.task
    new = manager.create_task(old.image_dir, old.output_dir)
    results = list(old.results)
    if partial:
        results.append(PipelineResult(fx.sample.result, "", doc_dir="bad", error="bad"))
    entered, release = asyncio.Event(), asyncio.Event()

    async def persist(*args: object, **kwargs: object) -> None:
        entered.set()
        await asyncio.wait_for(release.wait(), 10)

    with (
        patch.object(routes, "_get_manager", return_value=manager),
        patch.object(manager.pipeline, "process_tree", return_value=results),
        patch.object(manager, "_persist_results", side_effect=persist),
    ):
        running = asyncio.create_task(manager.run_task(new.task_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            status = await routes.get_task(new.task_id)
            assert status.status == ("failed" if partial else "completed")
            await _terminal_snapshot(manager, new)
            items = await routes.get_results(new.task_id)
            assert items.results[0].markdown == old.results[0].markdown
            assert await manager.delete_task(new.task_id)
            with pytest.raises(OutputDirectoryBusyError):
                manager.create_task(old.image_dir, old.output_dir)
        finally:
            release.set()
            await running


@pytest.mark.parametrize("code", [True, False])
async def test_unhydrated_retry_rechecks_ownership(tmp_path: Path, code: bool) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    if code:
        (root / "files-index.json").write_text("[]")
    else:
        folder = root / PowerPointRestoreConfig().rectify_debug_dir
        folder.mkdir()
        (folder / "page").touch()
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        task_id = fx.task.task_id
        await db.insert_task(task_id, "failed", fx.task.image_dir, str(root))
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        legacy = await manager.get_task_async(task_id)
        assert legacy is not None
        assert manager.get_task(task_id) is None
        retry = await manager.retry_task(task_id)
        assert isinstance(retry, Task)
        assert retry.registration is not None
        await retry.registration
        assert bool(retry.code and retry.code.enable) == code
        assert bool(retry.ppt and retry.ppt.enable) != code
        await db.delete_task(task_id)
        assert await manager.recovery_modes(legacy) == (None, None)
    finally:
        await db.close()


async def test_pending_in_memory_task_cannot_read_owner_report(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    report = fx.sample.result.parent / ".quality_report.json"
    report.write_text('{"summary":{"total":1},"issues":[{"code":"previous"}]}')
    new = fx.manager.create_task(fx.task.image_dir, fx.task.output_dir)
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        with pytest.raises(ApiBusinessError) as denied:
            await routes.get_task_quality_report(new.task_id)
        assert denied.value.status_code == 409
        assert await fx.manager.cancel_task(new.task_id) == ""
        assert not new.output_claimed
        assert await fx.manager.delete_task(new.task_id) == ""
        old = await routes.get_task_quality_report(fx.task.task_id)
        assert old["issues"] == [{"code": "previous"}]


@pytest.mark.parametrize("action", ["preview", "crop", "index", "code", "quality"])
async def test_old_task_cannot_use_new_files(tmp_path: Path, action: str) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    leaf = root / ("files" if action in {"index", "code"} else "leaf")
    leaf.mkdir()
    result = leaf / "document.md"
    result.write_text(fx.sample.query)
    task = fx.task
    task.results = [PipelineResult(result, fx.sample.query, doc_dir=leaf.name)]
    newer = fx.manager.create_task(task.image_dir, str(leaf))
    newer.status = TaskStatus.COMPLETED
    newer.output_claimed = True
    newer.results = [PipelineResult(result, fx.sample.query)]
    (root / "files").mkdir(exist_ok=True)
    (root / "files" / "test.py").write_text("pass")
    (root / "files-index.json").write_text("[]")
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        if action == "preview":
            response = await routes.get_results(task.task_id)
            assert response.results[0].error
            assert not response.results[0].markdown
            return
        async def access() -> None:
            if action == "crop":
                await routes.crop_figure(task.task_id, CropFigureRequest(
                    doc_dir="leaf", source_filename=fx.photo.name,
                    box=CropBox(x0=0, y0=0, x1=8, y1=8),
                ))
            elif action == "quality":
                await routes.get_task_quality_report(task.task_id)
            elif action == "index":
                await routes.get_task_files_index(task.task_id)
            else:
                await routes.get_task_code_file(task.task_id, "test.py")
        with pytest.raises(ApiBusinessError) as err:
            await access()
        assert err.value.status_code == 409
        assert not (leaf / "images").exists()


@pytest.mark.parametrize("loaded", [False, True])
async def test_ambiguous_peer_cannot_take_over_output_cleanup(
    tmp_path: Path, loaded: bool,
) -> None:
    """旧别名暂时遮住另一任务时，不能丢失后者的回收责任。"""
    fx = fixture_task(tmp_path)
    original = fx.sample.result.parent
    alias, current = original.with_name("latest"), original.with_name("current")
    alias.symlink_to(original, target_is_directory=True)
    db = TaskDatabase(str(tmp_path / "legacy.db"))
    await db.initialize()
    try:
        await db.insert_task("old", "failed", fx.task.image_dir, str(alias))
        alias.unlink()
        current.mkdir()
        alias.symlink_to(current, target_is_directory=True)
        document = current / "document.md"
        document.write_text("新稿")
        await db.insert_task(
            "new", "completed", fx.task.image_dir, str(current),
            output_root=str(current),
        )
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        if loaded:
            assert await manager.load_persisted_tasks() == 2
        assert await manager.delete_task("new")
        assert await db.get_task("new")
        assert document.read_text() == "新稿"
        alias.unlink()
        alias.symlink_to(original, target_is_directory=True)
        assert await manager.delete_task("new") == ""
        assert not current.exists()
        assert not await db.get_task("new")
        assert await manager.delete_task("old")
        assert await db.get_task("old")
        assert fx.sample.result.is_file()
    finally:
        await db.close()


@pytest.mark.parametrize("location", ["direct", "alias", "missing"])
async def test_interrupted_legacy_output_needs_a_verified_cleanup_target(
    tmp_path: Path, location: str,
) -> None:
    """零分册旧记录不能证明别名原来的落点。直接目录已回收时仍可重启重试。"""
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    alias = root.with_name("historical")
    if location == "alias":
        alias.symlink_to(root, target_is_directory=True)
    path = root if location == "direct" else alias
    db = TaskDatabase(str(tmp_path / "legacy.db"))
    await db.initialize()

    def restart() -> TaskManager:
        return TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)

    try:
        await db.insert_task("old", "failed", fx.task.image_dir, str(path))
        manager = restart()
        if location != "direct":
            assert isinstance(await manager.resume_task("old"), str)
            assert await manager.delete_task("old")
            assert await db.get_task("old")
            assert fx.sample.result.is_file()
            return
        with patch.object(db, "delete_task", side_effect=sqlite3.OperationalError()):
            assert await manager.delete_task("old")
        assert not root.exists()
        await db.close()
        await db.initialize()
        row = await db.get_task("old")
        assert row is not None
        assert row.output_root == str(root)
        assert await restart().delete_task("old") == ""
        assert not await db.get_task("old")
    finally:
        await db.close()


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("loaded", [False, True])
@pytest.mark.parametrize("changed_before_load", [False, True])
async def test_legacy_output_path_must_match_delivery_before_reuse(
    tmp_path: Path, loaded: bool, changed_before_load: bool, failed: bool,
) -> None:
    """旧版未保存工作根，历史分册只能否决冲突，不能单独授权删除。"""
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    alias, other = root.with_name("alias"), root.with_name("another")
    alias.symlink_to(root, target_is_directory=True)
    for folder in (root, other):
        (folder / "a").mkdir(parents=True)
        (folder / "a/document.md").write_text(folder.name)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        await db.insert_task("old", "pending", fx.task.image_dir, str(alias))
        await db.complete_task_with_results("old", "failed", [
            (str(root / "a/document.md"), "旧稿", "a", "失败" if failed else ""),
        ])
        if changed_before_load:
            alias.unlink()
            alias.symlink_to(other, target_is_directory=True)
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        if loaded:
            assert await manager.load_persisted_tasks() == 1
        if not changed_before_load:
            alias.unlink()
            alias.symlink_to(other, target_is_directory=True)
        assert isinstance(await manager.resume_task("old"), str)
        assert await manager.delete_task("old")
        assert await db.get_task("old")
        assert (root / "a/document.md").read_text() == root.name
        alias.unlink()
        alias.symlink_to(root, target_is_directory=True)
        assert await manager.delete_task("old") == ""
        assert not root.exists()
        assert (other / "a/document.md").read_text() == other.name
    finally:
        await db.close()


@pytest.mark.parametrize("valid", [0, 1])
async def test_conflicting_legacy_roots_keep_verified_volume(
    tmp_path: Path, valid: int,
) -> None:
    """顺序不决定分册归属。允许操作可证实的分册，保留有冲突的整树记录。"""
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    good = root / "a/document.md"
    good.parent.mkdir()
    good.write_text("正文")
    wrong = root.with_name("other") / "b/document.md"
    rows = [(str(wrong), "乙", "b")]
    rows.insert(valid, (str(good), "甲", "a"))
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        await db.insert_task("old", "pending", fx.task.image_dir, str(root))
        await db.complete_task_with_results("old", "failed", rows)
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        task = manager.get_task("old")
        assert task is not None
        assert task.results[valid].markdown == "正文"
        assert task.results[1 - valid].error
        assert await manager.update_result_markdown("old", valid, "改写") is None
        assert isinstance(await manager.resume_task("old"), str)
        assert await manager.delete_task("old")
        assert good.read_text() == "改写"
    finally:
        await db.close()


@pytest.mark.parametrize("change", ["withdraw", "rotate"])
@pytest.mark.parametrize("new_first", [False, True])
async def test_reclaim_original_workspace_after_alias_change(
    tmp_path: Path, change: str, new_first: bool,
) -> None:
    """别名轮换前后的两批都按实际写入目录回收，中断任务没有成稿登记。"""
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    base = fx.sample.result.parent.parent
    first, second, alias = (base / name for name in ("first", "second", "latest"))
    alias.symlink_to(first, target_is_directory=True)

    def restart() -> TaskManager:
        return TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)

    async def process(*, output_dir: Path, **kwargs: object) -> list[PipelineResult]:
        path = output_dir / "document.md"
        path.write_text(output_dir.name)
        if change == "withdraw" and output_dir == first:
            raise OSError("模拟写入后中断")
        return [PipelineResult(path, output_dir.name)]

    try:
        manager = restart()
        with patch.object(manager.pipeline, "process_tree", side_effect=process):
            old = manager.create_task(fx.task.image_dir, str(alias))
            await manager.run_task(old.task_id)
            assert old.output_claimed
            assert bool(old.results) == (change == "rotate")
            alias.unlink()
            if change == "rotate":
                alias.symlink_to(second, target_is_directory=True)
            target = alias if change == "rotate" else second
            new = manager.create_task(fx.task.image_dir, str(target))
            await manager.run_task(new.task_id)
            assert new.status is TaskStatus.COMPLETED
        assert not old.output_superseded
        a, b = (new, old) if new_first else (old, new)
        manager = restart()
        if new_first:
            assert await manager.load_persisted_tasks() == 2
        assert await manager.delete_task(a.task_id) == ""
        remaining = first if new_first else second
        assert (remaining / "document.md").read_text() == remaining.name
        assert await restart().delete_task(b.task_id) == ""
        assert not await db.output_owners()
        assert not first.exists()
        assert not second.exists()
    finally:
        await db.close()


@pytest.mark.parametrize("phase", ["before_run", "before_commit", "resume"])
async def test_writer_cannot_follow_reassigned_alias(
    tmp_path: Path, phase: str,
) -> None:
    fx = fixture_task(tmp_path)
    base = fx.sample.result.parent.parent
    alias, target = base / "latest", base / "new"
    alias.symlink_to(fx.sample.result.parent, target_is_directory=True)
    target.mkdir()
    marker = target / "document.md"
    marker.write_text("另一批成稿")
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()

    def rotate() -> None:
        alias.unlink()
        alias.symlink_to(target, target_is_directory=True)

    async def check(*args: object) -> None:
        rotate()

    exclude = db._exclude_outputs

    async def before_commit(
        conn: aiosqlite.Connection, superseded: tuple[str, ...],
        nested: tuple[tuple[str, str], ...],
    ) -> None:
        await exclude(conn, superseded, nested)
        if phase == "before_commit":
            rotate()

    try:
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        task = manager.create_task(fx.task.image_dir, str(alias))
        if phase == "before_run":
            rotate()
        with (
            patch.object(db, "_exclude_outputs", side_effect=before_commit),
            patch.object(manager.pipeline, "process_tree", side_effect=OSError) as run,
        ):
            await manager.run_task(task.task_id)
        assert task.status is TaskStatus.FAILED
        if phase == "resume":
            run.assert_awaited_once()
            cache = fx.sample.result.parent / ".exports" / "copy"
            cache.parent.mkdir(exist_ok=True)
            cache.write_text("保留原缓存")
            assert isinstance(await manager.resume_task(task.task_id, check=check), str)
            assert cache.read_text() == "保留原缓存"
        else:
            run.assert_not_awaited()
            assert not task.output_claimed
        assert await manager.delete_task(task.task_id) == ""
        assert marker.read_text() == "另一批成稿"
    finally:
        await db.close()


@pytest.mark.parametrize("delete_parent", [False, True])
async def test_nested_delivery_ownership_survives_deletion(
    tmp_path: Path, store: Store, owner: Principal, delete_parent: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    leaf, sibling = [root / name / "document.md" for name in ("leaf", "leaf2")]
    for path in (leaf, sibling):
        path.parent.mkdir()
        path.write_text(path.parent.name)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    old, new = fx.task.task_id, new_id()
    try:
        await db.insert_task(old, "pending", fx.task.image_dir, str(root),
                             created_at="2026-01-01T00:00:00")
        await db.complete_task_with_results(old, "completed", [
            (str(path), "批次", path.parent.name) for path in (leaf, sibling)
        ])
        await db.insert_task(new, "pending", fx.task.image_dir, str(leaf.parent),
                             created_at="2026-01-02T00:00:00")
        await db.complete_task_with_results(new, "completed", [(str(leaf), "新稿", "")])
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 2
        fx.manager = manager
        with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
            await fx.prepare(store, owner)
        before = leaf.read_bytes()
        assert await manager.update_result_markdown(old, 0, "不得覆盖")
        assert leaf.read_bytes() == before
        assert (await fx.prepare(store, owner, 1)).units
        assert await manager.delete_task(old if delete_parent else new) == ""
        assert leaf.read_bytes() == before
        fx.manager = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        assert await fx.manager.load_persisted_tasks() == 1
        if not delete_parent:
            with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
                await fx.prepare(store, owner)
            assert await fx.manager.update_result_markdown(old, 0, "重启仍不可写")
            assert (await fx.prepare(store, owner, 1)).units
        else:
            assert await fx.manager.update_result_markdown(new, 0, "继续编辑") is None
        assert await fx.manager.delete_task(new if delete_parent else old) == ""
        assert not leaf.exists()
        assert not sibling.exists()
        assert not await db.output_owners()
    finally:
        await db.close()


async def test_nested_active_output_blocks_overlap_only(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    child = fx.manager.create_task(fx.task.image_dir, str(root / "leaf"))
    child.status = TaskStatus.COMPLETED
    child.output_claimed = True
    async with fx.manager.hold_delivery(child):
        with pytest.raises(OutputDirectoryBusyError):
            fx.manager.create_task(fx.task.image_dir, str(root))
        with pytest.raises(OutputDirectoryBusyError):
            fx.manager.create_task(fx.task.image_dir, str(root / "leaf" / "sub"))
        assert await fx.manager.delete_task(fx.task.task_id)
        assert fx.manager.create_task(fx.task.image_dir, str(root / "leaf2"))
        fx.task.status = TaskStatus.FAILED
        assert isinstance(await fx.manager.resume_task(fx.task.task_id), str)
    assert fx.sample.result.exists()


@pytest.mark.parametrize("operation", ["insert_task", "claim_output"])
async def test_claim_failure_never_starts_writer(
    tmp_path: Path, operation: str,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        initial = fx.sample.result.read_bytes()
        old = fx.task.task_id
        await db.insert_task(old, "completed", fx.task.image_dir, fx.task.output_dir,
                             created_at="2026-01-01T00:00:00")
        await db.insert_results(old, [(str(fx.sample.result), "", "")])
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        manager.pipeline.config.debug = True
        with (
            patch.object(db, operation, side_effect=sqlite3.OperationalError()),
            patch.object(manager.pipeline, "process_tree") as run,
        ):
            task = manager.create_task(fx.task.image_dir, fx.task.output_dir)
            await manager.run_task(task.task_id)
            assert task.status == TaskStatus.FAILED
            run.assert_not_awaited()
            assert fx.sample.result.read_bytes() == initial
            assert not (fx.sample.result.parent / "debug/error.txt").exists()
        if operation == "claim_output":
            manager = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        await manager.load_persisted_tasks()
        root = fx.sample.result.parent
        cache = root / ".exports" / "original.pdf"
        cache.parent.mkdir()
        cache.write_bytes(initial)
        (root / "files-index.json").write_text("[]")
        assert isinstance(await manager.resume_task(task.task_id), str)
        assert cache.read_bytes() == initial
        retry = await manager.retry_task(task.task_id)
        assert isinstance(retry, Task)
        assert retry.output_dir != task.output_dir
        if operation == "claim_output":
            assert retry.code == manager.pipeline.config.code
            assert retry.code is not None
            assert not retry.code.enable
        else:
            assert retry.code is None
        if retry.registration:
            await retry.registration
        with patch.object(routes, "_get_manager", return_value=manager):
            with pytest.raises(ApiBusinessError) as exc:
                await routes.crop_figure(task.task_id, CropFigureRequest(
                    source_filename=fx.photo.name, box=CropBox(x0=0, y0=0, x1=8, y1=8),
                ))
            assert exc.value.status_code == 409
            assert (await routes.get_results(old)).results[0].markdown
        assert await manager.delete_task(task.task_id) == ""
        assert fx.sample.result.read_bytes() == initial
        assert await manager.update_result_markdown(old, 0, "保留旧归属") is None
        assert fx.sample.result.read_text() == "保留旧归属"
    finally:
        await db.close()


async def test_failed_leaf_does_not_load_residual_markdown(tmp_path: Path) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    try:
        key = fx.task.task_id
        await db.insert_task(key, "pending", fx.task.image_dir, fx.task.output_dir)
        await db.complete_task_with_results(
            key, "failed", [(str(fx.sample.result), "", "", "转换失败")],
        )
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        with patch.object(routes, "_get_manager", return_value=manager):
            entry, = (await routes.get_results(key)).results
        assert entry.error == "转换失败"
        assert entry.markdown == ""
    finally:
        await db.close()


@pytest.mark.parametrize("failed", [True, False])
async def test_registration_precedes_output_writes(
    tmp_path: Path, store: Store, owner: Principal, failed: bool,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    old, path = fx.task.task_id, fx.sample.result
    initial = path.read_bytes()
    inserted, release = asyncio.Event(), asyncio.Event()
    insert = db.insert_task

    async def register(**kwargs: object) -> None:
        inserted.set()
        await release.wait()
        if failed:
            raise sqlite3.OperationalError("synthetic insert failure")
        assert kwargs["output_claimed"] is False
        assert kwargs["output_root"] == str(path.parent)
        await insert(str(kwargs["task_id"]), "pending", fx.task.image_dir,
                     fx.task.output_dir, created_at=str(kwargs["created_at"]),
                     output_claimed=False, output_root=str(kwargs["output_root"]))

    async def process(**kwargs: object) -> list[PipelineResult]:
        text = "后继任务正文"
        path.write_text(text)
        return [PipelineResult(path, text)]

    try:
        await insert(old, "pending", fx.task.image_dir, fx.task.output_dir,
                     created_at="2026-01-01T00:00:00")
        await db.complete_task_with_results(old, "completed", [(str(path), "", "")])
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        manager.pipeline.config.debug = True
        with (
            patch.object(db, "insert_task", side_effect=register),
            patch.object(manager.pipeline, "process_tree", side_effect=process) as run,
        ):
            task = manager.create_task(fx.task.image_dir, fx.task.output_dir)
            runner = asyncio.create_task(manager.run_task(task.task_id))
            try:
                await asyncio.wait_for(inserted.wait(), timeout=5)
                await asyncio.sleep(0)
            finally:
                release.set()
                await runner
            assert run.await_count == int(not failed)
        assert task.status is (TaskStatus.FAILED if failed else TaskStatus.COMPLETED)
        previous = await db.get_task(old)
        assert previous is not None
        assert previous.output_superseded is (not failed)
        fx.manager = TaskManager(manager.pipeline, db=db, storage=manager.storage)
        await fx.manager.load_persisted_tasks()
        if failed:
            assert path.read_bytes() == initial
            assert not (path.parent / "debug/error.txt").exists()
            assert (await fx.prepare(store, owner)).units
        else:
            assert path.read_bytes() != initial
            with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
                await fx.prepare(store, owner)
    finally:
        await db.close()


@pytest.mark.parametrize("delete_new", [True, False])
@pytest.mark.parametrize("loaded", [True, False])
async def test_shared_output_after_restart(
    tmp_path: Path, store: Store, owner: Principal, delete_new: bool, loaded: bool,
) -> None:
    fx = fixture_task(tmp_path)
    path = tmp_path / "history.db"
    db = TaskDatabase(str(path))
    await db.initialize()
    old, new = new_id(), new_id()
    deleted, remaining = (new, old) if delete_new else (old, new)
    try:
        for index, task_id in enumerate((old, new)):
            await db.insert_task(
                task_id, "pending", fx.task.image_dir, fx.task.output_dir,
                created_at=f"2026-01-01T12:00:00.00000{index}",
            )
            await db.complete_task_with_results(
                task_id, "completed", [(str(fx.sample.result), "合成成稿", "")],
            )
        manager = TaskManager(
            fx.manager.pipeline, db=db, storage=fx.manager.storage,
        )
        if loaded:
            assert await manager.load_persisted_tasks() == 2
            assert await manager.update_result_markdown(old, 0, "不应覆盖")
        assert await manager.delete_task(deleted) == ""
        assert fx.sample.result.exists()
    finally:
        await db.close()
    restored = TaskDatabase(str(path))
    await restored.initialize()
    try:
        manager = TaskManager(
            fx.manager.pipeline, db=restored, storage=fx.manager.storage,
        )
        task = await manager.get_task_async(remaining)
        assert task is not None
        assert task.output_superseded is delete_new
        assert await manager.load_persisted_tasks() == 1
        request = TaskInput(kind="task_result", task_id=remaining, result_index=0)
        attempt = Attempt(operation_id=new_id(), item_id=new_id())
        if delete_new:
            before = fx.sample.result.read_bytes()
            assert await manager.update_result_markdown(old, 0, "仍不应覆盖")
            assert fx.sample.result.read_bytes() == before
            with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
                await prepare_task(store, owner, manager, request, attempt)
        else:
            actual = await prepare_task(store, owner, manager, request, attempt)
            assert actual.units
    finally:
        await restored.close()


@pytest.mark.parametrize("successor", ["alias", "bad_status"])
async def test_unloaded_successor_still_owns_delivery(
    tmp_path: Path, store: Store, owner: Principal, successor: str,
) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    alias = root.with_name("alias")
    alias.symlink_to(root, target_is_directory=True)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    old, new = new_id(), new_id()
    try:
        for index, task_id in enumerate((old, new)):
            await db.insert_task(
                task_id, "pending", fx.task.image_dir, str(alias if index else root),
                created_at=f"2026-01-01T12:00:0{index}",
            )
            await db.complete_task_with_results(
                task_id, "completed", [(str(fx.sample.result), "合成成稿", "")],
            )
        if successor == "alias":
            # 当前进程从未加载旧任务，删除的后继用别名指向同一个输出目录。
            manager = TaskManager(
                fx.manager.pipeline, db=db, storage=fx.manager.storage,
            )
            assert await manager.delete_task(new) == ""
        else:
            # 损坏行会被装载器跳过，但不能因此把输出交给旧任务。
            conn = db._get_db()
            await conn.execute(
                "UPDATE tasks SET status='invalid' WHERE task_id=?", (new,),
            )
            await conn.commit()
        restarted = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        assert await restarted.load_persisted_tasks() == 1
        request = TaskInput(kind="task_result", task_id=old, result_index=0)
        attempt = Attempt(operation_id=new_id(), item_id=new_id())
        with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
            await prepare_task(store, owner, restarted, request, attempt)
        assert await restarted.update_result_markdown(old, 0, "不应再写")
    finally:
        await db.close()


async def test_lookup_failure_preserves_record_and_bytes(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    db = TaskDatabase(str(tmp_path / "history.db"))
    await db.initialize()
    task_id = fx.task.task_id
    try:
        await db.insert_task(
            task_id, "pending", fx.task.image_dir, fx.task.output_dir,
        )
        await db.complete_task_with_results(
            task_id, "completed", [(str(fx.sample.result), "合成成稿", "")],
        )
        manager = TaskManager(fx.manager.pipeline, db=db, storage=fx.manager.storage)
        assert await manager.load_persisted_tasks() == 1
        before = fx.sample.result.read_bytes()
        attempt = Attempt(operation_id=new_id(), item_id=new_id())
        with patch.object(db, "output_owners", side_effect=sqlite3.OperationalError()):
            with pytest.raises(LibraryError) as err:
                await prepare_task(store, owner, manager, fx.request(), attempt)
            assert err.value.code == "OUTPUT_OWNERSHIP_UNAVAILABLE"
            assert err.value.status == 503
            assert await manager.update_result_markdown(task_id, 0, "不应写")
            assert await manager.delete_task(task_id)
            assert await db.get_task(task_id) is not None
            assert manager.get_task(task_id) is not None
            assert fx.sample.result.read_bytes() == before
        saved = await prepare_task(store, owner, manager, fx.request(), attempt)
        assert saved.units
        assert await manager.delete_task(task_id) == ""
        assert await db.get_task(task_id) is None
        assert not fx.sample.result.exists()
    finally:
        await db.close()
