# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""实测快照、文件固定、交付空窗和受保护的失败清理。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from docrestore.library import backup, removals
from docrestore.library.contracts import LibraryError, Principal, new_id
from docrestore.library.schema import connect, tables_at, VERSION
from docrestore.library.snapshot import File, Manifest, inspect_file
from docrestore.library.store import Store

from .admit_support import admit, read
from .stage_support import counts, pasted, prepare


@pytest.mark.parametrize("interleave", ["admit", "delete", "failure"])
async def test_writes_during_copy(
    store: Store, owner: Principal, desk: AsyncClient, interleave: str,
) -> None:
    first = await admit(desk, store, await prepare(desk, pasted("备份前")))
    before = counts(store)
    later = await prepare(desk, pasted("复制期间"))
    started, release = Event(), Event()
    original = inspect_file

    def paused(
        source: Path, expected: File | None = None, target: Path | None = None,
    ) -> File:
        if source.parent == store.objects.root:
            started.set()
            assert release.wait(15)
            if interleave == "failure":
                raise OSError("interrupted")
        return original(source, expected, target)

    with patch.object(backup, "inspect_file", paused):
        task = asyncio.create_task(store.run(
            backup.create, store, owner, backup.BackupRequest(formal_only=True),
        ))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            with connect(store.path) as db:
                assert db.execute(
                    "SELECT count(*) FROM refs WHERE scope='backup'"
                ).fetchone()[0] == 1
            if interleave == "admit":
                second = await admit(desk, store, later)
                assert (await read(desk, second))["current"]
            if interleave == "delete":
                view = removals.delete(
                    store, owner, first["source_id"], first["revision_id"], new_id(),
                )
                assert view["state"] == "cleaning"
                assert view["reason"] == "CLEANUP_BUSY"
                assert view["pending_objects"] == 1
                assert view["shared_objects"] == 0
            assert not task.done()
        finally:
            release.set()
        root = store.settings.library_root / "backups"
        if interleave == "admit":
            manifest = await task
            assert manifest.counts["sources"] == before["sources"] == 1
            assert counts(store)["sources"] == 2
            assert len(manifest.objects) == 1
            path = root / manifest.backup_id
            assert backup.stamp(store.settings, manifest.backup_id).is_file()
            with connect(path / "library.db") as db:
                assert db.execute("SELECT id FROM sources").fetchone()[0] == (
                    first["source_id"]
                )
        else:
            if interleave == "delete":
                with pytest.raises(LibraryError, match="BACKUP_RESTRICTIONS_CHANGED"):
                    await task
                removals.clean(store)
                assert not removals.pending(store, owner, store.id)["items"]
                assert counts(store)["objects"] == 1
            else:
                with pytest.raises(OSError, match="interrupted"):
                    await task
            assert not list(root.iterdir())
    assert counts(store)["backup_runs"] == 0
    with connect(store.path) as db:
        assert not db.execute("SELECT 1 FROM refs WHERE scope='backup'").fetchone()


async def test_only_formal_bytes(store: Store, desk: AsyncClient) -> None:
    path = f"libraries/{store.id}/backups"
    assert (await desk.post(path, json={})).status_code == 422
    assert (await desk.post(path, json={"formal_only": False})).status_code == 403
    first = await prepare(desk, pasted("第一行\r\n第二行"))
    approved = await admit(desk, store, first, keep=False)
    marker = "marker-" + new_id()
    await prepare(desk, pasted(marker))
    upload = await desk.post(
        "staged-uploads", files={"file": ("x.txt", marker.encode())},
    )
    assert upload.status_code == 201
    result = await desk.post(path, json={"formal_only": True})
    assert result.status_code == 201, result.text
    stamp = result.json()
    directory = store.settings.library_root / "backups" / stamp["backup_id"]
    assert stamp["sources"] == stamp["revisions"] == stamp["objects"] == 1
    manifest = Manifest.model_validate_json((directory / "manifest.json").read_bytes())
    copied, = manifest.objects
    assert copied.sha256 == first["units"][0]["body"]["sha256"]
    data = (directory / "objects" / copied.sha256).read_bytes()
    assert data == "第一行\n第二行".encode()
    canceled = first["units"][0]["assets"][0]["ref"]["sha256"]
    for file in directory.rglob("*"):
        if file.is_file():
            contents = file.read_bytes()
            assert marker.encode() not in contents
            assert canceled.encode() not in contents
            assert "第一行\r\n第二行".encode() not in contents
    assert {name for name in tables_at(VERSION) if manifest.counts[name]} == {
        "library", "checkpoint", "sources", "revisions", "units", "blocks",
        "anchors", "artifacts", "refs", "objects", "receipts",
    }
    assert (await read(desk, approved))["current"]


async def test_abandoned_backup(store: Store, desk: AsyncClient) -> None:
    await admit(desk, store, await prepare(desk, pasted("保留")))
    token = new_id()
    directory = backup._register(store, token)
    backup._pin(store, token, directory / "library.db")
    assert counts(store)["backup_runs"] == 1
    store.close()
    next_run = Store(store.settings)
    next_run.open()
    try:
        assert not directory.exists()
        assert counts(next_run)["backup_runs"] == 0
        assert counts(next_run)["refs"] == 2
    finally:
        next_run.close()
