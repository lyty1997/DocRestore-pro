<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# DocRestore Codex 规则入口

本文件只定义规则加载顺序，不重复项目规范。根目录 `AGENTS.md` 定义项目边界，`docs/` 是设计
真相源，`codex-rules/` 仅约束执行方式。

## 加载协议

1. 读取根目录 `AGENTS.md`，检查工作区现有改动。
2. 读取 `docs/README.md`，定位本次任务的专项设计文档。
3. 在 [topics.md](topics.md) 中只选择与任务直接匹配的主题，并读取该行列出的规则；禁止批量加载全部
   规则。
4. 执行前在唯一台账 [`docs/zh/known-issues.md`](../docs/zh/known-issues.md) 中按任务关键词检索；只读取
   命中的相关条目，不批量加载无关历史记录。
5. 涉及设计门范围时，先更新对应设计文档并取得用户确认，再开始编码。

## 冲突与上下文控制

- 优先级：系统 / 开发者 / 用户显式指令 → `AGENTS.md` → 已确认的专项设计 → 专项规则 → 已知问题经验。
- 规则冲突时采用更保守、对用户数据和外部状态影响更小的要求，并向用户说明。
- `docs/zh/known-issues.md` 是唯一已知问题台账；不在本目录复制第二份问题清单。
- 大文件先用 `rg` 定位标题或关键词，再按需读取局部；没有命中时不加载。
- 不读取、打印或写入密钥、token、真实账户、身份信息或其他用户隐私。
