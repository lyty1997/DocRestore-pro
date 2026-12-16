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
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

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
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from starlette.websockets import WebSocket, WebSocketDisconnect

from docrestore.api import routes
from docrestore.api.routes import _ws_next_progress
from docrestore.models import TaskProgress
from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import TaskManager, TaskStatus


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


async def test_asgi_disconnect_ends_receive_loop() -> None:
    """原始 receive 返回断连帧，不能继续读取已断开的连接。"""
    ws = WebSocket({"type": "websocket"}, AsyncMock(side_effect=[
        {"type": "websocket.connect"}, {"type": "websocket.disconnect", "code": 1001},
    ]), AsyncMock())
    await ws.accept()
    with pytest.raises(WebSocketDisconnect) as disconnected:
        await _ws_next_progress(ws, asyncio.Queue())
    assert disconnected.value.code == 1001


async def test_client_message_does_not_consume_last_progress() -> None:
    """同时可读时，忽略客户端消息不能丢掉最后一条进度。"""
    ws = WebSocket({"type": "websocket"}, AsyncMock(side_effect=[
        {"type": "websocket.connect"}, {"type": "websocket.receive", "text": "ack"},
    ]), AsyncMock())
    await ws.accept()
    queue: asyncio.Queue[TaskProgress] = asyncio.Queue(1)
    terminal = TaskProgress(stage="completed")
    queue.put_nowait(terminal)
    assert await _ws_next_progress(ws, queue) is terminal


async def test_cancelled_subscription_releases_both_waiters() -> None:
    reading = asyncio.Event()
    released = asyncio.Event()

    async def receive() -> dict[str, str]:
        reading.set()
        try:
            await asyncio.Future[None]()
        finally:
            released.set()
        raise AssertionError("读取应已取消")

    ws = WebSocket({"type": "websocket"}, receive, AsyncMock())
    queue: asyncio.Queue[TaskProgress] = asyncio.Queue(1)
    waiting = asyncio.create_task(_ws_next_progress(ws, queue))
    await asyncio.wait_for(reading.wait(), 2)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    queue.put_nowait(TaskProgress(stage="completed"))
    await asyncio.sleep(0)
    assert released.is_set()
    assert queue.qsize() == 1


async def test_ws_close_during_waiter_cleanup_preserves_cancellation() -> None:
    """进度刚到时客户端关闭，外层取消不能再次打断接收端的收尾。"""
    cleaning, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def receive() -> dict[str, str]:
        try:
            await asyncio.Future[None]()
        finally:
            cleaning.set()
            await release.wait()
            finished.set()
        raise AssertionError("读取应已取消")

    ws = WebSocket({"type": "websocket"}, receive, AsyncMock())
    queue: asyncio.Queue[TaskProgress] = asyncio.Queue(1)
    queue.put_nowait(TaskProgress(stage="render"))
    waiting = asyncio.create_task(_ws_next_progress(ws, queue))
    await asyncio.wait_for(cleaning.wait(), 2)
    waiting.cancel("client closed")
    release.set()
    with pytest.raises(asyncio.CancelledError, match="client closed"):
        await waiting
    assert finished.is_set()


async def test_first_snapshot_is_not_replayed_as_a_new_event(tmp_path: Path) -> None:
    manager = TaskManager(Pipeline(PipelineConfig()))
    task = manager.create_task(str(tmp_path), str(tmp_path / "out"))
    manager.publish_progress(task.task_id, TaskProgress(stage="preprocess"))
    ws = AsyncMock(spec=WebSocket)
    ws.receive.side_effect = _HangingReceiveWS().receive
    sent = asyncio.Event()
    stages: list[str] = []

    async def record(frame: dict[str, str]) -> None:
        stages.append(frame["stage"])
        sent.set()

    ws.send_json.side_effect = record
    with patch.object(routes, "_get_manager", return_value=manager):
        running = asyncio.create_task(routes.ws_task_progress(task.task_id, ws))
        try:
            await asyncio.wait_for(sent.wait(), 2)
            sent.clear()
            await asyncio.wait({running}, timeout=0.05)
            task.status = TaskStatus.COMPLETED
            manager.publish_progress(task.task_id, TaskProgress(stage="completed"))
            await asyncio.wait_for(running, 2)
            assert stages == ["preprocess", "completed"]
            assert manager.subscriber_count(task.task_id) == 0
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            await manager.shutdown()


@pytest.mark.parametrize("when", ["first", "later"])
async def test_terminal_during_send_reaches_socket_before_close(
    tmp_path: Path, when: str,
) -> None:
    """上一帧未发完时任务终止，关闭连接前还应发送真正的终结帧。"""
    manager = TaskManager(Pipeline(PipelineConfig()))
    task = manager.create_task(str(tmp_path), str(tmp_path / "out"))
    manager.publish_progress(task.task_id, TaskProgress(stage="preprocess"))
    ws = AsyncMock(spec=WebSocket)
    ws.receive.side_effect = _HangingReceiveWS().receive
    stages: list[str] = []

    async def record(frame: dict[str, str]) -> None:
        stages.append(frame["stage"])
        if when == "later" and frame["stage"] == "preprocess":
            manager.publish_progress(task.task_id, TaskProgress(stage="clean"))
        elif frame["stage"] != "failed":
            assert await manager.cancel_task(task.task_id) == ""

    ws.send_json.side_effect = record
    with patch.object(routes, "_get_manager", return_value=manager):
        await asyncio.wait_for(routes.ws_task_progress(task.task_id, ws), 2)
    assert stages == (["preprocess", "clean", "failed"] if when == "later"
                      else ["preprocess", "failed"])
    ws.close.assert_awaited_once()
    assert manager.subscriber_count(task.task_id) == 0


async def test_publisher_cannot_replace_terminal_during_cleanup(tmp_path: Path) -> None:
    manager = TaskManager(Pipeline(PipelineConfig()))
    task = manager.create_task(str(tmp_path), str(tmp_path / "out"))
    queue = await manager.subscribe_progress(task.task_id)
    assert queue is not None
    assert await manager.cancel_task(task.task_id) == ""
    manager.publish_progress(task.task_id, TaskProgress(stage="render"))
    await asyncio.sleep(0)
    assert task.progress is not None
    assert task.progress.stage == "failed"
    assert queue.get_nowait() is task.progress
    await manager.unsubscribe_progress(task.task_id, queue)
