# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""托管本地 LLM 独立 review 证据/矩阵/case/oracle 防自证回归。"""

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
    POSITIVE_ORACLE_PATH,
    REVIEW_EVIDENCE_PATH,
    WIT04_MATERIALIZATION_PATH,
    WITNESS_RUNNER_CONTRACT_PATH,
    AtomicCaseSummary,
    MatrixSummary,
    MatrixValidationError,
    PositiveOracleSummary,
    ReviewEvidenceSummary,
    WitnessRunnerSummary,
    Wit04MaterializationSummary,
    load_atomic_case_manifest,
    load_matrix,
    load_positive_policy_oracle,
    load_review_evidence,
    load_witness_runner_contract,
    load_wit04_materialization,
    validate_atomic_case_manifest,
    validate_matrix,
    validate_positive_policy_oracle,
    validate_review_evidence,
    validate_witness_runner_contract,
    validate_wit04_materialization,
)


ROOT = Path(__file__).parents[2]
CHECKER_PATH = ROOT / "scripts/check_managed_local_llm_review_matrix.py"
EXPORTER_PATH = ROOT / "scripts/export_managed_local_llm_contracts.py"
RUNNER_PATH = ROOT / "scripts/run_managed_local_llm_review_witness.py"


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
            f"{cast(str, finding['reviewed_commit'])}:{cast(str, location['path'])}"
        )
        completed = subprocess.run(  # noqa: S603
            ["git", "show", revision_path],  # noqa: S607
            check=True,
            cwd=ROOT,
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
        materialized_fixtures=12,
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
    cases[:] = [case for case in cases if case["edge_ref"] != "CM-STATUS-001:E04"]

    with pytest.raises(MatrixValidationError, match="case template 数量"):
        validate_atomic_case_manifest(manifest, matrix=matrix)


def test_wit_01_rejects_parameter_domain_quantifier_shrink() -> None:
    matrix = load_matrix()
    manifest = deepcopy(load_atomic_case_manifest())
    domains = cast(list[dict[str, object]], manifest["parameter_domains"])
    domain = next(
        item for item in domains if item["id"] == "DOMAIN-OPERATION-LEGAL-TRANSITION"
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


def _oracle_policy_table(
    oracle: dict[str, object],
    table_id: str,
) -> dict[str, object]:
    tables = cast(list[dict[str, object]], oracle["policy_tables"])
    return next(table for table in tables if table["id"] == table_id)


def test_wit_02_freezes_independent_positive_policy_oracle() -> None:
    matrix = load_matrix()
    atomic_manifest = load_atomic_case_manifest()
    summary = validate_positive_policy_oracle(
        load_positive_policy_oracle(),
        matrix=matrix,
        atomic_manifest=atomic_manifest,
    )
    assert POSITIVE_ORACLE_PATH.parent == MATRIX_PATH.parent
    assert summary == PositiveOracleSummary(
        value_sets=8,
        policy_tables=34,
        predicate_bindings=31,
        positive_checkpoints=38,
        positive_flows=12,
    )


def test_wit_02_rejects_consumed_upload_as_new_attempt_predecessor() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    table = _oracle_policy_table(oracle, "POLICY-UPLOAD-HISTORY")
    rows = cast(list[list[str]], table["rows"])
    new_attempt = next(row for row in rows if row[0] == "new_attempt")
    new_attempt[1] = "consumed"

    with pytest.raises(MatrixValidationError, match="invalid predecessor"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_keeps_egress_only_saga_generation_free() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    table = _oracle_policy_table(oracle, "POLICY-SAGA-AUTHORITY")
    rows = cast(list[list[str]], table["rows"])
    egress_only = next(row for row in rows if row[0] == "egress_only_no_refine")
    egress_only[2] = "required_exact_active"

    with pytest.raises(MatrixValidationError, match="egress-only saga"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_stopping_capability_has_one_non_ready_projection() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    table = _oracle_policy_table(oracle, "POLICY-CAPABILITY-PROJECTION")
    rows = cast(list[list[str]], table["rows"])
    stopping = next(row for row in rows if row[0] == "stopping")
    stopping[1] = "true"
    stopping[2] = "LOCAL_LLM_READY"

    with pytest.raises(MatrixValidationError, match="唯一非 READY 投影"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_operation_lease_cannot_be_reserved() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    table = _oracle_policy_table(oracle, "POLICY-LEASE-AUTHORITY")
    rows = cast(list[list[str]], table["rows"])
    service_operation = next(row for row in rows if row[1] == "GLOBAL-SERVICE")
    service_operation[4] = "reserved"

    with pytest.raises(MatrixValidationError, match="不得 reserved"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_calibration_id_and_source_remain_globally_unique() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    table = _oracle_policy_table(oracle, "POLICY-CALIBRATION-SNAPSHOT")
    rows = cast(list[list[str]], table["rows"])
    source_operation = next(row for row in rows if row[0] == "source_operation_id")
    source_operation[2] = "duplicate_allowed"

    with pytest.raises(MatrixValidationError, match="calibration uniqueness"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_upload_snapshot_allows_at_most_one_latest_active_attempt() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    table = _oracle_policy_table(oracle, "POLICY-UPLOAD-SNAPSHOT")
    rows = cast(list[list[str]], table["rows"])
    live_import = next(
        row for row in rows if row[0] == "nonterminal_import_with_active_attempt"
    )
    live_import[1] = "2"

    with pytest.raises(MatrixValidationError, match="snapshot cardinality"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_exclusive_lease_conflicts_with_existing_shared_lease() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    table = _oracle_policy_table(oracle, "POLICY-LEASE-COMPATIBILITY")
    rows = cast(list[list[str]], table["rows"])
    shared_then_exclusive = next(
        row for row in rows if row[:3] == ["shared", "exclusive", "different_owner"]
    )
    shared_then_exclusive[3] = "allow"

    with pytest.raises(MatrixValidationError, match="lease compatibility"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_predicates_and_positive_flows_are_bidirectional() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    bindings = cast(list[object], oracle["predicate_bindings"])
    bindings.pop()

    with pytest.raises(MatrixValidationError, match="predicate binding"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_positive_checkpoint_cannot_claim_rejection_or_execution() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    checkpoints = cast(list[dict[str, object]], oracle["positive_checkpoints"])
    checkpoints[0]["expected_result"] = "REJECT"

    with pytest.raises(MatrixValidationError, match="只能声明 ACCEPT"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_02_oracle_cannot_become_exporter_owned() -> None:
    oracle = deepcopy(load_positive_policy_oracle())
    independence = cast(dict[str, object], oracle["independence_contract"])
    independence["oracle_may_be_generated"] = True

    with pytest.raises(MatrixValidationError, match="不得由 exporter 生成"):
        validate_positive_policy_oracle(
            oracle,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
        )


def test_wit_03_routes_every_checkpoint_and_atomic_spec_without_execution() -> None:
    matrix = load_matrix()
    atomic_manifest = load_atomic_case_manifest()
    oracle = load_positive_policy_oracle()
    summary = validate_witness_runner_contract(
        load_witness_runner_contract(),
        matrix=matrix,
        atomic_manifest=atomic_manifest,
        oracle=oracle,
    )
    assert WITNESS_RUNNER_CONTRACT_PATH.parent == MATRIX_PATH.parent
    assert summary == WitnessRunnerSummary(
        entrypoint_routes=11,
        fixture_files=12,
        positive_observations=38,
        error_surface_bindings=84,
        planned_atomic_cases=438,
        executed_atomic_cases=0,
    )


def test_wit_03_fixture_cannot_declare_its_own_expectations() -> None:
    contract = deepcopy(load_witness_runner_contract())
    independence = cast(dict[str, object], contract["independence_contract"])
    independence["fixture_may_declare_expectations"] = True

    with pytest.raises(MatrixValidationError, match="不得反向声明期望"):
        validate_witness_runner_contract(
            contract,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
            oracle=load_positive_policy_oracle(),
        )


def test_wit_03_positive_saga_observation_cannot_be_weakened_to_accept() -> None:
    contract = deepcopy(load_witness_runner_contract())
    observations = cast(list[dict[str, object]], contract["positive_observations"])
    observation = next(
        item
        for item in observations
        if item["checkpoint_ref"] == "CHECK-EGRESS-ONLY-TASK-02"
    )
    observation["target_result"] = "ACCEPT"

    with pytest.raises(MatrixValidationError, match="正例 target result 漂移"):
        validate_witness_runner_contract(
            contract,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
            oracle=load_positive_policy_oracle(),
        )


def test_wit_03_error_surfaces_cover_every_expected_error_once() -> None:
    contract = deepcopy(load_witness_runner_contract())
    groups = cast(list[dict[str, object]], contract["error_surface_groups"])
    semantic = next(item for item in groups if item["surface"] == "semantic_rejection")
    errors = cast(list[object], semantic["expected_errors"])
    errors.pop()

    with pytest.raises(MatrixValidationError, match="error surface 未覆盖"):
        validate_witness_runner_contract(
            contract,
            matrix=load_matrix(),
            atomic_manifest=load_atomic_case_manifest(),
            oracle=load_positive_policy_oracle(),
        )


def _validate_wit04(document: dict[str, object]) -> Wit04MaterializationSummary:
    return validate_wit04_materialization(
        document,
        matrix=load_matrix(),
        atomic_manifest=load_atomic_case_manifest(),
        oracle=load_positive_policy_oracle(),
        runner_contract=load_witness_runner_contract(),
    )


def test_wit_04_materializes_all_inputs_and_preserves_baseline_red_evidence() -> None:
    summary = _validate_wit04(load_wit04_materialization())
    assert WIT04_MATERIALIZATION_PATH.parent == MATRIX_PATH.parent
    assert summary == Wit04MaterializationSummary(
        materialized_fixtures=12,
        positive_executed=16,
        positive_passed=8,
        atomic_executed=17,
        atomic_passed=15,
        atomic_blocked=421,
    )


def test_wit_04_fixture_digest_cannot_drift() -> None:
    materialization = deepcopy(load_wit04_materialization())
    fixture_files = cast(list[dict[str, object]], materialization["fixture_files"])
    fixture_files[0]["sha256"] = "0" * 64

    with pytest.raises(MatrixValidationError, match="内容摘要漂移"):
        _validate_wit04(materialization)


def test_wit_04_execution_cannot_be_promoted_to_green_by_metadata() -> None:
    materialization = deepcopy(load_wit04_materialization())
    execution = cast(dict[str, object], materialization["baseline_execution"])
    execution["status"] = "GREEN"

    with pytest.raises(MatrixValidationError, match="baseline 红态报告"):
        _validate_wit04(materialization)


def test_wit_04_execution_is_bound_to_the_exact_runner_bytes() -> None:
    materialization = deepcopy(load_wit04_materialization())
    execution = cast(dict[str, object], materialization["baseline_execution"])
    execution["runner_sha256"] = "0" * 64

    with pytest.raises(MatrixValidationError, match="runner 摘要漂移"):
        _validate_wit04(materialization)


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
        module.startswith("docrestore.managed_local_llm") for module in imported_modules
    )


def test_wit_03_plan_has_no_static_production_import() -> None:
    tree = ast.parse(RUNNER_PATH.read_text(encoding="utf-8"))
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_modules.add(node.module)
    assert not any(
        module.startswith("docrestore.managed_local_llm") for module in imported_modules
    )


def test_exporter_does_not_own_the_independent_matrix() -> None:
    exporter = EXPORTER_PATH.read_text(encoding="utf-8")
    assert MATRIX_PATH.parent.name == "independent"
    assert "review-matrix-v1.json" not in exporter
    assert "review-witness-evidence-v1.json" not in exporter
    assert "atomic-case-manifest-v1.json" not in exporter
    assert "positive-policy-oracle-v1.json" not in exporter
    assert "witness-runner-contract-v1.json" not in exporter
    assert "wit-04-materialization-v1.json" not in exporter
    assert "fixtures/independent" not in exporter
