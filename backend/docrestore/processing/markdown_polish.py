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

"""Final-refine 后的轻量 markdown 美化（程序化兜底）。

两个独立操作：
1. `strip_code_block_line_numbers` — 剥代码块内"视觉行号"前缀
   场景：原图代码框左侧的行号被 OCR 识别成 `1 ` `2 ` ... 前缀塞到代码里
   实测残留：U-Boot 51 行 / EMMC 27 行
2. `strip_residual_ui_noise` — 兜底删 LLM 漏过的代码框 UI 噪音行
   场景：cleaner 已剥过一次，但 final_refine 偶尔把"复制代码"塞回输出
   实测残留：EMMC 段 4 retry 后还有 1 处 `Makefile 复制代码`

两个操作都设计成幂等 + 安全：
- 行号剥离：要求代码块内 ≥ 3 行带数字前缀且**单调递增**才剥（排除真实
  代码恰好以数字开头的小概率场景）
- UI 噪音：与 cleaner 共用界面按钮的独立行规则和结构保护范围。
"""

from __future__ import annotations

import logging
import re

from docrestore.output.markdown_refs import (
    html_example_ranges, markdown_blocks, markdown_lines,
)
from docrestore.processing.cleaner import strip_ui_button_lines

logger = logging.getLogger(__name__)


_LINE_NUM_PREFIX_RE = re.compile(r"^([ \t]*)(\d{1,4})[ \t]+(?=\S)")


def _strip_line_numbers(lines: list[str]) -> int:
    """只处理至少三处非递减的正整数行号，保留原缩进和换行。"""
    candidates = []
    previous = 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            # 教程嵌套的代码示例不属于外层围栏的视觉行号。
            return 0
        match = _LINE_NUM_PREFIX_RE.match(line)
        if match and (number := int(match[2])) > 0:
            if number < previous:
                return 0
            previous = number
            candidates.append((i, match))
    if len(candidates) < 3:
        return 0
    for i, match in candidates:
        lines[i] = match[1] + lines[i][match.end():]
    return len(candidates)


def strip_code_block_line_numbers(markdown: str) -> tuple[str, int]:
    """只清理独立、完整的代码围栏，保留开闭行、容器和示例原文。"""
    if "```" not in markdown and "~~~" not in markdown:
        return markdown, 0
    total = cursor = 0
    parts: list[str] = []
    examples = html_example_ranges(markdown)
    span = next(examples, None)
    for start, end, token in markdown_blocks(markdown, {"fence"}):
        while span and span[1] <= start:
            span = next(examples, None)
        if token.level or (span and span[0] < end):
            continue
        lines = markdown_lines(markdown[start:end], keepends=True)
        closing = lines[-1].strip(" \t\r\n")
        if len(closing) < len(token.markup) or closing.strip(token.markup[0]):
            continue
        body = lines[1:-1]
        count = _strip_line_numbers(body)
        if count:
            total += count
            parts.append(markdown[cursor:start + len(lines[0])])
            parts.extend(body)
            cursor = end - len(lines[-1])
    if total:
        logger.info("代码块行号剥离：共剥 %d 行前缀", total)
    parts.append(markdown[cursor:])
    return "".join(parts), total


def strip_residual_ui_noise(markdown: str) -> tuple[str, int]:
    """扫整篇 markdown 删除整行匹配 `UI_NOISE_LINE_RE` 的残留 UI 噪音行。

    与 `OCRCleaner.remove_ui_noise` 用同一正则（cleaner 已先做过；这里
    兜底 LLM 偶尔把这种行带回输出的场景）。

    返回 `(new_markdown, removed_lines)`。
    """
    cleaned, removed = strip_ui_button_lines(markdown)
    if removed:
        logger.info(
            "UI 噪音残留剥离：共删 %d 行", removed,
        )
    return cleaned, removed
