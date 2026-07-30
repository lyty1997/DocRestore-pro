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

"""#27.2 回归：update_result_markdown 对真实写 sink（result.output_path）二次校验。

原实现只校验 task.output_dir 在受信工作根内，实际写入目标却是 DB 水合、从未校验的
result.output_path（及其同目录 sidecar）。同一威胁模型（#34 DB 篡改/历史越界行）下，
越界 output_path 可致任意路径文件写入。修复后越界 output_path 拒写、不触碰磁盘。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from docrestore.models import PipelineResult
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus

_WORK_ROOT_ENV = "DOCRESTORE_WORK_ROOT"


def _make_manager() -> TaskManager:
    return TaskManager(pipeline=MagicMock(), scheduler=None, db=None)


def _completed_task(
    task_id: str, output_dir: Path, output_path: Path,
) -> Task:
    return Task(
        task_id=task_id,
        status=TaskStatus.COMPLETED,
        image_dir="/imgs",
        output_dir=str(output_dir),
        results=[PipelineResult(output_path=output_path, markdown="旧内容")],
    )


@pytest.mark.asyncio
async def test_out_of_root_output_path_rejected_no_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """output_dir 在根内、但 result.output_path 越界：拒写且不落盘。"""
    root = tmp_path / "root"
    (root / "task1").mkdir(parents=True)
    monkeypatch.setenv(_WORK_ROOT_ENV, str(root))

    # 篡改/历史越界行：output_dir 合法（根内），output_path 指向根外
    evil_path = tmp_path / "outside" / "evil.md"
    evil_path.parent.mkdir(parents=True)
    mgr = _make_manager()
    mgr._tasks["t1"] = _completed_task(  # noqa: SLF001
        "t1", output_dir=root / "task1", output_path=evil_path,
    )

    err = await mgr.update_result_markdown("t1", 0, "注入内容")

    assert err is not None
    assert "越界" in err
    # 关键：越界目标绝不被写（含 sidecar）
    assert not evil_path.exists()
    assert not evil_path.with_name(".document.anchored.md").exists()


@pytest.mark.asyncio
async def test_within_root_output_path_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对照组：output_path 在根内则正常写入（守卫不误伤合法路径）。"""
    root = tmp_path / "root"
    task_dir = root / "task1"
    task_dir.mkdir(parents=True)
    monkeypatch.setenv(_WORK_ROOT_ENV, str(root))

    doc = task_dir / "document.md"
    doc.write_text("旧内容", encoding="utf-8")
    mgr = _make_manager()
    mgr._tasks["t2"] = _completed_task(  # noqa: SLF001
        "t2", output_dir=task_dir, output_path=doc,
    )

    new_md = "# 新标题\n正文"
    err = await mgr.update_result_markdown("t2", 0, new_md)

    assert err is None
    assert doc.read_text(encoding="utf-8") == new_md
