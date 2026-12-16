# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#188 固定字节、所有权和发布故障点。"""

from __future__ import annotations

import asyncio
import io
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import pytest

from docrestore.library.candidate import Policy, decide
from docrestore.library.contracts import LibraryError, digest
from docrestore.library.objects import LEASE_SECONDS, Holder, Objects, Ref
from docrestore.library.settings import LibrarySettings
from docrestore.library.store import Store
from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE

from .conftest import Clock

A = Holder("stage", "a")
B = Holder("revision", "b")
DATA = "相同字节，独立许可".encode()


class Crash(BaseException):
    """模拟在持久化步骤之间直接中止，跳过普通异常补偿。"""


def test_concurrent_publication(store: Store) -> None:
    objects = store.objects
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [
            pool.submit(objects.put, A, "original", DATA),
            pool.submit(objects.put, B, "body", DATA),
        ]
        first, second = (task.result() for task in tasks)
    assert first.id != second.id
    assert first.sha256 == second.sha256 == digest(DATA)
    assert objects.usage() == {
        "actual": len(DATA), "registered": len(DATA), "reserved": 0,
        "extra": 0, "leases": 0, "refs": 2, "collecting": 0,
    }
    with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
        objects.read(A, second)
    with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
        objects.read(B, second.model_copy(update={"role": first.role}))
    objects.release(A)
    assert objects.read(B, second) == DATA
    with pytest.raises(LibraryError, match="LIBRARY_NOT_FOUND"):
        objects.read(A, first)
    objects.release(B)
    assert not any(objects.usage().values())


@pytest.mark.parametrize("point", ["sync", "install", "register", "remove"])
def test_interrupt_restart(store: Store, point: str) -> None:
    objects = store.objects
    if point == "remove":
        objects.put(A, "body", DATA)
        with patch.object(Objects, "_remove", side_effect=Crash), pytest.raises(Crash):
            objects.release(A)
        assert objects.usage()["collecting"] == 1
    else:
        fault = {
            "sync": "docrestore.library.objects.os.fsync",
            "install": "docrestore.library.objects.Objects._install",
            "register": "docrestore.library.objects.Objects._register",
        }[point]
        with patch(fault, side_effect=Crash), pytest.raises(Crash):
            objects.put(A, "body", DATA)
        assert objects.usage()["leases"] == 1
        assert objects.usage()["extra"] == len(DATA)
    assert objects.usage()["refs"] == 0
    store.close()
    reopened = Store(store.settings)
    reopened.open()
    try:
        assert not any(reopened.objects.usage().values())
    finally:
        reopened.close()


def test_actual_quota_size_and_checksum(settings: LibrarySettings) -> None:
    store = Store(settings.model_copy(update={"quota_bytes": len(DATA)}))
    store.open()
    try:
        objects = store.objects
        with pytest.raises(LibraryError, match="OBJECT_SIZE_MISMATCH"):
            objects.publish(A, "body", io.BytesIO(DATA), len(DATA) - 1)
        with pytest.raises(LibraryError, match="OBJECT_SIZE_MISMATCH"):
            objects.publish(A, "body", io.BytesIO(DATA[:-1]), len(DATA))
        with pytest.raises(LibraryError, match="OBJECT_DIGEST_MISMATCH"):
            objects.publish(A, "body", io.BytesIO(DATA), len(DATA), checksum="0" * 64)
        objects.put(A, "body", DATA)
        with pytest.raises(LibraryError, match="LIBRARY_QUOTA_EXCEEDED"):
            objects.put(B, "body", b"x")
        assert objects.usage()["reserved"] == 0
        objects.release(A)
        other = objects.root / "not-managed"
        other.write_bytes(DATA)
        objects.collect()
        assert objects.usage()["extra"] == len(DATA)
        assert other.read_bytes() == DATA
    finally:
        store.close()


def test_never_overwrite_unregistered_bytes(store: Store) -> None:
    path = store.objects.object_path(digest(DATA))
    foreign = bytes(len(DATA))
    path.write_bytes(foreign)
    with pytest.raises(LibraryError, match="OBJECT_DIGEST_MISMATCH"):
        store.objects.put(A, "body", DATA)
    assert path.read_bytes() == foreign
    assert store.objects.usage()["refs"] == 0


@pytest.mark.parametrize("point", ["_install", "_register"])
def test_recovery_preserves_changed_file_at_abandoned_location(
    store: Store, point: str,
) -> None:
    objects = store.objects
    with patch.object(objects, point, side_effect=Crash), pytest.raises(Crash):
        objects.put(A, "body", DATA)
    folder = objects.incoming if point == "_install" else objects.root
    path, = folder.iterdir()
    foreign = bytes(len(DATA))
    path.write_bytes(foreign)
    objects.recover()
    assert path.read_bytes() == foreign
    assert objects.usage()["extra"] == len(DATA)


def test_stale_lease_rejected(store: Store, clock: Clock) -> None:
    class Late(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            clock.now += 4000
            return super().read(size)

    with pytest.raises(LibraryError, match="LEASE_EXPIRED"):
        store.objects.publish(A, "body", Late(DATA), len(DATA))
    assert not any(store.objects.usage().values())


@pytest.mark.parametrize("point", ["_install", "_register"])
def test_collect_refunds_stranded_lease_without_restart(
    store: Store, clock: Clock, point: str,
) -> None:
    objects = store.objects
    with (
        patch.object(objects, point, side_effect=OSError()),
        patch.object(objects, "_abandon", side_effect=OSError("cleanup failed")),
        pytest.raises(OSError, match="cleanup failed"),
    ):
        objects.put(A, "body", DATA)
    assert objects.usage()["reserved"] == len(DATA)
    clock.now += LEASE_SECONDS
    objects.collect()
    assert not any(objects.usage().values())
    ref = objects.put(B, "body", DATA)
    assert objects.read(B, ref) == DATA


def test_collect_respects_live_stream_even_after_deadline(
    store: Store, clock: Clock,
) -> None:
    class Stalled(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            clock.now += LEASE_SECONDS
            store.objects.collect()
            assert store.objects.usage()["reserved"] == len(DATA)
            return super().read(size)

    with pytest.raises(LibraryError, match="LEASE_EXPIRED"):
        store.objects.publish(A, "body", Stalled(DATA), len(DATA))
    assert not any(store.objects.usage().values())


async def test_cancel_waits_for_file_and_shutdown(store: Store) -> None:
    entered, resume = Event(), Event()

    def write() -> Ref:
        entered.set()
        assert resume.wait(10)
        return store.objects.put(A, "body", DATA)

    task = asyncio.create_task(store.run(write))
    assert await asyncio.to_thread(entered.wait, 10)
    task.cancel()
    stop = asyncio.create_task(store.shutdown())
    try:
        await asyncio.sleep(0)
        assert not stop.done()
        with pytest.raises(LibraryError, match="LIBRARY_UNAVAILABLE"):
            await store.run(store.objects.usage)
    finally:
        resume.set()
        await asyncio.gather(task, return_exceptions=True)
        await stop
    assert task.cancelled()
    reopened = Store(store.settings)
    reopened.open()
    try:
        assert reopened.objects.usage()["refs"] == 1
    finally:
        reopened.close()


@pytest.mark.parametrize(("task", "warning", "notice"), [
    (True, False, False), (False, True, False), (False, False, True),
    (True, True, True), (False, False, False),
])
def test_strict_signals(task: bool, warning: bool, notice: bool) -> None:
    body = "\ufeff\r\n" + INCOMPLETE_ENTITY_NOTICE + "\r\n\r\n" if notice else ""
    decision = decide(
        delivered=True, origin="delivered", policy=Policy(),
        texts=[body], incomplete=task, verified=True,
        warning_codes=("pii_entity_check_incomplete",) if warning else (),
    )
    assert decision.isolated == (task or warning or notice)
    assert len(decision.signals) == sum((task, warning, notice))
    unknown = decide(delivered=True, origin="unknown", policy=Policy(), texts=[""])
    assert unknown.check == "unknown"
    assert unknown.policy.local_only
    with pytest.raises(LibraryError, match="RESULT_NOT_DELIVERED"):
        decide(delivered=False, origin="delivered", policy=Policy(), texts=[body])


def test_replaced_file_stays_pending(store: Store) -> None:
    ref = store.objects.put(A, "body", DATA)
    path = store.objects.object_path(ref.sha256)
    foreign = bytes(len(DATA))
    path.write_bytes(foreign)
    with pytest.raises(LibraryError, match="OBJECT_DIGEST_MISMATCH"):
        store.objects.release(A)
    assert path.read_bytes() == foreign
    assert store.objects.usage()["collecting"] == 1
    path.write_bytes(DATA)
    store.objects.collect()
    assert not any(store.objects.usage().values())


def test_missing_root_blocks_reopen(store: Store) -> None:
    store.objects.put(A, "body", DATA)
    store.close()
    root = store.objects.root
    root.rename(root.with_name("moved"))
    with pytest.raises(LibraryError, match="LIBRARY_STORAGE_INVALID"):
        Store(store.settings).open()
    assert not root.exists()
