#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""从显式审计输入构建 Linux 侧 internal-only ``.wsl`` artifact。"""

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

from docrestore.runtime.rootfs import (  # noqa: E402
    RootfsArtifactError,
    RootfsArtifactSpec,
    build_rootfs_artifact,
)


def _parser() -> argparse.ArgumentParser:
    """构造只生成内部 artifact、没有发布或安装面的 CLI。"""
    parser = argparse.ArgumentParser(
        description=(
            "在 Linux 上从 clean base-rootfs tar、已验证 runtime prefix 与逐文件 "
            "provenance 构建确定性 internal-only .wsl artifact。"
        ),
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--base-rootfs", type=Path, required=True)
    parser.add_argument("--runtime-prefix", type=Path, required=True)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--artifact-version", required=True)
    parser.add_argument(
        "--architecture",
        choices=("x86_64", "aarch64"),
        required=True,
    )
    parser.add_argument("--source-date-epoch", type=int, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行一次 fail-closed 构建并只输出稳定、无宿主路径 JSON。"""
    args = _parser().parse_args(argv)
    try:
        result = build_rootfs_artifact(
            RootfsArtifactSpec(
                source_root=args.source_root,
                base_rootfs=args.base_rootfs,
                runtime_prefix=args.runtime_prefix,
                provenance=args.provenance,
                target=args.target,
                artifact_version=args.artifact_version,
                architecture=args.architecture,
                source_date_epoch=args.source_date_epoch,
            ),
        )
    except RootfsArtifactError as exc:
        print(
            json.dumps(
                {
                    "code": "ROOTFS_ARTIFACT_BUILD_FAILED",
                    "detail": str(exc),
                    "schema_version": 1,
                    "status": "failed",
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
                "artifact": result.artifact_path.name,
                "artifact_sha256": result.artifact_sha256,
                "inventory": result.inventory_path.name,
                "member_count": result.member_count,
                "notices_input": result.notices_input_path.name,
                "sbom": result.sbom_path.name,
                "schema_version": 1,
                "status": "ok",
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
