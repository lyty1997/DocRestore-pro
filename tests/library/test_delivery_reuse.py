# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""用真实任务库核对共享输出归属。新旧双方分别删除，并重新水合。"""

from __future__ import annotations

import asyncio
import io
import sqlite3
import zipfile
from collections.abc import Awaitable
from pathlib import Path
from unittest.mock import patch

import pytest

from docrestore.api import routes
from docrestore.api.errors import ApiBusinessError
from docrestore.api.schemas import CropBox, CropFigureRequest
from docrestore.library.candidate import Attempt
from docrestore.library.contracts import LibraryError, Principal, new_id
from docrestore.library.delivery import TaskInput, current_delivery, prepare_task
from docrestore.library.store import Store
from docrestore.models import PipelineResult
from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.config import PipelineConfig, PowerPointRestoreConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import (
    OutputDirectoryBusyError, Task, TaskManager, TaskStatus,
)
from tests.pipeline.test_pdf_ingest import _build_pipeline

from .code_support import code_task
from .task_support import fixture_task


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

        async def wait_for_cancel() -> list[tuple[str, str, str]]:
            checking.set()
            await asyncio.wait_for(cancelled.wait(), 5)
            return await owners()

        async def record(task_id: str, status: str, error: str | None = None) -> None:
            await update(task_id, status, error)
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

        async def during_read() -> list[tuple[str, str, str]]:
            with pytest.raises(OutputDirectoryBusyError):
                fx.manager.create_task(fx.task.image_dir, str(root / "part0"))
            return await owners()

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
        await insert(str(kwargs["task_id"]), "pending", fx.task.image_dir,
                     fx.task.output_dir, created_at=str(kwargs["created_at"]),
                     output_claimed=False)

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
