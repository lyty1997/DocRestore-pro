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
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""EngineManager 单元测试（纯 mock，CI 友好）

覆盖：
- ensure() 幂等：相同 model+gpu 连续调用只创建一次引擎
- ensure() 切换：model 或 gpu 变化时释放旧引擎 + 创建新引擎
- ensure() 初始化异常时清理半成品状态
- shutdown() 调用引擎 shutdown
- _extract_stderr_message 五个关键分支
- _start_ppocr_server：未配置 paddle_server_python 时跳过
- ppocr-server 启停编排：spawn 参数、drain 取消时机、句柄清空、启动扫描去重

进程管理语义本身（信号时序、atexit/SIGHUP 兜底名单、/proc 扫描）见
``tests/supervisor/``——#11 收口后这些不再是 engine_manager 的职责。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
import logging
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from docrestore.ocr import engine_manager as em_mod
from docrestore.ocr.engine_manager import EngineManager
from docrestore.pipeline.config import OCRConfig
from docrestore.supervisor.base import (
    ProcessTerminationError,
    StaleProcess,
    StdioSpec,
    SupervisedProcess,
)
from tests.ocr.conftest import SpySupervisor, make_supervised_process


def _make_manager(
    model: str = "paddle-ocr/ppocr-v4",
    gpu_id: str = "0",
) -> tuple[EngineManager, OCRConfig]:
    """构造 EngineManager 和对应配置。"""
    config = OCRConfig(model=model, gpu_id=gpu_id)
    gpu_lock = asyncio.Lock()
    manager = EngineManager(config, gpu_lock)
    return manager, config


def _make_mock_engine() -> MagicMock:
    """构造 mock 引擎（initialize/shutdown 均为 AsyncMock）。"""
    engine = MagicMock()
    engine.initialize = AsyncMock(return_value=None)
    engine.shutdown = AsyncMock(return_value=None)
    engine.is_ready = True
    return engine


class _RecordingSwitchObserver:
    """记录 EngineManager 同步切换通知的测试 observer。"""

    def __init__(self) -> None:
        self.events: list[object] = []

    def on_switch_starting(self) -> None:
        self.events.append("starting")

    def on_switch_ready(self, runtime_versions: Mapping[str, str]) -> None:
        self.events.append(("ready", dict(runtime_versions)))

    def on_switch_failed(self) -> None:
        self.events.append("failed")


class _FailingFailureObserver(_RecordingSwitchObserver):
    """模拟 failure observer 自身异常。"""

    def on_switch_failed(self) -> None:
        super().on_switch_failed()
        raise RuntimeError("observer-sensitive-failure")


def _install_ready_ppocr_server_state(
    manager: EngineManager,
    config: OCRConfig,
) -> MagicMock:
    """给 manager 注入一个与 config 匹配的已就绪托管 server。"""
    actual_config = config.model_copy(update={
        "gpu_id": manager._resolve_ppocr_server_gpu(config),
        "paddle_server_url": (
            config.paddle_server_url
            or config.build_default_paddle_server_url()
        ),
    })
    proc = MagicMock()
    proc.returncode = None
    manager._ppocr_server_proc = proc
    manager._ppocr_server_config = actual_config
    return proc


class TestEnsureIdempotent:
    """ensure() 在同一 model+gpu 上的幂等性"""

    @pytest.mark.asyncio
    async def test_same_model_only_creates_once(self) -> None:
        """相同 model+gpu 连续两次 ensure，create_engine 只调用一次。"""
        manager, _ = _make_manager(model="deepseek/ocr-2")
        mock_engine = _make_mock_engine()

        # deepseek 路径不走 ppocr-server，简化测试
        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=mock_engine,
        ) as mock_create:
            e1 = await manager.ensure()
            e2 = await manager.ensure()

        assert e1 is e2 is mock_engine
        assert mock_create.call_count == 1
        assert mock_engine.initialize.await_count == 1
        assert manager.current_model == "deepseek/ocr-2"


class TestSwitchObserver:
    """切换 observer 与 worker 拆除/握手使用同一同步边界。"""

    @pytest.mark.asyncio
    async def test_short_switch_notifies_before_shutdown_and_after_handshake(
        self,
    ) -> None:
        """即使切换短于轮询周期，也完整发出 starting → ready。"""
        observer = _RecordingSwitchObserver()
        config = OCRConfig(
            model="deepseek/ocr-2",
            gpu_id="0",
            production_runtime=True,
        )
        manager = EngineManager(
            config,
            asyncio.Lock(),
            switch_observer=observer,
        )
        first = _make_mock_engine()
        second = _make_mock_engine()
        versions = {
            "torch": "2.8.0",
            "transformers": "4.55.0",
            "vllm": "0.10.1",
        }
        second.runtime_versions = versions

        async def assert_starting_before_shutdown() -> None:
            assert observer.events == ["starting"]

        first.shutdown = AsyncMock(side_effect=assert_starting_before_shutdown)
        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            side_effect=[first, second],
        ):
            await manager.ensure()
            assert observer.events == []
            await manager.ensure(
                config.model_copy(update={"model": "deepseek/ocr-vl"}),
            )

        assert observer.events == ["starting", ("ready", versions)]

    @pytest.mark.asyncio
    async def test_dead_worker_fails_before_health_monitor_can_poll(
        self,
    ) -> None:
        """ready worker 意外退出后，请求只能同步收口 unavailable。"""
        observer = _RecordingSwitchObserver()
        config = OCRConfig(
            model="paddle-ocr/profile",
            gpu_id="0",
            paddle_pipeline="basic",
            production_runtime=True,
        )
        manager = EngineManager(
            config,
            asyncio.Lock(),
            switch_observer=observer,
        )
        worker = _make_mock_engine()

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=worker,
        ) as create_engine_mock:
            await manager.ensure()
            worker.is_ready = False
            with pytest.raises(RuntimeError, match="OCR_RUNTIME_UNAVAILABLE"):
                await manager.ensure()

        assert observer.events == ["failed"]
        assert create_engine_mock.call_count == 1
        worker.shutdown.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dead_vl_server_fails_before_health_monitor_can_poll(
        self,
    ) -> None:
        """worker 尚存但受管 VL server 退出时也禁止原地重建。"""
        observer = _RecordingSwitchObserver()
        config = OCRConfig(
            model="paddle-ocr/profile",
            gpu_id="0",
            paddle_pipeline="vl",
            production_runtime=True,
        )
        manager = EngineManager(
            config,
            asyncio.Lock(),
            switch_observer=observer,
        )
        worker = _make_mock_engine()
        prepare_server = AsyncMock()

        with (
            patch.object(manager, "_prepare_ppocr_server", prepare_server),
            patch.object(
                manager,
                "_ppocr_listener_owned_by_process_group",
                return_value=True,
            ),
            patch(
                "docrestore.ocr.engine_manager.create_engine",
                return_value=worker,
            ) as create_engine_mock,
        ):
            await manager.ensure()
            server_proc = _install_ready_ppocr_server_state(manager, config)
            assert manager.is_ready is True
            server_proc.returncode = 1
            with pytest.raises(RuntimeError, match="OCR_RUNTIME_UNAVAILABLE"):
                await manager.ensure()

        assert observer.events == ["failed"]
        assert create_engine_mock.call_count == 1
        assert prepare_server.await_count == 1

    @pytest.mark.asyncio
    async def test_exit_while_waiting_for_gpu_lock_fails_closed(
        self,
    ) -> None:
        """锁内首次检查后发生的退出由拆旧前复检捕获。"""
        observer = _RecordingSwitchObserver()
        gpu_lock = asyncio.Lock()
        config = OCRConfig(
            model="paddle-ocr/profile",
            gpu_id="0",
            paddle_pipeline="basic",
            production_runtime=True,
        )
        manager = EngineManager(
            config,
            gpu_lock,
            switch_observer=observer,
        )
        worker = _make_mock_engine()

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=worker,
        ) as create_engine_mock:
            await manager.ensure()
            await gpu_lock.acquire()
            switch = asyncio.create_task(
                manager.ensure(config.model_copy(update={
                    "paddle_pipeline": "structure",
                })),
            )
            for _ in range(100):
                if manager._switch_lock.locked():
                    break
                await asyncio.sleep(0)
            assert manager._switch_lock.locked()
            worker.is_ready = False
            gpu_lock.release()
            with pytest.raises(RuntimeError, match="OCR_RUNTIME_UNAVAILABLE"):
                await switch

        assert observer.events == ["failed"]
        assert create_engine_mock.call_count == 1

    @pytest.mark.asyncio
    async def test_controlled_restart_recovers_while_ensure_waits(
        self,
    ) -> None:
        """受控 restart 完成后复用新 worker，不误判死亡也不重复重建。"""
        observer = _RecordingSwitchObserver()
        gpu_lock = asyncio.Lock()
        config = OCRConfig(
            model="paddle-ocr/profile",
            gpu_id="0",
            paddle_pipeline="basic",
            production_runtime=True,
        )
        manager = EngineManager(
            config,
            gpu_lock,
            switch_observer=observer,
        )
        worker = _make_mock_engine()

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=worker,
        ) as create_engine_mock:
            await manager.ensure()
            await gpu_lock.acquire()
            manager._worker_restart_active = True
            worker.is_ready = False
            waiting = asyncio.create_task(manager.ensure())
            for _ in range(100):
                if manager._switch_lock.locked():
                    break
                await asyncio.sleep(0)
            assert manager._switch_lock.locked()
            worker.is_ready = True
            manager._worker_restart_active = False
            gpu_lock.release()
            assert await waiting is worker

        assert observer.events == []
        assert create_engine_mock.call_count == 1

    @pytest.mark.asyncio
    async def test_failed_switch_notifies_unavailable_after_cleanup(
        self,
    ) -> None:
        """旧引擎已拆后初始化失败，同步发 starting → failed。"""
        observer = _RecordingSwitchObserver()
        config = OCRConfig(model="deepseek/ocr-2", gpu_id="0")
        manager = EngineManager(
            config,
            asyncio.Lock(),
            switch_observer=observer,
        )
        first = _make_mock_engine()
        failed = _make_mock_engine()
        failed.initialize = AsyncMock(side_effect=RuntimeError("init failed"))
        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            side_effect=[first, failed],
        ):
            await manager.ensure()
            with pytest.raises(RuntimeError, match="init failed"):
                await manager.ensure(
                    OCRConfig(model="deepseek/ocr-vl", gpu_id="0"),
                )

        assert observer.events == ["starting", "failed"]
        assert manager.engine is None

    @pytest.mark.asyncio
    async def test_switch_without_production_observer_remains_supported(
        self,
    ) -> None:
        """开发/无 runtime context 路径无需 observer 也能正常切换。"""
        config = OCRConfig(model="deepseek/ocr-2", gpu_id="0")
        manager = EngineManager(config, asyncio.Lock())
        first = _make_mock_engine()
        second = _make_mock_engine()
        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            side_effect=[first, second],
        ):
            await manager.ensure()
            result = await manager.ensure(
                OCRConfig(model="deepseek/ocr-vl", gpu_id="0"),
            )

        assert result is second
        first.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_failure_observer_cannot_replace_cancelled_error_or_hold_lock(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """observer 自身失败不吞取消，且 ensure 离开时释放 switch lock。"""
        observer = _FailingFailureObserver()
        config = OCRConfig(
            model="deepseek/ocr-2",
            gpu_id="0",
            production_runtime=True,
        )
        manager = EngineManager(
            config,
            asyncio.Lock(),
            switch_observer=observer,
        )
        first = _make_mock_engine()
        cancelled = _make_mock_engine()
        cancelled.initialize = AsyncMock(side_effect=asyncio.CancelledError())
        caplog.set_level(logging.ERROR, logger=em_mod.__name__)

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            side_effect=[first, cancelled],
        ):
            await manager.ensure()
            with pytest.raises(asyncio.CancelledError):
                await manager.ensure(
                    config.model_copy(update={"model": "deepseek/ocr-vl"}),
                )

        assert observer.events == ["starting", "failed"]
        assert manager.is_switching is False
        assert manager.engine is None
        assert "code=OCR_SWITCH_FAILURE_NOTIFICATION_FAILED" in caplog.text
        assert "observer-sensitive-failure" not in caplog.text
        assert all(record.exc_info is None for record in caplog.records)


class TestEnsureSwitching:
    """ensure() 在 model/gpu 变化时的切换行为"""

    @pytest.mark.asyncio
    async def test_model_change_triggers_shutdown_and_recreate(
        self,
    ) -> None:
        """model 从 A 切到 B 时，旧引擎 shutdown + 创建新引擎。"""
        manager, _ = _make_manager(model="deepseek/ocr-2")
        engine_a = _make_mock_engine()
        engine_b = _make_mock_engine()

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            side_effect=[engine_a, engine_b],
        ) as mock_create:
            await manager.ensure()
            # 换模型：传入新 config 触发切换
            new_cfg = OCRConfig(model="deepseek/ocr-vl", gpu_id="0")
            await manager.ensure(new_cfg)

        assert mock_create.call_count == 2
        engine_a.shutdown.assert_awaited_once()
        assert manager.engine is engine_b
        assert manager.current_model == "deepseek/ocr-vl"

    @pytest.mark.asyncio
    async def test_gpu_change_triggers_switch(self) -> None:
        """gpu_id 变化时也触发切换（即便 model 相同）。"""
        manager, _ = _make_manager(model="deepseek/ocr-2", gpu_id="0")
        engine_a = _make_mock_engine()
        engine_b = _make_mock_engine()

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            side_effect=[engine_a, engine_b],
        ):
            await manager.ensure()
            await manager.ensure(
                OCRConfig(model="deepseek/ocr-2", gpu_id="1"),
            )

        engine_a.shutdown.assert_awaited_once()
        assert manager.engine is engine_b

    @pytest.mark.asyncio
    async def test_doc_unwarping_change_triggers_switch_and_log(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """model/GPU/pipeline 相同但 UVDoc 改变时重建 worker 并记录原因。"""
        config = OCRConfig(
            model="paddle-ocr/ppocr-v4",
            gpu_id="0",
            paddle_pipeline="structure",
            paddle_use_doc_unwarping=False,
        )
        manager = EngineManager(config, asyncio.Lock())
        engine_a = _make_mock_engine()
        engine_b = _make_mock_engine()
        caplog.set_level(logging.INFO, logger=em_mod.__name__)

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            side_effect=[engine_a, engine_b],
        ) as mock_create:
            await manager.ensure()
            await manager.ensure(config.model_copy(update={
                "paddle_use_doc_unwarping": True,
            }))

        assert mock_create.call_count == 2
        engine_a.shutdown.assert_awaited_once()
        assert manager.engine is engine_b
        assert manager.current_config.paddle_use_doc_unwarping is True
        assert "UVDoc False → True" in caplog.text

    @pytest.mark.asyncio
    async def test_vl_doc_unwarping_change_reuses_ready_server(
        self,
    ) -> None:
        """VL 仅 UVDoc false→true：替换 worker，不 stop/start 已就绪 server。"""
        config = OCRConfig(
            model="paddle-ocr/ppocr-v4",
            gpu_id="0",
            paddle_pipeline="vl",
            paddle_use_doc_unwarping=False,
        )
        manager = EngineManager(config, asyncio.Lock())
        engine_a = _make_mock_engine()
        engine_b = _make_mock_engine()
        start_server = AsyncMock(return_value=None)
        stop_server = AsyncMock(return_value=None)

        with (
            patch.object(manager, "_start_ppocr_server", start_server),
            patch.object(manager, "_stop_ppocr_server", stop_server),
            patch(
                "docrestore.ocr.engine_manager.create_engine",
                side_effect=[engine_a, engine_b],
            ) as create_engine_mock,
        ):
            await manager.ensure(config)
            server_proc = _install_ready_ppocr_server_state(manager, config)
            start_server.reset_mock()
            stop_server.reset_mock()

            await manager.ensure(config.model_copy(update={
                "paddle_use_doc_unwarping": True,
            }))

        engine_a.shutdown.assert_awaited_once()
        engine_b.initialize.assert_awaited_once()
        start_server.assert_not_awaited()
        stop_server.assert_not_awaited()
        assert manager.engine is engine_b
        assert manager._ppocr_server_proc is server_proc
        # 首次启动时空 URL 会落地为实际地址；复用的新 worker 必须继承它。
        second_config = create_engine_mock.call_args_list[1].args[1]
        assert isinstance(second_config, OCRConfig)
        assert second_config.paddle_server_url == (
            config.build_default_paddle_server_url()
        )

    @pytest.mark.asyncio
    async def test_vl_doc_unwarping_init_failure_preserves_server_for_retry(
        self,
    ) -> None:
        """UVDoc worker 切换失败只清半成品；server 保留并可供下一次重试。"""
        config = OCRConfig(
            model="paddle-ocr/ppocr-v4",
            gpu_id="0",
            paddle_pipeline="vl",
            paddle_use_doc_unwarping=False,
        )
        target = config.model_copy(update={
            "paddle_use_doc_unwarping": True,
        })
        manager = EngineManager(config, asyncio.Lock())
        engine_a = _make_mock_engine()
        bad_engine = _make_mock_engine()
        bad_engine.initialize = AsyncMock(
            side_effect=RuntimeError("worker init failed"),
        )
        engine_c = _make_mock_engine()
        start_server = AsyncMock(return_value=None)
        stop_server = AsyncMock(return_value=None)

        with (
            patch.object(manager, "_start_ppocr_server", start_server),
            patch.object(manager, "_stop_ppocr_server", stop_server),
            patch(
                "docrestore.ocr.engine_manager.create_engine",
                side_effect=[engine_a, bad_engine, engine_c],
            ),
        ):
            await manager.ensure(config)
            server_proc = _install_ready_ppocr_server_state(manager, config)
            start_server.reset_mock()
            stop_server.reset_mock()

            with pytest.raises(RuntimeError, match="worker init failed"):
                await manager.ensure(target)

            assert manager.engine is None
            assert manager._ppocr_server_proc is server_proc
            start_server.assert_not_awaited()
            stop_server.assert_not_awaited()

            # 失败后的下一次相同请求继续复用同一 server，不做昂贵冷启动。
            await manager.ensure(target)

        engine_a.shutdown.assert_awaited_once()
        bad_engine.shutdown.assert_awaited_once()
        engine_c.initialize.assert_awaited_once()
        start_server.assert_not_awaited()
        stop_server.assert_not_awaited()
        assert manager.engine is engine_c
        assert manager._ppocr_server_proc is server_proc

    @pytest.mark.parametrize(
        "update",
        [
            {"model": "deepseek/ocr-2"},
            {"gpu_id": "1"},
            {"paddle_pipeline": "structure"},
            {"paddle_server_python": "/other/python"},
            {"paddle_server_bootstrap_script": "/other/bootstrap.py"},
            {"paddle_server_port": 8120},
            {"paddle_server_model_name": "PaddleOCR-VL-test"},
            {"paddle_server_model_dir": "/other/model"},
            {"paddle_server_backend_config": "/other/backend.yaml"},
            {"paddle_profile_manifest_digest": "f" * 64},
        ],
    )
    def test_ready_server_not_reused_for_non_uvdoc_change(
        self,
        update: dict[str, object],
    ) -> None:
        """provider/GPU/pipeline/server 参数变化都必须走完整 server 切换。"""
        config = OCRConfig(
            model="paddle-ocr/ppocr-v4",
            gpu_id="0",
            paddle_pipeline="vl",
        )
        manager = EngineManager(config, asyncio.Lock())
        _install_ready_ppocr_server_state(manager, config)
        target = config.model_copy(update={
            "paddle_use_doc_unwarping": True,
            **update,
        })

        assert manager._can_reuse_ppocr_server(target) is False

    @pytest.mark.parametrize(
        "update",
        [
            {"paddle_ocr_timeout": 301},
            {"paddle_pipeline_version": "v1"},
            {"exclude_images": ["input.jpg"]},
            {"crop_boxes": {"input.jpg": (1, 2, 30, 40)}},
        ],
    )
    def test_ready_server_reused_for_worker_only_change(
        self,
        update: dict[str, object],
    ) -> None:
        """worker 侧配置随 UVDoc 改变时不应触发 server 冷启动。"""
        config = OCRConfig(
            model="paddle-ocr/ppocr-v4",
            gpu_id="0",
            paddle_pipeline="vl",
        )
        manager = EngineManager(config, asyncio.Lock())
        _install_ready_ppocr_server_state(manager, config)
        target = config.model_copy(update={
            "paddle_use_doc_unwarping": True,
            **update,
        })

        assert manager._can_reuse_ppocr_server(target) is True

    @pytest.mark.asyncio
    async def test_vl_server_identity_change_restarts_server(
        self,
    ) -> None:
        """VL server 端口变化时关闭旧服务并启动新服务。"""
        config = OCRConfig(
            model="paddle-ocr/ppocr-v4",
            gpu_id="0",
            paddle_pipeline="vl",
        )
        target = config.model_copy(update={
            "paddle_use_doc_unwarping": True,
            "paddle_server_port": 8120,
        })
        manager = EngineManager(config, asyncio.Lock())
        engine_a = _make_mock_engine()
        engine_b = _make_mock_engine()
        start_server = AsyncMock(return_value=None)
        stop_server = AsyncMock(return_value=None)

        with (
            patch.object(manager, "_start_ppocr_server", start_server),
            patch.object(manager, "_stop_ppocr_server", stop_server),
            patch(
                "docrestore.ocr.engine_manager.create_engine",
                side_effect=[engine_a, engine_b],
            ),
        ):
            await manager.ensure(config)
            _install_ready_ppocr_server_state(manager, config)
            start_server.reset_mock()
            stop_server.reset_mock()

            await manager.ensure(target)

        engine_a.shutdown.assert_awaited_once()
        engine_b.initialize.assert_awaited_once()
        stop_server.assert_awaited_once()
        start_server.assert_awaited_once()
        assert manager.engine is engine_b

    @pytest.mark.asyncio
    async def test_init_failure_cleans_up(self) -> None:
        """initialize 抛异常时应清理半成品状态。"""
        manager, _ = _make_manager(model="deepseek/ocr-2")
        bad_engine = _make_mock_engine()
        bad_engine.initialize = AsyncMock(
            side_effect=RuntimeError("init failed"),
        )

        with (
            patch(
                "docrestore.ocr.engine_manager.create_engine",
                return_value=bad_engine,
            ),
            pytest.raises(RuntimeError, match="init failed"),
        ):
            await manager.ensure()

        # 半成品被清理：shutdown 被调用，当前 model 为空
        bad_engine.shutdown.assert_awaited()
        assert manager.engine is None
        assert manager.current_model == ""

    @pytest.mark.asyncio
    async def test_ensure_skips_fast_path_while_switching(self) -> None:
        """切换进行中（switch_lock 持有）即便配置匹配也不走快速路径（#40）。

        否则异配并发会拿到正被 _shutdown_current 拆除的旧引擎（use-after-shutdown）。
        持锁后对匹配配置调 ensure，应落锁阻塞（被 wait_for 超时打断）而非秒回旧引擎。
        """
        manager, _ = _make_manager(model="deepseek/ocr-2")
        mock_engine = _make_mock_engine()
        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=mock_engine,
        ):
            await manager.ensure()  # 稳态：引擎匹配、_current_* 落地
        assert manager.engine is mock_engine

        # 模拟切换进行中：手动持有 switch_lock
        await manager._switch_lock.acquire()
        try:
            assert manager.is_switching is True
            # 配置仍匹配，但 is_switching=True → 不走快速路径 → 落锁阻塞（锁被占）
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(manager.ensure(), timeout=0.1)
        finally:
            manager._switch_lock.release()


class TestShutdown:
    """shutdown() 释放资源"""

    @pytest.mark.asyncio
    async def test_shutdown_calls_engine_shutdown(self) -> None:
        """shutdown() 调用当前引擎的 shutdown。"""
        manager, _ = _make_manager(model="deepseek/ocr-2")
        engine = _make_mock_engine()

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=engine,
        ):
            await manager.ensure()
        await manager.shutdown()

        engine.shutdown.assert_awaited_once()
        assert manager.engine is None

    @pytest.mark.asyncio
    async def test_shutdown_without_engine_is_noop(self) -> None:
        """未启动引擎时 shutdown() 不报错。"""
        manager, _ = _make_manager()
        # 不调用 ensure，直接 shutdown
        await manager.shutdown()
        assert manager.engine is None

    @pytest.mark.asyncio
    async def test_worker_termination_failure_propagates_and_blocks_rebuild(
        self,
    ) -> None:
        """_shutdown_current 不吞稳定错误，旧句柄保留且 ensure 不再 create。"""
        manager, config = _make_manager(model="deepseek/ocr-2")
        engine = _make_mock_engine()
        termination_error = ProcessTerminationError(4242)
        engine.shutdown = AsyncMock(side_effect=termination_error)
        manager._engine = engine  # noqa: SLF001
        manager._current_model = config.model  # noqa: SLF001
        manager._current_gpu = config.gpu_id or "0"  # noqa: SLF001
        manager._current_pipeline = config.paddle_pipeline  # noqa: SLF001
        manager._current_use_doc_unwarping = (  # noqa: SLF001
            config.paddle_use_doc_unwarping
        )

        with (
            patch.object(manager, "_stop_ppocr_server", new=AsyncMock()),
            pytest.raises(ProcessTerminationError) as caught,
        ):
            await manager._shutdown_current()  # noqa: SLF001

        assert caught.value is termination_error
        assert manager.engine is engine

        with (
            patch("docrestore.ocr.engine_manager.create_engine") as create,
            pytest.raises(ProcessTerminationError) as blocked,
        ):
            await manager.ensure(config)

        assert blocked.value.process_id == 4242
        create.assert_not_called()

    @pytest.mark.asyncio
    async def test_cancelled_unknown_engine_is_retained_and_blocks_rebuild(
        self,
    ) -> None:
        """engine.shutdown 抛 CancelledError 时 _stop_ppocr_server 仍被调用。

        回归保护 orphan vLLM EngineCore 问题：
        修复前 _shutdown_current 的 _stop_ppocr_server 不在 finally，
        engine.shutdown 抛 CancelledError 会跳过 ppocr-server 清理。
        """
        manager, _ = _make_manager(model="deepseek/ocr-2")
        engine = _make_mock_engine()
        engine.shutdown = AsyncMock(side_effect=asyncio.CancelledError)

        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=engine,
        ):
            await manager.ensure()

        stop_ppocr_mock = AsyncMock(return_value=None)
        with (
            patch.object(manager, "_stop_ppocr_server", stop_ppocr_mock),
            pytest.raises(asyncio.CancelledError),
        ):
            await manager.shutdown()

        # 即便 engine.shutdown 被取消，独立 server 仍须收口；未知 engine
        # 无法证明资源已释放，因此句柄与不可恢复 latch 都必须保留。
        stop_ppocr_mock.assert_awaited_once()
        assert manager.engine is engine
        assert manager.current_model == ""
        with pytest.raises(ProcessTerminationError) as blocked:
            await manager.ensure()
        assert blocked.value.process_id == 0

    @pytest.mark.asyncio
    async def test_runtime_rejection_shuts_down_and_permanently_blocks_ensure(
        self,
    ) -> None:
        """首次顶层握手拒绝后不得继续复用或重建已初始化 worker。"""
        manager, _ = _make_manager(model="deepseek/ocr-2")
        engine = _make_mock_engine()
        with patch(
            "docrestore.ocr.engine_manager.create_engine",
            return_value=engine,
        ) as create:
            await manager.ensure()
            await manager.reject_runtime("MODEL_VERSION_MISMATCH")
            await manager.reject_runtime("OCR_RUNTIME_UNAVAILABLE")

            with pytest.raises(RuntimeError, match="^MODEL_VERSION_MISMATCH$"):
                await manager.ensure()

        engine.shutdown.assert_awaited_once()
        assert manager.engine is None
        assert create.call_count == 1


class TestExtractStderrMessage:
    """_extract_stderr_message 静态方法五分支"""

    def test_loading_shards_percent(self) -> None:
        msg = EngineManager._extract_stderr_message(
            "Loading safetensors checkpoint shards:  45% ..."
        )
        assert msg is not None
        assert "45%" in msg
        assert "加载模型权重" in msg

    def test_using_cached(self) -> None:
        assert (
            EngineManager._extract_stderr_message(
                "Using cached model from ~/.cache/..."
            )
            == "模型文件已缓存，跳过下载"
        )
        assert (
            EngineManager._extract_stderr_message(
                "file already exist, skip"
            )
            == "模型文件已缓存，跳过下载"
        )

    def test_checking_connectivity(self) -> None:
        assert (
            EngineManager._extract_stderr_message(
                "Checking connectivity to HuggingFace"
            )
            == "检查模型源连通性..."
        )

    def test_engine_core_init(self) -> None:
        assert (
            EngineManager._extract_stderr_message(
                "INFO EngineCore_DP0 pid=12345 init"
            )
            == "vLLM 推理引擎初始化中..."
        )

    def test_no_model_hoster_available(self) -> None:
        assert (
            EngineManager._extract_stderr_message(
                "ERROR: No model hoster is available"
            )
            == "模型源不可用，请检查网络连接"
        )

    def test_unknown_line_returns_none(self) -> None:
        """未匹配模式的日志行返回 None。"""
        assert (
            EngineManager._extract_stderr_message(
                "some random uninteresting log line"
            )
            is None
        )


class TestStartPpocrServer:
    """_start_ppocr_server：无 python 路径时跳过（默认场景）"""

    @pytest.mark.asyncio
    async def test_skip_when_paddle_server_python_empty(self) -> None:
        """paddle_server_python 为空（默认）时不启动子进程。"""
        manager, config = _make_manager(model="paddle-ocr/ppocr-v4")
        # config.paddle_server_python == "" (默认)

        await manager._start_ppocr_server(config, on_progress=None)

        # 无子进程启动，内部属性为 None
        assert manager._ppocr_server_proc is None
        # #96：VL 退本地降级须置位 degraded_reason，供 /ocr/status + 任务 warnings 透出
        assert manager.degraded_reason == "vl_no_server_python"

    @pytest.mark.asyncio
    async def test_skip_when_python_path_not_exists(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """配置了路径但文件不存在时跳过，不报错。"""
        manager, config = _make_manager(model="paddle-ocr/ppocr-v4")
        config.paddle_server_python = "/nonexistent/bin/python"

        async def _run_in_place(
            func: object,
            *args: object,
            **kwargs: object,
        ) -> object:
            assert callable(func)
            return func(*args, **kwargs)

        # 这里只验证不存在路径的降级分支，不验证线程池；内联执行可避免
        # 受限 CI 环境在事件循环退出时等待默认 executor。
        monkeypatch.setattr(asyncio, "to_thread", _run_in_place)

        await manager._start_ppocr_server(config, on_progress=None)

        assert manager._ppocr_server_proc is None
        # #96：路径无效同样置位降级原因（路径变体）
        assert manager.degraded_reason == "vl_server_python_missing"

    @pytest.mark.asyncio
    async def test_stdout_drain_starts_before_wait_ready(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """#38：stdout drain 必须在 _wait_server_ready 之前挂起，防启动期 vLLM 狂打
        日志写满 64KB pipe → server logging 阻塞 → 永不就绪死锁。"""
        manager, config = _make_manager(model="paddle-ocr/ppocr-vl")
        config = config.model_copy(
            update={"paddle_server_python": sys.executable},
        )

        spy = SpySupervisor(
            make_supervised_process(stdout=object(), stderr=object()),
        )
        manager._supervisor = spy

        async def _fake_drain(*_a: object, **_k: object) -> None:
            return None

        async def _run_in_place(
            func: object,
            *args: object,
            **kwargs: object,
        ) -> object:
            assert callable(func)
            return func(*args, **kwargs)

        names_at_wait: dict[str, set[str]] = {}

        async def _fake_wait_ready(*_a: object, **_k: object) -> None:
            # 记录 _wait_server_ready 被调用「那一刻」已挂起的 drain 任务名
            names_at_wait["names"] = {
                t.get_name() for t in manager._ppocr_drain_tasks
            }

        monkeypatch.setattr(asyncio, "to_thread", _run_in_place)
        monkeypatch.setattr(em_mod, "_drain_stream_to_logger", _fake_drain)
        monkeypatch.setattr(
            EngineManager, "_wait_server_ready", _fake_wait_ready,
        )

        await manager._start_ppocr_server(config, on_progress=None)

        # 关键：_wait_server_ready 调用时 stdout drain 已在场（防死锁前提）
        assert "ppocr-server-stdout-drain" in names_at_wait.get("names", set())
        # 收尾：drain 任务已 done（_fake_drain 立即返回），gather 清理无副作用
        await asyncio.gather(
            *manager._ppocr_drain_tasks, return_exceptions=True,
        )


async def _start_models_endpoint(
    model_name: str,
) -> tuple[asyncio.AbstractServer, int]:
    """启动一个最小 OpenAI `/v1/models` loopback 测试端点。"""
    body = json.dumps(
        {
            "object": "list",
            "data": [{"id": model_name, "object": "model"}],
        },
        separators=(",", ":"),
    ).encode("utf-8")

    async def _handle(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Content-Type: application/json\r\n"
            + b"Connection: close\r\n\r\n"
            + body,
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    sockets = server.sockets
    assert sockets
    return server, int(sockets[0].getsockname()[1])


class TestPpocrServerIdentity:
    """production 就绪必须绑定本轮端口与 profile 模型身份。"""

    @pytest.mark.asyncio
    async def test_preoccupied_port_is_rejected_before_spawn(self) -> None:
        server, port = await _start_models_endpoint("expected-model")
        try:
            with pytest.raises(RuntimeError, match="OCR_SERVER_PORT_UNAVAILABLE"):
                EngineManager._require_ppocr_server_port_available(
                    port,
                    production_runtime=True,
                )
        finally:
            server.close()
            await server.wait_closed()

    @pytest.mark.asyncio
    async def test_models_endpoint_accepts_exact_profile_model(self) -> None:
        server, port = await _start_models_endpoint("expected-model")
        try:
            assert await EngineManager._probe_ppocr_server_model(
                port,
                "expected-model",
                request_timeout=1.0,
                production_runtime=True,
            )
        finally:
            server.close()
            await server.wait_closed()

    @pytest.mark.asyncio
    async def test_models_endpoint_rejects_wrong_model(self) -> None:
        server, port = await _start_models_endpoint("other-model")
        try:
            with pytest.raises(
                RuntimeError,
                match="OCR_SERVER_IDENTITY_MISMATCH",
            ):
                await EngineManager._probe_ppocr_server_model(
                    port,
                    "expected-model",
                    request_timeout=1.0,
                    production_runtime=True,
                )
        finally:
            server.close()
            await server.wait_closed()

    @pytest.mark.asyncio
    async def test_slow_trickle_response_cannot_refresh_probe_timeout(
        self,
    ) -> None:
        """每次在旧 read timeout 前送一字节也必须受单次总 deadline 限制。"""
        class SlowReader:
            def __init__(self) -> None:
                self.response = (
                b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"
                b'{"object":"list","data":[{"id":"expected-model"}]}'
                )
                self.offset = 0

            async def read(self, _size: int) -> bytes:
                await asyncio.sleep(0.02)
                if self.offset == len(self.response):
                    return b""
                value = self.response[self.offset : self.offset + 1]
                self.offset += 1
                return value

        class Writer:
            def write(self, _payload: bytes) -> None:
                return None

            async def drain(self) -> None:
                return None

            def close(self) -> None:
                return None

            async def wait_closed(self) -> None:
                return None

        started = asyncio.get_running_loop().time()
        with patch(
            "docrestore.ocr.engine_manager.asyncio.open_connection",
            new=AsyncMock(return_value=(SlowReader(), Writer())),
        ):
            ready = await asyncio.wait_for(
                EngineManager._probe_ppocr_server_model(
                    18119,
                    "expected-model",
                    request_timeout=0.05,
                    production_runtime=True,
                ),
                timeout=0.3,
            )

        assert ready is False
        assert asyncio.get_running_loop().time() - started < 0.2

    @pytest.mark.asyncio
    async def test_wait_rejects_foreign_listener_with_expected_model(self) -> None:
        """受管进程存活与外来正确回显不能拼成同一 server 实例。"""
        raw = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
            start_new_session=True,
        )
        managed = SupervisedProcess(raw=raw, isolate_group=True)
        server, port = await _start_models_endpoint("expected-model")
        try:
            with pytest.raises(
                RuntimeError,
                match="OCR_SERVER_INSTANCE_MISMATCH",
            ):
                await EngineManager._wait_server_ready(
                    port,
                    2,
                    managed,
                    connect_timeout=1.0,
                    poll_interval=0.01,
                    production_runtime=True,
                    expected_model_name="expected-model",
                )
        finally:
            server.close()
            await server.wait_closed()
            raw.terminate()
            await raw.wait()

    @pytest.mark.asyncio
    async def test_wait_accepts_listener_owned_by_managed_group(self) -> None:
        """真实受管进程组持有 listener 且模型匹配时才能完成就绪。"""
        server_script = """
import http.server
import json

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({
            "object": "list",
            "data": [{"id": "expected-model", "object": "model"}],
        }, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass

server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
print(server.server_port, flush=True)
server.serve_forever()
"""
        raw = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            server_script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        assert raw.stdout is not None
        port_line = await asyncio.wait_for(raw.stdout.readline(), timeout=5)
        port = int(port_line)
        managed = SupervisedProcess(raw=raw, isolate_group=True)
        try:
            await EngineManager._wait_server_ready(
                port,
                2,
                managed,
                connect_timeout=1.0,
                poll_interval=0.01,
                production_runtime=True,
                expected_model_name="expected-model",
            )
            assert EngineManager._ppocr_listener_owned_by_process_group(
                port,
                managed,
            )
        finally:
            raw.terminate()
            await raw.wait()


# ─────────────────────────────────────────────────────────────
# ppocr-server 启停编排（进程管理语义本身见 tests/supervisor/）
# ─────────────────────────────────────────────────────────────


async def _start_with_spy(
    spy: SpySupervisor,
    monkeypatch: pytest.MonkeyPatch,
    *,
    production_runtime: bool = False,
) -> EngineManager:
    """用注入的 spy 走一遍 _start_ppocr_server（stub 掉就绪等待与 drain）。"""
    config = OCRConfig(
        model="paddle-ocr/ppocr-vl",
        gpu_id="0",
        paddle_server_python=sys.executable,
        paddle_server_bootstrap_script=__file__,
        paddle_server_model_dir="/release/models/vl-recognition",
        production_runtime=production_runtime,
    )
    manager = EngineManager(config, asyncio.Lock(), spy)

    async def _fake_drain(*_a: object, **_k: object) -> None:
        return None

    async def _fake_wait_ready(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(em_mod, "_drain_stream_to_logger", _fake_drain)
    monkeypatch.setattr(EngineManager, "_wait_server_ready", _fake_wait_ready)

    await manager._start_ppocr_server(config, on_progress=None)  # noqa: SLF001
    await asyncio.gather(
        *manager._ppocr_drain_tasks,  # noqa: SLF001
        return_exceptions=True,
    )
    return manager


class TestPpocrServerSpawnParams:
    """ppocr-server 的 spawn 参数必须表达"独占进程组 + 父死子亡"。"""

    @pytest.mark.asyncio
    async def test_spawn_isolates_group_and_dies_with_parent(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """isolate_group / die_with_parent 均为 True，且只开 stdout+stderr 管道。"""
        spy = SpySupervisor(
            make_supervised_process(stdout=object(), stderr=object()),
        )
        await _start_with_spy(spy, monkeypatch)

        assert len(spy.spawn_calls) == 1
        call = spy.spawn_calls[0]
        assert call["isolate_group"] is True
        assert call["die_with_parent"] is True
        stdio = call["stdio"]
        assert isinstance(stdio, StdioSpec)
        # server 不读 stdin；单行上限用默认（日志行不会超 64KB）
        assert (stdio.stdin, stdio.stdout, stdio.stderr) == (False, True, True)
        assert stdio.buffer_limit is None
        argv = call["argv"]
        assert isinstance(argv, list)
        assert argv[1:3] == ["-m", "paddlex.inference.genai.server"]
        assert argv[argv.index("--model_dir") + 1] == (
            "/release/models/vl-recognition"
        )

    @pytest.mark.asyncio
    async def test_production_spawn_uses_isolated_python(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """cache cwd 中的 paddle/ 目录不得遮蔽已安装 Paddle package。"""
        spy = SpySupervisor(
            make_supervised_process(stdout=object(), stderr=object()),
        )
        await _start_with_spy(
            spy,
            monkeypatch,
            production_runtime=True,
        )

        argv = spy.spawn_calls[0]["argv"]
        assert isinstance(argv, list)
        assert argv[1:4] == [
            "-B",
            "-I",
            __file__,
        ]

    @pytest.mark.asyncio
    async def test_production_server_environment_is_minimal(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """server 不继承 host token、代理、编译器或任意 PATH。"""
        contaminated = {
            "DOCRESTORE_API_TOKEN": "fixture-token",
            "ANTHROPIC_API_KEY": "fixture-provider-key",
            "HTTP_PROXY": "http://user:secret@proxy.invalid",
            "HTTPS_PROXY": "http://user:secret@proxy.invalid",
            "ALL_PROXY": "socks5://user:secret@proxy.invalid",
            "CC": "/fixture/cc",
            "CXX": "/fixture/cxx",
            "PYTHONHOME": "/fixture/python",
            "VIRTUAL_ENV": "/fixture/venv",
            "LD_LIBRARY_PATH": "/fixture/libs",
        }
        for name, value in contaminated.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("PATH", "/fixture/bin")
        monkeypatch.setenv("no_proxy", "internal.customer.invalid")
        monkeypatch.setenv("DOCRESTORE_CONFIG_ROOT", "/runtime/config")
        monkeypatch.setenv("LC_ALL", "C.UTF-8")

        async def run_in_place(
            func: object,
            *args: object,
            **kwargs: object,
        ) -> object:
            assert callable(func)
            return func(*args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", run_in_place)
        monkeypatch.setattr(
            EngineManager,
            "_require_ppocr_server_port_available",
            lambda *_args, **_kwargs: None,
        )
        spy = SpySupervisor(
            make_supervised_process(stdout=object(), stderr=object()),
        )

        await _start_with_spy(spy, monkeypatch, production_runtime=True)

        environment = spy.spawn_calls[0]["env"]
        assert isinstance(environment, dict)
        assert not contaminated.keys() & environment.keys()
        assert environment["PATH"] == "/usr/bin:/bin:/usr/sbin"
        assert environment["NO_PROXY"] == "localhost,127.0.0.1,::1"
        assert environment["no_proxy"] == "localhost,127.0.0.1,::1"
        assert environment["DOCRESTORE_CONFIG_ROOT"] == "/runtime/config"
        assert environment["LC_ALL"] == "C.UTF-8"
        assert environment["CUDA_VISIBLE_DEVICES"] == "0"
        assert environment["HF_HUB_DISABLE_TELEMETRY"] == "1"

    @pytest.mark.asyncio
    async def test_spawn_registers_emergency_cleanup(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """启动后必须登记兜底名单，否则 kill -9 后端会留孤儿独占显存。"""
        spy = SpySupervisor(
            make_supervised_process(stdout=object(), stderr=object()),
        )
        manager = await _start_with_spy(spy, monkeypatch)

        # spawn 后立即登记 leader，ready 后再登记一次以刷新
        # vLLM EngineCore 等孙进程指纹。真实 supervisor 的内存
        # track 幂等，第二次只更新持久化成员。
        assert spy.tracked == [
            manager._ppocr_server_proc,  # noqa: SLF001
            manager._ppocr_server_proc,  # noqa: SLF001
        ]
        # 顺序：先 spawn 再 track（拿到句柄才可能登记）
        assert spy.events.index("track") > spy.events.index("spawn")


class TestStopPpocrOrchestration:
    """_stop_ppocr_server 的编排责任：取消 drain、终止、清空句柄。"""

    @pytest.mark.asyncio
    async def test_cancels_drain_before_terminate(self) -> None:
        """drain 必须先 cancel 再终止进程，否则 drain 可能卡在 readline 间隙。"""
        spy = SpySupervisor()
        manager = EngineManager(
            OCRConfig(model="paddle-ocr/ppocr-vl"), asyncio.Lock(), spy,
        )
        manager._ppocr_server_proc = spy.next_proc  # noqa: SLF001

        cancelled: list[str] = []

        async def _never_ending() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append("drain")
                raise

        drain = asyncio.create_task(_never_ending(), name="drain")
        manager._ppocr_drain_tasks = [drain]  # noqa: SLF001
        await asyncio.sleep(0)  # 让 drain 真正跑起来，cancel 才落在 await 上

        await manager._stop_ppocr_server()  # noqa: SLF001

        assert cancelled == ["drain"]
        assert [proc for proc, _ in spy.terminated] == [spy.next_proc]
        assert manager._ppocr_drain_tasks == []  # noqa: SLF001
        assert manager._ppocr_server_proc is None  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_grace_seconds_from_config(self) -> None:
        """终止宽限期取 paddle_server_shutdown_timeout（不是硬编码）。"""
        spy = SpySupervisor()
        config = OCRConfig(
            model="paddle-ocr/ppocr-vl", paddle_server_shutdown_timeout=17,
        )
        manager = EngineManager(config, asyncio.Lock(), spy)
        manager._ppocr_server_proc = spy.next_proc  # noqa: SLF001

        await manager._stop_ppocr_server()  # noqa: SLF001

        assert [grace for _, grace in spy.terminated] == [17]

    @pytest.mark.asyncio
    async def test_cancelled_unconfirmed_termination_keeps_server_handle(
        self,
    ) -> None:
        """两次终止确认都被取消时保留句柄并锁存，禁止叠加新 server。"""
        spy = SpySupervisor()
        spy.terminate_error = asyncio.CancelledError()
        config = OCRConfig(model="paddle-ocr/ppocr-vl")
        manager = EngineManager(
            config, asyncio.Lock(), spy,
        )
        manager._ppocr_server_proc = spy.next_proc  # noqa: SLF001
        manager._ppocr_server_config = config  # noqa: SLF001

        with pytest.raises(asyncio.CancelledError):
            await manager._stop_ppocr_server()  # noqa: SLF001

        assert len(spy.terminated) == 2
        assert manager._ppocr_server_proc is spy.next_proc  # noqa: SLF001
        assert manager._ppocr_server_config is config  # noqa: SLF001
        with pytest.raises(ProcessTerminationError):
            await manager.ensure()

    @pytest.mark.asyncio
    async def test_cancelled_termination_clears_handle_after_confirmation(
        self,
    ) -> None:
        """首次 terminate 被取消、同句柄二次确认成功后才可清空。"""
        spy = SpySupervisor()
        terminate = AsyncMock(side_effect=[asyncio.CancelledError(), None])
        spy.terminate_tree = terminate  # type: ignore[method-assign]
        manager = EngineManager(
            OCRConfig(model="paddle-ocr/ppocr-vl"), asyncio.Lock(), spy,
        )
        manager._ppocr_server_proc = spy.next_proc  # noqa: SLF001

        with pytest.raises(asyncio.CancelledError):
            await manager._stop_ppocr_server()  # noqa: SLF001

        assert terminate.await_count == 2
        assert manager._ppocr_server_proc is None  # noqa: SLF001
        assert manager._termination_failure_process_id is None  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_noop_without_process(self) -> None:
        """没有托管进程时不该调用 supervisor。"""
        spy = SpySupervisor()
        manager = EngineManager(
            OCRConfig(model="paddle-ocr/ppocr-vl"), asyncio.Lock(), spy,
        )

        await manager._stop_ppocr_server()  # noqa: SLF001

        assert spy.terminated == []

    @pytest.mark.asyncio
    async def test_unconfirmed_server_keeps_handle_and_blocks_spawn(
        self,
    ) -> None:
        """server KILL 未确认时保留句柄/登记，manager 本生命周期禁重建。"""
        spy = SpySupervisor()
        proc = spy.next_proc
        spy.terminate_error = ProcessTerminationError(proc.pid)
        config = OCRConfig(model="paddle-ocr/ppocr-vl")
        manager = EngineManager(config, asyncio.Lock(), spy)
        manager._ppocr_server_proc = proc  # noqa: SLF001
        manager._ppocr_server_config = config  # noqa: SLF001

        with pytest.raises(ProcessTerminationError) as caught:
            await manager._stop_ppocr_server()  # noqa: SLF001

        assert caught.value.process_id == proc.pid
        assert manager._ppocr_server_proc is proc  # noqa: SLF001
        assert manager._ppocr_server_config is config  # noqa: SLF001
        assert spy.untracked == []

        with pytest.raises(ProcessTerminationError):
            await manager._spawn_ppocr_server_process(  # noqa: SLF001
                ["fixture-server"],
                {},
                production_runtime=False,
            )
        assert spy.spawn_calls == []


class TestCleanupStaleServers:
    """cleanup_stale_ppocr_servers：领域规则 + 按进程组去重。"""

    def test_rules_cover_ppocr_body_and_orphan_vllm(self) -> None:
        """生产/开发 server 均命中，EngineCore 仅孤儿命中。"""
        spy = SpySupervisor()

        em_mod.cleanup_stale_ppocr_servers(spy)

        assert len(spy.scan_calls) == 1
        rules = spy.scan_calls[0]
        assert [(r.all_of, r.require_orphan) for r in rules] == [
            (("paddlex.inference.genai.server",), False),
            (("paddleocr", "genai_server"), False),
            (("VLLM::EngineCore",), True),
        ]

    def test_dedups_by_group_token(self) -> None:
        """同一进程组命中多个进程 → 只清理一次该组。"""
        spy = SpySupervisor()
        spy.stale_found = [
            StaleProcess(pid=11, group_token=5000, cmdline="paddlex ..."),
            StaleProcess(pid=12, group_token=5000, cmdline="VLLM::EngineCore"),
            StaleProcess(pid=21, group_token=6000, cmdline="paddlex ..."),
        ]

        cleaned = em_mod.cleanup_stale_ppocr_servers(spy)

        assert cleaned == [5000, 6000]
        assert [s.pid for s in spy.terminated_stale] == [11, 21]

    def test_no_stale_returns_empty(self) -> None:
        """扫描无命中 → 不清理任何进程组。"""
        spy = SpySupervisor()

        assert em_mod.cleanup_stale_ppocr_servers(spy) == []
        assert spy.terminated_stale == []
