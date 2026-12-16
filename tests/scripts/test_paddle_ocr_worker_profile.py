# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""Paddle worker 对自包含 aggregate profile 的独立验证。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
from types import ModuleType
import types
from typing import cast

import pytest


_ARTIFACT_IDS = {
    "canvas-text-detection": "PP-OCRv5_mobile_det",
    "canvas-text-recognition": "PP-OCRv5_server_rec",
    "doc-unwarping": "UVDoc",
    "structure-layout": "PP-DocLayout_plus-L",
    "text-detection": "PP-OCRv6_medium_det",
    "text-recognition": "PP-OCRv6_medium_rec",
    "vl-layout": "PP-DocLayoutV3",
    "vl-recognition": "PaddleOCR-VL-1.6",
}
_ARTIFACT_KEYS = tuple(sorted(_ARTIFACT_IDS))
_ARTIFACT_REVISIONS = {
    "canvas-text-detection": "0d63e78e2b680928f6b1747d76a08db6e645efb7",
    "canvas-text-recognition": "b26c3587fda8da3c8ec0ce357214b4d661ff1558",
    "doc-unwarping": "16c3f0ea9c2f0c6a57e24160f7eeaa7574613fa3",
    "structure-layout": "aa52b8528c84f9b1a34ac3a88fe0e576edb9d11d",
    "text-detection": "8e0f56fb2ef86b461d99cfc7ac5c137738985f61",
    "text-recognition": "e5a92bcbc5cc1b494628e458d267778f0704fd7c",
    "vl-layout": "759fee3ee5c7f6038d721b0932fbac806ea39040",
    "vl-recognition": "676e2aad67375fec9c7dcc9740babec7a0d0d110",
}
_SLOTS = {
    "canvas_text_detection": "canvas-text-detection",
    "canvas_text_recognition": "canvas-text-recognition",
    "basic_text_detection": "text-detection",
    "basic_text_recognition": "text-recognition",
    "doc_unwarping": "doc-unwarping",
    "structure_layout": "structure-layout",
    "structure_text_detection": "text-detection",
    "structure_text_recognition": "text-recognition",
    "vl_layout": "vl-layout",
    "vl_recognition": "vl-recognition",
}
_PROFILE_ID = "docrestore-paddle-suite"
_PROFILE_REVISION = "paddleocr-3.7.0-v2"
_RUNTIME_VERSIONS = {
    "paddlepaddle": "3.3.0",
    "paddleocr": "3.7.0",
    "paddlex": "3.7.2",
    "torch": "2.8.0",
    "vllm": "0.10.2",
}
_CLIENT_DISTRIBUTIONS = {
    "paddleocr": "3.7.0",
    "paddlepaddle-gpu": "3.3.0",
    "paddlex": "3.7.2",
}


def _load_worker_module() -> ModuleType:
    module_path = (
        Path(__file__).resolve().parents[2] / "scripts" / "paddle_ocr_worker.py"
    )
    spec = importlib.util.spec_from_file_location(
        "docrestore_test_paddle_worker_profile",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 paddle_ocr_worker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wheel(name: str, version: str) -> dict[str, object]:
    return {
        "filename": f"{name}-{version}-py3-none-any.whl",
        "name": name,
        "version": version,
        "sha256": hashlib.sha256(name.encode("ascii")).hexdigest(),
        "size": len(name),
    }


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


def _materialize_model(path: Path, key: str) -> None:
    if key != "vl-recognition":
        yaml_lines = ["Global:", f"  model_name: {_ARTIFACT_IDS[key]}"]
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
        (path / "inference.yml").write_text(
            "\n".join(yaml_lines) + "\n",
            encoding="utf-8",
        )
        _write_json(
            path / "inference.json",
            {
                "base_code": {"magic": "pir"},
                "program": {"regions": [{}]},
            },
        )
        (path / "inference.pdiparams").write_bytes(b"parameters")
        return

    (path / "inference.yml").write_text(
        "Global:\n  model_name: PaddleOCR-VL-1.6-0.9B\n",
        encoding="utf-8",
    )
    for filename in (
        "configuration_paddleocr_vl.py",
        "image_processing_paddleocr_vl.py",
        "modeling_paddleocr_vl.py",
        "processing_paddleocr_vl.py",
    ):
        (path / filename).write_text("# model code\n", encoding="utf-8")
    _write_json(
        path / "config.json",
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
        path / "tokenizer_config.json",
        {
            "auto_map": processor_auto_map,
            "processor_class": "PaddleOCRVLProcessor",
            "tokenizer_class": "LlamaTokenizer",
        },
    )
    _write_json(
        path / "processor_config.json",
        {
            "auto_map": processor_auto_map,
            "processor_class": "PaddleOCRVLProcessor",
        },
    )
    _write_json(
        path / "preprocessor_config.json",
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
        path / "tokenizer.json",
        {"model": {"type": "BPE", "vocab": {"token": 0}}},
    )
    (path / "tokenizer.model").write_bytes(b"sentencepiece")
    _write_fake_safetensors(path / "model.safetensors")


def _model_tree(path: Path) -> tuple[str, int, int]:
    """用契约公式独立计算测试模型树摘要。"""
    rows: list[bytes] = []
    total_bytes = 0
    for model_file in sorted(item for item in path.rglob("*") if item.is_file()):
        relative = model_file.relative_to(path).as_posix().encode("utf-8")
        content = model_file.read_bytes()
        rows.append(
            relative
            + b"\0"
            + b"0644\0"
            + str(len(content)).encode("ascii")
            + b"\0"
            + hashlib.sha256(content).hexdigest().encode("ascii")
            + b"\n",
        )
        total_bytes += len(content)
    return hashlib.sha256(b"".join(rows)).hexdigest(), len(rows), total_bytes


def _write_profile(
    tmp_path: Path,
) -> tuple[Path, dict[str, object], dict[str, str]]:
    prefix = tmp_path / "runtime-prefix"
    profile_path = prefix / "share/docrestore/paddle-runtime.json"
    profile_path.parent.mkdir(parents=True)
    config_path = prefix / "share/docrestore/config/vllm.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("{}\n", encoding="utf-8")
    client_python = prefix / "runtime/paddle-client/bin/python"
    client_python.parent.mkdir(parents=True)
    client_python.write_bytes(b"#!/usr/bin/python3.12\n")
    client_python.chmod(0o755)

    artifacts: list[dict[str, object]] = []
    model_dirs: dict[str, str] = {}
    for key in _ARTIFACT_KEYS:
        model_dir = prefix / "share/docrestore/models/paddle" / key
        model_dir.mkdir(parents=True)
        _materialize_model(model_dir, key)
        digest, file_count, total_bytes = _model_tree(model_dir)
        model_dirs[key] = str(model_dir)
        artifacts.append(
            {
                "key": key,
                "id": _ARTIFACT_IDS[key],
                "revision": _ARTIFACT_REVISIONS[key],
                "path": f"share/docrestore/models/paddle/{key}",
                "digest_algorithm": "sha256-model-tree-v1",
                "digest": digest,
                "file_count": file_count,
                "total_bytes": total_bytes,
            },
        )

    payload: dict[str, object] = {
        "schema_version": 2,
        "profile": {
            "id": _PROFILE_ID,
            "revision": _PROFILE_REVISION,
            "capabilities": ["basic", "structure", "vl"],
        },
        "environments": {
            "client": {
                "interpreter": "runtime/paddle-client/bin/python",
                "wheels": [
                    _wheel("paddleocr", "3.7.0"),
                    _wheel("paddlepaddle-gpu", "3.3.0"),
                    _wheel("paddlex", "3.7.2"),
                ],
            },
            "server": {
                "interpreter": "runtime/paddle-server/bin/python",
                "wheels": [
                    _wheel("paddlex", "3.7.2"),
                    _wheel("torch", "2.8.0"),
                    _wheel("vllm", "0.10.2"),
                ],
            },
        },
        "runtime_versions": dict(_RUNTIME_VERSIONS),
        "server": {
            "backend_config": "share/docrestore/config/vllm.json",
            "model_name": "PaddleOCR-VL-1.6-0.9B",
            "pipeline_version": "v1.6",
        },
        "artifacts": artifacts,
        "slots": dict(_SLOTS),
    }
    _rewrite_profile(profile_path, payload)
    return profile_path, payload, model_dirs


def _rewrite_profile(profile_path: Path, payload: dict[str, object]) -> str:
    raw = json.dumps(
        payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    profile_path.write_bytes(raw)
    profile_path.chmod(0o644)
    return hashlib.sha256(raw).hexdigest()


def _rebind_model_tree(
    payload: dict[str, object],
    *,
    key: str,
    model_dir: Path,
) -> None:
    digest, file_count, total_bytes = _model_tree(model_dir)
    artifacts = cast(list[object], payload["artifacts"])
    artifact = next(
        cast(dict[str, object], item)
        for item in artifacts
        if cast(dict[str, object], item)["key"] == key
    )
    artifact.update(
        {
            "digest": digest,
            "file_count": file_count,
            "total_bytes": total_bytes,
        },
    )


def _profile_kwargs(
    profile_path: Path,
    payload: dict[str, object],
    model_dirs: dict[str, str],
) -> dict[str, object]:
    return {
        "pipeline": "basic",
        "profile_path": str(profile_path),
        "profile_id": _PROFILE_ID,
        "profile_revision": _PROFILE_REVISION,
        "profile_manifest_digest": _rewrite_profile(profile_path, payload),
        "server_model_name": "PaddleOCR-VL-1.6-0.9B",
        "pipeline_version": "v1.6",
        "server_model_dir": model_dirs["vl-recognition"],
        "basic_text_det_model": _ARTIFACT_IDS["text-detection"],
        "basic_text_det_model_dir": model_dirs["text-detection"],
        "basic_text_rec_model": _ARTIFACT_IDS["text-recognition"],
        "basic_text_rec_model_dir": model_dirs["text-recognition"],
        "structure_layout_model": _ARTIFACT_IDS["structure-layout"],
        "structure_layout_model_dir": model_dirs["structure-layout"],
        "structure_text_det_model": _ARTIFACT_IDS["text-detection"],
        "structure_text_det_model_dir": model_dirs["text-detection"],
        "structure_text_rec_model": _ARTIFACT_IDS["text-recognition"],
        "structure_text_rec_model_dir": model_dirs["text-recognition"],
        "vl_layout_model": _ARTIFACT_IDS["vl-layout"],
        "vl_layout_model_dir": model_dirs["vl-layout"],
        "doc_unwarping_model": _ARTIFACT_IDS["doc-unwarping"],
        "doc_unwarping_model_dir": model_dirs["doc-unwarping"],
        "geometry_cache_fingerprint": "profile-config",
    }


def _install_fake_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    paddle_version: str = "3.3.0",
) -> dict[str, object]:
    constructed: dict[str, object] = {"count": 0, "kwargs": {}}

    def record_construction(kwargs: dict[str, object]) -> None:
        count = constructed["count"]
        assert isinstance(count, int)
        constructed["count"] = count + 1
        constructed["kwargs"] = kwargs

    class FakePaddleOCR:
        def __init__(self, **kwargs: object) -> None:
            record_construction(kwargs)

    class FakePaddleOCRVL:
        def __init__(self, **kwargs: object) -> None:
            record_construction(kwargs)
            self.paddlex_pipeline = types.SimpleNamespace(
                use_doc_preprocessor=False,
            )

    fake_paddleocr = types.ModuleType("paddleocr")
    fake_paddleocr.__version__ = "3.7.0"  # type: ignore[attr-defined]
    fake_paddleocr.PaddleOCR = FakePaddleOCR  # type: ignore[attr-defined]
    fake_paddleocr.PaddleOCRVL = FakePaddleOCRVL  # type: ignore[attr-defined]
    fake_paddlex = types.ModuleType("paddlex")
    fake_paddlex.__version__ = "3.7.2"  # type: ignore[attr-defined]
    fake_paddle = types.ModuleType("paddle")
    fake_paddle.__version__ = paddle_version  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)
    monkeypatch.setitem(sys.modules, "paddlex", fake_paddlex)
    monkeypatch.setitem(sys.modules, "paddle", fake_paddle)
    return constructed


def _prepare(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    paddle_version: str = "3.3.0",
) -> tuple[
    ModuleType,
    Path,
    dict[str, object],
    dict[str, str],
    dict[str, object],
]:
    module = _load_worker_module()
    profile_path, payload, model_dirs = _write_profile(tmp_path)
    prefix = profile_path.parents[2]
    monkeypatch.setattr(module, "_worker_runtime_prefix", lambda: prefix)
    monkeypatch.setattr(
        module.sys,
        "executable",
        str(
            prefix / "runtime/paddle-client/bin/python",
        ),
    )
    monkeypatch.setattr(
        module,
        "_installed_distribution_versions",
        lambda: dict(_CLIENT_DISTRIBUTIONS),
    )
    constructed = _install_fake_runtime(
        monkeypatch,
        paddle_version=paddle_version,
    )
    return module, profile_path, payload, model_dirs, constructed


def test_distribution_probe_uses_fixed_environment_roots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """第三方追加的 vendored sys.path 不能污染 worker 安装图身份。"""
    module = _load_worker_module()
    observed: dict[str, object] = {}

    class _Distribution:
        metadata = {"Name": "paddlex"}
        version = "3.7.2"

    def _distributions(*, path: list[str]) -> list[_Distribution]:
        observed["path"] = path
        return [_Distribution()]

    monkeypatch.setattr(
        module.importlib.metadata,
        "distributions",
        _distributions,
    )
    monkeypatch.setattr(
        module.sysconfig,
        "get_path",
        lambda name: f"/fixed/{name}",
    )

    assert module._installed_distribution_versions() == {"paddlex": "3.7.2"}
    assert observed["path"] == ["/fixed/platlib", "/fixed/purelib"]


def test_profile_verification_precedes_pipeline_and_returns_bound_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)

    response = module.Worker().handle_initialize(**kwargs)

    expected_versions = {
        "paddleocr": "3.7.0",
        "paddlex": "3.7.2",
        "paddlepaddle": "3.3.0",
        "model_engine": "paddle",
        "model_id": _PROFILE_ID,
        "model_revision": _PROFILE_REVISION,
        "model_manifest_digest": kwargs["profile_manifest_digest"],
    }
    expected_fingerprint = module._finalize_geometry_cache_fingerprint(
        "profile-config",
        expected_versions,
        pipeline=kwargs["pipeline"],
    )
    assert response == {
        "ok": True,
        "geometry_cache_fingerprint": expected_fingerprint,
        "runtime_versions": expected_versions,
    }
    assert constructed["count"] == 1


def test_vl_constructor_receives_verified_server_mapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)
    kwargs.update(
        {
            "pipeline": "vl",
            "server_url": "http://127.0.0.1:8118/v1",
        },
    )

    response = module.Worker().handle_initialize(**kwargs)

    assert response["ok"] is True
    assert constructed["count"] == 1
    constructor_kwargs = cast(dict[str, object], constructed["kwargs"])
    assert constructor_kwargs["pipeline_version"] == "v1.6"
    assert (
        constructor_kwargs["vl_rec_api_model_name"]
        == "PaddleOCR-VL-1.6-0.9B"
    )
    assert constructor_kwargs["vl_rec_backend"] == "vllm-server"


def test_partial_profile_arguments_fail_before_runtime_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_worker_module()
    called = {"runtime": False}

    def unexpected_runtime_versions() -> dict[str, str]:
        called["runtime"] = True
        return {}

    monkeypatch.setattr(
        module,
        "_runtime_ocr_versions",
        unexpected_runtime_versions,
    )

    response = module.Worker().handle_initialize(profile_id=_PROFILE_ID)

    assert response["ok"] is False
    assert "必须完整" in cast(str, response["error"])
    assert called["runtime"] is False


@pytest.mark.parametrize(
    ("surface", "field", "value"),
    [
        ("caller", "profile_id", "alternate-paddle-suite"),
        ("caller", "profile_revision", "alternate-profile-v1"),
        ("profile", "id", "alternate-paddle-suite"),
        ("profile", "revision", "alternate-profile-v1"),
    ],
)
def test_profile_rejects_aggregate_identity_drift_before_constructor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    field: str,
    value: str,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)
    if surface == "caller":
        kwargs[field] = value
    else:
        identity = cast(dict[str, object], payload["profile"])
        identity[field] = value
        kwargs["profile_manifest_digest"] = _rewrite_profile(
            profile_path,
            payload,
        )

    response = module.Worker().handle_initialize(**kwargs)

    assert response["ok"] is False
    assert "固定供应链身份" in cast(str, response["error"])
    assert constructed["count"] == 0


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("tree", "模型树"),
        ("cache", "禁止目录"),
        ("bytecode", "禁止文件"),
        ("symlink", "普通文件和目录"),
    ],
)
def test_profile_rejects_tampered_or_forbidden_model_tree_before_constructor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
    expected_error: str,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    model_dir = Path(model_dirs["text-detection"])
    if mutation == "tree":
        (model_dir / "inference.pdiparams").write_bytes(b"tampered")
    elif mutation == "cache":
        cache_dir = model_dir / ".cache"
        cache_dir.mkdir()
        (cache_dir / "download").write_bytes(b"cache")
    elif mutation == "bytecode":
        (model_dir / "hidden.PYC").write_bytes(b"bytecode")
    else:
        (model_dir / "link.bin").symlink_to(
            model_dir / "inference.pdiparams",
        )

    response = module.Worker().handle_initialize(
        **_profile_kwargs(profile_path, payload, model_dirs),
    )

    assert response["ok"] is False
    assert expected_error in cast(str, response["error"])
    assert constructed["count"] == 0


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("inference_yaml", "model_name"),
        ("pir", "PIR"),
        ("vl_config", "config 身份"),
        ("weights", "safetensors"),
        ("lfs", "Git LFS"),
    ],
)
def test_profile_rejects_rebound_invalid_model_content_before_constructor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
    expected_error: str,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    if mutation in {"inference_yaml", "pir"}:
        key = "text-detection"
    else:
        key = "vl-recognition"
    model_dir = Path(model_dirs[key])
    if mutation == "inference_yaml":
        (model_dir / "inference.yml").write_text(
            "Global:\n  model_name: WrongModel\n"
            "PostProcess:\n  name: DBPostProcess\n",
            encoding="utf-8",
        )
    elif mutation == "pir":
        _write_json(
            model_dir / "inference.json",
            {
                "base_code": {"magic": "legacy"},
                "program": {"regions": [{}]},
            },
        )
    elif mutation == "vl_config":
        raw_config = cast(
            dict[str, object],
            json.loads((model_dir / "config.json").read_text(encoding="utf-8")),
        )
        raw_config["model_type"] = "wrong"
        _write_json(model_dir / "config.json", raw_config)
    elif mutation == "weights":
        (model_dir / "model.safetensors").write_bytes(b"invalid")
    else:
        (model_dir / "README.md").write_bytes(
            b"version https://git-lfs.github.com/spec/v1\n",
        )
    _rebind_model_tree(payload, key=key, model_dir=model_dir)
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)

    response = module.Worker().handle_initialize(**kwargs)

    assert response["ok"] is False
    assert expected_error in cast(str, response["error"])
    assert constructed["count"] == 0


@pytest.mark.parametrize("revision", ["arbitrary", "0" * 40, "A" * 40])
def test_profile_rejects_unpinned_artifact_revision_before_constructor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revision: str,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    artifacts = cast(list[object], payload["artifacts"])
    artifact = cast(dict[str, object], artifacts[0])
    artifact["revision"] = revision

    response = module.Worker().handle_initialize(
        **_profile_kwargs(profile_path, payload, model_dirs),
    )

    assert response["ok"] is False
    assert "固定 revision" in cast(str, response["error"])
    assert constructed["count"] == 0


def test_profile_accepts_indexed_safetensors_without_fixed_shard_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    model_dir = Path(model_dirs["vl-recognition"])
    (model_dir / "model.safetensors").unlink()
    for filename in ("weights-a.safetensors", "weights-final.safetensors"):
        _write_fake_safetensors(model_dir / filename)
    _write_json(
        model_dir / "model.safetensors.index.json",
        {
            "weight_map": {
                "layer.0": "weights-a.safetensors",
                "layer.1": "weights-final.safetensors",
            },
        },
    )
    _rebind_model_tree(
        payload,
        key="vl-recognition",
        model_dir=model_dir,
    )

    response = module.Worker().handle_initialize(
        **_profile_kwargs(profile_path, payload, model_dirs),
    )

    assert response["ok"] is True
    assert constructed["count"] == 1


@pytest.mark.parametrize(
    "mutation",
    [
        "slot",
        "extra",
        "model_name",
        "model_dir",
        "server_name",
        "server_dir",
        "pipeline_version",
        "profile_pipeline_version",
        "server_artifact_id",
        "non_vl_artifact_id",
    ],
)
def test_profile_rejects_schema_slot_and_argument_drift_before_constructor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)
    if mutation == "slot":
        slots = cast(dict[str, object], payload["slots"])
        slots["vl_layout"] = "text-detection"
        kwargs["profile_manifest_digest"] = _rewrite_profile(profile_path, payload)
    elif mutation == "extra":
        payload["unexpected"] = True
        kwargs["profile_manifest_digest"] = _rewrite_profile(profile_path, payload)
    elif mutation == "model_name":
        kwargs["basic_text_det_model"] = "different-detector"
    elif mutation == "model_dir":
        kwargs["basic_text_det_model_dir"] = str(tmp_path / "outside")
    elif mutation == "server_name":
        kwargs["server_model_name"] = _ARTIFACT_IDS["vl-recognition"]
    elif mutation == "server_dir":
        kwargs["server_model_dir"] = model_dirs["vl-layout"]
    elif mutation == "pipeline_version":
        kwargs["pipeline_version"] = "v1"
    elif mutation == "profile_pipeline_version":
        server = cast(dict[str, object], payload["server"])
        server["pipeline_version"] = "v1"
        kwargs["profile_manifest_digest"] = _rewrite_profile(
            profile_path,
            payload,
        )
    elif mutation == "server_artifact_id":
        artifacts = cast(list[object], payload["artifacts"])
        vl_artifact = next(
            cast(dict[str, object], artifact)
            for artifact in artifacts
            if cast(dict[str, object], artifact)["key"] == "vl-recognition"
        )
        vl_artifact["id"] = "PaddleOCR-VL-1.6-0.9B"
        kwargs["profile_manifest_digest"] = _rewrite_profile(
            profile_path,
            payload,
        )
    else:
        artifacts = cast(list[object], payload["artifacts"])
        artifact = next(
            cast(dict[str, object], item)
            for item in artifacts
            if cast(dict[str, object], item)["key"] == "text-recognition"
        )
        artifact["id"] = "different-recognizer"
        kwargs["profile_manifest_digest"] = _rewrite_profile(
            profile_path,
            payload,
        )

    response = module.Worker().handle_initialize(**kwargs)

    assert response["ok"] is False
    assert constructed["count"] == 0


def test_profile_rejects_runtime_version_mismatch_before_constructor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
        paddle_version="3.2.0",
    )

    response = module.Worker().handle_initialize(
        **_profile_kwargs(profile_path, payload, model_dirs),
    )

    assert response["ok"] is False
    assert "runtime 版本" in cast(str, response["error"])
    assert constructed["count"] == 0


def test_profile_rejects_external_interpreter_before_runtime_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    monkeypatch.setattr(module.sys, "executable", "/usr/bin/python3.12")
    runtime_called = {"value": False}

    def unexpected_runtime_versions() -> dict[str, str]:
        runtime_called["value"] = True
        return {}

    monkeypatch.setattr(
        module,
        "_runtime_ocr_versions",
        unexpected_runtime_versions,
    )

    response = module.Worker().handle_initialize(
        **_profile_kwargs(profile_path, payload, model_dirs),
    )

    assert response["ok"] is False
    assert "固定 client interpreter" in cast(str, response["error"])
    assert runtime_called["value"] is False
    assert constructed["count"] == 0


@pytest.mark.parametrize("mutation", ["extra", "missing"])
def test_profile_requires_exact_client_distribution_set_before_runtime_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    distributions = dict(_CLIENT_DISTRIBUTIONS)
    if mutation == "extra":
        distributions["unexpected-package"] = "1.0"
    else:
        distributions.pop("paddlex")
    monkeypatch.setattr(
        module,
        "_installed_distribution_versions",
        lambda: distributions,
    )
    runtime_called = {"value": False}

    def unexpected_runtime_versions() -> dict[str, str]:
        runtime_called["value"] = True
        return {}

    monkeypatch.setattr(
        module,
        "_runtime_ocr_versions",
        unexpected_runtime_versions,
    )

    response = module.Worker().handle_initialize(
        **_profile_kwargs(profile_path, payload, model_dirs),
    )

    assert response["ok"] is False
    assert "distribution" in cast(str, response["error"])
    assert runtime_called["value"] is False
    assert constructed["count"] == 0


def test_profile_rejects_raw_digest_and_fixed_path_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)
    kwargs["profile_manifest_digest"] = "0" * 64
    digest_response = module.Worker().handle_initialize(**kwargs)

    alternate = tmp_path / "alternate-profile.json"
    alternate.write_bytes(profile_path.read_bytes())
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)
    kwargs["profile_path"] = str(alternate)
    path_response = module.Worker().handle_initialize(**kwargs)

    assert digest_response["ok"] is False
    assert "摘要" in cast(str, digest_response["error"])
    assert path_response["ok"] is False
    assert "固定 release path" in cast(str, path_response["error"])
    assert constructed["count"] == 0


def test_profile_rejects_symlinked_profile_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    raw = profile_path.read_bytes()
    real_profile = tmp_path / "real-profile.json"
    real_profile.write_bytes(raw)
    profile_path.unlink()
    profile_path.symlink_to(real_profile)
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)
    kwargs["profile_manifest_digest"] = hashlib.sha256(raw).hexdigest()

    response = module.Worker().handle_initialize(**kwargs)

    assert response["ok"] is False
    assert "symlink" in cast(str, response["error"])
    assert constructed["count"] == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("server_model_name", _ARTIFACT_IDS["vl-recognition"]),
        ("pipeline_version", "v1"),
    ],
)
def test_vl_profile_binds_server_model_and_pipeline_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str,
) -> None:
    module, profile_path, payload, model_dirs, constructed = _prepare(
        tmp_path,
        monkeypatch,
    )
    kwargs = _profile_kwargs(profile_path, payload, model_dirs)
    kwargs.update(
        {
            "pipeline": "vl",
            "server_url": "http://127.0.0.1:8118/v1",
            field: value,
        },
    )

    response = module.Worker().handle_initialize(**kwargs)

    assert response["ok"] is False
    assert "模型与 pipeline version" in cast(str, response["error"])
    assert constructed["count"] == 0


def test_dev_basic_pipeline_forwards_ppocr_v6_model_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开发模式下 basic 也必须显式传入 PP-OCRv6 检测与识别模型名。"""
    module = _load_worker_module()
    constructed = _install_fake_runtime(monkeypatch)

    response = module.Worker().handle_initialize(
        pipeline="basic",
        basic_text_det_model="PP-OCRv6_medium_det",
        basic_text_rec_model="PP-OCRv6_medium_rec",
        geometry_cache_fingerprint="a" * 64,
    )

    assert response["ok"] is True
    assert constructed["count"] == 1
    constructor_kwargs = cast(dict[str, object], constructed["kwargs"])
    assert constructor_kwargs["text_detection_model_name"] == (
        "PP-OCRv6_medium_det"
    )
    assert constructor_kwargs["text_recognition_model_name"] == (
        "PP-OCRv6_medium_rec"
    )
    assert "text_detection_model_dir" not in constructor_kwargs
    assert "text_recognition_model_dir" not in constructor_kwargs


@pytest.mark.parametrize(
    ("package", "version", "detector", "recognizer"),
    [
        ("paddleocr", "3.6.0", "PP-OCRv6_medium_det", "PP-OCRv6_medium_rec"),
        ("paddlex", "3.6.2", "PP-OCRv6_medium_det", "PP-OCRv6_medium_rec"),
        ("paddlex", "3.6.2", "PP-OCRv5_server_det", "PP-OCRv6_medium_rec"),
        ("paddleocr", "3.7.0rc1", "PP-OCRv6_medium_det", "PP-OCRv5_server_rec"),
        ("paddleocr", "unknown", "PP-OCRv6_medium_det", "PP-OCRv6_medium_rec"),
    ],
)
def test_basic_v6_rejects_incompatible_runtime_before_construction(
    monkeypatch: pytest.MonkeyPatch,
    package: str,
    version: str,
    detector: str,
    recognizer: str,
) -> None:
    """旧版、混装或未知版本必须在加载模型前给出升级指引。"""
    module = _load_worker_module()
    constructed = _install_fake_runtime(monkeypatch)
    monkeypatch.setattr(sys.modules[package], "__version__", version)

    response = module.Worker().handle_initialize(
        pipeline="basic",
        basic_text_det_model=detector,
        basic_text_rec_model=recognizer,
    )

    assert response["ok"] is False
    error = cast(str, response["error"])
    assert package in error
    assert "3.7.0" in error
    assert "scripts/setup_paddle_ocr.sh --client-only" in error
    assert constructed["count"] == 0


def test_basic_v5_can_be_explicitly_selected_on_legacy_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开发者显式指定 v5 时，旧环境仍能按所选模型初始化。"""
    module = _load_worker_module()
    constructed = _install_fake_runtime(monkeypatch)
    monkeypatch.setattr(sys.modules["paddleocr"], "__version__", "3.6.0")
    monkeypatch.setattr(sys.modules["paddlex"], "__version__", "3.6.0")

    response = module.Worker().handle_initialize(
        pipeline="basic",
        basic_text_det_model="PP-OCRv5_server_det",
        basic_text_rec_model="PP-OCRv5_server_rec",
        geometry_cache_fingerprint="a" * 64,
    )

    assert response["ok"] is True
    assert response["runtime_versions"] == {
        "paddleocr": "3.6.0", "paddlex": "3.6.0", "paddlepaddle": "3.3.0",
    }
    assert constructed["count"] == 1
    kwargs = cast(dict[str, object], constructed["kwargs"])
    assert kwargs["text_detection_model_name"] == "PP-OCRv5_server_det"
    assert kwargs["text_recognition_model_name"] == "PP-OCRv5_server_rec"
