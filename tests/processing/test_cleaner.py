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

"""OCRCleaner 单元测试"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.models import LayoutRegion, PageOCR, TextLine
from docrestore.processing.cleaner import OCRCleaner


@pytest.fixture
def cleaner() -> OCRCleaner:
    """创建清洗器实例"""
    return OCRCleaner()


class TestRemoveRepetitions:
    """段落去重测试"""

    def test_removes_duplicate_paragraphs(
        self, cleaner: OCRCleaner
    ) -> None:
        """相邻重复段落只保留第一个"""
        text = "段落A内容很长很长\n\n段落A内容很长很长\n\n段落B不同"
        result = cleaner.remove_repetitions(text)
        assert result.count("段落A内容很长很长") == 1
        assert "段落B不同" in result

    def test_keeps_different_paragraphs(
        self, cleaner: OCRCleaner
    ) -> None:
        """不同段落全部保留"""
        text = "段落A\n\n段落B\n\n段落C"
        result = cleaner.remove_repetitions(text)
        assert "段落A" in result
        assert "段落B" in result
        assert "段落C" in result

    def test_single_paragraph(
        self, cleaner: OCRCleaner
    ) -> None:
        """单段落原样返回"""
        text = "只有一个段落"
        result = cleaner.remove_repetitions(text)
        assert result == text

    def test_preserves_distinct_measurements(self, cleaner: OCRCleaner) -> None:
        """高相似度段落里的数值、单位、否定词与技术标识均保留。"""
        first = "本次实验测得输出为 3.125 mV，控制组的通道标识为 sensor_a。"
        rows = [first, first.replace("125", "175"), first.replace("mV", "V"),
                first.replace("为", "不为"), first.replace("sensor_a", "sensor_b")]
        raw = "\n\n".join(rows)
        assert cleaner.remove_repetitions(raw) == raw


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["document", "code", "ppt"])
async def test_clean_keeps_independent_identical_regions(
    cleaner: OCRCleaner, mode: str,
) -> None:
    """同文可以属于不同区域，公共清洗不得只凭相等删除一处。"""
    paragraph = "Repeated label with independently positioned content."
    text = f"{paragraph}\n\n{paragraph}"
    regions = [
        LayoutRegion((10, 10, 80, 20), "text", paragraph),
        LayoutRegion((10, 40, 80, 50), "text", paragraph),
    ] if mode == "ppt" else []
    lines = [TextLine((10, 10, 80, 20), paragraph, 0.99)] if mode == "code" else []
    page = PageOCR(Path("synthetic.png"), (100, 100), text,
                   layout_regions=regions, text_lines=lines)
    await cleaner.clean(page)
    assert page.text.count(paragraph) == 2
    assert page.layout_regions == regions
    assert page.text_lines == lines


class TestRemoveGarbage:
    """乱码移除测试"""

    def test_removes_long_garbage(
        self, cleaner: OCRCleaner
    ) -> None:
        """移除超过阈值的乱码"""
        garbage = "\U0001f600" * 25  # 25 个 emoji
        text = f"正常文本{garbage}后续文本"
        result = cleaner.remove_garbage(text)
        assert "正常文本" in result
        assert "后续文本" in result
        assert garbage not in result

    def test_keeps_normal_text(
        self, cleaner: OCRCleaner
    ) -> None:
        """正常中英文混合文本保留"""
        text = "Hello 你好，这是 Python 3.11 的代码！"
        result = cleaner.remove_garbage(text)
        assert result == text


class TestRemoveUINoise:
    """网页代码框 UI 噪音清理测试"""

    @pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
    @pytest.mark.parametrize("example", ["~~~\n{}\n~~~", "$$\n{}\n$$", "    {}"])
    def test_real_button_after_an_example(
        self, cleaner: OCRCleaner, example: str, newline: str,
    ) -> None:
        literal = example.format("Bash 复制代码").replace("\n", newline)
        source = literal + newline + "Python 复制代码" + newline + "尾段"
        for clean in (cleaner.clean_text, cleaner.remove_ui_noise):
            cleaned = clean(source)
            assert literal in cleaned
            assert "Python 复制代码" not in cleaned
            assert "尾段" in cleaned

    def test_removes_plain_text_copy_line(
        self, cleaner: OCRCleaner
    ) -> None:
        """"Plain Text 复制代码" 整行删除"""
        text = (
            "SPL 正常启动 log:\n"
            "Plain Text 复制代码\n"
            "U-Boot SPL 2020.01\n"
        )
        result = cleaner.remove_ui_noise(text)
        assert "Plain Text 复制代码" not in result
        assert "SPL 正常启动 log:" in result
        assert "U-Boot SPL 2020.01" in result

    def test_removes_various_language_labels(
        self, cleaner: OCRCleaner
    ) -> None:
        """多种语言标签 + 复制代码都要删"""
        for lang in ["Bash", "Python", "Shell", "SQL", "JSON", "YAML"]:
            text = f"正文\n{lang} 复制代码\n代码行"
            result = cleaner.remove_ui_noise(text)
            assert f"{lang} 复制代码" not in result

    def test_removes_bullet_prefixed_ui(
        self, cleaner: OCRCleaner
    ) -> None:
        """▶/▼/☐ 符号开头的 UI 标签行删除"""
        text = "正文\n▶ Plain Text 复制代码\n代码"
        result = cleaner.remove_ui_noise(text)
        assert "复制代码" not in result
        assert "正文" in result

    def test_removes_bare_copy_line(
        self, cleaner: OCRCleaner
    ) -> None:
        """独立一行的"复制代码"也删"""
        text = "上文\n复制代码\n下文"
        result = cleaner.remove_ui_noise(text)
        assert "复制代码" not in result
        assert "上文" in result
        assert "下文" in result

    def test_preserves_inline_copy_text(
        self, cleaner: OCRCleaner
    ) -> None:
        """正文中含"复制代码"的句子不受影响"""
        text = "使用 Ctrl+C 复制代码，然后粘贴到终端"
        result = cleaner.remove_ui_noise(text)
        assert result == text

    def test_preserves_language_in_prose(
        self, cleaner: OCRCleaner
    ) -> None:
        """正文提到"Python 代码"这种不能误删"""
        text = "下面是一段 Python 代码的例子"
        result = cleaner.remove_ui_noise(text)
        assert result == text


class TestNormalizeWhitespace:
    """空行规范化测试"""

    def test_compress_multiple_blank_lines(
        self, cleaner: OCRCleaner
    ) -> None:
        """3+ 空行压缩为 2 个"""
        text = "段落A\n\n\n\n\n段落B"
        result = cleaner.normalize_whitespace(text)
        assert result == "段落A\n\n段落B"

    def test_keeps_double_blank_lines(
        self, cleaner: OCRCleaner
    ) -> None:
        """2 个空行保持不变"""
        text = "段落A\n\n段落B"
        result = cleaner.normalize_whitespace(text)
        assert result == text


class TestCollapseDegenerateRuns:
    """退化重复折叠测试（OCR 撞二进制 / 内存 dump 产生的短单元超长重复行）。"""

    @pytest.mark.parametrize("unit", ["kg·m/s²", "检查这条独立记录", "αβ", "abcde"])
    async def test_exact_run_without_surrounding_noise_is_not_missed(
        self, cleaner: OCRCleaner, unit: str,
    ) -> None:
        repeated = unit * 80
        page = PageOCR(Path("input.jpg"), (100, 100), repeated)
        assert (await cleaner.clean(page)).text == repeated
        assert cleaner.has_suspected_degenerate_run(repeated + "。")
        assert cleaner.has_suspected_degenerate_run(repeated)

    async def test_long_non_latin_words_are_content(self, cleaner: OCRCleaner) -> None:
        text = "Ультрафиолетовоеспектрофотометрическоеисследование"
        page = PageOCR(Path("input.jpg"), (100, 100), text)
        assert (await cleaner.clean(page)).text == text
        assert not cleaner.has_suspected_degenerate_run(text)

    async def test_near_loop_is_preserved_and_reported(
        self, cleaner: OCRCleaner,
    ) -> None:
        """非精确长循环只是线索，不能据相似性删除原文。"""
        units = ["xyxy" if i % 4 else "xyxz" for i in range(48)]
        raw = "正文：" + "".join(units) + "\n下一行"
        page = PageOCR(Path("input.jpg"), (100, 100), raw)
        assert (await cleaner.clean(page)).text == raw
        assert cleaner.has_suspected_degenerate_run(page.text)

    def test_near_loop_ignores_dividers_and_protected_link_targets(
        self, cleaner: OCRCleaner,
    ) -> None:
        """纯结构分隔符和链接目标不产生新的循环线索。"""
        near = "".join("xyxy" if i % 4 else "xyxz" for i in range(48))
        assert not cleaner.has_suspected_degenerate_run("-" * 160 + "=" * 20)
        assert not cleaner.has_suspected_degenerate_run("// " + "-" * 160)
        assert not cleaner.has_suspected_degenerate_run("/// " + "-" * 160)
        assert not cleaner.has_suspected_degenerate_run("/*" + "=" * 160 + "*/")
        assert not cleaner.has_suspected_degenerate_run("-" * 80 + "a" + "-" * 80)
        assert cleaner.has_suspected_degenerate_run("// " + near)
        assert not cleaner.has_suspected_degenerate_run(
            f"[link](https://example.invalid/{near})",
        )

    @pytest.mark.parametrize(("prefix", "suffix"), [
        ("", ""),
        ("样品编号：", ""),
        ("测量值：", " mg"),
        ("0x", ""),
        ("<table><tr><td>", "</td></tr></table>"),
    ])
    async def test_long_numeric_repeat_is_preserved_for_review(
        self, cleaner: OCRCleaner, prefix: str, suffix: str,
    ) -> None:
        """数字、编号和表格值即使重复也不能只凭形状截断。"""
        raw = f"{prefix}{'0' * 200}{suffix}"
        page = PageOCR(Path("input.jpg"), (100, 100), raw)
        assert (await cleaner.clean(page)).text == raw
        assert cleaner.has_suspected_degenerate_run(page.text)

    def test_collapses_long_two_char_run(
        self, cleaner: OCRCleaner
    ) -> None:
        """2 字符单元重复数千次的超长行被折叠，行首上下文保留。"""
        prefix = 'src=0xabc "'
        garbage = "wm" * 4000  # 8000 字符退化重复
        line = prefix + garbage
        result = cleaner.collapse_degenerate_runs(line)
        # 折叠后远短于原文
        assert len(result) < 100
        # 行首上下文（变量名 / 地址）保留
        assert prefix in result
        # 不再含原始超长游程
        assert garbage not in result
        # 留下可见折叠标记
        assert "折叠" in result

    def test_numeric_zero_dump_is_retained_for_review(
        self, cleaner: OCRCleaner
    ) -> None:
        """零序列可能是数值，不能仅凭形状认定为内存 dump 幻觉。"""
        line = "0" * 200
        result = cleaner.collapse_degenerate_runs(line)
        assert result == line
        assert cleaner.has_suspected_degenerate_run(result)

    def test_short_repeat_below_threshold_kept(
        self, cleaner: OCRCleaner
    ) -> None:
        """短于阈值的重复（偶发 OCR 抖动）不动，避免误伤。"""
        text = "wm" * 9  # 18 字符 < 60
        assert cleaner.collapse_degenerate_runs(text) == text

    def test_markdown_dividers_preserved(
        self, cleaner: OCRCleaner
    ) -> None:
        """纯分隔符单元的超长重复（markdown 下划线 / 代码 banner）不折叠。"""
        for divider in ("=" * 80, "#" * 80, "-" * 80, "*" * 80):
            assert cleaner.collapse_degenerate_runs(divider) == divider

    @pytest.mark.parametrize("unit", [
        " %04x", "/demo_bus", " *device_handle_t", ", std::vector<FrameDecoderContext",
    ])
    async def test_preserves_long_token_loops_for_review(
        self, unit: str, cleaner: OCRCleaner,
    ) -> None:
        """未经来源确认的技术片段必须完整保留。"""
        prefix, suffix = "代码上下文：", "。附加说明"
        raw = f"{prefix}{unit * 300}{suffix}\n下一段"
        page = PageOCR(Path("input.jpg"), (1400, 800), raw)
        cleaned = (await cleaner.clean(page)).text
        assert cleaned == raw
        assert cleaner.has_suspected_degenerate_run(cleaned)

    @pytest.mark.asyncio
    async def test_preserves_extreme_identifier_loop_without_losing_context(
        self, cleaner: OCRCleaner,
    ) -> None:
        """未加引号的超长标识符也不能仅凭形状折叠。"""
        unit = "_node_link"
        repeated = unit * 200
        raw = f"int record{repeated}(void);\n下一行\n![图](images/a.jpg)"
        page = PageOCR(Path("input.jpg"), (1400, 800), raw)
        cleaned = (await cleaner.clean(page)).text
        assert cleaned == raw
        assert cleaner.has_suspected_degenerate_run(cleaned)
        assert page.raw_text == raw

    @pytest.mark.parametrize("unit", ["%08x, ", "wm"])
    async def test_keeps_technical_and_short_runs_in_literal_contexts(
        self, cleaner: OCRCleaner, unit: str,
    ) -> None:
        repeated = unit * 100
        samples = [
            f'printf("{repeated}");',
            f"value = '{repeated}'",
            f"`{repeated}`",
            f"``example `{repeated}` sample``",
            f"```c\n{repeated}\n\n{repeated}\n```\n",
            f"~~~c\n{repeated}\n~~~\n",
            f"    {repeated}\n",
            f"> ```c\n> {repeated}\n> ```\n",
            f"<pre><code>{repeated}\n\n{repeated}</code></pre>",
        ]
        for raw in samples:
            assert cleaner.collapse_degenerate_runs(raw) == raw
            page = PageOCR(Path("input.jpg"), (100, 100), raw)
            assert (await cleaner.clean(page)).text == raw

    async def test_clean_preserves_markup_boundaries_and_full_line_context(
        self, cleaner: OCRCleaner,
    ) -> None:
        raw = (
            '正文\n\n<img src="images/x.png">\n\n'
            '复制代码<img src="images/y.png">\n\n尾段'
        )
        page = PageOCR(Path("input.jpg"), (100, 100), raw)
        assert (await cleaner.clean(page)).text == raw

    def test_preserves_identifier_literals_urls_and_short_runs(
        self, cleaner: OCRCleaner,
    ) -> None:
        """没有充分上下文证据时不改字符串、链接、短循环或不同的长标识符。"""
        unit = "_node_link"
        long_run = unit * 200
        samples = [
            f'int value{unit * 20}(void);',
            f'const char *x = "{long_run}";',
            f"value = '{long_run}'",
            f"[source](https://example.invalid/{long_run})",
            f'<img src="{long_run}" />',
            "int " + "".join(f"part_{i}_" for i in range(300)) + ";",
        ]
        for raw in samples:
            assert cleaner.collapse_degenerate_runs(raw) == raw

    def test_preserves_table_structure_and_ordinary_runs(
        self, cleaner: OCRCleaner,
    ) -> None:
        """表格标签、数字、分隔符、代码中的常见格式说明符不作为新增长游程。"""
        samples = [
            "<tr>" + "<td>正常状态</td>" * 100 + "</tr>",
            "<kbd>Tab</kbd>" * 100,
            "| 值 " * 100 + "|",
            "| measured " * 100 + "|",
            "introductory " * 200,
            "重复的普通正文。" * 200,
            "词组&nbsp;" * 200,
            "&#160;" * 200,
            "&amp;nbsp;prefix" * 200,
            "1234567890" * 128,
            "printf('" + " %04x" * 12 + "')",
            '<img alt="得分 > 0" src="' + "/demo_ref" * 120 + '"/>',
            '<img src="https://example.invalid/img" alt="' + "ab" * 180 + '">',
        ]
        for raw in samples:
            assert cleaner.collapse_degenerate_runs(raw) == raw

    @pytest.mark.parametrize("destination", [
        "/folder" * 50, "a/" + "xy" * 140, "a(b)/" + "/folder" * 50,
    ])
    def test_link_targets_survive_both_loop_detectors(
        self, cleaner: OCRCleaner, destination: str,
    ) -> None:
        links = (f'![图]({destination}) [读数](<{destination}> "图例")\n'
                 f'[来源]:\n  {destination}\n')
        tail = "/folder" * 50
        result = cleaner.collapse_degenerate_runs(links + "\n正文 " + tail)
        assert result.startswith(links)
        assert "折叠" in result[len(links):]

    def test_loop_inside_html_cell(self, cleaner: OCRCleaner) -> None:
        """只折叠单元格内的解码循环，前后相邻重复空单元格和属性完整。"""
        unit = "&amp;lt;demo&amp;gt;"
        start = "<table><tr>" + "<td></td>" * 120 + "<td>"
        end = "</td></tr></table>"
        raw = start + unit * 300 + end
        cleaned = cleaner.collapse_degenerate_runs(raw)
        marker = f"…[退化重复折叠 {len(unit) * 300}字符]"
        assert cleaned == start + unit * 3 + marker + end

    def test_normal_prose_and_code_unchanged(
        self, cleaner: OCRCleaner
    ) -> None:
        """正常中文正文 / 代码标识符不受影响。"""
        prose = "这是一段正常的中文文档内容，包含技术细节说明与分析。" * 3
        code = "int Zhang_counter = 0; // namespace acme third_party/x"
        assert cleaner.collapse_degenerate_runs(prose) == prose
        assert cleaner.collapse_degenerate_runs(code) == code

    def test_run_confined_to_single_line(
        self, cleaner: OCRCleaner
    ) -> None:
        """折叠不跨行：游程只在所在行内收缩，相邻正常行完整保留。"""
        good_above = "上一行正常内容"
        good_below = "下一行正常内容"
        text = f"{good_above}\n{'mu' * 2000}\n{good_below}"
        result = cleaner.collapse_degenerate_runs(text)
        assert good_above in result
        assert good_below in result
        assert "mu" * 2000 not in result
        # 仍是三行结构
        assert len(result.splitlines()) == 3

    @pytest.mark.asyncio
    async def test_clean_preserves_degenerate_page_for_review(
        self, cleaner: OCRCleaner
    ) -> None:
        """clean() 保留未经确认的重复，正文与图片引用保持可核对。"""
        prefix = 'pui8Src=0x3fcc792000 "'
        raw = (
            "## 调试 backtrace\n\n"
            "正常分析文字内容。\n\n"
            f"{prefix}{'wm' * 5000}\n\n"
            '<div><img src="images/2.jpg" alt="Image" /></div>\n'
        )
        page = PageOCR(
            image_path=Path("/img/test.jpg"),
            image_size=(1603, 1720),
            raw_text=raw,
        )
        result = await cleaner.clean(page)
        cleaned = result.cleaned_text
        assert cleaned is not None
        assert "wm" * 5000 in cleaned
        assert cleaner.has_suspected_degenerate_run(cleaned)
        # 正文标题、dump 上下文、图片引用都保留
        assert "调试 backtrace" in cleaned
        assert "pui8Src=0x3fcc792000" in cleaned
        assert "images/2.jpg" in cleaned


class TestClean:
    """clean() 集成测试"""

    @pytest.mark.parametrize("private", [False, True])
    async def test_missing_output_exception_respects_private_path(
        self, tmp_path: Path, cleaner: OCRCleaner, *, private: bool,
    ) -> None:
        marker = "SYNTHETIC_PRIVATE_PATH"
        page = PageOCR(
            image_path=tmp_path / "page.jpg", image_size=(1, 1), raw_text="",
            output_dir=tmp_path / marker,
        )
        with pytest.raises(FileNotFoundError) as error:
            await cleaner.clean(page, private=private)
        assert (marker in str(error.value)) is not private

    @pytest.mark.asyncio
    async def test_clean_with_fake_data(
        self, cleaner: OCRCleaner
    ) -> None:
        """用构造的假数据测试完整清洗流程"""
        raw = (
            "标题\n\n\n\n\n"  # 多余空行
            "段落A内容比较长的一段话\n\n"
            "段落A内容比较长的一段话\n\n"  # 重复段落
            "段落B"
        )
        page = PageOCR(
            image_path=Path("/img/test.jpg"),
            image_size=(1603, 1720),
            raw_text=raw,
        )
        result = await cleaner.clean(page)
        assert result is page
        assert result.cleaned_text
        assert "\n\n\n" not in result.cleaned_text
        assert result.cleaned_text.count("段落A内容比较长的一段话") == 2
        assert cleaner.count_repeated_paragraph_candidates(result.cleaned_text) == 1

    @pytest.mark.asyncio
    async def test_clean_with_sample_data(
        self, cleaner: OCRCleaner, sample_ocr_dir: Path | None
    ) -> None:
        """用真实样例数据 smoke test"""
        if sample_ocr_dir is None:
            pytest.skip("样例 OCR 数据不存在")

        page = PageOCR(
            image_path=sample_ocr_dir.parent
            / f"{sample_ocr_dir.stem.removesuffix('_OCR')}.JPG",
            image_size=(1603, 1720),
            raw_text="",
            output_dir=sample_ocr_dir,
        )
        result = await cleaner.clean(page)
        assert result.cleaned_text
