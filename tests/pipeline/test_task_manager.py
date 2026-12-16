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

"""TaskManager 单元测试（纯 mock，CI 友好）

覆盖：
- create_task：生成 task_id、默认 output_dir、写入内存
- get_task / get_task_async：内存优先 + DB fallback
- update_result_markdown：状态/索引校验、落盘、内存同步
- cancel_task：不存在 / 错误状态 / 成功取消并更新
- delete_task：不存在 / 运行中 / 成功删除并清理文件
- retry_task：不存在 / 非 FAILED / 成功创建新任务
- list_tasks：无 DB 时从内存分页 + 按状态过滤
- subscribe_progress / publish_progress：队列背压（maxsize=1）
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from docrestore.llm.credentials import ENV_LLM_API_KEY
from docrestore.models import PipelineResult, TaskProgress
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME
from docrestore.persistence.database import (
    ResultRow,
    TaskDatabase,
    TaskListItem,
    TaskListResult,
    TaskRow,
)
from docrestore.pipeline.config import (
    CodeRestoreConfig,
    LLMConfig,
    OCRConfig,
    PipelineConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.task_manager import (
    OutputDirectoryBusyError,
    OutputDirectoryDeletingError,
    Task,
    TaskManager,
    TaskStatus,
    _norm_dir,
    _read_hydration_markdown,
)
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage


def _make_manager(
    *,
    db: TaskDatabase | None = None,
    storage: LocalFileSystemStorage | None = None,
) -> TaskManager:
    """构造不启动 Pipeline 的 TaskManager。"""
    pipeline = MagicMock()
    pipeline.config = PipelineConfig()
    return TaskManager(
        pipeline=pipeline, scheduler=None, db=db, storage=storage,
    )


def _make_storage(root: Path) -> LocalFileSystemStorage:
    """构造 outputs/uploads 都隔离在 tmp_path 下的本地 Storage。"""
    return LocalFileSystemStorage({
        StorageArea.OUTPUTS: root / "outputs",
        StorageArea.UPLOADS: root / "uploads",
    })


def test_production_rebinds_historical_ocr_infrastructure(
    tmp_path: Path,
) -> None:
    """旧 DB 快照只能延续业务选项，不得恢复旧 worker/解释器。"""
    current = OCRConfig(
        allowed_providers=("paddle-ocr",),
        paddle_python="/current/paddle-python",
        paddle_worker_script="/current/paddle-worker.py",
        paddle_server_python="/current/server-python",
        paddle_server_url="http://127.0.0.1:18119/v1",
        model_path="/current/models/deepseek",
        max_tokens=4096,
        production_runtime=True,
    )
    pipeline = MagicMock()
    pipeline.config = PipelineConfig(ocr=current)
    manager = TaskManager(
        pipeline=pipeline,
        scheduler=None,
        storage=_make_storage(tmp_path),
    )
    historical = OCRConfig(
        model="deepseek/ocr-2",
        allowed_providers=None,
        paddle_python="/old/paddle-python",
        paddle_worker_script="/old/source/scripts/paddle.py",
        paddle_server_python="/old/server-python",
        paddle_server_url="http://old-runtime.invalid/v1",
        model_path="/old/models/deepseek",
        exclude_images=["drop.png"],
        crop_boxes={"keep.png": (1, 2, 30, 40)},
        max_tokens=123,
        production_runtime=False,
    )

    rebound = manager.rebind_ocr_for_runtime(historical)

    assert rebound is not None
    assert rebound.model == current.model
    assert rebound.exclude_images == ["drop.png"]
    assert rebound.crop_boxes == {"keep.png": (1, 2, 30, 40)}
    assert rebound.allowed_providers == ("paddle-ocr",)
    assert rebound.paddle_python == "/current/paddle-python"
    assert rebound.paddle_worker_script == "/current/paddle-worker.py"
    assert rebound.paddle_server_python == "/current/server-python"
    assert rebound.paddle_server_url == "http://127.0.0.1:18119/v1"
    assert rebound.model_path == "/current/models/deepseek"
    assert rebound.max_tokens == 4096
    assert rebound.production_runtime is True


class _RecordingStorage(LocalFileSystemStorage):
    """记录 TaskManager 的 Storage 边界调用，并可注入故障。"""

    def __init__(self, root: Path) -> None:
        super().__init__({
            StorageArea.OUTPUTS: root / "outputs",
            StorageArea.UPLOADS: root / "uploads",
        })
        self.absorbed: list[tuple[Path, str]] = []
        self.deleted_prefixes: list[str] = []
        self.get_keys: list[str] = []
        self.put_keys: list[str] = []
        self.fail_absorb = False
        self.fail_delete = False

    async def absorb(self, local_dir: Path, prefix: str) -> None:
        self.absorbed.append((local_dir, prefix))
        if self.fail_absorb:
            raise RuntimeError("absorb boom")
        await super().absorb(local_dir, prefix)

    async def delete_prefix(self, prefix: str) -> int:
        self.deleted_prefixes.append(prefix)
        if self.fail_delete:
            raise OSError("delete boom")
        return await super().delete_prefix(prefix)

    async def put(self, key: str, data: bytes | Path) -> None:
        self.put_keys.append(key)
        await super().put(key, data)

    async def get_bytes(self, key: str) -> bytes:
        self.get_keys.append(key)
        return await super().get_bytes(key)


class _BlockingAbsorbStorage(_RecordingStorage):
    """在 absorb 暂停，制造 resume 与 delete 的确定性交错。"""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.absorb_started = asyncio.Event()
        self.release_absorb = asyncio.Event()

    async def absorb(self, local_dir: Path, prefix: str) -> None:
        self.absorbed.append((local_dir, prefix))
        self.absorb_started.set()
        await self.release_absorb.wait()
        await LocalFileSystemStorage.absorb(self, local_dir, prefix)


class _BlockingDeleteStorage(_RecordingStorage):
    """让 delete_prefix 在确定点暂停，用于验证取消时 marker 生命周期。"""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.delete_started = asyncio.Event()
        self.release_delete = asyncio.Event()

    async def delete_prefix(self, prefix: str) -> int:
        self.deleted_prefixes.append(prefix)
        self.delete_started.set()
        await self.release_delete.wait()
        return await LocalFileSystemStorage.delete_prefix(self, prefix)


def _make_completed_task(
    task_id: str,
    output_dir: Path,
    results: list[PipelineResult],
) -> Task:
    """直接构造一个 COMPLETED 的 Task（跳过 pipeline）。"""
    return Task(
        task_id=task_id,
        status=TaskStatus.COMPLETED,
        image_dir=str(output_dir / "imgs"),
        output_dir=str(output_dir),
        results=results,
    )


class TestCreateTask:
    """create_task 基本行为"""

    def test_create_task_generates_id_and_default_output_dir(self) -> None:
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/tmp/imgs")  # noqa: S108

        assert task.status is TaskStatus.PENDING
        assert task.image_dir == "/tmp/imgs"  # noqa: S108
        # 默认 output_dir 为 tempfile 下的 docrestore_<task_id>
        assert task.output_dir.endswith(f"docrestore_{task.task_id}")
        # task_id 为 8 位 hex
        assert len(task.task_id) == 8
        # 写入了内存
        assert mgr.get_task(task.task_id) is task

    def test_create_task_respects_explicit_output_dir(self) -> None:
        mgr = _make_manager()
        task = mgr.create_task(
            image_dir="/tmp/i", output_dir="/tmp/o",  # noqa: S108
        )
        assert task.output_dir == "/tmp/o"  # noqa: S108

    def test_default_output_uses_injected_storage_root(
        self, tmp_path: Path,
    ) -> None:
        storage = _make_storage(tmp_path)
        mgr = _make_manager(storage=storage)

        task = mgr.create_task(image_dir="/tmp/imgs")  # noqa: S108

        assert mgr.storage is storage
        assert Path(task.output_dir).parent == (tmp_path / "outputs").resolve()

    def test_explicit_output_rejected_while_directory_is_deleting(
        self, tmp_path: Path,
    ) -> None:
        storage = _make_storage(tmp_path)
        mgr = _make_manager(storage=storage)
        output_dir = str(tmp_path / "outputs" / "shared")
        mgr._deleting_output_prefixes.add(
            storage.key_for_path(StorageArea.OUTPUTS, Path(output_dir)),
        )

        with pytest.raises(OutputDirectoryDeletingError) as exc_info:
            mgr.create_task(
                image_dir="/tmp/imgs", output_dir=output_dir,  # noqa: S108
            )

        assert exc_info.value.output_dir == output_dir

    def test_explicit_output_alias_rejected_by_canonical_marker(
        self, tmp_path: Path,
    ) -> None:
        """同一目录的软链别名不能绕过删除中 marker。"""
        storage = _make_storage(tmp_path)
        mgr = _make_manager(storage=storage)
        real = tmp_path / "outputs" / "real"
        real.mkdir(parents=True)
        alias = tmp_path / "outputs" / "alias"
        alias.symlink_to(real, target_is_directory=True)
        mgr._deleting_output_prefixes.add(
            storage.key_for_path(StorageArea.OUTPUTS, real),
        )

        with pytest.raises(OutputDirectoryDeletingError):
            mgr.create_task(image_dir="/tmp/imgs", output_dir=str(alias))  # noqa: S108

    def test_output_through_deleting_branch_cannot_be_registered(
        self, tmp_path: Path,
    ) -> None:
        """新写者不能在清理核对完持有人后开始依赖即将移除的别名。"""
        storage = _make_storage(tmp_path)
        mgr = _make_manager(storage=storage)
        root = tmp_path / "outputs"
        branch = root / "branch"
        branch.mkdir(parents=True)
        (root / "data").mkdir()
        (branch / "link").symlink_to("../data", target_is_directory=True)
        alias = root / "through"
        alias.symlink_to("branch/link", target_is_directory=True)
        mgr._deleting_output_prefixes.add(
            storage.key_for_path(StorageArea.OUTPUTS, branch),
        )
        with pytest.raises(OutputDirectoryDeletingError):
            mgr.create_task(image_dir=str(tmp_path), output_dir=str(alias / "child"))
        mgr.create_task(str(tmp_path), str(root / "data" / "child"))


class TestGetTaskAsync:
    """get_task_async：内存优先 + DB fallback"""

    @pytest.mark.asyncio
    async def test_returns_memory_hit_without_db_call(self) -> None:
        db = AsyncMock(spec=TaskDatabase)
        mgr = _make_manager(db=db)
        task = mgr.create_task(image_dir="/x")
        # 避免触发后台持久化对 AsyncMock 的实际调用
        db.insert_task = AsyncMock(return_value=None)

        result = await mgr.get_task_async(task.task_id)

        assert result is task
        db.get_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_none_when_no_memory_no_db(self) -> None:
        mgr = _make_manager()
        result = await mgr.get_task_async("unknown-id")
        assert result is None

    @pytest.mark.asyncio
    async def test_falls_back_to_db_on_memory_miss(self) -> None:
        db = AsyncMock(spec=TaskDatabase)
        db.get_task = AsyncMock(
            return_value=TaskRow(
                task_id="zzz",
                status="failed",
                image_dir="/x",
                output_dir="/y",
                llm=None,
                ocr=None,
                pii=None,
                code=None,
                error="boom",
                created_at="2026-04-08T10:00:00",
                updated_at="2026-04-08T11:00:00",
            ),
        )
        mgr = _make_manager(db=db)

        result = await mgr.get_task_async("zzz")

        assert result is not None
        assert result.task_id == "zzz"
        assert result.status is TaskStatus.FAILED
        assert result.error == "boom"
        db.get_task.assert_awaited_once_with("zzz")

    @pytest.mark.asyncio
    async def test_db_exception_returns_none(self) -> None:
        """DB 查询异常时应返回 None 而不是抛出。"""
        db = AsyncMock(spec=TaskDatabase)
        db.get_task = AsyncMock(side_effect=RuntimeError("db broken"))
        mgr = _make_manager(db=db)

        result = await mgr.get_task_async("zzz")
        assert result is None


class TestUpdateResultMarkdown:
    """update_result_markdown：状态/索引校验 + 落盘"""

    @pytest.mark.asyncio
    async def test_rejects_missing_task(self, tmp_path: Path) -> None:
        mgr = _make_manager()
        err = await mgr.update_result_markdown(
            "nope", 0, "new content",
        )
        assert err == "任务不存在"

    @pytest.mark.asyncio
    async def test_rejects_incomplete_task(self, tmp_path: Path) -> None:
        mgr = _make_manager()
        task = mgr.create_task(image_dir=str(tmp_path))
        # 仍是 PENDING
        err = await mgr.update_result_markdown(
            task.task_id, 0, "x",
        )
        assert err == "任务未完成，无法编辑"

    @pytest.mark.asyncio
    async def test_rejects_index_out_of_range(
        self, tmp_path: Path,
    ) -> None:
        mgr = _make_manager()
        result = PipelineResult(
            output_path=tmp_path / "doc.md",
            markdown="原文",
        )
        (tmp_path / "doc.md").write_text("原文", encoding="utf-8")
        task = _make_completed_task("t1", tmp_path, [result])
        mgr._tasks[task.task_id] = task

        assert (
            await mgr.update_result_markdown(task.task_id, -1, "x")
            == "文档索引越界"
        )
        assert (
            await mgr.update_result_markdown(task.task_id, 99, "x")
            == "文档索引越界"
        )

    @pytest.mark.asyncio
    async def test_success_writes_file_and_updates_memory(
        self, tmp_path: Path,
    ) -> None:
        mgr = _make_manager()
        out = tmp_path / "doc.md"
        out.write_text("旧内容", encoding="utf-8")
        result = PipelineResult(output_path=out, markdown="旧内容")
        task = _make_completed_task("t2", tmp_path, [result])
        mgr._tasks[task.task_id] = task

        err = await mgr.update_result_markdown(
            task.task_id, 0, "新内容",
        )
        assert err is None

        # 落盘生效
        assert out.read_text(encoding="utf-8") == "新内容"
        # 内存同步
        assert task.results[0].markdown == "新内容"

    @pytest.mark.asyncio
    async def test_success_writes_both_markdown_objects_via_storage(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        mgr = _make_manager(storage=storage)
        out_dir = tmp_path / "outputs" / "task"
        out_dir.mkdir(parents=True)
        out = out_dir / "document.md"
        out.write_text("旧内容", encoding="utf-8")
        result = PipelineResult(output_path=out, markdown="旧内容")
        task = _make_completed_task("storage-edit", out_dir, [result])
        mgr._tasks[task.task_id] = task

        err = await mgr.update_result_markdown(
            task.task_id, 0, "新内容",
        )

        assert err is None
        assert storage.put_keys == [
            f"outputs/task/{ANCHORED_DOCUMENT_FILENAME}",
            "outputs/task/document.md",
        ]

    @pytest.mark.asyncio
    async def test_rejects_out_of_root_output_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """output_dir 越界（不在受信工作根下）→ 拒绝写入、不落盘（#62 写 sink）。"""
        root = tmp_path / "root"
        root.mkdir()
        monkeypatch.setenv("DOCRESTORE_WORK_ROOT", str(root))
        outside = tmp_path / "outside"
        outside.mkdir()
        out = outside / "doc.md"
        out.write_text("旧内容", encoding="utf-8")
        result = PipelineResult(output_path=out, markdown="旧内容")
        task = _make_completed_task("t-oob", outside, [result])
        storage = LocalFileSystemStorage({
            StorageArea.OUTPUTS: root,
            StorageArea.UPLOADS: root / "uploads",
        })
        mgr = _make_manager(storage=storage)
        mgr._tasks[task.task_id] = task

        err = await mgr.update_result_markdown(task.task_id, 0, "新内容")
        assert err is not None
        assert "越界" in err
        # 未落盘：原文件内容保持不变
        assert out.read_text(encoding="utf-8") == "旧内容"

    @pytest.mark.asyncio
    async def test_rejects_result_from_sibling_task_prefix(
        self, tmp_path: Path,
    ) -> None:
        """同 Storage 根内的兄弟任务结果也不能借 DB 篡改被覆盖。"""
        storage = _make_storage(tmp_path)
        mgr = _make_manager(storage=storage)
        own = tmp_path / "outputs" / "own"
        sibling = tmp_path / "outputs" / "sibling"
        own.mkdir(parents=True)
        sibling.mkdir()
        sibling_doc = sibling / "document.md"
        sibling_doc.write_text("secret", encoding="utf-8")
        task = _make_completed_task(
            "cross-prefix",
            own,
            [PipelineResult(output_path=sibling_doc, markdown="secret")],
        )
        mgr._tasks[task.task_id] = task

        err = await mgr.update_result_markdown(task.task_id, 0, "overwrite")

        assert err is not None
        assert "当前任务目录" in err
        assert sibling_doc.read_text(encoding="utf-8") == "secret"


class TestResumeBoundary:
    """resume_task 复用持久化 output_dir 的边界守卫（#62，关联 #34）。"""

    @pytest.mark.asyncio
    async def test_resume_rejects_out_of_root_output_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """resume 复用越界 output_dir → 返回错误串拒绝续跑，不建新任务。"""
        root = tmp_path / "root"
        root.mkdir()
        monkeypatch.setenv("DOCRESTORE_WORK_ROOT", str(root))
        outside = tmp_path / "outside"
        task = Task(
            task_id="t-resume-oob",
            status=TaskStatus.FAILED,
            image_dir=str(outside / "imgs"),
            output_dir=str(outside),
        )
        storage = LocalFileSystemStorage({
            StorageArea.OUTPUTS: root,
            StorageArea.UPLOADS: root / "uploads",
        })
        mgr = _make_manager(storage=storage)
        mgr._tasks[task.task_id] = task

        result = await mgr.resume_task(task.task_id)
        assert isinstance(result, str)
        assert "越界" in result
        # 未创建新任务（内存仅原任务一条）
        assert len(mgr._tasks) == 1


class TestCancelTask:
    """cancel_task 三分支"""

    @pytest.mark.asyncio
    async def test_returns_none_when_task_missing(self) -> None:
        mgr = _make_manager()
        assert await mgr.cancel_task("nope") is None

    @pytest.mark.asyncio
    async def test_rejects_completed_task(self, tmp_path: Path) -> None:
        mgr = _make_manager()
        task = _make_completed_task("done", tmp_path, [])
        mgr._tasks[task.task_id] = task

        err = await mgr.cancel_task(task.task_id)
        assert err is not None
        assert "无法取消" in err

    @pytest.mark.asyncio
    async def test_cancels_pending_task(self) -> None:
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/x")

        err = await mgr.cancel_task(task.task_id)

        assert err == ""
        assert task.status is TaskStatus.FAILED
        assert task.error == "用户取消"

    @pytest.mark.asyncio
    async def test_cancel_publishes_terminal_frame(self) -> None:
        """#43：cancel 成功后向订阅者发终结帧，已订阅的 WS 不再永久挂起。"""
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/x")  # PENDING，progress 为 None
        q = await mgr.subscribe_progress(task.task_id)
        assert q is not None
        assert q.empty()  # 无初始帧 seed（progress 为 None）

        err = await mgr.cancel_task(task.task_id)
        assert err == ""

        frame = q.get_nowait()
        assert frame.stage == "failed"
        assert frame.message_key == "progress.cancelled"

    @pytest.mark.asyncio
    async def test_cancels_running_task_and_triggers_bg_cancel(
        self,
    ) -> None:
        """注册了后台 asyncio.Task 时应调用其 cancel()。"""
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/x")

        # 构造一个长时运行的 asyncio.Task，用于验证 cancel() 被调用
        async def _forever() -> None:
            await asyncio.sleep(3600)

        bg = asyncio.create_task(_forever())
        mgr.register_running_task(task.task_id, bg)

        err = await mgr.cancel_task(task.task_id)
        assert err == ""
        # 让 loop 处理一次 cancel 传播
        await asyncio.sleep(0)
        assert bg.cancelled() or bg.done()


class TestFinalizeRace:
    """终态转换串行化（issue #12）：先到终态者赢，杜绝 cancel/complete 双写。"""

    @pytest.mark.asyncio
    async def test_first_terminal_wins_then_rejects(self) -> None:
        """第一次到达终态生效，后续转换被拒、状态不被覆盖。"""
        mgr = _make_manager()
        mgr._tasks["t"] = Task(
            task_id="t", status=TaskStatus.PROCESSING,
            image_dir="x", output_dir="y",
        )
        assert await mgr._finalize("t", TaskStatus.COMPLETED) is True
        assert mgr._tasks["t"].status is TaskStatus.COMPLETED
        # 后到的 FAILED 被拒
        assert await mgr._finalize(
            "t", TaskStatus.FAILED, error="boom",
        ) is False
        assert mgr._tasks["t"].status is TaskStatus.COMPLETED
        assert mgr._tasks["t"].error is None

    @pytest.mark.asyncio
    async def test_cancelled_not_overwritten_to_completed(self) -> None:
        """cancel 抢先置 FAILED 后，run_task 成功路径不得改回 COMPLETED。"""
        mgr = _make_manager()
        mgr._tasks["t"] = Task(
            task_id="t", status=TaskStatus.PROCESSING,
            image_dir="x", output_dir="y",
        )
        assert await mgr._finalize(
            "t", TaskStatus.FAILED, error="用户取消",
        ) is True
        # run_task 成功路径试图置 COMPLETED → 被拒
        assert await mgr._finalize(
            "t", TaskStatus.COMPLETED, results=[],
        ) is False
        assert mgr._tasks["t"].status is TaskStatus.FAILED
        assert mgr._tasks["t"].error == "用户取消"

    @pytest.mark.asyncio
    async def test_finalize_missing_task_returns_false(self) -> None:
        mgr = _make_manager()
        assert await mgr._finalize("ghost", TaskStatus.COMPLETED) is False

    @pytest.mark.asyncio
    async def test_unrenderable_production_exception_still_finalizes_failed(
        self,
        tmp_path: Path,
    ) -> None:
        """异常摘要不得因第三方 __str__ 再抛错而把任务留在 PROCESSING。"""

        class UnrenderableError(Exception):
            def __str__(self) -> str:
                raise KeyboardInterrupt

        pipeline = MagicMock()
        pipeline.config = PipelineConfig(
            ocr=OCRConfig(production_runtime=True),
            debug=False,
        )
        mgr = TaskManager(
            pipeline=pipeline,
            scheduler=None,
            storage=_make_storage(tmp_path),
        )
        task = Task(
            task_id="unrenderable",
            status=TaskStatus.PROCESSING,
            image_dir="input",
            output_dir=str(tmp_path / "outputs" / "unrenderable"),
        )
        mgr._tasks[task.task_id] = task

        await mgr._handle_unexpected_failure(
            task.task_id,
            task,
            UnrenderableError(),
        )

        assert task.status is TaskStatus.FAILED
        assert task.error is not None
        assert task.error.startswith("TASK_PROCESSING_FAILED; ref=hmac-sha256:")


class TestTaskOutputStorage:
    """run_task 的完整输出工作区与失败收回语义。"""

    @pytest.mark.parametrize(
        ("code", "ppt"),
        [
            pytest.param(None, None, id="document"),
            pytest.param(CodeRestoreConfig(enable=True), None, id="code"),
            pytest.param(
                None,
                PowerPointRestoreConfig(enable=True),
                id="ppt",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_run_uses_workspace_and_absorbs_before_completion(
        self,
        tmp_path: Path,
        code: CodeRestoreConfig | None,
        ppt: PowerPointRestoreConfig | None,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        pipeline = MagicMock()
        pipeline.config.debug = False

        async def _process_tree(**kwargs: object) -> list[PipelineResult]:
            output_dir = kwargs["output_dir"]
            assert isinstance(output_dir, Path)
            (output_dir / "document.md").write_text(
                "# 完成", encoding="utf-8",
            )
            return [
                PipelineResult(
                    output_path=output_dir / "document.md",
                    markdown="# 完成",
                ),
            ]

        pipeline.process_tree = AsyncMock(side_effect=_process_tree)
        mgr = TaskManager(pipeline=pipeline, storage=storage)
        task = mgr.create_task(
            image_dir=str(tmp_path / "images"),
            code=code,
            ppt=ppt,
        )

        await mgr.run_task(task.task_id)

        assert task.status is TaskStatus.COMPLETED
        pipeline.process_tree.assert_awaited_once()
        call = pipeline.process_tree.await_args
        assert call is not None
        assert call.kwargs["code"] is code
        assert call.kwargs["ppt"] is ppt
        assert len(storage.absorbed) == 1
        workspace, prefix = storage.absorbed[0]
        assert workspace == Path(task.output_dir)
        assert prefix == storage.key_for_path(
            StorageArea.OUTPUTS, Path(task.output_dir),
        )

    @pytest.mark.asyncio
    async def test_pipeline_error_kept_when_failure_absorb_also_fails(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        storage.fail_absorb = True
        pipeline = MagicMock()
        pipeline.config.debug = False
        pipeline.process_tree = AsyncMock(
            side_effect=ValueError("pipeline boom"),
        )
        mgr = TaskManager(pipeline=pipeline, storage=storage)
        task = mgr.create_task(image_dir=str(tmp_path / "images"))

        await mgr.run_task(task.task_id)

        assert task.status is TaskStatus.FAILED
        assert task.error is not None
        assert "ValueError: pipeline boom" in task.error
        assert len(storage.absorbed) == 1

    @pytest.mark.asyncio
    async def test_cancellation_kept_when_failure_absorb_also_fails(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        storage.fail_absorb = True
        pipeline = MagicMock()
        pipeline.config.debug = False
        pipeline.process_tree = AsyncMock(
            side_effect=asyncio.CancelledError,
        )
        mgr = TaskManager(pipeline=pipeline, storage=storage)
        task = mgr.create_task(image_dir=str(tmp_path / "images"))

        await mgr.run_task(task.task_id)

        assert task.status is TaskStatus.FAILED
        assert task.error == "任务取消"
        assert len(storage.absorbed) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("interrupted", [True, False])
    async def test_absorb_keeps_claim_during_repeated_cancellation(
        self, tmp_path: Path, interrupted: bool,
    ) -> None:
        storage = _BlockingAbsorbStorage(tmp_path)
        pipeline = MagicMock()
        pipeline.process_tree = AsyncMock(
            side_effect=asyncio.CancelledError if interrupted else None,
            return_value=[],
        )
        manager = TaskManager(pipeline=pipeline, storage=storage)
        task = manager.create_task(str(tmp_path / "images"))
        running = asyncio.create_task(manager.run_task(task.task_id))
        try:
            await asyncio.wait_for(storage.absorb_started.wait(), timeout=2)
            running.cancel()
            await asyncio.sleep(0)
            running.cancel()
            done, _ = await asyncio.wait({running}, timeout=0.1)
            assert not done
            with pytest.raises(OutputDirectoryBusyError):
                manager.create_task(task.image_dir, task.output_dir)
        finally:
            storage.release_absorb.set()
            await asyncio.gather(running, return_exceptions=True)
            await manager.shutdown()
        assert len(storage.absorbed) == 1
        assert manager.create_task(task.image_dir, task.output_dir)

    @pytest.mark.asyncio
    async def test_cancel_waits_for_absorb_and_blocks_prefix_reuse(
        self, tmp_path: Path,
    ) -> None:
        """终态可见到旧工作区收尾完成之间，delete/resume/create 都必须拒绝。"""
        storage = _BlockingAbsorbStorage(tmp_path)
        pipeline = MagicMock()
        pipeline.config.debug = False
        process_started = asyncio.Event()

        async def _process_tree(**_kwargs: object) -> list[PipelineResult]:
            process_started.set()
            await asyncio.Future()
            return []

        pipeline.process_tree = AsyncMock(side_effect=_process_tree)
        mgr = TaskManager(pipeline=pipeline, storage=storage)
        task = mgr.create_task(image_dir=str(tmp_path / "images"))
        running = asyncio.create_task(mgr.run_task(task.task_id))
        mgr.register_running_task(task.task_id, running)
        await asyncio.wait_for(process_started.wait(), timeout=1)

        cancelling = asyncio.create_task(mgr.cancel_task(task.task_id))
        await asyncio.wait_for(storage.absorb_started.wait(), timeout=1)

        assert task.status is TaskStatus.FAILED
        assert not cancelling.done()
        delete_result = await mgr.delete_task(task.task_id)
        resume_result = await mgr.resume_task(task.task_id)
        assert delete_result is not None
        assert "收尾" in delete_result
        assert isinstance(resume_result, str)
        assert "收尾" in resume_result
        with pytest.raises(OutputDirectoryBusyError):
            mgr.create_task(
                image_dir=task.image_dir,
                output_dir=task.output_dir,
            )

        storage.release_absorb.set()
        assert await asyncio.wait_for(cancelling, timeout=1) == ""
        assert running.done()
        assert mgr._active_output_prefixes == set()

    @pytest.mark.asyncio
    async def test_debug_error_is_written_via_storage(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        pipeline = MagicMock()
        pipeline.config.debug = True
        pipeline.process_tree = AsyncMock(side_effect=RuntimeError("boom"))
        mgr = TaskManager(pipeline=pipeline, storage=storage)
        task = mgr.create_task(image_dir=str(tmp_path / "images"))

        await mgr.run_task(task.task_id)

        assert any(
            key.endswith("/debug/error.txt") for key in storage.put_keys
        )


class TestDeleteTask:
    """delete_task 三分支"""

    @pytest.mark.asyncio
    async def test_returns_none_when_missing(self) -> None:
        mgr = _make_manager()
        assert await mgr.delete_task("nope") is None

    @pytest.mark.asyncio
    async def test_rejects_running_task(self) -> None:
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/x")
        task.status = TaskStatus.PROCESSING

        err = await mgr.delete_task(task.task_id)
        assert err == "任务运行中，请先取消"

    @pytest.mark.asyncio
    async def test_removes_output_dir_and_memory(
        self, tmp_path: Path,
    ) -> None:
        mgr = _make_manager()
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "doc.md").write_text("x", encoding="utf-8")

        task = _make_completed_task("dd", out_dir, [])
        mgr._tasks[task.task_id] = task

        err = await mgr.delete_task(task.task_id)

        assert err == ""
        assert not out_dir.exists()
        assert mgr.get_task(task.task_id) is None

    @pytest.mark.asyncio
    async def test_deletes_via_db_when_configured(
        self, tmp_path: Path,
    ) -> None:
        """配置了 DB 时应调用 db.delete_task。"""
        db = AsyncMock(spec=TaskDatabase)
        db.delete_task = AsyncMock(return_value=True)
        mgr = _make_manager(db=db)
        task = _make_completed_task("dd", tmp_path, [])
        mgr._tasks[task.task_id] = task

        await mgr.delete_task(task.task_id)

        db.delete_task.assert_awaited_once_with(task.task_id)

    @pytest.mark.asyncio
    async def test_db_delete_failure_returns_error_not_success(
        self, tmp_path: Path,
    ) -> None:
        """DB 删除失败不能再报成功（否则重启后幽灵任务回来）：返回错误消息。"""
        db = AsyncMock(spec=TaskDatabase)
        db.delete_task = AsyncMock(side_effect=RuntimeError("db boom"))
        mgr = _make_manager(db=db)
        task = _make_completed_task("dd", tmp_path, [])
        mgr._tasks[task.task_id] = task

        err = await mgr.delete_task(task.task_id)

        assert err  # 非空错误字符串，而非 "" 成功
        assert "db boom" in err

    @pytest.mark.asyncio
    async def test_storage_delete_failure_keeps_all_metadata(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        storage.fail_delete = True
        db = AsyncMock(spec=TaskDatabase)
        mgr = _make_manager(db=db, storage=storage)
        out_dir = tmp_path / "outputs" / "task"
        out_dir.mkdir(parents=True)
        task = _make_completed_task("storage-fail", out_dir, [])
        mgr._tasks[task.task_id] = task
        db.list_tasks = AsyncMock(return_value=TaskListResult(
            tasks=[TaskListItem(
                task_id=task.task_id,
                status=task.status.value,
                image_dir=task.image_dir,
                output_dir=task.output_dir,
                error=task.error,
                created_at=task.created_at.isoformat(),
                result_count=0,
            )],
            total=1,
            page=1,
            page_size=200,
        ))

        with pytest.raises(OSError, match="delete boom"):
            await mgr.delete_task(task.task_id)

        assert mgr.get_task(task.task_id) is task
        db.delete_task.assert_not_awaited()
        assert (
            storage.key_for_path(StorageArea.OUTPUTS, Path(task.output_dir))
            not in mgr._deleting_output_prefixes
        )

    @pytest.mark.asyncio
    async def test_db_failure_after_storage_delete_is_retryable(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        db = AsyncMock(spec=TaskDatabase)
        db.delete_task = AsyncMock(
            side_effect=[RuntimeError("db boom"), True],
        )
        mgr = _make_manager(db=db, storage=storage)
        out_dir = tmp_path / "outputs" / "task"
        out_dir.mkdir(parents=True)
        (out_dir / "document.md").write_text("x", encoding="utf-8")
        task = _make_completed_task("db-retry", out_dir, [])
        mgr._tasks[task.task_id] = task
        db.list_tasks = AsyncMock(return_value=TaskListResult(
            tasks=[TaskListItem(
                task_id=task.task_id,
                status=task.status.value,
                image_dir=task.image_dir,
                output_dir=task.output_dir,
                error=task.error,
                created_at=task.created_at.isoformat(),
                result_count=0,
            )],
            total=1,
            page=1,
            page_size=200,
        ))

        first = await mgr.delete_task(task.task_id)

        assert first is not None
        assert "db boom" in first
        assert not out_dir.exists()
        assert mgr.get_task(task.task_id) is task

        second = await mgr.delete_task(task.task_id)

        assert second == ""
        assert mgr.get_task(task.task_id) is None
        assert len(storage.deleted_prefixes) == 2

    @pytest.mark.asyncio
    async def test_symlink_alias_counts_as_shared_prefix(
        self, tmp_path: Path,
    ) -> None:
        """同一 canonical prefix 的路径别名共享时，删除 A 不得误删 B 产物。"""
        storage = _RecordingStorage(tmp_path)
        mgr = _make_manager(storage=storage)
        real = tmp_path / "outputs" / "shared"
        real.mkdir(parents=True)
        sentinel = real / "document.md"
        sentinel.write_text("keep", encoding="utf-8")
        alias = tmp_path / "outputs" / "alias"
        alias.symlink_to(real, target_is_directory=True)
        first = _make_completed_task("alias-a", real, [])
        second = _make_completed_task("alias-b", alias, [])
        mgr._tasks[first.task_id] = first
        mgr._tasks[second.task_id] = second

        assert await mgr.delete_task(first.task_id) == ""

        assert sentinel.read_text(encoding="utf-8") == "keep"
        assert mgr.get_task(first.task_id) is None
        assert mgr.get_task(second.task_id) is second
        assert storage.deleted_prefixes == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sibling", [False, True])
    @pytest.mark.parametrize("via", ["direct", "indirect", "relative"])
    async def test_nested_alias_keeps_access_until_last_delete(
        self, tmp_path: Path, sibling: bool, via: str,
    ) -> None:
        """子任务通过父树内的别名读写，删父后别名和实际目录均仍须可用。"""
        mgr = _make_manager(storage=_RecordingStorage(tmp_path))
        root = tmp_path / "outputs" / "parent"
        real = (root.parent if sibling else root) / "data" / "volume"
        real.mkdir(parents=True)
        alias = root / "links" / "alias"
        alias.parent.mkdir(parents=True)
        alias.symlink_to(real.parent, target_is_directory=True)
        if via == "indirect":
            indirect = root.parent / "external"
            indirect.symlink_to(
                alias.relative_to(root.parent), target_is_directory=True,
            )
            alias = indirect
        elif via == "relative":
            transit = root / "extra"
            transit.mkdir()
            (transit / "private.md").write_text("private")
            alias = transit / ".." / "links" / "alias"
        shared = alias / real.name
        private = root / "links" / "private.md"
        private.write_text("private")
        (real / "document.md").write_text("shared")
        mgr._tasks["parent"] = _make_completed_task("parent", root, [])
        mgr._tasks["child"] = _make_completed_task("child", shared, [])
        assert await mgr.delete_task("parent") == ""
        assert not private.exists()
        assert not (root / "extra" / "private.md").exists()
        assert (shared / "document.md").read_text() == "shared"
        assert await mgr.delete_task("child") == ""
        assert not (real / "document.md").exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running", [False, True])
    async def test_unclaimed_writer_keeps_its_route_to_another_branch(
        self, tmp_path: Path, running: bool,
    ) -> None:
        """待启动和归属核对中的任务仍依赖其登记路径上的链接。"""
        mgr = _make_manager(storage=_RecordingStorage(tmp_path))
        root = tmp_path / "outputs" / "parent"
        real = root.parent / "data" / "volume"
        real.mkdir(parents=True)
        root.mkdir()
        alias = root / "through"
        alias.symlink_to(real.parent, target_is_directory=True)
        private = root / "private.md"
        private.write_text("private")
        mgr._tasks["parent"] = _make_completed_task("parent", root, [])
        task = mgr.create_task(str(tmp_path), str(alias / real.name))
        entered, release = asyncio.Event(), asyncio.Event()
        lookup = mgr._output_peers

        async def blocked(
            other: Task, prefix: str, *, include_older: bool = False,
        ) -> object:
            if other is task:
                entered.set()
                await asyncio.wait_for(release.wait(), 5)
            return await lookup(other, prefix, include_older=include_older)

        process = AsyncMock(return_value=[])
        with (
            patch.object(mgr, "_output_peers", side_effect=blocked),
            patch.object(mgr.pipeline, "process_tree", process),
        ):
            runner = (asyncio.create_task(mgr.run_task(task.task_id))
                      if running else None)
            try:
                if runner:
                    await asyncio.wait_for(entered.wait(), 5)
                assert not task.output_claimed
                assert await mgr.delete_task("parent") == ""
                assert not private.exists()
                assert Path(task.output_dir).resolve() == real
            finally:
                release.set()
                if runner:
                    await runner
            if not runner:
                await mgr.run_task(task.task_id)
            process.assert_awaited_once()
            assert process.await_args is not None
            assert process.await_args.kwargs["output_dir"] == real

    @pytest.mark.asyncio
    async def test_cancelled_delete_keeps_marker_until_storage_finishes(
        self, tmp_path: Path,
    ) -> None:
        """取消 delete_task 也要等真实删除结束，期间同 prefix 不可复用。"""
        storage = _BlockingDeleteStorage(tmp_path)
        mgr = _make_manager(storage=storage)
        out = tmp_path / "outputs" / "task"
        out.mkdir(parents=True)
        (out / "document.md").write_text("x", encoding="utf-8")
        task = _make_completed_task("cancel-delete", out, [])
        mgr._tasks[task.task_id] = task
        prefix = storage.key_for_path(StorageArea.OUTPUTS, out)

        deleting = asyncio.create_task(mgr.delete_task(task.task_id))
        await asyncio.wait_for(storage.delete_started.wait(), timeout=1)
        deleting.cancel()
        await asyncio.sleep(0)

        assert prefix in mgr._deleting_output_prefixes
        with pytest.raises(OutputDirectoryDeletingError):
            mgr.create_task(
                image_dir="/images",
                output_dir=str(out),
            )

        storage.release_delete.set()
        with pytest.raises(asyncio.CancelledError):
            await deleting

        assert prefix not in mgr._deleting_output_prefixes
        assert not out.exists()
        # DB/内存提交尚未发生，取消后记录保留，下一次删除可幂等收敛。
        assert mgr.get_task(task.task_id) is task


class TestDeleteTaskBoundary:
    """delete_task rmtree 前的边界二次校验（#34 TOCTOU 防御）。"""

    @pytest.mark.asyncio
    async def test_refuses_outbounds_and_keeps_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """output_dir 在工作根之外 → 拒删、返回告警串、目录与内容完好无损。"""
        root = tmp_path / "root"
        root.mkdir()
        monkeypatch.setenv("DOCRESTORE_WORK_ROOT", str(root))

        outside = tmp_path / "precious"
        outside.mkdir()
        sentinel = outside / "keep.txt"
        sentinel.write_text("勿删", encoding="utf-8")

        storage = _make_storage(root)
        mgr = _make_manager(storage=storage)
        task = _make_completed_task("oob", outside, [])
        mgr._tasks[task.task_id] = task

        err = await mgr.delete_task(task.task_id)

        assert err  # 非空告警串 = 拒删
        assert outside.exists()
        assert sentinel.exists()
        # 任务保留在列表里，让用户/管理员察觉异常而非静默丢记录
        assert mgr.get_task(task.task_id) is task

    @pytest.mark.asyncio
    async def test_allows_inbounds_under_custom_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """自定义工作根下的 output_dir 正常删除（回归：守卫不误杀合法删除）。"""
        root = tmp_path / "root"
        root.mkdir()
        monkeypatch.setenv("DOCRESTORE_WORK_ROOT", str(root))

        out_dir = root / "task-out"
        out_dir.mkdir()
        (out_dir / "document.md").write_text("x", encoding="utf-8")

        storage = LocalFileSystemStorage({
            StorageArea.OUTPUTS: root,
            StorageArea.UPLOADS: root / "uploads",
        })
        mgr = _make_manager(storage=storage)
        task = _make_completed_task("inb", out_dir, [])
        mgr._tasks[task.task_id] = task

        err = await mgr.delete_task(task.task_id)

        assert err == ""
        assert not out_dir.exists()
        assert mgr.get_task(task.task_id) is None


class TestRetryTask:
    """retry_task 三分支"""

    @pytest.mark.asyncio
    async def test_returns_none_when_missing(self) -> None:
        mgr = _make_manager()
        assert await mgr.retry_task("nope") is None

    @pytest.mark.asyncio
    async def test_rejects_non_failed_task(self, tmp_path: Path) -> None:
        mgr = _make_manager()
        task = _make_completed_task("done", tmp_path, [])
        mgr._tasks[task.task_id] = task

        err = await mgr.retry_task(task.task_id)
        assert isinstance(err, str)
        assert "仅失败任务可重试" in err

    @pytest.mark.asyncio
    async def test_creates_new_task_from_failed(self) -> None:
        mgr = _make_manager()
        failed = Task(
            task_id="failed-1",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir="/orig/out",
            error="oops",
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.task_id != failed.task_id
        assert new.status is TaskStatus.PENDING
        assert new.image_dir == failed.image_dir

    @pytest.mark.asyncio
    async def test_missing_legacy_output_is_not_recreated_for_mode_probe(
        self, tmp_path: Path,
    ) -> None:
        """retry 的只读旧模式推断不得用 local_workspace 建回已删目录。"""
        storage = _RecordingStorage(tmp_path)
        mgr = _make_manager(storage=storage)
        missing = tmp_path / "outputs" / "missing-old"
        failed = Task(
            task_id="missing-old",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(missing),
            error="oops",
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.output_dir != failed.output_dir
        assert not missing.exists()

    @pytest.mark.asyncio
    async def test_retry_preserves_code_config(self) -> None:
        mgr = _make_manager()
        failed = Task(
            task_id="failed-code",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir="/orig/out",
            code=CodeRestoreConfig(
                enable=True,
                output_files_dir="src",
                secondary_column_ocr=True,
                secondary_column_ocr_scale=3,
            ),
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.code == failed.code
        assert new.code is not None
        assert new.code.secondary_column_ocr is True
        assert new.code.secondary_column_ocr_scale == 3

    @pytest.mark.asyncio
    async def test_retry_preserves_ppt_rectify_choice(self) -> None:
        """PPT 重试沿用显式关闭的矫正开关。"""
        mgr = _make_manager()
        failed = Task(
            task_id="failed-ppt",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir="/orig/out",
            ppt=PowerPointRestoreConfig(enable=True, rectify=False),
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.ppt == failed.ppt
        assert new.ppt is not None
        assert new.ppt.rectify is False

    @pytest.mark.asyncio
    async def test_retry_preserves_auto_crop_choice(self) -> None:
        """失败任务重试沿用 OCR 快照中的自动裁剪关闭状态。"""
        mgr = _make_manager()
        failed = Task(
            task_id="failed-auto-crop",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir="/orig/out",
            ocr=OCRConfig(enable_content_crop=False),
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.ocr == failed.ocr
        assert new.ocr is not None
        assert new.ocr.enable_content_crop is False

    @pytest.mark.asyncio
    async def test_retry_infers_legacy_code_mode_from_output(
        self, tmp_path: Path,
    ) -> None:
        mgr = _make_manager()
        out = tmp_path / "out"
        out.mkdir()
        (out / "files-index.json").write_text("[]", encoding="utf-8")
        failed = Task(
            task_id="legacy-code",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(out),
            code=None,
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.code is not None
        assert new.code.enable is True

    @pytest.mark.asyncio
    async def test_retry_infers_legacy_ppt_mode_from_rectified(
        self, tmp_path: Path,
    ) -> None:
        """旧 retry 丢 ppt 但 output_dir 有 .rectified/ → 推断回 PPT 模式。

        回归（review 第二轮配套）：对称于 code 模式的 files-index.json 推断，
        PPT 用透视矫正产物目录 .rectified/ 作为模式信号，避免静默退回文档模式。
        """
        mgr = _make_manager()
        out = tmp_path / "out"
        (out / ".rectified").mkdir(parents=True)
        (out / ".rectified" / "page_after.png").write_bytes(b"rectified")
        failed = Task(
            task_id="legacy-ppt",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(out),
            ppt=None,
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.ppt is not None
        assert new.ppt.enable is True
        assert new.code is None  # .rectified/ 不触发代码模式推断

    @pytest.mark.asyncio
    async def test_retry_prefers_code_when_both_artifacts_present(
        self, tmp_path: Path,
    ) -> None:
        """旧 output_dir 同时残留 files-index.json 与 .rectified/、且 code/ppt
        快照都丢失：互斥推断优先代码模式（与 pipeline 调度 code→ppt 顺序一致），
        不把 code+ppt 同时 enable 传给 create_task（回归 review #4 配套）。
        """
        mgr = _make_manager()
        out = tmp_path / "out"
        out.mkdir(parents=True)
        (out / "files-index.json").write_text("{}", encoding="utf-8")
        (out / ".rectified").mkdir()
        failed = Task(
            task_id="legacy-both",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(out),
            code=None,
            ppt=None,
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.retry_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.code is not None
        assert new.code.enable is True
        assert new.ppt is None  # 互斥：code 命中 → 不再推断 ppt


class TestResumeTask:
    """resume_task 保留 output_dir，并延续代码模式配置"""

    @pytest.mark.asyncio
    async def test_resume_preserves_code_config(self, tmp_path: Path) -> None:
        mgr = _make_manager()
        # output_dir 须落在受信工作根（默认系统 tempdir）下，否则被 #62 边界守卫拒
        failed = Task(
            task_id="failed-code",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(tmp_path / "out"),
            code=CodeRestoreConfig(
                enable=True,
                output_files_dir="src",
                secondary_column_ocr=True,
                secondary_column_ocr_scale=3,
            ),
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.resume_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.output_dir == failed.output_dir
        assert new.code == failed.code
        assert new.code is not None
        assert new.code.secondary_column_ocr is True
        assert new.code.secondary_column_ocr_scale == 3

    @pytest.mark.asyncio
    async def test_resume_preserves_auto_crop_choice(
        self, tmp_path: Path,
    ) -> None:
        """继续任务复用输出目录时也不能把自动裁剪恢复成默认开启。"""
        mgr = _make_manager()
        failed = Task(
            task_id="failed-auto-crop",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(tmp_path / "out"),
            ocr=OCRConfig(enable_content_crop=False),
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.resume_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.output_dir == failed.output_dir
        assert new.ocr == failed.ocr
        assert new.ocr is not None
        assert new.ocr.enable_content_crop is False

    @pytest.mark.asyncio
    async def test_resume_infers_legacy_code_mode_from_output(
        self, tmp_path: Path,
    ) -> None:
        mgr = _make_manager()
        out = tmp_path / "out"
        (out / "files").mkdir(parents=True)
        failed = Task(
            task_id="legacy-code",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(out),
            code=None,
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.resume_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.output_dir == failed.output_dir
        assert new.code is not None
        assert new.code.enable is True

    @pytest.mark.asyncio
    async def test_resume_preserves_ppt_config(self, tmp_path: Path) -> None:
        """resume 直接沿用已持久化的 task.ppt（正常路径，无需产物推断）。"""
        mgr = _make_manager()
        # output_dir 须落在受信工作根（默认系统 tempdir）下，否则被 #62 边界守卫拒
        failed = Task(
            task_id="failed-ppt",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(tmp_path / "out"),
            ppt=PowerPointRestoreConfig(enable=True, rectify=False),
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.resume_task(failed.task_id)

        assert isinstance(new, Task)
        assert new.output_dir == failed.output_dir
        assert new.ppt == failed.ppt
        assert new.ppt is not None
        assert new.ppt.rectify is False

    @pytest.mark.asyncio
    async def test_resume_clears_cache_inside_workspace_and_absorbs(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        mgr = _make_manager(storage=storage)
        out = tmp_path / "outputs" / "out"
        cache = out / ".exports"
        cache.mkdir(parents=True)
        (cache / "cached.pdf").write_bytes(b"stale")
        failed = Task(
            task_id="resume-storage",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(out),
        )
        mgr._tasks[failed.task_id] = failed

        new = await mgr.resume_task(failed.task_id)

        assert isinstance(new, Task)
        assert not cache.exists()
        assert storage.absorbed == [
            (out.resolve(), "outputs/out"),
        ]

    @pytest.mark.asyncio
    async def test_resume_rejects_deleting_dir_before_touching_cache(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        mgr = _make_manager(storage=storage)
        out = tmp_path / "outputs" / "out"
        cache = out / ".exports"
        cache.mkdir(parents=True)
        cached = cache / "cached.pdf"
        cached.write_bytes(b"keep")
        failed = Task(
            task_id="resume-during-delete",
            status=TaskStatus.FAILED,
            image_dir="/orig/imgs",
            output_dir=str(out),
        )
        mgr._tasks[failed.task_id] = failed
        mgr._deleting_output_prefixes.add(
            storage.key_for_path(StorageArea.OUTPUTS, out),
        )

        result = await mgr.resume_task(failed.task_id)

        assert isinstance(result, str)
        assert "删除" in result
        assert cached.read_bytes() == b"keep"
        assert storage.absorbed == []


class TestListTasksInMemory:
    """无 DB 时从内存分页"""

    @pytest.mark.asyncio
    async def test_list_paginates_by_created_desc(self) -> None:
        mgr = _make_manager()

        # 插入 3 个任务（递增 created_at），期望按倒序返回
        def _insert(tid: str, ts: str, status: TaskStatus) -> None:
            mgr._tasks[tid] = Task(
                task_id=tid,
                status=status,
                image_dir="/",
                output_dir="/",
                created_at=datetime.fromisoformat(ts),
            )

        _insert("t-old", "2026-01-01T00:00:00", TaskStatus.COMPLETED)
        _insert("t-mid", "2026-02-01T00:00:00", TaskStatus.COMPLETED)
        _insert("t-new", "2026-03-01T00:00:00", TaskStatus.FAILED)

        page = await mgr.list_tasks(page=1, page_size=2)
        assert page.total == 3
        assert [t.task_id for t in page.tasks] == ["t-new", "t-mid"]

        page2 = await mgr.list_tasks(page=2, page_size=2)
        assert [t.task_id for t in page2.tasks] == ["t-old"]

    @pytest.mark.asyncio
    async def test_list_filters_by_status(self) -> None:
        mgr = _make_manager()
        mgr._tasks["a"] = Task(
            task_id="a",
            status=TaskStatus.COMPLETED,
            image_dir="/",
            output_dir="/",
        )
        mgr._tasks["b"] = Task(
            task_id="b",
            status=TaskStatus.FAILED,
            image_dir="/",
            output_dir="/",
        )

        only_failed = await mgr.list_tasks(status="failed")
        assert only_failed.total == 1
        assert only_failed.tasks[0].task_id == "b"


class TestCollectReferencedImageDirs:
    """collect_referenced_image_dirs：合并内存 + DB 的 image_dir。

    upload 清理循环用这个集合跳过"仍被任务引用的 upload_dir"，修复
    2026-04-23 的烂图预览 bug（task 复用 upload_dir，1h 后被 rmtree）。
    """

    @pytest.mark.asyncio
    async def test_memory_only_when_no_db(self, tmp_path: Path) -> None:
        mgr = _make_manager()
        dir_a = str(tmp_path / "a")
        dir_b = str(tmp_path / "b")
        mgr._tasks["a"] = Task(
            task_id="a", status=TaskStatus.COMPLETED,
            image_dir=dir_a, output_dir="/",
        )
        mgr._tasks["b"] = Task(
            task_id="b", status=TaskStatus.PROCESSING,
            image_dir=dir_b, output_dir="/",
        )
        mgr._tasks["c"] = Task(
            task_id="c", status=TaskStatus.FAILED,
            image_dir="", output_dir="/",  # 空串应被过滤
        )

        dirs = await mgr.collect_referenced_image_dirs()
        assert dirs == {dir_a, dir_b}

    @pytest.mark.asyncio
    async def test_merges_memory_and_db(self, tmp_path: Path) -> None:
        from docrestore.persistence.database import (
            TaskListItem as DBTaskListItem,
        )
        from docrestore.persistence.database import TaskListResult

        db = MagicMock(spec=TaskDatabase)
        dir_mem = str(tmp_path / "mem-only")
        dir_db = str(tmp_path / "from-db")

        def _fake_list(
            status: str,
            page: int,
            page_size: int,
        ) -> TaskListResult:
            # db 里再多一个 dir_db 的已完成任务
            if status == "completed" and page == 1:
                return TaskListResult(
                    tasks=[
                        DBTaskListItem(
                            task_id="db1",
                            status="completed",
                            image_dir=dir_db,
                            output_dir="/",
                            error=None,
                            created_at="2026-04-23T00:00:00",
                            result_count=1,
                        ),
                    ],
                    total=1,
                    page=1,
                    page_size=page_size,
                )
            return TaskListResult(
                tasks=[], total=0, page=page, page_size=page_size,
            )

        db.list_tasks = AsyncMock(side_effect=_fake_list)

        mgr = _make_manager(db=db)
        mgr._tasks["mem1"] = Task(
            task_id="mem1", status=TaskStatus.PROCESSING,
            image_dir=dir_mem, output_dir="/",
        )

        dirs = await mgr.collect_referenced_image_dirs()
        assert dirs == {dir_mem, dir_db}

    @pytest.mark.asyncio
    async def test_db_exception_raises_for_fail_safe_skip(
        self, tmp_path: Path,
    ) -> None:
        """DB 故障时上抛而非返回残缺内存集合（fail-safe）。

        旧行为"只从内存收集保守返回"实为 fail-open：缺了 DB 里被引用的目录，
        上传清理会误删仍在用的 upload_dir。改为上抛，让调用方
        （cleanup_expired_sessions / shutdown）跳过本轮清理，不删任何目录。
        """
        db = MagicMock(spec=TaskDatabase)
        db.list_tasks = AsyncMock(side_effect=RuntimeError("db down"))

        mgr = _make_manager(db=db)
        mgr._tasks["m"] = Task(
            task_id="m", status=TaskStatus.COMPLETED,
            image_dir=str(tmp_path / "m"), output_dir="/",
        )

        with pytest.raises(RuntimeError):
            await mgr.collect_referenced_image_dirs()


class TestProgressPubSub:
    """进度发布/订阅"""

    @pytest.mark.asyncio
    async def test_subscribe_returns_queue_for_existing_task(self) -> None:
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/x")

        q = await mgr.subscribe_progress(task.task_id)
        assert q is not None
        assert q.maxsize == 1
        assert mgr.subscriber_count(task.task_id) == 1

        await mgr.unsubscribe_progress(task.task_id, q)
        assert mgr.subscriber_count(task.task_id) == 0

    @pytest.mark.asyncio
    async def test_subscribe_missing_task_returns_none(self) -> None:
        mgr = _make_manager()
        q = await mgr.subscribe_progress("nope")
        assert q is None

    @pytest.mark.asyncio
    async def test_publish_progress_delivers_latest_only(self) -> None:
        """maxsize=1 + 背压策略：慢订阅者只保留最新。"""
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/x")
        q = await mgr.subscribe_progress(task.task_id)
        assert q is not None

        p1 = TaskProgress(stage="ocr", current=1, total=10)
        p2 = TaskProgress(stage="ocr", current=5, total=10)

        mgr.publish_progress(task.task_id, p1)
        mgr.publish_progress(task.task_id, p2)
        assert q.get_nowait() is p2
        assert q.empty()

    @pytest.mark.asyncio
    async def test_subscribe_seeds_current_progress_after_terminal(
        self,
    ) -> None:
        """#16：终结帧已发布后才订阅 → 立即回灌当前进度，不永久阻塞 q.get()。"""
        mgr = _make_manager()
        task = mgr.create_task(image_dir="/x")

        # 终结帧只 publish 一次；此刻无订阅者 → 不广播、不缓存到任何队列
        terminal = TaskProgress(
            stage="completed", current=1, total=1, percent=100.0,
        )
        mgr.publish_progress(task.task_id, terminal)

        # 之后才订阅：旧实现会让客户端永久阻塞在 q.get()；新实现 seed 一帧
        q = await mgr.subscribe_progress(task.task_id)
        assert q is not None
        # 队列已含终结帧，无需等待新的 publish（seed 失败则 get_nowait 抛 QueueEmpty）
        got = q.get_nowait()
        assert got.stage == "completed"


class TestShutdown:
    """TaskManager.shutdown：cancel 所有运行中任务。"""

    @pytest.mark.asyncio
    async def test_shutdown_cancels_pending_running_tasks(self) -> None:
        """挂起的运行中任务被 cancel，shutdown 完成后清空注册表。"""
        mgr = _make_manager()

        task_done_events: list[asyncio.Event] = []

        async def hang_forever() -> None:
            done = asyncio.Event()
            task_done_events.append(done)
            try:
                await asyncio.Future()  # 永远挂起
            except asyncio.CancelledError:
                done.set()
                raise

        bg1 = asyncio.create_task(hang_forever(), name="task1")
        bg2 = asyncio.create_task(hang_forever(), name="task2")
        mgr.register_running_task("tid1", bg1)
        mgr.register_running_task("tid2", bg2)

        # 让挂起任务先 schedule
        await asyncio.sleep(0)
        assert len(task_done_events) == 2
        assert all(not e.is_set() for e in task_done_events)

        await mgr.shutdown()

        # 两个任务都被 cancel 并走到 CancelledError 分支
        assert all(e.is_set() for e in task_done_events)
        assert bg1.done()
        assert bg2.done()
        assert mgr._running_tasks == {}  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_shutdown_noop_when_no_running_tasks(self) -> None:
        """没有运行中任务时 shutdown 快速返回。"""
        mgr = _make_manager()
        # 不注册任何任务，直接 shutdown 应立即返回
        await mgr.shutdown()

    @pytest.mark.asyncio
    async def test_shutdown_swallows_task_exceptions(self) -> None:
        """任务抛非 CancelledError 异常时 shutdown 只记录不重抛。"""
        mgr = _make_manager()

        async def raise_runtime() -> None:
            raise RuntimeError("boom")

        bg = asyncio.create_task(raise_runtime(), name="err-task")
        mgr.register_running_task("err", bg)
        await asyncio.sleep(0)  # 让任务产生异常

        # shutdown 不应把 RuntimeError 抛出来
        await mgr.shutdown()
        assert bg.done()

    @pytest.mark.asyncio
    async def test_shutdown_drains_tasks_spawned_during_cancel(self) -> None:
        """#30 U1：被 cancel 的任务在其 CancelledError 分支里经 spawn_background
        派生的新后台 task（不在首轮快照内）也必须被 cancel + await，不能被 clear 丢弃。
        """
        mgr = _make_manager()
        spawned: list[asyncio.Task[None]] = []
        late_cancelled = asyncio.Event()

        async def _late_broadcast() -> None:
            try:
                await asyncio.Future()  # 挂起，等待被后续 drain 轮 cancel
            except asyncio.CancelledError:
                late_cancelled.set()
                raise

        async def run_and_spawn_on_cancel() -> None:
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                # 模拟取消时派生不在 shutdown 首轮快照内的新任务
                spawned.append(mgr.spawn_background(_late_broadcast()))
                raise

        bg = asyncio.create_task(run_and_spawn_on_cancel(), name="runner")
        mgr.register_running_task("t-drain", bg)
        await asyncio.sleep(0)

        await mgr.shutdown()

        # 首轮 cancel runner → 其 handler 新 spawn 的 late task 被后续轮 drain 收敛
        assert len(spawned) == 1
        assert spawned[0].done()
        assert late_cancelled.is_set()
        assert mgr._background_tasks == set()  # noqa: SLF001


class TestLoadPersistedStorage:
    """DB 水合的 markdown 内容必须通过 Storage 读取。"""

    @pytest.mark.asyncio
    async def test_prefers_anchored_object_via_storage(
        self, tmp_path: Path,
    ) -> None:
        storage = _RecordingStorage(tmp_path)
        task_dir = tmp_path / "outputs" / "task"
        task_dir.mkdir(parents=True)
        document = task_dir / "document.md"
        document.write_text("# 预览版\n", encoding="utf-8")
        sidecar = task_dir / ANCHORED_DOCUMENT_FILENAME
        sidecar.write_text(
            "<!-- page: p1.jpg -->\n# 预览版", encoding="utf-8",
        )

        item = TaskListItem(
            task_id="hydrate-storage",
            status="completed",
            image_dir="/images",
            output_dir=str(task_dir),
            error=None,
            created_at="2026-07-31T00:00:00",
            result_count=1,
        )
        db = AsyncMock(spec=TaskDatabase)
        db.list_tasks = AsyncMock(return_value=TaskListResult(
            tasks=[item], total=1, page=1, page_size=200,
        ))
        db.get_task = AsyncMock(return_value=TaskRow(
            task_id=item.task_id,
            status=item.status,
            image_dir=item.image_dir,
            output_dir=item.output_dir,
            llm=None,
            ocr=None,
            pii=None,
            code=None,
            error=None,
            created_at=item.created_at,
            updated_at=item.created_at,
        ))
        db.get_results = AsyncMock(return_value=[
            ResultRow(
                task_id=item.task_id,
                output_path=str(document),
                doc_title="文档",
                doc_dir="",
                error="",
            ),
        ])
        mgr = _make_manager(db=db, storage=storage)

        assert await mgr.load_persisted_tasks() == 1

        task = mgr.get_task(item.task_id)
        assert task is not None
        assert "<!-- page: p1.jpg -->" in task.results[0].markdown
        assert storage.get_keys == [
            "outputs/task/document.md",
            f"outputs/task/{ANCHORED_DOCUMENT_FILENAME}",
        ]


class TestLoadPersistedResilience:
    """#14：单条损坏行不应中断整个历史任务装回。"""

    @pytest.mark.asyncio
    async def test_corrupt_row_skipped_not_abort(
        self, tmp_path: Path,
    ) -> None:
        """status 非法的损坏行被跳过，先于它的好任务仍正常装回。"""
        db = TaskDatabase(str(tmp_path / "t.db"))
        await db.initialize()
        try:
            # 坏任务 created_at 更新 → list_tasks(DESC) 先返回、先被处理：
            # 旧代码会在这里抛 ValueError 中断，把后续好任务全丢。
            await db.insert_task(
                task_id="bad00001", status="completed",
                image_dir="/img", output_dir=str(tmp_path / "b"),
                created_at="2026-06-04T12:00:00",
            )
            await db.insert_task(
                task_id="good0001", status="completed",
                image_dir="/img", output_dir=str(tmp_path / "g"),
                created_at="2026-06-04T10:00:00",
            )
            # 把坏任务 status 改成枚举外的值（模拟旧版 / 损坏行）
            conn = db._get_db()
            await conn.execute(
                "UPDATE tasks SET status=? WHERE task_id=?",
                ("bogus_status", "bad00001"),
            )
            await conn.commit()

            mgr = _make_manager(db=db)
            await mgr.load_persisted_tasks()

            assert mgr.get_task("good0001") is not None  # 好任务装回
            assert mgr.get_task("bad00001") is None  # 坏任务被跳过
        finally:
            await db.close()


class TestHydrationMarkdown:
    """水合 markdown 读取：优先带 marker 的 sidecar，回退 document.md。"""

    @pytest.mark.asyncio
    async def test_rejects_previous_delivery_preview(self, tmp_path: Path) -> None:
        doc = tmp_path / "document.md"
        doc.write_text("# 本轮正文\n", encoding="utf-8")
        (tmp_path / ANCHORED_DOCUMENT_FILENAME).write_text(
            "<!-- page: p1.jpg -->\n# 上轮正文\n", encoding="utf-8",
        )
        storage = _make_manager().storage
        prefix = storage.key_for_path(StorageArea.OUTPUTS, tmp_path)
        assert await _read_hydration_markdown(storage, doc, prefix) == (
            doc.read_text(), False,
        )

    @pytest.mark.asyncio
    async def test_prefers_anchored_sidecar(self, tmp_path: Path) -> None:
        """有 sidecar 时读它——保住文档/PPT 左右同步滚动的 page 锚点。"""
        doc = tmp_path / "document.md"
        doc.write_text("# 带锚点\n正文\n", encoding="utf-8")
        sidecar = tmp_path / ANCHORED_DOCUMENT_FILENAME
        sidecar.write_text(
            "<!-- page: p1.jpg -->\n# 带锚点\n正文\n", encoding="utf-8",
        )
        storage = _make_manager().storage
        prefix = storage.key_for_path(StorageArea.OUTPUTS, tmp_path)
        out, _ = await _read_hydration_markdown(
            storage, doc, prefix,
        )
        assert out is not None
        assert "<!-- page: p1.jpg -->" in out

    @pytest.mark.asyncio
    async def test_falls_back_to_document_when_no_sidecar(
        self, tmp_path: Path
    ) -> None:
        """无 sidecar（老任务）时回退 document.md，不报错。"""
        doc = tmp_path / "document.md"
        doc.write_text("# 只有剥除版\n", encoding="utf-8")
        storage = _make_manager().storage
        prefix = storage.key_for_path(StorageArea.OUTPUTS, tmp_path)
        out, _ = await _read_hydration_markdown(
            storage, doc, prefix,
        )
        assert out is not None
        assert "# 只有剥除版" in out

    @pytest.mark.asyncio
    async def test_falls_back_when_sidecar_empty(self, tmp_path: Path) -> None:
        """sidecar 存在但为空时回退 document.md（避免水合出空文档）。"""
        doc = tmp_path / "document.md"
        doc.write_text("# 正文\n", encoding="utf-8")
        (tmp_path / ANCHORED_DOCUMENT_FILENAME).write_text(
            "", encoding="utf-8",
        )
        storage = _make_manager().storage
        prefix = storage.key_for_path(StorageArea.OUTPUTS, tmp_path)
        out, _ = await _read_hydration_markdown(
            storage, doc, prefix,
        )
        assert out is not None
        assert "# 正文" in out

    @pytest.mark.asyncio
    async def test_rejects_markdown_from_sibling_task_prefix(
        self, tmp_path: Path,
    ) -> None:
        """篡改结果行指向同受管根的兄弟任务时，不得水合泄出其正文。"""
        storage = _make_storage(tmp_path)
        own = tmp_path / "outputs" / "own"
        sibling = tmp_path / "outputs" / "sibling"
        own.mkdir(parents=True)
        sibling.mkdir()
        stolen = sibling / "document.md"
        stolen.write_text("# secret", encoding="utf-8")
        own_prefix = storage.key_for_path(StorageArea.OUTPUTS, own)

        out, _ = await _read_hydration_markdown(
            storage,
            stolen,
            own_prefix,
        )

        assert out is None


async def test_get_task_async_refills_api_key_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#37：get_task_async 从 DB 水合时回填 api_key（resume 凭据链路）。

    落库已排除明文 key（insert exclude）；水合时从环境补回，证明 resume
    场景下 api_key 既不持久化、运行期又可用。
    """
    db = TaskDatabase(str(tmp_path / "hydrate.db"))
    await db.initialize()
    try:
        await db.insert_task(
            task_id="hydr1", status="failed",
            image_dir="/img", output_dir="/out",
            llm=LLMConfig(model="gpt-4", api_key="sk-will-be-stripped"),
        )
        monkeypatch.setenv(ENV_LLM_API_KEY, "sk-from-env")
        mgr = _make_manager(db=db)
        # 内存无此任务 → 走 DB 水合路径
        task = await mgr.get_task_async("hydr1")
        assert task is not None
        assert task.llm is not None
        assert task.llm.api_key == "sk-from-env"  # 落库无 key，水合回填
        assert task.llm.model == "gpt-4"
    finally:
        await db.close()


class TestDeleteTaskSharedOutputDir:
    """delete_task/cleanup 不得 rmtree 掉被 resume 复用同 output_dir 的其它任务（#20）。

    失败任务 A 被『继续』出任务 B 复用 A.output_dir；删除 A（或一键清理 failed）时若
    只看 A 自身状态就 rmtree(output_dir)，会连根删掉 B 仍在用的工作目录。护栏：仅当
    目录不再被任何任务引用时才真正 rmtree。
    """

    @pytest.mark.asyncio
    async def test_delete_preserves_dir_shared_by_processing_task(
        self, tmp_path: Path,
    ) -> None:
        """A(FAILED) 与 B(PROCESSING) 共享目录；删 A 保留目录与 B 的 OCR 缓存。"""
        mgr = _make_manager()
        shared = tmp_path / "shared-out"
        shared.mkdir()
        cache = shared / "result.mmd"
        cache.write_text("B 的 OCR 缓存", encoding="utf-8")

        a = Task(
            task_id="A", status=TaskStatus.FAILED,
            image_dir=str(tmp_path / "imgs"), output_dir=str(shared),
            error="oops",
        )
        b = Task(
            task_id="B", status=TaskStatus.PROCESSING,
            image_dir=str(tmp_path / "imgs"), output_dir=str(shared),
        )
        mgr._tasks["A"] = a
        mgr._tasks["B"] = b

        err = await mgr.delete_task("A")

        assert err == ""                       # A 删除成功
        assert mgr.get_task("A") is None        # A 记录已摘除
        assert mgr.get_task("B") is b           # B 保留
        assert shared.exists()                  # 共享目录完好
        assert cache.read_text(encoding="utf-8") == "B 的 OCR 缓存"

    @pytest.mark.asyncio
    async def test_delete_preserves_dir_shared_by_completed_task(
        self, tmp_path: Path,
    ) -> None:
        """更坏变体：B 已 COMPLETED 且目录含用户手工编辑成品；删 A 不得销毁 B 成品。"""
        mgr = _make_manager()
        shared = tmp_path / "shared-out"
        shared.mkdir()
        edited = shared / "document.md"
        edited.write_text("用户手工编辑的成品", encoding="utf-8")

        a = Task(
            task_id="A", status=TaskStatus.FAILED,
            image_dir=str(tmp_path / "imgs"), output_dir=str(shared),
            error="oops",
        )
        b = Task(
            task_id="B", status=TaskStatus.COMPLETED,
            image_dir=str(tmp_path / "imgs"), output_dir=str(shared),
        )
        mgr._tasks["A"] = a
        mgr._tasks["B"] = b

        err = await mgr.delete_task("A")

        assert err == ""
        assert mgr.get_task("B") is b
        assert edited.read_text(encoding="utf-8") == "用户手工编辑的成品"

    @pytest.mark.asyncio
    async def test_rmtree_only_when_last_sharer_deleted(
        self, tmp_path: Path,
    ) -> None:
        """引用计数语义：两任务共享目录，删第一个保留、删最后一个才 rmtree。"""
        mgr = _make_manager()
        shared = tmp_path / "shared-out"
        shared.mkdir()
        (shared / "doc.md").write_text("x", encoding="utf-8")

        a = Task(
            task_id="A", status=TaskStatus.FAILED,
            image_dir=str(tmp_path / "imgs"), output_dir=str(shared),
            error="oops",
        )
        b = Task(
            task_id="B", status=TaskStatus.FAILED,
            image_dir=str(tmp_path / "imgs"), output_dir=str(shared),
            error="oops",
        )
        mgr._tasks["A"] = a
        mgr._tasks["B"] = b

        assert await mgr.delete_task("A") == ""
        assert shared.exists()          # B 仍引用 → 保留
        assert await mgr.delete_task("B") == ""
        assert not shared.exists()      # 最后一个删除 → 目录清理


class TestResumeDoubleClick:
    """resume_task 防双击：同一 output_dir 不允许并发出两个在跑任务（#20）。"""

    @pytest.mark.asyncio
    async def test_second_resume_rejected_while_first_active(
        self, tmp_path: Path,
    ) -> None:
        """A(FAILED) 续跑出 B(PENDING) 后，再次续跑 A 被拒——防两个任务并发写同目录。"""
        mgr = _make_manager()
        out = tmp_path / "out"
        out.mkdir()
        a = Task(
            task_id="A", status=TaskStatus.FAILED,
            image_dir=str(tmp_path / "imgs"), output_dir=str(out), error="x",
        )
        mgr._tasks["A"] = a

        first = await mgr.resume_task("A")
        assert isinstance(first, Task)
        assert first.status is TaskStatus.PENDING

        second = await mgr.resume_task("A")
        assert isinstance(second, str)          # 拒绝消息而非新任务
        assert "继续" in second

        active = [
            t for t in mgr._tasks.values()
            if t.status in (TaskStatus.PENDING, TaskStatus.PROCESSING)
            and _norm_dir(t.output_dir) == _norm_dir(str(out))
        ]
        assert len(active) == 1                 # 仅一个在跑任务复用该目录

    @pytest.mark.asyncio
    async def test_concurrent_double_click_exactly_one_wins(
        self, tmp_path: Path,
    ) -> None:
        """并发双击：gather 两个 resume，恰好一个建任务、一个被拒（原子护栏）。"""
        mgr = _make_manager()
        out = tmp_path / "out"
        out.mkdir()
        a = Task(
            task_id="A", status=TaskStatus.FAILED,
            image_dir=str(tmp_path / "imgs"), output_dir=str(out), error="x",
        )
        mgr._tasks["A"] = a

        r1, r2 = await asyncio.gather(
            mgr.resume_task("A"), mgr.resume_task("A"),
        )
        created = [r for r in (r1, r2) if isinstance(r, Task)]
        rejected = [r for r in (r1, r2) if isinstance(r, str)]
        assert len(created) == 1
        assert len(rejected) == 1
        assert "继续" in rejected[0]

    @pytest.mark.asyncio
    async def test_delete_rejected_while_resume_owns_workspace(
        self, tmp_path: Path,
    ) -> None:
        """resume 清缓存/absorb 期间删除同目录任务必须被 reservation 拒绝。"""
        storage = _BlockingAbsorbStorage(tmp_path)
        mgr = _make_manager(storage=storage)
        out = tmp_path / "outputs" / "shared-out"
        out.mkdir(parents=True)
        failed = Task(
            task_id="A",
            status=TaskStatus.FAILED,
            image_dir=str(tmp_path / "imgs"),
            output_dir=str(out),
            error="x",
        )
        mgr._tasks[failed.task_id] = failed

        resume_bg = asyncio.create_task(mgr.resume_task(failed.task_id))
        await asyncio.wait_for(storage.absorb_started.wait(), timeout=1)

        delete_result = await mgr.delete_task(failed.task_id)

        assert delete_result is not None
        assert "继续" in delete_result
        assert mgr.get_task(failed.task_id) is failed

        storage.release_absorb.set()
        resumed = await asyncio.wait_for(resume_bg, timeout=1)
        assert isinstance(resumed, Task)
