# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""runtime-host 的 Linux 单实例 lease 与稳定 CLI 输出。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, cast

import pytest
from starlette.types import Receive, Scope, Send

from docrestore.runtime.config import RuntimeSettings
from docrestore.runtime.dependencies import RuntimeDependenciesError
from docrestore.runtime.host import (
    RuntimeHostError,
    RuntimeHostLease,
    _build_production_app,
    _load_verified_paddle_profile,
    _parser,
    _prepare_serve,
    _require_immutable_release,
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
    return arguments, roots


def _wait_for_child_path(
    path: Path,
    process: subprocess.Popen[bytes],
    *,
    timeout: float = 20.0,
) -> None:
    """等待子进程发布路径，提前退出时立即失败。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            return
        if process.poll() is not None:
            raise AssertionError(
                f"signal fixture 提前退出: returncode={process.returncode}",
            )
        time.sleep(0.02)
    raise AssertionError("signal fixture 未在时限内发布 ready")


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


def test_serve_release_rejects_root_principal(
    runtime_prefix: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """root 可绕过 mode/ACL，不能作为 production runtime principal。"""
    prefix, _payload = runtime_prefix
    verified = verify_runtime_manifest(
        prefix,
        prefix / "share/docrestore/runtime-manifest.json",
    )
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    with pytest.raises(RuntimeHostError) as raised:
        _require_immutable_release(verified)

    assert raised.value.code == "RUNTIME_MANIFEST_INVALID"


def test_serve_release_accepts_simulated_foreign_read_only_tree(
    runtime_prefix: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 owner 且 effective access 不可写时允许进入 serve 后续组装。"""
    prefix, _payload = runtime_prefix
    verified = verify_runtime_manifest(
        prefix,
        prefix / "share/docrestore/runtime-manifest.json",
    )
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)
    monkeypatch.setattr(os, "access", lambda *_args, **_kwargs: False)

    _require_immutable_release(verified)


def test_serve_release_rejects_hardlinked_payload_after_verification(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """外部 hardlink 不能在 manifest 校验后继续提供改写旁路。"""
    prefix, _payload = runtime_prefix
    verified = verify_runtime_manifest(
        prefix,
        prefix / "share/docrestore/runtime-manifest.json",
    )
    worker = prefix / "libexec/docrestore/paddle_ocr_worker.py"
    os.link(worker, tmp_path / "outside-worker-link.py")
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)
    monkeypatch.setattr(os, "access", lambda *_args, **_kwargs: False)

    with pytest.raises(RuntimeHostError) as raised:
        _require_immutable_release(verified)

    assert raised.value.code == "RUNTIME_MANIFEST_INVALID"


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


def test_verify_rejects_top_level_paddle_profile_identity_mismatch(
    runtime_prefix: tuple[Path, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """顶层 aggregate model 不得与 profile 字节身份漂移。"""
    prefix, payload = runtime_prefix
    models = payload["models"]
    assert isinstance(models, list)
    model = models[0]
    assert isinstance(model, dict)
    model["manifest_digest"] = "d" * 64
    manifest_path = prefix / "share/docrestore/runtime-manifest.json"
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=True, sort_keys=True),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "docrestore.runtime.host.verify_runtime_dependencies",
        lambda _prefix: None,
    )

    exit_code = main(
        ["--prefix", str(prefix), "--verify-install", "--json"],
    )
    captured = capsys.readouterr()

    assert exit_code == 2
    assert json.loads(captured.out)["code"] == "MODEL_VERSION_MISMATCH"
    assert str(prefix) not in captured.out
    assert captured.err == ""


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "alternate-paddle-suite"),
        ("revision", "alternate-profile-v1"),
    ],
)
def test_serve_rejects_noncanonical_profile_before_writable_roots(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str,
) -> None:
    """顶层 profile 身份漂移须在 roots、cwd 和日志副作用前失败。"""
    prefix, payload = runtime_prefix
    models = payload["models"]
    assert isinstance(models, list)
    model = models[0]
    assert isinstance(model, dict)
    model[field] = value
    manifest_path = prefix / "share/docrestore/runtime-manifest.json"
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=True, sort_keys=True),
        encoding="utf-8",
    )
    arguments, roots = _serve_arguments(prefix, tmp_path)
    caller_cwd = tmp_path / "profile-failure-cwd"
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
    monkeypatch.setattr(
        "docrestore.runtime.host._require_immutable_release",
        lambda _verified: None,
    )

    exit_code = main(arguments)
    captured = capsys.readouterr()

    assert exit_code == 2
    assert json.loads(captured.out)["code"] == "MODEL_VERSION_MISMATCH"
    assert all(not root.exists() for root in roots)
    assert Path.cwd() == caller_cwd
    assert not tuple(caller_cwd.iterdir())


def test_parser_does_not_accept_external_paddle_paths(tmp_path: Path) -> None:
    """production CLI 不再暴露可转向宿主 Conda 的 Paddle 入口。"""
    with pytest.raises(SystemExit) as raised:
        _parser().parse_args(
            [
                "--prefix",
                str(tmp_path),
                "--paddle-python",
                str(tmp_path / "external-python"),
            ],
        )

    assert raised.value.code == 2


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
    monkeypatch.setattr(
        "docrestore.runtime.host._require_immutable_release",
        lambda _verified: None,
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
        settings, verified, paddle_profile = _prepare_serve(
            _parser().parse_args(arguments),
        )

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

        assert _serve(settings, verified, paddle_profile) == 0
        assert captured["timeout_graceful_shutdown"] == 47
        assert captured["lifespan"] == "on"
        assert captured["ran"] is True
    finally:
        os.environ.clear()
        os.environ.update(previous_environment)
        tempfile.tempdir = previous_tempdir


@pytest.mark.skipif(sys.platform != "linux", reason="Linux signal/lease contract")
@pytest.mark.parametrize(
    "shutdown_signal",
    [signal.SIGINT, signal.SIGTERM],
    ids=("sigint", "sigterm"),
)
def test_real_uvicorn_signal_returns_after_host_cleanup(
    runtime_prefix: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    shutdown_signal: signal.Signals,
) -> None:
    """真实正常信号必须穿过 Uvicorn 返回并完成 registry/lease 清理。"""
    prefix, _payload = runtime_prefix
    data_root = tmp_path / "signal-data"
    ready = tmp_path / "signal-ready"
    shutdown = tmp_path / "signal-shutdown"
    completed = tmp_path / "host-completed"
    stdout_path = tmp_path / "signal-stdout.log"
    stderr_path = tmp_path / "signal-stderr.log"
    fixture = Path(__file__).with_name("runtime_host_signal_fixture.py")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).parents[2] / "backend")
    with (
        stdout_path.open("wb") as stdout_stream,
        stderr_path.open("wb") as stderr_stream,
    ):
        process = subprocess.Popen(  # noqa: S603 - 固定解释器与仓内 fixture
            [
                sys.executable,
                str(fixture),
                str(prefix),
                str(data_root),
                str(ready),
                str(shutdown),
                str(completed),
            ],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=stdout_stream,
            stderr=stderr_stream,
        )
        try:
            _wait_for_child_path(ready, process)
            os.kill(process.pid, shutdown_signal)
            assert process.wait(timeout=20) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)

    diagnostic = stderr_path.read_text(encoding="utf-8", errors="replace")
    assert process.returncode == 0, diagnostic
    assert shutdown.read_text(encoding="ascii") == "shutdown\n"
    assert completed.read_text(encoding="ascii") == "0\n"
    tasks_root = data_root / "tasks"
    assert (tasks_root / "runtime-host.lock").read_bytes() == b""
    assert not (tasks_root / "runtime-host.processes.json").exists()
    assert not tuple(tasks_root.glob(".runtime-host.processes.tmp*"))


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
    monkeypatch.setattr(
        "docrestore.runtime.host._require_immutable_release",
        lambda _verified: None,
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


def test_force_exit_is_reported_as_shutdown_failure() -> None:
    """二次 SIGINT 跳过 lifespan 时不得伪装为 graceful success。"""

    class FakeLifespan:
        startup_failed = False
        shutdown_failed = False
        error_occurred = False

    class FakeServer:
        started = True
        force_exit = True
        lifespan = FakeLifespan()

    with pytest.raises(RuntimeHostError) as raised:
        _require_successful_server_lifecycle(FakeServer())

    assert raised.value.code == "RUNTIME_SHUTDOWN_FAILED"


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
    monkeypatch.setattr(
        "docrestore.runtime.host._require_immutable_release",
        lambda _verified: None,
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
    paddle_profile = _load_verified_paddle_profile(verified)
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

    _build_production_app(settings, verified, paddle_profile, context)

    config = cast(Any, captured["config"])
    ocr = config.ocr
    assert ocr.model == "paddle-ocr/docrestore-paddle-suite"
    assert ocr.paddle_python == str(
        prefix / "runtime/paddle-client/bin/python",
    )
    assert ocr.paddle_server_python == str(
        prefix / "runtime/paddle-server/bin/python",
    )
    assert ocr.paddle_server_bootstrap_script == str(
        prefix / "libexec/docrestore/paddle_server_bootstrap.py",
    )
    assert ocr.paddle_server_backend_config == str(
        prefix / "share/docrestore/config/paddle-backend.yaml",
    )
    assert ocr.ocr_acceleration_profile == "manual"
    assert ocr.paddle_server_url == "http://127.0.0.1:18119/v1"
    assert ocr.production_runtime is True
    assert ocr.allowed_providers == ("paddle-ocr",)
    assert ocr.paddle_profile_path == str(
        prefix / "share/docrestore/paddle-runtime.json",
    )
    assert ocr.paddle_profile_id == "docrestore-paddle-suite"
    assert ocr.paddle_profile_revision == "paddleocr-3.7.0-v2"
    assert ocr.paddle_profile_manifest_digest == paddle_profile.digest
    from docrestore.canvas.paddle_worker import _bindings
    from docrestore.canvas.preprocess import _profile_models

    monkeypatch.setenv("DOCRESTORE_RUNTIME_PREFIX", str(prefix))
    identity = [
        ocr.paddle_profile_path, ocr.paddle_profile_id, ocr.paddle_profile_revision,
        ocr.paddle_profile_manifest_digest,
    ]
    command = _profile_models(identity, Path(ocr.paddle_python))
    models = _bindings(None, [command[i + 1:i + 4] for i in range(0, len(command), 4)])
    for slot in ("canvas_text_detection", "canvas_text_recognition",
                 "structure_layout", "vl_layout"):
        artifact = paddle_profile.artifact_for_slot(slot)
        assert models[slot].name == artifact.id
        assert models[slot].directory == prefix / artifact.path
    assert models["canvas_text_detection"].name == "PP-OCRv5_mobile_det"
    assert models["canvas_text_recognition"].name == "PP-OCRv5_server_rec"
    with pytest.raises(ValueError, match="固定的 Paddle client"):
        _profile_models(identity, Path(sys.executable))
    assert ocr.paddle_basic_text_det_model == "PP-OCRv6_medium_det"
    assert ocr.paddle_basic_text_det_model_dir == str(
        prefix / "share/docrestore/models/paddle/text-detection",
    )
    assert ocr.paddle_structure_layout_model == "PP-DocLayout_plus-L"
    assert ocr.paddle_structure_layout_model_dir == str(
        prefix / "share/docrestore/models/paddle/structure-layout",
    )
    assert ocr.paddle_vl_layout_model == "PP-DocLayoutV3"
    assert ocr.paddle_vl_layout_model_dir == str(
        prefix / "share/docrestore/models/paddle/vl-layout",
    )
    assert ocr.paddle_doc_unwarping_model == "UVDoc"
    assert ocr.paddle_server_model_name == "PaddleOCR-VL-1.6-0.9B"
    assert ocr.paddle_pipeline_version == "v1.6"
    assert ocr.paddle_server_model_dir == str(
        prefix / "share/docrestore/models/paddle/vl-recognition",
    )
    assert Path(ocr.deepseek_worker_script).is_absolute()
    assert not Path(ocr.deepseek_worker_script).exists()
    assert "scripts/deepseek_ocr_worker.py" not in ocr.deepseek_worker_script
    assert captured["production"] is True
    assert captured["auto_configure"] is False
    assert captured["runtime_context"] is context
    context.mark_ready(
        "paddle",
        {
            "paddleocr": "3.7.0",
            "paddlex": "3.7.2",
            "paddlepaddle": "3.3.0",
            "model_id": "docrestore-paddle-suite",
            "model_revision": "paddleocr-3.7.0-v2",
            "model_manifest_digest": paddle_profile.digest,
        },
    )
    assert context.snapshot()["code"] == "RUNTIME_READY"
