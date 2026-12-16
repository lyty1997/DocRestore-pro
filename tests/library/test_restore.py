# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#196 删除五个中断点和旧版限制。核验不依赖原主库、原对象或原连接。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from docrestore.api.library import Workspace, workspace
from docrestore.library import grants, jobs, removals, sources
from docrestore.library.contracts import LibraryError, Principal, new_id
from docrestore.library.restore import restore
from docrestore.library.schema import check_integrity, connect
from docrestore.library.store import Store, load_head

from .admit_support import admit, approve, choice, read, stage_url, submit, url
from .crash_support import crash
from .restore_support import lose_primary, medium
from .stage_support import counts, pasted, prepare


@pytest.mark.parametrize("point", [
    "before", "unpinned", "durable", "committed", "cleaned",
])
async def test_delete_after_n(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient,
    library_app: FastAPI, point: str,
) -> None:
    keep = await admit(desk, store, await prepare(desk, pasted("保留资料")))
    marker = "only-deleted-" + new_id()
    item = await prepare(desk, pasted(marker))
    admission_key = new_id()
    body = approve(choice(store, item))
    victim = await admit(desk, store, item, key=admission_key)
    source = victim["source_id"]
    revision = victim["revision_id"]
    # N 不能只测空链。先明确撤销一次受控授权，使检查点为 1。
    grant = grants.authorize(store, owner, source)
    await grants.revoke(store, owner, grant)
    media = medium(store, owner, tmp_path)
    key = new_id()
    crash(store, point, source, revision, key)
    assert load_head(store.settings).sequence == (
        1 if point in ("before", "unpinned") else 2
    )
    assert len(list((store.settings.control / "limits").iterdir())) == (
        1 if point == "before" else 2
    )
    if point in ("committed", "cleaned"):
        assert counts(store)["sources"] == (2 if point == "committed" else 1)
    lose_primary(store, tmp_path)
    if point == "unpinned":
        with pytest.raises(LibraryError, match="LIBRARY_HEAD_UNCERTAIN"):
            restore(store.settings, media, publish=True)
        assert not store.path.exists()
        return
    report = restore(store.settings, media, publish=True)
    assert report.published
    assert not report.original_preserved
    assert report.from_sequence == 1
    deleted = point != "before"
    assert report.to_sequence == 1 + int(deleted)
    assert report.objects == report.sources == 2 - int(deleted)
    assert report.excluded_objects == report.removed_sources == int(deleted)
    recovered = Store(store.settings)
    await recovered.start()
    try:
        library_app.state.library = recovered
        library_app.dependency_overrides[workspace] = lambda: Workspace(
            recovered, owner,
        )
        assert recovered.objects.root.parent.name == report.generation
        assert (await read(desk, keep))["blocks"][0]["text"] == "保留资料"
        assert (await submit(desk, item, body, admission_key)).json() == victim
        if deleted:
            assert (await desk.get(url(victim) + "/blocks")).status_code == 404
            assert marker.encode() not in recovered.path.read_bytes()
            again = removals.delete(recovered, owner, source, revision, key)
            assert again["state"] == "deleted"
        else:
            assert (await read(desk, victim))["blocks"][0]["text"] == marker
        assert recovered.objects.usage()["refs"] == 2 * report.sources
        assert recovered.objects.usage()["extra"] == 0
        assert len(list(recovered.objects.root.iterdir())) == report.objects
        with connect(recovered.path) as db:
            check_integrity(db)
    finally:
        await recovered.shutdown()


async def test_restore_formal_only(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient,
    library_app: FastAPI,
) -> None:
    item = await prepare(desk, pasted("保存\n\n按块阅读"))
    original_key = new_id()
    request = approve(choice(store, item))
    kept = await admit(desk, store, item, key=original_key)
    before = await read(desk, kept, limit="1")
    block = before["blocks"][0]
    grant = grants.authorize(store, owner, kept["source_id"])
    worker = jobs.claim(store, "fulltext")
    assert worker
    canceled = await prepare(desk, pasted("取消原件\r\n仍保留正文"))
    original = canceled["units"][0]["assets"][0]["ref"]
    discarded = await prepare(desk, pasted("待丢弃"))
    media = medium(store, owner, tmp_path)
    assert (await desk.delete(stage_url(discarded))).status_code == 200
    later = await admit(desk, store, canceled, keep=False)
    assert not store.objects.object_path(original["sha256"]).exists()
    with pytest.raises(LibraryError, match="LIBRARY_ALREADY_OPEN"):
        restore(store.settings, media, publish=True)
    store.close()
    baseline = store.path.read_bytes()
    checked = restore(store.settings, media)
    assert not checked.published
    assert store.path.read_bytes() == baseline
    assert not list((store.settings.library_root / "restored").iterdir())
    result = restore(store.settings, media, publish=True)
    assert result.original_preserved
    old = store.path.with_name("library.previous-" + result.generation + ".db")
    assert old.read_bytes() == baseline
    recovered = Store(store.settings)
    await recovered.start()
    try:
        library_app.state.library = recovered
        library_app.dependency_overrides[workspace] = lambda: Workspace(
            recovered, owner,
        )
        for row in (canceled, discarded):
            assert (await desk.get(stage_url(row))).status_code == 404
        later_request = approve(choice(store, canceled, keep=False))
        retry = await submit(desk, canceled, later_request)
        assert retry.status_code == 404
        assert not recovered.objects.object_path(original["sha256"]).exists()
        assert (await desk.get(url(later) + "/blocks")).status_code == 404
        assert (await submit(desk, item, request, original_key)).json() == kept
        assert (await read(desk, kept, block_id=block["block_id"]))["blocks"] == [block]
        next_page = await desk.get(
            url(kept) + "/blocks", params={"cursor": before["next_cursor"]},
        )
        assert next_page.json()["code"] == "INVALID_CURSOR"
        with pytest.raises(LibraryError, match="LEASE_REVOKED"):
            jobs.finish(recovered, worker, succeeded=True)
        with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
            sources.info(recovered, grant, kept["source_id"])
        state = counts(recovered)
        for table in (
            "stages", "stage_units", "operations", "grants", "jobs", "leases",
            "uploads", "cursors", "backup_runs",
        ):
            assert state[table] == 0
        assert state["sources"] == state["receipts"] == state["revisions"] == 1
        fresh = await admit(desk, recovered, await prepare(desk, pasted("恢复后")))
        assert (await read(desk, fresh))["current"]
        assert counts(recovered)["jobs"] == 2
    finally:
        await recovered.shutdown()
