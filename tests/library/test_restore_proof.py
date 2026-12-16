# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""对备份、原服务独立记录和切换前的再次复核分别构造反例。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from docrestore.library import admission, grants, removals, restore, sources
from docrestore.library.backup import stamp
from docrestore.library.contracts import LibraryError, Principal, canonical, new_id
from docrestore.library.files import publish, replace_head
from docrestore.library.journal import Change, Entry, history
from docrestore.library.settings import LibrarySettings
from docrestore.library.store import Head, Store

from .admit_support import admit, approve, choice, submit
from .restore_support import lose_primary, medium
from .stage_support import pasted, prepare


def _damage_copy(media: Path, settings: LibrarySettings, fault: str) -> None:
    obj = next((media / "objects").iterdir())
    if fault == "no_seal":
        stamp(settings, media.name).unlink()
    elif fault == "manifest":
        path = media / "manifest.json"
        row = json.loads(path.read_bytes())
        row["checkpoint"]["sequence"] = 2
        path.write_bytes(canonical(row))
    elif fault == "database":
        with (media / "library.db").open("ab") as output:
            output.write(b"wrong")
    elif fault == "no_object":
        obj.unlink()
    elif fault == "bad_digest":
        obj.write_bytes(b"x" * obj.stat().st_size)
    elif fault == "unexpected":
        (media / "objects" / new_id()).write_bytes(b"unlisted")
    else:
        assert fault == "symlink"
        elsewhere = media.parent / "another"
        obj.rename(elsewhere)
        obj.symlink_to(elsewhere)


@pytest.mark.parametrize("fault", [
    "truncated", "missing_head", "old_head", "fork", "missing_control",
    "wrong_store", "no_seal", "manifest", "database", "no_object",
    "bad_digest", "unexpected", "symlink", "backup_check", "unfinished_journal",
])
async def test_no_publish(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient, fault: str,
) -> None:
    first = await admit(desk, store, await prepare(desk, pasted("已删")))
    second = await admit(desk, store, await prepare(desk, pasted("可见")))
    grant = grants.authorize(store, owner, first["source_id"])
    await grants.revoke(store, owner, grant)
    media = medium(store, owner, tmp_path)
    settings = store.settings
    old = settings.head.read_bytes()
    removals.delete(store, owner, first["source_id"], first["revision_id"], new_id())
    assert history(settings, store.id)[0].sequence == 2
    store.close()
    last = settings.control / "limits" / f"{2:020}.json"
    if fault == "truncated":
        last.unlink()
    elif fault == "missing_head":
        settings.head.unlink()
    elif fault == "old_head":
        replace_head(settings.head, old)
    elif fault == "fork":
        row = json.loads(last.read_bytes())
        row["change"]["source"] = second["source_id"]
        last.write_bytes(canonical(row))
    elif fault == "missing_control":
        settings.control.rename(tmp_path / "missing")
    elif fault == "wrong_store":
        row = json.loads(settings.head.read_bytes())
        row["store_id"] = new_id()
        replace_head(settings.head, canonical(row))
    elif fault == "backup_check":
        # 原主库检查点 2，控制目录和配置同时被换成旧副本。
        last.unlink()
        replace_head(settings.head, old)
    elif fault == "unfinished_journal":
        store.path.with_name("library.db-journal").touch()
    else:
        _damage_copy(media, settings, fault)
    original = store.path.read_bytes()
    contents = sorted(p.name for p in store.objects.root.iterdir())
    with pytest.raises(LibraryError):
        restore.restore(settings, media, publish=True)
    assert store.path.read_bytes() == original
    assert sorted(p.name for p in store.objects.root.iterdir()) == contents
    assert not list((settings.library_root / "restored").glob("*"))


@pytest.mark.parametrize("outcome", ["committed", "rolled_back", "uncertain"])
async def test_conditional_replacement(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient, outcome: str,
) -> None:
    first = await admit(desk, store, await prepare(desk, pasted("旧内容")))
    media = medium(store, owner, tmp_path)
    item = await prepare(desk, pasted("新内容"))
    body = approve(choice(store, item, first))
    if outcome == "committed":
        assert (await submit(desk, item, body)).status_code == 200
    elif outcome == "rolled_back":
        with patch.object(admission, "retire", side_effect=sqlite3.OperationalError):
            assert (await submit(desk, item, body)).status_code == 503
    else:
        with patch.object(store, "reconcile", side_effect=OSError):
            assert (await submit(desk, item, body)).status_code == 503
    lose_primary(store, tmp_path)
    if outcome == "uncertain":
        with pytest.raises(LibraryError, match="LIBRARY_HEAD_UNCERTAIN"):
            restore.restore(store.settings, media, publish=True)
        assert not store.path.exists()
        return
    result = restore.restore(store.settings, media, publish=True)
    assert result.to_sequence == 2
    restored = Store(store.settings)
    restored.open()
    try:
        if outcome == "committed":
            assert result.sources == result.objects == 0
            with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
                sources.info(restored, owner, first["source_id"])
        else:
            info = sources.info(restored, owner, first["source_id"])
            assert info["current_revision_id"] == first["revision_id"]
    finally:
        restored.close()


async def test_recheck_head_before_switch(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient,
) -> None:
    item = await admit(desk, store, await prepare(desk, pasted("旧库")))
    media = medium(store, owner, tmp_path)
    store.close()
    original = store.path.read_bytes()
    control = restore._control
    checks = 0

    def advance(settings: LibrarySettings) -> tuple[Head, list[Entry]]:
        nonlocal checks
        checks += 1
        if checks == 2:
            head, _ = control(settings)
            entry = Entry(
                store_id=head.store_id, previous=head.digest,
                sequence=head.sequence + 1,
                change=Change(
                    kind="delete", operation=new_id(), source=item["source_id"],
                    old=item["revision_id"],
                ),
            )
            path = settings.control / "limits" / f"{entry.sequence:020}.json"
            publish(path, canonical(entry.model_dump()))
            replace_head(settings.head, canonical(entry.head.model_dump()))
        return control(settings)

    with (
        patch.object(restore, "_control", advance),
        pytest.raises(LibraryError, match="LIBRARY_HEAD_UNCERTAIN"),
    ):
        restore.restore(store.settings, media, publish=True)
    assert checks == 2
    assert store.path.read_bytes() == original
    assert not list(store.settings.db_root.glob("library.previous-*.db"))
    assert not list((store.settings.library_root / "restored").iterdir())
