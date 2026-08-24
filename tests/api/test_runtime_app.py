# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux production FastAPI 装配、readiness 与同源 SPA 回归。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from docrestore.api import app as app_module
from docrestore.api import auth as auth_module
from docrestore.ocr import engine_manager as engine_manager_module
from docrestore.ocr.engine_manager import EngineManager
from docrestore.ocr.paddle_ocr import PaddleOCREngine
from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import TaskManager
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage

_TOKEN = "runtime-test-token"  # noqa: S105 - 固定测试值，不是凭据 pragma: allowlist secret
_AUTH_HEADERS = {"Authorization": f"Bearer {_TOKEN}"}


class _FakeRuntimeContext:
    """只记录稳定状态与握手版本的 runtime context 鸭子类型。"""

    def __init__(self) -> None:
        self.status = "starting"
        self.code = "RUNTIME_STARTING"
        self.component_name = "paddle"
        self.runtime_versions: dict[str, str] = {}
        self.transitions: list[str] = []

    def snapshot(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "status": self.status,
            "code": self.code,
            "build": {
                "runtime_version": "1.0.0",
                "core_version": "1.0.0",
                "source_revision": "a" * 40,
                "build_id": "test-build",
            },
            "protocols": {"api": "v1", "workers": {"paddle": "jsonl-v1"}},
            "frontend": {"version": "1.0.0", "digest": "sha256:test"},
            "components": [
                {
                    "name": self.component_name,
                    "status": "ready" if self.status == "ready" else self.status,
                    "runtime_versions": dict(self.runtime_versions),
                },
            ],
            "models": [],
        }

    def mark_ready(
        self,
        component_name: str,
        runtime_versions: Mapping[str, str],
    ) -> None:
        self.status = "ready"
        self.code = "RUNTIME_READY"
        self.component_name = component_name
        self.runtime_versions = dict(runtime_versions)
        self.transitions.append("ready")

    def mark_starting(self, component_name: str) -> None:
        self.status = "starting"
        self.code = "RUNTIME_STARTING"
        self.component_name = component_name
        self.transitions.append("starting")

    def mark_failed(self, code: str) -> None:
        self.status = "failed"
        self.code = code
        self.transitions.append(f"failed:{code}")

    def mark_stopping(self) -> None:
        self.status = "stopping"
        self.code = "RUNTIME_STOPPING"
        self.transitions.append("stopping")


class _FakeEngineManager:
    """可阻塞或失败的 EngineManager 替身，不接触 GPU。"""

    def __init__(
        self,
        *,
        gate: asyncio.Event | None = None,
        failure: Exception | None = None,
    ) -> None:
        self.gate = gate
        self.failure = failure
        self.ensure_called = 0
        self.shutdown_called = 0
        self.rejected_codes: list[str] = []
        self.is_ready = True
        self.is_switching = False
        self.runtime_versions = {
            "paddleocr": "3.7.0",
            "paddlex": "3.7.2",
            "paddlepaddle": "3.3.0",
        }

    async def ensure(self) -> object:
        self.ensure_called += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.failure is not None:
            raise self.failure
        return object()

    async def shutdown(self) -> None:
        self.shutdown_called += 1

    async def reject_runtime(self, code: str) -> None:
        self.rejected_codes.append(code)
        self.is_ready = False


class _VersionMismatchRuntimeContext(_FakeRuntimeContext):
    """模拟 state 先持久化版本不匹配，再拒绝 ready 迁移。"""

    def mark_ready(
        self,
        component_name: str,
        runtime_versions: Mapping[str, str],
    ) -> None:
        del component_name, runtime_versions
        self.mark_failed("MODEL_VERSION_MISMATCH")
        raise RuntimeError("worker version mismatch")


@pytest.fixture(autouse=True)
def _runtime_auth_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """固定认证输入，并在每例后还原 auth 模块级状态。"""
    saved = (
        auth_module._API_TOKEN,
        auth_module._INSECURE_MODE,
        auth_module._TOKEN_SOURCE,
    )
    monkeypatch.setenv("DOCRESTORE_API_TOKEN", _TOKEN)
    monkeypatch.setenv("DOCRESTORE_BIND_HOST", "127.0.0.1")
    monkeypatch.delenv("DOCRESTORE_ALLOW_INSECURE", raising=False)
    yield
    (
        auth_module._API_TOKEN,
        auth_module._INSECURE_MODE,
        auth_module._TOKEN_SOURCE,
    ) = saved


def _make_frontend(root: Path) -> Path:
    frontend = root / "frontend"
    assets = frontend / "assets"
    assets.mkdir(parents=True)
    (frontend / "index.html").write_text(
        "<!doctype html><main>runtime-index</main>",
        encoding="utf-8",
    )
    (assets / "app.js").write_text(
        "globalThis.docrestoreRuntime = true;",
        encoding="utf-8",
    )
    return frontend


def _make_storage(root: Path) -> LocalFileSystemStorage:
    return LocalFileSystemStorage(
        {
            StorageArea.UPLOADS: root / "inputs",
            StorageArea.OUTPUTS: root / "outputs",
        },
    )


def _make_production_app(
    root: Path,
    context: _FakeRuntimeContext,
    *,
    frontend: Path | None = None,
) -> FastAPI:
    return app_module.create_app(
        PipelineConfig(db_path=str(root / "db" / "docrestore.db")),
        storage=_make_storage(root),
        production=True,
        runtime_context=context,
        frontend_dir=frontend or _make_frontend(root),
        auto_configure=False,
    )


def test_production_requires_explicit_dependencies_and_disables_auto_configure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """生产参数不完整或仍开启自动探测时必须在监听前失败。"""
    with pytest.raises(RuntimeError, match="auto_configure=False"):
        app_module.create_app(production=True)

    missing_pattern = "config.*storage.*runtime_context.*frontend_dir"
    with pytest.raises(RuntimeError, match=missing_pattern):
        app_module.create_app(production=True, auto_configure=False)

    frontend = _make_frontend(tmp_path)
    context = _FakeRuntimeContext()
    calls: list[str] = []

    def record_auto_configure(_config: PipelineConfig) -> None:
        calls.append("called")

    for name in (
        "_auto_configure_paddle",
        "_auto_configure_deepseek",
        "_auto_configure_ocr_acceleration",
        "_auto_configure_llm",
    ):
        monkeypatch.setattr(app_module, name, record_auto_configure)

    app = _make_production_app(tmp_path, context, frontend=frontend)

    assert calls == []
    assert app.state.production is True
    assert app.state.storage is app.state.upload_runtime.storage


def test_missing_frontend_index_fails_fast(tmp_path: Path) -> None:
    """缺少 index.html 不能启动后再把所有请求变成 404。"""
    frontend = tmp_path / "frontend"
    frontend.mkdir()

    with pytest.raises(RuntimeError, match="缺少 index.html"):
        app_module.create_app(frontend_dir=frontend, auto_configure=False)


@pytest.mark.asyncio
async def test_readiness_is_authenticated_and_only_ready_returns_200(
    tmp_path: Path,
) -> None:
    """liveness 免鉴权；readiness 鉴权且严格区分四态。"""
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        health = await client.get("/api/v1/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        unauthorized = await client.get("/api/v1/runtime/readiness")
        assert unauthorized.status_code == 401

        for runtime_status, runtime_code, expected_http in (
            ("starting", "RUNTIME_STARTING", 503),
            ("failed", "OCR_INIT_FAILED", 503),
            ("stopping", "RUNTIME_STOPPING", 503),
            ("ready", "RUNTIME_READY", 200),
        ):
            context.status = runtime_status
            context.code = runtime_code
            response = await client.get(
                "/api/v1/runtime/readiness",
                headers=_AUTH_HEADERS,
            )
            assert response.status_code == expected_http
            assert response.json()["status"] == runtime_status
            assert response.json()["code"] == runtime_code


@pytest.mark.asyncio
async def test_spa_fallback_preserves_backend_and_asset_404_boundaries(
    tmp_path: Path,
) -> None:
    """SPA 只接 extensionless deep link，不吞 API/asset/traversal 失败。"""
    frontend = _make_frontend(tmp_path)
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside-secret", encoding="utf-8")
    (frontend / "escape").symlink_to(outside)
    (frontend / "assets" / "escape.txt").symlink_to(outside)
    app = _make_production_app(
        tmp_path,
        _FakeRuntimeContext(),
        frontend=frontend,
    )
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        asset = await client.get("/assets/app.js")
        assert asset.status_code == 200
        assert "docrestoreRuntime" in asset.text

        deep_link = await client.get("/tasks/opaque-task")
        assert deep_link.status_code == 200
        assert "runtime-index" in deep_link.text

        api_404 = await client.get("/api/v1/does-not-exist", headers=_AUTH_HEADERS)
        assert api_404.status_code == 404
        assert api_404.json() == {"detail": "Not Found"}
        assert "runtime-index" not in api_404.text

        openapi = await client.get("/openapi.json")
        assert openapi.status_code == 200
        assert openapi.json()["info"]["title"] == "DocRestore"

        for path in (
            "/assets/missing.js",
            "/escape",
            "/assets/escape.txt",
            "/.env",
            "/%2e%2e/outside-secret.txt",
            "/assets/%2e%2e/%2e%2e/outside-secret.txt",
        ):
            response = await client.get(path)
            assert response.status_code == 404, path
            assert "runtime-index" not in response.text, path
            assert "outside-secret" not in response.text, path


async def _wait_for_status(
    context: _FakeRuntimeContext,
    expected: str,
) -> None:
    for _ in range(100):
        if context.status == expected:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"runtime 未进入预期状态: {expected}")


@pytest.mark.asyncio
async def test_production_warmup_transitions_starting_ready_and_stopping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """生产 HTTP 可在后台预热时保持 starting，握手完成后落 ready。"""
    gate = asyncio.Event()
    engine_manager = _FakeEngineManager(gate=gate)
    monkeypatch.setattr(
        app_module,
        "EngineManager",
        lambda *_args, **_kwargs: engine_manager,
    )

    def forbidden_global_scan() -> list[int]:
        raise AssertionError("production 不得执行全局 stale 进程扫描")

    monkeypatch.setattr(
        app_module,
        "cleanup_stale_ppocr_servers",
        forbidden_global_scan,
    )
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async with app.router.lifespan_context(app):
        assert context.status == "starting"
        assert engine_manager.ensure_called == 1
        gate.set()
        await _wait_for_status(context, "ready")
        assert context.component_name == "paddle"
        assert context.runtime_versions == engine_manager.runtime_versions

    assert context.status == "stopping"
    assert context.transitions == ["ready", "stopping"]
    assert engine_manager.shutdown_called == 1


@pytest.mark.asyncio
async def test_production_warmup_failure_persists_stable_failed_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OCR 初始化异常不泄露到 snapshot，并稳定映射为 OCR_INIT_FAILED。"""
    engine_manager = _FakeEngineManager(
        failure=RuntimeError("sensitive absolute path /customer/input.png"),
    )
    monkeypatch.setattr(
        app_module,
        "EngineManager",
        lambda *_args, **_kwargs: engine_manager,
    )
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async with app.router.lifespan_context(app):
        await _wait_for_status(context, "failed")
        snapshot_text = str(context.snapshot())
        assert context.code == "OCR_INIT_FAILED"
        assert "customer" not in snapshot_text
        assert "input.png" not in snapshot_text

    assert context.transitions == ["failed:OCR_INIT_FAILED", "stopping"]
    assert engine_manager.shutdown_called == 1


@pytest.mark.asyncio
async def test_production_ready_becomes_failed_when_ocr_process_dies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ready 后 worker/server 退出必须主动降为稳定 503 状态。"""
    engine_manager = _FakeEngineManager()
    monkeypatch.setattr(
        app_module,
        "EngineManager",
        lambda *_args, **_kwargs: engine_manager,
    )
    monkeypatch.setattr(app_module, "_OCR_RUNTIME_HEALTH_POLL_SECONDS", 0.0)
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async with app.router.lifespan_context(app):
        await _wait_for_status(context, "ready")
        engine_manager.is_ready = False
        await _wait_for_status(context, "failed")
        assert context.code == "OCR_RUNTIME_UNAVAILABLE"

    assert context.transitions == [
        "ready",
        "failed:OCR_RUNTIME_UNAVAILABLE",
        "stopping",
    ]


@pytest.mark.asyncio
async def test_production_switch_observer_closes_query_window_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧 worker 拆除边界立即 503，不等待健康轮询再恢复 ready。"""
    engine_manager = _FakeEngineManager()
    observed: dict[str, object] = {}

    def manager_factory(*_args: object, **kwargs: object) -> object:
        observed["switch_observer"] = kwargs.get("switch_observer")
        return engine_manager

    monkeypatch.setattr(app_module, "EngineManager", manager_factory)
    monkeypatch.setattr(app_module, "_OCR_RUNTIME_HEALTH_POLL_SECONDS", 60.0)
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async with app.router.lifespan_context(app):
        await _wait_for_status(context, "ready")
        observer = observed["switch_observer"]
        assert isinstance(observer, app_module._ProductionOCRSwitchObserver)
        observer.on_switch_starting()
        assert context.code == "RUNTIME_STARTING"
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            switching = await client.get(
                "/api/v1/runtime/readiness",
                headers=_AUTH_HEADERS,
            )
            assert switching.status_code == 503
            assert switching.json()["status"] == "starting"

            observer.on_switch_ready(engine_manager.runtime_versions)

            recovered = await client.get(
                "/api/v1/runtime/readiness",
                headers=_AUTH_HEADERS,
            )
            assert recovered.status_code == 200
            assert recovered.json()["status"] == "ready"

    assert context.transitions == [
        "ready",
        "starting",
        "ready",
        "stopping",
    ]


@pytest.mark.asyncio
async def test_production_switch_observer_marks_failure_without_polling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """切换失败同步落 failed/503，不等待 monitor 发现锁已释放。"""
    engine_manager = _FakeEngineManager()
    observed: dict[str, object] = {}

    def manager_factory(*_args: object, **kwargs: object) -> object:
        observed["switch_observer"] = kwargs.get("switch_observer")
        return engine_manager

    monkeypatch.setattr(app_module, "EngineManager", manager_factory)
    monkeypatch.setattr(app_module, "_OCR_RUNTIME_HEALTH_POLL_SECONDS", 60.0)
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async with app.router.lifespan_context(app):
        await _wait_for_status(context, "ready")
        observer = observed["switch_observer"]
        assert isinstance(observer, app_module._ProductionOCRSwitchObserver)
        observer.on_switch_starting()
        observer.on_switch_failed()
        assert context.code == "OCR_RUNTIME_UNAVAILABLE"

    assert context.transitions == [
        "ready",
        "starting",
        "failed:OCR_RUNTIME_UNAVAILABLE",
        "stopping",
    ]


@pytest.mark.asyncio
async def test_manager_created_paddle_restart_stays_starting_across_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 Manager→Paddle 重启超过轮询周期仍是 503 切换态。"""
    context = _FakeRuntimeContext()
    observer = app_module._ProductionOCRSwitchObserver(
        context,
        context,
        "paddle",
    )
    config = PipelineConfig().ocr.model_copy(update={
        "model": "paddle-ocr/docrestore-paddle-suite",
        "paddle_profile_id": "docrestore-paddle-suite",
        "paddle_pipeline": "basic",
        "production_runtime": True,
        "gpu_id": "0",
    })
    manager = EngineManager(
        config,
        asyncio.Lock(),
        switch_observer=observer,
    )
    initialize_count = 0
    restart_started = asyncio.Event()
    release_restart = asyncio.Event()

    async def fake_initialize(
        engine: PaddleOCREngine,
        on_progress: object = None,
    ) -> None:
        del on_progress
        nonlocal initialize_count
        initialize_count += 1
        if initialize_count == 2:
            restart_started.set()
            await release_restart.wait()
        engine._ready = True
        engine._process = type("AliveProcess", (), {"returncode": None})()
        engine._runtime_versions = dict(manager.runtime_versions or {
            "paddleocr": "3.7.0",
            "paddlex": "3.7.2",
            "paddlepaddle": "3.3.0",
        })

    async def fake_shutdown(
        engine: PaddleOCREngine,
        *,
        force: bool = False,
    ) -> None:
        del force
        engine._ready = False
        engine._process = None
        engine._runtime_versions = {}

    monkeypatch.setattr(PaddleOCREngine, "initialize", fake_initialize)
    monkeypatch.setattr(PaddleOCREngine, "shutdown", fake_shutdown)
    monkeypatch.setattr(engine_manager_module, "list_gpus", lambda: [])
    monkeypatch.setattr(app_module, "_OCR_RUNTIME_HEALTH_POLL_SECONDS", 0.001)

    engine = await manager.ensure()
    assert isinstance(engine, PaddleOCREngine)
    assert engine._lifecycle_observer is manager
    assert context.transitions == []  # 初始 warmup 不是已就绪 worker 切换
    versions = {
        "paddleocr": "3.7.0",
        "paddlex": "3.7.2",
        "paddlepaddle": "3.3.0",
    }
    engine._runtime_versions = dict(versions)
    context.mark_ready("paddle", versions)
    monitor = asyncio.create_task(
        app_module._monitor_production_ocr_runtime(manager, context),
    )

    restart = asyncio.create_task(engine._restart_worker())
    await asyncio.wait_for(restart_started.wait(), timeout=1)
    await asyncio.sleep(0.01)  # 跨越多个 monitor poll
    assert manager.is_switching is True
    assert context.status == "starting"
    assert context.code == "RUNTIME_STARTING"

    release_restart.set()
    await restart
    assert manager.is_switching is False
    assert context.status == "ready"

    async def fail_initialize(
        on_progress: object = None,
    ) -> None:
        del on_progress
        raise RuntimeError("restart failed")

    monkeypatch.setattr(engine, "initialize", fail_initialize)
    with pytest.raises(RuntimeError, match="restart failed"):
        await engine._restart_worker()
    assert manager.is_switching is False
    assert context.status == "failed"
    assert context.code == "OCR_RUNTIME_UNAVAILABLE"
    await asyncio.wait_for(monitor, timeout=1)
    assert context.transitions == [
        "ready",
        "starting",
        "ready",
        "starting",
        "failed:OCR_RUNTIME_UNAVAILABLE",
    ]


@pytest.mark.asyncio
async def test_production_task_restore_failure_logs_only_stable_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """历史任务水合失败不阻断新任务，也不得泄露 DB 异常正文。"""
    sensitive_message = "database row contains /customer/private/input.png"
    engine_manager = _FakeEngineManager()

    async def fail_hydration(_manager: TaskManager) -> None:
        raise RuntimeError(sensitive_message)

    monkeypatch.setattr(
        app_module,
        "EngineManager",
        lambda *_args, **_kwargs: engine_manager,
    )
    monkeypatch.setattr(
        TaskManager,
        "load_persisted_tasks",
        fail_hydration,
    )
    caplog.set_level(logging.WARNING, logger=app_module.__name__)
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async with app.router.lifespan_context(app):
        await _wait_for_status(context, "ready")

    records = [
        record for record in caplog.records if record.name == app_module.__name__
    ]
    assert any(
        "code=TASK_RESTORE_FAILED" in record.getMessage()
        for record in records
    )
    assert all(record.exc_info is None for record in records)
    assert sensitive_message not in caplog.text
    assert "Traceback" not in caplog.text


@pytest.mark.asyncio
async def test_version_mismatch_code_is_not_overwritten_by_warmup_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """context 已落精确 mismatch code 时不得降格成 OCR_INIT_FAILED。"""
    engine_manager = _FakeEngineManager()
    monkeypatch.setattr(
        app_module,
        "EngineManager",
        lambda *_args, **_kwargs: engine_manager,
    )
    context = _VersionMismatchRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async with app.router.lifespan_context(app):
        await _wait_for_status(context, "failed")
        assert context.code == "MODEL_VERSION_MISMATCH"
        assert "failed:OCR_INIT_FAILED" not in context.transitions

    assert context.transitions == ["failed:MODEL_VERSION_MISMATCH", "stopping"]
    assert engine_manager.rejected_codes == ["MODEL_VERSION_MISMATCH"]


@pytest.mark.asyncio
async def test_production_startup_failure_logs_only_stable_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """生产启动回滚不得把异常正文或 traceback 写入日志/上抛边界。"""
    sensitive_message = "sensitive startup path /customer/private/input.png"
    startup_error = RuntimeError(sensitive_message)
    shutdown_calls: list[str] = []

    async def fail_initialize(_pipeline: object) -> None:
        raise startup_error

    async def record_shutdown(_pipeline: object) -> None:
        shutdown_calls.append("pipeline")

    monkeypatch.setattr(Pipeline, "initialize", fail_initialize)
    monkeypatch.setattr(Pipeline, "shutdown", record_shutdown)
    caplog.set_level(logging.ERROR, logger=app_module.__name__)
    app = _make_production_app(tmp_path, _FakeRuntimeContext())

    with pytest.raises(RuntimeError, match="^RUNTIME_START_FAILED$"):
        async with app.router.lifespan_context(app):
            pytest.fail("启动失败后不得进入服务阶段")

    records = [
        record for record in caplog.records if record.name == app_module.__name__
    ]
    assert shutdown_calls == ["pipeline"]
    assert any("code=RUNTIME_START_FAILED" in record.getMessage() for record in records)
    assert all(record.exc_info is None for record in records)
    assert sensitive_message not in caplog.text
    assert "Traceback" not in caplog.text


def test_development_startup_failure_retains_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """开发入口仍记录原异常 traceback，避免安全收口削弱本地排障。"""
    sensitive_message = "development initialization failure"
    startup_error = RuntimeError(sensitive_message)
    caplog.set_level(logging.ERROR, logger=app_module.__name__)
    try:
        raise startup_error
    except RuntimeError:
        app_module._log_startup_failure(False, "Pipeline 初始化失败")

    records = [
        record for record in caplog.records if record.name == app_module.__name__
    ]
    assert any(record.exc_info is not None for record in records)
    assert sensitive_message in caplog.text
    assert "Traceback" in caplog.text


@pytest.mark.asyncio
async def test_production_shutdown_is_bounded_and_continues_after_failures(  # noqa: C901
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """生产单步超时/异常只记稳定信息，并继续释放后续资源。"""
    sensitive_message = "sensitive shutdown path /customer/private/database.sqlite"
    events: list[str] = []
    release_manager_shutdown = asyncio.Event()
    engine_manager = _FakeEngineManager()

    async def noop_pipeline_initialize(_pipeline: object) -> None:
        return None

    async def noop_database_initialize(_database: object) -> None:
        return None

    async def noop_hydration(_manager: object) -> None:
        return None

    async def block_manager_shutdown(_manager: object) -> None:
        events.append("manager")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # 模拟 upload/task rmtree 的 shield+循环：收到取消后仍等待线程收口。
            await release_manager_shutdown.wait()

    async def start_recording_cleanup_task(
        _runtime: object,
        _provider: object,
    ) -> asyncio.Task[None]:
        async def cleanup_loop() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                events.append("upload_cleanup")

        task = asyncio.create_task(cleanup_loop())
        await asyncio.sleep(0)
        return task

    async def record_referenced_cleanup(
        _manager: object,
        _runtime: object,
        *,
        production: bool = False,
    ) -> None:
        assert production is True
        events.append("referenced_uploads")

    async def fail_pipeline_shutdown(_pipeline: object) -> None:
        events.append("pipeline")
        raise RuntimeError(sensitive_message)

    async def record_database_close(_database: object) -> None:
        events.append("database")

    monkeypatch.setattr(
        app_module,
        "PRODUCTION_SHUTDOWN_STEP_TIMEOUT_SECONDS",
        0.01,
    )
    monkeypatch.setattr(
        app_module,
        "EngineManager",
        lambda *_args, **_kwargs: engine_manager,
    )
    monkeypatch.setattr(Pipeline, "initialize", noop_pipeline_initialize)
    monkeypatch.setattr(Pipeline, "shutdown", fail_pipeline_shutdown)
    monkeypatch.setattr(
        TaskDatabase,
        "initialize",
        noop_database_initialize,
    )
    monkeypatch.setattr(TaskDatabase, "close", record_database_close)
    monkeypatch.setattr(
        TaskManager,
        "load_persisted_tasks",
        noop_hydration,
    )
    monkeypatch.setattr(
        TaskManager,
        "shutdown",
        block_manager_shutdown,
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
    caplog.set_level(logging.ERROR, logger=app_module.__name__)
    context = _FakeRuntimeContext()
    app = _make_production_app(tmp_path, context)

    async def run_lifespan() -> None:
        with pytest.raises(RuntimeError, match="^RUNTIME_SHUTDOWN_FAILED$"):
            async with app.router.lifespan_context(app):
                await _wait_for_status(context, "ready")

    started = asyncio.get_running_loop().time()
    try:
        await asyncio.wait_for(run_lifespan(), timeout=0.5)
        elapsed = asyncio.get_running_loop().time() - started
        assert elapsed < 0.2
        assert any(
            not operation.done()
            for operation in app.state.pending_lifecycle_operations
        )
    finally:
        release_manager_shutdown.set()
        for _ in range(100):
            if not app.state.pending_lifecycle_operations:
                break
            await asyncio.sleep(0)
    assert not app.state.pending_lifecycle_operations

    records = [
        record for record in caplog.records if record.name == app_module.__name__
    ]
    assert events == [
        "manager",
        "upload_cleanup",
        "referenced_uploads",
        "pipeline",
        "database",
    ]
    assert context.status == "stopping"
    assert any(
        "code=RUNTIME_SHUTDOWN_FAILED step=TASK_MANAGER" in record.getMessage()
        for record in records
    )
    assert any(
        "code=RUNTIME_SHUTDOWN_FAILED step=PIPELINE" in record.getMessage()
        for record in records
    )
    assert all(record.exc_info is None for record in records)
    assert sensitive_message not in caplog.text
    assert "Traceback" not in caplog.text
