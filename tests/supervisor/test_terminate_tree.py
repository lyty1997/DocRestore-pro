# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""``terminate_tree`` 的信号时序与 spawn 参数映射（#11）。

覆盖 ``docs/zh/backend/process-supervisor.md`` §4.3 的终止契约：
TERM → grace → KILL、独占进程组走 killpg、取消路径先强杀再重抛、
以及"先杀后摘兜底名单"这条 #26 不变式（原
``tests/ocr/test_stop_ppocr_cancel_26.py`` 迁移而来）。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import os
import signal
import sys
from unittest.mock import MagicMock, patch

import pytest

from docrestore.supervisor.base import ProcessSupervisor, StdioSpec
from docrestore.supervisor.base import ProcessTerminationError
from docrestore.supervisor.ownership import RuntimeOwnershipError
from docrestore.supervisor.posix import (
    DEFAULT_STDIO_LIMIT,
    PosixProcessSupervisor,
    default_supervisor,
)
from tests.supervisor.conftest import fake_managed_group, fake_process

# ``supervisor`` fixture 见 conftest.py

GRACE = 0.05  # 测试用宽限期：足够短，超时分支不拖慢用例
pytestmark = pytest.mark.usefixtures("fake_managed_group_identity")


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
    ), patch.object(
        supervisor,
        "_isolated_group_is_gone",
        return_value=True,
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
    ), patch.object(
        supervisor,
        "_isolated_group_is_gone",
        return_value=True,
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
    ) as killpg, patch.object(
        supervisor,
        "_isolated_group_is_gone",
        return_value=True,
    ):
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert killpg.call_count == 1
    assert raw.wait_calls == 0


async def test_oserror_fails_loud_and_keeps_tracking(
    supervisor: PosixProcessSupervisor,
) -> None:
    """信号 OSError 且无法确认清理时抛稳定错误并保留登记。"""
    proc, _ = fake_process(isolate_group=True)

    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch(
            "docrestore.supervisor.posix.os.killpg",
            side_effect=PermissionError("EPERM"),
        ),
        patch.object(
            supervisor,
            "_isolated_group_is_gone",
            return_value=False,
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        with pytest.raises(ProcessTerminationError) as caught:
            await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert str(caught.value) == ProcessTerminationError.code
    assert caught.value.process_id == proc.pid
    assert proc.pid in supervisor.tracked_group_tokens


async def test_terminate_uses_committed_registry_snapshot_after_publish_gap(
    supervisor: PosixProcessSupervisor,
) -> None:
    """callback 发布失败后也能用 registry snapshot 收掉仍活的保存成员。"""
    proc, _ = fake_process(pid=4242, isolate_group=True)
    group = fake_managed_group(proc.pid)
    registry = MagicMock()
    registry.group_snapshot.return_value = group
    supervisor._runtime_registry = registry  # noqa: SLF001
    signals: list[int] = []

    with (
        patch(
            "docrestore.supervisor.posix.snapshot_managed_process_group",
        ) as live_snapshot,
        patch(
            "docrestore.supervisor.posix."
            "managed_process_group_has_live_identity",
            side_effect=[True, False],
        ),
        patch(
            "docrestore.supervisor.posix.live_process_group_members",
            return_value=(),
        ),
        patch(
            "docrestore.supervisor.posix.os.killpg",
            side_effect=lambda _pgid, sig: signals.append(sig),
        ),
    ):
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    live_snapshot.assert_not_called()
    registry.group_snapshot.assert_called_once_with(proc.pid)
    registry.untrack.assert_called_once_with(proc.pid)
    assert signals == [signal.SIGTERM]


async def test_sigkill_confirmation_timeout_fails_loud_and_keeps_tracking(
    supervisor: PosixProcessSupervisor,
) -> None:
    """KILL 后确认超时必须抛稳定错误，不能摘兜底登记或返回成功。"""
    proc, _ = fake_process(isolate_group=True, hang_wait_calls=1)
    signals: list[int] = []
    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch(
            "docrestore.supervisor.posix.os.killpg",
            side_effect=lambda _pgid, sig: signals.append(sig),
        ),
        patch.object(
            supervisor,
            "_wait_isolated_group_gone",
            return_value=False,
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        with pytest.raises(ProcessTerminationError):
            await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert proc.pid in supervisor.tracked_group_tokens


async def test_sigkill_confirmation_oserror_fails_loud_and_keeps_tracking(
    supervisor: PosixProcessSupervisor,
) -> None:
    """KILL 后 /proc 确认 OSError 同样 fail-loud 并保留登记。"""
    proc, _ = fake_process(isolate_group=True, hang_wait_calls=1)
    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch("docrestore.supervisor.posix.os.killpg"),
        patch.object(
            supervisor,
            "_wait_isolated_group_gone",
            side_effect=OSError("proc unavailable"),
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        with pytest.raises(ProcessTerminationError) as caught:
            await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert isinstance(caught.value.__cause__, OSError)
    assert proc.pid in supervisor.tracked_group_tokens


async def test_identity_disappears_before_async_sigkill_skips_reused_pgid(
    supervisor: PosixProcessSupervisor,
) -> None:
    """grace 窗口内旧身份消失时 async 路径不得 KILL 同数字新 PGID。"""
    proc, raw = fake_process(isolate_group=True, hang_wait_calls=1)
    signals: list[int] = []
    guard = iter([True, False, False])
    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch("docrestore.supervisor.posix.atexit.unregister"),
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch(
            "docrestore.supervisor.posix."
            "managed_process_group_has_live_identity",
            side_effect=lambda _group: next(guard),
        ),
        patch(
            "docrestore.supervisor.posix.live_process_group_members",
            return_value=(),
        ),
        patch(
            "docrestore.supervisor.posix.os.killpg",
            side_effect=lambda _pgid, sig: signals.append(sig),
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert signals == [signal.SIGTERM]
    assert raw.wait_calls == 2
    assert supervisor.tracked_group_tokens == frozenset()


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
        patch.object(
            supervisor,
            "_isolated_group_is_gone",
            return_value=True,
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
        patch.object(
            supervisor,
            "_isolated_group_is_gone",
            return_value=True,
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    unregister.assert_called_once()
    assert supervisor.tracked_group_tokens == frozenset()


async def test_cancelled_untrack_failure_preserves_original_cancellation(
    supervisor: PosixProcessSupervisor,
) -> None:
    """取消后的持久摘管失败保留 owner，但不得改写原取消。"""
    cancellation = asyncio.CancelledError()
    proc, _ = fake_process(
        pid=113,
        isolate_group=True,
        wait_error=cancellation,
    )
    cleanup = MagicMock()
    proc = replace(proc, cleanup_handle=cleanup)
    registry = MagicMock()
    registry.track.return_value = fake_managed_group(proc.pid)
    registry.untrack.side_effect = RuntimeOwnershipError("persist failed")
    supervisor._runtime_registry = registry  # noqa: SLF001

    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch("docrestore.supervisor.posix.atexit.unregister"),
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch("docrestore.supervisor.posix.os.killpg"),
        patch.object(
            supervisor,
            "_isolated_group_is_gone",
            return_value=True,
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        with pytest.raises(asyncio.CancelledError) as caught:
            await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert caught.value is cancellation
    assert proc.pid in supervisor.tracked_group_tokens
    cleanup.close.assert_not_called()


async def test_registry_untrack_failure_is_stable_termination_failure(
    supervisor: PosixProcessSupervisor,
) -> None:
    """整组已退出但持久摘管失败时保留 owner，并归一化为终止失败。"""
    proc, _ = fake_process(pid=112, isolate_group=True)
    cleanup = MagicMock()
    proc = replace(proc, cleanup_handle=cleanup)
    group = fake_managed_group(proc.pid)
    registry = MagicMock()
    registry.track.return_value = group
    registry.untrack.side_effect = RuntimeOwnershipError("persist failed")
    supervisor._runtime_registry = registry  # noqa: SLF001

    with (
        patch("docrestore.supervisor.posix.atexit.register"),
        patch("docrestore.supervisor.posix.atexit.unregister"),
        patch("docrestore.supervisor.posix._install_sighup_handler"),
        patch("docrestore.supervisor.posix.os.killpg"),
        patch.object(
            supervisor,
            "_isolated_group_is_gone",
            return_value=True,
        ),
    ):
        supervisor.track_for_emergency_cleanup(proc)
        with pytest.raises(ProcessTerminationError) as caught:
            await supervisor.terminate_tree(proc, grace_seconds=GRACE)

    assert isinstance(caught.value.__cause__, RuntimeOwnershipError)
    assert caught.value.process_id == proc.pid
    assert proc.pid in supervisor.tracked_group_tokens
    cleanup.close.assert_not_called()


# ── spawn 参数映射 ────────────────────────────────────────


async def test_spawn_maps_stdio_and_flags(
    supervisor: PosixProcessSupervisor,
) -> None:
    """die_with_parent 经固定 watchdog argv/pass_fds 映射，不用 preexec。"""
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

    captured_argv = captured["argv"]
    assert isinstance(captured_argv, list)
    assert captured_argv[:5] == [
        sys.executable,
        "-B",
        "-I",
        "-m",
        "docrestore.supervisor.watchdog",
    ]
    assert captured_argv[-3:] == ["--", "python", "worker.py"]
    assert captured["stdin"] == asyncio.subprocess.PIPE
    assert captured["stdout"] == asyncio.subprocess.PIPE
    assert captured["stderr"] == asyncio.subprocess.PIPE
    assert captured["limit"] == 1 << 24
    assert captured["start_new_session"] is True
    assert captured["close_fds"] is True
    pass_fds = captured["pass_fds"]
    assert isinstance(pass_fds, tuple)
    assert len(pass_fds) == 1
    assert "preexec_fn" not in captured
    assert captured["env"] == {"CUDA_VISIBLE_DEVICES": "1"}
    assert proc.isolate_group is True
    assert proc.cleanup_handle is not None
    proc.cleanup_handle.close()


async def test_spawn_defaults_close_pipes_and_keep_parent_env(
    supervisor: PosixProcessSupervisor,
) -> None:
    """默认不开管道、不独占进程组、不启 watchdog、env 继承。"""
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
    assert "preexec_fn" not in captured
    assert "pass_fds" not in captured
    assert captured["env"] is None
    assert proc.isolate_group is False


def test_default_supervisor_is_process_singleton() -> None:
    """默认 supervisor 是进程级单例（atexit/信号是进程级资源）。"""
    assert default_supervisor() is default_supervisor()


async def test_die_with_parent_requires_isolated_group(
    supervisor: PosixProcessSupervisor,
) -> None:
    """无独占组时 watchdog 不能安全整树清理，必须 fail-closed。"""
    with pytest.raises(ValueError, match="isolate_group"):
        await supervisor.spawn(
            ["true"],
            stdio=StdioSpec(),
            die_with_parent=True,
        )


async def test_watchdog_spawn_failure_closes_both_pipe_ends(
    supervisor: PosixProcessSupervisor,
) -> None:
    """底层 spawn 失败时 read/write fd 都不得泄漏。"""
    descriptors: tuple[int, int] | None = None
    real_pipe2 = os.pipe2

    def _record_pipe(flags: int) -> tuple[int, int]:
        nonlocal descriptors
        descriptors = real_pipe2(flags)
        return descriptors

    with (
        patch("docrestore.supervisor.posix.os.pipe2", side_effect=_record_pipe),
        patch(
            "docrestore.supervisor.posix.asyncio.create_subprocess_exec",
            side_effect=FileNotFoundError("watchdog missing"),
        ),
        pytest.raises(FileNotFoundError, match="watchdog missing"),
    ):
        await supervisor.spawn(
            ["/absolute/target"],
            stdio=StdioSpec(),
            isolate_group=True,
            die_with_parent=True,
        )

    assert descriptors is not None
    for descriptor in descriptors:
        with pytest.raises(OSError, match=r"\[Errno 9\]"):
            os.fstat(descriptor)


async def test_cancelled_watchdog_spawn_closes_both_pipe_ends(
    supervisor: PosixProcessSupervisor,
) -> None:
    """create_subprocess_exec 被取消也必须关闭管道两端。"""
    descriptors: tuple[int, int] | None = None
    entered = asyncio.Event()
    real_pipe2 = os.pipe2

    def _record_pipe(flags: int) -> tuple[int, int]:
        nonlocal descriptors
        descriptors = real_pipe2(flags)
        return descriptors

    async def _blocked_exec(*_argv: str, **_kwargs: object) -> object:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    with (
        patch("docrestore.supervisor.posix.os.pipe2", side_effect=_record_pipe),
        patch(
            "docrestore.supervisor.posix.asyncio.create_subprocess_exec",
            side_effect=_blocked_exec,
        ),
    ):
        spawn_task = asyncio.create_task(
            supervisor.spawn(
                ["/absolute/target"],
                stdio=StdioSpec(),
                isolate_group=True,
                die_with_parent=True,
            ),
        )
        await entered.wait()
        spawn_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await spawn_task

    assert descriptors is not None
    for descriptor in descriptors:
        with pytest.raises(OSError, match=r"\[Errno 9\]"):
            os.fstat(descriptor)
