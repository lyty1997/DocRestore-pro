# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""真实 TCP 端口分别验证开发工厂及生产 host 的资料库接线。"""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from docrestore.runtime import host
from docrestore.library import schema
from docrestore.library.contracts import canonical, new_id
from docrestore.library.settings import LibrarySettings
from docrestore.library.store import Identity, Store

ROOT = Path(__file__).resolve().parents[2]
ROOTS = ("db", "config", "inputs", "outputs", "cache", "tasks", "models", "logs")


def _args(prefix: Path, base: Path) -> list[str]:
    args = ["--prefix", str(prefix)]
    for key in ROOTS:
        args.extend((f"--{key}-root", str(base / key)))
    return args


def test_root_options(
    tmp_path: Path, runtime_prefix: tuple[Path, object],
) -> None:
    base = tmp_path / "data"
    args = _args(runtime_prefix[0], base)

    def parse(*extra: str) -> int:
        options = host._parser().parse_args([*args, *extra])
        return len(host._settings_from_args(options).writable_roots)

    assert parse() == 8
    enabled = "--enable-library"
    flag = "--library-root"
    assert parse(enabled, flag, str(base / "library")) == 9
    for invalid in (
        [enabled], [flag, str(base / "library")],
        [enabled, flag, "relative"], [enabled, flag, str(base / "inputs")],
        [enabled, flag, str(base / "models" / "x")],
        [enabled, flag, str(runtime_prefix[0])],
    ):
        with pytest.raises(ValidationError):
            parse(*invalid)
    assert not base.exists()


def _command(
    base: Path, prefix: Path | None, *, enabled: bool, hold: Path | None = None,
) -> tuple[list[str], dict[str, str], int]:
    """用一次性测试身份启动，不使用已有配置或网络代理。"""
    empty = base / "empty"
    empty.mkdir(parents=True, exist_ok=True)
    for key in ROOTS:
        (base / key).mkdir(exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    key_value = secrets.token_hex(24)
    env = {
        "PATH": os.defpath,
        "PYTHONPATH": os.pathsep.join((str(ROOT / "backend"), str(ROOT))),
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "DOCRESTORE_API_TOKEN": key_value, "HOME": str(empty),
        "TMPDIR": str(base / "inputs"),
        "DOCRESTORE_CONFIG_ROOT": str(base / "config"),
        "DOCRESTORE_DB_ROOT": str(base / "db"),
        "DOCRESTORE_WORK_ROOT": str(base / "outputs"),
        "DOCRESTORE_LLM_TIMING_LOG": str(base / "logs/llm_timing.log"),
    }
    env["DOCRESTORE_TEST_HOLD"] = "" if hold is None else str(hold)
    if prefix is not None:
        args = [*_args(prefix, base), "--port", str(port)]
        if enabled:
            args.extend(("--enable-library", "--library-root", str(base / "library")))
    else:
        args = ["development", str(port)]
        if enabled:
            env.update(DOCRESTORE_ENABLE_LIBRARY="1",
                       DOCRESTORE_LIBRARY_ROOT=str(base / "library"))
    script = ROOT / "tests/support/library_server.py"
    return [sys.executable, "-B", str(script), *args], env, port


@contextmanager
def live_server(
    base: Path, prefix: Path | None, *, enabled: bool, hold: Path | None = None,
) -> Iterator[httpx.Client]:
    args, env, port = _command(base, prefix, enabled=enabled, hold=hold)
    empty = base / "empty"
    with subprocess.Popen(  # noqa: S603 固定仓内程序，只使用合成路径
        args, env=env, cwd=empty, start_new_session=True,
    ) as proc, httpx.Client(
        base_url=f"http://127.0.0.1:{port}/api/v1/", trust_env=False,
    ) as client:
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    if client.get("healthz").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            else:
                pytest.fail(f"服务未启动，退出码 {proc.poll()}")
            assert client.get("libraries").status_code == (401 if enabled else 404)
            client.headers["Authorization"] = "Bearer " + env["DOCRESTORE_API_TOKEN"]
            yield client
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
                    raise
        assert proc.returncode in ((0,) if prefix else (0, -15))
    assert not list(empty.iterdir())


@pytest.mark.parametrize("production", [False, True])
def test_live_start_restart(
    tmp_path: Path, runtime_prefix: tuple[Path, object], production: bool,
) -> None:
    base = tmp_path / "instance"
    prefix = runtime_prefix[0] if production else None
    with live_server(base, prefix, enabled=False) as client:
        assert client.get("tasks").status_code == 200
        assert not (base / "library").exists()
        assert not (base / "db/library.db").exists()
    with live_server(base, prefix, enabled=True) as client:
        first = client.get("libraries")
        assert first.status_code == 200
        assert first.headers["cache-control"] == "no-store"
        # 资料库页面启动时与任务列表同步读取，合成推理也应保留引擎管理器。
        status = client.get("ocr/status")
        assert status.status_code == 200
        assert status.json()["is_ready"] is True
        if production:
            assert client.get("runtime/readiness").status_code == 200
        assert client.get("tasks").status_code == 200
    assert (base / "db/library.db").is_file()
    assert (base / "config/library-head.json").is_file()
    assert (base / "library/control/store.json").is_file()
    # 保留已初始化的库身份与可见性记录，回到旧结构再由真实 lifespan 升级。
    with schema.connect(base / "db/library.db", write=True) as db:
        for table in reversed(schema.tables_at(schema.VERSION)[1:]):
            db.execute(f"DROP TABLE {table}")  # noqa: S608 固定建表清单
        db.execute("PRAGMA user_version=1")
    with live_server(base, prefix, enabled=True) as client:
        assert client.get("libraries").json() == first.json()
    with schema.connect(base / "db/library.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == schema.VERSION


@pytest.mark.parametrize("production", [False, True])
def test_service_rejects_wrong_identity(
    tmp_path: Path, runtime_prefix: tuple[Path, object], production: bool,
) -> None:
    base = tmp_path / "instance"
    prefix = runtime_prefix[0] if production else None
    args, env, _ = _command(base, prefix, enabled=True)
    settings = LibrarySettings(
        library_root=base / "library", config_root=base / "config", db_root=base / "db",
    )
    store = Store(settings)
    store.open()
    store.close()
    original = store.path.read_bytes()
    marker = settings.control / "store.json"
    other = canonical(Identity(store_id=new_id()).model_dump())
    marker.write_bytes(other)
    run = subprocess.run(  # noqa: S603 与成功启动路径共用命令
        args, cwd=base / "empty", env=env, timeout=45, capture_output=True, check=False,
    )
    assert run.returncode != 0
    log = run.stdout + run.stderr
    assert b"Application startup complete" not in log
    assert b"Application startup failed" in log
    assert marker.read_bytes() == other
    assert store.path.read_bytes() == original
    assert not list((base / "empty").iterdir())
