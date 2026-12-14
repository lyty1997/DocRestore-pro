# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""原实例停服核查及恢复。只报告脱敏计数、操作 ID、阶段和原因码。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .contracts import LibraryError
from .restore import restore
from .settings import LibrarySettings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="在原服务停服后核对正式库备份。不会恢复暂存、会话或队列。",
    )
    parser.add_argument("action", choices=("verify", "restore"))
    parser.add_argument("--db-root", type=Path, required=True, help="原数据库根")
    parser.add_argument("--library-root", type=Path, required=True, help="原资料库根")
    parser.add_argument("--config-root", type=Path, required=True, help="原配置根")
    parser.add_argument("--backup", type=Path, required=True, help="独立备份目录")
    parser.add_argument(
        "--publish", action="store_true",
        help="确认发布，替换现用资料库。原库离线保留，不自动清理。",
    )
    args = parser.parse_args(argv)
    if (args.action == "restore") != args.publish:
        parser.error("verify 只核对，restore 必须明确指定 --publish")
    try:
        settings = LibrarySettings(
            db_root=args.db_root, config_root=args.config_root,
            library_root=args.library_root,
        )
        report = restore(settings, args.backup, publish=args.publish)
    except (ValueError, LibraryError, OSError) as exc:
        code = exc.code if isinstance(exc, LibraryError) else "LIBRARY_SETTINGS_INVALID"
        sys.stdout.write(json.dumps({"error": code}) + "\n")
        return 1
    sys.stdout.write(report.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
