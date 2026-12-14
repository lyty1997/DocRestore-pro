# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""确认事务内建立固定版本、所属关系、证据与尚未认领的工作。"""

from __future__ import annotations

import sqlite3

from .candidate import Unit
from .contracts import LibraryError, Principal, canonical, new_id
from .objects import Holder, transfer
from .selection import Approval, Selection


def _insert_unit(
    db: sqlite3.Connection, stage: str, revision: str, ordinal: int,
    unit: Unit, position: int,
) -> int:
    reading = unit.reading
    if not reading:
        raise LibraryError("SNAPSHOT_CHANGED")
    uid = new_id()
    db.execute(
        "INSERT INTO units VALUES(?,?,?,?,?,?)",
        (uid, revision, ordinal, unit.model_dump_json(exclude={"reading"}),
         reading.version, canonical(reading.line_starts).decode()),
    )
    for ref in (unit.body, *(a.ref for a in unit.assets)):
        transfer(db, ref, Holder("stage", stage), Holder("revision", revision))
        db.execute(
            "INSERT INTO artifacts VALUES(?,?,?,?,?)",
            (revision, uid, ref.id, ref.role, ref.sha256),
        )
    ids = [new_id() for _ in reading.blocks]
    for i, block in enumerate(reading.blocks):
        if block.ordinal != i or (
            block.parent is not None and not 0 <= block.parent < i
        ):
            raise LibraryError("SNAPSHOT_CHANGED")
        parent = ids[block.parent] if block.parent is not None else None
        db.execute(
            "INSERT INTO blocks VALUES(?,?,?,?,?,?)",
            (ids[i], revision, uid, position + i, parent,
             block.model_dump_json(exclude={"anchors"})),
        )
        db.executemany(
            "INSERT INTO anchors VALUES(?,?,?,?,?,?)",
            ((new_id(), revision, uid, ids[i], j, anchor.model_dump_json())
             for j, anchor in enumerate(block.anchors)),
        )
    return position + len(ids)


def schedule(
    db: sqlite3.Connection, source: str, revision: str, generation: int,
    kinds: tuple[str, ...],
) -> None:
    for kind in kinds:
        db.execute(
            """UPDATE jobs SET state='superseded',lease=NULL,deadline=NULL
            WHERE source=? AND kind=? AND state<>'superseded'""",
            (source, kind),
        )
        db.execute(
            """INSERT INTO jobs(id,source,revision,generation,kind,config,state)
            VALUES(?,?,?,?,?,'local-v1','waiting')""",
            (new_id(), source, revision, generation, kind),
        )


def persist(
    db: sqlite3.Connection, principal: Principal, stage: str, approval: Approval,
    selected: Selection, source: str, revision: str, now: float,
) -> None:
    """只在当前版确实改变时转交引用，完全复用只可能增加集合关系。"""
    changed = revision != approval.expected_revision_id
    if changed:
        name = selected.metadata.name
        generation = selected.generation + 1
        if not approval.source_id:
            db.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?)",
                (source, principal.owner_id, approval.library_id, name,
                 now, revision, generation),
            )
        else:
            updated = db.execute(
                """UPDATE sources SET current_revision_id=?,name=?,generation=?
                WHERE id=? AND current_revision_id=?""",
                (revision, name, generation, source, approval.expected_revision_id),
            )
            if not updated.rowcount:
                raise LibraryError("REVISION_CHANGED")
        db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?,?,?)",
            (revision, source, approval.expected_revision_id, now,
             selected.metadata.model_dump_json(), selected.fingerprint,
             canonical(selected.facets).decode()),
        )
        position = 0
        for i, unit in enumerate(selected.units):
            position = _insert_unit(db, stage, revision, i, unit, position)
        schedule(db, source, revision, generation, ("fulltext", "suggestion"))
    for collection in approval.collections:
        added = db.execute(
            """INSERT INTO memberships VALUES(?,?)
            ON CONFLICT(source,collection) DO NOTHING""", (source, collection.id),
        )
        changed |= bool(added.rowcount)
    if changed:
        db.execute("UPDATE library SET visibility=visibility+1")
