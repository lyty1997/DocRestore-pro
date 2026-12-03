# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""前置文字与 VL 表格列位分歧：正例、反例及画布偏移。"""

from __future__ import annotations

from docrestore.models import LayoutRegion
from docrestore.processing.ppvl_audit import audit_page
from docrestore.processing.ppvl_evidence import PageEvidence
from docrestore.processing.ppvl_table_audit import find_table_column_clues

_HEADERS = ("Group", "State", "Type", "Method", "Detail")
_CROP = (100, 50, 1100, 450)
_TABLE = (0, 0, 1000, 400)
_COLUMN_LABELS = ("ALPHA", "BETA")
_MERGED_METHOD = "file" + "b".join(_COLUMN_LABELS)


def _evidence(*, duplicate_boxes: bool = False, weak: bool = False) -> PageEvidence:
    lines = []
    for index, text in enumerate(_HEADERS):
        x = 150 + index * 200
        lines.append({"bbox": [x - 30, 60, x + 30, 80], "text": text, "score": 0.99})
    for index, text in enumerate(_COLUMN_LABELS * 2):
        y = 150 + index * 65
        if duplicate_boxes and index >= 2:
            y -= 130
        lines.append({"bbox": [530, y, 570, y + 20], "text": text,
                      "score": 0.90 if weak else 0.99})
    return PageEvidence.model_validate({"input_sha256": "a" * 64, "layout": [],
                                        "guard_layout": [], "lines": lines})


def _row(*cells: str) -> str:
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def _table(*, misplaced: int = 2, span: bool = False) -> str:
    header = _row(*_HEADERS)
    if span:
        body = (
            '<tr><td rowspan="2">A</td><td>ok</td><td>ALPHA</td>'
            '<td>x</td><td>x</td></tr>'
            + _row("ok", "BETA", "x", "x")
            + _row("B", "ok", "ALPHA", "x", "x")
            + _row("C", "ok", "BETA", "x", "x")
        )
    else:
        body = _row("A", "ok", "ALPHA", "x", "x") + _row(
            "B", "ok", "BETA", "x", "x",
        )
        if misplaced == 2:
            body += _row("C", "ok", "OMEGA", _MERGED_METHOD, "x")
        elif misplaced == 1:
            body += _row("C", "ok", "ALPHA", "fileBETA", "x")
        else:
            body += _row("C", "ok", "ALPHA", "x", "x") + _row(
                "D", "ok", "BETA", "x", "x",
            )
    return f"<table>{header}{body}</table>"


def _regions(table: str) -> list[LayoutRegion]:
    return [LayoutRegion(_TABLE, "table", table)]


def test_misplaced_labels_are_review_only_and_traceable() -> None:
    evidence = _evidence()
    regions = _regions(_table())
    clues = find_table_column_clues(evidence, _CROP, regions, [])
    assert len(clues) == 1
    assert clues[0].region_index == 0
    assert clues[0].bbox == _CROP
    assert clues[0].line_indices == (5, 6, 7, 8)
    issues = audit_page(evidence, (1200, 500), _CROP, (1000, 400), regions,
                        regions[0].content, regions[0].content)
    issue, = [item for item in issues if item.code == "table_column_disagreement"]
    assert issue.severity == "review"
    assert issue.related == (5, 6, 7, 8)


def test_correct_and_rowspanned_columns_do_not_trigger() -> None:
    evidence = _evidence()
    assert not find_table_column_clues(
        evidence, _CROP, _regions(_table(misplaced=0)), [],
    )
    assert not find_table_column_clues(evidence, _CROP, _regions(_table(span=True)), [])


def test_identifier_count_uses_occurrences_even_in_one_cell() -> None:
    body = _row("A", "ok", "ALPHA<br>BETA<br>ALPHA<br>BETA", "ALPHA and BETA", "x")
    table = f"<table>{_row(*_HEADERS)}{body}</table>"
    assert not find_table_column_clues(_evidence(), _CROP, _regions(table), [])


def test_ambiguous_or_incomplete_evidence_does_not_trigger() -> None:
    evidence = _evidence()
    table = _table()
    assert not find_table_column_clues(
        evidence, _CROP, _regions(_table(misplaced=1)), [],
    )
    assert not find_table_column_clues(_evidence(weak=True), _CROP, _regions(table), [])
    assert not find_table_column_clues(
        _evidence(duplicate_boxes=True), _CROP, _regions(table), [],
    )
    missing_header = evidence.model_copy(update={"lines": evidence.lines[1:]})
    assert not find_table_column_clues(missing_header, _CROP, _regions(table), [])
    assert not find_table_column_clues(
        evidence, _CROP, _regions(table), [(500, 100, 600, 450)],
    )
    nested = table.replace(
        _MERGED_METHOD, f"<table>{_row(_MERGED_METHOD)}</table>",
    )
    assert not find_table_column_clues(evidence, _CROP, _regions(nested), [])


def test_spacing_variants_do_not_count_as_two_distinct_identifiers() -> None:
    evidence = _evidence()
    lines = [line.model_copy(update={"text": "AL PHA"})
             if line.text == "BETA" else line for line in evidence.lines]
    evidence = evidence.model_copy(update={"lines": lines})
    assert not find_table_column_clues(evidence, _CROP, _regions(_table()), [])


def test_oversized_table_is_reported_as_unchecked() -> None:
    evidence = _evidence()
    oversized = _regions("x" * 500_001)
    clues = find_table_column_clues(evidence, _CROP, oversized, [])
    assert len(clues) == 1
    assert clues[0].code == "table_column_check_unavailable"
    issues = audit_page(evidence, (1200, 500), _CROP, (1000, 400), oversized,
                        oversized[0].content, oversized[0].content)
    issue, = [item for item in issues if item.code == "table_column_check_unavailable"]
    assert issue.severity == "review"


def test_many_identifier_groups_are_reported_as_unchecked() -> None:
    evidence = _evidence()
    template = evidence.lines[5]
    generated = [template.model_copy(update={"text": f"ITEM{index:04d}"})
                 for index in range(129) for _ in range(2)]
    evidence = evidence.model_copy(update={"lines": [*evidence.lines[:5], *generated]})
    clues = find_table_column_clues(evidence, _CROP, _regions(_table()), [])
    assert len(clues) == 1
    assert clues[0].code == "table_column_check_unavailable"
