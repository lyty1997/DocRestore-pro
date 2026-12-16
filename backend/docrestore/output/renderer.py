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

"""输出渲染器

将精修后的文档渲染为最终输出：汇总插图、重写引用、写入 document.md。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Set
from dataclasses import replace
from heapq import merge
from pathlib import Path
from tempfile import NamedTemporaryFile

import aiofiles

from docrestore.models import MergedDocument, PageOCR, Region
from docrestore.output.markdown_refs import (
    iter_page_markers, literal_ranges, page_marker_names, registered_page_names,
    rendered_image_matches,
)
from docrestore.pipeline.config import OutputConfig
from docrestore.privacy.aliases import display_aliases, source_aliases
from docrestore.source_formats import preview_key

logger = logging.getLogger(__name__)

#: 带 page marker 的"预览版"markdown sidecar 文件名。
#: ``document.md`` 是剥除版（下载/交付，用户不看 HTML 注释）；本 sidecar 保留
#: ``<!-- page: xxx -->`` 标记，供任务从 DB 水合后前端仍能定位左右同步滚动锚点
#: （水合会从磁盘重读 markdown，若只有剥除版 document.md 则锚点全失）。
#: dot 前缀=内部文件，不进下载 zip（zip 只收 document.md + images/）。
ANCHORED_DOCUMENT_FILENAME = ".document.anchored.md"
PUBLISHED_IMAGES_FILENAME = ".published_images"
PPTX_IMAGES_FILENAME = ".pptx_images"
PUBLIC_IMAGES_FILENAME = ".public_images"
IMAGE_MANIFESTS = (
    PUBLISHED_IMAGES_FILENAME, PUBLIC_IMAGES_FILENAME, PPTX_IMAGES_FILENAME,
)

# 和实际复制使用同一组源引用，保护路径和定界符，保留可编辑的替代文字。
_CROP_PATH = r"(?P<raw>images/\d+\.(?P<ext>\w+))"
_MD_TARGET = r"(?P<target>(?:(?P<stem>[^/)\r\n<>]+)_OCR/)?" + _CROP_PATH + r")"
# 原文换行后仍有引用块前缀。这里只定位候选，实际目标由 Markdown 解析器核定。
_GAP = r"[ \t\f]*+(?:[\r\n][ \t\f>]*+)*+"
_REFERENCE_IMAGE_RE = re.compile(
    r"\]:" + _GAP + r"<?" + _MD_TARGET + r">?(?=\s|$)",
)
_HTML_IMAGE_RE = re.compile(
    r"(?<![\w:-])src" + _GAP + "=" + _GAP + r"""(?P<quote>["'])?"""
    + r"(?(quote)" + _GAP + ")"
    + r"(?P<target>(?:(?P<stem>(?:(?!(?P=quote))[^/<>\r\n])+)_OCR/)?"
    + _CROP_PATH + r")(?(quote)" + _GAP + r"(?P=quote)|(?=[\s/>]|$))", re.IGNORECASE,
)
_OCR_LINK_TARGET = re.compile(
    r"\]\(" + _GAP + r"<?" + _MD_TARGET + r">?(?=\s|\))\)?",
)
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff",
                   ".webp", ".avif", ".svg"}


def _image_matches(markdown: str) -> Iterator[re.Match[str]]:
    """候选只含图片结构与目标，标题、图注照常参加正文检查。"""
    matches = merge(
        _OCR_LINK_TARGET.finditer(markdown), _HTML_IMAGE_RE.finditer(markdown),
        _REFERENCE_IMAGE_RE.finditer(markdown), key=lambda m: m.start(),
    )
    return rendered_image_matches(markdown, matches)


class PageReferences:
    """为本次文档登记原页、请求页名和裁图来源；发布路径由实际复制点记录。"""

    def __init__(self, *, private: bool, page_names: Iterable[str] = ()) -> None:
        self.private = private
        self._source_check_key = os.urandom(32)
        self.source_names: dict[str, str] = {}
        self._request_names: dict[str, str] = {}
        self._directory_keys: dict[str, str] = {}
        self._directories: dict[str, tuple[Path, str]] = {}
        self._crop_sha256: dict[str, dict[str, str]] = {}
        self._request_crops: dict[tuple[str, str], str] = {}
        self._crop_sources: dict[str, dict[str, str]] = {}
        self._images: dict[tuple[str, str], str] = {}
        self._published: set[str] = set()
        self._missing_crops: Counter[str] = Counter()
        for name in page_names:
            self.page_key(name)

    def source_check_digest(self, text: str) -> str:
        """来源检查只在本任务和相同文字上有效，不复用其他任务的标记。"""
        return hashlib.sha256(self._source_check_key + text.encode("utf-8")).hexdigest()

    def page_key(self, name: str) -> str:
        if name not in self._request_names:
            index = len(self._request_names) + 1
            request = f"page-{index:06}.img" if self.private else name
            self.source_names[request] = name
            self._request_names[name] = request
        return self._request_names[name]

    def register(self, page: PageOCR) -> tuple[str, str]:
        name = page.image_path.name
        request = self.page_key(name)
        if name not in self._directory_keys:
            directory = (page.output_dir.absolute() if page.output_dir is not None
                         else Path(f"{page.image_path.stem}_OCR"))
            index = len(self._directory_keys) + 1
            key = (f"figure_{index:06}_OCR" if self.private
                   else page.asset_directory_key or directory.name)
            self._directory_keys[name] = key
            self._directories[key] = directory, key.removesuffix("_OCR")
            if page.crop_sha256 is not None:
                self._crop_sha256[key] = page.crop_sha256
            if self.private and "images/" in page.text.lower():
                page.cleaned_text = self._bind_page_crops(page.text, key)
        return request, self._directory_keys[name]

    def _request_crop(self, key: str, raw: str) -> str:
        """登记本页裁图。请求与下载均使用顺序号，实际源文件名仅保存在本机。"""
        if not self.private:
            return raw
        identity = key, raw
        if identity not in self._request_crops:
            sources = self._crop_sources.setdefault(key, {})
            suffix = Path(raw).suffix.lower()
            public_suffix = suffix if suffix in _IMAGE_SUFFIXES else ".img"
            request = f"images/{len(sources)}{public_suffix}"
            sources[request] = raw
            self._request_crops[identity] = request
        return self._request_crops[identity]

    def _bind_page_crops(self, body: str, key: str) -> str:
        """在正文检查前把相对裁图目标绑定到本页，保留图注和周围的正文。"""
        parts: list[str] = []
        cursor = 0
        for match in _image_matches(body):
            if match["stem"] is not None or match.start() < cursor:
                continue
            left, right = match.span("raw")
            target = self._request_crop(key, match["raw"])
            parts.extend((body[cursor:left], f"{key}/{target}"))
            cursor = right
        parts.append(body[cursor:])
        return "".join(parts)

    def bind_markdown_directory(self, stem: str, root: Path) -> None:
        """独立渲染已有 Markdown 时，从完整目录引用绑定本地源和交付名称。"""
        key = stem + "_OCR"
        if key in self._directories:
            return
        local = source_aliases(stem)
        if Path(local).name != local:
            return
        public = stem if stem == local else (
            "figure_" + hashlib.sha256(local.encode()).hexdigest()[:32]
        )
        self._directories[key] = root.absolute() / f"{local}_OCR", public

    def request_name(self, value: str) -> str:
        """模型回显的编号或已登记的来源代号都可用于本地查页。"""
        if value in self.source_names:
            return value
        return self._request_names.get(source_aliases(value), value)

    def request_ranges(self, text: str, start: int = 0) -> tuple[tuple[int, int], ...]:
        """在请求材料中定位已登记页锚点和裁图目标。图注与同形正文照常检查。"""
        if not self.private:
            return ()
        # 这里也会检查尚未核实的模型输出。重名行全部按正文检查，不豁免任何一个。
        markers = iter_page_markers(text, self.source_names, unique_only=True)
        ranges = [m.span() for m in markers
                  if m.start() >= start and m[1] in self.source_names]
        for pattern in (_OCR_LINK_TARGET, _HTML_IMAGE_RE, _REFERENCE_IMAGE_RE):
            ranges.extend(m.span() for m in pattern.finditer(text, start)
                          if m["stem"] and m["raw"] in self._crop_sources.get(
                              m["stem"] + "_OCR", {},
                          ))
        return tuple(sorted(ranges))

    def original_markers(self, text: str) -> str:
        """预览锚点使用原图键，下载时会整体移除。"""
        parts: list[str] = []
        cursor = 0
        for marker in iter_page_markers(text, self.source_names):
            if marker[1] in self.source_names:
                parts.extend((
                    text[cursor:marker.start(1)], self.source_names[marker[1]],
                ))
                cursor = marker.end(1)
        parts.append(text[cursor:])
        return "".join(parts)

    def copy_image(self, key: str, raw: str, output: Path) -> str:
        existing = self._images.get((key, raw))
        if existing is not None:
            return existing
        entry = self._directories.get(key)
        if entry is None or not re.fullmatch(r"images/[\w-]+\.\w+", raw):
            logger.warning("裁图引用与本次已登记的来源不符")
            return ""
        directory, public_stem = entry
        public = f"images/{public_stem}_{Path(self._request_crop(key, raw)).name}"
        source = output / directory / raw
        if key in self._crop_sha256:
            from docrestore.ocr.crops import crop_bytes

            sha = self._crop_sha256[key].get(raw)
            data = crop_bytes(output / directory, raw, sha) if sha else None
            if data is None:
                logger.warning("裁图来源缺失或版本不符，未交付该图片")
                self._missing_crops[key] += 1
                public = ""
            else:
                (output / public).write_bytes(data)
                self._published.add(public)
        elif source.is_file():
            shutil.copy2(source, output / public)
            self._published.add(public)
        else:
            logger.warning("图片源缺失，引用 %s 无法交付", public)
            self._missing_crops[key] += 1
            if self.private or (output / public).exists():
                public = ""
        self._images[key, raw] = public
        return public

    def missing_crop_counts(self) -> list[tuple[int, int]]:
        """报告已登记来源缺失的不同裁图数，只暴露本次页序。"""
        return [(page, missing) for page, name in enumerate(self._request_names, 1)
                if (key := self._directory_keys.get(name)) is not None
                and (missing := self._missing_crops[key])]

    def copy_requested(self, key: str, request: str, output: Path) -> str:
        """按请求目标取回已登记来源；模型提供的其他编号没有对应文件。"""
        raw = self._crop_sources.get(key, {}).get(request) if self.private else request
        if raw is None:
            logger.warning("无法交付未登记的裁图引用")
            return ""
        return self.copy_image(key, raw, output)

    def layout_image(self, page: PageOCR, raw: str) -> str:
        return self._images.get((self._directory_keys[page.image_path.name], raw), "")

    def published_regions(self, pages: list[PageOCR]) -> list[Region]:
        """返回本轮已复制的区域，路径相对于渲染输出目录。"""
        regions: list[Region] = []
        for page in pages:
            for region in page.regions:
                path = region.cropped_path
                if path is None:
                    continue
                raw = path.as_posix()
                if page.output_dir is not None:
                    absolute = path.absolute()
                    directory = page.output_dir.absolute()
                    if absolute.is_relative_to(directory):
                        raw = absolute.relative_to(directory).as_posix()
                public = self.layout_image(page, raw)
                if public:
                    regions.append(replace(region, cropped_path=Path(public)))
        return regions

    def finish(self, pages: list[PageOCR], output: Path) -> None:
        """定位导出可使用正文未引用的裁图。清单只含这次实际发布的文件。"""
        (output / "images").mkdir(parents=True, exist_ok=True)
        for page in pages:
            _, key = self.register(page)
            for region in page.layout_regions:
                if region.image_ref:
                    self.copy_image(key, region.image_ref, output)
        name = PUBLISHED_IMAGES_FILENAME if self.private else PUBLIC_IMAGES_FILENAME
        write_image_manifest(output / name, self._published)


def write_image_manifest(manifest: Path, names: Collection[str]) -> None:
    """只登记本轮成功写入的插图，单独发布空清单也能排除旧图。"""
    temporary = NamedTemporaryFile(
        dir=manifest.parent, mode="w", encoding="utf-8", delete=False,
    )
    try:
        with temporary:
            temporary.writelines(path + "\n" for path in sorted(names))
        Path(temporary.name).replace(manifest)
        for name in IMAGE_MANIFESTS:
            if name != manifest.name:
                (manifest.parent / name).unlink(missing_ok=True)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


class ImageManifestError(ValueError):
    """无法判断本轮可发布的插图集合。"""


def _image_manifest(directory: Path) -> Path | None:
    manifests = [
        path for name in IMAGE_MANIFESTS
        if (path := directory / name).exists() or path.is_symlink()
    ]
    if len(manifests) > 1:
        raise ImageManifestError("存在多个插图清单")
    return manifests[0] if manifests else None


def published_images(directory: Path, root: Path) -> frozenset[str] | None:
    """读取该交付文档的插图清单。空清单也是完整发布结果。"""
    manifest = _image_manifest(directory)
    if manifest is None:
        return None
    return _read_image_names(manifest, root)


def _read_image_names(manifest: Path, root: Path) -> frozenset[str]:
    if manifest.is_symlink():
        raise ImageManifestError("插图清单不可读取")
    resolved = manifest.resolve(strict=True)
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        raise ImageManifestError("插图清单不可读取")
    names = frozenset(resolved.read_text("utf-8").splitlines())
    pattern = {
        PUBLISHED_IMAGES_FILENAME: r"images/[\w-]+\.\w+",
        PPTX_IMAGES_FILENAME: r"images/[\w-][\w.-]*\.\w+",
        PUBLIC_IMAGES_FILENAME: r"images/[^/\\\0\r\n]+\.\w+",
    }[manifest.name]
    if not all(re.fullmatch(pattern, p) for p in names):
        raise ImageManifestError("插图清单格式无效")
    return names


def publish_manual_image(directory: Path, name: str) -> None:
    """调用方持有分册写占用，按完整行合并并发布，兼容没有末尾换行的旧清单。"""
    if not re.fullmatch(r"manual_\d+\.jpg", name):
        raise ValueError("无效的手动裁图名")
    manifest = _image_manifest(directory)
    if manifest is not None:
        names = _read_image_names(manifest, directory)
        write_image_manifest(manifest, names | {f"images/{name}"})


def _preview_text(text: str) -> str:
    """只在普通正文中压缩多余空行，保留缩进、硬换行与字面内容。"""
    if "\n\n\n" in text:
        parts = []
        cursor = 0
        for start, end in literal_ranges(text, tables=True, html_blocks=True):
            parts.append(re.sub(r"\n{3,}", "\n\n", text[cursor:start]))
            parts.append(text[start:end])
            cursor = end
        parts.append(re.sub(r"\n{3,}", "\n\n", text[cursor:]))
        text = "".join(parts)
    return text.strip("\r\n") + "\n"


def split_page_markers(
    markdown: str, page_names: Collection[str] = (),
    *, expected_body: str | None = None,
) -> tuple[str, list[tuple[int, str]]]:
    """剥除独立页标并记录成稿上的字符位置。连续空页保留相同的位置。"""
    parts = []
    starts = []
    cursor = offset = 0
    for marker in iter_page_markers(markdown, page_names):
        parts.append(markdown[cursor:marker.start()])
        offset += marker.start() - cursor
        starts.append((offset, marker[1]))
        cursor = marker.end()
        if markdown.startswith("\r\n", cursor):
            cursor += 2
        elif markdown.startswith(("\r", "\n"), cursor):
            cursor += 1
    parts.append(markdown[cursor:])
    text = "".join(parts)
    # 旧稿可能保留全部首尾换行。逐字还原时直接使用原位置。
    if text == expected_body:
        return text, starts
    left = len(text) - len(text.lstrip("\r\n"))
    body = text.strip("\r\n") + "\n"
    return body, [(min(max(0, pos - left), len(body)), name) for pos, name in starts]


def strip_page_markers(markdown: str, page_names: Collection[str] = ()) -> str:
    """生成去除内部页标的下载版，保留正文内容及代码留白。"""
    return split_page_markers(markdown, page_names)[0]


def aligned_page_starts(
    body: str, preview: str, registered: Collection[str] | None = None,
) -> list[tuple[int, str]]:
    """只接受能还原当前正文的独立页标。成稿中仍可见的同形示例不得当作页标。"""
    if not preview or preview == body:
        return []
    names = (page_marker_names(preview) - page_marker_names(body)
             if registered is None else set(registered))
    if not names:
        return []
    try:
        clean, starts = split_page_markers(preview, names, expected_body=body)
    except ValueError:
        return []
    if clean == body:
        return starts
    # 旧渲染器会把剥标后相接的空行合并。仅在精确核回成稿后才换算位置。
    if "\n\n\n" in preview or re.sub(r"\n{3,}", "\n\n", clean) != body:
        return []
    gaps = iter(re.finditer(r"\n{3,}", clean))
    gap = next(gaps, None)
    removed = 0
    adjusted = []
    for pos, name in starts:
        while gap and gap.end() <= pos:
            removed += len(gap[0]) - 2
            gap = next(gaps, None)
        if gap and gap.start() < pos:
            pos = min(pos, gap.start() + 2)
        adjusted.append((pos - removed, name))
    return adjusted


def aligned_preview(
    body: str, preview: str, page_keys: Collection[str] | None = None,
) -> str:
    """预览水合与 JSON、资料库证据使用同一份成稿校验。"""
    if not preview or preview == body:
        return body
    if aligned_page_starts(body, preview, registered_page_names(preview, page_keys)):
        return preview
    logger.warning("带页标预览与成稿不一致，按成稿读取")
    return body


def edited_body(
    markdown: str, page_keys: Collection[str] | None, previous: str, preview: str,
) -> str:
    """编辑只剥已知页标。旧任务从保存前仍能还原成稿的预览识别内部标记。"""
    names = page_marker_names(markdown)
    if not names:
        return markdown
    if page_keys is None:
        names.intersection_update(
            name for _, name in aligned_page_starts(previous, preview)
        )
    else:
        names = {name for name in names if preview_key(name) in page_keys}
    return strip_page_markers(markdown, names) if names else markdown


class Renderer:
    """将精修后的文档渲染为最终输出文件"""

    def __init__(self, config: OutputConfig) -> None:
        self._config = config

    async def render(
        self,
        document: MergedDocument,
        output_dir: Path,
        ocr_root_dir: Path | None = None,
        *, references: PageReferences | None = None,
    ) -> tuple[Path, str]:
        """渲染流程：

        1. 扫描 markdown 中 ![]({stem}_OCR/images/0.jpg) 引用
        2. 复制插图到 output_dir/images/，重命名为 {stem}_{idx}.jpg
        3. 重写 markdown 引用
        4. **写入磁盘时**剥除页边界 marker（下载版 / 最终交付版）
        5. **返回的内存 markdown 保留 marker**（前端预览用，供左右同步滚动
           hook 按 `<!-- page: xxx.jpg -->` 定位锚点）
        6. 返回 `(document.md 路径, 带 marker 的 markdown 原文)`

        ocr_root_dir: OCR 输出所在的根目录（多文档时与 output_dir 不同）。
                      为 None 时回退到 output_dir。
        """
        markdown, _ = self.resolve_images(
            document.markdown, output_dir, ocr_root_dir=ocr_root_dir,
            references=references,
        )
        markdown = display_aliases(markdown)
        if references is not None:
            markdown = references.original_markers(markdown)
        return await self.write_markdown(
            markdown, output_dir,
            page_names=set(references.source_names.values()) if references else (),
        )

    @staticmethod
    async def write_markdown(
        markdown: str, output_dir: Path, *, page_names: Collection[str] = (),
    ) -> tuple[Path, str]:
        """将已绑定插图的正文写成下载版和带页锚点的预览版。"""
        markdown_with_markers = _preview_text(markdown)

        # 磁盘版：去掉 page markers（下载用户不需要看到 HTML 注释）
        markdown_for_disk = strip_page_markers(markdown_with_markers, page_names)

        # 写入 document.md（剥除版，下载/交付用）
        doc_path = output_dir / "document.md"
        async with aiofiles.open(
            doc_path, "w", encoding="utf-8"
        ) as f:
            await f.write(markdown_for_disk)

        # 写入带 marker 的预览版 sidecar：任务从 DB 水合后前端仍能拿到
        # <!-- page --> 锚点做左右同步滚动（document.md 已剥除，水合会读它）。
        anchored_path = output_dir / ANCHORED_DOCUMENT_FILENAME
        async with aiofiles.open(
            anchored_path, "w", encoding="utf-8"
        ) as f:
            await f.write(markdown_with_markers)

        return doc_path, markdown_with_markers

    @staticmethod
    def resolve_images(
        markdown: str, output_dir: Path, *, ocr_root_dir: Path | None = None,
        known_dirs: Set[str] = frozenset(),
        references: PageReferences | None = None,
    ) -> tuple[str, tuple[tuple[int, int], ...]]:
        """从原文绑定 OCR 插图，返回重写后的正文及已知本地引用在其中的区间。"""
        root = output_dir if ocr_root_dir is None else ocr_root_dir
        images_dir = output_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)

        images = references or PageReferences(private=False)
        parts: list[str] = []
        protected: list[tuple[int, int]] = []
        cursor = shift = 0
        for match in _image_matches(markdown):
            stem = match["stem"]
            if stem is None or match.start() < cursor:
                continue
            key = f"{stem}_OCR"
            if references is None:
                images.bind_markdown_directory(stem, root)
            path = images.copy_requested(key, match["raw"], output_dir)
            start, end = match.start("stem"), match.end("ext")
            parts.extend((markdown[cursor:start], path))
            known = bool(path) if references is not None else key in known_dirs
            left = match.start() + shift
            shift += len(path) - (end - start)
            if known:
                protected.append((left, match.end() + shift))
            cursor = end
        parts.append(markdown[cursor:])
        return "".join(parts), tuple(protected)
