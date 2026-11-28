<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# GitHub Issue 工作流

## 拆解与关系

- 先在专项设计冻结范围、输入输出、失败语义与验收谓词。Issue 管排期、责任、依赖与证据导航；每个
  WBS 写目标、范围、完成定义、非目标、设计依据与必要依赖，实施前拆到可独立验收的 PR 规模。
- 执行图以 GitHub 原生 `Sub-issues` 和 `blocked by` / `blocking` 为准，正文 task list 仅作导航。
  每个 Issue 只有一个父归属；跨 Epic 用硬依赖或 `Related`，不重复挂子项。
- 创建 Issue 后立即建立原生父子与硬依赖；只保留传递约简后的直接阻塞边。非阻塞消费、背景关系和
  可并行提示写 `Related`。
- 原生依赖是 AND。OR / 用户改策路径另建 gate，挂当前有效硬依赖；切换路径时记录决策并原子更新关系。
- 评测可带 `FAIL` 证据结束，放行必须有独立 gate 且满足明确 `PASS` 谓词。最终 gate 失败保持开放并挂
  修复项，普通 closed 状态不能替代 outcome。

## 写入与复核

1. 先读仓库、标签、同名 Issue 和原生关系；准备 Epic / gate / 子项正文与直接依赖，检查验收所需事实
   是否已在上游。激活 backlog 前设优先级、owner 及项目采用的 milestone / Project；不伪造负责人和日期。
2. 创建 / 更新后立即写原生关系；REST `sub_issue_id` / `issue_id` 使用数据库 `id`，不是 `#number`。
   写入超时或结果不明，先反查标题、编号与关系再重试，避免重复创建。
3. 写后重新读取每个父项的 Sub-issues 和每个节点的 blocked by，修正正文与原生关系的差异。
   验证节点完整不重复、单父、无自依赖 / 环、入口和终点可达、条件 gate 有 PASS 谓词、独立支线不误阻塞。
4. Epic 仅在终点 gate PASS、必需子项收口且非目标 / 外部门正确保留时关闭。交付报告节点数、直接边数、
   拓扑层次或关键路径与收口条件；进度记录修改范围和远端复核证据。缺失原生关系明确列为遗留。
