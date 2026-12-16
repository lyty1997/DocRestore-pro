# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#192 固定时钟、断连与重启、服务端查询、受限访问和已撤回交付。"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from docrestore.api.library import Workspace, workspace
from docrestore.library import code as code_reader
from docrestore.library import preparation
from docrestore.library.candidate import Candidate
from docrestore.library.cleanup import sweep
from docrestore.library.contracts import LibraryError, Principal, new_id
from docrestore.library.objects import LEASE_SECONDS, Objects
from docrestore.library.schema import connect
from docrestore.library.staging import DAY, Paste, publish_stage, reserve
from docrestore.library.store import Store
from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE

from .code_support import code_task
from .conftest import Clock
from .stage_support import assert_unadmitted, counts, pasted, prepare, wait_item
from .task_support import fixture_task

STAGES = "staged-documents/"


@pytest.mark.parametrize("exported", [False, True])
async def test_subsecond_expiry_is_not_rounded_up(
    desk: AsyncClient, clock: Clock, *, exported: bool,
) -> None:
    clock.now += 0.125
    item = await prepare(desk, pasted("即将到期", 1))
    path = STAGES + item["stage_id"]
    if exported:
        reply = await desk.post(
            path + "/exports", headers={"Idempotency-Key": new_id()},
        )
        assert reply.status_code == 200
    group = "exported" if exported else "pending"
    clock.now += DAY - 0.125
    preview = (await desk.get(path)).json()
    operation = (await desk.get("operations/" + item["operation_id"])).json()
    row, = (await desk.get(STAGES[:-1], params={"group": group})).json()["items"]
    for view in (row, operation, preview):
        assert view["state"] == group
        assert view["remaining_seconds"] == 0.125
    clock.now += 0.125
    assert (await desk.get(path)).status_code == 410


async def test_publication_and_ttl(
    store: Store, desk: AsyncClient, clock: Clock,
) -> None:
    body = new_id()
    signal, release = Event(), Event()

    def delayed(repo: Store, item: Candidate) -> str:
        signal.set()
        assert release.wait(10)
        return publish_stage(repo, item)

    key = new_id()
    with patch.object(preparation, "publish_stage", delayed):
        submission = asyncio.create_task(prepare(desk, pasted(body), key=key))
        try:
            assert await asyncio.to_thread(signal.wait, 10)
            listing = await desk.get(STAGES[:-1], params={"group": "preparing"})
            assert body not in listing.text
            pending, = listing.json()["items"]
            assert pending["state"] == "preparing"
            assert "stage_id" not in pending
            assert counts(store)["stages"] == 0
            clock.now += 37
        finally:
            release.set()
        item = await submission
    assert item["operation_id"] == pending["operation_id"]
    published = datetime.fromisoformat(item["published_at"]).timestamp()
    assert published == clock.now
    assert item["remaining_seconds"] == 30 * DAY
    assert not item["expiring"]
    assert item["units"][0]["text"] == body
    assert await prepare(desk, pasted(body), key=key) == item
    headers = {"Idempotency-Key": key}
    conflict = await desk.post(STAGES[:-1], json=pasted(new_id()), headers=headers)
    assert conflict.status_code == 409
    path = STAGES + item["stage_id"]
    original = path + "/assets/" + item["units"][0]["assets"][0]["ref"]["id"]
    assert (await desk.get(original)).content == body.encode()
    clock.now += 29 * DAY - 1
    assert not (await desk.get(path)).json()["expiring"]
    clock.now += 1
    assert (await desk.get(path)).json()["expiring"]
    for _ in range(2):
        response = await desk.post(path + "/exports", headers=headers)
        assert response.content == body.encode()
        assert response.headers["cache-control"] == "no-store"
    fresh = (await desk.get(path)).json()
    assert fresh["expires_at"] == item["expires_at"]
    assert fresh["state"] == "exported"
    assert fresh["state_version"] == item["state_version"] + 1
    assert counts(store)["receipts"] == 1
    assert_unadmitted(store)
    clock.now += DAY
    for response in (
        await desk.get(path), await desk.get(original),
        await desk.post(path + "/exports", headers=headers),
    ):
        assert response.status_code == 410
        assert response.json()["code"] == "STAGE_EXPIRED"
    assert not (await desk.get(STAGES[:-1] + "?group=exported")).json()["items"]
    result = await desk.get(STAGES[:-1], params={"group": "cleanup"})
    assert result.json()["items"][0]["state"] == "expired"
    sweep(store)
    assert not any(store.objects.usage().values())
    assert (await desk.get(path)).status_code == 410
    assert_unadmitted(store)


async def test_cleanup_failure(
    store: Store, desk: AsyncClient,
) -> None:
    body = new_id()
    item = await prepare(desk, pasted(body, 1))
    assert item["expiring"]
    path = STAGES + item["stage_id"]
    operation = "operations/" + item["operation_id"]
    headers = {"Idempotency-Key": new_id()}
    with patch.object(Objects, "_remove", side_effect=OSError(body)):
        result = await desk.delete(path, headers=headers)
        assert result.json()["state"] == "discarding"
        assert (await desk.get(path)).status_code == 409
        assert (await desk.post(path + "/exports")).status_code == 409
        assert counts(store)["refs"] == 0
        assert counts(store)["stage_units"] == 0
        assert store.objects.usage()["collecting"] == 1
        listing = await desk.get(STAGES[:-1], params={"group": "cleanup"})
        row, = listing.json()["items"]
        assert row == (await desk.get(operation)).json()
        assert set(row) == {"operation_id", "state", "reason", "retryable"}
        assert row["reason"] == "CLEANUP_FAILED"
        assert row["retryable"]
        assert body not in listing.text
        assert item["stage_id"] not in listing.text
    assert (await desk.post(operation + "/cleanup")).json()["state"] == "deleted"
    assert (await desk.delete(path, headers=headers)).json()["state"] == "deleted"
    assert not any(store.objects.usage().values())
    assert_unadmitted(store)


async def test_isolation_and_owner(
    store: Store, owner: Principal, library_app: FastAPI,
    desk: AsyncClient, clock: Clock,
) -> None:
    body = INCOMPLETE_ENTITY_NOTICE + "\n\n" + new_id()
    request = pasted(body, 1)
    request["name"] = new_id()
    item = await prepare(desk, request, "isolated")
    path = STAGES + item["stage_id"]
    assert item["units"] == [{"ordinal": 0, "text": body}]
    assert (await desk.post(path + "/exports")).status_code == 403
    result = await desk.get(STAGES[:-1], params={"group": "isolated"})
    assert str(request["name"]) not in result.text
    assert body not in result.text
    assert result.json()["items"][0]["expiring"]
    context = Workspace(store, replace(owner, local=False))
    library_app.dependency_overrides[workspace] = lambda: context
    assert (await desk.get(path)).status_code == 403
    for principal in (replace(owner, purpose="worker"),
                      replace(owner, purpose="read_only"),
                      replace(owner, library_id=new_id())):
        context = Workspace(store, principal)
        for group in ("isolated", "pending", "cleanup", "preparing", "exported"):
            listing = await desk.get(STAGES[:-1], params={"group": group})
            assert listing.status_code == 404
        assert (await desk.get(path)).status_code == 404
        assert (await desk.delete(path)).status_code == 404
        assert (await desk.get("operations/" + item["operation_id"])).status_code == 404
    context = Workspace(store, owner)
    clock.now += DAY
    assert (await desk.get(path)).status_code == 410
    sweep(store)
    assert_unadmitted(store)


@pytest.mark.parametrize("value", [0, -1, 0.5, False, None, "1", 3_652_059])
async def test_retention_invalid(
    desk: AsyncClient, store: Store, value: object,
) -> None:
    payload = pasted(new_id())
    payload["retention_days"] = value
    result = await desk.post(STAGES[:-1], json=payload)
    assert result.status_code == 422
    assert str(payload["body"]) not in result.text
    assert not counts(store)["operations"]
    assert not any(store.objects.usage().values())


async def test_restart_and_cursor(
    store: Store, desk: AsyncClient, owner: Principal, library_app: FastAPI,
    clock: Clock, tmp_path: Path,
) -> None:
    fx = fixture_task(tmp_path)
    a = await prepare(desk, pasted(new_id()))
    b = await prepare(desk, pasted(new_id()))
    content = new_id()
    clock.now += 1
    operation = reserve(store, owner, Paste.model_validate(pasted(content)), None)
    with connect(store.path) as db:
        descriptor = db.execute(
            "SELECT descriptor FROM operations WHERE id=?", (operation,)
        ).fetchone()[0]
        assert content not in descriptor
    store.close()
    clock.now += 19
    again = Store(store.settings, clock=clock)
    await again.start()
    library_app.dependency_overrides[workspace] = lambda: Workspace(again, owner)
    try:
        current = await desk.get("operations/" + operation)
        assert current.json()["state"] == "preparing"
        await again.preparations.start(fx.manager)
        c = await wait_item(desk, operation)
        result = await desk.get(STAGES + c["stage_id"])
        assert result.json()["units"][0]["text"] == content
        assert (await desk.get(STAGES + a["stage_id"])).json()["remaining_seconds"] == (
            a["remaining_seconds"] - 20
        )
        params = {"group": "pending", "limit": "1"}
        ids = []
        for _ in range(3):
            result = await desk.get(STAGES[:-1], params=params)
            item, = result.json()["items"]
            ids.append(item["stage_id"])
            if token := result.json()["next_cursor"]:
                params["cursor"] = token
                bad = await desk.get(STAGES[:-1], params={**params, "group": "cleanup"})
                assert bad.status_code == 409
        ordered = sorted([a, b], key=lambda s: s["operation_id"], reverse=True)
        assert ids == [c["stage_id"], *(old["stage_id"] for old in ordered)]
        assert_unadmitted(again)
    finally:
        await again.shutdown()


async def test_transient_failure_to_record_preparation_result(
    store: Store, desk: AsyncClient, owner: Principal,
) -> None:
    op = reserve(store, owner, Paste.model_validate(pasted(new_id())), None)
    with (
        patch.object(
            preparation, "read_text",
            side_effect=LibraryError("READING_LIMIT_EXCEEDED"),
        ),
        patch.object(preparation, "failure", side_effect=sqlite3.OperationalError()),
    ):
        store.preparations.enqueue(op, None)
        await store.preparations._active[op]
    assert (await desk.get("operations/" + op)).json()["state"] == "preparing"
    await store.preparations._scan_once()
    failed = (await desk.get("operations/" + op)).json()
    assert failed["state"] == "failed"
    assert failed["reason"] == "READING_LIMIT_EXCEEDED"
    assert not counts(store)["stages"]
    assert not any(store.objects.usage().values())


async def test_scanner_closes_orphan_at_lease_deadline(
    store: Store, desk: AsyncClient, owner: Principal, clock: Clock,
) -> None:
    op = reserve(store, owner, Paste.model_validate(pasted(new_id())), None)
    clock.now += LEASE_SECONDS - 1
    sweep(store)
    assert (await desk.get("operations/" + op)).json()["state"] == "preparing"
    clock.now += 1
    await store.preparations._scan_once()
    failed = (await desk.get("operations/" + op)).json()
    assert failed["state"] == "failed"
    assert failed["reason"] == "LEASE_EXPIRED"
    with connect(store.path) as db:
        assert db.execute("SELECT descriptor FROM operations").fetchone()[0] is None
    assert not any(store.objects.usage().values())


async def test_removal_scan_interruption_does_not_defer_stage_expiry(
    store: Store, desk: AsyncClient, clock: Clock,
) -> None:
    staged = await prepare(desk, pasted(new_id()))
    clock.now += 30 * DAY
    error = LibraryError("LIBRARY_HEAD_UNCERTAIN")
    with patch.object(preparation, "clean", side_effect=error):
        await store.preparations._scan_once()
    assert (await desk.get(STAGES + staged["stage_id"])).status_code == 410
    assert not any(store.objects.usage().values())


async def test_expired_operation_and_failure(
    store: Store, desk: AsyncClient, owner: Principal, clock: Clock,
) -> None:
    op = reserve(store, owner, Paste.model_validate(pasted(new_id())), None)
    clock.now += LEASE_SECONDS
    store.preparations.enqueue(op, None)
    failed = await wait_item(desk, op, "failed")
    assert failed["reason"] == "LEASE_EXPIRED"
    assert failed["retryable"]
    assert (await desk.delete("operations/" + op)).status_code == 204
    assert counts(store)["stages"] == 0
    assert not any(store.objects.usage().values())
    assert_unadmitted(store)


@pytest.mark.parametrize("kind", ["txt", "upload", "code"])
async def test_reading_limit_releases_unpublished_refs(
    desk: AsyncClient, library_app: FastAPI, tmp_path: Path, store: Store, kind: str,
) -> None:
    body = ("x" * 23 + "\n") * 30_000
    request: dict[str, object]
    if kind == "code":
        fx = await code_task(tmp_path)
        library_app.state.task_manager = fx.manager
        root = fx.sample.result.parent
        # 单个文件均在限额内，整份源码合计超限，包括手工编辑后失去行框的源码。
        index = root / "files-index.json"
        entry = json.loads(index.read_bytes())[0]
        paths = [entry["path"], "src/another.py"]
        index.write_text(json.dumps([{**entry, "path": path} for path in paths]))
        for path in paths:
            (root / "files" / path).write_text(body[:len(body) // 2])
        fx.task.results[0].warnings[0].params["files"] = len(paths)
        request = fx.request().model_dump()
    elif kind == "upload":
        upload = await desk.post(
            "staged-uploads", files={"file": ("note.txt", body.encode())},
        )
        request = {"kind": "upload", **upload.json()}
    else:
        request = {**pasted(body), "format": "txt"}
    with patch.object(code_reader, "_layouts", wraps=code_reader._layouts) as layout:
        failed = await prepare(desk, request, expected="failed")
    layout.assert_not_called()
    assert failed["reason"] == "READING_LIMIT_EXCEEDED"
    assert not failed["retryable"]
    assert not counts(store)["stages"]
    assert not any(store.objects.usage().values())
    assert_unadmitted(store)


async def test_uploaded_and_code(
    desk: AsyncClient, library_app: FastAPI, tmp_path: Path, store: Store,
) -> None:
    fx = await code_task(tmp_path)
    library_app.state.task_manager = fx.manager
    content = fx.sample.manual.read_bytes()
    upload = await desk.post(
        "staged-uploads", files={"file": (fx.sample.manual.name, content)},
    )
    request = {"kind": "upload", "batch_id": new_id(), **upload.json()}
    key = new_id()
    item = await prepare(desk, request, key=key)
    assert item["units"][0]["text"] == content.decode()
    assert counts(store)["uploads"] == 0
    # 即使回执已被认领，重发同一请求也只取回原操作。
    replay = await prepare(desk, request, key=key)
    assert replay["operation_id"] == item["operation_id"]
    assert counts(store)["stages"] == 1
    req = fx.request(2).model_dump()
    code = await prepare(desk, req)
    result = await desk.post(STAGES + code["stage_id"] + "/exports")
    with ZipFile(io.BytesIO(result.content)) as archive:
        path = "files/" + code["units"][0]["name"]
        assert archive.namelist() == [path]
        assert archive.read(path) == (fx.task.results[2].output_path.parent / path
                                      ).read_bytes()
    assert_unadmitted(store)


async def test_siblings_submitted_together(
    desk: AsyncClient, library_app: FastAPI, tmp_path: Path, store: Store,
) -> None:
    from docrestore.library.delivery import Delivery, Notice

    fx = await code_task(tmp_path)
    library_app.state.task_manager = fx.manager
    batch = new_id()
    entered, release = Event(), Event()
    original = Delivery.inspect_quality

    def paused(item: Delivery) -> list[Notice]:
        if item.request.result_index == 1:
            entered.set()
            assert release.wait(10)
        return original(item)

    async def start(index: int) -> str:
        body = {**fx.request(index).model_dump(), "ordinal": index, "batch_id": batch}
        return str((await desk.post(STAGES[:-1], json=body)).json()["operation_id"])

    with patch.object(Delivery, "inspect_quality", paused):
        first = await start(1)
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            second = await start(2)
            await asyncio.sleep(0.1)
        finally:
            release.set()
        one, two = await asyncio.gather(wait_item(desk, first), wait_item(desk, second))
    assert one["batch_id"] == two["batch_id"] == batch
    assert one["ordinal"] == 1
    assert two["ordinal"] == 2
    assert counts(store)["stages"] == 2


async def test_retry_after_restart_with_busy_file(
    store: Store, desk: AsyncClient, clock: Clock,
    owner: Principal, library_app: FastAPI,
) -> None:
    item = await prepare(desk, pasted(new_id()))
    url = STAGES + item["stage_id"]
    again = Store(store.settings, clock=clock)
    with patch.object(Objects, "_remove", side_effect=PermissionError()):
        assert (await desk.delete(url)).json()["state"] == "discarding"
        store.close()
        await again.start()
        library_app.dependency_overrides[workspace] = lambda: Workspace(again, owner)
        assert (await desk.get(url)).status_code == 409
        status = await desk.get("operations/" + item["operation_id"])
        assert status.json()["retryable"]
    try:
        cleanup = await desk.post("operations/" + item["operation_id"] + "/cleanup")
        assert cleanup.json()["state"] == "deleted"
        assert not any(again.objects.usage().values())
    finally:
        await again.shutdown()


async def test_expired_while_exporting(
    store: Store, desk: AsyncClient, clock: Clock,
) -> None:
    from docrestore.library.objects import Holder, Ref

    item = await prepare(desk, pasted(new_id(), 1))
    url = STAGES + item["stage_id"] + "/exports"
    read = store.objects.read

    def advance(holder: Holder, ref: Ref) -> bytes:
        output = read(holder, ref)
        clock.now += DAY
        return output

    with patch.object(store.objects, "read", advance):
        result = await desk.post(url)
    assert result.status_code == 410
    assert counts(store)["receipts"] == 0
    assert_unadmitted(store)
