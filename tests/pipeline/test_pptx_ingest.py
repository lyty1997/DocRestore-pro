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

"""process_tree 的 PPTX 摄取入口端到端测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import Image

from docrestore.api import routes
from docrestore.api.routes import _has_mixed_input
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME
from docrestore.pipeline.config import (
    LLMConfig, PdfRenderConfig, PIIConfig, PipelineConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.render import pptx_slides, render_pdf_to_dir, soffice_available
from tests.support.pdf_fixtures import make_pdf
from tests.support.pptx_fixtures import make_pptx


def _build_pipeline() -> Pipeline:
    """关精修 / PII 的 Pipeline；PPTX 分支不需要 OCR 引擎。"""
    cfg = PipelineConfig(
        llm=LLMConfig(model="", enable_refine=False),
        pii=PIIConfig(enable=False),
        debug=False,
    )
    return Pipeline(cfg)


@pytest.mark.asyncio
async def test_single_pptx_root_fastpath(tmp_path: Path) -> None:
    """单 PPTX → 输出到 output_dir 根，doc_dir 为空，保留 slide anchor。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pptx(image_dir / "deck.pptx", ["one", "two"])

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 1
    assert results[0].error == ""
    assert results[0].doc_dir == ""
    assert results[0].output_path == output_dir / "document.md"
    assert "<!-- page: deck_slide_0001.png -->" in results[0].markdown
    assert "<!-- page: deck_slide_0002.png -->" in results[0].markdown
    assert "正文 one" in results[0].markdown
    assert "正文 two" in results[0].markdown
    assert not (output_dir / ".content_crop").exists()
    clean = (output_dir / "document.md").read_text(encoding="utf-8")
    assert "<!-- page:" not in clean
    anchored = (output_dir / ANCHORED_DOCUMENT_FILENAME).read_text(encoding="utf-8")
    assert anchored == results[0].markdown


@pytest.mark.asyncio
async def test_multi_pptx_two_results(tmp_path: Path) -> None:
    """多 PPTX → 每个 PPTX 一个子目录结果，doc_dir 为净化 stem。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pptx(image_dir / "alpha.pptx", ["alpha slide"])
    make_pptx(image_dir / "beta.pptx", ["beta slide"])

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 2
    by_dir = {result.doc_dir: result for result in results}
    assert set(by_dir) == {"alpha", "beta"}
    assert by_dir["alpha"].error == ""
    assert by_dir["alpha"].output_path == output_dir / "alpha" / "document.md"
    assert "alpha_slide_0001" in by_dir["alpha"].markdown
    assert by_dir["beta"].error == ""
    assert by_dir["beta"].output_path == output_dir / "beta" / "document.md"
    assert "beta_slide_0001" in by_dir["beta"].markdown


@pytest.mark.asyncio
async def test_corrupt_pptx_partial_failure(tmp_path: Path) -> None:
    """坏 PPTX → 占位失败结果，其他 PPTX 正常产出。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pptx(image_dir / "good.pptx", ["good"])
    (image_dir / "bad.pptx").write_bytes(b"not a pptx")

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 2
    by_dir = {result.doc_dir: result for result in results}
    assert by_dir["good"].error == ""
    assert "good_slide_0001" in by_dir["good"].markdown
    assert by_dir["bad"].error != ""
    assert by_dir["bad"].markdown == ""


@pytest.mark.asyncio
async def test_pptx_mixed_with_image_rejected(tmp_path: Path) -> None:
    """绕过 API 直传混合 PPTX + 图片时，pipeline 自防御拒绝。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pptx(image_dir / "deck.pptx", ["one"])
    (image_dir / "page.jpg").write_bytes(b"image")

    with pytest.raises(ValueError, match="PPTX 输入不能与图片或 PDF 混合"):
        await _build_pipeline().process_tree(image_dir, output_dir)


@pytest.mark.asyncio
async def test_single_pptx_renders_slide_previews(tmp_path: Path) -> None:
    """soffice 可用时：每页幻灯片渲染图落 image_dir，命名与 page marker 对齐。"""
    if not soffice_available():
        pytest.skip("需要 LibreOffice/soffice 渲染幻灯片")
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pptx(image_dir / "deck.pptx", ["one", "two"])

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert results[0].error == ""
    assert (image_dir / "deck_slide_0001.png").is_file()
    assert (image_dir / "deck_slide_0002.png").is_file()
    assert all(w.code != "pptx_slides_unavailable" for w in results[0].warnings)


@pytest.mark.asyncio
async def test_pptx_slides_unavailable_degrades_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """soffice 不可用：Markdown 照常产出，仅挂软降级 warning，不失败。"""
    monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: None)
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pptx(image_dir / "deck.pptx", ["one"])

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 1
    assert results[0].error == ""  # 预览缺失不阻断主产出
    assert "正文 one" in results[0].markdown
    assert not (image_dir / "deck_slide_0001.png").exists()
    assert any(w.code == "pptx_slides_unavailable" for w in results[0].warnings)


async def test_pptx_converter_reads_same_source_as_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = tmp_path / "in"
    inputs.mkdir()
    deck = inputs / "deck.pptx"
    make_pptx(deck, ["correct slide"])
    original = deck.read_bytes()
    observed: list[bytes] = []

    def convert(soffice: str, path: Path, work: Path) -> Path:
        try:
            make_pptx(deck, ["other version"])
            observed.append(path.read_bytes())
        finally:
            deck.write_bytes(original)
        preview = work / "deck.pdf"
        make_pdf(preview, ["correct" if observed == [original] else "other"])
        return preview

    monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: "test")
    monkeypatch.setattr(pptx_slides, "_convert_pptx_to_pdf", convert)
    result, = await _build_pipeline().process_tree(inputs, tmp_path / "out")
    assert "correct slide" in result.markdown
    assert not result.warnings
    assert len(observed) == 1
    assert observed[0] == original


@pytest.mark.parametrize("mismatch", ["count", "source", "truncated", "none"])
async def test_preview_must_match_parse(
    tmp_path: Path, mismatch: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """预览失败、页数变化或临时转换期间换原件都不能把旧图当本次成稿的预览。"""
    inputs = tmp_path / "in"
    inputs.mkdir()
    deck = inputs / "deck.pptx"
    make_pptx(deck, ["one", "two"])

    def convert(soffice: str, path: Path, work: Path) -> Path:
        if mismatch == "source":
            make_pptx(deck, ["replaced", "deck"])
        preview = work / "deck.pdf"
        make_pdf(preview, ["one"] if mismatch == "count" else ["one", "two"])
        return preview

    monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: "test")
    monkeypatch.setattr(pptx_slides, "_convert_pptx_to_pdf", convert)
    pipeline = _build_pipeline()
    if mismatch == "truncated":
        pipeline.config.pdf.max_pages = 1
    result, = await pipeline.process_tree(inputs, tmp_path / "out")
    assert not result.error
    assert "正文 two" in result.markdown
    warned = any(w.code == "pptx_slides_unavailable" for w in result.warnings)
    assert warned == (mismatch != "none")


@pytest.mark.asyncio
async def test_pptx_resume_ignores_self_rendered_slides(tmp_path: Path) -> None:
    """resume：image_dir 已有上一轮自产 *_slide_NNNN.png 时，不误判为混合输入而失败。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pptx(image_dir / "deck.pptx", ["one"])
    # 复用实际栅格化入口，保留有渲染记录的旧页，包括缩页后多出的一张。
    for titles in (["one", "two"], ["one"]):
        pdf = tmp_path / "preview.pdf"
        make_pdf(pdf, titles)
        render_pdf_to_dir(
            pdf, image_dir, cfg=PdfRenderConfig(),
            name_prefix="deck_", page_word="slide",
        )
    assert (image_dir / "deck_slide_0002.png").exists()

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 1
    assert results[0].error == ""
    assert "正文 one" in results[0].markdown


def _legacy_slide_input(
    tmp_path: Path, change: str,
) -> tuple[Path, Path, Path, PdfRenderConfig]:
    directory = tmp_path / "in"
    directory.mkdir()
    source = directory / "deck.pptx"
    make_pptx(source, ["one", "two"])
    target = directory
    if change == "multi":
        make_pptx(directory / "more.pptx", ["one", "two"])
        target = directory / "deck"
    converted = tmp_path / "converted.pdf"
    make_pdf(converted, ["one", "two"])
    cfg = PdfRenderConfig(zero_pad=5 if change == "pad" else 4)
    render_pdf_to_dir(
        converted, target, cfg=cfg, name_prefix="deck_", page_word="slide",
    )
    marker = target / ".render_done.json"
    legacy = json.loads(marker.read_bytes())
    for field in ("pages", "previous_pages", "from_snapshot"):
        del legacy[field]
    if change == "naming":
        legacy["naming"] = "unexpected"
    marker.write_text(json.dumps(legacy))
    if change == "slide":
        make_pdf(converted, ["changed", "two"])
        make_pptx(source, ["changed", "two"])
    if change == "photo":
        Image.new("RGB", (8, 8)).save(target / "deck_slide_0002.png")
    if change == "partial":
        (target / "deck_slide_0002.png").unlink()
    converted.write_bytes(converted.read_bytes() + b"\n% regenerated\n")
    return directory, target, converted, cfg


@pytest.mark.parametrize("private", [False, True])
async def test_legacy_slide_preflight_respects_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
    *, private: bool,
) -> None:
    directory, target, converted, _ = _legacy_slide_input(tmp_path, "none")
    attempts = []

    def convert(soffice: str, source: Path, work: Path) -> Path:
        attempts.append(source)
        return converted

    monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: "local")
    monkeypatch.setattr(pptx_slides, "_convert_pptx_to_pdf", convert)
    before = {p: p.read_bytes() for p in target.iterdir()}
    response = await api_client.post("/api/v1/tasks", json={
        "image_dir": str(directory), "pii": {"enable": private, "ner_backend": "none"},
    })
    if private:
        assert response.status_code == 400
        assert not attempts
        assert {p: p.read_bytes() for p in target.iterdir()} == before
        return
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    pending = routes._get_manager()._running_tasks.get(task_id)
    if pending:
        await pending
    assert attempts
    reply = await api_client.get(f"/api/v1/tasks/{task_id}/result")
    assert "正文 one" in reply.json()["markdown"]


@pytest.mark.parametrize("entry", ["check", "process"])
@pytest.mark.parametrize("change", [
    "none", "multi", "partial", "pad", "slide", "photo", "naming", "unavailable",
])
async def test_legacy_pptx_preview_requires_matching_raster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, entry: str,
) -> None:
    """旧版只登记中间 PDF 的摘要，重转字节不同但同页 PNG 一致时才可排除。"""
    directory, target, converted, cfg = _legacy_slide_input(tmp_path, change)
    marker = target / ".render_done.json"
    monkeypatch.setattr(pptx_slides, "_find_soffice",
                        lambda: None if change == "unavailable" else "local")
    monkeypatch.setattr(pptx_slides, "_convert_pptx_to_pdf", lambda *_: converted)
    old_files = {p: p.read_bytes() for p in target.iterdir() if p.is_file()}
    mixed = change in {"slide", "photo", "naming", "unavailable"}
    if entry == "check":
        assert _has_mixed_input(str(directory), cfg) is mixed
    elif mixed:
        with pytest.raises(ValueError, match="PPTX 输入不能与图片或 PDF 混合"):
            await _build_pipeline().process_tree(directory, tmp_path / "out")
    else:
        results = await _build_pipeline().process_tree(directory, tmp_path / "out")
        assert len(results) == (2 if change == "multi" else 1)
        for result in results:
            assert "正文 one" in result.markdown
            assert result.preview_pages
            assert len(result.preview_pages) == 2
            assert not result.warnings
        assert not _has_mixed_input(str(directory))
        assert not list(target.glob("deck__*_slide_*.png"))
        del old_files[marker]
    assert all(p.read_bytes() == contents for p, contents in old_files.items())
    if entry == "check" or mixed:
        assert set(old_files) == set(target.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_preview", [False, True])
async def test_pptx_never_overwrites_unverified_photo(
    tmp_path: Path, replace_preview: bool,
) -> None:
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pptx(image_dir / "deck.pptx", ["one"])
    if replace_preview:
        pdf = tmp_path / "preview.pdf"
        make_pdf(pdf, ["one"])
        render_pdf_to_dir(
            pdf, image_dir, cfg=PdfRenderConfig(),
            name_prefix="deck_", page_word="slide",
        )
    photo = image_dir / "deck_slide_0001.png"
    Image.new("RGB", (12, 16)).save(photo)
    before = photo.read_bytes()
    with pytest.raises(ValueError, match="PPTX 输入不能与图片或 PDF 混合"):
        await _build_pipeline().process_tree(image_dir, tmp_path / "out")
    assert photo.read_bytes() == before
    assert not (tmp_path / "out" / "document.md").exists()
