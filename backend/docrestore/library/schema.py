# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""按版本顺序执行加表迁移，使用显式事务保留旧库。"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .contracts import LibraryError, canonical, new_id
from .files import regular, sync_dir
from docrestore.runtime._atomic import rename_noreplace

# 每个版本只能增加新表和索引。变更旧记录须另写带前后校验的迁移。
_BLOCKS_PARENT = (
    "CREATE INDEX IF NOT EXISTS blocks_parent ON blocks(revision,unit,parent)"
)
MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE library (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            store_id TEXT NOT NULL UNIQUE,
            visibility INTEGER NOT NULL DEFAULT 1 CHECK(visibility>0)
        )""",
    ),
    (
        """CREATE TABLE checkpoint (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            sequence INTEGER NOT NULL CHECK(sequence>=0),
            digest TEXT NOT NULL
        )""",
        "INSERT INTO checkpoint VALUES(1,0,'')",
    ),
    (
        """CREATE TABLE objects (
            digest TEXT PRIMARY KEY NOT NULL CHECK(length(digest)=64),
            size INTEGER NOT NULL CHECK(size>=0),
            state TEXT NOT NULL CHECK(state IN ('ready','collecting'))
        )""",
        """CREATE TABLE leases (
            token TEXT PRIMARY KEY NOT NULL,
            expected INTEGER NOT NULL CHECK(expected>=0),
            digest TEXT, expires REAL NOT NULL, identity TEXT
        )""",
        """CREATE TABLE refs (
            id TEXT PRIMARY KEY NOT NULL,
            digest TEXT NOT NULL REFERENCES objects(digest),
            scope TEXT NOT NULL, holder TEXT NOT NULL, role TEXT NOT NULL,
            expires REAL
        )""",
        "CREATE INDEX refs_object ON refs(digest)",
        "CREATE INDEX refs_holder ON refs(scope,holder)",
    ),
    (
        """CREATE TABLE uploads (
            id TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL,
            descriptor TEXT NOT NULL, expires REAL NOT NULL
        )""",
    ),
    (
        """CREATE TABLE operations (
            id TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL,
            batch TEXT NOT NULL, ordinal INTEGER NOT NULL CHECK(ordinal>=0),
            created REAL NOT NULL, deadline REAL NOT NULL, days INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN
                ('preparing','failed','published','dismissed')),
            kind TEXT NOT NULL, descriptor TEXT, reason TEXT,
            key_hash TEXT NOT NULL, fingerprint TEXT NOT NULL,
            UNIQUE(owner,key_hash)
        )""",
        "CREATE INDEX operations_owner ON operations(owner,created,id)",
        """CREATE TABLE stages (
            id TEXT PRIMARY KEY NOT NULL,
            op TEXT NOT NULL UNIQUE REFERENCES operations(id),
            state TEXT NOT NULL CHECK(state IN
                ('pending','exported','isolated','discarding','deleted','admitted')),
            version INTEGER NOT NULL, published REAL NOT NULL, expires REAL NOT NULL,
            name TEXT, snapshot TEXT, policy TEXT, manifest TEXT,
            outcome TEXT, error TEXT, CHECK(expires>published)
        )""",
        "CREATE INDEX stages_expiry ON stages(expires,state)",
        """CREATE TABLE stage_units (
            stage TEXT NOT NULL REFERENCES stages(id),
            ordinal INTEGER NOT NULL CHECK(ordinal>=0),
            payload TEXT NOT NULL, PRIMARY KEY(stage,ordinal)
        )""",
        """CREATE TABLE receipts (
            owner TEXT NOT NULL, operation TEXT NOT NULL, key_hash TEXT NOT NULL,
            fingerprint TEXT NOT NULL, stage TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY(owner,operation,key_hash)
        )""",
        """CREATE UNIQUE INDEX admitted_once ON receipts(stage)
            WHERE operation='admit'""",
        """CREATE TABLE cursors (
            id TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL,
            scope TEXT NOT NULL, visibility INTEGER NOT NULL,
            created REAL NOT NULL, last_id TEXT NOT NULL, expires REAL NOT NULL
        )""",
    ),
    (
        """CREATE TABLE collections (
            id TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL,
            library TEXT NOT NULL REFERENCES library(store_id),
            name TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0)
        )""",
        """CREATE TABLE sources (
            id TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL,
            library TEXT NOT NULL REFERENCES library(store_id),
            name TEXT NOT NULL, created REAL NOT NULL,
            current_revision_id TEXT NOT NULL, generation INTEGER NOT NULL,
            FOREIGN KEY(current_revision_id,id) REFERENCES revisions(id,source)
                DEFERRABLE INITIALLY DEFERRED
        )""",
        """CREATE TABLE revisions (
            id TEXT PRIMARY KEY NOT NULL,
            source TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            parent TEXT, created REAL NOT NULL, metadata TEXT NOT NULL,
            fingerprint TEXT NOT NULL, facets TEXT NOT NULL,
            UNIQUE(id,source),
            FOREIGN KEY(parent,source) REFERENCES revisions(id,source)
                DEFERRABLE INITIALLY DEFERRED
        )""",
        "CREATE INDEX revision_list ON revisions(source,created,id)",
        """CREATE TABLE memberships (
            source TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            collection TEXT NOT NULL REFERENCES collections(id),
            PRIMARY KEY(source,collection)
        )""",
        """CREATE TABLE units (
            id TEXT PRIMARY KEY NOT NULL,
            revision TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL CHECK(ordinal>=0),
            payload TEXT NOT NULL, reading_version INTEGER NOT NULL,
            line_starts TEXT NOT NULL,
            UNIQUE(revision,ordinal), UNIQUE(revision,id)
        )""",
        """CREATE TABLE artifacts (
            revision TEXT NOT NULL, unit TEXT NOT NULL,
            ref TEXT PRIMARY KEY NOT NULL REFERENCES refs(id),
            role TEXT NOT NULL, digest TEXT NOT NULL,
            FOREIGN KEY(revision,unit) REFERENCES units(revision,id) ON DELETE CASCADE
        )""",
        """CREATE TABLE blocks (
            id TEXT PRIMARY KEY NOT NULL, revision TEXT NOT NULL, unit TEXT NOT NULL,
            position INTEGER NOT NULL, parent TEXT, payload TEXT NOT NULL,
            UNIQUE(revision,position), UNIQUE(revision,unit,id),
            FOREIGN KEY(revision,unit) REFERENCES units(revision,id) ON DELETE CASCADE,
            FOREIGN KEY(revision,unit,parent) REFERENCES blocks(revision,unit,id)
                DEFERRABLE INITIALLY DEFERRED
        )""",
        _BLOCKS_PARENT,
        """CREATE TABLE anchors (
            id TEXT PRIMARY KEY NOT NULL, revision TEXT NOT NULL, unit TEXT NOT NULL,
            block TEXT NOT NULL, ordinal INTEGER NOT NULL,
            payload TEXT NOT NULL, UNIQUE(block,ordinal),
            FOREIGN KEY(revision,unit,block)
                REFERENCES blocks(revision,unit,id) ON DELETE CASCADE
        )""",
        """CREATE TABLE jobs (
            id TEXT PRIMARY KEY NOT NULL, source TEXT NOT NULL,
            revision TEXT NOT NULL, generation INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('fulltext','suggestion','vector')),
            config TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL CHECK(state IN
                ('waiting','claimed','failed','complete','superseded')),
            lease TEXT UNIQUE, deadline REAL, reason TEXT,
            UNIQUE(revision,kind,config,generation),
            FOREIGN KEY(revision,source) REFERENCES revisions(id,source)
                ON DELETE CASCADE
        )""",
        """CREATE TABLE restrictions (
            source TEXT PRIMARY KEY NOT NULL, operation TEXT NOT NULL UNIQUE,
            reason TEXT NOT NULL, effective REAL NOT NULL,
            visibility INTEGER NOT NULL, state TEXT NOT NULL,
            error TEXT
        )""",
    ),
    (
        """CREATE TABLE grants (
            id TEXT PRIMARY KEY NOT NULL,
            source TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            owner TEXT NOT NULL, expires REAL NOT NULL
        )""",
        """CREATE TABLE erasures (
            source TEXT PRIMARY KEY NOT NULL REFERENCES restrictions(source),
            expected TEXT NOT NULL, shared INTEGER NOT NULL DEFAULT 0
        )""",
        """CREATE TABLE pending_objects (
            source TEXT NOT NULL REFERENCES erasures(source),
            digest TEXT NOT NULL, PRIMARY KEY(source,digest)
        )""",
    ),
    (
        """CREATE TABLE storage_generation (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            token TEXT NOT NULL CHECK(length(token)=32)
        )""",
        """CREATE TABLE backup_runs (
            id TEXT PRIMARY KEY NOT NULL, folder_identity TEXT NOT NULL
        )""",
    ),
    (
        """CREATE TABLE stage_cleanup (
            stage TEXT NOT NULL REFERENCES stages(id),
            digest TEXT NOT NULL, PRIMARY KEY(stage,digest)
        )""",
        # 旧版待清理的暂存已清空原清单，保守核对所有仍无主的对象。
        """INSERT INTO stage_cleanup
            SELECT s.id,o.digest FROM stages s CROSS JOIN objects o
            WHERE s.state='discarding' AND NOT EXISTS (
                SELECT 1 FROM refs r WHERE r.digest=o.digest
            )""",
    ),
)
VERSION = len(MIGRATIONS)


@contextmanager
def connect(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """每次独立连接，不允许库丢失时自动重建。"""
    regular(path)
    with closing(sqlite3.connect(
        path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=5,
    )) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()


def check_integrity(db: sqlite3.Connection) -> None:
    if (
        db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or db.execute("PRAGMA foreign_key_check").fetchone() is not None
    ):
        raise LibraryError("LIBRARY_DATABASE_INVALID", 503)


def _summary(
    db: sqlite3.Connection, tables: tuple[str, ...],
) -> dict[str, tuple[int, str]]:
    result: dict[str, tuple[int, str]] = {}
    for table in tables:
        # 名称来自本模块的建表语句，不接收请求或外部 SQL 片段。
        checksum = hashlib.sha256()
        count = 0
        for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid"):  # noqa: S608
            checksum.update(canonical(list(row)))
            count += 1
        result[table] = count, checksum.hexdigest()
    return result


def tables_at(version: int) -> tuple[str, ...]:
    return tuple(
        sql.split()[2] for migration in MIGRATIONS[:version]
        for sql in migration if sql.startswith("CREATE TABLE ")
    )


def require_initial_database(path: Path, store_id: str) -> None:
    """仅首个终点尚未发布的空初始库可以继续初建。"""
    with connect(path) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not 2 <= version <= VERSION or not db.execute(
            """SELECT 1 FROM library JOIN checkpoint USING(singleton)
            WHERE store_id=? AND visibility=1 AND sequence=0 AND digest=''""",
            (store_id,),
        ).fetchone():
            raise LibraryError("LIBRARY_ID_MISMATCH", 503)
        for table in tables_at(version):
            if table not in ("library", "checkpoint") and db.execute(
                f"SELECT 1 FROM {table} LIMIT 1"  # noqa: S608 来自固定建表语句
            ).fetchone():
                raise LibraryError("LIBRARY_ID_MISMATCH", 503)


def _backup(path: Path, target: Path) -> None:
    temporary = target.with_name(f".migration-{new_id()}")
    temporary.touch(mode=0o600, exist_ok=False)
    try:
        with (
            closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(temporary)) as backup,
        ):
            source.backup(backup)
            check_integrity(backup)
        rename_noreplace(temporary, target)
        sync_dir(target.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _apply(db: sqlite3.Connection, version: int, store_id: str) -> None:
    for number in range(version + 1, VERSION + 1):
        original = tables_at(number - 1)
        before = _summary(db, original)
        for sql in MIGRATIONS[number - 1]:
            db.execute(sql)
        if number == 1:
            db.execute("INSERT INTO library VALUES(1,?,1)", (store_id,))
        if _summary(db, original) != before:
            raise LibraryError("LIBRARY_MIGRATION_MISMATCH", 503)
        check_integrity(db)
        db.execute(f"PRAGMA user_version={number}")


def _check_existing_backup(path: Path, store_id: str, version: int) -> None:
    """只认同库旧版且通过完整性检查的迁移副本。"""
    regular(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        check_integrity(db)
        previous = db.execute("PRAGMA user_version").fetchone()[0]
        row = db.execute("SELECT store_id FROM library WHERE singleton=1").fetchone()
        if (
            not row or row[0] != store_id or not 0 < previous < VERSION
            or previous > version
        ):
            raise LibraryError("LIBRARY_MIGRATION_MISMATCH", 503)


def migrate(path: Path, store_id: str, *, create: bool = False) -> None:
    """从带原记录的任意支持版本升级。版本过高或身份异常时禁止写。"""
    if create:
        path.touch(mode=0o600, exist_ok=False)
    backup = path.with_name(path.name + ".pre-migration")
    with connect(path) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not 0 <= version <= VERSION or (not create and version == 0):
            raise LibraryError("UNSUPPORTED_SCHEMA", 422)
        if version:
            row = db.execute(
                "SELECT store_id FROM library WHERE singleton=1"
            ).fetchone()
            if not row or row[0] != store_id:
                raise LibraryError("LIBRARY_ID_MISMATCH", 503)
            check_integrity(db)
    if backup.exists():
        _check_existing_backup(backup, store_id, version)
    elif 0 < version < VERSION:
        _backup(path, backup)
    with connect(path, write=True) as db:
        if version < VERSION:
            _apply(db, version, store_id)
        # 仅补查询索引，不改变行格式和备份版本，既有正式备份仍可恢复。
        db.execute(_BLOCKS_PARENT)
    if version < VERSION:
        sync_dir(path.parent)
    if backup.exists():
        regular(backup)
        backup.unlink()
        sync_dir(path.parent)
