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

"""代码模式 HTTP 端到端验收：API 入口 → files-index.json + files/ 真落盘。

之前 routes 算了 code_cfg 但没透传给 TaskManager，pipeline 永远走文档分支，
输出只有 document.md 而没有源文件。本测试模拟真实链路：
  POST /tasks (code.enable=true)
    → TaskManager.create_task
    → run_task → Pipeline.process_tree
    → _stream_pipeline 走 _code_pipeline 分支
    → render_code_files 写 files-index.json + files/

OCR 用测试内构造的 lines.jsonl 注入 text_lines（绕过 GPU/PaddleOCR）。
LLM 关闭（model=""）避免依赖网络/key；只验证规则引擎产物正确。
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from docrestore.api import routes
from docrestore.api.routes import router, set_task_manager
from docrestore.api.upload import UploadRuntime, upload_router
from docrestore.pipeline.config import (
    CodeRestoreConfig, CustomWord, LLMConfig, OCRConfig, PIIConfig, PipelineConfig,
)
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import TaskManager
from docrestore.processing.code_diagnostics import diagnose_text

from tests.support.code_ocr_engine import CodeFixtureOCREngine

_FIXTURE_STEM = "code_fixture_page"


def _write_code_fixture(
    tmp_path: Path, code_lines: list[str] | None = None,
) -> tuple[Path, Path]:
    """在 tmp_path 内构造代码模式所需图片和 OCR lines，不依赖 output。"""
    from PIL import Image

    image_dir = tmp_path / "imgs"
    lines_root = tmp_path / "lines"
    lines_dir = lines_root / _FIXTURE_STEM
    image_dir.mkdir()
    lines_dir.mkdir(parents=True)

    Image.new("RGB", (1200, 800), color="white").save(
        image_dir / f"{_FIXTURE_STEM}.jpg",
    )

    rows: list[dict[str, object]] = [{
        "bbox": [100, 50, 900, 80],
        "text": "app > core > widget > foo.cc",
        "score": 0.99,
    }]
    code_lines = code_lines or [
        "#include <stdint.h>",
        "namespace media {",
        "int WidgetValue() {",
        "  return 42;",
        "}",
        "}  // namespace media",
    ]
    for idx, text in enumerate(code_lines, start=1):
        y1 = 120 + idx * 30
        rows.append({"bbox": [100, y1, 130, y1 + 24], "text": str(idx), "score": 0.99})
        rows.append({"bbox": [180, y1, 900, y1 + 24], "text": text, "score": 0.99})

    (lines_dir / "lines.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return image_dir, lines_root


@pytest.mark.skipif(shutil.which("g++") is None, reason="需要本机 g++ 比较 C++ 诊断")
@pytest.mark.parametrize("worse", [False, True])
async def test_private_code_repair_compiles_local_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, worse: bool,
) -> None:
    """两个标识符共用展示代号，真实编译器分别审核修复及审计补丁。"""
    first, second, display = "private_left", "private_right", "sample_value"
    lines = [
        "int left() {", f"int {first} = 1;", f"return {first};", "}",
        "int right() {", f"int {second} = 2;", f"return {second}", "}",
    ]
    images, line_dir = _write_code_fixture(tmp_path, lines)
    llm = LLMConfig(provider="cloud", model="stub", api_key="fixture")
    cfg = PipelineConfig(
        llm=llm, ocr=OCRConfig(model="stub", enable_content_crop=False),
    )
    pipe = Pipeline(cfg)
    pipe.set_ocr_engine(CodeFixtureOCREngine(line_dir))
    pii = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=word, code=display) for word in (first, second)
    ])
    sent: list[str] = []
    wire_lines: dict[int, str] = {}

    async def echo(*, messages: list[dict[str, str]], **_: object) -> SimpleNamespace:
        user = messages[-1]["content"]
        sent.append(user)
        data = json.loads(user)
        if "edit_range" in data:
            for numbered in data["local_lines"]:
                n, text = numbered.split(": ", 1)
                wire_lines[int(n)] = text
            changed = wire_lines[7] + ";"
            if worse:
                changed += "\nint = ;\nint = ;\nint = ;"
            reply = {"patch": {"start_line": 7, "end_line": 7,
                               "replacement_lines": changed.splitlines()},
                     "unresolved": [{"line": 2, "note": "核对数值"}]}
        else:
            reply = {"patches": [{
                "start_line": 2, "end_line": 2,
                "replacement_lines": [wire_lines[2].replace("= 1", "= 7")],
            }]}
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(reply)), finish_reason="stop",
        )])

    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", echo)
    out = tmp_path / "out"
    with patch(
        "docrestore.llm.code_repair.diagnose_text", wraps=diagnose_text,
    ) as compiler:
        await pipe.process_many(
            images, out, llm=llm, pii=pii, code=CodeRestoreConfig(enable=True),
        )
    assert len(sent) == 2
    for message in sent:
        assert all(term not in message for term in (first, second, display))
        for diagnostic in json.loads(message)["diagnostics"]:
            assert diagnostic["summary"] == ""
            assert all(item["message"] == "" for item in diagnostic["items"])
            assert diagnostic["status"]
    assert compiler.call_count == (2 if worse else 3)
    for call in compiler.call_args_list:
        local = call.kwargs["text"]
        assert first in local
        assert second in local
        assert display not in local
    files = json.loads((out / "files-index.json").read_text("utf-8"))
    assert len(files) == 1
    flags = files[0]["flags"]
    assert ("code.repair.reject_diagnostic_worse" in flags) is worse
    assert "code.audit.patches=1" in flags
    published = (out / "files" / files[0]["path"]).read_text("utf-8")
    assert first not in published
    assert second not in published
    assert published.count(display) == 4
    assert f"{display} = 7;" in published
    assert published.count(f"return {display};") == (1 if worse else 2)


@pytest.mark.parametrize(("has_header", "ner_available"), [
    (False, False), (True, False), (False, True),
])
async def test_code_refine_entity_gate_and_partial_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, has_header: bool,
    ner_available: bool,
) -> None:
    """请求字段或路径未完成实体检查时，禁止外发且只交付带提示的部分稿。"""
    from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE
    from docrestore.privacy import document as document_mod
    from docrestore.privacy import guard as guard_mod
    from docrestore.privacy.ner import EntityOccurrence, NERUnavailableError

    body = [
        "#include <stdint.h>", "namespace media {", "int answer() {",
        "  return 42;", "}", "}",
    ]
    lines = (["// Author: Morgan Reed"] if has_header else []) + body
    images, line_dir = _write_code_fixture(tmp_path, lines)
    llm = LLMConfig(provider="cloud", model="stub", api_key="fixture")
    pipe = Pipeline(PipelineConfig(
        llm=llm, ocr=OCRConfig(model="stub", enable_content_crop=False),
    ))
    pipe.set_ocr_engine(CodeFixtureOCREngine(line_dir))

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            del text
            return [], []

        def detect_occurrences(
            self, text: str, **_options: bool,
        ) -> tuple[EntityOccurrence, ...]:
            del text
            return ()

    def detector(_: object) -> Detector:
        if not ner_available:
            raise NERUnavailableError("synthetic")
        return Detector()

    monkeypatch.setattr(guard_mod, "get_detector", detector)
    monkeypatch.setattr(document_mod, "get_detector", detector)
    corrected = "\n".join(body).replace("return 42", "return 43")
    response = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=json.dumps({
            "corrected_code": corrected, "corrections": [], "unresolved": [],
        })), finish_reason="stop",
    )])
    from unittest.mock import AsyncMock

    send = AsyncMock(return_value=response)
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    out = tmp_path / "out"
    result = await pipe.process_many(
        images, out, llm=llm, pii=PIIConfig(enable=True),
        code=CodeRestoreConfig(enable=True),
    )
    if not ner_available:
        send.assert_not_awaited()
        assert result.entity_check_incomplete
        assert not (out / "files-index.json").exists()
        assert not (out / "files").exists()
        markdown = result.output_path.read_text("utf-8")
        assert markdown.startswith(INCOMPLETE_ENTITY_NOTICE)
        assert "return 42" in markdown
    else:
        assert not result.entity_check_incomplete
        files = json.loads((out / "files-index.json").read_text("utf-8"))
        published = (out / "files" / files[0]["path"]).read_text("utf-8")
        send.assert_awaited_once()
        assert "return 43" in published


@pytest.fixture
def code_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """构造自包含代码模式 fixture：(image_dir, lines_root)。"""
    return _write_code_fixture(tmp_path)


@pytest.fixture
def code_image_dir(code_fixture: tuple[Path, Path]) -> Path:
    """返回含测试图片的目录。"""
    image_dir, _ = code_fixture
    return image_dir


@pytest.fixture
async def code_api_client(
    tmp_path: Path,
    code_fixture: tuple[Path, Path],
) -> AsyncIterator[AsyncClient]:
    """使用 CodeFixtureOCREngine + 关闭 LLM 的 API client。

    关掉 LLM (model="") 让 _code_pipeline 跳过 CodeLLMRefiner —— 这样测试不
    依赖外部 API key，只验证 routes/TaskManager/Pipeline/render_code_files
    的核心链路。LLM 路径有单独的 cloud/local 单元测试覆盖。
    """
    _, lines_root = code_fixture
    config = PipelineConfig(
        llm=LLMConfig(model=""),
        db_path=str(tmp_path / "test.db"),
    )
    pipeline = Pipeline(config)
    engine = CodeFixtureOCREngine(lines_root)
    pipeline.set_ocr_engine(engine)
    await pipeline.initialize()

    manager = TaskManager(pipeline)
    set_task_manager(manager)

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.include_router(upload_router, prefix="/api/v1")
    app.state.upload_runtime = UploadRuntime(manager.storage)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        yield ac

    await pipeline.shutdown()
    set_task_manager(None)


async def _wait_until_terminal(
    client: AsyncClient,
    task_id: str,
    timeout_s: float = 30.0,
) -> str:
    """轮询任务状态到 completed/failed，返回最终状态。"""
    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        resp = await client.get(f"/api/v1/tasks/{task_id}")
        assert resp.status_code == 200, resp.text
        status: str = resp.json()["status"]
        if status in ("completed", "failed"):
            return status
        await asyncio.sleep(0.05)
    pytest.fail(f"task {task_id} 超时未结束（{timeout_s}s）")
    return "timeout"  # unreachable, silence mypy


class TestCodeModeE2E:
    """端到端：HTTP API 入口 → 文件系统产物。"""

    @pytest.mark.asyncio
    async def test_files_index_and_dir_emitted(
        self,
        code_api_client: AsyncClient,
        code_image_dir: Path,
        tmp_path: Path,
    ) -> None:
        """POST /tasks(code.enable=true) → files-index.json + files/ 真落盘。"""
        out_dir = tmp_path / "out"

        resp = await code_api_client.post(
            "/api/v1/tasks",
            json={
                "image_dir": str(code_image_dir),
                "output_dir": str(out_dir),
                "code": {"enable": True},
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]

        status = await _wait_until_terminal(code_api_client, task_id)
        mgr = routes._task_manager
        snapshot = mgr._tasks[task_id] if mgr is not None else None
        assert status == "completed", (
            f"task 未成功，状态={status}；task={snapshot}"
        )

        # 关键断言 1：files-index.json 真落盘（文档模式不会有这个文件）
        index_path = out_dir / "files-index.json"
        assert index_path.exists(), (
            f"代码模式产物 files-index.json 未生成；out_dir 内容: "
            f"{sorted(p.name for p in out_dir.iterdir())}"
        )

        # 关键断言 2：files/ 目录有源文件
        files_dir = out_dir / "files"
        assert files_dir.exists(), "files/ 目录未生成"
        emitted = [p for p in files_dir.rglob("*") if p.is_file()]
        assert len(emitted) >= 1, (
            f"files/ 下无源文件；index={json.loads(index_path.read_text())}"
        )

        # 关键断言 3：index 内容合法（与 AGE-52 验收一致）
        index = json.loads(index_path.read_text(encoding="utf-8"))
        assert isinstance(index, list)
        assert index, "files-index.json 为空"
        required = {"path", "filename", "language", "source_pages",
                    "line_count", "line_no_range", "flags"}
        for entry in index:
            assert required.issubset(entry)

        # 关键断言 4：示例 路径出现（spike 数据特征）
        all_paths = " ".join(e["path"] for e in index)
        assert "app/core/widget" in all_paths, (
            f"未恢复 示例 路径，paths: {all_paths}"
        )

    @pytest.mark.asyncio
    async def test_code_mode_off_falls_back_to_doc(
        self,
        code_api_client: AsyncClient,
        code_image_dir: Path,
        tmp_path: Path,
    ) -> None:
        """code.enable=false / 不传 → 走文档分支，不应有 files-index.json。

        守护反向兼容：禁用代码模式时旧文档行为不破。
        """
        out_dir = tmp_path / "out_doc"

        resp = await code_api_client.post(
            "/api/v1/tasks",
            json={
                "image_dir": str(code_image_dir),
                "output_dir": str(out_dir),
                # 不传 code 字段
            },
        )
        assert resp.status_code == 200
        task_id = resp.json()["task_id"]
        # 文档模式会因为 spike OCR 无 raw_text 失败；这里只关心**没有**走代码分支
        # （即 files-index.json 不该出现）。所以不强求 completed。
        await _wait_until_terminal(
            code_api_client, task_id, timeout_s=10.0,
        )
        assert not (out_dir / "files-index.json").exists()

    @pytest.mark.asyncio
    async def test_update_code_file_saves_under_files_dir(
        self,
        code_api_client: AsyncClient,
        code_image_dir: Path,
        tmp_path: Path,
    ) -> None:
        """PUT /tasks/{id}/files/{path} 只能保存已生成的代码文件。"""
        out_dir = tmp_path / "out_edit"

        resp = await code_api_client.post(
            "/api/v1/tasks",
            json={
                "image_dir": str(code_image_dir),
                "output_dir": str(out_dir),
                "code": {"enable": True},
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]
        assert await _wait_until_terminal(code_api_client, task_id) == "completed"

        index_resp = await code_api_client.get(f"/api/v1/tasks/{task_id}/files-index")
        assert index_resp.status_code == 200, index_resp.text
        file_path = index_resp.json()[0]["path"]
        assert isinstance(file_path, str)

        new_content = "int changed() {\n  return 7;\n}\n"
        save_resp = await code_api_client.put(
            f"/api/v1/tasks/{task_id}/files/{file_path}",
            json={"content": new_content},
        )
        assert save_resp.status_code == 200, save_resp.text

        file_resp = await code_api_client.get(
            f"/api/v1/tasks/{task_id}/files/{file_path}",
        )
        assert file_resp.status_code == 200, file_resp.text
        assert file_resp.text == new_content

        updated_index = json.loads(
            (out_dir / "files-index.json").read_text(encoding="utf-8"),
        )
        assert updated_index[0]["line_count"] == 4
        assert updated_index[0]["line_no_range"] == [1, 4]

        blocked_resp = await code_api_client.put(
            f"/api/v1/tasks/{task_id}/files/%2E%2E/document.md",
            json={"content": "bad"},
        )
        assert blocked_resp.status_code == 404
        assert (out_dir / "document.md").read_text(encoding="utf-8") != "bad"
