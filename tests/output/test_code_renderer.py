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

"""代码渲染器单测（AGE-8 Phase 2.4）"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from docrestore.output.code_renderer import (
    CodeRenderResult,
    render_code_files,
)
from docrestore.processing.code_assembly import CodeColumn, CodeLine
from docrestore.processing.code_diagnostics import (
    CodeDiagnosticRunner,
    CommandRunResult,
)
from docrestore.processing.code_file_grouping import (
    PageColumn, SourceFile, group_into_files,
)
from docrestore.processing.ide_meta_extract import IDEMeta, PathCandidate


def _make_source(
    path: str,
    code_text: str = "int main() {}\n",
    *,
    language: str = "cpp",
    flags: list[str] | None = None,
    meta_flags: list[str] | None = None,
    column_flags: list[str] | None = None,
    page_stems: list[str] | None = None,
) -> SourceFile:
    pages = []
    for stem in page_stems or ["page1"]:
        meta = IDEMeta(
            column_index=0, filename=path.rsplit("/", 1)[-1],
            path=path, language=language,
            tab_readable=True, breadcrumb_readable=True,
            flags=meta_flags or [],
            path_confidence=0.91,
            path_candidates=[
                PathCandidate(
                    path=path,
                    filename=path.rsplit("/", 1)[-1],
                    language=language,
                    source="breadcrumb",
                    confidence=0.91,
                    raw_text=path.replace("/", " > "),
                )
            ],
        )
        col = CodeColumn(
            column_index=0, bbox=(0, 0, 1, 1),
            code_text=code_text,
            lines=[CodeLine(line_no=1, text=code_text.rstrip(), indent=0)],
            char_width=12.0, avg_line_height=30,
            flags=column_flags or [],
        )
        pages.append(PageColumn(
            page_stem=stem, column_index=0, meta=meta, column=col,
        ))
    return SourceFile(
        path=path,
        filename=path.rsplit("/", 1)[-1],
        language=language,
        pages=pages,
        merged_text=code_text.rstrip("\n"),
        line_count=code_text.count("\n") + 1,
        line_no_range=(1, code_text.count("\n") + 1),
        flags=flags or [],
    )


# ---------- 单元测试 ----------

@pytest.mark.asyncio
async def test_conflicting_lines_deliver_each_source_candidate(tmp_path: Path) -> None:
    """归并正文有选中值时，索引仍须交付每个未决候选和来源。"""
    path = "src/example.cc"
    first = _make_source(path, "int value = 10;", page_stems=["first"]).pages[0]
    second = _make_source(path, "int value = 11;", page_stems=["second"]).pages[0]
    first.column.lines[0].indent = 2
    second.column.lines[0].indent = 4
    sources = group_into_files([first, second])
    result = await render_code_files(sources, tmp_path)
    index = json.loads(result.index_path.read_text("utf-8"))
    conflicts = index[0]["line_conflicts"]
    assert len(conflicts) == 1
    assert conflicts[0]["line_no"] == 1
    assert {(item["page"], item["column"], item["text"])
            for item in conflicts[0]["alternatives"]} == {
        ("first", 0, "  int value = 10;"),
        ("second", 0, "    int value = 11;"),
    }
    assert sum(item["selected_by_merge"] for item in conflicts[0]["alternatives"]) == 1


@pytest.mark.asyncio
async def test_private_renderer_refuses_unchecked_conflict_candidates(
    tmp_path: Path,
) -> None:
    """调用者未完成候选检查时，私有渲染不能写入候选或源码。"""
    path = "src/example.cc"
    first = _make_source(path, "// Author: Cedar Ridge", page_stems=["first"]).pages[0]
    second = _make_source(path, "// Author: Maple Vale", page_stems=["second"]).pages[0]
    sources = group_into_files([first, second])
    with pytest.raises(ValueError, match="候选缺少已检查"):
        await render_code_files(sources, tmp_path, private=True)
    assert not (tmp_path / "files-index.json").exists()
    assert not (tmp_path / "document.md").exists()


@pytest.mark.asyncio
async def test_conflict_marks_only_actual_winner_for_repeated_line_on_one_page(
    tmp_path: Path,
) -> None:
    """同页重复行号时，来源页相同不能让两个不同候选都标为选中。"""
    path = "src/example.cc"
    first = _make_source(path, "minority", page_stems=["first"]).pages[0]
    first.column.lines.append(CodeLine(line_no=1, text="majority", indent=0))
    second = _make_source(path, "majority", page_stems=["second"]).pages[0]
    sources = group_into_files([first, second])
    result = await render_code_files(sources, tmp_path)
    index = json.loads(result.index_path.read_text("utf-8"))
    alternatives = index[0]["line_conflicts"][0]["alternatives"]
    selected = [item for item in alternatives if item["selected_by_merge"]]
    assert [(item["page"], item["text"]) for item in selected] == [
        ("first", "majority"),
    ]


@pytest.mark.asyncio
async def test_conflict_selection_survives_source_page_sort(tmp_path: Path) -> None:
    """归并按输入顺序平票，来源页按起始行排序后不得重选胜出者。"""
    path = "src/example.cc"
    first = _make_source(path, "winner", page_stems=["first"]).pages[0]
    second = _make_source(path, "earlier", page_stems=["second"]).pages[0]
    first.column.lines = [CodeLine(line_no=10, text="winner", indent=0)]
    second.column.lines = [
        CodeLine(line_no=1, text="earlier", indent=0),
        CodeLine(line_no=10, text="other", indent=0),
    ]
    sources = group_into_files([first, second])
    assert [page.page_stem for page in sources[0].pages] == ["second", "first"]
    result = await render_code_files(sources, tmp_path)
    index = json.loads(result.index_path.read_text("utf-8"))
    alternatives = index[0]["line_conflicts"][0]["alternatives"]
    assert [(item["page"], item["text"]) for item in alternatives
            if item["selected_by_merge"]] == [("first", "winner")]

class TestBasicRender:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("flag", "code"), [
        ("code.column_ocr.difference", "code.column_ocr.difference"),
        ("code.column_ocr.empty", "code.column_ocr.empty"),
        ("code.column_ocr.unavailable", "code.column_ocr.unavailable"),
        ("code.merge.line_disagreement=3", "code.merge.line_disagreement"),
        ("code.group.overlap_weak", "code.group.overlap_weak"),
        ("code.group.overlap_conflict", "code.group.overlap_conflict"),
        ("code.group.orphan_ambiguous", "code.group.orphan_ambiguous"),
        ("code.group.identity_unconfirmed", "code.group.identity_unconfirmed"),
        ("code.assembly.suspect_line_number=1", "code.assembly.suspect_line_number"),
    ])
    async def test_unresolved_source_risks_are_warnings_in_index(
        self, tmp_path: Path, flag: str, code: str,
    ) -> None:
        source = _make_source("src/foo.cc", flags=[flag])
        result = await render_code_files([source], tmp_path)
        entry = json.loads(result.index_path.read_text())[0]
        assert entry["quality"]["severity"] == "warn"
        assert code in entry["quality"]["risk_codes"]

    @pytest.mark.asyncio
    async def test_writes_files_and_index(self, tmp_path: Path) -> None:
        sources = [
            _make_source("app/core/widget/foo.cc", "// foo\nint x;\n"),
            _make_source(
                "app/core/widget/foo.h", "#pragma once\n",
                language="cpp",
            ),
            _make_source(
                "app/core/widget/BUILD.gn",
                'import("//build")\n', language="gn",
            ),
        ]
        result = await render_code_files(sources, tmp_path)
        assert isinstance(result, CodeRenderResult)
        assert (tmp_path / "files" / "app/core/widget/foo.cc").exists()
        assert (tmp_path / "files" / "app/core/widget/foo.h").exists()
        assert (tmp_path / "files" / "app/core/widget/BUILD.gn").exists()
        assert result.index_path.exists()
        assert result.document_path.exists()
        assert len(result.written_files) == 3

    @pytest.mark.asyncio
    async def test_index_fields_complete(self, tmp_path: Path) -> None:
        sources = [_make_source(
            "src/foo.cc", "int x;\n",
            page_stems=["page1", "page2"],
            flags=["code.grouping.merged_pages=2"],
        )]
        result = await render_code_files(sources, tmp_path)
        index = json.loads(result.index_path.read_text())
        assert len(index) == 1
        entry = index[0]
        assert entry["path"] == "src/foo.cc"
        assert entry["filename"] == "foo.cc"
        assert entry["language"] == "cpp"
        assert "page1.col0" in entry["source_pages"]
        assert "page2.col0" in entry["source_pages"]
        assert entry["source_page_ranges"] == [
            {"page": "page1.col0", "start_line": 1, "end_line": 1},
            {"page": "page2.col0", "start_line": 1, "end_line": 1},
        ]
        assert entry["source_page_count"] == 2
        assert entry["source_column_count"] == 2
        assert entry["path_confidence"] == 0.91
        assert entry["source_segments"][0]["page_stem"] == "page1"
        assert entry["source_segments"][0]["selected_path"] == "src/foo.cc"
        assert entry["source_segments"][0]["path_candidates"][0]["source"] == (
            "breadcrumb"
        )
        assert "code.grouping.merged_pages=2" in entry["flags"]
        assert entry["line_no_range"][0] == 1

    @pytest.mark.asyncio
    async def test_index_exposes_combined_quality_flags(self, tmp_path: Path) -> None:
        sources = [_make_source(
            "src/foo.cc", "int x;\n",
            flags=["code.refine.truncated"],
            meta_flags=["code.tab_only_fallback"],
            column_flags=["code.assembly.unpaired_codes=2"],
        )]
        result = await render_code_files(sources, tmp_path)
        entry = json.loads(result.index_path.read_text())[0]
        assert entry["source_file_flags"] == ["code.refine.truncated"]
        assert entry["source_column_flags"] == [
            {
                "page": "page1.col0",
                "meta_flags": ["code.tab_only_fallback"],
                "column_flags": ["code.assembly.unpaired_codes=2"],
            }
        ]
        assert entry["flags"] == [
            "code.refine.truncated",
            "code.tab_only_fallback",
            "code.assembly.unpaired_codes=2",
        ]
        assert entry["quality"]["severity"] == "warn"
        assert "code.refine.truncated" in entry["quality"]["risk_codes"]

    @pytest.mark.asyncio
    async def test_index_exposes_diagnostics_and_legacy_compile_fields(
        self, tmp_path: Path,
    ) -> None:
        sources = [_make_source(
            "src/foo.cc", "int main(\n",
            language="cpp",
        )]

        def run(
            cmd: list[str], cwd: Path, timeout_s: int,
        ) -> CommandRunResult:
            assert cmd[0] == "g++"
            return CommandRunResult(
                returncode=1,
                stderr="foo.cc:1:10: error: expected ')' before end of input",
            )

        result = await render_code_files(
            sources,
            tmp_path,
            enable_diagnostics=True,
            diagnostic_runner=CodeDiagnosticRunner(
                tool_resolver=lambda _tool: "/usr/bin/tool",
                command_runner=run,
            ),
        )
        entry = json.loads(result.index_path.read_text())[0]
        assert entry["diagnostic"]["status"] == "syntax_dirty"
        assert entry["diagnostic"]["items"][0]["category"] == "syntax"
        assert entry["compile_status"] == "failed"
        assert entry["compile_failing_lines"] == [1]
        assert "code.diagnostic.syntax_dirty" in entry["quality"]["risk_codes"]
        assert result.diagnostics[0].path == "src/foo.cc"

    @pytest.mark.asyncio
    async def test_file_content_preserved(self, tmp_path: Path) -> None:
        text = '#include "x.h"\nint main() { return 0; }\n'
        sources = [_make_source("a/b/foo.cc", text)]
        await render_code_files(sources, tmp_path)
        actual = (tmp_path / "files/a/b/foo.cc").read_text()
        # 写入会保证末尾换行
        assert actual.startswith('#include "x.h"')
        assert "int main() { return 0; }" in actual
        assert actual.endswith("\n")

    @pytest.mark.asyncio
    async def test_document_md_compat(self, tmp_path: Path) -> None:
        sources = [
            _make_source("a/foo.cc", "// foo\n", language="cpp"),
            _make_source("a/bar.gn", 'a = "b"\n', language="gn"),
        ]
        result = await render_code_files(sources, tmp_path)
        doc = result.document_path.read_text()
        assert "## `a/foo.cc`" in doc
        assert "## `a/bar.gn`" in doc
        assert "```cpp" in doc
        assert "```gn" in doc


class TestPathSafety:
    @pytest.mark.asyncio
    async def test_traversal_rejected(self, tmp_path: Path) -> None:
        """`..` 段必须被拒绝并降级到 _unknown/"""
        sources = [
            _make_source("../etc/passwd", "evil\n"),
        ]
        result = await render_code_files(sources, tmp_path)
        # 不应写到 tmp_path 之外
        assert not (tmp_path.parent / "etc" / "passwd").exists()
        # 应降级到 _unknown/
        assert (tmp_path / "files" / "_unknown" / "passwd").exists()
        # skipped 记录
        assert any(
            reason == "traversal" for _, reason in result.skipped
        )

    @pytest.mark.asyncio
    async def test_absolute_path_rejected(self, tmp_path: Path) -> None:
        sources = [_make_source("/etc/passwd", "evil\n")]
        result = await render_code_files(sources, tmp_path)
        assert (tmp_path / "files" / "_unknown" / "passwd").exists()
        assert any(reason == "absolute" for _, reason in result.skipped)

    @pytest.mark.asyncio
    async def test_empty_path_rejected(self, tmp_path: Path) -> None:
        sources = [_make_source("", "x\n")]
        result = await render_code_files(sources, tmp_path)
        assert (tmp_path / "files" / "_unknown" / "_empty").exists()
        assert any(reason == "empty" for _, reason in result.skipped)


class TestEmptyInput:
    @pytest.mark.asyncio
    async def test_no_sources(self, tmp_path: Path) -> None:
        result = await render_code_files([], tmp_path)
        # 索引仍写出（空数组）
        assert result.index_path.exists()
        assert json.loads(result.index_path.read_text()) == []
        assert result.written_files == []


@pytest.mark.asyncio
async def test_same_basename_downgrade_does_not_overwrite(
    tmp_path: Path,
) -> None:
    """不同源降级到同 basename 时不得互相覆盖丢内容（B4 H2）。"""
    sources = [
        _make_source("/a/foo.cc", "FIRST_CONTENT\n"),
        _make_source("/b/foo.cc", "SECOND_CONTENT\n"),
    ]
    result = await render_code_files(sources, tmp_path)
    assert len(result.written_files) == 2
    assert len({str(w) for w in result.written_files}) == 2  # 路径互异，未撞名
    joined = "".join(w.read_text(encoding="utf-8") for w in result.written_files)
    assert "FIRST_CONTENT" in joined
    assert "SECOND_CONTENT" in joined


@pytest.mark.asyncio
async def test_illegal_char_path_does_not_abort_batch(
    tmp_path: Path,
) -> None:
    """含非法字符（NUL）的路径被清洗，且不让整批渲染中断（B4 H2）。"""
    sources = [
        _make_source("src/a.cc", "AAA\n"),
        _make_source("src/b\x00bad.cc", "BBB\n"),
        _make_source("src/c.cc", "CCC\n"),
    ]
    result = await render_code_files(sources, tmp_path)  # 不应抛异常
    joined = "".join(w.read_text(encoding="utf-8") for w in result.written_files)
    assert "AAA" in joined
    assert "CCC" in joined  # NUL 文件不影响其余文件写出
    assert "BBB" in joined  # NUL 被清洗后该文件仍能写


@pytest.mark.asyncio
async def test_index_filename_matches_deduped_basename(tmp_path: Path) -> None:
    """同名降级去重后 index filename 应与 path basename 一致（自审 followup）。"""
    sources = [
        _make_source("/a/foo.cc", "AAA\n"),
        _make_source("/b/foo.cc", "BBB\n"),
    ]
    result = await render_code_files(sources, tmp_path)
    index = json.loads(result.index_path.read_text())
    for entry in index:
        assert entry["filename"] == entry["path"].rsplit("/", 1)[-1]
    # 第二个被去重成 __1，filename 也随之，而非仍是原始 foo.cc
    assert any(e["path"].endswith("foo__1.cc") for e in index)
