# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#190 对照真实 JSON、失败批次和原件，验证编辑、删除与状态竞争。"""

from __future__ import annotations

import asyncio
import json
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from zipfile import ZipFile

import pytest
from PIL import Image
from pptx import Presentation

from docrestore.api import routes
from docrestore.api.errors import ApiBusinessError
from docrestore.api.routes import _stage_files
from docrestore.library.candidate import Attempt, Candidate
from docrestore.library.contracts import LibraryError, Principal, canonical, digest
from docrestore.library.delivery import Delivery, Notice, current_delivery
from docrestore.library.objects import MAX_OBJECT
from docrestore.library.store import Store
from docrestore.models import PageOCR, PipelineResult, PipelineWarning
from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
from docrestore.output.code_renderer import render_code_files
from docrestore.output.doc_meta_sidecar import (
    INCOMPLETE_ENTITY_NOTICE, DocMeta, WarningEntry, write_doc_meta,
)
from docrestore.output.exporters.json_exporter import build_document_json
from docrestore.output.geometry_reference import publish_geometry_reference
from docrestore.output.original import ORIGINAL_FILENAME
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME, publish_manual_image, published_images,
)
from docrestore.pipeline.render import PdfRenderResult, pdf, pptx_to_markdown
from docrestore.pipeline.task_manager import (
    OutputDirectoryBusyError, Task, TaskManager, TaskStatus,
)
from tests.pipeline.test_pdf_ingest import _build_pipeline
from tests.support.pdf_fixtures import make_pdf
from tests.support.pptx_fixtures import make_rich_pptx

from .code_support import code_task
from .task_support import fixture_task


@pytest.mark.parametrize("large", [False, True])
async def test_unusable_optional_photo_keeps_body(
    tmp_path: Path, store: Store, owner: Principal, large: bool,
) -> None:
    fx = fixture_task(tmp_path)
    before = await fx.prepare(store, owner)
    with fx.photo.open("wb") as stream:
        stream.write(b"invalid image")
        if large:
            stream.truncate(MAX_OBJECT + 1)
    item = await fx.prepare(store, owner)
    unit, = item.units
    assert unit.body.sha256 == before.units[0].body.sha256
    assert not unit.assets
    reason = "ORIGINAL_TOO_LARGE" if large else "ORIGINAL_INVALID"
    assert reason in unit.missing
    with fx.sample.result.open("wb") as stream:
        if large:
            stream.truncate(MAX_OBJECT + 1)
    with pytest.raises(LibraryError, match=(
        "LIBRARY_FILE_TOO_LARGE" if large else "RESULT_NOT_DELIVERED"
    )):
        await fx.prepare(store, owner)


@pytest.mark.parametrize("large", [False, True])
async def test_unusable_original_still_watched(
    tmp_path: Path, store: Store, owner: Principal, large: bool,
) -> None:
    fx = fixture_task(tmp_path)
    with fx.photo.open("wb") as stream:
        stream.truncate(MAX_OBJECT + 1 if large else 12)
    save = Delivery.save

    def replace(delivery: Delivery, target: Store, attempt: Attempt) -> Candidate:
        Image.new("RGB", (20, 20)).save(fx.photo)
        return save(delivery, target, attempt)

    with (
        patch.object(Delivery, "save", replace),
        pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"),
    ):
        await fx.prepare(store, owner)
    assert not any(store.objects.usage().values())


async def test_pdf_cannot_inherit_code_from_previous_delivery(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = await code_task(tmp_path)
    original = tmp_path / "pdf" / "volume.pdf"
    original.parent.mkdir()
    make_pdf(original, ["new"])
    fx.manager = TaskManager(_build_pipeline(), storage=fx.manager.storage)
    fx.task = fx.manager.create_task(str(original.parent), fx.task.output_dir)
    await fx.manager.run_task(fx.task.task_id)
    assert fx.task.status == TaskStatus.COMPLETED
    assert original.stem in fx.task.results[0].markdown
    with pytest.raises(LibraryError, match="RESULT_NOT_DELIVERED"):
        await fx.prepare(store, owner)
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        with pytest.raises(ApiBusinessError):
            await routes.get_task_files_index(fx.task.task_id)
        with pytest.raises(ApiBusinessError):
            await routes.get_task_code_file(fx.task.task_id, "src/m.py")
        response = await routes.download_task_result(fx.task.task_id)
        with ZipFile(BytesIO(bytes(response.body))) as archive:
            assert original.stem in archive.read("document.md").decode()
            assert "files-index.json" not in archive.namelist()
            assert not any(name.startswith("files/") for name in archive.namelist())


@pytest.mark.parametrize("image", [
    '<img src="images/visible.png" SRC="images/other.png">',
    '<img src=" images/visible.png ">',
])
async def test_attachment_is_the_rendered_html_image(
    tmp_path: Path, store: Store, owner: Principal, image: str,
) -> None:
    fx = fixture_task(tmp_path)
    out = fx.sample.result.parent
    visible, other = "images/visible.png", "images/other.png"
    Image.new("RGB", (8, 8), "blue").save(out / visible)
    Image.new("RGB", (8, 8), "red").save(out / other)
    (out / ".public_images").write_text(f"{visible}\n{other}\n", encoding="utf-8")
    (out / ANCHORED_DOCUMENT_FILENAME).write_text(image, encoding="utf-8")
    fx.sample.result.write_text(image, encoding="utf-8")
    fx.task.results[0].markdown = image
    item = await fx.prepare(store, owner)
    asset, = [a for a in item.units[0].assets if a.ref.role == "attachment"]
    assert asset.name == visible
    expected = (out / visible).read_bytes()
    assert store.objects.read(item.attempt.holder, asset.ref) == expected


@pytest.mark.parametrize("entry", ["zip", "asset", "json", "manual", "code"])
async def test_new_delivery_does_not_publish_old_images(
    tmp_path: Path, entry: str,
) -> None:
    fx = fixture_task(tmp_path)
    out = fx.sample.result.parent
    stale = "images/old.png"
    old = out / stale
    Image.new("RGB", (8, 8)).save(old)
    if entry == "code":
        (out / ANCHORED_DOCUMENT_FILENAME).write_text("上次正文", encoding="utf8")
        await render_code_files([], out)
        assert published_images(out, out) == frozenset()
        assert not (out / ANCHORED_DOCUMENT_FILENAME).exists()
    else:
        (out / ".pptx_images").write_text(stale + "\n", encoding="utf8")
        root = tmp_path / "new-pdf"
        root.mkdir()
        make_pdf(root / "volume.pdf", ["new"])
        manager = TaskManager(_build_pipeline(), storage=fx.manager.storage)
        task = manager.create_task(str(root), str(out))
        await manager.run_task(task.task_id)
        assert task.status is TaskStatus.COMPLETED
        with patch.object(routes, "_get_manager", return_value=manager):
            if entry == "zip":
                reply = await routes.download_task_result(task.task_id)
                with ZipFile(BytesIO(bytes(reply.body))) as archive:
                    assert stale not in archive.namelist()
            elif entry == "asset":
                with pytest.raises(ApiBusinessError) as error:
                    await routes.get_task_asset(task.task_id, stale)
                assert error.value.status_code == 404
            elif entry == "json":
                payload = build_document_json(out / "document.md", out / "images")
                assert payload["unreferenced_assets"] == []
                assert "volume_page_0001.png" in str(payload["document"])
            elif entry == "manual":
                manual = "manual_789.jpg"
                Image.new("RGB", (5, 7)).save(out / "images" / manual)
                publish_manual_image(out, manual)
                assert published_images(out, out) == frozenset({f"images/{manual}"})
    assert old.exists()


@pytest.mark.parametrize("failure", ["quality", "meta"])
async def test_pdf_reuse_does_not_inherit_old_report_after_io_error(
    tmp_path: Path, store: Store, owner: Principal, failure: str,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    make_pdf(root / "volume.pdf", ["new"])
    output = fx.sample.result.parent
    fx.task.image_dir = str(root)
    write_doc_meta(output, DocMeta(warnings=[WarningEntry("stale_warning")]))
    (output / ".quality_report.json").write_text('{"issues":[{"code":"stale_issue"}]}')
    target = (
        "docrestore.pipeline.quality_report._publish_report" if failure == "quality"
        else "docrestore.output.doc_meta_sidecar.write_doc_meta"
    )
    with patch(target, side_effect=OSError("synthetic write failure")):
        fx.task.results = await _build_pipeline().process_tree(root, output)
    item = await fx.prepare(store, owner)
    payload = build_document_json(fx.sample.result, output / "images")
    assert "stale_warning" not in str(payload["warnings"])
    assert "stale_warning" not in str(item.quality)
    assert "stale_issue" not in str(item.quality)
    assert item.quality["meta_present"] == (failure != "meta")
    assert (item.quality["issues"] is None) == (failure == "quality")


async def test_pdf_page_inside_fence_is_bound_to_render(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    original = root / "volume.pdf"
    make_pdf(original, ["one", "two"])
    output = fx.sample.result.parent
    fx.task.image_dir = str(root)
    pipe = _build_pipeline()
    fence = chr(96) * 3
    content = [f"{fence}python\nprint(1)", f"print(2)\n{fence}"]

    async def ocr(path: Path, target: Path) -> PageOCR:
        index = int(path.stem.rsplit("_", 1)[1]) - 1
        return PageOCR(
            image_path=path, image_size=(100, 100), raw_text=content[index],
            ocr_input_sha256=digest(path.read_bytes()),
        )

    pipe.set_ocr_engine(MagicMock(ocr=AsyncMock(side_effect=ocr)))
    fx.task.results = await pipe.process_tree(root, output)
    assert (output / ORIGINAL_FILENAME).is_file()
    names = sorted(p.name for p in root.glob("*.png"))
    assert len(names) == 2
    assert all(name in fx.task.results[0].markdown for name in names)
    body = (output / "document.md").read_bytes()
    assert not any(name.encode() in body for name in names)
    item = await fx.prepare(store, owner)
    unit, = item.units
    pages = unit.evidence["pages"]
    assert isinstance(pages, list)
    assert [p["page"] for p in pages if isinstance(p, dict)] == names
    asset, = unit.assets
    assert asset.ref.sha256 == digest(original.read_bytes())


async def test_pdf_render_uses_the_original_it_binds(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    """只在 PDFium 打开和读取时换入另一份同页数的原件，发布前已恢复。"""
    fx = fixture_task(tmp_path)
    inputs = tmp_path / "source"
    inputs.mkdir()
    source = inputs / "volume.pdf"
    make_pdf(source, ["correct version"])
    original = source.read_bytes()
    pipe = _build_pipeline()
    expected = pdf.render_pdf_to_dir(
        source, tmp_path / "reference", cfg=pipe.config.pdf, name_prefix="volume_",
    )
    rasterize = pdf._rasterize

    def briefly_replace(*args: Any, **kwargs: Any) -> tuple[int, dict[str, str]]:
        try:
            make_pdf(source, ["other version"])
            return rasterize(*args, **kwargs)
        finally:
            source.write_bytes(original)

    fx.task.image_dir = str(inputs)
    with patch.object(pdf, "_rasterize", side_effect=briefly_replace):
        fx.task.results = await pipe.process_tree(inputs, fx.sample.result.parent)
    item = await fx.prepare(store, owner)
    asset, = item.units[0].assets
    assert asset.ref.sha256 == digest(original)
    for name, sha in expected.pages:
        assert digest((inputs / name).read_bytes()) == sha


@pytest.mark.parametrize("step", ["manual", "rectify", "transformed", "unproven"])
async def test_pdf_binding_checks_preprocessing_input(
    tmp_path: Path, store: Store, owner: Principal, step: str,
) -> None:
    """原件、页图、裁剪输入和识别结果必须来自同一轮。"""
    from docrestore.processing import content_crop, slide_rectify

    fx = fixture_task(tmp_path)
    inputs = tmp_path / "source"
    inputs.mkdir()
    source = inputs / "volume.pdf"
    make_pdf(source, ["correct version"])
    page = inputs / "volume_page_0001.png"
    pipe = _build_pipeline()
    pipe.config.ocr.model = "deepseek/DeepSeek-OCR-2"
    pipe.config.ppt.enable = step == "rectify"
    if step in {"manual", "transformed"}:
        pipe.config.ocr.crop_boxes = {page.name: (0, 0, 100, 100)}
    fx.task.image_dir = str(inputs)
    output = fx.sample.result.parent
    seen: list[str] = []

    async def ocr(path: Path, target: Path) -> PageOCR:
        if step == "transformed":
            Image.new("RGB", (100, 100), "red").save(path)
        with Image.open(path) as image:
            color = image.convert("RGB").getpixel((50, 50))
            seen.append("original" if color == (255, 255, 255) else "wrong")
            return PageOCR(
                image_path=path, image_size=image.size, raw_text=seen[-1],
                ocr_input_sha256=(
                    None if step == "unproven" else digest(path.read_bytes())
                ),
            )

    pipe.set_ocr_engine(MagicMock(ocr=AsyncMock(side_effect=ocr)))
    if step in {"manual", "rectify"}:
        module, name = (
            (content_crop, "crop_page_manual") if step == "manual"
            else (slide_rectify, "rectify_page")
        )
        transform = getattr(module, name)

        async def swap(*args: Any, **kwargs: Any) -> Path:
            original = page.read_bytes()
            try:
                Image.new("RGB", (300, 300), "red").save(page)
                result = await transform(*args, **kwargs)
                assert isinstance(result, Path)
                return result
            finally:
                page.write_bytes(original)

        corners = slide_rectify.Quad((0, 0), (100, 0), (100, 100), (0, 100))
        with (
            patch.object(module, name, side_effect=swap),
            patch.object(slide_rectify, "detect_slide_quad", return_value=corners),
        ):
            fx.task.results = await pipe.process_tree(inputs, output)
        assert seen == ["original"]
        item = await fx.prepare(store, owner)
        asset, = item.units[0].assets
        assert asset.ref.sha256 == digest(source.read_bytes())
    elif step == "transformed":
        with pytest.raises(ValueError, match="渲染页在识别期间发生变化"):
            await pipe.process_tree(inputs, output)
        assert not (output / ORIGINAL_FILENAME).exists()
    else:
        fx.task.results = await pipe.process_tree(inputs, output)
        item = await fx.prepare(store, owner)
        assert item.units[0].assets == []
        assert "ORIGINAL_MISSING" in item.units[0].missing
        assert not (output / ORIGINAL_FILENAME).exists()


async def test_partial_pdf_without_inputs_cannot_offer_previews_as_originals(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    inputs = tmp_path / "source"
    inputs.mkdir()
    source = inputs / "volume.pdf"
    make_pdf(source, ["one", "two"])
    pipe = _build_pipeline()
    pipe.config.ocr.model = "deepseek/DeepSeek-OCR-2"
    pipe.config.ocr.exclude_images = ["volume_page_0002.png"]
    fx.task.image_dir = str(inputs)
    fx.task.results = await pipe.process_tree(inputs, fx.sample.result.parent)
    source.unlink()
    (inputs / ".render_done.json").unlink()
    assert (inputs / "volume_page_0001.png").is_file()
    item = await fx.prepare(store, owner)
    assert item.units[0].assets == []
    assert "ORIGINAL_MISSING" in item.units[0].missing


async def test_old_pdf_page_hashes_alone_cannot_prove_the_render_input(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    inputs = tmp_path / "source"
    inputs.mkdir()
    source = inputs / "volume.pdf"
    make_pdf(source, ["original"])
    pipe = _build_pipeline()
    output = fx.sample.result.parent
    fx.task.image_dir = str(inputs)
    fx.task.results = await pipe.process_tree(inputs, output)
    marker = inputs / ".render_done.json"
    data = json.loads(marker.read_bytes())
    data.pop("from_snapshot", None)
    marker.write_bytes(canonical(data))
    item = await fx.prepare(store, owner)
    assert "ORIGINAL_MISSING" in item.units[0].missing
    fx.task.results = await pipe.process_tree(inputs, output)
    asset, = (await fx.prepare(store, owner)).units[0].assets
    assert asset.ref.sha256 == digest(source.read_bytes())
    assert list(inputs.glob("*.png")) == [inputs / "volume_page_0001.png"]


async def test_rerender_elsewhere_cannot_upgrade_legacy_pdf_binding(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    source = root / "volume.pdf"
    make_pdf(source, ["replacement"])
    pipe = _build_pipeline()
    output = fx.sample.result.parent
    fx.task.image_dir = str(root)
    fx.task.results = await pipe.process_tree(root, output)
    marker = root / ".render_done.json"
    record = json.loads(marker.read_bytes())
    record.pop("from_snapshot", None)
    marker.write_bytes(canonical(record))
    binding = output / ORIGINAL_FILENAME
    data = json.loads(binding.read_bytes())
    data["version"] = 1
    binding.write_bytes(canonical(data))
    before = await fx.prepare(store, owner)
    assert not before.units[0].assets

    # 另一任务重绘后，输入侧有了新版证明，但旧成稿没有核验过实际 OCR 输入。
    await pipe.process_tree(root, tmp_path / "other-output")
    old = await fx.prepare(store, owner)
    assert old.units[0].body.sha256 == before.units[0].body.sha256
    assert not old.units[0].assets
    assert "ORIGINAL_MISSING" in old.units[0].missing
    fx.task.results = await pipe.process_tree(root, output)
    asset, = (await fx.prepare(store, owner)).units[0].assets
    assert asset.ref.sha256 == digest(source.read_bytes())


@pytest.mark.parametrize("batch", [1, 2])
async def test_pdf_deepseek_cache_tracks_rendered_bytes(
    tmp_path: Path, store: Store, owner: Principal, batch: int,
) -> None:
    """只替换推理进程，保留真实缓存、渲染、成稿和暂存路径。"""
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    original = root / "volume.pdf"
    output = fx.sample.result.parent
    fx.task.image_dir = str(root)
    pipe = _build_pipeline()
    pipe.config.ocr.ocr_batch_size = batch
    pipe.config.ocr.model = "deepseek/DeepSeek-OCR-2"
    engine = DeepSeekOCR2Engine(pipe.config.ocr)
    pipe.set_ocr_engine(engine)

    def infer(path: Path, target: Path) -> dict[str, object]:
        folder = target / f"{path.stem}_OCR"
        folder.mkdir(exist_ok=True)
        body = digest(path.read_bytes())
        (folder / "result.mmd").write_text(body)
        return {
            "ok": True, "raw_text": body, "image_size": [100, 100],
            "image_path": str(path), "ocr_dir": str(folder), "input_sha256": body,
        }

    async def worker(cmd: dict[str, object]) -> dict[str, object]:
        target = Path(str(cmd["output_dir"]))
        paths = cmd.get("image_paths")
        if isinstance(paths, list):
            return {"ok": True, "results": [infer(Path(p), target) for p in paths]}
        return infer(Path(str(cmd["image_path"])), target)

    page_bytes = b""
    original_ocr = engine.ocr

    async def swapped(path: Path, target: Path) -> PageOCR:
        current = path.read_bytes()
        try:
            path.write_bytes(page_bytes)
            return await original_ocr(path, target)
        finally:
            path.write_bytes(current)

    with patch.object(engine, "_send_command", side_effect=worker) as send:
        for label in ("first", "replacement"):
            make_pdf(original, [label])
            if page_bytes and batch == 1:
                # 仅在缓存查验时临时出现旧页，绑定时磁盘已换回本轮页。
                with (
                    patch.object(engine, "ocr", side_effect=swapped),
                    pytest.raises(ValueError, match="渲染页在识别期间发生变化"),
                ):
                    await pipe.process_tree(root, output)
                send.assert_not_called()
                assert not (output / ORIGINAL_FILENAME).exists()
            fx.task.results = await pipe.process_tree(root, output)
            page, = root.glob("*.png")
            page_bytes = page.read_bytes()
            item = await fx.prepare(store, owner)
            unit, = item.units
            asset, = unit.assets
            assert asset.ref.sha256 == digest(original.read_bytes())
            body = store.objects.read(item.attempt.holder, unit.body).decode()
            assert digest(page_bytes) in body
            send.reset_mock()
            await pipe.process_tree(root, output)
            send.assert_not_called()
        cache, = output.rglob("result.mmd")
        cache.write_text("changed")
        result, = await pipe.process_tree(root, output)
        assert digest(page.read_bytes()) in result.markdown
        send.assert_called_once()
        marker, = output.rglob(".deepseek-cache.json")
        marker.unlink()
        send.reset_mock()
        await pipe.process_tree(root, output)
        send.assert_called_once()


@pytest.mark.parametrize("legacy", [True, False])
async def test_pdf_alternate_prefix_and_pre_manifest_pages(
    tmp_path: Path, store: Store, owner: Principal, legacy: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    original = root / "volume.pdf"
    make_pdf(original, ["one", "two"])
    pipe = _build_pipeline()
    sentinel = root / ".render_done.json"
    photo = root / f"{original.stem}_page_0002.png"
    if legacy:
        await pipe.process_tree(root, tmp_path / "baseline")
        record = json.loads(sentinel.read_bytes())
        for key in ("pages", "previous_pages", "from_snapshot"):
            del record[key]
        sentinel.write_bytes(canonical(record))
    else:
        Image.new("RGB", (24, 42)).save(photo)
        pipe.config.ocr.exclude_images = [photo.name]
    unchanged = photo.read_bytes()
    fx.task.image_dir = str(root)
    for _ in range(2):
        fx.task.results = await pipe.process_tree(root, fx.sample.result.parent)
        result, = fx.task.results
        assert "pdf_mixed_inputs" not in {w.code for w in result.warnings}
        assert result.markdown.count("<!-- page:") == 2
        assert photo.read_bytes() == unchanged
        item = await fx.prepare(store, owner)
        asset, = item.units[0].assets
        assert asset.ref.sha256 == digest(original.read_bytes())
    if legacy:
        Image.new("RGB", (42, 24)).save(photo)
        result, = await pipe.process_tree(root, tmp_path / "changed")
        assert photo.name in result.markdown
        assert "pdf_mixed_inputs" in {w.code for w in result.warnings}


async def test_pdf_retry_uses_only_current_render(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    path = root / "volume.pdf"
    make_pdf(path, ["one", "two"])
    pipe = _build_pipeline()
    pipe.config.debug = False
    fx.manager = TaskManager(pipe, storage=fx.manager.storage)
    failed = fx.manager.create_task(str(root))
    with patch.object(pipe, "process_many", side_effect=ValueError("after render")):
        await fx.manager.run_task(failed.task_id)
    assert failed.status is TaskStatus.FAILED
    old_pages = sorted(root.glob("*.png"))
    assert len(old_pages) == 2
    make_pdf(path, ["new"])
    retry = await fx.manager.retry_task(failed.task_id)
    assert isinstance(retry, Task)
    await fx.manager.run_task(retry.task_id)
    assert retry.status is TaskStatus.COMPLETED
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        report = await routes.get_task_quality_report(retry.task_id)
        expected = Path(retry.output_dir) / ".quality_report.json"
        assert report == json.loads(expected.read_bytes())
    fx.task = retry
    item = await fx.prepare(store, owner)
    assert old_pages[0].name in retry.results[0].markdown
    assert old_pages[1].name not in retry.results[0].markdown
    asset, = item.units[0].assets
    assert store.objects.read(item.attempt.holder, asset.ref) == path.read_bytes()
    for replaced in (False, True):
        if replaced:
            Image.new("RGB", (42, 32), "red").save(old_pages[1])
        output = tmp_path / str(replaced)
        with patch("docrestore.pipeline.render.pdf._save_pdf_page") as save:
            result, = await pipe.process_tree(root, output)
            save.assert_not_called()
        assert (old_pages[1].name in result.markdown) == replaced
        assert (output / ORIGINAL_FILENAME).exists() != replaced
        assert ("pdf_mixed_inputs" in {w.code for w in result.warnings}) == replaced


@pytest.mark.parametrize("change", ["truncated", "exclude", "mixed"])
async def test_incomplete_pdf_has_no_whole_original(
    tmp_path: Path, store: Store, owner: Principal, change: str,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    path = root / "book.pdf"
    make_pdf(path, ["first", "last"])
    pipe = _build_pipeline()
    fx.task.image_dir = str(root)
    output = fx.sample.result.parent
    await pipe.process_tree(root, output)
    assert (output / ORIGINAL_FILENAME).is_file()
    if change == "truncated":
        pipe.config.pdf.max_pages = 1
    elif change == "exclude":
        pipe.config.ocr.exclude_images = [sorted(root.glob("*.png"))[-1].name]
    else:
        Image.new("RGB", (80, 60)).save(root / "photo.png")
    fx.task.results = await pipe.process_tree(root, output)
    assert not (output / ORIGINAL_FILENAME).exists()
    item = await fx.prepare(store, owner)
    assert "ORIGINAL_MISSING" in item.units[0].missing
    assert all(a.media_type != "application/pdf" for a in item.units[0].assets)


async def test_failed_batch_and_export(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    sample = fx.sample
    fx.task.status = TaskStatus.FAILED
    fx.task.results.insert(0, PipelineResult(
        sample.result.parent / "bad/document.md", "", error="failed", doc_dir="bad",
    ))
    with pytest.raises(LibraryError, match="RESULT_NOT_DELIVERED"):
        await fx.prepare(store, owner)
    with patch.object(fx.manager.pipeline, "process_tree") as process:
        item = await fx.prepare(store, owner, 1)
        process.assert_not_called()
    exported = build_document_json(sample.result, sample.result.parent / "images")
    document = exported["document"]
    assert isinstance(document, dict)
    assert item.quality["warnings"] == exported["warnings"]
    assert item.decision.check == "unknown"
    unit = item.units[0]
    body = store.objects.read(item.attempt.holder, unit.body)
    assert body.decode() == document["markdown"]
    assert unit.missing == ["ORIGINAL_MISSING"]
    assert len(unit.assets) == 1
    photo = store.objects.read(item.attempt.holder, unit.assets[0].ref)
    assert photo == fx.photo.read_bytes()
    pages = unit.evidence["pages"]
    assert isinstance(pages, list)
    assert [p["page"] for p in pages if isinstance(p, dict)] == list(sample.pages)
    assert unit.evidence["precision"] == "candidate"
    assert item.provenance["result_index"] == 1
    assert not any(str(tmp_path) in v for v in item.model_dump_json().splitlines())


@pytest.mark.parametrize("signal", ["task", "warning", "notice", "report"])
async def test_independent_signals(
    tmp_path: Path, store: Store, owner: Principal, signal: str,
) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    code = "pii_entity_check_incomplete"
    if signal == "task":
        fx.task.results[0].warnings = [PipelineWarning(code)]
    elif signal == "warning":
        write_doc_meta(root, DocMeta(warnings=[WarningEntry(code)]))
    elif signal == "report":
        (root / ".quality_report.json").write_bytes(canonical({
            "issues": [{"code": "privacy.entity_check_incomplete"}],
        }))
    else:
        fx.sample.result.write_text(INCOMPLETE_ENTITY_NOTICE + "\n\ntext", "utf-8")
    item = await fx.prepare(store, owner)
    assert item.decision.isolated
    assert not item.units[0].assets
    fx.task.results[0].warnings = []
    write_doc_meta(root, DocMeta())
    (root / ".quality_report.json").unlink(missing_ok=True)
    fx.sample.result.write_text(fx.task.results[0].markdown, "utf-8")
    checked = await fx.prepare(store, owner)
    assert not checked.decision.isolated
    assert item.decision.isolated
    assert checked.provenance["seal"] != item.provenance["seal"]


@pytest.mark.parametrize("reason", ["pending", "wrong", "duplicate", "private"])
async def test_blocked(
    tmp_path: Path, store: Store, owner: Principal, reason: str,
) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    if reason == "pending":
        (root / ".quality_report.json").write_bytes(canonical({
            "issues": [{"code": "ppvl.audit_pending"}],
        }))
    elif reason == "wrong":
        fx.task.results[0].doc_dir = "sibling"
    elif reason == "duplicate":
        fx.task.results.append(fx.task.results[0])
    else:
        assert fx.task.pii is not None
        fx.task.pii.enable = True
        (root / ".ppvl_runs").mkdir()
    with pytest.raises(LibraryError, match="RESULT_NOT_DELIVERED"):
        await fx.prepare(store, owner)
    assert not any(store.objects.usage().values())


async def test_no_neighbor_or_stale_mapping(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    root = fx.sample.result.parent
    neighbor = root / "unused"
    neighbor.mkdir()
    path = neighbor / "a.jpg"
    path.write_bytes(fx.photo.read_bytes())
    name = "attached.png"
    image = root / "images" / name
    Image.new("RGB", (13, 15)).save(image)
    edited = f"![one](images/{name})\n![two](unused/{path.name})\n"
    assert await fx.manager.update_result_markdown(fx.task.task_id, 0, edited) is None
    item = await fx.prepare(store, owner)
    unit = item.units[0]
    assert unit.evidence["pages"] == []
    assert item.quality["redaction_scope"] == "unverified"
    assert [x.ref.role for x in unit.assets] == ["attachment"]
    attached = store.objects.read(item.attempt.holder, unit.assets[0].ref)
    assert attached == image.read_bytes()
    (root / ANCHORED_DOCUMENT_FILENAME).write_text("not aligned", "utf-8")
    changed = await fx.prepare(store, owner)
    assert changed.units[0].evidence["precision"] == "text"


async def test_concurrent_changes(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    entered, resume = Event(), Event()
    old = Delivery.inspect_quality

    def block(delivery: Delivery) -> list[Notice]:
        warnings = old(delivery)
        entered.set()
        assert resume.wait(10)
        return warnings

    with patch.object(Delivery, "inspect_quality", block):
        operation = asyncio.create_task(fx.prepare(store, owner))
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            assert await fx.manager.update_result_markdown(fx.task.task_id, 0, "edit")
            assert await fx.manager.delete_task(fx.task.task_id)
            assert fx.manager.get_task(fx.task.task_id) is fx.task
            write_doc_meta(fx.sample.result.parent, DocMeta())
        finally:
            resume.set()
        with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
            await operation
    assert not any(store.objects.usage().values())
    assert await fx.manager.update_result_markdown(fx.task.task_id, 0, "ok") is None


@pytest.mark.parametrize("preview", [False, True])
async def test_cancelled_pptx_writer_holds_directory(
    tmp_path: Path, store: Store, owner: Principal, preview: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "slides"
    root.mkdir()
    pptx = root / "slides.pptx"
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[0])
    slide.shapes.title.text = "before"
    deck.save(pptx)
    output = fx.task.output_dir
    manager = fx.manager
    old = manager.create_task(str(root), output)
    started, release = Event(), Event()

    def pause(*args: object, **kwargs: object) -> None:
        started.set()
        assert release.wait(8)

    def parse(path: Path, folder: Path, *, safe_stem: str) -> object:
        if not preview:
            pause()
        return pptx_to_markdown(path, folder, safe_stem=safe_stem)

    with (
        patch("docrestore.pipeline.render.pptx_to_markdown", side_effect=parse),
        patch("docrestore.pipeline.render.render_pptx_to_dir",
              side_effect=pause if preview else None),
    ):
        runner = asyncio.create_task(manager.run_task(old.task_id))
        manager.register_running_task(old.task_id, runner)
        cancel = None
        try:
            assert await asyncio.to_thread(started.wait, 5)
            cancel = asyncio.create_task(manager.cancel_task(old.task_id))
            await asyncio.wait({cancel}, timeout=0.1)
            assert runner.cancelling()
            assert not cancel.done()
            with pytest.raises(OutputDirectoryBusyError):
                manager.create_task(str(root), output)
        finally:
            release.set()
            await runner
            if cancel is not None:
                assert await cancel == ""
    assert old.status == TaskStatus.FAILED
    slide.shapes.title.text = "after"
    deck.save(pptx)
    fx.task = manager.create_task(str(root), output)
    with patch("docrestore.pipeline.render.render_pptx_to_dir"):
        await manager.run_task(fx.task.task_id)
    item = await fx.prepare(store, owner)
    body = store.objects.read(item.attempt.holder, item.units[0].body).decode()
    assert slide.shapes.title.text in body
    assert item.units[0].assets[0].ref.sha256 == digest(pptx.read_bytes())


@pytest.mark.parametrize("private_signal", [True, False])
async def test_pptx_does_not_inherit_old_report(
    tmp_path: Path, store: Store, owner: Principal, private_signal: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "slides"
    root.mkdir()
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = root.name
    deck.save(root / "deck.pptx")
    out = fx.sample.result.parent
    code = "pii_entity_check_incomplete" if private_signal else "pdf_pages_missing"
    write_doc_meta(out, DocMeta(warnings=[WarningEntry(code)]))
    issue = ("privacy.entity_check_incomplete" if private_signal
             else "cleaner.repeat_review")
    (out / ".quality_report.json").write_bytes(canonical({"issues": [{"code": issue}]}))
    fx.task = fx.manager.create_task(str(root), str(out))
    preview = PdfRenderResult(
        1, 1, source_pages=1, pages=(("deck_slide_0001.png", digest(b"preview")),),
    )
    with patch("docrestore.pipeline.render.render_pptx_to_dir", return_value=preview):
        await fx.manager.run_task(fx.task.task_id)
    assert fx.task.status == TaskStatus.COMPLETED
    assert not fx.task.results[0].warnings
    item = await fx.prepare(store, owner)
    assert not item.decision.isolated
    assert not item.quality["warnings"]
    assert not item.quality["issues"]
    assert item.units[0].assets


@pytest.mark.parametrize("entry", ["quality", "zip", "stage"])
async def test_pptx_reuse_is_scoped_to_current_publication(
    tmp_path: Path, store: Store, owner: Principal, entry: str,
) -> None:
    fx = fixture_task(tmp_path)
    out = fx.sample.result.parent
    stale = "images/old.png"
    Image.new("RGB", (8, 8)).save(out / stale)
    (out / ".published_images").write_text(stale + "\n", encoding="utf8")
    other = out / "previous"
    other.mkdir()
    (other / ".quality_report.json").write_bytes(canonical({
        "summary": {"total": 1}, "issues": [{"code": "cleaner.repeat_review"}],
    }))
    root = tmp_path / "slides"
    root.mkdir()
    make_rich_pptx(root / "deck.v1.pptx")
    fx.task = fx.manager.create_task(str(root), str(out))
    with patch("docrestore.pipeline.render.render_pptx_to_dir"):
        await fx.manager.run_task(fx.task.task_id)
    assert fx.task.status is TaskStatus.COMPLETED
    task_id = fx.task.task_id
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        if entry == "quality":
            report = await routes.get_task_quality_report(task_id)
            assert report["issues"] == []
        elif entry == "zip":
            reply = await routes.download_task_result(task_id)
            with ZipFile(BytesIO(bytes(reply.body))) as archive:
                images = [n for n in archive.namelist() if n.startswith("images/")]
                actual, = images
                assert actual in fx.task.results[0].markdown
        else:
            item = await fx.prepare(store, owner)
            unit, = item.units
            assert not unit.missing
            photo, = [a for a in unit.assets if a.ref.role == "attachment"]
            assert photo.name in fx.task.results[0].markdown
    assert (out / stale).is_file()


@pytest.mark.parametrize("alias", [False, True])
async def test_ppt_original(
    tmp_path: Path, store: Store, owner: Principal, *, alias: bool,
) -> None:
    fx = fixture_task(tmp_path)
    if alias:
        root = tmp_path / "input"
        root.symlink_to(fx.photo.parent, target_is_directory=True)
        fx.task.image_dir = str(root)
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[0])
    slide.shapes.title.text = fx.sample.query
    original = fx.photo.parent / "synthetic.pptx"
    presentation.save(original)
    out = fx.sample.result.parent
    parsed = pptx_to_markdown(original, out, safe_stem=original.stem)
    fx.task.results[0].markdown = parsed.markdown
    item = await fx.prepare(store, owner)
    assert item.format == "ppt"
    unit = item.units[0]
    body = store.objects.read(item.attempt.holder, unit.body)
    assert body == parsed.output_path.read_bytes()
    assert len(unit.assets) == 1
    data = store.objects.read(item.attempt.holder, unit.assets[0].ref)
    assert data == original.read_bytes()
    record = out / ORIGINAL_FILENAME
    stamp = record.read_bytes()
    record.unlink()
    legacy = await fx.prepare(store, owner)
    assert legacy.units[0].assets == []
    assert "ORIGINAL_MISSING" in legacy.units[0].missing
    record.write_bytes(stamp)
    slide.shapes.title.text = fx.sample.query + "（另一个版本）"
    presentation.save(original)
    assert data != original.read_bytes()
    changed = await fx.prepare(store, owner)
    assert changed.format == item.format
    assert changed.units[0].assets == []
    assert "ORIGINAL_MISSING" in changed.units[0].missing
    assert changed.units[0].body.sha256 == unit.body.sha256
    page = fx.photo.parent / f"{original.stem}_slide_0001.png"
    Image.new("RGB", (11, 5)).save(page)
    original.unlink()
    preview = await fx.prepare(store, owner)
    assert preview.format == item.format
    assert preview.units[0].assets == []
    assert "ORIGINAL_MISSING" in preview.units[0].missing


async def test_photo_page_spans_follow_code_with_literal_marker(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    first, second = fx.sample.pages
    Image.new("RGB", (11, 7)).save(fx.photo.with_name(second))
    top = "~~~md\n<!-- page: example.jpg -->\n\n\n节一"
    bottom = "    节二\n~~~"
    body = f"{top}\n{bottom}\n"
    fx.sample.result.write_text(body, "utf8")
    preview = f"<!-- page: {first} -->\n{top}\n<!-- page: {second} -->\n{bottom}\n"
    fx.sample.result.with_name(ANCHORED_DOCUMENT_FILENAME).write_text(preview, "utf8")
    item = await fx.prepare(store, owner)
    unit, = item.units
    assert [asset.name for asset in unit.assets] == [first, second]
    assert unit.evidence["pages"] == [
        {"page": first, "start": 0, "end": len(top.encode()), "precision": "candidate"},
        {"page": second, "start": len(top.encode()) + 1, "end": len(body.encode()) - 1,
         "precision": "candidate"},
    ]


async def test_blank_page_original_is_separate_from_anchor(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    first, second = fx.sample.pages
    page = fx.photo.with_name(second)
    Image.new("RGB", (11, 7)).save(page)
    anchored = fx.sample.result.parent / ANCHORED_DOCUMENT_FILENAME
    anchored.write_text(
        f"<!-- page: {first} -->\n{fx.sample.query}\n\n<!-- page: {second} -->\n",
        "utf8",
    )
    fx.sample.result.write_text(fx.sample.query + "\n", "utf8")
    item = await fx.prepare(store, owner)
    unit, = item.units
    assert [asset.name for asset in unit.assets] == [first, second]
    pages = unit.evidence["pages"]
    assert isinstance(pages, list)
    assert len(pages) == 1
    page.unlink()
    missing = await fx.prepare(store, owner)
    assert missing.units[0].missing == ["ORIGINAL_MISSING"]


async def test_truncated_jpeg_is_not_an_original(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    fx.photo.write_bytes(fx.photo.read_bytes()[:-40])
    with Image.open(fx.photo) as image, pytest.raises(OSError, match="truncated"):
        image.load()
    unit, = (await fx.prepare(store, owner)).units
    assert not unit.assets
    assert "ORIGINAL_INVALID" in unit.missing
    assert unit.body.sha256 == digest(fx.sample.result.read_bytes())


async def test_original_pixel_limit_precedes_decode(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    limit = 96 * 64 * 4
    assert fx.photo.stat().st_size < limit - 1
    with patch("docrestore.library.document.MAX_OBJECT", limit):
        unit, = (await fx.prepare(store, owner)).units
        assert len(unit.assets) == 1
    with (
        patch("docrestore.library.document.MAX_OBJECT", limit - 1),
        patch.object(Image.Image, "load", side_effect=AssertionError("超限仍解码")),
    ):
        limited, = (await fx.prepare(store, owner)).units
    assert not limited.assets
    assert "ORIGINAL_TOO_LARGE" in limited.missing
    assert limited.body.sha256 == unit.body.sha256


async def test_photos_do_not_accumulate_before_save(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    names = [f"scan{i}.bmp" for i in range(12)]
    for i, name in enumerate(names):
        Image.new("RGB", (128, 128), color=(i, 0, 0)).save(fx.photo.with_name(name))
    anchored = fx.sample.result.parent / ANCHORED_DOCUMENT_FILENAME
    anchored.write_text("".join(f"<!-- page: {n} -->\n{n}\n" for n in names), "utf8")
    fx.sample.result.write_text("\n".join(names) + "\n", "utf8")
    async with current_delivery(store, fx.manager, fx.request()) as delivery:
        assets = delivery.units[0].assets
        assert len(assets) == len(names)
        assert not any(isinstance(a.data, bytes) for a in assets)
    item = await fx.prepare(store, owner)
    assert [a.ref.sha256 for a in item.units[0].assets] == [
        digest(fx.photo.with_name(name).read_bytes()) for name in names
    ]


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("alias", [False, True])
async def test_pdf_version_is_bound_to_the_delivery(
    tmp_path: Path, store: Store, owner: Principal, *, batch: bool, alias: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    original = root / "volume.pdf"
    make_pdf(original, ["first"])
    if batch:
        make_pdf(root / "second.pdf", ["other"])
    if alias:
        root = tmp_path / "input"
        root.symlink_to(original.parent, target_is_directory=True)
    fx.task.image_dir = str(root)
    fx.task.results = await _build_pipeline().process_tree(
        root, fx.sample.result.parent,
    )
    index = next(i for i, r in enumerate(fx.task.results)
                 if r.doc_dir == (original.stem if batch else ""))
    first = await fx.prepare(store, owner, index)
    asset, = first.units[0].assets
    assert store.objects.read(first.attempt.holder, asset.ref) == original.read_bytes()
    sentinel = root / fx.task.results[index].doc_dir / ".render_done.json"
    original_record = sentinel.read_bytes()
    sentinel.write_bytes(canonical({
        **json.loads(original_record), "pdf_sha256": "0" * 64,
    }))
    missing = await fx.prepare(store, owner, index)
    assert missing.units[0].assets == []
    sentinel.write_bytes(original_record)
    make_pdf(original, ["replacement"])
    changed = await fx.prepare(store, owner, index)
    assert changed.units[0].assets == []
    assert "ORIGINAL_MISSING" in changed.units[0].missing
    # 后续执行即使一起更新渲染缓存，也不能使新原件与旧正文绑定。
    await _build_pipeline().process_tree(root, tmp_path / "other-output")
    cached = await fx.prepare(store, owner, index)
    assert cached.units[0].assets == []
    assert cached.units[0].body.sha256 == first.units[0].body.sha256


@pytest.mark.parametrize("suffix", ["_page_001.png", "_slide_001.png"])
async def test_photo_name_is_not_render_evidence(
    tmp_path: Path, store: Store, owner: Principal, suffix: str,
) -> None:
    fx = fixture_task(tmp_path)
    out = fx.sample.result.parent
    new = fx.photo.with_name("scan" + suffix)
    with Image.open(fx.photo) as image:
        image.save(new)
    anchored = out / ANCHORED_DOCUMENT_FILENAME
    anchored.write_text(anchored.read_text().replace(fx.photo.name, new.name))
    publish_geometry_reference(
        output_dir=out, page_filename=new.name,
        original_image_path=new, geometry_image_path=new,
        geometry_sha256=digest(new.read_bytes()), image_size=(96, 64),
        coordinate_space="input",
    )
    item = await fx.prepare(store, owner)
    asset, = item.units[0].assets
    assert store.objects.read(item.attempt.holder, asset.ref) == new.read_bytes()
    Image.new("RGB", (96, 64)).save(new)
    assert not (await fx.prepare(store, owner)).units[0].assets


@pytest.mark.parametrize("derived", [False, True])
@pytest.mark.parametrize("alias", [False, True])
async def test_photo_geometry_digest(
    tmp_path: Path, store: Store, owner: Principal, *, derived: bool, alias: bool,
) -> None:
    fx = fixture_task(tmp_path)
    if alias:
        root = tmp_path / "input"
        root.symlink_to(fx.photo.parent, target_is_directory=True)
        fx.task.image_dir = str(root)
        assert not (await fx.prepare(store, owner)).units[0].assets
    out = fx.sample.result.parent
    geometry = fx.photo
    if derived:
        geometry = out / "processed.png"
        Image.new("RGB", (96, 64)).save(geometry)
    publish_geometry_reference(
        output_dir=out, page_filename=fx.photo.name,
        original_image_path=fx.photo, geometry_image_path=geometry,
        geometry_sha256=digest(geometry.read_bytes()), image_size=(96, 64),
        coordinate_space="derived" if derived else "input",
    )
    first = await fx.prepare(store, owner)
    if alias and derived:
        assert not first.units[0].assets
        assert "ORIGINAL_MISSING" in first.units[0].missing
        return
    asset, = first.units[0].assets
    original = fx.photo.read_bytes()
    assert store.objects.read(first.attempt.holder, asset.ref) == original
    if derived:
        return
    Image.new("RGB", (96, 64), (46, 101, 161)).save(fx.photo)
    assert fx.photo.read_bytes() != original
    changed = await fx.prepare(store, owner)
    assert changed.units[0].body.sha256 == first.units[0].body.sha256
    assert not changed.units[0].assets
    assert changed.units[0].missing == ["ORIGINAL_MISSING"] * 2


@pytest.mark.parametrize("mode", ["valid", "unmanaged", "retarget", "replaced", "lost"])
async def test_server_selected_original(
    tmp_path: Path, store: Store, owner: Principal, mode: str,
) -> None:
    fx = fixture_task(tmp_path)
    if mode == "unmanaged":
        directory = tmp_path / "docrestore_src_other"
        directory.mkdir()
        (directory / fx.photo.name).symlink_to(fx.photo)
    else:
        directory = Path(_stage_files([str(fx.photo)]).image_dir)
    fx.task.image_dir = str(directory)
    if mode == "retarget":
        link = directory / fx.photo.name
        link.unlink()
        other = tmp_path / fx.photo.name
        other.write_bytes(fx.photo.read_bytes())
        link.symlink_to(other)
    if mode == "replaced":
        Image.new("RGB", (17, 19)).save(fx.photo)
    if mode == "lost":
        fx.photo.unlink()
    item = await fx.prepare(store, owner)
    unit, = item.units
    body = store.objects.read(item.attempt.holder, unit.body)
    assert body == fx.sample.result.read_bytes()
    assert str(fx.photo) not in json.dumps(item.model_dump())
    if mode == "valid":
        asset, = unit.assets
        selected = store.objects.read(item.attempt.holder, asset.ref)
        assert selected == fx.photo.read_bytes()
    else:
        assert unit.assets == []
        assert "ORIGINAL_MISSING" in unit.missing


@pytest.mark.parametrize("source", [False, True])
async def test_registration_checked_through_publication(
    tmp_path: Path, store: Store, owner: Principal,
    *, source: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = fx.photo.parent if source else fx.sample.result.parent
    alias = root.with_name("alias")
    alias.symlink_to(root, target_is_directory=True)
    if source:
        fx.task.image_dir = str(alias)
        publish_geometry_reference(
            output_dir=fx.sample.result.parent, page_filename=fx.photo.name,
            original_image_path=fx.photo, geometry_image_path=fx.photo,
            geometry_sha256=digest(fx.photo.read_bytes()), image_size=(96, 64),
            coordinate_space="input",
        )
    else:
        fx.task.output_dir = str(alias)
    other = root.with_name("other")
    other.mkdir()
    save = Delivery.save

    def replace(delivery: Delivery, target: Store, attempt: Attempt) -> Candidate:
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        return save(delivery, target, attempt)

    with patch.object(Delivery, "save", replace):
        with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
            await fx.prepare(store, owner)
    assert not any(store.objects.usage().values())
    if source:
        missing = await fx.prepare(store, owner)
        assert not missing.units[0].assets
        assert "ORIGINAL_MISSING" in missing.units[0].missing
        return
    with pytest.raises(LibraryError, match="RESULT_NOT_DELIVERED"):
        await fx.prepare(store, owner)


async def test_selector_link_change_during_snapshot(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    directory = Path(_stage_files([str(fx.photo)]).image_dir)
    fx.task.image_dir = str(directory)
    link = directory / fx.photo.name
    saved = Delivery.save

    def replace(delivery: Delivery, target: Store, attempt: Attempt) -> Candidate:
        link.unlink()
        link.symlink_to(tmp_path / "unavailable")
        return saved(delivery, target, attempt)

    with (
        patch.object(Delivery, "save", replace),
        pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"),
    ):
        await fx.prepare(store, owner)
    assert not any(store.objects.usage().values())


async def test_older_task_does_not_inherit_reused_output(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    second = fx.manager.create_task(fx.task.image_dir, fx.task.output_dir)
    second.status = TaskStatus.COMPLETED
    second.output_claimed = True
    second.results = list(fx.task.results)
    with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
        await fx.prepare(store, owner)
    fx.task = second
    assert (await fx.prepare(store, owner)).units


async def test_unmarked_prefix_and_private_inputs(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    page = fx.photo.name
    section = fx.sample.query
    prefix = f"{section}\n\n"
    fx.sample.result.write_text(prefix + section + "\n", "utf-8")
    anchored = fx.sample.result.parent / ANCHORED_DOCUMENT_FILENAME
    anchored.write_text(f"{prefix}<!-- page: {page} -->\n{section}\n", "utf-8")
    assert fx.task.pii is not None
    fx.task.pii.enable = True
    item = await fx.prepare(store, owner)
    unit = item.units[0]
    assert unit.evidence["pages"] == [{
        "page": page, "start": len(prefix.encode()), "precision": "candidate",
        "end": len((prefix + section).encode()),
    }]
    assert item.decision.policy.local_only
    assert not unit.assets
    assert unit.missing == ["ORIGINAL_RESTRICTED"]


async def test_json_only_warning_preserved(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    raw = build_document_json(fx.sample.result, fx.sample.result.parent / "images")
    signal = {"code": "pii_entity_check_incomplete", "params": {}}
    raw["warnings"] = [signal]
    with patch("docrestore.library.document.build_document_json", return_value=raw):
        item = await fx.prepare(store, owner)
    assert item.decision.isolated
    warnings = item.quality["warnings"]
    assert isinstance(warnings, list)
    assert signal in warnings


async def test_deleted_successor_does_not_reopen_old_output(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    replacement = fx.manager.create_task(fx.task.image_dir, fx.task.output_dir)
    replacement.status = TaskStatus.COMPLETED
    replacement.output_claimed = True
    new_text = "其他任务的成稿"
    fx.sample.result.write_text(new_text, "utf-8")
    replacement.results = [PipelineResult(fx.sample.result, new_text)]
    with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
        await fx.prepare(store, owner)
    assert await fx.manager.delete_task(replacement.task_id) == ""
    assert fx.sample.result.read_text("utf-8") == new_text
    with pytest.raises(LibraryError, match="SNAPSHOT_CHANGED"):
        await fx.prepare(store, owner)
