# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""独立介质和单服务模拟。所有根来自临时测试目录。"""

from __future__ import annotations

import shutil
from pathlib import Path

from docrestore.library.backup import BackupRequest, create
from docrestore.library.contracts import Principal
from docrestore.library.store import Store


def medium(store: Store, owner: Principal, tmp_path: Path) -> Path:
    manifest = create(store, owner, BackupRequest(formal_only=True))
    folder = store.settings.library_root / "backups" / manifest.backup_id
    media = tmp_path / "offline" / manifest.backup_id
    shutil.copytree(folder, media)
    return media


def lose_primary(store: Store, tmp_path: Path) -> None:
    store.close()
    moved = tmp_path / "failed-instance"
    moved.mkdir()
    store.path.rename(moved / "library.db")
    for suffix in ("-journal", "-wal", "-shm"):
        other = store.path.with_name(store.path.name + suffix)
        if other.exists():
            other.rename(moved / other.name)
    store.objects.root.rename(moved / "objects")
    assert not store.path.exists()
    assert not store.objects.root.exists()
