# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""资料库独占目录下的耐久写入与读取。"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from docrestore.runtime._atomic import write_bytes_noreplace

from .contracts import LibraryError, new_id


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_dir(path: Path) -> None:
    if not path.exists():
        path.mkdir(mode=0o700)
        sync_dir(path.parent)
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise LibraryError("LIBRARY_STORAGE_INVALID", 503)


def regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
    return info


def read_file(path: Path, limit: int) -> bytes:
    """只接受有界、单链接、读取期间未替换的普通文件。"""
    before = regular(path)
    if before.st_size > limit:
        raise LibraryError("LIBRARY_FILE_TOO_LARGE", 413)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        if not os.path.samestat(before, opened):
            raise LibraryError("SNAPSHOT_CHANGED")
        data = stream.read(before.st_size + 1)
    after = regular(path)
    if (
        len(data) != before.st_size or not os.path.samestat(before, after)
        or after.st_ctime_ns != before.st_ctime_ns
        or after.st_mtime_ns != before.st_mtime_ns
    ):
        raise LibraryError("SNAPSHOT_CHANGED")
    return data


def publish(path: Path, payload: bytes) -> None:
    write_bytes_noreplace(path, payload, mode=0o600)
    sync_dir(path.parent)


def replace_head(path: Path, payload: bytes) -> None:
    """仅用于已独占的可变控制指针，不用于对象。"""
    tmp = path.with_name(f".library-head-{new_id()}")
    write_bytes_noreplace(tmp, payload, mode=0o600)
    os.replace(tmp, path)
    sync_dir(path.parent)
