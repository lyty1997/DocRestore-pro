<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# Codex 检查替代说明

Claude Code 的 `PreToolUse` / `PostToolUse` hook 不能按原事件机制直接迁移到 Codex。本目录只记录等价的
检查入口；实际规则按 [`AGENTS.md`](../../AGENTS.md) →
[`codex-rules/global-AGENTS.md`](../../codex-rules/global-AGENTS.md) →
[`codex-rules/topics.md`](../../codex-rules/topics.md) 加载。

## 统一入口

完整质量门禁：

```bash
bash scripts/check_quality.sh
```

Git 提交前全量复查：

```bash
pre-commit run --all-files
```

如果尚未安装 Git hook：

```bash
pre-commit install
pre-commit install --hook-type commit-msg
```

`pre-commit run --all-files` 不会替代 `commit-msg` 阶段。提交、push 与 CI 验收细则见
[`codex-rules/rules/git-workflow.md`](../../codex-rules/rules/git-workflow.md)；按语言和文档类型选择的
检查见 [`codex-rules/rules/quality-gates.md`](../../codex-rules/rules/quality-gates.md)。
