# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""WIT-03 分层 runner 的计划、物化、正例门与结果归因回归。"""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from typing import cast

import pytest

from scripts.run_managed_local_llm_review_witness import (
    FAILED_STATUS,
    GREEN_STATUS,
    INCOMPLETE_STATUS,
    MATERIALIZED_STATUS,
    PLAN_STATUS,
    ExecutionPlan,
    PlannedInvocation,
    ProductionWitnessTarget,
    TargetHarnessError,
    TargetObservation,
    WitnessRunnerError,
    _model_validate,
    _prepare_all_requests,
    _wit04_raw_case,
    compile_execution_plan,
    execute_plan,
    materialize_fixtures,
    materialization_report,
    plan_report,
)


ROOT = Path(__file__).parents[2]
RUNNER_PATH = ROOT / "scripts/run_managed_local_llm_review_witness.py"
QUALITY_PATH = ROOT / "scripts/check_quality.sh"
SPDX_COMMENT = (
    "SPDX-FileCopyrightText: 2026 lyty1997; "
    "SPDX-License-Identifier: LicenseRef-DocRestore-Commercial"
)


def _planned_templates(plan: ExecutionPlan, fixture_ref: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in plan.atomic_invocations:
        if item.fixture_ref != fixture_ref or item.source_ref in seen:
            continue
        seen.add(item.source_ref)
        result.append(item.source_ref)
    return result


def _write_synthetic_fixtures(
    root: Path,
    plan: ExecutionPlan,
    *,
    request_overrides: Mapping[str, Mapping[str, object]] | None = None,
    include_parameter_markers: bool = True,
) -> None:
    overrides = request_overrides or {}
    root.mkdir(parents=True, exist_ok=True)
    for location in plan.fixture_locations:
        positive = [
            item
            for item in plan.positive_invocations
            if item.fixture_ref == location.fixture_ref
        ]
        template_ids = _planned_templates(plan, location.fixture_ref)
        templates = {
            item.source_ref: item
            for item in plan.atomic_invocations
            if item.fixture_ref == location.fixture_ref
        }

        def invocation(planned: PlannedInvocation) -> dict[str, object]:
            route = plan.routes[planned.entrypoint_ref]
            parameter_markers = (
                {
                    parameter.domain_id: {"$parameter_id": parameter.domain_id}
                    for parameter in planned.parameters
                }
                if include_parameter_markers
                else {}
            )
            request: dict[str, object] = {
                "test_ref": planned.source_ref,
                **({"test_parameters": parameter_markers} if parameter_markers else {}),
                **dict(overrides.get(planned.source_ref, {})),
            }
            return {
                "ref": planned.source_ref,
                "operation": sorted(route.allowed_operations)[0],
                "request": request,
            }

        document = {
            "$comment": SPDX_COMMENT,
            "schema_version": 1,
            "fixture_id": location.fixture_ref,
            "fixture_status": "materialized_wit_04",
            "flow_ref": location.flow_ref,
            "source_oracle_id": plan.source_oracle_id,
            "documents": {},
            "positive_checkpoint_invocations": [invocation(item) for item in positive],
            "case_template_invocations": [
                invocation(templates[template_id]) for template_id in template_ids
            ],
        }
        (root / location.relative_path.name).write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def _expected_observations(plan: ExecutionPlan) -> dict[str, TargetObservation]:
    result: dict[str, TargetObservation] = {}
    for item in (*plan.positive_invocations, *plan.atomic_invocations):
        result[item.source_ref] = TargetObservation(
            result=item.expected_result,
            surface=item.expected_surface,
        )
    return result


class _MappingTarget:
    def __init__(
        self,
        observations: Mapping[str, TargetObservation],
        *,
        harness_failures: frozenset[str] = frozenset(),
    ) -> None:
        self._observations = observations
        self._harness_failures = harness_failures
        self.calls: list[dict[str, object]] = []

    def invoke(
        self,
        *,
        adapter: str,
        operation: str,
        request: Mapping[str, object],
    ) -> TargetObservation:
        ref = request.get("test_ref")
        if not isinstance(ref, str):
            raise TargetHarnessError("TEST_REF_MISSING")
        self.calls.append(
            {
                "adapter": adapter,
                "operation": operation,
                "request": dict(request),
            },
        )
        if ref in self._harness_failures:
            raise TargetHarnessError("SYNTHETIC_HARNESS_FAILURE")
        return self._observations[ref]


def test_wit_03_plan_compiles_all_routes_without_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject_production_import() -> object:
        raise AssertionError("plan mode 不得导入 production package")

    monkeypatch.setattr(
        "scripts.run_managed_local_llm_review_witness._production_modules",
        reject_production_import,
    )
    plan = compile_execution_plan()
    report = plan_report(plan)
    assert len(plan.routes) == 11
    assert len(plan.fixture_locations) == 12
    assert len(plan.positive_invocations) == 38
    assert len({item.source_ref for item in plan.atomic_invocations}) == 144
    assert len(plan.atomic_invocations) == 438
    assert report.status == PLAN_STATUS
    assert report.positive_executed == 0
    assert report.atomic_executed == 0


def test_wit_03_missing_fixture_is_exit_domain_with_zero_target_calls(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    materialization = materialize_fixtures(plan, fixture_root=tmp_path)
    target = _MappingTarget(_expected_observations(plan))
    report = execute_plan(plan, materialization=materialization, target=target)
    assert report.status == INCOMPLETE_STATUS
    assert len(report.missing_fixtures) == 12
    assert report.positive_executed == 0
    assert report.atomic_executed == 0
    assert target.calls == []


def test_wit_03_fixture_cannot_smuggle_expected_result(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    _write_synthetic_fixtures(tmp_path, plan)
    first_path = tmp_path / plan.fixture_locations[0].relative_path.name
    document = cast(
        dict[str, object],
        json.loads(first_path.read_text(encoding="utf-8")),
    )
    invocations = cast(
        list[dict[str, object]],
        document["positive_checkpoint_invocations"],
    )
    request = cast(dict[str, object], invocations[0]["request"])
    request["expected_result"] = "ACCEPT"
    first_path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(WitnessRunnerError, match="非法声明 expected_result"):
        materialize_fixtures(plan, fixture_root=tmp_path)


def test_wit_03_synthetic_target_proves_runner_can_execute_438_specs(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    _write_synthetic_fixtures(tmp_path, plan)
    materialization = materialize_fixtures(plan, fixture_root=tmp_path)
    target = _MappingTarget(_expected_observations(plan))
    report = execute_plan(plan, materialization=materialization, target=target)
    assert report.status == GREEN_STATUS
    assert report.positive_executed == report.positive_passed == 38
    assert report.atomic_executed == report.atomic_passed == 438
    assert report.atomic_blocked == 0
    assert report.failures == ()
    assert len(target.calls) == 476


def test_wit_03_positive_failure_blocks_only_its_twin_cases(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    _write_synthetic_fixtures(tmp_path, plan)
    observations = _expected_observations(plan)
    observations["CHECK-STRICT-INPUT-01"] = TargetObservation(
        "REJECT",
        "canonical_contract",
    )
    target = _MappingTarget(observations)
    report = execute_plan(
        plan,
        materialization=materialize_fixtures(plan, fixture_root=tmp_path),
        target=target,
    )
    blocked = sum(
        item.fixture_ref == "FIXTURE-STRICT-INPUT" for item in plan.atomic_invocations
    )
    blocked_refs = {
        item.source_ref
        for item in plan.atomic_invocations
        if item.fixture_ref == "FIXTURE-STRICT-INPUT"
    }
    assert report.status == FAILED_STATUS
    assert report.atomic_blocked == blocked
    assert report.atomic_executed == 438 - blocked
    assert not any(
        cast(dict[str, object], call["request"])["test_ref"] in blocked_refs
        for call in target.calls
    )


def test_wit_03_rejection_must_match_error_surface(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    _write_synthetic_fixtures(tmp_path, plan)
    observations = _expected_observations(plan)
    observations["CASE-LICENSE-001-E01"] = TargetObservation(
        "REJECT",
        "contract_decision",
    )
    report = execute_plan(
        plan,
        materialization=materialize_fixtures(plan, fixture_root=tmp_path),
        target=_MappingTarget(observations),
    )
    failure = next(
        item for item in report.failures if item.invocation_id == "CASE-LICENSE-001-E01"
    )
    assert report.status == FAILED_STATUS
    assert failure.reason == "ATOMIC_OBSERVATION_MISMATCH"
    assert failure.expected_surface == "semantic_rejection"
    assert failure.observed_surface == "contract_decision"


def test_wit_03_parameter_placeholder_expands_each_member(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    template_ref = "CASE-MODEL-001-E03"
    _write_synthetic_fixtures(
        tmp_path,
        plan,
        request_overrides={
            template_ref: {
                "member": {"$parameter_value": "DOMAIN-MODEL-INVALID-SEGMENT"},
            },
        },
    )
    target = _MappingTarget(_expected_observations(plan))
    report = execute_plan(
        plan,
        materialization=materialize_fixtures(plan, fixture_root=tmp_path),
        target=target,
    )
    observed = [
        cast(dict[str, object], call["request"])["member"]
        for call in target.calls
        if cast(dict[str, object], call["request"])["test_ref"] == template_ref
    ]
    assert report.status == GREEN_STATUS
    assert observed == [
        "/Qwen/model",
        "openai//model",
        "openai/./model",
        "openai/../model",
    ]


def test_wit_03_select_requires_and_resolves_the_complete_domain(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    template_ref = "CASE-MODEL-001-E03"
    cases = {
        "LEADING-EMPTY": "leading",
        "MIDDLE-EMPTY": "middle",
        "DOT": "dot",
        "DOTDOT": "dotdot",
    }
    _write_synthetic_fixtures(
        tmp_path,
        plan,
        request_overrides={
            template_ref: {
                "selected": {
                    "$select": {
                        "domain": "DOMAIN-MODEL-INVALID-SEGMENT",
                        "cases": cases,
                    },
                },
            },
        },
    )
    target = _MappingTarget(_expected_observations(plan))
    report = execute_plan(
        plan,
        materialization=materialize_fixtures(plan, fixture_root=tmp_path),
        target=target,
    )
    observed = [
        cast(dict[str, object], call["request"])["selected"]
        for call in target.calls
        if cast(dict[str, object], call["request"])["test_ref"] == template_ref
    ]
    assert report.status == GREEN_STATUS
    assert observed == ["leading", "middle", "dot", "dotdot"]


def test_wit_03_resolves_all_fixture_references_before_first_target_call(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    _write_synthetic_fixtures(
        tmp_path,
        plan,
        request_overrides={
            "CASE-LICENSE-001-E01": {
                "unresolved": {"$document": "missing-document"},
            },
        },
    )
    target = _MappingTarget(_expected_observations(plan))
    with pytest.raises(WitnessRunnerError, match="引用未知 document"):
        execute_plan(
            plan,
            materialization=materialize_fixtures(plan, fixture_root=tmp_path),
            target=target,
        )
    assert target.calls == []


def test_wit_03_rejects_parameterized_requests_that_collapse_the_quantifier(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    _write_synthetic_fixtures(
        tmp_path,
        plan,
        include_parameter_markers=False,
    )
    target = _MappingTarget(_expected_observations(plan))
    with pytest.raises(WitnessRunnerError, match="参数域未逐 atomic case 改变"):
        execute_plan(
            plan,
            materialization=materialize_fixtures(plan, fixture_root=tmp_path),
            target=target,
        )
    assert target.calls == []


def test_wit_03_harness_exception_never_counts_as_contract_rejection(
    tmp_path: Path,
) -> None:
    plan = compile_execution_plan()
    _write_synthetic_fixtures(tmp_path, plan)
    target = _MappingTarget(
        _expected_observations(plan),
        harness_failures=frozenset({"CASE-LICENSE-001-E01"}),
    )
    report = execute_plan(
        plan,
        materialization=materialize_fixtures(plan, fixture_root=tmp_path),
        target=target,
    )
    failure = next(
        item for item in report.failures if item.invocation_id == "CASE-LICENSE-001-E01"
    )
    assert report.status == FAILED_STATUS
    assert failure.reason == "SYNTHETIC_HARNESS_FAILURE"
    assert failure.observed_surface == "harness_error"
    assert report.atomic_executed == 437
    assert report.atomic_passed == 437


def test_wit_03_production_adapter_normalizes_preparse_surface() -> None:
    target = ProductionWitnessTarget()
    accepted = target.invoke(
        adapter="preparse",
        operation="strict_json",
        request={"raw": {"encoding": "utf8", "value": '{"value":1}'}},
    )
    rejected = target.invoke(
        adapter="preparse",
        operation="strict_json",
        request={
            "raw": {
                "encoding": "utf8",
                "value": '{"value":9223372036854775808}',
            },
        },
    )
    assert accepted == TargetObservation("ACCEPT", "none")
    assert rejected == TargetObservation("REJECT", "canonical_contract")
    with pytest.raises(TargetHarnessError) as captured:
        target.invoke(
            adapter="preparse",
            operation="strict_json",
            request={
                "raw": {"encoding": "utf8", "value": '{"value":1}'},
                "ignored_parameter_marker": "must-not-be-accepted",
            },
        )
    assert captured.value.reason == "TARGET_REQUEST_FIELDS_INVALID"


def test_wit_04_compact_parser_cases_hit_the_exact_production_boundaries() -> None:
    target = ProductionWitnessTarget()
    boundary = _wit04_raw_case("canonical-all-limits-at")
    assert len(boundary) == 16 * 1024 * 1024
    assert boundary.count(b"null") == 99_924
    assert b'"string":"' + b"s" * (8 * 1024 * 1024) + b'"}' in boundary
    accepted = target.invoke(
        adapter="preparse",
        operation="strict_json",
        request={
            "raw": {
                "encoding": "witness_case",
                "value": "canonical-all-limits-at",
            },
        },
    )
    assert accepted == TargetObservation("ACCEPT", "none")
    for case_id in (
        "canonical-byte-limit-plus-one",
        "canonical-depth-limit-plus-one",
        "canonical-node-limit-plus-one",
        "canonical-integer-overflow",
        "canonical-invalid-utf8",
    ):
        rejected = target.invoke(
            adapter="preparse",
            operation="strict_json",
            request={"raw": {"encoding": "witness_case", "value": case_id}},
        )
        assert rejected == TargetObservation("REJECT", "canonical_contract")


def test_wit_04_asset_cases_bind_the_checked_in_bytes() -> None:
    target = ProductionWitnessTarget()
    for asset_id in ("SCHEMA", "GOLDEN", "NEGATIVE", "BOM", "TRUNCATED", "DUPLICATE"):
        observed = target.invoke(
            adapter="quality",
            operation="asset_drift",
            request={
                "authoritative": {
                    "encoding": "checked_asset",
                    "value": asset_id,
                },
                "candidate": {
                    "encoding": "checked_asset_mutated",
                    "value": asset_id,
                },
            },
        )
        assert observed == TargetObservation("REJECT", "quality_rejection")


def test_wit_04_saga_adapter_requires_joint_registry_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, object, str]] = []

    class Observation:
        @classmethod
        def model_validate(cls, value: object) -> object:
            return value

    def validate_document(root: str, raw: bytes) -> object:
        assert root == "registry_snapshot_v1"
        assert raw == b'{"registry":true}'
        return {"validated": True}

    def validate_authority(
        observation: object,
        registry: object,
        *,
        mode: str,
    ) -> bool:
        calls.append((observation, registry, mode))
        return True

    contracts = SimpleNamespace(
        ReservationSagaObservationV1=Observation,
        validate_reservation_authority=validate_authority,
        reconcile_reservation_saga=lambda _observation: "promote",
    )
    schema = SimpleNamespace(validate_contract_document=validate_document)
    monkeypatch.setattr(
        "scripts.run_managed_local_llm_review_witness._production_modules",
        lambda: (SimpleNamespace(), contracts, schema),
    )
    observed = ProductionWitnessTarget().invoke(
        adapter="saga",
        operation="reservation_authority",
        request={
            "mode": "managed_local",
            "observation": {"fixture": True},
            "registry": {
                "encoding": "json",
                "value": {"registry": True},
            },
        },
    )
    assert observed == TargetObservation("ACCEPT", "none")
    assert calls == [({"fixture": True}, {"validated": True}, "managed_local")]


def test_wit_04_direct_typed_adapter_uses_the_json_boundary() -> None:
    calls: list[tuple[bytes, bool]] = []

    class JsonBoundaryModel:
        @classmethod
        def model_validate_json(cls, raw: bytes, *, strict: bool) -> object:
            calls.append((raw, strict))
            return {"validated": True}

        @classmethod
        def model_validate(cls, _value: object) -> object:
            raise AssertionError("strict enum 输入不得走 Python object boundary")

    observed = _model_validate(JsonBoundaryModel, {"state": "running"})
    assert observed == {"validated": True}
    assert calls == [(b'{"state":"running"}', True)]


def test_wit_04_repository_fixtures_materialize_every_request() -> None:
    plan = compile_execution_plan()
    materialization = materialize_fixtures(plan)
    prepared = _prepare_all_requests(plan, materialization)
    report = materialization_report(plan, materialization)
    assert len(materialization.fixtures) == 12
    assert len(prepared) == 38 + 438
    assert materialization.missing_paths == ()
    assert report.status == MATERIALIZED_STATUS
    assert report.materialized_fixtures == 12
    assert report.atomic_executed == 0


def test_wit_03_cli_plan_is_cwd_independent_and_execute_missing_is_two(
    tmp_path: Path,
) -> None:
    planned = subprocess.run(  # noqa: S603
        [sys.executable, str(RUNNER_PATH), "--plan", "--json"],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    plan_document = cast(dict[str, object], json.loads(planned.stdout))
    assert planned.returncode == 0
    assert plan_document["status"] == PLAN_STATUS
    assert cast(dict[str, object], plan_document["counts"])["atomic_executed"] == 0

    materialized = subprocess.run(  # noqa: S603
        [sys.executable, str(RUNNER_PATH), "--materialize", "--json"],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    materialized_document = cast(
        dict[str, object],
        json.loads(materialized.stdout),
    )
    assert materialized.returncode == 0
    assert materialized_document["status"] == MATERIALIZED_STATUS
    materialized_counts = cast(
        dict[str, object],
        materialized_document["counts"],
    )
    assert materialized_counts["materialized_fixtures"] == 12
    assert materialized_counts["atomic_executed"] == 0

    executed = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(RUNNER_PATH),
            "--execute",
            "--fixture-root",
            str(tmp_path),
            "--json",
        ],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    execute_document = cast(dict[str, object], json.loads(executed.stdout))
    assert executed.returncode == 2
    assert execute_document["status"] == INCOMPLETE_STATUS
    assert cast(dict[str, object], execute_document["counts"])["atomic_executed"] == 0


def test_quality_script_binds_pytest_to_the_current_checkout() -> None:
    quality_script = QUALITY_PATH.read_text(encoding="utf-8")
    assert 'PYTHONPATH="$ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"' in quality_script
    assert "python3 -m pytest --tb=short" in quality_script
    assert "run_required pytest --tb=short" not in quality_script
