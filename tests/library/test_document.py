# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#190 对照真实 JSON、失败批次和原件，验证编辑、删除与状态竞争。"""

from __future__ import annotations

import asyncio
import json
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from PIL import Image
from pptx import Presentation

from docrestore.api import routes
from docrestore.api.errors import ApiBusinessError
from docrestore.api.routes import _stage_files
from docrestore.library.candidate import Attempt, Candidate
from docrestore.library.contracts import LibraryError, Principal, canonical, digest
from docrestore.library.delivery import Delivery, Notice
from docrestore.library.objects import MAX_OBJECT
from docrestore.library.store import Store
from docrestore.models import PipelineResult, PipelineWarning
from docrestore.output.doc_meta_sidecar import (
    INCOMPLETE_ENTITY_NOTICE, DocMeta, WarningEntry, write_doc_meta,
)
from docrestore.output.exporters.json_exporter import build_document_json
from docrestore.output.geometry_reference import publish_geometry_reference
from docrestore.output.original import ORIGINAL_FILENAME
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME
from docrestore.pipeline.render import pptx_to_markdown
from docrestore.pipeline.task_manager import Task, TaskManager, TaskStatus
from tests.pipeline.test_pdf_ingest import _build_pipeline
from tests.support.pdf_fixtures import make_pdf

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
    fx.task = retry
    item = await fx.prepare(store, owner)
    assert old_pages[0].name in retry.results[0].markdown
    assert old_pages[1].name not in retry.results[0].markdown
    asset, = item.units[0].assets
    assert store.objects.read(item.attempt.holder, asset.ref) == path.read_bytes()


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


async def test_ppt_original(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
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
    assert changed.units[0].assets == []
    assert "ORIGINAL_MISSING" in changed.units[0].missing
    assert changed.units[0].body.sha256 == unit.body.sha256
    page = fx.photo.parent / f"{original.stem}_slide_0001.png"
    Image.new("RGB", (11, 5)).save(page)
    original.unlink()
    preview = await fx.prepare(store, owner)
    assert preview.units[0].assets == []
    assert "ORIGINAL_MISSING" in preview.units[0].missing


@pytest.mark.parametrize("batch", [False, True])
async def test_pdf_version_is_bound_to_the_delivery(
    tmp_path: Path, store: Store, owner: Principal, batch: bool,
) -> None:
    fx = fixture_task(tmp_path)
    root = tmp_path / "pdf"
    root.mkdir()
    original = root / "volume.pdf"
    make_pdf(original, ["first"])
    if batch:
        make_pdf(root / "second.pdf", ["other"])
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


@pytest.mark.parametrize("derived", [False, True])
async def test_photo_geometry_digest(
    tmp_path: Path, store: Store, owner: Principal, derived: bool,
) -> None:
    fx = fixture_task(tmp_path)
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
