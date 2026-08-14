# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""从干净 base tar 与已验证 runtime prefix 构建内部-only ``.wsl``。"""

from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import json
import os
import platform
import posixpath
import re
import shutil
import stat
import struct
import tarfile
import tempfile
import uuid
import zlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from email.parser import Parser
from email.policy import compat32
from pathlib import Path, PurePosixPath
from typing import IO, Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from pydantic import model_validator

from docrestore.runtime.dependencies import (
    DEFAULT_DEPENDENCIES_RELATIVE_PATH,
    RuntimeDependencies,
    RuntimeDependenciesError,
    load_runtime_dependencies,
    verify_control_pyvenv,
)
from docrestore.runtime.manifest import (
    DEFAULT_MANIFEST_RELATIVE_PATH,
    PADDLE_SERVER_BOOTSTRAP_RELEASE_PATH,
    RuntimeManifest,
    RuntimeManifestError,
    WORKER_RELEASE_PATHS,
    load_runtime_manifest,
    verify_runtime_manifest,
)
from docrestore.runtime.paddle_profile import (
    PADDLE_ARTIFACT_KEYS,
    PADDLE_CLIENT_INTERPRETER,
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_RELATIVE_PATH,
    PADDLE_PROFILE_REVISION,
    PADDLE_SERVER_INTERPRETER,
    PaddleProfileError,
    PaddleRuntimeProfile,
    compute_model_tree,
    verify_paddle_model_content,
)


ARTIFACT_FILENAME = "DocRestoreProRuntime.wsl"
INVENTORY_FILENAME = "artifact-inventory.json"
SBOM_FILENAME = "sbom.cdx.json"
NOTICES_INPUT_FILENAME = "notices-input.json"
INTERNAL_MARKER_FILENAME = "INTERNAL-ONLY.txt"

_PROVENANCE_SCHEMA_VERSION = 2
_INVENTORY_SCHEMA_VERSION = 1
_MAX_ARCHIVE_MEMBERS = 1_000_000
_MAX_BASE_ARCHIVE_BYTES = 64 * 1024 * 1024 * 1024
_MAX_EXPANDED_BYTES = 128 * 1024 * 1024 * 1024
_MAX_PROVENANCE_BYTES = 64 * 1024 * 1024
_MAX_NOTICE_BYTES = 32 * 1024 * 1024
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SAFE_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}$")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_BUILDER_SOURCE = "docrestore-rootfs-builder"
_BUILDER_LICENSE = "LicenseRef-DocRestore-Commercial"
# 默认签名也会扫描安装后的 builder 源码，因此 marker 继续分段构造；
# 只有带合法 Base64 body 和对应 END 的完整 block 才属于私钥泄漏。
_PRIVATE_KEY_BLOCKS = tuple(
    (
        label,
        b"-----" + b"BEGIN " + label + b"-----",
        b"-----" + b"END " + label + b"-----",
    )
    for label in (
        b"PRIVATE KEY",
        b"ENCRYPTED PRIVATE KEY",
        b"RSA PRIVATE KEY",
        b"DSA PRIVATE KEY",
        b"EC PRIVATE KEY",
        b"OPENSSH PRIVATE KEY",
        b"PGP PRIVATE KEY BLOCK",
    )
)
_PRIVATE_KEY_HEADER_OVERLAP = max(len(begin) for _, begin, _ in _PRIVATE_KEY_BLOCKS)
_MAX_PRIVATE_KEY_BLOCK_BYTES = 16 * 1024 * 1024
_BASE64_ALPHABET = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=",
)
# 内联 source map 需要大小写/ASCII 空白等价识别。名称与 scheme 同样分段
# 构造，避免规则源码随 wheel 安装后成为自己的命中 payload。
_INLINE_SOURCE_MAP_NAME = b"source" + b"mappingurl"
_INLINE_SOURCE_MAP_SCHEME = b"da" + b"ta:"
_INLINE_SOURCE_MAP_WHITESPACE = frozenset(b" \t\n\v\f\r")
_FORBIDDEN_PATH_PARTS = frozenset(
    {
        ".git",
        ".gnupg",
        ".hg",
        ".ssh",
        ".svn",
        ".cache",
        ".mypy_cache",
        ".nox",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "__pycache__",
        "benchmarks",
        "build",
        "node_modules",
        "test_images",
        "tests",
    },
)
_FORBIDDEN_FILE_SUFFIXES = frozenset(
    {".deb", ".debug", ".map", ".pyo", ".pyc", ".rpm", ".whl"},
)
_FORBIDDEN_CREDENTIAL_NAMES = frozenset(
    {
        ".npmrc",
        ".pypirc",
        ".env",
        ".netrc",
        "authorized_keys",
        "credentials",
        "credentials.json",
        "id_dsa",
        "id_ed25519",
        "id_ecdsa",
        "id_rsa",
        "secrets.json",
        "service-account.json",
    },
)
_FORBIDDEN_SOURCE_NAMES = frozenset(
    {
        ".gitattributes",
        ".gitignore",
        "agents.md",
        "claude.md",
        "package-lock.json",
        "package.json",
        "pyproject.toml",
        "tsconfig.json",
        "vite.config.ts",
    },
)
_COMPONENT_TYPES = frozenset(
    {
        "application",
        "container",
        "data",
        "device",
        "file",
        "firmware",
        "framework",
        "library",
        "machine-learning-model",
        "operating-system",
        "platform",
    },
)
_ENTRY_KINDS = ("directory", "file", "hardlink", "symlink")
_ALLOWED_PAX_HEADERS = frozenset({"linkpath", "mtime", "path", "size"})
_ALLOWED_PREFIX_TEST_FILES = frozenset(
    {
        PurePosixPath(
            "runtime/paddle-server/lib/python3.12/site-packages/"
            "numpy/_core/tests/_natype.py",
        ),
    },
)
_ALLOWED_PREFIX_CREDENTIAL_DIRECTORY = PurePosixPath(
    "runtime/control/lib/python3.12/site-packages/"
    "litellm/proxy/_experimental/out/chat/credentials",
)
_ELF_MACHINE = {"x86_64": 62, "aarch64": 183}
_EXTERNAL_GPU_SONAMES = frozenset(
    {
        "libcuda.so.1",
        "libdxcore.so",
        "libnvidia-ml.so.1",
    },
)
_MAX_ELF_STRING_TABLE_BYTES = 64 * 1024 * 1024
_BASE_REMOVED_PATHS = (
    ".dockerenv",
    "etc/hostname",
    "etc/hosts",
    "etc/resolv.conf",
)
_BASE_CAPABILITIES = (
    "binutils",
    "fonts",
    "gcc",
    "libreoffice-impress",
    "libreoffice-writer",
    "pandoc",
    "python3.12",
    "python3.12-headers",
    "python3.12-venv",
)


class RootfsArtifactError(RuntimeError):
    """输入、rootfs 或审计 sidecar 不满足 fail-closed 契约。"""


class _ContentScanner:
    """跨 chunk 执行精确 marker、PEM 私钥与内联 source-map 扫描。"""

    def __init__(
        self,
        markers: Sequence[bytes],
        *,
        scan_private_keys: bool = True,
    ) -> None:
        self._markers = tuple(marker for marker in markers if marker)
        self._scan_private_keys = scan_private_keys
        self._overlap = (
            max(
                (len(marker) for marker in self._markers),
                default=1,
            )
            - 1
        )
        self._tail = b""
        self._private_key_tail = b""
        self._inline_stage = 0
        self._inline_index = 0

    @staticmethod
    def _find_private_key_header(
        payload: bytes,
        start: int,
    ) -> tuple[int, bytes, bytes] | None:
        match: tuple[int, bytes, bytes] | None = None
        for _, begin, end in _PRIVATE_KEY_BLOCKS:
            index = payload.find(begin, start)
            if index >= 0 and (match is None or index < match[0]):
                match = (index, begin, end)
        return match

    @staticmethod
    def _valid_private_key_body(payload: bytes) -> bool:
        encoded = bytearray()
        for line in payload.split(b"\n"):
            if line.endswith(b"\r"):
                line = line[:-1]
            if not line or any(byte not in _BASE64_ALPHABET for byte in line):
                return False
            encoded.extend(line)
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return False
        return bool(decoded)

    def _scan_private_key_blocks(self, payload: bytes) -> None:
        combined = self._private_key_tail + payload
        search_from = 0
        while match := self._find_private_key_header(combined, search_from):
            begin_index, begin_marker, end_marker = match
            header_end = begin_index + len(begin_marker)
            if header_end == len(combined):
                self._private_key_tail = combined[begin_index:]
                return
            if combined[header_end] == ord("\n"):
                body_start = header_end + 1
            elif combined[header_end] == ord("\r"):
                if header_end + 1 == len(combined):
                    self._private_key_tail = combined[begin_index:]
                    return
                if combined[header_end + 1] != ord("\n"):
                    search_from = begin_index + 1
                    continue
                body_start = header_end + 2
            else:
                search_from = begin_index + 1
                continue

            end_index = combined.find(b"\n" + end_marker, body_start)
            if end_index < 0:
                if len(combined) - begin_index <= _MAX_PRIVATE_KEY_BLOCK_BYTES:
                    self._private_key_tail = combined[begin_index:]
                    return
                search_from = begin_index + 1
                continue
            if self._valid_private_key_body(combined[body_start:end_index]):
                raise RootfsArtifactError("泄漏扫描命中禁止内容")
            search_from = begin_index + 1

        self._private_key_tail = combined[-_PRIVATE_KEY_HEADER_OVERLAP:]

    @staticmethod
    def _ascii_lower(byte: int) -> int:
        return byte + 32 if 65 <= byte <= 90 else byte

    def _restart_inline_name(self, byte: int) -> None:
        self._inline_stage = 0
        self._inline_index = 1 if byte == _INLINE_SOURCE_MAP_NAME[0] else 0

    def _advance_inline_name(self, byte: int) -> None:
        if byte != _INLINE_SOURCE_MAP_NAME[self._inline_index]:
            self._restart_inline_name(byte)
            return
        self._inline_index += 1
        if self._inline_index == len(_INLINE_SOURCE_MAP_NAME):
            self._inline_stage = 1
            self._inline_index = 0

    def _scan_inline_source_map(self, payload: bytes) -> None:
        for raw_byte in payload:
            byte = self._ascii_lower(raw_byte)
            if self._inline_stage == 0:
                self._advance_inline_name(byte)
                continue

            if self._inline_stage == 1:
                if raw_byte in _INLINE_SOURCE_MAP_WHITESPACE:
                    continue
                if raw_byte == ord("="):
                    self._inline_stage = 2
                    self._inline_index = 0
                    continue
                self._restart_inline_name(byte)
                continue

            if self._inline_index == 0 and raw_byte in _INLINE_SOURCE_MAP_WHITESPACE:
                continue
            if byte == _INLINE_SOURCE_MAP_SCHEME[self._inline_index]:
                self._inline_index += 1
                if self._inline_index == len(_INLINE_SOURCE_MAP_SCHEME):
                    raise RootfsArtifactError("泄漏扫描命中禁止内容")
            else:
                self._restart_inline_name(byte)

    def scan(self, payload: bytes) -> None:
        """扫描一段输入，并保留精确及语义模式的跨段上下文。"""
        combined = self._tail + payload
        if any(marker in combined for marker in self._markers):
            raise RootfsArtifactError("泄漏扫描命中禁止内容")
        self._tail = combined[-self._overlap :] if self._overlap > 0 else b""
        if self._scan_private_keys:
            self._scan_private_key_blocks(payload)
        self._scan_inline_source_map(payload)


def _public_text(value: str, *, label: str, max_length: int = 512) -> str:
    """校验会进入 sidecar 的公开字段，不接受控制字符或空值。"""
    if not value or len(value) > max_length:
        raise ValueError(f"{label}长度无效")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{label}包含控制字符")
    return value


def _audit_text(value: str, *, label: str) -> str:
    validated = _public_text(value, label=label)
    if validated.strip().casefold() in {
        "n/a",
        "noassertion",
        "none",
        "not-applicable",
        "tbd",
        "unknown",
    }:
        raise ValueError(f"{label}不得使用未解析占位值")
    return validated


def _relative_path(value: str, *, label: str) -> str:
    """校验严格、规范的 root-relative POSIX 路径。"""
    if not value or "\\" in value or value.startswith("/"):
        raise ValueError(f"{label}必须是相对 POSIX 路径")
    if value.endswith("/") or "//" in value:
        raise ValueError(f"{label}不是规范路径")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label}不是 UTF-8 路径") from exc
    if len(encoded) > 4095:
        raise ValueError(f"{label}超过 guest PATH_MAX")
    path = PurePosixPath(value)
    if (
        not path.parts
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(len(part.encode("utf-8")) > 255 for part in path.parts)
        or any(any(ord(character) < 32 for character in part) for part in path.parts)
        or path.as_posix() != value
    ):
        raise ValueError(f"{label}包含非法路径段")
    return value


class ProvenanceFile(BaseModel):
    """base/prefix 单个非目录输入的审计身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    scope: Literal["base-rootfs", "runtime-prefix"]
    path: str
    sha256: str
    source: str
    version: str
    license: str
    kind: Literal["file", "symlink", "hardlink"] | None = None
    owner: str | None = None

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _relative_path(value, label="provenance file path")

    @field_validator("sha256")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("provenance file sha256 无效")
        return value

    @field_validator("source", "version", "license")
    @classmethod
    def _validate_public_text(cls, value: str, info: object) -> str:
        return _audit_text(
            value,
            label=str(getattr(info, "field_name", "provenance field")),
        )

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _audit_text(value, label="provenance owner")


class ProvenanceComponent(BaseModel):
    """生成 CycloneDX 技术骨架的显式组件输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    bom_ref: str
    type: str
    name: str
    version: str
    source: str
    licenses: tuple[str, ...]
    sha256: str

    @field_validator("licenses", mode="before")
    @classmethod
    def _json_array_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list):
            raise ValueError("component licenses 必须是 JSON array")
        return tuple(value)

    @field_validator("bom_ref", "name", "version", "source")
    @classmethod
    def _validate_text(cls, value: str, info: object) -> str:
        field_name = str(getattr(info, "field_name", "component field"))
        if field_name in {"source", "version"}:
            return _audit_text(value, label=field_name)
        return _public_text(value, label=field_name)

    @field_validator("type")
    @classmethod
    def _validate_type(cls, value: str) -> str:
        if value not in _COMPONENT_TYPES:
            raise ValueError("component type 不属于 CycloneDX 类型集合")
        return value

    @field_validator("licenses")
    @classmethod
    def _validate_licenses(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or tuple(sorted(set(value))) != value:
            raise ValueError("component licenses 必须非空、去重且排序")
        return tuple(_audit_text(item, label="component license") for item in value)

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("component sha256 无效")
        return value


class ProvenanceNotice(BaseModel):
    """一份显式 notice 来源与稳定输出目标。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    target: str
    sha256: str
    source: str
    version: str
    license: str

    @field_validator("path", "target")
    @classmethod
    def _validate_path(cls, value: str, info: object) -> str:
        return _relative_path(
            value,
            label=str(getattr(info, "field_name", "notice path")),
        )

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("notice sha256 无效")
        return value

    @field_validator("source", "version", "license")
    @classmethod
    def _validate_text(cls, value: str, info: object) -> str:
        return _audit_text(
            value,
            label=str(getattr(info, "field_name", "notice field")),
        )


class BasePackageProvenance(BaseModel):
    """一个固定 ``.deb`` 及其最终安装树身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str
    version: str
    architecture: Literal["amd64", "arm64", "all"]
    source_kind: Literal["oci-layer", "deb"]
    deb_sha256: str | None = None
    installed_tree_sha256: str
    notice_target: str

    @field_validator("name", "version")
    @classmethod
    def _validate_text(cls, value: str, info: object) -> str:
        return _audit_text(value, label=str(getattr(info, "field_name", "package")))

    @field_validator("deb_sha256", "installed_tree_sha256")
    @classmethod
    def _validate_hash(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("base package SHA-256 无效")
        return value

    @field_validator("notice_target")
    @classmethod
    def _validate_notice_target(cls, value: str) -> str:
        return _relative_path(value, label="base package notice target")

    @model_validator(mode="after")
    def _validate_source_identity(self) -> BasePackageProvenance:
        if (self.source_kind == "deb") != (self.deb_sha256 is not None):
            raise ValueError("deb package 必须且只能绑定 deb_sha256")
        return self


class BaseBuildProvenance(BaseModel):
    """受控 OCI + ``.deb`` base materializer 的完整输入绑定。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    recipe_version: Literal["ubuntu-oci-deb-v1"]
    base_rootfs_sha256: str
    oci_manifest_digest: str
    oci_config_digest: str
    oci_layer_digests: tuple[str, ...]
    oci_layer_diff_ids: tuple[str, ...]
    removed_paths: tuple[str, ...]
    cleanup_policy: Literal["ubuntu-oci-deb-cleanup-v1"]
    package_lock_sha256: str
    capabilities: tuple[str, ...]
    packages: tuple[BasePackageProvenance, ...]

    @field_validator(
        "oci_layer_digests",
        "oci_layer_diff_ids",
        "removed_paths",
        "capabilities",
        "packages",
        mode="before",
    )
    @classmethod
    def _arrays_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list):
            raise ValueError("base_build array 字段必须是 JSON array")
        return tuple(value)

    @field_validator("oci_manifest_digest", "oci_config_digest")
    @classmethod
    def _validate_oci_digest(cls, value: str) -> str:
        if not value.startswith("sha256:") or not _SHA256_PATTERN.fullmatch(value[7:]):
            raise ValueError("OCI descriptor digest 无效")
        return value

    @field_validator("oci_layer_digests", "oci_layer_diff_ids")
    @classmethod
    def _validate_oci_digests(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("OCI layer/diffID 不能为空")
        for digest in value:
            if not digest.startswith("sha256:") or not _SHA256_PATTERN.fullmatch(
                digest[7:],
            ):
                raise ValueError("OCI layer/diffID 无效")
        return value

    @field_validator("base_rootfs_sha256", "package_lock_sha256")
    @classmethod
    def _validate_package_lock_hash(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("package lock SHA-256 无效")
        return value

    @field_validator("removed_paths")
    @classmethod
    def _validate_removed_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        try:
            validated = tuple(
                _relative_path(path, label="base removed path") for path in value
            )
        except ValueError as exc:
            raise ValueError("base removed_paths 包含无效路径") from exc
        if validated != tuple(sorted(set(validated))) or not set(
            _BASE_REMOVED_PATHS
        ).issubset(validated):
            raise ValueError("base removed_paths 与 materializer 契约不一致")
        return validated

    @field_validator("capabilities")
    @classmethod
    def _validate_capabilities(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if value != _BASE_CAPABILITIES:
            raise ValueError("base capabilities 不完整或未固定排序")
        return value

    @field_validator("packages")
    @classmethod
    def _validate_packages(
        cls,
        value: tuple[BasePackageProvenance, ...],
    ) -> tuple[BasePackageProvenance, ...]:
        identities = tuple((item.name, item.architecture) for item in value)
        if not value or identities != tuple(sorted(identities)):
            raise ValueError("base packages 必须非空并按 name/architecture 排序")
        if len(identities) != len(set(identities)):
            raise ValueError("base package 身份重复")
        return value

    @model_validator(mode="after")
    def _validate_oci_layers(self) -> BaseBuildProvenance:
        if len(self.oci_layer_digests) != len(self.oci_layer_diff_ids):
            raise ValueError("OCI layers 与 diffIDs 数量不一致")
        return self


class RootfsProvenance(BaseModel):
    """rootfs builder 的完整、严格审计输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1, 2]
    base_build: BaseBuildProvenance | None = None
    files: tuple[ProvenanceFile, ...]
    components: tuple[ProvenanceComponent, ...]
    notices: tuple[ProvenanceNotice, ...]
    leak_markers: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_schema_extension(self) -> RootfsProvenance:
        if (self.schema_version == 2) != (self.base_build is not None):
            raise ValueError("schema v2 必须且只能携带 base_build")
        if self.base_build is not None:
            notice_targets = {notice.target for notice in self.notices}
            package_targets = {
                package.notice_target for package in self.base_build.packages
            }
            if not package_targets.issubset(notice_targets):
                raise ValueError("base package notice_target 未绑定 provenance notice")
        return self

    @field_validator("files", "components", "notices", "leak_markers", mode="before")
    @classmethod
    def _json_array_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list):
            raise ValueError("provenance array 字段必须是 JSON array")
        return tuple(value)

    @field_validator("files")
    @classmethod
    def _validate_files(
        cls,
        value: tuple[ProvenanceFile, ...],
    ) -> tuple[ProvenanceFile, ...]:
        if not value:
            raise ValueError("provenance files 不能为空")
        keys = tuple((item.scope, item.path) for item in value)
        if keys != tuple(sorted(keys)) or len(keys) != len(set(keys)):
            raise ValueError("provenance files 必须按 scope/path 排序且不重复")
        return value

    @field_validator("components")
    @classmethod
    def _validate_components(
        cls,
        value: tuple[ProvenanceComponent, ...],
    ) -> tuple[ProvenanceComponent, ...]:
        if not value:
            raise ValueError("provenance components 不能为空")
        refs = tuple(item.bom_ref for item in value)
        if refs != tuple(sorted(refs)) or len(refs) != len(set(refs)):
            raise ValueError("components 必须按 bom_ref 排序且不重复")
        return value

    @field_validator("notices")
    @classmethod
    def _validate_notices(
        cls,
        value: tuple[ProvenanceNotice, ...],
    ) -> tuple[ProvenanceNotice, ...]:
        if not value:
            raise ValueError("provenance notices 不能为空")
        targets = tuple(item.target for item in value)
        if targets != tuple(sorted(targets)) or len(targets) != len(set(targets)):
            raise ValueError("notices 必须按 target 排序且目标不重复")
        return value

    @field_validator("leak_markers")
    @classmethod
    def _validate_markers(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if value != tuple(sorted(set(value))):
            raise ValueError("leak_markers 必须去重且排序")
        for marker in value:
            _public_text(marker, label="leak marker", max_length=4096)
        return value


@dataclass(frozen=True, slots=True)
class RootfsArtifactSpec:
    """一次 Linux-only `.wsl` 内部 artifact 构建的全部显式输入。"""

    source_root: Path
    base_rootfs: Path
    runtime_prefix: Path
    provenance: Path
    target: Path
    artifact_version: str
    architecture: Literal["x86_64", "aarch64"]
    source_date_epoch: int


@dataclass(frozen=True, slots=True)
class RootfsArtifactResult:
    """构建成功后的稳定摘要。"""

    target: Path
    artifact_path: Path
    artifact_sha256: str
    inventory_path: Path
    sbom_path: Path
    notices_input_path: Path
    member_count: int


EntryKind = Literal["directory", "file", "hardlink", "symlink"]


@dataclass(slots=True)
class _Entry:
    """不按 archive 路径落宿主盘的规范 rootfs member。"""

    path: PurePosixPath
    kind: EntryKind
    payload: Path | None
    linkname: str
    sha256: str
    size: int
    mode: int
    uid: int
    gid: int
    mtime: int
    source: str
    version: str
    license: str


@dataclass(frozen=True, slots=True)
class _ValidatedInputs:
    source_root: Path
    base_rootfs: Path
    runtime_prefix: Path
    provenance_path: Path
    provenance: RootfsProvenance
    target: Path
    base_rootfs_sha256: str
    builder_revision_sha256: str
    dependencies: RuntimeDependencies
    provenance_sha256: str
    runtime_dependencies_sha256: str
    runtime_version: str
    runtime_manifest_sha256: str


@dataclass(frozen=True, slots=True)
class _PrivateKeyScanException:
    """一个只能由固定供应链身份启用的整文件 PEM 扫描例外。"""

    path: PurePosixPath
    file_sha256: str
    file_owner: str
    file_source: str
    file_version: str
    file_license: str
    package_name: str
    package_architecture: str
    package_source_kind: str
    package_deb_sha256: str
    package_installed_tree_sha256: str
    package_notice_target: str
    package_lock_sha256: str
    component_bom_ref: str
    component_type: str
    component_source: str
    component_licenses: tuple[str, ...]


_GNUTLS_KAT_PEM_SCAN_EXCEPTION = _PrivateKeyScanException(
    path=PurePosixPath("usr/lib/x86_64-linux-gnu/libgnutls.so.30.37.1"),
    file_sha256="ddbae2995750875c07bc218d12a062d73f8250678f54dedda7e9be5068781c98",
    file_owner="dpkg:libgnutls30t64:amd64",
    file_source="ubuntu:libgnutls30t64",
    file_version="3.8.3-1.1ubuntu3.6",
    file_license="LicenseRef-Ubuntu-Package-Copyright",
    package_name="libgnutls30t64",
    package_architecture="amd64",
    package_source_kind="deb",
    package_deb_sha256=(
        "b8944756260c5ea6b7fac019745f931f905aa7a4df0763676b1b25c911b692e2"
    ),
    package_installed_tree_sha256=(
        "618a8e7d9d9a1eb36be4b2360983437f4134dbf456c1601212ad6a20a864291b"
    ),
    package_notice_target="libgnutls30t64-amd64.copyright",
    package_lock_sha256=(
        "9c7704d334a4cf3536cf63bdd47ccf470648ae02b10323e7f2822fb371c17384"
    ),
    component_bom_ref=("pkg:deb/ubuntu/libgnutls30t64@3.8.3-1.1ubuntu3.6?arch=amd64"),
    component_type="library",
    component_source="ubuntu",
    component_licenses=("LicenseRef-Ubuntu-Package-Copyright",),
)


def _private_key_scan_exception(
    path: PurePosixPath,
    inputs: _ValidatedInputs,
) -> _PrivateKeyScanException | None:
    """只为完整匹配的 GnuTLS KAT 供应链身份返回 PEM 扫描例外。"""
    exception = _GNUTLS_KAT_PEM_SCAN_EXCEPTION
    if path != exception.path:
        return None

    base_build = inputs.provenance.base_build
    file_record = next(
        (
            item
            for item in inputs.provenance.files
            if item.scope == "base-rootfs" and item.path == path.as_posix()
        ),
        None,
    )
    package = (
        next(
            (
                item
                for item in base_build.packages
                if (item.name, item.architecture)
                == (exception.package_name, exception.package_architecture)
            ),
            None,
        )
        if base_build is not None
        else None
    )
    component = next(
        (
            item
            for item in inputs.provenance.components
            if item.bom_ref == exception.component_bom_ref
        ),
        None,
    )
    if (
        base_build is None
        or file_record is None
        or package is None
        or component is None
        or base_build.package_lock_sha256 != exception.package_lock_sha256
        or (
            file_record.kind,
            file_record.sha256,
            file_record.owner,
            file_record.source,
            file_record.version,
            file_record.license,
        )
        != (
            "file",
            exception.file_sha256,
            exception.file_owner,
            exception.file_source,
            exception.file_version,
            exception.file_license,
        )
        or (
            package.name,
            package.version,
            package.architecture,
            package.source_kind,
            package.deb_sha256,
            package.installed_tree_sha256,
            package.notice_target,
        )
        != (
            exception.package_name,
            exception.file_version,
            exception.package_architecture,
            exception.package_source_kind,
            exception.package_deb_sha256,
            exception.package_installed_tree_sha256,
            exception.package_notice_target,
        )
        or (
            component.bom_ref,
            component.type,
            component.name,
            component.version,
            component.source,
            component.licenses,
            component.sha256,
        )
        != (
            exception.component_bom_ref,
            exception.component_type,
            exception.package_name,
            exception.file_version,
            exception.component_source,
            exception.component_licenses,
            exception.package_deb_sha256,
        )
    ):
        raise RootfsArtifactError("GnuTLS KAT PEM 扫描例外身份不匹配")
    return exception


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
    except OSError as exc:
        raise RootfsArtifactError("无法读取构建输入或输出") from exc
    return digest.hexdigest()


def _builder_revision_sha256() -> str:
    """绑定直接决定 rootfs 解析与 manifest 验证语义的模块源码。"""
    digest = hashlib.sha256()
    module_root = Path(__file__).parent
    for name in (
        "dependencies.py",
        "manifest.py",
        "paddle_profile.py",
        "rootfs.py",
    ):
        digest.update(name.encode("ascii"))
        digest.update(b"\0")
        digest.update(_sha256_file(module_root / name).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise RootfsArtifactError("JSON 包含重复字段")
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> object:
    raise RootfsArtifactError(f"JSON 包含非标准常量: {value}")


def _load_provenance(path: Path) -> RootfsProvenance:
    try:
        path_stat = path.lstat()
        if (
            not stat.S_ISREG(path_stat.st_mode)
            or path_stat.st_size > _MAX_PROVENANCE_BYTES
        ):
            raise RootfsArtifactError("provenance 必须是大小受限的普通文件")
        parsed = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_json_constant,
        )
        return RootfsProvenance.model_validate(parsed)
    except RootfsArtifactError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValidationError) as exc:
        raise RootfsArtifactError("provenance 无法读取或不符合 schema") from exc


def _verify_component_hash_bindings(
    provenance: RootfsProvenance,
    *,
    base_rootfs_sha256: str,
) -> None:
    """拒绝 SBOM component 自报未被任何构建输入绑定的摘要。"""
    trusted = {
        base_rootfs_sha256,
        *(item.sha256 for item in provenance.files),
        *(item.sha256 for item in provenance.notices),
    }
    base_build = provenance.base_build
    if base_build is not None:
        trusted.update(
            {
                base_build.base_rootfs_sha256,
                base_build.oci_manifest_digest.removeprefix("sha256:"),
                base_build.oci_config_digest.removeprefix("sha256:"),
                base_build.package_lock_sha256,
                *(
                    digest.removeprefix("sha256:")
                    for digest in (
                        *base_build.oci_layer_digests,
                        *base_build.oci_layer_diff_ids,
                    )
                ),
                *(package.installed_tree_sha256 for package in base_build.packages),
                *(
                    package.deb_sha256
                    for package in base_build.packages
                    if package.deb_sha256 is not None
                ),
            },
        )
    if any(component.sha256 not in trusted for component in provenance.components):
        raise RootfsArtifactError("provenance component SHA-256 未绑定构建输入")


def _reject_symlink_chain(path: Path, *, label: str) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise RootfsArtifactError(f"{label}必须是规范绝对路径")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            current_stat = current.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise RootfsArtifactError(f"无法检查{label}") from exc
        if stat.S_ISLNK(current_stat.st_mode):
            raise RootfsArtifactError(f"{label}不得经过符号链接")


def _canonical_source_root(path: Path) -> Path:
    candidate = path.expanduser()
    _reject_symlink_chain(candidate, label="source_root")
    try:
        resolved = candidate.resolve(strict=True)
        resolved_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise RootfsArtifactError("source_root 不存在或不可访问") from exc
    if not stat.S_ISDIR(resolved_stat.st_mode):
        raise RootfsArtifactError("source_root 不是目录")
    return resolved


def _source_file(source_root: Path, path: Path, *, label: str) -> Path:
    candidate = path if path.is_absolute() else source_root / path
    candidate = candidate.expanduser()
    if not candidate.is_absolute() or ".." in candidate.parts:
        raise RootfsArtifactError(f"{label}路径格式无效")
    if not candidate.is_relative_to(source_root):
        raise RootfsArtifactError(f"{label}必须位于 source_root 内")
    _reject_symlink_chain(candidate, label=label)
    try:
        resolved = candidate.resolve(strict=True)
        resolved_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise RootfsArtifactError(f"{label}不存在或不可访问") from exc
    if not resolved.is_relative_to(source_root) or not stat.S_ISREG(
        resolved_stat.st_mode,
    ):
        raise RootfsArtifactError(f"{label}必须是来源根内普通文件")
    return resolved


def _canonical_prefix(path: Path) -> Path:
    candidate = path.expanduser()
    _reject_symlink_chain(candidate, label="runtime_prefix")
    try:
        resolved = candidate.resolve(strict=True)
        resolved_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise RootfsArtifactError("runtime_prefix 不存在或不可访问") from exc
    if not stat.S_ISDIR(resolved_stat.st_mode):
        raise RootfsArtifactError("runtime_prefix 不是目录")
    return resolved


def _validate_target(path: Path) -> Path:
    candidate = path.expanduser()
    if not candidate.is_absolute() or ".." in candidate.parts or not candidate.name:
        raise RootfsArtifactError("target 必须是规范绝对目录")
    _reject_symlink_chain(candidate.parent, label="target 父目录")
    try:
        parent = candidate.parent.resolve(strict=True)
    except OSError as exc:
        raise RootfsArtifactError("target 父目录不存在") from exc
    target = parent / candidate.name
    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        return target
    if stat.S_ISLNK(target_stat.st_mode) or not stat.S_ISDIR(target_stat.st_mode):
        raise RootfsArtifactError("target 已存在且不是普通空目录")
    try:
        next(target.iterdir())
    except StopIteration:
        return target
    raise RootfsArtifactError("target 必须不存在或为空目录")


def _paths_overlap(first: Path, second: Path) -> bool:
    return (
        first == second or first.is_relative_to(second) or second.is_relative_to(first)
    )


def _metadata_identity(path: Path) -> tuple[str, str]:
    """从 distribution METADATA 读取唯一 Name/Version。"""
    try:
        path_stat = path.lstat()
        if (
            not stat.S_ISREG(path_stat.st_mode)
            or stat.S_ISLNK(path_stat.st_mode)
            or path_stat.st_size > 8 * 1024 * 1024
        ):
            raise RootfsArtifactError("runtime distribution METADATA 类型无效")
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RootfsArtifactError("无法读取 runtime distribution METADATA") from exc
    message = Parser(policy=compat32).parsestr(text, headersonly=True)
    names = message.get_all("Name", [])
    versions = message.get_all("Version", [])
    if (
        len(names) != 1
        or len(versions) != 1
        or not names[0].strip()
        or not versions[0].strip()
    ):
        raise RootfsArtifactError("runtime distribution METADATA 身份不唯一")
    return names[0].strip(), versions[0].strip()


def _normalise_distribution_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).casefold()


def _static_environment_versions(prefix: Path, environment: str) -> dict[str, str]:
    """不执行待交付代码，按 dist-info 静态闭合一个 venv distribution 集。"""
    site_packages = prefix / f"runtime/{environment}/lib/python3.12/site-packages"
    try:
        root_stat = site_packages.lstat()
        children = sorted(site_packages.glob("*.dist-info/METADATA"))
    except OSError as exc:
        raise RootfsArtifactError("无法枚举 Paddle runtime distribution") from exc
    if not stat.S_ISDIR(root_stat.st_mode) or stat.S_ISLNK(root_stat.st_mode):
        raise RootfsArtifactError("Paddle runtime site-packages 不是普通目录")
    versions: dict[str, str] = {}
    for metadata_path in children:
        name, version = _metadata_identity(metadata_path)
        normalized = _normalise_distribution_name(name)
        if normalized in versions:
            raise RootfsArtifactError("Paddle runtime distribution 身份重复")
        versions[normalized] = version
    if not versions:
        raise RootfsArtifactError("Paddle runtime distribution 集为空")
    return versions


def _verify_venv_interpreter(
    prefix: Path,
    *,
    environment: str,
    interpreter: PurePosixPath,
    dependencies: RuntimeDependencies,
) -> None:
    expected = PurePosixPath(f"runtime/{environment}/bin/python")
    if interpreter != expected:
        raise RootfsArtifactError("Paddle runtime interpreter 路径不固定")
    verify_control_pyvenv(
        prefix / f"runtime/{environment}/pyvenv.cfg",
        expected_version=dependencies.python.runtime.version,
    )
    executable_path = prefix / interpreter.as_posix()
    try:
        executable_stat = executable_path.lstat()
    except OSError as exc:
        raise RootfsArtifactError("Paddle runtime interpreter 不可读") from exc
    executable = dependencies.python.executable
    mode = _canonical_mode(interpreter, "file", executable_stat.st_mode)
    if (
        not stat.S_ISREG(executable_stat.st_mode)
        or stat.S_ISLNK(executable_stat.st_mode)
        or executable_stat.st_size != executable.size
        or f"{mode:04o}" != executable.mode
        or _sha256_file(executable_path) != executable.sha256
    ):
        raise RootfsArtifactError("Paddle runtime interpreter 与 base contract 不一致")


def _verify_paddle_release(  # noqa: C901 — profile 全契约需集中闭合
    prefix: Path,
    *,
    manifest: RuntimeManifest,
    dependencies: RuntimeDependencies,
) -> None:
    """静态复核 #46 的完整 Paddle-only 交付契约。"""
    if manifest.protocols.workers != {"paddle": "jsonl-v1"}:
        raise RootfsArtifactError("runtime_prefix 必须是 Paddle-only profile")
    required_models = tuple(model for model in manifest.models if model.required)
    if (
        len(manifest.models) != 1
        or len(required_models) != 1
        or required_models[0].engine != "paddle"
        or required_models[0].id != PADDLE_PROFILE_ID
        or required_models[0].revision != PADDLE_PROFILE_REVISION
    ):
        raise RootfsArtifactError("runtime_prefix 缺少唯一 required Paddle profile")

    file_roles = {item.path: item.role for item in manifest.files}
    expected_roles = {
        PADDLE_PROFILE_RELATIVE_PATH.as_posix(): "paddle-profile",
        WORKER_RELEASE_PATHS["paddle"].as_posix(): "worker",
        PADDLE_SERVER_BOOTSTRAP_RELEASE_PATH.as_posix(): "server-bootstrap",
    }
    if any(file_roles.get(path) != role for path, role in expected_roles.items()):
        raise RootfsArtifactError("runtime_prefix 缺少 Paddle worker/bootstrap/profile")

    profile_path = prefix / PADDLE_PROFILE_RELATIVE_PATH.as_posix()
    try:
        profile_stat = profile_path.lstat()
        if (
            not stat.S_ISREG(profile_stat.st_mode)
            or stat.S_ISLNK(profile_stat.st_mode)
            or profile_stat.st_size > 64 * 1024 * 1024
        ):
            raise RootfsArtifactError("Paddle profile 文件类型或大小无效")
        profile_payload = profile_path.read_bytes()
        profile = PaddleRuntimeProfile.model_validate(
            json.loads(
                profile_payload,
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_non_json_constant,
            ),
        )
    except RootfsArtifactError:
        raise
    except (OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise RootfsArtifactError("Paddle profile 格式无效") from exc
    if (
        hashlib.sha256(profile_payload).hexdigest()
        != required_models[0].manifest_digest
    ):
        raise RootfsArtifactError("Paddle profile 摘要与 runtime manifest 不一致")

    environments = (
        ("paddle-client", PADDLE_CLIENT_INTERPRETER, profile.environments.client),
        ("paddle-server", PADDLE_SERVER_INTERPRETER, profile.environments.server),
    )
    for environment, interpreter, declaration in environments:
        try:
            _verify_venv_interpreter(
                prefix,
                environment=environment,
                interpreter=interpreter,
                dependencies=dependencies,
            )
        except RuntimeDependenciesError as exc:
            raise RootfsArtifactError("Paddle runtime pyvenv 未通过验证") from exc
        expected_versions = {
            _normalise_distribution_name(wheel.name): wheel.version
            for wheel in declaration.wheels
        }
        if _static_environment_versions(prefix, environment) != expected_versions:
            raise RootfsArtifactError("Paddle runtime distribution 与 profile 不一致")

    backend_config = prefix / profile.server.backend_config
    try:
        config_stat = backend_config.lstat()
    except OSError as exc:
        raise RootfsArtifactError("Paddle server config 不可读") from exc
    if (
        not stat.S_ISREG(config_stat.st_mode)
        or stat.S_ISLNK(config_stat.st_mode)
        or file_roles.get(profile.server.backend_config) != "config"
    ):
        raise RootfsArtifactError("Paddle server config 未绑定到 config role")

    model_keys: list[str] = []
    for artifact in profile.artifacts:
        model_root = prefix / artifact.path
        try:
            verify_paddle_model_content(artifact.key, model_root)
            identity = compute_model_tree(model_root)
        except PaddleProfileError as exc:
            raise RootfsArtifactError("Paddle 模型内容未通过验证") from exc
        if (
            identity.digest != artifact.digest
            or identity.file_count != artifact.file_count
            or identity.total_bytes != artifact.total_bytes
        ):
            raise RootfsArtifactError("Paddle 模型 tree 与 profile 不一致")
        prefix_text = f"{artifact.path}/"
        if not any(
            path.startswith(prefix_text) and role == "paddle-model"
            for path, role in file_roles.items()
        ):
            raise RootfsArtifactError("Paddle 模型未绑定到 paddle-model role")
        model_keys.append(artifact.key)
    if tuple(model_keys) != PADDLE_ARTIFACT_KEYS:
        raise RootfsArtifactError("Paddle profile 未完整绑定六个固定模型")


def _verify_prefix(  # noqa: C901 — manifest、core 与内部发行门需共同验证
    prefix: Path,
) -> tuple[str, str, RuntimeDependencies, str]:
    manifest_path = prefix / DEFAULT_MANIFEST_RELATIVE_PATH.as_posix()
    manifest_sha256 = _sha256_file(manifest_path)
    try:
        manifest = load_runtime_manifest(manifest_path)
        verified = verify_runtime_manifest(
            prefix,
            manifest_path,
            installed_core_version=manifest.build.core_version,
        )
    except RuntimeManifestError as exc:
        raise RootfsArtifactError("runtime_prefix 未通过 #46 manifest 验证") from exc

    metadata_paths = [
        item.path
        for item in verified.manifest.files
        if item.path.endswith(".dist-info/METADATA")
        and "/docrestore-" in f"/{item.path.lower()}"
    ]
    if len(metadata_paths) != 1:
        raise RootfsArtifactError("runtime_prefix 缺少唯一 docrestore METADATA")
    try:
        metadata_text = (prefix / metadata_paths[0]).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RootfsArtifactError("无法读取 runtime_prefix core 元数据") from exc
    metadata_fields: dict[str, list[str]] = {}
    for line in metadata_text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        metadata_fields.setdefault(key.strip().lower(), []).append(value.strip())
    names = metadata_fields.get("name", [])
    versions = metadata_fields.get("version", [])
    if (
        len(names) != 1
        or names[0].casefold() != "docrestore"
        or versions != [manifest.build.core_version]
    ):
        raise RootfsArtifactError("runtime_prefix core 版本与 manifest 不一致")

    dependencies_path = prefix / DEFAULT_DEPENDENCIES_RELATIVE_PATH.as_posix()
    dependencies_sha256 = _sha256_file(dependencies_path)
    try:
        dependencies = load_runtime_dependencies(dependencies_path)
        verify_control_pyvenv(
            prefix / "runtime/control/pyvenv.cfg",
            expected_version=dependencies.python.runtime.version,
        )
    except RuntimeDependenciesError as exc:
        raise RootfsArtifactError("runtime_prefix dependencies 未通过验证") from exc
    if (
        dependencies.system.machine != dependencies.python.runtime.machine
        or dependencies.system.soabi != dependencies.python.runtime.soabi
    ):
        raise RootfsArtifactError("runtime_prefix system/Python ABI 不一致")

    _verify_paddle_release(
        prefix,
        manifest=verified.manifest,
        dependencies=dependencies,
    )

    control_python = prefix / "runtime/control/bin/python"
    try:
        control_stat = control_python.lstat()
    except OSError as exc:
        raise RootfsArtifactError("runtime_prefix control Python 不可读") from exc
    executable = dependencies.python.executable
    control_mode = _canonical_mode(
        PurePosixPath("control-python"),
        "file",
        control_stat.st_mode,
    )
    if (
        not stat.S_ISREG(control_stat.st_mode)
        or stat.S_ISLNK(control_stat.st_mode)
        or control_stat.st_size != executable.size
        or f"{control_mode:04o}" != executable.mode
        or _sha256_file(control_python) != executable.sha256
    ):
        raise RootfsArtifactError(
            "runtime_prefix control Python 与 base contract 不一致"
        )
    if _sha256_file(manifest_path) != manifest_sha256:
        raise RootfsArtifactError("runtime manifest 在验证期间发生变化")
    if _sha256_file(dependencies_path) != dependencies_sha256:
        raise RootfsArtifactError("runtime dependencies 在验证期间发生变化")
    return (
        manifest.build.runtime_version,
        manifest_sha256,
        dependencies,
        dependencies_sha256,
    )


def _validated_inputs(  # noqa: C901 — 全部显式输入须在写临时目录前闭合
    spec: RootfsArtifactSpec,
) -> _ValidatedInputs:
    if platform.system() != "Linux":
        raise RootfsArtifactError("rootfs artifact builder 仅支持 Linux")
    if not all(
        isinstance(path, Path)
        for path in (
            spec.source_root,
            spec.base_rootfs,
            spec.runtime_prefix,
            spec.provenance,
            spec.target,
        )
    ):
        raise RootfsArtifactError("rootfs artifact 路径输入类型无效")
    if not isinstance(spec.artifact_version, str):
        raise RootfsArtifactError("artifact_version 类型无效")
    if not isinstance(spec.architecture, str) or spec.architecture not in {
        "x86_64",
        "aarch64",
    }:
        raise RootfsArtifactError("architecture 仅接受 x86_64/aarch64")
    if not _SAFE_VERSION_PATTERN.fullmatch(spec.artifact_version):
        raise RootfsArtifactError("artifact_version 格式无效")
    if (
        isinstance(spec.source_date_epoch, bool)
        or not isinstance(spec.source_date_epoch, int)
        or spec.source_date_epoch < 0
        or spec.source_date_epoch > 0xFFFFFFFF
    ):
        raise RootfsArtifactError("source_date_epoch 超出 gzip 可表示范围")

    source_root = _canonical_source_root(spec.source_root)
    base_rootfs = _source_file(source_root, spec.base_rootfs, label="base_rootfs")
    provenance_path = _source_file(
        source_root,
        spec.provenance,
        label="provenance",
    )
    provenance_sha256 = _sha256_file(provenance_path)
    provenance = _load_provenance(provenance_path)
    if provenance.schema_version != _PROVENANCE_SCHEMA_VERSION:
        raise RootfsArtifactError("真实 rootfs artifact 必须使用 provenance schema v2")
    if _sha256_file(provenance_path) != provenance_sha256:
        raise RootfsArtifactError("provenance 在读取期间发生变化")
    base_rootfs_sha256 = _sha256_file(base_rootfs)
    _verify_component_hash_bindings(
        provenance,
        base_rootfs_sha256=base_rootfs_sha256,
    )
    runtime_prefix = _canonical_prefix(spec.runtime_prefix)
    target = _validate_target(spec.target)
    if any(
        _paths_overlap(target, source)
        for source in (source_root, base_rootfs, provenance_path, runtime_prefix)
    ):
        raise RootfsArtifactError("target 不得与任何输入重叠")
    (
        runtime_version,
        manifest_sha256,
        dependencies,
        dependencies_sha256,
    ) = _verify_prefix(runtime_prefix)
    if runtime_version != spec.artifact_version:
        raise RootfsArtifactError("artifact_version 必须等于 runtime manifest 版本")
    if dependencies.system.machine != spec.architecture:
        raise RootfsArtifactError("artifact architecture 与 Python contract 不一致")
    return _ValidatedInputs(
        source_root=source_root,
        base_rootfs=base_rootfs,
        runtime_prefix=runtime_prefix,
        provenance_path=provenance_path,
        provenance=provenance,
        target=target,
        base_rootfs_sha256=base_rootfs_sha256,
        builder_revision_sha256=_builder_revision_sha256(),
        dependencies=dependencies,
        provenance_sha256=provenance_sha256,
        runtime_dependencies_sha256=dependencies_sha256,
        runtime_version=runtime_version,
        runtime_manifest_sha256=manifest_sha256,
    )


def _archive_path(name: str, *, is_directory: bool) -> PurePosixPath | None:
    """规范 tar member name；只对根目录 ``.`` 返回 None。"""
    if not name or "\\" in name or name.startswith("/"):
        raise RootfsArtifactError("base tar 包含绝对或非 POSIX 路径")
    try:
        name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise RootfsArtifactError("base tar 路径不是 UTF-8") from exc
    while name.startswith("./"):
        name = name[2:]
    if is_directory:
        name = name.rstrip("/")
    if name in {"", "."}:
        if is_directory:
            return None
        raise RootfsArtifactError("base tar 根 member 类型无效")
    try:
        normalized = _relative_path(name, label="base tar member")
    except ValueError as exc:
        raise RootfsArtifactError("base tar 包含路径穿越或非规范路径") from exc
    return PurePosixPath(normalized)


def _resolve_parts(parts: Sequence[str]) -> PurePosixPath:
    stack: list[str] = []
    for part in parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if not stack:
                raise RootfsArtifactError("base tar link 越过 guest root")
            stack.pop()
            continue
        if (
            "\\" in part
            or any(ord(character) < 32 for character in part)
            or len(part.encode("utf-8")) > 255
        ):
            raise RootfsArtifactError("base tar link target 格式无效")
        stack.append(part)
    if not stack:
        raise RootfsArtifactError("base tar link target 指向 guest root")
    result = PurePosixPath(*stack)
    if len(result.as_posix().encode("utf-8")) > 4095:
        raise RootfsArtifactError("base tar link target 超过 guest PATH_MAX")
    return result


def _normalise_symlink(
    member_path: PurePosixPath,
    target: str,
) -> tuple[str, PurePosixPath]:
    if not target or "\\" in target or "\x00" in target:
        raise RootfsArtifactError("base tar symlink target 格式无效")
    try:
        if len(target.encode("utf-8")) > 4096:
            raise RootfsArtifactError("base tar symlink target 过长")
    except UnicodeEncodeError as exc:
        raise RootfsArtifactError("base tar symlink target 不是 UTF-8") from exc
    if target.startswith("/"):
        resolved = _resolve_parts(PurePosixPath(target.lstrip("/")).parts)
        return f"/{resolved.as_posix()}", resolved
    resolved = _resolve_parts((*member_path.parent.parts, *PurePosixPath(target).parts))
    start = member_path.parent.as_posix()
    canonical = posixpath.relpath(resolved.as_posix(), start=start)
    if len(canonical.encode("utf-8")) > 4096:
        raise RootfsArtifactError("base tar symlink canonical target 过长")
    return canonical, resolved


def _normalise_hardlink(target: str) -> PurePosixPath:
    if not target or target.startswith("/") or "\\" in target or "\x00" in target:
        raise RootfsArtifactError("base tar hardlink target 格式无效")
    while target.startswith("./"):
        target = target[2:]
    try:
        normalized = _relative_path(target, label="hardlink target")
    except ValueError as exc:
        raise RootfsArtifactError("base tar hardlink target 越界") from exc
    return PurePosixPath(normalized)


def _forbidden_path(path: PurePosixPath, *, is_directory: bool) -> bool:
    lowered_parts = tuple(part.lower() for part in path.parts)
    singular_test_directories = {"benchmark", "test"}
    if any(part in singular_test_directories for part in lowered_parts[:-1]) or (
        is_directory and lowered_parts[-1] in singular_test_directories
    ):
        return True
    if lowered_parts[0] == "home" and lowered_parts not in {
        ("home",),
        ("home", "docrestore"),
    }:
        return True
    if any(part in _FORBIDDEN_PATH_PARTS for part in lowered_parts):
        return True
    name = lowered_parts[-1]
    suffix_parts = name.split(".")[1:]
    if (
        name in _FORBIDDEN_CREDENTIAL_NAMES
        or name in _FORBIDDEN_SOURCE_NAMES
        or name.startswith(".env.")
        or "map" in suffix_parts
        or any(name.endswith(suffix) for suffix in _FORBIDDEN_FILE_SUFFIXES)
    ):
        return True
    prefixes = (
        ("root", ".cache"),
        ("var", "cache", "apt", "archives"),
        ("var", "cache", "dnf"),
        ("var", "cache", "pacman", "pkg"),
        ("var", "cache", "yum"),
        ("var", "lib", "apt", "lists"),
    )
    if any(lowered_parts[: len(prefix)] == prefix for prefix in prefixes):
        return True
    if (lowered_parts[:1] == ("tmp",) and len(lowered_parts) > 1) or (
        lowered_parts[:2] == ("var", "tmp") and len(lowered_parts) > 2
    ):
        return True
    if is_directory:
        return False
    return (
        len(lowered_parts) >= 3
        and lowered_parts[0] == "home"
        and lowered_parts[2] == ".cache"
    )


def is_forbidden_rootfs_path(
    path: PurePosixPath,
    *,
    is_directory: bool,
) -> bool:
    """返回路径是否违反 base/runtime rootfs 的统一交付门禁。"""
    return _forbidden_path(path, is_directory=is_directory)


def _forbidden_prefix_path(path: PurePosixPath) -> bool:
    """prefix 仅豁免 NumPy 在 import 时读取的单一源码文件。"""
    if path in _ALLOWED_PREFIX_TEST_FILES:
        return False
    return _forbidden_path(path, is_directory=False)


def _is_allowed_final_prefix_test_file(
    path: PurePosixPath,
    *,
    entry_kind: str,
    spec: RootfsArtifactSpec,
) -> bool:
    """仅识别当前 release 根下的精确 prefix regular file 例外。"""
    if entry_kind != "file":
        return False
    release_root = PurePosixPath("opt/docrestore/releases") / spec.artifact_version
    try:
        relative = path.relative_to(release_root)
    except ValueError:
        return False
    return relative in _ALLOWED_PREFIX_TEST_FILES


def _is_required_allowed_prefix_parent(
    path: PurePosixPath,
    *,
    entries: Mapping[PurePosixPath, _Entry],
    spec: RootfsArtifactSpec,
) -> bool:
    """允许已存在精确例外文件所必需的合成目录祖先。"""
    release_root = PurePosixPath("opt/docrestore/releases") / spec.artifact_version
    for relative in _ALLOWED_PREFIX_TEST_FILES:
        target = release_root / relative
        target_entry = entries.get(target)
        if (
            target_entry is not None
            and target_entry.kind == "file"
            and path in target.parents
        ):
            return True
    return False


def _is_allowed_final_litellm_credentials_directory(
    path: PurePosixPath,
    *,
    entry_kind: str,
    entries: Mapping[PurePosixPath, _Entry],
    spec: RootfsArtifactSpec,
) -> bool:
    """精确识别由非禁止静态 regular children 使用的 LiteLLM UI 目录。"""
    if entry_kind != "directory":
        return False
    release_root = PurePosixPath("opt/docrestore/releases") / spec.artifact_version
    target = release_root / _ALLOWED_PREFIX_CREDENTIAL_DIRECTORY
    if path != target:
        return False
    target_entry = entries.get(target)
    if target_entry is None or target_entry.kind != "directory":
        return False
    children = tuple(
        (child_path, child_entry)
        for child_path, child_entry in entries.items()
        if child_path.parent == target
    )
    return bool(children) and all(
        child_entry.kind == "file"
        and not _forbidden_path(child_path, is_directory=False)
        for child_path, child_entry in children
    )


def _scan_markers(handle: IO[bytes], markers: Sequence[bytes]) -> None:
    """跨 chunk 扫描敏感哨兵，不在异常中回显命中值。"""
    scanner = _ContentScanner(markers)
    while chunk := handle.read(1 << 20):
        scanner.scan(chunk)


def _copy_payload(
    source: IO[bytes],
    destination: Path,
    *,
    markers: Sequence[bytes],
    size_limit: int,
    scan_private_keys: bool = True,
) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    scanner = _ContentScanner(markers, scan_private_keys=scan_private_keys)
    try:
        with destination.open("xb") as target:
            while chunk := source.read(1 << 20):
                total += len(chunk)
                if total > size_limit:
                    raise RootfsArtifactError("输入文件超过大小上限")
                scanner.scan(chunk)
                digest.update(chunk)
                target.write(chunk)
    except OSError as exc:
        raise RootfsArtifactError("无法复制受审计输入") from exc
    return digest.hexdigest(), total


def _canonical_mode(path: PurePosixPath, kind: EntryKind, input_mode: int) -> int:
    if kind == "symlink":
        return 0o777
    if kind == "directory":
        if path.as_posix() in {"root"}:
            return 0o700
        if path.as_posix() in {"tmp", "var/tmp"}:
            return 0o1777
        return 0o755
    if path.as_posix() in {"etc/shadow", "etc/gshadow"}:
        return 0o600
    return 0o755 if input_mode & 0o111 else 0o644


def _base_markers(inputs: _ValidatedInputs) -> tuple[bytes, ...]:
    explicit = tuple(
        marker.encode("utf-8") for marker in inputs.provenance.leak_markers
    )
    paths = (
        os.fsencode(inputs.source_root),
        os.fsencode(inputs.runtime_prefix),
        os.fsencode(inputs.target),
    )
    return tuple(sorted({*explicit, *paths}))


def _read_base_archive(  # noqa: C901 — tar 类型与链接图均需逐分支拒绝
    inputs: _ValidatedInputs,
    spec: RootfsArtifactSpec,
    payload_root: Path,
) -> dict[PurePosixPath, _Entry]:
    markers = _base_markers(inputs)
    entries: dict[PurePosixPath, _Entry] = {}
    semantic_symlinks: dict[PurePosixPath, PurePosixPath] = {}
    total_bytes = 0
    try:
        base_stat = inputs.base_rootfs.stat(follow_symlinks=False)
        if base_stat.st_size > _MAX_BASE_ARCHIVE_BYTES:
            raise RootfsArtifactError("base tar 压缩输入超过大小上限")
        with inputs.base_rootfs.open("rb") as base_handle:
            is_gzip = base_handle.read(2) == b"\x1f\x8b"
        if is_gzip:
            archive = tarfile.open(inputs.base_rootfs, mode="r:gz")
        else:
            archive = tarfile.open(inputs.base_rootfs, mode="r:")
        with archive:
            if archive.pax_headers:
                raise RootfsArtifactError("base tar 不接受 global PAX headers")
            for index, member in enumerate(archive):
                if index >= _MAX_ARCHIVE_MEMBERS:
                    raise RootfsArtifactError("base tar member 数量超过上限")
                if getattr(member, "sparse", None):
                    raise RootfsArtifactError("base tar 不接受 sparse member")
                if set(member.pax_headers) - _ALLOWED_PAX_HEADERS:
                    raise RootfsArtifactError("base tar 包含未允许的 PAX metadata")
                if member.uname not in {"", "root"} or member.gname not in {
                    "",
                    "root",
                }:
                    raise RootfsArtifactError("base tar owner name 不是 root")
                is_directory = member.isdir()
                path = _archive_path(member.name, is_directory=is_directory)
                if path is None:
                    continue
                if path in entries:
                    raise RootfsArtifactError("base tar 包含重复 member 路径")
                if _forbidden_path(path, is_directory=is_directory):
                    raise RootfsArtifactError("base tar 路径命中发行排除规则")

                payload: Path | None = None
                linkname = ""
                size = 0
                content_hash = _EMPTY_SHA256
                if is_directory:
                    if member.size != 0:
                        raise RootfsArtifactError("base tar directory size 必须为零")
                    kind: EntryKind = "directory"
                elif member.isreg():
                    if (
                        member.size < 0
                        or total_bytes + member.size > _MAX_EXPANDED_BYTES
                    ):
                        raise RootfsArtifactError("base tar 展开大小超过上限")
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        raise RootfsArtifactError("base tar regular member 无法读取")
                    scan_exception = _private_key_scan_exception(path, inputs)
                    payload = payload_root / f"base-{index:08d}"
                    content_hash, size = _copy_payload(
                        extracted,
                        payload,
                        markers=markers,
                        size_limit=member.size,
                        scan_private_keys=scan_exception is None,
                    )
                    if size != member.size:
                        raise RootfsArtifactError("base tar member size 不一致")
                    if (
                        scan_exception is not None
                        and content_hash != scan_exception.file_sha256
                    ):
                        raise RootfsArtifactError(
                            "GnuTLS KAT PEM 扫描例外整文件 SHA-256 不匹配",
                        )
                    total_bytes += size
                    kind = "file"
                elif member.issym():
                    if member.size != 0:
                        raise RootfsArtifactError("base tar symlink size 必须为零")
                    kind = "symlink"
                    _, semantic = _normalise_symlink(path, member.linkname)
                    linkname = member.linkname
                    _scan_bytes(linkname.encode("utf-8"), markers)
                    semantic_symlinks[path] = semantic
                    content_hash = hashlib.sha256(linkname.encode("utf-8")).hexdigest()
                elif member.islnk():
                    if member.size != 0:
                        raise RootfsArtifactError("base tar hardlink size 必须为零")
                    kind = "hardlink"
                    linkname = _normalise_hardlink(member.linkname).as_posix()
                else:
                    raise RootfsArtifactError(
                        "base tar 包含 device/FIFO/socket 或未知 member 类型",
                    )
                entries[path] = _Entry(
                    path=path,
                    kind=kind,
                    payload=payload,
                    linkname=linkname,
                    sha256=content_hash,
                    size=size,
                    mode=_canonical_mode(path, kind, member.mode),
                    uid=0,
                    gid=0,
                    mtime=spec.source_date_epoch,
                    source="",
                    version="",
                    license="",
                )
    except RootfsArtifactError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise RootfsArtifactError("base_rootfs 不是可读取的 tar/gzip tar") from exc
    if _sha256_file(inputs.base_rootfs) != inputs.base_rootfs_sha256:
        raise RootfsArtifactError("base_rootfs 在读取期间发生变化")

    for path in entries:
        for parent in path.parents:
            if parent == PurePosixPath("."):
                continue
            ancestor = entries.get(parent)
            if ancestor is not None and ancestor.kind != "directory":
                raise RootfsArtifactError("base tar member 祖先不是目录")
        semantic_target = semantic_symlinks.get(path)
        if semantic_target is not None and semantic_target == path:
            raise RootfsArtifactError("base tar symlink 自引用")

    resolved_hardlinks: dict[PurePosixPath, _Entry] = {}
    for path, entry in entries.items():
        if entry.kind != "hardlink":
            continue
        current = path
        chain: list[PurePosixPath] = []
        seen: set[PurePosixPath] = set()
        while True:
            cached = resolved_hardlinks.get(current)
            if cached is not None:
                target = cached
                break
            if current in seen:
                raise RootfsArtifactError("base tar hardlink 循环")
            seen.add(current)
            candidate_target = entries.get(current)
            if candidate_target is None:
                raise RootfsArtifactError("base tar hardlink 目标不存在")
            target = candidate_target
            if target.kind == "file":
                break
            if target.kind != "hardlink":
                raise RootfsArtifactError("base tar hardlink 目标不是 regular file")
            chain.append(current)
            current = PurePosixPath(target.linkname)
        for chained_path in chain:
            chained = entries[chained_path]
            chained.sha256 = target.sha256
            chained.size = target.size
            chained.mode = target.mode
            resolved_hardlinks[chained_path] = target
    return entries


def _scan_bytes(payload: bytes, markers: Sequence[bytes]) -> None:
    _ContentScanner(markers).scan(payload)


def _attach_base_provenance(
    entries: Mapping[PurePosixPath, _Entry],
    provenance: RootfsProvenance,
) -> None:
    declared = {
        item.path: item for item in provenance.files if item.scope == "base-rootfs"
    }
    actual = {
        path.as_posix(): entry
        for path, entry in entries.items()
        if entry.kind != "directory"
    }
    if set(declared) != set(actual):
        raise RootfsArtifactError("base-rootfs provenance 未精确覆盖全部非目录 member")
    for path, entry in actual.items():
        record = declared[path]
        if entry.sha256 != record.sha256:
            raise RootfsArtifactError("base-rootfs provenance SHA-256 不匹配")
        actual_kind = entry.kind
        if record.kind is not None and record.kind != actual_kind:
            raise RootfsArtifactError("base-rootfs provenance kind 不匹配")
        entry.source = record.source
        entry.version = record.version
        entry.license = record.license


def _verify_base_build_provenance(  # noqa: C901 — owner/package闭包集中复核
    entries: Mapping[PurePosixPath, _Entry],
    inputs: _ValidatedInputs,
) -> None:
    """将 schema v2 的 base tar、owner 和 dpkg installed tree 重新闭合。"""
    base_build = inputs.provenance.base_build
    if base_build is None:
        return
    if base_build.base_rootfs_sha256 != inputs.base_rootfs_sha256:
        raise RootfsArtifactError("base_build 未绑定实际 base_rootfs")
    expected_package_architecture = (
        "amd64" if inputs.dependencies.system.machine == "x86_64" else "arm64"
    )
    if any(
        package.architecture not in {expected_package_architecture, "all"}
        for package in base_build.packages
    ):
        raise RootfsArtifactError("base package architecture 与 artifact 不一致")
    declared = {
        item.path: item
        for item in inputs.provenance.files
        if item.scope == "base-rootfs"
    }
    package_rows: dict[tuple[str, str], list[tuple[bytes, bytes]]] = {
        (package.name, package.architecture): [] for package in base_build.packages
    }
    for path, entry in entries.items():
        if entry.kind == "directory":
            continue
        record = declared[path.as_posix()]
        if record.kind is None or record.owner is None:
            raise RootfsArtifactError("schema v2 base file 缺少 kind/owner")
        if record.kind != entry.kind:
            raise RootfsArtifactError("schema v2 base file kind 不匹配")
        owner = record.owner
        if owner in {"oci-base"} or owner.startswith("generated-base:"):
            continue
        if not owner.startswith("dpkg:"):
            raise RootfsArtifactError("schema v2 base file owner 无效")
        owner_parts = owner.split(":")
        if len(owner_parts) != 3:
            raise RootfsArtifactError("schema v2 dpkg owner 格式无效")
        _, package_name, architecture = owner_parts
        package_key = (package_name, architecture)
        if package_key not in package_rows:
            raise RootfsArtifactError("schema v2 dpkg owner 未解析到 package")
        path_bytes = path.as_posix().encode("utf-8")
        row = (
            path_bytes
            + b"\0"
            + entry.kind.encode("ascii")
            + b"\0"
            + entry.sha256.encode("ascii")
            + b"\n"
        )
        package_rows[package_key].append((path_bytes, row))
    for package in base_build.packages:
        rows = package_rows[(package.name, package.architecture)]
        if not rows:
            raise RootfsArtifactError("base package 没有已安装 owner 文件")
        digest = hashlib.sha256()
        for _path, row in sorted(rows):
            digest.update(row)
        if digest.hexdigest() != package.installed_tree_sha256:
            raise RootfsArtifactError("base package installed tree 摘要不匹配")


def _validate_symlink_graph(entries: Mapping[PurePosixPath, _Entry]) -> None:
    semantic: dict[PurePosixPath, PurePosixPath] = {}
    for path, entry in entries.items():
        if entry.kind != "symlink":
            continue
        _, resolved = _normalise_symlink(path, entry.linkname)
        semantic[path] = resolved

    finished: set[PurePosixPath] = set()
    for path in semantic:
        current = path
        chain: set[PurePosixPath] = set()
        while current in semantic and current not in finished:
            if current in chain:
                raise RootfsArtifactError("base tar symlink 循环")
            chain.add(current)
            current = semantic[current]
        finished.update(chain)


def _materialise_hardlinks(entries: Mapping[PurePosixPath, _Entry]) -> None:
    """把 hardlink 规范成普通文件，避免后续 fixed overlay 改变其语义。"""
    for entry in entries.values():
        if entry.kind != "hardlink":
            continue
        target = entries[PurePosixPath(entry.linkname)]
        while target.kind == "hardlink":
            target = entries[PurePosixPath(target.linkname)]
        if target.kind != "file" or target.payload is None:
            raise RootfsArtifactError("base tar hardlink 无法物化")
        entry.kind = "file"
        entry.payload = target.payload
        entry.linkname = ""


def _validate_materialised_expanded_bytes(
    entries: Mapping[PurePosixPath, _Entry],
) -> None:
    """按 materialized regular 路径统一计费并限制最终 member 数。"""
    if len(entries) > _MAX_ARCHIVE_MEMBERS:
        raise RootfsArtifactError("rootfs member 数量超过上限")
    total_bytes = 0
    for entry in entries.values():
        if entry.kind != "file":
            continue
        if entry.size < 0 or total_bytes + entry.size > _MAX_EXPANDED_BYTES:
            raise RootfsArtifactError("rootfs 展开大小超过上限")
        total_bytes += entry.size


def _regular_bytes(entries: Mapping[PurePosixPath, _Entry]) -> int:
    """返回当前 materialized regular files 的逻辑展开字节。"""
    return sum(entry.size for entry in entries.values() if entry.kind == "file")


def _read_entry_text(
    entries: Mapping[PurePosixPath, _Entry],
    path: str,
) -> str:
    entry = entries.get(PurePosixPath(path))
    if entry is None or entry.kind != "file" or entry.payload is None:
        raise RootfsArtifactError(f"base rootfs 缺少普通文件 /{path}")
    if entry.size > 8 * 1024 * 1024:
        raise RootfsArtifactError(f"base rootfs /{path} 超过账户文件上限")
    try:
        return entry.payload.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RootfsArtifactError(f"base rootfs /{path} 不是 UTF-8 文本") from exc


def _account_rows(text: str, *, path: str, field_count: int) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        columns = line.split(":")
        if len(columns) != field_count or not columns[0]:
            raise RootfsArtifactError(f"base rootfs /{path} 账户记录格式无效")
        rows.append(columns)
    return rows


def _validate_password_fields(rows: Sequence[Sequence[str]], *, path: str) -> None:
    allowed = {"", "!", "*", "!!"}
    if any(len(row) < 2 or row[1] not in allowed for row in rows):
        raise RootfsArtifactError(f"base rootfs /{path} 含密码 hash")


def _resolve_guest_entry(
    entries: Mapping[PurePosixPath, _Entry],
    path: PurePosixPath,
) -> tuple[PurePosixPath, _Entry] | None:
    parts = path.parts[1:] if path.is_absolute() else path.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return None
    pending = list(parts)
    resolved: list[str] = []
    seen_states: set[tuple[str, ...]] = set()
    hops = 0
    while pending:
        part = pending.pop(0)
        candidate = PurePosixPath(*resolved, part)
        entry = entries.get(candidate)
        if entry is None:
            return None
        if entry.kind == "symlink":
            hops += 1
            if hops > 40:
                return None
            _, semantic = _normalise_symlink(candidate, entry.linkname)
            next_parts = (*semantic.parts, *pending)
            if next_parts in seen_states:
                return None
            seen_states.add(next_parts)
            pending = list(next_parts)
            resolved = []
            continue
        if pending and entry.kind != "directory":
            return None
        resolved.append(part)
    terminal = PurePosixPath(*resolved)
    entry = entries.get(terminal)
    if entry is None:
        return None
    return terminal, entry


def _resolve_guest_regular_entry(
    entries: Mapping[PurePosixPath, _Entry],
    path: PurePosixPath,
) -> tuple[PurePosixPath, _Entry] | None:
    resolved = _resolve_guest_entry(entries, path)
    if resolved is None or resolved[1].kind != "file":
        return None
    return resolved


@dataclass(frozen=True, slots=True)
class _ElfIdentity:
    """一个已按 guest 字节解析的动态 ELF 身份。"""

    machine: int
    interpreter: str | None
    needed: tuple[str, ...]
    rpath: tuple[str, ...]
    runpath: tuple[str, ...]


def _read_payload_at(payload: Path, offset: int, size: int) -> bytes:
    if offset < 0 or size < 0:
        raise RootfsArtifactError("ELF offset/size 无效")
    try:
        with payload.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(size)
    except OSError as exc:
        raise RootfsArtifactError("ELF payload 不可读取") from exc
    if len(data) != size:
        raise RootfsArtifactError("ELF payload 被截断")
    return data


def _elf_c_string(table: bytes, offset: int, *, label: str) -> str:
    if offset < 0 or offset >= len(table):
        raise RootfsArtifactError(f"ELF {label} string offset 越界")
    end = table.find(b"\0", offset)
    if end < 0:
        raise RootfsArtifactError(f"ELF {label} string 未终止")
    try:
        value = table[offset:end].decode("utf-8")
    except UnicodeError as exc:
        raise RootfsArtifactError(f"ELF {label} string 不是 UTF-8") from exc
    if not value or any(ord(character) < 32 for character in value):
        raise RootfsArtifactError(f"ELF {label} string 无效")
    return value


def _parse_elf(entry: _Entry) -> _ElfIdentity | None:  # noqa: C901
    """直接解析 ELF headers/dynamic table；不借用宿主 loader 或 ldd。"""
    if entry.kind != "file" or entry.payload is None or entry.size < 4:
        return None
    magic = _read_payload_at(entry.payload, 0, 4)
    if magic != b"\x7fELF":
        return None
    if entry.size < 16:
        raise RootfsArtifactError("ELF header 被截断")
    ident = _read_payload_at(entry.payload, 0, 16)
    elf_class = ident[4]
    if ident[5] != 1 or ident[6] != 1 or elf_class not in {1, 2}:
        raise RootfsArtifactError("ELF class/endianness/version 不受支持")
    if elf_class == 2:
        header_format = "<HHIQQQIHHHHHH"
        program_format = "<IIQQQQQQ"
        dynamic_format = "<qQ"
    else:
        header_format = "<HHIIIIIHHHHHH"
        program_format = "<IIIIIIII"
        dynamic_format = "<iI"
    header_size = struct.calcsize(header_format)
    fields = struct.unpack(
        header_format,
        _read_payload_at(entry.payload, 16, header_size),
    )
    machine = fields[1]
    program_offset = fields[4]
    declared_header_size = fields[7]
    program_entry_size = fields[8]
    program_count = fields[9]
    standard_header_size = 16 + header_size
    standard_program_size = struct.calcsize(program_format)
    if (
        declared_header_size != standard_header_size
        or (program_count and program_entry_size != standard_program_size)
        or program_count > 65_535
        or program_offset + program_count * program_entry_size > entry.size
    ):
        raise RootfsArtifactError("ELF program header table 无效")

    loads: list[tuple[int, int, int, int]] = []
    dynamic_segments: list[tuple[int, int]] = []
    interpreter_segments: list[tuple[int, int]] = []
    for index in range(program_count):
        raw = _read_payload_at(
            entry.payload,
            program_offset + index * program_entry_size,
            program_entry_size,
        )
        values = struct.unpack(program_format, raw)
        if elf_class == 2:
            segment_type = values[0]
            file_offset, virtual_address = values[2], values[3]
            file_size, memory_size = values[5], values[6]
        else:
            segment_type = values[0]
            file_offset, virtual_address = values[1], values[2]
            file_size, memory_size = values[4], values[5]
        if file_offset + file_size > entry.size or file_size > memory_size:
            raise RootfsArtifactError("ELF program segment 越界")
        if segment_type == 1:  # PT_LOAD
            loads.append((virtual_address, file_offset, file_size, memory_size))
        elif segment_type == 2:  # PT_DYNAMIC
            dynamic_segments.append((file_offset, file_size))
        elif segment_type == 3:  # PT_INTERP
            interpreter_segments.append((file_offset, file_size))
    if len(dynamic_segments) > 1 or len(interpreter_segments) > 1:
        raise RootfsArtifactError("ELF dynamic/interpreter segment 不唯一")

    interpreter: str | None = None
    if interpreter_segments:
        offset, size = interpreter_segments[0]
        if size <= 1 or size > 4096:
            raise RootfsArtifactError("ELF PT_INTERP 大小无效")
        raw_interpreter = _read_payload_at(entry.payload, offset, size)
        if raw_interpreter[-1:] != b"\0" or b"\0" in raw_interpreter[:-1]:
            raise RootfsArtifactError("ELF PT_INTERP 格式无效")
        try:
            interpreter = raw_interpreter[:-1].decode("utf-8")
        except UnicodeError as exc:
            raise RootfsArtifactError("ELF PT_INTERP 不是 UTF-8") from exc
        if not interpreter.startswith("/") or "\\" in interpreter:
            raise RootfsArtifactError("ELF PT_INTERP 不是绝对 guest 路径")

    if not dynamic_segments:
        return _ElfIdentity(machine, interpreter, (), (), ())
    dynamic_offset, dynamic_size = dynamic_segments[0]
    dynamic_entry_size = struct.calcsize(dynamic_format)
    if dynamic_size % dynamic_entry_size != 0:
        raise RootfsArtifactError("ELF dynamic table 大小无效")
    string_offsets: dict[int, list[int]] = {1: [], 15: [], 29: []}
    string_table_address: int | None = None
    string_table_size: int | None = None
    terminated = False
    for offset in range(0, dynamic_size, dynamic_entry_size):
        tag, value = struct.unpack(
            dynamic_format,
            _read_payload_at(
                entry.payload,
                dynamic_offset + offset,
                dynamic_entry_size,
            ),
        )
        if tag == 0:  # DT_NULL
            terminated = True
            break
        if tag in string_offsets:
            string_offsets[tag].append(value)
        elif tag == 5:  # DT_STRTAB
            if string_table_address is not None:
                raise RootfsArtifactError("ELF DT_STRTAB 重复")
            string_table_address = value
        elif tag == 10:  # DT_STRSZ
            if string_table_size is not None:
                raise RootfsArtifactError("ELF DT_STRSZ 重复")
            string_table_size = value
    if not terminated:
        raise RootfsArtifactError("ELF dynamic table 未终止")
    if string_table_address is None or string_table_size is None:
        raise RootfsArtifactError("ELF dynamic string table 声明不完整")
    if string_table_size <= 0 or string_table_size > _MAX_ELF_STRING_TABLE_BYTES:
        raise RootfsArtifactError("ELF dynamic string table 大小无效")
    table_offset: int | None = None
    for virtual_address, file_offset, file_size, _memory_size in loads:
        relative = string_table_address - virtual_address
        if 0 <= relative and relative + string_table_size <= file_size:
            candidate = file_offset + relative
            if table_offset is not None and table_offset != candidate:
                raise RootfsArtifactError("ELF DT_STRTAB 映射不唯一")
            table_offset = candidate
    if table_offset is None:
        raise RootfsArtifactError("ELF DT_STRTAB 不在 PT_LOAD 内")
    string_table = _read_payload_at(entry.payload, table_offset, string_table_size)

    needed = tuple(
        _elf_c_string(string_table, offset, label="DT_NEEDED")
        for offset in string_offsets[1]
    )
    rpath_values = tuple(
        _elf_c_string(string_table, offset, label="DT_RPATH")
        for offset in string_offsets[15]
    )
    runpath_values = tuple(
        _elf_c_string(string_table, offset, label="DT_RUNPATH")
        for offset in string_offsets[29]
    )
    if len(rpath_values) > 1 or len(runpath_values) > 1:
        raise RootfsArtifactError("ELF RPATH/RUNPATH 声明重复")
    return _ElfIdentity(
        machine=machine,
        interpreter=interpreter,
        needed=needed,
        rpath=tuple(rpath_values[0].split(":")) if rpath_values else (),
        runpath=tuple(runpath_values[0].split(":")) if runpath_values else (),
    )


def _canonical_elf_search_path(object_path: PurePosixPath, value: str) -> PurePosixPath:
    if not value:
        raise RootfsArtifactError("ELF RPATH/RUNPATH 不得包含空路径")
    origin = f"/{object_path.parent.as_posix()}"
    expanded = value
    for token in ("${ORIGIN}", "$ORIGIN"):
        if value == token or value.startswith(f"{token}/"):
            expanded = origin + value[len(token) :]
            break
    if "$" in expanded or not expanded.startswith("/") or "\\" in expanded:
        raise RootfsArtifactError("ELF RPATH/RUNPATH 包含不受支持的 token")
    return _resolve_parts(PurePosixPath(expanded.lstrip("/")).parts)


def _verify_native_elf_structure(  # noqa: C901 — 全 rootfs ELF 结构需集中校验
    entries: Mapping[PurePosixPath, _Entry],
    *,
    architecture: str,
) -> None:
    """验证 final base+prefix 的全部 ELF 结构和 guest 路径边界。"""
    if any(
        path.name in _EXTERNAL_GPU_SONAMES and entry.kind != "directory"
        for path, entry in entries.items()
    ):
        raise RootfsArtifactError("external GPU driver 不得打包进 rootfs")
    expected_machine = _ELF_MACHINE[architecture]
    identities: dict[PurePosixPath, _ElfIdentity] = {}
    for path, entry in entries.items():
        identity = _parse_elf(entry)
        if identity is None:
            continue
        if identity.machine != expected_machine:
            raise RootfsArtifactError("ELF machine 与 artifact architecture 不一致")
        if any("/" in soname or "\\" in soname for soname in identity.needed):
            raise RootfsArtifactError("ELF DT_NEEDED SONAME 携带路径")
        identities[path] = identity
    for path, identity in identities.items():
        for search_path in (*identity.rpath, *identity.runpath):
            canonical = _canonical_elf_search_path(path, search_path)
            resolved_directory = _resolve_guest_entry(entries, canonical)
            if resolved_directory is None or resolved_directory[1].kind != "directory":
                raise RootfsArtifactError(
                    "ELF RPATH/RUNPATH 未解析到 guest directory",
                )
        if identity.interpreter is not None:
            try:
                interpreter_path = PurePosixPath(
                    _relative_path(
                        identity.interpreter.lstrip("/"),
                        label="ELF PT_INTERP",
                    ),
                )
            except ValueError as exc:
                raise RootfsArtifactError("ELF PT_INTERP 路径无效") from exc
            resolved_interpreter = _resolve_guest_regular_entry(
                entries,
                interpreter_path,
            )
            if (
                resolved_interpreter is None
                or resolved_interpreter[0] not in identities
            ):
                raise RootfsArtifactError("ELF PT_INTERP 未解析到同架构 ELF")


def _verify_guest_file_identity(
    entries: Mapping[PurePosixPath, _Entry],
    *,
    path: str,
    resolved_path: str,
    sha256: str,
    size: int,
    mode: str,
) -> None:
    resolved = _resolve_guest_regular_entry(entries, PurePosixPath(path))
    if resolved is None:
        raise RootfsArtifactError("base Python contract 文件不可解析")
    terminal_path, terminal = resolved
    if (
        f"/{terminal_path.as_posix()}" != resolved_path
        or terminal.sha256 != sha256
        or terminal.size != size
        or f"{terminal.mode:04o}" != mode
    ):
        raise RootfsArtifactError("base Python contract 文件身份不匹配")


def _python_projection_excluded(relative: PurePosixPath) -> bool:
    if not relative.parts:
        return False
    if relative.parts[0] == "test" or "__pycache__" in relative.parts:
        return True
    return relative.suffix.lower() in {".pyc", ".pyo"}


def _python_stdlib_digest(  # noqa: C901 — 与冻结投影算法逐类型同构
    entries: Mapping[PurePosixPath, _Entry],
    root_path: str,
) -> tuple[str, int, int]:
    root = PurePosixPath(root_path.lstrip("/"))
    root_entry = entries.get(root)
    if root_entry is None or root_entry.kind != "directory":
        raise RootfsArtifactError("base Python stdlib root 不是普通目录")
    rows: list[tuple[bytes, bytes, int]] = []

    def append_row(
        relative_text: str,
        kind: str,
        mode: int,
        size: int,
        payload_hash: str,
        terminal_path: str = "-",
        terminal_mode: str = "-",
        terminal_size: str = "-",
        terminal_hash: str = "-",
    ) -> None:
        relative_bytes = relative_text.encode("utf-8")
        canonical = (
            relative_bytes
            + b"\0"
            + kind.encode("ascii")
            + b"\0"
            + f"{mode:04o}".encode("ascii")
            + b"\0"
            + str(size).encode("ascii")
            + b"\0"
            + payload_hash.encode("ascii")
            + b"\0"
            + terminal_path.encode("utf-8")
            + b"\0"
            + terminal_mode.encode("ascii")
            + b"\0"
            + terminal_size.encode("ascii")
            + b"\0"
            + terminal_hash.encode("ascii")
            + b"\n"
        )
        rows.append((relative_bytes, canonical, size if kind == "f" else 0))

    append_row(".", "d", 0o755, 0, _EMPTY_SHA256)
    for path, entry in entries.items():
        if root not in path.parents:
            continue
        relative = path.relative_to(root)
        if _python_projection_excluded(relative):
            continue
        relative_text = relative.as_posix()
        if entry.kind == "directory":
            append_row(relative_text, "d", 0o755, 0, _EMPTY_SHA256)
        elif entry.kind == "file":
            append_row(
                relative_text,
                "f",
                entry.mode,
                entry.size,
                entry.sha256,
            )
        elif entry.kind == "symlink":
            resolved = _resolve_guest_regular_entry(entries, path)
            if resolved is None:
                raise RootfsArtifactError("base Python stdlib symlink 不可解析")
            terminal_path, terminal = resolved
            target_bytes = entry.linkname.encode("utf-8")
            append_row(
                relative_text,
                "l",
                0o777,
                len(target_bytes),
                hashlib.sha256(target_bytes).hexdigest(),
                f"/{terminal_path.as_posix()}",
                f"{terminal.mode:04o}",
                str(terminal.size),
                terminal.sha256,
            )
        else:
            raise RootfsArtifactError("base Python stdlib member 类型无效")
    rows.sort(key=lambda row: row[0])
    digest = hashlib.sha256()
    regular_bytes = 0
    for _, canonical, file_size in rows:
        digest.update(canonical)
        regular_bytes += file_size
    return digest.hexdigest(), len(rows), regular_bytes


def _verify_python_base_contract(
    entries: Mapping[PurePosixPath, _Entry],
    inputs: _ValidatedInputs,
) -> None:
    python = inputs.dependencies.python
    executable = python.executable
    executable_path = PurePosixPath(executable.path.lstrip("/"))
    direct_executable = entries.get(executable_path)
    if direct_executable is None or direct_executable.kind != "file":
        raise RootfsArtifactError("base Python executable 必须是普通文件")
    _verify_guest_file_identity(
        entries,
        path=executable.path,
        resolved_path=executable.resolved_path,
        sha256=executable.sha256,
        size=executable.size,
        mode=executable.mode,
    )

    base = python.base_executable
    base_path = PurePosixPath(base.path.lstrip("/"))
    base_entry = entries.get(base_path)
    if (
        base_entry is None
        or base_entry.kind != "symlink"
        or base_entry.linkname != base.link_target
    ):
        raise RootfsArtifactError("base Python base_executable symlink 不匹配")
    _verify_guest_file_identity(
        entries,
        path=base.path,
        resolved_path=base.resolved_path,
        sha256=base.sha256,
        size=base.size,
        mode=base.mode,
    )

    stdlib = python.stdlib
    digest, entry_count, regular_bytes = _python_stdlib_digest(
        entries,
        stdlib.root,
    )
    if (
        digest != stdlib.digest
        or entry_count != stdlib.entry_count
        or regular_bytes != stdlib.regular_bytes
    ):
        raise RootfsArtifactError("base Python stdlib 投影与 contract 不一致")

    identities = (python.elf.interpreter, *python.elf.needed)
    for identity in identities:
        _verify_guest_file_identity(
            entries,
            path=identity.path,
            resolved_path=identity.resolved_path,
            sha256=identity.sha256,
            size=identity.size,
            mode=identity.mode,
        )


def _validate_base_wsl(  # noqa: C901 — WSL 账户与禁止项需一次性 fail-closed
    entries: Mapping[PurePosixPath, _Entry],
) -> tuple[list[list[str]], list[list[str]], list[list[str]], list[list[str]] | None]:
    if PurePosixPath("etc/resolv.conf") in entries:
        raise RootfsArtifactError("base rootfs 不得携带 /etc/resolv.conf")
    if _resolve_guest_regular_entry(entries, PurePosixPath("bin/sh")) is None:
        raise RootfsArtifactError("base rootfs 必须提供可解析的 /bin/sh")
    kernel_names = ("bzimage", "initramfs", "initrd", "kernel", "vmlinuz")
    for path, entry in entries.items():
        if entry.kind == "directory":
            continue
        name = path.name.lower()
        if (len(path.parts) == 1 or path.parts[0] == "boot") and name.startswith(
            kernel_names
        ):
            raise RootfsArtifactError("base rootfs 不得携带 kernel/initramfs")

    passwd = _account_rows(
        _read_entry_text(entries, "etc/passwd"),
        path="etc/passwd",
        field_count=7,
    )
    group = _account_rows(
        _read_entry_text(entries, "etc/group"),
        path="etc/group",
        field_count=4,
    )
    shadow = _account_rows(
        _read_entry_text(entries, "etc/shadow"),
        path="etc/shadow",
        field_count=9,
    )
    gshadow_entry = entries.get(PurePosixPath("etc/gshadow"))
    gshadow = None
    if gshadow_entry is not None:
        gshadow = _account_rows(
            _read_entry_text(entries, "etc/gshadow"),
            path="etc/gshadow",
            field_count=4,
        )
    _validate_password_fields(shadow, path="etc/shadow")
    if gshadow is not None:
        _validate_password_fields(gshadow, path="etc/gshadow")

    names = [row[0] for row in passwd]
    if len(names) != len(set(names)):
        raise RootfsArtifactError("base rootfs passwd 用户名重复")
    for row in passwd:
        if (
            row[1] not in {"", "!", "*", "!!", "x"}
            or not row[2].isdigit()
            or not row[3].isdigit()
            or str(int(row[2])) != row[2]
            or str(int(row[3])) != row[3]
        ):
            raise RootfsArtifactError("base rootfs passwd 密码字段或 UID/GID 无效")
    root_rows = [row for row in passwd if row[0] == "root"]
    if len(root_rows) != 1 or int(root_rows[0][2]) != 0:
        raise RootfsArtifactError("base rootfs 必须包含 UID 0 的唯一 root")
    if any(row[0] != "root" and int(row[2]) == 0 for row in passwd):
        raise RootfsArtifactError("base rootfs 含非 root 的 UID 0 身份")
    if any(row[0] != "docrestore" and row[2] == "1000" for row in passwd):
        raise RootfsArtifactError("base rootfs UID 1000 已被占用")
    existing_user = [row for row in passwd if row[0] == "docrestore"]
    if existing_user and existing_user[0][2:4] != ["1000", "1000"]:
        raise RootfsArtifactError("base rootfs docrestore 用户身份不兼容")

    group_names = [row[0] for row in group]
    if len(group_names) != len(set(group_names)):
        raise RootfsArtifactError("base rootfs group 组名重复")
    for row in group:
        if (
            row[1] not in {"", "!", "*", "!!", "x"}
            or not row[2].isdigit()
            or str(int(row[2])) != row[2]
        ):
            raise RootfsArtifactError("base rootfs group 密码字段或 GID 无效")
        if row[0] != "docrestore" and "docrestore" in row[3].split(","):
            raise RootfsArtifactError("base rootfs 已把 docrestore 加入附加组")
    if any(row[0] != "docrestore" and row[2] == "1000" for row in group):
        raise RootfsArtifactError("base rootfs GID 1000 已被占用")
    existing_group = [row for row in group if row[0] == "docrestore"]
    if existing_group and existing_group[0][2] != "1000":
        raise RootfsArtifactError("base rootfs docrestore 组身份不兼容")
    shadow_names = [row[0] for row in shadow]
    if len(shadow_names) != len(set(shadow_names)):
        raise RootfsArtifactError("base rootfs shadow 用户名重复")
    if shadow_names.count("root") != 1:
        raise RootfsArtifactError("base rootfs shadow 缺少唯一 root")
    if gshadow is not None:
        gshadow_names = [row[0] for row in gshadow]
        if len(gshadow_names) != len(set(gshadow_names)):
            raise RootfsArtifactError("base rootfs gshadow 组名重复")
        if any(
            row[0] != "docrestore"
            and ("docrestore" in row[2].split(",") or "docrestore" in row[3].split(","))
            for row in gshadow
        ):
            raise RootfsArtifactError("base rootfs gshadow 含 docrestore 附加组")
    return passwd, group, shadow, gshadow


def _prefix_files(prefix: Path) -> Iterator[tuple[Path, PurePosixPath]]:
    def walk(
        directory: Path,
        relative: PurePosixPath,
    ) -> Iterator[tuple[Path, PurePosixPath]]:
        try:
            children = sorted(os.scandir(directory), key=lambda child: child.name)
        except OSError as exc:
            raise RootfsArtifactError("无法遍历 runtime_prefix") from exc
        for child in children:
            child_path = Path(child.path)
            child_relative = relative / child.name
            try:
                child_stat = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise RootfsArtifactError("无法检查 runtime_prefix") from exc
            if stat.S_ISLNK(child_stat.st_mode):
                raise RootfsArtifactError("runtime_prefix 不得包含 symlink")
            if stat.S_ISDIR(child_stat.st_mode):
                yield from walk(child_path, child_relative)
            elif stat.S_ISREG(child_stat.st_mode):
                yield child_path, child_relative
            else:
                raise RootfsArtifactError("runtime_prefix 不得包含特殊文件")

    yield from walk(prefix, PurePosixPath())


def _copy_prefix(
    entries: dict[PurePosixPath, _Entry],
    inputs: _ValidatedInputs,
    spec: RootfsArtifactSpec,
    payload_root: Path,
    markers: Sequence[bytes],
) -> None:
    declared = {
        item.path: item
        for item in inputs.provenance.files
        if item.scope == "runtime-prefix"
    }
    prefix_files = tuple(_prefix_files(inputs.runtime_prefix))
    actual_paths = {relative.as_posix() for _, relative in prefix_files}
    if set(declared) != actual_paths:
        raise RootfsArtifactError("runtime-prefix provenance 未精确覆盖全部文件")

    release_root = PurePosixPath("opt/docrestore/releases") / spec.artifact_version
    for existing in entries:
        if existing == release_root or release_root in existing.parents:
            raise RootfsArtifactError("base rootfs 已占用 runtime release 目标")
    _ensure_directory(entries, release_root, spec)
    expanded_bytes = _regular_bytes(entries)
    for index, (source, relative) in enumerate(prefix_files):
        if _forbidden_prefix_path(relative):
            raise RootfsArtifactError("runtime_prefix 路径命中发行排除规则")
        record = declared[relative.as_posix()]
        payload = payload_root / f"prefix-{index:08d}"
        try:
            source_stat = source.stat(follow_symlinks=False)
            if (
                source_stat.st_size < 0
                or expanded_bytes + source_stat.st_size > _MAX_EXPANDED_BYTES
            ):
                raise RootfsArtifactError("rootfs 展开大小超过上限")
            with source.open("rb") as handle:
                content_hash, size = _copy_payload(
                    handle,
                    payload,
                    markers=markers,
                    size_limit=source_stat.st_size,
                )
        except OSError as exc:
            raise RootfsArtifactError("无法读取 runtime_prefix 文件") from exc
        if size != source_stat.st_size or content_hash != record.sha256:
            raise RootfsArtifactError("runtime-prefix provenance SHA-256 不匹配")
        target = release_root / relative
        _ensure_parents(entries, target, spec)
        if len(entries) >= _MAX_ARCHIVE_MEMBERS:
            raise RootfsArtifactError("rootfs member 数量超过上限")
        entries[target] = _Entry(
            path=target,
            kind="file",
            payload=payload,
            linkname="",
            sha256=content_hash,
            size=size,
            mode=0o755 if stat.S_IMODE(source_stat.st_mode) & 0o111 else 0o644,
            uid=0,
            gid=0,
            mtime=spec.source_date_epoch,
            source=record.source,
            version=record.version,
            license=record.license,
        )
        expanded_bytes += size


def _ensure_directory(
    entries: dict[PurePosixPath, _Entry],
    path: PurePosixPath,
    spec: RootfsArtifactSpec,
    *,
    uid: int = 0,
    gid: int = 0,
    mode: int = 0o755,
) -> None:
    current = entries.get(path)
    if current is not None and current.kind != "directory":
        raise RootfsArtifactError("fixed overlay 的目录祖先不是目录")
    if current is None:
        if len(entries) >= _MAX_ARCHIVE_MEMBERS:
            raise RootfsArtifactError("rootfs member 数量超过上限")
        entries[path] = _Entry(
            path=path,
            kind="directory",
            payload=None,
            linkname="",
            sha256=_EMPTY_SHA256,
            size=0,
            mode=mode,
            uid=uid,
            gid=gid,
            mtime=spec.source_date_epoch,
            source=_BUILDER_SOURCE,
            version=spec.artifact_version,
            license=_BUILDER_LICENSE,
        )
        return
    current.mode = mode
    current.uid = uid
    current.gid = gid
    current.mtime = spec.source_date_epoch
    current.source = _BUILDER_SOURCE
    current.version = spec.artifact_version
    current.license = _BUILDER_LICENSE


def _ensure_parents(
    entries: dict[PurePosixPath, _Entry],
    path: PurePosixPath,
    spec: RootfsArtifactSpec,
) -> None:
    parents = [parent for parent in path.parents if parent != PurePosixPath(".")]
    for parent in reversed(parents):
        _ensure_directory(entries, parent, spec)


def _synthesise_base_parents(
    entries: dict[PurePosixPath, _Entry],
    spec: RootfsArtifactSpec,
) -> None:
    for path in tuple(entries):
        parents = [parent for parent in path.parents if parent != PurePosixPath(".")]
        for parent in reversed(parents):
            if parent not in entries:
                _ensure_directory(
                    entries,
                    parent,
                    spec,
                    mode=_canonical_mode(parent, "directory", 0o755),
                )


def _payload_from_bytes(
    payload_root: Path,
    payload: bytes,
    markers: Sequence[bytes],
) -> tuple[Path, str]:
    _scan_bytes(payload, markers)
    content_hash = hashlib.sha256(payload).hexdigest()
    destination = payload_root / f"generated-{content_hash}"
    try:
        if destination.exists():
            if destination.read_bytes() != payload:
                raise RootfsArtifactError("临时 payload hash 碰撞")
        else:
            destination.write_bytes(payload)
    except OSError as exc:
        raise RootfsArtifactError("无法生成 fixed overlay payload") from exc
    return destination, content_hash


def _put_generated_file(
    entries: dict[PurePosixPath, _Entry],
    path: PurePosixPath,
    payload: bytes,
    spec: RootfsArtifactSpec,
    payload_root: Path,
    markers: Sequence[bytes],
    *,
    mode: int = 0o644,
    allow_replace: bool = False,
) -> None:
    existing = entries.get(path)
    if existing is not None:
        if not allow_replace or existing.kind != "file":
            raise RootfsArtifactError("fixed overlay 目标发生类型或路径冲突")
    previous_size = existing.size if existing is not None else 0
    if _regular_bytes(entries) - previous_size + len(payload) > _MAX_EXPANDED_BYTES:
        raise RootfsArtifactError("rootfs 展开大小超过上限")
    _ensure_parents(entries, path, spec)
    if existing is None and len(entries) >= _MAX_ARCHIVE_MEMBERS:
        raise RootfsArtifactError("rootfs member 数量超过上限")
    payload_path, content_hash = _payload_from_bytes(payload_root, payload, markers)
    entries[path] = _Entry(
        path=path,
        kind="file",
        payload=payload_path,
        linkname="",
        sha256=content_hash,
        size=len(payload),
        mode=mode,
        uid=0,
        gid=0,
        mtime=spec.source_date_epoch,
        source=_BUILDER_SOURCE,
        version=spec.artifact_version,
        license=_BUILDER_LICENSE,
    )


def _canonical_account_payloads(
    passwd: Sequence[Sequence[str]],
    group: Sequence[Sequence[str]],
    shadow: Sequence[Sequence[str]],
    gshadow: Sequence[Sequence[str]] | None,
) -> dict[str, bytes]:
    def without(rows: Sequence[Sequence[str]], name: str) -> list[list[str]]:
        return [list(row) for row in rows if row[0] != name]

    passwd_rows = without(passwd, "docrestore")
    passwd_rows.append(
        [
            "docrestore",
            "x",
            "1000",
            "1000",
            "DocRestore Runtime",
            "/home/docrestore",
            "/bin/sh",
        ],
    )
    group_rows = without(group, "docrestore")
    group_rows.append(["docrestore", "x", "1000", ""])
    shadow_rows = without(shadow, "docrestore")
    shadow_rows.append(["docrestore", "!", "0", "0", "99999", "7", "", "", ""])
    result = {
        "etc/passwd": ("\n".join(":".join(row) for row in passwd_rows) + "\n").encode(),
        "etc/group": ("\n".join(":".join(row) for row in group_rows) + "\n").encode(),
        "etc/shadow": ("\n".join(":".join(row) for row in shadow_rows) + "\n").encode(),
    }
    if gshadow is not None:
        gshadow_rows = without(gshadow, "docrestore")
        gshadow_rows.append(["docrestore", "!", "", ""])
        result["etc/gshadow"] = (
            "\n".join(":".join(row) for row in gshadow_rows) + "\n"
        ).encode()
    return result


_WSL_CONF = b"""[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false

[user]
default=docrestore

[gpu]
enabled=true
"""

_WSL_DISTRIBUTION_CONF = b"""[oobe]
defaultUid=1000
defaultName=DocRestoreProRuntime

[shortcut]
enabled=false

[windowsterminal]
enabled=false
"""

_INTERNAL_MARKER = b"""DocRestore Pro internal evaluation artifact.
C0 commercial release gate is closed. Do not publish or redistribute.
"""


def _reject_reserved_descendants(
    entries: Mapping[PurePosixPath, _Entry],
    roots: Sequence[PurePosixPath],
) -> None:
    for path in entries:
        if any(root in path.parents for root in roots):
            raise RootfsArtifactError("base rootfs 已占用 fixed overlay 保留路径")


def _copy_notices(
    entries: dict[PurePosixPath, _Entry],
    inputs: _ValidatedInputs,
    spec: RootfsArtifactSpec,
    payload_root: Path,
    output_root: Path,
    markers: Sequence[bytes],
) -> list[dict[str, object]]:
    notice_root = PurePosixPath("usr/share/docrestore/notices")
    _reject_reserved_descendants(entries, (notice_root,))
    _ensure_directory(entries, notice_root, spec)
    output_notices = output_root / "notices"
    output_notices.mkdir(mode=0o755)
    records: list[dict[str, object]] = []
    expanded_bytes = _regular_bytes(entries)
    for index, notice in enumerate(inputs.provenance.notices):
        source = _source_file(
            inputs.source_root,
            Path(notice.path),
            label=f"notice:{index}",
        )
        try:
            source_stat = source.stat(follow_symlinks=False)
            if source_stat.st_size > _MAX_NOTICE_BYTES:
                raise RootfsArtifactError("notice 超过大小上限")
            if expanded_bytes + source_stat.st_size > _MAX_EXPANDED_BYTES:
                raise RootfsArtifactError("rootfs 展开大小超过上限")
            payload = payload_root / f"notice-{index:08d}"
            with source.open("rb") as handle:
                content_hash, size = _copy_payload(
                    handle,
                    payload,
                    markers=markers,
                    size_limit=_MAX_NOTICE_BYTES,
                )
        except OSError as exc:
            raise RootfsArtifactError("无法读取 notice") from exc
        if content_hash != notice.sha256 or size != source_stat.st_size:
            raise RootfsArtifactError("notice provenance SHA-256 不匹配")
        rootfs_target = notice_root / notice.target
        _ensure_parents(entries, rootfs_target, spec)
        if len(entries) >= _MAX_ARCHIVE_MEMBERS:
            raise RootfsArtifactError("rootfs member 数量超过上限")
        entries[rootfs_target] = _Entry(
            path=rootfs_target,
            kind="file",
            payload=payload,
            linkname="",
            sha256=content_hash,
            size=size,
            mode=0o644,
            uid=0,
            gid=0,
            mtime=spec.source_date_epoch,
            source=notice.source,
            version=notice.version,
            license=notice.license,
        )
        expanded_bytes += size
        outer_target = output_notices / PurePosixPath(notice.target).as_posix()
        outer_target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        shutil.copyfile(payload, outer_target)
        records.append(
            {
                "license": notice.license,
                "rootfs_path": f"/{rootfs_target.as_posix()}",
                "sha256": content_hash,
                "source": notice.source,
                "source_path": notice.path,
                "target": notice.target,
                "version": notice.version,
            },
        )
    return records


def _apply_fixed_overlay(
    entries: dict[PurePosixPath, _Entry],
    inputs: _ValidatedInputs,
    spec: RootfsArtifactSpec,
    payload_root: Path,
    output_root: Path,
    account_payloads: Mapping[str, bytes],
    markers: Sequence[bytes],
) -> list[dict[str, object]]:
    for account_path, payload in account_payloads.items():
        _put_generated_file(
            entries,
            PurePosixPath(account_path),
            payload,
            spec,
            payload_root,
            markers,
            mode=(0o600 if account_path in {"etc/shadow", "etc/gshadow"} else 0o644),
            allow_replace=True,
        )
    _put_generated_file(
        entries,
        PurePosixPath("etc/wsl.conf"),
        _WSL_CONF,
        spec,
        payload_root,
        markers,
        allow_replace=True,
    )
    _put_generated_file(
        entries,
        PurePosixPath("etc/wsl-distribution.conf"),
        _WSL_DISTRIBUTION_CONF,
        spec,
        payload_root,
        markers,
        allow_replace=True,
    )
    _put_generated_file(
        entries,
        PurePosixPath("usr/share/docrestore/INTERNAL-ONLY.txt"),
        _INTERNAL_MARKER,
        spec,
        payload_root,
        markers,
    )
    _copy_prefix(entries, inputs, spec, payload_root, markers)

    current = PurePosixPath("opt/docrestore/current")
    _reject_reserved_descendants(entries, (current,))
    if current in entries:
        raise RootfsArtifactError("base rootfs 已占用 /opt/docrestore/current")
    _ensure_parents(entries, current, spec)
    if len(entries) >= _MAX_ARCHIVE_MEMBERS:
        raise RootfsArtifactError("rootfs member 数量超过上限")
    linkname = f"releases/{spec.artifact_version}"
    entries[current] = _Entry(
        path=current,
        kind="symlink",
        payload=None,
        linkname=linkname,
        sha256=hashlib.sha256(linkname.encode()).hexdigest(),
        size=0,
        mode=0o777,
        uid=0,
        gid=0,
        mtime=spec.source_date_epoch,
        source=_BUILDER_SOURCE,
        version=spec.artifact_version,
        license=_BUILDER_LICENSE,
    )

    mutable_roots = (
        PurePosixPath("home/docrestore"),
        PurePosixPath("var/lib/docrestore/db"),
        PurePosixPath("var/lib/docrestore/tasks"),
        PurePosixPath("var/lib/docrestore/inputs"),
        PurePosixPath("var/lib/docrestore/outputs"),
        PurePosixPath("var/lib/docrestore/models"),
        PurePosixPath("var/lib/docrestore/config"),
        PurePosixPath("var/cache/docrestore"),
        PurePosixPath("var/log/docrestore"),
        PurePosixPath("run/docrestore"),
    )
    _reject_reserved_descendants(entries, mutable_roots)
    for path in mutable_roots:
        _ensure_parents(entries, path, spec)
        _ensure_directory(entries, path, spec, uid=1000, gid=1000, mode=0o700)
    return _copy_notices(
        entries,
        inputs,
        spec,
        payload_root,
        output_root,
        markers,
    )


def _normalise_final_entries(  # noqa: C901 — 最终 member 不变量集中复核
    entries: Mapping[PurePosixPath, _Entry],
    spec: RootfsArtifactSpec,
) -> None:
    for path, entry in entries.items():
        is_directory = entry.kind == "directory"
        forbidden = _forbidden_path(path, is_directory=is_directory)
        allowed_file = _is_allowed_final_prefix_test_file(
            path,
            entry_kind=entry.kind,
            spec=spec,
        )
        required_parent = is_directory and _is_required_allowed_prefix_parent(
            path,
            entries=entries,
            spec=spec,
        )
        allowed_litellm_directory = (
            is_directory
            and _is_allowed_final_litellm_credentials_directory(
                path,
                entry_kind=entry.kind,
                entries=entries,
                spec=spec,
            )
        )
        if (
            forbidden
            and not allowed_file
            and not required_parent
            and not allowed_litellm_directory
        ):
            raise RootfsArtifactError("最终 rootfs 路径命中发行排除规则")
        for parent in path.parents:
            if parent == PurePosixPath("."):
                continue
            ancestor = entries.get(parent)
            if ancestor is None or ancestor.kind != "directory":
                raise RootfsArtifactError("最终 rootfs 缺少规范目录祖先")
        entry.mtime = spec.source_date_epoch
        if entry.kind == "directory" and not entry.source:
            entry.source = _BUILDER_SOURCE
            entry.version = spec.artifact_version
            entry.license = _BUILDER_LICENSE
        if not entry.source or not entry.version or not entry.license:
            raise RootfsArtifactError("最终 rootfs member 缺少 provenance")
        if entry.kind == "file" and entry.payload is None:
            raise RootfsArtifactError("最终 rootfs regular file 缺少 payload")
        if entry.kind != "file" and entry.payload is not None:
            raise RootfsArtifactError("最终 rootfs 非 regular member 携带 payload")
        if entry.kind not in _ENTRY_KINDS:
            raise RootfsArtifactError("最终 rootfs member 类型无效")
    _validate_symlink_graph(entries)


def _tar_info(entry: _Entry) -> tarfile.TarInfo:
    info = tarfile.TarInfo(entry.path.as_posix())
    info.mode = entry.mode
    info.uid = entry.uid
    info.gid = entry.gid
    info.mtime = entry.mtime
    info.uname = ""
    info.gname = ""
    info.pax_headers = {}
    if entry.kind == "directory":
        info.type = tarfile.DIRTYPE
        info.size = 0
    elif entry.kind == "file":
        info.type = tarfile.REGTYPE
        info.size = entry.size
    elif entry.kind == "symlink":
        info.type = tarfile.SYMTYPE
        info.linkname = entry.linkname
        info.size = 0
    else:
        info.type = tarfile.LNKTYPE
        info.linkname = entry.linkname
        info.size = 0
    return info


def _write_artifact(
    entries: Mapping[PurePosixPath, _Entry],
    artifact_path: Path,
    spec: RootfsArtifactSpec,
) -> None:
    try:
        with artifact_path.open("xb") as raw:
            with gzip.GzipFile(
                filename="",
                mode="wb",
                compresslevel=9,
                fileobj=raw,
                mtime=spec.source_date_epoch,
            ) as compressed:
                with tarfile.open(
                    fileobj=compressed,
                    mode="w",
                    format=tarfile.PAX_FORMAT,
                ) as archive:
                    for path in sorted(entries, key=lambda item: item.as_posix()):
                        entry = entries[path]
                        info = _tar_info(entry)
                        if entry.kind == "file":
                            if entry.payload is None:
                                raise RootfsArtifactError("regular file 缺少 payload")
                            with entry.payload.open("rb") as payload:
                                archive.addfile(info, payload)
                        else:
                            archive.addfile(info)
    except RootfsArtifactError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise RootfsArtifactError("无法写入确定性 .wsl") from exc


def _hash_stream(handle: IO[bytes]) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    while chunk := handle.read(1 << 20):
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def _verify_artifact(  # noqa: C901 — tar 类型与逐 member 元数据集中复核
    artifact_path: Path,
    entries: Mapping[PurePosixPath, _Entry],
    spec: RootfsArtifactSpec,
    markers: Sequence[bytes],
) -> None:
    try:
        with artifact_path.open("rb") as raw:
            header = raw.read(10)
        if len(header) != 10 or header[:3] != b"\x1f\x8b\x08":
            raise RootfsArtifactError(".wsl gzip header 无效")
        if (
            header[3] != 0
            or int.from_bytes(header[4:8], "little") != spec.source_date_epoch
            or header[8:] != b"\x02\xff"
        ):
            raise RootfsArtifactError(".wsl gzip header 不确定")

        expected_paths = sorted(entries, key=lambda item: item.as_posix())
        with tarfile.open(artifact_path, mode="r:gz") as archive:
            members = archive.getmembers()
            member_paths = [member.name for member in members]
            if member_paths != [path.as_posix() for path in expected_paths]:
                raise RootfsArtifactError(".wsl member 集或顺序不一致")
            for member, path in zip(members, expected_paths, strict=True):
                expected = entries[path]
                if (
                    member.mode != expected.mode
                    or member.uid != expected.uid
                    or member.gid != expected.gid
                    or int(member.mtime) != expected.mtime
                    or member.uname
                    or member.gname
                ):
                    raise RootfsArtifactError(".wsl member 元数据不一致")
                if expected.kind == "directory":
                    if not member.isdir() or member.size != 0:
                        raise RootfsArtifactError(".wsl directory 类型不一致")
                elif expected.kind == "symlink":
                    if not member.issym() or member.linkname != expected.linkname:
                        raise RootfsArtifactError(".wsl symlink 类型不一致")
                    _scan_bytes(member.linkname.encode("utf-8"), markers)
                elif expected.kind == "hardlink":
                    if not member.islnk() or member.linkname != expected.linkname:
                        raise RootfsArtifactError(".wsl hardlink 类型不一致")
                else:
                    if not member.isreg() or member.size != expected.size:
                        raise RootfsArtifactError(".wsl regular file 类型不一致")
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        raise RootfsArtifactError(".wsl regular file 无法重读")
                    content_hash, size = _hash_stream(extracted)
                    if content_hash != expected.sha256 or size != expected.size:
                        raise RootfsArtifactError(".wsl regular file 内容不一致")
    except RootfsArtifactError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise RootfsArtifactError("无法重开验证 .wsl") from exc


def _json_payload(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _write_bytes(path: Path, payload: bytes, *, mode: int, mtime: int) -> None:
    try:
        with path.open("xb") as handle:
            handle.write(payload)
        path.chmod(mode)
        os.utime(path, (mtime, mtime), follow_symlinks=False)
    except OSError as exc:
        raise RootfsArtifactError("无法写入 artifact sidecar") from exc


def _inventory_members(
    entries: Mapping[PurePosixPath, _Entry],
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for path in sorted(entries, key=lambda item: item.as_posix()):
        entry = entries[path]
        record: dict[str, object] = {
            "gid": entry.gid,
            "license": entry.license,
            "mode": f"{entry.mode:04o}",
            "mtime": entry.mtime,
            "path": entry.path.as_posix(),
            "sha256": entry.sha256,
            "size": entry.size,
            "source": entry.source,
            "type": entry.kind,
            "uid": entry.uid,
            "version": entry.version,
        }
        if entry.kind in {"hardlink", "symlink"}:
            record["link_target"] = entry.linkname
        result.append(record)
    return result


def _sbom_payload(
    inputs: _ValidatedInputs,
    spec: RootfsArtifactSpec,
    artifact_sha256: str,
) -> dict[str, object]:
    identity = ":".join(
        (
            spec.artifact_version,
            spec.architecture,
            artifact_sha256,
            inputs.runtime_manifest_sha256,
            inputs.provenance_sha256,
        ),
    )
    components = []
    for component in inputs.provenance.components:
        components.append(
            {
                "bom-ref": component.bom_ref,
                "hashes": [{"alg": "SHA-256", "content": component.sha256}],
                "licenses": [
                    {"expression": license_name} for license_name in component.licenses
                ],
                "name": component.name,
                "properties": [
                    {"name": "docrestore:source", "value": component.source},
                ],
                "type": component.type,
                "version": component.version,
            },
        )
    return {
        "bomFormat": "CycloneDX",
        "components": components,
        "metadata": {
            "component": {
                "bom-ref": "docrestore:wsl-rootfs",
                "hashes": [{"alg": "SHA-256", "content": artifact_sha256}],
                "licenses": [{"expression": _BUILDER_LICENSE}],
                "name": "DocRestoreProRuntime",
                "properties": [
                    {"name": "docrestore:architecture", "value": spec.architecture},
                    {"name": "docrestore:c0-approved", "value": "false"},
                    {
                        "name": "docrestore:distribution-channel",
                        "value": "internal-only",
                    },
                    {
                        "name": "docrestore:sbom-status",
                        "value": "technical-skeleton",
                    },
                ],
                "type": "application",
                "version": spec.artifact_version,
            },
            "tools": {
                "components": [
                    {
                        "name": _BUILDER_SOURCE,
                        "hashes": [
                            {
                                "alg": "SHA-256",
                                "content": inputs.builder_revision_sha256,
                            },
                        ],
                        "type": "application",
                        "version": str(_INVENTORY_SCHEMA_VERSION),
                    },
                ],
            },
        },
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, identity)}",
        "specVersion": "1.6",
        "version": 1,
    }


def _normalise_output_tree(root: Path, epoch: int) -> None:
    try:
        paths = sorted(root.rglob("*"), key=lambda path: len(path.parts), reverse=True)
        for path in paths:
            if path.is_symlink():
                raise RootfsArtifactError("artifact 输出不得包含 symlink")
            if path.is_dir():
                path.chmod(0o755)
            else:
                path.chmod(0o644)
            os.utime(path, (epoch, epoch), follow_symlinks=False)
        root.chmod(0o755)
        os.utime(root, (epoch, epoch), follow_symlinks=False)
    except OSError as exc:
        raise RootfsArtifactError("无法规范化 artifact 输出元数据") from exc


def _scan_output_sidecars(root: Path, markers: Sequence[bytes]) -> None:
    for path in sorted(root.rglob("*")):
        if path.is_dir() or path.name == ARTIFACT_FILENAME:
            continue
        try:
            with path.open("rb") as handle:
                _scan_markers(handle, markers)
        except OSError as exc:
            raise RootfsArtifactError("无法执行 sidecar 泄漏复核") from exc


def _write_sidecars(
    output_root: Path,
    entries: Mapping[PurePosixPath, _Entry],
    inputs: _ValidatedInputs,
    spec: RootfsArtifactSpec,
    notice_records: Sequence[Mapping[str, object]],
    artifact_sha256: str,
    artifact_size: int,
) -> None:
    notices_payload = {
        "artifact_version": spec.artifact_version,
        "c0_approved": False,
        "distribution_channel": "internal-only",
        "notices": list(notice_records),
        "schema_version": _PROVENANCE_SCHEMA_VERSION,
    }
    _write_bytes(
        output_root / NOTICES_INPUT_FILENAME,
        _json_payload(notices_payload),
        mode=0o644,
        mtime=spec.source_date_epoch,
    )
    sbom = _sbom_payload(inputs, spec, artifact_sha256)
    _write_bytes(
        output_root / SBOM_FILENAME,
        _json_payload(sbom),
        mode=0o644,
        mtime=spec.source_date_epoch,
    )
    _write_bytes(
        output_root / INTERNAL_MARKER_FILENAME,
        _INTERNAL_MARKER,
        mode=0o644,
        mtime=spec.source_date_epoch,
    )

    sidecars = []
    notice_provenance = {
        f"notices/{record['target']}": record for record in notice_records
    }
    for path in sorted(output_root.rglob("*")):
        if path.is_dir() or path.name in {ARTIFACT_FILENAME, INVENTORY_FILENAME}:
            continue
        relative_path = path.relative_to(output_root).as_posix()
        notice_record = notice_provenance.get(relative_path)
        sidecars.append(
            {
                "license": (
                    notice_record["license"]
                    if notice_record is not None
                    else _BUILDER_LICENSE
                ),
                "path": relative_path,
                "sha256": _sha256_file(path),
                "size": path.stat(follow_symlinks=False).st_size,
                "source": (
                    notice_record["source"]
                    if notice_record is not None
                    else _BUILDER_SOURCE
                ),
                "version": (
                    notice_record["version"]
                    if notice_record is not None
                    else spec.artifact_version
                ),
            },
        )
    inventory = {
        "artifact": {
            "architecture": spec.architecture,
            "c0_approved": False,
            "distribution_channel": "internal-only",
            "filename": ARTIFACT_FILENAME,
            "license": _BUILDER_LICENSE,
            "sha256": artifact_sha256,
            "size": artifact_size,
            "source": _BUILDER_SOURCE,
            "version": spec.artifact_version,
        },
        "build": {
            "base_rootfs_sha256": inputs.base_rootfs_sha256,
            "builder_revision_sha256": inputs.builder_revision_sha256,
            "gzip_level": 9,
            "provenance_sha256": inputs.provenance_sha256,
            "python_version": platform.python_version(),
            "python_base_contract": {
                "deployment": inputs.dependencies.python.deployment,
                "executable_sha256": inputs.dependencies.python.executable.sha256,
                "machine": inputs.dependencies.python.runtime.machine,
                "stdlib_digest": inputs.dependencies.python.stdlib.digest,
            },
            "runtime_dependencies_sha256": inputs.runtime_dependencies_sha256,
            "runtime_manifest_sha256": inputs.runtime_manifest_sha256,
            "source_date_epoch": spec.source_date_epoch,
            "tar_format": "pax",
            "zlib_version": zlib.ZLIB_VERSION,
        },
        "members": _inventory_members(entries),
        "schema_version": _INVENTORY_SCHEMA_VERSION,
        "sidecars": sidecars,
    }
    _write_bytes(
        output_root / INVENTORY_FILENAME,
        _json_payload(inventory),
        mode=0o644,
        mtime=spec.source_date_epoch,
    )


def _install_output(
    temporary_output: Path,
    target: Path,
) -> None:
    try:
        # Linux rename 可原子替换已确认的空目录；若并发写入使其非空则
        # 直接失败并保留原 target，不制造“删空目录后 rename 又失败”的缺口。
        os.replace(temporary_output, target)
    except OSError as exc:
        raise RootfsArtifactError("无法原子完成 artifact target") from exc


def build_rootfs_artifact(spec: RootfsArtifactSpec) -> RootfsArtifactResult:
    """构建并复核 Linux-only、internal-only 的确定性现代 ``.wsl``。"""
    inputs = _validated_inputs(spec)
    temporary_root = Path(
        tempfile.mkdtemp(
            prefix=f".{inputs.target.name}.build-",
            dir=inputs.target.parent,
        ),
    )
    output_root = temporary_root / "output"
    payload_root = temporary_root / "payloads"
    try:
        output_root.mkdir(mode=0o755)
        payload_root.mkdir(mode=0o700)
        markers = _base_markers(inputs)
        entries = _read_base_archive(inputs, spec, payload_root)
        _attach_base_provenance(entries, inputs.provenance)
        _verify_base_build_provenance(entries, inputs)
        _validate_symlink_graph(entries)
        _materialise_hardlinks(entries)
        # fixed overlay 会替换部分 base 路径；逻辑展开上限必须先覆盖全部
        # 原始输入，并按物化后的每个 regular 路径分别计费。
        _validate_materialised_expanded_bytes(entries)
        _synthesise_base_parents(entries, spec)
        _verify_python_base_contract(entries, inputs)
        passwd, group, shadow, gshadow = _validate_base_wsl(entries)
        account_payloads = _canonical_account_payloads(
            passwd,
            group,
            shadow,
            gshadow,
        )
        notice_records = _apply_fixed_overlay(
            entries,
            inputs,
            spec,
            payload_root,
            output_root,
            account_payloads,
            markers,
        )
        _normalise_final_entries(entries, spec)
        # base 与 prefix/固定 overlay 必须共同受一个最终展开预算约束。
        _validate_materialised_expanded_bytes(entries)
        _verify_native_elf_structure(
            entries,
            architecture=spec.architecture,
        )
        artifact_path = output_root / ARTIFACT_FILENAME
        _write_artifact(entries, artifact_path, spec)
        _verify_artifact(artifact_path, entries, spec, markers)
        artifact_sha256 = _sha256_file(artifact_path)
        artifact_size = artifact_path.stat(follow_symlinks=False).st_size
        _write_sidecars(
            output_root,
            entries,
            inputs,
            spec,
            notice_records,
            artifact_sha256,
            artifact_size,
        )
        _scan_output_sidecars(output_root, markers)
        _normalise_output_tree(output_root, spec.source_date_epoch)
        _install_output(
            output_root,
            inputs.target,
        )
        return RootfsArtifactResult(
            target=inputs.target,
            artifact_path=inputs.target / ARTIFACT_FILENAME,
            artifact_sha256=artifact_sha256,
            inventory_path=inputs.target / INVENTORY_FILENAME,
            sbom_path=inputs.target / SBOM_FILENAME,
            notices_input_path=inputs.target / NOTICES_INPUT_FILENAME,
            member_count=len(entries),
        )
    finally:
        shutil.rmtree(temporary_root, ignore_errors=True)


__all__ = [
    "ARTIFACT_FILENAME",
    "INTERNAL_MARKER_FILENAME",
    "INVENTORY_FILENAME",
    "NOTICES_INPUT_FILENAME",
    "RootfsArtifactError",
    "RootfsArtifactResult",
    "RootfsArtifactSpec",
    "SBOM_FILENAME",
    "build_rootfs_artifact",
    "is_forbidden_rootfs_path",
]
