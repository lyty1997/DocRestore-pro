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

"""相邻页重叠检测与合并

按相邻页的原文行边界确认重叠，滚动合并所有页面。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from docrestore.models import (
    MergedDocument,
    MergeResult,
    PageOCR,
    Region,
)
from docrestore.output.markdown_refs import (
    PageImageLabels, iter_page_markers, markdown_lines, rendered_image_matches,
)
from docrestore.pipeline.config import DedupConfig

logger = logging.getLogger(__name__)
_RECORD_FIELD = re.compile(r"^\s*([^:：|<>]{1,32})\s*[:：]\s*(\S.{0,200})\s*$")
_FIELD_CONTEXT_LINES = 32
_REVIEW_BOUNDARY_LINES = 80


@dataclass(frozen=True)
class SourceOverlapCandidate:
    """相邻清洗页中的未确认重叠，行号均从 1 开始。"""

    previous_start_line: int
    previous_end_line: int
    following_start_line: int
    following_end_line: int
    matched_lines: int


def rewrite_image_refs_to_ocr_dir(page: PageOCR, ocr_dirname: str | None = None) -> str:
    """把单页 markdown 里的相对图片引用 ``images/N`` 加上该页 OCR 目录前缀
    （``{ocr_dir}/images/N``），供多页合并后 ``Renderer`` 统一复制与重写。

    支持 markdown ``![](images/..)`` 与 HTML ``src="images/.."`` 两种格式；
    用 ``page.output_dir.name`` 作前缀（兼容 ``{stem}_cropped_OCR``），
    ``output_dir`` 为 None 时回退 ``{stem}_OCR``。文档模式与 PPT 模式共用，
    确保图片引用重写规则单一真相源。
    """
    if ocr_dirname is None:
        ocr_dirname = page.asset_directory_key or (
            page.output_dir.name if page.output_dir else f"{page.image_path.stem}_OCR"
        )
    text = page.text
    # 定义行、尖括号、带标题的图片都可能指向同一裁图；实际目标交给解析器确认。
    matches = re.finditer(r"(?P<target>images/)", text)
    parts: list[str] = []
    cursor = 0
    for match in rendered_image_matches(text, matches):
        start = match.start("target")
        parts.extend((text[cursor:start], f"{ocr_dirname}/"))
        cursor = start
    parts.append(text[cursor:])
    return "".join(parts)


def _line_prefix_table(lines: list[str]) -> list[int]:
    """建立行序列的最长真前后缀表。"""
    prefix = [0] * len(lines)
    for index in range(1, len(lines)):
        matched = prefix[index - 1]
        while matched and lines[matched] != lines[index]:
            matched = prefix[matched - 1]
        if lines[matched] == lines[index]:
            matched += 1
        prefix[index] = matched
    return prefix


def _nearby_field_conflict(
    before: list[str], after: list[str], overlap: int,
) -> bool:
    """重叠两侧的同名字段值不同，不能把公共模板当成重拍证据。"""
    def fields(lines: list[str]) -> dict[str, set[str]]:
        result: dict[str, set[str]] = {}
        for line in lines:
            match = _RECORD_FIELD.fullmatch(line)
            if match:
                key = " ".join(match.group(1).split()).casefold()
                result.setdefault(key, set()).add(match.group(2).strip())
        return result

    left = fields(before[max(0, len(before) - overlap - _FIELD_CONTEXT_LINES):-overlap])
    right = fields(after[overlap:overlap + _FIELD_CONTEXT_LINES])
    return any(left[key] != right[key] for key in left.keys() & right.keys())


def retain_field_context(
    previous: Sequence[str], kept: str, *, separate_next: bool,
) -> list[str]:
    """只保留已发布来源末尾的字段行和空占位，不保存其他正文。"""
    lines = [*previous, *markdown_lines(kept)]
    if separate_next:
        lines.append("")
    return [line if _RECORD_FIELD.fullmatch(line) else ""
            for line in lines[-_FIELD_CONTEXT_LINES:]]


class PageDeduplicator:
    """相邻页重叠检测与合并"""

    def __init__(self, config: DedupConfig) -> None:
        self._config = config

    def _extract_markers_and_content(
        self, lines: list[str], registered: Collection[str] | None,
    ) -> tuple[list[tuple[int, str]], list[str]]:
        """从文本行中提取 page markers 和纯内容。

        Returns:
            (markers, content_lines)
            markers: [(插入位置, marker文本), ...]
            content_lines: 不含 marker 的内容行
        """
        markers: list[tuple[int, str]] = []
        content_lines: list[str] = []
        if registered is None:
            registered = {m[0] for m in iter_page_markers("\n".join(lines))}
        for line in lines:
            if line in registered:
                markers.append((len(content_lines), line))
            else:
                content_lines.append(line)
        return markers, content_lines

    def _find_suffix_prefix_overlap(
        self,
        a_content: list[str],
        b_content: list[str],
    ) -> int:
        """返回满足 A[-k:] 逐行等于 B[:k] 的最大 k。

        锚定到 A 真正尾部和 B 真正头部，避免 find_longest_match 误中页中间巧合。
        - 原样比较空白，避免改写代码缩进、字符串和 Markdown 换行
        - 至少两条不同的非空行，只有单一重复行不能证明同一记录
        - 使用线性时间的前缀表查找完整重叠，避免长重叠被短重复前缀截断
        """
        max_k = min(len(a_content), len(b_content))
        if max_k < 1:
            return 0

        # 重叠长度不会大于后页行数，避免随累积文档增长重复扫描全文。
        tail_a = a_content[-max_k:]
        head_b = b_content[:max_k]
        prefix = _line_prefix_table(head_b)
        matched = 0
        for line in tail_a:
            while matched and (matched == max_k or head_b[matched] != line):
                matched = prefix[matched - 1]
            if head_b[matched] == line:
                matched += 1
        distinct = {line for line in head_b[:matched] if line.strip()}
        return matched if len(distinct) >= 2 else 0

    def merge_two_pages(
        self, text_a: str, text_b: str, *, previous_source: str | None = None,
        registered: Collection[str] | None = None,
    ) -> MergeResult:
        """合并两页文本，检测并去除重叠区域。

        检测策略：
        1. 先做 suffix-prefix 精确锚定（A 真正尾部 == B 真正头部）
        2. 否则仅接受 SequenceMatcher 返回的首尾锚定完整行

        text_a 为累计成稿时，previous_source 必须是紧邻 text_b 的来源页。
        Page marker 行（<!-- page: xxx -->）会被保留，不参与重叠检测。
        """
        lines_a = markdown_lines(text_a)
        lines_b = markdown_lines(text_b)

        if not lines_a or not lines_b:
            combined = text_a + "\n" + text_b
            return MergeResult(
                text=combined, overlap_lines=0, similarity=0.0
            )

        # 提取 markers 和纯内容
        extract = self._extract_markers_and_content
        a_markers, a_content_lines = extract(lines_a, registered)
        b_markers, b_content_lines = extract(lines_b, registered)
        source_lines = a_content_lines
        if previous_source is not None:
            _, source_lines = self._extract_markers_and_content(
                markdown_lines(previous_source), registered,
            )
        overlap, similarity = self._match_overlap(source_lines, b_content_lines)
        # 上一页可能通过其他入口改写或重排；只有成稿尾部仍精确保有
        # 相邻来源的重叠时才可丢弃新页前缀。
        if overlap and (
            a_content_lines[-overlap:] != b_content_lines[:overlap]
            or _nearby_field_conflict(a_content_lines, b_content_lines, overlap)
        ):
            overlap = 0
        if not overlap:
            return MergeResult(text_a + "\n\n" + text_b, 0, similarity)
        return self._assemble_merge(
            a_markers, a_content_lines, b_markers, b_content_lines, overlap, similarity,
        )

    def source_overlap(
        self, first: PageOCR, following: PageOCR, *,
        context_before: Sequence[str] = (),
    ) -> int:
        """只比较相邻清洗页，并在本地对照已发布的有限字段上下文。"""
        labels = PageImageLabels()
        left = markdown_lines(labels.bind(rewrite_image_refs_to_ocr_dir(first)))
        right = markdown_lines(labels.bind(rewrite_image_refs_to_ocr_dir(following)))
        overlap = self._match_overlap(left, right)[0]
        if overlap and context_before and _nearby_field_conflict(
            [*context_before, *left], right, overlap,
        ):
            return 0
        return overlap

    def find_overlap_review_candidate(
        self, previous: str, following: str,
    ) -> SourceOverlapCandidate | None:
        """发现非精确的相邻页首尾候选；不把文字相似当成来源证明。"""
        previous_lines = markdown_lines(previous)
        following_lines = markdown_lines(following)
        exact = self._find_suffix_prefix_overlap(previous_lines, following_lines)
        if exact and not _nearby_field_conflict(previous_lines, following_lines, exact):
            return None
        left = [(i, line) for i, line in enumerate(previous_lines) if line.strip()]
        right = [(i, line) for i, line in enumerate(following_lines) if line.strip()]
        left = left[-_REVIEW_BOUNDARY_LINES:]
        right = right[:_REVIEW_BOUNDARY_LINES]
        blocks = [
            block for block in SequenceMatcher(
                None, [line for _, line in left], [line for _, line in right],
                autojunk=False,
            ).get_matching_blocks() if block.size
        ]
        if not blocks:
            return None
        first, last = blocks[0], blocks[-1]
        matched = sum(block.size for block in blocks)
        distinct = {
            left[index][1]
            for block in blocks for index in range(block.a, block.a + block.size)
        }
        if (matched < 3 or len(distinct) < 3
                or sum(len(line.strip()) for line in distinct) < 40
                or first.b > 2 or len(left) - last.a - last.size > 2):
            return None
        return SourceOverlapCandidate(
            previous_start_line=left[first.a][0] + 1,
            previous_end_line=len(previous_lines),
            following_start_line=1,
            following_end_line=right[last.b + last.size - 1][0] + 1,
            matched_lines=matched,
        )

    def find_exact_overlap_review_candidate(
        self, previous: str, following: str,
    ) -> SourceOverlapCandidate | None:
        """记录精确的相邻来源候选，是否保留须以实际归并结果为准。"""
        left, right = markdown_lines(previous), markdown_lines(following)
        overlap = self._find_suffix_prefix_overlap(left, right)
        if not overlap:
            return None
        return SourceOverlapCandidate(
            previous_start_line=len(left) - overlap + 1,
            previous_end_line=len(left), following_start_line=1,
            following_end_line=overlap,
            matched_lines=sum(bool(line.strip()) for line in right[:overlap]),
        )

    def _match_overlap(
        self, a_content_lines: list[str], b_content_lines: list[str],
    ) -> tuple[int, float]:
        # 路径 1：suffix-prefix 精确锚定
        sp_overlap = self._find_suffix_prefix_overlap(
            a_content_lines, b_content_lines,
        )
        if sp_overlap > 0:
            if _nearby_field_conflict(a_content_lines, b_content_lines, sp_overlap):
                return 0, 0.0
            return sp_overlap, 1.0

        # 路径 2：对纯内容做 SequenceMatcher 最长块检测
        ratio = self._config.search_ratio
        tail_count = max(1, int(len(a_content_lines) * ratio))
        head_count = max(1, int(len(b_content_lines) * ratio))
        tail_a = a_content_lines[-tail_count:]
        head_b = b_content_lines[:head_count]

        # 用 SequenceMatcher 找最长匹配块
        matcher = SequenceMatcher(None, tail_a, head_b)
        match = matcher.find_longest_match(
            0, len(tail_a), 0, len(head_b)
        )

        if match.size == 0:
            return 0, 0.0

        # **关键约束**：匹配块必须同时锚定 A 真尾部和 B 真头部。
        # - match.a + match.size == len(tail_a)：块贴在 tail_a 末尾
        # - match.b == 0：块贴在 head_b 开头
        # 任一不满足说明匹配到了页中间的巧合重复，不是真的页面重叠
        anchored_at_a_tail = (match.a + match.size) == len(tail_a)
        anchored_at_b_head = match.b == 0
        if not (anchored_at_a_tail and anchored_at_b_head):
            return 0, 0.0

        # 检查匹配区域中非空行数量，太少则视为无效重叠
        matched_lines = tail_a[match.a : match.a + match.size]
        distinct_lines = {line for line in matched_lines if line.strip()}
        if len(distinct_lines) < 2:
            return 0, 0.0
        if _nearby_field_conflict(a_content_lines, b_content_lines, match.size):
            return 0, 0.0

        # 计算匹配区域的相似度
        matched_a = "\n".join(matched_lines)
        matched_b = "\n".join(
            head_b[match.b : match.b + match.size]
        )
        similarity = SequenceMatcher(
            None, matched_a, matched_b
        ).ratio()

        if similarity < self._config.similarity_threshold:
            return 0, similarity
        return match.size, similarity

    def _assemble_merge(
        self,
        a_markers: list[tuple[int, str]],
        a_content_lines: list[str],
        b_markers: list[tuple[int, str]],
        b_content_lines: list[str],
        match_size: int,
        similarity: float,
    ) -> MergeResult:
        """根据给定的重叠索引，拼接合并后的文本 + 重插 page markers。"""

        # 合并纯内容：A 的全部（含重叠部分的 A 版本） + B 的非重叠部分
        merged_content = a_content_lines + b_content_lines[match_size:]

        # 重新插入所有 page markers
        result_lines: list[str] = []
        content_idx = 0

        # 插入 A 的 markers
        for pos, marker in a_markers:
            while content_idx < pos and content_idx < len(merged_content):
                result_lines.append(merged_content[content_idx])
                content_idx += 1
            result_lines.append(marker)

        # 插入 B 的 markers（位置需要调整：减去重叠部分）
        for pos, marker in b_markers:
            adjusted_pos = len(a_content_lines) + pos - match_size
            while content_idx < adjusted_pos and content_idx < len(merged_content):
                result_lines.append(merged_content[content_idx])
                content_idx += 1
            result_lines.append(marker)

        # 插入剩余内容
        while content_idx < len(merged_content):
            result_lines.append(merged_content[content_idx])
            content_idx += 1

        combined = "\n".join(result_lines)
        return MergeResult(
            text=combined,
            overlap_lines=match_size,
            similarity=similarity,
        )

    def merge_all_pages(
        self,
        pages: list[PageOCR],
        on_progress: Callable[[int, int], None] | None = None,
    ) -> MergedDocument:
        """滚动合并所有页面。

        - 每页头部插入 <!-- page: {filename} --> 标记
        - 图片引用从 ![](images/N.jpg) 重写为 ![]({stem}_OCR/images/N.jpg)
        - 收集所有页的 regions 汇总到 images

        合并策略：每页文本先 prepend page marker + 重写图片引用，
        再按相邻两张来源页的重叠滚动合并。
        page marker 行是唯一的（含不同文件名），不会被误判为重叠。
        """
        if not pages:
            return MergedDocument(markdown="")

        all_images: list[Region] = []
        total = len(pages) - 1 if len(pages) > 1 else 1

        # 准备各页文本：prepend page marker + 重写图片引用
        page_texts: list[str] = []
        markers: list[str] = []
        labels = PageImageLabels()
        for page in pages:
            marker = f"<!-- page: {page.image_path.name} -->"
            markers.append(marker)
            body = labels.bind(self._rewrite_image_refs(page))
            page_texts.append(f"{marker}\n{body}")
            all_images.extend(page.regions)

        # 滚动合并（带 page marker 的文本）
        merged_text = page_texts[0]
        registered = {markers[0]}
        for i in range(1, len(page_texts)):
            registered.add(markers[i])
            result = self.merge_two_pages(
                merged_text, page_texts[i], previous_source=page_texts[i - 1],
                registered=registered,
            )
            merged_text = result.text
            if on_progress is not None:
                on_progress(i, total)

        return MergedDocument(
            markdown=merged_text.rstrip("\n"),
            images=all_images,
        )

    def _rewrite_image_refs(self, page: PageOCR) -> str:
        """重写图片引用：委托模块级 ``rewrite_image_refs_to_ocr_dir``。"""
        return rewrite_image_refs_to_ocr_dir(page)


class AdjacentSourceReview:
    """只暂存紧邻来源页，供脱敏前发现未确认的重叠。"""

    def __init__(self, dedup: PageDeduplicator) -> None:
        self._dedup = dedup
        self._previous: str | None = None
        self.exact_candidate: SourceOverlapCandidate | None = None

    def advance(self, text: str) -> SourceOverlapCandidate | None:
        previous, self._previous = self._previous, text
        self.exact_candidate = None
        if previous is None:
            return None
        self.exact_candidate = self._dedup.find_exact_overlap_review_candidate(
            previous, text,
        )
        if self.exact_candidate is not None:
            return None
        return self._dedup.find_overlap_review_candidate(previous, text)


class IncrementalMerger:
    """流式增量合并器：逐页 `add_page()` 后可 `get_markdown()` 查看累积文本。

    设计约束（见 streaming-pipeline.md §4.1）：
    - 对相同输入，`IncrementalMerger` 逐页 `add_page(p)` 后 `get_markdown()`
      必须与 `PageDeduplicator.merge_all_pages(pages).markdown` 完全一致。
    - 底层直接复用 `PageDeduplicator.merge_two_pages()` 和 `_rewrite_image_refs`。
    - 不维护页面归属查询（get_page_names_up_to 等）—— 单文档简化后不需要。
    """

    def __init__(self, config: DedupConfig) -> None:
        self._dedup = PageDeduplicator(config)
        self._merged_markdown: str = ""
        self._previous_page_text: str | None = None
        self._page_names: list[str] = []
        self._markers: set[str] = set()
        self._all_regions: list[Region] = []
        self._labels = PageImageLabels()

    def add_page(
        self, page: PageOCR, *, page_name: str | None = None,
        ocr_dirname: str | None = None, source_join: str | None = None,
    ) -> None:
        """合并新页到累积文本，更新 page_names / regions 记录。"""
        marker = f"<!-- page: {page_name or page.image_path.name} -->"
        self._markers.add(marker)
        body = self._labels.bind(rewrite_image_refs_to_ocr_dir(page, ocr_dirname))
        new_page_text = f"{marker}\n{body}"

        if not self._merged_markdown:
            self._merged_markdown = new_page_text
            page.source_overlap_before = 0
        elif source_join is not None:
            self._merged_markdown += source_join + new_page_text
        else:
            result = self._dedup.merge_two_pages(
                self._merged_markdown, new_page_text,
                previous_source=self._previous_page_text,
                registered=self._markers,
            )
            self._merged_markdown = result.text
            page.source_overlap_before = result.overlap_lines

        self._previous_page_text = new_page_text
        self._page_names.append(page.image_path.name)
        self._all_regions.extend(page.regions)

    def get_markdown(self) -> str:
        """返回当前合并的 markdown（与 merge_all_pages 一致，末尾去换行）。"""
        return self._merged_markdown.rstrip("\n")

    def get_all_images(self) -> list[Region]:
        """返回所有已合并页面的 Region 汇总。"""
        return list(self._all_regions)

    @property
    def page_count(self) -> int:
        """已合并的页面数。"""
        return len(self._page_names)
