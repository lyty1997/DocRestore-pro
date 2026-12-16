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

"""源图片端点测试

覆盖：
- GET /tasks/{id}/source-images：列表/404/空目录/递归扫描/扩展名过滤
- GET /tasks/{id}/source-images/{filename}：下载/404/400 路径穿越防护
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from starlette.types import Message

from docrestore.api import routes
from docrestore.models import PipelineResult, PipelineWarning
from docrestore.persistence.database import TaskDatabase
from docrestore.pipeline.config import PdfRenderConfig
from docrestore.pipeline.render import pptx_slides, render_pdf_to_dir
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus
from tests.pipeline.test_pdf_ingest import _build_pipeline
from tests.support.pdf_fixtures import make_pdf
from tests.support.pptx_fixtures import make_pptx


def _inject_task_with_images(
    task_id: str,
    tmp_path: Path,
    filenames: list[str],
    *,
    content_prefix: bytes = b"img_",
) -> Path:
    """注入一个 Task 并在磁盘准备源图片。返回 image_dir。"""
    assert routes._task_manager is not None
    img_dir = tmp_path / f"imgs_{task_id}"
    img_dir.mkdir(parents=True, exist_ok=True)
    for name in filenames:
        path = img_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content_prefix + name.encode())

    task = Task(
        task_id=task_id,
        status=TaskStatus.COMPLETED,
        image_dir=str(img_dir),
        output_dir=str(tmp_path / f"out_{task_id}"),
    )
    routes._task_manager._tasks[task_id] = task
    return img_dir


@pytest.mark.parametrize("slides", [False, True])
@pytest.mark.parametrize("restart", [False, True])
async def test_source_render_belongs_to_the_delivered_task(
    api_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    *, slides: bool, restart: bool,
) -> None:
    """两个任务共用输入而输出独立，后一次重绘不能让前一份成稿获得别版预览。"""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    page = "doc_slide_0001.png" if slides else "doc_page_0001.png"
    db = TaskDatabase(str(tmp_path / "tasks.db"))
    await db.initialize()
    manager = TaskManager(_build_pipeline(), db=db)
    try:
        versions: list[tuple[str, bytes]] = []
        labels: list[str] = []

        def convert(soffice: str, path: Path, work: Path) -> Path:
            preview = work / "preview.pdf"
            make_pdf(preview, labels)
            return preview

        monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: "test")
        monkeypatch.setattr(pptx_slides, "_convert_pptx_to_pdf", convert)
        for version in ("first", "replacement"):
            labels[:] = [version]
            if slides:
                make_pptx(inputs / "doc.pptx", labels)
            else:
                make_pdf(inputs / "doc.pdf", labels)
            task = manager.create_task(str(inputs), str(tmp_path / version))
            await manager.run_task(task.task_id)
            assert task.status is TaskStatus.COMPLETED
            assert not any(w.code == "pptx_slides_unavailable"
                           for w in task.results[0].warnings)
            versions.append((task.task_id, (inputs / page).read_bytes()))
        assert versions[0][1] != versions[1][1]
        if restart:
            await manager.shutdown()
            manager = TaskManager(_build_pipeline(), db=db)
            assert await manager.load_persisted_tasks() == 2
        with patch.object(routes, "_get_manager", return_value=manager):
            before, after = versions
            current = f"/api/v1/tasks/{after[0]}/source-images"
            assert (await api_client.get(current)).json()["images"] == [page]
            assert (await api_client.get(f"{current}/{page}")).content == after[1]
            previous = f"/api/v1/tasks/{before[0]}/source-images"
            assert (await api_client.get(previous)).json()["images"] == []
            assert (await api_client.get(f"{previous}/{page}")).status_code == 404
            region = {"source_filename": page, "box": {
                "x0": 1, "y0": 1, "x1": 30, "y1": 30,
            }}
            crop = await api_client.post(
                f"/api/v1/tasks/{before[0]}/crop-figure", json=region,
            )
            assert crop.status_code == 404
            assert not list((tmp_path / "first").rglob("manual_*.jpg"))
            current_crop = await api_client.post(
                f"/api/v1/tasks/{after[0]}/crop-figure", json=region,
            )
            assert current_crop.status_code == 200
            saved = tmp_path / "replacement" / current_crop.json()["asset_path"]
            assert saved.is_file()
    finally:
        await manager.shutdown()
        await db.close()


@pytest.mark.parametrize("slides", [False, True])
@pytest.mark.parametrize("multiple", [False, True])
@pytest.mark.parametrize("foreign", [False, True])
@pytest.mark.parametrize("alias", [False, True], ids=["direct", "via-root"])
async def test_legacy_preview_after_volume_count_changes(
    api_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    *, slides: bool, multiple: bool, foreign: bool, alias: bool,
) -> None:
    """增减原件后，另一布局的同版页不会重复交付，换过的照片仍须保留。"""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    if alias:
        inputs = tmp_path / "alias"
        inputs.symlink_to(tmp_path / "inputs", target_is_directory=True)
    manager = TaskManager(_build_pipeline())
    cfg = manager.pipeline.config.pdf
    labels = ["one"]
    word = "slide" if slides else "page"
    pdf = tmp_path / "converted.pdf" if slides else inputs / "doc.pdf"
    make_pdf(pdf, labels)
    if slides:
        make_pptx(inputs / "doc.pptx", labels)
        monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: "test")
        monkeypatch.setattr(pptx_slides, "_convert_pptx_to_pdf", lambda *_: pdf)
    old = inputs if multiple else inputs / "doc"
    render_pdf_to_dir(pdf, old, cfg=cfg, page_word=word, name_prefix="doc_")
    marker = old / ".render_done.json"
    data = json.loads(marker.read_bytes())
    del data["from_snapshot"], data["pages"], data["previous_pages"]
    marker.write_text(json.dumps(data))
    page = old / f"doc_{word}_0001.png"
    if foreign:
        page.write_bytes(b"photo")
    if multiple:
        if slides:
            make_pptx(inputs / "more.pptx", labels)
        else:
            make_pdf(inputs / "more.pdf", labels)
    before = {p: p.read_bytes() for p in inputs.rglob("*") if p.is_file()}
    try:
        assert routes._has_mixed_input(str(inputs), cfg) is foreign
        assert {p: p.read_bytes() for p in inputs.rglob("*") if p.is_file()} == before
        if foreign:
            return
        task = manager.create_task(str(inputs), str(tmp_path / "out"))
        await manager.run_task(task.task_id)
        assert task.status is TaskStatus.COMPLETED
        assert page.read_bytes() == before[page]
        assert not routes._has_mixed_input(str(inputs), cfg)
        with patch.object(routes, "_get_manager", return_value=manager):
            url = f"/api/v1/tasks/{task.task_id}/source-images"
            listed = (await api_client.get(url)).json()["images"]
            expected = ([f"{stem}/{stem}_{word}_0001.png" for stem in ("doc", "more")]
                        if multiple else [page.name])
            assert listed == expected
            assert not json.loads(marker.read_bytes())["from_snapshot"]
            rel = page.relative_to(inputs).as_posix()
            assert (await api_client.get(f"{url}/{rel}")).status_code == 404
            page.write_bytes(b"replacement photo")
            assert routes._has_mixed_input(str(inputs), cfg)
            assert rel in (await api_client.get(url)).json()["images"]
    finally:
        await manager.shutdown()


async def test_preview_response_keeps_the_checked_content(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """路由取得响应和 ASGI 实际发送之间发生重绘，不能发送另一版图片。"""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    make_pdf(inputs / "doc.pdf", ["first"])
    manager = TaskManager(_build_pipeline())
    try:
        task = manager.create_task(str(inputs), str(tmp_path / "out"))
        await manager.run_task(task.task_id)
        assert task.status is TaskStatus.COMPLETED
        page = inputs / "doc_page_0001.png"
        first = page.read_bytes()
        with patch.object(routes, "_get_manager", return_value=manager):
            response = await routes.get_source_image(task.task_id, page.name)
            page.write_bytes(b"replacement")
            body = bytearray()

            async def send(message: Message) -> None:
                if message["type"] == "http.response.body":
                    body.extend(message["body"])

            async def receive() -> Message:
                return {"type": "http.disconnect"}

            await response(
                {"type": "http", "method": "GET", "headers": []}, receive, send,
            )
            assert body == first
            url = f"/api/v1/tasks/{task.task_id}/source-images"
            assert (await api_client.get(url)).json()["images"] == []
            assert (await api_client.get(f"{url}/{page.name}")).status_code == 404
    finally:
        await manager.shutdown()


@pytest.mark.parametrize("scenario", ["shrink", "failed", "omitted", "photo"])
async def test_previews_only_include_current_render(
    api_client: AsyncClient, tmp_path: Path, scenario: str,
) -> None:
    inputs = _inject_task_with_images("render", tmp_path, [])
    assert routes._task_manager is not None
    task = routes._task_manager._tasks["render"]
    is_pptx = scenario == "failed"
    word = "slide" if is_pptx else "page"
    pdf = tmp_path / "preview.pdf" if is_pptx else inputs / "doc.pdf"
    if is_pptx:
        (inputs / "doc.pptx").write_bytes(b"synthetic")
    for labels in (["first", "second"], ["first"]):
        make_pdf(pdf, labels)
        render_pdf_to_dir(
            pdf, inputs, cfg=PdfRenderConfig(), page_word=word, name_prefix="doc_",
        )
    current, old = f"doc_{word}_0001.png", f"doc_{word}_0002.png"
    warnings = [PipelineWarning("pptx_slides_unavailable")] if is_pptx else []
    task.results = [PipelineResult(
        output_path=tmp_path / "document.md", markdown="", warnings=warnings,
        doc_dir="other" if scenario == "omitted" else "",
    )]
    expected = [] if scenario in {"omitted", "failed"} else [current]
    if scenario == "photo":
        (inputs / old).write_bytes(b"new photo at previous path")
        expected.append(old)
    url = "/api/v1/tasks/render/source-images"
    response = (await api_client.get(url)).json()
    assert response["images"] == expected
    assert [f["name"] for f in response["files"] if f["kind"] == "image"] == expected
    for name in (current, old):
        status = 200 if name in expected else 404
        assert (await api_client.get(f"{url}/{name}")).status_code == status
    assert routes._has_mixed_input(str(inputs)) == (scenario == "photo")


class TestListSourceImages:
    """GET /tasks/{id}/source-images"""

    @pytest.mark.asyncio
    async def test_returns_404_when_task_missing(
        self, api_client: AsyncClient,
    ) -> None:
        resp = await api_client.get(
            "/api/v1/tasks/ghost-task/source-images",
        )
        assert resp.status_code == 404
        assert "任务不存在" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_lists_uploaded_images(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        _inject_task_with_images(
            "t-list", tmp_path, ["a.jpg", "b.png", "c.jpeg"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-list/source-images",
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["task_id"] == "t-list"
        assert set(data["images"]) == {"a.jpg", "b.png", "c.jpeg"}

    @pytest.mark.asyncio
    async def test_empty_when_image_dir_missing(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        """image_dir 不存在 → 返回空列表（不报错）。"""
        assert routes._task_manager is not None
        task = Task(
            task_id="t-no-dir",
            status=TaskStatus.COMPLETED,
            image_dir=str(tmp_path / "does_not_exist"),
            output_dir=str(tmp_path / "out"),
        )
        routes._task_manager._tasks[task.task_id] = task

        resp = await api_client.get(
            f"/api/v1/tasks/{task.task_id}/source-images",
        )
        assert resp.status_code == 200
        assert resp.json()["images"] == []

    @pytest.mark.asyncio
    async def test_recursive_scan_includes_subdirs(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        """子目录里的图片也应列出（相对路径）。"""
        _inject_task_with_images(
            "t-sub",
            tmp_path,
            ["top.jpg", "nest/inner.png", "nest/deep/x.jpeg"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-sub/source-images",
        )
        assert resp.status_code == 200
        names = resp.json()["images"]
        assert "top.jpg" in names
        assert "nest/inner.png" in names
        assert "nest/deep/x.jpeg" in names

    @pytest.mark.asyncio
    async def test_lists_source_files_including_documents(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        """列表兼容旧 images 字段，并额外返回图片/PDF/PPTX 源文件条目。"""
        _inject_task_with_images(
            "t-ext",
            tmp_path,
            ["real.jpg", "slides.pptx", "doc.pdf", "note.txt", "raw.bin"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-ext/source-images",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["images"] == ["real.jpg"]
        assert body["files"] == [
            {"name": "doc.pdf", "kind": "pdf"},
            {"name": "real.jpg", "kind": "image"},
            {"name": "slides.pptx", "kind": "pptx"},
        ]


class TestGetSourceImage:
    """GET /tasks/{id}/source-images/{filename}"""

    @pytest.mark.asyncio
    async def test_returns_404_when_task_missing(
        self, api_client: AsyncClient,
    ) -> None:
        resp = await api_client.get(
            "/api/v1/tasks/ghost/source-images/a.jpg",
        )
        assert resp.status_code == 404
        assert "任务不存在" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_rejects_parent_dir_traversal(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        _inject_task_with_images(
            "t-trav", tmp_path, ["real.jpg"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-trav/source-images/..%2Fescape.jpg",
        )
        assert resp.status_code == 400
        assert "非法文件名" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_rejects_absolute_path(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        _inject_task_with_images(
            "t-abs", tmp_path, ["real.jpg"],
        )
        # 用 URL 编码的 / 避免被 FastAPI 当路径分隔符丢弃
        resp = await api_client.get(
            "/api/v1/tasks/t-abs/source-images/%2Fetc%2Fpasswd",
        )
        assert resp.status_code == 400
        assert "非法文件名" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_returns_image_bytes(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        _inject_task_with_images(
            "t-ok", tmp_path, ["good.jpg"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-ok/source-images/good.jpg",
        )
        assert resp.status_code == 200
        assert resp.content == b"img_good.jpg"

    @pytest.mark.asyncio
    async def test_returns_404_for_missing_file(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        _inject_task_with_images(
            "t-miss", tmp_path, ["exists.jpg"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-miss/source-images/ghost.jpg",
        )
        assert resp.status_code == 404
        assert "源文件不存在" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_rejects_non_image_extension(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        """即便文件存在但扩展名非图片 → 404。"""
        _inject_task_with_images(
            "t-wrong", tmp_path, ["note.txt"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-wrong/source-images/note.txt",
        )
        assert resp.status_code == 404
        assert "源文件不存在" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_fetches_nested_image(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        """子目录图片通过相对路径访问。"""
        _inject_task_with_images(
            "t-nest", tmp_path, ["sub/dir/pic.png"],
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-nest/source-images/sub/dir/pic.png",
        )
        assert resp.status_code == 200
        assert resp.content == b"img_sub/dir/pic.png"

    @pytest.mark.asyncio
    async def test_returns_pptx_bytes(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        """PPTX 原文件可通过 source-images 端点打开，供左侧源文件预览。"""
        _inject_task_with_images(
            "t-pptx", tmp_path, ["slides.pptx"], content_prefix=b"pptx_",
        )
        resp = await api_client.get(
            "/api/v1/tasks/t-pptx/source-images/slides.pptx",
        )
        assert resp.status_code == 200
        assert resp.content == b"pptx_slides.pptx"

    @pytest.mark.asyncio
    async def test_serves_symlinked_staged_image(
        self, api_client: AsyncClient, tmp_path: Path,
    ) -> None:
        """#22：image_dir 是 stage 目录、源图是指向外部真实文件的 symlink → 应取到。

        旧实现 `(img_dir/filename).resolve()` 跟随软链落到 image_dir 之外 →
        包含校验 False → 404，整个服务端源图预览不可用。
        """
        assert routes._task_manager is not None
        # 外部真实文件（在 stage 目录之外）
        external = tmp_path / "external" / "real.jpg"
        external.parent.mkdir(parents=True, exist_ok=True)
        external.write_bytes(b"EXTERNAL_IMG")
        # stage 目录：用 symlink 指向外部文件（复刻 _stage_files 行为）
        stage_dir = tmp_path / "stage"
        stage_dir.mkdir()
        (stage_dir / "real.jpg").symlink_to(external)

        task = Task(
            task_id="t-symlink",
            status=TaskStatus.COMPLETED,
            image_dir=str(stage_dir),
            output_dir=str(tmp_path / "out"),
        )
        routes._task_manager._tasks[task.task_id] = task

        resp = await api_client.get(
            "/api/v1/tasks/t-symlink/source-images/real.jpg",
        )
        assert resp.status_code == 200
        assert resp.content == b"EXTERNAL_IMG"

    @pytest.mark.asyncio
    async def test_rejects_intermediate_symlink_directory(
        self,
        api_client: AsyncClient,
        tmp_path: Path,
    ) -> None:
        """普通子目录可访问，但中间级软链目录不得逃逸 image_dir。"""
        assert routes._task_manager is not None
        external = tmp_path / "external"
        external.mkdir()
        (external / "secret.jpg").write_bytes(b"SECRET")
        stage_dir = tmp_path / "stage"
        stage_dir.mkdir()
        (stage_dir / "linked").symlink_to(
            external,
            target_is_directory=True,
        )
        task = Task(
            task_id="t-intermediate-symlink",
            status=TaskStatus.COMPLETED,
            image_dir=str(stage_dir),
            output_dir=str(tmp_path / "out"),
        )
        routes._task_manager._tasks[task.task_id] = task

        resp = await api_client.get(
            "/api/v1/tasks/t-intermediate-symlink/"
            "source-images/linked/secret.jpg",
        )

        assert resp.status_code == 404
        assert "源文件不存在" in resp.json()["detail"]
