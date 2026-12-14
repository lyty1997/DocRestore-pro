# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""显式根目录与单写实例约束。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Self

from pydantic import Field, field_validator, model_validator

from docrestore.runtime.config import (
    RuntimeSettings,
    _directory_identity,
    _normalise_absolute_path,
    _open_verified_directory,
    _paths_overlap,
    _probe_writable_directory,
    _reject_existing_symlink_chain,
)

from .contracts import Contract, LibraryError


class LibrarySettings(Contract):
    db_root: Path
    config_root: Path
    library_root: Path
    excluded: tuple[Path, ...] = ()
    quota_bytes: int | None = Field(default=None, gt=0)

    @field_validator("db_root", "config_root", "library_root", mode="before")
    @classmethod
    def absolute_path(cls, value: object) -> Path:
        return _normalise_absolute_path(value, label="资料库根目录")

    @property
    def roots(self) -> tuple[Path, ...]:
        return self.db_root, self.config_root, self.library_root

    @property
    def database(self) -> Path:
        return self.db_root / "library.db"

    @property
    def control(self) -> Path:
        return self.library_root / "control"

    @property
    def head(self) -> Path:
        return self.config_root / "library-head.json"

    @model_validator(mode="after")
    def check_paths(self) -> Self:
        for i, path in enumerate(self.roots):
            for other in self.roots[i + 1:] + self.excluded:
                if _paths_overlap(path, other):
                    raise ValueError("资料库、数据库、配置与转换根必须独立")
        return self

    @contextmanager
    def lease(self) -> Iterator[None]:
        """生产与开发共用路径探针。进程退出后内核释放目录锁。"""
        import fcntl

        with ExitStack() as stack:
            seen = {
                (info.st_dev, info.st_ino)
                for path in self.excluded if path.exists()
                for info in [path.stat()]
            }
            for path in self.roots:
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                _reject_existing_symlink_chain(path, label="资料库根目录")
                descriptor = _open_verified_directory(path)
                stack.callback(os.close, descriptor)
                identity = _directory_identity(descriptor)
                if identity in seen:
                    raise LibraryError("LIBRARY_ROOT_CONFLICT")
                seen.add(identity)
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise LibraryError("LIBRARY_ALREADY_OPEN") from None
                _probe_writable_directory(descriptor)
            yield


def resolve_settings(
    *, production: bool, context: object | None, storage_roots: tuple[Path, ...],
    model_root: Path,
) -> LibrarySettings | None:
    """生产只接受 RuntimeContext 内的设置。开发仅显式启用。"""
    if production:
        runtime = getattr(context, "settings", None)
        if not isinstance(runtime, RuntimeSettings) or not runtime.enable_library:
            return None
        assert runtime.library_root is not None
        return LibrarySettings(
            db_root=runtime.db_root, config_root=runtime.config_root,
            library_root=runtime.library_root,
            excluded=(
                runtime.prefix, runtime.models_root, runtime.tasks_root,
                runtime.logs_root, runtime.cache_root, runtime.inputs_root,
                runtime.outputs_root, *storage_roots,
            ),
        )
    flag = os.getenv("DOCRESTORE_ENABLE_LIBRARY", "0")
    if flag == "0":
        return None
    if flag != "1":
        raise LibraryError("LIBRARY_CONFIG_INVALID")
    return LibrarySettings(
        db_root=Path(os.getenv("DOCRESTORE_DB_ROOT", "")),
        config_root=Path(os.getenv("DOCRESTORE_CONFIG_ROOT", "")),
        library_root=Path(os.getenv("DOCRESTORE_LIBRARY_ROOT", "")),
        excluded=(*storage_roots, model_root.resolve()),
    )
