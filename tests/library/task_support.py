# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""构造真实 TaskManager 及其本地交付，无 OCR 调用。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from docrestore.library.candidate import Attempt, Candidate
from docrestore.library.contracts import Principal, new_id
from docrestore.library.delivery import TaskInput, prepare_task
from docrestore.library.store import Store
from docrestore.models import PipelineResult
from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage
from tests.support.wiki_rag_samples import WikiSamples, make_original_variant


@dataclass
class Delivered:
    manager: TaskManager
    task: Task
    sample: WikiSamples
    photo: Path

    def request(self, index: int = 0) -> TaskInput:
        return TaskInput(kind="task_result", task_id=self.task.task_id,
                         result_index=index)

    async def prepare(
        self, store: Store, owner: Principal, index: int = 0,
    ) -> Candidate:
        return await prepare_task(
            store, owner, self.manager, self.request(index),
            Attempt(operation_id=new_id(), item_id=new_id()),
        )


def fixture_task(tmp_path: Path) -> Delivered:
    sample, photo = make_original_variant(tmp_path / "workspace")
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: sample.result.parent.parent,
        StorageArea.UPLOADS: tmp_path / "uploads",
    })
    manager = TaskManager(Pipeline(PipelineConfig()), storage=storage)
    task = manager.create_task(str(photo.parent), str(sample.result.parent))
    task.status = TaskStatus.COMPLETED
    task.output_claimed = True
    task.results = [PipelineResult(
        output_path=sample.result, markdown=sample.result.read_text("utf-8"),
    )]
    return Delivered(manager, task, sample, photo)
