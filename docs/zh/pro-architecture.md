<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# DocRestore Pro 基础设施与多端架构

> 状态：**基础设施决策已确认（2026-07-11），旧产品阶段顺序已被 2026-08-24 产品转型覆盖**。
> 当前产品定位、领域边界与 R0–R5 优先路线以
> [个人移动图书馆产品设计](personal-library-product.md) 为准；本文保留 Windows、自部署移动接入、
> 可选 SaaS 与开放接口的支撑设计，不代表规划能力已经实现。移动连接、服务身份和未来用户自托管远程
> 接入以 [移动连接设计](mobile-connectivity.md) 为专项事实源。
>
> 前置阅读：[pro-blockers-review.md](pro-blockers-review.md)（现状阻碍点评审，本文编号 W-*/M-*/S-*/O-* 均引用该报告）。
>
> 商业许可边界已于 2026-07-30 重新确认：本仓库采用“历史开源版冻结 + 全闭源商业后继”，不再按
> feature 向公版同步。仓库级许可证和文件头已完成工程迁移，但正式 EULA、依赖/模型审计、SBOM 与
> 真实安装包复核仍阻塞外部发行 `C0`，详见 [commercial-boundary.md](commercial-boundary.md)。
>
> Windows 首版产品路线已于 2026-07-30 收敛为“Windows 外壳 + 托管 WSL2 Linux 运行时”，其详细
> 契约以 [windows-wsl2-product-architecture.md](windows-wsl2-product-architecture.md) 为准；本文
> 只保留总体目标、部署形态和演进关系。

## 1. 背景与目标

当前 `dev` 是完整的单机全栈文档还原工具。目标产品把它下沉为高保真处理 Core，并在其上建立个人移动
图书馆。本文关注五类支撑能力：

| # | 能力 | 一句话目标 |
|---|---|---|
| G0 | 暂存与个人图书馆产品域 | 持久捕获会话、结束后出文、显式知识库准入、来源与修订、搜索和引用式问答 |
| G1 | Windows 部署 | 以 Windows 桌面体验交付托管 WSL2 Linux Core/OCR；完整功能按认证硬件矩阵支持，其他环境走显式兼容档或远程 Linux |
| G2 | 移动 App | Android 每次快门保存相册并在同一局域网后台同步已配对服务；结束拍摄后出文，由用户决定是否入库 |
| G3 | 可选 SaaS | 只有云同步/托管需求验证后，才演进到多租户 7×24 服务 |
| G4 | 专业接入 | 对接扫描、实验室和图书系统，发挥批量电子化优势 |

## 2. 设计原则

1. **复用引擎，不复用旧交互边界**：pipeline 三模式、OCR 子进程协议、LLM 精修、PII 治理、导出矩阵
   和硬件 profile 继续作为平台无关资产；`/uploads → /tasks → 下载` 只是当前工具的交互，不再是目标
   产品的领域契约。
2. **已有两根柱子继续承重**：`Storage`（S-4）与 `ProcessSupervisor`（W-1）已经为多端运行和内容保存
   提供基础，但它们不能代替 G0 的 `LiveIngest / Staging / Library / Revision / Index` 产品域。
3. **形态装配而非分支**：同一份 core，通过"装配层"按部署形态选择基础设施实现（本地 FS vs 对象存储、SQLite vs PostgreSQL、进程内执行 vs 队列 worker）。禁止为某形态 fork 代码分支。
4. **按真实领域引入持久化**：R1 只为可恢复捕获会话增加最小 Repository 与 revision event；大规模
   `TaskQueue/EventBus` 仍等到托管并发需求成立再抽象，不能把 SaaS 基础设施提前塞进个人 MVP。
5. **每阶段独立可交付**：演进路线（§9）的每个阶段有独立验收证据，不允许多个半成品并行堆积。

## 3. 总体架构

```plantuml
@startuml
skinparam componentStyle rectangle

package "接入层" {
  [电脑工作台\n批量 + 校对 + 导出] as Web
  [移动 App\n相机 + 相册 + 加密队列] as App
  [外部系统\n扫描 + 实验室 + 图书系统] as Ext
}

package "服务层" {
  [局域网接入网关\n服务身份 pinning + mTLS] as GW
  [FastAPI 应用\nREST + WebSocket] as API
}

package "暂存与个人图书馆产品域（目标新增）" {
  [LiveIngest\n捕获会话 + 双路状态 + finalize] as Live
  [Staging\n暂存文档 + 保留/清理] as Staging
  [Library + Revision\n来源 + 版本 + EvidenceAnchor] as Library
  [Index + Answer\n全文检索 + 引用式问答] as QA
}

package "平台与运行时" {
  [Storage\n已落地 LocalFS] as Storage
  [ProcessSupervisor\n已落地 POSIX] as PS
  [Repository + Queue + EventBus\n按真实并发需求引入] as Infra
}

package "高保真处理 Core（现有资产演进）" {
  [Pipeline 编排\n文档 + 代码 + PPT 三模式] as Pipeline
  [OCR 引擎管理\nworker 子进程 JSON Lines] as OCR
  [LLM 精修\ncloud + local，缓存与熔断] as LLM
  [PII 治理\nregex + NER + egress gate] as PII
  [导出矩阵\nmd json docx pdf xlsx pptx] as Output
  [硬件 Profile\nauto 档位自适应] as HW
}

Web --> GW
App --> GW : 仅同一 LAN
Ext --> GW
GW --> API
API --> Live
API --> QA
Live --> Staging
Live --> Pipeline : 页面预处理或 finalize
Pipeline --> Staging : 发布完整暂存文档
Staging --> Library : 仅用户显式录入
Library --> QA : revision 建索引
Library --> Storage
Staging --> Storage
Live --> Infra
Pipeline --> OCR
Pipeline --> LLM
Pipeline --> PII
Pipeline --> Output
Pipeline --> Storage
OCR --> PS
OCR --> HW
Infra --> Pipeline : 需要时异步调度
@enduml
```

说明：
- **接入网关**在桌面/家庭服务器形态退化为 FastAPI 内建中间件（现有 Bearer 鉴权 + 新增 TLS）；SaaS 形态才是独立组件（负载均衡 + API key + 限流 + 计量）。
- `LiveIngest / Staging / Library / Index / Answer` 是产品转型新增的稳定职责；当前代码尚不存在这些模块，不能把
  `TaskManager` 或输出目录改名后冒充已经完成资料库领域建模。
- Storage 与 ProcessSupervisor 已落地的事实以各自专项文档为准；平台队列和多租户仍是远期选项。

## 4. 部署形态矩阵

| 维度 | D1 桌面 Linux（现状） | D2 桌面 Windows（G1） | D3 家庭服务器 + 移动端（G2） | D4 SaaS（G3/G4） |
|---|---|---|---|---|
| 存储 | 本地 FS | WSL ext4 LocalFS；Windows 输入/输出经 API 单次跨界 | 本地 FS | S3/MinIO |
| 持久化 | SQLite | WSL 内 SQLite | SQLite | PostgreSQL |
| 任务执行 | API 进程内 | WSL 内 API 进程执行 | API 进程内 | 队列 + worker 池 |
| 进度推送 | 进程内 WS | Windows UI ↔ WSL loopback WS | 进程内 WS | Redis pub/sub → WS |
| OCR 推理 | 本机 GPU（vl/basic） | WSL2 本机 CUDA 为主；远程 Linux/显式 basic 为兼容档 | 本机 GPU | GPU 节点池 |
| 鉴权 | device token | loopback token + 一次性 UI bootstrap | 一次性配对 + 服务身份 pinning + 逐设备 mTLS | 租户 API key |
| 进程管理 | POSIX（killpg 等四层兜底） | WSL 内 POSIX Supervisor + Windows 发行版生命周期管理 | 按宿主平台 | 容器编排托管 |
| 多租户 | 无（单用户） | 无 | 无 | tenant_id 贯穿 |
| 桌面语义端点（/filesystem 等） | 开 | **禁用服务端文件浏览**，统一上传/下载 | 开 | **禁用** |

形态最终由启动装配决定（规划值如 `desktop|windows_wsl|server|saas`）；当前代码尚未实现统一
`DOCRESTORE_DEPLOYMENT` 装配开关，不能把上表写成现有运行能力。core 的业务契约不感知形态。

## 5. G1：Windows 支持设计

> 详细设计：[DocRestore Pro Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md)。

### 5.1 首版运行边界

- Windows：签名安装器/更新器、Launcher、授权、健康检查、诊断、WebView2/浏览器和文件导入/导出。
- WSL2：FastAPI、Pipeline、SQLite、OCR Worker、PaddleOCR-VL/vLLM、模型、缓存和任务数据。
- Windows 原图通过 loopback API 单次进入 WSL ext4；最终结果通过下载 API 单次返回。禁止把
  `/mnt/c` 或 `\\wsl$` 作为 OCR 工作目录。
- WSL 内继续使用已实现的 POSIX `ProcessSupervisor`；Windows 只管理指定 `wsl.exe` 和
  `DocRestoreProRuntime` 发行版生命周期。
- Windows Job Object 与原生 basic/VL 属于后续兼容路线，不是首版依赖。

### 5.2 支持口径

首版完整能力只认证 Windows 11 x64、WSL2、RTX 30/40 和锁定驱动/runtime 组合。RTX 50/Blackwell、
RTX 20、AMD/Intel、CPU basic、DeepSeek-OCR-2 与远程 Linux 分别按专项矩阵验收，不从“上游理论可用”
推导为产品承诺。任何完整 VL → basic/远程切换都必须由用户明确选择并透出 `degraded_reason`，不得静默。

### 5.3 当前实现状态

- 已完成：Linux Core/OCR、JSON Lines Worker 协议、POSIX `ProcessSupervisor`、Storage Protocol 与
  LocalFS 实现、Storage 生产调用点 #10（应用级单实例、TaskManager 输出工作区、API/upload
  受管边界）、现有 Linux hardware profile。
- 未完成：Windows 外壳、托管 `.wsl` 发行版、生产启动入口、固定 WSL 数据根、
  GPU/性能认证、更新回滚、备份卸载、Windows CI 和 `C0` 发行。

### 5.4 验收

Windows 首版必须覆盖安装/重启、WSL 前置失败、GPU 真实模型 smoke、三模式任务、导出、定向
`wsl --terminate`、数据备份、更新回滚、完整卸载和企业策略阻断。热机 20 页吞吐要求不低于同机原生
Linux 的 90%，热机单页 P95 不高于原生 Linux 的 1.15 倍；详细矩阵见专项设计 §11/§12。

开发继续以 Linux 为主，Windows CPU CI 覆盖安装器/启动器/状态机与无 GPU 行为；GPU 正确性、性能和
显存稳定性必须在 Windows 11 实机或可复现的 Windows GPU 节点验收。

## 6. G2：移动 App 设计

### 6.1 原则

移动端的核心目标已经从“手机操作现有批量任务”调整为“快门双路保存、同一局域网后台同步已配对服务、
结束后出文并显式决定是否入库”。鉴权、资产读取和现有 Pipeline 可以复用，但当前必须先上传完整批次、
再建立 Task，且 upload session 位于进程内存，无法满足重启恢复、离线续传和 finalize 意图。G2 因此
需要四块：
**配对发现（M-1）、传输安全（M-2）、系统相册 + App 持久队列、持久 Live Ingest/Staging 契约**；
手机端不新增 OCR/LLM，不能再表述为只开发 App、本端 API 几乎不改。R0/R1 只覆盖同一局域网，不建设
公网协调面、NAT 穿透、自动端口映射或中继。连接专项契约见
[移动连接与用户自托管远程接入设计](mobile-connectivity.md)。
R0/R1 的唯一移动平台是 Android；HarmonyOS 仅在后续需求成立后另做技术 spike，iOS 当前不开发。

### 6.2 配对与局域网发现（解 M-1）

配对把稳定服务身份、易变局域网地址和逐设备授权分开。现有全局 device token 继续服务当前 Web/API，
但不得作为长期移动凭据直接写入二维码：

- 后端首次启动生成持久服务身份密钥和本地 TLS 根/服务证书；`server_id` 取服务身份公钥 SPKI 的
  SHA-256。App pin 稳定身份公钥而不是易轮换的叶证书；身份私钥丢失或服务重装后必须重新扫码配对。
- 桌面本机受鉴权界面调用 `POST /pair/sessions`，生成至少 128 bit 随机、五分钟过期且单次使用的
  `pairing_secret`。二维码只携带协议版本、`server_id`、初始局域网 origin、`pairing_id`、secret、
  身份公钥指纹和过期时间，不携带长期 device token；secret 只经请求体提交且不得进入访问日志。
- App 在系统安全存储中生成不可导出的设备密钥，按二维码指纹建立首次 TLS 连接并提交设备公钥；桌面
  显示设备名和短校验码，由用户确认后为该设备签发独立客户端证书。配对会话立即失效，服务端可单独
  查看和撤销设备，不以轮换一个共享 token 让所有手机同时失效。
- R0 必须广播 `_docrestore._tcp.local` mDNS 服务，TXT 只包含协议版本、`server_id` 和端口，不包含凭据。
  二维码给出首次地址，mDNS 负责 DHCP 换址后的重发现；App 只接受 `server_id` 与 pinned identity 均
  匹配的候选，不能信任服务名、IP 或广播本身。
- 多个配对档案可共存；每个 CaptureSession 绑定一个 `server_id`，不是某个 host/IP。会话期间可以在
  同一局域网内重发现该服务的新地址，但不得自动换到另一台服务。

### 6.3 传输安全（解 M-2）

- 移动 API 只开放 HTTPS，首版要求 TLS 1.3 并用逐设备客户端证书完成 mTLS；桌面本机可继续使用 HTTP
  loopback。非环回明文 HTTP 不再作为移动局域网过渡模式，服务身份或客户端证书校验失败均 fail-closed。
- App 配对档案持久化 `server_id`、身份公钥指纹、客户端证书安全存储引用、mDNS 服务名和最近一次局域网
  候选地址。客户端私钥不得导出；服务端只保存设备公钥/证书、权限、撤销状态和审计时间，不记录二维码
  secret 或请求 URL 中的凭据。
- 原图、临时 ID、顺序、相册状态和 finalize 意图先进入 App 加密队列；每个上传单元使用幂等键、内容
  SHA-256 和可恢复确认。TLS 提供传输机密性与完整性，内容哈希用于断点恢复和重复检测，不能替代身份
  验证。
- R0/R1 只尝试当前局域网接口上的已配对候选；不访问公网注册中心，不使用 STUN/TURN，不请求路由器
  自动端口映射，也不连接任何中继。服务不在当前局域网、Wi-Fi 客户端隔离、鉴权失败或不可达时保留
  队列并显示“等待连接本地服务所在网络”，禁止选择其他服务或云端。
- 移动捕获会话在服务端默认 `local_only`，`lab_report` 强制锁定；外部 OCR/LLM/embedding endpoint
  必须在处理前 fail-closed。反向代理不进入 R0 必需部署面；未来若支持公网网关或自建中继，也必须位于
  用户控制的基础设施并保留端到端服务身份与逐设备鉴权，不能由 DocRestore 官方代管。

### 6.4 App 本体

- **技术选型（已确认 2026-07-11）**：**React Native + Expo development build**——团队 TS 技术栈，
  API client 类型与 markdown 渲染逻辑可与 Web 前端共享；相机、相册和二维码 UI 复用 Expo 能力，
  mDNS、服务身份 pinning、mTLS、系统安全存储和可靠后台上传通过受控原生模块实现，不以 Expo Go 作为
  生产运行时。首个工程只生成 Android artifact 和 Android 真机证据，不创建 iOS target；HarmonyOS
  不能仅凭 React Native 选型推定兼容。
- 核心流程：首张快门建立本地 `CaptureSession` → 每次快门同时保存系统相册并写入 App 加密队列 →
  同一局域网内后台同步到本会话绑定的 `server_id` → 服务端可逐页预处理 → 用户结束本组后全局连续
  归并 → 返回 `StagedDocument` 预览 → 用户选择录入知识库、仅导出或丢弃服务端副本。界面不出现独立
  上传页，也不把 task ID 当用户对象。
- 弱网策略：原图、临时 ID、顺序、相册状态和 finalize 意图先持久化到设备；按单元幂等键退避重传，
  服务重启和 App 重启都可续传。离开配对服务所在局域网时暂停网络尝试，回网并重新验证身份后续传。
  WS 只负责低延迟事件，可靠恢复以递增 event ID 补拉为准；不把轮询一个内部 Task 当长期协议。
- 阅读面：配对服务在同一局域网内可达时，移动端浏览 Library/Collection/Source，支持全文搜索、来源
  回看和带引用问答；离网首版不承诺完整资料库副本，复杂版面校对留给电脑工作台。

```plantuml
@startuml
actor "用户" as User
participant "移动 App\n相机 + 加密队列" as App
collections "系统相册" as Album
collections "局域网 mDNS\n只发现候选地址" as MDNS
participant "同一局域网内已配对服务\nLive Ingest + Staging" as Srv
participant "本地高保真 Core" as Core
database "个人资料库" as Library

== 配对（一次性） ==
Srv -> Srv : 生成服务身份与短期单次 pairing session
Srv --> User : 显示 server_id + 初始 LAN 地址\n一次性 secret + 身份公钥指纹二维码
User -> App : 扫描二维码
App -> App : 在系统安全存储生成设备密钥
App -> Srv : pinned TLS 提交设备公钥与 pairing secret
Srv --> User : 显示设备名与短校验码
User -> Srv : 确认配对
Srv --> App : 签发逐设备客户端证书
Srv -> MDNS : 广播版本 + server_id + 端口\n不含任何凭据
App -> MDNS : DHCP 换址后查询原 server_id
MDNS --> App : 返回局域网候选地址
App -> App : 复核 pinned identity 后更新地址

== 快门双路与后台本地处理 ==
User -> App : 按下首个快门
App -> App : 建立本地 CaptureSession
loop 连续拍照
  User -> App : 按下快门
  App -> App : 持久化 CaptureUnit 和双路状态
  par 保存系统相册
    App -> Album : 写入原始照片
    Album --> App : album asset 回执或失败
  else 局域网后台同步
    alt 同一局域网内服务身份匹配
      App -> Srv : mTLS 后幂等上传原图
      Srv -> Core : 可选页面级预处理
      Core --> Srv : 页面中间结果
      Srv --> App : unit.accepted 或稳定错误
    else 异网、隔离或服务不可达
      App -> App : 保留加密队列\n不尝试公网、打洞或中继
    end
  end
  App --> User : 显示相册/本地同步状态
end
User -> App : 结束本组
App -> App : 持久化 finalize 意图
App -> Srv : 回到同一局域网后幂等提交 finalize
Srv -> Srv : 收齐全部有效单元
Srv -> Core : 全局保序、去重、结构恢复和精修
Core --> Srv : StagedDocument + 证据
Srv --> App : draft.ready
App --> User : 预览完整连续文档

alt 录入个人知识库
  User -> App : 选择资料库并确认
  App -> Srv : commit staged document
  Srv -> Library : 原子创建 Source + revision + 索引
else 仅导出
  User -> App : 选择导出格式
  App -> Srv : 生成下载产物，不入库
else 丢弃服务端副本
  User -> App : 确认丢弃
  App -> Srv : 删除暂存输入与派生物
  Srv --> App : 删除完成，相册不受影响
end
@enduml
```

### 6.5 未来用户自管远程边界

DocRestore 不运营公网中继，也不承担用户数据和远程流量。R0/R1 通过后，远程兼容按以下顺序单独验证：

1. 用户自有 overlay VPN 的手动 endpoint；不嵌入或代管第三方 VPN 控制面。
2. 用户有公网 IP/域名时，只暴露独立移动 Access Gateway，核心 FastAPI 与 OCR/LLM 仍保持 loopback。
3. 两端均在 CGNAT 且需求成立时，再提供用户 VPS 上的 Relay 与本地 Connector 签名制品。Relay 按不可信
   基础设施处理，不持有内容密钥，首版只在线转发、不暂存密文。

所谓“一键部署”只负责在用户已准备公网资源后完成确定性安装、最小权限配置、证书/身份关联、自检和
卸载；公网 IP、域名、VPS、VPN 账户、主机维护和带宽费用仍由用户负责。上述未来路径必须复用既有
`server_id`、逐设备凭据、CaptureSession 和幂等上传契约，不能为远程另造一套弱鉴权 API。

### 6.6 验收口径

- R0 先在 Android 真机实测相册写入、加密队列、mDNS、扫码配对、mTLS 后台传输、权限/空间失败
  和连续快门延迟，再冻结快门响应、相册落盘与同一局域网最终送达的 P50/P95/SLO；手机端 OCR 不在
  spike 范围。
- 真机闭环：无互联网的同一局域网扫码配对 → 连拍 10+ 张，每页分别看到相册与本地同步状态 → 切换到
  蜂窝/另一 Wi-Fi 后保持待传 → 回到原局域网续传 → App/服务重启与 DHCP 换址后仍能重发现同一服务 →
  finalize → 预览连续文档 → 分别验证录入、仅导出和丢弃。
- 负路径覆盖：过期/重放二维码、错误服务指纹、伪造同名 mDNS、已撤销设备证书、Wi-Fi 客户端隔离和
  非局域网地址均不得送出原图；录入前资料库与索引零新增，丢弃不删除相册。
- 配对 session、服务身份 pinning、mTLS、持久 capture session、单元幂等、finalize、staging 与 library
  commit 均需单测和契约测试；失败时保留相册和待传/暂存证据，不得让用户重新选择全部照片，也不得
  改投公网或云端。

## 7. G3：SaaS 架构设计

> 2026-08-24 产品路线将多租户 SaaS 后移：以下设计只在移动采集、个人资料库与专业批量需求得到真实
> 验证后启用，不再是当前主线。个人 MVP 不为未来 SaaS 预先引入 PostgreSQL/Redis/S3 全家桶。

### 7.1 目标形态

```plantuml
@startuml
skinparam componentStyle rectangle

node "接入" {
  [负载均衡 + TLS 终结] as LB
}

node "API 副本 xN（无状态）" {
  [FastAPI REST + WS] as API
}

node "编排 worker xM（无状态）" {
  [Pipeline worker\nLLM 精修、组装、导出] as PW
}

node "GPU 节点 xK" {
  [OCR 推理服务\nppocr-server 或 basic] as GPUSVC
}

database "PostgreSQL\n任务、租户、API key、计量" as PG
queue "Redis\n任务队列 + 进度 pub/sub" as RD
database "对象存储 S3 或 MinIO\n源图、产物、导出缓存" as S3

LB --> API
API --> PG
API --> RD : 入队 + 订阅进度
API --> S3 : 预签名直传
PW --> RD : 领取任务、心跳、发进度
PW --> PG
PW --> S3
PW --> GPUSVC : HTTP OCR 调用
@enduml
```

**演进节奏（已确认 2026-07-11）**：先在本机用 docker-compose 三件套（PostgreSQL/Redis/MinIO）+ 本机 GPU 完成全链路自测，后期再迁更高算力云服务。架构按云就绪设计（无状态副本、对象存储、队列语义），迁移只换基础设施端点、不改代码。

### 7.2 关键改造（对应评审 S-1…S-6）

**Storage 抽象（S-4，P0 先行）**——改造面最广，最先做：
- 冻结接口与 key 语义以 [Storage 专项设计](backend/storage.md) §4–§5 为准；P0 只有
  `outputs/uploads` 两个现实受管区，不提前引入 tenant key。
- 本地实现 = 现行为封装（路径不变，回归验收）；#10 每个 app 注入同一 LocalFS 实例，TaskManager 用
  `local_workspace + absorb` 包住 Pipeline 输出，API/upload 在边界走对象操作或短工作区。
- P0 SQLite 仍存本地绝对路径，依赖 `key_for_path/path_for_key` 过渡桥；DB 改存 key 与 S3 实现均在
  #16。届时 assets/download 再评估流式读或 302 预签名 URL；`source-images` 属外部 `image_dir`，
  #10 保持直读，输入纳管留 #17。
- `path_guard.py` 的"受信工作根"语义收进本地实现内部——对象存储天然无路径穿越问题。

**队列化（S-1/S-2，P3）**：
- `POST /tasks` 只写 DB + 入队；worker 领取（Redis Streams consumer group）、心跳续租、崩溃后可见性超时自动重入队——替代现状"重启一刀切标失败"（S-3 附带解决）。
- GPU 调度：进程内 `asyncio.Lock` 升级为"GPU 节点池 + worker 绑定"，ppocr-server 本就是 HTTP 服务（评审 §3.3），OCR worker 的 stdio 协议加一层 HTTP 传输适配即成远程推理服务。
- 进度：worker 发 Redis pub/sub，任意 API 副本的 WS 连接可订阅（S-6）；`TaskManager` 的订阅/广播逻辑抽 `EventBus` 接口，进程内实现（现状）与 Redis 实现并存。

**Repository 抽象 + PostgreSQL（S-3，P3）**：
- `persistence/database.py` 的 CRUD 已相对集中，抽 `TaskRepository` 接口，SQLite/PostgreSQL 双实现；`load_persisted_tasks` 全量装回内存（S-2）改为按需查询 + LRU 缓存，桌面形态也受益（启动提速）。

**多租户与配额（S-5，P4）**：
- `tenant_id` 列贯穿 tasks/results + storage key 前缀 + API key 表（hash 存储、可吊销、限额）；用量计量事件（页数/token 数）落表供计费。
- 桌面语义端点（`/filesystem/dirs`、`/sources/server`）按形态开关禁用（`DOCRESTORE_DEPLOYMENT=saas` 下不注册路由）。
- LLM 凭据按租户托管：信封加密落库或对接 KMS；桌面形态维持环境变量注入（#37 机制不变）。

**可观测性与 SLO（P3/P4 横切）**：
- Prometheus `/metrics`（任务吞吐/时延分位/队列深度/GPU 利用率）+ OTel tracing（任务全链路）+ 现有结构化日志。
- 7×24 依赖：无状态副本滚动发布、任务重入队语义、GPU 节点健康摘除、Redis/PG 高可用由托管服务承担。

### 7.3 验收口径

- 压测：单租户 100 并发任务提交不丢单；杀任一 worker 任务自动重入队完成；杀任一 API 副本 WS 断线重连后进度续收。
- 滚动发布演练：发布期间进行中任务零失败（对照现状 `_recover_interrupted` 一刀切）。

## 8. G4：开放接口设计

面向实验室、扫描和图书系统的机器对机器集成，开放接口改为“先暂存出文、再显式处置”，而不是孤立的
“一步式转换”或默认自动入库产品：

1. **批次暂存**：围绕 `CaptureSession / IngestUnit / StagedDocument` 提交批次，强制幂等键，返回部分
   失败与可重试单元；调用方随后显式选择目标 Library 或 export-only。具体路径以
   [个人移动图书馆产品设计](personal-library-product.md) §9 的专项冻结为准。
2. **Webhook 回调（解 O-1）**：对 `draft.ready/needs_review`、`library_import.completed/failed` 和批次
   终态做 HMAC-SHA256 签名、有界重试与可查投递记录。回调失败不改变处理或录入终态。
3. **Schema 版本化**：来源、修订、证据、质量报告与事件均有稳定 `schema_version` 和 JSON Schema；
   破坏性变更递增版本并保留上一版兼容期。
4. **凭据与商业化**：自部署专业版提供命名、吊销和限额的多 token；计量与支付网关推迟到 R5 真实付费
   试点成立后，不因 2026-07-11 的技术可行性决策提前建设。

旧候选 `POST /convert` 尚未实现，现撤回为产品级事实源；若后续保留，只能作为创建 StagedDocument 的
便捷封装，不能绕过显式知识库准入，也不能产生第二套结果生命周期。

## 9. 演进路线

```plantuml
@startuml
left to right direction
skinparam componentStyle rectangle

[F0 已有基础\nLinux Core + Storage + ProcessSupervisor] as F0
[R0 双路拍摄技术 spike\n系统相册 + 加密队列 + 局域网配对] as R0
[R1 本地出文闭环\nLive Ingest + Staging + 显式入库] as R1
[R2 个人资料库\n多源 + 全文检索] as R2
[R3 引用式问答] as R3
[R4 课堂 + 实验模板] as R4
[R5 纸书批量 + 专业 API] as R5
[Windows + WSL2\n个人计算节点] as Win
[可选 SaaS\n多租户 + 计量] as SaaS

F0 --> R0
R0 --> R1
R1 --> R2
R2 --> R3
R2 --> R4
R4 --> R5
F0 --> Win
Win ..> R1 : 可作为 Quality lane
R5 --> SaaS : 托管需求成立后
@enduml
```

本节只显示基础设施与产品阶段的依赖关系；每阶段完整范围和验收以
[个人移动图书馆产品设计](personal-library-product.md) §14 为准。

| 阶段 | 内容 | 本文中的基础设施作用 |
|---|---|---|
| F0（已有） | Linux Core、Storage、ProcessSupervisor、批量 Pipeline | 作为 Quality lane 与本地内容存储基础 |
| R0 | Android 系统相册、加密队列、局域网 mDNS、一次性扫码配对、mTLS、最小持久 CaptureSession/CaptureUnit 收件内核与失败恢复 | 只验证同一局域网耐久收件，不引入 finalize、Staging、iOS、HarmonyOS、手机 OCR、NAT 穿透、中继或 SaaS 设施 |
| R1 | Android 会话/页序编辑、同一局域网后台同步、finalize、事件补拉、StagedDocument 与显式处置 | 复用现有 Pipeline；新增 staging repository 与最小 `Source.admitted` 准入事务；异网时只保留队列，不建立全文/向量索引 |
| R2/R3 | 资料库、全文检索和引用式问答 | Windows/Linux 成为个人计算节点；Storage 承载长期内容 |
| R4/R5 | 课堂/实验模板、纸书批量与专业 API | 才验证 webhook、多 token、批次队列和商业计量需求 |
| 可选 SaaS | 多租户、PG/Redis/S3、计量和门户 | 只有 R5 后真实托管需求成立才启动 |

每阶段立项时按 issue workflow 拆分，先冻结用户旅程、领域/API 与失败语义，再做 mock 契约和真实联调。

## 10. 工程度自评

- **刚刚好**：保留已验证的批量 Core 和运行时，只新增用户明确要求的快门双路、本地暂存、显式入库和
  引用式问答边界；R1 先整体复用现有 Pipeline，不在手机复制 OCR，也不立即改写分布式 worker。
- **过度工程风险与规避**：① SaaS/K8s/多租户后移；② 不先做全格式和全连接器；③ 不做推送平台、社交
  或通用编辑器；④ Windows 继续是计算节点，不与移动端分别造两套资料库；⑤ R0/R1 不自研或部署公网
  协调、NAT 穿透和中继面；⑥ 远程只保留 endpoint/身份接缝，不与局域网闭环并行开发。
- **欠工程风险与规避**：① 相册与队列两路必须独立回执；② 捕获会话/finalize 意图必须可恢复，不能继续
  依赖内存 upload session；③ 暂存文档未经同意不得索引；④ 移动只连接 TLS-pinned 本地服务，保密任务
  禁止云端回退；⑤ mDNS 只发现地址，必须再次校验固定 `server_id`；⑥ 问答必须引用来源。

## 11. 决策记录

| # | 问题 | 决策 |
|---|---|---|
| Q1 | 移动 App 技术栈 | **React Native + Expo**（接受推荐） |
| Q2 | SaaS 规模与节奏 | **历史基础设施决策**：若未来启动 SaaS，先本机 docker-compose 验证再迁云；2026-08-24 已将启动时点后移到 R5 需求验证之后 |
| Q3 | Windows 加速 | **历史决策，已由 Q6 覆盖主路径**：仍不接受无提示 basic 降级；原生候选保留为后续兼容研究，不阻塞 WSL 商业首版 |
| Q4 | 开放 API 计费 | **历史范围决策，启动时点已覆盖**：技术范围可含计量/计费，但 2026-08-24 决定先验证专业付费，不提前建设支付网关 |
| Q5 | 仓库策略 | **2026-07-30 决策覆盖原同步方案**：本仓库是私有商业后继；公版冻结在 `19ca6b1` 历史基线，不自动回流 feature/修复；任何主动公开须经 `OSS_EXPORT` 审批 |
| Q6 | Windows 首版形态 | **Windows 外壳 + 托管 WSL2 Linux Core/OCR**：RTX 30/40 先认证；Windows 原生档和其他 GPU 后端不进入首版关键路径 |
| Q7 | 产品定位与优先级（2026-08-24） | **个人移动图书馆**：移动拍摄、多源摄取、个人资料库与引用式问答为主线；批量连续处理保留为差异化；Windows 作为本地计算节点，SaaS/计费后移 |
| Q8 | 移动拍摄与知识库准入（2026-08-24 二次确认） | **快门双路 + 本地处理 + 显式入库**：照片保存相册并在同一局域网后台同步已配对服务；结束拍摄后出文；用户决定是否录入知识库；手机端不先做 OCR，保密任务不外流 |
| Q9 | 移动连接范围（2026-08-24 三次确认） | **R0/R1 仅同一局域网**：用 mDNS 重发现地址、固定 `server_id` 和 mTLS 保证身份与传输；不提供公网发现、CGNAT/NAT 穿透、自动端口映射或中继，异网时保留加密队列等待回网 |
| Q10 | 远程责任边界（2026-08-24 四次确认） | **官方不运营中继，未来 BYOI**：用户自备 VPN、公网 IP/域名或 VPS；DocRestore 只提供安全接入、签名部署制品和自检，用户承担基础设施、流量与运维 |
| Q11 | 移动平台范围（2026-08-25 五次确认） | **Android only for R0/R1**：HarmonyOS 由后续真实需求触发独立技术 spike；当前不开发 iOS，也不维护其工程、签名或 CI |

## 12. 相关文档

- [阻碍点评审报告](pro-blockers-review.md)
- [个人移动图书馆产品设计](personal-library-product.md)
- [移动连接与用户自托管远程接入设计](mobile-connectivity.md)
- [Windows 外壳与 WSL2 运行时详细设计](windows-wsl2-product-architecture.md)
- [开源基线与商业闭源边界](commercial-boundary.md)
- [现有系统架构](architecture.md)
- [部署指南](deployment.md)
- [结构化 JSON 导出](json-export.md)
