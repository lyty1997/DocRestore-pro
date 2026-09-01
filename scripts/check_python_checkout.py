#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""拒绝源码、发行元数据与 console entry points 来自不同 checkout。"""

from __future__ import annotations

import importlib.util
import json
import re
import shlex
import sys
import tomllib
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname


ROOT = Path(__file__).resolve().parent.parent
PACKAGE_NAME = "docrestore"


@dataclass(frozen=True)
class ProjectIdentity:
    """当前 ``pyproject.toml`` 拥有的最小发行身份。"""

    name: str
    version: str
    console_scripts: tuple[tuple[str, str], ...]


def _string_member(owner: dict[str, object], member: str) -> str:
    value = owner.get(member)
    if not isinstance(value, str) or not value:
        raise ValueError(f"pyproject.toml 的 project.{member} 必须是非空 string")
    return value


def load_project_identity(root: Path) -> ProjectIdentity:
    """读取当前 checkout 的发行版本与 console script 声明。"""

    parsed = cast(
        object,
        tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")),
    )
    if not isinstance(parsed, dict):
        raise ValueError("pyproject.toml root 必须是 table")
    project = cast(dict[str, object], parsed).get("project")
    if not isinstance(project, dict):
        raise ValueError("pyproject.toml 缺少 project table")
    typed_project = cast(dict[str, object], project)
    scripts = typed_project.get("scripts", {})
    if not isinstance(scripts, dict):
        raise ValueError("pyproject.toml 的 project.scripts 必须是 table")

    console_scripts: list[tuple[str, str]] = []
    for raw_name, raw_target in cast(dict[object, object], scripts).items():
        if not isinstance(raw_name, str) or not raw_name:
            raise ValueError("project.scripts 的名字必须是非空 string")
        if not isinstance(raw_target, str) or not raw_target:
            raise ValueError(
                f"project.scripts.{raw_name} 必须是非空 string",
            )
        console_scripts.append((raw_name, raw_target))

    return ProjectIdentity(
        name=_string_member(typed_project, "name"),
        version=_string_member(typed_project, "version"),
        console_scripts=tuple(sorted(console_scripts)),
    )


def _normalized_distribution_name(value: str) -> str:
    """按 Python distribution name 的匹配规则归一化。"""

    return re.sub(r"[-_.]+", "-", value).lower()


def _editable_checkout_root(
    distribution: metadata.Distribution,
) -> tuple[Path | None, str | None]:
    """解析 PEP 610 editable origin；失败时返回稳定诊断。"""

    raw_direct_url = distribution.read_text("direct_url.json")
    if raw_direct_url is None:
        return None, "installed distribution 缺少 PEP 610 direct_url.json"
    try:
        parsed = cast(object, json.loads(raw_direct_url))
    except json.JSONDecodeError:
        return None, "installed distribution 的 direct_url.json 不是合法 JSON"
    if not isinstance(parsed, dict):
        return None, "installed distribution 的 direct_url.json root 不是 object"
    direct_url = cast(dict[str, object], parsed)
    dir_info = direct_url.get("dir_info")
    if not isinstance(dir_info, dict) or cast(
        dict[str, object], dir_info
    ).get("editable") is not True:
        return None, "docrestore 必须以 editable 方式安装当前 checkout"
    raw_url = direct_url.get("url")
    if not isinstance(raw_url, str):
        return None, "installed distribution 的 direct_url.json 缺少 file URL"

    parsed_url = urlsplit(raw_url)
    if (
        parsed_url.scheme != "file"
        or parsed_url.netloc not in {"", "localhost"}
        or parsed_url.query
        or parsed_url.fragment
    ):
        return None, "installed distribution 的 editable origin 必须是本地 file URL"
    decoded_path = url2pathname(unquote(parsed_url.path))
    if not decoded_path:
        return None, "installed distribution 的 editable origin 路径为空"
    return Path(decoded_path).resolve(), None


def checkout_identity_errors(
    root: Path,
    module_file: Path,
    distribution: metadata.Distribution,
) -> tuple[str, ...]:
    """返回当前 source tree 与 distribution identity 的全部不一致。"""

    expected_root = root.resolve()
    identity = load_project_identity(expected_root)
    errors: list[str] = []

    expected_module = (expected_root / "backend" / PACKAGE_NAME / "__init__.py").resolve()
    if module_file.resolve() != expected_module:
        errors.append(
            "docrestore module 未从当前 checkout 的 backend/docrestore 导入",
        )

    installed_name = distribution.metadata.get("Name")
    if (
        not isinstance(installed_name, str)
        or _normalized_distribution_name(installed_name)
        != _normalized_distribution_name(identity.name)
    ):
        errors.append("installed distribution name 与当前 pyproject.toml 不一致")

    editable_root, editable_error = _editable_checkout_root(distribution)
    if editable_error is not None:
        errors.append(editable_error)
    elif editable_root != expected_root:
        errors.append("installed distribution 的 editable origin 不是当前 checkout")

    if distribution.version != identity.version:
        errors.append(
            "installed distribution version 与当前 pyproject.toml 不一致",
        )

    actual_console_scripts = tuple(
        sorted(
            (entry.name, entry.value)
            for entry in distribution.entry_points
            if entry.group == "console_scripts"
        ),
    )
    if actual_console_scripts != identity.console_scripts:
        errors.append(
            "installed distribution console entry points 与当前 "
            "pyproject.toml 不一致",
        )

    return tuple(errors)


def current_checkout_errors(root: Path = ROOT) -> tuple[str, ...]:
    """读取当前解释器的 active source 与 distribution 并校验。"""

    try:
        module_spec = importlib.util.find_spec(PACKAGE_NAME)
    except ImportError as exc:
        return (f"无法解析 {PACKAGE_NAME} source: {exc}",)
    if module_spec is None or not isinstance(module_spec.origin, str):
        return (f"{PACKAGE_NAME} source 不是普通文件路径",)
    try:
        distribution = metadata.distribution(PACKAGE_NAME)
    except metadata.PackageNotFoundError:
        return (f"当前 Python 未安装 {PACKAGE_NAME} distribution",)

    try:
        return checkout_identity_errors(root, Path(module_spec.origin), distribution)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        return (f"无法校验当前 checkout 的发行身份: {exc}",)


def main() -> int:
    """执行门禁；失败时给出同一解释器的精确修复命令。"""

    errors = current_checkout_errors()
    if not errors:
        print("Python source and distribution metadata belong to current checkout")
        return 0

    print("Python checkout identity check failed:", file=sys.stderr)
    for error in errors:
        print(f"- {error}", file=sys.stderr)
    install_command = shlex.join(
        [sys.executable, "-m", "pip", "install", "-e", str(ROOT)],
    )
    print(
        f"请在质量脚本选中的同一 Python 环境重新安装：{install_command}",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
