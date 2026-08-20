# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""应用级 Storage / UploadRuntime 生命周期接线回归（#10）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from docrestore.api import app as app_module
from docrestore.api import routes as routes_module
from docrestore.api.upload import UploadRuntime
from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import TaskManager
from docrestore.privacy.ner_install import NERSetupManager
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage
from tests.support.ocr_engine import FixtureOCREngine


def _noop_config(_config: PipelineConfig) -> None:
    """测试中跳过与 Storage wiring 无关的环境自动探测。"""


async def _noop_database(_database: TaskDatabase) -> None:
    """本测试不验证 SQLite；避免环境 aiosqlite 干扰生命周期 wiring。"""


async def _noop_hydration(_manager: TaskManager) -> None:
    """本测试不需要历史任务水合。"""


async def _empty_referenced_dirs(_manager: TaskManager) -> set[str]:
    """无任务时 shutdown 上传清理的引用集合为空。"""
    return set()


@pytest.mark.asyncio
async def test_create_app_shares_one_storage_and_clears_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """app、TaskManager、UploadRuntime 共用一实例，shutdown 不泄漏 manager。"""
    monkeypatch.setenv("DOCRESTORE_API_TOKEN", "t" * 32)
    monkeypatch.setenv("DOCRESTORE_BIND_HOST", "127.0.0.1")
    monkeypatch.delenv("DOCRESTORE_INSECURE_NO_AUTH", raising=False)
    monkeypatch.setattr(app_module, "_auto_configure_paddle", _noop_config)
    monkeypatch.setattr(app_module, "_auto_configure_deepseek", _noop_config)
    monkeypatch.setattr(
        app_module,
        "_auto_configure_ocr_acceleration",
        _noop_config,
    )
    monkeypatch.setattr(app_module, "_auto_configure_llm", _noop_config)
    monkeypatch.setattr(app_module, "cleanup_stale_ppocr_servers", lambda: [])
    monkeypatch.setattr(TaskDatabase, "initialize", _noop_database)
    monkeypatch.setattr(TaskDatabase, "close", _noop_database)
    monkeypatch.setattr(
        TaskManager,
        "load_persisted_tasks",
        _noop_hydration,
    )
    monkeypatch.setattr(
        TaskManager,
        "collect_referenced_image_dirs",
        _empty_referenced_dirs,
    )

    storage = LocalFileSystemStorage(
        {
            StorageArea.OUTPUTS: tmp_path / "outputs",
            StorageArea.UPLOADS: tmp_path / "uploads",
        },
    )
    config = PipelineConfig(db_path=str(tmp_path / "tasks.db"))
    app = app_module.create_app(config, storage=storage)
    app.state.ocr_engine = FixtureOCREngine()

    assert app.state.storage is storage
    assert app.state.upload_runtime.storage is storage

    async with app.router.lifespan_context(app):
        assert app.state.task_manager.storage is storage
        assert app.state.upload_runtime.storage is storage
        assert routes_module._task_manager is app.state.task_manager

    assert routes_module._task_manager is None
    current = asyncio.current_task()
    leaked = [
        task for task in asyncio.all_tasks() if task is not current and not task.done()
    ]
    assert leaked == []


@pytest.mark.asyncio
async def test_shutdown_failure_does_not_skip_later_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前序关闭失败仍依序释放其余资源，并向 lifespan 调用方传播根因。"""
    monkeypatch.setenv("DOCRESTORE_API_TOKEN", "t" * 32)
    monkeypatch.setenv("DOCRESTORE_BIND_HOST", "127.0.0.1")
    monkeypatch.delenv("DOCRESTORE_INSECURE_NO_AUTH", raising=False)
    monkeypatch.setattr(app_module, "_auto_configure_paddle", _noop_config)
    monkeypatch.setattr(app_module, "_auto_configure_deepseek", _noop_config)
    monkeypatch.setattr(
        app_module,
        "_auto_configure_ocr_acceleration",
        _noop_config,
    )
    monkeypatch.setattr(app_module, "_auto_configure_llm", _noop_config)
    monkeypatch.setattr(app_module, "cleanup_stale_ppocr_servers", lambda: [])
    monkeypatch.setattr(TaskDatabase, "initialize", _noop_database)
    monkeypatch.setattr(
        TaskManager,
        "load_persisted_tasks",
        _noop_hydration,
    )

    events: list[str] = []
    shutdown_error = RuntimeError("NER shutdown failed")

    async def fail_ner_shutdown(
        _ner_setup: NERSetupManager,
    ) -> None:
        events.append("ner")
        raise shutdown_error

    async def record_manager_shutdown(_manager: TaskManager) -> None:
        events.append("manager")

    async def start_recording_cleanup_task(
        _runtime: UploadRuntime,
        _provider: object,
    ) -> asyncio.Task[None]:
        async def cleanup_loop() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                events.append("cleanup_loop")

        task = asyncio.create_task(cleanup_loop())
        await asyncio.sleep(0)
        return task

    async def record_referenced_cleanup(
        _manager: TaskManager,
        _runtime: UploadRuntime,
        *,
        production: bool = False,
    ) -> None:
        assert production is False
        events.append("referenced_uploads")

    async def record_pipeline_shutdown(
        _pipeline: Pipeline,
    ) -> None:
        events.append("pipeline")

    async def record_database_close(_database: TaskDatabase) -> None:
        events.append("database")

    monkeypatch.setattr(
        NERSetupManager,
        "shutdown",
        fail_ner_shutdown,
    )
    monkeypatch.setattr(
        TaskManager,
        "shutdown",
        record_manager_shutdown,
    )
    monkeypatch.setattr(
        app_module,
        "start_cleanup_task",
        start_recording_cleanup_task,
    )
    monkeypatch.setattr(
        app_module,
        "_cleanup_referenced_sessions",
        record_referenced_cleanup,
    )
    monkeypatch.setattr(
        Pipeline,
        "shutdown",
        record_pipeline_shutdown,
    )
    monkeypatch.setattr(
        TaskDatabase,
        "close",
        record_database_close,
    )

    storage = LocalFileSystemStorage(
        {
            StorageArea.OUTPUTS: tmp_path / "outputs",
            StorageArea.UPLOADS: tmp_path / "uploads",
        },
    )
    config = PipelineConfig(db_path=str(tmp_path / "tasks.db"))
    app = app_module.create_app(config, storage=storage)
    app.state.ocr_engine = FixtureOCREngine()

    with pytest.raises(RuntimeError, match="NER shutdown failed") as exc_info:
        async with app.router.lifespan_context(app):
            assert routes_module._task_manager is app.state.task_manager

    assert exc_info.value is shutdown_error
    assert events == [
        "ner",
        "manager",
        "cleanup_loop",
        "referenced_uploads",
        "pipeline",
        "database",
    ]
    assert routes_module._task_manager is None
