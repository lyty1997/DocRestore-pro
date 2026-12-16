# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""Epic D · D5 pptx 导出（python-pptx 逐页自拼）测试。

- 切页 / 页内容抽取 / 图片解析：纯函数，不依赖 python-pptx。
- 缺 python-pptx fail-closed：模拟 ImportError → ``ExportToolUnavailable``。
- 真导出（需 python-pptx）：2 页 md → pptx，python-pptx 读回 slide 数=页数、
  **从输入派生**的标题文字、图片嵌入（``<img>`` 与 ``![]()`` 都解析）、公式 TeX 文本在。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from PIL import Image

from docrestore.output.exporters.base import ExportToolUnavailable, export_to_cache
from docrestore.output.exporters.pptx import (
    _EMU_PER_PT,
    PptxExporter,
    _ImageBlock,
    _is_effectively_white,
    _parse_page,
    _positioned_font_pt,
    _resolve_image,
    _split_pages,
    _TableBlock,
    _TextBlock,
)
from docrestore.output.ppt_layout import (
    PptLayout,
    PptLayoutPage,
    PptLayoutRegion,
    region_box_emu,
    write_ppt_layout,
)
from docrestore.output.renderer import PUBLIC_IMAGES_FILENAME, write_image_manifest


def _pptx_ready() -> bool:
    return importlib.util.find_spec("pptx") is not None


pptx_required = pytest.mark.skipif(
    not _pptx_ready(), reason="python-pptx 不可用",
)

#: 从输入派生的关键内容（构造输入）
_TITLE_A = "幻灯片标题甲ALPHA"
_TITLE_B = "幻灯片标题乙BETA"
_INLINE_TEX = "$E=mc^2$"
_CELL_TEXT = "单元格内容Zeta"
_DIV_TEXT = "居中说明文字Delta"
_MARKDOWN = f"""# {_TITLE_A}

第一页正文，行内公式 {_INLINE_TEX}。

<div style="text-align:center;">{_DIV_TEXT}</div>

<table border="1"><tr><td>列甲</td><td>列乙</td></tr>\
<tr><td>{_CELL_TEXT}</td><td>123</td></tr></table>

<img src="images/pic_0.png" alt="" />

---

# {_TITLE_B}

第二页正文。

![配图](images/pic_0.png)

$$ \\frac{{a}}{{b}} = \\sqrt{{c}} $$
"""


def _build_doc(doc_dir: Path) -> Path:
    (doc_dir / "document.md").write_text(_MARKDOWN, encoding="utf-8")
    images = doc_dir / "images"
    images.mkdir()
    Image.new("RGB", (160, 100), (200, 120, 60)).save(images / "pic_0.png")
    return doc_dir / "document.md"


class TestSplitAndExtract:
    """纯函数：切页 / 页内容抽取 / 图片解析（无依赖）。"""

    def test_split_by_horizontal_rule(self) -> None:
        pages = _split_pages("# A\n\nx\n\n---\n\n# B\n\ny")
        assert len(pages) == 2

    def test_split_fallback_by_heading(self) -> None:
        pages = _split_pages("# A标题\n\n正文a\n\n# B标题\n\n正文b")
        assert len(pages) == 2

    def test_split_single_page(self) -> None:
        assert _split_pages("只有一段正文，无分隔") == ["只有一段正文，无分隔"]

    @pytest.mark.parametrize("prefix", ["> ", "- ", "2. ", "> - ", "1. > "])
    def test_standalone_media_has_no_empty_container(self, prefix: str) -> None:
        table = "<table><tr><td>甲</td></tr></table>"
        image = "![图](images/p.png)"
        _, blocks = _parse_page(f"{prefix}{table}\n\n{prefix}{image}")
        assert [type(b) for b in blocks] == [_TableBlock, _ImageBlock]
        _, prose = _parse_page(f"甲 > 乙 {image} - {image}")
        assert [b.lines for b in prose if isinstance(b, _TextBlock)] == [
            ["甲 > 乙"], ["-"],
        ]

    def test_parse_page_blocks_in_order(self) -> None:
        title, blocks = _parse_page(
            "# T标题\n\n正文行ABC\n\n<div>居中XYZ</div>\n\n"
            '<table border="1"><tr><td>aa</td><td>bb</td></tr></table>\n\n'
            '<img src="images/a.png">\n\n![](images/b.png)',
        )
        assert title == "T标题"
        kinds = [type(b).__name__ for b in blocks]
        assert "_TableBlock" in kinds  # HTML 表成独立表格块
        assert kinds.count("_ImageBlock") == 2  # <img> 与 ![]() 各一块
        # div 内文保留为正文行，HTML 标签全部剥除（不再当字面文本漏出）
        text_lines = [
            ln for b in blocks if isinstance(b, _TextBlock) for ln in b.lines
        ]
        assert "正文行ABC" in text_lines
        assert "居中XYZ" in text_lines
        assert all("<" not in ln for ln in text_lines)

    def test_parse_page_table_and_image_blocks(self) -> None:
        _title, blocks = _parse_page(
            '<table border="1"><tr><td>x</td></tr></table>\n\n![](images/p.png)',
        )
        assert isinstance(blocks[0], _TableBlock)
        assert isinstance(blocks[1], _ImageBlock)
        assert blocks[1].src == "images/p.png"

    def test_parse_page_no_title(self) -> None:
        title, blocks = _parse_page("纯正文一\n\n纯正文二")
        assert title is None
        text_lines = [
            ln for b in blocks if isinstance(b, _TextBlock) for ln in b.lines
        ]
        assert text_lines == ["纯正文一", "纯正文二"]

    @pytest.mark.parametrize("media", [
        "![图](images/p.png)", '<img src="images/p.png">',
        "<table><tr><td>甲</td></tr></table>",
    ])
    def test_caption_after_media_is_not_a_heading(self, media: str) -> None:
        caption = "# 同行说明 $x<t>c$"
        title, blocks = _parse_page(f"{media} {caption}\n\n# 标题\n\n正文")
        assert title == "标题"
        assert blocks[1:] == [_TextBlock([caption, "正文"])]

    def test_prose_keeps_comparisons_and_handles_quoted_attributes(self) -> None:
        comparison = "if (a < b && c > d)"
        title, blocks = _parse_page(
            f'<pre data-name="1 > 0">{comparison}</pre>\n\nx<y && a>b',
        )
        assert title is None
        assert blocks == [_TextBlock([comparison, "x<y && a>b"])]

    def test_formula_markup_is_literal_on_the_slide(self) -> None:
        inline = r"一式 $a<t+c>d$ 和 $\text{![](images/example.jpg)}$"
        display = "$$\n\\text{<img src='images/p.jpg'>}\n\n---\n\n+1\n$$"
        page = f"{inline}\n\n{display}\n\n![图](images/real.jpg)"
        assert _split_pages(page) == [page]
        _, blocks = _parse_page(page)
        assert blocks == [
            _TextBlock([inline, *display.splitlines()]), _ImageBlock("images/real.jpg"),
        ]

    def test_inline_delimiters_respect_source_blocks(self) -> None:
        page = (
            "甲 `示例\n\n- 乙`\n- `行内`\n\n"
            "<pre>if a:\n    echo `date`\n</pre>\n末尾 `x`"
        )
        assert _parse_page(page) == (None, [
            _TextBlock(["甲 `示例", "- 乙`", "- 行内", "if a:",
                        "    echo `date`", "末尾 x"]),
        ])


class TestResolveImage:
    """图片引用解析：越界 / 远程 / 缺失 → None；存在 → 真实路径。"""

    def test_traversal_blocked(self, tmp_path: Path) -> None:
        assert _resolve_image(tmp_path, "../secret.png") is None

    def test_remote_skipped(self, tmp_path: Path) -> None:
        assert _resolve_image(tmp_path, "http://x/y.png") is None

    def test_missing_skipped(self, tmp_path: Path) -> None:
        assert _resolve_image(tmp_path, "images/none.png") is None

    def test_existing_resolved(self, tmp_path: Path) -> None:
        (tmp_path / "images").mkdir()
        target = tmp_path / "images" / "pic.png"
        Image.new("RGB", (8, 8), (1, 2, 3)).save(target)
        assert _resolve_image(tmp_path, "images/pic.png") == target


class TestPptxFailClosed:
    """缺 python-pptx → ensure_available fail-closed。"""

    def test_missing_pptx_raises(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(sys.modules, "pptx", None)
        with pytest.raises(ExportToolUnavailable):
            PptxExporter().ensure_available()


@pptx_required
class TestPptxExport:
    """真导出（需 python-pptx）：slide 数=页数 + 派生标题 + 图片 + 公式文本。"""

    @pytest.mark.parametrize(("opening", "closing"), [
        ("<code>", "</code>"), ("<pre>", "</pre>"),
        ("<table><tr><td>", "</td></tr></table>"),
    ])
    @pytest.mark.parametrize("separator", ["---\n\n", ""])
    def test_html_example_cannot_start_or_title_a_slide(
        self, tmp_path: Path, opening: str, closing: str, separator: str,
    ) -> None:
        from pptx import Presentation

        sample = "# 示例标题\n\n---\n\n示例正文"
        doc = tmp_path / "document.md"
        doc.write_text(
            f"{opening}\n\n{sample}\n\n{closing}\n\n# {_TITLE_A}\n\n"
            f"第一段\n\n{separator}# {_TITLE_B}\n\n第二段",
        )
        target = tmp_path / "presentation.pptx"
        PptxExporter().export(doc, tmp_path / "images", target)
        first, second = Presentation(target).slides
        assert first.shapes[0].text == _TITLE_A
        assert second.shapes[0].text == _TITLE_B
        shape = first.shapes[1]
        body = shape.table.cell(0, 0).text if shape.has_table else shape.text
        assert all(line in body for line in sample.splitlines() if line)

    @pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", " "])
    @pytest.mark.parametrize("boundary", ["---\n\n", ""])
    def test_slide_and_reference_lines_follow_markdown(
        self, tmp_path: Path, separator: str, boundary: str,
    ) -> None:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        doc = _build_doc(tmp_path)
        row = separator.join(("第一列", "第二列", "最后一列"))
        sample = "<text>正文</text>"
        source = (
            f"# 首页\n\n{row}\n\n[图]: images/pic_0.png\n\n![图][图]\n\n"
            f"{boundary}# 次页\n\n{row}\n~~~html\n{sample}\n~~~\n末段"
        )
        doc.write_text(source)
        out = tmp_path / ".exports" / "lines.pptx"
        export_to_cache(PptxExporter(), doc, doc.parent / "images", out)
        first, second = list(Presentation(str(out)).slides)
        assert [s.text for s in first.shapes if s.has_text_frame] == ["首页", row]
        assert [s.text for s in second.shapes if s.has_text_frame] == [
            "次页", f"{row}\n{sample}\n末段",
        ]
        assert [s.image.blob for s in first.shapes
                if s.shape_type == MSO_SHAPE_TYPE.PICTURE] == [
            (tmp_path / "images/pic_0.png").read_bytes(),
        ]

    @pytest.mark.parametrize(("name", "markup"), [
        ("plain.png", "![ok](images/plain.png)"),
        ("part (1).png", '![alt [deep]](<images/part (1).png> "title")'),
        ("图&表.png", '<img src="images/图&amp;表.png" />'),
        ("first.png", '<img src="images/first.png" src="images/ignored.png">'),
        ("spaced.png", '<img src=" images/spaced.png ">'),
        ("part red.png", "![alt](images/part%20red.png)"),
        ("red(1).png", "![alt](images/red(1).png)"),
        ("ref.png", "![alt][figure]\n\n[figure]: images/ref.png"),
        ("raw.png", "<div><img alt='ok' src=images/raw.png></div>"),
        ("quote.png", "> ![alt\n> line](images/quote.png)"),
        ("dest.png", "> ![alt](\n> images/dest.png\n> )"),
        ("title.png", '> ![alt](images/title.png\n> "title")'),
        ("attr.png", '> <img\n> src="images/attr.png">'),
        ("cell.png", "|项目|图片|\n|---|---|\n|1| 甲\\|乙 ![图](images/cell.png) |"),
    ])
    def test_export_uses_the_rendered_image(
        self, tmp_path: Path, name: str, markup: str,
    ) -> None:
        """竖排导出与预览、资料库识别同一个图片节点，完整消费原文区间。"""
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        doc = _build_doc(tmp_path)
        path = tmp_path / "images" / name
        Image.new("RGB", (121, 93), "red").save(path)
        write_image_manifest(
            tmp_path / PUBLIC_IMAGES_FILENAME, [f"images/{name}"],
        )
        doc.write_text(
            f"# 示例\n\n{markup}\n\n后文\n\n![](images/pic_0.png)\n", encoding="utf-8",
        )
        out = tmp_path / ".exports" / "image.pptx"
        export_to_cache(PptxExporter(), doc, path.parent, out)
        slide, = list(Presentation(str(out)).slides)
        images = [s.image.blob for s in slide.shapes
                  if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        assert images == [path.read_bytes()]
        text = "\n".join(s.text for s in slide.shapes if s.has_text_frame)
        assert "后文" in text
        assert "images/" not in text
        assert ".png" not in text

    @pytest.mark.parametrize("heading", ["# {text}", "{text}\n==="])
    def test_picture_inside_complete_heading(
        self, tmp_path: Path, heading: str,
    ) -> None:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        doc = _build_doc(tmp_path)
        text = "甲![题图](images/pic_0.png)**乙**"
        doc.write_text(heading.format(text=text) + "\n\n正文")
        out = tmp_path / "title.pptx"
        PptxExporter().export(doc, tmp_path / "images", out)
        slide, = Presentation(out).slides
        title, picture, body = slide.shapes
        assert title.text == "甲乙"
        assert picture.shape_type == MSO_SHAPE_TYPE.PICTURE
        assert body.text == "正文"

    def test_source_example_remains_text_before_real_table_and_picture(
        self, tmp_path: Path,
    ) -> None:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        doc = _build_doc(tmp_path)
        table = "<table><tr><td>值</td></tr></table>"
        image = "![图](images/pic_0.png)"
        sample = f"# 示例\n---\n{table}\n{image}"
        doc.write_text(f"# 标题\n\n~~~html\n{sample}\n~~~\n\n{table}\n\n{image}")
        out = tmp_path / ".exports" / "tutorial.pptx"
        PptxExporter().export(doc, tmp_path / "images", out)
        slides = list(Presentation(str(out)).slides)
        slide, = slides
        title, source, data, picture = slide.shapes
        assert title.text_frame.text == "标题"
        assert source.text_frame.text == sample
        assert data.table.cell(0, 0).text == "值"
        assert picture.shape_type == MSO_SHAPE_TYPE.PICTURE

    def test_image_definition_on_different_slide(self, tmp_path: Path) -> None:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        doc = _build_doc(tmp_path)
        doc.write_text(
            "# 第一页\n\n![图][pic]\n\n---\n\n# 第二页\n\n[pic]: images/pic_0.png\n",
            encoding="utf-8",
        )
        out = tmp_path / ".exports" / "refs.pptx"
        PptxExporter().export(doc, tmp_path / "images", out)
        first, last = list(Presentation(str(out)).slides)
        assert any(s.shape_type == MSO_SHAPE_TYPE.PICTURE for s in first.shapes)
        assert not any("images/" in s.text for s in last.shapes if s.has_text_frame)

    def test_roundtrip_two_slides(self, tmp_path: Path) -> None:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        doc_md = _build_doc(tmp_path)
        out = tmp_path / ".exports" / "out.pptx"

        PptxExporter().export(doc_md, tmp_path / "images", out)

        prs = Presentation(str(out))
        slides = list(prs.slides)
        assert len(slides) == 2  # 每页一 slide

        all_text = ""
        pictures = 0
        table_cells: list[str] = []
        for slide in slides:
            for shape in slide.shapes:
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    pictures += 1
                elif shape.has_table:
                    table_cells.extend(
                        cell.text for row in shape.table.rows for cell in row.cells
                    )
                elif shape.has_text_frame:
                    all_text += shape.text_frame.text
        assert _TITLE_A in all_text  # 派生：第一页标题
        assert _TITLE_B in all_text  # 派生：第二页标题
        assert _INLINE_TEX in all_text  # 公式以 TeX 文本保留
        assert "\\frac" in all_text  # 独立公式 TeX 文本保留
        assert pictures >= 2  # <img> 与 ![]() 两张图都嵌入
        # HTML 表渲染成原生表格：派生单元格在表格里
        assert any(_CELL_TEXT in cell for cell in table_cells)
        # div 内文保留为正文，但原始 HTML 标记不再当字面文本漏到 slide 上
        assert _DIV_TEXT in all_text
        assert "<table" not in all_text
        assert "<div" not in all_text


# ── 版面定位导出（Phase-2b）：sidecar 在 → 按 bbox 定位 ──────────────────────

_POS_TITLE = "定位标题Gamma"
_POS_CELL = "定位单元格Theta"
_POS_IMG = "images/pos_0.png"
_CANVAS = (12192000, 6858000)  # 1920x1080 首页 → 16:9 画布
_IMG_SIZE = (1920, 1080)
_POS_BODY = "定位正文Omega"
_FG = (230, 40, 40)  # 采样前景色
_BG_DARK = (20, 30, 80)  # 深背景 → 应实心填充
_BG_NEAR_WHITE = (250, 250, 250)  # 近白背景 → 不填充


def _positioned_doc(doc_dir: Path) -> Path:
    """构造 document.md + 图片 + .ppt_layout.json（单页：标题/表格/图片三区域）。"""
    (doc_dir / "document.md").write_text(
        f"# {_POS_TITLE}\n\n占位正文\n", encoding="utf-8",
    )
    images = doc_dir / "images"
    images.mkdir()
    Image.new("RGB", (120, 80), (40, 160, 200)).save(images / "pos_0.png")
    layout = PptLayout(
        slide_size_emu=_CANVAS,
        pages=[PptLayoutPage(
            filename="slideA.jpg",
            image_size=_IMG_SIZE,
            regions=[
                PptLayoutRegion((0, 0, 1920, 200), "paragraph_title", _POS_TITLE),
                PptLayoutRegion(
                    (0, 300, 960, 800), "table",
                    f'<table border="1"><tr><td>{_POS_CELL}</td></tr></table>',
                ),
                PptLayoutRegion(
                    (1000, 300, 1920, 800), "image", "", image_ref=_POS_IMG,
                ),
            ],
        )],
    )
    write_ppt_layout(doc_dir, layout)
    return doc_dir / "document.md"


@pptx_required
@pytest.mark.parametrize("prefix", ["", "\ufeff\r\n  "])
def test_partial_positioned_presentation_keeps_notice_and_private_image_diagnostics(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, prefix: str,
) -> None:
    from pptx import Presentation

    from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE

    doc = _positioned_doc(tmp_path)
    doc.write_text(prefix + INCOMPLETE_ENTITY_NOTICE + "\n\n" + doc.read_text())
    layout = tmp_path / ".ppt_layout.json"
    missing = "SyntheticPrivateFigure"
    layout.write_text(layout.read_text().replace(_POS_IMG, f"images/{missing}.png"))
    out = tmp_path / "partial.pptx"
    PptxExporter().export(doc, tmp_path / "images", out)
    slides = Presentation(str(out)).slides
    assert len(slides) == 2
    assert any(s.has_text_frame and INCOMPLETE_ENTITY_NOTICE in s.text
               for s in slides[0].shapes)
    assert any(s.has_text_frame and _POS_TITLE in s.text for s in slides[1].shapes)
    assert any(s.has_table for s in slides[1].shapes)
    assert "PPTX_IMAGE_MISSING" in caplog.text
    assert missing not in caplog.text


@pptx_required
class TestPptxPositioned:
    """sidecar 在 → 按 bbox 定位渲染；非法/空页 → fail-safe 退竖排。"""

    def test_positioned_places_regions_at_bbox(self, tmp_path: Path) -> None:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        doc_md = _positioned_doc(tmp_path)
        out = tmp_path / ".exports" / "pos.pptx"
        PptxExporter().export(doc_md, tmp_path / "images", out)

        prs = Presentation(str(out))
        # 画布按 sidecar 尺寸（首页长宽比）
        assert prs.slide_width == _CANVAS[0]
        assert prs.slide_height == _CANVAS[1]
        slides = list(prs.slides)
        assert len(slides) == 1  # 一个 layout 页 → 一张 slide

        title_box = region_box_emu(_CANVAS, _IMG_SIZE, (0, 0, 1920, 200))
        table_box = region_box_emu(_CANVAS, _IMG_SIZE, (0, 300, 960, 800))
        image_box = region_box_emu(_CANVAS, _IMG_SIZE, (1000, 300, 1920, 800))
        assert title_box is not None
        assert table_box is not None
        assert image_box is not None

        title_shape = None
        table_shape = None
        picture = None
        for shape in slides[0].shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                picture = shape
            elif shape.has_table:
                table_shape = shape
            elif shape.has_text_frame and _POS_TITLE in shape.text_frame.text:
                title_shape = shape

        # 标题文本框落在标题区域 bbox（exporter 调 region_box_emu 定位）
        assert title_shape is not None
        assert title_shape.left == title_box[0]
        assert title_shape.top == title_box[1]
        assert title_shape.width == title_box[2]
        # 表格渲染成原生表格，落在表格区域、含派生单元格
        assert table_shape is not None
        assert table_shape.left == table_box[0]
        assert table_shape.top == table_box[1]
        cells = [c.text for row in table_shape.table.rows for c in row.cells]
        assert any(_POS_CELL in c for c in cells)
        # 图片嵌入并落在图片区域 box 内（box 内居中）
        assert picture is not None
        assert image_box[0] <= picture.left
        assert picture.left + picture.width <= image_box[0] + image_box[2]

    def test_corrupt_sidecar_falls_back_to_block_flow(
        self, tmp_path: Path,
    ) -> None:
        from pptx import Presentation

        # 两页 document.md（块流按 --- 切两页）+ 损坏 sidecar
        (tmp_path / "document.md").write_text(
            "# 页一AAA\n\n正文一\n\n---\n\n# 页二BBB\n\n正文二\n",
            encoding="utf-8",
        )
        (tmp_path / ".ppt_layout.json").write_text("{ broken", encoding="utf-8")
        out = tmp_path / ".exports" / "fb.pptx"
        PptxExporter().export(
            tmp_path / "document.md", tmp_path / "images", out,
        )

        prs = Presentation(str(out))
        # 损坏 sidecar → load 返回 None → 退竖排块流（两页两 slide），不报错
        assert len(list(prs.slides)) == 2

    def test_page_with_invalid_bbox_falls_back_per_page(
        self, tmp_path: Path,
    ) -> None:
        from pptx import Presentation

        fallback_title = "退化页CCC"
        (tmp_path / "document.md").write_text(
            f"# {fallback_title}\n\n竖排正文\n", encoding="utf-8",
        )
        # 单页 sidecar，区域 bbox 零面积（非法）→ 该页无可用区域 → 退竖排
        layout = PptLayout(
            slide_size_emu=_CANVAS,
            pages=[PptLayoutPage(
                filename="slideA.jpg",
                image_size=_IMG_SIZE,
                regions=[PptLayoutRegion((10, 10, 10, 10), "text", "不该出现")],
            )],
        )
        write_ppt_layout(tmp_path, layout)
        out = tmp_path / ".exports" / "pp.pptx"
        PptxExporter().export(
            tmp_path / "document.md", tmp_path / "images", out,
        )

        prs = Presentation(str(out))
        slides = list(prs.slides)
        assert len(slides) == 1
        all_text = "".join(
            s.text_frame.text for s in slides[0].shapes if s.has_text_frame
        )
        # 该页退竖排：document.md 对应页（按 idx 对齐）的标题出现
        assert fallback_title in all_text


def _colored_doc(doc_dir: Path) -> Path:
    """单页 sidecar：深底标题（带前景 + 背景色）+ 近白底正文（带前景色、不应填充）。"""
    (doc_dir / "document.md").write_text(
        f"# {_POS_TITLE}\n\n{_POS_BODY}\n", encoding="utf-8",
    )
    (doc_dir / "images").mkdir()
    layout = PptLayout(
        slide_size_emu=_CANVAS,
        pages=[PptLayoutPage(
            filename="slideA.jpg",
            image_size=_IMG_SIZE,
            regions=[
                PptLayoutRegion(
                    (0, 0, 1920, 200), "paragraph_title", _POS_TITLE,
                    fg_color=_FG, bg_color=_BG_DARK,
                ),
                PptLayoutRegion(
                    (0, 300, 1920, 500), "text", _POS_BODY,
                    fg_color=(0, 0, 0), bg_color=_BG_NEAR_WHITE,
                ),
            ],
        )],
    )
    write_ppt_layout(doc_dir, layout)
    return doc_dir / "document.md"


@pptx_required
class TestPptxPositionedColor:
    """定位文本施加采样前景色 + 条件背景填充（§11.3）。"""

    def test_fg_color_and_conditional_bg_fill(self, tmp_path: Path) -> None:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.enum.dml import MSO_FILL

        doc_md = _colored_doc(tmp_path)
        out = tmp_path / ".exports" / "color.pptx"
        PptxExporter().export(doc_md, tmp_path / "images", out)

        prs = Presentation(str(out))
        title_shape = None
        body_shape = None
        for shape in prs.slides[0].shapes:
            if not shape.has_text_frame:
                continue
            if _POS_TITLE in shape.text_frame.text:
                title_shape = shape
            elif _POS_BODY in shape.text_frame.text:
                body_shape = shape
        assert title_shape is not None
        assert body_shape is not None

        # 前景色施加到 run
        run = title_shape.text_frame.paragraphs[0].runs[0]
        assert str(run.font.color.rgb) == str(RGBColor(*_FG))
        # 深背景 → 实心填充该底色
        assert title_shape.fill.type == MSO_FILL.SOLID
        assert str(title_shape.fill.fore_color.rgb) == str(RGBColor(*_BG_DARK))
        # 近白背景 → 不填充（保持 slide 默认白底）
        assert body_shape.fill.type != MSO_FILL.SOLID


class TestPositionedFontPt:
    """渲染期字号从 EMU box 反推 + clamp + 宽度护栏（§11.2）。"""

    _WIDE = 10**9  # 足够宽，不触发宽度护栏

    def test_single_line_from_box_height(self) -> None:
        # 盒高 30pt、单行 → 30 / 1.2 = 25pt（落入正文 clamp [9,40]）
        pt = _positioned_font_pt(30 * _EMU_PER_PT, ["短"], self._WIDE, title=False)
        assert pt == 25.0

    def test_clamp_to_min(self) -> None:
        pt = _positioned_font_pt(1, ["x"], self._WIDE, title=False)
        assert pt == 9.0

    def test_clamp_to_max_body(self) -> None:
        pt = _positioned_font_pt(1000 * _EMU_PER_PT, ["x"], self._WIDE, title=False)
        assert pt == 40.0

    def test_title_raises_lower_bound(self) -> None:
        pt = _positioned_font_pt(1, ["标题"], self._WIDE, title=True)
        assert pt == 12.0

    def test_multiline_divides_by_line_count(self) -> None:
        h = 100 * _EMU_PER_PT
        single = _positioned_font_pt(h, ["x"], self._WIDE, title=False)
        multi = _positioned_font_pt(h, ["x"] * 5, self._WIDE, title=False)
        assert multi < single

    def test_width_guard_shrinks_long_line(self) -> None:
        h = 40 * _EMU_PER_PT
        wide = _positioned_font_pt(h, ["A" * 50], self._WIDE, title=False)
        narrow = _positioned_font_pt(h, ["A" * 50], 100 * _EMU_PER_PT, title=False)
        assert narrow < wide


class TestEffectivelyWhite:
    """背景填充判别（§11.3）：浅且近中性视为白底不填、真彩色填。"""

    def test_pure_white_is_white(self) -> None:
        assert _is_effectively_white((255, 255, 255))

    def test_light_neutral_below_240_is_white(self) -> None:
        # 白平衡校正后的浅中性灰（<240 但浅且近中性）→ 视为白底（不填充）
        assert _is_effectively_white((210, 224, 229))

    def test_genuine_light_color_not_white(self) -> None:
        # 浅但高饱和（真彩色浅蓝）→ 非白底（应填充）
        assert not _is_effectively_white((200, 220, 255))

    def test_dark_color_not_white(self) -> None:
        assert not _is_effectively_white((20, 30, 80))
