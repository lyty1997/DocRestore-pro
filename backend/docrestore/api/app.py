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

"""FastAPI 应用创建 + 生命周期管理"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast

from importlib.metadata import version as pkg_version

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from docrestore.api.auth import (
    configure_auth_from_env,
    enforce_bind_safety,
    is_auth_required,
    require_auth,
)
from docrestore.api.errors import (
    ApiBusinessError,
    api_business_error_handler,
)
from docrestore.api.log_redaction import install_access_log_redaction
from docrestore.api.library import router as library_router
from docrestore.api.runtime import (
    ProductionSPA,
    RuntimeSnapshotProvider,
    create_runtime_router,
    snapshot_mapping,
    snapshot_provider,
)
from docrestore.api.routes import (
    health_router,
    router,
    set_task_manager,
    ws_router,
)
from docrestore.api.upload import (
    UploadRuntime,
    cleanup_all_sessions,
    start_cleanup_task,
    upload_router,
)
from docrestore.library.contracts import LibraryError
from docrestore.library.settings import resolve_settings
from docrestore.library.store import Store
from docrestore.llm.credentials import refill_api_key_from_env
from docrestore.ocr.engine_manager import (
    EngineManager,
    cleanup_stale_ppocr_servers,
)
from docrestore.ocr.hardware_profile import (
    OCRAccelerationProfileError,
    apply_ocr_acceleration_profile,
)
from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.scheduler import PipelineScheduler
from docrestore.pipeline.task_manager import TaskManager
from docrestore.privacy.ner_install import NERSetupManager
from docrestore.storage.local import LocalFileSystemStorage, default_roots

logger = logging.getLogger(__name__)

_CONDA_DETECT_TIMEOUT_SECONDS = 10
PRODUCTION_SHUTDOWN_STEP_TIMEOUT_SECONDS = 15.0
_RUNTIME_START_FAILED = "RUNTIME_START_FAILED"
_RUNTIME_SHUTDOWN_FAILED = "RUNTIME_SHUTDOWN_FAILED"
_OCR_RUNTIME_UNAVAILABLE = "OCR_RUNTIME_UNAVAILABLE"
_OCR_RUNTIME_HEALTH_POLL_SECONDS = 1.0
_PENDING_LIFECYCLE_OPERATIONS: set[asyncio.Future[None]] = set()


def _runtime_method(
    runtime_context: object,
    name: str,
) -> Callable[..., object]:
    """读取 runtime context 的同步状态迁移方法并 fail-fast。"""
    method = getattr(runtime_context, name, None)
    if not callable(method):
        raise RuntimeError(f"runtime_context 缺少可调用的 {name}()")
    return cast(Callable[..., object], method)


def _runtime_versions(source: object) -> dict[str, str]:
    """只提取引擎握手返回的字符串版本，绝不把异常或路径写入状态。"""
    raw = getattr(source, "runtime_versions", None)
    if callable(raw):
        raw = raw()
    if not isinstance(raw, Mapping):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, str)
    }


def _runtime_component_name(model: str) -> str:
    """把 Pipeline model provider 映射到 manifest 的稳定组件名。"""
    provider = model.split("/", 1)[0]
    return "paddle" if provider == "paddle-ocr" else provider


class _ProductionOCRSwitchObserver:
    """把 EngineManager 的同步切换边界映射到 production readiness。"""

    def __init__(
        self,
        runtime_context: object,
        runtime_provider: RuntimeSnapshotProvider,
        component_name: str,
    ) -> None:
        self._runtime_context = runtime_context
        self._runtime_provider = runtime_provider
        self._component_name = component_name

    def _status(self) -> object:
        return snapshot_mapping(self._runtime_provider).get("status")

    def on_switch_starting(self) -> None:
        """旧 worker 拆除前同步撤销 readiness。"""
        status = self._status()
        if status == "ready":
            _runtime_method(self._runtime_context, "mark_starting")(
                self._component_name,
            )
            return
        if status in {"starting", "failed", "stopping"}:
            return
        raise RuntimeError("runtime readiness 状态无效")

    def on_switch_ready(self, runtime_versions: Mapping[str, str]) -> None:
        """新 worker 完成握手后同步恢复 readiness。"""
        _runtime_method(self._runtime_context, "mark_ready")(
            self._component_name,
            runtime_versions,
        )

    def on_switch_failed(self) -> None:
        """切换失败时同步公开稳定 unavailable；不覆盖既有终态。"""
        if self._status() in {"failed", "stopping"}:
            return
        _runtime_method(self._runtime_context, "mark_failed")(
            _OCR_RUNTIME_UNAVAILABLE,
        )


async def _monitor_production_ocr_runtime(
    engine_manager: EngineManager,
    runtime_context: object,
) -> None:
    """只兜底捕获正常切换之外的受管 OCR 进程死亡。"""
    while True:
        await asyncio.sleep(_OCR_RUNTIME_HEALTH_POLL_SECONDS)
        if engine_manager.is_switching:
            continue
        if engine_manager.is_ready:
            continue
        provider = snapshot_provider(runtime_context)
        if snapshot_mapping(provider).get("status") not in {
            "failed",
            "stopping",
        }:
            _runtime_method(runtime_context, "mark_failed")(
                _OCR_RUNTIME_UNAVAILABLE,
            )
        logger.error(
            "production OCR runtime 已不可用: "
            "code=OCR_RUNTIME_UNAVAILABLE",
        )
        return


def _detect_conda_python(env_name: str) -> str:
    """自动检测 conda 环境的 python 路径。"""
    conda_bin = shutil.which("conda")
    if not conda_bin:
        return ""
    try:
        result = subprocess.run(  # noqa: S603 — conda_bin 来自 shutil.which，可信
            [conda_bin, "run", "-n", env_name, "which", "python"],
            capture_output=True,
            text=True,
            timeout=_CONDA_DETECT_TIMEOUT_SECONDS,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        logger.debug(
            "conda 探测 python 失败（env=%s 名错/损坏？）rc=%d: %s",
            env_name,
            result.returncode,
            result.stderr.strip(),
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        logger.debug("conda 探测 python 异常 env=%s: %s", env_name, exc)
    return ""


def _auto_configure_paddle(config: PipelineConfig) -> None:
    """PaddleOCR 相关配置自动填充。

    - paddle_python：从 ppocr_client conda 环境自动检测
    - paddle_server_python：从 ppocr_vlm conda 环境自动检测
    - gpu_id / paddle_server_port：从环境变量读取（与 start.sh 一致）
    - paddle_server_url：根据 paddle_server_port 自动构造
    """
    if not config.ocr.paddle_python:
        detected = _detect_conda_python("ppocr_client")
        if detected:
            config.ocr.paddle_python = detected
            logger.info("自动检测 PaddleOCR python: %s", detected)

    if not config.ocr.paddle_server_python:
        detected = _detect_conda_python("ppocr_vlm")
        if detected:
            config.ocr.paddle_server_python = detected
            logger.info("自动检测 ppocr_vlm python: %s", detected)

    # 从环境变量读取 GPU / 端口（用户显式指定时生效；未设置则保持 None，
    # engine_manager 启动 ppocr-server 时会调 gpu_detect.pick_best_gpu 自动选）
    env_gpu = os.environ.get("PPOCR_GPU_ID", "").strip()
    if env_gpu:
        config.ocr.gpu_id = env_gpu
        logger.info("从环境变量 PPOCR_GPU_ID 配置 GPU: %s", env_gpu)

    env_port = os.environ.get("PPOCR_PORT", "")
    if env_port:
        config.ocr.paddle_server_port = int(env_port)
        logger.info("从环境变量 PPOCR_PORT 配置端口: %s", env_port)

    if not config.ocr.paddle_server_url:
        config.ocr.paddle_server_url = config.ocr.build_default_paddle_server_url()
        logger.info(
            "自动配置 PaddleOCR server URL: %s",
            config.ocr.paddle_server_url,
        )


def _auto_configure_deepseek(config: PipelineConfig) -> None:
    """DeepSeek-OCR-2 相关配置自动填充。

    - deepseek_python：从 deepseek_ocr conda 环境自动检测
    """
    if not config.ocr.deepseek_python:
        detected = _detect_conda_python("deepseek_ocr")
        if detected:
            config.ocr.deepseek_python = detected
            logger.info("自动检测 DeepSeek python: %s", detected)


def _auto_configure_ocr_acceleration(config: PipelineConfig) -> None:
    """按部署机器硬件选择 OCR 加速 profile。"""
    env_profile = os.environ.get("DOCRESTORE_OCR_ACCELERATION_PROFILE", "").strip()
    update: dict[str, object] = {}
    if env_profile:
        update["ocr_acceleration_profile"] = env_profile

    env_cpu_threads = os.environ.get("DOCRESTORE_OCR_CPU_THREADS", "").strip()
    if env_cpu_threads:
        try:
            cpu_threads = int(env_cpu_threads)
        except ValueError:
            logger.warning(
                "DOCRESTORE_OCR_CPU_THREADS 非法，忽略: %s",
                env_cpu_threads,
            )
        else:
            if cpu_threads < 0:
                logger.warning(
                    "DOCRESTORE_OCR_CPU_THREADS 必须 >= 0，忽略: %s",
                    env_cpu_threads,
                )
            else:
                update["ocr_cpu_threads"] = cpu_threads

    if update:
        config.ocr = config.ocr.model_copy(update=update)
    try:
        tuned, _decision = apply_ocr_acceleration_profile(config.ocr)
    except OCRAccelerationProfileError as exc:
        logger.warning("OCR 加速 profile 配置无效，保留原配置: %s", exc)
        return
    config.ocr = tuned


def _auto_configure_llm(config: PipelineConfig) -> None:
    """从环境变量自动填充 LLM 配置。

    支持的环境变量：
    - DOCRESTORE_LLM_MODEL：litellm 模型名（如 openai/gpt-4o）
    - DOCRESTORE_LLM_API_BASE：自定义 API 地址
    - DOCRESTORE_LLM_API_KEY：API 密钥
    """
    if config.llm.model:
        return  # 已有配置，不覆盖

    model = os.environ.get("DOCRESTORE_LLM_MODEL", "")
    if model:
        config.llm.model = model
        logger.info("从环境变量配置 LLM model: %s", model)

    api_base = os.environ.get("DOCRESTORE_LLM_API_BASE", "")
    if api_base and not config.llm.api_base:
        config.llm.api_base = api_base
        logger.info("从环境变量配置 LLM api_base: %s", api_base)

    # api_key 走单点回填（#66）：与 resume 水合共用
    # credentials.refill_api_key_from_env，避免回填逻辑两处维护漂移
    # （refill 仅在 api_key 为空且 env 非空时返回新配置）。
    if not config.llm.api_key:
        config.llm = refill_api_key_from_env(config.llm)
        if config.llm.api_key:
            logger.info("已从环境变量读取 LLM api_key")

    if not config.llm.model:
        logger.warning(
            "未配置 LLM model（设置环境变量 DOCRESTORE_LLM_MODEL "
            "或在请求中传入 llm.model），将跳过 LLM 精修"
        )


async def _cleanup_referenced_sessions(
    manager: TaskManager,
    runtime: UploadRuntime,
    *,
    production: bool = False,
) -> None:
    """shutdown 时清理上传会话；收集引用目录失败则跳过清理（保守防误删）。

    ``collect_referenced_image_dirs`` 在 DB 查询失败时上抛（fail-safe）：此时
    引用集合不可信，宁可残留 upload_dir 也不照删，避免误删仍被任务引用的源图。
    """
    try:
        referenced = await manager.collect_referenced_image_dirs()
    except Exception:
        if production:
            logger.error(
                "production lifecycle failure: code=%s step=%s",
                _RUNTIME_SHUTDOWN_FAILED,
                "REFERENCED_UPLOADS",
            )
        else:
            logger.exception(
                "收集引用 upload_dir 失败，跳过 shutdown 清理以防误删",
            )
        return
    await cleanup_all_sessions(runtime, referenced)


async def _reject_failed_warmup_runtime(
    engine_manager: EngineManager,
    runtime_provider: RuntimeSnapshotProvider | None,
) -> bool:
    """停用被顶层握手拒绝的 manager；返回状态是否已稳定落为 failed。"""
    runtime_snapshot: Mapping[str, object] = {}
    if runtime_provider is not None:
        try:
            runtime_snapshot = snapshot_mapping(runtime_provider)
        except Exception:
            # 状态读取故障也不能阻止 manager 先进入永久拒绝状态。
            logger.error(
                "读取 runtime 拒绝状态失败: "
                "code=OCR_RUNTIME_REJECTION_STATE_FAILED",
            )
    rejection_code = runtime_snapshot.get("code")
    if not isinstance(rejection_code, str) or not rejection_code.strip():
        rejection_code = _OCR_RUNTIME_UNAVAILABLE
    try:
        await engine_manager.reject_runtime(rejection_code)
    except asyncio.CancelledError:
        raise
    except Exception:
        # latch 在清理前同步写入；即使 teardown 失败，后续 ensure 也已被阻断。
        logger.error(
            "runtime 拒绝 OCR 身份后的资源收口失败: "
            "code=OCR_RUNTIME_REJECTION_CLEANUP_FAILED",
        )
    return runtime_snapshot.get("status") == "failed"


async def _run_shutdown_step(
    name: str,
    operation: Awaitable[None],
    failures: list[BaseException],
    *,
    production: bool = False,
    timeout_seconds: float | None = None,
    failure_code: str = _RUNTIME_SHUTDOWN_FAILED,
) -> None:
    """有界执行单个生命周期步骤；记录失败但不阻断后续资源释放。"""
    try:
        if timeout_seconds is None:
            await operation
        else:
            # wait_for 在目标吞掉取消时会继续等它退出，不能提供绝对硬上限。
            # asyncio.wait 到 deadline 即返回；未完成 task 被取消后留在强引用
            # 集合中，由回调最终回收异常，不阻断后续资源步骤。
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_seconds
            task = asyncio.ensure_future(operation)
            try:
                done, _pending = await asyncio.wait(
                    (task,),
                    timeout=max(0.0, deadline - loop.time()),
                )
            except BaseException:
                _track_pending_lifecycle_operation(task)
                raise
            if task not in done:
                _track_pending_lifecycle_operation(task)
                raise TimeoutError
            await task
    except BaseException as exc:
        if production:
            logger.error(
                "production lifecycle failure: code=%s step=%s",
                failure_code,
                name,
            )
        else:
            logger.error(
                "关闭步骤失败，继续执行后续资源释放: %s",
                name,
                exc_info=True,
            )
        failures.append(exc)


def _track_pending_lifecycle_operation(
    operation: asyncio.Future[None],
) -> None:
    """取消并跟踪超过硬截止时间的步骤，完成后消费其终态。"""
    _PENDING_LIFECYCLE_OPERATIONS.add(operation)

    def reap(completed: asyncio.Future[None]) -> None:
        _PENDING_LIFECYCLE_OPERATIONS.discard(completed)
        with contextlib.suppress(BaseException):
            completed.result()

    operation.add_done_callback(reap)
    operation.cancel()


async def _cancel_lifecycle_task(task: asyncio.Task[None] | None) -> None:
    """取消并回收生命周期后台任务。"""
    if task is None:
        return
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def _log_startup_failure(production: bool, development_message: str) -> None:
    """生产只记录稳定码；开发入口保留异常 traceback。"""
    if production:
        logger.error("production startup failed: code=%s", _RUNTIME_START_FAILED)
    else:
        logger.exception(development_message)


def create_app(  # noqa: C901
    config: PipelineConfig | None = None,
    *,
    storage: LocalFileSystemStorage | None = None,
    production: bool = False,
    runtime_context: object | None = None,
    frontend_dir: Path | None = None,
    auto_configure: bool = True,
) -> FastAPI:
    """创建 FastAPI 应用。

    config 为 None 时使用默认配置。storage 仅用于测试/嵌入式注入；未提供时，
    每个 app 创建一个跟随 ``DOCRESTORE_WORK_ROOT`` 的本地实现。
    OCR 引擎优先通过 app.state.ocr_engine 注入，
    否则根据 config.ocr.model 自动创建。生产组装必须显式注入配置、Storage、
    runtime context 与构建后的 frontend，并关闭所有环境/Conda 自动探测。
    """
    if production and auto_configure:
        raise RuntimeError("production=True 时必须显式设置 auto_configure=False")
    if production:
        missing: list[str] = []
        if config is None:
            missing.append("config")
        if storage is None:
            missing.append("storage")
        if runtime_context is None:
            missing.append("runtime_context")
        if frontend_dir is None:
            missing.append("frontend_dir")
        if missing:
            raise RuntimeError(
                "production 组装缺少显式参数: " + ", ".join(missing),
            )

    runtime_provider: RuntimeSnapshotProvider | None = None
    if runtime_context is not None:
        runtime_provider = snapshot_provider(runtime_context)
        for method_name in (
            "mark_ready",
            "mark_starting",
            "mark_failed",
            "mark_stopping",
        ):
            _runtime_method(runtime_context, method_name)

    spa_app = ProductionSPA(frontend_dir) if frontend_dir is not None else None
    explicit_config = config is not None
    if config is None:
        config = PipelineConfig()
    app_storage = storage or LocalFileSystemStorage(default_roots())
    upload_runtime = UploadRuntime(app_storage)
    library_settings = resolve_settings(
        production=production, context=runtime_context,
        storage_roots=app_storage.managed_roots,
        model_root=Path(config.ocr.model_path),
    )
    if library_settings:
        task_db = library_settings.db_root / "docrestore.db"
        if explicit_config and Path(config.db_path) != task_db:
            raise LibraryError("LIBRARY_CONFIG_INVALID")
        config.db_path = str(task_db)

    # 访问日志脱敏：抹掉请求行 query string 里的明文 token（?token=...）。须在 app
    # 早期安装；uvicorn 已先 configure_logging 配好 uvicorn.access logger（幂等）。
    install_access_log_redaction()

    if auto_configure:
        _auto_configure_paddle(config)
        _auto_configure_deepseek(config)
        _auto_configure_ocr_acceleration(config)
        _auto_configure_llm(config)
    # 鉴权 fail-closed：显式 token / insecure 逃生口 / 默认自动生成持久 token
    configure_auth_from_env(allow_insecure=not production)
    # insecure 无鉴权模式禁止绑定非环回地址（bind host 由 start.sh 导出）
    enforce_bind_safety()
    if library_settings and not is_auth_required():
        raise LibraryError("LIBRARY_AUTH_REQUIRED", 401)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: C901
        """启动时初始化 Pipeline + Scheduler，关闭时释放资源

        本函数是启动/关闭资源编排的单一入口，分支多但顺序被 concurrency 规范约束
        （见各 await 注释），拆分会打散关键的 shutdown 顺序，故整体豁免 C901。
        """
        lifecycle_timeout = (
            PRODUCTION_SHUTDOWN_STEP_TIMEOUT_SECONDS if production else None
        )
        # 开发入口保留历史全局扫描。生产 runtime 在 lease 归属恢复闭环实现前
        # 禁止按 cmdline 全局杀进程，否则可能误杀其他实例并伪装成已支持恢复。
        if not production:
            stale = await asyncio.to_thread(cleanup_stale_ppocr_servers)
            if stale:
                logger.warning(
                    "启动前清理了 %d 个残留 ppocr-server 进程组: %s",
                    len(stale),
                    stale,
                )

        pipeline = Pipeline(config)

        # 创建全局调度器
        scheduler = PipelineScheduler(
            max_concurrent_llm_requests=config.llm.max_concurrent_requests,
        )

        # 全局 LLM 限流 semaphore 必须在 initialize() 之前注入，
        # 否则默认 refiner 不会带上 semaphore，跨任务并发不受控。
        pipeline.set_llm_semaphore(scheduler.llm_semaphore)

        # 优先使用外部注入的引擎（测试用），否则使用 EngineManager
        engine = getattr(app.state, "ocr_engine", None)
        engine_manager: EngineManager | None = None
        if engine is not None:
            pipeline.set_ocr_engine(engine)
        else:
            switch_observer = (
                _ProductionOCRSwitchObserver(
                    runtime_context,
                    runtime_provider,
                    _runtime_component_name(config.ocr.model),
                )
                if runtime_context is not None
                and runtime_provider is not None
                else None
            )
            engine_manager = EngineManager(
                config.ocr,
                scheduler.gpu_lock,
                switch_observer=switch_observer,
            )
            pipeline.set_engine_manager(engine_manager)

        try:
            await pipeline.initialize()
        except Exception:
            _log_startup_failure(production, "Pipeline 初始化失败")
            rollback_failures: list[BaseException] = []
            await _run_shutdown_step(
                "PIPELINE",
                pipeline.shutdown(),
                rollback_failures,
                production=production,
                timeout_seconds=lifecycle_timeout,
                failure_code=_RUNTIME_START_FAILED,
            )
            if production:
                raise RuntimeError(_RUNTIME_START_FAILED) from None
            raise

        # pipeline.initialize() 之后到 yield 之间的启动段（预热 task / db /
        # 清理循环）此前无 try/finally 保护：任一步抛异常时 warmup_task 不被 cancel、
        # pipeline 不 shutdown、db 不 close，泄漏资源（#30 U5）。这里用 None 占位 +
        # except 里逐个 None-guard 回滚已创建资源后再上抛。
        warmup_task: asyncio.Task[None] | None = None
        db: TaskDatabase | None = None
        cleanup_task: asyncio.Task[None] | None = None
        startup_complete = asyncio.Event()
        library = Store(library_settings) if library_settings else None
        try:
            if library:
                if not is_auth_required():
                    raise LibraryError("LIBRARY_AUTH_REQUIRED", 401)
                await library.start()
                app.state.library = library
            # 后台预热默认 OCR 引擎，不阻塞 HTTP 启动。生产 runtime 在预热
            # 完成前保持 starting；失败持久化为 OCR_INIT_FAILED。
            if engine_manager is not None:

                async def _warmup_default_engine() -> None:
                    try:
                        logger.info(
                            "后台预热默认 OCR 引擎: %s (GPU %s)",
                            config.ocr.model,
                            config.ocr.gpu_id,
                        )
                        await engine_manager.ensure()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        if runtime_context is not None:
                            _runtime_method(runtime_context, "mark_failed")(
                                "OCR_INIT_FAILED",
                            )
                            logger.error(
                                "默认 OCR 引擎预热失败，runtime readiness 已标记失败: "
                                "code=OCR_INIT_FAILED",
                            )
                        else:
                            logger.warning(
                                "默认 OCR 引擎预热失败（不影响服务）",
                                exc_info=True,
                            )
                        return

                    await startup_complete.wait()
                    if runtime_context is not None:
                        component_name = _runtime_component_name(
                            config.ocr.model,
                        )
                        try:
                            _runtime_method(runtime_context, "mark_ready")(
                                component_name,
                                _runtime_versions(engine_manager),
                            )
                        except Exception:
                            # RuntimeState 可在精确版本不匹配时先持久化
                            # MODEL_VERSION_MISMATCH 再抛错；此处不得用笼统
                            # OCR_INIT_FAILED 覆盖它。若 context 未落 failed，保留
                            # 异常暴露装配 bug。
                            if not await _reject_failed_warmup_runtime(
                                engine_manager,
                                runtime_provider,
                            ):
                                raise
                            logger.error(
                                "runtime 拒绝 ready 状态，已保留其稳定 failed code",
                            )
                            return
                    logger.info("默认 OCR 引擎预热完成")
                    if runtime_context is not None:
                        await _monitor_production_ocr_runtime(
                            engine_manager,
                            runtime_context,
                        )

                warmup_task = asyncio.create_task(_warmup_default_engine())

            # 初始化持久化层
            db = TaskDatabase(config.db_path)
            await db.initialize()

            manager = TaskManager(
                pipeline,
                scheduler=scheduler,
                db=db,
                storage=app_storage,
            )
            # 把 DB 里历史任务装回内存：让 GET /tasks/{id} / results /
            # files-index 等同步路由在重启后仍能命中（不然 sidebar 列得到、
            # 详情页打不开）。失败不阻断启动。
            try:
                await manager.load_persisted_tasks()
            except Exception:
                if production:
                    logger.warning(
                        "production task restore failed: "
                        "code=TASK_RESTORE_FAILED",
                    )
                else:
                    logger.warning(
                        "从 DB 装回历史任务失败（不影响新任务）",
                        exc_info=True,
                    )
            set_task_manager(manager)
            app.state.task_manager = manager
            if library:
                await library.preparations.start(manager)
            app.state.engine_manager = engine_manager
            app.state.scheduler = scheduler
            app.state.db = db
            # 开发入口保留一键安装；不可变 production prefix 不创建
            # pip/spacy 子进程管理面，路由会稳定返回 NER_SETUP_UNAVAILABLE。
            ner_setup = None if production else NERSetupManager()
            app.state.ner_setup = ner_setup

            # 启动上传会话清理后台任务：provider 从 TaskManager 收集活跃
            # 任务的 image_dir，清理循环据此跳过仍被引用的 upload_dir，避免
            # 预览原图在 TTL 到期后被 rmtree 擦掉（烂图 bug）。
            cleanup_task = await start_cleanup_task(
                upload_runtime,
                manager.collect_referenced_image_dirs,
            )
            startup_complete.set()
            if engine_manager is None and runtime_context is not None:
                component_name = _runtime_component_name(config.ocr.model)
                _runtime_method(runtime_context, "mark_ready")(
                    component_name,
                    _runtime_versions(engine),
                )
            # 让已经完成的轻量预热有机会在 lifespan 进入服务阶段前落状态；
            # 真正耗时的 OCR 初始化仍在后台执行，readiness 保持 starting。
            await asyncio.sleep(0)
        except Exception:
            _log_startup_failure(
                production,
                "服务启动段初始化失败，回滚已创建资源",
            )
            # routes.py 仍处于 TaskManager setter 迁移期；启动后半段失败时不能把
            # 已关闭/半初始化 manager 泄漏给下一次 create_app 或测试 client。
            set_task_manager(None)
            rollback_failures = []
            if library:
                await _run_shutdown_step(
                    "LIBRARY", library.shutdown(), rollback_failures,
                    production=production, timeout_seconds=lifecycle_timeout,
                    failure_code=_RUNTIME_START_FAILED,
                )
            await _run_shutdown_step(
                "OCR_WARMUP_TASK",
                _cancel_lifecycle_task(warmup_task),
                rollback_failures,
                production=production,
                timeout_seconds=lifecycle_timeout,
                failure_code=_RUNTIME_START_FAILED,
            )
            await _run_shutdown_step(
                "UPLOAD_CLEANUP_TASK",
                _cancel_lifecycle_task(cleanup_task),
                rollback_failures,
                production=production,
                timeout_seconds=lifecycle_timeout,
                failure_code=_RUNTIME_START_FAILED,
            )
            await _run_shutdown_step(
                "PIPELINE",
                pipeline.shutdown(),
                rollback_failures,
                production=production,
                timeout_seconds=lifecycle_timeout,
                failure_code=_RUNTIME_START_FAILED,
            )
            if db is not None:
                await _run_shutdown_step(
                    "TASK_DATABASE",
                    db.close(),
                    rollback_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                    failure_code=_RUNTIME_START_FAILED,
                )
            if production:
                raise RuntimeError(_RUNTIME_START_FAILED) from None
            raise

        try:
            yield
        finally:
            shutdown_failures: list[BaseException] = []

            async def _stop_warmup_task() -> None:
                await _cancel_lifecycle_task(warmup_task)

            async def _stop_upload_cleanup_task() -> None:
                await _cancel_lifecycle_task(cleanup_task)

            async def _stop_ner_setup() -> None:
                if ner_setup is not None:
                    await ner_setup.shutdown()

            async def _mark_runtime_stopping() -> None:
                if runtime_context is None:
                    return
                method = _runtime_method(runtime_context, "mark_stopping")
                method()

            try:
                await _run_shutdown_step(
                    "RUNTIME_STATE",
                    _mark_runtime_stopping(),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )

                if library:
                    await _run_shutdown_step(
                        "LIBRARY", library.shutdown(), shutdown_failures,
                        production=production, timeout_seconds=lifecycle_timeout,
                    )
                # 取消未完成的预热任务
                await _run_shutdown_step(
                    "OCR_WARMUP_TASK",
                    _stop_warmup_task(),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )

                # 取消运行中的 NER 一键安装子进程（cancel+await+killpg，避免孤儿 pip）
                await _run_shutdown_step(
                    "NER_SETUP_MANAGER",
                    _stop_ner_setup(),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )

                # 先 cancel 运行中的 OCR 任务，避免它们与 pipeline.shutdown 并发
                # 抢占 worker stdin/stdout（会导致 StreamReader 冲突或长时间阻塞）
                await _run_shutdown_step(
                    "TASK_MANAGER",
                    manager.shutdown(),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )

                # 取消上传会话清理循环：必须 await，否则 CancelledError 可能
                # 在 event loop 关闭后才抛出，产生 "Task was destroyed but it
                # is pending!" 警告或残留 shutil 操作。
                await _run_shutdown_step(
                    "UPLOAD_CLEANUP_TASK",
                    _stop_upload_cleanup_task(),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )
                # 跳过仍被任务引用的 upload_dir：否则重启时把已持久化任务的源图擦掉，
                # resume/retry 对空目录跑、源图预览 404（与 TTL 清理同一引用跳过策略）。
                await _run_shutdown_step(
                    "REFERENCED_UPLOADS",
                    _cleanup_referenced_sessions(
                        manager,
                        upload_runtime,
                        production=production,
                    ),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )
                await _run_shutdown_step(
                    "PIPELINE",
                    pipeline.shutdown(),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )
                await _run_shutdown_step(
                    "TASK_DATABASE",
                    db.close(),
                    shutdown_failures,
                    production=production,
                    timeout_seconds=lifecycle_timeout,
                )
            finally:
                # 无论上传/管线/DB 哪一步关闭失败，都不能保留指向已关闭
                # app 的全局 manager。
                set_task_manager(None)
            if shutdown_failures:
                # 保持既有 lifespan 语义：关闭失败会向调用方传播。选择首个失败，
                # 既保留最早根因，也避免 ExceptionGroup 改变现有异常契约。
                if production:
                    raise RuntimeError(_RUNTIME_SHUTDOWN_FAILED) from None
                raise shutdown_failures[0]

    app = FastAPI(
        title="DocRestore",
        version=pkg_version("docrestore"),
        lifespan=lifespan,
        redirect_slashes=False,
    )
    app.state.storage = app_storage
    app.state.upload_runtime = upload_runtime
    app.state.production = production
    app.state.runtime_context = runtime_context
    app.state.pending_lifecycle_operations = _PENDING_LIFECYCLE_OPERATIONS
    # 业务异常 → {code, detail, params} 响应体，前端按 code 走 i18n
    app.add_exception_handler(
        ApiBusinessError,
        api_business_error_handler,  # type: ignore[arg-type]
    )
    # CORS 默认不挂（最严格：浏览器跨源被拦）。确有跨源场景用
    # DOCRESTORE_CORS_ORIGINS（逗号分隔 allowlist）显式放行。
    cors_origins = [
        origin.strip()
        for origin in os.environ.get("DOCRESTORE_CORS_ORIGINS", "").split(",")
        if origin.strip()
    ]
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        logger.info("CORS allowlist 已启用: %s", cors_origins)
    _auth_deps = [Depends(require_auth)]
    app.include_router(router, prefix="/api/v1", dependencies=_auth_deps)
    if library_settings:
        app.include_router(library_router, prefix="/api/v1")
    app.include_router(
        upload_router,
        prefix="/api/v1",
        dependencies=_auth_deps,
    )
    if runtime_provider is not None:
        app.include_router(
            create_runtime_router(runtime_provider),
            prefix="/api/v1",
            dependencies=_auth_deps,
        )
    # WebSocket 路由单独注册，不挂 HTTPBearer 认证（WS 用 require_auth_ws）
    app.include_router(ws_router, prefix="/api/v1")
    # 存活探针同样不挂鉴权：供启动脚本就绪探测 + 外部监控，避免打鉴权端点刷 401
    app.include_router(health_router, prefix="/api/v1")
    # 必须最后挂载：已知 API/OpenAPI/WS 优先；ProductionSPA 自身还会拒绝
    # 未知 /api/**，避免 extensionless catch-all 把后端 404 伪装成 index.html。
    if spa_app is not None:
        app.mount("/", spa_app, name="frontend")
    return app
