# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""不可中断的后台写入在取消时的收尾。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

_T = TypeVar("_T")


async def finish_before_cancel(
    operation: Awaitable[_T], *, propagate: tuple[type[Exception], ...] = (),
    on_cancel: Callable[[], None] | None = None,
) -> _T:
    """等待不可中断操作退出；指定的收尾错误优先于调用者的取消。"""
    task = asyncio.ensure_future(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if on_cancel is not None:
            on_cancel()
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            failure = task.exception()
            if isinstance(failure, propagate):
                raise failure from None
        raise
