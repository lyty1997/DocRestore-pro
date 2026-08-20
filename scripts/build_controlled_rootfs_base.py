#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""从本地 OCI image-save 与 package lock 物化受控 base rootfs。"""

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

from docrestore.runtime.base_rootfs import (  # noqa: E402
    ControlledBaseError,
    ControlledBaseSpec,
    build_controlled_base,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "只消费本地 OCI image-save、package lock、deb/仓库索引，生成确定性 "
            "base-rootfs.tar.gz 与 schema v2 provenance fragment。"
        ),
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--oci-archive", type=Path, required=True)
    parser.add_argument("--package-lock", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--source-date-epoch", type=int, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = build_controlled_base(
            ControlledBaseSpec(
                source_root=args.source_root,
                oci_archive=args.oci_archive,
                package_lock=args.package_lock,
                target=args.target,
                source_date_epoch=args.source_date_epoch,
            ),
        )
    except ControlledBaseError as exc:
        print(
            json.dumps(
                {
                    "code": "CONTROLLED_BASE_BUILD_FAILED",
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
                "base_rootfs": result.base_rootfs_path.name,
                "base_rootfs_sha256": result.base_rootfs_sha256,
                "build_lock": result.build_lock_path.name,
                "member_count": result.member_count,
                "package_count": result.package_count,
                "provenance": result.provenance_path.name,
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
