# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""production host lease 下的定向进程组恢复回归。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from unittest.mock import patch
import venv

import pytest

from docrestore.runtime.host import RuntimeHostLease
from docrestore.supervisor.base import StdioSpec
from docrestore.supervisor.ownership import (
    ManagedProcessGroup,
    ProcessIdentity,
    RuntimeOwnershipError,
    RuntimeOwnershipRecord,
    RuntimeProcessOwnershipRegistry,
    managed_process_group_has_live_identity,
    read_process_identity,
)
from docrestore.supervisor.posix import PosixProcessSupervisor

_RELEASE_SCOPE = "a" * 64
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _open_locked_lease(tasks_root: Path) -> int:
    descriptor = os.open(
        tasks_root / "runtime-host.lock",
        os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return descriptor


def _boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(
        encoding="ascii",
    ).strip()


def _record_for_lease(
    descriptor: int,
    *,
    owner: ProcessIdentity,
    build_id: str = "fixture-build",
    release_scope: str = _RELEASE_SCOPE,
    lease_inode: int | None = None,
    groups: tuple[ManagedProcessGroup, ...] = (),
) -> RuntimeOwnershipRecord:
    lease_stat = os.fstat(descriptor)
    return RuntimeOwnershipRecord(
        schema_version=1,
        instance_id="b" * 64,
        release_scope=release_scope,
        build_id=build_id,
        boot_id=_boot_id(),
        lease_device=lease_stat.st_dev,
        lease_inode=(lease_stat.st_ino if lease_inode is None else lease_inode),
        owner=owner,
        groups=groups,
    )


def _persist_fixture_record(
    tasks_root: Path,
    record: RuntimeOwnershipRecord,
) -> None:
    (tasks_root / "runtime-host.processes.json").write_text(
        json.dumps(record.model_dump(mode="json")),
        encoding="utf-8",
    )


def _dead_current_owner() -> ProcessIdentity:
    owner = read_process_identity(os.getpid())
    assert owner is not None
    return owner.model_copy(
        update={"start_time_ticks": owner.start_time_ticks + 1},
    )


def _record_terminated_group(
    calls: list[ManagedProcessGroup],
    group: ManagedProcessGroup,
) -> bool:
    calls.append(group)
    return True


def _unexpected_termination(message: str) -> bool:
    pytest.fail(message)


async def test_normal_shutdown_removes_atomic_registry(tmp_path: Path) -> None:
    """正常 TERM/wait 后先移除组登记，再删 registry/清空 lease。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    control_python = _install_isolated_test_package(tmp_path / "control")
    supervisor = PosixProcessSupervisor()
    lease = RuntimeHostLease(
        tasks_root,
        build_id="fixture-build",
        release_scope=_RELEASE_SCOPE,
        supervisor=supervisor,
    )
    lease.acquire()
    with patch("docrestore.supervisor.posix.sys.executable", str(control_python)):
        proc = await supervisor.spawn(
            [str(control_python), "-I", "-c", "import time; time.sleep(60)"],
            stdio=StdioSpec(),
            isolate_group=True,
            die_with_parent=True,
        )
    try:
        supervisor.track_for_emergency_cleanup(proc)
        payload = json.loads(
            (tasks_root / "runtime-host.processes.json").read_text(
                encoding="utf-8",
            ),
        )
        assert payload["groups"][0]["leader"]["pid"] == proc.pid

        await supervisor.terminate_tree(proc, grace_seconds=1.0)
        lease.release()

        assert not (tasks_root / "runtime-host.processes.json").exists()
        assert (tasks_root / "runtime-host.lock").read_bytes() == b""
        assert not tuple(tasks_root.glob(".runtime-host.processes.tmp*"))
    finally:
        if lease.acquired:
            lease.release()
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)


def test_registry_is_truth_after_crash_before_lease_diagnostic(
    tmp_path: Path,
) -> None:
    """current 空登记已提交而诊断未覆盖时，下次启动可安全自愈。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    try:
        previous = _record_for_lease(
            descriptor,
            owner=_dead_current_owner(),
        )
        _persist_fixture_record(tasks_root, previous)
        # 等价于 host 在 registry 原子提交后、lease diagnostic 前被
        # SIGKILL；诊断可能还是旧内容，也可能只写了一半。
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, b'{"corrupted":', 0)
        os.fsync(descriptor)
        calls: list[ManagedProcessGroup] = []
        registry = RuntimeProcessOwnershipRegistry(
            tasks_root,
            lease_descriptor=descriptor,
            release_scope=_RELEASE_SCOPE,
            build_id="fixture-build",
            terminate_group=lambda group, _grace: _record_terminated_group(
                calls,
                group,
            ),
        )

        current = registry.begin()

        assert calls == []
        assert current.instance_id != previous.instance_id
        assert current.groups == ()
        assert current.build_id == "fixture-build"
        assert registry.close()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


@pytest.mark.parametrize(
    "record_overrides",
    [
        {"release_scope": "c" * 64},
        {"lease_inode_delta": 1},
    ],
    ids=("release", "lease-inode"),
)
def test_registry_rejects_wrong_release_or_lease_inode(
    tmp_path: Path,
    record_overrides: dict[str, object],
) -> None:
    """恢复授权只来自精确绑定当前启动参数与 lease inode 的 registry。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    try:
        lease_inode = os.fstat(descriptor).st_ino
        inode_delta = record_overrides.get("lease_inode_delta", 0)
        assert isinstance(inode_delta, int)
        build_id = record_overrides.get("build_id", "fixture-build")
        release_scope = record_overrides.get("release_scope", _RELEASE_SCOPE)
        assert isinstance(build_id, str)
        assert isinstance(release_scope, str)
        previous = _record_for_lease(
            descriptor,
            owner=_dead_current_owner(),
            build_id=build_id,
            release_scope=release_scope,
            lease_inode=lease_inode + inode_delta,
        )
        _persist_fixture_record(tasks_root, previous)
        registry = RuntimeProcessOwnershipRegistry(
            tasks_root,
            lease_descriptor=descriptor,
            release_scope=_RELEASE_SCOPE,
            build_id="fixture-build",
            terminate_group=lambda _group, _grace: _unexpected_termination(
                "不应向未通过 registry 绑定校验的组发送信号",
            ),
        )

        with pytest.raises(RuntimeOwnershipError, match="lease/release"):
            registry.begin()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def test_previous_boot_discards_registry_before_inode_or_owner_checks(
    tmp_path: Path,
) -> None:
    """新 boot 的 PID 空间无旧进程，lease inode 漂移也应零信号自愈。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    try:
        owner = read_process_identity(os.getpid())
        assert owner is not None
        previous = _record_for_lease(
            descriptor,
            owner=owner,
            release_scope="c" * 64,
            lease_inode=os.fstat(descriptor).st_ino + 1,
        ).model_copy(
            update={"boot_id": "00000000-0000-0000-0000-000000000000"},
        )
        _persist_fixture_record(tasks_root, previous)
        registry = RuntimeProcessOwnershipRegistry(
            tasks_root,
            lease_descriptor=descriptor,
            release_scope=_RELEASE_SCOPE,
            build_id="current-build",
            terminate_group=lambda _group, _grace: _unexpected_termination(
                "跨 boot 不应向数字 PGID 发送信号",
            ),
        )

        current = registry.begin()

        assert current.release_scope == _RELEASE_SCOPE
        assert current.build_id == "current-build"
        assert registry.recovered_groups == ()
        assert registry.close()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def test_same_release_scope_recovers_across_build_id(tmp_path: Path) -> None:
    """原地升级可接管同 scope 旧 build，随后写入当前审计 build id。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    try:
        previous = _record_for_lease(
            descriptor,
            owner=_dead_current_owner(),
            build_id="previous-build",
        )
        _persist_fixture_record(tasks_root, previous)
        registry = RuntimeProcessOwnershipRegistry(
            tasks_root,
            lease_descriptor=descriptor,
            release_scope=_RELEASE_SCOPE,
            build_id="current-build",
            terminate_group=lambda _group, _grace: _unexpected_termination(
                "空登记不应发送信号",
            ),
        )

        current = registry.begin()

        assert current.build_id == "current-build"
        assert current.instance_id != previous.instance_id
        assert registry.close()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def test_registry_rejects_live_owner_even_if_lease_diagnostic_is_empty(
    tmp_path: Path,
) -> None:
    """同 boot 的旧 owner 仍精确存活时不能接管其 registry。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    try:
        owner = read_process_identity(os.getpid())
        assert owner is not None
        _persist_fixture_record(
            tasks_root,
            _record_for_lease(descriptor, owner=owner),
        )
        os.ftruncate(descriptor, 0)
        registry = RuntimeProcessOwnershipRegistry(
            tasks_root,
            lease_descriptor=descriptor,
            release_scope=_RELEASE_SCOPE,
            build_id="fixture-build",
            terminate_group=lambda _group, _grace: _unexpected_termination(
                "owner 存活时不应发送信号",
            ),
        )

        with pytest.raises(RuntimeOwnershipError, match="owner 仍存活"):
            registry.begin()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def test_identity_guard_accepts_any_exact_saved_member() -> None:
    """组长已失配时，只要一个保存的孙进程仍精确命中即可证明归属。"""
    uid = os.geteuid()
    leader = ProcessIdentity(
        pid=710001,
        start_time_ticks=101,
        process_group=710001,
        session=710001,
        uid=uid,
    )
    child = ProcessIdentity(
        pid=710002,
        start_time_ticks=202,
        process_group=710001,
        session=710001,
        uid=uid,
    )
    group = ManagedProcessGroup(leader=leader, members=(leader, child))

    def _read(pid: int) -> ProcessIdentity | None:
        if pid == leader.pid:
            return leader.model_copy(update={"start_time_ticks": 999})
        return child if pid == child.pid else None

    with patch(
        "docrestore.supervisor.ownership.read_process_identity",
        side_effect=_read,
    ):
        assert managed_process_group_has_live_identity(group)


def test_identity_guard_rejects_all_mismatched_saved_members() -> None:
    """同 PID/PGID/SID/uid 但 starttime 漂移仍视为复用。"""
    uid = os.geteuid()
    leader = ProcessIdentity(
        pid=720001,
        start_time_ticks=303,
        process_group=720001,
        session=720001,
        uid=uid,
    )
    group = ManagedProcessGroup(leader=leader, members=(leader,))

    with patch(
        "docrestore.supervisor.ownership.read_process_identity",
        return_value=leader.model_copy(update={"start_time_ticks": 304}),
    ):
        assert not managed_process_group_has_live_identity(group)


def test_recovery_passes_saved_group_to_guarded_terminator(
    tmp_path: Path,
) -> None:
    """任一成员命中时恢复传完整快照，不再把裸 PGID 交给终止器。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    uid = os.geteuid()
    leader = ProcessIdentity(
        pid=730001,
        start_time_ticks=401,
        process_group=730001,
        session=730001,
        uid=uid,
    )
    child = ProcessIdentity(
        pid=730002,
        start_time_ticks=402,
        process_group=730001,
        session=730001,
        uid=uid,
    )
    group = ManagedProcessGroup(leader=leader, members=(leader, child))
    previous = _record_for_lease(
        descriptor,
        owner=_dead_current_owner(),
        groups=(group,),
    )
    _persist_fixture_record(tasks_root, previous)
    calls: list[ManagedProcessGroup] = []

    def _identity_exists(identity: ProcessIdentity) -> bool:
        if identity == previous.owner:
            return False
        if identity == child:
            return not calls
        return False

    registry = RuntimeProcessOwnershipRegistry(
        tasks_root,
        lease_descriptor=descriptor,
        release_scope=_RELEASE_SCOPE,
        build_id="fixture-build",
        terminate_group=lambda saved, _grace: _record_terminated_group(
            calls,
            saved,
        ),
    )
    try:
        with (
            patch(
                "docrestore.supervisor.ownership._identity_exists",
                side_effect=_identity_exists,
            ),
            patch(
                "docrestore.supervisor.ownership.live_process_group_members",
                return_value=(),
            ),
        ):
            registry.begin()

        assert calls == [group]
        assert registry.recovered_groups == (leader.pid,)
        assert registry.close()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def test_recovery_rejects_unconfirmed_synchronous_termination(
    tmp_path: Path,
) -> None:
    """同步 TERM→KILL 未确认完成时保留旧登记并拒绝启动。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    uid = os.geteuid()
    leader = ProcessIdentity(
        pid=735001,
        start_time_ticks=451,
        process_group=735001,
        session=735001,
        uid=uid,
    )
    group = ManagedProcessGroup(leader=leader, members=(leader,))
    previous = _record_for_lease(
        descriptor,
        owner=_dead_current_owner(),
        groups=(group,),
    )
    _persist_fixture_record(tasks_root, previous)
    registry = RuntimeProcessOwnershipRegistry(
        tasks_root,
        lease_descriptor=descriptor,
        release_scope=_RELEASE_SCOPE,
        build_id="fixture-build",
        terminate_group=lambda _saved, _grace: False,
    )
    try:
        with patch(
            "docrestore.supervisor.ownership._identity_exists",
            side_effect=lambda identity: identity == leader,
        ):
            with pytest.raises(RuntimeOwnershipError, match="未能完整回收"):
                registry.begin()

        persisted = RuntimeOwnershipRecord.model_validate_json(
            (tasks_root / "runtime-host.processes.json").read_text(
                encoding="utf-8",
            ),
        )
        assert persisted == previous
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def test_registry_repeated_track_refreshes_saved_members(tmp_path: Path) -> None:
    """重复 track 替换旧快照，把 ready 后 fork 的新成员纳入所有权。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    uid = os.geteuid()
    leader = ProcessIdentity(
        pid=740001,
        start_time_ticks=501,
        process_group=740001,
        session=740001,
        uid=uid,
    )
    child = ProcessIdentity(
        pid=740002,
        start_time_ticks=502,
        process_group=740001,
        session=740001,
        uid=uid,
    )
    initial = ManagedProcessGroup(leader=leader, members=(leader,))
    refreshed = ManagedProcessGroup(leader=leader, members=(leader, child))
    registry = RuntimeProcessOwnershipRegistry(
        tasks_root,
        lease_descriptor=descriptor,
        release_scope=_RELEASE_SCOPE,
        build_id="fixture-build",
        terminate_group=lambda _group, _grace: True,
    )
    try:
        registry.begin()
        with patch(
            "docrestore.supervisor.ownership.snapshot_managed_process_group",
            side_effect=(initial, refreshed),
        ):
            assert registry.track(leader.pid) == initial
            assert registry.group_snapshot(leader.pid) == initial
            assert registry.track(leader.pid) == refreshed

        assert registry.record.groups == (refreshed,)
        assert registry.group_snapshot(leader.pid) == refreshed
        assert registry.group_snapshot(leader.pid + 100) is None
        registry.untrack(leader.pid)
        assert registry.close()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def test_persisted_track_survives_crash_before_emergency_callback_publish(
    tmp_path: Path,
) -> None:
    """registry 已提交、内存 callback 未发布时，下个 host 仍能定向恢复。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    descriptor = _open_locked_lease(tasks_root)
    uid = os.geteuid()
    leader = ProcessIdentity(
        pid=750001,
        start_time_ticks=601,
        process_group=750001,
        session=750001,
        uid=uid,
    )
    group = ManagedProcessGroup(leader=leader, members=(leader,))
    first = RuntimeProcessOwnershipRegistry(
        tasks_root,
        lease_descriptor=descriptor,
        release_scope=_RELEASE_SCOPE,
        build_id="first-build",
        terminate_group=lambda _group, _grace: True,
    )
    first.begin()
    with patch(
        "docrestore.supervisor.ownership.snapshot_managed_process_group",
        return_value=group,
    ):
        assert first.track(leader.pid) == group
    persisted = json.loads(
        (tasks_root / "runtime-host.processes.json").read_text(
            encoding="utf-8",
        ),
    )
    assert persisted["groups"][0]["leader"]["pid"] == leader.pid

    # 模拟 registry.track 已 fsync，但 atexit.register/内存 publish 前
    # host 被 SIGKILL：保留含组的 registry，释放本对象的目录 descriptor。
    assert not first.close()

    calls: list[ManagedProcessGroup] = []
    second = RuntimeProcessOwnershipRegistry(
        tasks_root,
        lease_descriptor=descriptor,
        release_scope=_RELEASE_SCOPE,
        build_id="second-build",
        terminate_group=lambda saved, _grace: _record_terminated_group(
            calls,
            saved,
        ),
    )

    def _identity_exists(identity: ProcessIdentity) -> bool:
        # persisted owner 属第一 host；在等价 SIGKILL 状态下已死。
        if identity.pid == os.getpid():
            return False
        return identity == leader and not calls

    try:
        with (
            patch(
                "docrestore.supervisor.ownership._identity_exists",
                side_effect=_identity_exists,
            ),
            patch(
                "docrestore.supervisor.ownership.live_process_group_members",
                return_value=(),
            ),
        ):
            current = second.begin()

        assert calls == [group]
        assert second.recovered_groups == (leader.pid,)
        assert current.build_id == "second-build"
        assert second.close()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


async def test_leader_exits_on_term_but_term_ignoring_grandchild_is_killed(
    tmp_path: Path,
) -> None:
    """leader.wait 不是整组完成；孙进程仍活时必须升级 KILL。"""
    ready = tmp_path / "grandchild.pid"
    control_python = _install_isolated_test_package(tmp_path / "control")
    program = r"""
import os
from pathlib import Path
import signal
import sys
import time

child = os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True:
        time.sleep(1)
Path(sys.argv[1]).write_text(str(child), encoding="ascii")
while True:
    time.sleep(1)
    """
    supervisor = PosixProcessSupervisor()
    with patch(
        "docrestore.supervisor.posix.sys.executable",
        str(control_python),
    ):
        proc = await supervisor.spawn(
            [str(control_python), "-I", "-c", program, str(ready)],
            stdio=StdioSpec(),
            isolate_group=True,
            die_with_parent=True,
        )
    try:
        supervisor.track_for_emergency_cleanup(proc)
        for _ in range(500):
            try:
                grandchild = int(ready.read_text(encoding="ascii"))
            except (FileNotFoundError, ValueError):
                await asyncio.sleep(0.01)
                continue
            break
        else:
            raise AssertionError("grandchild fixture did not become ready")
        assert _process_is_active(grandchild)
        # production server 在 ready 后重复 track，把已 fork 孙进程纳入
        # TERM→KILL 两阶段身份守卫；只登记组长时必须 fail-safe 拒绝裸 PGID。
        supervisor.track_for_emergency_cleanup(proc)

        await supervisor.terminate_tree(proc, grace_seconds=0.2)

        assert not _process_is_active(grandchild)
        assert supervisor.tracked_group_tokens == frozenset()
    finally:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)


async def test_reused_pid_fingerprint_never_kills_live_group(
    tmp_path: Path,
) -> None:
    """同 pid/pgid 但 starttime 不同时视为复用，绝不 killpg。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    lock_path = tasks_root / "runtime-host.lock"
    descriptor = os.open(
        lock_path,
        os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    raw = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(60)",
        start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        leader = read_process_identity(raw.pid)
        owner = read_process_identity(os.getpid())
        assert leader is not None
        assert owner is not None
        reused = leader.model_copy(
            update={"start_time_ticks": leader.start_time_ticks + 1},
        )
        stale_owner = owner.model_copy(
            update={"start_time_ticks": owner.start_time_ticks + 1},
        )
        lease_stat = os.fstat(descriptor)
        previous = RuntimeOwnershipRecord(
            schema_version=1,
            instance_id="b" * 64,
            release_scope=_RELEASE_SCOPE,
            build_id="fixture-build",
            boot_id=Path("/proc/sys/kernel/random/boot_id")
            .read_text(encoding="ascii")
            .strip(),
            lease_device=lease_stat.st_dev,
            lease_inode=lease_stat.st_ino,
            owner=stale_owner,
            groups=(
                ManagedProcessGroup(leader=reused, members=(reused,)),
            ),
        )
        lease_payload = {
            "schema_version": 1,
            "pid": previous.owner.pid,
            "build_id": previous.build_id,
            "instance_id": previous.instance_id,
            "release_scope": previous.release_scope,
            "boot_id": previous.boot_id,
            "start_time_ticks": previous.owner.start_time_ticks,
            "uid": previous.owner.uid,
        }
        os.ftruncate(descriptor, 0)
        os.pwrite(
            descriptor,
            json.dumps(lease_payload).encode("ascii"),
            0,
        )
        os.fsync(descriptor)
        (tasks_root / "runtime-host.processes.json").write_text(
            json.dumps(previous.model_dump(mode="json")),
            encoding="utf-8",
        )
        calls: list[ManagedProcessGroup] = []
        registry = RuntimeProcessOwnershipRegistry(
            tasks_root,
            lease_descriptor=descriptor,
            release_scope=_RELEASE_SCOPE,
            build_id="fixture-build",
            terminate_group=lambda group, _grace: _record_terminated_group(
                calls,
                group,
            ),
        )

        registry.begin()

        assert calls == []
        assert raw.returncode is None
        assert registry.recovered_groups == ()
        assert registry.close()
    finally:
        with suppress(ProcessLookupError):
            raw.kill()
        for _ in range(200):
            if raw.returncode is not None:
                break
            await asyncio.sleep(0.01)
        assert raw.returncode is not None
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


_SERVER_PROGRAM = r"""
import json
import os
from pathlib import Path
import socket
import sys
import time

ready = Path(sys.argv[1])
listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", 0))
listener.listen(8)
child = os.fork()
if child == 0:
    while True:
        time.sleep(1)
ready.write_text(
    json.dumps({
        "leader": os.getpid(),
        "grandchild": child,
        "group": os.getpgrp(),
        "port": listener.getsockname()[1],
    }),
    encoding="utf-8",
)
while True:
    time.sleep(1)
"""


def _host_program() -> str:
    return f"""
import asyncio
import json
import os
from pathlib import Path
import sys

from docrestore.runtime.host import RuntimeHostLease
from docrestore.supervisor.base import StdioSpec
from docrestore.supervisor.posix import PosixProcessSupervisor

SERVER_PROGRAM = {_SERVER_PROGRAM!r}

async def main():
    tasks_root = Path(sys.argv[1])
    server_ready = Path(sys.argv[2])
    host_ready = Path(sys.argv[3])
    supervisor = PosixProcessSupervisor()
    lease = RuntimeHostLease(
        tasks_root,
        build_id="fixture-build",
        release_scope={_RELEASE_SCOPE!r},
        supervisor=supervisor,
    )
    lease.acquire()
    proc = await supervisor.spawn(
        [sys.executable, "-c", SERVER_PROGRAM, str(server_ready)],
        stdio=StdioSpec(),
        isolate_group=True,
        die_with_parent=True,
    )
    supervisor.track_for_emergency_cleanup(proc)
    for _ in range(500):
        if server_ready.exists():
            break
        await asyncio.sleep(0.01)
    else:
        raise RuntimeError("server fixture did not become ready")
    supervisor.track_for_emergency_cleanup(proc)
    host_ready.write_text(
        json.dumps({{"host": os.getpid(), "group": proc.pid}}),
        encoding="utf-8",
    )
    while True:
        await asyncio.sleep(1)

asyncio.run(main())
"""


def _install_isolated_test_package(control_root: Path) -> Path:
    """将当前包投影到隔离 control，使 watchdog ``-I -m`` 可导入。"""
    venv.EnvBuilder(
        with_pip=False,
        system_site_packages=True,
        symlinks=True,
    ).create(control_root)
    executable = control_root / "bin" / "python"
    query = subprocess.run(  # noqa: S603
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
    shutil.copytree(
        _PROJECT_ROOT / "backend" / "docrestore",
        site_packages / "docrestore",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    return executable


def _wait_until(predicate: object, *, timeout: float = 10.0) -> None:
    assert callable(predicate)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition did not become true before timeout")


def _process_is_active(pid: int) -> bool:
    return read_process_identity(pid) is not None


def _port_is_bindable(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
    except OSError:
        return False
    return True


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc + fork contract")
def test_sigkill_host_watchdog_closes_group_before_restart(
    tmp_path: Path,
) -> None:
    """真实 fork 孙进程：host SIGKILL 后 watchdog 当下回收整组。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    server_ready = tmp_path / "server-ready.json"
    host_ready = tmp_path / "host-ready.json"
    host_stderr = tmp_path / "host-stderr.log"
    control_python = _install_isolated_test_package(tmp_path / "control")
    environment = {"PATH": os.defpath}
    with host_stderr.open("wb") as stderr_stream:
        host = subprocess.Popen(  # noqa: S603
            [
                str(control_python),
                "-c",
                _host_program(),
                str(tasks_root),
                str(server_ready),
                str(host_ready),
            ],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr_stream,
        )
    group = 0
    try:
        try:
            _wait_until(lambda: server_ready.exists() and host_ready.exists())
        except AssertionError as exc:
            diagnostic = host_stderr.read_text(
                encoding="utf-8",
                errors="replace",
            )
            raise AssertionError(
                f"host fixture startup failed: returncode={host.poll()}; "
                f"stderr={diagnostic}",
            ) from exc
        server = json.loads(server_ready.read_text(encoding="utf-8"))
        host_payload = json.loads(host_ready.read_text(encoding="utf-8"))
        group = int(server["group"])
        leader = int(server["leader"])
        grandchild = int(server["grandchild"])
        port = int(server["port"])
        # ownership leader 是 watchdog，目标 server 与它同组但不再是组长。
        assert group == int(host_payload["group"])
        assert leader != group
        assert _process_is_active(grandchild)
        assert not _port_is_bindable(port)

        os.kill(host.pid, signal.SIGKILL)
        assert host.wait(timeout=5) == -signal.SIGKILL
        _wait_until(lambda: not _process_is_active(group))
        _wait_until(lambda: not _process_is_active(leader))
        _wait_until(lambda: not _process_is_active(grandchild))
        _wait_until(lambda: _port_is_bindable(port))

        recovering = PosixProcessSupervisor()
        lease = RuntimeHostLease(
            tasks_root,
            build_id="fixture-build",
            release_scope=_RELEASE_SCOPE,
            supervisor=recovering,
        )
        lease.acquire()
        try:
            assert recovering.recovered_group_tokens == ()
        finally:
            lease.release()

        assert not (tasks_root / "runtime-host.processes.json").exists()
        assert not tuple(tasks_root.glob(".runtime-host.processes.tmp*"))
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=5)
        if group > 0:
            with suppress(ProcessLookupError):
                os.killpg(group, signal.SIGKILL)
