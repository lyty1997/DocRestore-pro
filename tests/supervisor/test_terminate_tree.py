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

"""``terminate_tree`` 的信号时序与 spawn 参数映射（#11）。

覆盖 ``docs/zh/backend/process-supervisor.md`` §4.3 的终止契约：
TERM → grace → KILL、独占进程组走 killpg、取消路径先强杀再重抛、
以及"先杀后摘兜底名单"这条 #26 不变式（原
``tests/ocr/test_stop_ppocr_cancel_26.py`` 迁移而来）。
"""

from __future__ import annotations

import asyncio
import signal
from unittest.mock import patch

import pytest

from docrestore.supervisor.base import ProcessSupervisor, StdioSpec
from docrestore.supervisor.posix import (
    DEFAULT_STDIO_LIMIT,
    PosixProcessSupervisor,
    default_supervisor,
)
from tests.supervisor.conftest import fake_process

# ``supervisor`` fixture 见 conftest.py

GRACE = 0.05  # 测试用宽限期：足够短，超时分支不拖慢用例


def test_posix_impl_satisfies_protocol(
    supervisor: PosixProcessSupervisor,
) -> None:
    """实现类结构上满足 Protocol（调用方只依赖接口的前提）。"""
    contract: ProcessSupervisor = supervisor
    assert isinstance(contract, ProcessSupervisor)


# ── 终止时序 ──────────────────────────────────────────────


async def test_group_sigterm_then_exits_no_sigkill(
    supervisor: PosixProcessSupervisor,
) -> None:
    """进程在 grace 内退出 → 只发 SIGTERM，不升级 SIGKILL。"""
    proc, raw = fake_process(isolate_group=True)
    signals: list[tuple[int, int]] = []

    with patch(
        "docrestore.supervisor.posix.os.killpg",
        side_effect=lambda pgid, sig: signals.append((pgid, sig)),
    ):
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert signals == [(proc.pid, signal.SIGTERM)]
    assert raw.wait_calls == 1


async def test_group_sigkill_after_grace(
    supervisor: PosixProcessSupervisor,
) -> None:
    """grace 内不退 → 升级 SIGKILL 并再 wait 一次收割。"""
    proc, raw = fake_process(isolate_group=True, hang_wait_calls=1)
    signals: list[tuple[int, int]] = []

    with patch(
        "docrestore.supervisor.posix.os.killpg",
        side_effect=lambda pgid, sig: signals.append((pgid, sig)),
    ):
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert signals == [
        (proc.pid, signal.SIGTERM),
        (proc.pid, signal.SIGKILL),
    ]
    # 第二次 wait 才是收割，不做的话进程留僵尸
    assert raw.wait_calls == 2


async def test_single_process_uses_terminate_not_killpg(
    supervisor: PosixProcessSupervisor,
) -> None:
    """非独占进程组 → 只对该进程 terminate/kill，绝不 killpg。

    这一条是安全红线：非组长 pid 传给 killpg 会打到调用方自己的进程组。
    """
    proc, raw = fake_process(isolate_group=False, hang_wait_calls=1)

    with patch("docrestore.supervisor.posix.os.killpg") as killpg:
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    killpg.assert_not_called()
    assert raw.signals == [signal.SIGTERM, signal.SIGKILL]


async def test_already_exited_is_silent(
    supervisor: PosixProcessSupervisor,
) -> None:
    """进程已退出（killpg 抛 ProcessLookupError）→ 静默返回，不再升级。"""
    proc, raw = fake_process(isolate_group=True)

    with patch(
        "docrestore.supervisor.posix.os.killpg",
        side_effect=ProcessLookupError,
    ) as killpg:
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert killpg.call_count == 1
    assert raw.wait_calls == 0


async def test_oserror_is_logged_not_raised(
    supervisor: PosixProcessSupervisor,
) -> None:
    """其余 OSError 不上抛（关停路径不能因为信号失败而炸掉整个 shutdown）。"""
    proc, _ = fake_process(isolate_group=True)

    with patch(
        "docrestore.supervisor.posix.os.killpg",
        side_effect=PermissionError("EPERM"),
    ):
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)


# ── #26：取消路径 + 先杀后摘名单 ───────────────────────────


async def test_cancelled_still_sigkills_then_untracks(
    supervisor: PosixProcessSupervisor,
) -> None:
    """取消时仍 SIGKILL 兜底，且 untrack 发生在 SIGKILL 之后（#26）。

    原实现在杀之前就摘名单，取消路径又跳过 SIGKILL 升级 → 不响应 SIGTERM 的
    进程组既无人再杀、也不在 atexit/SIGHUP 名单，独占 GPU 显存。
    """
    proc, _ = fake_process(pid=424242, isolate_group=True,
                           wait_error=asyncio.CancelledError())
    order: list[str] = []

    def _record_killpg(pgid: int, sig: int) -> None:
        del pgid
        order.append(f"killpg:{sig}")

    def _record_unregister(callback: object) -> None:
        del callback
        order.append("untrack")

    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch(
            "docrestore.supervisor.posix.atexit.unregister",
            side_effect=_record_unregister,
        ),
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch(
            "docrestore.supervisor.posix.os.killpg",
            side_effect=_record_killpg,
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        assert proc.pid in supervisor.tracked_group_tokens

        with pytest.raises(asyncio.CancelledError):
            await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    kill_marker = f"killpg:{int(signal.SIGKILL)}"
    assert kill_marker in order
    # 关键顺序：SIGKILL 先落地，再摘兜底名单
    assert order.index("untrack") > order.index(kill_marker)
    assert supervisor.tracked_group_tokens == frozenset()


async def test_untracks_on_normal_path(
    supervisor: PosixProcessSupervisor,
) -> None:
    """正常关停也必须摘名单，否则 atexit 会去杀一个已死 pgid。"""
    proc, _ = fake_process(pid=111, isolate_group=True)

    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch("docrestore.supervisor.posix.atexit.unregister") as unregister,
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch("docrestore.supervisor.posix.os.killpg"),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    unregister.assert_called_once()
    assert supervisor.tracked_group_tokens == frozenset()


# ── spawn 参数映射 ────────────────────────────────────────


async def test_spawn_maps_stdio_and_flags(
    supervisor: PosixProcessSupervisor,
) -> None:
    """StdioSpec / isolate_group / die_with_parent 正确映射到底层 kwargs。"""
    captured: dict[str, object] = {}

    async def _fake_exec(*argv: str, **kwargs: object) -> object:
        captured["argv"] = list(argv)
        captured.update(kwargs)
        return fake_process()[1]

    with patch(
        "docrestore.supervisor.posix.asyncio.create_subprocess_exec",
        side_effect=_fake_exec,
    ):
        proc = await supervisor.spawn(
            ["python", "worker.py"],
            env={"CUDA_VISIBLE_DEVICES": "1"},
            stdio=StdioSpec(
                stdin=True, stdout=True, stderr=True, buffer_limit=1 << 24,
            ),
            isolate_group=True,
            die_with_parent=True,
        )

    assert captured["argv"] == ["python", "worker.py"]
    assert captured["stdin"] == asyncio.subprocess.PIPE
    assert captured["stdout"] == asyncio.subprocess.PIPE
    assert captured["stderr"] == asyncio.subprocess.PIPE
    assert captured["limit"] == 1 << 24
    assert captured["start_new_session"] is True
    assert captured["preexec_fn"] is not None
    assert captured["env"] == {"CUDA_VISIBLE_DEVICES": "1"}
    assert proc.isolate_group is True


async def test_spawn_defaults_close_pipes_and_keep_parent_env(
    supervisor: PosixProcessSupervisor,
) -> None:
    """默认不开管道、不独占进程组、不设 PDEATHSIG、env 继承父进程。"""
    captured: dict[str, object] = {}

    async def _fake_exec(*argv: str, **kwargs: object) -> object:
        del argv
        captured.update(kwargs)
        return fake_process()[1]

    with patch(
        "docrestore.supervisor.posix.asyncio.create_subprocess_exec",
        side_effect=_fake_exec,
    ):
        proc = await supervisor.spawn(["true"], stdio=StdioSpec())

    assert captured["stdin"] is None
    assert captured["stdout"] is None
    assert captured["stderr"] is None
    # 未指定 buffer_limit 时钉住 asyncio 默认值，不随上游漂移
    assert captured["limit"] == DEFAULT_STDIO_LIMIT
    assert captured["start_new_session"] is False
    assert captured["preexec_fn"] is None
    assert captured["env"] is None
    assert proc.isolate_group is False


def test_default_supervisor_is_process_singleton() -> None:
    """默认 supervisor 是进程级单例（atexit/信号是进程级资源）。"""
    assert default_supervisor() is default_supervisor()
