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

"""紧急兜底：atexit 登记幂等、SIGHUP 清扫、同步强杀时序（#11）。

原 ``tests/ocr/test_engine_manager.py`` 里的 ``TestKillPgidSync`` /
``TestPgidTracking`` / ``TestSighupHandler`` 迁移而来 —— 这些语义随实现一起
从 ``engine_manager`` 收进 supervisor。
"""

from __future__ import annotations

import signal
from unittest.mock import patch

import pytest

from docrestore.supervisor import posix as posix_mod
from docrestore.supervisor.base import StaleProcess
from docrestore.supervisor.posix import PosixProcessSupervisor
from tests.supervisor.conftest import fake_process

# ``supervisor`` fixture 见 conftest.py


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
        mono = iter([0.0, 100.0])

        with (
            patch(
                "docrestore.supervisor.posix.os.killpg",
                side_effect=lambda pgid, sig: calls.append((pgid, sig)),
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

        kill_group.assert_called_once_with(31337)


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
