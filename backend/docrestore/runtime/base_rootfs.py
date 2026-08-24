# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""从锁定 OCI image 与 dpkg 物料离线生成规范 base rootfs。

本模块不调用 Docker daemon、package manager 或网络。OCI layer 只会被读取到
私有临时平面文件，再由内存中的路径图应用 whiteout；archive 内路径从不直接
用于宿主文件系统解包。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    field_validator,
    model_validator,
)

from docrestore.runtime import staging as _staging
from docrestore.runtime._atomic import add_note_safely, write_bytes_noreplace
from docrestore.runtime.rootfs import is_forbidden_rootfs_path


BASE_ROOTFS_FILENAME = "base-rootfs.tar.gz"
BASE_BUILD_LOCK_FILENAME = "base-build-lock.json"
BASE_PROVENANCE_FILENAME = "base-provenance-fragment.json"
BASE_NOTICES_DIRECTORY = "notices"

PACKAGE_LOCK_SCHEMA_VERSION = 1
BASE_PROVENANCE_SCHEMA_VERSION = 2
BASE_RECIPE_VERSION: Literal["ubuntu-oci-deb-v1"] = "ubuntu-oci-deb-v1"
BASE_CLEANUP_POLICY: Literal["ubuntu-oci-deb-cleanup-v1"] = "ubuntu-oci-deb-cleanup-v1"

_CAPABILITIES = (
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
_DEFAULT_CAPABILITY_EVIDENCE: Mapping[str, tuple[str, ...]] = {
    "binutils": ("usr/bin/readelf",),
    "fonts": ("usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",),
    "gcc": ("usr/bin/gcc",),
    "libreoffice-impress": ("usr/lib/libreoffice/program/simpress",),
    "libreoffice-writer": ("usr/lib/libreoffice/program/swriter",),
    "pandoc": ("usr/bin/pandoc",),
    "python3.12": ("usr/bin/python3.12",),
    "python3.12-headers": ("usr/include/python3.12/Python.h",),
    "python3.12-venv": ("usr/lib/python3.12/venv/__init__.py",),
}
_TECHNICAL_PACKAGE_LICENSE = "LicenseRef-Ubuntu-Package-Copyright"
_MANDATORY_REMOVED_PATHS = (
    ".dockerenv",
    "etc/hostname",
    "etc/hosts",
    "etc/resolv.conf",
)
_EXACT_CLEANUP_PATHS = frozenset(
    {
        *_MANDATORY_REMOVED_PATHS,
        "etc/machine-id",
        "var/lib/dbus/machine-id",
        "var/lib/systemd/random-seed",
    },
)
_CLEANUP_SUBTREES = (
    PurePosixPath("var/cache/apt"),
    PurePosixPath("var/cache/fontconfig"),
    PurePosixPath("var/lib/apt/lists"),
    PurePosixPath("var/log"),
)
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_MD5_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_PACKAGE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9+.-]{0,127}$")
_SAFE_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,255}$")
_ACCOUNT_NAME_PATTERN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\$?$")
_RESERVED_ACCOUNT_NAME = "ubuntu"
_RESERVED_ACCOUNT_ID = 1000
_MAX_ACCOUNT_ID = (1 << 32) - 2
_ACCOUNT_FILE_LIMIT = 4 * 1024 * 1024
_MAX_OCI_ARCHIVE_BYTES = 128 * 1024 * 1024 * 1024
_MAX_LAYER_EXPANDED_BYTES = 128 * 1024 * 1024 * 1024
_MAX_LAYER_MEMBERS = 1_000_000
_MAX_METADATA_BYTES = 64 * 1024 * 1024
_MAX_PACKAGE_LOCK_BYTES = 64 * 1024 * 1024
_MAX_NOTICE_BYTES = 64 * 1024 * 1024
_MAX_SYMLINK_HOPS = 40
_DPKG_DEB = Path("/usr/bin/dpkg-deb")
_LIBLLVM_PACKAGE_NAME = "libllvm20"
_LIBLLVM_PACKAGE_ARCHITECTURE = "amd64"
_LIBLLVM_PACKAGE_VERSION = "1:20.1.2-0ubuntu1~24.04.3"
_LIBLLVM_OWNER = "dpkg:libllvm20:amd64"
_LIBLLVM_PATH = PurePosixPath("usr/lib/x86_64-linux-gnu/libLLVM.so.20.1")
_LIBLLVM_DEB_SHA256 = "f018e71c72c7a4742fb1aff9dc98b45586f42e6ea464d4918af7e3772b7f0658"
_LIBLLVM_ORIGINAL_SHA256 = (
    "4b93481bd1c9d42c0951275dd275d4a9d30db78c309ae2cc0405669bc6dbbf8a"
)
_LIBLLVM_STALE_RUNPATH = b"$ORIGIN/../lib"
_ALLOWED_PAX_HEADERS = frozenset(
    {
        "SCHILY.xattr.security.capability",
        "linkpath",
        "mtime",
        "path",
        "size",
    },
)
_OCI_MANIFEST_MEDIA_TYPES = frozenset(
    {
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    },
)
_OCI_CONFIG_MEDIA_TYPES = frozenset(
    {
        "application/vnd.oci.image.config.v1+json",
        "application/vnd.docker.container.image.v1+json",
    },
)
_GZIP_LAYER_MEDIA_TYPES = frozenset(
    {
        "application/vnd.oci.image.layer.v1.tar+gzip",
        "application/vnd.docker.image.rootfs.diff.tar.gzip",
    },
)
_PLAIN_LAYER_MEDIA_TYPES = frozenset(
    {
        "application/vnd.oci.image.layer.v1.tar",
        "application/vnd.docker.image.rootfs.diff.tar",
    },
)


class ControlledBaseError(RuntimeError):
    """受控 base 的输入、物化树或审计输出不满足契约。"""


def _handle_cleanup_failure(
    cleanup_failure: BaseException,
    active_failure: BaseException | None,
    *,
    message: str,
    interrupt_note: str,
) -> None:
    """统一受控 base 清理失败的稳定边界与控制流优先级。"""
    if active_failure is not None and not isinstance(active_failure, Exception):
        add_note_safely(active_failure, interrupt_note)
        return
    if not isinstance(cleanup_failure, Exception):
        if active_failure is None:
            raise cleanup_failure
        raise cleanup_failure from active_failure
    if active_failure is not None:
        cleanup_failure.__cause__ = active_failure
        cleanup_failure.__suppress_context__ = True
    raise ControlledBaseError(message) from cleanup_failure


def _rmtree_owned_tree(root: Path) -> None:
    """递归删除本轮目录；仅顶层确实缺失时接受 ``ENOENT``。"""
    try:
        shutil.rmtree(root)
    except FileNotFoundError:
        try:
            root.lstat()
        except FileNotFoundError:
            return
        raise


def _cleanup_private_scratch(
    scratch: Path,
    active_failure: BaseException | None,
    *,
    label: str,
) -> None:
    try:
        _rmtree_owned_tree(scratch)
    except BaseException as cleanup_failure:
        _handle_cleanup_failure(
            cleanup_failure,
            active_failure,
            message=f"无法清理{label}私有临时目录",
            interrupt_note=f"{label}中断后的私有临时目录清理未完全成功",
        )


@contextmanager
def _private_scratch_directory(
    parent: Path,
    *,
    prefix: str,
    label: str,
) -> Iterator[Path]:
    """创建已知路径的私有 scratch，不让隐式 cleanup 改写中断。"""
    scratch = parent / f".{prefix}{uuid.uuid4().hex}"
    cleanup_scratch = True
    active_failure: BaseException | None = None
    try:
        try:
            scratch.mkdir(mode=0o700)
        except FileExistsError as exc:
            # UUID 冲突路径不属于本轮，不得清理。
            cleanup_scratch = False
            raise ControlledBaseError(
                f"{label}私有临时目录已存在",
            ) from exc
        except OSError as exc:
            raise ControlledBaseError(
                f"无法创建{label}私有临时目录",
            ) from exc
        yield scratch
    except BaseException as exc:
        active_failure = exc
        raise
    finally:
        # active_failure 只记录本 generator 作用域，不读取调用者 ambient
        # exception；FileExists 路径不属于本轮，唯一跳过 cleanup。
        if cleanup_scratch:
            _cleanup_private_scratch(scratch, active_failure, label=label)


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON object 含重复 key")
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> object:
    raise ValueError(f"JSON 含非标准常量: {value}")


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _audit_text(value: str, *, label: str, max_length: int = 512) -> str:
    if (
        not value
        or len(value) > max_length
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{label}格式无效")
    if value.strip().casefold() in {
        "n/a",
        "noassertion",
        "none",
        "not-applicable",
        "tbd",
        "unknown",
    }:
        raise ValueError(f"{label}不得使用未解析占位值")
    return value


def _sha256(value: str, *, label: str) -> str:
    if not _SHA256_PATTERN.fullmatch(value):
        raise ValueError(f"{label}必须是小写 SHA-256")
    return value


def _oci_digest(value: str, *, label: str) -> str:
    if not value.startswith("sha256:"):
        raise ValueError(f"{label}只接受 sha256 digest")
    _sha256(value[7:], label=label)
    return value


def _relative_path(value: str, *, label: str) -> str:
    if (
        not value
        or value.startswith("/")
        or value.endswith("/")
        or "\\" in value
        or "//" in value
    ):
        raise ValueError(f"{label}必须是规范相对 POSIX 路径")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label}不是 UTF-8") from exc
    path = PurePosixPath(value)
    if (
        len(encoded) > 4095
        or not path.parts
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(len(part.encode("utf-8")) > 255 for part in path.parts)
        or any(any(ord(character) < 32 for character in part) for part in path.parts)
    ):
        raise ValueError(f"{label}包含非法路径段")
    return value


class LockedSourceFile(BaseModel):
    """package lock 中一个仓库索引输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    sha256: str

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _relative_path(value, label="source file path")

    @field_validator("sha256")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        return _sha256(value, label="source file sha256")


class LockedCapability(BaseModel):
    """一项 base 能力及其必须存在的 guest 证据。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str
    evidence: tuple[str, ...]

    @field_validator("evidence", mode="before")
    @classmethod
    def _array_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list):
            raise ValueError("capability evidence 必须是 JSON array")
        return tuple(value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _audit_text(value, label="capability name")

    @field_validator("evidence")
    @classmethod
    def _validate_evidence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        validated = tuple(
            _relative_path(path, label="capability evidence") for path in value
        )
        if not validated or validated != tuple(sorted(set(validated))):
            raise ValueError("capability evidence 必须非空、排序且唯一")
        return validated


class LockedPackage(BaseModel):
    """一个已安装 dpkg package 及其锁定来源。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str
    version: str
    architecture: Literal["amd64", "arm64", "all"]
    source_kind: Literal["oci-layer", "deb"]
    deb_path: str | None = None
    deb_sha256: str | None = None
    notice_path: str
    notice_target: str
    license: str

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not _PACKAGE_NAME_PATTERN.fullmatch(value):
            raise ValueError("package name 格式无效")
        return value

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        if not _SAFE_VERSION_PATTERN.fullmatch(value):
            raise ValueError("package version 格式无效")
        return value

    @field_validator("deb_path", "notice_path", "notice_target")
    @classmethod
    def _validate_paths(cls, value: str | None, info: object) -> str | None:
        if value is None:
            return None
        return _relative_path(
            value,
            label=str(getattr(info, "field_name", "package path")),
        )

    @field_validator("deb_sha256")
    @classmethod
    def _validate_deb_hash(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _sha256(value, label="deb sha256")

    @field_validator("license")
    @classmethod
    def _validate_license(cls, value: str) -> str:
        return _audit_text(value, label="package license")

    @model_validator(mode="after")
    def _validate_source(self) -> Self:
        has_deb = self.deb_path is not None and self.deb_sha256 is not None
        if (self.source_kind == "deb") != has_deb:
            raise ValueError("deb package 必须且只能声明 deb_path/deb_sha256")
        return self


class LockedSharedFile(BaseModel):
    """dpkg `.list` 发生合法共享时的唯一 owner 决策。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    owner: str

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _relative_path(value, label="shared file path")

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        if not value.startswith("dpkg:") or len(value.split(":")) != 3:
            raise ValueError("shared file owner 格式无效")
        return value


class LockedGeneratedFile(BaseModel):
    """不属于 dpkg payload 的精确 generated-base 文件。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    rule: str
    source: str
    version: str
    license: str

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _relative_path(value, label="generated file path")

    @field_validator("rule", "source", "version", "license")
    @classmethod
    def _validate_text(cls, value: str, info: object) -> str:
        return _audit_text(
            value,
            label=str(getattr(info, "field_name", "generated field")),
        )


class ControlledBasePackageLock(BaseModel):
    """受控 base 的全部离线解析结果与外部输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1]
    recipe_version: Literal["ubuntu-oci-deb-v1"]
    architecture: Literal["amd64", "arm64"]
    oci_manifest_digest: str
    repository_indices: tuple[LockedSourceFile, ...]
    capabilities: tuple[LockedCapability, ...]
    packages: tuple[LockedPackage, ...]
    shared_files: tuple[LockedSharedFile, ...] = ()
    generated_files: tuple[LockedGeneratedFile, ...] = ()

    @field_validator(
        "repository_indices",
        "capabilities",
        "packages",
        "shared_files",
        "generated_files",
        mode="before",
    )
    @classmethod
    def _arrays_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list):
            raise ValueError("package lock array 字段必须是 JSON array")
        return tuple(value)

    @field_validator("oci_manifest_digest")
    @classmethod
    def _validate_manifest_digest(cls, value: str) -> str:
        return _oci_digest(value, label="OCI manifest digest")

    @field_validator("repository_indices")
    @classmethod
    def _validate_indices(
        cls,
        value: tuple[LockedSourceFile, ...],
    ) -> tuple[LockedSourceFile, ...]:
        paths = tuple(item.path for item in value)
        if not value or paths != tuple(sorted(set(paths))):
            raise ValueError("repository_indices 必须非空、排序且唯一")
        return value

    @field_validator("capabilities")
    @classmethod
    def _validate_capabilities(
        cls,
        value: tuple[LockedCapability, ...],
    ) -> tuple[LockedCapability, ...]:
        names = tuple(item.name for item in value)
        if names != _CAPABILITIES:
            raise ValueError("base capabilities 不完整或未固定排序")
        return value

    @field_validator("packages")
    @classmethod
    def _validate_packages(
        cls,
        value: tuple[LockedPackage, ...],
    ) -> tuple[LockedPackage, ...]:
        keys = tuple((item.name, item.architecture) for item in value)
        if not value or keys != tuple(sorted(set(keys))):
            raise ValueError("packages 必须非空并按 name/architecture 排序")
        targets = tuple(item.notice_target for item in value)
        if len(targets) != len(set(targets)):
            raise ValueError("package notice_target 重复")
        return value

    @field_validator("shared_files", "generated_files")
    @classmethod
    def _validate_path_arrays(cls, value: tuple[object, ...]) -> tuple[object, ...]:
        paths = tuple(
            cast("LockedSharedFile | LockedGeneratedFile", item).path for item in value
        )
        if paths != tuple(sorted(set(paths))):
            raise ValueError("显式 file 规则必须按 path 排序且唯一")
        return value

    @model_validator(mode="after")
    def _validate_cross_references(self) -> Self:
        package_owners = {
            f"dpkg:{package.name}:{package.architecture}" for package in self.packages
        }
        if any(item.owner not in package_owners for item in self.shared_files):
            raise ValueError("shared file owner 未命中 package")
        shared = {item.path for item in self.shared_files}
        generated = {item.path for item in self.generated_files}
        if shared & generated:
            raise ValueError("同一路径不能同时声明 shared/generated owner")
        return self


@dataclass(frozen=True, slots=True)
class ControlledBaseSpec:
    """一次离线受控 base 物化的全部显式输入。"""

    source_root: Path
    oci_archive: Path
    package_lock: Path
    target: Path
    source_date_epoch: int


@dataclass(frozen=True, slots=True)
class ControlledBaseResult:
    """构建成功后的稳定输出身份。"""

    target: Path
    base_rootfs_path: Path
    base_rootfs_sha256: str
    build_lock_path: Path
    provenance_path: Path
    member_count: int
    package_count: int


@dataclass(frozen=True, slots=True)
class ControlledBaseLockSpec:
    """从最终/上游 OCI 与 deb checksum manifest 生成 package lock。"""

    source_root: Path
    oci_archive: Path
    base_oci_archive: Path
    deb_checksums: Path
    deb_root: Path
    deb_manifest_prefix: str
    repository_indices: tuple[Path, ...]
    target: Path
    architecture: Literal["amd64", "arm64"]
    source_date_epoch: int


@dataclass(frozen=True, slots=True)
class ControlledBaseLockResult:
    """自动生成 package lock 的稳定摘要。"""

    path: Path
    sha256: str
    package_count: int
    deb_package_count: int
    oci_package_count: int


EntryKind = Literal["directory", "file", "symlink"]


@dataclass(slots=True)
class _TreeEntry:
    path: PurePosixPath
    kind: EntryKind
    payload: Path | None
    linkname: str
    mode: int
    origin: str


@dataclass(frozen=True, slots=True)
class _AccountLine:
    raw: bytes
    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _AccountTable:
    path: PurePosixPath
    entry: _TreeEntry
    rows: tuple[_AccountLine, ...]


@dataclass(frozen=True, slots=True)
class _AccountState:
    passwd: _AccountTable
    group: _AccountTable
    shadow: _AccountTable
    gshadow: _AccountTable | None
    subuid: _AccountTable | None
    subgid: _AccountTable | None


@dataclass(frozen=True, slots=True)
class _OciDescriptor:
    media_type: str
    digest: str
    size: int


@dataclass(frozen=True, slots=True)
class _OciIdentity:
    manifest_digest: str
    config_digest: str
    layer_digests: tuple[str, ...]
    layer_diff_ids: tuple[str, ...]
    os_version: str


@dataclass(frozen=True, slots=True)
class _PackageAudit:
    package: LockedPackage
    owner: str
    installed_tree_sha256: str
    notice_payload: bytes
    notice_sha256: str


def _strict_json_bytes(payload: bytes, *, label: str) -> object:
    try:
        text = payload.decode("utf-8")
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ControlledBaseError(f"{label} 不是严格 UTF-8 JSON") from exc


def _canonical_json(payload: object) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")


def _source_file(source_root: Path, relative: str, *, label: str) -> Path:
    path = source_root / _relative_path(relative, label=label)
    try:
        resolved = path.resolve(strict=True)
        path_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise ControlledBaseError(f"{label}不存在或不可访问") from exc
    if not resolved.is_relative_to(source_root) or not stat.S_ISREG(path_stat.st_mode):
        raise ControlledBaseError(f"{label}必须是 source_root 内普通文件")
    current = source_root
    for part in PurePosixPath(relative).parts:
        current /= part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                raise ControlledBaseError(f"{label}不得经过 symlink")
        except OSError as exc:
            raise ControlledBaseError(f"无法复核{label}") from exc
    return resolved


def _validated_source_root(path: Path) -> Path:
    """先按词法路径拒绝相对输入与 symlink 链，再解析真实来源根。"""
    if not path.is_absolute():
        raise ControlledBaseError("source_root 必须是绝对普通目录")
    current = Path(path.anchor)
    try:
        for part in path.parts[1:]:
            current /= part
            if stat.S_ISLNK(current.lstat().st_mode):
                raise ControlledBaseError("source_root 不得经过 symlink")
        resolved = path.resolve(strict=True)
        source_stat = resolved.stat(follow_symlinks=False)
    except ControlledBaseError:
        raise
    except OSError as exc:
        raise ControlledBaseError("source_root 不存在或不可访问") from exc
    if not stat.S_ISDIR(source_stat.st_mode):
        raise ControlledBaseError("source_root 必须是绝对普通目录")
    return resolved


def _validated_inputs(  # noqa: C901 — 路径与严格 lock 必须在写输出前闭合
    spec: ControlledBaseSpec,
) -> tuple[Path, Path, Path, ControlledBasePackageLock, str]:
    if os.name != "posix" or not all(
        isinstance(path, Path)
        for path in (spec.source_root, spec.oci_archive, spec.package_lock, spec.target)
    ):
        raise ControlledBaseError("受控 base builder 仅接受 POSIX Path 输入")
    if (
        isinstance(spec.source_date_epoch, bool)
        or not isinstance(spec.source_date_epoch, int)
        or not 0 <= spec.source_date_epoch <= 0xFFFFFFFF
    ):
        raise ControlledBaseError("source_date_epoch 超出 gzip 可表示范围")
    source_root = _validated_source_root(spec.source_root)
    try:
        oci_relative = spec.oci_archive.relative_to(source_root).as_posix()
        lock_relative = spec.package_lock.relative_to(source_root).as_posix()
    except ValueError as exc:
        raise ControlledBaseError(
            "OCI archive/package lock 必须位于 source_root",
        ) from exc
    oci_archive = _source_file(source_root, oci_relative, label="OCI archive")
    package_lock_path = _source_file(
        source_root,
        lock_relative,
        label="package lock",
    )
    lock_stat = package_lock_path.stat(follow_symlinks=False)
    if not 0 < lock_stat.st_size <= _MAX_PACKAGE_LOCK_BYTES:
        raise ControlledBaseError("package lock 大小无效")
    lock_bytes = package_lock_path.read_bytes()
    try:
        parsed = _strict_json_bytes(lock_bytes, label="package lock")
        package_lock = ControlledBasePackageLock.model_validate(parsed)
    except (ValidationError, ValueError) as exc:
        raise ControlledBaseError("package lock 不符合 schema") from exc
    target = spec.target
    if not target.is_absolute() or ".." in target.parts:
        raise ControlledBaseError("target 必须是规范绝对路径")
    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        target_stat = None
    except OSError as exc:
        raise ControlledBaseError("无法检查 target") from exc
    if target_stat is not None:
        if not stat.S_ISDIR(target_stat.st_mode) or any(target.iterdir()):
            raise ControlledBaseError("target 必须不存在或为空")
    return (
        source_root,
        oci_archive,
        target,
        package_lock,
        _sha256_bytes(lock_bytes),
    )


def _tar_member_path(member: tarfile.TarInfo, *, label: str) -> PurePosixPath:
    raw_name = member.name
    if member.isdir():
        raw_name = raw_name.rstrip("/")
    try:
        validated = _relative_path(raw_name, label=label)
    except ValueError as exc:
        raise ControlledBaseError(f"{label}路径无效") from exc
    return PurePosixPath(validated)


def _validate_pax(member: tarfile.TarInfo, *, label: str) -> None:
    if any(
        key not in _ALLOWED_PAX_HEADERS or key.startswith("GNU.sparse")
        for key in member.pax_headers
    ):
        raise ControlledBaseError(f"{label}含未允许 PAX header")
    capability = member.pax_headers.get("SCHILY.xattr.security.capability")
    if capability is not None and not 0 < len(capability) <= 1024:
        raise ControlledBaseError(f"{label} capability xattr 大小无效")
    if member.type == tarfile.GNUTYPE_SPARSE:
        raise ControlledBaseError(f"{label}不得是 sparse member")


def _read_tar_member(
    archive: tarfile.TarFile,
    member: tarfile.TarInfo,
    *,
    size_limit: int,
    label: str,
) -> bytes:
    if not member.isfile() or member.size < 0 or member.size > size_limit:
        raise ControlledBaseError(f"{label}必须是大小受限的普通文件")
    extracted = archive.extractfile(member)
    if extracted is None:
        raise ControlledBaseError(f"无法读取{label}")
    with extracted:
        payload = extracted.read(size_limit + 1)
    if len(payload) != member.size or len(payload) > size_limit:
        raise ControlledBaseError(f"{label}读取大小不一致")
    return payload


def _descriptor(value: object, *, label: str) -> _OciDescriptor:
    if not isinstance(value, dict):
        raise ControlledBaseError(f"{label}不是 descriptor object")
    allowed = {
        "annotations",
        "artifactType",
        "data",
        "digest",
        "mediaType",
        "platform",
        "size",
        "urls",
    }
    if any(not isinstance(key, str) or key not in allowed for key in value):
        raise ControlledBaseError(f"{label}含未知字段")
    media_type = value.get("mediaType")
    digest = value.get("digest")
    size = value.get("size")
    if (
        not isinstance(media_type, str)
        or not isinstance(digest, str)
        or isinstance(size, bool)
        or not isinstance(size, int)
        or size < 0
    ):
        raise ControlledBaseError(f"{label}字段类型无效")
    try:
        validated_digest = _oci_digest(digest, label=label)
    except ValueError as exc:
        raise ControlledBaseError(f"{label} digest 无效") from exc
    return _OciDescriptor(media_type, validated_digest, size)


def _outer_archive_members(
    archive: tarfile.TarFile,
) -> dict[PurePosixPath, tarfile.TarInfo]:
    members: dict[PurePosixPath, tarfile.TarInfo] = {}
    total = 0
    for index, member in enumerate(archive):
        if index >= _MAX_LAYER_MEMBERS:
            raise ControlledBaseError("OCI archive member 数超过上限")
        _validate_pax(member, label="OCI archive member")
        path = _tar_member_path(member, label="OCI archive member")
        if path in members:
            raise ControlledBaseError("OCI archive 含重复路径")
        if not (member.isdir() or member.isfile()):
            raise ControlledBaseError("OCI archive 只接受 directory/regular member")
        if member.isfile():
            total += member.size
            if total > _MAX_OCI_ARCHIVE_BYTES:
                raise ControlledBaseError("OCI archive 展开字节超过上限")
        members[path] = member
    return members


def _blob_path(digest: str) -> PurePosixPath:
    return PurePosixPath("blobs/sha256") / digest.removeprefix("sha256:")


def _copy_descriptor_blob(
    archive: tarfile.TarFile,
    members: Mapping[PurePosixPath, tarfile.TarInfo],
    descriptor: _OciDescriptor,
    destination: Path,
    *,
    label: str,
) -> None:
    member = members.get(_blob_path(descriptor.digest))
    if member is None or not member.isfile() or member.size != descriptor.size:
        raise ControlledBaseError(f"{label} descriptor 未命中精确 blob")
    extracted = archive.extractfile(member)
    if extracted is None:
        raise ControlledBaseError(f"无法读取{label} blob")
    digest = hashlib.sha256()
    total = 0
    try:
        with extracted, destination.open("xb") as target:
            while chunk := extracted.read(1 << 20):
                total += len(chunk)
                if total > descriptor.size:
                    raise ControlledBaseError(f"{label} blob 超出 descriptor size")
                digest.update(chunk)
                target.write(chunk)
    except OSError as exc:
        raise ControlledBaseError(f"无法复制{label} blob") from exc
    if total != descriptor.size or f"sha256:{digest.hexdigest()}" != descriptor.digest:
        raise ControlledBaseError(f"{label} blob SHA-256/size 不匹配")


def _json_object(payload: bytes, *, label: str) -> dict[str, object]:
    parsed = _strict_json_bytes(payload, label=label)
    if not isinstance(parsed, dict):
        raise ControlledBaseError(f"{label} 必须是 JSON object")
    return parsed


def _oci_index_descriptor(
    archive: tarfile.TarFile,
    members: Mapping[PurePosixPath, tarfile.TarInfo],
    expected_manifest_digest: str | None,
) -> _OciDescriptor:
    index_member = members.get(PurePosixPath("index.json"))
    if index_member is None:
        raise ControlledBaseError("OCI archive 缺少 index.json")
    index = _json_object(
        _read_tar_member(
            archive,
            index_member,
            size_limit=_MAX_METADATA_BYTES,
            label="OCI index",
        ),
        label="OCI index",
    )
    if index.get("schemaVersion") != 2:
        raise ControlledBaseError("OCI index schemaVersion 无效")
    raw_manifests = index.get("manifests")
    if not isinstance(raw_manifests, list) or len(raw_manifests) != 1:
        raise ControlledBaseError("OCI index 必须只声明一个 manifest")
    manifest = _descriptor(raw_manifests[0], label="OCI manifest")
    if manifest.media_type not in _OCI_MANIFEST_MEDIA_TYPES:
        raise ControlledBaseError("OCI index manifest 身份不匹配")
    if (
        expected_manifest_digest is not None
        and manifest.digest != expected_manifest_digest
    ):
        raise ControlledBaseError("OCI index manifest digest 与锁定输入不匹配")
    platform_value = cast("dict[str, object]", raw_manifests[0]).get("platform")
    if platform_value is not None:
        if not isinstance(platform_value, dict):
            raise ControlledBaseError("OCI platform 格式无效")
        os_value = platform_value.get("os")
        arch_value = platform_value.get("architecture")
        if os_value != "linux" or arch_value not in {"amd64", "arm64"}:
            raise ControlledBaseError("OCI platform 不是 linux/amd64|arm64")
    return manifest


def _manifest_descriptors(
    payload: bytes,
) -> tuple[_OciDescriptor, tuple[_OciDescriptor, ...]]:
    manifest = _json_object(payload, label="OCI manifest")
    if manifest.get("schemaVersion") != 2:
        raise ControlledBaseError("OCI manifest schemaVersion 无效")
    config = _descriptor(manifest.get("config"), label="OCI config")
    if config.media_type not in _OCI_CONFIG_MEDIA_TYPES:
        raise ControlledBaseError("OCI config mediaType 不支持")
    raw_layers = manifest.get("layers")
    if not isinstance(raw_layers, list) or not raw_layers:
        raise ControlledBaseError("OCI manifest layers 不能为空")
    layers = tuple(_descriptor(layer, label="OCI layer") for layer in raw_layers)
    if any(
        layer.media_type not in _GZIP_LAYER_MEDIA_TYPES | _PLAIN_LAYER_MEDIA_TYPES
        for layer in layers
    ):
        raise ControlledBaseError("OCI layer 压缩格式不支持")
    return config, layers


def _config_identity(
    payload: bytes,
    *,
    architecture: str,
    layer_count: int,
) -> tuple[tuple[str, ...], str]:
    config = _json_object(payload, label="OCI config")
    if config.get("os") != "linux" or config.get("architecture") != architecture:
        raise ControlledBaseError("OCI config platform 与 package lock 不一致")
    rootfs = config.get("rootfs")
    if not isinstance(rootfs, dict) or rootfs.get("type") != "layers":
        raise ControlledBaseError("OCI config rootfs 格式无效")
    raw_diff_ids = rootfs.get("diff_ids")
    if not isinstance(raw_diff_ids, list) or len(raw_diff_ids) != layer_count:
        raise ControlledBaseError("OCI config diff_ids 数量不匹配")
    try:
        if any(not isinstance(value, str) for value in raw_diff_ids):
            raise ValueError("diffID 类型无效")
        diff_ids = tuple(
            _oci_digest(value, label="OCI diffID") for value in raw_diff_ids
        )
    except ValueError as exc:
        raise ControlledBaseError("OCI config diffID 无效") from exc
    raw_config = config.get("config")
    os_version = "24.04"
    if isinstance(raw_config, dict):
        labels = raw_config.get("Labels")
        if isinstance(labels, dict):
            version = labels.get("org.opencontainers.image.version")
            if isinstance(version, str):
                try:
                    os_version = _audit_text(version, label="OCI OS version")
                except ValueError as exc:
                    raise ControlledBaseError("OCI OS version 无效") from exc
    return diff_ids, os_version


def _uncompress_layer(
    source: Path,
    destination: Path,
    *,
    media_type: str,
    expected_diff_id: str,
) -> None:
    digest = hashlib.sha256()
    total = 0
    try:
        source_handle: IO[bytes]
        if media_type in _GZIP_LAYER_MEDIA_TYPES:
            source_handle = cast(IO[bytes], gzip.open(source, "rb"))
        else:
            source_handle = source.open("rb")
        with source_handle, destination.open("xb") as target:
            while chunk := source_handle.read(1 << 20):
                total += len(chunk)
                if total > _MAX_LAYER_EXPANDED_BYTES:
                    raise ControlledBaseError("OCI layer 展开字节超过上限")
                digest.update(chunk)
                target.write(chunk)
    except (OSError, gzip.BadGzipFile, EOFError) as exc:
        raise ControlledBaseError("OCI layer 无法解压") from exc
    if f"sha256:{digest.hexdigest()}" != expected_diff_id:
        raise ControlledBaseError("OCI layer diffID 不匹配")


def _normalise_symlink(path: PurePosixPath, target: str) -> str:
    if not target or "\\" in target or any(ord(character) < 32 for character in target):
        raise ControlledBaseError("OCI layer symlink target 格式无效")
    if target.startswith("/"):
        candidate = posixpath.normpath(target).lstrip("/")
    else:
        candidate = posixpath.normpath(posixpath.join(path.parent.as_posix(), target))
    if candidate in {"", ".", ".."} or candidate.startswith("../"):
        raise ControlledBaseError("OCI layer symlink target 越过 guest root")
    try:
        _relative_path(candidate, label="symlink resolved target")
    except ValueError as exc:
        raise ControlledBaseError("OCI layer symlink target 无法规范化") from exc
    return target


def _normalise_hardlink(target: str) -> PurePosixPath:
    try:
        validated = _relative_path(target, label="hardlink target")
    except ValueError as exc:
        raise ControlledBaseError("OCI layer hardlink target 无效") from exc
    return PurePosixPath(validated)


def _is_descendant(path: PurePosixPath, parent: PurePosixPath) -> bool:
    return path != parent and parent in path.parents


def _remove_tree(
    entries: dict[PurePosixPath, _TreeEntry],
    path: PurePosixPath,
) -> set[PurePosixPath]:
    removed = {
        candidate
        for candidate in entries
        if candidate == path or _is_descendant(candidate, path)
    }
    for candidate in removed:
        del entries[candidate]
    return removed


def _ensure_layer_parents(
    entries: dict[PurePosixPath, _TreeEntry],
    path: PurePosixPath,
    *,
    origin: str,
) -> None:
    missing: list[PurePosixPath] = []
    for parent in path.parents:
        if parent == PurePosixPath("."):
            continue
        entry = entries.get(parent)
        if entry is None:
            missing.append(parent)
            continue
        if entry.kind != "directory":
            raise ControlledBaseError("OCI layer member 祖先不是 directory")
    for parent in reversed(missing):
        entries[parent] = _TreeEntry(
            path=parent,
            kind="directory",
            payload=None,
            linkname="",
            mode=0o755,
            origin=origin,
        )


def _copy_layer_payload(
    archive: tarfile.TarFile,
    member: tarfile.TarInfo,
    payload_root: Path,
    sequence: int,
) -> Path:
    extracted = archive.extractfile(member)
    if extracted is None:
        raise ControlledBaseError("无法读取 OCI layer regular member")
    destination = payload_root / f"payload-{sequence:09d}"
    total = 0
    try:
        with extracted, destination.open("xb") as target:
            while chunk := extracted.read(1 << 20):
                total += len(chunk)
                if total > member.size:
                    raise ControlledBaseError("OCI layer member 内容超过声明大小")
                target.write(chunk)
    except OSError as exc:
        raise ControlledBaseError("无法复制 OCI layer member") from exc
    if total != member.size:
        raise ControlledBaseError("OCI layer member 内容短读")
    return destination


def _layer_members(
    archive: tarfile.TarFile,
) -> list[tuple[PurePosixPath, tarfile.TarInfo]]:
    members: list[tuple[PurePosixPath, tarfile.TarInfo]] = []
    seen: set[PurePosixPath] = set()
    total = 0
    for index, member in enumerate(archive):
        if index >= _MAX_LAYER_MEMBERS:
            raise ControlledBaseError("OCI layer member 数超过上限")
        _validate_pax(member, label="OCI layer member")
        path = _tar_member_path(member, label="OCI layer member")
        if path in seen:
            raise ControlledBaseError("OCI layer 含重复路径")
        seen.add(path)
        if not (member.isdir() or member.isfile() or member.issym() or member.islnk()):
            raise ControlledBaseError("OCI layer 含禁止 special member")
        if member.isfile():
            if member.size < 0:
                raise ControlledBaseError("OCI layer member size 无效")
            total += member.size
            if total > _MAX_LAYER_EXPANDED_BYTES:
                raise ControlledBaseError("OCI layer member 字节超过上限")
        members.append((path, member))
    return members


def _apply_whiteouts(
    entries: dict[PurePosixPath, _TreeEntry],
    members: Sequence[tuple[PurePosixPath, tarfile.TarInfo]],
) -> set[PurePosixPath]:
    removed: set[PurePosixPath] = set()
    for path, member in members:
        name = path.name
        if not name.startswith(".wh."):
            continue
        if not member.isfile() or member.size != 0:
            raise ControlledBaseError("OCI whiteout 必须是空 regular member")
        if name == ".wh..wh..opq":
            parent = path.parent
            for candidate in tuple(entries):
                if _is_descendant(candidate, parent):
                    removed.add(candidate)
                    del entries[candidate]
            continue
        target_name = name.removeprefix(".wh.")
        if not target_name or target_name in {".", ".."}:
            raise ControlledBaseError("OCI whiteout target 无效")
        target = path.parent / target_name
        removed.update(_remove_tree(entries, target))
    return removed


def _apply_layer(
    layer_tar: Path,
    entries: dict[PurePosixPath, _TreeEntry],
    payload_root: Path,
    *,
    origin: str,
    sequence_start: int,
) -> tuple[int, set[PurePosixPath]]:
    try:
        archive = tarfile.open(layer_tar, mode="r:")
    except (OSError, tarfile.TarError) as exc:
        raise ControlledBaseError("OCI layer 不是可读取 tar") from exc
    sequence = sequence_start
    with archive:
        members = _layer_members(archive)
        removed = _apply_whiteouts(entries, members)
        for path, member in members:
            if path.name.startswith(".wh."):
                continue
            _ensure_layer_parents(entries, path, origin=origin)
            existing = entries.get(path)
            if (
                existing is not None
                and existing.kind == "directory"
                and not member.isdir()
            ):
                descendants = [item for item in entries if _is_descendant(item, path)]
                if descendants:
                    raise ControlledBaseError(
                        "OCI layer 未 whiteout 非空 directory 即改型",
                    )
            if member.isdir():
                entries[path] = _TreeEntry(
                    path=path,
                    kind="directory",
                    payload=None,
                    linkname="",
                    mode=member.mode,
                    origin=origin,
                )
                continue
            if member.isfile():
                payload = _copy_layer_payload(archive, member, payload_root, sequence)
                sequence += 1
                entries[path] = _TreeEntry(
                    path=path,
                    kind="file",
                    payload=payload,
                    linkname="",
                    mode=member.mode,
                    origin=origin,
                )
                continue
            if member.issym():
                entries[path] = _TreeEntry(
                    path=path,
                    kind="symlink",
                    payload=None,
                    linkname=_normalise_symlink(path, member.linkname),
                    mode=0o777,
                    origin=origin,
                )
                continue
            target_path = _normalise_hardlink(member.linkname)
            target = entries.get(target_path)
            if target is None or target.kind != "file" or target.payload is None:
                raise ControlledBaseError("OCI hardlink 未命中既有 regular file")
            entries[path] = _TreeEntry(
                path=path,
                kind="file",
                payload=target.payload,
                linkname="",
                mode=member.mode,
                origin=origin,
            )
    return sequence, removed


def _garbage_collect_payloads(
    entries: Mapping[PurePosixPath, _TreeEntry],
    payload_root: Path,
) -> None:
    referenced = {
        entry.payload
        for entry in entries.values()
        if entry.kind == "file" and entry.payload is not None
    }
    try:
        for payload in payload_root.iterdir():
            if payload not in referenced:
                payload.unlink()
    except OSError as exc:
        raise ControlledBaseError("无法回收被后续 OCI layer 覆盖的 payload") from exc


def _materialise_oci(
    archive_path: Path,
    scratch: Path,
    *,
    architecture: str,
    expected_manifest_digest: str | None,
) -> tuple[dict[PurePosixPath, _TreeEntry], _OciIdentity]:
    try:
        archive = tarfile.open(archive_path, mode="r:")
    except (OSError, tarfile.TarError) as exc:
        raise ControlledBaseError("OCI image-save archive 不是未压缩 tar") from exc
    entries: dict[PurePosixPath, _TreeEntry] = {}
    payload_root = scratch / "payloads"
    payload_root.mkdir(mode=0o700)
    with archive:
        members = _outer_archive_members(archive)
        manifest_descriptor = _oci_index_descriptor(
            archive,
            members,
            expected_manifest_digest,
        )
        manifest_payload = _read_tar_member(
            archive,
            members[_blob_path(manifest_descriptor.digest)],
            size_limit=_MAX_METADATA_BYTES,
            label="OCI manifest",
        )
        if (
            len(manifest_payload) != manifest_descriptor.size
            or f"sha256:{_sha256_bytes(manifest_payload)}" != manifest_descriptor.digest
        ):
            raise ControlledBaseError("OCI manifest descriptor 不匹配")
        config_descriptor, layer_descriptors = _manifest_descriptors(manifest_payload)
        config_payload = _read_tar_member(
            archive,
            members.get(_blob_path(config_descriptor.digest))
            or cast(tarfile.TarInfo, None),
            size_limit=_MAX_METADATA_BYTES,
            label="OCI config",
        )
        if (
            len(config_payload) != config_descriptor.size
            or f"sha256:{_sha256_bytes(config_payload)}" != config_descriptor.digest
        ):
            raise ControlledBaseError("OCI config descriptor 不匹配")
        diff_ids, os_version = _config_identity(
            config_payload,
            architecture=architecture,
            layer_count=len(layer_descriptors),
        )
        expected_blob_paths = {
            _blob_path(manifest_descriptor.digest),
            _blob_path(config_descriptor.digest),
            *(_blob_path(layer.digest) for layer in layer_descriptors),
        }
        actual_blob_paths = {
            path
            for path, member in members.items()
            if member.isfile() and path.parent == PurePosixPath("blobs/sha256")
        }
        if actual_blob_paths != expected_blob_paths:
            raise ControlledBaseError("OCI archive 含未引用或缺失 blob")
        sequence = 0
        for index, (descriptor, diff_id) in enumerate(
            zip(layer_descriptors, diff_ids, strict=True),
        ):
            compressed = scratch / f"layer-{index:04d}.blob"
            uncompressed = scratch / f"layer-{index:04d}.tar"
            _copy_descriptor_blob(
                archive,
                members,
                descriptor,
                compressed,
                label=f"OCI layer {index}",
            )
            _uncompress_layer(
                compressed,
                uncompressed,
                media_type=descriptor.media_type,
                expected_diff_id=diff_id,
            )
            sequence, _removed = _apply_layer(
                uncompressed,
                entries,
                payload_root,
                origin=descriptor.digest,
                sequence_start=sequence,
            )
            _garbage_collect_payloads(entries, payload_root)
            try:
                compressed.unlink()
                uncompressed.unlink()
            except OSError as exc:
                raise ControlledBaseError("无法回收已验证 OCI layer 临时文件") from exc
    identity = _OciIdentity(
        manifest_digest=manifest_descriptor.digest,
        config_digest=config_descriptor.digest,
        layer_digests=tuple(item.digest for item in layer_descriptors),
        layer_diff_ids=diff_ids,
        os_version=os_version,
    )
    return entries, identity


def _entry_bytes(entry: _TreeEntry) -> bytes:
    if entry.kind == "file" and entry.payload is not None:
        try:
            return entry.payload.read_bytes()
        except OSError as exc:
            raise ControlledBaseError("无法读取物化 regular file") from exc
    if entry.kind == "symlink":
        return entry.linkname.encode("utf-8")
    raise ControlledBaseError("目标不是可读取的非目录 member")


def _entry_sha256(entry: _TreeEntry) -> str:
    if entry.kind == "symlink":
        return _sha256_bytes(entry.linkname.encode("utf-8"))
    if entry.kind != "file" or entry.payload is None:
        raise ControlledBaseError("directory 没有内容摘要")
    return _sha256_file(entry.payload)


def _resolve_regular(  # noqa: C901 — guest 路径可在任一祖先节点跟随 symlink
    entries: Mapping[PurePosixPath, _TreeEntry],
    path: PurePosixPath,
) -> _TreeEntry:
    current = path
    seen: set[PurePosixPath] = set()
    for _hop in range(_MAX_SYMLINK_HOPS):
        if current in seen:
            raise ControlledBaseError("guest symlink 循环")
        seen.add(current)
        parts = current.parts
        followed = False
        for index in range(1, len(parts) + 1):
            candidate = PurePosixPath(*parts[:index])
            entry = entries.get(candidate)
            if entry is None:
                if index == len(parts):
                    raise ControlledBaseError("guest path 缺失")
                continue
            if entry.kind == "symlink":
                target = entry.linkname
                if target.startswith("/"):
                    resolved = posixpath.normpath(target).lstrip("/")
                else:
                    resolved = posixpath.normpath(
                        posixpath.join(candidate.parent.as_posix(), target),
                    )
                suffix = parts[index:]
                if suffix:
                    resolved = posixpath.normpath(
                        posixpath.join(resolved, *suffix),
                    )
                if resolved in {"", ".", ".."} or resolved.startswith("../"):
                    raise ControlledBaseError("guest symlink 越过 root")
                current = PurePosixPath(resolved)
                followed = True
                break
            if index < len(parts) and entry.kind != "directory":
                raise ControlledBaseError("guest path 祖先不是 directory")
            if index == len(parts):
                if entry.kind == "file" and entry.payload is not None:
                    return entry
                raise ControlledBaseError("guest path 未解析到 regular file")
        if not followed:
            raise ControlledBaseError("guest path 缺失")
    raise ControlledBaseError("guest symlink hop 超过上限")


def _read_guest_text(
    entries: Mapping[PurePosixPath, _TreeEntry],
    path: str,
    *,
    size_limit: int,
) -> str:
    entry = _resolve_regular(entries, PurePosixPath(path))
    payload = _entry_bytes(entry)
    if len(payload) > size_limit:
        raise ControlledBaseError(f"/{path} 超过文本上限")
    try:
        return payload.decode("utf-8")
    except UnicodeError as exc:
        raise ControlledBaseError(f"/{path} 不是 UTF-8 文本") from exc


def _parse_dpkg_status(  # noqa: C901 — Debian control paragraph 严格解析
    entries: Mapping[PurePosixPath, _TreeEntry],
) -> dict[tuple[str, str], str]:
    text = _read_guest_text(
        entries,
        "var/lib/dpkg/status",
        size_limit=_MAX_METADATA_BYTES,
    )
    installed: dict[tuple[str, str], str] = {}
    for paragraph in text.split("\n\n"):
        if not paragraph.strip():
            continue
        fields: dict[str, str] = {}
        current: str | None = None
        for line in paragraph.splitlines():
            if line.startswith((" ", "\t")):
                if current is None:
                    raise ControlledBaseError("dpkg status continuation 无字段")
                fields[current] += "\n" + line[1:]
                continue
            if ":" not in line:
                raise ControlledBaseError("dpkg status 字段格式无效")
            field_name, value = line.split(":", 1)
            if field_name in fields:
                raise ControlledBaseError("dpkg status paragraph 字段重复")
            fields[field_name] = value.lstrip()
            current = field_name
        if fields.get("Status") != "install ok installed":
            continue
        name = fields.get("Package")
        architecture = fields.get("Architecture")
        version = fields.get("Version")
        if (
            name is None
            or architecture not in {"amd64", "arm64", "all"}
            or version is None
            or not _PACKAGE_NAME_PATTERN.fullmatch(name)
            or not _SAFE_VERSION_PATTERN.fullmatch(version)
        ):
            raise ControlledBaseError("dpkg installed package 身份无效")
        package_key = (name, architecture)
        if package_key in installed:
            raise ControlledBaseError("dpkg installed package 身份重复")
        installed[package_key] = version
    if not installed:
        raise ControlledBaseError("dpkg status 没有 installed package")
    return installed


def _package_info_path(
    entries: Mapping[PurePosixPath, _TreeEntry],
    package: LockedPackage,
    suffix: str,
    *,
    required: bool,
) -> PurePosixPath | None:
    candidates = (
        PurePosixPath(
            f"var/lib/dpkg/info/{package.name}:{package.architecture}.{suffix}"
        ),
        PurePosixPath(f"var/lib/dpkg/info/{package.name}.{suffix}"),
    )
    present = [candidate for candidate in candidates if candidate in entries]
    if len(present) > 1:
        raise ControlledBaseError("dpkg info 同一 package 存在歧义文件")
    if not present:
        if required:
            raise ControlledBaseError(f"dpkg package {package.name} 缺少 .{suffix}")
        return None
    return present[0]


def _parse_package_list(
    entries: Mapping[PurePosixPath, _TreeEntry],
    package: LockedPackage,
) -> set[PurePosixPath]:
    list_path = _package_info_path(entries, package, "list", required=True)
    assert list_path is not None
    text = _read_guest_text(
        entries,
        list_path.as_posix(),
        size_limit=_MAX_METADATA_BYTES,
    )
    paths: set[PurePosixPath] = set()
    for line in text.splitlines():
        if line in {"", "/", "/."}:
            continue
        if not line.startswith("/"):
            raise ControlledBaseError("dpkg .list 含非绝对 guest path")
        candidate = line.removeprefix("/").rstrip("/")
        try:
            validated = _relative_path(candidate, label="dpkg .list path")
        except ValueError as exc:
            raise ControlledBaseError("dpkg .list path 无效") from exc
        path = PurePosixPath(validated)
        if path in paths:
            raise ControlledBaseError("dpkg .list path 重复")
        # Ubuntu base 预置 dpkg path-exclude：`.list`/md5sums 仍声明被策略
        # 排除的 docs/locales。owner 闭包只覆盖最终实际存在的 member；完整
        # package 身份另由 status、OCI/deb digest 与最终 tree digest 共同绑定。
        if path in entries:
            paths.add(path)
    if not paths:
        raise ControlledBaseError("dpkg .list 为空")
    return paths


def _verify_package_md5sums(  # noqa: C901 — md5sums 与实际文件树需一次闭合
    entries: Mapping[PurePosixPath, _TreeEntry],
    package: LockedPackage,
) -> None:
    md5_path = _package_info_path(entries, package, "md5sums", required=False)
    if md5_path is None:
        return
    text = _read_guest_text(
        entries,
        md5_path.as_posix(),
        size_limit=_MAX_METADATA_BYTES,
    )
    seen: set[PurePosixPath] = set()
    for line in text.splitlines():
        if not line:
            continue
        if "  " not in line:
            raise ControlledBaseError("dpkg md5sums 行格式无效")
        expected, raw_path = line.split("  ", 1)
        if not _MD5_PATTERN.fullmatch(expected):
            raise ControlledBaseError("dpkg md5sums digest 无效")
        try:
            path = PurePosixPath(_relative_path(raw_path, label="dpkg md5 path"))
        except ValueError as exc:
            raise ControlledBaseError("dpkg md5sums path 无效") from exc
        if path in seen:
            raise ControlledBaseError("dpkg md5sums path 重复")
        seen.add(path)
        entry = entries.get(path)
        if entry is None:
            continue
        if entry.kind != "file" or entry.payload is None:
            raise ControlledBaseError("dpkg md5sums 未命中 regular file")
        digest = hashlib.md5(  # noqa: S324 — dpkg md5sums 格式固定为 MD5
            entry.payload.read_bytes(),
            usedforsecurity=False,
        ).hexdigest()
        if digest != expected:
            raise ControlledBaseError("dpkg md5sums 内容不匹配")


def _verify_deb_input(source_root: Path, package: LockedPackage) -> None:
    if package.source_kind != "deb":
        return
    deb_path = package.deb_path
    deb_sha256 = package.deb_sha256
    if deb_path is None or deb_sha256 is None:
        raise ControlledBaseError("deb package 缺少已验证来源")
    deb = _source_file(source_root, deb_path, label="deb input")
    if _sha256_file(deb) != deb_sha256:
        raise ControlledBaseError("deb input SHA-256 不匹配")
    if not _DPKG_DEB.is_file():
        raise ControlledBaseError("缺少固定 /usr/bin/dpkg-deb 校验器")
    try:
        completed = subprocess.run(  # noqa: S603 — argv[0] 是固定绝对校验器
            [
                str(_DPKG_DEB),
                "--field",
                str(deb),
                "Package",
                "Version",
                "Architecture",
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise ControlledBaseError("dpkg-deb 无法读取锁定 deb metadata") from exc
    fields: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        if ":" not in line:
            raise ControlledBaseError("dpkg-deb metadata 格式无效")
        key, value = line.split(":", 1)
        fields[key] = value.strip()
    expected = {
        "Package": package.name,
        "Version": package.version,
        "Architecture": package.architecture,
    }
    if fields != expected:
        raise ControlledBaseError("deb metadata 与 package lock 不一致")


def _verify_locked_sources(
    source_root: Path,
    package_lock: ControlledBasePackageLock,
) -> None:
    for item in package_lock.repository_indices:
        path = _source_file(source_root, item.path, label="repository index")
        if _sha256_file(path) != item.sha256:
            raise ControlledBaseError("repository index SHA-256 不匹配")
    for package in package_lock.packages:
        _verify_deb_input(source_root, package)


def _verify_packages_before_cleanup(
    entries: Mapping[PurePosixPath, _TreeEntry],
    package_lock: ControlledBasePackageLock,
) -> dict[tuple[str, str], set[PurePosixPath]]:
    installed = _parse_dpkg_status(entries)
    locked = {
        (package.name, package.architecture): package.version
        for package in package_lock.packages
    }
    if installed != locked:
        raise ControlledBaseError("package lock 未精确覆盖全部 installed dpkg package")
    package_paths: dict[tuple[str, str], set[PurePosixPath]] = {}
    for package in package_lock.packages:
        key = (package.name, package.architecture)
        package_paths[key] = _parse_package_list(entries, package)
        _verify_package_md5sums(entries, package)
        _resolve_regular(entries, PurePosixPath(package.notice_path))
    return package_paths


def _must_cleanup_path(path: PurePosixPath, entry: _TreeEntry) -> bool:
    return (
        path.as_posix() in _EXACT_CLEANUP_PATHS
        or any(
            path == subtree or _is_descendant(path, subtree)
            for subtree in _CLEANUP_SUBTREES
        )
        or "__pycache__" in path.parts
        or path.suffix.lower() in {".pyc", ".pyo"}
        or is_forbidden_rootfs_path(
            path,
            is_directory=entry.kind == "directory",
        )
    )


def _prune_empty_ancestors(
    entries: dict[PurePosixPath, _TreeEntry],
    removed_paths: set[str],
) -> None:
    ancestor_candidates = {
        parent
        for raw_path in removed_paths
        for parent in PurePosixPath(raw_path).parents
        if parent != PurePosixPath(".")
    }
    child_counts: dict[PurePosixPath, int] = {}
    for path in entries:
        if path.parent != PurePosixPath("."):
            child_counts[path.parent] = child_counts.get(path.parent, 0) + 1
    for path in sorted(
        ancestor_candidates,
        key=lambda candidate: (-len(candidate.parts), candidate.as_posix()),
    ):
        entry = entries.get(path)
        if entry is None or entry.kind != "directory" or child_counts.get(path, 0) != 0:
            continue
        del entries[path]
        removed_paths.add(path.as_posix())
        if path.parent != PurePosixPath("."):
            child_counts[path.parent] = child_counts.get(path.parent, 0) - 1


def _read_account_table(  # noqa: C901 — 直接文件与规范文本必须一次闭合
    entries: Mapping[PurePosixPath, _TreeEntry],
    path: str,
    *,
    field_count: int,
    required: bool,
) -> _AccountTable | None:
    account_path = PurePosixPath(path)
    entry = entries.get(account_path)
    if entry is None:
        if required:
            raise ControlledBaseError(f"/{path} 缺失")
        return None
    if entry.kind != "file" or entry.payload is None:
        raise ControlledBaseError(f"/{path} 必须是直接 regular file")
    if sum(item.payload == entry.payload for item in entries.values()) != 1:
        raise ControlledBaseError(f"/{path} 不得与其他路径共享 hardlink payload")
    payload = _entry_bytes(entry)
    if len(payload) > _ACCOUNT_FILE_LIMIT:
        raise ControlledBaseError(f"/{path} 超过账户文件上限")
    if not payload:
        if required:
            raise ControlledBaseError(f"/{path} 不能为空")
        return _AccountTable(path=account_path, entry=entry, rows=())
    if not payload.endswith(b"\n") or b"\r" in payload or b"\0" in payload:
        raise ControlledBaseError(f"/{path} 必须是规范 LF 文本")
    try:
        lines = payload[:-1].decode("utf-8").split("\n")
    except UnicodeError as exc:
        raise ControlledBaseError(f"/{path} 不是 UTF-8") from exc
    rows: list[_AccountLine] = []
    for line in lines:
        if not line or any(
            ord(character) < 32 or ord(character) == 127 for character in line
        ):
            raise ControlledBaseError(f"/{path} 含空行或控制字符")
        fields = tuple(line.split(":"))
        if len(fields) != field_count:
            raise ControlledBaseError(f"/{path} 字段数无效")
        if not _ACCOUNT_NAME_PATTERN.fullmatch(fields[0]):
            raise ControlledBaseError(f"/{path} 身份名无效")
        rows.append(_AccountLine(raw=line.encode("utf-8"), fields=fields))
    return _AccountTable(path=account_path, entry=entry, rows=tuple(rows))


def _account_rows_by_name(table: _AccountTable) -> dict[str, _AccountLine]:
    result: dict[str, _AccountLine] = {}
    for row in table.rows:
        name = row.fields[0]
        if name in result:
            raise ControlledBaseError(f"/{table.path.as_posix()} 身份名重复")
        result[name] = row
    return result


def _account_id(value: str, *, path: PurePosixPath, label: str) -> int:
    if (
        not value.isascii()
        or not value.isdigit()
        or str(int(value)) != value
        or int(value) > _MAX_ACCOUNT_ID
    ):
        raise ControlledBaseError(f"/{path.as_posix()} {label} 无效")
    return int(value)


def _account_members(
    value: str,
    *,
    path: PurePosixPath,
    label: str,
) -> tuple[str, ...]:
    if not value:
        return ()
    members = tuple(value.split(","))
    if len(members) != len(set(members)) or any(
        not _ACCOUNT_NAME_PATTERN.fullmatch(member) for member in members
    ):
        raise ControlledBaseError(f"/{path.as_posix()} {label} 成员无效或重复")
    return members


def _subordinate_ranges(
    table: _AccountTable | None,
) -> dict[str, tuple[tuple[int, int], ...]]:
    if table is None:
        return {}
    ranges: dict[str, list[tuple[int, int]]] = {}
    seen: set[tuple[str, int, int]] = set()
    global_ranges: list[tuple[int, int]] = []
    for row in table.rows:
        start = _account_id(row.fields[1], path=table.path, label="range start")
        count = _account_id(row.fields[2], path=table.path, label="range count")
        if count == 0 or start + count > _MAX_ACCOUNT_ID + 1:
            raise ControlledBaseError(
                f"/{table.path.as_posix()} subordinate range 越界",
            )
        identity = (row.fields[0], start, count)
        if identity in seen:
            raise ControlledBaseError(
                f"/{table.path.as_posix()} subordinate range 重复",
            )
        seen.add(identity)
        ranges.setdefault(row.fields[0], []).append((start, count))
        global_ranges.append((start, start + count))
    for (_start, end), (next_start, _next_end) in zip(
        sorted(global_ranges),
        sorted(global_ranges)[1:],
        strict=False,
    ):
        if next_start < end:
            raise ControlledBaseError(
                f"/{table.path.as_posix()} subordinate range 重叠",
            )
    return {
        name: tuple(sorted(identity_ranges)) for name, identity_ranges in ranges.items()
    }


def _load_account_state(
    entries: Mapping[PurePosixPath, _TreeEntry],
) -> _AccountState:
    passwd = _read_account_table(
        entries,
        "etc/passwd",
        field_count=7,
        required=True,
    )
    group = _read_account_table(
        entries,
        "etc/group",
        field_count=4,
        required=True,
    )
    shadow = _read_account_table(
        entries,
        "etc/shadow",
        field_count=9,
        required=True,
    )
    if passwd is None or group is None or shadow is None:
        raise ControlledBaseError("必需账户文件缺失")
    return _AccountState(
        passwd=passwd,
        group=group,
        shadow=shadow,
        gshadow=_read_account_table(
            entries,
            "etc/gshadow",
            field_count=4,
            required=False,
        ),
        subuid=_read_account_table(
            entries,
            "etc/subuid",
            field_count=3,
            required=False,
        ),
        subgid=_read_account_table(
            entries,
            "etc/subgid",
            field_count=3,
            required=False,
        ),
    )


def _validate_account_state(  # noqa: C901 — 六类账户文件需集中交叉验证
    state: _AccountState,
    *,
    reserved_required: bool,
) -> None:
    passwd = _account_rows_by_name(state.passwd)
    group = _account_rows_by_name(state.group)
    shadow = _account_rows_by_name(state.shadow)
    passwd_ids = {
        name: (
            _account_id(row.fields[2], path=state.passwd.path, label="UID"),
            _account_id(row.fields[3], path=state.passwd.path, label="GID"),
        )
        for name, row in passwd.items()
    }
    group_ids = {
        name: _account_id(row.fields[2], path=state.group.path, label="GID")
        for name, row in group.items()
    }
    if set(shadow) != set(passwd):
        raise ControlledBaseError("passwd 与 shadow 身份集合不一致")
    passwd_names = set(passwd)
    group_members = {
        name: _account_members(
            row.fields[3],
            path=state.group.path,
            label=name,
        )
        for name, row in group.items()
    }
    if any(
        member not in passwd_names
        for members in group_members.values()
        for member in members
    ):
        raise ControlledBaseError("group 含 passwd 未声明成员")

    gshadow: dict[str, _AccountLine] | None = None
    if state.gshadow is not None:
        gshadow = _account_rows_by_name(state.gshadow)
        if set(gshadow) != set(group):
            raise ControlledBaseError("group 与 gshadow 身份集合不一致")
        for name, row in gshadow.items():
            admins = _account_members(
                row.fields[2],
                path=state.gshadow.path,
                label=f"{name} admin",
            )
            members = _account_members(
                row.fields[3],
                path=state.gshadow.path,
                label=f"{name} member",
            )
            if any(account not in passwd_names for account in (*admins, *members)):
                raise ControlledBaseError("gshadow 含 passwd 未声明成员")
            if set(members) != set(group_members[name]):
                raise ControlledBaseError("group 与 gshadow 成员不一致")

    subuid = _subordinate_ranges(state.subuid)
    subgid = _subordinate_ranges(state.subgid)
    if any(name not in passwd_names for name in (*subuid, *subgid)):
        raise ControlledBaseError("subuid/subgid 含 passwd 未声明身份")
    reserved_subuid = subuid.get(_RESERVED_ACCOUNT_NAME, ())
    reserved_subgid = subgid.get(_RESERVED_ACCOUNT_NAME, ())
    if reserved_subuid != reserved_subgid:
        raise ControlledBaseError("ubuntu subuid/subgid range 不一致")

    reserved_passwd = passwd.get(_RESERVED_ACCOUNT_NAME)
    reserved_group = group.get(_RESERVED_ACCOUNT_NAME)
    reserved_shadow = shadow.get(_RESERVED_ACCOUNT_NAME)
    reserved_gshadow = (
        gshadow.get(_RESERVED_ACCOUNT_NAME) if gshadow is not None else None
    )
    if reserved_required:
        if (
            reserved_passwd is None
            or reserved_group is None
            or reserved_shadow is None
            or (gshadow is not None and reserved_gshadow is None)
            or passwd_ids[_RESERVED_ACCOUNT_NAME]
            != (_RESERVED_ACCOUNT_ID, _RESERVED_ACCOUNT_ID)
            or group_ids[_RESERVED_ACCOUNT_NAME] != _RESERVED_ACCOUNT_ID
        ):
            raise ControlledBaseError("预置 ubuntu UID/GID 1000 身份不完整")
    elif (
        reserved_passwd is not None
        or reserved_group is not None
        or reserved_shadow is not None
        or reserved_gshadow is not None
        or reserved_subuid
        or reserved_subgid
    ):
        raise ControlledBaseError("ubuntu 预置身份清理后仍有残留")

    for name, (uid, gid) in passwd_ids.items():
        if name != _RESERVED_ACCOUNT_NAME and (
            uid == _RESERVED_ACCOUNT_ID or gid == _RESERVED_ACCOUNT_ID
        ):
            raise ControlledBaseError("非 ubuntu 身份占用保留 UID/GID 1000")
    if any(
        name != _RESERVED_ACCOUNT_NAME and gid == _RESERVED_ACCOUNT_ID
        for name, gid in group_ids.items()
    ):
        raise ControlledBaseError("非 ubuntu 组占用保留 GID 1000")


def _render_account_table(
    table: _AccountTable,
    *,
    member_fields: tuple[int, ...] = (),
) -> bytes:
    lines: list[bytes] = []
    for row in table.rows:
        if row.fields[0] == _RESERVED_ACCOUNT_NAME:
            continue
        fields = list(row.fields)
        for index in member_fields:
            members = _account_members(
                fields[index],
                path=table.path,
                label=row.fields[0],
            )
            filtered = tuple(
                member for member in members if member != _RESERVED_ACCOUNT_NAME
            )
            fields[index] = ",".join(filtered)
        encoded = ":".join(fields).encode("utf-8")
        lines.append(row.raw if tuple(fields) == row.fields else encoded)
    return b"\n".join(lines) + (b"\n" if lines else b"")


def _replace_account_payload(table: _AccountTable, payload: bytes) -> None:
    original = table.entry.payload
    if original is None:
        raise ControlledBaseError("账户文件缺少 payload")
    if _entry_bytes(table.entry) == payload:
        return
    temporary = original.with_name(f"{original.name}.account-cleanup")
    try:
        with temporary.open("xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, original)
    except OSError as exc:
        with suppress(FileNotFoundError):
            temporary.unlink()
        raise ControlledBaseError("无法原子改写预置 ubuntu 账户") from exc


def _cleanup_reserved_account(
    entries: Mapping[PurePosixPath, _TreeEntry],
) -> None:
    state = _load_account_state(entries)
    _validate_account_state(state, reserved_required=True)
    _replace_account_payload(state.passwd, _render_account_table(state.passwd))
    _replace_account_payload(
        state.group,
        _render_account_table(state.group, member_fields=(3,)),
    )
    _replace_account_payload(state.shadow, _render_account_table(state.shadow))
    if state.gshadow is not None:
        _replace_account_payload(
            state.gshadow,
            _render_account_table(state.gshadow, member_fields=(2, 3)),
        )
    if state.subuid is not None:
        _replace_account_payload(state.subuid, _render_account_table(state.subuid))
    if state.subgid is not None:
        _replace_account_payload(state.subgid, _render_account_table(state.subgid))
    _validate_account_state(_load_account_state(entries), reserved_required=False)


def _cleanup_tree(
    entries: dict[PurePosixPath, _TreeEntry],
) -> tuple[str, ...]:
    removed_paths: set[str] = set(_MANDATORY_REMOVED_PATHS)
    for path in tuple(entries):
        entry = entries.get(path)
        if entry is None or not _must_cleanup_path(path, entry):
            continue
        for removed in _remove_tree(entries, path):
            removed_paths.add(removed.as_posix())

    _prune_empty_ancestors(entries, removed_paths)
    forbidden = [
        path.as_posix()
        for path, entry in entries.items()
        if is_forbidden_rootfs_path(
            path,
            is_directory=entry.kind == "directory",
        )
    ]
    if forbidden:
        raise ControlledBaseError("清理后 base 仍命中 rootfs 禁止路径契约")
    return tuple(sorted(removed_paths))


def _verify_capabilities(
    entries: Mapping[PurePosixPath, _TreeEntry],
    package_lock: ControlledBasePackageLock,
) -> None:
    for capability in package_lock.capabilities:
        for evidence in capability.evidence:
            _resolve_regular(entries, PurePosixPath(evidence))


def _info_file_owner(
    path: PurePosixPath,
    packages: Sequence[LockedPackage],
) -> set[str]:
    if path.parent != PurePosixPath("var/lib/dpkg/info"):
        return set()
    owners_by_name_length: dict[int, set[str]] = {}
    name = path.name
    for package in packages:
        prefixes = (
            f"{package.name}.",
            f"{package.name}:{package.architecture}.",
        )
        if name.startswith(prefixes):
            owners_by_name_length.setdefault(len(package.name), set()).add(
                f"dpkg:{package.name}:{package.architecture}",
            )
    if not owners_by_name_length:
        return set()
    # Debian package 名允许点号；`python3.12-dev.list` 同时字面以
    # `python3.` 开头。最长精确 package 名才是 dpkg info owner。
    return owners_by_name_length[max(owners_by_name_length)]


def _assign_owners(  # noqa: C901 — 唯一 owner 与显式消歧集中复核
    entries: Mapping[PurePosixPath, _TreeEntry],
    package_lock: ControlledBasePackageLock,
    package_paths: Mapping[tuple[str, str], set[PurePosixPath]],
) -> dict[PurePosixPath, str]:
    candidates: dict[PurePosixPath, set[str]] = {}
    for package in package_lock.packages:
        owner = f"dpkg:{package.name}:{package.architecture}"
        for path in package_paths[(package.name, package.architecture)]:
            if path in entries and entries[path].kind != "directory":
                candidates.setdefault(path, set()).add(owner)
    shared = {
        PurePosixPath(item.path): item.owner for item in package_lock.shared_files
    }
    generated = {
        PurePosixPath(item.path): item for item in package_lock.generated_files
    }
    owners: dict[PurePosixPath, str] = {}
    for path, entry in entries.items():
        if entry.kind == "directory":
            continue
        path_candidates = candidates.get(path, set()) | _info_file_owner(
            path,
            package_lock.packages,
        )
        explicit = shared.get(path)
        if len(path_candidates) > 1:
            if explicit is None or explicit not in path_candidates:
                raise ControlledBaseError(
                    "dpkg 普通文件 owner 不唯一且未显式消歧: "
                    f"{path.as_posix()} ({','.join(sorted(path_candidates))})",
                )
            owners[path] = explicit
        elif explicit is not None:
            if path_candidates != {explicit}:
                raise ControlledBaseError("shared file 规则未对应真实共享 owner")
            owners[path] = explicit
        elif path in generated:
            if path_candidates:
                raise ControlledBaseError("generated file 不得覆盖 dpkg owner")
            owners[path] = f"generated-base:{generated[path].rule}"
        elif path_candidates:
            owners[path] = next(iter(path_candidates))
        else:
            owners[path] = "oci-base"
    if set(generated) - set(owners):
        raise ControlledBaseError("generated file 规则未命中最终 base")
    if set(shared) - set(owners):
        raise ControlledBaseError("shared file 规则未命中最终 base")
    return owners


def _sha256_open_handle(handle: IO[bytes]) -> str:
    """从当前已打开文件描述符复核全部字节并复位。"""
    digest = hashlib.sha256()
    try:
        handle.seek(0)
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
        handle.seek(0)
    except OSError as exc:
        raise ControlledBaseError("无法复核待改写 ELF 字节") from exc
    return digest.hexdigest()


def _remove_locked_libllvm_stale_runpath(  # noqa: C901 — 固定身份逐项 fail-closed
    entries: Mapping[PurePosixPath, _TreeEntry],
    owners: Mapping[PurePosixPath, str],
    packages: Sequence[LockedPackage],
) -> None:
    """仅删除固定 Ubuntu libLLVM payload 的陈旧 ``DT_RUNPATH``。"""
    candidates = [
        package for package in packages if package.name == _LIBLLVM_PACKAGE_NAME
    ]
    target = entries.get(_LIBLLVM_PATH)
    if not candidates and target is None:
        return
    if len(candidates) != 1:
        raise ControlledBaseError("libllvm20 固定 package 身份不唯一")
    package = candidates[0]
    if (
        package.architecture != _LIBLLVM_PACKAGE_ARCHITECTURE
        or package.version != _LIBLLVM_PACKAGE_VERSION
        or package.source_kind != "deb"
        or package.deb_sha256 != _LIBLLVM_DEB_SHA256
        or package.deb_path is None
    ):
        raise ControlledBaseError("libllvm20 固定 package/deb 身份漂移")
    if target is None:
        raise ControlledBaseError("libllvm20 固定 ELF 路径缺失")
    if target.kind != "file" or target.payload is None:
        raise ControlledBaseError("libllvm20 固定 ELF 不是直接 regular file")
    if owners.get(_LIBLLVM_PATH) != _LIBLLVM_OWNER:
        raise ControlledBaseError("libllvm20 固定 ELF owner 漂移")
    if _sha256_file(target.payload) != _LIBLLVM_ORIGINAL_SHA256:
        raise ControlledBaseError("libllvm20 固定 ELF 原始 SHA-256 漂移")

    try:
        original_stat = target.payload.stat(follow_symlinks=False)
        with target.payload.open("rb") as handle:
            edit = _staging._plan_elf_search_path_edit(
                handle,
                file_size=original_stat.st_size,
                object_relative=_LIBLLVM_PATH,
                environment_root=target.payload.parent,
            )
    except (OSError, _staging.StagingError) as exc:
        raise ControlledBaseError("libllvm20 固定 ELF dynamic table 无法解析") from exc
    if edit is None:
        raise ControlledBaseError("libllvm20 固定路径不是 ELF")
    first_null = next(
        index for index, (tag, _value) in enumerate(edit.entries) if tag == 0
    )
    active = edit.entries[:first_null]
    rpath_indexes = tuple(
        index for index, (tag, _value) in enumerate(active) if tag == 15
    )
    runpath_indexes = tuple(
        index for index, (tag, _value) in enumerate(active) if tag == 29
    )
    if rpath_indexes or len(runpath_indexes) != 1:
        raise ControlledBaseError("libllvm20 固定 ELF RPATH/RUNPATH 身份漂移")
    runpath_index = runpath_indexes[0]
    if (
        edit.removed_entry_indexes != frozenset({runpath_index})
        or len(edit.replacements) != 1
        or edit.replacements[0][1:] != (_LIBLLVM_STALE_RUNPATH, b"")
    ):
        raise ControlledBaseError("libllvm20 固定 ELF search item 漂移")

    try:
        descriptor = os.open(target.payload, os.O_RDWR | os.O_NOFOLLOW)
    except OSError as exc:
        raise ControlledBaseError("无法安全打开 libllvm20 固定 ELF") from exc
    try:
        with os.fdopen(descriptor, "r+b") as handle:
            current_stat = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(current_stat.st_mode)
                or current_stat.st_size != original_stat.st_size
                or _sha256_open_handle(handle) != _LIBLLVM_ORIGINAL_SHA256
            ):
                raise ControlledBaseError("libllvm20 固定 ELF 在改写前发生变化")
            try:
                current_edit = _staging._plan_elf_search_path_edit(
                    handle,
                    file_size=current_stat.st_size,
                    object_relative=_LIBLLVM_PATH,
                    environment_root=target.payload.parent,
                )
                if current_edit != edit:
                    raise ControlledBaseError("libllvm20 固定 ELF 编辑计划发生变化")
                _staging._apply_elf_search_path_edit(handle, edit)
            except _staging.StagingError as exc:
                raise ControlledBaseError(
                    "无法原位清除 libllvm20 固定 RUNPATH",
                ) from exc
    except OSError as exc:
        raise ControlledBaseError("无法原位改写 libllvm20 固定 ELF") from exc

    try:
        final_stat = target.payload.stat(follow_symlinks=False)
        with target.payload.open("rb") as handle:
            final_edit = _staging._plan_elf_search_path_edit(
                handle,
                file_size=final_stat.st_size,
                object_relative=_LIBLLVM_PATH,
                environment_root=None,
            )
            replacement_offset = edit.replacements[0][0]
            handle.seek(replacement_offset)
            cleared = handle.read(len(_LIBLLVM_STALE_RUNPATH) + 1)
    except (OSError, _staging.StagingError) as exc:
        raise ControlledBaseError("无法复核 libllvm20 固定 ELF 改写结果") from exc
    if final_edit is None:
        raise ControlledBaseError("libllvm20 固定 ELF 改写后身份丢失")
    final_null = next(
        index for index, (tag, _value) in enumerate(final_edit.entries) if tag == 0
    )
    if (
        final_stat.st_size != original_stat.st_size
        or any(tag in {15, 29} for tag, _value in final_edit.entries[:final_null])
        or final_edit.changed
        or cleared != b"\0" * (len(_LIBLLVM_STALE_RUNPATH) + 1)
        or _sha256_file(target.payload) == _LIBLLVM_ORIGINAL_SHA256
    ):
        raise ControlledBaseError("libllvm20 固定 ELF RUNPATH 清除不完整")


def _package_audits(
    entries: Mapping[PurePosixPath, _TreeEntry],
    owners: Mapping[PurePosixPath, str],
    package_lock: ControlledBasePackageLock,
) -> tuple[_PackageAudit, ...]:
    result: list[_PackageAudit] = []
    for package in package_lock.packages:
        owner = f"dpkg:{package.name}:{package.architecture}"
        rows: list[tuple[bytes, bytes]] = []
        for path, actual_owner in owners.items():
            if actual_owner != owner:
                continue
            entry = entries[path]
            path_bytes = path.as_posix().encode("utf-8")
            digest = _entry_sha256(entry)
            row = (
                path_bytes
                + b"\0"
                + entry.kind.encode("ascii")
                + b"\0"
                + digest.encode("ascii")
                + b"\n"
            )
            rows.append((path_bytes, row))
        if not rows:
            raise ControlledBaseError("installed package 没有最终 owner 文件")
        tree_digest = hashlib.sha256()
        for _path, row in sorted(rows):
            tree_digest.update(row)
        notice_entry = _resolve_regular(entries, PurePosixPath(package.notice_path))
        notice_payload = _entry_bytes(notice_entry)
        if not 0 < len(notice_payload) <= _MAX_NOTICE_BYTES:
            raise ControlledBaseError("package notice 大小无效")
        result.append(
            _PackageAudit(
                package=package,
                owner=owner,
                installed_tree_sha256=tree_digest.hexdigest(),
                notice_payload=notice_payload,
                notice_sha256=_sha256_bytes(notice_payload),
            ),
        )
    return tuple(result)


def _canonical_mode(path: PurePosixPath, entry: _TreeEntry) -> int:
    if entry.kind == "symlink":
        return 0o777
    if entry.kind == "directory":
        if path == PurePosixPath("root"):
            return 0o700
        if path in {PurePosixPath("tmp"), PurePosixPath("var/tmp")}:
            return 0o1777
        return 0o755
    if path in {PurePosixPath("etc/shadow"), PurePosixPath("etc/gshadow")}:
        return 0o600
    return 0o755 if entry.mode & 0o111 else 0o644


def _normalise_entries(entries: Mapping[PurePosixPath, _TreeEntry]) -> None:
    for path, entry in entries.items():
        for parent in path.parents:
            if parent == PurePosixPath("."):
                continue
            ancestor = entries.get(parent)
            if ancestor is None or ancestor.kind != "directory":
                raise ControlledBaseError("最终 base member 缺少 directory 祖先")
        entry.mode = _canonical_mode(path, entry)
        if entry.kind == "file" and entry.payload is None:
            raise ControlledBaseError("最终 regular member 缺少 payload")
        if entry.kind != "file" and entry.payload is not None:
            raise ControlledBaseError("最终非 regular member 携带 payload")
        if entry.kind == "symlink":
            _normalise_symlink(path, entry.linkname)


def _tar_info(
    path: PurePosixPath,
    entry: _TreeEntry,
    *,
    epoch: int,
) -> tarfile.TarInfo:
    info = tarfile.TarInfo(path.as_posix())
    info.mode = entry.mode
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = epoch
    info.pax_headers = {}
    if entry.kind == "directory":
        info.type = tarfile.DIRTYPE
        info.size = 0
    elif entry.kind == "file":
        if entry.payload is None:
            raise ControlledBaseError("regular member 缺少 payload")
        info.type = tarfile.REGTYPE
        info.size = entry.payload.stat(follow_symlinks=False).st_size
    else:
        info.type = tarfile.SYMTYPE
        info.size = 0
        info.linkname = entry.linkname
    return info


def _write_base_tar(
    path: Path,
    entries: Mapping[PurePosixPath, _TreeEntry],
    *,
    epoch: int,
) -> None:
    try:
        with path.open("xb") as raw:
            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=raw,
                compresslevel=9,
                mtime=epoch,
            ) as compressed:
                with tarfile.open(
                    fileobj=cast(IO[bytes], compressed),
                    mode="w|",
                    format=tarfile.PAX_FORMAT,
                ) as archive:
                    for member_path in sorted(
                        entries,
                        key=lambda item: item.as_posix(),
                    ):
                        entry = entries[member_path]
                        info = _tar_info(member_path, entry, epoch=epoch)
                        if entry.kind == "file":
                            assert entry.payload is not None
                            with entry.payload.open("rb") as payload:
                                archive.addfile(info, payload)
                        else:
                            archive.addfile(info)
    except (OSError, tarfile.TarError) as exc:
        raise ControlledBaseError("无法写入规范 base rootfs tar") from exc


def _provenance_metadata(
    owner: str,
    *,
    package_by_owner: Mapping[str, LockedPackage],
    generated: Mapping[PurePosixPath, LockedGeneratedFile],
    path: PurePosixPath,
    identity: _OciIdentity,
) -> tuple[str, str, str]:
    package = package_by_owner.get(owner)
    if package is not None:
        return f"ubuntu:{package.name}", package.version, package.license
    if owner.startswith("generated-base:"):
        rule = generated.get(path)
        if rule is None or owner != f"generated-base:{rule.rule}":
            raise ControlledBaseError("generated owner 缺少精确 metadata")
        return rule.source, rule.version, rule.license
    if owner != "oci-base":
        raise ControlledBaseError("最终 base owner 格式无效")
    return (
        f"ubuntu-oci:{identity.manifest_digest}",
        identity.os_version,
        "LicenseRef-Ubuntu-Base-Image",
    )


def _write_notices(
    output_root: Path,
    audits: Sequence[_PackageAudit],
    *,
    epoch: int,
) -> None:
    notice_root = output_root / BASE_NOTICES_DIRECTORY
    notice_root.mkdir(mode=0o755)
    for audit in audits:
        target = notice_root / audit.package.notice_target
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        target.write_bytes(audit.notice_payload)
    _normalise_output_tree(notice_root, epoch)


def _provenance_fragment(
    entries: Mapping[PurePosixPath, _TreeEntry],
    owners: Mapping[PurePosixPath, str],
    audits: Sequence[_PackageAudit],
    package_lock: ControlledBasePackageLock,
    identity: _OciIdentity,
    *,
    base_rootfs_sha256: str,
    package_lock_sha256: str,
    removed_paths: Sequence[str],
) -> dict[str, object]:
    package_by_owner = {audit.owner: audit.package for audit in audits}
    generated = {
        PurePosixPath(item.path): item for item in package_lock.generated_files
    }
    files: list[dict[str, object]] = []
    for path in sorted(owners, key=lambda item: item.as_posix()):
        entry = entries[path]
        owner = owners[path]
        source, version, license_name = _provenance_metadata(
            owner,
            package_by_owner=package_by_owner,
            generated=generated,
            path=path,
            identity=identity,
        )
        files.append(
            {
                "kind": entry.kind,
                "license": license_name,
                "owner": owner,
                "path": path.as_posix(),
                "scope": "base-rootfs",
                "sha256": _entry_sha256(entry),
                "source": source,
                "version": version,
            },
        )
    packages = [
        {
            "architecture": audit.package.architecture,
            "deb_sha256": audit.package.deb_sha256,
            "installed_tree_sha256": audit.installed_tree_sha256,
            "name": audit.package.name,
            "notice_target": audit.package.notice_target,
            "source_kind": audit.package.source_kind,
            "version": audit.package.version,
        }
        for audit in audits
    ]
    components: list[dict[str, object]] = [
        {
            "bom_ref": f"pkg:oci/ubuntu@{identity.manifest_digest}",
            "licenses": ["LicenseRef-Ubuntu-Base-Image"],
            "name": "ubuntu-base",
            "sha256": identity.manifest_digest.removeprefix("sha256:"),
            "source": "docker.io/library/ubuntu",
            "type": "operating-system",
            "version": identity.os_version,
        },
    ]
    for audit in audits:
        component_hash = (
            audit.package.deb_sha256
            if audit.package.deb_sha256 is not None
            else audit.installed_tree_sha256
        )
        components.append(
            {
                "bom_ref": (
                    f"pkg:deb/ubuntu/{audit.package.name}@{audit.package.version}"
                    f"?arch={audit.package.architecture}"
                ),
                "licenses": [audit.package.license],
                "name": audit.package.name,
                "sha256": component_hash,
                "source": "ubuntu",
                "type": "library",
                "version": audit.package.version,
            },
        )
    components.sort(key=lambda item: str(item["bom_ref"]))
    notices = [
        {
            "license": audit.package.license,
            "path": f"{BASE_NOTICES_DIRECTORY}/{audit.package.notice_target}",
            "sha256": audit.notice_sha256,
            "source": f"ubuntu:{audit.package.name}",
            "target": audit.package.notice_target,
            "version": audit.package.version,
        }
        for audit in audits
    ]
    notices.sort(key=lambda item: str(item["target"]))
    return {
        "base_build": {
            "base_rootfs_sha256": base_rootfs_sha256,
            "capabilities": list(_CAPABILITIES),
            "cleanup_policy": BASE_CLEANUP_POLICY,
            "oci_config_digest": identity.config_digest,
            "oci_layer_diff_ids": list(identity.layer_diff_ids),
            "oci_layer_digests": list(identity.layer_digests),
            "oci_manifest_digest": identity.manifest_digest,
            "package_lock_sha256": package_lock_sha256,
            "packages": packages,
            "recipe_version": BASE_RECIPE_VERSION,
            "removed_paths": list(removed_paths),
        },
        "components": components,
        "files": files,
        "leak_markers": [],
        "notices": notices,
        "schema_version": BASE_PROVENANCE_SCHEMA_VERSION,
    }


def _build_lock_payload(
    fragment: Mapping[str, object],
    package_lock: ControlledBasePackageLock,
) -> dict[str, object]:
    base_build = fragment.get("base_build")
    if not isinstance(base_build, dict):
        raise ControlledBaseError("内部 base_build payload 无效")
    return {
        "base_build": base_build,
        "capability_evidence": [
            {"evidence": list(item.evidence), "name": item.name}
            for item in package_lock.capabilities
        ],
        "repository_indices": [
            item.model_dump(mode="json") for item in package_lock.repository_indices
        ],
        "schema_version": 1,
    }


def _normalise_output_tree(root: Path, epoch: int) -> None:
    for path in sorted(root.rglob("*"), reverse=True):
        path_stat = path.lstat()
        if stat.S_ISDIR(path_stat.st_mode):
            path.chmod(0o755)
        elif stat.S_ISREG(path_stat.st_mode):
            path.chmod(0o644)
        else:
            raise ControlledBaseError("输出 sidecar tree 含非普通路径")
        os.utime(path, (epoch, epoch), follow_symlinks=False)
    root.chmod(0o755)
    os.utime(root, (epoch, epoch), follow_symlinks=False)


def _path_inside_source(
    source_root: Path,
    path: Path,
    *,
    label: str,
) -> tuple[Path, str]:
    candidate = path if path.is_absolute() else source_root / path
    try:
        relative = candidate.relative_to(source_root).as_posix()
    except ValueError as exc:
        raise ControlledBaseError(f"{label}必须位于 source_root") from exc
    return _source_file(source_root, relative, label=label), relative


def _directory_inside_source(
    source_root: Path,
    path: Path,
    *,
    label: str,
) -> tuple[Path, str]:
    candidate = path if path.is_absolute() else source_root / path
    try:
        relative = candidate.relative_to(source_root).as_posix()
        validated = "" if relative == "." else _relative_path(relative, label=label)
        resolved = (source_root / validated).resolve(strict=True)
    except (ValueError, OSError) as exc:
        raise ControlledBaseError(f"{label}必须是 source_root 内目录") from exc
    if not resolved.is_relative_to(source_root) or not resolved.is_dir():
        raise ControlledBaseError(f"{label}必须是 source_root 内目录")
    current = source_root
    for part in PurePosixPath(validated).parts:
        current /= part
        if stat.S_ISLNK(current.lstat().st_mode):
            raise ControlledBaseError(f"{label}不得经过 symlink")
    return resolved, validated


def _validate_lock_spec(  # noqa: C901 — 所有锁生成输入须在物化前闭合
    spec: ControlledBaseLockSpec,
) -> tuple[
    Path,
    Path,
    Path,
    Path,
    str,
    tuple[tuple[Path, str], ...],
    Path,
]:
    if (
        isinstance(spec.source_date_epoch, bool)
        or not isinstance(spec.source_date_epoch, int)
        or not 0 <= spec.source_date_epoch <= 0xFFFFFFFF
    ):
        raise ControlledBaseError("source_date_epoch 超出 gzip 可表示范围")
    source_root = _validated_source_root(spec.source_root)
    archive, _archive_relative = _path_inside_source(
        source_root,
        spec.oci_archive,
        label="custom OCI archive",
    )
    base_archive, _base_relative = _path_inside_source(
        source_root,
        spec.base_oci_archive,
        label="base OCI archive",
    )
    checksums, _checksums_relative = _path_inside_source(
        source_root,
        spec.deb_checksums,
        label="deb checksum manifest",
    )
    _deb_root, deb_root_relative = _directory_inside_source(
        source_root,
        spec.deb_root,
        label="deb root",
    )
    prefix = spec.deb_manifest_prefix
    if (
        not prefix.startswith("/")
        or prefix == "/"
        or prefix.endswith("/")
        or "\\" in prefix
        or "//" in prefix
        or any(part in {"", ".", ".."} for part in PurePosixPath(prefix).parts[1:])
    ):
        raise ControlledBaseError("deb manifest prefix 必须是规范 guest 绝对路径")
    if not spec.repository_indices:
        raise ControlledBaseError("至少需要一个 Release/Packages repository index")
    indices = tuple(
        _path_inside_source(source_root, path, label="repository index")
        for path in spec.repository_indices
    )
    relative_indices = tuple(relative for _path, relative in indices)
    if relative_indices != tuple(sorted(set(relative_indices))):
        raise ControlledBaseError("repository indices 必须按路径排序且唯一")
    target = spec.target
    if not target.is_absolute() or ".." in target.parts:
        raise ControlledBaseError("package lock target 必须是规范绝对路径")
    try:
        target.lstat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ControlledBaseError("无法检查 package lock target") from exc
    else:
        raise ControlledBaseError("package lock target 必须不存在")
    return (
        source_root,
        archive,
        base_archive,
        checksums,
        deb_root_relative,
        indices,
        target,
    )


def _parse_deb_checksums(  # noqa: C901 — checksum与deb身份在单次遍历闭合
    source_root: Path,
    manifest: Path,
    *,
    deb_root_relative: str,
    manifest_prefix: str,
) -> dict[tuple[str, str, str], tuple[str, str]]:
    try:
        text = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ControlledBaseError("deb checksum manifest 无法读取") from exc
    if not 0 < len(text.encode("utf-8")) <= _MAX_PACKAGE_LOCK_BYTES:
        raise ControlledBaseError("deb checksum manifest 大小无效")
    rows: list[tuple[str, str]] = []
    for line in text.splitlines():
        if not line or "  " not in line:
            raise ControlledBaseError("deb checksum manifest 行格式无效")
        digest, manifest_path = line.split("  ", 1)
        if manifest_path.startswith("*"):
            raise ControlledBaseError("deb checksum manifest 不接受 binary marker")
        required_prefix = f"{manifest_prefix}/"
        if not manifest_path.startswith(required_prefix):
            raise ControlledBaseError("deb checksum path 未命中显式 manifest prefix")
        suffix = manifest_path.removeprefix(required_prefix)
        relative = f"{deb_root_relative}/{suffix}" if deb_root_relative else suffix
        try:
            validated_hash = _sha256(digest, label="deb checksum")
            validated_path = _relative_path(relative, label="deb path")
        except ValueError as exc:
            raise ControlledBaseError("deb checksum manifest 字段无效") from exc
        if not validated_path.endswith(".deb"):
            raise ControlledBaseError("deb checksum manifest 只能列出 .deb")
        rows.append((validated_path, validated_hash))
    if not rows or rows != sorted(set(rows)):
        raise ControlledBaseError("deb checksum manifest 必须非空、排序且唯一")
    identities: dict[tuple[str, str, str], tuple[str, str]] = {}
    for relative, expected_hash in rows:
        deb = _source_file(source_root, relative, label="checksum deb")
        if _sha256_file(deb) != expected_hash:
            raise ControlledBaseError("checksum deb SHA-256 不匹配")
        name, version, architecture = _read_deb_identity(deb)
        key = (name, version, architecture)
        if key in identities:
            raise ControlledBaseError("deb bundle 包身份重复")
        identities[key] = (relative, expected_hash)
    return identities


def _read_deb_identity(deb: Path) -> tuple[str, str, str]:
    if not _DPKG_DEB.is_file():
        raise ControlledBaseError("缺少固定 /usr/bin/dpkg-deb 校验器")
    try:
        completed = subprocess.run(  # noqa: S603 — 固定绝对校验器
            [
                str(_DPKG_DEB),
                "--field",
                str(deb),
                "Package",
                "Version",
                "Architecture",
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise ControlledBaseError("dpkg-deb 无法读取 bundle metadata") from exc
    fields: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        if ":" not in line:
            raise ControlledBaseError("dpkg-deb metadata 格式无效")
        key, value = line.split(":", 1)
        if key in fields:
            raise ControlledBaseError("dpkg-deb metadata 字段重复")
        fields[key] = value.strip()
    name = fields.get("Package")
    version = fields.get("Version")
    architecture = fields.get("Architecture")
    if (
        name is None
        or not _PACKAGE_NAME_PATTERN.fullmatch(name)
        or version is None
        or not _SAFE_VERSION_PATTERN.fullmatch(version)
        or architecture not in {"amd64", "arm64", "all"}
        or fields != {"Package": name, "Version": version, "Architecture": architecture}
    ):
        raise ControlledBaseError("dpkg-deb package 身份无效")
    return name, version, architecture


def _stub_package(
    name: str,
    version: str,
    architecture: str,
) -> LockedPackage:
    return LockedPackage.model_validate(
        {
            "architecture": architecture,
            "deb_path": None,
            "deb_sha256": None,
            "license": _TECHNICAL_PACKAGE_LICENSE,
            "name": name,
            "notice_path": f"usr/share/doc/{name}/copyright",
            "notice_target": f"{name}-{architecture}.copyright",
            "source_kind": "oci-layer",
            "version": version,
        },
    )


def _notice_path_for_package(
    entries: Mapping[PurePosixPath, _TreeEntry],
    package: LockedPackage,
    package_paths: set[PurePosixPath],
) -> str:
    conventional = PurePosixPath(f"usr/share/doc/{package.name}/copyright")
    try:
        _resolve_regular(entries, conventional)
    except ControlledBaseError:
        conventional_entry = entries.get(conventional)
        transition_candidates: list[PurePosixPath] = []
        if conventional_entry is not None and conventional_entry.kind == "symlink":
            transition_target = posixpath.normpath(
                posixpath.join(
                    conventional.parent.as_posix(),
                    conventional_entry.linkname,
                ),
            )
            if transition_target not in {
                "",
                ".",
                "..",
            } and not transition_target.startswith("../"):
                target_path = PurePosixPath(transition_target)
                transition_candidates = sorted(
                    path
                    for path in entries
                    if path.name.casefold() == "copyright"
                    and path.parent.parent == target_path.parent.parent
                    and path.parent.name.startswith(target_path.parent.name)
                )
                transition_candidates = [
                    path
                    for path in transition_candidates
                    if _is_resolvable_regular(entries, path)
                ]
        if len(transition_candidates) == 1:
            return transition_candidates[0].as_posix()
        candidates = sorted(
            path
            for path in package_paths
            if path.name.casefold() == "copyright"
            and PurePosixPath("usr/share/doc") in path.parents
        )
        resolvable: list[PurePosixPath] = []
        for candidate in candidates:
            try:
                _resolve_regular(entries, candidate)
            except ControlledBaseError:
                continue
            resolvable.append(candidate)
        if len(resolvable) != 1:
            raise ControlledBaseError(
                f"package {package.name} 缺少唯一 copyright notice",
            ) from None
        return resolvable[0].as_posix()
    return conventional.as_posix()


def _is_resolvable_regular(
    entries: Mapping[PurePosixPath, _TreeEntry],
    path: PurePosixPath,
) -> bool:
    try:
        _resolve_regular(entries, path)
    except ControlledBaseError:
        return False
    return True


def _capability_locks(
    entries: Mapping[PurePosixPath, _TreeEntry],
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for name in _CAPABILITIES:
        evidence = _DEFAULT_CAPABILITY_EVIDENCE[name]
        if name == "fonts":
            fonts = sorted(
                path
                for path, entry in entries.items()
                if entry.kind in {"file", "symlink"}
                and PurePosixPath("usr/share/fonts") in path.parents
                and path.suffix.casefold() in {".otf", ".ttf", ".ttc"}
            )
            if not fonts:
                raise ControlledBaseError("最终 OCI 缺少受控 font capability")
            evidence = (fonts[0].as_posix(),)
        for path in evidence:
            _resolve_regular(entries, PurePosixPath(path))
        result.append({"evidence": list(evidence), "name": name})
    return result


def _generated_package_lock(
    custom_entries: dict[PurePosixPath, _TreeEntry],
    base_entries: Mapping[PurePosixPath, _TreeEntry],
    custom_identity: _OciIdentity,
    debs: Mapping[tuple[str, str, str], tuple[str, str]],
    repository_indices: Sequence[tuple[Path, str]],
    deb_checksums: tuple[Path, str],
    *,
    architecture: str,
) -> tuple[dict[str, object], int, int]:
    final_installed = _parse_dpkg_status(custom_entries)
    base_installed = _parse_dpkg_status(base_entries)
    locked_packages: list[LockedPackage] = []
    package_paths: dict[tuple[str, str], set[PurePosixPath]] = {}
    deb_count = 0
    oci_count = 0
    for (name, package_arch), version in sorted(final_installed.items()):
        if package_arch not in {architecture, "all"}:
            raise ControlledBaseError("最终 OCI 含跨 architecture installed package")
        key = (name, version, package_arch)
        deb_identity = debs.get(key)
        if deb_identity is None and base_installed.get((name, package_arch)) != version:
            raise ControlledBaseError(
                f"增量 package {name}={version} 缺少精确 deb 输入",
            )
        stub = _stub_package(name, version, package_arch)
        paths = _parse_package_list(custom_entries, stub)
        _verify_package_md5sums(custom_entries, stub)
        notice_path = _notice_path_for_package(custom_entries, stub, paths)
        if deb_identity is None:
            source_kind = "oci-layer"
            deb_path = None
            deb_sha256 = None
            oci_count += 1
        else:
            source_kind = "deb"
            deb_path, deb_sha256 = deb_identity
            deb_count += 1
        package = LockedPackage.model_validate(
            {
                "architecture": package_arch,
                "deb_path": deb_path,
                "deb_sha256": deb_sha256,
                "license": _TECHNICAL_PACKAGE_LICENSE,
                "name": name,
                "notice_path": notice_path,
                "notice_target": f"{name}-{package_arch}.copyright",
                "source_kind": source_kind,
                "version": version,
            },
        )
        locked_packages.append(package)
        package_paths[(name, package_arch)] = paths
    _cleanup_tree(custom_entries)
    capabilities = _capability_locks(custom_entries)
    candidates: dict[PurePosixPath, list[str]] = {}
    for package in locked_packages:
        owner = f"dpkg:{package.name}:{package.architecture}"
        for path in package_paths[(package.name, package.architecture)]:
            entry = custom_entries.get(path)
            if entry is not None and entry.kind != "directory":
                candidates.setdefault(path, []).append(owner)
    shared_files = [
        {"owner": sorted(set(owners))[0], "path": path.as_posix()}
        for path, owners in sorted(candidates.items())
        if len(set(owners)) > 1
    ]
    checksum_path, checksum_relative = deb_checksums
    index_rows = {
        checksum_relative: _sha256_file(checksum_path),
        **{relative: _sha256_file(path) for path, relative in repository_indices},
    }
    if len(index_rows) != len(repository_indices) + 1:
        raise ControlledBaseError("deb checksum 与 repository index 路径重复")
    payload: dict[str, object] = {
        "architecture": architecture,
        "capabilities": capabilities,
        "generated_files": [],
        "oci_manifest_digest": custom_identity.manifest_digest,
        "packages": [package.model_dump(mode="json") for package in locked_packages],
        "recipe_version": BASE_RECIPE_VERSION,
        "repository_indices": [
            {"path": path, "sha256": digest}
            for path, digest in sorted(index_rows.items())
        ],
        "schema_version": PACKAGE_LOCK_SCHEMA_VERSION,
        "shared_files": shared_files,
    }
    ControlledBasePackageLock.model_validate(payload)
    return payload, deb_count, oci_count


def generate_controlled_base_package_lock(
    spec: ControlledBaseLockSpec,
) -> ControlledBaseLockResult:
    """从最终 OCI、上游 base OCI 和 checksum-bound deb bundle 生成严格锁。"""
    (
        source_root,
        archive,
        base_archive,
        checksums,
        deb_root_relative,
        indices,
        target,
    ) = _validate_lock_spec(spec)
    debs = _parse_deb_checksums(
        source_root,
        checksums,
        deb_root_relative=deb_root_relative,
        manifest_prefix=spec.deb_manifest_prefix,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    with _private_scratch_directory(
        target.parent,
        prefix="docrestore-base-lock-",
        label="package lock",
    ) as scratch:
        custom_scratch = scratch / "custom"
        base_scratch = scratch / "base"
        custom_scratch.mkdir()
        base_scratch.mkdir()
        custom_entries, custom_identity = _materialise_oci(
            archive,
            custom_scratch,
            architecture=spec.architecture,
            expected_manifest_digest=None,
        )
        base_entries, _base_identity = _materialise_oci(
            base_archive,
            base_scratch,
            architecture=spec.architecture,
            expected_manifest_digest=None,
        )
        payload, deb_count, oci_count = _generated_package_lock(
            custom_entries,
            base_entries,
            custom_identity,
            debs,
            indices,
            (checksums, checksums.relative_to(source_root).as_posix()),
            architecture=spec.architecture,
        )
        encoded = _canonical_json(payload)
    packages_value = payload["packages"]
    if not isinstance(packages_value, list):
        raise ControlledBaseError("内部 package lock payload 无效")
    result = ControlledBaseLockResult(
        path=target,
        sha256=_sha256_bytes(encoded),
        package_count=len(packages_value),
        deb_package_count=deb_count,
        oci_package_count=oci_count,
    )
    try:
        write_bytes_noreplace(
            target,
            encoded,
            mtime=spec.source_date_epoch,
        )
    except FileExistsError as exc:
        raise ControlledBaseError(
            "package lock target 在构建期间已存在",
        ) from exc
    except OSError as exc:
        raise ControlledBaseError("无法原子写入 package lock") from exc
    return result


def _finalise_target(temp_target: Path, target: Path) -> None:
    try:
        # Linux rename 可直接原子替换空目录；先 rmdir 会在 replace 失败时
        # 永久删除调用方原有 target，并制造两个系统调用之间的可见空窗。
        os.replace(temp_target, target)
    except OSError as exc:
        raise ControlledBaseError("无法原子发布受控 base 输出") from exc


def build_controlled_base(spec: ControlledBaseSpec) -> ControlledBaseResult:
    """只消费本地锁定输入，原子生成规范 base 与 provenance fragment。"""
    (
        source_root,
        oci_archive,
        target,
        package_lock,
        package_lock_sha256,
    ) = _validated_inputs(spec)
    _verify_locked_sources(source_root, package_lock)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_target = target.parent / f".{target.name}.tmp-{uuid.uuid4().hex}"
    cleanup_temp_target = True
    try:
        try:
            temp_target.mkdir(mode=0o700)
        except FileExistsError as exc:
            # UUID 冲突路径不属于本轮，失败时不得把它当作临时产物删除。
            cleanup_temp_target = False
            raise ControlledBaseError("私有临时输出目录已存在") from exc
        except OSError as exc:
            raise ControlledBaseError("无法创建私有临时输出目录") from exc
        with _private_scratch_directory(
            temp_target,
            prefix="docrestore-base-materializer-",
            label="受控 base 物化",
        ) as scratch:
            entries, identity = _materialise_oci(
                oci_archive,
                scratch,
                architecture=package_lock.architecture,
                expected_manifest_digest=package_lock.oci_manifest_digest,
            )
            package_paths = _verify_packages_before_cleanup(entries, package_lock)
            removed_paths = _cleanup_tree(entries)
            _cleanup_reserved_account(entries)
            _verify_capabilities(entries, package_lock)
            owners = _assign_owners(entries, package_lock, package_paths)
            _remove_locked_libllvm_stale_runpath(
                entries,
                owners,
                package_lock.packages,
            )
            audits = _package_audits(entries, owners, package_lock)
            _normalise_entries(entries)
            base_path = temp_target / BASE_ROOTFS_FILENAME
            _write_base_tar(base_path, entries, epoch=spec.source_date_epoch)
            base_sha256 = _sha256_file(base_path)
            _write_notices(
                temp_target,
                audits,
                epoch=spec.source_date_epoch,
            )
            fragment = _provenance_fragment(
                entries,
                owners,
                audits,
                package_lock,
                identity,
                base_rootfs_sha256=base_sha256,
                package_lock_sha256=package_lock_sha256,
                removed_paths=removed_paths,
            )
            (temp_target / BASE_PROVENANCE_FILENAME).write_bytes(
                _canonical_json(fragment),
            )
            (temp_target / BASE_BUILD_LOCK_FILENAME).write_bytes(
                _canonical_json(_build_lock_payload(fragment, package_lock)),
            )
        _normalise_output_tree(temp_target, spec.source_date_epoch)
        result = ControlledBaseResult(
            target=target,
            base_rootfs_path=target / BASE_ROOTFS_FILENAME,
            base_rootfs_sha256=base_sha256,
            build_lock_path=target / BASE_BUILD_LOCK_FILENAME,
            provenance_path=target / BASE_PROVENANCE_FILENAME,
            member_count=len(entries),
            package_count=len(package_lock.packages),
        )
        _finalise_target(temp_target, target)
        # replace 已消费外层临时目录名；成功路径不再执行任何
        # post-commit rmtree，避免清理中断把已发布产物报成失败。
        cleanup_temp_target = False
    finally:
        # Ctrl-C/SystemExit 同样必须清理由本轮创建的多 GB 临时 base。
        if cleanup_temp_target:
            active_failure = sys.exception()
            try:
                _rmtree_owned_tree(temp_target)
            except BaseException as cleanup_failure:
                _handle_cleanup_failure(
                    cleanup_failure,
                    active_failure,
                    message="无法清理受控 base 临时输出",
                    interrupt_note=(
                        "受控 base 中断后的临时目录清理未完全成功"
                    ),
                )
    return result


__all__ = [
    "BASE_BUILD_LOCK_FILENAME",
    "BASE_NOTICES_DIRECTORY",
    "BASE_PROVENANCE_FILENAME",
    "BASE_ROOTFS_FILENAME",
    "ControlledBaseError",
    "ControlledBaseLockResult",
    "ControlledBaseLockSpec",
    "ControlledBasePackageLock",
    "ControlledBaseResult",
    "ControlledBaseSpec",
    "build_controlled_base",
    "generate_controlled_base_package_lock",
]
