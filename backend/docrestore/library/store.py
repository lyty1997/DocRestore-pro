# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""持有资料库独占租约，协调连接、身份和应用生命周期。"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from threading import RLock
from typing import ParamSpec, TypeVar
from weakref import WeakValueDictionary

from pydantic import Field

from docrestore.utils.async_lifecycle import finish_before_cancel
from docrestore.runtime._atomic import rename_noreplace

from .contracts import Contract, LibraryError, Principal, canonical, new_id
from .files import private_dir, publish, read_file, sync_dir
from .schema import VERSION, connect, migrate, require_initial_database
from .objects import Objects
from .settings import LibrarySettings

_P = ParamSpec("_P")
_T = TypeVar("_T")


class Identity(Contract):
    store_id: str = Field(pattern="^[a-f0-9]{32}$")


class Head(Identity):
    sequence: int = Field(ge=0)
    digest: str = Field(pattern="^(?:[a-f0-9]{64})?$")


def load_head(settings: LibrarySettings) -> Head:
    return Head.model_validate_json(read_file(settings.head, 1024))


def _check_initial_layout(settings: LibrarySettings, identity: Identity) -> None:
    marker = settings.control / "store.json"
    if any(p != settings.control for p in settings.library_root.iterdir()):
        raise LibraryError("LIBRARY_ID_MISMATCH", 503)
    private_dir(settings.control)
    if any(p != marker for p in settings.control.iterdir()):
        raise LibraryError("LIBRARY_ID_MISMATCH", 503)
    if settings.database.exists():
        if not marker.exists():
            raise LibraryError("LIBRARY_ID_MISMATCH", 503)
        require_initial_database(settings.database, identity.store_id)
    if not marker.exists():
        publish(marker, canonical(identity.model_dump()))
    if read_file(marker, 1024) != canonical(identity.model_dump()):
        raise LibraryError("LIBRARY_ID_MISMATCH", 503)


def _bootstrap(settings: LibrarySettings) -> None:
    """初建中断凭独立的初始化记录续办。"""
    if settings.head.exists():
        return
    pending = settings.config_root / "library-init.json"
    if not pending.exists():
        if settings.database.exists() or any(settings.library_root.iterdir()):
            raise LibraryError("LIBRARY_ID_MISMATCH", 503)
        publish(pending, canonical(Identity(store_id=new_id()).model_dump()))
    identity = Identity.model_validate_json(read_file(pending, 1024))
    _check_initial_layout(settings, identity)
    if not settings.database.exists():
        initial_db = settings.db_root / f".init-{identity.store_id}.db"
        initial_db.unlink(missing_ok=True)
        migrate(initial_db, identity.store_id, create=True)
        rename_noreplace(initial_db, settings.database)
        sync_dir(settings.db_root)
    initial = Head(store_id=identity.store_id, sequence=0, digest="")
    publish(settings.head, canonical(initial.model_dump()))


def _initialize(settings: LibrarySettings) -> str:
    """仅三处均为空时创建。已有库不修补或重新分配身份。"""
    marker = settings.control / "store.json"
    pending = settings.config_root / "library-init.json"
    _bootstrap(settings)
    if (
        not marker.exists() or not settings.database.exists()
        or settings.control.is_symlink()
    ):
        raise LibraryError("LIBRARY_ID_MISMATCH", 503)
    head = load_head(settings)
    if Identity.model_validate_json(read_file(marker, 1024)).store_id != head.store_id:
        raise LibraryError("LIBRARY_ID_MISMATCH", 503)
    migrate(settings.database, head.store_id)
    if pending.exists():
        expected = Identity.model_validate_json(read_file(pending, 1024))
        if expected.store_id != head.store_id or head.sequence:
            raise LibraryError("LIBRARY_ID_MISMATCH", 503)
        pending.unlink()
        sync_dir(pending.parent)
    return head.store_id


class Store:
    """单写服务。调用方持有本实例直至在途操作全部退出。"""

    def __init__(
        self, settings: LibrarySettings, *, clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.path = settings.database
        self.clock = clock
        self.id = ""
        self.lock = RLock()
        # 只锁住受管输出到交付的窗口，文件与主库事务继续由工作线程持有 RLock。
        self.delivery = asyncio.Lock()
        self._inputs: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        from .journal import Journal
        from .preparation import Preparations
        self.journal = Journal(self)
        self.objects = Objects(self)
        self.preparations = Preparations(self)
        self._stack = ExitStack()
        self._closing = True
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    def delivery_queue(self, task: str) -> asyncio.Lock:
        """只在事件循环内排队同一任务的多个读取，仍由任务层排斥编辑或重跑。"""
        return self._inputs.setdefault(task, asyncio.Lock())

    def open(self) -> None:
        if self.id:
            raise LibraryError("LIBRARY_ALREADY_OPEN")
        with ExitStack() as stack:
            stack.enter_context(self.settings.lease())
            self.id = _initialize(self.settings)
            self.reconcile()
            self.objects.bind_generation()
            from .backup import recover_runs
            recover_runs(self)
            self.objects.recover()
            with connect(self.path, write=True) as db:
                # 前一进程已经失去独占权。待办保留，不能沿用之前的授权或作业租约。
                db.execute("DELETE FROM grants")
                db.execute(
                    """UPDATE jobs SET state='failed',reason='SERVICE_RESTART',
                    lease=NULL,deadline=NULL WHERE state='claimed'"""
                )
            self._stack = stack.pop_all()
            self._closing = False

    def reconcile(self) -> None:
        self.journal.reconcile()

    def require_running(self) -> None:
        if self._closing:
            raise LibraryError("LIBRARY_UNAVAILABLE", 503)

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """对外读写先在实例锁内核对同一个检查点。启动对账和回收仍可独立执行。"""
        with self.lock, connect(self.path, write=write) as db:
            self.journal.guard(db)
            yield db

    def metadata(self, principal: Principal) -> dict[str, object]:
        principal.require(self.id)
        with self.transaction() as db:
            row = db.execute(
                "SELECT visibility FROM library WHERE store_id=?", (self.id,)
            ).fetchone()
            if not row:
                raise LibraryError("LIBRARY_ID_MISMATCH", 503)
            return {"library_id": self.id, "schema_version": VERSION,
                    "visibility_version": row[0]}

    async def run(
        self, function: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs,
    ) -> _T:
        self.require_running()
        self._running += 1
        self._idle.clear()
        try:
            return await finish_before_cancel(
                asyncio.to_thread(function, *args, **kwargs),
                propagate=(LibraryError, OSError, sqlite3.Error),
            )
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def start(self) -> None:
        try:
            await finish_before_cancel(asyncio.to_thread(self.open))
        except BaseException:
            self.close()
            raise

    async def shutdown(self) -> None:
        self._closing = True

        async def drain() -> None:
            await self.preparations.stop()
            await self._idle.wait()

        try:
            await finish_before_cancel(drain())
        finally:
            self.close()

    def close(self) -> None:
        self._closing = True
        self.journal.pinned = None
        self._stack.close()
