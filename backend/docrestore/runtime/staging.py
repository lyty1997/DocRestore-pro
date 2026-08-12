# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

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
import subprocess
import tempfile
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from email.parser import Parser
from pathlib import Path, PurePosixPath
from typing import cast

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


MANIFEST_RELATIVE_PATH = PurePosixPath(
    "share/docrestore/runtime-manifest.json",
)
DEPENDENCIES_RELATIVE_PATH = DEFAULT_DEPENDENCIES_RELATIVE_PATH
FRONTEND_RELATIVE_PATH = PurePosixPath("share/docrestore/frontend")
CONFIG_RELATIVE_PATH = PurePosixPath("share/docrestore/config")
CONTROL_RELATIVE_PATH = PurePosixPath("runtime/control")
LIBEXEC_RELATIVE_PATH = PurePosixPath("libexec/docrestore")
WRAPPER_RELATIVE_PATH = PurePosixPath("bin/runtime-host")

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
_INLINE_SOURCE_MAP_PATTERN = re.compile(
    br"sourceMappingURL\s*=\s*data:",
    re.IGNORECASE,
)
_RECORD_HASH_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*=[A-Za-z0-9_-]+$",
)
_RECORD_SIZE_PATTERN = re.compile(r"^(?:0|[1-9][0-9]*)$")


class StagingError(RuntimeError):
    """staging 输入或产物不满足 fail-closed 契约。"""


@dataclass(frozen=True, slots=True)
class StagingSpec:
    """一次 runtime prefix 构建的全部显式输入。"""

    source_root: Path
    target: Path
    wheels: tuple[Path, ...]
    frontend_dist: Path
    frontend_lock: Path
    paddle_worker: Path
    configs: tuple[Path, ...]
    runtime_version: str
    core_version: str
    frontend_version: str
    source_revision: str
    build_id: str
    deepseek_worker: Path | None = None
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
class WheelMetadata:
    """从 wheel 自身读取的精确身份。"""

    source_path: Path
    filename: str
    name: str
    normalized_name: str
    version: str
    sha256: str
    requires_dist: tuple[str, ...]
    members: frozenset[str]


@dataclass(frozen=True, slots=True)
class _ResolvedStagingInputs:
    """复制前已经完成边界与类型校验的输入集合。"""

    target: Path
    wheels: tuple[WheelMetadata, ...]
    frontend: Path
    frontend_lock: Path
    paddle_worker: Path
    deepseek_worker: Path | None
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
        first == second
        or first.is_relative_to(second)
        or second.is_relative_to(first)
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
    """从 wheel 的唯一 METADATA 读取名称、版本和依赖。"""
    if path.suffix != ".whl" or not _SAFE_WHEEL_FILENAME.fullmatch(path.name):
        raise StagingError("控制面安装输入必须是 .whl")
    try:
        with zipfile.ZipFile(path) as archive:
            members = _safe_wheel_members(archive)
            metadata_names = sorted(
                name
                for name in members
                if name.endswith(".dist-info/METADATA")
            )
            if len(metadata_names) != 1:
                raise StagingError("wheel 必须且只能包含一个 dist-info/METADATA")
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
        requires_dist=requires_dist,
        members=members,
    )


def _copy_regular_file(source: Path, target: Path, *, mode: int = 0o644) -> None:
    """以 O_NOFOLLOW 读取来源并独占创建目标。"""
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
                    shutil.copyfileobj(source_handle, target_handle, length=1 << 20)
            except FileExistsError as exc:
                raise StagingError("staging 目标文件发生冲突") from exc
        target.chmod(mode)
    finally:
        os.close(descriptor)


def _is_distribution_license_material(
    relative: PurePosixPath,
    *,
    control_prefix: PurePosixPath | None,
) -> bool:
    """判断路径是否属于 control 直接 dist-info 的许可证树。"""
    if control_prefix is None:
        return False
    prefix_parts = control_prefix.parts
    if relative.parts[: len(prefix_parts)] != prefix_parts:
        return False
    parts = relative.parts[len(prefix_parts) :]
    if (
        len(parts) < 5
        or parts[0] != "lib"
        or not parts[1].startswith("python")
        or parts[2] != "site-packages"
        or not parts[3].endswith(".dist-info")
        or parts[3] == ".dist-info"
    ):
        return False
    material_parts = parts[4:]
    first = material_parts[0].casefold()
    if first in _DISTRIBUTION_LICENSE_TREE_NAMES:
        return True
    return len(material_parts) == 1 and first.startswith(
        _DISTRIBUTION_LICENSE_FILE_PREFIXES,
    )


def _iter_tree_files(
    root: Path,
    *,
    control_prefix: PurePosixPath | None = None,
    inside_distribution_license_tree: bool = False,
) -> Iterator[tuple[Path, PurePosixPath]]:
    """按路径排序遍历普通文件；遇到 symlink/特殊文件立即失败。"""

    def walk(
        directory: Path,
        relative_dir: PurePosixPath,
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
            if (
                entry.name in _FORBIDDEN_TREE_PARTS
                and not (
                    (preserved_license or inside_distribution_license_tree)
                    and entry.name in _CONTROL_PRUNABLE_TREE_PARTS
                )
            ):
                raise StagingError("构建输入树包含禁止目录或文件")
            entry_path = Path(entry.path)
            if stat.S_ISDIR(entry_stat.st_mode):
                yield from walk(entry_path, relative)
            elif stat.S_ISREG(entry_stat.st_mode):
                yield entry_path, relative
            else:
                raise StagingError("构建输入树不得包含特殊文件")

    yield from walk(root, PurePosixPath())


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
        if source_file.suffix.lower() in {".css", ".js", ".mjs"}:
            try:
                payload = source_file.read_bytes()
            except OSError as exc:
                raise StagingError("无法检查 frontend 构建文件") from exc
            if _INLINE_SOURCE_MAP_PATTERN.search(payload) is not None:
                raise StagingError("frontend dist 包含内联 source map")
        _copy_regular_file(source_file, target / relative.as_posix())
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
        is_license_material = _is_distribution_license_material(
            relative,
            control_prefix=PurePosixPath(),
        )
        if stat.S_ISDIR(entry_stat.st_mode):
            is_candidate = (
                entry.name in _CONTROL_PRUNABLE_TREE_PARTS
                and not is_license_material
            )
            if is_candidate and not inside_candidate:
                candidates.append(entry_path)
            _walk_control_tree_for_pruning(
                entry_path,
                relative_dir=relative,
                inside_candidate=inside_candidate or is_candidate,
                candidates=candidates,
            )
        elif not stat.S_ISREG(entry_stat.st_mode):
            raise StagingError("control venv 不得包含特殊文件")
        elif (
            entry.name in _CONTROL_PRUNABLE_TREE_PARTS
            and not is_license_material
        ):
            raise StagingError("control venv 禁止项必须是可归属目录")


def _scan_control_tree_before_pruning(control: Path) -> tuple[Path, ...]:
    """先验证完整 control tree 类型，再返回最外层可裁剪目录。"""
    candidates: list[Path] = []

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


def _record_target_path(
    *,
    control: Path,
    site_root: Path,
    value: str,
) -> Path:
    """按 PEP 376 的 site-packages 相对语义解析并约束 RECORD 路径。"""
    if (
        not value
        or "\\" in value
        or any(ord(character) < 32 for character in value)
    ):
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
    all_dist_infos = set(control.rglob("*.dist-info"))
    direct_dist_infos = {
        candidate
        for site_root in site_roots
        for candidate in site_root.glob("*.dist-info")
    }
    if all_dist_infos != direct_dist_infos or not direct_dist_infos:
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
        actual = base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode(
            "ascii",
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
    document: _InstalledDistributionRecord,
) -> tuple[Path, ...]:
    """枚举 direct dist-info 下全部受保护许可证材料。"""
    dist_info = document.path.parent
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
    """独立复核全部许可证材料的 owner、类型与完整 RECORD 身份。"""
    owners = _record_owner_index(records)
    for document in records:
        for path in _distribution_license_material_files(document):
            path_owners = owners.get(path, [])
            if len(path_owners) != 1 or path_owners[0][0].path != document.path:
                raise StagingError("distribution 许可证文件缺少唯一 owner")
            _owner, entry = path_owners[0]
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
) -> None:
    """最终要求 site-packages 每个物理普通文件恰好一个 RECORD owner。"""
    owners = _record_owner_index(records)
    site_roots = _control_site_package_roots(control)
    for path, _relative in _iter_tree_files(
        control,
        control_prefix=PurePosixPath(),
    ):
        if not any(path.is_relative_to(site_root) for site_root in site_roots):
            continue
        if len(owners.get(path, [])) != 1:
            raise StagingError("site-packages 文件缺少唯一 distribution owner")


def _verify_control_distribution_files(control: Path) -> None:
    """最终复核所有 RECORD 目标存在且仍为声明的普通文件。"""
    records = _installed_distribution_records(control)
    for document in records:
        for entry in document.entries:
            _verify_record_owned_file(entry.target, entry)
    _verify_distribution_license_materials(records)
    _verify_site_packages_file_ownership(control, records)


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


def _verify_control_pruning(control: Path, candidates: Sequence[Path]) -> None:
    """复核物理树和全部 RECORD 都不再引用禁止 subtree。"""
    if _scan_control_tree_before_pruning(control):
        raise StagingError("control 禁止子树裁剪不完整")
    for document in _installed_distribution_records(control):
        if any(
            _path_is_in_any_subtree(entry.target, candidates)
            for entry in document.entries
        ):
            raise StagingError("distribution RECORD 仍引用已裁剪子树")


def _prune_control_forbidden_subtrees(control: Path) -> None:
    """按唯一 RECORD owner 裁剪第三方 wheel 的开发用途目录。"""
    candidates = _scan_control_tree_before_pruning(control)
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
    _verify_control_pruning(control, candidates)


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
    if (
        entry.name.startswith("python")
        and _sha256_file(entry) != control_python_sha256
    ):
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


def _remove_control_packaging_tools(control: Path) -> None:
    """安装完成后移除 pip/setuptools，避免可写安装面和目标相关 RECORD。"""
    site_roots = sorted(control.glob("lib/python*/site-packages"))
    packaging_patterns = (
        "pip",
        "pip-*.dist-info",
        "setuptools",
        "setuptools-*.dist-info",
    )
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


def _normalise_pyvenv(control: Path) -> None:
    """严格验证固定 base Python，并移除 pyvenv 创建命令路径。"""
    try:
        normalise_control_pyvenv(control / "pyvenv.cfg")
    except RuntimeDependenciesError as exc:
        raise StagingError("control venv 不满足固定 rootfs Python 契约") from exc


def _reject_embedded_staging_path(control: Path, staging_root: Path) -> None:
    """扫描控制面文件，拒绝构建临时绝对路径泄漏。"""
    staging_marker = os.fsencode(staging_root)
    for file_path, _ in _iter_tree_files(
        control,
        control_prefix=PurePosixPath(),
    ):
        try:
            if staging_marker in file_path.read_bytes():
                raise StagingError("control venv 残留 staging 绝对路径")
        except OSError as exc:
            raise StagingError("无法检查 control venv 可重现性") from exc


def _normalise_control_environment(control: Path, staging_root: Path) -> Path:
    """移除目标路径相关激活脚本/bytecode，并拒绝残留 symlink。"""
    control_python = _trim_control_bin(control)
    _prune_control_forbidden_subtrees(control)
    records = _installed_distribution_records(control)
    _remove_control_bytecode_and_reject_links(control, records)
    _remove_control_packaging_tools(control)
    _remove_direct_url_records(control)
    _normalise_pyvenv(control)
    _verify_control_distribution_files(control)
    _reject_embedded_staging_path(control, staging_root)
    return control_python


def _create_control_environment(
    *,
    prefix: Path,
    python_executable: Path,
    wheels: Sequence[WheelMetadata],
) -> Path:
    """以离线 wheel 在 prefix 内创建隔离控制面环境。"""
    control = prefix / CONTROL_RELATIVE_PATH.as_posix()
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
    return _normalise_control_environment(control, prefix)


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


def _role_for_path(relative: PurePosixPath) -> str:
    """按固定目录给 allowlist 文件分配角色。"""
    relative_text = relative.as_posix()
    if relative == WRAPPER_RELATIVE_PATH:
        return "entrypoint"
    if relative_text.startswith(f"{CONTROL_RELATIVE_PATH.as_posix()}/"):
        return "control-runtime"
    if relative_text.startswith(f"{LIBEXEC_RELATIVE_PATH.as_posix()}/"):
        return "worker"
    if relative_text.startswith(f"{FRONTEND_RELATIVE_PATH.as_posix()}/"):
        return "frontend"
    if relative_text.startswith(f"{CONFIG_RELATIVE_PATH.as_posix()}/"):
        return "config"
    if relative == DEPENDENCIES_RELATIVE_PATH:
        return "metadata"
    raise StagingError("staging 产物出现未分类文件")


def _manifest_file_records(prefix: Path) -> tuple[FileRecord, ...]:
    """枚举 manifest 自身之外的完整普通文件 allowlist。"""
    records: list[FileRecord] = []
    for path, relative in _iter_tree_files(
        prefix,
        control_prefix=CONTROL_RELATIVE_PATH,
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
    deepseek_worker: Path | None,
    configs: Sequence[Path],
) -> None:
    """只复制调用方显式列出的 worker 与配置。"""
    libexec = prefix / LIBEXEC_RELATIVE_PATH.as_posix()
    _copy_regular_file(paddle_worker, libexec / "paddle_ocr_worker.py")
    if deepseek_worker is not None:
        _copy_regular_file(deepseek_worker, libexec / "deepseek_ocr_worker.py")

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


def _validated_wheels(
    source_root: Path,
    spec: StagingSpec,
) -> tuple[WheelMetadata, ...]:
    """校验离线 wheel 集合和唯一 DocRestore runtime wheel。"""
    if not spec.wheels:
        raise StagingError("至少需要一个离线 wheel")
    wheel_paths = tuple(
        _require_source_file(source_root, wheel, f"wheel:{wheel.name}")
        for wheel in spec.wheels
    )
    wheel_metadata = tuple(
        sorted(
            (_read_wheel_metadata(path) for path in wheel_paths),
            key=lambda item: (item.normalized_name, item.version, item.filename),
        ),
    )
    names = [wheel.normalized_name for wheel in wheel_metadata]
    if len(names) != len(set(names)):
        raise StagingError("离线 wheel 中存在重复 distribution")
    if {"pip", "setuptools"}.intersection(names):
        raise StagingError("control runtime 不得交付 pip/setuptools wheel")
    project_wheels = [
        wheel
        for wheel in wheel_metadata
        if wheel.normalized_name == "docrestore"
    ]
    if len(project_wheels) != 1:
        raise StagingError("离线 wheel 必须包含且只包含一个 docrestore")
    if project_wheels[0].version != spec.core_version:
        raise StagingError("docrestore wheel 版本与 core_version 不一致")
    if "docrestore/runtime/host.py" not in project_wheels[0].members:
        raise StagingError("docrestore wheel 缺少 production runtime host")
    return wheel_metadata


def _validated_inputs(spec: StagingSpec) -> _ResolvedStagingInputs:
    """解析全部来源和目标，任何复制前完成边界校验。"""
    if platform.system() != "Linux":
        raise StagingError("runtime prefix builder 仅支持 Linux")
    source_root = _require_source_root(spec.source_root)
    target = _validate_target(spec.target)
    if not spec.configs:
        raise StagingError("至少需要一个显式 runtime config")
    wheel_metadata = _validated_wheels(source_root, spec)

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
    deepseek = (
        _require_source_file(source_root, spec.deepseek_worker, "DeepSeek worker")
        if spec.deepseek_worker is not None
        else None
    )
    configs = tuple(
        _require_source_file(source_root, config, f"runtime config:{config.name}")
        for config in spec.configs
    )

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
        frontend,
        frontend_lock,
        paddle,
        *configs,
    ]
    if deepseek is not None:
        sources.append(deepseek)
    _validate_disjoint_target(target, sources)
    return _ResolvedStagingInputs(
        target=target,
        wheels=wheel_metadata,
        frontend=frontend,
        frontend_lock=frontend_lock,
        paddle_worker=paddle,
        deepseek_worker=deepseek,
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
    staging = Path(
        tempfile.mkdtemp(
            prefix=f".{target.name}.staging-",
            dir=target.parent,
        ),
    )
    try:
        _write_wrapper(staging)
        _copy_workers_and_configs(
            prefix=staging,
            paddle_worker=inputs.paddle_worker,
            deepseek_worker=inputs.deepseek_worker,
            configs=inputs.configs,
        )
        excluded_sourcemaps = _copy_frontend(
            inputs.frontend,
            staging / FRONTEND_RELATIVE_PATH.as_posix(),
        )
        control_python = _create_control_environment(
            prefix=staging,
            python_executable=inputs.python_executable,
            wheels=inputs.wheels,
        )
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
        worker_protocols: dict[str, object] = {"paddle": "jsonl-v1"}
        if inputs.deepseek_worker is not None:
            worker_protocols["deepseek"] = "jsonl-v1"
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
                "workers": worker_protocols,
            },
            "frontend": {
                "path": FRONTEND_RELATIVE_PATH.as_posix(),
                "version": spec.frontend_version,
                "digest": frontend_digest,
                "digest_algorithm": "sha256-tree-v1",
            },
            "files": [record.as_json() for record in records],
            "models": [],
        }
        manifest_path = staging / MANIFEST_RELATIVE_PATH.as_posix()
        _write_json(manifest_path, manifest)

        _verify_staged_runtime(staging)
        final_files = tuple(
            _iter_tree_files(
                staging,
                control_prefix=CONTROL_RELATIVE_PATH,
            ),
        )
        expected_count = len(records) + 1
        if len(final_files) != expected_count:
            raise StagingError("manifest allowlist 与 staging 文件集不一致")
        _finalise_target(staging, target)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise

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
    "StagingError",
    "StagingResult",
    "StagingSpec",
    "build_runtime_prefix",
]
