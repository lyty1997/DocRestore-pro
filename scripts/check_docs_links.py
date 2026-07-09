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

"""Markdown 链接与文档索引门禁。

两块校验：

1. 全仓库 ``*.md`` 内部链接必须存在、且不逃出仓库根目录（跳过围栏代码块和
   行内代码里的示例链接）。
2. 文档索引完整性——按本仓库双语目录结构（不是单层 ``docs/README.md``
   直接索引所有文档）：``docs/README.md`` 必须链接到 ``docs/zh/README.md``
   和 ``docs/en/README.md``；``docs/zh/README.md`` 必须索引 ``docs/zh/``
   下每个 ``.md``；``docs/en/README.md`` 必须索引 ``docs/en/`` 下每个
   ``.md``。

用法：
    python scripts/check_docs_links.py
"""

from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS_ROOT = ROOT / "docs"

SKIP_PREFIXES = ("#", "http://", "https://", "mailto:", "tel:")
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


def markdown_files(start: Path) -> list[Path]:
    found: list[Path] = []
    for child in sorted(start.iterdir()):
        if child.is_dir():
            if child.name in EXCLUDE_DIR_NAMES:
                continue
            found.extend(markdown_files(child))
        elif child.suffix == ".md":
            found.append(child)
    return found


def strip_inline_code(line: str) -> str:
    result: list[str] = []
    i = 0
    while i < len(line):
        if line[i] == "`":
            end = line.find("`", i + 1)
            if end == -1:
                result.append(line[i:])
                break
            result.append(" " * (end - i + 1))
            i = end + 1
        else:
            result.append(line[i])
            i += 1
    return "".join(result)


def scan_link_targets(line: str) -> list[str]:
    targets: list[str] = []
    index = 0
    while index < len(line):
        label_start = line.find("[", index)
        if label_start == -1:
            break
        if label_start > 0 and line[label_start - 1] == "!":
            index = label_start + 1
            continue

        label_end = line.find("]", label_start + 1)
        if label_end == -1 or label_end + 1 >= len(line) or line[label_end + 1] != "(":
            index = label_start + 1
            continue

        target_start = label_end + 2
        target_end = target_start
        depth = 0
        escaped = False
        while target_end < len(line):
            char = line[target_end]
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    break
                depth -= 1
            target_end += 1

        if target_end < len(line):
            targets.append(line[target_start:target_end])
            index = target_end + 1
        else:
            index = target_start

    return targets


def normalize_target(raw_target: str) -> str:
    target = raw_target.strip()
    if not target or target.startswith(SKIP_PREFIXES):
        return ""
    if " " in target and not target.startswith("<"):
        target = target.split(" ", 1)[0]
    target = target.strip("<>")
    target = target.split("#", 1)[0].split("?", 1)[0]
    return urllib.parse.unquote(target)


def iter_links(text: str) -> list[tuple[int, str]]:
    """返回 (行号, 原始 target) 列表，跳过围栏代码块。"""
    links: list[tuple[int, str]] = []
    in_fence = False
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        line = strip_inline_code(raw_line)
        for raw_target in scan_link_targets(line):
            links.append((lineno, raw_target))
    return links


def check_internal_links() -> list[str]:
    errors: list[str] = []
    for md_path in markdown_files(ROOT):
        text = md_path.read_text(encoding="utf-8")
        rel_md = md_path.relative_to(ROOT)
        for lineno, raw_target in iter_links(text):
            target = normalize_target(raw_target)
            if not target:
                continue
            resolved = (md_path.parent / target).resolve()
            try:
                resolved.relative_to(ROOT)
            except ValueError:
                errors.append(f"{rel_md}:{lineno}: link escapes repo: {raw_target}")
                continue
            if not resolved.exists():
                errors.append(f"{rel_md}:{lineno}: broken internal link: {raw_target}")
    return errors


def linked_targets(readme_path: Path) -> set[Path]:
    text = readme_path.read_text(encoding="utf-8")
    targets: set[Path] = set()
    for _lineno, raw_target in iter_links(text):
        target = normalize_target(raw_target)
        if target:
            targets.add((readme_path.parent / target).resolve())
    return targets


def check_index(readme_path: Path, indexed_root: Path, label: str) -> list[str]:
    if not readme_path.is_file():
        return [f"{readme_path.relative_to(ROOT)} does not exist"]

    linked = linked_targets(readme_path)
    errors: list[str] = []
    for doc_path in markdown_files(indexed_root):
        if doc_path == readme_path:
            continue
        if doc_path.resolve() not in linked:
            rel = doc_path.relative_to(ROOT)
            errors.append(f"{readme_path.relative_to(ROOT)} does not index {rel} ({label})")
    return errors


def check_docs_readme_indexes_sub_indexes() -> list[str]:
    top_readme = DOCS_ROOT / "README.md"
    zh_readme = DOCS_ROOT / "zh" / "README.md"
    en_readme = DOCS_ROOT / "en" / "README.md"

    errors: list[str] = []
    if not top_readme.is_file():
        return ["docs/README.md does not exist"]

    linked = linked_targets(top_readme)
    for sub_readme in (zh_readme, en_readme):
        if sub_readme.is_file() and sub_readme.resolve() not in linked:
            errors.append(f"docs/README.md does not link to {sub_readme.relative_to(ROOT)}")
    return errors


def main() -> int:
    errors = [
        *check_internal_links(),
        *check_docs_readme_indexes_sub_indexes(),
    ]

    zh_root = DOCS_ROOT / "zh"
    if zh_root.is_dir():
        errors.extend(check_index(zh_root / "README.md", zh_root, "docs/zh"))

    en_root = DOCS_ROOT / "en"
    if en_root.is_dir():
        errors.extend(check_index(en_root / "README.md", en_root, "docs/en"))

    if errors:
        print("Markdown documentation checks failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print("Markdown documentation checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
