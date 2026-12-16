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

"""IncrementalMerger 单元测试。

核心不变量：对相同输入，`IncrementalMerger` 逐页 `add_page` 后 `get_markdown()`
必须与 `PageDeduplicator.merge_all_pages(pages).markdown` 完全一致。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.models import PageOCR
from docrestore.pipeline.config import DedupConfig
from docrestore.processing.dedup import (
    IncrementalMerger,
    PageDeduplicator,
)


def _make_page(
    filename: str,
    text: str,
    tmp_path: Path,
) -> PageOCR:
    """构造最简 PageOCR。output_dir 设为 tmp_path/{stem}_OCR 以保证
    _rewrite_image_refs 行为一致。"""
    image_path = tmp_path / filename
    output_dir = tmp_path / f"{image_path.stem}_OCR"
    return PageOCR(
        image_path=image_path,
        image_size=(1000, 1500),
        raw_text=text,
        cleaned_text=text,
        regions=[],
        output_dir=output_dir,
    )


@pytest.fixture
def dedup_config() -> DedupConfig:
    return DedupConfig()


class TestBasicBehavior:
    """初始状态 / 单页 / 属性字段行为。"""

    def test_initial_empty(self, dedup_config: DedupConfig) -> None:
        merger = IncrementalMerger(dedup_config)
        assert merger.get_markdown() == ""
        assert merger.page_count == 0
        assert merger.get_all_images() == []

    def test_single_page(
        self, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        merger = IncrementalMerger(dedup_config)
        page = _make_page("a.jpg", "# Hello\n\ncontent", tmp_path)
        merger.add_page(page)
        md = merger.get_markdown()
        assert "<!-- page: a.jpg -->" in md
        assert "# Hello" in md
        assert merger.page_count == 1


class TestConsistencyWithBatch:
    """关键不变量：增量合并 ≡ 批量合并。"""

    def test_two_pages_no_overlap(
        self, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        p1 = _make_page("p1.jpg", "# A\n\nfirst page body\n", tmp_path)
        p2 = _make_page("p2.jpg", "## B\n\nsecond page body\n", tmp_path)

        # 增量
        incr = IncrementalMerger(dedup_config)
        incr.add_page(p1)
        incr.add_page(p2)
        incr_md = incr.get_markdown()

        # 批量
        batch_md = PageDeduplicator(dedup_config).merge_all_pages(
            [p1, p2],
        ).markdown

        assert incr_md == batch_md

    def test_multi_pages_with_overlap(
        self, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        """构造首尾重叠的 3 页，确保 merge_two_pages 做出去重，
        两种合并方式最终结果仍一致。"""
        p1 = _make_page(
            "p1.jpg",
            "line 1\nline 2\nline 3\nline 4\nline 5\n"
            "shared-a\nshared-b\nshared-c\nshared-d\n",
            tmp_path,
        )
        p2 = _make_page(
            "p2.jpg",
            "shared-a\nshared-b\nshared-c\nshared-d\n"
            "middle 1\nmiddle 2\nmiddle 3\nmiddle 4\n"
            "shared-x\nshared-y\nshared-z\nshared-w\n",
            tmp_path,
        )
        p3 = _make_page(
            "p3.jpg",
            "shared-x\nshared-y\nshared-z\nshared-w\n"
            "tail 1\ntail 2\ntail 3\n",
            tmp_path,
        )

        incr = IncrementalMerger(dedup_config)
        for p in (p1, p2, p3):
            incr.add_page(p)
        incr_md = incr.get_markdown()

        batch_md = PageDeduplicator(dedup_config).merge_all_pages(
            [p1, p2, p3],
        ).markdown

        assert incr_md == batch_md
        assert incr.page_count == 3

    def test_image_refs_rewritten(
        self, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        """markdown 图片引用 ![](images/0.jpg) 必须被重写为
        ![]({stem}_OCR/images/0.jpg)，与批量版一致。"""
        body = "## Title\n\n![](images/0.jpg)\n\nparagraph"
        page = _make_page("x.jpg", body, tmp_path)

        incr = IncrementalMerger(dedup_config)
        incr.add_page(page)
        md = incr.get_markdown()
        assert "x_OCR/images/0.jpg" in md
        assert "(images/0.jpg)" not in md

    @pytest.mark.parametrize("example", [
        "<!-- page: demo.jpg --> 图号 5",
        "<!-- page: demo.jpg -->",
    ])
    def test_marker_example_does_not_create_false_overlap(
        self, example: str, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        first = "~~~md\n共同甲\n" + example + "\n共同乙"
        second = "共同甲\n共同乙\n~~~"
        pages = [
            _make_page("one.jpg", first, tmp_path),
            _make_page("two.jpg", second, tmp_path),
        ]
        merger = IncrementalMerger(dedup_config)
        for page in pages:
            merger.add_page(page)
        result = merger.get_markdown()
        assert result == PageDeduplicator(dedup_config).merge_all_pages(pages).markdown
        assert result.count("共同甲") == 2
        assert result.count("共同乙") == 2
        assert example in result

    @pytest.mark.parametrize("middle", ["共同甲\n共同乙", ""])
    def test_no_overlap_across_a_fully_removed_or_empty_page(
        self, middle: str, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        """第三页只能与第二页比较，不能借累计成稿匹配第一页。"""
        first = "独立记录首行\n共同甲\n共同乙"
        third = f"{first}\n第三页独有"
        pages = [
            _make_page("one.jpg", first, tmp_path),
            _make_page("two.jpg", middle, tmp_path),
            _make_page("three.jpg", third, tmp_path),
        ]
        merger = IncrementalMerger(dedup_config)
        for page in pages:
            merger.add_page(page)
        result = merger.get_markdown()
        assert result == PageDeduplicator(dedup_config).merge_all_pages(pages).markdown
        assert result.count("独立记录首行") == 2
        assert result.count("共同甲") == 2
        assert "第三页独有" in result
        assert [result.index(f"<!-- page: {name}.jpg -->")
                for name in ("one", "two", "three")] == sorted(
                    result.index(f"<!-- page: {name}.jpg -->")
                    for name in ("one", "two", "three")
                )

    def test_adjacent_overlap_survives_a_fully_removed_middle_page(
        self, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        """第二页整页重拍后，第三页仍可与它匹配相同的相邻重拍内容。"""
        pages = [
            _make_page("one.jpg", "第一页独有\n共同甲\n共同乙", tmp_path),
            _make_page("two.jpg", "共同甲\n共同乙", tmp_path),
            _make_page("three.jpg", "共同甲\n共同乙\n第三页独有", tmp_path),
        ]
        merger = IncrementalMerger(dedup_config)
        for page in pages:
            merger.add_page(page)
        result = merger.get_markdown()
        assert result == PageDeduplicator(dedup_config).merge_all_pages(pages).markdown
        assert result.count("共同甲") == 1
        assert result.count("共同乙") == 1
        assert "第一页独有" in result
        assert "第三页独有" in result

    def test_previous_record_field_still_protects_a_fully_repeated_page(
        self, dedup_config: DedupConfig, tmp_path: Path,
    ) -> None:
        """前面的已保留上下文与后页字段冲突时，不应删除公共模板。"""
        pages = [
            _make_page("one.jpg", "姓名: 甲\n共同甲\n共同乙", tmp_path),
            _make_page("two.jpg", "共同甲\n共同乙", tmp_path),
            _make_page("three.jpg", "共同甲\n共同乙\n姓名: 乙", tmp_path),
        ]
        merger = IncrementalMerger(dedup_config)
        for page in pages:
            merger.add_page(page)
        result = merger.get_markdown()
        assert result == PageDeduplicator(dedup_config).merge_all_pages(pages).markdown
        assert [page.source_overlap_before for page in pages] == [0, 2, 0]
        assert result.count("共同甲") == 2
        assert "姓名: 甲" in result
        assert "姓名: 乙" in result
