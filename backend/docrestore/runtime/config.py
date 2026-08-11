# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux production runtime 的显式路径与进程环境配置。"""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class RuntimeConfigError(RuntimeError):
    """runtime 配置不满足 production fail-closed 契约。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _reject_existing_symlink_chain(path: Path, *, label: str) -> None:
    """拒绝绝对路径中任一已经存在的 symlink 组件。"""
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            current_stat = current.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ValueError(f"{label}无法安全检查") from exc
        if stat.S_ISLNK(current_stat.st_mode):
            raise ValueError(f"{label}不得经过符号链接")


def _normalise_absolute_path(value: object, *, label: str) -> Path:
    """校验外部路径输入并返回不依赖 cwd 的规范绝对路径。"""
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError(f"{label}必须是路径")
    try:
        path = Path(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}不是有效路径") from exc
    if not path.is_absolute():
        raise ValueError(f"{label}必须是绝对路径")
    if ".." in path.parts:
        raise ValueError(f"{label}不得包含 ..")
    _reject_existing_symlink_chain(path, label=label)
    try:
        return path.resolve(strict=False)
    except OSError as exc:
        raise ValueError(f"{label}无法解析") from exc


def _paths_overlap(first: Path, second: Path) -> bool:
    """两个规范绝对路径是否相同或互为祖先。"""
    return (
        first == second or first.is_relative_to(second) or second.is_relative_to(first)
    )


def _require_directory(path: Path, *, label: str) -> None:
    """要求路径是可访问普通目录。"""
    try:
        path_stat = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise ValueError(f"{label} 不存在或不可访问") from exc
    if not stat.S_ISDIR(path_stat.st_mode):
        raise ValueError(f"{label} 必须是目录")


def _require_executable(
    path: Path,
    *,
    label: str,
    writable_roots: Mapping[str, Path],
) -> None:
    """要求显式 interpreter 是可执行普通文件且不位于可写根。"""
    try:
        path_stat = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise ValueError(f"{label} 不存在或不可访问") from exc
    if not stat.S_ISREG(path_stat.st_mode) or not os.access(path, os.X_OK):
        raise ValueError(f"{label} 必须是可执行普通文件")
    if any(
        path == root or path.is_relative_to(root) for root in writable_roots.values()
    ):
        raise ValueError(f"{label} 不得位于可写 root 内")


def _validate_disjoint_roots(prefix: Path, roots: Mapping[str, Path]) -> None:
    """拒绝可写根与 prefix/其他根相同或相互包含。"""
    root_items = tuple(roots.items())
    for name, root in root_items:
        if _paths_overlap(root, prefix):
            raise ValueError(f"{name} 不得与 prefix 重叠")
    for index, (name, root) in enumerate(root_items):
        for other_name, other_root in root_items[index + 1 :]:
            if _paths_overlap(root, other_root):
                raise ValueError(
                    f"可写根不得相同或彼此包含: {name}, {other_name}",
                )


def _open_verified_directory(path: Path) -> int:
    """打开目录并把 path 身份绑定到不跟随 symlink 的 descriptor。"""
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
        descriptor_stat = os.fstat(descriptor)
        path_stat = path.stat(follow_symlinks=False)
    except OSError as exc:
        if "descriptor" in locals():
            os.close(descriptor)
        raise RuntimeConfigError(
            "RUNTIME_STORAGE_INVALID",
            "无法安全打开 runtime 可写根",
        ) from exc
    if (
        not stat.S_ISDIR(descriptor_stat.st_mode)
        or not stat.S_ISDIR(path_stat.st_mode)
        or (descriptor_stat.st_dev, descriptor_stat.st_ino)
        != (path_stat.st_dev, path_stat.st_ino)
    ):
        os.close(descriptor)
        raise RuntimeConfigError(
            "RUNTIME_STORAGE_INVALID",
            "runtime 可写根身份不稳定",
        )
    return descriptor


def _directory_identity(descriptor: int) -> tuple[int, int]:
    """返回打开目录的设备与 inode 身份。"""
    directory_stat = os.fstat(descriptor)
    return directory_stat.st_dev, directory_stat.st_ino


def _write_all(descriptor: int, payload: bytes) -> None:
    """完整写入探针 payload；零长度写视为存储失败。"""
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("runtime writable-root probe write failed")
        remaining = remaining[written:]


def _close_descriptor(descriptor: int) -> OSError | None:
    """关闭探针 descriptor，并把清理错误交还主路径统一处理。"""
    try:
        os.close(descriptor)
    except OSError as exc:
        return exc
    return None


def _remove_and_sync_probe(
    directory_descriptor: int,
    probe_name: str,
) -> OSError | None:
    """删除已创建探针并持久化目录项更新。"""
    failure: OSError | None = None
    try:
        os.unlink(probe_name, dir_fd=directory_descriptor)
    except OSError as exc:
        failure = exc
    try:
        os.fsync(directory_descriptor)
    except OSError as exc:
        if failure is None:
            failure = exc
    return failure


def _probe_writable_directory(descriptor: int) -> None:
    """通过真实 write/fsync/unlink 证明一个已打开根可安全持久化。"""
    probe_name = f".docrestore-write-probe-{secrets.token_hex(16)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW
    probe_descriptor: int | None = None
    failure: OSError | None = None
    try:
        probe_descriptor = os.open(
            probe_name,
            flags,
            0o600,
            dir_fd=descriptor,
        )
        _write_all(probe_descriptor, b"docrestore-runtime-write-probe\n")
        os.fsync(probe_descriptor)
    except OSError as exc:
        failure = exc
    if probe_descriptor is not None:
        close_failure = _close_descriptor(probe_descriptor)
        cleanup_failure = _remove_and_sync_probe(descriptor, probe_name)
        failure = failure or close_failure or cleanup_failure
    if failure is not None:
        raise RuntimeConfigError(
            "RUNTIME_STORAGE_INVALID",
            "runtime 可写根持久化探测失败",
        ) from failure


class RuntimeSettings(BaseModel):
    """production host 的全部固定文件系统边界。

    模型在构造时只做无副作用校验；目录创建由 :meth:`prepare_directories`
    显式执行，确保调用方能先得到完整的边界错误，再进入组装阶段。
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    prefix: Path
    db_root: Path
    inputs_root: Path
    outputs_root: Path
    tasks_root: Path
    models_root: Path
    cache_root: Path
    logs_root: Path
    config_root: Path
    paddle_python: Path
    paddle_server_python: Path
    paddle_server_backend_config_name: str
    paddle_server_port: int = Field(default=8119, ge=1, le=65535)
    deepseek_python: Path | None = None
    deepseek_vendor_path: Path | None = None
    deepseek_control_package_path: Path | None = None
    manifest_path: Path | None = None
    bind_host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=0, le=65535)
    graceful_shutdown_timeout: int = Field(default=30, ge=1, le=300)

    _PATH_FIELDS: ClassVar[tuple[str, ...]] = (
        "prefix",
        "db_root",
        "inputs_root",
        "outputs_root",
        "tasks_root",
        "models_root",
        "cache_root",
        "logs_root",
        "config_root",
        "paddle_python",
        "paddle_server_python",
        "deepseek_python",
        "deepseek_vendor_path",
        "deepseek_control_package_path",
        "manifest_path",
    )
    _ROOT_FIELDS: ClassVar[tuple[str, ...]] = (
        "db_root",
        "inputs_root",
        "outputs_root",
        "tasks_root",
        "models_root",
        "cache_root",
        "logs_root",
        "config_root",
    )
    _LOOPBACK_HOSTS: ClassVar[frozenset[str]] = frozenset(
        {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"},
    )

    @field_validator(*_PATH_FIELDS, mode="before")
    @classmethod
    def _validate_path(cls, value: object, info: object) -> Path | None:
        """所有显式路径必须在使用 cwd 解析前就是绝对路径。"""
        if value is None:
            return None
        field_name = getattr(info, "field_name", "runtime path")
        return _normalise_absolute_path(value, label=str(field_name))

    @field_validator("bind_host")
    @classmethod
    def _validate_bind_host(cls, value: str) -> str:
        """W1 production host 只允许固定环回地址。"""
        normalized = value.strip().lower()
        if normalized not in cls._LOOPBACK_HOSTS:
            raise ValueError("production runtime 只允许绑定 loopback")
        return normalized

    @field_validator("paddle_server_backend_config_name")
    @classmethod
    def _validate_backend_config_name(cls, value: str) -> str:
        """backend config 只能按 manifest 内的安全 basename 选择。"""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
            raise ValueError("Paddle backend config name 格式无效")
        if Path(value).name != value or Path(value).suffix.lower() not in {
            ".json",
            ".yaml",
            ".yml",
        }:
            raise ValueError("Paddle backend config name 必须是 JSON/YAML basename")
        return value

    @model_validator(mode="after")
    def _validate_boundaries(self) -> Self:
        """验证 prefix、manifest 与八个可写根的互斥关系。"""
        _require_directory(self.prefix, label="prefix")

        manifest_path = self.manifest_path
        if manifest_path is None:
            manifest_path = (
                self.prefix / "share/docrestore/runtime-manifest.json"
            ).resolve(strict=False)
            object.__setattr__(self, "manifest_path", manifest_path)
        if manifest_path == self.prefix or not manifest_path.is_relative_to(
            self.prefix,
        ):
            raise ValueError("manifest 必须严格位于 prefix 内")

        roots = self.root_mapping
        _validate_disjoint_roots(self.prefix, roots)
        self._validate_runtime_resources(roots)
        if self.port != 0 and self.port == self.paddle_server_port:
            raise ValueError("API port 与 Paddle server port 不得相同")
        return self

    def _validate_runtime_resources(self, roots: Mapping[str, Path]) -> None:
        """校验显式 OCR interpreter/vendor，禁止退回 PATH/Conda/源码搜索。"""
        for label, executable in (
            ("paddle_python", self.paddle_python),
            ("paddle_server_python", self.paddle_server_python),
            ("deepseek_python", self.deepseek_python),
        ):
            if executable is None:
                continue
            _require_executable(
                executable,
                label=label,
                writable_roots=roots,
            )

        deepseek_values = (
            self.deepseek_python,
            self.deepseek_vendor_path,
            self.deepseek_control_package_path,
        )
        if any(value is not None for value in deepseek_values) and not all(
            value is not None for value in deepseek_values
        ):
            raise ValueError("DeepSeek production 路径必须全部声明或全部省略")
        for label, directory in (
            ("deepseek_vendor_path", self.deepseek_vendor_path),
            (
                "deepseek_control_package_path",
                self.deepseek_control_package_path,
            ),
        ):
            if directory is None:
                continue
            _require_directory(directory, label=label)
            if any(_paths_overlap(directory, root) for root in roots.values()):
                raise ValueError(f"{label} 不得与可写 root 重叠")

    @property
    def root_mapping(self) -> dict[str, Path]:
        """返回稳定名称到八个可写根的副本。"""
        return {name: getattr(self, name) for name in self._ROOT_FIELDS}

    @property
    def writable_roots(self) -> tuple[Path, ...]:
        """按固定顺序返回八个可写根。"""
        return tuple(self.root_mapping.values())

    @property
    def db_path(self) -> Path:
        """SQLite 主文件的唯一 production 路径。"""
        return self.db_root / "docrestore.db"

    @property
    def temp_root(self) -> Path:
        """Python/第三方临时文件的固定根。"""
        return self.cache_root / "tmp"

    def prepare_directories(self) -> None:
        """创建根、验证实体互斥与持久化能力，再创建 cache 子目录。"""
        root_descriptors: list[int] = []
        try:
            for directory in self.writable_roots:
                try:
                    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                    _reject_existing_symlink_chain(
                        directory,
                        label="runtime 可写目录",
                    )
                except (OSError, ValueError) as exc:
                    raise RuntimeConfigError(
                        "RUNTIME_STORAGE_INVALID",
                        "无法创建或安全验证 runtime 可写目录",
                    ) from exc
                root_descriptors.append(_open_verified_directory(directory))

            identities = tuple(
                _directory_identity(descriptor) for descriptor in root_descriptors
            )
            if len(identities) != len(set(identities)):
                raise RuntimeConfigError(
                    "RUNTIME_STORAGE_INVALID",
                    "runtime 可写根不得指向同一目录实体",
                )
            for descriptor in root_descriptors:
                _probe_writable_directory(descriptor)
        finally:
            for descriptor in root_descriptors:
                os.close(descriptor)

        cache_directories = (
            self.temp_root,
            self.cache_root / "xdg",
            self.cache_root / "xdg-data",
            self.cache_root / "xdg-state",
            self.cache_root / "huggingface",
            self.cache_root / "torch",
            self.cache_root / "paddle",
            self.cache_root / "paddlex",
            self.cache_root / "vllm",
            self.cache_root / "triton",
            self.cache_root / "cuda",
            self.cache_root / "matplotlib",
            self.cache_root / "numba",
            self.config_root / "vllm",
        )
        for directory in cache_directories:
            try:
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                _reject_existing_symlink_chain(directory, label="runtime 可写目录")
                directory_stat = directory.stat(follow_symlinks=False)
            except (OSError, ValueError) as exc:
                raise RuntimeConfigError(
                    "RUNTIME_STORAGE_INVALID",
                    "无法创建或安全验证 runtime 可写目录",
                ) from exc
            if not stat.S_ISDIR(directory_stat.st_mode):
                raise RuntimeConfigError(
                    "RUNTIME_STORAGE_INVALID",
                    "runtime 可写根不是目录",
                )

    def configure_environment(self) -> Mapping[str, str]:
        """在导入应用前固定所有已知文件写入环境。

        返回值只用于测试和诊断断言；不包含 API token 等 secret。
        """
        self.prepare_directories()
        inherited_no_proxy = (
            os.environ.get("NO_PROXY", ""),
            os.environ.get("no_proxy", ""),
        )
        no_proxy_entries = dict.fromkeys(
            (
                "localhost",
                "127.0.0.1",
                "::1",
                *(
                    entry.strip()
                    for raw in inherited_no_proxy
                    for entry in raw.split(",")
                    if entry.strip()
                ),
            ),
        )
        loopback_no_proxy = ",".join(no_proxy_entries)
        environment = {
            "DOCRESTORE_RUNTIME_PREFIX": str(self.prefix),
            "DOCRESTORE_RUNTIME_MANIFEST": str(self.manifest_path),
            "DOCRESTORE_DB_ROOT": str(self.db_root),
            "DOCRESTORE_INPUTS_ROOT": str(self.inputs_root),
            "DOCRESTORE_WORK_ROOT": str(self.outputs_root),
            "DOCRESTORE_TASKS_ROOT": str(self.tasks_root),
            "DOCRESTORE_MODELS_ROOT": str(self.models_root),
            "DOCRESTORE_CACHE_ROOT": str(self.cache_root),
            "DOCRESTORE_LOGS_ROOT": str(self.logs_root),
            "DOCRESTORE_CONFIG_ROOT": str(self.config_root),
            "DOCRESTORE_LLM_TIMING_LOG": str(
                self.logs_root / "llm_timing.log",
            ),
            "DOCRESTORE_BIND_HOST": self.bind_host,
            # worker/client 与托管 ppocr-server 之间是环回流量；必须
            # 显式绕过宿主 http(s)_proxy，不依赖调用者 shell 恰好配置。
            "NO_PROXY": loopback_no_proxy,
            "no_proxy": loopback_no_proxy,
            "TMPDIR": str(self.temp_root),
            "TMP": str(self.temp_root),
            "TEMP": str(self.temp_root),
            "XDG_CACHE_HOME": str(self.cache_root / "xdg"),
            "XDG_CONFIG_HOME": str(self.config_root),
            "XDG_DATA_HOME": str(self.cache_root / "xdg-data"),
            "XDG_STATE_HOME": str(self.cache_root / "xdg-state"),
            "HF_HOME": str(self.cache_root / "huggingface"),
            "HF_HUB_CACHE": str(self.cache_root / "huggingface/hub"),
            "HUGGINGFACE_HUB_CACHE": str(
                self.cache_root / "huggingface/hub",
            ),
            "TRANSFORMERS_CACHE": str(
                self.cache_root / "huggingface/transformers",
            ),
            "TORCH_HOME": str(self.cache_root / "torch"),
            "PADDLE_HOME": str(self.cache_root / "paddle"),
            "PADDLE_PDX_CACHE_HOME": str(self.cache_root / "paddlex"),
            "VLLM_CACHE_ROOT": str(self.cache_root / "vllm"),
            "VLLM_CONFIG_ROOT": str(self.config_root / "vllm"),
            "TRITON_CACHE_DIR": str(self.cache_root / "triton"),
            "CUDA_CACHE_PATH": str(self.cache_root / "cuda"),
            "MPLCONFIGDIR": str(self.cache_root / "matplotlib"),
            "NUMBA_CACHE_DIR": str(self.cache_root / "numba"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
        os.environ.update(environment)
        for inherited_name in (
            "CONDA_DEFAULT_ENV",
            "CONDA_PREFIX",
            "LD_AUDIT",
            "LD_LIBRARY_PATH",
            "LD_PRELOAD",
            "PYTHONHOME",
            "PYTHONPATH",
            "VIRTUAL_ENV",
        ):
            os.environ.pop(inherited_name, None)
        # tempfile 会缓存第一次解析结果；只改 TMPDIR 不足以约束后续调用。
        tempfile.tempdir = str(self.temp_root)
        return dict(environment)


__all__ = ["RuntimeConfigError", "RuntimeSettings"]
