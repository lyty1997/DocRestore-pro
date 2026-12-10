# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""私有工作目录内的受管 OCR 写者登记，宿主退出后仍可核对。"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkstemp

from docrestore.supervisor.base import SupervisedProcess
from docrestore.supervisor.ownership import current_pid_scope

_PREFIX = ".ocr-writer-"
_WRITER = re.compile(
    r"\.ocr-writer-(?P<scope>[a-f0-9]{32}\.\d+)-(?P<kind>pid|group)-"
    r"(?P<pid>[1-9][0-9]{0,9})-[a-zA-Z0-9_]+",
)


@contextmanager
def pending_workspace_writer(directory: Path | None) -> Iterator[Callable[[], None]]:
    """启动写者前保留未知身份标记；登记真实身份后才允许撤销。"""
    marker: str | None = None
    if directory is not None:
        fd, marker = mkstemp(dir=directory, prefix=f"{_PREFIX}pending-")
        os.close(fd)

    def transfer() -> None:
        nonlocal marker
        if marker is not None:
            os.unlink(marker)
            marker = None

    yield transfer


@contextmanager
def record_workspace_writer(
    directory: Path | None, process: SupervisedProcess | None,
) -> Iterator[None]:
    """发命令前登记，只有收到完整响应才撤销。异常路径由目录回收者核实。"""
    if directory is None or process is None:
        yield
        return
    kind = "group" if process.isolate_group else "pid"
    scope = current_pid_scope() or "unknown"
    prefix = f"{_PREFIX}{scope}-{kind}-{process.pid}-"
    fd, marker = mkstemp(dir=directory, prefix=prefix)
    os.close(fd)
    yield
    os.unlink(marker)


def workspace_may_have_writer(directory: Path) -> bool:
    """在目录租约下只读探测；身份或存活状态未知时继续保留目录。"""
    for entry in directory.iterdir():
        if not entry.name.startswith(_PREFIX):
            continue
        match = _WRITER.fullmatch(entry.name)
        if match is None or match["scope"] != current_pid_scope():
            return True
        probe = os.killpg if match["kind"] == "group" else os.kill
        try:
            probe(int(match["pid"]), 0)
        except ProcessLookupError:
            continue
        except (OSError, OverflowError):
            return True
        return True
    return False
