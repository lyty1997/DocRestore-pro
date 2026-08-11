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

"""supervisor 测试公共设施：隔离的实现实例 + 可编程的假子进程。

这些测试**绝不启动真实进程、绝不真发信号**：``os.killpg`` 一律打桩，
非独占进程组的路径走假进程自己的 terminate/kill 记录。
"""

from __future__ import annotations

import asyncio
import signal
from typing import cast

import pytest

from docrestore.supervisor.base import SupervisedProcess
from docrestore.supervisor.posix import PosixProcessSupervisor

# 假进程 wait() 里模拟"迟迟不退"用的睡眠时长（远大于测试给的 grace）
_LONG_SLEEP_SECONDS = 3600


class FakeRawProcess:
    """可编程 ``wait()`` 的假 asyncio 子进程。

    - ``hang_wait_calls``：前 N 次 ``wait()`` 挂住（触发调用方的 grace 超时）
    - ``wait_error``：首次 ``wait()`` 抛出该异常（模拟取消）
    - ``signals``：经 terminate/kill 收到的信号（非独占进程组路径）
    """

    def __init__(
        self,
        pid: int = 4242,
        *,
        hang_wait_calls: int = 0,
        wait_error: BaseException | None = None,
        returncode: int | None = None,
    ) -> None:
        self.pid = pid
        self.returncode = returncode
        self.wait_calls = 0
        self.signals: list[int] = []
        self._hang_wait_calls = hang_wait_calls
        self._wait_error = wait_error

    async def wait(self) -> int:
        """按预设行为返回 / 挂住 / 抛异常。"""
        self.wait_calls += 1
        if self._wait_error is not None and self.wait_calls == 1:
            raise self._wait_error
        if self.wait_calls <= self._hang_wait_calls:
            await asyncio.sleep(_LONG_SLEEP_SECONDS)
        return 0

    def terminate(self) -> None:
        """记录单进程 SIGTERM。"""
        self.signals.append(signal.SIGTERM)

    def kill(self) -> None:
        """记录单进程 SIGKILL。"""
        self.signals.append(signal.SIGKILL)


def fake_process(
    pid: int = 4242,
    *,
    isolate_group: bool = True,
    hang_wait_calls: int = 0,
    wait_error: BaseException | None = None,
) -> tuple[SupervisedProcess, FakeRawProcess]:
    """造受管句柄，同时返回底层假进程以便断言收到的信号。"""
    raw = FakeRawProcess(
        pid,
        hang_wait_calls=hang_wait_calls,
        wait_error=wait_error,
    )
    proc = SupervisedProcess(
        raw=cast("asyncio.subprocess.Process", raw),
        isolate_group=isolate_group,
    )
    return proc, raw


@pytest.fixture
def supervisor() -> PosixProcessSupervisor:
    """全新实例：兜底名单是实例状态，测试之间天然隔离。"""
    return PosixProcessSupervisor()
