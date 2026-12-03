# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""复核不能把未保留、篡改或来源不一致的候选标为已修正。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from docrestore.processing.ppvl_audit import AuditIssue
from docrestore.processing.ppvl_correction import correct_table_columns
from docrestore.canvas.audit import _AuditedPage, _verify_corrections
from tests.processing.test_ppvl_correction import _fixture


def _case(tmp_path: Path) -> tuple[_AuditedPage, Path]:
    evidence, regions, raw = _fixture()
    (attempt,) = correct_table_columns(
        evidence, (0, 0, 1000, 380), regions, raw, []
    ).attempts
    assert attempt.status == "corrected"
    issues = [
        AuditIssue("table_column_disagreement", "vl_region", 0),
        AuditIssue("vl_block_missing_final", "vl_region", 0),
        AuditIssue("table_cell_missing", "vl_region", 0),
    ]
    page = _AuditedPage(
        name="page.png",
        canvas=tmp_path / "canvas.png",
        canvas_sha256="a" * 64,
        source_sha256="b" * 64,
        pp_evidence_sha256="c" * 64,
        vl_input_sha256="d" * 64,
        vl_result_sha256="e" * 64,
        vl_runtime_fingerprint="synthetic",
        evidence=evidence,
        canvas_size=(1000, 380),
        excluded=[],
        issues=issues,
        missing_scores=0,
        crop_box=None,
        regions=regions,
        raw_text=raw,
        final_text=attempt.after,
    )
    path = tmp_path / "record.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "page": page.name,
                "raw_sha256": page.vl_result_sha256,
                "pp_evidence_sha256": page.pp_evidence_sha256,
                "vl_input_sha256": page.vl_input_sha256,
                "attempts": [
                    {
                        **asdict(attempt),
                        "before_sha256": attempt.before_sha256,
                        "after_sha256": attempt.after_sha256,
                    }
                ],
            }
        )
    )
    return page, path


def test_only_verified_and_retained_correction_resolves_related_issues(
    tmp_path: Path,
) -> None:
    page, path = _case(tmp_path)
    results, resolved = _verify_corrections(page, path)
    assert results[0]["status"] == "retained_in_final"
    assert set(resolved) == {0, 1}
    assert all(
        value.method == "exact_pp_table_correction" for value in resolved.values()
    )
    page.final_text = "other"
    results, resolved = _verify_corrections(page, path)
    assert results[0]["status"] == "not_retained_in_final"
    assert resolved == {}


def test_fenced_copy_cannot_verify_a_correction(tmp_path: Path) -> None:
    page, path = _case(tmp_path)
    page.final_text = f"~~~html\n{page.final_text}\n~~~"
    results, resolved = _verify_corrections(page, path)
    assert results[0]["status"] == "not_retained_in_final"
    assert resolved == {}


@pytest.mark.parametrize("tamper", ["source", "candidate", "digest"])
def test_altered_correction_evidence_is_rejected(tmp_path: Path, tamper: str) -> None:
    page, path = _case(tmp_path)
    record = json.loads(path.read_text())
    if tamper == "source":
        record["vl_input_sha256"] = "f" * 64
    elif tamper == "candidate":
        record["attempts"][0]["after"] += "changed"
        record["attempts"][0]["after_sha256"] = hashlib.sha256(
            record["attempts"][0]["after"].encode(),
        ).hexdigest()
    else:
        record["attempts"][0]["after_sha256"] = "f" * 64
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="纠错"):
        _verify_corrections(page, path)
