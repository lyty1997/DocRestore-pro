# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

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

"""用 pandoc、KaTeX 和 WeasyPrint 将 Markdown 排版为 PDF。

pandoc 保留公式与 HTML 表格，有公式时再经 KaTeX 预渲染。依赖探测和排版
都在子进程中完成，避免导入渲染库改变当前进程的 Pillow 截断图片处理。
依赖缺失时报告 ExportToolUnavailable。公式机制见 docs/zh/export-mode.md 第 7 节。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from docrestore.output.exporters.base import (
    ExportFailed,
    ExportToolUnavailable,
    pandoc_source,
    resolve_tool,
    run_export_command,
)
from docrestore.output.exporters.mathrender import (
    ensure_katex,
    has_math,
    katex_css_path,
    prerender_math,
)

#: pandoc 输入格式：GFM + 美元号 TeX 数学
_PANDOC_FROM = "gfm+tex_math_dollars"


def _run_weasyprint(*args: str) -> None:
    """复用导出进程的超时和资源限额，避免从文档目录查找 Python 模块。"""
    flag = "-I" if sys.flags.isolated else "-P"
    run_export_command(
        [sys.executable, flag, "-m", "weasyprint", *args],
        cwd=Path.cwd(), tool="weasyprint", fmt="pdf",
    )


def _ensure_weasyprint() -> None:
    """使用与排版相同的解释器核对包和系统库。"""
    try:
        _run_weasyprint("--version")
    except ExportFailed as exc:
        raise ExportToolUnavailable("weasyprint") from exc


class PdfExporter:
    """``document.md`` → PDF（pandoc HTML + weasyprint）。"""

    suffix = "pdf"
    tool = "weasyprint"

    def ensure_available(self) -> None:
        """pandoc 与 weasyprint 任一缺失 → fail-closed。"""
        if resolve_tool("pandoc") is None:
            raise ExportToolUnavailable("pandoc")
        _ensure_weasyprint()

    def export(
        self,
        doc_md: Path,
        assets_dir: Path,  # noqa: ARG002 — 图片走 base_url 解析相对引用
        out_path: Path,
    ) -> None:
        """md → HTML(pandoc) → PDF(weasyprint)。"""
        pandoc = resolve_tool("pandoc")
        if pandoc is None:
            raise ExportToolUnavailable("pandoc")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc_dir = doc_md.parent.resolve()

        # 中间 HTML 落系统临时目录（不污染 doc_dir / 不进 zip）；图片由 base_url 解析。
        with tempfile.TemporaryDirectory(prefix="pdf-export-") as tmp:
            html_path = Path(tmp) / "document.html"
            # pandoc --mathjax 保留 \(..\)/\[..\] 原始 TeX，供 KaTeX 预渲染。
            cmd = [
                pandoc, str(pandoc_source(doc_dir / doc_md.name, Path(tmp))),
                "-f", _PANDOC_FROM,
                "-t", "html5",
                "--mathjax",
                "--standalone",
                "-o", str(html_path),
            ]
            run_export_command(cmd, cwd=doc_dir, tool="pandoc", fmt=self.suffix)

            html_text = html_path.read_text(encoding="utf-8")
            options = ["--encoding", "utf-8", "--base-url", doc_dir.as_uri() + "/"]
            # 仅含公式的文档才需要 KaTeX/Node（无公式的纯文/表格文档不需）。
            if has_math(html_text):
                ensure_katex()
                html_path.write_text(prerender_math(html_text), encoding="utf-8")
                options.extend(["--stylesheet", str(katex_css_path().resolve())])
            try:
                _run_weasyprint(*options, str(html_path), str(out_path.resolve()))
            except ExportFailed:
                # 直接调用或探测后依赖消失时，仍按缺依赖报告。
                _ensure_weasyprint()
                raise
