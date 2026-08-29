# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""托管本地 LLM D0.1 的版本化 typed contract。

本模块故意不包含下载、SQLite、进程或 HTTP 路由实现。后续批次只消费这里的
schema、枚举、摘要算法和纯判定函数，避免重新发明跨模块语义。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
import ipaddress
import json
import re
from types import MappingProxyType
from typing import Annotated, Literal, Self, TypeAlias, cast
from urllib.parse import unquote, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    field_validator,
    model_validator,
)

from docrestore.managed_local_llm.canonical import (
    CanonicalContractError,
    canonical_digest,
    canonical_json_bytes,
    exact_bytes_sha256,
    strict_json_loads,
)


CONTRACT_SCHEMA_VERSION = 1
CACHE_SCHEMA_VERSION = 2
CANONICAL_ALGORITHM = "docrestore-canonical-json-v1"

Sha256Hex: TypeAlias = Annotated[
    str,
    Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"),
]
SafeIdentifier: TypeAlias = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}$",
    ),
]
OpaqueIdentifier: TypeAlias = Annotated[
    str,
    Field(
        min_length=8,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$",
    ),
]
_MODEL_NAME_PATTERN_TEXT = (
    r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}"
    r"(?:/[A-Za-z0-9][A-Za-z0-9._+:-]{0,127})?$"
)
ModelName: TypeAlias = Annotated[
    str,
    Field(
        min_length=1,
        max_length=257,
        pattern=_MODEL_NAME_PATTERN_TEXT,
    ),
]
BuildFlag: TypeAlias = Annotated[
    str,
    Field(
        min_length=1,
        max_length=256,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._+=:-]{0,255}$",
    ),
]
EndpointURL: TypeAlias = Annotated[str, Field(min_length=1, max_length=2048)]
UnixMillis: TypeAlias = Annotated[int, Field(ge=0, le=2**63 - 1)]
PositiveInt: TypeAlias = Annotated[int, Field(gt=0, le=2**63 - 1)]
NonNegativeInt: TypeAlias = Annotated[int, Field(ge=0, le=2**63 - 1)]

_SAFE_PARAM_STRING = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,255}$")
_MODEL_NAME_PATTERN = re.compile(_MODEL_NAME_PATTERN_TEXT)
_FORBIDDEN_URL_ESCAPES = re.compile(r"%(?:2e|2f|5c)", re.IGNORECASE)
_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MAX_LEGACY_JSON_BYTES = 1024 * 1024


def _sorted_unique_strings(
    values: tuple[str, ...],
    *,
    label: str,
) -> tuple[str, ...]:
    if values != tuple(sorted(values)) or len(values) != len(set(values)):
        raise ValueError(f"{label}必须排序且不重复")
    return values


def _sorted_unique_models(
    values: tuple[BaseModel, ...],
    *,
    keys: tuple[str, ...],
    label: str,
) -> tuple[BaseModel, ...]:
    def sortable(item: object) -> str:
        if isinstance(item, bool):
            return f"b:{int(item)}"
        if isinstance(item, int):
            return f"i:{item:020d}"
        return f"s:{item}"

    identities = tuple(
        tuple(sortable(getattr(value, key)) for key in keys) for value in values
    )
    if identities != tuple(sorted(identities)) or len(identities) != len(
        set(identities),
    ):
        raise ValueError(f"{label}必须按身份排序且不重复")
    return values


def _validate_api_base(value: str, *, allow_http: bool) -> str:
    if not value or len(value) > 2048 or value != value.strip() or "\\" in value:
        raise ValueError("api_base 格式无效")
    if any(ord(character) < 32 for character in value):
        raise ValueError("api_base 包含控制字符")
    parsed = urlsplit(value)
    allowed_schemes = {"https"} | ({"http"} if allow_http else set())
    if parsed.scheme not in allowed_schemes or not parsed.hostname:
        raise ValueError("api_base scheme/host 不受支持")
    if any(character.isupper() for character in parsed.netloc):
        raise ValueError("api_base host 必须使用 canonical lowercase")
    _validate_hostname(parsed.hostname)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("api_base 不得内嵌凭据")
    if parsed.query or parsed.fragment:
        raise ValueError("api_base 不得包含 query/fragment")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("api_base port 无效") from exc
    _validate_url_path(parsed.path)
    return value


def _validate_hostname(value: str) -> str:
    if len(value) > 253 or value.endswith("."):
        raise ValueError("host 格式无效")
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        pass
    labels = value.split(".")
    if not labels or any(_DNS_LABEL.fullmatch(label) is None for label in labels):
        raise ValueError("host 格式无效")
    return value


def _validate_url_path(value: str) -> None:
    decoded = unquote(value)
    if _FORBIDDEN_URL_ESCAPES.search(value):
        raise ValueError("api_base 不得使用编码路径分隔符或 dot segment")
    if any(part in {".", ".."} for part in decoded.split("/")):
        raise ValueError("api_base 不得包含 dot segment")
    if "//" in value or (value and not value.startswith("/")):
        raise ValueError("api_base path 必须规范")


class ContractModel(BaseModel):
    """所有 D0 新契约的严格、不可增字段基类。"""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        strict=True,
    )

    @model_validator(mode="after")
    def _canonical_types_only(self) -> Self:
        canonical_json_bytes(self)
        return self


class LLMMode(StrEnum):
    """新任务唯一允许的四种用户意图。"""

    MANAGED_LOCAL = "managed_local"
    EXTERNAL_LOCAL = "external_local"
    CLOUD = "cloud"
    NO_REFINE = "no_refine"


class LegacyResolvedMode(StrEnum):
    """legacy snapshot 明确不能出现 managed_local。"""

    EXTERNAL_LOCAL = "external_local"
    CLOUD = "cloud"
    LEGACY_REFINE_DISABLED = "legacy_refine_disabled"


class OperationKind(StrEnum):
    INSTALL = "install"
    UPDATE = "update"
    IMPORT = "import"
    VERIFY = "verify"
    CALIBRATE = "calibrate"
    DELETE = "delete"
    SWITCH = "switch"
    ROLLBACK = "rollback"
    CLEAR = "clear"
    START = "start"
    STOP = "stop"
    RESTART = "restart"
    DOCTOR = "doctor"
    CONFIRM_CALIBRATION = "confirm_calibration"
    INVALIDATE_CALIBRATION = "invalidate_calibration"


class OperationAction(StrEnum):
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"
    NEW_UPLOAD_ATTEMPT = "new_upload_attempt"


class OperationState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    CLEANUP_REQUIRED = "cleanup_required"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OperationPhase(StrEnum):
    QUEUED = "queued"
    ACQUIRE_LEASE = "acquire_lease"
    DOWNLOAD = "download"
    UPLOAD = "upload"
    VERIFY = "verify"
    COPY_TO_MODELS = "copy_to_models"
    PUBLISH_BLOB = "publish_blob"
    PUBLISH_ARTIFACT = "publish_artifact"
    BENCHMARK = "benchmark"
    DRAIN = "drain"
    STOP = "stop"
    START = "start"
    HANDSHAKE = "handshake"
    COMMIT_SELECTION = "commit_selection"
    ROLLBACK = "rollback"
    RENAME_TO_TRASH = "rename_to_trash"
    CLEANUP = "cleanup"
    DOCTOR = "doctor"
    COMPLETE = "complete"


class PublishedEntityState(StrEnum):
    READY = "ready"
    INVALID = "invalid"
    DELETING = "deleting"


class ControlState(StrEnum):
    STABLE = "stable"
    STARTING = "starting"
    SWITCHING = "switching"
    CALIBRATING = "calibrating"
    STOPPING = "stopping"
    FAILED = "failed"


class GenerationState(StrEnum):
    PROVISIONING = "provisioning"
    VALIDATING = "validating"
    READY = "ready"
    DRAINING = "draining"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


class ServiceState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    STOPPING = "stopping"
    FAILED = "failed"


class CalibrationState(StrEnum):
    STAGED = "staged"
    CONFIRMED = "confirmed"
    INVALID = "invalid"


class OwnedResourceState(StrEnum):
    OWNED = "owned"
    RELEASING = "releasing"
    RELEASED = "released"


class LeaseState(StrEnum):
    RESERVED = "reserved"
    ACTIVE = "active"
    RELEASED = "released"


class LeaseMode(StrEnum):
    SHARED = "shared"
    EXCLUSIVE = "exclusive"


class UploadAttemptState(StrEnum):
    ISSUED = "issued"
    CONSUMING = "consuming"
    CONSUMED = "consumed"
    INVALID = "invalid"


class DesiredServiceState(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"


class OperationName(StrEnum):
    SEGMENT = "segment"
    SLIDE = "slide"
    GAP = "gap"
    FINAL = "final"
    CODE_REFINE = "code_refine"
    CODE_REWRITE = "code_rewrite"
    CODE_REPAIR = "code_repair"
    CODE_AUDIT = "code_audit"


class CredentialSource(StrEnum):
    REQUEST = "request"
    ENVIRONMENT = "environment"
    SERVER_MANAGED = "server_managed"


class ManagedLocalIntentV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["managed_local"]
    model_id: SafeIdentifier | None = None


class ExternalLocalIntentV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["external_local"]
    model: ModelName
    api_base: EndpointURL
    api_key: SecretStr | None = Field(default=None, exclude=True, repr=False)

    @field_validator("api_base")
    @classmethod
    def _validate_endpoint(cls, value: str) -> str:
        return _validate_api_base(value, allow_http=True)


class CloudIntentV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["cloud"]
    model: ModelName
    api_base: EndpointURL | None = None
    api_key: SecretStr | None = Field(default=None, exclude=True, repr=False)

    @field_validator("api_base")
    @classmethod
    def _validate_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_api_base(value, allow_http=False)


class NoRefineIntentV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["no_refine"]


LLMIntentV1: TypeAlias = Annotated[
    ManagedLocalIntentV1 | ExternalLocalIntentV1 | CloudIntentV1 | NoRefineIntentV1,
    Field(discriminator="mode"),
]
LLM_INTENT_ADAPTER: TypeAdapter[LLMIntentV1] = TypeAdapter(LLMIntentV1)


class PersistedManagedLocalIntentV1(ManagedLocalIntentV1):
    pass


class PersistedExternalLocalIntentV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["external_local"]
    model: ModelName
    api_base: EndpointURL
    credential_source: CredentialSource

    @field_validator("api_base")
    @classmethod
    def _validate_endpoint(cls, value: str) -> str:
        return _validate_api_base(value, allow_http=True)


class PersistedCloudIntentV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["cloud"]
    model: ModelName
    api_base: EndpointURL | None
    credential_source: CredentialSource

    @field_validator("api_base")
    @classmethod
    def _validate_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_api_base(value, allow_http=False)


class PersistedNoRefineIntentV1(NoRefineIntentV1):
    pass


PersistedLLMIntentV1: TypeAlias = Annotated[
    PersistedManagedLocalIntentV1
    | PersistedExternalLocalIntentV1
    | PersistedCloudIntentV1
    | PersistedNoRefineIntentV1,
    Field(discriminator="mode"),
]
PERSISTED_LLM_INTENT_ADAPTER: TypeAdapter[PersistedLLMIntentV1] = TypeAdapter(
    PersistedLLMIntentV1,
)


def persist_llm_intent(intent: LLMIntentV1) -> PersistedLLMIntentV1:
    """移除 request-only secret，只持久化凭据来源。"""
    if isinstance(intent, ManagedLocalIntentV1):
        return PersistedManagedLocalIntentV1(**intent.model_dump())
    if isinstance(intent, ExternalLocalIntentV1):
        return PersistedExternalLocalIntentV1(
            schema_version=1,
            mode="external_local",
            model=intent.model,
            api_base=intent.api_base,
            credential_source=(
                CredentialSource.REQUEST
                if intent.api_key is not None
                else CredentialSource.ENVIRONMENT
            ),
        )
    if isinstance(intent, CloudIntentV1):
        return PersistedCloudIntentV1(
            schema_version=1,
            mode="cloud",
            model=intent.model,
            api_base=intent.api_base,
            credential_source=(
                CredentialSource.REQUEST
                if intent.api_key is not None
                else CredentialSource.ENVIRONMENT
            ),
        )
    return PersistedNoRefineIntentV1(schema_version=1, mode="no_refine")


class SamplingConfigV1(ContractModel):
    """所有小数以 millionths 定点整数表示。"""

    schema_version: Literal[1]
    temperature_millionths: Annotated[int, Field(ge=0, le=2_000_000)]
    top_p_millionths: Annotated[int, Field(ge=0, le=1_000_000)]
    top_k: NonNegativeInt
    min_p_millionths: Annotated[int, Field(ge=0, le=1_000_000)]
    seed: NonNegativeInt
    repeat_penalty_millionths: Annotated[
        int,
        Field(ge=0, le=4_000_000),
    ]
    repeat_last_n: NonNegativeInt
    sampler_order: tuple[SafeIdentifier, ...]
    stop: tuple[str, ...]

    @field_validator("sampler_order")
    @classmethod
    def _unique_sampler_order(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        if not value or len(value) != len(set(value)):
            raise ValueError("sampler_order 必须非空且不重复")
        return value

    @field_validator("stop")
    @classmethod
    def _unique_stop(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("stop 不得重复")
        return value


class TokenBudgetV1(ContractModel):
    schema_version: Literal[1]
    operation: OperationName
    max_prompt_tokens: PositiveInt
    max_output_tokens: PositiveInt
    protocol_guard_tokens: NonNegativeInt
    certified_context_tokens_per_slot: PositiveInt

    @model_validator(mode="after")
    def _fits_certified_context(self) -> Self:
        if (
            self.max_prompt_tokens + self.max_output_tokens + self.protocol_guard_tokens
            > self.certified_context_tokens_per_slot
        ):
            raise ValueError("token budget 超出 certified context")
        return self


class RuntimeBuildIdentityV1(ContractModel):
    schema_version: Literal[1]
    upstream_revision: SafeIdentifier
    release: SafeIdentifier
    binary_digest: Sha256Hex
    target_triple: SafeIdentifier
    build_flags: tuple[BuildFlag, ...]
    required_cpu_features: tuple[SafeIdentifier, ...]
    elf_interpreter_digest: Sha256Hex
    dependency_closure_digest: Sha256Hex
    sandbox_helper_digest: Sha256Hex
    sandbox_profile_digest: Sha256Hex
    runtime_protocol: Literal["managed-local-llm-openai-v1"]
    transport_contract_digest: Sha256Hex

    @field_validator("build_flags", "required_cpu_features")
    @classmethod
    def _set_arrays(
        cls,
        value: tuple[str, ...],
        info: object,
    ) -> tuple[str, ...]:
        return _sorted_unique_strings(
            value,
            label=str(getattr(info, "field_name", "set array")),
        )


class SemanticIdentityV1(ContractModel):
    schema_version: Literal[1]
    model_id: SafeIdentifier
    revision: SafeIdentifier
    blob_digest: Sha256Hex
    runtime_build_digest: Sha256Hex
    openai_contract_digest: Sha256Hex
    chat_template_digest: Sha256Hex
    tokenizer_digest: Sha256Hex
    special_token_digest: Sha256Hex
    semantic_profile: SafeIdentifier
    sampling: SamplingConfigV1
    token_budgets: tuple[TokenBudgetV1, ...]
    certified_operation_set_digest: Sha256Hex
    quality_contract_digest: Sha256Hex

    @field_validator("token_budgets")
    @classmethod
    def _sorted_token_budgets(
        cls,
        value: tuple[TokenBudgetV1, ...],
    ) -> tuple[TokenBudgetV1, ...]:
        operations = tuple(item.operation.value for item in value)
        expected = tuple(sorted(operations))
        if (
            not value
            or operations != expected
            or len(operations)
            != len(
                set(operations),
            )
        ):
            raise ValueError("token_budgets 必须按 operation 排序且不重复")
        return value


class SemanticCertificationMaterialV1(ContractModel):
    schema_version: Literal[1]
    semantic_identity: SemanticIdentityV1
    corpus_digest: Sha256Hex
    report_digest: Sha256Hex


class SemanticCertificationV1(ContractModel):
    schema_version: Literal[1]
    material: SemanticCertificationMaterialV1
    digest: Sha256Hex

    @model_validator(mode="after")
    def _digest_matches(self) -> Self:
        expected = digest_semantic_certification(self.material)
        if self.digest != expected:
            raise ValueError("semantic certification digest 不匹配")
        return self


class AllocationProfileV1(ContractModel):
    schema_version: Literal[1]
    candidate_id: SafeIdentifier
    family: SafeIdentifier
    priority: NonNegativeInt
    threads: PositiveInt
    batch_threads: PositiveInt
    batch: PositiveInt
    ubatch: PositiveInt
    slots: PositiveInt
    cpuset_policy: SafeIdentifier
    memory_budget_bytes: PositiveInt

    @model_validator(mode="after")
    def _batch_bounds(self) -> Self:
        if self.ubatch > self.batch:
            raise ValueError("ubatch 不得大于 batch")
        return self


class AllocationCertificationMaterialV1(ContractModel):
    schema_version: Literal[1]
    semantic_certification_digest: Sha256Hex
    cpu_class: SafeIdentifier
    profile: AllocationProfileV1
    resource_gate_digest: Sha256Hex
    performance_gate_digest: Sha256Hex
    suite_digest: Sha256Hex
    report_digest: Sha256Hex


class AllocationCertificationV1(ContractModel):
    schema_version: Literal[1]
    material: AllocationCertificationMaterialV1
    digest: Sha256Hex

    @model_validator(mode="after")
    def _digest_matches(self) -> Self:
        expected = digest_allocation_certification(self.material)
        if self.digest != expected:
            raise ValueError("allocation certification digest 不匹配")
        return self


class InferenceIdentityV1(ContractModel):
    schema_version: Literal[1]
    model_id: SafeIdentifier
    revision: SafeIdentifier
    blob_digest: Sha256Hex
    catalog_digest: Sha256Hex
    quality_contract_digest: Sha256Hex
    runtime_build_digest: Sha256Hex
    openai_contract_digest: Sha256Hex
    chat_template_digest: Sha256Hex
    stop_token_digest: Sha256Hex
    sampling: SamplingConfigV1
    semantic_profile: SafeIdentifier
    semantic_certification_digest: Sha256Hex
    confirmed_allocation_profile_digest: Sha256Hex
    slots: PositiveInt
    certified_operation_set_digest: Sha256Hex


class ResolvedOperationContextV1(ContractModel):
    schema_version: Literal[1]
    chunk_protocol: SafeIdentifier
    retry_hint_schema: SafeIdentifier
    slide_mode: SafeIdentifier
    structured_output_contract_digest: Sha256Hex


class OperationFingerprintMaterialV1(ContractModel):
    schema_version: Literal[1]
    inference_identity_fingerprint: Sha256Hex
    operation: OperationName
    prompt_template_digest: Sha256Hex
    max_input_tokens: PositiveInt
    max_output_tokens: PositiveInt
    context: ResolvedOperationContextV1


class ChatMessageV1(ContractModel):
    schema_version: Literal[1]
    role: Literal["system", "user", "assistant"]
    content: str


class CanonicalChatRequestV1(ContractModel):
    """实际 wire body 的无浮点 typed source；wire adapter 只做定点转十进制。"""

    schema_version: Literal[1]
    model: SafeIdentifier
    messages: tuple[ChatMessageV1, ...]
    sampling: SamplingConfigV1
    max_tokens: PositiveInt
    response_format: Literal["text", "json_object"]
    stream: Literal[False]
    n: Literal[1]

    @field_validator("messages")
    @classmethod
    def _messages_nonempty(
        cls,
        value: tuple[ChatMessageV1, ...],
    ) -> tuple[ChatMessageV1, ...]:
        if not value:
            raise ValueError("messages 不能为空")
        return value


class LogicalArtifactIdentityV1(ContractModel):
    schema_version: Literal[1]
    model_id: SafeIdentifier
    revision: SafeIdentifier
    blob_digest: Sha256Hex
    catalog_digest: Sha256Hex
    quality_contract_digest: Sha256Hex
    license_digest: Sha256Hex
    semantic_certification_digest: Sha256Hex
    allocation_certification_digests: tuple[Sha256Hex, ...]

    @field_validator("allocation_certification_digests")
    @classmethod
    def _sorted_allocations(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        if not value:
            raise ValueError("logical artifact 至少包含一个 allocation")
        return _sorted_unique_strings(value, label="allocation digests")


def digest_runtime_build(value: RuntimeBuildIdentityV1) -> str:
    return canonical_digest("managed-local-llm/runtime-build/v1", value)


def digest_semantic_identity(value: SemanticIdentityV1) -> str:
    return canonical_digest("managed-local-llm/semantic-identity/v1", value)


def digest_semantic_certification(
    value: SemanticCertificationMaterialV1,
) -> str:
    return canonical_digest(
        "managed-local-llm/semantic-certification/v1",
        value,
    )


def digest_allocation_certification(
    value: AllocationCertificationMaterialV1,
) -> str:
    return canonical_digest(
        "managed-local-llm/allocation-certification/v1",
        value,
    )


def digest_inference_identity(value: InferenceIdentityV1) -> str:
    return canonical_digest("managed-local-llm/inference-identity/v1", value)


def digest_operation_fingerprint(
    value: OperationFingerprintMaterialV1,
) -> str:
    return canonical_digest(
        "managed-local-llm/operation-fingerprint/v1",
        value,
    )


def digest_chat_request(value: CanonicalChatRequestV1) -> str:
    return canonical_digest("managed-local-llm/request-body/v1", value)


def digest_logical_artifact(value: LogicalArtifactIdentityV1) -> str:
    return canonical_digest("managed-local-llm/logical-artifact/v1", value)


class OperationPolicyV1(ContractModel):
    schema_version: Literal[1]
    enabled_operations: tuple[OperationName, ...]

    @field_validator("enabled_operations")
    @classmethod
    def _sorted_operations(
        cls,
        value: tuple[OperationName, ...],
    ) -> tuple[OperationName, ...]:
        raw = tuple(item.value for item in value)
        if raw != tuple(sorted(raw)) or len(raw) != len(set(raw)):
            raise ValueError("enabled_operations 必须排序且不重复")
        return value


class ManagedResolvedExecutionV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["managed_local"]
    requested_model_id: SafeIdentifier | None
    inference_identity: InferenceIdentityV1
    inference_identity_fingerprint: Sha256Hex
    selection_revision: NonNegativeInt
    operation_policy: OperationPolicyV1
    token_budgets: tuple[TokenBudgetV1, ...]
    strict_local: bool
    allow_no_refine: bool
    created_unix_ms: UnixMillis

    @model_validator(mode="after")
    def _identity_and_budgets_match(self) -> Self:
        if self.inference_identity_fingerprint != digest_inference_identity(
            self.inference_identity,
        ):
            raise ValueError("resolved snapshot inference fingerprint 不匹配")
        operations = tuple(item.operation for item in self.token_budgets)
        if operations != tuple(sorted(operations, key=lambda item: item.value)):
            raise ValueError("resolved token_budgets 必须按 operation 排序")
        if len(operations) != len(set(operations)):
            raise ValueError("resolved token_budgets operation 重复")
        if not set(self.operation_policy.enabled_operations).issubset(operations):
            raise ValueError("operation policy 缺少对应 token budget")
        return self


class ExternalLocalResolvedExecutionV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["external_local"]
    model: ModelName
    api_base: EndpointURL
    credential_source: CredentialSource
    config_digest: Sha256Hex
    strict_local: bool
    proxy_disabled: bool
    redirects_disabled: bool
    created_unix_ms: UnixMillis

    @field_validator("api_base")
    @classmethod
    def _validate_endpoint(cls, value: str) -> str:
        return _validate_api_base(value, allow_http=True)

    @model_validator(mode="after")
    def _strict_local_endpoint(self) -> Self:
        if not self.strict_local:
            return self
        hostname = urlsplit(self.api_base).hostname
        try:
            loopback = hostname == "localhost" or (
                hostname is not None and ipaddress.ip_address(hostname).is_loopback
            )
        except ValueError:
            loopback = False
        if not loopback or not self.proxy_disabled or not self.redirects_disabled:
            raise ValueError(
                "strict-local external endpoint 必须为 loopback 且禁用 proxy/redirect",
            )
        return self


class CloudResolvedExecutionV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["cloud"]
    model: ModelName
    api_base: EndpointURL | None
    credential_source: CredentialSource
    config_digest: Sha256Hex
    strict_local: Literal[False]
    created_unix_ms: UnixMillis

    @field_validator("api_base")
    @classmethod
    def _validate_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_api_base(value, allow_http=False)


class NoRefineResolvedExecutionV1(ContractModel):
    schema_version: Literal[1]
    mode: Literal["no_refine"]
    strict_local: bool
    allow_local_draft: bool
    created_unix_ms: UnixMillis


ResolvedLLMExecutionV1: TypeAlias = Annotated[
    ManagedResolvedExecutionV1
    | ExternalLocalResolvedExecutionV1
    | CloudResolvedExecutionV1
    | NoRefineResolvedExecutionV1,
    Field(discriminator="mode"),
]
RESOLVED_EXECUTION_ADAPTER: TypeAdapter[ResolvedLLMExecutionV1] = TypeAdapter(
    ResolvedLLMExecutionV1,
)


def digest_resolved_execution(value: ResolvedLLMExecutionV1) -> str:
    return canonical_digest("managed-local-llm/resolved-snapshot/v1", value)


class ManagedCachePayloadV2(ContractModel):
    schema_version: Literal[2]
    cache_key: Sha256Hex
    inference_identity_fingerprint: Sha256Hex
    operation_fingerprint: Sha256Hex
    canonical_request_body_digest: Sha256Hex
    input_digest: Sha256Hex
    output_digest: Sha256Hex
    operation: OperationName
    result_text: str
    structured_result_json: str | None
    structured_result_digest: Sha256Hex | None
    truncated: Literal[False]
    protection_validated: Literal[True]

    @model_validator(mode="after")
    def _digests_match(self) -> Self:
        if exact_bytes_sha256(self.result_text.encode("utf-8")) != self.output_digest:
            raise ValueError("cache output_digest 与 result_text 不匹配")
        if (self.structured_result_json is None) != (
            self.structured_result_digest is None
        ):
            raise ValueError("structured result JSON/digest 必须同时存在或为空")
        if self.structured_result_json is not None:
            raw = self.structured_result_json.encode("utf-8")
            parsed = strict_json_loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("structured result 根必须是 JSON object")
            if canonical_json_bytes(parsed) != raw:
                raise ValueError("structured result 必须已经是 canonical JSON")
            if exact_bytes_sha256(raw) != self.structured_result_digest:
                raise ValueError("structured result digest 不匹配")
        expected_key = digest_cache_key(
            inference_identity_fingerprint=(self.inference_identity_fingerprint),
            operation_fingerprint=self.operation_fingerprint,
            canonical_request_body_digest=self.canonical_request_body_digest,
        )
        if self.cache_key != expected_key:
            raise ValueError("cache key 不匹配")
        return self


def digest_cache_key(
    *,
    inference_identity_fingerprint: str,
    operation_fingerprint: str,
    canonical_request_body_digest: str,
) -> str:
    material = {
        "cache_schema_version": CACHE_SCHEMA_VERSION,
        "canonical_request_body_digest": canonical_request_body_digest,
        "inference_identity_fingerprint": inference_identity_fingerprint,
        "operation_fingerprint": operation_fingerprint,
    }
    return canonical_digest("managed-local-llm/cache-key/v2", material)


class QualityContractRefV1(ContractModel):
    schema_version: Literal[1]
    contract_id: SafeIdentifier
    digest: Sha256Hex


class ArtifactSourceV1(ContractModel):
    schema_version: Literal[1]
    url: EndpointURL
    redirect_hosts: tuple[str, ...]

    @field_validator("url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        return _validate_api_base(value, allow_http=False)

    @field_validator("redirect_hosts")
    @classmethod
    def _sorted_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for host in value:
            try:
                if host != host.lower():
                    raise ValueError("host 必须为 lowercase")
                _validate_hostname(host)
            except ValueError as exc:
                raise ValueError("redirect host 格式无效") from exc
        return _sorted_unique_strings(value, label="redirect_hosts")


class LicenseContractV1(ContractModel):
    schema_version: Literal[1]
    license_id: SafeIdentifier
    text_digest: Sha256Hex
    audit_version: SafeIdentifier
    commercial_use: bool
    redistribution: bool


class ModelResourceContractV1(ContractModel):
    schema_version: Literal[1]
    required_cpu_features: tuple[SafeIdentifier, ...]
    minimum_ram_bytes: PositiveInt
    recommended_ram_bytes: PositiveInt
    minimum_disk_bytes: PositiveInt

    @field_validator("required_cpu_features")
    @classmethod
    def _sorted_features(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _sorted_unique_strings(value, label="required_cpu_features")

    @model_validator(mode="after")
    def _ram_order(self) -> Self:
        if self.recommended_ram_bytes < self.minimum_ram_bytes:
            raise ValueError("recommended RAM 不得小于 minimum RAM")
        return self


class CatalogModelV1(ContractModel):
    schema_version: Literal[1]
    model_id: SafeIdentifier
    revision: SafeIdentifier
    blob_digest: Sha256Hex
    blob_size: PositiveInt
    quantization: SafeIdentifier
    source: ArtifactSourceV1
    license: LicenseContractV1
    resources: ModelResourceContractV1
    semantic_profile: SafeIdentifier
    semantic_certification: SemanticCertificationV1
    allocation_certifications: tuple[AllocationCertificationV1, ...]

    @field_validator("allocation_certifications")
    @classmethod
    def _sorted_allocations(
        cls,
        value: tuple[AllocationCertificationV1, ...],
    ) -> tuple[AllocationCertificationV1, ...]:
        digests = tuple(item.digest for item in value)
        if (
            not value
            or digests != tuple(sorted(digests))
            or len(digests)
            != len(
                set(digests),
            )
        ):
            raise ValueError("allocation certifications 必须按 digest 排序且不重复")
        families_with_anchor = {
            item.material.profile.family
            for item in value
            if item.material.profile.slots == 1
        }
        all_families = {item.material.profile.family for item in value}
        if families_with_anchor != all_families:
            raise ValueError("每个 allocation family 必须有 slots=1 anchor")
        return value

    @model_validator(mode="after")
    def _certification_identity_matches(self) -> Self:
        semantic = self.semantic_certification.material.semantic_identity
        if (
            semantic.model_id != self.model_id
            or semantic.revision != self.revision
            or semantic.blob_digest != self.blob_digest
            or semantic.semantic_profile != self.semantic_profile
        ):
            raise ValueError("catalog model 与 semantic identity 不一致")
        if any(
            item.material.semantic_certification_digest
            != self.semantic_certification.digest
            for item in self.allocation_certifications
        ):
            raise ValueError("allocation 未绑定当前 semantic certification")
        if not self.license.commercial_use:
            raise ValueError("production catalog license 必须允许商业使用")
        if self.resources.minimum_disk_bytes < self.blob_size:
            raise ValueError("minimum disk 不得小于 GGUF blob size")
        return self


class BlockTargetKind(StrEnum):
    BLOB_DIGEST = "blob_digest"
    LOGICAL_ARTIFACT_ID = "logical_artifact_id"
    SEMANTIC_CERTIFICATION_DIGEST = "semantic_certification_digest"
    ALLOCATION_CERTIFICATION_DIGEST = "allocation_certification_digest"
    RUNTIME_BUILD_DIGEST = "runtime_build_digest"


class BlockAction(StrEnum):
    BLOCK_NEW_INSTALL = "block_new_install"
    BLOCK_START = "block_start"
    WARN = "warn"


class BlockedTargetV1(ContractModel):
    schema_version: Literal[1]
    kind: BlockTargetKind
    digest: Sha256Hex
    reason_code: SafeIdentifier
    action: BlockAction


class ManagedLocalLLMCatalogV1(ContractModel):
    schema_version: Literal[1]
    release_id: SafeIdentifier
    runtime_protocol: Literal["managed-local-llm-openai-v1"]
    quality_contract: QualityContractRefV1
    models: tuple[CatalogModelV1, ...]
    blocked_targets: tuple[BlockedTargetV1, ...]

    @field_validator("models")
    @classmethod
    def _sorted_models(
        cls,
        value: tuple[CatalogModelV1, ...],
    ) -> tuple[CatalogModelV1, ...]:
        identities = tuple((item.model_id, item.revision) for item in value)
        if (
            not value
            or identities != tuple(sorted(identities))
            or len(
                identities,
            )
            != len(set(identities))
        ):
            raise ValueError("catalog models 必须按 identity 排序且不重复")
        return value

    @field_validator("blocked_targets")
    @classmethod
    def _sorted_blocks(
        cls,
        value: tuple[BlockedTargetV1, ...],
    ) -> tuple[BlockedTargetV1, ...]:
        identities = tuple(
            (item.kind.value, item.digest, item.action.value) for item in value
        )
        if identities != tuple(sorted(identities)) or len(identities) != len(
            set(identities),
        ):
            raise ValueError("blocked_targets 必须排序且不重复")
        return value

    @model_validator(mode="after")
    def _quality_contract_matches_models(self) -> Self:
        if any(
            model.semantic_certification.material.semantic_identity.quality_contract_digest
            != self.quality_contract.digest
            for model in self.models
        ):
            raise ValueError("catalog model quality contract 不一致")
        return self


def digest_blocklist(value: tuple[BlockedTargetV1, ...]) -> str:
    """计算 catalog 内已排序 blocklist 的策略摘要。"""
    return canonical_digest("managed-local-llm/blocklist/v1", value)


class LocalLLMErrorCode(StrEnum):
    REQUEST_INVALID = "LOCAL_LLM_REQUEST_INVALID"
    CATALOG_INVALID = "LOCAL_LLM_CATALOG_INVALID"
    SOURCE_REJECTED = "LOCAL_LLM_SOURCE_REJECTED"
    BLOB_DIGEST_MISMATCH = "LOCAL_LLM_BLOB_DIGEST_MISMATCH"
    MANAGEMENT_LOCAL_ONLY = "LOCAL_LLM_MANAGEMENT_LOCAL_ONLY"
    ORIGIN_REJECTED = "LOCAL_LLM_ORIGIN_REJECTED"
    MODEL_NOT_ALLOWED = "LOCAL_LLM_MODEL_NOT_ALLOWED"
    MODEL_NOT_FOUND = "LOCAL_LLM_MODEL_NOT_FOUND"
    ARTIFACT_NOT_FOUND = "LOCAL_LLM_ARTIFACT_NOT_FOUND"
    OPERATION_NOT_FOUND = "LOCAL_LLM_OPERATION_NOT_FOUND"
    CALIBRATION_NOT_FOUND = "LOCAL_LLM_CALIBRATION_NOT_FOUND"
    OPERATION_CONFLICT = "LOCAL_LLM_OPERATION_CONFLICT"
    IDEMPOTENCY_MISMATCH = "LOCAL_LLM_IDEMPOTENCY_MISMATCH"
    SWITCH_IN_PROGRESS = "LOCAL_LLM_SWITCH_IN_PROGRESS"
    CALIBRATION_IN_PROGRESS = "LOCAL_LLM_CALIBRATION_IN_PROGRESS"
    GENERATION_MISMATCH = "LOCAL_LLM_GENERATION_MISMATCH"
    SELECTION_REVISION_MISMATCH = "LOCAL_LLM_SELECTION_REVISION_MISMATCH"
    CALIBRATION_REVISION_MISMATCH = "LOCAL_LLM_CALIBRATION_REVISION_MISMATCH"
    MODEL_IN_USE = "LOCAL_LLM_MODEL_IN_USE"
    OPERATION_NOT_CANCELLABLE = "LOCAL_LLM_OPERATION_NOT_CANCELLABLE"
    UPLOAD_ATTEMPT_INVALID = "LOCAL_LLM_UPLOAD_ATTEMPT_INVALID"
    PAUSE_FAILED = "LOCAL_LLM_PAUSE_FAILED"
    LICENSE_REQUIRED = "LOCAL_LLM_LICENSE_REQUIRED"
    PROFILE_UNCALIBRATED = "LOCAL_LLM_PROFILE_UNCALIBRATED"
    PROFILE_INVALIDATED = "LOCAL_LLM_PROFILE_INVALIDATED"
    INSUFFICIENT_RESOURCES = "LOCAL_LLM_INSUFFICIENT_RESOURCES"
    NOT_INSTALLED = "LOCAL_LLM_NOT_INSTALLED"
    MODEL_INVALID = "LOCAL_LLM_MODEL_INVALID"
    REQUIRED = "LOCAL_LLM_REQUIRED"
    RUNTIME_CPU_UNSUPPORTED = "LOCAL_LLM_RUNTIME_CPU_UNSUPPORTED"
    PLATFORM_SANDBOX_UNSUPPORTED = "LOCAL_LLM_PLATFORM_SANDBOX_UNSUPPORTED"
    RELEASE_POLICY_BLOCKED = "LOCAL_LLM_RELEASE_POLICY_BLOCKED"
    LEGACY_SNAPSHOT_UNRESOLVED = "LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED"
    CREDENTIALS_REQUIRED = "LOCAL_LLM_CREDENTIALS_REQUIRED"
    DOWNLOAD_FAILED = "LOCAL_LLM_DOWNLOAD_FAILED"
    DISK_SPACE_INSUFFICIENT = "LOCAL_LLM_DISK_SPACE_INSUFFICIENT"
    NOT_READY = "LOCAL_LLM_NOT_READY"
    START_FAILED = "LOCAL_LLM_START_FAILED"
    DRAIN_TIMEOUT = "LOCAL_LLM_DRAIN_TIMEOUT"
    STOP_FAILED = "LOCAL_LLM_STOP_FAILED"
    CRASH_LOOP = "LOCAL_LLM_CRASH_LOOP"
    PROCESS_OWNERSHIP_UNRESOLVED = "LOCAL_LLM_PROCESS_OWNERSHIP_UNRESOLVED"
    OPERATION_INTERRUPTED = "LOCAL_LLM_OPERATION_INTERRUPTED"
    SWITCH_FAILED_ROLLED_BACK = "LOCAL_LLM_SWITCH_FAILED_ROLLED_BACK"
    SWITCH_FAILED_ROLLBACK_FAILED = "LOCAL_LLM_SWITCH_FAILED_ROLLBACK_FAILED"
    CALIBRATION_UNSTABLE = "LOCAL_LLM_CALIBRATION_UNSTABLE"
    CALIBRATION_UNSUPPORTED = "LOCAL_LLM_CALIBRATION_UNSUPPORTED"
    REGISTRY_INVALID = "LOCAL_LLM_REGISTRY_INVALID"
    STATE_INVARIANT = "LOCAL_LLM_STATE_INVARIANT"
    STORAGE_INVALID = "LOCAL_LLM_STORAGE_INVALID"
    CLEANUP_FAILED = "LOCAL_LLM_CLEANUP_FAILED"


class ErrorStage(StrEnum):
    REQUEST = "request"
    MANAGEMENT = "management"
    CATALOG = "catalog"
    DOWNLOAD = "download"
    VERIFY = "verify"
    STORAGE = "storage"
    REGISTRY = "registry"
    OPERATION = "operation"
    CALIBRATION = "calibration"
    SELECTION = "selection"
    GENERATION = "generation"
    SERVICE = "service"
    PIPELINE = "pipeline"
    CLEANUP = "cleanup"
    RELEASE_POLICY = "release_policy"


class ErrorAction(StrEnum):
    NONE = "none"
    REFRESH = "refresh"
    RETRY = "retry"
    WAIT = "wait"
    OPEN_SETTINGS = "open_settings"
    ACCEPT_LICENSE = "accept_license"
    INSTALL = "install"
    CALIBRATE = "calibrate"
    FREE_SPACE = "free_space"
    REPAIR = "repair"
    RESTART_SERVICE = "restart_service"
    CHOOSE_MODEL = "choose_model"
    RECREATE_TASK = "recreate_task"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    http_status: int
    retryable: bool
    action: ErrorAction
    allowed_params: frozenset[str] = frozenset()


_IDENTITY_PARAMS = frozenset(
    {
        "artifact_id",
        "calibration_id",
        "model_id",
        "operation_id",
        "revision",
    },
)
_RESOURCE_PARAMS = frozenset(
    {
        "available_bytes",
        "available_ram_bytes",
        "required_bytes",
        "required_cpu_feature",
        "required_ram_bytes",
    },
)
_REVISION_PARAMS = frozenset({"current_revision", "expected_revision"})
_FLOW_PARAMS = frozenset(
    {
        "operation_id",
        "phase",
        "reason_code",
        "retry_after_ms",
    },
)


def _spec(
    http_status: int,
    *,
    retryable: bool = False,
    action: ErrorAction = ErrorAction.NONE,
    params: frozenset[str] = frozenset(),
) -> ErrorSpec:
    return ErrorSpec(http_status, retryable, action, params)


ERROR_SPECS: Mapping[LocalLLMErrorCode, ErrorSpec] = MappingProxyType(
    {
        LocalLLMErrorCode.REQUEST_INVALID: _spec(
            400,
            params=frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.CATALOG_INVALID: _spec(
            400,
            action=ErrorAction.REPAIR,
            params=frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.SOURCE_REJECTED: _spec(
            400,
            params=frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.BLOB_DIGEST_MISMATCH: _spec(
            400,
            action=ErrorAction.RETRY,
            params=frozenset({"artifact_id", "model_id", "revision"}),
        ),
        LocalLLMErrorCode.MANAGEMENT_LOCAL_ONLY: _spec(403),
        LocalLLMErrorCode.ORIGIN_REJECTED: _spec(403),
        LocalLLMErrorCode.MODEL_NOT_ALLOWED: _spec(
            403,
            action=ErrorAction.CHOOSE_MODEL,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.MODEL_NOT_FOUND: _spec(
            404,
            action=ErrorAction.REFRESH,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.ARTIFACT_NOT_FOUND: _spec(
            404,
            action=ErrorAction.INSTALL,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.OPERATION_NOT_FOUND: _spec(
            404,
            action=ErrorAction.REFRESH,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.CALIBRATION_NOT_FOUND: _spec(
            404,
            action=ErrorAction.CALIBRATE,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.OPERATION_CONFLICT: _spec(
            409,
            action=ErrorAction.WAIT,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.IDEMPOTENCY_MISMATCH: _spec(
            409,
            action=ErrorAction.REFRESH,
        ),
        LocalLLMErrorCode.SWITCH_IN_PROGRESS: _spec(
            409,
            action=ErrorAction.WAIT,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.CALIBRATION_IN_PROGRESS: _spec(
            409,
            action=ErrorAction.WAIT,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.GENERATION_MISMATCH: _spec(
            409,
            action=ErrorAction.REFRESH,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.SELECTION_REVISION_MISMATCH: _spec(
            409,
            action=ErrorAction.REFRESH,
            params=_REVISION_PARAMS,
        ),
        LocalLLMErrorCode.CALIBRATION_REVISION_MISMATCH: _spec(
            409,
            action=ErrorAction.REFRESH,
            params=_REVISION_PARAMS,
        ),
        LocalLLMErrorCode.MODEL_IN_USE: _spec(
            409,
            action=ErrorAction.WAIT,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.OPERATION_NOT_CANCELLABLE: _spec(
            409,
            action=ErrorAction.REFRESH,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.UPLOAD_ATTEMPT_INVALID: _spec(
            409,
            action=ErrorAction.RETRY,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.PAUSE_FAILED: _spec(
            409,
            action=ErrorAction.RETRY,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.LICENSE_REQUIRED: _spec(
            412,
            action=ErrorAction.ACCEPT_LICENSE,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.PROFILE_UNCALIBRATED: _spec(
            412,
            action=ErrorAction.CALIBRATE,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.PROFILE_INVALIDATED: _spec(
            412,
            action=ErrorAction.CALIBRATE,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.INSUFFICIENT_RESOURCES: _spec(
            412,
            action=ErrorAction.CHOOSE_MODEL,
            params=_RESOURCE_PARAMS | _IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.NOT_INSTALLED: _spec(
            412,
            action=ErrorAction.INSTALL,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.MODEL_INVALID: _spec(
            412,
            action=ErrorAction.REPAIR,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.REQUIRED: _spec(
            412,
            action=ErrorAction.OPEN_SETTINGS,
        ),
        LocalLLMErrorCode.RUNTIME_CPU_UNSUPPORTED: _spec(
            412,
            action=ErrorAction.CHOOSE_MODEL,
            params=_RESOURCE_PARAMS | _IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.PLATFORM_SANDBOX_UNSUPPORTED: _spec(
            412,
            action=ErrorAction.REPAIR,
            params=frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.RELEASE_POLICY_BLOCKED: _spec(
            412,
            action=ErrorAction.REPAIR,
            params=_IDENTITY_PARAMS | frozenset({"policy_epoch", "reason_code"}),
        ),
        LocalLLMErrorCode.LEGACY_SNAPSHOT_UNRESOLVED: _spec(
            412,
            action=ErrorAction.RECREATE_TASK,
            params=frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.CREDENTIALS_REQUIRED: _spec(
            412,
            action=ErrorAction.OPEN_SETTINGS,
        ),
        LocalLLMErrorCode.DOWNLOAD_FAILED: _spec(
            502,
            retryable=True,
            action=ErrorAction.RETRY,
            params=_FLOW_PARAMS | _IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.DISK_SPACE_INSUFFICIENT: _spec(
            507,
            action=ErrorAction.FREE_SPACE,
            params=_RESOURCE_PARAMS,
        ),
        LocalLLMErrorCode.NOT_READY: _spec(
            503,
            retryable=True,
            action=ErrorAction.WAIT,
            params=_FLOW_PARAMS | _IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.START_FAILED: _spec(
            503,
            retryable=True,
            action=ErrorAction.RESTART_SERVICE,
            params=_FLOW_PARAMS | _IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.DRAIN_TIMEOUT: _spec(
            503,
            retryable=True,
            action=ErrorAction.WAIT,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.STOP_FAILED: _spec(
            503,
            retryable=True,
            action=ErrorAction.REPAIR,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.CRASH_LOOP: _spec(
            503,
            action=ErrorAction.REPAIR,
            params=_FLOW_PARAMS | _IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.PROCESS_OWNERSHIP_UNRESOLVED: _spec(
            503,
            action=ErrorAction.REPAIR,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.OPERATION_INTERRUPTED: _spec(
            503,
            retryable=True,
            action=ErrorAction.RETRY,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.SWITCH_FAILED_ROLLED_BACK: _spec(
            503,
            retryable=True,
            action=ErrorAction.RETRY,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.SWITCH_FAILED_ROLLBACK_FAILED: _spec(
            503,
            action=ErrorAction.REPAIR,
            params=_IDENTITY_PARAMS,
        ),
        LocalLLMErrorCode.CALIBRATION_UNSTABLE: _spec(
            503,
            retryable=True,
            action=ErrorAction.RETRY,
            params=_IDENTITY_PARAMS | frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.CALIBRATION_UNSUPPORTED: _spec(
            503,
            action=ErrorAction.CHOOSE_MODEL,
            params=_IDENTITY_PARAMS | frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.REGISTRY_INVALID: _spec(
            500,
            action=ErrorAction.REPAIR,
            params=frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.STATE_INVARIANT: _spec(
            500,
            action=ErrorAction.REPAIR,
            params=_FLOW_PARAMS,
        ),
        LocalLLMErrorCode.STORAGE_INVALID: _spec(
            500,
            action=ErrorAction.REPAIR,
            params=frozenset({"reason_code"}),
        ),
        LocalLLMErrorCode.CLEANUP_FAILED: _spec(
            500,
            action=ErrorAction.REPAIR,
            params=_FLOW_PARAMS,
        ),
    },
)


StableParamValue: TypeAlias = str | int | bool


class StableErrorV1(ContractModel):
    schema_version: Literal[1]
    code: LocalLLMErrorCode
    stage: ErrorStage
    retryable: bool
    action: ErrorAction
    params: dict[str, StableParamValue]

    @model_validator(mode="after")
    def _matches_error_registry(self) -> Self:
        spec = ERROR_SPECS[self.code]
        if self.retryable != spec.retryable or self.action != spec.action:
            raise ValueError("error retryable/action 与稳定错误表不一致")
        if not set(self.params).issubset(spec.allowed_params):
            raise ValueError("error params 超出稳定错误 allowlist")
        for key, value in self.params.items():
            if isinstance(value, str) and not _SAFE_PARAM_STRING.fullmatch(value):
                raise ValueError(f"error param {key} 不是稳定标识")
        return self


def make_stable_error(
    code: LocalLLMErrorCode,
    *,
    stage: ErrorStage,
    params: Mapping[str, StableParamValue] | None = None,
) -> StableErrorV1:
    """从唯一 registry 派生 retryable/action，调用方不能自行选择。"""
    spec = ERROR_SPECS[code]
    return StableErrorV1(
        schema_version=1,
        code=code,
        stage=stage,
        retryable=spec.retryable,
        action=spec.action,
        params=dict(params or {}),
    )


class ContractDecisionError(RuntimeError):
    """纯契约判定失败；只携带结构化稳定错误。"""

    def __init__(self, error: StableErrorV1) -> None:
        super().__init__(error.code.value)
        self.error = error


class ProgressUnit(StrEnum):
    BYTES = "bytes"
    CANDIDATES = "candidates"
    STEPS = "steps"


class OperationProgressV1(ContractModel):
    schema_version: Literal[1]
    completed: NonNegativeInt
    total: PositiveInt
    unit: ProgressUnit

    @model_validator(mode="after")
    def _completed_not_over_total(self) -> Self:
        if self.completed > self.total:
            raise ValueError("operation progress completed 超过 total")
        return self


class ControlRecordV1(ContractModel):
    schema_version: Literal[1]
    singleton_id: Literal["managed-local-llm"]
    control_epoch: NonNegativeInt
    verified_release_id: SafeIdentifier
    catalog_digest: Sha256Hex
    blocklist_digest: Sha256Hex
    policy_epoch: NonNegativeInt
    state: ControlState
    committed_artifact_id: Sha256Hex | None
    committed_calibration_id: OpaqueIdentifier | None
    inference_identity_fingerprint: Sha256Hex | None
    active_generation_id: OpaqueIdentifier | None
    transition_operation_id: OpaqueIdentifier | None
    selection_revision: NonNegativeInt
    desired_service_state: DesiredServiceState
    last_error: StableErrorV1 | None

    @model_validator(mode="after")
    def _selection_is_atomic(self) -> Self:
        selection = (
            self.committed_artifact_id,
            self.committed_calibration_id,
            self.inference_identity_fingerprint,
        )
        if any(item is None for item in selection) and any(
            item is not None for item in selection
        ):
            raise ValueError("committed selection 必须全空或完整")
        if self.active_generation_id is not None and selection[0] is None:
            raise ValueError("active generation 必须绑定 committed selection")
        if self.state is ControlState.STABLE and self.transition_operation_id:
            raise ValueError("stable control 不得保留 transition operation")
        if (
            self.state is not ControlState.STABLE
            and self.transition_operation_id is None
        ):
            raise ValueError("非 stable control 必须绑定 transition operation")
        if self.state is ControlState.FAILED and self.last_error is None:
            raise ValueError("failed control 必须有稳定错误")
        return self


class BlobRecordV1(ContractModel):
    schema_version: Literal[1]
    blob_digest: Sha256Hex
    size_bytes: PositiveInt
    content_relative_id: SafeIdentifier
    state: PublishedEntityState
    verified_unix_ms: UnixMillis


class ArtifactRecordV1(ContractModel):
    schema_version: Literal[1]
    logical_artifact_id: Sha256Hex
    model_id: SafeIdentifier
    revision: SafeIdentifier
    catalog_digest: Sha256Hex
    quality_contract_digest: Sha256Hex
    license_digest: Sha256Hex
    semantic_certification_digest: Sha256Hex
    allocation_certification_digests: tuple[Sha256Hex, ...]
    blob_digest: Sha256Hex
    state: PublishedEntityState
    verified_unix_ms: UnixMillis

    @field_validator("allocation_certification_digests")
    @classmethod
    def _sorted_allocations(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("artifact 至少绑定一个 allocation")
        return _sorted_unique_strings(value, label="artifact allocations")


class OperationRecordV1(ContractModel):
    schema_version: Literal[1]
    operation_id: OpaqueIdentifier
    kind: OperationKind
    state: OperationState
    phase: OperationPhase
    target_identity: Sha256Hex | SafeIdentifier | None
    progress: OperationProgressV1 | None
    pause_requested: bool
    cancel_requested: bool
    owner_instance_id: OpaqueIdentifier | None
    attempt: NonNegativeInt
    heartbeat_unix_ms: UnixMillis | None
    error: StableErrorV1 | None
    created_unix_ms: UnixMillis
    updated_unix_ms: UnixMillis

    @model_validator(mode="after")
    def _state_shape(self) -> Self:
        if self.updated_unix_ms < self.created_unix_ms:
            raise ValueError("operation updated time 早于 created time")
        terminal = {
            OperationState.SUCCEEDED,
            OperationState.FAILED,
            OperationState.CANCELLED,
        }
        if self.state in terminal and self.phase is not OperationPhase.COMPLETE:
            raise ValueError("terminal operation phase 必须为 complete")
        error_states = {
            OperationState.CLEANUP_REQUIRED,
            OperationState.FAILED,
        }
        if self.state in error_states and self.error is None:
            raise ValueError("failed/cleanup_required operation 必须有稳定错误")
        if self.state not in error_states and self.error is not None:
            raise ValueError("只有 failed/cleanup_required operation 可持久化 error")
        if self.state in terminal and self.owner_instance_id is not None:
            raise ValueError("terminal operation 不得保留 worker owner")
        return self


class MutationTarget(StrEnum):
    OPERATIONS = "operations"
    OPERATION_ACTIONS = "operation_actions"
    IMPORTS = "imports"
    CALIBRATION_ACTIONS = "calibration_actions"
    SELECTION = "selection"
    SERVICE_ACTIONS = "service_actions"


class IdempotencyRecordV1(ContractModel):
    schema_version: Literal[1]
    client_scope: SafeIdentifier
    idempotency_key_digest: Sha256Hex
    http_method: Literal["POST"]
    target: MutationTarget
    action: SafeIdentifier
    canonical_request_digest: Sha256Hex
    parent_operation_id: OpaqueIdentifier | None
    result_operation_id: OpaqueIdentifier
    response_digest: Sha256Hex
    created_unix_ms: UnixMillis


class UploadAttemptRecordV1(ContractModel):
    schema_version: Literal[1]
    import_operation_id: OpaqueIdentifier
    attempt_revision: PositiveInt
    creation_ledger_digest: Sha256Hex
    token_digest: Sha256Hex
    state: UploadAttemptState
    expires_unix_ms: UnixMillis
    content_length: PositiveInt
    created_unix_ms: UnixMillis
    updated_unix_ms: UnixMillis

    @model_validator(mode="after")
    def _time_order(self) -> Self:
        if (
            self.updated_unix_ms < self.created_unix_ms
            or self.expires_unix_ms <= self.created_unix_ms
        ):
            raise ValueError("upload attempt 时间顺序无效")
        return self


class ResourceKind(StrEnum):
    CACHE_SCRATCH = "cache_scratch"
    NETWORK_PRODUCER = "network_producer"
    MODEL_STAGING = "model_staging"
    TRASH = "trash"
    GENERATION_CGROUP = "generation_cgroup"
    GENERATION_HANDLE = "generation_handle"
    RUNTIME_DIRECTORY = "runtime_directory"
    UDS = "uds"
    API_KEY = "api_key"
    DIRFD = "dirfd"
    TRANSPORT_SESSION = "transport_session"
    DRAIN_OBLIGATION = "drain_obligation"
    PROCESS_GROUP = "process_group"


class OwnerKind(StrEnum):
    OPERATION = "operation"
    GENERATION = "generation"


class OwnedResourceRecordV1(ContractModel):
    schema_version: Literal[1]
    resource_id: OpaqueIdentifier
    kind: ResourceKind
    owner_kind: OwnerKind
    owner_id: OpaqueIdentifier
    state: OwnedResourceState
    acquired_unix_ms: UnixMillis
    updated_unix_ms: UnixMillis

    @model_validator(mode="after")
    def _time_order(self) -> Self:
        if self.updated_unix_ms < self.acquired_unix_ms:
            raise ValueError("owned resource 时间顺序无效")
        return self


class LeaseResourceKind(StrEnum):
    ARTIFACT = "artifact"
    SERVICE = "service"
    GENERATION = "generation"
    EGRESS_POLICY = "egress_policy"
    PROCESSING_ADMISSION = "processing_admission"


class LeaseOwnerKind(StrEnum):
    OPERATION = "operation"
    TASK = "task"


class LeaseRecordV1(ContractModel):
    schema_version: Literal[1]
    lease_id: OpaqueIdentifier
    resource_kind: LeaseResourceKind
    resource_id: Sha256Hex | OpaqueIdentifier | SafeIdentifier
    mode: LeaseMode
    owner_kind: LeaseOwnerKind
    owner_id: OpaqueIdentifier
    state: LeaseState
    resolved_snapshot_digest: Sha256Hex | None
    generation_id: OpaqueIdentifier | None
    selection_revision: NonNegativeInt | None
    policy_epoch: NonNegativeInt | None
    created_unix_ms: UnixMillis
    updated_unix_ms: UnixMillis

    @model_validator(mode="after")
    def _task_binding(self) -> Self:
        if self.updated_unix_ms < self.created_unix_ms:
            raise ValueError("lease 时间顺序无效")
        task_binding = (
            self.resolved_snapshot_digest,
            self.selection_revision,
            self.policy_epoch,
        )
        if self.owner_kind is LeaseOwnerKind.TASK:
            if any(item is None for item in task_binding):
                raise ValueError("task lease 必须绑定 snapshot/revision/policy")
        elif any(item is not None for item in task_binding):
            raise ValueError("operation lease 不得携带 task binding")
        if self.resource_kind is LeaseResourceKind.GENERATION:
            if self.generation_id is None or self.generation_id != self.resource_id:
                raise ValueError("generation lease resource/generation 不一致")
        elif self.generation_id is not None:
            raise ValueError("非 generation lease 不得携带 generation_id")
        return self


class GenerationRecordV1(ContractModel):
    schema_version: Literal[1]
    generation_id: OpaqueIdentifier
    sequence: PositiveInt
    owner_instance_id: OpaqueIdentifier | None
    artifact_id: Sha256Hex
    calibration_id: OpaqueIdentifier
    inference_identity_fingerprint: Sha256Hex
    slots: PositiveInt
    state: GenerationState
    task_admission_open: bool
    request_acceptance_open: bool
    ownership_unresolved: bool
    created_unix_ms: UnixMillis
    updated_unix_ms: UnixMillis
    error: StableErrorV1 | None

    @model_validator(mode="after")
    def _gates_match_state(self) -> Self:
        if self.updated_unix_ms < self.created_unix_ms:
            raise ValueError("generation 时间顺序无效")
        expected_gates = {
            GenerationState.PROVISIONING: (False, False),
            GenerationState.VALIDATING: (False, False),
            GenerationState.READY: (True, True),
            GenerationState.DRAINING: (False, True),
            GenerationState.STOPPING: (False, False),
            GenerationState.STOPPED: (False, False),
            GenerationState.FAILED: (False, False),
        }
        if (
            self.task_admission_open,
            self.request_acceptance_open,
        ) != expected_gates[self.state]:
            raise ValueError("generation gates 与 state 不一致")
        if self.state is GenerationState.STOPPED:
            if self.ownership_unresolved or self.owner_instance_id is not None:
                raise ValueError("stopped generation 必须完成 ownership 收口")
        if self.state is GenerationState.FAILED and self.error is None:
            raise ValueError("failed generation 必须有稳定错误")
        if self.state is not GenerationState.FAILED and self.error is not None:
            raise ValueError("只有 failed generation 可持久化 error")
        return self


class AllocationSnapshotV1(ContractModel):
    schema_version: Literal[1]
    threads: PositiveInt
    batch_threads: PositiveInt
    batch: PositiveInt
    ubatch: PositiveInt
    slots: PositiveInt
    cpuset: tuple[NonNegativeInt, ...]
    memory_budget_bytes: PositiveInt

    @field_validator("cpuset")
    @classmethod
    def _sorted_cpuset(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if (
            not value
            or value != tuple(sorted(value))
            or len(value)
            != len(
                set(value),
            )
        ):
            raise ValueError("cpuset 必须排序且不重复")
        return value

    @model_validator(mode="after")
    def _batch_bounds(self) -> Self:
        if self.ubatch > self.batch:
            raise ValueError("allocation ubatch 不得大于 batch")
        return self


class CalibrationMetricsV1(ContractModel):
    schema_version: Literal[1]
    startup_millis: PositiveInt
    p95_request_millis: PositiveInt
    peak_rss_bytes: PositiveInt
    tokens_per_second_millis: PositiveInt
    error_count: NonNegativeInt
    sample_count: PositiveInt


class CalibrationRecordV1(ContractModel):
    schema_version: Literal[1]
    calibration_id: OpaqueIdentifier
    revision: PositiveInt
    hardware_digest: Sha256Hex
    artifact_id: Sha256Hex
    runtime_build_digest: Sha256Hex
    semantic_certification_digest: Sha256Hex
    suite_digest: Sha256Hex
    selector_version: SafeIdentifier
    selector_digest: Sha256Hex
    allocation_certification_digest: Sha256Hex
    candidate_id: SafeIdentifier
    allocation: AllocationSnapshotV1
    allocation_digest: Sha256Hex
    state: CalibrationState
    metrics: CalibrationMetricsV1
    confirmed_unix_ms: UnixMillis | None
    created_unix_ms: UnixMillis

    @model_validator(mode="after")
    def _state_and_digest(self) -> Self:
        expected = canonical_digest(
            "managed-local-llm/allocation-snapshot/v1",
            self.allocation,
        )
        if self.allocation_digest != expected:
            raise ValueError("calibration allocation digest 不匹配")
        if self.state is CalibrationState.CONFIRMED:
            if self.confirmed_unix_ms is None:
                raise ValueError("confirmed calibration 缺 confirmed time")
        elif (
            self.state is CalibrationState.STAGED and self.confirmed_unix_ms is not None
        ):
            raise ValueError("staged calibration 不得有 confirmed time")
        if (
            self.confirmed_unix_ms is not None
            and self.confirmed_unix_ms < self.created_unix_ms
        ):
            raise ValueError("calibration confirmed time 早于 created time")
        return self


class LicenseAcceptanceRecordV1(ContractModel):
    schema_version: Literal[1]
    model_id: SafeIdentifier
    license_digest: Sha256Hex
    catalog_digest: Sha256Hex
    accepted_unix_ms: UnixMillis
    ui_text_version: SafeIdentifier


class ReleasePolicyRecordV1(ContractModel):
    schema_version: Literal[1]
    policy_epoch: NonNegativeInt
    verified_release_id: SafeIdentifier
    catalog_digest: Sha256Hex
    blocklist_digest: Sha256Hex
    manifest_digest: Sha256Hex
    applied_unix_ms: UnixMillis


class RegistrySnapshotV1(ContractModel):
    """D0 registry schema 的可移植快照；production SQLite 必须等价投影。"""

    schema_version: Literal[1]
    control: ControlRecordV1
    blobs: tuple[BlobRecordV1, ...]
    artifacts: tuple[ArtifactRecordV1, ...]
    operations: tuple[OperationRecordV1, ...]
    idempotency_requests: tuple[IdempotencyRecordV1, ...]
    upload_attempts: tuple[UploadAttemptRecordV1, ...]
    owned_resources: tuple[OwnedResourceRecordV1, ...]
    leases: tuple[LeaseRecordV1, ...]
    generations: tuple[GenerationRecordV1, ...]
    calibrations: tuple[CalibrationRecordV1, ...]
    license_acceptances: tuple[LicenseAcceptanceRecordV1, ...]
    release_policies: tuple[ReleasePolicyRecordV1, ...]

    @model_validator(mode="after")
    def _registry_invariants(self) -> Self:  # noqa: C901
        ordered = (
            (self.blobs, ("blob_digest",), "blobs"),
            (self.artifacts, ("logical_artifact_id",), "artifacts"),
            (self.operations, ("operation_id",), "operations"),
            (
                self.idempotency_requests,
                ("client_scope", "idempotency_key_digest"),
                "idempotency requests",
            ),
            (
                self.upload_attempts,
                ("import_operation_id", "attempt_revision"),
                "upload attempts",
            ),
            (self.owned_resources, ("resource_id",), "owned resources"),
            (self.leases, ("lease_id",), "leases"),
            (self.generations, ("sequence", "generation_id"), "generations"),
            (
                self.calibrations,
                ("calibration_id", "revision"),
                "calibrations",
            ),
            (
                self.license_acceptances,
                ("model_id", "license_digest", "catalog_digest"),
                "license acceptances",
            ),
            (self.release_policies, ("policy_epoch",), "release policies"),
        )
        for values, keys, label in ordered:
            _sorted_unique_models(values, keys=keys, label=label)

        blob_ids = {item.blob_digest for item in self.blobs}
        artifacts = {item.logical_artifact_id: item for item in self.artifacts}
        operations = {item.operation_id: item for item in self.operations}
        generations = {item.generation_id: item for item in self.generations}
        calibrations = {item.calibration_id: item for item in self.calibrations}

        if any(item.blob_digest not in blob_ids for item in self.artifacts):
            raise ValueError("artifact blob FK 缺失")
        if any(
            item.artifact_id not in artifacts or item.calibration_id not in calibrations
            for item in self.generations
        ):
            raise ValueError("generation artifact/calibration FK 缺失")
        if any(item.artifact_id not in artifacts for item in self.calibrations):
            raise ValueError("calibration artifact FK 缺失")
        if any(
            item.result_operation_id not in operations
            or (
                item.parent_operation_id is not None
                and item.parent_operation_id not in operations
            )
            for item in self.idempotency_requests
        ):
            raise ValueError("idempotency operation FK 缺失")
        if any(
            item.import_operation_id not in operations
            or operations[item.import_operation_id].kind is not OperationKind.IMPORT
            for item in self.upload_attempts
        ):
            raise ValueError("upload attempt 未绑定 import operation")

        for resource in self.owned_resources:
            if resource.owner_kind is OwnerKind.OPERATION:
                owner = operations.get(resource.owner_id)
                if owner is None:
                    raise ValueError("owned resource operation owner 缺失")
                if (
                    owner.state
                    in {
                        OperationState.SUCCEEDED,
                        OperationState.FAILED,
                        OperationState.CANCELLED,
                    }
                    and resource.state is not OwnedResourceState.RELEASED
                ):
                    raise ValueError("terminal operation 仍有未释放资源")
            else:
                generation = generations.get(resource.owner_id)
                if generation is None:
                    raise ValueError("owned resource generation owner 缺失")
                if (
                    generation.state is GenerationState.STOPPED
                    and resource.state is not OwnedResourceState.RELEASED
                ):
                    raise ValueError("stopped generation 仍有未释放资源")

        for lease in self.leases:
            if (
                lease.owner_kind is LeaseOwnerKind.OPERATION
                and lease.owner_id not in operations
            ):
                raise ValueError("operation lease owner 缺失")
            if (
                lease.generation_id is not None
                and lease.generation_id not in generations
            ):
                raise ValueError("lease generation FK 缺失")

        control = self.control
        if (
            control.transition_operation_id is not None
            and control.transition_operation_id not in operations
        ):
            raise ValueError("control transition operation FK 缺失")
        if control.committed_artifact_id is not None:
            artifact = artifacts.get(control.committed_artifact_id)
            calibration = calibrations.get(
                cast(str, control.committed_calibration_id),
            )
            if artifact is None or calibration is None:
                raise ValueError("control committed selection FK 缺失")
            if calibration.state is not CalibrationState.CONFIRMED:
                raise ValueError("control 只能选择 confirmed calibration")
            if calibration.artifact_id != artifact.logical_artifact_id:
                raise ValueError("control artifact/calibration 不一致")
        if control.active_generation_id is not None:
            generation = generations.get(control.active_generation_id)
            if generation is None:
                raise ValueError("control active generation FK 缺失")
            if generation.artifact_id != control.committed_artifact_id:
                raise ValueError("active generation 与 committed artifact 不一致")
            if generation.calibration_id != control.committed_calibration_id:
                raise ValueError("active generation 与 committed calibration 不一致")
            if (
                generation.inference_identity_fingerprint
                != control.inference_identity_fingerprint
            ):
                raise ValueError("active generation fingerprint 不一致")
            if control.desired_service_state is DesiredServiceState.STOPPED:
                raise ValueError("desired stopped 不得保留 active generation")
            if (
                control.state is ControlState.STABLE
                and generation.state is not GenerationState.READY
            ):
                raise ValueError("stable control 的 active generation 必须 ready")
        elif (
            control.state is ControlState.STABLE
            and control.desired_service_state is DesiredServiceState.RUNNING
        ):
            raise ValueError("stable desired running 必须有 active generation")

        matching_policies = [
            item
            for item in self.release_policies
            if item.policy_epoch == control.policy_epoch
        ]
        if len(matching_policies) != 1:
            raise ValueError("control 必须绑定唯一 release policy epoch")
        policy = matching_policies[0]
        if (
            policy.verified_release_id != control.verified_release_id
            or policy.catalog_digest != control.catalog_digest
            or policy.blocklist_digest != control.blocklist_digest
        ):
            raise ValueError("control 与 release policy 不一致")
        return self


class TransitionLayer(StrEnum):
    PUBLISHED_ENTITY = "published_entity"
    OPERATION = "operation"
    CONTROL = "control"
    GENERATION = "generation"
    CALIBRATION = "calibration"
    OWNED_RESOURCE = "owned_resource"
    LEASE = "lease"
    UPLOAD_ATTEMPT = "upload_attempt"


STATE_TRANSITIONS: Mapping[
    TransitionLayer,
    Mapping[str, tuple[str, ...]],
] = MappingProxyType(
    {
        TransitionLayer.PUBLISHED_ENTITY: MappingProxyType(
            {
                "ready": ("deleting", "invalid"),
                "invalid": ("deleting", "ready"),
                "deleting": (),
            },
        ),
        TransitionLayer.OPERATION: MappingProxyType(
            {
                "pending": (
                    "cancelled",
                    "cleanup_required",
                    "failed",
                    "running",
                ),
                "running": (
                    "cancelled",
                    "cleanup_required",
                    "failed",
                    "paused",
                    "succeeded",
                ),
                "paused": (
                    "cancelled",
                    "cleanup_required",
                    "failed",
                    "running",
                ),
                "cleanup_required": ("cancelled", "failed", "succeeded"),
                "succeeded": (),
                "failed": (),
                "cancelled": (),
            },
        ),
        TransitionLayer.CONTROL: MappingProxyType(
            {
                "stable": (
                    "calibrating",
                    "failed",
                    "starting",
                    "stopping",
                    "switching",
                ),
                "starting": ("failed", "stable", "stopping"),
                "switching": ("failed", "stable", "stopping"),
                "calibrating": ("failed", "stable", "stopping"),
                "stopping": ("failed", "stable"),
                "failed": ("starting", "stable", "stopping", "switching"),
            },
        ),
        TransitionLayer.GENERATION: MappingProxyType(
            {
                "provisioning": ("failed", "stopping", "validating"),
                "validating": ("failed", "ready", "stopping"),
                "ready": ("draining", "failed", "stopping"),
                "draining": ("failed", "stopping"),
                "stopping": ("failed", "stopped"),
                "failed": ("stopping", "stopped"),
                "stopped": (),
            },
        ),
        TransitionLayer.CALIBRATION: MappingProxyType(
            {
                "staged": ("confirmed", "invalid"),
                "confirmed": ("invalid",),
                "invalid": (),
            },
        ),
        TransitionLayer.OWNED_RESOURCE: MappingProxyType(
            {
                "owned": ("releasing",),
                "releasing": ("released",),
                "released": (),
            },
        ),
        TransitionLayer.LEASE: MappingProxyType(
            {
                "reserved": ("active", "released"),
                "active": ("released",),
                "released": (),
            },
        ),
        TransitionLayer.UPLOAD_ATTEMPT: MappingProxyType(
            {
                "issued": ("consuming", "invalid"),
                "consuming": ("consumed", "invalid"),
                "consumed": (),
                "invalid": (),
            },
        ),
    },
)


def assert_state_transition(
    layer: TransitionLayer,
    before: str,
    after: str,
) -> None:
    """校验唯一迁移图；非法迁移只返回稳定 invariant 错误。"""
    allowed = STATE_TRANSITIONS[layer].get(before)
    if allowed is None or after not in allowed:
        raise ContractDecisionError(
            make_stable_error(
                LocalLLMErrorCode.STATE_INVARIANT,
                stage=ErrorStage.REGISTRY,
                params={"phase": f"{layer.value}:{before}:{after}"},
            ),
        )


class IdempotencyDecision(StrEnum):
    REPLAY = "replay"
    CREATE = "create"


def decide_idempotency(
    existing: IdempotencyRecordV1 | None,
    *,
    target: MutationTarget,
    action: str,
    canonical_request_digest: str,
) -> IdempotencyDecision:
    """相同 key 的唯一 replay/mismatch 判定。"""
    if existing is None:
        return IdempotencyDecision.CREATE
    if (
        existing.http_method == "POST"
        and existing.target is target
        and existing.action == action
        and existing.canonical_request_digest == canonical_request_digest
    ):
        return IdempotencyDecision.REPLAY
    raise ContractDecisionError(
        make_stable_error(
            LocalLLMErrorCode.IDEMPOTENCY_MISMATCH,
            stage=ErrorStage.REQUEST,
        ),
    )


def assert_expected_revision(
    *,
    expected: int,
    current: int,
    calibration: bool = False,
) -> None:
    """selection/calibration CAS mismatch 的唯一 params 形态。"""
    if expected == current:
        return
    code = (
        LocalLLMErrorCode.CALIBRATION_REVISION_MISMATCH
        if calibration
        else LocalLLMErrorCode.SELECTION_REVISION_MISMATCH
    )
    raise ContractDecisionError(
        make_stable_error(
            code,
            stage=(ErrorStage.CALIBRATION if calibration else ErrorStage.SELECTION),
            params={"expected_revision": expected, "current_revision": current},
        ),
    )


class MainTaskState(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SagaOutcome(StrEnum):
    PROMOTE = "promote"
    RELEASE = "release"
    RETAIN = "retain"
    INVARIANT_ERROR = "invariant_error"


class TaskLeaseReservationV1(ContractModel):
    schema_version: Literal[1]
    lease_id: OpaqueIdentifier
    state: Literal["reserved", "active"]
    task_id: OpaqueIdentifier
    resolved_snapshot_digest: Sha256Hex
    generation_id: OpaqueIdentifier | None
    selection_revision: NonNegativeInt
    policy_epoch: NonNegativeInt


class MainTaskBindingV1(ContractModel):
    schema_version: Literal[1]
    task_id: OpaqueIdentifier
    resolved_snapshot_digest: Sha256Hex
    state: MainTaskState


class ReservationSagaObservationV1(ContractModel):
    schema_version: Literal[1]
    reservation: TaskLeaseReservationV1
    task: MainTaskBindingV1 | None


def reconcile_reservation_saga(
    observation: ReservationSagaObservationV1,
) -> SagaOutcome:
    """跨 DB 对账的四值线性化谓词。"""
    reservation = observation.reservation
    task = observation.task
    if task is None:
        return (
            SagaOutcome.RELEASE
            if reservation.state == "reserved"
            else SagaOutcome.INVARIANT_ERROR
        )
    exact = (
        task.task_id == reservation.task_id
        and task.resolved_snapshot_digest == reservation.resolved_snapshot_digest
    )
    nonterminal = task.state in {
        MainTaskState.PENDING,
        MainTaskState.PROCESSING,
    }
    if not exact or not nonterminal:
        return SagaOutcome.INVARIANT_ERROR
    return (
        SagaOutcome.PROMOTE if reservation.state == "reserved" else SagaOutcome.RETAIN
    )


class LegacySchemaVersion(StrEnum):
    CONFIG_V1 = "task-llm-config-v1"
    CONFIG_V2 = "task-llm-config-v2"
    CONFIG_V3 = "task-llm-config-v3"
    CONFIG_V4 = "task-llm-config-v4"
    CONFIG_V5 = "task-llm-config-v5"
    CONFIG_V6 = "task-llm-config-v6"
    CONFIG_V7 = "task-llm-config-v7"


LegacyScalar: TypeAlias = None | bool | int | str | Decimal


@dataclass(frozen=True, slots=True)
class LegacyDefaultTable:
    version: LegacySchemaVersion
    defaults: Mapping[str, LegacyScalar]


_LEGACY_V1_DEFAULTS: dict[str, LegacyScalar] = {
    "provider": "cloud",
    "model": "",
    "api_base": "",
    "api_key": "",
    "max_chars_per_segment": 8000,
    "segment_overlap_lines": 5,
    "max_retries": 2,
    "timeout": 600,
    "enable_final_refine": True,
    "enable_gap_fill": True,
    "truncation_ratio_threshold": Decimal("0.3"),
    "truncation_min_input_lines": 20,
}
_LEGACY_V2_DEFAULTS = {**_LEGACY_V1_DEFAULTS, "max_concurrent_requests": 3}
_LEGACY_V3_DEFAULTS = {**_LEGACY_V2_DEFAULTS, "enable_cache": True}
_LEGACY_V4_DEFAULTS = {
    **_LEGACY_V3_DEFAULTS,
    "final_refine_chunks": 3,
    "final_refine_min_chars": 20000,
    "enable_prediction": False,
}
_LEGACY_V5_DEFAULTS = {
    **_LEGACY_V4_DEFAULTS,
    "timeout": 60,
    "timeout_per_1k_chars_s": Decimal("3.0"),
    "timeout_max_s": 180,
}
_LEGACY_V6_DEFAULTS = {
    **_LEGACY_V5_DEFAULTS,
    "code_refine_mode": "refine",
}
_LEGACY_V7_DEFAULTS = {**_LEGACY_V6_DEFAULTS, "enable_refine": True}

LEGACY_DEFAULT_TABLES: Mapping[LegacySchemaVersion, LegacyDefaultTable] = (
    MappingProxyType(
        {
            LegacySchemaVersion.CONFIG_V1: LegacyDefaultTable(
                LegacySchemaVersion.CONFIG_V1,
                MappingProxyType(_LEGACY_V1_DEFAULTS),
            ),
            LegacySchemaVersion.CONFIG_V2: LegacyDefaultTable(
                LegacySchemaVersion.CONFIG_V2,
                MappingProxyType(_LEGACY_V2_DEFAULTS),
            ),
            LegacySchemaVersion.CONFIG_V3: LegacyDefaultTable(
                LegacySchemaVersion.CONFIG_V3,
                MappingProxyType(_LEGACY_V3_DEFAULTS),
            ),
            LegacySchemaVersion.CONFIG_V4: LegacyDefaultTable(
                LegacySchemaVersion.CONFIG_V4,
                MappingProxyType(_LEGACY_V4_DEFAULTS),
            ),
            LegacySchemaVersion.CONFIG_V5: LegacyDefaultTable(
                LegacySchemaVersion.CONFIG_V5,
                MappingProxyType(_LEGACY_V5_DEFAULTS),
            ),
            LegacySchemaVersion.CONFIG_V6: LegacyDefaultTable(
                LegacySchemaVersion.CONFIG_V6,
                MappingProxyType(_LEGACY_V6_DEFAULTS),
            ),
            LegacySchemaVersion.CONFIG_V7: LegacyDefaultTable(
                LegacySchemaVersion.CONFIG_V7,
                MappingProxyType(_LEGACY_V7_DEFAULTS),
            ),
        },
    )
)


class LegacyEffectiveConfigV1(ContractModel):
    schema_version: Literal[1]
    provider: Literal["cloud", "local"]
    model: str
    api_base: str
    credential_present: bool
    max_chars_per_segment: PositiveInt
    segment_overlap_lines: NonNegativeInt
    max_retries: NonNegativeInt
    timeout_millis: PositiveInt
    timeout_per_1k_chars_millis: NonNegativeInt | None
    timeout_max_millis: PositiveInt | None
    enable_refine: bool | None
    enable_final_refine: bool
    final_refine_chunks: PositiveInt | None
    final_refine_min_chars: PositiveInt | None
    enable_prediction: bool | None
    enable_gap_fill: bool
    truncation_ratio_millionths: Annotated[
        int,
        Field(ge=0, le=1_000_000),
    ]
    truncation_min_input_lines: NonNegativeInt
    max_concurrent_requests: PositiveInt | None
    enable_cache: bool | None
    code_refine_mode: Literal["refine", "rewrite"] | None

    @model_validator(mode="after")
    def _timeout_shape(self) -> Self:
        if (self.timeout_per_1k_chars_millis is None) != (
            self.timeout_max_millis is None
        ):
            raise ValueError("legacy dynamic timeout 字段必须同时存在")
        return self


class LegacyResolvedSnapshotV1(ContractModel):
    schema_version: Literal[1]
    legacy_schema: Literal["legacy-v1"] = Field(alias="schema")
    mode: LegacyResolvedMode
    raw_json_digest: Sha256Hex
    historical_default_table_version: LegacySchemaVersion
    config: LegacyEffectiveConfigV1
    managed_identity: Literal[None] = None


def _legacy_error(reason_code: str) -> ContractDecisionError:
    return ContractDecisionError(
        make_stable_error(
            LocalLLMErrorCode.LEGACY_SNAPSHOT_UNRESOLVED,
            stage=ErrorStage.PIPELINE,
            params={"reason_code": reason_code},
        ),
    )


def _legacy_duplicate_members(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _legacy_error("json-duplicate-member")
        result[key] = value
    return result


def _legacy_reject_constant(_value: str) -> object:
    raise _legacy_error("json-nonstandard-number")


def _parse_legacy_raw(raw_json: bytes) -> dict[str, object]:
    if len(raw_json) > _MAX_LEGACY_JSON_BYTES:
        raise _legacy_error("json-too-large")
    if raw_json.startswith(b"\xef\xbb\xbf"):
        raise _legacy_error("json-bom")
    try:
        parsed = json.loads(
            raw_json.decode("utf-8", errors="strict"),
            object_pairs_hook=_legacy_duplicate_members,
            parse_float=Decimal,
            parse_constant=_legacy_reject_constant,
        )
    except ContractDecisionError:
        raise
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise _legacy_error("json-invalid") from exc
    if not isinstance(parsed, dict):
        raise _legacy_error("json-root-not-object")
    return cast(dict[str, object], parsed)


def _detect_legacy_schema(
    payload: Mapping[str, object],
    asserted: LegacySchemaVersion | None,
) -> LegacySchemaVersion:
    """只按完整历史字段集识别；仅允许 #37 清洗删除 api_key。"""
    payload_fields = set(payload)
    matches = tuple(
        version
        for version, table in LEGACY_DEFAULT_TABLES.items()
        if payload_fields == set(table.defaults)
        or payload_fields == set(table.defaults) - {"api_key"}
    )
    if len(matches) != 1:
        raise _legacy_error("schema-shape-unresolved")
    detected = matches[0]
    if asserted is not None and asserted is not detected:
        raise _legacy_error("schema-version-mismatch")
    return detected


def _legacy_bool(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise _legacy_error(f"field-{field}-invalid")
    return value


def _legacy_int(
    value: object,
    *,
    field: str,
    positive: bool = False,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _legacy_error(f"field-{field}-invalid")
    if value < (1 if positive else 0) or value > 2**63 - 1:
        raise _legacy_error(f"field-{field}-invalid")
    return value


def _legacy_string(value: object, *, field: str) -> str:
    if not isinstance(value, str) or len(value) > 4096:
        raise _legacy_error(f"field-{field}-invalid")
    try:
        canonical_json_bytes(value)
    except CanonicalContractError as exc:
        raise _legacy_error(f"field-{field}-invalid") from exc
    return value


def _legacy_scaled_decimal(
    value: object,
    *,
    field: str,
    scale: int,
    maximum: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise _legacy_error(f"field-{field}-invalid")
    decimal = Decimal(value)
    scaled = decimal * scale
    if scaled != scaled.to_integral_value():
        raise _legacy_error(f"field-{field}-precision")
    result = int(scaled)
    if result < 0 or result > maximum:
        raise _legacy_error(f"field-{field}-invalid")
    return result


def resolve_legacy_llm_snapshot(  # noqa: C901
    raw_json: bytes | None,
    *,
    historical_schema: LegacySchemaVersion | None,
) -> LegacyResolvedSnapshotV1:
    """仅凭原始 JSON + 明确历史表重建；任何不确定性稳定拒绝。"""
    if raw_json is None:
        raise _legacy_error("row-null")
    payload = _parse_legacy_raw(raw_json)
    detected_schema = _detect_legacy_schema(payload, historical_schema)
    table = LEGACY_DEFAULT_TABLES[detected_schema]
    effective: dict[str, object] = dict(table.defaults)
    effective.update(payload)

    provider = _legacy_string(effective["provider"], field="provider")
    if provider not in {"cloud", "local"}:
        raise _legacy_error("provider-unknown")
    model = _legacy_string(effective["model"], field="model")
    if _MODEL_NAME_PATTERN.fullmatch(model) is None:
        raise _legacy_error("model-unresolved")
    api_base = _legacy_string(effective["api_base"], field="api-base")
    api_key = _legacy_string(effective["api_key"], field="api-key")
    if provider == "local":
        if not api_base:
            raise _legacy_error("local-endpoint-unresolved")
        try:
            _validate_api_base(api_base, allow_http=True)
        except ValueError as exc:
            raise _legacy_error("local-endpoint-invalid") from exc
    elif api_base:
        try:
            _validate_api_base(api_base, allow_http=False)
        except ValueError as exc:
            raise _legacy_error("cloud-endpoint-invalid") from exc

    enable_refine_raw = effective.get("enable_refine")
    enable_refine = (
        _legacy_bool(enable_refine_raw, field="enable-refine")
        if enable_refine_raw is not None
        else None
    )
    mode = (
        LegacyResolvedMode.LEGACY_REFINE_DISABLED
        if enable_refine is False
        else (
            LegacyResolvedMode.EXTERNAL_LOCAL
            if provider == "local"
            else LegacyResolvedMode.CLOUD
        )
    )

    timeout_per_raw = effective.get("timeout_per_1k_chars_s")
    timeout_max_raw = effective.get("timeout_max_s")
    final_chunks_raw = effective.get("final_refine_chunks")
    final_min_raw = effective.get("final_refine_min_chars")
    prediction_raw = effective.get("enable_prediction")
    concurrency_raw = effective.get("max_concurrent_requests")
    cache_raw = effective.get("enable_cache")
    code_mode_raw = effective.get("code_refine_mode")
    code_mode: Literal["refine", "rewrite"] | None = None
    if code_mode_raw is not None:
        parsed_code_mode = _legacy_string(
            code_mode_raw,
            field="code-refine-mode",
        )
        if parsed_code_mode not in {"refine", "rewrite"}:
            raise _legacy_error("field-code-refine-mode-invalid")
        code_mode = cast(Literal["refine", "rewrite"], parsed_code_mode)

    config = LegacyEffectiveConfigV1(
        schema_version=1,
        provider=cast(Literal["cloud", "local"], provider),
        model=model,
        api_base=api_base,
        credential_present=bool(api_key),
        max_chars_per_segment=_legacy_int(
            effective["max_chars_per_segment"],
            field="max-chars-per-segment",
            positive=True,
        ),
        segment_overlap_lines=_legacy_int(
            effective["segment_overlap_lines"],
            field="segment-overlap-lines",
        ),
        max_retries=_legacy_int(
            effective["max_retries"],
            field="max-retries",
        ),
        timeout_millis=_legacy_int(
            effective["timeout"],
            field="timeout",
            positive=True,
        )
        * 1000,
        timeout_per_1k_chars_millis=(
            _legacy_scaled_decimal(
                timeout_per_raw,
                field="timeout-per-1k-chars-s",
                scale=1000,
                maximum=2**63 - 1,
            )
            if timeout_per_raw is not None
            else None
        ),
        timeout_max_millis=(
            _legacy_int(
                timeout_max_raw,
                field="timeout-max-s",
                positive=True,
            )
            * 1000
            if timeout_max_raw is not None
            else None
        ),
        enable_refine=enable_refine,
        enable_final_refine=_legacy_bool(
            effective["enable_final_refine"],
            field="enable-final-refine",
        ),
        final_refine_chunks=(
            _legacy_int(
                final_chunks_raw,
                field="final-refine-chunks",
                positive=True,
            )
            if final_chunks_raw is not None
            else None
        ),
        final_refine_min_chars=(
            _legacy_int(
                final_min_raw,
                field="final-refine-min-chars",
                positive=True,
            )
            if final_min_raw is not None
            else None
        ),
        enable_prediction=(
            _legacy_bool(prediction_raw, field="enable-prediction")
            if prediction_raw is not None
            else None
        ),
        enable_gap_fill=_legacy_bool(
            effective["enable_gap_fill"],
            field="enable-gap-fill",
        ),
        truncation_ratio_millionths=_legacy_scaled_decimal(
            effective["truncation_ratio_threshold"],
            field="truncation-ratio-threshold",
            scale=1_000_000,
            maximum=1_000_000,
        ),
        truncation_min_input_lines=_legacy_int(
            effective["truncation_min_input_lines"],
            field="truncation-min-input-lines",
        ),
        max_concurrent_requests=(
            _legacy_int(
                concurrency_raw,
                field="max-concurrent-requests",
                positive=True,
            )
            if concurrency_raw is not None
            else None
        ),
        enable_cache=(
            _legacy_bool(cache_raw, field="enable-cache")
            if cache_raw is not None
            else None
        ),
        code_refine_mode=code_mode,
    )
    return LegacyResolvedSnapshotV1.model_validate(
        {
            "schema_version": 1,
            "schema": "legacy-v1",
            "mode": mode,
            "raw_json_digest": exact_bytes_sha256(raw_json),
            "historical_default_table_version": detected_schema,
            "config": config,
            "managed_identity": None,
        },
    )


class InstallOperationRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["install"]
    catalog_digest: Sha256Hex
    model_id: SafeIdentifier
    revision: SafeIdentifier
    license_digest: Sha256Hex


class UpdateOperationRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["update"]
    catalog_digest: Sha256Hex
    model_id: SafeIdentifier
    revision: SafeIdentifier
    license_digest: Sha256Hex


class VerifyOperationRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["verify"]
    artifact_id: Sha256Hex


class CalibrateOperationRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["calibrate"]
    artifact_id: Sha256Hex
    expected_selection_revision: NonNegativeInt


class DeleteOperationRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["delete"]
    artifact_id: Sha256Hex
    expected_selection_revision: NonNegativeInt


OperationCreateRequestV1: TypeAlias = Annotated[
    InstallOperationRequestV1
    | UpdateOperationRequestV1
    | VerifyOperationRequestV1
    | CalibrateOperationRequestV1
    | DeleteOperationRequestV1,
    Field(discriminator="kind"),
]
OPERATION_CREATE_ADAPTER: TypeAdapter[OperationCreateRequestV1] = TypeAdapter(
    OperationCreateRequestV1,
)


class ImportCreateRequestV1(ContractModel):
    schema_version: Literal[1]
    catalog_digest: Sha256Hex
    model_id: SafeIdentifier
    revision: SafeIdentifier
    license_digest: Sha256Hex
    content_length: PositiveInt


class PauseOperationActionV1(ContractModel):
    schema_version: Literal[1]
    action: Literal["pause"]


class ResumeOperationActionV1(ContractModel):
    schema_version: Literal[1]
    action: Literal["resume"]


class CancelOperationActionV1(ContractModel):
    schema_version: Literal[1]
    action: Literal["cancel"]


class NewUploadAttemptActionV1(ContractModel):
    schema_version: Literal[1]
    action: Literal["new_upload_attempt"]
    expected_attempt_revision: PositiveInt


OperationActionRequestV1: TypeAlias = Annotated[
    PauseOperationActionV1
    | ResumeOperationActionV1
    | CancelOperationActionV1
    | NewUploadAttemptActionV1,
    Field(discriminator="action"),
]
OPERATION_ACTION_ADAPTER: TypeAdapter[OperationActionRequestV1] = TypeAdapter(
    OperationActionRequestV1,
)


class ConfirmCalibrationActionV1(ContractModel):
    schema_version: Literal[1]
    action: Literal["confirm"]
    expected_calibration_revision: PositiveInt
    expected_selection_revision: NonNegativeInt


class InvalidateCalibrationActionV1(ContractModel):
    schema_version: Literal[1]
    action: Literal["invalidate"]
    expected_calibration_revision: PositiveInt
    expected_selection_revision: NonNegativeInt


CalibrationActionRequestV1: TypeAlias = Annotated[
    ConfirmCalibrationActionV1 | InvalidateCalibrationActionV1,
    Field(discriminator="action"),
]
CALIBRATION_ACTION_ADAPTER: TypeAdapter[CalibrationActionRequestV1] = TypeAdapter(
    CalibrationActionRequestV1,
)


class SwitchSelectionRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["switch"]
    artifact_id: Sha256Hex
    calibration_id: OpaqueIdentifier
    expected_selection_revision: NonNegativeInt


class RollbackSelectionRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["rollback"]
    artifact_id: Sha256Hex
    calibration_id: OpaqueIdentifier
    expected_selection_revision: NonNegativeInt


class ClearSelectionRequestV1(ContractModel):
    schema_version: Literal[1]
    kind: Literal["clear"]
    expected_selection_revision: NonNegativeInt


SelectionRequestV1: TypeAlias = Annotated[
    SwitchSelectionRequestV1 | RollbackSelectionRequestV1 | ClearSelectionRequestV1,
    Field(discriminator="kind"),
]
SELECTION_ADAPTER: TypeAdapter[SelectionRequestV1] = TypeAdapter(
    SelectionRequestV1,
)


class ServiceActionName(StrEnum):
    START = "start"
    STOP = "stop"
    RESTART = "restart"
    DOCTOR = "doctor"


class ServiceActionRequestV1(ContractModel):
    schema_version: Literal[1]
    action: ServiceActionName
    expected_selection_revision: NonNegativeInt


class CalibrationResultRefV1(ContractModel):
    schema_version: Literal[1]
    calibration_id: OpaqueIdentifier
    calibration_revision: PositiveInt
    state: Literal["staged"]


class OperationResponseV1(ContractModel):
    schema_version: Literal[1]
    operation_id: OpaqueIdentifier
    kind: OperationKind
    state: OperationState
    phase: OperationPhase
    progress: OperationProgressV1 | None
    error: StableErrorV1 | None
    retryable: bool
    actions: tuple[OperationAction, ...]
    result_ref: CalibrationResultRefV1 | None

    @field_validator("actions")
    @classmethod
    def _sorted_actions(
        cls,
        value: tuple[OperationAction, ...],
    ) -> tuple[OperationAction, ...]:
        raw = tuple(item.value for item in value)
        if raw != tuple(sorted(raw)) or len(raw) != len(set(raw)):
            raise ValueError("operation actions 必须排序且不重复")
        return value

    @model_validator(mode="after")
    def _response_state(self) -> Self:
        if self.state in {
            OperationState.CLEANUP_REQUIRED,
            OperationState.FAILED,
        }:
            if self.error is None or self.retryable != self.error.retryable:
                raise ValueError(
                    "failed/cleanup_required response error/retryable 不一致"
                )
        elif self.error is not None or self.retryable:
            raise ValueError("非 failed response 不得携带 error/retryable")
        if self.result_ref is not None and self.kind is not OperationKind.CALIBRATE:
            raise ValueError("只有 calibrate 可返回 calibration result_ref")
        expected_actions = derive_operation_actions(
            self.kind,
            self.state,
            self.phase,
        )
        if self.actions != expected_actions:
            raise ValueError("operation response actions 与 kind/state/phase 不一致")
        return self


class EligibilityReason(StrEnum):
    RUNTIME_PROTOCOL = "runtime_protocol"
    ARCHITECTURE = "architecture"
    CPU_FEATURE = "cpu_feature"
    RUNTIME_BUILD = "runtime_build"
    DISK_SPACE = "disk_space"
    RAM = "ram"
    LICENSE_AUDIT = "license_audit"
    QUALITY_CONTRACT = "quality_contract"
    RELEASE_POLICY_BLOCKED = "release_policy_blocked"


class CatalogEligibilityV1(ContractModel):
    schema_version: Literal[1]
    eligible: bool
    reasons: tuple[EligibilityReason, ...]

    @field_validator("reasons")
    @classmethod
    def _sorted_reasons(
        cls,
        value: tuple[EligibilityReason, ...],
    ) -> tuple[EligibilityReason, ...]:
        raw = tuple(item.value for item in value)
        if raw != tuple(sorted(raw)) or len(raw) != len(set(raw)):
            raise ValueError("eligibility reasons 必须排序且不重复")
        return value

    @model_validator(mode="after")
    def _boolean_matches_reasons(self) -> Self:
        if self.eligible == bool(self.reasons):
            raise ValueError("eligible 必须且只能在 reasons 为空时为 true")
        return self


class CatalogItemStatus(StrEnum):
    ABSENT = "absent"
    READY = "ready"
    INVALID = "invalid"
    DELETING = "deleting"


class CatalogItemResponseV1(ContractModel):
    schema_version: Literal[1]
    model: CatalogModelV1
    eligibility: CatalogEligibilityV1
    status: CatalogItemStatus
    update_available: bool


class CatalogResponseV1(ContractModel):
    schema_version: Literal[1]
    catalog_digest: Sha256Hex
    release_id: SafeIdentifier
    quality_contract: QualityContractRefV1
    items: tuple[CatalogItemResponseV1, ...]

    @field_validator("items")
    @classmethod
    def _sorted_items(
        cls,
        value: tuple[CatalogItemResponseV1, ...],
    ) -> tuple[CatalogItemResponseV1, ...]:
        identities = tuple((item.model.model_id, item.model.revision) for item in value)
        if identities != tuple(sorted(identities)) or len(identities) != len(
            set(identities),
        ):
            raise ValueError("catalog response items 必须排序且不重复")
        return value


class CurrentModelSummaryV1(ContractModel):
    schema_version: Literal[1]
    model_id: SafeIdentifier
    revision: SafeIdentifier
    quality_contract: SafeIdentifier
    logical_artifact_id: Sha256Hex
    blob_digest: Sha256Hex
    blob_digest_prefix: Annotated[
        str,
        Field(min_length=12, max_length=12, pattern=r"^[0-9a-f]{12}$"),
    ]
    profile_label: SafeIdentifier

    @model_validator(mode="after")
    def _digest_prefix_matches(self) -> Self:
        if not self.blob_digest.startswith(self.blob_digest_prefix):
            raise ValueError("blob digest prefix 与完整摘要不一致")
        return self


class ServiceSummaryV1(ContractModel):
    schema_version: Literal[1]
    state: ServiceState
    generation_id: OpaqueIdentifier | None
    task_admission_open: bool
    request_acceptance_open: bool

    @model_validator(mode="after")
    def _projection_shape(self) -> Self:
        if self.state is ServiceState.READY:
            if (
                self.generation_id is None
                or not self.task_admission_open
                or not self.request_acceptance_open
            ):
                raise ValueError("ready service 缺 generation 或 gate")
        if self.state in {
            ServiceState.STOPPED,
            ServiceState.FAILED,
            ServiceState.STARTING,
        } and (self.task_admission_open or self.request_acceptance_open):
            raise ValueError("非 ready service 不得开放 gate")
        if self.state is ServiceState.STOPPING and self.task_admission_open:
            raise ValueError("stopping service 不得开放 task admission")
        return self


class ResourcePreflightV1(ContractModel):
    schema_version: Literal[1]
    available_ram_bytes: NonNegativeInt
    available_models_bytes: NonNegativeInt
    available_cache_bytes: NonNegativeInt
    supported_cpu_features: tuple[SafeIdentifier, ...]

    @field_validator("supported_cpu_features")
    @classmethod
    def _sorted_features(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _sorted_unique_strings(value, label="supported_cpu_features")


class ManagementStatusResponseV1(ContractModel):
    schema_version: Literal[1]
    control_state: ControlState
    selection_revision: NonNegativeInt
    service: ServiceSummaryV1
    current_model: CurrentModelSummaryV1 | None
    resources: ResourcePreflightV1
    last_error: StableErrorV1 | None
    warnings: tuple[SafeIdentifier, ...]

    @field_validator("warnings")
    @classmethod
    def _sorted_warnings(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _sorted_unique_strings(value, label="status warnings")


class LocalLLMReadinessCode(StrEnum):
    READY = "LOCAL_LLM_READY"
    STOPPED = "LOCAL_LLM_STOPPED"
    STARTING = "LOCAL_LLM_STARTING"


class LocalLLMReadinessCapabilityV1(ContractModel):
    schema_version: Literal[1]
    available: bool
    state: ServiceState
    code: LocalLLMReadinessCode | LocalLLMErrorCode
    model_id: SafeIdentifier | None
    revision: SafeIdentifier | None
    quality_contract: SafeIdentifier | None
    profile: SafeIdentifier | None

    @model_validator(mode="after")
    def _readiness_shape(self) -> Self:
        identity = (
            self.model_id,
            self.revision,
            self.quality_contract,
            self.profile,
        )
        if self.state is ServiceState.READY:
            if (
                not self.available
                or self.code is not LocalLLMReadinessCode.READY
                or any(item is None for item in identity)
            ):
                raise ValueError("ready local_llm capability 身份不完整")
        elif any(item is not None for item in identity):
            raise ValueError("非 ready capability 不得暴露模型身份")
        if self.state is ServiceState.STARTING and self.code is not (
            LocalLLMReadinessCode.STARTING
        ):
            raise ValueError("starting capability code 不匹配")
        if self.state is ServiceState.STOPPED and self.code is not (
            LocalLLMReadinessCode.STOPPED
        ):
            raise ValueError("stopped capability code 不匹配")
        if self.state is ServiceState.FAILED and not isinstance(
            self.code,
            LocalLLMErrorCode,
        ):
            raise ValueError("failed capability 必须使用稳定错误码")
        return self


class RuntimeReadinessCapabilitiesV2(ContractModel):
    schema_version: Literal[2]
    local_llm: LocalLLMReadinessCapabilityV1 | None


def project_service_state(
    control: ControlState,
    generation: GenerationRecordV1 | None,
) -> ServiceState:
    """按 §8.1 唯一规则投影非持久化 service state。"""
    if control is ControlState.FAILED:
        return ServiceState.FAILED
    if control is ControlState.STARTING:
        return ServiceState.STARTING
    if control in {ControlState.SWITCHING, ControlState.STOPPING}:
        return ServiceState.STOPPING
    if generation is None:
        return ServiceState.STOPPED
    if generation.state in {
        GenerationState.PROVISIONING,
        GenerationState.VALIDATING,
    }:
        return ServiceState.STARTING
    if generation.state is GenerationState.READY:
        if generation.task_admission_open and generation.request_acceptance_open:
            return ServiceState.READY
        return ServiceState.FAILED
    if generation.state in {
        GenerationState.DRAINING,
        GenerationState.STOPPING,
    }:
        return ServiceState.STOPPING
    return ServiceState.FAILED


def derive_operation_actions(  # noqa: C901
    kind: OperationKind,
    state: OperationState,
    phase: OperationPhase,
) -> tuple[OperationAction, ...]:
    """由 kind/state/phase 派生管理面 action，不接受 worker 自报自由数组。"""
    if state is OperationState.PENDING:
        return (OperationAction.CANCEL,)
    if state is OperationState.PAUSED:
        return (OperationAction.CANCEL, OperationAction.RESUME)
    if state is not OperationState.RUNNING:
        return ()
    actions: set[OperationAction] = set()
    if kind in {OperationKind.INSTALL, OperationKind.UPDATE}:
        if phase is OperationPhase.DOWNLOAD:
            actions.add(OperationAction.PAUSE)
        if phase not in {
            OperationPhase.PUBLISH_BLOB,
            OperationPhase.PUBLISH_ARTIFACT,
            OperationPhase.COMPLETE,
        }:
            actions.add(OperationAction.CANCEL)
    elif kind is OperationKind.IMPORT:
        if phase is OperationPhase.UPLOAD:
            actions.add(OperationAction.NEW_UPLOAD_ATTEMPT)
        actions.add(OperationAction.CANCEL)
    elif kind is OperationKind.CALIBRATE:
        if phase in {
            OperationPhase.ACQUIRE_LEASE,
            OperationPhase.BENCHMARK,
        }:
            actions.add(OperationAction.CANCEL)
    elif kind in {OperationKind.SWITCH, OperationKind.ROLLBACK}:
        if phase not in {
            OperationPhase.STOP,
            OperationPhase.START,
            OperationPhase.HANDSHAKE,
            OperationPhase.COMMIT_SELECTION,
            OperationPhase.ROLLBACK,
            OperationPhase.COMPLETE,
        }:
            actions.add(OperationAction.CANCEL)
    elif kind is OperationKind.DELETE:
        if phase is not OperationPhase.RENAME_TO_TRASH:
            actions.add(OperationAction.CANCEL)
    return tuple(sorted(actions, key=lambda item: item.value))


def allowed_operation_actions(
    operation: OperationRecordV1,
) -> tuple[OperationAction, ...]:
    """从耐久 operation row 派生当前可见 actions。"""
    return derive_operation_actions(
        operation.kind,
        operation.state,
        operation.phase,
    )
