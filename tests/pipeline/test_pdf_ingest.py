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

"""process_tree 的 PDF 摄取入口展开端到端测试（纯 mock OCR，CI 友好）。

覆盖 Epic A A1-②：
- 单 PDF → 落 image_dir 根命中 process_many 快路，单 PipelineResult（doc_dir 空）
- 多 PDF → 分子目录走多文档分支，每个 PDF 一个结果（doc_dir = 净化 stem）
- 坏 / 损坏 PDF → 占位失败结果合入，复用部分失败聚合
- PDF 渲染页跳过 content_crop（无屏摄侧栏 UI，据 sentinel 判定，D8）
- 页标记链：anchored sidecar 保留 ``<!-- page: {stem}_page_NNNN.png -->``

断言均从输入派生（mock OCR 文本含渲染页文件名），不写死数据集标识符。
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from docrestore.models import Gap, LayoutRegion, PageOCR, RefineContext, RefinedResult
from docrestore.pipeline.config import LLMConfig, PIIConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.rate_controller import RateController
from tests.pipeline.test_pii_early_window import _RecordingRefiner, _as_refiner
from tests.support.pdf_fixtures import make_pdf


@pytest.fixture(autouse=True)
def _fast_cold_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """冷启动超时缩到 0.5s，避免 mock 路径样本不足时白等。"""
    monkeypatch.setattr(RateController, "COLD_START_TIMEOUT_S", 0.5)


def _build_pipeline() -> Pipeline:
    """带 mock OCR 引擎的 Pipeline：每页 OCR 文本含其渲染文件名，关精修 / PII。"""
    cfg = PipelineConfig(
        llm=LLMConfig(model=""),  # 空 model → 无 refiner → 跳过精修
        pii=PIIConfig(enable=False),
    )
    pipeline = Pipeline(cfg)

    mock_engine = MagicMock()

    async def _ocr(image_path: Path, _out_dir: Path) -> PageOCR:
        return PageOCR(
            image_path=image_path,
            image_size=(100, 100),
            raw_text=f"正文 {image_path.name}",
            cleaned_text=f"正文 {image_path.name}",
            ocr_input_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        )

    mock_engine.ocr = AsyncMock(side_effect=_ocr)
    mock_engine.shutdown = AsyncMock(return_value=None)
    pipeline.set_ocr_engine(mock_engine)
    return pipeline


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("name", [
    "量程>20.png", " leading.png", "相册 (2) & %35.png", "a\nb.png", "p-->.png",
])
async def test_source_filename_never_enters_download_as_a_page_marker(
    tmp_path: Path, name: str, *, private: bool,
) -> None:
    root = tmp_path / "input"
    root.mkdir()
    output = tmp_path / "output"
    Image.new("RGB", (64, 64)).save(root / name)
    pipe = _build_pipeline()
    engine = MagicMock()
    engine.ocr = AsyncMock(return_value=PageOCR(root / name, (64, 64), "Body"))
    pipe.set_ocr_engine(engine)
    pii = PIIConfig(enable=private, ner_backend="none")
    if "\n" in name or "-->" in name:
        reason = "validation_failed" if private else "页标"
        with pytest.raises(ValueError, match=reason):
            await pipe.process_tree(root, output, pii=pii)
        engine.ocr.assert_not_called()
        assert not (output / "document.md").exists()
    else:
        result, = await pipe.process_tree(root, output, pii=pii)
        assert result.output_path.read_text() == "Body\n"
        assert f"<!-- page: {name} -->" in result.markdown


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("sample", ["doc_page_0002.png", "page-000002.img"])
async def test_local_document_distinguishes_alias_from_ambiguous_marker(
    tmp_path: Path, sample: str, *, private: bool,
) -> None:
    root = tmp_path / "input"
    root.mkdir()
    output = tmp_path / "output"
    make_pdf(root / "doc.pdf", ["one", "two"])
    pipe = _build_pipeline()
    example = f"<!-- page: {sample} -->"

    async def recognize(path: Path, target: Path) -> PageOCR:
        text = f"hello\n\n{example}\n\nworld" if "0001" in path.name else "end"
        return PageOCR(
            path, (64, 64), text, cleaned_text=text, output_dir=target,
            ocr_input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )

    pipe.set_ocr_engine(MagicMock(ocr=AsyncMock(side_effect=recognize)))
    pii = PIIConfig(enable=private, ner_backend="none")
    if sample == "doc_page_0002.png":
        reason = "validation_failed" if private else "无法区分"
        with pytest.raises(ValueError, match=reason):
            await pipe.process_tree(root, output, pii=pii)
        if private:
            report = (output / ".quality_report.json").read_text()
            assert reason in report
            assert sample not in report
        assert not (output / "document.md").exists()
        assert not (output / ".original.json").exists()
    else:
        result, = await pipe.process_tree(root, output, pii=pii)
        assert not result.error
        assert result.output_path.read_text().count(example) == 1


@pytest.mark.asyncio
async def test_single_pdf_root_fastpath(tmp_path: Path) -> None:
    """单 PDF → 落根命中快路，单结果（doc_dir 空），两页有序 OCR。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["one", "two"])  # 2 页

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 1
    assert results[0].error == ""
    assert results[0].doc_dir == ""
    # 渲染产物落 image_dir 根（单 PDF），零填充命名
    assert (image_dir / "doc_page_0001.png").exists()
    assert (image_dir / "doc_page_0002.png").exists()
    # mock OCR 文本含渲染页文件名 → markdown 含两页且保序
    md = results[0].markdown
    assert "doc_page_0001.png" in md
    assert "doc_page_0002.png" in md
    assert md.index("doc_page_0001.png") < md.index("doc_page_0002.png")
    assert not (output_dir / ".ppvl_runs").exists()
    assert not (output_dir / ".content_crop").exists()


def test_renamed_pages_do_not_guess_conflicting_crops(tmp_path: Path) -> None:
    from docrestore.pipeline.config import PdfRenderConfig
    from docrestore.pipeline.pipeline import ImageOverrides
    from docrestore.pipeline.render.pdf import render_pdf_to_dir

    pdf = tmp_path / "note.pdf"
    make_pdf(pdf, ["one"])
    history = [
        render_pdf_to_dir(
            pdf, tmp_path, cfg=PdfRenderConfig(zero_pad=width),
            name_prefix="note_", preserve_inputs=True,
        )
        for width in (3, 4, 5)
    ]
    a, b, current = (tmp_path / render.pages[0][0] for render in history)
    renders = {tmp_path: history[-1]}
    boxes = {a: (0, 0, 100, 80), b: (0, 0, 80, 80)}
    with pytest.raises(ValueError, match="历史裁剪框不一致"):
        ImageOverrides(frozenset(), boxes).with_renders(tmp_path, renders)
    omit = ImageOverrides(frozenset({b}), boxes).with_renders(tmp_path, renders)
    assert not omit.selected(tmp_path)
    explicit = (0, 0, 60, 60)
    keep = ImageOverrides(frozenset(), {**boxes, current: explicit})
    assert keep.with_renders(tmp_path, renders).crop_boxes[current] == explicit
    Image.new("RGB", (32, 64)).save(a)
    changed = ImageOverrides(frozenset(), boxes).with_renders(tmp_path, renders)
    assert changed.crop_boxes[current] == boxes[b]
    assert changed.crop_boxes[a] == boxes[a]


@pytest.mark.parametrize("multiple", [False, True])
@pytest.mark.parametrize("version", ["initial", "middle", "another"])
async def test_renamed_pdf_page_tracks_its_own_original(
    tmp_path: Path, version: str, *, multiple: bool,
) -> None:
    """同一张尾页在三个不同原件中出现。历史排除和手动框分别来自第一版和第二版。"""
    from docrestore.pipeline.render import render_pdf_to_dir

    root = tmp_path / "in"
    root.mkdir()
    source = root / "doc.pdf"
    pipeline = _build_pipeline()
    pages: list[Path] = []
    versions: dict[str, bytes] = {}
    for width, name in enumerate(("initial", "middle"), start=4):
        make_pdf(source, [name, "same"])
        versions[name] = source.read_bytes()
        pipeline.config.pdf.zero_pad = width
        render = render_pdf_to_dir(
            source, root, cfg=pipeline.config.pdf,
            name_prefix="doc_", preserve_inputs=True,
        )
        pages.append(root / render.pages[1][0])
    assert pages[0].read_bytes() == pages[1].read_bytes()
    if version == "another":
        make_pdf(source, [version, "same"])
    else:
        source.write_bytes(versions[version])
    if multiple:
        make_pdf(root / "other.pdf", ["other"])
    pipeline.config.pdf.zero_pad = 6
    pipeline.config.ocr.exclude_images = [pages[0].name]
    pipeline.config.ocr.crop_boxes = {pages[1].name: (0, 0, 60, 60)}
    for run in ("changed", "cached"):
        results = await pipeline.process_tree(root, tmp_path / run)
        result, = (r for r in results if r.doc_dir == ("doc" if multiple else ""))
        assert not result.error
        assert result.markdown.count("<!-- page:") == (1 if version == "initial" else 2)
        assert ("doc_page_000002_crop.png" in result.markdown) == (version == "middle")
        assert (result.output_path.parent / ".original.json").exists() == (
            version != "initial"
        )


@pytest.mark.parametrize("selection", ["exclude", "crop"])
@pytest.mark.parametrize("change", ["prefix", "folder", "photo"])
@pytest.mark.parametrize("alias", [False, True], ids=["direct", "via-root"])
async def test_renamed_pdf_page_keeps_verified_selection(
    tmp_path: Path, selection: str, change: str, *, alias: bool,
) -> None:
    """同页内容也要按分册与页号区分。旧页被照片替换后，选择只作用于照片。"""
    root = tmp_path / "in"
    root.mkdir()
    make_pdf(root / "doc.pdf", ["same", "same"])
    pipeline = _build_pipeline()
    await pipeline.process_tree(root, tmp_path / "initial")
    if alias:
        root = tmp_path / "alias"
        root.symlink_to(tmp_path / "in", target_is_directory=True)
    old = root / "doc_page_0002.png"
    assert old.read_bytes() == (root / "doc_page_0001.png").read_bytes()
    if change == "folder":
        make_pdf(root / "another.pdf", ["same", "same"])
    else:
        marker = root / ".render_done.json"
        data = json.loads(marker.read_bytes())
        del data["pages"], data["previous_pages"], data["from_snapshot"]
        marker.write_text(json.dumps(data))
    if change == "photo":
        Image.new("RGB", (166, 197), "red").save(old)
    before = old.read_bytes()
    if selection == "exclude":
        pipeline.config.ocr.exclude_images = [old.name]
    else:
        pipeline.config.ocr.crop_boxes = {old.name: (0, 0, 88, 110)}
    observed: dict[str, tuple[int, int]] = {}

    async def recognize(path: Path, output: Path) -> PageOCR:
        with Image.open(path) as image:
            observed[path.name] = image.size
            return PageOCR(
                path, image.size, "正文 " + path.name,
                ocr_input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )

    pipeline.set_ocr_engine(MagicMock(ocr=AsyncMock(side_effect=recognize)))
    for run in ("upgrade", "cached"):
        observed.clear()
        results = await pipeline.process_tree(root, tmp_path / run)
        assert len(results) == (2 if change == "folder" else 1)
        assert not any(result.error for result in results)
        assert old.read_bytes() == before
        directory = "doc" if change == "folder" else ""
        result, = (row for row in results if row.doc_dir == directory)
        first, second = json.loads(
            (root / directory / ".render_done.json").read_bytes(),
        )["pages"]
        assert first in observed
        if change == "folder":
            assert observed["another_page_0002.png"] == observed[first]
        if change == "photo":
            assert observed[second] == observed[first]
        selected = old.name if change == "photo" else second
        if selection == "exclude":
            assert selected not in observed
            binding = result.output_path.parent / ".original.json"
            assert binding.exists() == (change == "photo")
        else:
            assert observed[selected.removesuffix(".png") + "_crop.png"] == (88, 110)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("phase", ["segment", "final"])
@pytest.mark.parametrize("change", ["drop", "move", "example", "format"])
async def test_refinement_cannot_move_pdf_page_evidence(
    tmp_path: Path, *, private: bool, phase: str, change: str,
) -> None:
    """只改模型回复，核对真实三页 PDF 的预览、下载和补文位置。"""
    inputs, output = tmp_path / "in", tmp_path / "out"
    inputs.mkdir()
    make_pdf(inputs / "doc.pdf", ["one", "two", "three"])
    pipeline = _build_pipeline()
    pipeline.config.llm.enable_cache = False
    original = [f"doc_page_{i:04}.png" for i in range(1, 4)]
    names = [f"page-{i:06}.img" for i in range(1, 4)] if private else original
    first, second, _ = [f"<!-- page: {name} -->" for name in names]
    calls: list[str] = []

    def change_reply(text: str, stage: str) -> str:
        if stage != phase:
            return text
        calls.append(stage)
        formatted = text.replace("正文", "**正文**")
        return {
            "drop": text.replace(second, ""),
            "example": text.replace(second, f"{second}\n~~~\n{second}\n~~~"),
            "move": formatted.replace(second, "").replace(first, first + "\n" + second),
            "format": formatted,
        }[change]

    class Refiner(_RecordingRefiner):
        async def refine(self, text: str, context: RefineContext) -> RefinedResult:
            return RefinedResult(
                markdown=change_reply(text, "segment"), gaps=[Gap(names[0], "A", "B")],
            )

        async def final_refine(self, markdown: str, **kwargs: Any) -> RefinedResult:
            return RefinedResult(markdown=change_reply(markdown, "final"))

        async def fill_gap(self, *args: Any, **kwargs: Any) -> str:
            return "第一页的补文"

    pipeline.set_refiner(_as_refiner(Refiner()))
    engine = pipeline._ocr_engine
    assert isinstance(engine, MagicMock)
    engine.reocr_page = AsyncMock(return_value="首遍确认的文字")
    result, = await pipeline.process_tree(
        inputs, output, pii=PIIConfig(enable=private, ner_backend="none"),
    )
    assert calls == [phase]
    assert result.error == ""
    preview = result.markdown
    previous = -1
    for key in original:
        marker = f"<!-- page: {key} -->"
        assert preview.count(marker) == 1
        body_at = preview.index(" " + key + "\n")
        assert previous < preview.index(marker) < body_at
        previous = body_at
    body = (output / "document.md").read_text("utf-8")
    if change == "format":
        assert "**正文**" in body
        assert body.index("第一页的补文") < body.index(original[1])
    else:
        assert "pii_record_preservation_fallback" in {w.code for w in result.warnings}
        assert "第一页的补文" not in body or body.index("第一页的补文") < (
            body.index(original[1])
        )


async def test_changed_pdf_page_prevents_binding(tmp_path: Path) -> None:
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["one"])
    engine = MagicMock()

    async def ocr(path: Path, output: Path) -> PageOCR:
        Image.new("RGB", (100, 100)).save(path)
        return PageOCR(image_path=path, image_size=(100, 100), raw_text="other")

    engine.ocr = AsyncMock(side_effect=ocr)
    pipe = _build_pipeline()
    pipe.set_ocr_engine(engine)
    output = tmp_path / "out"
    with pytest.raises(ValueError, match="渲染页在识别期间发生变化"):
        await pipe.process_tree(image_dir, output)
    assert not (output / ".original.json").exists()


@pytest.mark.parametrize("stop_at", ["save", "manifest"])
async def test_interrupted_render_cannot_add_old_pages_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_at: str,
) -> None:
    """第二页取消或写清单失败后，重试不能把第一张渲染图当成照片。"""
    from docrestore.pipeline.config import PdfRenderConfig
    from docrestore.pipeline.render import pdf

    inputs, output = tmp_path / "in", tmp_path / "out"
    inputs.mkdir()
    source = inputs / "doc.pdf"
    make_pdf(source, ["first", "last"])
    cancelled, saved = Event(), 0
    save = Image.Image.save

    def interrupt(image: Image.Image, *args: Any, **kwargs: Any) -> None:
        nonlocal saved
        saved += 1
        if saved == 2:
            cancelled.set()
        save(image, *args, **kwargs)

    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise OSError("synthetic write failure")

    with monkeypatch.context() as patch:
        if stop_at == "save":
            patch.setattr(Image.Image, "save", interrupt)
        else:
            patch.setattr(pdf, "_write_sentinel", unavailable)
        with pytest.raises(CancelledError if stop_at == "save" else OSError):
            pdf.render_pdf_to_dir(
                source, inputs, cfg=PdfRenderConfig(), name_prefix="doc_",
                preserve_inputs=True, cancelled=cancelled,
            )
    result, = await _build_pipeline().process_tree(inputs, output)
    assert result.markdown.count("正文 ") == 2
    assert not any(w.code == "pdf_mixed_inputs" for w in result.warnings)
    assert (output / ".original.json").exists()


@pytest.mark.parametrize(
    ("private", "sensitive"), [(False, False), (True, False), (True, True)],
)
@pytest.mark.parametrize("refine", [False, True])
async def test_natural_pdf_pages_keep_equal_boundary_lines(
    tmp_path: Path, *, private: bool, sensitive: bool, refine: bool,
) -> None:
    """页尾与页首同文也分别属于 PDF 自然页，不得作为照片重拍删除。"""
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["first", "second"])
    email = "synthetic@example.com"
    shared = [email if sensitive else "Shared heading on the page",
              "Shared line on the page"]
    bodies = ["\n".join(["First page", *shared]),
              "\n".join([*shared, "Second page"])]
    engine = MagicMock()

    async def ocr(image_path: Path, _output: Path) -> PageOCR:
        index = 0 if image_path.stem.endswith("0001") else 1
        return PageOCR(
            image_path=image_path, image_size=(100, 100), raw_text=bodies[index],
        )

    engine.ocr = AsyncMock(side_effect=ocr)
    engine.shutdown = AsyncMock(return_value=None)
    pipeline = _build_pipeline()
    pipeline.set_ocr_engine(engine)
    refiner = _RecordingRefiner()
    if refine:
        pipeline.set_refiner(_as_refiner(refiner))
    output = tmp_path / "out"
    pii = PIIConfig(enable=private, redact_person_name=False, redact_org_name=False)
    results = await pipeline.process_tree(image_dir, output, pii=pii)
    assert results[0].error == ""
    text = (output / "document.md").read_text("utf-8")
    expected = [pii.email_placeholder if sensitive else shared[0], shared[1]]
    assert all(text.count(line) == 2 for line in expected)
    if sensitive:
        assert email not in text
    if refine:
        assert refiner.refine_inputs
        if sensitive:
            assert all(email not in request for request in refiner.refine_inputs)
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    assert any(item["code"] == "merger.pdf_source_pages_preserved"
               for item in report["issues"])
    assert all(line not in json.dumps(report) for line in shared)


@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("evidence_first", [False, True])
async def test_pdf_keeps_both_pages_and_inherits_layout_signature(
    tmp_path: Path, *, refine: bool, evidence_first: bool,
) -> None:
    """保留 PDF 自然页时，相邻同源文本的版面署名不能泄漏。"""
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["first", "second"])
    name = "Avery Vale"
    shared = f"Presenter {name}\nShared explanation"
    bodies = [f"Opening paragraph.\n\n{shared}", f"{shared}\n\nClosing paragraph."]
    engine = MagicMock()

    async def ocr(image_path: Path, _output: Path) -> PageOCR:
        index = 0 if image_path.stem.endswith("0001") else 1
        regions = []
        if index == int(not evidence_first):
            regions.append(LayoutRegion((0, 0, 100, 20), "text", f"Author: {name}"))
        with Image.open(image_path) as image:
            size = image.size
        return PageOCR(
            image_path=image_path, image_size=size, raw_text=bodies[index],
            layout_regions=regions, coordinate_space="input",
            geometry_image_path=image_path,
            geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        )

    engine.ocr = AsyncMock(side_effect=ocr)
    engine.shutdown = AsyncMock(return_value=None)
    pipeline = _build_pipeline()
    pipeline.set_ocr_engine(engine)
    refiner = _RecordingRefiner()
    if refine:
        pipeline.set_refiner(_as_refiner(refiner))
    pii = PIIConfig(enable=True, ner_backend="none")
    output = tmp_path / "out"
    results = await pipeline.process_tree(image_dir, output, pii=pii)
    assert results[0].error == ""
    result = results[0]
    delivered = (output / "document.md").read_text("utf-8")
    assert name not in delivered
    assert delivered.count(pii.person_name_placeholder) == 2
    assert delivered.count("Shared explanation") == 2
    assert not result.entity_check_incomplete
    layout_path = output / ".layout.json"
    if layout_path.exists():
        assert name not in layout_path.read_text("utf-8")
    assert name not in (output / ".quality_report.json").read_text("utf-8")
    if refine:
        assert refiner.refine_inputs
        assert all(name not in request for request in refiner.refine_inputs)


@pytest.mark.parametrize("refine", [False, True])
async def test_pdf_late_layout_evidence_crosses_three_preserved_pages(
    tmp_path: Path, *, refine: bool,
) -> None:
    """最后一页才出现的署名须在任何精修请求前覆盖连续重拍页。"""
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["first", "second", "third"])
    name = "Avery Vale"
    shared = f"Presenter {name}\nShared explanation"
    bodies = [f"Opening paragraph.\n\n{shared}", shared,
              f"{shared}\n\nClosing paragraph."]
    engine = MagicMock()

    async def ocr(image_path: Path, _output: Path) -> PageOCR:
        index = int(image_path.stem[-4:]) - 1
        regions = ([LayoutRegion((0, 0, 100, 20), "text", f"Author: {name}")]
                   if index == 2 else [])
        with Image.open(image_path) as image:
            size = image.size
        return PageOCR(
            image_path=image_path, image_size=size, raw_text=bodies[index],
            layout_regions=regions, coordinate_space="input",
            geometry_image_path=image_path,
            geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        )

    engine.ocr = AsyncMock(side_effect=ocr)
    engine.shutdown = AsyncMock(return_value=None)
    pipeline = _build_pipeline()
    pipeline.set_ocr_engine(engine)
    refiner = _RecordingRefiner()
    if refine:
        pipeline.set_refiner(_as_refiner(refiner))
    pii = PIIConfig(enable=True, ner_backend="none")
    output = tmp_path / "out"
    result, = await pipeline.process_tree(image_dir, output, pii=pii)
    assert result.error == ""
    assert not result.entity_check_incomplete
    delivered = (output / "document.md").read_text("utf-8")
    assert name not in delivered
    assert delivered.count(pii.person_name_placeholder) == 3
    assert delivered.count("Shared explanation") == 3
    layout_path = output / ".layout.json"
    if layout_path.exists():
        assert name not in layout_path.read_text("utf-8")
    if refine:
        assert refiner.refine_inputs
        assert all(name not in request for request in refiner.refine_inputs)


@pytest.mark.parametrize("refine", [False, True])
@pytest.mark.parametrize("evidence_first", [False, True])
@pytest.mark.parametrize("variant", ["plain", "html", "case"])
async def test_pdf_unlinked_sensitive_occurrence_reports_incomplete(
    tmp_path: Path, *, refine: bool, evidence_first: bool, variant: str,
) -> None:
    """同名但不足以建立页间位置对应时，即使允许 NER 失败也不得外发。"""
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["first", "second"])
    name = "Avery Vale"
    bodies = [f"Presenter {name}\nFirst context", f"Presenter {name}\nOther context"]
    alternative = {"plain": name, "html": name.replace(" ", "&#32;"),
                   "case": name.lower()}[variant]
    target_index = int(evidence_first)
    bodies[target_index] = bodies[target_index].replace(name, alternative)
    engine = MagicMock()

    async def ocr(image_path: Path, _output: Path) -> PageOCR:
        index = int(image_path.stem[-4:]) - 1
        regions = ([LayoutRegion((0, 0, 100, 20), "text", f"Author: {name}")]
                   if index == int(not evidence_first) else [])
        with Image.open(image_path) as image:
            size = image.size
        return PageOCR(
            image_path=image_path, image_size=size, raw_text=bodies[index],
            layout_regions=regions, coordinate_space="input",
            geometry_image_path=image_path,
            geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        )

    engine.ocr = AsyncMock(side_effect=ocr)
    engine.shutdown = AsyncMock(return_value=None)
    pipeline = _build_pipeline()
    pipeline.set_ocr_engine(engine)
    refiner = _RecordingRefiner()
    if refine:
        pipeline.set_refiner(_as_refiner(refiner))
    pii = PIIConfig(
        enable=True, ner_backend="none", block_cloud_on_detect_failure=False,
    )
    output = tmp_path / "out"
    result, = await pipeline.process_tree(image_dir, output, pii=pii)
    assert result.error == ""
    assert result.entity_check_incomplete
    assert (output / "document.md").read_text("utf-8").startswith("脱敏检查未完成。")
    assert not refiner.refine_inputs
    assert any(warning.code == "pii_entity_check_incomplete"
               for warning in result.warnings)
    assert name not in (output / ".quality_report.json").read_text("utf-8")


@pytest.mark.parametrize("ambiguous", [False, True])
async def test_pdf_late_ambiguous_layout_blocks_earlier_refinement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ambiguous: bool,
) -> None:
    """尾页版面证据无法定位时，前面已分段的正文也不能先行外发。"""
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", [str(index) for index in range(6)])
    name = "Avery Vale"
    filler = "\n".join(f"Detail {index} for this source page." for index in range(80))
    engine = MagicMock()

    async def ocr(image_path: Path, _output: Path) -> PageOCR:
        index = int(image_path.stem[-4:]) - 1
        body = (f"Presenter {name}\n{filler}\nPage {index}"
                if index < 5 else f"First {name}.\n\nSecond {name}.")
        regions = ([LayoutRegion((0, 0, 100, 20), "text", f"Author: {name}")]
                   if index == 5 and ambiguous else [])
        with Image.open(image_path) as image:
            size = image.size
        return PageOCR(
            image_path=image_path, image_size=size, raw_text=body,
            layout_regions=regions, coordinate_space="input",
            geometry_image_path=image_path,
            geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        )

    engine.ocr = AsyncMock(side_effect=ocr)
    engine.shutdown = AsyncMock(return_value=None)
    monkeypatch.setattr(RateController, "target_segment_chars", lambda _: 1400)
    pipeline = _build_pipeline()
    pipeline.set_ocr_engine(engine)
    refiner = _RecordingRefiner()
    pipeline.set_refiner(_as_refiner(refiner))
    pii = PIIConfig(
        enable=True, ner_backend="none", block_cloud_on_detect_failure=False,
    )
    result, = await pipeline.process_tree(image_dir, tmp_path / "out", pii=pii)
    assert result.entity_check_incomplete is ambiguous
    assert bool(refiner.refine_inputs) is not ambiguous


@pytest.mark.parametrize("refine", [False, True])
async def test_pdf_independently_redacted_variants_can_complete(
    tmp_path: Path, *, refine: bool,
) -> None:
    """两页同名变体均有独立署名遮盖时，不应仅因同名误报未完成。"""
    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["first", "second"])
    names = ["Avery Vale", "AVERY VALE"]
    bodies = [f"Author: {name}\nContext {index}" for index, name in enumerate(names)]
    engine = MagicMock()

    async def ocr(image_path: Path, _output: Path) -> PageOCR:
        index = int(image_path.stem[-4:]) - 1
        region = LayoutRegion((0, 0, 100, 20), "text", f"Author: {names[index]}")
        with Image.open(image_path) as image:
            size = image.size
        return PageOCR(
            image_path=image_path, image_size=size, raw_text=bodies[index],
            layout_regions=[region], coordinate_space="input",
            geometry_image_path=image_path,
            geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
        )

    engine.ocr = AsyncMock(side_effect=ocr)
    engine.shutdown = AsyncMock(return_value=None)
    pipeline = _build_pipeline()
    pipeline.set_ocr_engine(engine)
    refiner = _RecordingRefiner()
    if refine:
        pipeline.set_refiner(_as_refiner(refiner))
    pii = PIIConfig(enable=True, ner_backend="none")
    result, = await pipeline.process_tree(image_dir, tmp_path / "out", pii=pii)
    assert not result.entity_check_incomplete
    assert all(name not in result.markdown for name in names)
    assert result.markdown.count(pii.person_name_placeholder) == 2
    assert bool(refiner.refine_inputs) is refine


@pytest.mark.parametrize("name", ["photo.png", "photo_page_2.png", "doc_page_0002.png"])
async def test_pdf_render_directory_with_photo_keeps_uncertain_boundary(
    tmp_path: Path, name: str,
) -> None:
    """目录级 PDF 标记覆盖混入照片时，边界仍应保留并提示。"""
    from PIL import Image

    image_dir = tmp_path / "in"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["first", "second"])
    Image.new("RGB", (100, 100), "white").save(image_dir / name)
    original = (image_dir / name).read_bytes()
    shared = ["Shared heading on the page", "Shared line on the page"]
    engine = MagicMock()

    async def ocr(image_path: Path, _output: Path) -> PageOCR:
        if image_path.name == name:
            body = "\n".join([*shared, "Photo page"])
        elif image_path.stem.endswith("0001"):
            body = "\n".join(["First page", *shared])
        else:
            body = "\n".join(shared)
        return PageOCR(image_path=image_path, image_size=(100, 100), raw_text=body)

    engine.ocr = AsyncMock(side_effect=ocr)
    engine.shutdown = AsyncMock(return_value=None)
    pipeline = _build_pipeline()
    pipeline.set_ocr_engine(engine)
    output = tmp_path / "out"
    results = await pipeline.process_tree(image_dir, output)
    assert (image_dir / name).read_bytes() == original
    assert results[0].error == ""
    text = (output / "document.md").read_text("utf-8")
    assert all(text.count(line) == 3 for line in shared)
    assert not (output / ".original.json").exists()
    assert "pdf_mixed_inputs" in {w.code for w in results[0].warnings}
    if name == "doc_page_0002.png":
        marker = json.loads((image_dir / ".render_done.json").read_bytes())
        assert name not in marker["pages"]
        before = {p: p.stat().st_mtime_ns for p in image_dir.glob("*.png")}
        again, = await pipeline.process_tree(image_dir, tmp_path / "again")
        assert again.markdown == results[0].markdown
        assert {p: p.stat().st_mtime_ns for p in image_dir.glob("*.png")} == before
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    assert any(item["code"] == "merger.pdf_source_pages_preserved"
               for item in report["issues"])


@pytest.mark.asyncio
async def test_single_pdf_anchored_markers(tmp_path: Path) -> None:
    """anchored sidecar 保留页标记，指向渲染页文件名（页标识契约）。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pdf(image_dir / "doc.pdf", ["one", "two"])

    await _build_pipeline().process_tree(image_dir, output_dir)

    anchored = sorted(output_dir.glob("**/*anchored.md"))
    assert anchored, "应生成 anchored sidecar"
    marker_text = anchored[0].read_text(encoding="utf-8")
    assert "<!-- page: doc_page_0001.png -->" in marker_text
    assert "<!-- page: doc_page_0002.png -->" in marker_text


@pytest.mark.asyncio
async def test_multi_pdf_two_results(tmp_path: Path) -> None:
    """多 PDF → 分子目录，每个 PDF 一个结果（doc_dir = stem）。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pdf(image_dir / "alpha.pdf", ["a"])  # 1 页
    make_pdf(image_dir / "beta.pdf", ["b"])  # 1 页

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 2
    by_dir = {r.doc_dir: r for r in results}
    assert set(by_dir) == {"alpha", "beta"}
    assert by_dir["alpha"].error == ""
    assert "alpha_page_0001.png" in by_dir["alpha"].markdown
    assert by_dir["beta"].error == ""
    assert "beta_page_0001.png" in by_dir["beta"].markdown
    # 多 PDF 分子目录
    assert (image_dir / "alpha" / "alpha_page_0001.png").exists()
    assert (image_dir / "beta" / "beta_page_0001.png").exists()


@pytest.mark.asyncio
async def test_corrupt_pdf_partial_failure(tmp_path: Path) -> None:
    """坏 PDF（多 PDF 批中之一）→ 占位失败结果，其他正常产出。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    make_pdf(image_dir / "good.pdf", ["g"])  # 1 页
    make_pdf(image_dir / "bad.pdf", ["previous"])
    await _build_pipeline().process_tree(image_dir, output_dir)
    assert (image_dir / "bad" / "bad_page_0001.png").exists()
    (image_dir / "bad.pdf").write_bytes(b"%PDF-1.4 broken \x00\x01")

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 2
    by_dir = {r.doc_dir: r for r in results}
    assert by_dir["good"].error == ""
    assert "good_page_0001.png" in by_dir["good"].markdown
    assert by_dir["bad"].error != ""  # 坏 PDF → 占位失败
    assert by_dir["bad"].markdown == ""


@pytest.mark.asyncio
async def test_photos_enter_canvas_after_pdf_dispatch(
    tmp_path: Path, stub_canvas_stages: None,
) -> None:
    """纯图片目录经摄取分流后仍产出一份经过画布核验的文档。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    (image_dir / "p1.jpg").write_bytes(b"fake")
    (image_dir / "p2.jpg").write_bytes(b"fake")

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 1
    assert results[0].doc_dir == ""
    assert results[0].error == ""
    assert (output_dir / ".ppvl_runs").is_dir()
