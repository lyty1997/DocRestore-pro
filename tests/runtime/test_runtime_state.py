# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""RuntimeState 固定 readiness schema 与失败持久化。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from docrestore.runtime.manifest import RuntimeManifest
from docrestore.runtime.state import (
    RuntimeCode,
    RuntimeState,
    RuntimeStateTransitionError,
)


def _manifest(
    *,
    models: list[dict[str, object]] | None = None,
    workers: dict[str, str] | None = None,
) -> RuntimeManifest:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "build": {
            "runtime_version": "1.0.0",
            "core_version": "1.0.0",
            "source_revision": "a" * 40,
            "build_id": "test-build",
        },
        "protocols": {
            "api": "v1",
            "workers": (
                {"paddle": "jsonl-v1"} if workers is None else workers
            ),
        },
        "frontend": {
            "path": "share/docrestore/frontend",
            "version": "1.0.0",
            "digest": "b" * 64,
            "digest_algorithm": "sha256-tree-v1",
        },
        "files": [
            {
                "path": "bin/runtime-host",
                "sha256": "c" * 64,
                "size": 1,
                "mode": "0755",
                "role": "entrypoint",
            },
        ],
        "models": [] if models is None else models,
    }
    return RuntimeManifest.model_validate(payload)


def _paddle_versions() -> dict[str, str]:
    return {
        "paddleocr": "3.3.2",
        "paddlex": "3.3.11",
        "paddlepaddle": "3.2.1",
    }


def _deepseek_versions() -> dict[str, str]:
    return {
        "torch": "2.8.0",
        "transformers": "4.55.0",
        "vllm": "0.10.1",
    }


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


def _with_model_identity(
    versions: dict[str, str],
    model: dict[str, object],
) -> dict[str, str]:
    return {
        **versions,
        "model_id": str(model["id"]),
        "model_revision": str(model["revision"]),
        "model_manifest_digest": str(model["manifest_digest"]),
    }


def _model_statuses(snapshot: dict[str, object]) -> list[object]:
    models = cast(list[dict[str, object]], snapshot["models"])
    return [model["status"] for model in models]


def test_snapshot_starts_with_fixed_public_schema() -> None:
    snapshot = RuntimeState(_manifest()).snapshot()

    assert snapshot["schema_version"] == 1
    assert snapshot["status"] == "starting"
    assert snapshot["code"] == "RUNTIME_STARTING"
    assert set(snapshot) == {
        "schema_version",
        "status",
        "code",
        "build",
        "protocols",
        "frontend",
        "components",
        "models",
    }


def test_mark_ready_records_only_safe_runtime_versions() -> None:
    state = RuntimeState(_manifest())

    state.mark_ready("paddle", _paddle_versions())
    snapshot = state.snapshot()

    assert snapshot["status"] == "ready"
    assert snapshot["code"] == "RUNTIME_READY"
    assert snapshot["components"] == [
        {
            "name": "paddle",
            "status": "ready",
            "runtime_versions": _paddle_versions(),
        },
    ]


def test_legacy_optional_worker_cannot_mask_required_paddle_starting() -> None:
    state = RuntimeState(
        _manifest(
            workers={"deepseek": "jsonl-v1", "paddle": "jsonl-v1"},
        ),
    )

    state.mark_ready("deepseek", _deepseek_versions())
    assert state.snapshot()["status"] == "starting"

    state.mark_ready("paddle", _paddle_versions())
    assert state.snapshot()["status"] == "ready"


def test_all_required_models_must_complete_exact_handshake() -> None:
    deepseek_model = _model(
        "deepseek",
        "DeepSeek-OCR-2",
        "revision-2",
        "d",
        required=True,
    )
    paddle_model = _model(
        "paddle",
        "PaddleOCR-VL-1.6",
        "revision-1",
        "e",
        required=True,
    )
    state = RuntimeState(
        _manifest(
            models=[deepseek_model, paddle_model],
            workers={"deepseek": "jsonl-v1", "paddle": "jsonl-v1"},
        ),
    )

    state.mark_ready(
        "paddle",
        _with_model_identity(_paddle_versions(), paddle_model),
    )
    first = state.snapshot()
    assert first["status"] == "starting"
    assert _model_statuses(first) == [
        "starting",
        "ready",
    ]

    state.mark_ready(
        "deepseek",
        _with_model_identity(_deepseek_versions(), deepseek_model),
    )
    final = state.snapshot()
    assert final["status"] == "ready"
    assert _model_statuses(final) == [
        "ready",
        "ready",
    ]


def test_optional_model_is_unavailable_after_different_engine_identity() -> None:
    required_model = _model(
        "paddle",
        "PaddleOCR-VL-1.6",
        "revision-1",
        "d",
        required=True,
    )
    optional_model = _model(
        "paddle",
        "PaddleOCR-VL-Optional",
        "revision-2",
        "e",
        required=False,
    )
    state = RuntimeState(
        _manifest(models=[required_model, optional_model]),
    )

    state.mark_ready(
        "paddle",
        _with_model_identity(_paddle_versions(), required_model),
    )
    snapshot = state.snapshot()

    assert snapshot["status"] == "ready"
    assert _model_statuses(snapshot) == [
        "ready",
        "unavailable",
    ]


def test_exact_optional_handshake_does_not_mask_required_model() -> None:
    optional_model = _model(
        "deepseek",
        "DeepSeek-OCR-2",
        "revision-2",
        "d",
        required=False,
    )
    required_model = _model(
        "paddle",
        "PaddleOCR-VL-1.6",
        "revision-1",
        "e",
        required=True,
    )
    state = RuntimeState(
        _manifest(
            models=[optional_model, required_model],
            workers={"deepseek": "jsonl-v1", "paddle": "jsonl-v1"},
        ),
    )

    state.mark_ready(
        "deepseek",
        _with_model_identity(_deepseek_versions(), optional_model),
    )
    snapshot = state.snapshot()

    assert snapshot["status"] == "starting"
    assert _model_statuses(snapshot) == [
        "ready",
        "starting",
    ]


def test_missing_runtime_versions_persists_version_mismatch() -> None:
    state = RuntimeState(_manifest())

    with pytest.raises(RuntimeStateTransitionError):
        state.mark_ready("paddle", {})

    snapshot = state.snapshot()
    assert snapshot["status"] == "failed"
    assert snapshot["code"] == "MODEL_VERSION_MISMATCH"


def test_model_identity_mismatch_fails_without_leaking_value() -> None:
    required_model = _model(
        "paddle",
        "PaddleOCR-VL-1.6",
        "revision-1",
        "d",
        required=True,
    )
    state = RuntimeState(
        _manifest(models=[required_model]),
    )
    versions = {
        **_paddle_versions(),
        "model_id": "wrong-model",
        "model_revision": "wrong-revision",
        "model_manifest_digest": "d" * 64,
    }

    with pytest.raises(RuntimeStateTransitionError):
        state.mark_ready("paddle", versions)

    serialized = str(state.snapshot())
    assert "wrong-model" not in serialized
    assert "wrong-revision" not in serialized
    assert "MODEL_VERSION_MISMATCH" in serialized


def test_completed_model_stays_ready_when_another_required_model_fails() -> None:
    deepseek_model = _model(
        "deepseek",
        "DeepSeek-OCR-2",
        "revision-2",
        "d",
        required=True,
    )
    paddle_model = _model(
        "paddle",
        "PaddleOCR-VL-1.6",
        "revision-1",
        "e",
        required=True,
    )
    state = RuntimeState(
        _manifest(
            models=[deepseek_model, paddle_model],
            workers={"deepseek": "jsonl-v1", "paddle": "jsonl-v1"},
        ),
    )
    state.mark_ready(
        "paddle",
        _with_model_identity(_paddle_versions(), paddle_model),
    )
    invalid_deepseek = _with_model_identity(
        _deepseek_versions(),
        deepseek_model,
    )
    invalid_deepseek["model_manifest_digest"] = "f" * 64

    with pytest.raises(RuntimeStateTransitionError):
        state.mark_ready("deepseek", invalid_deepseek)

    snapshot = state.snapshot()
    assert snapshot["status"] == "failed"
    assert _model_statuses(snapshot) == [
        "unavailable",
        "ready",
    ]


def test_mark_failed_never_accepts_exception_text_as_code() -> None:
    state = RuntimeState(_manifest())

    with pytest.raises(RuntimeStateTransitionError):
        state.mark_failed("/customer/private/input.png exploded")

    assert "/customer" not in str(state.snapshot())
    state.mark_failed(RuntimeCode.OCR_INIT_FAILED)
    assert state.snapshot()["code"] == "OCR_INIT_FAILED"

    runtime_lost = RuntimeState(_manifest())
    runtime_lost.mark_ready("paddle", _paddle_versions())
    runtime_lost.mark_failed(RuntimeCode.OCR_RUNTIME_UNAVAILABLE)
    runtime_lost_snapshot = runtime_lost.snapshot()
    assert runtime_lost_snapshot["code"] == "OCR_RUNTIME_UNAVAILABLE"
    components = cast(
        list[dict[str, object]],
        runtime_lost_snapshot["components"],
    )
    assert components[0]["status"] == "unavailable"


def test_runtime_loss_demotes_required_model_and_component() -> None:
    required_model = _model(
        "paddle",
        "docrestore-paddle-suite",
        "paddleocr-3.7.0-v1",
        "d",
        required=True,
    )
    state = RuntimeState(_manifest(models=[required_model]))
    state.mark_ready(
        "paddle",
        _with_model_identity(_paddle_versions(), required_model),
    )

    state.mark_failed(RuntimeCode.OCR_RUNTIME_UNAVAILABLE)

    snapshot = state.snapshot()
    components = cast(list[dict[str, object]], snapshot["components"])
    assert snapshot["status"] == "failed"
    assert snapshot["code"] == "OCR_RUNTIME_UNAVAILABLE"
    assert components[0]["status"] == "unavailable"
    assert _model_statuses(snapshot) == ["unavailable"]


def test_component_switch_is_starting_until_new_handshake() -> None:
    """切换中的 component/model/readiness 一起撤销，成功握手后恢复。"""
    required_model = _model(
        "paddle",
        "docrestore-paddle-suite",
        "paddleocr-3.7.0-v1",
        "d",
        required=True,
    )
    versions = _with_model_identity(_paddle_versions(), required_model)
    state = RuntimeState(_manifest(models=[required_model]))
    state.mark_ready("paddle", versions)

    state.mark_starting("paddle")

    switching = state.snapshot()
    components = cast(list[dict[str, object]], switching["components"])
    assert switching["status"] == "starting"
    assert switching["code"] == "RUNTIME_STARTING"
    assert components[0]["status"] == "starting"
    assert _model_statuses(switching) == ["starting"]

    state.mark_ready("paddle", versions)

    restored = state.snapshot()
    components = cast(list[dict[str, object]], restored["components"])
    assert restored["status"] == "ready"
    assert components[0]["status"] == "ready"
    assert _model_statuses(restored) == ["ready"]


def test_component_switch_failure_becomes_unavailable() -> None:
    """切换失败清除临时 starting，并公开稳定 unavailable。"""
    required_model = _model(
        "paddle",
        "docrestore-paddle-suite",
        "paddleocr-3.7.0-v1",
        "d",
        required=True,
    )
    state = RuntimeState(_manifest(models=[required_model]))
    state.mark_ready(
        "paddle",
        _with_model_identity(_paddle_versions(), required_model),
    )
    state.mark_starting("paddle")

    state.mark_failed(RuntimeCode.OCR_RUNTIME_UNAVAILABLE)

    failed = state.snapshot()
    components = cast(list[dict[str, object]], failed["components"])
    assert failed["status"] == "failed"
    assert components[0]["status"] == "unavailable"
    assert _model_statuses(failed) == ["unavailable"]


def test_switch_identity_mismatch_revokes_stale_component_evidence() -> None:
    """重建握手身份错误后不得继续公开旧 component/model ready。"""
    required_model = _model(
        "paddle",
        "docrestore-paddle-suite",
        "paddleocr-3.7.0-v1",
        "d",
        required=True,
    )
    original = _with_model_identity(_paddle_versions(), required_model)
    state = RuntimeState(_manifest(models=[required_model]))
    state.mark_ready("paddle", original)
    state.mark_starting("paddle")
    mismatched = dict(original)
    mismatched["model_manifest_digest"] = "e" * 64

    with pytest.raises(RuntimeStateTransitionError):
        state.mark_ready("paddle", mismatched)

    snapshot = state.snapshot()
    assert snapshot["status"] == "failed"
    assert snapshot["code"] == "MODEL_VERSION_MISMATCH"
    assert snapshot["components"] == []
    assert _model_statuses(snapshot) == ["unavailable"]
    assert "e" * 64 not in str(snapshot)
