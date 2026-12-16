<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0
-->

# 按操作加载规则

只读命中行；关键词被提及不等于触发操作。跨主题取并集，同一文件只读一次。有改动再读
[质量门禁](rules/quality-gates.md)；只读问答直接查事实源，不加载编码 / 提交 / 验证流程。

| 实际操作 | 专项规则 | 事实源入口（目标已知则直接读目标） |
|---|---|---|
| Python / 后端实现、诊断；异步、线程、子进程生命周期 | [Python 与资源安全](rules/python-coding-rules.md) | [后端索引](../docs/zh/backend/README.md) |
| TypeScript / JavaScript / React 实现、诊断与 UI 修改 | [前端](rules/typescript-coding-rules.md) | [前端索引](../docs/zh/frontend/README.md) |
| Markdown / 设计文档编辑、链接或图表修改 | [Markdown](rules/markdown-docs.md) | 待修改文档；架构变更另读 [架构](../docs/zh/architecture.md) |
| 新功能、许可、商业或发行改动 | 按实际文件类型组合 | [商业边界](../docs/zh/commercial-boundary.md) |
| 编写测试、使用图片样本 / fixture / 数据集断言 | [测试数据](rules/test-data-rules.md) 及对应语言规则 | 当前输入、测试与模块契约 |
| 分支 / commit / push / PR 操作，CI 排障 | [Git](rules/git-workflow.md) | 仓库 hook、[CI](../.github/workflows/ci.yml) |
| 复杂任务拆解、验收证据与交接 | [Issue 编写与拆解](rules/issue-workflow.md) | [长任务执行流程](../AGENTS.md#长任务执行流程) |
| GitHub Issue 父子 / 依赖 / gate 维护 | [原生关系与复核](rules/github-issues.md) | 专项设计与远端原生关系 |

本地 Issue 草稿按需放在 `.agents/issue-drafts/`，不纳入 Git。检查入口见 [hooks 说明](hooks/README.md)。

## 技能

本仓任务使用以下仓库路径，避免再加载个人目录的同名实现。未触发时不读正文。

- 用户要求追问方案，或定案前需要分轮厘清相互依赖的取舍时，用 [grilling](skills/grilling/SKILL.md)。
  现状问答、已定方案的实施与验收、排障和代码审查不自动触发。
- 新增、修改或修复 PlantUML：[plantuml-in-markdown](skills/plantuml-in-markdown/SKILL.md)。
- 查看 TIFF、高位深、超大或解码失败的图像：[view-gel-image](skills/view-gel-image/SKILL.md)。

当前设计在 `docs/zh/`；`progress.md` 是流水，AGE / `references/` 默认是历史材料，只有索引明确列为
当前事实源才使用。维护提示词链路时读 [精简设计](../docs/zh/codex-prompt-design.md)，日常任务不读。
