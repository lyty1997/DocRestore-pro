# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#187 三处身份不可错配、旧库原子迁移与授权。"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from docrestore.api.app import create_app
from docrestore.library import schema
from docrestore.library.contracts import LibraryError, Principal, canonical, digest
from docrestore.library.files import publish
from docrestore.library.settings import LibrarySettings
from docrestore.library.store import Store
from docrestore.pipeline.config import PipelineConfig
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage


def _summary(path: Path) -> tuple[int, str]:
    with schema.connect(path) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        rows = [list(row) for row in db.execute("SELECT * FROM library")]
        return len(rows), digest(canonical(rows))


def test_migrate_retry(store: Store) -> None:
    store.close()
    path = store.path
    with schema.connect(path, write=True) as db:
        for table in reversed(schema.tables_at(schema.VERSION)[1:]):
            db.execute(f"DROP TABLE {table}")  # noqa: S608 固定建表清单
        db.execute("PRAGMA user_version=1")
        db.execute("UPDATE library SET visibility=57")
    before = _summary(path)
    assert before[0] == 1
    with (
        patch.object(schema, "MIGRATIONS", (
            schema.MIGRATIONS[0],
            (*schema.MIGRATIONS[1], "INSERT INTO nonexistent VALUES (1)"),
            *schema.MIGRATIONS[2:],
        )),
        pytest.raises(sqlite3.OperationalError, match="nonexistent"),
    ):
        Store(store.settings).open()
    backup = path.with_name("library.db.pre-migration")
    assert before == _summary(backup) == _summary(path)
    with schema.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        found = db.execute("SELECT name FROM sqlite_master WHERE name='checkpoint'")
        assert found.fetchone() is None
    for _ in range(2):
        reopened = Store(store.settings)
        reopened.open()
        reopened.close()
        assert before == _summary(path)
        assert not backup.exists()
        with schema.connect(path) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == schema.VERSION
            plan = db.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM blocks "
                "WHERE revision=? AND unit=? AND parent=?", ("r", "u", "p"),
            ).fetchone()
            assert "parent=?" in plan[3]


def test_current_database_gets_parent_index_without_upgrade(store: Store) -> None:
    store.close()
    with schema.connect(store.path, write=True) as db:
        db.execute("DROP INDEX blocks_parent")
    reopened = Store(store.settings)
    reopened.open()
    reopened.close()
    with schema.connect(store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == schema.VERSION
        columns = [row[2] for row in db.execute("PRAGMA index_info(blocks_parent)")]
        assert columns == ["revision", "unit", "parent"]


def test_newer_database_unchanged(store: Store) -> None:
    store.close()
    with schema.connect(store.path, write=True) as db:
        db.execute("PRAGMA user_version=99999")
    previous = digest(store.path.read_bytes())
    with pytest.raises(LibraryError, match="UNSUPPORTED_SCHEMA"):
        Store(store.settings).open()
    assert digest(store.path.read_bytes()) == previous


@pytest.mark.parametrize("missing", ["db", "head", "marker", "mismatch"])
def test_never_reinitialize(store: Store, missing: str) -> None:
    store.close()
    settings = store.settings
    marker = settings.control / "store.json"
    if missing == "mismatch":
        marker.write_bytes(canonical({"store_id": "0" * 32}))
    else:
        {"db": store.path, "head": settings.head, "marker": marker}[missing].unlink()
    with pytest.raises(LibraryError, match="LIBRARY_ID_MISMATCH"):
        Store(settings).open()


def test_owner_and_instance(store: Store, owner: Principal) -> None:
    readonly = replace(owner, purpose="read_only")
    assert store.metadata(owner) == store.metadata(readonly)
    owner.require(store.id, write=True)
    with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
        readonly.require(store.id, write=True)
    for denied in (
        replace(owner, owner_id="other"), replace(owner, library_id="other"),
        replace(owner, purpose="worker"),
    ):
        with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
            store.metadata(denied)
    with pytest.raises(LibraryError, match="LIBRARY_ALREADY_OPEN"):
        Store(store.settings).open()


def test_roots(settings: LibrarySettings, tmp_path: Path) -> None:
    values = settings.model_dump()
    for invalid in (settings.db_root / "child", settings.config_root, tmp_path):
        with pytest.raises(ValidationError):
            LibrarySettings(**{**values, "library_root": invalid})
    settings.db_root.mkdir()
    settings.library_root.symlink_to(settings.db_root)
    with pytest.raises(ValueError, match="符号链接"):
        Store(settings).open()


def test_auth_disabled(
    settings: LibrarySettings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path / "out", StorageArea.UPLOADS: tmp_path / "in",
    })
    monkeypatch.delenv("DOCRESTORE_API_TOKEN", raising=False)
    monkeypatch.setenv("DOCRESTORE_ALLOW_INSECURE", "1")
    monkeypatch.setenv("DOCRESTORE_ENABLE_LIBRARY", "1")
    monkeypatch.setenv("DOCRESTORE_DB_ROOT", str(settings.db_root))
    monkeypatch.setenv("DOCRESTORE_CONFIG_ROOT", str(settings.config_root))
    monkeypatch.setenv("DOCRESTORE_LIBRARY_ROOT", str(settings.library_root))
    monkeypatch.setenv("DOCRESTORE_BIND_HOST", "127.0.0.1")
    config = PipelineConfig(db_path=str(settings.db_root / "docrestore.db"))
    with (
        patch("docrestore.api.auth.configure_auth"),
        patch("docrestore.api.app.is_auth_required", return_value=False),
        pytest.raises(LibraryError, match="LIBRARY_AUTH_REQUIRED"),
    ):
        create_app(config, storage=storage, auto_configure=False)
    assert not settings.database.exists()


def test_unrelated_backup_survives_restart(store: Store) -> None:
    store.close()
    other = store.path.with_name("library.db.pre-migration")
    marker = b"foreign"
    other.write_bytes(marker)
    with pytest.raises(sqlite3.DatabaseError):
        Store(store.settings).open()
    assert other.read_bytes() == marker


def test_stale_initialization_record_does_not_create_missing_db(store: Store) -> None:
    store.close()
    cfg = store.settings
    marker = cfg.control / "store.json"
    (cfg.config_root / "library-init.json").write_bytes(marker.read_bytes())
    cfg.database.unlink()
    with pytest.raises(LibraryError, match="LIBRARY_ID_MISMATCH"):
        Store(cfg).open()
    assert not cfg.database.exists()


@pytest.mark.parametrize("drop_db", [False, True])
def test_stale_initialization_record_cannot_replace_lost_checkpoint(
    store: Store, drop_db: bool,
) -> None:
    store.close()
    cfg = store.settings
    marker = cfg.control / "store.json"
    (cfg.config_root / "library-init.json").write_bytes(marker.read_bytes())
    cfg.head.unlink()
    if drop_db:
        cfg.database.unlink()
    with pytest.raises(LibraryError, match="LIBRARY_ID_MISMATCH"):
        Store(cfg).open()
    assert not cfg.head.exists()
    assert cfg.database.exists() != drop_db


def test_interrupted_initialization(settings: LibrarySettings) -> None:
    with (
        patch(
            "docrestore.library.store.rename_noreplace", side_effect=InterruptedError
        ),
        pytest.raises(InterruptedError),
    ):
        Store(settings).open()
    assert not settings.database.exists()
    instance = Store(settings)
    instance.open()
    instance.close()
    assert settings.database.exists()
    assert not (settings.config_root / "library-init.json").exists()


def test_resume_before_first_checkpoint(settings: LibrarySettings) -> None:
    def interrupt(path: Path, payload: bytes) -> None:
        if path == settings.head:
            raise InterruptedError
        publish(path, payload)

    with (
        patch("docrestore.library.store.publish", interrupt),
        pytest.raises(InterruptedError),
    ):
        Store(settings).open()
    assert settings.database.exists()
    assert not settings.head.exists()
    instance = Store(settings)
    instance.open()
    instance.close()
    assert settings.head.exists()
    assert not (settings.config_root / "library-init.json").exists()
