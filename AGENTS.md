<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# DocRestore 工作约定

对话、文档和提交说明默认中文；代码注释与 docstring 使用中文，保留标准英文术语。
遵循第一性原理与奥卡姆剃刀，独立审视证据与高内聚低耦合；设计和实现自主做有判别力的消融，
适时做对抗审查，列明不确定性。保证内容还原、格式保真、隐私与可审计失败，不用静默降级掩盖问题。

## 项目边界

- `docrestore` 将连续文档照片、PDF/PPTX 还原为 Markdown / 结构化产物，保留批量、跨页去重与归并能力。
  目标与优先级以 [个人移动图书馆](docs/zh/personal-library-product.md) 为准，现有代码模式按已交付能力维护。
- 首先验证每次快门保存系统相册与 App 加密队列、同一 LAN 后台同步已配对本地服务、结束拍摄生成暂存
  文档、用户明确选择录入；再做资料库、检索与有来源的问答。R0/R1 只实现和验收 Android，HarmonyOS
  待真实需求成立后另做 spike、不承诺兼容；iOS 不进入路线、代码或 CI。
- 移动采集主链仅连接同一 LAN 的已配对服务。R0/R1 不做公网发现、NAT 穿透或中继，DocRestore 不运营
  中继；未来异地接入只提供用户自管基础设施所需工具，见 [移动连接](docs/zh/mobile-connectivity.md)。
- PaddleOCR 主用、DeepSeek-OCR-2 备用；通用 LLM 可配置云端或本地。`lab_report` 等保密 profile 锁定
  本地 OCR/LLM，禁止云端自动回退。系统相册可能同步云端，**该 profile 编码前须按产品文档 Q6 取得
  用户确认**；服务端 `local_only` 不代表全链零外流。
- 用户确认录入前不得建立 Source、索引或 embedding；问答须定位来源证据，实验数值、单位和样品标识
  不得静默猜测。原图、暂存产物、索引与 embedding 均按用户内容保护；不读取、打印或写入密钥，
  真实用户内容仅按授权处理。
- 本仓为全闭源商业后继，公开前身冻结于 `19ca6b1`，不得自动同步公开仓。新功能或许可 / 发行改动前读
  [商业边界](docs/zh/commercial-boundary.md)：新文件默认 `LicenseRef-DocRestore-Commercial`，公开基线
  文件保留 Apache 来源与显著修改声明；`C0` 仍待正式 EULA、依赖 / 模型审计、SBOM 与真实安装包复核。

## 执行

1. 检查工作区并保留已有改动；按 [topics](codex-rules/topics.md) 读取命中的规则和设计，已在上下文中的
   内容不重复读。当前设计以 `docs/zh/` 为准；位置不明才查 [文档索引](docs/README.md)。执行前在
   [已知问题](docs/zh/known-issues.md) 按任务关键词检索，只读相关条目，大文件先定位再读局部。
2. 架构、部署、数据模型、OCR/LLM 链路、API、隐私、状态机或长期资源契约变更，先读
   [架构](docs/zh/architecture.md) 与模块文档并更新设计；核对上下游输入输出，联调前用合成参数验证契约。
   仅未决取舍或缺少授权时确认，已有确认持续有效，常规实现自行推进。
3. 手工编辑用 `apply_patch`；复杂任务维护计划，恢复时核对计划与 diff。工具失败先定位原因再调整调用，
   补丁冲突先重读目标，不用整文件覆盖绕开冲突。commit / push 仅在用户要求时执行。
4. 有改动时按 [质量门禁](codex-rules/rules/quality-gates.md) 验证并更新 [进度](docs/zh/progress.md)，
   可复用修复经验写入唯一已知问题台账。交付说明结果、验证与遗留，未运行不写成通过。

## 缺陷核实与根因修复

- **先核实。** 把缺陷报告或 review 意见当作待验证的假设。对照当前合同，沿实际调用入口用最小反例比较预期与实测。难以稳定复现时，用源码、固定依赖或运行记录核验触发条件；证据不足时说明缺口，继续处理已确认项。
- **找到根因和共同点。** 从错误结果往回追，定位本应保证正确行为的那一层。遇到重复报告或相似故障，检查共用逻辑、并行入口和下游消费者，用反例判断是否同源。在负责该约束的层修复，并覆盖已证实的同源路径；成因不同的分别处理。
- **证明修复有效。** 用同一反例验证旧实现失败、修复后通过，再验证正常路径和受影响的同类入口。验证到调用方实际可见的结果或资源的最终状态，交付时说明根因、影响范围及仍未核实之处。

优先级：系统 / 开发者 / 用户显式指令 → 本文件 → 已确认设计 → 专项规则与 skills → 已知问题经验。
未能消解的冲突选对用户数据和外部状态影响更小的方案并说明。`CLAUDE.md`、旧 global / workflow
文件仅作兼容导航；技能由 topics 按实际任务选择。
