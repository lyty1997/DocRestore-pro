# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""交付物复核、写锁内的一次决定和原库回执重放。"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from docrestore.pipeline.task_manager import TaskManager

from .candidate import Candidate
from .cleanup import sweep
from .contracts import LibraryError, Principal, new_id
from .decisions import key_hash, record, replay
from .delivery import Delivery, TaskInput, current_delivery
from .journal import Change
from .objects import Holder
from .revisions import persist
from .schema import connect
from .selection import Approval, Choice, candidate, select
from .staging import retire
from .store import Store

logger = logging.getLogger(__name__)
Receipt = dict[str, object]


def compare(
    store: Store, principal: Principal, stage: str, choice: Choice,
) -> dict[str, object]:
    principal.require(store.id, write=True)
    with store.lock, connect(store.path) as db:
        store.journal.guard(db)
        item = candidate(db, principal, stage, choice, store.clock())
        selected = select(db, principal, item, choice)
        return {
            "changed": selected.changed, "same_hashes": selected.same_hashes,
            "reuse": choice.intent == "append" and not selected.changed,
        }


@dataclass(frozen=True)
class DecisionRequest:
    principal: Principal
    stage: str
    approval: Approval
    hashed: str
    fingerprint: str

    def receipt(self, db: sqlite3.Connection, store: Store) -> Receipt | None:
        self.principal.require(store.id, write=True)
        store.journal.guard(db)
        return replay(db, self.principal.owner_id, "admit",
                      self.hashed, self.fingerprint)

    def inspect(self, store: Store) -> Receipt | TaskInput | None:
        with store.lock, connect(store.path) as db:
            result = self.receipt(db, store)
            if result is not None:
                return result
            item = candidate(
                db, self.principal, self.stage, self.approval, store.clock(),
            )
            if item.provenance.get("kind") != "task_result":
                return None
            return TaskInput.model_validate({
                "kind": "task_result", "task_id": item.provenance["task_id"],
                "result_index": item.provenance["result_index"],
                "processing_policy": item.decision.policy,
            })

    def verify(
        self, store: Store, item: Candidate, delivery: Delivery | None,
    ) -> None:
        if item.provenance.get("kind") == "task_result" and (
            delivery is None or item.provenance.get("seal") != delivery.seal
            or delivery.decision() != item.decision
        ):
            raise LibraryError("SNAPSHOT_CHANGED")
        try:
            for ref in item.refs:
                store.objects.read(Holder("stage", self.stage), ref)
        except (OSError, LibraryError):
            raise LibraryError("SNAPSHOT_CHANGED") from None

    def decide(
        self, store: Store, db: sqlite3.Connection, delivery: Delivery | None,
    ) -> Receipt:
        result = self.receipt(db, store)
        if result is not None:
            return result
        approval = self.approval
        item = candidate(db, self.principal, self.stage, approval, store.clock())
        self.verify(store, item, delivery)
        selected = select(db, self.principal, item, approval)
        if sorted(approval.acknowledged_hashes) != selected.same_hashes:
            raise LibraryError("RETENTION_CONFIRMATION_REQUIRED", 409)
        operation = item.attempt.operation_id
        old = approval.expected_revision_id
        source = approval.source_id or new_id()
        revision = old if old and not selected.changed else new_id()
        if old and revision != old:
            store.journal.intent(db, Change(
                operation=operation, kind="replace", source=source, stage=self.stage,
                old=old, new=revision,
            ))
        persist(db, self.principal, self.stage, approval, selected,
                source, revision, store.clock())
        result = {
            "state": "admitted", "operation_id": operation, "source_id": source,
            "revision_id": revision, "reused": revision == old,
        }
        record(db, self.principal.owner_id, "admit", self.hashed,
               self.fingerprint, self.stage, result)
        if delivery is not None:
            try:
                delivery.files.verify()
                delivery.ready()
            except (OSError, ValueError, LibraryError):
                raise LibraryError("SNAPSHOT_CHANGED") from None
        retire(db, self.stage, "admitted", store.clock())
        return result

    def commit(self, store: Store, delivery: Delivery | None = None) -> Receipt:
        with store.lock:
            original = store.journal.pinned
            try:
                with connect(store.path, write=True) as db:
                    result = self.decide(store, db, delivery)
            except Exception:
                if original is not None and store.journal.pinned is None:
                    store.reconcile()
                raise
            if store.journal.pinned is None:
                store.reconcile()
        try:
            sweep(store)
        except (OSError, sqlite3.Error, LibraryError) as exc:
            logger.warning("录入已提交，暂存待清理，错误类型 %s", type(exc).__name__)
        return result


async def admit(
    store: Store, principal: Principal, manager: TaskManager | None,
    stage: str, approval: Approval, key: str,
) -> Receipt:
    request = DecisionRequest(
        principal, stage, approval, key_hash(key), approval.fingerprint(stage),
    )
    preflight = await store.run(request.inspect, store)
    if isinstance(preflight, dict):
        return preflight
    if preflight is None:
        return await store.run(request.commit, store)
    if manager is None:
        raise LibraryError("SNAPSHOT_CHANGED")
    try:
        async with current_delivery(store, manager, preflight) as delivery:
            return await store.run(request.commit, store, delivery)
    except LibraryError as exc:
        # 等待同项任务期间可能已有相同决定，成功回执优先于再次检查交付物。
        if exc.code in (
            "RESULT_NOT_DELIVERED", "SNAPSHOT_CHANGED",
        ) or exc.status == 422:
            saved = await store.run(request.inspect, store)
            if isinstance(saved, dict):
                return saved
            if exc.code != "INVALID_RETENTION":
                raise LibraryError("SNAPSHOT_CHANGED") from None
        raise
