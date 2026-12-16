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

"""SQLite 持久化层：任务与结果的 CRUD 操作"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from itertools import groupby
from pathlib import Path
from typing import Annotated, TypeAlias

import aiosqlite
from pydantic import Field, TypeAdapter

from docrestore.models import PipelineWarning
from docrestore.pipeline.config import (
    CodeRestoreConfig,
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PowerPointRestoreConfig,
)

logger = logging.getLogger(__name__)
_REPORTS = TypeAdapter(set[str])
_PAGE_KEYS = TypeAdapter(set[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]])
_PREVIEW_PAGES = TypeAdapter(dict[str, str])
_ResultValues: TypeAlias = tuple[str, str, str, str, str, str | None, str | None]
_ResultInput: TypeAlias = (
    tuple[str, str, str] | tuple[str, str, str, str]
    | tuple[str, str, str, str, str] | tuple[str, str, str, str, str, str | None]
    | _ResultValues
)


# ── 建表 SQL ──────────────────────────────────────────────
# llm/ocr/pii/code 列存完整 Config JSON 快照。

_CREATE_TASKS = """\
CREATE TABLE IF NOT EXISTS tasks (
    task_id      TEXT PRIMARY KEY,
    status       TEXT NOT NULL DEFAULT 'pending',
    image_dir    TEXT NOT NULL,
    output_dir   TEXT NOT NULL,
    llm          TEXT,
    ocr          TEXT,
    pii          TEXT,
    code         TEXT,
    ppt          TEXT,
    error        TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    output_superseded INTEGER NOT NULL DEFAULT 0,
    output_claimed INTEGER NOT NULL DEFAULT 1,
    published_reports TEXT,
    output_root TEXT
)"""

_CREATE_TASKS_IDX_STATUS = (
    "CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)"
)
_CREATE_TASKS_IDX_CREATED = (
    "CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at)"
)

_CREATE_RESULTS = """\
CREATE TABLE IF NOT EXISTS task_results (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    output_path TEXT NOT NULL,
    doc_title   TEXT NOT NULL DEFAULT '',
    doc_dir     TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    warnings    TEXT NOT NULL DEFAULT '[]',
    preview_pages TEXT,
    page_keys TEXT
)"""

_INSERT_RESULT = """\
INSERT INTO task_results
    (task_id, output_path, doc_title, doc_dir, error, warnings,
     preview_pages, page_keys)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)"""

_CREATE_RESULTS_IDX = (
    "CREATE INDEX IF NOT EXISTS idx_results_task ON task_results(task_id)"
)

_CREATE_EXCLUSIONS = """\
CREATE TABLE IF NOT EXISTS task_output_exclusions (
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    prefix TEXT NOT NULL,
    PRIMARY KEY(task_id, prefix)
)"""


def _legacy_roots(rows: Iterable[aiosqlite.Row]) -> frozenset[str]:
    """仅按完整分册后缀核对旧成稿。相互矛盾时不得按行序猜测整树归属。"""
    roots = set()
    for row in rows:
        output_path, doc_dir = row[-2:]
        if not isinstance(output_path, str) or not isinstance(doc_dir, str):
            continue
        path, rel = Path(output_path), Path(doc_dir)
        if not path.is_absolute() or rel.is_absolute() or ".." in rel.parts:
            continue
        suffix = rel / "document.md"
        if path.parts[-len(suffix.parts):] == suffix.parts:
            roots.add(str(path.parents[len(rel.parts)]))
    return frozenset(roots)


def _legacy_owner_roots(rows: list[aiosqlite.Row]) -> dict[str, frozenset[str]]:
    return {
        task_id: _legacy_roots(records)
        for task_id, records in groupby(rows, key=lambda r: r[0])
    }


@dataclass(frozen=True)
class OutputOwner:
    """内存任务和未加载任务共用的归属快照。旧库的空集合表示只有登记路径。"""

    task_id: str
    output_dir: str
    created_at: str
    output_root: str | None
    legacy_roots: frozenset[str] | None = None

    @property
    def expected_root(self) -> str | None:
        if self.legacy_roots is None:
            return self.output_root
        if not self.legacy_roots:
            return os.path.abspath(self.output_dir)
        if len(self.legacy_roots) == 1:
            return next(iter(self.legacy_roots))
        return None


@dataclass
class TaskRow:
    """从 DB 读取的任务行（纯数据，不含运行时状态）"""

    task_id: str
    status: str
    image_dir: str
    output_dir: str
    llm: LLMConfig | None
    ocr: OCRConfig | None
    pii: PIIConfig | None
    code: CodeRestoreConfig | None
    error: str | None
    created_at: str
    updated_at: str
    #: PPT 模式配置快照。兼容旧行不传该字段。
    ppt: PowerPointRestoreConfig | None = None
    output_superseded: bool = False
    excluded_outputs: set[str] = field(default_factory=set)
    output_claimed: bool = True
    published_reports: set[str] | None = None
    output_root: str | None = None
    legacy_roots: frozenset[str] | None = None


@dataclass
class ResultRow:
    """从 DB 读取的结果行"""

    task_id: str
    output_path: str
    doc_title: str
    doc_dir: str
    error: str
    #: 旧行缺省为空。None 仅表示警告记录损坏，无法判定本册交付限制。
    warnings: list[PipelineWarning] | None = field(default_factory=list)
    preview_pages: dict[str, str] | None = None
    page_keys: set[str] | None = None


@dataclass
class TaskListItem:
    """列表查询返回的精简任务信息"""

    task_id: str
    status: str
    image_dir: str
    output_dir: str
    error: str | None
    created_at: str
    result_count: int


@dataclass
class TaskListResult:
    """分页列表查询结果"""

    tasks: list[TaskListItem]
    total: int
    page: int
    page_size: int


def _parse_preview_pages(raw: str | None) -> dict[str, str] | None:
    """仅历史记录兼容空值，损坏的登记不能回退到当前渲染版本。"""
    if raw is None:
        return None
    try:
        return _PREVIEW_PAGES.validate_json(raw, strict=True)
    except ValueError:
        logger.warning("预览页摘要记录损坏，已停用此分册的派生页预览")
        return {}


def _parse_page_keys(raw: str | None) -> set[str] | None:
    """旧任务无名单。损坏的名单不能退回按正文猜测页标。"""
    if raw is None:
        return None
    try:
        return _PAGE_KEYS.validate_json(raw, strict=True)
    except ValueError:
        logger.warning("页标登记损坏，已停用此分册的页标定位")
        return set()


def _parse_warnings_json(raw: object) -> list[PipelineWarning] | None:
    """兼容旧任务裸中文串。解析失败不能抹去交付限制，日志不含警告原文。"""
    if raw is None:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else None
        if not isinstance(parsed, list):
            raise ValueError
    except (ValueError, RecursionError):
        logger.warning("task_results.warnings 解析失败，已停止交付该册")
        return None
    return [PipelineWarning.from_json_item(item) for item in parsed]


class TaskDatabase:
    """SQLite 异步任务持久化"""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None
        # 协程共享一个连接。WAL 不能隔离同一连接内的读写，读者也要等完整写事务
        # 提交或回滚，否则会缓存即将撤销的归属和结果。启动期初始化独占连接。
        self._write_lock = asyncio.Lock()

    @asynccontextmanager
    async def _write_txn(self) -> AsyncIterator[aiosqlite.Connection]:
        """统一写事务边界：锁内执行 → 正常收尾 commit；任何异常/取消 → rollback 重抛。

        共享单连接（#41）下，``execute`` 与 ``commit`` 之间发生异常或协程被 cancel
        时若不回滚，未提交的半开事务会残留在连接上，被下一个无关写者的 ``commit()``
        连带提交，破坏本方法声称的原子性（database.py 曾全文件零 rollback）。这里
        用 ``except BaseException`` 兜住普通异常与 ``CancelledError`` 两条路径统一
        回滚。

        取消路径为尽力而为：aiosqlite 在工作线程串行执行入队语句，回滚会排在已入队
        的写之后生效；但若 ``await db.rollback()`` 自身再次被取消则无法保证落地，
        故仅 ``suppress(Exception)`` 不吞二次 ``CancelledError``。异常路径（磁盘满 /
        IO 错 / 外键失败）则被完整覆盖。
        """
        db = self._get_db()
        async with self._write_lock:
            try:
                yield db
                await db.commit()
            except BaseException:
                with contextlib.suppress(Exception):
                    await db.rollback()
                raise

    async def initialize(self) -> None:
        """打开连接、建表、恢复中断任务。"""
        # 确保目录存在
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)

        self._db = await aiosqlite.connect(self._db_path)
        # 启用外键约束和 WAL 模式
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA foreign_keys=ON")

        await self._db.execute(_CREATE_TASKS)
        await self._db.execute(_CREATE_TASKS_IDX_STATUS)
        await self._db.execute(_CREATE_TASKS_IDX_CREATED)
        await self._db.execute(_CREATE_RESULTS)
        await self._db.execute(_CREATE_RESULTS_IDX)
        await self._db.execute(_CREATE_EXCLUSIONS)

        for col in ("llm", "ocr", "pii", "code", "ppt"):
            await self._migrate_add_column("tasks", col, "TEXT")
        await self._migrate_add_column(
            "tasks", "output_superseded", "INTEGER NOT NULL DEFAULT 0",
        )
        await self._migrate_add_column(
            "tasks", "output_claimed", "INTEGER NOT NULL DEFAULT 1",
        )
        await self._migrate_add_column("tasks", "published_reports", "TEXT")
        await self._migrate_add_column("tasks", "output_root", "TEXT")
        await self._migrate_add_column(
            "task_results", "error", "TEXT NOT NULL DEFAULT ''",
        )
        # #96：每文档软降级（VL 退本地 / PDF 缺页等）留痕，JSON 数组字符串。
        await self._migrate_add_column(
            "task_results", "warnings", "TEXT NOT NULL DEFAULT '[]'",
        )
        await self._migrate_add_column("task_results", "preview_pages", "TEXT")
        await self._migrate_add_column("task_results", "page_keys", "TEXT")

        await self._db.commit()

        # 清洗历史明文 api_key（#37）：旧版曾把含 key 的 LLMConfig 整体入库。
        await self._scrub_persisted_api_keys()

        # 将中断的任务标记为失败
        await self._recover_interrupted()

    async def _migrate_add_column(
        self,
        table: str,
        column: str,
        col_type: str,
    ) -> None:
        """安全地为已有表添加新列（列已存在时跳过，其余失败上抛）。

        SQLite 的 ALTER TABLE 不支持 IF NOT EXISTS，靠捕获 "duplicate column
        name" 这一预期错误实现幂等；磁盘满/库锁/语法错等真实失败必须暴露，
        不能像旧版 suppress(Exception) 那样连真故障一起静默吞掉。
        """
        db = self._get_db()
        try:
            await db.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"  # noqa: S608
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                logger.error("迁移加列失败 %s.%s: %s", table, column, exc)
                raise
            logger.debug("列已存在，跳过迁移 %s.%s", table, column)

    async def close(self) -> None:
        """关闭数据库连接。"""
        if self._db is not None:
            await self._db.close()
            self._db = None

    # ── 写操作 ──────────────────────────────────────────

    async def insert_task(
        self,
        task_id: str,
        status: str,
        image_dir: str,
        output_dir: str,
        llm: LLMConfig | None = None,
        ocr: OCRConfig | None = None,
        pii: PIIConfig | None = None,
        code: CodeRestoreConfig | None = None,
        ppt: PowerPointRestoreConfig | None = None,
        created_at: str | None = None,
        output_claimed: bool = True,
        output_root: str | None = None,
    ) -> None:
        """插入新任务。llm/ocr/pii/code/ppt 为完整 Config 快照。"""
        now = created_at or datetime.now().isoformat()
        params = (
            task_id,
            status,
            image_dir,
            output_dir,
            # api_key 绝不落库（#37）：明文持久化 = 长期凭据泄漏面（备份/
            # 快照/误传 DB 均带 key）。resume/水合时由
            # llm.credentials.refill_api_key_from_env 从环境补回。其余
            # Config 当前无凭据字段（config.py 审计：唯一凭据即 llm.api_key）。
            (
                llm.model_dump_json(exclude={"api_key"})
                if llm is not None
                else None
            ),
            ocr.model_dump_json() if ocr is not None else None,
            pii.model_dump_json() if pii is not None else None,
            code.model_dump_json() if code is not None else None,
            ppt.model_dump_json() if ppt is not None else None,
            now,
            now,
            int(output_claimed),
            output_root,
        )
        async with self._write_txn() as db:
            await db.execute(
                """\
                INSERT INTO tasks
                    (task_id, status, image_dir, output_dir,
                     llm, ocr, pii, code, ppt,
                     created_at, updated_at, output_claimed, output_root)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                params,
            )

    async def update_status(
        self,
        task_id: str,
        status: str,
        error: str | None = None,
        *, published_reports: set[str] | None = None,
    ) -> None:
        """更新任务状态。"""
        now = datetime.now().isoformat()
        async with self._write_txn() as db:
            cursor = await db.execute(
                "UPDATE tasks SET status=?, error=?, updated_at=?, "
                "published_reports=COALESCE(?,published_reports) "
                "WHERE task_id=?",
                (status, error, now, _reports_json(published_reports), task_id),
            )
            if cursor.rowcount == 0:
                # 目标行缺失（新任务 INSERT 曾失败 / task_id 串档）→ UPDATE 静默 no-op
                # 会丢掉状态变更。不再静默：留痕告警让持久化断裂可见（#25）。
                logger.warning(
                    "update_status 未命中任何行：任务 %s 在 DB 中不存在"
                    "（新任务持久化失败？），状态更新 status=%s 未落库",
                    task_id, status,
                )

    async def insert_results(
        self,
        task_id: str,
        results: Sequence[_ResultInput],
    ) -> None:
        """批量插入任务结果。

        参数:
            results: [(output_path, doc_title, doc_dir, error), ...]
                兼容旧调用方的三元组，缺省 error 视为空串。
        """
        normalized = self._normalize_results(results)
        async with self._write_txn() as db:
            await db.executemany(_INSERT_RESULT, [(task_id, *r) for r in normalized])

    @staticmethod
    def _normalize_results(results: Sequence[_ResultInput]) -> list[_ResultValues]:
        """为历史调用补齐错误、告警及可空的预览和页标登记。"""
        normalized: list[_ResultValues] = []
        for row in results:
            if len(row) == 3:
                normalized.append((*row, "", "[]", None, None))
            elif len(row) == 4:
                normalized.append((*row, "[]", None, None))
            elif len(row) == 5:
                normalized.append((*row, None, None))
            elif len(row) == 6:
                normalized.append((*row, None))
            else:
                normalized.append(row)
        return normalized

    async def complete_task_with_results(
        self,
        task_id: str,
        status: str,
        results: Sequence[_ResultInput],
        error: str | None = None,
        *, published_reports: set[str] | None = None,
    ) -> None:
        """原子写入终态：单事务内 UPDATE 状态 + 批量 INSERT 结果，一次 commit。

        避免 update_status / insert_results 两次独立 commit 之间崩溃 →
        tasks 行已是终态但 task_results 为空、且 _recover_interrupted 只修
        pending/processing 无法补救（"完成但零结果"不可恢复下载）。
        """
        now = datetime.now().isoformat()
        normalized = self._normalize_results(results)
        async with self._write_txn() as db:
            cursor = await db.execute(
                "UPDATE tasks SET status=?, error=?, updated_at=?, "
                "published_reports=COALESCE(?,published_reports) "
                "WHERE task_id=?",
                (status, error, now, _reports_json(published_reports), task_id),
            )
            if cursor.rowcount == 0:
                # 终态 UPDATE 未命中任务行：新任务 INSERT 曾失败 → 结果 INSERT 随后
                # 会因外键失败（PRAGMA foreign_keys=ON），此处先留痕，避免"终态与结果
                # 静默丢失"（#25）。不 raise：让下方 INSERT 的外键错误按 _write_txn
                # 回滚 + 重抛，交由调用方 _persist_results 记录（#18）。
                logger.warning(
                    "complete_task_with_results 未命中任务行：任务 %s 在 DB 中不存在"
                    "（新任务持久化失败？），终态 status=%s 与结果将无法落库",
                    task_id, status,
                )
            if normalized:
                await db.executemany(
                    _INSERT_RESULT, [(task_id, *r) for r in normalized],
                )

    @staticmethod
    async def _exclude_outputs(
        db: aiosqlite.Connection, superseded: tuple[str, ...],
        nested: tuple[tuple[str, str], ...],
    ) -> None:
        if superseded:
            await db.executemany(
                "UPDATE tasks SET output_superseded=1 WHERE task_id=?",
                [(other,) for other in superseded],
            )
        if nested:
            await db.executemany(
                """INSERT INTO task_output_exclusions(task_id,prefix)
                   VALUES (?,?) ON CONFLICT(task_id,prefix) DO NOTHING""", nested,
            )

    async def claim_output(
        self, task_id: str, output_dir: str, superseded: tuple[str, ...],
        nested: tuple[tuple[str, str], ...],
        *, output_root: str | None = None,
        check_active: Callable[[], None] | None = None,
    ) -> None:
        """在同一事务确认后继已登记并撤销被覆盖的旧归属。"""
        async with self._write_txn() as db:
            if check_active is not None:
                check_active()
            cursor = await db.execute(
                """UPDATE tasks SET status='processing', updated_at=?, output_claimed=1,
                published_reports='[]'
                WHERE task_id=? AND output_dir=? AND output_root IS ?
                AND output_superseded=0
                AND status IN ('pending','processing') AND output_claimed=0
                AND NOT EXISTS (
                    SELECT 1 FROM task_output_exclusions WHERE task_id=?
                )""",
                (datetime.now().isoformat(), task_id, output_dir, output_root, task_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("无法确认任务输出登记")
            await self._exclude_outputs(db, superseded, nested)
            if check_active is not None:
                check_active()

    async def confirm_legacy_root(
        self, task_id: str, output_dir: str, root: str,
    ) -> bool:
        """回收旧版零分册目录前记录已核实的落点，供删除记录失败后重试。"""
        async with self._write_txn() as db:
            cursor = await db.execute(
                """UPDATE tasks SET output_root=?
                   WHERE task_id=? AND output_dir=? AND output_root IS NULL
                   AND output_claimed=1 AND status IN ('completed','failed')
                   AND NOT EXISTS (SELECT 1 FROM task_results WHERE task_id=?)""",
                (root, task_id, output_dir, task_id),
            )
            return cursor.rowcount == 1

    async def delete_task(
        self, task_id: str, *, superseded: tuple[str, ...] = (),
        nested: tuple[tuple[str, str], ...] = (),
    ) -> bool:
        """与删除同一事务撤销旧任务对复用输出的归属，不因后继消失重新开放。"""
        async with self._write_txn() as db:
            await self._exclude_outputs(db, superseded, nested)
            cursor = await db.execute(
                "DELETE FROM tasks WHERE task_id=?", (task_id,)
            )
            # return 触发 _write_txn.__aexit__ → commit（失败则回滚重抛）
            return cursor.rowcount > 0

    # ── 读操作 ──────────────────────────────────────────

    async def output_owners(
        self, known: Collection[str] = (),
    ) -> list[OutputOwner]:
        """只补查内存之外取得过归属的记录。旧任务按批次读取成稿路径。"""
        db = self._get_db()
        query = """SELECT task_id, output_dir, created_at, output_root
                   FROM tasks WHERE output_claimed=1"""
        paths: list[aiosqlite.Row] = []
        async with self._write_lock:
            async with db.execute(query) as cursor:
                rows = [r for r in await cursor.fetchall() if r[0] not in known]
            legacy = [r[0] for r in rows if r[3] is None]
            for start in range(0, len(legacy), 500):
                batch = legacy[start:start + 500]
                marks = ",".join("?" for _ in batch)
                sql = f"""SELECT task_id, output_path, doc_dir FROM task_results
                          WHERE task_id IN ({marks})
                          ORDER BY task_id"""  # noqa: S608
                async with db.execute(sql, batch) as cursor:
                    paths.extend(await cursor.fetchall())
        roots = await asyncio.to_thread(_legacy_owner_roots, paths) if paths else {}
        return [
            OutputOwner(
                r[0], r[1], r[2], r[3],
                roots.get(r[0], frozenset()) if r[3] is None else None,
            )
            for r in rows
        ]

    async def get_task(self, task_id: str) -> TaskRow | None:
        """查询单个任务。"""
        db = self._get_db()
        query = """\
            SELECT task_id, status, image_dir, output_dir,
                   llm, ocr, pii, code,
                   error, created_at, updated_at, ppt, output_superseded,
                   output_claimed, published_reports, output_root
            FROM tasks WHERE task_id=?"""
        exclusions = "SELECT prefix FROM task_output_exclusions WHERE task_id=?"
        async with self._write_lock:
            async with db.execute(query, (task_id,)) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return None
            async with db.execute(exclusions, (task_id,)) as cursor:
                excluded = {r[0] for r in await cursor.fetchall()}
            legacy: Iterable[aiosqlite.Row] = ()
            if row[13] and row[15] is None:
                paths = "SELECT output_path, doc_dir FROM task_results WHERE task_id=?"
                async with db.execute(paths, (task_id,)) as cursor:
                    legacy = await cursor.fetchall()
        task = self._row_to_task(row)
        task.excluded_outputs = excluded
        if task.output_claimed and task.output_root is None:
            task.legacy_roots = _legacy_roots(legacy)
        return task

    async def get_results(self, task_id: str) -> list[ResultRow]:
        """查询任务的所有结果。"""
        db = self._get_db()
        query = """\
            SELECT task_id, output_path, doc_title, doc_dir, error, warnings,
                   preview_pages, page_keys
            FROM task_results WHERE task_id=?
            ORDER BY id"""
        async with self._write_lock, db.execute(query, (task_id,)) as cursor:
            rows = await cursor.fetchall()
        return [
            ResultRow(
                task_id=r[0],
                output_path=r[1],
                doc_title=r[2],
                doc_dir=r[3],
                error=r[4] or "",
                warnings=_parse_warnings_json(r[5]),
                preview_pages=_parse_preview_pages(r[6]),
                page_keys=_parse_page_keys(r[7]),
            )
            for r in rows
        ]

    async def list_tasks(
        self,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> TaskListResult:
        """分页查询任务列表（按创建时间倒序）。"""
        db = self._get_db()

        # 构建 WHERE 子句
        where = ""
        params: list[str | int] = []
        if status is not None:
            where = "WHERE t.status = ?"
            params.append(status)

        # 总数
        count_sql = f"SELECT COUNT(*) FROM tasks t {where}"  # noqa: S608

        # 分页查询（LEFT JOIN 统计结果数）
        offset = (page - 1) * page_size
        query = f"""\
            SELECT t.task_id, t.status, t.image_dir, t.output_dir,
                   t.error, t.created_at,
                   COUNT(r.id) AS result_count
            FROM tasks t
            LEFT JOIN task_results r ON t.task_id = r.task_id
            {where}
            GROUP BY t.task_id
            ORDER BY t.created_at DESC
            LIMIT ? OFFSET ?"""  # noqa: S608
        async with self._write_lock:
            async with db.execute(count_sql, params) as cursor:
                row = await cursor.fetchone()
                total: int = row[0] if row else 0
            async with db.execute(query, [*params, page_size, offset]) as cursor:
                rows = await cursor.fetchall()

        items = [
            TaskListItem(
                task_id=r[0],
                status=r[1],
                image_dir=r[2],
                output_dir=r[3],
                error=r[4],
                created_at=r[5],
                result_count=r[6],
            )
            for r in rows
        ]

        return TaskListResult(
            tasks=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    # ── 内部方法 ────────────────────────────────────────

    def _get_db(self) -> aiosqlite.Connection:
        """获取数据库连接，未初始化时报错。"""
        if self._db is None:
            msg = "数据库未初始化，请先调用 initialize()"
            raise RuntimeError(msg)
        return self._db

    async def _recover_interrupted(self) -> None:
        """将中断的 pending/processing 任务标记为 failed。"""
        db = self._get_db()
        now = datetime.now().isoformat()
        cursor = await db.execute(
            """\
            UPDATE tasks
            SET status='failed', error='服务重启中断', updated_at=?
            WHERE status IN ('pending', 'processing')""",
            (now,),
        )
        if cursor.rowcount > 0:
            logger.info("已将 %d 个中断任务标记为失败", cursor.rowcount)
        await db.commit()

    async def _scrub_persisted_api_keys(self) -> None:
        """清洗历史明文 ``api_key``（#37）：抹掉已落库 ``tasks.llm`` 内的 key。

        旧版本曾把含明文 ``api_key`` 的 ``LLMConfig`` 整体序列化入库，旧记录及
        其备份/快照长期留存凭据。启动时一次性把 key 字段从 JSON 中移除（与新写
        入的 ``exclude={"api_key"}`` 格式一致）。幂等：已无 key 的行不重写；JSON
        损坏的行跳过并记 warning（``_row_to_task`` 无 try/except 容错分支，旧说法
        有误；若损坏原文残留 ``api_key`` 子串则单独告警，提示可能仍留明文凭据）。
        """
        db = self._get_db()
        cursor = await db.execute(
            "SELECT task_id, llm FROM tasks "
            "WHERE llm IS NOT NULL AND llm != ''",
        )
        rows = await cursor.fetchall()
        scrubbed = 0
        skipped = 0
        for row in rows:
            try:
                data = json.loads(row[1])
            except (TypeError, ValueError):
                # 损坏 JSON 不阻断启动，但不再静默：若原文残留 api_key 子串，
                # 该行明文凭据未被清洗，必须让运维可见。
                skipped += 1
                if isinstance(row[1], str) and "api_key" in row[1]:
                    logger.warning(
                        "scrub: tasks.llm JSON 损坏无法清洗，疑似残留明文 "
                        "api_key task_id=%s", row[0],
                    )
                continue
            if not isinstance(data, dict) or not data.get("api_key"):
                continue  # 已干净 / 非对象，无需重写
            data.pop("api_key", None)
            await db.execute(
                "UPDATE tasks SET llm=? WHERE task_id=?",
                (json.dumps(data, ensure_ascii=False), row[0]),
            )
            scrubbed += 1
        if scrubbed:
            logger.info("已清洗 %d 条历史任务的明文 api_key（#37）", scrubbed)
            await db.commit()
        if skipped:
            logger.warning(
                "scrub: %d 行 tasks.llm JSON 损坏被跳过未清洗", skipped,
            )

    @staticmethod
    def _row_to_task(row: aiosqlite.Row) -> TaskRow:
        """将 DB 行转换为 TaskRow（反序列化 Config JSON 快照）。"""
        llm_raw = row[4]
        ocr_raw = row[5]
        pii_raw = row[6]
        code_raw = row[7]
        ppt_raw = row[11]
        return TaskRow(
            task_id=row[0],
            status=row[1],
            image_dir=row[2],
            output_dir=row[3],
            llm=LLMConfig.model_validate_json(llm_raw) if llm_raw else None,
            ocr=OCRConfig.model_validate_json(ocr_raw) if ocr_raw else None,
            pii=PIIConfig.model_validate_json(pii_raw) if pii_raw else None,
            code=(
                CodeRestoreConfig.model_validate_json(code_raw)
                if code_raw else None
            ),
            ppt=(
                PowerPointRestoreConfig.model_validate_json(ppt_raw)
                if ppt_raw else None
            ),
            error=row[8],
            created_at=row[9],
            updated_at=row[10],
            output_superseded=bool(row[12]),
            output_claimed=bool(row[13]),
            published_reports=(
                _REPORTS.validate_json(row[14], strict=True)
                if row[14] is not None else None
            ),
            output_root=row[15],
        )


def _reports_json(paths: set[str] | None) -> str | None:
    """空清单表示本轮未发布任何报告，保留 NULL 仅供历史记录兼容。"""
    return json.dumps(sorted(paths), ensure_ascii=False) if paths is not None else None
