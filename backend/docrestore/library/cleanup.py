# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""撤回暂存权限后回收，失败只保留操作 ID、进度与可重试原因。"""

from __future__ import annotations

import logging
import sqlite3

from .contracts import LibraryError, Principal, canonical, digest
from .decisions import key_hash, record, replay
from .files import read_file
from .objects import MAX_OBJECT
from .schema import connect
from .stage_views import operation_info
from .staging import active, fail_operation, retire
from .store import Store

logger = logging.getLogger(__name__)


def settle_objects(
    store: Store, db: sqlite3.Connection, holder: str, *, stage: bool,
) -> tuple[int, str | None]:
    """两种撤回共用同一套实物和授权判定。只清掉本项已核实的摘要。"""
    table, column = (
        ("stage_cleanup", "stage") if stage else ("pending_objects", "source")
    )
    now = store.clock()
    rows = db.execute(
        f"""SELECT p.digest,o.state,o.size,
        EXISTS(SELECT 1 FROM refs f WHERE f.digest=p.digest
        AND (f.expires IS NULL OR f.expires>?) AND (
          (f.scope='revision' AND EXISTS (
            SELECT 1 FROM revisions r JOIN artifacts a ON r.id=a.revision
            WHERE r.id=f.holder AND a.ref=f.id AND a.digest=f.digest
            AND NOT EXISTS (SELECT 1 FROM restrictions WHERE source=r.source)))
          OR (f.scope='stage' AND EXISTS (
            SELECT 1 FROM stages WHERE id=f.holder AND outcome IS NULL AND expires>?))
          OR (f.scope='upload' AND EXISTS (
            SELECT 1 FROM uploads WHERE id=f.holder AND expires>?))
        )) AS shared
        FROM {table} p LEFT JOIN objects o ON p.digest=o.digest
        WHERE p.{column}=?""",  # noqa: S608 仅按布尔值选择固定表名和列名
        (now, now, now, holder),
    ).fetchall()
    shared = 0
    busy = False
    failed = False
    for row in rows:
        sha256 = row["digest"]
        try:
            path = store.objects.object_path(sha256)
            if row["shared"] and row["state"] == "ready":
                data = read_file(path, MAX_OBJECT)
                if len(data) != row["size"] or digest(data) != sha256:
                    failed = True
                    continue
                shared += 1
            elif row["state"] == "ready":
                busy = True
                continue
            elif row["state"] or path.exists() or path.is_symlink():
                failed = True
                continue
        except (LibraryError, OSError):
            failed = True
            continue
        db.execute(
            f"DELETE FROM {table} WHERE {column}=? AND digest=?",  # noqa: S608
            (holder, sha256),
        )
    reason = "CLEANUP_BUSY" if busy else None
    return shared, "CLEANUP_FAILED" if failed else reason


def _settle_stages(store: Store, db: sqlite3.Connection) -> None:
    rows = db.execute(
        "SELECT id,outcome FROM stages WHERE state='discarding'"
    ).fetchall()
    for stage, outcome in rows:
        _, error = settle_objects(store, db, stage, stage=True)
        completed = "admitted" if outcome == "admitted" else "deleted"
        db.execute(
            "UPDATE stages SET state=?,error=? WHERE id=?",
            ("discarding" if error else completed, error, stage),
        )


def sweep(store: Store) -> None:
    """扫描时刻只推进未完成的清理。读路径直接检查期限。"""
    with store.lock:
        with connect(store.path, write=True) as db:
            now = store.clock()
            for (operation,) in db.execute(
                "SELECT id FROM operations WHERE state='preparing' AND deadline<=?",
                (now,),
            ).fetchall():
                fail_operation(db, operation, "LEASE_EXPIRED")
            expired = db.execute(
                "SELECT id FROM stages WHERE outcome IS NULL AND expires<=?", (now,),
            ).fetchall()
            for row in expired:
                retire(db, row[0], "expired", now)
            db.execute("DELETE FROM cursors WHERE expires<=?", (now,))
        try:
            store.objects.collect()
        except (OSError, LibraryError, sqlite3.Error) as exc:
            logger.warning("资料库对象回收未完成，错误类型 %s", type(exc).__name__)
        with connect(store.path, write=True) as db:
            _settle_stages(store, db)


def retry(store: Store, principal: Principal, operation: str) -> dict[str, object]:
    info = operation_info(store, principal, operation)
    if info["state"] not in ("expired", "discarding"):
        raise LibraryError("STAGE_CLOSED")
    sweep(store)
    return operation_info(store, principal, operation)


def discard(
    store: Store, principal: Principal, stage: str, key: str | None,
) -> dict[str, object]:
    principal.require(store.id, write=True)
    owner = principal.owner_id
    hashed = key_hash(key)
    fingerprint = digest(canonical(stage))
    with store.transaction(write=True) as db:
        previous = replay(db, owner, "discard", hashed, fingerprint)
        if previous:
            operation = str(previous["operation_id"])
        else:
            row = active(db, owner, stage, store.clock())
            operation = row["op"]
            retire(db, stage, "discarded", store.clock())
            record(db, owner, "discard", hashed, fingerprint, stage,
                   {"operation_id": operation})
    sweep(store)
    return operation_info(store, principal, operation)
