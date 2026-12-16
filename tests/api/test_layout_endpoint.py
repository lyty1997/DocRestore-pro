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

"""版面高亮端点测试（Epic E · E2）。

覆盖 ``GET /tasks/{id}/layout``：任务不存在 404 / 有 sidecar 返回 LayoutPayload
（字段与类型符合契约）/ 无 sidecar 404 优雅 / 多文档按 doc_dir 取对页集 /
doc_dir 边界守卫（``..`` 越界 → 404）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import Image

from docrestore.api import routes
from docrestore.output.geometry_reference import (
    initialize_geometry_reference_directory,
    publish_geometry_reference,
)
from docrestore.output.layout_sidecar import (
    DocLayout,
    LayoutBlock,
    LayoutPage,
    write_doc_layout,
)
from docrestore.output.ppt_layout import (
    PptLayoutRegion,
    build_ppt_layout,
    write_ppt_layout,
)
from docrestore.models import PipelineResult
from docrestore.pipeline.task_manager import Task, TaskStatus


def _sample_layout() -> DocLayout:
    """一页、两块（标题 + 正文）的样例版面。"""
    return DocLayout(pages=[
        LayoutPage(
            filename="IMG_0001.jpg",
            image_size=(3024, 4032),
            blocks=[
                LayoutBlock((120, 88, 2900, 240), "paragraph_title", "第一章"),
                LayoutBlock((120, 260, 2900, 980), "text", "正文一"),
            ],
        ),
    ])


def _small_layout() -> DocLayout:
    """geometry ref 回归用的小尺寸版面，避免测试生成大图。"""
    return DocLayout(pages=[LayoutPage(
        filename="IMG_0001.jpg",
        image_size=(32, 24),
        blocks=[LayoutBlock((1, 1, 30, 20), "text", "正文")],
    )])


def _inject_task(
    task_id: str,
    output_dir: Path,
    *,
    image_dir: Path | None = None,
) -> None:
    """注入一个已完成 Task，output_dir 指向给定目录。"""
    assert routes._task_manager is not None
    task = Task(
        task_id=task_id,
        status=TaskStatus.COMPLETED,
        image_dir=str(image_dir or output_dir / "imgs"),
        output_dir=str(output_dir),
    )
    routes._task_manager._tasks[task_id] = task


@pytest.mark.asyncio
async def test_returns_404_when_task_missing(
    api_client: AsyncClient,
) -> None:
    resp = await api_client.get("/api/v1/tasks/ghost/layout")
    assert resp.status_code == 404
    assert "任务不存在" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_returns_payload_when_sidecar_present(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """有 .layout.json → 200，字段/类型符合契约（bbox 四元、image_size 二元）。"""
    out = tmp_path / "out_ok"
    out.mkdir()
    write_doc_layout(out, _sample_layout())
    _inject_task("t-layout", out)

    resp = await api_client.get("/api/v1/tasks/t-layout/layout")
    assert resp.status_code == 200
    data = resp.json()
    # 无预处理目录 → bbox 原图坐标 → processed=False（前端显原图）
    assert data["processed"] is False
    assert len(data["pages"]) == 1
    page = data["pages"][0]
    assert page["filename"] == "IMG_0001.jpg"
    assert page["image_size"] == [3024, 4032]
    assert len(page["blocks"]) == 2
    first = page["blocks"][0]
    assert first["bbox"] == [120, 88, 2900, 240]
    assert first["label"] == "paragraph_title"
    assert first["text"] == "第一章"
    # 阅读序 index 按 blocks 列表位置派生，从 0 递增（E8/#92，§17.2）
    assert [b["index"] for b in page["blocks"]] == [0, 1]


@pytest.mark.asyncio
async def test_returns_404_when_no_sidecar(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """无 sidecar（非 VL / 老任务）→ 404 优雅。"""
    out = tmp_path / "out_empty"
    out.mkdir()
    _inject_task("t-nolayout", out)

    resp = await api_client.get("/api/v1/tasks/t-nolayout/layout")
    assert resp.status_code == 404
    assert "版面数据不存在" in resp.json()["detail"]


async def test_layout_must_come_from_registered_leaf(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    out = tmp_path / "out_multi"
    old = out / "old"
    old.mkdir(parents=True)
    write_doc_layout(old, _sample_layout())
    _inject_task("t-multi", out)
    task = routes._get_manager().get_task("t-multi")
    assert task is not None
    task.results = [PipelineResult(out / "document.md", "新一轮")]
    reply = await api_client.get("/api/v1/tasks/t-multi/layout?doc_dir=old")
    assert reply.status_code == 404


@pytest.mark.asyncio
async def test_multi_doc_selects_by_doc_dir(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """多文档：doc_dir 指向子目录，取该子目录的 sidecar。"""
    out = tmp_path / "out_multi"
    sub = out / "docA"
    sub.mkdir(parents=True)
    # 子目录有 sidecar，根目录没有
    layout = DocLayout(pages=[LayoutPage(
        filename="P1.jpg", image_size=(800, 600),
        blocks=[LayoutBlock((0, 0, 10, 10), "text", "子目录块")],
    )])
    write_doc_layout(sub, layout)
    _inject_task("t-multi", out)

    # 不带 doc_dir → 根目录无 sidecar → 404
    resp_root = await api_client.get("/api/v1/tasks/t-multi/layout")
    assert resp_root.status_code == 404

    # 带 doc_dir=docA → 取子目录 sidecar
    resp_sub = await api_client.get(
        "/api/v1/tasks/t-multi/layout", params={"doc_dir": "docA"},
    )
    assert resp_sub.status_code == 200
    data = resp_sub.json()
    assert data["pages"][0]["blocks"][0]["text"] == "子目录块"


@pytest.mark.asyncio
async def test_doc_dir_traversal_rejected(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """doc_dir 含 .. 越界 → 守卫拒绝 → 404（不读到 output_dir 之外）。"""
    out = tmp_path / "out_guard"
    out.mkdir()
    write_doc_layout(out, _sample_layout())  # 根有 sidecar
    _inject_task("t-guard", out)

    resp = await api_client.get(
        "/api/v1/tasks/t-guard/layout", params={"doc_dir": "../out_guard"},
    )
    assert resp.status_code == 404


# ── §13/§15：PPT 回退 + 处理图端点（PPT 矫正 / content_crop 裁剪）────────


def _jpg_bytes() -> bytes:
    """最小占位 jpg（端点只 FileResponse，不校验像素）。"""
    return b"\xff\xd8\xff\xd9"


def _save_image(path: Path, size: tuple[int, int] = (32, 24)) -> str:
    """保存供权威 ref 校验的真实图片并返回 SHA-256。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "white").save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_ppt_fallback_returns_processed_layout(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """无 .layout.json 但有 .ppt_layout.json → 回退、content→text；有 .rectified
    处理图 → processed=True（前端改显处理图）。"""
    out = tmp_path / "out_ppt"
    out.mkdir()
    ppt = build_ppt_layout([
        ("IMG_0001.jpg", (1205, 809), [
            PptLayoutRegion((311, 79, 909, 131), "paragraph_title", "标题块"),
            PptLayoutRegion((100, 200, 500, 400), "text", "正文块"),
        ]),
    ])
    assert ppt is not None
    write_ppt_layout(out, ppt)
    # 矫正图存在 → processed=True（探处理图目录有文件）
    rect_dir = out / ".rectified"
    rect_dir.mkdir()
    (rect_dir / "IMG_0001_after.jpg").write_bytes(_jpg_bytes())
    _inject_task("t-ppt", out)

    resp = await api_client.get("/api/v1/tasks/t-ppt/layout")
    assert resp.status_code == 200
    data = resp.json()
    assert data["processed"] is True
    page = data["pages"][0]
    assert page["filename"] == "IMG_0001.jpg"
    assert page["image_size"] == [1205, 809]
    # regions[].content 映射成 blocks[].text
    assert page["blocks"][0]["text"] == "标题块"
    assert page["blocks"][0]["bbox"] == [311, 79, 909, 131]
    assert page["blocks"][1]["text"] == "正文块"
    # PPT 回退路径同样按 regions 位置派生 index（§17.2）
    assert [b["index"] for b in page["blocks"]] == [0, 1]


@pytest.mark.asyncio
async def test_content_crop_doc_layout_marks_processed(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """文档模式有 .layout.json + .content_crop 裁剪图 → processed=True（§15）。"""
    out = tmp_path / "out_cc"
    out.mkdir()
    write_doc_layout(out, _sample_layout())
    cc_dir = out / ".content_crop"
    cc_dir.mkdir()
    (cc_dir / "IMG_0001_crop.jpg").write_bytes(_jpg_bytes())
    _inject_task("t-cc", out)

    resp = await api_client.get("/api/v1/tasks/t-cc/layout")
    assert resp.status_code == 200
    assert resp.json()["processed"] is True


@pytest.mark.asyncio
async def test_processed_image_served_rectified(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """原图名 → .rectified/{stem}_after{suffix}（PPT 矫正）→ 200。"""
    out = tmp_path / "out_rect"
    rect_dir = out / ".rectified"
    rect_dir.mkdir(parents=True)
    (rect_dir / "IMG_0001_after.jpg").write_bytes(_jpg_bytes())
    _inject_task("t-rect", out)

    resp = await api_client.get(
        "/api/v1/tasks/t-rect/processed-image",
        params={"name": "IMG_0001.jpg"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_processed_image_served_content_crop(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """原图名 → .content_crop/{stem}_crop{suffix}（文档裁剪）→ 200（§15）。"""
    out = tmp_path / "out_cc_img"
    cc_dir = out / ".content_crop"
    cc_dir.mkdir(parents=True)
    (cc_dir / "IMG_0001_crop.jpg").write_bytes(_jpg_bytes())
    _inject_task("t-cc-img", out)

    resp = await api_client.get(
        "/api/v1/tasks/t-cc-img/processed-image",
        params={"name": "IMG_0001.jpg"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_authoritative_original_ignores_stale_processed_images(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """stage 源软链仍匹配 ref；旧 crop/rectified/复制图均不得被 API 猜中。"""
    out = tmp_path / "out_authoritative_original"
    out.mkdir()
    write_doc_layout(out, _small_layout())
    original = tmp_path / "source" / "IMG_0001.jpg"
    digest = _save_image(original)
    stage = tmp_path / "stage"
    stage.mkdir()
    staged = stage / "IMG_0001.jpg"
    staged.symlink_to(original)
    publish_geometry_reference(
        output_dir=out,
        page_filename="IMG_0001.jpg",
        original_image_path=staged,
        geometry_image_path=staged,
        coordinate_space="input",
        geometry_sha256=digest,
        image_size=(32, 24),
    )
    for directory, filename in (
        (".ocr_processed", "IMG_0001_ocr.png"),
        (".rectified", "IMG_0001_after.jpg"),
        (".content_crop", "IMG_0001_crop.jpg"),
    ):
        stale = out / directory / filename
        stale.parent.mkdir(exist_ok=True)
        stale.write_bytes(_jpg_bytes())
    _inject_task("t-authoritative-original", out, image_dir=stage)

    layout = await api_client.get(
        "/api/v1/tasks/t-authoritative-original/layout",
    )
    image = await api_client.get(
        "/api/v1/tasks/t-authoritative-original/processed-image",
        params={"name": "IMG_0001.jpg"},
    )

    assert layout.status_code == 200
    assert layout.json()["processed"] is False
    assert image.status_code == 404


@pytest.mark.parametrize("mutation", ["replace", "delete"])
@pytest.mark.asyncio
async def test_authoritative_original_source_change_fails_closed(
    api_client: AsyncClient,
    tmp_path: Path,
    mutation: str,
) -> None:
    """当前源图被同尺寸替换或删除后，旧 ref 和遗留处理图均不可承载 bbox。"""
    out = tmp_path / f"out_original_{mutation}"
    out.mkdir()
    write_doc_layout(out, _small_layout())
    original = tmp_path / f"source_{mutation}" / "IMG_0001.jpg"
    digest = _save_image(original)
    stage = tmp_path / f"stage_{mutation}"
    stage.mkdir()
    staged = stage / "IMG_0001.jpg"
    staged.symlink_to(original)
    publish_geometry_reference(
        output_dir=out,
        page_filename="IMG_0001.jpg",
        original_image_path=staged,
        geometry_image_path=staged,
        coordinate_space="input",
        geometry_sha256=digest,
        image_size=(32, 24),
    )
    if mutation == "replace":
        Image.new("RGB", (32, 24), "black").save(original)
    else:
        original.unlink()
    stale = out / ".content_crop" / "IMG_0001_crop.jpg"
    stale.parent.mkdir()
    stale.write_bytes(_jpg_bytes())
    _inject_task(f"t-original-{mutation}", out, image_dir=stage)

    layout = await api_client.get(
        f"/api/v1/tasks/t-original-{mutation}/layout",
    )
    image = await api_client.get(
        f"/api/v1/tasks/t-original-{mutation}/processed-image",
        params={"name": "IMG_0001.jpg"},
    )

    assert layout.status_code == 404
    assert image.status_code == 404


@pytest.mark.asyncio
async def test_original_geometry_uses_task_image_dir_plus_doc_dir(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """多文档 original ref 必须绑定 image_dir/doc_dir/page，而非源根同名页。"""
    out = tmp_path / "out_original_doc_dir"
    target = out / "docA"
    target.mkdir(parents=True)
    write_doc_layout(target, _small_layout())
    image_dir = tmp_path / "source_tree"
    original = image_dir / "docA" / "IMG_0001.jpg"
    digest = _save_image(original)
    _save_image(image_dir / "IMG_0001.jpg")
    Image.new("RGB", (32, 24), "black").save(
        image_dir / "IMG_0001.jpg",
    )
    publish_geometry_reference(
        output_dir=target,
        page_filename="IMG_0001.jpg",
        original_image_path=original,
        geometry_image_path=original,
        coordinate_space="input",
        geometry_sha256=digest,
        image_size=(32, 24),
    )
    _inject_task("t-original-doc-dir", out, image_dir=image_dir)

    layout = await api_client.get(
        "/api/v1/tasks/t-original-doc-dir/layout",
        params={"doc_dir": "docA"},
    )

    assert layout.status_code == 200
    assert [page["filename"] for page in layout.json()["pages"]] == [
        "IMG_0001.jpg",
    ]


@pytest.mark.asyncio
async def test_authoritative_output_serves_exact_geometry_reference(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """UVDoc/侧栏底图按 ref 精确返回，不受遗留高优先级文件干扰。"""
    out = tmp_path / "out_authoritative_output"
    out.mkdir()
    write_doc_layout(out, _small_layout())
    original = tmp_path / "source" / "IMG_0001.jpg"
    _save_image(original)
    geometry = out / "IMG_0001_OCR" / "coordinate_image.png"
    digest = _save_image(geometry)
    publish_geometry_reference(
        output_dir=out,
        page_filename="IMG_0001.jpg",
        original_image_path=original,
        geometry_image_path=geometry,
        coordinate_space="derived",
        geometry_sha256=digest,
        image_size=(32, 24),
    )
    stale = out / ".content_crop" / "IMG_0001_crop.jpg"
    stale.parent.mkdir()
    stale.write_bytes(_jpg_bytes())
    _inject_task("t-authoritative-output", out)

    layout = await api_client.get(
        "/api/v1/tasks/t-authoritative-output/layout",
    )
    image = await api_client.get(
        "/api/v1/tasks/t-authoritative-output/processed-image",
        params={"name": "IMG_0001.jpg"},
    )

    assert layout.status_code == 200
    assert layout.json()["processed"] is True
    assert image.status_code == 200
    assert image.content == geometry.read_bytes()


@pytest.mark.parametrize("sidecar_kind", ["doc", "ppt"])
@pytest.mark.asyncio
async def test_authoritative_ref_size_mismatch_hides_layout_page(
    api_client: AsyncClient,
    tmp_path: Path,
    sidecar_kind: str,
) -> None:
    """doc/PPT sidecar 页尺寸与 ref 不同，即使图片本身可信也必须隐藏该页。"""
    out = tmp_path / f"out_size_mismatch_{sidecar_kind}"
    out.mkdir()
    if sidecar_kind == "doc":
        write_doc_layout(out, DocLayout(pages=[LayoutPage(
            filename="IMG_0001.jpg",
            image_size=(31, 24),
            blocks=[LayoutBlock((1, 1, 30, 20), "text", "正文")],
        )]))
    else:
        ppt = build_ppt_layout([
            (
                "IMG_0001.jpg",
                (31, 24),
                [PptLayoutRegion((1, 1, 30, 20), "text", "正文")],
            ),
        ])
        assert ppt is not None
        write_ppt_layout(out, ppt)
    original = tmp_path / f"source_size_{sidecar_kind}" / "IMG_0001.jpg"
    _save_image(original)
    geometry = out / "IMG_0001_OCR" / "coordinate_image.png"
    digest = _save_image(geometry)
    publish_geometry_reference(
        output_dir=out,
        page_filename="IMG_0001.jpg",
        original_image_path=original,
        geometry_image_path=geometry,
        coordinate_space="derived",
        geometry_sha256=digest,
        image_size=(32, 24),
    )
    _inject_task(f"t-size-mismatch-{sidecar_kind}", out)

    layout = await api_client.get(
        f"/api/v1/tasks/t-size-mismatch-{sidecar_kind}/layout",
    )

    assert layout.status_code == 404


@pytest.mark.asyncio
async def test_authoritative_hash_mismatch_fails_closed_without_legacy_fallback(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """ref 目标被替换后，布局与图片均不可回退到旧 crop。"""
    out = tmp_path / "out_authoritative_hash"
    out.mkdir()
    write_doc_layout(out, _small_layout())
    original = tmp_path / "source" / "IMG_0001.jpg"
    _save_image(original)
    geometry = out / "IMG_0001_OCR" / "coordinate_image.png"
    digest = _save_image(geometry)
    publish_geometry_reference(
        output_dir=out,
        page_filename="IMG_0001.jpg",
        original_image_path=original,
        geometry_image_path=geometry,
        coordinate_space="derived",
        geometry_sha256=digest,
        image_size=(32, 24),
    )
    Image.new("RGB", (32, 24), "black").save(geometry)
    stale = out / ".content_crop" / "IMG_0001_crop.jpg"
    stale.parent.mkdir()
    stale.write_bytes(_jpg_bytes())
    _inject_task("t-authoritative-hash", out)

    layout = await api_client.get(
        "/api/v1/tasks/t-authoritative-hash/layout",
    )
    image = await api_client.get(
        "/api/v1/tasks/t-authoritative-hash/processed-image",
        params={"name": "IMG_0001.jpg"},
    )

    assert layout.status_code == 404
    assert image.status_code == 404


def test_empty_authoritative_directory_disables_legacy_heuristic(
    tmp_path: Path,
) -> None:
    """权威目录内缺页 ref 是无效几何，不是旧任务。"""
    out = tmp_path / "out_empty_authoritative"
    initialize_geometry_reference_directory(out)
    stale = out / ".content_crop" / "page_crop.jpg"
    stale.parent.mkdir()
    stale.write_bytes(_jpg_bytes())

    resolved = routes._find_processed_image(
        str(out),
        "",
        "page.jpg",
        [(".content_crop", "_crop", None)],
    )

    assert resolved is None


def test_authoritative_geometry_target_symlink_fails_closed(
    tmp_path: Path,
) -> None:
    """即使 symlink 目标仍在输出根内且 hash 相同，也不能作为权威底图。"""
    out = tmp_path / "out_geometry_symlink"
    out.mkdir()
    original = tmp_path / "source" / "page.jpg"
    _save_image(original)
    geometry = out / "page_OCR" / "coordinate_image.png"
    digest = _save_image(geometry)
    publish_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        original_image_path=original,
        geometry_image_path=geometry,
        coordinate_space="derived",
        geometry_sha256=digest,
        image_size=(32, 24),
    )
    real_geometry = out / "page_OCR" / "real_coordinate_image.png"
    geometry.replace(real_geometry)
    geometry.symlink_to(real_geometry.name)

    resolved = routes._find_processed_image(
        str(out),
        "",
        "page.jpg",
        [(".content_crop", "_crop", None)],
    )

    assert resolved is None


def test_processed_image_prefers_uvdoc_coordinate_image(
    tmp_path: Path,
) -> None:
    """同页多种处理图并存时，必须返回 bbox 实际所属的 UVDoc PNG。"""
    out = tmp_path / "out_coordinate_image"
    ocr_dir = out / ".ocr_processed"
    crop_dir = out / ".content_crop"
    ocr_dir.mkdir(parents=True)
    crop_dir.mkdir(parents=True)
    expected = b"uvdoc-coordinate-image"
    (ocr_dir / "page_ocr.png").write_bytes(expected)
    (crop_dir / "page_crop.jpg").write_bytes(_jpg_bytes())
    resolved = routes._find_processed_image(
        str(out),
        "",
        "page.jpg",
        [
            (".ocr_processed", "_ocr", ".png"),
            (".content_crop", "_crop", None),
        ],
    )

    assert resolved == (ocr_dir / "page_ocr.png").resolve()
    assert resolved.read_bytes() == expected


def test_processed_image_rejects_symlink_outside_output(
    tmp_path: Path,
) -> None:
    """处理图目录 symlink 指向 output_dir 外时不得解析为可返回文件。"""
    out = tmp_path / "out_symlink_guard"
    outside = tmp_path / "outside_symlink_guard"
    out.mkdir()
    outside.mkdir()
    (outside / "page_ocr.png").write_bytes(b"outside-coordinate-image")
    (out / ".ocr_processed").symlink_to(outside, target_is_directory=True)

    resolved = routes._find_processed_image(
        str(out),
        "",
        "page.jpg",
        [(".ocr_processed", "_ocr", ".png")],
    )

    assert resolved is None


@pytest.mark.parametrize("malicious_kind", ["parent", "absolute"])
def test_processed_image_rejects_malicious_variant_directory(
    tmp_path: Path,
    malicious_kind: str,
) -> None:
    """持久化配置中的穿越/绝对 variant 目录不得逃出任务输出目录。"""
    out = tmp_path / "out_variant_guard"
    outside = tmp_path / "outside_variant"
    out.mkdir()
    outside.mkdir()
    outside_payload = outside / "page_after.jpg"
    outside_payload.write_bytes(_jpg_bytes())
    malicious_dir = (
        "../outside_variant"
        if malicious_kind == "parent"
        else str(outside)
    )
    resolved = routes._find_processed_image(
        str(out),
        "",
        "page.jpg",
        [(malicious_dir, "_after", None)],
    )

    assert outside_payload.is_file()
    assert resolved is None


@pytest.mark.asyncio
async def test_processed_image_404_when_missing(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """该页无任何处理图（矫正/裁剪都没）→ 404（前端 onError 回退原图）。"""
    out = tmp_path / "out_proc_miss"
    (out / ".content_crop").mkdir(parents=True)
    _inject_task("t-proc-miss", out)

    resp = await api_client.get(
        "/api/v1/tasks/t-proc-miss/processed-image",
        params={"name": "NOPE.jpg"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_processed_image_rejects_traversal(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """name 含路径分隔/穿越 → 400（不越界到 output_dir 之外）。"""
    out = tmp_path / "out_proc_guard"
    out.mkdir()
    _inject_task("t-proc-guard", out)

    for bad in ("../secret.jpg", "sub/IMG.jpg"):
        resp = await api_client.get(
            "/api/v1/tasks/t-proc-guard/processed-image",
            params={"name": bad},
        )
        assert resp.status_code == 400
