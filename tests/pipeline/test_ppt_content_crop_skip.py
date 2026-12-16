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

"""通过文档树验证照片画布、全幅和手动框的核验契约，以及 PPT 的独立几何处理。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("cv2")

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from docrestore.models import PageOCR  # noqa: E402
from docrestore.output.geometry_reference import load_geometry_reference  # noqa: E402
from docrestore.output.markdown_refs import rendered_images  # noqa: E402
from docrestore.pipeline.config import (  # noqa: E402
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PipelineConfig,
    PowerPointRestoreConfig,
    CodeRestoreConfig,
)
from docrestore.pipeline.pipeline import ImageOverrides, Pipeline  # noqa: E402
from docrestore.pipeline.quality_report import QualityReport  # noqa: E402
from docrestore.pipeline.rate_controller import RateController  # noqa: E402


@pytest.fixture(autouse=True)
def _fast_cold_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """冷启动超时缩到 0.5s，避免 mock 路径样本不足时白等。"""
    monkeypatch.setattr(RateController, "COLD_START_TIMEOUT_S", 0.5)

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)

    def run_executor_in_place(
        loop: asyncio.BaseEventLoop,
        executor: object,
        func: object,
        *args: object,
    ) -> asyncio.Future[object]:
        del executor
        future = loop.create_future()
        assert callable(func)
        try:
            future.set_result(func(*args))
        except BaseException as exc:
            future.set_exception(exc)
        return future

    monkeypatch.setattr(
        asyncio.BaseEventLoop,
        "run_in_executor",
        run_executor_in_place,
    )

    async def skip_quality_dump(
        self: QualityReport,
        path: Path,
        *, incomplete_code: bool = False,
    ) -> None:
        del self, path, incomplete_code

    monkeypatch.setattr(QualityReport, "dump_to_file", skip_quality_dump)


@pytest.fixture(autouse=True)
def _synthetic_layout_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """执行正式画布与核验入口，以合成 PP 输出隔离模型权重。"""
    from docrestore.canvas import audit, preprocess
    from docrestore.pipeline import canvas_ocr

    def layout(command: list[str], env: dict[str, str], *, managed_group: bool) -> None:
        images, target = Path(command[2]), Path(command[3])
        for image in images.glob("*.png"):
            (target / f"{image.stem}.json").write_text(json.dumps({
                "input_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                "layout": [], "lines": [],
            }))
        (target / "runtime").mkdir()
        (target / "runtime/metadata.json").write_text(json.dumps({
            "python": "synthetic", "opencv": cv2.__version__, "device": "cpu",
            "distributions": {}, "model_sha256": {},
        }))

    async def command(
        args: list[str], log: Path, seconds: int, **_kwargs: object,
    ) -> None:
        functions = {"preprocess.py": preprocess.main, "audit.py": audit.main}
        with monkeypatch.context() as m:
            m.setattr(sys, "argv", args[1:])
            functions[Path(args[1]).name]()

    monkeypatch.setattr(preprocess, "_run_worker", layout)
    monkeypatch.setattr(canvas_ocr, "_command", command)


def _recognized(image: Path, cache: Path, body: str) -> PageOCR:
    """将模拟 VL 的原文和坐标绑定到实际送入的裁图。"""
    pixels = cv2.imread(str(image))
    assert pixels is not None
    size = (pixels.shape[1], pixels.shape[0])
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    (cache / "result.mmd").write_text(body)
    (cache / "coordinates.json").write_text(json.dumps({
        "schema_version": 6, "coordinate_space": "input", "image_size": size,
        "input_sha256": digest,
        "result_sha256": hashlib.sha256(body.encode()).hexdigest(),
        "fingerprint": "synthetic", "coordinates": [],
    }))
    return PageOCR(
        image, size, body, output_dir=cache, coordinate_space="input",
        geometry_image_path=image, geometry_sha256=digest,
    )


def _build_pipeline(*, debug: bool = False) -> Pipeline:
    """带 mock OCR 的 Pipeline：OCR 目录落 output_dir（同生产），关精修/PII。"""
    cfg = PipelineConfig(
        debug=debug,
        ocr=OCRConfig(paddle_python=sys.executable),
        llm=LLMConfig(model=""),  # 空 model → 无 refiner → 跳过精修
        pii=PIIConfig(enable=False),
    )
    pipeline = Pipeline(cfg)

    mock_engine = MagicMock()

    async def _ocr(image_path: Path, out_dir: Path) -> PageOCR:
        # 同真实引擎：OCR 产物落 ``{out_dir}/{stem}_OCR``（PPT 按页 sidecar 需要）。
        ocr_dir = out_dir / f"{image_path.stem}_OCR"
        (ocr_dir / "images").mkdir(parents=True, exist_ok=True)
        return _recognized(image_path, ocr_dir, f"正文 {image_path.name}")

    mock_engine.ocr = AsyncMock(side_effect=_ocr)
    mock_engine.shutdown = AsyncMock(return_value=None)
    pipeline.set_ocr_engine(mock_engine)
    return pipeline


def _write_three_column(path: Path) -> None:
    """写含左导航、正文和右大纲的合成图。"""
    w, h = 1280, 900
    img = np.full((h, w, 3), 255, np.uint8)

    def _lines(
        x0: int, x1: int, y0: int, y1: int, gap: int, thick: int,
    ) -> None:
        y = y0
        while y < y1:
            cv2.line(img, (x0, y), (x1, y), (40, 40, 40), thick)
            y += gap

    _lines(40, 200, 80, 820, 30, 4)     # 左导航：窄列密集短行
    _lines(460, 840, 100, 400, 36, 6)   # 中正文上半（宽行）
    _lines(460, 780, 460, 800, 36, 6)   # 中正文下半（含段间空白）
    _lines(1080, 1240, 90, 700, 32, 4)  # 右大纲：窄列短行
    assert cv2.imwrite(str(path), img)


@pytest.mark.asyncio
async def test_ppt_mode_skips_auto_content_crop(tmp_path: Path) -> None:
    """PPT 模式（矫正关）不自动裁剪 → 不产 ``.content_crop``（回退 §14.2）。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "slide.jpg")

    results = await _build_pipeline().process_tree(
        image_dir,
        output_dir,
        ppt=PowerPointRestoreConfig(enable=True, rectify=False),
    )

    assert len(results) == 1
    assert results[0].error == ""
    # PPT 重新纳入 skip_content_crop → 无自动裁剪 debug 目录、OCR 跑在原图上。
    assert not (output_dir / ".content_crop").exists()
    assert not (output_dir / ".ppvl_runs").exists()
    assert (output_dir / "slide_OCR").exists()


@pytest.mark.asyncio
async def test_doc_mode_analyzes_same_photo_and_audits_output(tmp_path: Path) -> None:
    """同图送文档模式时产生新画布、PP 证据、VL 原文和实际成稿核验。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "slide.jpg")

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 1
    assert results[0].error == ""
    run, = (output_dir / ".ppvl_runs").iterdir()
    page, = json.loads((run / "preocr/manifest.json").read_text())["pages"]
    assert page["crop_policy"] == "auto"
    assert (run / "preocr" / page["candidate"]).is_file()
    assert (run / "preocr" / page["layout_evidence"]).is_file()
    assert (output_dir / "slide_OCR/result.mmd").is_file()
    assert (run / "review/核验报告.json").is_file()
    assert not (output_dir / ".content_crop").exists()


@pytest.mark.parametrize(
    "second_name", [
        "page_content.png", "page.png", "page_cropped.png",
        "page_content.TIF", "page_content.TIFF", "page_content.BMP",
        "pageX photo.png", "pageX(1).png", "pageX#1.png",
    ],
)
async def test_cropped_and_original_pages_keep_separate_ocr_and_figures(
    tmp_path: Path, second_name: str,
) -> None:
    source = tmp_path / "in"
    source.mkdir()
    first = source / "page.jpg"
    second = source / second_name
    _write_three_column(first)
    assert cv2.imwrite(str(second), np.full((70, 90, 3), 130, np.uint8))
    inputs: dict[Path, bytes] = {}
    caches: list[Path] = []

    async def recognize(image: Path, root: Path) -> PageOCR:
        cache = root / f"{image.stem}_OCR"
        (cache / "images").mkdir(parents=True, exist_ok=True)
        pixels = cv2.imread(str(image))
        assert pixels is not None
        figure = cv2.imencode(".png", pixels)[1].tobytes()
        inputs[image] = figure
        caches.append(cache)
        (cache / "images" / "0.png").write_bytes(figure)
        body = f"图 {hashlib.sha256(figure).hexdigest()}\n\n![样图](images/0.png)"
        return _recognized(image, cache, body)

    pipeline = _build_pipeline(debug=True)
    engine = MagicMock()
    engine.ocr = AsyncMock(side_effect=recognize)
    engine.shutdown = AsyncMock()
    pipeline.set_ocr_engine(engine)
    output = tmp_path / "out"
    try:
        result = await pipeline.process_many(
            source, output, ocr=OCRConfig(
                paddle_python=sys.executable,
                crop_boxes={first.name: (300, 0, 980, 900)},
            ),
        )
    finally:
        await pipeline.shutdown()
    assert len(set(caches)) == 2
    refs = [path for _, path in rendered_images(result.output_path.read_text())]
    assert all("#" not in path for path in refs)
    assert [(output / ref).read_bytes() for ref in refs] == list(inputs.values())
    assert len(refs) == 2
    saved = [p.read_text() for p in (output / "debug").glob("*_cleaned.md")]
    assert len(saved) == 2
    assert all(any(hashlib.sha256(image).hexdigest() in text for text in saved)
               for image in inputs.values())
    for source_page, ocr_input in zip((first, second), inputs, strict=True):
        lookup = load_geometry_reference(
            output, source_page.name, original_image_path=source_page,
        )
        assert lookup.reference is not None
        expected_sha = hashlib.sha256(ocr_input.read_bytes()).hexdigest()
        assert lookup.reference.geometry_sha256 == expected_sha
    cropped = cv2.imdecode(np.frombuffer(next(iter(inputs.values())), np.uint8),
                           cv2.IMREAD_COLOR)
    source_pixels = cv2.imread(str(first))
    assert cropped is not None
    assert source_pixels is not None
    assert cropped.shape[1] < source_pixels.shape[1]


@pytest.mark.parametrize("mode", ["document", "ppt", "code"])
async def test_photo_task_rejects_multipage_tiff_before_recognition(
    tmp_path: Path, mode: str,
) -> None:
    """单个来源键只代表一页，不能只呈现 TIFF 的第一页就发布整篇。"""
    source = tmp_path / "in"
    source.mkdir()
    pages = [np.full((40, 60, 3), n, np.uint8) for n in (30, 210)]
    assert cv2.imwritemulti(str(source / "scan.TIFF"), pages)
    output = tmp_path / "out"
    pipeline = _build_pipeline()
    with pytest.raises(ValueError, match="多页"):
        await pipeline.process_many(
            source, output,
            ppt=PowerPointRestoreConfig(enable=mode == "ppt"),
            code=CodeRestoreConfig(enable=mode == "code"),
        )
    assert not (output / "document.md").exists()


async def test_single_page_tiff_and_excluded_multipage_selection(
    tmp_path: Path,
) -> None:
    """单页 TIFF 可选入；排除多页文件后不会拒绝其余有效页面。"""
    single, multiple = tmp_path / "single.tif", tmp_path / "multiple.tiff"
    page = np.full((40, 60, 3), 120, np.uint8)
    assert cv2.imwrite(str(single), page)
    assert cv2.imwritemulti(str(multiple), [page, 255 - page])
    selected = await _build_pipeline()._scan_task_images(
        tmp_path, ImageOverrides(frozenset({multiple}), {}),
    )
    assert selected == [single]


@pytest.mark.asyncio
async def test_doc_mode_can_disable_auto_content_crop(tmp_path: Path) -> None:
    """任务显式关闭自动裁剪后，同一三栏图保持原图输入。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "page.jpg")

    results = await _build_pipeline().process_tree(
        image_dir,
        output_dir,
        ocr=OCRConfig(paddle_python=sys.executable, enable_content_crop=False),
    )

    assert len(results) == 1
    assert results[0].error == ""
    assert not (output_dir / ".content_crop").exists()
    assert (output_dir / "page_OCR").exists()
    assert not (output_dir / "page_crop_OCR").exists()


@pytest.mark.asyncio
async def test_manual_crop_still_applies_when_auto_crop_disabled(
    tmp_path: Path,
) -> None:
    """关闭自动裁剪只影响无框页；用户手动框仍保持最高优先级。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "page.jpg")

    results = await _build_pipeline().process_tree(
        image_dir,
        output_dir,
        ocr=OCRConfig(
            paddle_python=sys.executable,
            enable_content_crop=False,
            crop_boxes={"page.jpg": (200, 100, 1000, 800)},
        ),
    )

    assert len(results) == 1
    assert results[0].error == ""
    cropped, = output_dir.glob(".ppvl_runs/*/preocr/page.png")
    assert cropped.exists()
    decoded = cv2.imread(str(cropped))
    assert decoded is not None
    assert decoded.shape[:2] == (700, 800)
    assert (output_dir / "page_OCR").exists()


@pytest.mark.asyncio
async def test_ppt_manual_crop_is_exclusive_and_skips_rectify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PPT 有手动框时直接 OCR crop，不再叠加 rectify。"""
    from docrestore.processing import slide_rectify

    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "page.jpg")
    rectify_spy = AsyncMock(wraps=slide_rectify.rectify_page)
    monkeypatch.setattr(slide_rectify, "rectify_page", rectify_spy)

    results = await _build_pipeline().process_tree(
        image_dir,
        output_dir,
        ocr=OCRConfig(
            crop_boxes={"page.jpg": (200, 100, 1000, 800)},
        ),
        ppt=PowerPointRestoreConfig(enable=True, rectify=True),
    )

    assert len(results) == 1
    assert results[0].error == ""
    assert (output_dir / ".content_crop" / "page_crop.jpg").exists()
    assert (output_dir / "page_crop_OCR").exists()
    assert not (output_dir / "page_after_OCR").exists()
    assert not (output_dir / ".rectified" / "page_after.jpg").exists()
    rectify_spy.assert_not_awaited()


@pytest.mark.asyncio
async def test_ppt_full_frame_box_is_noop_but_still_skips_rectify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全图框是“保持整图”哨兵：不落 crop，但仍阻止 PPT 自动矫正。"""
    from docrestore.processing import slide_rectify

    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "page.jpg")
    rectify_spy = AsyncMock(wraps=slide_rectify.rectify_page)
    monkeypatch.setattr(slide_rectify, "rectify_page", rectify_spy)

    results = await _build_pipeline().process_tree(
        image_dir,
        output_dir,
        ocr=OCRConfig(crop_boxes={"page.jpg": (0, 0, 1280, 900)}),
        ppt=PowerPointRestoreConfig(enable=True, rectify=True),
    )

    assert len(results) == 1
    assert results[0].error == ""
    assert (output_dir / "page_OCR").exists()
    assert not (output_dir / ".content_crop").exists()
    assert not (output_dir / ".rectified").exists()
    rectify_spy.assert_not_awaited()


@pytest.mark.asyncio
async def test_doc_full_frame_box_skips_auto_detection_without_crop(
    tmp_path: Path,
) -> None:
    """文档全图框也提前终止自动检测，防止“保持整图”随后又被自动误裁。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "page.jpg")

    results = await _build_pipeline().process_tree(
        image_dir,
        output_dir,
        ocr=OCRConfig(
            paddle_python=sys.executable,
            enable_content_crop=True,
            crop_boxes={"page.jpg": (0, 0, 1280, 900)},
        ),
    )

    assert len(results) == 1
    assert results[0].error == ""
    assert (output_dir / "page_OCR").exists()
    assert not (output_dir / ".content_crop").exists()


@pytest.mark.asyncio
async def test_auto_crop_disable_reaches_all_leaf_directories(
    tmp_path: Path,
) -> None:
    """多文档树的每个叶子都沿用同一任务级关闭状态。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    for leaf in ("chapter-a", "chapter-b"):
        leaf_dir = image_dir / leaf
        leaf_dir.mkdir(parents=True)
        _write_three_column(leaf_dir / "page.jpg")

    results = await _build_pipeline().process_tree(
        image_dir,
        output_dir,
        ocr=OCRConfig(paddle_python=sys.executable, enable_content_crop=False),
    )

    assert len(results) == 2
    assert all(result.error == "" for result in results)
    for leaf in ("chapter-a", "chapter-b"):
        leaf_output = output_dir / leaf
        assert not (leaf_output / ".content_crop").exists()
        assert (leaf_output / "page_OCR").exists()


@pytest.mark.asyncio
async def test_task_cannot_enable_server_disabled_auto_crop(
    tmp_path: Path,
) -> None:
    """服务端总开关为 False 时，任务请求 True 也不能越权重新开启。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "page.jpg")
    pipeline = _build_pipeline()
    pipeline.config.content_crop = pipeline.config.content_crop.model_copy(
        update={"enable": False},
    )

    results = await pipeline.process_tree(
        image_dir,
        output_dir,
        ocr=OCRConfig(paddle_python=sys.executable, enable_content_crop=True),
    )

    assert len(results) == 1
    assert results[0].error == ""
    assert not (output_dir / ".content_crop").exists()
    assert (output_dir / "page_OCR").exists()
