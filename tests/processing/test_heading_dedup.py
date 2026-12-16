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

"""H2 章节去重测试。"""

from __future__ import annotations

import pytest

from docrestore.pipeline.pipeline import _preserves_protected_records
from docrestore.pipeline.quality_report import find_duplicate_h2_titles
from docrestore.processing.heading_dedup import (
    dedup_h2_sections, rendered_heading_counts,
)


def test_inline_separator_does_not_shift_a_following_heading() -> None:
    intro = "引言\u2028续文\n"
    section = "## 标题\n内容\n"
    text, removed = dedup_h2_sections(intro + section * 2)
    assert text == intro + section
    assert len(removed) == 1


@pytest.mark.parametrize("template", [
    "<table><tr><td>\n\n{}\n\n</td></tr></table>", "<code>\n\n{}\n\n</code>",
])
def test_html_example_after_blank_line_cannot_start_a_section(template: str) -> None:
    text = template.format("## 标题\n## 另一行") + "\n\n## 标题\n说明"
    assert dedup_h2_sections(text) == (text, [])
    assert not find_duplicate_h2_titles(text)
    assert rendered_heading_counts(text) == {"标题": 1}


def test_real_heading_with_inline_code_keeps_its_title_and_punctuation() -> None:
    title = "使用 <code>print</code>"
    text = f"## {title}\n\n## {title}：\n"
    assert not find_duplicate_h2_titles(text)
    assert find_duplicate_h2_titles(text + f"\n## {title}\n") == [title]
    assert rendered_heading_counts(text) == {"使用 print": 2}


def test_heading_examples_cannot_hide_removal_of_the_real_heading() -> None:
    table = "<table><tr><td>表</td></tr></table>"
    title = "## Observation"
    source = f"{table}\n{title}\n\nEnd"
    assert not _preserves_protected_records(source, source.replace(title, ""))
    example = f"$$\n{title}\n甲\n$$\n"
    section = f"{title}\n甲\n"
    text, removed = dedup_h2_sections(example + section * 2)
    assert text == example + section
    assert len(removed) == 1


def test_heading_content_survives_level_and_inline_format_changes() -> None:
    source = "# Guide\n\n## **Details**\n\nBody\n"
    output = "## Guide\n\n### Details\n\nBody\n"
    assert _preserves_protected_records(source, output)


def test_reference_link_heading_keeps_document_definition_context() -> None:
    source = "## [Details][topic]\n\n[topic]: /guide\n"
    output = "### [Details](/guide)\n"
    assert _preserves_protected_records(source, output)


def test_heading_in_code_or_an_existing_same_title_cannot_replace_section() -> None:
    source = "# Repeated\n\n## Repeated\n\nBody\n"
    missing = "# Repeated\n\n```markdown\n## Repeated\n```\n\nBody\n"
    assert not _preserves_protected_records(source, missing)


class TestNoDedup:
    def test_no_h2_unchanged(self) -> None:
        md = "# 标题\n正文内容\n更多正文\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []

    def test_single_h2_unchanged(self) -> None:
        md = "## 唯一章节\n正文\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []

    def test_different_h2_titles_unchanged(self) -> None:
        md = "## A\nA 内容\n## B\nB 内容\n## C\nC 内容\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []


class TestDedupSameContent:
    def test_two_identical_sections_keeps_first(self) -> None:
        body = "完全相同的章节内容\n第二行\n第三行\n"
        md = f"## 编译\n{body}## 调试\n调试内容\n## 编译\n{body}"
        out, removed = dedup_h2_sections(md)
        # 两次 ## 编译 → 删一个
        assert out.count("## 编译") == 1
        assert "## 调试" in out
        assert len(removed) == 1
        rec = removed[0]
        assert rec["title"] == "编译"

    def test_three_identical_keeps_one(self) -> None:
        body = "正文长内容很长很长。\n更多内容。\n"
        md = (
            f"## A\n{body}## A\n{body}## A\n{body}"
            "## B\nB 不同内容\n"
        )
        out, removed = dedup_h2_sections(md)
        assert out.count("## A") == 1
        assert out.count("## B") == 1
        assert len(removed) == 2


class TestKeepsLongerVersion:
    def test_truncated_then_complete_keeps_complete(self) -> None:
        """逐字前缀 + 完整正文 → 保留完整版。"""
        truncated = (
            "完成 DDR 配置后，重新编译完整镜像或单独编译"
            " u-boot image 和 "
        )
        complete = (
            truncated + "linux-thead image"
            "（编译方式参考 SDK 使用说明）。"
            "更多详细的内容若干字符填充让 complete"
            "明显比 truncated 长，触发 length_ratio ≤ 0.7 路径。"
            "再加一段填充内容，确保长度差距足够大。"
        )
        md = (
            f"## 编译方式\n{truncated}\n\n"
            "<!-- page: page04727.JPG -->\n\n"
            f"## 编译方式\n{complete}\n"
        )
        out, removed = dedup_h2_sections(md)
        assert out.count("## 编译方式") == 1
        # 必须保留完整版
        assert "linux-thead image" in out
        assert out.count(truncated.strip()) == 1
        # 删除记录：reason 应为 truncated_prefix
        assert removed[0]["reason"] == "truncated_prefix"
        kept_chars = removed[0]["kept_body_chars"]
        removed_chars = removed[0]["removed_body_chars"]
        assert isinstance(kept_chars, int)
        assert isinstance(removed_chars, int)
        assert kept_chars > removed_chars

    def test_unverified_ocr_variation_is_preserved(self) -> None:
        """技术术语不同无法用相似度确认是 OCR 的错误。"""
        prefix = "完成配置后，重新编译完整镜像或单独编译 u-boot image 和 "
        short = prefix + "Linux, theod jn"
        long = prefix + "linux-thead image（更多构建步骤和配置说明）。" * 4
        md = f"## 编译方式\n{short}\n## 编译方式\n{long}\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []


class TestDifferentSectionsKept:
    def test_similar_sections_keep_different_instructions(self) -> None:
        context = "样本已经保存且确认传感器处于正常工作状态。" * 30
        first = context + "这个阀门不得关闭。" + context
        second = context + "这个阀门可以关闭。" + context
        md = f"## 控制\n{first}\n## 控制\n{second}\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []

    def test_shorter_section_with_different_instruction_is_not_truncated(
        self,
    ) -> None:
        first = "压力达到10巴时立即停机"
        second = "压力达到10巴时不用立即停机，后续继续运行并记录足够长的诊断信息。"
        md = f"## 规范\n{first}\n## 规范\n{second}\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []

    def test_different_code_indentation_or_comments_are_kept(self) -> None:
        pairs = [
            ("if ready:\n    send()\n    stop()", "if ready:\n    send()\nstop()"),
            ("same body\n<!-- APPROVED -->", "same body\n<!-- PENDING -->"),
        ]
        for first, second in pairs:
            md = f"## 步骤\n{first}\n## 步骤\n{second}\n"
            out, removed = dedup_h2_sections(md)
            assert out == md
            assert removed == []

    def test_heading_examples_inside_code_fences_remain_intact(self) -> None:
        code = "## Guide\nB\n## Guide\nB"
        md = f"## 使用\n```markdown\n{code}\n```\n## 附录\n完成\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []

    def test_dedup_keeps_actual_page_markers_outside_code(self) -> None:
        example = "<!-- page: example -->"
        body = f"说明\n```html\n{example}\n```\n"
        pages = ["<!-- page: one -->", "<!-- page: two -->"]
        md = (
            f"{pages[0]}\n## 配置\n{body}{pages[1]}\n"
            f"## 配置\n{body}"
        )
        out, removed = dedup_h2_sections(md)
        assert len(removed) == 1
        assert out.count(example) == 1
        assert all(page in out for page in pages)
        assert out.index(pages[0]) < out.index(pages[1])

    def test_headings_inside_html_table_are_not_sections(self) -> None:
        table = "<table>\n## 例子\n文字\n## 例子\n文字\n</table>\n"
        md = f"## 内容\n{table}\n## 附录\n完成\n"
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []

    @pytest.mark.parametrize("bridge", ["", "仪器校准流程"])
    def test_common_short_section_cannot_bridge_two_observations(
        self, bridge: str,
    ) -> None:
        common = "仪器校准流程"
        pump = f"{common}：泵的流量维持在每分钟八毫升。"
        photo = f'{common}：操作员应核对传感器读数并附图。<img src="images/0.jpg">'
        md = f"## 参数\n{pump}\n## 参数\n{bridge}\n## 参数\n{photo}\n"
        out, removed = dedup_h2_sections(md)
        assert pump in out
        assert photo in out
        assert [item["removed_index"] for item in removed] == [1]
        assert removed[0]["reason"] == ("truncated_prefix" if bridge else "empty_body")

    def test_page_marker_does_not_make_truncated_body_the_keeper(self) -> None:
        short = "低速采样记录"
        long = f"{short}，停机前每秒采样两次，重复三轮。"
        marker = "<!-- page: " + "source-" * 20 + ".png -->"
        md = f"## 校准\n{short}\n{marker}\n## 校准\n{long}\n"
        out, removed = dedup_h2_sections(md)
        assert long in out
        assert len(removed) == 1
        assert removed[0]["kept_index"] == 1
        assert out.index(marker) < out.index(long)

    def test_adjacent_removals_preserve_page_of_surviving_content(self) -> None:
        pages = [f"<!-- page: capture-{i}.png -->" for i in range(1, 5)]
        title, short = "## 观察", "设备完成初始化。"
        long = f"{short}运行进入稳定期，继续保存结果；采样完成后停机。"
        last = "## 附录\n实验完成。\n"
        md = (f"{pages[0]}\n{title}\n{short}\n{pages[1]}\n{title}\n{short}\n"
              f"{pages[2]}\n{title}\n{long}\n{pages[3]}\n{last}")
        out, removed = dedup_h2_sections(md)
        assert [r["removed_index"] for r in removed] == [0, 1]
        expected = [*pages[:3], title, long, pages[3], *last.splitlines()]
        assert out.splitlines() == expected

    @pytest.mark.parametrize(("first", "second"), [
        ("延迟 8 ms", "延迟 9 ms"),
        ("延迟 8 ms", "延迟 8 ns"),
        ("延迟 8 毫秒", "延迟 8 微秒"),
        ("电压 .8 V", "电压 8 V"),
        ('<img src="images/0.jpg">', '<img src="images/1.jpg">'),
        ("![读数](images/a.jpg)", "![读数](images/b.jpg)"),
    ])
    def test_nearly_identical_measurements_and_figures_are_kept(
        self, first: str, second: str,
    ) -> None:
        context = "采集稳定后保存原始结果，完成采样后关闭电源。" * 6
        md = "".join(
            f"## 校准\n{context}{value}{context}\n" for value in (first, second)
        )
        out, removed = dedup_h2_sections(md)
        assert out == md
        assert removed == []

    def test_truncated_measurements_may_gain_new_readings_at_the_end(self) -> None:
        short = "延迟 8 ms，开始二次测量。"
        long = f"{short}再运行下一组，延迟为 9 ms。所有结果保存到日志。"
        md = f"## 校准\n{short}\n## 校准\n{long}\n"
        out, removed = dedup_h2_sections(md)
        assert out.count(short) == 1
        assert long in out
        assert removed[0]["reason"] == "truncated_prefix"

    def test_same_title_different_content_both_kept(self) -> None:
        """同名 H2 但内容差异极大（真不同章节）→ 全部保留。"""
        md = (
            "## 调试\n用 GDB 调试 ARM 平台。\n"
            "GDB 启动命令是 gdb-multiarch。\n"
            "## 其他\n其他正文\n"
            "## 调试\n用 OpenOCD 调试 RISC-V 平台。\n"
            "OpenOCD 配置完全不同的硬件。\n"
        )
        out, removed = dedup_h2_sections(md)
        # 两个 ## 调试 都应保留
        assert out.count("## 调试") == 2
        assert removed == []

    def test_scattered_subsequence_not_merged(self) -> None:
        """#20：短节字符作为散点子序列散落长节（子序列和→1.0）但内容不同。

        旧实现按子序列总和判定 asymm≥0.9 会把短节静默删除（伪 truncated）。
        修复后要求存在足够长的【连续】匹配块作锚——散点连续块占比极低，
        两节都应保留。
        """
        short_body = "甲乙丙丁戊己庚辛壬癸子丑"  # 12 字
        # 每字之间插入 filler → short 整体是 long 的有序子序列，但无长连续块
        long_body = (
            "甲一乙二丙三丁四戊五己六庚七辛八壬九癸十子甲丑乙"
            "另有大量与短节无关的补充说明内容把长度继续拉长以触发显著更短判定"
        )
        md = (
            f"## 配置\n{short_body}\n"
            "## 别节\n无关正文\n"
            f"## 配置\n{long_body}\n"
        )
        out, removed = dedup_h2_sections(md)
        assert out.count("## 配置") == 2
        assert removed == []
        assert short_body in out
        assert long_body in out

    def test_similar_but_not_truncated_kept(self) -> None:
        """同名 H2 + body 共享前缀 + 各自有独有尾部（不是 truncated）→ 保全。

        这是关键安全用例：避免误删"两节内容相似但都有独有尾部"的场景。
        例如 H2 段尾 + 正文继续到下个 H2 之前的"邻居正文"。
        """
        shared = "公共前缀正文很长很长。" * 5  # ~70 chars
        body_a = shared + "中间正文 A 独有尾部"
        body_b = shared + "后续正文 B 独有尾部"
        md = f"## 重复\n{body_a}\n## 别的\n别的内容\n## 重复\n{body_b}\n"
        out, removed = dedup_h2_sections(md)
        # 两节长度接近、ratio 高（共享 70/77）但 < 0.95，不该合并
        assert out.count("## 重复") == 2
        assert removed == []
        assert "中间正文 A 独有尾部" in out
        assert "后续正文 B 独有尾部" in out


class TestSpacing:
    def test_paragraph_separator_after_removal(self) -> None:
        body = "相同的章节体内容很长。\n第二行。\n第三行。\n"
        md = (
            "前章节内容\n\n"
            f"## 重复\n{body}\n"
            "中间正文。\n\n"
            f"## 重复\n{body}\n"
            "后章节内容\n"
        )
        out, _ = dedup_h2_sections(md)
        # 不会粘连
        assert "中间正文。后章节内容" not in out
        # 没有 4 连续换行
        assert "\n\n\n\n" not in out
        assert "前章节内容" in out
        assert "中间正文" in out
        assert "后章节内容" in out


class TestRealWorldRetryRemainder:
    """复现实测：signal 4 retry 后还残留的重复 H2。"""

    def test_bootrom_duplicate(self) -> None:
        """启动流程介绍：BootROM 章节重复 1 次。"""
        body = (
            "BootROM 是固化在 ROM 里的一段代码，"
            "上电启动后，它会初始化外部存储设备。\n"
            "其主要功能如下：\n"
            "- 初始化 CPU\n"
            "- 加载 SPL 到 SRAM\n"
        )
        md = (
            "## 概述\n概述内容\n"
            f"## BootROM\n{body}\n"
            "## SPL\nSPL 内容\n"
            f"## BootROM\n{body}\n"
        )
        out, removed = dedup_h2_sections(md)
        assert out.count("## BootROM") == 1
        assert len(removed) == 1
        assert removed[0]["title"] == "BootROM"
