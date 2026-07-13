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

"""#26.1 回归：_stop_ppocr_server 取消路径必须 SIGKILL 兜底、且杀后才 _untrack_pgid。

原实现在 killpg 之前就 _untrack_pgid，且 CancelledError 未被捕获会跳过 SIGKILL 升级
→ 无响应的 vLLM 进程组既无人再杀、也不在 atexit/SIGHUP 兜底名单，独占 GPU 显存。
"""

from __future__ import annotations

import asyncio
import signal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from docrestore.ocr.engine_manager import EngineManager
from docrestore.pipeline.config import OCRConfig


def _make_manager() -> EngineManager:
    return EngineManager(
        OCRConfig(model="paddle-ocr/ppocr-v4", gpu_id="0"),
        asyncio.Lock(),
    )


@pytest.mark.asyncio
async def test_cancelled_stop_still_sigkills_then_untracks() -> None:
    """取消（wait 抛 CancelledError）时仍 SIGKILL，且 _untrack_pgid 在杀之后。"""
    manager = _make_manager()
    proc = MagicMock()
    proc.pid = 424242
    proc.stderr = None
    # wait_for(proc.wait()) 时被取消 → 走 except CancelledError 分支
    proc.wait = AsyncMock(side_effect=asyncio.CancelledError)
    manager._ppocr_server_proc = proc  # noqa: SLF001
    manager._ppocr_drain_tasks = []  # noqa: SLF001

    order: list[str] = []

    def _record_killpg(pid: int, sig: int) -> None:
        order.append(f"killpg:{sig}")

    def _record_untrack(pid: int) -> None:
        order.append("untrack")

    with (
        patch(
            "docrestore.ocr.engine_manager.os.killpg",
            side_effect=_record_killpg,
        ) as killpg,
        patch(
            "docrestore.ocr.engine_manager._untrack_pgid",
            side_effect=_record_untrack,
        ) as untrack,
        pytest.raises(asyncio.CancelledError),
    ):
        await manager._stop_ppocr_server()  # noqa: SLF001

    kill_signals = [call.args[1] for call in killpg.call_args_list]
    # 取消路径不跳过 SIGKILL 升级（原实现会漏）
    assert signal.SIGKILL in kill_signals
    # _untrack_pgid 被调用（且在 SIGKILL 之后，而非杀之前）
    untrack.assert_called_once_with(424242)
    assert order.index("untrack") > order.index(f"killpg:{int(signal.SIGKILL)}")
    # 句柄清空（finally）
    assert manager._ppocr_server_proc is None  # noqa: SLF001
    assert manager._ppocr_drain_tasks == []  # noqa: SLF001


@pytest.mark.asyncio
async def test_normal_stop_untracks_after_kill() -> None:
    """正常关闭：SIGTERM 后进程退出，_untrack_pgid 仍在 finally 调用一次。"""
    manager = _make_manager()
    proc = MagicMock()
    proc.pid = 111
    proc.stderr = None
    proc.wait = AsyncMock(return_value=0)
    manager._ppocr_server_proc = proc  # noqa: SLF001
    manager._ppocr_drain_tasks = []  # noqa: SLF001

    with (
        patch("docrestore.ocr.engine_manager.os.killpg"),
        patch(
            "docrestore.ocr.engine_manager._untrack_pgid",
        ) as untrack,
    ):
        await manager._stop_ppocr_server()  # noqa: SLF001

    untrack.assert_called_once_with(111)
    assert manager._ppocr_server_proc is None  # noqa: SLF001
