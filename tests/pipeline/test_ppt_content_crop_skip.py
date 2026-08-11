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
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""PPT 模式跳过自动 content_crop 回归测试（2026-06-29 回退 §14.2）。

屏摄幻灯无固定正文列、矫正后自动裁剪易误伤版式 → PPT 重新纳入
``skip_content_crop``，只做矫正、不自动裁剪（仍可手动框）。经 ``process_tree`` 走门禁：

- PPT 模式（矫正关）+ 含侧栏三栏图（文档模式必裁）→ **不**产 ``.content_crop``。
- 文档模式同图作对照 → 产 ``.content_crop``（证明该图确会触发裁剪，PPT 分支非空转）。

OCR mock、关精修 / PII，断言从行为派生，不写死数据集标识符。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("cv2")

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from docrestore.models import PageOCR  # noqa: E402
from docrestore.pipeline.config import (  # noqa: E402
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PipelineConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.pipeline import Pipeline  # noqa: E402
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
    ) -> None:
        del self, path

    monkeypatch.setattr(QualityReport, "dump_to_file", skip_quality_dump)


def _build_pipeline() -> Pipeline:
    """带 mock OCR 的 Pipeline：OCR 目录落 output_dir（同生产），关精修/PII。"""
    cfg = PipelineConfig(
        debug=False,
        llm=LLMConfig(model=""),  # 空 model → 无 refiner → 跳过精修
        pii=PIIConfig(enable=False),
    )
    pipeline = Pipeline(cfg)

    mock_engine = MagicMock()

    async def _ocr(image_path: Path, out_dir: Path) -> PageOCR:
        # 同真实引擎：OCR 产物落 ``{out_dir}/{stem}_OCR``（PPT 按页 sidecar 需要）。
        ocr_dir = out_dir / f"{image_path.stem}_OCR"
        (ocr_dir / "images").mkdir(parents=True, exist_ok=True)
        return PageOCR(
            image_path=image_path,
            image_size=(1280, 900),
            raw_text=f"正文 {image_path.name}",
            cleaned_text=f"正文 {image_path.name}",
            output_dir=ocr_dir,
        )

    mock_engine.ocr = AsyncMock(side_effect=_ocr)
    mock_engine.shutdown = AsyncMock(return_value=None)
    pipeline.set_ocr_engine(mock_engine)
    return pipeline


def _write_three_column(path: Path) -> None:
    """写含左导航+中正文+右大纲的三栏图（文档模式 content_crop 必裁两侧栏）。"""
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
    assert (output_dir / "slide_OCR").exists()


@pytest.mark.asyncio
async def test_doc_mode_crops_same_image(tmp_path: Path) -> None:
    """对照：同图文档模式触发自动裁剪 → 产 ``.content_crop``（证明 PPT 分支非空转）。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    _write_three_column(image_dir / "slide.jpg")

    results = await _build_pipeline().process_tree(image_dir, output_dir)

    assert len(results) == 1
    assert results[0].error == ""
    # 文档模式自动裁剪生效 → 落 .content_crop，且 OCR 跑在裁剪图上（_crop_OCR）。
    assert (output_dir / ".content_crop").exists()
    assert (output_dir / "slide_crop_OCR").exists()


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
        ocr=OCRConfig(enable_content_crop=False),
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
            enable_content_crop=False,
            crop_boxes={"page.jpg": (200, 100, 1000, 800)},
        ),
    )

    assert len(results) == 1
    assert results[0].error == ""
    cropped = output_dir / ".content_crop" / "page_crop.jpg"
    assert cropped.exists()
    decoded = cv2.imread(str(cropped))
    assert decoded is not None
    assert decoded.shape[:2] == (700, 800)
    assert (output_dir / "page_crop_OCR").exists()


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
        ocr=OCRConfig(enable_content_crop=False),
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
        ocr=OCRConfig(enable_content_crop=True),
    )

    assert len(results) == 1
    assert results[0].error == ""
    assert not (output_dir / ".content_crop").exists()
    assert (output_dir / "page_OCR").exists()
