# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""代码模式手动裁剪的 OCR 输入坐标与权威 geometry 回归测试。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("cv2")

from docrestore.api.routes import _find_processed_image  # noqa: E402
from docrestore.models import PageOCR, TextLine  # noqa: E402
from docrestore.output.geometry_reference import (  # noqa: E402
    any_processed_geometry_reference,
    load_geometry_reference,
)
from docrestore.pipeline.config import (  # noqa: E402
    CodeRestoreConfig,
    ContentCropConfig,
    LLMConfig,
    OCRConfig,
    PIIConfig,
    PipelineConfig,
)
from docrestore.pipeline.pipeline import ImageOverrides, Pipeline  # noqa: E402
from docrestore.pipeline.rate_controller import RateController  # noqa: E402


@pytest.fixture(autouse=True)
def _inline_asyncio_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """本文件验证同步 helper 结果，不验证线程调度；避免测试 executor 悬挂。"""

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)


class _BasicLineEngine:
    """按实际输入尺寸返回一条 basic 行级结果。"""

    def __init__(self) -> None:
        self.inputs: list[Path] = []

    async def initialize(
        self,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        del on_progress

    @property
    def is_ready(self) -> bool:
        return True

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        del output_dir
        self.inputs.append(image_path)
        with Image.open(image_path) as image:
            image_size = image.size
        return PageOCR(
            image_path=image_path,
            image_size=image_size,
            raw_text="1 code();",
            text_lines=[TextLine((2, 2, 20, 12), "1 code();", 0.99)],
        )

    async def ocr_batch(
        self,
        image_paths: list[Path],
        output_dir: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[PageOCR]:
        pages = []
        for index, image_path in enumerate(image_paths, start=1):
            pages.append(await self.ocr(image_path, output_dir))
            if on_progress is not None:
                on_progress(index, len(image_paths))
        return pages

    async def shutdown(self) -> None:
        return None


def _report(*args: object, **kwargs: object) -> None:
    del args, kwargs


@pytest.mark.asyncio
async def test_code_mixed_manual_and_original_pages_publish_exact_geometry(
    tmp_path: Path,
) -> None:
    """混合页逐页绑定 crop/original；旧高优先级目录不得抢回底图。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    output_dir.mkdir()
    page_a = image_dir / "page_a.png"
    page_b = image_dir / "page_b.png"
    Image.new("RGB", (80, 40), (255, 0, 0)).save(page_a)
    Image.new("RGB", (80, 40), (0, 255, 0)).save(page_b)

    # 旧轮遗留的矫正图按 legacy 顺序优先于 content crop；权威 ref 必须压住它。
    stale_rectified = output_dir / ".rectified" / "page_a_after.png"
    stale_rectified.parent.mkdir()
    Image.new("RGB", (80, 40), (0, 0, 0)).save(stale_rectified)
    (output_dir / ".code_layout.json").write_text("stale", encoding="utf-8")

    ocr = OCRConfig(
        paddle_pipeline="basic",
        crop_boxes={"page_a.png": (40, 0, 80, 40)},
    )
    pipeline = Pipeline(PipelineConfig(
        debug=False,
        llm=LLMConfig(model=""),
        content_crop=ContentCropConfig(
            debug_dir=".manual_code_crop",
            save_debug=False,
        ),
    ))
    engine = _BasicLineEngine()
    pipeline.set_ocr_engine(engine)
    pages: list[PageOCR] = []
    queue: asyncio.Queue[PageOCR | None] = asyncio.Queue()

    await pipeline._ocr_producer(
        [page_a, page_b],
        output_dir,
        None,
        queue,
        pages,
        RateController(),
        _report,
        ocr,
        PIIConfig(enable=False),
        content_crop=pipeline.config.content_crop.model_copy(
            update={"enable": False},
        ),
        overrides=ImageOverrides.resolve(image_dir, ocr),
        input_geometry_references=True,
    )

    crop_path = output_dir / ".manual_code_crop" / "page_a_crop.png"
    assert engine.inputs == [crop_path, page_b]
    assert pages[0].image_path == page_a
    assert pages[0].ocr_input_path == crop_path
    assert pages[0].image_size == (40, 40)
    assert pages[1].image_path == page_b
    assert pages[1].ocr_input_path == page_b

    crop_lookup = load_geometry_reference(output_dir, page_a.name)
    assert crop_lookup.reference is not None
    assert crop_lookup.reference.source_kind == "output"
    assert crop_lookup.reference.relative_path == (
        ".manual_code_crop/page_a_crop.png"
    )
    assert crop_lookup.reference.image_size == (40, 40)
    assert crop_lookup.image_path == crop_path

    original_lookup = load_geometry_reference(
        output_dir,
        page_b.name,
        original_image_path=page_b,
    )
    assert original_lookup.reference is not None
    assert original_lookup.reference.source_kind == "original"
    assert original_lookup.image_path is None
    assert any_processed_geometry_reference(output_dir) is True

    variants: list[tuple[str, str, str | None]] = [
        (".rectified", "_after", None),
        (".content_crop", "_crop", None),
    ]
    assert _find_processed_image(
        str(output_dir), "", page_a.name, variants,
    ) == crop_path
    assert _find_processed_image(
        str(output_dir), "", page_b.name, variants,
    ) is None
    assert not (output_dir / ".code_layout.json").exists()


@pytest.mark.asyncio
async def test_code_geometry_reset_hides_old_layout_before_first_ocr_failure(
    tmp_path: Path,
) -> None:
    """首图 OCR 失败也必须已清掉旧 code layout/ref，不能暴露上一轮 bbox。"""
    image_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    output_dir.mkdir()
    image = image_dir / "page.png"
    Image.new("RGB", (20, 10), "white").save(image)
    (output_dir / ".code_layout.json").write_text("stale", encoding="utf-8")
    geometry_dir = output_dir / ".ocr_geometry"
    geometry_dir.mkdir()
    (geometry_dir / "old.json").write_text("{}", encoding="utf-8")

    class _FailingEngine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del image_path, output_dir
            raise RuntimeError("first OCR failed")

    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(_FailingEngine())
    with pytest.raises(RuntimeError, match="first OCR failed"):
        await pipeline._ocr_producer(
            [image],
            output_dir,
            None,
            asyncio.Queue(),
            [],
            RateController(),
            _report,
            OCRConfig(paddle_pipeline="basic"),
            PIIConfig(enable=False),
            input_geometry_references=True,
        )

    assert not (output_dir / ".code_layout.json").exists()
    assert geometry_dir.is_dir()
    assert list(geometry_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_code_layout_uses_page_ocr_coordinate_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IDE layout 必须使用 PageOCR.image_size，不能重新打开恢复后的原图。"""
    from docrestore.processing import ide_layout

    original = tmp_path / "page.png"
    Image.new("RGB", (80, 40), "white").save(original)
    page = PageOCR(
        image_path=original,
        ocr_input_path=tmp_path / "page_crop.png",
        image_size=(40, 40),
        raw_text="",
        text_lines=[TextLine((2, 2, 20, 12), "1 code();", 0.99)],
    )
    seen_sizes: list[tuple[int, int]] = []

    class _StopLayout(RuntimeError):
        pass

    def stop_after_recording(
        text_lines: list[TextLine],
        image_size: tuple[int, int],
    ) -> object:
        del text_lines
        seen_sizes.append(image_size)
        raise _StopLayout

    monkeypatch.setattr(ide_layout, "analyze_layout", stop_after_recording)
    queue: asyncio.Queue[PageOCR | None] = asyncio.Queue()
    await queue.put(None)
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    with pytest.raises(_StopLayout):
        await Pipeline(PipelineConfig(
            debug=False,
            llm=LLMConfig(model=""),
        ))._code_pipeline(
            queue,
            [page],
            output_dir,
            None,
            PIIConfig(enable=False),
            _report,
            OCRConfig(paddle_pipeline="basic"),
            CodeRestoreConfig(enable=True),
        )

    assert seen_sizes == [(40, 40)]
