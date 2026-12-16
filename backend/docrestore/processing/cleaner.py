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

"""OCR 输出清洗器

对单页 OCR 结果做页内去重、乱码移除、空行规范化。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from difflib import SequenceMatcher
from heapq import merge
from html import unescape

import aiofiles
from markdown_it.helpers import parseLinkDestination

from docrestore.models import PageOCR
from docrestore.ocr.base import OCR_RESULT_FILENAME
from docrestore.output.markdown_refs import literal_ranges, markdown_lines

logger = logging.getLogger(__name__)


#: 网页代码框 UI 噪音模式。单行独占（首尾无其他字符）才匹配，防误伤正文。
#: 原图是飞书/Confluence 风格在线文档的拍照，代码框顶部的「语言标签 +
#: 复制按钮」会被 OCR 识别成 `Plain Text 复制代码` / `Bash 复制代码` 这种文本；
#: 还有前缀可能带 ▶/▼/☐ 等视觉符号。这些全是噪音，整行删除。
#: 导出给 markdown_polish 在 final_refine 之后兜底再扫一遍（LLM 偶有漏）。
UI_NOISE_LINE_RE = re.compile(
    r"^\s*(?:[▶▼☐◆✦◇□■●○▪▫]\s*)?"
    r"(?:"
    r"(?P<language>Plain\s+Text|Bash|Shell|Python|Java|JavaScript|TypeScript|"
    r"C\+\+|C#|Go|Rust|Ruby|PHP|SQL|JSON|YAML|XML|HTML|CSS|Markdown|"
    r"Dockerfile|Makefile|Kotlin|Swift|C)\s*复制代码"
    r"|复制代码"
    r")\s*$",
    re.IGNORECASE,
)


#: 退化重复折叠的最小触发长度（字符）。低于此的重复段（短 markdown 分隔线、
#: ``...`` 省略号、``0x0000`` 等）一律不动，避免误伤正文。60 字符 ≈ 2 字符单元
#: 重复 30 次，自然正文 / 代码几乎不可能出现。
DEGENERATE_RUN_MIN_CHARS = 60

#: 纯分隔符单元集合：单元仅由这些字符构成的重复不折叠，保护 markdown 下划线
#: （``====``）、代码 banner（``####``）、分隔线（``----``）、表格边框等结构。
DEGENERATE_DIVIDER_CHARS = frozenset("-=*#_~|+. \t")
_NON_DIVIDER_RE = re.compile(r"[^\-=*#_~|+. \t]")
_NEAR_RUN_WINDOW = 128
_NEAR_RUN_MAX_PERIOD = 16
_NEAR_RUN_MAX_MISMATCHES = 16

#: 短单元（1–4 字符）重复 ≥9 次（含首项）的游程。真正阈值由
#: ``DEGENERATE_RUN_MIN_CHARS`` 在回调里按字符数把关；此处量词压低以统一覆盖
#: 各单元长度。``.`` 不跨行（无 DOTALL），游程天然限定单行内。反向引用游程为
#: 线性匹配（单元长度仅 4 种选择），无灾难性回溯。
DEGENERATE_RUN_RE = re.compile(r"(.{1,4}?)\1{8,}")

#: 解码器也会循环输出整段路径、类型或格式串。只折叠至少 16 份、合计至少
#: 256 字符的精确副本；保留普通 printf 的多参数格式串和少量相同技术词。
_TOKEN_RUN_RE = re.compile(r"(.{5,64}?)\1{15,}")
_TOKEN_RUN_MIN_CHARS = 256
_IDENTIFIER_RUN_MIN_CHARS = 1024
_IDENTIFIER_RUN_MIN_REPETITIONS = 64
_IDENTIFIER_UNIT_RE = re.compile(r"[A-Za-z0-9_]+\Z")
_TECHNICAL_TOKEN_RE = re.compile(
    r"/[A-Za-z_][\w.-]*/|\*[A-Za-z_]\w*_[A-Za-z0-9]+\b|"
    r"%[-+#0-9.*]*[diouxXeEfFgGaAcspn]\b|"
    r"\w+::\w+<|<[A-Za-z_]\w*>",
)

#: OCR Markdown 可能把幻觉输出到 HTML 单元格内。拆开真实标签，避免跨单元格
#: 折叠并破坏行列、图片引用或属性。转义后的文字仍然可以参加游程检测。
_MARKUP_RE = re.compile(
    r"""(</?[A-Za-z][\w:-]*(?=[\s/>])(?:[^<>"']|"[^"]*"|'[^']*')*>)""",
)

_LINK_TARGET = re.compile(
    r"\](?:\(|:)[ \t]*(?:\r?\n[ \t]*)?|\b(?:https?://|www\.)[^\s<>]+", re.I,
)


def _quoted_ranges(text: str) -> Iterator[tuple[int, int]]:
    """保守保护成对的字符串；未闭合引号不吞掉后续整篇正文。"""
    i = 0
    while i < len(text):
        if text[i] not in "\"'":
            i += 1
            continue
        start = i
        quote = text[i]
        if quote == "'" and i and text[i - 1].isalnum():
            i += 1
            continue
        triple = text.startswith(quote * 3, i)
        delimiter = quote * (3 if triple else 1)
        i += len(delimiter)
        while i < len(text):
            if text[i] == "\\":
                i += 2
            elif text.startswith(delimiter, i):
                i += len(delimiter)
                yield start, i
                break
            elif text[i] == "\n" and not triple:
                break
            else:
                i += 1



def _link_target_ranges(text: str) -> Iterator[tuple[int, int]]:
    """定位链接目的地，包括嵌套括号、转义和另起一行的引用定义。"""
    cursor = 0
    for match in _LINK_TARGET.finditer(text):
        if match.start() < cursor:
            continue
        if match[0].startswith("]"):
            destination = parseLinkDestination(text, match.end(), len(text))
            if not destination.ok:
                continue
            end = destination.pos
        else:
            end = match.end()
        yield match.start(), end
        cursor = end


def _in_literal_or_link(text: str, start: int) -> bool:
    """保守识别当前行的引号和链接上下文，避免把用户数据折叠成标记。"""
    prefix = text[text.rfind("\n", 0, start) + 1:start]
    if re.search(r"(?:https?://|www\.|\]\(|/|[A-Za-z]:\\)\S*$", prefix):
        return True
    quote: str | None = None
    escaped = False
    for char in prefix:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif quote is None and char in "\"'`":
            quote = char
        elif char == quote:
            quote = None
    return quote is not None


def _partition_ranges(
    text: str, ranges: Iterator[tuple[int, int]],
) -> Iterator[tuple[bool, str]]:
    """合并已经排序的重叠保护区，保留原文全部字符。"""
    cursor = 0
    for start, end in ranges:
        if start > cursor:
            yield True, text[cursor:start]
        if end > cursor:
            yield False, text[max(start, cursor):end]
            cursor = end
    yield True, text[cursor:]


def _protected_ranges(
    text: str, *, protect_tables: bool = False,
) -> Iterator[tuple[int, int]]:
    """以原文坐标合并代码、字面量、标签和链接的保护范围。"""
    return merge(
        _link_target_ranges(text), (m.span() for m in _MARKUP_RE.finditer(text)),
        literal_ranges(text, tables=protect_tables), _quoted_ranges(text),
    )


def _editable_runs(
    text: str, *, protect_tables: bool = False,
) -> Iterator[tuple[bool, str]]:
    yield from _partition_ranges(
        text, _protected_ranges(text, protect_tables=protect_tables),
    )


def ui_button_lines(text: str) -> Iterator[tuple[int, re.Match[str], bool]]:
    """定位独立的复制按钮候选。返回行首、整行匹配和是否属于受保护的示例。"""
    if "复制代码" not in text:
        return
    spans = _protected_ranges(text, protect_tables=True)
    span = next(spans, None)
    offset = 0
    for line in markdown_lines(text, keepends=True):
        if match := UI_NOISE_LINE_RE.fullmatch(line):
            while span and span[1] <= offset:
                span = next(spans, None)
            yield offset, match, span is not None and span[0] < offset + len(line)
        offset += len(line)


def strip_ui_button_lines(text: str) -> tuple[str, int]:
    """按完整原文的整行坐标清除按钮，保留相邻结构和原有行末。"""
    kept: list[str] = []
    cursor = 0
    for offset, match, protected in ui_button_lines(text):
        if not protected:
            kept.append(text[cursor:offset])
            cursor = offset + len(match[0])
    return "".join(kept) + text[cursor:], len(kept)


def _degenerate_match(
    match: re.Match[str], min_chars: int, *, protect_context: bool,
) -> bool:
    """统一折叠与线索检测的重复阈值；检测可包含受保护的代码和字符串。"""
    run, unit = match.group(0), match.group(1)
    if len(run) < min_chars or "|" in unit:
        return False
    if protect_context and unit.isdigit():
        # 长数字也可能是完整数值、编号或表格单元格；只能作为复核线索。
        return False
    if match.re is not _TOKEN_RUN_RE:
        return not all(ch in DEGENERATE_DIVIDER_CHARS for ch in unit)
    technical = bool(_TECHNICAL_TOKEN_RE.search(unescape(unescape(unit * 3))))
    identifier = (
        len(run) >= _IDENTIFIER_RUN_MIN_CHARS
        and len(run) // len(unit) >= _IDENTIFIER_RUN_MIN_REPETITIONS
        and "_" in unit and bool(_IDENTIFIER_UNIT_RE.fullmatch(unit))
        and (not protect_context
             or not _in_literal_or_link(match.string, match.start()))
    )
    return len(run) >= _TOKEN_RUN_MIN_CHARS and (technical or identifier)


def _has_near_degenerate_run(text: str) -> bool:
    """按固定窗口查找近似短周期；只提供线索，不推断来源是否重复。"""
    for line in markdown_lines(text):
        if len(line) <= _NEAR_RUN_WINDOW or not _NON_DIVIDER_RE.search(line):
            continue
        for period in range(1, min(_NEAR_RUN_MAX_PERIOD,
                                   len(line) - _NEAR_RUN_WINDOW) + 1):
            mismatches = sum(
                line[i] != line[i - period]
                for i in range(period, period + _NEAR_RUN_WINDOW)
            )
            for end in range(period + _NEAR_RUN_WINDOW, len(line) + 1):
                start = end - _NEAR_RUN_WINDOW - period
                # 主体至少有一个非分隔字符在连续三个周期的同一位置出现。
                # 注释前后缀或分隔线中的孤立字符不参与这种重复。
                if (mismatches <= _NEAR_RUN_MAX_MISMATCHES
                        and any(
                            line[m.start() - period] == m[0] == line[m.start() + period]
                            for m in _NON_DIVIDER_RE.finditer(
                                line, start + _NEAR_RUN_MAX_PERIOD,
                                end - _NEAR_RUN_MAX_PERIOD,
                            )
                        )):
                    return True
                if end < len(line):
                    mismatches += (line[end] != line[end - period])
                    i = end - _NEAR_RUN_WINDOW
                    mismatches -= (line[i] != line[i - period])
    return False


class OCRCleaner:
    """OCR 输出清洗器"""

    @staticmethod
    async def _read_text(page: PageOCR, *, private: bool) -> str:
        """读取本页结果，隐私任务不在回退警告中输出来源路径。"""
        if page.ocr_input_sha256 is not None:
            return page.raw_text
        if page.output_dir is not None:
            mmd_path = page.output_dir / OCR_RESULT_FILENAME
            if mmd_path.exists():
                async with aiofiles.open(
                    mmd_path, encoding="utf-8"
                ) as f:
                    return await f.read()
            elif page.raw_text:
                # 防御性回退：目录存在但结果文件缺失（可能因取消中断）
                if private:
                    logger.warning("%s 不存在，回退使用 raw_text", OCR_RESULT_FILENAME)
                else:
                    logger.warning(
                        "%s 不存在，回退使用 raw_text: %s",
                        OCR_RESULT_FILENAME, mmd_path,
                    )
                return page.raw_text
            else:
                msg = "OCR 输出文件不存在"
                if not private:
                    msg += f": {mmd_path}"
                raise FileNotFoundError(msg)
        return page.raw_text

    async def clean(
        self, page: PageOCR, *, private: bool = False, defer_structure: bool = False,
    ) -> PageOCR:
        """读取 OCR 结果文件并清洗，填充 cleaned_text。

        跨页结构只有在归并后才能确认，先保留按钮候选和连续空行。
        未经来源确认的长重复及相邻同文段落保留，由调用方报告复核线索。
        """
        text = await self._read_text(page, private=private)
        defer = defer_structure and self.needs_cleanup(text)
        page.cleaned_text = text if defer else self.clean_text(text)
        return page

    @staticmethod
    def needs_cleanup(text: str) -> bool:
        """仅对可能含按钮或连续空行的多页稿件重做结构检查。"""
        return "复制代码" in text or "\n\n\n" in text or "\r" in text

    def clean_text(self, text: str) -> str:
        """在完整的单页或归并稿上清除按钮并规范空行。"""
        text = self.remove_ui_noise(text)
        if "\r" not in text and "\n\n\n" not in text and not text.endswith("\n"):
            return text
        # 只在普通正文中规范换行，保留代码末尾的换行和缩进。
        fragments: list[str] = []
        cursor = 0
        for editable, part in _editable_runs(text, protect_tables=True):
            cursor += len(part)
            if editable:
                part = part.replace("\r\n", "\n").replace("\r", "\n")
                if cursor == len(text):
                    part = part.removesuffix("\n")
                part = self.normalize_whitespace(part)
            fragments.append(part)
        return "".join(fragments)

    def collapse_degenerate_runs(
        self, text: str, min_run_chars: int = DEGENERATE_RUN_MIN_CHARS,
    ) -> str:
        """显式折叠页内精确的超长游程；调用方须先取得独立来源确认。

        典型来源：GDB 内存 dump（``pui8Src=0x... "..."``）里不可读的字节串被
        OCR 识别成 ``wm``/``nt``/``mu``/``00`` 这类 1–4 字符单元重复成百上千次的
        超长单行（实测单行 8000+ 字符）。这类行：

          - 可能是 OCR 幻觉，也可能是合法原文，不能仅凭形状判断；
          - 喂给云端 LLM 精修会让模型陷入同款重复生成直到 finish_reason=length
            截断，触发二分递归重试 → token 爆炸（实测单任务 28M+）；
          - 截断会吞掉段内后续 page marker，导致文档尾页整段消失。

        ``remove_repetitions`` 只比对段落级相似度、``remove_garbage`` 只删非可读
        字符（字母/数字属可读，不删），都漏掉这种"全 ASCII 短单元重复"。本方法
        就地把超长重复段折叠为"样本 + 标记"，保留行首上下文（dump 的变量名 /
        地址仍可读）。

        保护：单元仅由 markdown / 代码分隔符（``-=*#_~|+.`` 与空白）构成的重复
        （``####`` banner、``====`` 下划线、``----`` 分隔线）不折叠。

        ``min_run_chars``：游程总长 < 此值不折叠（默认 60）。
        """
        collapsed = 0

        def _collapse(m: re.Match[str]) -> str:
            nonlocal collapsed
            run = m.group(0)
            unit = m.group(1)
            if not _degenerate_match(m, min_run_chars, protect_context=True):
                return run
            collapsed += 1
            reps = len(run) // len(unit)
            sample = unit * min(3, reps)
            return f"{sample}…[退化重复折叠 {len(run)}字符]"

        def _clean_fragment(fragment: str) -> str:
            part = DEGENERATE_RUN_RE.sub(_collapse, fragment)
            if len(part) >= _TOKEN_RUN_MIN_CHARS:
                part = _TOKEN_RUN_RE.sub(_collapse, part)
            return part

        result = "".join(
            _clean_fragment(part) if editable else part
            for editable, part in _editable_runs(text)
        )
        if collapsed:
            logger.debug("退化重复折叠: 处理 %d 处超长重复", collapsed)
        return result

    def has_suspected_degenerate_run(self, text: str) -> bool:
        """报告包括受保护代码在内的超长重复，但不据此改写原文。"""
        ranges = merge(
            _link_target_ranges(text), (m.span() for m in _MARKUP_RE.finditer(text)),
        )
        for editable, part in _partition_ranges(text, ranges):
            if not editable:
                continue
            for pattern in (DEGENERATE_RUN_RE, _TOKEN_RUN_RE):
                if any(_degenerate_match(m, DEGENERATE_RUN_MIN_CHARS,
                                         protect_context=False)
                       for m in pattern.finditer(part)):
                    return True
            if _has_near_degenerate_run(part):
                return True
        return False

    def remove_ui_noise(self, text: str) -> str:
        """移除拍照网页文档产生的稳定字面 UI 噪音行。

        目前覆盖：
          - 代码框顶部的「{语言标签} 复制代码」行（约 20 种常见语言）
          - 独立的「复制代码」一行
          - 行首以 ▶/▼/☐/◆/✦ 等视觉符号开头的上述模式

        只按整行匹配，不会误伤含这些词的正文。
        """
        cleaned, removed = strip_ui_button_lines(text)
        if removed:
            logger.debug("UI 噪音清理: 移除 %d 行", removed)
        return cleaned

    def remove_repetitions(
        self, text: str, threshold: float = 0.9
    ) -> str:
        """按空行分段，只合并词项和标点相同、排版足够接近的相邻段落。"""
        paragraphs = re.split(r"\n\s*\n", text)
        if len(paragraphs) <= 1:
            return text

        result: list[str] = [paragraphs[0]]
        for para in paragraphs[1:]:
            prev = result[-1].strip()
            curr = para.strip()
            if not prev or not curr:
                result.append(para)
                continue
            # 日志、公式、相邻实验结果可能仅差一个数值或标识符。相似度不能
            # 证明是 OCR 抄重；保留每一处实质差异。
            if prev.split() != curr.split():
                result.append(para)
                continue
            if prev == curr and threshold < 1:
                continue
            similarity = SequenceMatcher(
                None, prev, curr
            ).ratio()
            if similarity <= threshold:
                result.append(para)
        return "\n\n".join(result)

    def count_repeated_paragraph_candidates(self, text: str) -> int:
        """只统计相邻同词段落，不能据此判断它们是否来自同一区域。"""
        paragraphs = re.split(r"\n\s*\n", text)
        previous: list[str] = []
        count = 0
        for paragraph in paragraphs:
            words = paragraph.split()
            if words and words == previous:
                count += 1
            previous = words
        return count

    def remove_garbage(
        self, text: str, threshold: int = 20
    ) -> str:
        """显式过滤工具。字符集无法证明乱码，默认页清洗不调用。"""
        # 匹配连续非 CJK、非 ASCII 可打印、非常见标点的字符
        pattern = re.compile(
            r"[^\u4e00-\u9fff\u3000-\u303f\uff00-\uffef"
            r"a-zA-Z0-9\s\-_.,;:!?()（）【】「」"
            r"《》、。，；：！？·…—\-\[\]{}#*+=/\\|@&^~`'\""
            r"$%<>]{"
            + str(threshold)
            + r",}"
        )
        return pattern.sub("", text)

    def normalize_whitespace(self, text: str) -> str:
        """压缩连续 3+ 空行为 2 个。"""
        return re.sub(r"\n{3,}", "\n\n", text)
