# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""watchdog 真实 SIGKILL 故障注入宿主；只供测试子进程执行。"""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

_TOKEN = b"D"


def _write_pid(path: str, pid: int) -> None:
    """将已经成功进入故障注入点的 PID 发布给父测试。"""
    Path(path).write_text(str(pid), encoding="ascii")


def _watchdog_argv(
    control_python: str,
    read_descriptor: int,
    expected_parent_pid: int,
    target_argv: list[str],
) -> list[str]:
    """构造与 production supervisor 相同的固定 watchdog argv。"""
    return [
        control_python,
        "-B",
        "-I",
        "-m",
        "docrestore.supervisor.watchdog",
        str(read_descriptor),
        str(expected_parent_pid),
        "--",
        *target_argv,
    ]


def _run_before_target_fork(
    control_python: str,
    watchdog_pid_path: str,
    target_marker_path: str,
) -> None:
    """让 watchdog 在 exec 前 SIGSTOP，便于精确在 target fork 前杀 host。"""
    read_descriptor, write_descriptor = os.pipe2(os.O_CLOEXEC)
    os.write(write_descriptor, _TOKEN)
    expected_parent_pid = os.getpid()
    child_pid = os.fork()
    if child_pid == 0:
        os.close(write_descriptor)
        os.setsid()
        os.set_inheritable(read_descriptor, True)
        os.kill(os.getpid(), signal.SIGSTOP)
        target = [
            control_python,
            "-I",
            "-c",
            "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('ran')",
            target_marker_path,
        ]
        os.execve(  # noqa: S606 - 固定解释器与列表 argv，不经 shell
            control_python,
            _watchdog_argv(
                control_python,
                read_descriptor,
                expected_parent_pid,
                target,
            ),
            dict(os.environ),
        )
    os.close(read_descriptor)
    _write_pid(watchdog_pid_path, child_pid)
    while True:
        time.sleep(60)


def _run_after_target_fork(
    control_python: str,
    watchdog_pid_path: str,
    target_pid_path: str,
    descendant_pid_path: str,
) -> None:
    """等目标与孙进程发布 PID，由父测试在其后杀 host。"""
    read_descriptor, write_descriptor = os.pipe2(os.O_CLOEXEC)
    os.write(write_descriptor, _TOKEN)
    target_code = (
        "import os,sys,time; from pathlib import Path; "
        "Path(sys.argv[1]).write_text(str(os.getpid())); pid=os.fork(); "
        "(Path(sys.argv[2]).write_text(str(os.getpid())), time.sleep(60)) "
        "if pid == 0 else time.sleep(60)"
    )
    target = [
        control_python,
        "-I",
        "-c",
        target_code,
        target_pid_path,
        descendant_pid_path,
    ]
    watchdog = subprocess.Popen(  # noqa: S603 - 固定测试解释器与列表 argv
        _watchdog_argv(
            control_python,
            read_descriptor,
            os.getpid(),
            target,
        ),
        close_fds=True,
        pass_fds=(read_descriptor,),
        start_new_session=True,
    )
    os.close(read_descriptor)
    _write_pid(watchdog_pid_path, watchdog.pid)
    while True:
        time.sleep(60)


def main() -> int:
    """解析固定测试参数并进入指定故障注入点。"""
    mode = sys.argv[1]
    if mode == "before":
        _run_before_target_fork(*sys.argv[2:5])
        return 0
    if mode == "after":
        _run_after_target_fork(*sys.argv[2:6])
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
