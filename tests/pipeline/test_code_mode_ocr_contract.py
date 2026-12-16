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

import asyncio
import json
from pathlib import Path
from typing import cast

import pytest
from PIL import Image

from docrestore.ocr.base import OCR_RESULT_FILENAME
from docrestore.models import PageOCR, TextLine
from docrestore.ocr.engine_manager import EngineManager
from docrestore.pipeline.config import (
    CodeRestoreConfig, LLMConfig, PIIConfig, PipelineConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from tests.pipeline.test_code_crop_geometry import _BasicLineEngine
from tests.support.ocr_engine import FixtureOCREngine


async def test_code_retry_reacquires_engine_after_switch_while_waiting() -> None:
    """等 GPU 时引擎被换走，不使用已经退役的对象复识。"""
    lock = asyncio.Lock()
    await lock.acquire()
    ensured = asyncio.Event()
    first, second = _BasicLineEngine(), _BasicLineEngine()

    class SwitchingManager:
        gpu_lock = lock
        engine = first
        calls = 0

        async def ensure(self, *_args: object, **_kwargs: object) -> _BasicLineEngine:
            self.calls += 1
            ensured.set()
            return self.engine

    manager = SwitchingManager()
    pipeline = Pipeline(PipelineConfig(llm=LLMConfig(model="")))
    pipeline.set_engine_manager(cast(EngineManager, manager))

    async def selected() -> _BasicLineEngine:
        async with pipeline._locked_code_ocr_engine(  # noqa: SLF001
            None, lambda *_args, **_kwargs: None, lock,
        ) as engine:
            assert lock.locked()
            return cast(_BasicLineEngine, engine)

    task = asyncio.create_task(selected())
    await ensured.wait()
    manager.engine = second
    lock.release()
    assert await task is second
    assert manager.calls == 2
    assert not lock.locked()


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
    gpu_lock = asyncio.Lock()

    class CandidateEngine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            assert gpu_lock.locked()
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
            gpu_lock=gpu_lock,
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


@pytest.mark.parametrize("private", [False, True])
async def test_code_line_repeat_is_reported_after_page_text_was_cleaned(
    tmp_path: Path, *, private: bool,
) -> None:
    """组装读取行级 OCR；页正文没有重复也不能漏报实际代码行的线索。"""
    repeated = "_sample_node" * 160
    source_line = f"int value{repeated}(void);"

    class LineLoopEngine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            page = await super().ocr(image_path, output_dir)
            page.text_lines[3].text = source_line
            page.raw_text = "普通页面正文"
            return page

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    engine = LineLoopEngine()
    pipeline.set_ocr_engine(engine)
    await pipeline.process_many(
        images, output, code=CodeRestoreConfig(enable=True),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    assert engine.pages[0].text_lines[3].text == source_line
    assert repeated not in engine.pages[0].text
    index = json.loads((output / "files-index.json").read_text("utf-8"))
    affected, = [item for item in index
                 if "code.line.repeat_review" in item["quality"]["risk_codes"]]
    assert affected["quality"]["severity"] == "warn"
    assert source_line in (output / "files" / affected["path"]).read_text("utf-8")
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    issue, = [item for item in report["issues"]
              if item["code"] == "code.line.repeat_review"]
    assert issue["metadata"]["count"] == 1
    if private:
        assert "locations" not in issue["metadata"]
    else:
        location, = issue["metadata"]["locations"]
        assert location["line_no"] == 2
        assert location["bbox"] == [10, 10, 38, 13]
    assert repeated not in json.dumps(report)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("same_stem", [False, True])
async def test_direct_line_anchor_wins_tie_in_rendered_code_with_candidates(
    tmp_path: Path, *, private: bool, same_stem: bool,
) -> None:
    """重复误读行号会产生推断行；可信直读行胜出但两种来源都保留。"""
    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            first = image_path.name == names[0]
            lines = [TextLine((30, 30, 200, 45), "src > sample.cc", 0.99)]
            for number in range(1, 7):
                y = 70 + number * 18
                observed = 2 if first and number == 3 else number
                content = ("inferred_wrong();" if first else "observed_line();") \
                    if number == 3 else "shared();"
                lines.extend([
                    TextLine((30, y, 45, y + 10), str(observed), 0.99),
                    TextLine((80, y, 220, y + 10), content, 0.95),
                ])
            return PageOCR(image_path, (400, 220), "", text_lines=lines)

    images = tmp_path / "images"
    images.mkdir()
    names = ("page.jpg", "page.png") if same_stem else ("page1.png", "page2.png")
    for name in names:
        Image.new("RGB", (400, 220), "white").save(images / name)
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    await pipeline.process_many(
        images, output, code=CodeRestoreConfig(enable=True),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    index = json.loads((output / "files-index.json").read_text("utf-8"))
    source, = index
    pages = [f"./{name}" if same_stem else Path(name).stem for name in names]
    assert source["source_pages"] == [f"{page}.col0" for page in pages]
    content = (output / "files" / source["path"]).read_text("utf-8")
    assert "observed_line();" in content
    assert "inferred_wrong();" not in content
    conflict, = [item for item in source["line_conflicts"] if item["line_no"] == 3]
    assert conflict["selection_evidence"]["method"] == "trusted_anchor"
    assert {item["text"] for item in conflict["alternatives"]} == {
        "inferred_wrong();", "observed_line();",
    }
    selected, = [item for item in conflict["alternatives"] if item["selected_by_merge"]]
    assert selected["text"] == "observed_line();"
    assert selected["page"] == pages[1]
    layout = json.loads((output / ".code_layout.json").read_text("utf-8"))
    box, = [line for line in layout["files"][0]["lines"] if line["line_no"] == 3]
    assert box["page"] == f"{pages[1]}.col0"


@pytest.mark.parametrize("private", [False, True])
async def test_crossed_headers_and_conflicts_reach_final_index(
    tmp_path: Path, *, private: bool,
) -> None:
    """两张双栏原图经真实编排后，分栏路径与分歧候选均可交付。"""
    gpu_lock = asyncio.Lock()

    class CrossedEngine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            assert gpu_lock.locked()
            if output_dir.name.startswith(".code-meta-ocr-"):
                left = "column-0-" in image_path.name
                factor = 2 if "-enhanced" in image_path.name else 1
                name = "left.cc" if left else "right.h"
                lines = [TextLine(
                    (10 * factor, 30 * factor, 120 * factor, 45 * factor),
                    f"src > {name}", 0.99,
                )]
                return PageOCR(image_path, (400, 200), "", text_lines=lines)
            number = 1 if image_path.stem == "page1" else 2
            lines = [TextLine(
                (30, 30, 360, 55), "src > left.cc > symbol  src > right.h", 0.99,
            )]
            for line_no in range(1, 7):
                y = 80 + (line_no - 1) * 20
                lines.extend([
                    TextLine((40, y, 55, y + 10), str(line_no), 0.99),
                    TextLine(
                        (80, y, 170, y + 10),
                        f"left_{number}();" if line_no == 1 else "shared();", 0.99,
                    ),
                    TextLine((220, y, 235, y + 10), str(line_no), 0.99),
                    TextLine((260, y, 350, y + 10), "right();", 0.99),
                ])
            return PageOCR(image_path, (400, 200), "", text_lines=lines)

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png"):
        Image.new("RGB", (400, 200), "white").save(images / name)
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(CrossedEngine())
    await pipeline.process_many(
        images, output, code=CodeRestoreConfig(enable=True),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
        gpu_lock=gpu_lock,
    )
    index = json.loads((output / "files-index.json").read_text("utf-8"))
    assert {entry["path"] for entry in index} == {"src/left.cc", "src/right.h"}
    left = next(entry for entry in index if entry["path"] == "src/left.cc")
    assert left["source_page_count"] == 2
    conflict, = left["line_conflicts"]
    assert conflict["line_no"] == 1
    assert {item["text"] for item in conflict["alternatives"]} == {
        "left_1();", "left_2();",
    }
    assert sum(item["selected_by_merge"] for item in conflict["alternatives"]) == 1
    assert "code.merge.line_disagreement" in left["quality"]["risk_codes"]
    assert not list(output.rglob(".code-meta-ocr-*"))
