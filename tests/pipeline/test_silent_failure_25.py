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

"""#25 回归：静默吞失败/假成功红线违规（后端 3 处）。

- 代码模式部分页缺行级 OCR → 缺页透出到 PipelineResult.warnings（非静默）
- DB 终态/状态 UPDATE 未命中任务行（新任务持久化失败）→ 留痕告警（非静默 no-op）
- 新任务 INSERT 失败 → 挂到内存任务 error 字段（get_task 对用户可见，非静默）

（第 4 处 DocCodePreview/CodeViewer 空 catch 在 frontend/tests vitest 覆盖。）
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[TaskDatabase]:
    database = TaskDatabase(str(tmp_path / "t.db"))
    await database.initialize()
    yield database
    await database.close()


class TestCodeResultWarnings:
    """代码模式缺页透出到 result.warnings（#25.1）。"""

    def test_no_missing_pages_only_summary(self) -> None:
        warnings = Pipeline._code_result_warnings(
            written_files=3, skipped=0, missing_line_pages=[],
        )
        codes = [w.code for w in warnings]
        assert codes == ["code_files_summary"]

    def test_missing_pages_surfaced_as_warning(self) -> None:
        warnings = Pipeline._code_result_warnings(
            written_files=2, skipped=0,
            missing_line_pages=["p1.jpg", "p2.jpg"],
        )
        codes = [w.code for w in warnings]
        # 缺页不再静默丢失，进入 result.warnings
        assert "code_pages_missing_lines" in codes
        missing = next(
            w for w in warnings if w.code == "code_pages_missing_lines"
        )
        # 数量与页名从输入派生（不写死数据集标识符）
        assert missing.params["count"] == 2
        assert "p1.jpg" in str(missing.params["pages"])
        assert "p2.jpg" in str(missing.params["pages"])

    def test_missing_pages_list_truncated_to_five(self) -> None:
        pages = [f"page{i}.jpg" for i in range(9)]
        warnings = Pipeline._code_result_warnings(
            written_files=1, skipped=0, missing_line_pages=pages,
        )
        missing = next(
            w for w in warnings if w.code == "code_pages_missing_lines"
        )
        # count 反映全部，pages 列表截断到 5（避免超长）
        assert missing.params["count"] == 9
        assert str(missing.params["pages"]).count(",") == 4


class TestDbRowcountSignals:
    """状态/终态 UPDATE 未命中任务行 → 留痕告警（#25.3）。"""

    @pytest.mark.asyncio
    async def test_update_status_missing_row_warns(
        self, db: TaskDatabase, caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING):
            await db.update_status("nonexistent", "failed")
        # 未命中行不再静默 no-op，留痕告警让持久化断裂可见
        assert any(
            "update_status 未命中任何行" in r.message for r in caplog.records
        )

    @pytest.mark.asyncio
    async def test_complete_missing_row_warns(
        self, db: TaskDatabase, caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING):
            # 空结果集：仅 UPDATE 未命中（无外键 INSERT），隔离出 rowcount 告警
            await db.complete_task_with_results(
                "nonexistent", "completed", results=[],
            )
        assert any(
            "complete_task_with_results 未命中任务行" in r.message
            for r in caplog.records
        )

    @pytest.mark.asyncio
    async def test_update_status_existing_row_no_warn(
        self, db: TaskDatabase, caplog: pytest.LogCaptureFixture,
    ) -> None:
        await db.insert_task(
            task_id="real0001", status="pending",
            image_dir="/i", output_dir="/o",
            created_at="2026-07-13T00:00:00",
        )
        with caplog.at_level(logging.WARNING):
            await db.update_status("real0001", "completed")
        # 命中行时不误报告警
        assert not any(
            "未命中任何行" in r.message for r in caplog.records
        )


class TestPersistNewTaskFailureSignal:
    """新任务 INSERT 失败 → 挂到内存 error（get_task 可见，#25.3）。"""

    @pytest.mark.asyncio
    async def test_insert_failure_sets_task_error(
        self,
        db: TaskDatabase,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        mgr = TaskManager(pipeline=MagicMock(), scheduler=None, db=db)
        monkeypatch.setattr(
            db, "insert_task",
            AsyncMock(side_effect=RuntimeError("database is locked")),
        )
        task = Task(
            task_id="t0000001",
            status=TaskStatus.PENDING,
            image_dir="/i",
            output_dir="/o",
        )
        with caplog.at_level(logging.ERROR):
            await mgr._persist_new_task(task)  # noqa: SLF001
        # INSERT 失败不再仅打日志静默：内存任务挂上 error，get_task 对用户可见
        assert task.error is not None
        assert "持久化失败" in task.error
        assert any("持久化新任务失败" in r.message for r in caplog.records)
