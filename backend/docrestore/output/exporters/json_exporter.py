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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from docrestore.output.block_geo_match import match_block
from docrestore.output.code_renderer import CODE_MODE_MARKER_FILENAME
from docrestore.output.doc_meta_sidecar import (
    DocMeta,
    WarningEntry,
    load_doc_meta,
    with_entity_check_notice,
)
from docrestore.output.doc_meta_sidecar import to_dict as _doc_meta_to_dict
from docrestore.output.layout_sidecar import DOC_LAYOUT_FILENAME
from docrestore.output.layout_sidecar import from_dict as parse_doc_layout
from docrestore.output.layout_sidecar import to_dict as doc_layout_dict
from docrestore.output.ppt_layout import PPT_LAYOUT_FILENAME
from docrestore.output.ppt_layout import from_dict as parse_ppt_layout
from docrestore.output.ppt_layout import to_dict as ppt_layout_dict
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME, PageReferences, published_images,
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

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_HTML_IMAGE_RE = re.compile(
    r"<img\s[^>]*?src=[\"']([^\"']+)[\"'][^>]*?>", re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^```([^`]*)\s*$")
_TABLE_START_RE = re.compile(r"<table\b", re.IGNORECASE)
_TABLE_END_RE = re.compile(r"</table>", re.IGNORECASE)
#: 页锚点标记（镜像 ``pipeline._PAGE_MARKER_RE``）
_PAGE_MARKER_RE = re.compile(r"<!--\s*page:\s*(.+?)\s*-->")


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


def _image_refs(text: str) -> list[ImageRef]:
    """提取 markdown ``![](...)`` 与 HTML ``<img src>`` 两类图片引用（保序）。"""
    refs: list[ImageRef] = [
        ImageRef(alt=m.group(1), path=m.group(2)) for m in _MD_IMAGE_RE.finditer(text)
    ]
    refs.extend(
        ImageRef(alt="", path=m.group(1)) for m in _HTML_IMAGE_RE.finditer(text)
    )
    return refs


def _strip_images(text: str) -> str:
    """去掉 markdown / HTML 图片标记，留下纯正文（判定 image-only 块 + 匹配去噪）。"""
    return _HTML_IMAGE_RE.sub("", _MD_IMAGE_RE.sub("", text))


def _make_paragraph(text: str, page: str | None) -> _Block:
    """把累积正文构造为 paragraph 或 image 块（纯图片无正文 → image）。"""
    refs = _image_refs(text)
    prose = _strip_images(text).strip()
    if refs and not prose:
        return _Block(
            type="image",
            payload={"images": [ref.__dict__ for ref in refs]},
            match_text="",
            page=page,
        )
    payload: dict[str, object] = {"text": text}
    if refs:
        payload["images"] = [ref.__dict__ for ref in refs]
    return _Block(type="paragraph", payload=payload, match_text=prose, page=page)


def _strip_page_marker(
    line: str, current_page: str | None,
) -> tuple[str, str | None]:
    """剥除行内 ``<!-- page: -->`` 标记，返回 (纯正文, 更新后的当前页)。"""
    markers = _PAGE_MARKER_RE.findall(line)
    if not markers:
        return line, current_page
    return _PAGE_MARKER_RE.sub("", line), markers[-1].strip()  # 同行多标记取最后


def _heading_block(match: re.Match[str], page: str | None) -> _Block:
    """标题行 → heading 块。"""
    title = match.group(2)
    return _Block(
        type="heading",
        payload={"level": len(match.group(1)), "text": title},
        match_text=title,
        page=page,
    )


def _clean_inner_line(
    raw: str, page: str | None,
) -> tuple[str | None, str | None]:
    """剥除块内跨页锚点：返回 (待收行 | None 表示纯锚点行跳过, 更新后的页)。

    围栏 / 表格内的 ``<!-- page: -->`` 是跨页插入的锚点（非源码/表格内容），
    需逐行剥除并追踪当前页，避免锚点泄漏进 ``blocks[].text/html`` 且块后正文
    继承正确页（#5 审查 F4）。纯锚点行返回 None，避免向块内注入空行。
    """
    clean, new_page = _strip_page_marker(raw, page)
    if clean != raw and clean.strip() == "":
        return None, new_page
    return clean, new_page


def _consume_code_fence(
    lines: list[str], start: int, language: str, page: str | None,
) -> tuple[_Block, int, str | None]:
    """从 ``start`` 围栏起消费到闭合围栏，返回 (code 块, 下一行下标, 末尾页)。"""
    code_lines: list[str] = []
    cur = page
    i = start + 1
    while i < len(lines) and not lines[i].startswith("```"):
        clean, cur = _clean_inner_line(lines[i], cur)
        if clean is not None:
            code_lines.append(clean)
        i += 1
    code_text = "\n".join(code_lines)
    block = _Block(
        type="code",
        payload={"language": language, "text": code_text},
        match_text=code_text,
        page=page,  # 块归属起始页；cur 供块后正文续用
    )
    return block, i + 1, cur


def _consume_table(
    lines: list[str], start: int, first_line: str, page: str | None,
) -> tuple[_Block, int, str | None]:
    """从 ``<table>`` 起消费到 ``</table>``，返回 (块, 下一行下标, 末尾页)。"""
    first_clean, cur = _strip_page_marker(first_line, page)
    table_lines = [first_clean]
    if _TABLE_END_RE.search(first_clean):
        html = "\n".join(table_lines)
        block = _Block(
            type="html_table",
            payload={"html": html},
            match_text=_strip_images(html),
            page=page,
        )
        return block, start + 1, cur
    i = start + 1
    while i < len(lines) and not _TABLE_END_RE.search(lines[i]):
        clean, cur = _clean_inner_line(lines[i], cur)
        if clean is not None:
            table_lines.append(clean)
        i += 1
    if i < len(lines):
        clean, cur = _strip_page_marker(lines[i], cur)  # 收尾行含 </table>，保留
        table_lines.append(clean)
        i += 1
    html = "\n".join(table_lines)
    block = _Block(
        type="html_table",
        payload={"html": html},
        match_text=_strip_images(html),
        page=page,  # 块归属起始页；cur 供块后正文续用
    )
    return block, i, cur


def _parse_blocks(markdown: str) -> list[_Block]:
    """把 markdown 解析为块列表；``<!-- page: -->`` 锚点更新当前源页并从正文剥除。

    每块记录解析时的当前页（精确源页）。锚点可独占一行或内联，均先剥除再解析。
    """
    lines = markdown.splitlines()
    blocks: list[_Block] = []
    paragraph_lines: list[str] = []
    current_page: str | None = None

    def flush() -> None:
        text = "\n".join(pl.rstrip() for pl in paragraph_lines).strip()
        paragraph_lines.clear()
        if text:
            blocks.append(_make_paragraph(text, current_page))

    i = 0
    while i < len(lines):
        line, new_page = _strip_page_marker(lines[i], current_page)
        # 页切换前先按“旧页”冲刷挂起段落，避免上一页尾段被错记到新页
        # （#5 审查 F3：dedup 逐页 marker+body 无空行相接，标记行会串页）。
        if new_page != current_page:
            flush()
            current_page = new_page

        fence = _FENCE_RE.match(line)
        if fence is not None:
            flush()
            lang = fence.group(1).strip()
            block, i, current_page = _consume_code_fence(
                lines, i, lang, current_page,
            )
            blocks.append(block)
            continue

        heading = _HEADING_RE.match(line)
        if heading is not None:
            flush()
            blocks.append(_heading_block(heading, current_page))
            i += 1
            continue

        if _TABLE_START_RE.search(line):
            flush()
            block, i, current_page = _consume_table(lines, i, line, current_page)
            blocks.append(block)
            continue

        if line.strip() == "":
            flush()
            i += 1
            continue

        paragraph_lines.append(line)
        i += 1

    flush()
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
    incomplete: bool = False,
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

    meta = load_doc_meta(doc_dir) or DocMeta()
    if any(w.code == "pii_entity_check_incomplete" for w in meta.warnings):
        incomplete = True
    elif incomplete:
        meta.warnings.append(WarningEntry("pii_entity_check_incomplete"))
    markdown = with_entity_check_notice(
        doc_md.read_text(encoding="utf-8"), incomplete=incomplete,
    )
    # 块解析优先用带页锚点的预览版（定精确源页），缺失退剥除版 document.md
    anchored = doc_dir / ANCHORED_DOCUMENT_FILENAME
    block_source = (
        anchored.read_text(encoding="utf-8") if anchored.is_file() else markdown
    )
    block_source = with_entity_check_notice(block_source, incomplete=incomplete)
    published = published_images(doc_dir, doc_dir)
    references = PageReferences(private=published is not None)
    if references.private:
        block_source = _PAGE_MARKER_RE.sub(
            lambda m: f"<!-- page: {references.page_key(m[1].strip())} -->",
            block_source,
        )
    blocks = _parse_blocks(block_source)
    include_geometry = detail == "full"
    geo, layout = _load_geometry(
        doc_dir, mode, references, include_layout=include_geometry,
    )
    block_dicts = [
        _block_to_dict(b, i, geo, include_geometry=include_geometry)
        for i, b in enumerate(blocks)
    ]

    refs = _image_refs(markdown)
    assets, referenced = _asset_records(doc_dir, refs, published)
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
