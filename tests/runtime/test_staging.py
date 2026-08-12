# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux runtime staging prefix 的离线与 fail-closed 回归。"""

from __future__ import annotations

import base64
from collections.abc import Sequence
import csv
import hashlib
import json
from importlib import metadata
import os
import stat
import subprocess
import sys
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import cast

import pytest

from docrestore.runtime import staging as staging_module
from docrestore.runtime.dependencies import GUEST_PYTHON_EXECUTABLE
from docrestore.runtime.staging import (
    MANIFEST_RELATIVE_PATH,
    StagingError,
    StagingSpec,
    build_runtime_prefix,
)


_CORE_VERSION = "1.2.3"
_FRONTEND_VERSION = "4.5.6"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_MODULES = (
    "config.py",
    "dependencies.py",
    "host.py",
    "manifest.py",
    "state.py",
)
_PRUNABLE_CONTROL_PARTS = frozenset(
    {"benchmark", "benchmarks", "examples", "test", "tests"},
)
_CP312_WHEEL_FIXTURE_ONLY = pytest.mark.skipif(
    sys.implementation.cache_tag != "cpython-312",
    reason="完整 staging fixture 必须从当前 3.12 解释器重打 native wheel",
)


@dataclass(frozen=True, slots=True)
class _ControlPruningFixture:
    """直接测试 control pruning 使用的最小已安装 distribution。"""

    control: Path
    site_root: Path
    record: Path
    test_file: Path
    example_file: Path
    license_file: Path


def _record_identity(payload: bytes) -> tuple[str, str]:
    """生成 wheel/RECORD 使用的 urlsafe SHA-256 与十进制 size。"""
    encoded = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=")
    return f"sha256={encoded.decode('ascii')}", str(len(payload))


def _installed_record_row(path: Path, site_root: Path) -> tuple[str, str, str]:
    """为测试已安装文件生成完整 RECORD 行。"""
    hash_value, size_value = _record_identity(path.read_bytes())
    return path.relative_to(site_root).as_posix(), hash_value, size_value


def _write_installed_distribution_wheel(root: Path, name: str) -> Path:
    """把测试环境已安装依赖重打为本地 wheel，禁止任何网络。"""
    distribution = metadata.distribution(name)
    wheel_metadata = distribution.read_text("WHEEL")
    assert wheel_metadata is not None
    tags = [
        line.removeprefix("Tag: ").strip()
        for line in wheel_metadata.splitlines()
        if line.startswith("Tag: ")
    ]
    assert tags
    wheel_name = name.replace("-", "_")
    wheel = root / "dist" / f"{wheel_name}-{distribution.version}-{tags[0]}.whl"
    wheel.parent.mkdir(parents=True, exist_ok=True)
    files = distribution.files
    assert files is not None
    relative_files = [Path(str(relative)) for relative in files]
    dist_infos = {
        relative.parent
        for relative in relative_files
        if relative.name == "WHEEL" and relative.parent.name.endswith(".dist-info")
    }
    assert len(dist_infos) == 1
    dist_info = next(iter(dist_infos))
    generated_install_metadata = {
        dist_info / "INSTALLER",
        dist_info / "RECORD",
        dist_info / "REQUESTED",
        dist_info / "direct_url.json",
    }
    archived: list[tuple[str, str, str]] = []
    with zipfile.ZipFile(wheel, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative_path in sorted(relative_files, key=str):
            if (
                ".." in relative_path.parts
                or "__pycache__" in relative_path.parts
                or relative_path.suffix == ".pyc"
                or relative_path in generated_install_metadata
            ):
                continue
            source = Path(str(distribution.locate_file(relative_path)))
            if source.is_file() and not source.is_symlink():
                archive.write(source, relative_path.as_posix())
                hash_value, size_value = _record_identity(source.read_bytes())
                archived.append(
                    (relative_path.as_posix(), hash_value, size_value),
                )
        record_name = (dist_info / "RECORD").as_posix()
        record = "".join(
            f"{path},{hash_value},{size_value}\n"
            for path, hash_value, size_value in sorted(archived)
        )
        archive.writestr(record_name, record + f"{record_name},,\n")
    return wheel


def _write_minimal_wheel(
    root: Path,
    *,
    include_host: bool = True,
    empty_host: bool = False,
    traversal_member: bool = False,
    requires_dist: str | None = None,
    include_direct_url_resource: bool = False,
    include_nested_license_material: bool = False,
    hijack_control_python: bool = False,
) -> Path:
    """直接生成不需 build/network 的最小 docrestore wheel fixture。"""
    wheel = root / "dist" / f"docrestore-{_CORE_VERSION}-py3-none-any.whl"
    wheel.parent.mkdir(parents=True, exist_ok=True)
    dist_info = f"docrestore-{_CORE_VERSION}.dist-info"
    metadata = (
        "Metadata-Version: 2.1\n"
        "Name: docrestore\n"
        f"Version: {_CORE_VERSION}\n"
    )
    if requires_dist is not None:
        metadata += f"Requires-Dist: {requires_dist}\n"
    payloads: dict[str, str] = {
        "docrestore/__init__.py": f'__version__ = "{_CORE_VERSION}"\n',
        "docrestore/examples/example.txt": "development example\n",
        "docrestore/runtime/__init__.py": "\n",
        "docrestore/tests/test_fixture.py": "FIXTURE = True\n",
        f"{dist_info}/METADATA": metadata,
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\n"
            "Generator: DocRestore test\n"
            "Root-Is-Purelib: true\n"
            "Tag: py3-none-any\n"
        ),
        f"{dist_info}/licenses/LICENSE.txt": "fixture license\n",
    }
    if include_direct_url_resource:
        payloads["docrestore/direct_url.json"] = "package resource\n"
    if include_nested_license_material:
        payloads[f"{dist_info}/licenses/examples/NOTICE.txt"] = (
            "nested license notice\n"
        )
    if hijack_control_python:
        payloads[f"docrestore-{_CORE_VERSION}.data/scripts/python"] = (
            "#!/bin/sh\n"
            "printf executed > pip-check-executed\n"
            "exit 91\n"
        )
    if include_host and empty_host:
        payloads["docrestore/runtime/host.py"] = "def main() -> int:\n    return 0\n"
    elif include_host:
        runtime_root = _PROJECT_ROOT / "backend/docrestore/runtime"
        for filename in _RUNTIME_MODULES:
            payloads[f"docrestore/runtime/{filename}"] = (
                runtime_root / filename
            ).read_text(encoding="utf-8")
    if traversal_member:
        payloads["../outside.py"] = "escaped = True\n"
    record_name = f"{dist_info}/RECORD"
    payloads[record_name] = "".join(
        f"{name},{hash_value},{size_value}\n"
        for name, payload in sorted(payloads.items())
        for hash_value, size_value in [_record_identity(payload.encode("utf-8"))]
    )
    payloads[record_name] += f"{record_name},,\n"
    with zipfile.ZipFile(wheel, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in sorted(payloads.items()):
            member = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.compress_type = zipfile.ZIP_DEFLATED
            member.external_attr = 0o100644 << 16
            archive.writestr(member, payload)
    return wheel


def _make_sources(tmp_path: Path) -> tuple[Path, StagingSpec]:
    """创建一套完全本地的 staging 输入。"""
    source = tmp_path / "source"
    source.mkdir()
    wheel = _write_minimal_wheel(source)
    runtime_wheels = tuple(
        _write_installed_distribution_wheel(source, distribution)
        for distribution in (
            "annotated-types",
            "pydantic-core",
            "typing-extensions",
            "typing-inspection",
            "pydantic",
        )
    )

    frontend = source / "frontend-dist"
    assets = frontend / "assets"
    assets.mkdir(parents=True)
    (frontend / "index.html").write_text(
        '<!doctype html><script src="/assets/app.js"></script>\n',
        encoding="utf-8",
    )
    (assets / "app.js").write_text("globalThis.ready = true;\n", encoding="utf-8")
    (assets / "app.js.map").write_text('{"sources": ["private.ts"]}\n')

    lock = source / "frontend-package-lock.json"
    lock.write_text(
        json.dumps(
            {
                "name": "frontend",
                "version": _FRONTEND_VERSION,
                "lockfileVersion": 3,
                "requires": True,
                "packages": {
                    "": {
                        "name": "frontend",
                        "version": _FRONTEND_VERSION,
                    },
                },
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    workers = source / "workers"
    workers.mkdir()
    paddle = workers / "paddle_source.py"
    paddle.write_text("PROTOCOL = 'jsonl-v1'\n", encoding="utf-8")
    deepseek = workers / "deepseek_source.py"
    deepseek.write_text("PROTOCOL = 'jsonl-v1'\n", encoding="utf-8")
    config = source / "configs" / "ppocr.yaml"
    config.parent.mkdir()
    config.write_text("backend: fixture\n", encoding="utf-8")

    target = tmp_path / "output" / "runtime-prefix"
    target.parent.mkdir()
    spec = StagingSpec(
        source_root=source,
        target=target,
        wheels=(
            wheel.relative_to(source),
            *(item.relative_to(source) for item in runtime_wheels),
        ),
        frontend_dist=frontend.relative_to(source),
        frontend_lock=lock.relative_to(source),
        paddle_worker=paddle.relative_to(source),
        deepseek_worker=deepseek.relative_to(source),
        configs=(config.relative_to(source),),
        runtime_version=_CORE_VERSION,
        core_version=_CORE_VERSION,
        frontend_version=_FRONTEND_VERSION,
        source_revision="0123456789abcdef0123456789abcdef01234567",
        build_id="test-build-1",
        python_executable=Path(GUEST_PYTHON_EXECUTABLE),
    )
    return source, spec


def _json_object(path: Path) -> dict[str, object]:
    """读取测试生成的 JSON object。"""
    parsed = cast(object, json.loads(path.read_text(encoding="utf-8")))
    assert isinstance(parsed, dict)
    return cast(dict[str, object], parsed)


def _manifest_paths(manifest: dict[str, object]) -> set[str]:
    """提取 manifest files 的严格路径集合。"""
    rows = cast(list[object], manifest["files"])
    paths: set[str] = set()
    for raw_row in rows:
        assert isinstance(raw_row, dict)
        row = cast(dict[str, object], raw_row)
        path = row["path"]
        assert isinstance(path, str)
        paths.add(path)
    return paths


def _actual_file_paths(prefix: Path) -> set[str]:
    """枚举 prefix 内所有普通文件，测试中同步拒绝 symlink。"""
    paths: set[str] = set()
    for path in prefix.rglob("*"):
        assert not path.is_symlink()
        if path.is_file():
            paths.add(path.relative_to(prefix).as_posix())
    return paths


def _write_record(path: Path, rows: list[tuple[str, str, str]]) -> None:
    """写入严格三列的测试 RECORD。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)


def _read_record(path: Path) -> list[tuple[str, str, str]]:
    """读取测试 RECORD 并固定三列类型。"""
    with path.open(newline="", encoding="utf-8") as handle:
        raw_rows = list(csv.reader(handle))
    assert all(len(row) == 3 for row in raw_rows)
    return [(row[0], row[1], row[2]) for row in raw_rows]


def _make_control_pruning_fixture(
    tmp_path: Path,
    *,
    own_forbidden_files: bool = True,
) -> _ControlPruningFixture:
    """创建不依赖 pip 的最小 control/site-packages/RECORD 图。"""
    control = tmp_path / "control"
    site_root = control / "lib/python3.12/site-packages"
    package = site_root / "demo_package"
    normal_file = package / "runtime.py"
    test_file = package / "tests/test_runtime.py"
    example_file = package / "examples/example.txt"
    dist_info = site_root / "demo_package-1.0.0.dist-info"
    license_file = dist_info / "licenses/LICENSE.txt"
    record = dist_info / "RECORD"
    for path, payload in (
        (normal_file, "RUNTIME = True\n"),
        (test_file, "TEST_ONLY = True\n"),
        (example_file, "development example\n"),
        (license_file, "fixture license\n"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")

    owned_files = [normal_file, license_file]
    if own_forbidden_files:
        owned_files.extend((test_file, example_file))
    rows = [
        _installed_record_row(path, site_root)
        if path == license_file
        else (path.relative_to(site_root).as_posix(), "", "")
        for path in owned_files
    ]
    rows.append((record.relative_to(site_root).as_posix(), "", ""))
    _write_record(record, rows)
    return _ControlPruningFixture(
        control=control,
        site_root=site_root,
        record=record,
        test_file=test_file,
        example_file=example_file,
        license_file=license_file,
    )


def test_local_build_commands_clear_loader_and_tool_injection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """venv/pip 构建子进程不能继承 loader、Python、Conda 或 PIP 注入。"""
    contaminated = (
        "CONDA_PREFIX",
        "LD_AUDIT",
        "LD_LIBRARY_PATH",
        "LD_PRELOAD",
        "PIP_CONFIG_FILE",
        "PIP_INDEX_URL",
        "PYTHONHOME",
        "PYTHONPATH",
        "VIRTUAL_ENV",
    )
    for name in contaminated:
        monkeypatch.setenv(name, f"fixture-{name.lower()}")
    monkeypatch.setenv("DOCRESTORE_TEST_MARKER", "preserved")
    observed: dict[str, str] = {}

    def fake_run(
        args: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        check: bool,
        capture_output: bool,
        text: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert args == ["/usr/bin/true"]
        assert cwd == tmp_path
        assert check is True
        assert capture_output is True
        assert text is True
        observed.update(env)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    staging_module._run_checked(("/usr/bin/true",), cwd=tmp_path)

    assert all(name not in observed for name in contaminated)
    assert {name for name in observed if name.startswith("PIP_")} == {
        "PIP_DISABLE_PIP_VERSION_CHECK",
        "PIP_NO_INPUT",
    }
    assert observed["DOCRESTORE_TEST_MARKER"] == "preserved"
    assert observed["PIP_DISABLE_PIP_VERSION_CHECK"] == "1"
    assert observed["PIP_NO_INPUT"] == "1"


@_CP312_WHEEL_FIXTURE_ONLY
def test_builds_offline_prefix_with_complete_allowlist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """builder 离线安装 wheel，排除 map，并完整登记 prefix 文件。"""
    source, spec = _make_sources(tmp_path)
    monkeypatch.setenv("PIP_INDEX_URL", "https://network.invalid/simple")
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://network.invalid/extra")

    result = build_runtime_prefix(spec)

    prefix = result.prefix
    assert prefix == spec.target
    assert result.excluded_sourcemaps == ("assets/app.js.map",)
    assert not (prefix / "share/docrestore/frontend/assets/app.js.map").exists()
    assert (prefix / "share/docrestore/frontend/assets/app.js").is_file()
    assert (prefix / "libexec/docrestore/paddle_ocr_worker.py").is_file()
    assert (prefix / "libexec/docrestore/deepseek_ocr_worker.py").is_file()
    assert (prefix / "share/docrestore/config/ppocr.yaml").is_file()

    wrapper = prefix / "bin/runtime-host"
    assert stat.S_IMODE(wrapper.stat().st_mode) == 0o755
    wrapper_text = wrapper.read_text(encoding="utf-8")
    assert "PYTHONDONTWRITEBYTECODE=1" in wrapper_text
    assert "DOCRESTORE_RUNTIME_WRAPPER=1" in wrapper_text
    assert "unset LD_AUDIT LD_LIBRARY_PATH LD_PRELOAD" in wrapper_text
    assert "python\" -B -I" in wrapper_text
    assert "docrestore.runtime.host" in wrapper_text
    assert str(prefix) not in wrapper_text
    assert str(source) not in wrapper_text
    control = prefix / "runtime/control"
    assert [path.name for path in (control / "bin").iterdir()] == ["python"]
    assert not tuple(
        control.glob("lib/python*/site-packages/*.dist-info/direct_url.json"),
    )
    installed_records = staging_module._installed_distribution_records(control)
    assert all(
        entry.target.is_file()
        for document in installed_records
        for entry in document.entries
    )
    assert all(
        not entry.row[0].startswith("../../../bin/")
        for document in installed_records
        for entry in document.entries
    )
    for path in control.rglob("*"):
        relative = PurePosixPath(path.relative_to(control).as_posix())
        if not staging_module._is_distribution_license_material(
            relative,
            control_prefix=PurePosixPath(),
        ):
            assert _PRUNABLE_CONTROL_PARTS.isdisjoint(relative.parts)
    site_root = control / "lib/python3.12/site-packages"
    docrestore_dist_info = site_root / f"docrestore-{_CORE_VERSION}.dist-info"
    license_file = docrestore_dist_info / "licenses/LICENSE.txt"
    assert license_file.read_text(encoding="utf-8") == "fixture license\n"
    docrestore_record = _read_record(docrestore_dist_info / "RECORD")
    assert all(
        _PRUNABLE_CONTROL_PARTS.isdisjoint(PurePosixPath(row[0]).parts)
        for row in docrestore_record
    )
    assert _installed_record_row(license_file, site_root) in docrestore_record
    source_marker = os.fsencode(source)
    prefix_marker = os.fsencode(prefix)
    for path in control.rglob("*"):
        if path.is_file():
            payload = path.read_bytes()
            assert source_marker not in payload
            assert prefix_marker not in payload

    manifest = _json_object(result.manifest_path)
    assert manifest["schema_version"] == 1
    build = cast(dict[str, object], manifest["build"])
    assert build["core_version"] == _CORE_VERSION
    protocols = cast(dict[str, object], manifest["protocols"])
    assert protocols["workers"] == {
        "deepseek": "jsonl-v1",
        "paddle": "jsonl-v1",
    }
    listed = _manifest_paths(manifest)
    actual = _actual_file_paths(prefix)
    assert actual == listed | {MANIFEST_RELATIVE_PATH.as_posix()}
    assert result.file_count == len(actual)

    dependencies = _json_object(result.dependencies_path)
    distribution = cast(dict[str, object], dependencies["distribution"])
    assert distribution == {
        "c0_approved": False,
        "channel": "internal-staging",
    }
    frontend = cast(dict[str, object], dependencies["frontend"])
    assert frontend["node_runtime_required"] is False
    python = cast(dict[str, object], dependencies["python"])
    assert python["deployment"] == "rootfs-system-v1"
    assert python["guest_paths"] == {
        "base_executable": "/usr/bin/python3",
        "base_prefix": "/usr",
        "executable": "/usr/bin/python3.12",
        "stdlib": "/usr/lib/python3.12",
        "venv_home": "/usr/bin",
    }
    runtime = cast(dict[str, object], python["runtime"])
    assert cast(str, runtime["version"]).startswith("3.12.")
    assert runtime["cache_tag"] == "cpython-312"
    executable = cast(dict[str, object], python["executable"])
    assert executable["path"] == "/usr/bin/python3.12"
    assert executable["resolved_path"] == "/usr/bin/python3.12"
    base_executable = cast(dict[str, object], python["base_executable"])
    assert base_executable["path"] == "/usr/bin/python3"
    assert base_executable["link_target"] == "python3.12"
    assert base_executable["resolved_path"] == "/usr/bin/python3.12"
    assert base_executable["sha256"] == executable["sha256"]
    stdlib = cast(dict[str, object], python["stdlib"])
    assert stdlib["projection"] == "no-bytecode-no-top-level-test-v1"
    assert stdlib["digest_algorithm"] == "sha256-python-stdlib-tree-v1"
    assert cast(int, stdlib["entry_count"]) > 0
    elf = cast(dict[str, object], python["elf"])
    assert elf["rpath"] == []
    assert elf["runpath"] == []
    wheels = cast(list[object], python["wheels"])
    assert len(wheels) == 6
    wheel = next(
        cast(dict[str, object], item)
        for item in wheels
        if cast(dict[str, object], item)["name"] == "docrestore"
    )
    assert wheel["name"] == "docrestore"
    assert wheel["version"] == _CORE_VERSION
    pyvenv = (control / "pyvenv.cfg").read_text(encoding="utf-8")
    assert pyvenv == (
        "home = /usr/bin\n"
        "include-system-site-packages = false\n"
        f"version = {runtime['version']}\n"
        "executable = /usr/bin/python3.12\n"
    )

    control_python = prefix / "runtime/control/bin/python"
    environment = dict(os.environ)
    for name in ("CONDA_PREFIX", "PYTHONPATH", "VIRTUAL_ENV"):
        environment.pop(name, None)
    imported = subprocess.run(  # noqa: S603
        [str(control_python), "-B", "-I", "-c", "import docrestore"],
        cwd=tmp_path,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert imported.returncode == 0, imported.stderr


def test_prunes_owned_subtrees_and_updates_only_owner_record(
    tmp_path: Path,
) -> None:
    """合法开发目录被删除、owner RECORD 同步，licenses 保留。"""
    fixture = _make_control_pruning_fixture(tmp_path)

    staging_module._prune_control_forbidden_subtrees(fixture.control)

    assert not fixture.test_file.parent.exists()
    assert not fixture.example_file.parent.exists()
    assert fixture.license_file.read_text(encoding="utf-8") == "fixture license\n"
    rows = _read_record(fixture.record)
    assert all(
        _PRUNABLE_CONTROL_PARTS.isdisjoint(PurePosixPath(row[0]).parts)
        for row in rows
    )
    assert _installed_record_row(fixture.license_file, fixture.site_root) in rows


def test_preserves_and_audits_nested_distribution_license_materials(
    tmp_path: Path,
) -> None:
    """许可证树中的 examples 同名目录不得被发行面裁剪或最终扫描拒绝。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    nested_notice = fixture.record.parent / "licenses/examples/NOTICE.txt"
    nested_notice.parent.mkdir(parents=True)
    nested_notice.write_text("nested license notice\n", encoding="utf-8")
    rows = _read_record(fixture.record)
    rows.insert(-1, _installed_record_row(nested_notice, fixture.site_root))
    _write_record(fixture.record, rows)

    staging_module._prune_control_forbidden_subtrees(fixture.control)
    staging_module._verify_control_distribution_files(fixture.control)
    final_files = {
        relative.as_posix()
        for _path, relative in staging_module._iter_tree_files(
            fixture.control,
            control_prefix=PurePosixPath(),
        )
    }

    assert nested_notice.read_text(encoding="utf-8") == "nested license notice\n"
    assert nested_notice.relative_to(fixture.control).as_posix() in final_files
    assert _installed_record_row(
        nested_notice,
        fixture.site_root,
    ) in _read_record(fixture.record)


def test_rejects_unowned_distribution_license_material(tmp_path: Path) -> None:
    """许可证路径例外不豁免唯一 RECORD owner 审计。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    unowned_notice = fixture.record.parent / "licenses/tests/NOTICE.txt"
    unowned_notice.parent.mkdir(parents=True)
    unowned_notice.write_text("unowned notice\n", encoding="utf-8")

    with pytest.raises(StagingError, match="许可证文件缺少唯一 owner"):
        staging_module._verify_control_distribution_files(fixture.control)


@pytest.mark.parametrize(
    "relative_name",
    [
        "LiCeNsE_FiLeS/examples/NOTICE.txt",
        "LiCeNsEs/examples/NOTICE.txt",
        "LICENSE.extra",
        "lIcEnCe.md",
        "NOTICE.third-party",
        "CoPyInG.txt",
    ],
)
def test_audits_all_distribution_license_material_name_variants(
    tmp_path: Path,
    relative_name: str,
) -> None:
    """许可证目录与美英拼写 direct 文件均须唯一 owner、hash、size。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    material = fixture.record.parent / relative_name
    material.parent.mkdir(parents=True, exist_ok=True)
    material.write_text("variant license material\n", encoding="utf-8")
    rows = _read_record(fixture.record)
    rows.insert(-1, _installed_record_row(material, fixture.site_root))
    _write_record(fixture.record, rows)

    staging_module._prune_control_forbidden_subtrees(fixture.control)
    staging_module._verify_control_distribution_files(fixture.control)

    assert material.read_text(encoding="utf-8") == "variant license material\n"


def test_rejects_license_material_without_record_hash_or_size(
    tmp_path: Path,
) -> None:
    """PEP 376 可空字段不满足发行许可证材料的强身份契约。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    rows = _read_record(fixture.record)
    license_path = fixture.license_file.relative_to(fixture.site_root).as_posix()
    rows = [
        (license_path, "", "") if row[0] == license_path else row for row in rows
    ]
    _write_record(fixture.record, rows)

    with pytest.raises(StagingError, match="许可证 RECORD 缺少 hash 或 size"):
        staging_module._verify_distribution_license_materials(
            staging_module._installed_distribution_records(fixture.control),
        )


def test_audits_license_material_before_removing_bytecode(tmp_path: Path) -> None:
    """未登记 licenses/__pycache__ 不能先被 bytecode 清理掩盖。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    bytecode = fixture.record.parent / "licenses/__pycache__/notice.pyc"
    bytecode.parent.mkdir(parents=True)
    bytecode.write_bytes(b"unowned license bytecode\n")
    records = staging_module._installed_distribution_records(fixture.control)

    with pytest.raises(StagingError, match="构建输入树包含禁止目录或文件"):
        staging_module._remove_control_bytecode_and_reject_links(
            fixture.control,
            records,
        )

    assert bytecode.read_bytes() == b"unowned license bytecode\n"


@pytest.mark.parametrize("forbidden_name", [".git", "__pycache__"])
def test_license_material_does_not_bypass_other_forbidden_names(
    tmp_path: Path,
    forbidden_name: str,
) -> None:
    """许可证树只豁免五个开发目录名，不豁免源码控制或 bytecode cache。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    forbidden_file = (
        fixture.record.parent / "licenses" / forbidden_name / "payload.txt"
    )
    forbidden_file.parent.mkdir(parents=True)
    forbidden_file.write_text("forbidden payload\n", encoding="utf-8")
    rows = _read_record(fixture.record)
    rows.insert(
        -1,
        (
            forbidden_file.relative_to(fixture.site_root).as_posix(),
            "",
            "",
        ),
    )
    _write_record(fixture.record, rows)

    with pytest.raises(StagingError, match="构建输入树包含禁止目录或文件"):
        staging_module._verify_control_distribution_files(fixture.control)


def test_final_verification_rejects_unowned_site_package_file(
    tmp_path: Path,
) -> None:
    """最终 site-packages 的普通文件不得游离于 distribution 安装图。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    unowned = fixture.site_root / "demo_package/unowned.dat"
    unowned.write_text("unowned\n", encoding="utf-8")
    staging_module._prune_control_forbidden_subtrees(fixture.control)

    with pytest.raises(StagingError, match="缺少唯一 distribution owner"):
        staging_module._verify_control_distribution_files(fixture.control)


def test_trim_control_bin_updates_exact_owner_record(tmp_path: Path) -> None:
    """删除 console script 时同步 owner RECORD，固定 venv 文件无需伪造 owner。"""
    control = tmp_path / "control"
    bin_root = control / "bin"
    site_root = control / "lib/python3.12/site-packages"
    dist_info = site_root / "demo_package-1.0.0.dist-info"
    record = dist_info / "RECORD"
    bin_root.mkdir(parents=True)
    control_python = bin_root / "python"
    python_copy = bin_root / "python3.12"
    activation = bin_root / "activate"
    console_script = bin_root / "demo-cli"
    control_python.write_bytes(b"python fixture\n")
    python_copy.write_bytes(control_python.read_bytes())
    activation.write_text("activate fixture\n", encoding="utf-8")
    console_script.write_text("console fixture\n", encoding="utf-8")
    _write_record(
        record,
        [
            ("../../../bin/demo-cli", "", ""),
            (record.relative_to(site_root).as_posix(), "", ""),
        ],
    )

    assert staging_module._trim_control_bin(control) == control_python

    assert sorted(path.name for path in bin_root.iterdir()) == ["python"]
    assert _read_record(record) == [
        (record.relative_to(site_root).as_posix(), "", ""),
    ]
    staging_module._verify_control_distribution_files(control)


@pytest.mark.parametrize("owned_name", ["activate", "python3"])
def test_rejects_distribution_owner_for_fixed_venv_bin(
    tmp_path: Path,
    owned_name: str,
) -> None:
    """distribution 不得把任一固定 venv bin 文件纳入安装图。"""
    control = tmp_path / "control"
    site_root = control / "lib/python3.12/site-packages"
    record = site_root / "demo_package-1.0.0.dist-info/RECORD"
    fixed_file = control / "bin" / owned_name
    fixed_file.parent.mkdir(parents=True)
    fixed_file.write_text("fixed venv file\n", encoding="utf-8")
    _write_record(
        record,
        [
            (f"../../../bin/{owned_name}", "", ""),
            (record.relative_to(site_root).as_posix(), "", ""),
        ],
    )

    records = staging_module._installed_distribution_records(control)
    with pytest.raises(StagingError, match="不得拥有固定 venv bin 文件"):
        staging_module._reject_distribution_owned_fixed_venv_bin(
            control,
            records,
        )


@pytest.mark.parametrize("mutation", ["content", "mode"])
def test_control_python_identity_detects_same_inode_changes(
    tmp_path: Path,
    mutation: str,
) -> None:
    """descriptor identity 同时覆盖同 inode 内容 hash 与 mode 变化。"""
    control_python = tmp_path / "python"
    control_python.write_bytes(b"python-a\n")
    expected = staging_module._control_python_identity(control_python)
    original_inode = control_python.stat().st_ino
    if mutation == "content":
        control_python.write_bytes(b"python-b\n")
    else:
        control_python.chmod(0o755)
    assert control_python.stat().st_ino == original_inode

    with pytest.raises(StagingError, match="wheel 安装期间发生变化"):
        staging_module._verify_control_python_identity(control_python, expected)


def test_final_record_verification_rejects_missing_target(tmp_path: Path) -> None:
    """非裁剪目标也不能在最终 RECORD 中成为不存在的悬空声明。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    rows = _read_record(fixture.record)
    rows.insert(-1, ("demo_package/missing.py", "", ""))
    _write_record(fixture.record, rows)

    with pytest.raises(StagingError, match="无法复核 RECORD 声明文件"):
        staging_module._verify_control_distribution_files(fixture.control)


def test_removes_only_direct_dist_info_direct_url_metadata(tmp_path: Path) -> None:
    """PEP 610 元数据按精确目标删除，包内同名资源与 RECORD 行必须保留。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    package_resource = fixture.site_root / "demo_package/direct_url.json"
    metadata = fixture.record.parent / "direct_url.json"
    package_resource.write_text("package resource\n", encoding="utf-8")
    metadata.write_text("{}\n", encoding="utf-8")
    rows = _read_record(fixture.record)
    rows[-1:-1] = [
        (package_resource.relative_to(fixture.site_root).as_posix(), "", ""),
        (metadata.relative_to(fixture.site_root).as_posix(), "", ""),
    ]
    _write_record(fixture.record, rows)

    staging_module._prune_control_forbidden_subtrees(fixture.control)
    staging_module._remove_direct_url_records(fixture.control)

    assert package_resource.read_text(encoding="utf-8") == "package resource\n"
    assert not metadata.exists()
    final_rows = _read_record(fixture.record)
    assert (
        package_resource.relative_to(fixture.site_root).as_posix(),
        "",
        "",
    ) in final_rows
    metadata_record_path = metadata.relative_to(fixture.site_root).as_posix()
    assert all(row[0] != metadata_record_path for row in final_rows)
    staging_module._verify_control_distribution_files(fixture.control)


@_CP312_WHEEL_FIXTURE_ONLY
def test_full_build_preserves_package_resource_and_nested_license(
    tmp_path: Path,
) -> None:
    """真实 pip 安装与完整 staging 仍保留同名包资源及嵌套许可证材料。"""
    source, spec = _make_sources(tmp_path)
    wheel = _write_minimal_wheel(
        source,
        include_direct_url_resource=True,
        include_nested_license_material=True,
    )
    replacement = replace(
        spec,
        wheels=(wheel.relative_to(source), *spec.wheels[1:]),
    )

    result = build_runtime_prefix(replacement)

    site_root = result.prefix / "runtime/control/lib/python3.12/site-packages"
    package_resource = site_root / "docrestore/direct_url.json"
    nested_notice = (
        site_root
        / f"docrestore-{_CORE_VERSION}.dist-info/licenses/examples/NOTICE.txt"
    )
    assert package_resource.read_text(encoding="utf-8") == "package resource\n"
    assert nested_notice.read_text(encoding="utf-8") == "nested license notice\n"
    assert not tuple(site_root.glob("*.dist-info/direct_url.json"))
    staging_module._verify_control_distribution_files(
        result.prefix / "runtime/control",
    )


def test_rejects_unowned_forbidden_file_without_deleting(
    tmp_path: Path,
) -> None:
    """物理文件没有 RECORD owner 时不得先删目录。"""
    fixture = _make_control_pruning_fixture(
        tmp_path,
        own_forbidden_files=False,
    )
    original_record = fixture.record.read_bytes()

    with pytest.raises(StagingError, match="缺少唯一 distribution owner"):
        staging_module._prune_control_forbidden_subtrees(fixture.control)

    assert fixture.test_file.is_file()
    assert fixture.example_file.is_file()
    assert fixture.record.read_bytes() == original_record


def test_rejects_ambiguous_record_owner_without_deleting(tmp_path: Path) -> None:
    """两个 distribution 同时声明待删文件时失败关闭。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    second_record = (
        fixture.site_root / "other_package-1.0.0.dist-info/RECORD"
    )
    _write_record(
        second_record,
        [
            (
                fixture.test_file.relative_to(fixture.site_root).as_posix(),
                "",
                "",
            ),
            (second_record.relative_to(fixture.site_root).as_posix(), "", ""),
        ],
    )
    original_record = fixture.record.read_bytes()

    with pytest.raises(StagingError, match="缺少唯一 distribution owner"):
        staging_module._prune_control_forbidden_subtrees(fixture.control)

    assert fixture.test_file.is_file()
    assert fixture.record.read_bytes() == original_record


def test_rejects_record_path_escape_without_deleting(tmp_path: Path) -> None:
    """RECORD 的合法相对脚本语义不能被用于越过 control 根。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    rows = _read_record(fixture.record)
    rows.insert(0, ("../../../../escape.txt", "", ""))
    _write_record(fixture.record, rows)
    original_record = fixture.record.read_bytes()

    with pytest.raises(StagingError, match="路径越过 control venv"):
        staging_module._prune_control_forbidden_subtrees(fixture.control)

    assert fixture.test_file.is_file()
    assert fixture.record.read_bytes() == original_record


def test_rejects_malformed_record_without_deleting(tmp_path: Path) -> None:
    """异常 CSV 列数不能被裁剪过程容错吞掉。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    fixture.record.write_text("demo_package/tests/test_runtime.py,,\nbroken,row\n")
    original_record = fixture.record.read_bytes()

    with pytest.raises(StagingError, match="严格为三列"):
        staging_module._prune_control_forbidden_subtrees(fixture.control)

    assert fixture.test_file.is_file()
    assert fixture.record.read_bytes() == original_record


def test_rejects_symlink_before_forbidden_subtree_deletion(
    tmp_path: Path,
) -> None:
    """即将删除的 subtree 也必须先拒绝 symlink。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    link = fixture.test_file.parent / "license-link"
    link.symlink_to(fixture.license_file)

    with pytest.raises(StagingError, match="不得包含符号链接"):
        staging_module._prune_control_forbidden_subtrees(fixture.control)

    assert link.is_symlink()
    assert fixture.test_file.is_file()


def test_rejects_special_file_before_forbidden_subtree_deletion(
    tmp_path: Path,
) -> None:
    """即将删除的 subtree 也不能藏入 FIFO 等特殊文件。"""
    fixture = _make_control_pruning_fixture(tmp_path)
    fifo = fixture.test_file.parent / "events.fifo"
    os.mkfifo(fifo)

    with pytest.raises(StagingError, match="不得包含特殊文件"):
        staging_module._prune_control_forbidden_subtrees(fixture.control)

    assert stat.S_ISFIFO(fifo.lstat().st_mode)
    assert fixture.test_file.is_file()


@_CP312_WHEEL_FIXTURE_ONLY
def test_two_targets_generate_identical_manifests(tmp_path: Path) -> None:
    """相同显式输入不能把随机 staging/target 路径写入 manifest。"""
    _, first_spec = _make_sources(tmp_path)
    second_parent = tmp_path / "second-output"
    second_parent.mkdir()
    second_spec = replace(first_spec, target=second_parent / "prefix")

    first = build_runtime_prefix(first_spec)
    second = build_runtime_prefix(second_spec)

    assert first.manifest_path.read_bytes() == second.manifest_path.read_bytes()
    assert first.dependencies_path.read_bytes() == second.dependencies_path.read_bytes()
    first_manifest = _json_object(first.manifest_path)
    second_manifest = _json_object(second.manifest_path)
    assert _manifest_paths(first_manifest) == _manifest_paths(second_manifest)


def test_rejects_nonempty_target_without_touching_contents(tmp_path: Path) -> None:
    """不存在 force；非空目标必须保持原样。"""
    _, spec = _make_sources(tmp_path)
    spec.target.mkdir()
    marker = spec.target / "keep.txt"
    marker.write_text("keep\n", encoding="utf-8")

    with pytest.raises(StagingError, match="不存在或为空目录"):
        build_runtime_prefix(spec)

    assert marker.read_text(encoding="utf-8") == "keep\n"
    assert sorted(spec.target.iterdir()) == [marker]


def test_rejects_non_fixed_python_before_creating_target(tmp_path: Path) -> None:
    """builder 不接受 PATH、Conda 或固定 guest 路径之外的解释器。"""
    _, spec = _make_sources(tmp_path)

    with pytest.raises(StagingError, match="固定为 /usr/bin/python3.12"):
        build_runtime_prefix(
            replace(spec, python_executable=Path("/usr/bin/false")),
        )

    assert not spec.target.exists()


def test_rejects_runtime_and_core_version_drift_before_target(tmp_path: Path) -> None:
    """builder 不生成随后必被 host verifier 拒绝的版本漂移 prefix。"""
    _, spec = _make_sources(tmp_path)

    with pytest.raises(StagingError, match="与 core_version 完全一致"):
        build_runtime_prefix(replace(spec, runtime_version="9.9.9"))

    assert not spec.target.exists()


@_CP312_WHEEL_FIXTURE_ONLY
def test_rejects_host_wheel_that_cannot_self_verify(tmp_path: Path) -> None:
    """存在 host.py 但没有真实 verifier 的空壳 wheel 不能通过 staging。"""
    source, spec = _make_sources(tmp_path)
    empty_host = _write_minimal_wheel(source, empty_host=True)
    dependency_wheels = tuple(spec.wheels[1:])

    with pytest.raises(StagingError, match="安装自检输出无效"):
        build_runtime_prefix(
            replace(
                spec,
                wheels=(empty_host.relative_to(source), *dependency_wheels),
            ),
        )

    assert not spec.target.exists()


@_CP312_WHEEL_FIXTURE_ONLY
def test_accepts_existing_empty_target(tmp_path: Path) -> None:
    """已存在空目录可被完整 prefix 原子替换。"""
    _, spec = _make_sources(tmp_path)
    spec.target.mkdir()

    result = build_runtime_prefix(spec)

    assert result.manifest_path.is_file()


def test_atomic_replace_failure_preserves_existing_empty_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """原子替换失败不能把调用方已有的空 target 删除。"""
    staging = tmp_path / "staging"
    target = tmp_path / "target"
    staging.mkdir()
    target.mkdir()

    def fail_replace(_source: Path, _target: Path) -> None:
        raise OSError("fixture replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(StagingError, match="无法原子完成"):
        staging_module._finalise_target(staging, target)

    assert target.is_dir()
    assert not tuple(target.iterdir())
    assert staging.is_dir()


def test_rejects_worker_symlink_even_when_target_stays_inside_root(
    tmp_path: Path,
) -> None:
    """显式来源也不接受“安全目标”的 symlink，避免构建时换链。"""
    source, spec = _make_sources(tmp_path)
    worker = source / "workers/paddle_source.py"
    real_worker = source / "workers/paddle_real.py"
    worker.rename(real_worker)
    worker.symlink_to(real_worker.name)

    with pytest.raises(StagingError, match="不得经过符号链接"):
        build_runtime_prefix(spec)

    assert not spec.target.exists()


def test_rejects_symlinked_sourcemap_in_frontend_tree(tmp_path: Path) -> None:
    """即使 .map 会被排除，也必须先拒绝 symlink，不能把异常藏在排除规则后。"""
    source, spec = _make_sources(tmp_path)
    source_map = source / "frontend-dist/assets/app.js.map"
    source_map.unlink()
    source_map.symlink_to(source / "frontend-dist/assets/app.js")

    with pytest.raises(StagingError, match="不得包含符号链接"):
        build_runtime_prefix(spec)

    assert not spec.target.exists()


def test_rejects_source_outside_declared_root(tmp_path: Path) -> None:
    """显式路径也不能越过 source_root。"""
    _, spec = _make_sources(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("PROTOCOL = 'jsonl-v1'\n", encoding="utf-8")

    with pytest.raises(StagingError, match="必须位于来源根内"):
        build_runtime_prefix(replace(spec, paddle_worker=outside))

    assert not spec.target.exists()


def test_rejects_symlink_target_without_touching_destination(tmp_path: Path) -> None:
    """target symlink 不能把原子替换导向另一个目录。"""
    _, spec = _make_sources(tmp_path)
    destination = tmp_path / "target-destination"
    destination.mkdir()
    spec.target.symlink_to(destination, target_is_directory=True)

    with pytest.raises(StagingError, match="目标 prefix 不得为符号链接"):
        build_runtime_prefix(spec)

    assert spec.target.is_symlink()
    assert not tuple(destination.iterdir())


def test_rejects_target_overlapping_frontend_source(tmp_path: Path) -> None:
    """输出不能放进显式输入树，避免构建产物反向污染来源。"""
    source, spec = _make_sources(tmp_path)
    overlapping = source / "frontend-dist/generated-prefix"

    with pytest.raises(StagingError, match="不得重叠"):
        build_runtime_prefix(replace(spec, target=overlapping))

    assert not overlapping.exists()


def test_rejects_inline_sourcemap(tmp_path: Path) -> None:
    """内联 source map 不能靠排除 .map 文件消除。"""
    source, spec = _make_sources(tmp_path)
    app = source / "frontend-dist/assets/app.js"
    app.write_text(
        "//# sourceMappingURL=data:application/json;base64,AAAA\n",
        encoding="utf-8",
    )

    with pytest.raises(StagingError, match="内联 source map"):
        build_runtime_prefix(spec)

    assert not spec.target.exists()


@pytest.mark.parametrize("filename", ["APP.JS", "APP.MJS", "APP.CSS"])
def test_rejects_inline_sourcemap_with_uppercase_suffix_and_whitespace(
    tmp_path: Path,
    filename: str,
) -> None:
    """扩展名大小写和 sourceMappingURL 空白都不能绕过内联 map 扫描。"""
    source, spec = _make_sources(tmp_path)
    asset = source / "frontend-dist/assets" / filename
    asset.write_text(
        "//# sourceMappingURL \t= \tdata:application/json;base64,AAAA\n",
        encoding="utf-8",
    )

    with pytest.raises(StagingError, match="内联 source map"):
        build_runtime_prefix(spec)

    assert not spec.target.exists()


@pytest.mark.parametrize("filename", ["app.js.map.gz", "app.css.MAP.br"])
def test_excludes_frontend_compound_source_map_suffix(
    tmp_path: Path,
    filename: str,
) -> None:
    """压缩后缀不能把复合路径中的独立 .map 段带入发行树。"""
    source = tmp_path / "frontend"
    assets = source / "assets"
    assets.mkdir(parents=True)
    (source / "index.html").write_text("<!doctype html>\n", encoding="utf-8")
    (assets / filename).write_text("source map fixture\n", encoding="utf-8")
    target = tmp_path / "frontend-copy"

    excluded = staging_module._copy_frontend(source, target)

    assert excluded == (f"assets/{filename}",)
    assert not (target / "assets" / filename).exists()


def test_rejects_wheel_replacing_control_python_before_pip_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """恶意 .data/scripts/python 必须在再次执行解释器前失败关闭。"""
    source = tmp_path / "source"
    source.mkdir()
    wheel = _write_minimal_wheel(source, hijack_control_python=True)
    metadata_row = staging_module._read_wheel_metadata(wheel)
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    calls: list[tuple[str, ...]] = []
    original_run_checked = staging_module._run_checked

    def observed_run_checked(
        args: Sequence[str],
        *,
        cwd: Path,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(args))
        return original_run_checked(args, cwd=cwd)

    monkeypatch.setattr(staging_module, "_run_checked", observed_run_checked)

    with pytest.raises(StagingError, match="control Python 在 wheel 安装期间发生变化"):
        staging_module._create_control_environment(
            prefix=prefix,
            python_executable=Path(GUEST_PYTHON_EXECUTABLE),
            wheels=(metadata_row,),
        )

    assert len(calls) == 2
    assert not any(call[-1] == "check" for call in calls)
    assert not (prefix / "pip-check-executed").exists()


def test_rejects_wheel_archive_path_traversal(tmp_path: Path) -> None:
    """恶意 wheel 不能借 pip 写出 control venv。"""
    source, spec = _make_sources(tmp_path)
    malicious = _write_minimal_wheel(source, traversal_member=True)

    with pytest.raises(StagingError, match="wheel 包含越界路径"):
        build_runtime_prefix(replace(spec, wheels=(malicious.relative_to(source),)))

    assert not spec.target.exists()


def test_rejects_missing_offline_wheel_dependency(tmp_path: Path) -> None:
    """pip check 必须阻止只有项目 wheel、依赖却未进入离线输入的 prefix。"""
    source, spec = _make_sources(tmp_path)
    incomplete = _write_minimal_wheel(source, requires_dist="missing-runtime>=1")

    with pytest.raises(StagingError, match="本地构建命令失败"):
        build_runtime_prefix(replace(spec, wheels=(incomplete.relative_to(source),)))

    assert not spec.target.exists()
    assert not tuple(spec.target.parent.glob(".runtime-prefix.staging-*"))
