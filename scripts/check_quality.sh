#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

# Run the project's code-quality gate outside Git commit hooks.

set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2

for candidate in \
  "$ROOT/.venv/bin" \
  "$ROOT/venv/bin" \
  "/home/lyty/work/ai/env/anaconda3/envs/docrestore/bin" \
  "/usr/local/bin/typos"
do
  if [ -d "$candidate" ]; then
    PATH="$candidate:$PATH"
  fi
done

fail=0

run_required() {
  echo
  echo "==> $*"
  "$@"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "FAILED: $* (exit $rc)" >&2
    fail=1
  fi
}

require_tool() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "MISSING: $1" >&2
    fail=1
    return 1
  fi
  return 0
}

if require_tool mypy; then
  # 显式传 backend tests scripts（#28）：默认 packages=["docrestore"] 只查 backend，
  # tests/ 与 scripts/ 不在 CI 类型检查范围，与 pre-commit 逐文件覆盖 backend|tests|scripts
  # 漂移——--no-verify / 网页编辑可让 tests/scripts 的类型错误绿灯入库。此处对齐两套门禁。
  run_required mypy --strict backend tests scripts
fi

if require_tool ruff; then
  run_required ruff check backend tests scripts
fi

if require_tool typos; then
  run_required typos \
    backend tests scripts frontend mobile docs codex-rules legal LICENSE LICENSES \
    .codex/hooks/README.md AGENTS.md CLAUDE.md COPYRIGHT.md \
    OPEN_SOURCE_PROVENANCE.md README.md README.en.md \
    THIRD_PARTY_NOTICES.md TRADEMARKS.md pyproject.toml
fi

if [ -f frontend/package.json ]; then
  if require_tool npm; then
    run_required npm --prefix frontend run typecheck
    run_required npm --prefix frontend run lint
    run_required npm --prefix frontend run test
  fi
fi

if [ -f mobile/package.json ]; then
  if require_tool npm; then
    run_required npm --prefix mobile run quality
  fi
fi

if require_tool python3; then
  run_required python3 scripts/check_secrets.py
  run_required python3 scripts/check_docs_links.py
  run_required python3 scripts/check_license_boundary.py
fi

run_current_checkout_pytest() {
  local checkout_pythonpath="$ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"
  # PYTHONPATH 只绑定 source import，不会替换 importlib.metadata 或 console entry
  # points。先要求同一 Python 的 editable origin、version 与 scripts 全部来自
  # 当前 checkout；身份不完整时禁止继续产生混合环境的 pytest 结果。
  if ! env PYTHONPATH="$checkout_pythonpath" \
    python3 scripts/check_python_checkout.py
  then
    return 1
  fi
  env PYTHONPATH="$checkout_pythonpath" python3 -m pytest --tb=short
}

if require_tool python3; then
  run_required run_current_checkout_pytest
fi

exit "$fail"
