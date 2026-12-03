# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""base fragment 与 Paddle runtime prefix provenance 合并回归。"""

from __future__ import annotations

import base64
import hashlib
import json
from email.parser import Parser
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from docrestore.runtime import provenance as provenance_module
from docrestore.runtime import staging as staging_module
from docrestore.runtime.manifest import RuntimeManifest
from docrestore.runtime.paddle_profile import (
    MODEL_TREE_DIGEST_ALGORITHM,
    PADDLE_ARTIFACT_IDS,
    PADDLE_ARTIFACT_KEYS,
    PADDLE_ARTIFACT_REVISIONS,
    PADDLE_MODELS_RELATIVE_ROOT,
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_REVISION,
    PaddleModelArtifact,
    PaddleRuntimeProfile,
)
from docrestore.runtime.provenance import (
    ProvenanceBuildError,
    ProvenanceBuildSpec,
    build_combined_provenance,
)
from docrestore.runtime.rootfs import RootfsProvenance


_VERSION = "1.0.0"


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _write(path: Path, payload: bytes, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    path.chmod(mode)


def _record_hash(payload: bytes) -> str:
    digest = hashlib.sha256(payload).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _write_distribution(root: Path, name: str) -> None:
    site = root / "lib/python3.12/site-packages"
    module = b"VALUE = 1\n"
    metadata = (
        f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\nLicense-Expression: MIT\n"
    ).encode()
    license_payload = b"MIT fixture license\n"
    dist_info = site / f"{name}-1.0.dist-info"
    _write(site / f"{name}.py", module)
    _write(dist_info / "METADATA", metadata)
    _write(dist_info / "LICENSE", license_payload)
    record_rows = (
        f"{name}.py,{_record_hash(module)},{len(module)}\n"
        f"{name}-1.0.dist-info/LICENSE,{_record_hash(license_payload)},"
        f"{len(license_payload)}\n"
        f"{name}-1.0.dist-info/METADATA,{_record_hash(metadata)},"
        f"{len(metadata)}\n"
        f"{name}-1.0.dist-info/RECORD,,\n"
    )
    _write(dist_info / "RECORD", record_rows.encode())


def _model_artifacts(prefix: Path) -> tuple[PaddleModelArtifact, ...]:
    artifacts: list[PaddleModelArtifact] = []
    for key in PADDLE_ARTIFACT_KEYS:
        model_root = prefix / PADDLE_MODELS_RELATIVE_ROOT.as_posix() / key
        license_name = "mit" if key == "vl-recognition" else "apache-2.0"
        _write(
            model_root / "README.md",
            f"---\nlicense: {license_name}\n---\n# fixture\n".encode(),
        )
        artifacts.append(
            PaddleModelArtifact(
                key=key,
                id=PADDLE_ARTIFACT_IDS[key],
                revision=PADDLE_ARTIFACT_REVISIONS[key],
                path=(PADDLE_MODELS_RELATIVE_ROOT / key).as_posix(),
                digest_algorithm=MODEL_TREE_DIGEST_ALGORITHM,
                digest="a" * 64,
                file_count=1,
                total_bytes=1,
            ),
        )
    return tuple(artifacts)


def _role(relative: str) -> str:
    if relative.startswith("runtime/control/"):
        return "control-runtime"
    if relative.startswith("runtime/paddle-client/"):
        return "paddle-client-runtime"
    if relative.startswith("runtime/paddle-server/"):
        return "paddle-server-runtime"
    if relative.startswith(f"{PADDLE_MODELS_RELATIVE_ROOT.as_posix()}/"):
        return "paddle-model"
    if relative == "share/docrestore/paddle-runtime.json":
        return "paddle-profile"
    if relative.startswith("share/docrestore/frontend/"):
        return "frontend"
    raise AssertionError(relative)


def _manifest(prefix: Path) -> RuntimeManifest:
    manifest_path = "share/docrestore/runtime-manifest.json"
    files: list[dict[str, object]] = []
    for path in sorted(item for item in prefix.rglob("*") if item.is_file()):
        relative = path.relative_to(prefix).as_posix()
        if relative == manifest_path:
            continue
        path_stat = path.stat(follow_symlinks=False)
        files.append(
            {
                "mode": f"{stat.S_IMODE(path_stat.st_mode):04o}",
                "path": relative,
                "role": _role(relative),
                "sha256": _sha256(path.read_bytes()),
                "size": path_stat.st_size,
            },
        )
    profile = prefix / "share/docrestore/paddle-runtime.json"
    return RuntimeManifest.model_validate(
        {
            "build": {
                "build_id": "provenance-fixture",
                "core_version": _VERSION,
                "runtime_version": _VERSION,
                "source_revision": "a" * 40,
            },
            "files": files,
            "frontend": {
                "digest": "b" * 64,
                "digest_algorithm": "sha256-tree-v1",
                "path": "share/docrestore/frontend",
                "version": _VERSION,
            },
            "models": [
                {
                    "engine": "paddle",
                    "id": PADDLE_PROFILE_ID,
                    "manifest_digest": _sha256(profile.read_bytes()),
                    "required": True,
                    "revision": PADDLE_PROFILE_REVISION,
                },
            ],
            "protocols": {"api": "v1", "workers": {"paddle": "jsonl-v1"}},
            "schema_version": 1,
        },
    )


def _base_fragment(root: Path) -> tuple[Path, dict[str, object]]:
    base = b"fixture controlled base\n"
    notice = b"fixture base notice\n"
    _write(root / "base-rootfs.tar.gz", base)
    _write(root / "notices/base.txt", notice)
    payload: dict[str, object] = {
        "base_build": {
            "base_rootfs_sha256": _sha256(base),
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
            "cleanup_policy": "ubuntu-oci-deb-cleanup-v1",
            "oci_config_digest": f"sha256:{'2' * 64}",
            "oci_layer_diff_ids": [f"sha256:{'4' * 64}"],
            "oci_layer_digests": [f"sha256:{'3' * 64}"],
            "oci_manifest_digest": f"sha256:{'1' * 64}",
            "package_lock_sha256": "5" * 64,
            "packages": [
                {
                    "architecture": "amd64",
                    "deb_sha256": "6" * 64,
                    "installed_tree_sha256": "7" * 64,
                    "name": "fixture-base",
                    "notice_target": "base.txt",
                    "source_kind": "deb",
                    "version": "1",
                },
            ],
            "recipe_version": "ubuntu-oci-deb-v1",
            "removed_paths": [
                ".dockerenv",
                "etc/hostname",
                "etc/hosts",
                "etc/resolv.conf",
            ],
        },
        "components": [
            {
                "bom_ref": "pkg:generic/fixture-base@1",
                "licenses": ["MIT"],
                "name": "fixture-base",
                "sha256": _sha256(base),
                "source": "fixture",
                "type": "operating-system",
                "version": "1",
            },
        ],
        "files": [
            {
                "kind": "file",
                "license": "MIT",
                "owner": "dpkg:fixture-base:amd64",
                "path": "etc/fixture",
                "scope": "base-rootfs",
                "sha256": "8" * 64,
                "source": "fixture-base",
                "version": "1",
            },
        ],
        "leak_markers": ["fixture-secret-sentinel"],
        "notices": [
            {
                "license": "MIT",
                "path": "notices/base.txt",
                "sha256": _sha256(notice),
                "source": "fixture-base",
                "target": "base.txt",
                "version": "1",
            },
        ],
        "schema_version": 2,
    }
    path = root / "base-provenance-fragment.json"
    _write(path, json.dumps(payload, sort_keys=True).encode() + b"\n")
    return path, payload


def _verified_prefix(prefix: Path) -> provenance_module._VerifiedPrefix:
    for environment in ("control", "paddle-client", "paddle-server"):
        _write_distribution(prefix / f"runtime/{environment}", "example")
    artifacts = _model_artifacts(prefix)
    _write(prefix / "share/docrestore/frontend/index.html", b"<!doctype html>\n")
    _write(prefix / "share/docrestore/paddle-runtime.json", b"{}\n")
    _write(prefix / "share/docrestore/runtime-manifest.json", b"manifest\n")
    manifest = _manifest(prefix)
    profile = PaddleRuntimeProfile.model_construct(artifacts=artifacts)
    return provenance_module._VerifiedPrefix(
        prefix=prefix,
        manifest=manifest,
        manifest_sha256=_sha256(b"manifest\n"),
        profile=profile,
        python_version="3.12.3",
        frontend_lock_sha256="9" * 64,
    )


def test_combines_exact_base_and_prefix_provenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    fragment, base_payload = _base_fragment(source)
    verified = _verified_prefix(tmp_path / "prefix")
    monkeypatch.setattr(
        provenance_module,
        "_verify_prefix_contract",
        lambda _prefix: verified,
    )
    monkeypatch.setattr(
        staging_module,
        "_paddle_server_runtime_subtrees",
        lambda _root: frozenset(),
    )

    result_a = build_combined_provenance(
        ProvenanceBuildSpec(fragment, verified.prefix, source / "combined-a.json"),
    )
    result_b = build_combined_provenance(
        ProvenanceBuildSpec(fragment, verified.prefix, source / "combined-b.json"),
    )

    assert result_a.sha256 == result_b.sha256
    assert result_a.distribution_count == 3
    assert result_a.model_count == len(PADDLE_ARTIFACT_KEYS)
    assert result_a.target.read_bytes() == result_b.target.read_bytes()
    payload = json.loads(result_a.target.read_text())
    RootfsProvenance.model_validate(payload)
    assert payload["base_build"] == base_payload["base_build"]
    assert payload["notices"] == base_payload["notices"]
    assert payload["leak_markers"] == base_payload["leak_markers"]
    base_files = [item for item in payload["files"] if item["scope"] == "base-rootfs"]
    assert base_files == base_payload["files"]

    actual = {
        path.relative_to(verified.prefix).as_posix()
        for path in verified.prefix.rglob("*")
        if path.is_file()
    }
    prefix_files = {
        item["path"]: item
        for item in payload["files"]
        if item["scope"] == "runtime-prefix"
    }
    assert set(prefix_files) == actual
    project_profile = prefix_files["share/docrestore/paddle-runtime.json"]
    assert project_profile["license"] == "Apache-2.0"
    project_manifest = prefix_files["share/docrestore/runtime-manifest.json"]
    assert project_manifest["license"] == "Apache-2.0"
    distribution_file = prefix_files[
        "runtime/control/lib/python3.12/site-packages/example.py"
    ]
    assert distribution_file["source"] == "python-distribution:example"
    assert distribution_file["license"] == "MIT"
    model_file = prefix_files["share/docrestore/models/paddle/vl-recognition/README.md"]
    assert model_file["source"] == "paddle-model:PaddleOCR-VL-1.6"
    assert model_file["license"] == "MIT"


def test_rejects_record_hash_tampering_without_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    fragment, _payload = _base_fragment(source)
    verified = _verified_prefix(tmp_path / "prefix")
    monkeypatch.setattr(
        provenance_module,
        "_verify_prefix_contract",
        lambda _prefix: verified,
    )
    monkeypatch.setattr(
        staging_module,
        "_paddle_server_runtime_subtrees",
        lambda _root: frozenset(),
    )
    package_file = (
        verified.prefix / "runtime/control/lib/python3.12/site-packages/example.py"
    )
    package_file.write_bytes(b"tampered\n")
    target = source / "combined.json"

    with pytest.raises(ProvenanceBuildError, match="RECORD"):
        build_combined_provenance(
            ProvenanceBuildSpec(fragment, verified.prefix, target),
        )
    assert not target.exists()


def test_exclusive_provenance_write_preserves_concurrent_target(
    tmp_path: Path,
) -> None:
    """耗时构建期间出现的 target 不得被 provenance 发布覆盖。"""
    target = tmp_path / "combined.json"
    target.write_bytes(b"concurrent winner\n")

    with pytest.raises(ProvenanceBuildError, match="构建期间已存在"):
        provenance_module._write_exclusive(target, b"candidate\n")

    assert target.read_bytes() == b"concurrent winner\n"
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_combined_provenance_computes_result_digest_before_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """combined provenance 发布后不得再计算大 payload 摘要。"""
    source = tmp_path / "source"
    source.mkdir()
    fragment, _payload = _base_fragment(source)
    verified = _verified_prefix(tmp_path / "prefix")
    target = source / "combined.json"
    original_sha256 = hashlib.sha256

    def reject_postpublish_hash(
        payload: bytes = b"",
        *,
        usedforsecurity: bool = True,
    ) -> object:
        if target.exists():
            raise OSError("postpublish provenance hash must not run")
        return original_sha256(payload, usedforsecurity=usedforsecurity)

    monkeypatch.setattr(
        provenance_module,
        "_verify_prefix_contract",
        lambda _prefix: verified,
    )
    monkeypatch.setattr(
        staging_module,
        "_paddle_server_runtime_subtrees",
        lambda _root: frozenset(),
    )
    monkeypatch.setattr(hashlib, "sha256", reject_postpublish_hash)

    result = build_combined_provenance(
        ProvenanceBuildSpec(fragment, verified.prefix, target),
    )

    assert result.sha256 == original_sha256(target.read_bytes()).hexdigest()


def test_rejects_unresolved_distribution_and_model_license() -> None:
    unresolved = Parser().parsestr(
        "Metadata-Version: 2.4\nName: opaque\nVersion: 1\nLicense: UNKNOWN\n",
    )
    with pytest.raises(ProvenanceBuildError, match="许可证元数据"):
        provenance_module._metadata_license(unresolved)


def test_resolves_license_text_and_dist_info_material_without_package_allowlist(
    tmp_path: Path,
) -> None:
    inline_mit = Parser().parsestr(
        "Metadata-Version: 2.4\n"
        "Name: inline-license\n"
        "Version: 1\n"
        "License: MIT License\n"
        "        Permission is hereby granted, free of charge, to any person "
        "obtaining a copy\n"
        '        The Software is provided "AS IS", without warranty of any kind\n',
    )
    assert provenance_module._metadata_license(inline_mit) == "MIT"

    dist_info = tmp_path / "opaque-1.dist-info"
    _write(
        dist_info / "licenses/LICENSE",
        b"Apache License\nVersion 2.0, January 2004\n"
        b"TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION\n",
    )
    material_only = Parser().parsestr(
        "Metadata-Version: 2.4\nName: opaque\nVersion: 1\n",
    )
    assert (
        provenance_module._metadata_license(
            material_only,
            dist_info=dist_info,
        )
        == "Apache-2.0"
    )


def test_rejects_base_notice_tampering_before_prefix_verification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    fragment, _payload = _base_fragment(source)
    (source / "notices/base.txt").write_bytes(b"tampered\n")
    called = False

    def verify_prefix(_prefix: Path) -> provenance_module._VerifiedPrefix:
        nonlocal called
        called = True
        raise AssertionError

    monkeypatch.setattr(provenance_module, "_verify_prefix_contract", verify_prefix)
    with pytest.raises(ProvenanceBuildError, match="notice SHA-256"):
        build_combined_provenance(
            ProvenanceBuildSpec(fragment, tmp_path / "prefix", source / "out.json"),
        )
    assert called is False


def test_cli_reports_stable_failure_without_host_paths(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[2] / "scripts/build_rootfs_provenance.py"
    missing = tmp_path / "private-build-root/base-fragment.json"
    result = subprocess.run(  # noqa: S603
        (
            sys.executable,
            str(script),
            "--base-fragment",
            str(missing),
            "--runtime-prefix",
            str(tmp_path / "private-prefix"),
            "--target",
            str(tmp_path / "combined.json"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    payload = json.loads(result.stderr)
    assert result.returncode == 2
    assert payload == {
        "code": "ROOTFS_PROVENANCE_BUILD_FAILED",
        "detail": "base fragment不存在或不可访问",
        "schema_version": 1,
        "status": "failed",
    }
    assert str(tmp_path) not in result.stderr
