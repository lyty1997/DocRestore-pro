# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""正式库备份。临时引用与快照同一时点生效，耗时复制时允许继续录入。"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .contracts import Contract, LibraryError, Principal, canonical, digest, new_id
from .files import private_dir, publish, read_file, regular, sync_dir
from .objects import MAX_OBJECT, Holder, drop_refs
from .schema import VERSION, connect, migrate
from .settings import LibrarySettings
from .snapshot import (
    File, Manifest, copy_formal, inspect_file, invalid, inventory, verify_formal,
)
from .store import Head, Store


class BackupRequest(Contract):
    formal_only: bool


def stamp(settings: LibrarySettings, token: str) -> Path:
    return settings.control / "backups" / f"{token}.sha256"


def _identity(folder: Path) -> str:
    if not folder.is_dir() or folder.resolve() != folder:
        raise invalid()
    info = folder.stat()
    return f"{info.st_dev}:{info.st_ino}"


def _register(store: Store, token: str) -> Path:
    parent = store.settings.library_root / "backups"
    folder = parent / token
    with store.lock, connect(store.path, write=True) as db:
        store.journal.guard(db)
        private_dir(parent)
        private_dir(store.settings.control / "backups")
        folder.mkdir(mode=0o700)
        sync_dir(parent)
        db.execute("INSERT INTO backup_runs VALUES(?,?)", (token, _identity(folder)))
    return folder


def _pin(store: Store, token: str, path: Path) -> tuple[Head, list[File]]:
    migrate(path, store.id, create=True)
    with store.lock, connect(store.path, write=True) as db:
        head = store.journal.guard(db)
        with connect(path, write=True) as snapshot:
            copy_formal(db, snapshot, head)
            files = inventory(snapshot)
        db.executemany(
            "INSERT INTO refs VALUES(?,?,'backup',?,'backup',NULL)",
            ((new_id(), item.sha256, token) for item in files),
        )
        return head, files


def _finish(store: Store, token: str) -> None:
    with store.lock, connect(store.path, write=True) as db:
        record = db.execute(
            "SELECT folder_identity FROM backup_runs WHERE id=?", (token,),
        ).fetchone()
        if not record or not re.fullmatch("[a-f0-9]{32}", token):
            raise invalid()
        folder = store.settings.library_root / "backups" / token
        seal = stamp(store.settings, token)
        if not seal.exists() and not seal.is_symlink() and folder.exists():
            if _identity(folder) != record[0]:
                raise invalid()
            # 只清退本次登记的临时目录，绝不递归清理来源不明的目录。
            objects = folder / "objects"
            if objects.exists():
                _identity(objects)
                for path in objects.iterdir():
                    if not re.fullmatch("[a-f0-9]{64}", path.name):
                        raise invalid()
                    regular(path)
                    path.unlink()
                objects.rmdir()
            for path in folder.iterdir():
                # 原子写在发布清单前退出时会遗留同目录私有临时文件。
                temp = re.fullmatch(r"\.manifest\.json\.tmp-[a-f0-9]{32}", path.name)
                if path.name not in {
                    "library.db", "library.db-journal", "manifest.json",
                } and not temp:
                    raise invalid()
                regular(path)
                path.unlink()
            folder.rmdir()
            sync_dir(folder.parent)
        drop_refs(db, Holder("backup", token))
        db.execute("DELETE FROM backup_runs WHERE id=?", (token,))


def recover_runs(store: Store) -> None:
    """启动独占权保证旧复制进程已结束。清理未完成副本后再解除固定。"""
    with connect(store.path) as db:
        tokens = [r[0] for r in db.execute("SELECT id FROM backup_runs")]
    for token in tokens:
        _finish(store, token)


def _copy(
    store: Store, folder: Path, head: Head, files: list[File],
) -> Manifest:
    directory = folder / "objects"
    private_dir(directory)
    if sum(f.size for f in files) > shutil.disk_usage(directory).free:
        raise LibraryError("LIBRARY_QUOTA_EXCEEDED", 507)
    for item in files:
        if item.size > MAX_OBJECT:
            raise invalid()
        inspect_file(
            store.objects.object_path(item.sha256), item, directory / item.sha256,
        )
    sync_dir(directory)
    database = folder / "library.db"
    with connect(database) as db:
        counts = verify_formal(db, directory, head)
    manifest = Manifest(
        schema_version=VERSION, backup_id=folder.name, checkpoint=head,
        database=inspect_file(database), objects=files, counts=counts,
    )
    raw = canonical(manifest.model_dump())
    manifest_path = folder / "manifest.json"
    publish(manifest_path, raw)
    if read_file(manifest_path, len(raw)) != raw:
        raise invalid()
    with store.lock, connect(store.path) as db:
        if store.journal.guard(db) != head:
            raise LibraryError("BACKUP_RESTRICTIONS_CHANGED")
        seal = stamp(store.settings, folder.name)
        _identity(seal.parent)
        publish(seal, digest(raw).encode())
    return manifest


def create(
    store: Store, principal: Principal, request: BackupRequest,
) -> Manifest:
    principal.require(store.id, write=True)
    if not principal.local or not request.formal_only:
        raise LibraryError("BACKUP_CONFIRMATION_REQUIRED", 403)
    token = new_id()
    folder = _register(store, token)
    try:
        head, files = _pin(store, token, folder / "library.db")
        return _copy(store, folder, head, files)
    finally:
        _finish(store, token)
