<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# DocRestore Codex 工作流

本文件定义项目边界和规则入口。详细执行规范按主题维护在 `codex-rules/`，避免在多个入口重复并漂移。
对话、说明、提交信息默认使用中文；代码注释和 docstring 使用中文，保留标准英文术语。

## 核心原则

**先设计，后编码；先验证，后交付。** 处理文档照片时，优先保证内容还原、格式保真、隐私保护和可审计的
失败形态，不为赶进度引入掩盖真实问题的兜底。

## 项目上下文

- 项目名：`docrestore`。
- 核心目标：处理一组文档屏幕拍摄照片，还原为原文格式的 Markdown 文档。
- OCR 引擎：PaddleOCR 为主，DeepSeek-OCR-2 作为备用。
- LLM 整理：可配置接口，支持云端 API 和本地 LLM；当前 GPU 主要留给 OCR，LLM 默认走云端。
- 开发优先级：先完成“文档照片 -> Markdown”，后续再迭代“IDE 代码照片 -> 源文件”。
- 商业边界：公开前身冻结在 `19ca6b1`；本仓采用全闭源商业后继，仓库级许可证和文件头已完成工程迁移，
  但对外发行 `C0` 仍受正式 EULA、依赖/模型审计、SBOM 与真实安装包复核阻塞。新功能开发或许可/发行
  改动前必须先读取 `docs/zh/commercial-boundary.md`；新文件默认使用
  `LicenseRef-DocRestore-Commercial`，修改公开基线文件时必须保留 Apache 来源和显著修改声明，不得
  向公开仓自动同步。

## 执行流程

1. 检查工作区状态，读取本文件、`docs/README.md` 和 `codex-rules/global-AGENTS.md`。
2. 按 `codex-rules/topics.md` 只加载与当前任务相关的专项规则和设计文档。
3. 涉及架构、数据模型、OCR / LLM 链路、对外 API、隐私边界或长期运行资源时，先更新设计文档并在需要
   取舍时取得用户确认。
4. 按改动范围完成验证，汇报证据与遗留问题，并更新 `docs/zh/progress.md`。

## 文档与事实源

- 文档入口：`docs/README.md`；当前实现设计以 `docs/zh/` 为主。
- 中文文档：`docs/zh/`；English docs：`docs/en/`；开发进度：`docs/zh/progress.md`。
- 架构变更前必须查看 `docs/zh/architecture.md` 和对应模块文档。
- 当前已知问题的唯一台账为 `docs/zh/known-issues.md`；执行前先按任务关键词检索相关条目，修复沉淀出
  可复用经验时更新相关条目，不另建重复台账。
- 开源基线、商业资产、第三方/客户资产与商业许可生效门的唯一事实源为
  `docs/zh/commercial-boundary.md`。
- 冲突优先级：系统 / 开发者 / 用户显式指令 → 本文件 → 已确认的专项设计 → `codex-rules/rules/` 专项
  规则 → 已知问题经验。冲突时采用更保守、对用户数据和外部状态影响更小的方案。

## 规则分层

- `codex-rules/global-AGENTS.md`：规则加载顺序、优先级和上下文控制。
- `codex-rules/topics.md`：任务主题到专项规则与设计真相源的路由。
- `codex-rules/rules/`：Codex 工作流、质量门禁、Python、TypeScript / 前端、Markdown / PlantUML、
  测试数据和 Git 工作流等细则。
- `CLAUDE.md` 仅为 Claude Code 兼容导航，不是独立规则真相源。

## Codex 技能

- PlantUML：见 `.codex/skills/plantuml-in-markdown/SKILL.md`。
- 大图预览：见 `.codex/skills/view-gel-image/SKILL.md`。
- Claude hook 的 Codex 替代说明：见 `.codex/hooks/README.md`。
