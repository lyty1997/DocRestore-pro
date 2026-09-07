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
- 目标产品：把相机、文件和批量资料持续变成可搜索、可追溯、可问答的个人移动图书馆；产品设计事实源为
  `docs/zh/personal-library-product.md`。
- 当前核心资产：处理连续拍摄的文档照片、PDF/PPTX 等输入，还原为格式化 Markdown/结构化产物；批量
  处理、跨页去重和连续内容归并仍是产品差异化能力。
- OCR 引擎：PaddleOCR 为主，DeepSeek-OCR-2 作为备用。
- LLM 整理：可配置接口，支持云端 API 和本地 LLM；当前通用任务默认可走云端，但移动采集主链只连接
  与手机处于同一局域网的已配对本地服务端，`lab_report` 等保密 profile 必须锁定本地 OCR/LLM 且禁止
  云端自动回退。
- 产品开发优先级：先验证“每次快门同时保存系统相册与 App 加密队列 → 同一局域网后台同步已配对服务 →
  结束拍摄后生成暂存文档 → 用户明确选择是否录入知识库”的垂直闭环，再建设个人资料库、全文检索和
  带来源引用的智能问答，随后产品化课堂 PPT、实验报告和纸书批量电子化；现有代码模式作为已交付能力
  维护，不再是下一阶段主线。R0/R1 不建设公网发现、NAT 穿透或中继；DocRestore 不运营中继，未来异地
  接入只提供用户自有 VPN、公网网关或自建中继所需的安全接入与部署工具，专项事实源为
  `docs/zh/mobile-connectivity.md`。
- 移动平台范围：R0/R1 只实现和验收 Android。HarmonyOS 仅在后续真实需求成立后另做技术 spike，不
  预先承诺 React Native、原生模块或安装包兼容；iOS 不进入当前路线、任务、代码和 CI。
- 信任边界：用户确认录入前不得建立 Source、索引或 embedding；问答必须定位来源证据；实验数值、
  单位与样品标识不得由 LLM 静默猜测；原图、暂存产物、索引与 embedding 均按用户内容保护。
- 未决安全门：系统相册可能自动同步云端，与 `lab_report` 的严格本地承诺冲突；该 profile 编码前必须按
  `docs/zh/personal-library-product.md` Q6 取得用户确认，不得只凭服务端 `local_only` 宣称全链零外流。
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
- `codex-rules/rules/`：Codex 工作流、质量门禁、GitHub Issue、Python、TypeScript / 前端、
  Markdown / PlantUML、测试数据和 Git 工作流等细则。
- `CLAUDE.md` 仅为 Claude Code 兼容导航，不是独立规则真相源。

## Codex 技能

- PlantUML：见 `.codex/skills/plantuml-in-markdown/SKILL.md`。
- 大图预览：见 `.codex/skills/view-gel-image/SKILL.md`。
- Claude hook 的 Codex 替代说明：见 `.codex/hooks/README.md`。

## 激活提示词
- 遵循第一性原理
- 适时使用对抗式审查
- 设计和实现时自主完成消融实验，使用奥卡姆剃刀
- 列出所有不自信的点
- 保持独立思考和批判性思维
- 时刻审视项目是否高内聚低耦合
