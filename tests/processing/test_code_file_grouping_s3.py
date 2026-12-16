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

from docrestore.models import TextLine
from docrestore.processing.code_assembly import CodeColumn, CodeLine
from docrestore.processing.code_file_grouping import (
    GroupingConfig,
    PageColumn,
    group_into_files,
    recover_canonical_path,
)
from docrestore.processing.code_line_ledger import (
    LineEntry, LineLedger, build_line_ledger,
)
from docrestore.processing.ide_meta_extract import EXT_TO_LANG, IDEMeta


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
    scores: tuple[float, float] = (0.7, 0.99), extension: str = "cc",
) -> tuple[list[PageColumn], dict[tuple[str, int], LineLedger]]:
    path = "src/sample." + extension
    pcs = [_pcl("first", path, {7: first}), _pcl("second", path, {7: second})]
    ledgers: dict[tuple[str, int], LineLedger] = {}
    for pc, is_trusted, score in zip(pcs, trusted, scores, strict=True):
        pc.meta.language = EXT_TO_LANG[extension]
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
    ("// max 10m/s", "// max 10m/h", (0.7, 0.99)),
    ("// max 10 m / s", "// max 10 m / h", (0.7, 0.99)),
    ("// 10\u202fm/s", "// 10\u202fm/h", (0.7, 0.99)),
    ("// 10\u00a0m/s", "// 10\u00a0m/h", (0.7, 0.99)),
    ("// 10kg.m/s", "// 10kg.m/h", (0.7, 0.99)),
    ("// 10m/{s}", "// 10m/{h}", (0.7, 0.99)),
    ("// 1mg/kg/min", "// 1mg/kg/day", (0.7, 0.99)),
    ("// 2N·m", "// 2N·cm", (0.7, 0.99)),
    ("// 10m/(s·kg)", "// 10m/(h·kg)", (0.7, 0.99)),
    ("// 10 N m/s", "// 10 N m/h", (0.7, 0.99)),
    ("// 10m·s⁻¹", "// 10m·s⁻²", (0.7, 0.99)),
    ("// 10 m s−¹", "// 10 m s−²", (0.7, 0.99)),
    ("// 10 m²÷s", "// 10 m²÷h", (0.7, 0.99)),
    ("// 1.5 ± 0.5", "// 1.5 ∓ 0.5", (0.7, 0.99)),
    ("// x ≤ 20 mV", "// x ≥ 20 mV", (0.7, 0.99)),
    ("// ½ kg", "// ¼ kg", (0.7, 0.99)),
    ("// V ≃ 10⁻³ Ω", "// V ≃ 10⁻³ kΩ", (0.7, 0.99)),
    ("x = 1,25;", "x = 1;25;", (0.7, 0.99)),
    ("// < 5 ‱", "// < 5 ‰", (0.7, 0.99)),
    ("value = +\t.25;", "value = - .25;", (0.7, 0.99)),
    ("value = - (0x10);", "value = (0x10);", (0.7, 0.99)),
    ('print("alpha");', 'print("bravo");', (0.7, 0.99)),
    ('print("{name}")', 'print(f"{name}")', (0.7, 0.99)),
    (r'print("\n")', r'print(r"\n")', (0.7, 0.99)),
    ('emit(b"data")', 'emit(br"data")', (0.7, 0.99)),
    ('emit("data")', 'emit(L"data")', (0.7, 0.99)),
    ('emit("data")', 'emit($"data")', (0.7, 0.99)),
    ('auto s = "text"sv;', 'auto s = "text"s;', (0.7, 0.99)),
    ('auto s = "text";', 'auto s = "text"_s;', (0.7, 0.99)),
    ('auto s = "text"_a;', 'auto s = "text"_b;', (0.7, 0.99)),
    ("x = “sample A”", "x = “sample B”", (0.7, 0.99)),
    ("x = «sample A»", "x = «sample B»", (0.7, 0.99)),
    ("const x = `red`;", "const x = `blue`;", (0.7, 0.99)),
    ("x := `red", "x := `blue", (0.7, 0.99)),
    ("tag`a${`red`}`", "tag`a${`blue`}`", (0.7, 0.99)),
    ("  render();", "render();", (0.7, 0.99)),
    ("render_o();", "render_a();", (0.95, 0.99)),
    ("render_o();", "render_a();", (0.90001, 0.95)),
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
    assert "code.merge.line_disagreement=1" in source.flags


@pytest.mark.parametrize(("extension", "first", "second"), [
    ("py", 'key = "ab" "cd"', 'key = "ab", "cd"'),
    ("py", 'show("ab", "cd")', 'show("ab""cd")'),
    ("py", 'name = "id" f"{key}"', 'name = "id", f"{key}"'),
    ("cc", 'send("first" "second");', 'send("first", "second");'),
    ("cc", 'send("a" /* label */ "b");', 'send("a", "b");'),
    ("toml", "threshold = nan", "threshold = inf"),
    ("js", "const value = Infinity;", "const value = NaN;"),
    ("rb", 'emit("label")', 'emit(:"label")'),
    ("rb", "emit(:'label')", "emit('label')"),
    ("rb", 'send("label": text)', 'send("label", text)'),
    ("rb", "print(?x)", "print(?y)"),
    ("rb", r"print(?\n)", r"print(?\t)"),
    ("rb", r"print(?\C-a)", r"print(?\C-b)"),
    ("rb", "puts ?甲", "puts ?乙"),
    ("rb", "code = ?x", "code = x"),
    ("rb", "pair(?x)", "pair(flag, ?x)"),
    ("rb", "a = nil; b = ?x", "a = ?x; b = nil"),
    ("rb", "emit(:ok)", "emit(:no)"),
    ("rb", "emit(:ok)", "emit(ok)"),
    ("rb", "emit(:ok)", "emit(flag, :ok)"),
    ("cc", "// Voltage (mV): 10", "// Voltage (µV): 10"),
    ("cc", "// m/s: 10", "// m/h: 10"),
    ("cc", "// max m/s; value 10", "// max m/h; value 10"),
    ("cc", "set(10); // m/s", "set(10); // m/h"),
    ("cc", " * dose (mg) 10", " * dose (kg) 10"),
    ("cc", "/* sample X25: 10 */", "/* sample Y25: 10 */"),
    ("py", "limit = 5;  # in m/s: 10", "limit = 5;  # in m/h: 10"),
    ("lua", "-- mass (mg): 2", "-- mass (kg): 2"),
    ("py", "lower = 4; upper = None", "lower = None; upper = 4"),
    ("py", 'lower = "A"; upper = None', 'lower = None; upper = "A"'),
    ("cc", "first(8); second();", "first(); second(8);"),
    ("cc", 'first("A"); second();', 'first(); second("A");'),
    ("py", "limits = (None, 10)", "limits = (None, None, 10)"),
    ("py", 'pair("sample-A", None)', 'pair(None, "sample-A")'),
    ("py", 'pair(a="A", b=None)', 'pair(a=None, b="A")'),
    ("py", 'sample("a", None, "b")', 'sample("a", "b", None)'),
    ("py", "y = [flag, 0]", "y = [flag, other, 0]"),
    ("js", "let a = [ok, NaN];", "let a = [ok, prev, NaN];"),
    ("cc", "f(x, 10);", "f(x, y, 10);"),
    ("py", 'a = None; b = f"{value}"', 'a = f"{value}"; b = None'),
    ("py", 'a = fn("x;z"); b = None', 'a = None; b = fn("x;z")'),
    ("py", 'collect("A") + sample()', 'collect() + sample("A")'),
    ("cc", "read(flag, dt(10));", "read(flag, dt(), avg(10));"),
])
def test_confidence_respects_literal_groups_and_quantity_labels(
    extension: str, first: str, second: str,
) -> None:
    """字面量分组或量值改变时，分差再大也不能替换初选。"""
    pcs, ledgers = _pair_with_ledgers(first, second, extension=extension)
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == first
    assert source.line_selection_evidence[7]["method"] == "first_observation"
    assert "code.merge.line_disagreement=1" in source.flags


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


@pytest.mark.parametrize(("extension", "before", "after"), [
    ("cc", ["/*"], ["*/"]),
    ("go", ["var x int /* notes"], ["*/"]),
    ("java", ["/*"], []),
    ("cc", ["*/ /* second"], []),
    ("ts", [], ["fin */"]),
    ("rs", ["/* outer", "/* inner */"], ["*/"]),
    ("kt", ["/* outer /* inner */"], ["*/"]),
    ("rb", ["=begin units"], ["=end"]),
])
def test_quantity_in_block_comment_across_columns(
    extension: str, before: list[str], after: list[str],
) -> None:
    """前后文分属不同截图，数值相同也须保留单位和分歧。"""
    texts = ("Speed (m/s): 10", "Speed (m/h): 10")
    pcs, ledgers = _pair_with_ledgers(*texts, extension=extension)
    for index, text in enumerate(reversed(before), start=1):
        pcs[0].column.lines.insert(0, CodeLine(7 - index, text, 0, None))
    for index, text in enumerate(after, start=1):
        pcs[1].column.lines.append(CodeLine(7 + index, text, 0, None))
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text.splitlines() == [*before, texts[0], *after]
    assert source.line_selection_evidence[7]["method"] == "first_observation"
    assert "code.merge.line_disagreement=1" in source.flags


@pytest.mark.parametrize(("opening", "closing", "allowed"), [
    ("/*", "end */", True),
    ("/* /*", "*/", True),
    ("/*", "// */", True),
    ("end */", "next();", True),
    ('puts("/*");', "// /*", True),
    ("/*", "/* more", False),
    ("/*", ("*/", "still inside"), False),
])
def test_block_delimiters_only_protect_possible_comment_lines(
    opening: str, closing: str | tuple[str, str], allowed: bool,
) -> None:
    pcs, ledgers = _pair_with_ledgers("render_o(10);", "render_a(10);")
    for i, pc in enumerate(pcs):
        end = closing if isinstance(closing, str) else closing[i]
        pc.column.lines[:0] = [CodeLine(5, opening, 0, None), CodeLine(6, end, 0, None)]
    source, = group_into_files(pcs, ledgers)
    expected = "render_a(10);" if allowed else "render_o(10);"
    assert source.merged_text.splitlines()[-1] == expected
    assert source.line_selection_evidence[7]["method"] == (
        "ocr_confidence" if allowed else "first_observation"
    )


@pytest.mark.parametrize(("extension", "first"), [
    ("py", 'print(f"label {m["a red b"]}")'),
    ("kt", 'val x = "val ${m["a red b"]}"'),
    ("lua", "local x = [==[red]==]"),
    ("rb", "x = %q{red}"),
    ("yaml", "key: red"),
    ("sh", "echo red"),
    ("xml", "<key>red</key>"),
    ("tsx", "const view = <p>red</p>"),
    ("js", "const view = <p>red</p>"),
])
def test_confidence_cannot_rewrite_nested_or_unquoted_text(
    extension: str, first: str,
) -> None:
    pcs, ledgers = _pair_with_ledgers(
        first, first.replace("red", "blue"), extension=extension,
    )
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == first
    assert source.line_selection_evidence[7]["method"] == "first_observation"
    assert "code.merge.line_disagreement=1" in source.flags


@pytest.mark.parametrize(("extension", "opening", "closing"), [
    ("lua", "x = [=[", "]=]"),
    ("rb", "x = <<~HERE", "HERE"),
    ("rb", "x = %Q(", ")"),
    ("sh", "cat <<EOF", "EOF"),
    ("yaml", "key: |", "next: true"),
    ("tsx", "const x = <p>", "</p>"),
])
def test_alternative_string_delimiters_protect_interior_lines(
    extension: str, opening: str, closing: str,
) -> None:
    pcs, ledgers = _pair_with_ledgers("red", "blue", extension=extension)
    for pc in pcs:
        pc.column.lines.insert(0, CodeLine(6, opening, 0, None))
        pc.column.lines.append(CodeLine(8, closing, 0, None))
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text.splitlines()[1] == "red"
    assert source.line_selection_evidence[7]["method"] == "first_observation"


@pytest.mark.parametrize("language", [None, "yaml"])
def test_uncertain_language_cannot_promote_unquoted_text(language: str | None) -> None:
    pcs, ledgers = _pair_with_ledgers("red", "blue")
    pcs[0].meta.language = language
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == "red"
    assert source.line_selection_evidence[7]["method"] == "first_observation"


@pytest.mark.parametrize(("extension", "first"), [
    ("js", 'if (x<y) render_o("same");'),
    ("ts", 'render_o<string>("same");'),
    ("py", 'first("key", render_o("value"))'),
    ("py", 'render_o("ab" "cd")'),
    ("cc", "render_o(10); // m/s: 10"),
    ("js", "render_o(Infinity);"),
    ("py", 'send("https://demo.invalid", render_o(42))'),
    ("cc", 'set("tag#foo", render_o(4));'),
    ("js", 'push("/* example */", render_o(7))'),
    ("lua", 'send("--", render_o(42))'),
    ("py", 'set("#", render_o(4))  # m/s'),
    ("cc", 'Set("key", render_o("value"));'),
    ("py", 'render_o(f"label {m["a red b"]}")'),
    ("rb", 'render_o("same")'),
    ("rb", "render_o(?x)"),
    ("rb", r"render_o(?\s)"),
    ("rb", "render_o(:ok)"),
    ("rb", "render_o?(flag)"),
    ("rb", "flag ? render_o : other"),
    ("rb", "Demo::View.render_o"),
    ("rb", 'pair("?x", render_o)'),
    ("js", "flag?.render_o()"),
    ("lua", 'render_o("key", "value")'),
    ("kt", 'render_o("same");'),
    ("py", 'render_o("a;b"); emit(12)'),
    ("cc", 'send("first"); render_o("second");'),
    ("py", 'render_o("x;y", (obj, 10))'),
])
def test_literal_guards_allow_ordinary_calls(extension: str, first: str) -> None:
    second = first.replace("render_o", "render_a")
    pcs, ledgers = _pair_with_ledgers(first, second, extension=extension)
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == second
    assert source.line_selection_evidence[7]["method"] == "ocr_confidence"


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


@pytest.mark.parametrize(("low", "high"), [(0.60, 0.79996), (0.90, 0.94996)])
def test_confidence_threshold_uses_observed_precision(low: float, high: float) -> None:
    pcs, ledgers = _pair_with_ledgers("render_o();", "render_a();")
    for page, score in zip(pcs, (low, high), strict=True):
        line, = page.column.lines
        assert line.bbox is not None
        ledgers[(page.page_stem, 0)] = build_line_ledger(
            page.page_stem, page.column, [TextLine(line.bbox, line.text, score)],
        )
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == pcs[0].column.lines[0].text
    assert source.line_selection_evidence[7]["method"] == "first_observation"


@pytest.mark.parametrize(("score", "end"), [(1.04, 75), (0.99, 40)])
def test_invalid_fragment_cannot_promote_assembled_confidence(
    score: float, end: int,
) -> None:
    pcs, ledgers = _pair_with_ledgers("render_z ();", "render_a ();")
    column = pcs[1].column
    ledgers[("second", 0)] = build_line_ledger(
        "second", column, [
            TextLine((5, 10, 40, 20), "render_a", 0.92),
            TextLine((40, 10, end, 20), "();", score),
        ],
    )
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == pcs[0].column.lines[0].text
    assert source.line_selection_evidence[7]["method"] == "first_observation"
    assert "code.line.pairing_suspect=1" in ledgers[("second", 0)].flags


def test_unreliable_direct_anchor_does_not_become_inferred() -> None:
    pcs, ledgers = _pair_with_ledgers("v = 10ms;", "v = 10s;")
    # 行号来自直接识别，但因回查存疑而被账本排除。不能按推断行号处理。
    ledgers[("first", 0)].entries[7].anchor_trustable = False
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == pcs[0].column.lines[0].text
    assert source.line_selection_evidence[7]["method"] == "first_observation"


@pytest.mark.parametrize("tail", ["(12);", '("ok");', "(10.0e-5f);"])
def test_same_literal_can_still_compare_names(tail: str) -> None:
    pcs, ledgers = _pair_with_ledgers("render_o" + tail, "render_a" + tail)
    source, = group_into_files(pcs, ledgers)
    assert source.merged_text == "render_a" + tail
    assert source.line_selection_evidence[7]["method"] == "ocr_confidence"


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
