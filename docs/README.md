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

# DocRestore Documentation / DocRestore 文档

The current DocRestore engine converts consecutively photographed document images into formatted Markdown documents
(with illustrations). Its confirmed product direction is a mobile-first personal library: each shutter saves to the
device photo library and queues the photo to a paired service on the same LAN; after capture, the user previews the
continuous document and explicitly decides whether to add it to the knowledge base. The first mobile release does
not provide public discovery, NAT traversal, or relays; queued captures resume after the paired LAN becomes reachable.
DocRestore will not operate a relay service; any later remote access uses infrastructure managed by the user. The
first mobile implementation targets Android only. HarmonyOS requires a later demand-gated feasibility study, and iOS
is outside the current roadmap.

DocRestore 当前引擎将连续拍摄的文档照片还原为格式化的 Markdown 文档（含插图）；已确认的目标产品是
移动优先的个人图书馆：每次快门同时保存系统相册并在同一局域网内后台送往已配对本地服务，结束拍摄
后出文，由用户决定是否录入知识库。首版不提供公网发现、NAT 穿透或中继；离网时保留加密待传队列。
DocRestore 不运营中继，后续远程接入只使用用户自管基础设施。首个移动实现只做 Android；HarmonyOS
待真实需求成立后另做可行性评估，当前不开发 iOS。

## Documentation / 文档

| Language | Entry Point |
|----------|-------------|
| [English](en/README.md) | Full English documentation |
| [中文](zh/README.md) | 完整中文文档 |

## Current Source Of Truth / 当前事实源

- Android development is on hold. The desktop [single-user Wiki and citation-based RAG](zh/wiki-rag.md)
  design is approved. [Epic #171](https://github.com/lyty1997/DocRestore-pro/issues/171) tracks the planned work,
  with [design details and acceptance criteria](zh/wiki-rag-verification.md) for each work package.
  See the [local acceptance record](zh/wiki-admission-acceptance.md) for staging, admission and recovery.
- Current implementation docs live under `docs/zh/` and are the primary source for active development.
- `docs/zh/personal-library-product.md` defines the confirmed target product and roadmap; it does not claim those
  capabilities already exist.
- `docs/zh/mobile-connectivity.md` defines LAN pairing/security and the boundary for future user-managed remote access.
- `docs/zh/android-platform-baseline.md` defines the Android-only toolchain, native boundary, transport, and device-probe gate.
- `docs/zh/managed-local-llm-roadmap.md` defines the planned managed local-LLM runtime, model lifecycle, rollout
  stages, and acceptance gates; it does not claim the one-click deployment feature is implemented.
- `docs/zh/managed-local-llm-design.md` freezes the unimplemented L1 component, registry, transaction, sandbox,
  management API, pipeline identity, and recovery contracts.
- `docs/zh/progress.md` is the iteration log, not a design contract. Before coding, prefer `architecture.md` and the relevant module docs.
- AGE documents and `references/` are historical design notes unless the Chinese index explicitly links them as current.

- 暂搁 Android 开发，[单用户 Wiki、主题标签检索与逐字校对](zh/wiki-rag.md)首版已定稿，
  [#171](https://github.com/lyty1997/DocRestore-pro/issues/171) 跟踪[分期验收](zh/wiki-rag.md#9-交付与验收)，
  详见[首版决策 W1–W34](zh/personal-library-product.md#164-电脑端首版冻结清单)和
  [各工作包详细设计与验收总表](zh/wiki-rag-verification.md)，可试用[离线原型](zh/wiki-rag-prototype.html)。
  桌面暂存和准入的执行与验证见 [#173 验收记录](zh/wiki-admission-acceptance.md)。
  另见 [#150 来源归并验收](zh/issue-150-acceptance.md)。
- 当前实现文档以 `docs/zh/` 为主；开发前优先查看 `architecture.md` 和对应模块文档。
- `docs/zh/personal-library-product.md` 定义已确认的目标产品与路线，不代表其中能力已经实现。
- `docs/zh/mobile-connectivity.md` 定义局域网配对/传输安全及未来用户自管远程接入边界。
- `docs/zh/managed-local-llm-roadmap.md` 定义托管本地 LLM 的目标运行时、模型生命周期、分期路线与
  验收门；一键部署当前尚未实现。
- `docs/zh/managed-local-llm-design.md` 冻结尚未实现的 L1 组件、registry、事务、sandbox、管理 API、
  Pipeline 身份与恢复契约。
- `docs/zh/progress.md` 是迭代流水，不是接口契约。旧进度条目可能已被后续实现覆盖。
- Codex 提示词维护见 [链路精简设计](zh/codex-prompt-design.md)，仅维护 workflow / rules / skills 时读取。
- AGE 文档和 `references/` 目录默认视为历史设计记录；只有中文索引明确列为当前事实源时才按当前实现使用。

## Directory Structure / 目录结构

```
docs/
├── README.md             # This file (bilingual index)
├── progress.archive.md   # Historical progress log (2026-03 ~ 2026-05-11, frozen)
├── en/                # English documentation
│   ├── README.md
│   ├── architecture.md
│   ├── deployment.md
│   ├── backend/
│   │   ├── README.md
│   │   ├── data-models.md
│   │   ├── ocr.md
│   │   ├── processing.md
│   │   ├── llm.md
│   │   ├── privacy.md
│   │   ├── pipeline.md
│   │   ├── api.md
│   │   ├── performance_toolkit.md
│   │   └── references/
│   │       ├── deepseek-ocr2.md
│   │       ├── streaming-pipeline.md
│   │       └── pipeline-parallel.md
│   └── frontend/
│       ├── README.md
│       ├── tech-stack.md
│       └── features.md
└── zh/                # 中文文档
    ├── README.md
    ├── architecture.md
    ├── personal-library-product.md
    ├── wiki-rag.md
    ├── wiki-rag-admission.md
    ├── wiki-rag-reading.md
    ├── wiki-rag-retrieval.md
    ├── wiki-rag-integration.md
    ├── wiki-rag-verification.md
    ├── issue-150-acceptance.md
    ├── mobile-connectivity.md
    ├── managed-local-llm-roadmap.md
    ├── managed-local-llm-design.md
    ├── deployment.md
    ├── commercial-boundary.md
    ├── pro-architecture.md
    ├── windows-wsl2-product-architecture.md
    ├── known-issues.md
    ├── progress.md
    ├── backend/
    │   ├── README.md
    │   ├── data-models.md
    │   ├── ocr.md
    │   ├── processing.md
    │   ├── llm.md
    │   ├── privacy.md
    │   ├── pipeline.md
    │   ├── api.md
    │   ├── performance_toolkit.md
    │   └── references/
    │       ├── deepseek-ocr2.md
    │       ├── streaming-pipeline.md
    │       └── pipeline-parallel.md
    └── frontend/
        ├── README.md
        ├── tech-stack.md
        └── features.md
```
