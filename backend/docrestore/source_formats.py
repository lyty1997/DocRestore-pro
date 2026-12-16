# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""上传、服务器选图、手动框选与 OCR 共用的照片格式。"""

import hashlib
from pathlib import Path

from PIL import Image

PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"})


def preview_key(name: str) -> str:
    """按分册内实际页名核对登记，不向任务库写入文件名明文。"""
    return hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()


def is_page_filename(name: str) -> bool:
    """页标识必须是一个文件名；文件名中间的连续点属于原名。"""
    return bool(
        name and name not in {".", ".."} and "/" not in name
        and "\\" not in name and "\x00" not in name
    )


def scan_images(image_dir: Path) -> list[Path]:
    """按稳定页序列出直接位于该目录的所有支持照片。"""
    return sorted(
        path for path in image_dir.iterdir()
        if path.suffix.lower() in PHOTO_SUFFIXES and path.is_file()
    )


def validate_single_page_images(images: list[Path]) -> None:
    """一个输入文件对应一页；多帧 TIFF 必须先拆页，不能静默丢帧。"""
    for path in images:
        if len(path.name.splitlines()) != 1 or "-->" in path.name:
            raise ValueError("页标文件名含换行或注释结束符，请更名后重试")
        if path.suffix.lower() not in {".tif", ".tiff"}:
            continue
        try:
            with Image.open(path) as image:
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("单个 TIFF 含多页，请先拆为逐页图片以保留全部页面")
        except OSError as exc:
            raise ValueError("无法读取 TIFF 页数，请检查输入图片") from exc
