# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""Paddle-only production runtime 的环境与聚合模型 profile 契约。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import subprocess
from typing import Literal, Protocol, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
import yaml  # type: ignore[import-untyped]


PADDLE_PROFILE_SCHEMA_VERSION = 1
PADDLE_PROFILE_ID = "docrestore-paddle-suite"
PADDLE_PROFILE_REVISION = "paddleocr-3.7.0-v2"
PADDLE_PROFILE_RELATIVE_PATH = PurePosixPath(
    "share/docrestore/paddle-runtime.json",
)
PADDLE_MODELS_RELATIVE_ROOT = PurePosixPath(
    "share/docrestore/models/paddle",
)
PADDLE_CLIENT_INTERPRETER = PurePosixPath(
    "runtime/paddle-client/bin/python",
)
PADDLE_SERVER_INTERPRETER = PurePosixPath(
    "runtime/paddle-server/bin/python",
)
PADDLE_CAPABILITIES = ("basic", "structure", "vl")
PADDLE_SERVER_REQUIRED_DISTRIBUTIONS = frozenset(
    {"flash-attn", "paddlex", "torch", "vllm", "xformers"},
)
PADDLE_VL_ARTIFACT_ID = "PaddleOCR-VL-1.6"
PADDLE_VL_SERVER_MODEL_NAME = "PaddleOCR-VL-1.6-0.9B"
PADDLE_VL_PIPELINE_VERSION: Literal["v1.6"] = "v1.6"
PADDLE_ARTIFACT_KEYS = (
    "canvas-text-detection",
    "canvas-text-recognition",
    "doc-unwarping",
    "structure-layout",
    "text-detection",
    "text-recognition",
    "vl-layout",
    "vl-recognition",
)
PADDLE_ARTIFACT_IDS = {
    "canvas-text-detection": "PP-OCRv5_mobile_det",
    "canvas-text-recognition": "PP-OCRv5_server_rec",
    "doc-unwarping": "UVDoc",
    "structure-layout": "PP-DocLayout_plus-L",
    "text-detection": "PP-OCRv6_medium_det",
    "text-recognition": "PP-OCRv6_medium_rec",
    "vl-layout": "PP-DocLayoutV3",
    "vl-recognition": PADDLE_VL_ARTIFACT_ID,
}
PADDLE_ARTIFACT_REVISIONS = {
    "canvas-text-detection": "0d63e78e2b680928f6b1747d76a08db6e645efb7",
    "canvas-text-recognition": "b26c3587fda8da3c8ec0ce357214b4d661ff1558",
    "doc-unwarping": "16c3f0ea9c2f0c6a57e24160f7eeaa7574613fa3",
    "structure-layout": "aa52b8528c84f9b1a34ac3a88fe0e576edb9d11d",
    "text-detection": "8e0f56fb2ef86b461d99cfc7ac5c137738985f61",
    "text-recognition": "e5a92bcbc5cc1b494628e458d267778f0704fd7c",
    "vl-layout": "759fee3ee5c7f6038d721b0932fbac806ea39040",
    "vl-recognition": "676e2aad67375fec9c7dcc9740babec7a0d0d110",
}
PADDLE_SLOT_TO_ARTIFACT = {
    "canvas_text_detection": "canvas-text-detection",
    "canvas_text_recognition": "canvas-text-recognition",
    "basic_text_detection": "text-detection",
    "basic_text_recognition": "text-recognition",
    "doc_unwarping": "doc-unwarping",
    "structure_layout": "structure-layout",
    "structure_text_detection": "text-detection",
    "structure_text_recognition": "text-recognition",
    "vl_layout": "vl-layout",
    "vl_recognition": "vl-recognition",
}
MODEL_TREE_DIGEST_ALGORITHM: Literal[
    "sha256-model-tree-v1"
] = "sha256-model-tree-v1"

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_REVISION_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_SAFE_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}$")
_WHEEL_NAME_NORMALIZE = re.compile(r"[-_.]+")
_FORBIDDEN_MODEL_PARTS = frozenset(
    {
        ".cache",
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "node_modules",
    },
)
_FORBIDDEN_MODEL_SUFFIXES = frozenset({".lock", ".pyc", ".pyo"})
_MAX_PROFILE_BYTES = 64 * 1024 * 1024
_MAX_MODEL_METADATA_BYTES = 64 * 1024 * 1024
_MAX_SAFETENSORS_HEADER_BYTES = 64 * 1024 * 1024
_MAX_MODEL_FILES = 1_000_000
_MAX_MODEL_BYTES = 64 * 1024 * 1024 * 1024
_GIT_LFS_VERSION_LINE = b"version " + b"https://git-lfs.github.com/spec/v1"
_PADDLE_INFERENCE_KEYS = frozenset(PADDLE_ARTIFACT_KEYS[:-1])
_PADDLE_INFERENCE_ARCH = {
    "structure-layout": "DETR",
    "vl-layout": "DETR",
}
_PADDLE_INFERENCE_POSTPROCESS = {
    "canvas-text-detection": "DBPostProcess",
    "canvas-text-recognition": "CTCLabelDecode",
    "text-detection": "DBPostProcess",
    "text-recognition": "CTCLabelDecode",
}
_VL_CONFIG_AUTO_MAP = {
    "AutoConfig": "configuration_paddleocr_vl.PaddleOCRVLConfig",
    "AutoModel": "modeling_paddleocr_vl.PaddleOCRVLForConditionalGeneration",
    "AutoModelForCausalLM": (
        "modeling_paddleocr_vl.PaddleOCRVLForConditionalGeneration"
    ),
}
_VL_PROCESSOR_AUTO_MAP = {
    "AutoProcessor": "processing_paddleocr_vl.PaddleOCRVLProcessor",
}
_VL_PREPROCESSOR_AUTO_MAP = {
    "AutoImageProcessor": (
        "image_processing_paddleocr_vl.PaddleOCRVLImageProcessor"
    ),
    "AutoProcessor": "processing_paddleocr_vl.PaddleOCRVLProcessor",
}
_VL_REMOTE_CODE_FILES = (
    "configuration_paddleocr_vl.py",
    "image_processing_paddleocr_vl.py",
    "modeling_paddleocr_vl.py",
    "processing_paddleocr_vl.py",
)


class PaddleProfileError(RuntimeError):
    """Paddle profile、模型或环境不满足 production 契约。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _YamlNode(Protocol):
    """PyYAML mapping node 的最小运行时接口。"""

    value: list[tuple[object, object]]


class _YamlLoader(Protocol):
    """PyYAML loader 构造值所需的最小接口。"""

    def construct_object(self, node: object, *, deep: bool = False) -> object:
        """构造一个 safe YAML node。"""


class _UniqueKeySafeLoader(yaml.SafeLoader):  # type: ignore[misc]
    """拒绝任意层级重复 mapping key 的 SafeLoader。"""


def _construct_unique_yaml_mapping(
    loader: _YamlLoader,
    node: _YamlNode,
    *,
    deep: bool = False,
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise ValueError("YAML mapping key 必须是唯一字符串")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_yaml_mapping,
)


def _safe_label(value: str, *, label: str) -> str:
    if not _SAFE_LABEL_PATTERN.fullmatch(value):
        raise ValueError(f"{label}格式无效")
    return value


def _commit_revision(value: str, *, label: str) -> str:
    if not _COMMIT_REVISION_PATTERN.fullmatch(value):
        raise ValueError(f"{label}必须是小写 40 位 commit ID")
    return value


def _sha256(value: str, *, label: str) -> str:
    if not _SHA256_PATTERN.fullmatch(value):
        raise ValueError(f"{label}必须是小写 SHA-256")
    return value


def _release_path(value: str, *, label: str) -> str:
    if not value or "\\" in value or any(ord(char) < 32 for char in value):
        raise ValueError(f"{label}格式无效")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ValueError(f"{label}必须是规范 release 相对路径")
    return value


class PaddleWheelArtifact(BaseModel):
    """一个 OCR 环境的不可变离线 wheel 身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    filename: str
    name: str
    version: str
    sha256: str
    size: int = Field(gt=0)

    @field_validator("filename", "name", "version")
    @classmethod
    def _validate_text(cls, value: str, info: object) -> str:
        return _safe_label(
            value,
            label=str(getattr(info, "field_name", "wheel field")),
        )

    @field_validator("sha256")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        return _sha256(value, label="wheel sha256")


class PaddleEnvironmentManifest(BaseModel):
    """一个固定 OCR venv 的解释器与完整 distribution 集。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    interpreter: str
    wheels: tuple[PaddleWheelArtifact, ...]

    @field_validator("interpreter")
    @classmethod
    def _validate_interpreter(cls, value: str) -> str:
        return _release_path(value, label="Paddle interpreter")

    @field_validator("wheels", mode="before")
    @classmethod
    def _wheels_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("Paddle wheels 必须是 array")
        return tuple(value)

    @field_validator("wheels")
    @classmethod
    def _validate_wheels(
        cls,
        value: tuple[PaddleWheelArtifact, ...],
    ) -> tuple[PaddleWheelArtifact, ...]:
        identities = tuple(
            (
                _WHEEL_NAME_NORMALIZE.sub("-", item.name).lower(),
                item.version,
                item.filename,
            )
            for item in value
        )
        if not identities or identities != tuple(sorted(identities)):
            raise ValueError("Paddle wheels 必须非空并按身份排序")
        if len({identity[0] for identity in identities}) != len(identities):
            raise ValueError("Paddle wheels distribution 不得重复")
        return value


class PaddleEnvironmentsManifest(BaseModel):
    """client/server 两套互相隔离的 Paddle 环境。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    client: PaddleEnvironmentManifest
    server: PaddleEnvironmentManifest

    @model_validator(mode="after")
    def _fixed_interpreters(self) -> Self:
        if self.client.interpreter != PADDLE_CLIENT_INTERPRETER.as_posix():
            raise ValueError("Paddle client interpreter 路径不固定")
        if self.server.interpreter != PADDLE_SERVER_INTERPRETER.as_posix():
            raise ValueError("Paddle server interpreter 路径不固定")
        return self


class PaddleRuntimeVersions(BaseModel):
    """profile 期望的关键 OCR package 版本。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    paddlepaddle: str
    paddleocr: str
    paddlex: str
    torch: str
    vllm: str

    @field_validator("paddlepaddle", "paddleocr", "paddlex", "torch", "vllm")
    @classmethod
    def _validate_version(cls, value: str, info: object) -> str:
        return _safe_label(
            value,
            label=str(getattr(info, "field_name", "runtime version")),
        )


class PaddleProfileIdentity(BaseModel):
    """readiness 对外公开的聚合 profile 身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: str
    revision: str
    capabilities: tuple[Literal["basic", "structure", "vl"], ...]

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        value = _safe_label(value, label="profile id")
        if value != PADDLE_PROFILE_ID:
            raise ValueError("Paddle profile id 必须使用固定供应链身份")
        return value

    @field_validator("revision")
    @classmethod
    def _validate_revision(cls, value: str) -> str:
        value = _safe_label(value, label="profile revision")
        if value != PADDLE_PROFILE_REVISION:
            raise ValueError("Paddle profile revision 必须使用固定供应链身份")
        return value

    @field_validator("capabilities", mode="before")
    @classmethod
    def _capabilities_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("profile capabilities 必须是 array")
        return tuple(value)

    @field_validator("capabilities")
    @classmethod
    def _fixed_capabilities(
        cls,
        value: tuple[Literal["basic", "structure", "vl"], ...],
    ) -> tuple[Literal["basic", "structure", "vl"], ...]:
        if value != PADDLE_CAPABILITIES:
            raise ValueError("Paddle profile 必须完整声明三种固定 capability")
        return value


class PaddleModelArtifact(BaseModel):
    """一个模型目录的上游身份与规范整树摘要。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    key: str
    id: str
    revision: str
    path: str
    digest_algorithm: Literal["sha256-model-tree-v1"]
    digest: str
    file_count: int = Field(gt=0, le=_MAX_MODEL_FILES)
    total_bytes: int = Field(gt=0, le=_MAX_MODEL_BYTES)

    @field_validator("key", "id")
    @classmethod
    def _validate_identity(cls, value: str, info: object) -> str:
        return _safe_label(
            value,
            label=str(getattr(info, "field_name", "artifact identity")),
        )

    @field_validator("revision")
    @classmethod
    def _validate_revision(cls, value: str) -> str:
        return _commit_revision(value, label="artifact revision")

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _release_path(value, label="model path")

    @field_validator("digest")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        return _sha256(value, label="model tree digest")


class PaddleSlots(BaseModel):
    """pipeline 构造参数到模型 artifact 的固定映射。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    basic_text_detection: str
    basic_text_recognition: str
    canvas_text_detection: str
    canvas_text_recognition: str
    doc_unwarping: str
    structure_layout: str
    structure_text_detection: str
    structure_text_recognition: str
    vl_layout: str
    vl_recognition: str

    @field_validator("*")
    @classmethod
    def _validate_key(cls, value: str, info: object) -> str:
        field_name = str(getattr(info, "field_name", "slot"))
        expected = PADDLE_SLOT_TO_ARTIFACT[field_name]
        if value != expected:
            raise ValueError(f"Paddle slot {field_name} 必须绑定 {expected}")
        return value


class PaddleServerManifest(BaseModel):
    """VL server 的固定配置和公开 API 模型名。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    backend_config: str
    model_name: str
    pipeline_version: Literal["v1.6"]

    @field_validator("backend_config")
    @classmethod
    def _validate_config(cls, value: str) -> str:
        value = _release_path(value, label="server backend config")
        path = PurePosixPath(value)
        if (
            path.parent != PurePosixPath("share/docrestore/config")
            or path.suffix.lower() not in {".json", ".yaml", ".yml"}
        ):
            raise ValueError("server backend config 路径不固定")
        return value

    @field_validator("model_name")
    @classmethod
    def _validate_model_name(cls, value: str) -> str:
        value = _safe_label(value, label="server model name")
        if value != PADDLE_VL_SERVER_MODEL_NAME:
            raise ValueError("Paddle VL server 只允许固定 1.6 模型")
        return value


class PaddleRuntimeProfile(BaseModel):
    """``paddle-runtime.json`` schema v2，含画布前置独立行模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[2]
    profile: PaddleProfileIdentity
    environments: PaddleEnvironmentsManifest
    runtime_versions: PaddleRuntimeVersions
    server: PaddleServerManifest
    artifacts: tuple[PaddleModelArtifact, ...]
    slots: PaddleSlots

    @field_validator("artifacts", mode="before")
    @classmethod
    def _artifacts_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("Paddle artifacts 必须是 array")
        return tuple(value)

    @field_validator("artifacts")
    @classmethod
    def _validate_artifacts(
        cls,
        value: tuple[PaddleModelArtifact, ...],
    ) -> tuple[PaddleModelArtifact, ...]:
        keys = tuple(artifact.key for artifact in value)
        if keys != PADDLE_ARTIFACT_KEYS:
            raise ValueError("Paddle artifacts 必须完整、唯一且按固定 key 排序")
        identities = {(item.id, item.revision) for item in value}
        paths = {item.path for item in value}
        if len(identities) != len(value) or len(paths) != len(value):
            raise ValueError("Paddle artifact 身份或路径重复")
        for artifact in value:
            expected = (PADDLE_MODELS_RELATIVE_ROOT / artifact.key).as_posix()
            if artifact.path != expected:
                raise ValueError("Paddle artifact 未使用固定 release path")
            if artifact.id != PADDLE_ARTIFACT_IDS[artifact.key]:
                raise ValueError("Paddle artifact key 与固定模型 ID 不一致")
            if artifact.revision != PADDLE_ARTIFACT_REVISIONS[artifact.key]:
                raise ValueError("Paddle artifact key 与固定 revision 不一致")
        return value

    @model_validator(mode="after")
    def _validate_environment_versions(self) -> Self:
        client = _wheel_versions(self.environments.client.wheels)
        server = _wheel_versions(self.environments.server.wheels)
        if not PADDLE_SERVER_REQUIRED_DISTRIBUTIONS.issubset(server):
            raise ValueError("Paddle server wheel 集缺少必须 distribution")
        paddle_family = {
            name: version
            for name, version in client.items()
            if name in {"paddlepaddle", "paddlepaddle-gpu"}
        }
        if len(paddle_family) != 1:
            raise ValueError("client 必须且只能安装一个 PaddlePaddle distribution")
        expected = self.runtime_versions
        if (
            next(iter(paddle_family.values())) != expected.paddlepaddle
            or client.get("paddleocr") != expected.paddleocr
            or client.get("paddlex") != expected.paddlex
            or server.get("paddlex") != expected.paddlex
            or server.get("torch") != expected.torch
            or server.get("vllm") != expected.vllm
        ):
            raise ValueError("Paddle runtime_versions 与 wheel 集不一致")
        vl_recognition = next(
            artifact
            for artifact in self.artifacts
            if artifact.key == "vl-recognition"
        )
        if (
            vl_recognition.id != PADDLE_VL_ARTIFACT_ID
            or self.server.model_name != PADDLE_VL_SERVER_MODEL_NAME
            or self.server.pipeline_version != PADDLE_VL_PIPELINE_VERSION
        ):
            raise ValueError("Paddle VL 模型与 pipeline version 不一致")
        return self


@dataclass(frozen=True, slots=True)
class ModelTreeIdentity:
    """规范模型树的稳定聚合身份。"""

    digest: str
    file_count: int
    total_bytes: int


@dataclass(frozen=True, slots=True)
class VerifiedPaddleProfile:
    """已完成字节、环境与模型验证的 production Paddle profile。"""

    profile: PaddleRuntimeProfile
    path: Path
    digest: str
    client_python: Path
    server_python: Path
    server_backend_config: Path
    model_dirs: Mapping[str, Path]

    def artifact_for_slot(self, slot: str) -> PaddleModelArtifact:
        """返回一个固定 slot 对应的模型 artifact。"""
        artifact_key = getattr(self.profile.slots, slot)
        for artifact in self.profile.artifacts:
            if artifact.key == artifact_key:
                return artifact
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle slot 未解析到 artifact",
        )


def _wheel_versions(
    wheels: Sequence[PaddleWheelArtifact],
) -> dict[str, str]:
    return {
        _WHEEL_NAME_NORMALIZE.sub("-", wheel.name).lower(): wheel.version
        for wheel in wheels
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _reject_git_lfs_pointer(path: Path) -> None:
    """拒绝常见或损坏的 Git LFS v1 pointer，而不依赖后续字段。"""
    try:
        with path.open("rb") as handle:
            first_line = handle.readline(1024).rstrip(b"\r\n")
    except OSError as exc:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "无法读取 Paddle 模型文件",
        ) from exc
    if first_line == _GIT_LFS_VERSION_LINE:
        raise PaddleProfileError(
            "MODEL_VERSION_MISMATCH",
            "Paddle 模型包含 Git LFS pointer",
        )


def _model_children(directory: Path) -> list[os.DirEntry[str]]:
    try:
        return sorted(os.scandir(directory), key=lambda entry: entry.name)
    except OSError as exc:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "无法遍历 Paddle 模型目录",
        ) from exc


def _validate_model_relative(relative: PurePosixPath) -> None:
    if any(part in _FORBIDDEN_MODEL_PARTS for part in relative.parts):
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型包含禁止目录",
        )
    if relative.suffix.lower() in _FORBIDDEN_MODEL_SUFFIXES:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型包含禁止文件",
        )
    try:
        encoded = relative.as_posix().encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型路径不是 UTF-8",
        ) from exc
    if any(byte < 32 for byte in encoded):
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型路径包含控制字符",
        )


def _model_file_row(
    path: Path,
    relative: PurePosixPath,
    path_stat: os.stat_result,
) -> tuple[bytes, bytes, int]:
    """验证并编码一个普通、不可执行的模型文件。"""
    if not stat.S_ISREG(path_stat.st_mode) or stat.S_ISLNK(path_stat.st_mode):
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型只能包含普通文件和目录",
        )
    if stat.S_IMODE(path_stat.st_mode) & 0o111:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型文件不得可执行",
        )
    _reject_git_lfs_pointer(path)
    relative_bytes = relative.as_posix().encode("utf-8")
    # release builder 会把所有不可执行模型 payload 规范为 0644。摘要绑定
    # 交付权限，而不是受构建机 umask/group-write 影响的 source 权限。
    mode = 0o644
    row = (
        relative_bytes
        + b"\0"
        + f"{mode:04o}".encode("ascii")
        + b"\0"
        + str(path_stat.st_size).encode("ascii")
        + b"\0"
        + _sha256_file(path).encode("ascii")
        + b"\n"
    )
    return relative_bytes, row, path_stat.st_size


def _require_model_root(root: Path) -> None:
    """要求模型根是可访问且不经 symlink 的普通目录。"""
    try:
        root_stat = root.lstat()
    except OSError as exc:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型根不可访问",
        ) from exc
    if not stat.S_ISDIR(root_stat.st_mode) or stat.S_ISLNK(root_stat.st_mode):
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型根必须是普通目录",
        )


def compute_model_tree(root: Path) -> ModelTreeIdentity:
    """计算严格普通文件模型树的 ``sha256-model-tree-v1`` 摘要。"""
    _require_model_root(root)

    rows: list[tuple[bytes, bytes, int]] = []
    pending = [(root, PurePosixPath())]
    while pending:
        directory, relative_root = pending.pop()
        children = _model_children(directory)
        for child in reversed(children):
            path = Path(child.path)
            relative = relative_root / child.name
            _validate_model_relative(relative)
            try:
                path_stat = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise PaddleProfileError(
                    "RUNTIME_MANIFEST_INVALID",
                    "Paddle 模型文件不可访问",
                ) from exc
            if stat.S_ISDIR(path_stat.st_mode):
                pending.append((path, relative))
                continue
            rows.append(_model_file_row(path, relative, path_stat))
            if len(rows) > _MAX_MODEL_FILES:
                raise PaddleProfileError(
                    "RUNTIME_MANIFEST_INVALID",
                    "Paddle 模型文件数超过上限",
                )

    if not rows:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型目录不能为空",
        )
    rows.sort(key=lambda item: item[0])
    total_bytes = sum(item[2] for item in rows)
    if total_bytes > _MAX_MODEL_BYTES:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle 模型总字节超过上限",
        )
    digest = hashlib.sha256()
    for _relative, row, _size in rows:
        digest.update(row)
    return ModelTreeIdentity(
        digest=digest.hexdigest(),
        file_count=len(rows),
        total_bytes=total_bytes,
    )


def _model_content_error(message: str) -> PaddleProfileError:
    return PaddleProfileError("MODEL_VERSION_MISMATCH", message)


def _required_model_file(
    root: Path,
    filename: str,
    *,
    max_bytes: int | None = None,
) -> Path:
    path = root / filename
    try:
        path_stat = path.lstat()
    except OSError as exc:
        raise _model_content_error("Paddle 模型缺少必需文件") from exc
    if (
        not stat.S_ISREG(path_stat.st_mode)
        or stat.S_ISLNK(path_stat.st_mode)
        or path_stat.st_size <= 0
        or (max_bytes is not None and path_stat.st_size > max_bytes)
    ):
        raise _model_content_error("Paddle 模型必需文件类型或大小无效")
    _reject_git_lfs_pointer(path)
    return path


def _string_object_mapping(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(
        isinstance(key, str) for key in value
    ):
        raise _model_content_error(f"Paddle 模型 {label} 必须是 object")
    return cast(dict[str, object], value)


def _read_model_json(root: Path, filename: str) -> dict[str, object]:
    path = _required_model_file(
        root,
        filename,
        max_bytes=_MAX_MODEL_METADATA_BYTES,
    )
    try:
        parsed = cast(
            object,
            json.loads(
                path.read_bytes(),
                object_pairs_hook=_reject_duplicate_json_pairs,
            ),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise _model_content_error("Paddle 模型 JSON 格式无效") from exc
    return _string_object_mapping(parsed, label=filename)


def _read_model_yaml(root: Path, filename: str) -> dict[str, object]:
    path = _required_model_file(
        root,
        filename,
        max_bytes=_MAX_MODEL_METADATA_BYTES,
    )
    try:
        text = path.read_bytes().decode("utf-8")
        parsed = cast(
            object,
            yaml.load(
                text,
                Loader=_UniqueKeySafeLoader,  # noqa: S506 - SafeLoader 子类
            ),
        )
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        raise _model_content_error("Paddle 模型 YAML 格式无效") from exc
    return _string_object_mapping(parsed, label=filename)


def _scan_model_tree_for_lfs(root: Path) -> None:
    """对全部普通文件执行 LFS pointer 门禁，而不是只看权重后缀。"""
    _require_model_root(root)
    pending = [(root, PurePosixPath())]
    file_count = 0
    while pending:
        directory, relative_root = pending.pop()
        for child in reversed(_model_children(directory)):
            path = Path(child.path)
            relative = relative_root / child.name
            _validate_model_relative(relative)
            try:
                path_stat = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise PaddleProfileError(
                    "RUNTIME_MANIFEST_INVALID",
                    "Paddle 模型文件不可访问",
                ) from exc
            if stat.S_ISDIR(path_stat.st_mode):
                pending.append((path, relative))
                continue
            if not stat.S_ISREG(path_stat.st_mode) or stat.S_ISLNK(
                path_stat.st_mode
            ):
                raise PaddleProfileError(
                    "RUNTIME_MANIFEST_INVALID",
                    "Paddle 模型只能包含普通文件和目录",
                )
            _reject_git_lfs_pointer(path)
            file_count += 1
            if file_count > _MAX_MODEL_FILES:
                raise PaddleProfileError(
                    "RUNTIME_MANIFEST_INVALID",
                    "Paddle 模型文件数超过上限",
                )


def _verify_pir_inference_artifact(artifact_key: str, root: Path) -> None:
    inference = _read_model_yaml(root, "inference.yml")
    global_config = _string_object_mapping(
        inference.get("Global"),
        label="inference.yml Global",
    )
    if global_config.get("model_name") != PADDLE_ARTIFACT_IDS[artifact_key]:
        raise _model_content_error("Paddle inference model_name 不匹配")
    expected_arch = _PADDLE_INFERENCE_ARCH.get(artifact_key)
    if expected_arch is not None and inference.get("arch") != expected_arch:
        raise _model_content_error("Paddle layout arch 不匹配")
    expected_postprocess = _PADDLE_INFERENCE_POSTPROCESS.get(artifact_key)
    if expected_postprocess is not None:
        postprocess = _string_object_mapping(
            inference.get("PostProcess"),
            label="inference.yml PostProcess",
        )
        if postprocess.get("name") != expected_postprocess:
            raise _model_content_error("Paddle PostProcess 身份不匹配")
        if expected_postprocess == "CTCLabelDecode":
            character_dict = postprocess.get("character_dict")
            if (
                not isinstance(character_dict, list)
                or not character_dict
                or not all(isinstance(item, str) for item in character_dict)
            ):
                raise _model_content_error(
                    "Paddle recognizer character_dict 无效",
                )

    pir = _read_model_json(root, "inference.json")
    base_code = _string_object_mapping(
        pir.get("base_code"),
        label="inference.json base_code",
    )
    program = _string_object_mapping(
        pir.get("program"),
        label="inference.json program",
    )
    regions = program.get("regions")
    if base_code.get("magic") != "pir" or not isinstance(regions, list) or not regions:
        raise _model_content_error("Paddle inference PIR 身份无效")
    _required_model_file(root, "inference.pdiparams")


def _optional_model_file_exists(root: Path, filename: str) -> bool:
    try:
        (root / filename).lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise _model_content_error("Paddle 模型文件不可访问") from exc
    return True


def _safe_weight_filename(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise _model_content_error("Paddle VL 权重分片路径无效")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or len(path.parts) != 1
        or path.name != value
        or path.suffix != ".safetensors"
        or any(ord(char) < 32 for char in value)
    ):
        raise _model_content_error("Paddle VL 权重分片路径无效")
    return value


def _safetensors_weight_files(root: Path) -> tuple[Path, ...]:
    has_single = _optional_model_file_exists(root, "model.safetensors")
    has_index = _optional_model_file_exists(root, "model.safetensors.index.json")
    if has_single == has_index:
        raise _model_content_error("Paddle VL 权重入口必须唯一")
    if has_single:
        return (_required_model_file(root, "model.safetensors"),)

    index = _read_model_json(root, "model.safetensors.index.json")
    weight_map = _string_object_mapping(
        index.get("weight_map"),
        label="safetensors weight_map",
    )
    if not weight_map or any(not key for key in weight_map):
        raise _model_content_error("Paddle VL weight_map 为空")
    filenames = tuple(
        sorted({_safe_weight_filename(value) for value in weight_map.values()})
    )
    return tuple(_required_model_file(root, filename) for filename in filenames)


def _verify_safetensors_tensor(raw_tensor: object, data_size: int) -> None:
    tensor = _string_object_mapping(
        raw_tensor,
        label="safetensors tensor",
    )
    shape = tensor.get("shape")
    offsets = tensor.get("data_offsets")
    if (
        not isinstance(tensor.get("dtype"), str)
        or not tensor["dtype"]
        or not isinstance(shape, list)
        or not all(
            type(dimension) is int and dimension >= 0 for dimension in shape
        )
        or not isinstance(offsets, list)
        or len(offsets) != 2
        or not all(type(offset) is int for offset in offsets)
    ):
        raise _model_content_error("Paddle VL safetensors tensor 无效")
    start, end = cast(list[int], offsets)
    if start < 0 or end < start or end > data_size:
        raise _model_content_error("Paddle VL safetensors offset 无效")


def _verify_safetensors_file(path: Path) -> None:
    try:
        file_size = path.lstat().st_size
        with path.open("rb") as handle:
            prefix = handle.read(8)
            if len(prefix) != 8:
                raise _model_content_error("Paddle VL safetensors header 无效")
            header_size = struct.unpack("<Q", prefix)[0]
            if (
                header_size <= 0
                or header_size > _MAX_SAFETENSORS_HEADER_BYTES
                or header_size > file_size - 8
            ):
                raise _model_content_error("Paddle VL safetensors header 无效")
            header_bytes = handle.read(header_size)
    except PaddleProfileError:
        raise
    except (OSError, struct.error) as exc:
        raise _model_content_error("Paddle VL safetensors 不可读取") from exc
    try:
        parsed = cast(
            object,
            json.loads(
                header_bytes,
                object_pairs_hook=_reject_duplicate_json_pairs,
            ),
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise _model_content_error("Paddle VL safetensors header JSON 无效") from exc
    header = _string_object_mapping(parsed, label="safetensors header")
    data_size = file_size - 8 - header_size
    tensor_count = 0
    for tensor_name, raw_tensor in header.items():
        if tensor_name == "__metadata__":
            continue
        _verify_safetensors_tensor(raw_tensor, data_size)
        tensor_count += 1
    if tensor_count == 0:
        raise _model_content_error("Paddle VL safetensors 不含 tensor")


def _verify_vl_recognition_artifact(root: Path) -> None:
    inference = _read_model_yaml(root, "inference.yml")
    global_config = _string_object_mapping(
        inference.get("Global"),
        label="inference.yml Global",
    )
    if global_config.get("model_name") != PADDLE_VL_SERVER_MODEL_NAME:
        raise _model_content_error("Paddle VL inference model_name 不匹配")

    for filename in _VL_REMOTE_CODE_FILES:
        _required_model_file(root, filename, max_bytes=_MAX_MODEL_METADATA_BYTES)
    config = _read_model_json(root, "config.json")
    config_auto_map = _string_object_mapping(
        config.get("auto_map"),
        label="config.json auto_map",
    )
    if (
        config.get("architectures")
        != ["PaddleOCRVLForConditionalGeneration"]
        or config.get("model_type") != "paddleocr_vl"
        or config_auto_map != _VL_CONFIG_AUTO_MAP
    ):
        raise _model_content_error("Paddle VL config 身份不匹配")

    tokenizer_config = _read_model_json(root, "tokenizer_config.json")
    tokenizer_auto_map = _string_object_mapping(
        tokenizer_config.get("auto_map"),
        label="tokenizer_config.json auto_map",
    )
    if (
        tokenizer_auto_map != _VL_PROCESSOR_AUTO_MAP
        or tokenizer_config.get("processor_class") != "PaddleOCRVLProcessor"
        or tokenizer_config.get("tokenizer_class") != "LlamaTokenizer"
    ):
        raise _model_content_error("Paddle VL tokenizer config 身份不匹配")

    processor_config = _read_model_json(root, "processor_config.json")
    processor_auto_map = _string_object_mapping(
        processor_config.get("auto_map"),
        label="processor_config.json auto_map",
    )
    if (
        processor_auto_map != _VL_PROCESSOR_AUTO_MAP
        or processor_config.get("processor_class") != "PaddleOCRVLProcessor"
    ):
        raise _model_content_error("Paddle VL processor config 身份不匹配")

    preprocessor_config = _read_model_json(root, "preprocessor_config.json")
    preprocessor_auto_map = _string_object_mapping(
        preprocessor_config.get("auto_map"),
        label="preprocessor_config.json auto_map",
    )
    if (
        preprocessor_auto_map != _VL_PREPROCESSOR_AUTO_MAP
        or preprocessor_config.get("processor_class")
        != "PaddleOCRVLProcessor"
        or preprocessor_config.get("image_processor_type")
        != "PaddleOCRVLImageProcessor"
    ):
        raise _model_content_error("Paddle VL preprocessor config 身份不匹配")

    tokenizer = _read_model_json(root, "tokenizer.json")
    tokenizer_model = _string_object_mapping(
        tokenizer.get("model"),
        label="tokenizer.json model",
    )
    vocab = _string_object_mapping(
        tokenizer_model.get("vocab"),
        label="tokenizer.json vocab",
    )
    if (
        tokenizer_model.get("type") != "BPE"
        or not vocab
        or not all(
            type(token_id) is int and token_id >= 0
            for token_id in vocab.values()
        )
    ):
        raise _model_content_error("Paddle VL tokenizer identity 无效")
    _required_model_file(root, "tokenizer.model")
    for weight_file in _safetensors_weight_files(root):
        _verify_safetensors_file(weight_file)


def verify_paddle_model_content(artifact_key: str, root: Path) -> None:
    """验证固定 Paddle artifact 的模型格式与可加载内容身份。"""
    if artifact_key not in PADDLE_ARTIFACT_IDS:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "未知 Paddle artifact key",
        )
    _scan_model_tree_for_lfs(root)
    if artifact_key in _PADDLE_INFERENCE_KEYS:
        _verify_pir_inference_artifact(artifact_key, root)
        return
    _verify_vl_recognition_artifact(root)


def _reject_duplicate_json_pairs(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON key 重复")
        result[key] = value
    return result


def _read_profile(path: Path) -> tuple[bytes, PaddleRuntimeProfile]:
    try:
        path_stat = path.lstat()
        if (
            not stat.S_ISREG(path_stat.st_mode)
            or stat.S_ISLNK(path_stat.st_mode)
            or path_stat.st_size > _MAX_PROFILE_BYTES
        ):
            raise PaddleProfileError(
                "RUNTIME_MANIFEST_INVALID",
                "Paddle profile 文件类型或大小无效",
            )
        payload = path.read_bytes()
        parsed = json.loads(
            payload,
            object_pairs_hook=_reject_duplicate_json_pairs,
        )
        return payload, PaddleRuntimeProfile.model_validate(parsed)
    except PaddleProfileError:
        raise
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        ValidationError,
        ValueError,
    ) as exc:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle profile 格式无效",
        ) from exc


def _prefix_file(prefix: Path, relative: PurePosixPath, *, executable: bool) -> Path:
    path = prefix / relative.as_posix()
    try:
        path_stat = path.lstat()
    except OSError as exc:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle profile 声明文件不可访问",
        ) from exc
    if (
        not stat.S_ISREG(path_stat.st_mode)
        or stat.S_ISLNK(path_stat.st_mode)
        or (executable and not os.access(path, os.X_OK))
    ):
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle profile 声明文件类型无效",
        )
    return path


def _installed_distribution_versions(interpreter: Path) -> dict[str, str]:
    probe = (
        "import importlib.metadata as m,json,sysconfig;"
        "roots=sorted({sysconfig.get_path('purelib'),"
        "sysconfig.get_path('platlib')});"
        "print(json.dumps(sorted((d.metadata['Name'],d.version) "
        "for d in m.distributions(path=roots)),separators=(',',':')))"
    )
    environment = {
        "LC_ALL": "C",
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    try:
        result = subprocess.run(  # noqa: S603 - 固定 prefix 解释器
            (str(interpreter), "-B", "-I", "-c", probe),
            cwd=interpreter.parent.parent,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        parsed = cast(object, json.loads(result.stdout))
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise PaddleProfileError(
            "RUNTIME_VERSION_MISMATCH",
            "无法探测 Paddle runtime distribution",
        ) from exc
    if not isinstance(parsed, list):
        raise PaddleProfileError(
            "RUNTIME_VERSION_MISMATCH",
            "Paddle runtime distribution probe 无效",
        )
    versions: dict[str, str] = {}
    for item in parsed:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not all(isinstance(value, str) for value in item)
        ):
            raise PaddleProfileError(
                "RUNTIME_VERSION_MISMATCH",
                "Paddle runtime distribution probe 无效",
            )
        name, version = cast(list[str], item)
        normalized = _WHEEL_NAME_NORMALIZE.sub("-", name).lower()
        if normalized in versions:
            raise PaddleProfileError(
                "RUNTIME_VERSION_MISMATCH",
                "Paddle runtime distribution 重复",
            )
        versions[normalized] = version
    return versions


def _verify_environment(
    prefix: Path,
    environment: PaddleEnvironmentManifest,
) -> Path:
    interpreter = _prefix_file(
        prefix,
        PurePosixPath(environment.interpreter),
        executable=True,
    )
    expected = _wheel_versions(environment.wheels)
    actual = _installed_distribution_versions(interpreter)
    if actual != expected:
        raise PaddleProfileError(
            "RUNTIME_VERSION_MISMATCH",
            "Paddle runtime distribution 与 profile 不一致",
        )
    return interpreter


def load_and_verify_paddle_profile(
    profile_path: Path,
    *,
    prefix: Path,
    expected_id: str,
    expected_revision: str,
    expected_digest: str,
) -> VerifiedPaddleProfile:
    """加载并验证 profile、两套环境及八个模型目录。"""
    expected_path = prefix / PADDLE_PROFILE_RELATIVE_PATH.as_posix()
    if profile_path != expected_path:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle profile 未使用固定 release path",
        )
    payload, profile = _read_profile(profile_path)
    digest = hashlib.sha256(payload).hexdigest()
    if (
        profile.profile.id != expected_id
        or profile.profile.revision != expected_revision
        or digest != expected_digest
    ):
        raise PaddleProfileError(
            "MODEL_VERSION_MISMATCH",
            "Paddle profile 身份与 runtime manifest 不一致",
        )

    client_python = _verify_environment(prefix, profile.environments.client)
    server_python = _verify_environment(prefix, profile.environments.server)
    backend_config = _prefix_file(
        prefix,
        PurePosixPath(profile.server.backend_config),
        executable=False,
    )
    model_dirs: dict[str, Path] = {}
    for artifact in profile.artifacts:
        model_dir = prefix / artifact.path
        verify_paddle_model_content(artifact.key, model_dir)
        identity = compute_model_tree(model_dir)
        if (
            identity.digest != artifact.digest
            or identity.file_count != artifact.file_count
            or identity.total_bytes != artifact.total_bytes
        ):
            raise PaddleProfileError(
                "MODEL_VERSION_MISMATCH",
                "Paddle 模型树与 profile 不一致",
            )
        model_dirs[artifact.key] = model_dir
    return VerifiedPaddleProfile(
        profile=profile,
        path=profile_path,
        digest=digest,
        client_python=client_python,
        server_python=server_python,
        server_backend_config=backend_config,
        model_dirs=model_dirs,
    )


def _required_version(
    wheels: Sequence[PaddleWheelArtifact],
    name: str,
) -> str:
    versions = _wheel_versions(wheels)
    version = versions.get(name)
    if version is None:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle wheel 集缺少关键 distribution",
        )
    return version


def build_paddle_profile_payload(
    *,
    profile_id: str,
    profile_revision: str,
    client_wheels: Sequence[PaddleWheelArtifact],
    server_wheels: Sequence[PaddleWheelArtifact],
    artifacts: Sequence[PaddleModelArtifact],
    server_backend_config: str,
    server_model_name: str,
    server_pipeline_version: str,
) -> dict[str, object]:
    """由已验证 staging 输入构造唯一规范 profile JSON payload。"""
    artifact_ids = {artifact.key: artifact.id for artifact in artifacts}
    vl_artifacts = tuple(
        artifact for artifact in artifacts if artifact.key == "vl-recognition"
    )
    if (
        artifact_ids != PADDLE_ARTIFACT_IDS
        or len(vl_artifacts) != 1
        or vl_artifacts[0].id != PADDLE_VL_ARTIFACT_ID
        or server_model_name != PADDLE_VL_SERVER_MODEL_NAME
        or server_pipeline_version != PADDLE_VL_PIPELINE_VERSION
    ):
        raise PaddleProfileError(
            "MODEL_VERSION_MISMATCH",
            "Paddle VL 模型与 pipeline version 不一致",
        )
    client_versions = _wheel_versions(client_wheels)
    paddle_names = tuple(
        name
        for name in ("paddlepaddle", "paddlepaddle-gpu")
        if name in client_versions
    )
    if len(paddle_names) != 1:
        raise PaddleProfileError(
            "RUNTIME_MANIFEST_INVALID",
            "Paddle client wheel 集缺少唯一 PaddlePaddle distribution",
        )
    profile = PaddleRuntimeProfile(
        schema_version=2,
        profile=PaddleProfileIdentity(
            id=profile_id,
            revision=profile_revision,
            capabilities=cast(
                tuple[Literal["basic", "structure", "vl"], ...],
                PADDLE_CAPABILITIES,
            ),
        ),
        environments=PaddleEnvironmentsManifest(
            client=PaddleEnvironmentManifest(
                interpreter=PADDLE_CLIENT_INTERPRETER.as_posix(),
                wheels=tuple(client_wheels),
            ),
            server=PaddleEnvironmentManifest(
                interpreter=PADDLE_SERVER_INTERPRETER.as_posix(),
                wheels=tuple(server_wheels),
            ),
        ),
        runtime_versions=PaddleRuntimeVersions(
            paddlepaddle=client_versions[paddle_names[0]],
            paddleocr=_required_version(client_wheels, "paddleocr"),
            paddlex=_required_version(client_wheels, "paddlex"),
            torch=_required_version(server_wheels, "torch"),
            vllm=_required_version(server_wheels, "vllm"),
        ),
        server=PaddleServerManifest(
            backend_config=server_backend_config,
            model_name=server_model_name,
            pipeline_version=PADDLE_VL_PIPELINE_VERSION,
        ),
        artifacts=tuple(artifacts),
        slots=PaddleSlots(**PADDLE_SLOT_TO_ARTIFACT),
    )
    return cast(dict[str, object], profile.model_dump(mode="json"))


__all__ = [
    "MODEL_TREE_DIGEST_ALGORITHM",
    "PADDLE_ARTIFACT_IDS",
    "PADDLE_ARTIFACT_KEYS",
    "PADDLE_ARTIFACT_REVISIONS",
    "PADDLE_CLIENT_INTERPRETER",
    "PADDLE_MODELS_RELATIVE_ROOT",
    "PADDLE_PROFILE_ID",
    "PADDLE_PROFILE_RELATIVE_PATH",
    "PADDLE_PROFILE_REVISION",
    "PADDLE_SERVER_REQUIRED_DISTRIBUTIONS",
    "PADDLE_SERVER_INTERPRETER",
    "PADDLE_SLOT_TO_ARTIFACT",
    "PADDLE_VL_ARTIFACT_ID",
    "PADDLE_VL_PIPELINE_VERSION",
    "PADDLE_VL_SERVER_MODEL_NAME",
    "ModelTreeIdentity",
    "PaddleModelArtifact",
    "PaddleProfileError",
    "PaddleRuntimeProfile",
    "PaddleWheelArtifact",
    "VerifiedPaddleProfile",
    "build_paddle_profile_payload",
    "compute_model_tree",
    "load_and_verify_paddle_profile",
    "verify_paddle_model_content",
]
