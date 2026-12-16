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

"""跨张文件归类单测（AGE-8 Phase 2.3）"""

from __future__ import annotations

import pytest

from docrestore.processing.code_assembly import CodeColumn, CodeLine
from docrestore.processing.code_file_grouping import (
    PageColumn,
    SourceFile,
    group_into_files,
    segment_from_page_column,
)
from docrestore.processing.ide_meta_extract import (
    IDEMeta,
    PathCandidate,
    extract_ide_metas,
)
from tests.processing.test_ide_meta_extract import _line, _make_layout_with_above


def _meta(
    filename: str,
    path: str | None = None,
    language: str = "cpp",
    *,
    confidence: float = 0.9,
) -> IDEMeta:
    return IDEMeta(
        column_index=0,
        filename=filename,
        path=path or filename,
        language=language,
        tab_readable=True,
        breadcrumb_readable=True,
        path_confidence=confidence,
        path_candidates=[
            PathCandidate(
                path=path or filename,
                filename=filename,
                language=language,
                source="breadcrumb",
                confidence=confidence,
            )
        ],
    )


def _column(
    *line_data: tuple[int, str, int],   # (line_no, text, indent)
    column_index: int = 0,
    bbox: tuple[int, int, int, int] = (0, 0, 1000, 1000),
    char_width: float = 12.0,
    line_height: int = 30,
) -> CodeColumn:
    lines = [
        CodeLine(line_no=n, text=t, indent=i, bbox=None)
        for n, t, i in line_data
    ]
    code_text = "\n".join(" " * i + t for n, t, i in line_data)
    return CodeColumn(
        column_index=column_index,
        bbox=bbox,
        code_text=code_text,
        lines=lines,
        char_width=char_width,
        avg_line_height=line_height,
    )


def _pc(stem: str, col_idx: int, meta: IDEMeta, column: CodeColumn) -> PageColumn:
    return PageColumn(
        page_stem=stem,
        column_index=col_idx,
        meta=meta,
        column=column,
    )


# ---------- 单元测试 ----------

@pytest.mark.parametrize(("first", "second"), [
    ("Client.ts", "Client.ts"[1:]), ("App.tsx", "App.ts"),
    ("HttpServer > mod.py", "HttpClient > mod.py"),
    (".config.py", "config.py"),
])
def test_exact_breadcrumb_preserves_distinct_literal_paths(
    first: str, second: str,
) -> None:
    columns = []
    expected = {}
    for i, tail in enumerate((first, second)):
        layout = _make_layout_with_above([
            _line((100, 100, 1500, 130), f"src > {tail}"),
        ])
        meta, = extract_ide_metas(layout)
        expected["src/" + tail.replace(" > ", "/")] = f"row{i}"
        columns.append(_pc(str(i), 0, meta, _column((1, f"row{i}", 0))))
    files = group_into_files(columns)
    assert {source.path: source.merged_text for source in files} == expected


@pytest.mark.parametrize("header", [
    "src > _client.cc", "src > file.cc > cls  src > next.h",
    "... > src > mod.py", "src > code.cc.tmp", "a > … > src > idx.js",
    "x.cc > Symbol",
])
def test_repeated_uncertain_breadcrumb_does_not_merge(header: str) -> None:
    columns = []
    for i in (1, 2):
        layout = _make_layout_with_above([_line((100, 100, 1500, 130), header)])
        meta, = extract_ide_metas(layout)
        columns.append(_pc(str(i), 0, meta, _column((1, f"row{i}", 0))))
    files = group_into_files(columns)
    assert {source.merged_text for source in files} == {"row1", "row2"}
    assert all("code.group.identity_unconfirmed" in source.flags for source in files)


def test_tab_completed_breadcrumb_is_not_a_file_identity() -> None:
    names = ["alpha_network_client.cc", "beta_persistent_client.cc"]
    columns = []
    for i, name in enumerate(names):
        layout = _make_layout_with_above([
            _line((100, 100, 1500, 130), "src > _client.cc"),
            _line((161, 45, 826, 70), f"C+ {name} 4"),
        ])
        meta, = extract_ide_metas(layout)
        assert meta.filename == name
        assert any("code.filename_completed_from_tab" in c.flags
                   for c in meta.path_candidates)
        columns.append(_pc(str(i), 0, meta, _column((i + 1, name, 0))))
    files = group_into_files(columns)
    assert [source.filename for source in files] == names
    for source in files:
        assert source.merged_text == source.filename
        assert "code.group.identity_unconfirmed" in source.flags


class TestBasicGrouping:
    def test_empty_input(self) -> None:
        assert group_into_files([]) == []

    def test_segment_from_page_column_preserves_provenance(self) -> None:
        meta = _meta("foo.cc", "src/foo.cc")
        meta.flags.append("code.tab_only_fallback")
        column = _column(
            (10, "int x;", 0),
            (11, "return;", 2),
            column_index=1,
            bbox=(10, 20, 300, 500),
        )
        column.flags.append("code.assembly.unpaired_codes=1")
        segment = segment_from_page_column(_pc("page1", 1, meta, column))
        assert segment.page_stem == "page1"
        assert segment.column_index == 1
        assert segment.bbox == (10, 20, 300, 500)
        assert segment.line_no_range == (10, 11)
        assert segment.selected_path == "src/foo.cc"
        assert segment.selected_path_confidence == 0.9
        assert segment.path_candidates[0].source == "breadcrumb"
        assert segment.flags == [
            "code.tab_only_fallback",
            "code.assembly.unpaired_codes=1",
        ]

    def test_single_file_single_page(self) -> None:
        pcs = [_pc(
            "page1", 0, _meta("foo.cc", "media/gpu/foo.cc"),
            _column((1, "#include <a>", 0), (2, "int main() {", 0)),
        )]
        files = group_into_files(pcs)
        assert len(files) == 1
        f = files[0]
        assert isinstance(f, SourceFile)
        assert f.filename == "foo.cc"
        assert f.path == "media/gpu/foo.cc"
        assert f.language == "cpp"
        assert "#include <a>" in f.merged_text
        assert f.line_no_range == (1, 2)

    def test_two_pages_same_file_concat(self) -> None:
        """两张图同 file，行号 1-3 + 4-6 → 拼成 6 行"""
        m = _meta("foo.cc", "src/foo.cc")
        p1 = _pc("page1", 0, m, _column(
            (1, "L1", 0), (2, "L2", 0), (3, "L3", 0),
        ))
        p2 = _pc("page2", 0, m, _column(
            (4, "L4", 0), (5, "L5", 0), (6, "L6", 0),
        ))
        files = group_into_files([p1, p2])
        assert len(files) == 1
        f = files[0]
        assert f.line_no_range == (1, 6)
        assert f.merged_text == "L1\nL2\nL3\nL4\nL5\nL6"
        assert "code.grouping.merged_pages=2" in f.flags

    def test_overlap_dedup(self) -> None:
        """两张图重叠（行 3-5 和 4-7）→ 重复 line_no 取首次"""
        m = _meta("foo.cc")
        p1 = _pc("page1", 0, m, _column(
            (3, "FROM_PAGE_1_L3", 0),
            (4, "FROM_PAGE_1_L4", 0),
            (5, "FROM_PAGE_1_L5", 0),
        ))
        p2 = _pc("page2", 0, m, _column(
            (4, "FROM_PAGE_2_L4", 0),
            (5, "FROM_PAGE_2_L5", 0),
            (6, "FROM_PAGE_2_L6", 0),
            (7, "FROM_PAGE_2_L7", 0),
        ))
        files = group_into_files([p1, p2])
        text = files[0].merged_text
        # 重叠区域取 page_1（先入）
        assert "FROM_PAGE_1_L4" in text
        assert "FROM_PAGE_2_L4" not in text
        # 非重叠区域保留各自
        assert "FROM_PAGE_1_L3" in text
        assert "FROM_PAGE_2_L7" in text

    def test_line_gap_flag(self) -> None:
        """单文件行号 1 + 5 跳过 2-4 → 标 missing flag + 占位空行"""
        m = _meta("foo.cc")
        pc = _pc("page1", 0, m, _column(
            (1, "L1", 0), (5, "L5", 0),
        ))
        f = group_into_files([pc])[0]
        assert any("missing_line_nos" in fl for fl in f.flags)
        # 中间 3 个空行占位
        assert f.merged_text == "L1\n\n\n\nL5"
        # 小 gap 不触发 large_gap_collapsed flag
        assert all(
            "large_gap_collapsed" not in fl for fl in f.flags
        )

    def test_large_gap_uses_comment_marker(self) -> None:
        """单次 gap > 50 → 不再批量塞空行，改单行注释占位

        回归 page06953/07002 错归案例：行号从 1051 直接跳到 1639 时，
        587 个连续空行把文件膨胀到肉眼不可读。新策略改为单行注释。
        """
        m = _meta("foo.cc", language="cpp")
        pc = _pc("page1", 0, m, _column(
            (1, "L1", 0), (1000, "L1000", 0),
        ))
        f = group_into_files([pc])[0]
        # 总行数 = 1（L1）+ 1（注释占位）+ 1（L1000）= 3
        assert f.line_count == 3
        assert f.merged_text == (
            "L1\n// ... (998 lines missing, see flags) ...\nL1000"
        )
        assert any("missing_line_nos" in fl for fl in f.flags)
        assert "code.grouping.large_gap_collapsed" in f.flags

    def test_large_gap_python_uses_hash_prefix(self) -> None:
        """python/shell 等 # 注释语言 → 占位用 # 前缀"""
        m = _meta("foo.py", language="python")
        pc = _pc("page1", 0, m, _column(
            (1, "import os", 0), (200, "main()", 0),
        ))
        f = group_into_files([pc])[0]
        assert f.merged_text == (
            "import os\n# ... (198 lines missing, see flags) ...\nmain()"
        )

    def test_mixed_gaps_small_keeps_blank_large_collapses(self) -> None:
        """同文件混合：小 gap 仍空行（兼容人工补全工作流），大 gap 注释"""
        m = _meta("foo.cc", language="cpp")
        pc = _pc("page1", 0, m, _column(
            (1, "L1", 0),
            (4, "L4", 0),       # 小 gap (3) → 空行
            (200, "L200", 0),   # 大 gap (>50) → 注释
            (201, "L201", 0),   # 紧邻
        ))
        f = group_into_files([pc])[0]
        text = f.merged_text
        # 1, 2 空, 3 空, 4 → "L1\n\n\nL4"
        assert text.startswith("L1\n\n\nL4\n")
        assert "// ... (195 lines missing" in text
        assert text.endswith("L200\nL201")
        assert "code.grouping.large_gap_collapsed" in f.flags
        # 单 gap 等于阈值（50）时仍走空行（边界条件）
        m2 = _meta("bar.cc", language="cpp")
        pc2 = _pc("page2", 0, m2, _column(
            (1, "X", 0), (51, "Y", 0),  # gap=49，临界以下
        ))
        f2 = group_into_files([pc2])[0]
        assert "code.grouping.large_gap_collapsed" not in f2.flags
        assert f2.merged_text.count("\n") == 50  # 49 空行 + 2 实行


class TestSamenameDifferentDir:
    def test_same_name_different_dir_split(self) -> None:
        """两张图都是 BUILD.gn 但目录不同 → 分两组"""
        p1 = _pc(
            "page1", 0, _meta("BUILD.gn", "app/core/widget/BUILD.gn", "gn"),
            _column((1, "import(\"//a\")", 0)),
        )
        p2 = _pc(
            "page2", 0, _meta("BUILD.gn", "components/foo/BUILD.gn", "gn"),
            _column((1, "import(\"//b\")", 0)),
        )
        files = group_into_files([p1, p2])
        assert len(files) == 2
        paths = sorted(f.path for f in files)
        assert paths == [
            "app/core/widget/BUILD.gn",
            "components/foo/BUILD.gn",
        ]

    def test_compatible_dir_kept_separate(self) -> None:
        """路径后缀相同不证明属于同一文件。"""
        p1 = _pc(
            "page1", 0, _meta("BUILD.gn", "core/widget/BUILD.gn", "gn"),
            _column((1, "L1", 0)),
        )
        p2 = _pc(
            "page2", 0, _meta("BUILD.gn", "app/core/widget/BUILD.gn", "gn"),
            _column((2, "L2", 0)),
        )
        files = group_into_files([p1, p2])
        assert {f.path for f in files} == {
            "core/widget/BUILD.gn", "app/core/widget/BUILD.gn",
        }
        assert all("code.group.identity_unconfirmed" in f.flags for f in files)

    def test_ocr_charcase_preserves_distinct_paths(self) -> None:
        """字符易混淆也不能覆盖不同的路径观察。"""
        p1 = _pc("page1", 0, _meta("BUILD.gn", "x/BUILD.gn", "gn"),
                 _column((1, "L1", 0)))
        p2 = _pc("page2", 0, _meta("BUiLD.gn", "x/BUiLD.gn", "gn"),
                 _column((2, "L2", 0)))
        p3 = _pc("page3", 0, _meta("BUlLD.gn", "x/BUlLD.gn", "gn"),
                 _column((3, "L3", 0)))
        files = group_into_files([p1, p2, p3])
        assert {f.filename for f in files} == {"BUILD.gn", "BUiLD.gn", "BUlLD.gn"}
        assert all("code.group.identity_unconfirmed" in f.flags for f in files)

    def test_high_confidence_filename_wins_over_low_confidence_ocr_variant(
        self,
    ) -> None:
        """不同置信度的文件名仍需分别保留。"""
        low = _pc(
            "page1", 0,
            _meta("BUiLD.gn", "x/BUiLD.gn", "gn", confidence=0.42),
            _column((1, "low", 0)),
        )
        high = _pc(
            "page2", 0,
            _meta("BUILD.gn", "x/BUILD.gn", "gn", confidence=0.95),
            _column((2, "high", 0)),
        )
        files = group_into_files([low, high])
        assert {f.path for f in files} == {"x/BUiLD.gn", "x/BUILD.gn"}
        assert all("code.group.identity_unconfirmed" in f.flags for f in files)

    def test_high_confidence_dir_wins_over_low_confidence_compatible_dir(
        self,
    ) -> None:
        """兼容目录即使置信度不同，也不能覆盖原始路径。"""
        low = _pc(
            "page1", 0,
            _meta("foo.cc", "core/widget/foo.cc", confidence=0.42),
            _column((1, "low", 0)),
        )
        high = _pc(
            "page2", 0,
            _meta("foo.cc", "app/core/widget/foo.cc", confidence=0.95),
            _column((2, "high", 0)),
        )
        files = group_into_files([low, high])
        assert {f.path for f in files} == {
            "core/widget/foo.cc", "app/core/widget/foo.cc",
        }


class TestNearDuplicateMerge:
    """同 dir 下 filename 极相似（OCR 字符噪声 / 截断）的二次合并"""

    def test_typo_candidate_kept_separate(self) -> None:
        """即使少数派近名疑似错字，也保留独立来源。"""
        big_pages = [
            _pc(f"DSC{i}", 0,
                _meta("widget_decode_helper.cc",
                      "app/core/widget/widget_decode_helper.cc"),
                _column((i, f"L{i}", 0)))
            for i in range(1, 21)  # 20 pages
        ]
        small_page = _pc(
            "page100", 0,
            _meta("widget_decode_helperr.cc",
                  "app/core/widget/widget_decode_helperr.cc"),
            _column((100, "TYPO_PAGE", 0)),
        )
        files = group_into_files([*big_pages, small_page])
        assert len(files) == 2
        candidate = next(f for f in files if f.filename == "widget_decode_helperr.cc")
        assert "TYPO_PAGE" in candidate.merged_text
        assert "code.group.identity_unconfirmed" in candidate.flags

    def test_truncated_filename_kept_as_candidate(self) -> None:
        """文件名后缀不能独立证明文件身份。"""
        big_pages = [
            _pc(f"DSC{i}", 0,
                _meta("widget_decode_helper.cc",
                      "app/core/widget/widget_decode_helper.cc"),
                _column((i, f"L{i}", 0)))
            for i in range(1, 21)
        ]
        small = _pc(
            "page99", 0,
            _meta("_helper.cc",
                  "app/core/widget/_helper.cc"),
            _column((99, "TRUNC_PAGE", 0)),
        )
        files = group_into_files([*big_pages, small])
        assert len(files) == 2
        candidate = next(f for f in files if f.filename == "_helper.cc")
        assert "TRUNC_PAGE" in candidate.merged_text
        assert "code.group.identity_unconfirmed" in candidate.flags

    def test_distinct_files_not_merged_when_balanced(self) -> None:
        """两组规模相当（不满足 ratio 保护）→ 即使名字相似也不合并。"""
        a_pages = [
            _pc(f"DSCa{i}", 0,
                _meta("foo.cc", "lib/foo.cc"),
                _column((i, f"A{i}", 0)))
            for i in range(1, 5)  # 4 pages
        ]
        b_pages = [
            _pc(f"DSCb{i}", 0,
                _meta("fop.cc", "lib/fop.cc"),  # 与 foo.cc 编辑距离 1
                _column((i + 100, f"B{i}", 0)))
            for i in range(1, 5)  # 4 pages
        ]
        files = group_into_files([*a_pages, *b_pages])
        # 两组规模相同（4:4），不应合并
        assert len(files) == 2
        assert {f.filename for f in files} == {"foo.cc", "fop.cc"}

    def test_different_extension_never_merged(self) -> None:
        """``.h`` 和 ``.cc`` 永不合并，即使 stem 几乎相同。"""
        cc_pages = [
            _pc(f"DSC{i}", 0,
                _meta("foo.cc", "lib/foo.cc"),
                _column((i, f"L{i}", 0)))
            for i in range(1, 21)
        ]
        h_page = _pc(
            "page100", 0,
            _meta("foo.h", "lib/foo.h"),
            _column((100, "HEADER", 0)),
        )
        files = group_into_files([*cc_pages, h_page])
        assert len(files) == 2
        names = {f.filename for f in files}
        assert names == {"foo.cc", "foo.h"}


class TestNoFilename:
    def test_filename_missing_separate_group(self) -> None:
        m_no = IDEMeta(column_index=0, filename=None, path=None)
        pc = _pc("page1", 0, m_no, _column((1, "x", 0)))
        files = group_into_files([pc])
        assert len(files) == 1
        assert "code.grouping.no_filename" in files[0].flags
        assert files[0].filename == "_unknown"


def test_disambiguate_unique_suffix_for_same_min_column() -> None:
    """多个同 path 文件最小列号相同时，消歧后缀仍须全局唯一（B4 H3）。"""
    from docrestore.processing.code_file_grouping import (
        _disambiguate_duplicate_paths,
    )

    def _sf() -> SourceFile:
        meta = _meta("foo.cc", "d/foo.cc")
        col = _column((1, "x", 0), column_index=0)
        return SourceFile(
            path="d/foo.cc", filename="foo.cc", language="cpp",
            pages=[_pc("pageX", 0, meta, col)],
            merged_text="x", line_count=1, line_no_range=(1, 1),
        )

    files = [_sf(), _sf(), _sf()]  # 三个同 path，最小列号都是 0
    _disambiguate_duplicate_paths(files)
    paths = [f.path for f in files]
    assert len(set(paths)) == 3  # 全唯一，无撞名覆盖
