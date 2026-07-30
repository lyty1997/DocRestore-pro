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

"""任务生命周期管理（内存 + SQLite 混合存储）"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import traceback
import uuid
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from docrestore.llm.credentials import refill_api_key_from_env
from docrestore.models import PipelineResult, TaskProgress
from docrestore.output.exporters import clear_export_caches
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME
from docrestore.pipeline.config import (
    CodeRestoreConfig,
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.path_guard import output_dir_within_root
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.scheduler import PipelineScheduler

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
    - None → pipeline 使用默认配置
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

    @property
    def result(self) -> PipelineResult | None:
        """兼容属性：返回第一份结果。"""
        return self.results[0] if self.results else None


def _norm_dir(path: str) -> str:
    """归一化目录路径用于引用比较（纯字符串，不触碰 FS）。

    resume 复用 output_dir 时子任务拿到与父任务逐字符相同的路径串，普通相等即可
    命中；这里再用 ``os.path.normpath`` 收敛冗余分隔符/``.``/``..``，避免形态差异
    导致共享目录护栏漏判。不做 ``resolve()``（会触发 FS/符号链接解析，且引入 IO）。
    """
    return os.path.normpath(path)


def _read_text_or_empty(path: Path) -> str:
    """阻塞读取文本文件，失败/不存在 → 空串（task_manager.load_persisted_tasks 用）"""
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("load_persisted_tasks: 读取 markdown 失败 (%s)", path)
        return ""


def _read_hydration_markdown(output_path: Path) -> str:
    """水合任务结果时读取 markdown：优先带 marker 的预览版 sidecar。

    ``document.md`` 是剥除 page marker 的下载版，水合后直接读它会让前端文档/PPT
    左右同步滚动失去 ``[data-page]`` 锚点。故优先读同目录下的
    ``.document.anchored.md``（含 marker），缺失/空时回退 ``document.md``。
    """
    sidecar = output_path.with_name(ANCHORED_DOCUMENT_FILENAME)
    if sidecar.is_file():
        text = _read_text_or_empty(sidecar)
        if text:
            return text
    return _read_text_or_empty(output_path)


def _write_debug_error(output_dir: Path, content: str) -> None:
    """将完整 traceback 写入 output_dir/debug/error.txt（阻塞 I/O，需 to_thread）。"""
    try:
        debug_dir = output_dir / "debug"
        debug_dir.mkdir(parents=True, exist_ok=True)
        (debug_dir / "error.txt").write_text(content, encoding="utf-8")
    except Exception:  # noqa: BLE001
        logger.warning("写入 debug/error.txt 失败", exc_info=True)


class TaskManager:
    """任务生命周期管理（内存 + SQLite 混合存储）"""

    def __init__(
        self,
        pipeline: Pipeline,
        scheduler: PipelineScheduler | None = None,
        db: TaskDatabase | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._scheduler = scheduler
        self._db = db
        self._tasks: dict[str, Task] = {}
        self._running_tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()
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
            except Exception:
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
                        ocr=row.ocr,
                        pii=row.pii,
                        code=row.code,
                        ppt=row.ppt,
                        error=row.error,
                        created_at=datetime.fromisoformat(row.created_at),
                    )
                except Exception:
                    # 单条行损坏（status 不在枚举 / config JSON 损坏 / 时间格式
                    # 异常）只跳过该任务，不能让它中断整个分页加载、使后续任务
                    # 重启后全部从 UI 消失。
                    logger.exception(
                        "load_persisted_tasks: 跳过损坏任务行 (%s)",
                        item.task_id,
                    )
                    continue
                # 加载结果元信息 + 从磁盘 fallback markdown
                try:
                    rows = await self._db.get_results(item.task_id)
                except Exception:
                    logger.exception(
                        "load_persisted_tasks: get_results 失败 (%s)",
                        item.task_id,
                    )
                    rows = []
                for r in rows:
                    output_path = Path(r.output_path)
                    markdown = await asyncio.to_thread(
                        _read_hydration_markdown, output_path,
                    )
                    task.results.append(PipelineResult(
                        output_path=output_path,
                        markdown=markdown,
                        doc_title=r.doc_title or "",
                        doc_dir=r.doc_dir or "",
                        error=r.error or "",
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
            output_dir = str(Path(tempfile.gettempdir()) / f"docrestore_{task_id}")
        task = Task(
            task_id=task_id,
            status=TaskStatus.PENDING,
            image_dir=image_dir,
            output_dir=output_dir,
            llm=llm,
            ocr=ocr,
            pii=pii,
            code=code,
            ppt=ppt,
        )
        self._tasks[task_id] = task

        # 异步写 DB（不阻塞创建流程）
        if self._db is not None:
            self.spawn_background(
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
            )
        except Exception as exc:
            # 新任务 INSERT 失败（DB 锁/磁盘满/主键冲突）不再仅打日志静默：把失败挂到
            # 内存任务的 error 字段——get_task（内存态）据此对用户可见，不至于
            # "API 报成功、任务在 DB/列表里凭空消失"（#25）。不改 status：run_task 与
            # 本协程并发，避免抢改状态；后续 update/complete 的 UPDATE 会因缺行
            # rowcount=0 再留痕（同 #25）。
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
        async with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False
            if task.status in _TERMINAL_STATUSES:
                return False
            task.status = new_status
            if results is not None:
                task.results = results
            task.error = error
            return True

    async def run_task(self, task_id: str) -> None:
        """PENDING → PROCESSING → pipeline.process_tree() → COMPLETED / FAILED"""
        async with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.status = TaskStatus.PROCESSING

        await self._persist_status(task_id, "processing")

        try:

            def on_progress(progress: TaskProgress) -> None:
                self.publish_progress(task_id, progress)

            # 从 scheduler 获取 GPU 锁（如有）
            gpu_lock = self._scheduler.gpu_lock if self._scheduler else None

            results = await self._pipeline.process_tree(
                image_dir=Path(task.image_dir),
                output_dir=Path(task.output_dir),
                on_progress=on_progress,
                llm=task.llm,
                gpu_lock=gpu_lock,
                pii=task.pii,
                ocr=task.ocr,
                code=task.code,
                ppt=task.ppt,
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
            except Exception:  # noqa: BLE001 — 关闭阶段不阻断
                logger.debug("取消后清理未完成", exc_info=True)
        except Exception as exc:
            await self._handle_unexpected_failure(task_id, task, exc)
        finally:
            self._running_tasks.pop(task_id, None)

    async def _handle_unexpected_failure(
        self, task_id: str, task: Task, exc: Exception,
    ) -> None:
        """run_task 未预期异常收尾：串行化置 FAILED + 持久化 + 广播（issue #12）。

        从 run_task 抽出以降低其圈复杂度；通过 ``_finalize`` 保证并发 cancel
        已置终态时不覆盖。debug traceback 始终落盘（诊断价值），状态/广播仅在
        本次抢到终态时执行。
        """
        # 错误摘要（客户端可见）：类型名 + 截断消息，不含路径/堆栈
        error_summary = f"{type(exc).__name__}: {str(exc)[:200]}"
        # 服务端日志始终完整记录
        logger.exception("任务 %s 处理失败", task_id)

        finalized = await self._finalize(
            task_id, TaskStatus.FAILED, error=error_summary,
        )
        # debug 模式：完整 traceback 落盘到 output_dir/debug/error.txt
        if self._pipeline.config.debug:
            full_tb = traceback.format_exc()
            await asyncio.to_thread(
                _write_debug_error, Path(task.output_dir), full_tb,
            )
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
        try:
            await self._db.update_status(task_id, status, error=error)
        except Exception:
            logger.exception("持久化状态变更失败: %s → %s", task_id, status)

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
        try:
            rows = [
                (
                    str(r.output_path), r.doc_title, r.doc_dir, r.error,
                    json.dumps(
                        [w.to_dict() for w in r.warnings], ensure_ascii=False,
                    ),
                )
                for r in results
            ]
            # 单事务原子写：状态 + 结果一次 commit，避免两次独立 commit 之间崩溃
            # 留下"completed/failed 但 task_results 为空"的不可恢复终态。
            await self._db.complete_task_with_results(
                task_id, status, rows, error=error,
            )
        except Exception:
            # 落库失败：DB 层 _write_txn 已回滚半开事务（#41 修复），共享连接上不
            # 残留半截事务、不会被后续无关写者的 commit 连带提交（不再跨任务污染）。
            # 此处刻意不上抛也不改写终态——终态已由 _finalize 定稿、results 仍在内存
            # 与 output_dir 磁盘可下载，本会话不受影响；DB 行经回滚保持非终态
            # （processing），重启时 _recover_interrupted 会安全地标记为 failed（可重跑
            # 恢复）。注意：绝不能在这里退化成「只写 failed 状态、不写 results」——那正是
            # complete_task_with_results 要消灭的"终态但零结果"不可恢复态。降级留痕：
            logger.exception(
                "结果落库失败，本会话结果仅存内存/磁盘、DB 未更新"
                "（重启后该任务将恢复为失败需重跑）: %s (status=%s)",
                task_id,
                status,
            )

    @staticmethod
    def _summarize_failed_docs(
        failed: list[PipelineResult],
        *,
        total: int,
    ) -> str:
        """生成 task.error 摘要：'3/5 子文档失败: docA (err1); docB (...)'"""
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
        return self._tasks.get(task_id)

    async def get_task_async(self, task_id: str) -> Task | None:
        """查询任务状态：内存优先，fallback DB。"""
        task = self._tasks.get(task_id)
        if task is not None:
            return task

        if self._db is None:
            return None

        try:
            row = await self._db.get_task(task_id)
        except Exception:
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
            ocr=row.ocr,
            pii=row.pii,
            code=row.code,
            ppt=row.ppt,
            error=row.error,
            created_at=datetime.fromisoformat(row.created_at),
        )

    async def list_tasks(
        self,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> TaskListResult:
        """分页查询任务列表。无 DB 时只返回内存中的任务。"""
        if self._db is not None:
            return await self._db.list_tasks(
                status=status, page=page, page_size=page_size,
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
                error=t.error,
                created_at=t.created_at.isoformat(),
                result_count=len(t.results),
            )
            for t in all_tasks[start : start + page_size]
        ]
        return TaskListResult(
            tasks=items, total=total, page=page, page_size=page_size,
        )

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

        # 写 sink 边界守卫（#62，关联 #34）：编辑保存会向 output_dir 写文件，
        # 越界（历史/篡改任务）拒写，避免在受信工作根外落产物。
        if not output_dir_within_root(task.output_dir):
            return "输出目录越界（不在受信工作根下），拒绝写入"

        result = task.results[result_index]

        # 写 sink 二次守卫（#27，补 #62 缺口）：上面只校验了 task.output_dir，但真实
        # 写入目标是 DB 水合而来、从未校验的 result.output_path（及其同目录 sidecar，
        # with_name 共用父目录）。同一威胁模型下（#34：DB 篡改 / 历史越界行）越界
        # output_path 可致任意路径文件写入——镜像 delete_task 对『真实 sink 目标』的
        # 二次校验，越界拒写、不触碰磁盘。
        if not output_dir_within_root(str(result.output_path)):
            logger.warning(
                "拒绝写入越界 result.output_path（不在工作根下，疑似历史/篡改任务）: "
                "task=%s path=%s",
                task_id, result.output_path,
            )
            return "输出路径越界（不在受信工作根下），拒绝写入"

        # 写回磁盘：document.md 保持前端原样（既有行为，不改归一化）；同时
        # 同步更新带 marker 的 sidecar，避免"已渲染文档有旧 sidecar、编辑后却没
        # 刷新"→ 水合读到旧内容。前端编辑器经 markdownRoundtrip 往返保留 page
        # anchor，故两份通常都含 marker；不含时也只是退化为无锚点，不串内容。
        import aiofiles

        async with aiofiles.open(result.output_path, "w", encoding="utf-8") as f:
            await f.write(markdown)
        anchored_path = result.output_path.with_name(ANCHORED_DOCUMENT_FILENAME)
        async with aiofiles.open(anchored_path, "w", encoding="utf-8") as f:
            await f.write(markdown)

        # 更新内存（保留 marker，供当前前端会话继续同步滚动）
        result.markdown = markdown

        return None

    # ── 任务管理操作 ────────────────────────────────────

    def register_running_task(
        self, task_id: str, bg: asyncio.Task[None],
    ) -> None:
        """注册后台运行的 asyncio.Task 引用（供取消使用）。"""
        self._running_tasks[task_id] = bg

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
                    logger.warning(
                        "shutdown 期间任务 %s 抛出非预期异常",
                        bg.get_name(),
                        exc_info=result,
                    )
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
        bg = self._running_tasks.pop(task_id, None)
        if bg is not None:
            bg.cancel()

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
            return ""
        # 已是终态：COMPLETED 说明 run_task 抢先完成、取消失败；FAILED 说明
        # run_task 的取消/异常 handler 已先置失败，取消实际已生效
        current = self.get_task(task_id)
        if current is not None and current.status is TaskStatus.COMPLETED:
            return f"任务状态为 {current.status.value}，无法取消"
        return ""

    async def delete_task(self, task_id: str) -> str | None:
        """删除任务及其产物。

        返回值：
        - None：任务不存在
        - 错误信息字符串：任务不可删除
        - 空字符串：删除成功
        """
        import shutil

        task = await self.get_task_async(task_id)
        if task is None:
            return None

        if task.status in (TaskStatus.PENDING, TaskStatus.PROCESSING):
            return "任务运行中，请先取消"

        # rmtree 前二次校验边界（#34 TOCTOU 防御）：覆盖建任务校验之前就存在的
        # 历史越界任务、DB 篡改、未来漏接守卫的建任务路径——不在受信工作根下则
        # 拒删、绝不触碰目录，并把任务留在列表里让用户/管理员察觉异常。
        if not output_dir_within_root(task.output_dir):
            logger.warning(
                "拒绝删除越界 output_dir（不在工作根下，疑似历史/篡改任务）: "
                "task=%s dir=%s",
                task_id, task.output_dir,
            )
            return (
                "输出目录在受信工作根之外，已拒绝删除以防误删；请检查 "
                "DOCRESTORE_WORK_ROOT 配置或手动清理该目录"
            )

        output_dir = Path(task.output_dir)

        # 先摘除本任务记录（内存 + DB），再判断目录是否仍被他人引用，最后才 rmtree。
        # 摘除在前可关闭"删除进行中该任务又被 resume 复用其 output_dir"的竞态窗口
        # （resume 需原任务存在，本任务已摘除后对它的 resume 直接落空）。
        self._tasks.pop(task_id, None)

        # 从 DB 移除：失败不能再报成功——否则内存已删、DB 行残留，重启水合后
        # "幽灵任务"回来。把失败作为错误返回让调用方/用户感知（此时尚未 rmtree，
        # 目录仍在，符合"记录删失败则不破坏产物"）。
        if self._db is not None:
            try:
                await self._db.delete_task(task_id)
            except Exception as exc:  # noqa: BLE001
                logger.exception("从 DB 删除任务失败: %s", task_id)
                return f"任务记录删除失败，可能在重启后重现: {exc}"

        # 共享目录护栏（#20）：失败任务 A 被『继续』出任务 B 复用 A.output_dir，删除
        # A（或一键清理 failed）绝不能 rmtree 掉 B 仍在用的工作目录——B 可能 PROCESSING，
        # 或已 COMPLETED 且目录内含用户在共享目录里的手工编辑产物。仅当目录不再被任何
        # 任务引用时才 rmtree；否则只删记录、保留目录。镜像 image_dir 的引用保护。
        if await self._output_dir_referenced(task.output_dir):
            logger.info(
                "output_dir 仍被其它任务引用（resume 复用），跳过 rmtree 仅删记录: "
                "task=%s dir=%s",
                task_id, task.output_dir,
            )
            return ""

        # 清理文件（快速本地 IO，无需异步化）
        if output_dir.exists():  # noqa: ASYNC240
            try:
                shutil.rmtree(output_dir)  # noqa: ASYNC240
            except OSError as exc:
                # 不再 ignore_errors 静默吞：删除失败要可见（残留目录需后续/
                # 人工处理），但不阻断清理，避免任务半删卡死。
                logger.warning(
                    "删除任务产物目录失败（可能残留）: task=%s dir=%s: %s",
                    task_id, output_dir, exc,
                )

        return ""

    async def _output_dir_referenced(self, output_dir: str) -> bool:
        """output_dir 是否仍被任一任务引用（内存 + DB 全状态）。

        delete_task/cleanup rmtree 前的护栏（#20）：镜像 collect_referenced_image_
        dirs 对 image_dir 的引用保护，防止删 A 连根删掉 resume 复用同目录的 B。共享
        任务可能是任意状态（B 可 PROCESSING，也可已 COMPLETED），故内存 + DB 全状态
        扫描。调用前应已把待删任务自身从内存 + DB 摘除，使其不计入引用。

        DB 扫描失败按 fail-safe 处理：宁可漏删残留目录，也不冒险 rmtree 掉可能共享
        的目录 → 返回 True（跳过删除、保留目录），并留 warning 让残留可见。
        """
        norm = _norm_dir(output_dir)
        async with self._lock:
            if any(
                _norm_dir(t.output_dir) == norm
                for t in self._tasks.values()
            ):
                return True

        if self._db is not None:
            for status in ("pending", "processing", "completed", "failed"):
                page = 1
                while True:
                    try:
                        result = await self._db.list_tasks(
                            status=status, page=page, page_size=200,
                        )
                    except Exception:
                        logger.warning(
                            "校验 output_dir 引用时 DB 查询失败，按 fail-safe 保守"
                            "跳过 rmtree（保留目录）: dir=%s status=%s",
                            output_dir, status,
                        )
                        return True
                    if any(
                        _norm_dir(t.output_dir) == norm for t in result.tasks
                    ):
                        return True
                    if len(result.tasks) < 200:
                        break
                    page += 1
        return False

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
                errors.append((tid, str(exc)))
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
        code = self._retry_code_config(task)
        ppt = self._retry_ppt_config(task) if code is None else None
        return self.create_task(
            image_dir=task.image_dir,
            llm=task.llm,
            ocr=task.ocr,
            pii=task.pii,
            code=code,
            ppt=ppt,
        )

    async def resume_task(self, task_id: str) -> Task | str | None:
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

        # 复用持久化 output_dir 前重过边界守卫（#62，关联 #34）：历史/篡改的越界
        # output_dir 续跑时仍会 mkdir+写产物，删除时被 rmtree。retry 不复用故无需。
        if not output_dir_within_root(task.output_dir):
            return "输出目录越界（不在受信工作根下），拒绝续跑"

        # #3：续跑复用 output_dir 前清空导出缓存（``.exports/``）。document.md 可能
        # 字节不变而附属输入（图片 / .ppt_layout.json）已变，缓存键只哈希 md 会返回
        # stale 产物；清空后下次下载按新产物重新导出。阻塞 FS 操作走 to_thread。
        await asyncio.to_thread(clear_export_caches, Path(task.output_dir))

        # 同 retry_task：code 命中优先，互斥时不再推断 ppt。
        code = self._retry_code_config(task)
        ppt = self._retry_ppt_config(task) if code is None else None

        # 防双击『继续』（#20）：同一 output_dir 已有在跑（pending/processing）任务时
        # 拒绝再次续跑，否则两个任务并发写同一目录互相覆写产物。活跃任务只存在于内存
        # （重启后 _recover_interrupted 把 pending/processing 复原为 failed），故只需扫
        # 内存；把「检查 + create_task」放进同一把锁内原子完成——create_task 同步不
        # await，保证并发双击里恰好一个胜出、另一个看到已建的 pending 子任务而被拒。
        norm = _norm_dir(task.output_dir)
        async with self._lock:
            if any(
                t.status in (TaskStatus.PENDING, TaskStatus.PROCESSING)
                and _norm_dir(t.output_dir) == norm
                for t in self._tasks.values()
            ):
                return "该任务已有续跑任务在运行，请勿重复点击继续"
            return self.create_task(
                image_dir=task.image_dir,
                output_dir=task.output_dir,  # 关键：复用 → OCR cache 命中
                llm=task.llm,
                ocr=task.ocr,
                pii=task.pii,
                code=code,
                ppt=ppt,
            )

    @staticmethod
    def _retry_code_config(task: Task) -> CodeRestoreConfig | None:
        """重试/继续时恢复代码模式配置。

        正常路径直接沿用 ``task.code``。兼容旧 bug：历史 retry/resume 任务可能
        丢失 code 快照但 output_dir 已有代码模式产物，此时补一个最小 code 配置，
        让后续重试继续走代码分支。
        """
        if task.code is not None:
            return task.code

        output_dir = Path(task.output_dir)
        if (
            (output_dir / "files-index.json").exists()
            or (output_dir / "files").is_dir()
        ):
            return CodeRestoreConfig(enable=True)
        return None

    @staticmethod
    def _retry_ppt_config(task: Task) -> PowerPointRestoreConfig | None:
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

        output_dir = Path(task.output_dir)
        rectify_dir = PowerPointRestoreConfig().rectify_debug_dir
        if (output_dir / rectify_dir).is_dir():
            logger.info(
                "任务 %s 丢失 ppt 快照，依据 %s/ 产物推断回 PPT 模式重试",
                task.task_id, rectify_dir,
            )
            return PowerPointRestoreConfig(enable=True)
        return None
