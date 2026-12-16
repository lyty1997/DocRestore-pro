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

"""Renderer 单元测试"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.models import MergedDocument, PageOCR, Region
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME,
    PageReferences,
    Renderer,
    aligned_preview,
    strip_page_markers,
)
from docrestore.pipeline.config import CustomWord, OutputConfig, PIIConfig
from docrestore.privacy.aliases import alias_scope
from docrestore.privacy.guard import PIIGuard
from docrestore.processing.dedup import rewrite_image_refs_to_ocr_dir


def test_strip_page_markers_removes_only_markers() -> None:
    """strip_page_markers 只剥 page marker，正文与其它留白保留。"""
    md = (
        "<!-- page: a.jpg -->\n# 标题\n\n正文段\n"
        "<!-- page: b.jpg -->\n结尾段"
    )
    out = strip_page_markers(md)
    assert "<!-- page:" not in out
    assert "# 标题" in out
    assert "正文段" in out
    assert "结尾段" in out


@pytest.mark.parametrize(("start", "end"), [
    ("<code>", "</code>"), ("<pre>", "</pre>"),
    ("<table><tr><td>", "</td></tr></table>"),
])
async def test_page_marker_inside_html_needs_registration(
    tmp_path: Path, start: str, end: str,
) -> None:
    marker = "<!-- page: b.png -->"
    body = f"{start}\n\n{marker}\n\n{end}\n\n末段\n"
    preview = "<!-- page: a.png -->\n" + body
    path, _ = await Renderer.write_markdown(preview, tmp_path)
    assert path.read_text() == body
    path, _ = await Renderer.write_markdown(
        preview, tmp_path, page_names={"a.png", "b.png"},
    )
    assert path.read_text() == body.replace(marker + "\n", "")


def test_stale_preview_cannot_reintroduce_blank_lines_in_code() -> None:
    body = "~~~md\nA\n\nB\n~~~\n"
    stale = "<!-- page: a.png -->\n" + body.replace("\n\n", "\n\n\n")
    assert aligned_preview(body, stale) == body
    legacy = "<!-- page: a.png -->\nA\n\n<!-- page: b.png -->\n\nB\n"
    assert aligned_preview("A\n\nB\n", legacy) == legacy


def test_invalid_image_syntax_does_not_create_an_image(tmp_path: Path) -> None:
    directory = tmp_path / "two words_OCR/images"
    directory.mkdir(parents=True)
    (directory / "0.png").write_bytes(b"image")
    prose = "示例 ![](two words_OCR/images/0.png) 结束"
    delivered, _ = Renderer.resolve_images(prose, tmp_path)
    assert delivered == prose
    assert not list((tmp_path / "images").iterdir())


@pytest.mark.parametrize("snippet", [
    "<table><tr><td>\n上\n\n\n\n下\n</td></tr></table>\n",
    "文字 <code>\n上\n\n\n\n下\n</code> 结尾\n",
    "    # 首行缩进\n    指令  \n", "~~~\nalpha\n\n\nbeta\n~~~\n",
    "````md\n```\n\n\n\n```\n````\n", "    a\n\n\n    b\n",
])
async def test_write_markdown_preserves_literal_whitespace(
    tmp_path: Path, snippet: str,
) -> None:
    anchored = "<!-- page: a.png -->\n" + snippet
    path, preview = await Renderer.write_markdown(anchored, tmp_path)
    assert preview == anchored
    assert path.read_text() == snippet
    assert strip_page_markers(anchored) == snippet


@pytest.mark.parametrize("private", [True, False])
def test_only_rendered_image_references_are_bound_and_copied(
    tmp_path: Path, private: bool,
) -> None:
    ref = "![](images/0.png)"
    scoped_example = "`![](input_OCR/images/1.png)`"
    text = f"`{ref}` {ref}\n\n~~~html\n<img src='images/2.png'>\n~~~\n{scoped_example}"
    ocr = tmp_path / "input_OCR"
    (ocr / "images").mkdir(parents=True)
    (ocr / "images/0.png").write_bytes(b"image")
    page = PageOCR(image_path=Path("input.png"), image_size=(1, 1),
                   raw_text=text, output_dir=ocr)
    refs = PageReferences(private=private, page_names=[page.image_path.name])
    _, directory = refs.register(page)
    merged = rewrite_image_refs_to_ocr_dir(page, directory)
    final, _ = Renderer.resolve_images(merged, tmp_path, references=refs)
    published, = (tmp_path / "images").iterdir()
    assert published.read_bytes() == b"image"
    assert final == text.replace(f"` {ref}\n", f"` ![](images/{published.name})\n")


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("markup", [
    '![图](<images/7.jpg> "图题")', "![图](images/7.jpg '图题')",
    "![图][figure]\n\n[figure]: images/7.jpg", "<img src=images/7.jpg>",
    '![图](images/7.jpg)', '<img src="images/7.jpg">',
    '![图[7]](images/7.jpg)', r'![图\]7](images/7.jpg)',
    '![`]` 图](images/7.jpg)',
    "> ![图](\n> images/7.jpg\n> )",
    "> [图]:\n> images/7.jpg\n\n![图][图]",
    '> 1. ![图](\n>    <images/7.jpg> "标题")',
    "> > ![图](\r\n> > images/7.jpg\r\n> > )",
    '> <img src="\n> images/7.jpg\n> ">',
    '> <img\n> src=\n> "images/7.jpg">',
    '> <img\n> src\n> = "images/7.jpg">',
])
def test_bind_rendered_crops_across_markdown_forms(
    tmp_path: Path, markup: str, *, private: bool,
) -> None:
    example = "~~~md\n" + markup + "\n~~~\n\n"
    directory = tmp_path / "p_OCR"
    (directory / "images").mkdir(parents=True)
    (directory / "images/7.jpg").write_bytes(b"crop")
    page = PageOCR(Path("p.png"), (20, 10), example + markup, output_dir=directory)
    refs = PageReferences(private=private)
    _, key = refs.register(page)
    merged = rewrite_image_refs_to_ocr_dir(page, key)
    final, protected = Renderer.resolve_images(merged, tmp_path, references=refs)
    published, = (tmp_path / "images").iterdir()
    assert published.read_bytes() == b"crop"
    assert final == example + markup.replace("images/7.jpg", f"images/{published.name}")
    for start, stop in protected:
        assert start >= len(example)
        assert "图" not in final[start:stop]


def test_duplicate_page_tokens_are_not_exempt_from_privacy_checks() -> None:
    refs = PageReferences(private=True)
    first = f"<!-- page: {refs.page_key('one.jpg')} -->"
    second = f"<!-- page: {refs.page_key('two.jpg')} -->"
    text = f"{first}\n正文\n{second}\n~~~\n{second}\n~~~"
    assert refs.request_ranges(text) == ((0, len(first)),)
    with pytest.raises(ValueError, match="无法区分"):
        refs.original_markers(text)


def test_published_regions_preserve_page_identity_and_exclude_missing(
    tmp_path: Path,
) -> None:
    """同名裁图按页映射，未实际复制的区域不携带私有路径。"""
    output = tmp_path / "delivery"
    (output / "images").mkdir(parents=True)
    refs = PageReferences(private=True)
    pages: list[PageOCR] = []
    for index in range(2):
        directory = tmp_path / f"page{index}_OCR"
        (directory / "images").mkdir(parents=True)
        crop = directory / "images/0.png"
        crop.write_bytes(f"page{index}".encode())
        path = crop if index == 0 else Path("images/0.png")
        page = PageOCR(
            image_path=Path(f"page{index}.png"), image_size=(1, 1), raw_text="",
            output_dir=directory, regions=[Region((0, 0, 1, 1), "image", path)],
        )
        pages.append(page)
        _, key = refs.register(page)
        refs.copy_image(key, "images/0.png", output)
    pages[0].regions.append(Region((0, 0, 1, 1), "image", Path("images/9.png")))
    regions = refs.published_regions(pages)
    assert len(regions) == 2
    paths = [region.cropped_path for region in regions]
    assert paths[0] != paths[1]
    for index, published_path in enumerate(paths):
        assert published_path is not None
        assert (output / published_path).read_bytes() == f"page{index}".encode()


@pytest.fixture
def renderer() -> Renderer:
    """创建 Renderer 实例"""
    return Renderer(OutputConfig())


class TestRenderer:
    """Renderer 测试"""

    @pytest.mark.parametrize("quote", ['"', "'"])
    def test_html_source_ends_at_its_attribute(
        self, tmp_path: Path, quote: str,
    ) -> None:
        directory = tmp_path / "page_OCR/images"
        directory.mkdir(parents=True)
        (directory / "0.png").write_bytes(b"sample")
        body = f"<img src={quote}logo.png{quote}>\n\nRetain this paragraph.\n\n"
        tag = f"<img src={quote}page_OCR/images/0.png{quote}>"
        result, _ = Renderer.resolve_images(body + tag, tmp_path)
        assert result == body + tag.replace("page_OCR/images/", "images/page_")
        assert (tmp_path / "images/page_0.png").read_bytes() == b"sample"

    async def test_aliased_image_dirs_keep_distinct_files(
        self, renderer: Renderer, tmp_path: Path,
    ) -> None:
        """同一展示代号对应两张图，输出按原序引用两个正确的本地文件。"""
        stems = ["Orchid", "Orchard"]
        code = "[图组]"
        cfg = PIIConfig(enable=True, custom_sensitive_words=[
            CustomWord(word=s, code=code) for s in stems
        ])
        lines: list[str] = []
        with alias_scope(cfg):
            guard = PIIGuard(cfg)
            for stem in stems:
                directory = tmp_path / f"{stem}_OCR" / "images"
                directory.mkdir(parents=True)
                (directory / "0.png").write_bytes(stem.encode())
                lines.append(guard.redact_structured(f"![{stem}]({stem}_OCR/images/0.png)"))
            doc = MergedDocument(markdown="\n".join(lines))
            download, _ = await renderer.render(doc, tmp_path)
        rendered = download.read_text("utf-8").splitlines()
        for stem, line in zip(stems, rendered, strict=True):
            prefix = f"![{code}]("
            assert line.startswith(prefix)
            path = line.removeprefix(prefix).removesuffix(")")
            assert stem not in path
            assert (tmp_path / path).read_bytes() == stem.encode()

    @pytest.mark.asyncio
    async def test_removes_page_markers(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """移除页边界标记"""
        doc = MergedDocument(
            markdown=(
                "<!-- page: page1.jpg -->\n"
                "# 标题\n\n"
                "正文内容\n"
                "<!-- page: page2.jpg -->\n"
                "更多内容"
            )
        )
        result_path, _ = await renderer.render(doc, tmp_path)
        content = result_path.read_text(encoding="utf-8")
        assert "<!-- page:" not in content
        assert "# 标题" in content
        assert "正文内容" in content
        assert "更多内容" in content

    @pytest.mark.asyncio
    async def test_writes_anchored_sidecar_with_markers(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """落带 marker 的 sidecar 供水合：document.md 剥除版、sidecar 保留版。

        前端文档/PPT 左右同步滚动靠 markdown 里的 <!-- page --> 锚点；任务从 DB
        水合后会从磁盘重读 markdown，若只有剥除版 document.md 则锚点全失。
        """
        doc = MergedDocument(
            markdown=(
                "<!-- page: page1.jpg -->\n"
                "# 标题\n\n正文A\n"
                "<!-- page: page2.jpg -->\n正文B"
            )
        )
        doc_path, returned = await renderer.render(doc, tmp_path)

        # document.md：剥除版（下载/交付）
        assert "<!-- page:" not in doc_path.read_text(encoding="utf-8")

        # sidecar：带 marker（水合锚点）
        sidecar = tmp_path / ANCHORED_DOCUMENT_FILENAME
        assert sidecar.is_file()
        anchored = sidecar.read_text(encoding="utf-8")
        assert "<!-- page: page1.jpg -->" in anchored
        assert "<!-- page: page2.jpg -->" in anchored

        # 返回的内存版同样带 marker（新任务即时预览用）
        assert "<!-- page: page1.jpg -->" in returned

    @pytest.mark.asyncio
    async def test_renders_plain_content(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """普通内容正常渲染"""
        doc = MergedDocument(
            markdown=(
                "内容A\n"
                "重叠内容\n"
                "内容B"
            )
        )
        result_path, _ = await renderer.render(doc, tmp_path)
        content = result_path.read_text(encoding="utf-8")
        assert "内容A" in content
        assert "重叠内容" in content
        assert "内容B" in content

    @pytest.mark.asyncio
    @pytest.mark.parametrize("markup", [
        '<img src=" page1_OCR/images/0.jpg ">',
        '<img src="page1_OCR/images/0.jpg" src="page2_OCR/images/0.jpg">',
    ])
    async def test_rewrites_visible_html_image(
        self, renderer: Renderer, tmp_path: Path, markup: str,
    ) -> None:
        for page in ("page1", "page2"):
            images = tmp_path / f"{page}_OCR" / "images"
            images.mkdir(parents=True)
            (images / "0.jpg").write_bytes(page.encode())
        result, _ = await renderer.render(MergedDocument(markdown=markup), tmp_path)
        expected = markup.replace("page1_OCR/images/0.jpg", "images/page1_0.jpg")
        assert result.read_text(encoding="utf-8").strip() == expected
        assert (tmp_path / "images/page1_0.jpg").read_bytes() == b"page1"
        assert not (tmp_path / "images/page2_0.jpg").exists()

    @pytest.mark.asyncio
    async def test_rewrites_image_references(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """重写图片引用路径"""
        # 创建模拟的 OCR 输出目录和图片
        ocr_dir = tmp_path / "page1_OCR" / "images"
        ocr_dir.mkdir(parents=True)
        (ocr_dir / "0.jpg").write_bytes(b"fake image data")

        doc = MergedDocument(
            markdown="文本\n![](page1_OCR/images/0.jpg)\n更多文本"
        )
        result_path, _ = await renderer.render(doc, tmp_path)
        content = result_path.read_text(encoding="utf-8")

        # 引用已重写
        assert "![](images/page1_0.jpg)" in content
        assert "page1_OCR" not in content

        # 图片已复制
        assert (tmp_path / "images" / "page1_0.jpg").exists()

    @pytest.mark.asyncio
    async def test_rewrites_image_reference_with_dotted_stem(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """回归：文件名含点（Path.stem 只剥最后一级后缀）时图片引用仍正确重写。

        例如 my.photo.jpg → stem=my.photo → OCR 目录 my.photo_OCR；
        正则字符类若漏掉 '.' 会错配 stem，导致源图找不到、引用断裂。
        """
        ocr_dir = tmp_path / "my.photo_OCR" / "images"
        ocr_dir.mkdir(parents=True)
        (ocr_dir / "0.jpg").write_bytes(b"fake image data")

        doc = MergedDocument(
            markdown="文本\n![](my.photo_OCR/images/0.jpg)\n更多文本"
        )
        result_path, _ = await renderer.render(doc, tmp_path)
        content = result_path.read_text(encoding="utf-8")

        assert "![](images/my.photo_0.jpg)" in content
        assert "my.photo_OCR" not in content
        assert (tmp_path / "images" / "my.photo_0.jpg").exists()

    @pytest.mark.asyncio
    async def test_multiple_images(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """多张图片正确处理"""
        for stem in ["page1", "page2"]:
            ocr_dir = tmp_path / f"{stem}_OCR" / "images"
            ocr_dir.mkdir(parents=True)
            (ocr_dir / "0.jpg").write_bytes(b"img")

        doc = MergedDocument(
            markdown=(
                "![](page1_OCR/images/0.jpg)\n"
                "中间文本\n"
                "![](page2_OCR/images/0.jpg)"
            )
        )
        result_path, _ = await renderer.render(doc, tmp_path)
        content = result_path.read_text(encoding="utf-8")

        assert "![](images/page1_0.jpg)" in content
        assert "![](images/page2_0.jpg)" in content
        assert (tmp_path / "images" / "page1_0.jpg").exists()
        assert (tmp_path / "images" / "page2_0.jpg").exists()

    @pytest.mark.asyncio
    async def test_output_path(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """返回 document.md 路径"""
        doc = MergedDocument(markdown="# 文档")
        result_path, _ = await renderer.render(doc, tmp_path)
        assert result_path == tmp_path / "document.md"
        assert result_path.exists()

    @pytest.mark.asyncio
    async def test_normalizes_blank_lines(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """多余空行被压缩"""
        doc = MergedDocument(
            markdown="段落A\n\n\n\n\n段落B"
        )
        result_path, _ = await renderer.render(doc, tmp_path)
        content = result_path.read_text(encoding="utf-8")
        assert "\n\n\n" not in content
        assert "段落A" in content
        assert "段落B" in content

    @pytest.mark.asyncio
    async def test_missing_source_image(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """源图片不存在时不报错，引用仍被重写"""
        doc = MergedDocument(
            markdown="![](page1_OCR/images/0.jpg)"
        )
        result_path, _ = await renderer.render(doc, tmp_path)
        content = result_path.read_text(encoding="utf-8")
        assert "![](images/page1_0.jpg)" in content
        # 图片未复制（源不存在）
        assert not (
            tmp_path / "images" / "page1_0.jpg"
        ).exists()

    @pytest.mark.asyncio
    async def test_ocr_root_dir_for_subdoc(
        self, renderer: Renderer, tmp_path: Path
    ) -> None:
        """多文档场景：OCR 目录在根目录，渲染在子目录"""
        # OCR 输出在根目录
        root = tmp_path / "output_root"
        ocr_dir = root / "page1_OCR" / "images"
        ocr_dir.mkdir(parents=True)
        (ocr_dir / "0.jpg").write_bytes(b"fake image")

        # 子文档输出在子目录
        sub_dir = root / "子文档标题"
        sub_dir.mkdir(parents=True)

        doc = MergedDocument(
            markdown="![](page1_OCR/images/0.jpg)\n正文",
        )
        result_path, _ = await renderer.render(
            doc, sub_dir, ocr_root_dir=root,
        )
        content = result_path.read_text(encoding="utf-8")
        assert "![](images/page1_0.jpg)" in content
        # 图片已复制到子目录的 images/
        assert (sub_dir / "images" / "page1_0.jpg").exists()

    @pytest.mark.asyncio
    async def test_missing_source_image_logs_warning(
        self,
        renderer: Renderer,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """源图缺失不再静默：记 warning，让 document.md 死引用可被发现/排查。"""
        doc = MergedDocument(markdown="![](page1_OCR/images/0.jpg)")
        with caplog.at_level("WARNING", logger="docrestore.output.renderer"):
            await renderer.render(doc, tmp_path)
        assert any("图片源缺失" in m for m in caplog.messages)

