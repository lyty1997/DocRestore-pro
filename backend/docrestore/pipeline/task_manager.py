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

"""任务生命周期管理（内存 + SQLite 混合存储）"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import traceback
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Coroutine, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from docrestore.llm.credentials import refill_api_key_from_env
from docrestore.models import PipelineResult, TaskProgress
from docrestore.output.exporters import clear_export_caches
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME
from docrestore.output.doc_meta_sidecar import with_entity_check_notice
from docrestore.pipeline.config import (
    CodeRestoreConfig,
    LLMConfig,
    OCRConfig,
    OCR_REUSABLE_TASK_FIELDS,
    PIIConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.pipeline import (
    Pipeline, PrivateProcessingFailure, PrivateValidationFailure,
)
from docrestore.pipeline.quality_report import (
    PRIVATE_OUTPUT_CONFLICT,
    PRIVATE_REUSE_CONFLICTS,
    validate_private_output_tree,
)
from docrestore.pipeline.scheduler import PipelineScheduler
from docrestore.privacy.sanitization import (
    opaque_text_metadata,
    stable_failure_summary,
)
from docrestore.storage.base import (
    StorageArea,
    StorageError,
    StorageKeyInvalidError,
    StorageKeyNotFoundError,
    make_key,
)
from docrestore.storage.local import LocalFileSystemStorage, default_roots
from docrestore.supervisor.base import ProcessTerminationError
from docrestore.utils.async_lifecycle import finish_before_cancel

from docrestore.persistence.database import TaskListItem, TaskListResult

if TYPE_CHECKING:
    from docrestore.persistence.database import TaskDatabase

logger = logging.getLogger(__name__)

#: task_id 生成碰撞重试上限（#26）：8 位 hex 熵有限，命中现有任务即重生成，
#: 连续超过该次数才退到 12 位 id 兜底，绝不无声覆盖旧任务。
_MAX_TASK_ID_ATTEMPTS = 8

#: shutdown 后台协程 drain 的最大轮次（#30 U1）。被 cancel 的 run_task 在其
#: CancelledError handler 里经 publish_progress→spawn_background 可能派生一轮新的
#: 广播 task；正常一轮即收敛，多轮是防御性上界，超过则告警而非无限循环。
_MAX_SHUTDOWN_DRAIN_ROUNDS = 5

# 取消属于用户主动状态转换，不包含第三方异常、路径或正文，可保持现有 UX；
# 其它 production task.error 一律转稳定码 + 不可逆摘要。
_PUBLIC_TASK_ERRORS = frozenset({"任务取消", "用户取消", ProcessTerminationError.code})


class TaskStatus(Enum):
    """任务状态"""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


#: 终态集合：到达后不可再转换（cancel/complete/fail 多路并发的单一真相源，issue #12）
_TERMINAL_STATUSES = frozenset({TaskStatus.COMPLETED, TaskStatus.FAILED})


@dataclass
class Task:
    """任务记录。

    llm/ocr/pii/code 为本次任务的完整 Config 快照：
    - 新任务在创建时固定有效 pii，历史记录缺失时按启用处理
    - 其他配置为 None → pipeline 使用默认配置
    - 非空 → 上游（API 层）合成的完整 Config，下游直接使用、不再合并
    """

    task_id: str
    status: TaskStatus
    image_dir: str
    output_dir: str
    llm: LLMConfig | None = None
    ocr: OCRConfig | None = None
    pii: PIIConfig | None = None
    code: CodeRestoreConfig | None = None
    ppt: PowerPointRestoreConfig | None = None
    progress: TaskProgress | None = None
    results: list[PipelineResult] = field(default_factory=list)
    error: str | None = None
    created_at: datetime = field(default_factory=datetime.now)
    output_superseded: bool = False
    excluded_outputs: set[str] = field(default_factory=set)
    output_claimed: bool = True
    registration: asyncio.Task[None] | None = field(default=None, repr=False)
    registration_failed: bool = False

    @property
    def result(self) -> PipelineResult | None:
        """兼容属性：返回第一份结果。"""
        return self.results[0] if self.results else None

    def code_directories(self) -> set[str]:
        """只有代码管线写入分册汇总。即使请求了代码模式，PPTX 也可能走直解析。"""
        return {
            result.doc_dir for result in self.results
            if not result.error
            and any(w.code == "code_files_summary" for w in result.warnings)
        }


def _overlaps(first: str | None, second: str | None) -> bool:
    """Storage key 已规范化，按目录段比较，避免把 leaf2 误判为 leaf 的子目录。"""
    return first is not None and second is not None and (
        first == second
        or first.startswith(second + "/") or second.startswith(first + "/")
    )


def _occupied(prefix: str | None, held: Iterable[str]) -> bool:
    return any(_overlaps(prefix, other) for other in held)


@dataclass
class _OutputPeers:
    newer: set[str] = field(default_factory=set)
    superseded: tuple[str, ...] = ()
    nested: tuple[tuple[str, str], ...] = ()

    def mark(self, tasks: dict[str, Task]) -> None:
        for key in self.superseded:
            if old := tasks.get(key):
                old.output_superseded = True
        for key, prefix in self.nested:
            if old := tasks.get(key):
                old.excluded_outputs.add(prefix)


def _norm_dir(path: str) -> str:
    """归一化目录路径用于引用比较（纯字符串，不触碰 FS）。

    resume 复用 output_dir 时子任务拿到与父任务逐字符相同的路径串，普通相等即可
    命中；这里再用 ``os.path.normpath`` 收敛冗余分隔符/``.``/``..``，避免形态差异
    导致共享目录护栏漏判。不做 ``resolve()``（会触发 FS/符号链接解析，且引入 IO）。
    """
    return os.path.normpath(path)


class OutputDirectoryBusyError(RuntimeError):
    """显式复用的 output_dir 正被其它生命周期操作占用。"""

    def __init__(self, output_dir: str, operation: str) -> None:
        self.output_dir = output_dir
        self.operation = operation
        super().__init__(
            f"输出目录正在{operation}，暂不能复用: {output_dir}",
        )


class OutputOwnershipUnavailable(OutputDirectoryBusyError):
    """无法查全输出目录的持有人，保留原记录和文件供重试。"""


class OutputDirectoryDeletingError(OutputDirectoryBusyError):
    """显式复用的 output_dir 正在删除。"""

    def __init__(self, output_dir: str) -> None:
        super().__init__(output_dir, "删除")


async def _read_text_or_empty(
    storage: LocalFileSystemStorage,
    path: Path,
    output_prefix: str,
    *,
    production_runtime: bool = False,
) -> str:
    """经 Storage 读取当前任务 prefix 内的 UTF-8 文本；失败返回空串。"""
    log_path = (
        opaque_text_metadata(str(path))
        if production_runtime
        else str(path)
    )
    try:
        key = storage.key_for_path(StorageArea.OUTPUTS, path)
        if not key.startswith(f"{output_prefix}/"):
            logger.warning(
                "load_persisted_tasks: 拒绝读取其它任务 prefix 的 markdown (%s)",
                log_path,
            )
            return ""
        return (await storage.get_bytes(key)).decode("utf-8")
    except StorageKeyNotFoundError:
        return ""
    except (OSError, StorageError, UnicodeError):
        logger.warning(
            "load_persisted_tasks: 读取 markdown 失败 (%s)", log_path,
        )
        return ""


async def _read_hydration_markdown(
    storage: LocalFileSystemStorage,
    output_path: Path,
    output_prefix: str,
    *,
    production_runtime: bool = False,
) -> str:
    """水合任务结果时读取 markdown：优先带 marker 的预览版 sidecar。

    ``document.md`` 是剥除 page marker 的下载版，水合后直接读它会让前端文档/PPT
    左右同步滚动失去 ``[data-page]`` 锚点。故优先读同目录下的
    ``.document.anchored.md``（含 marker），缺失/空时回退 ``document.md``。
    """
    sidecar = output_path.with_name(ANCHORED_DOCUMENT_FILENAME)
    text = await _read_text_or_empty(
        storage,
        sidecar,
        output_prefix,
        production_runtime=production_runtime,
    )
    if text:
        return text
    return await _read_text_or_empty(
        storage,
        output_path,
        output_prefix,
        production_runtime=production_runtime,
    )


class TaskManager:
    """任务生命周期管理（内存 + SQLite 混合存储）"""

    def __init__(
        self,
        pipeline: Pipeline,
        scheduler: PipelineScheduler | None = None,
        db: TaskDatabase | None = None,
        storage: LocalFileSystemStorage | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._scheduler = scheduler
        self._db = db
        self._storage = storage or LocalFileSystemStorage(default_roots())
        self._tasks: dict[str, Task] = {}
        self._running_tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()
        # 协调集合存 Storage canonical prefix，不存原始路径串。受信根内的软链
        # 别名可能对应同一物理目录；若用 normpath 比较，会绕过共享/删除护栏。
        self._deleting_output_prefixes: set[str] = set()
        self._resuming_output_prefixes: set[str] = set()
        self._active_output_prefixes: set[str] = set()
        self._output_readers: Counter[str] = Counter()
        self._subscribers: dict[str, set[asyncio.Queue[TaskProgress]]] = {}
        self._hydrated_from_db = False
        # 追踪所有 fire-and-forget 的后台协程（DB 持久化 / 进度广播 /
        # 引擎预热等）。shutdown 时统一 cancel + gather，避免残留任务
        # 持续跑或在 event loop 关闭后抛未捕获异常。
        self._background_tasks: set[asyncio.Task[None]] = set()

    @property
    def pipeline(self) -> Pipeline:
        """暴露底层 Pipeline，用于 API 层读取默认 Config 合成请求快照。"""
        return self._pipeline

    @property
    def storage(self) -> LocalFileSystemStorage:
        """任务输出使用的应用级 Storage 实例。"""
        return self._storage

    @property
    def _production_runtime(self) -> bool:
        """是否启用 production 的稳定错误暴露边界。"""
        config = getattr(self._pipeline, "config", None)
        ocr = getattr(config, "ocr", None)
        return isinstance(ocr, OCRConfig) and ocr.production_runtime

    def _log_value(self, value: object) -> str:
        """开发入口保留原值；production 日志只记录进程内 HMAC。"""
        text = str(value)
        return opaque_text_metadata(text) if self._production_runtime else text

    def _error_for_exposure(
        self,
        error: str | None,
        *,
        code: str,
    ) -> str | None:
        """开发入口保留原错误，production 只暴露稳定码与摘要。"""
        if not error or not self._production_runtime:
            return error
        if error in _PUBLIC_TASK_ERRORS:
            return error
        return stable_failure_summary(code, error)

    def _results_for_exposure(
        self,
        results: list[PipelineResult],
    ) -> list[PipelineResult]:
        """复制并净化子文档错误，不改写成功结果和业务产物。"""
        if not self._production_runtime:
            return results
        return [
            replace(
                result,
                error=(
                    self._error_for_exposure(
                        result.error,
                        code="TASK_DOCUMENT_FAILED",
                    )
                    or ""
                ),
            )
            if result.error
            else result
            for result in results
        ]

    def _sanitize_task_errors(self, task: Task) -> Task:
        """保证任何 TaskManager 读取路径都不会绕过 production 边界。"""
        if not self._production_runtime:
            return task
        task.error = self._error_for_exposure(
            task.error,
            code="TASK_FAILED",
        )
        task.results = self._results_for_exposure(task.results)
        return task

    def _output_prefix(self, output_dir: str) -> str:
        """把 SQLite/Task 中的绝对 output_dir 映射为 outputs key 前缀。"""
        return self._storage.key_for_path(
            StorageArea.OUTPUTS, Path(output_dir),
        )

    def _try_output_prefix(self, output_dir: str) -> str | None:
        """尽力把路径映射为 canonical prefix；非法/不可解析路径返回 ``None``。"""
        try:
            return self._output_prefix(output_dir)
        except (OSError, RuntimeError, StorageKeyInvalidError):
            return None

    async def load_persisted_tasks(  # noqa: C901
        self, *, page_size: int = 200,
    ) -> int:
        """从 DB 把全部历史任务装回 ``_tasks`` 内存缓存。

        重启后让 ``GET /tasks/{id}`` / ``/results`` / 代码模式 files-index 等
        同步路由能命中已完成任务，不需要每个 handler 都改成 async DB 回退。
        markdown 内容从磁盘 ``output_path`` 读回；读不到则留空，前端按错误
        分支处理。重复调用幂等（已 hydrate 过 → 直接返回 0）。
        """
        if self._hydrated_from_db or self._db is None:
            return 0

        loaded = 0
        page = 1
        while True:
            try:
                listing = await self._db.list_tasks(
                    page=page, page_size=page_size,
                )
            except Exception as exc:
                if self._production_runtime:
                    logger.error(
                        "load_persisted_tasks: list_tasks 失败: %s",
                        stable_failure_summary("TASK_LIST_LOAD_FAILED", exc),
                    )
                else:
                    logger.exception("load_persisted_tasks: list_tasks 失败")
                break
            for item in listing.tasks:
                if item.task_id in self._tasks:
                    continue
                try:
                    row = await self._db.get_task(item.task_id)
                    if row is None:
                        continue
                    task = Task(
                        task_id=row.task_id,
                        status=TaskStatus(row.status),
                        image_dir=row.image_dir,
                        output_dir=row.output_dir,
                        # api_key 不落库（#37）：水合时从环境回填供 resume 用
                        llm=(
                            refill_api_key_from_env(row.llm)
                            if row.llm is not None
                            else None
                        ),
                        ocr=self.rebind_ocr_for_runtime(row.ocr),
                        pii=row.pii or PIIConfig(enable=True),
                        code=row.code,
                        ppt=row.ppt,
                        error=self._error_for_exposure(
                            row.error,
                            code="TASK_FAILED",
                        ),
                        created_at=datetime.fromisoformat(row.created_at),
                        output_superseded=row.output_superseded,
                        excluded_outputs=row.excluded_outputs,
                        output_claimed=row.output_claimed,
                    )
                except Exception as exc:
                    # 单条行损坏（status 不在枚举 / config JSON 损坏 / 时间格式
                    # 异常）只跳过该任务，不能让它中断整个分页加载、使后续任务
                    # 重启后全部从 UI 消失。
                    if self._production_runtime:
                        logger.error(
                            "load_persisted_tasks: 跳过损坏任务行 (%s): %s",
                            item.task_id,
                            stable_failure_summary(
                                "TASK_ROW_HYDRATE_FAILED", exc,
                            ),
                        )
                    else:
                        logger.exception(
                            "load_persisted_tasks: 跳过损坏任务行 (%s)",
                            item.task_id,
                        )
                    continue
                # 加载结果元信息 + 从磁盘 fallback markdown
                try:
                    rows = await self._db.get_results(item.task_id)
                except Exception as exc:
                    if self._production_runtime:
                        logger.error(
                            "load_persisted_tasks: get_results 失败 (%s): %s",
                            item.task_id,
                            stable_failure_summary(
                                "TASK_RESULTS_LOAD_FAILED", exc,
                            ),
                        )
                    else:
                        logger.exception(
                            "load_persisted_tasks: get_results 失败 (%s)",
                            item.task_id,
                        )
                    rows = []
                for r in rows:
                    output_path = Path(r.output_path)
                    output_prefix = self._try_output_prefix(task.output_dir)
                    markdown = (
                        await _read_hydration_markdown(
                            self._storage,
                            output_path,
                            output_prefix,
                            production_runtime=self._production_runtime,
                        )
                        if not r.error and output_prefix is not None
                        and task.output_claimed and not task.output_superseded
                        and not _occupied(
                            self._try_output_prefix(str(output_path.parent)),
                            task.excluded_outputs,
                        )
                        else ""
                    )
                    task.results.append(PipelineResult(
                        output_path=output_path,
                        markdown=markdown,
                        doc_title=r.doc_title or "",
                        doc_dir=r.doc_dir or "",
                        error=(
                            self._error_for_exposure(
                                r.error,
                                code="TASK_DOCUMENT_FAILED",
                            )
                            or ""
                        ),
                        warnings=list(r.warnings),
                    ))
                self._tasks[task.task_id] = task
                loaded += 1
            if (page * page_size) >= listing.total:
                break
            page += 1

        self._hydrated_from_db = True
        if loaded > 0:
            logger.info(
                "load_persisted_tasks: 从 DB 装回 %d 个历史任务", loaded,
            )
        return loaded

    def spawn_background(
        self,
        coro: Coroutine[object, object, None],
        *,
        name: str = "",
    ) -> asyncio.Task[None]:
        """登记一个后台任务，shutdown 时会统一 cancel + gather。

        所有 fire-and-forget 协程（DB 写入、进度广播、OCR 预热等）都
        应走这里，避免被 GC 掉或在应用关闭后仍在运行。
        """
        task = asyncio.create_task(coro, name=name or None)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def subscriber_count(self, task_id: str) -> int:
        """返回指定任务的订阅者数量（测试/诊断用）。

        说明：
        - 该方法不加锁，仅用于测试断言或诊断日志。
        - 生产逻辑请勿依赖该方法返回的强一致性。
        """
        return len(self._subscribers.get(task_id, set()))

    def _generate_task_id(self) -> str:
        """生成不与现有任务碰撞的 task_id（#26）。

        原实现 ``uuid.uuid4().hex[:8]`` 仅 32 位熵，长期部署累积任务后碰撞不可忽略
        （约 1 万任务 ≈1%）：碰撞时 ``self._tasks[id]=task`` 无声覆盖旧任务内存态，DB
        主键冲突又让新任务的 update/complete 写到旧任务行上，双向串档且无信号。

        ``self._tasks`` 启动时由 ``load_persisted_tasks`` 水合全部 DB 历史任务，故它即
        碰撞池——候选命中即重生成。连续多次碰撞（几乎不可能）则退到 12 位 id 兜底，
        绝不无声覆盖。
        """
        for _ in range(_MAX_TASK_ID_ATTEMPTS):
            candidate = uuid.uuid4().hex[:8]
            if candidate not in self._tasks:
                return candidate
            logger.warning("task_id 碰撞，重新生成: %s", candidate)
        fallback = uuid.uuid4().hex[:12]
        logger.error(
            "task_id 连续碰撞 %d 次，改用 12 位 id 兜底: %s",
            _MAX_TASK_ID_ATTEMPTS, fallback,
        )
        return fallback

    def rebind_ocr_for_runtime(
        self,
        snapshot: OCRConfig | None,
    ) -> OCRConfig | None:
        """用当前 production 基础设施重建历史 OCR 快照。

        开发入口 ``allowed_providers=None`` 保持既有完整快照语义。
        production 只延续显式登记的业务字段；解释器、worker、
        server/model 路径与 provider allowlist 全部取当前 host 默认值。
        """
        default_ocr = getattr(self._pipeline.config, "ocr", None)
        if (
            snapshot is None
            or not isinstance(default_ocr, OCRConfig)
            or default_ocr.allowed_providers is None
        ):
            return snapshot
        reusable = snapshot.model_dump(
            include=set(OCR_REUSABLE_TASK_FIELDS),
            mode="python",
        )
        return default_ocr.model_copy(update=reusable, deep=True)

    def create_task(
        self,
        image_dir: str,
        output_dir: str | None = None,
        llm: LLMConfig | None = None,
        ocr: OCRConfig | None = None,
        pii: PIIConfig | None = None,
        code: CodeRestoreConfig | None = None,
        ppt: PowerPointRestoreConfig | None = None,
    ) -> Task:
        """创建任务，状态为 PENDING。同步返回，DB 写入由后台完成。"""
        task_id = self._generate_task_id()
        if output_dir is None:
            output_key = make_key(
                StorageArea.OUTPUTS, f"docrestore_{task_id}",
            )
            output_dir = str(self._storage.path_for_key(output_key))
        self._require_idle(output_dir, self._try_output_prefix(output_dir))
        ocr = self.rebind_ocr_for_runtime(ocr)
        task = Task(
            task_id=task_id,
            status=TaskStatus.PENDING,
            image_dir=image_dir,
            output_dir=output_dir,
            output_claimed=False,
            llm=llm,
            ocr=ocr,
            pii=(pii or self._pipeline.config.pii).model_copy(deep=True),
            code=code,
            ppt=ppt,
        )
        self._tasks[task_id] = task

        # 异步写 DB（不阻塞创建流程）
        if self._db is not None:
            task.registration = self.spawn_background(
                self._persist_new_task(task),
                name=f"persist-new-task-{task_id}",
            )

        return task

    async def _persist_new_task(self, task: Task) -> None:
        """将新任务写入 DB。"""
        if self._db is None:
            return
        try:
            await self._db.insert_task(
                task_id=task.task_id,
                status=task.status.value,
                image_dir=task.image_dir,
                output_dir=task.output_dir,
                llm=task.llm,
                ocr=task.ocr,
                pii=task.pii,
                code=task.code,
                ppt=task.ppt,
                created_at=task.created_at.isoformat(),
                output_claimed=False,
            )
        except Exception as exc:
            # 保留内存态错误。run_task 等待登记结束，失败时绝不打开输出工作区。
            task.registration_failed = True
            if self._production_runtime:
                error = stable_failure_summary(
                    "TASK_PERSISTENCE_FAILED", exc,
                )
                logger.error(
                    "持久化新任务失败: %s（该任务不会出现在 DB 支撑的任务列表中，"
                    "重启后丢失）: %s",
                    task.task_id,
                    error,
                )
                task.error = error
            else:
                logger.exception(
                    "持久化新任务失败: %s（该任务不会出现在 DB 支撑的任务列表中，"
                    "重启后丢失）", task.task_id,
                )
                task.error = f"任务持久化失败（创建时 DB 写入异常）：{exc}"

    async def subscribe_progress(
        self, task_id: str
    ) -> asyncio.Queue[TaskProgress] | None:
        """订阅指定任务的进度推送。

        返回值：
        - task 不存在 → None
        - task 存在 → 返回一个 `asyncio.Queue(maxsize=1)`，只保留最新进度
        """
        async with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            q: asyncio.Queue[TaskProgress] = asyncio.Queue(maxsize=1)
            self._subscribers.setdefault(task_id, set()).add(q)
            # 立即回灌当前进度快照：终结帧（completed/failed）只 publish 一次、
            # 不缓存，若客户端在其之后才订阅，q.get() 会永久阻塞。这里 seed 一帧
            # 让晚到的订阅者立刻拿到最新状态（含终态）并据此退出。
            if task.progress is not None:
                q.put_nowait(task.progress)
            return q

    async def unsubscribe_progress(
        self, task_id: str, q: asyncio.Queue[TaskProgress]
    ) -> None:
        """取消订阅进度推送，避免资源泄漏。"""
        async with self._lock:
            subs = self._subscribers.get(task_id)
            if subs is None:
                return
            subs.discard(q)
            if not subs:
                self._subscribers.pop(task_id, None)

    def publish_progress(self, task_id: str, progress: TaskProgress) -> None:
        """发布进度快照。

        说明：
        - Pipeline 的 `on_progress` 回调是同步函数，因此这里也保持同步
        - 广播投递由后台 task 完成（队列 maxsize=1，慢客户端不会产生堆积）
        """
        task = self._tasks.get(task_id)
        if task is None:
            return
        task.progress = progress
        if self._subscribers.get(task_id):
            self.spawn_background(
                self._broadcast_progress(task_id, progress),
                name=f"broadcast-progress-{task_id}",
            )

    async def _broadcast_progress(
        self, task_id: str, progress: TaskProgress
    ) -> None:
        """向所有订阅者广播最新进度（背压：只保留最新）。"""
        async with self._lock:
            subs = list(self._subscribers.get(task_id, set()))

        for q in subs:
            with suppress(asyncio.QueueEmpty):
                q.get_nowait()

            with suppress(asyncio.QueueFull):
                q.put_nowait(progress)

    async def _finalize(
        self,
        task_id: str,
        new_status: TaskStatus,
        *,
        results: list[PipelineResult] | None = None,
        error: str | None = None,
    ) -> bool:
        """串行化终态转换（单一真相源，issue #12）。

        cancel_task 与 run_task（成功 / 取消 / 异常）多路并发写终态时，第一个
        到达终态的赢、其余放弃，避免"已取消的任务最终 COMPLETED"或"已完成的
        任务被标 FAILED（结果已落库却显示失败）"。

        已是终态返回 ``False``（本次未生效，调用方应跳过对应持久化/广播）；
        否则在锁内原子应用 status/results/error 并返回 ``True``。
        """
        safe_results = (
            self._results_for_exposure(results)
            if results is not None
            else None
        )
        safe_error = self._error_for_exposure(
            error,
            code="TASK_PROCESSING_FAILED",
        )
        async with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False
            if task.status in _TERMINAL_STATUSES:
                return False
            task.status = new_status
            if safe_results is not None:
                task.results = safe_results
            task.error = safe_error
            return True

    def _require_idle(self, output_dir: str, prefix: str | None) -> None:
        if _occupied(prefix, self._deleting_output_prefixes):
            raise OutputDirectoryDeletingError(output_dir)
        if _occupied(prefix, self._resuming_output_prefixes):
            raise OutputDirectoryBusyError(output_dir, "继续")
        if self._in_use(prefix):
            raise OutputDirectoryBusyError(output_dir, "处理")

    def _in_use(self, prefix: str | None) -> bool:
        return (_occupied(prefix, self._active_output_prefixes)
                or _occupied(prefix, self._output_readers))

    def _pending_outputs(self) -> Iterable[str]:
        """在锁内核对已登记、尚未进入 run_task 的写者。"""
        for task in self._tasks.values():
            if task.status is TaskStatus.PENDING and not task.registration_failed:
                prefix = self._try_output_prefix(task.output_dir)
                if prefix is not None:
                    yield prefix

    async def _claim_output(self, task: Task, peers: _OutputPeers) -> None:
        """已持有工作区占用，先落实新旧归属，再允许转换写入。"""
        # 核对期间任务可能已取消。受 shield 保护的收尾不得再认领目录。
        if task.status is not TaskStatus.PROCESSING:
            raise asyncio.CancelledError
        if peers.newer or task.output_superseded or task.excluded_outputs:
            raise OutputDirectoryBusyError(task.output_dir, "复用")
        if self._db is not None:
            try:
                await self._db.claim_output(
                    task.task_id, task.output_dir, peers.superseded, peers.nested,
                )
            except Exception as exc:
                logger.error("任务输出归属登记失败，错误类型 %s", type(exc).__name__)
                raise OutputOwnershipUnavailable(task.output_dir, "登记") from None
        task.output_claimed = True
        peers.mark(self._tasks)

    async def run_task(  # noqa: C901
        self, task_id: str,
    ) -> None:
        """PENDING → PROCESSING → pipeline.process_tree() → COMPLETED / FAILED"""
        task: Task | None = None
        output_prefix: str | None = None
        output_held = False
        try:
            async with self._lock:
                task = self._tasks.get(task_id)
                if task is None or task.status != TaskStatus.PENDING:
                    return
                output_prefix = self._output_prefix(task.output_dir)
                self._require_idle(task.output_dir, output_prefix)
                self._active_output_prefixes.add(output_prefix)
                output_held = True
                task.status = TaskStatus.PROCESSING

            if task.registration is not None:
                await asyncio.shield(task.registration)
            if task.registration_failed:
                if await self._finalize(task_id, TaskStatus.FAILED, error=task.error):
                    self.publish_progress(task_id, TaskProgress(
                        stage="failed", current=0, total=0, percent=0.0,
                        message="任务持久化失败", message_key="progress.failed",
                    ))
                return
            # 核对阶段只读，允许取消。只保护归属事务与内存同步。
            peers = await self._output_peers(task, output_prefix, include_older=True)
            await finish_before_cancel(self._claim_output(task, peers))
            results = await self._process_in_output_workspace(
                task_id,
                task,
                output_prefix,
            )
            results = self._results_for_exposure(results)

            # process_tree 在 2026-04-21 之后不再对子目录异常 raise，而是把失败
            # 转成 PipelineResult(error=...) 占位。这里按 error 聚合：
            # - 任一失败 → task 整体 FAILED，但 results 保留成功部分供 UI 预览
            # - 全成功 → COMPLETED
            failed_docs = [r for r in results if r.error]
            if failed_docs:
                err_msg = self._summarize_failed_docs(
                    failed_docs, total=len(results),
                )
                logger.warning(
                    "任务 %s 部分失败: %s", task_id, err_msg,
                )
                if await self._finalize(
                    task_id, TaskStatus.FAILED,
                    results=results, error=err_msg,
                ):
                    await self._persist_results(
                        task_id, results, status="failed", error=err_msg,
                    )
                    self.publish_progress(
                        task_id,
                        TaskProgress(
                            stage="failed",
                            current=len(results) - len(failed_docs),
                            total=len(results),
                            percent=0.0,
                            message=err_msg,
                            # err_msg 本身可能来自后端异常（已是英文/中文混合），
                            # 前端用 message_key fallback 到 message 原文即可
                        ),
                    )
                return

            if not await self._finalize(
                task_id, TaskStatus.COMPLETED, results=results,
            ):
                # 已被并发 cancel_task 置为终态 → 不覆盖（单一真相源，issue #12）
                logger.info(
                    "任务 %s 完成时已是终态，跳过 COMPLETED 覆盖", task_id,
                )
                return

            await self._persist_results(
                task_id, results, status="completed",
            )
            # 发送终结进度，让 WS 客户端检测到 completed 状态并退出
            self.publish_progress(
                task_id,
                TaskProgress(
                    stage="completed",
                    current=1,
                    total=1,
                    percent=100.0,
                    message="处理完成",
                    message_key="progress.completed",
                ),
            )
        except asyncio.CancelledError:
            logger.info("任务 %s 被取消（应用关闭或用户取消）", task_id)
            # 串行化置终态：若 cancel_task 已抢先标"用户取消"则不覆盖（issue #12）
            finalized = await self._finalize(
                task_id, TaskStatus.FAILED, error="任务取消",
            )
            try:
                if finalized:
                    await self._persist_status(
                        task_id, "failed", error="任务取消",
                    )
                    self.publish_progress(
                        task_id,
                        TaskProgress(
                            stage="failed",
                            current=0,
                            total=0,
                            percent=0.0,
                            message="任务取消",
                            message_key="progress.cancelled",
                        ),
                    )
            except Exception as cleanup_exc:  # noqa: BLE001 — 关闭阶段不阻断
                if self._production_runtime:
                    logger.debug(
                        "取消后清理未完成: %s",
                        stable_failure_summary(
                            "TASK_CANCEL_CLEANUP_FAILED", cleanup_exc,
                        ),
                    )
                else:
                    logger.debug("取消后清理未完成", exc_info=True)
        except OutputDirectoryBusyError as exc:
            if task is not None:
                # 目录正被另一个生命周期操作占用时不能再向该目录补写 debug 文件。
                await self._handle_unexpected_failure(
                    task_id,
                    task,
                    exc,
                    write_debug=False,
                )
        except Exception as exc:
            if task is not None:
                await self._handle_unexpected_failure(task_id, task, exc)
            else:
                if self._production_runtime:
                    logger.error(
                        "任务 %s 启动前失败: %s",
                        task_id,
                        stable_failure_summary(
                            "TASK_START_FAILED", exc,
                        ),
                    )
                else:
                    logger.exception("任务 %s 启动前失败", task_id)
        finally:
            self._running_tasks.pop(task_id, None)
            if output_held and output_prefix is not None:
                async with self._lock:
                    self._active_output_prefixes.discard(output_prefix)

    async def _process_in_output_workspace(
        self,
        task_id: str,
        task: Task,
        output_prefix: str,
    ) -> list[PipelineResult]:
        """在 Storage 工作区运行 Pipeline，并在所有退出路径收回产物。"""
        def on_progress(progress: TaskProgress) -> None:
            self.publish_progress(task_id, progress)

        gpu_lock = self._scheduler.gpu_lock if self._scheduler else None
        async with self._storage.local_workspace(
            output_prefix,
        ) as output_workspace:
            try:
                results = await self._pipeline.process_tree(
                    image_dir=Path(task.image_dir),
                    output_dir=output_workspace,
                    on_progress=on_progress,
                    llm=task.llm,
                    gpu_lock=gpu_lock,
                    pii=task.pii,
                    ocr=task.ocr,
                    code=task.code,
                    ppt=task.ppt,
                )
            except BaseException:
                # Pipeline 异常/取消时也尽力收回已生成的部分产物；absorb 的
                # 二次失败只留痕，不能覆盖真正的主异常或取消语义。
                absorb_task = self.spawn_background(
                    self._storage.absorb(output_workspace, output_prefix),
                    name=f"absorb-failed-output-{task_id}",
                )
                try:
                    await asyncio.shield(absorb_task)
                except BaseException as absorb_exc:
                    if self._production_runtime:
                        logger.warning(
                            "任务异常后收回部分产物失败: task=%s: %s",
                            task_id,
                            stable_failure_summary(
                                "TASK_OUTPUT_ABSORB_FAILED", absorb_exc,
                            ),
                        )
                    else:
                        logger.warning(
                            "任务异常后收回部分产物失败: task=%s prefix=%s",
                            task_id, output_prefix, exc_info=True,
                        )
                raise
            await self._storage.absorb(output_workspace, output_prefix)
            return results

    async def _handle_unexpected_failure(
        self,
        task_id: str,
        task: Task,
        exc: Exception,
        *,
        write_debug: bool = True,
    ) -> None:
        """run_task 未预期异常收尾：串行化置 FAILED + 持久化 + 广播（issue #12）。

        从 run_task 抽出以降低其圈复杂度；通过 ``_finalize`` 保证并发 cancel
        已置终态时不覆盖。开发入口的 debug traceback 可落盘；production 只保留
        稳定错误码与不可逆摘要。状态/广播仅在本次抢到终态时执行。
        """
        effective_pii = task.pii if task.pii is not None else self._pipeline.config.pii
        private = effective_pii.enable is True
        if isinstance(exc, ProcessTerminationError):
            error_summary = ProcessTerminationError.code
            logger.error("任务 %s 的 OCR 进程终止未确认", task_id)
        elif self._production_runtime:
            error_summary = stable_failure_summary(
                "TASK_PROCESSING_FAILED", exc,
            )
            logger.error(
                "任务 %s 处理失败: %s",
                task_id,
                error_summary,
            )
        elif private:
            if type(exc) in (PrivateProcessingFailure, PrivateValidationFailure):
                error_summary = str(exc)
            elif (type(exc) is ValueError and len(exc.args) == 1
                  and type(exc.args[0]) is str
                  and exc.args[0] in PRIVATE_REUSE_CONFLICTS):
                error_summary = exc.args[0]
            else:
                code = ("TASK_FILE_NOT_FOUND" if type(exc) is FileNotFoundError
                        else "TASK_PROCESSING_FAILED")
                error_summary = stable_failure_summary(code, exc)
            logger.error("任务 %s 处理失败: %s", task_id, error_summary)
        else:
            # 开发入口保留类型 + 截断消息和完整 traceback，便于本地诊断。
            error_summary = f"{type(exc).__name__}: {str(exc)[:200]}"
            logger.exception("任务 %s 处理失败", task_id)

        finalized = await self._finalize(
            task_id, TaskStatus.FAILED, error=error_summary,
        )
        # debug 模式：完整 traceback 落盘到 output_dir/debug/error.txt
        if (
            write_debug
            and task.output_claimed
            and self._pipeline.config.debug
            and not self._production_runtime
            and not private
        ):
            full_tb = traceback.format_exc()
            try:
                debug_key = self._storage.key_for_path(
                    StorageArea.OUTPUTS,
                    Path(task.output_dir) / "debug" / "error.txt",
                )
                await self._storage.put(
                    debug_key, full_tb.encode("utf-8"),
                )
            except Exception:  # noqa: BLE001
                logger.warning("写入 debug/error.txt 失败", exc_info=True)
        if not finalized:
            # 已被并发 cancel_task 置为终态 → 不覆盖状态/广播
            return
        await self._persist_status(task_id, "failed", error=error_summary)
        self.publish_progress(
            task_id,
            TaskProgress(
                stage="failed",
                current=0,
                total=0,
                percent=0.0,
                message="处理失败",
                message_key="progress.failed",
            ),
        )

    async def _persist_status(
        self,
        task_id: str,
        status: str,
        error: str | None = None,
    ) -> None:
        """将状态变更写入 DB。"""
        if self._db is None:
            return
        safe_error = self._error_for_exposure(
            error,
            code="TASK_PROCESSING_FAILED",
        )
        try:
            await self._db.update_status(task_id, status, error=safe_error)
        except Exception as exc:
            if self._production_runtime:
                logger.error(
                    "持久化状态变更失败: %s → %s: %s",
                    task_id,
                    status,
                    stable_failure_summary("TASK_STATUS_PERSIST_FAILED", exc),
                )
            else:
                logger.exception(
                    "持久化状态变更失败: %s → %s", task_id, status,
                )

    async def _persist_results(
        self,
        task_id: str,
        results: list[PipelineResult],
        *,
        status: str,
        error: str | None = None,
    ) -> None:
        """将结果列表持久化到 DB；适用 completed 或 partial-failed 两种终态。

        FAILED 任务保留已成功子文档的 results row，让前端 detail 页能预览
        "10 篇文档，2 篇失败" 的部分成果。失败 doc（markdown 为空）也写入
        以保留 doc_dir 信息，前端根据 error 字段区分状态。
        """
        if self._db is None:
            return
        safe_results = self._results_for_exposure(results)
        safe_error = self._error_for_exposure(
            error,
            code="TASK_PROCESSING_FAILED",
        )
        try:
            rows = [
                (
                    str(r.output_path), r.doc_title, r.doc_dir, r.error,
                    json.dumps(
                        [w.to_dict() for w in r.warnings], ensure_ascii=False,
                    ),
                )
                for r in safe_results
            ]
            # 单事务原子写：状态 + 结果一次 commit，避免两次独立 commit 之间崩溃
            # 留下"completed/failed 但 task_results 为空"的不可恢复终态。
            await self._db.complete_task_with_results(
                task_id, status, rows, error=safe_error,
            )
        except Exception as exc:
            # 落库失败：DB 层 _write_txn 已回滚半开事务（#41 修复），共享连接上不
            # 残留半截事务、不会被后续无关写者的 commit 连带提交（不再跨任务污染）。
            # 此处刻意不上抛也不改写终态——终态已由 _finalize 定稿、results 仍在内存
            # 与 output_dir 磁盘可下载，本会话不受影响；DB 行经回滚保持非终态
            # （processing），重启时 _recover_interrupted 会安全地标记为 failed（可重跑
            # 恢复）。注意：绝不能在这里退化成「只写 failed 状态、不写 results」——那正是
            # complete_task_with_results 要消灭的"终态但零结果"不可恢复态。降级留痕：
            if self._production_runtime:
                logger.error(
                    "结果落库失败，本会话结果仅存内存/磁盘、DB 未更新"
                    "（重启后该任务将恢复为失败需重跑）: %s (status=%s): %s",
                    task_id,
                    status,
                    stable_failure_summary("TASK_RESULT_PERSIST_FAILED", exc),
                )
            else:
                logger.exception(
                    "结果落库失败，本会话结果仅存内存/磁盘、DB 未更新"
                    "（重启后该任务将恢复为失败需重跑）: %s (status=%s)",
                    task_id,
                    status,
                )

    def _summarize_failed_docs(
        self,
        failed: list[PipelineResult],
        *,
        total: int,
    ) -> str:
        """生成 task.error 摘要：'3/5 子文档失败: docA (err1); docB (...)'"""
        if self._production_runtime:
            return stable_failure_summary(
                "TASK_PARTIAL_FAILURE",
                f"failed={len(failed)}; total={total}",
            )
        parts: list[str] = []
        # 只展示前 3 条避免 error 字段过长
        for r in failed[:3]:
            label = r.doc_dir or "(根目录)"
            parts.append(f"{label} ({r.error})")
        suffix = ""
        if len(failed) > 3:
            suffix = f"；另 {len(failed) - 3} 个子目录亦失败"
        return (
            f"{len(failed)}/{total} 子文档失败: "
            + "; ".join(parts)
            + suffix
        )

    def get_task(self, task_id: str) -> Task | None:
        """查询任务状态（仅内存，同步接口保持兼容）。"""
        task = self._tasks.get(task_id)
        return None if task is None else self._sanitize_task_errors(task)

    async def get_task_async(self, task_id: str) -> Task | None:
        """查询任务状态：内存优先，fallback DB。"""
        task = self._tasks.get(task_id)
        if task is not None:
            return self._sanitize_task_errors(task)

        if self._db is None:
            return None

        try:
            row = await self._db.get_task(task_id)
        except Exception as exc:
            if self._production_runtime:
                logger.error(
                    "从 DB 查询任务失败: %s: %s",
                    task_id,
                    stable_failure_summary("TASK_QUERY_FAILED", exc),
                )
            else:
                logger.exception("从 DB 查询任务失败: %s", task_id)
            return None

        if row is None:
            return None

        # 从 DB 重建 Task（不含运行时 progress）
        return Task(
            task_id=row.task_id,
            status=TaskStatus(row.status),
            image_dir=row.image_dir,
            output_dir=row.output_dir,
            # api_key 不落库（#37）：水合时从环境回填供 resume 用
            llm=(
                refill_api_key_from_env(row.llm)
                if row.llm is not None
                else None
            ),
            ocr=self.rebind_ocr_for_runtime(row.ocr),
            pii=row.pii or PIIConfig(enable=True),
            code=row.code,
            ppt=row.ppt,
            error=self._error_for_exposure(
                row.error,
                code="TASK_FAILED",
            ),
            created_at=datetime.fromisoformat(row.created_at),
            output_superseded=row.output_superseded,
            excluded_outputs=row.excluded_outputs,
            output_claimed=row.output_claimed,
        )

    async def list_tasks(
        self,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> TaskListResult:
        """分页查询任务列表。无 DB 时只返回内存中的任务。"""
        if self._db is not None:
            listing = await self._db.list_tasks(
                status=status, page=page, page_size=page_size,
            )
            if not self._production_runtime:
                return listing
            return TaskListResult(
                tasks=[
                    replace(
                        item,
                        error=self._error_for_exposure(
                            item.error,
                            code="TASK_FAILED",
                        ),
                    )
                    for item in listing.tasks
                ],
                total=listing.total,
                page=listing.page,
                page_size=listing.page_size,
            )

        all_tasks = sorted(
            self._tasks.values(),
            key=lambda t: t.created_at,
            reverse=True,
        )
        if status is not None:
            all_tasks = [t for t in all_tasks if t.status.value == status]
        total = len(all_tasks)
        start = (page - 1) * page_size
        items = [
            TaskListItem(
                task_id=t.task_id,
                status=t.status.value,
                image_dir=t.image_dir,
                output_dir=t.output_dir,
                error=self._error_for_exposure(
                    t.error,
                    code="TASK_FAILED",
                ),
                created_at=t.created_at.isoformat(),
                result_count=len(t.results),
            )
            for t in all_tasks[start : start + page_size]
        ]
        return TaskListResult(
            tasks=items, total=total, page=page, page_size=page_size,
        )

    async def delivery_reused(self, task: Task, prefix: str) -> bool:
        """预览、编辑与交付都核对同一份历史撤销和当前占用记录。"""
        return (
            not task.output_claimed or task.output_superseded
            or _occupied(prefix, task.excluded_outputs)
            or bool((await self._output_peers(task, prefix)).newer)
        )

    @asynccontextmanager
    async def hold_result_batch(
        self, task: Task, root: str, leaves: set[str], *, write: bool = False,
    ) -> AsyncIterator[set[str]]:
        """对未撤销的分册一次占用。读者共享，临时冲突整批重试。"""
        async with self._lock:
            busy = (self._active_output_prefixes | self._deleting_output_prefixes
                    | self._resuming_output_prefixes)
            busy.update(self._pending_outputs())
            held = {
                leaf for leaf in leaves
                if (leaf == root or leaf.startswith(root + "/"))
                and not _occupied(leaf, task.excluded_outputs)
            }
            if (not task.output_claimed or task.output_superseded
                    or self.get_task(task.task_id) is not task):
                held.clear()
            if write:
                busy.update(self._output_readers)
            if any(_occupied(leaf, busy) for leaf in held):
                raise OutputDirectoryBusyError(task.output_dir, "处理")
            if write:
                self._active_output_prefixes.update(held)
            else:
                self._output_readers.update(held)
        try:
            newer = (await self._output_peers(task, root)).newer if held else set()
            yield {leaf for leaf in held if not _occupied(leaf, newer)}
        finally:
            # 与同步 create_task 共用事件循环。取消时也不可在释放前挂起。
            if write:
                self._active_output_prefixes.difference_update(held)
            else:
                for leaf in held:
                    self._output_readers[leaf] -= 1
                    if not self._output_readers[leaf]:
                        del self._output_readers[leaf]

    @asynccontextmanager
    async def hold_delivery(
        self, task: Task, directory: Path | None = None, *, write: bool = False,
    ) -> AsyncIterator[None]:
        """读取已交付的快照，或独占编辑。失败任务仅允许访问成功分册。"""
        root = self._output_prefix(task.output_dir)
        prefix = self._output_prefix(str(directory)) if directory else root
        if task.status not in _TERMINAL_STATUSES or (
            task.status == TaskStatus.FAILED and not any(
                not r.error
                and self._try_output_prefix(str(r.output_path.parent)) == prefix
                for r in task.results
            )
        ):
            raise OutputDirectoryBusyError(task.output_dir, "处理")
        async with self.hold_result_batch(task, root, {prefix}, write=write) as owned:
            if prefix not in owned:
                raise OutputDirectoryBusyError(task.output_dir, "复用")
            yield

    async def update_result_markdown(
        self,
        task_id: str,
        result_index: int,
        markdown: str,
    ) -> str | None:
        """更新指定文档的 Markdown 内容并写回磁盘。

        返回 None 表示成功，返回字符串表示错误信息。
        """
        task = self.get_task(task_id)
        if task is None:
            return "任务不存在"

        if task.status != TaskStatus.COMPLETED:
            return "任务未完成，无法编辑"

        if result_index < 0 or result_index >= len(task.results):
            return "文档索引越界"

        result = task.results[result_index]

        # 写 sink 二次守卫（#27/#62）：以注入的 Storage outputs 根为真相源，
        # 并进一步要求 result 仍在当前 task prefix 内。仅校验全局工作根会在自定义
        # Storage 根下注入错配，也会放过 taskA 内软链指向 taskB 的跨任务写入。
        anchored_path = result.output_path.with_name(ANCHORED_DOCUMENT_FILENAME)
        try:
            output_prefix = self._output_prefix(task.output_dir)
            output_key = self._storage.key_for_path(
                StorageArea.OUTPUTS, result.output_path,
            )
            anchored_key = self._storage.key_for_path(
                StorageArea.OUTPUTS, anchored_path,
            )
        except (OSError, RuntimeError, StorageKeyInvalidError):
            logger.warning(
                "拒绝写入越界 result.output_path（不在 Storage 根内）: "
                "task=%s path=%s",
                task_id, self._log_value(result.output_path),
            )
            return "输出路径越界（不在受信工作根下），拒绝写入"
        prefix_marker = f"{output_prefix}/"
        if (
            not output_key.startswith(prefix_marker)
            or not anchored_key.startswith(prefix_marker)
        ):
            logger.warning(
                "拒绝写入其它任务 prefix 下的 result: task=%s path=%s",
                task_id,
                self._log_value(result.output_path),
            )
            return "输出路径越界（不在当前任务目录下），拒绝写入"

        # 经 Storage 写回：document.md 保持前端原样（既有行为，不改归一化）；同时
        # 同步更新带 marker 的 sidecar，避免"已渲染文档有旧 sidecar、编辑后却没
        # 刷新"→ 水合读到旧内容。前端编辑器经 markdownRoundtrip 往返保留 page
        # anchor，故两份通常都含 marker；不含时也只是退化为无锚点，不串内容。
        markdown = with_entity_check_notice(
            markdown, incomplete=result.entity_check_incomplete,
        )
        payload = markdown.encode("utf-8")

        async def save() -> None:
            await self._storage.put(output_key, payload)
            await self._storage.put(anchored_key, payload)
            result.markdown = markdown

        try:
            async with self.hold_delivery(task, result.output_path.parent, write=True):
                await finish_before_cancel(save())
        except OutputOwnershipUnavailable:
            return "输出目录归属核对失败，请稍后重试"
        except OutputDirectoryBusyError:
            return "输出目录已被复用或当前正被占用，无法编辑此结果"

        return None

    # ── 任务管理操作 ────────────────────────────────────

    def register_running_task(
        self, task_id: str, bg: asyncio.Task[None],
    ) -> None:
        """注册后台运行的 asyncio.Task 引用（供取消使用）。"""
        self._running_tasks[task_id] = bg

    def _log_shutdown_failure(
        self,
        bg: asyncio.Task[None],
        failure: BaseException,
    ) -> None:
        """记录 shutdown 子任务异常，并遵守 production 脱敏边界。"""
        if self._production_runtime:
            logger.warning(
                "shutdown 期间任务 %s 抛出非预期异常: %s",
                bg.get_name(),
                stable_failure_summary("TASK_SHUTDOWN_FAILED", failure),
            )
        else:
            logger.warning(
                "shutdown 期间任务 %s 抛出非预期异常",
                bg.get_name(),
                exc_info=failure,
            )

    async def shutdown(self) -> None:
        """服务关闭时调用：cancel 所有运行中任务和后台协程并等待退出。

        必要性：Pipeline.shutdown 会释放 OCR 引擎 stdin/stdout；若此时仍有
        task 协程在 _send_command 里读写 stream，会与 engine.shutdown 并发
        抢占导致协议错乱/阻塞。先在这里统一 cancel + gather 保证串行。

        除了用户任务（_running_tasks），还要清理 fire-and-forget 的后台协程
        （DB 写入、进度广播、OCR 预热等），否则 event loop 关闭后它们会抛
        "got Future <...> attached to a different loop" 或残留运行。
        """
        running = list(self._running_tasks.values())
        if not running and not self._background_tasks:
            return

        if running:
            logger.info(
                "TaskManager.shutdown 取消 %d 个运行中任务", len(running),
            )
            for bg in running:
                bg.cancel()
        # shutdown 期间不会再注册新的运行中任务，可安全清空
        self._running_tasks.clear()

        # 后台协程用多轮 drain 直到收敛（#30 U1）：被 cancel 的 run_task 在其
        # CancelledError handler 里经 publish_progress→spawn_background 会派生新的
        # 广播 task（不在首轮快照内）。原实现 gather 首轮快照后直接 clear，会漏掉
        # 这些新 task（既未 cancel 也未 await）。这里用 seen 去重 + 每轮重采集
        # _background_tasks，bounded 轮次收尾，超限告警不静默。
        seen: set[asyncio.Task[None]] = set()
        pending: list[asyncio.Task[None]] = running + list(
            self._background_tasks,
        )
        for _round in range(_MAX_SHUTDOWN_DRAIN_ROUNDS):
            batch = [t for t in pending if t not in seen]
            if not batch:
                break
            seen.update(batch)
            for bg in batch:
                bg.cancel()
            results = await asyncio.gather(*batch, return_exceptions=True)
            for bg, result in zip(batch, results, strict=True):
                if isinstance(result, BaseException) and not isinstance(
                    result, asyncio.CancelledError,
                ):
                    self._log_shutdown_failure(bg, result)
            # await 期间（cancel handler 内）可能又 spawn 了新的后台 task
            pending = list(self._background_tasks)
        else:
            remaining = [t for t in self._background_tasks if t not in seen]
            if remaining:
                logger.warning(
                    "shutdown drain 达到最大轮次(%d)，仍有 %d 个后台协程未收敛",
                    _MAX_SHUTDOWN_DRAIN_ROUNDS, len(remaining),
                )

        self._background_tasks.clear()

    async def cancel_task(self, task_id: str) -> str | None:
        """取消运行中的任务。

        返回值：
        - None：任务不存在
        - 错误信息字符串：任务不可取消
        - 空字符串：取消成功
        """
        task = await self.get_task_async(task_id)
        if task is None:
            return None

        if task.status not in (TaskStatus.PENDING, TaskStatus.PROCESSING):
            return f"任务状态为 {task.status.value}，无法取消"

        # 取消 asyncio.Task
        bg = self._running_tasks.get(task_id)
        if bg is not None:
            if not bg.cancelling():
                bg.cancel()
            if (task.pii or self._pipeline.config.pii).enable is True:
                # 私有任务确认写者状态后才可发布取消终态；并发取消等待同一任务。
                with suppress(asyncio.CancelledError):
                    await finish_before_cancel(bg)
            self._running_tasks.pop(task_id, None)

        # 串行化置终态：若 run_task 已抢先到终态则不覆盖（单一真相源，issue #12）
        if await self._finalize(
            task_id, TaskStatus.FAILED, error="用户取消",
        ):
            await self._persist_status(task_id, "failed", error="用户取消")
            # 必须显式发终结帧（#43）：cancel 抢赢 _finalize 后，run_task 的
            # CancelledError 分支拿到 finalized=False 会跳过其终结帧；此处不补发，
            # 已订阅的 WS 客户端永收不到终态 → 永久挂起。与 run_task 取消帧一致。
            self.publish_progress(
                task_id,
                TaskProgress(
                    stage="failed",
                    current=0,
                    total=0,
                    percent=0.0,
                    message="用户取消",
                    message_key="progress.cancelled",
                ),
            )
        # 普通任务可能先发布取消终态，返回前仍需等旧工作区收尾。
        if bg is not None:
            with suppress(asyncio.CancelledError):
                await bg
        current = self.get_task(task_id)
        if current is not None and current.status is TaskStatus.COMPLETED:
            return f"任务状态为 {current.status.value}，无法取消"
        return task.error if task.error == ProcessTerminationError.code else ""

    async def delete_task(  # noqa: C901
        self, task_id: str,
    ) -> str | None:
        """删除任务及其产物。

        返回值：
        - None：任务不存在
        - 错误信息字符串：任务不可删除
        - 空字符串：删除成功
        """
        task = await self.get_task_async(task_id)
        if task is None:
            return None

        if task.status in (TaskStatus.PENDING, TaskStatus.PROCESSING):
            return "任务运行中，请先取消"

        if task.registration is not None and not task.registration.cancelled():
            await asyncio.shield(task.registration)
        if task.registration_failed:
            # 未获准写入的内存任务没有目录所有权，也不能删除同 ID 的已有记录。
            self._tasks.pop(task_id, None)
            return ""

        # Storage 删除前二次校验边界（#34 TOCTOU 防御）：以当前注入的
        # Storage outputs 根为真相源，而不是另查全局 DOCRESTORE_WORK_ROOT。
        try:
            output_prefix = self._output_prefix(task.output_dir)
        except (OSError, RuntimeError, StorageKeyInvalidError):
            logger.warning(
                "拒绝删除越界 output_dir（不在 Storage 根下，疑似历史/篡改任务）: "
                "task=%s dir=%s",
                task_id, self._log_value(task.output_dir),
            )
            return (
                "输出目录在受信工作根之外，已拒绝删除以防误删；请检查 "
                "DOCRESTORE_WORK_ROOT 配置或手动清理该目录"
            )

        async with self._lock:
            if _occupied(output_prefix, self._deleting_output_prefixes):
                return "任务正在删除，请稍后"
            if _occupied(output_prefix, self._resuming_output_prefixes):
                return "任务正在继续，暂不能删除"
            if (self._in_use(output_prefix)
                    or _occupied(output_prefix, self._pending_outputs())):
                return "任务仍在处理或收尾，暂不能删除"
            self._deleting_output_prefixes.add(output_prefix)

        try:
            # 共享目录护栏（#20）：检查时排除当前任务，而不是预先摘除记录；
            # 这样 Storage 删除失败时内存/DB 元数据仍完整可见、可重试。
            try:
                peers = await self._output_peers(
                    task, output_prefix, include_older=True,
                ) if task.output_claimed else _OutputPeers()
            except OutputOwnershipUnavailable:
                return "输出目录归属核对失败，请稍后重试"
            if not task.output_claimed:
                logger.info("任务未取得输出归属，仅删记录: task=%s", task_id)
            elif peers.newer or peers.superseded or peers.nested:
                logger.info(
                    "output_dir 仍被其它任务引用（resume 复用），"
                    "跳过 Storage 删除仅删记录: task=%s dir=%s",
                    task_id, self._log_value(task.output_dir),
                )
            else:
                # Storage 先删；失败原样上抛，DB/内存记录保持不变。
                delete_operation = asyncio.create_task(
                    self._storage.delete_prefix(output_prefix),
                    name=f"delete-output-{task_id}",
                )
                try:
                    await asyncio.shield(delete_operation)
                except asyncio.CancelledError as cancel_exc:
                    # LocalFS 的 rmtree 在线程中执行；取消外层 await 不会停线程。
                    # 必须等物理删除结束后才能释放 marker，二次失败只留痕，原取消优先。
                    while not delete_operation.done():
                        try:
                            await asyncio.shield(delete_operation)
                        except asyncio.CancelledError:
                            # 重复 cancel 仍不得提前释放 marker。
                            continue
                        except Exception:  # noqa: BLE001
                            break
                    if not delete_operation.cancelled():
                        try:
                            delete_operation.result()
                        except Exception as exc:  # noqa: BLE001
                            if self._production_runtime:
                                logger.warning(
                                    "删除任务取消后等待 Storage 收尾失败: "
                                    "task=%s: %s",
                                    task_id,
                                    stable_failure_summary(
                                        "TASK_DELETE_CLEANUP_FAILED", exc,
                                    ),
                                )
                            else:
                                logger.warning(
                                    "删除任务取消后等待 Storage 收尾失败: "
                                    "task=%s prefix=%s",
                                    task_id,
                                    output_prefix,
                                    exc_info=True,
                                )
                    raise cancel_exc
                except Exception as exc:
                    if not self._production_runtime:
                        raise
                    error = stable_failure_summary(
                        "TASK_DELETE_STORAGE_FAILED", exc,
                    )
                    logger.error(
                        "从 Storage 删除任务失败: task=%s: %s",
                        task_id,
                        error,
                    )
                    raise RuntimeError(error) from None

            # DB 后删；若失败则内存记录保留。产物可能已删，但重试时幂等
            # delete_prefix 会收敛，不产生重启后复活的幽灵任务。
            if self._db is not None:
                try:
                    if peers.superseded or peers.nested:
                        await self._db.delete_task(
                            task_id, superseded=peers.superseded, nested=peers.nested,
                        )
                    else:
                        await self._db.delete_task(task_id)
                except Exception as exc:  # noqa: BLE001
                    if self._production_runtime:
                        error = stable_failure_summary(
                            "TASK_DELETE_PERSIST_FAILED", exc,
                        )
                        logger.error(
                            "从 DB 删除任务失败: %s: %s",
                            task_id,
                            error,
                        )
                        return error
                    logger.exception("从 DB 删除任务失败: %s", task_id)
                    return f"任务记录删除失败，可能在重启后重现: {exc}"

            async with self._lock:
                peers.mark(self._tasks)
                self._tasks.pop(task_id, None)
            return ""
        finally:
            async with self._lock:
                self._deleting_output_prefixes.discard(output_prefix)

    async def _output_peers(
        self, task: Task, prefix: str, *, include_older: bool = False,
    ) -> _OutputPeers:
        """按目录段核对交叠范围。写入和删除还须知道哪些旧任务受影响。"""
        owners = {
            other.task_id: (other.output_dir, other.created_at.isoformat())
            for other in self._tasks.values()
            if not other.registration_failed and (
                other.output_claimed or other.status not in _TERMINAL_STATUSES
            )
        }
        if self._db is not None:
            try:
                for key, path, created in await self._db.output_owners():
                    owners.setdefault(key, (path, created))
            except Exception as exc:
                logger.warning("核对任务输出归属失败，错误类型 %s", type(exc).__name__)
                raise OutputOwnershipUnavailable(task.output_dir, "核对") from None
        owners.pop(task.task_id, None)
        if not owners:
            return _OutputPeers()

        return await asyncio.to_thread(
            self._classify_owners, owners, task, prefix, include_older,
        )

    def _classify_owners(
        self, owners: dict[str, tuple[str, str]], task: Task, prefix: str,
        include_older: bool,
    ) -> _OutputPeers:
        newer: set[str] = set()
        superseded = []
        nested = []
        current = task.created_at.timestamp()
        for key, (path, created) in owners.items():
            try:
                when = datetime.fromisoformat(created).timestamp()
            except (ValueError, OSError, OverflowError, TypeError):
                # 时间损坏或先后不明时，不能认领共享文件，也不能在删除后归还。
                when = None
            if not include_older and when is not None and when < current:
                continue
            candidate = self._try_output_prefix(path)
            if candidate is None and _norm_dir(path) == _norm_dir(task.output_dir):
                candidate = prefix
            if candidate is None or not _overlaps(candidate, prefix):
                continue
            if when is None or when >= current:
                newer.add(candidate)
            if include_older and (when is None or when <= current):
                if candidate and prefix.startswith(candidate + "/"):
                    nested.append((key, prefix))
                else:
                    superseded.append(key)
        return _OutputPeers(newer, tuple(superseded), tuple(nested))

    async def collect_referenced_image_dirs(self) -> set[str]:
        """返回所有任务（内存 + DB）引用的 image_dir 集合。

        供上传会话清理循环用：cleanup TTL 到期前先过滤掉仍被任务引用的
        upload_dir，避免"历史任务的原图预览"在 1h 后因 rmtree 失效（烂图
        占位）。终态任务（completed / failed）也要包含 —— 用户可能在
        任务完成后回看预览。
        """
        dirs: set[str] = set()
        async with self._lock:
            dirs.update(
                t.image_dir for t in self._tasks.values() if t.image_dir
            )

        if self._db is not None:
            for status in (
                "pending", "processing", "completed", "failed",
            ):
                page = 1
                while True:
                    try:
                        result = await self._db.list_tasks(
                            status=status, page=page, page_size=200,
                        )
                    except Exception:
                        # 不能 break 返回"残缺集合"：少收一个被引用目录会让上传
                        # 清理误删仍在用的 upload_dir（烂图事故）。上抛让调用方按
                        # 保守策略跳过本轮清理（fail-safe 而非 fail-open）。
                        logger.warning(
                            "DB list_tasks 失败 status=%s page=%d，中止引用目录"
                            "收集并上抛，调用方将跳过本轮清理",
                            status, page,
                        )
                        raise
                    dirs.update(
                        t.image_dir for t in result.tasks if t.image_dir
                    )
                    if len(result.tasks) < 200:
                        break
                    page += 1
        return dirs

    async def _collect_cleanup_targets(
        self,
        statuses: list[str],
    ) -> list[str]:
        """收集待清理的 task_id。内存 + DB 合并去重排序。"""
        target_ids: set[str] = set()
        async with self._lock:
            target_ids.update(
                task.task_id
                for task in self._tasks.values()
                if task.status.value in statuses
            )

        if self._db is not None:
            # 分页拿全量（page_size 上限较大，一次尽量拿多）
            for status in statuses:
                page = 1
                while True:
                    result = await self._db.list_tasks(
                        status=status, page=page, page_size=200,
                    )
                    target_ids.update(t.task_id for t in result.tasks)
                    if len(result.tasks) < 200:
                        break
                    page += 1
        return sorted(target_ids)

    async def cleanup_tasks(
        self,
        statuses: list[str],
    ) -> tuple[list[str], list[tuple[str, str]]]:
        """批量清理指定状态的任务及其产物。

        参数：
        - statuses：需要清理的任务状态，仅允许 "completed" / "failed"

        返回：
        - (已删除的 task_id 列表, [(失败的 task_id, 原因)] 列表)

        允许状态外的 status 会被直接忽略（不抛异常），
        调用方应在更外层（API 路由）做入参校验。
        """
        allowed = {TaskStatus.COMPLETED.value, TaskStatus.FAILED.value}
        normalized = [s for s in statuses if s in allowed]
        if not normalized:
            return [], []

        target_ids = await self._collect_cleanup_targets(normalized)

        deleted: list[str] = []
        errors: list[tuple[str, str]] = []
        for tid in target_ids:
            try:
                err = await self.delete_task(tid)
            except Exception as exc:  # noqa: BLE001
                error = (
                    stable_failure_summary("TASK_DELETE_FAILED", exc)
                    if self._production_runtime
                    else str(exc)
                )
                errors.append((tid, error))
                continue
            if err is None:
                errors.append((tid, "任务不存在"))
            elif err:
                errors.append((tid, err))
            else:
                deleted.append(tid)
        return deleted, errors

    async def retry_task(self, task_id: str) -> Task | str | None:
        """重试失败的任务，返回新任务。

        与 resume_task 的区别：不复用原 output_dir（从头跑）。

        返回值：
        - None：原任务不存在
        - 错误信息字符串：原任务不可重试
        - Task：新创建的任务
        """
        task = await self.get_task_async(task_id)
        if task is None:
            return None

        if task.status != TaskStatus.FAILED:
            return f"任务状态为 {task.status.value}，仅失败任务可重试"

        # 用原任务配置创建新任务。代码 / PPT 互斥：code 命中时不再推断 ppt，
        # 避免旧 output_dir 同时残留 files-index.json 与 .rectified/ 时二者都
        # enable（pipeline 调度按 code→ppt 顺序会静默落到代码模式）。
        code, ppt = await self.recovery_modes(task)
        return self.create_task(
            image_dir=task.image_dir,
            llm=task.llm,
            ocr=task.ocr,
            pii=task.pii,
            code=code,
            ppt=ppt,
        )

    async def resume_task(  # noqa: C901
        self, task_id: str,
    ) -> Task | str | None:
        """继续失败任务 — 复用原 output_dir 让 OCR 层缓存命中，跳过已完成图。

        与 retry_task 的唯一区别是保留 output_dir：OCR 引擎 `ocr()` 方法检查
        `{stem}_OCR/result.mmd` 存在就直接 load，所以只有未完成图会真的跑。
        LLM 精修 / PII / dedup 仍会全量重算，断点续只省 OCR 时间。

        返回值：
        - None：原任务不存在
        - 错误信息字符串：原任务不可继续
        - Task：新创建的任务（共享原 output_dir）
        """
        task = await self.get_task_async(task_id)
        if task is None:
            return None

        if task.status != TaskStatus.FAILED:
            return f"任务状态为 {task.status.value}，仅失败任务可继续"

        # 复用持久化 output_dir 前重过当前 Storage 根边界（#62/#34）。
        output_prefix = self._try_output_prefix(task.output_dir)
        if output_prefix is None:
            return "输出目录越界（不在受信工作根下），拒绝续跑"

        # 在触碰复用目录（探测旧模式/清缓存）前登记续跑 reservation。删除方会拒绝
        # 同目录删除；并发双击也只有一个能进入工作区。
        async with self._lock:
            if _occupied(output_prefix, self._deleting_output_prefixes):
                return "输出目录正在删除，请稍后再继续"
            if _occupied(output_prefix, self._resuming_output_prefixes):
                return "该任务已有续跑任务在运行，请勿重复点击继续"
            if self._in_use(output_prefix):
                return "输出目录仍在处理或收尾，请稍后再继续"
            if any(
                t.status in (TaskStatus.PENDING, TaskStatus.PROCESSING)
                and _overlaps(self._try_output_prefix(t.output_dir), output_prefix)
                for t in self._tasks.values()
            ):
                return "该任务已有续跑任务在运行，请勿重复点击继续"
            self._resuming_output_prefixes.add(output_prefix)

        try:
            try:
                if await self.delivery_reused(task, output_prefix):
                    return "未持有完整输出目录，请使用新目录重试"
            except OutputOwnershipUnavailable:
                return "输出目录归属核对失败，请稍后重试"
            async with self._storage.local_workspace(
                output_prefix,
            ) as output_workspace:
                if (task.pii or self._pipeline.config.pii).enable:
                    try:
                        await asyncio.to_thread(
                            validate_private_output_tree, output_workspace,
                        )
                    except (ValueError, OSError):
                        return PRIVATE_OUTPUT_CONFLICT
                code = self._retry_code_config(task, output_workspace)
                ppt = (
                    self._retry_ppt_config(task, output_workspace)
                    if code is None
                    else None
                )
                # #3：续跑复用 output_dir 前清空导出缓存（``.exports/``）。
                await asyncio.to_thread(
                    clear_export_caches, output_workspace,
                )
                await self._storage.absorb(
                    output_workspace, output_prefix,
                )

            async with self._lock:
                if _occupied(output_prefix, self._deleting_output_prefixes):
                    return "输出目录正在删除，请稍后再继续"
                if self._in_use(output_prefix):
                    return "输出目录仍在处理或收尾，请稍后再继续"
                if any(
                    t.status in (TaskStatus.PENDING, TaskStatus.PROCESSING)
                    and _overlaps(self._try_output_prefix(t.output_dir), output_prefix)
                    for t in self._tasks.values()
                ):
                    return "该任务已有续跑任务在运行，请勿重复点击继续"
                # 当前协程持锁，先释放自己的 reservation 再同步建任务；期间没有
                # 其它 delete/create 能插入，create_task 也不会把本协程误判为冲突。
                self._resuming_output_prefixes.discard(output_prefix)
                return self.create_task(
                    image_dir=task.image_dir,
                    output_dir=task.output_dir,  # 关键：复用 → OCR cache 命中
                    llm=task.llm,
                    ocr=task.ocr,
                    pii=task.pii,
                    code=code,
                    ppt=ppt,
                )
        finally:
            async with self._lock:
                self._resuming_output_prefixes.discard(output_prefix)

    async def recovery_modes(
        self,
        task: Task,
    ) -> tuple[CodeRestoreConfig | None, PowerPointRestoreConfig | None]:
        """在 Storage 短工作区内恢复旧任务丢失的 code / ppt 快照。"""
        if task.code is not None:
            return task.code, None
        if task.ppt is not None:
            return None, task.ppt

        try:
            output_prefix = self._output_prefix(task.output_dir)
        except (OSError, RuntimeError, StorageKeyInvalidError):
            # retry 不复用旧 output_dir；历史越界目录不可纳管，也不应为只做
            # 兼容推断而重新放开裸 Path 读取，故安全地跳过旧产物推断。
            logger.warning(
                "旧任务 output_dir 不在 Storage 根内，跳过模式产物推断: "
                "task=%s dir=%s",
                task.task_id, self._log_value(task.output_dir),
            )
            return None, None

        # 重试和路由的 OCR 选项预检也会到这里。无归属的旧目录不得探测。
        try:
            async with self.hold_result_batch(
                task, output_prefix, {output_prefix},
            ) as owned:
                # 不能用 local_workspace 物化一个已经不存在的旧目录。
                if not owned or not await self._storage.list_keys(output_prefix):
                    return None, None
                async with self._storage.local_workspace(output_prefix) as workspace:
                    code = self._retry_code_config(task, workspace)
                    ppt = (self._retry_ppt_config(task, workspace)
                           if code is None else None)
                    return code, ppt
        except OutputDirectoryBusyError:
            return None, None

    @staticmethod
    def _retry_code_config(
        task: Task,
        output_workspace: Path,
    ) -> CodeRestoreConfig | None:
        """重试/继续时恢复代码模式配置。

        正常路径直接沿用 ``task.code``。兼容旧 bug：历史 retry/resume 任务可能
        丢失 code 快照但 output_dir 已有代码模式产物，此时补一个最小 code 配置，
        让后续重试继续走代码分支。
        """
        if task.code is not None:
            return task.code

        if (
            (output_workspace / "files-index.json").exists()
            or (output_workspace / "files").is_dir()
        ):
            return CodeRestoreConfig(enable=True)
        return None

    @staticmethod
    def _retry_ppt_config(
        task: Task,
        output_workspace: Path,
    ) -> PowerPointRestoreConfig | None:
        """重试/继续时恢复 PPT 模式配置（对称于 ``_retry_code_config``）。

        正常路径直接沿用 ``task.ppt``——mode 已随任务持久化在 DB，post-fix 任务
        恒非 None，不走下面的产物推断。兼容旧 bug：历史 retry/resume 曾不转发
        ppt，产生 ppt 快照丢失但 output_dir 已有 PPT 产物的任务；此时若 output_dir
        存在透视矫正产物目录（``.rectified/``，PPT 分支独有），补一个最小 ppt 配置
        让重试继续走 PPT 分支，而不是静默退回文档模式（命中时打 info 日志）。

        局限（仅影响丢失 ppt 快照的旧任务）：``.rectified/`` 只在 ``rectify=True``
        且至少一页成功检测到四边形并落盘后才创建，且这里只认默认目录名；旧任务若
        ``rectify=False`` 或所有页都回退原图，则无此目录、无法判定，仍退回文档模式。
        新任务靠持久化的 ``task.ppt`` 恒命中正常路径，不受此局限影响。
        """
        if task.ppt is not None:
            return task.ppt

        rectify_dir = PowerPointRestoreConfig().rectify_debug_dir
        if (output_workspace / rectify_dir).is_dir():
            logger.info(
                "任务 %s 丢失 ppt 快照，依据 %s/ 产物推断回 PPT 模式重试",
                task.task_id, rectify_dir,
            )
            return PowerPointRestoreConfig(enable=True)
        return None
