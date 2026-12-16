# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""仅在独立的合成测试进程中触发立即退出，保留真实的未收尾文件与事务。"""

from __future__ import annotations

import multiprocessing
import os
from typing import NoReturn
from unittest.mock import patch

from docrestore.library import backup, journal, removals
from docrestore.library.contracts import Principal
from docrestore.library.settings import LibrarySettings
from docrestore.library.store import Store
from docrestore.runtime import _atomic


def _interrupt(
    settings: LibrarySettings, point: str, source: str, revision: str, key: str,
) -> None:
    if multiprocessing.parent_process() is None:
        raise RuntimeError("中断演练只能在测试子进程执行")

    def interrupt(*args: object, **kwargs: object) -> NoReturn:
        os._exit(73)

    store = Store(settings)
    store.open()
    owner = Principal(store.id, "owner")
    if point == "manifest":
        with patch.object(_atomic, "_publish_temporary", new=interrupt):
            backup.create(store, owner, backup.BackupRequest(formal_only=True))
    elif point in ("before", "unpinned", "durable"):
        module, name = {
            "before": (journal, "publish"),
            "unpinned": (journal, "replace_head"),
            "durable": (removals, "apply_limit"),
        }[point]
        with patch.object(module, name, new=interrupt):
            removals.stop(store, owner, source, revision, key)
    elif point == "committed":
        removals.stop(store, owner, source, revision, key)
        interrupt()
    elif point == "cleaned":
        removals.delete(store, owner, source, revision, key)
        interrupt()
    raise RuntimeError("未到达中断点")


def crash(
    store: Store, point: str, source: str = "", revision: str = "", key: str = "",
) -> None:
    store.close()
    process = multiprocessing.get_context("spawn").Process(
        target=_interrupt, args=(store.settings, point, source, revision, key),
    )
    process.start()
    try:
        process.join(40)
        assert process.exitcode == 73
    finally:
        if process.is_alive():
            process.kill()
            process.join(10)
        process.close()
