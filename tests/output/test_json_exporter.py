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

"""``build_document_json`` 三层重组测试（JSON 导出 #5）。

覆盖：doc 模式内容 ⊕ 几何 ⊕ 语义重组（文字块 text_fuzzy、图片块 image_ref、
精确源页、pages/warnings/gaps/redaction 透出、layout 透传）；detail=content 省
geometry+layout；ppt 模式判别 + 几何；code 模式抛 JsonExportNotAvailable。
断言从构造输入派生（bbox / 文本 / 页名），不写死数据集标识符。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.output.doc_meta_sidecar import (
    DocMeta,
    GapSummary,
    WarningEntry,
    write_doc_meta,
)
from docrestore.output.exporters.json_exporter import (
    JsonExportNotAvailable,
    _parse_blocks,
    build_document_json,
)
from docrestore.output.layout_sidecar import (
    DocLayout,
    LayoutBlock,
    LayoutPage,
    write_doc_layout,
)
from docrestore.output.ppt_layout import (
    PptLayout,
    PptLayoutPage,
    PptLayoutRegion,
    write_ppt_layout,
)

# ── 构造输入（断言从这些派生）───────────────────────────────
_PAGE = "IMG_0001.JPG"
_HEADING = "工作报告"
_PARA = "第二季度销售额同比增长了很多。"
_IMG_REL = "images/p1_1.jpg"
_IMG_SIZE = (1000, 2000)
_TITLE_BBOX = (10, 10, 900, 60)
_PARA_BBOX = (10, 100, 900, 200)
_IMG_BBOX = (10, 300, 900, 800)

_DOC_MD = f"# {_HEADING}\n\n{_PARA}\n\n![图1]({_IMG_REL})\n"
_ANCHORED = f"<!-- page: {_PAGE} -->\n{_DOC_MD}"


def _setup_doc(root: Path) -> Path:
    """写 document.md + 带页锚点预览版 + .layout.json + .doc_meta.json + images/。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "document.md").write_text(_DOC_MD, encoding="utf-8")
    (root / ".document.anchored.md").write_text(_ANCHORED, encoding="utf-8")
    images = root / "images"
    images.mkdir()
    (images / "p1_1.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg-bytes")

    # 几何：raw OCR 文字与精修文轻微不同（标题一致；正文缺句号）模拟三轮清洗
    layout = DocLayout(pages=[LayoutPage(
        filename=_PAGE,
        image_size=_IMG_SIZE,
        blocks=[
            LayoutBlock(bbox=_TITLE_BBOX, label="paragraph_title", text=_HEADING),
            LayoutBlock(
                bbox=_PARA_BBOX, label="text",
                text="第二季度销售额同比增长了很多",
            ),
            LayoutBlock(
                bbox=_IMG_BBOX, label="image", text="", image_ref=_IMG_REL,
            ),
        ],
    )])
    write_doc_layout(root, layout)

    write_doc_meta(root, DocMeta(
        gaps=[GapSummary(after_image="IMG_0002.JPG", filled=True)],
        warnings=[WarningEntry(code="SEGMENT_TRUNCATED", params={"n": 1})],
    ))
    return root / "document.md"


def test_doc_mode_full_recombine(tmp_path: Path) -> None:
    """doc 模式：三层重组 + 分类型几何命中 + 语义透出 + layout 透传。"""
    doc_md = _setup_doc(tmp_path / "out")
    payload = build_document_json(doc_md, tmp_path / "out" / "images")

    assert payload["mode"] == "doc"
    assert payload["schema_version"] == 1
    document = payload["document"]
    assert isinstance(document, dict)
    assert document["title"] == _HEADING
    assert document["markdown"] == _DOC_MD  # 顶层 markdown = 剥除版原文

    blocks = document["blocks"]
    assert isinstance(blocks, list)
    assert [b["type"] for b in blocks] == ["heading", "paragraph", "image"]

    # 标题：文字模糊命中 paragraph_title 几何块 + 精确页
    heading_geo = blocks[0]["geometry"]
    assert heading_geo["page"] == _PAGE
    assert heading_geo["bbox"] == list(_TITLE_BBOX)
    assert heading_geo["image_size"] == list(_IMG_SIZE)
    assert heading_geo["match"]["method"] == "text_fuzzy"
    assert heading_geo["match"]["score"] >= 0.5

    # 正文：raw 缺句号仍模糊命中
    assert blocks[1]["geometry"]["bbox"] == list(_PARA_BBOX)
    assert blocks[1]["geometry"]["match"]["method"] == "text_fuzzy"

    # 图片：image_ref 精确命中
    img_geo = blocks[2]["geometry"]
    assert img_geo["bbox"] == list(_IMG_BBOX)
    assert img_geo["match"] == {"method": "image_ref", "score": 1.0}

    # pages / 语义 / layout 透传
    assert payload["pages"] == [
        {"filename": _PAGE, "image_size": list(_IMG_SIZE), "block_count": 3},
    ]
    assert payload["warnings"] == [
        {"code": "SEGMENT_TRUNCATED", "params": {"n": 1}},
    ]
    assert payload["gaps"] == [{"after_image": "IMG_0002.JPG", "filled": True}]
    assert payload["redaction_summary"] == []
    assert "layout" in payload

    # assets：被引用图片存在
    assets = payload["assets"]
    assert isinstance(assets, list)
    assert any(a["path"] == _IMG_REL and a["exists"] is True for a in assets)


def test_detail_content_omits_geometry_and_layout(tmp_path: Path) -> None:
    """detail=content：省 layout + 块级 geometry，保留内容/语义字段。"""
    doc_md = _setup_doc(tmp_path / "out")
    payload = build_document_json(
        doc_md, tmp_path / "out" / "images", detail="content",
    )
    assert "layout" not in payload
    document = payload["document"]
    assert isinstance(document, dict)
    blocks = document["blocks"]
    assert isinstance(blocks, list)
    assert all("geometry" not in b for b in blocks)
    # 内容 + 语义仍在
    assert document["markdown"] == _DOC_MD
    assert payload["gaps"] == [{"after_image": "IMG_0002.JPG", "filled": True}]


def test_ppt_mode_detected_and_geometry(tmp_path: Path) -> None:
    """存在 .ppt_layout.json → mode=ppt，几何按 region content 模糊匹配。"""
    out = tmp_path / "out"
    out.mkdir()
    (out / "document.md").write_text(f"# {_HEADING}\n", encoding="utf-8")
    (out / ".document.anchored.md").write_text(
        f"<!-- page: {_PAGE} -->\n# {_HEADING}\n", encoding="utf-8",
    )
    write_ppt_layout(out, PptLayout(
        slide_size_emu=(9144000, 6858000),
        pages=[PptLayoutPage(
            filename=_PAGE,
            image_size=_IMG_SIZE,
            regions=[PptLayoutRegion(
                bbox=_TITLE_BBOX, label="paragraph_title", content=_HEADING,
            )],
        )],
    ))
    payload = build_document_json(out / "document.md", out / "images")

    assert payload["mode"] == "ppt"
    document = payload["document"]
    assert isinstance(document, dict)
    blocks = document["blocks"]
    assert isinstance(blocks, list)
    assert blocks[0]["geometry"]["bbox"] == list(_TITLE_BBOX)
    assert blocks[0]["geometry"]["page"] == _PAGE


def test_code_mode_raises(tmp_path: Path) -> None:
    """存在 files-index.json（代码模式产物）→ 抛 JsonExportNotAvailable。"""
    out = tmp_path / "out"
    out.mkdir()
    (out / "document.md").write_text("# 兼容 markdown\n", encoding="utf-8")
    (out / "files-index.json").write_text("[]", encoding="utf-8")
    with pytest.raises(JsonExportNotAvailable):
        build_document_json(out / "document.md", out / "images")


def test_missing_geometry_degrades_to_page_only(tmp_path: Path) -> None:
    """有页锚点但无 .layout.json：块 geometry 退化为 page_only（页精确、bbox 空）。"""
    out = tmp_path / "out"
    out.mkdir()
    (out / "document.md").write_text(f"# {_HEADING}\n\n{_PARA}\n", encoding="utf-8")
    (out / ".document.anchored.md").write_text(
        f"<!-- page: {_PAGE} -->\n# {_HEADING}\n\n{_PARA}\n", encoding="utf-8",
    )
    payload = build_document_json(out / "document.md", out / "images")

    assert payload["mode"] == "doc"
    assert payload["pages"] == []
    document = payload["document"]
    assert isinstance(document, dict)
    blocks = document["blocks"]
    assert isinstance(blocks, list)
    geo = blocks[0]["geometry"]
    assert geo["page"] == _PAGE
    assert geo["bbox"] is None
    assert geo["match"]["method"] == "page_only"
    assert "layout" not in payload


def test_parse_blocks_page_attribution_no_blank_line() -> None:
    """#5 审查 F3：marker+body 无空行相接时，上一页尾段仍归旧页（不串页）。"""
    p1, p2 = "p1.JPG", "p2.JPG"
    t1, t2 = "第一页尾段内容", "第二页首段内容"
    md = f"<!-- page: {p1} -->\n{t1}\n<!-- page: {p2} -->\n{t2}\n"
    by_text = {b.payload.get("text"): b.page for b in _parse_blocks(md)}
    # 派生断言：各段归属其所在页锚点，不被后一个 marker 串走
    assert by_text[t1] == p1
    assert by_text[t2] == p2


def test_consume_table_strips_interior_marker_and_tracks_page() -> None:
    """#5 审查 F4：跨页表格内的锚点被剥除（不泄漏进 html），表格后正文继承新页。"""
    p1, p2 = "pa.jpg", "pb.jpg"
    tail = "表格之后的尾段"
    md = (
        f"<!-- page: {p1} -->\n"
        "<table><tr><td>行1</td></tr>\n"
        f"<!-- page: {p2} -->\n"
        "<tr><td>行2</td></tr></table>\n"
        f"{tail}\n"
    )
    blocks = _parse_blocks(md)
    table = next(b for b in blocks if b.type == "html_table")
    assert "page:" not in str(table.payload["html"])  # 内联锚点不泄漏进 html
    assert table.page == p1  # 表格归起始页
    tail_block = next(b for b in blocks if b.payload.get("text") == tail)
    assert tail_block.page == p2  # 表格跨页后尾段继承新页


def test_single_line_html_table_does_not_swallow_following_text() -> None:
    """单行 ``<table>...</table>`` 应立即闭合，不吞掉后续段落。"""
    page = "table.jpg"
    tail = "表格之后的独立段落"
    md = (
        f"<!-- page: {page} -->\n"
        "<table><tr><td>单元格</td></tr></table>\n"
        f"{tail}\n"
    )

    blocks = _parse_blocks(md)

    assert [b.type for b in blocks] == ["html_table", "paragraph"]
    table = blocks[0]
    assert tail not in str(table.payload["html"])
    assert blocks[1].payload.get("text") == tail
    assert blocks[1].page == page


def test_consume_code_fence_strips_interior_marker_and_tracks_page() -> None:
    """#5 审查 F4：跨页代码围栏内的锚点被剥除，围栏后正文继承新页。"""
    p1, p2 = "c1.jpg", "c2.jpg"
    tail = "围栏之后的尾段"
    md = (
        f"<!-- page: {p1} -->\n"
        "```py\ncode_line_1\n"
        f"<!-- page: {p2} -->\n"
        "code_line_2\n```\n"
        f"{tail}\n"
    )
    blocks = _parse_blocks(md)
    code = next(b for b in blocks if b.type == "code")
    assert "page:" not in str(code.payload["text"])  # 锚点不泄漏进 code text
    assert code.page == p1
    tail_block = next(b for b in blocks if b.payload.get("text") == tail)
    assert tail_block.page == p2
