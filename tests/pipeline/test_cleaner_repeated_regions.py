# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""公共清洗后的同文区域在文档流水线中的保真验证。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from docrestore.models import LayoutRegion, PageOCR
from docrestore.pipeline.config import LLMConfig, PIIConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from tests.pipeline.test_code_crop_geometry import _BasicLineEngine
from tests.pipeline.test_pii_early_window import _RecordingRefiner, _as_refiner


@pytest.mark.usefixtures("stub_canvas_stages")
async def test_document_keeps_adjacent_identical_source_regions(tmp_path: Path) -> None:
    """使用生产页清洗和无精修归并，检查来源段落与报告。"""
    paragraph = "Identical wording can be present in different places."

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            return PageOCR(
                image_path=image_path, image_size=(100, 100),
                raw_text=f"{paragraph}\n\n{paragraph}",
                layout_regions=[
                    LayoutRegion((10, 10, 80, 20), "text", paragraph),
                    LayoutRegion((10, 40, 80, 50), "text", paragraph),
                ],
                coordinate_space="input", geometry_image_path=image_path,
                geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
            )

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (100, 100), "white").save(images / "page.png")
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    await pipeline.process_many(images, output)
    assert (output / "document.md").read_text("utf-8").count(paragraph) == 2
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    review, = [item for item in report["issues"]
               if item["code"] == "cleaner.paragraph_repeat_review"]
    assert review["metadata"]["count"] == 1
    assert paragraph not in json.dumps(report)


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_photo_overlap_still_uses_adjacent_source_pages(
    tmp_path: Path, *, private: bool, refine: bool,
) -> None:
    """PDF 保留策略不能阻止照片入口按既有来源重叠规则处理。"""
    shared = ["Shared heading on the page", "Shared line on the page"]
    bodies = ["\n".join(["First page", *shared]),
              "\n".join([*shared, "Second page"])]

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            index = 0 if image_path.stem.endswith("1") else 1
            return PageOCR(
                image_path=image_path, image_size=(100, 100), raw_text=bodies[index],
                coordinate_space="input", geometry_image_path=image_path,
                geometry_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
            )

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png"):
        Image.new("RGB", (100, 100), "white").save(images / name)
    output = tmp_path / "out"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    refiner = _RecordingRefiner()
    if refine:
        pipeline.set_refiner(_as_refiner(refiner))
    await pipeline.process_many(
        images, output,
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    text = (output / "document.md").read_text("utf-8")
    assert all(text.count(line) == 1 for line in shared)
    assert "First page" in text
    assert "Second page" in text
    if refine:
        assert refiner.refine_inputs
