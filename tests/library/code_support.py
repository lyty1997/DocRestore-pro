# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""合成代码批次，根与两份子文档各用同名相对路径，走正式渲染入口。"""

from pathlib import Path

from docrestore.models import PipelineResult, PipelineWarning
from docrestore.output.code_layout_sidecar import build_code_layout, write_code_layout
from docrestore.output.code_renderer import render_code_files
from docrestore.processing.code_assembly import CodeColumn, CodeLine
from docrestore.processing.code_file_grouping import PageColumn, SourceFile
from docrestore.processing.ide_meta_extract import IDEMeta

from .task_support import Delivered, fixture_task


def _column(name: str, rows: list[str]) -> PageColumn:
    return PageColumn(
        name, 0, IDEMeta(column_index=0), CodeColumn(
            column_index=0, bbox=(0, 0, 100, 100), code_text="\n".join(rows),
            lines=[
                CodeLine(line_no=i + 5, text=row, indent=0,
                         bbox=(1, 1 + 12 * i, 60, 12 + 12 * i))
                for i, row in enumerate(rows)
            ], char_width=10, avg_line_height=12,
        ),
    )


async def code_task(tmp_path: Path, *, missing_winner: bool = False) -> Delivered:
    fx = fixture_task(tmp_path)
    fx.task.results = []
    for sub in ("", "left", "right"):
        directory = fx.sample.result.parent / sub
        name = sub or "root"
        rows = [name, "changed", "", "end"]
        column = _column(name, rows)
        if missing_winner:
            column.column.lines[0].bbox = None
        source = SourceFile(
            "src/m.py", "m.py", "python", [column, _column("alt", [name + "2"])],
            "\n".join(rows), len(rows), (5, 8), line_provenance={5: name},
            line_selection={5: (column, 0)}, refined_line_map=[5, None, 7, 8],
        )
        result = await render_code_files([source], directory)
        layout = build_code_layout([source])
        assert layout is not None
        write_code_layout(directory, layout)
        fx.task.results.append(PipelineResult(
            result.document_path, "", doc_dir=sub,
            warnings=[PipelineWarning("code_files_summary", {"files": 1})],
        ))
    return fx
