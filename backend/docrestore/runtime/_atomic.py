# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux 同目录 no-replace 原子文件发布。"""

from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import sys
import uuid
from contextlib import suppress
from dataclasses import dataclass


_AT_FDCWD = -100
_RENAME_NOREPLACE = 1


@dataclass(slots=True)
class _WriteResources:
    descriptor: int | None = None
    temporary: Path | None = None


class _NoReplaceFailure(OSError):
    """renameat2 明确返回失败，source 仍归调用方。"""


class _NoReplaceTargetExists(FileExistsError):
    """renameat2 明确返回 EEXIST，source 仍归调用方。"""


def _require_linux() -> None:
    if sys.platform != "linux":
        raise OSError(errno.ENOSYS, "no-replace 原子发布仅支持 Linux runtime")


def add_note_safely(failure: BaseException, note: str) -> None:
    """尽力附加固定 note，绝不让损坏的 ``__notes__`` 改写原异常。"""
    with suppress(BaseException):
        BaseException.add_note(failure, note)


def rename_noreplace(source: Path, target: Path) -> None:
    """原子移动 ``source``；``target`` 已存在时绝不覆盖。"""
    _require_linux()
    try:
        renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as exc:
        raise _NoReplaceFailure(errno.ENOSYS, "libc 缺少 renameat2") from exc
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = renameat2(
        _AT_FDCWD,
        os.fsencode(source),
        _AT_FDCWD,
        os.fsencode(target),
        _RENAME_NOREPLACE,
    )
    if result != 0:
        error_number = ctypes.get_errno() or errno.EIO
        failure_type = (
            _NoReplaceTargetExists
            if error_number == errno.EEXIST
            else _NoReplaceFailure
        )
        raise failure_type(error_number, os.strerror(error_number))


def _write_all(descriptor: int, payload: bytes) -> None:
    """用底层 descriptor 完整写入，避免文件上下文隐式 close。"""
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError(errno.EIO, "原子写入未能继续")
        remaining = remaining[written:]


def _create_temporary(resources: _WriteResources, path: Path) -> None:
    """先记录不可猜临时名，再排他创建，避免 open 返回窗口遗留目录项。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW
    for _attempt in range(16):
        temporary = path.parent / f".{path.name}.tmp-{uuid.uuid4().hex}"
        resources.temporary = temporary
        try:
            resources.descriptor = os.open(temporary, flags, 0o600)
        except FileExistsError:
            # 随机名碰撞路径不属于本轮，绝不能交给统一 unlink。
            resources.temporary = None
            continue
        except OSError:
            # open 的普通失败没有移交 FD/目录项所有权。
            resources.temporary = None
            raise
        return
    raise OSError(errno.EEXIST, "无法分配私有原子写入临时名")


def _close_owned_descriptor(resources: _WriteResources) -> None:
    """移交 owner 后只 close 一次；终态未知时绝不按 fd/inode 重试。"""
    descriptor = resources.descriptor
    if descriptor is None:
        return
    # Linux close 报错后 FD 可能已释放；先从可重试资源表移交 owner，
    # 避免 finally 按数字或 inode 猜测重试、误关其他线程复用的 FD。
    resources.descriptor = None
    try:
        os.close(descriptor)
    except BaseException as exc:
        add_note_safely(
            exc,
            "原子写入 descriptor close 终态未知，未执行不安全重试",
        )
        raise


def _capture_close_failure(resources: _WriteResources) -> BaseException | None:
    try:
        _close_owned_descriptor(resources)
    except BaseException as exc:
        return exc
    return None


def _capture_unlink_failure(temporary: Path | None) -> BaseException | None:
    if temporary is None:
        return None
    try:
        temporary.unlink()
    except FileNotFoundError:
        return None
    except BaseException as exc:
        return exc
    return None


def _publish_temporary(resources: _WriteResources, target: Path) -> None:
    """发布前移交路径 owner；只在 syscall 明确失败时重新接管。"""
    temporary = resources.temporary
    assert temporary is not None
    resources.temporary = None
    try:
        rename_noreplace(temporary, target)
    except (_NoReplaceFailure, _NoReplaceTargetExists):
        resources.temporary = temporary
        raise
    except BaseException as exc:
        # syscall 是否已经消费 source 不可确认；按路径重查/清理会误删
        # 并发复用者，只能保留原控制流并交由离线残留治理。
        add_note_safely(
            exc,
            "原子发布终态未知，未按临时路径执行不安全清理",
        )
        raise


def _cleanup_failed_write(
    resources: _WriteResources,
    active_failure: BaseException | None,
) -> None:
    """清理未发布资源，保留控制流与多重失败优先级。"""
    close_failure = _capture_close_failure(resources)
    cleanup_failure = _capture_unlink_failure(resources.temporary)
    resource_failure = next(
        (
            failure
            for failure in (close_failure, cleanup_failure)
            if failure is not None and not isinstance(failure, Exception)
        ),
        None,
    )
    if resource_failure is None:
        resource_failure = cleanup_failure or close_failure
    if resource_failure is None:
        return
    if active_failure is None or isinstance(active_failure, Exception):
        if close_failure is not None and cleanup_failure is not None:
            add_note_safely(
                resource_failure,
                "原子写入的另一项临时资源清理也失败",
            )
        if active_failure is None:
            raise resource_failure
        raise resource_failure from active_failure
    add_note_safely(
        active_failure,
        "原子写入中断后的临时资源清理未完全成功",
    )


def write_bytes_noreplace(
    path: Path,
    payload: bytes,
    *,
    mode: int = 0o644,
    mtime: int | None = None,
) -> None:
    """写入并同步私有临时文件，再无覆盖地原子发布。"""
    _require_linux()
    resources = _WriteResources()
    try:
        _create_temporary(resources, path)
        assert resources.descriptor is not None
        _write_all(resources.descriptor, payload)
        os.fchmod(resources.descriptor, mode)
        if mtime is not None:
            os.utime(resources.descriptor, (mtime, mtime))
        os.fsync(resources.descriptor)
        _close_owned_descriptor(resources)
        _publish_temporary(resources, path)
    finally:
        _cleanup_failed_write(resources, sys.exception())
