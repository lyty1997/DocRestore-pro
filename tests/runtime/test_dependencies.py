# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""base Python、stdlib 投影与 ELF dependencies 的 fail-closed 回归。"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import subprocess

import pytest

from docrestore.runtime import dependencies as dependencies_module
from docrestore.runtime.dependencies import (
    GUEST_PYTHON_BASE_EXECUTABLE,
    GUEST_PYTHON_EXECUTABLE,
    ProjectedTreeDigest,
    RuntimeDependencies,
    RuntimeDependenciesError,
    RuntimeDistributionBoundary,
    RuntimeFrontendDependencies,
    RuntimeSystemDependencies,
    RuntimeWheelDependency,
    build_python_dependencies,
    compute_python_stdlib_tree_digest,
    load_runtime_dependencies,
    normalise_control_pyvenv,
    verify_runtime_dependencies,
)


def _write_raw_pyvenv(path: Path, *, home: str = "/usr/bin") -> None:
    path.write_text(
        f"home = {home}\n"
        "include-system-site-packages = false\n"
        "version = 3.12.3\n"
        f"executable = {GUEST_PYTHON_EXECUTABLE}\n"
        f"command = {GUEST_PYTHON_EXECUTABLE} -m venv --copies {path.parent}\n",
        encoding="utf-8",
    )


def _synthetic_stdlib(tmp_path: Path) -> tuple[Path, Path, Path]:
    guest_root = tmp_path / "guest"
    stdlib = guest_root / "usr/lib/python3.12"
    package = stdlib / "package"
    package.mkdir(parents=True)
    module = package / "module.py"
    module.write_text("VALUE = 1\n", encoding="utf-8")
    executable = package / "runner"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o755)
    bytecode = package / "__pycache__/module.cpython-312.pyc"
    bytecode.parent.mkdir()
    bytecode.write_bytes(b"ignored-bytecode")
    top_level_test = stdlib / "test/test_ignored.py"
    top_level_test.parent.mkdir()
    top_level_test.write_text("IGNORED = True\n", encoding="utf-8")
    contest = stdlib / "contest/kept.py"
    contest.parent.mkdir()
    contest.write_text("KEPT = True\n", encoding="utf-8")
    terminal = guest_root / "etc/python3.12/sitecustomize.py"
    terminal.parent.mkdir(parents=True)
    terminal.write_text("SITE = 1\n", encoding="utf-8")
    (stdlib / "sitecustomize.py").symlink_to(
        "/etc/python3.12/sitecustomize.py",
    )
    return guest_root, stdlib, terminal


def test_normalises_only_exact_fixed_python_pyvenv(tmp_path: Path) -> None:
    """只移除随机 command；固定 guest 路径和 patch metadata 均保留。"""
    pyvenv = tmp_path / "control/pyvenv.cfg"
    pyvenv.parent.mkdir()
    _write_raw_pyvenv(pyvenv)

    version = normalise_control_pyvenv(pyvenv)

    assert version == "3.12.3"
    assert pyvenv.read_text(encoding="utf-8") == (
        "home = /usr/bin\n"
        "include-system-site-packages = false\n"
        "version = 3.12.3\n"
        "executable = /usr/bin/python3.12\n"
    )


@pytest.mark.parametrize("home", ["/opt/conda/bin", "/usr/local/bin"])
def test_rejects_non_rootfs_pyvenv(tmp_path: Path, home: str) -> None:
    """Conda、HOME 和 /usr/local venv 不得伪装成 production control。"""
    pyvenv = tmp_path / "control/pyvenv.cfg"
    pyvenv.parent.mkdir()
    _write_raw_pyvenv(pyvenv, home=home)

    with pytest.raises(RuntimeDependenciesError, match="固定 rootfs Python"):
        normalise_control_pyvenv(pyvenv)


def test_stdlib_projection_excludes_only_declared_ephemera(tmp_path: Path) -> None:
    """投影忽略 bytecode/顶层 test，但绑定普通文件、mode 与 symlink 终端。"""
    guest_root, stdlib, terminal = _synthetic_stdlib(tmp_path)

    def digest() -> ProjectedTreeDigest:
        return compute_python_stdlib_tree_digest(
            stdlib,
            guest_root=guest_root,
            guest_stdlib=PurePosixPath("/usr/lib/python3.12"),
        )

    baseline = compute_python_stdlib_tree_digest(
        stdlib,
        guest_root=guest_root,
        guest_stdlib=PurePosixPath("/usr/lib/python3.12"),
    )

    (stdlib / "package/__pycache__/module.cpython-312.pyc").write_bytes(
        b"changed ignored bytecode",
    )
    (stdlib / "test/test_ignored.py").write_text(
        "CHANGED = True\n",
        encoding="utf-8",
    )
    ignored_changed = digest()
    assert ignored_changed == baseline

    terminal.write_text("SITE = 2\n", encoding="utf-8")
    terminal_changed = digest()
    assert terminal_changed.digest != baseline.digest
    terminal.write_text("SITE = 1\n", encoding="utf-8")
    module = stdlib / "package/module.py"
    module.chmod(0o755)
    mode_changed = digest()
    assert mode_changed.digest != baseline.digest
    assert baseline.entry_count == 7


def test_stdlib_projection_rejects_broken_link(tmp_path: Path) -> None:
    """被投影 symlink 的断链不能被摘要静默跳过。"""
    guest_root, stdlib, terminal = _synthetic_stdlib(tmp_path)
    terminal.unlink()

    with pytest.raises(RuntimeDependenciesError, match="不存在"):
        compute_python_stdlib_tree_digest(
            stdlib,
            guest_root=guest_root,
            guest_stdlib=PurePosixPath("/usr/lib/python3.12"),
        )


def test_system_control_contract_records_probe_stdlib_and_elf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当前 builder guest 的真实 venv 必须闭合 base Python 与 ELF 契约。"""
    prefix = tmp_path / "prefix"
    control = prefix / "runtime/control"
    subprocess.run(  # noqa: S603
        [GUEST_PYTHON_EXECUTABLE, "-I", "-m", "venv", "--copies", str(control)],
        check=True,
        capture_output=True,
        text=True,
        env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
    )
    normalise_control_pyvenv(control / "pyvenv.cfg")
    probe = dependencies_module._probe_control_python(control / "bin/python")
    assert probe.base_executable == GUEST_PYTHON_BASE_EXECUTABLE
    contract = build_python_dependencies(
        control / "bin/python",
        wheels=(
            RuntimeWheelDependency(
                filename="docrestore-1.2.3-py3-none-any.whl",
                name="docrestore",
                version="1.2.3",
                sha256="0" * 64,
                requires_dist=(),
            ),
        ),
    )

    assert contract.guest_paths.executable == "/usr/bin/python3.12"
    assert contract.guest_paths.base_executable == "/usr/bin/python3"
    assert contract.runtime.version.startswith("3.12.")
    assert contract.runtime.cache_tag == "cpython-312"
    assert contract.executable.sha256
    assert contract.stdlib.entry_count > 0
    assert contract.elf.needed
    assert contract.elf.rpath == ()
    assert contract.elf.runpath == ()
    dependencies = RuntimeDependencies(
        schema_version=1,
        python=contract,
        frontend=RuntimeFrontendDependencies(
            version="1.2.3",
            lockfile_version=3,
            package_count=1,
            package_lock_sha256="1" * 64,
            node_runtime_required=False,
        ),
        system=RuntimeSystemDependencies(
            platform="linux",
            machine=contract.runtime.machine,
            soabi=contract.runtime.soabi,
            external_gpu_driver="deployment-managed",
        ),
        distribution=RuntimeDistributionBoundary(
            channel="internal-staging",
            c0_approved=False,
        ),
    )
    dependencies_path = prefix / "share/docrestore/runtime-dependencies.json"
    dependencies_path.parent.mkdir(parents=True)
    dependencies_path.write_text(
        dependencies.model_dump_json(),
        encoding="utf-8",
    )
    monkeypatch.setattr(dependencies_module, "_READELF", tmp_path / "missing")
    monkeypatch.setattr(dependencies_module, "_LDD", tmp_path / "missing")

    assert verify_runtime_dependencies(prefix) == dependencies


def test_dependencies_loader_rejects_duplicate_keys(tmp_path: Path) -> None:
    """JSON duplicate key 不能由后一个值覆盖。"""
    path = tmp_path / "runtime-dependencies.json"
    path.write_text(
        '{"schema_version":1,"schema_version":1}\n',
        encoding="utf-8",
    )

    with pytest.raises(RuntimeDependenciesError, match="重复字段"):
        load_runtime_dependencies(path)


def test_dependencies_loader_rejects_unknown_schema(tmp_path: Path) -> None:
    """未知字段/版本严格失败，不做猜测式兼容。"""
    path = tmp_path / "runtime-dependencies.json"
    path.write_text(
        json.dumps({"schema_version": 2}),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeDependenciesError, match="不符合 schema"):
        load_runtime_dependencies(path)
