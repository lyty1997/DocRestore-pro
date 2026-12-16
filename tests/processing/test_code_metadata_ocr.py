# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""跨栏面包屑粘连的裁图复识与失败边界。"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from PIL import Image

from docrestore.models import PageOCR, TextLine
from docrestore.processing.code_metadata_ocr import (
    crossed_metadata_columns, retry_crossed_metadata,
)
from docrestore.processing.ide_layout import IDELayout, LineNumberAnchor
from docrestore.processing.ide_meta_extract import extract_ide_metas
from docrestore.supervisor.base import ProcessTerminationError


def _page(path: Path, size: tuple[int, int] = (400, 200)) -> PageOCR:
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return PageOCR(path, size, "", geometry_sha256=sha)


def _layout() -> IDELayout:
    anchors = [
        LineNumberAnchor(40, 40, 55, 80, 180, 5, (1, 5), 1.0),
        LineNumberAnchor(220, 220, 235, 80, 180, 5, (1, 5), 1.0),
    ]
    return IDELayout(
        anchors=anchors, columns=[[], []],
        above_code=[TextLine(
            (30, 30, 360, 55), "src > left.cc > symbol  src > right.h", 0.99,
        )],
        below_code=[], sidebar=[],
    )


class _HeaderEngine:
    def __init__(self, *, disagree: bool = False) -> None:
        self.disagree = disagree
        self.calls = 0

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        self.calls += 1
        assert image_path.parent == output_dir
        left = "column-0-" in image_path.name
        enhanced = "-enhanced" in image_path.name
        filename = "left.cc" if left else "right.h"
        if left and enhanced and self.disagree:
            filename = "other.cc"
        factor = 2 if enhanced else 1
        return PageOCR(
            image_path=image_path, image_size=(100, 100), raw_text="",
            text_lines=[TextLine(
                (10 * factor, 30 * factor, 120 * factor, 45 * factor),
                f"src > {filename}", 0.99,
            )],
        )


@pytest.mark.parametrize("replaced", [True, False])
async def test_unverified_image_cannot_supply_file_identity(
    tmp_path: Path, replaced: bool,
) -> None:
    path = tmp_path / "input.png"
    Image.new("RGB", (400, 200), "white").save(path)
    page = PageOCR(path, (400, 200), "")
    if replaced:
        page.geometry_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        Image.new("RGB", page.image_size, "black").save(path)
    layout = _layout()
    metas = extract_ide_metas(layout)
    engine = _HeaderEngine()
    await retry_crossed_metadata(page, layout, metas, engine, tmp_path)  # type: ignore[arg-type]
    assert engine.calls == 0
    assert all(meta.path is None for meta in metas)
    assert all("code.meta.cross_column_unresolved" in meta.flags for meta in metas)


@pytest.mark.asyncio
async def test_crossed_breadcrumb_retries_each_affected_column(
    tmp_path: Path,
) -> None:
    image_path = tmp_path / "input.png"
    Image.new("RGB", (400, 200), "white").save(image_path)
    page = _page(image_path)
    layout = _layout()
    metas = extract_ide_metas(layout)
    original_candidates = [list(meta.path_candidates) for meta in metas]
    engine = _HeaderEngine()

    assert crossed_metadata_columns(layout) == {0, 1}
    await retry_crossed_metadata(page, layout, metas, engine, tmp_path)  # type: ignore[arg-type]

    assert [meta.path for meta in metas] == ["src/left.cc", "src/right.h"]
    assert all("code.meta.cross_column_recovered" in meta.flags for meta in metas)
    assert all(all(c in meta.path_candidates for c in old)
               for meta, old in zip(metas, original_candidates, strict=True))
    assert engine.calls == 4
    assert not list(tmp_path.glob(".code-meta-ocr-*"))


@pytest.mark.asyncio
async def test_disagreement_or_wrong_pixel_space_never_becomes_file_identity(
    tmp_path: Path,
) -> None:
    image_path = tmp_path / "input.png"
    Image.new("RGB", (400, 200), "white").save(image_path)
    layout = _layout()
    metas = extract_ide_metas(layout)
    engine = _HeaderEngine(disagree=True)
    await retry_crossed_metadata(
        _page(image_path), layout, metas, engine, tmp_path,  # type: ignore[arg-type]
    )
    assert metas[0].path is None
    assert "code.meta.cross_column_unresolved" in metas[0].flags
    assert len([c for c in metas[0].path_candidates if c.source == "anchor_ocr"]) == 2
    assert metas[1].path == "src/right.h"

    mismatched = extract_ide_metas(layout)
    engine = _HeaderEngine()
    await retry_crossed_metadata(
        _page(image_path, (800, 400)), layout, mismatched, engine, tmp_path,  # type: ignore[arg-type]
    )
    assert engine.calls == 0
    assert all(m.path is None for m in mismatched)
    assert all("code.meta.cross_column_unresolved" in m.flags for m in mismatched)
    assert not list(tmp_path.glob(".code-meta-ocr-*"))


@pytest.mark.parametrize("header", [
    "src > left.cc > symbol  src > right.h", "src > _client.cc",
    "src > ... > util.h", "other.cc > Symbol",
])
async def test_matching_ambiguous_retries_cannot_supply_identity(
    tmp_path: Path, header: str,
) -> None:
    class AmbiguousEngine(_HeaderEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            page = await super().ocr(image_path, output_dir)
            page.text_lines[0].text = header
            return page

    image_path = tmp_path / "input.png"
    Image.new("RGB", (400, 200), "white").save(image_path)
    layout = _layout()
    metas = extract_ide_metas(layout)
    engine = AmbiguousEngine()
    await retry_crossed_metadata(
        _page(image_path), layout, metas, engine, tmp_path,  # type: ignore[arg-type]
    )
    assert engine.calls == 4
    for meta in metas:
        assert meta.path is None
        assert "code.meta.cross_column_unresolved" in meta.flags
        assert any(candidate.raw_text == header for candidate in meta.path_candidates)


def test_adjacent_tabs_or_single_name_do_not_trigger_retry() -> None:
    layout = _layout()
    layout.above_code = [
        TextLine((200, 20, 300, 40), "src > right.h", 0.99),
        TextLine((30, 10, 360, 20), "left.cc  right.h", 0.99),
    ]
    assert crossed_metadata_columns(layout) == set()


@pytest.mark.asyncio
async def test_ocr_failure_is_visible_and_temporary_crop_is_removed(
    tmp_path: Path,
) -> None:
    """复识异常不能静默作为成功，私有临时裁图仍须清理。"""
    class FailingEngine(_HeaderEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del image_path, output_dir
            raise RuntimeError("synthetic OCR failure")

    path = tmp_path / "input.png"
    Image.new("RGB", (400, 200), "white").save(path)
    layout = _layout()
    with pytest.raises(RuntimeError, match="synthetic OCR failure"):
        await retry_crossed_metadata(
            _page(path), layout, extract_ide_metas(layout),
            FailingEngine(), tmp_path,  # type: ignore[arg-type]
        )
    assert not list(tmp_path.glob(".code-meta-ocr-*"))


async def test_cancel_waits_for_metadata_writer_before_cleaning(tmp_path: Path) -> None:
    """取消后仍可能写盘，必须等复识退出再清理裁图目录。"""
    started, release = asyncio.Event(), asyncio.Event()

    class SlowEngine(_HeaderEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            started.set()
            await release.wait()
            (output_dir / "late-write").write_text("synthetic")
            return await super().ocr(image_path, output_dir)

    path = tmp_path / "input.png"
    Image.new("RGB", (400, 200), "white").save(path)
    layout = _layout()
    task = asyncio.create_task(retry_crossed_metadata(
        _page(path), layout, extract_ide_metas(layout),
        SlowEngine(), tmp_path,  # type: ignore[arg-type]
    ))
    try:
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert list(tmp_path.glob(".code-meta-ocr-*"))
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not list(tmp_path.glob(".code-meta-ocr-*"))
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_unconfirmed_metadata_writer_preserves_workspace(tmp_path: Path) -> None:
    """无法确认写者终止时，保留裁图目录供外层安全收尾。"""
    class UnconfirmedEngine(_HeaderEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del image_path, output_dir
            raise ProcessTerminationError(123)

    path = tmp_path / "input.png"
    Image.new("RGB", (400, 200), "white").save(path)
    layout = _layout()
    with pytest.raises(ProcessTerminationError):
        await retry_crossed_metadata(
            _page(path), layout, extract_ide_metas(layout),
            UnconfirmedEngine(), tmp_path,  # type: ignore[arg-type]
        )
    assert list(tmp_path.glob(".code-meta-ocr-*"))
