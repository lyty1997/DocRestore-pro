<!--
Copyright 2026 @lyty1997

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modified this file after 2026-07-03.
-->

# DocRestore 文档索引

## 项目概述

**2026-12-16 首版**　暂搁 Android 开发，[电脑端 Wiki 资料库与引用式 RAG](wiki-rag.md)按 [W1–W34](personal-library-product.md#164-电脑端首版冻结清单)冻结。
[#171](https://github.com/lyty1997/DocRestore-pro/issues/171) 的[任务与验收总表](wiki-rag-verification.md)
串起[暂存录入](wiki-rag-admission.md)、[阅读校对与主题](wiki-rag-reading.md)、
[全文与图向量检索](wiki-rag-retrieval.md)、[Agent、输入、问答与草稿](wiki-rag-integration.md)。
[#173 验收记录](wiki-admission-acceptance.md)列出桌面暂存与准入的实测范围。
下述移动体验保留为长期方向。

DocRestore 当前将连续拍摄的文档照片还原为格式化的 Markdown 文档（含插图）。目标产品已经调整为
**移动优先的个人图书馆**：每次快门同时保存系统相册，并在同一局域网内后台送往用户已配对的本地
服务端；结束拍摄后生成多页连续的高保真文档，由用户决定是否录入知识库。首版不提供公网发现、NAT
穿透或中继；离网时保留加密待传队列。DocRestore 不运营中继，后续异地访问只使用用户自管基础设施。
首个移动实现只做 Android；HarmonyOS 待真实需求成立后另做可行性评估，当前不开发 iOS。
录入后的资料支持全文检索和带来源引用的智能问答。目标产品与连接边界分别见
[个人移动图书馆产品设计](personal-library-product.md) 和
[移动连接设计](mobile-connectivity.md)。

当前核心能力：
- OCR 识别（PaddleOCR / DeepSeek-OCR-2）
- 相邻页去重合并
- LLM 精修（云端/本地）
- PII 脱敏（可选）
- Web 界面与 REST API
- 代码模式：IDE 代码照片还原为源文件，支持来源图片联动、轻量诊断和人工编辑保存

## 当前事实源

为避免历史方案影响代码开发，按下面优先级读取文档：

1. 目标产品与路线：`personal-library-product.md`；移动连接专项：`mobile-connectivity.md`；托管本地 LLM
   阶段路线：`managed-local-llm-roadmap.md`，L1 实现契约：`managed-local-llm-design.md`。其中明确标记的
   目标能力不代表当前已实现。
2. 当前实现事实源：`architecture.md`、`backend/*.md`、`frontend/*.md`、`deployment.md`。
3. 迭代状态与经验沉淀：`progress.md`、`known-issues.md`。
4. 历史设计与评估：`backend/references/*.md`。这些文件可解释设计来源，但其中的“待实施”“后续”不一定仍成立，开发前必须回到当前模块文档和代码确认。

当前代码模式实现以 `backend/processing.md`、`backend/api.md`、`frontend/features.md` 和代码本身为准；代码模式布局识别的设计决策由来（v1→v2→v3 反转、行号锚点、多数据集鲁棒性结论）已凝练进 `backend/processing.md` §3.6，更早的逐数据集统计可从 git 历史检索。

## 文档结构

```
docs/zh/
├── README.md                    # 本文件（文档索引）
├── architecture.md              # 系统架构总览
├── personal-library-product.md  # 个人移动图书馆目标产品、领域边界与路线
├── wiki-rag.md                  # 个人图书馆、主题检索、引用与 Agent 接入设计
├── wiki-rag-admission.md        # 暂存期限、原件、录入事务与合成验收样例
├── issue-150-acceptance.md      # 多模式 OCR 清洗与来源归并验收拆分建议
├── mobile-connectivity.md       # 局域网连接与用户自托管远程接入边界
├── managed-local-llm-roadmap.md # 托管本地 LLM、模型生命周期与分期验收路线
├── managed-local-llm-design.md  # 托管本地 LLM L1 组件、事务、API 与恢复详细设计
├── android-platform-baseline.md # Android 工程、JS/Kotlin 边界、transport 与真机 probe 门
├── deployment.md                # 部署与环境配置
├── linux-production-runtime.md  # Linux 生产 runtime 与独立 staging 契约（#46）
├── paddle-runtime-supply-chain.md # Paddle-only OCR runtime 与模型供应链（#46）
├── reproducible-wsl-staging.md # 可复现 rootfs 与内部-only artifact 契约（#48）
├── issue-10-storage-acceptance.md # Storage 调用点收口验收记录（#10）
├── known-issues.md              # 已知问题与可复用处理策略
├── progress.md                  # 开发进度记录
├── ppt-mode.md                  # PPT 还原模式设计
├── pdf-mode.md                  # PDF 输入支持设计（Epic A）
├── pptx-input.md                # PPTX 输入支持设计（#6）
├── cursor-bbox-highlight.md     # 光标↔原图 bbox 高亮设计（Epic E · #74）
├── code-source-magnifier.md     # 代码模式源图放大镜
├── doc-content-crop.md          # 文档模式正文区自动裁剪
├── export-mode.md               # 输出导出设计（Epic D）
├── json-export.md               # JSON 结构化导出（#5）
├── ppt-layout-export.md         # PPT 版面位置导出（Epic D Phase-2b）
├── commercial-boundary.md       # 当前开源许可与历史商业边界记录
├── offline-backup.md             # 私有仓离线备份与无 Actions 同步（#50）
├── third-party-license-audit.md # Python/npm/模型/工具/素材的开发期许可审计
├── pro-blockers-review.md       # Pro 版能力阻碍点评审
├── pro-architecture.md          # Pro 版架构草案（Windows/移动/SaaS/开放 API）
├── windows-wsl2-product-architecture.md # Windows 外壳 + 托管 WSL2 运行时详细设计
├── backend/                     # 后端文档
│   ├── README.md                # 后端架构总览
│   ├── data-models.md           # 数据模型与配置
│   ├── ocr.md                   # OCR 层
│   ├── processing.md            # 清洗与去重层
│   ├── llm.md                   # LLM 精修层
│   ├── privacy.md               # PII 脱敏
│   ├── pipeline.md              # Pipeline 编排
│   ├── api.md                   # REST API
│   ├── storage.md               # Storage 抽象与本地 FS 实现（#9 / Pro P0.1）
│   ├── process-supervisor.md    # ProcessSupervisor 抽象与 POSIX 实现（#11 / Pro P0.3）
│   ├── performance_toolkit.md   # 性能观测与吞吐优化工具链
│   ├── pii-unification.md       # PII 脱敏统一设计
│   ├── pii-local-ner.md         # PII 本地 NER 详细设计（S3）
│   ├── ner-benchmark.md         # 本地 NER benchmark 留证（S3.6）
│   ├── pii-cloud-egress-gate.md # 出云闸口下沉设计（#67）
│   ├── pii-entity-overredaction-fix.md # PII 实体脱敏误伤修复
│   └── references/              # 历史/专题参考文档
│       ├── deepseek-ocr2.md     # DeepSeek-OCR-2 参考
│       ├── streaming-pipeline.md # 流式并行设计记录
│       └── pipeline-parallel.md # Pipeline 并行设计记录
└── frontend/                    # 前端文档
    ├── README.md                # 前端架构总览
    ├── tech-stack.md            # 技术栈与工程规范
    ├── features.md              # 功能与交互设计
    ├── code-viewer-perf.md      # 代码模式预览加载性能优化
    └── editor-math-design.md    # 编辑器数学公式渲染设计
```

## 快速导航

### 产品与路线

- [电脑端 Wiki 资料库与引用式 RAG](wiki-rag.md) - [主题标签搜索](wiki-rag.md#65-用主题标签限定搜索)、
  [逐字差异高亮](wiki-rag.md#逐字差异高亮)、
  [图检索](wiki-rag.md#63-按主题检索与图扩展)、[本地向量选型](wiki-rag.md#64-本地-embedding-选型)、
  引用问答与 Agent 接入，附[离线交互原型](wiki-rag-prototype.html)
- [Wiki 暂存与录入详细设计](wiki-rag-admission.md) - [已确认决策](personal-library-product.md#163-电脑端-wiki-已确认决策)、
  [录入事务](wiki-rag-admission.md#52-一次决定如何提交)与[合成验收样例](wiki-rag-admission.md#7-从输入复现验收样例)
- [个人移动图书馆产品设计](personal-library-product.md) - 新产品定位、相册/同一局域网后台双路、暂存与
  显式入库、资料库与问答契约、场景 Profile、商业假设和 R0–R5 路线
- [移动连接与用户自托管远程接入设计](mobile-connectivity.md) - 局域网发现/配对/mTLS、`local_only`
  出云边界，以及未来用户自有 VPN、公网网关和自建中继的责任划分
- [Android 工程基线与平台能力门](android-platform-baseline.md) - Android-only 版本、JS/Kotlin 所有权、
  唯一 transport、API 37 兼容 probe 与 #63/#54 共享真机矩阵
- [托管本地 LLM 路线](managed-local-llm-roadmap.md) - 一键部署、模型生命周期、Pipeline 内化、
  Linux/WSL/Windows 分期和验收门；当前是目标设计，尚未实现
- [托管本地 LLM L1 详细设计](managed-local-llm-design.md) - Linux/WSL CPU-first 的 registry、两级
  staging、sandbox/UDS、管理 API、任务身份、token budget 与停机切换；尚未实现
- [当前系统架构](architecture.md) - 已实现的照片/PDF/PPTX 还原引擎
- [Pro 基础设施与多端架构](pro-architecture.md) - Windows、移动接入、SaaS 与开放 API 的支撑能力；
  旧产品阶段顺序已由个人图书馆路线覆盖

### 新手入门
1. [系统架构总览](architecture.md) - 了解整体设计
2. [部署指南](deployment.md) - 环境配置与启动
3. [后端架构](backend/README.md) - 后端模块结构
4. [前端架构](frontend/README.md) - 前端技术栈

### 生产运行时

- [Linux 生产运行时与独立 staging 契约](linux-production-runtime.md) - 固定根、readiness、同源 SPA、生命周期和内部 prefix
- [Paddle-only runtime 与模型供应链](paddle-runtime-supply-chain.md) - 双离线 OCR 环境、聚合 profile、精确模型与握手契约
- [可复现 WSL rootfs 与内部 artifact 契约](reproducible-wsl-staging.md) - Linux 侧确定性构建、inventory/SBOM 骨架与 internal-only 门禁；不包含 Windows 实机执行
- [托管本地 LLM 路线](managed-local-llm-roadmap.md) - `llama.cpp` CPU-first 目标、模型供应链、
  readiness、资源调度和可交付阶段
- [托管本地 LLM L1 详细设计](managed-local-llm-design.md) - L1 组件所有权、状态恢复、管理面和 Pipeline
  接缝的实现契约
- [Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md) - 后续 Windows/WSL 产品层；当前不代表实机实现完成

### 后端开发
- [数据模型](backend/data-models.md) - 核心数据结构与配置
- [OCR 层](backend/ocr.md) - OCR 引擎接口与实现
- [CPU 保留插图/图表 OCR 路线调研](cpu-ocr-illustration-spike.md) - issue #1：PP-StructureV3 vs PaddleOCR-VL 实测、甜点配置与推荐
- [CPU structure 内容级调优报告](issue-40-cpu-structure-report.md) - issue #40：CPU/GPU 联合参数、UVDoc 坐标真相源、多路线实测
- [identity 几何缓存验收报告](issue-41-geometry-cache-acceptance.md) - issue #41：五页 bbox/正文非回归与零复制存储证据
- [处理层](backend/processing.md) - 清洗与去重算法
- [#150 来源归并验收](issue-150-acceptance.md) - 按样本和模式核对来源、修复、评测及放行
- [LLM 层](backend/llm.md) - 精修接口与 prompt
- [PII 脱敏层](backend/privacy.md) - PII 检测与脱敏总览
- [Pipeline](backend/pipeline.md) - 流程编排与调度
- [PDF 输入支持](pdf-mode.md) - PDF 输入解析与渲染（Epic A）
- [PPTX 输入](pptx-input.md) - 直接解析 PPTX 为 Markdown
- [PPT 还原模式](ppt-mode.md) - PPT 精修模式设计（S1）
- [API](backend/api.md) - REST 与 WebSocket 接口
- [Storage 抽象](backend/storage.md) - Storage 接口冻结签名与本地 FS 实现（#9 / Pro P0.1）
- [Storage 调用点收口验收](issue-10-storage-acceptance.md) - issue #10 的历史等价与真实 Linux GPU 证据
- [ProcessSupervisor 抽象](backend/process-supervisor.md) - 进程管理接口冻结签名与 POSIX 实现（#11 / Pro P0.3）

### 前端开发
- [技术栈](frontend/tech-stack.md) - TypeScript/React/Vite 规范
- [功能设计](frontend/features.md) - 交互流程与状态管理
- [代码模式预览加载性能优化](frontend/code-viewer-perf.md)
- [数学公式渲染设计](frontend/editor-math-design.md) - 文档模式编辑器

### 功能与专题设计
- [光标↔原图 bbox 高亮](cursor-bbox-highlight.md) - Epic E · #74
- [代码模式源图放大镜](code-source-magnifier.md) - 悬停行 → 原图局部放大
- [文档模式正文区自动裁剪](doc-content-crop.md) - OCR 前版面预处理
- [输出导出设计](export-mode.md) - Epic D：docx / PDF / xlsx / pptx
- [JSON 结构化导出](json-export.md) - 机器可读 JSON（#5）
- [PPT 版面位置导出](ppt-layout-export.md) - Epic D Phase-2b · 关联 #74

### Pro 版规划
- [个人移动图书馆产品设计](personal-library-product.md) - 个人资料库方向与移动路线；目标能力
  不等于当前实现
- [移动连接与用户自托管远程接入设计](mobile-connectivity.md) - 首版局域网闭环和未来 BYOI 远程交付契约
- [Android 工程基线与平台能力门](android-platform-baseline.md) - #54 工程版本、原生边界、平台 probe
  与真机完成门
- [托管本地 LLM 路线](managed-local-llm-roadmap.md) - 本地 LLM 部署和使用内化的 L0–L3 路线、
  累计工作量、验收矩阵和已确认产品决策
- [托管本地 LLM L1 详细设计](managed-local-llm-design.md) - registry/schema、模型事务、sandbox、
  校准、停机切换、管理 API、任务快照与 token budget
- [开源许可与历史商业边界](commercial-boundary.md) - 公开 SHA、仓库级许可证迁移、第三方素材与
  历史商业发行记录
- [私有仓离线备份与无 Actions 同步](offline-backup.md) - `git bundle`、加密 benchmark 证据、恢复演练
  与无远端 CI 阶段的本地门禁（#50）
- [第三方许可审计](third-party-license-audit.md) - Python/npm、OCR 模型、GPU/外部工具和素材的
  开发期商用与再分发核对
- [Pro 版能力阻碍点评审](pro-blockers-review.md) - Windows/移动/SaaS/开放 API 四大目标的现状 block 点
- [Pro 版架构草案](pro-architecture.md) - 部署形态矩阵与平台抽象；2026-07-11 基础设施决策仍有效，
  旧阶段顺序由 2026-08-24 产品路线覆盖
- [Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md) - Windows 首版运行边界、
  GPU 认证、安装更新、数据路径和性能门禁（设计已确认，尚未实现）

### PII / 隐私专题
- [PII 脱敏统一设计](backend/pii-unification.md) - PIIGuard + 本地 NER
- [PII 本地 NER 详细设计](backend/pii-local-ner.md) - S3
- [本地 NER benchmark 留证](backend/ner-benchmark.md) - S3.6
- [出云闸口下沉设计](backend/pii-cloud-egress-gate.md) - #67
- [PII 实体脱敏误伤修复](backend/pii-entity-overredaction-fix.md) - 结构损坏 + 误检

### 参考资料
- [DeepSeek-OCR-2 参考](backend/references/deepseek-ocr2.md)
- [Pipeline 级并行设计](backend/references/pipeline-parallel.md)
- [流式并行 Pipeline 设计](backend/references/streaming-pipeline.md)
- [性能观测与吞吐优化工具链](backend/performance_toolkit.md)
- [Codex 提示词链路精简](codex-prompt-design.md) - workflow、rules、skills 的按需加载与验证依据
- [已知问题](known-issues.md)
- [开发进度](progress.md)
- [开发进度归档（2026-03 ~ 2026-05-11）](../progress.archive.md)

## 文档维护规则

- 架构变更：先更新对应模块文档，再修改代码
- 接口变更：必须同步更新 `data-models.md` 和相关模块文档
- 新增功能：在 `progress.md` 记录，完成后更新对应模块文档
- 设计决策：记录在对应模块文档的"设计决策"章节
- AGE / references 文档若与当前模块文档冲突，以当前模块文档和代码为准；必要时在索引或模块文档中标明历史状态
