# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""用独立连接和事务中断点验证最终状态与独立记录。"""

from __future__ import annotations

import asyncio
import sqlite3
from threading import Event
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from docrestore.api.library import Workspace, workspace
from docrestore.library import admission, removals
from docrestore.library.contracts import LibraryError, Principal, new_id
from docrestore.library.decisions import record
from docrestore.library.grants import authorize
from docrestore.library.journal import history
from docrestore.library.schema import check_integrity, connect
from docrestore.library.selection import Approval
from docrestore.library.staging import DAY, retire
from docrestore.library.store import Store

from .admit_support import admit, approve, choice, read, stage_url, submit, url
from .conftest import Clock
from .stage_support import assert_unadmitted, counts, pasted, prepare


async def test_unconfirmed_stop_blocks_stage_access_until_reconciled(
    store: Store, desk: AsyncClient,
) -> None:
    """限制已持久化但主库事务未提交，所有交付和新登记须一起暂停。"""
    first = await admit(desk, store, await prepare(desk, pasted(new_id())))
    item = await prepare(desk, pasted(new_id()))
    target = stage_url(item)
    ref = item["units"][0]["assets"][0]["ref"]["id"]
    with patch.object(removals, "apply_limit", side_effect=sqlite3.OperationalError):
        denied = await desk.delete(
            "sources/" + first["source_id"],
            params={"expected_revision_id": first["revision_id"]},
            headers={"Idempotency-Key": new_id()},
        )
    assert denied.status_code == 503
    before = counts(store)
    results = {
        "source": await desk.get(url(first) + "/blocks"),
        "list": await desk.get("staged-documents?group=pending"),
        "info": await desk.get("operations/" + item["operation_id"]),
        "preview": await desk.get(target),
        "original": await desk.get(target + "/assets/" + ref),
        "export": await desk.post(target + "/exports"),
        "discard": await desk.delete(target),
        "upload": await desk.post(
            "staged-uploads", files={"file": ("demo.txt", new_id().encode())},
        ),
        "paste": await desk.post("staged-documents", json=pasted(new_id())),
    }
    assert {k: r.status_code for k, r in results.items()} == dict.fromkeys(results, 503)
    assert {r.json()["code"] for r in results.values()} == {"LIBRARY_HEAD_UNCERTAIN"}
    assert counts(store) == before
    store.reconcile()
    assert (await desk.get(url(first) + "/blocks")).status_code == 404
    assert (await desk.get(target)).json() == item


async def test_locked_until_expiry(
    store: Store, desk: AsyncClient, clock: Clock,
) -> None:
    item = await prepare(desk, pasted("锁前有效", 1))
    clock.now += DAY - 1
    body = approve(choice(store, item))
    started = Event()
    steps: list[str] = []

    def trace(sql: str) -> None:
        if sql == "BEGIN IMMEDIATE":
            steps.append("第二连接尝试取得写锁")
            started.set()

    original = sqlite3.connect

    def open_traced(
        path: str, *, uri: bool, isolation_level: None, timeout: int,
    ) -> sqlite3.Connection:
        db = original(path, uri=uri, isolation_level=isolation_level, timeout=timeout)
        db.set_trace_callback(trace)
        return db

    with connect(store.path, write=True), patch("sqlite3.connect", open_traced):
        steps.append("第一连接已持有写锁")
        pending = asyncio.create_task(submit(desk, item, body))
        assert await asyncio.to_thread(started.wait, 5)
        assert not pending.done()
        clock.now += 1
        steps.append("第一连接在到期时提交")
    refused = await pending
    steps.append(refused.json()["code"])
    assert steps == [
        "第一连接已持有写锁", "第二连接尝试取得写锁", "第一连接在到期时提交",
        "STAGE_EXPIRED",
    ]
    assert refused.status_code == 410
    assert_unadmitted(store)
    assert counts(store)["receipts"] == 0


async def test_expired_at_final_update(
    store: Store, desk: AsyncClient, clock: Clock,
) -> None:
    item = await prepare(desk, pasted("落库后时间又推进", 1))
    body = approve(choice(store, item))
    before = counts(store)

    def expire(db: sqlite3.Connection, stage: str, outcome: str, now: float) -> None:
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 1
        retire(db, stage, outcome, now)

    def tick(
        db: sqlite3.Connection, owner: str, operation: str, key: str,
        fingerprint: str, stage: str, result: dict[str, object],
    ) -> None:
        record(db, owner, operation, key, fingerprint, stage, result)
        clock.now += DAY

    with (
        patch.object(admission, "record", tick),
        patch.object(admission, "retire", expire),
    ):
        response = await submit(desk, item, body)
    assert response.status_code == 410
    assert counts(store) == before


@pytest.mark.parametrize("discard", [True, False])
async def test_competing_decisions(
    store: Store, desk: AsyncClient, discard: bool,
) -> None:
    item = await prepare(desk, pasted("录入或丢弃"))
    body = approve(choice(store, item))
    results = await asyncio.gather(
        submit(desk, item, body),
        desk.delete(stage_url(item)) if discard else submit(desk, item, body),
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    recorded = next(r.json() for r in results if r.status_code == 200)
    count = int(recorded["state"] == "admitted")
    state = counts(store)
    assert state["sources"] == state["revisions"] == state["blocks"] == count
    assert state["jobs"] == state["refs"] == count * 2
    assert state["receipts"] == 1
    assert not state["stage_units"]
    with connect(store.path) as db:
        check_integrity(db)


async def test_rollback_old_readable_and_retry(
    store: Store, desk: AsyncClient,
) -> None:
    prior = await admit(desk, store, await prepare(desk, pasted("前一版")))
    item = await prepare(desk, pasted("新一版"))
    key = new_id()
    body = approve(choice(store, item, prior))
    before = counts(store)
    with patch.object(admission, "retire", side_effect=sqlite3.OperationalError):
        failed = await submit(desk, item, body, key)
    assert failed.status_code == 503
    assert counts(store) == before
    assert (await read(desk, prior))["current"]
    assert (await desk.get(stage_url(item))).status_code == 200
    _, log = history(store.settings, store.id)
    assert [e.change.kind for e in log] == ["replace", "rolled_back"]
    confirmed = await submit(desk, item, body, key)
    assert confirmed.status_code == 200
    assert (await read(desk, confirmed.json()))["current"]
    assert not (await read(desk, prior))["current"]
    assert history(store.settings, store.id)[0].sequence == 4


@pytest.mark.parametrize("lost_proof", [True, False])
async def test_committed_before_outcome(
    store: Store, desk: AsyncClient, owner: Principal, lost_proof: bool,
) -> None:
    prior = await admit(desk, store, await prepare(desk, pasted("旧版")))
    item = await prepare(desk, pasted("新版"))
    key = new_id()
    body = approve(choice(store, item, prior))
    with patch.object(store, "reconcile", side_effect=OSError):
        failed = await submit(desk, item, body, key)
    assert failed.status_code == 503
    assert counts(store)["receipts"] == 2
    assert (await desk.get(url(prior) + "/blocks")).status_code == 503
    assert (await submit(desk, item, body, key)).status_code == 503
    store.close()
    restarted = Store(store.settings)
    if lost_proof:
        with connect(store.path, write=True) as db:
            db.execute("DELETE FROM receipts WHERE stage=?", (item["stage_id"],))
        with pytest.raises(LibraryError, match="LIBRARY_HEAD_UNCERTAIN"):
            restarted.open()
        return
    restarted.open()
    try:
        assert history(store.settings, store.id)[1][-1].change.kind == "committed"
        replay = await admission.admit(
            restarted, owner, None, item["stage_id"],
            Approval.model_validate(body), key,
        )
        assert replay["operation_id"] == item["operation_id"]
        assert counts(restarted)["receipts"] == 2
    finally:
        restarted.close()


async def test_collection_membership_and_read_only(
    store: Store, desk: AsyncClient, owner: Principal, library_app: FastAPI,
) -> None:
    item = await prepare(desk, pasted("未分类"))
    body = approve(choice(store, item))
    collection = new_id()
    with connect(store.path, write=True) as db:
        db.execute("INSERT INTO collections VALUES(?,?,?,?,?)",
                   (collection, owner.owner_id, store.id, "已有集合", 2))
    for identity, version in ((new_id(), 2), (collection, 1)):
        body["collections"] = [{"id": identity, "version": version}]
        refused = await submit(desk, item, body)
        assert refused.json()["code"] == "COLLECTION_CHANGED"
    assert_unadmitted(store)
    body["collections"] = [{"id": collection, "version": 2}]
    key = new_id()
    saved = (await submit(desk, item, body, key)).json()
    entry = (await desk.get("sources/" + saved["source_id"])).json()
    assert entry["collections"] == [collection]
    readonly = authorize(store, owner, saved["source_id"])
    library_app.dependency_overrides[workspace] = lambda: Workspace(store, readonly)
    assert (await submit(desk, item, body, key)).status_code == 404
    page = await read(desk, saved)
    assert not page["units"][0]["assets"]
    ref = item["units"][0]["assets"][0]["ref"]["id"]
    original = await desk.get(url(saved) + "/assets/" + ref + "?role=original")
    assert original.status_code == 404

@pytest.mark.parametrize("fault", ["no_stage", "wrong_checkpoint", "intact"])
async def test_rollback_proof_requires_original_state(
    store: Store, desk: AsyncClient, fault: str,
) -> None:
    prior = await admit(desk, store, await prepare(desk, pasted("第一版")))
    saved = await admit(desk, store, await prepare(desk, pasted("第二版")), prior)
    item = await prepare(desk, pasted("写入中断的第三版"))
    with (
        patch.object(admission, "retire", side_effect=sqlite3.OperationalError),
        patch.object(store, "reconcile", side_effect=OSError),
    ):
        failed = await submit(desk, item, approve(choice(store, item, saved)))
    assert failed.status_code == 503
    assert history(store.settings, store.id)[0].sequence == 3
    with connect(store.path, write=True) as db:
        if fault == "no_stage":
            # 正式库备份没有暂存行，不能以未找到回执断言原库已回滚。
            db.execute("DELETE FROM stage_units WHERE stage=?", (item["stage_id"],))
            db.execute("DELETE FROM stages WHERE id=?", (item["stage_id"],))
        if fault == "wrong_checkpoint":
            db.execute("UPDATE checkpoint SET digest=?", ("a" * 64,))
    if fault == "intact":
        store.reconcile()
        assert (await read(desk, saved))["current"]
        assert history(store.settings, store.id)[1][-1].change.kind == "rolled_back"
    else:
        with pytest.raises(LibraryError, match="LIBRARY_HEAD_UNCERTAIN"):
            store.reconcile()
        assert history(store.settings, store.id)[0].sequence == 3
        assert (await desk.get(url(saved) + "/blocks")).status_code == 503
