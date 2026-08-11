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

"""FastAPI 应用创建 + 生命周期管理"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager

from importlib.metadata import version as pkg_version

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from docrestore.api.auth import (
    configure_auth_from_env,
    enforce_bind_safety,
    require_auth,
)
from docrestore.api.errors import (
    ApiBusinessError,
    api_business_error_handler,
)
from docrestore.api.log_redaction import install_access_log_redaction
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


def _detect_conda_python(env_name: str) -> str:
    """自动检测 conda 环境的 python 路径。"""
    conda_bin = shutil.which("conda")
    if not conda_bin:
        return ""
    try:
        result = subprocess.run(  # noqa: S603 — conda_bin 来自 shutil.which，可信
            [conda_bin, "run", "-n", env_name, "which", "python"],
            capture_output=True, text=True,
            timeout=_CONDA_DETECT_TIMEOUT_SECONDS,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        logger.debug(
            "conda 探测 python 失败（env=%s 名错/损坏？）rc=%d: %s",
            env_name, result.returncode, result.stderr.strip(),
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
        config.ocr.paddle_server_url = (
            config.ocr.build_default_paddle_server_url()
        )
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
) -> None:
    """shutdown 时清理上传会话；收集引用目录失败则跳过清理（保守防误删）。

    ``collect_referenced_image_dirs`` 在 DB 查询失败时上抛（fail-safe）：此时
    引用集合不可信，宁可残留 upload_dir 也不照删，避免误删仍被任务引用的源图。
    """
    try:
        referenced = await manager.collect_referenced_image_dirs()
    except Exception:
        logger.exception(
            "收集引用 upload_dir 失败，跳过 shutdown 清理以防误删",
        )
        return
    await cleanup_all_sessions(runtime, referenced)


async def _run_shutdown_step(
    name: str,
    operation: Awaitable[None],
    failures: list[BaseException],
) -> None:
    """执行单个关闭步骤；记录失败但不阻断后续资源释放。"""
    try:
        await operation
    except BaseException as exc:
        logger.error(
            "关闭步骤失败，继续执行后续资源释放: %s",
            name,
            exc_info=True,
        )
        failures.append(exc)


def create_app(  # noqa: C901
    config: PipelineConfig | None = None,
    *,
    storage: LocalFileSystemStorage | None = None,
) -> FastAPI:
    """创建 FastAPI 应用。

    config 为 None 时使用默认配置。storage 仅用于测试/嵌入式注入；未提供时，
    每个 app 创建一个跟随 ``DOCRESTORE_WORK_ROOT`` 的本地实现。
    OCR 引擎优先通过 app.state.ocr_engine 注入，
    否则根据 config.ocr.model 自动创建。
    """
    if config is None:
        config = PipelineConfig()
    app_storage = storage or LocalFileSystemStorage(default_roots())
    upload_runtime = UploadRuntime(app_storage)

    # 访问日志脱敏：抹掉请求行 query string 里的明文 token（?token=...）。须在 app
    # 早期安装；uvicorn 已先 configure_logging 配好 uvicorn.access logger（幂等）。
    install_access_log_redaction()

    _auto_configure_paddle(config)
    _auto_configure_deepseek(config)
    _auto_configure_ocr_acceleration(config)
    _auto_configure_llm(config)
    # 鉴权 fail-closed：显式 token / insecure 逃生口 / 默认自动生成持久 token
    configure_auth_from_env()
    # insecure 无鉴权模式禁止绑定非环回地址（bind host 由 start.sh 导出）
    enforce_bind_safety()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: C901
        """启动时初始化 Pipeline + Scheduler，关闭时释放资源

        本函数是启动/关闭资源编排的单一入口，分支多但顺序被 concurrency 规范约束
        （见各 await 注释），拆分会打散关键的 shutdown 顺序，故整体豁免 C901。
        """
        # 上次意外退出（kill -9 / OOM）可能留下 paddleocr genai_server 孤儿
        # 进程（含 vLLM EngineCore 占 GPU 显存），启动前扫描清理
        stale = await asyncio.to_thread(cleanup_stale_ppocr_servers)
        if stale:
            logger.warning(
                "启动前清理了 %d 个残留 ppocr-server 进程组: %s",
                len(stale), stale,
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
            engine_manager = EngineManager(config.ocr, scheduler.gpu_lock)
            pipeline.set_engine_manager(engine_manager)

        try:
            await pipeline.initialize()
        except Exception:
            logger.exception("Pipeline 初始化失败")
            await pipeline.shutdown()
            raise

        # pipeline.initialize() 之后到 yield 之间的启动段（预热 task / db /
        # 清理循环）此前无 try/finally 保护：任一步抛异常时 warmup_task 不被 cancel、
        # pipeline 不 shutdown、db 不 close，泄漏资源（#30 U5）。这里用 None 占位 +
        # except 里逐个 None-guard 回滚已创建资源后再上抛。
        warmup_task: asyncio.Task[None] | None = None
        db: TaskDatabase | None = None
        cleanup_task: asyncio.Task[None] | None = None
        try:
            # 后台预热默认 OCR 引擎（尽力而为，不阻塞服务启动）
            if engine_manager is not None:

                async def _warmup_default_engine() -> None:
                    try:
                        logger.info(
                            "后台预热默认 OCR 引擎: %s (GPU %s)",
                            config.ocr.model, config.ocr.gpu_id,
                        )
                        await engine_manager.ensure()
                        logger.info("默认 OCR 引擎预热完成")
                    except Exception:
                        logger.warning(
                            "默认 OCR 引擎预热失败（不影响服务）",
                            exc_info=True,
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
                logger.warning(
                    "从 DB 装回历史任务失败（不影响新任务）", exc_info=True,
                )
            set_task_manager(manager)
            app.state.task_manager = manager
            app.state.engine_manager = engine_manager
            app.state.scheduler = scheduler
            app.state.db = db
            # 本地 NER 一键安装管理器（POST /ner/setup 驱动；shutdown 时 cancel 子进程）
            ner_setup = NERSetupManager()
            app.state.ner_setup = ner_setup

            # 启动上传会话清理后台任务：provider 从 TaskManager 收集活跃
            # 任务的 image_dir，清理循环据此跳过仍被引用的 upload_dir，避免
            # 预览原图在 TTL 到期后被 rmtree 擦掉（烂图 bug）。
            cleanup_task = await start_cleanup_task(
                upload_runtime,
                manager.collect_referenced_image_dirs,
            )
        except Exception:
            logger.exception("服务启动段初始化失败，回滚已创建资源")
            # routes.py 仍处于 TaskManager setter 迁移期；启动后半段失败时不能把
            # 已关闭/半初始化 manager 泄漏给下一次 create_app 或测试 client。
            set_task_manager(None)
            if warmup_task is not None and not warmup_task.done():
                warmup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await warmup_task
            if cleanup_task is not None:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cleanup_task
            await pipeline.shutdown()
            if db is not None:
                await db.close()
            raise

        try:
            yield
        finally:
            shutdown_failures: list[BaseException] = []

            async def _stop_warmup_task() -> None:
                if warmup_task is not None and not warmup_task.done():
                    warmup_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await warmup_task

            async def _stop_upload_cleanup_task() -> None:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cleanup_task

            try:
                # 取消未完成的预热任务
                await _run_shutdown_step(
                    "OCR 预热任务",
                    _stop_warmup_task(),
                    shutdown_failures,
                )

                # 取消运行中的 NER 一键安装子进程（cancel+await+killpg，避免孤儿 pip）
                await _run_shutdown_step(
                    "NER 安装管理器",
                    ner_setup.shutdown(),
                    shutdown_failures,
                )

                # 先 cancel 运行中的 OCR 任务，避免它们与 pipeline.shutdown 并发
                # 抢占 worker stdin/stdout（会导致 StreamReader 冲突或长时间阻塞）
                await _run_shutdown_step(
                    "任务管理器",
                    manager.shutdown(),
                    shutdown_failures,
                )

                # 取消上传会话清理循环：必须 await，否则 CancelledError 可能
                # 在 event loop 关闭后才抛出，产生 "Task was destroyed but it
                # is pending!" 警告或残留 shutil 操作。
                await _run_shutdown_step(
                    "上传会话清理循环",
                    _stop_upload_cleanup_task(),
                    shutdown_failures,
                )
                # 跳过仍被任务引用的 upload_dir：否则重启时把已持久化任务的源图擦掉，
                # resume/retry 对空目录跑、源图预览 404（与 TTL 清理同一引用跳过策略）。
                await _run_shutdown_step(
                    "引用上传会话",
                    _cleanup_referenced_sessions(manager, upload_runtime),
                    shutdown_failures,
                )
                await _run_shutdown_step(
                    "Pipeline",
                    pipeline.shutdown(),
                    shutdown_failures,
                )
                await _run_shutdown_step(
                    "任务数据库",
                    db.close(),
                    shutdown_failures,
                )
            finally:
                # 无论上传/管线/DB 哪一步关闭失败，都不能保留指向已关闭
                # app 的全局 manager。
                set_task_manager(None)
            if shutdown_failures:
                # 保持既有 lifespan 语义：关闭失败会向调用方传播。选择首个失败，
                # 既保留最早根因，也避免 ExceptionGroup 改变现有异常契约。
                raise shutdown_failures[0]

    app = FastAPI(
        title="DocRestore",
        version=pkg_version("docrestore"),
        lifespan=lifespan,
        redirect_slashes=False,
    )
    app.state.storage = app_storage
    app.state.upload_runtime = upload_runtime
    # 业务异常 → {code, detail, params} 响应体，前端按 code 走 i18n
    app.add_exception_handler(
        ApiBusinessError, api_business_error_handler,  # type: ignore[arg-type]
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
    app.include_router(
        upload_router, prefix="/api/v1", dependencies=_auth_deps,
    )
    # WebSocket 路由单独注册，不挂 HTTPBearer 认证（WS 用 require_auth_ws）
    app.include_router(ws_router, prefix="/api/v1")
    # 存活探针同样不挂鉴权：供启动脚本就绪探测 + 外部监控，避免打鉴权端点刷 401
    app.include_router(health_router, prefix="/api/v1")
    return app
