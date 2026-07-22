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

"""UVDoc 离线评估器的轻量预处理测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest
from PIL import Image


def _load_evaluator_module() -> ModuleType:
    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    module_path = scripts_dir / "evaluate_doc_unwarping.py"
    spec = importlib.util.spec_from_file_location(
        "docrestore_test_evaluate_doc_unwarping",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 evaluate_doc_unwarping.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(scripts_dir))
    # 注册到 sys.modules，pydantic 才能在 model_validate 时解析
    # ``from __future__ import annotations`` 下 Path 等前向引用。
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(scripts_dir))
    return module


def test_candidate_padding_preserves_pixels_and_uses_border_background(
    tmp_path: Path,
) -> None:
    """候选补边必须无损保留正文像素，并使用输入边缘的稳健背景色。"""
    module = _load_evaluator_module()
    background = np.array([240, 242, 244], dtype=np.uint8)
    pixels = np.broadcast_to(background, (8, 10, 3)).copy()
    pixels[2:6, 3:7] = np.array([30, 50, 70], dtype=np.uint8)
    input_path = tmp_path / "input.png"
    Image.fromarray(pixels).save(input_path, format="PNG")

    padded_path = module._prepare_candidate_input(
        input_path,
        tmp_path / "page",
        padding_ratio=0.10,
    )

    with Image.open(padded_path) as padded_image:
        padded = np.asarray(padded_image.convert("RGB"), dtype=np.uint8)
    assert padded.shape == (10, 12, 3)
    assert np.array_equal(padded[1:9, 1:11], pixels)
    assert np.array_equal(padded[0, 0], background)


def test_zero_candidate_padding_reuses_original_input(tmp_path: Path) -> None:
    """关闭补边时不得重编码输入或创建伪候选文件。"""
    module = _load_evaluator_module()
    input_path = tmp_path / "input.jpg"
    input_path.write_bytes(b"not-decoded-when-padding-is-disabled")

    prepared = module._prepare_candidate_input(
        input_path,
        tmp_path / "page",
        padding_ratio=0.0,
    )

    assert prepared == input_path
    assert not (tmp_path / "page").exists()


def test_candidate_paths_soft_degrades_on_missing_coordinate_space(
    tmp_path: Path,
) -> None:
    """旧响应缺坐标空间时不猜测，软降级为 None。"""
    module = _load_evaluator_module()
    ocr_dir = tmp_path / "ocr"
    ocr_dir.mkdir()
    (ocr_dir / "result.mmd").write_text("正文行", encoding="utf-8")

    output_dir, result_markdown, coordinate_image = module._candidate_paths({
        "ocr_dir": str(ocr_dir),
        "coordinate_image_path": "",
    })

    assert output_dir == ocr_dir.resolve()
    assert result_markdown == (ocr_dir / "result.mmd").resolve()
    assert coordinate_image is None


def test_candidate_paths_returns_derived_coordinate_image(
    tmp_path: Path,
) -> None:
    """derived 空间只使用 OCR 目录内的派生图。"""
    module = _load_evaluator_module()
    ocr_dir = tmp_path / "ocr"
    ocr_dir.mkdir()
    (ocr_dir / "result.mmd").write_text("正文行", encoding="utf-8")
    coordinate = ocr_dir / "coordinate.png"
    coordinate.write_bytes(b"fake-png")

    _, _, coordinate_image = module._candidate_paths({
        "ocr_dir": str(ocr_dir),
        "coordinate_space": "derived",
        "coordinate_image_path": str(coordinate),
    })

    assert coordinate_image == coordinate.resolve()


def test_candidate_paths_input_space_reuses_candidate_input(
    tmp_path: Path,
) -> None:
    """input 空间复用本轮 OCR 输入，不要求重复坐标 PNG。"""
    module = _load_evaluator_module()
    ocr_dir = tmp_path / "ocr"
    ocr_dir.mkdir()
    (ocr_dir / "result.mmd").write_text("正文行", encoding="utf-8")
    candidate_input = tmp_path / "candidate.png"
    candidate_input.write_bytes(b"candidate-input")

    _, _, coordinate_image = module._candidate_paths(
        {
            "ocr_dir": str(ocr_dir),
            "coordinate_space": "input",
            # input 空间不应信任 worker 另行声明的图路径。
            "coordinate_image_path": str(ocr_dir / "stale.png"),
        },
        candidate_input=candidate_input,
    )

    assert coordinate_image == candidate_input.resolve()


@pytest.mark.parametrize("coordinate_space", [None, "future-space", 42])
def test_candidate_paths_unknown_space_does_not_guess_from_path(
    tmp_path: Path,
    coordinate_space: object,
) -> None:
    """未知/缺失空间即使带有可用路径也不猜测，避免错位。"""
    module = _load_evaluator_module()
    ocr_dir = tmp_path / "ocr"
    ocr_dir.mkdir()
    (ocr_dir / "result.mmd").write_text("正文行", encoding="utf-8")
    coordinate = ocr_dir / "coordinate.png"
    coordinate.write_bytes(b"fake-png")
    response: dict[str, object] = {
        "ocr_dir": str(ocr_dir),
        "coordinate_image_path": str(coordinate),
    }
    if coordinate_space is not None:
        response["coordinate_space"] = coordinate_space

    _, _, coordinate_image = module._candidate_paths(response)

    assert coordinate_image is None


def test_run_candidate_input_space_does_not_report_degradation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """input 空间有本轮输入可审计，不应打印几何降级。"""
    module = _load_evaluator_module()
    candidate_input = tmp_path / "candidate.png"
    candidate_input.write_bytes(b"candidate-input")
    output_root = tmp_path / "run" / "baseline"
    ocr_dir = output_root / "candidate_OCR"
    ocr_dir.mkdir(parents=True)
    raw_text = "正文行"
    (ocr_dir / "result.mmd").write_text(raw_text, encoding="utf-8")

    class _FakeWorker:
        def handle_ocr(self, *_args: object, **_kwargs: object) -> dict[str, object]:
            return {
                "ok": True,
                "raw_text": raw_text,
                "ocr_dir": str(ocr_dir),
                "coordinate_space": "input",
                "quality_evidence": {"width": 1},
            }

    run, _ = module._run_candidate(
        _FakeWorker(),
        candidate_input,
        output_root,
        mode="baseline",
        use_doc_unwarping=False,
    )

    assert run.coordinate_image == candidate_input.resolve()
    assert "[degrade]" not in capsys.readouterr().err


def test_candidate_paths_still_requires_ocr_dir() -> None:
    """OCR 输出目录缺失是真错误，仍然抛出。"""
    module = _load_evaluator_module()
    with pytest.raises(RuntimeError):
        module._candidate_paths({
            "ocr_dir": "",
            "coordinate_image_path": "",
        })


def test_main_isolates_failing_page_and_still_writes_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任一页评估抛错必须被隔离，且整轮聚合结果仍写盘并透出失败页。"""
    module = _load_evaluator_module()
    images: list[Path] = []
    for index in range(2):
        image_path = tmp_path / f"img{index}.png"
        Image.fromarray(
            np.zeros((4, 4, 3), dtype=np.uint8),
        ).save(image_path, format="PNG")
        images.append(image_path)
    output_dir = tmp_path / "run"

    class _FakeWorker:
        def handle_initialize(self, **_kwargs: object) -> dict[str, object]:
            return {"ok": True, "runtime_versions": {"paddle": "test"}}

        def handle_shutdown(self) -> dict[str, object]:
            return {"ok": True}

    def _raise_page(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("坏页")

    monkeypatch.setattr(module, "Worker", _FakeWorker)
    monkeypatch.setattr(module, "_evaluate_page", _raise_page)
    monkeypatch.setattr(sys, "argv", [
        "evaluate_doc_unwarping.py",
        "--output",
        str(output_dir),
        "--no-content-crop",
        "--images",
        *[str(image) for image in images],
    ])

    module.main()

    summary_path = output_dir / "summary.json"
    report_path = output_dir / "report.md"
    assert summary_path.is_file()
    assert report_path.is_file()

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["page_count"] == 0
    assert summary["failed_page_count"] == 2
    assert len(summary["failed_pages"]) == 2
    assert summary["failed_pages"][0]["error"].startswith("RuntimeError")
    assert "失败页" in report_path.read_text(encoding="utf-8")
