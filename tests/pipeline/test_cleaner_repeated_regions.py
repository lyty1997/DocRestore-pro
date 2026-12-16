# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""公共清洗后的同文区域在文档流水线中的保真验证。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from docrestore.llm.base import BaseLLMRefiner
from docrestore.llm.cloud import CloudLLMRefiner
from docrestore.llm.code_refine import CodeLLMRefiner
from docrestore.models import (
    Gap, LayoutRegion, MergedDocument, PageOCR, RefineContext, RefinedResult, TextLine,
)
from docrestore.pipeline.config import (
    CodeRestoreConfig, LLMConfig, PIIConfig, PipelineConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.quality_report import (
    QualityReport, protect_incomplete_code_report,
)
from docrestore.output.ppt_layout import load_ppt_layout
from tests.pipeline.test_code_crop_geometry import _BasicLineEngine
from tests.pipeline.test_pii_early_window import _RecordingRefiner, _as_refiner


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("mode", ["document", "code", "ppt"])
@pytest.mark.parametrize("private", [False, True])
async def test_empty_ocr_page_reaches_quality_report(
    tmp_path: Path, *, mode: str, private: bool,
) -> None:
    """来源空页必须可复核，代码的有效行级输出不应被当成空页。"""

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            if image_path.stem.endswith("2"):
                return PageOCR(image_path, (80, 40), "")
            if mode == "code":
                page = await super().ocr(image_path, output_dir)
                page.raw_text = ""
                assert any(
                    isinstance(line, TextLine) and line.text for line in page.text_lines
                )
                return page
            return PageOCR(image_path, (80, 40), "present content")

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png"):
        Image.new("RGB", (80, 40), "white").save(images / name)
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    await pipeline.process_many(
        images, output,
        code=CodeRestoreConfig(enable=mode == "code"),
        ppt=PowerPointRestoreConfig(enable=mode == "ppt", rectify=False),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    issue, = [item for item in report["issues"] if item["code"] == "ocr.empty_page"]
    assert issue["severity"] == "warn"
    if private:
        assert "page2" not in json.dumps(issue)
    else:
        assert issue["page"] == "page2.png"


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("mode", ["document", "code", "ppt"])
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("kind", ["near", "numeric", "exact", "greek"])
async def test_near_loop_is_preserved_and_reported_in_actual_consumers(
    tmp_path: Path, *, mode: str, private: bool, kind: str,
) -> None:
    """非精确重复和数字在三种模式中保留，并由相应消费者报告。"""
    near = (
        "".join("xyxy" if i % 4 else "xyxz" for i in range(48))
        if kind == "near"
        else {"numeric": "00", "exact": "xy", "greek": "αβ"}[kind] * 100
    )
    code_line = f'call("{near}");'

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            page = await super().ocr(image_path, output_dir)
            if mode == "code":
                page.text_lines[3].text = code_line
                # 普通页文本与行级来源可以不一致。
                page.raw_text = "ordinary page text"
            else:
                page.raw_text = f"内容开始\n\n{near}\n\n内容结束"
                page.layout_regions = [LayoutRegion((1, 1, 75, 30), "text", near)]
                page.coordinate_space = "input"
                page.geometry_image_path = image_path
                page.geometry_sha256 = hashlib.sha256(
                    image_path.read_bytes(),
                ).hexdigest()
            return page

    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    result = await pipeline.process_many(
        images, output,
        code=CodeRestoreConfig(enable=mode == "code"),
        ppt=PowerPointRestoreConfig(enable=mode == "ppt", rectify=False),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    codes = {item["code"] for item in report["issues"]}
    if mode == "code":
        index = json.loads((output / "files-index.json").read_text("utf-8"))
        assert "code.line.repeat_review" in codes
        assert any(code_line in (output / "files" / item["path"]).read_text("utf-8")
                   for item in index)
    else:
        assert "cleaner.repeat_review" in codes
        assert near in (output / "document.md").read_text("utf-8")
        if mode == "ppt":
            layout = load_ppt_layout(output)
            assert layout is not None
            assert layout.pages[0].regions[0].content == near
    assert "repeat_review_required" in {warning.code for warning in result.warnings}
    assert near not in json.dumps(report, ensure_ascii=False)


async def test_ppt_review_includes_text_only_delivered_in_layout(
    tmp_path: Path,
) -> None:
    repeated = "xy" * 100

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            page = await super().ocr(image_path, output_dir)
            page.raw_text = "普通正文"
            page.layout_regions = [LayoutRegion((1, 1, 75, 30), "text", repeated)]
            page.coordinate_space = "input"
            page.geometry_image_path = image_path
            page.geometry_sha256 = hashlib.sha256(image_path.read_bytes()).hexdigest()
            return page

    images, output = tmp_path / "images", tmp_path / "out"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    result = await pipeline.process_many(
        images, output, ppt=PowerPointRestoreConfig(enable=True, rectify=False),
        pii=PIIConfig(enable=False),
    )
    layout = load_ppt_layout(output)
    assert layout is not None
    assert layout.pages[0].regions[0].content == repeated
    assert "repeat_review_required" in {warning.code for warning in result.warnings}
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    assert "cleaner.repeat_review" in {item["code"] for item in report["issues"]}
    assert repeated not in json.dumps(report)


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("mode", ["document", "ppt"])
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize(
    "repeated", ["xy" * 4000, "prefix " * 176], ids=["short", "word"],
)
async def test_repeat_skips_models_and_preserves_source(
    tmp_path: Path, *, mode: str, private: bool, repeated: str,
) -> None:
    """长重复保留且不进入模型，其他幻灯片仍可精修。"""
    normal = "\n".join(f"line {i}: unique item {i * 19}" for i in range(160))

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            body = (normal if image_path.stem.endswith("1")
                    else f"before\n{repeated}\nafter")
            return PageOCR(image_path, (80, 40), body)

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png"):
        Image.new("RGB", (80, 40), "white").save(images / name)
    output = tmp_path / "output"
    cfg = LLMConfig(model="stub", enable_refine=True, enable_cache=False)
    pipeline = Pipeline(PipelineConfig(debug=False, llm=cfg))
    pipeline.set_ocr_engine(Engine())

    class ChangingRefiner(_RecordingRefiner):
        async def refine(self, text: str, context: RefineContext) -> RefinedResult:
            del context
            self.refine_inputs.append(text)
            return RefinedResult(markdown=f"{text}\n\n模拟精修标记")

    refiner = ChangingRefiner()
    pipeline.set_refiner(_as_refiner(refiner))
    result = await pipeline.process_many(
        images, output,
        ppt=PowerPointRestoreConfig(enable=mode == "ppt", rectify=False),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    document = (output / "document.md").read_text("utf-8")
    assert normal in document
    assert repeated in document
    assert "before" in document
    assert "after" in document
    assert refiner.refine_inputs
    assert ("模拟精修标记" in document) is (mode == "ppt")
    assert all(repeated not in text and "xy" * 100 not in text
               for text in refiner.refine_inputs)
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    assert "llm.repeat_review_skipped" in {item["code"] for item in report["issues"]}
    assert [w.code for w in result.warnings].count("repeat_review_skipped") == 1


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("repeated", [False, True])
@pytest.mark.parametrize("private", [False, True])
async def test_code_repeat_blocks_refine_and_shared_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, repeated: bool, private: bool,
) -> None:
    """行级重复时整批代码不调用精修；普通代码仍调用，防止开关失效。"""
    text = f'call("{"xy" * 100 if repeated else "ordinary"}");'

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            page = await super().ocr(image_path, output_dir)
            page.text_lines[3].text = text
            page.raw_text = "ordinary page"
            return page

    refine = AsyncMock(side_effect=RuntimeError("fixture call"))
    call_llm = AsyncMock(side_effect=RuntimeError("fixture call"))
    monkeypatch.setattr(CodeLLMRefiner, "refine", refine)
    monkeypatch.setattr(BaseLLMRefiner, "_call_llm", call_llm)
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (80, 40), "white").save(images / "page.png")
    output = tmp_path / "output"
    cfg = LLMConfig(model="stub", enable_refine=True, enable_cache=False)
    pipeline = Pipeline(PipelineConfig(debug=False, llm=cfg))
    pipeline.set_ocr_engine(Engine())
    pipeline.set_refiner(CloudLLMRefiner(cfg))
    result = await pipeline.process_many(
        images, output, code=CodeRestoreConfig(enable=True),
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    assert bool(refine.await_count) is not repeated
    if repeated:
        assert call_llm.await_count == 0
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    codes = {item["code"] for item in report["issues"]}
    assert ("llm.repeat_review_skipped" in codes) is repeated
    assert ("repeat_review_skipped" in {w.code for w in result.warnings}) is repeated
    index = json.loads((output / "files-index.json").read_text("utf-8"))
    assert any(text in (output / "files" / item["path"]).read_text("utf-8")
               for item in index)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("origin", ["reocr", "context"])
async def test_gap_reocr_repeat_is_not_sent_or_folded(
    tmp_path: Path, *, private: bool, origin: str,
) -> None:
    """补缺重识别或缺口上下文含长重复时告警，不调用模型。"""
    repeated = "xy" * 200

    class Engine(_BasicLineEngine):
        calls = 0

        async def reocr_page(self, image_path: Path) -> str:
            del image_path
            self.calls += 1
            return repeated

    engine = Engine()
    pipeline = Pipeline(PipelineConfig(debug=False))
    pipeline.set_ocr_engine(engine)
    refiner = _RecordingRefiner()
    refiner.fill_gap = AsyncMock(return_value="unexpected")  # type: ignore[method-assign]
    before = repeated if origin == "context" else "before"
    gaps = [Gap("page.png", before, "after") for _ in range(2)]
    quality = QualityReport(page_key=(lambda _: "page-1") if private else None)
    result, filled = await pipeline._fill_gaps(
        MergedDocument("source"), gaps, {"page.png": tmp_path / "page.png"},
        ["page.png"], None, refiner, lambda *a, **k: None,
        pii_cfg=PIIConfig(enable=private), quality=quality,
    )
    assert result.markdown == "source"
    assert filled == 0
    assert engine.calls == (0 if origin == "context" else 1)
    refiner.fill_gap.assert_not_awaited()
    assert all(not gap.filled for gap in gaps)
    assert [item.code for item in quality.issues] == ["llm.repeat_review_skipped"] * 2
    assert repeated not in json.dumps(quality.to_dict())


def test_repeat_warning_survives_incomplete_code_privacy_report() -> None:
    """不完整隐私报告只保留静态原因，不回显来源文字、路径和自由元数据。"""
    marker = "synthetic-private-source"
    report = protect_incomplete_code_report({"issues": [{
        "code": "llm.repeat_review_skipped", "message": marker,
        "page": marker, "metadata": {"source": marker},
    }]})
    issues = report["issues"]
    assert isinstance(issues, list)
    assert any(issue["code"] == "llm.repeat_review_skipped" for issue in issues)
    assert marker not in json.dumps(report)


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_inexact_adjacent_overlap_reaches_document_quality_report(
    tmp_path: Path, *, private: bool, refine: bool,
) -> None:
    """未确认的空行差异保留两页，报告能定位来源但不复制文字。"""
    shared = ["alpha operation", "beta operation", "gamma operation", "delta operation"]
    bodies = ["\n".join(["first unique", *shared]),
              "\n".join([shared[0], "", *shared[1:], "second unique"])]

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            index = 0 if image_path.stem.endswith("1") else 1
            return PageOCR(image_path, (80, 40), bodies[index])

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png"):
        Image.new("RGB", (80, 40), "white").save(images / name)
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    if refine:
        pipeline.set_refiner(_as_refiner(_RecordingRefiner()))
    await pipeline.process_many(
        images, output,
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    text = (output / "document.md").read_text("utf-8")
    assert all(text.count(line) == 2 for line in shared)
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    candidate, = [item for item in report["issues"]
                  if item["code"] == "merger.overlap_review"]
    assert candidate["metadata"]["previous_page_number"] == 1
    assert candidate["metadata"]["page_number"] == 2
    assert candidate["metadata"]["matched_lines"] == 4
    assert not any(line in json.dumps(candidate) for line in shared)
    if private:
        assert "page2" not in json.dumps(candidate)


@pytest.mark.usefixtures("stub_canvas_stages")
async def test_redaction_placeholders_do_not_create_overlap_candidates(
    tmp_path: Path,
) -> None:
    """两处不同邮箱遮盖后即使同形，也不能充当脱敏前的来源证据。"""
    shared = ["shared description alpha", "shared description beta"]
    emails = ["person1@example.invalid", "person2@example.invalid"]
    bodies = ["\n".join(["first unique", *shared, f"contact: {emails[0]}"]),
              "\n".join([*shared, f"contact: {emails[1]}", "second unique"])]

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            index = 0 if image_path.stem.endswith("1") else 1
            return PageOCR(image_path, (80, 40), bodies[index])

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png"):
        Image.new("RGB", (80, 40), "white").save(images / name)
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    await pipeline.process_many(
        images, output,
        pii=PIIConfig(enable=True, redact_person_name=False, redact_org_name=False),
    )
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    assert "merger.overlap_review" not in {item["code"] for item in report["issues"]}
    text = (output / "document.md").read_text("utf-8")
    assert all(email not in text for email in emails)
    assert all(text.count(line) == 2 for line in shared)


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("refine", [False, True])
async def test_exact_overlap_rejected_by_earlier_field_is_reported(
    tmp_path: Path, *, private: bool, refine: bool,
) -> None:
    """连续重拍的前序字段冲突使精确候选保留时，不能漏报复核。"""
    shared = ["first shared source line", "second shared source line"]
    values = ["person1@example.invalid", "person2@example.invalid"]
    bodies = ["\n".join([f"contact: {values[0]}", *shared]),
              "\n".join(shared),
              "\n".join([*shared, f"contact: {values[1]}"])]

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            del output_dir
            index = int(image_path.stem[-1]) - 1
            return PageOCR(image_path, (80, 40), bodies[index])

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png", "page3.png"):
        Image.new("RGB", (80, 40), "white").save(images / name)
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    if refine:
        pipeline.set_refiner(_as_refiner(_RecordingRefiner()))
    await pipeline.process_many(
        images, output,
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    text = (output / "document.md").read_text("utf-8")
    assert all(text.count(line) == 2 for line in shared)
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    issue, = [item for item in report["issues"]
              if item["code"] == "merger.overlap_review"]
    assert issue["metadata"]["previous_page_number"] == 2
    assert issue["metadata"]["page_number"] == 3
    assert issue["metadata"]["matched_lines"] == 2
    assert not any(value in json.dumps(issue) for value in values)
    if private:
        assert not any(value in text for value in values)
        assert "page3" not in json.dumps(issue)


@pytest.mark.usefixtures("stub_canvas_stages")
@pytest.mark.parametrize("private", [False, True])
async def test_independent_records_tables_images_and_retakes_keep_sources(
    tmp_path: Path, *, private: bool,
) -> None:
    """独立同形记录和图示保序，紧邻重拍的文本按来源归并。"""
    heading = "## Shared heading"
    table = "| Item | Result |\n| --- | --- |\n| Sample | valid |"
    emails = ["reader1@example.invalid", "reader2@example.invalid"]
    overlap = ["distinct retake line alpha", "distinct retake line beta"]
    bodies = [
        "\n\n".join([f"Contact: {emails[0]}", "Result: 5 mg", "![](images/0.png)",
                     heading, table]),
        "\n\n".join([heading, table, f"Contact: {emails[1]}", "Result: 5 mL",
                     "![](images/0.png)", "\n".join(overlap)]),
        "\n".join([*overlap, "End of source"]),
    ]

    class Engine(_BasicLineEngine):
        async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
            index = int(image_path.stem[-1]) - 1
            ocr_dir = output_dir / f"{image_path.stem}_OCR"
            (ocr_dir / "images").mkdir(parents=True, exist_ok=True)
            if index < 2:
                Image.new("RGB", (12, 12), ("red", "blue")[index]).save(
                    ocr_dir / "images/0.png",
                )
            return PageOCR(image_path, (80, 40), bodies[index], output_dir=ocr_dir)

    images = tmp_path / "images"
    images.mkdir()
    for name in ("page1.png", "page2.png", "page3.png"):
        Image.new("RGB", (80, 40), "white").save(images / name)
    output = tmp_path / "output"
    pipeline = Pipeline(PipelineConfig(debug=False, llm=LLMConfig(model="")))
    pipeline.set_ocr_engine(Engine())
    await pipeline.process_many(
        images, output,
        pii=PIIConfig(enable=private, redact_person_name=False, redact_org_name=False),
    )
    text = (output / "document.md").read_text("utf-8")
    assert text.count(heading) == 2
    assert text.count(table) == 2
    assert text.index("Result: 5 mg") < text.index("Result: 5 mL")
    assert all(text.count(line) == 1 for line in overlap)
    if private:
        assert not any(email in text for email in emails)
    else:
        assert text.index(emails[0]) < text.index(emails[1])
    references = re.findall(r"!\[[^]]*\]\((images/[^)]+)\)", text)
    assert len(references) == 2
    with (Image.open(output / references[0]) as first,
          Image.open(output / references[1]) as second):
        assert first.getpixel((0, 0)) == (255, 0, 0)
        assert second.getpixel((0, 0)) == (0, 0, 255)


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
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    assert "merger.overlap_review" not in {item["code"] for item in report["issues"]}
    if refine:
        assert refiner.refine_inputs
