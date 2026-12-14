# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""独立限制记录。每条先同步不可覆盖文件，再固定配置根终点，最后推进主库。"""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator

from .contracts import Contract, LibraryError, canonical, digest
from .files import private_dir, publish, read_file, replace_head
from .schema import connect
from .settings import LibrarySettings
from .store import Head, Identity, Store, load_head

Id = Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
Kind = Literal["replace", "committed", "rolled_back", "delete", "revoke"]


def uncertain() -> LibraryError:
    return LibraryError("LIBRARY_HEAD_UNCERTAIN", 503)


class Change(Contract):
    operation: Id
    source: Id
    kind: Kind
    stage: Id | None = None
    old: Id | None = None
    new: Id | None = None

    @model_validator(mode="after")
    def validate_effect(self) -> Self:
        if self.kind in ("delete", "revoke"):
            if self.new or self.stage or (self.kind == "delete") != bool(self.old):
                raise ValueError("撤回范围不完整")
        elif not self.stage or not self.old or not self.new or self.old == self.new:
            raise ValueError("替换范围不完整")
        return self


class Entry(Identity):
    sequence: int = Field(ge=1)
    previous: str
    change: Change

    @property
    def head(self) -> Head:
        return Head(store_id=self.store_id, sequence=self.sequence,
                    digest=digest(canonical(self.model_dump())))


def _check_pair(last: Change | None, current: Change) -> None:
    if last is not None and last.kind == "replace":
        if (
            current.kind not in ("committed", "rolled_back")
            or last.model_copy(update={"kind": current.kind}) != current
        ):
            raise uncertain()
    elif current.kind in ("committed", "rolled_back"):
        raise uncertain()


def history(settings: LibrarySettings, identity: str) -> tuple[Head, list[Entry]]:
    """读取受管实例的终点及全链。多出未固定的文件也不能按旧终点开放。"""
    folder = settings.control / "limits"
    try:
        marker = Identity.model_validate_json(
            read_file(settings.control / "store.json", 1024)
        )
        head = load_head(settings)
        if (
            head.store_id != identity or marker.store_id != identity
            or folder.is_symlink() or settings.control.is_symlink()
        ):
            raise uncertain()
        names = sorted(path.name for path in folder.iterdir())
        if len(names) != head.sequence:
            raise uncertain()
        entries: list[Entry] = []
        previous = ""
        for n, filename in enumerate(names, 1):
            if filename != f"{n:020}.json":
                raise uncertain()
            raw = read_file(folder / filename, 4096)
            entry = Entry.model_validate_json(raw)
            if (
                entry.sequence != n or entry.previous != previous
                or entry.store_id != identity or canonical(entry.model_dump()) != raw
            ):
                raise uncertain()
            _check_pair(entries[-1].change if entries else None, entry.change)
            entries.append(entry)
            previous = digest(raw)
        if previous != head.digest or head != load_head(settings):
            raise uncertain()
    except (OSError, ValidationError):
        raise uncertain() from None
    return head, entries


def checkpoint(db: sqlite3.Connection, identity: str) -> Head:
    row = db.execute(
        """SELECT sequence,digest FROM checkpoint JOIN library
        ON checkpoint.singleton=library.singleton WHERE store_id=?""", (identity,),
    ).fetchone()
    if not row:
        raise uncertain()
    return Head(store_id=identity, sequence=row[0], digest=row[1])


def advance(db: sqlite3.Connection, head: Head) -> None:
    db.execute("UPDATE checkpoint SET sequence=?,digest=?",
               (head.sequence, head.digest))


def _outcome(
    db: sqlite3.Connection, row: Change, saved: Head, pinned: Head,
) -> Change:
    """仅供原主库使用。恢复副本不能凭回执缺失推断替换已回滚。"""
    receipt = db.execute(
        "SELECT result FROM receipts WHERE stage=? AND operation='admit'", (row.stage,),
    ).fetchone()
    source = db.execute(
        "SELECT current_revision_id FROM sources WHERE id=?", (row.source,),
    ).fetchone()
    if source and receipt and saved == pinned and source[0] == row.new:
        result = json.loads(receipt[0])
        if (
            result.get("operation_id") == row.operation
            and result.get("source_id") == row.source
            and result.get("revision_id") == row.new
        ):
            return row.model_copy(update={"kind": "committed"})
    # 原主库同一操作的暂存行在丢弃和过期后仍保留身份，正式库备份没有该行。
    evidence = db.execute(
        """SELECT 1 FROM stages s JOIN operations o ON s.op=o.id
        WHERE s.id=? AND o.id=? AND o.state='published'
        AND (s.outcome IS NULL OR s.outcome<>'admitted')""",
        (row.stage, row.operation),
    ).fetchone()
    if (
        source and not receipt and evidence and source[0] == row.old
        and saved.sequence + 1 == pinned.sequence
    ):
        return row.model_copy(update={"kind": "rolled_back"})
    raise uncertain()


def apply_limit(
    db: sqlite3.Connection, change: Change, now: float, reason: str,
) -> None:
    if change.kind == "revoke":
        db.execute("DELETE FROM grants WHERE source=?", (change.source,))
        db.execute("UPDATE library SET visibility=visibility+1")
        return
    if change.old is None:
        raise uncertain()
    existing = db.execute(
        "SELECT reason FROM restrictions WHERE source=?", (change.source,),
    ).fetchone()
    if existing:
        if change.kind == "delete" and existing[0] == "superseded":
            # 备份后先换版再删源，后一个限制覆盖对旧版的隔离。
            db.execute(
                "UPDATE restrictions SET operation=?,reason='delete' WHERE source=?",
                (change.operation, change.source),
            )
            db.execute("UPDATE erasures SET expected=? WHERE source=?",
                       (change.old, change.source))
        return
    db.execute("UPDATE library SET visibility=visibility+1")
    db.execute(
        """INSERT INTO restrictions
        SELECT ?,?,?,?,visibility,'stopped',NULL FROM library""",
        (change.source, change.operation, reason, now),
    )
    db.execute("INSERT INTO erasures(source,expected) VALUES(?,?)",
               (change.source, change.old))
    db.execute("DELETE FROM grants WHERE source=?", (change.source,))
    db.execute(
        """UPDATE jobs SET state='superseded',lease=NULL,deadline=NULL
        WHERE source=?""", (change.source,),
    )


def check_prefix(saved: Head, pinned: Head, entries: list[Entry]) -> None:
    if (
        saved.store_id != pinned.store_id or saved.sequence > pinned.sequence
        or (saved.sequence and entries[saved.sequence - 1].head != saved)
        or (not saved.sequence and saved.digest)
    ):
        raise uncertain()


def replay_limits(
    db: sqlite3.Connection, saved: Head, pinned: Head, entries: list[Entry], now: float,
) -> None:
    check_prefix(saved, pinned, entries)
    if entries and entries[-1].change.kind == "replace":
        raise uncertain()
    for entry in entries[saved.sequence:]:
        change = entry.change
        if change.kind in ("delete", "revoke"):
            apply_limit(db, change, now, change.kind)
        elif change.kind == "committed":
            current = db.execute(
                "SELECT current_revision_id FROM sources WHERE id=?", (change.source,),
            ).fetchone()
            if current and current[0] != change.new:
                apply_limit(db, change, now, "superseded")
    advance(db, pinned)


class Journal:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.pinned: Head | None = None

    def guard(self, db: sqlite3.Connection) -> Head:
        self.store.require_running()
        saved = checkpoint(db, self.store.id)
        if self.pinned is None or saved != self.pinned:
            raise uncertain()
        current, _ = history(self.store.settings, self.store.id)
        if saved != current:
            raise uncertain()
        return saved

    def _append(self, head: Head, change: Change) -> Head:
        self.pinned = None
        entry = Entry(
            store_id=head.store_id, sequence=head.sequence + 1,
            previous=head.digest, change=change,
        )
        settings = self.store.settings
        target = settings.control / "limits" / f"{entry.sequence:020}.json"
        publish(target, canonical(entry.model_dump()))
        next_head = entry.head
        replace_head(settings.head, canonical(next_head.model_dump()))
        return next_head

    def intent(self, db: sqlite3.Connection, change: Change) -> None:
        head = self.guard(db)
        advance(db, self._append(head, change))

    def reconcile(self) -> None:
        with self.store.lock:
            self.pinned = None
            self.pinned = self._resolve()

    def _resolve(self) -> Head:
        store = self.store
        with connect(store.path, write=True) as db:
            settings = store.settings
            if load_head(settings).sequence == 0:
                private_dir(settings.control / "limits")
            head, entries = history(settings, store.id)
            saved = checkpoint(db, store.id)
            if entries and entries[-1].change.kind == "replace":
                check_prefix(saved, head, entries)
                outcome = _outcome(db, entries[-1].change, saved, head)
                self._append(head, outcome)
                head, entries = history(settings, store.id)
            replay_limits(db, saved, head, entries, store.clock())
        return head
