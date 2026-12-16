# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#195 对账停读、逻辑记录、引用和文件。只操作本用例的临时实例。"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from starlette.types import Message, Receive, Scope, Send

from docrestore.api.library import Workspace, workspace
from docrestore.library import grants, jobs, removals, sources
from docrestore.library.contracts import LibraryError, Principal, new_id
from docrestore.library.journal import history
from docrestore.library.objects import Holder, Ref
from docrestore.library.schema import check_integrity, connect
from docrestore.library.store import Store

from .admit_support import Json, admit, approve, choice, read, submit, url
from .conftest import Clock
from .stage_support import counts, pasted, prepare


async def remove(
    desk: AsyncClient, saved: Json, key: str | None = None,
) -> Response:
    return await desk.delete(
        "sources/" + saved["source_id"],
        params={"expected_revision_id": saved["revision_id"]},
        headers={"Idempotency-Key": key or new_id()},
    )


async def hidden(desk: AsyncClient, saved: Json) -> None:
    assert (await desk.get("sources/" + saved["source_id"])).status_code == 404
    assert (await desk.get(url(saved) + "/blocks")).status_code == 404


@pytest.mark.parametrize("phase", ["saved", "building", "failed", "complete"])
async def test_delete_in_each_phase(
    store: Store, desk: AsyncClient, phase: str,
) -> None:
    marker = "marker-" + new_id()
    item = await prepare(desk, pasted(marker))
    admit_key = new_id()
    body = approve(choice(store, item))
    saved = await admit(desk, store, item, key=admit_key)
    assert (await read(desk, saved))["blocks"][0]["text"] == marker
    lease = None
    if phase != "saved":
        lease = jobs.claim(store, "fulltext")
        assert lease
        if phase != "building":
            jobs.finish(store, lease, succeeded=phase == "complete")
    key = new_id()
    result = await remove(desk, saved, key)
    assert result.status_code == 200, result.text
    view = result.json()
    assert view["state"] == "deleted"
    assert view["visibility_version"] == 3
    assert view["pending_objects"] == view["shared_objects"] == 0
    assert (await remove(desk, saved, key)).json() == view
    assert (await desk.get("operations/" + view["operation_id"])).json() == view
    assert (await submit(desk, item, body, admit_key)).json() == saved
    await hidden(desk, saved)
    assert not (await desk.get(f"libraries/{store.id}/entries")).json()["items"]
    if lease is not None:
        with pytest.raises(LibraryError, match="LEASE_REVOKED"):
            jobs.finish(store, lease, succeeded=True)
    assert jobs.claim(store, "suggestion") is None
    state = counts(store)
    for table in (
        "sources", "revisions", "blocks", "anchors", "artifacts", "memberships",
        "units", "objects", "refs", "jobs", "leases", "pending_objects", "grants",
    ):
        assert state[table] == 0, table
    assert state["restrictions"] == 1
    assert not any(store.objects.usage().values())
    with connect(store.path) as db:
        check_integrity(db)
        assert db.execute("PRAGMA secure_delete").fetchone()[0] == 1
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE sql LIKE '%VIRTUAL TABLE%'"
        ).fetchone()
    assert not store.path.with_name("library.db-wal").exists()
    assert not store.path.with_name("library.db-journal").exists()
    for root in store.settings.roots:
        for path in root.rglob("*"):
            if path.is_file():
                assert marker.encode() not in path.read_bytes()


async def test_all_versions_shared_bytes_and_cursor(
    store: Store, owner: Principal, desk: AsyncClient,
) -> None:
    item = await prepare(desk, pasted("共享资料\n\n还有一段"))
    ref = item["units"][0]["assets"][0]["ref"]
    first = await admit(desk, store, item)
    same = await prepare(desk, pasted(item["units"][0]["text"]))
    other = await admit(desk, store, same)
    second = await admit(desk, store, await prepare(desk, pasted("新修订")), first)
    key = new_id()
    rejected = await remove(desk, first, key)
    assert rejected.json()["code"] == "REVISION_CHANGED"
    assert history(store.settings, store.id)[0].sequence == 2
    cursor = (await read(desk, first, limit="1"))["next_cursor"]
    assert cursor
    source = second["source_id"]
    current = second["revision_id"]
    lease = jobs.claim(store, "suggestion")
    assert lease
    grant = grants.authorize(store, owner, source)
    stopped = removals.stop(store, owner, source, current, key)
    assert stopped["state"] == "stopped"
    assert counts(store)["revisions"] == 3
    assert counts(store)["grants"] == 0
    with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
        sources.info(store, grant, source)
    await hidden(desk, first)
    await hidden(desk, second)
    old_asset = url(first) + "/assets/" + ref["id"]
    assert (await desk.get(old_asset + "?role=original")).status_code == 404
    assert (await desk.get(url(first) + "/blocks?cursor=" + cursor)).status_code == 404
    assert (await remove(desk, other, key)).json()["code"] == "IDEMPOTENCY_CONFLICT"
    op = stopped["operation_id"]
    result = await desk.post(f"operations/{op}/cleanup")
    assert result.json()["state"] == "deleted"
    assert result.json()["shared_objects"] == 1
    assert counts(store)["revisions"] == 1
    assert counts(store)["objects"] == 1
    assert counts(store)["refs"] == 2
    assert store.objects.object_path(ref["sha256"]).exists()
    assert (await read(desk, other))["current"]
    assert (await desk.get(url(other) + "/assets/" + ref["id"] +
                           "?role=original")).status_code == 404
    assert (await remove(desk, other)).json()["shared_objects"] == 0
    assert not store.objects.object_path(ref["sha256"]).exists()


@pytest.mark.parametrize("layer", ["records", "files"])
async def test_incomplete_removal_and_retry(
    store: Store, desk: AsyncClient, layer: str,
) -> None:
    item = await prepare(desk, pasted("待清理-" + new_id()))
    saved = await admit(desk, store, item)
    target = store.objects.object_path(item["units"][0]["body"]["sha256"])
    failure = (
        patch.object(removals, "detach", side_effect=sqlite3.OperationalError)
        if layer == "records"
        else patch.object(store.objects, "_remove", side_effect=OSError)
    )
    key = new_id()
    with failure:
        response = await remove(desk, saved, key)
        assert response.status_code == 202, response.text
        view = response.json()
        assert view["state"] == ("stopped" if layer == "records" else "cleaning")
        assert view["reason"] == "CLEANUP_FAILED"
        assert target.exists()
        assert counts(store)["refs"] == (2 if layer == "records" else 0)
        assert counts(store)["pending_objects"] == (0 if layer == "records" else 1)
        await hidden(desk, saved)
        pending = await desk.get(f"libraries/{store.id}/removals")
        assert pending.json()["items"] == [view]
        assert item["units"][0]["text"] not in pending.text
    path = "operations/" + view["operation_id"] + "/cleanup"
    assert (await desk.post(path)).json()["state"] == "deleted"
    assert not (await desk.get(f"libraries/{store.id}/removals")).json()["items"]
    assert not target.exists()
    assert counts(store)["pending_objects"] == 0
    assert (await remove(desk, saved, key)).status_code == 200


async def test_grant_scope_withdrawal_and_expiry(
    store: Store, owner: Principal, desk: AsyncClient,
    library_app: FastAPI, clock: Clock,
) -> None:
    first = await admit(desk, store, await prepare(desk, pasted("仅限一项\n\n第二段")))
    second = await admit(desk, store, await prepare(desk, pasted("另一项")))
    source = first["source_id"]
    grant = grants.authorize(store, owner, source, seconds=2)
    library_app.dependency_overrides[workspace] = lambda: Workspace(store, grant)
    page = (await desk.get(f"libraries/{store.id}/entries")).json()
    assert [r["source_id"] for r in page["items"]] == [source]
    assert not (await read(desk, first))["units"][0]["assets"]
    await hidden(desk, second)
    assert (await remove(desk, first)).status_code == 404
    token = (await read(desk, first, limit="1"))["next_cursor"]
    with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
        sources.info(store, replace(grant, local=False), source)
    clock.now += 2
    await hidden(desk, first)
    grant = grants.authorize(store, owner, source)
    assert (await desk.get(url(first) + "/blocks?cursor=" + token)).status_code == 409
    assert (await read(desk, first))["current"]
    await grants.revoke(store, owner, grant)
    await hidden(desk, first)
    assert history(store.settings, store.id)[1][-1].change.kind == "revoke"
    library_app.dependency_overrides[workspace] = lambda: Workspace(store, owner)
    assert (await read(desk, first))["current"]
    assert (await read(desk, second))["current"]
    assert counts(store)["revisions"] == 2


async def test_database_commit_interrupted(
    store: Store, owner: Principal, desk: AsyncClient,
) -> None:
    saved = await admit(desk, store, await prepare(desk, pasted("依终点停读")))
    key = new_id()
    with patch.object(removals, "apply_limit", side_effect=sqlite3.OperationalError):
        failed = await remove(desk, saved, key)
        assert failed.status_code == 503
    assert history(store.settings, store.id)[0].sequence == 1
    assert counts(store)["restrictions"] == 0
    assert (await desk.get(url(saved) + "/blocks")).status_code == 503
    store.close()
    restarted = Store(store.settings)
    await restarted.start()
    try:
        with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
            sources.info(restarted, owner, saved["source_id"])
        assert jobs.claim(restarted, "suggestion") is None
        assert counts(restarted)["restrictions"] == 1
        status = await restarted.run(
            removals.delete, restarted, owner,
            saved["source_id"], saved["revision_id"], key,
        )
        assert status["state"] == "deleted"
        assert history(restarted.settings, restarted.id)[0].sequence == 1
    finally:
        await restarted.shutdown()

async def test_delete_cannot_overtake_response_body(
    store: Store, desk: AsyncClient, library_app: FastAPI,
) -> None:
    saved = await admit(desk, store, await prepare(desk, pasted("正在发送")))
    started = asyncio.Event()
    release = asyncio.Event()
    submitted = asyncio.Event()
    events: list[str] = []

    async def delayed(scope: Scope, receive: Receive, send: Send) -> None:
        async def watch(message: Message) -> None:
            if message["type"] == "http.response.body":
                started.set()
                await release.wait()
                await send(message)
                events.append("delivered")
            else:
                await send(message)

        await library_app(scope, receive, watch)

    async def delete_now() -> Response:
        submitted.set()
        reply = await remove(desk, saved)
        events.append("deleted")
        return reply

    async with (
        asyncio.timeout(10),
        AsyncClient(
            transport=ASGITransport(app=delayed), base_url=desk.base_url,
        ) as slow,
    ):
        reading = asyncio.create_task(slow.get(url(saved) + "/blocks"))
        await started.wait()
        try:
            assert store.delivery.locked()
            deleting = asyncio.create_task(delete_now())
            await submitted.wait()
            assert not deleting.done()
        finally:
            release.set()
        assert (await reading).status_code == 200
        assert (await deleting).status_code == 200
        assert events == ["delivered", "deleted"]
    await hidden(desk, saved)

async def test_stopped_owner_is_not_live_sharing(
    store: Store, owner: Principal, desk: AsyncClient,
) -> None:
    first = await admit(desk, store, await prepare(desk, pasted("同文都停读")))
    second = await admit(desk, store, await prepare(desk, pasted("同文都停读")))
    ops = [
        str(removals.stop(
            store, owner, saved["source_id"], saved["revision_id"], new_id(),
        )["operation_id"]) for saved in (first, second)
    ]
    # 第二份的逻辑记录尚未清理，其已撤销的引用不再是合法共享。
    result = removals.retry(store, owner, ops[0])
    assert result["state"] == "cleaning"
    assert result["pending_objects"] == 1
    assert result["shared_objects"] == 0
    assert store.objects.usage()["actual"] > 0
    assert removals.retry(store, owner, ops[1])["state"] == "deleted"
    removals.clean(store)
    assert (await desk.get("operations/" + ops[0])).json()["state"] == "deleted"
    assert not any(store.objects.usage().values())


async def test_reader_expires_during_body_read(
    store: Store, owner: Principal, desk: AsyncClient, clock: Clock,
) -> None:
    saved = await admit(desk, store, await prepare(desk, pasted("读取尚未完毕")))
    source = saved["source_id"]
    grant = grants.authorize(store, owner, source, seconds=2)
    original = store.objects.read

    def slow_read(holder: Holder, ref: Ref) -> bytes:
        data = original(holder, ref)
        clock.now += 2
        return data

    with (
        patch.object(store.objects, "read", slow_read),
        pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"),
    ):
        sources.blocks(store, grant, source, saved["revision_id"], None, None, 1)
    assert (await read(desk, saved))["current"]
