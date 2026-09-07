<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# Git 工作流

## 工作区

- 不擅自切分支、重置、rebase 或丢弃改动。新分支默认 `codex/`；用户指定功能 / 修复 / 发布策略时用
  `feature/s{N}-{描述}`、`bugfix/{描述}`、`release/{版本}`。`main` 稳定发布、不直接提交；`dev` 开发主干。
- 临时 mutation 使用独立备份，复原后比对哈希；脏工作区禁止用 checkout / restore 回退文件。

## 提交

按 AGENTS 中的授权要求操作；提交前核对暂存 diff 只含本任务变更、门禁结果及无敏感信息。
提交格式（正文可以简短，必须说明实际变化）：

```text
<type>(<scope>): <English> / <中文>

改动：
- 具体变化。

影响：
- 用户可见行为、兼容性及涉及的数据 / 外部状态 / 安全边界。

验证：
- 实际检查与结果；未运行的必需检查及原因。

边界 / 遗留：（有则写）
- 未完成事项或后续 issue。
```

- `type` 为 `feat|fix|docs|style|refactor|test|chore`；人工提交正文必须有“改动 / 影响 / 验证”。
  涉及真实接口、用户数据、外部状态或安全边界时明确风险变化；多行消息用 `git commit -F`。
- 不添加 AI 署名，不绕过 hook。首次安装运行 `pre-commit install` 与
  `pre-commit install --hook-type commit-msg`；`pre-commit run --all-files` 不替代 commit-msg 阶段。
  主题由 hook 校验，正文仍需人工核对。

## CI

push 到 `main` / `dev` 或合并 PR 后，用 `gh run watch` / `gh pr checks --watch` 观察对应 run 至
`completed` 且 `conclusion=success`；失败则定位、复现、修复、重跑并再次观察，红色或未知不能算完成。
实际 job 与触发范围见 [.github/workflows/ci.yml](../../.github/workflows/ci.yml)。
