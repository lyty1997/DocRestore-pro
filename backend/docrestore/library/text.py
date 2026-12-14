# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""本机文本适配器。严格解码并保留原始行与阅读行的对应关系。"""

from __future__ import annotations

import codecs
import re
import sqlite3
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import BinaryIO, Literal

from markdown_it import MarkdownIt
from pydantic import Field, JsonValue

from .candidate import Asset, Attempt, Candidate, Policy, Unit, decide
from .contracts import Contract, LibraryError, Principal, new_id
from .objects import LEASE_SECONDS, MAX_OBJECT, Holder, Ref, transfer
from .schema import connect
from .spans import ReadingBudget
from .store import Store

TextFormat = Literal["markdown", "txt"]
InputOrigin = Literal["personal", "unknown"]
_SIGNATURES = (
    (codecs.BOM_UTF32_BE, "utf-32-be"), (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_BE, "utf-16-be"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
)
_ENCODINGS = {encoding for _, encoding in _SIGNATURES} | {"gb18030"}
_LINE_ENDING = re.compile(r"\r\n?|\n")
_MARKDOWN = MarkdownIt("commonmark").enable("table")


class TextInput(Contract):
    kind: Literal["text"]
    format: TextFormat
    body: str = Field(min_length=1, max_length=MAX_OBJECT)
    name: str = Field(default="粘贴文本", min_length=1, max_length=240)
    origin: InputOrigin = "personal"
    processing_policy: Policy = Policy()


class UploadInput(Contract):
    kind: Literal["upload"]
    upload_id: str
    policy_hash: str


class Uploaded(Contract):
    name: str
    format: TextFormat
    ref: Ref
    origin: InputOrigin
    policy: Policy
    encoding: str | None


def _codec(data: bytes, encoding: str | None) -> tuple[str, int]:
    chosen = encoding.lower().replace("_", "-") if encoding else None
    if chosen == "utf8":
        chosen = "utf-8"
    for signature, name in _SIGNATURES:
        if data.startswith(signature):
            if chosen not in (None, name, name.removesuffix("-le").removesuffix("-be")):
                raise LibraryError("ENCODING_REQUIRED", 422)
            return name, len(signature)
    if chosen and chosen not in _ENCODINGS:
        raise LibraryError("ENCODING_REQUIRED", 422)
    return chosen or "utf-8", 0


def decode(data: bytes, encoding: str | None) -> tuple[str, dict[str, JsonValue]]:
    codec, bom = _codec(data, encoding)
    try:
        raw = data[bom:].decode(codec, errors="strict")
    except UnicodeError:
        raise LibraryError("ENCODING_REQUIRED", 422) from None
    if "\x00" in raw or raw.encode(codec) != data[bom:]:
        raise LibraryError("ENCODING_REQUIRED", 422)
    if not raw.strip():
        raise LibraryError("EMPTY_DOCUMENT", 422)
    ReadingBudget().take_lines(raw)
    positions: list[JsonValue] = []
    start = reading = 0
    original = bom
    for boundary in _LINE_ENDING.finditer(raw):
        ending = boundary.group()
        positions.append([original, reading, ending])
        original += len(raw[start:boundary.end()].encode(codec))
        reading += len(raw[start:boundary.start()].encode()) + 1
        start = boundary.end()
    positions.append([original, reading, ""])
    return _LINE_ENDING.sub("\n", raw), {
        "encoding": codec, "bom_bytes": bom, "lines": positions,
    }


class _Images(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.missing: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        src = dict(attrs).get("src")
        if tag == "img" and src:
            self.missing.append(
                "EXTERNAL_IMAGE_NOT_FETCHED" if src.startswith(
                    ("http://", "https://", "//", "data:")
                ) else "ATTACHMENT_NOT_PROVIDED"
            )


def _missing_images(body: str) -> list[str]:
    """解析语法得到缺件，不访问 URL，也不解析为服务器路径。"""
    images = _Images()
    images.feed(_MARKDOWN.render(body))
    images.close()
    return images.missing


def upload(
    store: Store, principal: Principal, stream: BinaryIO, size: int,
    name: str, origin: InputOrigin, policy: Policy, encoding: str | None,
) -> dict[str, str]:
    principal.require(store.id, write=True)
    ext = PurePosixPath(name).suffix.lower()
    if ext not in (".txt", ".md", ".markdown") or len(name) > 240:
        raise LibraryError("UNSUPPORTED_INPUT", 422)
    if any(c in name for c in ("/", "\\", "\r", "\n", "\0")):
        raise LibraryError("UNSUPPORTED_INPUT", 422)
    if origin == "unknown":
        policy = policy.model_copy(update={"local_only": True})
    holder = Holder("upload", new_id())
    ref = store.objects.publish(holder, "original", stream, size)
    try:
        record = Uploaded(
            name=name, format="txt" if ext == ".txt" else "markdown", ref=ref,
            origin=origin, policy=policy, encoding=encoding,
        )
        with connect(store.path, write=True) as db:
            db.execute(
                """INSERT INTO uploads SELECT ?,?,?,expires FROM refs
                WHERE id=? AND expires>?""",
                (holder.id, principal.owner_id, record.model_dump_json(),
                 ref.id, store.clock()),
            )
            if not db.execute("SELECT changes()").fetchone()[0]:
                raise LibraryError("LEASE_EXPIRED", 410)
    except Exception:
        store.objects.release(holder)
        raise
    return {"upload_id": holder.id, "policy_hash": policy.hash}


def claim_upload(
    db: sqlite3.Connection, store: Store, principal: Principal,
    request: UploadInput, attempt: Attempt,
) -> Uploaded:
    holder = Holder("upload", request.upload_id)
    row = db.execute(
        "SELECT descriptor FROM uploads WHERE id=? AND owner=? AND expires>?",
        (holder.id, principal.owner_id, store.clock()),
    ).fetchone()
    if not row:
        raise LibraryError("UPLOAD_UNAVAILABLE", 404)
    record = Uploaded.model_validate_json(row[0])
    if record.policy.hash != request.policy_hash:
        raise LibraryError("SNAPSHOT_CHANGED")
    transfer(db, record.ref, holder, attempt.holder,
             expires=store.clock() + LEASE_SECONDS)
    db.execute("DELETE FROM uploads WHERE id=?", (holder.id,))
    return record


def read_text(
    store: Store, record: Uploaded, attempt: Attempt, kind: str,
) -> Candidate:
    data = store.objects.read(attempt.holder, record.ref)
    body, mapping = decode(data, record.encoding)
    decision = decide(
        delivered=True, origin=record.origin, policy=record.policy, texts=[body],
    )
    reading = store.objects.put(attempt.holder, "body", body.encode())
    unit = Unit(
        name=record.name, body=reading,
        evidence=mapping,
        assets=[Asset(name=record.name, ref=record.ref,
                      media_type="text/plain" if record.format == "txt"
                      else "text/markdown")],
        missing=_missing_images(body) if record.format == "markdown" else [],
    )
    return Candidate(
        attempt=attempt, name=record.name, format=record.format,
        decision=decision, units=[unit], provenance={"kind": kind},
    )


def prepare_text(
    store: Store, principal: Principal, request: TextInput | UploadInput,
    attempt: Attempt,
) -> Candidate:
    principal.require(store.id, write=True)
    owned: list[Ref] = []
    try:
        if isinstance(request, UploadInput):
            with store.lock, connect(store.path, write=True) as db:
                record = claim_upload(db, store, principal, request, attempt)
            owned.append(record.ref)
        else:
            data = request.body.encode()
            owned.append(store.objects.put(attempt.holder, "original", data))
            record = Uploaded(
                name=request.name, format=request.format,
                ref=owned[0],
                origin=request.origin, policy=request.processing_policy,
                encoding="utf-8",
            )
        return read_text(store, record, attempt, request.kind)
    except Exception:
        if owned:
            store.objects.release(attempt.holder, owned)
        raise
