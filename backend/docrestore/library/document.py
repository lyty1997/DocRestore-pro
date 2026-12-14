# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""消费真实 v1 文档和 PPT 导出，只保留能够证明归属的页候选及附件。"""

from __future__ import annotations

import io
import re
from pathlib import Path, PurePosixPath
from typing import Literal
from zipfile import BadZipFile, ZipFile

from PIL import Image
from pydantic import BaseModel, JsonValue, ValidationError

from docrestore.output.exporters.json_exporter import (
    JsonExportNotAvailable, build_document_json,
)
from docrestore.output.geometry_reference import (
    GeometryReference, geometry_reference_path, geometry_references_are_authoritative,
)
from docrestore.output.layout_sidecar import DOC_LAYOUT_FILENAME
from docrestore.output.markdown_refs import iter_page_markers, rendered_images
from docrestore.output.original import ORIGINAL_FILENAME, OriginalBinding
from docrestore.output.ppt_layout import PPT_LAYOUT_FILENAME
from docrestore.output.renderer import published_images, strip_page_markers
from docrestore.pipeline.render import safe_pdf_stem, safe_pptx_stem
from docrestore.pipeline.render.pdf import RenderManifest
from docrestore.source_formats import is_page_filename

from .contracts import LibraryError, digest
from .delivery import Delivery, Material, Notice, ReadingUnit
from .objects import MAX_OBJECT, Role


class _Body(BaseModel):
    markdown: str
    blocks: list[dict[str, JsonValue]]


class _Asset(BaseModel):
    path: str
    exists: bool


class _Export(BaseModel):
    schema_version: Literal[1]
    format: Literal["docrestore.document"]
    mode: Literal["doc", "ppt"]
    document: _Body
    warnings: list[Notice]
    assets: list[_Asset]
    pages: list[dict[str, JsonValue]]


def _image(data: bytes, name: str, role: Role, path: Path) -> Material:
    try:
        with Image.open(io.BytesIO(data)) as image:
            media_type = Image.MIME.get(image.format or "", "")
            if media_type not in {"image/jpeg", "image/png", "image/webp",
                                  "image/tiff", "image/bmp", "image/gif"}:
                raise LibraryError("ASSET_INVALID", 422)
            if image.width * image.height > MAX_OBJECT // 4:
                raise LibraryError("LIBRARY_FILE_TOO_LARGE", 413)
            image.verify()
        # verify 检查容器后须重新打开。JPEG 只有实际读取像素时才会报告截断。
        with Image.open(io.BytesIO(data)) as decoded:
            decoded.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise LibraryError("ASSET_INVALID", 422) from None
    return Material(name, media_type, role, path)


def _attachments(
    delivery: Delivery, unit: ReadingUnit, payload: _Export,
) -> None:
    advertised = {asset.path for asset in payload.assets if asset.exists}
    published = published_images(delivery.directory, delivery.directory)
    images = rendered_images(payload.document.markdown)
    paths = dict.fromkeys(path for _, path in images)
    for name in paths:
        relative = PurePosixPath(name)
        if (
            name not in advertised or ".." in relative.parts or "\\" in name
            or (published is not None and name not in published)
            or (delivery.private and published is None)
        ):
            unit.missing.append("ATTACHMENT_NOT_AVAILABLE")
            continue
        path = delivery.directory / relative
        data = delivery.files.read(path)
        if data is None:
            unit.missing.append("ATTACHMENT_NOT_AVAILABLE")
            continue
        unit.assets.append(_image(data, name, "attachment", path))


def _presentation(data: bytes) -> str:
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            if "ppt/presentation.xml" not in archive.namelist():
                raise LibraryError("ASSET_INVALID", 422)
    except BadZipFile:
        raise LibraryError("ASSET_INVALID", 422) from None
    return "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _binding(
    delivery: Delivery, body: bytes, anchored: bytes,
) -> OriginalBinding | None:
    """输入类型取决于本轮交付证明，原件移动或损坏不改变成稿格式。"""
    raw = delivery.files.optional(delivery.directory / ORIGINAL_FILENAME)
    if not raw:
        return None
    try:
        binding = OriginalBinding.model_validate_json(raw, strict=True)
        if binding.body != digest(body) or binding.anchored != digest(anchored):
            return None
        return binding
    except ValidationError:
        return None


def _bound_digest(
    delivery: Delivery, root: Path, stem: str, ppt: bool, binding: OriginalBinding,
) -> str | None:
    """PDF 还需核对可变的输入渲染记录。"""
    if binding.kind != ("pptx" if ppt else "pdf"):
        return None
    try:
        if not ppt:
            sentinel = root / delivery.result.doc_dir / ".render_done.json"
            marker = delivery.files.optional(sentinel)
            if not marker:
                return None
            render = RenderManifest.model_validate_json(marker, strict=True)
            if (render.pdf_sha256 != binding.original
                    or not binding.pages or binding.pages != render.pages
                    or len(binding.pages) != render.source_pages
                    or render.rendered != render.source_pages
                    or render.name_prefix != f"{stem}_"):
                return None
        return binding.original
    except ValidationError:
        return None


def _document_original(
    delivery: Delivery, root: Path, paths: list[Path], names: list[str],
    binding: OriginalBinding,
) -> Material | None:
    """只识别实际输入的 PDF/PPTX，分册去重与管线顺序一致。"""
    if not names or len({p.suffix.lower() for p in paths}) > 1:
        return None
    used: set[str] = set()
    for path in paths:
        ppt = path.suffix.lower() == ".pptx"
        base = (safe_pptx_stem if ppt else safe_pdf_stem)(path.name)
        stem, suffix = base, 2
        while stem in used:
            stem, suffix = f"{base}_{suffix}", suffix + 1
        used.add(stem)
        if delivery.result.doc_dir != ("" if len(paths) == 1 else stem):
            continue
        kind = "slide" if ppt else "page"
        pattern = re.compile(rf"{re.escape(stem)}_{kind}_\d+\.png")
        if not all(pattern.fullmatch(name) for name in names):
            return None
        expected = _bound_digest(delivery, root, stem, ppt, binding)
        data = delivery.files.original(path, root) if expected else None
        if not data or digest(data) != expected:
            return None
        media = "application/pdf"
        if ppt:
            media = _presentation(data)
        elif not data.startswith(b"%PDF-"):
            raise LibraryError("ASSET_INVALID", 422)
        return Material(path.name, media, "original", path)
    return None


def _page_candidates(body: str, anchored: str) -> tuple[list[JsonValue], list[str]]:
    """已核对的独立页标都可核验原件，只有非空区间可定位正文。"""
    if not anchored or body == anchored or strip_page_markers(anchored) != body:
        return [], []
    markers = list(iter_page_markers(anchored))
    pages: list[JsonValue] = []
    names: list[str] = []
    if not markers:
        return [], []
    prefix = re.sub(r"\n{3,}", "\n\n", anchored[:markers[0].start()]).strip()
    if not body.startswith(prefix):
        return [], []
    cursor = len(prefix)
    byte_cursor = len(prefix.encode())
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(anchored)
        section = re.sub(r"\n{3,}", "\n\n", anchored[marker.end():end]).strip()
        page = marker[1].strip()
        valid = is_page_filename(page) and not page.startswith(".")
        if valid:
            names.append(page)
        if not section:
            continue
        pos = cursor
        while pos < len(body) and body[pos].isspace():
            pos += 1
        if not body.startswith(section, pos):
            return [], []
        start = byte_cursor + len(body[cursor:pos].encode())
        cursor = pos + len(section)
        byte_cursor = start + len(section.encode())
        if not valid:
            continue
        pages.append({
            "page": page, "start": start, "end": byte_cursor, "precision": "candidate",
        })
    return pages, names


def _rendered_pages(delivery: Delivery, root: Path) -> set[str] | None:
    """返回已知派生的页名。整份来自直接文档或来源存疑时不从照片补原件。"""
    if delivery.files.optional(delivery.directory / ORIGINAL_FILENAME) is not None:
        return None
    if delivery.codes.intersection({"pdf_pages_truncated", "pdf_pages_missing"}):
        return None
    directory = root / delivery.result.doc_dir
    marker = delivery.files.optional(directory / ".render_done.json")
    if marker is None:
        return set()
    try:
        return set(RenderManifest.model_validate_json(marker, strict=True).pages)
    except ValidationError:
        return None


def _photo_original(delivery: Delivery, name: str) -> bytes | None:
    """页标只确定候选。OCR 使用原图时还须核验该页记录的原图摘要。"""
    root = delivery.source_root
    if root is None or Path(name).suffix.lower() not in Image.registered_extensions():
        return None
    expected = None
    try:
        if geometry_references_are_authoritative(delivery.directory):
            path = geometry_reference_path(delivery.directory, name)
            raw = delivery.files.optional(path)
            if not raw:
                return None
            reference = GeometryReference.model_validate_json(raw, strict=True)
            if reference.page_filename != name:
                return None
            if reference.source_kind == "original":
                expected = reference.geometry_sha256
    except (OSError, RuntimeError, ValueError):
        return None
    data = delivery.files.original(root / delivery.result.doc_dir / name, root)
    if expected is not None and (data is None or digest(data) != expected):
        return None
    return data


def _original_error(exc: LibraryError) -> str:
    if exc.code == "ASSET_INVALID":
        return "ORIGINAL_INVALID"
    if exc.code == "LIBRARY_FILE_TOO_LARGE":
        return "ORIGINAL_TOO_LARGE"
    raise exc


def _originals(
    delivery: Delivery, unit: ReadingUnit, names: list[str],
    body: bytes, anchored: bytes,
) -> None:
    if delivery.private:
        unit.missing.append("ORIGINAL_RESTRICTED")
        return
    try:
        binding = _binding(delivery, body, anchored)
    except LibraryError as exc:
        unit.missing.append(_original_error(exc))
        return
    if binding and binding.kind == "pptx":
        delivery.format = "ppt"
    root = delivery.source_root
    if root is None or not root.is_dir() or root.resolve() != root:
        unit.missing.append("ORIGINAL_MISSING")
        return
    paths = sorted(p for p in root.iterdir()
                   if p.suffix.lower() in {".pdf", ".pptx"} and p.is_file())
    try:
        if paths:
            original = (
                _document_original(delivery, root, paths, names, binding)
                if binding else None
            )
            if original:
                unit.assets.append(original)
            else:
                unit.missing.append("ORIGINAL_MISSING")
            return
        rendered = _rendered_pages(delivery, root)
    except LibraryError as exc:
        unit.missing.append(_original_error(exc))
        return
    if rendered is None:
        unit.missing.append("ORIGINAL_MISSING")
        return
    _add_photos(delivery, unit, names, rendered, root)


def _add_photos(
    delivery: Delivery, unit: ReadingUnit, names: list[str], rendered: set[str],
    root: Path,
) -> None:
    for name in dict.fromkeys(names):
        try:
            data = None if name in rendered else _photo_original(delivery, name)
            if data is not None:
                path = root / delivery.result.doc_dir / name
                unit.assets.append(_image(data, name, "original", path))
            else:
                unit.missing.append("ORIGINAL_MISSING")
        except LibraryError as exc:
            unit.missing.append(_original_error(exc))
    if not names:
        unit.missing.append("ORIGINAL_MISSING")


def inspect_document(
    delivery: Delivery, body: bytes | None, anchored: bytes | None,
) -> None:
    if not body:
        raise LibraryError("RESULT_NOT_DELIVERED")
    delivery.files.read(delivery.directory / DOC_LAYOUT_FILENAME)
    delivery.files.read(delivery.directory / PPT_LAYOUT_FILENAME)
    try:
        raw = build_document_json(
            delivery.directory / "document.md", delivery.directory / "images",
            detail="full", incomplete=delivery.result.entity_check_incomplete,
        )
    except JsonExportNotAvailable:
        raise LibraryError("RESULT_NOT_DELIVERED") from None
    if raw.get("schema_version") != 1 or raw.get("format") != "docrestore.document":
        raise LibraryError("UNSUPPORTED_SCHEMA", 422)
    payload = _Export.model_validate(raw, strict=True)
    if payload.mode == "ppt":
        delivery.format = "ppt"
    delivery.codes.update(notice.code for notice in payload.warnings)
    warnings = delivery.quality["warnings"]
    if isinstance(warnings, list):
        for notice in payload.warnings:
            if notice.model_dump() not in warnings:
                warnings.append(notice.model_dump())
    markdown = payload.document.markdown
    if not markdown.strip():
        raise LibraryError("RESULT_NOT_DELIVERED")
    delivery.texts.append(markdown)
    pages, names = _page_candidates(markdown, (anchored or b"").decode("utf-8"))
    unit = ReadingUnit("document.md", markdown.encode(), {
        "pages": pages, "precision": "candidate" if pages else "text",
        "aligned_body": digest(markdown.encode()) if pages else None,
    })
    if not delivery.decision().isolated:
        _attachments(delivery, unit, payload)
        _originals(delivery, unit, names, body, anchored or b"")
    delivery.units.append(unit)
