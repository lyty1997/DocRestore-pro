# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""PPTX 幻灯片预览渲染：soffice 转 PDF → pdfium 逐页 PNG。

见 docs/zh/pptx-input.md §8。
内容抽取仍由 ``render.pptx`` 的 python-pptx 负责；本模块只为左侧「原文件」预览生成
每页幻灯片的真实渲染图，与 PDF 逐页 PNG 落 image_dir 的做法一致（复用
``render_pdf_to_dir``，只是 ``page_word="slide"``）。soffice 不可用 / 转换失败时抛
:class:`PptxSlideRenderUnavailable`，由调用方 fail-closed 降级（挂软提示，不阻断
Markdown 产出）。
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from docrestore.pipeline.render.pdf import (
    PdfRenderResult, copy_render_source, render_pdf_to_dir,
)

if TYPE_CHECKING:
    from docrestore.pipeline.config import PdfRenderConfig

logger = logging.getLogger(__name__)

#: LibreOffice 二进制候选名（不同发行版命名不一）。
_SOFFICE_CANDIDATES: tuple[str, ...] = ("soffice", "libreoffice")
#: 单个 PPTX → PDF 转换的墙钟超时（秒）。soffice 冷启动 + 复杂版式偏慢，给足余量。
_CONVERT_TIMEOUT_S = 180.0


class PptxSlideRenderUnavailable(RuntimeError):
    """soffice 不可用或转换失败：调用方据此 fail-closed 降级（软提示，不阻断产出）。"""


def soffice_available() -> bool:
    """本机是否可用 LibreOffice（供调用方提前判断是否值得尝试渲染）。"""
    return _find_soffice() is not None


def _find_soffice() -> str | None:
    """定位 soffice / libreoffice 二进制；都不存在返回 None。"""
    for name in _SOFFICE_CANDIDATES:
        path = shutil.which(name)
        if path is not None:
            return path
    return None


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """超时后强杀子进程组，回退杀直接子进程。

    soffice 会 fork ``soffice.bin``，只杀直接子进程会留孤儿，故 killpg 杀整组。
    """
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    proc.kill()


def _convert_pptx_to_pdf(soffice: str, pptx_path: Path, work_dir: Path) -> Path:
    """soffice headless 把 pptx 转成 pdf 落 ``work_dir``，返回 pdf 路径。

    子进程纪律对齐 ``run_export_command``：
    - 唯一 ``-env:UserInstallation`` 临时 profile，避开 LibreOffice 单实例锁；
    - ``start_new_session`` 独占进程组，超时 ``killpg`` + 二次回收避免僵尸；
    - 捕获 stderr 进日志，不 ``shell=True``。
    任何失败统一抛 :class:`PptxSlideRenderUnavailable`。
    """
    profile = work_dir / "lo_profile"
    cmd = [
        soffice,
        "--headless",
        "--norestore",
        "--nolockcheck",
        f"-env:UserInstallation=file://{profile}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(work_dir),
        str(pptx_path),
    ]
    try:
        with subprocess.Popen(  # noqa: S603 — cmd 由本模块固定构造，无 shell
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as proc:
            try:
                _, stderr = proc.communicate(timeout=_CONVERT_TIMEOUT_S)
            except subprocess.TimeoutExpired as exc:
                _kill_group(proc)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.communicate(timeout=10)
                msg = f"soffice 转换超时 >{_CONVERT_TIMEOUT_S:.0f}s: {pptx_path.name}"
                raise PptxSlideRenderUnavailable(msg) from exc
            if proc.returncode != 0:
                detail = (stderr or b"").decode("utf-8", "replace").strip()
                msg = (
                    f"soffice 转换失败（exit {proc.returncode}）: "
                    f"{detail[:300] or pptx_path.name}"
                )
                raise PptxSlideRenderUnavailable(msg)
    except FileNotFoundError as exc:  # 二进制在 which 之后被移走
        msg = f"soffice 不可执行: {exc}"
        raise PptxSlideRenderUnavailable(msg) from exc
    except OSError as exc:
        msg = f"soffice 启动失败: {exc}"
        raise PptxSlideRenderUnavailable(msg) from exc

    return _locate_converted_pdf(pptx_path, work_dir)


def _locate_converted_pdf(pptx_path: Path, work_dir: Path) -> Path:
    """定位 soffice 产出的 PDF：优先按输入 stem，兜底取 work_dir 下唯一 ``*.pdf``。"""
    expected = work_dir / f"{pptx_path.stem}.pdf"
    if expected.is_file():
        return expected
    pdfs = sorted(work_dir.glob("*.pdf"))
    if len(pdfs) == 1:
        return pdfs[0]
    msg = f"soffice 未产出可识别的 PDF: {pptx_path.name}"
    raise PptxSlideRenderUnavailable(msg)


def render_pptx_to_dir(
    pptx_path: Path,
    out_dir: Path,
    *,
    cfg: PdfRenderConfig,
    name_prefix: str = "",
    source_sha256: str | None = None,
    alternate_dir: Path | None = None,
) -> PdfRenderResult:
    """把单个 PPTX 每页幻灯片渲染成 PNG 落 ``out_dir``（``{prefix}slide_{N}.png``）。

    soffice 不可用 / 转换失败 → :class:`PptxSlideRenderUnavailable`（调用方 fail-closed
    降级）。栅格化复用 :func:`render_pdf_to_dir`（含幂等、坏页跳过、尺寸上限）。
    转换在独立临时目录进行，中间 PDF 与 LibreOffice profile 用完即删。
    """
    soffice = _find_soffice()
    if soffice is None:
        msg = "未找到 LibreOffice（soffice / libreoffice），无法渲染幻灯片预览"
        raise PptxSlideRenderUnavailable(msg)

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pptx_slides_") as tmp:
        source = copy_render_source(pptx_path, Path(tmp), source_sha256)
        pdf = _convert_pptx_to_pdf(soffice, source, Path(tmp))
        result = render_pdf_to_dir(
            pdf, out_dir, cfg=cfg.model_copy(update={"zero_pad": 4}),
            name_prefix=name_prefix, page_word="slide", preserve_inputs=True,
            alternate_dir=alternate_dir,
        )
    logger.info(
        "PPTX 幻灯片渲染完成: %s → %d/%d 页",
        pptx_path.name, result.rendered, result.expected,
    )
    return result
