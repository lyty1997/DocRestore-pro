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

"""Pipeline + TaskManager 端到端测试

使用测试用 OCR 引擎（无 GPU），不启用 LLM 精修。
测试前将样例 OCR 数据拷贝到 tmp_path 模拟真实引擎写入。
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from litellm.exceptions import AuthenticationError

from docrestore.models import PageOCR
from docrestore.ocr.base import OCR_RESULT_FILENAME
from docrestore.pipeline.config import LLMConfig, PIIConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.rate_controller import RateController

from docrestore.pipeline.task_manager import (
    TaskManager,
    TaskStatus,
)

from ..support.ocr_engine import FixtureOCREngine

from ..conftest import TEST_STEMS

pytestmark = pytest.mark.usefixtures("stub_canvas_stages")

_GLM_API_KEY = os.environ.get("GLM_API_KEY", "")
_GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
_LLM_API_KEY = _GEMINI_API_KEY or _GLM_API_KEY
_LLM_MODEL = "gemini/gemini-2.0-flash-exp" if _GEMINI_API_KEY else "openai/glm-5"


class BatchRecordingOCREngine:
    """记录 Pipeline 是否按 batch 调用 OCR 的测试引擎。"""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []
        self.single_calls: list[str] = []

    async def initialize(
        self, on_progress: Callable[[str], None] | None = None,
    ) -> None:
        del on_progress

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        self.single_calls.append(image_path.name)
        return await self._make_page(image_path, output_dir)

    async def ocr_batch(
        self,
        image_paths: list[Path],
        output_dir: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[PageOCR]:
        del on_progress
        self.batches.append([p.name for p in image_paths])
        return [await self._make_page(p, output_dir) for p in image_paths]

    async def shutdown(self) -> None:
        return

    @property
    def is_ready(self) -> bool:
        return True

    @staticmethod
    async def _make_page(image_path: Path, output_dir: Path) -> PageOCR:
        ocr_dir = output_dir / f"{image_path.stem}_OCR"
        ocr_dir.mkdir(parents=True, exist_ok=True)
        (ocr_dir / OCR_RESULT_FILENAME).write_text(
            f"# {image_path.stem}\n正文 {image_path.name}\n",
            encoding="utf-8",
        )
        return PageOCR(
            image_path=image_path,
            image_size=(100, 100),
            raw_text=f"# {image_path.stem}",
            regions=[],
            output_dir=ocr_dir,
            has_eos=True,
        )


@pytest.mark.usefixtures("require_ocr_data")
class TestPipelineE2E:
    """Pipeline 端到端测试（无 LLM）"""

    @pytest.mark.asyncio
    async def test_full_pipeline(
        self, pipeline_work_dir: Path
    ) -> None:
        """完整流程：OCR → 清洗 → 合并 → 输出"""
        input_dir = pipeline_work_dir / "input"
        output_dir = pipeline_work_dir / "output"

        config = PipelineConfig()
        pipeline = Pipeline(config)
        engine = FixtureOCREngine()
        pipeline.set_ocr_engine(engine)
        await pipeline.initialize()

        progress_stages: list[str] = []
        result = await pipeline.process_many(
            image_dir=input_dir,
            output_dir=output_dir,
            on_progress=lambda p: progress_stages.append(
                p.stage
            ),
        )

        await pipeline.shutdown()

        assert result.output_path.exists()
        assert result.markdown != ""

        # 断言输出包含 OCR 原始文本中的关键内容
        first_stem = TEST_STEMS[0]
        raw_text = (
            output_dir / f"{first_stem}_OCR" / OCR_RESULT_FILENAME
        ).read_text(encoding="utf-8")
        keyword = next(
            (
                line.strip()
                for line in raw_text.splitlines()
                if line.strip()
            ),
            "",
        )
        assert keyword, "OCR 原始文本为空，无法提取关键字"
        assert keyword in result.markdown

        assert "ocr" in progress_stages
        # 无 LLM 配置时不会有 refine 阶段
        assert "render" in progress_stages

        content = result.output_path.read_text(encoding="utf-8")
        assert "<!-- page:" not in content

    @pytest.mark.asyncio
    async def test_pipeline_returns_result(
        self, pipeline_work_dir: Path
    ) -> None:
        """process_many() 返回单一 PipelineResult（单文档流式）"""
        input_dir = pipeline_work_dir / "input"
        output_dir = pipeline_work_dir / "output"

        config = PipelineConfig()
        pipeline = Pipeline(config)
        engine = FixtureOCREngine()
        pipeline.set_ocr_engine(engine)
        await pipeline.initialize()

        result = await pipeline.process_many(
            image_dir=input_dir,
            output_dir=output_dir,
        )

        await pipeline.shutdown()

        assert result.output_path.exists()
        assert result.markdown != ""

    @pytest.mark.asyncio
    async def test_pipeline_no_images(
        self, tmp_path: Path
    ) -> None:
        """空目录报错"""
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()

        config = PipelineConfig()
        pipeline = Pipeline(config)
        engine = FixtureOCREngine()
        pipeline.set_ocr_engine(engine)
        await pipeline.initialize()

        with pytest.raises(FileNotFoundError):
            await pipeline.process_many(
                image_dir=empty_dir, output_dir=tmp_path
            )

        await pipeline.shutdown()


@pytest.mark.usefixtures("require_ocr_data")
class TestTaskManager:
    """TaskManager 测试"""

    @pytest.mark.asyncio
    async def test_task_lifecycle(
        self, pipeline_work_dir: Path
    ) -> None:
        """任务生命周期：创建 → 运行 → 完成"""
        input_dir = pipeline_work_dir / "input"
        output_dir = pipeline_work_dir / "output"

        config = PipelineConfig()
        pipeline = Pipeline(config)
        engine = FixtureOCREngine()
        pipeline.set_ocr_engine(engine)
        await pipeline.initialize()

        manager = TaskManager(pipeline)
        task = manager.create_task(
            image_dir=str(input_dir),
            output_dir=str(output_dir),
        )

        assert task.status == TaskStatus.PENDING
        assert manager.get_task(task.task_id) is task

        await manager.run_task(task.task_id)

        updated = manager.get_task(task.task_id)
        assert updated is not None
        assert updated.status == TaskStatus.COMPLETED
        # 单组退化：result 直接赋值
        assert updated.result is not None
        assert updated.result.markdown != ""
        assert updated.error is None

        await pipeline.shutdown()

    @pytest.mark.asyncio
    async def test_task_failure(
        self, tmp_path: Path
    ) -> None:
        """任务失败时状态为 FAILED"""
        config = PipelineConfig()
        pipeline = Pipeline(config)
        engine = FixtureOCREngine()
        pipeline.set_ocr_engine(engine)
        await pipeline.initialize()

        manager = TaskManager(pipeline)
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        task = manager.create_task(
            image_dir=str(empty_dir),
            output_dir=str(tmp_path / "out"),
        )

        await manager.run_task(task.task_id)

        assert task.status == TaskStatus.FAILED
        assert task.error is not None
        assert "FileNotFoundError" in task.error

        await pipeline.shutdown()

    def test_create_task_auto_output_dir(self) -> None:
        """output_dir 为空时自动生成"""
        config = PipelineConfig()
        pipeline = Pipeline(config)
        manager = TaskManager(pipeline)
        task = manager.create_task(
            image_dir="/some/path"
        )
        assert task.output_dir != ""
        assert task.task_id in task.output_dir

    def test_get_nonexistent_task(self) -> None:
        """查询不存在的任务返回 None"""
        config = PipelineConfig()
        pipeline = Pipeline(config)
        manager = TaskManager(pipeline)
        assert manager.get_task("nonexistent") is None


@pytest.mark.usefixtures("require_ocr_data")
@pytest.mark.skipif(
    not _LLM_API_KEY,
    reason="GLM_API_KEY 或 GEMINI_API_KEY 未设置",
)
class TestPipelineWithLLM:
    """带真实 LLM 精修的 Pipeline 端到端测试"""

    @pytest.mark.asyncio
    async def test_full_pipeline_with_llm(
        self, pipeline_work_dir: Path
    ) -> None:
        """完整流程：OCR → 清洗 → 合并 → LLM 精修 → 输出"""
        input_dir = pipeline_work_dir / "input"
        output_dir = pipeline_work_dir / "output"

        from docrestore.pipeline.config import PIIConfig

        llm_config = LLMConfig(
            model=_LLM_MODEL,
            api_key=_LLM_API_KEY,
        )
        # 禁用 PII 避免实体检测 API 失败干扰 LLM 精修测试
        pii_config = PIIConfig(enable=False)
        config = PipelineConfig(llm=llm_config, pii=pii_config)
        pipeline = Pipeline(config)
        engine = FixtureOCREngine()
        pipeline.set_ocr_engine(engine)
        await pipeline.initialize()

        progress_stages: list[str] = []

        try:
            result = await pipeline.process_many(
                image_dir=input_dir,
                output_dir=output_dir,
                on_progress=lambda p: progress_stages.append(
                    p.stage
                ),
            )
        except AuthenticationError as e:
            # API key 无效时跳过（#30 U20）：只收窄到认证错误，不再用宽 except +
            # 类型名字符串匹配把其它真实失败一并降级为 skip（避免掩盖真问题）。
            pytest.skip(f"LLM API 认证失败: {e}")

        await pipeline.shutdown()

        assert result.output_path.exists()
        assert result.markdown != ""

        assert "ocr" in progress_stages
        assert "refine" in progress_stages
        assert "render" in progress_stages

        content = result.markdown
        assert "<!-- page:" not in content

        print(
            f"\n=== LLM 精修后输出 ({len(content)} 字符) ==="
        )
        print(content[:500])
        if len(content) > 500:
            print("...")
        print(f"\n=== GAP 数量: {len(result.gaps)} ===")


class TestPipelineOCRBatch:
    """OCR producer batch 调用测试。"""

    @pytest.mark.asyncio
    async def test_ocr_producer_uses_batch_size_from_config(
        self, tmp_path: Path,
    ) -> None:
        """正式 Pipeline 按 OCRConfig.ocr_batch_size 分块调用 ocr_batch。"""
        input_dir = tmp_path / "input"
        output_dir = tmp_path / "output"
        input_dir.mkdir()
        for i in range(5):
            (input_dir / f"page{i + 1}.jpg").write_bytes(b"fake")

        config = PipelineConfig()
        config.ocr = config.ocr.model_copy(update={"ocr_batch_size": 2})
        config.content_crop = config.content_crop.model_copy(update={"enable": False})
        pipeline = Pipeline(config)
        engine = BatchRecordingOCREngine()
        pipeline.set_ocr_engine(engine)
        await pipeline.initialize()

        try:
            result = await pipeline.process_many(input_dir, output_dir)
        finally:
            await pipeline.shutdown()

        assert result.output_path.exists()
        assert engine.single_calls == []
        assert engine.batches == [
            ["page1.jpg", "page2.jpg"],
            ["page3.jpg", "page4.jpg"],
            ["page5.jpg"],
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("fenced", [False, True])
async def test_identifier_loop_respects_code_context_in_final_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fenced: bool,
) -> None:
    """正文循环可折叠；代码围栏原样保留且报告线索，逐页原始 OCR 不改变。"""
    unit = "_node_link"
    repeated = unit * 200
    fragment = (f"~~~c\nint record{repeated}(void);\n~~~"
                if fenced else f"识别结果：{repeated}")
    raw = f"# 内容\n\n{fragment}\n\n保留的正文。\n"

    class LoopEngine(BatchRecordingOCREngine):
        @staticmethod
        async def _make_page(image_path: Path, output_dir: Path) -> PageOCR:
            ocr_dir = output_dir / f"{image_path.stem}_OCR"
            ocr_dir.mkdir(parents=True)
            (ocr_dir / OCR_RESULT_FILENAME).write_text(raw, encoding="utf-8")
            return PageOCR(image_path=image_path, image_size=(100, 100),
                           raw_text=raw, output_dir=ocr_dir)

    input_dir = tmp_path / "input"
    input_dir.mkdir()
    (input_dir / "page.jpg").write_bytes(b"fixture")
    output_dir = tmp_path / "output"
    monkeypatch.setattr(RateController, "COLD_START_TIMEOUT_S", 0.5)

    async def run_in_place(func: object, *args: object, **kwargs: object) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    def run_executor_in_place(
        loop: asyncio.BaseEventLoop, executor: object, func: object, *args: object,
    ) -> asyncio.Future[object]:
        del executor
        future = loop.create_future()
        assert callable(func)
        try:
            future.set_result(func(*args))
        except BaseException as exc:
            future.set_exception(exc)
        return future

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)
    monkeypatch.setattr(asyncio.BaseEventLoop, "run_in_executor", run_executor_in_place)
    config = PipelineConfig(
        llm=LLMConfig(model="", enable_refine=False, enable_final_refine=False,
                      enable_gap_fill=False),
        pii=PIIConfig(enable=False),
    )
    config.content_crop = config.content_crop.model_copy(update={"enable": False})
    pipeline = Pipeline(config)
    pipeline.set_ocr_engine(LoopEngine())
    await pipeline.initialize()
    try:
        result = await pipeline.process_many(input_dir, output_dir)
    finally:
        await pipeline.shutdown()
    assert not result.error
    if fenced:
        assert repeated in result.markdown
        report = json.loads((output_dir / ".quality_report.json").read_text())
        assert any(
            issue["code"] == "cleaner.repeat_review" for issue in report["issues"]
        )
    else:
        assert repeated not in result.markdown
        assert f"退化重复折叠 {len(repeated)}字符" in result.markdown
    assert "保留的正文。" in result.markdown
    assert (output_dir / "page_OCR" / OCR_RESULT_FILENAME).read_text() == raw
