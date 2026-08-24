# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""受控 OCI/dpkg base 物化器的确定性、安全与 provenance 回归。"""

from __future__ import annotations

import errno
import gzip
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Literal

import pytest

from docrestore.runtime import base_rootfs as base_rootfs_module
from docrestore.runtime._atomic import write_bytes_noreplace
from docrestore.runtime.base_rootfs import (
    BASE_BUILD_LOCK_FILENAME,
    BASE_PROVENANCE_FILENAME,
    BASE_ROOTFS_FILENAME,
    ControlledBaseError,
    ControlledBaseLockSpec,
    ControlledBaseSpec,
    build_controlled_base,
    generate_controlled_base_package_lock,
)
from docrestore.runtime.rootfs import (
    RootfsProvenance,
    is_forbidden_rootfs_path,
)


_EPOCH = 1_700_000_000
_NOTICE = b"Fixture package copyright and license notice.\n"
_GCC = Path("/usr/bin/gcc")
_CAPABILITY_EVIDENCE = {
    "binutils": ["usr/bin/readelf"],
    "fonts": ["usr/share/fonts/truetype/fixture.ttf"],
    "gcc": ["usr/bin/gcc"],
    "libreoffice-impress": ["usr/lib/libreoffice/program/simpress"],
    "libreoffice-writer": ["usr/lib/libreoffice/program/swriter"],
    "pandoc": ["usr/bin/pandoc"],
    "python3.12": ["usr/bin/python3.12"],
    "python3.12-headers": ["usr/include/python3.12/Python.h"],
    "python3.12-venv": ["usr/lib/python3.12/venv/__init__.py"],
}


@dataclass(frozen=True, slots=True)
class _LayerMember:
    path: str
    kind: Literal["file", "directory", "symlink", "hardlink"]
    payload: bytes = b""
    linkname: str = ""
    mode: int = 0o644


@dataclass(frozen=True, slots=True)
class _Fixture:
    root: Path
    archive: Path
    lock: Path

    def spec(self, target: Path) -> ControlledBaseSpec:
        return ControlledBaseSpec(
            source_root=self.root,
            oci_archive=self.archive,
            package_lock=self.lock,
            target=target,
            source_date_epoch=_EPOCH,
        )


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _recursive_child_enoent(root: Path) -> FileNotFoundError:
    return FileNotFoundError(
        errno.ENOENT,
        "fixture child disappeared during recursive cleanup",
        str(root / "vanished-child"),
    )


def _patch_rmtree_child_enoent(
    monkeypatch: pytest.MonkeyPatch,
    matches: Callable[[Path], bool],
) -> Callable[..., None]:
    original_rmtree: Callable[..., None] = shutil.rmtree

    def fail_matching_cleanup(
        path: str | Path,
        *args: object,
        **kwargs: object,
    ) -> None:
        candidate = Path(path)
        if matches(candidate):
            raise _recursive_child_enoent(candidate)
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.shutil.rmtree",
        fail_matching_cleanup,
    )
    return original_rmtree


def _json(payload: object) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def _tar(members: list[_LayerMember]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for member in members:
            info = tarfile.TarInfo(member.path)
            info.mode = member.mode
            info.uid = 42
            info.gid = 84
            info.mtime = 999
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
            else:
                info.type = tarfile.LNKTYPE
                info.linkname = member.linkname
                archive.addfile(info)
    return buffer.getvalue()


def _gzip(payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=_EPOCH) as out:
        out.write(payload)
    return buffer.getvalue()


def _md5sum(payload: bytes) -> str:
    return hashlib.md5(payload, usedforsecurity=False).hexdigest()  # noqa: S324


def _base_files(
    account_files: dict[str, bytes | None] | None = None,
) -> dict[str, bytes]:
    files = {
        "bin/sh": b"#!/bin/sh\n",
        "etc/passwd": (
            b"root:x:0:0:root:/root:/bin/sh\n"
            b"daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin\n"
            b"ubuntu:x:1000:1000:Ubuntu:/home/ubuntu:/bin/bash\n"
        ),
        "etc/group": (b"root:x:0:\ndaemon:x:1:\nadm:x:4:ubuntu\nubuntu:x:1000:\n"),
        "etc/shadow": (
            b"root:!:0:0:99999:7:::\ndaemon:!:0:0:99999:7:::\nubuntu:!:0:0:99999:7:::\n"
        ),
        "etc/gshadow": (b"root:*::\ndaemon:*::\nadm:*::ubuntu\nubuntu:!::\n"),
        "etc/subuid": b"ubuntu:100000:65536\n",
        "etc/subgid": b"ubuntu:100000:65536\n",
        "usr/share/doc/base-files/copyright": _NOTICE,
    }
    if account_files is not None:
        for path, payload in account_files.items():
            if payload is None:
                files.pop(path, None)
            else:
                files[path] = payload
    for paths in _CAPABILITY_EVIDENCE.values():
        for path in paths:
            files[path] = f"fixture:{path}\n".encode()
    return files


def _first_layer(
    *,
    account_files: dict[str, bytes | None] | None = None,
    attack_path: str | None = None,
    package_version: str = "1.0-1",
) -> list[_LayerMember]:
    package_files = _base_files(account_files)
    package_list = "".join(f"/{path}\n" for path in sorted(package_files)).encode()
    md5sums = "".join(
        f"{_md5sum(payload)}  {path}\n"
        for path, payload in sorted(package_files.items())
    ).encode()
    status = (
        "Package: base-files\n"
        "Status: install ok installed\n"
        f"Version: {package_version}\n"
        "Architecture: amd64\n\n"
    ).encode()
    files = {
        **package_files,
        ".dockerenv": b"container\n",
        "etc/hostname": b"fixture\n",
        "etc/hosts": b"127.0.0.1 fixture\n",
        "etc/machine-id": b"machine\n",
        "etc/resolv.conf": b"nameserver 192.0.2.1\n",
        "old.txt": b"lower\n",
        "opaque/lower.txt": b"lower\n",
        "home/ubuntu/.profile": b"forbidden home\n",
        "root/.cache/tool/cache.bin": b"forbidden cache\n",
        "usr/lib/python3.12/test/test_fixture.py": b"forbidden stdlib test\n",
        "usr/share/perl/5.38/Test/Builder.pm": b"forbidden perl test\n",
        "usr/share/perl5/Build/helper.pm": b"forbidden perl build\n",
        "usr/share/perl5/Control/Tests/check.pm": b"forbidden perl tests\n",
        "usr/share/python-wheels/pip-fixture.whl": b"forbidden wheel\n",
        "usr/lib/python3.12/__pycache__/gone.pyc": b"bytecode",
        "var/cache/fontconfig/cache": b"cache",
        "var/lib/apt/lists/index": b"apt-index",
        "var/lib/dpkg/info/base-files.list": package_list,
        "var/lib/dpkg/info/base-files.md5sums": md5sums,
        "var/lib/dpkg/status": status,
        "var/log/install.log": b"log",
    }
    if attack_path is not None:
        files[attack_path] = b"escape"
    members: list[_LayerMember] = []
    directories: set[str] = set()
    for path in files:
        if path.startswith("/") or ".." in Path(path).parts:
            continue
        parent = Path(path).parent
        while parent.as_posix() != ".":
            directories.add(parent.as_posix())
            parent = parent.parent
    members.extend(
        _LayerMember(path, "directory", mode=0o755) for path in sorted(directories)
    )
    members.extend(
        _LayerMember(
            path,
            "file",
            payload,
            mode=(
                0o755
                if path.startswith(
                    ("bin/", "usr/bin/", "usr/lib/libreoffice/program/"),
                )
                else 0o644
            ),
        )
        for path, payload in sorted(files.items())
    )
    return members


def _second_layer() -> list[_LayerMember]:
    return [
        _LayerMember(".wh.old.txt", "file"),
        _LayerMember("opaque/.wh..wh..opq", "file"),
        _LayerMember("opaque/upper.txt", "file", b"upper\n"),
        _LayerMember(
            "usr/bin/python3",
            "symlink",
            linkname="python3.12",
            mode=0o777,
        ),
        _LayerMember(
            "usr/bin/readelf-copy",
            "hardlink",
            linkname="usr/bin/readelf",
            mode=0o755,
        ),
    ]


def _write_oci(
    path: Path,
    *,
    account_files: dict[str, bytes | None] | None = None,
    attack_path: str | None = None,
    corrupt_layer: bool = False,
    package_version: str = "1.0-1",
) -> str:
    raw_layers = (
        _tar(
            _first_layer(
                account_files=account_files,
                attack_path=attack_path,
                package_version=package_version,
            ),
        ),
        _tar(_second_layer()),
    )
    compressed_layers = tuple(_gzip(layer) for layer in raw_layers)
    layer_digests = tuple(f"sha256:{_sha256(layer)}" for layer in compressed_layers)
    diff_ids = tuple(f"sha256:{_sha256(layer)}" for layer in raw_layers)
    config = _json(
        {
            "architecture": "amd64",
            "config": {"Labels": {"org.opencontainers.image.version": "24.04"}},
            "os": "linux",
            "rootfs": {"diff_ids": list(diff_ids), "type": "layers"},
        },
    )
    config_digest = f"sha256:{_sha256(config)}"
    manifest = _json(
        {
            "config": {
                "digest": config_digest,
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "size": len(config),
            },
            "layers": [
                {
                    "digest": digest,
                    "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "size": len(layer),
                }
                for digest, layer in zip(layer_digests, compressed_layers, strict=True)
            ],
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "schemaVersion": 2,
        },
    )
    manifest_digest = f"sha256:{_sha256(manifest)}"
    index = _json(
        {
            "manifests": [
                {
                    "digest": manifest_digest,
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "size": len(manifest),
                },
            ],
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "schemaVersion": 2,
        },
    )
    blobs = {
        manifest_digest.removeprefix("sha256:"): manifest,
        config_digest.removeprefix("sha256:"): config,
        **{
            digest.removeprefix("sha256:"): (
                layer + b"tampered" if corrupt_layer and index == 0 else layer
            )
            for index, (digest, layer) in enumerate(
                zip(layer_digests, compressed_layers, strict=True),
            )
        },
    }
    with tarfile.open(path, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for directory in ("blobs", "blobs/sha256"):
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for name, payload in (
            ("index.json", index),
            ("oci-layout", b'{"imageLayoutVersion":"1.0.0"}'),
            *(
                (f"blobs/sha256/{name}", payload)
                for name, payload in sorted(blobs.items())
            ),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return manifest_digest


def _write_fixture(
    root: Path,
    *,
    account_files: dict[str, bytes | None] | None = None,
    attack_path: str | None = None,
    corrupt_layer: bool = False,
    notice_path: str = "usr/share/doc/base-files/copyright",
    package_version: str = "1.0-1",
) -> _Fixture:
    root.mkdir(parents=True)
    archive = root / "image.tar"
    manifest_digest = _write_oci(
        archive,
        account_files=account_files,
        attack_path=attack_path,
        corrupt_layer=corrupt_layer,
        package_version=package_version,
    )
    repository_index = root / "repository-index.txt"
    repository_index.write_bytes(b"fixture repository snapshot\n")
    package_lock = {
        "architecture": "amd64",
        "capabilities": [
            {"evidence": evidence, "name": name}
            for name, evidence in sorted(_CAPABILITY_EVIDENCE.items())
        ],
        "generated_files": [],
        "oci_manifest_digest": manifest_digest,
        "packages": [
            {
                "architecture": "amd64",
                "deb_path": None,
                "deb_sha256": None,
                "license": "LicenseRef-Fixture-Package",
                "name": "base-files",
                "notice_path": notice_path,
                "notice_target": "base-files-amd64.copyright",
                "source_kind": "oci-layer",
                "version": package_version,
            },
        ],
        "recipe_version": "ubuntu-oci-deb-v1",
        "repository_indices": [
            {
                "path": repository_index.name,
                "sha256": _sha256(repository_index.read_bytes()),
            },
        ],
        "schema_version": 1,
        "shared_files": [],
    }
    lock = root / "package-lock.json"
    lock.write_bytes(_json(package_lock))
    return _Fixture(root=root, archive=archive, lock=lock)


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): _sha256(path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _tar_payload(path: Path, member_name: str) -> bytes:
    with tarfile.open(path, mode="r:gz") as archive:
        extracted = archive.extractfile(member_name)
        assert extracted is not None
        return extracted.read()


def _write_deb(
    root: Path,
    *,
    name: str,
    version: str,
) -> Path:
    package_root = root / f"{name}-{version}"
    control_root = package_root / "DEBIAN"
    control_root.mkdir(parents=True)
    (control_root / "control").write_text(
        (
            f"Package: {name}\n"
            f"Version: {version}\n"
            "Architecture: amd64\n"
            "Maintainer: Fixture <fixture@example.invalid>\n"
            "Description: controlled base fixture\n"
        ),
        encoding="utf-8",
    )
    data = package_root / "usr/share/fixture"
    data.mkdir(parents=True)
    (data / name).write_text("fixture\n", encoding="utf-8")
    output = root / f"{name}_{version}_amd64.deb"
    subprocess.run(  # noqa: S603 — 固定系统 dpkg-deb 与测试临时路径
        ["/usr/bin/dpkg-deb", "--build", str(package_root), str(output)],
        check=True,
        capture_output=True,
    )
    return output


@dataclass(frozen=True, slots=True)
class _LibllvmFixture:
    library: Path
    entries: dict[PurePosixPath, base_rootfs_module._TreeEntry]
    owners: dict[PurePosixPath, str]
    package: base_rootfs_module.LockedPackage


def _make_libllvm_fixture(
    root: Path,
    *,
    search_path: str = "$ORIGIN/../lib",
    version: str = "1:20.1.2-0ubuntu1~24.04.3",
    use_rpath: bool = False,
) -> _LibllvmFixture:
    source = root / "fixture.c"
    library = root / "libLLVM.so.20.1"
    notice = root / "copyright"
    source.write_text("int docrestore_fixture(void) { return 48; }\n", encoding="utf-8")
    notice.write_bytes(_NOTICE)
    linker_flags = [f"-Wl,-rpath,{search_path}"]
    if use_rpath:
        linker_flags.append("-Wl,--disable-new-dtags")
    subprocess.run(  # noqa: S603 — 固定系统 GCC 生成最小 ELF fixture
        [
            str(_GCC),
            "-shared",
            "-fPIC",
            *linker_flags,
            "-o",
            str(library),
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    library_path = PurePosixPath(
        "usr/lib/x86_64-linux-gnu/libLLVM.so.20.1",
    )
    notice_path = PurePosixPath("usr/share/doc/libllvm20/copyright")
    owner = "dpkg:libllvm20:amd64"
    entries = {
        library_path: base_rootfs_module._TreeEntry(
            path=library_path,
            kind="file",
            payload=library,
            linkname="",
            mode=0o644,
            origin="fixture",
        ),
        notice_path: base_rootfs_module._TreeEntry(
            path=notice_path,
            kind="file",
            payload=notice,
            linkname="",
            mode=0o644,
            origin="fixture",
        ),
    }
    package = base_rootfs_module.LockedPackage.model_validate(
        {
            "architecture": "amd64",
            "deb_path": "debs/libllvm20.deb",
            "deb_sha256": (
                "f018e71c72c7a4742fb1aff9dc98b45586f42e6ea464d4918af7e3772b7f0658"
            ),
            "license": "LicenseRef-Fixture-Package",
            "name": "libllvm20",
            "notice_path": notice_path.as_posix(),
            "notice_target": "libllvm20-amd64.copyright",
            "source_kind": "deb",
            "version": version,
        },
    )
    return _LibllvmFixture(
        library=library,
        entries=entries,
        owners={library_path: owner, notice_path: owner},
        package=package,
    )


def _lock_generation_spec(
    root: Path,
    *,
    final_version: str,
    deb_version: str,
) -> ControlledBaseLockSpec:
    custom = root / "custom-oci.tar"
    base = root / "base-oci.tar"
    _write_oci(custom, package_version=final_version)
    _write_oci(base, package_version="1.0-1")
    deb = _write_deb(root, name="base-files", version=deb_version)
    checksums = root / "debs.sha256"
    checksums.write_text(
        f"{_sha256(deb.read_bytes())}  /bundle/{deb.name}\n",
        encoding="utf-8",
    )
    repository_index = root / "Packages.snapshot"
    repository_index.write_text("fixture Packages snapshot\n", encoding="utf-8")
    return ControlledBaseLockSpec(
        source_root=root,
        oci_archive=custom,
        base_oci_archive=base,
        deb_checksums=checksums,
        deb_root=root,
        deb_manifest_prefix="/bundle",
        repository_indices=(repository_index,),
        target=root / "generated-package-lock.json",
        architecture="amd64",
        source_date_epoch=_EPOCH,
    )


def test_materializer_is_deterministic_and_emits_v2_fragment(tmp_path: Path) -> None:
    fixture_a = _write_fixture(tmp_path / "source-a")
    fixture_b = _write_fixture(tmp_path / "source-b")

    result_a = build_controlled_base(fixture_a.spec(tmp_path / "output-a"))
    result_b = build_controlled_base(fixture_b.spec(tmp_path / "output-b"))

    assert result_a.base_rootfs_sha256 == result_b.base_rootfs_sha256
    assert _tree_hashes(result_a.target) == _tree_hashes(result_b.target)
    fragment = json.loads(result_a.provenance_path.read_text())
    RootfsProvenance.model_validate(fragment)
    assert fragment["schema_version"] == 2
    assert fragment["base_build"]["base_rootfs_sha256"] == result_a.base_rootfs_sha256
    assert fragment["base_build"]["capabilities"] == sorted(_CAPABILITY_EVIDENCE)
    assert fragment["base_build"]["packages"][0]["source_kind"] == "oci-layer"
    assert fragment["base_build"]["packages"][0]["deb_sha256"] is None
    assert (result_a.target / BASE_BUILD_LOCK_FILENAME).is_file()
    assert (result_a.target / BASE_ROOTFS_FILENAME).is_file()
    assert (result_a.target / BASE_PROVENANCE_FILENAME).is_file()


def test_reserved_ubuntu_account_cleanup_is_complete_and_provenanced(
    tmp_path: Path,
) -> None:
    fixture = _write_fixture(tmp_path / "source")
    result = build_controlled_base(fixture.spec(tmp_path / "output"))

    expected = {
        "etc/passwd": (
            b"root:x:0:0:root:/root:/bin/sh\n"
            b"daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin\n"
        ),
        "etc/group": b"root:x:0:\ndaemon:x:1:\nadm:x:4:\n",
        "etc/shadow": (b"root:!:0:0:99999:7:::\ndaemon:!:0:0:99999:7:::\n"),
        "etc/gshadow": b"root:*::\ndaemon:*::\nadm:*::\n",
        "etc/subuid": b"",
        "etc/subgid": b"",
    }
    actual = {path: _tar_payload(result.base_rootfs_path, path) for path in expected}
    assert actual == expected
    assert all(b"ubuntu" not in payload for payload in actual.values())
    assert b":1000:" not in actual["etc/passwd"]
    assert b":1000:" not in actual["etc/group"]

    fragment = json.loads(result.provenance_path.read_text())
    files = {item["path"]: item for item in fragment["files"]}
    for path, payload in actual.items():
        assert files[path]["sha256"] == _sha256(payload)
        assert files[path]["owner"] == "dpkg:base-files:amd64"
    package_rows = sorted(
        (
            item["path"].encode()
            + b"\0"
            + item["kind"].encode()
            + b"\0"
            + item["sha256"].encode()
            + b"\n"
        )
        for item in fragment["files"]
        if item["owner"] == "dpkg:base-files:amd64"
    )
    installed_tree = hashlib.sha256(b"".join(package_rows)).hexdigest()
    assert (
        fragment["base_build"]["packages"][0]["installed_tree_sha256"] == installed_tree
    )
    build_lock = json.loads(result.build_lock_path.read_text())
    assert (
        build_lock["base_build"]["packages"][0]["installed_tree_sha256"]
        == installed_tree
    )


def test_reserved_account_cleanup_accepts_absent_optional_account_files(
    tmp_path: Path,
) -> None:
    fixture = _write_fixture(
        tmp_path / "source",
        account_files={
            "etc/gshadow": None,
            "etc/subgid": None,
            "etc/subuid": None,
        },
    )
    result = build_controlled_base(fixture.spec(tmp_path / "output"))

    with tarfile.open(result.base_rootfs_path, mode="r:gz") as archive:
        names = set(archive.getnames())
    assert {"etc/gshadow", "etc/subgid", "etc/subuid"}.isdisjoint(names)
    assert b"ubuntu" not in _tar_payload(result.base_rootfs_path, "etc/passwd")
    assert b"ubuntu" not in _tar_payload(result.base_rootfs_path, "etc/group")


@pytest.mark.parametrize(
    ("account_files", "message"),
    [
        pytest.param(
            {"etc/passwd": b"root:x:0:0:root:/root\n"},
            "字段数无效",
            id="malformed-passwd-fields",
        ),
        pytest.param(
            {
                "etc/passwd": (
                    _base_files()["etc/passwd"]
                    + b"ubuntu:x:1000:1000:duplicate:/home/ubuntu:/bin/sh\n"
                ),
            },
            "身份名重复",
            id="duplicate-reserved-user",
        ),
        pytest.param(
            {
                "etc/passwd": (
                    b"root:x:0:0:root:/root:/bin/sh\n"
                    b"daemon:x:1000:1:daemon:/usr/sbin:/usr/sbin/nologin\n"
                    b"ubuntu:x:1000:1000:Ubuntu:/home/ubuntu:/bin/bash\n"
                ),
            },
            "非 ubuntu 身份占用",
            id="other-user-owns-reserved-uid",
        ),
        pytest.param(
            {
                "etc/group": _base_files()["etc/group"].replace(
                    b"ubuntu\n", b"ubuntu,ubuntu\n"
                )
            },
            "成员无效或重复",
            id="duplicate-supplementary-member",
        ),
        pytest.param(
            {
                "etc/gshadow": _base_files()["etc/gshadow"].replace(
                    b"adm:*::ubuntu", b"adm:*::"
                )
            },
            "group 与 gshadow 成员不一致",
            id="gshadow-member-mismatch",
        ),
        pytest.param(
            {"etc/subuid": b"ubuntu:100000:65536\nubuntu:100000:65536\n"},
            "subordinate range 重复",
            id="duplicate-subuid-range",
        ),
        pytest.param(
            {"etc/subgid": b"ubuntu:200000:65536\n"},
            "subuid/subgid range 不一致",
            id="subordinate-range-mismatch",
        ),
        pytest.param(
            {"etc/shadow": b"root:!:0:0:99999:7:::\n"},
            "passwd 与 shadow 身份集合不一致",
            id="missing-shadow-identities",
        ),
        pytest.param(
            {"etc/passwd": _base_files()["etc/passwd"].rstrip(b"\n")},
            "规范 LF 文本",
            id="missing-final-newline",
        ),
    ],
)
def test_reserved_account_cleanup_rejects_malformed_or_inconsistent_inputs(
    tmp_path: Path,
    account_files: dict[str, bytes | None],
    message: str,
) -> None:
    fixture = _write_fixture(
        tmp_path / "source",
        account_files=account_files,
    )

    with pytest.raises(ControlledBaseError, match=message):
        build_controlled_base(fixture.spec(tmp_path / "output"))


@pytest.mark.skipif(not _GCC.is_file(), reason="ELF fixture 需要系统 GCC")
def test_removes_only_locked_libllvm_stale_runpath_and_rehashes_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_libllvm_fixture(tmp_path)
    before = fixture.library.read_bytes()
    before_hash = _sha256(before)
    monkeypatch.setattr(
        base_rootfs_module,
        "_LIBLLVM_ORIGINAL_SHA256",
        before_hash,
    )

    base_rootfs_module._remove_locked_libllvm_stale_runpath(
        fixture.entries,
        fixture.owners,
        (fixture.package,),
    )

    after = fixture.library.read_bytes()
    assert len(after) == len(before)
    assert after != before
    assert b"$ORIGIN/../lib" not in after
    dynamic = subprocess.run(  # noqa: S603 — 固定 readelf 只读复核测试 ELF
        ["/usr/bin/readelf", "--wide", "--dynamic", str(fixture.library)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout
    assert "RUNPATH" not in dynamic
    assert "RPATH" not in dynamic

    package_lock = base_rootfs_module.ControlledBasePackageLock.model_validate(
        {
            "architecture": "amd64",
            "capabilities": [
                {"evidence": evidence, "name": name}
                for name, evidence in sorted(_CAPABILITY_EVIDENCE.items())
            ],
            "generated_files": [],
            "oci_manifest_digest": f"sha256:{'0' * 64}",
            "packages": [fixture.package.model_dump(mode="json")],
            "recipe_version": "ubuntu-oci-deb-v1",
            "repository_indices": [{"path": "index", "sha256": "0" * 64}],
            "schema_version": 1,
            "shared_files": [],
        },
    )
    audit = base_rootfs_module._package_audits(
        fixture.entries,
        fixture.owners,
        package_lock,
    )[0]
    rows = []
    for path, owner in fixture.owners.items():
        assert owner == "dpkg:libllvm20:amd64"
        entry = fixture.entries[path]
        path_bytes = path.as_posix().encode()
        rows.append(
            (
                path_bytes,
                path_bytes
                + b"\0"
                + entry.kind.encode()
                + b"\0"
                + base_rootfs_module._entry_sha256(entry).encode()
                + b"\n",
            ),
        )
    expected_tree = hashlib.sha256(
        b"".join(row for _path, row in sorted(rows)),
    ).hexdigest()
    assert audit.installed_tree_sha256 == expected_tree
    assert base_rootfs_module._entry_sha256(
        fixture.entries[base_rootfs_module._LIBLLVM_PATH],
    ) == _sha256(after)


@pytest.mark.skipif(not _GCC.is_file(), reason="ELF fixture 需要系统 GCC")
def test_rejects_locked_libllvm_wrong_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_libllvm_fixture(tmp_path)
    monkeypatch.setattr(
        base_rootfs_module,
        "_LIBLLVM_ORIGINAL_SHA256",
        _sha256(fixture.library.read_bytes()),
    )
    entry = fixture.entries.pop(base_rootfs_module._LIBLLVM_PATH)
    fixture.owners.pop(base_rootfs_module._LIBLLVM_PATH)
    wrong_path = PurePosixPath("usr/lib/x86_64-linux-gnu/libLLVM.so.20.2")
    fixture.entries[wrong_path] = entry
    fixture.owners[wrong_path] = "dpkg:libllvm20:amd64"

    with pytest.raises(ControlledBaseError, match="固定 ELF 路径缺失"):
        base_rootfs_module._remove_locked_libllvm_stale_runpath(
            fixture.entries,
            fixture.owners,
            (fixture.package,),
        )


@pytest.mark.skipif(not _GCC.is_file(), reason="ELF fixture 需要系统 GCC")
def test_rejects_locked_libllvm_wrong_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_libllvm_fixture(tmp_path)
    monkeypatch.setattr(
        base_rootfs_module,
        "_LIBLLVM_ORIGINAL_SHA256",
        _sha256(fixture.library.read_bytes()),
    )
    fixture.owners[base_rootfs_module._LIBLLVM_PATH] = "dpkg:llvm-other:amd64"

    with pytest.raises(ControlledBaseError, match="owner 漂移"):
        base_rootfs_module._remove_locked_libllvm_stale_runpath(
            fixture.entries,
            fixture.owners,
            (fixture.package,),
        )


@pytest.mark.skipif(not _GCC.is_file(), reason="ELF fixture 需要系统 GCC")
def test_rejects_locked_libllvm_wrong_original_hash(tmp_path: Path) -> None:
    fixture = _make_libllvm_fixture(tmp_path)

    with pytest.raises(ControlledBaseError, match="原始 SHA-256 漂移"):
        base_rootfs_module._remove_locked_libllvm_stale_runpath(
            fixture.entries,
            fixture.owners,
            (fixture.package,),
        )


@pytest.mark.skipif(not _GCC.is_file(), reason="ELF fixture 需要系统 GCC")
def test_rejects_locked_libllvm_wrong_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_libllvm_fixture(tmp_path, version="1:20.1.2-0ubuntu1~24.04.4")
    monkeypatch.setattr(
        base_rootfs_module,
        "_LIBLLVM_ORIGINAL_SHA256",
        _sha256(fixture.library.read_bytes()),
    )

    with pytest.raises(ControlledBaseError, match="package/deb 身份漂移"):
        base_rootfs_module._remove_locked_libllvm_stale_runpath(
            fixture.entries,
            fixture.owners,
            (fixture.package,),
        )


@pytest.mark.skipif(not _GCC.is_file(), reason="ELF fixture 需要系统 GCC")
@pytest.mark.parametrize(
    ("search_path", "use_rpath", "message"),
    [
        pytest.param("$ORIGIN", False, "search item 漂移", id="wrong-runpath"),
        pytest.param(
            "$ORIGIN/../lib",
            True,
            "RPATH/RUNPATH 身份漂移",
            id="rpath-instead-of-runpath",
        ),
    ],
)
def test_rejects_locked_libllvm_wrong_search_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    search_path: str,
    use_rpath: bool,
    message: str,
) -> None:
    fixture = _make_libllvm_fixture(
        tmp_path,
        search_path=search_path,
        use_rpath=use_rpath,
    )
    before = fixture.library.read_bytes()
    monkeypatch.setattr(
        base_rootfs_module,
        "_LIBLLVM_ORIGINAL_SHA256",
        _sha256(before),
    )

    with pytest.raises(ControlledBaseError, match=message):
        base_rootfs_module._remove_locked_libllvm_stale_runpath(
            fixture.entries,
            fixture.owners,
            (fixture.package,),
        )
    assert fixture.library.read_bytes() == before


def test_generates_lock_and_classifies_increment_as_exact_deb(tmp_path: Path) -> None:
    root = tmp_path / "source"
    root.mkdir()
    spec = _lock_generation_spec(
        root,
        final_version="2.0-1",
        deb_version="2.0-1",
    )

    result = generate_controlled_base_package_lock(spec)

    assert result.package_count == 1
    assert result.deb_package_count == 1
    assert result.oci_package_count == 0
    lock = json.loads(result.path.read_text())
    assert lock["packages"][0]["source_kind"] == "deb"
    assert lock["packages"][0]["deb_sha256"] == _sha256(
        (root / lock["packages"][0]["deb_path"]).read_bytes(),
    )
    assert lock["capabilities"][1]["name"] == "fonts"
    assert lock["capabilities"][1]["evidence"] == [
        "usr/share/fonts/truetype/fixture.ttf",
    ]
    build_result = build_controlled_base(
        ControlledBaseSpec(
            source_root=root,
            oci_archive=spec.oci_archive,
            package_lock=result.path,
            target=tmp_path / "output",
            source_date_epoch=_EPOCH,
        ),
    )
    assert build_result.base_rootfs_path.is_file()


def test_lock_generator_does_not_overwrite_concurrent_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """物化期间出现的 package lock target 必须作为并发胜者保留。"""
    root = tmp_path / "source"
    root.mkdir()
    spec = _lock_generation_spec(
        root,
        final_version="2.0-1",
        deb_version="2.0-1",
    )
    winner = b"concurrent winner\n"

    def publish_after_winner(
        path: Path,
        payload: bytes,
        *,
        mode: int = 0o644,
        mtime: int | None = None,
    ) -> None:
        path.write_bytes(winner)
        write_bytes_noreplace(path, payload, mode=mode, mtime=mtime)

    monkeypatch.setattr(
        base_rootfs_module,
        "write_bytes_noreplace",
        publish_after_winner,
    )

    with pytest.raises(ControlledBaseError, match="构建期间已存在"):
        generate_controlled_base_package_lock(spec)

    assert spec.target.read_bytes() == winner
    assert not tuple(spec.target.parent.glob(f".{spec.target.name}.tmp-*"))


def test_lock_generator_computes_result_digest_before_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """package lock 发布后不得再执行可前移的大 payload 摘要。"""
    root = tmp_path / "source"
    root.mkdir()
    spec = _lock_generation_spec(
        root,
        final_version="2.0-1",
        deb_version="2.0-1",
    )
    original_sha256_bytes = base_rootfs_module._sha256_bytes

    def reject_postpublish_hash(payload: bytes) -> str:
        if spec.target.exists():
            raise OSError("postpublish package-lock hash must not run")
        return original_sha256_bytes(payload)

    monkeypatch.setattr(
        base_rootfs_module,
        "_sha256_bytes",
        reject_postpublish_hash,
    )

    result = generate_controlled_base_package_lock(spec)

    assert result.sha256 == _sha256(result.path.read_bytes())


def test_lock_generator_child_enoent_during_cleanup_prevents_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """package-lock scratch 子项 ENOENT 必须阻止 target 发布。"""
    root = tmp_path / "source"
    root.mkdir()
    spec = _lock_generation_spec(
        root,
        final_version="2.0-1",
        deb_version="2.0-1",
    )
    original_rmtree = _patch_rmtree_child_enoent(
        monkeypatch,
        lambda candidate: candidate.name.startswith(".docrestore-base-lock-"),
    )

    with pytest.raises(
        ControlledBaseError,
        match="无法清理package lock私有临时目录",
    ) as caught:
        generate_controlled_base_package_lock(spec)

    cleanup_failure = caught.value.__cause__
    assert isinstance(cleanup_failure, FileNotFoundError)
    assert not spec.target.exists()
    residues = tuple(root.glob(".docrestore-base-lock-*"))
    assert len(residues) == 1
    original_rmtree(residues[0])


def test_lock_generator_rejects_increment_without_exact_deb(tmp_path: Path) -> None:
    root = tmp_path / "source"
    root.mkdir()
    spec = _lock_generation_spec(
        root,
        final_version="2.0-1",
        deb_version="9.0-1",
    )

    with pytest.raises(ControlledBaseError, match="缺少精确 deb"):
        generate_controlled_base_package_lock(spec)


def test_whiteout_cleanup_and_hardlink_materialisation(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "source")
    result = build_controlled_base(fixture.spec(tmp_path / "output"))

    with tarfile.open(result.base_rootfs_path, mode="r:gz") as archive:
        members = {member.name: member for member in archive}
        assert "old.txt" not in members
        assert "opaque/lower.txt" not in members
        assert "opaque/upper.txt" in members
        assert "etc/hosts" not in members
        assert "etc/resolv.conf" not in members
        assert "etc/machine-id" not in members
        assert "home" not in members
        assert "root" not in members
        assert "usr/lib/python3.12/test" not in members
        assert "usr/share/python-wheels" not in members
        assert "usr/lib/python3.12/__pycache__/gone.pyc" not in members
        assert "var/cache/fontconfig/cache" not in members
        assert "var/lib/apt/lists/index" not in members
        assert "var/log/install.log" not in members
        assert members["usr/bin/readelf-copy"].isfile()
        assert members["usr/bin/python3"].issym()
        assert all(member.uid == 0 and member.gid == 0 for member in members.values())
        assert all(member.mtime == _EPOCH for member in members.values())
        assert all(
            not is_forbidden_rootfs_path(
                PurePosixPath(member.name),
                is_directory=member.isdir(),
            )
            for member in members.values()
        )

    fragment = json.loads(result.provenance_path.read_text())
    removed_paths = set(fragment["base_build"]["removed_paths"])
    assert {
        "home",
        "home/ubuntu",
        "home/ubuntu/.profile",
        "root/.cache/tool/cache.bin",
        "usr/lib/python3.12/test/test_fixture.py",
        "usr/share/perl/5.38/Test/Builder.pm",
        "usr/share/perl5/Build/helper.pm",
        "usr/share/perl5/Control/Tests/check.pm",
        "usr/share/python-wheels/pip-fixture.whl",
    }.issubset(removed_paths)


def test_rejects_descriptor_hash_tampering(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "source", corrupt_layer=True)

    with pytest.raises(ControlledBaseError, match="descriptor"):
        build_controlled_base(fixture.spec(tmp_path / "output"))


@pytest.mark.parametrize("attack", ["../escape", "/absolute", "safe/../../escape"])
def test_rejects_layer_path_escape(tmp_path: Path, attack: str) -> None:
    fixture = _write_fixture(tmp_path / "source", attack_path=attack)

    with pytest.raises(ControlledBaseError, match="路径"):
        build_controlled_base(fixture.spec(tmp_path / "output"))


def test_rejects_missing_package_notice(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "source", notice_path="missing/copyright")

    with pytest.raises(ControlledBaseError, match="guest path 缺失"):
        build_controlled_base(fixture.spec(tmp_path / "output"))


def test_rejects_unmatched_shared_owner_rule(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "source")
    lock = json.loads(fixture.lock.read_text())
    lock["shared_files"] = [
        {"owner": "dpkg:base-files:amd64", "path": "opaque/upper.txt"},
    ]
    fixture.lock.write_bytes(_json(lock))

    with pytest.raises(ControlledBaseError, match="shared file"):
        build_controlled_base(fixture.spec(tmp_path / "output"))


def test_both_base_entrypoints_reject_relative_source_root_before_resolve(
    tmp_path: Path,
) -> None:
    """物化与 lock 生成都不能让 resolve 把相对来源根洗成绝对路径。"""
    fixture = _write_fixture(tmp_path / "base-source")
    lock_root = tmp_path / "lock-source"
    lock_root.mkdir()
    lock_spec = _lock_generation_spec(
        lock_root,
        final_version="1.0-2",
        deb_version="1.0-2",
    )

    with pytest.raises(ControlledBaseError, match="source_root 必须是绝对"):
        build_controlled_base(
            replace(fixture.spec(tmp_path / "base-output"), source_root=Path(".")),
        )
    with pytest.raises(ControlledBaseError, match="source_root 必须是绝对"):
        generate_controlled_base_package_lock(
            replace(lock_spec, source_root=Path(".")),
        )


def test_both_base_entrypoints_reject_symlinked_source_root(
    tmp_path: Path,
) -> None:
    """叶节点或祖先 symlink 都必须在 resolve 丢失链接身份前被拒绝。"""
    fixture = _write_fixture(tmp_path / "base-source")
    base_link = tmp_path / "base-link"
    base_link.symlink_to(fixture.root, target_is_directory=True)
    lock_parent = tmp_path / "lock-parent"
    lock_root = lock_parent / "lock-source"
    lock_root.mkdir(parents=True)
    lock_spec = _lock_generation_spec(
        lock_root,
        final_version="1.0-2",
        deb_version="1.0-2",
    )
    lock_parent_link = tmp_path / "lock-parent-link"
    lock_parent_link.symlink_to(lock_parent, target_is_directory=True)
    lock_link = lock_parent_link / lock_root.name

    with pytest.raises(ControlledBaseError, match="不得经过 symlink"):
        build_controlled_base(
            replace(fixture.spec(tmp_path / "base-output"), source_root=base_link),
        )
    with pytest.raises(ControlledBaseError, match="不得经过 symlink"):
        generate_controlled_base_package_lock(
            replace(lock_spec, source_root=lock_link),
        )


def test_failed_controlled_base_replace_preserves_existing_empty_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发布失败不能先删除调用方已有的空 target。"""
    staging = tmp_path / "staging"
    target = tmp_path / "target"
    staging.mkdir()
    target.mkdir()

    def fail_replace(_source: Path, _target: Path) -> None:
        raise OSError("fixture replace failure")

    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.os.replace",
        fail_replace,
    )
    with pytest.raises(ControlledBaseError, match="无法原子发布"):
        base_rootfs_module._finalise_target(staging, target)

    assert target.is_dir()
    assert not tuple(target.iterdir())
    assert staging.is_dir()


def test_controlled_base_interrupt_cleans_partial_temporary_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl-C/SystemExit 都保留原中断，且不留下部分 base 临时目录。"""
    fixture = _write_fixture(tmp_path / "source")

    for index, interruption in enumerate((KeyboardInterrupt(), SystemExit(17))):
        target = tmp_path / f"output-{index}"

        def interrupt_materialisation(
            _archive_path: Path,
            scratch: Path,
            *,
            architecture: str,
            expected_manifest_digest: str | None,
            _interruption: BaseException = interruption,
        ) -> None:
            del architecture, expected_manifest_digest
            (scratch.parent / "partial-base.tar").write_bytes(b"partial")
            raise _interruption

        monkeypatch.setattr(
            base_rootfs_module,
            "_materialise_oci",
            interrupt_materialisation,
        )
        with pytest.raises((KeyboardInterrupt, SystemExit)) as raised:
            build_controlled_base(fixture.spec(target))

        assert raised.value is interruption
        assert not target.exists()
        assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_controlled_base_interrupt_during_temp_creation_cleans_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """私有目录创建后立即中断也必须进入同一 cleanup 边界。"""
    fixture = _write_fixture(tmp_path / "source")
    target = tmp_path / "output"
    interruption = KeyboardInterrupt()
    original_mkdir = Path.mkdir

    def mkdir_then_interrupt(
        path: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        original_mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)
        if path.parent == tmp_path and path.name.startswith(f".{target.name}.tmp-"):
            raise interruption

    monkeypatch.setattr(Path, "mkdir", mkdir_then_interrupt)

    with pytest.raises(KeyboardInterrupt) as caught:
        build_controlled_base(fixture.spec(target))

    assert caught.value is interruption
    assert not target.exists()
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_controlled_base_interrupt_preserves_primary_when_cleanup_is_interrupted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """外层目录清理再中断时，保留原始 BaseException 与运维信号。"""
    fixture = _write_fixture(tmp_path / "source")
    target = tmp_path / "output"
    interruption = KeyboardInterrupt()
    original_rmtree: Callable[..., None] = shutil.rmtree

    def interrupt_materialisation(
        _archive_path: Path,
        _scratch: Path,
        *,
        architecture: str,
        expected_manifest_digest: str | None,
    ) -> None:
        del architecture, expected_manifest_digest
        raise interruption

    def interrupt_outer_cleanup(
        path: str | Path,
        *args: object,
        **kwargs: object,
    ) -> None:
        candidate = Path(path)
        if candidate.parent == tmp_path and candidate.name.startswith(
            f".{target.name}.tmp-",
        ):
            raise SystemExit(23)
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(
        base_rootfs_module,
        "_materialise_oci",
        interrupt_materialisation,
    )
    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.shutil.rmtree",
        interrupt_outer_cleanup,
    )

    with pytest.raises(KeyboardInterrupt) as caught:
        build_controlled_base(fixture.spec(target))

    assert caught.value is interruption
    assert caught.value.__notes__ == [
        "受控 base 中断后的临时目录清理未完全成功",
    ]
    residues = tuple(tmp_path.glob(f".{target.name}.tmp-*"))
    assert len(residues) == 1
    original_rmtree(residues[0])


def test_controlled_base_inner_cleanup_preserves_primary_interrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """materializer scratch 清理失败不得改写 body 的原始中断。"""
    fixture = _write_fixture(tmp_path / "source")
    target = tmp_path / "output"
    interruption = KeyboardInterrupt()
    original_rmtree: Callable[..., None] = shutil.rmtree

    def interrupt_materialisation(
        _archive_path: Path,
        _scratch: Path,
        *,
        architecture: str,
        expected_manifest_digest: str | None,
    ) -> None:
        del architecture, expected_manifest_digest
        raise interruption

    def fail_inner_cleanup(
        path: str | Path,
        *args: object,
        **kwargs: object,
    ) -> None:
        candidate = Path(path)
        if candidate.name.startswith(".docrestore-base-materializer-"):
            raise OSError("fixture inner cleanup failure")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(
        base_rootfs_module,
        "_materialise_oci",
        interrupt_materialisation,
    )
    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.shutil.rmtree",
        fail_inner_cleanup,
    )

    with pytest.raises(KeyboardInterrupt) as caught:
        build_controlled_base(fixture.spec(target))

    assert caught.value is interruption
    assert caught.value.__notes__ == [
        "受控 base 物化中断后的私有临时目录清理未完全成功",
    ]
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_controlled_base_child_enoent_during_inner_cleanup_prevents_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """子项 ENOENT 不能冒充整个 materializer scratch 已清理。"""
    fixture = _write_fixture(tmp_path / "source")
    target = tmp_path / "output"
    _patch_rmtree_child_enoent(
        monkeypatch,
        lambda candidate: candidate.name.startswith(
            ".docrestore-base-materializer-",
        ),
    )

    with pytest.raises(
        ControlledBaseError,
        match="无法清理受控 base 物化私有临时目录",
    ) as caught:
        build_controlled_base(fixture.spec(target))

    cleanup_failure = caught.value.__cause__
    assert isinstance(cleanup_failure, FileNotFoundError)
    assert not target.exists()
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_owned_tree_cleanup_ignores_enoent_only_after_root_disappears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """递归清理报 ENOENT 后，顶层确实消失才可视为幂等成功。"""
    root = tmp_path / "scratch"
    root.mkdir()
    (root / "payload").write_bytes(b"fixture")
    original_rmtree: Callable[..., None] = shutil.rmtree

    def remove_root_then_report_enoent(
        path: str | Path,
        *args: object,
        **kwargs: object,
    ) -> None:
        candidate = Path(path)
        original_rmtree(path, *args, **kwargs)
        raise FileNotFoundError(
            errno.ENOENT,
            "fixture root disappeared during recursive cleanup",
            str(candidate),
        )

    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.shutil.rmtree",
        remove_root_then_report_enoent,
    )

    base_rootfs_module._rmtree_owned_tree(root)

    assert not root.exists()


def test_private_scratch_interrupt_after_mkdir_enters_cleanup_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mkdir 返回与 yield 之间的中断也必须清理由本轮创建的 scratch。"""
    interruption = KeyboardInterrupt()
    original_mkdir = Path.mkdir
    armed = False

    def arm_after_mkdir(
        path: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        nonlocal armed
        original_mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)
        if path.parent == tmp_path and path.name.startswith(".gap-"):
            armed = True

    def interrupt_next_helper_line(
        frame: object,
        event: str,
        argument: object,
    ) -> object:
        nonlocal armed
        del argument
        if (
            armed
            and event == "line"
            and getattr(
                getattr(frame, "f_code", None),
                "co_name",
                None,
            ) == "_private_scratch_directory"
        ):
            armed = False
            sys.settrace(None)
            raise interruption
        return interrupt_next_helper_line

    monkeypatch.setattr(Path, "mkdir", arm_after_mkdir)
    residues: tuple[Path, ...] = ()
    try:
        sys.settrace(interrupt_next_helper_line)  # type: ignore[arg-type]
        with pytest.raises(KeyboardInterrupt) as caught:
            with base_rootfs_module._private_scratch_directory(
                tmp_path,
                prefix="gap-",
                label="fixture",
            ):
                pytest.fail("中断应发生在进入 body 前")
        residues = tuple(tmp_path.glob(".gap-*"))
    finally:
        sys.settrace(None)
        for residue in tmp_path.glob(".gap-*"):
            shutil.rmtree(residue)

    assert caught.value is interruption
    assert not residues


def test_private_scratch_cleanup_ignores_ambient_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正常 body 不得把调用者正处理的外层异常当成 primary。"""
    ambient = KeyboardInterrupt()
    original_rmtree: Callable[..., None] = shutil.rmtree

    def fail_cleanup(
        path: str | Path,
        *args: object,
        **kwargs: object,
    ) -> None:
        candidate = Path(path)
        if candidate.name.startswith(".ambient-"):
            raise OSError("fixture cleanup failure")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.shutil.rmtree",
        fail_cleanup,
    )

    try:
        raise ambient
    except KeyboardInterrupt:
        with pytest.raises(
            ControlledBaseError,
            match="无法清理fixture私有临时目录",
        ):
            with base_rootfs_module._private_scratch_directory(
                tmp_path,
                prefix="ambient-",
                label="fixture",
            ):
                pass

    assert not hasattr(ambient, "__notes__")
    residues = tuple(tmp_path.glob(".ambient-*"))
    assert len(residues) == 1
    original_rmtree(residues[0])


@pytest.mark.parametrize(
    "child_enoent",
    [False, True],
    ids=["ordinary-oserror", "recursive-child-enoent"],
)
def test_controlled_base_surfaces_cleanup_failure_after_ordinary_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    child_enoent: bool,
) -> None:
    """普通构建失败后的外层清理错误必须可观测。"""
    fixture = _write_fixture(tmp_path / "source")
    target = tmp_path / "output"
    primary_failure = ControlledBaseError("fixture primary failure")
    original_rmtree: Callable[..., None] = shutil.rmtree

    def fail_materialisation(
        _archive_path: Path,
        _scratch: Path,
        *,
        architecture: str,
        expected_manifest_digest: str | None,
    ) -> None:
        del architecture, expected_manifest_digest
        raise primary_failure

    def fail_outer_cleanup(
        path: str | Path,
        *args: object,
        **kwargs: object,
    ) -> None:
        candidate = Path(path)
        if candidate.parent == tmp_path and candidate.name.startswith(
            f".{target.name}.tmp-",
        ):
            if child_enoent:
                raise _recursive_child_enoent(candidate)
            raise OSError("fixture cleanup failure")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(
        base_rootfs_module,
        "_materialise_oci",
        fail_materialisation,
    )
    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.shutil.rmtree",
        fail_outer_cleanup,
    )

    with pytest.raises(
        ControlledBaseError,
        match="无法清理受控 base 临时输出",
    ) as caught:
        build_controlled_base(fixture.spec(target))

    cleanup_failure = caught.value.__cause__
    assert isinstance(cleanup_failure, OSError)
    assert isinstance(cleanup_failure, FileNotFoundError) is child_enoent
    assert cleanup_failure.__cause__ is primary_failure
    assert str(tmp_path) not in str(caught.value)
    residues = tuple(tmp_path.glob(f".{target.name}.tmp-*"))
    assert len(residues) == 1
    original_rmtree(residues[0])


def test_controlled_base_reuses_prepublish_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发布结果不得为组装返回值再次读取已提交的 base tar。"""
    fixture = _write_fixture(tmp_path / "source")
    original_sha256_file = base_rootfs_module._sha256_file
    original_finalise_target = base_rootfs_module._finalise_target
    published = False

    def reject_postpublish_base_read(path: Path) -> str:
        if published and path.name == BASE_ROOTFS_FILENAME:
            raise OSError("postpublish base read must not run")
        return original_sha256_file(path)

    def mark_published(staging: Path, target: Path) -> None:
        nonlocal published
        original_finalise_target(staging, target)
        published = True

    monkeypatch.setattr(
        base_rootfs_module,
        "_sha256_file",
        reject_postpublish_base_read,
    )
    monkeypatch.setattr(base_rootfs_module, "_finalise_target", mark_published)

    result = build_controlled_base(fixture.spec(tmp_path / "output"))

    assert result.base_rootfs_sha256 == _sha256(result.base_rootfs_path.read_bytes())


def test_controlled_base_success_skips_outer_temporary_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功发布已消费外层临时名，不得再调用 rmtree。"""
    fixture = _write_fixture(tmp_path / "source")
    target = tmp_path / "output"
    original_rmtree: Callable[..., None] = shutil.rmtree

    def reject_outer_cleanup(path: str | Path, *args: object, **kwargs: object) -> None:
        candidate = Path(path)
        if candidate.parent == tmp_path and candidate.name.startswith(
            f".{target.name}.tmp-",
        ):
            raise KeyboardInterrupt("postcommit rmtree must not run")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(
        "docrestore.runtime.base_rootfs.shutil.rmtree",
        reject_outer_cleanup,
    )

    result = build_controlled_base(fixture.spec(target))

    assert result.target == target
    assert result.base_rootfs_path.is_file()


def test_cli_reports_stable_failure_without_host_paths(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "source", corrupt_layer=True)
    script = (
        Path(__file__).resolve().parents[2] / "scripts/build_controlled_rootfs_base.py"
    )
    completed = subprocess.run(  # noqa: S603 — 固定解释器与仓库内脚本
        [
            sys.executable,
            str(script),
            "--source-root",
            str(fixture.root),
            "--oci-archive",
            str(fixture.archive),
            "--package-lock",
            str(fixture.lock),
            "--target",
            str(tmp_path / "output"),
            "--source-date-epoch",
            str(_EPOCH),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert completed.returncode == 2
    payload = json.loads(completed.stderr)
    assert payload["code"] == "CONTROLLED_BASE_BUILD_FAILED"
    assert str(tmp_path) not in completed.stderr
