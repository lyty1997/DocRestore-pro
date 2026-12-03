# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""局部错列纠错的合成正例与反例；不得依赖真实文档内容。"""

from __future__ import annotations

from collections import Counter

import pytest

from docrestore.models import LayoutRegion
from docrestore.processing.ppvl_audit import audit_page
from docrestore.processing.ppvl_correction import (
    CorrectionResult,
    _plain,
    correct_table_columns,
)
from docrestore.processing.ppvl_evidence import LineEvidence, PageEvidence

_HEADERS = ("Group", "State", "Type", "Method", "Detail")


def _row(*cells: str) -> str:
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def _fixture() -> tuple[PageEvidence, list[LayoutRegion], str]:
    table = (
        "<table>"
        + "".join(
            (
                _row(*_HEADERS),
                _row("module-one", "open", "BETA", "one.dat", "detail-one"),
                _row("module-two", "open", "GAMMA", "two.dat", "detail-two"),
                _row(
                    "module-three",
                    "open",
                    "ALPHA",
                    "one.binBETAthree.binGAMMA",
                    "detail-three",
                ),
                _row("module-four", "open", "DELTA", "four.dat", "detail-four"),
            )
        )
        + "</table>"
    )
    lines: list[dict[str, object]] = []

    def add(column: int, y: int, value: str) -> None:
        x = 20 + 200 * column
        lines.append(
            {
                "bbox": [x, y, x + min(140, len(value) * 8), y + 20],
                "text": value,
                "score": 0.99,
            }
        )

    for col, header in enumerate(_HEADERS):
        add(col, 10, header)
    for row, y in ((1, 70), (2, 110), (3, 150), (4, 290)):
        for col, value in enumerate(
            (
                f"module-{('one', 'two', 'three', 'four')[row - 1]}",
                "open",
                ("BETA", "GAMMA", "ALPHA", "DELTA")[row - 1],
                ("one.dat", "two.dat", "one.bin", "four.dat")[row - 1],
                f"detail-{('one', 'two', 'three', 'four')[row - 1]}",
            )
        ):
            add(col, y, value)
    add(2, 190, "BETA")
    add(3, 190, "three.bin")
    add(2, 230, "GAMMA")
    evidence = PageEvidence.model_validate(
        {"input_sha256": "a" * 64, "layout": [], "lines": lines}
    )
    return evidence, [LayoutRegion((0, 0, 1000, 380), "table", table)], table


def _correct(
    evidence: PageEvidence, regions: list[LayoutRegion], text: str,
) -> CorrectionResult:
    return correct_table_columns(evidence, (0, 0, 1000, 380), regions, text, [])


def test_moves_only_evidenced_labels_and_preserves_original_characters() -> None:
    evidence, regions, table = _fixture()
    result = _correct(evidence, regions, table)
    (attempt,) = result.attempts
    assert attempt.status == "corrected"
    assert "<td>ALPHA<br>BETA<br>GAMMA</td>" in result.text
    assert "<td>one.bin<br>three.bin<br></td>" in result.text
    assert Counter(_plain(table)) == Counter(_plain(result.text))
    assert regions[0].content == table
    assert result.regions[0].content == result.text
    assert _correct(evidence, result.regions, result.text).text == result.text


def test_only_the_displayed_table_is_edited() -> None:
    evidence, regions, table = _fixture()
    example = f"````html\n{table}\n````"
    assert _correct(evidence, regions, example).text == example
    corrected = _correct(evidence, regions, table).text
    assert _correct(evidence, regions, example + "\n\n" + table).text == (
        example + "\n\n" + corrected
    )


@pytest.mark.parametrize(
    "problem",
    [
        "weak_line",
        "missing_token",
        "duplicate_line",
        "missing_anchor",
        "merged_row",
        "duplicate_table",
        "nested_html",
        "ambiguous_source",
        "excluded_area",
        "wrong_order",
        "duplicate_column_support",
        "line_crosses_row_boundary",
        "overlapping_values",
    ],
)
def test_ambiguous_evidence_leaves_content_unmodified(  # noqa: C901 — 分支分别模拟反例。
    problem: str,
) -> None:
    evidence, regions, table = _fixture()
    lines = list(evidence.lines)
    if problem == "weak_line":
        lines = [
            line.model_copy(update={"score": 0.96})
            if line.text == "three.bin"
            else line
            for line in lines
        ]
    elif problem == "missing_token":
        lines = [line for line in lines if line.text != "three.bin"]
    elif problem == "duplicate_line":
        line = next(line for line in lines if line.text == "three.bin")
        lines.append(line)
    elif problem == "missing_anchor":
        lines = [line for line in lines if line.text != "module-four"]
    elif problem == "merged_row":
        table = table.replace(
            "<td>module-three</td>", '<td rowspan="2">module-three</td>'
        )
        regions = [LayoutRegion(regions[0].bbox, "table", table)]
    elif problem == "duplicate_table":
        table = table + "\n" + table
    elif problem == "nested_html":
        table = table.replace("one.binBETA", "<span>one.bin</span>BETA")
        regions = [LayoutRegion(regions[0].bbox, "table", table)]
    elif problem == "ambiguous_source":
        line = next(line for line in lines if line.text == "one.bin")
        lines.append(line.model_copy(update={"text": "one.binBETA"}))
    elif problem == "wrong_order":
        line = next(line for line in lines if line.text == "three.bin")
        lines[lines.index(line)] = line.model_copy(
            update={"bbox": (620, 100, 700, 120)}
        )
    elif problem == "duplicate_column_support":
        line = next(line for line in lines if line.text == "detail-one")
        lines = [entry for entry in lines if not entry.text.startswith("detail-")]
        lines.extend([line, line])
    elif problem == "line_crosses_row_boundary":
        line = next(
            line for line in lines if line.text == "BETA" and line.bbox[1] == 190
        )
        lines[lines.index(line)] = line.model_copy(
            update={"bbox": (420, 140, 452, 160)}
        )
    elif problem == "overlapping_values":
        table = table.replace("one.binBETA", "one.binextra.binBETA")
        regions = [LayoutRegion(regions[0].bbox, "table", table)]
        lines.append(
            LineEvidence(bbox=(620, 150, 700, 170), text="extra.bin", score=0.99)
        )
    evidence = evidence.model_copy(update={"lines": lines})
    excluded = [(400, 130, 600, 260)] if problem == "excluded_area" else []
    result = correct_table_columns(
        evidence, (0, 0, 1000, 380), regions, table, excluded
    )
    assert result.text == table
    assert not any(attempt.status == "corrected" for attempt in result.attempts)


def test_bounding_box_crossing_column_boundary_is_not_moved() -> None:
    evidence, regions, table = _fixture()
    lines: list[LineEvidence] = list(evidence.lines)
    line = next(line for line in lines if line.text == "BETA" and line.bbox[1] == 190)
    lines[lines.index(line)] = line.model_copy(update={"bbox": (420, 190, 620, 210)})
    result = _correct(evidence.model_copy(update={"lines": lines}), regions, table)
    assert result.text == table


def test_missing_filename_is_reported_without_being_added() -> None:
    evidence, regions, table = _fixture()
    missing = LineEvidence(bbox=(620, 220, 700, 240), text="extra.dat", score=0.99)
    evidence = evidence.model_copy(update={"lines": [*evidence.lines, missing]})
    result = _correct(evidence, regions, table)
    (attempt,) = result.attempts
    assert attempt.status == "corrected"
    assert attempt.unmatched_line_indices == (len(evidence.lines) - 1,)
    assert missing.text not in result.text
    issues = audit_page(
        evidence, (1000, 380), None, (1000, 380), regions, table, result.text
    )
    (issue,) = [item for item in issues if item.code == "table_cell_missing"]
    assert issue.related == attempt.unmatched_line_indices


def test_vertical_gaps_preserve_label_and_value_alignment() -> None:
    evidence, regions, table = _fixture()
    table = table.replace(
        "one.binBETAthree.binGAMMA", "one.bintwo.binBETAthree.binGAMMA"
    )
    regions = [LayoutRegion(regions[0].bbox, "table", table)]
    extra = [
        LineEvidence(bbox=(620, 170, 680, 190), text="two.bin", score=0.99),
        LineEvidence(bbox=(620, 210, 700, 230), text="extra.dat", score=0.99),
    ]
    evidence = evidence.model_copy(update={"lines": [*evidence.lines, *extra]})
    result = _correct(evidence, regions, table)
    assert result.attempts[0].status == "corrected"
    assert "<td>ALPHA<br><br>BETA<br><br>GAMMA</td>" in result.text
    assert "<td>one.bin<br>two.bin<br>three.bin<br><br></td>" in result.text
    assert "extra.dat" not in result.text
