#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""独立校验托管本地 LLM review 矩阵、证据、case、oracle 与 runner。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
from itertools import product
import json
from pathlib import Path
import re
import sys
from typing import cast


ROOT = Path(__file__).resolve().parent.parent
MATRIX_PATH = (
    ROOT / "tests/managed_local_llm/fixtures/independent/review-matrix-v1.json"
)
REVIEW_EVIDENCE_PATH = MATRIX_PATH.parent / "review-witness-evidence-v1.json"
ATOMIC_CASE_PATH = MATRIX_PATH.parent / "atomic-case-manifest-v1.json"
POSITIVE_ORACLE_PATH = MATRIX_PATH.parent / "positive-policy-oracle-v1.json"
WITNESS_RUNNER_CONTRACT_PATH = MATRIX_PATH.parent / "witness-runner-contract-v1.json"
WIT04_MATERIALIZATION_PATH = MATRIX_PATH.parent / "wit-04-materialization-v1.json"
BASELINE_COMMIT = "169d2bcfa59af66a0be7cb23e943ac320afc7acb"

EXPECTED_ROUNDS = {
    "R1": ("169d2bcfa59af66a0be7cb23e943ac320afc7acb", 15),
    "R2": ("a882d5f15aee551d2639dd44b29f20e8cfbfea0b", 16),
    "R3": ("9c59acbb448ed9be16e3b11012e4e1796175f0db", 13),
    "R4": ("1cda9463ab55f2800ae450349c97684594c09f49", 14),
}
EXPECTED_FORBIDDEN_DERIVATIONS = {
    "backend/docrestore/managed_local_llm/contracts.py",
    "backend/docrestore/managed_local_llm/schema.py",
    "scripts/export_managed_local_llm_contracts.py",
    "tests/managed_local_llm/fixtures/v1/contract-golden-v1.json",
}
EXPECTED_DIMENSIONS = {
    "allocation_boundary",
    "authority",
    "forward_fk",
    "global_cardinality",
    "parser_resource_bound",
    "portable_schema",
    "public_projection",
    "recovery",
    "resource_lifecycle",
    "reverse_fk",
    "secret_lifecycle",
    "shape",
    "transition",
}
EXPECTED_VALIDATION_LAYERS = {
    "cli_envelope",
    "draft_2020_12",
    "preparse",
    "quality_gate",
    "response_envelope",
    "semantic_snapshot",
    "transition_history",
    "typed_shape",
}
EXPECTED_WORKFLOWS = {
    "calibration",
    "canonical_input",
    "catalog_artifact",
    "conformance_gate",
    "idempotency_ledger",
    "import_upload",
    "lease_admission",
    "legacy_migration",
    "operation_lifecycle",
    "ownership_resource",
    "policy_resolution",
    "public_projection",
    "selection_generation",
    "task_saga",
}
EXPECTED_FLOW_IDS = {
    "FLOW-CALIBRATE-CONFIRM",
    "FLOW-EGRESS-ONLY-TASK",
    "FLOW-EMPTY-CATALOG",
    "FLOW-FAILURE-RECOVERY",
    "FLOW-IMPORT",
    "FLOW-INSTALL",
    "FLOW-LEGACY",
    "FLOW-MANAGED-TASK",
    "FLOW-NO-REFINE",
    "FLOW-SELECT-START-STOP",
    "FLOW-STRICT-INPUT",
    "FLOW-SWITCH-ROLLBACK",
}
EXPECTED_FIXTURE_FLOWS = {
    "FIXTURE-CALIBRATE-CONFIRM": "FLOW-CALIBRATE-CONFIRM",
    "FIXTURE-EGRESS-ONLY-TASK": "FLOW-EGRESS-ONLY-TASK",
    "FIXTURE-EMPTY-CATALOG": "FLOW-EMPTY-CATALOG",
    "FIXTURE-FAILURE-RECOVERY": "FLOW-FAILURE-RECOVERY",
    "FIXTURE-IMPORT": "FLOW-IMPORT",
    "FIXTURE-INSTALL": "FLOW-INSTALL",
    "FIXTURE-LEGACY": "FLOW-LEGACY",
    "FIXTURE-MANAGED-TASK": "FLOW-MANAGED-TASK",
    "FIXTURE-NO-REFINE": "FLOW-NO-REFINE",
    "FIXTURE-SELECT-START-STOP": "FLOW-SELECT-START-STOP",
    "FIXTURE-STRICT-INPUT": "FLOW-STRICT-INPUT",
    "FIXTURE-SWITCH-ROLLBACK": "FLOW-SWITCH-ROLLBACK",
}
EXPECTED_ENTRYPOINT_LAYERS = {
    "ENTRY-CLI": "cli_envelope",
    "ENTRY-DRAFT": "draft_2020_12",
    "ENTRY-HISTORY": "transition_history",
    "ENTRY-LEGACY": "semantic_snapshot",
    "ENTRY-PREPARSE": "preparse",
    "ENTRY-PROJECTION": "semantic_snapshot",
    "ENTRY-QUALITY": "quality_gate",
    "ENTRY-REGISTRY": "semantic_snapshot",
    "ENTRY-RESPONSE": "response_envelope",
    "ENTRY-SAGA": "semantic_snapshot",
    "ENTRY-TYPED": "typed_shape",
}
EXPECTED_DOMAIN_MEMBER_COUNTS = {
    "DOMAIN-CANONICAL-STRUCTURE-LIMIT": 2,
    "DOMAIN-PARSER-REJECTION-SURFACE": 4,
    "DOMAIN-UNKNOWN-STATE-SHAPE": 3,
    "DOMAIN-LEGACY-VERSION": 7,
    "DOMAIN-LEGACY-SHAPE-DRIFT": 3,
    "DOMAIN-DECIMAL-CONTEXT": 3,
    "DOMAIN-MODEL-INVALID-SEGMENT": 4,
    "DOMAIN-MANDATORY-OPERATION": 8,
    "DOMAIN-ARTIFACT-IDENTITY-FIELD": 8,
    "DOMAIN-CALIBRATION-INFERENCE-FIELD": 16,
    "DOMAIN-GENERATION-PRESENCE": 2,
    "DOMAIN-CALIBRATION-UNIQUE-KEY": 2,
    "DOMAIN-READY-RESOURCE-KIND": 9,
    "DOMAIN-TERMINAL-OPERATION-STATE": 3,
    "DOMAIN-LIVE-LEASE-STATE": 2,
    "DOMAIN-UPLOAD-ACTIVE-STATE": 2,
    "DOMAIN-PONR-OPERATION-KIND": 15,
    "DOMAIN-POLICY-EPOCH-DIRECTION": 2,
    "DOMAIN-PAUSE-RESUME-ACTION": 2,
    "DOMAIN-DOWNLOAD-OPERATION-KIND": 2,
    "DOMAIN-NON-DOWNLOAD-PARENT-KIND": 2,
    "DOMAIN-GLOBAL-LEASE-KIND": 3,
    "DOMAIN-LIVE-DOWNLOAD-OBLIGATION": 2,
    "DOMAIN-NONREADY-GENERATION-STATE": 3,
    "DOMAIN-RESPONSE-ROOT": 2,
    "DOMAIN-DECLARED-NEGATIVE": 17,
    "DOMAIN-GENERATED-ASSET": 6,
    "DOMAIN-QUALITY-RUNNER": 2,
    "DOMAIN-OPERATION-LEGAL-TRANSITION": 94,
}
EXPECTED_EDGE_FAMILIES = 139
EXPECTED_CASE_TEMPLATES = 144
EXPECTED_ATOMIC_CASES = 438
EXPECTED_PARAMETER_DOMAIN_DIGEST = (
    "2298d64d15f086b18605117facad7921b9e7a8deba0dce0477e622a64833a3e4"
)
EXPECTED_CASE_TEMPLATE_DIGEST = (
    "815c92b64be6bc334c1f57299768acbbd9092513d7f4eef5ed76e557cd47ad97"
)
EXPECTED_ATOMIC_ID_DIGEST = (
    "08488232b3e52af986ba75b428cf3830becad990a093094abd0eec63a6019de8"
)
EXPECTED_ORACLE_SET_MEMBER_COUNTS = {
    "SET-ARTIFACT-IDENTITY-FIELD": 8,
    "SET-INFERENCE-IDENTITY-FIELD": 16,
    "SET-LEGACY-VERSION": 7,
    "SET-LLM-MODE": 4,
    "SET-MANDATORY-OPERATION": 8,
    "SET-OPERATION-KIND": 15,
    "SET-READY-GENERATION-RESOURCE": 9,
    "SET-TERMINAL-OPERATION-STATE": 3,
}
EXPECTED_ORACLE_TABLE_ROW_COUNTS = {
    "POLICY-CANONICAL-RESOURCE-LIMIT": 7,
    "POLICY-CANONICAL-SHAPE": 8,
    "POLICY-MODEL-NAME-GRAMMAR": 2,
    "POLICY-STATE-TRANSITION": 36,
    "POLICY-OPERATION-PHASE-PATH": 15,
    "POLICY-OPERATION-EPOCH": 3,
    "POLICY-OPERATION-ACTION": 9,
    "POLICY-UPLOAD-HISTORY": 5,
    "POLICY-UPLOAD-SNAPSHOT": 3,
    "POLICY-DURABLE-PROVENANCE": 6,
    "POLICY-CALIBRATION-SNAPSHOT": 7,
    "POLICY-IDEMPOTENCY-LEDGER": 3,
    "POLICY-LICENSE-BINDING": 4,
    "POLICY-IDENTITY-BINDING": 7,
    "POLICY-SEMANTIC-BUDGET": 3,
    "POLICY-CATALOG-AUTHORITY": 5,
    "POLICY-GENERATION-OWNERSHIP": 7,
    "POLICY-RESOURCE-LIFECYCLE": 6,
    "POLICY-LEASE-AUTHORITY": 6,
    "POLICY-LEASE-COMPATIBILITY": 5,
    "POLICY-DOWNLOAD-OBLIGATION": 4,
    "POLICY-MODE-PROFILE": 8,
    "POLICY-SAGA-DECISION": 12,
    "POLICY-SAGA-AUTHORITY": 4,
    "POLICY-SERVICE-PROJECTION": 15,
    "POLICY-CAPABILITY-PROJECTION": 5,
    "POLICY-STATUS-PROJECTION": 5,
    "POLICY-RESPONSE-BINDING": 3,
    "POLICY-VALIDATION-ROOT": 6,
    "POLICY-QUALITY-ASSET-OWNERSHIP": 11,
    "POLICY-LEGACY-SHAPE": 7,
    "POLICY-LEGACY-RESOLUTION": 5,
    "POLICY-ERROR-NORMALIZATION": 4,
    "POLICY-SELECTION-FINGERPRINT": 3,
}
EXPECTED_ORACLE_FORBIDDEN_DERIVATIONS = {
    "backend/docrestore/managed_local_llm",
    "scripts/export_managed_local_llm_contracts.py",
    "tests/managed_local_llm/fixtures/v1",
}
EXPECTED_ORACLE_VALUE_SET_DIGEST = (
    "db5db9d56a4c71d78fe33fea2fb45babed216bf79b28658f0c3b3fd06e22199f"
)
EXPECTED_ORACLE_POLICY_TABLE_DIGEST = (
    "2e141487457d782675fe007592d7db17eeb95d26c038d84ac05cec4180b00844"
)
EXPECTED_ORACLE_PREDICATE_BINDING_DIGEST = (
    "a99efbebcd80c112b42f6c16a734bb8c24b24326057c980d1c5c65cc7003f335"
)
EXPECTED_ORACLE_CHECKPOINT_DIGEST = (
    "83a2689ca106862c6efc13974c026add0c138d6e2c6a804ee7c5da2f54a4cf3e"
)
EXPECTED_ORACLE_FLOW_DIGEST = (
    "58c9391f66d6f21fd521f1292f649215ab392bc4cb4fdd61865e1b2fb9eb9bfd"
)
EXPECTED_RUNNER_CONTRACT_DIGEST = (
    "82867b358cfbaf0cb2d35b144b14d810c56239a8135936f77acc28b7a6767e1a"
)
EXPECTED_WIT04_MATERIALIZATION_DIGEST = (
    "8b85c79b97360398b336bd60806094cc8603aacf576998957adccd7d292324d2"
)
EXPECTED_POSITIVE_TARGET_RESULTS = {
    "CHECK-MANAGED-TASK-02": "PROMOTE",
    "CHECK-MANAGED-TASK-03": "RETAIN",
    "CHECK-EGRESS-ONLY-TASK-02": "PROMOTE",
}
ROOT_KEYS = {
    "$comment",
    "baseline_commit",
    "candidate_status",
    "independence_contract",
    "matrix_id",
    "positive_flows",
    "predicates",
    "required_dimensions",
    "required_validation_layers",
    "required_workflows",
    "review_findings",
    "review_rounds",
    "schema_version",
}
ROUND_KEYS = {"finding_count", "id", "reviewed_commit"}
FLOW_KEYS = {"description", "id", "workflow_refs"}
PREDICATE_KEYS = {
    "completion_edges",
    "dimensions",
    "id",
    "positive_flow_refs",
    "review_refs",
    "statement",
    "validation_layers",
    "workflow",
}
FINDING_KEYS = {"id", "oracle", "predicate_refs", "priority", "summary"}
INDEPENDENCE_KEYS = {
    "authoritative_inputs",
    "checker_may_import_production",
    "forbidden_derivations",
    "freeze_rule",
    "matrix_may_be_generated",
}
EVIDENCE_ROOT_KEYS = {
    "$comment",
    "baseline_commit",
    "capture_policy",
    "evidence_id",
    "findings",
    "review_rounds",
    "schema_version",
}
CAPTURE_POLICY_KEYS = {
    "comment_fidelity",
    "design_ref_semantics",
    "line_semantics",
    "retention_rule",
}
EVIDENCE_ROUND_KEYS = {"finding_count", "id", "reviewed_commit", "sources"}
EVIDENCE_SOURCE_KEYS = {"id", "kind", "reference"}
EVIDENCE_FINDING_KEYS = {
    "comment_fidelity",
    "design_refs",
    "evidence_refs",
    "full_comment",
    "id",
    "priority",
    "reviewed_commit",
    "round_id",
    "source_location",
    "title",
}
SOURCE_LOCATION_KEYS = {"line_end", "line_start", "path"}
ATOMIC_ROOT_KEYS = {
    "$comment",
    "baseline_commit",
    "case_templates",
    "entrypoints",
    "expansion_contract",
    "fixture_specs",
    "manifest_id",
    "manifest_status",
    "parameter_domains",
    "schema_version",
    "source_matrix_id",
}
EXPANSION_CONTRACT_KEYS = {
    "atomic_id_format",
    "domain_order",
    "edge_coverage",
    "execution_claim",
}
FIXTURE_SPEC_KEYS = {"description", "id", "positive_flow_ref", "status"}
ENTRYPOINT_KEYS = {"description", "id", "validation_layer"}
PARAMETER_DOMAIN_KEYS = {"authority", "id", "members"}
PARAMETER_MEMBER_KEYS = {"id", "value"}
CASE_TEMPLATE_KEYS = {
    "action",
    "edge_ref",
    "entrypoint",
    "expected_error",
    "expected_layer",
    "expected_result",
    "fixture_ref",
    "id",
    "parameter_domain_refs",
    "positive_twin_ref",
    "review_refs",
}
ORACLE_ROOT_KEYS = {
    "$comment",
    "baseline_commit",
    "independence_contract",
    "oracle_id",
    "oracle_status",
    "policy_tables",
    "positive_checkpoints",
    "positive_flow_oracles",
    "predicate_bindings",
    "schema_version",
    "source_case_manifest_id",
    "source_matrix_id",
    "value_sets",
}
ORACLE_INDEPENDENCE_KEYS = {
    "authoritative_inputs",
    "checker_may_import_production",
    "coverage_inputs",
    "execution_claim",
    "forbidden_derivations",
    "oracle_may_be_generated",
    "runner_may_override_oracle",
}
ORACLE_VALUE_SET_KEYS = {"authority_refs", "id", "members"}
ORACLE_POLICY_TABLE_KEYS = {
    "authority_refs",
    "columns",
    "id",
    "rows",
    "semantics",
}
ORACLE_PREDICATE_BINDING_KEYS = {"oracle_refs", "predicate_ref"}
ORACLE_CHECKPOINT_KEYS = {
    "entrypoint_ref",
    "expected_result",
    "flow_ref",
    "id",
    "policy_refs",
    "sequence",
    "statement",
}
ORACLE_FLOW_KEYS = {"checkpoint_refs", "fixture_ref", "flow_ref"}
RUNNER_ROOT_KEYS = {
    "$comment",
    "baseline_commit",
    "entrypoint_routes",
    "error_surface_groups",
    "fixture_files",
    "fixture_protocol",
    "independence_contract",
    "positive_observations",
    "result_protocol",
    "runner_id",
    "runner_status",
    "schema_version",
    "source_case_manifest_id",
    "source_matrix_id",
    "source_oracle_id",
}
RUNNER_INDEPENDENCE_KEYS = {
    "execution_claim",
    "fixture_may_declare_expectations",
    "missing_fixture_outcome",
    "oracle_and_manifest_read_only",
    "plan_mode_may_import_production",
    "production_import_phase",
}
RUNNER_FIXTURE_PROTOCOL_KEYS = {
    "derivation_placeholder_keys",
    "document_placeholder_key",
    "fixture_status",
    "forbidden_keys",
    "invocation_keys",
    "parameter_placeholder_keys",
    "root_keys",
    "schema_version",
}
RUNNER_RESULT_PROTOCOL_KEYS = {
    "atomic_execution_claim",
    "conformance_failure_exit",
    "materialization_incomplete_exit",
    "positive_gate",
    "report_forbidden_fields",
    "success_exit",
}
RUNNER_FIXTURE_FILE_KEYS = {"fixture_ref", "flow_ref", "path"}
RUNNER_ENTRYPOINT_ROUTE_KEYS = {
    "adapter",
    "allowed_operations",
    "allowed_results",
    "entrypoint_ref",
    "validation_layer",
}
RUNNER_POSITIVE_OBSERVATION_KEYS = {"checkpoint_ref", "target_result"}
RUNNER_ERROR_SURFACE_KEYS = {"expected_errors", "surface"}
WIT04_ROOT_KEYS = {
    "$comment",
    "baseline_commit",
    "baseline_execution",
    "fixture_files",
    "independence_contract",
    "materialization_id",
    "materialization_status",
    "schema_version",
    "source_case_manifest_id",
    "source_matrix_id",
    "source_oracle_id",
    "source_runner_id",
}
WIT04_INDEPENDENCE_KEYS = {
    "coverage_inputs",
    "fixture_may_declare_expectations",
    "forbidden_semantic_derivations",
    "generated_asset_access",
    "large_boundary_materialization",
    "semantic_authoritative_inputs",
}
WIT04_FIXTURE_FILE_KEYS = {
    "atomic_cases",
    "bytes",
    "case_templates",
    "fixture_ref",
    "flow_ref",
    "path",
    "positive_checkpoints",
    "sha256",
}
WIT04_EXECUTION_KEYS = {
    "atomic_blocked",
    "atomic_executed",
    "atomic_passed",
    "candidate_production_commit",
    "command",
    "execution_date",
    "failures",
    "materialized_fixtures",
    "positive_executed",
    "positive_passed",
    "report_protocol",
    "runner_sha256",
    "status",
}
WIT04_FAILURE_KEYS = {
    "invocation_id",
    "kind",
    "observed_result",
    "observed_surface",
    "reason",
}

ROUND_ID = re.compile(r"R[1-4]")
FINDING_ID = re.compile(r"R[1-4]-[0-9]{2}")
FLOW_ID = re.compile(r"FLOW-[A-Z0-9-]+")
PREDICATE_ID = re.compile(r"CM-[A-Z0-9-]+-[0-9]{3}")
EVIDENCE_SOURCE_ID = re.compile(r"SRC-R[1-4]-[A-Z0-9-]+")
FIXTURE_ID = re.compile(r"FIXTURE-[A-Z0-9-]+")
ENTRYPOINT_ID = re.compile(r"ENTRY-[A-Z0-9-]+")
DOMAIN_ID = re.compile(r"DOMAIN-[A-Z0-9-]+")
DOMAIN_MEMBER_ID = re.compile(r"[A-Z0-9-]+")
CASE_ID = re.compile(r"CASE-[A-Z0-9-]+-E[0-9]{2}(?:-[A-Z0-9-]+)?")
EDGE_REF = re.compile(r"CM-[A-Z0-9-]+-[0-9]{3}:E[0-9]{2}")
EXPECTED_TOKEN = re.compile(r"[A-Z][A-Z0-9_]*")
ORACLE_SET_ID = re.compile(r"SET-[A-Z0-9-]+")
ORACLE_POLICY_ID = re.compile(r"POLICY-[A-Z0-9-]+")
ORACLE_CHECKPOINT_ID = re.compile(r"CHECK-[A-Z0-9-]+-[0-9]{2}")
ORACLE_COLUMN_ID = re.compile(r"[a-z][a-z0-9_]*")
ORACLE_AUTHORITY_REF = re.compile(
    r"(?:design:§[0-9]+(?:\.[0-9]+)?|review:R[1-4]-[0-9]{2})",
)


class MatrixValidationError(ValueError):
    """矩阵结构、覆盖关系或独立性契约不成立。"""


@dataclass(frozen=True)
class MatrixSummary:
    """独立矩阵的结构化计数。"""

    review_findings: int
    predicates: int
    positive_flows: int
    completion_edges: int


@dataclass(frozen=True)
class ReviewEvidenceSummary:
    """四轮 review 原始/重建证据归档计数。"""

    findings: int
    verbatim_findings: int
    reconstructed_findings: int


@dataclass(frozen=True)
class AtomicCaseSummary:
    """WIT-01 case template 与参数域展开计数。"""

    edge_families: int
    case_templates: int
    atomic_cases: int
    parameter_domains: int
    materialized_fixtures: int


@dataclass(frozen=True)
class PositiveOracleSummary:
    """WIT-02 独立正向 policy/oracle 的结构化计数。"""

    value_sets: int
    policy_tables: int
    predicate_bindings: int
    positive_checkpoints: int
    positive_flows: int


@dataclass(frozen=True)
class WitnessRunnerSummary:
    """WIT-03 分层 runner 的路由与计划计数。"""

    entrypoint_routes: int
    fixture_files: int
    positive_observations: int
    error_surface_bindings: int
    planned_atomic_cases: int
    executed_atomic_cases: int


@dataclass(frozen=True)
class Wit04MaterializationSummary:
    """WIT-04 已物化 fixture 与 baseline 首次执行计数。"""

    materialized_fixtures: int
    positive_executed: int
    positive_passed: int
    atomic_executed: int
    atomic_passed: int
    atomic_blocked: int


def _reject_duplicate_pairs(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise MatrixValidationError(f"JSON 存在重复 member: {key}")
        result[key] = value
    return result


def _mapping(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise MatrixValidationError(f"{label} 必须为字符串键 object")
    return cast(dict[str, object], value)


def _sequence(value: object, *, label: str) -> list[object]:
    if not isinstance(value, list):
        raise MatrixValidationError(f"{label} 必须为 array")
    return cast(list[object], value)


def _string(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise MatrixValidationError(f"{label} 必须为非空字符串")
    return value


def _integer(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MatrixValidationError(f"{label} 必须为整数")
    return value


def _strings(
    value: object,
    *,
    label: str,
    require_sorted: bool = True,
) -> tuple[str, ...]:
    items = _sequence(value, label=label)
    result = tuple(_string(item, label=f"{label}[]") for item in items)
    if not result:
        raise MatrixValidationError(f"{label} 不得为空")
    if len(set(result)) != len(result):
        raise MatrixValidationError(f"{label} 存在重复值")
    if require_sorted and result != tuple(sorted(result)):
        raise MatrixValidationError(f"{label} 必须按字节序排序")
    return result


def _strings_allow_empty(
    value: object,
    *,
    label: str,
    require_sorted: bool = True,
) -> tuple[str, ...]:
    items = _sequence(value, label=label)
    result = tuple(_string(item, label=f"{label}[]") for item in items)
    if len(set(result)) != len(result):
        raise MatrixValidationError(f"{label} 存在重复值")
    if require_sorted and result != tuple(sorted(result)):
        raise MatrixValidationError(f"{label} 必须按字节序排序")
    return result


def _exact_keys(
    value: dict[str, object],
    expected: set[str],
    *,
    label: str,
) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise MatrixValidationError(
            f"{label} 字段不闭合；missing={missing}, extra={extra}",
        )


def _stable_json_digest(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_matrix(path: Path = MATRIX_PATH) -> dict[str, object]:
    """严格读取独立矩阵，不允许 BOM、重复 member 或非 object 根。"""

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise MatrixValidationError("矩阵不得包含 UTF-8 BOM")
    parsed = cast(
        object,
        json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(
                MatrixValidationError(f"矩阵包含非法数值: {value}"),
            ),
        ),
    )
    return _mapping(parsed, label="matrix")


def load_review_evidence(
    path: Path = REVIEW_EVIDENCE_PATH,
) -> dict[str, object]:
    """严格读取 review witness 证据归档。"""

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise MatrixValidationError("review evidence 不得包含 UTF-8 BOM")
    parsed = cast(
        object,
        json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(
                MatrixValidationError(
                    f"review evidence 包含非法数值: {value}",
                ),
            ),
        ),
    )
    return _mapping(parsed, label="review_evidence")


def load_atomic_case_manifest(
    path: Path = ATOMIC_CASE_PATH,
) -> dict[str, object]:
    """严格读取 WIT-01 原子 case manifest。"""

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise MatrixValidationError("atomic case manifest 不得包含 UTF-8 BOM")
    parsed = cast(
        object,
        json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(
                MatrixValidationError(
                    f"atomic case manifest 包含非法数值: {value}",
                ),
            ),
        ),
    )
    return _mapping(parsed, label="atomic_case_manifest")


def load_positive_policy_oracle(
    path: Path = POSITIVE_ORACLE_PATH,
) -> dict[str, object]:
    """严格读取 WIT-02 独立正向 policy/oracle。"""

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise MatrixValidationError("positive policy oracle 不得包含 UTF-8 BOM")
    parsed = cast(
        object,
        json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(
                MatrixValidationError(
                    f"positive policy oracle 包含非法数值: {value}",
                ),
            ),
        ),
    )
    return _mapping(parsed, label="positive_policy_oracle")


def load_witness_runner_contract(
    path: Path = WITNESS_RUNNER_CONTRACT_PATH,
) -> dict[str, object]:
    """严格读取 WIT-03 runner contract，不导入被测 production module。"""

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise MatrixValidationError("witness runner contract 不得包含 UTF-8 BOM")
    parsed = cast(
        object,
        json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(
                MatrixValidationError(
                    f"witness runner contract 包含非法数值: {value}",
                ),
            ),
        ),
    )
    return _mapping(parsed, label="witness_runner_contract")


def load_wit04_materialization(
    path: Path = WIT04_MATERIALIZATION_PATH,
) -> dict[str, object]:
    """严格读取 WIT-04 物化与 baseline 执行证据。"""

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise MatrixValidationError("WIT-04 materialization 不得包含 UTF-8 BOM")
    parsed = cast(
        object,
        json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(
                MatrixValidationError(
                    f"WIT-04 materialization 包含非法数值: {value}",
                ),
            ),
        ),
    )
    return _mapping(parsed, label="wit04_materialization")


def _matrix_finding_metadata(
    matrix: dict[str, object],
) -> dict[str, tuple[str, str]]:
    """提取矩阵 finding 的 round/priority，供证据双向核对。"""

    result: dict[str, tuple[str, str]] = {}
    for index, raw_finding in enumerate(
        _sequence(matrix["review_findings"], label="review_findings"),
    ):
        finding = _mapping(raw_finding, label=f"review_findings[{index}]")
        finding_id = _string(finding["id"], label=f"review_findings[{index}].id")
        priority = _string(finding["priority"], label=f"{finding_id}.priority")
        result[finding_id] = (finding_id[:2], priority)
    return result


def validate_review_evidence(
    document: dict[str, object],
    *,
    matrix: dict[str, object],
) -> ReviewEvidenceSummary:
    """验证 58 条 witness 的来源、完整评论、锚点与矩阵 ID 闭合。"""

    _exact_keys(document, EVIDENCE_ROOT_KEYS, label="review_evidence")
    if document["schema_version"] != 1:
        raise MatrixValidationError("review evidence schema_version 必须为 1")
    if document["evidence_id"] != ("managed-local-llm-d0-review-witness-evidence-v1"):
        raise MatrixValidationError("review evidence_id 不匹配")
    if document["baseline_commit"] != BASELINE_COMMIT:
        raise MatrixValidationError("review evidence baseline_commit 不匹配")
    marker = _string(document["$comment"], label="review_evidence.$comment")
    if "LicenseRef-DocRestore-Commercial" not in marker:
        raise MatrixValidationError("review evidence 缺商业 SPDX 标记")

    capture_policy = _mapping(
        document["capture_policy"],
        label="review_evidence.capture_policy",
    )
    _exact_keys(
        capture_policy,
        CAPTURE_POLICY_KEYS,
        label="review_evidence.capture_policy",
    )
    for key in sorted(CAPTURE_POLICY_KEYS):
        _string(capture_policy[key], label=f"capture_policy.{key}")

    round_rows = _sequence(
        document["review_rounds"],
        label="review_evidence.review_rounds",
    )
    observed_rounds: dict[str, tuple[str, int]] = {}
    source_rounds: dict[str, str] = {}
    source_kinds: dict[str, str] = {}
    for index, raw_round in enumerate(round_rows):
        round_row = _mapping(raw_round, label=f"evidence_rounds[{index}]")
        _exact_keys(
            round_row,
            EVIDENCE_ROUND_KEYS,
            label=f"evidence_rounds[{index}]",
        )
        round_id = _string(round_row["id"], label=f"evidence_rounds[{index}].id")
        if ROUND_ID.fullmatch(round_id) is None or round_id in observed_rounds:
            raise MatrixValidationError(f"非法或重复 evidence round: {round_id}")
        observed_rounds[round_id] = (
            _string(
                round_row["reviewed_commit"],
                label=f"{round_id}.reviewed_commit",
            ),
            _integer(round_row["finding_count"], label=f"{round_id}.finding_count"),
        )
        for source_index, raw_source in enumerate(
            _sequence(round_row["sources"], label=f"{round_id}.sources"),
        ):
            source = _mapping(
                raw_source,
                label=f"{round_id}.sources[{source_index}]",
            )
            _exact_keys(
                source,
                EVIDENCE_SOURCE_KEYS,
                label=f"{round_id}.sources[{source_index}]",
            )
            source_id = _string(source["id"], label=f"{round_id}.source.id")
            if (
                EVIDENCE_SOURCE_ID.fullmatch(source_id) is None
                or source_id in source_rounds
            ):
                raise MatrixValidationError(
                    f"非法或重复 evidence source ID: {source_id}",
                )
            source_kind = _string(
                source["kind"],
                label=f"{source_id}.kind",
            )
            if source_kind not in {
                "accepted_ledger",
                "accepted_review_output",
                "repair_diff",
            }:
                raise MatrixValidationError(f"{source_id} kind 非法")
            _string(source["reference"], label=f"{source_id}.reference")
            source_rounds[source_id] = round_id
            source_kinds[source_id] = source_kind
    if observed_rounds != EXPECTED_ROUNDS:
        raise MatrixValidationError("evidence 四轮 commit/count 与冻结基线不符")

    matrix_findings = _matrix_finding_metadata(matrix)
    evidence_ids: set[str] = set()
    source_refs_seen: set[str] = set()
    fidelity_counts: Counter[str] = Counter()
    finding_counts: Counter[str] = Counter()
    finding_rows = _sequence(
        document["findings"],
        label="review_evidence.findings",
    )
    for index, raw_finding in enumerate(finding_rows):
        finding = _mapping(raw_finding, label=f"evidence_findings[{index}]")
        _exact_keys(
            finding,
            EVIDENCE_FINDING_KEYS,
            label=f"evidence_findings[{index}]",
        )
        finding_id = _string(finding["id"], label=f"evidence_findings[{index}].id")
        if FINDING_ID.fullmatch(finding_id) is None or finding_id in evidence_ids:
            raise MatrixValidationError(f"非法或重复 evidence finding: {finding_id}")
        round_id = _string(finding["round_id"], label=f"{finding_id}.round_id")
        if round_id != finding_id[:2]:
            raise MatrixValidationError(f"{finding_id} round_id 不匹配")
        if finding["reviewed_commit"] != EXPECTED_ROUNDS[round_id][0]:
            raise MatrixValidationError(f"{finding_id} reviewed_commit 不匹配")
        priority = _string(finding["priority"], label=f"{finding_id}.priority")
        if matrix_findings.get(finding_id) != (round_id, priority):
            raise MatrixValidationError(f"{finding_id} 与独立矩阵 metadata 不一致")
        title = _string(finding["title"], label=f"{finding_id}.title")
        full_comment = _string(
            finding["full_comment"],
            label=f"{finding_id}.full_comment",
        )
        if len(title) < 8 or len(full_comment) < 80:
            raise MatrixValidationError(f"{finding_id} 未保存完整 review comment")
        fidelity = _string(
            finding["comment_fidelity"],
            label=f"{finding_id}.comment_fidelity",
        )
        expected_fidelity = "verbatim" if round_id == "R4" else "reconstructed"
        if fidelity != expected_fidelity:
            raise MatrixValidationError(f"{finding_id} comment fidelity 不诚实")

        location = _mapping(
            finding["source_location"],
            label=f"{finding_id}.source_location",
        )
        _exact_keys(
            location,
            SOURCE_LOCATION_KEYS,
            label=f"{finding_id}.source_location",
        )
        source_path = _string(location["path"], label=f"{finding_id}.source.path")
        path = Path(source_path)
        if path.is_absolute() or ".." in path.parts or source_path.startswith(".git/"):
            raise MatrixValidationError(f"{finding_id} source path 非法")
        line_start = _integer(
            location["line_start"],
            label=f"{finding_id}.source.line_start",
        )
        line_end = _integer(
            location["line_end"],
            label=f"{finding_id}.source.line_end",
        )
        if line_start < 1 or line_end < line_start:
            raise MatrixValidationError(f"{finding_id} source line range 非法")

        design_refs = _strings(
            finding["design_refs"],
            label=f"{finding_id}.design_refs",
            require_sorted=False,
        )
        if not all(
            item.startswith("docs/zh/managed-local-llm-design.md#")
            for item in design_refs
        ):
            raise MatrixValidationError(f"{finding_id} design ref 非法")
        evidence_refs = _strings(
            finding["evidence_refs"],
            label=f"{finding_id}.evidence_refs",
        )
        if any(source_rounds.get(source_id) != round_id for source_id in evidence_refs):
            raise MatrixValidationError(
                f"{finding_id} 引用了错误轮次的 evidence source"
            )
        referenced_kinds = {source_kinds[source_id] for source_id in evidence_refs}
        expected_kinds = (
            {"accepted_review_output"}
            if fidelity == "verbatim"
            else {"accepted_ledger", "repair_diff"}
        )
        if referenced_kinds != expected_kinds:
            raise MatrixValidationError(f"{finding_id} provenance 不完整")
        source_refs_seen.update(evidence_refs)
        evidence_ids.add(finding_id)
        finding_counts[round_id] += 1
        fidelity_counts[fidelity] += 1

    if evidence_ids != set(matrix_findings):
        raise MatrixValidationError("review evidence 与矩阵 finding ID 未双向闭合")
    expected_counts = {
        round_id: count for round_id, (_commit, count) in EXPECTED_ROUNDS.items()
    }
    if dict(finding_counts) != expected_counts:
        raise MatrixValidationError("review evidence finding 数量未保持 15/16/13/14")
    if source_refs_seen != set(source_rounds):
        raise MatrixValidationError("存在未被 finding 引用的 evidence source")
    return ReviewEvidenceSummary(
        findings=len(evidence_ids),
        verbatim_findings=fidelity_counts["verbatim"],
        reconstructed_findings=fidelity_counts["reconstructed"],
    )


def _matrix_case_metadata(
    matrix: dict[str, object],
) -> dict[str, tuple[set[str], set[str], set[str], str]]:
    """把 139 条 completion edge 固定为可被 case 引用的稳定 ref。"""

    result: dict[str, tuple[set[str], set[str], set[str], str]] = {}
    for index, raw_predicate in enumerate(
        _sequence(matrix["predicates"], label="predicates"),
    ):
        predicate = _mapping(raw_predicate, label=f"predicates[{index}]")
        predicate_id = _string(
            predicate["id"],
            label=f"predicates[{index}].id",
        )
        layers = set(
            _strings(
                predicate["validation_layers"],
                label=f"{predicate_id}.validation_layers",
            ),
        )
        positive_flows = set(
            _strings(
                predicate["positive_flow_refs"],
                label=f"{predicate_id}.positive_flow_refs",
            ),
        )
        review_refs = set(
            _strings(
                predicate["review_refs"],
                label=f"{predicate_id}.review_refs",
            ),
        )
        edges = _strings(
            predicate["completion_edges"],
            label=f"{predicate_id}.completion_edges",
            require_sorted=False,
        )
        for edge_index, edge_text in enumerate(edges, start=1):
            edge_ref = f"{predicate_id}:E{edge_index:02d}"
            result[edge_ref] = (
                layers,
                positive_flows,
                review_refs,
                edge_text,
            )
    return result


def validate_atomic_case_manifest(
    document: dict[str, object],
    *,
    matrix: dict[str, object],
) -> AtomicCaseSummary:
    """验证 WIT-01 将 139 个 family 无歧义展开为稳定原子 case。"""

    _exact_keys(document, ATOMIC_ROOT_KEYS, label="atomic_case_manifest")
    if document["schema_version"] != 1:
        raise MatrixValidationError("atomic case schema_version 必须为 1")
    if document["manifest_id"] != "managed-local-llm-d0-atomic-case-manifest-v1":
        raise MatrixValidationError("atomic case manifest_id 不匹配")
    if document["baseline_commit"] != BASELINE_COMMIT:
        raise MatrixValidationError("atomic case baseline_commit 不匹配")
    if document["source_matrix_id"] != matrix["matrix_id"]:
        raise MatrixValidationError("atomic case source_matrix_id 不匹配")
    if document["manifest_status"] != (
        "spec_frozen_fixtures_materialized_execution_red"
    ):
        raise MatrixValidationError("WIT-01/04 物化状态漂移")
    marker = _string(document["$comment"], label="atomic_case_manifest.$comment")
    if "LicenseRef-DocRestore-Commercial" not in marker:
        raise MatrixValidationError("atomic case manifest 缺商业 SPDX 标记")

    expansion = _mapping(
        document["expansion_contract"],
        label="atomic_case_manifest.expansion_contract",
    )
    _exact_keys(
        expansion,
        EXPANSION_CONTRACT_KEYS,
        label="atomic_case_manifest.expansion_contract",
    )
    for key in sorted(EXPANSION_CONTRACT_KEYS):
        _string(expansion[key], label=f"expansion_contract.{key}")
    execution_claim = cast(str, expansion["execution_claim"])
    if (
        "17 atomic executed" not in execution_claim
        or "15 passed" not in execution_claim
        or "421 blocked" not in execution_claim
        or "不得" not in execution_claim
    ):
        raise MatrixValidationError("WIT-01 execution claim 必须明确不宣称 passed")

    matrix_flows = {
        _string(flow["id"], label="positive_flow.id")
        for flow in (
            _mapping(raw, label="positive_flow")
            for raw in _sequence(matrix["positive_flows"], label="positive_flows")
        )
    }
    fixtures: dict[str, str] = {}
    fixture_rows = _sequence(
        document["fixture_specs"],
        label="atomic_case_manifest.fixture_specs",
    )
    for index, raw_fixture in enumerate(fixture_rows):
        fixture = _mapping(raw_fixture, label=f"fixture_specs[{index}]")
        _exact_keys(fixture, FIXTURE_SPEC_KEYS, label=f"fixture_specs[{index}]")
        fixture_id = _string(fixture["id"], label=f"fixture_specs[{index}].id")
        if FIXTURE_ID.fullmatch(fixture_id) is None or fixture_id in fixtures:
            raise MatrixValidationError(f"非法或重复 fixture spec: {fixture_id}")
        flow_ref = _string(
            fixture["positive_flow_ref"],
            label=f"{fixture_id}.positive_flow_ref",
        )
        if flow_ref not in matrix_flows:
            raise MatrixValidationError(f"{fixture_id} 引用未知 positive flow")
        if fixture["status"] != "materialized_wit_04":
            raise MatrixValidationError(f"{fixture_id} WIT-04 状态不是已物化")
        _string(fixture["description"], label=f"{fixture_id}.description")
        fixtures[fixture_id] = flow_ref
    if fixtures != EXPECTED_FIXTURE_FLOWS:
        raise MatrixValidationError("WIT-01 fixture spec 集合或 flow 绑定漂移")

    entrypoints: dict[str, str] = {}
    for index, raw_entrypoint in enumerate(
        _sequence(document["entrypoints"], label="atomic_case_manifest.entrypoints"),
    ):
        entrypoint = _mapping(raw_entrypoint, label=f"entrypoints[{index}]")
        _exact_keys(entrypoint, ENTRYPOINT_KEYS, label=f"entrypoints[{index}]")
        entrypoint_id = _string(
            entrypoint["id"],
            label=f"entrypoints[{index}].id",
        )
        if (
            ENTRYPOINT_ID.fullmatch(entrypoint_id) is None
            or entrypoint_id in entrypoints
        ):
            raise MatrixValidationError(f"非法或重复 entrypoint: {entrypoint_id}")
        layer = _string(
            entrypoint["validation_layer"],
            label=f"{entrypoint_id}.validation_layer",
        )
        _string(entrypoint["description"], label=f"{entrypoint_id}.description")
        entrypoints[entrypoint_id] = layer
    if entrypoints != EXPECTED_ENTRYPOINT_LAYERS:
        raise MatrixValidationError("WIT-01 entrypoint/layer 集合漂移")

    domains: dict[str, tuple[str, ...]] = {}
    domain_rows = _sequence(
        document["parameter_domains"],
        label="atomic_case_manifest.parameter_domains",
    )
    observed_domain_order: list[str] = []
    for index, raw_domain in enumerate(domain_rows):
        domain = _mapping(raw_domain, label=f"parameter_domains[{index}]")
        _exact_keys(
            domain,
            PARAMETER_DOMAIN_KEYS,
            label=f"parameter_domains[{index}]",
        )
        domain_id = _string(domain["id"], label=f"parameter_domains[{index}].id")
        if DOMAIN_ID.fullmatch(domain_id) is None or domain_id in domains:
            raise MatrixValidationError(f"非法或重复 parameter domain: {domain_id}")
        authority = _string(domain["authority"], label=f"{domain_id}.authority")
        if any(path in authority for path in EXPECTED_FORBIDDEN_DERIVATIONS):
            raise MatrixValidationError(f"{domain_id} authority 来自禁止的同源 oracle")
        members: list[str] = []
        values: set[str] = set()
        for member_index, raw_member in enumerate(
            _sequence(domain["members"], label=f"{domain_id}.members"),
        ):
            member = _mapping(
                raw_member,
                label=f"{domain_id}.members[{member_index}]",
            )
            _exact_keys(
                member,
                PARAMETER_MEMBER_KEYS,
                label=f"{domain_id}.members[{member_index}]",
            )
            member_id = _string(
                member["id"],
                label=f"{domain_id}.members[{member_index}].id",
            )
            value = _string(
                member["value"],
                label=f"{domain_id}.{member_id}.value",
            )
            if DOMAIN_MEMBER_ID.fullmatch(member_id) is None or member_id in members:
                raise MatrixValidationError(f"{domain_id} member ID 非法或重复")
            if value in values:
                raise MatrixValidationError(f"{domain_id} member value 重复")
            members.append(member_id)
            values.add(value)
        domains[domain_id] = tuple(members)
        observed_domain_order.append(domain_id)
    if tuple(observed_domain_order) != tuple(EXPECTED_DOMAIN_MEMBER_COUNTS):
        raise MatrixValidationError("WIT-01 parameter domain 顺序/集合漂移")
    observed_domain_counts = {
        domain_id: len(members) for domain_id, members in domains.items()
    }
    if observed_domain_counts != EXPECTED_DOMAIN_MEMBER_COUNTS:
        raise MatrixValidationError("WIT-01 parameter domain member 数量收缩或漂移")
    if _stable_json_digest(domain_rows) != EXPECTED_PARAMETER_DOMAIN_DIGEST:
        raise MatrixValidationError("WIT-01 parameter domain 内容或稳定 ID 漂移")

    edge_metadata = _matrix_case_metadata(matrix)
    if len(edge_metadata) != EXPECTED_EDGE_FAMILIES:
        raise MatrixValidationError("matrix completion edge family 数量不再是 139")
    template_ids: set[str] = set()
    covered_edges: set[str] = set()
    used_domains: set[str] = set()
    covered_reviews: set[str] = set()
    atomic_ids: set[str] = set()
    template_rows = _sequence(
        document["case_templates"],
        label="atomic_case_manifest.case_templates",
    )
    for index, raw_template in enumerate(template_rows):
        template = _mapping(raw_template, label=f"case_templates[{index}]")
        _exact_keys(
            template,
            CASE_TEMPLATE_KEYS,
            label=f"case_templates[{index}]",
        )
        case_id = _string(template["id"], label=f"case_templates[{index}].id")
        if CASE_ID.fullmatch(case_id) is None or case_id in template_ids:
            raise MatrixValidationError(f"非法或重复 case template ID: {case_id}")
        edge_ref = _string(template["edge_ref"], label=f"{case_id}.edge_ref")
        if EDGE_REF.fullmatch(edge_ref) is None or edge_ref not in edge_metadata:
            raise MatrixValidationError(f"{case_id} 引用未知 completion edge")
        expected_prefix = "CASE-" + edge_ref.removeprefix("CM-").replace(":", "-")
        if not (
            case_id == expected_prefix or case_id.startswith(expected_prefix + "-")
        ):
            raise MatrixValidationError(f"{case_id} 未稳定绑定自身 edge_ref")
        predicate_layers, predicate_flows, predicate_reviews, _edge_text = (
            edge_metadata[edge_ref]
        )

        fixture_ref = _string(template["fixture_ref"], label=f"{case_id}.fixture_ref")
        if fixture_ref not in fixtures:
            raise MatrixValidationError(f"{case_id} 引用未知 fixture spec")
        positive_twin = _string(
            template["positive_twin_ref"],
            label=f"{case_id}.positive_twin_ref",
        )
        if (
            fixtures[fixture_ref] != positive_twin
            or positive_twin not in predicate_flows
        ):
            raise MatrixValidationError(
                f"{case_id} positive twin/fixture 未绑定 predicate"
            )
        action = _string(template["action"], label=f"{case_id}.action")
        if len(action) < 12:
            raise MatrixValidationError(f"{case_id} mutation/action 描述不完整")

        case_entrypoint = _string(
            template["entrypoint"],
            label=f"{case_id}.entrypoint",
        )
        expected_layer = _string(
            template["expected_layer"],
            label=f"{case_id}.expected_layer",
        )
        if entrypoints.get(case_entrypoint) != expected_layer:
            raise MatrixValidationError(f"{case_id} entrypoint/layer 不一致")
        if expected_layer not in predicate_layers:
            raise MatrixValidationError(f"{case_id} expected layer 不属于 predicate")
        expected_result = _string(
            template["expected_result"],
            label=f"{case_id}.expected_result",
        )
        expected_error = _string(
            template["expected_error"],
            label=f"{case_id}.expected_error",
        )
        if (
            EXPECTED_TOKEN.fullmatch(expected_result) is None
            or EXPECTED_TOKEN.fullmatch(expected_error) is None
        ):
            raise MatrixValidationError(f"{case_id} expected result/error 非稳定 token")
        if (expected_result == "REJECT") != (expected_error != "NONE"):
            raise MatrixValidationError(f"{case_id} reject/error 预期不闭合")

        review_refs = set(
            _strings(template["review_refs"], label=f"{case_id}.review_refs"),
        )
        if review_refs != predicate_reviews:
            raise MatrixValidationError(f"{case_id} review refs 未完整继承 predicate")
        covered_reviews.update(review_refs)

        domain_refs = _strings_allow_empty(
            template["parameter_domain_refs"],
            label=f"{case_id}.parameter_domain_refs",
            require_sorted=False,
        )
        if any(domain_ref not in domains for domain_ref in domain_refs):
            raise MatrixValidationError(f"{case_id} 引用未知 parameter domain")
        used_domains.update(domain_refs)
        member_products = (
            product(*(domains[domain_ref] for domain_ref in domain_refs))
            if domain_refs
            else [()]
        )
        for member_tuple in member_products:
            suffix = ",".join(
                f"{domain_ref}={member_id}"
                for domain_ref, member_id in zip(
                    domain_refs,
                    member_tuple,
                    strict=True,
                )
            )
            atomic_id = case_id if not suffix else f"{case_id}[{suffix}]"
            if atomic_id in atomic_ids:
                raise MatrixValidationError(f"重复 atomic case ID: {atomic_id}")
            atomic_ids.add(atomic_id)
        template_ids.add(case_id)
        covered_edges.add(edge_ref)

    if len(template_ids) != EXPECTED_CASE_TEMPLATES:
        raise MatrixValidationError("WIT-01 case template 数量不再是 144")
    if _stable_json_digest(template_rows) != EXPECTED_CASE_TEMPLATE_DIGEST:
        raise MatrixValidationError("WIT-01 case template 内容或预期漂移")
    if covered_edges != set(edge_metadata):
        missing = sorted(set(edge_metadata) - covered_edges)
        extra = sorted(covered_edges - set(edge_metadata))
        raise MatrixValidationError(
            f"WIT-01 completion edge 未闭合；missing={missing}, extra={extra}",
        )
    if used_domains != set(domains):
        raise MatrixValidationError("存在未被 case 使用或已丢失的 parameter domain")
    matrix_review_ids = set(_matrix_finding_metadata(matrix))
    if covered_reviews != matrix_review_ids:
        raise MatrixValidationError("WIT-01 atomic cases 未覆盖全部 review finding")
    if len(atomic_ids) != EXPECTED_ATOMIC_CASES:
        raise MatrixValidationError("WIT-01 atomic case 展开数不再是 438")
    atomic_id_digest = hashlib.sha256(
        ("\n".join(sorted(atomic_ids)) + "\n").encode("utf-8"),
    ).hexdigest()
    if atomic_id_digest != EXPECTED_ATOMIC_ID_DIGEST:
        raise MatrixValidationError("WIT-01 atomic case 稳定 ID 集合漂移")
    return AtomicCaseSummary(
        edge_families=len(covered_edges),
        case_templates=len(template_ids),
        atomic_cases=len(atomic_ids),
        parameter_domains=len(domains),
        materialized_fixtures=len(fixtures),
    )


def validate_positive_policy_oracle(
    document: dict[str, object],
    *,
    matrix: dict[str, object],
    atomic_manifest: dict[str, object],
) -> PositiveOracleSummary:
    """验证 WIT-02 正向 oracle 的独立性、关系表与双向覆盖。"""

    _exact_keys(document, ORACLE_ROOT_KEYS, label="positive_policy_oracle")
    if document["schema_version"] != 1:
        raise MatrixValidationError("positive oracle schema_version 必须为 1")
    if document["oracle_id"] != "managed-local-llm-d0-positive-policy-oracle-v1":
        raise MatrixValidationError("positive oracle_id 不匹配")
    if document["baseline_commit"] != BASELINE_COMMIT:
        raise MatrixValidationError("positive oracle baseline_commit 不匹配")
    if document["source_matrix_id"] != matrix["matrix_id"]:
        raise MatrixValidationError("positive oracle source_matrix_id 不匹配")
    if document["source_case_manifest_id"] != atomic_manifest["manifest_id"]:
        raise MatrixValidationError("positive oracle source_case_manifest_id 不匹配")
    if document["oracle_status"] != (
        "positive_policy_frozen_fixtures_materialized_execution_red"
    ):
        raise MatrixValidationError("WIT-02/04 oracle 状态漂移")
    marker = _string(document["$comment"], label="positive_oracle.$comment")
    if "LicenseRef-DocRestore-Commercial" not in marker:
        raise MatrixValidationError("positive oracle 缺商业 SPDX 标记")

    independence = _mapping(
        document["independence_contract"],
        label="positive_oracle.independence_contract",
    )
    _exact_keys(
        independence,
        ORACLE_INDEPENDENCE_KEYS,
        label="positive_oracle.independence_contract",
    )
    if independence["oracle_may_be_generated"] is not False:
        raise MatrixValidationError("WIT-02 oracle 不得由 exporter 生成")
    if independence["checker_may_import_production"] is not False:
        raise MatrixValidationError("WIT-02 checker 不得导入 production contract")
    if independence["runner_may_override_oracle"] is not False:
        raise MatrixValidationError("WIT-03 runner 不得反向覆盖 WIT-02 oracle")
    authoritative_inputs = _strings(
        independence["authoritative_inputs"],
        label="positive_oracle.authoritative_inputs",
        require_sorted=False,
    )
    if authoritative_inputs != (
        "docs/zh/managed-local-llm-design.md",
        "tests/managed_local_llm/fixtures/independent/review-witness-evidence-v1.json",
    ):
        raise MatrixValidationError("WIT-02 authoritative inputs 不独立")
    coverage_inputs = set(
        _strings(
            independence["coverage_inputs"],
            label="positive_oracle.coverage_inputs",
            require_sorted=False,
        ),
    )
    if coverage_inputs != {
        "tests/managed_local_llm/fixtures/independent/review-matrix-v1.json",
        "tests/managed_local_llm/fixtures/independent/atomic-case-manifest-v1.json",
    }:
        raise MatrixValidationError("WIT-02 coverage inputs 不闭合")
    forbidden = set(
        _strings(
            independence["forbidden_derivations"],
            label="positive_oracle.forbidden_derivations",
        ),
    )
    if forbidden != EXPECTED_ORACLE_FORBIDDEN_DERIVATIONS:
        raise MatrixValidationError("WIT-02 forbidden derivations 未封锁同源 oracle")
    execution_claim = _string(
        independence["execution_claim"],
        label="positive_oracle.execution_claim",
    )
    if (
        "17 atomic executed" not in execution_claim
        or "15 passed" not in execution_claim
        or "421 blocked" not in execution_claim
        or "不得声明 D0 green" not in execution_claim
    ):
        raise MatrixValidationError("WIT-02 execution claim 不诚实")

    matrix_review_ids = set(_matrix_finding_metadata(matrix))

    def validate_authorities(value: object, *, label: str) -> tuple[str, ...]:
        authorities = _strings(value, label=label, require_sorted=False)
        if not any(item.startswith("design:") for item in authorities):
            raise MatrixValidationError(f"{label} 必须至少引用一条设计 MUST")
        for authority in authorities:
            if ORACLE_AUTHORITY_REF.fullmatch(authority) is None:
                raise MatrixValidationError(f"{label} 包含非法 authority: {authority}")
            if (
                authority.startswith("review:")
                and authority[7:] not in matrix_review_ids
            ):
                raise MatrixValidationError(f"{label} 引用未知 review finding")
        return authorities

    value_set_rows = _sequence(document["value_sets"], label="oracle.value_sets")
    value_sets: dict[str, tuple[str, ...]] = {}
    observed_value_set_order: list[str] = []
    for index, raw_value_set in enumerate(value_set_rows):
        value_set = _mapping(raw_value_set, label=f"value_sets[{index}]")
        _exact_keys(
            value_set,
            ORACLE_VALUE_SET_KEYS,
            label=f"value_sets[{index}]",
        )
        value_set_id = _string(value_set["id"], label=f"value_sets[{index}].id")
        if ORACLE_SET_ID.fullmatch(value_set_id) is None or value_set_id in value_sets:
            raise MatrixValidationError(f"非法或重复 oracle value set: {value_set_id}")
        validate_authorities(
            value_set["authority_refs"],
            label=f"{value_set_id}.authority_refs",
        )
        members = _strings(
            value_set["members"],
            label=f"{value_set_id}.members",
            require_sorted=False,
        )
        value_sets[value_set_id] = members
        observed_value_set_order.append(value_set_id)
    if tuple(observed_value_set_order) != tuple(EXPECTED_ORACLE_SET_MEMBER_COUNTS):
        raise MatrixValidationError("WIT-02 value set 顺序/集合漂移")
    if {
        value_set_id: len(members) for value_set_id, members in value_sets.items()
    } != EXPECTED_ORACLE_SET_MEMBER_COUNTS:
        raise MatrixValidationError("WIT-02 value set member 数量收缩或漂移")

    table_rows = _sequence(document["policy_tables"], label="oracle.policy_tables")
    table_columns: dict[str, tuple[str, ...]] = {}
    policy_tables: dict[str, tuple[tuple[str, ...], ...]] = {}
    observed_table_order: list[str] = []
    for index, raw_table in enumerate(table_rows):
        table = _mapping(raw_table, label=f"policy_tables[{index}]")
        _exact_keys(
            table,
            ORACLE_POLICY_TABLE_KEYS,
            label=f"policy_tables[{index}]",
        )
        table_id = _string(table["id"], label=f"policy_tables[{index}].id")
        if ORACLE_POLICY_ID.fullmatch(table_id) is None or table_id in policy_tables:
            raise MatrixValidationError(f"非法或重复 oracle policy table: {table_id}")
        validate_authorities(
            table["authority_refs"],
            label=f"{table_id}.authority_refs",
        )
        semantics = _string(table["semantics"], label=f"{table_id}.semantics")
        if len(semantics) < 24:
            raise MatrixValidationError(f"{table_id} semantics 描述不完整")
        columns = _strings(
            table["columns"],
            label=f"{table_id}.columns",
            require_sorted=False,
        )
        if any(ORACLE_COLUMN_ID.fullmatch(column) is None for column in columns):
            raise MatrixValidationError(f"{table_id} 包含非法 column ID")
        rows: list[tuple[str, ...]] = []
        for row_index, raw_row in enumerate(
            _sequence(table["rows"], label=f"{table_id}.rows"),
        ):
            row_values = _sequence(raw_row, label=f"{table_id}.rows[{row_index}]")
            if len(row_values) != len(columns):
                raise MatrixValidationError(f"{table_id} row/column 数不一致")
            row = tuple(
                _string(value, label=f"{table_id}.rows[{row_index}][]")
                for value in row_values
            )
            if row in rows:
                raise MatrixValidationError(f"{table_id} 包含重复 relation row")
            rows.append(row)
        if not rows:
            raise MatrixValidationError(f"{table_id} relation rows 不得为空")
        table_columns[table_id] = columns
        policy_tables[table_id] = tuple(rows)
        observed_table_order.append(table_id)
    if tuple(observed_table_order) != tuple(EXPECTED_ORACLE_TABLE_ROW_COUNTS):
        raise MatrixValidationError("WIT-02 policy table 顺序/集合漂移")
    if {
        table_id: len(rows) for table_id, rows in policy_tables.items()
    } != EXPECTED_ORACLE_TABLE_ROW_COUNTS:
        raise MatrixValidationError("WIT-02 policy table row 数量收缩或漂移")

    atomic_domains: dict[str, tuple[str, ...]] = {}
    for index, raw_domain in enumerate(
        _sequence(atomic_manifest["parameter_domains"], label="parameter_domains"),
    ):
        domain = _mapping(raw_domain, label=f"parameter_domains[{index}]")
        domain_id = _string(domain["id"], label=f"parameter_domains[{index}].id")
        values: list[str] = []
        for member_index, raw_member in enumerate(
            _sequence(domain["members"], label=f"{domain_id}.members"),
        ):
            member = _mapping(raw_member, label=f"{domain_id}.members[{member_index}]")
            values.append(
                _string(
                    member["value"],
                    label=f"{domain_id}.members[{member_index}].value",
                ),
            )
        atomic_domains[domain_id] = tuple(values)

    independent_set_pairs = {
        "SET-ARTIFACT-IDENTITY-FIELD": "DOMAIN-ARTIFACT-IDENTITY-FIELD",
        "SET-INFERENCE-IDENTITY-FIELD": "DOMAIN-CALIBRATION-INFERENCE-FIELD",
        "SET-MANDATORY-OPERATION": "DOMAIN-MANDATORY-OPERATION",
        "SET-OPERATION-KIND": "DOMAIN-PONR-OPERATION-KIND",
        "SET-READY-GENERATION-RESOURCE": "DOMAIN-READY-RESOURCE-KIND",
        "SET-TERMINAL-OPERATION-STATE": "DOMAIN-TERMINAL-OPERATION-STATE",
    }
    for set_id, domain_id in independent_set_pairs.items():
        if value_sets[set_id] != atomic_domains.get(domain_id):
            raise MatrixValidationError(
                f"WIT-02 {set_id} 与 WIT-01 全称域不一致",
            )

    named_set_refs = {
        cell
        for rows in policy_tables.values()
        for row in rows
        for cell in row
        if cell in value_sets
    }
    if named_set_refs != set(value_sets) - {
        "SET-LEGACY-VERSION",
        "SET-LLM-MODE",
    }:
        raise MatrixValidationError("WIT-02 value set 未被 policy table 完整反向引用")

    phase_table = "POLICY-OPERATION-PHASE-PATH"
    if table_columns[phase_table] != (
        "operation_kind",
        "path",
        "ponr_phase",
    ):
        raise MatrixValidationError("operation phase path columns 漂移")
    phase_edges: set[str] = set()
    phase_kinds: list[str] = []
    for operation_kind, path, ponr_phase in policy_tables[phase_table]:
        phases = tuple(path.split("|"))
        if (
            len(phases) < 3
            or phases[0] != "queued"
            or phases[-1] != "complete"
            or len(set(phases)) != len(phases)
            or ponr_phase not in phases
        ):
            raise MatrixValidationError(
                f"{operation_kind} operation phase path/PONR 不合法",
            )
        phase_kinds.append(operation_kind)
        for before, after in zip(phases, phases[1:], strict=False):
            edge = f"{operation_kind}:{before}->{after}"
            if edge in phase_edges:
                raise MatrixValidationError("重复 operation phase 相邻边")
            phase_edges.add(edge)
    if tuple(phase_kinds) != value_sets["SET-OPERATION-KIND"]:
        raise MatrixValidationError("operation kind 与 phase path 未双向闭合")
    expected_phase_edges = set(atomic_domains["DOMAIN-OPERATION-LEGAL-TRANSITION"])
    if len(phase_edges) != 94 or phase_edges != expected_phase_edges:
        raise MatrixValidationError(
            "WIT-02 phase path 未精确展开 WIT-01 的 94 条相邻边"
        )

    def rows_as_dicts(table_id: str) -> list[dict[str, str]]:
        columns = table_columns[table_id]
        return [dict(zip(columns, row, strict=True)) for row in policy_tables[table_id]]

    legacy_versions = tuple(
        row["version"] for row in rows_as_dicts("POLICY-LEGACY-SHAPE")
    )
    if legacy_versions != value_sets["SET-LEGACY-VERSION"]:
        raise MatrixValidationError("legacy version set 未被 shape policy 双向消费")
    mode_policy_modes = {row["mode"] for row in rows_as_dicts("POLICY-MODE-PROFILE")}
    if mode_policy_modes != set(value_sets["SET-LLM-MODE"]):
        raise MatrixValidationError("LLM mode set 未被 profile policy 双向消费")

    parser_limits = {
        row["limit_id"]: row["maximum"]
        for row in rows_as_dicts("POLICY-CANONICAL-RESOURCE-LIMIT")
    }
    if parser_limits != {
        "contract_json_bytes": "16777216",
        "canonical_container_depth": "64",
        "canonical_nodes": "100000",
        "canonical_string_characters": "8388608",
        "canonical_integer_minimum": "-9223372036854775808",
        "canonical_integer_maximum": "9223372036854775807",
        "legacy_json_bytes": "1048576",
    }:
        raise MatrixValidationError("WIT-02 parser resource bounds 漂移")
    if policy_tables["POLICY-MODEL-NAME-GRAMMAR"] != (
        (
            "segment",
            "1",
            "128",
            "ascii_alphanumeric",
            "ascii_alphanumeric_or_dot_underscore_plus_colon_hyphen",
            "slash",
            "true",
        ),
        ("complete_name", "1", "512", "segment_rule", "segment_rule", "slash", "true"),
    ):
        raise MatrixValidationError("WIT-02 model-name positive grammar 漂移")

    action_rows = rows_as_dicts("POLICY-OPERATION-ACTION")
    for action in ("pause", "resume"):
        matching = [row for row in action_rows if row["action"] == action]
        if len(matching) != 1 or matching[0]["parent_kinds"] != "install|update":
            raise MatrixValidationError("pause/resume 必须只绑定 install/update")

    download_rows = {
        row["event"]: row for row in rows_as_dicts("POLICY-DOWNLOAD-OBLIGATION")
    }
    if set(download_rows) != {
        "download_running",
        "outside_download",
        "pause_committed",
        "resume_committed",
    }:
        raise MatrixValidationError("download obligation event 域不完整")
    if (
        download_rows["download_running"]["egress_lease"] != "active_exclusive"
        or download_rows["download_running"]["network_producer"] != "owned"
        or download_rows["pause_committed"]["egress_lease"] != "released"
        or download_rows["pause_committed"]["network_producer"] != "absent"
        or download_rows["resume_committed"]["ordering"]
        != "lease_reacquired_before_producer"
    ):
        raise MatrixValidationError("download pause/resume obligation 顺序漂移")

    upload_rows = rows_as_dicts("POLICY-UPLOAD-HISTORY")
    new_attempt_rows = [row for row in upload_rows if row["event"] == "new_attempt"]
    if (
        len(new_attempt_rows) != 1
        or new_attempt_rows[0]["predecessor_state"] != "invalid"
    ):
        raise MatrixValidationError("new upload attempt 必须只来自 invalid predecessor")
    if any(row["predecessor_state"] == "consumed" for row in upload_rows):
        raise MatrixValidationError("consumed attempt 不得产生后继 token")
    upload_snapshot = {
        row["scenario"]: (
            row["active_attempt_count"],
            row["active_attempt_position"],
            row["creation_ledger_rule"],
        )
        for row in rows_as_dicts("POLICY-UPLOAD-SNAPSHOT")
    }
    if upload_snapshot != {
        "nonterminal_import_with_active_attempt": (
            "1",
            "highest_revision",
            "each_attempt_has_unique_ledger",
        ),
        "nonterminal_import_without_active_attempt": (
            "0",
            "NONE",
            "each_attempt_has_unique_ledger",
        ),
        "terminal_import": (
            "0",
            "NONE",
            "each_attempt_has_unique_ledger",
        ),
    }:
        raise MatrixValidationError("upload active-attempt snapshot cardinality 漂移")

    provenance_rows = rows_as_dicts("POLICY-DURABLE-PROVENANCE")
    confirmed_rows = [
        row
        for row in provenance_rows
        if row["durable_result"] == "calibration_confirmed"
    ]
    if len(confirmed_rows) != 1 or confirmed_rows[0]["required_operation_kind"] != (
        "confirm_calibration"
    ):
        raise MatrixValidationError(
            "confirmed calibration 缺显式 confirm operation provenance"
        )
    selection_kinds = {
        row["required_operation_kind"]
        for row in provenance_rows
        if row["durable_result"] == "selection_committed"
    }
    if selection_kinds != {"switch", "rollback"}:
        raise MatrixValidationError(
            "committed selection 缺显式 switch/rollback provenance"
        )

    calibration_snapshot = {
        row["invariant"]: row["required_value"]
        for row in rows_as_dicts("POLICY-CALIBRATION-SNAPSHOT")
    }
    if (
        calibration_snapshot.get("calibration_id") != "globally_unique"
        or calibration_snapshot.get("source_operation_id") != "globally_unique"
        or calibration_snapshot.get("confirmed_or_invalid_revision")
        != "typed_parent_revision_plus_1"
        or calibration_snapshot.get("inference_identity")
        != "SET-INFERENCE-IDENTITY-FIELD"
        or calibration_snapshot.get("identity_validation_trigger")
        != "unconditional_without_generation"
    ):
        raise MatrixValidationError(
            "calibration uniqueness/revision/identity oracle 漂移"
        )

    license_rows = rows_as_dicts("POLICY-LICENSE-BINDING")
    if any(
        (
            row["model_id"],
            row["license_digest"],
            row["catalog_digest"],
            row["acceptance_required"],
        )
        != ("exact", "exact", "exact", "true")
        for row in license_rows
    ):
        raise MatrixValidationError("artifact/install/import 许可接受绑定不精确")

    requested_identity_rows = [
        row
        for row in rows_as_dicts("POLICY-IDENTITY-BINDING")
        if row["subject"] == "resolved_requested_model_id"
    ]
    if len(requested_identity_rows) != 1 or (
        requested_identity_rows[0]["peer"],
        requested_identity_rows[0]["direction"],
        requested_identity_rows[0]["digest_rule"],
    ) != ("user_intent_and_committed_selection", "bidirectional", "exact"):
        raise MatrixValidationError(
            "resolved requested model 未绑定 intent/current selection"
        )

    lease_rows = rows_as_dicts("POLICY-LEASE-AUTHORITY")
    if any(
        "operation" in row["owner_class"] and row["acquisition_state"] != "active"
        for row in lease_rows
    ):
        raise MatrixValidationError("operation-owned 长租约不得 reserved")
    lease_compatibility = {
        (
            row["existing_mode"],
            row["requested_mode"],
            row["owner_relation"],
        ): row["result"]
        for row in rows_as_dicts("POLICY-LEASE-COMPATIBILITY")
    }
    if lease_compatibility != {
        ("shared", "shared", "different_owner"): "allow",
        ("shared", "exclusive", "different_owner"): "conflict",
        ("exclusive", "shared", "different_owner"): "conflict",
        ("exclusive", "exclusive", "different_owner"): "conflict",
        (
            "shared_or_exclusive",
            "same_mode",
            "same_owner_and_resource",
        ): "duplicate_conflict",
    }:
        raise MatrixValidationError("shared/exclusive lease compatibility 漂移")

    saga_authority_rows = rows_as_dicts("POLICY-SAGA-AUTHORITY")
    egress_only_rows = [
        row
        for row in saga_authority_rows
        if row["authority_class"].startswith("egress_only_")
    ]
    if len(egress_only_rows) != 2 or any(
        row["generation_id"] != "forbidden" or row["required_lease"] != "egress_policy"
        for row in egress_only_rows
    ):
        raise MatrixValidationError(
            "egress-only saga 必须无 generation 且只使用 egress authority"
        )
    managed_rows = [
        row
        for row in saga_authority_rows
        if row["authority_class"] in {"managed", "managed_local_only"}
    ]
    if len(managed_rows) != 2 or any(
        row["generation_id"] != "required_exact_active" for row in managed_rows
    ):
        raise MatrixValidationError("managed saga 必须绑定 exact active generation")

    saga_decisions = {
        (row["lease_state"], row["task_observation"]): row["decision"]
        for row in rows_as_dicts("POLICY-SAGA-DECISION")
    }
    observations = {
        "exact_nonterminal",
        "missing",
        "digest_mismatch",
        "task_id_conflict",
        "unknown_task_state",
        "terminal",
    }
    if set(saga_decisions) != {
        (lease_state, observation)
        for lease_state in ("reserved", "active")
        for observation in observations
    }:
        raise MatrixValidationError("saga decision 未覆盖完整 lease × DB 观察域")
    if (
        saga_decisions[("reserved", "exact_nonterminal")] != "promote"
        or saga_decisions[("reserved", "missing")] != "release"
        or saga_decisions[("active", "exact_nonterminal")] != "retain"
        or any(
            decision != "invariant_error"
            for key, decision in saga_decisions.items()
            if key
            not in {
                ("reserved", "exact_nonterminal"),
                ("reserved", "missing"),
                ("active", "exact_nonterminal"),
            }
        )
    ):
        raise MatrixValidationError("saga decision 唯一结果漂移")

    capability_rows = rows_as_dicts("POLICY-CAPABILITY-PROJECTION")
    stopping_capability = [
        row for row in capability_rows if row["service_state"] == "stopping"
    ]
    if stopping_capability != [
        {
            "service_state": "stopping",
            "available": "false",
            "code": "LOCAL_LLM_STOPPING",
            "model_identity": "absent",
            "error_source": "NONE",
        },
    ]:
        raise MatrixValidationError("stopping capability 必须使用唯一非 READY 投影")
    ready_capability = [
        row for row in capability_rows if row["service_state"] == "ready"
    ]
    if len(ready_capability) != 1 or (
        ready_capability[0]["available"],
        ready_capability[0]["code"],
        ready_capability[0]["model_identity"],
    ) != ("true", "LOCAL_LLM_READY", "required"):
        raise MatrixValidationError("ready capability 唯一正向组合漂移")

    service_rows = rows_as_dicts("POLICY-SERVICE-PROJECTION")
    ready_service_rows = [
        row for row in service_rows if row["service_state"] == "ready"
    ]
    if len(ready_service_rows) != 1 or (
        ready_service_rows[0]["generation_state"],
        ready_service_rows[0]["task_gate"],
        ready_service_rows[0]["request_gate"],
        ready_service_rows[0]["ownership_unresolved"],
    ) != ("ready", "open", "open", "false"):
        raise MatrixValidationError(
            "service ready 必须绑定 ready generation 与开放双 gate"
        )
    failed_status_rows = [
        row
        for row in rows_as_dicts("POLICY-STATUS-PROJECTION")
        if row["service_state"] == "failed"
    ]
    if len(failed_status_rows) != 1 or failed_status_rows[0]["last_error"] != (
        "required"
    ):
        raise MatrixValidationError("failed management status 必须携带同源 last_error")

    response_rows = rows_as_dicts("POLICY-RESPONSE-BINDING")
    if {row["response_surface"] for row in response_rows} != {
        "operation_poll",
        "import_mutation",
        "import_poll",
    } or any("operation" not in row["required_bindings"] for row in response_rows):
        raise MatrixValidationError("response binding 未绑定同一 registry operation")

    oracle_asset_rows = [
        row
        for row in rows_as_dicts("POLICY-QUALITY-ASSET-OWNERSHIP")
        if row["asset"] == "positive-policy-oracle-v1.json"
    ]
    if len(oracle_asset_rows) != 1 or (
        oracle_asset_rows[0]["owner"],
        oracle_asset_rows[0]["exporter_access"],
    ) != ("handwritten_independent", "forbidden"):
        raise MatrixValidationError("WIT-02 oracle 资产所有权漂移")

    matrix_predicate_order = tuple(
        _string(
            _mapping(raw_predicate, label="predicate")["id"],
            label="predicate.id",
        )
        for raw_predicate in _sequence(matrix["predicates"], label="predicates")
    )
    binding_rows = _sequence(
        document["predicate_bindings"],
        label="oracle.predicate_bindings",
    )
    predicate_bindings: dict[str, tuple[str, ...]] = {}
    observed_binding_order: list[str] = []
    referenced_tables: set[str] = set()
    for index, raw_binding in enumerate(binding_rows):
        binding = _mapping(raw_binding, label=f"predicate_bindings[{index}]")
        _exact_keys(
            binding,
            ORACLE_PREDICATE_BINDING_KEYS,
            label=f"predicate_bindings[{index}]",
        )
        predicate_ref = _string(
            binding["predicate_ref"],
            label=f"predicate_bindings[{index}].predicate_ref",
        )
        if predicate_ref in predicate_bindings:
            raise MatrixValidationError(
                f"重复 oracle predicate binding: {predicate_ref}"
            )
        oracle_refs = _strings(
            binding["oracle_refs"],
            label=f"{predicate_ref}.oracle_refs",
        )
        if any(oracle_ref not in policy_tables for oracle_ref in oracle_refs):
            raise MatrixValidationError(f"{predicate_ref} 引用未知 oracle policy")
        predicate_bindings[predicate_ref] = oracle_refs
        observed_binding_order.append(predicate_ref)
        referenced_tables.update(oracle_refs)
    if tuple(observed_binding_order) != matrix_predicate_order:
        raise MatrixValidationError("WIT-02 predicate binding 未按矩阵双向闭合")
    if referenced_tables != set(policy_tables):
        raise MatrixValidationError("WIT-02 存在未进入 predicate 的 policy table")

    atomic_fixture_flows: dict[str, str] = {}
    for index, raw_fixture in enumerate(
        _sequence(atomic_manifest["fixture_specs"], label="fixture_specs"),
    ):
        fixture = _mapping(raw_fixture, label=f"fixture_specs[{index}]")
        fixture_id = _string(fixture["id"], label=f"fixture_specs[{index}].id")
        atomic_fixture_flows[fixture_id] = _string(
            fixture["positive_flow_ref"],
            label=f"{fixture_id}.positive_flow_ref",
        )
    atomic_entrypoints = {
        _string(
            _mapping(raw_entrypoint, label="entrypoint")["id"],
            label="entrypoint.id",
        )
        for raw_entrypoint in _sequence(
            atomic_manifest["entrypoints"],
            label="entrypoints",
        )
    }

    checkpoint_rows = _sequence(
        document["positive_checkpoints"],
        label="oracle.positive_checkpoints",
    )
    checkpoints: dict[str, tuple[str, int, str, tuple[str, ...]]] = {}
    for index, raw_checkpoint in enumerate(checkpoint_rows):
        checkpoint = _mapping(raw_checkpoint, label=f"positive_checkpoints[{index}]")
        _exact_keys(
            checkpoint,
            ORACLE_CHECKPOINT_KEYS,
            label=f"positive_checkpoints[{index}]",
        )
        checkpoint_id = _string(
            checkpoint["id"],
            label=f"positive_checkpoints[{index}].id",
        )
        if (
            ORACLE_CHECKPOINT_ID.fullmatch(checkpoint_id) is None
            or checkpoint_id in checkpoints
        ):
            raise MatrixValidationError(
                f"非法或重复 positive checkpoint: {checkpoint_id}"
            )
        flow_ref = _string(checkpoint["flow_ref"], label=f"{checkpoint_id}.flow_ref")
        sequence = _integer(checkpoint["sequence"], label=f"{checkpoint_id}.sequence")
        if sequence < 1:
            raise MatrixValidationError(f"{checkpoint_id} sequence 必须为正整数")
        entrypoint_ref = _string(
            checkpoint["entrypoint_ref"],
            label=f"{checkpoint_id}.entrypoint_ref",
        )
        if entrypoint_ref not in atomic_entrypoints:
            raise MatrixValidationError(f"{checkpoint_id} 引用未知 entrypoint")
        policy_refs = _strings(
            checkpoint["policy_refs"],
            label=f"{checkpoint_id}.policy_refs",
        )
        if any(policy_ref not in policy_tables for policy_ref in policy_refs):
            raise MatrixValidationError(f"{checkpoint_id} 引用未知 policy")
        if checkpoint["expected_result"] != "ACCEPT":
            raise MatrixValidationError("WIT-02 positive checkpoint 只能声明 ACCEPT")
        statement = _string(
            checkpoint["statement"],
            label=f"{checkpoint_id}.statement",
        )
        if len(statement) < 24:
            raise MatrixValidationError(f"{checkpoint_id} statement 不完整")
        checkpoints[checkpoint_id] = (
            flow_ref,
            sequence,
            entrypoint_ref,
            policy_refs,
        )

    matrix_flow_order = tuple(
        _string(_mapping(raw_flow, label="flow")["id"], label="flow.id")
        for raw_flow in _sequence(matrix["positive_flows"], label="positive_flows")
    )
    flow_rows = _sequence(
        document["positive_flow_oracles"],
        label="oracle.positive_flow_oracles",
    )
    observed_flows: list[str] = []
    used_checkpoints: set[str] = set()
    for index, raw_flow in enumerate(flow_rows):
        flow = _mapping(raw_flow, label=f"positive_flow_oracles[{index}]")
        _exact_keys(flow, ORACLE_FLOW_KEYS, label=f"positive_flow_oracles[{index}]")
        flow_ref = _string(
            flow["flow_ref"], label=f"positive_flow_oracles[{index}].flow_ref"
        )
        if flow_ref in observed_flows:
            raise MatrixValidationError(f"重复 positive flow oracle: {flow_ref}")
        fixture_ref = _string(flow["fixture_ref"], label=f"{flow_ref}.fixture_ref")
        if atomic_fixture_flows.get(fixture_ref) != flow_ref:
            raise MatrixValidationError(f"{flow_ref} fixture 与 WIT-01 不一致")
        checkpoint_refs = _strings(
            flow["checkpoint_refs"],
            label=f"{flow_ref}.checkpoint_refs",
            require_sorted=False,
        )
        if len(checkpoint_refs) < 3:
            raise MatrixValidationError(f"{flow_ref} 正向 checkpoint 不完整")
        for expected_sequence, checkpoint_ref in enumerate(checkpoint_refs, start=1):
            checkpoint_record = checkpoints.get(checkpoint_ref)
            if checkpoint_record is None or checkpoint_record[0] != flow_ref:
                raise MatrixValidationError(f"{flow_ref} 引用错误 checkpoint")
            if checkpoint_record[1] != expected_sequence:
                raise MatrixValidationError(f"{flow_ref} checkpoint sequence 不连续")
            if checkpoint_ref in used_checkpoints:
                raise MatrixValidationError(f"{checkpoint_ref} 被多个 flow 复用")
            used_checkpoints.add(checkpoint_ref)
        observed_flows.append(flow_ref)
    if tuple(observed_flows) != matrix_flow_order:
        raise MatrixValidationError("WIT-02 positive flow oracle 未与矩阵双向闭合")
    if used_checkpoints != set(checkpoints):
        raise MatrixValidationError("WIT-02 存在未进入 flow 的 checkpoint")

    if _stable_json_digest(value_set_rows) != EXPECTED_ORACLE_VALUE_SET_DIGEST:
        raise MatrixValidationError("WIT-02 value set 内容或稳定顺序漂移")
    if _stable_json_digest(table_rows) != EXPECTED_ORACLE_POLICY_TABLE_DIGEST:
        raise MatrixValidationError("WIT-02 policy table 内容或稳定顺序漂移")
    if _stable_json_digest(binding_rows) != EXPECTED_ORACLE_PREDICATE_BINDING_DIGEST:
        raise MatrixValidationError("WIT-02 predicate binding 内容漂移")
    if _stable_json_digest(checkpoint_rows) != EXPECTED_ORACLE_CHECKPOINT_DIGEST:
        raise MatrixValidationError("WIT-02 positive checkpoint 内容漂移")
    if _stable_json_digest(flow_rows) != EXPECTED_ORACLE_FLOW_DIGEST:
        raise MatrixValidationError("WIT-02 positive flow oracle 内容漂移")

    return PositiveOracleSummary(
        value_sets=len(value_sets),
        policy_tables=len(policy_tables),
        predicate_bindings=len(predicate_bindings),
        positive_checkpoints=len(checkpoints),
        positive_flows=len(observed_flows),
    )


def validate_witness_runner_contract(
    document: dict[str, object],
    *,
    matrix: dict[str, object],
    atomic_manifest: dict[str, object],
    oracle: dict[str, object],
) -> WitnessRunnerSummary:
    """验证 WIT-03 只读执行协议与 WIT-01/02 稳定 ID 双向闭合。"""

    _exact_keys(document, RUNNER_ROOT_KEYS, label="witness_runner_contract")
    if document["schema_version"] != 1:
        raise MatrixValidationError("witness runner schema_version 必须为 1")
    if document["runner_id"] != "managed-local-llm-d0-witness-runner-v1":
        raise MatrixValidationError("witness runner_id 不匹配")
    if document["baseline_commit"] != BASELINE_COMMIT:
        raise MatrixValidationError("witness runner baseline_commit 不匹配")
    if document["source_matrix_id"] != matrix["matrix_id"]:
        raise MatrixValidationError("witness runner source_matrix_id 不匹配")
    if document["source_case_manifest_id"] != atomic_manifest["manifest_id"]:
        raise MatrixValidationError("witness runner source_case_manifest_id 不匹配")
    if document["source_oracle_id"] != oracle["oracle_id"]:
        raise MatrixValidationError("witness runner source_oracle_id 不匹配")
    if document["runner_status"] != ("runner_frozen_wit_04_materialized_execution_red"):
        raise MatrixValidationError("WIT-03/04 runner 状态漂移")
    marker = _string(document["$comment"], label="witness_runner.$comment")
    if "LicenseRef-DocRestore-Commercial" not in marker:
        raise MatrixValidationError("witness runner contract 缺商业 SPDX 标记")

    independence = _mapping(
        document["independence_contract"],
        label="witness_runner.independence_contract",
    )
    _exact_keys(
        independence,
        RUNNER_INDEPENDENCE_KEYS,
        label="witness_runner.independence_contract",
    )
    if independence["oracle_and_manifest_read_only"] is not True:
        raise MatrixValidationError("WIT-03 必须只读 WIT-01/02")
    if independence["fixture_may_declare_expectations"] is not False:
        raise MatrixValidationError("WIT-04 fixture 不得反向声明期望")
    if independence["plan_mode_may_import_production"] is not False:
        raise MatrixValidationError("WIT-03 plan 模式不得导入 production")
    if independence["production_import_phase"] != "execution_only":
        raise MatrixValidationError("production import 只能发生在 execution phase")
    if independence["missing_fixture_outcome"] != "MATERIALIZATION_INCOMPLETE":
        raise MatrixValidationError("fixture 缺失必须稳定失败")
    execution_claim = _string(
        independence["execution_claim"],
        label="witness_runner.execution_claim",
    )
    if (
        "WIT-04" not in execution_claim
        or "17 个 atomic case" not in execution_claim
        or "15 passed" not in execution_claim
        or "421 blocked" not in execution_claim
    ):
        raise MatrixValidationError("WIT-03 execution claim 不诚实")

    fixture_protocol = _mapping(
        document["fixture_protocol"],
        label="witness_runner.fixture_protocol",
    )
    _exact_keys(
        fixture_protocol,
        RUNNER_FIXTURE_PROTOCOL_KEYS,
        label="witness_runner.fixture_protocol",
    )
    if fixture_protocol["schema_version"] != 1:
        raise MatrixValidationError("WIT-04 fixture protocol 版本不匹配")
    if fixture_protocol["fixture_status"] != "materialized_wit_04":
        raise MatrixValidationError("WIT-04 materialized status 不匹配")
    expected_fixture_root_keys = (
        "$comment",
        "case_template_invocations",
        "documents",
        "fixture_id",
        "fixture_status",
        "flow_ref",
        "positive_checkpoint_invocations",
        "schema_version",
        "source_oracle_id",
    )
    if (
        _strings(
            fixture_protocol["root_keys"],
            label="fixture_protocol.root_keys",
        )
        != expected_fixture_root_keys
    ):
        raise MatrixValidationError("WIT-04 fixture root 字段契约漂移")
    if _strings(
        fixture_protocol["invocation_keys"],
        label="fixture_protocol.invocation_keys",
    ) != ("operation", "ref", "request"):
        raise MatrixValidationError("WIT-04 invocation 字段契约漂移")
    if set(
        _strings(
            fixture_protocol["forbidden_keys"],
            label="fixture_protocol.forbidden_keys",
        ),
    ) != {"expected_error", "expected_layer", "expected_result", "policy_refs"}:
        raise MatrixValidationError("WIT-04 fixture 禁止期望字段不完整")
    if _strings(
        fixture_protocol["parameter_placeholder_keys"],
        label="fixture_protocol.parameter_placeholder_keys",
    ) != ("$parameter_id", "$parameter_value"):
        raise MatrixValidationError("WIT-03 参数占位符漂移")
    if fixture_protocol["document_placeholder_key"] != "$document":
        raise MatrixValidationError("WIT-03 document 占位符漂移")
    if _strings(
        fixture_protocol["derivation_placeholder_keys"],
        label="fixture_protocol.derivation_placeholder_keys",
    ) != ("$select",):
        raise MatrixValidationError("WIT-03 derivation 占位符漂移")

    result_protocol = _mapping(
        document["result_protocol"],
        label="witness_runner.result_protocol",
    )
    _exact_keys(
        result_protocol,
        RUNNER_RESULT_PROTOCOL_KEYS,
        label="witness_runner.result_protocol",
    )
    if (
        result_protocol["success_exit"],
        result_protocol["conformance_failure_exit"],
        result_protocol["materialization_incomplete_exit"],
    ) != (0, 1, 2):
        raise MatrixValidationError("WIT-03 exit code 语义漂移")
    for key in ("positive_gate", "atomic_execution_claim"):
        if len(_string(result_protocol[key], label=f"result_protocol.{key}")) < 32:
            raise MatrixValidationError(f"result_protocol.{key} 语义不完整")
    if set(
        _strings(
            result_protocol["report_forbidden_fields"],
            label="result_protocol.report_forbidden_fields",
        ),
    ) != {"exception_text", "payload", "secret", "token"}:
        raise MatrixValidationError("WIT-03 report secret 禁止面不完整")

    fixture_flows = {
        _string(fixture["id"], label="fixture.id"): _string(
            fixture["positive_flow_ref"],
            label="fixture.positive_flow_ref",
        )
        for fixture in (
            _mapping(raw, label="fixture")
            for raw in _sequence(atomic_manifest["fixture_specs"], label="fixtures")
        )
    }
    fixture_file_rows = _sequence(
        document["fixture_files"],
        label="witness_runner.fixture_files",
    )
    runner_fixture_flows: dict[str, str] = {}
    observed_paths: set[str] = set()
    for index, raw_file in enumerate(fixture_file_rows):
        fixture_file = _mapping(raw_file, label=f"fixture_files[{index}]")
        _exact_keys(
            fixture_file,
            RUNNER_FIXTURE_FILE_KEYS,
            label=f"fixture_files[{index}]",
        )
        fixture_ref = _string(
            fixture_file["fixture_ref"],
            label=f"fixture_files[{index}].fixture_ref",
        )
        flow_ref = _string(
            fixture_file["flow_ref"],
            label=f"{fixture_ref}.flow_ref",
        )
        path_text = _string(fixture_file["path"], label=f"{fixture_ref}.path")
        path = Path(path_text)
        if (
            path.is_absolute()
            or ".." in path.parts
            or path.parts[:5]
            != (
                "tests",
                "managed_local_llm",
                "fixtures",
                "independent",
                "flows",
            )
            or path.suffix != ".json"
            or path_text in observed_paths
        ):
            raise MatrixValidationError(f"{fixture_ref} WIT-04 fixture path 非法")
        if fixture_ref in runner_fixture_flows:
            raise MatrixValidationError(f"重复 runner fixture: {fixture_ref}")
        runner_fixture_flows[fixture_ref] = flow_ref
        observed_paths.add(path_text)
    if runner_fixture_flows != fixture_flows:
        raise MatrixValidationError("WIT-03 fixture file/flow 未与 WIT-01 双向闭合")

    manifest_entrypoints = {
        _string(entrypoint["id"], label="entrypoint.id"): _string(
            entrypoint["validation_layer"],
            label="entrypoint.validation_layer",
        )
        for entrypoint in (
            _mapping(raw, label="entrypoint")
            for raw in _sequence(
                atomic_manifest["entrypoints"],
                label="entrypoints",
            )
        )
    }
    route_rows = _sequence(
        document["entrypoint_routes"],
        label="witness_runner.entrypoint_routes",
    )
    routes: dict[str, tuple[str, set[str]]] = {}
    adapters: set[str] = set()
    for index, raw_route in enumerate(route_rows):
        route = _mapping(raw_route, label=f"entrypoint_routes[{index}]")
        _exact_keys(
            route,
            RUNNER_ENTRYPOINT_ROUTE_KEYS,
            label=f"entrypoint_routes[{index}]",
        )
        entrypoint_ref = _string(
            route["entrypoint_ref"],
            label=f"entrypoint_routes[{index}].entrypoint_ref",
        )
        layer = _string(route["validation_layer"], label=f"{entrypoint_ref}.layer")
        adapter = _string(route["adapter"], label=f"{entrypoint_ref}.adapter")
        operations = _strings(
            route["allowed_operations"],
            label=f"{entrypoint_ref}.allowed_operations",
        )
        results = set(
            _strings(
                route["allowed_results"],
                label=f"{entrypoint_ref}.allowed_results",
            ),
        )
        if entrypoint_ref in routes or adapter in adapters:
            raise MatrixValidationError("WIT-03 entrypoint/adapter 必须一对一")
        if manifest_entrypoints.get(entrypoint_ref) != layer:
            raise MatrixValidationError(f"{entrypoint_ref} runner layer 漂移")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", adapter):
            raise MatrixValidationError(f"{entrypoint_ref} adapter token 非法")
        if any(re.fullmatch(r"[a-z][a-z0-9_]*", item) is None for item in operations):
            raise MatrixValidationError(f"{entrypoint_ref} operation token 非法")
        if any(EXPECTED_TOKEN.fullmatch(item) is None for item in results):
            raise MatrixValidationError(f"{entrypoint_ref} result token 非法")
        routes[entrypoint_ref] = (layer, results)
        adapters.add(adapter)
    if set(routes) != set(manifest_entrypoints):
        raise MatrixValidationError("WIT-03 entrypoint route 未双向闭合")

    checkpoint_rows = [
        _mapping(raw, label="positive_checkpoint")
        for raw in _sequence(
            oracle["positive_checkpoints"],
            label="positive_checkpoints",
        )
    ]
    checkpoints = {
        _string(checkpoint["id"], label="checkpoint.id"): _string(
            checkpoint["entrypoint_ref"],
            label="checkpoint.entrypoint_ref",
        )
        for checkpoint in checkpoint_rows
    }
    observation_rows = _sequence(
        document["positive_observations"],
        label="witness_runner.positive_observations",
    )
    observations: dict[str, str] = {}
    for index, raw_observation in enumerate(observation_rows):
        observation = _mapping(
            raw_observation,
            label=f"positive_observations[{index}]",
        )
        _exact_keys(
            observation,
            RUNNER_POSITIVE_OBSERVATION_KEYS,
            label=f"positive_observations[{index}]",
        )
        checkpoint_ref = _string(
            observation["checkpoint_ref"],
            label=f"positive_observations[{index}].checkpoint_ref",
        )
        target_result = _string(
            observation["target_result"],
            label=f"{checkpoint_ref}.target_result",
        )
        checkpoint_entrypoint = checkpoints.get(checkpoint_ref)
        if checkpoint_entrypoint is None or checkpoint_ref in observations:
            raise MatrixValidationError(
                f"非法或重复 checkpoint observation: {checkpoint_ref}"
            )
        if target_result not in routes[checkpoint_entrypoint][1]:
            raise MatrixValidationError(f"{checkpoint_ref} target result 超出 route")
        expected_target = EXPECTED_POSITIVE_TARGET_RESULTS.get(
            checkpoint_ref,
            "ACCEPT",
        )
        if target_result != expected_target:
            raise MatrixValidationError(f"{checkpoint_ref} 正例 target result 漂移")
        observations[checkpoint_ref] = target_result
    if tuple(observations) != tuple(checkpoints):
        raise MatrixValidationError("WIT-03 positive observation 未按 oracle 双向闭合")

    case_rows = [
        _mapping(raw, label="case_template")
        for raw in _sequence(
            atomic_manifest["case_templates"],
            label="case_templates",
        )
    ]
    expected_results_by_entrypoint: dict[str, set[str]] = {
        entrypoint: set() for entrypoint in routes
    }
    expected_errors = {
        _string(case["expected_error"], label="case.expected_error")
        for case in case_rows
    }
    for case in case_rows:
        entrypoint = _string(case["entrypoint"], label="case.entrypoint")
        expected_results_by_entrypoint[entrypoint].add(
            _string(case["expected_result"], label="case.expected_result"),
        )
    for checkpoint_ref, target_result in observations.items():
        expected_results_by_entrypoint[checkpoints[checkpoint_ref]].add(target_result)
    for entrypoint, (_layer, allowed_results) in routes.items():
        if allowed_results != expected_results_by_entrypoint[entrypoint]:
            raise MatrixValidationError(f"{entrypoint} allowed result 过宽或缺失")

    surface_rows = _sequence(
        document["error_surface_groups"],
        label="witness_runner.error_surface_groups",
    )
    bound_errors: dict[str, str] = {}
    surfaces: set[str] = set()
    for index, raw_surface in enumerate(surface_rows):
        surface = _mapping(raw_surface, label=f"error_surface_groups[{index}]")
        _exact_keys(
            surface,
            RUNNER_ERROR_SURFACE_KEYS,
            label=f"error_surface_groups[{index}]",
        )
        surface_name = _string(
            surface["surface"],
            label=f"error_surface_groups[{index}].surface",
        )
        if (
            re.fullmatch(r"[a-z][a-z0-9_]*", surface_name) is None
            or surface_name in surfaces
        ):
            raise MatrixValidationError(f"非法或重复 error surface: {surface_name}")
        errors = _strings(
            surface["expected_errors"],
            label=f"{surface_name}.expected_errors",
        )
        for error in errors:
            if error in bound_errors:
                raise MatrixValidationError(f"expected error 重复绑定: {error}")
            bound_errors[error] = surface_name
        surfaces.add(surface_name)
    if set(bound_errors) != expected_errors:
        raise MatrixValidationError("WIT-03 error surface 未覆盖全部 expected error")
    if bound_errors.get("NONE") != "none" or any(
        surface == "none" for error, surface in bound_errors.items() if error != "NONE"
    ):
        raise MatrixValidationError("WIT-03 NONE/error surface 语义不闭合")

    domain_sizes = {
        _string(domain["id"], label="domain.id"): len(
            _sequence(domain["members"], label="domain.members"),
        )
        for domain in (
            _mapping(raw, label="domain")
            for raw in _sequence(
                atomic_manifest["parameter_domains"],
                label="parameter_domains",
            )
        )
    }
    planned_atomic_cases = 0
    for case in case_rows:
        domain_refs = _strings_allow_empty(
            case["parameter_domain_refs"],
            label="case.parameter_domain_refs",
            require_sorted=False,
        )
        cardinality = 1
        for domain_ref in domain_refs:
            cardinality *= domain_sizes[domain_ref]
        planned_atomic_cases += cardinality
    if planned_atomic_cases != EXPECTED_ATOMIC_CASES:
        raise MatrixValidationError("WIT-03 没有路由全部 438 atomic spec")
    if _stable_json_digest(document) != EXPECTED_RUNNER_CONTRACT_DIGEST:
        raise MatrixValidationError("WIT-03 runner contract 内容或稳定顺序漂移")

    return WitnessRunnerSummary(
        entrypoint_routes=len(routes),
        fixture_files=len(runner_fixture_flows),
        positive_observations=len(observations),
        error_surface_bindings=len(bound_errors),
        planned_atomic_cases=planned_atomic_cases,
        executed_atomic_cases=0,
    )


def _nested_forbidden_key(
    value: object,
    *,
    forbidden: frozenset[str],
) -> str | None:
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        for key, nested in mapping.items():
            if isinstance(key, str) and key in forbidden:
                return key
            found = _nested_forbidden_key(nested, forbidden=forbidden)
            if found is not None:
                return found
    elif isinstance(value, list):
        for nested in cast(list[object], value):
            found = _nested_forbidden_key(nested, forbidden=forbidden)
            if found is not None:
                return found
    return None


def validate_wit04_materialization(
    document: dict[str, object],
    *,
    matrix: dict[str, object],
    atomic_manifest: dict[str, object],
    oracle: dict[str, object],
    runner_contract: dict[str, object],
) -> Wit04MaterializationSummary:
    """验证 12 份独立输入、内容摘要和 baseline 红态执行证据。"""

    _exact_keys(document, WIT04_ROOT_KEYS, label="wit04_materialization")
    if document["schema_version"] != 1:
        raise MatrixValidationError("WIT-04 schema_version 必须为 1")
    if document["materialization_id"] != (
        "managed-local-llm-d0-wit-04-materialization-v1"
    ):
        raise MatrixValidationError("WIT-04 materialization_id 不匹配")
    if document["materialization_status"] != (
        "fixtures_materialized_baseline_execution_red"
    ):
        raise MatrixValidationError("WIT-04 不得冒充 conformance green")
    if document["baseline_commit"] != BASELINE_COMMIT:
        raise MatrixValidationError("WIT-04 baseline_commit 不匹配")
    source_bindings = {
        "source_matrix_id": matrix["matrix_id"],
        "source_case_manifest_id": atomic_manifest["manifest_id"],
        "source_oracle_id": oracle["oracle_id"],
        "source_runner_id": runner_contract["runner_id"],
    }
    for key, expected in source_bindings.items():
        if document[key] != expected:
            raise MatrixValidationError(f"WIT-04 {key} 不匹配")
    marker = _string(document["$comment"], label="wit04_materialization.$comment")
    if "LicenseRef-DocRestore-Commercial" not in marker:
        raise MatrixValidationError("WIT-04 materialization 缺商业 SPDX 标记")

    independence = _mapping(
        document["independence_contract"],
        label="wit04_materialization.independence_contract",
    )
    _exact_keys(
        independence,
        WIT04_INDEPENDENCE_KEYS,
        label="wit04_materialization.independence_contract",
    )
    if independence["fixture_may_declare_expectations"] is not False:
        raise MatrixValidationError("WIT-04 fixture 不得声明期望")
    if _strings(
        independence["semantic_authoritative_inputs"],
        label="wit04.semantic_authoritative_inputs",
        require_sorted=False,
    ) != (
        "docs/zh/managed-local-llm-design.md",
        "tests/managed_local_llm/fixtures/independent/review-witness-evidence-v1.json",
        "tests/managed_local_llm/fixtures/independent/positive-policy-oracle-v1.json",
    ):
        raise MatrixValidationError("WIT-04 semantic authority 不独立")
    if set(
        _strings(
            independence["coverage_inputs"],
            label="wit04.coverage_inputs",
            require_sorted=False,
        ),
    ) != {
        "tests/managed_local_llm/fixtures/independent/atomic-case-manifest-v1.json",
        "tests/managed_local_llm/fixtures/independent/witness-runner-contract-v1.json",
    }:
        raise MatrixValidationError("WIT-04 coverage inputs 不闭合")
    if (
        set(
            _strings(
                independence["forbidden_semantic_derivations"],
                label="wit04.forbidden_semantic_derivations",
            ),
        )
        != EXPECTED_ORACLE_FORBIDDEN_DERIVATIONS
    ):
        raise MatrixValidationError("WIT-04 未封锁同源 fixture derivation")
    for key in ("large_boundary_materialization", "generated_asset_access"):
        _string(independence[key], label=f"wit04.{key}")

    runner_files = [
        _mapping(raw, label="runner.fixture_file")
        for raw in _sequence(
            runner_contract["fixture_files"],
            label="runner.fixture_files",
        )
    ]
    manifest_templates = [
        _mapping(raw, label="case_template")
        for raw in _sequence(
            atomic_manifest["case_templates"],
            label="case_templates",
        )
    ]
    domain_sizes = {
        _string(domain["id"], label="domain.id"): len(
            _sequence(domain["members"], label="domain.members")
        )
        for domain in (
            _mapping(raw, label="domain")
            for raw in _sequence(
                atomic_manifest["parameter_domains"],
                label="parameter_domains",
            )
        )
    }
    checkpoints = [
        _mapping(raw, label="positive_checkpoint")
        for raw in _sequence(
            oracle["positive_checkpoints"],
            label="positive_checkpoints",
        )
    ]
    expected_root_keys = set(
        _strings(
            _mapping(
                runner_contract["fixture_protocol"],
                label="runner.fixture_protocol",
            )["root_keys"],
            label="runner.fixture_protocol.root_keys",
            require_sorted=False,
        ),
    )
    forbidden_fixture_keys = frozenset(
        _strings(
            _mapping(
                runner_contract["fixture_protocol"],
                label="runner.fixture_protocol",
            )["forbidden_keys"],
            label="runner.fixture_protocol.forbidden_keys",
        ),
    )

    rows = [
        _mapping(raw, label="wit04.fixture_file")
        for raw in _sequence(document["fixture_files"], label="wit04.fixture_files")
    ]
    if len(rows) != len(runner_files) or not rows:
        raise MatrixValidationError("WIT-04 fixture file 数量未闭合")
    total_positive = 0
    total_templates = 0
    total_atomic = 0
    for index, (row, runner_file) in enumerate(zip(rows, runner_files, strict=True)):
        _exact_keys(row, WIT04_FIXTURE_FILE_KEYS, label=f"wit04.fixture_files[{index}]")
        fixture_ref = _string(row["fixture_ref"], label="wit04.fixture_ref")
        flow_ref = _string(row["flow_ref"], label=f"{fixture_ref}.flow_ref")
        path_text = _string(row["path"], label=f"{fixture_ref}.path")
        if (
            fixture_ref != runner_file["fixture_ref"]
            or flow_ref != runner_file["flow_ref"]
            or path_text != runner_file["path"]
        ):
            raise MatrixValidationError(f"{fixture_ref} 未绑定 WIT-03 path/flow")
        path = ROOT / path_text
        if path.is_symlink() or not path.is_file():
            raise MatrixValidationError(f"{fixture_ref} 必须为仓库内普通文件")
        raw = path.read_bytes()
        byte_count = _integer(row["bytes"], label=f"{fixture_ref}.bytes")
        if byte_count <= 0 or byte_count != len(raw):
            raise MatrixValidationError(f"{fixture_ref} byte count 漂移")
        digest = _string(row["sha256"], label=f"{fixture_ref}.sha256")
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise MatrixValidationError(f"{fixture_ref} sha256 非法")
        if hashlib.sha256(raw).hexdigest() != digest:
            raise MatrixValidationError(f"{fixture_ref} 内容摘要漂移")
        fixture_document = load_matrix(path)
        _exact_keys(fixture_document, expected_root_keys, label=fixture_ref)
        if (
            fixture_document["schema_version"] != 1
            or fixture_document["fixture_id"] != fixture_ref
            or fixture_document["flow_ref"] != flow_ref
            or fixture_document["fixture_status"] != "materialized_wit_04"
            or fixture_document["source_oracle_id"] != oracle["oracle_id"]
        ):
            raise MatrixValidationError(f"{fixture_ref} root binding 漂移")
        fixture_marker = _string(
            fixture_document["$comment"],
            label=f"{fixture_ref}.$comment",
        )
        if (
            "LicenseRef-DocRestore-Commercial" not in fixture_marker
            or "independent hand-authored semantic input" not in fixture_marker
            or "target candidate used only as execution interface" not in fixture_marker
            or "no production/exporter/golden semantic-oracle derivation"
            not in fixture_marker
        ):
            raise MatrixValidationError(f"{fixture_ref} provenance 标记不完整")
        forbidden = _nested_forbidden_key(
            fixture_document,
            forbidden=forbidden_fixture_keys,
        )
        if forbidden is not None:
            raise MatrixValidationError(f"{fixture_ref} 非法声明 {forbidden}")

        fixture_templates = [
            item for item in manifest_templates if item["fixture_ref"] == fixture_ref
        ]
        positive_count = sum(item["flow_ref"] == flow_ref for item in checkpoints)
        atomic_count = 0
        for template in fixture_templates:
            cardinality = 1
            for domain_ref in _strings_allow_empty(
                template["parameter_domain_refs"],
                label=f"{template['id']}.parameter_domain_refs",
                require_sorted=False,
            ):
                cardinality *= domain_sizes[domain_ref]
            atomic_count += cardinality
        observed_positive = _integer(
            row["positive_checkpoints"],
            label=f"{fixture_ref}.positive_checkpoints",
        )
        observed_templates = _integer(
            row["case_templates"],
            label=f"{fixture_ref}.case_templates",
        )
        observed_atomic = _integer(
            row["atomic_cases"],
            label=f"{fixture_ref}.atomic_cases",
        )
        if (
            observed_positive != positive_count
            or observed_templates != len(fixture_templates)
            or observed_atomic != atomic_count
            or len(
                _sequence(
                    fixture_document["positive_checkpoint_invocations"],
                    label=f"{fixture_ref}.positive_invocations",
                ),
            )
            != positive_count
            or len(
                _sequence(
                    fixture_document["case_template_invocations"],
                    label=f"{fixture_ref}.case_invocations",
                ),
            )
            != len(fixture_templates)
        ):
            raise MatrixValidationError(f"{fixture_ref} invocation/count 未闭合")
        total_positive += positive_count
        total_templates += len(fixture_templates)
        total_atomic += atomic_count
    if (total_positive, total_templates, total_atomic) != (38, 144, 438):
        raise MatrixValidationError("WIT-04 物化计数未保持 38/144/438")

    execution = _mapping(
        document["baseline_execution"],
        label="wit04.baseline_execution",
    )
    _exact_keys(execution, WIT04_EXECUTION_KEYS, label="wit04.baseline_execution")
    if execution["execution_date"] != "2026-08-31":
        raise MatrixValidationError("WIT-04 execution date 漂移")
    if execution["candidate_production_commit"] != BASELINE_COMMIT:
        raise MatrixValidationError("WIT-04 execution 未绑定 baseline candidate")
    if execution["command"] != (
        "PYTHONPATH=backend python scripts/run_managed_local_llm_review_witness.py "
        "--execute --json"
    ):
        raise MatrixValidationError("WIT-04 execution command 漂移")
    if (
        execution["report_protocol"]
        != ("docrestore-managed-local-llm-witness-report-v1")
        or execution["status"] != "CONFORMANCE_FAILED"
    ):
        raise MatrixValidationError("WIT-04 baseline 红态报告协议漂移")
    runner_sha256 = _string(
        execution["runner_sha256"],
        label="wit04.runner_sha256",
    )
    runner_path = ROOT / "scripts/run_managed_local_llm_review_witness.py"
    if hashlib.sha256(runner_path.read_bytes()).hexdigest() != runner_sha256:
        raise MatrixValidationError("WIT-04 execution runner 摘要漂移")
    count_keys = {
        "materialized_fixtures": 12,
        "positive_executed": 16,
        "positive_passed": 8,
        "atomic_executed": 17,
        "atomic_passed": 15,
        "atomic_blocked": 421,
    }
    for key, expected in count_keys.items():
        if _integer(execution[key], label=f"wit04.{key}") != expected:
            raise MatrixValidationError(f"WIT-04 {key} 漂移")
    failures = [
        _mapping(raw, label="wit04.failure")
        for raw in _sequence(execution["failures"], label="wit04.failures")
    ]
    expected_failure_ids = (
        "CHECK-STRICT-INPUT-03",
        "CASE-LEGACY-001-E02",
        "CASE-LEGACY-001-E03-AT",
        "CHECK-NO-REFINE-02",
        "CHECK-EMPTY-CATALOG-03",
        "CHECK-INSTALL-01",
        "CHECK-IMPORT-01",
        "CHECK-CALIBRATE-CONFIRM-01",
        "CHECK-SELECT-START-STOP-01",
        "CHECK-SWITCH-ROLLBACK-01",
        "CHECK-MANAGED-TASK-01",
        "CHECK-EGRESS-ONLY-TASK-01",
        "CHECK-FAILURE-RECOVERY-01",
    )
    observed_failure_ids: list[str] = []
    for index, failure in enumerate(failures):
        _exact_keys(failure, WIT04_FAILURE_KEYS, label=f"wit04.failures[{index}]")
        observed_failure_ids.append(
            _string(failure["invocation_id"], label="wit04.failure.invocation_id")
        )
        if failure["kind"] not in {"positive", "atomic"}:
            raise MatrixValidationError("WIT-04 failure kind 非法")
        for key in ("reason", "observed_result", "observed_surface"):
            _string(failure[key], label=f"wit04.failure.{key}")
    if tuple(observed_failure_ids) != expected_failure_ids:
        raise MatrixValidationError("WIT-04 baseline failure 顺序或集合漂移")
    forbidden_report_field = _nested_forbidden_key(
        execution,
        forbidden=frozenset({"exception_text", "payload", "secret", "token"}),
    )
    if forbidden_report_field is not None:
        raise MatrixValidationError(
            f"WIT-04 execution report 泄露 {forbidden_report_field}",
        )
    if _stable_json_digest(document) != EXPECTED_WIT04_MATERIALIZATION_DIGEST:
        raise MatrixValidationError("WIT-04 materialization 内容或顺序漂移")
    return Wit04MaterializationSummary(
        materialized_fixtures=12,
        positive_executed=16,
        positive_passed=8,
        atomic_executed=17,
        atomic_passed=15,
        atomic_blocked=421,
    )


def validate_matrix(document: dict[str, object]) -> MatrixSummary:
    """验证四轮 finding、去重谓词、正例流程和反向映射全部闭合。"""

    _exact_keys(document, ROOT_KEYS, label="matrix")
    if document["schema_version"] != 1:
        raise MatrixValidationError("matrix schema_version 必须为 1")
    if document["matrix_id"] != "managed-local-llm-d0-independent-review-matrix-v1":
        raise MatrixValidationError("matrix_id 不匹配")
    if document["baseline_commit"] != BASELINE_COMMIT:
        raise MatrixValidationError("baseline_commit 不匹配")
    if document["candidate_status"] != "red_matrix_only":
        raise MatrixValidationError("建立矩阵阶段不得宣称 D0 已冻结或 green")
    marker = _string(document["$comment"], label="$comment")
    if "LicenseRef-DocRestore-Commercial" not in marker:
        raise MatrixValidationError("matrix 缺商业 SPDX 标记")

    independence = _mapping(
        document["independence_contract"],
        label="independence_contract",
    )
    _exact_keys(independence, INDEPENDENCE_KEYS, label="independence_contract")
    if independence["matrix_may_be_generated"] is not False:
        raise MatrixValidationError("独立矩阵不得由 exporter 生成")
    if independence["checker_may_import_production"] is not False:
        raise MatrixValidationError("独立 checker 不得导入 production contract")
    forbidden = set(
        _strings(
            independence["forbidden_derivations"],
            label="independence_contract.forbidden_derivations",
        ),
    )
    if forbidden != EXPECTED_FORBIDDEN_DERIVATIONS:
        raise MatrixValidationError("forbidden_derivations 未覆盖全部同源 oracle")
    _strings(
        independence["authoritative_inputs"],
        label="independence_contract.authoritative_inputs",
        require_sorted=False,
    )
    freeze_rule = _string(
        independence["freeze_rule"],
        label="independence_contract.freeze_rule",
    )
    if (
        "WIT-00/WIT-01/WIT-02" not in freeze_rule
        or "not contract conformance" not in freeze_rule
    ):
        raise MatrixValidationError(
            "freeze rule 必须明示 WIT-02 结构通过不是 conformance"
        )

    required_dimensions = set(
        _strings(document["required_dimensions"], label="required_dimensions"),
    )
    required_layers = set(
        _strings(
            document["required_validation_layers"],
            label="required_validation_layers",
        ),
    )
    required_workflows = set(
        _strings(document["required_workflows"], label="required_workflows"),
    )
    if required_dimensions != EXPECTED_DIMENSIONS:
        raise MatrixValidationError("required_dimensions 不得收缩或改名")
    if required_layers != EXPECTED_VALIDATION_LAYERS:
        raise MatrixValidationError("required_validation_layers 不得收缩或改名")
    if required_workflows != EXPECTED_WORKFLOWS:
        raise MatrixValidationError("required_workflows 不得收缩或改名")

    round_rows = _sequence(document["review_rounds"], label="review_rounds")
    if len(round_rows) != len(EXPECTED_ROUNDS):
        raise MatrixValidationError("review_rounds 必须恰好覆盖 R1-R4")
    observed_rounds: dict[str, tuple[str, int]] = {}
    for index, raw_row in enumerate(round_rows):
        row = _mapping(raw_row, label=f"review_rounds[{index}]")
        _exact_keys(row, ROUND_KEYS, label=f"review_rounds[{index}]")
        round_id = _string(row["id"], label=f"review_rounds[{index}].id")
        if ROUND_ID.fullmatch(round_id) is None:
            raise MatrixValidationError(f"非法 review round ID: {round_id}")
        if round_id in observed_rounds:
            raise MatrixValidationError(f"重复 review round: {round_id}")
        observed_rounds[round_id] = (
            _string(
                row["reviewed_commit"],
                label=f"review_rounds[{index}].reviewed_commit",
            ),
            _integer(
                row["finding_count"],
                label=f"review_rounds[{index}].finding_count",
            ),
        )
    if observed_rounds != EXPECTED_ROUNDS:
        raise MatrixValidationError("四轮 reviewed commit 或 finding count 漂移")

    flow_rows = _sequence(document["positive_flows"], label="positive_flows")
    flows: dict[str, set[str]] = {}
    for index, raw_flow in enumerate(flow_rows):
        flow = _mapping(raw_flow, label=f"positive_flows[{index}]")
        _exact_keys(flow, FLOW_KEYS, label=f"positive_flows[{index}]")
        flow_id = _string(flow["id"], label=f"positive_flows[{index}].id")
        if FLOW_ID.fullmatch(flow_id) is None or flow_id in flows:
            raise MatrixValidationError(f"非法或重复 positive flow ID: {flow_id}")
        _string(
            flow["description"],
            label=f"positive_flows[{index}].description",
        )
        workflow_refs = set(
            _strings(
                flow["workflow_refs"],
                label=f"positive_flows[{index}].workflow_refs",
            ),
        )
        if not workflow_refs <= required_workflows:
            raise MatrixValidationError(f"{flow_id} 引用了未知 workflow")
        flows[flow_id] = workflow_refs
    if set().union(*flows.values()) != required_workflows:
        raise MatrixValidationError("positive flows 未覆盖全部 required workflow")
    if set(flows) != EXPECTED_FLOW_IDS:
        raise MatrixValidationError("positive flow 集合不匹配独立基线")

    predicate_rows = _sequence(document["predicates"], label="predicates")
    predicates: dict[str, set[str]] = {}
    predicate_findings: set[tuple[str, str]] = set()
    covered_dimensions: set[str] = set()
    covered_layers: set[str] = set()
    covered_workflows: set[str] = set()
    completion_edge_count = 0
    for index, raw_predicate in enumerate(predicate_rows):
        predicate = _mapping(raw_predicate, label=f"predicates[{index}]")
        _exact_keys(predicate, PREDICATE_KEYS, label=f"predicates[{index}]")
        predicate_id = _string(
            predicate["id"],
            label=f"predicates[{index}].id",
        )
        if PREDICATE_ID.fullmatch(predicate_id) is None or predicate_id in predicates:
            raise MatrixValidationError(f"非法或重复 predicate ID: {predicate_id}")
        _string(predicate["statement"], label=f"{predicate_id}.statement")
        workflow = _string(predicate["workflow"], label=f"{predicate_id}.workflow")
        if workflow not in required_workflows:
            raise MatrixValidationError(f"{predicate_id} 使用未知 workflow")
        dimensions = set(
            _strings(predicate["dimensions"], label=f"{predicate_id}.dimensions"),
        )
        layers = set(
            _strings(
                predicate["validation_layers"],
                label=f"{predicate_id}.validation_layers",
            ),
        )
        positive_refs = set(
            _strings(
                predicate["positive_flow_refs"],
                label=f"{predicate_id}.positive_flow_refs",
            ),
        )
        completion_edges = _strings(
            predicate["completion_edges"],
            label=f"{predicate_id}.completion_edges",
            require_sorted=False,
        )
        review_refs = set(
            _strings(
                predicate["review_refs"],
                label=f"{predicate_id}.review_refs",
            ),
        )
        if not dimensions <= required_dimensions:
            raise MatrixValidationError(f"{predicate_id} 使用未知 dimension")
        if not layers <= required_layers:
            raise MatrixValidationError(f"{predicate_id} 使用未知 validation layer")
        if not positive_refs <= set(flows):
            raise MatrixValidationError(f"{predicate_id} 引用未知 positive flow")
        if not any(workflow in flows[flow_id] for flow_id in positive_refs):
            raise MatrixValidationError(
                f"{predicate_id} 的正例没有覆盖自身 workflow",
            )
        predicates[predicate_id] = review_refs
        predicate_findings.update(
            (review_ref, predicate_id) for review_ref in review_refs
        )
        covered_dimensions.update(dimensions)
        covered_layers.update(layers)
        covered_workflows.add(workflow)
        completion_edge_count += len(completion_edges)
    if covered_dimensions != required_dimensions:
        raise MatrixValidationError("predicates 未覆盖全部 required dimension")
    if covered_layers != required_layers:
        raise MatrixValidationError("predicates 未覆盖全部 required validation layer")
    if covered_workflows != required_workflows:
        raise MatrixValidationError("predicates 未覆盖全部 required workflow")

    finding_rows = _sequence(document["review_findings"], label="review_findings")
    finding_pairs: set[tuple[str, str]] = set()
    finding_counts: Counter[str] = Counter()
    finding_ids: set[str] = set()
    for index, raw_finding in enumerate(finding_rows):
        finding = _mapping(raw_finding, label=f"review_findings[{index}]")
        _exact_keys(finding, FINDING_KEYS, label=f"review_findings[{index}]")
        finding_id = _string(
            finding["id"],
            label=f"review_findings[{index}].id",
        )
        if FINDING_ID.fullmatch(finding_id) is None or finding_id in finding_ids:
            raise MatrixValidationError(f"非法或重复 finding ID: {finding_id}")
        priority = _string(
            finding["priority"],
            label=f"{finding_id}.priority",
        )
        if finding_id.startswith("R4-"):
            expected_priority = "P1" if int(finding_id[-2:]) <= 8 else "P2"
        else:
            expected_priority = "unranked"
        if priority != expected_priority:
            raise MatrixValidationError(f"{finding_id} priority 不匹配原 review")
        _string(finding["summary"], label=f"{finding_id}.summary")
        _string(finding["oracle"], label=f"{finding_id}.oracle")
        predicate_refs = set(
            _strings(
                finding["predicate_refs"],
                label=f"{finding_id}.predicate_refs",
            ),
        )
        if not predicate_refs <= set(predicates):
            raise MatrixValidationError(f"{finding_id} 引用未知 predicate")
        finding_pairs.update(
            (finding_id, predicate_id) for predicate_id in predicate_refs
        )
        finding_ids.add(finding_id)
        finding_counts[finding_id[:2]] += 1

    expected_counts = {
        round_id: finding_count
        for round_id, (_commit, finding_count) in EXPECTED_ROUNDS.items()
    }
    if dict(finding_counts) != expected_counts:
        raise MatrixValidationError("review finding 数量未保持 15/16/13/14")
    expected_finding_ids = {
        f"{round_id}-{index:02d}"
        for round_id, finding_count in expected_counts.items()
        for index in range(1, finding_count + 1)
    }
    if finding_ids != expected_finding_ids:
        raise MatrixValidationError("review finding ID 集合不连续或发生替换")
    if predicate_findings != finding_pairs:
        missing = sorted(finding_pairs - predicate_findings)
        extra = sorted(predicate_findings - finding_pairs)
        raise MatrixValidationError(
            f"finding/predicate 双向映射不闭合；missing={missing}, extra={extra}",
        )
    if {finding_id for finding_id, _predicate_id in predicate_findings} != finding_ids:
        raise MatrixValidationError("存在未进入完成谓词的 review finding")

    return MatrixSummary(
        review_findings=len(finding_ids),
        predicates=len(predicates),
        positive_flows=len(flows),
        completion_edges=completion_edge_count,
    )


def main() -> int:
    """CLI 入口；结构通过不代表 D0 contract 已经 green。"""

    try:
        matrix = load_matrix()
        summary = validate_matrix(matrix)
        evidence_summary = validate_review_evidence(
            load_review_evidence(),
            matrix=matrix,
        )
        atomic_manifest = load_atomic_case_manifest()
        atomic_summary = validate_atomic_case_manifest(
            atomic_manifest,
            matrix=matrix,
        )
        oracle_summary = validate_positive_policy_oracle(
            (oracle := load_positive_policy_oracle()),
            matrix=matrix,
            atomic_manifest=atomic_manifest,
        )
        runner_contract = load_witness_runner_contract()
        runner_summary = validate_witness_runner_contract(
            runner_contract,
            matrix=matrix,
            atomic_manifest=atomic_manifest,
            oracle=oracle,
        )
        wit04_summary = validate_wit04_materialization(
            load_wit04_materialization(),
            matrix=matrix,
            atomic_manifest=atomic_manifest,
            oracle=oracle,
            runner_contract=runner_contract,
        )
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        MatrixValidationError,
    ) as exc:
        print(f"managed-local-llm review matrix: 失败：{exc}", file=sys.stderr)
        return 1
    print(
        "managed-local-llm review matrix: 结构通过，候选仍为 red "
        f"（{summary.review_findings} findings → {summary.predicates} predicates，"
        f"{summary.positive_flows} positive flows，"
        f"{summary.completion_edges} completion edges；"
        f"{evidence_summary.findings} 条 review evidence 已归档："
        f"{evidence_summary.verbatim_findings} verbatim / "
        f"{evidence_summary.reconstructed_findings} reconstructed；"
        f"{atomic_summary.edge_families} edge families → "
        f"{atomic_summary.case_templates} case templates → "
        f"{atomic_summary.atomic_cases} atomic specs；"
        f"WIT-02 {oracle_summary.value_sets} value sets / "
        f"{oracle_summary.policy_tables} policy tables / "
        f"{oracle_summary.predicate_bindings} predicate bindings / "
        f"{oracle_summary.positive_checkpoints} positive checkpoints / "
        f"{oracle_summary.positive_flows} positive flows；"
        f"WIT-03 {runner_summary.entrypoint_routes} routes / "
        f"{runner_summary.fixture_files} fixture routes / "
        f"{runner_summary.positive_observations} positive observations / "
        f"{runner_summary.planned_atomic_cases} routed atomic specs，"
        f"{runner_summary.executed_atomic_cases} runner-contract executed；"
        f"WIT-04 {wit04_summary.materialized_fixtures} materialized fixtures / "
        f"positive {wit04_summary.positive_passed}/"
        f"{wit04_summary.positive_executed} passed / "
        f"atomic {wit04_summary.atomic_passed}/"
        f"{wit04_summary.atomic_executed} passed / "
        f"{wit04_summary.atomic_blocked} blocked）",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
