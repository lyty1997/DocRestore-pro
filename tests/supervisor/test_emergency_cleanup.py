# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""紧急兜底：atexit 登记幂等、SIGHUP 清扫、同步强杀时序（#11）。

原 ``tests/ocr/test_engine_manager.py`` 里的 ``TestKillPgidSync`` /
``TestPgidTracking`` / ``TestSighupHandler`` 迁移而来 —— 这些语义随实现一起
从 ``engine_manager`` 收进 supervisor。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import signal
from unittest.mock import MagicMock, patch

import pytest

from docrestore.supervisor import posix as posix_mod
from docrestore.supervisor.base import StaleProcess
from docrestore.supervisor.ownership import ManagedProcessGroup
from docrestore.supervisor.posix import PosixProcessSupervisor
from tests.supervisor.conftest import fake_managed_group, fake_process

# ``supervisor`` fixture 见 conftest.py
pytestmark = pytest.mark.usefixtures("fake_managed_group_identity")


class _RegistryStub:
    """仅覆盖 posix 编排所需的持久登记 API。"""

    def __init__(
        self,
        snapshot: ManagedProcessGroup,
        events: list[str],
    ) -> None:
        self.snapshot = snapshot
        self.events = events
        self.untracked: list[int] = []

    def track(self, pid: int) -> ManagedProcessGroup:
        assert pid == self.snapshot.leader.pid
        self.events.append("registry")
        return self.snapshot

    def group_snapshot(self, pid: int) -> ManagedProcessGroup | None:
        return self.snapshot if pid == self.snapshot.leader.pid else None

    def untrack(self, pid: int) -> None:
        self.untracked.append(pid)


# ── 同步强杀（atexit / 信号上下文可用）────────────────────


class TestKillGroupSync:
    """``_kill_group_sync``：SIGTERM → 轮询 grace → SIGKILL。"""

    def test_sigterm_clears_group(self) -> None:
        """SIGTERM 后首次存活探测即 ProcessLookupError → 不升级 SIGKILL。"""
        calls: list[tuple[int, int]] = []

        def fake_killpg(pgid: int, sig: int) -> None:
            calls.append((pgid, sig))
            if sig == 0:  # 存活探测
                raise ProcessLookupError

        with (
            patch(
                "docrestore.supervisor.posix.os.killpg",
                side_effect=fake_killpg,
            ),
            patch("docrestore.supervisor.posix.time.sleep"),
        ):
            posix_mod._kill_group_sync(9999)

        assert (9999, signal.SIGTERM) in calls
        assert (9999, signal.SIGKILL) not in calls

    def test_sigkill_fallback_when_grace_exceeded(self) -> None:
        """grace 超时且进程组仍活 → SIGKILL。"""
        calls: list[tuple[int, int]] = []
        mono = iter([0.0, 100.0, 100.0])

        def fake_killpg(pgid: int, sig: int) -> None:
            calls.append((pgid, sig))
            if sig == 0 and any(
                sent == signal.SIGKILL for _, sent in calls
            ):
                raise ProcessLookupError

        with (
            patch(
                "docrestore.supervisor.posix.os.killpg",
                side_effect=fake_killpg,
            ),
            patch("docrestore.supervisor.posix.time.sleep"),
            patch(
                "docrestore.supervisor.posix.time.monotonic",
                side_effect=lambda: next(mono),
            ),
        ):
            posix_mod._kill_group_sync(9999, grace_seconds=3.0)

        assert (9999, signal.SIGTERM) in calls
        assert (9999, signal.SIGKILL) in calls

    def test_initial_sigterm_lookup_error_returns_early(self) -> None:
        """初始 SIGTERM 就 ProcessLookupError（进程已死）→ 直接返回。"""
        with patch(
            "docrestore.supervisor.posix.os.killpg",
            side_effect=ProcessLookupError,
        ) as killpg:
            posix_mod._kill_group_sync(9999)
        assert killpg.call_count == 1

    def test_terminate_stale_delegates_to_group_kill(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """``terminate_stale`` 用 StaleProcess 的 group_token 整组清理。"""
        stale = StaleProcess(pid=11, group_token=5000, cmdline="x")

        with patch(
            "docrestore.supervisor.posix._kill_group_sync",
        ) as kill_group:
            supervisor.terminate_stale(stale, grace_seconds=1.5)

        kill_group.assert_called_once_with(5000, 1.5)

    def test_identity_disappears_between_term_and_kill(self) -> None:
        """TERM 后保存身份消失时不得向已复用的同数字 PGID 发 KILL。"""
        group = fake_managed_group(9999)
        signals: list[int] = []
        guard = iter([True, False, False])

        with (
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
            patch("docrestore.supervisor.posix.time.sleep"),
        ):
            assert posix_mod._kill_group_sync(group, grace_seconds=1.0)

        assert signals == [signal.SIGTERM]

    def test_sigkill_confirmation_timeout_returns_false(self) -> None:
        """KILL 已发出但身份/PGID 未消失时返回 false，供恢复层 fail-loud。"""
        group = fake_managed_group(9999)
        signals: list[int] = []
        monotonic = iter([0.0, 2.0, 2.0, 4.0])

        with (
            patch(
                "docrestore.supervisor.posix."
                "managed_process_group_has_live_identity",
                return_value=True,
            ),
            patch(
                "docrestore.supervisor.posix.os.killpg",
                side_effect=lambda _pgid, sig: signals.append(sig),
            ),
            patch(
                "docrestore.supervisor.posix.time.monotonic",
                side_effect=lambda: next(monotonic),
            ),
            patch("docrestore.supervisor.posix.time.sleep"),
        ):
            confirmed = posix_mod._kill_group_sync(group, grace_seconds=1.0)

        assert confirmed is False
        assert signals == [signal.SIGTERM, signal.SIGKILL]

    def test_sigkill_confirmation_success_returns_true(self) -> None:
        """KILL 后保存身份和 PGID 均消失时返回 true。"""
        group = fake_managed_group(9999)
        signals: list[int] = []
        guard = iter([True, True, False])
        monotonic = iter([0.0, 2.0, 2.0])

        with (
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
            patch(
                "docrestore.supervisor.posix.time.monotonic",
                side_effect=lambda: next(monotonic),
            ),
            patch("docrestore.supervisor.posix.time.sleep"),
        ):
            confirmed = posix_mod._kill_group_sync(group, grace_seconds=1.0)

        assert confirmed is True
        assert signals == [signal.SIGTERM, signal.SIGKILL]


# ── 兜底名单登记 ──────────────────────────────────────────


class TestTracking:
    """``track_for_emergency_cleanup`` / ``untrack``。"""

    def test_track_registers_atexit_and_signal(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """登记时注册 atexit 回调并安装 SIGHUP handler。"""
        proc, _ = fake_process(pid=12345, isolate_group=True)

        with (
            patch("docrestore.supervisor.posix.atexit.register") as register,
            patch(
                "docrestore.supervisor.posix._install_sighup_handler",
            ) as install,
        ):
            supervisor.track_for_emergency_cleanup(proc)

        assert supervisor.tracked_group_tokens == frozenset({12345})
        register.assert_called_once()
        install.assert_called_once()

    def test_track_idempotent(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """同一进程重复登记只注册一次 atexit。"""
        proc, _ = fake_process(pid=12345, isolate_group=True)

        with (
            patch("docrestore.supervisor.posix.atexit.register") as register,
            patch("docrestore.supervisor.posix._install_sighup_handler"),
        ):
            supervisor.track_for_emergency_cleanup(proc)
            supervisor.track_for_emergency_cleanup(proc)

        assert register.call_count == 1

    def test_track_rejects_non_isolated_process(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """非独占进程组必须拒绝：pid 当 pgid 用会误杀调用方自己的进程组。"""
        proc, _ = fake_process(pid=999, isolate_group=False)

        with pytest.raises(ValueError, match="999"):
            supervisor.track_for_emergency_cleanup(proc)

        assert supervisor.tracked_group_tokens == frozenset()

    def test_untrack_removes_atexit(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """摘除时反注册 atexit 并清出名单。"""
        proc, _ = fake_process(pid=12345, isolate_group=True)

        with (
            patch("docrestore.supervisor.posix.atexit.register"),
            patch(
                "docrestore.supervisor.posix.atexit.unregister",
            ) as unregister,
            patch("docrestore.supervisor.posix._install_sighup_handler"),
        ):
            supervisor.track_for_emergency_cleanup(proc)
            supervisor.untrack(proc)

        assert supervisor.tracked_group_tokens == frozenset()
        unregister.assert_called_once()

    def test_untrack_unknown_is_noop(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """摘除从未登记的进程不报错，也不触发反注册。"""
        proc, _ = fake_process(pid=99999, isolate_group=True)

        with patch(
            "docrestore.supervisor.posix.atexit.unregister",
        ) as unregister:
            supervisor.untrack(proc)

        unregister.assert_not_called()

    def test_untrack_closes_bound_cleanup_handle(
        self,
        supervisor: PosixProcessSupervisor,
    ) -> None:
        """untrack 完成后才关闭句柄绑定的 liveness writer，且幂等。"""
        proc, _ = fake_process(pid=99999, isolate_group=True)
        cleanup = MagicMock()
        proc = replace(proc, cleanup_handle=cleanup)

        supervisor.untrack(proc)
        supervisor.untrack(proc)

        assert cleanup.close.call_count == 2

    def test_registry_untrack_failure_keeps_cleanup_handle_open(
        self,
        supervisor: PosixProcessSupervisor,
    ) -> None:
        """持久登记未能移除时不关 writer，不伪装资源已释放。"""
        proc, _ = fake_process(pid=99999, isolate_group=True)
        cleanup = MagicMock()
        proc = replace(proc, cleanup_handle=cleanup)
        registry = MagicMock()
        registry.untrack.side_effect = RuntimeError("persist failed")
        supervisor._runtime_registry = registry  # noqa: SLF001

        with pytest.raises(RuntimeError, match="persist failed"):
            supervisor.untrack(proc)

        cleanup.close.assert_not_called()

    def test_atexit_callback_kills_tracked_group(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """注册进 atexit 的回调真的会整组强杀（否则兜底是空壳）。"""
        proc, _ = fake_process(pid=31337, isolate_group=True)
        registered: list[object] = []

        with (
            patch(
                "docrestore.supervisor.posix.atexit.register",
                side_effect=registered.append,
            ),
            patch("docrestore.supervisor.posix._install_sighup_handler"),
        ):
            supervisor.track_for_emergency_cleanup(proc)

        callback = registered[0]
        assert callable(callback)
        with patch(
            "docrestore.supervisor.posix._kill_group_sync",
        ) as kill_group:
            callback()

        saved_group = supervisor._tracked_groups[31337]  # noqa: SLF001
        kill_group.assert_called_once_with(saved_group)

    def test_registry_commits_before_atexit_and_memory_publish(
        self,
        supervisor: PosixProcessSupervisor,
    ) -> None:
        """持久登记先提交，随后才注册回调并发布内存 snapshot。"""
        proc, _ = fake_process(pid=31337, isolate_group=True)
        group = fake_managed_group(proc.pid)
        events: list[str] = []
        registry = _RegistryStub(group, events)
        supervisor._runtime_registry = registry  # type: ignore[assignment]  # noqa: SLF001

        def register(_callback: Callable[[], None]) -> None:
            events.append("atexit")
            assert supervisor.tracked_group_tokens == frozenset()
            assert supervisor._tracked_groups == {}  # noqa: SLF001

        with (
            patch(
                "docrestore.supervisor.posix.atexit.register",
                side_effect=register,
            ),
            patch("docrestore.supervisor.posix._install_sighup_handler"),
        ):
            supervisor.track_for_emergency_cleanup(proc)

        assert events == ["registry", "atexit"]
        assert supervisor._tracked_groups[proc.pid] is group  # noqa: SLF001

    def test_atexit_failure_keeps_registry_but_not_memory_publish(
        self,
        supervisor: PosixProcessSupervisor,
    ) -> None:
        """callback 注册失败不能删已提交 registry，也不能伪装内存已跟踪。"""
        proc, _ = fake_process(pid=31337, isolate_group=True)
        group = fake_managed_group(proc.pid)
        registry = _RegistryStub(group, [])
        supervisor._runtime_registry = registry  # type: ignore[assignment]  # noqa: SLF001

        with (
            patch(
                "docrestore.supervisor.posix.atexit.register",
                side_effect=RuntimeError("register failed"),
            ),
            pytest.raises(RuntimeError, match="register failed"),
        ):
            supervisor.track_for_emergency_cleanup(proc)

        assert registry.snapshot is group
        assert supervisor.tracked_group_tokens == frozenset()
        assert supervisor._tracked_groups == {}  # noqa: SLF001

    def test_repeated_track_callback_reads_refreshed_snapshot(
        self,
        supervisor: PosixProcessSupervisor,
    ) -> None:
        """ready 后刷新成员时，既有 callback 使用新 snapshot。"""
        proc, _ = fake_process(pid=31337, isolate_group=True)
        first = fake_managed_group(proc.pid, start_time_ticks=1)
        second = fake_managed_group(proc.pid, start_time_ticks=2)
        registry = _RegistryStub(first, [])
        callbacks: list[Callable[[], None]] = []
        supervisor._runtime_registry = registry  # type: ignore[assignment]  # noqa: SLF001

        with (
            patch(
                "docrestore.supervisor.posix.atexit.register",
                side_effect=callbacks.append,
            ),
            patch("docrestore.supervisor.posix._install_sighup_handler"),
        ):
            supervisor.track_for_emergency_cleanup(proc)
            registry.snapshot = second
            supervisor.track_for_emergency_cleanup(proc)

        with patch(
            "docrestore.supervisor.posix._kill_group_sync",
        ) as kill_group:
            callbacks[0]()

        kill_group.assert_called_once_with(second)


# ── SIGHUP 清扫 ───────────────────────────────────────────


class TestSighupSweep:
    """SIGHUP：清扫所有存活实例的名单 + 转发 SIGTERM 给自己。"""

    def test_sweeps_every_live_supervisor(self) -> None:
        """两个实例并存时，两边名单都被清扫（handler 是进程级资源）。"""
        first = PosixProcessSupervisor()
        second = PosixProcessSupervisor()
        proc_a, _ = fake_process(pid=111, isolate_group=True)
        proc_b, _ = fake_process(pid=222, isolate_group=True)

        killpg_calls: list[tuple[int, int]] = []
        kill_calls: list[tuple[int, int]] = []

        with (
            patch("docrestore.supervisor.posix.atexit.register"),
            patch("docrestore.supervisor.posix._install_sighup_handler"),
            patch(
                "docrestore.supervisor.posix.os.killpg",
                side_effect=lambda pgid, sig: killpg_calls.append((pgid, sig)),
            ),
            patch(
                "docrestore.supervisor.posix.os.kill",
                side_effect=lambda pid, sig: kill_calls.append((pid, sig)),
            ),
            patch("docrestore.supervisor.posix.os.getpid", return_value=777),
        ):
            first.track_for_emergency_cleanup(proc_a)
            second.track_for_emergency_cleanup(proc_b)
            posix_mod._sighup_handler(signal.SIGHUP, None)

        assert (111, signal.SIGTERM) in killpg_calls
        assert (222, signal.SIGTERM) in killpg_calls
        # 转发 SIGTERM 给自己，让 uvicorn 走正常 shutdown
        assert (777, signal.SIGTERM) in kill_calls

    def test_identity_mismatch_skips_group_signal(
        self,
        supervisor: PosixProcessSupervisor,
    ) -> None:
        """保存身份已不命中时 SIGHUP 不向可能复用的 PGID 发信号。"""
        proc, _ = fake_process(pid=111, isolate_group=True)
        group = fake_managed_group(proc.pid)
        supervisor._tracked_groups[proc.pid] = group  # noqa: SLF001
        supervisor._atexit_callbacks[proc.pid] = lambda: None  # noqa: SLF001

        with (
            patch(
                "docrestore.supervisor.posix."
                "managed_process_group_has_live_identity",
                return_value=False,
            ),
            patch("docrestore.supervisor.posix.os.killpg") as killpg,
        ):
            supervisor.sweep_tracked_sync()

        killpg.assert_not_called()

    def test_any_saved_identity_match_allows_group_signal(
        self,
        supervisor: PosixProcessSupervisor,
    ) -> None:
        """至少一个保存成员精确命中时 SIGHUP 才允许发 TERM。"""
        proc, _ = fake_process(pid=111, isolate_group=True)
        group = fake_managed_group(proc.pid)
        supervisor._tracked_groups[proc.pid] = group  # noqa: SLF001
        supervisor._atexit_callbacks[proc.pid] = lambda: None  # noqa: SLF001

        with (
            patch(
                "docrestore.supervisor.posix."
                "managed_process_group_has_live_identity",
                return_value=True,
            ),
            patch("docrestore.supervisor.posix.os.killpg") as killpg,
        ):
            supervisor.sweep_tracked_sync()

        killpg.assert_called_once_with(proc.pid, signal.SIGTERM)

    def test_install_is_idempotent(self) -> None:
        """重复安装只调用一次 ``signal.signal``。"""
        with (
            patch(
                "docrestore.supervisor.posix._sighup_handler_installed",
                new=False,
            ),
            patch("docrestore.supervisor.posix.signal.signal") as sig_signal,
        ):
            posix_mod._install_sighup_handler()
            posix_mod._install_sighup_handler()

        assert sig_signal.call_count == 1

    def test_install_failure_is_tolerated(self) -> None:
        """非主线程 / 无 SIGHUP 的平台安装失败也不能阻断启动。"""
        with (
            patch(
                "docrestore.supervisor.posix._sighup_handler_installed",
                new=False,
            ),
            patch(
                "docrestore.supervisor.posix.signal.signal",
                side_effect=ValueError("not main thread"),
            ),
        ):
            posix_mod._install_sighup_handler()
