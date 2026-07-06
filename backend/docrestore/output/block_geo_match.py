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

"""内容块 ↔ 版面几何块的模糊匹配（JSON 导出 #5，设计 json-export.md §6）。

把 Epic E 高亮的前端匹配（``frontend/src/features/task/blockMatch.ts`` 的
``matchBlock``）**逐字对齐**移植到后端：内容块的精修文本与候选几何块的 raw OCR
文字（已脱敏、同口径）归一化后按子串 / 最长公共子串比例评分，低于阈值判未命中
（**不匹配优于错匹配**）。纯函数、无 IO，供 ``build_document_json`` 构建时求几何。

移植说明：JS ``/[\\s\\p{P}\\p{S}]/u`` 用 ``unicodedata.category`` 起首为 ``P``/``S``
判断标点/符号，空白用 ``str.isspace``；两侧集合极小差异对模糊匹配无实质影响。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from typing import TypeVar

#: 命中阈值：最高分低于此值视为未命中（退化为无几何，与前端一致）。
MATCH_THRESHOLD = 0.5
#: 归一化截断长度：标题 / 短段足够区分，长段取前缀即可（与前端一致）。
PREFIX_LEN = 40

_T = TypeVar("_T")


def normalize_for_match(text: str) -> str:
    """归一化：转小写 → 去空白 + 标点 + 符号 → 截前 ``PREFIX_LEN`` 字。

    精修可能改动空白 / 标点 / 大小写，但正文字符大体保留，去噪后比对更鲁棒。
    """
    filtered = [
        ch
        for ch in text.lower()
        if not ch.isspace() and unicodedata.category(ch)[0] not in ("P", "S")
    ]
    return "".join(filtered[:PREFIX_LEN])


def longest_common_substring(a: str, b: str) -> int:
    """最长公共子串长度（O(n·m) 滚动数组；归一化后串 ≤ PREFIX_LEN，开销可忽略）。"""
    n = len(a)
    m = len(b)
    if n == 0 or m == 0:
        return 0
    best = 0
    prev = [0] * (m + 1)
    for i in range(1, n + 1):
        curr = [0] * (m + 1)
        for j in range(1, m + 1):
            if a[i - 1] == b[j - 1]:
                val = prev[j - 1] + 1
                curr[j] = val
                best = max(best, val)
        prev = curr
    return best


def overlap_score(a: str, b: str) -> float:
    """两归一化串的重合度 [0,1]：一者为另一者子串 → 1；否则最长公共子串 / 较短串长。"""
    if a == "" or b == "":
        return 0.0
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if shorter in longer:
        return 1.0
    return longest_common_substring(a, b) / len(shorter)


def match_block(
    candidates: Sequence[tuple[str, _T]], cursor_text: str,
) -> tuple[_T, float] | None:
    """在候选里选与 ``cursor_text`` 重合度最高者，返回 ``(值, 分数)``。

    ``candidates`` 是 ``(候选文字, 关联值)`` 序列（关联值即调用方要拿回的几何块）。
    最高分 < :data:`MATCH_THRESHOLD` → None（未命中，调用方置几何为空）。
    平手保留先遇到的（阅读序靠前，严格 ``>`` 比较），稳定不抖动。
    """
    target = normalize_for_match(cursor_text)
    if target == "":
        return None
    best: _T | None = None
    best_score = 0.0
    for cand_text, value in candidates:
        candidate = normalize_for_match(cand_text)
        if candidate == "":
            continue
        score = overlap_score(target, candidate)
        if score > best_score:
            best_score = score
            best = value
    if best is None or best_score < MATCH_THRESHOLD:
        return None
    return best, best_score
