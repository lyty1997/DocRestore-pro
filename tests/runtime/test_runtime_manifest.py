# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""runtime manifest 与 prefix 完整性契约。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from docrestore.runtime.manifest import (
    RuntimeManifestError,
    compute_frontend_tree_digest,
    load_runtime_manifest,
    verify_runtime_manifest,
)


def _write_manifest(prefix: Path, payload: dict[str, Any]) -> Path:
    path = prefix / "share/docrestore/runtime-manifest.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=True, sort_keys=True),
        encoding="utf-8",
    )
    path.chmod(0o644)
    return path


def _core_version(payload: dict[str, Any]) -> str:
    build = payload["build"]
    assert isinstance(build, dict)
    version = build["core_version"]
    assert isinstance(version, str)
    return version


def _model(
    engine: str,
    model_id: str,
    revision: str,
    digest_character: str,
    *,
    required: bool,
) -> dict[str, object]:
    return {
        "engine": engine,
        "id": model_id,
        "revision": revision,
        "manifest_digest": digest_character * 64,
        "required": required,
    }


def test_accepts_exact_stager_contract(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix

    verified = verify_runtime_manifest(
        prefix,
        installed_core_version=_core_version(payload),
    )

    assert verified.frontend_dir == prefix / "share/docrestore/frontend"
    assert verified.manifest.build.build_id == "test-build-1"


@pytest.mark.parametrize(
    "models",
    [
        [
            _model("paddle", "model-a", "revision-1", "d", required=True),
            _model("paddle", "model-a", "revision-1", "d", required=True),
        ],
        [
            _model("paddle", "model-z", "revision-1", "d", required=True),
            _model("paddle", "model-a", "revision-2", "e", required=False),
        ],
        [
            _model("paddle", "model-a", "revision-1", "d", required=True),
            _model("paddle", "model-b", "revision-2", "e", required=True),
        ],
        [
            _model("paddle", "model-a", "revision-1", "d", required=False),
        ],
    ],
    ids=[
        "duplicate-identity",
        "unstable-order",
        "multiple-required-per-engine",
        "no-required-model",
    ],
)
def test_rejects_ambiguous_model_handshake_contract(
    runtime_prefix: tuple[Path, dict[str, Any]],
    models: list[dict[str, object]],
) -> None:
    prefix, payload = runtime_prefix
    payload["models"] = models
    _write_manifest(prefix, payload)

    with pytest.raises(RuntimeManifestError) as raised:
        load_runtime_manifest(
            prefix / "share/docrestore/runtime-manifest.json",
        )

    assert raised.value.code == "RUNTIME_MANIFEST_INVALID"


def test_rejects_model_engine_without_declared_worker(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix
    payload["models"] = [
        _model("deepseek", "DeepSeek-OCR-2", "revision-1", "d", required=True),
    ]
    _write_manifest(prefix, payload)

    with pytest.raises(RuntimeManifestError) as raised:
        load_runtime_manifest(
            prefix / "share/docrestore/runtime-manifest.json",
        )

    assert raised.value.code == "RUNTIME_MANIFEST_INVALID"


@pytest.mark.parametrize(
    ("old_relative", "new_relative"),
    [
        (
            "libexec/docrestore/paddle_ocr_worker.py",
            "alternate/paddle_ocr_worker.py",
        ),
        (
            "share/docrestore/config/paddle-backend.yaml",
            "alternate/paddle-backend.yaml",
        ),
        (
            "share/docrestore/config/paddle-backend.yaml",
            "share/docrestore/config/nested/paddle-backend.yaml",
        ),
    ],
)
def test_rejects_worker_and_config_outside_fixed_release_paths(
    runtime_prefix: tuple[Path, dict[str, Any]],
    old_relative: str,
    new_relative: str,
) -> None:
    """role 与 basename 都正确也不能替代固定 release 路径。"""
    prefix, payload = runtime_prefix
    old_path = prefix / old_relative
    new_path = prefix / new_relative
    new_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.rename(new_path)
    files = payload["files"]
    assert isinstance(files, list)
    for record in files:
        assert isinstance(record, dict)
        if record.get("path") == old_relative:
            record["path"] = new_relative
            break
    else:
        pytest.fail("fixture 缺少待移动的 allowlist record")
    files.sort(key=lambda record: str(record["path"]))
    _write_manifest(prefix, payload)

    with pytest.raises(RuntimeManifestError) as raised:
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )

    assert raised.value.code == "RUNTIME_MANIFEST_INVALID"


def test_rejects_relative_traversal_path(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix
    files = payload["files"]
    assert isinstance(files, list)
    first = files[0]
    assert isinstance(first, dict)
    first["path"] = "../outside"
    _write_manifest(prefix, payload)

    with pytest.raises(RuntimeManifestError) as raised:
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )

    assert raised.value.code == "RUNTIME_MANIFEST_INVALID"


def test_rejects_hash_tampering(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix
    (prefix / "libexec/docrestore/paddle_ocr_worker.py").write_bytes(b"tampered")

    with pytest.raises(RuntimeManifestError) as raised:
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )

    assert raised.value.code == "RUNTIME_MANIFEST_INVALID"


def test_rejects_unlisted_extra_file(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix
    (prefix / "unexpected.txt").write_text("unexpected", encoding="utf-8")

    with pytest.raises(RuntimeManifestError, match="allowlist"):
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )


def test_rejects_symlink_even_when_target_is_regular(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
) -> None:
    prefix, payload = runtime_prefix
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (prefix / "linked.txt").symlink_to(outside)

    with pytest.raises(RuntimeManifestError, match="符号链接"):
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )


def test_rejects_frontend_digest_mismatch_after_allowlist_rebound(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix
    asset = prefix / "share/docrestore/frontend/assets/app.js"
    asset.write_bytes(b"export const changed = true;\n")
    files = payload["files"]
    assert isinstance(files, list)
    for record in files:
        assert isinstance(record, dict)
        if record.get("path") == "share/docrestore/frontend/assets/app.js":
            import hashlib

            record["sha256"] = hashlib.sha256(asset.read_bytes()).hexdigest()
            record["size"] = asset.stat().st_size
            break
    _write_manifest(prefix, payload)

    with pytest.raises(RuntimeManifestError) as raised:
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )

    assert raised.value.code == "RUNTIME_FRONTEND_INVALID"


def test_tree_digest_is_path_and_content_sensitive(tmp_path: Path) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "index.html").write_text("one", encoding="utf-8")
    first = compute_frontend_tree_digest(frontend)
    (frontend / "index.html").write_text("two", encoding="utf-8")
    second = compute_frontend_tree_digest(frontend)
    (frontend / "index.html").rename(frontend / "renamed.html")
    third = compute_frontend_tree_digest(frontend)

    assert len({first, second, third}) == 3


def test_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        '{"schema_version":1,"schema_version":1}',
        encoding="utf-8",
    )

    with pytest.raises(RuntimeManifestError, match="重复"):
        load_runtime_manifest(manifest)


def test_rejects_protocol_version_mismatch(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix
    protocols = payload["protocols"]
    assert isinstance(protocols, dict)
    protocols["api"] = "v2"
    _write_manifest(prefix, payload)

    with pytest.raises(RuntimeManifestError) as raised:
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )

    assert raised.value.code == "RUNTIME_VERSION_MISMATCH"


def test_rejects_runtime_version_mismatch(
    runtime_prefix: tuple[Path, dict[str, Any]],
) -> None:
    prefix, payload = runtime_prefix
    build = payload["build"]
    assert isinstance(build, dict)
    build["runtime_version"] = "9.9.9"
    _write_manifest(prefix, payload)

    with pytest.raises(RuntimeManifestError) as raised:
        verify_runtime_manifest(
            prefix,
            installed_core_version=_core_version(payload),
        )

    assert raised.value.code == "RUNTIME_VERSION_MISMATCH"


def test_rejects_prefix_symlink(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
) -> None:
    prefix, payload = runtime_prefix
    linked_prefix = tmp_path / "linked-release"
    linked_prefix.symlink_to(prefix, target_is_directory=True)

    with pytest.raises(RuntimeManifestError, match="符号链接"):
        verify_runtime_manifest(
            linked_prefix,
            installed_core_version=_core_version(payload),
        )
