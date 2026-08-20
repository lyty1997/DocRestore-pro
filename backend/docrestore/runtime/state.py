# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Production runtime readiness 的线程安全状态机与公开上下文。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
import re
from threading import RLock

from docrestore.runtime.config import RuntimeSettings
from docrestore.runtime.manifest import RuntimeManifest, RuntimeModelManifest


READINESS_SCHEMA_VERSION = 1
_SAFE_VALUE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}$")
_REQUIRED_RUNTIME_VERSION_KEYS: dict[str, frozenset[str]] = {
    "paddle": frozenset({"paddleocr", "paddlex", "paddlepaddle"}),
    "deepseek": frozenset({"torch", "transformers", "vllm"}),
}
_LEGACY_REQUIRED_ENGINE = "paddle"


class RuntimeStatus(StrEnum):
    """readiness 顶层状态。"""

    STARTING = "starting"
    READY = "ready"
    FAILED = "failed"
    STOPPING = "stopping"


class RuntimeCode(StrEnum):
    """runtime 对外稳定码；不承载异常原文。"""

    STARTING = "RUNTIME_STARTING"
    READY = "RUNTIME_READY"
    STOPPING = "RUNTIME_STOPPING"
    MANIFEST_INVALID = "RUNTIME_MANIFEST_INVALID"
    VERSION_MISMATCH = "RUNTIME_VERSION_MISMATCH"
    STORAGE_INVALID = "RUNTIME_STORAGE_INVALID"
    FRONTEND_INVALID = "RUNTIME_FRONTEND_INVALID"
    OCR_INIT_FAILED = "OCR_INIT_FAILED"
    OCR_RUNTIME_UNAVAILABLE = "OCR_RUNTIME_UNAVAILABLE"
    MODEL_VERSION_MISMATCH = "MODEL_VERSION_MISMATCH"
    ALREADY_RUNNING = "RUNTIME_ALREADY_RUNNING"
    START_FAILED = "RUNTIME_START_FAILED"
    SHUTDOWN_FAILED = "RUNTIME_SHUTDOWN_FAILED"


_FAILURE_CODES = frozenset(
    {
        RuntimeCode.MANIFEST_INVALID,
        RuntimeCode.VERSION_MISMATCH,
        RuntimeCode.STORAGE_INVALID,
        RuntimeCode.FRONTEND_INVALID,
        RuntimeCode.OCR_INIT_FAILED,
        RuntimeCode.OCR_RUNTIME_UNAVAILABLE,
        RuntimeCode.MODEL_VERSION_MISMATCH,
        RuntimeCode.ALREADY_RUNNING,
        RuntimeCode.START_FAILED,
        RuntimeCode.SHUTDOWN_FAILED,
    },
)


class RuntimeStateTransitionError(RuntimeError):
    """非法状态迁移或不安全 readiness 数据。"""


def _safe_public_value(value: str, *, label: str) -> str:
    """只允许版本/组件标识，不接受路径和自由格式错误文本。"""
    if not _SAFE_VALUE_PATTERN.fullmatch(value):
        raise RuntimeStateTransitionError(f"{label}不是安全稳定标识")
    return value


class RuntimeState:
    """单个 runtime instance 的 readiness 状态机。"""

    def __init__(self, manifest: RuntimeManifest) -> None:
        self._manifest = manifest
        self._status = RuntimeStatus.STARTING
        self._code = RuntimeCode.STARTING
        self._components: dict[str, dict[str, str]] = {}
        self._starting_components: set[str] = set()
        self._lock = RLock()

    @property
    def status(self) -> RuntimeStatus:
        """返回当前状态。"""
        with self._lock:
            return self._status

    @property
    def code(self) -> RuntimeCode:
        """返回当前稳定码。"""
        with self._lock:
            return self._code

    def snapshot(self) -> dict[str, object]:
        """返回固定 schema 的独立 JSON 数据，不包含路径或异常。"""
        with self._lock:
            components = [
                {
                    "name": name,
                    "status": (
                        "starting"
                        if name in self._starting_components
                        else (
                            "unavailable"
                            if self._code
                            is RuntimeCode.OCR_RUNTIME_UNAVAILABLE
                            else "ready"
                        )
                    ),
                    "runtime_versions": dict(sorted(versions.items())),
                }
                for name, versions in sorted(self._components.items())
            ]
            models = [
                {
                    "engine": model.engine,
                    "id": model.id,
                    "revision": model.revision,
                    "manifest_digest": model.manifest_digest,
                    "required": model.required,
                    "status": self._model_status_locked(model),
                }
                for model in self._manifest.models
            ]
            return {
                "schema_version": READINESS_SCHEMA_VERSION,
                "status": self._status.value,
                "code": self._code.value,
                "build": self._manifest.build.model_dump(mode="json"),
                "protocols": self._manifest.protocols.model_dump(mode="json"),
                "frontend": {
                    "version": self._manifest.frontend.version,
                    "digest": self._manifest.frontend.digest,
                },
                "components": components,
                "models": models,
            }

    @staticmethod
    def _model_identity_matches(
        model: RuntimeModelManifest,
        versions: Mapping[str, str],
    ) -> bool:
        """要求 worker 同时握手 model id、revision 与物料摘要。"""
        return (
            versions.get("model_id") == model.id
            and versions.get("model_revision") == model.revision
            and versions.get("model_manifest_digest")
            == model.manifest_digest
        )

    def _model_status_locked(self, model: RuntimeModelManifest) -> str:
        """在已持有状态锁时派生单个 model 的真实握手状态。"""
        if model.engine in self._starting_components:
            return "starting"
        if self._code is RuntimeCode.OCR_RUNTIME_UNAVAILABLE:
            return "unavailable"
        versions = self._components.get(model.engine)
        if versions is None:
            if self._status is RuntimeStatus.FAILED:
                return "unavailable"
            return "starting"
        if self._model_identity_matches(model, versions):
            return "ready"
        return "unavailable"

    def _required_models_ready_locked(self) -> bool:
        """在已持有状态锁时检查所有 required model 的精确握手。"""
        if not self._manifest.models:
            return (
                _LEGACY_REQUIRED_ENGINE in self._components
                and _LEGACY_REQUIRED_ENGINE not in self._starting_components
            )
        return all(
            model.engine not in self._starting_components
            and self._model_identity_matches(
                model, self._components.get(model.engine, {}),
            )
            for model in self._manifest.models
            if model.required
        )

    def _refresh_readiness_locked(self) -> None:
        """在已持有状态锁时从全部 required 握手派生顶层状态。"""
        if self._status in {RuntimeStatus.FAILED, RuntimeStatus.STOPPING}:
            return
        if self._required_models_ready_locked():
            self._status = RuntimeStatus.READY
            self._code = RuntimeCode.READY
            return
        self._status = RuntimeStatus.STARTING
        self._code = RuntimeCode.STARTING

    def mark_ready(
        self,
        component_name: str,
        runtime_versions: Mapping[str, str],
    ) -> None:
        """记录成功握手的组件，再从全部 required 结果派生顶层状态。"""
        safe_name: str | None = None
        try:
            safe_name = _safe_public_value(
                component_name,
                label="component_name",
            )
            if not runtime_versions:
                raise RuntimeStateTransitionError("runtime_versions 不能为空")
            safe_versions = {
                _safe_public_value(name, label="runtime version name"):
                _safe_public_value(version, label="runtime version")
                for name, version in runtime_versions.items()
            }
            declared_workers = self._manifest.protocols.workers
            if safe_name not in declared_workers:
                raise RuntimeStateTransitionError("组件未在 manifest 声明")
            required_keys = _REQUIRED_RUNTIME_VERSION_KEYS.get(safe_name)
            if required_keys is None or not required_keys.issubset(safe_versions):
                raise RuntimeStateTransitionError("worker 版本握手字段不完整")
            required_model = next(
                (
                    model
                    for model in self._manifest.models
                    if model.required and model.engine == safe_name
                ),
                None,
            )
            if required_model is not None and not self._model_identity_matches(
                required_model,
                safe_versions,
            ):
                raise RuntimeStateTransitionError("模型身份与 manifest 不一致")
        except (RuntimeStateTransitionError, TypeError):
            with self._lock:
                if self._status is not RuntimeStatus.STOPPING:
                    self._status = RuntimeStatus.FAILED
                    self._code = RuntimeCode.MODEL_VERSION_MISMATCH
                    # ready 后重建的同一组件握手失败时，旧版本/模型
                    # 证据已不再代表当前进程，必须 fail-close 撤销。
                    # 其他组件的已验证事实保留，不被本组件带失效。
                    if safe_name is not None:
                        self._components.pop(safe_name, None)
                        self._starting_components.discard(safe_name)
            raise
        with self._lock:
            if self._status in {RuntimeStatus.FAILED, RuntimeStatus.STOPPING}:
                raise RuntimeStateTransitionError(
                    "failed/stopping runtime 不能重新标记 ready",
                )
            self._components[safe_name] = safe_versions
            self._starting_components.discard(safe_name)
            self._refresh_readiness_locked()

    def mark_starting(self, component_name: str) -> None:
        """组件切换期间暂时撤销 readiness，并保留既有握手供诊断。"""
        safe_name = _safe_public_value(
            component_name,
            label="component_name",
        )
        with self._lock:
            if self._status in {RuntimeStatus.FAILED, RuntimeStatus.STOPPING}:
                raise RuntimeStateTransitionError(
                    "failed/stopping runtime 不能重新标记 starting",
                )
            if safe_name not in self._manifest.protocols.workers:
                raise RuntimeStateTransitionError("组件未在 manifest 声明")
            if safe_name not in self._components:
                raise RuntimeStateTransitionError("未就绪组件不能进入切换态")
            self._starting_components.add(safe_name)
            self._status = RuntimeStatus.STARTING
            self._code = RuntimeCode.STARTING

    def mark_failed(self, code: RuntimeCode | str) -> None:
        """记录稳定失败码；调用方不得传入 exception 或错误消息。"""
        try:
            stable_code = RuntimeCode(code)
        except ValueError as exc:
            raise RuntimeStateTransitionError("未知 runtime 稳定码") from exc
        if stable_code not in _FAILURE_CODES:
            raise RuntimeStateTransitionError("mark_failed 只接受失败稳定码")
        with self._lock:
            if self._status is RuntimeStatus.STOPPING:
                raise RuntimeStateTransitionError(
                    "stopping runtime 不能改写为 failed",
                )
            self._status = RuntimeStatus.FAILED
            self._code = stable_code
            self._starting_components.clear()

    def mark_stopping(self) -> None:
        """幂等进入 stopping；该状态不允许再恢复 ready。"""
        with self._lock:
            self._status = RuntimeStatus.STOPPING
            self._code = RuntimeCode.STOPPING
            self._starting_components.clear()


@dataclass(frozen=True, slots=True)
class RuntimeContext:
    """由 host 注入 FastAPI 的 production-only 上下文。"""

    settings: RuntimeSettings
    manifest: RuntimeManifest
    state: RuntimeState
    frontend_dir: Path

    def snapshot(self) -> dict[str, object]:
        """代理 readiness 快照，API 无需耦合内部 state 字段。"""
        return self.state.snapshot()

    def mark_ready(
        self,
        component_name: str,
        runtime_versions: Mapping[str, str],
    ) -> None:
        """代理组件 ready 迁移。"""
        self.state.mark_ready(component_name, runtime_versions)

    def mark_starting(self, component_name: str) -> None:
        """代理组件切换态迁移。"""
        self.state.mark_starting(component_name)

    def mark_failed(self, code: RuntimeCode | str) -> None:
        """代理稳定失败迁移。"""
        self.state.mark_failed(code)

    def mark_stopping(self) -> None:
        """代理 stopping 迁移。"""
        self.state.mark_stopping()


__all__ = [
    "READINESS_SCHEMA_VERSION",
    "RuntimeCode",
    "RuntimeContext",
    "RuntimeState",
    "RuntimeStateTransitionError",
    "RuntimeStatus",
]
