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
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from docrestore.llm.credentials import refill_api_key_from_env
from docrestore.models import PipelineResult, PipelineWarning, TaskProgress
from docrestore.output.exporters import clear_export_caches
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME, aligned_preview, edited_body,
)
from docrestore.output.doc_meta_sidecar import (
    DOC_META_FILENAME, from_dict as doc_meta_from_dict,
    has_entity_check_notice, with_entity_check_notice,
)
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
    DOCUMENT_NOT_READY,
    PRIVATE_OUTPUT_CONFLICT,
    PRIVATE_REUSE_CONFLICTS,
    document_delivery_ready,
    report_has_issue,
    track_report_publications,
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

from docrestore.persistence.database import OutputOwner, TaskListItem, TaskListResult

if TYPE_CHECKING:
    from docrestore.persistence.database import TaskDatabase, TaskRow

logger = logging.getLogger(__name__)

#: task_id 生成碰撞重试上限（#26）：8 位 hex 熵有限，命中现有任务即重生成，
#: 连续超过该次数才退到 12 位 id 兜底，绝不无声覆盖旧任务。
_MAX_TASK_ID_ATTEMPTS = 8

#: shutdown 收回后台协程的最大轮次（#30 U1），包括取消处理期间派生的任务。
_MAX_SHUTDOWN_DRAIN_ROUNDS = 5

# 取消属于用户主动状态转换，不包含第三方异常、路径或正文，可保持现有 UX；
# 其它 production task.error 一律转稳定码 + 不可逆摘要。
_PUBLIC_TASK_ERRORS = frozenset({
    "任务取消", "用户取消", ProcessTerminationError.code, DOCUMENT_NOT_READY,
})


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
    active_prefix: str | None = field(default=None, repr=False)
    published_reports: set[str] | None = field(default=None, repr=False)
    # 新建任务没有请求级覆盖时，None 表示沿用服务默认，不能据残留文件猜测。
    mode_recorded: bool = False
    # 保留调用方路径，同时固定实际工作根。别名改指不能转移交付或回收责任。
    output_root: str | None = None
    legacy_roots: frozenset[str] | None = None
    # 载入时别名暂不可用。首次在原落点取得占用后才读该册正文和检查记录。
    deferred_hydration: dict[str, asyncio.Lock] = field(
        default_factory=dict, repr=False,
    )

    @property
    def owner(self) -> OutputOwner:
        return OutputOwner(
            self.task_id, self.output_dir, self.created_at.isoformat(),
            self.output_root, self.legacy_roots,
        )

    @property
    def legacy_path_only(self) -> bool:
        return self.legacy_roots is not None and not self.legacy_roots

    @property
    def needs_mode_inference(self) -> bool:
        return not self.mode_recorded and self.code is None and self.ppt is None

    @property
    def result(self) -> PipelineResult | None:
        """兼容属性：返回第一份结果。"""
        return self.results[0] if self.results else None

    @property
    def can_edit_results(self) -> bool:
        """部分失败批次也可编辑成功分册。具体分册还须独占后核验。"""
        return self.status is TaskStatus.COMPLETED or (
            self.status is TaskStatus.FAILED and any(not r.error for r in self.results)
        )

    def terminal_progress(self) -> TaskProgress:
        """从已核定的任务终态生成进度，实时交付与历史加载采用相同口径。"""
        if self.status is TaskStatus.COMPLETED:
            return TaskProgress(
                stage="completed", current=1, total=1, percent=100.0,
                message="处理完成", message_key="progress.completed",
            )
        if self.status is not TaskStatus.FAILED:
            raise ValueError("任务尚未终止")
        if self.error in ("用户取消", "任务取消"):
            return TaskProgress(
                stage="failed", message=self.error, message_key="progress.cancelled",
            )
        if self.results:
            return TaskProgress(
                stage="failed", total=len(self.results),
                current=sum(not result.error for result in self.results),
                message=self.error or "处理失败",
            )
        return TaskProgress(
            stage="failed", message_key="progress.failed",
            message="任务持久化失败" if self.registration_failed else "处理失败",
        )

    def code_directories(self) -> set[str]:
        """只有代码管线写入分册汇总。即使请求了代码模式，PPTX 也可能走直解析。"""
        return {
            result.doc_dir for result in self.results
            if not result.error
            and any(w.code == "code_files_summary" for w in result.warnings)
        }

    def code_available(self, directory: str) -> bool:
        """部分遮盖代码仍归于代码模式，但仅能交付带提示的兼容稿。"""
        return directory in self.code_directories() and not any(
            r.doc_dir == directory and r.entity_check_incomplete for r in self.results
        )


RecoveryCheck = Callable[
    [Task, CodeRestoreConfig | None, PowerPointRestoreConfig | None], Awaitable[None],
]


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
    # 即使规范前缀不重叠，登记路径也可能经过待删除树中的链接。
    references: dict[str, str] = field(default_factory=dict)
    uncertain: bool = False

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


async def _read_result_text(
    storage: LocalFileSystemStorage,
    path: Path,
    output_prefix: str,
    *,
    production_runtime: bool = False,
) -> str | None:
    """经 Storage 读取 UTF-8 产物，读取失败和合法空稿必须可区分。"""
    log_path = (
        opaque_text_metadata(str(path))
        if production_runtime
        else str(path)
    )
    try:
        key = storage.key_for_path(StorageArea.OUTPUTS, path)
        if key != f"{output_prefix}/{path.name}":
            logger.warning(
                "拒绝读取非本分册的 Markdown (%s)",
                log_path,
            )
            return None
        return (await finish_before_cancel(storage.get_bytes(key))).decode("utf-8")
    except StorageKeyNotFoundError:
        return None
    except (OSError, RuntimeError, StorageError, ValueError):
        logger.warning("读取 Markdown 失败 (%s)", log_path)
        return None


async def _read_hydration_markdown(
    storage: LocalFileSystemStorage,
    output_path: Path,
    output_prefix: str,
    *,
    production_runtime: bool = False,
    page_keys: set[str] | None = None,
    preview: str = "",
    ensure_notice: bool = False,
) -> tuple[str | None, bool]:
    """水合和读取时都以成稿为准，预览只能补回能核对的页标。

    ``document.md`` 是剥除 page marker 的下载版，水合后直接读它会让前端文档/PPT
    左右同步滚动失去 ``[data-page]`` 锚点。故优先读同目录下的
    ``.document.anchored.md``（含 marker），缺失/空时回退 ``document.md``。
    """
    body = await _read_result_text(
        storage,
        output_path,
        output_prefix,
        production_runtime=production_runtime,
    )
    if not preview:
        preview = await _read_result_text(
            storage, output_path.with_name(ANCHORED_DOCUMENT_FILENAME), output_prefix,
            production_runtime=production_runtime,
        ) or ""
    # 即使带页标预览不能还原成稿，其独立提示和正文的提示仍限制该分册。
    marked = has_entity_check_notice(body or "")
    incomplete = marked or has_entity_check_notice(preview)
    if body is None:
        return None, incomplete
    text = await asyncio.to_thread(aligned_preview, body, preview, page_keys)
    if ensure_notice and not marked:
        text = with_entity_check_notice(text, incomplete=True)
    return text, incomplete


def _edited_pair(
    markdown: str, page_keys: set[str] | None, previous: str, preview: str,
    *, incomplete: bool,
) -> tuple[str, str]:
    """只看去掉内部页标后的首段。补提示后重新剥标，保持原有的换行规则。"""
    body = edited_body(markdown, page_keys, previous, preview)
    if incomplete and not has_entity_check_notice(body):
        markdown = with_entity_check_notice(markdown, incomplete=True)
        body = edited_body(markdown, page_keys, previous, preview)
    return body, markdown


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
        # 水合跨越多次数据库和文件读取，认领和删除会改变正在读取的历史快照。
        self._ownership_revision = 0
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

    def _output_prefix(self, output_dir: str, expected_root: str | None = None) -> str:
        """把 SQLite/Task 中的绝对 output_dir 映射为 outputs key 前缀。"""
        prefix = self._storage.key_for_path(StorageArea.OUTPUTS, Path(output_dir))
        if (expected_root is not None
                and self._storage.path_for_key(prefix) != Path(expected_root)):
            raise StorageKeyInvalidError("任务输出路径与登记的工作根不符")
        return prefix

    def _try_output_prefix(
        self, output_dir: str, expected_root: str | None = None,
    ) -> str | None:
        """尽力把路径映射为 canonical prefix；非法/不可解析路径返回 ``None``。"""
        try:
            return self._output_prefix(output_dir, expected_root)
        except (OSError, RuntimeError, ValueError, StorageKeyInvalidError):
            return None

    def _registered_prefix(self, task: Task) -> str | None:
        """认领或使用交付时，登记路径须仍能到达原工作根。"""
        return self._try_output_prefix(task.output_dir, task.owner.expected_root)

    def _reference_path(self, path: str, root: str | None, prefix: str) -> str:
        """已撤下的别名可能被另一批任务使用，此时只保留工作根的独立引用。"""
        if (root is not None and path != root
                and self._try_output_prefix(path) != prefix):
            return root
        return path

    def _checked_results(
        self, prefix: str | None, results: list[PipelineResult],
    ) -> list[PipelineResult]:
        """交付与历史加载先核对分册登记，不让错位路径或重复目录被当作成功结果。"""
        counts = Counter(result.doc_dir for result in results)
        checked = []
        for result in results:
            directory = result.doc_dir
            leaf = f"{prefix}/{directory}" if directory else prefix
            if result.error or (
                prefix is not None and counts[directory] == 1
                and self._try_output_prefix(str(result.output_path))
                == f"{leaf}/document.md"
            ):
                checked.append(result)
                continue
            logger.warning("分册登记重复或与实际成稿位置不符，已停止交付该册")
            checked.append(PipelineResult(
                output_path=result.output_path, markdown="", doc_dir=directory,
                error=DOCUMENT_NOT_READY,
            ))
        return checked

    async def load_persisted_tasks(  # noqa: C901
        self, *, page_size: int = 200,
    ) -> int:
        """从 DB 把全部历史任务装回 ``_tasks`` 内存缓存。

        重启后让 ``GET /tasks/{id}`` / ``/results`` / 代码模式 files-index 等
        同步路由能命中已完成任务，不需要每个 handler 都改成 async DB 回退。
        已加载的记录不重复装入。若有损坏的记录或查询失败，下一次可重试未加载的部分。
        单册成稿读取失败不影响其它分册，实际交付时会重新核对文件。
        """
        if self._hydrated_from_db or self._db is None:
            return 0

        loaded = 0
        incomplete = False
        page = 1
        while True:
            revision = self._ownership_revision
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
                return loaded
            for item in listing.tasks:
                if item.task_id in self._tasks:
                    continue
                try:
                    row = await self._db.get_task(item.task_id)
                    if row is None:
                        continue
                    task = self._from_row(row)
                except Exception as exc:
                    # 单条行损坏（status 不在枚举 / config JSON 损坏 / 时间格式
                    # 异常）只跳过该任务，不能让它中断整个分页加载、使后续任务
                    # 重启后全部从 UI 消失。
                    incomplete = True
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
                    # 查询失败不能装成零分册旧任务，否则可能发布根目录中的上轮内容。
                    incomplete = True
                    continue
                if len(rows) != item.result_count:
                    logger.warning(
                        "load_persisted_tasks: 分册登记条数与清单不符，跳过任务 (%s)",
                        item.task_id,
                    )
                    incomplete = True
                    continue
                expected = task.owner.expected_root
                output_prefix = self._try_output_prefix(
                    expected or task.output_dir, expected,
                )
                task.results = self._checked_results(output_prefix, [
                    PipelineResult(
                        output_path=Path(r.output_path), markdown="",
                        doc_title=r.doc_title or "", doc_dir=r.doc_dir or "",
                        error=self._error_for_exposure(
                            r.error if r.warnings is not None else DOCUMENT_NOT_READY,
                            code="TASK_DOCUMENT_FAILED",
                        ) or "",
                        warnings=list(r.warnings or ()), preview_pages=r.preview_pages,
                        page_keys=r.page_keys,
                    )
                    for r in rows
                ])
                if output_prefix and task.output_claimed and not task.output_superseded:
                    await self._load_result_contents(task, output_prefix)
                if revision != self._ownership_revision:
                    break
                if task.task_id not in self._tasks:
                    if task.status in _TERMINAL_STATUSES:
                        task.progress = task.terminal_progress()
                    self._tasks[task.task_id] = task
                    loaded += 1
            if revision != self._ownership_revision:
                # 删除会移动后续页的偏移，已发布的记录已同步撤销，可直接跳过。
                page = 1
                continue
            if (page * page_size) >= listing.total:
                break
            page += 1

        self._hydrated_from_db = not incomplete
        if loaded > 0:
            logger.info(
                "load_persisted_tasks: 从 DB 装回 %d 个历史任务", loaded,
            )
        return loaded

    async def _load_result_contents(self, task: Task, root: str) -> None:
        """分册登记与原落点一致后，另查登记路径当前是否可用。"""
        available = self._registered_prefix(task) == root
        for result in task.results:
            leaf = f"{root}/{result.doc_dir}" if result.doc_dir else root
            if result.error or _occupied(leaf, task.excluded_outputs):
                continue
            if available:
                await self._hydrate_result(result, leaf)
            else:
                task.deferred_hydration[leaf] = asyncio.Lock()

    def spawn_background(
        self,
        coro: Coroutine[object, object, None],
        *,
        name: str = "",
    ) -> asyncio.Task[None]:
        """登记一个后台任务，shutdown 时会统一 cancel + gather。

        所有 fire-and-forget 协程（DB 写入、OCR 预热等）都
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
        prefix = self._try_output_prefix(output_dir)
        self._require_idle(output_dir, prefix)
        if _occupied(prefix, self._reserved_paths().values()):
            raise OutputDirectoryBusyError(output_dir, "等待处理")
        ocr = self.rebind_ocr_for_runtime(ocr)
        if code is None and self._pipeline.config.code.enable is True:
            code = self._pipeline.config.code.model_copy(deep=True)
        if ppt is None and self._pipeline.config.ppt.enable is True:
            ppt = self._pipeline.config.ppt.model_copy(deep=True)
        task = Task(
            task_id=task_id,
            status=TaskStatus.PENDING,
            image_dir=image_dir,
            output_dir=output_dir,
            output_root=(
                str(self._storage.path_for_key(prefix)) if prefix is not None else None
            ),
            output_claimed=False,
            llm=llm,
            ocr=ocr,
            pii=(pii or self._pipeline.config.pii).model_copy(deep=True),
            code=code,
            ppt=ppt,
            mode_recorded=True,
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
                output_root=task.output_root,
                llm=task.llm,
                ocr=task.ocr,
                pii=task.pii,
                code=task.code or self._pipeline.config.code,
                ppt=task.ppt or self._pipeline.config.ppt,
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
            else:
                logger.exception(
                    "持久化新任务失败: %s（该任务不会出现在 DB 支撑的任务列表中，"
                    "重启后丢失）", task.task_id,
                )
                error = f"任务持久化失败（创建时 DB 写入异常）：{exc}"
            if task.status not in _TERMINAL_STATUSES:
                task.error = error

    async def _owns_registration(self, task: Task) -> bool:
        """等登记结束。若提交回执被取消，核对身份后才可更新或删除这条记录。"""
        registration = task.registration
        if registration is None:
            return True
        if not registration.done():
            # 只等待操作结束，区分登记自身被取消与调用方被取消。
            await asyncio.wait({registration})
        if task.registration_failed or self._tasks.get(task.task_id) is not task:
            return False
        if not registration.cancelled():
            return True
        if self._db is None:
            return False
        row = await self._db.get_task(task.task_id)
        return (
            row is not None and not row.output_claimed
            and row.created_at == task.created_at.isoformat()
            and row.output_root == task.output_root
            and row.output_dir == task.output_dir and row.image_dir == task.image_dir
        )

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
            # 立即回灌最新快照，避免终态发布后才订阅的读者无限等待。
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
        """在同一事件循环内同步替换快照和队列，终态不再接受清理阶段的更新。"""
        task = self._tasks.get(task_id)
        if task is None:
            return
        if task.status in _TERMINAL_STATUSES and progress.stage != task.status.value:
            return
        task.progress = progress
        for queue in self._subscribers.get(task_id, ()):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(progress)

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

        已是终态返回 ``False``（本次未生效，调用方应跳过对应持久化）；
        否则在锁内一次发布状态、结果、错误和终结帧并返回 ``True``。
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
            self.publish_progress(task_id, task.terminal_progress())
            return True

    def _deleting_output(self, output_dir: str, prefix: str | None) -> bool:
        deleting = self._deleting_output_prefixes
        if not deleting or not prefix:
            return False
        return _occupied(prefix, deleting) or any(
            path.is_relative_to(self._storage.path_for_key(key))
            for path in self._storage.output_dependencies(output_dir, prefix)
            for key in deleting
        )

    def _require_idle(self, output_dir: str, prefix: str | None) -> None:
        if self._deleting_output(output_dir, prefix):
            raise OutputDirectoryDeletingError(output_dir)
        if _occupied(prefix, self._resuming_output_prefixes):
            raise OutputDirectoryBusyError(output_dir, "继续")
        if self._in_use(prefix):
            raise OutputDirectoryBusyError(output_dir, "处理")

    def _in_use(self, prefix: str | None) -> bool:
        return (_occupied(prefix, self._active_output_prefixes)
                or _occupied(prefix, self._output_readers))

    def _reserved_paths(self) -> dict[str, str]:
        """临时写者的登记路径及规范前缀。路径依赖与已认领的任务 ID 分开保留。"""
        paths = {}
        for task in self._tasks.values():
            prefix = task.active_prefix
            if (prefix is None and not task.registration_failed
                    and task.status is TaskStatus.PENDING):
                prefix = self._try_output_prefix(
                    task.output_root or task.output_dir, task.owner.expected_root,
                )
            if prefix is not None:
                path = self._reference_path(task.output_dir, task.output_root, prefix)
                paths[path] = prefix
        return paths

    async def _claim_output(
        self, task: Task, peers: _OutputPeers, runner: asyncio.Task[object] | None,
    ) -> None:
        """已持有工作区占用，先落实新旧归属，再允许转换写入。"""
        def check_active() -> None:
            # 私有任务退出后才公布终态，须核对被取消的运行者，不能只看任务状态。
            if (task.status is not TaskStatus.PROCESSING
                    or (runner is not None and runner.cancelling())):
                raise asyncio.CancelledError
            if self._registered_prefix(task) != task.active_prefix:
                raise OutputDirectoryBusyError(task.output_dir, "复用")

        check_active()
        if peers.newer or task.output_superseded or task.excluded_outputs:
            raise OutputDirectoryBusyError(task.output_dir, "复用")
        if self._db is not None:
            try:
                await self._db.claim_output(
                    task.task_id, task.output_dir, peers.superseded, peers.nested,
                    output_root=task.output_root, check_active=check_active,
                )
            except Exception as exc:
                logger.error("任务输出归属登记失败，错误类型 %s", type(exc).__name__)
                raise OutputOwnershipUnavailable(task.output_dir, "登记") from None
        task.output_claimed = True
        peers.mark(self._tasks)
        self._ownership_revision += 1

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
                output_prefix = self._output_prefix(task.output_dir, task.output_root)
                self._require_idle(task.output_dir, output_prefix)
                self._active_output_prefixes.add(output_prefix)
                task.active_prefix = output_prefix
                output_held = True
                task.status = TaskStatus.PROCESSING

            if task.registration is not None:
                await asyncio.shield(task.registration)
            if task.registration_failed:
                await self._finalize(task_id, TaskStatus.FAILED, error=task.error)
                return
            # 核对阶段只读，允许取消。只保护归属事务与内存同步。
            peers = await self._output_peers(task, output_prefix, include_older=True)
            task.published_reports = set()
            await finish_before_cancel(self._claim_output(
                task, peers, asyncio.current_task(),
            ))
            with track_report_publications(
                self._storage.path_for_key(output_prefix), task.published_reports,
            ):
                results = await self._process_in_output_workspace(
                    task_id,
                    task,
                    output_prefix,
                )
            results = self._results_for_exposure(
                self._checked_results(output_prefix, results),
            )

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
        except asyncio.CancelledError:
            logger.info("任务 %s 被取消（应用关闭或用户取消）", task_id)
            # 串行化置终态：若 cancel_task 已抢先标"用户取消"则不覆盖（issue #12）
            finalized = await self._finalize(
                task_id, TaskStatus.FAILED, error="任务取消",
            )
            try:
                if finalized:
                    await finish_before_cancel(self._persist_status(
                        task_id, "failed", error="任务取消",
                    ))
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
        except Exception as exc:
            if task is not None:
                # 关停时不能把诊断写者留在已交还的目录，也不能丢掉已公布的失败。
                await finish_before_cancel(self._handle_unexpected_failure(
                    task_id, task, exc,
                    write_debug=not isinstance(exc, OutputDirectoryBusyError),
                ))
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
                    if task is not None:
                        task.active_prefix = None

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
                try:
                    await finish_before_cancel(
                        self._storage.absorb(output_workspace, output_prefix),
                    )
                except asyncio.CancelledError:
                    # 在途收回已退出，保持原始异常或取消。
                    pass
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
            await finish_before_cancel(
                self._storage.absorb(output_workspace, output_prefix),
            )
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
            logger.error("任务 %s 处理失败", task_id, exc_info=exc)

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
            full_tb = "".join(traceback.format_exception(exc))
            try:
                debug_key = self._storage.key_for_path(
                    StorageArea.OUTPUTS,
                    Path(task.output_root or task.output_dir) / "debug" / "error.txt",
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

    async def _persist_status(
        self,
        task_id: str,
        status: str,
        error: str | None = None,
    ) -> None:
        """调用方保护整段收尾，包括等待登记后再写入 DB 的间隔。"""
        if self._db is None:
            return
        safe_error = self._error_for_exposure(
            error,
            code="TASK_PROCESSING_FAILED",
        )
        try:
            task = self._tasks.get(task_id)
            if task is None or not await self._owns_registration(task):
                return
            await self._db.update_status(
                task_id, status, error=safe_error,
                published_reports=task.published_reports,
            )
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
                    (json.dumps(r.preview_pages)
                     if r.preview_pages is not None else None),
                    (json.dumps(sorted(r.page_keys))
                     if r.page_keys is not None else None),
                )
                for r in safe_results
            ]
            # 单事务原子写：状态 + 结果一次 commit，避免两次独立 commit 之间崩溃
            # 留下"completed/failed 但 task_results 为空"的不可恢复终态。
            task = self._tasks.get(task_id)
            await finish_before_cancel(self._db.complete_task_with_results(
                task_id, status, rows, error=safe_error,
                published_reports=task.published_reports if task else None,
            ))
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

        return self._from_row(row)

    def _from_row(self, row: TaskRow) -> Task:
        """列表加载和按 ID 回查共用快照，避免目录凭据随加载时机改变。"""
        return Task(
            task_id=row.task_id,
            status=TaskStatus(row.status),
            image_dir=row.image_dir,
            output_dir=row.output_dir,
            output_root=row.output_root,
            legacy_roots=row.legacy_roots,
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
            published_reports=row.published_reports,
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

    async def _current_owner(self, task: Task, prefix: str) -> bool:
        """在占用内重查未水合记录，不能用早先取到的快照覆盖撤销或删除。"""
        current = await self.get_task_async(task.task_id)
        return (
            current is not None and current.output_claimed
            and not current.output_superseded and current.output_dir == task.output_dir
            and current.output_root == task.output_root
            and current.legacy_roots == task.legacy_roots
            and len(current.legacy_roots or ()) <= 1
            and self._registered_prefix(current) == prefix
            and current.created_at == task.created_at
            and current.status is task.status
            and not _occupied(prefix, current.excluded_outputs)
        )

    async def delivery_reused(self, task: Task, prefix: str) -> bool:
        """预览、编辑与交付都核对同一份历史撤销和当前占用记录。"""
        return (
            not await self._current_owner(task, prefix)
            or bool((await self._output_peers(task, prefix)).newer)
            or self._registered_prefix(task) != prefix
        )

    def _owned_leaves(self, task: Task, root: str, leaves: set[str]) -> set[str]:
        """先核对登记范围。旧分册登记冲突时只交付经逐册核实的成稿。"""
        if (not task.output_claimed or task.output_superseded
                or self._registered_prefix(task) != root):
            return set()
        held = {
            leaf for leaf in leaves
            if (leaf == root or leaf.startswith(root + "/"))
            and not _occupied(leaf, task.excluded_outputs)
        }
        if len(task.legacy_roots or ()) > 1:
            held.intersection_update(
                self._try_output_prefix(str(r.output_path.parent))
                for r in task.results if not r.error
            )
        return held

    async def _verified_leaves(
        self, task: Task, root: str, held: set[str], current: bool,
    ) -> set[str]:
        """在占用内查询持有人。等待数据库期间，外部别名仍有可能改指。"""
        if not held or (not current and not await self._current_owner(task, root)):
            return set()
        newer = (await self._output_peers(task, root)).newer
        if self._registered_prefix(task) != root:
            return set()
        owned = {leaf for leaf in held if not _occupied(leaf, newer)}
        if owned and task.deferred_hydration:
            await self._hydrate_restored(task, root, owned)
        return owned

    @asynccontextmanager
    async def hold_result_batch(
        self, task: Task, root: str, leaves: set[str], *, write: bool = False,
        quality: bool = False,
    ) -> AsyncIterator[set[str]]:
        """对未撤销的分册一次占用。读者共享，临时冲突整批重试。"""
        async with self._lock:
            busy = (self._active_output_prefixes | self._deleting_output_prefixes
                    | self._resuming_output_prefixes)
            busy.update(self._reserved_paths().values())
            current = self._tasks.get(task.task_id) is task
            # 只放行本次运行已发布的内容。编辑、删除、其他运行及未持有者仍互斥。
            if (current and not write and task.active_prefix == root
                    and ((quality and task.status is TaskStatus.PROCESSING)
                         or (task.status in _TERMINAL_STATUSES and task.results))):
                busy.discard(root)
            held = self._owned_leaves(task, root, leaves)
            if not current and (write or self._db is None):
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
            yield await self._verified_leaves(task, root, held, current)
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

    async def readable_document(self, leaf: str) -> bool:
        """附件、版面及导出在同一分册占用内确认下载正文仍可读。"""
        try:
            key = f"{leaf}/document.md"
            if not await self._storage.exists(key):
                return False
            return await _read_result_text(
                self._storage, self._storage.path_for_key(key), leaf,
                production_runtime=self._production_runtime,
            ) is not None
        except (StorageError, OSError, RuntimeError):
            return False

    async def _history_incomplete(self, leaf: str) -> bool:
        """旧稿的任务警告可能缺失，分别核对质量报告与文档语义文件。"""
        for name in (".quality_report.json", DOC_META_FILENAME):
            key = f"{leaf}/{name}"
            if not await self._storage.exists(key):
                continue
            path = self._storage.path_for_key(key)
            if path != self._storage.path_for_key(leaf) / name:
                raise StorageKeyInvalidError("分册交付记录位置不符")
            payload = json.loads(await self._storage.get_bytes(key))
            field_name = "warnings" if name == DOC_META_FILENAME else "issues"
            if not isinstance(payload, dict) or not isinstance(
                payload.get(field_name, []), list,
            ):
                raise ValueError("分册检查记录格式错误")
            if name == DOC_META_FILENAME:
                meta = doc_meta_from_dict(payload)
                if meta is None:
                    raise ValueError("分册语义记录版本不可读")
                if any(w.code == "pii_entity_check_incomplete" for w in meta.warnings):
                    return True
            elif report_has_issue(payload, "privacy.entity_check_incomplete"):
                return True
        return False

    async def _hydrate_restored(self, task: Task, root: str, owned: set[str]) -> None:
        """只补读当前占用覆盖的分册。取消时保留待核对状态。"""
        for result in task.results:
            leaf = f"{root}/{result.doc_dir}" if result.doc_dir else root
            lock = task.deferred_hydration.get(leaf)
            if lock is None or (leaf not in owned and root not in owned):
                continue
            async with lock:
                if leaf not in task.deferred_hydration:
                    continue
                if self._registered_prefix(task) != root:
                    owned.clear()
                    return
                if not result.error:
                    await self._hydrate_result(result, leaf)
                if result.error:
                    owned.discard(leaf)
                else:
                    del task.deferred_hydration[leaf]
        if self._registered_prefix(task) != root:
            owned.clear()

    async def _hydrate_result(self, result: PipelineResult, leaf: str) -> None:
        """按已核实的分册位置恢复成稿与检查状态。"""
        preview, incomplete = await _read_hydration_markdown(
            self._storage, result.output_path, leaf,
            production_runtime=self._production_runtime, page_keys=result.page_keys,
        )
        try:
            if not result.entity_check_incomplete and (
                incomplete or await self._history_incomplete(leaf)
            ):
                result.warnings.append(PipelineWarning("pii_entity_check_incomplete"))
        except (StorageError, OSError, ValueError, RecursionError):
            logger.warning("分册检查状态不可读，已停止交付该册")
            result.error = DOCUMENT_NOT_READY
            return
        result.markdown = preview or ""

    async def result_preview(self, task: Task, result: PipelineResult) -> str | None:
        """调用方持有分册读占用。清理失败保留的任务记录不能证明产物尚在。"""
        prefix = self._registered_prefix(task)
        if result.error or prefix is None:
            return None
        leaf = f"{prefix}/{result.doc_dir}" if result.doc_dir else prefix
        preview, _ = await _read_hydration_markdown(
            self._storage, result.output_path, leaf,
            production_runtime=self._production_runtime, page_keys=result.page_keys,
            preview=result.markdown, ensure_notice=result.entity_check_incomplete,
        )
        return preview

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

        if not task.can_edit_results:
            return "任务未完成，无法编辑"

        if result_index < 0 or result_index >= len(task.results):
            return "文档索引越界"

        result = task.results[result_index]
        if result.error:
            return DOCUMENT_NOT_READY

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

        leaf = output_prefix + (f"/{result.doc_dir}" if result.doc_dir else "")
        if (output_key != f"{leaf}/{result.output_path.name}"
                or anchored_key != f"{leaf}/{ANCHORED_DOCUMENT_FILENAME}"):
            return DOCUMENT_NOT_READY
        try:
            async with self.hold_delivery(task, result.output_path.parent, write=True):
                return await finish_before_cancel(self._save_edited_markdown(
                    result, markdown, output_key, anchored_key,
                    private=(task.pii or self.pipeline.config.pii).enable,
                ))
        except OutputOwnershipUnavailable:
            return "输出目录归属核对失败，请稍后重试"
        except OutputDirectoryBusyError:
            return result.error or "输出目录已被复用或当前正被占用，无法编辑此结果"

    async def _save_edited_markdown(
        self, result: PipelineResult, markdown: str, output_key: str, anchored_key: str,
        *, private: bool,
    ) -> str | None:
        """独占读写时保留两份交付。预览中的原始页名不进入下载正文。"""
        try:
            if result.error or not await asyncio.to_thread(
                document_delivery_ready, self._storage.path_for_key(output_key).parent,
                private=private, registered=True,
            ):
                return DOCUMENT_NOT_READY
        except (OSError, ValueError):
            return PRIVATE_OUTPUT_CONFLICT if private else DOCUMENT_NOT_READY
        try:
            previous = (await self._storage.get_bytes(output_key)).decode("utf-8")
        except (StorageError, OSError, UnicodeError):
            return DOCUMENT_NOT_READY
        preview = result.markdown
        if result.page_keys is None and not preview:
            # 水合时读取失败后可在本次重试恢复，不能把内部页标写入正文。
            preview = await _read_result_text(
                self._storage, self._storage.path_for_key(anchored_key),
                output_key.rsplit("/", 1)[0],
                production_runtime=self._production_runtime,
            ) or ""
        try:
            body, markdown = await asyncio.to_thread(
                _edited_pair, markdown, result.page_keys, previous, preview,
                incomplete=(
                    result.entity_check_incomplete or has_entity_check_notice(previous)
                    or has_entity_check_notice(preview)
                ),
            )
        except ValueError:
            return "登记页标重复，无法区分正文和定位标记"
        await self._storage.put_with_sidecar(
            output_key, body.encode(), anchored_key, markdown.encode(),
        )
        if has_entity_check_notice(body) and not result.entity_check_incomplete:
            result.warnings.append(PipelineWarning("pii_entity_check_incomplete"))
        result.markdown = markdown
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
        （DB 写入、OCR 预热等），否则 event loop 关闭后它们会抛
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

        # 收尾期间仍可能派生不在首轮快照内的后台任务（#30 U1）。
        # 每轮重采集并用 seen 去重，超过轮次上限时告警。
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

        # 串行化置终态：若 run_task 已抢先到终态则不覆盖（单一真相源，issue #12）
        finalized = await self._finalize(
            task_id, TaskStatus.FAILED, error="用户取消",
        )
        if bg is not None:
            # 普通任务可以先标取消，所有任务都须等报告清单确定再持久化。
            with suppress(asyncio.CancelledError):
                await finish_before_cancel(bg)
            self._running_tasks.pop(task_id, None)
        if finalized:
            await finish_before_cancel(self._persist_status(
                task_id, "failed", error="用户取消",
            ))
        current = self.get_task(task_id)
        if current is not None and current.status is TaskStatus.COMPLETED:
            return f"任务状态为 {current.status.value}，无法取消"
        return task.error if task.error == ProcessTerminationError.code else ""

    async def _confirm_legacy_root(self, task: Task, prefix: str) -> bool:
        """不能从消失的别名推定旧目录已经清理，先核实并持久化直接目录。"""
        if self._db is None:
            return False
        root = self._storage.path_for_key(prefix)
        if (str(root) != task.owner.expected_root
                or not await asyncio.to_thread(root.is_dir)
                or not await self._db.confirm_legacy_root(
                    task.task_id, task.output_dir, str(root),
                )):
            return False
        task.output_root = str(root)
        task.legacy_roots = None
        self._ownership_revision += 1
        return True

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

        if not await self._owns_registration(task):
            # 未登记的内存任务不能删除相同 ID 的历史记录。
            if self._tasks.get(task_id) is task:
                self._tasks.pop(task_id)
            return ""

        # Storage 删除前二次校验边界（#34 TOCTOU 防御）：以当前注入的
        # Storage outputs 根为真相源，而不是另查全局 DOCRESTORE_WORK_ROOT。
        if len(task.legacy_roots or ()) > 1:
            return "历史分册的工作目录不一致，已保留任务和文件"
        try:
            output_prefix = self._output_prefix(
                task.output_root or task.output_dir, task.owner.expected_root,
            )
        except (OSError, RuntimeError, StorageKeyInvalidError):
            if task.legacy_path_only:
                return "旧任务没有可核实的工作根，已保留任务和文件"
            if task.legacy_roots:
                return "输出目录与历史成稿路径不一致，请恢复原目录后再删除"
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
            reserved = self._reserved_paths()
            if (self._in_use(output_prefix)
                    or _occupied(output_prefix, reserved.values())):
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
            if peers.uncertain:
                return "与旧任务的输出目录交叠且归属不明，已保留任务和文件"
            if not task.output_claimed:
                logger.info("任务未取得输出归属，仅删记录: task=%s", task_id)
            elif any(output_prefix == key or output_prefix.startswith(key + "/")
                     for key in peers.references.values()):
                logger.info(
                    "output_dir 仍被其它任务引用（resume 复用），"
                    "跳过 Storage 删除仅删记录: task=%s dir=%s",
                    task_id, self._log_value(task.output_dir),
                )
            else:
                if task.legacy_path_only:
                    try:
                        if not await finish_before_cancel(
                            self._confirm_legacy_root(task, output_prefix),
                        ):
                            return "旧任务没有可核实的工作根，已保留任务和文件"
                    except Exception as exc:
                        logger.warning(
                            "旧任务工作根登记失败，错误类型 %s", type(exc).__name__,
                        )
                        return "输出目录归属登记失败，请稍后重试"
                # Storage 先删；失败原样上抛，DB/内存记录保持不变。
                delete_operation = asyncio.create_task(
                    self._storage.delete_unshared(
                        output_prefix, peers.references | reserved,
                    ),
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
            try:
                await finish_before_cancel(self._forget_task(task_id, peers))
            except Exception as exc:  # noqa: BLE001
                if self._production_runtime:
                    error = stable_failure_summary("TASK_DELETE_PERSIST_FAILED", exc)
                    logger.error("从 DB 删除任务失败: %s: %s", task_id, error)
                    return error
                logger.exception("从 DB 删除任务失败: %s", task_id)
                return f"任务记录删除失败，可能在重启后重现: {exc}"
            return ""
        finally:
            self._deleting_output_prefixes.discard(output_prefix)

    async def _forget_task(self, task_id: str, peers: _OutputPeers) -> None:
        """DB 提交与进程内撤销共同完成后，方可响应取消和释放目录。"""
        if self._db is not None:
            if peers.superseded or peers.nested:
                await self._db.delete_task(
                    task_id, superseded=peers.superseded, nested=peers.nested,
                )
            else:
                await self._db.delete_task(task_id)
        peers.mark(self._tasks)
        self._tasks.pop(task_id, None)
        self._ownership_revision += 1

    async def _output_peers(
        self, task: Task, prefix: str, *, include_older: bool = False,
    ) -> _OutputPeers:
        """按目录段核对交叠范围。写入和删除还须知道哪些旧任务受影响。"""
        owners = {
            other.task_id: other.owner
            for other in self._tasks.values()
            if other.output_claimed
        }
        if self._db is not None:
            try:
                for owner in await self._db.output_owners(owners):
                    owners[owner.task_id] = owner
            except Exception as exc:
                logger.warning("核对任务输出归属失败，错误类型 %s", type(exc).__name__)
                raise OutputOwnershipUnavailable(task.output_dir, "核对") from None
        owners.pop(task.task_id, None)
        if not owners:
            return _OutputPeers()

        return await asyncio.to_thread(
            self._classify_owners, owners, task, prefix, include_older,
        )

    def _uncertain_overlap(self, owner: OutputOwner, prefix: str) -> bool:
        """旧别名和冲突分册不能接手回收责任，涉及的文件仍要保护。"""
        return any(
            _overlaps(self._try_output_prefix(path), prefix)
            for path in (owner.output_dir, *(owner.legacy_roots or ()))
        )

    def _peer_prefix(
        self, path: str, root: str | None, task: Task, prefix: str,
    ) -> str | None:
        candidate = self._try_output_prefix(root or path, root)
        if (root is None and candidate is None
                and _norm_dir(path) == _norm_dir(task.output_dir)):
            return prefix
        return candidate

    def _classify_owners(
        self, owners: dict[str, OutputOwner], task: Task, prefix: str,
        include_older: bool,
    ) -> _OutputPeers:
        newer: set[str] = set()
        references: dict[str, str] = {}
        superseded = []
        nested = []
        uncertain = False
        current = task.created_at.timestamp()
        for key, owner in owners.items():
            path, root = owner.output_dir, owner.expected_root
            try:
                when = datetime.fromisoformat(owner.created_at).timestamp()
            except (ValueError, OSError, OverflowError, TypeError):
                # 时间损坏或先后不明时，不能认领共享文件，也不能在删除后归还。
                when = None
            if not include_older and when is not None and when < current:
                continue
            candidate = self._peer_prefix(path, root, task, prefix)
            if candidate is None or len(owner.legacy_roots or ()) > 1:
                uncertain |= self._uncertain_overlap(owner, prefix)
            if candidate is None:
                continue
            references[self._reference_path(path, root, candidate)] = candidate
            if not _overlaps(candidate, prefix):
                continue
            if when is None or when >= current:
                newer.add(candidate)
            if include_older and (when is None or when <= current):
                if candidate and prefix.startswith(candidate + "/"):
                    nested.append((key, prefix))
                else:
                    superseded.append(key)
        return _OutputPeers(
            newer, tuple(superseded), tuple(nested), references, uncertain,
        )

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

    async def retry_task(
        self, task_id: str, *, check: RecoveryCheck | None = None,
    ) -> Task | str | None:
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
        if check is not None:
            await check(task, code, ppt)
        return self.create_task(
            image_dir=task.image_dir,
            llm=task.llm,
            ocr=task.ocr,
            pii=task.pii,
            code=code,
            ppt=ppt,
        )

    async def resume_task(  # noqa: C901
        self, task_id: str, *, check: RecoveryCheck | None = None,
    ) -> Task | str | None:
        """继续失败任务 — 复用原 output_dir 让 OCR 层缓存命中，跳过已完成图。

        与 retry_task 的唯一区别是保留 output_dir，OCR 引擎复核输入和结果后复用缓存。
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
            if self._deleting_output(task.output_dir, output_prefix):
                return "输出目录正在删除，请稍后再继续"
            if _occupied(output_prefix, self._resuming_output_prefixes):
                return "该任务已有续跑任务在运行，请勿重复点击继续"
            if self._in_use(output_prefix):
                return "输出目录仍在处理或收尾，请稍后再继续"
            if _occupied(output_prefix, self._reserved_paths().values()):
                return "该任务已有续跑任务在运行，请勿重复点击继续"
            self._resuming_output_prefixes.add(output_prefix)

        try:
            if await self.delivery_reused(task, output_prefix):
                return "未持有完整输出目录，请使用新目录重试"
            if task.legacy_path_only and not await asyncio.to_thread(
                self._storage.path_for_key(output_prefix).is_dir,
            ):
                return "旧任务的输出目录已不存在，请使用新目录重试"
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
                code, ppt = self._workspace_modes(task, output_workspace)
                if check is not None:
                    await check(task, code, ppt)
                if self._registered_prefix(task) != output_prefix:
                    return "未持有完整输出目录，请使用新目录重试"
                # #3：续跑复用 output_dir 前清空导出缓存（``.exports/``）。
                await finish_before_cancel(asyncio.to_thread(
                    clear_export_caches, output_workspace,
                ))
                await finish_before_cancel(self._storage.absorb(
                    output_workspace, output_prefix,
                ))

            async with self._lock:
                if self._registered_prefix(task) != output_prefix:
                    return "未持有完整输出目录，请使用新目录重试"
                if self._deleting_output(task.output_dir, output_prefix):
                    return "输出目录正在删除，请稍后再继续"
                if self._in_use(output_prefix):
                    return "输出目录仍在处理或收尾，请稍后再继续"
                if _occupied(output_prefix, self._reserved_paths().values()):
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
        if not task.needs_mode_inference:
            return self._workspace_modes(task)
        if len(task.legacy_roots or ()) > 1:
            return None, None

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

        # 临时占用或核对失败须向上报告，不能据此推断文档模式。
        async with self.hold_result_batch(
            task, output_prefix, {output_prefix},
        ) as owned:
            # 不能用 local_workspace 物化一个已经不存在的旧目录。
            if not owned or not await self._storage.list_keys(output_prefix):
                return None, None
            async with self._storage.local_workspace(output_prefix) as workspace:
                return self._workspace_modes(task, workspace)

    def _workspace_modes(
        self, task: Task, output_workspace: Path | None = None,
    ) -> tuple[CodeRestoreConfig | None, PowerPointRestoreConfig | None]:
        """只给两份快照都缺失的旧任务推断模式。重试、续跑与预检顺序一致。"""
        code, ppt = task.code, task.ppt
        if task.needs_mode_inference and output_workspace is not None:
            rectify_dir = PowerPointRestoreConfig().rectify_debug_dir
            if ((output_workspace / "files-index.json").exists()
                    or (output_workspace / "files").is_dir()):
                code = CodeRestoreConfig(enable=True)
            elif (output_workspace / rectify_dir).is_dir():
                ppt = PowerPointRestoreConfig(enable=True)

        # 缺失的一侧若交给 create_task 套用当前默认值，可能同时启用两种模式。
        defaults = self._pipeline.config
        if (code is None and defaults.code.enable is True
                and (task.mode_recorded or (ppt and ppt.enable))):
            code = defaults.code.model_copy(update={"enable": False})
        if (ppt is None and defaults.ppt.enable is True
                and (task.mode_recorded or (code and code.enable))):
            ppt = defaults.ppt.model_copy(update={"enable": False})
        return code, ppt
