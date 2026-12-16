# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""操作、发布与停读。提交前不写入来源、工作队列或派生索引。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field

from .candidate import Attempt, Candidate, Unit
from .contracts import Contract, LibraryError, Principal, canonical, digest, new_id
from .decisions import key_hash
from .delivery import TaskInput
from .objects import LEASE_SECONDS, Holder, drop_refs, transfer
from .reading import freeze_readings
from .schema import connect
from .store import Store
from .text import TextInput, UploadInput, Uploaded, claim_upload

DAY = 86_400
Group = Literal["preparing", "pending", "exported", "isolated", "cleanup"]


class Options(Contract):
    retention_days: int = Field(default=30, ge=1, le=3_652_059)
    batch_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,80}$")
    ordinal: int = Field(default=0, ge=0, le=2_147_483_647)


class Paste(Options, TextInput):
    pass


class Upload(Options, UploadInput):
    pass


class Delivered(Options, TaskInput):
    pass


Submission = Paste | Upload | Delivered


def timestamp(clock: float) -> str:
    try:
        return datetime.fromtimestamp(clock, UTC).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        raise LibraryError("INVALID_RETENTION", 422) from None


def attempt_for(operation: str) -> Attempt:
    return Attempt(operation_id=operation, item_id=operation)


def _lookup(
    db: sqlite3.Connection, owner: str, key: str, fingerprint: str,
) -> str | None:
    row = db.execute(
        "SELECT id,fingerprint FROM operations WHERE owner=? AND key_hash=?",
        (owner, key),
    ).fetchone()
    if row is not None:
        if row[1] != fingerprint:
            raise LibraryError("IDEMPOTENCY_CONFLICT")
        return str(row[0])
    return None


def reserve(
    store: Store, principal: Principal, request: Submission, key: str | None,
) -> str:
    """输入和操作同时变得可发现。上传的认领和登记共用写事务。"""
    principal.require(store.id, write=True)
    fingerprint = digest(canonical(request.model_dump()))
    hashed = key_hash(key)
    owner = principal.owner_id
    operation = new_id()
    attempt = attempt_for(operation)
    with store.lock:
        with store.transaction() as db:
            existing = _lookup(db, owner, hashed, fingerprint)
            if existing:
                return existing
        timestamp(store.clock() + request.retention_days * DAY)
        descriptor: Uploaded | TaskInput
        if isinstance(request, Paste):
            ref = store.objects.put(attempt.holder, "original", request.body.encode())
            descriptor = Uploaded(
                name=request.name, format=request.format, ref=ref,
                origin=request.origin, policy=request.processing_policy,
                encoding="utf-8",
            )
        try:
            with store.transaction(write=True) as db:
                if isinstance(request, Upload):
                    descriptor = claim_upload(db, store, principal, request, attempt)
                elif isinstance(request, Delivered):
                    descriptor = TaskInput.model_validate(
                        request.model_dump(exclude=set(Options.model_fields))
                    )
                now = store.clock()
                db.execute(
                    """INSERT INTO operations VALUES(
                    ?,?,?,?,?,?,?,'preparing',?,?,NULL,?,?)""",
                    (operation, owner, request.batch_id or operation,
                     request.ordinal, now, now + LEASE_SECONDS,
                     request.retention_days, request.kind,
                     descriptor.model_dump_json(), hashed, fingerprint),
                )
        except Exception:
            if isinstance(request, Paste):
                store.objects.release(attempt.holder)
            raise
    return operation


def input_for(
    store: Store, operation: str,
) -> tuple[str, Uploaded | TaskInput] | None:
    """单一工作进程内同一项只认领一次。重启后舍去上次尚未提交的产物。"""
    with store.transaction(write=True) as db:
        row = db.execute(
            """SELECT * FROM operations WHERE id=? AND state='preparing'
            AND owner='owner'""", (operation,),
        ).fetchone()
        if row is None:
            return None
        if row["deadline"] <= store.clock():
            raise LibraryError("LEASE_EXPIRED")
        kind = row["kind"]
        holder = attempt_for(operation).holder
        if kind == "task_result":
            drop_refs(db, holder)
            return kind, TaskInput.model_validate_json(row["descriptor"])
        record = Uploaded.model_validate_json(row["descriptor"])
        db.execute(
            "DELETE FROM refs WHERE scope=? AND holder=? AND id<>?",
            (holder.scope, holder.id, record.ref.id),
        )
        return kind, record


def publish_stage(store: Store, candidate: Candidate) -> str:
    candidate = freeze_readings(store, candidate)
    attempt = candidate.attempt
    holder = attempt.holder
    stage = new_id()
    manifest = candidate.model_dump_json(exclude={"units"})
    snapshot = candidate.snapshot
    units = [(stage, i, u.model_dump_json()) for i, u in enumerate(candidate.units)]
    with store.lock:
        for ref in candidate.refs:
            store.objects.read(holder, ref)
        with store.transaction(write=True) as db:
            row = db.execute(
                """SELECT days,deadline FROM operations
                WHERE id=? AND state='preparing'""", (attempt.operation_id,),
            ).fetchone()
            if row is None:
                raise LibraryError("LEASE_EXPIRED")
            target = Holder("stage", stage)
            for ref in candidate.refs:
                transfer(db, ref, holder, target)
            now = store.clock()
            if now >= row["deadline"]:
                raise LibraryError("LEASE_EXPIRED")
            expires = now + DAY * row["days"]
            timestamp(expires)
            state = "isolated" if candidate.decision.isolated else "pending"
            db.execute(
                """INSERT INTO stages VALUES(?,?,?,1,?,?,?,?,?,?,NULL,NULL)""",
                (stage, attempt.operation_id, state, now, expires, candidate.name,
                 snapshot, candidate.decision.policy.hash, manifest),
            )
            db.executemany("INSERT INTO stage_units VALUES(?,?,?)", units)
            db.execute(
                """UPDATE operations SET state='published',descriptor=NULL
                WHERE id=?""", (attempt.operation_id,),
            )
    return stage


def fail_operation(db: sqlite3.Connection, operation: str, code: str) -> None:
    """失败或超时与发布争用同一行，后到的收尾不能影响已转授的引用。"""
    if db.execute(
        """UPDATE operations SET state='failed',descriptor=NULL,reason=?
        WHERE id=? AND state='preparing'""", (code, operation),
    ).rowcount:
        drop_refs(db, attempt_for(operation).holder)


def failure(store: Store, operation: str, code: str) -> None:
    with store.lock, connect(store.path, write=True) as db:
        fail_operation(db, operation, code)
    store.objects.collect()


def active(
    db: sqlite3.Connection, owner: str, stage: str, now: float,
) -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute(
        """SELECT s.* FROM stages s JOIN operations o ON o.id=s.op
        WHERE s.id=? AND o.owner=?""", (stage, owner),
    ).fetchone()
    if row is None:
        raise LibraryError("LIBRARY_NOT_FOUND", 404)
    if row["outcome"] == "expired" or (
        not row["outcome"] and now >= row["expires"]
    ):
        raise LibraryError("STAGE_EXPIRED", 410)
    if row["outcome"]:
        raise LibraryError("STAGE_CLOSED", 409)
    return row


def candidate_for(db: sqlite3.Connection, row: sqlite3.Row) -> Candidate:
    import json
    units = [
        Unit.model_validate_json(r[0]) for r in db.execute(
            "SELECT payload FROM stage_units WHERE stage=? ORDER BY ordinal",
            (row["id"],),
        )
    ]
    item = Candidate.model_validate({**json.loads(row["manifest"]), "units": units})
    if (
        item.snapshot != row["snapshot"] or item.decision.policy.hash != row["policy"]
        or item.decision.isolated != (row["state"] == "isolated")
        or item.attempt.operation_id != row["op"]
    ):
        raise LibraryError("SNAPSHOT_CHANGED")
    return item


def retire(db: sqlite3.Connection, stage: str, outcome: str, now: float) -> None:
    """与准入、丢弃及过期事务共用。未转交的引用随暂存一起撤回。"""
    changed = db.execute(
        """UPDATE stages SET state='discarding',version=version+1,
        name=NULL,manifest=NULL,snapshot=NULL,policy=NULL,outcome=?
        WHERE id=? AND outcome IS NULL AND
        ((?='expired' AND expires<=?) OR (?<>'expired' AND expires>?))""",
        (outcome, stage, outcome, now, outcome, now),
    )
    if changed.rowcount != 1:
        raise LibraryError("STAGE_EXPIRED", 410)
    db.execute(
        """INSERT INTO stage_cleanup
        SELECT DISTINCT holder,digest FROM refs WHERE scope='stage' AND holder=?""",
        (stage,),
    )
    db.execute("DELETE FROM stage_units WHERE stage=?", (stage,))
    drop_refs(db, Holder("stage", stage))


def timing(row: sqlite3.Row, now: float) -> dict[str, object]:
    end = row["expires"]
    return {
        "published_at": timestamp(row["published"]), "expires_at": timestamp(end),
        "remind_at": timestamp(end - DAY), "expiring": now >= end - DAY,
        # 工作台用它计算停读时间。展示取整不能延长内容的可见期。
        "remaining_seconds": max(0, end - now),
    }
