# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""受控本机消费者。认领和回写只操作状态，不运行索引算法或发布建议。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .contracts import Contract, LibraryError, Principal, canonical, digest, new_id
from .decisions import key_hash, record, replay
from .journal import Id
from .revisions import schedule
from .schema import connect
from .sources import visible
from .store import Store

Kind = Literal["fulltext", "suggestion"]
ATTEMPTS = 3
SECONDS = 60


@dataclass(frozen=True, slots=True)
class Lease:
    id: str
    token: str
    source: str
    revision: str
    generation: int
    kind: Kind
    config: str
    attempt: int


def claim(store: Store, kind: Kind) -> Lease | None:
    if kind not in ("fulltext", "suggestion"):
        raise LibraryError("JOB_DISABLED")
    with store.lock, connect(store.path, write=True) as db:
        store.journal.guard(db)
        now = store.clock()
        db.execute(
            """UPDATE jobs SET state='failed',lease=NULL,deadline=NULL,
            reason='LEASE_EXPIRED' WHERE state='claimed' AND deadline<=?""", (now,),
        )
        row = db.execute(
            """SELECT j.* FROM jobs j JOIN sources s
            ON s.id=j.source AND s.current_revision_id=j.revision
            WHERE j.kind=? AND j.config='local-v1' AND j.state IN ('waiting','failed')
            AND j.attempt<? AND NOT EXISTS
            (SELECT 1 FROM restrictions r WHERE r.source=s.id)
            ORDER BY j.attempt,j.rowid LIMIT 1""", (kind, ATTEMPTS),
        ).fetchone()
        if not row:
            return None
        token = new_id()
        db.execute(
            """UPDATE jobs SET state='claimed',attempt=attempt+1,
            lease=?,deadline=?,reason=NULL WHERE id=?""",
            (token, now + SECONDS, row["id"]),
        )
        return Lease(
            row["id"], token, row["source"], row["revision"], row["generation"],
            kind, row["config"], row["attempt"] + 1,
        )


def finish(store: Store, job: Lease, *, succeeded: bool) -> None:
    """按当前版及确切认领代次有条件提交。旧任务不改写新一轮结果。"""
    with store.lock, connect(store.path, write=True) as db:
        store.journal.guard(db)
        changed = db.execute(
            """UPDATE jobs SET state=?,lease=NULL,deadline=NULL,reason=?
            WHERE id=? AND source=? AND revision=? AND generation=? AND kind=?
            AND config=? AND attempt=? AND lease=? AND deadline>? AND state='claimed'
            AND EXISTS (SELECT 1 FROM sources WHERE id=jobs.source
            AND current_revision_id=jobs.revision)
            AND NOT EXISTS (SELECT 1 FROM restrictions WHERE source=jobs.source)""",
            ("complete" if succeeded else "failed",
             None if succeeded else "CONTROLLED_FAILURE",
             job.id, job.source, job.revision, job.generation, job.kind, job.config,
             job.attempt, job.token, store.clock()),
        )
        if not changed.rowcount:
            raise LibraryError("LEASE_REVOKED")


class Reindex(Contract):
    expected_revision_id: Id


def reindex(
    store: Store, principal: Principal, source: str, request: Reindex, key: str,
) -> dict[str, object]:
    principal.require(store.id, write=True)
    hashed = key_hash(key)
    revision = request.expected_revision_id
    fingerprint = digest(canonical([source, revision]))
    with store.lock, connect(store.path, write=True) as db:
        store.journal.guard(db)
        row = visible(db, principal, source)
        previous = replay(db, principal.owner_id, "reindex", hashed, fingerprint)
        if previous:
            return previous
        if row["current_revision_id"] != revision:
            raise LibraryError("REVISION_CHANGED")
        generation = row["generation"] + 1
        db.execute("UPDATE sources SET generation=? WHERE id=?", (generation, source))
        schedule(db, source, revision, generation, ("fulltext",))
        result: dict[str, object] = {
            "state": "waiting", "revision_id": revision, "generation": generation,
        }
        record(db, principal.owner_id, "reindex", hashed, fingerprint, source, result)
        return result
