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

"""ocr 层公共测试替身：记录调用的假 ProcessSupervisor。

进程管理本身的语义（信号时序、兜底名单、/proc 扫描）在
``tests/supervisor/`` 覆盖；这里的替身只用来断言 **ocr 层的编排**：
drain 取消与终止的先后、句柄是否清空、spawn 参数是否按引擎特性传对。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from docrestore.supervisor.base import (
    StaleProcess,
    StaleScanRule,
    StdioSpec,
    SupervisedProcess,
)


def make_supervised_process(
    pid: int = 4242,
    *,
    isolate_group: bool = True,
    stdout: object | None = None,
    stderr: object | None = None,
    wait_result: object = 0,
) -> SupervisedProcess:
    """造一个包着 MagicMock 的受管进程句柄（不启动真进程）。

    ``wait_result`` 为异常实例时，``wait()`` 抛出它——用于模拟取消/超时路径。
    """
    raw = MagicMock()
    raw.pid = pid
    raw.stdout = stdout
    raw.stderr = stderr
    raw.returncode = None
    if isinstance(wait_result, BaseException):
        raw.wait = AsyncMock(side_effect=wait_result)
    else:
        raw.wait = AsyncMock(return_value=wait_result)
    return SupervisedProcess(
        raw=cast("asyncio.subprocess.Process", raw),
        isolate_group=isolate_group,
    )


class SpySupervisor:
    """记录调用的假 supervisor（结构上满足 ``ProcessSupervisor``）。

    ``events`` 按发生顺序记录动作名，供"先杀后摘""先取消 drain 再终止"这类
    顺序断言使用。
    """

    def __init__(self, proc: SupervisedProcess | None = None) -> None:
        self.next_proc = proc if proc is not None else make_supervised_process()
        self.spawn_calls: list[dict[str, object]] = []
        self.tracked: list[SupervisedProcess] = []
        self.untracked: list[SupervisedProcess] = []
        self.terminated: list[tuple[SupervisedProcess, float]] = []
        self.scan_calls: list[Sequence[StaleScanRule]] = []
        self.terminated_stale: list[StaleProcess] = []
        self.stale_found: list[StaleProcess] = []
        # 让 terminate_tree 抛出指定异常，模拟取消/失败路径
        self.terminate_error: BaseException | None = None
        self.events: list[str] = []

    async def spawn(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdio: StdioSpec,
        isolate_group: bool = False,
        die_with_parent: bool = False,
    ) -> SupervisedProcess:
        """记录 spawn 参数并返回预置句柄。"""
        self.spawn_calls.append({
            "argv": list(argv),
            "env": None if env is None else dict(env),
            "stdio": stdio,
            "isolate_group": isolate_group,
            "die_with_parent": die_with_parent,
        })
        self.events.append("spawn")
        return self.next_proc

    async def terminate_tree(
        self,
        proc: SupervisedProcess,
        *,
        grace_seconds: float,
    ) -> None:
        """记录终止调用；``terminate_error`` 非空时抛出它（含 untrack 语义）。"""
        self.terminated.append((proc, grace_seconds))
        self.events.append("terminate_tree")
        # 真实实现在 finally 里 untrack，替身保持同一可观察语义
        self.untracked.append(proc)
        self.events.append("untrack")
        if self.terminate_error is not None:
            raise self.terminate_error

    def track_for_emergency_cleanup(self, proc: SupervisedProcess) -> None:
        """记录登记兜底。"""
        self.tracked.append(proc)
        self.events.append("track")

    def untrack(self, proc: SupervisedProcess) -> None:
        """记录摘除兜底。"""
        self.untracked.append(proc)
        self.events.append("untrack")

    def scan_stale(self, rules: Sequence[StaleScanRule]) -> list[StaleProcess]:
        """记录扫描规则并返回预置命中列表。"""
        self.scan_calls.append(list(rules))
        self.events.append("scan_stale")
        return list(self.stale_found)

    def terminate_stale(
        self,
        stale: StaleProcess,
        *,
        grace_seconds: float = 3.0,
    ) -> None:
        """记录残留清理调用。"""
        del grace_seconds
        self.terminated_stale.append(stale)
        self.events.append("terminate_stale")


@pytest.fixture
def spy_supervisor() -> SpySupervisor:
    """待注入的假 supervisor。"""
    return SpySupervisor()
