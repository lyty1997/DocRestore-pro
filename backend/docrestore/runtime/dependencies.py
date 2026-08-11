# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux runtime 的 base Python、stdlib 与 ELF 精确契约。

``runtime/control`` 是依赖 guest 系统 Python 的 venv，不是可重定位
Python distribution。本模块把这一依赖变成可审计、可由 rootfs builder
交叉验证的严格 JSON，并为 host verify/serve 提供同一校验入口。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


DEPENDENCIES_SCHEMA_VERSION = 1
DEFAULT_DEPENDENCIES_RELATIVE_PATH = PurePosixPath(
    "share/docrestore/runtime-dependencies.json",
)
ROOTFS_PYTHON_DEPLOYMENT: Literal["rootfs-system-v1"] = "rootfs-system-v1"
PYTHON_STDLIB_DIGEST_ALGORITHM: Literal[
    "sha256-python-stdlib-tree-v1"
] = "sha256-python-stdlib-tree-v1"
PYTHON_STDLIB_PROJECTION: Literal[
    "no-bytecode-no-top-level-test-v1"
] = "no-bytecode-no-top-level-test-v1"

GUEST_PYTHON_EXECUTABLE: Literal["/usr/bin/python3.12"] = "/usr/bin/python3.12"
GUEST_PYTHON_BASE_EXECUTABLE: Literal["/usr/bin/python3"] = "/usr/bin/python3"
GUEST_PYTHON_BASE_PREFIX: Literal["/usr"] = "/usr"
GUEST_PYTHON_STDLIB: Literal["/usr/lib/python3.12"] = "/usr/lib/python3.12"
GUEST_PYTHON_VENV_HOME: Literal["/usr/bin"] = "/usr/bin"

_SYSTEM_PYTHON = Path(GUEST_PYTHON_EXECUTABLE)
_SYSTEM_STDLIB = Path(GUEST_PYTHON_STDLIB)
_DEFAULT_GUEST_ROOT = Path("/")
_DEFAULT_GUEST_STDLIB = PurePosixPath(GUEST_PYTHON_STDLIB)
_READELF = Path("/usr/bin/readelf")
_LDD = Path("/usr/bin/ldd")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SAFE_TEXT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,255}$")
_DISTRIBUTION_NAME_NORMALISE = re.compile(r"[-_.]+")
_MAX_DEPENDENCIES_BYTES = 64 * 1024 * 1024
_MAX_SYMLINK_HOPS = 40
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


class RuntimeDependenciesError(RuntimeError):
    """dependencies 或当前 guest runtime 不满足冻结契约。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _safe_text(value: str, *, label: str) -> str:
    if not _SAFE_TEXT_PATTERN.fullmatch(value):
        raise ValueError(f"{label}格式无效")
    return value


def _sha256(value: str, *, label: str) -> str:
    if not _SHA256_PATTERN.fullmatch(value):
        raise ValueError(f"{label}必须是小写 SHA-256")
    return value


def _guest_absolute_path(value: str, *, label: str) -> str:
    if not value.startswith("/") or "\\" in value:
        raise ValueError(f"{label}必须是 guest 绝对 POSIX 路径")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{label}包含控制字符")
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts[1:])
        or path.as_posix() != value
    ):
        raise ValueError(f"{label}不是规范 guest 路径")
    return value


class RuntimeWheelDependency(BaseModel):
    """一个已安装的离线 wheel 输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    filename: str
    name: str
    version: str
    sha256: str
    requires_dist: tuple[str, ...]

    @field_validator("requires_dist", mode="before")
    @classmethod
    def _array_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("requires_dist 必须是 array")
        return tuple(value)

    @field_validator("filename", "name", "version")
    @classmethod
    def _validate_text(cls, value: str, info: object) -> str:
        return _safe_text(
            value,
            label=str(getattr(info, "field_name", "wheel field")),
        )

    @field_validator("sha256")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        return _sha256(value, label="wheel sha256")


class RuntimePythonGuestPaths(BaseModel):
    """venv 在 guest 中唯一允许的 base Python 路径。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    executable: Literal["/usr/bin/python3.12"]
    base_executable: Literal["/usr/bin/python3"]
    base_prefix: Literal["/usr"]
    stdlib: Literal["/usr/lib/python3.12"]
    venv_home: Literal["/usr/bin"]


class RuntimeLibcIdentity(BaseModel):
    """Python 实际报告的 libc 身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: Literal["glibc"]
    version: str

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _safe_text(value, label="libc version")


class RuntimePythonMetadata(BaseModel):
    """由 control interpreter 实际探测的 Python ABI。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: str
    implementation: Literal["CPython"]
    cache_tag: Literal["cpython-312"]
    soabi: str
    machine: Literal["x86_64", "aarch64"]
    libc: RuntimeLibcIdentity

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        if not value.startswith("3.12."):
            raise ValueError("control Python 必须是 3.12 patch release")
        return _safe_text(value, label="Python version")

    @field_validator("soabi")
    @classmethod
    def _validate_soabi(cls, value: str) -> str:
        if not value.startswith("cpython-312-"):
            raise ValueError("Python SOABI 与 3.12 不匹配")
        return _safe_text(value, label="Python SOABI")


class RuntimeFileIdentity(BaseModel):
    """guest 中一个终端普通文件的完整性身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    resolved_path: str
    sha256: str
    size: int = Field(ge=0)
    mode: str = Field(pattern=r"^[0-7]{4}$")

    @field_validator("path", "resolved_path")
    @classmethod
    def _validate_path(cls, value: str, info: object) -> str:
        return _guest_absolute_path(
            value,
            label=str(getattr(info, "field_name", "file path")),
        )

    @field_validator("sha256")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        return _sha256(value, label="file sha256")


class RuntimePythonExecutableIdentity(RuntimeFileIdentity):
    """control venv 所复制的固定 guest Python。"""

    path: Literal["/usr/bin/python3.12"]
    resolved_path: Literal["/usr/bin/python3.12"]
    mode: Literal["0755"]


class RuntimePythonBaseExecutableIdentity(RuntimeFileIdentity):
    """``sys._base_executable`` 使用的固定 guest symlink。"""

    path: Literal["/usr/bin/python3"]
    link_target: Literal["python3.12"]
    resolved_path: Literal["/usr/bin/python3.12"]
    mode: Literal["0755"]


class RuntimePythonStdlibIdentity(BaseModel):
    """base stdlib 的规范投影摘要。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    root: Literal["/usr/lib/python3.12"]
    projection: Literal["no-bytecode-no-top-level-test-v1"]
    digest_algorithm: Literal["sha256-python-stdlib-tree-v1"]
    digest: str
    entry_count: int = Field(gt=0)
    regular_bytes: int = Field(gt=0)

    @field_validator("digest")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        return _sha256(value, label="stdlib digest")


class RuntimeElfObjectIdentity(RuntimeFileIdentity):
    """ELF loader 解析到的一个 guest 文件。"""


class RuntimeElfNeededIdentity(RuntimeElfObjectIdentity):
    """Python executable 的一个 `DT_NEEDED` 对象。"""

    soname: str

    @field_validator("soname")
    @classmethod
    def _validate_soname(cls, value: str) -> str:
        if "/" in value or "\\" in value:
            raise ValueError("ELF SONAME 不得携带路径")
        return _safe_text(value, label="ELF SONAME")


class RuntimePythonElfIdentity(BaseModel):
    """control Python executable 的动态链接契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    interpreter: RuntimeElfObjectIdentity
    needed: tuple[RuntimeElfNeededIdentity, ...]
    rpath: tuple[str, ...]
    runpath: tuple[str, ...]

    @field_validator("needed", "rpath", "runpath", mode="before")
    @classmethod
    def _array_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("ELF array 必须是 array")
        return tuple(value)

    @field_validator("needed")
    @classmethod
    def _validate_needed(
        cls,
        value: tuple[RuntimeElfNeededIdentity, ...],
    ) -> tuple[RuntimeElfNeededIdentity, ...]:
        names = tuple(item.soname for item in value)
        if not names or names != tuple(sorted(names)) or len(names) != len(set(names)):
            raise ValueError("ELF needed 必须非空、按 SONAME 排序且不重复")
        return value

    @field_validator("rpath", "runpath")
    @classmethod
    def _reject_search_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if value:
            raise ValueError("control Python 不得携带 RPATH/RUNPATH")
        return value


class RuntimePythonDependencies(BaseModel):
    """prefix 与 base rootfs 之间的 Python 交叉验证契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    deployment: Literal["rootfs-system-v1"]
    guest_paths: RuntimePythonGuestPaths
    runtime: RuntimePythonMetadata
    executable: RuntimePythonExecutableIdentity
    base_executable: RuntimePythonBaseExecutableIdentity
    stdlib: RuntimePythonStdlibIdentity
    elf: RuntimePythonElfIdentity
    wheels: tuple[RuntimeWheelDependency, ...]

    @field_validator("wheels", mode="before")
    @classmethod
    def _wheels_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("Python wheels 必须是 array")
        return tuple(value)

    @field_validator("wheels")
    @classmethod
    def _validate_wheels(
        cls,
        value: tuple[RuntimeWheelDependency, ...],
    ) -> tuple[RuntimeWheelDependency, ...]:
        identities = tuple(
            (
                _DISTRIBUTION_NAME_NORMALISE.sub("-", item.name).lower(),
                item.version,
                item.filename,
            )
            for item in value
        )
        if not identities or identities != tuple(sorted(identities)):
            raise ValueError("Python wheels 必须非空且按身份排序")
        if len({item[0] for item in identities}) != len(identities):
            raise ValueError("Python wheels distribution 不得重复")
        return value


class RuntimeFrontendDependencies(BaseModel):
    """frontend lock 的稳定身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: str
    lockfile_version: int = Field(gt=0)
    package_count: int = Field(gt=0)
    package_lock_sha256: str
    node_runtime_required: Literal[False]

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _safe_text(value, label="frontend version")

    @field_validator("package_lock_sha256")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        return _sha256(value, label="package-lock sha256")


class RuntimeSystemDependencies(BaseModel):
    """prefix 以外仍需由部署层满足的系统 ABI。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    platform: Literal["linux"]
    machine: Literal["x86_64", "aarch64"]
    soabi: str
    external_gpu_driver: Literal["deployment-managed"]

    @field_validator("soabi")
    @classmethod
    def _validate_soabi(cls, value: str) -> str:
        return _safe_text(value, label="system SOABI")


class RuntimeDistributionBoundary(BaseModel):
    """内部 staging 与 C0 关闭标记。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    channel: Literal["internal-staging"]
    c0_approved: Literal[False]


class RuntimeDependencies(BaseModel):
    """``runtime-dependencies.json`` schema v1。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1]
    python: RuntimePythonDependencies
    frontend: RuntimeFrontendDependencies
    system: RuntimeSystemDependencies
    distribution: RuntimeDistributionBoundary


class _PythonProbe(BaseModel):
    """隔离子进程返回的控制面路径与 ABI。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    executable: str
    base_executable: str
    prefix: str
    base_prefix: str
    stdlib: str
    platstdlib: str
    path: tuple[str, ...]
    version: str
    implementation: str
    cache_tag: str
    soabi: str
    machine: str
    libc: tuple[str, str]

    @field_validator("path", "libc", mode="before")
    @classmethod
    def _array_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("probe array 字段必须是 array")
        return tuple(value)


@dataclass(frozen=True, slots=True)
class ProjectedTreeDigest:
    """规范树摘要的中间结果。"""

    digest: str
    entry_count: int
    regular_bytes: int


@dataclass(frozen=True, slots=True)
class _CurrentPythonBase:
    """当前 guest/control 可在运行时无审计工具复算的身份。"""

    runtime: RuntimePythonMetadata
    executable: RuntimePythonExecutableIdentity
    base_executable: RuntimePythonBaseExecutableIdentity
    stdlib: RuntimePythonStdlibIdentity


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法读取 rootfs Python 依赖",
        ) from exc
    return digest.hexdigest()


def _canonical_mode(path_stat: os.stat_result, *, kind: str) -> int:
    if kind == "d":
        return 0o755
    if kind == "l":
        return 0o777
    return 0o755 if stat.S_IMODE(path_stat.st_mode) & 0o111 else 0o644


def _normalise_guest_parts(parts: Sequence[str]) -> tuple[str, ...]:
    resolved: list[str] = []
    for part in parts:
        if part in {"", ".", "/"}:
            continue
        if part == "..":
            if not resolved:
                raise RuntimeDependenciesError(
                    "RUNTIME_VERSION_MISMATCH",
                    "stdlib symlink 越过 guest root",
                )
            resolved.pop()
            continue
        if "\\" in part or any(ord(character) < 32 for character in part):
            raise RuntimeDependenciesError(
                "RUNTIME_VERSION_MISMATCH",
                "stdlib symlink target 格式无效",
            )
        resolved.append(part)
    if not resolved:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "stdlib symlink 不得指向 guest root",
        )
    return tuple(resolved)


def _host_path_for_guest(guest_root: Path, guest_path: PurePosixPath) -> Path:
    return guest_root.joinpath(*guest_path.parts[1:])


def _guest_component_stat(path: Path) -> os.stat_result:
    try:
        return path.lstat()
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "guest dependency path 不存在",
        ) from exc


def _guest_link_target(path: Path) -> PurePosixPath:
    try:
        return PurePosixPath(os.readlink(path))
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法读取 guest dependency symlink",
        ) from exc


def resolve_guest_regular_file(
    guest_root: Path,
    guest_path: PurePosixPath,
) -> tuple[PurePosixPath, Path]:
    """在显式 guest root 内解析组件 symlink，最终必须是普通文件。

    该算法不使用宿主 ``Path.resolve()`` 解析 guest 绝对链接，因而
    同一语义可在临时测试 root 和真实 ``/`` 上复用。
    """
    if not guest_path.is_absolute():
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "guest dependency path 必须是绝对路径",
        )
    pending = list(_normalise_guest_parts(guest_path.parts[1:]))
    resolved: list[str] = []
    seen_states: set[tuple[str, ...]] = set()
    hops = 0

    while pending:
        part = pending.pop(0)
        candidate_parts = (*resolved, part)
        candidate_guest = PurePosixPath("/", *candidate_parts)
        candidate_host = _host_path_for_guest(guest_root, candidate_guest)
        candidate_stat = _guest_component_stat(candidate_host)
        if stat.S_ISLNK(candidate_stat.st_mode):
            hops += 1
            if hops > _MAX_SYMLINK_HOPS:
                raise RuntimeDependenciesError(
                    "RUNTIME_VERSION_MISMATCH",
                    "guest dependency symlink 超过上限",
                )
            target_path = _guest_link_target(candidate_host)
            base = () if target_path.is_absolute() else tuple(resolved)
            next_parts = _normalise_guest_parts(
                (*base, *target_path.parts, *pending),
            )
            if next_parts in seen_states:
                raise RuntimeDependenciesError(
                    "RUNTIME_VERSION_MISMATCH",
                    "guest dependency symlink 循环",
                )
            seen_states.add(next_parts)
            pending = list(next_parts)
            resolved = []
            continue
        if pending and not stat.S_ISDIR(candidate_stat.st_mode):
            raise RuntimeDependenciesError(
                "RUNTIME_VERSION_MISMATCH",
                "guest dependency 祖先不是目录",
            )
        resolved.append(part)

    terminal_guest = PurePosixPath("/", *resolved)
    terminal_host = _host_path_for_guest(guest_root, terminal_guest)
    terminal_stat = _guest_component_stat(terminal_host)
    if not stat.S_ISREG(terminal_stat.st_mode):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "guest dependency 终端必须是普通文件",
        )
    return terminal_guest, terminal_host


def _projected_path_excluded(relative: PurePosixPath) -> bool:
    if not relative.parts:
        return False
    if relative.parts[0] == "test" or "__pycache__" in relative.parts:
        return True
    return relative.suffix.lower() in {".pyc", ".pyo"}


def _append_projected_row(
    rows: list[tuple[bytes, bytes, int]],
    *,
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
    try:
        relative_bytes = relative_text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "stdlib 路径不是 UTF-8",
        ) from exc
    if any(byte < 32 for byte in relative_bytes):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "stdlib 路径包含控制字符",
        )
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


def _stdlib_children(directory: Path) -> list[os.DirEntry[str]]:
    try:
        return sorted(os.scandir(directory), key=lambda child: child.name)
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法遍历 Python stdlib",
        ) from exc


def _stdlib_child_stat(child: os.DirEntry[str]) -> os.stat_result:
    try:
        return child.stat(follow_symlinks=False)
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法读取 Python stdlib 条目",
        ) from exc


def _stdlib_link_payload(path: Path) -> tuple[str, bytes]:
    try:
        target = os.readlink(path)
        return target, target.encode("utf-8")
    except (OSError, UnicodeEncodeError) as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法读取 stdlib symlink",
        ) from exc


def _walk_projected_stdlib(
    rows: list[tuple[bytes, bytes, int]],
    *,
    directory: Path,
    relative_dir: PurePosixPath,
    guest_root: Path,
    guest_stdlib: PurePosixPath,
) -> None:
    for child in _stdlib_children(directory):
        relative = relative_dir / child.name
        if _projected_path_excluded(relative):
            continue
        child_path = Path(child.path)
        child_stat = _stdlib_child_stat(child)
        relative_text = relative.as_posix()
        if stat.S_ISDIR(child_stat.st_mode):
            _append_projected_row(
                rows,
                relative_text=relative_text,
                kind="d",
                mode=_canonical_mode(child_stat, kind="d"),
                size=0,
                payload_hash=_EMPTY_SHA256,
            )
            _walk_projected_stdlib(
                rows,
                directory=child_path,
                relative_dir=relative,
                guest_root=guest_root,
                guest_stdlib=guest_stdlib,
            )
            continue
        if stat.S_ISREG(child_stat.st_mode):
            _append_projected_row(
                rows,
                relative_text=relative_text,
                kind="f",
                mode=_canonical_mode(child_stat, kind="f"),
                size=child_stat.st_size,
                payload_hash=_sha256_file(child_path),
            )
            continue
        if not stat.S_ISLNK(child_stat.st_mode):
            raise RuntimeDependenciesError(
                "RUNTIME_VERSION_MISMATCH",
                "Python stdlib 包含特殊文件",
            )
        _target, target_bytes = _stdlib_link_payload(child_path)
        terminal_guest, terminal_host = resolve_guest_regular_file(
            guest_root,
            guest_stdlib / relative,
        )
        terminal_stat = terminal_host.stat(follow_symlinks=False)
        _append_projected_row(
            rows,
            relative_text=relative_text,
            kind="l",
            mode=_canonical_mode(child_stat, kind="l"),
            size=len(target_bytes),
            payload_hash=hashlib.sha256(target_bytes).hexdigest(),
            terminal_path=terminal_guest.as_posix(),
            terminal_mode=f"{_canonical_mode(terminal_stat, kind='f'):04o}",
            terminal_size=str(terminal_stat.st_size),
            terminal_hash=_sha256_file(terminal_host),
        )


def compute_python_stdlib_tree_digest(
    stdlib_root: Path,
    *,
    guest_root: Path = _DEFAULT_GUEST_ROOT,
    guest_stdlib: PurePosixPath = _DEFAULT_GUEST_STDLIB,
) -> ProjectedTreeDigest:
    """计算 ``sha256-python-stdlib-tree-v1`` 规范投影。

    记录包含相对路径、类型、规范 mode、逻辑大小、原始内容哈希；
    symlink 额外绑定 guest 中最终普通文件的路径、mode、大小和哈希。
    uid/gid/mtime 不纳入，因为 rootfs layer 会对它们做确定性规范化。
    """
    try:
        root_stat = stdlib_root.lstat()
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "Python stdlib root 不可读",
        ) from exc
    if not stat.S_ISDIR(root_stat.st_mode) or stat.S_ISLNK(root_stat.st_mode):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "Python stdlib root 必须是普通目录",
        )

    rows: list[tuple[bytes, bytes, int]] = []
    _append_projected_row(
        rows,
        relative_text=".",
        kind="d",
        mode=_canonical_mode(root_stat, kind="d"),
        size=0,
        payload_hash=_EMPTY_SHA256,
    )
    _walk_projected_stdlib(
        rows,
        directory=stdlib_root,
        relative_dir=PurePosixPath(),
        guest_root=guest_root,
        guest_stdlib=guest_stdlib,
    )
    rows.sort(key=lambda row: row[0])
    digest = hashlib.sha256()
    regular_bytes = 0
    for _, canonical, file_size in rows:
        digest.update(canonical)
        regular_bytes += file_size
    return ProjectedTreeDigest(
        digest=digest.hexdigest(),
        entry_count=len(rows),
        regular_bytes=regular_bytes,
    )


def _parse_pyvenv(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法读取 control pyvenv.cfg",
        ) from exc
    values: dict[str, str] = {}
    for line in lines:
        if not line or " = " not in line:
            raise RuntimeDependenciesError(
                "RUNTIME_VERSION_MISMATCH",
                "control pyvenv.cfg 格式无效",
            )
        key, value = line.split(" = ", 1)
        if not key or key in values:
            raise RuntimeDependenciesError(
                "RUNTIME_VERSION_MISMATCH",
                "control pyvenv.cfg 字段重复",
            )
        values[key] = value
    return values


def _canonical_pyvenv(version: str) -> str:
    return (
        f"home = {GUEST_PYTHON_VENV_HOME}\n"
        "include-system-site-packages = false\n"
        f"version = {version}\n"
        f"executable = {GUEST_PYTHON_EXECUTABLE}\n"
    )


def normalise_control_pyvenv(path: Path) -> str:
    """校验 venv 确由固定 guest Python 创建，再删除临时命令路径。"""
    values = _parse_pyvenv(path)
    if set(values) != {
        "home",
        "include-system-site-packages",
        "version",
        "executable",
        "command",
    }:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control pyvenv.cfg 字段集不符合 Python 3.12 契约",
        )
    version = values["version"]
    expected_command = (
        f"{GUEST_PYTHON_EXECUTABLE} -m venv --copies {path.parent}"
    )
    if (
        values["home"] != GUEST_PYTHON_VENV_HOME
        or values["include-system-site-packages"] != "false"
        or values["executable"] != GUEST_PYTHON_EXECUTABLE
        or values["command"] != expected_command
        or not version.startswith("3.12.")
    ):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control venv 不是由固定 rootfs Python 创建",
        )
    _safe_text(version, label="Python version")
    try:
        path.write_text(_canonical_pyvenv(version), encoding="utf-8")
        path.chmod(0o644)
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法规范化 control pyvenv.cfg",
        ) from exc
    return version


def verify_control_pyvenv(path: Path, *, expected_version: str) -> None:
    """校验安装后 pyvenv 只含四个稳定 guest 字段。"""
    values = _parse_pyvenv(path)
    if values != {
        "home": GUEST_PYTHON_VENV_HOME,
        "include-system-site-packages": "false",
        "version": expected_version,
        "executable": GUEST_PYTHON_EXECUTABLE,
    }:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control pyvenv.cfg 与 dependencies 不一致",
        )


def _run_tool(args: Sequence[str], *, cwd: Path) -> str:
    environment = {
        "LC_ALL": "C",
        "PATH": "/usr/bin:/bin",
    }
    try:
        result = subprocess.run(  # noqa: S603 - 只运行固定系统工具/已校验 Python
            list(args),
            cwd=cwd,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法探测 rootfs Python runtime",
        ) from exc
    return result.stdout


def _probe_control_python(control_python: Path) -> _PythonProbe:
    probe = (
        "import json,platform,sys,sysconfig;"
        "print(json.dumps({"
        "'executable':sys.executable,"
        "'base_executable':getattr(sys,'_base_executable',''),"
        "'prefix':sys.prefix,'base_prefix':sys.base_prefix,"
        "'stdlib':sysconfig.get_path('stdlib'),"
        "'platstdlib':sysconfig.get_path('platstdlib'),"
        "'path':sys.path,'version':platform.python_version(),"
        "'implementation':platform.python_implementation(),"
        "'cache_tag':sys.implementation.cache_tag,"
        "'soabi':sysconfig.get_config_var('SOABI'),"
        "'machine':platform.machine(),'libc':list(platform.libc_ver())},"
        "sort_keys=True))"
    )
    stdout = _run_tool(
        (str(control_python), "-B", "-I", "-c", probe),
        cwd=control_python.parent.parent,
    )
    try:
        parsed = json.loads(stdout)
        return _PythonProbe.model_validate(parsed)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control Python probe 输出无效",
        ) from exc


def _metadata_from_probe(
    control_python: Path,
    probe: _PythonProbe,
) -> RuntimePythonMetadata:
    control = control_python.parent.parent.resolve(strict=True)
    expected_paths = (
        "/usr/lib/python312.zip",
        GUEST_PYTHON_STDLIB,
        f"{GUEST_PYTHON_STDLIB}/lib-dynload",
        str(control / "lib/python3.12/site-packages"),
    )
    if (
        probe.executable != str(control_python.resolve(strict=True))
        or probe.prefix != str(control)
        or probe.base_executable != GUEST_PYTHON_BASE_EXECUTABLE
        or probe.base_prefix != GUEST_PYTHON_BASE_PREFIX
        or probe.stdlib != GUEST_PYTHON_STDLIB
        or probe.platstdlib != str(control / "lib/python3.12")
        or probe.path != expected_paths
    ):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control Python 路径越过固定 rootfs/venv 边界",
        )
    if probe.libc[0] != "glibc" or not probe.libc[1]:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control Python 不是已记录的 glibc runtime",
        )
    return RuntimePythonMetadata(
        version=probe.version,
        implementation=cast(Literal["CPython"], probe.implementation),
        cache_tag=cast(Literal["cpython-312"], probe.cache_tag),
        soabi=probe.soabi,
        machine=cast(Literal["x86_64", "aarch64"], probe.machine),
        libc=RuntimeLibcIdentity(name="glibc", version=probe.libc[1]),
    )


def _file_identity(path: str, *, guest_root: Path = Path("/")) -> RuntimeFileIdentity:
    lookup = PurePosixPath(path)
    resolved_guest, resolved_host = resolve_guest_regular_file(guest_root, lookup)
    resolved_stat = resolved_host.stat(follow_symlinks=False)
    return RuntimeFileIdentity(
        path=path,
        resolved_path=resolved_guest.as_posix(),
        sha256=_sha256_file(resolved_host),
        size=resolved_stat.st_size,
        mode=f"{_canonical_mode(resolved_stat, kind='f'):04o}",
    )


def _elf_contract() -> RuntimePythonElfIdentity:
    if not _READELF.is_file() or not _LDD.is_file():
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "缺少固定 ELF 审计工具",
        )
    headers = _run_tool(
        (str(_READELF), "--wide", "--program-headers", GUEST_PYTHON_EXECUTABLE),
        cwd=Path("/"),
    )
    interpreter_matches = re.findall(
        r"Requesting program interpreter:\s*([^\]]+)\]",
        headers,
    )
    if len(interpreter_matches) != 1:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control Python ELF interpreter 无效",
        )

    dynamic = _run_tool(
        (str(_READELF), "--wide", "--dynamic", GUEST_PYTHON_EXECUTABLE),
        cwd=Path("/"),
    )
    needed_names = tuple(sorted(set(re.findall(
        r"\(NEEDED\).*Shared library:\s*\[([^\]]+)\]",
        dynamic,
    ))))
    rpaths = tuple(re.findall(r"\(RPATH\).*Library rpath:\s*\[([^\]]*)\]", dynamic))
    runpaths = tuple(re.findall(
        r"\(RUNPATH\).*Library runpath:\s*\[([^\]]*)\]",
        dynamic,
    ))
    if not needed_names or rpaths or runpaths:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control Python ELF 不满足无 RPATH 契约",
        )

    ldd_output = _run_tool((str(_LDD), GUEST_PYTHON_EXECUTABLE), cwd=Path("/"))
    resolved_by_name: dict[str, str] = {}
    for line in ldd_output.splitlines():
        match = re.match(r"\s*(\S+)\s+=>\s+(\S+)", line)
        if match is None:
            continue
        soname, resolved_path = match.groups()
        if resolved_path == "not":
            raise RuntimeDependenciesError(
                "RUNTIME_VERSION_MISMATCH",
                "control Python ELF dependency 缺失",
            )
        resolved_by_name[soname] = resolved_path
    if set(resolved_by_name).intersection(needed_names) != set(needed_names):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "无法精确解析 control Python ELF dependency",
        )

    interpreter_file = _file_identity(interpreter_matches[0])
    needed: list[RuntimeElfNeededIdentity] = []
    for soname in needed_names:
        identity = _file_identity(resolved_by_name[soname])
        needed.append(
            RuntimeElfNeededIdentity(
                soname=soname,
                **identity.model_dump(),
            ),
        )
    return RuntimePythonElfIdentity(
        interpreter=RuntimeElfObjectIdentity(**interpreter_file.model_dump()),
        needed=tuple(needed),
        rpath=(),
        runpath=(),
    )


def _current_python_base(control_python: Path) -> _CurrentPythonBase:
    """复算 control、base executable/symlink、ABI 与 stdlib 身份。"""
    try:
        control_python_stat = control_python.lstat()
        system_python_stat = _SYSTEM_PYTHON.lstat()
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control 或 guest Python executable 不可读",
        ) from exc
    if (
        not stat.S_ISREG(control_python_stat.st_mode)
        or stat.S_ISLNK(control_python_stat.st_mode)
        or not stat.S_ISREG(system_python_stat.st_mode)
        or stat.S_ISLNK(system_python_stat.st_mode)
    ):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control 与 guest Python 必须是普通可执行文件",
        )
    control = control_python.parent.parent
    probe = _probe_control_python(control_python)
    metadata = _metadata_from_probe(control_python, probe)
    verify_control_pyvenv(
        control / "pyvenv.cfg",
        expected_version=metadata.version,
    )
    system_hash = _sha256_file(_SYSTEM_PYTHON)
    if (
        control_python_stat.st_size != system_python_stat.st_size
        or _sha256_file(control_python) != system_hash
    ):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "control Python 不是固定 guest executable 的逐字节副本",
        )
    stdlib = compute_python_stdlib_tree_digest(_SYSTEM_STDLIB)
    base_lookup = Path(GUEST_PYTHON_BASE_EXECUTABLE)
    try:
        base_stat = base_lookup.lstat()
        base_link_target = os.readlink(base_lookup)
    except OSError as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "固定 guest base executable symlink 不可读",
        ) from exc
    base_resolved_guest, base_resolved_host = resolve_guest_regular_file(
        _DEFAULT_GUEST_ROOT,
        PurePosixPath(GUEST_PYTHON_BASE_EXECUTABLE),
    )
    if (
        not stat.S_ISLNK(base_stat.st_mode)
        or base_link_target != "python3.12"
        or base_resolved_guest.as_posix() != GUEST_PYTHON_EXECUTABLE
        or base_resolved_host != _SYSTEM_PYTHON
    ):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "固定 guest base executable symlink 身份不匹配",
        )
    return _CurrentPythonBase(
        runtime=metadata,
        executable=RuntimePythonExecutableIdentity(
            path=GUEST_PYTHON_EXECUTABLE,
            resolved_path=GUEST_PYTHON_EXECUTABLE,
            sha256=system_hash,
            size=system_python_stat.st_size,
            mode="0755",
        ),
        base_executable=RuntimePythonBaseExecutableIdentity(
            path=GUEST_PYTHON_BASE_EXECUTABLE,
            link_target="python3.12",
            resolved_path=GUEST_PYTHON_EXECUTABLE,
            sha256=system_hash,
            size=system_python_stat.st_size,
            mode="0755",
        ),
        stdlib=RuntimePythonStdlibIdentity(
            root=GUEST_PYTHON_STDLIB,
            projection=PYTHON_STDLIB_PROJECTION,
            digest_algorithm=PYTHON_STDLIB_DIGEST_ALGORITHM,
            digest=stdlib.digest,
            entry_count=stdlib.entry_count,
            regular_bytes=stdlib.regular_bytes,
        ),
    )


def build_python_dependencies(
    control_python: Path,
    *,
    wheels: Sequence[RuntimeWheelDependency],
) -> RuntimePythonDependencies:
    """从实际 control venv 和固定 guest base 生成 Python 契约。"""
    current = _current_python_base(control_python)
    return RuntimePythonDependencies(
        deployment=ROOTFS_PYTHON_DEPLOYMENT,
        guest_paths=RuntimePythonGuestPaths(
            executable=GUEST_PYTHON_EXECUTABLE,
            base_executable=GUEST_PYTHON_BASE_EXECUTABLE,
            base_prefix=GUEST_PYTHON_BASE_PREFIX,
            stdlib=GUEST_PYTHON_STDLIB,
            venv_home=GUEST_PYTHON_VENV_HOME,
        ),
        runtime=current.runtime,
        executable=current.executable,
        base_executable=current.base_executable,
        stdlib=current.stdlib,
        elf=_elf_contract(),
        wheels=tuple(wheels),
    )


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeDependenciesError(
                "RUNTIME_MANIFEST_INVALID",
                "runtime dependencies 包含重复字段",
            )
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> object:
    raise RuntimeDependenciesError(
        "RUNTIME_MANIFEST_INVALID",
        f"runtime dependencies 包含非标准常量: {value}",
    )


def load_runtime_dependencies(path: Path) -> RuntimeDependencies:
    """从普通文件严格解析 dependencies schema v1。"""
    try:
        path_stat = path.lstat()
        if (
            not stat.S_ISREG(path_stat.st_mode)
            or path_stat.st_size > _MAX_DEPENDENCIES_BYTES
        ):
            raise RuntimeDependenciesError(
                "RUNTIME_MANIFEST_INVALID",
                "runtime dependencies 必须是大小受限的普通文件",
            )
        parsed = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_json_constant,
        )
        return RuntimeDependencies.model_validate(parsed)
    except RuntimeDependenciesError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValidationError) as exc:
        raise RuntimeDependenciesError(
            "RUNTIME_MANIFEST_INVALID",
            "runtime dependencies 无法读取或不符合 schema",
        ) from exc


def _verify_recorded_elf_file(expected: RuntimeFileIdentity) -> None:
    """以已绑定 executable hash 为根，复核记录的 ELF 文件终端身份。"""
    current = _file_identity(expected.path)
    fields = ("path", "resolved_path", "sha256", "size", "mode")
    if any(getattr(current, field) != getattr(expected, field) for field in fields):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "当前 rootfs ELF 文件与 prefix contract 不一致",
        )


def verify_runtime_dependencies(prefix: Path) -> RuntimeDependencies:
    """校验 prefix contract 与当前 guest base Python 完全一致。"""
    dependencies = load_runtime_dependencies(
        prefix / DEFAULT_DEPENDENCIES_RELATIVE_PATH.as_posix(),
    )
    control_python = prefix / "runtime/control/bin/python"
    current = _current_python_base(control_python)
    expected = dependencies.python
    if (
        current.runtime != expected.runtime
        or current.executable != expected.executable
        or current.base_executable != expected.base_executable
        or current.stdlib != expected.stdlib
    ):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "当前 rootfs Python/stdlib/ELF 与 prefix contract 不一致",
        )
    _verify_recorded_elf_file(expected.elf.interpreter)
    for needed in expected.elf.needed:
        _verify_recorded_elf_file(needed)
    if (
        dependencies.system.machine != dependencies.python.runtime.machine
        or dependencies.system.soabi != dependencies.python.runtime.soabi
    ):
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "system ABI 与 Python contract 不一致",
        )
    return dependencies


__all__ = [
    "DEFAULT_DEPENDENCIES_RELATIVE_PATH",
    "DEPENDENCIES_SCHEMA_VERSION",
    "GUEST_PYTHON_BASE_EXECUTABLE",
    "GUEST_PYTHON_BASE_PREFIX",
    "GUEST_PYTHON_EXECUTABLE",
    "GUEST_PYTHON_STDLIB",
    "GUEST_PYTHON_VENV_HOME",
    "PYTHON_STDLIB_DIGEST_ALGORITHM",
    "PYTHON_STDLIB_PROJECTION",
    "ProjectedTreeDigest",
    "ROOTFS_PYTHON_DEPLOYMENT",
    "RuntimeDependencies",
    "RuntimeDependenciesError",
    "RuntimeDistributionBoundary",
    "RuntimeFrontendDependencies",
    "RuntimePythonDependencies",
    "RuntimePythonBaseExecutableIdentity",
    "RuntimeSystemDependencies",
    "RuntimeWheelDependency",
    "build_python_dependencies",
    "compute_python_stdlib_tree_digest",
    "load_runtime_dependencies",
    "normalise_control_pyvenv",
    "resolve_guest_regular_file",
    "verify_control_pyvenv",
    "verify_runtime_dependencies",
]
