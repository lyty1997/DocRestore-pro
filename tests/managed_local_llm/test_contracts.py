# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""#78 schema/golden、失败语义与跨库线性化谓词。"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import cast, get_origin

import pytest
from pydantic import ValidationError

from docrestore.managed_local_llm.canonical import (
    CanonicalContractError,
    canonical_json_bytes,
    exact_bytes_sha256,
    strict_json_loads,
)
from docrestore.managed_local_llm.contracts import (
    ERROR_SPECS,
    STATE_TRANSITIONS,
    AllocationCertificationV1,
    AllocationSnapshotV1,
    CalibrationState,
    CanonicalChatRequestV1,
    ContractDecisionError,
    ControlState,
    CredentialSource,
    ErrorStage,
    GenerationState,
    IdempotencyDecision,
    IdempotencyRecordV1,
    ExternalLocalIntentV1,
    InferenceIdentityV1,
    LegacyResolvedMode,
    LegacySchemaVersion,
    LeaseState,
    LocalLLMErrorCode,
    LogicalArtifactIdentityV1,
    ManagedLocalLLMCatalogV1,
    ManagedResolvedExecutionV1,
    MutationTarget,
    OperationAction,
    OperationFingerprintMaterialV1,
    OperationKind,
    OperationPhase,
    OperationRecordV1,
    OperationState,
    OwnedResourceState,
    PersistedExternalLocalIntentV1,
    PublishedEntityState,
    RegistrySnapshotV1,
    ReservationSagaObservationV1,
    RuntimeBuildIdentityV1,
    SagaOutcome,
    SemanticCertificationV1,
    SemanticIdentityV1,
    ServiceState,
    TransitionLayer,
    UploadAttemptState,
    allowed_operation_actions,
    assert_expected_revision,
    assert_state_transition,
    decide_idempotency,
    digest_allocation_certification,
    digest_chat_request,
    digest_inference_identity,
    digest_logical_artifact,
    digest_operation_fingerprint,
    digest_resolved_execution,
    digest_runtime_build,
    digest_semantic_certification,
    digest_semantic_identity,
    project_service_state,
    persist_llm_intent,
    reconcile_reservation_saga,
    resolve_legacy_llm_snapshot,
    make_stable_error,
)
from docrestore.managed_local_llm.schema import (
    ARRAY_SEMANTICS,
    CONTRACT_ROOTS,
    DIGEST_DOMAINS,
    FIXED_POINT_UNITS,
    LEGACY_BACKFILL_MATRIX,
    RESERVATION_SAGA_PREDICATE,
    VERSION_POLICY,
    schema_bundle,
    schema_bundle_bytes,
    validate_contract_document,
)


FIXTURE_ROOT = Path(__file__).parent / "fixtures/v1"
SCHEMA_PATH = (
    Path(__file__).parents[2]
    / "backend/docrestore/managed_local_llm/schema/managed-local-llm-v1.schema.json"
)


def _load_json(path: Path) -> dict[str, object]:
    parsed = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    return cast(dict[str, object], parsed)


@pytest.fixture(scope="module")
def golden() -> dict[str, object]:
    return _load_json(FIXTURE_ROOT / "contract-golden-v1.json")


@pytest.fixture(scope="module")
def objects(golden: dict[str, object]) -> dict[str, dict[str, object]]:
    raw = golden["objects"]
    assert isinstance(raw, dict)
    return cast(dict[str, dict[str, object]], raw)


def _validated(
    objects: dict[str, dict[str, object]],
    name: str,
) -> object:
    record = objects[name]
    return validate_contract_document(
        cast(str, record["contract"]),
        canonical_json_bytes(record["payload"]),
    )


def test_checked_in_schema_bundle_is_exact_export(
    golden: dict[str, object],
) -> None:
    expected = schema_bundle_bytes()
    assert SCHEMA_PATH.read_bytes() == expected
    assert hashlib.sha256(expected).hexdigest() == golden["schema_bundle_sha256"]


def test_every_schema_root_is_self_describing() -> None:
    bundle = schema_bundle()
    contracts = cast(dict[str, dict[str, object]], bundle["contracts"])
    assert set(contracts) == set(CONTRACT_ROOTS)
    assert all(
        schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        and str(schema["$id"]).endswith(name)
        for name, schema in contracts.items()
    )
    assert bundle["bundle_schema_version"] == 1
    assert bundle["contract_schema_version"] == 1
    assert bundle["cache_schema_version"] == 2
    assert set(DIGEST_DOMAINS) == {
        "allocation_certification",
        "allocation_snapshot",
        "blocklist",
        "cache_key",
        "inference_identity",
        "logical_artifact",
        "operation_fingerprint",
        "request_body",
        "resolved_snapshot",
        "runtime_build",
        "semantic_certification",
        "semantic_identity",
    }
    assert {row[2] for row in RESERVATION_SAGA_PREDICATE} == {
        "invariant_error",
        "promote",
        "release",
        "retain",
    }
    assert {row[1] for row in LEGACY_BACKFILL_MATRIX} == {
        "cloud",
        "external_local",
        "legacy_refine_disabled",
        "reject:LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED",
    }
    assert {denominator for denominator, _ in FIXED_POINT_UNITS.values()} == {
        1_000,
        1_000_000,
    }
    assert VERSION_POLICY["unknown_version"] == "fail_closed"
    assert VERSION_POLICY["extra_fields"] == "reject"


def test_every_array_semantic_points_to_a_real_typed_field() -> None:
    from docrestore.managed_local_llm import contracts as contract_models

    assert {
        path for path, (kind, _sort_by) in ARRAY_SEMANTICS.items() if kind == "sequence"
    } == {
        "CanonicalChatRequestV1.messages",
        "SamplingConfigV1.sampler_order",
        "SamplingConfigV1.stop",
    }
    declared: set[str] = set()
    pending = list(contract_models.ContractModel.__subclasses__())
    while pending:
        model = pending.pop()
        pending.extend(model.__subclasses__())
        for field_name, field in model.model_fields.items():
            if get_origin(field.annotation) is tuple:
                declared.add(f"{model.__name__}.{field_name}")
    assert set(ARRAY_SEMANTICS) == declared

    for path, (kind, sort_by) in ARRAY_SEMANTICS.items():
        model_name, field_name = path.split(".", maxsplit=1)
        model = getattr(contract_models, model_name)
        assert field_name in model.model_fields
        assert kind in {"sequence", "set"}
        assert (kind == "sequence") == (not sort_by)


def test_all_positive_documents_are_consumable(
    objects: dict[str, dict[str, object]],
) -> None:
    for record in objects.values():
        validate_contract_document(
            cast(str, record["contract"]),
            canonical_json_bytes(record["payload"]),
        )


def test_canonical_json_golden_vector(golden: dict[str, object]) -> None:
    vector = cast(dict[str, object], golden["canonical_vector"])
    assert canonical_json_bytes(vector["payload"]).hex() == vector["expected_utf8_hex"]


def test_digest_golden_vectors(
    golden: dict[str, object],
    objects: dict[str, dict[str, object]],
) -> None:
    expected = cast(dict[str, str], golden["digests"])
    runtime = cast(RuntimeBuildIdentityV1, _validated(objects, "runtime_build"))
    semantic = cast(SemanticIdentityV1, _validated(objects, "semantic_identity"))
    semantic_cert = cast(
        SemanticCertificationV1,
        _validated(objects, "semantic_certification"),
    )
    allocation_cert = cast(
        AllocationCertificationV1,
        _validated(objects, "allocation_certification"),
    )
    allocation = cast(
        AllocationSnapshotV1,
        _validated(objects, "allocation_snapshot"),
    )
    inference = cast(
        InferenceIdentityV1,
        _validated(objects, "inference_identity"),
    )
    operation = cast(
        OperationFingerprintMaterialV1,
        _validated(objects, "operation_fingerprint"),
    )
    chat = cast(
        CanonicalChatRequestV1,
        _validated(objects, "chat_request"),
    )
    logical = cast(
        LogicalArtifactIdentityV1,
        _validated(objects, "logical_artifact"),
    )
    resolved = cast(
        ManagedResolvedExecutionV1,
        _validated(objects, "resolved_execution"),
    )
    catalog = cast(
        ManagedLocalLLMCatalogV1,
        _validated(objects, "catalog"),
    )

    assert digest_runtime_build(runtime) == expected["runtime_build"]
    assert digest_semantic_identity(semantic) == expected["semantic_identity"]
    assert (
        digest_semantic_certification(semantic_cert.material)
        == expected["semantic_certification"]
    )
    assert (
        digest_allocation_certification(allocation_cert.material)
        == expected["allocation_certification"]
    )
    assert digest_inference_identity(inference) == expected["inference_identity"]
    assert digest_operation_fingerprint(operation) == expected["operation_fingerprint"]
    assert digest_chat_request(chat) == expected["chat_request"]
    assert digest_logical_artifact(logical) == expected["logical_artifact"]
    assert digest_resolved_execution(resolved) == expected["resolved_execution"]
    assert (
        exact_bytes_sha256(canonical_json_bytes(catalog))
        == expected["catalog_exact_bytes"]
    )
    assert allocation_cert.material.profile.slots == 1
    assert allocation.slots == inference.slots


def test_negative_fixture_rejects_unknown_and_injection_fields() -> None:
    negative = _load_json(FIXTURE_ROOT / "contract-negative-v1.json")
    decision_cases = cast(dict[str, object], negative["decision_cases"])
    assert set(decision_cases) == {
        "idempotency_key_reuse",
        "illegal_state_transition",
        "reservation_digest_mismatch",
        "revision_mismatch",
    }
    cases = cast(list[dict[str, object]], negative["cases"])
    assert {
        "unknown-field",
        "unknown-version",
        "managed-path-injection",
        "managed-endpoint-injection",
        "no-refine-credential-injection",
        "endpoint-userinfo-injection",
        "endpoint-dot-segment-injection",
        "stable-error-exception-text",
        "cache-key-mismatch",
        "readiness-identity-leak-while-stopped",
    } == {cast(str, case["name"]) for case in cases}
    for case in cases:
        with pytest.raises(ValidationError):
            validate_contract_document(
                cast(str, case["contract"]),
                canonical_json_bytes(case["payload"]),
            )


@pytest.mark.parametrize(
    "filename",
    [
        "corrupt-truncated.json.invalid",
        "duplicate-member.json.invalid",
        "bom.json.invalid",
    ],
)
def test_malformed_json_fixtures_fail_closed(filename: str) -> None:
    with pytest.raises(CanonicalContractError):
        strict_json_loads((FIXTURE_ROOT / filename).read_bytes())


def test_canonical_parser_rejects_float_non_nfc_and_large_integer() -> None:
    with pytest.raises(CanonicalContractError, match="float"):
        strict_json_loads(b'{"value":1.0}')
    with pytest.raises(CanonicalContractError, match="NFC"):
        strict_json_loads('{"value":"e\u0301"}'.encode())
    with pytest.raises(CanonicalContractError, match="surrogate"):
        strict_json_loads(b'{"value":"\\ud800"}')
    with pytest.raises(CanonicalContractError, match="64-bit"):
        strict_json_loads(b'{"value":9223372036854775808}')
    deep: object = "leaf"
    for _ in range(70):
        deep = [deep]
    with pytest.raises(CanonicalContractError, match="depth"):
        strict_json_loads(json.dumps(deep).encode())


def test_stable_error_registry_is_total_and_has_no_free_text_surface() -> None:
    assert set(ERROR_SPECS) == set(LocalLLMErrorCode)
    assert len({item.value for item in LocalLLMErrorCode}) == len(
        LocalLLMErrorCode,
    )
    assert {spec.http_status for spec in ERROR_SPECS.values()} == {
        400,
        403,
        404,
        409,
        412,
        500,
        502,
        503,
        507,
    }
    error_schema = schema_bundle()["contracts"]
    stable = cast(
        dict[str, object], cast(dict[str, object], error_schema)["stable_error_v1"]
    )
    encoded = json.dumps(stable, sort_keys=True)
    assert '"detail"' not in encoded
    assert '"message"' not in encoded
    assert '"exception"' not in encoded


def test_state_transition_registry_covers_every_state_enum() -> None:
    expected = {
        TransitionLayer.PUBLISHED_ENTITY: PublishedEntityState,
        TransitionLayer.OPERATION: OperationState,
        TransitionLayer.CONTROL: ControlState,
        TransitionLayer.GENERATION: GenerationState,
        TransitionLayer.CALIBRATION: CalibrationState,
        TransitionLayer.OWNED_RESOURCE: OwnedResourceState,
        TransitionLayer.LEASE: LeaseState,
        TransitionLayer.UPLOAD_ATTEMPT: UploadAttemptState,
    }
    for layer, enum_type in expected.items():
        transitions = STATE_TRANSITIONS[layer]
        values = {item.value for item in enum_type}
        assert set(transitions) == values
        assert all(set(targets).issubset(values) for targets in transitions.values())


def test_illegal_transition_fixture_returns_stable_invariant(
    golden: dict[str, object],
) -> None:
    case = cast(dict[str, str], golden["illegal_transition_case"])
    with pytest.raises(ContractDecisionError) as captured:
        assert_state_transition(
            TransitionLayer(case["layer"]),
            case["before"],
            case["after"],
        )
    assert captured.value.error.code is LocalLLMErrorCode.STATE_INVARIANT
    assert captured.value.error.params == {
        "phase": "operation:succeeded:running",
    }


def test_cleanup_required_is_explicit_nonterminal_state() -> None:
    assert OperationState.CLEANUP_REQUIRED.value == "cleanup_required"
    assert STATE_TRANSITIONS[TransitionLayer.OPERATION]["cleanup_required"] == (
        "cancelled",
        "failed",
        "succeeded",
    )
    cleanup = OperationRecordV1(
        schema_version=1,
        operation_id="operation-cleanup-0001",
        kind=OperationKind.DELETE,
        state=OperationState.CLEANUP_REQUIRED,
        phase=OperationPhase.CLEANUP,
        target_identity=None,
        progress=None,
        pause_requested=False,
        cancel_requested=False,
        owner_instance_id="runtime-instance-0001",
        attempt=1,
        heartbeat_unix_ms=1,
        error=make_stable_error(
            LocalLLMErrorCode.CLEANUP_FAILED,
            stage=ErrorStage.CLEANUP,
            params={"phase": "trash-cleanup"},
        ),
        created_unix_ms=1,
        updated_unix_ms=2,
    )
    assert cleanup.state is OperationState.CLEANUP_REQUIRED


def test_revision_mismatch_has_only_cas_params(
    golden: dict[str, object],
) -> None:
    case = cast(dict[str, int], golden["revision_case"])
    with pytest.raises(ContractDecisionError) as captured:
        assert_expected_revision(
            expected=case["expected"],
            current=case["current"],
        )
    error = captured.value.error
    assert error.code is LocalLLMErrorCode.SELECTION_REVISION_MISMATCH
    assert error.action.value == "refresh"
    assert error.params == {
        "expected_revision": case["expected"],
        "current_revision": case["current"],
    }
    assert_expected_revision(expected=12, current=12)


def test_idempotency_replay_and_key_reuse_mismatch(
    golden: dict[str, object],
) -> None:
    case = cast(dict[str, object], golden["idempotency_case"])
    record = IdempotencyRecordV1.model_validate_json(
        canonical_json_bytes(case["record"]),
    )
    assert (
        decide_idempotency(
            record,
            target=MutationTarget.OPERATIONS,
            action="install",
            canonical_request_digest=cast(str, case["same_digest"]),
        )
        is IdempotencyDecision.REPLAY
    )
    assert (
        decide_idempotency(
            None,
            target=MutationTarget.OPERATIONS,
            action="install",
            canonical_request_digest=cast(str, case["same_digest"]),
        )
        is IdempotencyDecision.CREATE
    )
    with pytest.raises(ContractDecisionError) as captured:
        decide_idempotency(
            record,
            target=MutationTarget.OPERATIONS,
            action="install",
            canonical_request_digest=cast(str, case["different_digest"]),
        )
    assert captured.value.error.code is LocalLLMErrorCode.IDEMPOTENCY_MISMATCH
    with pytest.raises(ContractDecisionError):
        decide_idempotency(
            record,
            target=MutationTarget.SERVICE_ACTIONS,
            action="install",
            canonical_request_digest=cast(str, case["same_digest"]),
        )


def test_reservation_saga_golden_matrix(golden: dict[str, object]) -> None:
    cases = cast(list[dict[str, object]], golden["saga_cases"])
    assert {case["expected"] for case in cases} == {
        "promote",
        "release",
        "retain",
        "invariant_error",
    }
    for case in cases:
        observation = cast(
            ReservationSagaObservationV1,
            validate_contract_document(
                "reservation_saga_observation_v1",
                canonical_json_bytes(case["observation"]),
            ),
        )
        assert reconcile_reservation_saga(observation).value == case["expected"]


def test_active_lease_without_task_is_invariant_error(
    golden: dict[str, object],
) -> None:
    active = next(
        case
        for case in cast(list[dict[str, object]], golden["saga_cases"])
        if case["name"] == "active-exact"
    )
    payload = deepcopy(cast(dict[str, object], active["observation"]))
    payload["task"] = None
    observation = ReservationSagaObservationV1.model_validate_json(
        canonical_json_bytes(payload),
    )
    assert reconcile_reservation_saga(observation) is SagaOutcome.INVARIANT_ERROR


def test_legacy_golden_matrix_never_synthesizes_managed_identity(
    golden: dict[str, object],
) -> None:
    cases = cast(list[dict[str, str]], golden["legacy_cases"])
    for case in cases:
        raw = case["raw_json"].encode()
        result = resolve_legacy_llm_snapshot(
            raw,
            historical_schema=LegacySchemaVersion(case["historical_schema"]),
        )
        assert result.mode.value == case["expected_mode"]
        assert result.managed_identity is None
        assert result.raw_json_digest == exact_bytes_sha256(raw)
        assert result.mode is not LegacyResolvedMode.EXTERNAL_LOCAL or (
            result.config.provider == "local" and bool(result.config.api_base)
        )
    autodetected = resolve_legacy_llm_snapshot(
        cases[0]["raw_json"].encode(),
        historical_schema=None,
    )
    assert autodetected.historical_default_table_version is (
        LegacySchemaVersion.CONFIG_V7
    )


def test_legacy_defaults_are_versioned_and_raw_credentials_are_not_copied(
    golden: dict[str, object],
) -> None:
    cases = {
        cast(str, case["name"]): cast(dict[str, str], case)
        for case in cast(list[dict[str, object]], golden["legacy_cases"])
    }
    v1_case = cases["cloud-v1-defaults"]
    v5_case = cases["cloud-v5-dynamic-timeout"]
    v1 = resolve_legacy_llm_snapshot(
        v1_case["raw_json"].encode(),
        historical_schema=LegacySchemaVersion.CONFIG_V1,
    )
    v5 = resolve_legacy_llm_snapshot(
        v5_case["raw_json"].encode(),
        historical_schema=LegacySchemaVersion.CONFIG_V5,
    )
    assert v1.config.timeout_millis == 600_000
    assert v1.config.timeout_per_1k_chars_millis is None
    assert v5.config.timeout_millis == 60_000
    assert v5.config.timeout_per_1k_chars_millis == 3_000

    credential_field = "api_" + "key"
    payload = cast(
        dict[str, object],
        json.loads(cases["refine-disabled-v7"]["raw_json"]),
    )
    payload["enable_refine"] = True
    payload[credential_field] = "fixture-" + "credential"
    raw = json.dumps(
        payload,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    resolved = resolve_legacy_llm_snapshot(
        raw,
        historical_schema=LegacySchemaVersion.CONFIG_V7,
    )
    assert resolved.config.credential_present is True
    dumped = resolved.model_dump_json(by_alias=True)
    assert "fixture-credential" not in dumped
    assert credential_field not in dumped


@pytest.mark.parametrize(
    ("raw", "schema"),
    [
        (None, LegacySchemaVersion.CONFIG_V7),
        (b"not-json", LegacySchemaVersion.CONFIG_V7),
    ],
)
def test_unprovable_legacy_rows_reject_stably(
    raw: bytes | None,
    schema: LegacySchemaVersion,
) -> None:
    with pytest.raises(ContractDecisionError) as captured:
        resolve_legacy_llm_snapshot(raw, historical_schema=schema)
    assert captured.value.error.code is LocalLLMErrorCode.LEGACY_SNAPSHOT_UNRESOLVED


def test_invalid_full_legacy_rows_reject_stably(
    golden: dict[str, object],
) -> None:
    base_case = next(
        cast(dict[str, str], item)
        for item in cast(list[dict[str, object]], golden["legacy_cases"])
        if item["name"] == "refine-disabled-v7"
    )
    base = cast(dict[str, object], json.loads(base_case["raw_json"]))
    mutations = (
        {**base, "provider": "unknown"},
        {**base, "provider": "local", "api_base": ""},
        {**base, "future": True},
    )
    for payload in mutations:
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        with pytest.raises(ContractDecisionError) as captured:
            resolve_legacy_llm_snapshot(
                raw,
                historical_schema=LegacySchemaVersion.CONFIG_V7,
            )
        assert captured.value.error.code is LocalLLMErrorCode.LEGACY_SNAPSHOT_UNRESOLVED


def test_asserted_legacy_version_must_match_raw_shape(
    golden: dict[str, object],
) -> None:
    case = next(
        cast(dict[str, str], item)
        for item in cast(list[dict[str, object]], golden["legacy_cases"])
        if item["name"] == "cloud-v1-defaults"
    )
    with pytest.raises(ContractDecisionError) as captured:
        resolve_legacy_llm_snapshot(
            case["raw_json"].encode(),
            historical_schema=LegacySchemaVersion.CONFIG_V7,
        )
    assert captured.value.error.params == {
        "reason_code": "schema-version-mismatch",
    }


def test_registry_terminal_owner_invariant_is_machine_checked(
    objects: dict[str, dict[str, object]],
) -> None:
    registry_record = objects["registry"]
    payload = deepcopy(cast(dict[str, object], registry_record["payload"]))
    resources = cast(list[dict[str, object]], payload["owned_resources"])
    resources[0]["state"] = "owned"
    with pytest.raises(ValidationError, match="terminal operation"):
        validate_contract_document(
            "registry_snapshot_v1",
            canonical_json_bytes(payload),
        )


def test_service_projection_has_no_degraded_state(
    objects: dict[str, dict[str, object]],
) -> None:
    registry = cast(RegistrySnapshotV1, _validated(objects, "registry"))
    generation = registry.generations[0]
    assert project_service_state(ControlState.STABLE, generation) is ServiceState.READY
    draining = generation.model_copy(
        update={
            "state": GenerationState.DRAINING,
            "task_admission_open": False,
        },
    )
    assert project_service_state(ControlState.STABLE, draining) is ServiceState.STOPPING
    assert project_service_state(ControlState.STABLE, None) is ServiceState.STOPPED
    assert "degraded" not in {item.value for item in ServiceState}


def test_operation_actions_are_derived_from_state_and_phase() -> None:
    operation = OperationRecordV1(
        schema_version=1,
        operation_id="operation-running-0001",
        kind=OperationKind.INSTALL,
        state=OperationState.RUNNING,
        phase=OperationPhase.DOWNLOAD,
        target_identity=None,
        progress=None,
        pause_requested=False,
        cancel_requested=False,
        owner_instance_id="runtime-instance-0001",
        attempt=1,
        heartbeat_unix_ms=1,
        error=None,
        created_unix_ms=1,
        updated_unix_ms=1,
    )
    assert allowed_operation_actions(operation) == (
        OperationAction.CANCEL,
        OperationAction.PAUSE,
    )
    assert (
        allowed_operation_actions(
            operation.model_copy(
                update={
                    "state": OperationState.CLEANUP_REQUIRED,
                    "phase": OperationPhase.CLEANUP,
                },
            ),
        )
        == ()
    )


def test_durable_contracts_do_not_persist_request_secret(
    objects: dict[str, dict[str, object]],
) -> None:
    for name in (
        "persisted_intent_0",
        "persisted_intent_1",
        "persisted_intent_2",
        "persisted_intent_3",
        "resolved_execution",
    ):
        encoded = canonical_json_bytes(objects[name]["payload"])
        assert b"api_key" not in encoded
        assert b"credential" not in encoded or name.startswith("persisted_intent")

    bundle = schema_bundle()
    contracts = cast(dict[str, object], bundle["contracts"])
    persisted_schema = json.dumps(
        contracts["persisted_llm_intent_v1"],
        sort_keys=True,
    )
    assert "api_key" not in persisted_schema


def test_request_only_credential_becomes_nonsecret_source_marker() -> None:
    credential_field = "api_" + "key"
    intent = cast(
        ExternalLocalIntentV1,
        validate_contract_document(
            "llm_intent_v1",
            canonical_json_bytes(
                {
                    "schema_version": 1,
                    "mode": "external_local",
                    "model": "openai/local-fixture",
                    "api_base": "http://127.0.0.1:11434/v1",
                    credential_field: "fixture-" + "credential",
                },
            ),
        ),
    )
    persisted = cast(PersistedExternalLocalIntentV1, persist_llm_intent(intent))
    assert persisted.credential_source is CredentialSource.REQUEST
    encoded = canonical_json_bytes(persisted)
    assert b"fixture-credential" not in encoded
    assert credential_field.encode() not in encoded
