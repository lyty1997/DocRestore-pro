# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""可复现 WSL rootfs artifact 的 Linux-only、安全与审计验收。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Literal, cast

import pytest

from docrestore.runtime.manifest import compute_frontend_tree_digest
from docrestore.runtime.rootfs import (
    ARTIFACT_FILENAME,
    INTERNAL_MARKER_FILENAME,
    INVENTORY_FILENAME,
    NOTICES_INPUT_FILENAME,
    SBOM_FILENAME,
    RootfsArtifactError,
    RootfsArtifactSpec,
    build_rootfs_artifact,
)


_VERSION = "1.2.3"
_EPOCH = 1_700_000_000
_NOTICE = b"Fixture dependency notice.\n"
_SENTINEL = "fixture-secret-sentinel"
_PYTHON_VERSION = "3.12.9"
_PYTHON_EXECUTABLE = b"fixture-python-3.12-elf\n"
_PYTHON_STDLIB_FILE = b"name = 'fixture-os'\n"
_ELF_LOADER = b"fixture-elf-loader\n"
_LIBC = b"fixture-libc\n"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class _BaseMember:
    path: str
    kind: Literal["directory", "file", "hardlink", "symlink", "char", "fifo"]
    payload: bytes = b""
    linkname: str = ""
    mode: int = 0o644


@dataclass(frozen=True, slots=True)
class _ArtifactFixture:
    source_root: Path
    base_rootfs: Path
    runtime_prefix: Path
    provenance: Path

    def spec(self, target: Path) -> RootfsArtifactSpec:
        return RootfsArtifactSpec(
            source_root=self.source_root,
            base_rootfs=self.base_rootfs.relative_to(self.source_root),
            runtime_prefix=self.runtime_prefix,
            provenance=self.provenance.relative_to(self.source_root),
            target=target,
            artifact_version=_VERSION,
            architecture="x86_64",
            source_date_epoch=_EPOCH,
        )


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _file_sha256(path: Path) -> str:
    return _sha256(path.read_bytes())


def _write_file(path: Path, payload: bytes, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    path.chmod(mode)


def _default_base_members() -> list[_BaseMember]:
    return [
        _BaseMember("bin", "directory", mode=0o755),
        _BaseMember("etc", "directory", mode=0o755),
        _BaseMember("usr", "directory", mode=0o755),
        _BaseMember("usr/bin", "directory", mode=0o755),
        _BaseMember("usr/lib", "directory", mode=0o755),
        _BaseMember("usr/lib/python3.12", "directory", mode=0o755),
        _BaseMember(
            "usr/lib/python3.12/lib-dynload",
            "directory",
            mode=0o755,
        ),
        _BaseMember("usr/lib/x86_64-linux-gnu", "directory", mode=0o755),
        _BaseMember("lib64", "directory", mode=0o755),
        _BaseMember("bin/sh", "file", b"#!/bin/sh\nexit 0\n", mode=0o755),
        _BaseMember("bin/sh-copy", "hardlink", linkname="bin/sh", mode=0o755),
        _BaseMember(
            "etc/passwd",
            "file",
            b"root:x:0:0:root:/root:/bin/sh\n",
        ),
        _BaseMember("etc/group", "file", b"root:x:0:\n"),
        _BaseMember("etc/shadow", "file", b"root:!:0:0:99999:7:::\n", mode=0o600),
        _BaseMember("etc/gshadow", "file", b"root:!::\n", mode=0o600),
        _BaseMember(
            "usr/bin/sh",
            "symlink",
            linkname="../../bin/sh",
            mode=0o777,
        ),
        _BaseMember(
            "usr/bin/python3.12",
            "file",
            _PYTHON_EXECUTABLE,
            mode=0o755,
        ),
        _BaseMember(
            "usr/bin/python3",
            "symlink",
            linkname="python3.12",
            mode=0o777,
        ),
        _BaseMember(
            "usr/lib/python3.12/os.py",
            "file",
            _PYTHON_STDLIB_FILE,
        ),
        _BaseMember(
            "lib64/ld-linux-x86-64.so.2",
            "file",
            _ELF_LOADER,
            mode=0o755,
        ),
        _BaseMember(
            "usr/lib/x86_64-linux-gnu/libc.so.6",
            "file",
            _LIBC,
            mode=0o755,
        ),
    ]


def _write_base_tar(path: Path, members: list[_BaseMember]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for member in members:
            info = tarfile.TarInfo(member.path)
            info.mode = member.mode
            info.uid = 123
            info.gid = 456
            info.mtime = 987_654_321
            if member.kind == "directory":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif member.kind == "file":
                info.type = tarfile.REGTYPE
                info.size = len(member.payload)
                archive.addfile(info, io.BytesIO(member.payload))
            elif member.kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = member.linkname
                archive.addfile(info)
            elif member.kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = member.linkname
                archive.addfile(info)
            elif member.kind == "char":
                info.type = tarfile.CHRTYPE
                info.devmajor = 1
                info.devminor = 3
                archive.addfile(info)
            else:
                info.type = tarfile.FIFOTYPE
                archive.addfile(info)


def _prefix_records(prefix: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    manifest_path = "share/docrestore/runtime-manifest.json"
    for path in sorted(item for item in prefix.rglob("*") if item.is_file()):
        relative = path.relative_to(prefix).as_posix()
        if relative == manifest_path:
            continue
        role = "metadata"
        if relative == "bin/runtime-host":
            role = "entrypoint"
        elif relative.startswith("runtime/control/"):
            role = "control-runtime"
        elif relative.startswith("libexec/docrestore/"):
            role = "worker"
        elif relative.startswith("share/docrestore/frontend/"):
            role = "frontend"
        path_stat = path.stat(follow_symlinks=False)
        records.append(
            {
                "mode": f"{stat.S_IMODE(path_stat.st_mode):04o}",
                "path": relative,
                "role": role,
                "sha256": _file_sha256(path),
                "size": path_stat.st_size,
            },
        )
    return sorted(records, key=lambda record: str(record["path"]))


def _fixture_stdlib_digest(
    members: list[_BaseMember],
) -> tuple[str, int, int]:
    root = PurePosixPath("usr/lib/python3.12")
    rows: list[tuple[bytes, bytes, int]] = []

    def append_row(
        relative: str,
        kind: str,
        mode: int,
        size: int,
        payload_hash: str,
    ) -> None:
        relative_bytes = relative.encode()
        canonical = (
            relative_bytes
            + b"\0"
            + kind.encode()
            + b"\0"
            + f"{mode:04o}".encode()
            + b"\0"
            + str(size).encode()
            + b"\0"
            + payload_hash.encode()
            + b"\0-\0-\0-\0-\n"
        )
        rows.append((relative_bytes, canonical, size if kind == "f" else 0))

    append_row(".", "d", 0o755, 0, _sha256(b""))
    for member in members:
        path = PurePosixPath(member.path)
        if root not in path.parents:
            continue
        relative = path.relative_to(root).as_posix()
        if member.kind == "directory":
            append_row(relative, "d", 0o755, 0, _sha256(b""))
        elif member.kind == "file":
            mode = 0o755 if member.mode & 0o111 else 0o644
            append_row(
                relative,
                "f",
                mode,
                len(member.payload),
                _sha256(member.payload),
            )
        else:
            raise AssertionError("stdlib fixture 只使用 directory/regular file")
    rows.sort(key=lambda row: row[0])
    digest = hashlib.sha256()
    regular_bytes = 0
    for _, canonical, size in rows:
        digest.update(canonical)
        regular_bytes += size
    return digest.hexdigest(), len(rows), regular_bytes


def _runtime_dependencies(members: list[_BaseMember]) -> dict[str, object]:
    stdlib_digest, entry_count, regular_bytes = _fixture_stdlib_digest(members)
    executable_hash = _sha256(_PYTHON_EXECUTABLE)
    executable_size = len(_PYTHON_EXECUTABLE)
    return {
        "distribution": {
            "c0_approved": False,
            "channel": "internal-staging",
        },
        "frontend": {
            "lockfile_version": 3,
            "node_runtime_required": False,
            "package_count": 1,
            "package_lock_sha256": "a" * 64,
            "version": _VERSION,
        },
        "python": {
            "base_executable": {
                "link_target": "python3.12",
                "mode": "0755",
                "path": "/usr/bin/python3",
                "resolved_path": "/usr/bin/python3.12",
                "sha256": executable_hash,
                "size": executable_size,
            },
            "deployment": "rootfs-system-v1",
            "elf": {
                "interpreter": {
                    "mode": "0755",
                    "path": "/lib64/ld-linux-x86-64.so.2",
                    "resolved_path": "/lib64/ld-linux-x86-64.so.2",
                    "sha256": _sha256(_ELF_LOADER),
                    "size": len(_ELF_LOADER),
                },
                "needed": [
                    {
                        "mode": "0755",
                        "path": "/usr/lib/x86_64-linux-gnu/libc.so.6",
                        "resolved_path": "/usr/lib/x86_64-linux-gnu/libc.so.6",
                        "sha256": _sha256(_LIBC),
                        "size": len(_LIBC),
                        "soname": "libc.so.6",
                    },
                ],
                "rpath": [],
                "runpath": [],
            },
            "executable": {
                "mode": "0755",
                "path": "/usr/bin/python3.12",
                "resolved_path": "/usr/bin/python3.12",
                "sha256": executable_hash,
                "size": executable_size,
            },
            "guest_paths": {
                "base_executable": "/usr/bin/python3",
                "base_prefix": "/usr",
                "executable": "/usr/bin/python3.12",
                "stdlib": "/usr/lib/python3.12",
                "venv_home": "/usr/bin",
            },
            "runtime": {
                "cache_tag": "cpython-312",
                "implementation": "CPython",
                "libc": {"name": "glibc", "version": "2.36"},
                "machine": "x86_64",
                "soabi": "cpython-312-x86_64-linux-gnu",
                "version": _PYTHON_VERSION,
            },
            "stdlib": {
                "digest": stdlib_digest,
                "digest_algorithm": "sha256-python-stdlib-tree-v1",
                "entry_count": entry_count,
                "projection": "no-bytecode-no-top-level-test-v1",
                "regular_bytes": regular_bytes,
                "root": "/usr/lib/python3.12",
            },
            "wheels": [
                {
                    "filename": f"docrestore-{_VERSION}-py3-none-any.whl",
                    "name": "docrestore",
                    "requires_dist": [],
                    "sha256": "b" * 64,
                    "version": _VERSION,
                },
            ],
        },
        "schema_version": 1,
        "system": {
            "external_gpu_driver": "deployment-managed",
            "machine": "x86_64",
            "platform": "linux",
            "soabi": "cpython-312-x86_64-linux-gnu",
        },
    }


def _make_prefix(
    root: Path,
    contract_members: list[_BaseMember],
    *,
    include_real_package_tree: bool = False,
) -> Path:
    prefix = root / "runtime-prefix"
    _write_file(prefix / "bin/runtime-host", b"#!/bin/sh\nexit 0\n", mode=0o755)
    _write_file(
        prefix / "runtime/control/bin/python",
        _PYTHON_EXECUTABLE,
        mode=0o755,
    )
    _write_file(
        prefix / "runtime/control/pyvenv.cfg",
        (
            "home = /usr/bin\n"
            "include-system-site-packages = false\n"
            f"version = {_PYTHON_VERSION}\n"
            "executable = /usr/bin/python3.12\n"
        ).encode(),
    )
    metadata = (
        f"Metadata-Version: 2.1\nName: docrestore\nVersion: {_VERSION}\n"
    ).encode()
    _write_file(
        prefix
        / "runtime/control/lib/python3.12/site-packages"
        / f"docrestore-{_VERSION}.dist-info/METADATA",
        metadata,
    )
    if include_real_package_tree:
        package_source = _PROJECT_ROOT / "backend/docrestore"
        package_target = (
            prefix / "runtime/control/lib/python3.12/site-packages/docrestore"
        )
        for source in sorted(package_source.rglob("*")):
            relative = source.relative_to(package_source)
            if "__pycache__" in relative.parts or source.suffix in {".pyc", ".pyo"}:
                continue
            if source.is_symlink():
                raise AssertionError("真实 package tree 不应包含 symlink")
            if not source.is_file():
                continue
            source_mode = source.stat(follow_symlinks=False).st_mode
            _write_file(
                package_target / relative,
                source.read_bytes(),
                mode=0o755 if source_mode & 0o111 else 0o644,
            )
    _write_file(
        prefix / "libexec/docrestore/paddle_ocr_worker.py",
        b"PROTOCOL = 'jsonl-v1'\n",
    )
    frontend = prefix / "share/docrestore/frontend"
    _write_file(frontend / "index.html", b"<!doctype html>\n")
    _write_file(frontend / "assets/app.js", b"globalThis.ready = true;\n")
    _write_file(
        prefix / "share/docrestore/runtime-dependencies.json",
        json.dumps(_runtime_dependencies(contract_members), sort_keys=True).encode()
        + b"\n",
    )
    manifest = {
        "build": {
            "build_id": "rootfs-fixture-1",
            "core_version": _VERSION,
            "runtime_version": _VERSION,
            "source_revision": "a" * 40,
        },
        "files": _prefix_records(prefix),
        "frontend": {
            "digest": compute_frontend_tree_digest(frontend),
            "digest_algorithm": "sha256-tree-v1",
            "path": "share/docrestore/frontend",
            "version": _VERSION,
        },
        "models": [],
        "protocols": {"api": "v1", "workers": {"paddle": "jsonl-v1"}},
        "schema_version": 1,
    }
    _write_file(
        prefix / "share/docrestore/runtime-manifest.json",
        json.dumps(manifest, sort_keys=True).encode() + b"\n",
    )
    return prefix


def _safe_record_path(path: str) -> bool:
    return (
        bool(path)
        and not path.startswith("/")
        and "\\" not in path
        and ".." not in PurePosixPath(path).parts
    )


def _base_record_hash(member: _BaseMember, members: list[_BaseMember]) -> str:
    if member.kind == "file":
        return _sha256(member.payload)
    if member.kind == "symlink":
        return _sha256(member.linkname.encode())
    if member.kind == "hardlink":
        target = next(item for item in members if item.path == member.linkname)
        return _base_record_hash(target, members)
    raise AssertionError("特殊 member 不生成 provenance")


def _provenance_files(
    members: list[_BaseMember],
    prefix: Path,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for member in members:
        if member.kind in {"directory", "char", "fifo"} or not _safe_record_path(
            member.path,
        ):
            continue
        if member.kind == "hardlink" and not any(
            item.path == member.linkname for item in members
        ):
            continue
        records.append(
            {
                "license": "MIT",
                "path": member.path,
                "scope": "base-rootfs",
                "sha256": _base_record_hash(member, members),
                "source": "fixture-base",
                "version": "1",
            },
        )
    for path in sorted(item for item in prefix.rglob("*") if item.is_file()):
        records.append(
            {
                "license": "LicenseRef-DocRestore-Commercial",
                "path": path.relative_to(prefix).as_posix(),
                "scope": "runtime-prefix",
                "sha256": _file_sha256(path),
                "source": "fixture-runtime-prefix",
                "version": _VERSION,
            },
        )
    return sorted(records, key=lambda item: (str(item["scope"]), str(item["path"])))


def _make_fixture(
    tmp_path: Path,
    *,
    members: list[_BaseMember] | None = None,
    contract_members: list[_BaseMember] | None = None,
    include_real_package_tree: bool = False,
) -> _ArtifactFixture:
    actual_members = members if members is not None else _default_base_members()
    python_contract_members = (
        contract_members if contract_members is not None else actual_members
    )
    source = tmp_path / "sources"
    source.mkdir(parents=True)
    base = source / "clean-base.tar"
    _write_base_tar(base, actual_members)
    notice = source / "notices/base.txt"
    _write_file(notice, _NOTICE)
    prefix = _make_prefix(
        tmp_path,
        python_contract_members,
        include_real_package_tree=include_real_package_tree,
    )
    provenance_payload = {
        "components": [
            {
                "bom_ref": "pkg:generic/fixture-base@1",
                "licenses": ["MIT"],
                "name": "fixture-base",
                "sha256": _file_sha256(base),
                "source": "fixture",
                "type": "operating-system",
                "version": "1",
            },
        ],
        "files": _provenance_files(actual_members, prefix),
        "leak_markers": [_SENTINEL],
        "notices": [
            {
                "license": "MIT",
                "path": "notices/base.txt",
                "sha256": _sha256(_NOTICE),
                "source": "fixture-base",
                "target": "base.txt",
                "version": "1",
            },
        ],
        "schema_version": 1,
    }
    provenance = source / "provenance.json"
    _write_file(
        provenance,
        json.dumps(provenance_payload, sort_keys=True).encode() + b"\n",
    )
    return _ArtifactFixture(source, base, prefix, provenance)


def _read_tar_file(archive: tarfile.TarFile, name: str) -> bytes:
    extracted = archive.extractfile(name)
    assert extracted is not None
    return extracted.read()


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): _file_sha256(path)
        for path in sorted(item for item in root.rglob("*") if item.is_file())
    }


def _tree_metadata(root: Path) -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    for path in sorted(root.rglob("*")):
        path_stat = path.stat(follow_symlinks=False)
        result[path.relative_to(root).as_posix()] = (
            stat.S_IMODE(path_stat.st_mode),
            int(path_stat.st_mtime),
        )
    return result


def test_double_clean_build_is_byte_identical_and_auditable(tmp_path: Path) -> None:
    first_root = tmp_path / "clean-a"
    second_root = tmp_path / "clean-b"
    first_fixture = _make_fixture(first_root)
    second_fixture = _make_fixture(second_root)
    first = first_root / "artifact"
    second = second_root / "artifact"
    first.mkdir()

    first_result = build_rootfs_artifact(first_fixture.spec(first))
    second_result = build_rootfs_artifact(second_fixture.spec(second))

    assert first_result.artifact_sha256 == second_result.artifact_sha256
    assert _tree_hashes(first) == _tree_hashes(second)
    assert _tree_metadata(first) == _tree_metadata(second)
    assert all(mtime == _EPOCH for _, mtime in _tree_metadata(first).values())
    raw_header = first_result.artifact_path.read_bytes()[:10]
    assert raw_header[:3] == b"\x1f\x8b\x08"
    assert raw_header[3] == 0
    assert int.from_bytes(raw_header[4:8], "little") == _EPOCH
    assert raw_header[8:] == b"\x02\xff"

    with tarfile.open(first_result.artifact_path, mode="r:gz") as archive:
        names = archive.getnames()
        assert names == sorted(names)
        assert "etc/resolv.conf" not in names
        assert _read_tar_file(archive, "etc/wsl.conf") == (
            b"[automount]\nenabled=false\nmountFsTab=false\n\n"
            b"[interop]\nenabled=false\nappendWindowsPath=false\n\n"
            b"[user]\ndefault=docrestore\n\n[gpu]\nenabled=true\n"
        )
        distribution = _read_tar_file(archive, "etc/wsl-distribution.conf")
        assert b"defaultUid=1000" in distribution
        assert b"defaultName=DocRestoreProRuntime" in distribution
        passwd = _read_tar_file(archive, "etc/passwd")
        assert (
            b"docrestore:x:1000:1000:DocRestore Runtime:/home/docrestore:/bin/sh\n"
        ) in passwd
        assert b"docrestore:!:0:0:99999:7:::\n" in _read_tar_file(
            archive,
            "etc/shadow",
        )
        current = archive.getmember("opt/docrestore/current")
        assert current.issym()
        assert current.linkname == f"releases/{_VERSION}"
        assert archive.getmember("home/docrestore").uid == 1000
        assert archive.getmember("home/docrestore").mode == 0o700
        assert archive.getmember("var/lib/docrestore/db").gid == 1000
        assert archive.getmember("bin/sh-copy").isreg()
        assert _read_tar_file(archive, "bin/sh-copy") == b"#!/bin/sh\nexit 0\n"
        assert (
            _read_tar_file(
                archive,
                "usr/share/docrestore/notices/base.txt",
            )
            == _NOTICE
        )
        marker = _read_tar_file(
            archive,
            "usr/share/docrestore/INTERNAL-ONLY.txt",
        )
        assert b"C0 commercial release gate is closed" in marker
        assert f"opt/docrestore/releases/{_VERSION}/bin/runtime-host" in names

    inventory = json.loads((first / INVENTORY_FILENAME).read_text(encoding="utf-8"))
    assert inventory["artifact"]["distribution_channel"] == "internal-only"
    assert inventory["artifact"]["c0_approved"] is False
    assert inventory["artifact"]["sha256"] == first_result.artifact_sha256
    assert len(inventory["build"]["builder_revision_sha256"]) == 64
    assert len(inventory["members"]) == first_result.member_count
    assert all(item["source"] and item["license"] for item in inventory["members"])
    assert all(
        str(item["path"]).startswith("/") is False for item in inventory["members"]
    )
    assert str(tmp_path) not in json.dumps(inventory, sort_keys=True)

    sbom = json.loads((first / SBOM_FILENAME).read_text(encoding="utf-8"))
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.6"
    assert sbom["metadata"]["tools"]["components"][0]["hashes"] == [
        {
            "alg": "SHA-256",
            "content": inventory["build"]["builder_revision_sha256"],
        },
    ]
    properties = sbom["metadata"]["component"]["properties"]
    assert {item["name"]: item["value"] for item in properties}[
        "docrestore:sbom-status"
    ] == "technical-skeleton"
    notices = json.loads(
        (first / NOTICES_INPUT_FILENAME).read_text(encoding="utf-8"),
    )
    assert notices["c0_approved"] is False
    assert notices["notices"][0]["sha256"] == _sha256(_NOTICE)
    assert (first / "notices/base.txt").read_bytes() == _NOTICE
    assert b"Do not publish" in (first / INTERNAL_MARKER_FILENAME).read_bytes()


def test_real_package_tree_full_scan_does_not_self_trigger(tmp_path: Path) -> None:
    fixture = _make_fixture(
        tmp_path,
        include_real_package_tree=True,
    )

    result = build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))

    installed_rootfs = (
        f"opt/docrestore/releases/{_VERSION}/runtime/control/lib/python3.12/"
        "site-packages/docrestore/runtime/rootfs.py"
    )
    with tarfile.open(result.artifact_path, mode="r:gz") as archive:
        assert archive.getmember(installed_rootfs).isreg()
        assert (
            _read_tar_file(archive, installed_rootfs)
            == (_PROJECT_ROOT / "backend/docrestore/runtime/rootfs.py").read_bytes()
        )


@pytest.mark.parametrize(
    ("case", "payload"),
    [
        (
            "spaces",
            b"//# sourceMappingURL = data:application/json;base64,e30=\n",
        ),
        (
            "case-tabs",
            b"/*# SOURCEMAPPINGURL\t=\tDATA:application/json;base64,e30= */\n",
        ),
        (
            "line-whitespace",
            b"/*# sourceMappingURL\r\n=\nDATA:application/json;base64,e30= */\n",
        ),
        (
            "chunk-boundary",
            b"x" * ((1 << 20) - 8)
            + b"sourceMappingURL = data:application/json;base64,e30=\n",
        ),
    ],
)
def test_rejects_inline_source_map_semantic_variants(
    tmp_path: Path,
    case: str,
    payload: bytes,
) -> None:
    fixture = _make_fixture(
        tmp_path,
        members=[
            *_default_base_members(),
            _BaseMember(f"usr/lib/{case}.js", "file", payload),
        ],
    )

    with pytest.raises(RootfsArtifactError, match="泄漏扫描"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_allows_external_source_map_reference(tmp_path: Path) -> None:
    payload = b"//# SOURCEMAPPINGURL\t= app.js.map\n"
    fixture = _make_fixture(
        tmp_path,
        members=[
            *_default_base_members(),
            _BaseMember("usr/lib/app.js", "file", payload),
        ],
    )

    result = build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))

    with tarfile.open(result.artifact_path, mode="r:gz") as archive:
        assert _read_tar_file(archive, "usr/lib/app.js") == payload


@pytest.mark.parametrize(
    "path",
    ["usr/lib/app.js.map.gz", "usr/lib/app.css.MAP.br"],
)
def test_rejects_compound_source_map_suffix(
    tmp_path: Path,
    path: str,
) -> None:
    """任一复合 suffix 中的 .map 段都必须触发 rootfs 排除规则。"""
    fixture = _make_fixture(
        tmp_path,
        members=[*_default_base_members(), _BaseMember(path, "file", b"map")],
    )

    with pytest.raises(RootfsArtifactError, match="发行排除规则"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


@pytest.mark.parametrize(
    ("member", "reason"),
    [
        (_BaseMember("../escape", "file", b"escape"), "路径"),
        (_BaseMember("dev/console", "char"), "device/FIFO"),
        (_BaseMember("run/pipe", "fifo"), "device/FIFO"),
        (_BaseMember("usr/link", "symlink", linkname="../../../escape"), "link"),
        (_BaseMember("usr/copy", "hardlink", linkname="../escape"), "hardlink"),
    ],
)
def test_rejects_dangerous_tar_members(
    tmp_path: Path,
    member: _BaseMember,
    reason: str,
) -> None:
    fixture = _make_fixture(
        tmp_path,
        members=[*_default_base_members(), member],
    )

    with pytest.raises(RootfsArtifactError, match=reason):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))

    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "artifact").exists()


def test_rejects_member_below_symlink_ancestor(tmp_path: Path) -> None:
    members = [
        *_default_base_members(),
        _BaseMember("var/link", "symlink", linkname="/tmp"),  # noqa: S108
        _BaseMember("var/link/payload", "file", b"must-not-extract"),
    ]
    fixture = _make_fixture(tmp_path, members=members)

    with pytest.raises(RootfsArtifactError, match="祖先不是目录"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


@pytest.mark.parametrize("forbidden", ["resolv", "kernel"])
def test_rejects_wsl_forbidden_files(tmp_path: Path, forbidden: str) -> None:
    extra = (
        _BaseMember("etc/resolv.conf", "file", b"nameserver 127.0.0.1\n")
        if forbidden == "resolv"
        else _BaseMember("boot/vmlinuz-fixture", "file", b"kernel")
    )
    fixture = _make_fixture(
        tmp_path,
        members=[*_default_base_members(), extra],
    )

    with pytest.raises(RootfsArtifactError, match="不得携带"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_rejects_missing_root_and_password_hash(tmp_path: Path) -> None:
    no_root = [
        replace(member, payload=b"user:x:1:1:user:/home/user:/bin/sh\n")
        if member.path == "etc/passwd"
        else member
        for member in _default_base_members()
    ]
    fixture = _make_fixture(tmp_path / "missing-root", members=no_root)
    with pytest.raises(RootfsArtifactError, match="UID 0"):
        build_rootfs_artifact(fixture.spec(tmp_path / "missing-root-output"))

    hashed = [
        replace(member, payload=b"root:$6$saltsalt$hash:0:0:99999:7:::\n")
        if member.path == "etc/shadow"
        else member
        for member in _default_base_members()
    ]
    fixture = _make_fixture(tmp_path / "password-hash", members=hashed)
    with pytest.raises(RootfsArtifactError, match="密码 hash"):
        build_rootfs_artifact(fixture.spec(tmp_path / "password-hash-output"))


def test_rejects_provenance_gap_and_prefix_tampering(tmp_path: Path) -> None:
    gap_fixture = _make_fixture(tmp_path / "gap")
    payload = cast(
        dict[str, object],
        json.loads(gap_fixture.provenance.read_text(encoding="utf-8")),
    )
    files = cast(list[dict[str, object]], payload["files"])
    files.pop(0)
    gap_fixture.provenance.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RootfsArtifactError, match="provenance 未精确覆盖"):
        build_rootfs_artifact(gap_fixture.spec(tmp_path / "gap-output"))

    tampered = _make_fixture(tmp_path / "tampered")
    (tampered.runtime_prefix / "share/docrestore/frontend/index.html").write_bytes(
        b"tampered\n",
    )
    with pytest.raises(RootfsArtifactError, match="#46 manifest"):
        build_rootfs_artifact(tampered.spec(tmp_path / "tampered-output"))


def test_rejects_leak_marker_archive_bomb_and_nonempty_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    leaked = _make_fixture(
        tmp_path / "leaked",
        members=[
            *_default_base_members(),
            _BaseMember("etc/motd", "file", _SENTINEL.encode()),
        ],
    )
    with pytest.raises(RootfsArtifactError, match="泄漏扫描"):
        build_rootfs_artifact(leaked.spec(tmp_path / "leaked-output"))

    default_marker = _make_fixture(
        tmp_path / "default-marker",
        members=[
            *_default_base_members(),
            _BaseMember(
                "etc/private-key",
                "file",
                b"-----BEGIN PRIVATE KEY-----",  # pragma: allowlist secret
            ),
        ],
    )
    with pytest.raises(RootfsArtifactError, match="泄漏扫描"):
        build_rootfs_artifact(
            default_marker.spec(tmp_path / "default-marker-output"),
        )

    bomb = _make_fixture(tmp_path / "bomb")
    monkeypatch.setattr("docrestore.runtime.rootfs._MAX_EXPANDED_BYTES", 8)
    with pytest.raises(RootfsArtifactError, match="展开大小"):
        build_rootfs_artifact(bomb.spec(tmp_path / "bomb-output"))

    nonempty = _make_fixture(tmp_path / "nonempty")
    target = tmp_path / "occupied"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(RootfsArtifactError, match="为空目录"):
        build_rootfs_artifact(nonempty.spec(target))
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_rejects_hardlink_materialisation_above_expanded_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    members = _default_base_members()
    unique_regular_bytes = sum(
        len(member.payload) for member in members if member.kind == "file"
    )
    fixture = _make_fixture(tmp_path, members=members)
    monkeypatch.setattr(
        "docrestore.runtime.rootfs._MAX_EXPANDED_BYTES",
        unique_regular_bytes,
    )

    with pytest.raises(RootfsArtifactError, match="展开大小"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_rejects_symlink_notice_input(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    notice = fixture.source_root / "notices/base.txt"
    outside = tmp_path / "outside-notice.txt"
    outside.write_bytes(_NOTICE)
    notice.unlink()
    notice.symlink_to(outside)

    with pytest.raises(RootfsArtifactError, match="符号链接"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("executable", "contract 文件身份"),
        ("base-symlink", "base_executable symlink"),
        ("stdlib", "stdlib 投影"),
        ("elf", "contract 文件不可解析"),
    ],
)
def test_rejects_python_base_contract_mismatch(
    tmp_path: Path,
    case: str,
    reason: str,
) -> None:
    contract_members = _default_base_members()
    actual_members = list(contract_members)
    if case == "executable":
        actual_members = [
            replace(member, payload=b"different-python\n")
            if member.path == "usr/bin/python3.12"
            else member
            for member in actual_members
        ]
    elif case == "base-symlink":
        actual_members = [
            replace(member, linkname="python3.11")
            if member.path == "usr/bin/python3"
            else member
            for member in actual_members
        ]
    elif case == "stdlib":
        actual_members = [
            replace(member, payload=b"different-stdlib\n")
            if member.path == "usr/lib/python3.12/os.py"
            else member
            for member in actual_members
        ]
    else:
        actual_members = [
            member
            for member in actual_members
            if member.path != "usr/lib/x86_64-linux-gnu/libc.so.6"
        ]
    fixture = _make_fixture(
        tmp_path,
        members=actual_members,
        contract_members=contract_members,
    )

    with pytest.raises(RootfsArtifactError, match=reason):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_rejects_architecture_machine_mismatch(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    spec = replace(fixture.spec(tmp_path / "artifact"), architecture="aarch64")

    with pytest.raises(RootfsArtifactError, match="architecture"):
        build_rootfs_artifact(spec)


def test_failed_atomic_replace_preserves_existing_empty_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_fixture(tmp_path)
    target = tmp_path / "artifact"
    target.mkdir()

    def fail_replace(source: Path, destination: Path) -> None:
        raise OSError("fixture replace failure")

    monkeypatch.setattr("docrestore.runtime.rootfs.os.replace", fail_replace)
    with pytest.raises(RootfsArtifactError, match="原子完成"):
        build_rootfs_artifact(fixture.spec(target))

    assert target.is_dir()
    assert list(target.iterdir()) == []


def test_cli_builds_without_exposing_host_paths(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    target = tmp_path / "cli-artifact"
    script = Path(__file__).parents[2] / "scripts/build_internal_wsl_artifact.py"
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(script),
            "--source-root",
            str(fixture.source_root),
            "--base-rootfs",
            str(fixture.base_rootfs.relative_to(fixture.source_root)),
            "--runtime-prefix",
            str(fixture.runtime_prefix),
            "--provenance",
            str(fixture.provenance.relative_to(fixture.source_root)),
            "--target",
            str(target),
            "--artifact-version",
            _VERSION,
            "--architecture",
            "x86_64",
            "--source-date-epoch",
            str(_EPOCH),
        ],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "backend"},
    )

    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["status"] == "ok"
    assert response["artifact"] == ARTIFACT_FILENAME
    assert str(tmp_path) not in result.stdout
    assert (target / ARTIFACT_FILENAME).is_file()


def test_cli_has_no_arbitrary_overlay_option(tmp_path: Path) -> None:
    script = Path(__file__).parents[2] / "scripts/build_internal_wsl_artifact.py"
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(script), "--help"],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "backend"},
    )

    assert result.returncode == 0
    assert "--overlay" not in result.stdout
    assert not (tmp_path / ARTIFACT_FILENAME).exists()
