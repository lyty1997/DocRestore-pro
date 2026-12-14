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
import uuid
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, NamedTuple

from PIL import Image
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from docrestore.pipeline.config import PdfRenderConfig

logger = logging.getLogger(__name__)

#: 渲染完成标记文件名（落目标目录）：既做渲染幂等短路，也标识"该目录来自 PDF 渲染"
_SENTINEL_NAME = ".render_done.json"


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


class RenderManifest(BaseModel):
    """逐页核对实际写出的 PNG。坏页不会占位，磁盘上的旧页不参加本轮。"""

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
    pages: dict[str, str]
    previous_pages: dict[str, str] = Field(default_factory=dict)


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
        if saved is None:
            return None
        limit = min(saved.source_pages, cfg.max_pages)
        if (saved.pdf_sha256 != digest or saved.name_prefix != prefix
                or saved.dpi != cfg.dpi or saved.max_long_side != cfg.max_long_side
                or saved.pdfium != _pdfium_version()
                or saved.rendered != limit or saved.expected_pages != limit
                or len(saved.pages) != limit):
            return None
        width = max(cfg.zero_pad, len(str(limit)))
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
    （PDF=``page``、PPTX 幻灯片=``slide``），只影响 naming 记录，不改判定逻辑。
    """
    payload = RenderManifest(
        pdf_sha256=digest, source_pages=source_pages, rendered=len(pages),
        pages=pages, expected_pages=expected_pages,
        previous_pages=previous_pages,
        dpi=cfg.dpi, max_long_side=cfg.max_long_side, width=width,
        name_prefix=name_prefix, naming=f"{name_prefix}{page_word}_{{N:0{width}d}}.png",
        pdfium=_pdfium_version(),
    )
    (out_dir / _SENTINEL_NAME).write_text(
        payload.model_dump_json(indent=2), encoding="utf-8",
    )


def _to_rgb_bounded(image: Image.Image, max_long_side: int) -> Image.Image:
    """转 RGB + 超长边按比例降采样（防超大幅面页撑爆 OCR 引擎图像阈值）。"""
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    long_side = max(rgb.size)
    if long_side > max_long_side:
        ratio = max_long_side / long_side
        new_size = (round(rgb.size[0] * ratio), round(rgb.size[1] * ratio))
        rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)
    return rgb


def _save_pdf_page(image: Image.Image, target: Path, cancelled: Event | None) -> str:
    """在同目录编码整页，记录本轮字节的摘要后原子发布。"""
    temporary = target.with_name(f".render-{uuid.uuid4().hex}.tmp")
    try:
        mode = target.lstat().st_mode & 0o666
    except FileNotFoundError:
        mode = 0o666
    # 临时页遵从 umask，重渲染已有受限页也不能扩大其读取权限。
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            image.save(stream, format="PNG")
        digest = _file_sha256(temporary)
        if cancelled is not None and cancelled.is_set():
            raise CancelledError
        temporary.replace(target)
        return digest
    finally:
        temporary.unlink(missing_ok=True)


class PdfRenderResult(NamedTuple):
    """单 PDF 渲染结果（#96）：``expected - rendered`` 即坏页跳过的缺页数。"""

    rendered: int
    expected: int
    pdf_sha256: str = ""
    pages: tuple[tuple[str, str], ...] = ()
    source_pages: int = 0
    previous_pages: tuple[tuple[str, str], ...] = ()


def _previous_pages(
    directory: Path, previous: RenderManifest | None, pages: dict[str, str], word: str,
) -> dict[str, str]:
    """只登记仍在磁盘的已知派生页。选图时再复核字节，包括缓存命中。"""
    if previous is None:
        return {}
    known = previous.previous_pages | previous.pages
    pattern = re.compile(rf".*{re.escape(word)}_\d+\.png")
    return {
        p.name: known[p.name] for p in directory.iterdir()
        if p.name not in pages and p.name in known
        and pattern.fullmatch(p.name)
        and not p.is_symlink() and p.is_file() and _file_sha256(p) == known[p.name]
    }


def verified_slide_images(directory: Path) -> set[str]:
    """只有能核实来源的预览图才可在续跑时被忽略或重绘。"""
    return set(_previous_pages(directory, _manifest(directory), {}, "slide"))


def _input_prefix(
    directory: Path, prefix: str, word: str, previous: RenderManifest | None,
) -> str:
    """输入目录没有专用缓存边界。只可覆盖历史渲染记录与当前摘要都匹配的页。"""
    known = previous.previous_pages | previous.pages if previous else {}
    pattern = re.compile(
        rf"({re.escape(prefix)}(?:_\d+_)?){re.escape(word)}_\d+\.png", re.I,
    )
    occupied: set[str] = set()
    for path in directory.iterdir():
        match = pattern.fullmatch(path.name)
        if not match:
            continue
        if (path.name in known and not path.is_symlink() and path.is_file()
                and _file_sha256(path) == known[path.name]):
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
    cached = _read_sentinel(previous, directory, digest, cfg, prefix, word)
    if cached is None and preserve_inputs:
        chosen = _input_prefix(directory, prefix, word, previous)
        if chosen != prefix:
            return chosen, _read_sentinel(
                previous, directory, digest, cfg, chosen, word,
            )
    return prefix, cached


def render_pdf_to_dir(
    pdf_path: Path,
    out_dir: Path,
    *,
    cfg: PdfRenderConfig,
    name_prefix: str = "",
    page_word: str = "page",
    cancelled: Event | None = None,
    preserve_inputs: bool = False,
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
    import pypdfium2 as pdfium

    def check_cancelled() -> None:
        if cancelled is not None and cancelled.is_set():
            raise CancelledError

    check_cancelled()
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = _file_sha256(pdf_path)
    check_cancelled()

    previous = _manifest(out_dir)
    name_prefix, cached = _render_target(
        previous, out_dir, digest, cfg, name_prefix, page_word, preserve_inputs,
    )
    if cached is not None:
        logger.info(
            "PDF 渲染幂等命中，跳过: %s (%d 页)", pdf_path.name, cached.rendered,
        )
        # 命中即上次渲染完整（_read_sentinel 仅在 rendered==expected 时命中），
        # 故 expected == rendered，无缺页。
        return PdfRenderResult(
            cached.rendered, cached.expected_pages, digest,
            tuple(cached.pages.items()), cached.source_pages,
            tuple(cached.previous_pages.items()),
        )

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
                pages[dst.name] = _save_pdf_page(image, dst, cancelled)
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

    check_cancelled()
    if _file_sha256(pdf_path) != digest:
        raise ValueError("PDF 在渲染期间发生变化")
    history = _previous_pages(out_dir, previous, pages, page_word)
    _write_sentinel(
        out_dir, digest, source_pages=source_pages, pages=pages,
        previous_pages=history,
        expected_pages=limit, width=width, cfg=cfg, name_prefix=name_prefix,
        page_word=page_word,
    )
    return PdfRenderResult(
        rendered, limit, digest, tuple(pages.items()), source_pages,
        tuple(history.items()),
    )
