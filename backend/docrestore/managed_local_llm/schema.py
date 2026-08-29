# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""D0 schema bundle 导出与严格 root 验证。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Protocol, cast

from pydantic import TypeAdapter

from docrestore.managed_local_llm.canonical import (
    CanonicalValue,
    MAX_CANONICAL_DEPTH,
    MAX_CANONICAL_NODES,
    MAX_CANONICAL_STRING_CHARS,
    MAX_CONTRACT_JSON_BYTES,
    canonical_json_bytes,
    strict_json_loads,
)
from docrestore.managed_local_llm.contracts import (
    CACHE_SCHEMA_VERSION,
    CALIBRATION_ACTION_ADAPTER,
    CANONICAL_ALGORITHM,
    CONTRACT_SCHEMA_VERSION,
    ERROR_SPECS,
    LEGACY_DEFAULT_TABLES,
    LLM_INTENT_ADAPTER,
    OPERATION_ACTION_ADAPTER,
    OPERATION_CREATE_ADAPTER,
    PERSISTED_LLM_INTENT_ADAPTER,
    RESOLVED_EXECUTION_ADAPTER,
    SELECTION_ADAPTER,
    STATE_TRANSITIONS,
    AllocationCertificationV1,
    AllocationSnapshotV1,
    CanonicalChatRequestV1,
    CatalogResponseV1,
    ContractModel,
    ImportCreateRequestV1,
    InferenceIdentityV1,
    LegacyResolvedSnapshotV1,
    LogicalArtifactIdentityV1,
    LocalLLMErrorCode,
    ManagedCachePayloadV2,
    ManagedLocalLLMCatalogV1,
    ManagementStatusResponseV1,
    OperationFingerprintMaterialV1,
    OperationResponseV1,
    RegistrySnapshotV1,
    ReservationSagaObservationV1,
    RuntimeBuildIdentityV1,
    RuntimeReadinessCapabilitiesV2,
    SemanticCertificationV1,
    SemanticIdentityV1,
    ServiceActionRequestV1,
    StableErrorV1,
)


JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
SCHEMA_BUNDLE_ID = "urn:docrestore:managed-local-llm:schema-bundle:v1"
SCHEMA_BUNDLE_COMMENT = (
    "SPDX-FileCopyrightText: 2026 lyty1997; "
    "SPDX-License-Identifier: LicenseRef-DocRestore-Commercial"
)


class _Adapter(Protocol):
    def json_schema(self, *, mode: str = "validation") -> dict[str, object]: ...

    def validate_json(self, data: bytes, *, strict: bool = True) -> object: ...


@dataclass(frozen=True, slots=True)
class ContractRoot:
    name: str
    adapter: _Adapter


def _model_adapter(model: type[ContractModel]) -> _Adapter:
    return cast(_Adapter, TypeAdapter(model))


CONTRACT_ROOTS: Mapping[str, ContractRoot] = MappingProxyType(
    {
        root.name: root
        for root in (
            ContractRoot(
                "allocation_certification_v1", _model_adapter(AllocationCertificationV1)
            ),
            ContractRoot(
                "allocation_snapshot_v1", _model_adapter(AllocationSnapshotV1)
            ),
            ContractRoot(
                "canonical_chat_request_v1", _model_adapter(CanonicalChatRequestV1)
            ),
            ContractRoot("catalog_response_v1", _model_adapter(CatalogResponseV1)),
            ContractRoot("catalog_v1", _model_adapter(ManagedLocalLLMCatalogV1)),
            ContractRoot(
                "import_create_request_v1", _model_adapter(ImportCreateRequestV1)
            ),
            ContractRoot("inference_identity_v1", _model_adapter(InferenceIdentityV1)),
            ContractRoot(
                "legacy_resolved_snapshot_v1", _model_adapter(LegacyResolvedSnapshotV1)
            ),
            ContractRoot(
                "logical_artifact_identity_v1",
                _model_adapter(LogicalArtifactIdentityV1),
            ),
            ContractRoot("llm_intent_v1", cast(_Adapter, LLM_INTENT_ADAPTER)),
            ContractRoot(
                "managed_cache_payload_v2", _model_adapter(ManagedCachePayloadV2)
            ),
            ContractRoot(
                "management_status_response_v1",
                _model_adapter(ManagementStatusResponseV1),
            ),
            ContractRoot(
                "operation_action_request_v1", cast(_Adapter, OPERATION_ACTION_ADAPTER)
            ),
            ContractRoot(
                "operation_create_request_v1", cast(_Adapter, OPERATION_CREATE_ADAPTER)
            ),
            ContractRoot(
                "operation_fingerprint_material_v1",
                _model_adapter(OperationFingerprintMaterialV1),
            ),
            ContractRoot("operation_response_v1", _model_adapter(OperationResponseV1)),
            ContractRoot(
                "persisted_llm_intent_v1", cast(_Adapter, PERSISTED_LLM_INTENT_ADAPTER)
            ),
            ContractRoot("registry_snapshot_v1", _model_adapter(RegistrySnapshotV1)),
            ContractRoot(
                "reservation_saga_observation_v1",
                _model_adapter(ReservationSagaObservationV1),
            ),
            ContractRoot(
                "resolved_llm_execution_v1", cast(_Adapter, RESOLVED_EXECUTION_ADAPTER)
            ),
            ContractRoot(
                "runtime_build_identity_v1", _model_adapter(RuntimeBuildIdentityV1)
            ),
            ContractRoot(
                "runtime_readiness_capabilities_v2",
                _model_adapter(RuntimeReadinessCapabilitiesV2),
            ),
            ContractRoot("selection_request_v1", cast(_Adapter, SELECTION_ADAPTER)),
            ContractRoot(
                "semantic_certification_v1", _model_adapter(SemanticCertificationV1)
            ),
            ContractRoot("semantic_identity_v1", _model_adapter(SemanticIdentityV1)),
            ContractRoot(
                "service_action_request_v1", _model_adapter(ServiceActionRequestV1)
            ),
            ContractRoot("stable_error_v1", _model_adapter(StableErrorV1)),
            ContractRoot(
                "calibration_action_request_v1",
                cast(_Adapter, CALIBRATION_ACTION_ADAPTER),
            ),
        )
    },
)


DIGEST_DOMAINS: Mapping[str, str] = MappingProxyType(
    {
        "allocation_certification": "managed-local-llm/allocation-certification/v1",
        "allocation_snapshot": "managed-local-llm/allocation-snapshot/v1",
        "blocklist": "managed-local-llm/blocklist/v1",
        "cache_key": "managed-local-llm/cache-key/v2",
        "inference_identity": "managed-local-llm/inference-identity/v1",
        "logical_artifact": "managed-local-llm/logical-artifact/v1",
        "operation_fingerprint": "managed-local-llm/operation-fingerprint/v1",
        "request_body": "managed-local-llm/request-body/v1",
        "resolved_snapshot": "managed-local-llm/resolved-snapshot/v1",
        "runtime_build": "managed-local-llm/runtime-build/v1",
        "semantic_certification": "managed-local-llm/semantic-certification/v1",
        "semantic_identity": "managed-local-llm/semantic-identity/v1",
    },
)

ARRAY_SEMANTICS: Mapping[str, tuple[str, tuple[str, ...]]] = MappingProxyType(
    {
        "AllocationSnapshotV1.cpuset": ("set", ("$value",)),
        "ArtifactRecordV1.allocation_certification_digests": (
            "set",
            ("$value",),
        ),
        "ArtifactSourceV1.redirect_hosts": ("set", ("$value",)),
        "CanonicalChatRequestV1.messages": ("sequence", ()),
        "CatalogEligibilityV1.reasons": ("set", ("$value",)),
        "CatalogModelV1.allocation_certifications": ("set", ("digest",)),
        "CatalogResponseV1.items": ("set", ("model.model_id", "model.revision")),
        "LogicalArtifactIdentityV1.allocation_certification_digests": (
            "set",
            ("$value",),
        ),
        "ManagedLocalLLMCatalogV1.blocked_targets": (
            "set",
            ("kind", "digest", "action"),
        ),
        "ManagedLocalLLMCatalogV1.models": ("set", ("model_id", "revision")),
        "ManagementStatusResponseV1.warnings": ("set", ("$value",)),
        "ModelResourceContractV1.required_cpu_features": ("set", ("$value",)),
        "OperationPolicyV1.enabled_operations": ("set", ("$value",)),
        "OperationResponseV1.actions": ("set", ("$value",)),
        "ManagedResolvedExecutionV1.token_budgets": (
            "set",
            ("operation",),
        ),
        "RuntimeBuildIdentityV1.build_flags": ("set", ("$value",)),
        "RuntimeBuildIdentityV1.required_cpu_features": ("set", ("$value",)),
        "ResourcePreflightV1.supported_cpu_features": ("set", ("$value",)),
        "SamplingConfigV1.sampler_order": ("sequence", ()),
        "SamplingConfigV1.stop": ("sequence", ()),
        "SemanticIdentityV1.token_budgets": ("set", ("operation",)),
        "RegistrySnapshotV1.artifacts": ("set", ("logical_artifact_id",)),
        "RegistrySnapshotV1.blobs": ("set", ("blob_digest",)),
        "RegistrySnapshotV1.calibrations": (
            "set",
            ("calibration_id", "revision"),
        ),
        "RegistrySnapshotV1.generations": (
            "set",
            ("sequence", "generation_id"),
        ),
        "RegistrySnapshotV1.idempotency_requests": (
            "set",
            ("client_scope", "idempotency_key_digest"),
        ),
        "RegistrySnapshotV1.leases": ("set", ("lease_id",)),
        "RegistrySnapshotV1.license_acceptances": (
            "set",
            ("model_id", "license_digest", "catalog_digest"),
        ),
        "RegistrySnapshotV1.operations": ("set", ("operation_id",)),
        "RegistrySnapshotV1.owned_resources": ("set", ("resource_id",)),
        "RegistrySnapshotV1.release_policies": ("set", ("policy_epoch",)),
        "RegistrySnapshotV1.upload_attempts": (
            "set",
            ("import_operation_id", "attempt_revision"),
        ),
    },
)

RESERVATION_SAGA_PREDICATE: tuple[tuple[str, str, str], ...] = (
    ("reserved", "exact_nonterminal_task", "promote"),
    ("reserved", "task_absent", "release"),
    ("active", "exact_nonterminal_task", "retain"),
    ("active", "task_absent", "invariant_error"),
    ("reserved_or_active", "digest_or_task_id_mismatch", "invariant_error"),
    ("reserved_or_active", "terminal_or_unknown_task_state", "invariant_error"),
)

LEGACY_BACKFILL_MATRIX: tuple[tuple[str, str], ...] = (
    ("row_null", "reject:LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED"),
    ("json_invalid_or_shape_unresolved", "reject:LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED"),
    ("provider_unknown", "reject:LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED"),
    (
        "local_with_empty_or_invalid_endpoint",
        "reject:LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED",
    ),
    ("known_shape_and_enable_refine_false", "legacy_refine_disabled"),
    ("known_shape_and_local_with_endpoint", "external_local"),
    ("known_shape_and_cloud", "cloud"),
)

FIXED_POINT_UNITS: Mapping[str, tuple[int, str]] = MappingProxyType(
    {
        "CalibrationMetricsV1.tokens_per_second_millis": (
            1_000,
            "tokens_per_second",
        ),
        "LegacyEffectiveConfigV1.timeout_per_1k_chars_millis": (
            1_000,
            "seconds",
        ),
        "LegacyEffectiveConfigV1.timeout_max_millis": (1_000, "seconds"),
        "LegacyEffectiveConfigV1.timeout_millis": (1_000, "seconds"),
        "LegacyEffectiveConfigV1.truncation_ratio_millionths": (
            1_000_000,
            "ratio",
        ),
        "SamplingConfigV1.min_p_millionths": (1_000_000, "min_p"),
        "SamplingConfigV1.repeat_penalty_millionths": (
            1_000_000,
            "repeat_penalty",
        ),
        "SamplingConfigV1.temperature_millionths": (
            1_000_000,
            "temperature",
        ),
        "SamplingConfigV1.top_p_millionths": (1_000_000, "top_p"),
    },
)

VERSION_POLICY: Mapping[str, CanonicalValue] = MappingProxyType(
    {
        "cache_payload_versions": [2],
        "contract_versions": [1],
        "extra_fields": "reject",
        "migration": "explicit_one_way_only",
        "unknown_version": "fail_closed",
    },
)


def validate_contract_document(name: str, raw: bytes) -> object:
    """先过 strict JSON，再按已知 root literal/extra-forbid 校验。"""
    try:
        root = CONTRACT_ROOTS[name]
    except KeyError as exc:
        raise ValueError(f"未知 managed-local-llm contract root: {name}") from exc
    parsed = strict_json_loads(raw)
    canonical = canonical_json_bytes(parsed)
    return root.adapter.validate_json(canonical, strict=True)


def _legacy_scalar(value: object) -> CanonicalValue:
    if isinstance(value, Decimal):
        return {"kind": "decimal", "value": str(value)}
    if isinstance(value, bool):
        return {"kind": "boolean", "value": value}
    if isinstance(value, int):
        return {"kind": "integer", "value": value}
    if isinstance(value, str):
        return {"kind": "string", "value": value}
    if value is None:
        return {"kind": "null", "value": None}
    raise TypeError(f"未知 legacy default 类型: {type(value).__name__}")


def schema_bundle() -> dict[str, CanonicalValue]:
    """生成可逐字节复现的 schema/policy/default bundle。"""
    contracts: dict[str, CanonicalValue] = {}
    for name, root in CONTRACT_ROOTS.items():
        schema = cast(dict[str, CanonicalValue], root.adapter.json_schema())
        contracts[name] = {
            "$id": f"urn:docrestore:managed-local-llm:contract:{name}",
            "$schema": JSON_SCHEMA_DIALECT,
            **schema,
        }

    error_specs: dict[str, CanonicalValue] = {}
    for code, spec in ERROR_SPECS.items():
        error_specs[code.value] = {
            "action": spec.action.value,
            "allowed_params": cast(
                list[CanonicalValue],
                sorted(spec.allowed_params),
            ),
            "http_status": spec.http_status,
            "retryable": spec.retryable,
        }

    legacy_tables: dict[str, CanonicalValue] = {}
    for version, table in LEGACY_DEFAULT_TABLES.items():
        legacy_tables[version.value] = {
            field: _legacy_scalar(value)
            for field, value in sorted(table.defaults.items())
        }

    transitions: dict[str, CanonicalValue] = {
        layer.value: {
            before: list(after) for before, after in sorted(layer_transitions.items())
        }
        for layer, layer_transitions in STATE_TRANSITIONS.items()
    }
    if set(ERROR_SPECS) != set(LocalLLMErrorCode):
        raise RuntimeError("稳定错误 enum 与 error registry 不完整")
    return {
        "$comment": SCHEMA_BUNDLE_COMMENT,
        "$id": SCHEMA_BUNDLE_ID,
        "bundle_schema_version": 1,
        "cache_schema_version": CACHE_SCHEMA_VERSION,
        "canonical_algorithm": CANONICAL_ALGORITHM,
        "contract_schema_version": CONTRACT_SCHEMA_VERSION,
        "contracts": contracts,
        "array_semantics": {
            path: {"kind": kind, "sort_by": list(sort_by)}
            for path, (kind, sort_by) in ARRAY_SEMANTICS.items()
        },
        "digest_domains": dict(DIGEST_DOMAINS),
        "error_specs": error_specs,
        "fixed_point_units": {
            path: {"denominator": denominator, "semantic_field": semantic_field}
            for path, (denominator, semantic_field) in FIXED_POINT_UNITS.items()
        },
        "legacy_backfill_matrix": [
            {"condition": condition, "outcome": outcome}
            for condition, outcome in LEGACY_BACKFILL_MATRIX
        ],
        "legacy_default_tables": legacy_tables,
        "parser_limits": {
            "max_depth": MAX_CANONICAL_DEPTH,
            "max_json_bytes": MAX_CONTRACT_JSON_BYTES,
            "max_nodes": MAX_CANONICAL_NODES,
            "max_string_characters": MAX_CANONICAL_STRING_CHARS,
        },
        "reservation_saga_predicate": [
            {
                "lease_state": lease_state,
                "main_task_observation": task_observation,
                "outcome": outcome,
            }
            for lease_state, task_observation, outcome in (RESERVATION_SAGA_PREDICATE)
        ],
        "state_transitions": transitions,
        "version_policy": dict(VERSION_POLICY),
    }


def schema_bundle_bytes() -> bytes:
    """供 exporter/check 使用的稳定、便于 review 的 pretty JSON。"""
    import json

    return (
        json.dumps(
            schema_bundle(),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")


__all__ = [
    "ARRAY_SEMANTICS",
    "CONTRACT_ROOTS",
    "DIGEST_DOMAINS",
    "FIXED_POINT_UNITS",
    "LEGACY_BACKFILL_MATRIX",
    "RESERVATION_SAGA_PREDICATE",
    "VERSION_POLICY",
    "SCHEMA_BUNDLE_ID",
    "schema_bundle",
    "schema_bundle_bytes",
    "validate_contract_document",
]
