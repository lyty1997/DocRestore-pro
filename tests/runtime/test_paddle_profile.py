# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""Paddle-only runtime profile、模型树与环境身份契约。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct
from typing import cast

import pytest
from pydantic import ValidationError

from docrestore.runtime import paddle_profile as profile_module
from docrestore.runtime.paddle_profile import (
    MODEL_TREE_DIGEST_ALGORITHM,
    PADDLE_ARTIFACT_IDS,
    PADDLE_ARTIFACT_KEYS,
    PADDLE_ARTIFACT_REVISIONS,
    PADDLE_MODELS_RELATIVE_ROOT,
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_RELATIVE_PATH,
    PADDLE_PROFILE_REVISION,
    PADDLE_SERVER_REQUIRED_DISTRIBUTIONS,
    PADDLE_VL_ARTIFACT_ID,
    PADDLE_VL_PIPELINE_VERSION,
    PADDLE_VL_SERVER_MODEL_NAME,
    PaddleModelArtifact,
    PaddleProfileError,
    PaddleWheelArtifact,
    build_paddle_profile_payload,
    compute_model_tree,
    load_and_verify_paddle_profile,
    verify_paddle_model_content,
)


def _wheel(name: str, version: str = "1.0.0") -> PaddleWheelArtifact:
    filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
    return PaddleWheelArtifact(
        filename=filename,
        name=name,
        version=version,
        sha256=hashlib.sha256(filename.encode()).hexdigest(),
        size=len(filename),
    )


def _wheels(*names: str) -> tuple[PaddleWheelArtifact, ...]:
    return tuple(
        sorted(
            (_wheel(name) for name in names),
            key=lambda wheel: (
                wheel.name.replace("_", "-").lower(),
                wheel.version,
                wheel.filename,
            ),
        ),
    )


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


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
    ).encode("utf-8")
    path.write_bytes(struct.pack("<Q", len(header)) + header + data)


def _materialize_inference_model(model_dir: Path, key: str) -> None:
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
    (model_dir / "inference.yml").write_text(
        "\n".join(yaml_lines) + "\n",
        encoding="utf-8",
    )
    _write_json(
        model_dir / "inference.json",
        {
            "base_code": {"magic": "pir"},
            "program": {"regions": [{}]},
        },
    )
    (model_dir / "inference.pdiparams").write_bytes(b"parameters")


def _materialize_vl_model(model_dir: Path) -> None:
    (model_dir / "inference.yml").write_text(
        "Global:\n  model_name: PaddleOCR-VL-1.6-0.9B\n",
        encoding="utf-8",
    )
    for filename in (
        "configuration_paddleocr_vl.py",
        "image_processing_paddleocr_vl.py",
        "modeling_paddleocr_vl.py",
        "processing_paddleocr_vl.py",
    ):
        (model_dir / filename).write_text("# model code\n", encoding="utf-8")
    _write_json(
        model_dir / "config.json",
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
                    "image_processing_paddleocr_vl.PaddleOCRVLImageProcessor"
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
    (model_dir / "tokenizer.model").write_bytes(b"sentencepiece")
    _write_fake_safetensors(model_dir / "model.safetensors")


def _materialize_models(prefix: Path) -> tuple[PaddleModelArtifact, ...]:
    artifacts: list[PaddleModelArtifact] = []
    for key in PADDLE_ARTIFACT_KEYS:
        model_dir = prefix / PADDLE_MODELS_RELATIVE_ROOT.as_posix() / key
        model_dir.mkdir(parents=True)
        if key == "vl-recognition":
            _materialize_vl_model(model_dir)
        else:
            _materialize_inference_model(model_dir, key)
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
    return tuple(artifacts)


def _profile_payload(prefix: Path) -> dict[str, object]:
    artifacts = _materialize_models(prefix)
    return build_paddle_profile_payload(
        profile_id=PADDLE_PROFILE_ID,
        profile_revision=PADDLE_PROFILE_REVISION,
        client_wheels=_wheels(
            "lxml",
            "paddleocr",
            "paddlepaddle-gpu",
            "paddlex",
        ),
        server_wheels=_wheels(
            "flash-attn",
            "paddlex",
            "torch",
            "vllm",
            "xformers",
        ),
        artifacts=artifacts,
        server_backend_config="share/docrestore/config/backend.yaml",
        server_model_name=PADDLE_VL_SERVER_MODEL_NAME,
        server_pipeline_version=PADDLE_VL_PIPELINE_VERSION,
    )


def _write_profile(prefix: Path, payload: dict[str, object]) -> tuple[Path, str]:
    path = prefix / PADDLE_PROFILE_RELATIVE_PATH.as_posix()
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode()
    path.write_bytes(encoded)
    return path, hashlib.sha256(encoded).hexdigest()


def _prepare_release_files(prefix: Path) -> None:
    for relative in (
        "runtime/paddle-client/bin/python",
        "runtime/paddle-server/bin/python",
    ):
        executable = prefix / relative
        executable.parent.mkdir(parents=True)
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o755)
    config = prefix / "share/docrestore/config/backend.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("enforce_eager: true\n", encoding="utf-8")


def _mock_installed_versions(
    interpreter: Path,
) -> dict[str, str]:
    if "paddle-client" in interpreter.parts:
        return {
            "lxml": "1.0.0",
            "paddleocr": "1.0.0",
            "paddlepaddle-gpu": "1.0.0",
            "paddlex": "1.0.0",
        }
    return {
        "flash-attn": "1.0.0",
        "paddlex": "1.0.0",
        "torch": "1.0.0",
        "vllm": "1.0.0",
        "xformers": "1.0.0",
    }


def test_model_tree_is_path_and_content_sensitive_but_normalises_mode(
    tmp_path: Path,
) -> None:
    root = tmp_path / "model"
    root.mkdir()
    model_file = root / "weights.bin"
    model_file.write_bytes(b"one")
    first = compute_model_tree(root)
    model_file.write_bytes(b"two")
    second = compute_model_tree(root)
    model_file.rename(root / "renamed.bin")
    third = compute_model_tree(root)
    (root / "renamed.bin").chmod(0o664)
    fourth = compute_model_tree(root)

    assert len({first.digest, second.digest, third.digest}) == 3
    assert fourth == third
    assert third.file_count == 1
    assert third.total_bytes == 3


@pytest.mark.parametrize("forbidden", [".cache", "__pycache__", ".git"])
def test_model_tree_rejects_hidden_download_or_source_cache(
    tmp_path: Path,
    forbidden: str,
) -> None:
    root = tmp_path / "model"
    hidden = root / forbidden
    hidden.mkdir(parents=True)
    (hidden / "payload").write_bytes(b"forbidden")

    with pytest.raises(PaddleProfileError, match="禁止"):
        compute_model_tree(root)


def test_model_tree_rejects_symlink_and_executable(tmp_path: Path) -> None:
    root = tmp_path / "model"
    root.mkdir()
    target = tmp_path / "outside"
    target.write_bytes(b"outside")
    (root / "linked").symlink_to(target)

    with pytest.raises(PaddleProfileError, match="普通文件"):
        compute_model_tree(root)

    (root / "linked").unlink()
    executable = root / "weights.bin"
    executable.write_bytes(b"weights")
    executable.chmod(0o755)
    with pytest.raises(PaddleProfileError, match="可执行"):
        compute_model_tree(root)


@pytest.mark.parametrize("line_ending", [b"\n", b"\r\n"])
def test_model_tree_rejects_git_lfs_pointer_by_first_line(
    tmp_path: Path,
    line_ending: bytes,
) -> None:
    root = tmp_path / "model"
    root.mkdir()
    (root / "payload.bin").write_bytes(
        b"version https://git-lfs.github.com/spec/v1"
        + line_ending
        + b"malformed extension\n",
    )

    with pytest.raises(PaddleProfileError, match="Git LFS") as raised:
        compute_model_tree(root)

    assert raised.value.code == "MODEL_VERSION_MISMATCH"


@pytest.mark.parametrize(
    ("key", "yaml_payload", "expected_error"),
    [
        (
            "doc-unwarping",
            "Global:\n  model_name: WrongModel\n",
            "model_name",
        ),
        (
            "structure-layout",
            "Global:\n  model_name: PP-DocLayout_plus-L\narch: CNN\n",
            "arch",
        ),
        (
            "text-detection",
            (
                "Global:\n  model_name: PP-OCRv6_medium_det\n"
                "PostProcess:\n  name: CTCLabelDecode\n"
            ),
            "PostProcess",
        ),
        (
            "text-recognition",
            (
                "Global:\n  model_name: PP-OCRv6_medium_rec\n"
                "PostProcess:\n  name: CTCLabelDecode\n  character_dict: []\n"
            ),
            "character_dict",
        ),
    ],
)
def test_inference_content_rejects_wrong_yaml_identity(
    tmp_path: Path,
    key: str,
    yaml_payload: str,
    expected_error: str,
) -> None:
    root = tmp_path / key
    root.mkdir()
    _materialize_inference_model(root, key)
    (root / "inference.yml").write_text(yaml_payload, encoding="utf-8")

    with pytest.raises(PaddleProfileError, match=expected_error):
        verify_paddle_model_content(key, root)


def test_inference_content_rejects_duplicate_yaml_and_non_pir_json(
    tmp_path: Path,
) -> None:
    root = tmp_path / "model"
    root.mkdir()
    _materialize_inference_model(root, "text-detection")
    (root / "inference.yml").write_text(
        "Global:\n  model_name: PP-OCRv6_medium_det\n"
        "Global:\n  model_name: PP-OCRv6_medium_det\n",
        encoding="utf-8",
    )
    with pytest.raises(PaddleProfileError, match="YAML"):
        verify_paddle_model_content("text-detection", root)

    _materialize_inference_model(root, "text-detection")
    _write_json(
        root / "inference.json",
        {"base_code": {"magic": "legacy"}, "program": {"regions": [{}]}},
    )
    with pytest.raises(PaddleProfileError, match="PIR"):
        verify_paddle_model_content("text-detection", root)


def test_vl_content_accepts_indexed_safetensors_without_fixed_shard_names(
    tmp_path: Path,
) -> None:
    root = tmp_path / "vl-recognition"
    root.mkdir()
    _materialize_vl_model(root)
    (root / "model.safetensors").unlink()
    for filename in ("weights-a.safetensors", "weights-final.safetensors"):
        _write_fake_safetensors(root / filename)
    _write_json(
        root / "model.safetensors.index.json",
        {
            "weight_map": {
                "layer.0": "weights-a.safetensors",
                "layer.1": "weights-final.safetensors",
            },
        },
    )

    verify_paddle_model_content("vl-recognition", root)


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("config", "config 身份"),
        ("processor", "必需文件"),
        ("tokenizer", "tokenizer identity"),
        ("weights", "safetensors"),
        ("lfs", "Git LFS"),
    ],
)
def test_vl_content_rejects_identity_and_weight_placeholders(
    tmp_path: Path,
    mutation: str,
    expected_error: str,
) -> None:
    root = tmp_path / "vl-recognition"
    root.mkdir()
    _materialize_vl_model(root)
    if mutation == "config":
        config = json.loads((root / "config.json").read_text(encoding="utf-8"))
        config["model_type"] = "wrong"
        _write_json(root / "config.json", config)
    elif mutation == "processor":
        (root / "processing_paddleocr_vl.py").unlink()
    elif mutation == "tokenizer":
        _write_json(root / "tokenizer.json", {"model": {"type": "BPE", "vocab": {}}})
    elif mutation == "weights":
        (root / "model.safetensors").write_bytes(b"not-a-safetensors-file")
    else:
        (root / "README.md").write_bytes(
            b"version https://git-lfs.github.com/spec/v1\n",
        )

    with pytest.raises(PaddleProfileError, match=expected_error):
        verify_paddle_model_content("vl-recognition", root)


def test_load_verifies_profile_environments_and_all_model_trees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / "prefix"
    _prepare_release_files(prefix)
    payload = _profile_payload(prefix)
    profile_path, digest = _write_profile(prefix, payload)
    monkeypatch.setattr(
        profile_module,
        "_installed_distribution_versions",
        _mock_installed_versions,
    )

    verified = load_and_verify_paddle_profile(
        profile_path,
        prefix=prefix,
        expected_id=PADDLE_PROFILE_ID,
        expected_revision=PADDLE_PROFILE_REVISION,
        expected_digest=digest,
    )

    assert verified.digest == digest
    assert verified.client_python == prefix / "runtime/paddle-client/bin/python"
    assert verified.artifact_for_slot("vl_recognition").key == "vl-recognition"
    assert verified.profile.server.model_name == PADDLE_VL_SERVER_MODEL_NAME
    assert (
        verified.profile.server.pipeline_version
        == PADDLE_VL_PIPELINE_VERSION
    )
    assert set(verified.model_dirs) == set(PADDLE_ARTIFACT_KEYS)


def test_profile_rejects_model_tamper_after_rebinding_outer_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / "prefix"
    _prepare_release_files(prefix)
    payload = _profile_payload(prefix)
    profile_path, digest = _write_profile(prefix, payload)
    target = prefix / PADDLE_MODELS_RELATIVE_ROOT.as_posix()
    (target / "vl-recognition/config.json").write_text(
        "tampered",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        profile_module,
        "_installed_distribution_versions",
        _mock_installed_versions,
    )

    with pytest.raises(PaddleProfileError) as raised:
        load_and_verify_paddle_profile(
            profile_path,
            prefix=prefix,
            expected_id=PADDLE_PROFILE_ID,
            expected_revision=PADDLE_PROFILE_REVISION,
            expected_digest=digest,
        )

    assert raised.value.code == "MODEL_VERSION_MISMATCH"


def test_profile_rejects_extra_installed_distribution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / "prefix"
    _prepare_release_files(prefix)
    payload = _profile_payload(prefix)
    profile_path, digest = _write_profile(prefix, payload)

    def extra_distribution(interpreter: Path) -> dict[str, str]:
        return {**_mock_installed_versions(interpreter), "undeclared": "9.9"}

    monkeypatch.setattr(
        profile_module,
        "_installed_distribution_versions",
        extra_distribution,
    )

    with pytest.raises(PaddleProfileError) as raised:
        load_and_verify_paddle_profile(
            profile_path,
            prefix=prefix,
            expected_id=PADDLE_PROFILE_ID,
            expected_revision=PADDLE_PROFILE_REVISION,
            expected_digest=digest,
        )

    assert raised.value.code == "RUNTIME_VERSION_MISMATCH"


def test_profile_requires_fixed_slots_and_artifact_paths(tmp_path: Path) -> None:
    prefix = tmp_path / "prefix"
    payload = _profile_payload(prefix)
    slots = cast(dict[str, object], payload["slots"])
    slots["vl_layout"] = "vl-recognition"

    with pytest.raises(ValidationError):
        profile_module.PaddleRuntimeProfile.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "alternate-paddle-suite"),
        ("revision", "alternate-profile-v1"),
    ],
)
def test_profile_schema_rejects_aggregate_identity_drift(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    payload = _profile_payload(tmp_path / "prefix")
    identity = cast(dict[str, object], payload["profile"])
    identity[field] = value

    with pytest.raises(ValidationError, match="固定供应链身份"):
        profile_module.PaddleRuntimeProfile.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model_name", PADDLE_VL_ARTIFACT_ID),
        ("pipeline_version", "v1"),
    ],
)
def test_profile_rejects_server_model_pipeline_version_drift(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    payload = _profile_payload(tmp_path / "prefix")
    server = cast(dict[str, object], payload["server"])
    server[field] = value

    with pytest.raises(ValidationError):
        profile_module.PaddleRuntimeProfile.model_validate(payload)


def test_profile_rejects_vl_artifact_identity_drift(tmp_path: Path) -> None:
    payload = _profile_payload(tmp_path / "prefix")
    artifacts = cast(list[object], payload["artifacts"])
    vl_artifact = next(
        cast(dict[str, object], artifact)
        for artifact in artifacts
        if cast(dict[str, object], artifact)["key"] == "vl-recognition"
    )
    vl_artifact["id"] = PADDLE_VL_SERVER_MODEL_NAME

    with pytest.raises(ValidationError, match="固定模型 ID"):
        profile_module.PaddleRuntimeProfile.model_validate(payload)


def test_canvas_migration_rejects_legacy_profile_and_rebound_line_models(
    tmp_path: Path,
) -> None:
    """旧安装缺前置行模型，已有 v6 结构槽也不能代替实际验收的 v5 槽。"""
    payload = _profile_payload(tmp_path / "prefix")
    with pytest.raises(ValidationError, match="schema_version"):
        profile_module.PaddleRuntimeProfile.model_validate({
            **payload, "schema_version": 1,
        })
    slots = cast(dict[str, str], payload["slots"])
    slots["canvas_text_detection"] = slots["structure_text_detection"]
    with pytest.raises(ValidationError, match="canvas-text-detection"):
        profile_module.PaddleRuntimeProfile.model_validate(payload)


def test_profile_rejects_non_vl_artifact_identity_drift(tmp_path: Path) -> None:
    payload = _profile_payload(tmp_path / "prefix")
    artifacts = cast(list[object], payload["artifacts"])
    artifact = next(
        cast(dict[str, object], item)
        for item in artifacts
        if cast(dict[str, object], item)["key"] == "text-detection"
    )
    artifact["id"] = "different-detector"

    with pytest.raises(ValidationError, match="固定模型 ID"):
        profile_module.PaddleRuntimeProfile.model_validate(payload)


@pytest.mark.parametrize(
    "revision",
    ["arbitrary-label", "0" * 40, "A" * 40],
)
def test_profile_rejects_unpinned_or_wrong_artifact_revision(
    tmp_path: Path,
    revision: str,
) -> None:
    payload = _profile_payload(tmp_path / "prefix")
    artifacts = cast(list[object], payload["artifacts"])
    artifact = cast(dict[str, object], artifacts[0])
    artifact["revision"] = revision

    with pytest.raises(ValidationError, match="revision"):
        profile_module.PaddleRuntimeProfile.model_validate(payload)


@pytest.mark.parametrize("missing", ["flash-attn", "xformers"])
def test_profile_rejects_missing_server_plugin_distribution(
    tmp_path: Path,
    missing: str,
) -> None:
    """profile 本身不得接受 CPU builder 上可伪装成功的 server 锁。"""
    assert missing in PADDLE_SERVER_REQUIRED_DISTRIBUTIONS
    payload = _profile_payload(tmp_path / "prefix")
    environments = cast(dict[str, object], payload["environments"])
    server = cast(dict[str, object], environments["server"])
    wheels = cast(list[object], server["wheels"])
    server["wheels"] = [
        item
        for item in wheels
        if cast(dict[str, object], item)["name"] != missing
    ]

    with pytest.raises(ValidationError, match="server wheel 集缺少"):
        profile_module.PaddleRuntimeProfile.model_validate(payload)
