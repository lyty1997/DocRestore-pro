# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""同库决定去重与游标。仅保存请求摘要、结果标识和排序位置。"""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated

from pydantic import Field

from .contracts import LibraryError, Principal, canonical, digest, new_id

Key = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[!-~]+$")]


def key_hash(key: str | None) -> str:
    return digest((key if key is not None else new_id()).encode())


def replay(
    db: sqlite3.Connection, owner: str, operation: str, key: str, fingerprint: str,
) -> dict[str, object] | None:
    row = db.execute(
        """SELECT fingerprint,result FROM receipts
        WHERE owner=? AND operation=? AND key_hash=?""",
        (owner, operation, key),
    ).fetchone()
    if row is None:
        return None
    if row[0] != fingerprint:
        raise LibraryError("IDEMPOTENCY_CONFLICT")
    result: dict[str, object] = json.loads(row[1])
    return result


def record(
    db: sqlite3.Connection, owner: str, operation: str, key: str,
    fingerprint: str, stage: str, result: dict[str, object],
) -> None:
    db.execute(
        "INSERT INTO receipts VALUES(?,?,?,?,?,?)",
        (owner, operation, key, fingerprint, stage, canonical(result).decode()),
    )


def page_position(
    db: sqlite3.Connection, principal: Principal, scope: str, cursor: str | None,
    now: float,
) -> tuple[float, str]:
    if cursor is None:
        return float("inf"), ""
    row = db.execute(
        """SELECT created,last_id FROM cursors JOIN library
        ON cursors.visibility=library.visibility
        WHERE id=? AND owner=? AND scope=? AND expires>? AND store_id=?""",
        (cursor, principal.owner_id, scope, now, principal.library_id),
    ).fetchone()
    if not row:
        raise LibraryError("INVALID_CURSOR", 409)
    return row[0], row[1]


def next_page(
    db: sqlite3.Connection, principal: Principal, scope: str, created: float,
    last_id: str, now: float,
) -> str:
    token = new_id()
    db.execute(
        """INSERT INTO cursors
        SELECT ?,?,?,visibility,?,?,? FROM library WHERE store_id=?""",
        (token, principal.owner_id, scope, created, last_id, now + 3600,
         principal.library_id),
    )
    return token
