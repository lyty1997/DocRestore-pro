# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""对照源流已校验与副本真正可读，覆盖非正文角色和同一时点清单。"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from docrestore.library import backup, restore, sources
from docrestore.library.contracts import LibraryError, Principal
from docrestore.library.snapshot import File, inspect_file
from docrestore.library.store import Store

from .admit_support import admit
from .crash_support import crash
from .restore_support import medium
from .stage_support import counts, pasted, prepare


@pytest.mark.parametrize("restoring", [False, True])
async def test_recheck_copied_original(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient, restoring: bool,
) -> None:
    item = await prepare(desk, pasted("第一行\r\n第二行"))
    await admit(desk, store, item)
    unit = item["units"][0]
    original = unit["assets"][0]["ref"]["sha256"]
    assert original != unit["body"]["sha256"]
    inspect = inspect_file
    hits = 0

    def broken(
        source: Path, expected: File | None = None, target: Path | None = None,
    ) -> File:
        nonlocal hits
        result = inspect(source, expected, target)
        if target and target.name == original:
            hits += 1
            target.write_bytes(b"!" * result.size)
        return result

    if restoring:
        folder = medium(store, owner, tmp_path)
        store.close()
        before = store.path.read_bytes()
        with (
            patch.object(restore, "inspect_file", broken),
            pytest.raises(LibraryError, match="BACKUP_INVALID"),
        ):
            restore.restore(store.settings, folder, publish=True)
        assert store.path.read_bytes() == before
        assert not list((store.settings.library_root / "restored").iterdir())
    else:
        with (
            patch.object(backup, "inspect_file", broken),
            pytest.raises(LibraryError, match="BACKUP_INVALID"),
        ):
            backup.create(store, owner, backup.BackupRequest(formal_only=True))
        assert not list((store.settings.control / "backups").iterdir())
        assert counts(store)["backup_runs"] == 0
    assert hits == 1


async def test_switch_unknown_after_replace(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient,
) -> None:
    saved = await admit(desk, store, await prepare(desk, pasted("切换后的正文")))
    media = medium(store, owner, tmp_path)
    store.close()
    original = store.path.read_bytes()
    replace = os.replace

    def interrupted(source: Path, target: Path) -> None:
        replace(source, target)
        raise OSError("替换已完成，未收到返回值")

    with (
        patch.object(os, "replace", interrupted),
        pytest.raises(LibraryError) as error,
    ):
        restore.restore(store.settings, media, publish=True)
    assert store.path.read_bytes() != original
    (previous,) = store.settings.db_root.glob("library.previous-*.db")
    assert previous.read_bytes() == original
    recovered = Store(store.settings)
    recovered.open()
    try:
        info = sources.blocks(
            recovered, owner, saved["source_id"], saved["revision_id"], None, None, 1,
        )
        assert info["current"]
        assert error.value.code == "LIBRARY_SWITCH_UNCERTAIN"
    finally:
        recovered.close()


async def test_interrupted_manifest(store: Store, desk: AsyncClient) -> None:
    await admit(desk, store, await prepare(desk, pasted("未完成的清单")))
    crash(store, "manifest")
    (directory,) = (store.settings.library_root / "backups").iterdir()
    assert list(directory.glob(".manifest.json.tmp-*"))
    assert counts(store)["backup_runs"] == 1
    recovered = Store(store.settings)
    recovered.open()
    try:
        assert not directory.exists()
        assert counts(recovered)["backup_runs"] == 0
        assert counts(recovered)["refs"] == 2
    finally:
        recovered.close()
