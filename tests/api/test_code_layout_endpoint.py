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

"""代码版面端点测试（#93 · B3）。

覆盖 ``GET /tasks/{id}/code-layout``：任务不存在 404 / 有 sidecar 返回
CodeLayoutPayload（字段与类型符合契约）/ 无 sidecar 404 优雅 / 多文档按 doc_dir
取对子目录 / doc_dir 边界守卫（``..`` 越界 → 404）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

import pytest
from httpx import AsyncClient
from PIL import Image

from docrestore.api import routes
from docrestore.models import PipelineResult, PipelineWarning
from docrestore.output.code_layout_sidecar import (
    CodeFileLayout,
    CodeLayout,
    CodeLineBox,
    write_code_layout,
)
from docrestore.output.geometry_reference import publish_geometry_reference
from docrestore.pipeline.task_manager import Task, TaskStatus


@pytest.fixture(autouse=True)
def _inline_asyncio_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """本文件验证路由结果，不验证线程池调度；规避测试 executor 悬挂。"""

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)


def _sample_layout() -> CodeLayout:
    """一文件、两行 bbox 的样例版面。"""
    return CodeLayout(files=[
        CodeFileLayout(path="app/foo.py", lines=[
            CodeLineBox(1, "page0001.col0", (10, 20, 200, 40)),
            CodeLineBox(2, "page0001.col0", (10, 40, 200, 60)),
        ]),
    ])


def _inject_task(
    task_id: str,
    output_dir: Path,
    image_dir: Path | None = None,
    doc_dir: str = "",
) -> None:
    """注入一个已完成 Task，output_dir 指向给定目录。"""
    assert routes._task_manager is not None
    task = Task(
        task_id=task_id,
        status=TaskStatus.COMPLETED,
        image_dir=str(image_dir or output_dir / "imgs"),
        output_dir=str(output_dir),
        results=[PipelineResult(
            output_dir / doc_dir / "document.md", "", doc_dir=doc_dir,
            warnings=[PipelineWarning("code_files_summary", {"files": 1})],
        )],
    )
    routes._task_manager._tasks[task_id] = task


def _save_image(path: Path, color: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (240, 120), color).save(path)


def _publish_input_geometry(
    output_dir: Path,
    source: Path,
    geometry: Path,
    *,
    coordinate_space: Literal["input", "derived"] = "input",
) -> None:
    import hashlib

    publish_geometry_reference(
        output_dir=output_dir,
        page_filename=source.name,
        original_image_path=source,
        geometry_image_path=geometry,
        coordinate_space=coordinate_space,
        geometry_sha256=hashlib.sha256(geometry.read_bytes()).hexdigest(),
        image_size=(240, 120),
    )


@pytest.mark.asyncio
async def test_returns_404_when_task_missing(api_client: AsyncClient) -> None:
    """任务不存在 → 404。"""
    resp = await api_client.get("/api/v1/tasks/ghost/code-layout")
    assert resp.status_code == 404
    assert "任务不存在" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_returns_payload_when_sidecar_present(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """有 .code_layout.json → 200，字段/类型符合契约（line_no/page/bbox 四元）。"""
    out = tmp_path / "out_ok"
    out.mkdir()
    write_code_layout(out, _sample_layout())
    _inject_task("c-ok", out)

    resp = await api_client.get("/api/v1/tasks/c-ok/code-layout")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["files"]) == 1
    file_layout = data["files"][0]
    assert file_layout["path"] == "app/foo.py"
    assert len(file_layout["lines"]) == 2
    first = file_layout["lines"][0]
    assert first["line_no"] == 1
    assert first["page"] == "page0001.col0"
    assert first["bbox"] == [10, 20, 200, 40]


@pytest.mark.asyncio
async def test_returns_404_when_no_sidecar(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """无 sidecar（非 VL / 文档或 PPT 模式 / 老任务）→ 404 优雅。"""
    out = tmp_path / "out_empty"
    out.mkdir()
    _inject_task("c-none", out)

    resp = await api_client.get("/api/v1/tasks/c-none/code-layout")
    assert resp.status_code == 404
    assert "代码版面数据不存在" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_multi_doc_selects_by_doc_dir(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """多文档：doc_dir 指向子目录，取该子目录的 sidecar；根目录无则 404。"""
    out = tmp_path / "out_multi"
    sub = out / "projA"
    sub.mkdir(parents=True)
    write_code_layout(sub, CodeLayout(files=[CodeFileLayout(
        path="a.py", lines=[CodeLineBox(7, "p.col0", (0, 0, 5, 5))],
    )]))
    _inject_task("c-multi", out, doc_dir="projA")

    resp_root = await api_client.get("/api/v1/tasks/c-multi/code-layout")
    assert resp_root.status_code == 404

    resp_sub = await api_client.get(
        "/api/v1/tasks/c-multi/code-layout", params={"doc_dir": "projA"},
    )
    assert resp_sub.status_code == 200
    data = resp_sub.json()
    assert data["files"][0]["lines"][0]["line_no"] == 7


@pytest.mark.asyncio
async def test_doc_dir_traversal_rejected(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """doc_dir 含 .. 越界 → 守卫拒绝 → 404（不读到 output_dir 之外）。"""
    out = tmp_path / "out_guard"
    out.mkdir()
    write_code_layout(out, _sample_layout())  # 根有 sidecar
    _inject_task("c-guard", out)

    resp = await api_client.get(
        "/api/v1/tasks/c-guard/code-layout",
        params={"doc_dir": "../out_guard"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_authoritative_mixed_original_and_crop_geometry_returns_payload(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """混合 original/output ref 全部可信时返回 layout，并精确标 processed。"""
    out = tmp_path / "out_geometry"
    sources = tmp_path / "sources"
    out.mkdir()
    original = sources / "page0001.png"
    cropped_source = sources / "page0002.png"
    crop = out / ".custom_crop" / "page0002_crop.png"
    _save_image(original, "white")
    _save_image(cropped_source, "blue")
    _save_image(crop, "green")
    write_code_layout(out, CodeLayout(files=[CodeFileLayout(
        path="app/foo.py",
        lines=[
            CodeLineBox(1, "page0001.col0", (10, 20, 200, 40)),
            CodeLineBox(2, "page0002.col0", (10, 40, 200, 60)),
        ],
    )]))
    _publish_input_geometry(out, original, original)
    _publish_input_geometry(out, cropped_source, crop)
    _inject_task("c-geometry", out, sources)

    resp = await api_client.get("/api/v1/tasks/c-geometry/code-layout")

    assert resp.status_code == 200
    assert resp.json()["processed"] is True
    assert len(resp.json()["files"][0]["lines"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper_kind", ["original", "crop"])
async def test_authoritative_code_layout_fails_closed_on_geometry_change(
    api_client: AsyncClient,
    tmp_path: Path,
    tamper_kind: str,
) -> None:
    """当前源图或 crop 字节变化后整体 404，不把旧 bbox 叠到回退原图。"""
    out = tmp_path / f"out_{tamper_kind}"
    sources = tmp_path / f"sources_{tamper_kind}"
    out.mkdir()
    source = sources / "page0001.png"
    crop = out / ".content_crop" / "page0001_crop.png"
    _save_image(source, "white")
    geometry = source if tamper_kind == "original" else crop
    if geometry != source:
        _save_image(geometry, "green")
    write_code_layout(out, _sample_layout())
    _publish_input_geometry(out, source, geometry)
    _inject_task(f"c-tamper-{tamper_kind}", out, sources)

    _save_image(geometry, "black")
    resp = await api_client.get(
        f"/api/v1/tasks/c-tamper-{tamper_kind}/code-layout",
    )

    assert resp.status_code == 404
    assert "代码版面数据不存在" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_authoritative_code_layout_rejects_derived_geometry(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """代码行 bbox 只允许实际 OCR input 坐标，拒绝 structure/VL derived ref。"""
    out = tmp_path / "out_derived"
    sources = tmp_path / "sources_derived"
    out.mkdir()
    source = sources / "page0001.png"
    derived = out / ".ocr_geometry" / "page0001_ocr.png"
    _save_image(source, "white")
    _save_image(derived, "green")
    write_code_layout(out, _sample_layout())
    _publish_input_geometry(
        out,
        source,
        derived,
        coordinate_space="derived",
    )
    _inject_task("c-derived", out, sources)

    resp = await api_client.get("/api/v1/tasks/c-derived/code-layout")

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_authoritative_code_layout_rejects_missing_page_reference(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """权威目录存在但当前页 ref 缺失时禁止回退 legacy。"""
    out = tmp_path / "out_missing_ref"
    sources = tmp_path / "sources_missing_ref"
    out.mkdir()
    _save_image(sources / "page0001.png", "white")
    (out / ".ocr_geometry").mkdir()
    write_code_layout(out, _sample_layout())
    _inject_task("c-missing-ref", out, sources)

    resp = await api_client.get("/api/v1/tasks/c-missing-ref/code-layout")

    assert resp.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bbox",
    [
        (-1, 0, 20, 20),
        (20, 0, 20, 20),
        (0, 0, 241, 20),
    ],
    ids=["negative", "degenerate", "outside-reference"],
)
async def test_authoritative_code_layout_rejects_invalid_bbox(
    api_client: AsyncClient,
    tmp_path: Path,
    bbox: tuple[int, int, int, int],
) -> None:
    """负坐标、退化框或越过 ref 解码尺寸均整体 404。"""
    out = tmp_path / f"out_bad_bbox_{bbox[0]}_{bbox[2]}"
    sources = tmp_path / f"sources_bad_bbox_{bbox[0]}_{bbox[2]}"
    out.mkdir()
    source = sources / "page0001.png"
    _save_image(source, "white")
    write_code_layout(out, CodeLayout(files=[CodeFileLayout(
        path="app/foo.py",
        lines=[CodeLineBox(1, "page0001.col0", bbox)],
    )]))
    _publish_input_geometry(out, source, source)
    _inject_task(f"c-bad-bbox-{bbox[0]}-{bbox[2]}", out, sources)

    resp = await api_client.get(
        f"/api/v1/tasks/c-bad-bbox-{bbox[0]}-{bbox[2]}/code-layout",
    )

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_authoritative_code_layout_rejects_ambiguous_source_stem(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """同 stem 不同扩展无法由 page.colN 唯一反查，必须整体 404。"""
    out = tmp_path / "out_ambiguous"
    sources = tmp_path / "sources_ambiguous"
    out.mkdir()
    png_source = sources / "page0001.png"
    _save_image(png_source, "white")
    _save_image(sources / "page0001.jpg", "blue")
    write_code_layout(out, _sample_layout())
    _publish_input_geometry(out, png_source, png_source)
    _inject_task("c-ambiguous", out, sources)

    resp = await api_client.get("/api/v1/tasks/c-ambiguous/code-layout")

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_authoritative_code_layout_resolves_explicit_filenames(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """同名多张照片逐一按完整页名核验，不可借同 stem 的另一份凭据。"""
    out, sources = tmp_path / "out", tmp_path / "sources"
    out.mkdir()
    lines = []
    for i, name in enumerate(("scan.jpg", "scan.png"), 1):
        source = sources / name
        _save_image(source, "white")
        _publish_input_geometry(out, source, source)
        lines.append(CodeLineBox(i, f"./{name}.col0", (0, 0, 20, 20)))
    write_code_layout(out, CodeLayout(files=[CodeFileLayout("foo.py", lines)]))
    _inject_task("explicit", out, sources)
    url = "/api/v1/tasks/explicit/code-layout"
    assert (await api_client.get(url)).status_code == 200
    _save_image(sources / "scan.png", "blue")
    assert (await api_client.get(url)).status_code == 404


@pytest.mark.asyncio
async def test_authoritative_code_layout_accepts_dotted_source_stem(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """用最右侧 `.colN` 分隔，带点源文件 stem 仍可正确反查。"""
    out = tmp_path / "out_dotted"
    sources = tmp_path / "sources_dotted"
    out.mkdir()
    source = sources / "scan.v1.png"
    _save_image(source, "white")
    write_code_layout(out, CodeLayout(files=[CodeFileLayout(
        path="app/foo.py",
        lines=[CodeLineBox(1, "scan.v1.col0", (0, 0, 20, 20))],
    )]))
    _publish_input_geometry(out, source, source)
    _inject_task("c-dotted", out, sources)

    resp = await api_client.get("/api/v1/tasks/c-dotted/code-layout")

    assert resp.status_code == 200
    assert resp.json()["processed"] is False


@pytest.mark.asyncio
async def test_authoritative_original_geometry_is_not_processed(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """纯 original ref 返回版面，但 processed 必须为 false。"""
    out = tmp_path / "out_original"
    sources = tmp_path / "sources_original"
    out.mkdir()
    source = sources / "page0001.png"
    _save_image(source, "white")
    write_code_layout(out, _sample_layout())
    _publish_input_geometry(out, source, source)
    _inject_task("c-original", out, sources)

    resp = await api_client.get("/api/v1/tasks/c-original/code-layout")

    assert resp.status_code == 200
    assert resp.json()["processed"] is False


@pytest.mark.asyncio
async def test_legacy_code_layout_keeps_processed_crop_heuristic(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """无权威目录的老任务仍按旧 `.content_crop` 探测 processed。"""
    out = tmp_path / "out_legacy"
    sources = tmp_path / "sources_legacy"
    out.mkdir()
    _save_image(sources / "page0001.png", "white")
    _save_image(out / ".content_crop" / "page0001_crop.png", "green")
    write_code_layout(out, _sample_layout())
    _inject_task("c-legacy", out, sources)

    resp = await api_client.get("/api/v1/tasks/c-legacy/code-layout")

    assert resp.status_code == 200
    assert resp.json()["processed"] is True
