<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 质量门禁

交付前按改动范围完成必需检查；工具缺失或失败须明确报告，不得静默跳过。通过后仅在新改动、失败或
未解决风险需要时扩测 / 重跑；低影响修改不新增仅复述实现的测试。

| 改动 | 必需检查 |
|---|---|
| Python | 受影响路径的 `mypy --strict`、`ruff check`、对应 `pytest` |
| 前端 | `npm --prefix frontend run typecheck`、`npm --prefix frontend run lint`、`npm --prefix frontend run test`；UI 另按前端规则看截图 |
| 文档 / 规则 / skill | 改动文件的 `typos`、`python3 scripts/check_docs_links.py`、`python3 scripts/check_secrets.py`、`python3 scripts/check_license_boundary.py`、`git diff --check`；skill 另验元数据和改动涉及的工作流 |

完整门禁用 `bash scripts/check_quality.sh`，命令与覆盖以脚本为准；全量提交前复查用
`pre-commit run --all-files`。hook 安装与 CI 终态见 [Git 工作流](git-workflow.md)。
