# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Paddle VL server 的 production 动态加载环境边界。"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable, Sequence
from typing import cast


_LOADER_ENVIRONMENT_KEYS = frozenset(
    {"LD_AUDIT", "LD_LIBRARY_PATH", "LD_PRELOAD"},
)
_EnvironmentSetItem = Callable[[object, object, object], None]
_PutEnv = Callable[[object, object], None]
_ORIGINAL_ENVIRONMENT_SETITEM = cast(
    _EnvironmentSetItem,
    type(os.environ).__setitem__,
)
_ORIGINAL_PUTENV = cast(_PutEnv, os.putenv)
_guard_installed = False


def _loader_environment_key(key: object) -> str | None:
    """将 str/bytes 环境键归一化；其他类型交给标准库报错。"""
    if isinstance(key, str):
        return key
    if isinstance(key, bytes):
        try:
            return key.decode("ascii")
        except UnicodeDecodeError:
            return None
    return None


def _guarded_environment_setitem(
    environment: object,
    key: object,
    value: object,
) -> None:
    """拒绝 loader 注入写回，其他 ``os.environ`` 语义原样委托。"""
    if _loader_environment_key(key) in _LOADER_ENVIRONMENT_KEYS:
        return
    _ORIGINAL_ENVIRONMENT_SETITEM(environment, key, value)


def _guarded_putenv(key: object, value: object) -> None:
    """同步拒绝绕过 ``os.environ`` 的直接 ``os.putenv`` 写入。"""
    if _loader_environment_key(key) in _LOADER_ENVIRONMENT_KEYS:
        return
    _ORIGINAL_PUTENV(key, value)


def _clear_loader_environment() -> None:
    """从 Python mapping 与底层进程环境同时移除 loader 注入。"""
    for name in _LOADER_ENVIRONMENT_KEYS:
        os.environ.pop(name, None)
        os.unsetenv(name)


def install_loader_environment_guard() -> None:
    """在任何第三方 import 前安装进程生命期写保护。"""
    global _guard_installed  # noqa: PLW0603 - 进程生命期单次安装

    if not _guard_installed:
        _clear_loader_environment()
        environment_type = type(os.environ)
        environment_type.__setitem__ = (  # type: ignore[method-assign]
            _guarded_environment_setitem
        )
        os.putenv = _guarded_putenv
        _guard_installed = True
    # 幂等调用仍重新清理，抵御安装前已存在的 mapping/C 环境漂移。
    _clear_loader_environment()


def main(argv: Sequence[str] | None = None) -> object:
    """安装终身写保护后，把 server argv 原样交给 PaddleX。"""
    install_loader_environment_guard()

    server_module = importlib.import_module("paddlex.inference.genai.server")
    server_main = cast(
        Callable[[Sequence[str] | None], object],
        server_module.main,
    )
    arguments = list(sys.argv[1:] if argv is None else argv)
    return server_main(arguments)


if __name__ == "__main__":
    main()


__all__ = ["install_loader_environment_guard", "main"]
