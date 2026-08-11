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

"""PPTX 幻灯片预览渲染（soffice → pdfium）单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.pipeline.config import PdfRenderConfig
from docrestore.pipeline.render import (
    PptxSlideRenderUnavailable,
    pptx_slides,
    render_pptx_to_dir,
    soffice_available,
)
from tests.support.pptx_fixtures import make_pptx


@pytest.mark.skipif(
    not soffice_available(), reason="需要 LibreOffice/soffice 渲染幻灯片",
)
def test_render_pptx_to_dir_produces_slide_pngs(tmp_path: Path) -> None:
    """soffice 可用时逐页渲染出 {stem}_slide_NNNN.png（与 page marker 对齐）。"""
    pptx = tmp_path / "deck.pptx"
    make_pptx(pptx, ["one", "two", "three"])
    out = tmp_path / "slides"

    result = render_pptx_to_dir(
        pptx, out, cfg=PdfRenderConfig(), name_prefix="deck_",
    )

    assert result.rendered == 3
    assert result.expected == 3
    for idx in range(1, 4):
        assert (out / f"deck_slide_{idx:04d}.png").is_file()
    # 只产幻灯片渲染图，不夹带 page_ 命名（page_word 生效）
    assert not list(out.glob("*_page_*.png"))


def test_render_pptx_unavailable_when_soffice_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """soffice 不可用 → PptxSlideRenderUnavailable（调用方据此 fail-closed 降级）。"""
    monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: None)

    with pytest.raises(PptxSlideRenderUnavailable):
        render_pptx_to_dir(
            tmp_path / "missing.pptx",
            tmp_path / "slides",
            cfg=PdfRenderConfig(),
            name_prefix="deck_",
        )


def test_render_pptx_unavailable_when_convert_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """soffice 存在但转换未产出 PDF → PptxSlideRenderUnavailable（不静默成功）。"""
    monkeypatch.setattr(pptx_slides, "_find_soffice", lambda: "/bin/true")
    pptx = tmp_path / "deck.pptx"
    pptx.write_bytes(b"not a real pptx")

    # /bin/true 退出码 0 但不产 PDF；_locate_converted_pdf 找不到 → 抛降级异常
    with pytest.raises(PptxSlideRenderUnavailable):
        render_pptx_to_dir(
            pptx, tmp_path / "slides", cfg=PdfRenderConfig(), name_prefix="deck_",
        )
