# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Readiness 使用 worker 真实 initialize 握手，而不是控制面推测版本。"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.models import PageOCR
from docrestore.ocr.base import ProgressFn, WorkerBackedOCREngine
from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
from docrestore.ocr.engine_manager import EngineManager
from docrestore.pipeline.config import OCRConfig


class _MetadataEngine(WorkerBackedOCREngine):
    engine_name = "metadata-test"
    worker_script_path = "unused.py"

    def _get_python_path(self) -> str:
        return "python"

    def _get_timeout(self) -> int:
        return 1

    def _build_subprocess_env(self) -> dict[str, str]:
        return {}

    def _build_init_cmd(self) -> dict[str, object]:
        return {"cmd": "initialize"}

    async def _start_worker_process(self) -> None:
        return

    async def _send_init_command(
        self,
        init_cmd: dict[str, object],
        on_progress: ProgressFn | None,
    ) -> dict[str, object]:
        del init_cmd, on_progress
        return {
            "ok": True,
            "runtime_versions": {
                "engine": "1.2.3",
                "empty": " ",
                "invalid": 7,
            },
        }

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        raise NotImplementedError


@pytest.mark.asyncio
async def test_worker_runtime_versions_are_captured_and_cleared() -> None:
    engine = _MetadataEngine(OCRConfig())

    await engine.initialize()
    versions = engine.runtime_versions
    versions["engine"] = "tampered"

    assert engine.runtime_versions == {"engine": "1.2.3"}
    await engine.shutdown()
    assert engine.runtime_versions == {}


def test_engine_manager_exposes_sanitized_copy() -> None:
    engine = _MetadataEngine(OCRConfig())
    engine._runtime_versions = {"engine": "1.2.3"}
    manager = EngineManager.__new__(EngineManager)
    manager._engine = engine

    assert manager.runtime_versions == {"engine": "1.2.3"}


def test_deepseek_init_command_carries_production_paths() -> None:
    config = OCRConfig(
        deepseek_vendor_path="/opt/docrestore/vendor/deepseek",
        deepseek_control_package_path="/opt/docrestore/control/site-packages",
        production_runtime=True,
    )
    engine = DeepSeekOCR2Engine(config)

    command = engine._build_init_cmd()

    assert command["vendor_code_dir"] == config.deepseek_vendor_path
    assert command["control_package_path"] == config.deepseek_control_package_path
    assert command["production_runtime"] is True
