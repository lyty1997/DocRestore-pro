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

from docrestore.runtime.dependencies import (  # noqa: E402
    GUEST_PYTHON_EXECUTABLE,
)
from docrestore.runtime.paddle_profile import (  # noqa: E402
    PADDLE_PROFILE_ID,
    PADDLE_PROFILE_REVISION,
    PADDLE_VL_PIPELINE_VERSION,
)
from docrestore.runtime.staging import (  # noqa: E402
    PaddleModelSource,
    StagingError,
    StagingSpec,
    build_runtime_prefix,
)


def _paddle_model(value: str) -> PaddleModelSource:
    """解析 ``KEY=ID=REVISION=PATH`` 的单个显式模型输入。"""
    parts = value.split("=", 3)
    if len(parts) != 4 or any(not part for part in parts):
        raise argparse.ArgumentTypeError(
            "Paddle 模型必须使用 KEY=ID=REVISION=PATH",
        )
    key, model_id, revision, path = parts
    return PaddleModelSource(
        key=key,
        id=model_id,
        revision=revision,
        path=Path(path),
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
    parser.add_argument(
        "--paddle-client-wheel",
        type=Path,
        action="append",
        required=True,
        dest="paddle_client_wheels",
        help="来源根内 Paddle client 的完整离线 wheel；可重复",
    )
    parser.add_argument(
        "--paddle-server-wheel",
        type=Path,
        action="append",
        required=True,
        dest="paddle_server_wheels",
        help=(
            "来源根内 Paddle server 的完整离线 wheel；可重复，"
            "必须显式包含 xformers 和 flash-attn"
        ),
    )
    parser.add_argument(
        "--paddle-model",
        type=_paddle_model,
        action="append",
        required=True,
        dest="paddle_models",
        metavar="KEY=ID=REVISION=PATH",
        help="来源根内固定 Paddle 模型目录；必须完整声明六个固定 key",
    )
    parser.add_argument(
        "--paddle-profile-id",
        choices=(PADDLE_PROFILE_ID,),
        required=True,
    )
    parser.add_argument(
        "--paddle-profile-revision",
        choices=(PADDLE_PROFILE_REVISION,),
        required=True,
    )
    parser.add_argument("--paddle-server-model-name", required=True)
    parser.add_argument(
        "--paddle-server-pipeline-version",
        choices=(PADDLE_VL_PIPELINE_VERSION,),
        required=True,
    )
    parser.add_argument("--paddle-server-backend-config-name", required=True)
    parser.add_argument("--frontend-dist", type=Path, required=True)
    parser.add_argument("--frontend-lock", type=Path, required=True)
    parser.add_argument("--paddle-worker", type=Path, required=True)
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
                paddle_client_wheels=tuple(args.paddle_client_wheels),
                paddle_server_wheels=tuple(args.paddle_server_wheels),
                paddle_models=tuple(args.paddle_models),
                paddle_profile_id=args.paddle_profile_id,
                paddle_profile_revision=args.paddle_profile_revision,
                paddle_server_model_name=args.paddle_server_model_name,
                paddle_server_pipeline_version=(
                    args.paddle_server_pipeline_version
                ),
                paddle_server_backend_config_name=(
                    args.paddle_server_backend_config_name
                ),
                frontend_dist=args.frontend_dist,
                frontend_lock=args.frontend_lock,
                paddle_worker=args.paddle_worker,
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
