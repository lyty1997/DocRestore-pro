# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""runtime prefix builder CLI 的固定 Paddle profile 身份契约。"""

from __future__ import annotations

import pytest

from docrestore.runtime.paddle_profile import (
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_REVISION,
)
from scripts.build_runtime_prefix import _parser


def _arguments() -> list[str]:
    return [
        "--source-root",
        "source",
        "--target",
        "target",
        "--wheel",
        "docrestore.whl",
        "--paddle-client-wheel",
        "paddle-client.whl",
        "--paddle-server-wheel",
        "paddle-server.whl",
        "--paddle-model",
        "doc-unwarping=UVDoc=revision=models/uvdoc",
        "--paddle-profile-id",
        PADDLE_PROFILE_ID,
        "--paddle-profile-revision",
        PADDLE_PROFILE_REVISION,
        "--paddle-server-model-name",
        "PaddleOCR-VL-1.6-0.9B",
        "--paddle-server-pipeline-version",
        "v1.6",
        "--paddle-server-backend-config-name",
        "backend.yaml",
        "--frontend-dist",
        "frontend/dist",
        "--frontend-lock",
        "frontend/package-lock.json",
        "--paddle-worker",
        "scripts/paddle_ocr_worker.py",
        "--config",
        "config/runtime.yaml",
        "--runtime-version",
        "1.0.0",
        "--core-version",
        "1.0.0",
        "--frontend-version",
        "1.0.0",
        "--source-revision",
        "0123456789abcdef0123456789abcdef01234567",
        "--build-id",
        "test-build",
    ]


def _replace_option(arguments: list[str], option: str, value: str) -> None:
    arguments[arguments.index(option) + 1] = value


def test_parser_accepts_only_canonical_profile_identity() -> None:
    parsed = _parser().parse_args(_arguments())

    assert parsed.paddle_profile_id == PADDLE_PROFILE_ID
    assert parsed.paddle_profile_revision == PADDLE_PROFILE_REVISION


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--paddle-profile-id", "alternate-paddle-suite"),
        ("--paddle-profile-revision", "alternate-profile-v1"),
    ],
)
def test_parser_rejects_profile_identity_drift(
    option: str,
    value: str,
) -> None:
    arguments = _arguments()
    _replace_option(arguments, option, value)

    with pytest.raises(SystemExit) as raised:
        _parser().parse_args(arguments)

    assert raised.value.code == 2
