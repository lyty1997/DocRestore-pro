# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Paddle server bootstrap 的 loader 环境生命期回归。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import cast


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_BOOTSTRAP = (
    _PROJECT_ROOT
    / "backend/docrestore/runtime/paddle_server_bootstrap.py"
)
_LOADER_ENVIRONMENT_KEYS = ("LD_AUDIT", "LD_LIBRARY_PATH", "LD_PRELOAD")


def _write_fake_paddlex(root: Path) -> None:
    """写入会在 main 内晚写 loader 变量并启动孙进程的入口。"""
    package = root / "paddlex/inference/genai"
    package.mkdir(parents=True)
    for init in (
        root / "paddlex/__init__.py",
        root / "paddlex/inference/__init__.py",
        package / "__init__.py",
    ):
        init.write_text("\n", encoding="utf-8")
    (package / "server.py").write_text(
        """
import json
import os
import subprocess
import sys

def main(args=None):
    os.environ["LD_LIBRARY_PATH"] = "/late/cv2/binaries"
    os.environb[b"LD_AUDIT"] = b""
    os.putenv("LD_PRELOAD", "")
    os.environ["DOCRESTORE_BOOTSTRAP_SAFE_MARKER"] = "kept"
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,os; print(json.dumps(dict(os.environ), sort_keys=True))",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    child_environment = json.loads(child.stdout)
    payload = {"argv": args, "child_environment": child_environment}
    print(json.dumps(payload, sort_keys=True))
""".lstrip(),
        encoding="utf-8",
    )


def test_late_loader_write_cannot_reach_vllm_descendant(
    tmp_path: Path,
) -> None:
    """cv2 式晚写和直接 putenv 都不能进入孙进程，argv 不漂移。"""
    fake_packages = tmp_path / "fake-packages"
    _write_fake_paddlex(fake_packages)
    arguments = [
        "--model_name",
        "PaddleOCR-VL-1.6-0.9B",
        "--backend",
        "vllm",
        "--host",
        "127.0.0.1",
        "--port",
        "8119",
        "--model_dir",
        "/release/models/vl-recognition",
        "--backend_config",
        "/release/config/backend.yaml",
    ]
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(fake_packages)
    for name in _LOADER_ENVIRONMENT_KEYS:
        environment[name] = ""

    completed = subprocess.run(  # noqa: S603 - 固定当前 Python 与仓内脚本
        [sys.executable, "-B", str(_BOOTSTRAP), *arguments],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )

    payload = cast(dict[str, object], json.loads(completed.stdout))
    assert payload["argv"] == arguments
    child_environment = cast(dict[str, str], payload["child_environment"])
    assert not set(_LOADER_ENVIRONMENT_KEYS).intersection(child_environment)
    assert child_environment["DOCRESTORE_BOOTSTRAP_SAFE_MARKER"] == "kept"
