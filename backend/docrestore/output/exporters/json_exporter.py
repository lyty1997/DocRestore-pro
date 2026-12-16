# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""机器可读 JSON 结构化导出器（#5，设计 json-export.md）。

把三层重组为一份超集 JSON：最终 ``document.md`` 的内容质量 + 版面 sidecar 的几何
（bbox/页）+ ``.doc_meta.json`` 的语义（gaps/脱敏/warnings）。块级"内容 ⊕ 几何"
对齐移植高亮的 ``matchBlock``：页锚点定精确源页 → 页内候选模糊匹配求 bbox，如实
带匹配置信度（不命中 → ``geometry`` 仅留精确页或为 None，绝不塞假 bbox）。

覆盖文档模式（doc）与 PPT 模式（ppt）；代码模式不产 JSON（交付源码文件），命中
抛 :class:`JsonExportNotAvailable`。``detail="content"`` 省 ``layout`` + 块级
``geometry``，给 DB/Agent 轻量体。导出只读最终产物，不进 OCR/LLM pipeline。
"""

from __future__ import annotations

import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterator
from dataclasses import dataclass, replace
from heapq import merge
from operator import itemgetter
from pathlib import Path
from typing import Literal

from docrestore.output.block_geo_match import match_block
from docrestore.output.code_renderer import CODE_MODE_MARKER_FILENAME
from docrestore.output.doc_meta_sidecar import (
    DocMeta,
    WarningEntry,
    has_entity_check_notice,
    load_doc_meta,
    with_entity_check_notice,
)
from docrestore.output.doc_meta_sidecar import to_dict as _doc_meta_to_dict
from docrestore.output.layout_sidecar import DOC_LAYOUT_FILENAME
from docrestore.output.layout_sidecar import from_dict as parse_doc_layout
from docrestore.output.layout_sidecar import to_dict as doc_layout_dict
from docrestore.output.markdown_refs import (
    html_example_rows, markdown_blocks, page_marker_names, placed_images,
    registered_page_names, rendered_tables,
)
from docrestore.output.ppt_layout import PPT_LAYOUT_FILENAME
from docrestore.output.ppt_layout import from_dict as parse_ppt_layout
from docrestore.output.ppt_layout import to_dict as ppt_layout_dict
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME, PUBLISHED_IMAGES_FILENAME, PageReferences,
    aligned_page_starts, published_images, split_page_markers,
)
from docrestore.output.sidecar_common import load_json_sidecar

#: 对外 JSON schema 版本
SCHEMA_VERSION = 1
#: 顶层格式标识
_FORMAT = "docrestore.document"

#: 代码模式产物标识（存在任一即判 code，JSON 不适用）
_CODE_MARKERS: tuple[str, ...] = (
    "files-index.json", ".code_layout.json", CODE_MODE_MARKER_FILENAME,
)

#: 输出粒度：full=超集；content=省 layout + 块级 geometry（轻量体）
Detail = Literal["full", "content"]

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
# CRLF 不可回溯成两个换行，否则段内的一次硬换行就会拆段。
_EMPTY_LINE = re.compile(r"(?:\r\n?+|\n)(?:[ \t]*(?:\r\n?+|\n))+")


class JsonExportNotAvailable(Exception):
    """该 doc_dir 不产出结构化 JSON（代码模式 / 无 ``document.md``）。"""


@dataclass(frozen=True)
class ImageRef:
    """Markdown / HTML 图片引用。"""

    alt: str
    path: str


@dataclass
class _Block:
    """解析出的内容块：类型 + 载荷 + 匹配用正文 + 精确源页（页锚点，可能 None）。"""

    type: str  # heading|paragraph|code|html_table|image
    payload: dict[str, object]  # 类型专有字段（text/level/language/images 等）
    match_text: str  # 供几何模糊匹配的正文（image 块为空）
    page: str | None  # 页锚点解析出的精确源图文件名


class _Images:
    """按全篇解析出的原文区间分派插图，不能在分块后重新解释语法。"""

    def __init__(self, text: str) -> None:
        self.refs: list[ImageRef] = []
        self.text = text
        self.starts: list[int] = []
        self.items: list[tuple[int, int, ImageRef]] = []
        for _, start, end, path, alt in placed_images(text):
            ref = ImageRef(alt, path)
            self.refs.append(ref)
            if start is not None and end is not None and end > start:
                self.starts.append(start)
                self.items.append((start, end, ref))

    def attach(self, block: _Block, first: int, stop: int) -> None:
        low = bisect_left(self.starts, first)
        high = bisect_left(self.starts, stop)
        if low == high or block.type == "code":
            return
        parts = []
        cursor = first
        images = []
        for start, end, ref in self.items[low:high]:
            images.append(ref.__dict__)
            parts.append(self.text[cursor:start])
            cursor = end
        parts.append(self.text[cursor:stop])
        block.payload["images"] = images
        prose = "".join(parts).strip()
        if block.type == "heading":
            heading = _HEADING_RE.match(prose)
            prose = heading[2] if heading else ""
        elif block.type == "paragraph" and not prose:
            block.type = "image"
            del block.payload["text"]
        block.match_text = prose


def _special_blocks(markdown: str) -> Iterator[tuple[int, int, _Block]]:
    """使用解析器的完整块边界，保留围栏内的短闭合符、字面页标和空行。"""
    kinds = {"fence", "code_block", "heading_open", "math_flow"}
    examples = html_example_rows(markdown)
    for start, end, token in markdown_blocks(markdown, kinds):
        if token.map and token.map[0] in examples:
            continue
        if token.type == "math_flow":
            text = markdown[start:end].rstrip("\r\n")
            yield start, end, _Block("paragraph", {"text": text}, text.strip(), None)
            continue
        if token.type == "heading_open":
            heading = _HEADING_RE.match(markdown[start:end].strip())
            if heading:
                title = heading[2]
                payload = {"level": len(heading[1]), "text": title}
                yield start, end, _Block("heading", payload, title, None)
            continue
        code = token.content.removesuffix("\n")
        yield start, end, _Block(
            "code", {"language": token.info.strip(), "text": code}, code, None,
        )


def _parse_blocks(
    markdown: str, images: _Images | None = None,
    *, starts: list[tuple[int, str]] | None = None,
) -> list[_Block]:
    """成稿上按字符位置分块。跨页大块归起始页，块后使用最新的页标。"""
    if starts is None:
        # 直接解析内部带标记的材料时，调用方已登记全部独立页标。
        markdown, starts = split_page_markers(markdown, page_marker_names(markdown))
    index = images or _Images(markdown)
    positions = [pos for pos, _ in starts]
    names = [name for _, name in starts]
    blocks: list[_Block] = []

    def page_at(pos: int) -> str | None:
        page = bisect_right(positions, pos) - 1
        return names[page] if page >= 0 else None

    def paragraph(first: int, stop: int) -> None:
        text = markdown[first:stop].strip("\r\n")
        if text.strip():
            block = _Block("paragraph", {"text": text}, text.strip(), page_at(first))
            index.attach(block, first, stop)
            blocks.append(block)

    def paragraphs(first: int, stop: int) -> None:
        # 页间不一定留空行，页面变化仍须切开；不改写段内行末两个空格。
        ends = positions[bisect_right(positions, first):bisect_right(positions, stop)]
        for end in [*ends, stop]:
            for gap in _EMPTY_LINE.finditer(markdown, first, end):
                paragraph(first, gap.start())
                first = gap.end()
            paragraph(first, end)
            first = end

    tables = (
        (m.start(), m.end(), _Block("html_table", {"html": m[0]}, m[0], None))
        for m in rendered_tables(markdown)
    )
    cursor = 0
    ranges = merge(_special_blocks(markdown), tables, key=itemgetter(0))
    for start, end, block in ranges:
        if start < cursor:
            continue
        paragraphs(cursor, start)
        block.page = page_at(start)
        index.attach(block, start, end)
        blocks.append(block)
        cursor = end
    paragraphs(cursor, len(markdown))
    return blocks


def _title_from_blocks(blocks: list[_Block], fallback: str) -> str:
    """优先取首个 H1/H2 文本作为标题，否则回退。"""
    for block in blocks:
        if block.type == "heading" and block.payload.get("level") in {1, 2}:
            text = block.payload.get("text")
            if isinstance(text, str) and text.strip():
                return text.strip()
    return fallback


# ── 资源（图片）记录 ────────────────────────────────────────


def _safe_size(path: Path) -> int | None:
    """读取文件大小，失败返回 None。"""
    try:
        return path.stat().st_size
    except OSError:
        return None


def _safe_relative_asset(doc_dir: Path, rel_path: str) -> Path | None:
    """把引用解析到 doc_dir 内；越界或绝对路径返回 None（路径穿越守卫）。"""
    candidate = Path(rel_path)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    try:
        root = doc_dir.resolve(strict=False)
        target = (doc_dir / candidate).resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return None
    if not target.is_relative_to(root):
        return None
    return target


def _asset_records(
    doc_dir: Path, refs: list[ImageRef], published: frozenset[str] | None,
) -> tuple[list[dict[str, object]], set[str]]:
    """按引用生成 asset 记录（去重），返回记录列表 + 已引用路径集合。"""
    records: list[dict[str, object]] = []
    seen: set[str] = set()
    for ref in refs:
        if published is not None and ref.path not in published:
            continue
        if ref.path in seen:
            continue
        seen.add(ref.path)
        target = _safe_relative_asset(doc_dir, ref.path)
        exists = target is not None and target.is_file()
        record: dict[str, object] = {
            "path": ref.path, "alt": ref.alt, "exists": exists,
        }
        if target is not None:
            record["size_bytes"] = _safe_size(target)
        records.append(record)
    return records, seen


def _unreferenced_assets(
    doc_dir: Path, assets_dir: Path, referenced: set[str],
    published: frozenset[str] | None,
) -> list[dict[str, object]]:
    """列出 images/ 中存在但未被 markdown 引用的文件。"""
    if not assets_dir.is_dir():
        return []
    records: list[dict[str, object]] = []
    paths = (sorted(assets_dir.rglob("*")) if published is None else
             [doc_dir / name for name in sorted(published - referenced)])
    for path in paths:
        if not path.is_file():
            continue
        rel = path.relative_to(doc_dir).as_posix()
        if (rel in referenced or path.is_symlink()
                or _safe_relative_asset(doc_dir, rel) is None):
            continue
        records.append({"path": rel, "size_bytes": _safe_size(path)})
    return records


# ── 几何层：加载 + 归一化 + 块级 join ─────────────────────────


@dataclass(frozen=True)
class _GeoBlock:
    """归一化几何块（doc/ppt 共用）：bbox + label + 匹配文字 + 图片引用。"""

    bbox: tuple[int, int, int, int]
    label: str
    text: str
    image_ref: str


@dataclass(frozen=True)
class _PageGeo:
    """单页几何：坐标空间尺寸 + 块列表。"""

    image_size: tuple[int, int]
    blocks: list[_GeoBlock]


def _detect_mode(doc_dir: Path) -> Literal["doc", "ppt", "code"]:
    """从磁盘产物判别模式：code 标识优先，其次 ppt sidecar，否则 doc。"""
    for marker in _CODE_MARKERS:
        if (doc_dir / marker).is_file():
            return "code"
    if (doc_dir / PPT_LAYOUT_FILENAME).is_file():
        return "ppt"
    return "doc"


def _load_geometry(
    doc_dir: Path, mode: Literal["doc", "ppt"], references: PageReferences,
    *, include_layout: bool,
) -> tuple[dict[str, _PageGeo], object | None]:
    """从同一份版面生成块匹配索引与导出视图，两者共用页键。"""
    filename = PPT_LAYOUT_FILENAME if mode == "ppt" else DOC_LAYOUT_FILENAME
    raw = load_json_sidecar(doc_dir / filename)
    layout = None if references.private else raw
    geo: dict[str, _PageGeo] = {}
    if mode == "ppt":
        ppt = parse_ppt_layout(raw)
        if ppt is not None:
            ppt = replace(ppt, pages=[
                replace(p, filename=references.page_key(p.filename)) for p in ppt.pages
            ])
            for ppt_page in ppt.pages:
                geo[ppt_page.filename] = _PageGeo(
                    image_size=ppt_page.image_size,
                    blocks=[
                        _GeoBlock(r.bbox, r.label, r.content, r.image_ref)
                        for r in ppt_page.regions
                    ],
                )
            if include_layout and references.private:
                layout = ppt_layout_dict(ppt)
        return geo, layout
    doc = parse_doc_layout(raw)
    if doc is not None:
        doc = replace(doc, pages=[
            replace(p, filename=references.page_key(p.filename)) for p in doc.pages
        ])
        for doc_page in doc.pages:
            geo[doc_page.filename] = _PageGeo(
                image_size=doc_page.image_size,
                blocks=[
                    _GeoBlock(b.bbox, b.label, b.text, b.image_ref)
                    for b in doc_page.blocks
                ],
            )
        if include_layout and references.private:
            layout = doc_layout_dict(doc)
    return geo, layout


def _geometry_dict(
    page: str | None,
    image_size: tuple[int, int] | None,
    bbox: tuple[int, int, int, int] | None,
    label: str | None,
    method: str,
    score: float,
) -> dict[str, object]:
    """组装块 geometry：bbox/label/image_size 可为 None，match 始终带方法 + 分数。"""
    return {
        "page": page,
        "image_size": list(image_size) if image_size is not None else None,
        "bbox": list(bbox) if bbox is not None else None,
        "label": label,
        "match": {"method": method, "score": round(score, 4)},
    }


def _block_image_ref(block: _Block) -> str | None:
    """image 块的首个图片相对引用（供 image_ref 精确匹配几何图片块）。"""
    images = block.payload.get("images")
    if isinstance(images, list) and images:
        first = images[0]
        if isinstance(first, dict):
            path = first.get("path")
            if isinstance(path, str):
                return path
    return None


def _scoped_pages(
    page: str | None, geo: dict[str, _PageGeo],
) -> dict[str, _PageGeo]:
    """候选页收窄：精确页优先；页未知 → 全量；页已知但无几何 → 空（仅页级可给）。"""
    if page is not None and page in geo:
        return {page: geo[page]}
    if page is None:
        return geo  # 页未知：全量候选（跨页误配风险，靠 score 透出）
    return {}


def _match_image_geo(
    block: _Block, scoped: dict[str, _PageGeo],
) -> dict[str, object] | None:
    """image 块按 image_ref 精确匹配几何图片块（method=image_ref, score=1.0）。"""
    ref = _block_image_ref(block)
    if not ref:
        return None
    for pg, pgeo in scoped.items():
        for gb in pgeo.blocks:
            if gb.image_ref and gb.image_ref == ref:
                return _geometry_dict(
                    pg, pgeo.image_size, gb.bbox, gb.label, "image_ref", 1.0,
                )
    return None


def _match_text_geo(
    block: _Block, scoped: dict[str, _PageGeo],
) -> dict[str, object] | None:
    """文字块与候选几何块 raw 文字模糊匹配（method=text_fuzzy，带 score）。"""
    if not block.match_text.strip():
        return None
    candidates = [
        (gb.text, (pg, pgeo.image_size, gb))
        for pg, pgeo in scoped.items()
        for gb in pgeo.blocks
    ]
    hit = match_block(candidates, block.match_text)
    if hit is None:
        return None
    (pg, image_size, gb), score = hit
    return _geometry_dict(pg, image_size, gb.bbox, gb.label, "text_fuzzy", score)


def _match_geometry(
    block: _Block, geo: dict[str, _PageGeo],
) -> dict[str, object] | None:
    """求块几何：页锚点收窄候选 → image_ref 精确 / 文字模糊 → 兜底页级 / None。"""
    scoped = _scoped_pages(block.page, geo)
    matched = (
        _match_image_geo(block, scoped)
        if block.type == "image"
        else _match_text_geo(block, scoped)
    )
    if matched is not None:
        return matched
    # 兜底：页已知但未命中 bbox → 仅给精确页（page_only）；页未知 → None
    page = block.page
    if page is not None:
        size = geo[page].image_size if page in geo else None
        return _geometry_dict(page, size, None, None, "page_only", 0.0)
    return None


def _pages_summary(geo: dict[str, _PageGeo]) -> list[dict[str, object]]:
    """页面列表：几何逐页 filename + image_size + 块数。"""
    return [
        {
            "filename": filename,
            "image_size": list(pgeo.image_size),
            "block_count": len(pgeo.blocks),
        }
        for filename, pgeo in geo.items()
    ]


def _block_to_dict(
    block: _Block, index: int, geo: dict[str, _PageGeo], *, include_geometry: bool,
) -> dict[str, object]:
    """块 → 输出 dict：index + type + 载荷（+ geometry，detail=full 时）。"""
    out: dict[str, object] = {"index": index, "type": block.type, **block.payload}
    if include_geometry:
        out["geometry"] = _match_geometry(block, geo)
    return out


# ── 顶层构建 + 导出器 ────────────────────────────────────────


def build_document_json(
    doc_md: Path, assets_dir: Path, *, detail: Detail = "full",
    incomplete: bool = False, page_keys: Collection[str] | None = None,
) -> dict[str, object]:
    """从最终产物构建机器可读 JSON payload（内容 ⊕ 几何 ⊕ 语义 三层重组）。

    代码模式 / 无 ``document.md`` → 抛 :class:`JsonExportNotAvailable`
    （API 端点映射 404、zip 组装跳过）。
    """
    doc_dir = doc_md.parent
    mode = _detect_mode(doc_dir)
    if mode == "code":
        raise JsonExportNotAvailable("代码模式不产出 JSON")
    if not doc_md.is_file():
        raise JsonExportNotAvailable("缺少 document.md")

    # 页标核验和资料库坐标都基于落盘原文，不经过文本模式的通用换行转换。
    body = doc_md.read_bytes().decode("utf-8")
    incomplete = incomplete or has_entity_check_notice(body)
    meta = load_doc_meta(doc_dir) or DocMeta()
    if any(w.code == "pii_entity_check_incomplete" for w in meta.warnings):
        incomplete = True
    elif incomplete:
        meta.warnings.append(WarningEntry("pii_entity_check_incomplete"))
    markdown = with_entity_check_notice(body, incomplete=incomplete)
    anchored = doc_dir / ANCHORED_DOCUMENT_FILENAME
    preview = anchored.read_bytes().decode("utf-8") if anchored.is_file() else ""
    registered = registered_page_names(preview, page_keys)
    starts = aligned_page_starts(body, preview, registered)
    published = published_images(doc_dir, doc_dir)
    references = PageReferences(private=(doc_dir / PUBLISHED_IMAGES_FILENAME).is_file())
    source = markdown
    if starts:
        shift = len(markdown) - len(body)  # 必要时首段添加的未完成提示。
        starts = [(pos + shift, name) for pos, name in starts]
    elif page_keys is None:
        source, starts = split_page_markers(markdown)
    elif names := registered_page_names(markdown, page_keys):
        # 编辑后预览与成稿相同。未登记或重复的同形注释仍属于正文。
        source, starts = split_page_markers(markdown, set(names))
    starts = [(pos, references.page_key(name)) for pos, name in starts]
    images = _Images(source)
    blocks = _parse_blocks(source, images, starts=starts)
    include_geometry = detail == "full"
    geo, layout = _load_geometry(
        doc_dir, mode, references, include_layout=include_geometry,
    )
    block_dicts = [
        _block_to_dict(b, i, geo, include_geometry=include_geometry)
        for i, b in enumerate(blocks)
    ]

    assets, referenced = _asset_records(doc_dir, images.refs, published)
    meta_dict = _doc_meta_to_dict(meta)

    result: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "format": _FORMAT,
        "mode": mode,
        "document": {
            "title": _title_from_blocks(blocks, doc_md.stem),
            "markdown": markdown,
            "blocks": block_dicts,
        },
        "pages": _pages_summary(geo),
        "assets": assets,
        "unreferenced_assets": _unreferenced_assets(
            doc_dir, assets_dir, referenced, published,
        ),
        "warnings": meta_dict.get("warnings", []),
        "gaps": meta_dict.get("gaps", []),
        "redaction_summary": meta_dict.get("redaction_summary", []),
    }
    if include_geometry and layout is not None:
        result["layout"] = layout
    return result


class JsonExporter:
    """``document.md`` → ``document.json``（无外部依赖；三层重组超集）。"""

    suffix = "json"
    tool = "docrestore-json"

    def ensure_available(self) -> None:
        """JSON 导出无外部依赖。"""

    def export(self, doc_md: Path, assets_dir: Path, out_path: Path) -> None:
        """生成机器可读结构化 JSON（导出 / zip 路径固定 ``detail=full``）。

        代码模式 doc_dir 由 :func:`build_document_json` 抛 JsonExportNotAvailable，
        zip 组装侧负责预先跳过（不调用本方法）。
        """
        payload = build_document_json(doc_md, assets_dir, detail="full")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
