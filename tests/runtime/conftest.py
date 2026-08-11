# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux runtime 测试的最小合法 staging tree。"""

from __future__ import annotations

import hashlib
from importlib import metadata
import json
from pathlib import Path
import stat
from typing import Any

import pytest

from docrestore.runtime.manifest import compute_frontend_tree_digest


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_file(path: Path, payload: bytes, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    path.chmod(mode)


def _records(prefix: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    manifest_relative = "share/docrestore/runtime-manifest.json"
    for path in sorted(item for item in prefix.rglob("*") if item.is_file()):
        relative = path.relative_to(prefix).as_posix()
        if relative == manifest_relative:
            continue
        path_stat = path.stat()
        role = "metadata"
        if relative == "bin/runtime-host":
            role = "entrypoint"
        elif relative.startswith("runtime/control/"):
            role = "control-runtime"
        elif relative.startswith("libexec/docrestore/"):
            role = "worker"
        elif relative.startswith("share/docrestore/frontend/"):
            role = "frontend"
        elif relative.startswith("share/docrestore/config/"):
            role = "config"
        records.append(
            {
                "path": relative,
                "sha256": _file_sha256(path),
                "size": path_stat.st_size,
                "mode": f"{stat.S_IMODE(path_stat.st_mode):04o}",
                "role": role,
            },
        )
    return records


def write_manifest(prefix: Path, payload: dict[str, Any]) -> Path:
    """稳定重写 manifest，不修改 allowlist 中的文件。"""
    path = prefix / "share/docrestore/runtime-manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=True, sort_keys=True),
        encoding="utf-8",
    )
    path.chmod(0o644)
    return path


@pytest.fixture
def runtime_prefix(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """创建与 stager v1 完全同构的最小 prefix。"""
    prefix = tmp_path / "release"
    _write_file(prefix / "bin/runtime-host", b"#!/bin/sh\n", mode=0o755)
    _write_file(prefix / "runtime/control/core.txt", b"control\n")
    _write_file(
        prefix / "libexec/docrestore/paddle_ocr_worker.py",
        b"# worker\n",
    )
    frontend = prefix / "share/docrestore/frontend"
    _write_file(frontend / "index.html", b"<!doctype html>\n")
    _write_file(frontend / "assets/app.js", b"export {};\n")
    _write_file(
        prefix / "share/docrestore/runtime-dependencies.json",
        b"{}\n",
    )
    _write_file(
        prefix / "share/docrestore/config/paddle-backend.yaml",
        b"engine: vllm-server\n",
    )
    try:
        core_version = metadata.version("docrestore")
    except metadata.PackageNotFoundError:
        core_version = "1.0.0"
    payload: dict[str, Any] = {
        "schema_version": 1,
        "build": {
            "runtime_version": core_version,
            "core_version": core_version,
            "source_revision": "a" * 40,
            "build_id": "test-build-1",
        },
        "protocols": {
            "api": "v1",
            "workers": {"paddle": "jsonl-v1"},
        },
        "frontend": {
            "path": "share/docrestore/frontend",
            "version": "1.0.0",
            "digest": compute_frontend_tree_digest(frontend),
            "digest_algorithm": "sha256-tree-v1",
        },
        "files": _records(prefix),
        "models": [],
    }
    write_manifest(prefix, payload)
    return prefix, payload
