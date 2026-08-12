# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux production runtime 的前台 host 与离线安装校验入口。"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
from types import TracebackType
from typing import cast

from pydantic import ValidationError

from docrestore.runtime.config import RuntimeConfigError, RuntimeSettings
from docrestore.runtime.dependencies import (
    RuntimeDependenciesError,
    verify_runtime_dependencies,
)
from docrestore.runtime.manifest import (
    CONFIG_RELEASE_ROOT,
    RuntimeManifestError,
    VerifiedRuntimeManifest,
    WORKER_RELEASE_PATHS,
    manifest_public_summary,
    verify_runtime_manifest,
)
from docrestore.runtime.state import RuntimeCode, RuntimeContext, RuntimeState


class RuntimeHostError(RuntimeError):
    """host 组装或单实例所有权失败。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _require_safe_lease_inode(descriptor: int) -> None:
    """任何 lease 修改前要求独占 link 且由当前有效用户拥有。"""
    lease_stat = os.fstat(descriptor)
    if (
        not stat.S_ISREG(lease_stat.st_mode)
        or lease_stat.st_nlink != 1
        or lease_stat.st_uid != os.geteuid()
    ):
        raise RuntimeHostError(
            RuntimeCode.STORAGE_INVALID.value,
            "runtime host lease inode 不安全",
        )


class RuntimeHostLease:
    """由 Linux ``flock`` 内核持有的单实例 lease。

    lock inode 保留在 ``tasks_root``，但退出时清空诊断内容并释放 flock。进程被
    SIGKILL 时内核同样释放锁；下一实例拿到锁后覆盖旧 PID/build_id，不执行任何
    按进程名扫描或未经归属证明的 stale kill。
    """

    def __init__(self, tasks_root: Path, *, build_id: str) -> None:
        self._path = tasks_root / "runtime-host.lock"
        self._build_id = build_id
        self._descriptor: int | None = None

    @property
    def acquired(self) -> bool:
        """当前对象是否持有 lease。"""
        return self._descriptor is not None

    def acquire(self) -> None:
        """非阻塞获取排他锁并写入无路径诊断记录。"""
        if self._descriptor is not None:
            raise RuntimeHostError(
                RuntimeCode.ALREADY_RUNNING.value,
                "runtime host lease 已由当前对象持有",
            )
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
        try:
            descriptor = os.open(self._path, flags, 0o600)
            _require_safe_lease_inode(descriptor)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeHostError(
                    RuntimeCode.ALREADY_RUNNING.value,
                    "已有 runtime host 持有 tasks-root lease",
                ) from exc
            _require_safe_lease_inode(descriptor)
            os.fchmod(descriptor, 0o600)
            payload = json.dumps(
                {
                    "schema_version": 1,
                    "pid": os.getpid(),
                    "build_id": self._build_id,
                },
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("ascii")
            os.ftruncate(descriptor, 0)
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.write(descriptor, payload)
            os.fsync(descriptor)
        except RuntimeHostError:
            if "descriptor" in locals():
                os.close(descriptor)
            raise
        except OSError as exc:
            if "descriptor" in locals():
                os.close(descriptor)
            raise RuntimeHostError(
                RuntimeCode.STORAGE_INVALID.value,
                "无法安全获取 runtime host lease",
            ) from exc
        self._descriptor = descriptor

    def release(self) -> None:
        """清空诊断记录并释放 lease；可重复调用。"""
        descriptor = self._descriptor
        if descriptor is None:
            return
        self._descriptor = None
        try:
            _require_safe_lease_inode(descriptor)
            os.ftruncate(descriptor, 0)
            os.fsync(descriptor)
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def __enter__(self) -> RuntimeHostLease:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc, traceback
        self.release()


def _parser() -> argparse.ArgumentParser:
    """构造稳定 CLI；verify 模式只要求 prefix。"""
    parser = argparse.ArgumentParser(prog="runtime-host")
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--verify-install", action="store_true")
    parser.add_argument("--json", action="store_true", dest="json_output")
    parser.add_argument("--foreground", action="store_true")
    parser.add_argument("--host", default="127.0.0.1", dest="bind_host")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument(
        "--graceful-shutdown-timeout",
        default=30,
        type=int,
    )
    parser.add_argument("--db-root", type=Path)
    parser.add_argument("--inputs-root", type=Path)
    parser.add_argument("--outputs-root", type=Path)
    parser.add_argument("--tasks-root", type=Path)
    parser.add_argument("--models-root", type=Path)
    parser.add_argument("--cache-root", type=Path)
    parser.add_argument("--logs-root", type=Path)
    parser.add_argument("--config-root", type=Path)
    parser.add_argument("--paddle-python", type=Path)
    parser.add_argument("--paddle-server-python", type=Path)
    parser.add_argument("--paddle-server-backend-config-name")
    parser.add_argument("--paddle-server-port", default=8119, type=int)
    parser.add_argument("--deepseek-python", type=Path)
    parser.add_argument("--deepseek-vendor-path", type=Path)
    parser.add_argument("--deepseek-control-package-path", type=Path)
    return parser


def _emit(payload: dict[str, object] | str, *, json_output: bool) -> None:
    """不经 logging 输出一条稳定结果；调用方保证 payload 不含路径/异常。"""
    if json_output:
        body = (
            payload
            if isinstance(payload, dict)
            else {
                "schema_version": 1,
                "status": "failed",
                "code": payload,
            }
        )
        sys.stdout.write(
            json.dumps(
                body,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n",
        )
        return
    code = (
        payload.get("code", "RUNTIME_START_FAILED")
        if isinstance(payload, dict)
        else payload
    )
    sys.stderr.write(f"{code}\n")


def _verify_only(args: argparse.Namespace) -> int:
    """执行无 roots 写入、无 HTTP/GPU 的 staging 校验。"""
    try:
        verified = verify_runtime_manifest(args.prefix, args.manifest)
        verify_runtime_dependencies(args.prefix)
    except (RuntimeManifestError, RuntimeDependenciesError) as exc:
        _emit(exc.code, json_output=args.json_output)
        return 2
    except Exception:  # noqa: BLE001 — 顶层不得把路径/异常原文输出给调用方
        _emit("RUNTIME_MANIFEST_INVALID", json_output=args.json_output)
        return 2
    _emit(
        manifest_public_summary(verified.manifest),
        json_output=args.json_output,
    )
    return 0


def _required_root_arguments(args: argparse.Namespace) -> dict[str, Path]:
    """提取 serve 必需 roots；缺一项整体拒绝而不回退 cwd/tmp。"""
    field_to_option = {
        "db_root": "--db-root",
        "inputs_root": "--inputs-root",
        "outputs_root": "--outputs-root",
        "tasks_root": "--tasks-root",
        "models_root": "--models-root",
        "cache_root": "--cache-root",
        "logs_root": "--logs-root",
        "config_root": "--config-root",
    }
    values: dict[str, Path] = {}
    missing = False
    for field_name in field_to_option:
        value = getattr(args, field_name)
        if not isinstance(value, Path):
            missing = True
            continue
        values[field_name] = value
    if missing:
        raise RuntimeHostError(
            RuntimeCode.STORAGE_INVALID.value,
            "serve 模式缺少必需可写根",
        )
    return values


def _required_ocr_arguments(args: argparse.Namespace) -> dict[str, object]:
    """提取生产 Paddle 路径；缺失时不得触发 app 自动探测。"""
    required_path_fields = (
        "paddle_python",
        "paddle_server_python",
    )
    values: dict[str, object] = {}
    missing = False
    for field_name in required_path_fields:
        value = getattr(args, field_name)
        if not isinstance(value, Path):
            missing = True
        else:
            values[field_name] = value
    backend_config_name = args.paddle_server_backend_config_name
    if not isinstance(backend_config_name, str) or not backend_config_name:
        missing = True
    else:
        values["paddle_server_backend_config_name"] = backend_config_name
    if missing:
        raise RuntimeHostError(
            RuntimeCode.START_FAILED.value,
            "serve 模式缺少显式 Paddle runtime 配置",
        )
    values["paddle_server_port"] = args.paddle_server_port
    values["deepseek_python"] = args.deepseek_python
    values["deepseek_vendor_path"] = args.deepseek_vendor_path
    values["deepseek_control_package_path"] = args.deepseek_control_package_path
    return values


def _settings_from_args(args: argparse.Namespace) -> RuntimeSettings:
    """把 argparse 结果交给严格 Pydantic 边界模型。"""
    roots = _required_root_arguments(args)
    ocr_runtime = _required_ocr_arguments(args)
    return RuntimeSettings(
        prefix=args.prefix,
        manifest_path=args.manifest,
        bind_host=args.bind_host,
        port=args.port,
        graceful_shutdown_timeout=args.graceful_shutdown_timeout,
        db_root=roots["db_root"],
        inputs_root=roots["inputs_root"],
        outputs_root=roots["outputs_root"],
        tasks_root=roots["tasks_root"],
        models_root=roots["models_root"],
        cache_root=roots["cache_root"],
        logs_root=roots["logs_root"],
        config_root=roots["config_root"],
        paddle_python=cast(Path, ocr_runtime["paddle_python"]),
        paddle_server_python=cast(
            Path,
            ocr_runtime["paddle_server_python"],
        ),
        paddle_server_backend_config_name=cast(
            str,
            ocr_runtime["paddle_server_backend_config_name"],
        ),
        paddle_server_port=cast(int, ocr_runtime["paddle_server_port"]),
        deepseek_python=cast(
            Path | None,
            ocr_runtime["deepseek_python"],
        ),
        deepseek_vendor_path=cast(
            Path | None,
            ocr_runtime["deepseek_vendor_path"],
        ),
        deepseek_control_package_path=cast(
            Path | None,
            ocr_runtime["deepseek_control_package_path"],
        ),
    )


def _require_isolated_wrapper(settings: RuntimeSettings) -> None:
    """serve 只接受 prefix wrapper 建立的 control Python 隔离边界。"""
    expected_python = settings.prefix / "runtime/control/bin/python"
    if (
        os.environ.get("DOCRESTORE_RUNTIME_WRAPPER") != "1"
        or Path(sys.executable) != expected_python
        or sys.flags.isolated != 1
        or sys.flags.dont_write_bytecode != 1
    ):
        raise RuntimeHostError(
            RuntimeCode.START_FAILED.value,
            "serve 必须经合法 prefix runtime-host wrapper 启动",
        )


def _manifest_worker(
    verified: VerifiedRuntimeManifest,
    worker: str,
) -> str:
    """按协议对应的固定 release 路径解析唯一 worker。"""
    relative_path = WORKER_RELEASE_PATHS[worker].as_posix()
    matches = [
        record.path
        for record in verified.manifest.files
        if record.role == "worker" and record.path == relative_path
    ]
    if len(matches) != 1:
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "manifest 缺少唯一 production worker",
        )
    return str(verified.file_path(matches[0]))


def _optional_manifest_worker(
    verified: VerifiedRuntimeManifest,
    worker: str,
) -> str:
    """未声明 optional protocol 时禁用，否则解析固定 worker 路径。"""
    if worker not in verified.manifest.protocols.workers:
        return ""
    return _manifest_worker(verified, worker)


def _manifest_config_by_name(
    verified: VerifiedRuntimeManifest,
    filename: str,
) -> str:
    """把 CLI basename 绑定到固定 config release 目录的唯一文件。"""
    relative_path = (CONFIG_RELEASE_ROOT / filename).as_posix()
    matches = [
        record.path
        for record in verified.manifest.files
        if record.role == "config" and record.path == relative_path
    ]
    if len(matches) != 1:
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "manifest 缺少唯一 Paddle backend config",
        )
    return str(verified.file_path(matches[0]))


def _resolve_serve_artifacts(
    settings: RuntimeSettings,
    verified: VerifiedRuntimeManifest,
) -> tuple[str, str, str]:
    """在创建可写 roots 前解析 production 所需的精确 artifact。"""
    paddle_worker = _manifest_worker(verified, "paddle")
    paddle_config = _manifest_config_by_name(
        verified,
        settings.paddle_server_backend_config_name,
    )
    deepseek_worker = _optional_manifest_worker(verified, "deepseek")
    deepseek_paths = (
        settings.deepseek_python,
        settings.deepseek_vendor_path,
        settings.deepseek_control_package_path,
    )
    if bool(deepseek_worker) != all(path is not None for path in deepseek_paths):
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "DeepSeek worker 与显式 runtime 路径声明不一致",
        )
    return paddle_worker, paddle_config, deepseek_worker


def _build_production_app(
    settings: RuntimeSettings,
    verified: VerifiedRuntimeManifest,
    context: RuntimeContext,
) -> Callable[..., object]:
    """在 roots/env/logging 均固定后延迟导入应用及其依赖。"""
    from docrestore.api.app import create_app
    from docrestore.pipeline.config import PipelineConfig
    from docrestore.storage.base import StorageArea
    from docrestore.storage.local import LocalFileSystemStorage

    pipeline_config = PipelineConfig(
        db_path=str(settings.db_path),
        debug=False,
    )
    paddle_worker, paddle_config, deepseek_worker = _resolve_serve_artifacts(
        settings,
        verified,
    )
    deepseek_worker_config = deepseek_worker or str(
        settings.prefix / ".disabled/deepseek-worker-not-declared",
    )
    pipeline_config.ocr = pipeline_config.ocr.model_copy(
        update={
            "model_path": str(settings.models_root / "DeepSeek-OCR-2"),
            "ocr_acceleration_profile": "manual",
            "resolved_ocr_acceleration_profile": "production-manifest",
            "ocr_acceleration_reason": "production-runtime-explicit",
            "allowed_providers": tuple(
                {
                    "deepseek": "deepseek",
                    "paddle": "paddle-ocr",
                }[worker]
                for worker in sorted(verified.manifest.protocols.workers)
            ),
            "paddle_python": str(settings.paddle_python),
            "paddle_worker_script": paddle_worker,
            "paddle_server_python": str(settings.paddle_server_python),
            "paddle_server_backend_config": paddle_config,
            "paddle_server_host": "127.0.0.1",
            "paddle_server_port": settings.paddle_server_port,
            "paddle_server_url": (f"http://127.0.0.1:{settings.paddle_server_port}/v1"),
            "deepseek_python": (
                ""
                if settings.deepseek_python is None
                else str(settings.deepseek_python)
            ),
            # 未声明 capability 时仍给绝对不存在路径，避免 DeepSeek engine 的
            # 开发默认值回到 ``scripts/`` 沿源码树搜索。
            "deepseek_worker_script": deepseek_worker_config,
            "deepseek_vendor_path": (
                ""
                if settings.deepseek_vendor_path is None
                else str(settings.deepseek_vendor_path)
            ),
            "deepseek_control_package_path": (
                ""
                if settings.deepseek_control_package_path is None
                else str(settings.deepseek_control_package_path)
            ),
            "production_runtime": True,
        },
    )
    storage = LocalFileSystemStorage(
        {
            StorageArea.UPLOADS: settings.inputs_root,
            StorageArea.OUTPUTS: settings.outputs_root,
        },
    )
    return cast(
        Callable[..., object],
        create_app(
            pipeline_config,
            storage=storage,
            production=True,
            runtime_context=context,
            frontend_dir=verified.frontend_dir,
            auto_configure=False,
        ),
    )


def _require_successful_server_lifecycle(server: object) -> None:
    """把 Uvicorn 收敛的 lifespan 失败状态映射为稳定进程错误。"""
    lifespan = getattr(server, "lifespan", None)
    started = bool(getattr(server, "started", False))
    if bool(getattr(lifespan, "startup_failed", False)) or not started:
        raise RuntimeHostError(
            RuntimeCode.START_FAILED.value,
            "uvicorn runtime host 未成功启动",
        )
    if bool(getattr(lifespan, "shutdown_failed", False)) or bool(
        getattr(lifespan, "error_occurred", False),
    ):
        raise RuntimeHostError(
            RuntimeCode.SHUTDOWN_FAILED.value,
            "uvicorn runtime host 资源关闭失败",
        )


def _serve(
    settings: RuntimeSettings,
    verified: VerifiedRuntimeManifest,
) -> int:
    """持有 lease，并以前台 uvicorn server 运行 production app。"""
    state = RuntimeState(verified.manifest)
    context = RuntimeContext(
        settings=settings,
        manifest=verified.manifest,
        state=state,
        frontend_dir=verified.frontend_dir,
    )
    lease = RuntimeHostLease(
        settings.tasks_root,
        build_id=verified.manifest.build.build_id,
    )
    with lease:
        application = _build_production_app(settings, verified, context)
        import uvicorn

        server_config = uvicorn.Config(
            application,
            host=settings.bind_host,
            port=settings.port,
            lifespan="on",
            timeout_graceful_shutdown=settings.graceful_shutdown_timeout,
        )
        server = uvicorn.Server(server_config)
        try:
            try:
                server.run()
            except KeyboardInterrupt:
                raise
            except (Exception, SystemExit) as exc:
                raise RuntimeHostError(
                    RuntimeCode.START_FAILED.value,
                    "uvicorn runtime host 启动或运行失败",
                ) from exc
            _require_successful_server_lifecycle(server)
        finally:
            context.mark_stopping()
    return 0


def _prepare_serve(
    args: argparse.Namespace,
) -> tuple[
    RuntimeSettings,
    VerifiedRuntimeManifest,
]:
    """先无副作用校验完整边界，再创建 roots、配置环境和日志。"""
    settings = _settings_from_args(args)
    manifest_path = settings.manifest_path
    if manifest_path is None:  # model validator 已填充；该分支保护类型/未来变更。
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "runtime manifest path 未配置",
        )
    verified = verify_runtime_manifest(settings.prefix, manifest_path)
    verify_runtime_dependencies(settings.prefix)
    _require_isolated_wrapper(settings)
    _resolve_serve_artifacts(settings, verified)
    settings.configure_environment()
    try:
        os.chdir(settings.cache_root)
    except OSError as exc:
        raise RuntimeConfigError(
            RuntimeCode.STORAGE_INVALID.value,
            "无法固定 production runtime 工作目录",
        ) from exc

    # 延迟导入：logging 模块会触及 API 脱敏实现，必须晚于 roots/env 固定。
    from docrestore.runtime.logging import install_runtime_log_redaction

    token = os.environ.get("DOCRESTORE_API_TOKEN", "").strip()
    install_runtime_log_redaction(
        roots=(settings.prefix, *settings.writable_roots),
        secrets=(() if not token else (token,)),
    )
    return settings, verified


def _serve_from_args(args: argparse.Namespace) -> int:
    """顶层 serve 错误只输出稳定码，不泄露路径或 exception。"""
    try:
        settings, verified = _prepare_serve(args)
        return _serve(settings, verified)
    except (
        RuntimeConfigError,
        RuntimeDependenciesError,
        RuntimeHostError,
        RuntimeManifestError,
    ) as exc:
        _emit(exc.code, json_output=args.json_output)
        return 2
    except ValidationError:
        _emit(RuntimeCode.STORAGE_INVALID.value, json_output=args.json_output)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001 — 顶层 contract 禁止回显路径/exception
        _emit(RuntimeCode.START_FAILED.value, json_output=args.json_output)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    """``runtime-host`` console entrypoint。"""
    args = _parser().parse_args(argv)
    if args.verify_install:
        return _verify_only(args)
    return _serve_from_args(args)


if __name__ == "__main__":  # pragma: no cover - console entrypoint
    raise SystemExit(main())


__all__ = ["RuntimeHostError", "RuntimeHostLease", "main"]
