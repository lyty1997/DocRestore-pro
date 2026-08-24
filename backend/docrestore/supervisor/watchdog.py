# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux production 子进程组的常驻 liveness-pipe watchdog。

本模块只使用 Python stdlib，且由控制面解释器以
``python -B -I -m docrestore.supervisor.watchdog`` 启动。watchdog 不写
stdout，也不把 argv/env/路径/异常正文写入 stderr。
"""

from __future__ import annotations

import fcntl
import contextlib
import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Sequence

_PROTOCOL_TOKEN = b"D"
_POLL_INTERVAL_MILLISECONDS = 50
_DESCENDANT_TERM_GRACE_SECONDS = 3.0
_DESCENDANT_KILL_CONFIRM_SECONDS = 1.0
_WATCHDOG_FAILURE_EXIT = 125


@dataclass(frozen=True, slots=True)
class _ProcessIdentity:
    """进程组成员的不可变身份，用于 KILL 前复核 PID 未复用。"""

    pid: int
    start_time_ticks: int
    process_group: int
    session: int
    uid: int


def _fail_closed_group(code: bytes = b"WATCHDOG_INTERNAL_FAILURE\n") -> None:
    """立即 KILL watchdog 所在整组；本函数正常不返回。"""
    with contextlib.suppress(OSError):
        os.write(2, code)
    with contextlib.suppress(OSError):
        os.killpg(os.getpgrp(), signal.SIGKILL)
    os._exit(_WATCHDOG_FAILURE_EXIT)


def _hold_sigterm(_signum: int, _frame: object) -> None:
    """TERM 已同时投递给目标；watchdog 留下收割并收口孙进程。"""


def _read_identity(pid: int) -> _ProcessIdentity | None:
    """从 procfs 读取身份；退出、zombie 或竞态变化均视为不存在。"""
    proc_dir = Path("/proc") / str(pid)
    try:
        raw = (proc_dir / "stat").read_text(encoding="utf-8")
        uid = proc_dir.stat().st_uid
    except OSError:
        return None
    try:
        fields = raw[raw.rindex(")") + 2 :].split()
        if len(fields) <= 19 or fields[0] in {"Z", "X"}:
            return None
        return _ProcessIdentity(
            pid=pid,
            start_time_ticks=int(fields[19]),
            process_group=int(fields[2]),
            session=int(fields[3]),
            uid=uid,
        )
    except (ValueError, IndexError):
        return None


def _same_identity(expected: _ProcessIdentity) -> bool:
    """复核 PID 仍是同一进程且仍归属 watchdog 组。"""
    return _read_identity(expected.pid) == expected


def _other_group_members(
    *,
    process_group: int,
    session: int,
) -> tuple[_ProcessIdentity, ...] | None:
    """列出同组的非 watchdog 活成员；procfs 不可读时 fail-closed。"""
    try:
        entries = os.listdir("/proc")
    except OSError:
        return None
    own_pid = os.getpid()
    members: list[_ProcessIdentity] = []
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == own_pid:
            continue
        identity = _read_identity(pid)
        if (
            identity is not None
            and identity.process_group == process_group
            and identity.session == session
        ):
            members.append(identity)
    return tuple(sorted(members, key=lambda item: item.pid))


def _configure_liveness_reader(descriptor: int) -> select.poll:
    """设置非阻塞 read fd，并消费 host 预写的固定协议字节。"""
    flags = fcntl.fcntl(descriptor, fcntl.F_GETFL)
    fcntl.fcntl(descriptor, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    try:
        token = os.read(descriptor, len(_PROTOCOL_TOKEN))
    except BlockingIOError:
        token = b""
    if token != _PROTOCOL_TOKEN:
        _fail_closed_group(b"WATCHDOG_PROTOCOL_INVALID\n")
    poller = select.poll()
    poller.register(
        descriptor,
        select.POLLIN | select.POLLHUP | select.POLLERR | select.POLLNVAL,
    )
    return poller


def _writer_is_alive(descriptor: int, poller: select.poll) -> bool:
    """非阻塞检查 writer；管道不传业务数据，EOF 是唯一状态转移。"""
    if not poller.poll(0):
        return True
    try:
        return os.read(descriptor, 1) != b""
    except BlockingIOError:
        return True
    except OSError:
        return False


def _parent_is_alive(
    descriptor: int,
    poller: select.poll,
    expected_parent_pid: int,
) -> bool:
    """pipe 与 PPID 双重确认 host 仍是启动本 watchdog 的实例。"""
    return os.getppid() == expected_parent_pid and _writer_is_alive(descriptor, poller)


def _wait_for_target(
    child: subprocess.Popen[bytes],
    *,
    descriptor: int,
    poller: select.poll,
    expected_parent_pid: int,
) -> int:
    """监控目标与 host；host 一旦消失就不返回地 KILL 整组。"""
    while True:
        returncode = child.poll()
        if returncode is not None:
            return returncode
        if not _parent_is_alive(descriptor, poller, expected_parent_pid):
            _fail_closed_group(b"WATCHDOG_PARENT_LOST\n")
        poller.poll(_POLL_INTERVAL_MILLISECONDS)


def _wait_for_other_members(
    *,
    process_group: int,
    session: int,
    deadline: float,
    descriptor: int,
    poller: select.poll,
    expected_parent_pid: int,
) -> bool:
    """有界等待其余组成员消失，期间继续监控 host。"""
    while True:
        if not _parent_is_alive(descriptor, poller, expected_parent_pid):
            _fail_closed_group(b"WATCHDOG_PARENT_LOST\n")
        members = _other_group_members(
            process_group=process_group,
            session=session,
        )
        if members is None:
            return False
        if not members:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.02, remaining))


def _kill_members_if_still_owned(
    members: Sequence[_ProcessIdentity],
) -> bool:
    """对每个现场成员再做一次身份复核后 KILL。"""
    for member in members:
        if not _same_identity(member):
            continue
        try:
            os.kill(member.pid, signal.SIGKILL)
        except ProcessLookupError:
            continue
        except OSError:
            return False
    return True


def _cleanup_remaining_group(
    *,
    descriptor: int,
    poller: select.poll,
    expected_parent_pid: int,
) -> bool:
    """目标退出后 TERM 其余成员，有界升级 KILL 并确认收口。"""
    process_group = os.getpgrp()
    session = os.getsid(0)
    members = _other_group_members(
        process_group=process_group,
        session=session,
    )
    if members is None:
        return False
    if not members:
        return True

    with contextlib.suppress(OSError):
        # watchdog 自身也会收到 TERM，但 handler 保证它留下收割。
        os.killpg(process_group, signal.SIGTERM)
    if _wait_for_other_members(
        process_group=process_group,
        session=session,
        deadline=time.monotonic() + _DESCENDANT_TERM_GRACE_SECONDS,
        descriptor=descriptor,
        poller=poller,
        expected_parent_pid=expected_parent_pid,
    ):
        return True

    deadline = time.monotonic() + _DESCENDANT_KILL_CONFIRM_SECONDS
    while True:
        if not _parent_is_alive(descriptor, poller, expected_parent_pid):
            _fail_closed_group(b"WATCHDOG_PARENT_LOST\n")
        members = _other_group_members(
            process_group=process_group,
            session=session,
        )
        if members is None:
            return False
        if not members:
            return True
        if not _kill_members_if_still_owned(members):
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.02, remaining))


def _mirror_returncode(returncode: int) -> None:
    """镜像目标的正常退出码或终止信号。"""
    if returncode >= 0:
        os._exit(returncode)
    signum = -returncode
    configurable = signum in signal.valid_signals() and signum not in {
        signal.SIGKILL,
        signal.SIGSTOP,
    }
    if configurable:
        signal.signal(signum, signal.SIG_DFL)
        if hasattr(signal, "pthread_sigmask"):
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signum})
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)


def _parse_arguments(argv: Sequence[str]) -> tuple[int, int, tuple[str, ...]]:
    """解析固定内部协议：``READ_FD PARENT_PID -- TARGET_ARGV...``。"""
    if len(argv) < 4 or argv[2] != "--":
        raise ValueError
    descriptor = int(argv[0])
    expected_parent_pid = int(argv[1])
    target_argv = tuple(argv[3:])
    if descriptor <= 2 or expected_parent_pid < 1 or not target_argv[0]:
        raise ValueError
    return descriptor, expected_parent_pid, target_argv


def main(argv: Sequence[str] | None = None) -> int:
    """运行 watchdog；稳定非零返回仅用于 exec/Popen 前的协议失败。"""
    try:
        descriptor, expected_parent_pid, target_argv = _parse_arguments(
            sys.argv[1:] if argv is None else argv,
        )
        if (
            sys.platform != "linux"
            or os.getpid() != os.getpgrp()
            or os.getpid() != os.getsid(0)
        ):
            return _WATCHDOG_FAILURE_EXIT
        if os.getppid() != expected_parent_pid:
            _fail_closed_group(b"WATCHDOG_PARENT_LOST\n")
        signal.signal(signal.SIGTERM, _hold_sigterm)
        poller = _configure_liveness_reader(descriptor)
        if not _parent_is_alive(descriptor, poller, expected_parent_pid):
            _fail_closed_group(b"WATCHDOG_PARENT_LOST\n")
        child = subprocess.Popen(  # noqa: S603 - argv 由 supervisor 原样传入，不经 shell
            target_argv,
            close_fds=True,
        )
        returncode = _wait_for_target(
            child,
            descriptor=descriptor,
            poller=poller,
            expected_parent_pid=expected_parent_pid,
        )
        if not _cleanup_remaining_group(
            descriptor=descriptor,
            poller=poller,
            expected_parent_pid=expected_parent_pid,
        ):
            _fail_closed_group()
        os.close(descriptor)
        _mirror_returncode(returncode)
    except (OSError, ValueError, subprocess.SubprocessError):
        return _WATCHDOG_FAILURE_EXIT
    except BaseException:
        # SIGINT/KeyboardInterrupt 或任何未预期故障都不得让目标脱离监督。
        _fail_closed_group()
    return _WATCHDOG_FAILURE_EXIT


if __name__ == "__main__":
    raise SystemExit(main())
