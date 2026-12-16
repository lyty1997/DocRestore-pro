# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""PaddleOCR worker 轻量单测。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import types
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import numpy as np


class _FakePaddleXInferenceModule(types.ModuleType):
    """带类型声明的 PaddleX inference 假模块。"""

    load_pipeline_config: Callable[[str], dict[str, object]]


class _FakePaddleXModule(types.ModuleType):
    """带类型声明的 PaddleX 顶层假模块。"""

    __version__: str
    inference: _FakePaddleXInferenceModule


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


def test_get_image_size_matches_opencv_exif_orientation(
    tmp_path: Path,
) -> None:
    """手机 EXIF 旋转图尺寸须与主进程 IMREAD_COLOR 口径一致。"""
    import cv2
    from PIL import Image

    image_path = tmp_path / "orientation-6.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (80, 40), "white").save(image_path, exif=exif)
    decoded = cv2.imdecode(
        np.frombuffer(image_path.read_bytes(), dtype=np.uint8),
        cv2.IMREAD_COLOR,
    )
    assert decoded is not None
    expected = (int(decoded.shape[1]), int(decoded.shape[0]))
    assert expected == (40, 80)

    module = _load_worker_module()
    assert module.Worker._get_image_size(image_path) == expected


def _install_fake_paddlex(
    monkeypatch: pytest.MonkeyPatch,
    pipeline_config: dict[str, object],
) -> None:
    """安装只暴露 load_pipeline_config 的最小 PaddleX 假模块。"""
    def load_pipeline_config(name: str) -> dict[str, object]:
        return {
            **pipeline_config,
            "pipeline_name": name,
        }

    fake_paddlex = _FakePaddleXModule("paddlex")
    fake_paddlex.__version__ = "3.7.2"
    fake_inference = _FakePaddleXInferenceModule("paddlex.inference")
    fake_inference.load_pipeline_config = load_pipeline_config
    fake_paddlex.inference = fake_inference
    monkeypatch.setitem(sys.modules, "paddlex", fake_paddlex)
    monkeypatch.setitem(sys.modules, "paddlex.inference", fake_inference)


def test_extract_quality_evidence_projects_structure_line_fields() -> None:
    """候选择优证据保留逐行数组，忽略 layout 等无关大字段。"""
    module = _load_worker_module()
    result: dict[str, object] = {
        "res": {
            "width": 1200,
            "height": 1600,
            "overall_ocr_res": {
                "rec_boxes": [[10, 20, 110, 50]],
                "rec_polys": [[[10, 20], [110, 20], [110, 50], [10, 50]]],
                "rec_texts": ["正文"],
                "rec_scores": [0.97],
                "dt_polys": [["不应复制"]],
            },
            "layout_det_res": {"large": "不应复制"},
        },
    }

    evidence = module._extract_quality_evidence(result)

    assert evidence == {
        "width": 1200,
        "height": 1600,
        "overall_ocr_res": {
            "rec_boxes": [[10, 20, 110, 50]],
            "rec_polys": [[[10, 20], [110, 20], [110, 50], [10, 50]]],
            "rec_texts": ["正文"],
            "rec_scores": [0.97],
        },
    }


def test_extract_quality_evidence_does_not_hide_malformed_arrays() -> None:
    """数组存在但错位时原样交给严格选择器，不能静默删坏行。"""
    module = _load_worker_module()
    malformed: dict[str, object] = {
        "width": 100,
        "height": 200,
        "overall_ocr_res": {
            "rec_boxes": [[0, 0, 10, 10]],
            "rec_polys": [],
            "rec_texts": ["正文"],
            "rec_scores": [float("nan")],
        },
    }

    evidence = module._extract_quality_evidence(malformed)

    assert isinstance(evidence, dict)
    overall = evidence["overall_ocr_res"]
    assert isinstance(overall, dict)
    assert overall["rec_polys"] == []
    scores = overall["rec_scores"]
    assert isinstance(scores, list)
    assert len(scores) == 1
    assert np.isnan(scores[0])


def test_extract_quality_evidence_marks_missing_required_field_unavailable() -> None:
    """缺字段不能伪造成空证据。"""
    module = _load_worker_module()

    evidence = module._extract_quality_evidence({
        "width": 100,
        "height": 200,
        "overall_ocr_res": {
            "rec_boxes": [],
            "rec_polys": [],
            "rec_texts": [],
        },
    })

    assert evidence is None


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
        __version__: str

    fake_paddleocr = FakePaddleOCRModule("paddleocr")
    fake_paddleocr.PaddleOCR = FakePaddleOCR
    fake_paddleocr.__version__ = "3.7.0"
    fake_paddlex = _FakePaddleXModule("paddlex")
    fake_paddlex.__version__ = "3.7.2"
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)
    monkeypatch.setitem(sys.modules, "paddlex", fake_paddlex)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")

    module = _load_worker_module()
    versions = {
        "paddleocr": "3.7.0",
        "paddlex": "3.7.2",
        "paddlepaddle": "3.3.0",
    }
    monkeypatch.setattr(module, "_runtime_ocr_versions", lambda: versions)
    worker = module.Worker()

    response = worker.handle_initialize(
        pipeline="basic",
        device="cpu",
        cpu_threads=10,
        geometry_cache_fingerprint="basic-config",
    )

    final_fingerprint = module._finalize_geometry_cache_fingerprint(
        "basic-config",
        versions,
        pipeline="basic",
    )
    assert response == {
        "ok": True,
        "geometry_cache_fingerprint": final_fingerprint,
        "runtime_versions": versions,
    }
    assert worker._geometry_cache_fingerprint == final_fingerprint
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
            enabled = bool(kwargs["use_doc_unwarping"])
            self.paddlex_pipeline = types.SimpleNamespace(
                use_doc_preprocessor=enabled,
                doc_preprocessor_pipeline=types.SimpleNamespace(
                    use_doc_unwarping=enabled,
                ),
            )

    class FakePaddleOCRModule(types.ModuleType):
        PPStructureV3: type[FakePPStructureV3]

    fake_paddleocr = FakePaddleOCRModule("paddleocr")
    fake_paddleocr.PPStructureV3 = FakePPStructureV3
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)
    _install_fake_paddlex(monkeypatch, {"preserved": "value"})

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
    assert captured["use_doc_orientation_classify"] is False
    assert captured["use_doc_unwarping"] is False
    paddlex_config = captured["paddlex_config"]
    assert isinstance(paddlex_config, dict)
    assert paddlex_config["preserved"] == "value"
    assert paddlex_config["use_doc_preprocessor"] is False
    assert paddlex_config["use_doc_orientation_classify"] is False
    assert paddlex_config["use_doc_unwarping"] is False
    if device == "cpu":
        assert captured["enable_mkldnn"] is False
        assert captured["cpu_threads"] == 6


def test_structure_unwarping_enables_only_uvdoc_in_flat_paddlex_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """structure 开启去畸变时仍固定关闭方向分类，并真正加载 UVDoc。"""
    captured: dict[str, object] = {}

    class FakePPStructureV3:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)
            enabled = bool(kwargs["use_doc_unwarping"])
            self.paddlex_pipeline = types.SimpleNamespace(
                use_doc_preprocessor=enabled,
                doc_preprocessor_pipeline=types.SimpleNamespace(
                    use_doc_unwarping=enabled,
                ),
            )

    class FakePaddleOCRModule(types.ModuleType):
        PPStructureV3: type[FakePPStructureV3]

    fake_paddleocr = FakePaddleOCRModule("paddleocr")
    fake_paddleocr.PPStructureV3 = FakePPStructureV3
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)
    _install_fake_paddlex(monkeypatch, {})

    module = _load_worker_module()
    response = module.Worker().handle_initialize(
        pipeline="structure",
        paddle_use_doc_unwarping=True,
    )

    assert response == {"ok": True}
    assert captured["use_doc_orientation_classify"] is False
    assert captured["use_doc_unwarping"] is True
    paddlex_config = captured["paddlex_config"]
    assert isinstance(paddlex_config, dict)
    assert paddlex_config["use_doc_preprocessor"] is True
    assert paddlex_config["use_doc_orientation_classify"] is False
    assert paddlex_config["use_doc_unwarping"] is True


def test_vl_initialize_explicitly_controls_doc_preprocessor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """VL 构造期必须显式固定方向分类，并透传统一去畸变开关。"""
    captured: dict[str, object] = {}

    class FakePaddleOCRVL:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)
            enabled = bool(kwargs["use_doc_unwarping"])
            self.paddlex_pipeline = types.SimpleNamespace(
                use_doc_preprocessor=enabled,
                doc_preprocessor_pipeline=types.SimpleNamespace(
                    use_doc_unwarping=enabled,
                ),
            )

    class FakePaddleOCRModule(types.ModuleType):
        PaddleOCRVL: type[FakePaddleOCRVL]

    fake_paddleocr = FakePaddleOCRModule("paddleocr")
    fake_paddleocr.PaddleOCRVL = FakePaddleOCRVL
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)

    module = _load_worker_module()
    response = module.Worker().handle_initialize(
        pipeline="vl",
        server_url="http://127.0.0.1:8000/v1",
        server_model_name="vl-model",
        paddle_use_doc_unwarping=True,
    )

    assert response == {"ok": True}
    assert captured["use_doc_orientation_classify"] is False
    assert captured["use_doc_unwarping"] is True
    assert captured["vl_rec_backend"] == "vllm-server"


@pytest.mark.parametrize(
    ("actual_preprocessor", "actual_unwarping"),
    [(False, False), (True, False)],
)
def test_structure_runtime_mismatch_closes_pipeline_and_fails_loud(
    monkeypatch: pytest.MonkeyPatch,
    actual_preprocessor: bool,
    actual_unwarping: bool,
) -> None:
    """PaddleX 忽略配置或默认漂移时不得保留半初始化 pipeline。"""
    closed = {"value": False}

    class FakePPStructureV3:
        def __init__(self, **kwargs: object) -> None:
            del kwargs
            self.paddlex_pipeline = types.SimpleNamespace(
                use_doc_preprocessor=actual_preprocessor,
                doc_preprocessor_pipeline=types.SimpleNamespace(
                    use_doc_unwarping=actual_unwarping,
                ),
            )

        def close(self) -> None:
            closed["value"] = True

    class FakePaddleOCRModule(types.ModuleType):
        PPStructureV3: type[FakePPStructureV3]

    fake_paddleocr = FakePaddleOCRModule("paddleocr")
    fake_paddleocr.PPStructureV3 = FakePPStructureV3
    monkeypatch.setitem(sys.modules, "paddleocr", fake_paddleocr)
    _install_fake_paddlex(monkeypatch, {})
    module = _load_worker_module()
    worker = module.Worker()

    response = worker.handle_initialize(
        pipeline="structure",
        paddle_use_doc_unwarping=True,
    )

    assert response["ok"] is False
    assert "运行态" in str(response["error"])
    assert closed["value"] is True
    assert worker._pipeline is None


def test_basic_initialize_rejects_doc_unwarping() -> None:
    """basic 没有对应几何契约，开启去畸变必须 fail-loud。"""
    module = _load_worker_module()

    response = module.Worker().handle_initialize(
        pipeline="basic",
        paddle_use_doc_unwarping=True,
    )

    assert response["ok"] is False
    assert "basic pipeline" in str(response["error"])


def test_geometry_fingerprint_handshake_includes_runtime_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 最终指纹必须混入三项真实运行时版本。"""
    module = _load_worker_module()
    versions = {
        "paddleocr": "3.7.0",
        "paddlex": "3.7.2",
        "paddlepaddle": "3.3.0",
    }
    monkeypatch.setattr(module, "_runtime_ocr_versions", lambda: versions)
    worker = module.Worker()

    response = worker._initialize_success(
        "config-fingerprint",
        use_doc_unwarping=False,
    )

    expected = module._finalize_geometry_cache_fingerprint(
        "config-fingerprint",
        versions,
        pipeline="vl",
    )
    assert response == {
        "ok": True,
        "geometry_cache_fingerprint": expected,
        "runtime_versions": versions,
    }
    assert worker._geometry_cache_fingerprint == expected


def test_cpu_ocr_skips_cuda_cache_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """CPU profile OCR 完成后不 import torch / 清理 CUDA cache。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._geometry_cache_fingerprint = "a" * 64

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
    ocr_dir = tmp_path / "page_OCR"
    ocr_dir.mkdir()
    (ocr_dir / "result.mmd").write_text("旧 structure 正文", encoding="utf-8")
    (ocr_dir / "page.md").write_text("旧 Paddle 临时正文", encoding="utf-8")
    (ocr_dir / "text_lines.jsonl").write_text("旧行缓存", encoding="utf-8")
    (ocr_dir / "imgs").mkdir()
    (ocr_dir / "images").mkdir()
    (ocr_dir / "coordinate_image.png").write_bytes(b"stale")
    (ocr_dir / "coordinates.json").write_text("{}", encoding="utf-8")

    response: dict[str, Any] = worker.handle_ocr(str(image_path), str(tmp_path))

    assert response["ok"] is True
    assert response["raw_text"] == ""
    assert called["clear"] is False
    assert "coordinate_image_path" not in response
    assert (ocr_dir / "result.mmd").read_text(encoding="utf-8") == ""
    assert (ocr_dir / "text_lines.jsonl").read_text(encoding="utf-8") == ""
    assert not (ocr_dir / "page.md").exists()
    assert not (ocr_dir / "imgs").exists()
    assert not (ocr_dir / "images").exists()
    assert not (ocr_dir / "coordinate_image.png").exists()
    assert not (ocr_dir / "coordinates.json").exists()
    manifest = json.loads(
        (ocr_dir / "basic_cache.json").read_text(encoding="utf-8"),
    )
    assert manifest["input_sha256"] == hashlib.sha256(
        image_path.read_bytes(),
    ).hexdigest()
    assert manifest["result_sha256"] == hashlib.sha256(
        (ocr_dir / "result.mmd").read_bytes(),
    ).hexdigest()
    assert manifest["text_lines_sha256"] == hashlib.sha256(
        (ocr_dir / "text_lines.jsonl").read_bytes(),
    ).hexdigest()


@pytest.mark.parametrize("format_", ["md", "html"])
def test_numbered_crops_keep_original_bytes_and_prose(
    tmp_path: Path, format_: str,
) -> None:
    """字典序中的 10.jpg 先于 2.jpg，边枚举边改名会覆盖尚未读取的图片。"""
    from docrestore.output.markdown_refs import rendered_images

    module = _load_worker_module()
    images = tmp_path / "imgs"
    images.mkdir()
    sample = "示例路径 imgs/3.jpg 和 images/10.jpg.tmp"
    data = [f"image {i}".encode() for i in range(12)]
    lines = [sample, ""]
    for i, raw in enumerate(data):
        name = f"{i}.jpg"
        (images / name).write_bytes(raw)
        lines.append(
            f"![](imgs/{name})" if format_ == "md" else f'<img src="imgs/{name}">'
        )
    (tmp_path / "source.md").write_text("\n".join(lines))
    body, count = module.Worker._reorganize_output(tmp_path, "source")
    assert count == len(data)
    markdown = body.read_text()
    actual = [(tmp_path / name).read_bytes() for _, name in rendered_images(markdown)]
    assert actual == data
    assert sample in markdown


@pytest.mark.parametrize("markup", [
    "![文本](imgs/chart.png)", "<img src='imgs/chart.png'>",
    '<img src=" imgs/chart.png ">', '<img src="imgs/chart.png" SRC="imgs/missing.png">',
    '![文本](<imgs/chart.png> "图题")', "![图][label]\n\n[label]: imgs/chart.png",
])
def test_worker_renames_only_visible_image_targets(markup: str) -> None:
    worker = _load_worker_module().Worker
    example = f"~~~md\n{markup}\n~~~\n\n"
    expected = example + markup.replace("imgs/chart.png", "images/1.jpg")
    renamed = worker._update_image_refs_in_markdown(
        example + markup, set(), {"chart.png": "1.jpg"},
    )
    assert renamed == expected


def test_isolated_worker_uses_the_same_formula_delimiters_as_delivery() -> None:
    """独立客户端不安装 docrestore，规则变化须与控制进程同步回归。"""
    from docrestore.output.markdown_refs import MATH_PATTERN

    assert _load_worker_module()._MATH.pattern.encode("ascii") == MATH_PATTERN


@pytest.mark.parametrize("syntax", [
    r"$x+\text{![](imgs/draft.png)}$",
    r"$x+\text{![](imgs/chart.png)}$",
    r"$x+\text{<img src='imgs/draft.png'>}$",
    r"$x+\text{\$ ![](imgs/draft.png)}$",
    r"\(\text{![](imgs/draft.png)}\)",
    r"\[\text{![](imgs/draft.png)}\]",
    "$$x+\n\\text{![](imgs/draft.png)}$$",
    "  $$\n\\text{![](imgs/draft.png)}\n\n+1\n  $$",
    "`![](imgs/draft.png)`",
    "~~~md\n$$\n![](imgs/draft.png)\n~~~",
    "<table><tr><td>图</td></tr></table>\n~~~html\n<img src='imgs/draft.png'>\n~~~",
    "<table>\n\n<tr><td>图</td></tr>\n</table>\n~~~\n<img src='imgs/draft.png'>\n~~~",
])
def test_worker_preserves_literal_image_examples_in_math(
    tmp_path: Path, syntax: str,
) -> None:
    """独立进程整理后，同名与不存在的示例都应逐字保留。"""
    from docrestore.output.markdown_refs import rendered_images

    images = tmp_path / "imgs"
    images.mkdir()
    (images / "chart.png").write_bytes(b"chart")
    actual = "费用 $20 ![图](imgs/chart.png) $30"
    gap = "\n" if syntax.startswith("<table") else "\n\n"
    (tmp_path / "page.md").write_text(syntax + gap + actual)
    path, count = _load_worker_module().Worker._reorganize_output(tmp_path, "page")
    assert count == 1
    text = path.read_text()
    assert text == syntax + gap + actual.replace("imgs/chart.png", "images/0.jpg")
    assert [src for _, src in rendered_images(text)] == ["images/0.jpg"]
    assert (tmp_path / "images/0.jpg").read_bytes() == b"chart"


@pytest.mark.parametrize("kind", ["structure", "vl", "basic"])
def test_worker_does_not_reuse_crops_with_old_markdown_rules(
    monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """旧正文可能已经把公式示例改成了真实裁图名，basic 没有这个处理步骤。"""
    module = _load_worker_module()
    versions = {"paddleocr": "3.7.0", "paddlex": "3.7.2", "paddlepaddle": "3.3.0"}
    monkeypatch.setattr(module, "_runtime_ocr_versions", lambda: versions)
    worker = module.Worker()
    worker._pipeline_kind = kind
    result = worker._initialize_success("config", use_doc_unwarping=False)
    payload: dict[str, object] = {
        "config_fingerprint": "config", "runtime_versions": versions,
    }
    for version in (None, 2):
        if version is not None:
            payload["image_references"] = version
        old = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        prior = hashlib.sha256(old.encode()).hexdigest()
        reused = result["geometry_cache_fingerprint"] == prior
        assert reused == (kind == "basic" and version is None)


def test_filtered_icon_and_missing_image_cannot_claim_renumbered_crop() -> None:
    worker = _load_worker_module().Worker
    example = "`![](imgs/0.jpg)`"
    body = f'{example}\n\n<img src="imgs/0.jpg">\n\n![有效](imgs/plot.jpg)'
    actual = worker._update_image_refs_in_markdown(
        body, {"0.jpg"}, {"plot.jpg": "0.jpg"},
    )
    assert example in actual
    assert actual.count("images/0.jpg") == 1
    assert "![有效](images/0.jpg)" in actual
    with pytest.raises(ValueError, match="图片"):
        worker._update_image_refs_in_markdown(body, set(), {"plot.jpg": "0.jpg"})


def test_icon_filter_preserves_location_of_real_chart(tmp_path: Path) -> None:
    from PIL import Image

    from docrestore.ocr.paddle_ocr import _build_layout_regions

    images = tmp_path / "imgs"
    images.mkdir()
    Image.new("RGB", (10, 10)).save(images / "icon.jpg")
    Image.new("RGB", (75, 75)).save(images / "chart.jpg")
    (tmp_path / "source.md").write_text(
        '<div><img src="imgs/icon.jpg"/></div>\n\n![图](imgs/chart.jpg)\n',
    )
    coordinates = [
        {"label": "image", "bbox": [0, 0, 10, 10]},
        {"label": "chart", "bbox": [0, 20, 75, 95]},
    ]
    body, count = _load_worker_module().Worker._reorganize_output(
        tmp_path, "source", 64, image_regions=coordinates,
    )
    assert count == 1
    assert "icon" not in body.read_text()
    icon, chart = _build_layout_regions(coordinates, body.read_text())
    assert icon.image_ref == ""
    assert chart.image_ref == "images/0.jpg"


@pytest.mark.parametrize("restore", [False, True])
def test_change_during_inference_cannot_sign_replacement(
    tmp_path: Path, restore: bool,
) -> None:
    """旧图推理后恰好替换同名输入，不能为新图签下旧缓存。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = "basic"
    worker._geometry_cache_fingerprint = "a" * 64
    source = tmp_path / "page.png"
    source.write_bytes(b"first")

    class FakePipeline:
        def predict(self, image_path: str) -> list[object]:
            Path(image_path).write_bytes(b"replaced")
            if restore:
                Path(image_path).write_bytes(b"first")
            return [types.SimpleNamespace(json={"res": {}})]

    worker._pipeline = FakePipeline()
    worker._get_image_size = lambda path: (10, 20)
    worker._extract_text_lines = lambda result: [
        {"bbox": [1, 1, 5, 5], "text": "first", "score": 0.8},
    ]
    response = worker.handle_ocr(str(source), str(tmp_path))
    assert not response["ok"]
    assert "输入" in response["error"]
    assert not (tmp_path / "page_OCR/basic_cache.json").exists()
    assert not (tmp_path / "page_OCR/result.mmd").exists()


def test_basic_sidecar_write_failure_removes_new_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """basic 正文写完但行级 sidecar 失败时不得留下半成品缓存。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = "basic"
    worker._geometry_cache_fingerprint = "a" * 64

    class FakePipeline:
        def predict(self, image_path: str) -> list[object]:
            del image_path
            return [types.SimpleNamespace(json={"res": {}})]

    worker._pipeline = FakePipeline()
    monkeypatch.setattr(
        worker,
        "_extract_text_lines",
        lambda result: [{"text": "本轮 basic 正文"}],
    )
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")
    original_write_text = Path.write_text

    def fail_text_lines_write(
        path: Path,
        data: str,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> int:
        if path.name == "text_lines.jsonl":
            raise OSError("模拟 basic sidecar 写盘失败")
        return original_write_text(
            path,
            data,
            encoding=encoding,
            errors=errors,
            newline=newline,
        )

    monkeypatch.setattr(Path, "write_text", fail_text_lines_write)

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
    )

    ocr_dir = tmp_path / "page_OCR"
    assert response["ok"] is False
    assert "sidecar 写盘失败" in str(response["error"])
    assert not (ocr_dir / "result.mmd").exists()
    assert not (ocr_dir / "text_lines.jsonl").exists()
    assert not (ocr_dir / "basic_cache.json").exists()


@pytest.mark.parametrize("failure_stage", ["write", "replace"])
def test_basic_manifest_commit_failure_leaves_no_reusable_marker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure_stage: str,
) -> None:
    """manifest 临时写/原子替换失败时正文可返回，但不得留下 commit marker。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = "basic"
    worker._geometry_cache_fingerprint = "a" * 64

    class FakePipeline:
        def predict(self, image_path: str) -> list[object]:
            del image_path
            return [types.SimpleNamespace(json={"res": {}})]

    worker._pipeline = FakePipeline()
    monkeypatch.setattr(
        worker,
        "_extract_text_lines",
        lambda result: [{
            "bbox": [1, 2, 7, 6],
            "text": "本轮",
            "score": 0.9,
        }],
    )
    monkeypatch.setattr(worker, "_get_image_size", lambda path: (8, 8))
    image_path = tmp_path / "page.png"
    image_path.write_bytes(b"current-input")

    if failure_stage == "write":
        original_write_text = Path.write_text

        def fail_manifest_write(
            path: Path,
            data: str,
            encoding: str | None = None,
            errors: str | None = None,
            newline: str | None = None,
        ) -> int:
            if path.name == ".basic_cache.tmp.json":
                raise OSError("模拟 manifest 临时写失败")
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

        def fail_manifest_replace(path: Path, target: Path) -> Path:
            if path.name == ".basic_cache.tmp.json":
                raise OSError("模拟 manifest replace 失败")
            return original_replace(path, target)

        monkeypatch.setattr(Path, "replace", fail_manifest_replace)

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
    )

    ocr_dir = tmp_path / "page_OCR"
    assert response["ok"] is True
    assert (ocr_dir / "result.mmd").is_file()
    assert (ocr_dir / "text_lines.jsonl").is_file()
    assert not (ocr_dir / "basic_cache.json").exists()
    assert not (ocr_dir / ".basic_cache.tmp.json").exists()


def test_ocr_directory_symlink_is_rejected_without_touching_target(
    tmp_path: Path,
) -> None:
    """page_OCR 指向输出根外时，不能推理或清理链接目标。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._pipeline_kind = "basic"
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
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_images = outside_dir / "images"
    outside_images.mkdir(parents=True)
    outside_result = outside_dir / "result.mmd"
    outside_result.write_bytes(b"outside-result")
    outside_image = outside_images / "sentinel.jpg"
    outside_image.write_bytes(b"outside-image")
    (output_dir / "page_OCR").symlink_to(
        outside_dir,
        target_is_directory=True,
    )

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(output_dir),
    )

    assert response["ok"] is False
    assert "不能是符号链接" in str(response["error"])
    assert predict_called is False
    assert outside_result.read_bytes() == b"outside-result"
    assert outside_image.read_bytes() == b"outside-image"
    assert (output_dir / "page_OCR").is_symlink()


def test_symlink_output_root_is_allowed_when_child_stays_inside(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """合法 output_dir 软链以解析后的物理目录为可信根。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = "basic"

    class FakePipeline:
        def predict(self, image_path: str) -> list[object]:
            del image_path
            return []

    worker._pipeline = FakePipeline()
    monkeypatch.setattr(worker, "_get_image_size", lambda path: (10, 20))
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")
    real_output_dir = tmp_path / "real_output"
    real_output_dir.mkdir()
    output_link = tmp_path / "output_link"
    output_link.symlink_to(real_output_dir, target_is_directory=True)

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(output_link),
    )

    assert response["ok"] is True
    assert (real_output_dir / "page_OCR" / "result.mmd").is_file()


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
                    "width": 11,
                    "height": 7,
                    "overall_ocr_res": {
                        "rec_boxes": [[1, 1, 9, 3]],
                        "rec_polys": [
                            [[1, 1], [9, 1], [9, 3], [1, 3]],
                        ],
                        "rec_texts": ["坐标真相源"],
                        "rec_scores": [0.98],
                    },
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
        result_count = 1

        def predict(
            self,
            image_path: str,
            **kwargs: object,
        ) -> list[FakeResult]:
            del image_path
            predict_args.update(kwargs)
            return [
                FakeResult({
                    "doc_preprocessor_res": {
                        "output_img": coordinate_image,
                    },
                })
                for _ in range(self.result_count)
            ]

    fake_pipeline = FakePipeline()
    worker._pipeline = fake_pipeline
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
    assert response["coordinate_space"] == "derived"
    assert response["coordinate_image_path"] == str(saved_image.resolve())
    assert "quality_evidence" not in response
    assert "quality_evidence_error" not in response
    assert predict_args == {
        "use_doc_orientation_classify": False,
        "use_doc_unwarping": False,
    }
    assert saved_image.exists()
    assert manifest_path.exists()
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == {
        "schema_version": 6,
        "coordinate_space": "derived",
        "image_size": [11, 7],
        "input_sha256": hashlib.sha256(b"fake").hexdigest(),
        "coordinate_image": "coordinate_image.png",
        "coordinate_image_sha256": hashlib.sha256(
            saved_image.read_bytes(),
        ).hexdigest(),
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

    evidence_response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
        use_doc_unwarping=False,
        include_quality_evidence=True,
    )
    assert evidence_response["ok"] is True
    assert evidence_response["quality_evidence"] == {
        "width": 11,
        "height": 7,
        "overall_ocr_res": {
            "rec_boxes": [[1, 1, 9, 3]],
            "rec_polys": [[[1, 1], [9, 1], [9, 3], [1, 3]]],
            "rec_texts": ["坐标真相源"],
            "rec_scores": [0.98],
        },
    }
    assert evidence_response["quality_evidence_error"] == ""

    fake_pipeline.result_count = 2
    multi_result_response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
        use_doc_unwarping=False,
        include_quality_evidence=True,
    )
    assert multi_result_response["ok"] is True
    assert multi_result_response["quality_evidence"] == {}
    assert multi_result_response["quality_evidence_error"] == (
        "单张 OCR 输入未恰好返回一份逐行质量证据"
    )


def test_layout_pipeline_identity_geometry_reuses_input(
    tmp_path: Path,
) -> None:
    """运行态与逐像素比较均证明 identity 时只写 manifest，不重复编码 PNG。"""
    import cv2

    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = "structure"
    worker._geometry_cache_fingerprint = "identity-fingerprint"

    image_path = tmp_path / "identity.png"
    input_pixels = np.arange(8 * 12 * 3, dtype=np.uint8).reshape((8, 12, 3))
    assert cv2.imwrite(str(image_path), input_pixels)
    decoded = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    assert decoded is not None
    coordinate = {
        "label": "text",
        "bbox": [1, 1, 10, 7],
        "text": "identity geometry",
    }

    class FakeResult(dict[str, object]):
        @property
        def json(self) -> dict[str, object]:
            return {
                "res": {
                    "parsing_res_list": [{
                        "block_label": "text",
                        "block_bbox": coordinate["bbox"],
                        "block_content": coordinate["text"],
                    }],
                },
            }

        def save_to_markdown(self, save_path: str) -> None:
            Path(save_path, "identity.md").write_text(
                "identity geometry",
                encoding="utf-8",
            )

    class FakePipeline:
        def predict(
            self,
            image_path_arg: str,
            **kwargs: object,
        ) -> list[FakeResult]:
            del image_path_arg, kwargs
            return [FakeResult({
                "model_settings": {"use_doc_preprocessor": False},
                "doc_preprocessor_res": {"output_img": decoded},
            })]

    worker._pipeline = FakePipeline()
    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
        use_doc_unwarping=False,
    )

    ocr_dir = tmp_path / "identity_OCR"
    manifest = json.loads(
        (ocr_dir / "coordinates.json").read_text(encoding="utf-8"),
    )
    assert response["ok"] is True
    assert response["coordinate_space"] == "input"
    assert response["coordinate_image_path"] == str(image_path.resolve())
    assert response["coordinates"] == [coordinate]
    assert not (ocr_dir / "coordinate_image.png").exists()
    assert manifest == {
        "schema_version": 6,
        "coordinate_space": "input",
        "image_size": [12, 8],
        "input_sha256": hashlib.sha256(image_path.read_bytes()).hexdigest(),
        "fingerprint": "identity-fingerprint",
        "result_sha256": hashlib.sha256(b"identity geometry").hexdigest(),
        "coordinates": [coordinate],
    }


def test_geometry_identity_probe_rejects_preprocessing_or_pixel_drift(
    tmp_path: Path,
) -> None:
    """开关关闭不够：运行态预处理、UVDoc 或同尺寸像素漂移都必须走 derived。"""
    import cv2

    module = _load_worker_module()
    image_path = tmp_path / "probe.png"
    pixels = np.arange(6 * 9 * 3, dtype=np.uint8).reshape((6, 9, 3))
    assert cv2.imwrite(str(image_path), pixels)
    image_bytes = image_path.read_bytes()
    decoded = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    assert decoded is not None
    identity_result = {"model_settings": {"use_doc_preprocessor": False}}

    assert module.Worker._geometry_matches_input(
        identity_result,
        decoded,
        image_bytes,
        effective_unwarping=False,
    )
    drifted = decoded.copy()
    drifted[0, 0, 0] ^= np.uint8(1)
    assert not module.Worker._geometry_matches_input(
        identity_result,
        drifted,
        image_bytes,
        effective_unwarping=False,
    )
    assert not module.Worker._geometry_matches_input(
        identity_result,
        decoded,
        image_bytes,
        effective_unwarping=True,
    )
    assert not module.Worker._geometry_matches_input(
        {"model_settings": {"use_doc_preprocessor": True}},
        decoded,
        image_bytes,
        effective_unwarping=False,
    )


@pytest.mark.parametrize("pipeline_kind", ["structure", "vl"])
def test_layout_pipeline_rejects_missing_fresh_markdown(
    tmp_path: Path,
    pipeline_kind: str,
) -> None:
    """本轮未生成 Markdown 时不能返回 raw_text 或给旧正文重签几何。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = pipeline_kind
    worker._geometry_cache_fingerprint = "test-fingerprint"

    class FakeResult(dict[str, object]):
        text = "本轮仅存在于内存的正文"

        @property
        def json(self) -> dict[str, object]:
            return {
                "res": {
                    "parsing_res_list": [{
                        "block_label": "text",
                        "block_bbox": [1, 2, 9, 6],
                        "block_content": self.text,
                    }],
                },
            }

        def save_to_markdown(self, save_path: str) -> None:
            # 模拟 Paddle 返回对象但没有实际写出本轮 Markdown。
            del save_path

    class FakePipeline:
        def predict(
            self,
            image_path: str,
            **kwargs: object,
        ) -> list[FakeResult]:
            del image_path, kwargs
            return [FakeResult({
                "doc_preprocessor_res": {
                    "output_img": np.zeros((7, 11, 3), dtype=np.uint8),
                },
            })]

    worker._pipeline = FakePipeline()
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")
    ocr_dir = tmp_path / "page_OCR"
    ocr_dir.mkdir()
    (ocr_dir / "result.mmd").write_text("绝不能返回的旧正文", encoding="utf-8")
    (ocr_dir / "page.md").write_text("绝不能复用的旧临时正文", encoding="utf-8")
    (ocr_dir / "orphan.md").write_text("另一份 Paddle 残留", encoding="utf-8")
    (ocr_dir / "text_lines.jsonl").write_text("旧 basic 行缓存", encoding="utf-8")
    (ocr_dir / "imgs").mkdir()
    outside_images = tmp_path / "outside_images"
    outside_images.mkdir()
    outside_sentinel = outside_images / "keep.jpg"
    outside_sentinel.write_bytes(b"outside")
    (ocr_dir / "images").symlink_to(outside_images, target_is_directory=True)
    (ocr_dir / "coordinate_image.png").write_bytes(b"stale")
    (ocr_dir / "coordinates.json").write_text("{}", encoding="utf-8")

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
    )

    assert response["ok"] is False
    assert "本轮未生成普通 Markdown" in str(response["error"])
    assert "raw_text" not in response
    assert "coordinates" not in response
    assert not (ocr_dir / "result.mmd").exists()
    assert not (ocr_dir / "page.md").exists()
    assert not (ocr_dir / "orphan.md").exists()
    assert not (ocr_dir / "text_lines.jsonl").exists()
    assert not (ocr_dir / "imgs").exists()
    assert not (ocr_dir / "images").exists()
    assert not (ocr_dir / "coordinate_image.png").exists()
    assert not (ocr_dir / "coordinates.json").exists()
    assert outside_sentinel.read_bytes() == b"outside"


@pytest.mark.parametrize("pipeline_kind", ["structure", "vl"])
def test_layout_pipeline_accepts_fresh_empty_markdown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pipeline_kind: str,
) -> None:
    """本轮明确写出的空 Markdown 是合法空页，不能与缺文件混为一谈。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._device = "cpu"
    worker._pipeline_kind = pipeline_kind

    class FakeResult:
        def save_to_markdown(self, save_path: str) -> None:
            Path(save_path, "page.md").write_text("", encoding="utf-8")

    class FakePipeline:
        def predict(
            self,
            image_path: str,
            **kwargs: object,
        ) -> list[FakeResult]:
            del image_path, kwargs
            return [FakeResult()]

    worker._pipeline = FakePipeline()
    monkeypatch.setattr(worker, "_get_image_size", lambda path: (10, 20))
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
    )

    result_path = tmp_path / "page_OCR" / "result.mmd"
    assert response["ok"] is True
    assert response["raw_text"] == ""
    assert response["coordinates"] == []
    assert result_path.is_file()
    assert result_path.read_text(encoding="utf-8") == ""


def _install_coordinate_artifact_failure(
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    """在指定事务阶段注入坐标产物写盘故障。"""
    import cv2

    if failure_stage == "image":
        monkeypatch.setattr(cv2, "imwrite", lambda path, image: False)
        return
    if failure_stage == "image_hash":
        def fail_file_digest(file_obj: object, digest: str) -> None:
            del file_obj, digest
            raise OSError("模拟 coordinate_image.png 摘要读取失败")

        monkeypatch.setattr(hashlib, "file_digest", fail_file_digest)
        return
    if failure_stage == "manifest":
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
        return

    original_replace = Path.replace

    def fail_manifest_commit(path: Path, target: Path) -> Path:
        if path.name == ".coordinates.tmp.json":
            raise OSError("模拟 manifest 最终提交中断")
        return original_replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_manifest_commit)


@pytest.mark.parametrize(
    "failure_stage",
    ["image", "image_hash", "manifest", "manifest_commit"],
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
        def predict(
            self,
            image_path: str,
            **kwargs: object,
        ) -> list[FakeResult]:
            del image_path
            assert kwargs == {
                "use_doc_orientation_classify": False,
                "use_doc_unwarping": False,
            }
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

    _install_coordinate_artifact_failure(monkeypatch, failure_stage)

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
        def predict(
            self,
            image_path: str,
            **kwargs: object,
        ) -> list[object]:
            nonlocal predict_called
            del image_path
            del kwargs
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


def test_stale_content_cleanup_failure_stops_before_inference(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """旧正文删不掉时必须 fail-loud，不能用本轮推理给它重新签名。"""
    module = _load_worker_module()
    worker = module.Worker()
    worker._pipeline_kind = "structure"
    predict_called = False

    class FakePipeline:
        def predict(
            self,
            image_path: str,
            **kwargs: object,
        ) -> list[object]:
            nonlocal predict_called
            del image_path, kwargs
            predict_called = True
            return []

    worker._pipeline = FakePipeline()
    image_path = tmp_path / "page.jpg"
    image_path.write_bytes(b"fake")
    ocr_dir = tmp_path / "page_OCR"
    ocr_dir.mkdir()
    stale_result = ocr_dir / "result.mmd"
    stale_result.write_text("无法删除的旧正文", encoding="utf-8")
    original_unlink = Path.unlink

    def fail_stale_result_unlink(
        path: Path,
        missing_ok: bool = False,
    ) -> None:
        if path == stale_result:
            raise OSError("模拟旧正文清理失败")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fail_stale_result_unlink)

    response: dict[str, Any] = worker.handle_ocr(
        str(image_path),
        str(tmp_path),
    )

    assert response["ok"] is False
    assert "无法清理旧正文产物" in str(response["error"])
    assert predict_called is False
    assert stale_result.read_text(encoding="utf-8") == "无法删除的旧正文"
