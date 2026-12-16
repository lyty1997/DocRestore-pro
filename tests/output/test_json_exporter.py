# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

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
from docrestore.output.exporters.base import pandoc_source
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


@pytest.mark.parametrize("tag", ["code", "pre"])
def test_example_does_not_supply_document_title(tmp_path: Path, tag: str) -> None:
    doc = tmp_path / "document.md"
    text = f"<{tag}>\n\n# 示例标题\n\n</{tag}>\n\n# 真标题\n"
    doc.write_text(text)
    document = build_document_json(doc, tmp_path / "images")["document"]
    assert isinstance(document, dict)
    assert document["title"] == "真标题"
    assert document["markdown"] == text
    assert [b["text"] for b in document["blocks"] if b["type"] == "heading"] == [
        "真标题",
    ]


@pytest.mark.parametrize("image", [
    "![图][key]\n\n[key]: " + _IMG_REL,
    f"![图](<{_IMG_REL}>)",
    f'<IMG alt="图" src = "{_IMG_REL}">',
    f'<img src=" {_IMG_REL} " alt="图">',
    f'<img src="{_IMG_REL}" SRC="images/other.jpg" alt="图" ALT="other">',
])
def test_blocks_and_assets_use_same_image_targets(tmp_path: Path, image: str) -> None:
    doc = _setup_doc(tmp_path)
    example = "示例 `![图](images/other.jpg)`"
    text = f"{example}\n\n{image}\n"
    doc.write_text(text)
    doc.with_name(".document.anchored.md").write_text(f"<!-- page: {_PAGE} -->\n{text}")
    payload = build_document_json(doc, tmp_path / "images")
    document = payload["document"]
    assert isinstance(document, dict)
    blocks = document["blocks"]
    assert isinstance(blocks, list)
    actual = [b for b in blocks if b["type"] == "image"]
    assert len(actual) == 1
    assert actual[0]["images"] == [{"alt": "图", "path": _IMG_REL}]
    assert actual[0]["geometry"]["bbox"] == list(_IMG_BBOX)
    assert "images" not in blocks[0]


@pytest.mark.parametrize(("markup", "kind", "label"), [
    ("> 说明 ![图](\n> images/p1_1.jpg\n> )", "paragraph", "图"),
    ('> <img\n> src="images/p1_1.jpg" alt="图">', "paragraph", "图"),
    ("<div>\n![字面示例](images/p1_1.jpg)\n</div>", "paragraph", None),
    ("|甲|乙|\n|---|---|\n|x|![甲\\|乙](images/p1_1.jpg)|", "paragraph", "甲|乙"),
    ("# 标题 ![图](images/p1_1.jpg)", "heading", "图"),
    ('<table><tr><td><img alt="图" src="images/p1_1.jpg"></td></tr></table>',
     "html_table", "图"),
    ("示例 `![字面示例](images/p1_1.jpg)`", "paragraph", None),
    ("说明 ![图](images/p1_1.jpg)", "paragraph", "图"),
])
def test_assets_and_blocks_share_the_same_nodes(
    tmp_path: Path, markup: str, kind: str, label: str | None,
) -> None:
    doc = _setup_doc(tmp_path)
    text = "首段\n\n" + markup + "\n\n末段\n"
    doc.write_text(text)
    result = build_document_json(doc, doc.parent / "images")
    document, assets = result["document"], result["assets"]
    assert isinstance(document, dict)
    assert isinstance(assets, list)
    first, middle, last = document["blocks"]
    assert first["text"] == "首段"
    assert last["text"] == "末段"
    assert "images" not in first
    assert "images" not in last
    assert middle["type"] == kind
    expected = [{"path": _IMG_REL, "alt": label}] if label else []
    assert [{"path": a["path"], "alt": a["alt"]} for a in assets] == expected
    assert middle.get("images", []) == expected


def test_json_does_not_mix_previous_preview_with_current_body(tmp_path: Path) -> None:
    doc = _setup_doc(tmp_path)
    new_title = "本轮的标题"
    doc.write_text("# " + new_title + "\n")
    payload = build_document_json(doc, tmp_path / "images")
    document = payload["document"]
    assert isinstance(document, dict)
    assert document["title"] == new_title
    blocks = document["blocks"]
    assert isinstance(blocks, list)
    assert [b["text"] for b in blocks] == [new_title]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("previous", ["\n", "\r\n", "\r"])
def test_page_evidence_checks_exact_body_line_endings(
    tmp_path: Path, newline: str, previous: str,
) -> None:
    doc = tmp_path / "document.md"
    source = "第一行  \n第二行\n\n末段\n"
    body = source.replace("\n", newline)
    preview = (f"<!-- page: {_PAGE} -->\n" + source).replace("\n", previous)
    doc.write_bytes(body.encode())
    doc.with_name(".document.anchored.md").write_bytes(preview.encode())
    document = build_document_json(doc, tmp_path / "images")["document"]
    assert isinstance(document, dict)
    assert document["markdown"] == body
    first, last = document["blocks"]
    assert first["text"] == "第一行  " + newline + "第二行"
    assert last["text"] == "末段"
    if previous == newline:
        assert last["geometry"]["page"] == _PAGE
    else:
        assert last["geometry"] is None


@pytest.mark.parametrize("fence", ["```", "````", "~~~"])
@pytest.mark.parametrize("anchored", [True, False])
def test_literal_marker_is_not_a_source_page(
    tmp_path: Path, fence: str, *, anchored: bool,
) -> None:
    doc = tmp_path / "document.md"
    sample = "<!-- page: sample.jpg -->"
    interior = sample + ("\n```\nexample" if fence == "````" else "")
    content = f"示例 `{sample}`  \n下一行\n\n{fence}md\n{interior}\n{fence}\n\n尾段\n"
    doc.write_text(content)
    if anchored:
        preview = f"<!-- page: {_PAGE} -->\n{content}"
        doc.with_name(".document.anchored.md").write_text(preview)
    result = build_document_json(doc, tmp_path / "images")["document"]
    assert isinstance(result, dict)
    paragraph, code, tail = result["blocks"]
    for block in (paragraph, code, tail):
        if anchored:
            assert block["geometry"]["page"] == _PAGE
        else:
            assert block["geometry"] is None
    assert paragraph["text"] == content.split("\n\n")[0]
    assert code["type"] == "code"
    assert code["language"] == "md"
    assert code["text"] == interior
    assert tail["text"] == "尾段"


@pytest.mark.parametrize("private", [False, True])
def test_cross_page_sample_and_real_marker_in_same_block(
    tmp_path: Path, *, private: bool,
) -> None:
    doc = tmp_path / "document.md"
    example = "<!-- page: sample.jpg -->"
    code = f"a\n{example}\nb"
    first, second = "first.jpg", "second.jpg"
    content = f"```md\n{code}\n```\n\n尾段\n"
    doc.write_text(content)
    preview = content.replace("\nb\n", f"\n<!-- page: {second} -->\nb\n")
    doc.with_name(".document.anchored.md").write_text(
        f"<!-- page: {first} -->\n{preview}",
    )
    if private:
        doc.with_name(".published_images").write_text("")
    result = build_document_json(doc, tmp_path / "images")["document"]
    assert isinstance(result, dict)
    block, tail = result["blocks"]
    assert block["text"] == code
    assert tail["text"] == "尾段"
    pages = [b["geometry"]["page"] for b in (block, tail)]
    if private:
        assert len(set(pages)) == 2
        assert not {first, second}.intersection(pages)
    else:
        assert pages == [first, second]


def test_export_blocks_follow_actual_markdown_boundaries(tmp_path: Path) -> None:
    doc = tmp_path / "document.md"
    example = "示例 `<table>`"
    code = "# snippet\n![literal](images/sample.png)"
    table = "<table><tr><td>a</td></tr></table>"
    content = f"{example}\n\n    # snippet\n    ![literal](images/sample.png)\n\n"
    doc.write_text(content + f"前{table}后\n\n尾\u2028行\n")
    payload = build_document_json(doc, tmp_path / "images")
    assert payload["assets"] == []
    result = payload["document"]
    assert isinstance(result, dict)
    blocks = result["blocks"]
    assert [(b["type"], b.get("text", b.get("html"))) for b in blocks] == [
        ("paragraph", example), ("code", code), ("paragraph", "前"),
        ("html_table", table), ("paragraph", "后"), ("paragraph", "尾\u2028行"),
    ]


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


@pytest.mark.parametrize("private", [False, True])
def test_missing_geometry_degrades_to_page_only(
    tmp_path: Path, *, private: bool,
) -> None:
    """有页锚点但无 .layout.json：块 geometry 退化为 page_only（页精确、bbox 空）。"""
    out = tmp_path / "out"
    out.mkdir()
    (out / "document.md").write_text(f"# {_HEADING}\n\n{_PARA}\n", encoding="utf-8")
    (out / ".document.anchored.md").write_text(
        f"<!-- page: {_PAGE} -->\n# {_HEADING}\n\n{_PARA}\n", encoding="utf-8",
    )
    if private:
        (out / ".published_images").write_text("", encoding="utf-8")
    payload = build_document_json(out / "document.md", out / "images")

    assert payload["mode"] == "doc"
    assert payload["pages"] == []
    document = payload["document"]
    assert isinstance(document, dict)
    blocks = document["blocks"]
    assert isinstance(blocks, list)
    geo = blocks[0]["geometry"]
    if private:
        assert geo["page"] != _PAGE
        assert geo["page"]
    else:
        assert geo["page"] == _PAGE
    assert geo["bbox"] is None
    assert geo["match"]["method"] == "page_only"
    assert "layout" not in payload


def test_display_formula_crosses_page_as_one_v1_paragraph() -> None:
    md = (
        "<!-- page: a.png -->\n开头\n\n$$\na+b\n\n"
        "<!-- page: b.png -->\n=c\n$$\n\n收尾\n"
    )
    blocks = _parse_blocks(md)
    assert [(b.type, b.payload["text"], b.page) for b in blocks] == [
        ("paragraph", "开头", "a.png"),
        ("paragraph", "$$\na+b\n\n=c\n$$", "a.png"),
        ("paragraph", "收尾", "b.png"),
    ]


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


@pytest.mark.parametrize("gap", ["\n", "\n\n"])
@pytest.mark.parametrize("inner", [
    "", "\n\n<tr><td>乙</td></tr>\n", "\n<!-- </table> -->\n",
    "\n<tr><td>\n<table><tr><td>内表</td></tr></table>\n</td></tr>\n",
])
def test_table_boundary_before_fenced_samples(
    tmp_path: Path, gap: str, inner: str,
) -> None:
    doc = _setup_doc(tmp_path)
    table = f'<table title="</table>"><tr><td>甲</td></tr>{inner}</table>'
    sample = '<img src="images/example.jpg">\n<table><tr><td>B</td></tr></table>'
    after = f"~~~html\n{sample}\n~~~\n![图]({_IMG_REL})"
    text = table + gap + after
    doc.write_text(text)
    payload = build_document_json(doc, doc.parent / "images")
    document, assets = payload["document"], payload["assets"]
    assert isinstance(document, dict)
    assert isinstance(assets, list)
    assert [b["type"] for b in document["blocks"]] == ["html_table", "code", "image"]
    assert document["blocks"][1]["text"] == sample
    assert [a["path"] for a in assets] == [_IMG_REL]
    assert pandoc_source(doc, tmp_path).read_text() == table + "\n\n" + after
    assert doc.read_text() == text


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
