# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");

"""代码模式与 OCR 抽象契约的回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from docrestore.ocr.base import OCR_RESULT_FILENAME
from docrestore.models import PageOCR, TextLine
from docrestore.pipeline.config import (
    CodeRestoreConfig, LLMConfig, PIIConfig, PipelineConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from tests.pipeline.test_code_crop_geometry import _BasicLineEngine
from tests.support.ocr_engine import FixtureOCREngine


@pytest.mark.asyncio
async def test_code_mode_requires_text_lines_contract(
    tmp_path: Path,
) -> None:
    """代码模式不绑定具体 OCR 引擎，但必须拿到 PageOCR.text_lines。"""
    image_dir = tmp_path / "imgs"
    output_dir = tmp_path / "out"
    image_dir.mkdir()
    (image_dir / "page1.jpg").write_bytes(b"\xff\xd8\xff\xe0")

    ocr_dir = output_dir / "page1_OCR"
    ocr_dir.mkdir(parents=True)
    (ocr_dir / OCR_RESULT_FILENAME).write_text("print('hello')", encoding="utf-8")

    pipeline = Pipeline(PipelineConfig(llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(FixtureOCREngine())

    with pytest.raises(RuntimeError, match="PageOCR.text_lines"):
        await pipeline.process_many(
            image_dir,
            output_dir,
            code=CodeRestoreConfig(enable=True),
        )


@pytest.mark.parametrize("private", [False, True])
async def test_secondary_difference_reaches_pipeline_output_and_report(
    tmp_path: Path, *, private: bool,
) -> None:
    """真实编排、组装、渲染和质量报告保留首轮，且不公开二次候选。"""
    class CandidateEngine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            page = await super().ocr(image_path, output_dir)
            if ".code_column_ocr" in output_dir.parts:
                page.text_lines = [TextLine((1, 1, 15, 4), "candidate_only", 0.9)]
            return page

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    config = PipelineConfig(debug=False, llm=LLMConfig(model=""))
    pii = PIIConfig(enable=private, redact_person_name=False, redact_org_name=False)
    contents: list[str] = []
    for enabled in (False, True):
        output = tmp_path / f"out-{enabled}"
        pipeline = Pipeline(config)
        pipeline.set_ocr_engine(CandidateEngine())
        await pipeline.process_many(
            images, output, pii=pii,
            code=CodeRestoreConfig(enable=True, secondary_column_ocr=enabled),
        )
        index = json.loads((output / "files-index.json").read_text("utf-8"))
        assert (
            "code.column_ocr.difference" in index[0]["quality"]["risk_codes"]
        ) is enabled
        if enabled:
            assert index[0]["quality"]["severity"] == "warn"
        contents.append((output / "files" / index[0]["path"]).read_text("utf-8"))
        report = json.loads((output / ".quality_report.json").read_text("utf-8"))
        codes = {item["code"] for item in report["issues"]}
        assert ("code.column_ocr.difference" in codes) is enabled
        assert "candidate_only" not in json.dumps(report)
        if enabled:
            issue, = [item for item in report["issues"]
                      if item["code"] == "code.column_ocr.difference"]
            assert issue["metadata"]["count"] == 1
            if private:
                assert "affected_columns" not in issue["metadata"]
                assert not (output / ".code_column_ocr").exists()
    assert contents[0] == contents[1]
