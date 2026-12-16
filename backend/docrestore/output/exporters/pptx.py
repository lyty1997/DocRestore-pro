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

"""pptx 导出器（D5）：``document.md`` → PowerPoint，走 python-pptx 逐页自拼。

**为何不用 ``pandoc -t pptx``**（4 轮 spike 实证，2026-06-23）：pandoc 的
pptx 写法**无法让文字与图片同处一张 slide**（块级图片必单独成页、内联图片被丢）。
故改用 python-pptx 自拼页。

**为何按块解析 / 渲染原生表格**（2026-06-23 修复）：早期版本把整行文本直接塞进
文本框，导致 ``document.md`` 里的 HTML ``<table>`` / ``<div>`` 原始标记**当字面文本
漏到 slide 上**（用户可见一长串 ``<table border=1 ...>``）。现改为把一页拆成
**有序块**（正文 / 表格 / 图片）：散文剥掉 HTML 标签只留文本、``<table>`` 复用
公共解析层（:mod:`~docrestore.output.exporters.html_table`）渲染成**原生 pptx
表格**（含合并区）、图片保序嵌入，竖向堆叠。``$..$`` 公式留 TeX 文本（lite 不渲染）。

python-pptx 是纯 Python 依赖：**惰性导入** fail-closed
（:class:`ExportToolUnavailable`）——注册表启动导入本模块，顶层不 import pptx。
详见 ``docs/zh/export-mode.md`` §9.2。
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path
from typing import Any, TypeAlias  # python-pptx 运行期对象无类型存根，边界处标 Any

from markdown_it import MarkdownIt
from markdown_it.token import Token

from docrestore.output.exporters.base import (
    ExportFailed,
    ExportToolUnavailable,
)
from docrestore.output.exporters.html_table import (
    GridCells,
    Merge,
    RawCell,
    build_grid,
    grid_dimensions,
    parse_one_table,
)
from docrestore.output.markdown_refs import (
    configure_markdown, html_example_rows, image_spans, local_image_reference,
    markdown_lines, rendered_tables,
)
from docrestore.output.doc_meta_sidecar import (
    INCOMPLETE_ENTITY_NOTICE, entity_check_notice_end,
)
from docrestore.output.ppt_layout import (
    PptLayout,
    PptLayoutPage,
    load_ppt_layout,
    region_box_emu,
)
from docrestore.privacy.sanitization import stable_failure_summary

logger = logging.getLogger(__name__)

_MARKDOWN = configure_markdown(MarkdownIt("commonmark", {"inline_definitions": True}))
# 真实图片已按整页定位。剩余片段里形似图片的文字（如 HTML 示例）不能再变成图片。
_PROSE = configure_markdown(MarkdownIt("commonmark")).disable(
    ["image", "link", "emphasis"],
)
_HTML = configure_markdown(
    MarkdownIt("zero", {"html": True}).enable(["html_inline", "entity"]),
)
_HTML_BREAK = re.compile(r"<br(?=[\s/>])|</(?:div|p|li|tr|h[1-6]|blockquote)\s*>", re.I)
_MEDIA_PREFIX = re.compile(r"[ \t]*(?:(?:>|(?:[-+*]|[0-9]{1,9}[.)])(?=[ \t]))[ \t]*)+")
_LINE_END = re.compile(r"[ \t]*(?:[\r\n]|$)")

# ── 版式常量（EMU；1 inch = 914400 EMU；16:9 = 13.333in × 7.5in）──────────
_EMU_PER_PT = 12700
_SLIDE_W = 12192000
_SLIDE_H = 6858000
_MARGIN = 365760        # 0.4in
_TITLE_TOP = 274320     # 0.3in
_TITLE_H = 822960       # 0.9in
_CONTENT_TOP = 1188720  # 1.3in
_GAP = 137160           # 0.15in 块间距
_TITLE_PT = 28
_BODY_PT = 14
_TABLE_PT = 11
#: 正文行高（含行距）估算：仅用于把下一块堆到合适位置
_BODY_LINE_H = int(_BODY_PT * 1.5 * _EMU_PER_PT)
#: 表格单行高估算
_TABLE_ROW_H = int(_TABLE_PT * 2.2 * _EMU_PER_PT)
#: 正文每行约可容字宽（按近似全宽字，偏保守→多留空避免重叠）
_BODY_CHAR_W = int(_BODY_PT * 0.95 * _EMU_PER_PT)
#: 内容区底边
_CONTENT_BOTTOM = _SLIDE_H - _MARGIN
#: 单块最小可用高度（剩余不足时给块的兜底高度，宁可轻微出血也不丢内容）
_MIN_BLOCK_H = _EMU_PER_PT * 24


@dataclass(frozen=True)
class _TextBlock:
    """一段正文（多行，已剥 HTML 标签）。"""

    lines: list[str]


@dataclass(frozen=True)
class _TableBlock:
    """一个 HTML 表格（已解析成行）。"""

    rows: list[list[RawCell]]


@dataclass(frozen=True)
class _ImageBlock:
    """一张图片引用（相对 src）。"""

    src: str


#: 页内有序块（正文 / 表格 / 图片）
_Block: TypeAlias = _TextBlock | _TableBlock | _ImageBlock


@dataclass(frozen=True)
class _Heading:
    """标题占用整行，题内的图仍按原位置独立投放。"""

    text: str


def _split_pages(markdown: str, env: dict[str, object] | None = None) -> list[str]:
    """按真正的顶层水平线、其次 H1 切页；代码中的同形行属于其源码。"""
    lines = markdown_lines(markdown, keepends=True)
    examples = html_example_rows(markdown)
    blocks = [t for t in _MARKDOWN.parse(markdown, env)
              if t.map and t.map[0] not in examples]
    for token in blocks:
        if (token.type == "definition" and token.map
                and local_image_reference(token.meta["url"])):
            # 定义已保存在全篇的引用表中，不把声明文字放进幻灯片。
            start, end = token.map
            lines[start:end] = ["\n"] * (end - start)
    cuts = [t.map for t in blocks if t.type == "hr" and t.level == 0 and t.map]
    pages = ["".join(lines[start:end]).strip("\r\n")
             for start, end in zip([0, *(c[1] for c in cuts)],
                                   [*(c[0] for c in cuts), len(lines)], strict=True)]
    pages = [p for p in pages if p.strip()]
    if len(pages) > 1:
        return pages
    headings = [t.map[0] for t in blocks if t.type == "heading_open" and t.tag == "h1"
                and t.level == 0 and t.map]
    bounds = [0, *headings[1:], len(lines)]
    return [page for a, b in zip(bounds, bounds[1:], strict=False)
            if (page := "".join(lines[a:b]).strip("\r\n")).strip()]


def _prose_lines(prose: str, *, raw_html: bool) -> list[str]:
    """只解释行内语法。媒体右侧的井号、空格不能变成标题或缩进代码块。"""
    if raw_html:
        pre = re.match(r"\s*<pre(?=[\s>])", prose, re.I)
        prose = _inline_text(_HTML.parseInline(prose)[0])
        if pre:
            return markdown_lines(prose.removeprefix("\n").removesuffix("\n"))
    elif any(mark in prose for mark in ("<", "`", "$", r"\(", r"\[")):
        prose = _inline_text(_PROSE.parseInline(prose)[0])
    else:
        prose = html.unescape(prose)
    return [ln.strip() for ln in markdown_lines(prose) if ln.strip()]


def _inline_text(token: Token) -> str:
    """拼接展示文字；行内代码原样保留，HTML 控件只取正文。"""
    parts = []
    for child in token.children or []:
        if child.type in {"text", "code_inline", "math_inline"}:
            parts.append(child.content)
        elif child.type in {"softbreak", "hardbreak"}:
            parts.append("\n")
        elif child.type == "html_inline" and _HTML_BREAK.match(child.content):
            parts.append("\n")
    return "".join(parts)


def _heading_text(token: Token, env: dict[str, object] | None) -> str:
    """行内图片没有文字，标题内的原生表格同样不重复写入标题框。"""
    if "<table" in token.content.lower():
        text = token.content
        for table in reversed(list(rendered_tables(text))):
            if parse_one_table(table[0]):
                text = text[:table.start()] + text[table.end():]
        token = _MARKDOWN.parseInline(text, env)[0]
    return _inline_text(token).strip()


def _page_elements(
    page: str, env: dict[str, object] | None,
) -> list[tuple[int, int, _Block | _Heading | Token]]:
    """先按整页确定顶层标题和边界，再合并表格、图片的位置。"""
    elements: list[tuple[int, int, _Block | _Heading | Token]] = []
    starts = list(accumulate(map(len, markdown_lines(page, keepends=True)), initial=0))
    examples = html_example_rows(page)
    tokens = _MARKDOWN.parse(page, env)
    for index, token in enumerate(tokens):
        if not token.map:
            continue
        start, end = (starts[row] for row in token.map)
        if token.type in {"inline", "html_block"}:
            # 只标记原始段落边界，内部图片和表格另按字符位置切出。
            elements.append((start, start, token))
        elif token.map[0] in examples:
            continue
        elif token.type == "heading_open" and token.level == 0:
            heading = _Heading(_heading_text(tokens[index + 1], env))
            elements.append((start, end, heading))
        elif token.type in {"fence", "code_block", "math_flow"}:
            text = page[start:end] if token.type == "math_flow" else token.content
            elements.append((start, end, _TextBlock(markdown_lines(text))))
    for table in rendered_tables(page):
        rows = parse_one_table(table[0])
        if rows:
            elements.append((table.start(), table.end(), _TableBlock(rows)))
    for start, end, src in image_spans(page, env):
        elements.append((start, end, _ImageBlock(src)))
    return sorted(elements, key=lambda item: item[0])


def _media_start(page: str, pos: int, start: int, end: int) -> int:
    """独占一行的媒体才消费列表或引用前缀，同行的比较符、连接号不能删。"""
    if start >= pos and _LINE_END.match(page, end):
        begin = max(0, pos - 1)
        line = max(page.rfind("\n", begin, start), page.rfind("\r", begin, start)) + 1
        if line >= pos and _MEDIA_PREFIX.fullmatch(page, line, start):
            return line
    return start


def _page_blocks(
    page: str, env: dict[str, object] | None,
) -> Iterator[_Block | _Heading]:
    """表格包含其内部元素，标题只消费文字，题图仍按原序出图。"""
    raw_html = False
    pos = table_end = 0
    for start, end, block in _page_elements(page, env):
        if start < table_end or (start < pos and isinstance(block, Token)):
            continue
        if isinstance(block, _TableBlock):
            table_end = end
        if isinstance(block, (_ImageBlock, _TableBlock)):
            start = _media_start(page, pos, start, end)
        if pos < start:
            yield _TextBlock(_prose_lines(page[pos:start], raw_html=raw_html))
        pos = max(pos, end)
        if isinstance(block, Token):
            raw_html = block.type == "html_block"
        else:
            yield block
    if pos < len(page):
        yield _TextBlock(_prose_lines(page[pos:], raw_html=raw_html))


def _parse_page(
    page: str, env: dict[str, object] | None = None,
) -> tuple[str | None, list[_Block]]:
    """提升首个标题，合并相邻正文，表格和图片按出现顺序成独立块。"""
    title: str | None = None
    blocks: list[_Block] = []
    text_lines: list[str] = []
    for block in _page_blocks(page, env):
        if isinstance(block, _Heading):
            if title is None:
                title = block.text or None
            else:
                text_lines.extend(markdown_lines(block.text))
            continue
        if isinstance(block, _TextBlock):
            text_lines.extend(block.lines)
            continue
        if text_lines:
            blocks.append(_TextBlock(text_lines))
            text_lines = []
        blocks.append(block)
    if text_lines:
        blocks.append(_TextBlock(text_lines))
    return title, blocks


def _resolve_image(doc_dir: Path, src: str) -> Path | None:
    """把图片相对引用解析为 doc_dir 内的真实文件；越界 / 远程 / 缺失 → ``None``。"""
    if "://" in src or src.startswith("data:"):
        return None
    base = doc_dir.resolve()
    candidate = (base / src).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _add_title(slide: Any, title: str) -> None:
    """顶部标题框（加粗大字）。"""
    from pptx.util import Emu, Pt  # noqa: PLC0415 — pptx 已加载，懒导入保持模块轻量

    box = slide.shapes.add_textbox(
        Emu(_MARGIN), Emu(_TITLE_TOP), Emu(_SLIDE_W - 2 * _MARGIN), Emu(_TITLE_H),
    )
    frame = box.text_frame
    frame.word_wrap = True
    run = frame.paragraphs[0].add_run()
    run.text = title
    run.font.size = Pt(_TITLE_PT)
    run.font.bold = True


def _estimate_text_height(lines: list[str], width: int) -> int:
    """估算文本块高度（按近似字宽折行计行数）：仅用于把下一块堆到合适位置。"""
    per_line = max(1, width // _BODY_CHAR_W)
    wrapped = sum(max(1, -(-len(line) // per_line)) for line in lines)
    return wrapped * _BODY_LINE_H


def _add_text_block(slide: Any, lines: list[str], top: int, width: int) -> int:
    """正文文本框（每行一段，``$..$`` 公式作为普通文本），返回估算高度供堆叠。"""
    from pptx.util import Emu, Pt  # noqa: PLC0415

    height = _estimate_text_height(lines, width)
    box = slide.shapes.add_textbox(Emu(_MARGIN), Emu(top), Emu(width), Emu(height))
    frame = box.text_frame
    frame.word_wrap = True
    for i, line in enumerate(lines):
        para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        run = para.add_run()
        run.text = line
        run.font.size = Pt(_BODY_PT)
    return height


def _rgb(color: tuple[int, int, int]) -> Any:
    """构造 pptx ``RGBColor``：经 Any 间接引用屏蔽第三方 untyped 构造器。"""
    import pptx.dml.color as pptx_color  # noqa: PLC0415

    rgb_ctor: Any = pptx_color.RGBColor
    return rgb_ctor(*color)


def _populate_table(
    table: Any,
    cells: GridCells,
    merges: list[Merge],
    font_pt: int,
    font_color: tuple[int, int, int] | None = None,
) -> None:
    """填充原生 pptx 表格：逐格写文本 + 字号 + 可选前景色，再合并。"""
    from pptx.util import Pt  # noqa: PLC0415

    color = None
    if font_color is not None:
        color = _rgb(font_color)
    for (r, c), text in cells.items():  # 先填原始单元格文本，再合并
        cell = table.cell(r, c)
        cell.text = text
        for para in cell.text_frame.paragraphs:
            for run in para.runs:
                run.font.size = Pt(font_pt)
                if color is not None:
                    run.font.color.rgb = color
    for r1, c1, r2, c2 in merges:
        table.cell(r1, c1).merge(table.cell(r2, c2))


def _add_table_block(
    slide: Any, rows: list[list[RawCell]], top: int, width: int, max_h: int,
) -> int:
    """把 HTML 表渲染成原生 pptx 表格（含合并区），返回占用高度。"""
    from pptx.util import Emu  # noqa: PLC0415

    cells, merges = build_grid(rows)
    nrows, ncols = grid_dimensions(cells, merges)
    if nrows <= 0 or ncols <= 0:
        return 0
    height = min(nrows * _TABLE_ROW_H, max(_TABLE_ROW_H, max_h))
    table = slide.shapes.add_table(
        nrows, ncols, Emu(_MARGIN), Emu(top), Emu(width), Emu(height),
    ).table
    col_w = max(1, width // ncols)
    for column in table.columns:
        column.width = Emu(col_w)
    _populate_table(table, cells, merges, _TABLE_PT)
    return height


def _add_image_block(
    slide: Any, src: str, doc_dir: Path, top: int, width: int, max_h: int,
) -> int:
    """放置一张图片（等比缩放到 ``width × max_h`` 内），返回占用高度；失败返回 0。"""
    from PIL import Image  # noqa: PLC0415 — Pillow 是硬依赖，懒导入保持模块轻量
    from pptx.util import Emu  # noqa: PLC0415

    path = _resolve_image(doc_dir, src)
    if path is None:
        logger.warning("PPT 导出跳过缺失或无法解析的图片（%s）",
                       stable_failure_summary("PPTX_IMAGE_MISSING", src))
        return 0
    if max_h <= 0:
        return 0
    try:
        with Image.open(path) as img:
            px_w, px_h = img.size
    except (OSError, ValueError) as exc:
        logger.warning("PPT 导出跳过无法读取的图片（%s）",
                       stable_failure_summary("PPTX_IMAGE_UNREADABLE", exc))
        return 0
    if px_w <= 0 or px_h <= 0:
        return 0
    scale = min(width / px_w, max_h / px_h)
    disp_w = max(1, int(px_w * scale))
    disp_h = max(1, int(px_h * scale))
    slide.shapes.add_picture(
        str(path), Emu(_MARGIN), Emu(top), width=Emu(disp_w), height=Emu(disp_h),
    )
    return disp_h


def _render_slide(
    slide: Any, title: str | None, blocks: list[_Block], doc_dir: Path,
) -> None:
    """把一页内容竖向堆叠到一张 slide：标题在顶，正文 / 表格 / 图片按序往下。"""
    if title:
        _add_title(slide, title)
    width = _SLIDE_W - 2 * _MARGIN
    top = _CONTENT_TOP
    for block in blocks:
        remaining = max(_CONTENT_BOTTOM - top, _MIN_BLOCK_H)  # 兜底高度防丢内容
        if isinstance(block, _TableBlock):
            used = _add_table_block(slide, block.rows, top, width, remaining)
        elif isinstance(block, _ImageBlock):
            used = _add_image_block(slide, block.src, doc_dir, top, width, remaining)
        else:
            used = _add_text_block(slide, block.lines, top, width)
        if used > 0:
            top += used + _GAP


# ── 版面定位渲染（Phase-2b）：按 .ppt_layout.json 的 bbox 摆放区域 ───────────

#: 标题类标签：定位文本框加粗 + 字号下限抬高（视觉层级）
_LABEL_TITLE = frozenset({"paragraph_title", "figure_title"})
#: 「视为白底」阈值：背景浅且近中性 → 不填充（白平衡校正后白底=浅中性灰，§11.3）
_FILL_WHITE_MIN = 200  # 背景最暗通道 ≥ 此
_FILL_ACHROMATIC_SPREAD = 30  # 且通道极差 ≤ 此（近中性、非饱和色）
#: 定位文本字号 clamp（pt）：正文 [9,40] / 标题 [12,54]（§11.2）
_POS_FONT_MIN, _POS_FONT_MAX = 9.0, 40.0
_POS_TITLE_MIN, _POS_TITLE_MAX = 12.0, 54.0
#: 行盒高 → 字号反推系数（含行距）
_LINE_TO_FONT = 1.2
#: 近似字宽 / 字号比（宽度护栏估行宽用，偏保守防溢出）
_FONT_CHAR_W_RATIO = 0.6


def _positioned_font_pt(
    box_height_emu: int,
    lines: list[str],
    box_width_emu: int,
    *,
    title: bool,
) -> float:
    """从 EMU box 反推字号（§11.2）：盒高 / 行数 / 行距，加宽度护栏，clamp 到 0.5pt。"""
    lo, hi = (
        (_POS_TITLE_MIN, _POS_TITLE_MAX) if title
        else (_POS_FONT_MIN, _POS_FONT_MAX)
    )
    n = max(1, len(lines))
    raw = (box_height_emu / n / _EMU_PER_PT) / _LINE_TO_FONT
    max_chars = max((len(line) for line in lines), default=1)
    # 宽度护栏：最长行按近似字宽估行宽，超 box 宽则按比例缩字号（raw 抵消，独立盒高）
    width_limited = box_width_emu / (
        max(1, max_chars) * _FONT_CHAR_W_RATIO * _EMU_PER_PT
    )
    raw = min(raw, width_limited)
    return round(max(lo, min(hi, raw)) * 2) / 2


def _is_effectively_white(bg: tuple[int, int, int]) -> bool:
    """背景视为白底（不填充）：浅且近中性——白平衡校正后白底=浅中性灰，残留偏色被吸收，
    而真彩色背景（banner / 色块）饱和度高、不满足。"""
    return (
        min(bg) >= _FILL_WHITE_MIN
        and (max(bg) - min(bg)) <= _FILL_ACHROMATIC_SPREAD
    )


def _apply_textbox_fill(shape: Any, bg_color: tuple[int, int, int] | None) -> None:
    """非白背景 → 文本框实心填充 + 无边框（暗色模式 / 彩色标题栏的浅字才可见，§11.3）。

    bg_color 为 None 或视为白底（``_is_effectively_white``）→ 不填充（保持 slide 默认
    白底、不画多余色块）。"""
    if bg_color is None or _is_effectively_white(bg_color):
        return
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(bg_color)
    shape.line.fill.background()  # 无边框，避免色块描边


def _add_positioned_text(
    slide: Any,
    content: str,
    label: str,
    box: tuple[int, int, int, int],
    fg_color: tuple[int, int, int] | None = None,
    bg_color: tuple[int, int, int] | None = None,
) -> bool:
    """在 box（EMU）放文本框：渲染期字号（§11.2）+ 前景色 + 条件背景填充（§11.3）。

    剥标签后无内容则不放、返回是否真放了内容。fg_color/bg_color 为 None 退默认黑字
    无填充；bg 近白时不填充。"""
    from pptx.util import Emu, Pt  # noqa: PLC0415

    # 定位框是识别器原文，反引号等标点可能属于源码。
    lines = _prose_lines(content, raw_html=True)
    if not lines:
        return False
    left, top, width, height = box
    title = label in _LABEL_TITLE
    shape = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
    _apply_textbox_fill(shape, bg_color)
    frame = shape.text_frame
    frame.word_wrap = True
    font_pt = _positioned_font_pt(height, lines, width, title=title)
    for i, line in enumerate(lines):
        para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        run = para.add_run()
        run.text = line
        run.font.size = Pt(font_pt)
        run.font.bold = title
        if fg_color is not None:
            run.font.color.rgb = _rgb(fg_color)
    return True


def _add_positioned_table(
    slide: Any,
    content: str,
    box: tuple[int, int, int, int],
    font_color: tuple[int, int, int] | None = None,
) -> bool:
    """在 box（EMU）位置渲染原生 pptx 表格（HTML 表，可选前景色），返回是否成功。"""
    from pptx.util import Emu  # noqa: PLC0415

    rows = parse_one_table(content)
    if not rows:
        return False
    cells, merges = build_grid(rows)
    nrows, ncols = grid_dimensions(cells, merges)
    if nrows <= 0 or ncols <= 0:
        return False
    left, top, width, height = box
    table = slide.shapes.add_table(
        nrows, ncols, Emu(left), Emu(top), Emu(width), Emu(height),
    ).table
    col_w = max(1, width // ncols)
    for column in table.columns:
        column.width = Emu(col_w)
    _populate_table(table, cells, merges, _TABLE_PT, font_color)
    return True


def _add_positioned_image(
    slide: Any, image_ref: str, doc_dir: Path, box: tuple[int, int, int, int],
) -> bool:
    """在 box（EMU）内等比缩放居中放图片，返回是否成功。"""
    from PIL import Image  # noqa: PLC0415 — Pillow 是硬依赖，懒导入保持模块轻量
    from pptx.util import Emu  # noqa: PLC0415

    path = _resolve_image(doc_dir, image_ref)
    if path is None:
        logger.warning("PPT 定位图缺失或无法解析，已跳过（%s）",
                       stable_failure_summary("PPTX_IMAGE_MISSING", image_ref))
        return False
    try:
        with Image.open(path) as img:
            px_w, px_h = img.size
    except (OSError, ValueError) as exc:
        logger.warning("PPT 定位图无法读取，已跳过（%s）",
                       stable_failure_summary("PPTX_IMAGE_UNREADABLE", exc))
        return False
    if px_w <= 0 or px_h <= 0:
        return False
    left, top, width, height = box
    scale = min(width / px_w, height / px_h)
    disp_w = max(1, int(px_w * scale))
    disp_h = max(1, int(px_h * scale))
    off_x = left + (width - disp_w) // 2  # box 内居中
    off_y = top + (height - disp_h) // 2
    slide.shapes.add_picture(
        str(path), Emu(off_x), Emu(off_y), width=Emu(disp_w), height=Emu(disp_h),
    )
    return True


def _render_positioned_page(
    slide: Any, page: PptLayoutPage, canvas: tuple[int, int], doc_dir: Path,
) -> int:
    """按 bbox 定位渲染一页区域，返回成功落下的 shape 数（0=该页无可用区域）。"""
    rendered = 0
    for region in page.regions:
        box = region_box_emu(canvas, page.image_size, region.bbox)
        if box is None:  # bbox 非法 / 零面积 → 跳过该区域
            continue
        if region.image_ref:
            added = _add_positioned_image(slide, region.image_ref, doc_dir, box)
        elif region.label == "table":
            added = _add_positioned_table(
                slide, region.content, box, region.fg_color,
            )
        else:
            added = _add_positioned_text(
                slide, region.content, region.label, box,
                region.fg_color, region.bg_color,
            )
        if added:
            rendered += 1
    return rendered


def _new_presentation(width: int, height: int, markdown: str) -> tuple[Any, str]:
    """未完成的遮盖稿增加说明页，原有每页正文和定位索引一一对应。"""
    from pptx import Presentation  # noqa: PLC0415
    from pptx.util import Emu  # noqa: PLC0415

    prs = Presentation()
    prs.slide_width = Emu(width)
    prs.slide_height = Emu(height)
    notice_end = entity_check_notice_end(markdown)
    if notice_end is not None:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        _add_text_block(
            slide, [INCOMPLETE_ENTITY_NOTICE], _TITLE_TOP, width - 2 * _MARGIN,
        )
        markdown = markdown[notice_end:].lstrip("\r\n")
    return prs, markdown


def _build_block_flow(markdown: str, doc_dir: Path) -> Any:
    """按实际分页竖排，保留未完成检查的交付说明。"""
    prs, markdown = _new_presentation(_SLIDE_W, _SLIDE_H, markdown)
    blank = prs.slide_layouts[6]  # 默认模板的 Blank 版式
    env: dict[str, object] = {}
    pages = _split_pages(markdown, env)
    for page in pages:
        slide = prs.slides.add_slide(blank)
        title, blocks = _parse_page(page, env)
        _render_slide(slide, title, blocks, doc_dir)
    if not pages:  # 空文档兜底：至少一张空 slide
        prs.slides.add_slide(blank)
    return prs


def _build_positioned(markdown: str, doc_dir: Path, layout: PptLayout) -> Any:
    """版面定位渲染：画布按 sidecar 尺寸，逐页按 bbox 摆区域；某页无可用区域 →
    该页退竖排（按 document.md 对应页），返回 Presentation。任一异常向上抛，由
    调用方退整篇竖排。"""
    cw, ch = layout.slide_size_emu
    prs, markdown = _new_presentation(cw, ch, markdown)
    blank = prs.slide_layouts[6]
    env: dict[str, object] = {}
    block_pages = _split_pages(markdown, env)  # 供空页回退
    for i, page in enumerate(layout.pages):
        slide = prs.slides.add_slide(blank)
        rendered = _render_positioned_page(
            slide, page, layout.slide_size_emu, doc_dir,
        )
        if rendered == 0 and i < len(block_pages):  # 该页无可用区域 → 退竖排
            title, blocks = _parse_page(block_pages[i], env)
            _render_slide(slide, title, blocks, doc_dir)
    if not layout.pages:
        prs.slides.add_slide(blank)
    return prs


def _build_presentation(
    markdown: str, doc_dir: Path, layout: PptLayout | None,
) -> Any:
    """选渲染路径：sidecar 合法 → 定位（失败退竖排）；缺/非法 → 竖排块流。"""
    if layout is not None:
        try:
            return _build_positioned(markdown, doc_dir, layout)
        except Exception as exc:  # noqa: BLE001 — 任一定位异常退整篇竖排
            logger.warning("PPT 版面定位渲染失败，退回竖排（%s）",
                           stable_failure_summary("PPTX_LAYOUT_FALLBACK", exc))
    return _build_block_flow(markdown, doc_dir)


class PptxExporter:
    """``document.md`` → pptx（python-pptx，逐页一 slide，块级竖排）。"""

    suffix = "pptx"
    tool = "python-pptx"

    def ensure_available(self) -> None:
        """python-pptx 不可导入 → fail-closed。"""
        try:
            import pptx  # noqa: F401, PLC0415 — 惰性导入仅做可用性探测
        except ImportError as exc:
            raise ExportToolUnavailable(self.tool) from exc

    def export(
        self,
        doc_md: Path,
        assets_dir: Path,  # noqa: ARG002 — 图片走 document.md 相对引用解析
        out_path: Path,
    ) -> None:
        """sidecar 在 → 按 bbox 定位渲染（失败退竖排）；缺 → 竖排块流 → 保存 pptx。"""
        try:
            import pptx  # noqa: F401, PLC0415 — 惰性导入仅做可用性探测
        except ImportError as exc:
            raise ExportToolUnavailable(self.tool) from exc

        markdown = doc_md.read_text(encoding="utf-8")
        doc_dir = doc_md.parent
        out_path.parent.mkdir(parents=True, exist_ok=True)
        layout = load_ppt_layout(doc_dir)  # 缺/损坏 → None → 退竖排块流
        try:
            prs = _build_presentation(markdown, doc_dir, layout)
            prs.save(str(out_path))
        except Exception as exc:  # noqa: BLE001 — python-pptx 异常统一 fail-closed
            reason = stable_failure_summary("PPTX_EXPORT_FAILED", exc)
            raise ExportFailed(self.tool, self.suffix, reason) from None
