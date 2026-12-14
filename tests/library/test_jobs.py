# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""只测试受控本地认领、换版和回写。"""

from dataclasses import replace

import pytest
from httpx import AsyncClient

from docrestore.library import jobs
from docrestore.library.contracts import LibraryError, new_id
from docrestore.library.schema import connect
from docrestore.library.store import Store

from .admit_support import admit
from .conftest import Clock
from .stage_support import counts, pasted, prepare


async def test_backlog_after_commit_and_attempts(
    store: Store, desk: AsyncClient, clock: Clock,
) -> None:
    item = await prepare(desk, pasted("工作代次"))
    assert jobs.claim(store, "fulltext") is None
    assert jobs.claim(store, "suggestion") is None
    saved = await admit(desk, store, item)
    first = jobs.claim(store, "fulltext")
    assert first
    assert first.revision == saved["revision_id"]
    assert jobs.claim(store, "fulltext") is None
    suggestion = jobs.claim(store, "suggestion")
    assert suggestion
    jobs.finish(store, suggestion, succeeded=True)
    clock.now += jobs.SECONDS
    with pytest.raises(LibraryError, match="LEASE_REVOKED"):
        jobs.finish(store, first, succeeded=True)
    for number in (2, 3):
        next_job = jobs.claim(store, "fulltext")
        assert next_job
        assert next_job.attempt == number
        assert next_job.token != first.token
        for late in (
            first, replace(next_job, revision=new_id()),
            replace(next_job, generation=0), replace(next_job, config="x"),
        ):
            with pytest.raises(LibraryError, match="LEASE_REVOKED"):
                jobs.finish(store, late, succeeded=True)
        jobs.finish(store, next_job, succeeded=False)
    assert jobs.claim(store, "fulltext") is None
    assert counts(store)["memberships"] == 0
    assert counts(store)["jobs"] == 2
    assert counts(store)["collections"] == 0
    info = (await desk.get("sources/" + saved["source_id"])).json()
    assert {j["kind"]: j["state"] for j in info["jobs"]} == {
        "fulltext": "failed", "suggestion": "complete",
    }


async def test_rebuild_does_not_reissue_suggestion(
    store: Store, desk: AsyncClient,
) -> None:
    saved = await admit(desk, store, await prepare(desk, pasted("一")))
    first = jobs.claim(store, "fulltext")
    other = jobs.claim(store, "suggestion")
    assert first
    assert other
    key = {"Idempotency-Key": new_id()}
    request = {"expected_revision_id": saved["revision_id"]}
    path = "sources/" + saved["source_id"] + "/reindex"
    original = await desk.post(path, json=request, headers=key)
    assert original.status_code == 200
    assert (await desk.post(path, json=request, headers=key)).json() == original.json()
    second = jobs.claim(store, "fulltext")
    assert second
    assert second.generation == first.generation + 1
    assert counts(store)["jobs"] == 3
    with pytest.raises(LibraryError, match="LEASE_REVOKED"):
        jobs.finish(store, first, succeeded=True)
    jobs.finish(store, other, succeeded=True)
    second_version = await admit(desk, store, await prepare(desk, pasted("二")), saved)
    assert counts(store)["jobs"] == 5
    with pytest.raises(LibraryError, match="LEASE_REVOKED"):
        jobs.finish(store, second, succeeded=True)
    for kind in ("fulltext", "suggestion"):
        active = jobs.claim(store, "fulltext" if kind == "fulltext" else "suggestion")
        assert active
        assert active.revision == second_version["revision_id"]
    refused = await desk.post(path, json=request, headers={"Idempotency-Key": new_id()})
    assert refused.json()["code"] == "REVISION_CHANGED"
    with connect(store.path) as db:
        assert db.execute(
            "SELECT count(*) FROM jobs WHERE state='superseded'"
        ).fetchone()[0] == 3

@pytest.mark.parametrize("old_store", [False, True])
async def test_lease_not_reusable_by_previous_process(
    store: Store, desk: AsyncClient, old_store: bool,
) -> None:
    await admit(desk, store, await prepare(desk, pasted("服务重启")))
    previous = jobs.claim(store, "fulltext")
    assert previous
    store.close()
    current = Store(store.settings, clock=store.clock)
    current.open()
    try:
        caller = store if old_store else current
        with pytest.raises(LibraryError):
            jobs.finish(caller, previous, succeeded=True)
        with pytest.raises(LibraryError):
            jobs.claim(store, "suggestion")
        retry = jobs.claim(current, "fulltext")
        assert retry
        assert retry.token != previous.token
        assert retry.attempt == 2
        jobs.finish(current, retry, succeeded=True)
    finally:
        current.close()
