# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""实验前处理的行为与不应误伤的反例。"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from numpy.typing import NDArray

from docrestore.models import LayoutRegion, TextLine
from docrestore.processing.preocr_experiment import (
    apply_screen_proposal,
    blank_navigation_boxes,
    detect_bright_quad,
    detect_navigation_boxes,
)


@pytest.fixture
def display_photo() -> NDArray[np.uint8]:
    """模拟文档前景、深色标题栏及设备外部，不携带真实资料。"""
    image = np.full((750, 1000, 3), 25, dtype=np.uint8)
    cv2.fillConvexPoly(
        image, np.array([[25, 150], [975, 110], [985, 630], [15, 620]]),
        (220, 220, 220),
    )
    for y in range(205, 560, 45):
        cv2.rectangle(image, (350, y), (720, y + 5), (40, 40, 40), -1)
    return image


def test_bright_quad_candidate_preserves_center_and_does_not_change_source(
    display_photo: NDArray[np.uint8],
) -> None:
    original = display_photo.copy()
    proposal = detect_bright_quad(display_photo)
    assert proposal is not None
    rect = apply_screen_proposal(display_photo, proposal, perspective=False)
    warped = apply_screen_proposal(display_photo, proposal, perspective=True)
    assert rect.shape[0] < display_photo.shape[0]
    assert warped.shape[0] < display_photo.shape[0]
    assert np.array_equal(display_photo, original)
    assert np.count_nonzero(cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY) < 80) > 1000


def test_no_candidate_for_tightly_cropped_document() -> None:
    page = np.full((700, 1000, 3), 230, dtype=np.uint8)
    cv2.line(page, (30, 40), (900, 40), (0, 0, 0), 4)
    assert detect_bright_quad(page) is None


def _menu_lines() -> list[TextLine]:
    texts = ["Search", "Home", "Contents", "Section A", "Section B", "Section C"]
    return [TextLine((45, 100 + i * 42, 200, 125 + i * 42), text, 0.98)
            for i, text in enumerate(texts)]


def test_navigation_requires_controls_and_does_not_mask_main_content() -> None:
    image = np.full((800, 1000, 3), 220, dtype=np.uint8)
    lines = _menu_lines()
    for line in lines:
        x0, y0, x1, y1 = line.bbox
        image[y0:y1, x0:x1] = 0
    anchor = LayoutRegion((350, 80, 920, 500), "text", "正文")
    boxes = detect_navigation_boxes((1000, 800), lines, [anchor])
    assert set(boxes) == {line.bbox for line in lines}
    output = blank_navigation_boxes(image, boxes)
    assert np.array_equal(image[:, 350:], output[:, 350:])
    assert np.count_nonzero(output[:, :220] < 20) < np.count_nonzero(
        image[:, :220] < 20,
    )


def test_sparse_labels_and_overlapping_figure_are_not_auto_removed() -> None:
    lines = _menu_lines()
    anchor = LayoutRegion((350, 80, 920, 500), "text", "正文")
    assert detect_navigation_boxes((1000, 800), lines[3:], [anchor]) == []
    figure = LayoutRegion((10, 70, 950, 500), "image", "")
    assert detect_navigation_boxes((1000, 800), lines, [figure]) == []


def test_invalid_mask_box_raises_instead_of_altering_other_pixels() -> None:
    image = np.zeros((30, 30, 3), dtype=np.uint8)
    with pytest.raises(ValueError, match="候选文字框超出输入图"):
        blank_navigation_boxes(image, [(-1, 3, 20, 20)])


def test_screen_cli_keeps_source_and_binds_candidate(
    tmp_path: Path, display_photo: NDArray[np.uint8],
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    original = source / "page.JPG"
    assert cv2.imwrite(str(original), display_photo)
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    output = tmp_path / "candidate"
    backend = Path(__file__).resolve().parents[2] / "backend"
    env = {**os.environ, "PYTHONPATH": str(backend)}
    command = [
        sys.executable, "scripts/experimental_preocr.py", str(source), str(output),
        "--mode", "screen",
    ]
    subprocess.run(command, check=True, env=env, capture_output=True, text=True)  # noqa: S603
    data = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    record = data["pages"][0]
    assert record["screen_quad"] is not None
    assert record["source_sha256"] == before
    assert before == hashlib.sha256(original.read_bytes()).hexdigest()
    assert record["candidate_sha256"] == hashlib.sha256(
        (output / record["candidate"]).read_bytes(),
    ).hexdigest()
    repeated = subprocess.run(command, env=env, capture_output=True, text=True)  # noqa: S603
    assert repeated.returncode != 0
    nested = command.copy()
    nested[3] = str(source / "nested")
    nested_result = subprocess.run(nested, env=env, capture_output=True, text=True)  # noqa: S603
    assert nested_result.returncode != 0


def test_worker_rejects_a_missing_parent_before_loading_models(tmp_path: Path) -> None:
    command = [
        sys.executable, "scripts/experimental_preocr_worker.py", str(tmp_path),
        str(tmp_path), "--model-root", str(tmp_path), "--parent-pid", "0",
    ]
    result = subprocess.run(command, capture_output=True, text=True)  # noqa: S603
    assert result.returncode != 0
    assert "父进程已退出" in result.stderr
