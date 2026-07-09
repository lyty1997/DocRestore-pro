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

"""``block_geo_match`` 模糊匹配纯模块测试（JSON 导出 #5）。

覆盖：归一化去噪 / 截断、最长公共子串、重合度（子串=1、空=0、部分比例）、
``match_block`` 命中 / 阈值未命中 / 空目标 / 空候选跳过 / 平手取先遇 / 返回分数。
"""

from __future__ import annotations

from docrestore.output.block_geo_match import (
    MATCH_THRESHOLD,
    PREFIX_LEN,
    longest_common_substring,
    match_block,
    normalize_for_match,
    overlap_score,
)


def test_normalize_lowercases_and_strips_noise() -> None:
    """转小写 + 去空白 / 标点 / 符号，仅留正文字符。"""
    assert normalize_for_match("Hello, World! （测试）") == "helloworld测试"


def test_normalize_truncates_to_prefix_len() -> None:
    """归一化结果截断到 PREFIX_LEN 字。"""
    raw = "a" * (PREFIX_LEN + 20)
    assert normalize_for_match(raw) == "a" * PREFIX_LEN


def test_normalize_empty_when_all_noise() -> None:
    """全是空白 / 标点 → 归一化为空串。"""
    assert normalize_for_match("  ，。！？ () ") == ""


def test_longest_common_substring_basic() -> None:
    """最长公共子串取连续最长段长度。"""
    assert longest_common_substring("abcdef", "zzcdezz") == 3  # "cde"


def test_longest_common_substring_empty() -> None:
    """任一空串 → 0。"""
    assert longest_common_substring("", "abc") == 0
    assert longest_common_substring("abc", "") == 0


def test_overlap_score_substring_is_one() -> None:
    """较短串是较长串子串 → 满分 1.0。"""
    assert overlap_score("abc", "xxabcxx") == 1.0


def test_overlap_score_empty_is_zero() -> None:
    """任一空串 → 0。"""
    assert overlap_score("", "abc") == 0.0
    assert overlap_score("abc", "") == 0.0


def test_overlap_score_partial_ratio() -> None:
    """非子串时 = 最长公共子串 / 较短串长。"""
    # 较短串 "abcd"(4)，与 "abxx" 的最长公共子串 "ab"(2) → 0.5
    assert overlap_score("abcd", "abxx") == 0.5


def test_match_block_hits_best_candidate() -> None:
    """精修文与某候选高度重合 → 返回该候选值与分数（≥ 阈值）。"""
    # 从"候选文字"派生目标：取候选正文的一段，断言命中同一候选。
    cand_text = "第二季度销售额同比增长"
    result = match_block(
        [("完全无关的另一段落文字内容", "geo_a"), (cand_text, "geo_b")],
        "第二季度销售额同比增长了很多",  # 精修改写：追加尾巴
    )
    assert result is not None
    value, score = result
    assert value == "geo_b"
    assert score >= MATCH_THRESHOLD


def test_match_block_returns_none_below_threshold() -> None:
    """所有候选重合度低于阈值 → None（不匹配优于错匹配）。"""
    result = match_block(
        [("苹果香蕉橙子葡萄", "geo_a"), ("汽车飞机火车轮船", "geo_b")],
        "量子纠缠拓扑绝缘体",
    )
    assert result is None


def test_match_block_empty_target_is_none() -> None:
    """目标归一化为空（纯噪声）→ None。"""
    assert match_block([("正文候选", "geo_a")], "，。！？") is None


def test_match_block_skips_empty_candidate() -> None:
    """候选归一化为空的直接跳过，不影响其它候选命中。"""
    target = "关键正文段落"
    result = match_block(
        [("   ", "geo_empty"), (target, "geo_real")],
        target,
    )
    assert result is not None
    assert result[0] == "geo_real"


def test_match_block_tie_keeps_first() -> None:
    """两候选同分（严格 > 比较）→ 保留先遇到的（阅读序靠前）。"""
    same = "一模一样的正文"
    result = match_block(
        [(same, "geo_first"), (same, "geo_second")],
        same,
    )
    assert result is not None
    assert result[0] == "geo_first"
