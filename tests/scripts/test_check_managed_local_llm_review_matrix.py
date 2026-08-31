# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""托管本地 LLM 独立 review 证据/矩阵/case 的防自证回归。"""

from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path
import subprocess
from typing import cast

import pytest

from scripts.check_managed_local_llm_review_matrix import (
    ATOMIC_CASE_PATH,
    MATRIX_PATH,
    REVIEW_EVIDENCE_PATH,
    AtomicCaseSummary,
    MatrixSummary,
    MatrixValidationError,
    ReviewEvidenceSummary,
    load_atomic_case_manifest,
    load_matrix,
    load_review_evidence,
    validate_atomic_case_manifest,
    validate_matrix,
    validate_review_evidence,
)


ROOT = Path(__file__).parents[2]
CHECKER_PATH = ROOT / "scripts/check_managed_local_llm_review_matrix.py"
EXPORTER_PATH = ROOT / "scripts/export_managed_local_llm_contracts.py"


def test_four_review_rounds_map_to_independent_completion_predicates() -> None:
    summary = validate_matrix(load_matrix())
    assert summary == MatrixSummary(
        review_findings=58,
        predicates=31,
        positive_flows=12,
        completion_edges=139,
    )


def test_wit_00_archives_all_review_evidence_with_honest_provenance() -> None:
    matrix = load_matrix()
    summary = validate_review_evidence(
        load_review_evidence(),
        matrix=matrix,
    )
    assert REVIEW_EVIDENCE_PATH.parent == MATRIX_PATH.parent
    assert summary == ReviewEvidenceSummary(
        findings=58,
        verbatim_findings=14,
        reconstructed_findings=44,
    )


def test_review_evidence_requires_full_comment_and_source_anchor() -> None:
    matrix = load_matrix()
    evidence = deepcopy(load_review_evidence())
    findings = cast(list[dict[str, object]], evidence["findings"])
    finding = next(item for item in findings if item["id"] == "R1-01")
    finding["full_comment"] = "只有摘要"

    with pytest.raises(MatrixValidationError, match="完整 review comment"):
        validate_review_evidence(evidence, matrix=matrix)


def test_review_evidence_fidelity_cannot_claim_missing_verbatim_source() -> None:
    matrix = load_matrix()
    evidence = deepcopy(load_review_evidence())
    findings = cast(list[dict[str, object]], evidence["findings"])
    finding = next(item for item in findings if item["id"] == "R1-01")
    finding["comment_fidelity"] = "verbatim"

    with pytest.raises(MatrixValidationError, match="fidelity 不诚实"):
        validate_review_evidence(evidence, matrix=matrix)


def test_review_source_anchors_exist_in_each_reviewed_commit() -> None:
    evidence = load_review_evidence()
    findings = cast(list[dict[str, object]], evidence["findings"])
    for finding in findings:
        location = cast(dict[str, object], finding["source_location"])
        revision_path = (
            f"{cast(str, finding['reviewed_commit'])}:"
            f"{cast(str, location['path'])}"
        )
        completed = subprocess.run(  # noqa: S603
            ["git", "show", revision_path],  # noqa: S607
            check=True,
            stdout=subprocess.PIPE,
        )
        line_count = len(completed.stdout.splitlines())
        assert cast(int, location["line_start"]) >= 1
        assert cast(int, location["line_end"]) <= line_count


def test_review_evidence_and_matrix_ids_must_remain_bidirectional() -> None:
    matrix = load_matrix()
    evidence = deepcopy(load_review_evidence())
    findings = cast(list[dict[str, object]], evidence["findings"])
    findings.pop()

    with pytest.raises(MatrixValidationError, match="ID 未双向闭合"):
        validate_review_evidence(evidence, matrix=matrix)


def test_wit_01_expands_every_edge_family_to_atomic_case_specs() -> None:
    matrix = load_matrix()
    summary = validate_atomic_case_manifest(
        load_atomic_case_manifest(),
        matrix=matrix,
    )
    assert ATOMIC_CASE_PATH.parent == MATRIX_PATH.parent
    assert summary == AtomicCaseSummary(
        edge_families=139,
        case_templates=144,
        atomic_cases=438,
        parameter_domains=29,
        planned_fixtures=12,
    )


def test_wit_01_quantified_domains_are_explicit_and_independent() -> None:
    manifest = load_atomic_case_manifest()
    domains = cast(list[dict[str, object]], manifest["parameter_domains"])
    member_counts = {
        cast(str, domain["id"]): len(cast(list[object], domain["members"]))
        for domain in domains
    }
    assert member_counts["DOMAIN-OPERATION-LEGAL-TRANSITION"] == 94
    assert member_counts["DOMAIN-CALIBRATION-INFERENCE-FIELD"] == 16
    assert member_counts["DOMAIN-READY-RESOURCE-KIND"] == 9
    assert member_counts["DOMAIN-MANDATORY-OPERATION"] == 8
    assert member_counts["DOMAIN-LEGACY-VERSION"] == 7


def test_wit_01_rejects_an_uncovered_completion_edge() -> None:
    matrix = load_matrix()
    manifest = deepcopy(load_atomic_case_manifest())
    cases = cast(list[dict[str, object]], manifest["case_templates"])
    cases[:] = [
        case
        for case in cases
        if case["edge_ref"] != "CM-STATUS-001:E04"
    ]

    with pytest.raises(MatrixValidationError, match="case template 数量"):
        validate_atomic_case_manifest(manifest, matrix=matrix)


def test_wit_01_rejects_parameter_domain_quantifier_shrink() -> None:
    matrix = load_matrix()
    manifest = deepcopy(load_atomic_case_manifest())
    domains = cast(list[dict[str, object]], manifest["parameter_domains"])
    domain = next(
        item
        for item in domains
        if item["id"] == "DOMAIN-OPERATION-LEGAL-TRANSITION"
    )
    members = cast(list[object], domain["members"])
    members.pop()

    with pytest.raises(MatrixValidationError, match="member 数量收缩"):
        validate_atomic_case_manifest(manifest, matrix=matrix)


def test_wit_01_requires_case_fixture_entrypoint_result_and_twin() -> None:
    matrix = load_matrix()
    manifest = deepcopy(load_atomic_case_manifest())
    cases = cast(list[dict[str, object]], manifest["case_templates"])
    case = next(item for item in cases if item["id"] == "CASE-RESPONSE-001-E01")
    del case["positive_twin_ref"]

    with pytest.raises(MatrixValidationError, match="字段不闭合"):
        validate_atomic_case_manifest(manifest, matrix=matrix)


def test_wit_01_cannot_move_rejection_to_a_later_unowned_layer() -> None:
    matrix = load_matrix()
    manifest = deepcopy(load_atomic_case_manifest())
    cases = cast(list[dict[str, object]], manifest["case_templates"])
    case = next(item for item in cases if item["id"] == "CASE-MODEL-001-E03")
    case["entrypoint"] = "ENTRY-REGISTRY"
    case["expected_layer"] = "semantic_snapshot"

    with pytest.raises(MatrixValidationError, match="不属于 predicate"):
        validate_atomic_case_manifest(manifest, matrix=matrix)


def test_review_and_predicate_mapping_must_remain_bidirectional() -> None:
    document = deepcopy(load_matrix())
    findings = cast(list[dict[str, object]], document["review_findings"])
    finding = next(item for item in findings if item["id"] == "R1-05")
    finding["predicate_refs"] = ["CM-GENERATION-OWNERSHIP-001"]

    with pytest.raises(MatrixValidationError, match="双向映射不闭合"):
        validate_matrix(document)


def test_checker_has_no_production_contract_import() -> None:
    tree = ast.parse(CHECKER_PATH.read_text(encoding="utf-8"))
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_modules.add(node.module)
    assert not any(
        module.startswith("docrestore.managed_local_llm")
        for module in imported_modules
    )


def test_exporter_does_not_own_the_independent_matrix() -> None:
    exporter = EXPORTER_PATH.read_text(encoding="utf-8")
    assert MATRIX_PATH.parent.name == "independent"
    assert "review-matrix-v1.json" not in exporter
    assert "review-witness-evidence-v1.json" not in exporter
    assert "atomic-case-manifest-v1.json" not in exporter
    assert "fixtures/independent" not in exporter
