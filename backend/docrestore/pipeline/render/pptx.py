# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""PPTX 输入直解析：``.pptx`` → ``document.md`` + ``images/``（#6）。

PPTX 是结构化输入，不需要先栅格化再 OCR。这里用项目已有运行时依赖
``python-pptx`` 直接抽取 slide 顺序、文本、表格、图片和 chart 元数据，写出与
普通文档结果同构的 ``document.md``。复杂 SmartArt / 动画 / 嵌入对象不伪装成
高保真图片，最多以可读文本降级。设计见 ``docs/zh/pptx-input.md``。
"""

from __future__ import annotations

import hashlib
import html
import io
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any  # python-pptx 运行期对象无类型存根，边界处集中使用 Any。

from docrestore.output.doc_meta_sidecar import DOC_META_FILENAME
from docrestore.output.layout_sidecar import DOC_LAYOUT_FILENAME
from docrestore.output.original import bind_original
from docrestore.output.ppt_layout import PPT_LAYOUT_FILENAME
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME, PPTX_IMAGES_FILENAME,
    strip_page_markers, write_image_manifest,
)

logger = logging.getLogger(__name__)

_SAFE_STEM_RE = re.compile(r"_+")
_CHART_PREVIEW_LIMIT = 12


class PptxIngestUnavailable(RuntimeError):
    """PPTX 解析依赖不可用（缺 ``python-pptx``）。"""


@dataclass(frozen=True)
class PptxIngestResult:
    """单个 PPTX 解析结果。"""

    output_path: Path
    markdown: str
    title: str
    source_sha256: str
    slide_count: int


@dataclass(frozen=True)
class _ShapeItem:
    """带位置的 shape 包装，用于按近似阅读顺序排序。"""

    top: int
    left: int
    order: int
    shape: Any


def safe_pptx_stem(name: str) -> str:
    """把 PPTX 文件名净化成安全目录名 / 文件前缀。"""
    lower = name.lower()
    stem = Path(name).stem if lower.endswith(".pptx") else name
    cleaned = stem.replace("\x00", "")
    kept = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in cleaned)
    collapsed = _SAFE_STEM_RE.sub("_", kept).strip("_.")
    return collapsed or "pptx"


def _presentation_ctor() -> Any:
    """惰性导入 ``Presentation``，缺依赖时给可操作错误。"""
    try:
        from pptx import Presentation  # noqa: PLC0415
    except ImportError as exc:
        msg = "缺少 python-pptx，无法解析 PPTX 输入；请安装项目依赖 python-pptx>=1.0"
        raise PptxIngestUnavailable(msg) from exc
    return Presentation


def _shape_pos(shape: Any) -> tuple[int, int]:
    """读取 shape 的 top/left；缺失时返回 0，保持解析不中断。"""
    try:
        top = int(getattr(shape, "top", 0) or 0)
        left = int(getattr(shape, "left", 0) or 0)
    except (TypeError, ValueError):
        return 0, 0
    return top, left


def _iter_shapes(shapes: Any) -> list[Any]:
    """展开一层 shapes；group shape 递归展开子 shape。"""
    out: list[Any] = []
    for shape in shapes:
        child_shapes = getattr(shape, "shapes", None)
        if child_shapes is not None:
            out.extend(_iter_shapes(child_shapes))
        else:
            out.append(shape)
    return out


def _ordered_shapes(slide: Any) -> list[Any]:
    """按 top/left/order 给 slide 内 shape 排近似阅读顺序。"""
    items: list[_ShapeItem] = []
    for order, shape in enumerate(_iter_shapes(slide.shapes)):
        top, left = _shape_pos(shape)
        items.append(_ShapeItem(top=top, left=left, order=order, shape=shape))
    return [
        item.shape
        for item in sorted(items, key=lambda x: (x.top, x.left, x.order))
    ]


def _paragraph_text(paragraph: Any) -> str:
    """读取 paragraph 文本，优先保留 run 拼接结果。"""
    runs = getattr(paragraph, "runs", [])
    text = "".join(str(getattr(run, "text", "")) for run in runs)
    if not text:
        text = str(getattr(paragraph, "text", ""))
    return text.strip()


def _text_lines(shape: Any) -> list[str]:
    """文本框 → Markdown 文本行；按段落 level 近似保留项目符号层级。"""
    if not bool(getattr(shape, "has_text_frame", False)):
        return []
    frame = shape.text_frame
    lines: list[str] = []
    for para in frame.paragraphs:
        text = _paragraph_text(para)
        if not text:
            continue
        level = int(getattr(para, "level", 0) or 0)
        if level > 0:
            lines.append(f"{'  ' * (level - 1)}- {text}")
        else:
            lines.append(text)
    return lines


def _is_title_shape(shape: Any) -> bool:
    """判断是否标题占位符。"""
    if not bool(getattr(shape, "is_placeholder", False)):
        return False
    try:
        from pptx.enum.shapes import PP_PLACEHOLDER  # noqa: PLC0415

        ptype = shape.placeholder_format.type
        return ptype in {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}
    except (AttributeError, ValueError, ImportError):
        return False


def _slide_title(slide: Any, slide_index: int) -> str:
    """优先取 title placeholder，否则取首个非空文本行，最后退 Slide N。"""
    fallback: str | None = None
    for shape in _ordered_shapes(slide):
        lines = _text_lines(shape)
        if not lines:
            continue
        if fallback is None:
            fallback = lines[0]
        if _is_title_shape(shape):
            return lines[0]
    return fallback or f"Slide {slide_index}"


def _table_html(shape: Any) -> str | None:
    """PPTX table shape → HTML table。"""
    if not bool(getattr(shape, "has_table", False)):
        return None
    rows: list[str] = []
    for row in shape.table.rows:
        cells = []
        for cell in row.cells:
            text = html.escape(str(getattr(cell, "text", "")).strip()).replace(
                "\n", "<br>",
            )
            cells.append(f"<td>{text}</td>")
        rows.append(f"<tr>{''.join(cells)}</tr>")
    if not rows:
        return None
    return "<table>\n" + "\n".join(rows) + "\n</table>"


def _write_picture(
    shape: Any,
    images_dir: Path,
    *,
    safe_stem: str,
    slide_index: int,
    image_index: int,
) -> str | None:
    """抽取 picture shape 到 images/，返回 Markdown 相对路径。"""
    try:
        image = shape.image
        ext = str(getattr(image, "ext", "png") or "png").lower()
        if not ext.isalnum():
            ext = "bin"
        name = f"{safe_stem}_slide_{slide_index:04d}_image_{image_index:02d}.{ext}"
        images_dir.mkdir(parents=True, exist_ok=True)
        (images_dir / name).write_bytes(bytes(image.blob))
        return f"images/{name}"
    except (AttributeError, OSError, ValueError) as exc:
        logger.warning("PPTX 图片抽取失败，跳过: %s", exc)
        return None


def _chart_title(chart: Any) -> str:
    """尽量读取 chart 标题。"""
    try:
        if bool(getattr(chart, "has_title", False)):
            return str(chart.chart_title.text_frame.text).strip()
    except (AttributeError, ValueError):
        return ""
    return ""


def _chart_categories(chart: Any) -> list[str]:
    """尽量读取 chart category labels。"""
    try:
        plots = list(chart.plots)
        if not plots:
            return []
        categories = getattr(plots[0], "categories", None)
        if categories is None:
            return []
        return [str(getattr(cat, "label", cat)) for cat in categories]
    except (AttributeError, TypeError, ValueError):
        return []


def _chart_markdown(shape: Any) -> str | None:
    """chart shape → Markdown 摘要。"""
    if not bool(getattr(shape, "has_chart", False)):
        return None
    chart = shape.chart
    title = _chart_title(chart) or "图表"
    lines = [f"## 图表：{title}"]
    categories = _chart_categories(chart)
    try:
        chart_series = list(chart.series)
    except (AttributeError, TypeError, ValueError):
        chart_series = []
    for series in chart_series:
        name = str(getattr(series, "name", "系列") or "系列")
        try:
            values = list(series.values)
        except (AttributeError, TypeError, ValueError):
            values = []
        pairs: list[str] = []
        for idx, value in enumerate(values[:_CHART_PREVIEW_LIMIT]):
            label = categories[idx] if idx < len(categories) else str(idx + 1)
            pairs.append(f"{label}={value}")
        suffix = "..." if len(values) > _CHART_PREVIEW_LIMIT else ""
        body = ", ".join(pairs) + suffix if pairs else "（无可解析数据）"
        lines.append(f"- {name}: {body}")
    if len(lines) == 1:
        lines.append("- （图表数据无法解析）")
    return "\n".join(lines)


def _is_picture_shape(shape: Any) -> bool:
    """判断 shape 是否图片。"""
    try:
        from pptx.enum.shapes import MSO_SHAPE_TYPE  # noqa: PLC0415

        return bool(shape.shape_type == MSO_SHAPE_TYPE.PICTURE)
    except (AttributeError, ImportError):
        return hasattr(shape, "image")


def _slide_markdown(
    slide: Any,
    *,
    slide_index: int,
    safe_stem: str,
    images_dir: Path,
    published: set[str],
) -> tuple[str, str]:
    """单 slide → (标题, Markdown 正文)。"""
    title = _slide_title(slide, slide_index)
    parts: list[str] = [f"# {title}"]
    image_index = 1
    title_consumed = False
    for shape in _ordered_shapes(slide):
        table = _table_html(shape)
        if table is not None:
            parts.append(table)
            continue
        chart = _chart_markdown(shape)
        if chart is not None:
            parts.append(chart)
            continue
        if _is_picture_shape(shape):
            rel = _write_picture(
                shape,
                images_dir,
                safe_stem=safe_stem,
                slide_index=slide_index,
                image_index=image_index,
            )
            image_index += 1
            if rel is not None:
                published.add(rel)
                parts.append(f"![slide {slide_index} image {image_index - 1}]({rel})")
            continue
        lines = _text_lines(shape)
        if not lines:
            continue
        if not title_consumed and lines[0] == title:
            title_consumed = True
            lines = lines[1:]
        if lines:
            parts.append("\n".join(lines))
    return title, "\n\n".join(part for part in parts if part.strip())


def pptx_to_markdown(
    pptx_path: Path,
    out_dir: Path,
    *,
    safe_stem: str | None = None,
) -> PptxIngestResult:
    """解析单个 PPTX 并写出 ``document.md`` + ``.document.anchored.md``。"""
    Presentation = _presentation_ctor()
    stem = safe_stem or safe_pptx_stem(pptx_path.name)
    out_dir.mkdir(parents=True, exist_ok=True)
    images_dir = out_dir / "images"

    with io.BytesIO(pptx_path.read_bytes()) as stream:
        original = hashlib.sha256(stream.getbuffer()).hexdigest()
        prs = Presentation(stream)
    pages: list[str] = []
    published: set[str] = set()
    first_title = stem
    for idx, slide in enumerate(prs.slides, start=1):
        title, body = _slide_markdown(
            slide,
            slide_index=idx,
            safe_stem=stem,
            images_dir=images_dir,
            published=published,
        )
        if idx == 1:
            first_title = title
        # marker 引用渲染出的幻灯片 PNG 文件名（见 render.pptx_slides / docs §8.2），
        # 与 image/PDF 文档「marker=源图文件名」约定一致，左侧渲染图与右侧正文按页对齐。
        marker = f"<!-- page: {stem}_slide_{idx:04d}.png -->"
        pages.append(f"{marker}\n{body}".strip())
    if not pages:
        pages.append(
            f"<!-- page: {stem}_slide_0001.png -->\n# {first_title}"
            f"\n\n（PPTX 没有幻灯片）",
        )

    anchored = "\n\n---\n\n".join(pages).strip() + "\n"
    registered = {f"{stem}_slide_{idx:04d}.png" for idx in range(1, len(pages) + 1)}
    markdown = strip_page_markers(anchored, registered)
    # 直解析不经过 OCR 发布流程，不能继承复用目录中上一版的告警和坐标。
    for name in (DOC_META_FILENAME, ".quality_report.json",
                 DOC_LAYOUT_FILENAME, PPT_LAYOUT_FILENAME):
        (out_dir / name).unlink(missing_ok=True)
    write_image_manifest(out_dir / PPTX_IMAGES_FILENAME, published)
    doc_path = out_dir / "document.md"
    doc_path.write_text(markdown, encoding="utf-8")
    (out_dir / ANCHORED_DOCUMENT_FILENAME).write_text(anchored, encoding="utf-8")
    bind_original(out_dir, "pptx", original)
    return PptxIngestResult(
        output_path=doc_path,
        markdown=anchored,
        title=first_title,
        source_sha256=original,
        slide_count=len(prs.slides),
    )
