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
from collections.abc import Collection, Iterable, Set
from dataclasses import replace
from heapq import merge
from pathlib import Path
from tempfile import NamedTemporaryFile

import aiofiles

from docrestore.models import MergedDocument, PageOCR, Region
from docrestore.output.markdown_refs import iter_page_markers, rendered_image_matches
from docrestore.pipeline.config import OutputConfig
from docrestore.privacy.aliases import display_aliases, source_aliases

logger = logging.getLogger(__name__)

#: 带 page marker 的"预览版"markdown sidecar 文件名。
#: ``document.md`` 是剥除版（下载/交付，用户不看 HTML 注释）；本 sidecar 保留
#: ``<!-- page: xxx -->`` 标记，供任务从 DB 水合后前端仍能定位左右同步滚动锚点
#: （水合会从磁盘重读 markdown，若只有剥除版 document.md 则锚点全失）。
#: dot 前缀=内部文件，不进下载 zip（zip 只收 document.md + images/）。
ANCHORED_DOCUMENT_FILENAME = ".document.anchored.md"
PUBLISHED_IMAGES_FILENAME = ".published_images"
PPTX_IMAGES_FILENAME = ".pptx_images"
PAGE_MARKER_RE = re.compile(r"<!--\s*page:\s*(.+?)\s*-->")

# 和实际复制使用同一组源引用，保护路径和定界符，保留可编辑的替代文字。
_CROP_PATH = r"(?P<raw>images/\d+\.(?P<ext>\w+))"
_MD_IMAGE_RE = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\((?P<target>(?:(?P<stem>[^/)\r\n]+)_OCR/)?"
    + _CROP_PATH + r")\)",
)
_HTML_IMAGE_RE = re.compile(
    r"""(?<![\w:-])src\s*=\s*(?P<quote>["'])"""
    r"(?P<target>(?:(?P<stem>(?:(?!(?P=quote))[^/<>\r\n])+)_OCR/)?"
    + _CROP_PATH + r")(?P=quote)", re.IGNORECASE,
)
_OCR_LINK_TARGET = re.compile(
    r"\]\((?P<stem>[^/)\r\n]+)_OCR/" + _CROP_PATH + r"\)",
)
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff",
                   ".webp", ".avif", ".svg"}


class PageReferences:
    """为本次文档登记原页、请求页名和裁图来源；发布路径由实际复制点记录。"""

    def __init__(self, *, private: bool, page_names: Iterable[str] = ()) -> None:
        self.private = private
        self._source_check_key = os.urandom(32)
        self.source_names: dict[str, str] = {}
        self._request_names: dict[str, str] = {}
        self._directory_keys: dict[str, str] = {}
        self._directories: dict[str, tuple[Path, str]] = {}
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
        matches = merge(_MD_IMAGE_RE.finditer(body), _HTML_IMAGE_RE.finditer(body),
                        key=lambda m: m.start())
        for match in rendered_image_matches(body, matches):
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
        ranges = [m.span() for m in iter_page_markers(text, self.source_names)
                  if m.start() >= start and m[1] in self.source_names]
        for pattern in (_OCR_LINK_TARGET, _HTML_IMAGE_RE):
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
        if source.is_file():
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
        if self.private:
            write_image_manifest(output / PUBLISHED_IMAGES_FILENAME, self._published)
        else:
            (output / PUBLISHED_IMAGES_FILENAME).unlink(missing_ok=True)


def write_image_manifest(manifest: Path, names: Collection[str]) -> None:
    """只登记本轮成功写入的插图，单独发布空清单也能排除旧图。"""
    temporary = NamedTemporaryFile(
        dir=manifest.parent, mode="w", encoding="utf-8", delete=False,
    )
    try:
        with temporary:
            temporary.writelines(path + "\n" for path in sorted(names))
        Path(temporary.name).replace(manifest)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def _image_manifest(directory: Path) -> Path:
    private = directory / PUBLISHED_IMAGES_FILENAME
    if private.exists() or private.is_symlink():
        return private
    return directory / PPTX_IMAGES_FILENAME


def published_images(directory: Path, root: Path) -> frozenset[str] | None:
    """读取该交付文档的插图清单。空清单也是完整发布结果。"""
    manifest = _image_manifest(directory)
    if manifest.is_symlink():
        raise ValueError("插图清单不可读取")
    try:
        resolved = manifest.resolve(strict=True)
    except FileNotFoundError:
        return None
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        raise ValueError("插图清单不可读取")
    names = frozenset(resolved.read_text("utf-8").splitlines())
    pattern = (r"images/[\w-][\w.-]*\.\w+" if manifest.name == PPTX_IMAGES_FILENAME
               else r"images/[\w-]+\.\w+")
    if not all(re.fullmatch(pattern, p) for p in names):
        raise ValueError("插图清单格式无效")
    return names


def publish_manual_image(directory: Path, name: str) -> None:
    """显式重截成功后登记新图；单次追加可保留同时完成的其他裁图。"""
    if not re.fullmatch(r"manual_\d+\.jpg", name):
        raise ValueError("无效的手动裁图名")
    try:
        fd = os.open(_image_manifest(directory),
                     os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return
    with os.fdopen(fd, "ab") as manifest:
        manifest.write(f"images/{name}\n".encode())


def strip_page_markers(markdown: str, page_names: Collection[str] = ()) -> str:
    """剥除 ``<!-- page: xxx -->`` 页边界标记并归并多余空行。

    生成"下载版"document.md：用户下载不需要看到内部 HTML 注释锚点。
    只在被删 marker 周围（3+ 连续换行处）归并空行，不影响正文其它留白。
    """
    parts = []
    cursor = 0
    for marker in iter_page_markers(markdown, page_names):
        parts.append(markdown[cursor:marker.start()])
        cursor = marker.end()
        if markdown.startswith("\r\n", cursor):
            cursor += 2
        elif markdown.startswith("\n", cursor):
            cursor += 1
    parts.append(markdown[cursor:])
    stripped = "".join(parts)
    return re.sub(r"\n{3,}", "\n\n", stripped).strip() + "\n"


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
        # 清理多余空行（保留 markers）
        markdown_with_markers = re.sub(
            r"\n{3,}", "\n\n", markdown,
        ).strip() + "\n"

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
        matches = merge(
            _MD_IMAGE_RE.finditer(markdown), _HTML_IMAGE_RE.finditer(markdown),
            key=lambda match: match.start(),
        )
        for match in rendered_image_matches(markdown, matches):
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
            if known and match.re is _MD_IMAGE_RE:
                protected.append((left, match.start("alt") + shift))
                left = match.end("alt") + shift
            shift += len(path) - (end - start)
            if known:
                protected.append((left, match.end() + shift))
            cursor = end
        parts.append(markdown[cursor:])
        return "".join(parts), tuple(protected)
