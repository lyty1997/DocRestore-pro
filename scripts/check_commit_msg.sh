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

# 提交信息门禁：强制 `<type>(<scope>): <English 主题> / <中文主题>` 中英双语
# （英文在前）格式，type 限定 feat|fix|docs|style|refactor|test|chore。
#
# 由 .pre-commit-config.yaml 的 commit-msg stage 调用（`pre-commit install
# --hook-type commit-msg` 后生效），$1 为 git 传入的提交信息文件路径。

set -euo pipefail

commit_msg_file="$1"

# 取第一行非空、非注释（# 开头）内容作为主题行。
subject_line=""
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    ""|"#"*) continue ;;
    *) subject_line="$line"; break ;;
  esac
done < "$commit_msg_file"

if [ -z "$subject_line" ]; then
  echo "check_commit_msg: 提交信息为空，已阻止本次提交。" >&2
  exit 1
fi

# 由 git 自己生成主题行的提交不受本规范约束：
# merge、revert、revert 的 revert（Reapply），以及 rebase --autosquash 用的
# fixup!/squash!/amend! 前缀。
case "$subject_line" in
  "Merge "*|"Revert \""*|"Reapply \""*|"fixup! "*|"squash! "*|"amend! "*)
    exit 0
    ;;
esac

# 主题行结构：<type>(<scope>): <英文主题> / <中文主题>（中英双语，英文在前，
# 用 " / " 分隔）。" / " 前的英文段至少含一个 ASCII 字母（保证有英文、且在
# 前）；分隔符后非空（保证有第二语言主题）。只校验"英文在前 + / 分隔 + 后段
# 非空"这一结构，不做脆弱且跨平台不稳的 CJK 逐字检测，语义由人把关。
pattern='^(feat|fix|docs|style|refactor|test|chore)\([^)]+\): .*[A-Za-z].* / .+$'
if ! [[ "$subject_line" =~ $pattern ]]; then
  echo "check_commit_msg: 提交信息格式不合规，已阻止本次提交。" >&2
  echo "check_commit_msg: 期望格式：<type>(<scope>): <English 主题> / <中文主题>（中英双语，英文在前，用 ' / ' 分隔）" >&2
  echo "check_commit_msg: type 限定：feat|fix|docs|style|refactor|test|chore" >&2
  echo "check_commit_msg: 示例：feat(core): add commit-msg gate / 新增提交信息门禁" >&2
  echo "check_commit_msg: 实际收到：$subject_line" >&2
  exit 1
fi

exit 0
