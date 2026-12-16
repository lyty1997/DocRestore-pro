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

"""H2 章节程序化去重（post-final_refine 兜底，配合 table_dedup）。

场景：
- 跨页拍照重叠：page A 末尾出现「## 编译方式 + 半截被截断的正文」+ page B
  开头出现「## 编译方式 + 完整的正文」 → final_refine 偶尔识别不出
- LLM 重做 (signal 4) 也只能改善到 1-2 个剩余（实测 4/6 doc 留有重复 H2）

合并判定：
- 正文逐字相同，或待删节为空。
- 待删节显著更短（≤ 保留节的 70%），且是保留节的逐字前缀。

策略（满足任一路径）：
- 按实际正文长度从长到短选择保留项，每次删除须与最终保留项直接匹配
- 删除其他副本及其 body 到下一个 H1/H2 之前的所有内容

不动：
- 单独出现的 H2
- H1 / H3+
- 代码和 HTML 中的标题样例
- 同名但正文不同的章节，包括缩进、否定词、单位和图片引用不同的情况
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from itertools import accumulate

from markdown_it import MarkdownIt

from docrestore.output.markdown_refs import (
    configure_markdown, html_example_rows, markdown_lines, rendered_inline_text,
)

logger = logging.getLogger(__name__)


@dataclass
class _H2Section:
    h2_start: int
    section_end: int
    title: str
    body: str
    comparison_body: str
    page_markers: list[str]


_BLOCKS = configure_markdown(MarkdownIt("commonmark").disable("inline"))
_ATX_HEADING_RE = re.compile(r"^(#{1,2})[ \t]+(.+?)[ \t]*\r?$")
# 与归并器单独插入一行的页锚点格式一致。
_PAGE_LINE_RE = re.compile(
    r"<!-- page: (?:(?!-->)[^\r\n])+ -->[ \t]*(?:\r\n?|\n|$)",
)


def _normalize_title(s: str) -> str:
    """归一化标题：压空白 + 去尾标点。"""
    return " ".join(s.split()).rstrip("：:。.")


def _should_merge(
    body_a: str,
    body_b: str,
    *,
    truncation_length_ratio: float = 0.7,
) -> tuple[bool, float, str]:
    """比较最终保留节与候选节，只采纳全文一致或完整前缀。"""
    if body_a == body_b:
        return True, 1.0, "identical"
    if not body_a or not body_b:
        return True, 0.5, "empty_body"
    short, long_ = (body_a, body_b) if len(body_a) <= len(body_b) else (body_b, body_a)
    if len(short) <= len(long_) * truncation_length_ratio and long_.startswith(short):
        return True, 1.0, "truncated_prefix"
    return False, 0.0, "no_match"


def _markdown_boundaries(
    markdown: str,
) -> tuple[list[int], list[tuple[int, int, str]], list[tuple[int, int, str]]]:
    """获取真实标题和独立页锚点，跳过围栏代码及 HTML 内容。"""
    lines = markdown_lines(markdown, keepends=True)
    offsets = [0, *accumulate(map(len, lines))]
    headings: list[tuple[int, int, str]] = []
    markers: list[tuple[int, int, str]] = []
    examples = html_example_rows(markdown)
    for token in _BLOCKS.parse(markdown):
        if token.map is None or token.level != 0:
            continue
        row, after = token.map
        if (token.type == "heading_open" and token.tag in {"h1", "h2"}
                and row not in examples):
            match = _ATX_HEADING_RE.match(lines[row])
            if match:
                headings.append((row, len(match[1]), match[2].strip()))
        elif token.type == "html_block" and after == row + 1:
            if _PAGE_LINE_RE.fullmatch(lines[row]):
                markers.append((offsets[row], offsets[after], lines[row]))
    return offsets, headings, markers


def _build_sections(markdown: str) -> list[_H2Section]:
    """仅在 Markdown 实际的 H1/H2 之间分节。"""
    offsets, headings, markers = _markdown_boundaries(markdown)
    sections: list[_H2Section] = []
    for i, (row, level, title) in enumerate(headings):
        if level != 2:
            continue
        body_start = offsets[row + 1]
        body_end = (
            offsets[headings[i + 1][0]]
            if i + 1 < len(headings) else len(markdown)
        )
        body = markdown[body_start:body_end]
        page_spans = [
            marker for marker in markers if body_start <= marker[0] < body_end
        ]
        parts: list[str] = []
        cursor = body_start
        for start, end, _ in page_spans:
            parts.append(markdown[cursor:start])
            cursor = end
        parts.append(markdown[cursor:body_end])
        comparison = "".join(parts).replace("\r\n", "\n").strip("\r\n")
        if not comparison.strip():
            comparison = ""
        sections.append(_H2Section(
            h2_start=offsets[row],
            section_end=body_end,
            title=_normalize_title(title),
            body=body,
            comparison_body=comparison,
            page_markers=[marker[2] for marker in page_spans],
        ))
    return sections


def h2_title_counts(markdown: str) -> Counter[str]:
    """统计实际渲染的二级标题，不把代码或 HTML 示例当成章节。"""
    _, headings, _ = _markdown_boundaries(markdown)
    return Counter(title for _, level, title in headings if level == 2 and title)


def rendered_heading_counts(markdown: str, *, level: int | None = None) -> Counter[str]:
    """统计真实标题文字；层级可变更，代码和 HTML 示例不计入。"""
    env: dict[str, object] = {}
    tokens = _BLOCKS.parse(markdown, env)
    examples = html_example_rows(markdown)
    return Counter(
        _normalize_title(rendered_inline_text(tokens[i + 1].content, env=env))
        for i, token in enumerate(tokens[:-1])
        if token.type == "heading_open" and token.tag.startswith("h")
        and token.map and token.map[0] not in examples
        and (level is None or token.tag == f"h{level}")
        and tokens[i + 1].type == "inline"
    )


def _process_title_group(
    sections: list[_H2Section],
    idxs: list[int],
    title: str,
) -> tuple[set[int], list[dict[str, object]]]:
    """对同 title 的一组 H2 索引做合并判定，返回要删的全局索引 + 记录。"""
    bodies = {i: sections[i].comparison_body for i in idxs}
    keepers: list[int] = []
    to_remove: set[int] = set()
    records: list[dict[str, object]] = []
    # “半截与完整版相符”没有传递性。先定较长的保留项，空白节及截断节均
    # 不能作为删除另一节的中间证人。页锚点长度不参与排序。
    for candidate in sorted(idxs, key=lambda i: (-len(bodies[i]), i)):
        for keeper in keepers:
            ok, score, reason = _should_merge(bodies[candidate], bodies[keeper])
            if not ok:
                continue
            to_remove.add(candidate)
            records.append({
                "title": title,
                "kept_index": keeper,
                "removed_index": candidate,
                "score": round(score, 3),
                "reason": reason,
                "kept_body_chars": len(sections[keeper].body),
                "removed_body_chars": len(sections[candidate].body),
            })
            break
        else:
            keepers.append(candidate)
    return to_remove, records


def dedup_h2_sections(
    markdown: str,
) -> tuple[str, list[dict[str, object]]]:
    """扫 markdown 中所有 H2 章节，删除重复副本（保留章节体最长的）。

    判定见 `_should_merge`。

    Returns:
        `(new_markdown, removed_records)`
        removed_records 每条形如
        `{"title": str, "kept_index": int, "removed_index": int,
          "score": float, "reason": str,
          "kept_body_chars": int, "removed_body_chars": int}`
    """
    sections = _build_sections(markdown)
    if len(sections) < 2:
        return markdown, []

    by_title: dict[str, list[int]] = {}
    for i, s in enumerate(sections):
        by_title.setdefault(s.title, []).append(i)

    to_remove: set[int] = set()
    removed_records: list[dict[str, object]] = []
    for title, idxs in by_title.items():
        if len(idxs) < 2:
            continue
        sub_remove, sub_records = _process_title_group(
            sections, idxs, title,
        )
        to_remove.update(sub_remove)
        removed_records.extend(sub_records)

    if not to_remove:
        return markdown, []

    # 只删除节的正文，内部的独占行页锚点按原序传下去。后继保留节仍归属其
    # 实际原页；按原文坐标一次拼接，避免相邻删除区间互相吃掉换行。
    kept: list[str] = []
    cursor = 0
    for index in sorted(to_remove):
        section = sections[index]
        kept.append(markdown[cursor:section.h2_start])
        kept.extend(section.page_markers)
        cursor = section.section_end
    kept.append(markdown[cursor:])

    logger.info(
        "H2 章节去重：从 %d 个 H2 中移除了 %d 个重复",
        len(sections), len(to_remove),
    )
    return "".join(kept), removed_records
