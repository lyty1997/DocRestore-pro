# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""当前 checkout 的 Python source/distribution 联合身份门禁测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
from importlib import metadata
from pathlib import Path
from types import ModuleType

import pytest


def _load_checker() -> ModuleType:
    module_path = (
        Path(__file__).resolve().parents[2]
        / "scripts"
        / "check_python_checkout.py"
    )
    spec = importlib.util.spec_from_file_location(
        "docrestore_test_check_python_checkout",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 check_python_checkout.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_project(root: Path) -> Path:
    (root / "pyproject.toml").write_text(
        """\
[project]
name = "docrestore"
version = "1.0.0"

[project.scripts]
runtime-host = "docrestore.runtime.host:main"
""",
        encoding="utf-8",
    )
    module_file = root / "backend/docrestore/__init__.py"
    module_file.parent.mkdir(parents=True)
    module_file.write_text("", encoding="utf-8")
    return module_file


def _write_distribution(
    root: Path,
    checkout: Path,
    *,
    name: str = "docrestore",
    version: str = "1.0.0",
    editable: bool = True,
    include_direct_url: bool = True,
    entry_point: str | None = "docrestore.runtime.host:main",
) -> metadata.Distribution:
    dist_info = root / f"docrestore-{version}.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        encoding="utf-8",
    )
    if include_direct_url:
        (dist_info / "direct_url.json").write_text(
            json.dumps(
                {
                    "dir_info": {"editable": editable},
                    "url": checkout.resolve().as_uri(),
                },
            ),
            encoding="utf-8",
        )
    if entry_point is not None:
        (dist_info / "entry_points.txt").write_text(
            f"[console_scripts]\nruntime-host = {entry_point}\n",
            encoding="utf-8",
        )
    return metadata.Distribution.at(dist_info)


def test_accepts_source_metadata_version_and_entry_points_from_same_checkout(
    tmp_path: Path,
) -> None:
    checker = _load_checker()
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    module_file = _write_project(checkout)
    distribution = _write_distribution(tmp_path / "site", checkout)

    assert checker.checkout_identity_errors(
        checkout,
        module_file,
        distribution,
    ) == ()


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ("module", "module 未从当前 checkout"),
        ("distribution-name", "distribution name 与当前 pyproject.toml 不一致"),
        ("origin", "editable origin 不是当前 checkout"),
        ("non-editable", "必须以 editable 方式安装当前 checkout"),
        ("direct-url-missing", "缺少 PEP 610 direct_url.json"),
        ("version", "version 与当前 pyproject.toml 不一致"),
        ("entry-point-missing", "console entry points 与当前 pyproject.toml 不一致"),
        ("entry-point-stale", "console entry points 与当前 pyproject.toml 不一致"),
    ],
)
def test_rejects_each_independent_checkout_identity_drift(
    tmp_path: Path,
    mutation: str,
    expected: str,
) -> None:
    checker = _load_checker()
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    module_file = _write_project(checkout)
    distribution_root = tmp_path / "site"

    if mutation == "module":
        foreign_module = tmp_path / "foreign/docrestore/__init__.py"
        foreign_module.parent.mkdir(parents=True)
        foreign_module.write_text("", encoding="utf-8")
        module_file = foreign_module
    distribution_checkout = checkout
    if mutation == "origin":
        distribution_checkout = tmp_path / "other-checkout"
        distribution_checkout.mkdir()
    version = "0.9.0" if mutation == "version" else "1.0.0"
    entry_point: str | None = "docrestore.runtime.host:main"
    if mutation == "entry-point-missing":
        entry_point = None
    elif mutation == "entry-point-stale":
        entry_point = "docrestore.runtime.old_host:main"
    distribution = _write_distribution(
        distribution_root,
        distribution_checkout,
        name="other-project" if mutation == "distribution-name" else "docrestore",
        version=version,
        editable=mutation != "non-editable",
        include_direct_url=mutation != "direct-url-missing",
        entry_point=entry_point,
    )

    errors = checker.checkout_identity_errors(
        checkout,
        module_file,
        distribution,
    )

    assert sum(expected in error for error in errors) == 1
