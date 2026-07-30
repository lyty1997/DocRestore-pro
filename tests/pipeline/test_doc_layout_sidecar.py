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

"""文档模式版面 sidecar ``.layout.json`` 落盘测试（Epic E · E1）。

直接驱动 ``Pipeline._write_doc_layout_sidecar``（``_finalize_single_doc`` 收尾时
调用的同一方法）：断言块 bbox/label/text 保真、重叠两页块互不串位、非 VL 不落盘、
开 PII 时文字过同一脱敏闸口（与 document.md 同口径）。合成 PageOCR + 派生断言。
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from docrestore.models import LayoutRegion, PageOCR
from docrestore.output.geometry_reference import (
    geometry_reference_path,
    load_geometry_reference,
    publish_geometry_reference,
    publish_unavailable_geometry_reference,
    remove_legacy_geometry_image,
)
from docrestore.output.layout_sidecar import DOC_LAYOUT_FILENAME, load_doc_layout
from docrestore.pipeline.config import LLMConfig, PIIConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline, _reset_geometry_run_state


@pytest.fixture(autouse=True)
def _inline_asyncio_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """本文件验证同步 sidecar helper，不验证线程池调度。"""

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)


def _cfg() -> PipelineConfig:
    """关精修配置（sidecar 用 raw 区域内容）。"""
    return PipelineConfig(
        llm=LLMConfig(model="stub", enable_refine=False, enable_cache=False),
    )


def _make_page(
    output_dir: Path,
    stem: str,
    image_size: tuple[int, int],
    layout_regions: list[LayoutRegion],
) -> PageOCR:
    """构造一页 PageOCR（含捕获的版面区域；文档模式 image_path 即原图）。"""
    ocr_dir = output_dir / f"{stem}_OCR"
    ocr_dir.mkdir(parents=True, exist_ok=True)
    return PageOCR(
        image_path=output_dir / f"{stem}.jpg",
        image_size=image_size,
        raw_text="",
        output_dir=ocr_dir,
        layout_regions=layout_regions,
    )


def _save_geometry(path: Path, size: tuple[int, int] = (16, 12)) -> str:
    """保存小型真图并返回文件 SHA-256。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "white").save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_original_geometry_writes_reference_without_image_copy(
    tmp_path: Path,
) -> None:
    """identity 原图只落权威 ref，不再生成 `.ocr_processed` 图片。"""
    original = tmp_path / "source" / "page.jpg"
    digest = _save_geometry(original)
    out = tmp_path / "out"
    out.mkdir()

    reference = publish_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        original_image_path=original,
        geometry_image_path=original,
        coordinate_space="input",
        geometry_sha256=digest,
        image_size=(16, 12),
    )

    assert reference.source_kind == "original"
    assert reference.relative_path is None
    assert geometry_reference_path(out, "page.jpg").is_file()
    assert not (out / ".ocr_processed").exists()
    unbound = load_geometry_reference(out, "page.jpg")
    assert unbound.authoritative is True
    assert unbound.reference is None

    lookup = load_geometry_reference(
        out,
        "page.jpg",
        original_image_path=original,
    )
    assert lookup.authoritative is True
    assert lookup.reference == reference
    assert lookup.image_path is None


def test_original_geometry_revalidates_staged_symlink_bytes(
    tmp_path: Path,
) -> None:
    """original ref 可读服务 stage 软链，但目标内容变化后立即 fail-closed。"""
    source = tmp_path / "source" / "page.jpg"
    digest = _save_geometry(source)
    stage = tmp_path / "stage"
    stage.mkdir()
    staged = stage / "page.jpg"
    staged.symlink_to(source)
    out = tmp_path / "out"
    out.mkdir()
    publish_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        original_image_path=staged,
        geometry_image_path=staged,
        coordinate_space="input",
        geometry_sha256=digest,
        image_size=(16, 12),
    )

    valid = load_geometry_reference(
        out,
        "page.jpg",
        original_image_path=staged,
    )
    assert valid.reference is not None

    Image.new("RGB", (16, 12), "black").save(source)
    invalid = load_geometry_reference(
        out,
        "page.jpg",
        original_image_path=staged,
    )
    assert invalid.authoritative is True
    assert invalid.reference is None


def test_geometry_size_uses_worker_cv2_exif_orientation_semantics(
    tmp_path: Path,
) -> None:
    """EXIF Orientation=6 JPEG 按 cv2 解码为旋转后的 20×40 坐标空间。"""
    original = tmp_path / "source" / "page.jpg"
    original.parent.mkdir()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (40, 20), "white").save(original, exif=exif)
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    out = tmp_path / "out"
    out.mkdir()

    reference = publish_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        original_image_path=original,
        geometry_image_path=original,
        coordinate_space="input",
        geometry_sha256=digest,
        image_size=(20, 40),
    )
    lookup = load_geometry_reference(
        out,
        "page.jpg",
        original_image_path=original,
    )

    assert reference.image_size == (20, 40)
    assert lookup.reference == reference


def test_derived_geometry_reference_keeps_single_physical_image(
    tmp_path: Path,
) -> None:
    """UVDoc 图仍在 OCR cache 原位，API ref 直接指向它而不复制。"""
    original = tmp_path / "source" / "page.jpg"
    _save_geometry(original)
    out = tmp_path / "out"
    derived = out / "page_OCR" / "coordinate_image.png"
    digest = _save_geometry(derived, (20, 14))

    reference = publish_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        original_image_path=original,
        geometry_image_path=derived,
        coordinate_space="derived",
        geometry_sha256=digest,
        image_size=(20, 14),
    )

    assert reference.relative_path == "page_OCR/coordinate_image.png"
    assert load_geometry_reference(out, "page.jpg").image_path == derived
    assert list(out.rglob("coordinate_image.png")) == [derived]
    assert not (out / ".ocr_processed").exists()


@pytest.mark.parametrize(
    "relative_path",
    [
        ".content_crop/page_crop.jpg",
        ".rectified/page_after.jpg",
        "page_cropped.png",
    ],
)
def test_input_geometry_reuses_existing_output_image(
    tmp_path: Path,
    relative_path: str,
) -> None:
    """正文裁剪、PPT 矫正和侧栏二次裁剪都只引用既有输入图。"""
    original = tmp_path / "source" / "page.jpg"
    _save_geometry(original)
    out = tmp_path / "out"
    geometry = out / relative_path
    digest = _save_geometry(geometry)

    reference = publish_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        original_image_path=original,
        geometry_image_path=geometry,
        coordinate_space="input",
        geometry_sha256=digest,
        image_size=(16, 12),
    )

    assert reference.source_kind == "output"
    assert reference.relative_path == relative_path
    assert load_geometry_reference(out, "page.jpg").image_path == geometry
    assert not (out / ".ocr_processed").exists()


def test_geometry_reference_replace_is_atomic(tmp_path: Path) -> None:
    """replace 失败时旧 ref 保持完整，临时 JSON 会被清理。"""
    out = tmp_path / "out"
    out.mkdir()
    publish_unavailable_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        image_size=(16, 12),
    )
    target = geometry_reference_path(out, "page.jpg")
    old_bytes = target.read_bytes()

    with (
        patch(
            "docrestore.output.geometry_reference.os.replace",
            side_effect=OSError("模拟原子替换失败"),
        ),
        pytest.raises(OSError, match="模拟原子替换失败"),
    ):
        publish_unavailable_geometry_reference(
            output_dir=out,
            page_filename="page.jpg",
            image_size=(32, 24),
        )

    assert target.read_bytes() == old_bytes
    assert not list((out / ".ocr_geometry").glob("*.tmp"))


def test_unavailable_tombstone_replaces_old_output_reference(
    tmp_path: Path,
) -> None:
    """本轮无几何时必须覆盖旧 output ref，不能让 API 继续读旧图。"""
    original = tmp_path / "source" / "page.jpg"
    _save_geometry(original)
    out = tmp_path / "out"
    geometry = out / "page_OCR" / "coordinate_image.png"
    digest = _save_geometry(geometry)
    publish_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        original_image_path=original,
        geometry_image_path=geometry,
        coordinate_space="derived",
        geometry_sha256=digest,
        image_size=(16, 12),
    )

    tombstone = publish_unavailable_geometry_reference(
        output_dir=out,
        page_filename="page.jpg",
        image_size=(16, 12),
    )

    lookup = load_geometry_reference(out, "page.jpg")
    assert tombstone.source_kind == "unavailable"
    assert lookup.reference == tombstone
    assert lookup.image_path is None


def test_reference_and_legacy_cleanup_reject_symlink_directories(
    tmp_path: Path,
) -> None:
    """两个内部目录都不能沿 symlink 写入或删除输出根外文件。"""
    out = tmp_path / "out"
    out.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "page_ocr.png"
    sentinel.write_bytes(b"outside-sentinel")
    (out / ".ocr_geometry").symlink_to(outside, target_is_directory=True)

    with pytest.raises(OSError, match="符号链接"):
        publish_unavailable_geometry_reference(
            output_dir=out,
            page_filename="page.jpg",
            image_size=(16, 12),
        )

    (out / ".ocr_geometry").unlink()
    (out / ".ocr_processed").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError, match="符号链接"):
        remove_legacy_geometry_image(out, "page.jpg")
    assert sentinel.read_bytes() == b"outside-sentinel"


def test_geometry_run_reset_sweeps_old_generation_and_orphan_pages(
    tmp_path: Path,
) -> None:
    """开跑即删除旧 sidecar、全部页 ref 和 legacy 副本，页数减少也不混代。"""
    out = tmp_path / "out"
    geometry_dir = out / ".ocr_geometry"
    geometry_dir.mkdir(parents=True)
    (geometry_dir / "current.json").write_text("{}", encoding="utf-8")
    (geometry_dir / "orphan.json").write_text("{}", encoding="utf-8")
    legacy_dir = out / ".ocr_processed"
    legacy_dir.mkdir()
    (legacy_dir / "orphan_ocr.png").write_bytes(b"old")
    (out / DOC_LAYOUT_FILENAME).write_text("{}", encoding="utf-8")
    (out / ".ppt_layout.json").write_text("{}", encoding="utf-8")
    (out / ".code_layout.json").write_text("{}", encoding="utf-8")

    _reset_geometry_run_state(out, authoritative=True)

    assert geometry_dir.is_dir()
    assert list(geometry_dir.iterdir()) == []
    assert not legacy_dir.exists()
    assert not (out / DOC_LAYOUT_FILENAME).exists()
    assert not (out / ".ppt_layout.json").exists()
    assert not (out / ".code_layout.json").exists()

    (geometry_dir / "stale.json").write_text("{}", encoding="utf-8")
    _reset_geometry_run_state(out, authoritative=False)
    assert not geometry_dir.exists()


async def test_sidecar_written_with_block_bbox_and_text(tmp_path: Path) -> None:
    """落 .layout.json：每块 bbox/label/text 保真，按页 filename + image_size。"""
    out = tmp_path / "out"
    out.mkdir()
    page = _make_page(
        out, "IMG_0001", (3024, 4032),
        [
            LayoutRegion((120, 88, 2900, 240), "paragraph_title", "第一章 绪论"),
            LayoutRegion((120, 260, 2900, 980), "text", "本文研究……"),
        ],
    )

    pipeline = Pipeline(_cfg())
    await pipeline._write_doc_layout_sidecar(
        [page], out, PIIConfig(enable=False), None,
    )

    layout = load_doc_layout(out)
    assert layout is not None
    assert [p.filename for p in layout.pages] == ["IMG_0001.jpg"]
    assert layout.pages[0].image_size == (3024, 4032)
    blocks = layout.pages[0].blocks
    assert [b.bbox for b in blocks] == [
        (120, 88, 2900, 240), (120, 260, 2900, 980),
    ]
    assert [b.label for b in blocks] == ["paragraph_title", "text"]
    assert [b.text for b in blocks] == ["第一章 绪论", "本文研究……"]


async def test_overlapping_pages_keep_blocks_independent(
    tmp_path: Path,
) -> None:
    """重叠两页（同内容拍两次）→ 各页 sidecar 块互不串位（无需裁剪映射）。"""
    out = tmp_path / "out"
    out.mkdir()
    # 两页含一处重复块（重叠区）+ 各自独有块
    page_a = _make_page(
        out, "IMG_0001", (3024, 4032),
        [
            LayoutRegion((0, 0, 100, 50), "text", "重复段落"),
            LayoutRegion((0, 60, 100, 120), "text", "甲独有"),
        ],
    )
    page_b = _make_page(
        out, "IMG_0002", (3024, 4032),
        [
            LayoutRegion((0, 0, 100, 50), "text", "重复段落"),
            LayoutRegion((0, 60, 100, 120), "text", "乙独有"),
        ],
    )

    pipeline = Pipeline(_cfg())
    await pipeline._write_doc_layout_sidecar(
        [page_a, page_b], out, PIIConfig(enable=False), None,
    )

    layout = load_doc_layout(out)
    assert layout is not None
    assert [p.filename for p in layout.pages] == [
        "IMG_0001.jpg", "IMG_0002.jpg",
    ]
    # 各页保全自己的全部块，独有块只属本页
    assert [b.text for b in layout.pages[0].blocks] == ["重复段落", "甲独有"]
    assert [b.text for b in layout.pages[1].blocks] == ["重复段落", "乙独有"]


async def test_sidecar_image_block_carries_resolved_image_ref(
    tmp_path: Path,
) -> None:
    """图片块：sidecar ``image_ref`` = ``resolve(ocr_stem, raw)``，对齐 markdown
    ``<img src>``。ocr_stem 取 ``output_dir.name`` 去 ``_OCR``（裁剪时为处理图 stem，
    如 ``page01_crop`` → ``images/page01_crop_0.jpg``）。"""
    out = tmp_path / "out"
    out.mkdir()
    # 模拟 content_crop：OCR 跑在 page01_crop 上 → output_dir=page01_crop_OCR；
    # 图片区域 raw image_ref = OCR 相对 images/0.jpg（_build_layout_regions 认领的）。
    page = _make_page(
        out, "page01_crop", (1418, 1646),
        [
            LayoutRegion((14, 921, 1379, 1585), "image", "",
                         image_ref="images/0.jpg"),
        ],
    )

    pipeline = Pipeline(_cfg())
    await pipeline._write_doc_layout_sidecar(
        [page], out, PIIConfig(enable=False), None,
    )

    layout = load_doc_layout(out)
    assert layout is not None
    block = layout.pages[0].blocks[0]
    assert block.label == "image"
    assert block.text == ""
    # 与 markdown <img src="images/page01_crop_0.jpg"> 一致 → 前端按引用命中
    assert block.image_ref == "images/page01_crop_0.jpg"


async def test_no_sidecar_when_no_layout_regions(tmp_path: Path) -> None:
    """非 VL 引擎（无版面区域）→ 不落 sidecar，前端无数据不高亮。"""
    out = tmp_path / "out"
    out.mkdir()
    (out / DOC_LAYOUT_FILENAME).write_text("旧版面", encoding="utf-8")
    page = _make_page(out, "IMG_0001", (3024, 4032), [])

    pipeline = Pipeline(_cfg())
    await pipeline._write_doc_layout_sidecar(
        [page], out, PIIConfig(enable=False), None,
    )

    assert load_doc_layout(out) is None
    assert not (out / DOC_LAYOUT_FILENAME).exists()


async def test_sidecar_text_redacted_when_pii_enabled(tmp_path: Path) -> None:
    """开 PII：块文字过同一脱敏闸口，结构化 PII（手机号）被脱敏。"""
    out = tmp_path / "out"
    out.mkdir()
    phone = "13800138000"
    page = _make_page(
        out, "IMG_0001", (3024, 4032),
        [LayoutRegion((0, 0, 100, 50), "text", f"联系电话{phone}")],
    )

    pipeline = Pipeline(_cfg())
    await pipeline._write_doc_layout_sidecar(
        [page], out, PIIConfig(enable=True), None,
    )

    layout = load_doc_layout(out)
    assert layout is not None
    text = layout.pages[0].blocks[0].text
    assert phone not in text
