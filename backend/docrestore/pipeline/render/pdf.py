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

"""PDF 逐页渲染：把单个 PDF 渲染成零填充命名的 RGB PNG，落指定目录（Epic A）。

设计见 ``docs/zh/pdf-mode.md``。要点：

- **幂等**：目标目录写 ``.render_done.json``，原件、参数和逐页摘要匹配才整本跳过，
  支撑 resume / retry 复用同 image_dir 时不重渲染、OCR 缓存键不漂移。
- **命名**：``{name_prefix}page_{N:0Wd}.png``（N 从 1，零填充），保证 scan_images
  字典序 = 页序，且多 PDF 间 basename 全局唯一（name_prefix 带净化后的 pdf stem）。
- **鲁棒**：单页渲染异常跳过记 warning 不中断整本；加密 / 损坏 PDF 由 PdfDocument
  构造抛异常上浮，交调用方转 PipelineResult.error。
- **防爆**：max_pages 截断超长 PDF；max_long_side 降采样超大幅面页。

使用 pypdfium2（PDFium 绑定，Apache/BSD，无 GPL 传染）。渲染是阻塞 IO，async 调用方
须用 ``asyncio.to_thread`` 包裹。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event, Lock
from typing import TYPE_CHECKING, NamedTuple, TypeAlias

from PIL import Image
from pydantic import BaseModel, Field

from docrestore.source_formats import preview_key as preview_key

if TYPE_CHECKING:
    from docrestore.pipeline.config import PdfRenderConfig

logger = logging.getLogger(__name__)

#: 渲染完成标记文件名（落目标目录）：既做渲染幂等短路，也标识"该目录来自 PDF 渲染"
_SENTINEL_NAME = ".render_done.json"

# PDFium 即便打开不同文档也不能并发调用。清单选名和发布同样只允许一个渲染者。
_PDFIUM_LOCK = Lock()


def _pdfium_version() -> str:
    """pypdfium2 包版本（懒加载，写入 sentinel 供检测渲染器升级导致的产物漂移）。"""
    import pypdfium2 as pdfium

    return str(getattr(pdfium, "PYPDFIUM_INFO", "unknown"))


def is_pdf_rendered_dir(image_dir: Path) -> bool:
    """该目录的图片是否由 PDF 渲染而来（据 sentinel 判定）。

    供 pipeline 判断：PDF 渲染页无屏摄侧栏 UI，应跳过 content_crop 正文区裁剪。
    """
    return (image_dir / _SENTINEL_NAME).is_file()


def safe_pdf_stem(name: str) -> str:
    """把 PDF 文件名（或 stem）净化成安全的目录名 / 文件前缀。

    对齐 ``upload._secure_filename`` 语义（保留字母数字与 ``- _ .``，其余转 ``_``），
    额外折叠连续下划线、去首尾 ``_`` 与 ``.``，避免：路径穿越、renderer 图片重写正则
    ``([^/)]+)_OCR/images/`` 被特殊字符（如 ``)``）破坏、首点造成隐藏目录。
    撞名（净化后相同）由调用方加后缀去重。``isalnum`` 保留 CJK，中文文件名不丢。

    参数 ``name`` 既可是含 ``.pdf`` 的文件名，也可是已去后缀的 stem。
    """
    stem = Path(name).stem if name.lower().endswith(".pdf") else name
    cleaned = stem.replace("\x00", "")
    kept = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in cleaned)
    collapsed = re.sub(r"_+", "_", kept).strip("_.")
    return collapsed or "pdf"


def _file_sha256(path: Path) -> str:
    """流式计算文件 SHA-256（大 PDF 不全量驻留内存）。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_render_source(
    source: Path, private_dir: Path, expected: str | None,
    check_cancelled: Callable[[], None] | None = None,
) -> Path:
    """只向渲染器提供本次读取并校验的字节，避免重新打开可变的输入路径。"""
    target = private_dir / source.name
    digest = hashlib.sha256()
    with source.open("rb") as stream, target.open("xb") as copy:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            if check_cancelled is not None:
                check_cancelled()
            digest.update(chunk)
            copy.write(chunk)
    if expected is not None and digest.hexdigest() != expected:
        raise ValueError("渲染输入与原件摘要不一致")
    return target


class _LegacyManifest(BaseModel, extra="forbid"):
    """只有整册信息的历史清单，不能直接命中缓存。"""

    pdf_sha256: str
    source_pages: int = Field(gt=0)
    rendered: int = Field(ge=0)
    expected_pages: int = Field(gt=0)
    dpi: int
    max_long_side: int
    width: int
    name_prefix: str
    naming: str
    pdfium: str

    def matches_naming(self, word: str) -> bool:
        return (0 < self.width <= 255
                and self.naming == f"{self.name_prefix}{word}_{{N:0{self.width}d}}.png")


class RenderManifest(_LegacyManifest):
    """逐页核对实际写出的 PNG。坏页不会占位，磁盘上的旧页不参加本轮。"""

    pages: dict[str, str]
    previous_pages: dict[str, str] = Field(default_factory=dict)
    previous_sources: dict[str, str] | None = None
    from_snapshot: bool = False

    def page_source(self, name: str, sha: str) -> str | None:
        """当前原件只能说明本轮页的来源。其余历史页可能跨越多次同名换版。"""
        if self.pages.get(name) == sha:
            return self.pdf_sha256
        if self.previous_pages.get(name) == sha and self.previous_sources:
            return self.previous_sources.get(name)
        return None

    def matches_pdf(self, stem: str, names: list[str]) -> bool:
        """核对实际的避让前缀、连续页序及成稿页标，不接受任意同名后缀。"""
        return (
            self.from_snapshot and _valid_prefix(f"{stem}_", self.name_prefix)
            and self.rendered == self.expected_pages == self.source_pages == len(names)
            and names == list(self.pages)
            and self.matches_naming("page")
            and all(name == f"{self.name_prefix}page_{i:0{self.width}d}.png"
                    for i, name in enumerate(names, 1))
        )


def _valid_prefix(base: str, actual: str) -> bool:
    return actual == base or re.fullmatch(
        rf"{re.escape(base)}_(?:[2-9]|[1-9][0-9]+)_", actual,
    ) is not None


def _manifest(directory: Path) -> RenderManifest | None:
    try:
        return RenderManifest.model_validate_json(
            (directory / _SENTINEL_NAME).read_bytes(), strict=True,
        )
    except (OSError, ValueError):
        return None


def _read_sentinel(
    saved: RenderManifest | None, out_dir: Path, digest: str, cfg: PdfRenderConfig,
    prefix: str, word: str,
) -> RenderManifest | None:
    """只复用当前参数下的完整渲染。页名从请求推导，不能使用文件提供的路径。"""
    try:
        if saved is None or not saved.from_snapshot:
            return None
        limit = min(saved.source_pages, cfg.max_pages)
        if (saved.pdf_sha256 != digest or saved.name_prefix != prefix
                or saved.dpi != cfg.dpi or saved.max_long_side != cfg.max_long_side
                or saved.pdfium != _pdfium_version()
                or saved.rendered != limit or saved.expected_pages != limit
                or len(saved.pages) != limit):
            return None
        width = max(cfg.zero_pad, len(str(limit)))
        if saved.width != width or not saved.matches_naming(word):
            return None
        for i, (name, sha) in enumerate(saved.pages.items(), 1):
            if name != f"{prefix}{word}_{i:0{width}d}.png":
                return None
            path = out_dir / name
            if path.is_symlink() or not path.is_file() or _file_sha256(path) != sha:
                return None
        return saved
    except (OSError, ValueError):
        return None


def _write_sentinel(
    out_dir: Path,
    digest: str,
    *,
    source_pages: int,
    pages: dict[str, str],
    previous: RenderManifest | None,
    previous_pages: dict[str, str],
    expected_pages: int,
    width: int,
    cfg: PdfRenderConfig,
    name_prefix: str,
    page_word: str = "page",
) -> None:
    """落渲染完成 sentinel，记录幂等校验与排障所需信息。

    ``expected_pages`` 为本次预期渲染页数（min(源页数, 上限)）；幂等命中判定靠
    它与 ``rendered`` 是否相等，缺页时不被复用。``page_word`` 是文件名中「页」的词
    （PDF=``page``、PPTX 幻灯片=``slide``），用于核对命名与页序。
    """
    sources: dict[str, str] = {}
    if page_word == "page":
        for name, sha in previous_pages.items():
            if pages.get(name) == sha:
                continue
            # 没有逐页清单时，只有经 _legacy_pages 核对同一原件的旧图才会入选。
            source = previous.page_source(name, sha) if previous else digest
            if source:
                sources[name] = source
    payload = RenderManifest(
        pdf_sha256=digest, source_pages=source_pages, rendered=len(pages),
        pages=pages, expected_pages=expected_pages,
        previous_pages=previous_pages, previous_sources=sources or None,
        from_snapshot=True,
        dpi=cfg.dpi, max_long_side=cfg.max_long_side, width=width,
        name_prefix=name_prefix, naming=f"{name_prefix}{page_word}_{{N:0{width}d}}.png",
        pdfium=_pdfium_version(),
    )
    _publish_manifest(out_dir, payload)


def _publish_manifest(out_dir: Path, payload: RenderManifest) -> None:
    fd, name = tempfile.mkstemp(dir=out_dir, prefix=".render-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload.model_dump_json(indent=2, exclude_none=True))
        os.replace(name, out_dir / _SENTINEL_NAME)
    finally:
        Path(name).unlink(missing_ok=True)


def _to_rgb_bounded(image: Image.Image, max_long_side: int) -> Image.Image:
    """转 RGB + 超长边按比例降采样（防超大幅面页撑爆 OCR 引擎图像阈值）。"""
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    long_side = max(rgb.size)
    if long_side > max_long_side:
        ratio = max_long_side / long_side
        new_size = (round(rgb.size[0] * ratio), round(rgb.size[1] * ratio))
        rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)
    return rgb


def _save_pdf_page(image: Image.Image, target: Path, temporary: Path) -> str:
    """只编码到不可被图片扫描命中的临时文件，清单发布后才进入目标路径。"""
    try:
        mode = target.lstat().st_mode & 0o666
    except FileNotFoundError:
        mode = 0o666
    # 临时页遵从 umask，重渲染已有受限页也不能扩大其读取权限。
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as stream:
        image.save(stream, format="PNG")
    return _file_sha256(temporary)


class PdfRenderResult(NamedTuple):
    """单 PDF 渲染结果（#96）：``expected - rendered`` 即坏页跳过的缺页数。"""

    rendered: int
    expected: int
    pdf_sha256: str = ""
    pages: tuple[tuple[str, str], ...] = ()
    source_pages: int = 0
    previous_pages: tuple[tuple[str, str], ...] = ()

    @property
    def preview_pages(self) -> dict[str, str]:
        """分册交付记录无需持久化输入文件名。"""
        return {preview_key(name): sha for name, sha in self.pages}


def _result(
    digest: str, limit: int, source_pages: int, pages: dict[str, str],
    history: dict[str, str],
) -> PdfRenderResult:
    """同名上一版只供中断恢复使用，不属于待排除的旁页。"""
    return PdfRenderResult(
        len(pages), limit, digest, tuple(pages.items()), source_pages,
        tuple((n, sha) for n, sha in history.items() if n not in pages),
    )


def _known_page(path: Path, previous: RenderManifest | None) -> str | None:
    """清单和页图之间中断时，磁盘上可能是上版或目标版本。"""
    if previous is None or path.is_symlink() or not path.is_file():
        return None
    versions = previous.pages.get(path.name), previous.previous_pages.get(path.name)
    if any(versions):
        actual = _file_sha256(path)
        if actual in versions:
            return actual
    return None


def _page_identity(name: str) -> tuple[str, int] | None:
    """净化后的分册名不含连续下划线，双下划线后的序号只用于避让占名。"""
    match = re.fullmatch(r"([\w.-]+)_page_([0-9]{1,255})\.png", name)
    if not match:
        return None
    stem = match[1].partition("__")[0]
    if not stem or not _valid_prefix(f"{stem}_", f"{match[1]}_"):
        return None
    return stem, int(match[2])


def _input_layout(root: Path, directory: Path, stem: str) -> bool:
    """允许从任务指定的根目录进入，不经下级目录链接认领旧渲染页。"""
    return directory == root or (
        directory == root / stem and not directory.is_symlink()
    )


def renamed_input_pages(
    root: Path, renders: Mapping[Path, PdfRenderResult], choices: Collection[Path],
) -> dict[Path, Path]:
    """改名前后的页号、分册和字节须同时相符，不能把占名照片的选择送到 PDF 上。"""
    if not choices:
        return {}
    pages = {
        key: (directory / name, sha, render.pdf_sha256)
        for directory, render in renders.items() for name, sha in render.pages
        if (key := _page_identity(name)) is not None
    }
    manifests: dict[Path, RenderManifest | None] = {}
    renamed: dict[Path, Path] = {}
    for path in choices:
        key = _page_identity(path.name)
        if key is None or key not in pages:
            continue
        target, sha, original = pages[key]
        directory = path.parent
        if path == target or not _input_layout(root, directory, key[0]):
            continue
        if directory not in manifests:
            manifests[directory] = _manifest(directory)
        saved = manifests[directory]
        if (saved is not None and saved.page_source(path.name, sha) == original
                and _known_page(path, saved) == sha):
            renamed[path] = target
    return renamed


def _previous_pages(
    directory: Path, previous: RenderManifest | None, word: str,
) -> dict[str, str]:
    """只登记仍在磁盘的已知派生页。选图时再复核字节，包括缓存命中。"""
    if previous is None:
        return {}
    pattern = re.compile(rf".*{re.escape(word)}_\d+\.png")
    return {
        p.name: sha for p in directory.iterdir()
        if pattern.fullmatch(p.name) and (sha := _known_page(p, previous))
    }


def _legacy_manifest(directory: Path) -> _LegacyManifest | None:
    try:
        return _LegacyManifest.model_validate_json(
            (directory / _SENTINEL_NAME).read_bytes(), strict=True,
        )
    except (OSError, ValueError):
        return None


def _legacy_pages(
    directory: Path, saved: _LegacyManifest | None, base: str, word: str,
    digest: str, source_pages: int, pages: dict[str, str],
) -> dict[str, str]:
    """用相同页号的重绘字节核验旧文件。幻灯片的中间 PDF 不代表 PPTX 原件。"""
    if saved is None:
        return {}
    if ((word != "slide" and saved.pdf_sha256 != digest)
            or saved.source_pages != source_pages
            or saved.name_prefix != base or not saved.matches_naming(word)
            or not 0 < saved.rendered <= saved.expected_pages <= source_pages):
        return {}
    known: dict[str, str] = {}
    for name, sha in pages.items():
        # 页号来自本轮实际落盘的文件，跳过渲染失败的缺页。
        number = int(name.rsplit("_", 1)[1].removesuffix(".png"))
        if number > saved.expected_pages:
            continue
        path = directory / f"{base}{word}_{number:0{saved.width}d}.png"
        if not path.is_symlink() and path.is_file() and _file_sha256(path) == sha:
            known[path.name] = sha
    return known


def verified_render_images(
    directory: Path, word: str, *, sources: dict[str, Path], cfg: PdfRenderConfig,
) -> set[str]:
    """只有能核实来源的预览图才可在续跑时被忽略或重绘。"""
    current = _manifest(directory)
    if current is not None:
        return set(_previous_pages(directory, current, word))
    if (not sources or word not in {"page", "slide"}
            or (word == "page" and not cfg.enable)):
        return set()
    old = _legacy_manifest(directory)
    if (old is None or not old.name_prefix.endswith("_") or not old.matches_naming(word)
            or not 0 < old.rendered <= old.expected_pages <= old.source_pages
            or not re.fullmatch(r"[0-9a-f]{64}", old.pdf_sha256)):
        return set()
    # 根目录和同名分册均可能保留前一批的清单。只从本次扫描出的原件选择。
    stem = old.name_prefix[:-1]
    original = sources.get(stem)
    if original is None or not _input_layout(original.parent, directory, stem):
        return set()
    # 预检尚未登记任务，不能触碰输入树。只按受信配置重绘，不采用旧清单中的 DPI。
    limit = min(cfg.max_pages, old.expected_pages)
    try:
        digest = _file_sha256(original)
        bounded = cfg.model_copy(update={"max_pages": limit})
        with tempfile.TemporaryDirectory(prefix="docrestore-verify-") as tmp:
            if word == "slide":
                from .pptx_slides import render_pptx_to_dir
                result = render_pptx_to_dir(
                    original, Path(tmp), cfg=bounded, source_sha256=digest,
                )
            elif old.pdf_sha256 == digest:
                result = render_pdf_to_dir(original, Path(tmp), cfg=bounded)
            else:
                return set()
        if _file_sha256(original) != digest:
            return set()
        return set(_legacy_pages(
            directory, old, old.name_prefix, word, result.pdf_sha256,
            result.source_pages, dict(result.pages),
        ))
    except (OSError, RuntimeError, ValueError):
        logger.warning("旧版渲染页无法复核，保留混合输入检查")
        return set()


def _record_legacy_layout(
    directory: Path, base: str, word: str, result: PdfRenderResult,
) -> None:
    """单册与多册切换时给另一处旧清单补记派生页，不能据此命中缓存或证明原件。"""
    marker = directory / _SENTINEL_NAME
    if marker.is_symlink() or not marker.is_file():
        return
    saved = _legacy_manifest(directory)
    if saved is None or saved.name_prefix != base:
        return
    known = _legacy_pages(
        directory, saved, base, word, result.pdf_sha256,
        result.source_pages, dict(result.pages),
    )
    if known and saved == _legacy_manifest(directory):
        _publish_manifest(directory, RenderManifest(**saved.model_dump(), pages=known))


PreviewPages: TypeAlias = dict[Path, dict[str, str] | None]


def preview_digest(path: Path, current: PreviewPages | None) -> str | None:
    """只使用任务自身的渲染结果，重新渲染会改变输入树的清单。"""
    pages = current.get(path.parent) if current else None
    return pages.get(preview_key(path.name)) if pages else None


def hidden_render_image(
    path: Path, current: PreviewPages | None,
    manifests: dict[Path, RenderManifest | None],
) -> bool:
    """已登记的页名须匹配交付版本，其他位置只排除可核实的历史派生图。"""
    if not re.fullmatch(r".*(?:slide|page)_\d+\.png", path.name):
        return False
    expected = preview_digest(path, current)
    if expected is not None:
        try:
            return path.is_symlink() or _file_sha256(path) != expected
        except OSError:
            return True
    directory = path.parent
    if directory not in manifests:
        manifests[directory] = _manifest(directory)
    saved = manifests[directory]
    if saved is None:
        return False
    active = current is None or (directory in current and current[directory] is None)
    if active and path.name not in saved.previous_pages:
        return False
    sha = _known_page(path, saved)
    return sha is not None and (not active or saved.pages.get(path.name) != sha)


def _input_prefix(
    directory: Path, prefix: str, word: str, previous: RenderManifest | None,
) -> str:
    """输入目录没有专用缓存边界。只可覆盖历史渲染记录与当前摘要都匹配的页。"""
    pattern = re.compile(
        rf"({re.escape(prefix)}(?:_\d+_)?){re.escape(word)}_\d+\.png", re.I,
    )
    occupied: set[str] = set()
    for path in directory.iterdir():
        match = pattern.fullmatch(path.name)
        if not match:
            continue
        if _known_page(path, previous):
            continue
        occupied.add(match[1].casefold())
    candidate, suffix = prefix, 2
    while candidate.casefold() in occupied:
        candidate, suffix = f"{prefix}_{suffix}_", suffix + 1
    return candidate


def _render_target(
    previous: RenderManifest | None, directory: Path, digest: str,
    cfg: PdfRenderConfig, prefix: str, word: str, preserve_inputs: bool,
) -> tuple[str, RenderManifest | None]:
    """完整缓存直接复用。输入树内重绘前检查占名，改名前缀也可再次命中。"""
    candidate = prefix
    if preserve_inputs and previous and _valid_prefix(prefix, previous.name_prefix):
        candidate = previous.name_prefix
    cached = _read_sentinel(previous, directory, digest, cfg, candidate, word)
    if cached is not None or not preserve_inputs:
        return candidate, cached
    if word == "slide" and previous is None:
        old = _legacy_manifest(directory)
        if old and old.name_prefix == prefix and old.matches_naming(word):
            # 直解析页标固定。先渲染到暂存区，已有页必须核对相同后原地保留。
            return prefix, None
    return _input_prefix(directory, prefix, word, previous), None


def render_pdf_to_dir(
    pdf_path: Path,
    out_dir: Path,
    *,
    cfg: PdfRenderConfig,
    name_prefix: str = "",
    page_word: str = "page",
    cancelled: Event | None = None,
    preserve_inputs: bool = False,
    alternate_dir: Path | None = None,
) -> PdfRenderResult:
    """把单个 PDF 逐页渲染成 RGB PNG 落 ``out_dir``，返回成功/预期页数（#96）。

    幂等（sentinel 命中跳过）+ 坏页鲁棒（单页失败跳过）+ 超长截断 + 超大降采样。
    加密 / 损坏 PDF 的 ``PdfDocument`` 构造异常**不在此捕获**，由调用方转
    ``PipelineResult.error``（单 PDF 失败不影响同任务其他 PDF）。
    ``rendered < expected`` = 部分缺页，调用方据此挂软降级 warning。

    ``page_word`` 决定输出文件名中「页」的词：PDF 用默认 ``page`` →
    ``{prefix}page_{N}.png``；PPTX 幻灯片预览复用本函数并传 ``slide`` →
    ``{prefix}slide_{N}.png``，与幻灯片 page marker 对齐。
    """
    def check_cancelled() -> None:
        if cancelled is not None and cancelled.is_set():
            raise CancelledError

    with _PDFIUM_LOCK:
        result = _render_pdf(
            pdf_path, out_dir, cfg, name_prefix, page_word,
            preserve_inputs, check_cancelled,
        )
        if alternate_dir is not None:
            check_cancelled()
            root = alternate_dir if alternate_dir == out_dir.parent else out_dir
            if _input_layout(root, alternate_dir, name_prefix.removesuffix("_")):
                _record_legacy_layout(alternate_dir, name_prefix, page_word, result)
        return result


def _render_pdf(
    pdf_path: Path, out_dir: Path, cfg: PdfRenderConfig, name_prefix: str,
    page_word: str, preserve_inputs: bool, check_cancelled: Callable[[], None],
) -> PdfRenderResult:
    check_cancelled()
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = _file_sha256(pdf_path)
    check_cancelled()

    previous = _manifest(out_dir)
    base = name_prefix
    name_prefix, cached = _render_target(
        previous, out_dir, digest, cfg, name_prefix, page_word, preserve_inputs,
    )
    if cached is not None:
        logger.info(
            "PDF 渲染幂等命中，跳过: %s (%d 页)", pdf_path.name, cached.rendered,
        )
        # 命中即上次渲染完整（_read_sentinel 仅在 rendered==expected 时命中），
        # 故 expected == rendered，无缺页。
        return _result(
            digest, cached.expected_pages, cached.source_pages, cached.pages,
            cached.previous_pages,
        )

    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".render-") as tmp:
        staging = Path(tmp)
        with tempfile.TemporaryDirectory(prefix="docrestore-pdf-") as local:
            snapshot = copy_render_source(
                pdf_path, Path(local), digest, check_cancelled,
            )
            source_pages, pages = _rasterize(
                snapshot, out_dir, cfg, name_prefix, page_word,
                staging, check_cancelled,
            )
        check_cancelled()
        if _file_sha256(pdf_path) != digest:
            raise ValueError("PDF 在渲染期间发生变化")
        limit = min(source_pages, cfg.max_pages)
        history = (
            _previous_pages(out_dir, previous, page_word) if previous
            else _legacy_pages(
                out_dir, _legacy_manifest(out_dir) if preserve_inputs else None,
                base, page_word, digest, source_pages, pages,
            )
        )
        if preserve_inputs and any(
            name not in history and os.path.lexists(out_dir / name) for name in pages
        ):
            raise ValueError("PDF 渲染页名已被其他文件占用")
        check_cancelled()
        # 先登记再替换，避免中途失败留下无法证明来源的散页。
        _write_sentinel(
            out_dir, digest, source_pages=source_pages, pages=pages,
            previous=previous, previous_pages=history,
            expected_pages=limit, width=max(cfg.zero_pad, len(str(limit))), cfg=cfg,
            name_prefix=name_prefix, page_word=page_word,
        )
        for name, sha in pages.items():
            target = out_dir / name
            if preserve_inputs and os.path.lexists(target):
                if previous is None and history.get(name) == sha:
                    if not target.is_symlink() and _file_sha256(target) == sha:
                        continue
                    raise ValueError("历史预览在重绘期间发生变化")
                if not _known_page(target, previous):
                    raise ValueError("PDF 渲染页名已被其他文件占用")
            (staging / Path(name).stem).replace(target)
        return _result(digest, limit, source_pages, pages, history)


def _rasterize(
    pdf_path: Path, out_dir: Path, cfg: PdfRenderConfig, name_prefix: str,
    page_word: str, staging: Path, check_cancelled: Callable[[], None],
) -> tuple[int, dict[str, str]]:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_path))
    pages: dict[str, str] = {}
    try:
        source_pages = len(doc)
        limit = min(source_pages, cfg.max_pages)
        if source_pages > cfg.max_pages:
            logger.warning(
                "PDF 页数 %d 超上限 %d，截断渲染前 %d 页: %s",
                source_pages, cfg.max_pages, limit, pdf_path.name,
            )
        width = max(cfg.zero_pad, len(str(limit)))
        scale = cfg.dpi / 72.0
        for i in range(limit):
            check_cancelled()
            try:
                raw = doc[i].render(scale=scale).to_pil()
                image = _to_rgb_bounded(raw, cfg.max_long_side)
                check_cancelled()
                dst = out_dir / f"{name_prefix}{page_word}_{i + 1:0{width}d}.png"
                pages[dst.name] = _save_pdf_page(image, dst, staging / dst.stem)
            except (pdfium.PdfiumError, OSError, ValueError, RuntimeError) as exc:
                # RecursionError/NotImplementedError 是 RuntimeError 子类、属编程 bug，
                # 先判子类上抛，勿被当"坏页"吞掉长期掩盖（否则真 bug 伪装成坏页跳过）。
                if isinstance(exc, (RecursionError, NotImplementedError)):
                    raise
                # 只吞渲染/图像 IO 异常（坏页、不可保存）：坏页跳过而非炸整篇。
                # RuntimeError 覆盖 pdfium 绑定层对个别坏页抛的非 PdfiumError 通用异常
                # （否则单坏页会漏出、被调用方当整篇失败，丢掉其余好页）。
                # AttributeError/TypeError/NameError 等编程 bug、以及 MemoryError 等
                # 系统级异常不在此列，照常向上抛（前者避免被当"坏页"长期掩盖，后者
                # 进程状态已不可信、不宜逐页吞）。
                logger.warning(
                    "PDF 第 %d 页渲染失败，跳过: %s",
                    i + 1, pdf_path.name, exc_info=True,
                )
        rendered = len(pages)
        if rendered < limit:
            logger.warning(
                "PDF 渲染不完整：%d/%d 页成功，其余坏页已跳过；本次不计为完成态，"
                "重跑将重试缺页: %s",
                rendered, limit, pdf_path.name,
            )
    finally:
        doc.close()
    return source_pages, pages
