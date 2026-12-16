# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""当前来源页与固定修订的回读。所有出口独立核对身份、限制和所属关系。"""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from pydantic import JsonValue

from .candidate import Unit
from .contracts import LibraryError, Principal
from .decisions import next_page, page_position
from .grants import require_scope, scope as read_scope
from .objects import Holder
from .schema import connect
from .selection import Metadata
from .spans import Anchor, Block, Span
from .stage_views import Download
from .staging import timestamp
from .store import Store

AssetRole = Literal["original", "attachment", "comparison", "preview"]


def missing() -> LibraryError:
    return LibraryError("LIBRARY_NOT_FOUND", 404)


def visible(
    db: sqlite3.Connection, principal: Principal, source: str,
) -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute(
        """SELECT * FROM sources s WHERE id=? AND owner=? AND library=?
        AND NOT EXISTS (SELECT 1 FROM restrictions WHERE source=s.id)""",
        (source, principal.owner_id, principal.library_id),
    ).fetchone()
    if row is None:
        raise missing()
    return row


def _version(
    db: sqlite3.Connection, principal: Principal, source: str, revision: str,
) -> tuple[sqlite3.Row, Metadata]:
    row = visible(db, principal, source)
    if revision != row["current_revision_id"] and principal.purpose != "workbench":
        raise missing()
    result = db.execute(
        "SELECT metadata FROM revisions WHERE id=? AND source=?",
        (revision, source),
    ).fetchone()
    if not result:
        raise missing()
    return row, Metadata.model_validate_json(result[0])


def _summary(db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, object]:
    source = row["id"]
    revision = row["current_revision_id"]
    jobs = db.execute(
        """SELECT kind,state,attempt,reason FROM jobs WHERE source=? AND revision=?
        AND state<>'superseded' ORDER BY kind""", (source, revision),
    )
    return {
        "source_id": source, "name": row["name"], "current_revision_id": revision,
        "created_at": timestamp(row["created"]), "jobs": [dict(j) for j in jobs],
        "collections": [r[0] for r in db.execute(
            """SELECT c.id FROM memberships m JOIN collections c ON m.collection=c.id
            WHERE source=? AND c.library=? AND c.owner=? ORDER BY c.id""",
            (source, row["library"], row["owner"]),
        )],
    }


def entries(
    store: Store, principal: Principal, library: str, cursor: str | None, limit: int,
) -> dict[str, object]:
    principal.require(store.id)
    principal.require(library)
    with store.lock, connect(store.path, write=True) as db:
        store.journal.guard(db)
        now = store.clock()
        only = read_scope(db, principal, now)
        scope = f"entries:{principal.purpose}:{principal.grant_id}"
        start = page_position(db, principal, scope, cursor, now)
        rows = db.execute(
            """SELECT * FROM sources s WHERE owner=? AND library=?
            AND NOT EXISTS (SELECT 1 FROM restrictions WHERE source=s.id)
            AND (? IS NULL OR s.id=?)
            AND (created,id)<(?,?) ORDER BY created DESC,id DESC LIMIT ?""",
            (principal.owner_id, library, only, only, *start, limit + 1),
        ).fetchall()
        token = None
        if len(rows) > limit:
            last = rows[limit - 1]
            token = next_page(db, principal, scope, last["created"], last["id"], now)
        collections = db.execute(
            """SELECT id,name,version FROM collections WHERE owner=? AND library=?
            ORDER BY name,id""", (principal.owner_id, library),
        )
        items = [_summary(db, r) for r in rows[:limit]]
        if only:
            for item in items:
                item.update(collections=[], jobs=[])
        read_scope(db, principal, store.clock())
        return {
            "items": items, "next_cursor": token,
            "collections": [dict(c) for c in collections] if not only else [],
        }


def info(store: Store, principal: Principal, source: str) -> dict[str, object]:
    principal.require(store.id)
    with store.lock, connect(store.path) as db:
        store.journal.guard(db)
        require_scope(db, principal, source, store.clock())
        row = visible(db, principal, source)
        versions = db.execute(
            """SELECT id,parent,created,metadata FROM revisions
            WHERE source=? AND (? OR id=?) ORDER BY rowid DESC""",
            (source, principal.purpose == "workbench", row["current_revision_id"]),
        ).fetchall()
        summary = _summary(db, row)
        if principal.purpose != "workbench":
            summary.update(collections=[], jobs=[])
        require_scope(db, principal, source, store.clock())
        return {
            **summary,
            "metadata": Metadata.model_validate_json(next(
                v["metadata"] for v in versions if v["id"] == row["current_revision_id"]
            )).model_dump(),
            "revisions": [{
                "revision_id": v["id"], "created_at": timestamp(v["created"]),
                "parent": v["parent"] if principal.purpose == "workbench" else None,
            } for v in versions],
        }


def _block(
    db: sqlite3.Connection, row: sqlite3.Row, data: bytes,
) -> tuple[dict[str, object], Span]:
    anchors = db.execute(
        """SELECT id,payload FROM anchors WHERE revision=? AND unit=? AND block=?
        ORDER BY ordinal""", (row["revision"], row["unit"], row["id"]),
    ).fetchall()
    decoded = [Anchor.model_validate_json(a["payload"]) for a in anchors]
    block = Block.model_validate({**json.loads(row["payload"]), "anchors": decoded})
    span = block.span
    if span.end > len(data):
        raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
    try:
        text = data[span.start:span.end].decode()
    except UnicodeDecodeError:
        raise LibraryError("LIBRARY_STORAGE_INVALID", 503) from None
    return {
        **block.model_dump(exclude={"anchors"}),
        "block_id": row["id"], "unit_id": row["unit"], "position": row["position"],
        "parent_id": row["parent"], "text": text,
        "anchors": [{"anchor_id": r["id"], **a.model_dump()}
                    for r, a in zip(anchors, decoded, strict=True)],
    }, span


def _page_evidence(unit: Unit, spans: list[Span]) -> dict[str, JsonValue]:
    """只交付本页的行、页和行框，保留完整单元内的原始坐标。"""
    result = unit.evidence.copy()
    first = min(s.first_line for s in spans)
    last = max(s.last_line for s in spans)
    lines = result.get("lines")
    if isinstance(lines, list):
        result.update(first_line=first, lines=lines[first - 1:last])
    pages = result.get("pages")
    if isinstance(pages, list):
        start, end = min(s.start for s in spans), max(s.end for s in spans)
        result["pages"] = [
            p for p in pages if isinstance(p, dict)
            and isinstance(lo := p.get("start"), int) and lo < end
            and isinstance(hi := p.get("end"), int) and hi > start
        ]
    boxes = result.get("boxes")
    if isinstance(boxes, list):
        visible = [
            b for b in boxes if isinstance(b, dict)
            and isinstance(line := b.get("line"), int) and first <= line <= last
        ]
        result["boxes"] = list(visible)
        sources = {b["page"] for b in visible if isinstance(b.get("page"), str)}
        numbers = {b["line_no"] for b in visible if isinstance(b.get("line_no"), int)}
        ranges = result.get("source_ranges")
        if isinstance(ranges, list):
            result["source_ranges"] = [
                r for r in ranges if isinstance(r, dict) and r.get("page") in sources
            ]
        conflicts = result.get("conflict_lines")
        if isinstance(conflicts, list):
            result["conflict_lines"] = [
                n for n in conflicts if isinstance(n, int) and n in numbers
            ]
    return result


def _page_units(
    db: sqlite3.Connection, store: Store, principal: Principal, revision: str,
    rows: list[sqlite3.Row],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """按单元处理本页，避免按块复制清单或同时缓存多份完整正文。"""
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(row["unit"], []).append(row)
    units = []
    parts: dict[str, dict[str, object]] = {}
    for key, matches in grouped.items():
        manifest = db.execute(
            "SELECT ordinal,payload FROM units WHERE revision=? AND id=?",
            (revision, key),
        ).fetchone()
        if manifest is None:
            raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
        unit = Unit.model_validate_json(manifest["payload"])
        data = store.objects.read(Holder("revision", revision), unit.body)
        spans = []
        for row in matches:
            parts[row["id"]], span = _block(db, row, data)
            spans.append(span)
        units.append({
            "unit_id": key, "ordinal": manifest["ordinal"],
            "name": unit.name, "body": unit.body.model_dump(),
            "missing": unit.missing, "evidence": _page_evidence(unit, spans),
            "assets": [a.model_dump() for a in unit.assets]
            if principal.purpose == "workbench" else [],
        })
    return units, [parts[row["id"]] for row in rows]


def blocks(
    store: Store, principal: Principal, source: str, revision: str,
    block_id: str | None, cursor: str | None, limit: int,
) -> dict[str, object]:
    principal.require(store.id)
    if block_id is not None and cursor is not None:
        raise LibraryError("INVALID_CURSOR")
    with store.lock, connect(store.path, write=True) as db:
        store.journal.guard(db)
        now = store.clock()
        require_scope(db, principal, source, now)
        row, meta = _version(db, principal, source, revision)
        scope = f"blocks:{principal.grant_id}:{source}:{revision}"
        position, _ = page_position(db, principal, scope, cursor, now)
        rows = db.execute(
            """SELECT b.* FROM blocks b
            WHERE b.revision=? AND b.position>? AND (? IS NULL OR b.id=?)
            ORDER BY b.position LIMIT ?""",
            (revision, -1 if cursor is None else position,
             block_id, block_id, limit + 1),
        ).fetchall()
        if block_id is not None and not rows:
            raise missing()
        token = None
        if len(rows) > limit:
            last = rows[limit - 1]
            token = next_page(db, principal, scope, last["position"], last["id"], now)
        units, parts = _page_units(db, store, principal, revision, rows[:limit])
        require_scope(db, principal, source, store.clock())
        return {
            "source_id": source, "revision_id": revision,
            "current": revision == row["current_revision_id"],
            "metadata": meta.model_dump(), "units": units,
            "blocks": parts, "next_cursor": token,
        }


def asset(
    store: Store, principal: Principal, source: str, revision: str,
    ref: str, role: AssetRole,
) -> Download:
    principal.require(store.id, write=True)
    with store.lock, connect(store.path) as db:
        store.journal.guard(db)
        _version(db, principal, source, revision)
        result = db.execute(
            """SELECT u.payload,a.digest FROM artifacts a JOIN units u
            ON u.id=a.unit AND u.revision=a.revision
            WHERE a.revision=? AND a.ref=? AND a.role=?""", (revision, ref, role),
        ).fetchone()
        if result:
            for material in Unit.model_validate_json(result[0]).assets:
                candidate = material.ref
                if (
                    candidate.id == ref and candidate.role == role
                    and candidate.sha256 == result[1] and material.retainable
                ):
                    return Download(
                        material.name.split("/")[-1],
                        store.objects.read(Holder("revision", revision), candidate),
                    )
        raise missing()
