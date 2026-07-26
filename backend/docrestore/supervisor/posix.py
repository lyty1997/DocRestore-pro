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

"""ProcessSupervisor 的 POSIX 实现：进程组隔离 + 四层兜底清理。

``start_new_session=True`` 让子进程成为 session leader（pid == pgid），因此
它自己 fork 的孙进程（vLLM EngineCore 等）都在同一进程组内，``killpg`` 一次
即可整树带走。

四层兜底依次覆盖不同退出路径（缺一层就有一类退出方式会留下独占 GPU 显存的
孤儿进程）：

- A. ``atexit`` —— uvicorn force-quit / ``sys.exit`` 等解释器正常收尾
- B. ``prctl(PR_SET_PDEATHSIG, SIGKILL)`` —— 父进程被 ``kill -9``，内核代杀
- C. ``SIGHUP`` handler —— 终端关闭 / SSH 断开（uvicorn 不接管 SIGHUP）
- D. 启动扫描 —— 上一轮遗留（B 生效但孙进程未继承 PDEATHSIG 的情况）

残存盲区仅剩：父进程被 SIGKILL 时受管进程被 B 杀掉，但它 fork 的孙进程未
继承 PDEATHSIG → 靠 D 在下次启动时兜底。

设计文档：``docs/zh/backend/process-supervisor.md``。
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import logging
import os
import signal
import sys
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from types import FrameType

from docrestore.supervisor.base import (
    ProcessSupervisor,
    StaleProcess,
    StaleScanRule,
    StdioSpec,
    SupervisedProcess,
)

logger = logging.getLogger(__name__)

# asyncio.streams 的默认单行上限（``_DEFAULT_LIMIT``，私有不可依赖）。
# 显式钉住而非透传 None，好处是 asyncio 将来改默认值也不会悄悄改变本项目
# 子进程的行为；需要更大上限的调用方走 ``StdioSpec.buffer_limit``。
DEFAULT_STDIO_LIMIT = 1 << 16

# 紧急兜底默认宽限期（秒）：SIGTERM 后最长等这么久再 SIGKILL。
DEFAULT_EMERGENCY_GRACE_SECONDS = 3.0

# SIGHUP 是**进程级**资源：只能安装一次 handler，但可能存在多个 supervisor
# 实例（测试、将来的多形态装配）。因此 handler 放模块级，遍历所有存活实例的
# 兜底名单；名单本身仍是实例状态，测试之间天然隔离。
_live_supervisors: weakref.WeakSet[PosixProcessSupervisor] = weakref.WeakSet()
_sighup_handler_installed = False


def _kill_group_sync(
    pgid: int,
    grace_seconds: float = DEFAULT_EMERGENCY_GRACE_SECONDS,
) -> None:
    """同步清理进程组：SIGTERM → 最长 grace_seconds → SIGKILL。

    供 atexit / signal handler 等不能 ``await`` 的上下文使用。所有 OSError
    静默吞掉：进程退出路径上 logging 可能已失效，抛出只会污染退出码。
    """
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return

    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)  # 探测进程组是否还存活
        except (ProcessLookupError, OSError):
            return
        time.sleep(0.1)

    with contextlib.suppress(ProcessLookupError, OSError):
        os.killpg(pgid, signal.SIGKILL)


def _set_pdeathsig() -> None:
    """preexec_fn：设置 PR_SET_PDEATHSIG=SIGKILL。

    fork 之后 exec 之前运行于子进程。Linux only；其他平台或 libc 加载失败都
    静默跳过，绝不阻止子进程启动（失败只是失去 kill -9 兜底能力，不影响
    主流程；且 fork 后调 logging 可能死锁，连日志都不能打）。
    """
    if sys.platform != "linux":
        return
    try:
        import ctypes
        pr_set_pdeathsig = 1
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(pr_set_pdeathsig, signal.SIGKILL, 0, 0, 0)
    except Exception:  # noqa: BLE001, S110 — fork 后 logging 可能死锁，只能静默
        pass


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
        raw = await asyncio.create_subprocess_exec(
            *argv,
            stdin=pipe if stdio.stdin else None,
            stdout=pipe if stdio.stdout else None,
            stderr=pipe if stdio.stderr else None,
            env=None if env is None else dict(env),
            limit=limit,
            # 独立进程组（session leader，pid == pgid），便于 killpg 整树清理
            start_new_session=isolate_group,
            # 父进程死则内核 SIGKILL 子进程，覆盖父被 kill -9 的场景
            preexec_fn=_set_pdeathsig if die_with_parent else None,
        )
        return SupervisedProcess(raw=raw, isolate_group=isolate_group)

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

    async def terminate_tree(
        self,
        proc: SupervisedProcess,
        *,
        grace_seconds: float,
    ) -> None:
        """SIGTERM → grace → SIGKILL；契约见 ``base``（含取消路径与 #26）。"""
        pid = proc.pid
        try:
            self._send_signal(proc, signal.SIGTERM)
            await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
        except TimeoutError:
            # 加载中的推理进程可能不响应 SIGTERM，升级到 SIGKILL
            logger.info("进程未响应 SIGTERM，发送 SIGKILL (pid=%s)", pid)
            with contextlib.suppress(ProcessLookupError):
                self._send_signal(proc, signal.SIGKILL)
            await proc.wait()
        except asyncio.CancelledError:
            # 取消路径也必须 SIGKILL 兜底再重抛：否则不响应 SIGTERM 的进程组
            # 会成孤儿独占 GPU 显存，且 finally 的 untrack 已把它移出兜底名单
            # 无人再杀（#26）。
            logger.warning("终止进程被取消，强制 SIGKILL 兜底 (pid=%s)", pid)
            with contextlib.suppress(ProcessLookupError, OSError):
                self._send_signal(proc, signal.SIGKILL)
            raise
        except ProcessLookupError:
            logger.debug("进程已退出，无需终止 (pid=%s)", pid)
        except OSError:
            logger.debug("终止进程异常 (pid=%s)", pid, exc_info=True)
        finally:
            # 先杀后摘名单：无论正常 / 取消 / 异常，进程要么已被 SIGKILL，
            # 要么仍在兜底名单内等清理，二者必居其一（#26）。
            self.untrack(proc)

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
        if pgid in self._atexit_callbacks:
            return

        def _cleanup() -> None:
            _kill_group_sync(pgid)

        atexit.register(_cleanup)
        self._atexit_callbacks[pgid] = _cleanup
        _install_sighup_handler()

    def untrack(self, proc: SupervisedProcess) -> None:
        """从兜底名单移除（幂等）；契约见 ``base``。"""
        callback = self._atexit_callbacks.pop(proc.pid, None)
        if callback is not None:
            atexit.unregister(callback)

    @property
    def tracked_group_tokens(self) -> frozenset[int]:
        """当前在兜底名单里的进程组（pgid）快照，供诊断与测试断言。"""
        return frozenset(self._atexit_callbacks)

    def sweep_tracked_sync(self) -> None:
        """同步向名单内所有进程组发 SIGTERM（供 SIGHUP handler 调用）。

        只发 SIGTERM 不等待：信号处理器里不能久留，剩下的由 atexit 的
        ``_kill_group_sync`` 或下次启动扫描兜底。
        """
        for pgid in list(self._atexit_callbacks):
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


def default_supervisor() -> ProcessSupervisor:
    """返回进程级共享的 supervisor（懒加载单例）。

    atexit 与信号处理天然是进程级资源，因此生产路径共用一个实例；测试与将来
    的多形态装配可以自己 ``PosixProcessSupervisor()`` 拿到隔离的兜底名单。

    P1 加 Windows 实现（#13）时，这里按 ``sys.platform`` 分派。
    """
    global _default_supervisor
    if _default_supervisor is None:
        _default_supervisor = PosixProcessSupervisor()
    return _default_supervisor
