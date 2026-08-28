<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# GitHub Issue 工作流

## 事实源与拆解

- 先以对应设计文档冻结范围、输入输出、失败语义和验收谓词，再创建 Issue；Issue 负责排期、责任、依赖和
  证据导航，不替代设计事实源。
- Epic 下的每个 WBS Issue 只拥有一个可独立验收的交付边界，并写明目标、范围、完成定义、非目标、设计
  依据和必要依赖。跨度明显超过一个可审查改动的 WBS 可以保留为阶段包，但进入实施前必须再拆成 PR
  规模的原生 Sub-issues。
- 独立平台 spike、商业门或其他 Epic 的任务只挂到其唯一所属父 Issue；跨 Epic 关系使用原生依赖或正文
  `Related` 链接，不把同一 Issue 同时伪装成两个父事项的子任务。

## 原生关系是强制项

- GitHub 原生 `Sub-issues` 与 Issue dependencies（`blocked by` / `blocking`）是执行图的事实源。父 Issue
  正文中的 task list、`Blocked by #N` 文本和路线图只能作为导航，不能替代原生关系。
- 创建父子 Issue 后，必须在同一工作流中立即建立原生父子关系；创建有硬前置的 Issue 后，必须立即建立
  原生 `blocked by` 关系。只创建正文引用而未创建原生关系，不得汇报为“Issue 树/DAG 已建立”。
- 原生依赖只表达“该前置未完成就不能开始或不能关闭”的直接硬约束，优先使用传递约简后的最小直接边；
  非阻塞的产物消费、背景关联和可并行提示只写 `Related`，不制造冗余调度边。
- GitHub 原生依赖按 AND 解释。`A PASS 且（B PASS 或用户明确改策）` 之类条件不得用含糊正文代替：建立
  独立 gate Issue，默认挂上当前有效的硬依赖；选择替代分支时，同步记录决策证据并原子更新原生关系。
- 评测 Issue 可以在保留 `FAIL` 证据后结束，但它不能直接充当放行门。实现路径必须依赖单独的 gate；gate
  只有满足明确 `PASS` 谓词才以 completed 关闭。最终验收 gate 失败时保持开放并挂修复项，不能用一次
  `FAIL` 关闭后让下游或 Epic 自动显得可收口。

## 创建与修改顺序

1. 读取仓库、现有标签、同名 Issue、父子和依赖关系，避免超时重试产生重复项。
2. 先写父 Epic、gate 和子 Issue 的正文草案，反推直接依赖；检查每个完成定义所需的事实源是否已经位于
   上游。
3. 创建或更新 Issue，随后建立原生 Sub-issues 和 `blocked by`。REST API 的 `sub_issue_id` / `issue_id`
   使用 Issue 的数据库 `id`，不是 `#number`；也可使用当前 `gh` 版本提供的等价原生参数。
4. 写操作超时或返回不确定结果时先按标题、编号及原生关系反查，再决定是否重试；不得直接重复创建。
5. 激活 backlog 前设置明确优先级、owner，并按项目实际管理方式补 milestone/Project 字段；仍在 backlog
   时不伪造负责人或日期。

## DAG 与关闭验证

- 远端写入后必须重新读取每个父 Issue 的原生 Sub-issues，以及每个节点的原生 `blocked by`；正文摘要与
  原生关系不一致时以修正二者为任务未完成。
- 对执行图检查：节点无缺失/重复、单一父归属、无自依赖、无环、入口与最终 gate 可达、条件 gate 有明确
  PASS 谓词、独立支线不误阻塞主 Epic。报告节点数、直接边数、拓扑层次或关键路径以及最终收口条件。
- 父 Epic 只在其终点 gate 以 `PASS` 完成、所有必需 Sub-issues 收口且非目标/外部门仍被正确保留时关闭；
  Sub-issue 的普通关闭状态不能替代 gate outcome。
- 涉及 Issue 外部状态的交付需在 `docs/zh/progress.md` 记录修改范围和远端复核证据；未成功创建的原生关系
  必须明确列为遗留，不能仅凭正文宣称完成。
