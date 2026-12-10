# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""Linux production runtime 的受管进程组所有权登记。

登记文件只在 ``runtime-host`` 已持有 tasks-root lease 的期间读写。它不按
cmdline 猜测进程归属，而是持久化 Linux ``/proc`` 的不可变启动指纹；新 host
只会对仍精确命中旧指纹的进程组执行定向清理。
"""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import re
import secrets
import stat
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_REGISTRY_NAME = "runtime-host.processes.json"
_REGISTRY_TEMP_NAME = ".runtime-host.processes.tmp"
_MAX_REGISTRY_BYTES = 1024 * 1024
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_INSTANCE_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_BOOT_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
)
_BUILD_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class RuntimeOwnershipError(RuntimeError):
    """持久化所有权无法安全验证或恢复。"""


class ProcessIdentity(BaseModel):
    """一个 Linux 进程的防 PID 复用指纹。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    pid: int = Field(gt=0)
    start_time_ticks: int = Field(ge=0)
    process_group: int = Field(gt=0)
    session: int = Field(gt=0)
    uid: int = Field(ge=0)


class ManagedProcessGroup(BaseModel):
    """一个独占 session 的受管进程组及已观测成员。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    leader: ProcessIdentity
    members: tuple[ProcessIdentity, ...]

    @field_validator("members", mode="before")
    @classmethod
    def _array_to_tuple(cls, value: object) -> object:
        if isinstance(value, tuple):
            return value
        if not isinstance(value, list):
            raise ValueError("members 必须是 JSON array")
        return tuple(value)

    @model_validator(mode="after")
    def _validate_group(self) -> Self:
        leader = self.leader
        if (
            leader.process_group != leader.pid
            or leader.session != leader.pid
            or not self.members
            or self.members != tuple(sorted(self.members, key=lambda item: item.pid))
            or len({member.pid for member in self.members}) != len(self.members)
            or leader not in self.members
            or any(
                member.process_group != leader.pid
                or member.session != leader.session
                or member.uid != leader.uid
                for member in self.members
            )
        ):
            raise ValueError("受管进程组身份无效")
        return self


class RuntimeOwnershipRecord(BaseModel):
    """与一个 host lease inode 绑定的完整进程组登记。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1]
    instance_id: str
    release_scope: str
    build_id: str
    boot_id: str
    lease_device: int = Field(ge=0)
    lease_inode: int = Field(gt=0)
    owner: ProcessIdentity
    groups: tuple[ManagedProcessGroup, ...]

    @field_validator("groups", mode="before")
    @classmethod
    def _groups_array_to_tuple(cls, value: object) -> object:
        if isinstance(value, tuple):
            return value
        if not isinstance(value, list):
            raise ValueError("groups 必须是 JSON array")
        return tuple(value)

    @field_validator("instance_id")
    @classmethod
    def _validate_instance_id(cls, value: str) -> str:
        if not _INSTANCE_PATTERN.fullmatch(value):
            raise ValueError("instance_id 无效")
        return value

    @field_validator("release_scope")
    @classmethod
    def _validate_release_scope(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("release_scope 无效")
        return value

    @field_validator("build_id")
    @classmethod
    def _validate_build_id(cls, value: str) -> str:
        if not _BUILD_ID_PATTERN.fullmatch(value):
            raise ValueError("build_id 无效")
        return value

    @field_validator("boot_id")
    @classmethod
    def _validate_boot_id(cls, value: str) -> str:
        if not _BOOT_ID_PATTERN.fullmatch(value):
            raise ValueError("boot_id 无效")
        return value

    @model_validator(mode="after")
    def _validate_groups(self) -> Self:
        keys = tuple(
            (group.leader.pid, group.leader.start_time_ticks)
            for group in self.groups
        )
        if (
            self.groups
            != tuple(
                sorted(
                    self.groups,
                    key=lambda group: (
                        group.leader.pid,
                        group.leader.start_time_ticks,
                    ),
                ),
            )
            or len(keys) != len(set(keys))
            or any(group.leader.uid != self.owner.uid for group in self.groups)
        ):
            raise ValueError("受管进程组列表无效")
        return self


def _reject_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeOwnershipError("进程所有权登记包含重复字段")
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> object:
    raise RuntimeOwnershipError(f"进程所有权登记包含非 JSON 常量: {value}")


def _read_proc_stat_fields(pid: int) -> list[str] | None:
    """读取 ``/proc/<pid>/stat`` 的 comm 后字段。"""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        rparen = raw.rindex(")")
    except (OSError, ValueError):
        return None
    return raw[rparen + 2 :].split()


def read_process_identity(pid: int) -> ProcessIdentity | None:
    """稳定读取进程身份；读取过程中 PID 复用则返回 ``None``。"""
    first = _read_proc_stat_fields(pid)
    if first is None or len(first) <= 19:
        return None
    try:
        uid = os.stat(f"/proc/{pid}", follow_symlinks=False).st_uid
    except OSError:
        return None
    second = _read_proc_stat_fields(pid)
    if second is None or len(second) <= 19:
        return None
    if second[0] == "Z":
        # zombie 已不持有 listener/GPU/文件描述符，且无法再被信号
        # 清除；把它当活成员会让恢复永久误报失败。
        return None
    try:
        first_key = (int(first[2]), int(first[3]), int(first[19]))
        second_key = (int(second[2]), int(second[3]), int(second[19]))
    except ValueError:
        return None
    if first_key != second_key:
        return None
    process_group, session, start_time_ticks = second_key
    try:
        return ProcessIdentity(
            pid=pid,
            start_time_ticks=start_time_ticks,
            process_group=process_group,
            session=session,
            uid=uid,
        )
    except ValueError:
        return None


def _identity_exists(identity: ProcessIdentity) -> bool:
    return read_process_identity(identity.pid) == identity


def _current_boot_id() -> str:
    try:
        value = Path("/proc/sys/kernel/random/boot_id").read_text(
            encoding="ascii",
        ).strip().lower()
    except OSError as exc:
        raise RuntimeOwnershipError("无法读取 Linux boot id") from exc
    if not _BOOT_ID_PATTERN.fullmatch(value):
        raise RuntimeOwnershipError("Linux boot id 格式无效")
    return value


def current_pid_scope() -> str | None:
    """返回数字 PID 所属的内核和命名空间，无法核实时禁止据此回收。"""
    try:
        namespace = Path("/proc/self/ns/pid").stat().st_ino
        return f"{_current_boot_id().replace('-', '')}.{namespace}"
    except (OSError, UnicodeError, RuntimeOwnershipError):
        return None


def _group_members(leader: ProcessIdentity) -> tuple[ProcessIdentity, ...]:
    """按内核 pgid/sid/uid 收集组成员，不读取或匹配 cmdline。"""
    try:
        entries = os.listdir("/proc")
    except OSError as exc:
        raise RuntimeOwnershipError("无法枚举受管进程组成员") from exc
    members: list[ProcessIdentity] = []
    for entry in entries:
        if not entry.isdigit():
            continue
        identity = read_process_identity(int(entry))
        if identity is None:
            continue
        if (
            identity.process_group == leader.process_group
            and identity.session == leader.session
            and identity.uid == leader.uid
        ):
            members.append(identity)
    members.sort(key=lambda item: item.pid)
    if leader not in members:
        raise RuntimeOwnershipError("受管进程组组长身份已变化")
    return tuple(members)


def snapshot_managed_process_group(pid: int) -> ManagedProcessGroup:
    """固定一个独占 session 的当前身份快照。"""
    leader = read_process_identity(pid)
    if leader is None or leader.process_group != pid or leader.session != pid:
        raise RuntimeOwnershipError("只能固定身份稳定的独占进程组")
    return ManagedProcessGroup(leader=leader, members=_group_members(leader))


def managed_process_group_has_live_identity(
    group: ManagedProcessGroup,
) -> bool:
    """至少一个已保存成员仍精确命中时才允许向组发送信号。"""
    return any(_identity_exists(member) for member in group.members)


def live_process_group_members(pgid: int) -> tuple[ProcessIdentity, ...]:
    """返回一个 pgid 当前的非 zombie 成员，不读 cmdline。"""
    if pgid <= 0:
        raise RuntimeOwnershipError("进程组标识无效")
    try:
        entries = os.listdir("/proc")
    except OSError as exc:
        raise RuntimeOwnershipError("无法枚举进程组成员") from exc
    members: list[ProcessIdentity] = []
    for entry in entries:
        if not entry.isdigit():
            continue
        identity = read_process_identity(int(entry))
        if identity is not None and identity.process_group == pgid:
            members.append(identity)
    return tuple(sorted(members, key=lambda item: item.pid))


def _write_all(descriptor: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("进程所有权登记写入失败")
        remaining = remaining[written:]


class RuntimeProcessOwnershipRegistry:
    """在已加锁的 tasks-root 内原子管理受管进程组登记。"""

    def __init__(
        self,
        tasks_root: Path,
        *,
        lease_descriptor: int,
        release_scope: str,
        build_id: str,
        terminate_group: Callable[[ManagedProcessGroup, float], bool],
    ) -> None:
        self._tasks_root = tasks_root
        self._lease_descriptor = lease_descriptor
        self._release_scope = release_scope
        self._build_id = build_id
        self._terminate_group = terminate_group
        self._directory_descriptor: int | None = None
        self._record: RuntimeOwnershipRecord | None = None
        self._recovered_groups: tuple[int, ...] = ()

    @property
    def recovered_groups(self) -> tuple[int, ...]:
        return self._recovered_groups

    @property
    def has_groups(self) -> bool:
        return bool(self._record is not None and self._record.groups)

    @property
    def record(self) -> RuntimeOwnershipRecord:
        if self._record is None:
            raise RuntimeOwnershipError("进程所有权登记尚未绑定")
        return self._record

    def _open_directory(self) -> int:
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            descriptor = os.open(self._tasks_root, flags)
            descriptor_stat = os.fstat(descriptor)
            path_stat = self._tasks_root.stat(follow_symlinks=False)
        except OSError as exc:
            if "descriptor" in locals():
                os.close(descriptor)
            raise RuntimeOwnershipError("无法安全打开进程登记根") from exc
        if (
            not stat.S_ISDIR(descriptor_stat.st_mode)
            or descriptor_stat.st_uid != os.geteuid()
            or (descriptor_stat.st_dev, descriptor_stat.st_ino)
            != (path_stat.st_dev, path_stat.st_ino)
        ):
            os.close(descriptor)
            raise RuntimeOwnershipError("进程登记根身份无效")
        return descriptor

    def _safe_entry_stat(self, name: str) -> os.stat_result | None:
        directory_descriptor = self._directory_descriptor
        if directory_descriptor is None:
            raise RuntimeOwnershipError("进程登记根尚未打开")
        try:
            entry_stat = os.stat(
                name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise RuntimeOwnershipError("无法检查进程登记文件") from exc
        if (
            not stat.S_ISREG(entry_stat.st_mode)
            or entry_stat.st_nlink != 1
            or entry_stat.st_uid != os.geteuid()
        ):
            raise RuntimeOwnershipError("进程登记文件 inode 不安全")
        return entry_stat

    def _remove_stale_temp(self) -> None:
        directory_descriptor = self._directory_descriptor
        if directory_descriptor is None:
            raise RuntimeOwnershipError("进程登记根尚未打开")
        if self._safe_entry_stat(_REGISTRY_TEMP_NAME) is None:
            return
        try:
            os.unlink(_REGISTRY_TEMP_NAME, dir_fd=directory_descriptor)
            os.fsync(directory_descriptor)
        except OSError as exc:
            raise RuntimeOwnershipError("无法清理未完成的进程登记临时文件") from exc

    def _load(self) -> RuntimeOwnershipRecord | None:
        directory_descriptor = self._directory_descriptor
        if directory_descriptor is None:
            raise RuntimeOwnershipError("进程登记根尚未打开")
        entry_stat = self._safe_entry_stat(_REGISTRY_NAME)
        if entry_stat is None:
            return None
        if entry_stat.st_size > _MAX_REGISTRY_BYTES:
            raise RuntimeOwnershipError("进程登记文件超过大小上限")
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
        try:
            descriptor = os.open(
                _REGISTRY_NAME,
                flags,
                dir_fd=directory_descriptor,
            )
            opened_stat = os.fstat(descriptor)
            if (
                opened_stat.st_dev != entry_stat.st_dev
                or opened_stat.st_ino != entry_stat.st_ino
            ):
                raise RuntimeOwnershipError("进程登记文件身份发生变化")
            raw = os.read(descriptor, _MAX_REGISTRY_BYTES + 1)
        except OSError as exc:
            raise RuntimeOwnershipError("无法读取进程登记文件") from exc
        finally:
            if "descriptor" in locals():
                os.close(descriptor)
        try:
            payload = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_non_json_constant,
            )
            return RuntimeOwnershipRecord.model_validate(payload)
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise RuntimeOwnershipError("进程登记文件格式无效") from exc

    def _persist(self, record: RuntimeOwnershipRecord) -> None:
        directory_descriptor = self._directory_descriptor
        if directory_descriptor is None:
            raise RuntimeOwnershipError("进程登记根尚未打开")
        self._safe_entry_stat(_REGISTRY_NAME)
        self._remove_stale_temp()
        payload = (
            json.dumps(
                record.model_dump(mode="json"),
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("ascii")
            + b"\n"
        )
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_CLOEXEC
            | os.O_NOFOLLOW
        )
        descriptor: int | None = None
        replaced = False
        try:
            descriptor = os.open(
                _REGISTRY_TEMP_NAME,
                flags,
                0o600,
                dir_fd=directory_descriptor,
            )
            _write_all(descriptor, payload)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = None
            os.replace(
                _REGISTRY_TEMP_NAME,
                _REGISTRY_NAME,
                src_dir_fd=directory_descriptor,
                dst_dir_fd=directory_descriptor,
            )
            replaced = True
            os.fsync(directory_descriptor)
        except OSError as exc:
            raise RuntimeOwnershipError("无法原子持久化进程登记") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if not replaced:
                try:
                    os.unlink(_REGISTRY_TEMP_NAME, dir_fd=directory_descriptor)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
        self._record = record

    def _delete_registry(self) -> None:
        directory_descriptor = self._directory_descriptor
        if directory_descriptor is None:
            return
        self._safe_entry_stat(_REGISTRY_NAME)
        try:
            os.unlink(_REGISTRY_NAME, dir_fd=directory_descriptor)
            os.fsync(directory_descriptor)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise RuntimeOwnershipError("无法删除进程登记文件") from exc

    def _require_current_recovery_scope(
        self,
        previous: RuntimeOwnershipRecord,
    ) -> None:
        """同一 boot 内要求 registry 精确绑定当前 lease/release/euid。"""
        lease_stat = os.fstat(self._lease_descriptor)
        if (
            previous.lease_device != lease_stat.st_dev
            or previous.lease_inode != lease_stat.st_ino
            or previous.release_scope != self._release_scope
            or previous.owner.uid != os.geteuid()
        ):
            raise RuntimeOwnershipError(
                "旧进程登记不属于当前 host lease/release",
            )

    def _recover(self, previous: RuntimeOwnershipRecord) -> tuple[int, ...]:
        boot_id = _current_boot_id()
        if previous.boot_id != boot_id:
            # 内核重启后旧 PID 空间与进程组均已失效；即使部署同时替换
            # lease inode，也无需、且不得向新 boot 的数字 PID/PGID 发信号。
            return ()
        self._require_current_recovery_scope(previous)
        if _identity_exists(previous.owner):
            raise RuntimeOwnershipError("旧 runtime owner 仍存活，拒绝恢复")

        current_identity = read_process_identity(os.getpid())
        if current_identity is None:
            raise RuntimeOwnershipError("无法读取当前 runtime owner 身份")
        recovered: list[int] = []
        for group in previous.groups:
            if not managed_process_group_has_live_identity(group):
                # 整组已退出，或 PID/PGID 已复用；绝不向新组发信号。
                continue
            pgid = group.leader.process_group
            if pgid == current_identity.process_group:
                raise RuntimeOwnershipError("旧登记与当前 host 进程组冲突")
            if not self._terminate_group(group, 3.0):
                raise RuntimeOwnershipError("旧受管进程组未能完整回收")
            try:
                remaining_group = live_process_group_members(pgid)
            except RuntimeOwnershipError as exc:
                raise RuntimeOwnershipError("无法确认旧进程组已回收") from exc
            if (
                managed_process_group_has_live_identity(group)
                or remaining_group
            ):
                raise RuntimeOwnershipError("旧受管进程组未能完整回收")
            recovered.append(pgid)
        return tuple(recovered)

    def begin(self) -> RuntimeOwnershipRecord:
        """恢复旧登记并建立当前空登记；调用方必须已持有 lease。"""
        if self._directory_descriptor is not None:
            raise RuntimeOwnershipError("进程所有权登记已绑定")
        if not _SHA256_PATTERN.fullmatch(self._release_scope):
            raise RuntimeOwnershipError("release scope 无效")
        if not _BUILD_ID_PATTERN.fullmatch(self._build_id):
            raise RuntimeOwnershipError("build id 无效")

        self._directory_descriptor = self._open_directory()
        try:
            self._remove_stale_temp()
            previous = self._load()
            if previous is not None:
                self._recovered_groups = self._recover(previous)
            owner = read_process_identity(os.getpid())
            if owner is None:
                raise RuntimeOwnershipError("无法固定当前 runtime owner 身份")
            lease_stat = os.fstat(self._lease_descriptor)
            current = RuntimeOwnershipRecord(
                schema_version=1,
                instance_id=secrets.token_hex(32),
                release_scope=self._release_scope,
                build_id=self._build_id,
                boot_id=_current_boot_id(),
                lease_device=lease_stat.st_dev,
                lease_inode=lease_stat.st_ino,
                owner=owner,
                groups=(),
            )
            self._persist(current)
            return current
        except Exception:
            directory_descriptor = self._directory_descriptor
            self._directory_descriptor = None
            if directory_descriptor is not None:
                os.close(directory_descriptor)
            raise

    def track(self, pid: int) -> ManagedProcessGroup:
        """登记或刷新一个独占组；重复调用会纳入新 fork 的孙进程。"""
        record = self.record
        group = snapshot_managed_process_group(pid)
        leader = group.leader
        if leader.uid != record.owner.uid:
            raise RuntimeOwnershipError("受管进程组与 runtime owner uid 不一致")
        groups_by_pid = {item.leader.pid: item for item in record.groups}
        groups_by_pid[leader.pid] = group
        updated = record.model_copy(
            update={
                "groups": tuple(
                    groups_by_pid[key] for key in sorted(groups_by_pid)
                ),
            },
        )
        self._persist(RuntimeOwnershipRecord.model_validate(updated))
        return group

    def group_snapshot(self, pid: int) -> ManagedProcessGroup | None:
        """返回已原子提交的组快照，不重新读取现场 ``/proc``。"""
        return next(
            (
                group
                for group in self.record.groups
                if group.leader.pid == pid
            ),
            None,
        )

    def untrack(self, pid: int) -> None:
        """原子移除已结束的组；未知 pid 幂等返回。"""
        record = self.record
        remaining = tuple(group for group in record.groups if group.leader.pid != pid)
        if remaining == record.groups:
            return
        updated = record.model_copy(update={"groups": remaining})
        self._persist(RuntimeOwnershipRecord.model_validate(updated))

    def close(self) -> bool:
        """关闭登记；无组时删除文件，有残留时保留给下一 host。"""
        directory_descriptor = self._directory_descriptor
        if directory_descriptor is None:
            return True
        clean = not self.has_groups
        try:
            if clean:
                self._delete_registry()
        finally:
            self._directory_descriptor = None
            self._record = None
            os.close(directory_descriptor)
        return clean


__all__ = [
    "ManagedProcessGroup",
    "ProcessIdentity",
    "RuntimeOwnershipError",
    "RuntimeOwnershipRecord",
    "RuntimeProcessOwnershipRegistry",
    "current_pid_scope",
    "live_process_group_members",
    "managed_process_group_has_live_identity",
    "read_process_identity",
    "snapshot_managed_process_group",
]
