<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# DocRestore 规则主题路由

只读取与当前任务直接相关的行。跨主题任务可组合多行；“可能有用”不构成加载理由。设计文档的细粒度
入口仍以 [docs/README.md](../docs/README.md) 与对应中文索引为准。

| 主题 / 触发词 | 必读规则 | 优先设计真相源 |
|---|---|---|
| 通用执行、设计、诊断、验证、交付或工具失败 | [codex 工作流](rules/codex-workflow.md)、[质量门禁](rules/quality-gates.md) | [docs/README.md](../docs/README.md) |
| Python、后端、API、OCR、LLM、文件处理、异步、线程或子进程 | [Python 与资源安全](rules/python-coding-rules.md)、[质量门禁](rules/quality-gates.md) | [后端索引](../docs/zh/backend/README.md) 与对应模块文档 |
| TypeScript、JavaScript、React、前端状态或 UI | [TypeScript / 前端](rules/typescript-coding-rules.md)、[质量门禁](rules/quality-gates.md) | [前端索引](../docs/zh/frontend/README.md) 与对应功能文档 |
| Markdown、设计文档、链接、PlantUML 图表 | [Markdown 文档](rules/markdown-docs.md)、[质量门禁](rules/quality-gates.md) | 待修改文档、[架构](../docs/zh/architecture.md) |
| 商业、闭源、开源、许可、版权、商标、依赖合规、安装包或发行物 | [codex 工作流](rules/codex-workflow.md)、[Markdown 文档](rules/markdown-docs.md)、[质量门禁](rules/quality-gates.md) | [开源基线与商业闭源边界](../docs/zh/commercial-boundary.md) |
| 测试、fixture、OCR 样本、文件名或数据集断言 | [测试数据](rules/test-data-rules.md)、对应语言规则、[质量门禁](rules/quality-gates.md) | 当前测试、输入 fixture 与对应模块文档 |
| Git、分支、commit、push、PR 或 CI | [Git 工作流](rules/git-workflow.md) | 仓库 hook、[CI workflow](../.github/workflows/ci.yml) |
| GitHub Issue、Epic、Sub-issue、任务拆解、依赖或 DAG | [GitHub Issue 工作流](rules/github-issues.md)、[codex 工作流](rules/codex-workflow.md) | 对应设计文档、[开发进度](../docs/zh/progress.md) |

## 问题入口

- 当前有效问题和可复用处理策略：[`docs/zh/known-issues.md`](../docs/zh/known-issues.md)。
- 迭代流水与完成记录：[`docs/zh/progress.md`](../docs/zh/progress.md)，不是设计契约。
