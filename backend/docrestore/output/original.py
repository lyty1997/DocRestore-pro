# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""将直接解析或渲染时的输入版本绑定到同次交付的两份 Markdown。"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME

ORIGINAL_FILENAME = ".original.json"


class OriginalBinding(BaseModel):
    # 第 2 版 PDF 绑定由核对实际 OCR 输入后的转换签发。PPTX 直接解析，沿用第 1 版。
    version: Literal[1, 2]
    kind: Literal["pdf", "pptx"]
    original: str
    body: str
    anchored: str
    pages: dict[str, str] | None = None


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bind_original(
    directory: Path, kind: Literal["pdf", "pptx"], original: str,
    *, pages: dict[str, str] | None = None,
) -> None:
    """摘要取自转换输入，不能等到暂存时再从原路径补算。"""
    binding = OriginalBinding(
        version=2 if kind == "pdf" else 1, kind=kind, original=original, pages=pages,
        body=_digest(directory / "document.md"),
        anchored=_digest(directory / ANCHORED_DOCUMENT_FILENAME),
    )
    # 同目录替换，不能沿旧链接写入，也不能让读取方见到半份清单。
    fd, name = tempfile.mkstemp(dir=directory, prefix=".original-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(binding.model_dump_json().encode())
        os.replace(name, directory / ORIGINAL_FILENAME)
    finally:
        Path(name).unlink(missing_ok=True)
