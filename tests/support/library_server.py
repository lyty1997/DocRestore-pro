# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""在测试独立进程实启 Uvicorn。使用合成发布树和不加载模型的 OCR 引擎。"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import patch

from docrestore.ocr import engine_manager
from docrestore.ocr.base import OCRLifecycleObserver
from docrestore.pipeline.config import OCRConfig
from docrestore.runtime import host


def _fixture_manager(
    config: OCRConfig, lock: asyncio.Lock, *,
    switch_observer: OCRLifecycleObserver | None,
) -> engine_manager.EngineManager:
    """保留真实预热和状态读取。合成推理用 basic，无需启动 VL 服务。"""
    return engine_manager.EngineManager(
        config.model_copy(update={"paddle_pipeline": "basic"}),
        lock, switch_observer=switch_observer,
    )


def main(argv: list[str]) -> int:
    if argv[0] == "development":
        return _development(int(argv[1]))
    # 与生产 host 测试的合成 prefix 保持相同的三项发行环境隔离。
    with (
        patch.object(host, "verify_runtime_dependencies"),
        patch.object(host, "_require_isolated_wrapper"),
        patch.object(host, "_require_immutable_release"),
    ):
        parsed = host._parser().parse_args(argv)
        settings, verified, profile = host._prepare_serve(parsed)

    from docrestore.api import app
    from tests.support.ocr_engine import FixtureOCREngine

    model = verified.manifest.models[0]

    class Engine(FixtureOCREngine):
        runtime_versions = {
            "model_id": model.id, "model_revision": model.revision,
            "model_manifest_digest": model.manifest_digest,
            "paddleocr": "3.7.0", "paddlex": "3.7.2", "paddlepaddle": "3.3.0",
        }

    with (
        patch.object(app, "EngineManager", _fixture_manager),
        patch.object(engine_manager, "create_engine", return_value=Engine()),
    ):
        return host._serve(settings, verified, profile)


def _development(port: int) -> int:
    import uvicorn
    from docrestore.api import app
    from docrestore.library.preparation import Preparations
    from docrestore.pipeline.task_manager import TaskManager
    from docrestore.pipeline.config import PipelineConfig
    from tests.support.ocr_engine import FixtureOCREngine

    # 启用时和开发命令行一样由工厂从环境读取任务库位置。
    config = None
    if os.environ.get("DOCRESTORE_ENABLE_LIBRARY") != "1":
        config = PipelineConfig(
            db_path=str(Path(os.environ["DOCRESTORE_DB_ROOT"]) / "docrestore.db")
        )
    prepare = Preparations._prepare

    async def controlled(
        workers: Preparations, operation: str, manager: TaskManager | None,
    ) -> None:
        # 浏览器演练只在进程内暂停准备，操作租约与恢复仍使用真实路径。
        hold = os.environ.get("DOCRESTORE_TEST_HOLD")
        if hold:
            resumed = Path(hold + ".resume")
            # 跨进程屏障，浏览器进程不能直接唤醒 asyncio.Event。
            while Path(hold).is_file() and not resumed.is_file():  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        await prepare(workers, operation, manager)

    with (
        patch.object(app, "cleanup_stale_ppocr_servers", return_value=0),
        patch.object(Preparations, "_prepare", controlled),
        patch.object(app, "EngineManager", _fixture_manager),
        patch.object(engine_manager, "create_engine", return_value=FixtureOCREngine()),
    ):
        application = app.create_app(config, auto_configure=False)
        uvicorn.run(application, host="127.0.0.1", port=port, lifespan="on")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
