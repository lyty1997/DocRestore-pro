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
import logging
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from docrestore.ocr import engine_manager as em_mod
from docrestore.ocr.engine_manager import EngineManager
from docrestore.pipeline.config import OCRConfig
from docrestore.supervisor.base import StaleProcess, StdioSpec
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
    return engine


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
            {"paddle_server_port": 8120},
            {"paddle_server_model_name": "PaddleOCR-VL-test"},
            {"paddle_server_backend_config": "/other/backend.yaml"},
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
    async def test_shutdown_stops_ppocr_even_if_engine_shutdown_cancelled(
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

        # 关键断言：即便 engine.shutdown 抛 CancelledError，
        # ppocr-server 清理也必须被调用（否则孤儿进程）
        stop_ppocr_mock.assert_awaited_once()
        assert manager.engine is None
        assert manager.current_model == ""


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
        *manager._ppocr_drain_tasks, return_exceptions=True,  # noqa: SLF001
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
        assert argv[1:4] == ["-m", "paddleocr", "genai_server"]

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
        assert argv[1:5] == ["-I", "-m", "paddleocr", "genai_server"]

    @pytest.mark.asyncio
    async def test_spawn_registers_emergency_cleanup(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """启动后必须登记兜底名单，否则 kill -9 后端会留孤儿独占显存。"""
        spy = SpySupervisor(
            make_supervised_process(stdout=object(), stderr=object()),
        )
        manager = await _start_with_spy(spy, monkeypatch)

        assert spy.tracked == [manager._ppocr_server_proc]  # noqa: SLF001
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
    async def test_handles_cleared_even_when_terminate_cancelled(self) -> None:
        """终止被取消时异常照常上抛，但句柄必须清空（否则下次拿到死进程句柄）。"""
        spy = SpySupervisor()
        spy.terminate_error = asyncio.CancelledError()
        manager = EngineManager(
            OCRConfig(model="paddle-ocr/ppocr-vl"), asyncio.Lock(), spy,
        )
        manager._ppocr_server_proc = spy.next_proc  # noqa: SLF001

        with pytest.raises(asyncio.CancelledError):
            await manager._stop_ppocr_server()  # noqa: SLF001

        assert manager._ppocr_server_proc is None  # noqa: SLF001
        assert manager._ppocr_server_config is None  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_noop_without_process(self) -> None:
        """没有托管进程时不该调用 supervisor。"""
        spy = SpySupervisor()
        manager = EngineManager(
            OCRConfig(model="paddle-ocr/ppocr-vl"), asyncio.Lock(), spy,
        )

        await manager._stop_ppocr_server()  # noqa: SLF001

        assert spy.terminated == []


class TestCleanupStaleServers:
    """cleanup_stale_ppocr_servers：领域规则 + 按进程组去重。"""

    def test_rules_cover_ppocr_body_and_orphan_vllm(self) -> None:
        """两条规则：ppocr 本体无条件命中，vLLM EngineCore 仅孤儿才算残留。"""
        spy = SpySupervisor()

        em_mod.cleanup_stale_ppocr_servers(spy)

        assert len(spy.scan_calls) == 1
        rules = spy.scan_calls[0]
        assert [(r.all_of, r.require_orphan) for r in rules] == [
            (("paddleocr", "genai_server"), False),
            (("VLLM::EngineCore",), True),
        ]

    def test_dedups_by_group_token(self) -> None:
        """同一进程组命中多个进程 → 只清理一次该组。"""
        spy = SpySupervisor()
        spy.stale_found = [
            StaleProcess(pid=11, group_token=5000, cmdline="paddleocr ..."),
            StaleProcess(pid=12, group_token=5000, cmdline="VLLM::EngineCore"),
            StaleProcess(pid=21, group_token=6000, cmdline="paddleocr ..."),
        ]

        cleaned = em_mod.cleanup_stale_ppocr_servers(spy)

        assert cleaned == [5000, 6000]
        assert [s.pid for s in spy.terminated_stale] == [11, 21]

    def test_no_stale_returns_empty(self) -> None:
        """扫描无命中 → 不清理任何进程组。"""
        spy = SpySupervisor()

        assert em_mod.cleanup_stale_ppocr_servers(spy) == []
        assert spy.terminated_stale == []
