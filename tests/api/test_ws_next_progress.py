# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""_ws_next_progress 单元测试（#30 U3）。

隔离验证「并发等下一条进度 vs 客户端事件」的三个分支，不经 OCR / TestClient /
跨线程队列（asyncio.Queue 非线程安全）：
- 队列先到 → 返回进度对象；
- 客户端断连（receive 抛 WebSocketDisconnect）→ 向上传播；
- 客户端主动发帧（receive 返回消息）→ 返回 None（调用方 continue）。

顺带保证另一路未完成的 future 被 cancel，不泄漏悬挂 task。
"""

from __future__ import annotations

import asyncio

import pytest
from starlette.websockets import WebSocketDisconnect

from docrestore.api.routes import _ws_next_progress
from docrestore.models import TaskProgress


class _HangingReceiveWS:
    """receive() 永远挂起（模拟无客户端事件时只等队列）。"""

    async def receive(self) -> dict[str, str]:
        await asyncio.Future()  # 永挂
        raise AssertionError("unreachable")  # pragma: no cover


class _DisconnectWS:
    """receive() 立即抛 WebSocketDisconnect（模拟断连）。"""

    async def receive(self) -> dict[str, str]:
        raise WebSocketDisconnect(code=1001)


class _ClientMessageWS:
    """receive() 立即返回一条客户端消息（非断连）。"""

    async def receive(self) -> dict[str, str]:
        return {"type": "websocket.receive", "text": "ping"}


@pytest.mark.asyncio
async def test_returns_queued_progress_when_queue_ready() -> None:
    """队列有进度 + 客户端无事件 → 返回该进度。"""
    q: asyncio.Queue[TaskProgress] = asyncio.Queue(maxsize=1)
    progress = TaskProgress(stage="ocr", message="处理中")
    await q.put(progress)

    got = await _ws_next_progress(_HangingReceiveWS(), q)  # type: ignore[arg-type]

    assert got is progress


@pytest.mark.asyncio
async def test_raises_on_client_disconnect() -> None:
    """客户端断连（receive 抛 WebSocketDisconnect）→ 向上传播。"""
    q: asyncio.Queue[TaskProgress] = asyncio.Queue(maxsize=1)  # 空队列，get 挂起

    with pytest.raises(WebSocketDisconnect):
        await _ws_next_progress(_DisconnectWS(), q)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_returns_none_on_client_message() -> None:
    """客户端主动发帧（非断连）→ 返回 None（调用方 continue）。"""
    q: asyncio.Queue[TaskProgress] = asyncio.Queue(maxsize=1)  # 空队列

    got = await _ws_next_progress(_ClientMessageWS(), q)  # type: ignore[arg-type]

    assert got is None
