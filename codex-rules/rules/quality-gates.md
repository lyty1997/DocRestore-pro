<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 质量门禁

## 基本要求

- 交付或提交前按改动范围运行格式化、lint、typecheck、测试和安全检查；缺少当前改动必需的工具视为失败，
  不得静默跳过。
- 完整质量门禁统一使用 `bash scripts/check_quality.sh`。脚本当前覆盖 Python `mypy --strict` / `ruff`、
  `typos`、前端 typecheck / lint / Vitest、密钥扫描、Markdown 链接检查与 `pytest`；脚本实现是实际
  命令与覆盖范围的唯一事实源。
- `pre-commit run --all-files` 用于全量提交前复查。首次克隆后安装普通 hook 使用 `pre-commit install`；
  提交信息 hook 还需执行 `pre-commit install --hook-type commit-msg`。

## 按语言补充

- Python 受影响路径至少运行对应的 `mypy --strict`、`ruff check` 和 `pytest`。
- 前端受影响路径至少运行 `npm --prefix frontend run typecheck`、`npm --prefix frontend run lint` 和
  `npm --prefix frontend run test`。
- 文档或规则文件改动至少运行 `typos`、`python3 scripts/check_docs_links.py`、
  `python3 scripts/check_secrets.py` 与 `git diff --check`。

## CI

- `.github/workflows/ci.yml` 的 `quality` job 运行 `bash scripts/check_quality.sh`；`diagrams` job 编译校验
  `docs/` 下的 PlantUML 图。
- CI 的终态验收、失败修复与重新观察要求见 [Git 工作流](git-workflow.md)。
