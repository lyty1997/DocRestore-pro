#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""从最终/上游 OCI 与 checksum-bound deb bundle 生成受控 base lock。"""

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
    ControlledBaseLockSpec,
    generate_controlled_base_package_lock,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "离线读取最终 custom OCI、上游 base OCI 与 debs.sha256；自动闭合 "
            "dpkg status/.list/md5sums/copyright，生成严格 package lock。"
        ),
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--oci-archive", type=Path, required=True)
    parser.add_argument("--base-oci-archive", type=Path, required=True)
    parser.add_argument("--deb-checksums", type=Path, required=True)
    parser.add_argument(
        "--deb-root",
        type=Path,
        required=True,
        help="source_root 内承接 checksum manifest guest prefix 的本地目录。",
    )
    parser.add_argument(
        "--deb-manifest-prefix",
        required=True,
        help="debs.sha256 中固定的 guest 绝对前缀，例如 /bundle。",
    )
    parser.add_argument(
        "--repository-index",
        type=Path,
        action="append",
        required=True,
        help="source_root 内的 Release/InRelease/Packages snapshot；可重复。",
    )
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--architecture", choices=("amd64", "arm64"), required=True)
    parser.add_argument("--source-date-epoch", type=int, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = generate_controlled_base_package_lock(
            ControlledBaseLockSpec(
                source_root=args.source_root,
                oci_archive=args.oci_archive,
                base_oci_archive=args.base_oci_archive,
                deb_checksums=args.deb_checksums,
                deb_root=args.deb_root,
                deb_manifest_prefix=args.deb_manifest_prefix,
                repository_indices=tuple(args.repository_index),
                target=args.target,
                architecture=args.architecture,
                source_date_epoch=args.source_date_epoch,
            ),
        )
    except ControlledBaseError as exc:
        print(
            json.dumps(
                {
                    "code": "CONTROLLED_BASE_LOCK_FAILED",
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
                "deb_package_count": result.deb_package_count,
                "oci_package_count": result.oci_package_count,
                "package_count": result.package_count,
                "package_lock": result.path.name,
                "package_lock_sha256": result.sha256,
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
