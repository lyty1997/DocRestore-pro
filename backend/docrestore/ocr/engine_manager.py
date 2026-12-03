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

"""OCR 引擎生命周期管理器

按需切换引擎（PaddleOCR ↔ DeepSeek-OCR-2），自动管理 ppocr-server 进程。
同一时刻只有一个引擎在 GPU 上，切换时释放旧引擎资源。
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import os
import re
import socket
from collections.abc import Callable, Mapping
from pathlib import Path

from docrestore.ocr.base import (
    OCRLifecycleObserver,
    OCREngine,
    WorkerBackedOCREngine,
    _drain_stream_to_logger,
)
from docrestore.ocr.gpu_detect import list_gpus, pick_best_gpu
from docrestore.ocr.router import _parse_model, create_engine
from docrestore.pipeline.config import OCRConfig
from docrestore.privacy.sanitization import (
    opaque_text_metadata,
    stable_failure_summary,
)
from docrestore.runtime.subprocess_environment import (
    build_production_ocr_subprocess_environment,
)
from docrestore.supervisor.base import (
    ProcessTerminationError,
    ProcessSupervisor,
    StaleProcess,
    StaleScanRule,
    StdioSpec,
    SupervisedProcess,
)
from docrestore.supervisor.posix import default_supervisor

logger = logging.getLogger(__name__)

_SERVER_IDENTITY_RESPONSE_LIMIT = 64 * 1024
_LOOPBACK_IPV4_PROC_HEX = "0100007F"
_PROC_TCP_LISTEN_STATE = "0A"
_PROC_SOCKET_TARGET = re.compile(r"^socket:\[(\d+)\]$")
_OCR_RUNTIME_UNAVAILABLE = "OCR_RUNTIME_UNAVAILABLE"

# 进度回调：message → 前端展示
ProgressFn = Callable[[str], None]


# ─────────────────────────────────────────────────────────────
# 残留 ppocr-server 清理（四层兜底的 D 层：启动扫描）
# ─────────────────────────────────────────────────────────────
# 进程组隔离、production liveness watchdog、atexit / SIGHUP 兜底已整体收进
# ``docrestore.supervisor``（#11），本模块只保留"哪些 cmdline 算 ppocr 残留"
# 这条领域知识 —— 它依赖 paddleocr / vLLM 的进程形态，不属于平台抽象。

# Paddle VL server 本体：cmdline 含固定的 PaddleX genai module。
# 历史孤儿 EngineCore：vLLM fork 后重写 cmdline，旧开发链路的直属
# ppocr-server 死亡后它可被 init 接管，独占 GPU 显存却不含 paddleocr 关键字，
# 需单独识别；production watchdog 已在当下收口同组孙进程。
# 必须 require_orphan，否则会误杀别家活着的 vLLM。
PPOCR_STALE_RULES: tuple[StaleScanRule, ...] = (
    StaleScanRule(all_of=("paddlex.inference.genai.server",)),
    # 开发 launcher 仍可能用 PaddleOCR console script；production 不会生成
    # 该 argv，但启动清理不能因此遗留旧开发进程组。
    StaleScanRule(all_of=("paddleocr", "genai_server")),
    StaleScanRule(all_of=("VLLM::EngineCore",), require_orphan=True),
)


def cleanup_stale_ppocr_servers(
    supervisor: ProcessSupervisor | None = None,
) -> list[int]:
    """启动时扫描并清理残留的 PaddleX genai server 进程组。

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
            "发现残留的 PaddleX genai server 进程组 pgid=%d，清理中...",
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
        *,
        switch_observer: OCRLifecycleObserver | None = None,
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
        self._switch_observer = switch_observer
        # Paddle worker 定期/超时/resync 重启不经 ensure 的
        # switch_lock，但同样必须对 readiness 暴露同步切换边界。
        self._worker_restart_active = False
        # 任一 worker/server 终止无法确认后，本 manager 永久禁止再 spawn。
        self._termination_failure_process_id: int | None = None
        # production 顶层握手拒绝当前 runtime 身份后，本 manager 永久停用。
        self._runtime_rejection_code: str | None = None

    @property
    def gpu_lock(self) -> asyncio.Lock:
        """OCR、引擎切换与同机画布推理共用的设备锁。"""
        return self._gpu_lock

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
        """当前 worker 与 VL 所需受管 server 是否都仍存活。"""
        if (
            self._termination_failure_process_id is not None
            or self._runtime_rejection_code is not None
        ):
            return False
        if self._engine is None or not self._engine.is_ready:
            return False
        provider, _ = _parse_model(self._current_model)
        if provider != "paddle-ocr" or self._current_pipeline != "vl":
            return True
        server_proc = self._ppocr_server_proc
        if server_proc is None or server_proc.returncode is not None:
            return False
        config = self._current_config
        if config is None or not config.production_runtime:
            return True
        return self._ppocr_listener_owned_by_process_group(
            config.paddle_server_port,
            server_proc,
        )

    @property
    def is_switching(self) -> bool:
        """是否正在切换引擎或重建 Paddle worker。"""
        return self._switch_lock.locked() or self._worker_restart_active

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

    def _begin_observed_switch(self) -> OCRLifecycleObserver | None:
        """已有 runtime 即将拆除时同步通知 observer；初次启动不通知。"""
        observer = self._switch_observer
        if observer is None or not self._current_model:
            return None
        observer.on_switch_starting()
        return observer

    def _complete_observed_switch(
        self,
        observer: OCRLifecycleObserver | None,
    ) -> None:
        """向本次实际参与的 observer 回报新 worker 精确握手。"""
        if observer is not None:
            observer.on_switch_ready(self.runtime_versions)

    def _fail_observed_switch(
        self,
        observer: OCRLifecycleObserver | None,
    ) -> None:
        """best-effort 回报失败，绝不覆盖正在传播的切换异常。"""
        if observer is None:
            return
        try:
            observer.on_switch_failed()
        except BaseException:
            if self._production_runtime:
                logger.error(
                    "production OCR 切换失败状态通知异常: "
                    "code=OCR_SWITCH_FAILURE_NOTIFICATION_FAILED",
                )
            else:
                logger.warning(
                    "OCR 切换失败状态通知异常",
                    exc_info=True,
                )

    def _raise_if_unexpected_runtime_exit(self) -> None:
        """production 已就绪进程意外退出时禁止按普通切换原地重建。"""
        if (
            not self._production_runtime
            or not self._current_model
            or self._worker_restart_active
            or self.is_ready
        ):
            return
        self._fail_observed_switch(self._switch_observer)
        logger.error(
            "production OCR runtime 已意外退出: "
            "code=OCR_RUNTIME_UNAVAILABLE",
        )
        raise RuntimeError(_OCR_RUNTIME_UNAVAILABLE)

    def _record_termination_failure(
        self,
        exc: ProcessTerminationError,
    ) -> None:
        """锁存无法确认的受管树；当前 manager 生命周期内不可恢复。"""
        if self._termination_failure_process_id is None:
            self._termination_failure_process_id = exc.process_id

    def _raise_if_termination_failed(self) -> None:
        """旧受管树状态未知时，在任何复用或 spawn 前 fail-loud。"""
        process_id = self._termination_failure_process_id
        if process_id is None:
            return
        logger.error(
            "OCR 受管进程树终止未确认，禁止重建: code=%s",
            ProcessTerminationError.code,
        )
        raise ProcessTerminationError(process_id)

    def _raise_if_runtime_rejected(self) -> None:
        """顶层身份握手拒绝后阻断所有复用与 spawn。"""
        if self._runtime_rejection_code is not None:
            raise RuntimeError(self._runtime_rejection_code)

    async def reject_runtime(self, code: str) -> None:
        """锁存顶层 runtime 拒绝并在 GPU 边界内关闭当前 worker/server。"""
        if self._runtime_rejection_code is None:
            self._runtime_rejection_code = code.strip() or _OCR_RUNTIME_UNAVAILABLE
        async with self._switch_lock:
            async with self._gpu_lock:
                await self._shutdown_current()

    def on_switch_starting(self) -> None:
        """Paddle worker 内部重启前同步撤销 readiness。"""
        self._worker_restart_active = True
        try:
            if self._switch_observer is not None:
                self._switch_observer.on_switch_starting()
        except BaseException:
            # starting observer 失败发生在 teardown 前；恢复标志后
            # 原样上抛，由 worker 保留旧进程。
            self._worker_restart_active = False
            raise

    def on_switch_ready(self, runtime_versions: Mapping[str, str]) -> None:
        """Paddle worker 完成真实握手后同步恢复 readiness。"""
        try:
            if self._switch_observer is not None:
                self._switch_observer.on_switch_ready(runtime_versions)
        finally:
            self._worker_restart_active = False

    def on_switch_failed(self) -> None:
        """Paddle worker 内部重启失败时收口为 unavailable。"""
        try:
            engine = self._engine
            process_id = (
                engine.termination_failure_process_id
                if isinstance(engine, WorkerBackedOCREngine)
                else None
            )
            if process_id is not None:
                self._record_termination_failure(
                    ProcessTerminationError(process_id),
                )
            if self._switch_observer is not None:
                self._switch_observer.on_switch_failed()
        finally:
            self._worker_restart_active = False

    async def _replace_current_engine(
        self,
        config: OCRConfig,
        *,
        target_model: str,
        target_gpu: str,
        target_pipeline: str,
        target_use_doc_unwarping: bool,
        reuse_ppocr_server: bool,
        on_progress: ProgressFn | None,
        progress: ProgressFn,
    ) -> OCREngine:
        """在 GPU 锁内完成一次原子可观察的引擎替换。"""
        if self._current_model:
            progress("正在释放旧引擎资源...")
        switch_observer = self._begin_observed_switch()
        try:
            await self._shutdown_current(
                preserve_ppocr_server=reuse_ppocr_server,
            )
            await self._prepare_ppocr_server(
                config,
                progress,
                reuse_ppocr_server=reuse_ppocr_server,
            )

            progress("正在初始化 OCR 引擎...")
            engine = create_engine(
                target_model,
                config,
                self._supervisor,
                lifecycle_observer=(
                    self if self._switch_observer is not None else None
                ),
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
            self._current_use_doc_unwarping = target_use_doc_unwarping
            self._current_config = config
            self._complete_observed_switch(switch_observer)
            return engine
        except BaseException:
            logger.info("引擎切换失败，清理资源...")
            try:
                await self._shutdown_current(
                    preserve_ppocr_server=reuse_ppocr_server,
                )
            finally:
                self._fail_observed_switch(switch_observer)
            raise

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
        self._raise_if_runtime_rejected()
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

        self._raise_if_termination_failed()

        # 快速路径：引擎已匹配且当前无切换进行中。加 is_switching 守卫堵 TOCTOU
        # （#40）：切换中 _current_* 仍指旧值，异配并发请求若走快速路径会拿到正被
        # _shutdown_current 拆除的旧引擎；切换中一律落 _switch_lock 双检兜底。
        if not self.is_switching and self._is_matched(
            target_model, target_gpu, target_pipeline,
            target_use_doc_unwarping,
        ):
            return self._engine  # type: ignore[return-value]

        async with self._switch_lock:
            self._raise_if_runtime_rejected()
            self._raise_if_termination_failed()
            # ready 后的 worker/server 意外退出是 host 终态，不是一次普通
            # 配置切换。先于锁内匹配双检同步撤销 readiness，禁止 monitor
            # 轮询前到达的请求把死亡进程原地重建并恢复 200。
            self._raise_if_unexpected_runtime_exit()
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
                self._raise_if_runtime_rejected()
                self._raise_if_termination_failed()
                # 等待在途 OCR 时 worker/server 仍可能退出；真正拆旧进程前
                # 再检查一次。受控 Paddle restart 在持锁期间由
                # _worker_restart_active 排除，完成握手后这里会看到 ready。
                self._raise_if_unexpected_runtime_exit()
                if self._is_matched(
                    target_model,
                    target_gpu,
                    target_pipeline,
                    target_use_doc_unwarping,
                ):
                    return self._engine  # type: ignore[return-value]
                reuse_ppocr_server = self._can_reuse_ppocr_server(config)
                config = self._config_for_reused_ppocr_server(
                    config,
                    reuse_ppocr_server=reuse_ppocr_server,
                )
                engine = await self._replace_current_engine(
                    config,
                    target_model=target_model,
                    target_gpu=target_gpu,
                    target_pipeline=target_pipeline,
                    target_use_doc_unwarping=target_use_doc_unwarping,
                    reuse_ppocr_server=reuse_ppocr_server,
                    on_progress=on_progress,
                    progress=_progress,
                )

            _progress("OCR 引擎就绪")
            logger.info(
                "OCR 引擎切换完成: %s (pipeline=%s, UVDoc=%s)",
                target_model, target_pipeline, target_use_doc_unwarping,
            )
            return engine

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
            and self.is_ready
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
    ) -> tuple[str, str, str, int, str, str, str, str]:
        """返回真正影响 ppocr-server argv/env 的配置签名。"""
        return (
            cls._resolve_ppocr_server_gpu(config),
            config.paddle_server_python,
            config.paddle_server_bootstrap_script,
            config.paddle_server_port,
            config.paddle_server_model_name,
            config.paddle_server_model_dir,
            config.paddle_server_backend_config,
            config.paddle_profile_manifest_digest,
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
        engine_termination_error: ProcessTerminationError | None = None
        try:
            try:
                engine_termination_error = await self._shutdown_current_engine()
            finally:
                if not preserve_ppocr_server:
                    await self._shutdown_current_server(
                        engine_termination_error,
                    )
        finally:
            self._clear_current_identity(
                preserve_ppocr_server=preserve_ppocr_server,
            )
        if engine_termination_error is not None:
            raise engine_termination_error

    async def _shutdown_current_engine(
        self,
    ) -> ProcessTerminationError | None:
        """关闭 worker；终止未确认时锁存并保留句柄。"""
        engine = self._engine
        if engine is None:
            return None
        try:
            await engine.shutdown()
        except asyncio.CancelledError:
            if isinstance(engine, WorkerBackedOCREngine):
                process_id = (
                    engine.termination_failure_process_id
                    or engine.managed_process_id
                )
                if process_id is None:
                    # engine 仅在同一句柄已确认消失后才清自身句柄。
                    self._engine = None
                else:
                    self._record_termination_failure(
                        ProcessTerminationError(process_id),
                    )
            else:
                # 未知实现无法证明取消时已释放 GPU/进程资源；保留句柄并
                # 使用 0 表示无公开进程 ID 的不可恢复所有权失败。
                self._record_termination_failure(ProcessTerminationError(0))
            raise
        except ProcessTerminationError as exc:
            self._record_termination_failure(exc)
            return exc
        except Exception as exc:
            if self._production_runtime:
                logger.warning(
                    "引擎 shutdown 异常: %s",
                    stable_failure_summary("OCR_ENGINE_SHUTDOWN_FAILED", exc),
                )
            else:
                logger.warning("引擎 shutdown 异常", exc_info=True)
        self._engine = None
        return None

    async def _shutdown_current_server(
        self,
        engine_error: ProcessTerminationError | None,
    ) -> None:
        """关闭 server；worker 已 fail-loud 时仍尝试独立收口。"""
        try:
            await self._stop_ppocr_server()
        except asyncio.CancelledError:
            raise
        except ProcessTerminationError as exc:
            self._record_termination_failure(exc)
            raise
        except Exception as exc:
            if engine_error is not None:
                if self._production_runtime:
                    logger.error(
                        "worker 终止失败后的 server 收口异常: "
                        "code=OCR_SERVER_SHUTDOWN_FAILED",
                    )
                else:
                    logger.warning(
                        "worker 终止失败后的 server 收口异常",
                        exc_info=True,
                    )
                return
            if not self._production_runtime:
                raise
            message = stable_failure_summary("OCR_SERVER_SHUTDOWN_FAILED", exc)
            raise RuntimeError(message) from None

    def _clear_current_identity(
        self,
        *,
        preserve_ppocr_server: bool,
    ) -> None:
        """撤销逻辑匹配身份；物理句柄只由确认成功的收口路径清空。"""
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
        self._raise_if_runtime_rejected()
        self._raise_if_termination_failed()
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

    async def _resolve_ppocr_server_runtime(
        self,
        config: OCRConfig,
    ) -> tuple[str, str, str, str] | None:
        """解析 server interpreter/model；production 缺失时禁止软降级。"""
        python_path = config.paddle_server_python
        if not python_path:
            if config.production_runtime:
                raise RuntimeError("OCR_SERVER_RUNTIME_MISSING")
            logger.warning(
                "请求了 PaddleOCR-VL 但未配置 paddle_server_python：无法启动 "
                "ppocr-server，将退回 worker 内本地推理，可能无 VL raw_text、"
                "OCR 结果与请求的 VL 模式不符。如需 VL 请配置 "
                "paddle_server_python。"
            )
            self._degraded_reason = "vl_no_server_python"
            return None

        python_exists = await asyncio.to_thread(
            lambda: os.path.exists(python_path)
        )
        if not python_exists:
            if config.production_runtime:
                raise RuntimeError("OCR_SERVER_RUNTIME_MISSING")
            logger.warning(
                "请求了 PaddleOCR-VL 但 paddle_server_python 路径不存在: %s；"
                "无法启动 ppocr-server，将退回 worker 内本地推理，OCR 结果与请求"
                "的 VL 模式不符。请检查该路径配置。",
                self._log_value(python_path),
            )
            self._degraded_reason = "vl_server_python_missing"
            return None

        model_name = config.paddle_server_model_name
        model_dir = config.paddle_server_model_dir
        if config.production_runtime and not model_dir:
            raise RuntimeError("OCR_SERVER_MODEL_MISSING")
        bootstrap_path = config.paddle_server_bootstrap_script
        if config.production_runtime:
            if not bootstrap_path or not await asyncio.to_thread(
                os.path.exists,
                bootstrap_path,
            ):
                raise RuntimeError("OCR_SERVER_RUNTIME_MISSING")
        return python_path, bootstrap_path, model_name, model_dir

    async def _start_ppocr_server(
        self,
        config: OCRConfig,
        on_progress: ProgressFn | None = None,
    ) -> None:
        """自动启动 PaddleX genai server 子进程。"""
        # 每次实际尝试从干净状态重新评估降级（#96）：成功路径保持空，
        # 两个 fallback 分支置位，让 degraded_reason 反映"最近一次 VL 尝试"。
        self._degraded_reason = ""
        runtime = await self._resolve_ppocr_server_runtime(config)
        if runtime is None:
            return
        python_path, bootstrap_path, model_name, model_dir = runtime

        port = config.paddle_server_port
        # config.gpu_id 通常由 ensure() 入口落地；直接调用时兜底自动探测
        gpu_id = self._resolve_ppocr_server_gpu(config)
        backend_config_path = config.paddle_server_backend_config

        logger.info(
            "启动 ppocr-server: port=%d, gpu=%s, model=%s%s",
            port, gpu_id, model_name,
            f", backend_config={self._log_value(backend_config_path)}"
            if backend_config_path else "",
        )

        if config.production_runtime:
            env = build_production_ocr_subprocess_environment(
                cuda_visible_devices=gpu_id,
            )
        else:
            env = {**os.environ}
            env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
            env["CUDA_VISIBLE_DEVICES"] = gpu_id

        server_entrypoint = (
            ["-B", "-I", bootstrap_path]
            if config.production_runtime
            else ["-m", "paddlex.inference.genai.server"]
        )
        argv: list[str] = [
            python_path,
            *server_entrypoint,
            "--model_name", model_name,
            "--backend", "vllm",
            "--host", config.paddle_server_host,
            "--port", str(port),
        ]
        if model_dir:
            argv.extend(["--model_dir", model_dir])
        # 可选 backend_config YAML：内容由 paddlex 解析为 vLLM CLI 参数
        if backend_config_path:
            argv.extend(["--backend_config", backend_config_path])

        self._require_ppocr_server_port_available(
            port,
            production_runtime=config.production_runtime,
        )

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
                expected_model_name=model_name,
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

        # server ready 前 vLLM 会 fork EngineCore；重复 track 会刷新已观测
        # 组成员的 /proc 启动指纹，不依赖 cmdline 全局扫描。
        proc = self._ppocr_server_proc
        self._supervisor.track_for_emergency_cleanup(proc)

        # stderr drain 在 ready 之后挂起：_wait_server_ready 期间由
        # _collect_stderr_progress 独占读 stderr 提取启动进度，此时已结束、不冲突。
        # stdout drain 已在 _wait_server_ready 之前挂起（见上，#38）。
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

    async def _confirm_server_termination_after_cancel(
        self,
        proc: SupervisedProcess,
    ) -> bool:
        """取消后再次强杀/确认 server；任何失败都保留句柄并锁存。"""
        try:
            await self._supervisor.terminate_tree(proc, grace_seconds=0.0)
        except BaseException:
            self._record_termination_failure(ProcessTerminationError(proc.pid))
            logger.error(
                "ppocr-server 取消收口未确认: code=%s",
                ProcessTerminationError.code,
            )
            return False
        return True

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

        termination_unconfirmed = False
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
        except asyncio.CancelledError:
            termination_unconfirmed = not (
                await self._confirm_server_termination_after_cancel(proc)
            )
            raise
        except ProcessTerminationError as exc:
            termination_unconfirmed = True
            self._record_termination_failure(exc)
            raise
        finally:
            # drain task 无论何种路径都清空；无法确认进程树消失时必须保留
            # proc/config 句柄与 manager latch，不能伪装清理成功后重建。
            self._ppocr_drain_tasks = []
            if not termination_unconfirmed:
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
    def _require_ppocr_server_port_available(
        port: int,
        *,
        production_runtime: bool,
    ) -> None:
        """spawn 前拒绝已被占用的 loopback 端口，避免错认既有 listener。"""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", port))
        except OSError as exc:
            if production_runtime:
                message = stable_failure_summary(
                    "OCR_SERVER_PORT_UNAVAILABLE",
                    f"port={port}; error={type(exc).__name__}",
                )
                raise RuntimeError(message) from None
            raise RuntimeError(f"ppocr-server 端口 {port} 已被占用") from exc

    @staticmethod
    async def _read_ppocr_server_identity_response(
        port: int,
        *,
        request_timeout: float,
    ) -> tuple[int, bytes] | None:
        """在单一绝对 deadline 内受限读取 `/v1/models`。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + request_timeout

        def remaining_timeout() -> float:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError
            return remaining

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port),
                timeout=remaining_timeout(),
            )
        except (OSError, TimeoutError):
            return None

        try:
            writer.write(
                b"GET /v1/models HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Accept: application/json\r\n"
                b"Connection: close\r\n\r\n",
            )
            await asyncio.wait_for(
                writer.drain(),
                timeout=remaining_timeout(),
            )
            chunks: list[bytes] = []
            total = 0
            while True:
                remaining = _SERVER_IDENTITY_RESPONSE_LIMIT + 1 - total
                chunk = await asyncio.wait_for(
                    reader.read(min(8192, remaining)),
                    timeout=remaining_timeout(),
                )
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > _SERVER_IDENTITY_RESPONSE_LIMIT:
                    raise ValueError("ppocr-server identity 响应超过上限")
            response = b"".join(chunks)
        finally:
            writer.close()
            close_timeout = deadline - loop.time()
            if close_timeout > 0:
                with suppress(OSError, TimeoutError):
                    await asyncio.wait_for(
                        writer.wait_closed(),
                        timeout=close_timeout,
                    )

        header, separator, body = response.partition(b"\r\n\r\n")
        if not separator:
            raise ValueError("ppocr-server identity HTTP 响应不完整")
        status_line = header.split(b"\r\n", maxsplit=1)[0]
        fields = status_line.split(b" ", maxsplit=2)
        if (
            len(fields) < 2
            or fields[0] not in {b"HTTP/1.0", b"HTTP/1.1"}
            or len(fields[1]) != 3
            or not fields[1].isdigit()
        ):
            raise ValueError("ppocr-server identity HTTP 状态无效")
        return int(fields[1]), body

    @staticmethod
    async def _probe_ppocr_server_model(
        port: int,
        expected_model_name: str,
        *,
        request_timeout: float,
        production_runtime: bool,
    ) -> bool:
        """验证 OpenAI models list 唯一绑定 profile 模型。"""
        try:
            response = await EngineManager._read_ppocr_server_identity_response(
                port,
                request_timeout=request_timeout,
            )
            if response is None:
                return False
            status, body = response
            if status >= 500:
                return False
            if status != 200:
                raise ValueError("ppocr-server identity endpoint 状态无效")
            payload = json.loads(body)
            if (
                not isinstance(payload, dict)
                or set(payload) != {"object", "data"}
                or payload.get("object") != "list"
            ):
                raise ValueError("ppocr-server models schema 无效")
            data = payload.get("data")
            if not isinstance(data, list) or len(data) != 1:
                raise ValueError("ppocr-server models 数量无效")
            model = data[0]
            if not isinstance(model, dict) or model.get("id") != expected_model_name:
                raise ValueError("ppocr-server model identity 不一致")
            return True
        except (OSError, TimeoutError):
            return False
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            if production_runtime:
                message = stable_failure_summary(
                    "OCR_SERVER_IDENTITY_MISMATCH",
                    type(exc).__name__,
                )
                raise RuntimeError(message) from None
            raise RuntimeError("ppocr-server 模型身份校验失败") from exc

    @staticmethod
    def _proc_process_group(pid: int) -> int | None:
        """读取 Linux `/proc/<pid>/stat` 的进程组；消失/畸形时返回空。"""
        try:
            payload = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            fields = payload[payload.rindex(")") + 2 :].split()
            return int(fields[2])
        except (OSError, ValueError, IndexError):
            return None

    @staticmethod
    def _loopback_listener_inodes(port: int) -> set[str]:
        """返回精确 `127.0.0.1:port` 的 Linux LISTEN socket inode。"""
        expected_local = f"{_LOOPBACK_IPV4_PROC_HEX}:{port:04X}"
        try:
            lines = Path("/proc/net/tcp").read_text(encoding="ascii").splitlines()
        except OSError:
            return set()
        inodes: set[str] = set()
        for line in lines[1:]:
            fields = line.split()
            if (
                len(fields) > 9
                and fields[1] == expected_local
                and fields[3] == _PROC_TCP_LISTEN_STATE
                and fields[9].isdigit()
            ):
                inodes.add(fields[9])
        return inodes

    @staticmethod
    def _process_group_socket_inodes(process_group: int) -> set[str]:
        """枚举受管独立进程组当前持有的 socket inode。"""
        inodes: set[str] = set()
        try:
            proc_entries = tuple(os.scandir("/proc"))
        except OSError:
            return inodes
        for entry in proc_entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if EngineManager._proc_process_group(pid) != process_group:
                continue
            try:
                descriptors = tuple(os.scandir(f"/proc/{pid}/fd"))
            except OSError:
                continue
            for descriptor in descriptors:
                try:
                    target = os.readlink(descriptor.path)
                except OSError:
                    continue
                match = _PROC_SOCKET_TARGET.fullmatch(target)
                if match is not None:
                    inodes.add(match.group(1))
        return inodes

    @staticmethod
    def _ppocr_listener_owned_by_process_group(
        port: int,
        proc: SupervisedProcess,
    ) -> bool:
        """证明目标 loopback listener 属于 spawn 的独占 Linux 进程组。"""
        if not proc.isolate_group or proc.returncode is not None:
            return False
        process_group = EngineManager._proc_process_group(proc.pid)
        if process_group != proc.pid:
            return False
        listeners = EngineManager._loopback_listener_inodes(port)
        if len(listeners) != 1:
            return False
        owned = EngineManager._process_group_socket_inodes(process_group)
        return listeners <= owned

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
        expected_model_name: str,
    ) -> None:
        """轮询受管进程与 `/v1/models`，直到精确模型 server 就绪。

        同时监控子进程状态和 stderr 输出：
        - 进程退出 → 立即报错
        - stderr 中的关键信息 → 通过 on_progress 推送给前端
        """
        stderr_buf: list[str] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + startup_timeout
        attempt = 0

        while loop.time() < deadline:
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
            remaining_startup = deadline - loop.time()
            if await EngineManager._probe_ppocr_server_model(
                port,
                expected_model_name,
                request_timeout=min(
                    connect_timeout,
                    max(0.0, remaining_startup),
                ),
                production_runtime=production_runtime,
            ):
                EngineManager._check_process_alive(
                    proc,
                    stderr_buf,
                    production_runtime=production_runtime,
                )
                if production_runtime and not (
                    EngineManager._ppocr_listener_owned_by_process_group(
                        port,
                        proc,
                    )
                ):
                    message = stable_failure_summary(
                        "OCR_SERVER_INSTANCE_MISMATCH",
                        f"port={port}; pid={proc.pid}",
                    )
                    raise RuntimeError(message)
                logger.info(
                    "ppocr-server 模型身份已确认（第 %d 次尝试）",
                    attempt,
                )
                return
            try:
                remaining_startup = deadline - loop.time()
                await asyncio.sleep(
                    min(poll_interval, max(0.0, remaining_startup)),
                )
            except asyncio.CancelledError:
                raise
            if attempt % 5 == 0:
                elapsed = startup_timeout - (
                    deadline - loop.time()
                )
                if on_progress is not None:
                    on_progress(
                        f"等待推理服务就绪... ({int(elapsed)}s)"
                    )
                logger.info(
                    "等待 ppocr-server 就绪... (第 %d 次尝试)",
                    attempt,
                )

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
