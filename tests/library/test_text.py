# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#189 逐字节核对领取后的原件、阅读文本、限制与残留。"""

from __future__ import annotations

import codecs
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from httpx import AsyncClient

from docrestore.api.routes import _build_result_zip_bytes
from docrestore.library.candidate import Attempt, Policy
from docrestore.library.contracts import LibraryError, Principal, new_id
from docrestore.library.objects import Holder
from docrestore.library.schema import connect
from docrestore.library.store import Store
from docrestore.library.text import TextInput, UploadInput, decode, prepare_text, upload
from tests.support.wiki_rag_samples import make_wiki_samples

from .conftest import Clock


def attempt() -> Attempt:
    return Attempt(operation_id=new_id(), item_id=new_id())


@pytest.mark.parametrize(("codec", "signature"), [
    ("utf-8", codecs.BOM_UTF8), ("gb18030", b""),
    ("utf-16-le", codecs.BOM_UTF16_LE), ("utf-32-be", codecs.BOM_UTF32_BE),
])
def test_decoding_map(codec: str, signature: bytes) -> None:
    pieces = ["一张\r\n", "二行\r", "三行\n", "四"]
    data = signature + "".join(pieces).encode(codec)
    text, mapping = decode(data, None if signature else codec)
    expected = "".join(pieces).replace("\r\n", "\n").replace("\r", "\n")
    assert text == expected
    assert mapping["encoding"] == codec
    original_start, start = len(signature), 0
    lines = mapping["lines"]
    assert isinstance(lines, list)
    assert len(lines) == len(pieces)
    for row, line in zip(lines, pieces, strict=True):
        ending = line[len(line.rstrip("\r\n")):]
        assert row == [original_start, start, ending]
        original_start += len(line.encode(codec))
        start += len(line.rstrip("\r\n").encode()) + bool(ending)
    assert original_start == len(data)
    assert start == len(text.encode())


@pytest.mark.parametrize("incomplete", [False, True])
def test_independent_download(
    store: Store, owner: Principal, tmp_path: Path, incomplete: bool,
) -> None:
    sample = make_wiki_samples(tmp_path)
    archive = _build_result_zip_bytes(
        sample.result.parent, [], incomplete_dirs=[""] if incomplete else [],
    )
    with ZipFile(BytesIO(archive)) as zipped:
        raw = zipped.read(sample.result.name)
    blank = "　\r\n".encode()
    original = codecs.BOM_UTF8 + blank + raw.replace(b"\n", b"\r\n")
    with BytesIO(original) as source:
        result = upload(
            store, owner, source, len(original), sample.result.name, "unknown",
            Policy(), None,
        )
    request = UploadInput(kind="upload", **result)
    item = prepare_text(store, owner, request, attempt())
    store.objects.release(Holder("upload", request.upload_id))
    assert item.decision.isolated is incomplete
    assert item.decision.policy.local_only
    assert item.decision.check == ("incomplete" if incomplete else "unknown")
    unit = item.units[0]
    assert store.objects.read(item.attempt.holder, unit.assets[0].ref) == original
    expected = blank.replace(b"\r\n", b"\n") + raw
    assert store.objects.read(item.attempt.holder, unit.body) == expected
    with pytest.raises(LibraryError, match="UPLOAD_UNAVAILABLE"):
        prepare_text(store, owner, request, item.attempt)
    assert store.objects.usage()["refs"] == 2


def test_paste_no_fetch(store: Store, owner: Principal) -> None:
    body = "示例\r\n![x](https://example.invalid/pic)\n![y](missing.png)"
    request = TextInput(kind="text", body=body, format="markdown")
    item = prepare_text(store, owner, request, attempt())
    unit = item.units[0]
    assert unit.missing == ["EXTERNAL_IMAGE_NOT_FETCHED", "ATTACHMENT_NOT_PROVIDED"]
    assert store.objects.read(item.attempt.holder, unit.assets[0].ref) == body.encode()
    assert item.decision.check == "unchecked"
    assert item.decision.policy.processing == "local"
    with connect(store.path) as db:
        present = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        for name in ("sources", "jobs", "chunks", "embeddings", "suggestions"):
            if name in present:
                assert db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] == 0  # noqa: S608


@pytest.mark.parametrize("image", [
    "![图](HTTPS://example.invalid/img.png)",
    "![图](ftp://example.invalid/img.png)",
    '<img src=" //example.invalid/img.png ">',
    '<img src="  https://example.invalid/img.png ">',
    '<img src="DATA:image/png;base64,WA==">',
    '<img src="https://example.invalid/img.png" SRC="images/a.png">',
])
def test_paste_image_reason_from_visible_reference(
    store: Store, owner: Principal, image: str,
) -> None:
    body = f"`{image}`\n\n{image}\n\n![附件](images/fig.png)"
    request = TextInput(kind="text", body=body, format="markdown")
    item = prepare_text(store, owner, request, attempt())
    unit, = item.units
    assert unit.missing == ["EXTERNAL_IMAGE_NOT_FETCHED", "ATTACHMENT_NOT_PROVIDED"]
    assert store.objects.read(item.attempt.holder, unit.body) == body.encode()


def test_interrupted_during_upload(store: Store, owner: Principal) -> None:
    class Interrupted(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            store.journal.pinned = None
            return super().read(size)

    body = new_id().encode()
    with (
        Interrupted(body) as source,
        pytest.raises(LibraryError, match="HEAD_UNCERTAIN"),
    ):
        upload(store, owner, source, len(body), "a.md", "personal", Policy(), None)
    with connect(store.path) as db:
        assert not db.execute("SELECT 1 FROM uploads").fetchone()
    assert not any(store.objects.usage().values())


def test_encoding_error_and_expiry(
    store: Store, owner: Principal, clock: Clock,
) -> None:
    data = "正文".encode("gb18030")
    for expired in (False, True):
        result = upload(
            store, owner, BytesIO(data), len(data), "a.TXT", "personal", Policy(), None,
        )
        request = UploadInput(kind="upload", **result)
        if expired:
            clock.now += 3600
        reason = "UPLOAD_UNAVAILABLE" if expired else "ENCODING_REQUIRED"
        with pytest.raises(LibraryError, match=reason):
            prepare_text(store, owner, request, attempt())
        store.objects.collect()
        assert not any(store.objects.usage().values())
    with pytest.raises(LibraryError, match="ENCODING_REQUIRED"):
        decode(codecs.BOM_UTF8 + data, "gb18030")


async def test_http_claim(
    desk: AsyncClient, store: Store, owner: Principal,
) -> None:
    data = "原始\r\n字节".encode("gb18030")
    response = await desk.post(
        "staged-uploads", files={"file": ("a.txt", data)},
        data={"encoding": "gb18030", "origin": "personal",
              "processing_policy": '{"local_only":true}'},
    )
    assert response.status_code == 201
    request = UploadInput(kind="upload", **response.json())
    assert request.policy_hash == Policy(local_only=True).hash
    with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
        prepare_text(store, owner, request.model_copy(update={"policy_hash": ""}),
                     attempt())
    candidate = prepare_text(store, owner, request, attempt())
    assert candidate.format == "txt"
    assert candidate.decision.policy.local_only
    for name in ("other.zip", "../path.md"):
        refused = await desk.post("staged-uploads", files={"file": (name, data)})
        assert refused.status_code == 422
    assert store.objects.usage()["refs"] == 2
