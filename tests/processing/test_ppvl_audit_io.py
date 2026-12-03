# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""核验入口的哈希绑定、实际落盘及有限重试契约。"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from docrestore.models import LayoutRegion, PageOCR
from docrestore.output.geometry_reference import publish_geometry_reference
from docrestore.output.renderer import strip_page_markers
from docrestore.pipeline.config import OCRConfig
from docrestore.processing.ppvl_audit import AuditIssue, audit_page
from docrestore.processing.ppvl_evidence import PageEvidence
from docrestore.canvas import audit


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    source, pp, vl = (tmp_path / name for name in ("source", "pp", "vl"))
    for root in (source, pp, vl):
        root.mkdir()
    image = np.full((120, 160, 3), 230, dtype=np.uint8)
    original = source / "sample.png"
    canvas = pp / "canvas.png"
    candidate = pp / "sample.png"
    assert cv2.imwrite(str(original), image)
    assert cv2.imwrite(str(canvas), image)
    assert cv2.imwrite(str(candidate), image[10:110, 20:140])
    evidence = {
        "input_sha256": audit._sha(canvas),
        "layout": [{"bbox": [30, 20, 130, 100], "label": "image", "score": 0.53}],
        "guard_layout": [], "lines": [],
    }
    evidence_path = pp / "evidence.json"
    evidence_path.write_text(json.dumps(evidence))
    manifest = {"mode": "canvas-structure", "pages": [{
        "source": str(original), "source_sha256": audit._sha(original),
        "candidate": candidate.name, "candidate_sha256": audit._sha(candidate),
        "canvas_size": [160, 120], "preprocess_image": canvas.name,
        "preprocess_image_sha256": audit._sha(canvas),
        "layout_evidence": evidence_path.name,
        "layout_evidence_sha256": audit._sha(evidence_path),
        "content_box": [20, 10, 140, 110],
        "content_box_space": "canvas", "evidence": {},
    }]}
    (pp / "manifest.json").write_text(json.dumps(manifest))
    geometry = vl / ".candidate" / candidate.name
    geometry.parent.mkdir()
    shutil.copyfile(candidate, geometry)
    publish_geometry_reference(
        output_dir=vl, page_filename=original.name, original_image_path=original,
        geometry_image_path=geometry, coordinate_space="input",
        geometry_sha256=audit._sha(geometry), image_size=(120, 100),
    )
    raw_dir = vl / "sample_OCR"
    raw_dir.mkdir()
    raw = raw_dir / "result.mmd"
    raw.write_text("")
    coordinates = {
        "schema_version": 6, "coordinate_space": "input", "image_size": [120, 100],
        "input_sha256": audit._sha(geometry), "result_sha256": audit._sha(raw),
        "fingerprint": "fixture", "coordinates": [],
    }
    (raw_dir / "coordinates.json").write_text(json.dumps(coordinates))
    anchored = f"<!-- page: {original.name} -->\n"
    (vl / ".document.anchored.md").write_text(anchored)
    (vl / "document.md").write_text(strip_page_markers(anchored))
    return source, pp, vl


def test_real_entry_retains_figure_and_verifies_cache(tmp_path: Path) -> None:
    source, pp, vl = _fixture(tmp_path)
    output = tmp_path / "audit"
    output.mkdir()
    args = argparse.Namespace(retry=False, retry_limit=1)
    before = audit._sha(vl / "sample_OCR/result.mmd")
    audit._execute(args, source, pp, vl, output)
    report = json.loads((output / "核验报告.json").read_text())
    page = report["pages"][0]
    assert page["status"] == "review_required"
    assert page["issue_counts"]["figure_missing_in_vl"] == 1
    assert page["issue_counts"]["vl_empty_with_pp_content"] == 1
    candidate, = page["figure_candidates"]
    assert candidate["score"] == 0.53
    assert audit._sha(output / candidate["path"]) == candidate["sha256"]
    assert audit._sha(vl / "sample_OCR/result.mmd") == before
    assert page["vl_input_sha256"] == audit._sha(pp / "sample.png")
    grouped = [i for group in page["review_groups"] for i in group["members"]]
    assert sorted(grouped) == [i for i, issue in enumerate(page["issues"])
                               if issue["state"] == "review"]
    for group in page["review_groups"]:
        if group["bbox"] is not None:
            assert audit._sha(output / group["image"]) == group["image_sha256"]
    assert all(
        (output / ref).resolve().is_file() for ref in page["references"].values()
    )
    assert "[PP 版面证据]" in (output / "00_阅读报告.md").read_text()

    (vl / "document.md").write_text("new final")
    (vl / "sample_OCR/result.mmd").write_text("new raw")
    references = page["references"]
    assert audit._sha(output / references["VL 原文"]) == page["vl_result_sha256"]
    assert audit._sha(output / references["完整成稿"]) == report["final_sha256"]


def test_tutorial_examples_are_not_audited_resources_or_anchors(tmp_path: Path) -> None:
    source, pp, vl = _fixture(tmp_path)
    example = "```md\n<!-- page: example -->\n![demo](images/example.png)\n```"
    body = f"{example}\n\n![a][asset]\n\n[asset]: images/live.png\n"
    images = vl / "images"
    images.mkdir()
    (images / "live.png").write_bytes(b"first image")
    anchored = f"<!-- page: sample.png -->\n{body}"
    (vl / ".document.anchored.md").write_text(anchored)
    (vl / "document.md").write_text(body)
    output = tmp_path / "audit"
    output.mkdir()
    args = argparse.Namespace(retry=False, retry_limit=1)
    audit._execute(args, source, pp, vl, output)
    (images / "live.png").write_bytes(b"second image")
    report = json.loads((output / "核验报告.json").read_text())
    snapshot = output / report["pages"][0]["references"]["完整成稿"]
    assert (snapshot.parent / "images/live.png").read_bytes() == b"first image"
    assert set(audit._page_contents(anchored, ["sample.png"])) == {"sample.png"}
    with pytest.raises(FileNotFoundError):
        audit._image_hashes(vl, "![real](images/missing.png)")


def test_registered_page_boundary_may_be_inside_a_tutorial_fence() -> None:
    names = ["a.png", "b.png"]
    first, second = (f"<!-- page: {name} -->" for name in names)
    example = "<!-- page: example -->"
    anchored = f"{first}\n~~~md\n{second}\n{example}\n~~~\n"
    assert set(audit._page_contents(anchored, names)) == set(names)
    assert strip_page_markers(anchored, names) == f"~~~md\n{example}\n~~~\n"
    with pytest.raises(ValueError, match="同名"):
        audit._page_contents(anchored.replace(example, second), names)


@pytest.mark.parametrize("failed_witness", [False, True])
def test_entry_resolves_exact_neighbor_with_traceable_evidence(
    tmp_path: Path, failed_witness: bool,
) -> None:
    source, pp, vl = _fixture(tmp_path)
    text = "A unique adjacent page block with -10.5 mV"
    evidence_path = pp / "evidence.json"
    evidence = json.loads(evidence_path.read_text())
    evidence["layout"] = []
    evidence_path.write_text(json.dumps(evidence))
    manifest_path = pp / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    first = manifest["pages"][0]
    first["layout_evidence_sha256"] = audit._sha(evidence_path)
    second_source = source / "z.png"
    shutil.copyfile(source / "sample.png", second_source)
    shutil.copyfile(pp / "sample.png", pp / "z.png")
    second = dict(first, source=str(second_source), candidate="z.png")
    manifest["pages"].append(second)
    manifest_path.write_text(json.dumps(manifest))

    second_geometry = vl / ".candidate/z.png"
    shutil.copyfile(pp / "z.png", second_geometry)
    publish_geometry_reference(
        output_dir=vl, page_filename=second_source.name,
        original_image_path=second_source,
        geometry_image_path=second_geometry, coordinate_space="input",
        geometry_sha256=audit._sha(second_geometry), image_size=(120, 100),
    )
    for name in ("sample", "z"):
        raw_dir = vl / f"{name}_OCR"
        raw_dir.mkdir(exist_ok=True)
        raw = raw_dir / "result.mmd"
        raw.write_text(text)
        coordinates = {
            "schema_version": 6, "coordinate_space": "input", "image_size": [120, 100],
            "input_sha256": audit._sha(pp / f"{name}.png"),
            "result_sha256": audit._sha(raw),
            "fingerprint": "fixture",
            "coordinates": [{"bbox": [5, 5, 110, 50], "label": "text", "text": text}],
        }
        (raw_dir / "coordinates.json").write_text(json.dumps(coordinates))
    anchored = f"<!-- page: sample.png -->\n<!-- page: z.png -->\n{text}\n"
    (vl / ".document.anchored.md").write_text(anchored)
    (vl / "document.md").write_text(strip_page_markers(anchored))
    before = audit._sha(vl / "document.md")

    output = tmp_path / "audit"
    output.mkdir()
    args = argparse.Namespace(
        retry=False, retry_limit=1, pipeline_output=failed_witness,
    )
    if failed_witness:
        correction_dir = tmp_path / "corrections"
        correction_dir.mkdir()
        (correction_dir / "z.json").write_text(json.dumps({
            "version": 1, "page": "z.png", "attempts": [], "raw_sha256": "0" * 64,
            "pp_evidence_sha256": first["layout_evidence_sha256"],
            "vl_input_sha256": first["candidate_sha256"],
        }))
        with pytest.raises(SystemExit):
            audit._execute(args, source, pp, vl, output)
    else:
        audit._execute(args, source, pp, vl, output)
    report = json.loads((output / "核验报告.json").read_text())
    first_result, second_result = report["pages"]
    if failed_witness:
        assert second_result["status"] == "failed"
        assert first_result["status"] == "review_required"
        assert report["summary"]["auto_resolved_issues"] == 0
        return
    assert first_result["status"] == "auto_resolved"
    assert second_result["status"] == "no_detected_issue"
    resolution = first_result["issues"][0]["resolution"]
    assert resolution["retained_page"] == second_source.name
    assert first_result["issues"][0]["state"] == "auto_resolved"
    assert first_result["review_groups"] == []
    assert report["summary"]["auto_resolved_issues"] == 1
    assert "相邻页 z.png 中有相同文字" in (output / "00_阅读报告.md").read_text()
    assert audit._sha(vl / "document.md") == before


def test_tampered_raw_result_is_reported_as_failure(tmp_path: Path) -> None:
    source, pp, vl = _fixture(tmp_path)
    (vl / "sample_OCR/result.mmd").write_text("changed")
    output = tmp_path / "audit"
    output.mkdir()
    with pytest.raises(SystemExit) as exc:
        audit._execute(
            argparse.Namespace(retry=False, retry_limit=1), source, pp, vl, output,
        )
    assert exc.value.code == 1
    report = json.loads((output / "核验报告.json").read_text())
    assert report["status"] == "failed"
    assert report["pages"][0]["status"] == "failed"


def test_repeated_text_on_another_page_cannot_hide_a_missing_page() -> None:
    anchored = "<!-- page: a.png -->\n<!-- page: b.png -->\nwidget42\n"
    pages = audit._page_contents(anchored, ["a.png", "b.png"])
    evidence = PageEvidence.model_validate({
        "input_sha256": "a" * 64,
        "layout": [], "guard_layout": [],
        "lines": [{"bbox": [10, 10, 80, 30], "text": "widget42", "score": 0.99}],
    })
    issues = audit_page(
        evidence, (100, 100), None, (100, 100),
        [LayoutRegion((10, 10, 80, 30), "text", "widget42")],
        "widget42", pages["a.png"],
    )
    assert any(issue.code == "matched_text_missing_final" for issue in issues)
    assert "widget42" in pages["b.png"]


def test_global_page_anchor_error_writes_failed_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, pp, vl = _fixture(tmp_path)
    (vl / ".document.anchored.md").write_text("<!-- page: other.png -->\n")
    original = audit._sha(vl / "document.md")
    before = tmp_path / "before"
    before.touch()
    monkeypatch.setenv("HF_HUB_OFFLINE", "caller")
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    output = tmp_path / "audit"
    monkeypatch.setattr(sys, "argv", [
        "experimental_ppvl_audit.py", str(source), str(pp), str(vl), str(output),
    ])
    with pytest.raises(SystemExit) as exc:
        audit.main()
    assert exc.value.code == 1
    report = json.loads((output / "核验报告.json").read_text())
    assert report["status"] == "failed"
    assert report["global_error"] == "ValueError"
    assert audit._sha(vl / "document.md") == original
    assert (output / "核验报告.json").stat().st_mode & 0o077 == 0
    after = tmp_path / "after"
    after.touch()
    assert before.stat().st_mode == after.stat().st_mode
    assert os.environ["HF_HUB_OFFLINE"] == "caller"
    assert "TRANSFORMERS_OFFLINE" not in os.environ


def test_retry_startup_failure_preserves_initial_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, pp, vl = _fixture(tmp_path)
    output = tmp_path / "audit"
    output.mkdir()

    async def fail_retry(*_args: object) -> dict[str, dict[str, object]]:
        raise RuntimeError("unavailable")

    monkeypatch.setattr(audit, "_retry_pages", fail_retry)
    args = argparse.Namespace(
        retry=True, retry_limit=1, model_root=tmp_path, gpu_id="0", server_port=18279,
        paddle_python=tmp_path / "paddle", paddle_server_python=tmp_path / "server",
    )
    before = audit._sha(vl / "document.md")
    with pytest.raises(SystemExit) as exc:
        audit._execute(args, source, pp, vl, output)
    assert exc.value.code == 1
    report = json.loads((output / "核验报告.json").read_text())
    page, = report["pages"]
    assert report["status"] == "failed"
    assert page["retry"]["status"] == "failed"
    assert page["issue_counts"]["figure_missing_in_vl"] == 1
    assert (output / page["figure_candidates"][0]["path"]).is_file()
    assert audit._sha(vl / "document.md") == before


def test_missing_model_root_preserves_initial_review(tmp_path: Path) -> None:
    source, pp, vl = _fixture(tmp_path)
    output = tmp_path / "audit"
    output.mkdir()
    args = argparse.Namespace(
        retry=True, retry_limit=1, model_root=tmp_path / "missing", gpu_id="0",
        server_port=18279, paddle_python=tmp_path / "paddle",
        paddle_server_python=tmp_path / "server",
    )
    with pytest.raises(SystemExit):
        audit._execute(args, source, pp, vl, output)
    report = json.loads((output / "核验报告.json").read_text())
    page, = report["pages"]
    assert page["retry"]["error_type"] == "FileNotFoundError"
    assert page["issue_counts"]["figure_missing_in_vl"] == 1


@pytest.mark.asyncio
async def test_retry_uses_at_most_canvas_and_one_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    canvas = tmp_path / "canvas.png"
    assert cv2.imwrite(str(canvas), np.full((300, 400, 3), 230, dtype=np.uint8))
    evidence = PageEvidence.model_validate({
        "input_sha256": audit._sha(canvas),
        "layout": [{"bbox": [50, 50, 300, 220], "label": "image", "score": 0.8}],
        "guard_layout": [], "lines": [],
    })
    issue = AuditIssue("figure_missing_in_vl", "pp_layout", 0, (50, 50, 300, 220), 0.8)
    page = audit._AuditedPage(
        "sample.png", canvas, audit._sha(canvas), "a" * 64, "b" * 64, "c" * 64,
        "d" * 64, "runtime", evidence, (400, 300), [], [issue], 0, None,
    )

    class FakeEngine:
        def __init__(self) -> None:
            self.calls = 0

        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            self.calls += 1
            image = cv2.imread(str(image_path))
            assert image is not None
            size = (image.shape[1], image.shape[0])
            ocr_dir = output_dir / f"{image_path.stem}_OCR"
            ocr_dir.mkdir()
            regions = []
            raw = ""
            if self.calls == 2:
                (ocr_dir / "images").mkdir()
                (ocr_dir / "images/0.jpg").write_bytes(b"figure")
                raw = "![](images/0.jpg)"
                regions = [LayoutRegion((0, 0, *size), "image", "")]
            (ocr_dir / "result.mmd").write_text(raw)
            return PageOCR(
                image_path=image_path, image_size=size, raw_text=raw,
                output_dir=ocr_dir,
                layout_regions=regions, coordinate_space="input",
                geometry_image_path=image_path, geometry_sha256=audit._sha(image_path),
            )

    engine = FakeEngine()

    class FakeManager:
        degraded_reason = ""
        closed = False

        async def ensure(self) -> FakeEngine:
            return engine

        async def shutdown(self) -> None:
            self.closed = True

    manager = FakeManager()
    monkeypatch.setattr(audit, "EngineManager", lambda *_: manager)
    result = await audit._retry_pages([page], tmp_path / "result", OCRConfig())
    outcome = result[page.name]
    assert outcome["status"] == "completed_review_required"
    assert outcome["attempts"] == 2
    assert engine.calls == 2
    assert manager.closed
    results = outcome["results"]
    assert isinstance(results, list)
    assert results[1]["kind"] == "图像局部"
    assert "figure_missing_in_vl" not in results[1]["signals"]


@pytest.mark.asyncio
async def test_retry_targets_the_specific_figure_still_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    canvas = tmp_path / "canvas.png"
    assert cv2.imwrite(str(canvas), np.full((300, 400, 3), 230, dtype=np.uint8))
    boxes = [(20, 20, 150, 150), (200, 20, 350, 150)]
    evidence = PageEvidence.model_validate({
        "input_sha256": audit._sha(canvas),
        "layout": [{"bbox": box, "label": "image", "score": 0.8} for box in boxes],
        "guard_layout": [], "lines": [],
    })
    issues = [AuditIssue("figure_missing_in_vl", "pp_layout", i, box, 0.8)
              for i, box in enumerate(boxes)]
    page = audit._AuditedPage(
        "sample.png", canvas, audit._sha(canvas), "a" * 64, "b" * 64, "c" * 64,
        "d" * 64, "runtime", evidence, (400, 300), [], issues, 0, None,
    )
    calls: list[tuple[int, int, int, int] | None] = []

    class FakeManager:
        degraded_reason = ""

        async def ensure(self) -> object:
            return object()

        async def shutdown(self) -> None:
            pass

    async def retry_one(
        _engine: object, _page: object, _image: Path,
        crop: tuple[int, int, int, int] | None,
        _output: Path, _kind: str,
    ) -> tuple[dict[str, object], list[AuditIssue]]:
        calls.append(crop)
        return {"result": "candidate"}, [issues[1]] if crop is None else []

    monkeypatch.setattr(audit, "EngineManager", lambda *_: FakeManager())
    monkeypatch.setattr(audit, "_retry_one", retry_one)
    result = await audit._retry_pages([page], tmp_path / "result", OCRConfig())
    assert calls[0] is None
    assert calls[1] is not None
    assert calls[1][0] < boxes[1][0] < calls[1][2]
    assert calls[1][0] > boxes[0][2]
    attempts = result[page.name]["results"]
    assert isinstance(attempts, list)
    assert attempts[1]["target_index"] == 1
