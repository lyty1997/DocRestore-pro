# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""验证画布前置、真实流水线和落盘核验之间的证据契约。"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal, cast
from unittest.mock import AsyncMock, MagicMock

import cv2
import numpy as np
import pytest
from httpx import AsyncClient

from docrestore.models import LayoutRegion, PageOCR, RefinedResult, TaskProgress
from docrestore.ocr.base import OCREngine
from docrestore.ocr.engine_manager import EngineManager
from docrestore.pipeline import canvas_ocr
from docrestore.pipeline.config import (
    CanvasOCRConfig,
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PipelineConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from docrestore.supervisor.ownership import ProcessIdentity, read_process_identity


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_private_layout_maps_manual_crop_onto_original_pixels(tmp_path: Path) -> None:
    from docrestore.pipeline.private_canvas import _Transform

    pixels = np.random.default_rng(37).integers(0, 255, (100, 150, 3), dtype=np.uint8)
    source, canvas = tmp_path / "original.png", tmp_path / "manual.png"
    assert cv2.imwrite(str(source), pixels)
    left, top = 15, 24
    assert cv2.imwrite(str(canvas), pixels[top:80, left:120])
    transform = _Transform(
        source=source.name, preprocess_image=canvas.name, content_box=None,
        canvas_to_source=((1, 0, left), (0, 1, top), (0, 0, 1)),
    )
    size = transform.verify_source(source, tmp_path)
    assert size == (150, 100)
    assert transform.source_box((1, 2, 11, 12), size) == (
        left + 1, top + 2, left + 11, top + 12,
    )
    transform.canvas_to_source = ((1, 0, left + 1), (0, 1, top), (0, 0, 1))
    with pytest.raises(ValueError, match="像素不一致"):
        transform.verify_source(source, tmp_path)


def _fake_preocr(source: Path, output: Path) -> None:
    """构造与真实画布 worker 相同的清单，故意保留图像和文字分歧。"""
    output.mkdir()
    pages = []
    for original in sorted(source.iterdir()):
        canvas = output / f"{original.stem}_canvas.png"
        candidate = output / f"{original.stem}.png"
        image = cv2.imread(str(original))
        assert image is not None
        assert cv2.imwrite(str(canvas), image)
        assert cv2.imwrite(str(candidate), image[:, 10:110])
        evidence = output / f"{original.stem}.json"
        evidence.write_text(json.dumps({
            "input_sha256": _sha(canvas),
            "layout": [{"bbox": [20, 35, 90, 70], "label": "image", "score": 0.9}],
            "guard_layout": [],
            "lines": [{"bbox": [15, 10, 95, 30], "text": "PP different reading",
                       "score": 0.99}],
        }))
        pages.append({
            "source": str(original), "source_sha256": _sha(original),
            "candidate": candidate.name, "candidate_sha256": _sha(candidate),
            "canvas_size": [120, 80], "preprocess_image": canvas.name,
            "preprocess_image_sha256": _sha(canvas), "layout_evidence": evidence.name,
            "layout_evidence_sha256": _sha(evidence), "content_box": [10, 0, 110, 80],
            "content_box_space": "canvas", "evidence": {},
            "canvas_to_source": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
        })
    (output / "manifest.json").write_text(json.dumps({
        "mode": "canvas-structure", "pages": pages,
    }))


def _outline_run(tmp_path: Path) -> tuple[canvas_ocr.CanvasRun, Path, PageOCR]:
    """创建经裁图的同轮画布、左右控件证据和 OCR 坐标空间。"""
    originals = tmp_path / "originals"
    originals.mkdir()
    image = originals / "page.png"
    assert cv2.imwrite(str(image), np.full((80, 120, 3), 230, dtype=np.uint8))
    preocr = tmp_path / "preocr"
    _fake_preocr(originals, preocr)
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    shutil.copyfile(image, snapshots / image.name)
    manifest_path = preocr / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    item = manifest["pages"][0]
    evidence_path = preocr / item["layout_evidence"]
    lines = [
        {"bbox": [1, 5, 9, 10], "text": "搜索", "score": 0.99},
        {"bbox": [1, 12, 9, 17], "text": "首页", "score": 0.99},
    ]
    outline = []
    for index in range(10):
        box = [80, 20 + index * 5, 100, 24 + index * 5]
        outline.append(box)
        lines.append({
            "bbox": box, "text": "大纲" if index == 0 else f"章节 {index}",
            "score": 0.99,
        })
    evidence = json.loads(evidence_path.read_text())
    evidence["lines"] = lines
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False))
    item["layout_evidence_sha256"] = _sha(evidence_path)
    item["evidence"] = {
        "navigation_boxes": [[1, 5, 9, 10]], "outline_boxes": outline,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    candidate = (preocr / item["candidate"]).resolve()
    run = canvas_ocr.CanvasRun(
        snapshots, preocr, tmp_path / "review",
        {image: candidate}, {image: _sha(image)},
    )
    page = PageOCR(
        image, (100, 80), "", ocr_input_path=candidate,
        coordinate_space="input", geometry_image_path=candidate,
        geometry_sha256=_sha(candidate),
    )
    return run, image, page


def test_canvas_outline_evidence_binds_to_input_and_translates_crop(
    tmp_path: Path,
) -> None:
    run, original, page = _outline_run(tmp_path)
    evidence = canvas_ocr.confirmed_canvas_outline(run, original, page)
    assert len(evidence) == 10
    assert evidence[0].bbox == (70, 20, 90, 24)
    assert evidence[0].text == "大纲"
    original.write_bytes(original.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="来源或识别底图不一致"):
        canvas_ocr.confirmed_canvas_outline(run, original, page)


def test_canvas_outline_rejects_same_hash_manifest_with_wrong_crop_pixels(
    tmp_path: Path,
) -> None:
    run, original, page = _outline_run(tmp_path)
    manifest_path = run.preocr / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    item = manifest["pages"][0]
    canvas = run.preocr / item["preprocess_image"]
    assert cv2.imwrite(str(canvas), np.zeros((80, 120, 3), dtype=np.uint8))
    item["preprocess_image_sha256"] = _sha(canvas)
    evidence_path = run.preocr / item["layout_evidence"]
    evidence = json.loads(evidence_path.read_text())
    evidence["input_sha256"] = _sha(canvas)
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False))
    item["layout_evidence_sha256"] = _sha(evidence_path)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    with pytest.raises(ValueError, match="裁图像素"):
        canvas_ocr.confirmed_canvas_outline(run, original, page)


def test_canvas_outline_does_not_trust_one_control_label(tmp_path: Path) -> None:
    run, original, page = _outline_run(tmp_path)
    manifest_path = run.preocr / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    item = manifest["pages"][0]
    evidence_path = run.preocr / item["layout_evidence"]
    evidence = json.loads(evidence_path.read_text())
    evidence["lines"][1]["text"] = "正文标题"
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False))
    item["layout_evidence_sha256"] = _sha(evidence_path)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    assert canvas_ocr.confirmed_canvas_outline(run, original, page) == []


@pytest.mark.parametrize("listed", [False, True])
def test_canvas_outline_controls_must_share_navigation_column(
    tmp_path: Path, listed: bool,
) -> None:
    """正文其他列的同名短文字不能与导航列拼成界面证据。"""
    run, original, page = _outline_run(tmp_path)
    manifest_path = run.preocr / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    item = manifest["pages"][0]
    evidence_path = run.preocr / item["layout_evidence"]
    evidence = json.loads(evidence_path.read_text())
    evidence["lines"][1]["bbox"] = [35, 12, 43, 17]
    if listed:
        item["evidence"]["navigation_boxes"].append(evidence["lines"][1]["bbox"])
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False))
    item["layout_evidence_sha256"] = _sha(evidence_path)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    assert canvas_ocr.confirmed_canvas_outline(run, original, page) == []


class _Engine:
    def __init__(
        self, *, corrupt: bool = False,
        raw: str = "VL recognized this distinct paragraph.",
    ) -> None:
        self.inputs: list[Path] = []
        self.corrupt = corrupt
        self.raw = raw

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        self.inputs.append(image_path)
        raw = self.raw
        output = output_dir / f"{image_path.stem}_OCR"
        output.mkdir(parents=True, exist_ok=True)
        raw_path = output / "result.mmd"
        raw_path.write_text(raw)
        region = LayoutRegion((5, 10, 85, 30), "text", raw)
        (output / "coordinates.json").write_text(json.dumps({
            "schema_version": 6, "coordinate_space": "input", "image_size": [100, 80],
            "input_sha256": "0" * 64 if self.corrupt else _sha(image_path),
            "result_sha256": _sha(raw_path), "fingerprint": "synthetic",
            "coordinates": [{"bbox": list(region.bbox), "label": region.label,
                             "text": region.content}],
        }))
        return PageOCR(
            image_path=image_path, image_size=(100, 80), raw_text=raw,
            output_dir=output, layout_regions=[region], coordinate_space="input",
            geometry_image_path=image_path, geometry_sha256=_sha(image_path),
        )


@pytest.mark.parametrize(
    ("private", "partial"), [(False, False), (True, False), (False, True)],
)
async def test_canvas_evidence_and_numbered_order_reach_published_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, private: bool, partial: bool,
) -> None:
    """真实文档编排使用画布坐标，交付顺序及侧栏清理告警。"""
    source = tmp_path / "source"
    source.mkdir()
    assert cv2.imwrite(
        str(source / "page.png"), np.full((80, 120, 3), 230, dtype=np.uint8),
    )
    real_command = canvas_ocr._command

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        if Path(args[1]).name != "preprocess.py":
            await real_command(args, log, seconds)
            return
        preocr = Path(args[3])
        _fake_preocr(Path(args[2]), preocr)
        manifest_path = preocr / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        item = manifest["pages"][0]
        evidence_path = preocr / item["layout_evidence"]
        evidence = json.loads(evidence_path.read_text())
        evidence["lines"] = [
            {"bbox": [1, 5, 9, 10], "text": "搜索", "score": 0.99},
            {"bbox": [1, 12, 9, 17], "text": "首页", "score": 0.99},
        ]
        outline = []
        for index in range(10):
            box = [80, 20 + index * 5, 100, 24 + index * 5]
            outline.append(box)
            evidence["lines"].append({
                "bbox": box, "text": "大纲" if index == 0 else f"章节 {index}",
                "score": 0.99,
            })
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False))
        item["layout_evidence_sha256"] = _sha(evidence_path)
        item["evidence"] = {
            "navigation_boxes": [[1, 5, 9, 10]], "outline_boxes": outline,
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))

    class OrderOutlineEngine(_Engine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            page = await super().ocr(image_path, output_dir)
            labels = (
                "大纲 □□\n" + "\n".join(f"章节 {i}" for i in range(1, 10))
                + "\n测量值 123"
            )
            page.layout_regions = [
                LayoutRegion((5, 50, 60, 60), "text", "3. 项目三"),
                LayoutRegion((5, 35, 60, 45), "text", "2. 项目二"),
                LayoutRegion((72, 15, 94, 75), "algorithm", labels),
            ]
            page.raw_text = "\n\n".join(
                region.content for region in page.layout_regions
            )
            if partial:
                page.raw_text = "1" + page.raw_text.replace("项目二", "项目二附注")
            assert page.output_dir is not None
            raw_path = page.output_dir / "result.mmd"
            raw_path.write_text(page.raw_text)
            coordinates_path = page.output_dir / "coordinates.json"
            coordinates = json.loads(coordinates_path.read_text())
            coordinates["result_sha256"] = _sha(raw_path)
            coordinates["coordinates"] = [
                {"bbox": list(region.bbox), "label": region.label,
                 "text": region.content}
                for region in page.layout_regions
            ]
            coordinates_path.write_text(json.dumps(coordinates, ensure_ascii=False))
            return page

    monkeypatch.setattr(canvas_ocr, "_command", command)
    config = PipelineConfig(
        ocr=OCRConfig(paddle_python=sys.executable, paddle_pipeline="vl"),
        llm=LLMConfig(model="", enable_refine=False, enable_final_refine=False,
                      enable_gap_fill=False),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, OrderOutlineEngine()))
    output = tmp_path / "output"
    result = await pipeline.process_many(source, output)
    text = result.output_path.read_text()
    if partial:
        assert text.index("13. 项目三") < text.index("2. 项目二附注")
    else:
        assert text.index("2. 项目二") < text.index("3. 项目三")
    assert "章节 1" not in text
    assert "测量值 123" in text
    report = json.loads((output / ".quality_report.json").read_text())
    codes = {issue["code"] for issue in report["issues"]}
    order, = [i for i in report["issues"] if i["code"] == "cleaner.numbered_order"]
    assert order["metadata"]["corrected"] == int(not partial)
    assert order["metadata"]["unresolved"] == int(partial)
    assert order["severity"] == ("warn" if partial else "info")
    assert "cleaner.sidebar_navigation" in codes
    issue, = [i for i in report["issues"]
              if i["code"] == "cleaner.sidebar_navigation_review"]
    assert issue["severity"] == "warn"
    assert issue["metadata"]["unverified_lines"] == 1


@pytest.fixture
def input_dir(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    image = np.full((80, 120, 3), 230, dtype=np.uint8)
    external = tmp_path / "external.png"
    assert cv2.imwrite(str(external), image)
    (source / "one.png").symlink_to(external)
    assert cv2.imwrite(str(source / "exclude.png"), image)
    return source


def _config() -> PipelineConfig:
    return PipelineConfig(
        ocr=OCRConfig(paddle_python=sys.executable, exclude_images=["exclude.png"]),
        llm=LLMConfig(model="", enable_refine=False, enable_final_refine=False,
                      enable_gap_fill=False),
    )


def test_old_canvas_disable_is_rejected() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="enable"):
        PipelineConfig.model_validate({"canvas_ocr": {"enable": False}})
    config = PipelineConfig.model_validate({"canvas_ocr": {"enable": True}})
    assert config.canvas_ocr.enable


async def test_http_create_retry_resume_publish_current_canvas_report(
    api_client: AsyncClient, tmp_path: Path, input_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """普通 HTTP 请求从创建至交付，同一失败父任务既可重试也可原地续跑。"""
    from docrestore.api.routes import _get_manager
    from docrestore.pipeline.task_manager import Task, TaskStatus
    from docrestore.storage.base import StorageArea
    from docrestore.storage.local import LocalFileSystemStorage

    manager = _get_manager()
    source_page = input_dir / "revision..2.png"
    (input_dir / "one.png").rename(source_page)
    output = tmp_path / "outputs"
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.UPLOADS: tmp_path / "uploads", StorageArea.OUTPUTS: output,
    }))
    monkeypatch.setattr(manager.pipeline.config, "ocr", _config().ocr)
    fake_vl = _Engine()
    engine = MagicMock()
    engine.ocr = fake_vl.ocr
    engine.shutdown = AsyncMock()
    manager.pipeline.set_ocr_engine(engine)
    original_command = canvas_ocr._command

    async def command(
        args: list[str], log: Path, limit: int, **_kwargs: object,
    ) -> None:
        if Path(args[1]).name == "preprocess.py":
            _fake_preocr(Path(args[2]), Path(args[3]))
        else:
            await original_command(args, log, limit)

    monkeypatch.setattr(canvas_ocr, "_command", command)
    previous = Task("old", TaskStatus.FAILED, str(input_dir), str(output / "previous"))
    manager._tasks[previous.task_id] = previous
    for action in ("create", "retry", "resume"):
        if action == "create":
            response = await api_client.post("/api/v1/tasks", json={
                "image_dir": str(input_dir),
            })
        else:
            response = await api_client.post(f"/api/v1/tasks/old/{action}")
        assert response.status_code == 200
        task_id = response.json()["task_id"]
        await asyncio.wait_for(manager._running_tasks[task_id], 20)
        task_url = f"/api/v1/tasks/{task_id}"
        state = await api_client.get(task_url)
        assert state.json()["status"] == "completed"
        result = await api_client.get(f"{task_url}/result")
        assert result.status_code == 200
        path = Path(result.json()["output_path"])
        assert path.read_text().strip() == fake_vl.raw
        assert (path.parent == Path(previous.output_dir)) == (action == "resume")
        quality = await api_client.get(f"{task_url}/quality")
        assert quality.status_code == 200
        issue, = [i for i in quality.json()["issues"] if i["code"] == "ppvl.audit"]
        report_md = path.parent / issue["metadata"]["report_path"]
        assert report_md.is_file()
        report = json.loads(report_md.with_name("核验报告.json").read_text())
        page, = report["pages"]
        assert page["source_sha256"] == _sha(source_page)
        image = await api_client.get(
            f"{task_url}/processed-image", params={"name": source_page.name},
        )
        assert image.status_code == 200
        assert hashlib.sha256(image.content).hexdigest() == page["vl_input_sha256"]
        invalid = await api_client.get(
            f"{task_url}/processed-image", params={"name": "../" + source_page.name},
        )
        assert invalid.status_code == 400
    assert len(fake_vl.inputs) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["complete", "corrupt", "transform", "cancel"])
async def test_private_photos_publish_only_verified_delivery(
    input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    from docrestore.output.geometry_reference import load_geometry_reference
    from docrestore.output.layout_sidecar import load_doc_layout

    real_command = canvas_ocr._command
    workspaces: list[Path] = []
    output = tmp_path / "delivery"
    reference = "contact@example.test"
    raw = f"Contact {reference} for further information."

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        if Path(args[1]).name == "preprocess.py":
            work = log.parents[2]
            assert not work.is_relative_to(output)
            assert work.stat().st_mode & 0o777 == 0o700
            workspaces.append(work)
            preocr = Path(args[3])
            _fake_preocr(Path(args[2]), preocr)
            if outcome == "transform":
                manifest = preocr / "manifest.json"
                saved = json.loads(manifest.read_text())
                saved["pages"][0]["canvas_to_source"][0][2] = 12
                manifest.write_text(json.dumps(saved))
        else:
            assert (workspaces[0] / "one_OCR/result.mmd").read_text() == raw
            assert reference not in (workspaces[0] / "document.md").read_text()
            assert not (output / "document.md").exists()
            if outcome == "cancel":
                raise asyncio.CancelledError()
            await real_command(args, log, seconds)

    monkeypatch.setattr(canvas_ocr, "_command", command)
    config = _config()
    config.pii = PIIConfig(enable=True, ner_backend="none")
    engine = _Engine(raw=raw, corrupt=outcome == "corrupt")
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, engine))
    if outcome == "complete":
        result = await pipeline.process_many(input_dir, output)
        assert result.output_path == output / "document.md"
        assert config.pii.email_placeholder in result.output_path.read_text()
        layout = load_doc_layout(output)
        assert layout
        assert layout.pages[0].blocks[0].bbox == (15, 10, 95, 30)
        geometry = load_geometry_reference(
            output, "one.png", original_image_path=input_dir / "one.png",
        )
        assert geometry.reference
        assert geometry.reference.source_kind == "original"
        assert geometry.reference.image_size == (120, 80)
    else:
        failures = {"cancel": asyncio.CancelledError, "transform": ValueError,
                    "corrupt": RuntimeError}
        failure = failures[outcome]
        with pytest.raises(failure):
            await pipeline.process_many(input_dir, output)
        assert not (output / "document.md").exists()
    assert len(workspaces) == 1
    assert not workspaces[0].exists()
    assert not (output / ".ppvl_runs").exists()
    assert not list(output.rglob("result.mmd"))
    assert not list(output.rglob("*.png"))
    files = [p for p in output.rglob("*") if p.is_file()]
    assert all(reference.encode() not in p.read_bytes() for p in files)
    quality = json.loads((output / ".quality_report.json").read_text())
    issue, = [item for item in quality["issues"]
              if item["code"].startswith("ppvl.audit")]
    expected = "ppvl.audit" if outcome == "complete" else "ppvl.audit_pending"
    assert issue["code"] == expected
    assert "report_path" not in issue["metadata"]
    if outcome == "corrupt":
        assert issue["metadata"]["stage"] == "audit"
        assert issue["metadata"]["reason"] == "audit_failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("refine", [False, True])
async def test_pipeline_preprocesses_selected_page_and_publishes_review(
    input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refine: bool,
) -> None:
    real_command = canvas_ocr._command

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        if Path(args[1]).name == "preprocess.py":
            _fake_preocr(Path(args[2]), Path(args[3]))
            watch = _kwargs["progress"]
            assert isinstance(watch, canvas_ocr._ProgressWatch)
            assert watch.path == Path(args[args.index("--progress-file") + 1])
            assert watch.on_progress is not None
            watch.on_progress(1, watch.total)
        else:
            await real_command(args, log, seconds)

    monkeypatch.setattr(canvas_ocr, "_command", command)
    engine = _Engine()
    config = _config()
    if refine:
        config.llm = LLMConfig(model="local-test", enable_cache=False)
    pipeline = Pipeline(config)
    refiner = MagicMock()
    refiner.refine = AsyncMock(side_effect=lambda text, ctx: RefinedResult(text))
    refiner.final_refine = AsyncMock(
        side_effect=lambda text, **kwargs: RefinedResult(text + "\n\n*校订完成*"),
    )
    pipeline.set_refiner(refiner)
    pipeline.set_ocr_engine(cast(OCREngine, engine))
    output = tmp_path / "output"
    events: list[TaskProgress] = []
    result = await asyncio.wait_for(
        pipeline.process_many(input_dir, output, on_progress=events.append), 20,
    )

    preprocess = [event for event in events if event.stage == "preprocess"]
    assert [(event.current, event.total) for event in preprocess] == [(0, 1), (1, 1)]
    assert preprocess[-1].message_key == "progress.canvasPreprocess"
    assert len(engine.inputs) == 1
    assert engine.inputs[0].is_relative_to(output.resolve() / ".ppvl_runs")
    assert any(w.code == "ppvl_review_required" for w in result.warnings)
    recognized = (output / "one_OCR/result.mmd").read_text().strip()
    assert recognized
    assert recognized in result.markdown
    if refine:
        refiner.refine.assert_awaited()
        refiner.final_refine.assert_awaited()
        assert "*校订完成*" in result.output_path.read_text()
    else:
        refiner.refine.assert_not_awaited()
    quality = json.loads((output / ".quality_report.json").read_text())
    report_issue, = [item for item in quality["issues"] if item["code"] == "ppvl.audit"]
    report_path = output / report_issue["metadata"]["report_path"]
    assert report_path.is_file()
    report = json.loads((report_path.parent / "核验报告.json").read_text())
    assert [page["page"] for page in report["pages"]] == ["one.png"]
    assert report["status"] == "review_required"
    assert report["summary"]["remaining_review_issues"] >= 2
    assert (input_dir / "one.png").is_symlink()
    assert report["pages"][0]["source_sha256"] == _sha(input_dir / "one.png")
    assert report["pages"][0]["vl_input_sha256"] == _sha(engine.inputs[0])

    await asyncio.wait_for(pipeline.process_many(input_dir, output), 20)
    assert len(list((output / ".ppvl_runs").iterdir())) == 2
    assert report_path.is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_table_correction_survives_merge_and_is_reaudited(
    enabled: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docrestore.output.renderer import strip_page_markers
    from tests.processing.test_ppvl_correction import _fixture

    evidence, regions, raw = _fixture()
    source = tmp_path / "source"
    source.mkdir()
    image = np.full((380, 1000, 3), 230, dtype=np.uint8)
    assert cv2.imwrite(str(source / "page.png"), image)
    real_command = canvas_ocr._command

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        if Path(args[1]).name != "preprocess.py":
            await real_command(args, log, seconds)
            return
        snapshot, out = Path(args[2]), Path(args[3])
        out.mkdir()
        canvas = out / "canvas.png"
        candidate = out / "page.png"
        assert cv2.imwrite(str(canvas), image)
        assert cv2.imwrite(str(candidate), image)
        pp = out / "evidence.json"
        bound_evidence = evidence.model_copy(update={"input_sha256": _sha(canvas)})
        pp.write_text(bound_evidence.model_dump_json())
        (out / "manifest.json").write_text(json.dumps({
            "mode": "canvas-structure", "pages": [{
                "source": str(snapshot / "page.png"),
                "source_sha256": _sha(snapshot / "page.png"),
                "candidate": candidate.name, "candidate_sha256": _sha(candidate),
                "canvas_size": [1000, 380], "preprocess_image": canvas.name,
                "preprocess_image_sha256": _sha(canvas), "layout_evidence": pp.name,
                "layout_evidence_sha256": _sha(pp), "content_box": None,
                "content_box_space": "canvas", "evidence": {},
            }],
        }))

    class TableEngine:
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            out = output_dir / f"{image_path.stem}_OCR"
            out.mkdir(parents=True, exist_ok=True)
            raw_path = out / "result.mmd"
            raw_path.write_text(raw)
            (out / "coordinates.json").write_text(json.dumps({
                "schema_version": 6, "coordinate_space": "input",
                "image_size": [1000, 380],
                "input_sha256": _sha(image_path), "result_sha256": _sha(raw_path),
                "fingerprint": "synthetic",
                "coordinates": [{"bbox": list(regions[0].bbox),
                                 "label": "table", "text": raw}],
            }))
            return PageOCR(
                image_path=image_path, image_size=(1000, 380), raw_text=raw,
                output_dir=out, layout_regions=list(regions), coordinate_space="input",
                geometry_image_path=image_path, geometry_sha256=_sha(image_path),
            )

    monkeypatch.setattr(canvas_ocr, "_command", command)
    config = _config()
    config.ocr.exclude_images = []
    config.canvas_ocr.auto_correct = enabled
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, TableEngine()))
    output = tmp_path / "result"
    result = await asyncio.wait_for(pipeline.process_many(source, output), 30)
    final = (output / "document.md").read_text()
    anchored = (output / ".document.anchored.md").read_text()
    assert strip_page_markers(anchored) == final
    assert result.markdown == anchored
    assert (output / "page_OCR/result.mmd").read_text() == raw
    quality = json.loads((output / ".quality_report.json").read_text())
    audit, = [issue for issue in quality["issues"] if issue["code"] == "ppvl.audit"]
    report_path = output / audit["metadata"]["report_path"]
    report = json.loads((report_path.parent / "核验报告.json").read_text())
    if enabled:
        assert "<td>ALPHA<br>BETA<br>GAMMA</td>" in final
        assert report["summary"]["retained_corrections"] == 1
        assert report["pages"][0]["corrections"][0]["status"] == "retained_in_final"
        assert any(issue["code"] == "table_column_disagreement"
                   and issue["state"] == "auto_resolved"
                   for issue in report["pages"][0]["issues"])
        layout = (output / ".layout.json").read_text()
        assert "<td>ALPHA<br>BETA<br>GAMMA</td>" in layout
        records = list((report_path.parent.parent / "corrections").glob("*.json"))
        assert len(records) == 1
    else:
        assert raw in final
        assert report["summary"]["retained_corrections"] == 0
        assert not (report_path.parent.parent / "corrections").exists()


@pytest.mark.asyncio
async def test_failed_geometry_fails_pipeline_and_keeps_failed_report(
    input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_command = canvas_ocr._command

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        if Path(args[1]).name == "preprocess.py":
            _fake_preocr(Path(args[2]), Path(args[3]))
        else:
            await real_command(args, log, seconds)

    monkeypatch.setattr(canvas_ocr, "_command", command)
    pipeline = Pipeline(_config())
    pipeline.set_ocr_engine(cast(OCREngine, _Engine(corrupt=True)))
    output = tmp_path / "output"
    output.mkdir()
    (output / ".quality_report.json").write_text('{"stale": "success"}')
    with pytest.raises(RuntimeError, match="子进程失败"):
        await pipeline.process_many(input_dir, output)
    report_path, = output.glob(".ppvl_runs/*/review/核验报告.json")
    assert json.loads(report_path.read_text())["status"] == "failed"
    quality = json.loads((output / ".quality_report.json").read_text())
    assert [issue["code"] for issue in quality["issues"]] == ["ppvl.audit_pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["unwarp", "filter"])
async def test_incompatible_modes_fail_before_preprocessing(
    change: str, input_dir: Path, tmp_path: Path,
) -> None:
    config = _config()
    if change == "unwarp":
        config.ocr.paddle_use_doc_unwarping = True
    else:
        config.ocr.enable_column_filter = True
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, _Engine()))
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="画布 OCR"):
        await pipeline.process_many(input_dir, output)
    assert not (output / ".ppvl_runs").exists()


@pytest.mark.parametrize(("model", "pipeline_kind"), [
    ("paddle-ocr/ppocr-v4", "basic"),
    ("paddle-ocr/ppocr-v4", "structure"),
    ("deepseek/ocr-2", "vl"),
])
@pytest.mark.parametrize("private", [False, True])
async def test_explicit_alternative_uses_canvas_and_reports_unverified(
    input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    model: str, pipeline_kind: Literal["basic", "vl", "structure"], private: bool,
) -> None:
    from docrestore.pipeline.quality_report import document_delivery_ready

    async def command(
        args: list[str], log: Path, seconds: int, **kwargs: object,
    ) -> None:
        assert Path(args[1]).name == "preprocess.py"
        _fake_preocr(Path(args[2]), Path(args[3]))

    monkeypatch.setattr(canvas_ocr, "_command", command)
    audit = AsyncMock()
    monkeypatch.setattr(canvas_ocr, "audit_canvas", audit)
    config = _config()
    config.ocr.model = model
    config.ocr.paddle_pipeline = pipeline_kind
    config.pii = PIIConfig(enable=private, ner_backend="none")
    engine = _Engine()
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, engine))
    output = tmp_path / "output"
    result = await asyncio.wait_for(pipeline.process_many(input_dir, output), 20)
    assert engine.inputs
    assert engine.inputs[0].name == "one.png"
    assert engine.raw.split(" ", 1)[1] in result.markdown
    assert [warning.code for warning in result.warnings] == ["ppvl_audit_unavailable"]
    quality = json.loads((output / ".quality_report.json").read_text())
    codes = {item["code"] for item in quality["issues"]}
    assert "ppvl.audit_unavailable" in codes
    assert "ppvl.audit" not in codes
    assert document_delivery_ready(output, private=private, registered=True)
    assert not document_delivery_ready(output, private=private, registered=False)
    audit.assert_not_awaited()


@pytest.mark.parametrize("model", ["paddle-ocr/ppocr-v4", "deepseek/ocr-2"])
async def test_alternative_reports_repeated_code_without_modifying_it(
    input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str,
) -> None:
    async def command(
        args: list[str], log: Path, seconds: int, **kwargs: object,
    ) -> None:
        _fake_preocr(Path(args[2]), Path(args[3]))

    monkeypatch.setattr(canvas_ocr, "_command", command)
    config = _config()
    config.ocr.model = model
    config.ocr.paddle_pipeline = "basic"
    repeated = "%08x, " * 60
    engine = _Engine(raw=f'```c\nprintf("{repeated}");\n```')
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, engine))
    output = tmp_path / "output"
    result = await asyncio.wait_for(pipeline.process_many(input_dir, output), 20)
    assert repeated in result.markdown
    report = json.loads((output / ".quality_report.json").read_text())
    assert any(issue["code"] == "cleaner.repeat_review" for issue in report["issues"])


@pytest.mark.asyncio
async def test_pii_rejects_previous_raw_evidence_without_deleting_it(
    input_dir: Path, tmp_path: Path,
) -> None:
    config = _config()
    config.pii = PIIConfig(enable=True)
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, _Engine()))
    output = tmp_path / "output"
    evidence = output / ".ppvl_runs/example/raw.txt"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("raw source evidence")
    debug = output / "debug/reassembled.md"
    debug.parent.mkdir()
    debug.write_text("existing debug evidence")
    with pytest.raises(ValueError, match="不能复用"):
        await pipeline.process_many(input_dir, output)
    assert evidence.read_text() == "raw source evidence"
    assert debug.read_text() == "existing debug evidence"


@pytest.mark.asyncio
async def test_source_change_prevents_successful_audit(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    source.write_bytes(b"first")
    run = canvas_ocr.CanvasRun(tmp_path, tmp_path, tmp_path, {}, {source: _sha(source)})
    source.write_bytes(b"second")
    with pytest.raises(ValueError, match="来源图片发生变化"):
        await canvas_ocr.audit_canvas(run, tmp_path, CanvasOCRConfig())


@pytest.mark.parametrize("tamper", ["evidence_input", "candidate_pixels"])
def test_alternative_rejects_misbound_pp_evidence_and_crop(
    tmp_path: Path, tamper: str,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    image = source / "one.png"
    assert cv2.imwrite(str(image), np.full((80, 120, 3), 230, np.uint8))
    preocr = tmp_path / "preocr"
    _fake_preocr(source, preocr)
    hashes = {image: _sha(image)}
    inputs = canvas_ocr._inputs([image], hashes, preocr)
    run = canvas_ocr.CanvasRun(source, preocr, tmp_path / "review", inputs, hashes)
    manifest_path = preocr / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    page = manifest["pages"][0]
    if tamper == "evidence_input":
        evidence = preocr / page["layout_evidence"]
        data = json.loads(evidence.read_text())
        data["input_sha256"] = "0" * 64
        evidence.write_text(json.dumps(data))
        page["layout_evidence_sha256"] = _sha(evidence)
    else:
        candidate = inputs[image]
        assert cv2.imwrite(str(candidate), np.full((80, 100, 3), 100, np.uint8))
        page["candidate_sha256"] = _sha(candidate)
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="不一致"):
        canvas_ocr.verify_canvas_inputs(run)


@pytest.mark.asyncio
async def test_parallel_documents_limit_preprocessing_workers(
    input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    second = tmp_path / "second"
    second.mkdir()
    shutil.copyfile(input_dir / "one.png", second / "two.png")
    real_command = canvas_ocr._command
    active = 0
    maximum = 0

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        nonlocal active, maximum
        if Path(args[1]).name == "preprocess.py":
            active += 1
            maximum = max(maximum, active)
            try:
                await asyncio.sleep(0.05)
                _fake_preocr(Path(args[2]), Path(args[3]))
            finally:
                active -= 1
        else:
            await real_command(args, log, seconds)

    monkeypatch.setattr(canvas_ocr, "_command", command)
    pipeline = Pipeline(_config())
    pipeline.set_ocr_engine(cast(OCREngine, _Engine()))
    results = await asyncio.wait_for(asyncio.gather(
        pipeline.process_many(input_dir, tmp_path / "out1"),
        pipeline.process_many(second, tmp_path / "out2"),
    ), 20)
    assert maximum == 1
    assert all(
        any(w.code == "ppvl_review_required" for w in result.warnings)
        for result in results
    )


@pytest.mark.asyncio
async def test_gpu_preprocess_keeps_resident_engine_under_the_shared_lock(
    input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = CanvasOCRConfig(enable=True, device="gpu:0")
    lock = asyncio.Lock()
    manager = EngineManager(OCRConfig(), lock)
    monkeypatch.setattr(EngineManager, "is_ready", property(lambda _: True))

    with pytest.raises(ValueError, match="共享 GPU 锁"):
        await canvas_ocr.prepare_canvas(
            [input_dir / "one.png"], tmp_path, config,
            OCRConfig(paddle_python=sys.executable), asyncio.Lock(), manager,
        )

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        assert lock.locked()
        _fake_preocr(Path(args[2]), Path(args[3]))

    monkeypatch.setattr(canvas_ocr, "_command", command)
    run = await canvas_ocr.prepare_canvas(
        [input_dir / "one.png"], tmp_path, config,
        OCRConfig(paddle_python=sys.executable), lock, manager,
    )
    assert run.inputs[input_dir / "one.png"].is_file()
    assert not lock.locked()


def test_candidate_rejects_outside_or_changed_file(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    image = source / "page.png"
    assert cv2.imwrite(str(image), np.full((80, 120, 3), 230, dtype=np.uint8))
    output = tmp_path / "pp"
    _fake_preocr(source, output)
    hashes = {image: _sha(image)}
    (output / "page.png").write_bytes(b"changed")
    with pytest.raises(ValueError, match="哈希"):
        canvas_ocr._inputs([image], hashes, output)
    shutil.rmtree(output)
    _fake_preocr(source, output)
    manifest = json.loads((output / "manifest.json").read_text())
    manifest["pages"][0]["candidate"] = "../source/page.png"
    (output / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="路径非法"):
        canvas_ocr._inputs([image], hashes, output)


def test_preprocessing_rejects_unsupported_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(ValueError, match="只支持 Linux"):
        canvas_ocr.validate_canvas_request(OCRConfig())


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="按 POSIX 进程组验证取消")
@pytest.mark.parametrize("watch_progress", [False, True])
async def test_cancel_worker_reaps_subprocess(
    tmp_path: Path, watch_progress: bool,
) -> None:
    marker = tmp_path / "pid"
    command = [
        sys.executable, "-c",
        "import os, signal, sys, time\n"
        "from pathlib import Path\n"
        "def stop(*args):\n"
        "    time.sleep(0.2)\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGINT, stop)\n"
        "Path(os.environ['CANVAS_TEST_PID']).write_text(str(os.getpid()))\n"
        "time.sleep(120)\n",
    ]
    old = os.environ.get("CANVAS_TEST_PID")
    os.environ["CANVAS_TEST_PID"] = str(marker)
    progress = (
        canvas_ocr._ProgressWatch(tmp_path / "progress.json", 1, None)
        if watch_progress else None
    )
    task = asyncio.create_task(canvas_ocr._command(
        command, tmp_path / "worker.log", 120, progress=progress,
    ))
    try:
        async with asyncio.timeout(10):
            while not marker.exists():  # noqa: ASYNC110 — 等待子进程写入文件。
                await asyncio.sleep(0.05)
        process_id = int(marker.read_text())
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(ProcessLookupError):
            os.kill(process_id, 0)
    finally:
        if old is None:
            os.environ.pop("CANVAS_TEST_PID", None)
        else:
            os.environ["CANVAS_TEST_PID"] = old
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


async def test_canvas_progress_extends_idle_timeout_and_reports_pages(
    tmp_path: Path,
) -> None:
    """总用时超过空闲时限的多页任务，只要逐页推进就可继续。"""
    progress_file = tmp_path / "progress.json"
    updates: list[tuple[int, int]] = []
    command = [
        sys.executable, "-c",
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "p = Path(sys.argv[1])\n"
        "for current in range(1, 4):\n"
        "    pending = p.with_suffix('.tmp')\n"
        "    pending.write_text(json.dumps({'completed': current, 'total': 3}))\n"
        "    pending.replace(p)\n"
        "    if current < 3: time.sleep(1.6)\n",
        str(progress_file),
    ]
    watch = canvas_ocr._ProgressWatch(
        progress_file, 3, lambda n, total: updates.append((n, total)),
    )
    start = time.monotonic()
    await canvas_ocr._command(command, tmp_path / "worker.log", 3, progress=watch)
    assert time.monotonic() - start > 3
    assert updates == [(1, 3), (2, 3), (3, 3)]


async def test_canvas_progress_stops_stalled_worker(tmp_path: Path) -> None:
    watch = canvas_ocr._ProgressWatch(tmp_path / "progress.json", 2, None)
    command = [sys.executable, "-c", "import time; time.sleep(30)"]
    with pytest.raises(TimeoutError, match="没有完成新页面"):
        await canvas_ocr._command(command, tmp_path / "worker.log", 0.8, progress=watch)


async def test_canvas_progress_rejects_wrong_page_count(tmp_path: Path) -> None:
    progress_file = tmp_path / "progress.json"
    command = [
        sys.executable, "-c",
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text(json.dumps({'completed': 2, 'total': 4}))\n"
        "time.sleep(30)\n",
        str(progress_file),
    ]
    watch = canvas_ocr._ProgressWatch(progress_file, 3, None)
    with pytest.raises(ValueError, match="页数进度无效"):
        await canvas_ocr._command(command, tmp_path / "worker.log", 5, progress=watch)


async def test_canvas_progress_from_subprocess_reaches_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实前置入口把隔离 worker 的逐页信号转发给调用方。"""
    monkeypatch.delenv("DOCRESTORE_RUNTIME_PREFIX", raising=False)
    source = tmp_path / "source"
    source.mkdir()
    images = []
    for index in range(2):
        image = source / f"page{index}.png"
        assert cv2.imwrite(str(image), np.full((80, 120, 3), 230, dtype=np.uint8))
        images.append(image)
    worker = tmp_path / "paddle-python"
    worker.write_text(
        f"#!{sys.executable}\n"
        "import hashlib, json, sys, time\n"
        "from pathlib import Path\n"
        "images = sorted(Path(sys.argv[2]).glob('*.png'))\n"
        "output = Path(sys.argv[3])\n"
        "progress = Path(sys.argv[sys.argv.index('--progress-file') + 1])\n"
        "for index, image in enumerate(images, 1):\n"
        "    (output / (image.stem + '.json')).write_text(json.dumps({\n"
        "        'input_sha256': hashlib.sha256(image.read_bytes()).hexdigest(),\n"
        "        'layout': [], 'guard_layout': [], 'lines': []}))\n"
        "    pending = progress.with_name(progress.name + '.tmp')\n"
        "    pending.write_text(json.dumps("
        "{'completed': index, 'total': len(images)}))\n"
        "    pending.replace(progress)\n"
        "    time.sleep(0.8)\n"
        "(output / 'runtime').mkdir()\n"
        "(output / 'runtime/metadata.json').write_text(json.dumps({\n"
        "    'python': 'synthetic', 'opencv': 'synthetic', 'device': 'cpu',\n"
        "    'distributions': {}, 'model_sha256': {}}))\n",
    )
    worker.chmod(0o700)
    updates: list[tuple[int, int]] = []
    first_page = asyncio.Event()

    def report(current: int, total: int) -> None:
        updates.append((current, total))
        first_page.set()

    task = asyncio.create_task(canvas_ocr.prepare_canvas(
        images, tmp_path / "result", CanvasOCRConfig(timeout_seconds=30),
        OCRConfig(paddle_python=str(worker)), None, None, on_progress=report,
    ))
    await asyncio.wait_for(first_page.wait(), 20)
    assert not task.done()
    run = await asyncio.wait_for(task, 20)
    assert updates == [(1, 2), (2, 2)]
    assert set(run.inputs) == set(images)


async def test_failed_canvas_command_preserves_private_combined_log(
    tmp_path: Path,
) -> None:
    log = tmp_path / "worker.log"
    command = [
        sys.executable, "-c",
        "import os; os.write(1, b'out'); os.write(2, b'err'); raise SystemExit(7)",
    ]
    with pytest.raises(RuntimeError, match="退出码 7"):
        await canvas_ocr._command(command, log, 10)
    assert log.read_bytes() == b"outerr"
    assert log.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("failure", [
    "model_missing", "input_decode_failed", "empty_image",
])
async def test_private_preprocess_failure_keeps_safe_reason_after_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    from docrestore.pipeline import private_canvas

    monkeypatch.setattr(private_canvas, "gettempdir", lambda: str(tmp_path))
    source = tmp_path / "input"
    source.mkdir()
    page = source / "private-page.png"
    if failure == "model_missing":
        assert cv2.imwrite(str(page), np.full((80, 120, 3), 230, np.uint8))
    elif failure == "input_decode_failed":
        page.write_bytes(b"private input contents")
    else:
        page.touch()
    config = _config()
    config.ocr.exclude_images = []
    config.pii = PIIConfig(enable=True, ner_backend="none")
    config.canvas_ocr.model_root = str(tmp_path / "missing-models")
    config.canvas_ocr.timeout_seconds = 60
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(cast(OCREngine, _Engine()))
    output = tmp_path / "output"
    with pytest.raises(canvas_ocr.CanvasCommandError) as error:
        await asyncio.wait_for(pipeline.process_many(source, output), 60)
    reason = "input_decode_failed" if failure == "empty_image" else failure
    assert error.value.reason == reason
    report = json.loads((output / ".quality_report.json").read_text())
    issue, = report["issues"]
    assert issue["code"] == "ppvl.audit_pending"
    assert issue["metadata"]["reason"] == reason
    assert issue["metadata"]["stage"] == "preprocess"
    assert "private-page" not in json.dumps(report)
    assert "private input contents" not in json.dumps(report)
    assert not (output / ".ppvl_runs").exists()
    assert not list((tmp_path / f"docrestore-private-{os.getuid()}").glob("run-*"))


@pytest.mark.skipif(sys.platform != "linux", reason="按 Linux 进程身份验证宿主被强杀")
def test_canvas_host_sigkill_stops_preocr_worker_and_descendant(tmp_path: Path) -> None:
    """运行真正的前置入口，仅用小脚本替代加载模型的解释器。"""
    image = tmp_path / "source.png"
    assert cv2.imwrite(str(image), np.full((100, 120, 3), 210, dtype=np.uint8))
    worker = tmp_path / "paddle-python"
    worker.write_text(
        f"#!{sys.executable}\n"
        "import json, os, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "sleeper = [sys.executable, '-c', 'import time; time.sleep(45)']\n"
        "child = subprocess.Popen(sleeper)\n"
        "marker = Path(__file__).with_name('pids')\n"
        "marker.with_suffix('.tmp').write_text("
        "json.dumps([os.getppid(), os.getpid(), child.pid]))\n"
        "marker.with_suffix('.tmp').replace(marker)\n"
        "child.wait()\n",
    )
    worker.chmod(0o700)
    launch = (
        "import asyncio, sys\n"
        "from pathlib import Path\n"
        "from docrestore.pipeline.canvas_ocr import prepare_canvas\n"
        "from docrestore.pipeline.config import CanvasOCRConfig, OCRConfig\n"
        "root = Path(sys.argv[1])\n"
        "asyncio.run(prepare_canvas([root/'source.png'], root, CanvasOCRConfig(), "
        "OCRConfig(paddle_python=str(root/'paddle-python')), None, None))\n"
    )
    host = subprocess.Popen([sys.executable, "-c", launch, str(tmp_path)])  # noqa: S603
    identities: list[ProcessIdentity] = []
    try:
        marker = tmp_path / "pids"
        deadline = time.monotonic() + 20
        while not marker.exists():
            assert host.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.05)
        for pid in json.loads(marker.read_text()):
            identity = read_process_identity(pid)
            assert identity is not None
            identities.append(identity)
        host.kill()
        assert host.wait(timeout=5) == -signal.SIGKILL
        deadline = time.monotonic() + 3
        while any(read_process_identity(p.pid) == p for p in identities):
            assert time.monotonic() < deadline, "宿主退出后，画布进程树仍有存活成员"
            time.sleep(0.03)
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=5)
        for identity in identities:
            if read_process_identity(identity.pid) == identity:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(identity.pid, signal.SIGKILL)
