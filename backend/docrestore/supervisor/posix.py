# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""ProcessSupervisor 的 POSIX 实现：进程组隔离 + 多层兜底清理。

``start_new_session=True`` 让子进程成为 session leader（pid == pgid），因此
它自己 fork 的孙进程（vLLM EngineCore 等）都在同一进程组内，``killpg`` 一次
即可整树带走。

多层兜底覆盖不同退出路径（缺一层就有一类退出方式会留下独占 GPU 显存的
孤儿进程）：

- A. ``atexit`` —— uvicorn force-quit / ``sys.exit`` 等解释器正常收尾
- B. liveness-pipe watchdog —— 父进程被 ``kill -9``，常驻组长立即整组强杀
- C. ``SIGHUP`` handler —— 终端关闭 / SSH 断开（uvicorn 不接管 SIGHUP）
- D. production 精确所有权恢复 / 开发入口历史扫描

watchdog 与目标及其孙进程共享独占进程组，host 死亡时不再存在
PDEATHSIG 仅作用于直属子进程的盲区。

设计文档：``docs/zh/backend/process-supervisor.md``。
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import logging
import os
from pathlib import Path
import signal
import sys
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from types import FrameType

from docrestore.supervisor.base import (
    ProcessCleanupHandle,
    ProcessTerminationError,
    StaleProcess,
    StaleScanRule,
    StdioSpec,
    SupervisedProcess,
)
from docrestore.supervisor.ownership import (
    ManagedProcessGroup,
    managed_process_group_has_live_identity,
    live_process_group_members,
    RuntimeOwnershipError,
    RuntimeOwnershipRecord,
    RuntimeProcessOwnershipRegistry,
    snapshot_managed_process_group,
)

logger = logging.getLogger(__name__)

# asyncio.streams 的默认单行上限（``_DEFAULT_LIMIT``，私有不可依赖）。
# 显式钉住而非透传 None，好处是 asyncio 将来改默认值也不会悄悄改变本项目
# 子进程的行为；需要更大上限的调用方走 ``StdioSpec.buffer_limit``。
DEFAULT_STDIO_LIMIT = 1 << 16

# 紧急兜底默认宽限期（秒）：SIGTERM 后最长等这么久再 SIGKILL。
DEFAULT_EMERGENCY_GRACE_SECONDS = 3.0
KILL_CONFIRM_TIMEOUT_SECONDS = 1.0

# SIGHUP 是**进程级**资源：只能安装一次 handler，但可能存在多个 supervisor
# 实例（测试、将来的多形态装配）。因此 handler 放模块级，遍历所有存活实例的
# 兜底名单；名单本身仍是实例状态，测试之间天然隔离。
_live_supervisors: weakref.WeakSet[PosixProcessSupervisor] = weakref.WeakSet()
_sighup_handler_installed = False

_WATCHDOG_MODULE = "docrestore.supervisor.watchdog"
_WATCHDOG_LIVENESS_TOKEN = b"D"


def _output_streams(stdio: StdioSpec) -> tuple[int | None, int | None]:
    """普通和受管启动都将 stdout/stderr 绑定到同一份已打开的日志。"""
    if stdio.merged_log_fd is not None:
        return stdio.merged_log_fd, asyncio.subprocess.STDOUT
    return (
        asyncio.subprocess.PIPE if stdio.stdout else None,
        asyncio.subprocess.PIPE if stdio.stderr else None,
    )


class _LivenessPipeWriter(ProcessCleanupHandle):
    """与一个 ``SupervisedProcess`` 句柄绑定的 liveness writer。"""

    __slots__ = ("_descriptor",)

    def __init__(self, descriptor: int) -> None:
        self._descriptor: int | None = descriptor

    @property
    def closed(self) -> bool:
        """是否已幂等关闭。"""
        return self._descriptor is None

    def close(self) -> None:
        """关闭 writer；watchdog 读到 EOF 后 fail-closed 整组收口。"""
        descriptor = self._descriptor
        if descriptor is None:
            return
        self._descriptor = None
        with contextlib.suppress(OSError):
            os.close(descriptor)


def _sync_group_is_gone(group: ManagedProcessGroup) -> bool:
    """同步确认保存身份与当前 PGID 都没有活成员。"""
    try:
        return (
            not managed_process_group_has_live_identity(group)
            and not live_process_group_members(group.leader.process_group)
        )
    except RuntimeOwnershipError:
        return False


def _wait_raw_group_gone_sync(pgid: int, *, deadline: float) -> bool:
    """旧 stale-scan 路径按 PGID 有界轮询。"""
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))


def _wait_managed_group_gone_sync(
    group: ManagedProcessGroup,
    *,
    deadline: float,
) -> bool:
    """身份保护路径有界轮询；PGID 被复用时不会把新组当旧组。"""
    while True:
        if _sync_group_is_gone(group):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))


def _kill_group_sync(
    group_or_pgid: ManagedProcessGroup | int,
    grace_seconds: float = DEFAULT_EMERGENCY_GRACE_SECONDS,
) -> bool:
    """同步清理进程组：SIGTERM → 最长 grace_seconds → SIGKILL。

    ``ManagedProcessGroup`` 用于 atexit / ownership 恢复：TERM 与 KILL
    各自发送前都复核保存的不可变身份，避免宽限窗口内 PGID 复用后误杀新组。
    ``int`` 仅保留给旧的 cmdline stale-scan 路径；production ownership
    恢复不走该分支。所有 OSError 静默吞掉：进程退出路径上 logging 可能已
    失效，抛出只会污染退出码。
    """
    if isinstance(group_or_pgid, int):
        pgid = group_or_pgid
        group = None
    else:
        group = group_or_pgid
        pgid = group.leader.process_group
        if not managed_process_group_has_live_identity(group):
            return _sync_group_is_gone(group)
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        return True if group is None else _sync_group_is_gone(group)

    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if group is not None and not managed_process_group_has_live_identity(group):
            return _sync_group_is_gone(group)
        try:
            os.killpg(pgid, 0)  # 探测进程组是否还存活
        except (ProcessLookupError, OSError):
            return True
        time.sleep(0.1)

    if group is not None and not managed_process_group_has_live_identity(group):
        return _sync_group_is_gone(group)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        return True if group is None else _sync_group_is_gone(group)

    deadline = time.monotonic() + KILL_CONFIRM_TIMEOUT_SECONDS
    if group is None:
        return _wait_raw_group_gone_sync(pgid, deadline=deadline)
    return _wait_managed_group_gone_sync(group, deadline=deadline)


def _sighup_handler(signum: int, frame: FrameType | None) -> None:
    """SIGHUP handler：同步清理所有受管进程组后转发 SIGTERM 让上层正常关闭。"""
    del signum, frame
    for supervisor in list(_live_supervisors):
        supervisor.sweep_tracked_sync()
    with contextlib.suppress(ProcessLookupError, OSError):
        os.kill(os.getpid(), signal.SIGTERM)


def _install_sighup_handler() -> None:
    """安装进程级 SIGHUP handler（幂等）。

    SIGINT/SIGTERM 由 uvicorn 自己处理（走 lifespan shutdown + atexit 兜底），
    这里只接管 uvicorn 不管的 SIGHUP（终端关闭 / SSH 断开）。
    """
    global _sighup_handler_installed
    if _sighup_handler_installed:
        return
    _sighup_handler_installed = True

    try:
        signal.signal(signal.SIGHUP, _sighup_handler)
    except (OSError, ValueError, AttributeError):
        # Windows（无 SIGHUP）或非主线程：signal.signal 不可用
        logger.debug("SIGHUP handler 安装失败", exc_info=True)


def _read_proc_stat_fields(pid_str: str) -> list[str] | None:
    """读 ``/proc/{pid}/stat``，按最后一个 ``)`` 切分后返回剩余字段。

    格式：``pid (comm) state ppid pgid sid ...`` —— comm 可能含空格/括号，
    因此必须从右侧的 ``)`` 切，不能直接 split。
    返回字段：``[state, ppid, pgid, sid, ...]``，失败返回 ``None``。
    """
    try:
        with open(f"/proc/{pid_str}/stat", encoding="utf-8") as f:
            stat = f.read()
    except OSError:
        return None
    try:
        rparen = stat.rindex(")")
    except ValueError:
        return None
    return stat[rparen + 2:].split()


def _read_proc_cmdline(pid_str: str) -> str | None:
    """读 ``/proc/{pid}/cmdline``，NUL 分隔符换空格后返回；失败返回 ``None``。"""
    try:
        with open(f"/proc/{pid_str}/cmdline", "rb") as f:
            raw = f.read()
    except OSError:
        return None
    return raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()


def _match_stale(
    pid_str: str,
    rules: Sequence[StaleScanRule],
) -> StaleProcess | None:
    """按规则判定单个 ``/proc`` 条目是否残留，命中则返回记录。

    多条规则取并集：任一命中即算残留。``require_orphan`` 规则额外要求
    ``ppid == 1``（父进程已消失、被 init 接管）。
    """
    cmdline = _read_proc_cmdline(pid_str)
    if not cmdline:
        return None

    candidates = [
        rule for rule in rules
        if rule.all_of and all(token in cmdline for token in rule.all_of)
    ]
    if not candidates:
        return None

    fields = _read_proc_stat_fields(pid_str)
    if fields is None or len(fields) < 3:
        return None
    try:
        pid = int(pid_str)
        ppid = int(fields[1])
        pgid = int(fields[2])
    except ValueError:
        return None

    # 只要有一条命中的规则不要求孤儿，就算残留；全都要求孤儿时才校验 ppid。
    if all(rule.require_orphan for rule in candidates) and ppid != 1:
        return None

    return StaleProcess(pid=pid, group_token=pgid, cmdline=cmdline)


class PosixProcessSupervisor:
    """``ProcessSupervisor`` 的 POSIX 实现。

    兜底名单是**实例**状态（测试之间天然隔离），SIGHUP handler 是**进程**级
    资源（见模块顶部 ``_live_supervisors`` 注释）。
    """

    def __init__(self) -> None:
        # pgid → atexit 回调。键集合即兜底名单本身，单一真相源，不再另存一份
        # pgid 集合（两份状态早晚漂移）。
        self._atexit_callbacks: dict[int, Callable[[], None]] = {}
        # 与回调分开保存：重复 track 只需原子替换身份快照，已注册闭包在真正
        # 执行时读取最新值，避免 server ready 后纳入的孙进程指纹丢失。
        self._tracked_groups: dict[int, ManagedProcessGroup] = {}
        self._runtime_registry: RuntimeProcessOwnershipRegistry | None = None
        self._recovered_group_tokens: tuple[int, ...] = ()
        _live_supervisors.add(self)

    # ── 启动与终止 ────────────────────────────────────────

    async def spawn(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdio: StdioSpec,
        isolate_group: bool = False,
        die_with_parent: bool = False,
    ) -> SupervisedProcess:
        """启动子进程；契约见 ``base.ProcessSupervisor.spawn``。"""
        pipe = asyncio.subprocess.PIPE
        limit = (
            DEFAULT_STDIO_LIMIT
            if stdio.buffer_limit is None
            else stdio.buffer_limit
        )
        if die_with_parent and not isolate_group:
            raise ValueError(
                "die_with_parent 只能与 isolate_group 同时使用",
            )
        if not die_with_parent:
            stdout, stderr = _output_streams(stdio)
            raw = await asyncio.create_subprocess_exec(
                *argv,
                stdin=pipe if stdio.stdin else None,
                stdout=stdout,
                stderr=stderr,
                env=None if env is None else dict(env),
                limit=limit,
                # 独立 session（pid == pgid == sid），便于整树清理。
                start_new_session=isolate_group,
            )
            return SupervisedProcess(raw=raw, isolate_group=isolate_group)

        if sys.platform != "linux" or not hasattr(os, "pipe2"):
            raise RuntimeError("die_with_parent watchdog 仅支持 Linux")
        return await self._spawn_with_liveness_watchdog(
            argv,
            env=env,
            stdio=stdio,
            limit=limit,
        )

    @staticmethod
    async def _spawn_with_liveness_watchdog(
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None,
        stdio: StdioSpec,
        limit: int,
    ) -> SupervisedProcess:
        """启动独占 session 的常驻 watchdog，不使用 ``preexec_fn``。"""
        if not argv:
            raise ValueError("argv 不得为空")
        pipe = asyncio.subprocess.PIPE
        read_descriptor, write_descriptor = os.pipe2(os.O_CLOEXEC)
        writer = _LivenessPipeWriter(write_descriptor)
        try:
            # watchdog 第一次读取必须看到固定 token，不把“还没有
            # 业务数据”误当成 writer 已经消失。
            os.write(write_descriptor, _WATCHDOG_LIVENESS_TOKEN)
            watchdog_argv = (
                sys.executable,
                "-B",
                "-I",
                "-m",
                _WATCHDOG_MODULE,
                str(read_descriptor),
                str(os.getpid()),
                "--",
                *argv,
            )
            stdout, stderr = _output_streams(stdio)
            raw = await asyncio.create_subprocess_exec(
                *watchdog_argv,
                stdin=pipe if stdio.stdin else None,
                stdout=stdout,
                stderr=stderr,
                env=None if env is None else dict(env),
                limit=limit,
                start_new_session=True,
                close_fds=True,
                pass_fds=(read_descriptor,),
            )
        except BaseException:
            writer.close()
            with contextlib.suppress(OSError):
                os.close(read_descriptor)
            raise
        with contextlib.suppress(OSError):
            os.close(read_descriptor)
        return SupervisedProcess(
            raw=raw,
            isolate_group=True,
            cleanup_handle=writer,
        )

    @staticmethod
    def _send_signal(proc: SupervisedProcess, sig: int) -> None:
        """按 ``isolate_group`` 把信号发给整个进程组或单个进程。

        独占进程组时 pid == pgid（``start_new_session`` 保证），``killpg``
        一次带走它 fork 的所有孙进程；否则退回 asyncio 的单进程
        terminate/kill —— 后者内部先查 returncode，进程已退出时不会误伤
        pid 复用者。
        """
        if proc.isolate_group:
            os.killpg(proc.pid, sig)
        elif sig == signal.SIGKILL:
            proc.raw.kill()
        else:
            proc.raw.terminate()

    @staticmethod
    def _isolated_group_is_gone(group: ManagedProcessGroup) -> bool:
        """只有保存身份与当前 PGID 都无活成员时才返回 ``True``。

        保存成员全部消失意味着不能再安全发信号，但当前 PGID 仍有未知成员时
        既可能是未观测孙进程，也可能是复用后的新组：两者都不能宣称清洁。
        ``/proc`` 读取失败原样上抛，由 ``terminate_tree`` 转成稳定 fail-loud。
        """
        if managed_process_group_has_live_identity(group):
            return False
        return not live_process_group_members(group.leader.process_group)

    def _termination_group_snapshot(
        self,
        pid: int,
    ) -> ManagedProcessGroup | None:
        """取得终止全程使用的固定快照；``None`` 表示 PGID 已确认为空。"""
        tracked = self._tracked_groups.get(pid)
        if tracked is not None:
            return tracked
        registry = self._runtime_registry
        if registry is not None:
            committed = registry.group_snapshot(pid)
            if committed is not None:
                return committed
        try:
            return snapshot_managed_process_group(pid)
        except RuntimeOwnershipError as exc:
            # snapshot 失败可能是 leader 已退出，也可能是身份不稳定。只有当前
            # PGID 明确没有成员时才按“已结束”处理；否则保留原错误 fail-loud。
            if live_process_group_members(pid):
                raise exc
            return None

    async def _wait_isolated_group_gone(
        self,
        group: ManagedProcessGroup,
        *,
        deadline: float,
    ) -> bool:
        """轮询到整个独占组消失，不以组长 wait 代替。"""
        while True:
            if self._isolated_group_is_gone(group):
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(0.05, remaining))

    async def _confirm_isolated_group_gone(
        self,
        group: ManagedProcessGroup,
        *,
        deadline: float,
    ) -> None:
        """确认整个旧组已收口；超时原样交给稳定错误边界。"""
        if not await self._wait_isolated_group_gone(group, deadline=deadline):
            raise TimeoutError

    def _send_group_signal_if_owned(
        self,
        proc: SupervisedProcess,
        group: ManagedProcessGroup,
        sig: int,
    ) -> bool:
        """仍有保存身份命中时才发组信号；否则返回 ``False``。"""
        if not managed_process_group_has_live_identity(group):
            return False
        self._send_signal(proc, sig)
        return True

    async def _kill_and_confirm_isolated(
        self,
        proc: SupervisedProcess,
        group: ManagedProcessGroup,
    ) -> None:
        """在第二次身份 guard 后 KILL，并有界确认整个旧组消失。"""
        signal_error: OSError | None = None
        try:
            self._send_group_signal_if_owned(proc, group, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError as exc:
            signal_error = exc
        deadline = time.monotonic() + KILL_CONFIRM_TIMEOUT_SECONDS
        try:
            await self._confirm_isolated_group_gone(
                group,
                deadline=deadline,
            )
            if proc.returncode is None:
                await asyncio.wait_for(
                    proc.wait(),
                    timeout=max(0.0, deadline - time.monotonic()),
                )
        except (OSError, RuntimeOwnershipError, TimeoutError) as exc:
            raise (signal_error or exc) from exc

    def _cleanup_isolated_after_cancel(
        self,
        proc: SupervisedProcess,
        group: ManagedProcessGroup,
    ) -> None:
        """取消路径 best-effort KILL；仅确认完成时摘登记。"""
        with contextlib.suppress(ProcessLookupError, OSError):
            self._send_group_signal_if_owned(proc, group, signal.SIGKILL)
        try:
            clean = self._isolated_group_is_gone(group)
        except RuntimeOwnershipError:
            clean = False
        if clean:
            self._untrack_after_cancel(proc)

    def _untrack_after_cancel(self, proc: SupervisedProcess) -> None:
        """取消收口只尽力摘管，持久化失败不得覆盖原取消。"""
        try:
            self.untrack(proc)
        except (OSError, RuntimeOwnershipError):
            logger.error(
                "取消后的受管进程所有权摘管失败: code=%s pid=%s",
                ProcessTerminationError.code,
                proc.pid,
            )

    async def _terminate_isolated_tree(
        self,
        proc: SupervisedProcess,
        *,
        grace_seconds: float,
    ) -> None:
        """终止独占组；所有信号共享同一身份快照。"""
        group = self._termination_group_snapshot(proc.pid)
        if group is None:
            return
        deadline = time.monotonic() + grace_seconds
        try:
            sent = self._send_group_signal_if_owned(
                proc,
                group,
                signal.SIGTERM,
            )
            if not sent:
                await self._confirm_isolated_group_gone(
                    group,
                    deadline=deadline,
                )
                return
            await asyncio.wait_for(
                proc.wait(),
                timeout=max(0.0, deadline - time.monotonic()),
            )
            await self._confirm_isolated_group_gone(
                group,
                deadline=deadline,
            )
        except ProcessLookupError:
            await self._confirm_isolated_group_gone(
                group,
                deadline=deadline,
            )
        except TimeoutError:
            logger.info(
                "进程组未响应 SIGTERM，准备 SIGKILL (pid=%s)",
                proc.pid,
            )
            await self._kill_and_confirm_isolated(proc, group)
        except asyncio.CancelledError:
            logger.warning(
                "终止进程被取消，强制 SIGKILL 兜底 (pid=%s)",
                proc.pid,
            )
            self._cleanup_isolated_after_cancel(proc, group)
            raise

    async def _terminate_single_process(
        self,
        proc: SupervisedProcess,
        *,
        grace_seconds: float,
    ) -> None:
        """终止未独占组的单进程，不对任何裸 PGID 发信号。"""
        try:
            self._send_signal(proc, signal.SIGTERM)
            await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
        except ProcessLookupError:
            return
        except TimeoutError:
            self._send_signal(proc, signal.SIGKILL)
            await asyncio.wait_for(
                proc.wait(),
                timeout=KILL_CONFIRM_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError, OSError):
                self._send_signal(proc, signal.SIGKILL)
            if proc.returncode is not None:
                self._untrack_after_cancel(proc)
            raise

    @staticmethod
    def _termination_error(
        process_id: int,
    ) -> ProcessTerminationError:
        logger.error(
            "受管进程树或所有权收口确认失败: code=%s pid=%s",
            ProcessTerminationError.code,
            process_id,
        )
        return ProcessTerminationError(process_id)

    async def terminate_tree(
        self,
        proc: SupervisedProcess,
        *,
        grace_seconds: float,
    ) -> None:
        """SIGTERM → grace → SIGKILL；契约见 ``base``（含取消路径与 #26）。"""
        try:
            if proc.isolate_group:
                await self._terminate_isolated_tree(
                    proc,
                    grace_seconds=grace_seconds,
                )
            else:
                await self._terminate_single_process(
                    proc,
                    grace_seconds=grace_seconds,
                )
            # 进程树消失但持久登记摘除失败仍是所有权收口失败；必须与
            # 信号/确认失败走同一稳定错误路径，让调用方保留句柄并锁存。
            self.untrack(proc)
        except asyncio.CancelledError:
            raise
        except ProcessTerminationError:
            raise
        except (OSError, RuntimeOwnershipError, TimeoutError) as exc:
            raise self._termination_error(proc.pid) from exc

    # ── 紧急兜底名单 ──────────────────────────────────────

    def track_for_emergency_cleanup(self, proc: SupervisedProcess) -> None:
        """登记到 atexit + SIGHUP 兜底（幂等）；契约见 ``base``。"""
        if not proc.isolate_group:
            msg = (
                f"只能登记独占进程组的子进程到紧急兜底（pid={proc.pid} 未独占）："
                "非组长 pid 传给 killpg 会误杀调用方所在的进程组"
            )
            raise ValueError(msg)

        pgid = proc.pid  # start_new_session 保证 pid == pgid
        registry = self._runtime_registry
        # production 必须先原子落持久化登记，随后才发布易失的 atexit/SIGHUP
        # 状态；否则 host 恰好在两步之间 SIGKILL 会留下无恢复依据的孤儿。
        # 非 production 也先固定身份，绝不把裸 PGID 发布到兜底名单。
        group = (
            registry.track(pgid)
            if registry is not None
            else snapshot_managed_process_group(pgid)
        )
        if pgid in self._atexit_callbacks:
            # ready 后重复 track 会纳入新 fork 的孙进程。回调在执行时读取
            # `_tracked_groups`，所以替换快照即可，无需重复注册。
            self._tracked_groups[pgid] = group
            return

        def _cleanup() -> None:
            tracked = self._tracked_groups.get(pgid)
            if tracked is not None:
                _kill_group_sync(tracked)

        # register 失败时不得回滚上面的持久化登记：host 可能紧接着退出，
        # 下一实例必须仍能从 registry 定向恢复。异常原样抛给调用链终止启动。
        atexit.register(_cleanup)
        self._tracked_groups[pgid] = group
        self._atexit_callbacks[pgid] = _cleanup
        _install_sighup_handler()

    def untrack(self, proc: SupervisedProcess) -> None:
        """从兜底名单移除（幂等）；契约见 ``base``。"""
        if self._runtime_registry is not None:
            # 持久化登记先落盘；失败时保留 atexit 兜底，不伪装已清理。
            self._runtime_registry.untrack(proc.pid)
        callback = self._atexit_callbacks.pop(proc.pid, None)
        if callback is not None:
            atexit.unregister(callback)
        self._tracked_groups.pop(proc.pid, None)
        if proc.cleanup_handle is not None:
            # terminate_tree 只在已证明整组消失后走到这里。
            # registry untrack 失败会在上面中断，writer 也因此保留。
            proc.cleanup_handle.close()

    # ── production host lease 所有权 ─────────────────────────────

    def bind_runtime_ownership(
        self,
        tasks_root: Path,
        *,
        lease_descriptor: int,
        release_scope: str,
        build_id: str,
    ) -> RuntimeOwnershipRecord:
        """在已获得的 host lease 下恢复旧组并建立当前登记。"""
        if self._runtime_registry is not None:
            raise RuntimeOwnershipError("runtime 进程所有权已绑定")
        if self._atexit_callbacks or self._tracked_groups:
            raise RuntimeOwnershipError("绑定 host lease 前已存在受管进程组")
        registry = RuntimeProcessOwnershipRegistry(
            tasks_root,
            lease_descriptor=lease_descriptor,
            release_scope=release_scope,
            build_id=build_id,
            terminate_group=_kill_group_sync,
        )
        record = registry.begin()
        self._runtime_registry = registry
        self._recovered_group_tokens = registry.recovered_groups
        return record

    def release_runtime_ownership(self) -> bool:
        """解绑 host lease；返回是否已无持久化受管组。"""
        registry = self._runtime_registry
        if registry is None:
            return True
        try:
            return registry.close()
        finally:
            self._runtime_registry = None

    @property
    def recovered_group_tokens(self) -> tuple[int, ...]:
        """本次绑定期间定向恢复的旧进程组。"""
        return self._recovered_group_tokens

    @property
    def tracked_group_tokens(self) -> frozenset[int]:
        """当前在兜底名单里的进程组（pgid）快照，供诊断与测试断言。"""
        return frozenset(self._atexit_callbacks)

    def sweep_tracked_sync(self) -> None:
        """同步向名单内所有进程组发 SIGTERM（供 SIGHUP handler 调用）。

        只发 SIGTERM 不等待：信号处理器里不能久留，剩下的由 atexit 的
        ``_kill_group_sync`` 或下次启动扫描兜底。
        """
        for pgid, group in list(self._tracked_groups.items()):
            if not managed_process_group_has_live_identity(group):
                continue
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(pgid, signal.SIGTERM)

    # ── 残留扫描 ──────────────────────────────────────────

    def scan_stale(self, rules: Sequence[StaleScanRule]) -> list[StaleProcess]:
        """遍历 ``/proc`` 找命中规则的残留进程（只查不杀）；契约见 ``base``。

        Linux only：其他平台没有 ``/proc``，返回空列表（扫描是兜底手段，其
        自身不可用不该阻断启动）。同一进程组可能返回多条记录（如 server 本体
        与它的孙进程），去重责任在调用方——扫描如实报告命中的每个进程。
        """
        if sys.platform != "linux" or not rules:
            return []

        try:
            entries = os.listdir("/proc")
        except OSError:
            logger.debug("读取 /proc 失败，跳过残留扫描", exc_info=True)
            return []

        found: list[StaleProcess] = []
        for entry in entries:
            if not entry.isdigit():
                continue
            hit = _match_stale(entry, rules)
            if hit is not None:
                found.append(hit)
        return found

    def terminate_stale(
        self,
        stale: StaleProcess,
        *,
        grace_seconds: float = DEFAULT_EMERGENCY_GRACE_SECONDS,
    ) -> None:
        """同步终止残留进程组；契约见 ``base``。"""
        _kill_group_sync(stale.group_token, grace_seconds)


_default_supervisor: PosixProcessSupervisor | None = None


def default_supervisor() -> PosixProcessSupervisor:
    """返回进程级共享的 supervisor（懒加载单例）。

    atexit 与信号处理天然是进程级资源，因此生产路径共用一个实例；测试与将来
    的多形态装配可以自己 ``PosixProcessSupervisor()`` 拿到隔离的兜底名单。

    Windows 实现属独立后续范围；#46 只返回 Linux/POSIX 实现。
    """
    global _default_supervisor
    if _default_supervisor is None:
        _default_supervisor = PosixProcessSupervisor()
    return _default_supervisor
