# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""受管的逐项后台准备。终止时等待实际线程，未发布的操作可在原实例续办。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3

from docrestore.pipeline.task_manager import TaskManager

from .cleanup import sweep
from .removals import clean
from .contracts import LibraryError, Principal
from .delivery import TaskInput, prepare_task
from .schema import connect
from .staging import attempt_for, failure, input_for, publish_stage
from .store import Store
from .text import read_text

logger = logging.getLogger(__name__)


def _pending(store: Store) -> list[str]:
    with connect(store.path) as db:
        return [row[0] for row in db.execute(
            "SELECT id FROM operations WHERE state='preparing' ORDER BY created,id"
        )]


class Preparations:
    def __init__(self, store: Store) -> None:
        self.store = store
        self._active: dict[str, asyncio.Task[None]] = {}
        self._unfinished: dict[str, str] = {}
        self._slots = asyncio.Semaphore(2)
        self._scanner: asyncio.Task[None] | None = None

    async def start(self, manager: TaskManager) -> None:
        for operation in await self.store.run(_pending, self.store):
            self.enqueue(operation, manager)
        self._scanner = asyncio.create_task(self._scan())

    def enqueue(self, operation: str, manager: TaskManager | None) -> None:
        if operation not in self._active and operation not in self._unfinished:
            self._active[operation] = asyncio.create_task(
                self._prepare(operation, manager)
            )

    async def _fail(self, operation: str, code: str) -> None:
        try:
            await self.store.run(failure, self.store, operation, code)
        except (LibraryError, sqlite3.Error, OSError) as error:
            self._unfinished[operation] = code
            logger.warning("准备失败收尾未完成 %s", type(error).__name__)
        else:
            self._unfinished.pop(operation, None)

    async def _scan_once(self) -> None:
        for operation, code in list(self._unfinished.items()):
            await self._fail(operation, code)
        for name, scan in (("来源", clean), ("暂存", sweep)):
            try:
                await self.store.run(scan, self.store)
            except (LibraryError, sqlite3.Error, OSError) as exc:
                logger.warning("%s回收未完成，错误类型 %s", name, type(exc).__name__)

    async def _scan(self) -> None:
        while True:
            await self._scan_once()
            await asyncio.sleep(60)

    async def _prepare(self, operation: str, manager: TaskManager | None) -> None:
        store = self.store
        try:
            async with self._slots:
                data = await store.run(input_for, store, operation)
                if not data:
                    return
                kind, source = data
                attempt = attempt_for(operation)
                if isinstance(source, TaskInput):
                    if manager is None:
                        raise LibraryError("RESULT_NOT_DELIVERED")
                    item = await prepare_task(
                        store, Principal(store.id, "owner"), manager, source, attempt,
                    )
                else:
                    item = await store.run(read_text, store, source, attempt, kind)
                await store.run(publish_stage, store, item)
        except Exception as exc:
            # 错误对象可能包含原文或路径，只记录稳定原因与异常类型。
            code = exc.code if isinstance(exc, LibraryError) else "PREPARATION_FAILED"
            logger.warning("逐项准备失败 %s %s", code, type(exc).__name__)
            await self._fail(operation, code)
        finally:
            self._active.pop(operation, None)

    async def stop(self) -> None:
        jobs = list(self._active.values())
        if self._scanner is not None:
            jobs.append(self._scanner)
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        self._active.clear()
        self._scanner = None
