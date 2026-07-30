<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

<!--
作者：lyty1997（Vincent-lu）
GitHub：https://github.com/lyty1997
文件摘要：规定工作区保护、提交信息、push 权限和 CI 成功验收要求。
-->

# Git 工作流

## 工作区

- 不擅自切分支、重置、rebase 或丢弃改动；需要新分支时默认 `codex/` 前缀，除非用户另定策略。
- 手工编辑用 `apply_patch`。临时 mutation 使用独立备份并在复原后比对哈希；禁止在脏工作区用 checkout /
  restore 回退文件。
- `main` 为稳定发布分支，不直接提交；`dev` 为开发主干。
- 用户明确采用功能、修复或发布分支策略时，分别使用 `feature/s{N}-{描述}`、`bugfix/{描述}`、
  `release/{版本}`；未指定时仍以上述 `codex/` 前缀为准。

## 提交

仅在用户要求时提交或 push。提交前确认：

- `git status` / diff 只含本任务变更；
- 相关门禁已通过或未运行原因已明确；
- 无密钥、token、真实账户或资金隐私。

提交信息使用以下完整格式；不能只写双语主题，也不能在正文重复主题而不说明实际变化：

```text
<type>(<scope>): <English subject> / <中文主题>

改动：
- 具体修改了哪些模块、接口、数据流或行为。

影响：
- 说明用户可见行为、兼容性、审计 / 安全边界及未改变的关键语义。

验证：
- 写明实际运行的测试、lint、typecheck、门禁及其结果；未运行的项目须说明原因。

边界 / 遗留：（有则填写）
- 说明未纳入本提交的范围、后续 issue 或已知限制。
```

- 主题必须遵守仓库 hook 约定的 `<type>(<scope>): <English> / <中文>`；`type` 使用
  `feat|fix|docs|style|refactor|test|chore`。
- 所有人工创建的功能、修复、重构、测试与文档提交，正文至少包含“改动 / 影响 / 验证”；内容简单时可以
  精简，但不得省略。
- 涉及交易、券商、账户、资金、数据模型、外部状态或安全边界时，正文必须明确写出是否触碰真实接口、
  是否改变风险范围。
- 复杂或多行内容使用消息文件传给 `git commit -F`，避免 shell 转义破坏格式。
- 不添加 AI 署名，不绕过 hook。
- `.pre-commit-config.yaml` 的 `commit-msg-format` hook 当前机器校验双语主题；完整正文仍是人工提交的
  强制规则。首次克隆后除 `pre-commit install` 外还需额外执行一次
  `pre-commit install --hook-type commit-msg`。

## CI

push 到 `main` / `dev` 或合并 PR 后持续观察 CI；最终必须确认 run 为 `completed` 且
`conclusion=success`。失败则定位、本地复现、修复、重跑并再次观察；红色或未知状态不能汇报完成。

CI 见 `.github/workflows/ci.yml`：`quality` job 运行 `bash scripts/check_quality.sh`，`diagrams` job 编译
校验 `docs/` 下所有 PlantUML 图。使用 `gh run watch` / `gh pr checks --watch` 跟踪对应 run。
