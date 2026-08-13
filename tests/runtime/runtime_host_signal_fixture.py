# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""真实 Uvicorn signal 退出宿主；只供 runtime-host 子进程回归。"""

from __future__ import annotations

import argparse
from pathlib import Path
import socket
from unittest.mock import patch

from starlette.types import Receive, Scope, Send
import uvicorn

from docrestore.runtime.config import RuntimeSettings
from docrestore.runtime.host import _load_verified_paddle_profile, _serve
from docrestore.runtime.manifest import verify_runtime_manifest
from docrestore.supervisor.posix import PosixProcessSupervisor


class _LifespanApplication:
    """发布 startup/shutdown 落盘点的最小真实 lifespan 应用。"""

    def __init__(self, ready: Path, shutdown: Path) -> None:
        self._ready = ready
        self._shutdown = shutdown

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "lifespan":
            raise AssertionError("fixture 只接受 lifespan scope")
        startup = await receive()
        if startup["type"] != "lifespan.startup":
            raise AssertionError("fixture 未收到 lifespan startup")
        await send({"type": "lifespan.startup.complete"})
        self._ready.write_text("ready\n", encoding="ascii")

        shutdown = await receive()
        if shutdown["type"] != "lifespan.shutdown":
            raise AssertionError("fixture 未收到 lifespan shutdown")
        self._shutdown.write_text("shutdown\n", encoding="ascii")
        await send({"type": "lifespan.shutdown.complete"})


class _NoSocketServer(uvicorn.Server):
    """保留真实 Uvicorn signal/main-loop/shutdown，仅跳过受限环境 bind。"""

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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("prefix", type=Path)
    parser.add_argument("data_root", type=Path)
    parser.add_argument("ready", type=Path)
    parser.add_argument("shutdown", type=Path)
    parser.add_argument("completed", type=Path)
    return parser


def main() -> int:
    """用真实 host lease 与 Uvicorn 运行，成功退栈后发布完成标记。"""
    args = _parser().parse_args()
    roots = {
        name: args.data_root / name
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
    }
    settings = RuntimeSettings(
        prefix=args.prefix,
        db_root=roots["db"],
        inputs_root=roots["inputs"],
        outputs_root=roots["outputs"],
        tasks_root=roots["tasks"],
        models_root=roots["models"],
        cache_root=roots["cache"],
        logs_root=roots["logs"],
        config_root=roots["config"],
        port=0,
    )
    settings.prepare_directories()
    verified = verify_runtime_manifest(settings.prefix)
    paddle_profile = _load_verified_paddle_profile(verified)
    application = _LifespanApplication(args.ready, args.shutdown)
    supervisor = PosixProcessSupervisor()
    with (
        patch(
            "docrestore.runtime.host._build_production_app",
            return_value=application,
        ),
        patch(
            "docrestore.runtime.host.default_supervisor",
            return_value=supervisor,
        ),
        patch("uvicorn.Server", _NoSocketServer),
    ):
        exit_code = _serve(settings, verified, paddle_profile)
    args.completed.write_text(f"{exit_code}\n", encoding="ascii")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
