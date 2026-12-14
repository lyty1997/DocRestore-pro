# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""单一来源的受控本机只读上下文。尚无对外发证入口。"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

from .contracts import LibraryError, Principal, new_id
from .journal import Change, apply_limit
from .schema import connect
from .store import Store


def scope(db: sqlite3.Connection, principal: Principal, now: float) -> str | None:
    if principal.purpose == "workbench":
        return None
    found = db.execute(
        """SELECT g.source FROM grants g JOIN sources s ON g.source=s.id
        WHERE g.id=? AND g.owner=? AND s.library=? AND g.expires>?
        AND NOT EXISTS (SELECT 1 FROM restrictions r WHERE r.source=g.source)""",
        (principal.grant_id, principal.owner_id, principal.library_id, now),
    ).fetchone()
    if not found or principal.purpose != "read_only" or not principal.local:
        raise LibraryError("LIBRARY_NOT_FOUND", 404)
    return str(found[0])


def require_scope(
    db: sqlite3.Connection, principal: Principal, source: str, now: float,
) -> None:
    permitted = scope(db, principal, now)
    if permitted is not None and permitted != source:
        raise LibraryError("LIBRARY_NOT_FOUND", 404)


def authorize(
    store: Store, principal: Principal, source: str, *, seconds: int = 60,
) -> Principal:
    principal.require(store.id, write=True)
    if not 0 < seconds <= 3600 or not principal.local:
        raise LibraryError("LIBRARY_NOT_FOUND", 404)
    grant = new_id()
    with store.lock, connect(store.path, write=True) as db:
        store.journal.guard(db)
        created = db.execute(
            """INSERT INTO grants SELECT ?,id,owner,? FROM sources
            WHERE id=? AND owner=? AND library=?
            AND NOT EXISTS (SELECT 1 FROM restrictions WHERE source=?)""",
            (grant, store.clock() + seconds, source, principal.owner_id,
             store.id, source),
        )
        if not created.rowcount:
            raise LibraryError("LIBRARY_NOT_FOUND", 404)
    return replace(principal, purpose="read_only", grant_id=grant)


def _revoke(store: Store, principal: Principal, grant: Principal) -> None:
    """撤销该来源已发的受控范围，不转移所有权，不移除任何用户版本。"""
    principal.require(store.id, write=True)
    grant.require(store.id)
    with store.lock:
        with connect(store.path, write=True) as db:
            store.journal.guard(db)
            source = scope(db, grant, store.clock())
            if source is None:
                raise LibraryError("LIBRARY_NOT_FOUND", 404)
            change = Change(source=source, operation=new_id(), kind="revoke")
            store.journal.intent(db, change)
            apply_limit(db, change, store.clock(), "revoke")
        store.reconcile()


async def revoke(store: Store, principal: Principal, grant: Principal) -> None:
    async with store.delivery:
        await store.run(_revoke, store, principal, grant)
