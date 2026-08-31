#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""编译、物化并执行托管本地 LLM 的 WIT-03/04 独立分层 witness。"""

from __future__ import annotations

import argparse
import base64
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from decimal import localcontext
from functools import lru_cache
import hashlib
import importlib
from itertools import product
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import ModuleType
from typing import Protocol, cast


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.check_managed_local_llm_review_matrix import (  # noqa: E402
    MatrixValidationError,
    load_atomic_case_manifest,
    load_matrix,
    load_positive_policy_oracle,
    load_witness_runner_contract,
    validate_atomic_case_manifest,
    validate_matrix,
    validate_positive_policy_oracle,
    validate_witness_runner_contract,
)


REPORT_PROTOCOL = "docrestore-managed-local-llm-witness-report-v1"
PLAN_STATUS = "RED_PLAN_ONLY"
MATERIALIZED_STATUS = "WIT04_MATERIALIZED_RED"
INCOMPLETE_STATUS = "MATERIALIZATION_INCOMPLETE"
FAILED_STATUS = "CONFORMANCE_FAILED"
GREEN_STATUS = "GREEN"
HARNESS_SURFACE = "harness_error"
SAFE_IDENTIFIER = re.compile(r"[A-Z0-9][A-Z0-9_-]*")
_WIT04_ASSET_PATHS = {
    "SCHEMA": (
        ROOT
        / "backend/docrestore/managed_local_llm/schema/managed-local-llm-v1.schema.json"
    ),
    "GOLDEN": (ROOT / "tests/managed_local_llm/fixtures/v1/contract-golden-v1.json"),
    "NEGATIVE": (
        ROOT / "tests/managed_local_llm/fixtures/v1/contract-negative-v1.json"
    ),
    "BOM": ROOT / "tests/managed_local_llm/fixtures/v1/bom.json.invalid",
    "TRUNCATED": (
        ROOT / "tests/managed_local_llm/fixtures/v1/corrupt-truncated.json.invalid"
    ),
    "DUPLICATE": (
        ROOT / "tests/managed_local_llm/fixtures/v1/duplicate-member.json.invalid"
    ),
}


class WitnessRunnerError(ValueError):
    """runner contract、fixture 或执行计划不闭合。"""


class TargetHarnessError(RuntimeError):
    """target adapter 无法完成调用；这不是 contract rejection。"""

    def __init__(self, reason: str) -> None:
        if SAFE_IDENTIFIER.fullmatch(reason) is None:
            raise ValueError("harness reason 必须为稳定 token")
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class ParameterBinding:
    """一个 atomic case 的稳定参数成员。"""

    domain_id: str
    member_id: str
    value: object


@dataclass(frozen=True)
class PlannedInvocation:
    """从只读 oracle/manifest 编译出的单次 target 调用。"""

    invocation_id: str
    source_ref: str
    kind: str
    fixture_ref: str
    flow_ref: str
    entrypoint_ref: str
    adapter: str
    validation_layer: str
    expected_result: str
    expected_error: str
    expected_surface: str
    parameters: tuple[ParameterBinding, ...]


@dataclass(frozen=True)
class EntrypointRoute:
    """entrypoint 到 target adapter 的冻结路由。"""

    entrypoint_ref: str
    adapter: str
    validation_layer: str
    allowed_operations: frozenset[str]
    allowed_results: frozenset[str]


@dataclass(frozen=True)
class FixtureLocation:
    """WIT-04 fixture 的稳定路径与 flow 绑定。"""

    fixture_ref: str
    flow_ref: str
    relative_path: Path


@dataclass(frozen=True)
class ExecutionPlan:
    """WIT-03 的确定性计划；构造本身不代表任何 case 已执行。"""

    routes: Mapping[str, EntrypointRoute]
    fixture_locations: tuple[FixtureLocation, ...]
    positive_invocations: tuple[PlannedInvocation, ...]
    atomic_invocations: tuple[PlannedInvocation, ...]
    fixture_protocol: Mapping[str, object]
    result_protocol: Mapping[str, object]
    source_oracle_id: str


@dataclass(frozen=True)
class FixtureInvocation:
    """fixture 只提供 operation/request，不携带期望值。"""

    ref: str
    operation: str
    request: Mapping[str, object]


@dataclass(frozen=True)
class MaterializedFixture:
    """一条 positive flow 的手写 document 与 invocation 集。"""

    fixture_ref: str
    flow_ref: str
    documents: Mapping[str, object]
    checkpoint_invocations: Mapping[str, FixtureInvocation]
    case_invocations: Mapping[str, FixtureInvocation]


@dataclass(frozen=True)
class Materialization:
    """执行前全局 fixture 预检结果。"""

    fixtures: Mapping[str, MaterializedFixture]
    missing_paths: tuple[str, ...]


@dataclass(frozen=True)
class PreparedInvocation:
    """全局预检后才可交给 target 的深拷贝 request。"""

    operation: str
    request: Mapping[str, object]


@dataclass(frozen=True)
class TargetObservation:
    """target 的无 payload、无异常原文稳定观察。"""

    result: str
    surface: str


class WitnessTarget(Protocol):
    """分层 target adapter；fixture 无权传入期望值。"""

    def invoke(
        self,
        *,
        adapter: str,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation: ...


@dataclass(frozen=True)
class FailureRecord:
    """报告只保留稳定 ID/token，不保留 payload 或 exception text。"""

    invocation_id: str
    kind: str
    reason: str
    expected_result: str
    observed_result: str
    expected_surface: str
    observed_surface: str


@dataclass(frozen=True)
class ExecutionReport:
    """计划或执行的可序列化汇总。"""

    mode: str
    status: str
    planned_flows: int
    planned_positive: int
    planned_templates: int
    planned_atomic: int
    materialized_fixtures: int
    positive_executed: int
    positive_passed: int
    atomic_executed: int
    atomic_passed: int
    atomic_blocked: int
    missing_fixtures: tuple[str, ...]
    failures: tuple[FailureRecord, ...]

    def as_json(self) -> dict[str, object]:
        """返回不含输入和异常正文的稳定 JSON report。"""

        return {
            "protocol": REPORT_PROTOCOL,
            "mode": self.mode,
            "status": self.status,
            "counts": {
                "planned_flows": self.planned_flows,
                "planned_positive": self.planned_positive,
                "planned_templates": self.planned_templates,
                "planned_atomic": self.planned_atomic,
                "materialized_fixtures": self.materialized_fixtures,
                "positive_executed": self.positive_executed,
                "positive_passed": self.positive_passed,
                "atomic_executed": self.atomic_executed,
                "atomic_passed": self.atomic_passed,
                "atomic_blocked": self.atomic_blocked,
            },
            "missing_fixtures": list(self.missing_fixtures),
            "failures": [
                {
                    "invocation_id": failure.invocation_id,
                    "kind": failure.kind,
                    "reason": failure.reason,
                    "expected_result": failure.expected_result,
                    "observed_result": failure.observed_result,
                    "expected_surface": failure.expected_surface,
                    "observed_surface": failure.observed_surface,
                }
                for failure in self.failures
            ],
        }


def _mapping(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise WitnessRunnerError(f"{label} 必须为字符串键 object")
    return cast(dict[str, object], value)


def _sequence(value: object, *, label: str) -> list[object]:
    if not isinstance(value, list):
        raise WitnessRunnerError(f"{label} 必须为 array")
    return cast(list[object], value)


def _string(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise WitnessRunnerError(f"{label} 必须为非空字符串")
    return value


def _exact_keys(
    value: Mapping[str, object],
    expected: set[str],
    *,
    label: str,
) -> None:
    actual = set(value)
    if actual != expected:
        raise WitnessRunnerError(
            f"{label} 字段不闭合；missing={sorted(expected - actual)}, "
            f"extra={sorted(actual - expected)}",
        )


def _strict_json_object(path: Path) -> dict[str, object]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise WitnessRunnerError(f"{path.name} 不得包含 UTF-8 BOM")

    def reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise WitnessRunnerError(f"{path.name} 存在重复 member: {key}")
            result[key] = value
        return result

    parsed = cast(
        object,
        json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=reject_duplicates,
            parse_constant=lambda value: (_ for _ in ()).throw(
                WitnessRunnerError(f"{path.name} 包含非法数值: {value}"),
            ),
        ),
    )
    return _mapping(parsed, label=path.name)


def _domain_members(
    atomic_manifest: Mapping[str, object],
) -> dict[str, tuple[ParameterBinding, ...]]:
    result: dict[str, tuple[ParameterBinding, ...]] = {}
    for raw_domain in _sequence(
        atomic_manifest["parameter_domains"],
        label="parameter_domains",
    ):
        domain = _mapping(raw_domain, label="parameter_domain")
        domain_id = _string(domain["id"], label="parameter_domain.id")
        members: list[ParameterBinding] = []
        for raw_member in _sequence(domain["members"], label=f"{domain_id}.members"):
            member = _mapping(raw_member, label=f"{domain_id}.member")
            members.append(
                ParameterBinding(
                    domain_id=domain_id,
                    member_id=_string(member["id"], label=f"{domain_id}.member.id"),
                    value=deepcopy(member["value"]),
                ),
            )
        result[domain_id] = tuple(members)
    return result


def compile_execution_plan(
    *,
    matrix: dict[str, object] | None = None,
    atomic_manifest: dict[str, object] | None = None,
    oracle: dict[str, object] | None = None,
    runner_contract: dict[str, object] | None = None,
) -> ExecutionPlan:
    """验证全部只读机器源并确定性展开 38 + 438 次计划调用。"""

    matrix_document = load_matrix() if matrix is None else matrix
    atomic_document = (
        load_atomic_case_manifest() if atomic_manifest is None else atomic_manifest
    )
    oracle_document = load_positive_policy_oracle() if oracle is None else oracle
    runner_document = (
        load_witness_runner_contract() if runner_contract is None else runner_contract
    )
    validate_matrix(matrix_document)
    validate_atomic_case_manifest(atomic_document, matrix=matrix_document)
    validate_positive_policy_oracle(
        oracle_document,
        matrix=matrix_document,
        atomic_manifest=atomic_document,
    )
    validate_witness_runner_contract(
        runner_document,
        matrix=matrix_document,
        atomic_manifest=atomic_document,
        oracle=oracle_document,
    )

    routes: dict[str, EntrypointRoute] = {}
    for raw_route in _sequence(
        runner_document["entrypoint_routes"],
        label="entrypoint_routes",
    ):
        route = _mapping(raw_route, label="entrypoint_route")
        entrypoint_ref = _string(route["entrypoint_ref"], label="entrypoint_ref")
        routes[entrypoint_ref] = EntrypointRoute(
            entrypoint_ref=entrypoint_ref,
            adapter=_string(route["adapter"], label=f"{entrypoint_ref}.adapter"),
            validation_layer=_string(
                route["validation_layer"],
                label=f"{entrypoint_ref}.validation_layer",
            ),
            allowed_operations=frozenset(
                _string(value, label=f"{entrypoint_ref}.operation")
                for value in _sequence(
                    route["allowed_operations"],
                    label=f"{entrypoint_ref}.allowed_operations",
                )
            ),
            allowed_results=frozenset(
                _string(value, label=f"{entrypoint_ref}.result")
                for value in _sequence(
                    route["allowed_results"],
                    label=f"{entrypoint_ref}.allowed_results",
                )
            ),
        )

    fixture_locations = tuple(
        FixtureLocation(
            fixture_ref=_string(file["fixture_ref"], label="fixture_ref"),
            flow_ref=_string(file["flow_ref"], label="flow_ref"),
            relative_path=Path(_string(file["path"], label="fixture.path")),
        )
        for file in (
            _mapping(raw_file, label="fixture_file")
            for raw_file in _sequence(
                runner_document["fixture_files"],
                label="fixture_files",
            )
        )
    )
    fixture_by_flow = {
        location.flow_ref: location.fixture_ref for location in fixture_locations
    }
    positive_target_results = {
        _string(observation["checkpoint_ref"], label="checkpoint_ref"): _string(
            observation["target_result"],
            label="target_result",
        )
        for observation in (
            _mapping(raw, label="positive_observation")
            for raw in _sequence(
                runner_document["positive_observations"],
                label="positive_observations",
            )
        )
    }
    error_surfaces: dict[str, str] = {}
    for raw_group in _sequence(
        runner_document["error_surface_groups"],
        label="error_surface_groups",
    ):
        group = _mapping(raw_group, label="error_surface_group")
        surface = _string(group["surface"], label="error_surface")
        for raw_error in _sequence(group["expected_errors"], label="expected_errors"):
            error_surfaces[_string(raw_error, label="expected_error")] = surface

    positive_invocations: list[PlannedInvocation] = []
    for raw_checkpoint in _sequence(
        oracle_document["positive_checkpoints"],
        label="positive_checkpoints",
    ):
        checkpoint = _mapping(raw_checkpoint, label="positive_checkpoint")
        checkpoint_id = _string(checkpoint["id"], label="checkpoint.id")
        flow_ref = _string(checkpoint["flow_ref"], label=f"{checkpoint_id}.flow")
        entrypoint_ref = _string(
            checkpoint["entrypoint_ref"],
            label=f"{checkpoint_id}.entrypoint",
        )
        compiled_route = routes[entrypoint_ref]
        positive_invocations.append(
            PlannedInvocation(
                invocation_id=checkpoint_id,
                source_ref=checkpoint_id,
                kind="positive",
                fixture_ref=fixture_by_flow[flow_ref],
                flow_ref=flow_ref,
                entrypoint_ref=entrypoint_ref,
                adapter=compiled_route.adapter,
                validation_layer=compiled_route.validation_layer,
                expected_result=positive_target_results[checkpoint_id],
                expected_error="NONE",
                expected_surface=error_surfaces["NONE"],
                parameters=(),
            ),
        )

    fixture_flows = {
        _string(fixture["id"], label="fixture.id"): _string(
            fixture["positive_flow_ref"],
            label="fixture.flow",
        )
        for fixture in (
            _mapping(raw, label="fixture")
            for raw in _sequence(atomic_document["fixture_specs"], label="fixtures")
        )
    }
    domains = _domain_members(atomic_document)
    atomic_invocations: list[PlannedInvocation] = []
    for raw_case in _sequence(
        atomic_document["case_templates"],
        label="case_templates",
    ):
        case = _mapping(raw_case, label="case_template")
        template_id = _string(case["id"], label="case.id")
        fixture_ref = _string(case["fixture_ref"], label=f"{template_id}.fixture")
        entrypoint_ref = _string(
            case["entrypoint"],
            label=f"{template_id}.entrypoint",
        )
        compiled_route = routes[entrypoint_ref]
        domain_refs = tuple(
            _string(raw_ref, label=f"{template_id}.domain_ref")
            for raw_ref in _sequence(
                case["parameter_domain_refs"],
                label=f"{template_id}.parameter_domains",
            )
        )
        combinations = (
            product(*(domains[domain_ref] for domain_ref in domain_refs))
            if domain_refs
            else [()]
        )
        for parameter_tuple in combinations:
            parameters = tuple(parameter_tuple)
            suffix = ",".join(
                f"{parameter.domain_id}={parameter.member_id}"
                for parameter in parameters
            )
            atomic_id = template_id if not suffix else f"{template_id}[{suffix}]"
            expected_error = _string(
                case["expected_error"],
                label=f"{template_id}.expected_error",
            )
            atomic_invocations.append(
                PlannedInvocation(
                    invocation_id=atomic_id,
                    source_ref=template_id,
                    kind="atomic",
                    fixture_ref=fixture_ref,
                    flow_ref=fixture_flows[fixture_ref],
                    entrypoint_ref=entrypoint_ref,
                    adapter=compiled_route.adapter,
                    validation_layer=compiled_route.validation_layer,
                    expected_result=_string(
                        case["expected_result"],
                        label=f"{template_id}.expected_result",
                    ),
                    expected_error=expected_error,
                    expected_surface=error_surfaces[expected_error],
                    parameters=parameters,
                ),
            )

    if len(positive_invocations) != 38 or len(atomic_invocations) != 438:
        raise WitnessRunnerError("WIT-03 计划计数未保持 38 positive / 438 atomic")
    return ExecutionPlan(
        routes=routes,
        fixture_locations=fixture_locations,
        positive_invocations=tuple(positive_invocations),
        atomic_invocations=tuple(atomic_invocations),
        fixture_protocol=_mapping(
            runner_document["fixture_protocol"],
            label="fixture_protocol",
        ),
        result_protocol=_mapping(
            runner_document["result_protocol"],
            label="result_protocol",
        ),
        source_oracle_id=_string(
            runner_document["source_oracle_id"],
            label="source_oracle_id",
        ),
    )


def plan_report(plan: ExecutionPlan) -> ExecutionReport:
    """生成明确为 red/0 executed 的只读计划报告。"""

    return ExecutionReport(
        mode="plan",
        status=PLAN_STATUS,
        planned_flows=len(plan.fixture_locations),
        planned_positive=len(plan.positive_invocations),
        planned_templates=len({item.source_ref for item in plan.atomic_invocations}),
        planned_atomic=len(plan.atomic_invocations),
        materialized_fixtures=0,
        positive_executed=0,
        positive_passed=0,
        atomic_executed=0,
        atomic_passed=0,
        atomic_blocked=0,
        missing_fixtures=(),
        failures=(),
    )


def materialization_report(
    plan: ExecutionPlan,
    materialization: Materialization,
) -> ExecutionReport:
    """只验证 12 份 fixture 与 476 个 prepared request，不调用 production。"""

    if materialization.missing_paths:
        return ExecutionReport(
            mode="materialize",
            status=INCOMPLETE_STATUS,
            planned_flows=len(plan.fixture_locations),
            planned_positive=len(plan.positive_invocations),
            planned_templates=len(
                {item.source_ref for item in plan.atomic_invocations}
            ),
            planned_atomic=len(plan.atomic_invocations),
            materialized_fixtures=len(materialization.fixtures),
            positive_executed=0,
            positive_passed=0,
            atomic_executed=0,
            atomic_passed=0,
            atomic_blocked=0,
            missing_fixtures=materialization.missing_paths,
            failures=(),
        )
    if set(materialization.fixtures) != {
        location.fixture_ref for location in plan.fixture_locations
    }:
        raise WitnessRunnerError("materialization fixture 集合未与计划闭合")
    prepared = _prepare_all_requests(plan, materialization)
    if len(prepared) != len(plan.positive_invocations) + len(plan.atomic_invocations):
        raise WitnessRunnerError("WIT-04 prepared request 数量未闭合")
    return ExecutionReport(
        mode="materialize",
        status=MATERIALIZED_STATUS,
        planned_flows=len(plan.fixture_locations),
        planned_positive=len(plan.positive_invocations),
        planned_templates=len({item.source_ref for item in plan.atomic_invocations}),
        planned_atomic=len(plan.atomic_invocations),
        materialized_fixtures=len(materialization.fixtures),
        positive_executed=0,
        positive_passed=0,
        atomic_executed=0,
        atomic_passed=0,
        atomic_blocked=0,
        missing_fixtures=(),
        failures=(),
    )


def _contains_forbidden_key(value: object, forbidden: frozenset[str]) -> str | None:
    if isinstance(value, dict):
        for key, nested in cast(dict[object, object], value).items():
            if isinstance(key, str) and key in forbidden:
                return key
            found = _contains_forbidden_key(nested, forbidden)
            if found is not None:
                return found
    elif isinstance(value, list):
        for nested in cast(list[object], value):
            found = _contains_forbidden_key(nested, forbidden)
            if found is not None:
                return found
    return None


def _fixture_path(
    location: FixtureLocation,
    *,
    fixture_root: Path | None,
) -> Path:
    if fixture_root is None:
        return ROOT / location.relative_path
    return fixture_root / location.relative_path.name


def _parse_fixture_invocations(
    raw_invocations: object,
    *,
    label: str,
    planned: Sequence[PlannedInvocation],
    routes: Mapping[str, EntrypointRoute],
    forbidden_keys: frozenset[str],
) -> dict[str, FixtureInvocation]:
    expected_refs = tuple(item.source_ref for item in planned)
    result: dict[str, FixtureInvocation] = {}
    observed_refs: list[str] = []
    for index, raw_invocation in enumerate(
        _sequence(raw_invocations, label=label),
    ):
        invocation = _mapping(raw_invocation, label=f"{label}[{index}]")
        _exact_keys(
            invocation,
            {"operation", "ref", "request"},
            label=f"{label}[{index}]",
        )
        ref = _string(invocation["ref"], label=f"{label}[{index}].ref")
        if ref in result:
            raise WitnessRunnerError(f"{label} 存在重复 ref: {ref}")
        operation = _string(
            invocation["operation"],
            label=f"{ref}.operation",
        )
        request = _mapping(invocation["request"], label=f"{ref}.request")
        forbidden = _contains_forbidden_key(request, forbidden_keys)
        if forbidden is not None:
            raise WitnessRunnerError(f"{ref} fixture 非法声明 {forbidden}")
        try:
            planned_item = planned[index]
        except IndexError as exc:
            raise WitnessRunnerError(f"{label} 包含多余 invocation: {ref}") from exc
        if ref != planned_item.source_ref:
            raise WitnessRunnerError(f"{label} 顺序或 ref 与冻结计划不一致")
        route = routes[planned_item.entrypoint_ref]
        if operation not in route.allowed_operations:
            raise WitnessRunnerError(
                f"{ref} operation 未获 {planned_item.entrypoint_ref} 路由允许",
            )
        result[ref] = FixtureInvocation(
            ref=ref,
            operation=operation,
            request=deepcopy(request),
        )
        observed_refs.append(ref)
    if tuple(observed_refs) != expected_refs:
        raise WitnessRunnerError(f"{label} 未与冻结计划双向闭合")
    return result


def materialize_fixtures(
    plan: ExecutionPlan,
    *,
    fixture_root: Path | None = None,
) -> Materialization:
    """先全局验证 12 份 fixture；任何缺失时不执行一个 target 调用。"""

    expected_root_keys = {
        _string(value, label="fixture_protocol.root_key")
        for value in _sequence(
            plan.fixture_protocol["root_keys"],
            label="fixture_protocol.root_keys",
        )
    }
    forbidden_keys = frozenset(
        _string(value, label="fixture_protocol.forbidden_key")
        for value in _sequence(
            plan.fixture_protocol["forbidden_keys"],
            label="fixture_protocol.forbidden_keys",
        )
    )
    expected_status = _string(
        plan.fixture_protocol["fixture_status"],
        label="fixture_protocol.fixture_status",
    )
    positive_by_fixture: dict[str, tuple[PlannedInvocation, ...]] = {}
    atomic_templates_by_fixture: dict[str, tuple[PlannedInvocation, ...]] = {}
    for location in plan.fixture_locations:
        positive_by_fixture[location.fixture_ref] = tuple(
            item
            for item in plan.positive_invocations
            if item.fixture_ref == location.fixture_ref
        )
        seen_templates: set[str] = set()
        templates: list[PlannedInvocation] = []
        for item in plan.atomic_invocations:
            if (
                item.fixture_ref != location.fixture_ref
                or item.source_ref in seen_templates
            ):
                continue
            seen_templates.add(item.source_ref)
            templates.append(item)
        atomic_templates_by_fixture[location.fixture_ref] = tuple(templates)

    missing: list[str] = []
    fixtures: dict[str, MaterializedFixture] = {}
    for location in plan.fixture_locations:
        path = _fixture_path(location, fixture_root=fixture_root)
        if not path.is_file():
            missing.append(str(location.relative_path))
            continue
        document = _strict_json_object(path)
        _exact_keys(document, expected_root_keys, label=path.name)
        marker = _string(document["$comment"], label=f"{path.name}.$comment")
        if "LicenseRef-DocRestore-Commercial" not in marker:
            raise WitnessRunnerError(f"{path.name} 缺商业 SPDX 标记")
        if document["schema_version"] != 1:
            raise WitnessRunnerError(f"{path.name} schema_version 必须为 1")
        if document["fixture_status"] != expected_status:
            raise WitnessRunnerError(f"{path.name} 尚未声明 materialized_wit_04")
        if document["fixture_id"] != location.fixture_ref:
            raise WitnessRunnerError(f"{path.name} fixture_id 不匹配")
        if document["flow_ref"] != location.flow_ref:
            raise WitnessRunnerError(f"{path.name} flow_ref 不匹配")
        if document["source_oracle_id"] != plan.source_oracle_id:
            raise WitnessRunnerError(f"{path.name} source_oracle_id 不匹配")
        forbidden = _contains_forbidden_key(document, forbidden_keys)
        if forbidden is not None:
            raise WitnessRunnerError(f"{path.name} fixture 非法声明 {forbidden}")
        documents = _mapping(document["documents"], label=f"{path.name}.documents")
        if not all(
            isinstance(document_id, str) and document_id for document_id in documents
        ):
            raise WitnessRunnerError(f"{path.name} document ID 非法")
        checkpoint_invocations = _parse_fixture_invocations(
            document["positive_checkpoint_invocations"],
            label=f"{path.name}.positive_checkpoint_invocations",
            planned=positive_by_fixture[location.fixture_ref],
            routes=plan.routes,
            forbidden_keys=forbidden_keys,
        )
        case_invocations = _parse_fixture_invocations(
            document["case_template_invocations"],
            label=f"{path.name}.case_template_invocations",
            planned=atomic_templates_by_fixture[location.fixture_ref],
            routes=plan.routes,
            forbidden_keys=forbidden_keys,
        )
        fixtures[location.fixture_ref] = MaterializedFixture(
            fixture_ref=location.fixture_ref,
            flow_ref=location.flow_ref,
            documents=deepcopy(documents),
            checkpoint_invocations=checkpoint_invocations,
            case_invocations=case_invocations,
        )
    return Materialization(fixtures=fixtures, missing_paths=tuple(missing))


def _resolve_request_value(
    value: object,
    *,
    documents: Mapping[str, object],
    parameters: Mapping[str, ParameterBinding],
    known_parameter_members: Mapping[str, frozenset[str]],
    used_documents: set[str],
    document_stack: tuple[str, ...] = (),
) -> object:
    if isinstance(value, list):
        return [
            _resolve_request_value(
                item,
                documents=documents,
                parameters=parameters,
                known_parameter_members=known_parameter_members,
                used_documents=used_documents,
                document_stack=document_stack,
            )
            for item in cast(list[object], value)
        ]
    if not isinstance(value, dict):
        return deepcopy(value)
    mapping = cast(dict[object, object], value)
    if set(mapping) == {"$document"}:
        document_id = _string(mapping["$document"], label="$document")
        if document_id in document_stack:
            raise WitnessRunnerError("fixture document 引用形成环")
        try:
            document = documents[document_id]
        except KeyError as exc:
            raise WitnessRunnerError(
                f"fixture 引用未知 document: {document_id}"
            ) from exc
        used_documents.add(document_id)
        return _resolve_request_value(
            document,
            documents=documents,
            parameters=parameters,
            known_parameter_members=known_parameter_members,
            used_documents=used_documents,
            document_stack=(*document_stack, document_id),
        )
    if set(mapping) in ({"$parameter_id"}, {"$parameter_value"}):
        placeholder = cast(str, next(iter(mapping)))
        domain_id = _string(mapping[placeholder], label=placeholder)
        try:
            parameter = parameters[domain_id]
        except KeyError as exc:
            raise WitnessRunnerError(
                f"invocation 引用未绑定 parameter domain: {domain_id}",
            ) from exc
        return (
            parameter.member_id
            if placeholder == "$parameter_id"
            else deepcopy(parameter.value)
        )
    if set(mapping) == {"$select"}:
        selection = _mapping(mapping["$select"], label="$select")
        _exact_keys(selection, {"cases", "domain"}, label="$select")
        domain_id = _string(selection["domain"], label="$select.domain")
        try:
            parameter = parameters[domain_id]
            expected_members = known_parameter_members[domain_id]
        except KeyError as exc:
            raise WitnessRunnerError(
                f"$select 引用未绑定 parameter domain: {domain_id}",
            ) from exc
        cases = _mapping(selection["cases"], label="$select.cases")
        if set(cases) != set(expected_members):
            raise WitnessRunnerError(
                f"$select 未完整覆盖 parameter domain: {domain_id}"
            )
        return _resolve_request_value(
            cases[parameter.member_id],
            documents=documents,
            parameters=parameters,
            known_parameter_members=known_parameter_members,
            used_documents=used_documents,
            document_stack=document_stack,
        )
    sentinel_keys = {
        "$document",
        "$parameter_id",
        "$parameter_value",
        "$select",
    }
    if set(mapping) & sentinel_keys:
        raise WitnessRunnerError("fixture placeholder shape 非法")
    return {
        _string(key, label="request key"): _resolve_request_value(
            nested,
            documents=documents,
            parameters=parameters,
            known_parameter_members=known_parameter_members,
            used_documents=used_documents,
            document_stack=document_stack,
        )
        for key, nested in mapping.items()
    }


def _resolved_request(
    planned: PlannedInvocation,
    fixture: MaterializedFixture,
    invocation: FixtureInvocation,
    *,
    known_parameter_members: Mapping[str, frozenset[str]],
    used_documents: set[str],
) -> dict[str, object]:
    parameters = {parameter.domain_id: parameter for parameter in planned.parameters}
    resolved = _resolve_request_value(
        invocation.request,
        documents=fixture.documents,
        parameters=parameters,
        known_parameter_members=known_parameter_members,
        used_documents=used_documents,
    )
    return deepcopy(_mapping(resolved, label=f"{planned.invocation_id}.request"))


def _prepare_all_requests(
    plan: ExecutionPlan,
    materialization: Materialization,
) -> dict[str, PreparedInvocation]:
    """在第一次 target call 前解析全部 document/parameter/select 引用。"""

    known_parameter_members: dict[str, set[str]] = {}
    for planned in plan.atomic_invocations:
        for parameter in planned.parameters:
            known_parameter_members.setdefault(parameter.domain_id, set()).add(
                parameter.member_id,
            )
    frozen_members = {
        domain_id: frozenset(member_ids)
        for domain_id, member_ids in known_parameter_members.items()
    }
    prepared: dict[str, PreparedInvocation] = {}
    used_documents_by_fixture: dict[str, set[str]] = {
        location.fixture_ref: set() for location in plan.fixture_locations
    }
    for planned in (*plan.positive_invocations, *plan.atomic_invocations):
        fixture = materialization.fixtures[planned.fixture_ref]
        invocation = (
            fixture.checkpoint_invocations[planned.source_ref]
            if planned.kind == "positive"
            else fixture.case_invocations[planned.source_ref]
        )
        if planned.invocation_id in prepared:
            raise WitnessRunnerError(
                f"重复 prepared invocation: {planned.invocation_id}",
            )
        prepared[planned.invocation_id] = PreparedInvocation(
            operation=invocation.operation,
            request=_resolved_request(
                planned,
                fixture,
                invocation,
                known_parameter_members=frozen_members,
                used_documents=used_documents_by_fixture[planned.fixture_ref],
            ),
        )
    expected_count = len(plan.positive_invocations) + len(plan.atomic_invocations)
    if len(prepared) != expected_count:
        raise WitnessRunnerError("prepared invocation 计数不闭合")
    for fixture_ref, fixture in materialization.fixtures.items():
        if used_documents_by_fixture[fixture_ref] != set(fixture.documents):
            raise WitnessRunnerError(f"{fixture_ref} 存在未引用或未解析 document")

    requests_by_template: dict[str, list[str]] = {}
    for planned in plan.atomic_invocations:
        if not planned.parameters:
            continue
        prepared_item = prepared[planned.invocation_id]
        try:
            stable_request = json.dumps(
                {
                    "operation": prepared_item.operation,
                    "request": prepared_item.request,
                },
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            )
        except (TypeError, ValueError, UnicodeError) as exc:
            raise WitnessRunnerError(
                f"{planned.source_ref} prepared request 不是 JSON value",
            ) from exc
        requests_by_template.setdefault(planned.source_ref, []).append(stable_request)
    for template_ref, requests in requests_by_template.items():
        if len(set(requests)) != len(requests):
            raise WitnessRunnerError(
                f"{template_ref} 参数域未逐 atomic case 改变 target request",
            )
    return prepared


def _failure(
    planned: PlannedInvocation,
    *,
    reason: str,
    observation: TargetObservation | None = None,
) -> FailureRecord:
    return FailureRecord(
        invocation_id=planned.invocation_id,
        kind=planned.kind,
        reason=reason,
        expected_result=planned.expected_result,
        observed_result=(observation.result if observation is not None else "NONE"),
        expected_surface=planned.expected_surface,
        observed_surface=(
            observation.surface if observation is not None else HARNESS_SURFACE
        ),
    )


def _observe(
    target: WitnessTarget,
    planned: PlannedInvocation,
    prepared: PreparedInvocation,
    *,
    route: EntrypointRoute,
) -> TargetObservation:
    try:
        observation = target.invoke(
            adapter=planned.adapter,
            operation=prepared.operation,
            request=deepcopy(prepared.request),
        )
    except TargetHarnessError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise TargetHarnessError("UNCLASSIFIED_TARGET_EXCEPTION") from exc
    if not isinstance(observation, TargetObservation):
        raise TargetHarnessError("INVALID_TARGET_OBSERVATION")
    if SAFE_IDENTIFIER.fullmatch(observation.result) is None:
        raise TargetHarnessError("INVALID_TARGET_RESULT")
    if re.fullmatch(r"[a-z][a-z0-9_]*", observation.surface) is None:
        raise TargetHarnessError("INVALID_TARGET_SURFACE")
    if observation.result not in route.allowed_results:
        raise TargetHarnessError("RESULT_OUTSIDE_ENTRYPOINT_ROUTE")
    return observation


def execute_plan(
    plan: ExecutionPlan,
    *,
    materialization: Materialization,
    target: WitnessTarget,
) -> ExecutionReport:
    """先跑每条 flow 正例，再执行其 atomic cases；缺 fixture 时零调用。"""

    if materialization.missing_paths:
        return ExecutionReport(
            mode="execute",
            status=INCOMPLETE_STATUS,
            planned_flows=len(plan.fixture_locations),
            planned_positive=len(plan.positive_invocations),
            planned_templates=len(
                {item.source_ref for item in plan.atomic_invocations}
            ),
            planned_atomic=len(plan.atomic_invocations),
            materialized_fixtures=len(materialization.fixtures),
            positive_executed=0,
            positive_passed=0,
            atomic_executed=0,
            atomic_passed=0,
            atomic_blocked=0,
            missing_fixtures=materialization.missing_paths,
            failures=(),
        )
    if set(materialization.fixtures) != {
        location.fixture_ref for location in plan.fixture_locations
    }:
        raise WitnessRunnerError("materialization fixture 集合未与计划闭合")
    prepared_requests = _prepare_all_requests(plan, materialization)

    positive_executed = 0
    positive_passed = 0
    atomic_executed = 0
    atomic_passed = 0
    atomic_blocked = 0
    failures: list[FailureRecord] = []
    for location in plan.fixture_locations:
        flow_positive = tuple(
            item
            for item in plan.positive_invocations
            if item.fixture_ref == location.fixture_ref
        )
        flow_atomic = tuple(
            item
            for item in plan.atomic_invocations
            if item.fixture_ref == location.fixture_ref
        )
        positive_green = True
        for planned in flow_positive:
            try:
                observation = _observe(
                    target,
                    planned,
                    prepared_requests[planned.invocation_id],
                    route=plan.routes[planned.entrypoint_ref],
                )
            except TargetHarnessError as exc:
                failures.append(_failure(planned, reason=exc.reason))
                positive_green = False
                break
            positive_executed += 1
            if (
                observation.result != planned.expected_result
                or observation.surface != planned.expected_surface
            ):
                failures.append(
                    _failure(
                        planned,
                        reason="POSITIVE_OBSERVATION_MISMATCH",
                        observation=observation,
                    ),
                )
                positive_green = False
                break
            positive_passed += 1
        if not positive_green:
            atomic_blocked += len(flow_atomic)
            continue

        for planned in flow_atomic:
            try:
                observation = _observe(
                    target,
                    planned,
                    prepared_requests[planned.invocation_id],
                    route=plan.routes[planned.entrypoint_ref],
                )
            except TargetHarnessError as exc:
                failures.append(_failure(planned, reason=exc.reason))
                continue
            atomic_executed += 1
            if (
                observation.result != planned.expected_result
                or observation.surface != planned.expected_surface
            ):
                failures.append(
                    _failure(
                        planned,
                        reason="ATOMIC_OBSERVATION_MISMATCH",
                        observation=observation,
                    ),
                )
                continue
            atomic_passed += 1

    green = (
        positive_passed == len(plan.positive_invocations)
        and atomic_passed == len(plan.atomic_invocations)
        and not failures
        and atomic_blocked == 0
    )
    return ExecutionReport(
        mode="execute",
        status=GREEN_STATUS if green else FAILED_STATUS,
        planned_flows=len(plan.fixture_locations),
        planned_positive=len(plan.positive_invocations),
        planned_templates=len({item.source_ref for item in plan.atomic_invocations}),
        planned_atomic=len(plan.atomic_invocations),
        materialized_fixtures=len(materialization.fixtures),
        positive_executed=positive_executed,
        positive_passed=positive_passed,
        atomic_executed=atomic_executed,
        atomic_passed=atomic_passed,
        atomic_blocked=atomic_blocked,
        missing_fixtures=(),
        failures=tuple(failures),
    )


def _request_value(request: Mapping[str, object], key: str) -> object:
    try:
        return request[key]
    except KeyError as exc:
        raise TargetHarnessError("TARGET_REQUEST_FIELD_MISSING") from exc


def _request_keys(
    request: Mapping[str, object],
    required: set[str],
    *,
    optional: set[str] | None = None,
) -> None:
    optional_keys = optional or set()
    actual = set(request)
    if not required <= actual or not actual <= required | optional_keys:
        raise TargetHarnessError("TARGET_REQUEST_FIELDS_INVALID")


def _request_string(request: Mapping[str, object], key: str) -> str:
    value = _request_value(request, key)
    if not isinstance(value, str) or not value:
        raise TargetHarnessError("TARGET_REQUEST_FIELD_INVALID")
    return value


def _request_bool(
    request: Mapping[str, object],
    key: str,
    *,
    default: bool | None = None,
) -> bool:
    value = request.get(key, default)
    if not isinstance(value, bool):
        raise TargetHarnessError("TARGET_REQUEST_FIELD_INVALID")
    return value


@lru_cache(maxsize=8)
def _wit04_raw_case(case_id: str) -> bytes:
    """紧凑物化 parser 边界，避免把几十 MiB 重复字节提交进 Git。"""

    if case_id == "canonical-all-limits-at":
        maximum_bytes = 16 * 1024 * 1024
        maximum_string = 8 * 1024 * 1024
        nested_depth = "[" * 63 + "0" + "]" * 63
        # 词法/typed 统一计 root、6 个 key、depth subtree(64)、两整数、
        # width array 与两字符串，因此 width 恰好保留 99,924 个 scalar。
        width = "[" + ",".join(["null"] * 99_924) + "]"
        prefix = (
            '{"depth":'
            + nested_depth
            + ',"integer_max":9223372036854775807'
            + ',"integer_min":-9223372036854775808'
            + ',"nodes":'
            + width
            + ',"padding":"'
        )
        suffix = '","string":"' + "s" * maximum_string + '"}'
        padding_size = maximum_bytes - len(prefix.encode()) - len(suffix.encode())
        if not 0 <= padding_size <= maximum_string:
            raise TargetHarnessError("WIT04_RAW_CASE_INVALID")
        raw = (prefix + "p" * padding_size + suffix).encode()
        if len(raw) != maximum_bytes:
            raise TargetHarnessError("WIT04_RAW_CASE_INVALID")
        return raw
    if case_id == "canonical-byte-limit-plus-one":
        return _wit04_raw_case("canonical-all-limits-at") + b" "
    if case_id == "canonical-depth-limit-plus-one":
        return ("[" * 65 + "0" + "]" * 65).encode()
    if case_id == "canonical-node-limit-plus-one":
        return ("[" + ",".join(["null"] * 100_000) + "]").encode()
    if case_id == "canonical-integer-overflow":
        return b"9223372036854775808"
    if case_id == "canonical-invalid-utf8":
        return b'"\xff"'
    raise TargetHarnessError("WIT04_RAW_CASE_UNKNOWN")


def _checked_asset(asset_id: object, *, mutated: bool) -> bytes:
    if not isinstance(asset_id, str):
        raise TargetHarnessError("WIT04_ASSET_ID_INVALID")
    try:
        raw = _WIT04_ASSET_PATHS[asset_id].read_bytes()
    except KeyError as exc:
        raise TargetHarnessError("WIT04_ASSET_ID_UNKNOWN") from exc
    if not mutated:
        return raw
    if not raw:
        raise TargetHarnessError("WIT04_ASSET_EMPTY")
    return bytes((raw[0] ^ 1,)) + raw[1:]


def _raw_bytes(value: object) -> bytes:
    envelope = _mapping(value, label="target raw envelope")
    _exact_keys(envelope, {"encoding", "value"}, label="target raw envelope")
    encoding = _string(envelope["encoding"], label="target raw encoding")
    raw_value = envelope["value"]
    if encoding == "json":
        try:
            return json.dumps(
                raw_value,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError) as exc:
            raise TargetHarnessError("TARGET_RAW_JSON_INVALID") from exc
    if encoding == "utf8":
        if not isinstance(raw_value, str):
            raise TargetHarnessError("TARGET_RAW_UTF8_INVALID")
        return raw_value.encode("utf-8", errors="surrogatepass")
    if encoding == "base64":
        if not isinstance(raw_value, str):
            raise TargetHarnessError("TARGET_RAW_BASE64_INVALID")
        try:
            return base64.b64decode(raw_value, validate=True)
        except (ValueError, UnicodeError) as exc:
            raise TargetHarnessError("TARGET_RAW_BASE64_INVALID") from exc
    if encoding == "witness_case":
        if not isinstance(raw_value, str):
            raise TargetHarnessError("WIT04_RAW_CASE_INVALID")
        return _wit04_raw_case(raw_value)
    if encoding == "checked_asset":
        return _checked_asset(raw_value, mutated=False)
    if encoding == "checked_asset_mutated":
        return _checked_asset(raw_value, mutated=True)
    raise TargetHarnessError("TARGET_RAW_ENCODING_UNKNOWN")


def _json_value(value: object) -> object:
    if isinstance(value, dict) and set(value) == {"encoding", "value"}:
        envelope = cast(dict[str, object], value)
        if envelope["encoding"] == "json":
            return deepcopy(envelope["value"])
        raw = _raw_bytes(value)
        try:
            return cast(object, json.loads(raw.decode("utf-8", errors="strict")))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise TargetHarnessError("TARGET_DRAFT_DOCUMENT_INVALID") from exc
    return deepcopy(value)


def _production_modules() -> tuple[ModuleType, ModuleType, ModuleType]:
    """只在 execute 的实际 target 调用中导入被测 production package。"""

    try:
        canonical = importlib.import_module("docrestore.managed_local_llm.canonical")
        contracts = importlib.import_module("docrestore.managed_local_llm.contracts")
        schema = importlib.import_module("docrestore.managed_local_llm.schema")
    except ImportError as exc:
        raise TargetHarnessError("TARGET_PRODUCTION_IMPORT_FAILED") from exc
    return canonical, contracts, schema


def _callable(module: ModuleType, name: str) -> Callable[..., object]:
    value = getattr(module, name, None)
    if not callable(value):
        raise TargetHarnessError("TARGET_CAPABILITY_MISSING")
    return cast(Callable[..., object], value)


def _model_type(module: ModuleType, name: str) -> type[object]:
    value = getattr(module, name, None)
    if not isinstance(value, type):
        raise TargetHarnessError("TARGET_CAPABILITY_MISSING")
    return cast(type[object], value)


def _model_validate(model: type[object], value: object) -> object:
    json_validator = getattr(model, "model_validate_json", None)
    if callable(json_validator):
        try:
            raw = json.dumps(
                value,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError) as exc:
            raise TargetHarnessError("TARGET_MODEL_INPUT_INVALID") from exc
        return cast(Callable[..., object], json_validator)(raw, strict=True)
    validator = getattr(model, "model_validate", None)
    if not callable(validator):
        raise TargetHarnessError("TARGET_MODEL_VALIDATOR_MISSING")
    return cast(Callable[[object], object], validator)(deepcopy(value))


def _construct(model: type[object], value: object) -> object:
    return cast(Callable[[object], object], model)(value)


def _exception_type(module: ModuleType, name: str) -> type[BaseException]:
    value = getattr(module, name, None)
    if not isinstance(value, type) or not issubclass(value, BaseException):
        raise TargetHarnessError("TARGET_EXCEPTION_TYPE_MISSING")
    return value


def _contract_document_observation(
    *,
    root: str,
    raw: bytes,
    rejection_surface: str,
) -> TargetObservation:
    from pydantic import ValidationError

    canonical, contracts, schema = _production_modules()
    canonical_error = _exception_type(canonical, "CanonicalContractError")
    decision_error = _exception_type(contracts, "ContractDecisionError")
    validate = _callable(schema, "validate_contract_document")
    try:
        validate(root, raw)
    except canonical_error:
        return TargetObservation("REJECT", "canonical_contract")
    except decision_error:
        return TargetObservation("REJECT", "contract_decision")
    except ValidationError:
        return TargetObservation("REJECT", rejection_surface)
    except ValueError:
        return TargetObservation("REJECT", rejection_surface)
    return TargetObservation("ACCEPT", "none")


class ProductionWitnessTarget:
    """按 WIT-03 allowlist 调用 production；未知异常保持 harness failure。"""

    def invoke(
        self,
        *,
        adapter: str,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        handlers: dict[
            str,
            Callable[[str, Mapping[str, object]], TargetObservation],
        ] = {
            "preparse": self._preparse,
            "typed": self._typed,
            "draft_2020_12": self._draft,
            "registry": self._registry,
            "legacy": self._legacy,
            "history": self._history,
            "saga": self._saga,
            "response": self._response,
            "cli": self._cli,
            "projection": self._projection,
            "quality": self._quality,
        }
        try:
            handler = handlers[adapter]
        except KeyError as exc:
            raise TargetHarnessError("TARGET_ADAPTER_UNKNOWN") from exc
        return handler(operation, request)

    def _preparse(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        _request_keys(request, {"raw"})
        canonical, _contracts, _schema = _production_modules()
        strict_loads = _callable(canonical, "strict_json_loads")
        canonical_error = _exception_type(canonical, "CanonicalContractError")
        raw = _raw_bytes(_request_value(request, "raw"))
        try:
            strict_loads(raw)
        except canonical_error:
            surface = (
                "stable_input"
                if operation == "stable_rejection"
                else "canonical_contract"
            )
            return TargetObservation("REJECT", surface)
        return TargetObservation("ACCEPT", "none")

    def _typed(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        from pydantic import ValidationError

        _request_keys(
            request,
            {"raw", "root"},
            optional={"probe"} if operation == "immutable_model" else set(),
        )
        root = _request_string(request, "root")
        raw = _raw_bytes(_request_value(request, "raw"))
        if operation == "contract_document":
            return _contract_document_observation(
                root=root,
                raw=raw,
                rejection_surface="typed_validation",
            )
        _canonical, _contracts, schema = _production_modules()
        validate = _callable(schema, "validate_contract_document")
        try:
            model = validate(root, raw)
        except ValidationError:
            return TargetObservation("REJECT", "typed_validation")
        probe = _mapping(_request_value(request, "probe"), label="immutable probe")
        kind = _request_string(probe, "kind")
        field = _request_string(probe, "field")
        try:
            if kind == "attribute":
                setattr(model, field, deepcopy(_request_value(probe, "value")))
            elif kind == "mapping":
                mapping = cast(dict[object, object], getattr(model, field))
                mapping[_request_value(probe, "key")] = deepcopy(
                    _request_value(probe, "value"),
                )
            else:
                raise TargetHarnessError("IMMUTABILITY_PROBE_UNKNOWN")
        except (TypeError, ValidationError):
            return TargetObservation("REJECT", "immutable")
        return TargetObservation("ACCEPT", "none")

    def _draft_validate(self, root: str, document: object) -> bool:
        try:
            from jsonschema import Draft202012Validator
            from jsonschema.exceptions import SchemaError
        except ImportError as exc:
            raise TargetHarnessError("DRAFT_VALIDATOR_IMPORT_FAILED") from exc
        bundle_path = (
            ROOT
            / "backend/docrestore/managed_local_llm/schema/managed-local-llm-v1.schema.json"
        )
        bundle = _strict_json_object(bundle_path)
        contracts = _mapping(bundle["contracts"], label="schema bundle contracts")
        try:
            contract_schema = _mapping(contracts[root], label=f"schema.{root}")
        except KeyError as exc:
            raise TargetHarnessError("DRAFT_ROOT_UNKNOWN") from exc
        try:
            Draft202012Validator.check_schema(contract_schema)
            validator = Draft202012Validator(contract_schema)
        except SchemaError as exc:
            raise TargetHarnessError("DRAFT_SCHEMA_INVALID") from exc
        return next(validator.iter_errors(document), None) is None

    def _draft(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        if operation == "draft_document":
            _request_keys(request, {"document", "root"})
            document_valid = self._draft_validate(
                _request_string(request, "root"),
                _json_value(_request_value(request, "document")),
            )
            return TargetObservation(
                "ACCEPT" if document_valid else "REJECT",
                "none" if document_valid else "draft_rejection",
            )
        _request_keys(request, {"negative_documents", "positive_documents"})
        positives = _sequence(
            _request_value(request, "positive_documents"),
            label="draft positive_documents",
        )
        negatives = _sequence(
            _request_value(request, "negative_documents"),
            label="draft negative_documents",
        )
        if not positives or not negatives:
            raise TargetHarnessError("DRAFT_CORPUS_EMPTY")

        def case_valid(raw_case: object) -> bool:
            case = _mapping(raw_case, label="draft corpus case")
            return self._draft_validate(
                _request_string(case, "root"),
                _json_value(_request_value(case, "document")),
            )

        corpus_matches = all(case_valid(case) for case in positives) and all(
            not case_valid(case) for case in negatives
        )
        return TargetObservation(
            "CORPUS_MATCH" if corpus_matches else "REJECT",
            "none" if corpus_matches else "draft_rejection",
        )

    def _registry(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        _request_keys(
            request,
            {"raw", "root"},
            optional={"registry"} if operation == "resolved_binding" else set(),
        )
        root = _request_string(request, "root")
        raw = _raw_bytes(_request_value(request, "raw"))
        observation = _contract_document_observation(
            root=root,
            raw=raw,
            rejection_surface="semantic_rejection",
        )
        if operation != "resolved_binding" or observation.result != "ACCEPT":
            return observation
        registry = request.get("registry")
        if registry is None:
            return observation
        _canonical, contracts, schema = _production_modules()
        binding = _callable(contracts, "validate_resolved_execution_binding")
        validate = _callable(schema, "validate_contract_document")
        try:
            resolved = validate(root, raw)
            registry_model = validate(
                "registry_snapshot_v1",
                _raw_bytes(registry),
            )
            binding(resolved, registry_model)
        except ValueError:
            return TargetObservation("REJECT", "semantic_rejection")
        return TargetObservation("ACCEPT", "none")

    def _legacy_once(
        self,
        request: Mapping[str, object],
    ) -> tuple[TargetObservation, object | None]:
        from pydantic import ValidationError

        _canonical, contracts, _schema = _production_modules()
        resolve = _callable(contracts, "resolve_legacy_llm_snapshot")
        decision_error = _exception_type(contracts, "ContractDecisionError")
        version_type = _model_type(contracts, "LegacySchemaVersion")
        raw = _raw_bytes(_request_value(request, "raw"))
        raw_version = request.get("historical_schema")
        version: object | None = None
        if raw_version is not None:
            if not isinstance(raw_version, str):
                raise TargetHarnessError("LEGACY_VERSION_INVALID")
            try:
                version = _construct(version_type, raw_version)
            except ValueError as exc:
                raise TargetHarnessError("LEGACY_VERSION_INVALID") from exc
        try:
            resolved = resolve(raw, historical_schema=version)
        except decision_error:
            return TargetObservation("REJECT", "contract_decision"), None
        except ValidationError:
            return TargetObservation("REJECT", "contract_decision"), None
        return TargetObservation("ACCEPT", "none"), resolved

    def _legacy(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        _request_keys(
            request,
            {"historical_schema", "raw"},
            optional={"precisions"} if operation == "decimal_context_matrix" else set(),
        )
        if operation == "legacy_snapshot":
            observation, _resolved = self._legacy_once(request)
            return observation
        raw_precisions = _sequence(
            _request_value(request, "precisions"),
            label="legacy precisions",
        )
        precisions: list[int] = []
        for value in raw_precisions:
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise TargetHarnessError("LEGACY_PRECISION_INVALID")
            precisions.append(value)
        serialised: list[str] = []
        for precision in precisions:
            with localcontext() as context:
                context.prec = precision
                observation, resolved = self._legacy_once(request)
            if observation.result != "ACCEPT" or resolved is None:
                return observation
            dump = getattr(resolved, "model_dump", None)
            if not callable(dump):
                raise TargetHarnessError("LEGACY_RESULT_NOT_MODEL")
            value = cast(Callable[..., object], dump)(mode="json")
            serialised.append(
                json.dumps(
                    value,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            )
        if len(set(serialised)) != 1:
            return TargetObservation("REJECT", "semantic_rejection")
        return TargetObservation("ACCEPT", "none")

    def _history(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        from pydantic import ValidationError

        request_contracts: dict[str, tuple[set[str], set[str]]] = {
            "state_transition": ({"after", "before", "layer"}, set()),
            "operation_transition": (
                {"after", "before"},
                {"current_policy_epoch"},
            ),
            "expected_revision": (
                {"current", "expected"},
                {"calibration"},
            ),
            "operation_cancellability": ({"operation"}, set()),
            "registry_history": ({"after", "before"}, set()),
            "operation_actions": (
                {"advertised_actions", "operation"},
                set(),
            ),
        }
        try:
            required_keys, optional_keys = request_contracts[operation]
        except KeyError as exc:
            raise TargetHarnessError("HISTORY_OPERATION_UNKNOWN") from exc
        _request_keys(request, required_keys, optional=optional_keys)
        _canonical, contracts, schema = _production_modules()
        decision_error = _exception_type(contracts, "ContractDecisionError")
        decision_surface = (
            "contract_decision"
            if operation
            in {"expected_revision", "operation_cancellability", "state_transition"}
            else "semantic_rejection"
        )
        try:
            if operation == "state_transition":
                layer_type = _model_type(contracts, "TransitionLayer")
                layer = _construct(
                    layer_type,
                    _request_string(request, "layer"),
                )
                _callable(contracts, "assert_state_transition")(
                    layer,
                    _request_string(request, "before"),
                    _request_string(request, "after"),
                )
            elif operation == "operation_transition":
                operation_type = _model_type(contracts, "OperationRecordV1")
                before = _model_validate(
                    operation_type,
                    _request_value(request, "before"),
                )
                after = _model_validate(
                    operation_type,
                    _request_value(request, "after"),
                )
                _callable(contracts, "assert_operation_phase_transition")(
                    before,
                    after,
                    current_policy_epoch=request.get("current_policy_epoch"),
                )
            elif operation == "expected_revision":
                expected = _request_value(request, "expected")
                current = _request_value(request, "current")
                if (
                    isinstance(expected, bool)
                    or not isinstance(expected, int)
                    or isinstance(current, bool)
                    or not isinstance(current, int)
                ):
                    raise TargetHarnessError("REVISION_INPUT_INVALID")
                _callable(contracts, "assert_expected_revision")(
                    expected=expected,
                    current=current,
                    calibration=_request_bool(
                        request,
                        "calibration",
                        default=False,
                    ),
                )
            elif operation == "operation_cancellability":
                operation_type = _model_type(contracts, "OperationRecordV1")
                operation_model = _model_validate(
                    operation_type,
                    _request_value(request, "operation"),
                )
                _callable(contracts, "assert_operation_cancellable")(
                    operation_model,
                )
            elif operation == "registry_history":
                validate = _callable(schema, "validate_contract_document")
                before = validate(
                    "registry_snapshot_v1",
                    _raw_bytes(_request_value(request, "before")),
                )
                after = validate(
                    "registry_snapshot_v1",
                    _raw_bytes(_request_value(request, "after")),
                )
                _callable(contracts, "validate_registry_history")(before, after)
            elif operation == "operation_actions":
                operation_type = _model_type(contracts, "OperationRecordV1")
                operation_model = _model_validate(
                    operation_type,
                    _request_value(request, "operation"),
                )
                allowed = _callable(contracts, "allowed_operation_actions")(
                    operation_model,
                )
                observed = tuple(
                    getattr(item, "value", item)
                    for item in cast(Sequence[object], allowed)
                )
                advertised = tuple(
                    _string(item, label="advertised action")
                    for item in _sequence(
                        _request_value(request, "advertised_actions"),
                        label="advertised_actions",
                    )
                )
                if observed != advertised:
                    return TargetObservation("REJECT", "semantic_rejection")
            else:
                raise TargetHarnessError("HISTORY_OPERATION_UNKNOWN")
        except decision_error:
            return TargetObservation("REJECT", decision_surface)
        except ValidationError:
            return TargetObservation("REJECT", "semantic_rejection")
        except ValueError:
            return TargetObservation("REJECT", "semantic_rejection")
        return TargetObservation("ACCEPT", "none")

    def _saga(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        from pydantic import ValidationError

        _request_keys(
            request,
            {"mode", "observation", "registry"},
            optional={"raw_task"},
        )
        mode = _request_string(request, "mode")
        if mode not in {"managed_local", "external_local", "no_refine"}:
            raise TargetHarnessError("SAGA_MODE_INVALID")
        _canonical, contracts, schema = _production_modules()
        observation_type = _model_type(contracts, "ReservationSagaObservationV1")
        try:
            observation_payload = _mapping(
                deepcopy(_request_value(request, "observation")),
                label="saga observation",
            )
            raw_task_value = request.get("raw_task")
            if raw_task_value is not None:
                raw_task = _mapping(raw_task_value, label="saga raw_task")
                observation_payload["task"] = _callable(
                    contracts,
                    "observe_main_task_binding",
                )(
                    task_id=_request_string(raw_task, "task_id"),
                    resolved_snapshot_digest=_request_string(
                        raw_task,
                        "resolved_snapshot_digest",
                    ),
                    raw_state=_request_value(raw_task, "state"),
                )
            observation = _model_validate(
                observation_type,
                observation_payload,
            )
            registry_model = _callable(schema, "validate_contract_document")(
                "registry_snapshot_v1",
                _raw_bytes(_request_value(request, "registry")),
            )
            authority_valid = _callable(
                contracts,
                "validate_reservation_authority",
            )(observation, registry_model, mode=mode)
            if authority_valid is not True:
                return TargetObservation("INVARIANT_ERROR", "none")
            outcome = _callable(contracts, "reconcile_reservation_saga")(observation)
        except (ValidationError, ValueError):
            return TargetObservation("INVARIANT_ERROR", "none")
        outcome_value = getattr(outcome, "value", outcome)
        if not isinstance(outcome_value, str):
            raise TargetHarnessError("SAGA_OUTCOME_INVALID")
        result = outcome_value.upper()
        if operation == "reservation_authority" and result in {"PROMOTE", "RETAIN"}:
            result = "ACCEPT"
        return TargetObservation(result, "none")

    def _response_binding(
        self,
        *,
        response_root: str,
        response_raw: bytes,
        registry_raw: bytes,
        function_name: str,
    ) -> TargetObservation:
        from pydantic import ValidationError

        _canonical, contracts, schema = _production_modules()
        validate = _callable(schema, "validate_contract_document")
        binding = _callable(contracts, function_name)
        try:
            response = validate(response_root, response_raw)
            registry = validate("registry_snapshot_v1", registry_raw)
            binding(response, registry)
        except (ValidationError, ValueError):
            return TargetObservation("REJECT", "semantic_rejection")
        return TargetObservation("ACCEPT", "none")

    def _response(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        if operation == "contract_document":
            _request_keys(request, {"raw", "root"})
            return _contract_document_observation(
                root=_request_string(request, "root"),
                raw=_raw_bytes(_request_value(request, "raw")),
                rejection_surface="semantic_rejection",
            )
        function_names = {
            "operation_response_binding": (
                "operation_response_v1",
                "validate_operation_response_binding",
            ),
            "import_response_binding": (
                "import_mutation_response_v1",
                "validate_import_mutation_response_binding",
            ),
            "status_binding": (
                "management_status_response_v1",
                "validate_management_status_binding",
            ),
        }
        try:
            response_root, function_name = function_names[operation]
        except KeyError as exc:
            raise TargetHarnessError("RESPONSE_OPERATION_UNKNOWN") from exc
        _request_keys(request, {"registry", "response"})
        return self._response_binding(
            response_root=response_root,
            response_raw=_raw_bytes(_request_value(request, "response")),
            registry_raw=_raw_bytes(_request_value(request, "registry")),
            function_name=function_name,
        )

    def _semantic_cli_once(
        self,
        *,
        root: str,
        raw: bytes,
    ) -> TargetObservation:
        environment = os.environ.copy()
        backend_path = str(ROOT / "backend")
        prior_pythonpath = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = (
            backend_path
            if not prior_pythonpath
            else f"{backend_path}{os.pathsep}{prior_pythonpath}"
        )
        with (
            tempfile.TemporaryFile() as stdin_file,
            tempfile.TemporaryFile() as stdout_file,
            tempfile.TemporaryFile() as stderr_file,
        ):
            stdin_file.write(raw)
            stdin_file.seek(0)
            try:
                completed = subprocess.run(  # noqa: S603
                    [
                        sys.executable,
                        "-m",
                        "docrestore.managed_local_llm.validator",
                        root,
                        "-",
                    ],
                    check=False,
                    cwd=ROOT,
                    env=environment,
                    stdin=stdin_file,
                    stdout=stdout_file,
                    stderr=stderr_file,
                    timeout=15,
                )
            except subprocess.TimeoutExpired as exc:
                raise TargetHarnessError("SEMANTIC_CLI_TIMEOUT") from exc
            stdout_size = stdout_file.tell()
            stderr_size = stderr_file.tell()
            if stdout_size > 4096 or stderr_size > 65536:
                raise TargetHarnessError("SEMANTIC_CLI_OUTPUT_LIMIT")
            stdout_file.seek(0)
            stdout = stdout_file.read()
        try:
            response = _mapping(
                cast(object, json.loads(stdout.decode("utf-8", errors="strict"))),
                label="semantic CLI response",
            )
        except (UnicodeError, json.JSONDecodeError, WitnessRunnerError) as exc:
            raise TargetHarnessError("SEMANTIC_CLI_PROTOCOL_INVALID") from exc
        _exact_keys(response, {"protocol", "valid"}, label="semantic CLI response")
        if response["protocol"] != "docrestore-managed-local-llm-semantic-validator-v1":
            raise TargetHarnessError("SEMANTIC_CLI_PROTOCOL_INVALID")
        if completed.returncode == 0 and response["valid"] is True:
            return TargetObservation("ACCEPT", "none")
        if completed.returncode == 1 and response["valid"] is False:
            return TargetObservation("REJECT", "cli_invalid")
        raise TargetHarnessError("SEMANTIC_CLI_EXIT_INVALID")

    def _cli(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        if operation == "semantic_cli":
            _request_keys(request, {"raw", "root"})
            return self._semantic_cli_once(
                root=_request_string(request, "root"),
                raw=_raw_bytes(_request_value(request, "raw")),
            )
        _request_keys(request, {"negative_documents", "positive_documents"})
        positives = _sequence(
            _request_value(request, "positive_documents"),
            label="CLI positive_documents",
        )
        negatives = _sequence(
            _request_value(request, "negative_documents"),
            label="CLI negative_documents",
        )
        if not positives or not negatives:
            raise TargetHarnessError("SEMANTIC_CLI_CORPUS_EMPTY")

        def invoke(raw_case: object) -> TargetObservation:
            case = _mapping(raw_case, label="CLI corpus case")
            return self._semantic_cli_once(
                root=_request_string(case, "root"),
                raw=_raw_bytes(_request_value(case, "raw")),
            )

        matches = all(invoke(item).result == "ACCEPT" for item in positives) and all(
            invoke(item).result == "REJECT" for item in negatives
        )
        return TargetObservation(
            "CORPUS_MATCH" if matches else "REJECT",
            "none" if matches else "cli_invalid",
        )

    def _projection(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        from pydantic import ValidationError

        _canonical, contracts, schema = _production_modules()
        if operation == "service_state":
            _request_keys(
                request,
                {"control_state", "generation", "public_state"},
            )
            control_type = _model_type(contracts, "ControlState")
            generation_type = _model_type(contracts, "GenerationRecordV1")
            try:
                control = _construct(
                    control_type,
                    _request_string(request, "control_state"),
                )
                raw_generation = request.get("generation")
                generation = (
                    None
                    if raw_generation is None
                    else _model_validate(generation_type, raw_generation)
                )
                projected = _callable(contracts, "project_service_state")(
                    control,
                    generation,
                )
            except (ValidationError, ValueError):
                return TargetObservation("REJECT", "semantic_rejection")
            projected_value = getattr(projected, "value", projected)
            if projected_value != _request_string(request, "public_state"):
                return TargetObservation("REJECT", "semantic_rejection")
            return TargetObservation("ACCEPT", "none")
        validate = _callable(schema, "validate_contract_document")
        function_names = {
            "readiness_binding": (
                "runtime_readiness_capabilities_v2",
                "validate_readiness_capability_binding",
            ),
            "status_binding": (
                "management_status_response_v1",
                "validate_management_status_binding",
            ),
        }
        try:
            root, function_name = function_names[operation]
            _request_keys(request, {"public", "registry"})
            public = validate(root, _raw_bytes(_request_value(request, "public")))
            registry = validate(
                "registry_snapshot_v1",
                _raw_bytes(_request_value(request, "registry")),
            )
            _callable(contracts, function_name)(public, registry)
        except (ValidationError, ValueError):
            return TargetObservation("REJECT", "semantic_rejection")
        return TargetObservation("ACCEPT", "none")

    def _run_checker(self) -> bool:
        completed = subprocess.run(  # noqa: S603
            [sys.executable, "scripts/check_managed_local_llm_review_matrix.py"],
            check=False,
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        return completed.returncode == 0

    def _quality(
        self,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        if operation == "oracle_ownership":
            _request_keys(request, {"candidate"})
            try:
                exporter = _raw_bytes(
                    _request_value(request, "candidate"),
                ).decode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise TargetHarnessError("QUALITY_CANDIDATE_ENCODING_INVALID") from exc
            forbidden = (
                "review-matrix-v1.json",
                "review-witness-evidence-v1.json",
                "atomic-case-manifest-v1.json",
                "positive-policy-oracle-v1.json",
                "witness-runner-contract-v1.json",
                "wit-04-materialization-v1.json",
                "fixtures/independent",
            )
            accepted = not any(value in exporter for value in forbidden)
        elif operation == "configured_runner":
            _request_keys(request, {"runner"})
            runner = _request_string(request, "runner")
            checker_command = "python scripts/check_managed_local_llm_review_matrix.py"
            if runner == "PRE-COMMIT":
                configured = checker_command in (
                    ROOT / ".pre-commit-config.yaml"
                ).read_text(encoding="utf-8")
            elif runner == "QUALITY-SCRIPT":
                configured = "scripts/check_managed_local_llm_review_matrix.py" in (
                    ROOT / "scripts/check_quality.sh"
                ).read_text(encoding="utf-8")
            else:
                raise TargetHarnessError("QUALITY_RUNNER_UNKNOWN")
            accepted = configured and self._run_checker()
        elif operation == "asset_drift":
            _request_keys(request, {"authoritative", "candidate"})
            candidate = _raw_bytes(_request_value(request, "candidate"))
            authoritative = _raw_bytes(_request_value(request, "authoritative"))
            accepted = candidate == authoritative
        elif operation == "legacy_manifest":
            _request_keys(request, {"entries"})
            entries = _sequence(
                _request_value(request, "entries"),
                label="legacy manifest entries",
            )
            accepted = bool(entries)
            for raw_entry in entries:
                entry = _mapping(raw_entry, label="legacy manifest entry")
                raw = _raw_bytes(_request_value(entry, "raw"))
                length = _request_value(entry, "length")
                digest = _request_string(entry, "sha256")
                commit = _request_string(entry, "producer_commit")
                if (
                    isinstance(length, bool)
                    or not isinstance(length, int)
                    or length != len(raw)
                    or hashlib.sha256(raw).hexdigest() != digest
                    or re.fullmatch(r"[0-9a-f]{40}", commit) is None
                ):
                    accepted = False
        else:
            raise TargetHarnessError("QUALITY_OPERATION_UNKNOWN")
        return TargetObservation(
            "ACCEPT" if accepted else "REJECT",
            "none" if accepted else "quality_rejection",
        )


def _exit_code(report: ExecutionReport, plan: ExecutionPlan) -> int:
    if report.status in {PLAN_STATUS, MATERIALIZED_STATUS, GREEN_STATUS}:
        return cast(int, plan.result_protocol["success_exit"])
    if report.status == INCOMPLETE_STATUS:
        return cast(int, plan.result_protocol["materialization_incomplete_exit"])
    return cast(int, plan.result_protocol["conformance_failure_exit"])


def _print_human(report: ExecutionReport) -> None:
    counts = cast(dict[str, object], report.as_json()["counts"])
    if report.mode == "plan":
        print(
            "managed-local-llm witness runner: WIT-03 计划通过，候选仍为 red "
            f"（{counts['planned_flows']} flows / "
            f"{counts['planned_positive']} positive checkpoints / "
            f"{counts['planned_templates']} templates / "
            f"{counts['planned_atomic']} atomic specs，0 executed）",
        )
        return
    if report.mode == "materialize":
        print(
            "managed-local-llm witness runner: WIT-04 物化通过，候选仍为 red "
            f"（fixtures={counts['materialized_fixtures']}/"
            f"{counts['planned_flows']}，"
            f"prepared={counts['planned_positive']}+"
            f"{counts['planned_atomic']}，0 executed）",
        )
        return
    print(
        "managed-local-llm witness runner: "
        f"{report.status}（fixtures={counts['materialized_fixtures']}/"
        f"{counts['planned_flows']}，positive={counts['positive_passed']}/"
        f"{counts['planned_positive']}，atomic={counts['atomic_passed']}/"
        f"{counts['planned_atomic']}，blocked={counts['atomic_blocked']}）",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 默认编译 plan；物化与真实执行必须显式选择。"""

    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="只编译只读执行计划")
    mode.add_argument(
        "--materialize",
        action="store_true",
        help="验证 WIT-04 fixture 与全部 prepared request，不调用 production",
    )
    mode.add_argument("--execute", action="store_true", help="执行已物化 fixture")
    parser.add_argument(
        "--fixture-root",
        type=Path,
        help="测试专用 fixture 目录；默认使用 contract 中的仓库路径",
    )
    parser.add_argument("--json", action="store_true", help="输出稳定 JSON report")
    args = parser.parse_args(argv)
    try:
        plan = compile_execution_plan()
        if args.execute or args.materialize:
            materialization = materialize_fixtures(
                plan,
                fixture_root=args.fixture_root,
            )
            report = (
                execute_plan(
                    plan,
                    materialization=materialization,
                    target=ProductionWitnessTarget(),
                )
                if args.execute
                else materialization_report(plan, materialization)
            )
        else:
            report = plan_report(plan)
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        MatrixValidationError,
        WitnessRunnerError,
    ) as exc:
        print(
            f"managed-local-llm witness runner: HARNESS_INVALID: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1
    if args.json:
        print(
            json.dumps(
                report.as_json(),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
        )
    else:
        _print_human(report)
    return _exit_code(report, plan)


if __name__ == "__main__":
    raise SystemExit(main())
