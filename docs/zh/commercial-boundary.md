<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0
-->

# DocRestore 开源许可与历史商业边界

> **现行决定（2026-12-02）**：持权人决定将 DocRestore Pro 的首方代码和文档按与原
> DocRestore 相同的 Apache License 2.0 授权，许可证正文见 [LICENSE](../../LICENSE)。
> 公开基线版权与修改声明继续保留。第三方组件、模型、品牌素材及用户内容按实际权属与许可处理，
> 来源未确认的资料见 [来源记录](../../OPEN_SOURCE_PROVENANCE.md)。
>
> 本页余下内容保留 2026-07-30 商业迁移的历史决策与审计证据。其闭源许可、正式 EULA 和 `C0`
> 表述描述当时的商业计划；当前首方源码的授权以根 `LICENSE` 和本段决定为准。

> 状态：**仓库级许可证迁移已落地（2026-07-30），外部发行 `C0` 仍未完成**。
>
> 本文是工程与产品边界的事实源，不替代律师出具的版权、商标或合同意见。根 `LICENSE`、源码文件头、
> 包元数据、README 和 Sidebar 已切换为“公开基线 Apache-2.0 + 私有修改专有许可”的一致口径；但正式
> EULA、依赖/模型清单、SBOM、发行 allowlist 和真实安装包复核尚未完成，因此本轮不创建 `C0` tag，
> 也不授权对外分发。

## 1. 决策

采用 **“历史开源版冻结 + 全闭源商业后继”**，不采用持续演进的 Open Core：

1. 公开仓库 `lyty1997/DocRestore` 保留为 Apache-2.0 历史版本，不再自动接收本仓库的新功能、修复、
   文档或构建脚本。
2. 私有仓库 `DocRestore-pro` 的仓库级许可迁移将权利归属清晰的当前私有增量和此后全部自研修改标记为
   `LicenseRef-DocRestore-Commercial`；这包括对既有 Core 的改进，不承诺回流公开仓库。该 LicenseRef
   只保留权利，不自动向接收人授权；客户实际使用权须由书面商业协议授予。
3. 已公开的 Apache-2.0 内容、第三方依赖与模型不因进入商业安装包而变成专有资产。准确的产品表述是：

   > DocRestore Pro 是闭源商业软件，发行物包含 Apache-2.0 开源基线及其他按各自许可证提供的第三方组件。

4. 商业秘密只能建立在未公开的实现、数据、模型、运维方法和客户交付能力上。已经公开的代码、prompt、
   测试、设计与接口信息不得再作为独占商业秘密主张。

该方案符合“从现在起新增成果全部商业闭源”的目标，同时不虚构对已公开代码的独占权。

## 2. 许可时间与版本锚点

| 锚点 | 值 | 含义 |
|---|---|---|
| 公开 `main` 基线 | `19ca6b1444758d076d5c3e66b78f68d0066a4694` | 2026-07-03 最后公开的 `main` 提交 |
| 公开 `dev` 基线 | `a9fd935e463fc37ce98f0884f73327c2e8bf7955` | 与公开 `main` 的文件树相同 |
| 公开 Release | `v1.0.0` / `477e13e4f59e652d20d6741bea37f83455592905` | 已正式发布的源码版本 |
| 第一条私有后继提交 | `fffb3d545436a848c3fcb33424f3743902a78ee7` | 2026-07-05 开始的私有增量，不等于商业许可已经生效 |
| 本次审计 HEAD | `9f2601c01270ad2254066a33b8ffed68065f9e16` | 2026-07-30 边界审计使用的私有快照 |
| 许可证迁移提交 | `LICENSE_MIGRATION_SHA = 20edfc7af9e205a06fa5c2db92f831aa0562fec1` | 仓库级许可、文件头、产品许可表面与门禁的不可变审计点 |
| 外部发行批准点 | `C0_SHA = 待定` | 正式 EULA、依赖/模型、SBOM、发行物和律师复核全部通过后的签名 tag |

`19ca6b1` 是便于复现的文件树锚点，不是对“公开范围”的缩减。任何曾经出现在公开分支、标签、Release、
PR、包仓库、镜像、网页、fork 或已交付副本中的内容，都属于已公开集合；即使后来删除引用也不能恢复
其商业秘密状态或撤回已经授出的许可。

本次审计确认：

- 公开 `main` 是当前私有 HEAD 的祖先；
- `19ca6b1..9f2601c` 有 65 个提交，涉及 258 个文件，文本变更约 `+45,792/-2,333` 行；
- 迁移前根 `LICENSE`、README 和数百个文件头仍声明 Apache-2.0，公开基线之后新增的 Storage、
  ProcessSupervisor 等文件也不例外；本轮已按公开未改、公开后修改、私有新增和数据/资产例外逐类迁移；
- GitHub 当前 collaborator API 只返回 `lyty1997` 本人，但这不能证明历史成员、本地副本或其他交付
  从未存在；用户随后确认本人是当前持权主体，且 `DocRestore-pro` 从未向其他人开放、共享或交付。

`19ca6b1..9f2601c` 及迁移前工作树是本轮的 **迁移审计区**。源码层分类、文件标记、产品许可表面与
门禁已由 `20edfc7af9e205a06fa5c2db92f831aa0562fec1` 固化为不可变 `LICENSE_MIGRATION_SHA`；此后的
MinerU 清理和 Windows/WSL2 设计作为迁移后的商业后继提交继续沿用该边界：

- 私有不等于自动专有；本轮依据本人持权、未外发确认和逐路径 provenance 建立专有修改标记；
- 任何此前若实际取得带 Apache 标记副本的主体，仍可能保有该副本对应的 Apache 权利；
- 无法证明权属或许可兼容的文件继续按原许可、替换实现或从商业发行物排除；
- 源码标记完成不等于安装包可发行，客户授权和发行批准仍由 `C0` 门控制。

## 3. 四类资产

| 集合 | 定义 | 权利与处理原则 |
|---|---|---|
| O：已公开资产 | 曾公开或按 Apache-2.0 交付的源码、对象码、文档、prompt、测试、配置、图片和设计 | 既有 Apache 权利继续有效；发行时保留许可证、版权和修改声明 |
| P：商业资产 | 明确标记为 `LicenseRef-DocRestore-Commercial` 的私有自研修改，以及此后的权属清晰自研代码、文档、模型、数据和构建资产 | 适用商业源码许可、EULA、保密与客户合同；默认不公开 |
| T：第三方资产 | Python/npm/Conda/系统依赖、模型权重、字体、容器基础镜像、运行时和外部工具 | 始终适用各自许可证；逐组件记录来源、版本、哈希、商用权和再分发权 |
| C：客户资产 | 客户输入文档、配置、模板、业务规则、标注、定制素材和输出结果 | 默认归客户；DocRestore 只取得提供服务所需的有限处理权，不默认取得训练或再利用权 |

商业 EULA 只约束 P 和商业产品整体中可依法约束的部分，必须明确排除 O 与 T 已授予的权利，不能用 EULA
反向限制 Apache-2.0 或第三方许可证明确授予客户的权利。

## 4. 具体边界决策

| 维度 | 边界 |
|---|---|
| 公开源码 | `DocRestore` 的全部历史公开集合 O 永久按原许可保留，不删除历史来制造“从未公开”的假象 |
| 当前私有增量 | 已按来源迁移：权属清晰的自研修改纳入 P，公开/第三方部分保留原许可，权利未清资产排除发行 |
| 未来 Core 改进 | 从许可证迁移工作树起默认属于 P，包括 OCR、Pipeline、前后端、质量与性能改进；没有公开回流义务 |
| 商业专属模块 | 安装/更新、离线授权、Windows/WSL 运行时、企业鉴权与审计、SaaS、多租户、计量、计费、专有连接器均属于 P |
| API 与 Schema | 已公开版本及其实现知识属于 O；新的实现和内部契约属于 P。若未来公开 SDK，必须单独立项、单独仓库和单独许可证 |
| prompt、规则和评测 | 已公开版本属于 O；许可证迁移后新增 prompt、私有评测集、调优参数与失败样本属于 P，不进入客户运行包 |
| 文档和测试 | 已公开文档/测试属于 O；商业用户手册、内部设计和 Pro 测试属于 P。客户文档可授予组织内部复制权，不默认允许再发布 |
| 品牌与商标 | 软件许可和商标分离；`DocRestore Pro` 名称、商业版 Logo 与视觉资产另行制定商标政策。注册前不得使用 `®` |
| 模型权重 | 第三方模型属于 T；自研或微调模型只有在基础模型许可允许、训练数据权利清晰时才能纳入 P |
| 客户定制 | 通用平台、可复用改进与连接器默认归厂商；客户数据和专属配置归客户。源码买断、托管或独占功能必须单独定价签约 |
| 外部贡献 | 私仓不接收未签权利文件的代码。员工、外包和合作方需签保密、职务成果/版权转让、专利授权条款 |
| AI 辅助产出 | 保留工具服务条款、账号与人工设计/审查记录；AI trailer 不替代权属与第三方素材审计 |

Apache-2.0 不要求把后续修改公开，也允许按不同条款销售衍生产品，但不能撤销原代码已有的 Apache
许可。商业价值必须来自 P 的持续产品化与服务，而不是声称客户不能使用已经公开的 O。

## 5. 仓库与代码边界

### 5.1 仓库策略

- `DocRestore`：冻结的历史开源仓。默认不再接收功能、普通修复或私仓同步；是否保留 Issue 入口与安全
  公告另行决定。
- `DocRestore-pro`：商业产品唯一开发仓和发布源。不得配置可误推送的公开仓 push remote。
- 禁止自动双向同步。任何主动公开都必须走一次显式 `OSS_EXPORT` 审批；一旦发布，相应内容永久加入 O。
- 不重写当前 Git 历史。用公开 SHA、`C0` 和 provenance 清单保留可审计链路，比改写历史更可信。

### 5.2 目录不是唯一许可事实源

权威边界是“公开记录 + commit + 文件 provenance + 发行清单”，不能仅凭目录名判断许可。为降低后续混用，
新商业专属能力优先放在清晰目录中，例如：

```text
commercial/
├── bootstrap/
├── licensing/
├── updater/
├── windows/
├── saas/
└── connectors/
installer/
deployment/
frontend-pro/
mobile/
```

这不是 Open Core：`backend/docrestore/` 在许可证迁移后产生的自研修改同样可以属于 P。若修改公开
基线已有文件，必须保留原版权/许可信息并显著标明修改；新建商业文件才使用纯商业文件头。

## 6. 许可文件结构

当前仓库已建立以下工程级许可结构：

```text
LICENSE                         # 仓库作用域与专有源码许可说明
COPYRIGHT.md                    # 权利主体与转让链
OPEN_SOURCE_PROVENANCE.md       # DocRestore 公开基线、SHA、修改声明
THIRD_PARTY_NOTICES.md          # 第三方归属与义务
TRADEMARKS.md                   # 名称与 Logo 使用规则
LICENSES/
├── Apache-2.0.txt
└── LicenseRef-DocRestore-Commercial.txt
legal/drafts/EULA.template.txt  # 非协议、禁止随产品分发的 EULA 草案
```

`LicenseRef-DocRestore-Commercial` 采用 **no standalone grant**：取得仓库或源码不会自动获得专有材料
的使用权，真实授权必须来自书面协议、订单、entitlement 或正式 EULA。对外发行前须由适用法域律师把
草案补全为稳定文件名 `EULA.txt`；不得把带占位符的模板放入安装包。

文件标记规则：

1. 公开基线中未修改的文件保留 Apache-2.0 文件头。
2. 公开基线中被修改的文件保留原头，并增加醒目的修改版权/商业许可说明；不得用批量删除掩盖来源。
3. 权属清晰的新商业文件使用
   `SPDX-License-Identifier: LicenseRef-DocRestore-Commercial`。
4. 第三方文件原样保留其文件头；不能替换成 DocRestore 商业头。
5. 根 LICENSE、README、包元数据和当前 Sidebar 已使用一致口径；未来“关于/许可证”页与安装器必须
   展示正式 EULA 和随包开源声明。
6. PNG 等不能安全嵌入注释的商业二进制资产必须在 `OPEN_SOURCE_PROVENANCE.md` 记录精确路径与
   SHA-256，并由门禁校验存在性、普通文件类型、格式签名和内容哈希；禁止按扩展名整体跳过。

### 6.1 商业化文件如何分工

“闭源”和“收费”不是由同一个文件完成。完整商业授权至少有以下层次：

| 层次 | 回答的问题 | 本项目载体 |
|---|---|---|
| 权属 | 谁拥有可以授权的商业增量 | `COPYRIGHT.md`、Git/provenance、未来公司的书面 IP 转让 |
| 仓库许可 | 未签协议的人拿到源码后自动获得什么权利 | 根 `LICENSE` 与 `LicenseRef-DocRestore-Commercial`；当前答案是“不自动授权专有材料” |
| 客户合同 | 客户可做什么、不能做什么，责任和隐私如何分配 | 律师审核后的 EULA 或双方签署的主协议 |
| 订单 | 客户买了哪个版本、多少设备/服务器、多久、多少钱、含什么服务 | 单独的 order form、报价单或线上购买记录 |
| 技术授权 | 软件如何识别订单范围 | entitlement/license file、激活记录；它是执行合同，不是权利来源本身 |
| 第三方 carve-out | 哪些权利直接来自 Apache/MIT/LGPL 等上游，商业合同不能收回 | `OPEN_SOURCE_PROVENANCE.md`、最终 `THIRD_PARTY_NOTICES`、LICENSE 目录和 SBOM |
| 收款与税务 | 谁收款、开具何种凭证、何时续费 | 个人或未来公司的收款主体、发票/收据和订单条款；不写在源码许可证里 |

营收来自“客户接受订单并付款”，不是来自把根 `LICENSE` 改成 proprietary。早期可以采用简单的
“每个组织/部署按年授权 + 首次部署服务 + 可选支持续费”，等目标客户和使用量稳定后再决定按用户、
设备、服务器、页数或并发计量。开发期不需要现在就定死价格和计量口径。

个人法定姓名、有效通知地址和商业联系邮箱应写在最终合同/EULA 的当事人及通知条款、订单和收款凭证中。
当前占位位置是 `legal/drafts/EULA.template.txt` 的第 1 节和第 21 节。源码文件头继续使用公开标识
`lyty1997` 即可；身份证号、家庭住址等不必要敏感信息不得提交到仓库。可优先使用专门的商业邮箱和可依法
接收通知的业务地址。未来改由公司签约时，须先签书面 IP 转让，并处理既有客户协议的转让/更新。

## 7. 发行物边界

商业发布使用 **显式 allowlist** 构建，不能把整个仓库打包后再靠排除项补洞。

运行包可包含：

- 运行所需的 DocRestore Pro 对象码/运行代码与静态资源；
- 经批准的 O/T 组件及其许可证；
- EULA、开源归属、第三方通知、SBOM、版本、哈希与签名；
- 客户选购且具有再分发权的离线模型包。

运行包默认不得包含：

- `.git`、私有 Issue/PR 信息、内部设计、测试代码、benchmark、评测结果；
- `test_images/`、实拍书页、客户样本和未核验版权的图片；
- source map、调试符号、构建缓存、包管理器凭据、签名私钥、云端密钥；
- 未锁版本、未审许可证或无再分发权的依赖/模型。

Windows 安装包、托管 WSL rootfs 和 OCI 镜像都遵守同一规则。容器必须多阶段构建；敏感文件不能先
`COPY` 进某层再在后续层删除，因为旧层仍可恢复。Python/JavaScript 的编译、压缩或混淆不是可靠的
版权边界，保护主要依赖最小交付面、签名更新和合同约束。

## 8. 外部商业发行生效门 `C0`

仓库级许可证迁移必须作为独立提交，不夹带业务 feature。内部开发可以在迁移工作树上继续，但任何
客户授权、安装包/容器/wheel 对外分发或生产交付都必须先通过 `C0`。

### 8.1 权属与公开面审计

- [x] 确认当前持权主体为个人，仓库声明使用公开标识 `lyty1997`；用户确认 Pro 私仓从未向他人开放或
  交付。
- [ ] 正式对外签约前，在协议中写明个人法定姓名、有效联系信息和主要签约法域；未来转公司时完成书面
  IP 转让或其他律师认可的转移。
- [x] 核对 Git 作者别名、当前私仓成员、公开分支、历史 PR、Release、fork 与可观察的交付面。
- [ ] 继续留存雇佣/职务成果、外部复制代码和 AI 辅助产出的权属证据；当前审计未发现外部自然人提交。
- [x] 对迁移审计区按公开未改、公开后修改、私有新增、复制派生和不可嵌注释资产完成来源分类；详细记录见
  根 [`OPEN_SOURCE_PROVENANCE.md`](../../OPEN_SOURCE_PROVENANCE.md)。
- [ ] 逐张审计 Logo、图标、字体、测试图片、书页照片和客户样本的版权与隐私。

### 8.2 依赖与模型审计

- [ ] 锁定 Python、npm、Conda、系统包、容器基础镜像和模型的精确版本/revision 与 SHA256。
- [x] 完成开发期源码树第一轮许可审计，覆盖 Python/npm、OCR/NER 模型、GPU/外部工具、Logo/图标和
  测试图片；结论与证据见 [`third-party-license-audit.md`](third-party-license-audit.md)。
- [ ] 建许可证 allowlist；GPL/AGPL/SSPL、非商用、收入/MAU 门槛、在线署名和其他自定义许可必须人工审批。
- [ ] 为源码和最终二进制分别生成 SBOM，并验证许可证文件实际进入安装包。
- [ ] 记录每个模型的代码许可、权重许可、商用权、再分发权和 `trust_remote_code` 执行面。

当前明确阻塞项：

- Python 依赖尚无分平台精确 lock/hash；现有 Conda 环境和模型缓存不是可发行物料清单。
- PaddleX 当前解析样本的必需依赖 `aistudio-sdk` 未找到明确再分发许可；问题解决前不得随包交付。
- `easydict` 为 LGPL-3.0，首版优先替换；OpenCV、PDFium 和其他 native wheel 必须保留其完整第三方
  许可集合，不能只登记顶层包许可证。
- 前端运行图未发现 copyleft，但 `@arnog/colors@0.5.0` 缺可恢复的 MIT copyright notice，KaTeX
  webfonts/部分 glyph 还需 OFL-1.1，须在 `C0` 前解决。
- Paddle-only Linux 内部 staging 已建立 wheel/hash、聚合 profile 和逐模型 revision/tree digest
  契约；这些工程身份仍不是再分发授权。DeepSeek 不在首个 #46 production profile 内；NVIDIA runtime
  只能按 EULA 明确的 redistributable 范围交付，不能复制完整 CUDA/Conda 开发环境。
- 书页/屏幕照片、OCR fixture、未使用的第三方社交图标和模型缓存排除发行。公开基线旧
  `logo_light.png` 带 Google Generative AI/C2PA/SynthID provenance；当前两张替换 Logo 已由精确
  路径和 SHA-256 纳入商业二进制门禁，且当前文件未携带该元数据，但元数据消失不等于权属完成。
  正式对外品牌发布前仍须留存设计源文件、创作/委托记录、工具条款、素材清单和必要转让。

### 8.3 许可迁移与门禁

- [ ] 由律师审核 `LICENSE`、EULA、开源 carve-out、客户定制 IP 条款与商标政策。
- [x] 建立 §6 的仓库级许可文件和 EULA 草案，按 provenance 迁移文件头，没有批量抹除 Apache 来源。
- [x] 更新中英文 README、Python/npm 包元数据和 Sidebar 许可证口径；当前尚无安装器、容器定义或
  “关于/许可证”页可更新。
- [x] Python wheel 使用 PEP 639 混合许可表达式，并实测携带根许可、Apache 全文、商业 LicenseRef、
  copyright、provenance、第三方声明和商标政策；EULA 草案不进入 wheel。
- [x] 质量门禁和 pre-commit 增加商业/混合文件头、保留 Apache 正文、包元数据与产品许可表面检查；
  CI checkout 保留公开基线供检查复现。
- [ ] CI 增加第三方许可证 allowlist、发布物 allowlist、SBOM、source map 和测试样本泄漏检查。
- [ ] CI 阻止商业提交或发行物进入公开 remote/registry。
- [ ] 对迁移后的真实安装包做逐文件复核，再创建签名 `C0` tag 并填写 `C0_SHA`。

`C0` 的完成标准是：对商业安装包中的每一个文件或组件，都能回答“谁拥有、依据什么许可、来自哪里、
固定在哪个版本、是否允许商用与再分发”。

## 9. 当前暂停项与后续决策

在 `C0` 完成前：

- 不向公开仓库同步本仓任何提交；
- 不对外分发当前 Pro 源码、wheel、安装包或容器；
- 新文件默认使用纯商业 SPDX；修改公开基线或复制派生文件时保留 Apache 来源并增加修改声明；
- 不向客户或未签保密/IP 条款的协作者提供 `.git` 或完整历史，交付只使用审计后的无历史快照；
- 内部新开发必须持续使用商业文件头并通过许可证边界门禁；新增依赖/模型在进入发行路径前完成审计。

用户已确认：

1. 当前商业版权主体为个人，未来可能转为公司；
2. `DocRestore-pro` 从未向除本人之外的任何人提供访问或副本。

仍待决定：

1. 公开仓库是直接归档，还是保留 Issue/安全公告作为获客入口；
2. 正式 EULA 使用的个人法定姓名、联系信息、主要签约法域、授权计量口径和争议解决机制。

## 10. 依据

- [DocRestore 公开仓库](https://github.com/lyty1997/DocRestore)
- [公开 `main` 基线](https://github.com/lyty1997/DocRestore/tree/19ca6b1444758d076d5c3e66b78f68d0066a4694)
- [v1.0.0 Release](https://github.com/lyty1997/DocRestore/releases/tag/v1.0.0)
- [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
- [Apache Licensing and Distribution FAQ](https://www.apache.org/foundation/license-faq.html)
- [SPDX：在源码中使用自定义 `LicenseRef`](https://spdx.github.io/spdx-spec/v2.3/using-SPDX-short-identifiers-in-source-files/)
- [PyPA：PEP 639 许可证与 `license-files`](https://packaging.python.org/en/latest/guides/writing-pyproject-toml/#license-and-license-files)
- [Hatch：项目许可证元数据](https://hatch.pypa.io/latest/config/metadata/#license)
- [GitHub：Licensing a repository](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)
- [第三方许可审计](third-party-license-audit.md)
- [Pro 版架构草案](pro-architecture.md)
- [Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md)
