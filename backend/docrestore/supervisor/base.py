# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""ProcessSupervisor 契约：子进程启动、进程树终止、紧急兜底与残留扫描。

冻结签名与每方法契约见 ``docs/zh/backend/process-supervisor.md`` §4。

本模块只描述**平台无关**语义，刻意不出现 ``pgid`` / ``killpg`` / ``SIGHUP``
等 POSIX 词汇——它们属于实现细节（``posix``），Windows 侧换成 Job Object
时接口形状不动。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class ProcessTerminationError(RuntimeError):
    """受管进程树终止或持久所有权摘管未能完整确认。"""

    code = "PROCESS_TERMINATION_UNCONFIRMED"

    def __init__(self, process_id: int) -> None:
        self.process_id = process_id
        super().__init__(self.code)


@dataclass(frozen=True, slots=True)
class StdioSpec:
    """子进程三条标准流是否走管道，以及 StreamReader 单行上限。

    ``buffer_limit=None`` 表示沿用实现的默认单行上限（POSIX 实现为 64KB，
    与 asyncio 默认一致）。OCR worker 的单行 JSON 可能含坐标/图片数据，需要
    显式抬高；ppocr-server 只走日志行，用默认即可。
    """

    stdin: bool = False
    stdout: bool = False
    stderr: bool = False
    buffer_limit: int | None = None
    merged_log_fd: int | None = None

    def __post_init__(self) -> None:
        """合并日志使用调用方打开的描述符，不能同时请求输出管道。"""
        if self.merged_log_fd is not None and (
            self.merged_log_fd < 0 or self.stdout or self.stderr
        ):
            raise ValueError("合并日志需要有效描述符，且不能同时打开输出管道")


class ProcessCleanupHandle(Protocol):
    """与某一个受管句柄绑定的平台清理资源。

    POSIX production 用它持有 liveness-pipe writer。该资源必须跟
    ``SupervisedProcess`` 实例同寿命，不得按裸 PID 放入另一份 map。
    """

    def close(self) -> None:
        """幂等关闭清理资源。"""
        ...


@dataclass(frozen=True, slots=True)
class SupervisedProcess:
    """受管子进程句柄。

    ``isolate_group`` 记录 spawn 时是否要求独占进程组/作业对象——终止时据此
    决定"整组一起杀"还是"只杀这一个进程"，调用方无需再记住这件事。

    平台实现可继承本类追加自己的令牌（Windows 侧的 job handle 等），子类同样
    需声明 ``frozen=True, slots=True``。
    """

    raw: asyncio.subprocess.Process
    isolate_group: bool
    cleanup_handle: ProcessCleanupHandle | None = None

    @property
    def pid(self) -> int:
        """子进程 pid。"""
        return self.raw.pid

    @property
    def returncode(self) -> int | None:
        """退出码；``None`` 表示仍在运行（或尚未被 wait 收割）。"""
        return self.raw.returncode

    @property
    def stdin(self) -> asyncio.StreamWriter | None:
        """stdin 写端；spawn 时未开管道则为 ``None``。"""
        return self.raw.stdin

    @property
    def stdout(self) -> asyncio.StreamReader | None:
        """stdout 读端；spawn 时未开管道则为 ``None``。"""
        return self.raw.stdout

    @property
    def stderr(self) -> asyncio.StreamReader | None:
        """stderr 读端；spawn 时未开管道则为 ``None``。"""
        return self.raw.stderr

    async def wait(self) -> int:
        """等待子进程退出并返回退出码。"""
        return await self.raw.wait()


@dataclass(frozen=True, slots=True)
class StaleScanRule:
    """残留进程匹配规则。

    - ``all_of``：命令行须**同时**包含的全部子串（空元组视为不匹配任何进程）。
    - ``require_orphan``：仅当该进程已被 init 接管（父进程消失）才算残留。
      用于 vLLM EngineCore 这类 fork 后重写 cmdline 的子进程——它不含
      ``paddleocr`` 关键字，且别家可能有活着的同名进程，只有成孤儿才该清理。
    """

    all_of: tuple[str, ...]
    require_orphan: bool = False


@dataclass(frozen=True, slots=True)
class StaleProcess:
    """扫描命中的残留进程。

    ``group_token`` 由实现解释（POSIX 为 pgid，Windows 为作业标识），调用方
    只把它原样交回 ``terminate_stale``，不做算术。
    """

    pid: int
    group_token: int
    cmdline: str


@runtime_checkable
class ProcessSupervisor(Protocol):
    """子进程生命周期管理接口。

    调用方只依赖本协议；POSIX 的进程组、liveness watchdog、SIGHUP、``/proc`` 扫描
    全部关在实现类内部。
    """

    async def spawn(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdio: StdioSpec,
        isolate_group: bool = False,
        die_with_parent: bool = False,
    ) -> SupervisedProcess:
        """启动子进程。

        - ``isolate_group=True``：子进程独占进程组/作业对象，便于整树终止。
        - ``die_with_parent=True``：父进程死亡时整个受管树必须收口
          （覆盖父进程被 ``kill -9`` 的场景）。该语义只能与
          ``isolate_group=True`` 同时使用；平台无法完整提供时 fail-closed。

        **不**自动登记紧急兜底名单——由调用方显式
        ``track_for_emergency_cleanup``，保持"谁 spawn 谁负责"可读。

        启动失败（可执行文件不存在、权限不足等）原样上抛 ``OSError``。
        """
        ...

    async def terminate_tree(
        self,
        proc: SupervisedProcess,
        *,
        grace_seconds: float,
    ) -> None:
        """终止进程（树）：优雅信号 → 最长 ``grace_seconds`` → 强杀。

        ``proc.isolate_group`` 决定作用于整组还是单进程。只有已经证明整个受管
        树消失且持久摘管成功时才完成 ``untrack``；未确认路径保留兜底登记并
        fail-loud（#26）。

        - 进程已退出且持久摘管成功：静默返回。
        - 被 cancel：先强杀兜底；摘管失败时保留登记，再重抛原
          ``CancelledError``（否则取消语义会被清理错误覆盖）。
        - KILL 后确认超时、信号/确认 ``OSError``，或非取消路径的持久摘管
          失败：保留兜底登记并抛稳定 ``ProcessTerminationError``。
        """
        ...

    def track_for_emergency_cleanup(self, proc: SupervisedProcess) -> None:
        """登记到进程级紧急兜底（幂等）。

        覆盖优雅关停走不到的退出路径：解释器 ``atexit``、终端断开等。要求
        ``proc.isolate_group=True``——非独占进程组的句柄无法安全整组终止，
        实现须拒绝而非降级（否则可能误杀调用方自己所在的进程组）。
        """
        ...

    def untrack(self, proc: SupervisedProcess) -> None:
        """从紧急兜底名单移除（幂等；未登记过也不报错）。"""
        ...

    def scan_stale(self, rules: Sequence[StaleScanRule]) -> list[StaleProcess]:
        """扫描系统内命中任一规则的残留进程（只查不杀）。

        用于启动时清理上一轮异常退出的遗留。平台不支持扫描或读取失败时返回
        空列表——扫描是兜底手段，其自身失败不该阻断启动。
        """
        ...

    def terminate_stale(
        self,
        stale: StaleProcess,
        *,
        grace_seconds: float = 3.0,
    ) -> None:
        """同步终止残留进程组：优雅信号 → 轮询 ``grace_seconds`` → 强杀。

        同步实现，可在 ``atexit`` / 信号处理器等不能 ``await`` 的上下文调用。
        """
        ...
