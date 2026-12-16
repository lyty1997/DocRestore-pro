# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""OCR 缓存与交付共用的裁图核验。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from docrestore.output.markdown_refs import rendered_images


def worker_crops(value: object) -> dict[str, str]:
    """缺少裁图证据的响应不能授权从磁盘任意补图。"""
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}


def crop_bytes(directory: Path, name: str, expected: str) -> bytes | None:
    """只接受本页 images 目录内与本轮摘要匹配的普通文件。"""
    if not re.fullmatch(r"images/[\w-]+\.\w+", name):
        return None
    path = directory / name
    try:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return None
        data = path.read_bytes()
        return data if data and hashlib.sha256(data).hexdigest() == expected else None
    except OSError:
        return None


def valid_crops(directory: Path, markdown: str, digests: dict[str, str]) -> bool:
    """缓存中正文引用的每张插图必须都有本版的文件依据。"""
    return (
        all(src in digests for _, src in rendered_images(markdown))
        and all(crop_bytes(directory, name, sha) is not None
                for name, sha in digests.items())
    )
