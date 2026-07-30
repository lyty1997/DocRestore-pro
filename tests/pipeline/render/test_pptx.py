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

"""PPTX 输入直解析单元测试。"""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME
from docrestore.pipeline.render import (
    PptxIngestUnavailable,
    pptx_to_markdown,
    safe_pptx_stem,
)
from tests.support.pptx_fixtures import make_rich_pptx


def test_safe_pptx_stem_sanitizes() -> None:
    """PPTX stem 净化为可用目录名，空值回退固定名。"""
    assert safe_pptx_stem("../坏 deck 01.pptx") == "坏_deck_01"
    assert safe_pptx_stem("...") == "pptx"


def test_pptx_to_markdown_extracts_text_table_and_picture(tmp_path: Path) -> None:
    """最小富 PPTX → document.md + anchored sidecar + images/。"""
    src = tmp_path / "deck.pptx"
    out_dir = tmp_path / "out"
    make_rich_pptx(src)

    result = pptx_to_markdown(src, out_dir)

    assert result.output_path == out_dir / "document.md"
    assert result.title == "Intro"
    assert "<!-- page: deck_slide_0001.png -->" in result.markdown
    assert "# Intro" in result.markdown
    assert "First body line" in result.markdown
    assert "- Nested point" in result.markdown
    assert "<table>" in result.markdown
    assert "<td>Alpha</td>" in result.markdown
    images = list((out_dir / "images").glob("deck_slide_0001_image_01.*"))
    assert len(images) == 1
    assert f"images/{images[0].name}" in result.markdown

    clean = result.output_path.read_text(encoding="utf-8")
    assert "<!-- page:" not in clean
    anchored = (out_dir / ANCHORED_DOCUMENT_FILENAME).read_text(encoding="utf-8")
    assert anchored == result.markdown


def test_missing_python_pptx_is_actionable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """缺 python-pptx 时抛可操作错误，而不是 ImportError 泄漏。"""
    real_import = builtins.__import__

    def fake_import(
        name: str,
        globals_: dict[str, object] | None = None,
        locals_: dict[str, object] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> object:
        if name == "pptx":
            raise ImportError("blocked by test")
        return real_import(name, globals_, locals_, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(PptxIngestUnavailable) as exc_info:
        pptx_to_markdown(tmp_path / "missing.pptx", tmp_path / "out")
    assert "python-pptx" in str(exc_info.value)
