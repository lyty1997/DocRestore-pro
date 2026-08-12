# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""runtime-host 的 Linux 单实例 lease 与稳定 CLI 输出。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import tempfile
from typing import Any, cast

import pytest
from starlette.types import Receive, Scope, Send

from docrestore.runtime.config import RuntimeSettings
from docrestore.runtime.dependencies import RuntimeDependenciesError
from docrestore.runtime.host import (
    RuntimeHostError,
    RuntimeHostLease,
    _build_production_app,
    _parser,
    _prepare_serve,
    _require_successful_server_lifecycle,
    _serve,
    main,
)
from docrestore.runtime.manifest import verify_runtime_manifest
from docrestore.runtime.state import RuntimeContext, RuntimeState


def _serve_arguments(
    prefix: Path,
    tmp_path: Path,
) -> tuple[list[str], tuple[Path, ...]]:
    """构造完整 serve CLI，roots 初始均不存在。"""
    tools = tmp_path / "tools"
    tools.mkdir()
    paddle_python = tools / "paddle-python"
    paddle_server_python = tools / "paddle-server-python"
    for executable in (paddle_python, paddle_server_python):
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o755)
    data = tmp_path / "serve-data"
    roots = tuple(
        data / name
        for name in (
            "db",
            "inputs",
            "outputs",
            "tasks",
            "models",
            "cache",
            "logs",
            "config",
        )
    )
    root_options = (
        "--db-root",
        "--inputs-root",
        "--outputs-root",
        "--tasks-root",
        "--models-root",
        "--cache-root",
        "--logs-root",
        "--config-root",
    )
    arguments = ["--prefix", str(prefix), "--json"]
    for option, root in zip(root_options, roots, strict=True):
        arguments.extend((option, str(root)))
    arguments.extend(
        (
            "--paddle-python",
            str(paddle_python),
            "--paddle-server-python",
            str(paddle_server_python),
            "--paddle-server-backend-config-name",
            "paddle-backend.yaml",
        ),
    )
    return arguments, roots


def test_host_lease_rejects_second_instance_and_releases(tmp_path: Path) -> None:
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    first = RuntimeHostLease(tasks_root, build_id="build-one")
    second = RuntimeHostLease(tasks_root, build_id="build-two")

    first.acquire()
    lease_payload = json.loads(
        (tasks_root / "runtime-host.lock").read_text(encoding="utf-8"),
    )
    assert lease_payload["build_id"] == "build-one"
    assert isinstance(lease_payload["pid"], int)
    with pytest.raises(RuntimeHostError) as raised:
        second.acquire()
    assert raised.value.code == "RUNTIME_ALREADY_RUNNING"

    first.release()
    assert (tasks_root / "runtime-host.lock").read_bytes() == b""
    second.acquire()
    second.release()


def test_host_lease_rejects_symlink_lock(tmp_path: Path) -> None:
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    outside = tmp_path / "outside.lock"
    outside.write_text("sentinel", encoding="utf-8")
    (tasks_root / "runtime-host.lock").symlink_to(outside)

    with pytest.raises(RuntimeHostError) as raised:
        RuntimeHostLease(tasks_root, build_id="build").acquire()

    assert raised.value.code == "RUNTIME_STORAGE_INVALID"
    assert outside.read_text(encoding="utf-8") == "sentinel"


def test_host_lease_rejects_hardlink_without_mutating_target(
    tmp_path: Path,
) -> None:
    """hardlink lease 必须在 chmod/truncate 前失败关闭。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    outside = tmp_path / "outside.lock"
    outside.write_text("sentinel", encoding="utf-8")
    outside.chmod(0o640)
    original_mode = outside.stat().st_mode
    os.link(outside, tasks_root / "runtime-host.lock")

    with pytest.raises(RuntimeHostError) as raised:
        RuntimeHostLease(tasks_root, build_id="build").acquire()

    assert raised.value.code == "RUNTIME_STORAGE_INVALID"
    assert outside.read_text(encoding="utf-8") == "sentinel"
    assert outside.stat().st_mode == original_mode
    assert outside.stat().st_nlink == 2


def test_host_lease_release_rejects_new_hardlink_without_truncating(
    tmp_path: Path,
) -> None:
    """持锁期间新增 hardlink 时，release 也只能解锁关闭而不能改写。"""
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    lease = RuntimeHostLease(tasks_root, build_id="build")
    lease.acquire()
    lease_path = tasks_root / "runtime-host.lock"
    outside = tmp_path / "outside.lock"
    os.link(lease_path, outside)
    original_payload = outside.read_bytes()

    with pytest.raises(RuntimeHostError) as raised:
        lease.release()

    assert raised.value.code == "RUNTIME_STORAGE_INVALID"
    assert outside.read_bytes() == original_payload
    assert not lease.acquired


def test_host_lease_rejects_foreign_owner_before_mode_or_content_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()
    lease_path = tasks_root / "runtime-host.lock"
    lease_path.write_text("sentinel", encoding="utf-8")
    lease_path.chmod(0o640)
    original_mode = lease_path.stat().st_mode
    actual_euid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: actual_euid + 1)

    with pytest.raises(RuntimeHostError) as raised:
        RuntimeHostLease(tasks_root, build_id="build").acquire()

    assert raised.value.code == "RUNTIME_STORAGE_INVALID"
    assert lease_path.read_text(encoding="utf-8") == "sentinel"
    assert lease_path.stat().st_mode == original_mode


def test_verify_failure_json_never_echoes_path_or_exception(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    prefix = tmp_path / "private-customer-prefix"
    prefix.mkdir()

    exit_code = main(
        ["--prefix", str(prefix), "--verify-install", "--json"],
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert exit_code != 0
    assert payload == {
        "schema_version": 1,
        "status": "failed",
        "code": "RUNTIME_MANIFEST_INVALID",
    }
    assert str(prefix) not in captured.out
    assert str(prefix) not in captured.err


def test_verify_success_json_is_stable_and_path_free(
    runtime_prefix: tuple[Path, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix, _payload = runtime_prefix
    verified_prefixes: list[Path] = []
    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        verified_prefixes.append,
    )

    exit_code = main(
        ["--prefix", str(prefix), "--verify-install", "--json"],
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert exit_code == 0
    assert payload["status"] == "verified"
    assert payload["code"] == "RUNTIME_INSTALL_VALID"
    assert set(payload) == {
        "schema_version",
        "status",
        "code",
        "build",
        "protocols",
        "frontend",
    }
    assert str(prefix) not in captured.out
    assert captured.err == ""
    assert verified_prefixes == [prefix]


def test_verify_dependencies_failure_is_stable_and_path_free(
    runtime_prefix: tuple[Path, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """manifest 成功后 dependencies 失败仍只暴露稳定码。"""
    prefix, _payload = runtime_prefix

    def reject_dependencies(_prefix: Path) -> None:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            f"private dependency path: {_prefix}",
        )

    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        reject_dependencies,
    )

    exit_code = main(
        ["--prefix", str(prefix), "--verify-install", "--json"],
    )
    captured = capsys.readouterr()

    assert exit_code == 2
    assert json.loads(captured.out)["code"] == "RUNTIME_VERSION_MISMATCH"
    assert str(prefix) not in captured.out
    assert captured.err == ""


def test_serve_verifies_dependencies_before_creating_roots(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """坏 base contract 不得先留下 roots、cwd 或日志副作用。"""
    prefix, _payload = runtime_prefix
    arguments, roots = _serve_arguments(prefix, tmp_path)
    caller_cwd = tmp_path / "caller-cwd"
    caller_cwd.mkdir()
    monkeypatch.chdir(caller_cwd)

    def reject_dependencies(_prefix: Path) -> None:
        raise RuntimeDependenciesError(
            "RUNTIME_VERSION_MISMATCH",
            "base mismatch",
        )

    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        reject_dependencies,
    )

    exit_code = main(arguments)
    captured = capsys.readouterr()

    assert exit_code == 2
    assert json.loads(captured.out)["code"] == "RUNTIME_VERSION_MISMATCH"
    assert all(not root.exists() for root in roots)
    assert Path.cwd() == caller_cwd
    assert not tuple(caller_cwd.iterdir())


def test_serve_rejects_direct_console_entrypoint_before_writes(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未由 prefix wrapper 建立 -B/-I 边界时 serve 必须失败关闭。"""
    prefix, _payload = runtime_prefix
    arguments, roots = _serve_arguments(prefix, tmp_path)
    monkeypatch.delenv("DOCRESTORE_RUNTIME_WRAPPER", raising=False)
    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        lambda _prefix: None,
    )

    exit_code = main(arguments)
    captured = capsys.readouterr()

    assert exit_code == 2
    assert json.loads(captured.out)["code"] == "RUNTIME_START_FAILED"
    assert all(not root.exists() for root in roots)


def test_serve_requires_exact_config_before_creating_roots(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可验证的最小 prefix 缺 serve config 时也不能先产生写副作用。"""
    prefix, payload = runtime_prefix
    config_relative = "share/docrestore/config/paddle-backend.yaml"
    (prefix / config_relative).unlink()
    files = payload["files"]
    assert isinstance(files, list)
    payload["files"] = [
        record
        for record in files
        if isinstance(record, dict) and record.get("path") != config_relative
    ]
    manifest_path = prefix / "share/docrestore/runtime-manifest.json"
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=True, sort_keys=True),
        encoding="utf-8",
    )
    arguments, roots = _serve_arguments(prefix, tmp_path)
    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        lambda _prefix: None,
    )
    monkeypatch.setattr(
        "docrestore.runtime.host._require_isolated_wrapper",
        lambda _settings: None,
    )

    exit_code = main(arguments)
    captured = capsys.readouterr()

    assert exit_code == 2
    assert json.loads(captured.out)["code"] == "RUNTIME_MANIFEST_INVALID"
    assert all(not root.exists() for root in roots)


def test_prepared_serve_moves_cwd_and_bounds_uvicorn_shutdown(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """环境固定后 cwd 落 cache，uvicorn 收到有界 graceful timeout。"""
    prefix, _payload = runtime_prefix
    arguments, _roots = _serve_arguments(prefix, tmp_path)
    arguments.extend(("--graceful-shutdown-timeout", "47"))
    caller_cwd = tmp_path / "caller-cwd"
    caller_cwd.mkdir()
    monkeypatch.chdir(caller_cwd)
    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        lambda _prefix: None,
    )
    monkeypatch.setattr(
        "docrestore.runtime.host._require_isolated_wrapper",
        lambda _settings: None,
    )
    from docrestore.runtime import logging as runtime_logging

    monkeypatch.setattr(
        runtime_logging,
        "install_runtime_log_redaction",
        lambda **_kwargs: None,
    )
    previous_environment = dict(os.environ)
    previous_tempdir = tempfile.tempdir
    try:
        settings, verified = _prepare_serve(_parser().parse_args(arguments))

        assert Path.cwd() == settings.cache_root
        assert not tuple(caller_cwd.iterdir())
        captured: dict[str, object] = {}

        class FakeConfig:
            def __init__(self, application: object, **kwargs: object) -> None:
                captured["application"] = application
                captured.update(kwargs)

        class FakeServer:
            def __init__(self, config: object) -> None:
                captured["config"] = config
                self.started = False

            def run(self) -> None:
                captured["ran"] = True
                self.started = True

        import uvicorn

        monkeypatch.setattr(uvicorn, "Config", FakeConfig)
        monkeypatch.setattr(uvicorn, "Server", FakeServer)
        monkeypatch.setattr(
            "docrestore.runtime.host._build_production_app",
            lambda *_args: object(),
        )

        assert _serve(settings, verified) == 0
        assert captured["timeout_graceful_shutdown"] == 47
        assert captured["lifespan"] == "on"
        assert captured["ran"] is True
    finally:
        os.environ.clear()
        os.environ.update(previous_environment)
        tempfile.tempdir = previous_tempdir


def test_serve_reports_start_failed_when_uvicorn_never_started(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """lifespan/startup 失败式返回不得被误报为成功退出。"""
    prefix, _payload = runtime_prefix
    arguments, _roots = _serve_arguments(prefix, tmp_path)
    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        lambda _prefix: None,
    )
    monkeypatch.setattr(
        "docrestore.runtime.host._require_isolated_wrapper",
        lambda _settings: None,
    )
    from docrestore.runtime import logging as runtime_logging

    monkeypatch.setattr(
        runtime_logging,
        "install_runtime_log_redaction",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        "docrestore.runtime.host._build_production_app",
        lambda *_args: object(),
    )

    class FakeConfig:
        def __init__(self, _application: object, **_kwargs: object) -> None:
            return

    class FakeServer:
        def __init__(self, _config: object) -> None:
            self.started = False

        def run(self) -> None:
            return

    import uvicorn

    monkeypatch.setattr(uvicorn, "Config", FakeConfig)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    previous_environment = dict(os.environ)
    previous_tempdir = tempfile.tempdir
    try:
        exit_code = main(arguments)
        captured = capsys.readouterr()
    finally:
        os.environ.clear()
        os.environ.update(previous_environment)
        tempfile.tempdir = previous_tempdir

    assert exit_code != 0
    assert json.loads(captured.out)["code"] == "RUNTIME_START_FAILED"
    assert str(prefix) not in captured.out
    assert captured.err == ""


def test_serve_reports_shutdown_failed_from_uvicorn_lifespan_state(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uvicorn 正常返回也不能吞掉应用资源关闭失败。"""
    prefix, _payload = runtime_prefix
    arguments, _roots = _serve_arguments(prefix, tmp_path)
    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        lambda _prefix: None,
    )
    monkeypatch.setattr(
        "docrestore.runtime.host._require_isolated_wrapper",
        lambda _settings: None,
    )
    from docrestore.runtime import logging as runtime_logging

    monkeypatch.setattr(
        runtime_logging,
        "install_runtime_log_redaction",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        "docrestore.runtime.host._build_production_app",
        lambda *_args: object(),
    )

    class FakeConfig:
        def __init__(self, _application: object, **_kwargs: object) -> None:
            return

    class FakeLifespan:
        shutdown_failed = True

    class FakeServer:
        def __init__(self, _config: object) -> None:
            self.started = False
            self.lifespan = FakeLifespan()

        def run(self) -> None:
            self.started = True

    import uvicorn

    monkeypatch.setattr(uvicorn, "Config", FakeConfig)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    previous_environment = dict(os.environ)
    previous_tempdir = tempfile.tempdir
    try:
        exit_code = main(arguments)
        captured = capsys.readouterr()
    finally:
        os.environ.clear()
        os.environ.update(previous_environment)
        tempfile.tempdir = previous_tempdir

    assert exit_code != 0
    assert json.loads(captured.out)["code"] == "RUNTIME_SHUTDOWN_FAILED"
    assert str(prefix) not in captured.out
    assert captured.err == ""


def test_real_uvicorn_shutdown_failed_state_is_rejected() -> None:
    """锁定 Uvicorn 把 lifespan shutdown 失败收敛为状态的真实语义。"""

    async def failing_shutdown_app(
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        assert scope["type"] == "lifespan"
        startup = await receive()
        assert startup["type"] == "lifespan.startup"
        await send({"type": "lifespan.startup.complete"})
        shutdown = await receive()
        assert shutdown["type"] == "lifespan.shutdown"
        await send(
            {
                "type": "lifespan.shutdown.failed",
                "message": "RUNTIME_SHUTDOWN_FAILED",
            },
        )

    import uvicorn

    class ImmediateExitServer(uvicorn.Server):
        async def startup(
            self,
            sockets: list[socket.socket] | None = None,
        ) -> None:
            """保留真实 lifespan startup，仅跳过受限测试环境的 socket bind。"""
            del sockets
            await self.lifespan.startup()
            if self.lifespan.should_exit:
                self.should_exit = True
                return
            self.servers = []
            self.started = True

        async def main_loop(self) -> None:
            return

    server = ImmediateExitServer(
        uvicorn.Config(
            failing_shutdown_app,
            host="127.0.0.1",
            port=0,
            lifespan="on",
            log_config=None,
        ),
    )
    server.run()

    assert server.started is True
    assert server.lifespan.shutdown_failed is True
    with pytest.raises(RuntimeHostError) as raised:
        _require_successful_server_lifecycle(server)
    assert raised.value.code == "RUNTIME_SHUTDOWN_FAILED"


def test_real_uvicorn_shutdown_task_error_is_rejected() -> None:
    """lifespan 未能发送 shutdown.failed 时仍须由 error_occurred 失败关闭。"""

    async def failing_shutdown_app(
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        assert scope["type"] == "lifespan"
        startup = await receive()
        assert startup["type"] == "lifespan.startup"
        await send({"type": "lifespan.startup.complete"})
        shutdown = await receive()
        assert shutdown["type"] == "lifespan.shutdown"
        raise RuntimeError("fixture shutdown task failure")

    import uvicorn

    class ImmediateExitServer(uvicorn.Server):
        async def startup(
            self,
            sockets: list[socket.socket] | None = None,
        ) -> None:
            del sockets
            await self.lifespan.startup()
            if self.lifespan.should_exit:
                self.should_exit = True
                return
            self.servers = []
            self.started = True

        async def main_loop(self) -> None:
            return

    server = ImmediateExitServer(
        uvicorn.Config(
            failing_shutdown_app,
            host="127.0.0.1",
            port=0,
            lifespan="on",
            log_config=None,
        ),
    )
    server.run()

    assert server.started is True
    assert server.lifespan.shutdown_failed is False
    assert server.lifespan.error_occurred is True
    with pytest.raises(RuntimeHostError) as raised:
        _require_successful_server_lifecycle(server)
    assert raised.value.code == "RUNTIME_SHUTDOWN_FAILED"


def test_production_assembly_binds_explicit_ocr_runtime(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix, payload = runtime_prefix
    build = payload["build"]
    assert isinstance(build, dict)
    core_version = build["core_version"]
    assert isinstance(core_version, str)
    verified = verify_runtime_manifest(
        prefix,
        installed_core_version=core_version,
    )
    tools_root = tmp_path / "ocr-tools"
    tools_root.mkdir()
    paddle_python = tools_root / "paddle-python"
    paddle_server_python = tools_root / "paddle-server-python"
    for executable in (paddle_python, paddle_server_python):
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o755)
    data = tmp_path / "data"
    settings = RuntimeSettings(
        prefix=prefix,
        db_root=data / "db",
        inputs_root=data / "inputs",
        outputs_root=data / "outputs",
        tasks_root=data / "tasks",
        models_root=data / "models",
        cache_root=data / "cache",
        logs_root=data / "logs",
        config_root=data / "config",
        paddle_python=paddle_python,
        paddle_server_python=paddle_server_python,
        paddle_server_backend_config_name="paddle-backend.yaml",
        paddle_server_port=18119,
    )
    context = RuntimeContext(
        settings=settings,
        manifest=verified.manifest,
        state=RuntimeState(verified.manifest),
        frontend_dir=verified.frontend_dir,
    )
    captured: dict[str, object] = {}

    def fake_create_app(config: object, **kwargs: object) -> object:
        captured["config"] = config
        captured.update(kwargs)

        def application(*_args: object, **_kwargs: object) -> None:
            return None

        return application

    from docrestore.api import app as app_module

    monkeypatch.setattr(app_module, "create_app", fake_create_app)

    _build_production_app(settings, verified, context)

    config = cast(Any, captured["config"])
    ocr = config.ocr
    assert ocr.paddle_python == str(paddle_python)
    assert ocr.paddle_server_python == str(paddle_server_python)
    assert ocr.paddle_server_backend_config == str(
        prefix / "share/docrestore/config/paddle-backend.yaml",
    )
    assert ocr.ocr_acceleration_profile == "manual"
    assert ocr.paddle_server_url == "http://127.0.0.1:18119/v1"
    assert ocr.production_runtime is True
    assert ocr.allowed_providers == ("paddle-ocr",)
    assert Path(ocr.deepseek_worker_script).is_absolute()
    assert not Path(ocr.deepseek_worker_script).exists()
    assert "scripts/deepseek_ocr_worker.py" not in ocr.deepseek_worker_script
    assert captured["production"] is True
    assert captured["auto_configure"] is False
    assert captured["runtime_context"] is context
    context.mark_ready(
        "paddle",
        {
            "paddleocr": "3.3.2",
            "paddlex": "3.3.11",
            "paddlepaddle": "3.2.1",
        },
    )
    assert context.snapshot()["code"] == "RUNTIME_READY"
