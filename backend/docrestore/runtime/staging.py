# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""构建不依赖源码 checkout 的 Linux runtime staging prefix。

本模块只组装 Linux release tree。它不创建 ``.wsl``、不调用 Windows/WSL
工具，也不替代后续 artifact inventory、SBOM 或 C0 审核。产物权限保留给
后续部署/镜像层冻结；runtime 必须用 manifest/tree digest 证明运行前后 prefix
未改变，builder 本身不默认 chmod 整棵 prefix。
"""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from email.parser import Parser
from pathlib import Path, PurePosixPath
from typing import BinaryIO, cast

from docrestore.runtime.dependencies import (
    DEFAULT_DEPENDENCIES_RELATIVE_PATH,
    GUEST_PYTHON_EXECUTABLE,
    RuntimeDependencies,
    RuntimeDependenciesError,
    RuntimeDistributionBoundary,
    RuntimeFrontendDependencies,
    RuntimeSystemDependencies,
    RuntimeWheelDependency,
    build_python_dependencies,
    normalise_control_pyvenv,
)
from docrestore.runtime.manifest import PADDLE_SERVER_BOOTSTRAP_RELEASE_PATH
from docrestore.runtime.paddle_profile import (
    MODEL_TREE_DIGEST_ALGORITHM,
    PADDLE_ARTIFACT_IDS,
    PADDLE_ARTIFACT_KEYS,
    PADDLE_ARTIFACT_REVISIONS,
    PADDLE_MODELS_RELATIVE_ROOT,
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_RELATIVE_PATH,
    PADDLE_PROFILE_REVISION,
    PADDLE_SERVER_REQUIRED_DISTRIBUTIONS,
    PADDLE_VL_ARTIFACT_ID,
    PADDLE_VL_PIPELINE_VERSION,
    PADDLE_VL_SERVER_MODEL_NAME,
    PaddleModelArtifact,
    PaddleProfileError,
    PaddleWheelArtifact,
    build_paddle_profile_payload,
    compute_model_tree,
    verify_paddle_model_content,
)


MANIFEST_RELATIVE_PATH = PurePosixPath(
    "share/docrestore/runtime-manifest.json",
)
DEPENDENCIES_RELATIVE_PATH = DEFAULT_DEPENDENCIES_RELATIVE_PATH
FRONTEND_RELATIVE_PATH = PurePosixPath("share/docrestore/frontend")
CONFIG_RELATIVE_PATH = PurePosixPath("share/docrestore/config")
CONTROL_RELATIVE_PATH = PurePosixPath("runtime/control")
PADDLE_CLIENT_RELATIVE_PATH = PurePosixPath("runtime/paddle-client")
PADDLE_SERVER_RELATIVE_PATH = PurePosixPath("runtime/paddle-server")
LIBEXEC_RELATIVE_PATH = PurePosixPath("libexec/docrestore")
PADDLE_SERVER_BOOTSTRAP_RELATIVE_PATH = PADDLE_SERVER_BOOTSTRAP_RELEASE_PATH
WRAPPER_RELATIVE_PATH = PurePosixPath("bin/runtime-host")

_PADDLE_SERVER_BOOTSTRAP_PACKAGE_PATH = PurePosixPath(
    "docrestore/runtime/paddle_server_bootstrap.py",
)

_PYTHON_ENVIRONMENT_RELATIVE_PATHS = (
    CONTROL_RELATIVE_PATH,
    PADDLE_CLIENT_RELATIVE_PATH,
    PADDLE_SERVER_RELATIVE_PATH,
)

_FORBIDDEN_TREE_PARTS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "benchmark",
        "benchmarks",
        "examples",
        "node_modules",
        "test",
        "tests",
    },
)
_CONTROL_PRUNABLE_TREE_PARTS = frozenset(
    {
        "benchmark",
        "benchmarks",
        "examples",
        "test",
        "tests",
    },
)
_PADDLE_SERVER_PRESERVED_RUNTIME_SUBTREES = frozenset(
    {PurePosixPath("numpy/_core/tests")},
)
_PADDLE_SERVER_PRESERVED_RUNTIME_FILES = frozenset(
    {PurePosixPath("numpy/_core/tests/_natype.py")},
)
_MODEL_EXCLUDED_DEVELOPMENT_FILES = frozenset({".gitattributes"})
_ELF_HEADER_FORMAT = "<HHIQQQIHHHHHH"
_ELF_PROGRAM_FORMAT = "<IIQQQQQQ"
_ELF_DYNAMIC_FORMAT = "<qQ"
_MAX_ELF_DYNAMIC_BYTES = 64 * 1024 * 1024
_ELF_DYNAMIC_STRING_TAGS = frozenset(
    {
        1,  # DT_NEEDED
        14,  # DT_SONAME
        15,  # DT_RPATH
        29,  # DT_RUNPATH
        0x6FFFFEFA,  # DT_CONFIG
        0x6FFFFEFB,  # DT_DEPAUDIT
        0x6FFFFEFC,  # DT_AUDIT
        0x7FFFFFFD,  # DT_AUXILIARY
        0x7FFFFFFF,  # DT_FILTER
    },
)
_FIXED_VENV_BIN_FILES = frozenset(
    {
        "Activate.ps1",
        "activate",
        "activate.csh",
        "activate.fish",
        "python",
        "python3",
        "python3.12",
    },
)
_DISTRIBUTION_LICENSE_TREE_NAMES = frozenset({"license_files", "licenses"})
_DISTRIBUTION_LICENSE_FILE_PREFIXES = (
    "copying",
    "licence",
    "license",
    "notice",
)
_BYTECODE_SUFFIXES = frozenset({".pyc", ".pyo"})
_CONFIG_SUFFIXES = frozenset({".ini", ".json", ".toml", ".yaml", ".yml"})
_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
_SAFE_WHEEL_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.whl$")
_WHEEL_NAME_NORMALIZE = re.compile(r"[-_.]+")
_OPENCV_DISTRIBUTIONS = frozenset(
    {
        "opencv-contrib-python",
        "opencv-contrib-python-headless",
        "opencv-python",
        "opencv-python-headless",
    },
)
_INLINE_SOURCE_MAP_PATTERN = re.compile(
    rb"sourceMappingURL\s*=\s*data:",
    re.IGNORECASE,
)
_RECORD_HASH_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*=[A-Za-z0-9_-]+$",
)
_RECORD_SIZE_PATTERN = re.compile(r"^(?:0|[1-9][0-9]*)$")
_NVIDIA_CUDA_DIST_INFO_PATTERN = re.compile(
    r"^nvidia_[a-z0-9_]+_cu12-[A-Za-z0-9.+]+\.dist-info$",
)
_NUMPY_DIST_INFO_PATTERN = re.compile(
    r"^numpy-[A-Za-z0-9.+]+\.dist-info$",
)
_FLASH_ATTN_DIST_INFO_PATTERN = re.compile(
    r"^flash_attn-[A-Za-z0-9][A-Za-z0-9._+!]*\.dist-info$",
)
_DOCRESTORE_DIST_INFO_PATTERN = re.compile(
    r"^docrestore-[A-Za-z0-9][A-Za-z0-9._+!]*\.dist-info$",
)
_RAY_DIST_INFO_PATTERN = re.compile(
    r"^ray-[A-Za-z0-9][A-Za-z0-9._+!]*\.dist-info$",
)
_PANDAS_DIST_INFO_PATTERN = re.compile(
    r"^pandas-[A-Za-z0-9][A-Za-z0-9._+!]*\.dist-info$",
)
_LITELLM_DIST_INFO_PATTERN = re.compile(
    r"^litellm-[A-Za-z0-9][A-Za-z0-9._+!]*\.dist-info$",
)
_PYCRYPTODOME_DIST_INFO_PATTERN = re.compile(
    r"^pycryptodome-[A-Za-z0-9][A-Za-z0-9._+!]*\.dist-info$",
)
_PYCRYPTODOME_SELFTEST_RELATIVE_PATH = PurePosixPath("Crypto/SelfTest")
_RELEASE_DEVELOPMENT_TREE_RULES: tuple[
    tuple[PurePosixPath, re.Pattern[str]],
    ...,
] = ((PurePosixPath("ray/dashboard/client/build"), _RAY_DIST_INFO_PATTERN),)
_RELEASE_DEVELOPMENT_FILE_RULES: tuple[
    tuple[PurePosixPath, re.Pattern[str]],
    ...,
] = (
    (PurePosixPath("pandas/pyproject.toml"), _PANDAS_DIST_INFO_PATTERN),
    (PurePosixPath("litellm/proxy/.gitignore"), _LITELLM_DIST_INFO_PATTERN),
    (
        PurePosixPath("litellm/proxy/_experimental/mcp_server/AGENTS.md"),
        _LITELLM_DIST_INFO_PATTERN,
    ),
    (
        PurePosixPath("litellm/proxy/_experimental/mcp_server/CLAUDE.md"),
        _LITELLM_DIST_INFO_PATTERN,
    ),
)


class StagingError(RuntimeError):
    """staging 输入或产物不满足 fail-closed 契约。"""


@dataclass(frozen=True, slots=True)
class StagingSpec:
    """一次 runtime prefix 构建的全部显式输入。"""

    source_root: Path
    target: Path
    wheels: tuple[Path, ...]
    paddle_client_wheels: tuple[Path, ...]
    paddle_server_wheels: tuple[Path, ...]
    paddle_models: tuple[PaddleModelSource, ...]
    paddle_profile_id: str
    paddle_profile_revision: str
    paddle_server_model_name: str
    paddle_server_pipeline_version: str
    paddle_server_backend_config_name: str
    frontend_dist: Path
    frontend_lock: Path
    paddle_worker: Path
    configs: tuple[Path, ...]
    runtime_version: str
    core_version: str
    frontend_version: str
    source_revision: str
    build_id: str
    python_executable: Path = Path(GUEST_PYTHON_EXECUTABLE)


@dataclass(frozen=True, slots=True)
class StagingResult:
    """成功构建后的稳定摘要。"""

    prefix: Path
    manifest_path: Path
    dependencies_path: Path
    file_count: int
    excluded_sourcemaps: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PaddleModelSource:
    """一个显式模型 source directory 的不可变上游身份。"""

    key: str
    id: str
    revision: str
    path: Path


@dataclass(frozen=True, slots=True)
class WheelMetadata:
    """从 wheel 自身读取的精确身份。"""

    source_path: Path
    filename: str
    name: str
    normalized_name: str
    version: str
    sha256: str
    size: int
    requires_dist: tuple[str, ...]
    members: frozenset[str]


@dataclass(frozen=True, slots=True)
class _WheelSourceIdentity:
    """复制 wheel 快照前后的 descriptor 身份。"""

    device: int
    inode: int
    mode: int
    size: int
    mtime_ns: int
    ctime_ns: int


@dataclass(frozen=True, slots=True)
class _ResolvedStagingInputs:
    """复制前已经完成边界与类型校验的输入集合。"""

    target: Path
    wheels: tuple[WheelMetadata, ...]
    paddle_client_wheels: tuple[WheelMetadata, ...]
    paddle_server_wheels: tuple[WheelMetadata, ...]
    paddle_models: tuple[PaddleModelSource, ...]
    frontend: Path
    frontend_lock: Path
    paddle_worker: Path
    configs: tuple[Path, ...]
    python_executable: Path


@dataclass(frozen=True, slots=True)
class FileRecord:
    """manifest 严格 allowlist 中的单个普通文件。"""

    path: str
    sha256: str
    size: int
    mode: int
    role: str

    def as_json(self) -> dict[str, object]:
        """转换为可稳定序列化的 manifest 记录。"""
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size": self.size,
            "mode": f"{self.mode:04o}",
            "role": self.role,
        }


@dataclass(frozen=True, slots=True)
class _InstalledRecordEntry:
    """已安装 distribution RECORD 中一条已完成边界解析的记录。"""

    row: tuple[str, str, str]
    target: Path


@dataclass(frozen=True, slots=True)
class _InstalledDistributionRecord:
    """已安装 distribution 的 RECORD 文档。"""

    path: Path
    entries: tuple[_InstalledRecordEntry, ...]


@dataclass(frozen=True, slots=True)
class _ReleasePruningCandidate:
    """一个路径与 RECORD owner 同时固定的发行裁剪目标。"""

    path: Path
    is_tree: bool
    owner_pattern: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class _ElfSearchPathEdit:
    """一个 ELF dynamic table 的确定性原位缩短计划。"""

    dynamic_offset: int
    dynamic_size: int
    entries: tuple[tuple[int, int], ...]
    replacements: tuple[tuple[int, bytes, bytes], ...]
    removed_entry_indexes: frozenset[int]

    @property
    def changed(self) -> bool:
        """是否需要改写 dynamic string/table。"""
        return bool(self.replacements or self.removed_entry_indexes)


@dataclass(frozen=True, slots=True)
class _ControlPythonIdentity:
    """wheel 安装前后必须保持不变的 control Python 文件身份。"""

    device: int
    inode: int
    mode: int
    size: int
    sha256: str


def _sha256_file(path: Path) -> str:
    """分块计算普通文件的 SHA-256。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _control_python_identity(path: Path) -> _ControlPythonIdentity:
    """由外层 builder 安全读取 control Python 的稳定文件身份。"""
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise StagingError("无法安全打开 control Python") from exc
    try:
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise StagingError("control Python 不是普通文件")
            digest = hashlib.sha256()
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                while chunk := handle.read(1 << 20):
                    digest.update(chunk)
            after = os.fstat(descriptor)
        except OSError as exc:
            raise StagingError("无法读取 control Python 身份") from exc
        before_identity = (
            before.st_dev,
            before.st_ino,
            before.st_mode,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        after_identity = (
            after.st_dev,
            after.st_ino,
            after.st_mode,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        if before_identity != after_identity:
            raise StagingError("control Python 在身份读取期间发生变化")
        try:
            path_stat = path.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("无法复核 control Python 路径身份") from exc
        path_identity = (
            path_stat.st_dev,
            path_stat.st_ino,
            path_stat.st_mode,
            path_stat.st_size,
            path_stat.st_mtime_ns,
            path_stat.st_ctime_ns,
        )
        if not stat.S_ISREG(path_stat.st_mode) or path_identity != after_identity:
            raise StagingError("control Python 路径在身份读取期间发生替换")
        return _ControlPythonIdentity(
            device=after.st_dev,
            inode=after.st_ino,
            mode=stat.S_IMODE(after.st_mode),
            size=after.st_size,
            sha256=digest.hexdigest(),
        )
    finally:
        os.close(descriptor)


def _verify_control_python_identity(
    path: Path,
    expected: _ControlPythonIdentity,
) -> None:
    """拒绝 wheel 安装对下一次将执行的 control Python 做任何修改。"""
    if _control_python_identity(path) != expected:
        raise StagingError("control Python 在 wheel 安装期间发生变化")


def _has_source_map_suffix(path: Path | PurePosixPath) -> bool:
    """识别任一大小写无关的复合 ``.map`` suffix 段。"""
    return "map" in path.name.lower().split(".")[1:]


def _normalise_distribution_name(name: str) -> str:
    """按 Python 包名比较规则归一化 distribution 名。"""
    return _WHEEL_NAME_NORMALIZE.sub("-", name).lower()


def _require_safe_label(value: str, label: str) -> str:
    """拒绝空值、控制字符和可能携带路径的构建标识。"""
    if not _SAFE_ID_PATTERN.fullmatch(value):
        raise StagingError(f"{label}格式无效")
    return value


def _require_fixed_paddle_profile_identity(
    profile_id: str,
    profile_revision: str,
) -> None:
    """要求 aggregate profile 使用首版固定供应链身份。"""
    _require_safe_label(profile_id, "paddle_profile_id")
    _require_safe_label(profile_revision, "paddle_profile_revision")
    if profile_id != PADDLE_PROFILE_ID or profile_revision != PADDLE_PROFILE_REVISION:
        raise StagingError("Paddle aggregate profile 必须使用固定供应链身份")


def _reject_symlink_chain(path: Path, *, label: str) -> None:
    """拒绝绝对路径任一已存在组件是 symlink。"""
    if not path.is_absolute():
        raise StagingError(f"{label}必须是绝对路径")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            current_stat = current.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(current_stat.st_mode):
            raise StagingError(f"{label}不得经过符号链接")


def _require_source_root(path: Path) -> Path:
    """返回无 symlink 的真实来源根。"""
    expanded = path.expanduser()
    _reject_symlink_chain(expanded, label="来源根")
    try:
        resolved = expanded.resolve(strict=True)
    except FileNotFoundError as exc:
        raise StagingError("来源根不存在") from exc
    if not resolved.is_dir():
        raise StagingError("来源根不是目录")
    return resolved


def _source_lexical_path(source_root: Path, candidate: Path, label: str) -> Path:
    """把显式来源路径锚定到来源根，拒绝越界和 symlink。"""
    if candidate.is_absolute():
        lexical = candidate.expanduser()
    else:
        if ".." in candidate.parts:
            raise StagingError(f"{label}不得包含 ..")
        lexical = source_root / candidate
    if not lexical.is_absolute():
        raise StagingError(f"{label}无法解析为绝对路径")
    if not lexical.is_relative_to(source_root):
        raise StagingError(f"{label}必须位于来源根内")
    _reject_symlink_chain(lexical, label=label)
    try:
        resolved = lexical.resolve(strict=True)
    except FileNotFoundError as exc:
        raise StagingError(f"{label}不存在") from exc
    if not resolved.is_relative_to(source_root):
        raise StagingError(f"{label}解析后逃逸来源根")
    return resolved


def _require_source_file(source_root: Path, candidate: Path, label: str) -> Path:
    """校验来源为根内无 symlink 的普通文件。"""
    resolved = _source_lexical_path(source_root, candidate, label)
    source_stat = resolved.stat(follow_symlinks=False)
    if not stat.S_ISREG(source_stat.st_mode):
        raise StagingError(f"{label}不是普通文件")
    return resolved


def _require_source_directory(
    source_root: Path,
    candidate: Path,
    label: str,
) -> Path:
    """校验来源为根内无 symlink 的目录。"""
    resolved = _source_lexical_path(source_root, candidate, label)
    source_stat = resolved.stat(follow_symlinks=False)
    if not stat.S_ISDIR(source_stat.st_mode):
        raise StagingError(f"{label}不是目录")
    return resolved


def _paths_overlap(first: Path, second: Path) -> bool:
    """判断两个绝对路径是否相同或互为祖先。"""
    return (
        first == second or first.is_relative_to(second) or second.is_relative_to(first)
    )


def _validate_target(path: Path) -> Path:
    """校验目标为新路径或空目录，不删除既有内容。"""
    target = path.expanduser()
    if not target.is_absolute():
        raise StagingError("目标 prefix 必须是绝对路径")
    if ".." in target.parts or target.name in {"", ".", ".."}:
        raise StagingError("目标 prefix 路径格式无效")
    parent = target.parent
    _reject_symlink_chain(parent, label="目标 prefix 父目录")
    try:
        resolved_parent = parent.resolve(strict=True)
    except FileNotFoundError as exc:
        raise StagingError("目标 prefix 父目录不存在") from exc
    if not resolved_parent.is_dir():
        raise StagingError("目标 prefix 父路径不是目录")
    target = resolved_parent / target.name

    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        return target
    if stat.S_ISLNK(target_stat.st_mode):
        raise StagingError("目标 prefix 不得为符号链接")
    if not stat.S_ISDIR(target_stat.st_mode):
        raise StagingError("目标 prefix 已存在且不是目录")
    try:
        next(target.iterdir())
    except StopIteration:
        return target
    raise StagingError("目标 prefix 必须不存在或为空目录")


def _validate_disjoint_target(target: Path, sources: Sequence[Path]) -> None:
    """拒绝目标与任一显式来源相同或相互包含。"""
    for source in sources:
        if _paths_overlap(target, source):
            raise StagingError("目标 prefix 与显式来源不得重叠")


def _safe_wheel_members(archive: zipfile.ZipFile) -> frozenset[str]:
    """校验 wheel 归档路径和类型，拒绝穿越与 symlink。"""
    members: set[str] = set()
    for info in archive.infolist():
        name = info.filename
        if "\\" in name:
            raise StagingError("wheel 包含非 POSIX 路径")
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise StagingError("wheel 包含越界路径")
        unix_mode = info.external_attr >> 16
        if unix_mode and stat.S_ISLNK(unix_mode):
            raise StagingError("wheel 不得包含符号链接")
        file_type = stat.S_IFMT(unix_mode)
        if unix_mode and not info.is_dir() and file_type not in {0, stat.S_IFREG}:
            raise StagingError("wheel 不得包含特殊文件")
        if not info.is_dir():
            member = relative.as_posix()
            if member in members:
                raise StagingError("wheel 不得包含重复路径")
            members.add(member)
    return frozenset(members)


def _read_wheel_metadata(path: Path) -> WheelMetadata:
    """从 wheel 顶层唯一 dist-info/METADATA 读取名称、版本和依赖。"""
    if path.suffix != ".whl" or not _SAFE_WHEEL_FILENAME.fullmatch(path.name):
        raise StagingError("控制面安装输入必须是 .whl")
    try:
        with zipfile.ZipFile(path) as archive:
            members = _safe_wheel_members(archive)
            metadata_names = sorted(
                name
                for name in members
                if (
                    len(PurePosixPath(name).parts) == 2
                    and PurePosixPath(name).parts[0].endswith(".dist-info")
                    and PurePosixPath(name).parts[1] == "METADATA"
                )
            )
            if len(metadata_names) != 1:
                raise StagingError(
                    "wheel 顶层必须且只能包含一个 dist-info/METADATA",
                )
            raw_metadata = archive.read(metadata_names[0]).decode("utf-8")
    except (OSError, UnicodeDecodeError, zipfile.BadZipFile) as exc:
        raise StagingError("无法读取 wheel 元数据") from exc

    message = Parser().parsestr(raw_metadata)
    name = message.get("Name", "").strip()
    version = message.get("Version", "").strip()
    if not name or not version:
        raise StagingError("wheel METADATA 缺少 Name 或 Version")
    requires_dist = tuple(
        sorted(value.strip() for value in message.get_all("Requires-Dist", [])),
    )
    return WheelMetadata(
        source_path=path,
        filename=path.name,
        name=name,
        normalized_name=_normalise_distribution_name(name),
        version=version,
        sha256=_sha256_file(path),
        size=path.stat(follow_symlinks=False).st_size,
        requires_dist=requires_dist,
        members=members,
    )


def _wheel_source_identity(source_stat: os.stat_result) -> _WheelSourceIdentity:
    """要求 wheel 来源是不可硬链接别名的普通文件。"""
    if not stat.S_ISREG(source_stat.st_mode) or source_stat.st_nlink != 1:
        raise StagingError("wheel 快照来源必须是单链接普通文件")
    return _WheelSourceIdentity(
        device=source_stat.st_dev,
        inode=source_stat.st_ino,
        mode=stat.S_IMODE(source_stat.st_mode),
        size=source_stat.st_size,
        mtime_ns=source_stat.st_mtime_ns,
        ctime_ns=source_stat.st_ctime_ns,
    )


def _snapshot_wheel(wheel: WheelMetadata, target: Path) -> WheelMetadata:
    """通过 no-follow descriptor 复制并复核一个不可变 wheel 快照。"""
    source_flags = os.O_RDONLY | os.O_NOFOLLOW
    target_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        source_descriptor = os.open(wheel.source_path, source_flags)
    except OSError as exc:
        raise StagingError("无法安全打开 wheel 快照来源") from exc
    target_descriptor: int | None = None
    try:
        before = _wheel_source_identity(os.fstat(source_descriptor))
        digest = hashlib.sha256()
        copied = 0
        try:
            target_descriptor = os.open(target, target_flags, 0o600)
        except OSError as exc:
            raise StagingError("无法独占创建 wheel 私有快照") from exc
        while chunk := os.read(source_descriptor, 1 << 20):
            digest.update(chunk)
            copied += len(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(target_descriptor, view)
                if written <= 0:
                    raise StagingError("无法完整写入 wheel 私有快照")
                view = view[written:]
        os.fsync(target_descriptor)
        after = _wheel_source_identity(os.fstat(source_descriptor))
        target_stat = os.fstat(target_descriptor)
        if (
            after != before
            or copied != before.size
            or copied != wheel.size
            or copied != target_stat.st_size
            or not stat.S_ISREG(target_stat.st_mode)
            or target_stat.st_nlink != 1
            or digest.hexdigest() != wheel.sha256
        ):
            raise StagingError("wheel 来源在私有快照期间发生变化")
        os.fchmod(target_descriptor, 0o400)
    except OSError as exc:
        raise StagingError("无法复制 wheel 私有快照") from exc
    finally:
        if target_descriptor is not None:
            os.close(target_descriptor)
        os.close(source_descriptor)

    snapshot = _read_wheel_metadata(target)
    if replace(snapshot, source_path=wheel.source_path) != wheel:
        raise StagingError("wheel 私有快照身份与预检不一致")
    return replace(wheel, source_path=target)


def _snapshot_wheel_set(
    wheels: Sequence[WheelMetadata],
    snapshot_root: Path,
    label: str,
) -> tuple[WheelMetadata, ...]:
    """把一套已验证 wheel 复制进独立私有目录。"""
    role_root = snapshot_root / label
    role_root.mkdir(mode=0o700)
    return tuple(_snapshot_wheel(wheel, role_root / wheel.filename) for wheel in wheels)


def _copy_regular_file(
    source: Path,
    target: Path,
    *,
    mode: int = 0o644,
    content_validator: Callable[[bytes], None] | None = None,
) -> None:
    """以 O_NOFOLLOW 读取来源并独占创建目标，可校验同一 descriptor 的字节。"""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        descriptor = os.open(source, flags)
    except OSError as exc:
        raise StagingError("无法安全打开显式来源文件") from exc
    try:
        source_stat = os.fstat(descriptor)
        if not stat.S_ISREG(source_stat.st_mode):
            raise StagingError("显式来源在复制时不再是普通文件")
        with os.fdopen(descriptor, "rb", closefd=False) as source_handle:
            try:
                with target.open("xb") as target_handle:
                    if content_validator is None:
                        shutil.copyfileobj(
                            source_handle,
                            target_handle,
                            length=1 << 20,
                        )
                    else:
                        payload = source_handle.read()
                        content_validator(payload)
                        target_handle.write(payload)
            except FileExistsError as exc:
                raise StagingError("staging 目标文件发生冲突") from exc
            except OSError as exc:
                raise StagingError("无法复制显式来源文件") from exc
        target.chmod(mode)
    finally:
        os.close(descriptor)


def _is_distribution_license_material(
    relative: PurePosixPath,
    *,
    control_prefix: PurePosixPath | None,
) -> bool:
    """判断路径是否属于固定 Python 环境直接 dist-info 的许可证树。"""
    if control_prefix is None:
        return False
    prefixes = (
        _PYTHON_ENVIRONMENT_RELATIVE_PATHS
        if control_prefix == CONTROL_RELATIVE_PATH
        else (control_prefix,)
    )
    for prefix in prefixes:
        prefix_parts = prefix.parts
        if relative.parts[: len(prefix_parts)] != prefix_parts:
            continue
        parts = relative.parts[len(prefix_parts) :]
        if (
            len(parts) < 5
            or parts[0] != "lib"
            or not parts[1].startswith("python")
            or parts[2] != "site-packages"
        ):
            continue
        dist_info_index = next(
            (
                index
                for index, part in enumerate(parts[3:], start=3)
                if part.endswith(".dist-info") and part != ".dist-info"
            ),
            None,
        )
        if dist_info_index is None or dist_info_index + 1 >= len(parts):
            continue
        material_parts = parts[dist_info_index + 1 :]
        first = material_parts[0].casefold()
        if first in _DISTRIBUTION_LICENSE_TREE_NAMES:
            return True
        if len(material_parts) == 1 and first.startswith(
            _DISTRIBUTION_LICENSE_FILE_PREFIXES,
        ):
            return True
    return False


def _iter_tree_files(
    root: Path,
    *,
    control_prefix: PurePosixPath | None = None,
    inside_distribution_license_tree: bool = False,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> Iterator[tuple[Path, PurePosixPath]]:
    """按路径排序遍历普通文件；遇到 symlink/特殊文件立即失败。"""

    def walk(
        directory: Path,
        relative_dir: PurePosixPath,
        *,
        inside_preserved_runtime_subtree: bool,
    ) -> Iterator[tuple[Path, PurePosixPath]]:
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise StagingError("无法遍历构建输入树") from exc
        for entry in entries:
            relative = relative_dir / entry.name
            if any(ord(character) < 32 for character in entry.name):
                raise StagingError("构建输入树路径含控制字符")
            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise StagingError("无法读取构建输入树条目") from exc
            if stat.S_ISLNK(entry_stat.st_mode):
                raise StagingError("构建输入树不得包含符号链接")
            preserved_license = _is_distribution_license_material(
                relative,
                control_prefix=control_prefix,
            )
            entry_path = Path(entry.path)
            preserved_runtime = (
                inside_preserved_runtime_subtree
                or entry_path in preserved_runtime_subtrees
            )
            if entry.name in _FORBIDDEN_TREE_PARTS and not (
                (
                    preserved_license
                    or inside_distribution_license_tree
                    or preserved_runtime
                )
                and entry.name in _CONTROL_PRUNABLE_TREE_PARTS
            ):
                raise StagingError("构建输入树包含禁止目录或文件")
            if stat.S_ISDIR(entry_stat.st_mode):
                yield from walk(
                    entry_path,
                    relative,
                    inside_preserved_runtime_subtree=preserved_runtime,
                )
            elif stat.S_ISREG(entry_stat.st_mode):
                yield entry_path, relative
            else:
                raise StagingError("构建输入树不得包含特殊文件")

    yield from walk(
        root,
        PurePosixPath(),
        inside_preserved_runtime_subtree=False,
    )


def _copy_frontend(source: Path, target: Path) -> tuple[str, ...]:
    """复制 Vite 构建结果，并排除独立 source map、拒绝内联 source map。"""
    index = source / "index.html"
    if not index.exists() or index.is_symlink() or not index.is_file():
        raise StagingError("frontend dist 缺少普通文件 index.html")

    excluded: list[str] = []
    copied = 0
    for source_file, relative in _iter_tree_files(source):
        if _has_source_map_suffix(source_file):
            excluded.append(relative.as_posix())
            continue

        def reject_inline_source_map(payload: bytes) -> None:
            if _INLINE_SOURCE_MAP_PATTERN.search(payload) is not None:
                raise StagingError("frontend dist 包含内联 source map")

        validator = (
            reject_inline_source_map
            if source_file.suffix.lower() in {".css", ".js", ".mjs"}
            else None
        )
        _copy_regular_file(
            source_file,
            target / relative.as_posix(),
            content_validator=validator,
        )
        copied += 1
    if copied == 0 or not (target / "index.html").is_file():
        raise StagingError("frontend dist 没有可交付文件")
    return tuple(sorted(excluded))


def _run_checked(args: Sequence[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    """运行不经 shell 的本地构建命令，失败时不泄露完整环境。"""
    environment = dict(os.environ)
    for name in tuple(environment):
        if name.startswith("PIP_") or name in {
            "CONDA_PREFIX",
            "LD_AUDIT",
            "LD_LIBRARY_PATH",
            "LD_PRELOAD",
            "PYTHONHOME",
            "PYTHONPATH",
            "VIRTUAL_ENV",
        }:
            environment.pop(name, None)
    environment.update(
        {
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_INPUT": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    try:
        return subprocess.run(  # noqa: S603 - argv 来自已校验本地工具和路径
            list(args),
            cwd=cwd,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise StagingError(f"本地构建命令失败: {Path(args[0]).name}") from exc


def _walk_control_tree_for_pruning(
    directory: Path,
    *,
    relative_dir: PurePosixPath,
    inside_candidate: bool,
    inside_preserved_runtime_subtree: bool,
    preserved_runtime_subtrees: frozenset[Path],
    candidates: list[Path],
) -> None:
    """递归验证 control tree，并收集互不重叠的裁剪根。"""
    try:
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
    except OSError as exc:
        raise StagingError("无法遍历 control venv") from exc
    for entry in entries:
        relative = relative_dir / entry.name
        if any(ord(character) < 32 for character in entry.name):
            raise StagingError("control venv 路径含控制字符")
        try:
            entry_stat = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("无法读取 control venv 条目") from exc
        if stat.S_ISLNK(entry_stat.st_mode):
            raise StagingError("control venv 不得包含符号链接")

        entry_path = Path(entry.path)
        preserved_runtime = (
            inside_preserved_runtime_subtree or entry_path in preserved_runtime_subtrees
        )
        is_license_material = _is_distribution_license_material(
            relative,
            control_prefix=PurePosixPath(),
        )
        if stat.S_ISDIR(entry_stat.st_mode):
            is_candidate = (
                entry.name in _CONTROL_PRUNABLE_TREE_PARTS
                and not is_license_material
                and not preserved_runtime
            )
            if is_candidate and not inside_candidate:
                candidates.append(entry_path)
            _walk_control_tree_for_pruning(
                entry_path,
                relative_dir=relative,
                inside_candidate=inside_candidate or is_candidate,
                inside_preserved_runtime_subtree=preserved_runtime,
                preserved_runtime_subtrees=preserved_runtime_subtrees,
                candidates=candidates,
            )
        elif not stat.S_ISREG(entry_stat.st_mode):
            raise StagingError("control venv 不得包含特殊文件")
        elif (
            entry.name in _CONTROL_PRUNABLE_TREE_PARTS
            and not is_license_material
            and not inside_preserved_runtime_subtree
        ):
            raise StagingError("control venv 禁止项必须是可归属目录")


def _scan_control_tree_before_pruning(
    control: Path,
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> tuple[Path, ...]:
    """先验证完整 control tree 类型，再返回最外层可裁剪目录。"""
    candidates: list[Path] = []
    _validate_preserved_runtime_subtrees(
        control,
        preserved_runtime_subtrees,
    )

    try:
        control_stat = control.stat(follow_symlinks=False)
    except OSError as exc:
        raise StagingError("control venv 不可访问") from exc
    if not stat.S_ISDIR(control_stat.st_mode):
        raise StagingError("control venv 不是目录")
    _walk_control_tree_for_pruning(
        control,
        relative_dir=PurePosixPath(),
        inside_candidate=False,
        inside_preserved_runtime_subtree=False,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
        candidates=candidates,
    )
    return tuple(sorted(candidates))


def _control_site_package_roots(control: Path) -> tuple[Path, ...]:
    """定位 control venv 中由 pip 使用的 site-packages 根。"""
    roots = tuple(sorted(control.glob("lib/python*/site-packages")))
    if not roots:
        raise StagingError("control venv 缺少 site-packages")
    for root in roots:
        try:
            root_stat = root.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("control site-packages 不可访问") from exc
        if not stat.S_ISDIR(root_stat.st_mode):
            raise StagingError("control site-packages 不是目录")
    return roots


def _paddle_server_runtime_subtrees(control: Path) -> frozenset[Path]:
    """返回 server 唯一允许保留的 NumPy 运行时 tests 子树。"""
    return frozenset(
        site_root / relative.as_posix()
        for site_root in _control_site_package_roots(control)
        for relative in _PADDLE_SERVER_PRESERVED_RUNTIME_SUBTREES
    )


def _validate_preserved_runtime_subtrees(
    control: Path,
    preserved_runtime_subtrees: frozenset[Path],
) -> None:
    """禁止调用方把精确 NumPy 例外扩展到任意 tests 目录。"""
    if not preserved_runtime_subtrees.issubset(
        _paddle_server_runtime_subtrees(control),
    ):
        raise StagingError("runtime tests 保留路径不在精确 allowlist")


def _record_target_path(
    *,
    control: Path,
    site_root: Path,
    value: str,
) -> Path:
    """按 PEP 376 的 site-packages 相对语义解析并约束 RECORD 路径。"""
    if not value or "\\" in value or any(ord(character) < 32 for character in value):
        raise StagingError("distribution RECORD 路径格式异常")
    relative = PurePosixPath(value)
    if (
        relative.is_absolute()
        or relative == PurePosixPath(".")
        or relative.as_posix() != value
    ):
        raise StagingError("distribution RECORD 路径格式异常")

    target = Path(os.path.normpath(site_root.joinpath(*relative.parts)))
    if target == control or not target.is_relative_to(control):
        raise StagingError("distribution RECORD 路径越过 control venv")
    return target


def _validate_record_fields(hash_value: str, size_value: str) -> None:
    """拒绝无法审计的 RECORD hash/size 字段。"""
    if hash_value:
        if _RECORD_HASH_PATTERN.fullmatch(hash_value) is None:
            raise StagingError("distribution RECORD hash 字段异常")
        algorithm, _, _encoded = hash_value.partition("=")
        try:
            hashlib.new(algorithm)
        except (TypeError, ValueError) as exc:
            raise StagingError("distribution RECORD hash 算法不受支持") from exc
    if size_value and _RECORD_SIZE_PATTERN.fullmatch(size_value) is None:
        raise StagingError("distribution RECORD size 字段异常")


def _read_installed_distribution_record(
    *,
    control: Path,
    site_root: Path,
    record_path: Path,
) -> _InstalledDistributionRecord:
    """严格读取一个已安装 distribution 的 RECORD。"""
    try:
        with record_path.open(newline="", encoding="utf-8") as handle:
            raw_rows = list(csv.reader(handle, strict=True))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise StagingError("distribution RECORD 无法解析") from exc
    if not raw_rows:
        raise StagingError("distribution RECORD 不能为空")

    entries: list[_InstalledRecordEntry] = []
    seen_targets: set[Path] = set()
    for raw_row in raw_rows:
        if len(raw_row) != 3:
            raise StagingError("distribution RECORD 必须严格为三列")
        row = (raw_row[0], raw_row[1], raw_row[2])
        _validate_record_fields(row[1], row[2])
        target = _record_target_path(
            control=control,
            site_root=site_root,
            value=row[0],
        )
        if target in seen_targets:
            raise StagingError("distribution RECORD 包含重复目标")
        seen_targets.add(target)
        entries.append(_InstalledRecordEntry(row=row, target=target))

    own_entries = [entry for entry in entries if entry.target == record_path]
    if len(own_entries) != 1 or own_entries[0].row[1:] != ("", ""):
        raise StagingError("distribution RECORD 缺少规范自身条目")
    return _InstalledDistributionRecord(
        path=record_path,
        entries=tuple(entries),
    )


def _installed_distribution_records(
    control: Path,
) -> tuple[_InstalledDistributionRecord, ...]:
    """发现且验证所有位置正常的已安装 distribution RECORD。"""
    site_roots = _control_site_package_roots(control)
    direct_dist_infos = {
        candidate
        for site_root in site_roots
        for candidate in site_root.glob("*.dist-info")
    }
    if not direct_dist_infos:
        raise StagingError("control venv dist-info 位置异常")

    records: list[_InstalledDistributionRecord] = []
    for dist_info in sorted(direct_dist_infos):
        try:
            dist_info_stat = dist_info.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("control venv dist-info 不可访问") from exc
        if not stat.S_ISDIR(dist_info_stat.st_mode):
            raise StagingError("control venv dist-info 不是目录")

        record_path = dist_info / "RECORD"
        record_candidates = tuple(sorted(dist_info.rglob("RECORD")))
        if record_candidates != (record_path,):
            raise StagingError("distribution 必须有且只有一个规范 RECORD")
        try:
            record_stat = record_path.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("distribution RECORD 不可访问") from exc
        if not stat.S_ISREG(record_stat.st_mode):
            raise StagingError("distribution RECORD 不是普通文件")
        site_root = dist_info.parent
        records.append(
            _read_installed_distribution_record(
                control=control,
                site_root=site_root,
                record_path=record_path,
            ),
        )
    return tuple(records)


def _verify_record_owned_file(
    path: Path,
    entry: _InstalledRecordEntry,
    *,
    require_hash_and_size: bool = False,
) -> None:
    """用 RECORD 中存在的 size/hash 复核待裁剪普通文件。"""
    try:
        path_stat = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise StagingError("无法复核 RECORD 声明文件") from exc
    if not stat.S_ISREG(path_stat.st_mode):
        raise StagingError("RECORD 声明目标不是普通文件")

    hash_value, size_value = entry.row[1:]
    if require_hash_and_size and (not hash_value or not size_value):
        raise StagingError("distribution 许可证 RECORD 缺少 hash 或 size")
    if size_value and int(size_value) != path_stat.st_size:
        raise StagingError("声明文件与 distribution RECORD size 不一致")
    if not hash_value:
        return

    algorithm, _, expected = hash_value.partition("=")
    try:
        digest = hashlib.new(algorithm)
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        actual = (
            base64.urlsafe_b64encode(digest.digest())
            .rstrip(b"=")
            .decode(
                "ascii",
            )
        )
    except (OSError, TypeError, ValueError) as exc:
        raise StagingError("无法复核 distribution RECORD hash") from exc
    if actual != expected:
        raise StagingError("声明文件与 distribution RECORD hash 不一致")


def _rewrite_record_without_targets(
    document: _InstalledDistributionRecord,
    removed_targets: frozenset[Path],
) -> None:
    """原子重写单个 RECORD，仅移除已验证待删文件对应的行。"""
    kept = [
        entry.row for entry in document.entries if entry.target not in removed_targets
    ]
    removed_count = len(document.entries) - len(kept)
    if removed_count != len(removed_targets):
        raise StagingError("distribution RECORD 裁剪集合不一致")

    try:
        record_mode = stat.S_IMODE(document.path.stat(follow_symlinks=False).st_mode)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".RECORD.prune-",
            dir=document.path.parent,
        )
    except OSError as exc:
        raise StagingError("无法准备 distribution RECORD 裁剪") from exc
    temporary = Path(temporary_name)
    descriptor_open = True
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as handle:
            descriptor_open = False
            csv.writer(handle, lineterminator="\n").writerows(kept)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(record_mode)
        os.replace(temporary, document.path)
    except (OSError, UnicodeError, csv.Error) as exc:
        raise StagingError("无法同步 distribution RECORD 裁剪") from exc
    finally:
        if descriptor_open:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise StagingError("无法清理 distribution RECORD 临时文件") from exc


def _path_is_in_any_subtree(path: Path, subtrees: Sequence[Path]) -> bool:
    """判断规范路径是否位于任一互不重叠的 subtree。"""
    return any(path.is_relative_to(subtree) for subtree in subtrees)


def _record_owner_index(
    records: Sequence[_InstalledDistributionRecord],
) -> dict[
    Path,
    list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
]:
    """按规范目标路径索引所有 RECORD owner 声明。"""
    owners: dict[
        Path,
        list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
    ] = {}
    for document in records:
        for entry in document.entries:
            owners.setdefault(entry.target, []).append((document, entry))
    return owners


def _reject_distribution_owned_fixed_venv_bin(
    control: Path,
    records: Sequence[_InstalledDistributionRecord],
) -> None:
    """固定 venv bin 文件不得被任何 wheel distribution 声明或替换。"""
    owners = _record_owner_index(records)
    bin_root = control / "bin"
    if any(owners.get(bin_root / name) for name in _FIXED_VENV_BIN_FILES):
        raise StagingError("distribution 不得拥有固定 venv bin 文件")


def _distribution_license_material_files(
    dist_info: Path,
) -> tuple[Path, ...]:
    """枚举 direct 或 vendored dist-info 下全部受保护许可证材料。"""
    materials: list[Path] = []
    try:
        with os.scandir(dist_info) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
    except OSError as exc:
        raise StagingError("distribution 许可证材料不可访问") from exc
    for entry in entries:
        name = entry.name.casefold()
        is_tree = name in _DISTRIBUTION_LICENSE_TREE_NAMES
        is_direct_file = name.startswith(_DISTRIBUTION_LICENSE_FILE_PREFIXES)
        if not is_tree and not is_direct_file:
            continue
        try:
            entry_stat = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("distribution 许可证材料不可访问") from exc
        entry_path = Path(entry.path)
        if stat.S_ISLNK(entry_stat.st_mode):
            raise StagingError("distribution 许可证材料不得为符号链接")
        if is_tree:
            if not stat.S_ISDIR(entry_stat.st_mode):
                raise StagingError("distribution 许可证树不是普通目录")
            materials.extend(
                path
                for path, _relative in _iter_tree_files(
                    entry_path,
                    inside_distribution_license_tree=True,
                )
            )
            continue
        if not stat.S_ISREG(entry_stat.st_mode):
            raise StagingError("distribution 许可证命名材料不是普通文件")
        materials.append(entry_path)
    return tuple(sorted(materials))


def _verify_distribution_license_materials(
    records: Sequence[_InstalledDistributionRecord],
) -> None:
    """独立复核 direct/vendored 许可证的 owner、类型与 RECORD 身份。"""
    owners = _record_owner_index(records)
    direct_owners = {document.path.parent: document for document in records}
    site_roots = {document.path.parent.parent for document in records}
    for site_root in sorted(site_roots):
        for dist_info in sorted(site_root.rglob("*.dist-info")):
            direct_owner = direct_owners.get(dist_info)
            for path in _distribution_license_material_files(dist_info):
                path_owners = owners.get(path, [])
                if len(path_owners) != 1:
                    raise StagingError("distribution 许可证文件缺少唯一 owner")
                owner, entry = path_owners[0]
                if direct_owner is not None and owner.path != direct_owner.path:
                    raise StagingError("distribution 许可证文件缺少唯一 owner")
                _verify_record_owned_file(
                    path,
                    entry,
                    require_hash_and_size=True,
                )
                if path.suffix.casefold() in _BYTECODE_SUFFIXES:
                    raise StagingError("distribution 许可证材料不得包含 bytecode")


def _verify_site_packages_file_ownership(
    control: Path,
    records: Sequence[_InstalledDistributionRecord],
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> None:
    """最终要求 site-packages 每个物理普通文件恰好一个 RECORD owner。"""
    owners = _record_owner_index(records)
    site_roots = _control_site_package_roots(control)
    for path, _relative in _iter_tree_files(
        control,
        control_prefix=PurePosixPath(),
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    ):
        if not any(path.is_relative_to(site_root) for site_root in site_roots):
            continue
        path_owners = owners.get(path, [])
        if len(path_owners) != 1:
            raise StagingError("site-packages 文件缺少唯一 distribution owner")
        if (
            _path_is_in_any_subtree(
                path,
                tuple(preserved_runtime_subtrees),
            )
            and _NUMPY_DIST_INFO_PATTERN.fullmatch(
                path_owners[0][0].path.parent.name,
            )
            is None
        ):
            raise StagingError("NumPy 运行时 tests 子树 owner 异常")


def _verify_control_distribution_files(
    control: Path,
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> None:
    """最终复核所有 RECORD 目标存在且仍为声明的普通文件。"""
    _validate_preserved_runtime_subtrees(
        control,
        preserved_runtime_subtrees,
    )
    records = _installed_distribution_records(control)
    for document in records:
        for entry in document.entries:
            _verify_record_owned_file(
                entry.target,
                entry,
                require_hash_and_size=_path_is_in_any_subtree(
                    entry.target,
                    tuple(preserved_runtime_subtrees),
                ),
            )
    _verify_distribution_license_materials(records)
    _verify_site_packages_file_ownership(
        control,
        records,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )
    if preserved_runtime_subtrees:
        _verify_paddle_server_numpy_runtime_files(
            control,
            records,
            preserved_runtime_subtrees=preserved_runtime_subtrees,
        )


def _strict_pruning_candidate_files(
    candidate: Path,
    *,
    expect_directory: bool,
) -> set[Path]:
    """在任何 RECORD 改写前严格枚举一个精确裁剪目标。"""
    try:
        candidate_stat = candidate.stat(follow_symlinks=False)
    except OSError as exc:
        raise StagingError("发行裁剪目标不可访问") from exc
    _require_pruning_target_type(
        candidate_stat,
        expect_directory=expect_directory,
    )
    if not expect_directory:
        return {candidate}

    files: set[Path] = set()
    pending = [candidate]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError as exc:
            raise StagingError("无法遍历发行裁剪目录") from exc
        for entry in entries:
            _collect_pruning_entry(entry, pending=pending, files=files)
    return files


def _require_pruning_target_type(
    target_stat: os.stat_result,
    *,
    expect_directory: bool,
) -> None:
    """要求一个精确裁剪根的文件类型与规则一致。"""
    if stat.S_ISLNK(target_stat.st_mode):
        raise StagingError("发行裁剪目标不得为符号链接")
    if expect_directory and not stat.S_ISDIR(target_stat.st_mode):
        raise StagingError("发行裁剪目录类型异常")
    if not expect_directory and not stat.S_ISREG(target_stat.st_mode):
        raise StagingError("发行裁剪文件类型异常")


def _collect_pruning_entry(
    entry: os.DirEntry[str],
    *,
    pending: list[Path],
    files: set[Path],
) -> None:
    """严格分类一个裁剪树条目。"""
    if any(ord(character) < 32 for character in entry.name):
        raise StagingError("发行裁剪路径含控制字符")
    try:
        entry_stat = entry.stat(follow_symlinks=False)
    except OSError as exc:
        raise StagingError("发行裁剪条目不可访问") from exc
    entry_path = Path(entry.path)
    if stat.S_ISDIR(entry_stat.st_mode):
        pending.append(entry_path)
        return
    if stat.S_ISREG(entry_stat.st_mode):
        files.add(entry_path)
        return
    if stat.S_ISLNK(entry_stat.st_mode):
        raise StagingError("发行裁剪目标不得为符号链接")
    raise StagingError("发行裁剪目标不得包含特殊文件")


def _verify_paddle_server_numpy_runtime_files(
    control: Path,
    records: Sequence[_InstalledDistributionRecord],
    *,
    preserved_runtime_subtrees: frozenset[Path],
) -> None:
    """复核 NumPy tests 容器最终只剩运行时确需的 ``_natype.py``。"""
    expected_subtrees = _paddle_server_runtime_subtrees(control)
    if preserved_runtime_subtrees != expected_subtrees:
        raise StagingError("runtime tests 保留路径不在精确 allowlist")
    owners = _record_owner_index(records)
    for site_root, subtree in zip(
        _control_site_package_roots(control),
        sorted(expected_subtrees),
        strict=True,
    ):
        expected_files = {
            site_root / relative.as_posix()
            for relative in _PADDLE_SERVER_PRESERVED_RUNTIME_FILES
        }
        physical_files = _strict_pruning_candidate_files(
            subtree,
            expect_directory=True,
        )
        if physical_files != expected_files:
            raise StagingError("NumPy 运行时 tests 文件集合不精确")
        for path in expected_files:
            path_owners = owners.get(path, [])
            if (
                len(path_owners) != 1
                or _NUMPY_DIST_INFO_PATTERN.fullmatch(
                    path_owners[0][0].path.parent.name,
                )
                is None
            ):
                raise StagingError("NumPy 运行时 tests 文件 owner 异常")
            _verify_record_owned_file(
                path,
                path_owners[0][1],
                require_hash_and_size=True,
            )


def _prune_paddle_server_numpy_tests(control: Path) -> None:
    """裁剪 NumPy tests，仅保留 ``numpy.testing`` 真实导入的文件。"""
    subtrees = _paddle_server_runtime_subtrees(control)
    records = _installed_distribution_records(control)
    owners = _record_owner_index(records)
    removals: dict[Path, set[Path]] = {}
    physical_by_subtree: dict[Path, set[Path]] = {}

    for site_root, subtree in zip(
        _control_site_package_roots(control),
        sorted(subtrees),
        strict=True,
    ):
        physical_files = _strict_pruning_candidate_files(
            subtree,
            expect_directory=True,
        )
        physical_by_subtree[subtree] = physical_files
        expected_files = {
            site_root / relative.as_posix()
            for relative in _PADDLE_SERVER_PRESERVED_RUNTIME_FILES
        }
        if not expected_files.issubset(physical_files):
            raise StagingError("NumPy 运行时 tests 缺少 _natype.py")
        _plan_numpy_test_removals(
            subtree=subtree,
            physical_files=physical_files,
            expected_files=expected_files,
            owners=owners,
            removals=removals,
        )

    documents_by_path = {document.path: document for document in records}
    for record_path in sorted(removals):
        _rewrite_record_without_targets(
            documents_by_path[record_path],
            frozenset(removals[record_path]),
        )
    _remove_numpy_test_files(removals, tuple(physical_by_subtree))

    _verify_paddle_server_numpy_runtime_files(
        control,
        _installed_distribution_records(control),
        preserved_runtime_subtrees=subtrees,
    )


def _plan_numpy_test_removals(
    *,
    subtree: Path,
    physical_files: set[Path],
    expected_files: set[Path],
    owners: dict[
        Path,
        list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
    ],
    removals: dict[Path, set[Path]],
) -> None:
    """闭合 NumPy tests 物理树、owner 与待删集合。"""
    for path in sorted(physical_files):
        path_owners = owners.get(path, [])
        if len(path_owners) != 1:
            raise StagingError("NumPy tests 文件缺少唯一 RECORD owner")
        document, entry = path_owners[0]
        if _NUMPY_DIST_INFO_PATTERN.fullmatch(document.path.parent.name) is None:
            raise StagingError("NumPy tests 文件 owner 不属于 NumPy")
        _verify_record_owned_file(path, entry, require_hash_and_size=True)
        if path not in expected_files:
            removals.setdefault(document.path, set()).add(path)
    for target, target_owners in owners.items():
        if not target.is_relative_to(subtree):
            continue
        if (
            target not in physical_files
            or len(target_owners) != 1
            or _NUMPY_DIST_INFO_PATTERN.fullmatch(
                target_owners[0][0].path.parent.name,
            )
            is None
        ):
            raise StagingError("NumPy RECORD 与 tests 物理树不一致")


def _remove_numpy_test_files(
    removals: dict[Path, set[Path]],
    subtrees: Sequence[Path],
) -> None:
    """删除已从 RECORD 移除的 NumPy 测试文件和空目录。"""
    try:
        for removed_paths in removals.values():
            for path in sorted(removed_paths):
                path.unlink()
        for subtree in sorted(subtrees):
            directories = sorted(
                (path for path in subtree.rglob("*") if path.is_dir()),
                key=lambda path: len(path.parts),
                reverse=True,
            )
            for directory in directories:
                try:
                    directory.rmdir()
                except OSError as exc:
                    if any(directory.iterdir()):
                        continue
                    raise StagingError("无法清理 NumPy tests 空目录") from exc
    except OSError as exc:
        raise StagingError("无法删除已验证的 NumPy tests 文件") from exc


def _prune_release_development_artifacts(control: Path) -> None:
    """按精确 package path 与唯一 owner 删除已知发行开发物。"""
    records = _installed_distribution_records(control)
    owners = _record_owner_index(records)
    candidates = _release_pruning_candidates(control)
    if not candidates:
        return

    removals: dict[Path, set[Path]] = {}
    for candidate in candidates:
        physical_files = _strict_pruning_candidate_files(
            candidate.path,
            expect_directory=candidate.is_tree,
        )
        _plan_release_candidate_removal(
            candidate=candidate,
            physical_files=physical_files,
            owners=owners,
            removals=removals,
        )

    documents_by_path = {document.path: document for document in records}
    for record_path in sorted(removals):
        _rewrite_record_without_targets(
            documents_by_path[record_path],
            frozenset(removals[record_path]),
        )
    _remove_release_pruning_candidates(candidates)
    _verify_release_pruning_records(control, candidates)


def _prune_paddle_pycryptodome_selftests(
    control: Path,
    *,
    environment_relative_path: PurePosixPath,
) -> None:
    """从 Paddle client/server 精确删除 PyCryptodome 自测试发行开发树。"""
    if environment_relative_path not in {
        PADDLE_CLIENT_RELATIVE_PATH,
        PADDLE_SERVER_RELATIVE_PATH,
    }:
        raise StagingError(
            "PyCryptodome SelfTest 只允许从 Paddle client/server 裁剪",
        )
    records = _installed_distribution_records(control)
    owners = _record_owner_index(records)
    subtrees = tuple(
        site_root / _PYCRYPTODOME_SELFTEST_RELATIVE_PATH.as_posix()
        for site_root in _control_site_package_roots(control)
        if (site_root / _PYCRYPTODOME_SELFTEST_RELATIVE_PATH.as_posix()).exists()
        or (site_root / _PYCRYPTODOME_SELFTEST_RELATIVE_PATH.as_posix()).is_symlink()
    )
    if not subtrees:
        return

    removals: dict[Path, set[Path]] = {}
    for subtree in subtrees:
        physical_files = _strict_pruning_candidate_files(
            subtree,
            expect_directory=True,
        )
        _plan_pycryptodome_selftest_removal(
            subtree=subtree,
            physical_files=physical_files,
            owners=owners,
            removals=removals,
        )

    documents_by_path = {document.path: document for document in records}
    for record_path in sorted(removals):
        _rewrite_record_without_targets(
            documents_by_path[record_path],
            frozenset(removals[record_path]),
        )
    try:
        for subtree in subtrees:
            shutil.rmtree(subtree)
    except OSError as exc:
        raise StagingError("无法删除已验证的 PyCryptodome SelfTest 树") from exc
    _verify_pycryptodome_selftests_removed(control, subtrees)


def _plan_pycryptodome_selftest_removal(
    *,
    subtree: Path,
    physical_files: set[Path],
    owners: dict[
        Path,
        list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
    ],
    removals: dict[Path, set[Path]],
) -> None:
    """闭合 PyCryptodome SelfTest 物理树与直接 RECORD owner。"""
    for path in sorted(physical_files):
        path_owners = owners.get(path, [])
        if len(path_owners) != 1:
            raise StagingError("PyCryptodome SelfTest 文件缺少唯一 RECORD owner")
        document, entry = path_owners[0]
        if (
            _PYCRYPTODOME_DIST_INFO_PATTERN.fullmatch(
                document.path.parent.name,
            )
            is None
        ):
            raise StagingError("PyCryptodome SelfTest RECORD owner 不匹配")
        _verify_record_owned_file(path, entry, require_hash_and_size=True)
        removals.setdefault(document.path, set()).add(path)

    for target, target_owners in owners.items():
        if not target.is_relative_to(subtree):
            continue
        if (
            target not in physical_files
            or len(target_owners) != 1
            or _PYCRYPTODOME_DIST_INFO_PATTERN.fullmatch(
                target_owners[0][0].path.parent.name,
            )
            is None
        ):
            raise StagingError(
                "PyCryptodome SelfTest RECORD 与物理树不一致",
            )


def _verify_pycryptodome_selftests_removed(
    control: Path,
    subtrees: Sequence[Path],
) -> None:
    """重新读取 RECORD，确认 PyCryptodome SelfTest 路径完全消失。"""
    if any(subtree.exists() or subtree.is_symlink() for subtree in subtrees):
        raise StagingError("PyCryptodome SelfTest 物理树裁剪不完整")
    for document in _installed_distribution_records(control):
        if any(
            entry.target.is_relative_to(subtree)
            for entry in document.entries
            for subtree in subtrees
        ):
            raise StagingError("PyCryptodome SelfTest RECORD 裁剪不完整")


def _release_pruning_candidates(
    control: Path,
) -> tuple[_ReleasePruningCandidate, ...]:
    """只解析代码内固定的 package-relative 发行裁剪目标。"""
    candidates: list[_ReleasePruningCandidate] = []
    for site_root in _control_site_package_roots(control):
        rules = (
            *(
                (relative, owner, True)
                for relative, owner in _RELEASE_DEVELOPMENT_TREE_RULES
            ),
            *(
                (relative, owner, False)
                for relative, owner in _RELEASE_DEVELOPMENT_FILE_RULES
            ),
        )
        for relative, owner_pattern, is_tree in rules:
            path = site_root / relative.as_posix()
            if path.exists() or path.is_symlink():
                candidates.append(
                    _ReleasePruningCandidate(
                        path=path,
                        is_tree=is_tree,
                        owner_pattern=owner_pattern,
                    ),
                )
    return tuple(sorted(candidates, key=lambda item: item.path.as_posix()))


def _candidate_selects_path(
    candidate: _ReleasePruningCandidate,
    path: Path,
) -> bool:
    """判断 RECORD target 是否属于精确发行裁剪目标。"""
    return (
        path.is_relative_to(candidate.path)
        if candidate.is_tree
        else path == candidate.path
    )


def _plan_release_candidate_removal(
    *,
    candidate: _ReleasePruningCandidate,
    physical_files: set[Path],
    owners: dict[
        Path,
        list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
    ],
    removals: dict[Path, set[Path]],
) -> None:
    """验证一个固定目标的 owner/hash/size 并加入删除计划。"""
    for path in sorted(physical_files):
        path_owners = owners.get(path, [])
        if len(path_owners) != 1:
            raise StagingError("发行开发物缺少唯一 RECORD owner")
        document, entry = path_owners[0]
        if candidate.owner_pattern.fullmatch(document.path.parent.name) is None:
            raise StagingError("发行开发物 RECORD owner 不匹配")
        _verify_record_owned_file(path, entry, require_hash_and_size=True)
        removals.setdefault(document.path, set()).add(path)
    for target, target_owners in owners.items():
        if not _candidate_selects_path(candidate, target):
            continue
        if (
            target not in physical_files
            or len(target_owners) != 1
            or candidate.owner_pattern.fullmatch(
                target_owners[0][0].path.parent.name,
            )
            is None
        ):
            raise StagingError("发行开发物 RECORD 与物理树不一致")


def _remove_release_pruning_candidates(
    candidates: Sequence[_ReleasePruningCandidate],
) -> None:
    """删除已经全部完成 RECORD 改写的发行开发物。"""
    try:
        for candidate in candidates:
            if candidate.is_tree:
                shutil.rmtree(candidate.path)
            else:
                candidate.path.unlink()
    except OSError as exc:
        raise StagingError("无法删除已验证的发行开发物") from exc


def _verify_release_pruning_records(
    control: Path,
    candidates: Sequence[_ReleasePruningCandidate],
) -> None:
    """最终 RECORD 不得继续引用已删除发行开发物。"""
    for document in _installed_distribution_records(control):
        for entry in document.entries:
            if any(
                _candidate_selects_path(candidate, entry.target)
                for candidate in candidates
            ):
                raise StagingError("发行开发物 RECORD 裁剪不完整")


def _read_elf_at(handle: BinaryIO, offset: int, size: int) -> bytes:
    """从已打开普通文件读取精确 ELF 区间。"""
    if offset < 0 or size < 0:
        raise StagingError("ELF offset/size 无效")
    try:
        handle.seek(offset)
        payload = handle.read(size)
    except OSError as exc:
        raise StagingError("ELF payload 不可读取") from exc
    if len(payload) != size:
        raise StagingError("ELF payload 被截断")
    return payload


def _normalise_elf_search_path_value(
    value: str,
    *,
    object_relative: PurePosixPath,
    environment_root: Path | None,
) -> str:
    """移除空项/宿主绝对项，只保留不越界的 ``$ORIGIN`` 项。"""
    kept: list[str] = []
    for raw_item in value.split(":"):
        if not raw_item:
            continue
        if "\\" in raw_item or any(ord(character) < 32 for character in raw_item):
            raise StagingError("ELF RPATH/RUNPATH 路径格式异常")
        if raw_item.startswith("/"):
            continue
        origin_prefix = next(
            (
                token
                for token in ("${ORIGIN}", "$ORIGIN")
                if raw_item == token or raw_item.startswith(f"{token}/")
            ),
            None,
        )
        if origin_prefix is None or "$" in raw_item[len(origin_prefix) :]:
            raise StagingError("ELF RPATH/RUNPATH 含不受支持的相对项")
        suffix = raw_item[len(origin_prefix) :].removeprefix("/")
        resolved = _resolve_elf_origin_path(object_relative.parent, suffix)
        if environment_root is not None:
            target = environment_root / resolved.as_posix()
            try:
                target_stat = target.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISDIR(target_stat.st_mode):
                continue
        if raw_item not in kept:
            kept.append(raw_item)
    return ":".join(kept)


def _resolve_elf_origin_path(
    origin: PurePosixPath,
    suffix: str,
) -> PurePosixPath:
    """词法解析 ``$ORIGIN``，禁止越过当前 Python environment。"""
    parts = list(origin.parts)
    for part in PurePosixPath(suffix).parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if not parts:
                raise StagingError("ELF RPATH/RUNPATH 越过 runtime environment")
            parts.pop()
            continue
        if "$" in part:
            raise StagingError("ELF RPATH/RUNPATH 含不受支持的 token")
        parts.append(part)
    return PurePosixPath(*parts)


def _elf_loads_and_dynamic(
    handle: BinaryIO,
    *,
    file_size: int,
) -> tuple[tuple[tuple[int, int, int], ...], tuple[int, int] | None]:
    """严格解析 ELF64 little-endian x86_64 program headers。"""
    ident = _read_elf_at(handle, 0, 16)
    if ident[:4] != b"\x7fELF":
        raise StagingError("ELF magic 不一致")
    if ident[4:7] != b"\x02\x01\x01":
        raise StagingError("ELF class/endianness/version 不受支持")
    header_size = struct.calcsize(_ELF_HEADER_FORMAT)
    fields = struct.unpack(
        _ELF_HEADER_FORMAT,
        _read_elf_at(handle, 16, header_size),
    )
    if fields[1] != 62:
        raise StagingError("ELF machine 不是 x86_64")
    program_offset = fields[4]
    declared_header_size = fields[7]
    program_entry_size = fields[8]
    program_count = fields[9]
    standard_program_size = struct.calcsize(_ELF_PROGRAM_FORMAT)
    if (
        declared_header_size != 16 + header_size
        or (program_count and program_entry_size != standard_program_size)
        or program_count > 65_535
        or program_offset + program_count * program_entry_size > file_size
    ):
        raise StagingError("ELF program header table 无效")

    loads: list[tuple[int, int, int]] = []
    dynamics: list[tuple[int, int]] = []
    for index in range(program_count):
        values = struct.unpack(
            _ELF_PROGRAM_FORMAT,
            _read_elf_at(
                handle,
                program_offset + index * program_entry_size,
                program_entry_size,
            ),
        )
        segment_type = values[0]
        file_offset, virtual_address = values[2], values[3]
        file_bytes, memory_bytes = values[5], values[6]
        if file_offset + file_bytes > file_size or file_bytes > memory_bytes:
            raise StagingError("ELF program segment 越界")
        if segment_type == 1:
            loads.append((virtual_address, file_offset, file_bytes))
        elif segment_type == 2:
            dynamics.append((file_offset, file_bytes))
    if len(dynamics) > 1:
        raise StagingError("ELF dynamic segment 不唯一")
    return tuple(loads), dynamics[0] if dynamics else None


def _elf_dynamic_entries(
    handle: BinaryIO,
    dynamic: tuple[int, int],
) -> tuple[tuple[tuple[int, int], ...], int]:
    """读取到首个 ``DT_NULL`` 为止并返回其 slot index。"""
    dynamic_offset, dynamic_size = dynamic
    entry_size = struct.calcsize(_ELF_DYNAMIC_FORMAT)
    if (
        dynamic_size <= 0
        or dynamic_size > _MAX_ELF_DYNAMIC_BYTES
        or dynamic_size % entry_size
    ):
        raise StagingError("ELF dynamic table 大小无效")
    blob = _read_elf_at(handle, dynamic_offset, dynamic_size)
    entries = tuple(
        struct.unpack(_ELF_DYNAMIC_FORMAT, blob[offset : offset + entry_size])
        for offset in range(0, dynamic_size, entry_size)
    )
    null_indexes = [index for index, (tag, _value) in enumerate(entries) if tag == 0]
    if not null_indexes:
        raise StagingError("ELF dynamic table 未终止")
    return entries, null_indexes[0]


def _elf_string_table_offset(
    entries: Sequence[tuple[int, int]],
    loads: Sequence[tuple[int, int, int]],
) -> tuple[int, int]:
    """把唯一 ``DT_STRTAB`` guest address 映射到文件 offset。"""
    addresses = [value for tag, value in entries if tag == 5]
    sizes = [value for tag, value in entries if tag == 10]
    if len(addresses) != 1 or len(sizes) != 1:
        raise StagingError("ELF dynamic string table 声明不唯一")
    address, table_size = addresses[0], sizes[0]
    if table_size <= 0 or table_size > _MAX_ELF_DYNAMIC_BYTES:
        raise StagingError("ELF dynamic string table 大小无效")
    candidates = {
        file_offset + address - virtual_address
        for virtual_address, file_offset, file_bytes in loads
        if 0 <= address - virtual_address
        and address - virtual_address + table_size <= file_bytes
    }
    if len(candidates) != 1:
        raise StagingError("ELF DT_STRTAB 映射不唯一")
    return candidates.pop(), table_size


def _elf_c_string_bytes(table: bytes, offset: int, *, label: str) -> bytes:
    """从 dynamic string table 读取非空 UTF-8 C string。"""
    if offset < 0 or offset >= len(table):
        raise StagingError(f"ELF {label} string offset 越界")
    end = table.find(b"\0", offset)
    if end < 0:
        raise StagingError(f"ELF {label} string 未终止")
    value = table[offset:end]
    try:
        decoded = value.decode("utf-8")
    except UnicodeError as exc:
        raise StagingError(f"ELF {label} string 不是 UTF-8") from exc
    if not decoded or any(ord(character) < 32 for character in decoded):
        raise StagingError(f"ELF {label} string 无效")
    return value


def _validate_elf_path_string_isolation(
    table: bytes,
    entries: Sequence[tuple[int, int]],
    *,
    path_indexes: Sequence[int],
) -> None:
    """RPATH/RUNPATH dynstr 不得与其他 dynamic string 重叠。"""
    path_index_set = set(path_indexes)
    ranges: list[tuple[int, int, int]] = []
    for index, (tag, offset) in enumerate(entries):
        if tag not in _ELF_DYNAMIC_STRING_TAGS:
            continue
        value = _elf_c_string_bytes(table, offset, label=f"DT_{tag:x}")
        ranges.append((index, offset, offset + len(value) + 1))
    for path_index, path_start, path_end in ranges:
        if path_index not in path_index_set:
            continue
        for other_index, other_start, other_end in ranges:
            if other_index == path_index:
                continue
            overlaps = path_start < other_end and other_start < path_end
            same_path_string = (
                other_index in path_index_set
                and other_start == path_start
                and other_end == path_end
            )
            if overlaps and not same_path_string:
                raise StagingError("ELF RPATH/RUNPATH dynstr 与其他字段重叠")


def _plan_elf_search_path_edit(
    handle: BinaryIO,
    *,
    file_size: int,
    object_relative: PurePosixPath,
    environment_root: Path | None = None,
) -> _ElfSearchPathEdit | None:
    """解析一个文件，非 ELF 返回 ``None``，ELF 返回原位编辑计划。"""
    if file_size < 4 or _read_elf_at(handle, 0, 4) != b"\x7fELF":
        return None
    loads, dynamic = _elf_loads_and_dynamic(handle, file_size=file_size)
    if dynamic is None:
        return _ElfSearchPathEdit(0, 0, (), (), frozenset())
    entries, null_index = _elf_dynamic_entries(handle, dynamic)
    active_entries = entries[:null_index]
    path_indexes = [
        index for index, (tag, _value) in enumerate(active_entries) if tag in {15, 29}
    ]
    if len([index for index in path_indexes if active_entries[index][0] == 15]) > 1:
        raise StagingError("ELF DT_RPATH 声明重复")
    if len([index for index in path_indexes if active_entries[index][0] == 29]) > 1:
        raise StagingError("ELF DT_RUNPATH 声明重复")
    if not path_indexes:
        return _ElfSearchPathEdit(*dynamic, entries, (), frozenset())

    table_offset, table_size = _elf_string_table_offset(active_entries, loads)
    table = _read_elf_at(handle, table_offset, table_size)
    _validate_elf_path_string_isolation(
        table,
        active_entries,
        path_indexes=path_indexes,
    )
    replacements_by_offset: dict[int, tuple[bytes, bytes]] = {}
    removed: set[int] = set()
    for index in path_indexes:
        tag, string_offset = active_entries[index]
        label = "DT_RPATH" if tag == 15 else "DT_RUNPATH"
        before = _elf_c_string_bytes(table, string_offset, label=label)
        after = _normalise_elf_search_path_value(
            before.decode("utf-8"),
            object_relative=object_relative,
            environment_root=environment_root,
        ).encode("utf-8")
        if after == before:
            continue
        replacement_offset = table_offset + string_offset
        existing = replacements_by_offset.get(replacement_offset)
        if existing is not None and existing != (before, after):
            raise StagingError("ELF RPATH/RUNPATH 共享字符串归一化冲突")
        replacements_by_offset[replacement_offset] = (before, after)
        if not after:
            removed.add(index)
    return _ElfSearchPathEdit(
        dynamic_offset=dynamic[0],
        dynamic_size=dynamic[1],
        entries=entries,
        replacements=tuple(
            (offset, before, after)
            for offset, (before, after) in sorted(replacements_by_offset.items())
        ),
        removed_entry_indexes=frozenset(removed),
    )


def _apply_elf_search_path_edit(
    handle: BinaryIO,
    edit: _ElfSearchPathEdit,
) -> None:
    """只做不增长的 string 覆盖和 dynamic entry 删除。"""
    try:
        for offset, before, after in edit.replacements:
            if len(after) >= len(before):
                raise StagingError("ELF search path 原位编辑不得增长")
            handle.seek(offset)
            if handle.read(len(before) + 1) != before + b"\0":
                raise StagingError("ELF search path 在编辑前发生变化")
            handle.seek(offset)
            handle.write(after + b"\0" + b"\0" * (len(before) - len(after)))
        if edit.removed_entry_indexes:
            first_null = next(
                index for index, (tag, _value) in enumerate(edit.entries) if tag == 0
            )
            kept = [
                entry
                for index, entry in enumerate(edit.entries[:first_null])
                if index not in edit.removed_entry_indexes
            ]
            packed = b"".join(
                struct.pack(_ELF_DYNAMIC_FORMAT, *entry) for entry in kept
            )
            if len(packed) + struct.calcsize(_ELF_DYNAMIC_FORMAT) > edit.dynamic_size:
                raise StagingError("ELF dynamic table 无法原位收缩")
            packed += b"\0" * (edit.dynamic_size - len(packed))
            handle.seek(edit.dynamic_offset)
            handle.write(packed)
        handle.flush()
        os.fsync(handle.fileno())
    except OSError as exc:
        raise StagingError("无法原位规范化 ELF search path") from exc


def _rewrite_record_file_identities(
    document: _InstalledDistributionRecord,
    changed: frozenset[Path],
) -> None:
    """原子更新发生确定性原位编辑的 RECORD hash/size。"""
    if not changed:
        return
    targets = {entry.target for entry in document.entries}
    if not changed.issubset(targets):
        raise StagingError("ELF RECORD 更新集合不一致")
    rows: list[tuple[str, str, str]] = []
    for entry in document.entries:
        if entry.target not in changed:
            rows.append(entry.row)
            continue
        digest = hashlib.sha256()
        try:
            with entry.target.open("rb") as handle:
                while chunk := handle.read(1 << 20):
                    digest.update(chunk)
            size = entry.target.stat(follow_symlinks=False).st_size
        except OSError as exc:
            raise StagingError("无法更新 ELF RECORD 身份") from exc
        encoded = base64.urlsafe_b64encode(digest.digest()).rstrip(b"=")
        rows.append(
            (
                entry.row[0],
                f"sha256={encoded.decode('ascii')}",
                str(size),
            ),
        )
    _replace_record_rows(document.path, rows)


def _replace_record_rows(
    record_path: Path,
    rows: Sequence[tuple[str, str, str]],
) -> None:
    """以相同 mode 原子替换已完成结构校验的 RECORD。"""
    try:
        record_mode = stat.S_IMODE(record_path.stat(follow_symlinks=False).st_mode)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".RECORD.identity-",
            dir=record_path.parent,
        )
    except OSError as exc:
        raise StagingError("无法准备 ELF RECORD 更新") from exc
    temporary = Path(temporary_name)
    descriptor_open = True
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as handle:
            descriptor_open = False
            csv.writer(handle, lineterminator="\n").writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(record_mode)
        os.replace(temporary, record_path)
    except (OSError, UnicodeError, csv.Error) as exc:
        raise StagingError("无法同步 ELF RECORD 更新") from exc
    finally:
        if descriptor_open:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise StagingError("无法清理 ELF RECORD 临时文件") from exc


def _normalise_control_elf_search_paths(
    control: Path,
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> None:
    """审计全部 ELF，并原位移除空项与宿主 build search path。"""
    records = _installed_distribution_records(control)
    owners = _record_owner_index(records)
    changed_by_record: dict[Path, set[Path]] = {}
    documents = {document.path: document for document in records}
    changed_paths: list[tuple[Path, PurePosixPath]] = []
    for path, relative in _iter_tree_files(
        control,
        control_prefix=PurePosixPath(),
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    ):
        owner = _normalise_one_control_elf(
            path,
            relative=relative,
            environment_root=control,
            owners=owners,
        )
        if owner is None:
            continue
        changed_by_record.setdefault(owner.path, set()).add(path)
        changed_paths.append((path, relative))

    for record_path in sorted(changed_by_record):
        _rewrite_record_file_identities(
            documents[record_path],
            frozenset(changed_by_record[record_path]),
        )
    for path, relative in changed_paths:
        _verify_normalised_elf(
            path,
            relative=relative,
            environment_root=control,
        )


def _normalise_one_control_elf(
    path: Path,
    *,
    relative: PurePosixPath,
    environment_root: Path,
    owners: dict[
        Path,
        list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
    ],
) -> _InstalledDistributionRecord | None:
    """审计并原位规范化一个 ELF，返回需要更新的 RECORD owner。"""
    try:
        path_stat = path.stat(follow_symlinks=False)
        with path.open("rb") as handle:
            edit = _plan_elf_search_path_edit(
                handle,
                file_size=path_stat.st_size,
                object_relative=relative,
                environment_root=environment_root,
            )
    except OSError as exc:
        raise StagingError("无法审计 control ELF") from exc
    if edit is None or not edit.changed:
        return None
    path_owners = owners.get(path, [])
    if len(path_owners) != 1:
        raise StagingError("待规范化 ELF 缺少唯一 RECORD owner")
    document, record_entry = path_owners[0]
    _verify_record_owned_file(path, record_entry, require_hash_and_size=True)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except OSError as exc:
        raise StagingError("无法安全打开待规范化 ELF") from exc
    try:
        with os.fdopen(descriptor, "r+b") as handle:
            current_stat = os.fstat(handle.fileno())
            current_edit = _plan_elf_search_path_edit(
                handle,
                file_size=current_stat.st_size,
                object_relative=relative,
                environment_root=environment_root,
            )
            if current_edit != edit:
                raise StagingError("ELF 在规范化前发生变化")
            _apply_elf_search_path_edit(handle, edit)
    except OSError as exc:
        raise StagingError("无法规范化 control ELF") from exc
    return document


def _verify_normalised_elf(
    path: Path,
    *,
    relative: PurePosixPath,
    environment_root: Path,
) -> None:
    """重新解析已经修改的 ELF，必须不再产生编辑计划。"""
    try:
        path_stat = path.stat(follow_symlinks=False)
        with path.open("rb") as handle:
            final_edit = _plan_elf_search_path_edit(
                handle,
                file_size=path_stat.st_size,
                object_relative=relative,
                environment_root=environment_root,
            )
    except OSError as exc:
        raise StagingError("无法复核规范化 ELF") from exc
    if final_edit is None or final_edit.changed:
        raise StagingError("ELF search path 规范化不完整")


def _forbidden_subtree_files(candidates: Sequence[Path]) -> set[Path]:
    """枚举已完成类型预检的待裁剪普通文件。"""
    physical_files: set[Path] = set()
    for candidate in candidates:
        candidate_files = {
            path
            for path in candidate.rglob("*")
            if path.is_file() and not path.is_symlink()
        }
        if not candidate_files:
            raise StagingError("control 禁止子树为空，无法证明 distribution owner")
        physical_files.update(candidate_files)
    return physical_files


def _plan_record_pruning(
    *,
    candidates: Sequence[Path],
    physical_files: set[Path],
    owners: dict[
        Path,
        list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
    ],
) -> dict[Path, set[Path]]:
    """验证唯一 owner 与内容身份，生成按 RECORD 分组的删除计划。"""
    removals: dict[Path, set[Path]] = {}
    for path in sorted(physical_files):
        path_owners = owners.get(path, [])
        if len(path_owners) != 1:
            raise StagingError("control 禁止子树文件缺少唯一 distribution owner")
        document, entry = path_owners[0]
        _verify_record_owned_file(path, entry)
        removals.setdefault(document.path, set()).add(path)

    for target, target_owners in owners.items():
        selected = _path_is_in_any_subtree(target, candidates)
        inconsistent = target not in physical_files or len(target_owners) != 1
        if selected and inconsistent:
            raise StagingError("distribution RECORD 与 control 禁止子树不一致")
    return removals


def _apply_control_pruning(
    *,
    candidates: Sequence[Path],
    records: Sequence[_InstalledDistributionRecord],
    removals: dict[Path, set[Path]],
) -> None:
    """先同步全部 RECORD，再删除已经完整验证的 subtree。"""
    documents_by_path = {document.path: document for document in records}

    for record_path in sorted(removals):
        _rewrite_record_without_targets(
            documents_by_path[record_path],
            frozenset(removals[record_path]),
        )
    try:
        for candidate in candidates:
            shutil.rmtree(candidate)
    except OSError as exc:
        raise StagingError("无法删除已验证的 control 禁止子树") from exc


def _verify_control_pruning(
    control: Path,
    candidates: Sequence[Path],
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> None:
    """复核物理树和全部 RECORD 都不再引用禁止 subtree。"""
    if _scan_control_tree_before_pruning(
        control,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    ):
        raise StagingError("control 禁止子树裁剪不完整")
    for document in _installed_distribution_records(control):
        if any(
            _path_is_in_any_subtree(entry.target, candidates)
            for entry in document.entries
        ):
            raise StagingError("distribution RECORD 仍引用已裁剪子树")


def _prune_control_forbidden_subtrees(
    control: Path,
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> None:
    """按唯一 RECORD owner 裁剪第三方 wheel 的开发用途目录。"""
    candidates = _scan_control_tree_before_pruning(
        control,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )
    records = _installed_distribution_records(control)
    if not candidates:
        return
    owners = _record_owner_index(records)
    physical_files = _forbidden_subtree_files(candidates)
    removals = _plan_record_pruning(
        candidates=candidates,
        physical_files=physical_files,
        owners=owners,
    )
    _apply_control_pruning(
        candidates=candidates,
        records=records,
        removals=removals,
    )
    _verify_control_pruning(
        control,
        candidates,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )


def _prune_flash_attn_hopper(
    control: Path,
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> None:
    """只裁剪 ``flash-attn 2.8.2`` 安装的顶层 ``hopper`` 开发树。"""
    _scan_control_tree_before_pruning(
        control,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )
    candidates = tuple(
        site_root / "hopper"
        for site_root in _control_site_package_roots(control)
        if (site_root / "hopper").exists()
    )
    if not candidates:
        return
    if len(candidates) != 1:
        raise StagingError("flash-attn hopper 必须只有一个精确安装路径")

    records = _installed_distribution_records(control)
    flash_records = tuple(
        document
        for document in records
        if _FLASH_ATTN_DIST_INFO_PATTERN.fullmatch(document.path.parent.name)
        is not None
    )
    if len(flash_records) != 1:
        raise StagingError("flash-attn hopper 缺少唯一 direct RECORD")
    flash_record = flash_records[0]
    owners = _record_owner_index(records)
    physical_files = _forbidden_subtree_files(candidates)

    for path in sorted(physical_files):
        path_owners = owners.get(path, [])
        if len(path_owners) != 1:
            raise StagingError("flash-attn hopper 文件缺少唯一 RECORD owner")
        document, entry = path_owners[0]
        if document.path != flash_record.path:
            raise StagingError("flash-attn hopper 文件 owner 不属于 flash-attn")
        if not all(entry.row[1:]):
            raise StagingError("flash-attn hopper RECORD 缺少 hash 或 size")
        _verify_record_owned_file(path, entry, require_hash_and_size=True)

    candidate = candidates[0]
    for target, target_owners in owners.items():
        if target.is_relative_to(candidate) and (
            target not in physical_files
            or len(target_owners) != 1
            or target_owners[0][0].path != flash_record.path
        ):
            raise StagingError("flash-attn hopper RECORD 与物理树不一致")

    _apply_control_pruning(
        candidates=candidates,
        records=records,
        removals={flash_record.path: physical_files},
    )
    _verify_control_pruning(
        control,
        candidates,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )


def _control_bin_owner_record(
    entry: Path,
    *,
    owners: dict[
        Path,
        list[tuple[_InstalledDistributionRecord, _InstalledRecordEntry]],
    ],
    control_python_sha256: str,
) -> Path | None:
    """验证单个待删 bin 文件，返回需要同步的 owner RECORD。"""
    path_owners = owners.get(entry, [])
    if path_owners:
        if len(path_owners) != 1:
            raise StagingError("control console script 缺少唯一 owner")
        document, record_entry = path_owners[0]
        _verify_record_owned_file(entry, record_entry)
        return document.path

    if entry.name not in _FIXED_VENV_BIN_FILES:
        raise StagingError("control bin 未登记文件不在 venv 固定集合")
    try:
        entry_stat = entry.stat(follow_symlinks=False)
    except OSError as exc:
        raise StagingError("control venv bin 条目不可访问") from exc
    if not stat.S_ISREG(entry_stat.st_mode):
        raise StagingError("control venv 固定 bin 文件类型异常")
    if entry.name.startswith("python") and _sha256_file(entry) != control_python_sha256:
        raise StagingError("control venv Python 副本内容不一致")
    return None


def _trim_control_bin(control: Path) -> Path:
    """只保留复制的 Python，并同步删除 console script 的 RECORD 行。"""
    bin_root = control / "bin"
    control_python = bin_root / "python"
    if not control_python.is_file() or control_python.is_symlink():
        raise StagingError("control venv 未生成独立普通文件 python")

    records = _installed_distribution_records(control)
    owners = _record_owner_index(records)
    removals: dict[Path, set[Path]] = {}
    entries_to_remove = [
        entry for entry in sorted(bin_root.iterdir()) if entry.name != "python"
    ]
    control_python_sha256 = _sha256_file(control_python)
    for entry in entries_to_remove:
        try:
            entry_stat = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("control venv bin 条目不可访问") from exc
        if stat.S_ISDIR(entry_stat.st_mode):
            raise StagingError("control venv bin 出现非预期目录")
        owner_record = _control_bin_owner_record(
            entry,
            owners=owners,
            control_python_sha256=control_python_sha256,
        )
        if owner_record is not None:
            removals.setdefault(owner_record, set()).add(entry)

    documents_by_path = {document.path: document for document in records}
    for record_path in sorted(removals):
        _rewrite_record_without_targets(
            documents_by_path[record_path],
            frozenset(removals[record_path]),
        )
    try:
        for entry in entries_to_remove:
            entry.unlink()
    except OSError as exc:
        raise StagingError("无法删除已登记 control bin 文件") from exc

    lib64 = control / "lib64"
    if lib64.is_symlink() and os.readlink(lib64) == "lib":
        lib64.unlink()
    return control_python


def _remove_control_bytecode_and_reject_links(
    control: Path,
    records: Sequence[_InstalledDistributionRecord],
) -> None:
    """审计许可证材料后移除目标路径敏感 bytecode，并拒绝其余 symlink。"""
    _verify_distribution_license_materials(records)
    walk = os.walk(control, topdown=False, followlinks=False)
    for directory, directory_names, filenames in walk:
        directory_path = Path(directory)
        for filename in filenames:
            file_path = directory_path / filename
            file_stat = file_path.lstat()
            if stat.S_ISLNK(file_stat.st_mode):
                raise StagingError("control venv 不得包含符号链接")
            if Path(filename).suffix.casefold() in _BYTECODE_SUFFIXES:
                file_path.unlink()
        for directory_name in directory_names:
            child = directory_path / directory_name
            child_stat = child.lstat()
            if stat.S_ISLNK(child_stat.st_mode):
                raise StagingError("control venv 不得包含符号链接")
            if directory_name == "__pycache__":
                shutil.rmtree(child)


def _remove_control_packaging_tools(
    control: Path,
    *,
    preserve_setuptools: bool = False,
) -> None:
    """安装后移除 pip；仅 control 同时移除非运行依赖 setuptools。"""
    site_roots = sorted(control.glob("lib/python*/site-packages"))
    packaging_patterns = ["pip", "pip-*.dist-info"]
    if not preserve_setuptools:
        packaging_patterns.extend(("setuptools", "setuptools-*.dist-info"))
    for site_root in site_roots:
        for pattern in packaging_patterns:
            for candidate in sorted(site_root.glob(pattern)):
                candidate_stat = candidate.lstat()
                if stat.S_ISLNK(candidate_stat.st_mode):
                    raise StagingError("control packaging tool 不得为符号链接")
                if not stat.S_ISDIR(candidate_stat.st_mode):
                    raise StagingError("control packaging tool 路径类型异常")
                shutil.rmtree(candidate)


def _remove_direct_url_records(control: Path) -> None:
    """精确移除直接 dist-info 的 PEP 610 本机来源及其 RECORD 行。"""
    records = _installed_distribution_records(control)
    owners = _record_owner_index(records)
    removals: dict[Path, set[Path]] = {}
    targets: list[Path] = []
    for document in records:
        direct_url = document.path.parent / "direct_url.json"
        try:
            direct_url_stat = direct_url.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise StagingError("distribution direct_url.json 不可访问") from exc
        if not stat.S_ISREG(direct_url_stat.st_mode):
            raise StagingError("distribution direct_url.json 不是普通文件")
        path_owners = owners.get(direct_url, [])
        if len(path_owners) != 1 or path_owners[0][0].path != document.path:
            raise StagingError("distribution direct_url.json 缺少精确 owner")
        _owner, entry = path_owners[0]
        _verify_record_owned_file(direct_url, entry)
        removals.setdefault(document.path, set()).add(direct_url)
        targets.append(direct_url)

    documents_by_path = {document.path: document for document in records}
    for record_path in sorted(removals):
        _rewrite_record_without_targets(
            documents_by_path[record_path],
            frozenset(removals[record_path]),
        )
    try:
        for target in targets:
            target.unlink()
    except OSError as exc:
        raise StagingError("无法删除 distribution direct_url.json") from exc


def _normalise_nvidia_namespace_ownership(control: Path) -> None:
    """把 CUDA wheels 共同声明的空 NVIDIA namespace marker 收口到一个 owner。"""
    records = _installed_distribution_records(control)
    owners = _record_owner_index(records)
    for site_root in _control_site_package_roots(control):
        namespace_init = site_root / "nvidia/__init__.py"
        path_owners = owners.get(namespace_init, [])
        if len(path_owners) <= 1:
            continue
        if any(
            _NVIDIA_CUDA_DIST_INFO_PATTERN.fullmatch(owner.path.parent.name) is None
            for owner, _entry in path_owners
        ):
            raise StagingError("site-packages 文件存在未批准的多 owner")
        identities = {(entry.row[1], entry.row[2]) for _owner, entry in path_owners}
        if len(identities) != 1 or not all(next(iter(identities))):
            raise StagingError("NVIDIA namespace owner 身份不一致")
        for _owner, entry in path_owners:
            _verify_record_owned_file(
                namespace_init,
                entry,
                require_hash_and_size=True,
            )

        canonical_owner = min(
            (owner for owner, _entry in path_owners),
            key=lambda document: document.path.as_posix(),
        )
        for owner, _entry in sorted(
            path_owners,
            key=lambda item: item[0].path.as_posix(),
        ):
            if owner.path != canonical_owner.path:
                _rewrite_record_without_targets(owner, frozenset({namespace_init}))


def _normalise_pyvenv(control: Path) -> None:
    """严格验证固定 base Python，并移除 pyvenv 创建命令路径。"""
    try:
        normalise_control_pyvenv(control / "pyvenv.cfg")
    except RuntimeDependenciesError as exc:
        raise StagingError("control venv 不满足固定 rootfs Python 契约") from exc


def _reject_embedded_staging_path(
    control: Path,
    staging_root: Path,
    *,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
) -> None:
    """扫描控制面文件，拒绝构建临时绝对路径泄漏。"""
    staging_marker = os.fsencode(staging_root)
    for file_path, _ in _iter_tree_files(
        control,
        control_prefix=PurePosixPath(),
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    ):
        try:
            if staging_marker in file_path.read_bytes():
                raise StagingError("control venv 残留 staging 绝对路径")
        except OSError as exc:
            raise StagingError("无法检查 control venv 可重现性") from exc


def _normalise_control_environment(
    control: Path,
    staging_root: Path,
    *,
    environment_relative_path: PurePosixPath,
    preserve_setuptools: bool = False,
    preserved_runtime_subtrees: frozenset[Path] = frozenset(),
    prune_flash_attn_hopper: bool = False,
) -> Path:
    """移除目标路径相关激活脚本/bytecode，并拒绝残留 symlink。"""
    if environment_relative_path not in _PYTHON_ENVIRONMENT_RELATIVE_PATHS:
        raise StagingError("Python 环境 release path 不在 allowlist")
    control_python = _trim_control_bin(control)
    _prune_control_forbidden_subtrees(
        control,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )
    if preserved_runtime_subtrees:
        _prune_paddle_server_numpy_tests(control)
    if prune_flash_attn_hopper:
        _prune_flash_attn_hopper(
            control,
            preserved_runtime_subtrees=preserved_runtime_subtrees,
        )
    if environment_relative_path in {
        PADDLE_CLIENT_RELATIVE_PATH,
        PADDLE_SERVER_RELATIVE_PATH,
    }:
        _prune_paddle_pycryptodome_selftests(
            control,
            environment_relative_path=environment_relative_path,
        )
    _prune_release_development_artifacts(control)
    records = _installed_distribution_records(control)
    _remove_control_bytecode_and_reject_links(control, records)
    _remove_control_packaging_tools(
        control,
        preserve_setuptools=preserve_setuptools,
    )
    _remove_direct_url_records(control)
    _normalise_nvidia_namespace_ownership(control)
    _normalise_control_elf_search_paths(
        control,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )
    _normalise_pyvenv(control)
    _verify_control_distribution_files(
        control,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )
    _reject_embedded_staging_path(
        control,
        staging_root,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    )
    return control_python


def _verify_paddle_environment_runtime(
    python: Path,
    *,
    wheels: Sequence[WheelMetadata],
    environment: str,
) -> None:
    """在裁剪后隔离导入角色模块，并精确比对全部 installed metadata。"""
    modules_by_environment = {
        "client": ("lxml", "markdown_it", "paddle", "paddleocr", "paddlex"),
        "server": (
            "flash_attn",
            "numpy.testing",
            "paddlex",
            "torch",
            "vllm",
            "vllm.entrypoints.openai.api_server",
            "xformers",
        ),
    }
    role_probe_by_environment = {
        "client": (
            "from markdown_it import MarkdownIt;"
            "from markdown_it.rules_block.fence import make_fence_rule;"
            "assert callable(make_fence_rule("
            "markers=('$',),min_markers=2,exact_match=True));"
            "parser=MarkdownIt('commonmark').enable('table');"
            "image='![](images/1.jpg)';"
            "assert parser.render(image+' `'+image+'`').count('<img ')==1;"
            "from paddleocr import PaddleOCR,PPStructureV3,PaddleOCRVL;"
            "from paddlex.inference import load_pipeline_config;"
            "from paddlex.utils.deps import is_extra_available;"
            "pipeline_classes=(PaddleOCR,PPStructureV3,PaddleOCRVL);"
            "assert all(isinstance(item,type) for item in pipeline_classes);"
            "assert all(is_extra_available(name) for name in "
            "('ocr','ocr-core','genai-client'));"
            "config_names=('OCR','PP-StructureV3','PaddleOCR-VL-1.6');"
            "configs=[load_pipeline_config(name) for name in config_names];"
            "assert [item['pipeline_name'] for item in configs] == "
            "list(config_names);"
        ),
        "server": (
            "from flash_attn import flash_attn_func,flash_attn_varlen_func;"
            "from paddlex.utils.deps import is_dep_available,"
            "is_genai_engine_plugin_available;"
            "genai_server=importlib.import_module("
            "'paddlex.inference.genai.server');"
            "assert callable(flash_attn_func);"
            "assert callable(flash_attn_varlen_func);"
            "assert callable(genai_server.get_arg_parser);"
            "assert is_dep_available('xformers');"
            "assert is_dep_available('flash-attn');"
            "assert is_genai_engine_plugin_available('vllm-server');"
        ),
    }
    try:
        modules = modules_by_environment[environment]
        role_probe = role_probe_by_environment[environment]
    except KeyError as exc:
        raise StagingError("未知 Paddle runtime 环境") from exc
    expected = {
        wheel.normalized_name: wheel.version
        for wheel in sorted(wheels, key=lambda item: item.normalized_name)
    }
    probe = (
        "import importlib,json,re,sys,sysconfig;"
        "from importlib import metadata;"
        "expected=json.loads(sys.argv[1]);"
        "modules=json.loads(sys.argv[2]);"
        "[importlib.import_module(name) for name in modules];"
        f"{role_probe}"
        "roots=sorted({sysconfig.get_path('purelib'),"
        "sysconfig.get_path('platlib')});"
        "installed={re.sub(r'[-_.]+','-',dist.metadata['Name']).lower():"
        "dist.version for dist in metadata.distributions(path=roots)};"
        "assert installed == expected"
    )
    _run_checked(
        (
            str(python),
            "-B",
            "-I",
            "-c",
            probe,
            json.dumps(expected, ensure_ascii=True, sort_keys=True),
            json.dumps(modules, ensure_ascii=True),
        ),
        cwd=python.parent.parent,
    )


def _create_python_environment(
    *,
    prefix: Path,
    relative_path: PurePosixPath,
    python_executable: Path,
    wheels: Sequence[WheelMetadata],
) -> Path:
    """以离线 wheel 在 prefix 固定路径创建并审计隔离 Python 环境。"""
    if relative_path not in _PYTHON_ENVIRONMENT_RELATIVE_PATHS:
        raise StagingError("Python 环境 release path 不在 allowlist")
    control = prefix / relative_path.as_posix()
    _run_checked(
        (
            str(python_executable),
            "-I",
            "-m",
            "venv",
            "--copies",
            str(control),
        ),
        cwd=prefix,
    )
    control_python = control / "bin/python"
    python_identity = _control_python_identity(control_python)
    install_args = (
        str(control_python),
        "-I",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--no-index",
        "--no-deps",
        "--no-compile",
        *(str(wheel.source_path) for wheel in wheels),
    )
    _run_checked(install_args, cwd=prefix)
    _verify_control_python_identity(control_python, python_identity)
    installed_records = _installed_distribution_records(control)
    _reject_distribution_owned_fixed_venv_bin(control, installed_records)
    _run_checked(
        (str(control_python), "-I", "-m", "pip", "--isolated", "check"),
        cwd=prefix,
    )
    preserved_runtime_subtrees = (
        _paddle_server_runtime_subtrees(control)
        if relative_path == PADDLE_SERVER_RELATIVE_PATH
        else frozenset()
    )
    control_python = _normalise_control_environment(
        control,
        prefix,
        environment_relative_path=relative_path,
        preserve_setuptools=relative_path != CONTROL_RELATIVE_PATH,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
        prune_flash_attn_hopper=relative_path == PADDLE_SERVER_RELATIVE_PATH,
    )
    if relative_path != CONTROL_RELATIVE_PATH:
        _verify_paddle_environment_runtime(
            control_python,
            wheels=wheels,
            environment=(
                "client" if relative_path == PADDLE_CLIENT_RELATIVE_PATH else "server"
            ),
        )
    return control_python


def _create_control_environment(
    *,
    prefix: Path,
    python_executable: Path,
    wheels: Sequence[WheelMetadata],
) -> Path:
    """兼容既有调用，在固定 control release path 创建控制面环境。"""
    return _create_python_environment(
        prefix=prefix,
        relative_path=CONTROL_RELATIVE_PATH,
        python_executable=python_executable,
        wheels=wheels,
    )


def _frontend_lock_details(
    path: Path,
    expected_version: str,
) -> RuntimeFrontendDependencies:
    """读取 package-lock 的稳定身份，不复制 node_modules。"""
    try:
        parsed = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StagingError("frontend package-lock 无效") from exc
    if not isinstance(parsed, dict):
        raise StagingError("frontend package-lock 根必须是对象")
    lock = cast(dict[str, object], parsed)
    lockfile_version = lock.get("lockfileVersion")
    packages = lock.get("packages")
    if not isinstance(lockfile_version, int) or not isinstance(packages, dict):
        raise StagingError("frontend package-lock 缺少 lockfileVersion/packages")
    root_package = cast(dict[object, object], packages).get("")
    if not isinstance(root_package, dict):
        raise StagingError("frontend package-lock 缺少根 package")
    lock_version = cast(dict[object, object], root_package).get("version")
    if lock_version != expected_version:
        raise StagingError("frontend version 与 package-lock 不一致")
    return RuntimeFrontendDependencies(
        version=expected_version,
        lockfile_version=lockfile_version,
        package_count=len(packages),
        package_lock_sha256=_sha256_file(path),
        node_runtime_required=False,
    )


def _write_json(path: Path, payload: dict[str, object]) -> None:
    """在私有临时 staging tree 内稳定写 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    try:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        path.chmod(0o644)
    except OSError as exc:
        raise StagingError("无法写入 staging JSON") from exc


def _projected_paddle_model_tree(source: Path) -> tuple[str, int, int]:
    """计算精确排除发行开发元数据后的模型交付树身份。"""
    rows: list[tuple[bytes, bytes, int]] = []
    for path, relative in _iter_tree_files(source):
        if relative.name in _MODEL_EXCLUDED_DEVELOPMENT_FILES:
            continue
        path_stat = path.stat(follow_symlinks=False)
        relative_bytes = relative.as_posix().encode("utf-8")
        row = (
            relative_bytes
            + b"\0"
            + b"0644"
            + b"\0"
            + str(path_stat.st_size).encode("ascii")
            + b"\0"
            + _sha256_file(path).encode("ascii")
            + b"\n"
        )
        rows.append((relative_bytes, row, path_stat.st_size))
    if not rows:
        raise StagingError("Paddle 模型交付投影不能为空")
    rows.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for _relative, row, _size in rows:
        digest.update(row)
    return digest.hexdigest(), len(rows), sum(item[2] for item in rows)


def _copy_paddle_model_tree(source: Path, target: Path) -> tuple[str, ...]:
    """把模型复制为固定 release tree，并精确排除开发元数据。"""
    try:
        target.mkdir(parents=True, mode=0o755)
    except OSError as exc:
        raise StagingError("无法创建 Paddle 模型目标目录") from exc

    pending = [(source, target, PurePosixPath())]
    excluded: list[str] = []
    while pending:
        source_dir, target_dir, relative_dir = pending.pop()
        try:
            children = sorted(os.scandir(source_dir), key=lambda item: item.name)
        except OSError as exc:
            raise StagingError("无法遍历 Paddle 模型 source tree") from exc
        for child in reversed(children):
            _copy_paddle_model_entry(
                child,
                target_dir=target_dir,
                relative_dir=relative_dir,
                pending=pending,
                excluded=excluded,
            )
    return tuple(sorted(excluded))


def _copy_paddle_model_entry(
    child: os.DirEntry[str],
    *,
    target_dir: Path,
    relative_dir: PurePosixPath,
    pending: list[tuple[Path, Path, PurePosixPath]],
    excluded: list[str],
) -> None:
    """复制或精确排除一个模型 source 条目。"""
    source_path = Path(child.path)
    target_path = target_dir / child.name
    relative = relative_dir / child.name
    try:
        child_stat = child.stat(follow_symlinks=False)
    except OSError as exc:
        raise StagingError("Paddle 模型 source 文件不可访问") from exc
    if stat.S_ISDIR(child_stat.st_mode):
        if child.name in _MODEL_EXCLUDED_DEVELOPMENT_FILES:
            raise StagingError("Paddle 模型开发元数据必须是普通文件")
        try:
            target_path.mkdir(mode=0o755)
        except OSError as exc:
            raise StagingError("无法创建 Paddle 模型子目录") from exc
        pending.append((source_path, target_path, relative))
        return
    if not stat.S_ISREG(child_stat.st_mode):
        raise StagingError("Paddle 模型 source 只能包含普通文件和目录")
    if child.name in _MODEL_EXCLUDED_DEVELOPMENT_FILES:
        excluded.append(relative.as_posix())
        return
    _copy_regular_file(source_path, target_path)


def _copy_paddle_models(
    prefix: Path,
    models: Sequence[PaddleModelSource],
) -> tuple[PaddleModelArtifact, ...]:
    """复制八个模型并闭合 source 稳定性与 release tree 摘要。"""
    artifacts: list[PaddleModelArtifact] = []
    for model in models:
        try:
            before = compute_model_tree(model.path)
            projected = _projected_paddle_model_tree(model.path)
            relative = PADDLE_MODELS_RELATIVE_ROOT / model.key
            target = prefix / relative.as_posix()
            _copy_paddle_model_tree(model.path, target)
            after = compute_model_tree(model.path)
            packaged = compute_model_tree(target)
        except PaddleProfileError as exc:
            raise StagingError("Paddle 模型 tree 校验失败") from exc
        packaged_identity = (
            packaged.digest,
            packaged.file_count,
            packaged.total_bytes,
        )
        if before != after or packaged_identity != projected:
            raise StagingError(
                "Paddle 模型 source 在构建期间变化或权限未规范化",
            )
        artifacts.append(
            PaddleModelArtifact(
                key=model.key,
                id=model.id,
                revision=model.revision,
                path=relative.as_posix(),
                digest_algorithm=MODEL_TREE_DIGEST_ALGORITHM,
                digest=packaged.digest,
                file_count=packaged.file_count,
                total_bytes=packaged.total_bytes,
            ),
        )
    return tuple(artifacts)


def _paddle_wheel_artifacts(
    wheels: Sequence[WheelMetadata],
) -> tuple[PaddleWheelArtifact, ...]:
    """在安装后重新绑定输入 wheel 的字节身份。"""
    artifacts: list[PaddleWheelArtifact] = []
    for wheel in wheels:
        try:
            wheel_stat = wheel.source_path.stat(follow_symlinks=False)
        except OSError as exc:
            raise StagingError("Paddle wheel 在构建期间不可访问") from exc
        if (
            not stat.S_ISREG(wheel_stat.st_mode)
            or _sha256_file(wheel.source_path) != wheel.sha256
        ):
            raise StagingError("Paddle wheel 在构建期间发生变化")
        artifacts.append(
            PaddleWheelArtifact(
                filename=wheel.filename,
                name=wheel.name,
                version=wheel.version,
                sha256=wheel.sha256,
                size=wheel_stat.st_size,
            ),
        )
    return tuple(
        sorted(
            artifacts,
            key=lambda item: (
                _normalise_distribution_name(item.name),
                item.version,
                item.filename,
            ),
        ),
    )


def _role_for_path(relative: PurePosixPath) -> str:
    """按固定目录给 allowlist 文件分配角色。"""
    relative_text = relative.as_posix()
    if relative == WRAPPER_RELATIVE_PATH:
        return "entrypoint"
    if relative == PADDLE_SERVER_BOOTSTRAP_RELATIVE_PATH:
        return "server-bootstrap"
    directory_roles = (
        (CONTROL_RELATIVE_PATH, "control-runtime"),
        (PADDLE_CLIENT_RELATIVE_PATH, "paddle-client-runtime"),
        (PADDLE_SERVER_RELATIVE_PATH, "paddle-server-runtime"),
        (LIBEXEC_RELATIVE_PATH, "worker"),
        (FRONTEND_RELATIVE_PATH, "frontend"),
        (CONFIG_RELATIVE_PATH, "config"),
        (PADDLE_MODELS_RELATIVE_ROOT, "paddle-model"),
    )
    for directory, role in directory_roles:
        if relative_text.startswith(f"{directory.as_posix()}/"):
            return role
    if relative == PADDLE_PROFILE_RELATIVE_PATH:
        return "paddle-profile"
    if relative == DEPENDENCIES_RELATIVE_PATH:
        return "metadata"
    raise StagingError("staging 产物出现未分类文件")


def _manifest_file_records(prefix: Path) -> tuple[FileRecord, ...]:
    """枚举 manifest 自身之外的完整普通文件 allowlist。"""
    records: list[FileRecord] = []
    preserved_runtime_subtrees = _paddle_server_runtime_subtrees(
        prefix / PADDLE_SERVER_RELATIVE_PATH.as_posix(),
    )
    for path, relative in _iter_tree_files(
        prefix,
        control_prefix=CONTROL_RELATIVE_PATH,
        preserved_runtime_subtrees=preserved_runtime_subtrees,
    ):
        if relative == MANIFEST_RELATIVE_PATH:
            continue
        path_stat = path.stat(follow_symlinks=False)
        records.append(
            FileRecord(
                path=relative.as_posix(),
                sha256=_sha256_file(path),
                size=path_stat.st_size,
                mode=stat.S_IMODE(path_stat.st_mode),
                role=_role_for_path(relative),
            ),
        )
    return tuple(sorted(records, key=lambda record: record.path))


def _tree_digest(root: Path) -> str:
    """按相对路径、大小与内容 hash 生成 sha256-tree-v1 摘要。"""
    canonical = bytearray()
    for path, relative in _iter_tree_files(root):
        path_stat = path.stat(follow_symlinks=False)
        canonical.extend(relative.as_posix().encode("utf-8"))
        canonical.extend(b"\0")
        canonical.extend(str(path_stat.st_size).encode("ascii"))
        canonical.extend(b"\0")
        canonical.extend(_sha256_file(path).encode("ascii"))
        canonical.extend(b"\n")
    return hashlib.sha256(canonical).hexdigest()


def _write_wrapper(prefix: Path) -> None:
    """生成不依赖 cwd/PYTHONPATH/Conda 的前台入口。"""
    wrapper = prefix / WRAPPER_RELATIVE_PATH.as_posix()
    wrapper.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    payload = """#!/bin/sh
set -eu
runtime_bin_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"
runtime_prefix="$(CDPATH= cd -- "${runtime_bin_dir}/.." && pwd -P)"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONNOUSERSITE=1
export LITELLM_LOCAL_MODEL_COST_MAP=True
export DOCRESTORE_RUNTIME_WRAPPER=1
unset CONDA_DEFAULT_ENV CONDA_PREFIX PYTHONHOME PYTHONPATH VIRTUAL_ENV
unset LD_AUDIT LD_LIBRARY_PATH LD_PRELOAD
exec "${runtime_prefix}/runtime/control/bin/python" -B -I \\
  -m docrestore.runtime.host --prefix "${runtime_prefix}" "$@"
"""
    try:
        wrapper.write_text(payload, encoding="utf-8")
        wrapper.chmod(0o755)
    except OSError as exc:
        raise StagingError("无法写入 runtime-host wrapper") from exc


def _copy_workers_and_configs(
    *,
    prefix: Path,
    paddle_worker: Path,
    configs: Sequence[Path],
) -> None:
    """只复制调用方显式列出的 worker 与配置。"""
    libexec = prefix / LIBEXEC_RELATIVE_PATH.as_posix()
    _copy_regular_file(paddle_worker, libexec / "paddle_ocr_worker.py")

    config_root = prefix / CONFIG_RELATIVE_PATH.as_posix()
    seen_names: set[str] = set()
    for config in sorted(configs, key=lambda item: item.name):
        if config.suffix.lower() not in _CONFIG_SUFFIXES:
            raise StagingError("显式 runtime config 后缀不在 allowlist")
        if any(ord(character) < 32 for character in config.name):
            raise StagingError("显式 runtime config 文件名含控制字符")
        if config.name in seen_names:
            raise StagingError("显式 runtime config 目标文件名冲突")
        seen_names.add(config.name)
        _copy_regular_file(config, config_root / config.name)


def _copy_paddle_server_bootstrap(prefix: Path) -> None:
    """从已校验 control wheel 安装树复制独立 server bootstrap。"""
    control = prefix / CONTROL_RELATIVE_PATH.as_posix()
    candidates = tuple(
        site_root / _PADDLE_SERVER_BOOTSTRAP_PACKAGE_PATH.as_posix()
        for site_root in _control_site_package_roots(control)
        if (site_root / _PADDLE_SERVER_BOOTSTRAP_PACKAGE_PATH.as_posix()).exists()
    )
    if len(candidates) != 1:
        raise StagingError("control runtime 缺少唯一 Paddle server bootstrap")
    source = candidates[0]
    owners = _record_owner_index(_installed_distribution_records(control))
    source_owners = owners.get(source, [])
    if len(source_owners) != 1:
        raise StagingError("Paddle server bootstrap 缺少唯一 RECORD owner")
    document, entry = source_owners[0]
    if _DOCRESTORE_DIST_INFO_PATTERN.fullmatch(document.path.parent.name) is None:
        raise StagingError("Paddle server bootstrap owner 不是 docrestore")
    _verify_record_owned_file(source, entry, require_hash_and_size=True)
    _copy_regular_file(
        source,
        prefix / PADDLE_SERVER_BOOTSTRAP_RELATIVE_PATH.as_posix(),
    )


def _read_unique_wheel_set(
    source_root: Path,
    wheels: Sequence[Path],
    *,
    label: str,
) -> tuple[WheelMetadata, ...]:
    """读取非空离线 wheel 集合，并拒绝重复 distribution。"""
    if not wheels:
        raise StagingError(f"{label}至少需要一个离线 wheel")
    wheel_paths = tuple(
        _require_source_file(source_root, wheel, f"{label} wheel:{wheel.name}")
        for wheel in wheels
    )
    wheel_metadata = tuple(
        sorted(
            (_read_wheel_metadata(path) for path in wheel_paths),
            key=lambda item: (item.normalized_name, item.version, item.filename),
        ),
    )
    names = [wheel.normalized_name for wheel in wheel_metadata]
    if len(names) != len(set(names)):
        raise StagingError(f"{label}离线 wheel 中存在重复 distribution")
    return wheel_metadata


def _validated_wheels(
    source_root: Path,
    spec: StagingSpec,
) -> tuple[WheelMetadata, ...]:
    """校验 control 离线 wheel 集合和唯一 DocRestore runtime wheel。"""
    wheel_metadata = _read_unique_wheel_set(
        source_root,
        spec.wheels,
        label="control runtime ",
    )
    names = [wheel.normalized_name for wheel in wheel_metadata]
    if {"pip", "setuptools"}.intersection(names):
        raise StagingError("control runtime 不得交付 pip/setuptools wheel")
    project_wheels = [
        wheel for wheel in wheel_metadata if wheel.normalized_name == "docrestore"
    ]
    if len(project_wheels) != 1:
        raise StagingError("离线 wheel 必须包含且只包含一个 docrestore")
    if project_wheels[0].version != spec.core_version:
        raise StagingError("docrestore wheel 版本与 core_version 不一致")
    if "docrestore/runtime/host.py" not in project_wheels[0].members:
        raise StagingError("docrestore wheel 缺少 production runtime host")
    for module in (
        "canvas/preprocess", "canvas/paddle_worker", "canvas/private_cli",
        "canvas/audit", "source_formats",
    ):
        if f"docrestore/{module}.py" not in project_wheels[0].members:
            raise StagingError(f"docrestore wheel 缺少文档画布组件 {module}")
    return wheel_metadata


def _require_exactly_one_distribution_family(
    names: frozenset[str],
    family: frozenset[str],
    *,
    label: str,
) -> None:
    """要求互斥 distribution family 恰好命中一个成员。"""
    if len(names.intersection(family)) != 1:
        raise StagingError(f"{label}必须且只能包含一个 distribution")


def _validate_paddle_runtime_wheels(
    source_root: Path,
    wheels: Sequence[Path],
    *,
    environment: str,
) -> tuple[WheelMetadata, ...]:
    """验证 Paddle client/server 各自固定的依赖角色与冲突边界。"""
    metadata = _read_unique_wheel_set(
        source_root,
        wheels,
        label=f"Paddle {environment} runtime ",
    )
    names = frozenset(wheel.normalized_name for wheel in metadata)
    if "pip" in names:
        raise StagingError(f"Paddle {environment} runtime 不得交付 pip wheel")
    opencv = names.intersection(_OPENCV_DISTRIBUTIONS)
    if len(opencv) > 1:
        raise StagingError(
            f"Paddle {environment} runtime 不得包含多个 OpenCV distribution",
        )

    if environment == "client":
        _require_exactly_one_distribution_family(
            names,
            frozenset({"paddlepaddle", "paddlepaddle-gpu"}),
            label="Paddle client runtime 的 PaddlePaddle family",
        )
        missing = {"paddleocr", "paddlex", "lxml", "markdown-it-py"}.difference(names)
        if missing:
            raise StagingError("Paddle client runtime 缺少必须 distribution")
        if "opencv-python-headless" in names:
            raise StagingError(
                "Paddle client runtime 禁止 opencv-python-headless",
            )
        return metadata

    if environment != "server":
        raise StagingError("未知 Paddle runtime 环境")
    missing = set(PADDLE_SERVER_REQUIRED_DISTRIBUTIONS.difference(names))
    if missing:
        raise StagingError("Paddle server runtime 缺少必须 distribution")
    forbidden = {
        "opencv-contrib-python",
        "paddleocr",
        "paddlepaddle",
        "paddlepaddle-gpu",
    }.intersection(names)
    if forbidden:
        raise StagingError("Paddle server runtime 包含禁止 distribution")
    return metadata


def _validated_paddle_models(
    source_root: Path,
    spec: StagingSpec,
) -> tuple[PaddleModelSource, ...]:
    """校验完整、稳定且全部位于 source root 的八个模型输入。"""
    models = tuple(sorted(spec.paddle_models, key=lambda item: item.key))
    keys = tuple(model.key for model in models)
    if keys != PADDLE_ARTIFACT_KEYS:
        raise StagingError("Paddle 模型输入必须完整且按固定 key 唯一声明")
    identities: set[tuple[str, str]] = set()
    resolved: list[PaddleModelSource] = []
    for model in models:
        _require_safe_label(model.key, "Paddle model key")
        _require_safe_label(model.id, "Paddle model id")
        _require_safe_label(model.revision, "Paddle model revision")
        if model.id != PADDLE_ARTIFACT_IDS[model.key]:
            raise StagingError("Paddle model key 与固定模型 ID 不一致")
        if model.revision != PADDLE_ARTIFACT_REVISIONS[model.key]:
            raise StagingError("Paddle model key 与固定 revision 不一致")
        identity = (model.id, model.revision)
        if identity in identities:
            raise StagingError("Paddle 模型上游身份重复")
        identities.add(identity)
        source = _require_source_directory(
            source_root,
            model.path,
            f"Paddle model:{model.key}",
        )
        try:
            compute_model_tree(source)
            verify_paddle_model_content(model.key, source)
        except PaddleProfileError as exc:
            raise StagingError("Paddle 模型 source tree 无效") from exc
        resolved.append(
            PaddleModelSource(
                key=model.key,
                id=model.id,
                revision=model.revision,
                path=source,
            ),
        )
    return tuple(resolved)


def _validated_inputs(spec: StagingSpec) -> _ResolvedStagingInputs:
    """解析全部来源和目标，任何复制前完成边界校验。"""
    if platform.system() != "Linux":
        raise StagingError("runtime prefix builder 仅支持 Linux")
    source_root = _require_source_root(spec.source_root)
    target = _validate_target(spec.target)
    if not spec.configs:
        raise StagingError("至少需要一个显式 runtime config")
    _require_fixed_paddle_profile_identity(
        spec.paddle_profile_id,
        spec.paddle_profile_revision,
    )
    _require_safe_label(spec.paddle_server_model_name, "paddle_server_model_name")
    _require_safe_label(
        spec.paddle_server_pipeline_version,
        "paddle_server_pipeline_version",
    )
    if (
        spec.paddle_server_model_name != PADDLE_VL_SERVER_MODEL_NAME
        or spec.paddle_server_pipeline_version != PADDLE_VL_PIPELINE_VERSION
    ):
        raise StagingError("Paddle VL 模型与 pipeline version 不一致")
    backend_config_name = spec.paddle_server_backend_config_name
    if Path(backend_config_name).name != backend_config_name or Path(
        backend_config_name
    ).suffix.lower() not in {".json", ".yaml", ".yml"}:
        raise StagingError("Paddle backend config 必须是安全 JSON/YAML basename")
    wheel_metadata = _validated_wheels(source_root, spec)
    paddle_client_wheels = _validate_paddle_runtime_wheels(
        source_root,
        spec.paddle_client_wheels,
        environment="client",
    )
    paddle_server_wheels = _validate_paddle_runtime_wheels(
        source_root,
        spec.paddle_server_wheels,
        environment="server",
    )
    paddle_models = _validated_paddle_models(source_root, spec)
    vl_recognition = next(
        model for model in paddle_models if model.key == "vl-recognition"
    )
    if vl_recognition.id != PADDLE_VL_ARTIFACT_ID:
        raise StagingError("Paddle VL artifact 与 server 模型不一致")

    frontend = _require_source_directory(
        source_root,
        spec.frontend_dist,
        "frontend dist",
    )
    frontend_lock = _require_source_file(
        source_root,
        spec.frontend_lock,
        "frontend package-lock",
    )
    paddle = _require_source_file(source_root, spec.paddle_worker, "Paddle worker")
    configs = tuple(
        _require_source_file(source_root, config, f"runtime config:{config.name}")
        for config in spec.configs
    )
    if backend_config_name not in {config.name for config in configs}:
        raise StagingError("Paddle backend config 未包含在显式 config 输入")

    expected_python = Path(GUEST_PYTHON_EXECUTABLE)
    if spec.python_executable != expected_python:
        raise StagingError("Python builder interpreter 必须固定为 /usr/bin/python3.12")
    _reject_symlink_chain(expected_python, label="Python builder interpreter")
    try:
        python_stat = expected_python.stat(follow_symlinks=False)
    except OSError as exc:
        raise StagingError("固定 Python builder interpreter 不可访问") from exc
    if not stat.S_ISREG(python_stat.st_mode) or not os.access(
        expected_python,
        os.X_OK,
    ):
        raise StagingError("固定 Python builder interpreter 不可执行")
    python_executable = expected_python

    sources = [
        *(wheel.source_path for wheel in wheel_metadata),
        *(wheel.source_path for wheel in paddle_client_wheels),
        *(wheel.source_path for wheel in paddle_server_wheels),
        *(model.path for model in paddle_models),
        frontend,
        frontend_lock,
        paddle,
        *configs,
    ]
    _validate_disjoint_target(target, sources)
    return _ResolvedStagingInputs(
        target=target,
        wheels=wheel_metadata,
        paddle_client_wheels=paddle_client_wheels,
        paddle_server_wheels=paddle_server_wheels,
        paddle_models=paddle_models,
        frontend=frontend,
        frontend_lock=frontend_lock,
        paddle_worker=paddle,
        configs=configs,
        python_executable=python_executable,
    )


def _finalise_target(staging: Path, target: Path) -> None:
    """把完整私有 staging tree 原子放到不存在或空目录目标。"""
    try:
        # Linux rename 可以原子替换空目录。不得先 rmdir：若随后 replace 失败，
        # 调用方显式提供的空 target 也必须原样保留。
        os.replace(staging, target)
    except OSError as exc:
        raise StagingError("无法原子完成 runtime prefix") from exc


def _cleanup_wheel_snapshot(snapshot_root: Path) -> None:
    """删除私有 wheel 快照，并确认目录在发布前确实消失。"""
    try:
        shutil.rmtree(snapshot_root)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise StagingError("无法清理私有 wheel 快照") from exc
    try:
        snapshot_root.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise StagingError("无法确认私有 wheel 快照已清理") from exc
    raise StagingError("私有 wheel 快照清理后仍然存在")


def _publish_runtime_prefix(
    staging: Path,
    target: Path,
    snapshot_root: Path,
) -> None:
    """先确认快照消失，再原子提交完整 runtime prefix。"""
    _cleanup_wheel_snapshot(snapshot_root)
    _finalise_target(staging, target)


def _verify_staged_runtime(prefix: Path) -> None:
    """从空 cwd/清洁环境实际执行交付 wrapper 的完整离线校验。"""
    wrapper = prefix / WRAPPER_RELATIVE_PATH.as_posix()
    environment = {
        "LC_ALL": "C",
        "PATH": "/usr/bin:/bin",
    }
    try:
        with tempfile.TemporaryDirectory(
            prefix=".runtime-self-verify-",
            dir=prefix.parent,
        ) as empty_cwd:
            result = subprocess.run(  # noqa: S603 - 固定 prefix 内已校验 wrapper
                (str(wrapper), "--verify-install", "--json"),
                cwd=empty_cwd,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
            )
            if tuple(Path(empty_cwd).iterdir()):
                raise StagingError("runtime-host 安装自检污染调用者 cwd")
    except OSError as exc:
        raise StagingError("无法执行 runtime-host 安装自检") from exc
    try:
        payload = cast(object, json.loads(result.stdout))
    except json.JSONDecodeError as exc:
        raise StagingError("runtime-host 安装自检输出无效") from exc
    if (
        result.returncode != 0
        or result.stderr
        or not isinstance(payload, dict)
        or payload.get("status") != "verified"
        or payload.get("code") != "RUNTIME_INSTALL_VALID"
    ):
        raise StagingError("runtime-host 安装自检失败")


def build_runtime_prefix(spec: StagingSpec) -> StagingResult:
    """构建严格 allowlist、离线且无 symlink 的 Linux prefix，不冻结权限。"""
    _require_safe_label(spec.runtime_version, "runtime_version")
    _require_safe_label(spec.core_version, "core_version")
    _require_safe_label(spec.frontend_version, "frontend_version")
    _require_safe_label(spec.source_revision, "source_revision")
    _require_safe_label(spec.build_id, "build_id")
    if spec.runtime_version != spec.core_version:
        raise StagingError("runtime_version 必须与 core_version 完全一致")
    inputs = _validated_inputs(spec)
    target = inputs.target

    _frontend_lock_details(inputs.frontend_lock, spec.frontend_version)
    snapshot_root = Path(
        tempfile.mkdtemp(
            prefix=f".{target.name}.wheel-snapshots-",
            dir=target.parent,
        ),
    )
    staging: Path | None = None
    published = False
    try:
        snapshot_root.chmod(0o700)
        control_wheels = _snapshot_wheel_set(
            inputs.wheels,
            snapshot_root,
            "control",
        )
        paddle_client_wheels = _snapshot_wheel_set(
            inputs.paddle_client_wheels,
            snapshot_root,
            "paddle-client",
        )
        paddle_server_wheels = _snapshot_wheel_set(
            inputs.paddle_server_wheels,
            snapshot_root,
            "paddle-server",
        )
        staging = Path(
            tempfile.mkdtemp(
                prefix=f".{target.name}.staging-",
                dir=target.parent,
            ),
        )
        _write_wrapper(staging)
        _copy_workers_and_configs(
            prefix=staging,
            paddle_worker=inputs.paddle_worker,
            configs=inputs.configs,
        )
        excluded_sourcemaps = _copy_frontend(
            inputs.frontend,
            staging / FRONTEND_RELATIVE_PATH.as_posix(),
        )
        control_python = _create_control_environment(
            prefix=staging,
            python_executable=inputs.python_executable,
            wheels=control_wheels,
        )
        _copy_paddle_server_bootstrap(staging)
        _create_python_environment(
            prefix=staging,
            relative_path=PADDLE_CLIENT_RELATIVE_PATH,
            python_executable=inputs.python_executable,
            wheels=paddle_client_wheels,
        )
        _create_python_environment(
            prefix=staging,
            relative_path=PADDLE_SERVER_RELATIVE_PATH,
            python_executable=inputs.python_executable,
            wheels=paddle_server_wheels,
        )
        paddle_artifacts = _copy_paddle_models(staging, inputs.paddle_models)
        client_wheels = _paddle_wheel_artifacts(paddle_client_wheels)
        server_wheels = _paddle_wheel_artifacts(paddle_server_wheels)
        try:
            paddle_profile_payload = build_paddle_profile_payload(
                profile_id=spec.paddle_profile_id,
                profile_revision=spec.paddle_profile_revision,
                client_wheels=client_wheels,
                server_wheels=server_wheels,
                artifacts=paddle_artifacts,
                server_backend_config=(
                    CONFIG_RELATIVE_PATH / spec.paddle_server_backend_config_name
                ).as_posix(),
                server_model_name=spec.paddle_server_model_name,
                server_pipeline_version=(spec.paddle_server_pipeline_version),
            )
        except PaddleProfileError as exc:
            raise StagingError("无法构造 Paddle runtime profile") from exc
        paddle_profile_path = staging / PADDLE_PROFILE_RELATIVE_PATH.as_posix()
        _write_json(paddle_profile_path, paddle_profile_payload)
        paddle_profile_digest = _sha256_file(paddle_profile_path)
        frontend_details = _frontend_lock_details(
            inputs.frontend_lock,
            spec.frontend_version,
        )
        wheel_dependencies = tuple(
            RuntimeWheelDependency(
                filename=wheel.filename,
                name=wheel.name,
                version=wheel.version,
                sha256=wheel.sha256,
                requires_dist=wheel.requires_dist,
            )
            for wheel in inputs.wheels
        )
        try:
            python_dependencies = build_python_dependencies(
                control_python,
                wheels=wheel_dependencies,
            )
        except RuntimeDependenciesError as exc:
            raise StagingError(
                "control venv 与 rootfs Python dependencies 不一致",
            ) from exc
        dependencies = RuntimeDependencies(
            schema_version=1,
            python=python_dependencies,
            frontend=frontend_details,
            system=RuntimeSystemDependencies(
                platform="linux",
                machine=python_dependencies.runtime.machine,
                soabi=python_dependencies.runtime.soabi,
                external_gpu_driver="deployment-managed",
            ),
            distribution=RuntimeDistributionBoundary(
                channel="internal-staging",
                c0_approved=False,
            ),
        )
        dependencies_path = staging / DEPENDENCIES_RELATIVE_PATH.as_posix()
        _write_json(
            dependencies_path,
            cast(dict[str, object], dependencies.model_dump(mode="json")),
        )

        frontend_target = staging / FRONTEND_RELATIVE_PATH.as_posix()
        frontend_digest = _tree_digest(frontend_target)
        records = _manifest_file_records(staging)
        manifest: dict[str, object] = {
            "schema_version": 1,
            "build": {
                "runtime_version": spec.runtime_version,
                "core_version": spec.core_version,
                "source_revision": spec.source_revision,
                "build_id": spec.build_id,
            },
            "protocols": {
                "api": "v1",
                "workers": {"paddle": "jsonl-v1"},
            },
            "frontend": {
                "path": FRONTEND_RELATIVE_PATH.as_posix(),
                "version": spec.frontend_version,
                "digest": frontend_digest,
                "digest_algorithm": "sha256-tree-v1",
            },
            "files": [record.as_json() for record in records],
            "models": [
                {
                    "engine": "paddle",
                    "id": spec.paddle_profile_id,
                    "revision": spec.paddle_profile_revision,
                    "manifest_digest": paddle_profile_digest,
                    "required": True,
                },
            ],
        }
        manifest_path = staging / MANIFEST_RELATIVE_PATH.as_posix()
        _write_json(manifest_path, manifest)

        _verify_staged_runtime(staging)
        preserved_runtime_subtrees = _paddle_server_runtime_subtrees(
            staging / PADDLE_SERVER_RELATIVE_PATH.as_posix(),
        )
        final_files = tuple(
            _iter_tree_files(
                staging,
                control_prefix=CONTROL_RELATIVE_PATH,
                preserved_runtime_subtrees=preserved_runtime_subtrees,
            ),
        )
        expected_count = len(records) + 1
        if len(final_files) != expected_count:
            raise StagingError("manifest allowlist 与 staging 文件集不一致")
        # 快照不是 release 内容；必须先确认删除，再提交完整 target。
        _publish_runtime_prefix(staging, target, snapshot_root)
        published = True
    except BaseException:
        if staging is not None and staging.exists():
            shutil.rmtree(staging)
        raise
    finally:
        # 成功发布前已确认快照消失；发布后不再执行可能失败的清理，避免
        # 外部同名路径重建把已提交 target 反转成“调用方收到失败”。
        if not published:
            _cleanup_wheel_snapshot(snapshot_root)

    return StagingResult(
        prefix=target,
        manifest_path=target / MANIFEST_RELATIVE_PATH.as_posix(),
        dependencies_path=target / DEPENDENCIES_RELATIVE_PATH.as_posix(),
        file_count=expected_count,
        excluded_sourcemaps=excluded_sourcemaps,
    )


__all__ = [
    "DEPENDENCIES_RELATIVE_PATH",
    "FRONTEND_RELATIVE_PATH",
    "MANIFEST_RELATIVE_PATH",
    "PADDLE_CLIENT_RELATIVE_PATH",
    "PADDLE_SERVER_RELATIVE_PATH",
    "PaddleModelSource",
    "StagingError",
    "StagingResult",
    "StagingSpec",
    "build_runtime_prefix",
]
