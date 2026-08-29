#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""生成或核对 #78 的 schema bundle 与合成 golden/负向 fixture。"""

from __future__ import annotations

import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import cast

from docrestore.managed_local_llm.canonical import (
    CanonicalValue,
    canonical_digest,
    canonical_json_bytes,
    exact_bytes_sha256,
)
from docrestore.managed_local_llm.contracts import (
    AllocationCertificationMaterialV1,
    AllocationCertificationV1,
    AllocationProfileV1,
    AllocationSnapshotV1,
    ArtifactRecordV1,
    ArtifactSourceV1,
    BlobRecordV1,
    CalibrationMetricsV1,
    CalibrationRecordV1,
    CalibrationState,
    CanonicalChatRequestV1,
    CatalogEligibilityV1,
    CatalogItemResponseV1,
    CatalogItemStatus,
    CatalogModelV1,
    CatalogResponseV1,
    ChatMessageV1,
    ControlRecordV1,
    ControlState,
    CredentialSource,
    CurrentModelSummaryV1,
    DesiredServiceState,
    ExternalLocalIntentV1,
    GenerationRecordV1,
    GenerationState,
    IdempotencyRecordV1,
    ImportCreateRequestV1,
    InferenceIdentityV1,
    InstallOperationRequestV1,
    LeaseMode,
    LeaseOwnerKind,
    LeaseRecordV1,
    LeaseResourceKind,
    LeaseState,
    LegacySchemaVersion,
    LEGACY_DEFAULT_TABLES,
    LicenseAcceptanceRecordV1,
    LicenseContractV1,
    LocalLLMReadinessCapabilityV1,
    LocalLLMReadinessCode,
    LogicalArtifactIdentityV1,
    MainTaskBindingV1,
    MainTaskState,
    ManagedCachePayloadV2,
    ManagedLocalIntentV1,
    ManagedLocalLLMCatalogV1,
    ManagedResolvedExecutionV1,
    ManagementStatusResponseV1,
    ModelResourceContractV1,
    MutationTarget,
    NoRefineIntentV1,
    OperationFingerprintMaterialV1,
    OperationKind,
    OperationName,
    OperationPhase,
    OperationPolicyV1,
    OperationRecordV1,
    OperationResponseV1,
    OperationState,
    OwnedResourceRecordV1,
    OwnedResourceState,
    OwnerKind,
    PersistedCloudIntentV1,
    PersistedExternalLocalIntentV1,
    PersistedManagedLocalIntentV1,
    PersistedNoRefineIntentV1,
    PublishedEntityState,
    QualityContractRefV1,
    RegistrySnapshotV1,
    ReleasePolicyRecordV1,
    ReservationSagaObservationV1,
    ResolvedOperationContextV1,
    ResourceKind,
    ResourcePreflightV1,
    RuntimeBuildIdentityV1,
    RuntimeReadinessCapabilitiesV2,
    SamplingConfigV1,
    SemanticCertificationMaterialV1,
    SemanticCertificationV1,
    SemanticIdentityV1,
    ServiceActionName,
    ServiceActionRequestV1,
    ServiceState,
    ServiceSummaryV1,
    SwitchSelectionRequestV1,
    TaskLeaseReservationV1,
    TokenBudgetV1,
    TransitionLayer,
    digest_allocation_certification,
    digest_blocklist,
    digest_cache_key,
    digest_chat_request,
    digest_inference_identity,
    digest_logical_artifact,
    digest_operation_fingerprint,
    digest_resolved_execution,
    digest_runtime_build,
    digest_semantic_certification,
    digest_semantic_identity,
)
from docrestore.managed_local_llm.schema import schema_bundle_bytes


ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = (
    ROOT
    / "backend/docrestore/managed_local_llm/schema/managed-local-llm-v1.schema.json"
)
FIXTURE_ROOT = ROOT / "tests/managed_local_llm/fixtures/v1"
GOLDEN_PATH = FIXTURE_ROOT / "contract-golden-v1.json"
NEGATIVE_PATH = FIXTURE_ROOT / "contract-negative-v1.json"
CORRUPT_PATH = FIXTURE_ROOT / "corrupt-truncated.json.invalid"
DUPLICATE_PATH = FIXTURE_ROOT / "duplicate-member.json.invalid"
BOM_PATH = FIXTURE_ROOT / "bom.json.invalid"

SPDX_COMMENT = (
    "SPDX-FileCopyrightText: 2026 lyty1997; "
    "SPDX-License-Identifier: LicenseRef-DocRestore-Commercial"
)


def _dump(value: object) -> CanonicalValue:
    if hasattr(value, "model_dump"):
        dumped = value.model_dump(mode="json", by_alias=True)
        return cast(CanonicalValue, dumped)
    return cast(CanonicalValue, value)


def _pretty(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _sha(character: str) -> str:
    return character * 64


def _legacy_raw(
    version: LegacySchemaVersion,
    overrides: dict[str, object],
) -> str:
    payload: dict[str, object] = {
        key: (float(value) if isinstance(value, Decimal) else value)
        for key, value in LEGACY_DEFAULT_TABLES[version].defaults.items()
        if key != "api_key"
    }
    payload.update(overrides)
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _build_golden() -> dict[str, object]:  # noqa: C901
    sampling = SamplingConfigV1(
        schema_version=1,
        temperature_millionths=100_000,
        top_p_millionths=900_000,
        top_k=40,
        min_p_millionths=50_000,
        seed=7,
        repeat_penalty_millionths=1_100_000,
        repeat_last_n=64,
        sampler_order=("top_k", "top_p", "min_p", "temperature"),
        stop=("</s>",),
    )
    operation_names: tuple[OperationName, ...] = (
        OperationName.CODE_AUDIT,
        OperationName.CODE_REFINE,
        OperationName.CODE_REPAIR,
        OperationName.CODE_REWRITE,
        OperationName.FINAL,
        OperationName.GAP,
        OperationName.SEGMENT,
        OperationName.SLIDE,
    )
    token_budgets = tuple(
        TokenBudgetV1(
            schema_version=1,
            operation=operation,
            max_prompt_tokens=3000,
            max_output_tokens=512,
            protocol_guard_tokens=128,
            certified_context_tokens_per_slot=4096,
        )
        for operation in operation_names
    )
    runtime_build = RuntimeBuildIdentityV1(
        schema_version=1,
        upstream_revision="fixture-revision",
        release="fixture-release",
        binary_digest=_sha("1"),
        target_triple="x86_64-linux-gnu",
        build_flags=("GGML_NATIVE=OFF", "GGML_OPENMP=ON"),
        required_cpu_features=("avx2", "fma"),
        elf_interpreter_digest=_sha("2"),
        dependency_closure_digest=_sha("3"),
        sandbox_helper_digest=_sha("4"),
        sandbox_profile_digest=_sha("5"),
        runtime_protocol="managed-local-llm-openai-v1",
        transport_contract_digest=_sha("6"),
    )
    runtime_build_digest = digest_runtime_build(runtime_build)
    semantic_identity = SemanticIdentityV1(
        schema_version=1,
        model_id="fixture-model",
        revision="fixture-r1",
        blob_digest=_sha("7"),
        runtime_build_digest=runtime_build_digest,
        openai_contract_digest=_sha("8"),
        chat_template_digest=_sha("9"),
        tokenizer_digest=_sha("a"),
        special_token_digest=_sha("b"),
        semantic_profile="refine-balanced-v1",
        sampling=sampling,
        token_budgets=token_budgets,
        certified_operation_set_digest=_sha("c"),
        quality_contract_digest=_sha("d"),
    )
    semantic_material = SemanticCertificationMaterialV1(
        schema_version=1,
        semantic_identity=semantic_identity,
        corpus_digest=_sha("e"),
        report_digest=_sha("f"),
    )
    semantic_certification_digest = digest_semantic_certification(
        semantic_material,
    )
    semantic_certification = SemanticCertificationV1(
        schema_version=1,
        material=semantic_material,
        digest=semantic_certification_digest,
    )
    allocation_profile = AllocationProfileV1(
        schema_version=1,
        candidate_id="cpu-anchor-v1",
        family="cpu-balanced",
        priority=0,
        threads=8,
        batch_threads=8,
        batch=512,
        ubatch=128,
        slots=1,
        cpuset_policy="physical-first-v1",
        memory_budget_bytes=8 * 1024**3,
    )
    allocation_material = AllocationCertificationMaterialV1(
        schema_version=1,
        semantic_certification_digest=semantic_certification_digest,
        cpu_class="x86-avx2-8c",
        profile=allocation_profile,
        resource_gate_digest=_sha("1"),
        performance_gate_digest=_sha("2"),
        suite_digest=_sha("3"),
        report_digest=_sha("4"),
    )
    allocation_digest = digest_allocation_certification(allocation_material)
    allocation_certification = AllocationCertificationV1(
        schema_version=1,
        material=allocation_material,
        digest=allocation_digest,
    )
    quality_contract = QualityContractRefV1(
        schema_version=1,
        contract_id="refine-quality-v1",
        digest=_sha("d"),
    )
    catalog_model = CatalogModelV1(
        schema_version=1,
        model_id="fixture-model",
        revision="fixture-r1",
        blob_digest=_sha("7"),
        blob_size=4 * 1024**3,
        quantization="Q4_K_M",
        source=ArtifactSourceV1(
            schema_version=1,
            url="https://models.example.invalid/fixture-r1.gguf",
            redirect_hosts=("cdn.example.invalid",),
        ),
        license=LicenseContractV1(
            schema_version=1,
            license_id="fixture-license",
            text_digest=_sha("5"),
            audit_version="audit-v1",
            commercial_use=True,
            redistribution=False,
        ),
        resources=ModelResourceContractV1(
            schema_version=1,
            required_cpu_features=("avx2", "fma"),
            minimum_ram_bytes=8 * 1024**3,
            recommended_ram_bytes=16 * 1024**3,
            minimum_disk_bytes=5 * 1024**3,
        ),
        semantic_profile="refine-balanced-v1",
        semantic_certification=semantic_certification,
        allocation_certifications=(allocation_certification,),
    )
    catalog = ManagedLocalLLMCatalogV1(
        schema_version=1,
        release_id="docrestore-fixture-release",
        runtime_protocol="managed-local-llm-openai-v1",
        quality_contract=quality_contract,
        models=(catalog_model,),
        blocked_targets=(),
    )
    catalog_digest = exact_bytes_sha256(canonical_json_bytes(catalog))
    logical_identity = LogicalArtifactIdentityV1(
        schema_version=1,
        model_id="fixture-model",
        revision="fixture-r1",
        blob_digest=_sha("7"),
        catalog_digest=catalog_digest,
        quality_contract_digest=_sha("d"),
        license_digest=_sha("5"),
        semantic_certification_digest=semantic_certification_digest,
        allocation_certification_digests=(allocation_digest,),
    )
    logical_artifact_id = digest_logical_artifact(logical_identity)
    allocation_snapshot = AllocationSnapshotV1(
        schema_version=1,
        threads=8,
        batch_threads=8,
        batch=512,
        ubatch=128,
        slots=1,
        cpuset=(0, 1, 2, 3, 4, 5, 6, 7),
        memory_budget_bytes=8 * 1024**3,
    )
    allocation_snapshot_digest = canonical_digest(
        "managed-local-llm/allocation-snapshot/v1",
        allocation_snapshot,
    )
    inference_identity = InferenceIdentityV1(
        schema_version=1,
        model_id="fixture-model",
        revision="fixture-r1",
        blob_digest=_sha("7"),
        catalog_digest=catalog_digest,
        quality_contract_digest=_sha("d"),
        runtime_build_digest=runtime_build_digest,
        openai_contract_digest=_sha("8"),
        chat_template_digest=_sha("9"),
        stop_token_digest=_sha("b"),
        sampling=sampling,
        semantic_profile="refine-balanced-v1",
        semantic_certification_digest=semantic_certification_digest,
        confirmed_allocation_profile_digest=allocation_snapshot_digest,
        slots=1,
        certified_operation_set_digest=_sha("c"),
    )
    inference_fingerprint = digest_inference_identity(inference_identity)
    operation_material = OperationFingerprintMaterialV1(
        schema_version=1,
        inference_identity_fingerprint=inference_fingerprint,
        operation=OperationName.SEGMENT,
        prompt_template_digest=_sha("6"),
        max_input_tokens=3000,
        max_output_tokens=512,
        context=ResolvedOperationContextV1(
            schema_version=1,
            chunk_protocol="markdown-segment-v1",
            retry_hint_schema="retry-hint-v1",
            slide_mode="not-applicable",
            structured_output_contract_digest=_sha("a"),
        ),
    )
    operation_fingerprint = digest_operation_fingerprint(operation_material)
    chat_request = CanonicalChatRequestV1(
        schema_version=1,
        model="docrestore-fixture",
        messages=(
            ChatMessageV1(
                schema_version=1,
                role="system",
                content="保持格式与事实。",
            ),
            ChatMessageV1(
                schema_version=1,
                role="user",
                content="示例输入。",
            ),
        ),
        sampling=sampling,
        max_tokens=512,
        response_format="text",
        stream=False,
        n=1,
    )
    request_digest = digest_chat_request(chat_request)
    result_text = "整理后的示例。"
    structured_result_json = '{"status":"ok"}'
    cache_key = digest_cache_key(
        inference_identity_fingerprint=inference_fingerprint,
        operation_fingerprint=operation_fingerprint,
        canonical_request_body_digest=request_digest,
    )
    cache_payload = ManagedCachePayloadV2(
        schema_version=2,
        cache_key=cache_key,
        inference_identity_fingerprint=inference_fingerprint,
        operation_fingerprint=operation_fingerprint,
        canonical_request_body_digest=request_digest,
        input_digest=_sha("e"),
        output_digest=exact_bytes_sha256(result_text.encode("utf-8")),
        operation=OperationName.SEGMENT,
        result_text=result_text,
        structured_result_json=structured_result_json,
        structured_result_digest=exact_bytes_sha256(
            structured_result_json.encode("utf-8"),
        ),
        truncated=False,
        protection_validated=True,
    )
    resolved = ManagedResolvedExecutionV1(
        schema_version=1,
        mode="managed_local",
        requested_model_id="fixture-model",
        inference_identity=inference_identity,
        inference_identity_fingerprint=inference_fingerprint,
        selection_revision=12,
        operation_policy=OperationPolicyV1(
            schema_version=1,
            enabled_operations=operation_names,
        ),
        token_budgets=token_budgets,
        strict_local=True,
        allow_no_refine=True,
        created_unix_ms=1_700_000_000_000,
    )

    operation = OperationRecordV1(
        schema_version=1,
        operation_id="operation-install-0001",
        kind=OperationKind.INSTALL,
        state=OperationState.SUCCEEDED,
        phase=OperationPhase.COMPLETE,
        target_identity=logical_artifact_id,
        progress=None,
        pause_requested=False,
        cancel_requested=False,
        owner_instance_id=None,
        attempt=1,
        heartbeat_unix_ms=None,
        error=None,
        created_unix_ms=1_700_000_000_000,
        updated_unix_ms=1_700_000_001_000,
    )
    calibration = CalibrationRecordV1(
        schema_version=1,
        calibration_id="calibration-0001",
        revision=3,
        hardware_digest=_sha("b"),
        artifact_id=logical_artifact_id,
        runtime_build_digest=runtime_build_digest,
        semantic_certification_digest=semantic_certification_digest,
        suite_digest=_sha("3"),
        selector_version="selector-v1",
        selector_digest=_sha("c"),
        allocation_certification_digest=allocation_digest,
        candidate_id="cpu-anchor-v1",
        allocation=allocation_snapshot,
        allocation_digest=allocation_snapshot_digest,
        state=CalibrationState.CONFIRMED,
        metrics=CalibrationMetricsV1(
            schema_version=1,
            startup_millis=1200,
            p95_request_millis=800,
            peak_rss_bytes=7 * 1024**3,
            tokens_per_second_millis=12_500,
            error_count=0,
            sample_count=5,
        ),
        confirmed_unix_ms=1_700_000_002_000,
        created_unix_ms=1_700_000_001_500,
    )
    generation = GenerationRecordV1(
        schema_version=1,
        generation_id="generation-0001",
        sequence=1,
        owner_instance_id="runtime-instance-0001",
        artifact_id=logical_artifact_id,
        calibration_id="calibration-0001",
        inference_identity_fingerprint=inference_fingerprint,
        slots=1,
        state=GenerationState.READY,
        task_admission_open=True,
        request_acceptance_open=True,
        ownership_unresolved=False,
        created_unix_ms=1_700_000_003_000,
        updated_unix_ms=1_700_000_004_000,
        error=None,
    )
    blocklist_digest = digest_blocklist(())
    release_policy = ReleasePolicyRecordV1(
        schema_version=1,
        policy_epoch=4,
        verified_release_id="docrestore-fixture-release",
        catalog_digest=catalog_digest,
        blocklist_digest=blocklist_digest,
        manifest_digest=_sha("f"),
        applied_unix_ms=1_700_000_000_000,
    )
    control = ControlRecordV1(
        schema_version=1,
        singleton_id="managed-local-llm",
        control_epoch=9,
        verified_release_id="docrestore-fixture-release",
        catalog_digest=catalog_digest,
        blocklist_digest=blocklist_digest,
        policy_epoch=4,
        state=ControlState.STABLE,
        committed_artifact_id=logical_artifact_id,
        committed_calibration_id="calibration-0001",
        inference_identity_fingerprint=inference_fingerprint,
        active_generation_id="generation-0001",
        transition_operation_id=None,
        selection_revision=12,
        desired_service_state=DesiredServiceState.RUNNING,
        last_error=None,
    )
    registry = RegistrySnapshotV1(
        schema_version=1,
        control=control,
        blobs=(
            BlobRecordV1(
                schema_version=1,
                blob_digest=_sha("7"),
                size_bytes=4 * 1024**3,
                content_relative_id="sha256-77",
                state=PublishedEntityState.READY,
                verified_unix_ms=1_700_000_001_000,
            ),
        ),
        artifacts=(
            ArtifactRecordV1(
                schema_version=1,
                logical_artifact_id=logical_artifact_id,
                model_id="fixture-model",
                revision="fixture-r1",
                catalog_digest=catalog_digest,
                quality_contract_digest=_sha("d"),
                license_digest=_sha("5"),
                semantic_certification_digest=semantic_certification_digest,
                allocation_certification_digests=(allocation_digest,),
                blob_digest=_sha("7"),
                state=PublishedEntityState.READY,
                verified_unix_ms=1_700_000_001_000,
            ),
        ),
        operations=(operation,),
        idempotency_requests=(
            IdempotencyRecordV1(
                schema_version=1,
                client_scope="browser-session-1",
                idempotency_key_digest=_sha("8"),
                http_method="POST",
                target=MutationTarget.OPERATIONS,
                action="install",
                canonical_request_digest=_sha("9"),
                parent_operation_id=None,
                result_operation_id="operation-install-0001",
                response_digest=_sha("a"),
                created_unix_ms=1_700_000_000_000,
            ),
        ),
        upload_attempts=(),
        owned_resources=(
            OwnedResourceRecordV1(
                schema_version=1,
                resource_id="resource-cache-0001",
                kind=ResourceKind.CACHE_SCRATCH,
                owner_kind=OwnerKind.OPERATION,
                owner_id="operation-install-0001",
                state=OwnedResourceState.RELEASED,
                acquired_unix_ms=1_700_000_000_000,
                updated_unix_ms=1_700_000_001_000,
            ),
        ),
        leases=(
            LeaseRecordV1(
                schema_version=1,
                lease_id="lease-task-0001",
                resource_kind=LeaseResourceKind.GENERATION,
                resource_id="generation-0001",
                mode=LeaseMode.SHARED,
                owner_kind=LeaseOwnerKind.TASK,
                owner_id="task-fixture-0001",
                state=LeaseState.ACTIVE,
                resolved_snapshot_digest=digest_resolved_execution(resolved),
                generation_id="generation-0001",
                selection_revision=12,
                policy_epoch=4,
                created_unix_ms=1_700_000_005_000,
                updated_unix_ms=1_700_000_005_000,
            ),
        ),
        generations=(generation,),
        calibrations=(calibration,),
        license_acceptances=(
            LicenseAcceptanceRecordV1(
                schema_version=1,
                model_id="fixture-model",
                license_digest=_sha("5"),
                catalog_digest=catalog_digest,
                accepted_unix_ms=1_700_000_000_500,
                ui_text_version="license-ui-v1",
            ),
        ),
        release_policies=(release_policy,),
    )

    intents = (
        ManagedLocalIntentV1(
            schema_version=1,
            mode="managed_local",
            model_id="fixture-model",
        ),
        ExternalLocalIntentV1(
            schema_version=1,
            mode="external_local",
            model="openai/local-fixture",
            api_base="http://127.0.0.1:11434/v1",
            api_key=None,
        ),
        NoRefineIntentV1(schema_version=1, mode="no_refine"),
    )
    persisted_intents = (
        PersistedManagedLocalIntentV1(
            schema_version=1,
            mode="managed_local",
            model_id="fixture-model",
        ),
        PersistedExternalLocalIntentV1(
            schema_version=1,
            mode="external_local",
            model="openai/local-fixture",
            api_base="http://127.0.0.1:11434/v1",
            credential_source=CredentialSource.ENVIRONMENT,
        ),
        PersistedCloudIntentV1(
            schema_version=1,
            mode="cloud",
            model="openai/cloud-fixture",
            api_base="https://api.example.invalid/v1",
            credential_source=CredentialSource.ENVIRONMENT,
        ),
        PersistedNoRefineIntentV1(schema_version=1, mode="no_refine"),
    )
    operation_request = InstallOperationRequestV1(
        schema_version=1,
        kind="install",
        catalog_digest=catalog_digest,
        model_id="fixture-model",
        revision="fixture-r1",
        license_digest=_sha("5"),
    )
    import_request = ImportCreateRequestV1(
        schema_version=1,
        catalog_digest=catalog_digest,
        model_id="fixture-model",
        revision="fixture-r1",
        license_digest=_sha("5"),
        content_length=4 * 1024**3,
    )
    selection_request = SwitchSelectionRequestV1(
        schema_version=1,
        kind="switch",
        artifact_id=logical_artifact_id,
        calibration_id="calibration-0001",
        expected_selection_revision=12,
    )
    service_request = ServiceActionRequestV1(
        schema_version=1,
        action=ServiceActionName.RESTART,
        expected_selection_revision=12,
    )
    operation_response = OperationResponseV1(
        schema_version=1,
        operation_id="operation-install-0001",
        kind=OperationKind.INSTALL,
        state=OperationState.SUCCEEDED,
        phase=OperationPhase.COMPLETE,
        progress=None,
        error=None,
        retryable=False,
        actions=(),
        result_ref=None,
    )
    catalog_response = CatalogResponseV1(
        schema_version=1,
        catalog_digest=catalog_digest,
        release_id="docrestore-fixture-release",
        quality_contract=quality_contract,
        items=(
            CatalogItemResponseV1(
                schema_version=1,
                model=catalog_model,
                eligibility=CatalogEligibilityV1(
                    schema_version=1,
                    eligible=True,
                    reasons=(),
                ),
                status=CatalogItemStatus.READY,
                update_available=False,
            ),
        ),
    )
    status_response = ManagementStatusResponseV1(
        schema_version=1,
        control_state=ControlState.STABLE,
        selection_revision=12,
        service=ServiceSummaryV1(
            schema_version=1,
            state=ServiceState.READY,
            generation_id="generation-0001",
            task_admission_open=True,
            request_acceptance_open=True,
        ),
        current_model=CurrentModelSummaryV1(
            schema_version=1,
            model_id="fixture-model",
            revision="fixture-r1",
            quality_contract="refine-quality-v1",
            logical_artifact_id=logical_artifact_id,
            blob_digest=_sha("7"),
            blob_digest_prefix="777777777777",
            profile_label="cpu-balanced",
        ),
        resources=ResourcePreflightV1(
            schema_version=1,
            available_ram_bytes=16 * 1024**3,
            available_models_bytes=100 * 1024**3,
            available_cache_bytes=50 * 1024**3,
            supported_cpu_features=("avx2", "fma"),
        ),
        last_error=None,
        warnings=(),
    )
    readiness = RuntimeReadinessCapabilitiesV2(
        schema_version=2,
        local_llm=LocalLLMReadinessCapabilityV1(
            schema_version=1,
            available=True,
            state=ServiceState.READY,
            code=LocalLLMReadinessCode.READY,
            model_id="fixture-model",
            revision="fixture-r1",
            quality_contract="refine-quality-v1",
            profile="cpu-balanced",
        ),
    )

    objects: dict[str, dict[str, object]] = {}

    def add(name: str, contract: str, value: object) -> None:
        objects[name] = {"contract": contract, "payload": _dump(value)}

    add("runtime_build", "runtime_build_identity_v1", runtime_build)
    add("semantic_identity", "semantic_identity_v1", semantic_identity)
    add("semantic_certification", "semantic_certification_v1", semantic_certification)
    add(
        "allocation_certification",
        "allocation_certification_v1",
        allocation_certification,
    )
    add("allocation_snapshot", "allocation_snapshot_v1", allocation_snapshot)
    add("inference_identity", "inference_identity_v1", inference_identity)
    add(
        "operation_fingerprint", "operation_fingerprint_material_v1", operation_material
    )
    add("chat_request", "canonical_chat_request_v1", chat_request)
    add("cache_payload", "managed_cache_payload_v2", cache_payload)
    add("catalog", "catalog_v1", catalog)
    add("logical_artifact", "logical_artifact_identity_v1", logical_identity)
    add("registry", "registry_snapshot_v1", registry)
    add("resolved_execution", "resolved_llm_execution_v1", resolved)
    for index, intent in enumerate(intents):
        add(f"intent_{index}", "llm_intent_v1", intent)
    for index, intent in enumerate(persisted_intents):
        add(f"persisted_intent_{index}", "persisted_llm_intent_v1", intent)
    add("operation_create", "operation_create_request_v1", operation_request)
    add("import_create", "import_create_request_v1", import_request)
    add("selection", "selection_request_v1", selection_request)
    add("service_action", "service_action_request_v1", service_request)
    add("operation_response", "operation_response_v1", operation_response)
    add("catalog_response", "catalog_response_v1", catalog_response)
    add("management_status", "management_status_response_v1", status_response)
    add("readiness", "runtime_readiness_capabilities_v2", readiness)

    reservation = TaskLeaseReservationV1(
        schema_version=1,
        lease_id="lease-task-0001",
        state="reserved",
        task_id="task-fixture-0001",
        resolved_snapshot_digest=digest_resolved_execution(resolved),
        generation_id="generation-0001",
        selection_revision=12,
        policy_epoch=4,
    )
    exact_task = MainTaskBindingV1(
        schema_version=1,
        task_id="task-fixture-0001",
        resolved_snapshot_digest=digest_resolved_execution(resolved),
        state=MainTaskState.PENDING,
    )
    saga_promote = ReservationSagaObservationV1(
        schema_version=1,
        reservation=reservation,
        task=exact_task,
    )
    add("saga_promote", "reservation_saga_observation_v1", saga_promote)

    schema_raw = schema_bundle_bytes()
    return {
        "$comment": SPDX_COMMENT,
        "fixture_schema_version": 1,
        "schema_bundle_sha256": hashlib.sha256(schema_raw).hexdigest(),
        "canonical_vector": {
            "payload": {"z": "末", "a": [1, True, None, "é"]},
            "expected_utf8_hex": canonical_json_bytes(
                {"z": "末", "a": [1, True, None, "é"]},
            ).hex(),
        },
        "objects": objects,
        "digests": {
            "allocation_certification": allocation_digest,
            "allocation_snapshot": allocation_snapshot_digest,
            "cache_key": cache_key,
            "catalog_exact_bytes": catalog_digest,
            "chat_request": request_digest,
            "inference_identity": inference_fingerprint,
            "logical_artifact": logical_artifact_id,
            "operation_fingerprint": operation_fingerprint,
            "resolved_execution": digest_resolved_execution(resolved),
            "runtime_build": runtime_build_digest,
            "semantic_certification": semantic_certification_digest,
            "semantic_identity": digest_semantic_identity(semantic_identity),
        },
        "legacy_cases": [
            {
                "name": "external-local-v7",
                "historical_schema": LegacySchemaVersion.CONFIG_V7.value,
                "raw_json": _legacy_raw(
                    LegacySchemaVersion.CONFIG_V7,
                    {
                        "provider": "local",
                        "model": "openai/local-fixture",
                        "api_base": "http://127.0.0.1:11434/v1",
                    },
                ),
                "expected_mode": "external_local",
            },
            {
                "name": "cloud-v1-defaults",
                "historical_schema": LegacySchemaVersion.CONFIG_V1.value,
                "raw_json": _legacy_raw(
                    LegacySchemaVersion.CONFIG_V1,
                    {"provider": "cloud", "model": "openai/cloud-fixture"},
                ),
                "expected_mode": "cloud",
            },
            {
                "name": "cloud-v5-dynamic-timeout",
                "historical_schema": LegacySchemaVersion.CONFIG_V5.value,
                "raw_json": _legacy_raw(
                    LegacySchemaVersion.CONFIG_V5,
                    {"provider": "cloud", "model": "openai/cloud-fixture"},
                ),
                "expected_mode": "cloud",
            },
            {
                "name": "refine-disabled-v7",
                "historical_schema": LegacySchemaVersion.CONFIG_V7.value,
                "raw_json": _legacy_raw(
                    LegacySchemaVersion.CONFIG_V7,
                    {
                        "provider": "cloud",
                        "model": "openai/cloud-fixture",
                        "enable_refine": False,
                    },
                ),
                "expected_mode": "legacy_refine_disabled",
            },
        ],
        "saga_cases": [
            {
                "name": "reserved-exact",
                "observation": _dump(saga_promote),
                "expected": "promote",
            },
            {
                "name": "reserved-absent",
                "observation": _dump(
                    ReservationSagaObservationV1(
                        schema_version=1,
                        reservation=reservation,
                        task=None,
                    ),
                ),
                "expected": "release",
            },
            {
                "name": "active-exact",
                "observation": _dump(
                    ReservationSagaObservationV1(
                        schema_version=1,
                        reservation=reservation.model_copy(update={"state": "active"}),
                        task=exact_task,
                    ),
                ),
                "expected": "retain",
            },
            {
                "name": "digest-mismatch",
                "observation": _dump(
                    ReservationSagaObservationV1(
                        schema_version=1,
                        reservation=reservation,
                        task=exact_task.model_copy(
                            update={"resolved_snapshot_digest": _sha("0")},
                        ),
                    ),
                ),
                "expected": "invariant_error",
            },
        ],
        "idempotency_case": {
            "record": _dump(registry.idempotency_requests[0]),
            "same_digest": _sha("9"),
            "different_digest": _sha("0"),
        },
        "revision_case": {"expected": 11, "current": 12},
        "illegal_transition_case": {
            "layer": TransitionLayer.OPERATION.value,
            "before": "succeeded",
            "after": "running",
        },
    }


def _build_negative() -> dict[str, object]:
    digest = _sha("1")
    return {
        "$comment": SPDX_COMMENT,
        "fixture_schema_version": 1,
        "decision_cases": {
            "idempotency_key_reuse": {
                "existing_request_digest": _sha("1"),
                "reused_request_digest": _sha("2"),
                "expected_code": "LOCAL_LLM_IDEMPOTENCY_MISMATCH",
            },
            "illegal_state_transition": {
                "layer": "operation",
                "before": "succeeded",
                "after": "running",
                "expected_code": "LOCAL_LLM_STATE_INVARIANT",
            },
            "revision_mismatch": {
                "expected_revision": 11,
                "current_revision": 12,
                "expected_code": "LOCAL_LLM_SELECTION_REVISION_MISMATCH",
            },
            "reservation_digest_mismatch": {
                "lease_digest": _sha("1"),
                "task_digest": _sha("2"),
                "expected_outcome": "invariant_error",
            },
        },
        "cases": [
            {
                "name": "unknown-field",
                "contract": "llm_intent_v1",
                "payload": {
                    "schema_version": 1,
                    "mode": "managed_local",
                    "model_id": "fixture-model",
                    "future": True,
                },
            },
            {
                "name": "unknown-version",
                "contract": "llm_intent_v1",
                "payload": {"schema_version": 2, "mode": "no_refine"},
            },
            {
                "name": "managed-path-injection",
                "contract": "llm_intent_v1",
                "payload": {
                    "schema_version": 1,
                    "mode": "managed_local",
                    "model_path": "../fixture.gguf",
                },
            },
            {
                "name": "managed-endpoint-injection",
                "contract": "llm_intent_v1",
                "payload": {
                    "schema_version": 1,
                    "mode": "managed_local",
                    "api_base": "http://127.0.0.1:11434/v1",
                },
            },
            {
                "name": "no-refine-credential-injection",
                "contract": "llm_intent_v1",
                "payload": {
                    "schema_version": 1,
                    "mode": "no_refine",
                    "api_key": None,
                },
            },
            {
                "name": "endpoint-userinfo-injection",
                "contract": "llm_intent_v1",
                "payload": {
                    "schema_version": 1,
                    "mode": "external_local",
                    "model": "openai/local-fixture",
                    "api_base": "http://user@127.0.0.1:11434/v1",
                },
            },
            {
                "name": "endpoint-dot-segment-injection",
                "contract": "llm_intent_v1",
                "payload": {
                    "schema_version": 1,
                    "mode": "external_local",
                    "model": "openai/local-fixture",
                    "api_base": "http://127.0.0.1:11434/%2e%2e/admin",
                },
            },
            {
                "name": "stable-error-exception-text",
                "contract": "stable_error_v1",
                "payload": {
                    "schema_version": 1,
                    "code": "LOCAL_LLM_STATE_INVARIANT",
                    "stage": "registry",
                    "retryable": False,
                    "action": "repair",
                    "params": {"exception": "not-allowed"},
                },
            },
            {
                "name": "cache-key-mismatch",
                "contract": "managed_cache_payload_v2",
                "payload": {
                    "schema_version": 2,
                    "cache_key": digest,
                    "inference_identity_fingerprint": digest,
                    "operation_fingerprint": digest,
                    "canonical_request_body_digest": digest,
                    "input_digest": digest,
                    "output_digest": exact_bytes_sha256(b"fixture"),
                    "operation": "segment",
                    "result_text": "fixture",
                    "structured_result_json": None,
                    "structured_result_digest": None,
                    "truncated": False,
                    "protection_validated": True,
                },
            },
            {
                "name": "readiness-identity-leak-while-stopped",
                "contract": "runtime_readiness_capabilities_v2",
                "payload": {
                    "schema_version": 2,
                    "local_llm": {
                        "schema_version": 1,
                        "available": True,
                        "state": "stopped",
                        "code": "LOCAL_LLM_STOPPED",
                        "model_id": "fixture-model",
                        "revision": None,
                        "quality_contract": None,
                        "profile": None,
                    },
                },
            },
        ],
    }


def _expected_files() -> dict[Path, bytes]:
    corrupt = (
        '{"$comment":"' + SPDX_COMMENT + '","schema_version":1,"mode":"no_refine"'
    ).encode("utf-8")
    duplicate = (
        '{"$comment":"' + SPDX_COMMENT + '","schema_version":1,"schema_version":1}'
    ).encode("utf-8")
    bom = b"\xef\xbb\xbf" + (
        '{"$comment":"' + SPDX_COMMENT + '","schema_version":1,"mode":"no_refine"}'
    ).encode("utf-8")
    return {
        SCHEMA_PATH: schema_bundle_bytes(),
        GOLDEN_PATH: _pretty(_build_golden()),
        NEGATIVE_PATH: _pretty(_build_negative()),
        CORRUPT_PATH: corrupt,
        DUPLICATE_PATH: duplicate,
        BOM_PATH: bom,
    }


def _write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--write",
        action="store_true",
        help="写回 schema 与 fixture；默认只核对",
    )
    args = parser.parse_args()
    mismatches: list[str] = []
    for path, expected in _expected_files().items():
        if args.write:
            _write_atomic(path, expected)
            continue
        try:
            actual = path.read_bytes()
        except OSError:
            mismatches.append(f"missing: {path.relative_to(ROOT)}")
            continue
        if actual != expected:
            mismatches.append(f"stale: {path.relative_to(ROOT)}")
    if mismatches:
        for mismatch in mismatches:
            print(mismatch)
        print("run with --write and review the generated diff")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
