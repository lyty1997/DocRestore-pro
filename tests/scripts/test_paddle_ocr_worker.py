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

"""PaddleOCR worker 轻量单测。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import types
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import numpy as np


def _load_worker_module() -> ModuleType:
    module_path = (
        Path(__file__).resolve().parents[2] / "scripts" / "paddle_ocr_worker.py"
    )
    spec = importlib.util.spec_from_file_location(
        "docrestore_test_paddle_ocr_worker", module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 paddle_ocr_worker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_basic_initialize_passes_cpu_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CPU profile 到 worker 后必须传给 PaddleOCR(device="cpu")。"""
    captured: dict[str, object] = {}

    class FakePaddleOCR:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    class FakePaddleOCRModule(types.ModuleType):
        PaddleOCR: type[FakePaddleOCR]

    fake_paddleocr = FakePaddleOCRModule("paddleocr")
    fake_paddleocr.PaddleOCR = FakePaddleOCR
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")

    module = _load_worker_module()
    worker = module.Worker()

    response = worker.handle_initialize(
        pipeline="basic", device="cpu", cpu_threads=10,
    )

    assert response == {"ok": True}
    assert captured["device"] == "cpu"
    assert captured["enable_mkldnn"] is False
    assert captured["mkldnn_cache_capacity"] == 0
    assert captured["cpu_threads"] == 10
    assert captured["use_doc_orientation_classify"] is False
    assert captured["use_doc_unwarping"] is False
    assert captured["use_textline_orientation"] is False
    assert captured["text_det_box_thresh"] == 0.3
    os_environ = os.environ
    assert os_environ["CUDA_VISIBLE_DEVICES"] == ""
    assert os_environ["FLAGS_use_mkldnn"] == "0"
    assert os_environ["FLAGS_enable_mkldnn"] == "0"
    assert os_environ["FLAGS_use_onednn"] == "0"
    assert os_environ["OMP_NUM_THREADS"] == "10"
    assert os_environ["MKL_NUM_THREADS"] == "10"


@pytest.mark.parametrize("device", ["cpu", "gpu"])
def test_structure_initialize_uses_same_content_tuned_detector_on_both_devices(
    monkeypatch: pytest.MonkeyPatch,
    device: str,
) -> None:
    """structure 的 CPU/GPU 必须共享内容级验收通过的 detector 参数。"""
    captured: dict[str, object] = {}

    class FakePPStructureV3:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    class FakePaddleOCRModule(types.ModuleType):
        PPStructureV3: type[FakePPStructureV3]

    fake_paddleocr = FakePaddleOCRModule("paddleocr")
    fake_paddleocr.PPStructureV3 = FakePPStructureV3
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)

    module = _load_worker_module()
    worker = module.Worker()
    response = worker.handle_initialize(
        pipeline="structure",
        device=device,
        cpu_threads=6,
    )

    assert response == {"ok": True}
    assert captured["device"] == device
    assert captured["text_det_thresh"] == 0.4
    assert captured["text_det_box_thresh"] == 0.3
    assert captured["text_det_unclip_ratio"] == 1.1
    assert captured["text_det_limit_side_len"] == 3072
    assert captured["text_det_limit_type"] == "max"
    if device == "cpu":
        assert captured["enable_mkldnn"] is False
        assert captured["cpu_threads"] == 6


def test_cpu_ocr_skips_cuda_cache_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """CPU profile OCR 完成后不 import torch / 清理 CUDA cache。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"

    class FakePipeline:
        def predict(self, image_path: str) -> list[object]:
            del image_path
            return [types.SimpleNamespace(json={"res": {}})]

    called = {"clear": False}

    def fake_clear_gpu_cache() -> None:
        called["clear"] = True

    worker._pipeline = FakePipeline()
    worker._pipeline_kind = "basic"
    monkeypatch.setattr(worker, "_clear_gpu_cache", fake_clear_gpu_cache)
    monkeypatch.setattr(worker, "_extract_text_lines", lambda result: [])
    monkeypatch.setattr(worker, "_get_image_size", lambda path: (10, 20))

    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")

    response: dict[str, Any] = worker.handle_ocr(str(image_path), str(tmp_path))

    assert response["ok"] is True
    assert called["clear"] is False
    assert "coordinate_image_path" not in response
    assert not (tmp_path / "page_OCR" / "coordinate_image.png").exists()
    assert not (tmp_path / "page_OCR" / "coordinates.json").exists()


@pytest.mark.parametrize("pipeline_kind", ["structure", "vl"])
def test_layout_pipeline_persists_uvdoc_coordinate_artifacts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pipeline_kind: str,
) -> None:
    """structure/VL 必须返回 bbox 所属的 UVDoc 无损坐标图。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = pipeline_kind
    worker._geometry_cache_fingerprint = "test-fingerprint"

    coordinate_image = np.arange(7 * 11 * 3, dtype=np.uint8).reshape(
        (7, 11, 3),
    )
    coordinate = {
        "label": "text",
        "bbox": [1, 2, 9, 6],
        "text": "坐标真相源",
    }

    class FakeResult(dict[str, object]):
        text = "坐标真相源"

        @property
        def json(self) -> dict[str, object]:
            return {
                "res": {
                    "parsing_res_list": [{
                        "block_label": "text",
                        "block_bbox": [1, 2, 9, 6],
                        "block_content": "坐标真相源",
                    }],
                },
            }

        def save_to_markdown(self, save_path: str) -> None:
            Path(save_path, "page.md").write_text(
                self.text,
                encoding="utf-8",
            )

    predict_args: dict[str, object] = {}

    class FakePipeline:
        def predict(
            self,
            image_path: str,
            **kwargs: object,
        ) -> list[FakeResult]:
            del image_path
            predict_args.update(kwargs)
            return [FakeResult({
                "doc_preprocessor_res": {
                    "output_img": coordinate_image,
                },
            })]

    worker._pipeline = FakePipeline()
    monkeypatch.setattr(worker, "_get_image_size", lambda path: (99, 88))
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
        use_doc_unwarping=False,
    )

    ocr_dir = tmp_path / "page_OCR"
    saved_image = ocr_dir / "coordinate_image.png"
    manifest_path = ocr_dir / "coordinates.json"
    assert response["ok"] is True
    assert response["image_size"] == [11, 7]
    assert response["coordinates"] == [coordinate]
    assert response["coordinate_image_path"] == str(saved_image.resolve())
    assert predict_args == {"use_doc_unwarping": False}
    assert saved_image.exists()
    assert manifest_path.exists()
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == {
        "image_size": [11, 7],
        "coordinate_image": "coordinate_image.png",
        "fingerprint": "test-fingerprint",
        "result_sha256": hashlib.sha256(
            "坐标真相源".encode(),
        ).hexdigest(),
        "coordinates": [coordinate],
    }

    import cv2

    restored = cv2.imread(str(saved_image), cv2.IMREAD_UNCHANGED)
    assert restored is not None
    assert np.array_equal(restored, coordinate_image)


@pytest.mark.parametrize(
    "failure_stage",
    ["image", "manifest", "manifest_commit"],
)
def test_layout_pipeline_drops_coordinates_when_artifact_save_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure_stage: str,
) -> None:
    """任一几何产物写盘失败均不得返回 bbox 或残留旧缓存。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = "structure"

    class FakeResult(dict[str, object]):
        text = "正文仍可用"

        @property
        def json(self) -> dict[str, object]:
            return {
                "res": {
                    "parsing_res_list": [{
                        "block_label": "text",
                        "block_bbox": [1, 2, 9, 6],
                        "block_content": "不得返回",
                    }],
                },
            }

        def save_to_markdown(self, save_path: str) -> None:
            Path(save_path, "page.md").write_text(
                self.text,
                encoding="utf-8",
            )

    class FakePipeline:
        def predict(self, image_path: str) -> list[FakeResult]:
            del image_path
            return [FakeResult({
                "doc_preprocessor_res": {
                    "output_img": np.zeros((7, 11, 3), dtype=np.uint8),
                },
            })]

    worker._pipeline = FakePipeline()
    monkeypatch.setattr(worker, "_get_image_size", lambda path: (99, 88))
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")
    ocr_dir = tmp_path / "page_OCR"
    ocr_dir.mkdir()
    (ocr_dir / "coordinate_image.png").write_bytes(b"stale")
    (ocr_dir / "coordinates.json").write_text("{}", encoding="utf-8")

    import cv2

    if failure_stage == "image":
        monkeypatch.setattr(cv2, "imwrite", lambda path, image: False)
    elif failure_stage == "manifest":
        original_write_text = Path.write_text

        def fail_manifest_write(
            path: Path,
            data: str,
            encoding: str | None = None,
            errors: str | None = None,
            newline: str | None = None,
        ) -> int:
            if path.name == ".coordinates.tmp.json":
                raise OSError("模拟 coordinates.json 写盘失败")
            return original_write_text(
                path,
                data,
                encoding=encoding,
                errors=errors,
                newline=newline,
            )

        monkeypatch.setattr(Path, "write_text", fail_manifest_write)
    else:
        original_replace = Path.replace

        def fail_manifest_commit(path: Path, target: Path) -> Path:
            if path.name == ".coordinates.tmp.json":
                raise OSError("模拟 manifest 最终提交中断")
            return original_replace(path, target)

        monkeypatch.setattr(Path, "replace", fail_manifest_commit)

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
    )

    assert response["ok"] is True
    assert response["raw_text"] == "正文仍可用"
    assert response["image_size"] == [99, 88]
    assert response["coordinates"] == []
    assert response["coordinate_image_path"] == ""
    assert not (ocr_dir / "coordinate_image.png").exists()
    assert not (ocr_dir / "coordinates.json").exists()


def test_stale_geometry_cleanup_failure_stops_before_inference(
    tmp_path: Path,
) -> None:
    """旧 geometry 无法删除时必须 fail-loud，不能生成新正文配旧 bbox。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._pipeline_kind = "structure"
    predict_called = False

    class FakePipeline:
        def predict(self, image_path: str) -> list[object]:
            nonlocal predict_called
            del image_path
            predict_called = True
            return []

    worker._pipeline = FakePipeline()
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")
    stale_path = tmp_path / "page_OCR" / "coordinate_image.png"
    stale_path.mkdir(parents=True)

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
    )

    assert response["ok"] is False
    assert "无法清理旧坐标产物" in str(response["error"])
    assert predict_called is False
    assert stale_path.is_dir()
