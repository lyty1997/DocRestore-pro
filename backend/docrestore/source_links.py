# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""服务器文件选择器登记的末级链接。登记文件不复制绝对路径或文件内容。"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from pydantic import BaseModel

STAGE_PREFIX = "docrestore_src_"
STAGE_RECORD = ".docrestore-sources.json"


class SelectedInputs(BaseModel):
    entries: dict[str, str]


def managed_directory(directory: Path) -> bool:
    if (not directory.name.startswith(STAGE_PREFIX)
            or directory.parent != Path(tempfile.gettempdir()).resolve()):
        return False
    info = directory.lstat()
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077)


def link_identity(link: Path) -> tuple[Path, str]:
    """绑定目录、链接自身、目标路径和普通文件版本。仅接受直接指向规范绝对路径的链接。"""
    root = link.parent.stat()
    node = link.lstat()
    target = link.readlink()
    if (not stat.S_ISLNK(node.st_mode) or not target.is_absolute()
            or target.resolve(strict=True) != target):
        raise ValueError("输入链接不是直接绝对路径")
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("目标不是普通文件")
    identity = [
        root.st_dev, root.st_ino, link.name, node.st_ino, node.st_ctime_ns, str(target),
        info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size,
    ]
    return target, hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def register_links(directory: Path, names: set[str]) -> None:
    entries = {name: link_identity(directory / name)[1] for name in sorted(names)}
    with (directory / STAGE_RECORD).open("x", encoding="utf-8") as stream:
        stream.write(SelectedInputs(entries=entries).model_dump_json())
