# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux runtime manifest 的严格解析、边界校验与完整性验证。"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from types import MappingProxyType
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)


MANIFEST_SCHEMA_VERSION = 1
SUPPORTED_API_PROTOCOL = "v1"
SUPPORTED_WORKER_PROTOCOLS = {
    "deepseek": "jsonl-v1",
    "paddle": "jsonl-v1",
}
WORKER_RELEASE_PATHS: Mapping[str, PurePosixPath] = MappingProxyType(
    {
        "deepseek": PurePosixPath(
            "libexec/docrestore/deepseek_ocr_worker.py",
        ),
        "paddle": PurePosixPath(
            "libexec/docrestore/paddle_ocr_worker.py",
        ),
    },
)
CONFIG_RELEASE_ROOT = PurePosixPath("share/docrestore/config")
PADDLE_SERVER_BOOTSTRAP_RELEASE_PATH = PurePosixPath(
    "libexec/docrestore/paddle_server_bootstrap.py",
)
_CONFIG_SUFFIXES = frozenset({".json", ".yaml", ".yml"})
DEFAULT_MANIFEST_RELATIVE_PATH = PurePosixPath(
    "share/docrestore/runtime-manifest.json",
)

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SAFE_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}$")
_MAX_MANIFEST_BYTES = 64 * 1024 * 1024


class RuntimeManifestError(RuntimeError):
    """manifest 或 staging tree 不满足 fail-closed 契约。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _safe_label(value: str, *, label: str) -> str:
    """校验不会携带路径、控制字符或自由文本的稳定标识。"""
    if not _SAFE_LABEL_PATTERN.fullmatch(value):
        raise ValueError(f"{label}格式无效")
    return value


def _relative_release_path(value: str, *, label: str) -> str:
    """校验 manifest 中相对 prefix 的严格 POSIX 路径。"""
    if not value or "\\" in value or any(ord(char) < 32 for char in value):
        raise ValueError(f"{label}格式无效")
    if value.startswith("/") or value.endswith("/") or "//" in value:
        raise ValueError(f"{label}必须是规范相对路径")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts:
        raise ValueError(f"{label}必须是相对路径")
    if any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"{label}包含非法路径段")
    if path.as_posix() != value:
        raise ValueError(f"{label}必须是规范 POSIX 路径")
    return value


class RuntimeBuildManifest(BaseModel):
    """release build 的公开、不可变身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    runtime_version: str
    core_version: str
    source_revision: str
    build_id: str

    @field_validator(
        "runtime_version",
        "core_version",
        "source_revision",
        "build_id",
    )
    @classmethod
    def _validate_label(cls, value: str, info: object) -> str:
        return _safe_label(
            value,
            label=str(getattr(info, "field_name", "build label")),
        )


class RuntimeProtocolsManifest(BaseModel):
    """API 与 worker 协议声明。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    api: str
    workers: dict[str, str]

    @field_validator("api")
    @classmethod
    def _validate_api(cls, value: str) -> str:
        return _safe_label(value, label="api protocol")

    @field_validator("workers")
    @classmethod
    def _validate_workers(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("至少声明一个 worker protocol")
        validated: dict[str, str] = {}
        for worker_name, protocol in value.items():
            safe_name = _safe_label(worker_name, label="worker name")
            safe_protocol = _safe_label(protocol, label="worker protocol")
            validated[safe_name] = safe_protocol
        return validated


class RuntimeFrontendManifest(BaseModel):
    """构建后 SPA 的位置与确定性整树摘要。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    version: str
    digest: str
    digest_algorithm: Literal["sha256-tree-v1"]

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _relative_release_path(value, label="frontend path")

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _safe_label(value, label="frontend version")

    @field_validator("digest")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("frontend digest 必须是小写 SHA-256")
        return value


class RuntimeFileManifest(BaseModel):
    """prefix 严格 allowlist 中的一份普通文件。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    sha256: str
    size: int = Field(ge=0)
    mode: str = Field(pattern=r"^[0-7]{4}$")
    role: str

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _relative_release_path(value, label="file path")

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("file sha256 必须是小写 SHA-256")
        return value

    @field_validator("role")
    @classmethod
    def _validate_role(cls, value: str) -> str:
        return _safe_label(value, label="file role")


class RuntimeModelManifest(BaseModel):
    """readiness 可公开的模型身份；不包含本机模型路径。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    engine: str
    id: str
    revision: str
    manifest_digest: str
    required: bool = True

    @field_validator("engine", "id", "revision")
    @classmethod
    def _validate_identity(cls, value: str, info: object) -> str:
        return _safe_label(
            value,
            label=str(getattr(info, "field_name", "model identity")),
        )

    @field_validator("manifest_digest")
    @classmethod
    def _validate_manifest_digest(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("model manifest_digest 必须是小写 SHA-256")
        return value


class RuntimeManifest(BaseModel):
    """``runtime-manifest.json`` schema v1。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1]
    build: RuntimeBuildManifest
    protocols: RuntimeProtocolsManifest
    frontend: RuntimeFrontendManifest
    files: tuple[RuntimeFileManifest, ...]
    models: tuple[RuntimeModelManifest, ...]

    @field_validator("files", "models", mode="before")
    @classmethod
    def _json_array_to_tuple(cls, value: object) -> object:
        """JSON array 的运行时类型是 list；严格转换为内部不可变 tuple。"""
        if not isinstance(value, list):
            raise ValueError("manifest array 字段必须是 JSON array")
        return tuple(value)

    @field_validator("files")
    @classmethod
    def _validate_files(
        cls,
        value: tuple[RuntimeFileManifest, ...],
    ) -> tuple[RuntimeFileManifest, ...]:
        if not value:
            raise ValueError("manifest files allowlist 不能为空")
        paths = tuple(item.path for item in value)
        if len(paths) != len(set(paths)):
            raise ValueError("manifest files 路径重复")
        if paths != tuple(sorted(paths)):
            raise ValueError("manifest files 必须按 path 排序")
        if DEFAULT_MANIFEST_RELATIVE_PATH.as_posix() in paths:
            raise ValueError("manifest 不得把自身列入 files")
        return value

    @model_validator(mode="after")
    def _validate_model_handshake_contract(self) -> Self:
        """保证 model 声明可被单次引擎握手唯一、稳定地解释。"""
        if not self.models:
            return self

        declared_engines = set(self.protocols.workers)
        if any(model.engine not in declared_engines for model in self.models):
            raise ValueError("model engine 未在 protocols.workers 声明")

        identities = tuple(
            (
                model.engine,
                model.id,
                model.revision,
                model.manifest_digest,
            )
            for model in self.models
        )
        if len(identities) != len(set(identities)):
            raise ValueError("manifest model 身份重复")

        sort_keys = tuple(
            (*identity, model.required)
            for identity, model in zip(identities, self.models, strict=True)
        )
        if sort_keys != tuple(sorted(sort_keys)):
            raise ValueError("manifest models 必须按身份稳定排序")

        required_engines = [
            model.engine for model in self.models if model.required
        ]
        if not required_engines:
            raise ValueError("manifest models 非空时至少声明一个 required model")
        if len(required_engines) != len(set(required_engines)):
            raise ValueError("每个 engine 最多声明一个 required model")
        return self


@dataclass(frozen=True, slots=True)
class VerifiedRuntimeManifest:
    """成功校验后的 manifest 与安全解析路径。"""

    manifest: RuntimeManifest
    prefix: Path
    manifest_path: Path
    frontend_dir: Path

    def file_path(self, relative_path: str) -> Path:
        """返回已经过 allowlist 验证的普通文件路径。"""
        if relative_path not in {record.path for record in self.manifest.files}:
            raise KeyError(relative_path)
        return self.prefix / PurePosixPath(relative_path).as_posix()


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """JSON object hook：重复 key 必须拒绝，不能采用最后一个值。"""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "manifest 包含重复字段",
            )
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> object:
    """拒绝 Python json 默认接受、但不属于 JSON 标准的 NaN/Infinity。"""
    raise RuntimeManifestError(
        "RUNTIME_MANIFEST_INVALID",
        f"manifest 包含非标准常量: {value}",
    )


def load_runtime_manifest(path: Path) -> RuntimeManifest:
    """从普通、非 symlink 文件严格解析 schema v1 manifest。"""
    try:
        path_stat = path.lstat()
        if not stat.S_ISREG(path_stat.st_mode):
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "manifest 必须是普通文件",
            )
        if path_stat.st_size > _MAX_MANIFEST_BYTES:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "manifest 超过大小上限",
            )
        raw = path.read_text(encoding="utf-8")
        payload = json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_json_constant,
        )
        return RuntimeManifest.model_validate(payload)
    except RuntimeManifestError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValidationError) as exc:
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "manifest 无法读取或不符合 schema",
        ) from exc


def _reject_symlink_chain(prefix: Path, candidate: Path) -> None:
    """拒绝 prefix 内候选路径的任一 symlink 组件。"""
    try:
        relative = candidate.relative_to(prefix)
    except ValueError as exc:
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "release 路径越过 prefix",
        ) from exc
    current = prefix
    for part in relative.parts:
        current /= part
        try:
            current_stat = current.lstat()
        except OSError as exc:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "release 路径不存在或不可访问",
            ) from exc
        if stat.S_ISLNK(current_stat.st_mode):
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "release tree 不得包含符号链接",
            )


def _resolve_release_path(
    prefix: Path,
    relative_path: str,
    *,
    expected: Literal["file", "directory"],
    error_code: str = "RUNTIME_MANIFEST_INVALID",
) -> Path:
    """把已校验的 manifest 相对路径安全解析到 prefix 内。"""
    lexical = prefix / PurePosixPath(relative_path).as_posix()
    _reject_symlink_chain(prefix, lexical)
    try:
        resolved = lexical.resolve(strict=True)
        resolved_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise RuntimeManifestError(error_code, "release 路径不可访问") from exc
    if resolved == prefix or not resolved.is_relative_to(prefix):
        raise RuntimeManifestError(error_code, "release 路径越过 prefix")
    expected_type = stat.S_ISREG if expected == "file" else stat.S_ISDIR
    if not expected_type(resolved_stat.st_mode):
        raise RuntimeManifestError(error_code, "release 路径类型不匹配")
    return resolved


def sha256_file(path: Path) -> str:
    """分块计算普通文件 SHA-256。"""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
    except OSError as exc:
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "无法读取 allowlist 文件",
        ) from exc
    return digest.hexdigest()


def _iter_tree_files(root: Path) -> Iterator[tuple[Path, PurePosixPath]]:
    """确定性遍历普通文件；遇 symlink 或特殊文件立即失败。"""

    def walk(
        directory: Path,
        relative_directory: PurePosixPath,
    ) -> Iterator[tuple[Path, PurePosixPath]]:
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "无法遍历 release tree",
            ) from exc
        for entry in entries:
            relative = relative_directory / entry.name
            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise RuntimeManifestError(
                    "RUNTIME_MANIFEST_INVALID",
                    "无法检查 release tree 条目",
                ) from exc
            if stat.S_ISLNK(entry_stat.st_mode):
                raise RuntimeManifestError(
                    "RUNTIME_MANIFEST_INVALID",
                    "release tree 不得包含符号链接",
                )
            entry_path = Path(entry.path)
            if stat.S_ISDIR(entry_stat.st_mode):
                yield from walk(entry_path, relative)
            elif stat.S_ISREG(entry_stat.st_mode):
                yield entry_path, relative
            else:
                raise RuntimeManifestError(
                    "RUNTIME_MANIFEST_INVALID",
                    "release tree 不得包含特殊文件",
                )

    yield from walk(root, PurePosixPath())


def compute_frontend_tree_digest(root: Path) -> str:
    """按 ``sha256-tree-v1`` 计算路径、大小和内容组成的整树摘要。"""
    canonical = bytearray()
    for path, relative in _iter_tree_files(root):
        try:
            path_stat = path.stat(follow_symlinks=False)
        except OSError as exc:
            raise RuntimeManifestError(
                "RUNTIME_FRONTEND_INVALID",
                "无法读取 frontend 文件元数据",
            ) from exc
        canonical.extend(relative.as_posix().encode("utf-8"))
        canonical.extend(b"\0")
        canonical.extend(str(path_stat.st_size).encode("ascii"))
        canonical.extend(b"\0")
        canonical.extend(sha256_file(path).encode("ascii"))
        canonical.extend(b"\n")
    return hashlib.sha256(canonical).hexdigest()


def _canonical_prefix(prefix: Path) -> Path:
    """校验 verify 入口收到的是显式绝对普通目录。"""
    if not prefix.is_absolute() or ".." in prefix.parts:
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "prefix 必须是规范绝对路径",
        )
    current = Path(prefix.anchor)
    for part in prefix.parts[1:]:
        current /= part
        try:
            current_stat = current.lstat()
        except OSError as exc:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "prefix 不存在或不可访问",
            ) from exc
        if stat.S_ISLNK(current_stat.st_mode):
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "prefix 不得经过符号链接",
            )
    try:
        resolved = prefix.resolve(strict=True)
        prefix_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "prefix 不存在或不可访问",
        ) from exc
    if not stat.S_ISDIR(prefix_stat.st_mode):
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "prefix 必须是目录",
        )
    return resolved


def _manifest_path_within_prefix(
    prefix: Path,
    manifest_path: Path | None,
) -> Path:
    """解析 manifest 文件，同时拒绝 prefix 外部输入。"""
    candidate = manifest_path
    if candidate is None:
        candidate = prefix / DEFAULT_MANIFEST_RELATIVE_PATH.as_posix()
    if not candidate.is_absolute() or ".." in candidate.parts:
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "manifest path 必须是规范绝对路径",
        )
    lexical = candidate.resolve(strict=False)
    if lexical == prefix or not lexical.is_relative_to(prefix):
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "manifest path 必须位于 prefix 内",
        )
    _reject_symlink_chain(prefix, lexical)
    return lexical


def _verify_protocols(manifest: RuntimeManifest) -> None:
    """把 manifest 协议与 host 当前实现精确比对。"""
    if manifest.protocols.api != SUPPORTED_API_PROTOCOL:
        raise RuntimeManifestError(
            "RUNTIME_VERSION_MISMATCH",
            "API protocol 与 runtime host 不兼容",
        )
    for worker, protocol in manifest.protocols.workers.items():
        if SUPPORTED_WORKER_PROTOCOLS.get(worker) != protocol:
            raise RuntimeManifestError(
                "RUNTIME_VERSION_MISMATCH",
                "worker protocol 与 runtime host 不兼容",
            )

    declared_workers = set(manifest.protocols.workers)
    if "paddle" not in declared_workers:
        raise RuntimeManifestError(
            "RUNTIME_VERSION_MISMATCH",
            "production manifest 必须声明 Paddle worker protocol",
        )
    artifact_paths = {
        record.path for record in manifest.files if record.role == "worker"
    }
    expected_paths = {
        WORKER_RELEASE_PATHS[worker].as_posix() for worker in declared_workers
    }
    if artifact_paths != expected_paths:
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "worker protocol 与 allowlist artifact 不一致",
        )

    config_paths = tuple(
        PurePosixPath(record.path)
        for record in manifest.files
        if record.role == "config"
    )
    if any(
        path.parent != CONFIG_RELEASE_ROOT
        or path.suffix.lower() not in _CONFIG_SUFFIXES
        for path in config_paths
    ):
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "config artifact 不在固定 release 路径",
        )


def _installed_docrestore_version() -> str:
    """读取当前控制面实际安装的 core distribution 版本。"""
    try:
        return metadata.version("docrestore")
    except metadata.PackageNotFoundError as exc:
        raise RuntimeManifestError(
            "RUNTIME_VERSION_MISMATCH",
            "控制面未安装 docrestore distribution",
        ) from exc


def _verify_allowlist(
    *,
    prefix: Path,
    manifest_path: Path,
    manifest: RuntimeManifest,
) -> None:
    """逐文件验证 hash/大小/mode，并拒绝未声明文件。"""
    manifest_relative = manifest_path.relative_to(prefix).as_posix()
    declared = {record.path: record for record in manifest.files}
    actual: dict[str, Path] = {}
    for file_path, relative in _iter_tree_files(prefix):
        relative_text = relative.as_posix()
        if relative_text == manifest_relative:
            continue
        actual[relative_text] = file_path
    if set(actual) != set(declared):
        raise RuntimeManifestError(
            "RUNTIME_MANIFEST_INVALID",
            "manifest allowlist 与 release tree 不一致",
        )

    for relative_path, record in declared.items():
        file_path = _resolve_release_path(
            prefix,
            relative_path,
            expected="file",
        )
        try:
            file_stat = file_path.stat(follow_symlinks=False)
        except OSError as exc:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "无法读取 allowlist 文件元数据",
            ) from exc
        if file_stat.st_size != record.size:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "allowlist 文件大小不匹配",
            )
        if f"{stat.S_IMODE(file_stat.st_mode):04o}" != record.mode:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "allowlist 文件 mode 不匹配",
            )
        if sha256_file(file_path) != record.sha256:
            raise RuntimeManifestError(
                "RUNTIME_MANIFEST_INVALID",
                "allowlist 文件 SHA-256 不匹配",
            )


def _verify_frontend(
    prefix: Path,
    manifest: RuntimeManifest,
) -> Path:
    """校验 frontend 根、index、allowlist 绑定和整树摘要。"""
    frontend_dir = _resolve_release_path(
        prefix,
        manifest.frontend.path,
        expected="directory",
        error_code="RUNTIME_FRONTEND_INVALID",
    )
    index_relative = f"{manifest.frontend.path}/index.html"
    declared_paths = {record.path for record in manifest.files}
    if index_relative not in declared_paths:
        raise RuntimeManifestError(
            "RUNTIME_FRONTEND_INVALID",
            "frontend index 未绑定到 allowlist",
        )
    _resolve_release_path(
        prefix,
        index_relative,
        expected="file",
        error_code="RUNTIME_FRONTEND_INVALID",
    )
    actual_digest = compute_frontend_tree_digest(frontend_dir)
    if actual_digest != manifest.frontend.digest:
        raise RuntimeManifestError(
            "RUNTIME_FRONTEND_INVALID",
            "frontend tree digest 不匹配",
        )
    return frontend_dir


def verify_runtime_manifest(
    prefix: Path,
    manifest_path: Path | None = None,
    *,
    installed_core_version: str | None = None,
) -> VerifiedRuntimeManifest:
    """完整验证一个 staging prefix，失败时绝不返回部分可信结果。"""
    canonical_prefix = _canonical_prefix(prefix)
    canonical_manifest_path = _manifest_path_within_prefix(
        canonical_prefix,
        manifest_path,
    )
    manifest = load_runtime_manifest(canonical_manifest_path)
    _verify_protocols(manifest)
    actual_core_version = (
        installed_core_version
        if installed_core_version is not None
        else _installed_docrestore_version()
    )
    if (
        actual_core_version != manifest.build.core_version
        or actual_core_version != manifest.build.runtime_version
    ):
        raise RuntimeManifestError(
            "RUNTIME_VERSION_MISMATCH",
            "runtime/core version 与已安装 distribution 不一致",
        )
    _verify_allowlist(
        prefix=canonical_prefix,
        manifest_path=canonical_manifest_path,
        manifest=manifest,
    )
    frontend_dir = _verify_frontend(canonical_prefix, manifest)
    return VerifiedRuntimeManifest(
        manifest=manifest,
        prefix=canonical_prefix,
        manifest_path=canonical_manifest_path,
        frontend_dir=frontend_dir,
    )


def manifest_public_summary(manifest: RuntimeManifest) -> dict[str, object]:
    """构造 verify-install 可输出且不含任何本机路径的摘要。"""
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "status": "verified",
        "code": "RUNTIME_INSTALL_VALID",
        "build": manifest.build.model_dump(mode="json"),
        "protocols": manifest.protocols.model_dump(mode="json"),
        "frontend": {
            "version": manifest.frontend.version,
            "digest": manifest.frontend.digest,
        },
    }


__all__ = [
    "CONFIG_RELEASE_ROOT",
    "DEFAULT_MANIFEST_RELATIVE_PATH",
    "MANIFEST_SCHEMA_VERSION",
    "RuntimeBuildManifest",
    "RuntimeFileManifest",
    "RuntimeFrontendManifest",
    "RuntimeManifest",
    "RuntimeManifestError",
    "RuntimeModelManifest",
    "RuntimeProtocolsManifest",
    "VerifiedRuntimeManifest",
    "WORKER_RELEASE_PATHS",
    "compute_frontend_tree_digest",
    "load_runtime_manifest",
    "manifest_public_summary",
    "sha256_file",
    "verify_runtime_manifest",
]
