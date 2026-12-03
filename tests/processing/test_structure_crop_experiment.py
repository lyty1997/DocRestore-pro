# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""版面驱动裁图的正文、图片保护和输入坐标契约。"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from numpy.typing import NDArray

from docrestore.models import LayoutRegion, TextLine
from docrestore.processing.structure_crop_experiment import (
    StructureCropDecision,
    propose_structure_crop,
)
from docrestore.canvas import paddle_worker as experimental_preocr_worker
from docrestore.canvas import preprocess as experimental_preocr


@pytest.fixture
def display_photo() -> NDArray[np.uint8]:
    """可见正文区和暗色外围；文字与版面证据由测试独立提供。"""
    image = np.full((750, 1000, 3), 25, dtype=np.uint8)
    cv2.fillConvexPoly(
        image, np.array([[25, 150], [975, 110], [985, 630], [15, 620]]),
        (220, 220, 220),
    )
    return image


def _evidence() -> tuple[list[LayoutRegion], list[TextLine]]:
    """模拟两侧 UI、正文和模型未单独识别为版面块的首行。"""
    labels = ["Search", "Home", "Contents", "Section A", "Section B", "Section C"]
    lines = [
        TextLine((40, 190 + 25 * i, 190, 208 + 25 * i), text, 0.99)
        for i, text in enumerate(labels)
    ]
    lines.append(TextLine((320, 195, 690, 215), "上部正文", 0.99))
    lines.extend(
        TextLine((850, 190 + 30 * i, 955, 210 + 30 * i), text, 0.99)
        for i, text in enumerate(["Outline", *[f"Chapter {j}" for j in range(9)]])
    )
    return [LayoutRegion((300, 270, 790, 560), "text", "")], lines


def test_structure_crop_keeps_missing_upper_text_and_excludes_sidebars(
    display_photo: NDArray[np.uint8],
) -> None:
    layout, lines = _evidence()
    before = display_photo.copy()
    decision = propose_structure_crop(display_photo, layout, lines)
    assert decision.box is not None
    x0, y0, x1, y1 = decision.box
    assert decision.left_lines >= 5
    assert decision.right_lines >= 8
    assert 190 < x0 <= 300
    assert 790 <= x1 < 850
    assert y0 <= 195
    assert y1 >= 560
    assert np.array_equal(before, display_photo)


def test_crossing_figure_is_not_cut_to_remove_sidebar(
    display_photo: NDArray[np.uint8],
) -> None:
    layout, lines = _evidence()
    figure = LayoutRegion((730, 310, 900, 520), "image", "")
    decision = propose_structure_crop(display_photo, [*layout, figure], lines)
    assert decision.box is not None
    assert decision.box[2] >= figure.bbox[2]


def test_outline_outside_screen_does_not_affect_crop(
    display_photo: NDArray[np.uint8],
) -> None:
    layout, lines = _evidence()
    lines = lines[:7]
    baseline = propose_structure_crop(display_photo, layout, lines)
    assert baseline.box is not None
    assert not baseline.outline_boxes
    outside = TextLine((850, 690, 950, 710), "Outline", 0.99)
    assert propose_structure_crop(display_photo, layout, [*lines, outside]) == baseline


def test_body_block_crossing_screen_estimate_is_not_truncated(
    display_photo: NDArray[np.uint8],
) -> None:
    layout, lines = _evidence()
    heading = LayoutRegion((320, 98, 700, 130), "paragraph_title", "")
    decision = propose_structure_crop(display_photo, [*layout, heading], lines)
    assert decision.box is not None
    assert decision.box[1] <= heading.bbox[1]


def test_ocr_line_crossing_right_edge_expands_crop(
    display_photo: NDArray[np.uint8],
) -> None:
    layout, lines = _evidence()
    crossing = TextLine((780, 350, 870, 370), "正文末尾", 0.99)
    decision = propose_structure_crop(display_photo, layout, [*lines, crossing])
    assert decision.box is not None
    assert decision.box[2] >= crossing.bbox[2]


def test_disconnected_ocr_text_is_not_cut_when_layout_misses_figure(
    display_photo: NDArray[np.uint8],
) -> None:
    _, lines = _evidence()
    small_body = LayoutRegion((300, 300, 500, 560), "text", "")
    figure_text = TextLine((700, 350, 790, 370), "图表内容", 0.99)
    decision = propose_structure_crop(
        display_photo, [small_body], [*lines, figure_text]
    )
    assert decision.box is not None
    assert decision.box[2] >= figure_text.bbox[2]


def test_guard_model_does_not_expand_crop_for_unrelated_algorithm_label(
    display_photo: NDArray[np.uint8],
) -> None:
    model = Mock()
    model.predict.return_value = [SimpleNamespace(json={"res": {"boxes": [
        {"coordinate": [200, 200, 800, 500], "label": "table", "score": 0.9},
        {"coordinate": [0, 120, 990, 630], "label": "algorithm", "score": 0.9},
        {"coordinate": [200, 200, 900, 500], "label": "image", "score": 0.2},
    ]}})]
    evidence = experimental_preocr_worker._guard_evidence(model, display_photo)
    assert evidence == [{"bbox": [200, 200, 800, 500], "label": "table", "score": 0.9}]


def test_structure_worker_preserves_layout_and_text_confidence(
    display_photo: NDArray[np.uint8],
) -> None:
    """结构版面分数和文字行分数分别取自模型，不互相推断。"""
    model = Mock()
    model.predict.return_value = [SimpleNamespace(json={"res": {
        "layout_det_res": {"boxes": [
            {"coordinate": [120, 200, 800, 600], "label": "image", "score": 0.73},
        ]},
        "overall_ocr_res": {
            "rec_boxes": [[140, 230, 300, 260]], "rec_texts": ["示例"],
            "rec_scores": [0.96],
        },
    }})]
    layout, lines = experimental_preocr_worker._structure_evidence(model, display_photo)
    assert layout[0]["score"] == 0.73
    assert lines[0]["score"] == 0.96


def test_right_toolbar_does_not_pull_outline_into_crop(
    display_photo: NDArray[np.uint8],
) -> None:
    layout, lines = _evidence()
    toolbar = TextLine((810, 160, 870, 180), "☆按钮", 0.99)
    decision = propose_structure_crop(display_photo, layout, [*lines, toolbar])
    assert decision.box is not None
    assert decision.box[2] < toolbar.bbox[2]

    legitimate = LayoutRegion((760, 150, 900, 205), "text", "")
    preserved = propose_structure_crop(
        display_photo, [*layout, legitimate], [*lines, toolbar]
    )
    assert preserved.box is not None
    assert preserved.box[2] >= legitimate.bbox[2]


def test_ambiguous_screen_or_empty_layout_keeps_input(
    display_photo: NDArray[np.uint8],
) -> None:
    assert propose_structure_crop(display_photo, [], []).reason == "no_body"
    cropped_page = np.full((700, 1000, 3), 230, dtype=np.uint8)
    decision = propose_structure_crop(cropped_page, *_evidence())
    assert decision.box is None
    assert decision.reason == "no_screen"


def test_confirmed_canvas_accepts_one_or_two_sided_layouts() -> None:
    """画布整页发亮时不再要求第二次找到屏幕，并按证据区分两侧。"""
    canvas = np.full((750, 1000, 3), 230, dtype=np.uint8)
    layout, lines = _evidence()
    one = propose_structure_crop(canvas, layout, lines[6:7], canvas_stage=True)
    two = propose_structure_crop(canvas, layout, lines[:7], canvas_stage=True)
    three = propose_structure_crop(canvas, layout, lines, canvas_stage=True)
    assert one.box is not None
    assert one.left_lines == one.right_lines == 0
    assert two.box is not None
    assert two.left_lines >= 5
    assert two.right_lines == 0
    assert three.box is not None
    assert three.left_lines >= 5
    assert three.right_lines >= 8
    assert three.navigation_boxes
    assert three.outline_boxes


def test_canvas_sparse_outline_and_near_full_height_body() -> None:
    """稀疏右侧大纲和接近整高的正文仍可只收窄横向。"""
    canvas = np.full((750, 1000, 3), 230, dtype=np.uint8)
    body = LayoutRegion((100, 20, 690, 740), "table", "")
    lines = [
        TextLine((800, 45 + i * 25, 940, 65 + i * 25), text, 0.99)
        for i, text in enumerate(["Outline", "A", "B", "C"])
    ]
    decision = propose_structure_crop(canvas, [body], lines, canvas_stage=True)
    assert decision.right_lines == 4
    assert decision.box is not None
    assert decision.box[2] < 800
    assert decision.box[1] <= body.bbox[1]
    assert decision.box[3] >= body.bbox[3]


def test_top_toolbar_requires_a_group_and_does_not_drop_body_text() -> None:
    """一栏画布记录成组顶部控件；暂不单凭候选排除文本。"""
    canvas = np.full((750, 1000, 3), 230, dtype=np.uint8)
    body = LayoutRegion((70, 120, 700, 680), "text", "")
    header = LayoutRegion((20, 15, 220, 40), "header", "")
    controls = [TextLine((760, 35, 820, 55), "Share", 0.99),
                TextLine((880, 35, 940, 55), "Edit", 0.99)]
    result = propose_structure_crop(canvas, [body, header], controls, canvas_stage=True)
    assert result.box is not None
    assert result.box[2] >= controls[-1].bbox[2]
    assert set(result.toolbar_boxes) == {line.bbox for line in controls}
    assert result.header_boxes == (header.bbox,)

    text_region = LayoutRegion((750, 20, 950, 80), "paragraph_title", "")
    preserved = propose_structure_crop(
        canvas, [body, text_region], controls, canvas_stage=True,
    )
    assert not preserved.toolbar_boxes
    assert preserved.box is not None
    assert preserved.box[2] >= text_region.bbox[2]


def test_structure_worker_reports_each_completed_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    output.mkdir()
    for index in range(2):
        assert cv2.imwrite(
            str(source / f"page{index}.png"),
            np.full((40, 60, 3), 230, dtype=np.uint8),
        )
    progress = tmp_path / "progress.json"
    previous_counts: list[int] = []

    def evidence(_model: object, _image: object) -> tuple[list[object], list[object]]:
        if progress.exists():
            previous_counts.append(json.loads(progress.read_text())["completed"])
        return [], []

    slots = ("structure_layout", "canvas_text_detection", "canvas_text_recognition")
    models = {slot: experimental_preocr_worker._Model(slot, tmp_path) for slot in slots}
    monkeypatch.setattr(experimental_preocr_worker, "_bind_parent", lambda _pid: None)
    monkeypatch.setattr(experimental_preocr_worker, "_bindings", lambda *_args: models)
    monkeypatch.setattr(experimental_preocr_worker, "_runtime_info", lambda *_args: {})
    monkeypatch.setattr(
        experimental_preocr_worker, "_structure_model", lambda *_args: object(),
    )
    monkeypatch.setattr(experimental_preocr_worker, "_structure_evidence", evidence)
    monkeypatch.setattr(sys, "argv", [
        "paddle_worker.py", str(source), str(output), "--parent-pid", "1",
        "--pipeline", "structure", "--progress-file", str(progress),
    ])
    experimental_preocr_worker.main()
    assert previous_counts == [1]
    assert json.loads(progress.read_text()) == {"completed": 2, "total": 2}
    assert not progress.with_name(progress.name + ".tmp").exists()


def test_structure_cli_binds_original_stage_and_lossless_crop(
    tmp_path: Path, display_photo: NDArray[np.uint8], monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    original = source / "page.png"
    assert cv2.imwrite(str(original), display_photo)
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    target = tmp_path / "output"
    progress_file = tmp_path / "progress.json"
    layout, lines = _evidence()

    def fake_worker(
        command: list[str], env: dict[str, str], *, managed_group: bool,
    ) -> None:
        assert not managed_group
        assert env["HF_HUB_OFFLINE"] == "1"
        assert "--guard-layout-v3" in command
        assert command[command.index("--progress-file") + 1] == str(progress_file)
        input_dir, temp_dir = Path(command[2]), Path(command[3])
        stage = input_dir / "page.png"
        evidence = {
            "input_sha256": hashlib.sha256(stage.read_bytes()).hexdigest(),
            "layout": [
                {"bbox": r.bbox, "label": r.label, "score": 0.89} for r in layout
            ],
            "guard_layout": [
                {"bbox": (720, 350, 900, 500), "label": "image", "score": 0.74}
            ],
            "lines": [
                {"bbox": r.bbox, "text": r.text, "score": r.score} for r in lines
            ],
        }
        (temp_dir / "page.json").write_text(json.dumps(evidence), encoding="utf-8")
        runtime = temp_dir / "runtime"
        runtime.mkdir()
        (runtime / "metadata.json").write_text(json.dumps({
            "python": "test", "opencv": "test", "device": "cpu",
            "distributions": {}, "model_sha256": {},
        }), encoding="utf-8")

    monkeypatch.setattr(experimental_preocr, "_run_worker", fake_worker)
    monkeypatch.setattr(sys, "argv", [
        "experimental_preocr.py", str(source), str(target), "--mode", "structure-body",
        "--paddle-python", sys.executable, "--guard-layout-v3",
        "--progress-file", str(progress_file),
    ])
    experimental_preocr.main()
    assert (target / "manifest.json").stat().st_mode & 0o077 == 0
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    data = manifest["pages"][0]
    x0, y0, x1, y1 = data["content_box"]
    assert manifest["guard_layout_v3"] is True
    assert data["evidence"]["guard_layout_blocks"] == 1
    assert x1 >= 900
    assert data["without_guard"]["content_box"][2] < 900
    candidate = cv2.imread(str(target / data["candidate"]))
    assert candidate is not None
    preserved = target / data["preprocess_image"]
    assert np.array_equal(candidate, display_photo[y0:y1, x0:x1])
    assert data["source_sha256"] == before
    assert before == hashlib.sha256(original.read_bytes()).hexdigest()
    assert data["preprocess_image_sha256"] == hashlib.sha256(
        preserved.read_bytes(),
    ).hexdigest()
    evidence_file = target / data["layout_evidence"]
    evidence = json.loads(evidence_file.read_text())
    assert evidence["layout"][0]["score"] == 0.89
    assert evidence["guard_layout"][0]["score"] == 0.74
    assert data["layout_evidence_sha256"] == hashlib.sha256(
        evidence_file.read_bytes(),
    ).hexdigest()
    assert data["candidate_sha256"] == hashlib.sha256(
        (target / data["candidate"]).read_bytes(),
    ).hexdigest()


def test_canvas_cli_recognizes_layout_on_transformed_canvas(
    tmp_path: Path, display_photo: NDArray[np.uint8], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型输入是第一阶段画布；清单中的变换、框和哈希各有明确坐标系。"""
    source = tmp_path / "source"
    source.mkdir()
    original = source / "page.png"
    assert cv2.imwrite(str(original), display_photo)
    original_hash = hashlib.sha256(original.read_bytes()).hexdigest()
    target = tmp_path / "output"

    def fake_worker(
        command: list[str], env: dict[str, str], *, managed_group: bool,
    ) -> None:
        assert not managed_group
        stage = Path(command[2]) / "page.png"
        canvas = cv2.imread(str(stage))
        assert canvas is not None
        assert canvas.shape != display_photo.shape
        height, width = canvas.shape[:2]
        evidence = {
            "input_sha256": hashlib.sha256(stage.read_bytes()).hexdigest(),
            "layout": [
                {"bbox": [int(width * .2), int(height * .2),
                          int(width * .7), int(height * .8)], "label": "text"},
                {"bbox": [int(width * .3), int(height * .3),
                          int(width * .6), int(height * .6)],
                 "label": "image", "score": 0.87},
            ],
            "guard_layout": [], "lines": [],
        }
        temporary = Path(command[3])
        (temporary / "page.json").write_text(json.dumps(evidence), encoding="utf-8")
        runtime = temporary / "runtime"
        runtime.mkdir()
        (runtime / "metadata.json").write_text(json.dumps({
            "python": "test", "opencv": "test", "device": "cpu",
            "distributions": {}, "model_sha256": {},
        }), encoding="utf-8")

    monkeypatch.setattr(experimental_preocr, "_run_worker", fake_worker)
    monkeypatch.setattr(sys, "argv", [
        "experimental_preocr.py", str(source), str(target),
        "--mode", "canvas-structure",
        "--paddle-python", sys.executable,
    ])
    experimental_preocr.main()
    entry = json.loads((target / "manifest.json").read_text())["pages"][0]
    assert entry["canvas_status"] == "candidate"
    assert entry["content_box_space"] == "canvas"
    assert entry["layout_hypothesis"] == "one_or_unknown"
    canvas = cv2.imread(str(target / entry["preprocess_image"]))
    result = cv2.imread(str(target / entry["candidate"]))
    assert canvas is not None
    assert result is not None
    x0, y0, x1, y1 = entry["content_box"]
    assert np.array_equal(result, canvas[y0:y1, x0:x1])
    assert entry["preprocess_image_sha256"] == hashlib.sha256(
        (target / entry["preprocess_image"]).read_bytes(),
    ).hexdigest()
    saved_evidence = json.loads((target / entry["layout_evidence"]).read_text())
    assert saved_evidence["layout"][0]["score"] is None
    assert saved_evidence["layout"][1]["score"] == 0.87
    figure, = entry["figure_candidates"]
    assert figure["score"] == 0.87
    a, b, c, d = figure["bbox"]
    figure_file = target / figure["path"]
    assert figure["sha256"] == hashlib.sha256(figure_file.read_bytes()).hexdigest()
    figure_image = cv2.imread(str(figure_file))
    assert figure_image is not None
    assert np.array_equal(figure_image, canvas[b:d, a:c])
    corners = np.array([[[0.0, 0.0]]], dtype=np.float32)
    transformed = cv2.perspectiveTransform(corners, np.array(entry["canvas_to_source"]))
    assert np.allclose(transformed[0, 0], entry["screen_quad"][0], atol=0.01)
    assert hashlib.sha256(original.read_bytes()).hexdigest() == original_hash


def test_canvas_cli_keeps_canvas_when_selected_body_would_be_cut(
    tmp_path: Path, display_photo: NDArray[np.uint8], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """候选裁框截断主要图像时记录冲突并改用完整画布。"""
    source = tmp_path / "source"
    source.mkdir()
    assert cv2.imwrite(str(source / "page.png"), display_photo)
    target = tmp_path / "output"

    def fake_worker(
        command: list[str], env: dict[str, str], *, managed_group: bool,
    ) -> None:
        assert not managed_group
        stage = Path(command[2]) / "page.png"
        image = cv2.imread(str(stage))
        assert image is not None
        height, width = image.shape[:2]
        evidence = {
            "input_sha256": hashlib.sha256(stage.read_bytes()).hexdigest(),
            "layout": [{"bbox": [width // 4, height // 4, width * 3 // 5,
                                  height * 3 // 4], "label": "image", "score": 0.9}],
            "guard_layout": [], "lines": [],
        }
        temp = Path(command[3])
        (temp / "page.json").write_text(json.dumps(evidence))
        runtime = temp / "runtime"
        runtime.mkdir()
        (runtime / "metadata.json").write_text(json.dumps({
            "python": "test", "opencv": "test", "device": "cpu",
            "distributions": {}, "model_sha256": {},
        }))

    def fake_crop(
        image: NDArray[np.uint8], layout: list[LayoutRegion], lines: list[TextLine],
        *, canvas_stage: bool = False,
    ) -> StructureCropDecision:
        del layout, lines, canvas_stage
        height, width = image.shape[:2]
        return StructureCropDecision((0, 0, width // 2, height), "candidate", None)

    monkeypatch.setattr(experimental_preocr, "_run_worker", fake_worker)
    monkeypatch.setattr(experimental_preocr, "propose_structure_crop", fake_crop)
    monkeypatch.setattr(sys, "argv", [
        "experimental_preocr.py", str(source), str(target),
        "--mode", "canvas-structure", "--paddle-python", sys.executable,
    ])
    experimental_preocr.main()
    entry = json.loads((target / "manifest.json").read_text())["pages"][0]
    assert entry["decision_reason"] == "crop_guard_keep_canvas"
    assert entry["content_box"] is None
    assert entry["proposed_content_box"] is not None
    assert entry["crop_guard_conflicts"][0]["code"] == "crop_clips_layout"
    candidate = cv2.imread(str(target / entry["candidate"]))
    canvas = cv2.imread(str(target / entry["preprocess_image"]))
    assert candidate is not None
    assert canvas is not None
    assert np.array_equal(candidate, canvas)
