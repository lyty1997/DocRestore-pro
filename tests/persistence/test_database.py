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

"""TaskDatabase 单元测试"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import aiosqlite
import pytest

from docrestore.models import PipelineWarning
from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.config import (
    CodeRestoreConfig,
    LLMConfig,
    OCRConfig,
    PowerPointRestoreConfig,
)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[TaskDatabase]:
    """创建临时数据库并初始化。"""
    db_path = str(tmp_path / "test.db")
    database = TaskDatabase(db_path)
    await database.initialize()
    yield database
    await database.close()


async def test_insert_and_get_task(db: TaskDatabase) -> None:
    """插入任务后应能查询到（完整 Config 快照往返）。"""
    llm_snapshot = LLMConfig(model="gpt-4")
    ocr_snapshot = OCRConfig(enable_content_crop=False)
    code_snapshot = CodeRestoreConfig(
        enable=True,
        secondary_column_ocr=True,
        secondary_column_ocr_scale=3,
    )
    ppt_snapshot = PowerPointRestoreConfig(enable=False, rectify=False)

    await db.insert_task(
        task_id="abc12345",
        status="pending",
        image_dir="/test/images",
        output_dir="/test/output",
        llm=llm_snapshot,
        ocr=ocr_snapshot,
        code=code_snapshot,
        ppt=ppt_snapshot,
        created_at="2026-04-08T10:00:00",
    )

    row = await db.get_task("abc12345")
    assert row is not None
    assert row.task_id == "abc12345"
    assert row.status == "pending"
    assert row.image_dir == "/test/images"
    assert row.output_dir == "/test/output"
    assert row.llm == llm_snapshot
    assert row.ocr == ocr_snapshot
    assert row.ocr.enable_content_crop is False
    assert row.code == code_snapshot
    assert row.code.secondary_column_ocr is True
    assert row.ppt == ppt_snapshot
    assert row.ppt.rectify is False
    assert row.error is None
    assert row.created_at == "2026-04-08T10:00:00"


async def test_get_nonexistent_task(db: TaskDatabase) -> None:
    """查询不存在的任务返回 None。"""
    assert await db.get_task("nonexist") is None


async def test_migrate_add_column_idempotent_but_surfaces_real_error(
    db: TaskDatabase,
) -> None:
    """加列幂等（"列已存在"静默跳过），但真实失败必须上抛而非 suppress 吞掉。

    旧版 ``with suppress(Exception)`` 会把磁盘满/库锁/语法错一并静默吞掉，
    导致列没建成、下游报莫名其妙的 "no such column"。收窄后：duplicate 放行、
    其余 OperationalError 冒泡。
    """
    # 列已存在（initialize 时 CREATE TABLE 已含）→ 重复加同名列不抛
    await db._migrate_add_column("tasks", "llm", "TEXT")  # noqa: SLF001

    # 真实失败（对不存在的表加列）→ sqlite3.OperationalError 必须冒泡
    with pytest.raises(sqlite3.OperationalError):
        await db._migrate_add_column(  # noqa: SLF001
            "table_does_not_exist", "c", "TEXT",
        )


async def test_update_status(db: TaskDatabase) -> None:
    """更新状态和错误信息。"""
    await db.insert_task(
        task_id="t001",
        status="pending",
        image_dir="/img",
        output_dir="/out",
    )

    await db.update_status("t001", "processing")
    row = await db.get_task("t001")
    assert row is not None
    assert row.status == "processing"
    assert row.error is None

    await db.update_status("t001", "failed", error="OCR 超时")
    row = await db.get_task("t001")
    assert row is not None
    assert row.status == "failed"
    assert row.error == "OCR 超时"


async def test_output_owners_load_missing_legacy_rows_in_batches(
    db: TaskDatabase, tmp_path: Path,
) -> None:
    """旧记录分批核对规范路径，已载入的任务和有工作根的任务不再扫描分册。"""
    conn = db._get_db()
    root = tmp_path / "books"
    keys = {str(i) for i in range(501)}
    await conn.executemany(
        """INSERT INTO tasks(task_id,image_dir,output_dir,created_at,updated_at)
           VALUES (?, 'input', 'alias', '2026', '2026')""",
        [(k,) for k in keys],
    )
    await conn.executemany(
        "INSERT INTO task_results(task_id,output_path) VALUES (?,?)",
        [(k, str(root / k / "document.md")) for k in keys],
    )
    await conn.commit()
    await db.insert_task("new", "completed", "input", "alias", output_root=str(root))
    queries: list[bool] = []
    await conn.set_trace_callback(lambda sql: queries.append("task_results" in sql))
    try:
        items = {r.task_id: r.expected_root for r in await db.output_owners()}
        assert items == {k: str(root / k) for k in keys} | {"new": str(root)}
        assert sum(queries) == 2
        queries.clear()
        assert len(await db.output_owners(keys)) == 1
        assert not any(queries)
    finally:
        await conn.set_trace_callback(lambda _: None)


async def test_page_keys_distinguish_legacy_and_damaged_registration(
    db: TaskDatabase, caplog: pytest.LogCaptureFixture,
) -> None:
    await db.insert_task("registered", "pending", "input", "output")
    digest = "1" * 64
    await db.complete_task_with_results("registered", "completed", [
        ("a/document.md", "", "a", "", "[]", None),
        ("b/document.md", "", "b", "", "[]", None, f'["{digest}"]'),
        ("c/document.md", "", "c", "", "[]", None, '["secret-page.jpg"]'),
        ("d/document.md", "", "d", "", "[]", None, "[]"),
    ])
    results = await db.get_results("registered")
    assert [r.page_keys for r in results] == [None, {digest}, set(), set()]
    assert "页标登记损坏" in caplog.text
    assert "secret-page.jpg" not in caplog.text


async def test_insert_and_get_results(db: TaskDatabase) -> None:
    """插入结果后应能按 task_id 查询。"""
    await db.insert_task(
        task_id="t002",
        status="completed",
        image_dir="/img",
        output_dir="/out",
    )
    await db.insert_results("t002", [
        ("/out/document.md", "文档一", ""),
        ("/out/sub/document.md", "文档二", "sub"),
    ])

    results = await db.get_results("t002")
    assert len(results) == 2
    assert results[0].doc_title == "文档一"
    assert results[0].doc_dir == ""
    assert results[0].error == ""
    assert results[1].doc_title == "文档二"
    assert results[1].doc_dir == "sub"


async def test_insert_and_get_result_errors(db: TaskDatabase) -> None:
    """子文档级错误应持久化，服务重启后仍能区分失败 tab。"""
    await db.insert_task(
        task_id="t002err",
        status="failed",
        image_dir="/img",
        output_dir="/out",
    )
    await db.insert_results("t002err", [
        ("/out/ok/document.md", "成功文档", "ok", ""),
        ("/out/bad/document.md", "失败文档", "bad", "OCR 超时"),
    ])

    results = await db.get_results("t002err")
    assert len(results) == 2
    assert results[0].error == ""
    assert results[1].doc_dir == "bad"
    assert results[1].error == "OCR 超时"


async def test_result_warnings_roundtrip_and_back_compat(
    db: TaskDatabase,
) -> None:
    """软降级 warnings 应持久化往返（#96）：新式结构化 code+params 原样往返、旧任务
    裸中文串向后兼容包成 legacy、旧三/四元组缺省为空列表。"""
    await db.insert_task(
        task_id="t002warn",
        status="completed",
        image_dir="/img",
        output_dir="/out",
    )
    await db.insert_results("t002warn", [
        # 五元组：新式结构化 warnings（code+params）JSON
        (
            "/out/document.md", "降级文档", "",
            "",
            '[{"code": "vl_fell_back_to_local", "params": {}}, '
            '{"code": "pdf_pages_missing", "params": {"count": 2}}]',
        ),
        # 五元组：旧任务遗留的裸中文串 → 向后兼容包成 legacy（不丢失）
        (
            "/out/legacy/document.md", "旧文档", "legacy",
            "", '["旧任务中文警告"]',
        ),
        # 四元组（旧调用方，无 warnings）→ 默认空列表
        ("/out/ok/document.md", "正常文档", "ok", ""),
        # 三元组（更旧）→ 默认空列表
        ("/out/old/document.md", "老文档", "old"),
    ])

    results = await db.get_results("t002warn")
    assert len(results) == 4
    # 新式结构化 warnings 原样往返（code+params）
    assert results[0].warnings == [
        PipelineWarning("vl_fell_back_to_local"),
        PipelineWarning("pdf_pages_missing", {"count": 2}),
    ]
    assert results[0].error == ""  # 软降级不占用 error（任务仍 completed）
    # 旧任务裸中文串 → legacy 包裹，原串保留在 params["text"]
    assert results[1].warnings == [
        PipelineWarning("legacy", {"text": "旧任务中文警告"}),
    ]
    assert results[2].warnings == []
    assert results[3].warnings == []


async def test_delete_task_cascades_results(db: TaskDatabase) -> None:
    """删除任务应级联删除结果。"""
    await db.insert_task(
        task_id="t003",
        status="completed",
        image_dir="/img",
        output_dir="/out",
    )
    await db.insert_results("t003", [("/out/doc.md", "", "")])

    deleted = await db.delete_task("t003")
    assert deleted is True

    assert await db.get_task("t003") is None
    assert await db.get_results("t003") == []


async def test_delete_nonexistent_task(db: TaskDatabase) -> None:
    """删除不存在的任务返回 False。"""
    assert await db.delete_task("ghost") is False


async def test_list_tasks_pagination(db: TaskDatabase) -> None:
    """列表查询支持分页和状态过滤。"""
    for i in range(5):
        status = "completed" if i % 2 == 0 else "failed"
        await db.insert_task(
            task_id=f"p{i:03d}",
            status=status,
            image_dir=f"/img/{i}",
            output_dir=f"/out/{i}",
            created_at=f"2026-04-08T10:{i:02d}:00",
        )

    # 全量查询
    result = await db.list_tasks(page=1, page_size=3)
    assert result.total == 5
    assert len(result.tasks) == 3
    assert result.page == 1

    # 第二页
    result2 = await db.list_tasks(page=2, page_size=3)
    assert len(result2.tasks) == 2

    # 按状态过滤
    completed = await db.list_tasks(status="completed")
    assert completed.total == 3
    assert all(t.status == "completed" for t in completed.tasks)


async def test_list_tasks_with_result_count(db: TaskDatabase) -> None:
    """列表查询应包含结果数量。"""
    await db.insert_task(
        task_id="rc01",
        status="completed",
        image_dir="/img",
        output_dir="/out",
    )
    await db.insert_results("rc01", [
        ("/out/a.md", "A", "a"),
        ("/out/b.md", "B", "b"),
    ])

    result = await db.list_tasks()
    assert len(result.tasks) == 1
    assert result.tasks[0].result_count == 2


async def test_recover_interrupted(tmp_path: Path) -> None:
    """初始化时应将中断任务标记为 failed。"""
    db_path = str(tmp_path / "recover.db")
    db1 = TaskDatabase(db_path)
    await db1.initialize()

    await db1.insert_task(
        task_id="int1", status="processing",
        image_dir="/img", output_dir="/out",
    )
    await db1.insert_task(
        task_id="int2", status="pending",
        image_dir="/img", output_dir="/out",
    )
    await db1.insert_task(
        task_id="ok1", status="completed",
        image_dir="/img", output_dir="/out",
    )
    await db1.close()

    # 重新打开（模拟重启）
    db2 = TaskDatabase(db_path)
    await db2.initialize()

    r1 = await db2.get_task("int1")
    assert r1 is not None
    assert r1.status == "failed"
    assert r1.error == "服务重启中断"

    r2 = await db2.get_task("int2")
    assert r2 is not None
    assert r2.status == "failed"

    ok = await db2.get_task("ok1")
    assert ok is not None
    assert ok.status == "completed"

    await db2.close()


async def test_complete_task_with_results_atomic(db: TaskDatabase) -> None:
    """#15：原子终态——一次调用同时落状态 + 结果（单事务一次 commit）。"""
    await db.insert_task(
        task_id="t_atomic", status="processing",
        image_dir="/img", output_dir="/out",
    )
    await db.complete_task_with_results(
        "t_atomic", "completed",
        [("/out/document.md", "文档", "")],
    )

    row = await db.get_task("t_atomic")
    assert row is not None
    assert row.status == "completed"
    results = await db.get_results("t_atomic")
    assert len(results) == 1
    assert results[0].doc_title == "文档"


async def test_complete_task_with_results_empty(db: TaskDatabase) -> None:
    """#15：空结果——只更新状态 + error，不插 result 行。"""
    await db.insert_task(
        task_id="t_empty", status="processing",
        image_dir="/img", output_dir="/out",
    )
    await db.complete_task_with_results(
        "t_empty", "failed", [], error="boom",
    )

    row = await db.get_task("t_empty")
    assert row is not None
    assert row.status == "failed"
    assert row.error == "boom"
    assert await db.get_results("t_empty") == []


async def test_insert_task_excludes_api_key(tmp_path: Path) -> None:
    """#37：含 api_key 的 LLMConfig 落库后，raw llm 列不含明文 key。"""
    db_path = str(tmp_path / "exclude.db")
    db = TaskDatabase(db_path)
    await db.initialize()
    planted = "sk-planted-aaa"
    try:
        await db.insert_task(
            task_id="k001", status="pending",
            image_dir="/img", output_dir="/out",
            llm=LLMConfig(model="gpt-4", api_key=planted),
        )
    finally:
        await db.close()

    # 独立连接读 raw 列：明文 key 与 api_key 字段都不应存在
    async with aiosqlite.connect(db_path) as conn:
        cursor = await conn.execute(
            "SELECT llm FROM tasks WHERE task_id=?", ("k001",),
        )
        fetched = await cursor.fetchone()
    assert fetched is not None
    raw = fetched[0]
    assert planted not in raw
    assert "api_key" not in raw
    assert "gpt-4" in raw  # 其余字段照常落库


async def test_scrub_persisted_api_keys(tmp_path: Path) -> None:
    """#37：启动清洗存量明文 key——旧行 llm JSON 含 key，重启后被抹。"""
    db_path = str(tmp_path / "legacy.db")
    db = TaskDatabase(db_path)
    await db.initialize()
    await db.insert_task(
        task_id="legacy1", status="completed",
        image_dir="/img", output_dir="/out",
        llm=LLMConfig(model="gpt-4"),
    )
    await db.close()

    # 伪造"旧版"行：llm JSON 内联明文 api_key（绕过新版 exclude）
    planted = "sk-planted-bbb"
    legacy_json = LLMConfig(
        model="gpt-4", api_key=planted,
    ).model_dump_json()
    assert planted in legacy_json  # 前置：构造的旧串确实含明文
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            "UPDATE tasks SET llm=? WHERE task_id=?",
            (legacy_json, "legacy1"),
        )
        await conn.commit()

    # 重新打开 → initialize 触发 scrub
    db2 = TaskDatabase(db_path)
    await db2.initialize()
    try:
        row = await db2.get_task("legacy1")
        assert row is not None
        assert row.llm is not None
        assert row.llm.api_key == ""     # 明文 key 已抹
        assert row.llm.model == "gpt-4"  # 其它字段完好
    finally:
        await db2.close()

    # raw 串里也不再有明文 / api_key 字段
    async with aiosqlite.connect(db_path) as conn:
        cursor = await conn.execute(
            "SELECT llm FROM tasks WHERE task_id=?", ("legacy1",),
        )
        fetched = await cursor.fetchone()
    assert fetched is not None
    assert planted not in fetched[0]
    assert "api_key" not in fetched[0]


async def test_scrub_skips_clean_and_corrupt_rows(tmp_path: Path) -> None:
    """#37：scrub 幂等且鲁棒——已无 key 行与损坏 JSON 行都不致启动失败。"""
    db_path = str(tmp_path / "mixed.db")
    db = TaskDatabase(db_path)
    await db.initialize()
    await db.insert_task(
        task_id="clean1", status="pending",
        image_dir="/img", output_dir="/out",
        llm=LLMConfig(model="gpt-4"),  # 已无 key（新版写入）
    )
    await db.close()

    # 注入一行损坏 JSON，scrub 应跳过而非抛
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            "INSERT INTO tasks "
            "(task_id, status, image_dir, output_dir, llm, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "corrupt1", "failed", "/img", "/out", "{not valid json",
                "2026-06-14T00:00:00", "2026-06-14T00:00:00",
            ),
        )
        await conn.commit()

    # 重新 initialize 不应抛（scrub 跑过损坏行）
    db2 = TaskDatabase(db_path)
    await db2.initialize()
    try:
        clean = await db2.get_task("clean1")
        assert clean is not None
        assert clean.llm is not None
        assert clean.llm.model == "gpt-4"
    finally:
        await db2.close()


async def test_write_lock_serializes_transactions(db: TaskDatabase) -> None:
    """#41：一个写事务持锁期间，另一写操作被挡在锁外，无法插进其 commit 边界。

    占住 _write_lock 模拟事务进行中，并发的 update_status 必须等锁释放才执行；
    若忘了给 update_status 加锁，"other-done" 会在 "slow-exit" 之前出现。
    """
    await db.insert_task(
        task_id="tA", status="pending", image_dir="/in", output_dir="/out",
    )
    order: list[str] = []
    gate = asyncio.Event()

    async def _slow_write() -> None:
        async with db._write_lock:
            order.append("slow-enter")
            await gate.wait()
            order.append("slow-exit")

    async def _other_write() -> None:
        order.append("other-wait")
        await db.update_status("tA", "failed")
        order.append("other-done")

    slow = asyncio.create_task(_slow_write())
    await asyncio.sleep(0.01)  # 确保 slow 先拿到锁
    other = asyncio.create_task(_other_write())
    await asyncio.sleep(0.01)  # other 此刻应卡在 _write_lock，update 尚未执行
    assert order == ["slow-enter", "other-wait"]

    gate.set()  # 放行 slow → 释放锁 → other 才能写
    await asyncio.gather(slow, other)
    assert order == ["slow-enter", "other-wait", "slow-exit", "other-done"]

    row = await db.get_task("tA")
    assert row is not None
    assert row.status == "failed"  # update 锁释放后确实生效


async def test_concurrent_writes_remain_consistent(db: TaskDatabase) -> None:
    """#41：大量并发写后一致——completed 必有结果、failed 必无结果，无半截事务。"""
    n = 20
    for i in range(n):
        await db.insert_task(
            task_id=f"t{i}", status="pending",
            image_dir="/in", output_dir=f"/out/{i}",
        )

    async def _complete(idx: int) -> None:
        await db.complete_task_with_results(
            f"t{idx}", "completed",
            [(f"/out/{idx}/doc.md", f"doc{idx}", f"d{idx}")],
        )

    async def _fail(idx: int) -> None:
        await db.update_status(f"t{idx}", "failed", error="boom")

    # 交错并发：偶数走原子终态（UPDATE+INSERT），奇数走单 UPDATE
    await asyncio.gather(*[
        _complete(i) if i % 2 == 0 else _fail(i) for i in range(n)
    ])

    # 一致性断言从输入派生：completed↔有结果、failed↔无结果，无"完成但零结果"
    for i in range(n):
        row = await db.get_task(f"t{i}")
        assert row is not None
        results = await db.get_results(f"t{i}")
        if i % 2 == 0:
            assert row.status == "completed"
            assert len(results) == 1
        else:
            assert row.status == "failed"
            assert results == []


@pytest.mark.parametrize("read", ["task", "results", "list", "owners"])
async def test_pending_writes_never_publish_uncommitted_rows(
    db: TaskDatabase, monkeypatch: pytest.MonkeyPatch, read: str,
) -> None:
    """暂停最终提交并回滚。共享连接上的读者也只能读取已提交的版本。"""
    await db.insert_task("t", "pending", "/in", "/out", output_claimed=False)
    entered, release = asyncio.Event(), asyncio.Event()

    async def fail_commit() -> None:
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        raise sqlite3.OperationalError("合成提交故障")

    async def inspect() -> None:
        if read == "task":
            row = await db.get_task("t")
            assert row is not None
            assert row.status == "pending"
        elif read == "results":
            assert not await db.get_results("t")
        elif read == "list":
            listing = await db.list_tasks(status="completed")
            assert listing.total == 0
            assert not listing.tasks
        else:
            assert not await db.output_owners()

    monkeypatch.setattr(db._get_db(), "commit", fail_commit)
    writer = asyncio.create_task(
        db.claim_output("t", "/out", (), ()) if read == "owners"
        else db.complete_task_with_results("t", "completed", [("/out/doc.md", "", "")]),
    )
    await asyncio.wait_for(entered.wait(), 5)
    reader = asyncio.create_task(inspect())
    try:
        await asyncio.wait({reader}, timeout=0.05)
    finally:
        release.set()
        with pytest.raises(sqlite3.OperationalError):
            await writer
    await reader
    await inspect()


async def test_write_failure_rolls_back_no_cross_writer_leak(
    db: TaskDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#18：写语句失败必须回滚半开事务，不被下一个无关写者的 commit 连带提交。

    复现原缺陷：complete_task_with_results 的 UPDATE(status=completed) 已执行、
    随后 executemany(结果) 抛错（磁盘满/IO 错/外键失败）。共享单连接下若不回滚，
    未提交的 UPDATE 残留在连接上，被随后 update_status(另一任务) 的 commit() 一并
    提交 → T1 变成 "completed 但 task_results 为空" 的不可恢复终态。

    断言修复后：
      ① 失败后 T1 状态不变（仍 processing）、零结果 —— 回滚撤销了半开的 UPDATE；
      ② 无关写者 update_status(T2) 的 commit 不携带 T1 的半开事务。
    独立连接只读"已提交"快照（WAL 下看不到未提交写），据此判定是否真正落库。
    """
    await db.insert_task(
        task_id="T1", status="processing", image_dir="/in", output_dir="/out/1",
    )
    await db.insert_task(
        task_id="T2", status="processing", image_dir="/in", output_dir="/out/2",
    )

    db_path = db._db_path  # noqa: SLF001

    async def _committed_status(task_id: str) -> str | None:
        async with aiosqlite.connect(db_path) as reader:
            cur = await reader.execute(
                "SELECT status FROM tasks WHERE task_id=?", (task_id,),
            )
            row = await cur.fetchone()
            return row[0] if row else None

    async def _committed_result_count(task_id: str) -> int:
        async with aiosqlite.connect(db_path) as reader:
            cur = await reader.execute(
                "SELECT COUNT(*) FROM task_results WHERE task_id=?", (task_id,),
            )
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    # 让 UPDATE 成功、executemany（结果插入）失败：模拟 execute 与 commit 之间
    # 的 IO 故障。update_status 只用 execute（不经 executemany），故 mock 无需还原。
    async def _boom(*_args: object, **_kwargs: object) -> object:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(db._db, "executemany", _boom)  # noqa: SLF001

    with pytest.raises(sqlite3.OperationalError):
        await db.complete_task_with_results(
            "T1", "completed", [("/out/1/doc.md", "doc1", "d1")],
        )

    # ① 失败后 T1 未落库任何变更
    assert await _committed_status("T1") == "processing"
    assert await _committed_result_count("T1") == 0

    # 无关写者提交（execute 路径，不受 executemany mock 影响）
    await db.update_status("T2", "failed", error="boom")

    # ② T2 的 commit 未把 T1 的半开事务连带提交
    assert await _committed_status("T1") == "processing"
    assert await _committed_result_count("T1") == 0
    assert await _committed_status("T2") == "failed"
