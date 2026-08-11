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

"""OCR 引擎生命周期管理器

按需切换引擎（PaddleOCR ↔ DeepSeek-OCR-2），自动管理 ppocr-server 进程。
同一时刻只有一个引擎在 GPU 上，切换时释放旧引擎资源。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Callable

from docrestore.ocr.base import OCREngine, _drain_stream_to_logger
from docrestore.ocr.gpu_detect import list_gpus, pick_best_gpu
from docrestore.ocr.router import _parse_model, create_engine
from docrestore.pipeline.config import OCRConfig
from docrestore.privacy.sanitization import (
    opaque_text_metadata,
    stable_failure_summary,
)
from docrestore.supervisor.base import (
    ProcessSupervisor,
    StaleProcess,
    StaleScanRule,
    StdioSpec,
    SupervisedProcess,
)
from docrestore.supervisor.posix import default_supervisor

logger = logging.getLogger(__name__)

# 进度回调：message → 前端展示
ProgressFn = Callable[[str], None]


# ─────────────────────────────────────────────────────────────
# 残留 ppocr-server 清理（四层兜底的 D 层：启动扫描）
# ─────────────────────────────────────────────────────────────
# 进程组隔离、PDEATHSIG、atexit / SIGHUP 兜底已整体收进
# ``docrestore.supervisor``（#11），本模块只保留"哪些 cmdline 算 ppocr 残留"
# 这条领域知识 —— 它依赖 paddleocr / vLLM 的进程形态，不属于平台抽象。

# ppocr-server 本体：cmdline 同时含 paddleocr 与 genai_server。
# 孤儿 EngineCore：vLLM fork 后重写 cmdline，父进程 ppocr-server 被 PDEATHSIG
# 杀掉后它被 init 接管，独占 GPU 显存却不含 paddleocr 关键字，需单独识别；
# 必须 require_orphan，否则会误杀别家活着的 vLLM。
PPOCR_STALE_RULES: tuple[StaleScanRule, ...] = (
    StaleScanRule(all_of=("paddleocr", "genai_server")),
    StaleScanRule(all_of=("VLLM::EngineCore",), require_orphan=True),
)


def cleanup_stale_ppocr_servers(
    supervisor: ProcessSupervisor | None = None,
) -> list[int]:
    """启动时扫描并清理残留的 paddleocr genai_server 进程组。

    命中的进程按进程组去重后逐组清理（同一组内可能同时命中 server 本体与它的
    孙进程），返回被清理的 pgid 列表。
    """
    sup = default_supervisor() if supervisor is None else supervisor

    stale_by_group: dict[int, StaleProcess] = {}
    for stale in sup.scan_stale(PPOCR_STALE_RULES):
        stale_by_group.setdefault(stale.group_token, stale)

    cleaned: list[int] = []
    for pgid, stale in stale_by_group.items():
        logger.warning(
            "发现残留的 paddleocr genai_server 进程组 pgid=%d，清理中...",
            pgid,
        )
        sup.terminate_stale(stale)
        cleaned.append(pgid)

    return cleaned


def _lookup_gpu_name(
    index: str,
    *,
    production_runtime: bool = False,
) -> str:
    """按物理索引从探测缓存里查 GPU 型号；找不到返回空串。"""
    try:
        for g in list_gpus():
            if g.index == index:
                return g.name
    except Exception as exc:  # noqa: BLE001 — 探测失败不影响主流程
        if production_runtime:
            logger.debug(
                "查询 GPU 型号失败: %s",
                stable_failure_summary("OCR_GPU_LOOKUP_FAILED", exc),
            )
        else:
            logger.debug("查询 GPU 型号失败", exc_info=True)
    return ""


class EngineManager:
    """OCR 引擎生命周期管理器 — 按需切换，自动管理 ppocr-server"""

    def __init__(
        self,
        default_config: OCRConfig,
        gpu_lock: asyncio.Lock,
        supervisor: ProcessSupervisor | None = None,
    ) -> None:
        self._default_config = default_config
        self._gpu_lock = gpu_lock
        # 进程管理经 supervisor（#11）：默认取进程级单例，测试可注入隔离实例。
        self._supervisor = (
            default_supervisor() if supervisor is None else supervisor
        )
        self._engine: OCREngine | None = None
        self._current_model: str = ""
        self._current_gpu: str = ""
        self._current_gpu_name: str = ""
        self._current_config: OCRConfig | None = None
        # paddle_pipeline 也是匹配维度：vl ↔ basic 切换需重启 worker
        # （vl 需要 ppocr-server / basic 直接本地推理，行为完全不同；且
        # basic 输出 text_lines 给 AGE-8 代码模式，vl 不输出）
        self._current_pipeline: str = ""
        # 首遍 UVDoc 策略改变时必须重建 worker，不能复用旧 predict 默认值。
        self._current_use_doc_unwarping: bool | None = None
        # #96：请求 VL 但退回本地推理时的降级原因码（空=未降级）。透到
        # /ocr/status + 任务 warnings，让"我请求 VL 却悄悄跑本地"对用户可见。
        self._degraded_reason: str = ""
        self._ppocr_server_proc: SupervisedProcess | None = None
        # 已就绪托管 server 的配置快照。保存实际 GPU/URL，供后续按进程启动
        # 身份判定复用，并把原 server URL 传给重建后的 PaddleOCR-VL worker。
        self._ppocr_server_config: OCRConfig | None = None
        # ppocr-server 的 stdout/stderr drain task（防 pipe buffer 写满）
        self._ppocr_drain_tasks: list[asyncio.Task[None]] = []
        self._switch_lock = asyncio.Lock()

    @property
    def current_model(self) -> str:
        """当前活跃的引擎模型标识符。"""
        return self._current_model

    @property
    def current_gpu(self) -> str:
        """当前活跃的 GPU ID。"""
        return self._current_gpu

    @property
    def current_gpu_name(self) -> str:
        """当前 GPU 的型号字符串（如 "NVIDIA RTX 4070 SUPER"），未就绪时返回空串。"""
        return self._current_gpu_name

    @property
    def current_config(self) -> OCRConfig:
        """当前生效 OCR 配置；引擎未初始化时返回启动默认配置。"""
        return self._current_config or self._default_config

    @property
    def _production_runtime(self) -> bool:
        """是否启用 production OCR 诊断边界。"""
        return self._default_config.production_runtime

    def _log_value(self, value: object) -> str:
        """production 对路径/第三方文本只输出不可逆摘要。"""
        text = str(value)
        return opaque_text_metadata(text) if self._production_runtime else text

    @property
    def default_config(self) -> OCRConfig:
        """服务端任务默认 OCR 配置，不受上一笔任务的临时覆盖影响。"""
        return self._default_config

    @property
    def is_ready(self) -> bool:
        """当前引擎是否已初始化就绪。"""
        return self._engine is not None and self._engine.is_ready

    @property
    def is_switching(self) -> bool:
        """是否正在切换引擎（switch_lock 被持有）。"""
        return self._switch_lock.locked()

    @property
    def degraded_reason(self) -> str:
        """当前引擎降级原因码（#96，空=未降级）。

        目前仅"请求 VL 但退回本地推理"会置位（``vl_no_server_python`` /
        ``vl_server_python_missing``），供 /ocr/status 与任务 warnings 透出。
        """
        return self._degraded_reason

    @property
    def engine(self) -> OCREngine | None:
        """当前引擎实例（可能为 None）。"""
        return self._engine

    @property
    def runtime_versions(self) -> dict[str, str]:
        """当前 worker 握手报告的真实运行时版本，不返回配置推测值。"""
        if self._engine is None:
            return {}
        raw = getattr(self._engine, "runtime_versions", None)
        if not isinstance(raw, dict):
            return {}
        return {
            key: value
            for key, value in raw.items()
            if isinstance(key, str) and isinstance(value, str)
        }

    async def ensure(
        self,
        ocr: OCRConfig | None = None,
        on_progress: ProgressFn | None = None,
    ) -> OCREngine:
        """确保引擎匹配请求的模型，必要时切换。

        切换时序：
        1. switch_lock 防止并发切换
        2. gpu_lock 等待当前 OCR 操作完成
        3. shutdown 旧引擎；server 进程身份不变时保留 ppocr-server
        4. 创建新配置 + 按需复用或启动 ppocr-server
        5. 创建 + initialize 新引擎
        """
        config = ocr or self._default_config
        # gpu_id=None 表示 "自动"：此处落地为具体物理索引，后续 _is_matched /
        # _start_ppocr_server / env 组装全部基于字符串，避免再判 None。
        # 用 model_copy 而非原地修改，防止污染调用方传入的 config。
        if config.resolved_ocr_acceleration_profile == "cpu":
            target_gpu = "cpu"
        elif config.gpu_id is None:
            resolved_gpu = pick_best_gpu() or "0"
            config = config.model_copy(update={"gpu_id": resolved_gpu})
            target_gpu = resolved_gpu
            logger.info("gpu_id 未指定，自动选择 GPU %s", resolved_gpu)
        else:
            target_gpu = config.gpu_id
        target_model = config.model
        target_pipeline = config.paddle_pipeline
        target_use_doc_unwarping = config.paddle_use_doc_unwarping
        logger.debug(
            "ensure() model=%s, gpu=%s, pipeline=%s, UVDoc=%s "
            "(override=%s)",
            target_model, target_gpu, target_pipeline,
            target_use_doc_unwarping, ocr is not None,
        )

        def _progress(msg: str) -> None:
            if on_progress is not None:
                on_progress(msg)

        # 快速路径：引擎已匹配且当前无切换进行中。加 is_switching 守卫堵 TOCTOU
        # （#40）：切换中 _current_* 仍指旧值，异配并发请求若走快速路径会拿到正被
        # _shutdown_current 拆除的旧引擎；切换中一律落 _switch_lock 双检兜底。
        if not self.is_switching and self._is_matched(
            target_model, target_gpu, target_pipeline,
            target_use_doc_unwarping,
        ):
            return self._engine  # type: ignore[return-value]

        async with self._switch_lock:
            # 双重检查（另一个协程可能刚完成切换）
            if self._is_matched(
                target_model, target_gpu, target_pipeline,
                target_use_doc_unwarping,
            ):
                return self._engine  # type: ignore[return-value]

            self._log_switch_reason(
                target_model, target_gpu, target_pipeline,
                target_use_doc_unwarping,
            )

            # 获取 gpu_lock，等待当前 OCR 操作完成后再切换
            async with self._gpu_lock:
                reuse_ppocr_server = self._can_reuse_ppocr_server(config)
                config = self._config_for_reused_ppocr_server(
                    config,
                    reuse_ppocr_server=reuse_ppocr_server,
                )
                try:
                    if self._current_model:
                        _progress("正在释放旧引擎资源...")
                    await self._shutdown_current(
                        preserve_ppocr_server=reuse_ppocr_server,
                    )

                    await self._prepare_ppocr_server(
                        config,
                        _progress,
                        reuse_ppocr_server=reuse_ppocr_server,
                    )

                    # 创建并初始化引擎（Protocol 统一支持 on_progress）
                    _progress("正在初始化 OCR 引擎...")
                    engine = create_engine(
                        target_model, config, self._supervisor,
                    )
                    self._engine = engine
                    await engine.initialize(on_progress=on_progress)
                    self._current_model = target_model
                    self._current_gpu = target_gpu
                    self._current_gpu_name = _lookup_gpu_name(
                        target_gpu,
                        production_runtime=config.production_runtime,
                    )
                    self._current_pipeline = target_pipeline
                    self._current_use_doc_unwarping = (
                        target_use_doc_unwarping
                    )
                    self._current_config = config
                except BaseException:
                    # 任何异常（含 CancelledError）都清理半成品状态
                    logger.info("引擎切换失败，清理资源...")
                    await self._shutdown_current(
                        preserve_ppocr_server=reuse_ppocr_server,
                    )
                    raise

            _progress("OCR 引擎就绪")
            logger.info(
                "OCR 引擎切换完成: %s (pipeline=%s, UVDoc=%s)",
                target_model, target_pipeline, target_use_doc_unwarping,
            )
            return self._engine

    async def shutdown(self) -> None:
        """应用关闭时调用：释放引擎 + ppocr-server。"""
        async with self._switch_lock:
            await self._shutdown_current()
        logger.info("EngineManager 已关闭")

    def _is_matched(
        self,
        target_model: str,
        target_gpu: str,
        target_pipeline: str,
        target_use_doc_unwarping: bool,
    ) -> bool:
        """当前引擎的 model + gpu + pipeline + UVDoc 是否匹配目标。

        ``paddle_pipeline`` 是关键维度：vl 需要 ppocr-server 推理输出
        ``raw_text``；basic 纯本地推理输出 ``text_lines`` 给 AGE-8 代码
        模式。两者行为完全不同，不能共享 worker。
        """
        return (
            self._engine is not None
            and self._current_model == target_model
            and self._current_gpu == target_gpu
            and self._current_pipeline == target_pipeline
            and self._current_use_doc_unwarping
            == target_use_doc_unwarping
        )

    def _log_switch_reason(
        self,
        target_model: str,
        target_gpu: str,
        target_pipeline: str,
        target_use_doc_unwarping: bool,
    ) -> None:
        """记录引擎切换原因（模型 / GPU / pipeline / UVDoc 变化）。"""
        parts: list[str] = []
        if self._current_model != target_model:
            parts.append(
                f"模型 {self._current_model or '(无)'} → {target_model}"
            )
        if self._current_gpu != target_gpu:
            parts.append(
                f"GPU {self._current_gpu or '(无)'} → {target_gpu}"
            )
        if self._current_pipeline != target_pipeline:
            parts.append(
                f"pipeline {self._current_pipeline or '(无)'} → {target_pipeline}"
            )
        if self._current_use_doc_unwarping != target_use_doc_unwarping:
            before = (
                "(无)" if self._current_use_doc_unwarping is None
                else str(self._current_use_doc_unwarping)
            )
            parts.append(
                f"UVDoc {before} → {target_use_doc_unwarping}"
            )
        logger.info("切换 OCR 引擎: %s", ", ".join(parts))

    @staticmethod
    def _resolve_ppocr_server_gpu(config: OCRConfig) -> str:
        """按 ppocr-server 启动规则把 GPU 配置落地为物理索引。"""
        return config.gpu_id or pick_best_gpu() or "0"

    @classmethod
    def _ppocr_server_process_identity(
        cls,
        config: OCRConfig,
    ) -> tuple[str, str, int, str, str]:
        """返回真正影响 ppocr-server argv/env 的配置签名。"""
        return (
            cls._resolve_ppocr_server_gpu(config),
            config.paddle_server_python,
            config.paddle_server_port,
            config.paddle_server_model_name,
            config.paddle_server_backend_config,
        )

    def _can_reuse_ppocr_server(self, target_config: OCRConfig) -> bool:
        """进程身份不变时，判断已就绪托管 server 能否跨 worker 复用。"""
        proc = self._ppocr_server_proc
        server_config = self._ppocr_server_config
        if (
            proc is None
            or proc.returncode is not None
            or server_config is None
        ):
            return False
        provider, _ = _parse_model(target_config.model)
        if provider != "paddle-ocr" or target_config.paddle_pipeline != "vl":
            return False

        return self._ppocr_server_process_identity(
            server_config,
        ) == self._ppocr_server_process_identity(target_config)

    def _config_for_reused_ppocr_server(
        self,
        config: OCRConfig,
        *,
        reuse_ppocr_server: bool,
    ) -> OCRConfig:
        """复用 server 时把首次启动落地的实际 URL 传给新 worker。"""
        server_config = self._ppocr_server_config
        if (
            not reuse_ppocr_server
            or config.paddle_server_url
            or server_config is None
        ):
            return config
        return config.model_copy(update={
            "paddle_server_url": server_config.paddle_server_url,
        })

    async def _prepare_ppocr_server(
        self,
        config: OCRConfig,
        on_progress: ProgressFn,
        *,
        reuse_ppocr_server: bool,
    ) -> None:
        """为 Paddle VL 准备 server；其它 provider/pipeline 直接跳过。"""
        provider, _ = _parse_model(config.model)
        if provider != "paddle-ocr" or config.paddle_pipeline != "vl":
            return
        if reuse_ppocr_server:
            on_progress("复用已就绪 OCR 推理服务...")
            logger.info("ppocr-server 进程配置未变化，复用已就绪服务")
            return
        on_progress("正在启动 OCR 推理服务...")
        await self._start_ppocr_server(config, on_progress)

    async def _shutdown_current(
        self,
        *,
        preserve_ppocr_server: bool = False,
    ) -> None:
        """关闭当前引擎；按切换类型决定是否同时关闭 ppocr-server。

        try/finally 保证 _stop_ppocr_server 无论 engine.shutdown 成功/失败/
        被 cancel 都会被调用；唯一例外是 VL worker 切换且 server 进程身份
        未变化，此时保留独立 server，避免重复冷启动。
        """
        try:
            if self._engine is not None:
                try:
                    await self._engine.shutdown()
                except Exception as exc:
                    if self._production_runtime:
                        logger.warning(
                            "引擎 shutdown 异常: %s",
                            stable_failure_summary(
                                "OCR_ENGINE_SHUTDOWN_FAILED", exc,
                            ),
                        )
                    else:
                        logger.warning("引擎 shutdown 异常", exc_info=True)
                finally:
                    self._engine = None
        finally:
            try:
                if not preserve_ppocr_server:
                    try:
                        await self._stop_ppocr_server()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if not self._production_runtime:
                            raise
                        message = stable_failure_summary(
                            "OCR_SERVER_SHUTDOWN_FAILED", exc,
                        )
                        raise RuntimeError(message) from None
            finally:
                self._current_model = ""
                self._current_gpu = ""
                self._current_gpu_name = ""
                self._current_config = None
                self._current_pipeline = ""
                self._current_use_doc_unwarping = None
                if not preserve_ppocr_server:
                    self._degraded_reason = ""  # 切换/关停清降级（#96）

    async def _spawn_ppocr_server_process(
        self,
        argv: list[str],
        env: dict[str, str],
        *,
        production_runtime: bool,
    ) -> SupervisedProcess:
        """启动 server；production 把底层 spawn 异常收口为稳定摘要。"""
        try:
            return await self._supervisor.spawn(
                argv,
                env=env,
                stdio=StdioSpec(stdout=True, stderr=True),
                # 独占进程组：vLLM EngineCore 是它 fork 的子进程，整组一起终止
                isolate_group=True,
                # 后端被 kill -9 时由内核代杀，避免 server 独占 GPU 显存成孤儿
                die_with_parent=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not production_runtime:
                raise
            message = stable_failure_summary("OCR_SERVER_START_FAILED", exc)
            raise RuntimeError(message) from None

    async def _start_ppocr_server(
        self,
        config: OCRConfig,
        on_progress: ProgressFn | None = None,
    ) -> None:
        """自动启动 ppocr genai_server 子进程。"""
        # 每次实际尝试从干净状态重新评估降级（#96）：成功路径保持空，
        # 两个 fallback 分支置位，让 degraded_reason 反映"最近一次 VL 尝试"。
        self._degraded_reason = ""
        python_path = config.paddle_server_python
        if not python_path:
            logger.warning(
                "请求了 PaddleOCR-VL 但未配置 paddle_server_python：无法启动 "
                "ppocr-server，将退回 worker 内本地推理，可能无 VL raw_text、"
                "OCR 结果与请求的 VL 模式不符。如需 VL 请配置 "
                "paddle_server_python。"
            )
            self._degraded_reason = "vl_no_server_python"
            return

        python_exists = await asyncio.to_thread(
            lambda: os.path.exists(python_path)
        )
        if not python_exists:
            logger.warning(
                "请求了 PaddleOCR-VL 但 paddle_server_python 路径不存在: %s；"
                "无法启动 ppocr-server，将退回 worker 内本地推理，OCR 结果与请求"
                "的 VL 模式不符。请检查该路径配置。",
                self._log_value(python_path),
            )
            self._degraded_reason = "vl_server_python_missing"
            return

        port = config.paddle_server_port
        # config.gpu_id 通常由 ensure() 入口落地；直接调用时兜底自动探测
        gpu_id = self._resolve_ppocr_server_gpu(config)
        model_name = config.paddle_server_model_name
        backend_config_path = config.paddle_server_backend_config

        logger.info(
            "启动 ppocr-server: port=%d, gpu=%s, model=%s%s",
            port, gpu_id, model_name,
            f", backend_config={self._log_value(backend_config_path)}"
            if backend_config_path else "",
        )

        env = {**os.environ}
        env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        env["CUDA_VISIBLE_DEVICES"] = gpu_id

        argv: list[str] = [
            python_path,
            *(["-I"] if config.production_runtime else []),
            "-m", "paddleocr", "genai_server",
            "--model_name", model_name,
            "--backend", "vllm",
            "--port", str(port),
        ]
        # 可选 backend_config YAML：内容由 paddlex 解析为 vLLM CLI 参数
        if backend_config_path:
            argv.extend(["--backend_config", backend_config_path])

        self._ppocr_server_proc = await self._spawn_ppocr_server_process(
            argv,
            env,
            production_runtime=config.production_runtime,
        )
        # 登记进程级兜底（atexit / SIGHUP），关停路径由 terminate_tree 自动摘除。
        self._supervisor.track_for_emergency_cleanup(self._ppocr_server_proc)

        # stdout drain 必须在 _wait_server_ready 之前挂起（#38）：启动期 vLLM /
        # 模型加载向 stdout 狂打日志，无人消费则 64KB pipe buffer 写满 → server
        # 内 logging 阻塞在 pipe_write → 永不就绪、worker OCR 300s 超时循环。
        # stderr 留到 ready 之后挂——_wait_server_ready 期间由
        # _collect_stderr_progress 独占读 stderr 提取启动进度，不能并发再起 reader。
        if self._ppocr_server_proc.stdout is not None:
            self._ppocr_drain_tasks.append(
                asyncio.create_task(
                    _drain_stream_to_logger(
                        self._ppocr_server_proc.stdout,
                        "[ppocr-server stdout]",
                        opaque_content=config.production_runtime,
                    ),
                    name="ppocr-server-stdout-drain",
                ),
            )

        # 等待 server 就绪，超时/异常/取消时清理进程
        timeout = config.paddle_server_startup_timeout
        try:
            await self._wait_server_ready(
                port,
                timeout,
                self._ppocr_server_proc,
                on_progress,
                connect_timeout=config.paddle_server_connect_timeout,
                poll_interval=config.paddle_server_poll_interval,
                production_runtime=config.production_runtime,
            )
        except (TimeoutError, RuntimeError):
            await self._stop_ppocr_server()
            raise
        except asyncio.CancelledError:
            logger.info("ppocr-server 启动被取消，正在清理...")
            await self._stop_ppocr_server()
            raise

        # 自动配置 paddle_server_url（如果尚未设置）
        if not config.paddle_server_url:
            config.paddle_server_url = (
                config.build_default_paddle_server_url()
            )
            logger.info(
                "自动配置 paddle_server_url: %s",
                config.paddle_server_url,
            )

        logger.info("ppocr-server 已就绪 (port=%d)", port)

        # stderr drain 在 ready 之后挂起：_wait_server_ready 期间由
        # _collect_stderr_progress 独占读 stderr 提取启动进度，此时已结束、不冲突。
        # stdout drain 已在 _wait_server_ready 之前挂起（见上，#38）。
        proc = self._ppocr_server_proc
        if proc.stderr is not None:
            self._ppocr_drain_tasks.append(
                asyncio.create_task(
                    _drain_stream_to_logger(
                        proc.stderr, "[ppocr-server stderr]",
                        opaque_content=config.production_runtime,
                    ),
                    name="ppocr-server-stderr-drain",
                ),
            )
        self._ppocr_server_config = config.model_copy(
            update={"gpu_id": gpu_id},
            deep=True,
        )

    async def _stop_ppocr_server(self) -> None:
        """关闭 ppocr-server 整个进程组（含 vLLM EngineCore 子进程）。

        vLLM 会 fork 出 EngineCore_DP0 等子进程占用 GPU 显存，仅 kill 主进程会
        留下孤儿导致后续 CUDA OOM；spawn 时的 ``isolate_group=True`` 让
        ``terminate_tree`` 能整树带走（SIGTERM → grace → SIGKILL，取消路径也
        强杀兜底后再重抛，并在杀完后才摘兜底名单——#26 不变式由 supervisor 保证）。
        """
        if self._ppocr_server_proc is None:
            self._ppocr_server_config = None
            return

        proc = self._ppocr_server_proc
        logger.info("关闭 ppocr-server 进程组 (pid=%s)...", proc.pid)

        try:
            # 进程杀掉 → stdout/stderr EOF → drain 自然退出。这里先 cancel
            # 再 gather 是兜底，避免 drain 卡在 readline 间隙无法退出。
            for task in self._ppocr_drain_tasks:
                task.cancel()
            if self._ppocr_drain_tasks:
                await asyncio.gather(
                    *self._ppocr_drain_tasks, return_exceptions=True,
                )
            await self._supervisor.terminate_tree(
                proc,
                grace_seconds=(
                    self._default_config.paddle_server_shutdown_timeout
                ),
            )
        finally:
            # drain tasks / proc 句柄无论正常 / 取消 / 异常都要清空，否则下次
            # 启动会拿到已死进程的句柄。
            self._ppocr_drain_tasks = []
            self._ppocr_server_proc = None
            self._ppocr_server_config = None

        logger.info("ppocr-server 进程组已关闭")

    @staticmethod
    def _extract_stderr_message(line: str) -> str | None:
        """从 ppocr-server stderr 行中提取用户可读的进度信息。

        返回 None 表示该行不值得展示给用户。
        """
        # 模型权重加载进度：Loading safetensors checkpoint shards:  50% ...
        m = re.search(r"Loading.*shards:\s+(\d+%)", line)
        if m:
            return f"加载模型权重... {m.group(1)}"

        # 使用缓存模型
        if "Using cached" in line or "already exist" in line:
            return "模型文件已缓存，跳过下载"

        # 网络检查
        if "Checking connectivity" in line:
            return "检查模型源连通性..."

        # vLLM 引擎初始化相关
        if "EngineCore" in line and "pid=" in line:
            return "vLLM 推理引擎初始化中..."

        # 网络不可用（模型未本地缓存时可能出现）
        if "No model hoster is available" in line:
            return "模型源不可用，请检查网络连接"

        return None

    @staticmethod
    async def _read_stderr_lines(
        proc: SupervisedProcess,
    ) -> list[str]:
        """非阻塞读取 stderr 中当前可用的所有行。"""
        lines: list[str] = []
        if proc.stderr is None:
            return lines
        while True:
            try:
                raw = await asyncio.wait_for(
                    proc.stderr.readline(), timeout=0.1,
                )
            except (TimeoutError, OSError, asyncio.IncompleteReadError):
                break
            if not raw:
                break
            lines.append(raw.decode("utf-8", errors="replace").rstrip())
        return lines

    @staticmethod
    async def _collect_stderr_progress(
        proc: SupervisedProcess,
        stderr_buf: list[str],
        on_progress: ProgressFn | None,
        *,
        production_runtime: bool = False,
    ) -> None:
        """读取 stderr 新行，提取进度；production 缓冲不保留原文。"""
        new_lines = await EngineManager._read_stderr_lines(proc)
        stderr_buf.extend(
            opaque_text_metadata(line) if production_runtime else line
            for line in new_lines
        )
        if on_progress is None:
            return
        for line in new_lines:
            msg = EngineManager._extract_stderr_message(line)
            if msg is not None:
                on_progress(msg)

    @staticmethod
    def _check_process_alive(
        proc: SupervisedProcess,
        stderr_buf: list[str],
        *,
        production_runtime: bool = False,
    ) -> None:
        """检查子进程是否仍在运行，已退出则抛出 RuntimeError。"""
        if proc.returncode is None:
            return
        detail = f"exit_code={proc.returncode}; stderr={'|'.join(stderr_buf[-20:])}"
        if production_runtime:
            msg = stable_failure_summary("OCR_SERVER_EXITED", detail)
        else:
            msg = f"ppocr-server 进程已退出（exit code {proc.returncode}）"
            if stderr_buf:
                msg += "\nstderr:\n" + "\n".join(stderr_buf[-20:])
        logger.error(msg)
        raise RuntimeError(msg)

    @staticmethod
    async def _wait_server_ready(
        port: int,
        startup_timeout: int,
        proc: SupervisedProcess,
        on_progress: ProgressFn | None = None,
        *,
        connect_timeout: float = 2.0,
        poll_interval: float = 2.0,
        production_runtime: bool = False,
    ) -> None:
        """轮询 TCP 端口直到 ppocr-server 就绪。

        同时监控子进程状态和 stderr 输出：
        - 进程退出 → 立即报错
        - stderr 中的关键信息 → 通过 on_progress 推送给前端
        """
        stderr_buf: list[str] = []
        deadline = asyncio.get_event_loop().time() + startup_timeout
        attempt = 0

        while asyncio.get_event_loop().time() < deadline:
            await EngineManager._collect_stderr_progress(
                proc,
                stderr_buf,
                on_progress,
                production_runtime=production_runtime,
            )
            EngineManager._check_process_alive(
                proc,
                stderr_buf,
                production_runtime=production_runtime,
            )

            attempt += 1
            try:
                _, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", port),
                    timeout=connect_timeout,
                )
                writer.close()
                await writer.wait_closed()
                logger.info(
                    "ppocr-server 端口 %d 可达（第 %d 次尝试）",
                    port, attempt,
                )
                return
            except (OSError, TimeoutError):
                if attempt % 5 == 0:
                    elapsed = startup_timeout - (
                        deadline - asyncio.get_event_loop().time()
                    )
                    if on_progress is not None:
                        on_progress(
                            f"等待推理服务就绪... ({int(elapsed)}s)"
                        )
                    logger.info(
                        "等待 ppocr-server 就绪... (第 %d 次尝试)",
                        attempt,
                    )
                await asyncio.sleep(poll_interval)

        # 超时
        detail = (
            f"timeout={startup_timeout}; port={port}; "
            f"stderr={'|'.join(stderr_buf[-20:])}"
        )
        if production_runtime:
            msg = stable_failure_summary("OCR_SERVER_START_TIMEOUT", detail)
        else:
            msg = f"ppocr-server 启动超时（{startup_timeout}s，端口 {port}）"
            if stderr_buf:
                msg += "\nstderr:\n" + "\n".join(stderr_buf[-20:])
        logger.error(msg)
        raise TimeoutError(msg)
