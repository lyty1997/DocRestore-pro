# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux liveness-pipe watchdog 的隔离导入、透传与真实 SIGKILL 验收。"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from unittest.mock import patch
import venv

import pytest

from docrestore.supervisor.base import StdioSpec, SupervisedProcess
from docrestore.supervisor.posix import PosixProcessSupervisor

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="liveness-pipe watchdog 仅实现 Linux production 语义",
)

_WAIT_STEP_SECONDS = 0.02
_PROCESS_TIMEOUT_SECONDS = 8.0
_LIBC_RESERVED_SIGNAL = next(
    (
        signum
        for signum in range(1, signal.NSIG)
        if signum not in signal.valid_signals()
    ),
    32,
)


@dataclass(frozen=True, slots=True)
class _Identity:
    """故障注入后检查 PID 未复用的最小身份。"""

    pid: int
    start_time_ticks: int


def _read_identity(pid: int) -> _Identity | None:
    """读进程身份；zombie 视为已收口。"""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        fields = raw[raw.rindex(")") + 2 :].split()
        if fields[0] in {"Z", "X"}:
            return None
        return _Identity(pid=pid, start_time_ticks=int(fields[19]))
    except (ValueError, IndexError):
        return None


def _read_published_identity(path: Path) -> _Identity | None:
    """只接受已经完整写入且仍对应存活进程的 PID 文件。"""
    try:
        raw = path.read_text(encoding="ascii")
        pid = int(raw)
    except (OSError, ValueError):
        return None
    return _read_identity(pid)


def _read_state(pid: int) -> str | None:
    """读取 procfs state，供 SIGSTOP 故障注入屏障使用。"""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return raw[raw.rindex(")") + 2 :].split()[0]
    except (OSError, ValueError, IndexError):
        return None


def _wait_path(path: Path, *, timeout: float = _PROCESS_TIMEOUT_SECONDS) -> None:
    """同步等待故障注入子进程原子发布文件。"""
    deadline = time.monotonic() + timeout
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError(path.name)
        time.sleep(_WAIT_STEP_SECONDS)


async def _wait_path_async(
    path: Path,
    *,
    wait_seconds: float = _PROCESS_TIMEOUT_SECONDS,
) -> None:
    """在 event loop 内等待发布文件，不引入额外线程生命期。"""
    deadline = time.monotonic() + wait_seconds
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError(path.name)
        await asyncio.sleep(_WAIT_STEP_SECONDS)


def _wait_published_identity(
    path: Path,
    *,
    timeout: float = _PROCESS_TIMEOUT_SECONDS,
) -> _Identity:
    """同步等待 PID 文件完整发布并解析为仍存活的进程身份。"""
    deadline = time.monotonic() + timeout
    while (identity := _read_published_identity(path)) is None:
        if time.monotonic() >= deadline:
            raise TimeoutError(path.name)
        time.sleep(_WAIT_STEP_SECONDS)
    return identity


async def _wait_published_identity_async(
    path: Path,
    *,
    wait_seconds: float = _PROCESS_TIMEOUT_SECONDS,
) -> _Identity:
    """异步等待 PID 文件完整发布并解析为仍存活的进程身份。"""
    deadline = time.monotonic() + wait_seconds
    while (identity := _read_published_identity(path)) is None:
        if time.monotonic() >= deadline:
            raise TimeoutError(path.name)
        await asyncio.sleep(_WAIT_STEP_SECONDS)
    return identity


def _wait_state(
    pid: int,
    expected: str,
    *,
    timeout: float = _PROCESS_TIMEOUT_SECONDS,
) -> None:
    """同步等待进程进入指定 procfs state。"""
    deadline = time.monotonic() + timeout
    while _read_state(pid) != expected:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"pid={pid} state={expected}")
        time.sleep(_WAIT_STEP_SECONDS)


def _wait_identity_gone(
    identity: _Identity,
    *,
    timeout: float = _PROCESS_TIMEOUT_SECONDS,
) -> None:
    """等待指定身份消失；同数字 PID 复用不当成旧进程。"""
    deadline = time.monotonic() + timeout
    while _read_identity(identity.pid) == identity:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"pid={identity.pid}")
        time.sleep(_WAIT_STEP_SECONDS)


async def _wait_identity_gone_async(
    identity: _Identity,
    *,
    wait_seconds: float = _PROCESS_TIMEOUT_SECONDS,
) -> None:
    """在 event loop 内等待身份消失。"""
    deadline = time.monotonic() + wait_seconds
    while _read_identity(identity.pid) == identity:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"pid={identity.pid}")
        await asyncio.sleep(_WAIT_STEP_SECONDS)


@pytest.fixture(scope="module")
def isolated_control_python(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """构建无 PYTHONPATH 的隔离 control，验证 ``-I -m`` 只从已安装树导入。"""
    root = tmp_path_factory.mktemp("watchdog-control")
    venv.EnvBuilder(
        with_pip=False,
        system_site_packages=True,
        symlinks=True,
    ).create(root)
    executable = root / "bin" / "python"
    query = subprocess.run(  # noqa: S603 - 固定测试解释器与列表 argv
        [
            str(executable),
            "-I",
            "-c",
            "import sysconfig; print(sysconfig.get_path('purelib'))",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    site_packages = Path(query.stdout.strip())
    source_package = Path(__file__).parents[2] / "backend" / "docrestore"
    shutil.copytree(
        source_package,
        site_packages / "docrestore",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    probe = subprocess.run(  # noqa: S603 - 固定测试解释器与列表 argv
        [
            str(executable),
            "-I",
            "-c",
            "import docrestore.supervisor.watchdog as w; print(w.__file__)",
        ],
        check=True,
        capture_output=True,
        text=True,
        env={"PATH": os.defpath},
    )
    assert str(site_packages / "docrestore") in probe.stdout
    return executable


def test_published_identity_ignores_incomplete_pid_file(tmp_path: Path) -> None:
    """路径已创建不代表 PID 已完整发布，空值/非法值必须继续等待。"""
    pid_path = tmp_path / "published.pid"
    pid_path.write_text("", encoding="ascii")
    assert _read_published_identity(pid_path) is None
    pid_path.write_text("not-a-pid", encoding="ascii")
    assert _read_published_identity(pid_path) is None

    expected = _read_identity(os.getpid())
    assert expected is not None
    pid_path.write_text(str(expected.pid), encoding="ascii")
    assert _read_published_identity(pid_path) == expected


async def _spawn(
    supervisor: PosixProcessSupervisor,
    control_python: Path,
    target_argv: list[str],
    *,
    env: dict[str, str] | None = None,
    stdio: StdioSpec | None = None,
) -> SupervisedProcess:
    """用隔离 control 启动 production watchdog。"""
    with patch("docrestore.supervisor.posix.sys.executable", str(control_python)):
        return await supervisor.spawn(
            target_argv,
            env=env,
            stdio=StdioSpec() if stdio is None else stdio,
            isolate_group=True,
            die_with_parent=True,
        )


async def _force_cleanup(proc: SupervisedProcess) -> None:
    """测试失败时尽量清理真实独占组。"""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=2.0)
    if proc.cleanup_handle is not None:
        proc.cleanup_handle.close()


async def test_normal_argv_env_stdio_exit_and_no_liveness_fd(
    isolated_control_python: Path,
) -> None:
    """目标 argv/env/三条标准流/退出码原样穿过，且不持有 liveness fd。"""
    supervisor = PosixProcessSupervisor()
    target_code = """
import json, os, sys
open_fds = []
for descriptor in range(3, 64):
    try:
        os.fstat(descriptor)
    except OSError:
        continue
    open_fds.append(descriptor)
payload = {
    "argument": sys.argv[1],
    "environment": os.environ["WATCHDOG_TEST_VALUE"],
    "input": sys.stdin.read(),
    "open_fds": open_fds,
}
sys.stdout.write(json.dumps(payload))
sys.stderr.write("stable-stderr")
raise SystemExit(7)
"""
    proc = await _spawn(
        supervisor,
        isolated_control_python,
        [
            str(isolated_control_python),
            "-I",
            "-c",
            target_code,
            "argument with spaces",
        ],
        env={"WATCHDOG_TEST_VALUE": "opaque-value"},
        stdio=StdioSpec(stdin=True, stdout=True, stderr=True),
    )
    try:
        assert proc.stdin is not None
        assert proc.stdout is not None
        assert proc.stderr is not None
        proc.stdin.write(b"stdin-payload")
        await proc.stdin.drain()
        proc.stdin.close()
        stdout, stderr, returncode = await asyncio.wait_for(
            asyncio.gather(proc.stdout.read(), proc.stderr.read(), proc.wait()),
            timeout=_PROCESS_TIMEOUT_SECONDS,
        )
        assert returncode == 7
        assert stderr == b"stable-stderr"
        assert json.loads(stdout) == {
            "argument": "argument with spaces",
            "environment": "opaque-value",
            "input": "stdin-payload",
            "open_fds": [],
        }
    finally:
        supervisor.untrack(proc)
        await _force_cleanup(proc)


async def test_graceful_group_term_keeps_watchdog_until_target_reaped(
    isolated_control_python: Path,
    tmp_path: Path,
) -> None:
    """TERM 同时到达 watchdog/目标时，watchdog 不先退而是镜像目标结果。"""
    supervisor = PosixProcessSupervisor()
    ready = tmp_path / "ready"
    terminated = tmp_path / "terminated"
    target_code = """
from pathlib import Path
import signal, sys, time
def stop(_signum, _frame):
    Path(sys.argv[2]).write_text("term")
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
Path(sys.argv[1]).write_text("ready")
while True:
    time.sleep(1)
"""
    proc = await _spawn(
        supervisor,
        isolated_control_python,
        [
            str(isolated_control_python),
            "-I",
            "-c",
            target_code,
            str(ready),
            str(terminated),
        ],
    )
    try:
        await _wait_path_async(ready)
        supervisor.track_for_emergency_cleanup(proc)
        await asyncio.wait_for(
            supervisor.terminate_tree(proc, grace_seconds=1.0),
            timeout=_PROCESS_TIMEOUT_SECONDS,
        )
        assert terminated.read_text(encoding="utf-8") == "term"
        assert proc.returncode == 0
    finally:
        await _force_cleanup(proc)


async def test_target_exit_reaps_stubborn_descendant_then_mirrors_exit(
    isolated_control_python: Path,
    tmp_path: Path,
) -> None:
    """目标先退出时，watchdog TERM→KILL 不响应的孙进程后镜像退出码。"""
    supervisor = PosixProcessSupervisor()
    descendant_path = tmp_path / "descendant.pid"
    target_code = """
import os, signal, sys, time
from pathlib import Path
pid = os.fork()
if pid == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path(sys.argv[1]).write_text(str(os.getpid()))
    while True:
        time.sleep(1)
while not Path(sys.argv[1]).is_file():
    time.sleep(0.01)
raise SystemExit(23)
"""
    proc = await _spawn(
        supervisor,
        isolated_control_python,
        [
            str(isolated_control_python),
            "-I",
            "-c",
            target_code,
            str(descendant_path),
        ],
    )
    try:
        descendant = await _wait_published_identity_async(descendant_path)
        assert (
            await asyncio.wait_for(
                proc.wait(),
                timeout=_PROCESS_TIMEOUT_SECONDS,
            )
            == 23
        )
        await _wait_identity_gone_async(descendant)
    finally:
        supervisor.untrack(proc)
        await _force_cleanup(proc)


async def test_target_signal_is_mirrored_by_watchdog(
    isolated_control_python: Path,
) -> None:
    """目标被信号终止时 watchdog 恢复默认 handler 并向自身转发。"""
    supervisor = PosixProcessSupervisor()
    proc = await _spawn(
        supervisor,
        isolated_control_python,
        [
            str(isolated_control_python),
            "-I",
            "-c",
            "import os, signal; os.kill(os.getpid(), signal.SIGUSR1)",
        ],
    )
    try:
        assert (
            await asyncio.wait_for(
                proc.wait(),
                timeout=_PROCESS_TIMEOUT_SECONDS,
            )
            == -signal.SIGUSR1
        )
    finally:
        supervisor.untrack(proc)
        await _force_cleanup(proc)


@pytest.mark.parametrize(
    "signum",
    [
        pytest.param(signal.SIGKILL, id="sigkill"),
        pytest.param(_LIBC_RESERVED_SIGNAL, id="libc-reserved"),
    ],
)
def test_unconfigurable_signal_mirror_skips_handler_reset(
    isolated_control_python: Path,
    signum: int,
) -> None:
    """不可由 Python 配置的信号应跳过 handler/mask 并直接转发。"""
    completed = subprocess.run(  # noqa: S603 - 固定隔离解释器与常量脚本
        [
            str(isolated_control_python),
            "-I",
            "-c",
            "from docrestore.supervisor.watchdog import _mirror_returncode; "
            f"_mirror_returncode(-{signum})",
        ],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": os.defpath},
        timeout=_PROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == -signum
    assert completed.stdout == ""
    assert completed.stderr == ""


async def test_two_spawns_have_independent_liveness_writers(
    isolated_control_python: Path,
    tmp_path: Path,
) -> None:
    """并发两个 spawn 的 writer 不碰撞，关闭其一不影响另一组。"""
    supervisor = PosixProcessSupervisor()
    first_ready = tmp_path / "first.ready"
    second_ready = tmp_path / "second.ready"
    target_code = (
        "from pathlib import Path; import sys,time; "
        "Path(sys.argv[1]).write_text('ready'); time.sleep(60)"
    )
    first = await _spawn(
        supervisor,
        isolated_control_python,
        [str(isolated_control_python), "-I", "-c", target_code, str(first_ready)],
    )
    second = await _spawn(
        supervisor,
        isolated_control_python,
        [str(isolated_control_python), "-I", "-c", target_code, str(second_ready)],
    )
    try:
        await asyncio.gather(
            _wait_path_async(first_ready),
            _wait_path_async(second_ready),
        )
        assert first.cleanup_handle is not None
        first.cleanup_handle.close()
        assert await asyncio.wait_for(first.wait(), timeout=2.0) == -signal.SIGKILL
        assert second.returncode is None
        await supervisor.terminate_tree(second, grace_seconds=1.0)
    finally:
        await _force_cleanup(first)
        await _force_cleanup(second)


async def test_target_popen_failure_is_stable_nonzero(
    isolated_control_python: Path,
) -> None:
    """目标 Popen 失败时 watchdog 静默返回稳定非零码。"""
    supervisor = PosixProcessSupervisor()
    proc = await _spawn(
        supervisor,
        isolated_control_python,
        ["/docrestore-test/nonexistent-target"],
        stdio=StdioSpec(stdout=True, stderr=True),
    )
    try:
        assert proc.stdout is not None
        assert proc.stderr is not None
        stdout, stderr, returncode = await asyncio.wait_for(
            asyncio.gather(proc.stdout.read(), proc.stderr.read(), proc.wait()),
            timeout=_PROCESS_TIMEOUT_SECONDS,
        )
        assert (stdout, stderr, returncode) == (b"", b"", 125)
    finally:
        supervisor.untrack(proc)
        await _force_cleanup(proc)


def test_pid_one_parent_starts_target_and_pipe_eof_kills_group(
    isolated_control_python: Path,
    tmp_path: Path,
) -> None:
    """模拟容器 PID namespace init：PID 1 合法，writer EOF 仍整组强杀。"""
    target_pid_path = tmp_path / "target.pid"
    target_code = (
        "from pathlib import Path; import os,sys,time; "
        "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
    )
    watchdog_code = (
        "import sys; import docrestore.supervisor.watchdog as watchdog; "
        "watchdog.os.getppid = lambda: 1; "
        "raise SystemExit(watchdog.main(sys.argv[1:]))"
    )
    read_descriptor, write_descriptor = os.pipe2(os.O_CLOEXEC)
    os.write(write_descriptor, b"D")
    proc = subprocess.Popen(  # noqa: S603 - 固定测试解释器与列表 argv
        [
            str(isolated_control_python),
            "-I",
            "-c",
            watchdog_code,
            str(read_descriptor),
            "1",
            "--",
            str(isolated_control_python),
            "-I",
            "-c",
            target_code,
            str(target_pid_path),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        pass_fds=(read_descriptor,),
    )
    os.close(read_descriptor)
    target_identity: _Identity | None = None
    try:
        target_identity = _wait_published_identity(target_pid_path)
        os.close(write_descriptor)
        write_descriptor = -1
        assert proc.wait(timeout=2.0) == -signal.SIGKILL
        _wait_identity_gone(target_identity)
    finally:
        if write_descriptor >= 0:
            os.close(write_descriptor)
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=2.0)
        if target_identity is not None:
            _wait_identity_gone(target_identity)


def test_nonpositive_parent_pid_is_rejected(
    isolated_control_python: Path,
) -> None:
    """PID 1 是唯一新增边界；0 仍以稳定协议失败码拒绝。"""
    completed = subprocess.run(  # noqa: S603 - 固定测试解释器与列表 argv
        [
            str(isolated_control_python),
            "-I",
            "-m",
            "docrestore.supervisor.watchdog",
            "3",
            "0",
            "--",
            str(isolated_control_python),
        ],
        check=False,
        capture_output=True,
    )
    assert (completed.stdout, completed.stderr, completed.returncode) == (
        b"",
        b"",
        125,
    )


def test_host_sigkill_before_target_fork_never_runs_target(
    isolated_control_python: Path,
    tmp_path: Path,
) -> None:
    """真实在 target fork 前 SIGKILL host，watchdog 恢复后不得运行目标。"""
    helper = Path(__file__).with_name("watchdog_host_fixture.py")
    watchdog_pid_path = tmp_path / "watchdog.pid"
    target_marker = tmp_path / "target.ran"
    host = subprocess.Popen(  # noqa: S603 - 固定测试 fixture 与列表 argv
        [
            str(isolated_control_python),
            str(helper),
            "before",
            str(isolated_control_python),
            str(watchdog_pid_path),
            str(target_marker),
        ],
        close_fds=True,
    )
    watchdog_pid = -1
    try:
        identity = _wait_published_identity(watchdog_pid_path)
        watchdog_pid = identity.pid
        _wait_state(watchdog_pid, "T")
        os.kill(host.pid, signal.SIGKILL)
        assert host.wait(timeout=2.0) == -signal.SIGKILL
        os.kill(watchdog_pid, signal.SIGCONT)
        _wait_identity_gone(identity)
        assert not target_marker.exists()
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=2.0)
        if watchdog_pid > 0 and _read_identity(watchdog_pid) is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(watchdog_pid, signal.SIGKILL)


def test_host_sigkill_after_target_fork_kills_whole_group(
    isolated_control_python: Path,
    tmp_path: Path,
) -> None:
    """真实 target fork 孙进程后 SIGKILL host，EOF 应在当下收口整组。"""
    helper = Path(__file__).with_name("watchdog_host_fixture.py")
    watchdog_pid_path = tmp_path / "watchdog.pid"
    target_pid_path = tmp_path / "target.pid"
    descendant_pid_path = tmp_path / "descendant.pid"
    host = subprocess.Popen(  # noqa: S603 - 固定测试 fixture 与列表 argv
        [
            str(isolated_control_python),
            str(helper),
            "after",
            str(isolated_control_python),
            str(watchdog_pid_path),
            str(target_pid_path),
            str(descendant_pid_path),
        ],
        close_fds=True,
    )
    watchdog_pid = -1
    identities: list[_Identity] = []
    try:
        for path in (watchdog_pid_path, target_pid_path, descendant_pid_path):
            identities.append(_wait_published_identity(path))
        watchdog_pid = identities[0].pid
        os.kill(host.pid, signal.SIGKILL)
        assert host.wait(timeout=2.0) == -signal.SIGKILL
        for identity in identities:
            _wait_identity_gone(identity)
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=2.0)
        if watchdog_pid > 0 and _read_identity(watchdog_pid) is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(watchdog_pid, signal.SIGKILL)
