# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""停服验证与同实例恢复。备份不能提供或替换可信终点。"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import time
from pathlib import Path

from pydantic import ValidationError

from .backup import stamp
from .contracts import Contract, LibraryError, canonical, digest, new_id
from .files import private_dir, read_file, regular, sync_dir
from .journal import (
    Entry, Id, check_prefix, checkpoint, history, replay_limits, uncertain,
)
from .removals import detach
from .schema import VERSION, connect
from .settings import LibrarySettings
from .snapshot import File, Manifest, inspect_file, invalid, inventory, verify_formal
from .store import Head, load_head


class Report(Contract):
    backup_id: Id
    generation: Id
    published: bool
    original_preserved: bool
    from_sequence: int
    to_sequence: int
    sources: int
    revisions: int
    objects: int
    removed_sources: int
    excluded_objects: int
    blocks: int
    anchors: int


def _control(settings: LibrarySettings) -> tuple[Head, list[Entry]]:
    try:
        identity = load_head(settings).store_id
        head, entries = history(settings, identity)
    except (OSError, ValidationError):
        raise uncertain() from None
    if entries and entries[-1].change.kind == "replace":
        raise uncertain()
    return head, entries


def _check_primary(
    settings: LibrarySettings, head: Head, entries: list[Entry],
) -> File | None:
    path = settings.database
    for suffix in ("-wal", "-shm", "-journal", ".pre-migration"):
        other = path.with_name(path.name + suffix)
        if other.exists() or other.is_symlink():
            raise LibraryError("LIBRARY_RECOVERY_BUSY", 409)
    if not path.exists() and not path.is_symlink():
        return None
    with connect(path) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise LibraryError("UNSUPPORTED_SCHEMA", 422)
        check_prefix(checkpoint(db, head.store_id), head, entries)
        if db.execute("SELECT 1 FROM backup_runs").fetchone():
            raise LibraryError("LIBRARY_RECOVERY_BUSY", 409)
    return inspect_file(path)


def _verified_manifest(
    settings: LibrarySettings, folder: Path, head: Head, entries: list[Entry],
) -> Manifest:
    if (
        not folder.is_absolute() or folder.resolve() != folder
        or {p.name for p in folder.iterdir()} != {
            "library.db", "objects", "manifest.json",
        }
    ):
        raise invalid()
    raw = read_file(folder / "manifest.json", 64 * 1024 * 1024)
    manifest = Manifest.model_validate_json(raw)
    seal = stamp(settings, manifest.backup_id)
    if (
        seal.parent.resolve() != seal.parent
        or read_file(seal, 64) != digest(raw).encode()
        or canonical(manifest.model_dump()) != raw
        or manifest.schema_version != VERSION
    ):
        raise invalid()
    check_prefix(manifest.checkpoint, head, entries)
    root = folder / "objects"
    if root.is_symlink() or not root.is_dir():
        raise invalid()
    objects = sorted(p.name for p in root.iterdir())
    if objects != [obj.sha256 for obj in manifest.objects]:
        raise invalid()
    return manifest


def _restrict(
    db: sqlite3.Connection, manifest: Manifest, head: Head, entries: list[Entry],
    generation: str,
) -> list[File]:
    replay_limits(db, manifest.checkpoint, head, entries, time.time())
    rows = db.execute(
        "SELECT source FROM restrictions WHERE state='stopped'"
    ).fetchall()
    for row in rows:
        detach(db, row[0])
    # 仍处于隔离区，被限制的对象从未转交给新代次。
    db.execute("DELETE FROM pending_objects")
    db.execute("UPDATE restrictions SET state='deleted',error=NULL")
    db.execute("DELETE FROM objects WHERE digest NOT IN (SELECT digest FROM refs)")
    db.execute("INSERT INTO storage_generation VALUES(1,?)", (generation,))
    db.execute("UPDATE library SET visibility=visibility+1")
    return inventory(db)


def _prepare(
    settings: LibrarySettings, folder: Path, manifest: Manifest, head: Head,
    entries: list[Entry], database: Path, generation: Path,
) -> Report:
    inspect_file(folder / "library.db", manifest.database, database)
    inspect_file(database, manifest.database)
    incoming = folder / "objects"
    with connect(database, write=True) as db:
        if (
            inventory(db) != manifest.objects
            or verify_formal(db, incoming, manifest.checkpoint) != manifest.counts
        ):
            raise invalid()
        files = _restrict(db, manifest, head, entries, generation.name)
    objects = generation / "objects"
    private_dir(objects)
    private_dir(generation / "incoming")
    total = sum(item.size for item in files)
    quota = settings.quota_bytes
    if (quota is not None and total > quota) or total > shutil.disk_usage(objects).free:
        raise LibraryError("LIBRARY_QUOTA_EXCEEDED", 507)
    for item in files:
        inspect_file(incoming / item.sha256, item, objects / item.sha256)
    sync_dir(objects)
    sync_dir(generation)
    sync_dir(generation.parent)
    sync_dir(database.parent)
    with connect(database) as db:
        counts = verify_formal(db, objects, head, restored=True)
    return Report(
        backup_id=manifest.backup_id, generation=generation.name, published=False,
        original_preserved=False, from_sequence=manifest.checkpoint.sequence,
        to_sequence=head.sequence, sources=counts["sources"],
        revisions=counts["revisions"], objects=len(files),
        removed_sources=manifest.counts["sources"] - counts["sources"],
        excluded_objects=len(manifest.objects) - len(files),
        blocks=counts["blocks"], anchors=counts["anchors"],
    )


def _discard_generation(generation: Path) -> None:
    """只清理本轮尚未发布的新目录，无权限递归清理旧代次。"""
    if generation.resolve() != generation:
        raise invalid()
    objects = generation / "objects"
    if objects.exists():
        if objects.is_symlink():
            raise invalid()
        for path in objects.iterdir():
            if not re.fullmatch("[0-9a-f]{64}", path.name):
                raise invalid()
            regular(path)
            path.unlink()
        objects.rmdir()
    incoming = generation / "incoming"
    if incoming.exists():
        incoming.rmdir()
    generation.rmdir()
    sync_dir(generation.parent)


def _run(settings: LibrarySettings, folder: Path, publish: bool) -> Report:
    head, entries = _control(settings)
    original = _check_primary(settings, head, entries)
    manifest = _verified_manifest(settings, folder, head, entries)
    parent = settings.library_root / "restored"
    private_dir(parent)
    token = new_id()
    generation = parent / token
    database = settings.db_root / f".restore-{token}.db"
    previous = settings.db_root / f"library.previous-{token}.db"
    if database.exists() or database.is_symlink():
        raise invalid()
    generation.mkdir(mode=0o700)
    switching = False
    preserved = False
    try:
        result = _prepare(
            settings, folder, manifest, head, entries, database, generation,
        )
        if _check_primary(settings, head, entries) != original:
            raise uncertain()
        if publish and original:
            inspect_file(settings.database, original, previous)
            preserved = True
            inspect_file(previous, original)
            sync_dir(settings.db_root)
        # 不依赖旧的检查结果。终点推进、链截断、分叉或原服务印记丢失都不能切换。
        if _verified_manifest(settings, folder, head, entries) != manifest:
            raise invalid()
        if _control(settings)[0] != head:
            raise uncertain()
        if not publish:
            return result
        # 从系统调用开始就不能再假定新代次未生效。调用结果不明时原样保留双方。
        switching = True
        try:
            os.replace(database, settings.database)
            sync_dir(settings.db_root)
        except OSError:
            raise LibraryError("LIBRARY_SWITCH_UNCERTAIN", 503) from None
        return result.model_copy(update={
            "published": True, "original_preserved": original is not None,
        })
    finally:
        if not switching:
            if preserved:
                previous.unlink()
            database.unlink(missing_ok=True)
            sync_dir(settings.db_root)
            _discard_generation(generation)


def restore(
    settings: LibrarySettings, folder: Path, *, publish: bool = False,
) -> Report:
    """只接受原服务持有的独立控制目录和配置根。核查默认不发布。"""
    if not settings.control.is_dir() or not settings.head.is_file():
        raise uncertain()
    try:
        with settings.lease():
            return _run(settings, folder, publish)
    except (OSError, sqlite3.Error, ValueError):
        raise invalid() from None
