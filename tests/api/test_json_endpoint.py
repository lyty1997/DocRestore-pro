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

"""对外 JSON 端点测试（#5）：``/result.json`` 与 ``/results/{i}/result.json``。

覆盖：任务不存在 404 / 未完成 404 / 命中 200（mode+几何+layout）/
detail=content 省 geometry+layout / detail 非法 422 / 代码模式 404
JSON_NOT_AVAILABLE / 多文档按索引 200 + 越界 400。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient

from docrestore.api import routes
from docrestore.api.errors import ApiBusinessError, APIErrorCode
from docrestore.models import PipelineResult
from docrestore.output.layout_sidecar import (
    DocLayout,
    LayoutBlock,
    LayoutPage,
    write_doc_layout,
)
from docrestore.pipeline.task_manager import Task, TaskStatus

_MD = "# 报告标题\n\n正文段落内容。\n"
_TITLE_BBOX = (0, 0, 800, 60)


def _write_doc(root: Path) -> Path:
    """写 document.md + 带页锚点预览版 + .layout.json，返回 document.md 路径。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "document.md").write_text(_MD, encoding="utf-8")
    (root / ".document.anchored.md").write_text(
        f"<!-- page: P1.jpg -->\n{_MD}", encoding="utf-8",
    )
    write_doc_layout(root, DocLayout(pages=[LayoutPage(
        filename="P1.jpg", image_size=(800, 600),
        blocks=[
            LayoutBlock(_TITLE_BBOX, "paragraph_title", "报告标题"),
            LayoutBlock((0, 100, 800, 300), "text", "正文段落内容"),
        ],
    )]))
    return root / "document.md"


def _inject(
    task_id: str,
    output_dir: Path,
    results: list[PipelineResult],
    status: TaskStatus = TaskStatus.COMPLETED,
) -> None:
    """注入一个带结果的 Task。"""
    assert routes._task_manager is not None
    task = Task(
        task_id=task_id, status=status,
        image_dir=str(output_dir / "imgs"), output_dir=str(output_dir),
    )
    task.results = results
    routes._task_manager._tasks[task_id] = task


@pytest.mark.asyncio
async def test_missing_task_404(api_client: AsyncClient) -> None:
    resp = await api_client.get("/api/v1/tasks/ghost/result.json")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_result_json_ok(api_client: AsyncClient, tmp_path: Path) -> None:
    """完成任务：200，mode=doc + 标题块几何命中 + layout 透传。"""
    out = tmp_path / "out"
    doc_md = _write_doc(out)
    _inject("t-json", out, [
        PipelineResult(output_path=doc_md, markdown=_MD, doc_dir=""),
    ])
    resp = await api_client.get("/api/v1/tasks/t-json/result.json")
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "doc"
    assert data["schema_version"] == 1
    assert data["document"]["markdown"] == _MD
    assert data["document"]["blocks"][0]["geometry"]["bbox"] == list(_TITLE_BBOX)
    assert "layout" in data


@pytest.mark.asyncio
async def test_detail_content(api_client: AsyncClient, tmp_path: Path) -> None:
    """detail=content：省 layout + 块级 geometry。"""
    out = tmp_path / "out2"
    doc_md = _write_doc(out)
    _inject("t-json2", out, [
        PipelineResult(output_path=doc_md, markdown=_MD, doc_dir=""),
    ])
    resp = await api_client.get(
        "/api/v1/tasks/t-json2/result.json?detail=content",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "layout" not in data
    assert all("geometry" not in b for b in data["document"]["blocks"])


@pytest.mark.asyncio
async def test_invalid_detail_422(api_client: AsyncClient, tmp_path: Path) -> None:
    """detail 非法值 → 422（Literal 查询参数校验）。"""
    out = tmp_path / "out3"
    doc_md = _write_doc(out)
    _inject("t-json3", out, [
        PipelineResult(output_path=doc_md, markdown=_MD, doc_dir=""),
    ])
    resp = await api_client.get(
        "/api/v1/tasks/t-json3/result.json?detail=bogus",
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_not_completed_404(api_client: AsyncClient, tmp_path: Path) -> None:
    """未完成任务 → 404。"""
    out = tmp_path / "out4"
    doc_md = _write_doc(out)
    _inject(
        "t-json4", out,
        [PipelineResult(output_path=doc_md, markdown=_MD)],
        status=TaskStatus.PROCESSING,
    )
    resp = await api_client.get("/api/v1/tasks/t-json4/result.json")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_code_mode_404(api_client: AsyncClient, tmp_path: Path) -> None:
    """代码模式（files-index.json）→ 404 JSON_NOT_AVAILABLE。"""
    out = tmp_path / "out5"
    out.mkdir()
    (out / "document.md").write_text("# 兼容 markdown\n", encoding="utf-8")
    (out / "files-index.json").write_text("[]", encoding="utf-8")
    _inject("t-code", out, [
        PipelineResult(output_path=out / "document.md", markdown="x", doc_dir=""),
    ])
    resp = await api_client.get("/api/v1/tasks/t-code/result.json")
    assert resp.status_code == 404
    # fixture app 未注册自定义错误处理器 → 走默认 detail（含 code 语义短语）
    assert "结构化 JSON" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_results_index(api_client: AsyncClient, tmp_path: Path) -> None:
    """多文档：按索引取 200；越界 400。"""
    out = tmp_path / "outm"
    md0 = _write_doc(out / "docA")
    md1 = _write_doc(out / "docB")
    _inject("t-multi", out, [
        PipelineResult(output_path=md0, markdown="a", doc_dir="docA"),
        PipelineResult(output_path=md1, markdown="b", doc_dir="docB"),
    ])
    resp = await api_client.get("/api/v1/tasks/t-multi/results/1/result.json")
    assert resp.status_code == 200
    assert resp.json()["mode"] == "doc"

    oob = await api_client.get("/api/v1/tasks/t-multi/results/9/result.json")
    assert oob.status_code == 400


@pytest.mark.asyncio
async def test_index_oob_distinct_error_code(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """#5 审查 F8：越界用 400 + 专属码 TASK_RESULT_INDEX_OUT_OF_RANGE（区别未就绪）。"""
    out = tmp_path / "oob"
    md0 = _write_doc(out / "docA")
    _inject("t-oob", out, [
        PipelineResult(output_path=md0, markdown="a", doc_dir="docA"),
    ])
    resp = await api_client.get("/api/v1/tasks/t-oob/results/9/result.json")
    assert resp.status_code == 400
    # fixture app 未挂自定义 handler，HTTP body 无 code → 直接调用断言机器码
    with pytest.raises(ApiBusinessError) as ei:
        await routes.get_result_index_json("t-oob", 9)
    assert ei.value.code == APIErrorCode.TASK_RESULT_INDEX_OUT_OF_RANGE


@pytest.mark.asyncio
async def test_index_code_mode_json_not_available(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """#5 审查 F7：代码模式子文档经索引端点也应 404 JSON_NOT_AVAILABLE（非未就绪）。"""
    out = tmp_path / "codeidx"
    (out / "docA").mkdir(parents=True)
    (out / "docA" / "document.md").write_text("# 兼容\n", encoding="utf-8")
    (out / "docA" / "files-index.json").write_text("[]", encoding="utf-8")
    _inject("t-codeidx", out, [
        PipelineResult(
            output_path=out / "docA" / "document.md",
            markdown="", doc_dir="docA",
        ),
    ])
    resp = await api_client.get(
        "/api/v1/tasks/t-codeidx/results/0/result.json",
    )
    assert resp.status_code == 404
    assert "结构化 JSON" in resp.json()["detail"]  # JSON_NOT_AVAILABLE 语义
