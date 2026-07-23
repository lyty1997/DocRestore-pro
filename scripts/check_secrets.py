#!/usr/bin/env python3
# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""密钥扫描门禁：防止 API Key / Token / 密码等误入库。

扫描范围刻意不含 ``tests/``（Python 测试目录）——该目录里大量测试固件按业务
需要构造假 token/密码字面量，已经由 ruff 的 ``S105``/``S106``（bandit
hardcoded-password）规则用 ``# noqa: S105`` 逐条把关，重复引入第二套标注
体系（``pragma: allowlist secret``）只会制造冲突和维护负担。``frontend/tests``
没有等价工具覆盖，仍在扫描范围内。

"不带引号的 keyword=value 赋值"这条规则只对 shell/YAML/TOML 等配置类文件生效：
在 Python/TS 源码里 ``token = get_token()`` 是极常见的合法变量赋值语法，套用
在源码上会把几乎每一处 token 处理代码都判成误报。真正的源码泄密风险集中在
"字符串字面量"，由"带引号赋值"规则覆盖。

用法：
    python scripts/check_secrets.py
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCAN_DIRS = ["backend", "scripts", "frontend/src", "frontend/tests", "docs", "codex-rules", ".github"]
SCAN_ROOT_FILES = [
    ".codex/hooks/README.md",
    "README.md",
    "README.en.md",
    "AGENTS.md",
    "CLAUDE.md",
    "pyproject.toml",
    ".pre-commit-config.yaml",
    "_typos.toml",
    ".env_example",
    ".gitignore",
    ".editorconfig",
    ".gitattributes",
]

EXCLUDE_DIR_NAMES = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "dist",
    "build",
}

# 配置类文件：允许"不带引号的 keyword=value"这条规则生效。
CONFIG_EXTENSIONS = {".sh", ".yml", ".yaml", ".toml", ".ini", ".conf", ".env"}
CONFIG_BASENAMES = {".gitignore", ".editorconfig", ".gitattributes", ".env_example"}

# 源码/文档类文件：只做高信号规则（魔法前缀 token / 带引号赋值 / URL 内嵌凭证）。
CODE_EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".cjs", ".mjs", ".json", ".md"}

SECRET_KEYWORD = r"(?:api[_-]?key|apikey|secret|token|password|passwd|pwd|access[_-]?key)"  # noqa: S105

HIGH_SIGNAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"gh[pousr]_[0-9A-Za-z_]{36,}")),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Slack token", re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,}")),
    (
        "quoted secret assignment",
        re.compile(SECRET_KEYWORD + r"""\s*[:=]\s*["'][^"']{8,}["']""", re.IGNORECASE),
    ),
    (
        "credential in URL",
        re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@]+@", re.IGNORECASE),
    ),
]

UNQUOTED_ASSIGNMENT_PATTERN: tuple[str, re.Pattern[str]] = (
    "unquoted secret assignment",
    re.compile(SECRET_KEYWORD + r"""\s*[:=]\s*[^\s"'#;,)]{12,}""", re.IGNORECASE),
)

ALLOWLIST_MARKER = "pragma: allowlist secret"


def is_config_like(path: Path) -> bool:
    return path.suffix in CONFIG_EXTENSIONS or path.name in CONFIG_BASENAMES


def is_scannable(path: Path) -> bool:
    return is_config_like(path) or path.suffix in CODE_EXTENSIONS


def iter_files(start: Path) -> Iterator[Path]:
    if start.is_file():
        if is_scannable(start):
            yield start
        return
    if not start.is_dir():
        return
    for child in sorted(start.iterdir()):
        if child.is_dir():
            if child.name in EXCLUDE_DIR_NAMES:
                continue
            yield from iter_files(child)
        elif is_scannable(child):
            yield child


def patterns_for(path: Path) -> list[tuple[str, re.Pattern[str]]]:
    if is_config_like(path):
        return [*HIGH_SIGNAL_PATTERNS, UNQUOTED_ASSIGNMENT_PATTERN]
    return HIGH_SIGNAL_PATTERNS


def scan_file(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []

    errors: list[str] = []
    rel = path.relative_to(ROOT)
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOWLIST_MARKER in line:
            continue
        for name, pattern in patterns_for(path):
            if pattern.search(line):
                errors.append(f"{rel}:{lineno}: possible {name}")
    return errors


def main() -> int:
    targets: list[Path] = [ROOT / d for d in SCAN_DIRS if (ROOT / d).exists()]
    targets += [ROOT / f for f in SCAN_ROOT_FILES if (ROOT / f).is_file()]

    errors: list[str] = []
    for target in targets:
        for file_path in iter_files(target):
            errors.extend(scan_file(file_path))

    if errors:
        print("Secret scan failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print("Secret scan passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
