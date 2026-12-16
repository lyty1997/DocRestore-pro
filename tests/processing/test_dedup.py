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

"""PageDeduplicator 单元测试"""

from __future__ import annotations

from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from docrestore.models import PageOCR, Region
from docrestore.output.markdown_refs import image_references
from docrestore.pipeline.config import DedupConfig
from docrestore.processing.dedup import (
    AdjacentSourceReview, IncrementalMerger, PageDeduplicator, retain_field_context,
)


def _make_dedup(
    threshold: float = 0.8,
    context_lines: int = 3,
    search_ratio: float = 0.3,
) -> PageDeduplicator:
    """创建 PageDeduplicator 实例"""
    return PageDeduplicator(
        DedupConfig(
            similarity_threshold=threshold,
            overlap_context_lines=context_lines,
            search_ratio=search_ratio,
        )
    )


@pytest.mark.parametrize(("markup", "caption"), [
    ("![图注][FIG]", "图注"), ("![fig][]", "fig"), ("![FIG]", "FIG"),
    ("[![图注][fig]][fig]", "图注"),
    ("> ![图注][fig]", "图注"),
    (r"![图\]注][fig]", r"图\]注"),
    ("| 图 | 代码 |\n|---|---|\n| ![图注][fig] | `![图注][fig]` |", "图注"),
])
def test_local_image_labels_keep_each_pages_crop_and_caption(
    markup: str, caption: str,
) -> None:
    """独立页可以复用引用标签，原文、快捷引用和实际文件都需保真。"""
    literal = "`![示例][fig]`"
    pages = [
        PageOCR(Path(name + ".png"), (1, 1), (
            f"{name} {literal}\n\n{markup}\n\n[原图][fig]\n\n"
            f'> [Fig]:\n> <images/0.jpg> "图题{name}"'
        )) for name in ("one", "two", "three")
    ]
    batch = _make_dedup().merge_all_pages(pages).markdown
    stream = IncrementalMerger(DedupConfig())
    for page in pages:
        stream.add_page(page)
    assert stream.get_markdown() == batch
    assert batch.count(literal) == len(pages)
    assert [(src, alt) for _, src, alt in image_references(batch)] == [
        (f"{name}_OCR/images/0.jpg", caption) for name in ("one", "two", "three")
    ]
    html = MarkdownIt("commonmark").enable("table").render(batch)
    for name in ("one", "two", "three"):
        assert f'<a href="{name}_OCR/images/0.jpg" title="图题{name}">原图</a>' in html


def test_distinct_referenced_crops_cannot_prove_page_overlap() -> None:
    repeated = "图示\n![图][x]\n图注"
    definition = "[x]: images/0.jpg"
    first = PageOCR(Path("one.png"), (1, 1), f"{definition}\n\n{repeated}")
    second = PageOCR(Path("two.png"), (1, 1), f"{repeated}\n\n{definition}")
    dedup = _make_dedup()
    assert dedup.source_overlap(first, second) == 0
    merged = dedup.merge_all_pages([first, second]).markdown
    assert [src for _, src, _ in image_references(merged)] == [
        "one_OCR/images/0.jpg", "two_OCR/images/0.jpg",
    ]


@pytest.mark.parametrize("second_body", [
    "![外 ![内][a b]][a b]\n\n[a b]: images/0.jpg",
    "![外 [内][a b]][a b]\n\n[a b]: images/0.jpg",
    "> ![图][a\n> b]\n\n[a b]: images/0.jpg",
    "![a b][]\n\n> [a\n> b]: images/0.jpg",
    "![a b]\n\n[a b]: images/0.jpg\n[a b]: ignored.jpg",
])
def test_rewritten_page_keeps_rendering_and_source_lines_by_itself(
    second_body: str,
) -> None:
    """逐页渲染不得靠前页补齐嵌套图注，跨行标签不能挪动后续来源行。"""
    first = PageOCR(Path("one.png"), (1, 1), "![甲][a b]\n\n[a b]: images/0.jpg")
    second = PageOCR(Path("two.png"), (1, 1), second_body + "\n\n尾行")
    merged = _make_dedup().merge_all_pages([first, second]).markdown
    _, after = merged.split("<!-- page: two.png -->\n")
    expected = second.text.replace("images/", "two_OCR/images/")
    parser = MarkdownIt("commonmark")
    assert parser.render(after) == parser.render(expected)
    assert after.count("\n") == expected.count("\n")


def test_cross_page_image_reference_without_a_second_definition_is_preserved() -> None:
    first = PageOCR(Path("one.png"), (1, 1), "![甲][x]\n\n[x]: images/0.jpg")
    second = PageOCR(Path("two.png"), (1, 1), "另见 ![乙][x]")
    merged = _make_dedup().merge_all_pages([first, second]).markdown
    assert second.text in merged
    paths = [src for _, src, _ in image_references(merged)]
    assert paths == ["one_OCR/images/0.jpg"] * 2


def test_retained_field_context_is_bounded_and_drops_other_text() -> None:
    """隐私归并只暂存有限字段行，不保留普通段落。"""
    context = retain_field_context([], "姓名: 合成值\n普通段落", separate_next=True)
    assert context == ["姓名: 合成值", "", ""]
    context = retain_field_context(context, "后续正文\n" * 32, separate_next=False)
    assert len(context) == 32
    assert set(context) == {""}


def test_inexact_overlap_is_reported_without_changing_the_merge() -> None:
    """空行差异不能静默漏报，也不能仅因相似而删除任一来源。"""
    shared = ["alpha operation", "beta operation", "gamma operation", "delta operation"]
    first = "\n".join(["first unique", *shared])
    following = "\n".join([shared[0], "", *shared[1:], "second unique"])
    dedup = _make_dedup()
    candidate = dedup.find_overlap_review_candidate(first, following)
    assert candidate is not None
    assert candidate.matched_lines == 4
    assert (candidate.previous_start_line, candidate.previous_end_line) == (2, 5)
    assert (candidate.following_start_line, candidate.following_end_line) == (1, 5)
    merged = dedup.merge_two_pages(first, following)
    assert merged.overlap_lines == 0
    assert first in merged.text
    assert following in merged.text


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85"])
def test_inline_separator_is_one_record_across_mergers(separator: str) -> None:
    shared = "附注\n样本" + separator + "末行"
    first = PageOCR(Path("first.jpg"), (1, 1), "标题\n" + shared)
    second = PageOCR(Path("second.jpg"), (1, 1), shared + "\n收尾")
    dedup = _make_dedup()
    batch = dedup.merge_all_pages([first, second]).markdown
    stream = IncrementalMerger(DedupConfig())
    stream.add_page(first)
    stream.add_page(second)
    assert stream.get_markdown() == batch
    assert batch.count(shared) == 1
    assert dedup.source_overlap(first, second) == 2
    candidate = dedup.find_exact_overlap_review_candidate(first.text, second.text)
    assert candidate is not None
    assert candidate.previous_start_line == 2
    assert candidate.previous_end_line == 3
    assert candidate.following_end_line == 2
    assert candidate.matched_lines == 2


def test_exact_overlap_does_not_need_an_inexact_review_candidate() -> None:
    shared = ["alpha operation", "beta operation", "gamma operation"]
    first = "\n".join(["first unique", *shared])
    following = "\n".join([*shared, "second unique"])
    assert _make_dedup().find_overlap_review_candidate(first, following) is None


def test_overlap_review_only_compares_adjacent_sources() -> None:
    review = AdjacentSourceReview(_make_dedup())
    shared = ["alpha operation", "beta operation", "gamma operation", "delta operation"]
    first = "\n".join(["first unique", *shared])
    following = "\n".join([shared[0], "", *shared[1:], "third unique"])
    assert review.advance(first) is None
    assert review.advance("entirely unrelated intermediate page") is None
    assert review.advance(following) is None


class TestMergeTwoPages:
    """merge_two_pages 测试"""

    def test_overlap_detected(self) -> None:
        """有明确重叠时，重叠只保留一份"""
        text_a = "行1\n行2\n行3\n行4\n行5\n重叠行A\n重叠行B\n重叠行C"
        text_b = "重叠行A\n重叠行B\n重叠行C\n行6\n行7\n行8"
        dedup = _make_dedup(threshold=0.5, search_ratio=0.5)
        result = dedup.merge_two_pages(text_a, text_b)
        assert result.overlap_lines > 0
        assert result.similarity > 0.5
        # 重叠内容只出现一次
        assert result.text.count("重叠行A") == 1
        # 非重叠内容都在
        assert "行1" in result.text
        assert "行8" in result.text

    def test_no_overlap(self) -> None:
        """无重叠时直接拼接"""
        text_a = "完全不同的内容A"
        text_b = "完全不同的内容B"
        dedup = _make_dedup(search_ratio=1.0)
        result = dedup.merge_two_pages(text_a, text_b)
        assert result.overlap_lines == 0
        assert "完全不同的内容A" in result.text
        assert "完全不同的内容B" in result.text

    def test_adjacent_source_overlap_requires_a_matching_published_tail(self) -> None:
        """来源显示重叠，但累计成稿尾部已变化时不得裁掉新页。"""
        previous = "前页独有\n共同甲\n共同乙"
        published = "前页独有\n共同甲\n被改写的尾行"
        following = "共同甲\n共同乙\n后页独有"
        result = _make_dedup().merge_two_pages(
            published, following, previous_source=previous,
        )
        assert result.overlap_lines == 0
        assert published in result.text
        assert following in result.text

    def test_empty_text(self) -> None:
        """空文本处理"""
        dedup = _make_dedup()
        result = dedup.merge_two_pages("", "内容B")
        assert "内容B" in result.text
        assert result.overlap_lines == 0

    def test_long_overlap_with_repeated_lines_uses_the_full_match(self) -> None:
        """超过 20 行且局部重复时，不能只裁掉较短的偶然前后缀。"""
        repeated = "重复的采样说明"
        anchor = "本轮校验的唯一记录"
        overlap = [repeated] * 12 + [anchor] + [repeated] * 17
        first = "\n".join(["上一页独有", *overlap])
        second = "\n".join([*overlap, "下一页独有"])
        result = _make_dedup().merge_two_pages(first, second)
        assert result.overlap_lines == len(overlap)
        assert result.text.splitlines() == ["上一页独有", *overlap, "下一页独有"]

    def test_repeated_one_line_cannot_prove_independent_records_overlap(self) -> None:
        """公共模板只有一类重复行时，不删后页的独立记录。"""
        repeated = "共同模板行"
        first = "\n".join(["编号：A", *([repeated] * 25)])
        second = "\n".join([*([repeated] * 25), "编号：B"])
        result = _make_dedup().merge_two_pages(first, second)
        assert result.overlap_lines == 0
        assert result.text.count(repeated) == 50
        assert "编号：A" in result.text
        assert "编号：B" in result.text

    @pytest.mark.parametrize("field", ["姓名", "联系方式", "record id"])
    def test_conflicting_neighbor_fields_block_apparent_long_overlap(
        self, field: str,
    ) -> None:
        """公共模板前后的关键字段不同，不能删掉后面记录的相同部分。"""
        shared = [f"共同说明 {number}" for number in range(30)]
        first = "\n".join([f"{field}: 值甲", *shared])
        second = "\n".join([*shared, f"{field}: 值乙"])
        result = _make_dedup().merge_two_pages(first, second)
        assert result.overlap_lines == 0
        assert result.text.count(shared[0]) == 2
        assert result.text.count(shared[-1]) == 2
        assert f"{field}: 值甲" in result.text
        assert f"{field}: 值乙" in result.text

    def test_matching_neighbor_fields_allow_verified_overlap(self) -> None:
        shared = ["明确的首行", "明确的续行"]
        first = "\n".join(["姓名: 合成值", *shared])
        second = "\n".join([*shared, "姓名: 合成值"])
        result = _make_dedup().merge_two_pages(first, second)
        assert result.overlap_lines == len(shared)
        assert result.text.count(shared[0]) == 1
        assert result.text.count("姓名: 合成值") == 2

    @pytest.mark.parametrize(
        ("first_line", "second_line"),
        [
            ('message = "one  two"', 'message = "one two"'),
            ("  execute()", "    execute()"),
        ],
    )
    def test_code_whitespace_difference_is_not_overlap(
        self, first_line: str, second_line: str,
    ) -> None:
        """字符串中的空格与代码缩进可能改变含义，不能作为同一来源。"""
        first = f"上页独有\n{first_line}\nreturn result"
        second = f"{second_line}\nreturn result\n下页独有"
        result = _make_dedup().merge_two_pages(first, second)
        assert result.overlap_lines == 0
        assert first_line in result.text
        assert second_line in result.text

    def test_short_tail_head_overlap(self) -> None:
        """短跨页重叠（2-3 行）必须被检测到。

        回归：DDR_适配指南 案例——上页末尾 "也可以在..." + "Usage: ..."
        与下页开头完全一致，旧版 find_longest_match 被 A 中间巧合的
        "Plain Text 复制代码" + 空行重复骗走，导致这 2 行重复保留。
        新版 suffix-prefix 锚定应该精确去重。
        """
        text_a = (
            "前面内容\n\n"
            "Plain Text 复制代码\n\n"  # A 中间的巧合重复
            "一些代码\n\n"
            "Plain Text 复制代码\n\n"  # A 中间再次出现
            "更多代码\n\n"
            "也可以在 Uboot 命令行，通过 stress_test 压测 DDR 读写的正确性\n\n"
            "Usage: stress_test [start end [pattern [iterations]]]"
        )
        text_b = (
            "也可以在 Uboot 命令行，通过 stress_test 压测 DDR 读写的正确性\n\n"
            "Usage: stress_test [start end [pattern [iterations]]]\n\n"
            "Plain Text 复制代码\n\n"
            "1 实际压测代码"
        )
        dedup = _make_dedup(threshold=0.8, search_ratio=0.7)
        result = dedup.merge_two_pages(text_a, text_b)
        # 真正的跨页重叠应被识别
        assert result.overlap_lines > 0
        # 两行跨页重复仅保留一次
        assert result.text.count("也可以在 Uboot 命令行") == 1
        assert result.text.count(
            "Usage: stress_test [start end [pattern [iterations]]]"
        ) == 1
        # B 的新内容完整保留
        assert "1 实际压测代码" in result.text

    def test_middle_coincidence_not_merged(self) -> None:
        """A 中间与 B 头部的巧合重复不应被误判为页面重叠。

        A 的 *尾部* 不包含 B 的头部，但 A 中间恰好有几行与 B 开头相同。
        旧版 find_longest_match 会锁定这个中间匹配导致错误去重 B 的开头。
        新版锚定约束应拒绝这种匹配。
        """
        text_a = (
            "第一段内容\n"
            "巧合行X\n"
            "巧合行Y\n"
            "中间别的内容\n"
            "A 尾部独有的内容\n"
            "A 最后一行"
        )
        text_b = (
            "巧合行X\n"
            "巧合行Y\n"
            "B 独有的新内容\n"
            "B 最后一行"
        )
        dedup = _make_dedup(threshold=0.5, search_ratio=1.0)
        result = dedup.merge_two_pages(text_a, text_b)
        # 不应识别为重叠
        assert result.overlap_lines == 0
        # A、B 完整保留
        assert "A 尾部独有的内容" in result.text
        assert "B 独有的新内容" in result.text
        # 巧合行 A 里一次、B 里一次，合计两次
        assert result.text.count("巧合行X") == 2


class TestMergeAllPages:
    """merge_all_pages 测试"""

    def test_page_markers_inserted(self) -> None:
        """每页头部插入页边界标记"""
        pages = [
            PageOCR(
                image_path=Path("/img/page1.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text="第一页内容",
            ),
            PageOCR(
                image_path=Path("/img/page2.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text="第二页内容",
            ),
        ]
        dedup = _make_dedup()
        doc = dedup.merge_all_pages(pages)
        assert "<!-- page: page1.jpg -->" in doc.markdown
        assert "<!-- page: page2.jpg -->" in doc.markdown

    def test_image_reference_rewrite(self) -> None:
        """图片引用重写为 {stem}_OCR/images/N.jpg"""
        pages = [
            PageOCR(
                image_path=Path("/img/page1.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text="文本\n![](images/0.jpg)\n更多文本",
            ),
        ]
        dedup = _make_dedup()
        doc = dedup.merge_all_pages(pages)
        assert "![](page1_OCR/images/0.jpg)" in doc.markdown
        assert "![](images/0.jpg)" not in doc.markdown

    def test_regions_collected(self) -> None:
        """所有页的 regions 汇总到 images"""
        r1 = Region(bbox=(0, 0, 10, 10), label="img1")
        r2 = Region(bbox=(20, 20, 30, 30), label="img2")
        pages = [
            PageOCR(
                image_path=Path("/img/page1.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text="页1",
                regions=[r1],
            ),
            PageOCR(
                image_path=Path("/img/page2.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text="页2",
                regions=[r2],
            ),
        ]
        dedup = _make_dedup()
        doc = dedup.merge_all_pages(pages)
        assert len(doc.images) == 2

    def test_progress_callback(self) -> None:
        """进度回调被调用"""
        pages = [
            PageOCR(
                image_path=Path(f"/img/page{i}.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text=f"页{i}内容各不相同第{i}段",
            )
            for i in range(3)
        ]
        dedup = _make_dedup()
        progress_calls: list[tuple[int, int]] = []
        dedup.merge_all_pages(
            pages,
            on_progress=lambda c, t: progress_calls.append(
                (c, t)
            ),
        )
        assert len(progress_calls) == 2
        assert progress_calls[0][0] == 1
        assert progress_calls[1][0] == 2

    def test_empty_pages(self) -> None:
        """空页面列表返回空文档"""
        dedup = _make_dedup()
        doc = dedup.merge_all_pages([])
        assert doc.markdown == ""
        assert doc.images == []

    def test_single_page(self) -> None:
        """单页不做合并"""
        pages = [
            PageOCR(
                image_path=Path("/img/page1.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text="唯一一页",
            ),
        ]
        dedup = _make_dedup()
        doc = dedup.merge_all_pages(pages)
        assert "唯一一页" in doc.markdown
        assert "<!-- page: page1.jpg -->" in doc.markdown

    def test_page_marker_order_preserved(self) -> None:
        """多页合并后 page marker 顺序与输入一致"""
        pages = [
            PageOCR(
                image_path=Path(f"/img/page{i}.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text=f"独立内容第{i}段不会重复ABC{i}XYZ",
            )
            for i in range(5)
        ]
        dedup = _make_dedup()
        doc = dedup.merge_all_pages(pages)

        # 提取所有 page marker 的文件名
        import re
        markers = re.findall(
            r"<!-- page: (page\d+\.jpg) -->", doc.markdown,
        )
        expected = [f"page{i}.jpg" for i in range(5)]
        assert markers == expected

    def test_false_overlap_does_not_reorder_markers(
        self,
    ) -> None:
        """相似内容误判重叠时，page marker 仍保持正确顺序"""
        # 模拟 OCR 退化：多页产生相似垃圾文本
        pages = [
            PageOCR(
                image_path=Path(f"/img/page{i}.jpg"),
                image_size=(100, 100),
                raw_text="",
                cleaned_text=(
                    f"性能优化 性能优化 性能优化\n"
                    f"TH1520 诊断手册\n"
                    f"独立内容行{i}"
                ),
            )
            for i in range(4)
        ]
        dedup = _make_dedup(search_ratio=0.7)
        doc = dedup.merge_all_pages(pages)

        import re
        markers = re.findall(
            r"<!-- page: (page\d+\.jpg) -->", doc.markdown,
        )
        expected = [f"page{i}.jpg" for i in range(4)]
        assert markers == expected
