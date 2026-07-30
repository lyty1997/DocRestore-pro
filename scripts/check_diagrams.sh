#!/usr/bin/env bash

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

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

# 扫描 docs/ 下所有含 ```plantuml``` 代码块的 Markdown 文件，逐个真实编译校验。
#
# 复用 .codex/skills/plantuml-in-markdown/scripts/extract_and_compile.sh 的提取
# /编译逻辑，本脚本只做"发现文件 + 汇总结果"这层薄封装。仓库里一个 plantuml 块
# 都没有时直接 exit 0（没有东西要校验，不是失败）。
#
# 用法：
#   bash scripts/check_diagrams.sh
#   PUML_JAR=/path/to/plantuml.jar bash scripts/check_diagrams.sh

set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXTRACT_SCRIPT="$ROOT/.codex/skills/plantuml-in-markdown/scripts/extract_and_compile.sh"
OUT_ROOT="${TMPDIR:-/tmp}/docrestore_puml_check"

if [ ! -f "$EXTRACT_SCRIPT" ]; then
  echo "check_diagrams: 找不到 $EXTRACT_SCRIPT" >&2
  exit 2
fi

mapfile -d '' -t md_files < <(grep -rlZ '^```plantuml$' "$ROOT/docs" 2>/dev/null)

if [ "${#md_files[@]}" -eq 0 ]; then
  echo "check_diagrams: docs/ 下没有 plantuml 代码块，跳过。"
  exit 0
fi

fail=0
for md in "${md_files[@]}"; do
  rel="${md#"$ROOT"/}"
  echo
  echo "==> $rel"
  out_dir="$OUT_ROOT/$(echo "$rel" | tr '/' '_')"
  if ! bash "$EXTRACT_SCRIPT" "$md" "$out_dir"; then
    echo "FAILED: $rel" >&2
    fail=1
  fi
done

echo
if [ "$fail" -ne 0 ]; then
  echo "check_diagrams: 存在编译失败的 PlantUML 图，见上方日志。" >&2
else
  echo "check_diagrams: 全部通过。"
fi

exit "$fail"
