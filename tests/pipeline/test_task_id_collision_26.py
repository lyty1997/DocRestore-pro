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

"""#26.3 回归：task_id 生成碰撞时重生成，不无声覆盖旧任务。

原 uuid4().hex[:8] 仅 32 位熵，碰撞时 self._tasks[id]=task 无声覆盖旧任务内存态、
DB 主键冲突又让新任务写到旧任务行 → 双向串档。修复后候选命中现有任务即重生成。
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest

from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus


def _make_manager() -> TaskManager:
    return TaskManager(pipeline=MagicMock(), scheduler=None, db=None)


def _seed_task(mgr: TaskManager, task_id: str) -> None:
    mgr._tasks[task_id] = Task(  # noqa: SLF001
        task_id=task_id,
        status=TaskStatus.COMPLETED,
        image_dir="/i",
        output_dir="/o",
    )


class TestGenerateTaskId:
    def test_regenerates_on_collision(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mgr = _make_manager()
        _seed_task(mgr, "aaaaaaaa")  # 已存在，第一个候选与之碰撞
        candidates = iter([
            uuid.UUID(hex="aaaaaaaa" + "0" * 24),  # 碰撞 → 重生成
            uuid.UUID(hex="bbbbbbbb" + "0" * 24),  # 新 id
        ])
        monkeypatch.setattr(
            "docrestore.pipeline.task_manager.uuid.uuid4",
            lambda: next(candidates),
        )
        new_id = mgr._generate_task_id()  # noqa: SLF001
        # 不无声覆盖旧任务：拿到重生成的新 id
        assert new_id == "bbbbbbbb"
        assert new_id not in {"aaaaaaaa"}

    def test_no_collision_returns_first_candidate(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mgr = _make_manager()
        monkeypatch.setattr(
            "docrestore.pipeline.task_manager.uuid.uuid4",
            lambda: uuid.UUID(hex="dddddddd" + "0" * 24),
        )
        assert mgr._generate_task_id() == "dddddddd"  # noqa: SLF001

    def test_falls_back_to_12hex_on_persistent_collision(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mgr = _make_manager()
        _seed_task(mgr, "cccccccc")
        # uuid4 恒返回同一碰撞值 → 8 位重试耗尽 → 退 12 位 hex 兜底，绝不覆盖
        monkeypatch.setattr(
            "docrestore.pipeline.task_manager.uuid.uuid4",
            lambda: uuid.UUID(hex="cccccccc" + "0" * 24),
        )
        new_id = mgr._generate_task_id()  # noqa: SLF001
        assert len(new_id) == 12
        assert new_id != "cccccccc"

    def test_create_task_never_overwrites_existing_in_memory(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mgr = _make_manager()
        _seed_task(mgr, "eeeeeeee")
        old_task = mgr._tasks["eeeeeeee"]  # noqa: SLF001
        candidates = iter([
            uuid.UUID(hex="eeeeeeee" + "0" * 24),  # 碰撞
            uuid.UUID(hex="ffffffff" + "0" * 24),  # 新
        ])
        monkeypatch.setattr(
            "docrestore.pipeline.task_manager.uuid.uuid4",
            lambda: next(candidates),
        )
        new_task = mgr.create_task(image_dir="/imgs")
        assert new_task.task_id == "ffffffff"
        # 旧任务内存态未被覆盖
        assert mgr._tasks["eeeeeeee"] is old_task  # noqa: SLF001
