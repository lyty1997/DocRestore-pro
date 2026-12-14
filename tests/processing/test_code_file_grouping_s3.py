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

"""S3 共识合并 + run 级命名共识 + provenance 单测（AGE-82）

覆盖：同行号多页多数共识 + line_disagreement + line_provenance；run 级命名
分段投票灭少数派 dir、dir 仅由含 dir 观测投票（不被 dir-less 投没）、filename
字符级共识修分散单字符噪声、uniform no-op、低置信 consensus_low。

测试数据用通用占位内容，不写死数据集标识符（CLAUDE.md 测试规则）。
"""

from __future__ import annotations

import pytest

from docrestore.processing.code_assembly import CodeColumn, CodeLine
from docrestore.processing.code_file_grouping import (
    GroupingConfig,
    PageColumn,
    group_into_files,
    recover_canonical_path,
)
from docrestore.processing.ide_meta_extract import IDEMeta
from docrestore.processing.code_line_ledger import LineEntry, LineLedger


def _pc(
    path: str, *, conf: float = 0.95, stem: str = "p", col: int = 0,
    filename: str | None = None,
) -> PageColumn:
    fname = filename if filename is not None else (
        path.rsplit("/", 1)[-1] if "/" in path else path
    )
    meta = IDEMeta(
        column_index=col, filename=fname, path=path,
        language="cpp", path_confidence=conf,
    )
    column = CodeColumn(
        column_index=col, bbox=(0, 0, 0, 0), code_text="",
        lines=[], char_width=1.0, avg_line_height=1,
    )
    return PageColumn(page_stem=stem, column_index=col, meta=meta, column=column)


def _pcl(stem: str, path: str, line_texts: dict[int, str]) -> PageColumn:
    """带 CodeLine 的 PageColumn（用于合并共识测试）。"""
    fname = path.rsplit("/", 1)[-1] if "/" in path else path
    meta = IDEMeta(
        column_index=0, filename=fname, path=path,
        language="cpp", path_confidence=0.95,
    )
    ordered = sorted(line_texts.items())
    lines = [CodeLine(line_no=n, text=t, indent=0, bbox=None) for n, t in ordered]
    column = CodeColumn(
        column_index=0, bbox=(0, 0, 0, 0),
        code_text="\n".join(t for _, t in ordered),
        lines=lines, char_width=1.0, avg_line_height=1,
    )
    return PageColumn(page_stem=stem, column_index=0, meta=meta, column=column)


# ---------- 共识合并 + provenance ----------

def test_consensus_merge_majority_and_provenance() -> None:
    """同行号多页分歧 → 多数文本胜出 + line_disagreement + provenance 溯源。"""
    pcs = [
        _pcl("p", "a/f.cc", {1: "x = 1", 5: "y = compute()"}),
        _pcl("q", "a/f.cc", {5: "y = compute()", 9: "z = 2"}),
        _pcl("r", "a/f.cc", {5: "y = c0mpute()"}),  # 少数派 OCR 噪声
    ]
    sources = group_into_files(pcs)
    assert len(sources) == 1
    src = sources[0]
    assert "y = compute()" in src.merged_text   # 多数胜出
    assert "y = c0mpute()" not in src.merged_text
    assert any(f.startswith("code.merge.line_disagreement=") for f in src.flags)
    assert src.line_provenance[5] in {"p", "q"}  # 记录胜出页
    assert src.line_provenance[1] == "p"


def _pair_with_ledgers(
    first: str, second: str, *, trusted: tuple[bool, bool] = (True, True),
    scores: tuple[float, float] = (0.7, 0.99),
) -> tuple[list[PageColumn], dict[tuple[str, int], LineLedger]]:
    pcs = [_pcl("first", "src/sample.cc", {7: first}),
           _pcl("second", "src/sample.cc", {7: second})]
    ledgers: dict[tuple[str, int], LineLedger] = {}
    for pc, is_trusted, score in zip(pcs, trusted, scores, strict=True):
        line = pc.column.lines[0]
        line.bbox = (5, 10, 75, 20)
        line.is_inferred_line_no = not is_trusted
        ledgers[(pc.page_stem, 0)] = LineLedger(
            page_stem=pc.page_stem, column_index=0,
            entries={
                7: LineEntry(7, line.text, line.indent, is_trusted, score, line.bbox),
            },
        )
    return pcs, ledgers


def test_two_way_tie_prefers_direct_anchor_over_inferred_observation() -> None:
    pcs, ledgers = _pair_with_ledgers("inferred_wrong();", "observed_line();",
                                     trusted=(False, True), scores=(0.99, 0.9))
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == "observed_line();"
    assert source.line_provenance[7] == "second"
    assert source.line_selection[7] == (pcs[1], 0)
    assert source.line_selection_evidence[7]["method"] == "trusted_anchor"
    assert "code.merge.line_disagreement=1" in source.flags
    assert "code.group.overlap_confirmed" not in source.flags


@pytest.mark.parametrize("observed", ["X", "界", "recovered();", "}"])
def test_empty_placeholder_conflict_keeps_first_and_reports_alternative(
    observed: str,
) -> None:
    """空占位不能证明内容缺失；单独鼠标光标也可能被识别为字符。"""
    pcs, ledgers = _pair_with_ledgers(
        "", observed, trusted=(False, True), scores=(0.0, 0.99),
    )
    pcs[0].column.lines[0].bbox = None
    ledgers[("first", 0)].entries[7].bbox = None
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == ""
    assert source.line_provenance[7] == "first"
    assert source.line_selection_evidence[7]["method"] == "first_observation"
    assert "code.merge.line_disagreement=1" in source.flags


def test_two_way_tie_uses_larger_ocr_score_gap_only_as_provisional_evidence() -> None:
    pcs, ledgers = _pair_with_ledgers("render_o();", "render_a();")
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == "render_a();"
    assert source.line_selection_evidence[7]["method"] == "ocr_confidence"
    assert source.line_selection_evidence[7]["confidence_gap"] == pytest.approx(0.29)
    assert "code.merge.line_disagreement=1" in source.flags


@pytest.mark.parametrize(("first", "second", "scores"), [
    ("value = 0x10;", "value = 0x20;", (0.7, 0.99)),
    ("value = -1;", "value = +1;", (0.7, 0.99)),
    ("return - 273.15;", "return 273.15;", (0.7, 0.99)),
    ("return 10ms;", "return 10s;", (0.7, 0.99)),
    ("return 1.0e3f;", "return 1.0e3L;", (0.7, 0.99)),
    ("return 0x10u;", "return 0x10L;", (0.7, 0.99)),
    ("return 80µs;", "return 80ms;", (0.7, 0.99)),
    ("value = +\t.25;", "value = - .25;", (0.7, 0.99)),
    ("value = - (0x10);", "value = (0x10);", (0.7, 0.99)),
    ('print("alpha");', 'print("bravo");', (0.7, 0.99)),
    ("const x = `red`;", "const x = `blue`;", (0.7, 0.99)),
    ("x := `red", "x := `blue", (0.7, 0.99)),
    ("tag`a${`red`}`", "tag`a${`blue`}`", (0.7, 0.99)),
    ("  render();", "render();", (0.7, 0.99)),
    ("render_o();", "render_a();", (0.95, 0.99)),
    ("render_o();", "render_a();", (0.70, 0.79)),
    ("render_o();", "render_a();", (float("nan"), 0.99)),
])
def test_two_way_tie_keeps_first_when_score_is_not_sufficient(
    first: str, second: str, scores: tuple[float, float],
) -> None:
    pcs, ledgers = _pair_with_ledgers(first, second, scores=scores)
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == first
    assert source.line_selection_evidence[7]["method"] == "first_observation"


@pytest.mark.parametrize(("language", "opening", "closing"), [
    ("javascript", "const x = `", "`;"),
    ("cpp", 'auto x = R"(', ')";'),
    ("cpp", 'auto x = u8R"doc(', ')doc";'),
    ("python", 'x = f"""', '"""'),
    ("python", "x = r'''", "'''"),
    ("rust", 'let x = r#"', '"#;'),
])
def test_multiline_literals_protect_interior_conflicts(
    language: str, opening: str, closing: str,
) -> None:
    values = ("red", "blue")
    pcs, ledgers = _pair_with_ledgers(*values)
    for pc in pcs:
        pc.meta.language = language
        pc.column.lines.insert(0, CodeLine(6, opening, 0, None))
        pc.column.lines.append(CodeLine(8, closing, 0, None))
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text.splitlines()[1] == values[0]
    assert source.line_selection_evidence[7]["method"] == "first_observation"


def test_majority_and_missing_ledger_do_not_use_tie_evidence() -> None:
    pcs, ledgers = _pair_with_ledgers("render_o();", "render_a();")
    assert group_into_files(pcs)[0].merged_text == "render_o();"
    third = _pcl("third", "src/sample.cc", {7: "render_o();"})
    source, = group_into_files([*pcs, third], ledgers)
    assert source.merged_text == "render_o();"
    assert source.line_selection_evidence[7]["method"] == "majority"


def test_score_gap_boundary_and_stale_ledger_box() -> None:
    pcs, ledgers = _pair_with_ledgers("render_o();", "render_a();", scores=(0.90, 0.95))
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == "render_a();"
    ledgers[("second", 0)].entries[7].bbox = (10, 20, 80, 30)
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == "render_o();"
    assert source.line_selection_evidence[7]["method"] == "first_observation"


# ---------- run 级命名共识 ----------

def test_recover_uniform_is_noop() -> None:
    """观测唯一 → 直接返回（防腐安全）。"""
    pcs = [_pc("a/b/f.cc", stem="p"), _pc("a/b/f.cc", stem="q")]
    path, filename, conf = recover_canonical_path(pcs)
    assert (path, filename) == ("a/b/f.cc", "f.cc")
    assert conf == 1.0


def test_recover_segment_vote_drops_minority_dir() -> None:
    """少数派 dir（ui/g）被多数（ui/gl）投票淘汰。"""
    pcs = [
        _pc("ui/gl/foo.cc", stem="a"),
        _pc("ui/gl/foo.cc", stem="b"),
        _pc("ui/gl/foo.cc", stem="c"),
        _pc("ui/g/foo.cc", stem="d"),
    ]
    path, _filename, _conf = recover_canonical_path(pcs)
    assert path == "ui/gl/foo.cc"


def test_recover_dir_only_from_dir_bearing_observations() -> None:
    """dir-less 观测（OCR 漏识面包屑目录）不能把目录投没。"""
    pcs = [
        _pc("media/gpu/x.cc", stem="a"),
        _pc("media/gpu/x.cc", stem="b"),
        _pc("x.cc", stem="c"),  # 漏 dir
    ]
    path, _filename, _conf = recover_canonical_path(pcs)
    assert path == "media/gpu/x.cc"  # 目录保住


def test_recover_filename_char_consensus() -> None:
    """无单一多数 filename，但逐位字符共识可拼出正确名（修分散单字符噪声）。"""
    pcs = [
        _pc("a/render.cc", stem="p"),
        _pc("a/rxnder.cc", stem="q"),  # pos1 噪声
        _pc("a/rendxr.cc", stem="r"),  # pos4 噪声
    ]
    path, filename, _conf = recover_canonical_path(pcs)
    assert filename == "render.cc"
    assert path == "a/render.cc"


def test_recover_more_complete_path_wins_on_tie() -> None:
    """段数并列偏好更完整路径（core/widget vs app/core/widget）。"""
    pcs = [
        _pc("core/widget/BUILD.gn", stem="a", conf=0.9),
        _pc("app/core/widget/BUILD.gn", stem="b", conf=0.9),
    ]
    path, _filename, _conf = recover_canonical_path(pcs)
    assert path == "app/core/widget/BUILD.gn"


def test_recover_low_confidence_split() -> None:
    """filename 严重分裂 → 置信度低（供上层标 consensus_low）。"""
    pcs = [_pc("a/alpha.cc", stem="p"), _pc("a/bravo.cc", stem="q")]
    _path, _filename, conf = recover_canonical_path(pcs)
    assert conf < 0.6


def test_confusable_filenames_remain_separate() -> None:
    """视觉易混淆的文件名也可能对应两个真实文件。"""
    pcs = [_pc("a/lib.cc", stem="p"), _pc("a/1ib.cc", stem="q")]
    sources = group_into_files(pcs, {}, GroupingConfig())
    assert len(sources) == 2
    assert all("code.group.identity_unconfirmed" in source.flags for source in sources)
