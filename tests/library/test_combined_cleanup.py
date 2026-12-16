# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""跨模块故障。清理中的一份错误文件不能改变其他项的状态。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from httpx import AsyncClient

from docrestore.library import cleanup, removals
from docrestore.library.contracts import Principal, digest, new_id
from docrestore.library.objects import Holder
from docrestore.library.store import Store

from .admit_support import admit, read, stage_url
from .stage_support import counts, pasted, prepare


@pytest.mark.parametrize("fault", ["busy", "changed"])
async def test_one_orphan_does_not_block_others(
    store: Store, owner: Principal, desk: AsyncClient, fault: str,
) -> None:
    names = sorted([new_id() for _ in range(4)], key=lambda x: digest(x.encode()))
    a, b, c, d = [await prepare(desk, pasted(name)) for name in names]
    victim = await admit(desk, store, c)
    survivor = await admit(desk, store, d)
    blocked, good, removed = [
        store.objects.object_path(digest(name.encode())) for name in names[:3]
    ]
    remove = store.objects._remove

    def busy(sha256: str) -> None:
        if fault == "busy" and sha256 == blocked.name:
            raise OSError("合成文件忙")
        remove(sha256)

    if fault == "changed":
        blocked.write_bytes(b"!" * len(names[0]))
    with patch.object(store.objects, "_remove", busy):
        failed = await desk.delete(stage_url(a))
        assert failed.json()["reason"] == "CLEANUP_FAILED"
        assert blocked.is_file()
        ok = await desk.delete(stage_url(b))
        assert ok.json()["state"] == "deleted"
        assert not good.exists()
        result = removals.delete(
            store, owner, victim["source_id"], victim["revision_id"], new_id(),
        )
        assert result["state"] == "deleted"
        assert not removed.exists()
        assert (await read(desk, survivor))["current"]
        listing = await desk.get("staged-documents?group=cleanup")
        assert listing.json()["items"] == [failed.json()]
    store.close()
    reopened = Store(store.settings)
    reopened.open()
    try:
        if fault == "changed":
            assert blocked.read_bytes() == b"!" * len(names[0])
            blocked.write_bytes(names[0].encode())
        cleanup.sweep(reopened)
        assert not blocked.exists()
        assert counts(reopened)["objects"] == 1
    finally:
        reopened.close()


async def test_temporary_holder_is_not_permanent_sharing(
    store: Store, desk: AsyncClient,
) -> None:
    text = new_id()
    item = await prepare(desk, pasted(text))
    temporary = Holder("operation", new_id())
    ref = store.objects.put(temporary, "original", text.encode())
    file = store.objects.object_path(ref.sha256)
    reply = await desk.delete(stage_url(item))
    assert reply.json()["state"] == "discarding"
    assert reply.json()["reason"] == "CLEANUP_BUSY"
    assert file.exists()
    store.objects.release(temporary)
    retry = await desk.post("operations/" + item["operation_id"] + "/cleanup")
    assert retry.json()["state"] == "deleted"
    assert not file.exists()
