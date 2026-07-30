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
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""测试用 PPTX fixture 构造：用 python-pptx 生成最小演示稿。"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw


def _load_pptx_helpers() -> tuple[Any, Any]:
    """懒加载 python-pptx；缺依赖时跳过相关测试。

    python-pptx 无类型存根，构造器 / 单位函数按 ``Any`` 返回（否则 mypy 视为
    ``object`` 不可调用）；仅测试 fixture 使用。
    """
    try:
        from pptx import Presentation
        from pptx.util import Inches
    except ImportError:
        pytest.skip("python-pptx is required for PPTX fixture tests")
    return Presentation, Inches


def make_pptx(path: Path, slide_labels: list[str]) -> None:
    """生成只含标题 + 正文的多页 PPTX，正文从输入标签派生。"""
    presentation_ctor, inches = _load_pptx_helpers()
    prs = presentation_ctor()
    blank = prs.slide_layouts[6]
    for label in slide_labels:
        slide = prs.slides.add_slide(blank)
        title = slide.shapes.add_textbox(
            inches(0.5), inches(0.3), inches(8.0), inches(0.7),
        )
        title.text_frame.text = label
        body = slide.shapes.add_textbox(
            inches(0.8), inches(1.3), inches(8.0), inches(1.2),
        )
        body.text_frame.text = f"正文 {label}"
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(path)


def make_rich_pptx(path: Path) -> None:
    """生成含标题、正文、表格和图片的单页 PPTX。"""
    presentation_ctor, inches = _load_pptx_helpers()
    prs = presentation_ctor()
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    title = slide.shapes.add_textbox(
        inches(0.5), inches(0.3), inches(8.0), inches(0.7),
    )
    title.text_frame.text = "Intro"

    body = slide.shapes.add_textbox(
        inches(0.8), inches(1.1), inches(8.0), inches(1.0),
    )
    body.text_frame.text = "First body line"
    para = body.text_frame.add_paragraph()
    para.text = "Nested point"
    para.level = 1

    table = slide.shapes.add_table(
        2, 2, inches(0.8), inches(2.4), inches(4.0), inches(1.1),
    ).table
    table.cell(0, 0).text = "Name"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Alpha"
    table.cell(1, 1).text = "42"

    image_path = path.with_suffix(".fixture.png")
    image = Image.new("RGB", (96, 64), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((8, 8, 88, 56), outline="black", width=2)
    draw.text((20, 24), "fig", fill="black")
    image.save(image_path)
    slide.shapes.add_picture(
        str(image_path), inches(5.3), inches(2.3), width=inches(2.0),
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(path)
    with suppress(OSError):
        image_path.unlink()
