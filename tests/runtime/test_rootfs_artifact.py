# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""可复现 WSL rootfs artifact 的 Linux-only、安全与审计验收。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import struct
import subprocess
import sys
import tarfile
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Literal, cast

import pytest

from docrestore.runtime.manifest import compute_frontend_tree_digest
from docrestore.runtime.paddle_profile import (
    MODEL_TREE_DIGEST_ALGORITHM,
    PADDLE_ARTIFACT_IDS,
    PADDLE_ARTIFACT_KEYS,
    PADDLE_ARTIFACT_REVISIONS,
    PADDLE_MODELS_RELATIVE_ROOT,
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_RELATIVE_PATH,
    PADDLE_PROFILE_REVISION,
    PADDLE_VL_PIPELINE_VERSION,
    PADDLE_VL_SERVER_MODEL_NAME,
    PaddleModelArtifact,
    PaddleWheelArtifact,
    build_paddle_profile_payload,
    compute_model_tree,
)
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
from docrestore.runtime import rootfs as rootfs_module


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
_GNUTLS_EXCEPTION_PATH = "usr/lib/x86_64-linux-gnu/libgnutls.so.30.37.1"
_SERVER_NATYPE_RELATIVE = (
    "runtime/paddle-server/lib/python3.12/site-packages/numpy/_core/tests/_natype.py"
)
_SERVER_NATYPE_PAYLOAD = b"# NumPy import-time compatibility module.\n"
_LITELLM_CREDENTIALS_RELATIVE = (
    "runtime/control/lib/python3.12/site-packages/"
    "litellm/proxy/_experimental/out/chat/credentials"
)
_LITELLM_CREDENTIAL_FILES = (
    "__next._full.txt",
    "__next._head.txt",
    "__next._index.txt",
    "__next._tree.txt",
    "__next.chat.credentials.__PAGE__.txt",
    "__next.chat.credentials.txt",
    "__next.chat.txt",
    "index.html",
    "index.txt",
)
_COMPLETE_PRIVATE_KEY = (
    b"-----"
    + b"BEGIN PRIVATE KEY"
    + b"-----\n"
    + b"ZmFrZS1wcml2YXRlLWtleS1maXh0dXJl\n"
    + b"-----"
    + b"END PRIVATE KEY"
    + b"-----\n"
)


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


def _prefix_records(  # noqa: C901 — fixture 与生产 role 投影同构
    prefix: Path,
) -> list[dict[str, object]]:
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
        elif relative.startswith("runtime/paddle-client/"):
            role = "paddle-client-runtime"
        elif relative.startswith("runtime/paddle-server/"):
            role = "paddle-server-runtime"
        elif relative == "libexec/docrestore/paddle_server_bootstrap.py":
            role = "server-bootstrap"
        elif relative.startswith("libexec/docrestore/"):
            role = "worker"
        elif relative.startswith("share/docrestore/frontend/"):
            role = "frontend"
        elif relative.startswith("share/docrestore/config/"):
            role = "config"
        elif relative.startswith("share/docrestore/models/paddle/"):
            role = "paddle-model"
        elif relative == PADDLE_PROFILE_RELATIVE_PATH.as_posix():
            role = "paddle-profile"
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


def _paddle_wheel(name: str) -> PaddleWheelArtifact:
    version = "1.0.0"
    filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
    return PaddleWheelArtifact(
        filename=filename,
        name=name,
        version=version,
        sha256=_sha256(filename.encode()),
        size=len(filename),
    )


def _paddle_wheels(*names: str) -> tuple[PaddleWheelArtifact, ...]:
    return tuple(
        sorted(
            (_paddle_wheel(name) for name in names),
            key=lambda wheel: (
                wheel.name.replace("_", "-").lower(),
                wheel.version,
                wheel.filename,
            ),
        ),
    )


def _write_fake_safetensors(path: Path) -> None:
    data = b"data"
    header = json.dumps(
        {
            "weight": {
                "dtype": "F32",
                "shape": [1],
                "data_offsets": [0, len(data)],
            },
        },
        separators=(",", ":"),
    ).encode()
    _write_file(path, struct.pack("<Q", len(header)) + header + data)


def _materialise_inference_model(model_dir: Path, key: str) -> None:
    yaml_lines = ["Global:", f"  model_name: {PADDLE_ARTIFACT_IDS[key]}"]
    if key in {"structure-layout", "vl-layout"}:
        yaml_lines.append("arch: DETR")
    if key in {"canvas-text-detection", "text-detection"}:
        yaml_lines.extend(("PostProcess:", "  name: DBPostProcess"))
    if key in {"canvas-text-recognition", "text-recognition"}:
        yaml_lines.extend(
            (
                "PostProcess:",
                "  name: CTCLabelDecode",
                "  character_dict:",
                "  - a",
            ),
        )
    _write_file(
        model_dir / "inference.yml",
        ("\n".join(yaml_lines) + "\n").encode(),
    )
    _write_file(
        model_dir / "inference.json",
        json.dumps(
            {"base_code": {"magic": "pir"}, "program": {"regions": [{}]}},
        ).encode(),
    )
    _write_file(model_dir / "inference.pdiparams", b"parameters")


def _materialise_vl_model(model_dir: Path) -> None:
    _write_file(
        model_dir / "inference.yml",
        b"Global:\n  model_name: PaddleOCR-VL-1.6-0.9B\n",
    )
    for filename in (
        "configuration_paddleocr_vl.py",
        "image_processing_paddleocr_vl.py",
        "modeling_paddleocr_vl.py",
        "processing_paddleocr_vl.py",
    ):
        _write_file(model_dir / filename, b"# model code\n")
    _write_file(
        model_dir / "config.json",
        json.dumps(
            {
                "architectures": ["PaddleOCRVLForConditionalGeneration"],
                "model_type": "paddleocr_vl",
                "auto_map": {
                    "AutoConfig": "configuration_paddleocr_vl.PaddleOCRVLConfig",
                    "AutoModel": (
                        "modeling_paddleocr_vl.PaddleOCRVLForConditionalGeneration"
                    ),
                    "AutoModelForCausalLM": (
                        "modeling_paddleocr_vl.PaddleOCRVLForConditionalGeneration"
                    ),
                },
            },
        ).encode(),
    )
    processor_map = {
        "AutoProcessor": "processing_paddleocr_vl.PaddleOCRVLProcessor",
    }
    for filename, payload in (
        (
            "tokenizer_config.json",
            {
                "auto_map": processor_map,
                "processor_class": "PaddleOCRVLProcessor",
                "tokenizer_class": "LlamaTokenizer",
            },
        ),
        (
            "processor_config.json",
            {
                "auto_map": processor_map,
                "processor_class": "PaddleOCRVLProcessor",
            },
        ),
        (
            "preprocessor_config.json",
            {
                "auto_map": {
                    "AutoImageProcessor": (
                        "image_processing_paddleocr_vl.PaddleOCRVLImageProcessor"
                    ),
                    **processor_map,
                },
                "processor_class": "PaddleOCRVLProcessor",
                "image_processor_type": "PaddleOCRVLImageProcessor",
            },
        ),
        ("tokenizer.json", {"model": {"type": "BPE", "vocab": {"x": 0}}}),
    ):
        _write_file(model_dir / filename, json.dumps(payload).encode())
    _write_file(model_dir / "tokenizer.model", b"sentencepiece")
    _write_fake_safetensors(model_dir / "model.safetensors")


def _materialise_paddle_profile(prefix: Path) -> str:
    artifacts: list[PaddleModelArtifact] = []
    for key in PADDLE_ARTIFACT_KEYS:
        model_dir = prefix / PADDLE_MODELS_RELATIVE_ROOT.as_posix() / key
        model_dir.mkdir(parents=True)
        if key == "vl-recognition":
            _materialise_vl_model(model_dir)
        else:
            _materialise_inference_model(model_dir, key)
        identity = compute_model_tree(model_dir)
        artifacts.append(
            PaddleModelArtifact(
                key=key,
                id=PADDLE_ARTIFACT_IDS[key],
                revision=PADDLE_ARTIFACT_REVISIONS[key],
                path=(PADDLE_MODELS_RELATIVE_ROOT / key).as_posix(),
                digest_algorithm=MODEL_TREE_DIGEST_ALGORITHM,
                digest=identity.digest,
                file_count=identity.file_count,
                total_bytes=identity.total_bytes,
            ),
        )
    client_wheels = _paddle_wheels(
        "lxml",
        "paddleocr",
        "paddlepaddle-gpu",
        "paddlex",
    )
    server_wheels = _paddle_wheels(
        "flash-attn",
        "paddlex",
        "torch",
        "vllm",
        "xformers",
    )
    for environment, wheels in (
        ("paddle-client", client_wheels),
        ("paddle-server", server_wheels),
    ):
        for wheel in wheels:
            dist_info = wheel.name.replace("-", "_")
            _write_file(
                prefix
                / f"runtime/{environment}/lib/python3.12/site-packages"
                / f"{dist_info}-{wheel.version}.dist-info/METADATA",
                (
                    "Metadata-Version: 2.1\n"
                    f"Name: {wheel.name}\n"
                    f"Version: {wheel.version}\n"
                ).encode(),
            )
    payload = build_paddle_profile_payload(
        profile_id=PADDLE_PROFILE_ID,
        profile_revision=PADDLE_PROFILE_REVISION,
        client_wheels=client_wheels,
        server_wheels=server_wheels,
        artifacts=artifacts,
        server_backend_config="share/docrestore/config/backend.yaml",
        server_model_name=PADDLE_VL_SERVER_MODEL_NAME,
        server_pipeline_version=PADDLE_VL_PIPELINE_VERSION,
    )
    encoded = json.dumps(payload, sort_keys=True).encode() + b"\n"
    _write_file(prefix / PADDLE_PROFILE_RELATIVE_PATH.as_posix(), encoded)
    return _sha256(encoded)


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
    for environment in ("paddle-client", "paddle-server"):
        _write_file(
            prefix / f"runtime/{environment}/bin/python",
            _PYTHON_EXECUTABLE,
            mode=0o755,
        )
        _write_file(
            prefix / f"runtime/{environment}/pyvenv.cfg",
            (
                "home = /usr/bin\n"
                "include-system-site-packages = false\n"
                f"version = {_PYTHON_VERSION}\n"
                "executable = /usr/bin/python3.12\n"
            ).encode(),
        )
    _write_file(prefix / _SERVER_NATYPE_RELATIVE, _SERVER_NATYPE_PAYLOAD)
    for filename in _LITELLM_CREDENTIAL_FILES:
        _write_file(
            prefix / _LITELLM_CREDENTIALS_RELATIVE / filename,
            f"LiteLLM static UI fixture: {filename}\n".encode(),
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
    _write_file(
        prefix / "libexec/docrestore/paddle_server_bootstrap.py",
        b"PROTOCOL = 'jsonl-v1'\n",
    )
    _write_file(
        prefix / "share/docrestore/config/backend.yaml",
        b"enforce_eager: true\n",
    )
    frontend = prefix / "share/docrestore/frontend"
    _write_file(frontend / "index.html", b"<!doctype html>\n")
    _write_file(frontend / "assets/app.js", b"globalThis.ready = true;\n")
    _write_file(
        prefix / "share/docrestore/runtime-dependencies.json",
        json.dumps(_runtime_dependencies(contract_members), sort_keys=True).encode()
        + b"\n",
    )
    paddle_profile_digest = _materialise_paddle_profile(prefix)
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
        "models": [
            {
                "engine": "paddle",
                "id": PADDLE_PROFILE_ID,
                "revision": PADDLE_PROFILE_REVISION,
                "manifest_digest": paddle_profile_digest,
                "required": True,
            },
        ],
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
                "kind": member.kind,
                "license": "MIT",
                "owner": "dpkg:fixture-base:all",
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
                "kind": "file",
                "license": "Apache-2.0",
                "path": path.relative_to(prefix).as_posix(),
                "scope": "runtime-prefix",
                "sha256": _file_sha256(path),
                "source": "fixture-runtime-prefix",
                "version": _VERSION,
            },
        )
    return sorted(records, key=lambda item: (str(item["scope"]), str(item["path"])))


def _fixture_base_build(
    base: Path,
    provenance_files: list[dict[str, object]],
) -> dict[str, object]:
    digest = hashlib.sha256()
    for item in provenance_files:
        if item["scope"] != "base-rootfs":
            continue
        digest.update(
            str(item["path"]).encode()
            + b"\0"
            + str(item["kind"]).encode()
            + b"\0"
            + str(item["sha256"]).encode()
            + b"\n"
        )
    return {
        "recipe_version": "ubuntu-oci-deb-v1",
        "base_rootfs_sha256": _file_sha256(base),
        "oci_manifest_digest": f"sha256:{'1' * 64}",
        "oci_config_digest": f"sha256:{'2' * 64}",
        "oci_layer_digests": [f"sha256:{'3' * 64}"],
        "oci_layer_diff_ids": [f"sha256:{'4' * 64}"],
        "removed_paths": [
            ".dockerenv",
            "etc/hostname",
            "etc/hosts",
            "etc/resolv.conf",
        ],
        "cleanup_policy": "ubuntu-oci-deb-cleanup-v1",
        "package_lock_sha256": "5" * 64,
        "capabilities": [
            "binutils",
            "fonts",
            "gcc",
            "libreoffice-impress",
            "libreoffice-writer",
            "pandoc",
            "python3.12",
            "python3.12-headers",
            "python3.12-venv",
        ],
        "packages": [
            {
                "name": "fixture-base",
                "version": "1",
                "architecture": "all",
                "source_kind": "deb",
                "deb_sha256": "6" * 64,
                "installed_tree_sha256": digest.hexdigest(),
                "notice_target": "base.txt",
            },
        ],
    }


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
    provenance_files = _provenance_files(actual_members, prefix)
    provenance_payload = {
        "base_build": _fixture_base_build(base, provenance_files),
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
        "files": provenance_files,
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
        "schema_version": 2,
    }
    provenance = source / "provenance.json"
    _write_file(
        provenance,
        json.dumps(provenance_payload, sort_keys=True).encode() + b"\n",
    )
    return _ArtifactFixture(source, base, prefix, provenance)


def _configure_fixture_gnutls_exception(
    fixture: _ArtifactFixture,
    monkeypatch: pytest.MonkeyPatch,
    *,
    expected_payload: bytes,
) -> dict[str, object]:
    """用合成身份复用生产例外的完整绑定逻辑。"""
    provenance = cast(
        dict[str, object],
        json.loads(fixture.provenance.read_text(encoding="utf-8")),
    )
    files = cast(list[dict[str, object]], provenance["files"])
    file_record = next(item for item in files if item["path"] == _GNUTLS_EXCEPTION_PATH)
    base_build = cast(dict[str, object], provenance["base_build"])
    packages = cast(list[dict[str, object]], base_build["packages"])
    package = packages[0]
    components = cast(list[dict[str, object]], provenance["components"])
    component = components[0]
    # component 与 package 必须共同绑定同一个合成 .deb 输入摘要。
    component["sha256"] = package["deb_sha256"]
    fixture.provenance.write_text(json.dumps(provenance), encoding="utf-8")

    exception = replace(
        rootfs_module._GNUTLS_KAT_PEM_SCAN_EXCEPTION,
        file_sha256=_sha256(expected_payload),
        file_owner=str(file_record["owner"]),
        file_source=str(file_record["source"]),
        file_version=str(file_record["version"]),
        file_license=str(file_record["license"]),
        package_name=str(package["name"]),
        package_architecture=str(package["architecture"]),
        package_source_kind=str(package["source_kind"]),
        package_deb_sha256=str(package["deb_sha256"]),
        package_installed_tree_sha256=str(package["installed_tree_sha256"]),
        package_notice_target=str(package["notice_target"]),
        package_lock_sha256=str(base_build["package_lock_sha256"]),
        component_bom_ref=str(component["bom_ref"]),
        component_type=str(component["type"]),
        component_source=str(component["source"]),
        component_licenses=tuple(
            str(item) for item in cast(list[object], component["licenses"])
        ),
    )
    monkeypatch.setattr(
        rootfs_module,
        "_GNUTLS_KAT_PEM_SCAN_EXCEPTION",
        exception,
    )
    return provenance


def _read_tar_file(archive: tarfile.TarFile, name: str) -> bytes:
    extracted = archive.extractfile(name)
    assert extracted is not None
    return extracted.read()


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): _file_sha256(path)
        for path in sorted(item for item in root.rglob("*") if item.is_file())
    }


def _compile_shared(
    directory: Path,
    *,
    name: str,
    source: str,
    arguments: tuple[str, ...] = (),
) -> Path:
    source_path = directory / f"{name}.c"
    output = directory / name
    source_path.write_text(source, encoding="utf-8")
    subprocess.run(  # noqa: S603
        (
            "/usr/bin/gcc",
            "-shared",
            "-fPIC",
            str(source_path),
            *arguments,
            "-o",
            str(output),
        ),
        check=True,
        capture_output=True,
    )
    return output


def _elf_entry(path: Path, guest_path: str) -> rootfs_module._Entry:
    path_stat = path.stat(follow_symlinks=False)
    return rootfs_module._Entry(
        path=PurePosixPath(guest_path),
        kind="file",
        payload=path,
        linkname="",
        sha256=_file_sha256(path),
        size=path_stat.st_size,
        mode=0o755,
        uid=0,
        gid=0,
        mtime=_EPOCH,
        source="fixture-elf",
        version="1",
        license="MIT",
    )


def _elf_directory(guest_path: str) -> rootfs_module._Entry:
    return rootfs_module._Entry(
        path=PurePosixPath(guest_path),
        kind="directory",
        payload=None,
        linkname="",
        sha256=_sha256(b""),
        size=0,
        mode=0o755,
        uid=0,
        gid=0,
        mtime=_EPOCH,
        source="fixture-elf",
        version="1",
        license="MIT",
    )


def _tree_metadata(root: Path) -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    for path in sorted(root.rglob("*")):
        path_stat = path.stat(follow_symlinks=False)
        result[path.relative_to(root).as_posix()] = (
            stat.S_IMODE(path_stat.st_mode),
            int(path_stat.st_mtime),
        )
    return result


def test_builder_revision_binds_paddle_profile_source() -> None:
    module_root = _PROJECT_ROOT / "backend/docrestore/runtime"
    expected = hashlib.sha256()
    for name in (
        "dependencies.py",
        "manifest.py",
        "paddle_profile.py",
        "rootfs.py",
    ):
        expected.update(name.encode("ascii"))
        expected.update(b"\0")
        expected.update(_file_sha256(module_root / name).encode("ascii"))
        expected.update(b"\n")

    assert rootfs_module._builder_revision_sha256() == expected.hexdigest()


def test_rootfs_prefix_requires_unique_paddle_profile_and_fixed_roles(
    tmp_path: Path,
) -> None:
    fixture = _make_fixture(tmp_path)
    manifest_path = fixture.runtime_prefix / "share/docrestore/runtime-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["models"] = []
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(RootfsArtifactError, match="唯一 required Paddle"):
        rootfs_module._verify_prefix(fixture.runtime_prefix)

    fixture = _make_fixture(tmp_path / "role")
    manifest_path = fixture.runtime_prefix / "share/docrestore/runtime-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    bootstrap = next(
        item
        for item in manifest["files"]
        if item["path"] == "libexec/docrestore/paddle_server_bootstrap.py"
    )
    bootstrap["role"] = "worker"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(RootfsArtifactError, match="#46 manifest"):
        rootfs_module._verify_prefix(fixture.runtime_prefix)


def test_rootfs_prefix_rejects_rebound_nonfixed_paddle_pyvenv(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    relative = "runtime/paddle-client/pyvenv.cfg"
    pyvenv = fixture.runtime_prefix / relative
    pyvenv.write_text(
        "home = /tmp\n"  # noqa: S108 - 恶意 fixture
        "include-system-site-packages = false\n"
        f"version = {_PYTHON_VERSION}\n"
        "executable = /usr/bin/python3.12\n",
        encoding="utf-8",
    )
    manifest_path = fixture.runtime_prefix / "share/docrestore/runtime-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    record = next(item for item in manifest["files"] if item["path"] == relative)
    record["sha256"] = _file_sha256(pyvenv)
    record["size"] = pyvenv.stat().st_size
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(RootfsArtifactError, match="pyvenv"):
        rootfs_module._verify_prefix(fixture.runtime_prefix)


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
        installed_natype = (
            f"opt/docrestore/releases/{_VERSION}/{_SERVER_NATYPE_RELATIVE}"
        )
        assert archive.getmember(installed_natype).isreg()
        assert _read_tar_file(archive, installed_natype) == _SERVER_NATYPE_PAYLOAD
        installed_credentials = (
            f"opt/docrestore/releases/{_VERSION}/{_LITELLM_CREDENTIALS_RELATIVE}"
        )
        assert archive.getmember(installed_credentials).isdir()
        assert {
            PurePosixPath(name).name
            for name in names
            if PurePosixPath(name).parent == PurePosixPath(installed_credentials)
        } == set(_LITELLM_CREDENTIAL_FILES)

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


def test_distribution_metadata_identity_ignores_body_field_like_text(
    tmp_path: Path,
) -> None:
    metadata = tmp_path / "METADATA"
    metadata.write_text(
        "Metadata-Version: 2.4\n"
        "Name: fixture-dist\n"
        "Version: 1.2.3\n"
        "\n"
        "Long description.\n"
        "Name: this-is-body-text\n"
        "Version: also-body-text\n",
        encoding="utf-8",
    )

    assert rootfs_module._metadata_identity(metadata) == ("fixture-dist", "1.2.3")


def test_prefix_test_path_exception_is_exact_server_natype_only() -> None:
    allowed = PurePosixPath(_SERVER_NATYPE_RELATIVE)
    assert rootfs_module._forbidden_prefix_path(allowed) is False
    assert rootfs_module._forbidden_prefix_path(
        allowed.with_name("test_numeric.py"),
    )
    assert rootfs_module._forbidden_prefix_path(
        PurePosixPath(
            "runtime/paddle-client/lib/python3.12/site-packages/"
            "numpy/_core/tests/_natype.py",
        ),
    )


@pytest.mark.parametrize(
    ("guest_path", "kind"),
    [
        (
            f"opt/docrestore/releases/9.9.9/{_SERVER_NATYPE_RELATIVE}",
            "file",
        ),
        (
            f"srv/docrestore/releases/{_VERSION}/{_SERVER_NATYPE_RELATIVE}",
            "file",
        ),
        (
            "opt/docrestore/releases/1.2.3/runtime/paddle-client/"
            "lib/python3.12/site-packages/numpy/_core/tests/_natype.py",
            "file",
        ),
        (
            "opt/docrestore/releases/1.2.3/runtime/paddle-server/"
            "lib/python3.12/site-packages/numpy/_core/tests/test_numeric.py",
            "file",
        ),
        (
            f"opt/docrestore/releases/{_VERSION}/{_SERVER_NATYPE_RELATIVE}",
            "directory",
        ),
    ],
)
def test_final_prefix_test_exception_rejects_nonexact_or_nonfile_entries(
    tmp_path: Path,
    guest_path: str,
    kind: Literal["file", "directory"],
) -> None:
    path = PurePosixPath(guest_path)
    if kind == "file":
        payload = tmp_path / "payload"
        _write_file(payload, b"fixture")
        entry = _elf_entry(payload, guest_path)
    else:
        entry = _elf_directory(guest_path)
    spec = RootfsArtifactSpec(
        source_root=tmp_path,
        base_rootfs=Path("base.tar"),
        runtime_prefix=tmp_path / "prefix",
        provenance=Path("provenance.json"),
        target=tmp_path / "artifact",
        artifact_version=_VERSION,
        architecture="x86_64",
        source_date_epoch=_EPOCH,
    )

    with pytest.raises(RootfsArtifactError, match="最终 rootfs 路径"):
        rootfs_module._normalise_final_entries({path: entry}, spec)


@pytest.mark.parametrize(
    "case",
    [
        "other-release",
        "paddle-client",
        "credentials-file",
        "empty-directory",
        "neighbour-directory",
        "nested-directory",
        "forbidden-child",
    ],
)
def test_final_litellm_credentials_exception_rejects_nonexact_shapes(
    tmp_path: Path,
    case: str,
) -> None:
    release_root = PurePosixPath("opt/docrestore/releases") / _VERSION
    target = release_root / _LITELLM_CREDENTIALS_RELATIVE
    if case == "other-release":
        target = (
            PurePosixPath("opt/docrestore/releases/9.9.9")
            / _LITELLM_CREDENTIALS_RELATIVE
        )
    elif case == "paddle-client":
        target = release_root / PurePosixPath(
            _LITELLM_CREDENTIALS_RELATIVE.replace(
                "runtime/control/",
                "runtime/paddle-client/",
                1,
            ),
        )
    elif case == "neighbour-directory":
        target = target.with_name("credentials.json")

    payload = tmp_path / "payload"
    _write_file(payload, b"fixture")
    if case == "credentials-file":
        entries = {target: _elf_entry(payload, target.as_posix())}
    else:
        entries = {target: _elf_directory(target.as_posix())}
        if case not in {"empty-directory"}:
            child = target / "index.txt"
            if case == "nested-directory":
                child = target / "nested"
                entries[child] = _elf_directory(child.as_posix())
                grandchild = child / "index.txt"
                entries[grandchild] = _elf_entry(payload, grandchild.as_posix())
            else:
                if case == "forbidden-child":
                    child = target / "credentials.json"
                entries[child] = _elf_entry(payload, child.as_posix())
    spec = RootfsArtifactSpec(
        source_root=tmp_path,
        base_rootfs=Path("base.tar"),
        runtime_prefix=tmp_path / "prefix",
        provenance=Path("provenance.json"),
        target=tmp_path / "artifact",
        artifact_version=_VERSION,
        architecture="x86_64",
        source_date_epoch=_EPOCH,
    )

    with pytest.raises(RootfsArtifactError, match="最终 rootfs 路径"):
        rootfs_module._normalise_final_entries(entries, spec)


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


def test_content_scanner_allows_binary_single_private_key_header() -> None:
    header = b"-----" + b"BEGIN PRIVATE KEY" + b"-----"
    payload = (
        b"\x7fELF\x02\x01\x01\x00"
        + (b"\x00" * 32)
        + b"LibreOffice signing message: "
        + header
        + b"\x00%s\x00invalid-as-a-pem-body"
    )
    split = payload.index(header) + 9
    scanner = rootfs_module._ContentScanner(())

    scanner.scan(payload[:split])
    scanner.scan(payload[split : split + 11])
    scanner.scan(payload[split + 11 :])


def test_gnutls_kat_exception_is_bound_to_reviewed_supply_chain_identity() -> None:
    exception = rootfs_module._GNUTLS_KAT_PEM_SCAN_EXCEPTION

    assert (
        exception.path.as_posix(),
        exception.file_sha256,
        exception.file_owner,
        exception.file_source,
        exception.file_version,
        exception.package_name,
        exception.package_architecture,
        exception.package_source_kind,
        exception.package_deb_sha256,
        exception.package_installed_tree_sha256,
        exception.package_lock_sha256,
        exception.component_bom_ref,
    ) == (
        _GNUTLS_EXCEPTION_PATH,
        "ddbae2995750875c07bc218d12a062d73f8250678f54dedda7e9be5068781c98",
        "dpkg:libgnutls30t64:amd64",
        "ubuntu:libgnutls30t64",
        "3.8.3-1.1ubuntu3.6",
        "libgnutls30t64",
        "amd64",
        "deb",
        "b8944756260c5ea6b7fac019745f931f905aa7a4df0763676b1b25c911b692e2",
        "618a8e7d9d9a1eb36be4b2360983437f4134dbf456c1601212ad6a20a864291b",
        "9c7704d334a4cf3536cf63bdd47ccf470648ae02b10323e7f2822fb371c17384",
        "pkg:deb/ubuntu/libgnutls30t64@3.8.3-1.1ubuntu3.6?arch=amd64",
    )


def test_allows_exact_gnutls_kat_file_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_fixture(
        tmp_path,
        members=[
            *_default_base_members(),
            _BaseMember(_GNUTLS_EXCEPTION_PATH, "file", _COMPLETE_PRIVATE_KEY),
        ],
    )
    _configure_fixture_gnutls_exception(
        fixture,
        monkeypatch,
        expected_payload=_COMPLETE_PRIVATE_KEY,
    )

    result = build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))

    with tarfile.open(result.artifact_path, mode="r:gz") as archive:
        assert _read_tar_file(archive, _GNUTLS_EXCEPTION_PATH) == (
            _COMPLETE_PRIVATE_KEY
        )


def test_rejects_gnutls_kat_file_with_appended_private_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_fixture(
        tmp_path,
        members=[
            *_default_base_members(),
            _BaseMember(
                _GNUTLS_EXCEPTION_PATH,
                "file",
                _COMPLETE_PRIVATE_KEY + _COMPLETE_PRIVATE_KEY,
            ),
        ],
    )
    _configure_fixture_gnutls_exception(
        fixture,
        monkeypatch,
        expected_payload=_COMPLETE_PRIVATE_KEY,
    )

    with pytest.raises(RootfsArtifactError, match="GnuTLS KAT.*身份不匹配"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


@pytest.mark.parametrize(
    "drift",
    [
        "file-sha",
        "owner",
        "file-version",
        "package-version",
        "component-version",
        "package-input",
        "installed-tree",
        "package-lock",
    ],
)
def test_rejects_gnutls_kat_audit_identity_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
) -> None:
    fixture = _make_fixture(
        tmp_path,
        members=[
            *_default_base_members(),
            _BaseMember(_GNUTLS_EXCEPTION_PATH, "file", _COMPLETE_PRIVATE_KEY),
        ],
    )
    provenance = _configure_fixture_gnutls_exception(
        fixture,
        monkeypatch,
        expected_payload=_COMPLETE_PRIVATE_KEY,
    )
    files = cast(list[dict[str, object]], provenance["files"])
    file_record = next(item for item in files if item["path"] == _GNUTLS_EXCEPTION_PATH)
    base_build = cast(dict[str, object], provenance["base_build"])
    packages = cast(list[dict[str, object]], base_build["packages"])
    package = packages[0]
    components = cast(list[dict[str, object]], provenance["components"])
    component = components[0]
    if drift == "file-sha":
        file_record["sha256"] = "0" * 64
    elif drift == "owner":
        file_record["owner"] = "dpkg:other-package:all"
    elif drift == "file-version":
        file_record["version"] = "2"
    elif drift == "package-version":
        package["version"] = "2"
    elif drift == "component-version":
        component["version"] = "2"
    elif drift == "package-input":
        package["deb_sha256"] = "7" * 64
        component["sha256"] = "7" * 64
    elif drift == "installed-tree":
        package["installed_tree_sha256"] = "7" * 64
    else:
        assert drift == "package-lock"
        base_build["package_lock_sha256"] = "7" * 64
    fixture.provenance.write_text(json.dumps(provenance), encoding="utf-8")

    with pytest.raises(RootfsArtifactError, match="GnuTLS KAT.*身份不匹配"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_gnutls_kat_exception_still_rejects_explicit_leak_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _SENTINEL.encode() + b"\n" + _COMPLETE_PRIVATE_KEY
    fixture = _make_fixture(
        tmp_path,
        members=[
            *_default_base_members(),
            _BaseMember(_GNUTLS_EXCEPTION_PATH, "file", payload),
        ],
    )
    _configure_fixture_gnutls_exception(
        fixture,
        monkeypatch,
        expected_payload=payload,
    )

    with pytest.raises(RootfsArtifactError, match="泄漏扫描"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_regular_base_file_still_rejects_complete_private_key_pem(
    tmp_path: Path,
) -> None:
    fixture = _make_fixture(
        tmp_path,
        members=[
            *_default_base_members(),
            _BaseMember("usr/lib/ordinary.bin", "file", _COMPLETE_PRIVATE_KEY),
        ],
    )

    with pytest.raises(RootfsArtifactError, match="泄漏扫描"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


@pytest.mark.parametrize(
    "label",
    [
        b"PRIVATE KEY",
        b"RSA PRIVATE KEY",
        b"EC PRIVATE KEY",
        b"OPENSSH PRIVATE KEY",
    ],
)
def test_content_scanner_rejects_complete_private_key_pem_across_chunks(
    label: bytes,
) -> None:
    payload = (
        b"-----"
        + b"BEGIN "
        + label
        + b"-----\r\n"
        + b"ZmFrZS1wcml2YXRlLWtleS1maXh0dXJl\r\n"
        + b"-----"
        + b"END "
        + label
        + b"-----"
    )
    scanner = rootfs_module._ContentScanner(())

    for byte in payload[:-1]:
        scanner.scan(bytes((byte,)))
    with pytest.raises(RootfsArtifactError, match="泄漏扫描"):
        scanner.scan(payload[-1:])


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


def test_provenance_v2_rejects_installed_tree_tampering(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    payload = json.loads(fixture.provenance.read_text(encoding="utf-8"))
    payload["base_build"]["packages"][0]["installed_tree_sha256"] = "7" * 64
    fixture.provenance.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(RootfsArtifactError, match="installed tree"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_provenance_v2_rejects_unbound_component_hash(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    payload = json.loads(fixture.provenance.read_text(encoding="utf-8"))
    payload["components"][0]["sha256"] = "8" * 64
    fixture.provenance.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(RootfsArtifactError, match="component SHA-256"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


def test_elf_structure_allows_unresolved_optional_needed(tmp_path: Path) -> None:
    libraries = tmp_path / "libs"
    plugins = tmp_path / "plugins"
    libraries.mkdir()
    plugins.mkdir()
    _compile_shared(
        libraries,
        name="libb.so",
        source="int fixture_b(void) { return 1; }\n",
        arguments=("-Wl,-soname,libb.so",),
    )
    liba = _compile_shared(
        plugins,
        name="liba.so",
        source=(
            "extern int fixture_b(void);\nint fixture_a(void) { return fixture_b(); }\n"
        ),
        arguments=(
            f"-L{libraries}",
            "-Wl,--no-as-needed",
            "-l:libb.so",
            "-Wl,--as-needed",
            "-Wl,-soname,liba.so",
            "-Wl,-rpath,$ORIGIN/../libs",
        ),
    )
    entries = {
        PurePosixPath("opt"): _elf_directory("opt"),
        PurePosixPath("opt/plugins"): _elf_directory("opt/plugins"),
        PurePosixPath("opt/libs"): _elf_directory("opt/libs"),
        PurePosixPath("opt/plugins/liba.so"): _elf_entry(
            liba,
            "opt/plugins/liba.so",
        ),
    }

    rootfs_module._verify_native_elf_structure(
        entries,
        architecture="x86_64",
    )


def test_elf_closure_rejects_wrong_machine(tmp_path: Path) -> None:
    library = _compile_shared(
        tmp_path,
        name="libfixture.so",
        source="int fixture(void) { return 1; }\n",
    )
    payload = bytearray(library.read_bytes())
    payload[18:20] = struct.pack("<H", 183)
    library.write_bytes(payload)
    entries = {
        PurePosixPath("opt/libfixture.so"): _elf_entry(
            library,
            "opt/libfixture.so",
        ),
    }

    with pytest.raises(RootfsArtifactError, match="ELF machine"):
        rootfs_module._verify_native_elf_structure(
            entries,
            architecture="x86_64",
        )


def test_elf_closure_rejects_unused_build_host_runpath(tmp_path: Path) -> None:
    library = _compile_shared(
        tmp_path,
        name="libfixture.so",
        source="int fixture(void) { return 1; }\n",
        arguments=("-Wl,-rpath,/build/host-only",),
    )
    entries = {
        PurePosixPath("opt"): _elf_directory("opt"),
        PurePosixPath("opt/libfixture.so"): _elf_entry(
            library,
            "opt/libfixture.so",
        ),
    }

    with pytest.raises(RootfsArtifactError, match="guest directory"):
        rootfs_module._verify_native_elf_structure(
            entries,
            architecture="x86_64",
        )


def test_elf_closure_rejects_origin_substitution_inside_path(tmp_path: Path) -> None:
    library = _compile_shared(
        tmp_path,
        name="libfixture.so",
        source="int fixture(void) { return 1; }\n",
        arguments=("-Wl,-rpath,/tmp/$ORIGIN/lib",),  # noqa: S108
    )
    entries = {
        PurePosixPath("opt"): _elf_directory("opt"),
        PurePosixPath("opt/libfixture.so"): _elf_entry(
            library,
            "opt/libfixture.so",
        ),
    }

    with pytest.raises(RootfsArtifactError, match="不受支持的 token"):
        rootfs_module._verify_native_elf_structure(
            entries,
            architecture="x86_64",
        )


def test_elf_closure_allows_only_fixed_external_gpu_soname(tmp_path: Path) -> None:
    driver = _compile_shared(
        tmp_path,
        name="libcuda.so.1",
        source="int cuda_driver_fixture(void) { return 1; }\n",
        arguments=("-Wl,-soname,libcuda.so.1",),
    )
    consumer = _compile_shared(
        tmp_path,
        name="consumer.so",
        source=(
            "extern int cuda_driver_fixture(void);\n"
            "int fixture(void) { return cuda_driver_fixture(); }\n"
        ),
        arguments=(
            f"-L{tmp_path}",
            "-Wl,--no-as-needed",
            "-l:libcuda.so.1",
            "-Wl,--as-needed",
        ),
    )
    driver_payload = driver.read_bytes()
    driver.unlink()
    entries = {
        PurePosixPath("opt"): _elf_directory("opt"),
        PurePosixPath("opt/consumer.so"): _elf_entry(
            consumer,
            "opt/consumer.so",
        ),
    }

    rootfs_module._verify_native_elf_structure(
        entries,
        architecture="x86_64",
    )

    driver.write_bytes(driver_payload)
    entries[PurePosixPath("opt/libcuda.so.1")] = _elf_entry(
        driver,
        "opt/libcuda.so.1",
    )
    with pytest.raises(RootfsArtifactError, match="不得打包"):
        rootfs_module._verify_native_elf_structure(
            entries,
            architecture="x86_64",
        )


def test_final_expanded_limit_counts_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _make_fixture(tmp_path)
    with tarfile.open(fixture.base_rootfs, mode="r:") as archive:
        base_bytes = sum(
            member.size for member in archive.getmembers() if member.isreg()
        )
    base_bytes += sum(
        len(
            next(
                target.payload
                for target in _default_base_members()
                if target.path == member.linkname
            ),
        )
        for member in _default_base_members()
        if member.kind == "hardlink"
    )
    monkeypatch.setattr(
        rootfs_module,
        "_MAX_EXPANDED_BYTES",
        base_bytes + 1,
    )

    with pytest.raises(RootfsArtifactError, match="rootfs 展开大小"):
        build_rootfs_artifact(fixture.spec(tmp_path / "artifact"))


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


def test_cli_rejects_fixture_provenance_v1(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    provenance = json.loads(fixture.provenance.read_text(encoding="utf-8"))
    provenance["schema_version"] = 1
    provenance.pop("base_build")
    for item in provenance["files"]:
        item.pop("kind", None)
        item.pop("owner", None)
    fixture.provenance.write_text(json.dumps(provenance), encoding="utf-8")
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

    assert result.returncode == 2
    response = json.loads(result.stderr)
    assert response["status"] == "failed"
    assert "schema v2" in response["detail"]
    assert str(tmp_path) not in result.stderr
    assert not target.exists()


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
