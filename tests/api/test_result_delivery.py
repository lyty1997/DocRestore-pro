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

"""assets/download 接口测试（AGE-13）。"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.responses import FileResponse
from httpx import AsyncClient
from starlette.types import Receive, Scope, Send

from docrestore.api import routes
from docrestore.models import PipelineResult
from docrestore.pipeline.task_manager import OutputDirectoryBusyError, Task, TaskStatus
from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage

from ..conftest import wait_task_done


async def test_asset_ownership_follows_registered_documents(
    api_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = "volume/chapter"
    out = tmp_path / "out"
    doc = out / directory / "document.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("sample", encoding="utf-8")
    image = "images/0.png"
    (doc.parent / "images").mkdir()
    (doc.parent / image).write_bytes(b"published")
    result = PipelineResult(output_path=doc, markdown="", doc_dir=directory)
    task = Task("registered", TaskStatus.COMPLETED, str(tmp_path), str(out),
                results=[result])
    manager = routes._get_manager()
    storage = LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    })
    monkeypatch.setattr(manager, "_storage", storage)
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    lookup = AsyncMock(wraps=storage.exists)
    monkeypatch.setattr(storage, "exists", lookup)
    base = f"/api/v1/tasks/{task.task_id}/assets"
    assert (await api_client.get(f"{base}/unregistered/{image}")).status_code == 404
    lookup.assert_not_awaited()
    send_file = FileResponse.__call__

    async def during_send(
        response: FileResponse, scope: Scope, receive: Receive, send: Send,
    ) -> None:
        with pytest.raises(OutputDirectoryBusyError):
            manager.create_task(task.image_dir, task.output_dir)
        await send_file(response, scope, receive, send)

    monkeypatch.setattr(FileResponse, "__call__", during_send)
    assert (await api_client.get(f"{base}/{directory}/{image}")).content == b"published"
    assert manager.create_task(task.image_dir, task.output_dir)


@pytest.mark.usefixtures("require_ocr_data", "stub_canvas_stages")
class TestResultDelivery:
    """结果资源访问与下载测试"""

    @pytest.mark.asyncio
    async def test_assets_prevent_path_traversal(
        self,
        api_client: AsyncClient,
        work_dir: Path,
    ) -> None:
        """assets 必须防 .. 路径穿越。"""
        resp = await api_client.post(
            "/api/v1/tasks",
            json={
                "image_dir": str(work_dir / "input"),
                "output_dir": str(work_dir / "output"),
            },
        )
        task_id = resp.json()["task_id"]
        await wait_task_done(api_client, task_id)

        resp = await api_client.get(
            f"/api/v1/tasks/{task_id}/assets/../secret"
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_download_zip_contains_document_and_images(
        self,
        api_client: AsyncClient,
        work_dir: Path,
    ) -> None:
        """download 返回 zip，包含 document.md 与 images/。"""
        resp = await api_client.post(
            "/api/v1/tasks",
            json={
                "image_dir": str(work_dir / "input"),
                "output_dir": str(work_dir / "output"),
            },
        )
        task_id = resp.json()["task_id"]
        await wait_task_done(api_client, task_id)

        resp = await api_client.get(
            f"/api/v1/tasks/{task_id}/download"
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith(
            "application/zip"
        )

        z = zipfile.ZipFile(io.BytesIO(resp.content))
        names = set(z.namelist())
        assert "document.md" in names

        # zip 中必须包含 output_dir/images/ 下实际存在的文件（若无插图则允许为空）
        output_images_dir = (work_dir / "output") / "images"
        expected_images = []
        if output_images_dir.exists():
            for p in sorted(output_images_dir.rglob("*")):
                if p.is_file():
                    expected_images.append(
                        p.relative_to(work_dir / "output").as_posix()
                    )

        for img in expected_images:
            assert img in names

        doc = z.read("document.md").decode("utf-8")

        # 从 markdown 图片语法中提取 images/ 引用，
        # 避免误把说明文本里的 images/ 当成引用
        refs = re.findall(r"!\[[^\]]*\]\((images/[^)]+)\)", doc)

        # 若输出目录存在图片，则 markdown 中应至少引用到 1 张图片
        if expected_images:
            assert refs

        for r in refs:
            assert r in names
