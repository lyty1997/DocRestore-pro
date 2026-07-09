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

"""``?formats=json`` 下载 zip 集成测试（#5）。

覆盖：json 进白名单（注册表自动纳入）、document.json 入 zip 且可解析、
代码模式 doc_dir 跳过 json 不失败整包、json 与 markdown 一并入 zip。
断言从构造输入派生（bbox / schema），不写死数据集关键词。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from docrestore.api.routes import _build_result_zip_bytes, _parse_export_formats
from docrestore.output.layout_sidecar import (
    DocLayout,
    LayoutBlock,
    LayoutPage,
    write_doc_layout,
)

_MD = "# 汇总标题\n\n正文一段落。\n"
_TITLE_BBOX = (0, 0, 800, 60)


def _names(data: bytes) -> set[str]:
    return set(zipfile.ZipFile(io.BytesIO(data)).namelist())


def _make_doc(out: Path) -> None:
    """最小 doc 模式 output_dir：document.md + 页锚点预览版 + .layout.json。"""
    out.mkdir(parents=True, exist_ok=True)
    (out / "document.md").write_text(_MD, encoding="utf-8")
    (out / ".document.anchored.md").write_text(
        f"<!-- page: P1.jpg -->\n{_MD}", encoding="utf-8",
    )
    write_doc_layout(out, DocLayout(pages=[LayoutPage(
        filename="P1.jpg", image_size=(800, 600),
        blocks=[LayoutBlock(_TITLE_BBOX, "paragraph_title", "汇总标题")],
    )]))


def _make_code_doc(out: Path) -> None:
    """代码模式 output_dir：document.md（兼容）+ files-index.json 标识。"""
    out.mkdir(parents=True, exist_ok=True)
    (out / "document.md").write_text("# 兼容 markdown\n", encoding="utf-8")
    (out / "files-index.json").write_text("[]", encoding="utf-8")


def test_json_format_whitelisted() -> None:
    """注册 JsonExporter 后 ``?formats=json`` 通过 fail-closed 白名单。"""
    assert _parse_export_formats("json") == ["json"]


def test_json_in_zip_and_parsable(tmp_path: Path) -> None:
    """document.json 入 zip，可解析且 schema/几何符合契约。"""
    out = tmp_path / "doc"
    _make_doc(out)
    data = _build_result_zip_bytes(out, [], export_formats=["json"])
    assert "document.json" in _names(data)
    payload = json.loads(
        zipfile.ZipFile(io.BytesIO(data)).read("document.json"),
    )
    assert payload["schema_version"] == 1
    assert payload["mode"] == "doc"
    assert payload["document"]["blocks"][0]["geometry"]["bbox"] == list(
        _TITLE_BBOX,
    )


def test_code_doc_json_skipped(tmp_path: Path) -> None:
    """代码模式 doc_dir：跳过 json（不失败整包），zip 无 document.json。"""
    out = tmp_path / "code"
    _make_code_doc(out)
    data = _build_result_zip_bytes(out, [], export_formats=["json"])
    names = _names(data)
    assert "document.json" not in names
    assert "document.md" in names  # 其余产物照常


def test_json_alongside_markdown(tmp_path: Path) -> None:
    """混合：markdown + json 一并入 zip。"""
    out = tmp_path / "doc2"
    _make_doc(out)
    names = _names(_build_result_zip_bytes(out, [], export_formats=["json"]))
    assert {"document.md", "document.json"} <= names
