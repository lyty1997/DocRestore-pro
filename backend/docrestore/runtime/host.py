# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""Linux production runtime 的前台 host 与离线安装校验入口。"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Sequence
import contextlib
import fcntl
import hashlib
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
    PADDLE_SERVER_BOOTSTRAP_RELEASE_PATH,
    RuntimeManifestError,
    RuntimeModelManifest,
    VerifiedRuntimeManifest,
    WORKER_RELEASE_PATHS,
    manifest_public_summary,
    verify_runtime_manifest,
)
from docrestore.runtime.paddle_profile import (
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_RELATIVE_PATH,
    PADDLE_PROFILE_REVISION,
    PaddleProfileError,
    VerifiedPaddleProfile,
    load_and_verify_paddle_profile,
)
from docrestore.runtime.state import RuntimeCode, RuntimeContext, RuntimeState
from docrestore.supervisor.ownership import (
    RuntimeOwnershipError,
    RuntimeOwnershipRecord,
)
from docrestore.supervisor.posix import PosixProcessSupervisor, default_supervisor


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

    def __init__(
        self,
        tasks_root: Path,
        *,
        build_id: str,
        release_scope: str | None = None,
        supervisor: PosixProcessSupervisor | None = None,
    ) -> None:
        self._path = tasks_root / "runtime-host.lock"
        self._tasks_root = tasks_root
        self._build_id = build_id
        self._release_scope = release_scope
        self._supervisor = supervisor
        self._descriptor: int | None = None

    @property
    def acquired(self) -> bool:
        """当前对象是否持有 lease。"""
        return self._descriptor is not None

    def _bind_ownership(
        self,
        descriptor: int,
    ) -> RuntimeOwnershipRecord | None:
        """在已加锁 lease 下绑定 production 进程所有权。"""
        if self._supervisor is None:
            return None
        if self._release_scope is None:
            raise RuntimeHostError(
                RuntimeCode.STORAGE_INVALID.value,
                "runtime host lease 缺少 release scope",
            )
        try:
            return self._supervisor.bind_runtime_ownership(
                self._tasks_root,
                lease_descriptor=descriptor,
                release_scope=self._release_scope,
                build_id=self._build_id,
            )
        except RuntimeOwnershipError as exc:
            raise RuntimeHostError(
                RuntimeCode.STORAGE_INVALID.value,
                "runtime host 旧进程所有权无法安全恢复",
            ) from exc

    def _write_diagnostic(
        self,
        descriptor: int,
        ownership: RuntimeOwnershipRecord | None,
    ) -> None:
        """在持锁 inode 内写入无路径诊断摘要。"""
        owner = None if ownership is None else ownership.owner
        payload = json.dumps(
            {
                "schema_version": 1,
                "pid": os.getpid() if owner is None else owner.pid,
                "build_id": self._build_id,
                **(
                    {}
                    if ownership is None or owner is None
                    else {
                        "instance_id": ownership.instance_id,
                        "release_scope": ownership.release_scope,
                        "boot_id": ownership.boot_id,
                        "start_time_ticks": owner.start_time_ticks,
                        "uid": owner.uid,
                    }
                ),
            },
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        os.ftruncate(descriptor, 0)
        os.lseek(descriptor, 0, os.SEEK_SET)
        remaining = memoryview(payload)
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise OSError("runtime host lease 写入失败")
            remaining = remaining[written:]
        os.fsync(descriptor)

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
            ownership = self._bind_ownership(descriptor)
            os.fchmod(descriptor, 0o600)
            self._write_diagnostic(descriptor, ownership)
        except RuntimeHostError:
            if "descriptor" in locals():
                os.close(descriptor)
            raise
        except OSError as exc:
            if self._supervisor is not None:
                with contextlib.suppress(RuntimeOwnershipError):
                    self._supervisor.release_runtime_ownership()
            if "descriptor" in locals():
                os.close(descriptor)
            raise RuntimeHostError(
                RuntimeCode.STORAGE_INVALID.value,
                "无法安全获取 runtime host lease",
            ) from exc
        self._descriptor = descriptor

    def release(self) -> None:
        """无受管组时清空 lease；否则保留定向恢复记录。"""
        descriptor = self._descriptor
        if descriptor is None:
            return
        self._descriptor = None
        failure: RuntimeHostError | None = None
        try:
            _require_safe_lease_inode(descriptor)
            clean = True
            if self._supervisor is not None:
                try:
                    clean = self._supervisor.release_runtime_ownership()
                except RuntimeOwnershipError as exc:
                    clean = False
                    failure = RuntimeHostError(
                        RuntimeCode.STORAGE_INVALID.value,
                        "runtime host 进程所有权无法安全释放",
                    )
                    failure.__cause__ = exc
            if clean:
                os.ftruncate(descriptor, 0)
                os.fsync(descriptor)
            elif failure is None:
                failure = RuntimeHostError(
                    RuntimeCode.SHUTDOWN_FAILED.value,
                    "runtime host 关停后仍有受管进程组",
                )
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)
        if failure is not None:
            raise failure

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
    parser.add_argument("--enable-library", action="store_true")
    parser.add_argument("--library-root", type=Path)
    parser.add_argument("--paddle-server-port", default=8119, type=int)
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
        paddle_profile = _load_verified_paddle_profile(verified)
        _resolve_serve_artifacts(verified, paddle_profile)
    except (
        PaddleProfileError,
        RuntimeManifestError,
        RuntimeDependenciesError,
    ) as exc:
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


def _settings_from_args(args: argparse.Namespace) -> RuntimeSettings:
    """把 argparse 结果交给严格 Pydantic 边界模型。"""
    roots = _required_root_arguments(args)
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
        enable_library=args.enable_library,
        library_root=args.library_root,
        paddle_server_port=args.paddle_server_port,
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


def _manifest_config_by_path(
    verified: VerifiedRuntimeManifest,
    relative_path: str,
) -> str:
    """把 profile 声明绑定到 allowlist 内的唯一 config。"""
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


def _required_paddle_manifest_model(
    verified: VerifiedRuntimeManifest,
) -> RuntimeModelManifest:
    """要求顶层 manifest 只声明一个 Paddle worker/profile。"""
    if dict(verified.manifest.protocols.workers) != {"paddle": "jsonl-v1"}:
        raise PaddleProfileError(
            RuntimeCode.MANIFEST_INVALID.value,
            "Paddle-only runtime 的 worker protocol 集合无效",
        )
    models = verified.manifest.models
    if (
        len(models) != 1
        or models[0].engine != "paddle"
        or not models[0].required
    ):
        raise PaddleProfileError(
            RuntimeCode.MANIFEST_INVALID.value,
            "Paddle-only runtime 缺少唯一 required profile",
        )
    if (
        models[0].id != PADDLE_PROFILE_ID
        or models[0].revision != PADDLE_PROFILE_REVISION
    ):
        raise PaddleProfileError(
            RuntimeCode.MODEL_VERSION_MISMATCH.value,
            "Paddle aggregate profile 未使用固定供应链身份",
        )
    profile_records = [
        record
        for record in verified.manifest.files
        if record.path == PADDLE_PROFILE_RELATIVE_PATH.as_posix()
        and record.role == "paddle-profile"
    ]
    if len(profile_records) != 1:
        raise PaddleProfileError(
            RuntimeCode.MANIFEST_INVALID.value,
            "runtime manifest 缺少唯一 Paddle profile 文件",
        )
    return models[0]


def _load_verified_paddle_profile(
    verified: VerifiedRuntimeManifest,
) -> VerifiedPaddleProfile:
    """绑定顶层 aggregate model 与 prefix 内 Paddle profile。"""
    model = _required_paddle_manifest_model(verified)
    profile_path = verified.file_path(PADDLE_PROFILE_RELATIVE_PATH.as_posix())
    return load_and_verify_paddle_profile(
        profile_path,
        prefix=verified.prefix,
        expected_id=model.id,
        expected_revision=model.revision,
        expected_digest=model.manifest_digest,
    )


def _release_path_is_writable(path: Path) -> bool:
    """按 effective UID/GID/ACL 判断一个既有 release 路径是否可写。"""
    try:
        return os.access(path, os.W_OK, effective_ids=True)
    except TypeError as exc:  # pragma: no cover - Linux production 必须支持
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "平台无法验证 release 写权限",
        ) from exc


def _require_foreign_read_only_release_path(
    path: Path,
    *,
    effective_uid: int,
    allow_regular: bool,
) -> bool:
    """验证一个 release 项，返回它是否是目录。"""
    try:
        path_stat = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "release tree 不可安全验证",
        ) from exc
    is_directory = stat.S_ISDIR(path_stat.st_mode)
    is_regular = stat.S_ISREG(path_stat.st_mode)
    if (
        (not is_directory and (not allow_regular or not is_regular))
        or path_stat.st_uid == effective_uid
        or _release_path_is_writable(path)
        or (is_regular and path_stat.st_nlink != 1)
    ):
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "release tree 不是 production principal 的只读单链接树",
        )
    return is_directory


def _require_immutable_release(verified: VerifiedRuntimeManifest) -> None:
    """证明 production principal 无法在校验后改写或替换 prefix。"""
    effective_uid = os.geteuid()
    if effective_uid == 0:
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "production runtime 不得以 root 身份运行",
        )

    # 父目录任一可写都会允许替换下一层目录项，故从 prefix parent 一直检查到 /。
    ancestor = verified.prefix.parent
    while True:
        _require_foreign_read_only_release_path(
            ancestor,
            effective_uid=effective_uid,
            allow_regular=False,
        )
        if ancestor == ancestor.parent:
            break
        ancestor = ancestor.parent

    pending = [verified.prefix]
    while pending:
        current = pending.pop()
        is_directory = _require_foreign_read_only_release_path(
            current,
            effective_uid=effective_uid,
            allow_regular=True,
        )
        if not is_directory:
            continue
        try:
            children = sorted(os.scandir(current), key=lambda entry: entry.name)
        except OSError as exc:
            raise RuntimeHostError(
                RuntimeCode.MANIFEST_INVALID.value,
                "release tree 无法遍历",
            ) from exc
        pending.extend(Path(child.path) for child in reversed(children))


def _resolve_serve_artifacts(
    verified: VerifiedRuntimeManifest,
    paddle_profile: VerifiedPaddleProfile,
) -> tuple[str, str, str]:
    """在创建可写 roots 前解析 production 所需的精确 artifact。"""
    _required_paddle_manifest_model(verified)
    paddle_worker = _manifest_worker(verified, "paddle")
    bootstrap_relative = PADDLE_SERVER_BOOTSTRAP_RELEASE_PATH.as_posix()
    bootstrap_matches = [
        record.path
        for record in verified.manifest.files
        if record.role == "server-bootstrap"
        and record.path == bootstrap_relative
    ]
    if len(bootstrap_matches) != 1:
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "manifest 缺少唯一 Paddle server bootstrap",
        )
    paddle_server_bootstrap = str(
        verified.file_path(bootstrap_matches[0]),
    )
    paddle_config = _manifest_config_by_path(
        verified,
        paddle_profile.profile.server.backend_config,
    )
    if Path(paddle_config) != paddle_profile.server_backend_config:
        raise RuntimeHostError(
            RuntimeCode.MANIFEST_INVALID.value,
            "Paddle backend config 与 profile 不一致",
        )
    return paddle_worker, paddle_server_bootstrap, paddle_config


def _build_production_app(
    settings: RuntimeSettings,
    verified: VerifiedRuntimeManifest,
    paddle_profile: VerifiedPaddleProfile,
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
    paddle_worker, paddle_server_bootstrap, paddle_config = _resolve_serve_artifacts(
        verified,
        paddle_profile,
    )
    profile = paddle_profile.profile

    def model_for_slot(slot: str) -> tuple[str, str]:
        artifact = paddle_profile.artifact_for_slot(slot)
        return artifact.id, str(paddle_profile.model_dirs[artifact.key])

    basic_detection = model_for_slot("basic_text_detection")
    basic_recognition = model_for_slot("basic_text_recognition")
    structure_layout = model_for_slot("structure_layout")
    structure_detection = model_for_slot("structure_text_detection")
    structure_recognition = model_for_slot("structure_text_recognition")
    vl_layout = model_for_slot("vl_layout")
    vl_recognition = model_for_slot("vl_recognition")
    doc_unwarping = model_for_slot("doc_unwarping")
    pipeline_config.ocr = pipeline_config.ocr.model_copy(
        update={
            "model": f"paddle-ocr/{profile.profile.id}",
            "model_path": str(
                settings.prefix / ".disabled/deepseek-model-not-declared"
            ),
            "ocr_acceleration_profile": "manual",
            "resolved_ocr_acceleration_profile": "production-manifest",
            "ocr_acceleration_reason": "production-runtime-explicit",
            "allowed_providers": ("paddle-ocr",),
            "paddle_python": str(paddle_profile.client_python),
            "paddle_worker_script": paddle_worker,
            "paddle_server_python": str(paddle_profile.server_python),
            "paddle_server_bootstrap_script": paddle_server_bootstrap,
            "paddle_server_backend_config": paddle_config,
            "paddle_server_host": "127.0.0.1",
            "paddle_server_port": settings.paddle_server_port,
            "paddle_server_url": (f"http://127.0.0.1:{settings.paddle_server_port}/v1"),
            "deepseek_python": "",
            "deepseek_worker_script": str(
                settings.prefix / ".disabled/deepseek-worker-not-declared"
            ),
            "deepseek_vendor_path": "",
            "deepseek_control_package_path": "",
            "paddle_profile_path": str(paddle_profile.path),
            "paddle_profile_id": profile.profile.id,
            "paddle_profile_revision": profile.profile.revision,
            "paddle_profile_manifest_digest": paddle_profile.digest,
            "paddle_basic_text_det_model": basic_detection[0],
            "paddle_basic_text_det_model_dir": basic_detection[1],
            "paddle_basic_text_rec_model": basic_recognition[0],
            "paddle_basic_text_rec_model_dir": basic_recognition[1],
            "paddle_structure_layout_model": structure_layout[0],
            "paddle_structure_layout_model_dir": structure_layout[1],
            "paddle_structure_text_det_model": structure_detection[0],
            "paddle_structure_text_det_model_dir": structure_detection[1],
            "paddle_structure_text_rec_model": structure_recognition[0],
            "paddle_structure_text_rec_model_dir": structure_recognition[1],
            "paddle_vl_layout_model": vl_layout[0],
            "paddle_vl_layout_model_dir": vl_layout[1],
            "paddle_doc_unwarping_model": doc_unwarping[0],
            "paddle_doc_unwarping_model_dir": doc_unwarping[1],
            "paddle_server_model_name": profile.server.model_name,
            "paddle_server_model_dir": vl_recognition[1],
            "paddle_pipeline_version": profile.server.pipeline_version,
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
    if (
        bool(getattr(server, "force_exit", False))
        or bool(getattr(lifespan, "shutdown_failed", False))
        or bool(getattr(lifespan, "error_occurred", False))
    ):
        raise RuntimeHostError(
            RuntimeCode.SHUTDOWN_FAILED.value,
            "uvicorn runtime host 资源关闭失败",
        )


def _serve(
    settings: RuntimeSettings,
    verified: VerifiedRuntimeManifest,
    paddle_profile: VerifiedPaddleProfile,
) -> int:
    """持有 lease，并以前台 uvicorn server 运行 production app。"""
    state = RuntimeState(verified.manifest)
    context = RuntimeContext(
        settings=settings,
        manifest=verified.manifest,
        state=state,
        frontend_dir=verified.frontend_dir,
    )
    supervisor = default_supervisor()
    release_scope = hashlib.sha256(
        b"docrestore-linux-runtime-prefix-v1\0"
        + os.fsencode(str(verified.prefix)),
    ).hexdigest()
    lease = RuntimeHostLease(
        settings.tasks_root,
        build_id=verified.manifest.build.build_id,
        release_scope=release_scope,
        supervisor=supervisor,
    )
    with lease:
        application = _build_production_app(
            settings,
            verified,
            paddle_profile,
            context,
        )
        import uvicorn

        server_config = uvicorn.Config(
            application,
            host=settings.bind_host,
            port=settings.port,
            lifespan="on",
            timeout_graceful_shutdown=settings.graceful_shutdown_timeout,
        )

        class RuntimeUvicornServer(uvicorn.Server):
            """消费 graceful signal，避免 Uvicorn 重投递绕过 host 清理。"""

            @contextlib.contextmanager
            def capture_signals(self) -> Iterator[None]:
                """保留 Uvicorn handler，仅取消 shutdown 后的 signal replay。"""
                with super().capture_signals():
                    try:
                        yield
                    finally:
                        self._captured_signals.clear()

        server = RuntimeUvicornServer(server_config)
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
    VerifiedPaddleProfile,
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
    paddle_profile = _load_verified_paddle_profile(verified)
    _resolve_serve_artifacts(verified, paddle_profile)
    _require_immutable_release(verified)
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
    return settings, verified, paddle_profile


def _serve_from_args(args: argparse.Namespace) -> int:
    """顶层 serve 错误只输出稳定码，不泄露路径或 exception。"""
    try:
        settings, verified, paddle_profile = _prepare_serve(args)
        return _serve(settings, verified, paddle_profile)
    except (
        RuntimeConfigError,
        RuntimeDependenciesError,
        RuntimeHostError,
        RuntimeManifestError,
        PaddleProfileError,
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
