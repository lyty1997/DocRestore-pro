#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""合并受控 base fragment 与完整 Paddle runtime prefix provenance。"""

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

from docrestore.runtime.provenance import (  # noqa: E402
    ProvenanceBuildError,
    ProvenanceBuildSpec,
    build_combined_provenance,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "复核 schema v2 base fragment 与 Paddle-only runtime prefix，生成逐文件 "
            "internal-only combined provenance。"
        ),
    )
    parser.add_argument("--base-fragment", type=Path, required=True)
    parser.add_argument("--runtime-prefix", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行一次 fail-closed 合并，只输出稳定且不含宿主路径的 JSON。"""
    args = _parser().parse_args(argv)
    try:
        result = build_combined_provenance(
            ProvenanceBuildSpec(
                base_fragment=args.base_fragment,
                runtime_prefix=args.runtime_prefix,
                target=args.target,
            ),
        )
    except ProvenanceBuildError as exc:
        print(
            json.dumps(
                {
                    "code": "ROOTFS_PROVENANCE_BUILD_FAILED",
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
                "distribution_count": result.distribution_count,
                "model_count": result.model_count,
                "prefix_file_count": result.prefix_file_count,
                "provenance": result.target.name,
                "provenance_sha256": result.sha256,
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
