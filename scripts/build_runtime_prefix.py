#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""从预构建输入生成 DocRestore Linux 内部 runtime prefix。"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from docrestore.runtime.staging import (  # noqa: E402
    StagingError,
    StagingSpec,
    build_runtime_prefix,
)
from docrestore.runtime.dependencies import (  # noqa: E402
    GUEST_PYTHON_EXECUTABLE,
)


def _parser() -> argparse.ArgumentParser:
    """构造严格、无 force 选项的命令行解析器。"""
    parser = argparse.ArgumentParser(
        description=(
            "使用离线 wheel、Vite dist 与显式 worker/config 构建 Linux "
            "runtime staging prefix；不会构建 .wsl 或调用 Windows 工具。"
        ),
        epilog=(
            "builder 不冻结整棵 prefix 权限；只读权限由后续部署/镜像层施加，"
            "runtime 验收须证明启动前后 prefix tree digest 不变。"
        ),
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument(
        "--wheel",
        type=Path,
        action="append",
        required=True,
        dest="wheels",
        help="来源根内的离线 wheel；可重复，必须包含 docrestore wheel",
    )
    parser.add_argument("--frontend-dist", type=Path, required=True)
    parser.add_argument("--frontend-lock", type=Path, required=True)
    parser.add_argument("--paddle-worker", type=Path, required=True)
    parser.add_argument("--deepseek-worker", type=Path)
    parser.add_argument(
        "--config",
        type=Path,
        action="append",
        required=True,
        dest="configs",
        help="来源根内显式允许的 runtime 配置；可重复",
    )
    parser.add_argument("--runtime-version", required=True)
    parser.add_argument("--core-version", required=True)
    parser.add_argument("--frontend-version", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--build-id", required=True)
    parser.add_argument(
        "--python",
        type=Path,
        default=Path(GUEST_PYTHON_EXECUTABLE),
        dest="python_executable",
        help=(
            "用于创建 control venv 的固定 guest Python；仅接受 "
            "/usr/bin/python3.12"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行一次 staging 构建并输出稳定 JSON 结果。"""
    args = _parser().parse_args(argv)
    try:
        result = build_runtime_prefix(
            StagingSpec(
                source_root=args.source_root,
                target=args.target,
                wheels=tuple(args.wheels),
                frontend_dist=args.frontend_dist,
                frontend_lock=args.frontend_lock,
                paddle_worker=args.paddle_worker,
                deepseek_worker=args.deepseek_worker,
                configs=tuple(args.configs),
                runtime_version=args.runtime_version,
                core_version=args.core_version,
                frontend_version=args.frontend_version,
                source_revision=args.source_revision,
                build_id=args.build_id,
                python_executable=args.python_executable,
            ),
        )
    except StagingError as exc:
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "status": "failed",
                    "code": "RUNTIME_STAGING_FAILED",
                    "detail": str(exc),
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2

    print(
        json.dumps(
            {
                "schema_version": 1,
                "status": "ok",
                "prefix": str(result.prefix),
                "manifest": str(result.manifest_path),
                "dependencies": str(result.dependencies_path),
                "file_count": result.file_count,
                "excluded_sourcemaps": list(result.excluded_sourcemaps),
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
