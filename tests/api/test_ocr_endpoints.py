# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""OCR 引擎按需预热接口测试

覆盖 GET /ocr/status 与 POST /ocr/warmup 的 ready/switching/accepted
三态分支，以及未挂载 EngineManager 时的 500 兜底。
不依赖真实 GPU 与图片：用 MagicMock 模拟 EngineManager。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from docrestore.api.errors import (
    APIErrorCode,
    ApiBusinessError,
    api_business_error_handler,
)
from docrestore.api.routes import _get_manager, router, set_task_manager
from docrestore.api.schemas import OCRConfigRequest, OCRWarmupRequest
from docrestore.api.upload import UploadRuntime
from docrestore.ocr.gpu_detect import GPUInfo
from docrestore.pipeline.config import OCRConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus

from ..support.ocr_engine import FixtureOCREngine

API_PREFIX = "/api/v1"


@pytest.mark.parametrize(
    "gpu_id",
    [
        "00",
        "01",
        "-1",
        "1,2",
        " 1",
        "1 ",
        "GPU-abc",
        "0\nforged=ready",
        "1000",
    ],
)
def test_gpu_id_rejects_noncanonical_or_injectable_values(gpu_id: str) -> None:
    """API 与持久化配置共用同一规范物理索引边界。"""
    for model in (OCRConfigRequest, OCRWarmupRequest, OCRConfig):
        with pytest.raises(ValidationError):
            model(gpu_id=gpu_id)


@pytest.mark.parametrize("gpu_id", [None, "0", "1", "42", "999"])
def test_gpu_id_accepts_canonical_physical_index(gpu_id: str | None) -> None:
    """None 保留自动探测；显式值只允许单个规范十进制索引。"""
    assert OCRConfigRequest(gpu_id=gpu_id).gpu_id == gpu_id
    assert OCRWarmupRequest(gpu_id=gpu_id).gpu_id == gpu_id
    assert OCRConfig(gpu_id=gpu_id).gpu_id == gpu_id


def _make_engine_manager_mock(
    *,
    model: str = "paddle-ocr/ppocr-v4",
    gpu: str = "0",
    gpu_name: str = "",
    is_ready: bool = True,
    is_switching: bool = False,
    degraded_reason: str = "",
    ocr_config: OCRConfig | None = None,
) -> MagicMock:
    """构造一个 EngineManager 的鸭子类型替身。"""
    em = MagicMock(name="EngineManager")
    em.current_model = model
    em.current_gpu = gpu
    em.current_gpu_name = gpu_name
    em.is_ready = is_ready
    em.is_switching = is_switching
    em.degraded_reason = degraded_reason
    em.default_config = OCRConfig()
    em.current_config = ocr_config or OCRConfig(
        resolved_ocr_acceleration_profile="gpu_balanced",
        ocr_acceleration_reason="测试硬件 profile",
        ocr_batch_size=2,
        ocr_cpu_threads=12,
        gpu_memory_utilization=0.6,
        # 与 gpu_balanced 实际值一致：max_model_len 须 > 6144（PaddleOCR-VL 识别端
        # 写死 4096 输出 + ~2048 图像输入），max_tokens 严格 < max_model_len。
        max_model_len=8192,
        max_tokens=4096,
        paddle_server_backend_config="backend/docrestore/resources/ppocr_vl_backend_lowmem.yaml",
    )
    em.ensure = AsyncMock()
    return em


async def _make_app(
    engine_manager: MagicMock | None,
    *,
    allowed_providers: tuple[str, ...] | None = None,
    default_ocr: OCRConfig | None = None,
) -> tuple[FastAPI, Pipeline]:
    """构造仅挂载 OCR/Task 路由的最小 FastAPI 应用。

    与 conftest.api_client 不同：这里允许选择性挂载 engine_manager，
    以便测试 500 兜底路径。
    """
    ocr = default_ocr or OCRConfig(allowed_providers=allowed_providers)
    config = PipelineConfig(ocr=ocr)
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(FixtureOCREngine())
    await pipeline.initialize()

    manager = TaskManager(pipeline)
    set_task_manager(manager)

    app = FastAPI()
    app.add_exception_handler(
        ApiBusinessError,
        api_business_error_handler,  # type: ignore[arg-type]
    )
    app.include_router(router, prefix=API_PREFIX)
    app.state.upload_runtime = UploadRuntime(manager.storage)
    if engine_manager is not None:
        engine_manager.default_config = ocr
        app.state.engine_manager = engine_manager
    return app, pipeline


@pytest.fixture
async def ocr_client_with_em() -> AsyncIterator[tuple[AsyncClient, MagicMock]]:
    """挂载默认 fake EngineManager（已就绪、模型匹配）的客户端。"""
    em = _make_engine_manager_mock()
    app, pipeline = await _make_app(em)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac, em
    await pipeline.shutdown()
    set_task_manager(None)


@pytest.fixture
async def ocr_client_without_em() -> AsyncIterator[AsyncClient]:
    """未挂载 EngineManager 的客户端，用于验证 500 兜底。"""
    app, pipeline = await _make_app(None)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    await pipeline.shutdown()
    set_task_manager(None)


@pytest.fixture
def inline_asyncio_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """在线程行为不属于断言目标时，避免受限环境的 executor 退出卡顿。"""

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)


class TestOcrStatus:
    """GET /ocr/status"""

    @pytest.mark.asyncio
    async def test_returns_engine_state_fields(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """status 字段应原样映射 EngineManager 的当前状态。"""
        client, em = ocr_client_with_em
        em.current_model = "deepseek-ocr-2"
        em.current_gpu = "0"
        em.current_gpu_name = "NVIDIA GeForce RTX 4070 SUPER"
        em.is_ready = False
        em.is_switching = True
        em.current_config = em.current_config.model_copy(update={
            "paddle_pipeline": "structure",
            "paddle_use_doc_unwarping": True,
        })

        resp = await client.get(f"{API_PREFIX}/ocr/status")

        assert resp.status_code == 200
        body: dict[str, Any] = resp.json()
        assert body["current_model"] == "deepseek-ocr-2"
        assert body["default_model"] == "paddle-ocr/ppocr-v4"
        assert body["available_providers"] == ["paddle-ocr", "deepseek"]
        assert body["current_gpu"] == "0"
        assert body["current_gpu_name"] == "NVIDIA GeForce RTX 4070 SUPER"
        assert body["is_ready"] is False
        assert body["is_switching"] is True
        assert body["degraded_reason"] == ""  # 默认未降级
        assert body["ocr_acceleration_profile"] == "auto"
        assert body["resolved_ocr_acceleration_profile"] == "gpu_balanced"
        assert body["ocr_acceleration_reason"] == "测试硬件 profile"
        assert body["paddle_pipeline"] == "structure"
        assert body["default_paddle_pipeline"] == "vl"
        assert body["paddle_use_doc_unwarping"] is True
        assert body["ocr_batch_size"] == 2
        assert body["ocr_cpu_threads"] == 12
        assert body["gpu_memory_utilization"] == 0.6
        assert body["max_model_len"] == 8192
        assert body["max_tokens"] == 4096
        assert body["paddle_server_backend_config"].endswith(
            "ppocr_vl_backend_lowmem.yaml",
        )

    @pytest.mark.asyncio
    async def test_exposes_vl_degraded_reason(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """#96：VL 退本地降级码经 /ocr/status 透出，前端徽章据此提示。"""
        client, em = ocr_client_with_em
        em.degraded_reason = "vl_no_server_python"

        resp = await client.get(f"{API_PREFIX}/ocr/status")

        assert resp.status_code == 200
        assert resp.json()["degraded_reason"] == "vl_no_server_python"

    @pytest.mark.asyncio
    async def test_exposes_production_canonical_capabilities(self) -> None:
        """production 能力恒取默认配置，不受当前历史引擎影响。"""
        production_ocr = OCRConfig(
            model="paddle-ocr/docrestore-paddle-suite",
            paddle_profile_id="docrestore-paddle-suite",
            allowed_providers=("paddle-ocr",),
            production_runtime=True,
        )
        em = _make_engine_manager_mock(model="paddle-ocr/ppocr-v4")
        app, pipeline = await _make_app(em, default_ocr=production_ocr)
        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                response = await client.get(f"{API_PREFIX}/ocr/status")
        finally:
            await pipeline.shutdown()
            set_task_manager(None)

        assert response.status_code == 200
        assert response.json()["default_model"] == (
            "paddle-ocr/docrestore-paddle-suite"
        )
        assert response.json()["available_providers"] == ["paddle-ocr"]

    @pytest.mark.asyncio
    async def test_returns_500_when_engine_manager_missing(
        self,
        ocr_client_without_em: AsyncClient,
    ) -> None:
        """未挂载 EngineManager → 500 + 中文错误提示。"""
        resp = await ocr_client_without_em.get(f"{API_PREFIX}/ocr/status")

        assert resp.status_code == 500
        assert "EngineManager" in resp.json()["detail"]


class TestOcrWarmup:
    """POST /ocr/warmup"""

    @pytest.mark.asyncio
    async def test_returns_ready_when_already_matched(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """已就绪且模型/GPU 都匹配 → 直接 ready，不触发 ensure。"""
        client, em = ocr_client_with_em
        em.current_model = "paddle-ocr/ppocr-v4"
        em.current_gpu = "1"
        em.is_ready = True
        em.is_switching = False

        resp = await client.post(
            f"{API_PREFIX}/ocr/warmup",
            json={"model": "paddle-ocr/ppocr-v4", "gpu_id": "1"},
        )

        assert resp.status_code == 200
        assert resp.json() == {"status": "ready", "message": "引擎已就绪"}
        em.ensure.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rejects_provider_missing_from_runtime_manifest(self) -> None:
        """独立制品未打包 DeepSeek 时在启动 worker 前结构化拒绝。"""
        em = _make_engine_manager_mock()
        app, pipeline = await _make_app(
            em,
            allowed_providers=("paddle-ocr",),
        )
        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                response = await client.post(
                    f"{API_PREFIX}/ocr/warmup",
                    json={"model": "deepseek/ocr-2", "gpu_id": "0"},
                )
        finally:
            await pipeline.shutdown()
            set_task_manager(None)

        assert response.status_code == 400
        assert response.json()["code"] == APIErrorCode.OCR_OPTION_UNSUPPORTED
        assert response.json()["params"] == {
            "option": "model",
            "context": "runtime_provider",
        }
        em.ensure.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_production_rejects_explicit_noncanonical_paddle_model(
        self,
    ) -> None:
        """显式历史 Paddle model 必须 400，不得静默改写为 profile。"""
        production_ocr = OCRConfig(
            model="paddle-ocr/docrestore-paddle-suite",
            paddle_profile_id="docrestore-paddle-suite",
            allowed_providers=("paddle-ocr",),
            production_runtime=True,
        )
        em = _make_engine_manager_mock(
            model=production_ocr.model,
            ocr_config=production_ocr,
        )
        app, pipeline = await _make_app(em, default_ocr=production_ocr)
        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                response = await client.post(
                    f"{API_PREFIX}/ocr/warmup",
                    json={"model": "paddle-ocr/ppocr-v4", "gpu_id": "0"},
                )
        finally:
            await pipeline.shutdown()
            set_task_manager(None)

        assert response.status_code == 400
        assert response.json()["params"] == {
            "option": "model",
            "context": "runtime_model",
        }
        em.ensure.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_omitted_model_uses_production_canonical_default(self) -> None:
        """warmup 省略 model 时由服务端落地 canonical 默认。"""
        production_ocr = OCRConfig(
            model="paddle-ocr/docrestore-paddle-suite",
            paddle_profile_id="docrestore-paddle-suite",
            allowed_providers=("paddle-ocr",),
            production_runtime=True,
            gpu_id="0",
        )
        em = _make_engine_manager_mock(
            model=production_ocr.model,
            gpu="0",
            ocr_config=production_ocr,
        )
        app, pipeline = await _make_app(em, default_ocr=production_ocr)
        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                response = await client.post(
                    f"{API_PREFIX}/ocr/warmup",
                    json={"gpu_id": "0"},
                )
        finally:
            await pipeline.shutdown()
            set_task_manager(None)

        assert response.status_code == 200
        assert response.json()["status"] == "ready"
        em.ensure.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_returns_switching_when_lock_held(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """is_switching=True → 拒绝重入式预热，返回 switching。"""
        client, em = ocr_client_with_em
        em.is_ready = False
        em.is_switching = True

        resp = await client.post(
            f"{API_PREFIX}/ocr/warmup",
            json={"model": "deepseek-ocr-2", "gpu_id": "0"},
        )

        assert resp.status_code == 200
        assert resp.json()["status"] == "switching"
        em.ensure.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_accepted_triggers_background_ensure(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """模型/GPU 不匹配且未在切换 → accepted + 后台调用 em.ensure 一次。"""
        client, em = ocr_client_with_em
        em.current_model = "paddle-ocr/ppocr-v4"
        em.current_gpu = "1"
        em.is_ready = True
        em.is_switching = False

        resp = await client.post(
            f"{API_PREFIX}/ocr/warmup",
            json={"model": "deepseek-ocr-2", "gpu_id": "0"},
        )

        assert resp.status_code == 200
        assert resp.json()["status"] == "accepted"

        # 让事件循环把 create_task() 调度的协程跑完
        for _ in range(20):
            if em.ensure.await_count >= 1:
                break
            await asyncio.sleep(0.01)

        em.ensure.assert_awaited_once()
        # ensure 收到的应是 model_copy 后带新 model/gpu_id 的 OCRConfig
        called_config = em.ensure.await_args.args[0]
        assert called_config.model == "deepseek-ocr-2"
        assert called_config.gpu_id == "0"

    @pytest.mark.asyncio
    async def test_pipeline_mismatch_triggers_background_ensure(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """model/GPU 相同但 pipeline 不同也不能误报 ready。"""
        client, em = ocr_client_with_em
        em.current_model = "paddle-ocr/ppocr-v4"
        em.current_gpu = "0"
        em.is_ready = True

        resp = await client.post(
            f"{API_PREFIX}/ocr/warmup",
            json={
                "model": "paddle-ocr/ppocr-v4",
                "gpu_id": "0",
                "paddle_pipeline": "structure",
            },
        )

        assert resp.status_code == 200
        assert resp.json()["status"] == "accepted"
        for _ in range(20):
            if em.ensure.await_count >= 1:
                break
            await asyncio.sleep(0.01)
        called_config = em.ensure.await_args.args[0]
        assert called_config.paddle_pipeline == "structure"
        assert called_config.paddle_use_doc_unwarping is False

    @pytest.mark.asyncio
    async def test_doc_unwarping_mismatch_triggers_background_ensure(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """仅 UVDoc 开关不同也必须预热新 worker，不能误报 ready。"""
        client, em = ocr_client_with_em
        em.current_model = "paddle-ocr/ppocr-v4"
        em.current_gpu = "0"
        em.is_ready = True
        em.current_config = em.current_config.model_copy(
            update={"paddle_pipeline": "structure"},
        )

        resp = await client.post(
            f"{API_PREFIX}/ocr/warmup",
            json={
                "model": "paddle-ocr/ppocr-v4",
                "gpu_id": "0",
                "paddle_pipeline": "structure",
                "paddle_use_doc_unwarping": True,
            },
        )

        assert resp.status_code == 200
        assert resp.json()["status"] == "accepted"
        for _ in range(20):
            if em.ensure.await_count >= 1:
                break
            await asyncio.sleep(0.01)
        called_config = em.ensure.await_args.args[0]
        assert called_config.paddle_pipeline == "structure"
        assert called_config.paddle_use_doc_unwarping is True

    @pytest.mark.parametrize(
        ("payload", "context"),
        [
            pytest.param(
                {
                    "model": "deepseek/ocr-2",
                    "gpu_id": "0",
                    "paddle_use_doc_unwarping": True,
                },
                "ocr_model",
                id="deepseek",
            ),
            pytest.param(
                {
                    "model": "paddle-ocr/ppocr-v4",
                    "gpu_id": "0",
                    "paddle_pipeline": "basic",
                    "paddle_use_doc_unwarping": True,
                },
                "paddle_basic",
                id="basic",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_unsupported_doc_unwarping_fails_fast(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
        payload: dict[str, object],
        context: str,
    ) -> None:
        """DeepSeek/basic + UVDoc 在 warmup 前返回结构化 400。"""
        client, em = ocr_client_with_em

        resp = await client.post(f"{API_PREFIX}/ocr/warmup", json=payload)

        assert resp.status_code == 400
        body = resp.json()
        assert body["code"] == APIErrorCode.OCR_OPTION_UNSUPPORTED
        assert body["params"] == {
            "option": "paddle_use_doc_unwarping",
            "context": context,
        }
        em.ensure.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_warmup_without_gpu_id_uses_pick_best(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
    ) -> None:
        """请求不带 gpu_id → 路由调 pick_best_gpu，传给 ensure 的 config 带上落地后的索引。"""  # noqa: E501
        client, em = ocr_client_with_em
        em.current_model = ""
        em.current_gpu = ""
        em.is_ready = False
        em.is_switching = False

        with patch(
            "docrestore.api.routes.pick_best_gpu", return_value="3",
        ):
            resp = await client.post(
                f"{API_PREFIX}/ocr/warmup",
                json={"model": "paddle-ocr/ppocr-v4"},
            )

        assert resp.status_code == 200
        assert resp.json()["status"] == "accepted"

        for _ in range(20):
            if em.ensure.await_count >= 1:
                break
            await asyncio.sleep(0.01)

        em.ensure.assert_awaited_once()
        called_config = em.ensure.await_args.args[0]
        assert called_config.gpu_id == "3"


class TestCreateTaskProductionModel:
    """POST /tasks 的 production canonical model 边界。"""

    @pytest.mark.asyncio
    async def test_explicit_noncanonical_paddle_model_returns_400(
        self,
        inline_asyncio_to_thread: None,
    ) -> None:
        """任务请求显式传历史 Paddle alias 时拒绝，不静默改写。"""
        production_ocr = OCRConfig(
            model="paddle-ocr/docrestore-paddle-suite",
            paddle_profile_id="docrestore-paddle-suite",
            allowed_providers=("paddle-ocr",),
            production_runtime=True,
        )
        em = _make_engine_manager_mock(
            model=production_ocr.model,
            ocr_config=production_ocr,
        )
        app, pipeline = await _make_app(em, default_ocr=production_ocr)
        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                response = await client.post(
                    f"{API_PREFIX}/tasks",
                    json={
                        "image_dir": "missing-input",
                        "ocr": {"model": "paddle-ocr/ppocr-v4"},
                    },
                )
        finally:
            await pipeline.shutdown()
            set_task_manager(None)

        assert response.status_code == 400
        assert response.json()["params"] == {
            "option": "model",
            "context": "runtime_model",
        }


class TestCreateTaskDocUnwarping:
    """POST /tasks 对不支持 UVDoc 的 provider/pipeline/模式 fail-fast。"""

    @pytest.mark.parametrize(
        ("request_body", "context"),
        [
            pytest.param(
                {
                    "ocr": {
                        "model": "deepseek/ocr-2",
                        "paddle_use_doc_unwarping": True,
                    },
                },
                "ocr_model",
                id="deepseek",
            ),
            pytest.param(
                {
                    "ocr": {
                        "paddle_pipeline": "basic",
                        "paddle_use_doc_unwarping": True,
                    },
                },
                "paddle_basic",
                id="basic",
            ),
            pytest.param(
                {
                    "ocr": {
                        "paddle_pipeline": "basic",
                        "paddle_use_doc_unwarping": True,
                    },
                    "code": {"enable": True},
                },
                "code_mode",
                id="code",
            ),
            pytest.param(
                {
                    "ocr": {
                        "paddle_pipeline": "basic",
                        "paddle_use_doc_unwarping": True,
                    },
                    "ppt": {"enable": True},
                },
                "ppt_mode",
                id="ppt",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_unsupported_combination_returns_business_error(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
        request_body: dict[str, object],
        context: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """无效组合不创建后台任务，并返回 OCR_OPTION_UNSUPPORTED。"""
        client, _ = ocr_client_with_em
        payload = {"image_dir": "missing-input", **request_body}

        async def run_in_place(
            func: object,
            *args: object,
            **kwargs: object,
        ) -> object:
            assert callable(func)
            return func(*args, **kwargs)

        # CI 的受限环境中默认 executor 线程会在 pytest 退出阶段滞留；该用例
        # 只验证 guard 顺序，不需要真实线程，内联执行避免把环境噪声误判成挂起。
        monkeypatch.setattr(asyncio, "to_thread", run_in_place)

        resp = await client.post(f"{API_PREFIX}/tasks", json=payload)

        assert resp.status_code == 400
        body = resp.json()
        assert body["code"] == APIErrorCode.OCR_OPTION_UNSUPPORTED
        assert body["params"] == {
            "option": "paddle_use_doc_unwarping",
            "context": context,
        }


async def test_photo_configuration_guard_on_create_retry_resume(
    tmp_path: Path, ocr_client_with_em: tuple[AsyncClient, MagicMock],
) -> None:
    """实际照片的请求和既有任务均在登记后台任务前识别不兼容的 OCR。"""
    client, _ = ocr_client_with_em
    source = tmp_path / "photos"
    leaf = source / "volume"
    leaf.mkdir(parents=True)
    (leaf / "page.JPG").touch()
    manager = _get_manager()
    previous = Task(
        "previous", TaskStatus.FAILED, str(source), str(tmp_path / "out"),
        ocr=OCRConfig(paddle_pipeline="vl", paddle_use_doc_unwarping=True),
    )
    manager._tasks[previous.task_id] = previous
    responses = [await client.post(f"{API_PREFIX}/tasks", json={
        "image_dir": str(source), "ocr": {"paddle_use_doc_unwarping": True},
    })]
    for action in ("retry", "resume"):
        responses.append(await client.post(f"{API_PREFIX}/tasks/previous/{action}"))
    assert set(manager._tasks) == {previous.task_id}
    for response in responses:
        assert response.status_code == 400
        assert response.json()["params"]["context"] == "document_photo"


@pytest.mark.parametrize(("model", "paddle_pipeline"), [
    ("paddle-ocr/ppocr-v4", "basic"),
    ("deepseek/ocr-2", "vl"),
])
async def test_photo_alternative_is_accepted_on_create_retry_and_resume(
    tmp_path: Path, ocr_client_with_em: tuple[AsyncClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch, inline_asyncio_to_thread: None,
    model: str, paddle_pipeline: str,
) -> None:
    from docrestore.storage.base import StorageArea
    from docrestore.storage.local import LocalFileSystemStorage

    source, outputs = tmp_path / "photos", tmp_path / "outputs"
    source.mkdir()
    outputs.mkdir()
    (source / "page.png").touch()
    manager = _get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.UPLOADS: tmp_path / "uploads", StorageArea.OUTPUTS: outputs,
    }))
    monkeypatch.setattr(manager, "run_task", AsyncMock())
    client, _ = ocr_client_with_em
    created = await client.post(f"{API_PREFIX}/tasks", json={
        "image_dir": str(source),
        "ocr": {"model": model, "paddle_pipeline": paddle_pipeline},
    })
    assert created.status_code == 200
    new_task = manager._tasks[created.json()["task_id"]]
    assert new_task.ocr is not None
    assert new_task.ocr.model == model
    assert new_task.ocr.paddle_pipeline == paddle_pipeline
    for action in ("retry", "resume"):
        previous = Task(
            action, TaskStatus.FAILED, str(source), str(outputs / action),
            ocr=new_task.ocr,
        )
        manager._tasks[previous.task_id] = previous
        response = await client.post(f"{API_PREFIX}/tasks/{action}/{action}")
        assert response.status_code == 200
        restored = manager._tasks[response.json()["task_id"]].ocr
        assert restored is not None
        assert restored.model == model
        assert restored.paddle_pipeline == paddle_pipeline


async def test_photo_cpu_default_basic_is_accepted_without_ocr_override(
    tmp_path: Path, ocr_client_with_em: tuple[AsyncClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch, inline_asyncio_to_thread: None,
) -> None:
    from docrestore.storage.base import StorageArea
    from docrestore.storage.local import LocalFileSystemStorage

    source, outputs = tmp_path / "photos", tmp_path / "outputs"
    source.mkdir()
    outputs.mkdir()
    (source / "page.png").touch()
    manager = _get_manager()
    manager.pipeline.config.ocr.paddle_pipeline = "basic"
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.UPLOADS: tmp_path / "uploads", StorageArea.OUTPUTS: outputs,
    }))
    monkeypatch.setattr(manager, "run_task", AsyncMock())
    client, _ = ocr_client_with_em
    response = await client.post(f"{API_PREFIX}/tasks", json={"image_dir": str(source)})
    assert response.status_code == 200
    assert manager._tasks[response.json()["task_id"]].ocr is None
    assert manager.pipeline.config.ocr.paddle_pipeline == "basic"


def test_photo_guard_respects_pdf_markers_and_task_exclusions(tmp_path: Path) -> None:
    from docrestore.api.routes import _has_selected_photo

    for name in ("pdf", "photo"):
        leaf = tmp_path / name
        leaf.mkdir()
        (leaf / "page.png").touch()
    (tmp_path / "pdf/.render_done.json").write_text("{}")
    assert _has_selected_photo(tmp_path, OCRConfig())
    excluded = OCRConfig(exclude_images=["photo/page.png"])
    assert not _has_selected_photo(tmp_path, excluded)


@pytest.mark.parametrize("action", ["retry", "resume"])
async def test_legacy_code_task_recovers_mode_before_photo_guard(
    tmp_path: Path, ocr_client_with_em: tuple[AsyncClient, MagicMock],
    action: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docrestore.storage.base import StorageArea
    from docrestore.storage.local import LocalFileSystemStorage

    source = tmp_path / "photos"
    source.mkdir()
    (source / "page.JPG").touch()
    output = tmp_path / "outputs" / "previous"
    output.mkdir(parents=True)
    (output / "files-index.json").write_text("{}")
    manager = _get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.UPLOADS: tmp_path / "uploads", StorageArea.OUTPUTS: output.parent,
    }))
    monkeypatch.setattr(manager, "run_task", AsyncMock())
    previous = Task(
        "legacy", TaskStatus.FAILED, str(source), str(output),
        ocr=OCRConfig(paddle_pipeline="basic"),
    )
    manager._tasks[previous.task_id] = previous
    client, _ = ocr_client_with_em
    response = await client.post(f"{API_PREFIX}/tasks/legacy/{action}")
    assert response.status_code == 200
    restored = manager._tasks[response.json()["task_id"]].code
    assert restored is not None
    assert restored.enable


class TestProductionNerSetup:
    """不可变 production runtime 不提供 pip 安装面。"""

    @pytest.mark.asyncio
    async def test_setup_is_rejected_before_manager_lookup(self) -> None:
        """即使未注入安装器，production 也稳定返回业务错误。"""
        app, pipeline = await _make_app(None)
        app.state.production = True
        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                response = await client.post(f"{API_PREFIX}/ner/setup")
                status_response = await client.get(
                    f"{API_PREFIX}/ner/setup/status",
                )
                availability = await client.get(f"{API_PREFIX}/ner/status")
        finally:
            await pipeline.shutdown()
            set_task_manager(None)

        assert response.status_code == 409
        assert response.json()["code"] == APIErrorCode.NER_SETUP_UNAVAILABLE
        assert status_response.status_code == 409
        assert (
            status_response.json()["code"]
            == APIErrorCode.NER_SETUP_UNAVAILABLE
        )
        assert availability.status_code == 200
        assert availability.json()["setup_available"] is False


class TestGpuListing:
    """GET /gpus 枚举可用 GPU + 推荐索引"""

    @pytest.mark.asyncio
    async def test_returns_gpus_and_recommended(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
        inline_asyncio_to_thread: None,
    ) -> None:
        """list_gpus / pick_best_gpu 结果透传到响应体。"""
        client, _em = ocr_client_with_em
        fake_gpus = [
            GPUInfo(index="0", name="NVIDIA A2", memory_total_mb=15360),
            GPUInfo(
                index="1", name="NVIDIA RTX 4070 SUPER",
                memory_total_mb=12282, memory_free_mb=11000,
                compute_capability="8.9",
            ),
        ]

        with (
            patch(
                "docrestore.api.routes.list_gpus", return_value=fake_gpus,
            ),
            patch(
                "docrestore.api.routes.pick_best_gpu", return_value="0",
            ),
        ):
            resp = await client.get(f"{API_PREFIX}/gpus")

        assert resp.status_code == 200
        body = resp.json()
        assert body["recommended"] == "0"
        assert len(body["gpus"]) == 2
        assert body["gpus"][0]["name"] == "NVIDIA A2"
        assert body["gpus"][1]["memory_free_mb"] == 11000
        assert body["gpus"][1]["compute_capability"] == "8.9"

    @pytest.mark.asyncio
    async def test_empty_gpus(
        self,
        ocr_client_with_em: tuple[AsyncClient, MagicMock],
        inline_asyncio_to_thread: None,
    ) -> None:
        """探测为空 → gpus 空数组 + recommended null，不报错。"""
        client, _em = ocr_client_with_em
        with (
            patch("docrestore.api.routes.list_gpus", return_value=[]),
            patch(
                "docrestore.api.routes.pick_best_gpu", return_value=None,
            ),
        ):
            resp = await client.get(f"{API_PREFIX}/gpus")

        assert resp.status_code == 200
        body = resp.json()
        assert body["gpus"] == []
        assert body["recommended"] is None
