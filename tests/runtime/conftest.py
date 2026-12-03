# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""Linux runtime 测试的最小合法 staging tree。"""

from __future__ import annotations

import hashlib
from importlib import metadata
import json
from pathlib import Path
import stat
import struct
from typing import Any

import pytest

from docrestore.runtime.manifest import compute_frontend_tree_digest
from docrestore.runtime.paddle_profile import (
    MODEL_TREE_DIGEST_ALGORITHM,
    PADDLE_ARTIFACT_IDS,
    PADDLE_ARTIFACT_KEYS,
    PADDLE_ARTIFACT_REVISIONS,
    PADDLE_MODELS_RELATIVE_ROOT,
    PADDLE_PROFILE_RELATIVE_PATH,
    PaddleModelArtifact,
    PaddleWheelArtifact,
    build_paddle_profile_payload,
    compute_model_tree,
)


_PROFILE_ID = "docrestore-paddle-suite"
_PROFILE_REVISION = "paddleocr-3.7.0-v2"
def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_file(path: Path, payload: bytes, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    path.chmod(mode)


def _record_role(relative: str) -> str:
    exact_roles = {
        "bin/runtime-host": "entrypoint",
        "libexec/docrestore/paddle_server_bootstrap.py": "server-bootstrap",
        PADDLE_PROFILE_RELATIVE_PATH.as_posix(): "paddle-profile",
    }
    prefix_roles = {
        "runtime/control/": "control-runtime",
        "runtime/paddle-client/": "paddle-client-runtime",
        "runtime/paddle-server/": "paddle-server-runtime",
        "libexec/docrestore/": "worker",
        "share/docrestore/frontend/": "frontend",
        "share/docrestore/config/": "config",
        f"{PADDLE_MODELS_RELATIVE_ROOT.as_posix()}/": "paddle-model",
    }
    if relative in exact_roles:
        return exact_roles[relative]
    return next(
        (
            role
            for prefix, role in prefix_roles.items()
            if relative.startswith(prefix)
        ),
        "metadata",
    )


def _records(prefix: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    manifest_relative = "share/docrestore/runtime-manifest.json"
    for path in sorted(item for item in prefix.rglob("*") if item.is_file()):
        relative = path.relative_to(prefix).as_posix()
        if relative == manifest_relative:
            continue
        path_stat = path.stat()
        records.append(
            {
                "path": relative,
                "sha256": _file_sha256(path),
                "size": path_stat.st_size,
                "mode": f"{stat.S_IMODE(path_stat.st_mode):04o}",
                "role": _record_role(relative),
            },
        )
    return records


def _wheel(name: str, version: str) -> PaddleWheelArtifact:
    filename = f"{name}-{version}-py3-none-any.whl"
    return PaddleWheelArtifact(
        filename=filename,
        name=name,
        version=version,
        sha256=hashlib.sha256(filename.encode("ascii")).hexdigest(),
        size=len(filename),
    )


def _write_probe_interpreter(
    path: Path,
    wheels: tuple[PaddleWheelArtifact, ...],
) -> None:
    distributions = [[wheel.name, wheel.version] for wheel in wheels]
    encoded = json.dumps(distributions, ensure_ascii=True, separators=(",", ":"))
    _write_file(
        path,
        f"#!/bin/sh\nprintf '%s\\n' '{encoded}'\n".encode("ascii"),
        mode=0o755,
    )


def _write_json(path: Path, payload: object) -> None:
    _write_file(
        path,
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode(
            "utf-8",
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
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    _write_file(path, struct.pack("<Q", len(header)) + header + data)


def _write_inference_model(model_dir: Path, key: str) -> None:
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
        ("\n".join(yaml_lines) + "\n").encode("utf-8"),
    )
    _write_json(
        model_dir / "inference.json",
        {"base_code": {"magic": "pir"}, "program": {"regions": [{}]}},
    )
    _write_file(model_dir / "inference.pdiparams", b"parameters")


def _write_vl_model(model_dir: Path) -> None:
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
    _write_json(
        model_dir / "config.json",
        {
            "architectures": ["PaddleOCRVLForConditionalGeneration"],
            "model_type": "paddleocr_vl",
            "auto_map": {
                "AutoConfig": "configuration_paddleocr_vl.PaddleOCRVLConfig",
                "AutoModel": (
                    "modeling_paddleocr_vl."
                    "PaddleOCRVLForConditionalGeneration"
                ),
                "AutoModelForCausalLM": (
                    "modeling_paddleocr_vl."
                    "PaddleOCRVLForConditionalGeneration"
                ),
            },
        },
    )
    processor_auto_map = {
        "AutoProcessor": "processing_paddleocr_vl.PaddleOCRVLProcessor",
    }
    _write_json(
        model_dir / "tokenizer_config.json",
        {
            "auto_map": processor_auto_map,
            "processor_class": "PaddleOCRVLProcessor",
            "tokenizer_class": "LlamaTokenizer",
        },
    )
    _write_json(
        model_dir / "processor_config.json",
        {
            "auto_map": processor_auto_map,
            "processor_class": "PaddleOCRVLProcessor",
        },
    )
    _write_json(
        model_dir / "preprocessor_config.json",
        {
            "auto_map": {
                "AutoImageProcessor": (
                    "image_processing_paddleocr_vl."
                    "PaddleOCRVLImageProcessor"
                ),
                **processor_auto_map,
            },
            "processor_class": "PaddleOCRVLProcessor",
            "image_processor_type": "PaddleOCRVLImageProcessor",
        },
    )
    _write_json(
        model_dir / "tokenizer.json",
        {"model": {"type": "BPE", "vocab": {"token": 0}}},
    )
    _write_file(model_dir / "tokenizer.model", b"sentencepiece")
    _write_fake_safetensors(model_dir / "model.safetensors")


def _write_paddle_profile(prefix: Path) -> str:
    client_wheels = tuple(
        _wheel(name, version)
        for name, version in (
            ("lxml", "6.0.2"),
            ("paddleocr", "3.7.0"),
            ("paddlepaddle-gpu", "3.3.0"),
            ("paddlex", "3.7.2"),
        )
    )
    server_wheels = tuple(
        _wheel(name, version)
        for name, version in (
            ("flash-attn", "2.8.2"),
            ("paddlex", "3.7.2"),
            ("torch", "2.8.0"),
            ("vllm", "0.10.2"),
            ("xformers", "0.0.32.post1"),
        )
    )
    _write_probe_interpreter(
        prefix / "runtime/paddle-client/bin/python",
        client_wheels,
    )
    _write_probe_interpreter(
        prefix / "runtime/paddle-server/bin/python",
        server_wheels,
    )

    artifacts: list[PaddleModelArtifact] = []
    for key in PADDLE_ARTIFACT_KEYS:
        relative = PADDLE_MODELS_RELATIVE_ROOT / key
        model_dir = prefix / relative.as_posix()
        model_dir.mkdir(parents=True)
        if key == "vl-recognition":
            _write_vl_model(model_dir)
        else:
            _write_inference_model(model_dir, key)
        identity = compute_model_tree(model_dir)
        artifacts.append(
            PaddleModelArtifact(
                key=key,
                id=PADDLE_ARTIFACT_IDS[key],
                revision=PADDLE_ARTIFACT_REVISIONS[key],
                path=relative.as_posix(),
                digest_algorithm=MODEL_TREE_DIGEST_ALGORITHM,
                digest=identity.digest,
                file_count=identity.file_count,
                total_bytes=identity.total_bytes,
            ),
        )
    profile_payload = build_paddle_profile_payload(
        profile_id=_PROFILE_ID,
        profile_revision=_PROFILE_REVISION,
        client_wheels=client_wheels,
        server_wheels=server_wheels,
        artifacts=artifacts,
        server_backend_config="share/docrestore/config/paddle-backend.yaml",
        server_model_name="PaddleOCR-VL-1.6-0.9B",
        server_pipeline_version="v1.6",
    )
    profile_path = prefix / PADDLE_PROFILE_RELATIVE_PATH.as_posix()
    _write_file(
        profile_path,
        (
            json.dumps(
                profile_payload,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8"),
    )
    return _file_sha256(profile_path)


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
    _write_file(
        prefix / "libexec/docrestore/paddle_server_bootstrap.py",
        b"# server bootstrap\n",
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
    profile_digest = _write_paddle_profile(prefix)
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
        "models": [
            {
                "engine": "paddle",
                "id": _PROFILE_ID,
                "revision": _PROFILE_REVISION,
                "manifest_digest": profile_digest,
                "required": True,
            },
        ],
    }
    write_manifest(prefix, payload)
    return prefix, payload
