<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# DocRestore Pro 版架构草案

> 状态：**已确认（2026-07-11，决策记录见 §11），可立项拆解**（按 issue-workflow 规范逐子 issue 推进，P0 先行）。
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

公版（当前 `dev`）是完整的单机全栈文档还原工具。Pro 版在其上叠加四大能力：

| # | 能力 | 一句话目标 |
|---|---|---|
| G1 | Windows 部署 | 以 Windows 桌面体验交付托管 WSL2 Linux Core/OCR；完整功能按认证硬件矩阵支持，其他环境走显式兼容档或远程 Linux |
| G2 | 移动 App | Android/iOS App 配对连接 Linux/Windows 自部署服务，实时拍照 → 远程处理 → 移动端渲染 |
| G3 | SaaS 服务 | 多租户，7×24 高并发稳定运行 |
| G4 | 开放接口 | 对接知识库、图书馆系统等外部系统 |

## 2. 设计原则

1. **换底盘不换引擎**：pipeline 三模式、OCR 子进程协议、LLM 精修、PII 治理、导出矩阵、硬件 profile 是平台无关资产，Pro 版一行不重写，只替换其脚下的基础设施。
2. **两根柱子先立**：评审结论指出所有目标的公共前置只有两个抽象——`Storage`（S-4）与 `ProcessSupervisor`（W-1）。先把这两个接口切出来（行为不变、回归全绿），四个目标即可**并行独立推进**。
3. **形态装配而非分支**：同一份 core，通过"装配层"按部署形态选择基础设施实现（本地 FS vs 对象存储、SQLite vs PostgreSQL、进程内执行 vs 队列 worker）。禁止为某形态 fork 代码分支。
4. **抽象按需引入**：`TaskQueue`/`EventBus`/`Repository` 三个抽象**推迟到 P3（SaaS 队列化）再切**，P0 不做——单机形态用不上，提前抽象是死代码（过度工程红线）。
5. **每阶段独立可交付**：演进路线（§8）的每个阶段有独立验收证据，不允许多个半成品并行堆积。

## 3. 总体架构

```plantuml
@startuml
skinparam componentStyle rectangle

package "接入层" {
  [Web SPA] as Web
  [移动 App\nAndroid + iOS] as App
  [外部系统\n知识库 + 图书馆系统] as Ext
}

package "服务层" {
  [接入网关\nTLS 终结 + 鉴权 + 限流 + 计量] as GW
  [FastAPI 应用\nREST + WebSocket] as API
}

package "平台抽象层（Pro 新增接口）" {
  [Storage\nP0 引入] as Storage
  [ProcessSupervisor\nP0 引入] as PS
  [Repository + TaskQueue + EventBus\nP3 引入] as Infra
}

package "Core（现有资产，不动）" {
  [Pipeline 编排\n文档 + 代码 + PPT 三模式] as Pipeline
  [OCR 引擎管理\nworker 子进程 JSON Lines] as OCR
  [LLM 精修\ncloud + local，缓存与熔断] as LLM
  [PII 治理\nregex + NER + egress gate] as PII
  [导出矩阵\nmd json docx pdf xlsx pptx] as Output
  [硬件 Profile\nauto 档位自适应] as HW
}

Web --> GW
App --> GW
Ext --> GW
GW --> API
API --> Storage
API --> Infra
Pipeline --> OCR
Pipeline --> LLM
Pipeline --> PII
Pipeline --> Output
Pipeline --> Storage
OCR --> PS
OCR --> HW
Infra --> Pipeline : worker 领取任务执行
@enduml
```

说明：
- **接入网关**在桌面/家庭服务器形态退化为 FastAPI 内建中间件（现有 Bearer 鉴权 + 新增 TLS）；SaaS 形态是独立组件（负载均衡 + API key + 限流 + 计量）。
- **平台抽象层**是本草案唯一的"新架构元素"。P0 只引入 `Storage` 与 `ProcessSupervisor` 两个接口，接口切点见 §5.1、§7.2。

## 4. 部署形态矩阵

| 维度 | D1 桌面 Linux（现状） | D2 桌面 Windows（G1） | D3 家庭服务器 + 移动端（G2） | D4 SaaS（G3/G4） |
|---|---|---|---|---|
| 存储 | 本地 FS | WSL ext4 LocalFS；Windows 输入/输出经 API 单次跨界 | 本地 FS | S3/MinIO |
| 持久化 | SQLite | WSL 内 SQLite | SQLite | PostgreSQL |
| 任务执行 | API 进程内 | WSL 内 API 进程执行 | API 进程内 | 队列 + worker 池 |
| 进度推送 | 进程内 WS | Windows UI ↔ WSL loopback WS | 进程内 WS | Redis pub/sub → WS |
| OCR 推理 | 本机 GPU（vl/basic） | WSL2 本机 CUDA 为主；远程 Linux/显式 basic 为兼容档 | 本机 GPU | GPU 节点池 |
| 鉴权 | device token | loopback token + 一次性 UI bootstrap | device token + 配对 QR + TLS | 租户 API key |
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

服务端 API 面已基本齐全（评审 §2.3）：鉴权、分片上传会话、WS 进度、结构化结果与资产端点都能直接复用。移动端设计只补三块：**配对发现（M-1）、传输安全（M-2）、App 本体**。服务端改动刻意最小化。

### 6.2 配对协议（解 M-1）

复用现有 device token（`api/auth.py` 注释已预留"手机配对即用此 token"语义），补一条发现通道：

- 新增 `GET /pair/qr`（仅桌面前端可见、需已有鉴权）：服务端生成配对二维码，内容为
  `docrestore://pair?url=https://<host>:<port>&token=<device-token>&fp=<TLS 证书 SHA-256 指纹>`。
- App 扫码 → 校验证书指纹（pinning）→ 用 token 调 `GET /auth/info` 验证连通 → 持久化配对档案（多服务档案可共存：家里 Linux 一台、办公 Windows 一台）。
- token 轮换（已有 `POST /auth/token`）后旧配对失效，重新扫码即可；不做复杂的设备管理（单用户自部署场景，过度工程）。
- 局域网 mDNS 广播发现列为可选增强（P2 不做，二维码已闭环）。

### 6.3 传输安全（解 M-2）

- 后端首次启动生成自签名证书（落 `_config_dir()`，与 device token 同级），uvicorn 直接挂 TLS；证书指纹进配对二维码，App 端 pinning 校验——**指纹即信任根**，不依赖公共 CA，符合本项目隐私优先定位。
- Web 浏览器场景自签证书会告警：桌面本机访问保留 HTTP 环回（现状），仅对外/移动访问走 HTTPS。绑定非环回 + 无 TLS + 有 token 的现状组合保留但文档标注为"局域网过渡模式"。
- 反向代理（caddy/nginx）作为文档化替代路径，不内置。

### 6.4 App 本体

- **技术选型（已确认 2026-07-11）**：**React Native + Expo**——团队 TS 技术栈，API client 类型与 markdown 渲染逻辑可与 Web 前端共享；相机（expo-camera）、后台上传队列、二维码扫描均有成熟库。
- 核心流程：连拍模式（逐张即拍即传，匹配现有 per-file POST 模型）→ 建任务 → WS 进度 → 结果渲染（原生 markdown 组件 + `/tasks/{id}/assets` 图片；代码模式复用 files-index 列表视图）。
- 弱网策略：单张上传失败退避重试（同名幂等覆盖，服务端语义已支持）；WS 断线降级为轮询 `GET /tasks/{id}`；App 退后台不做推送（隐私定位不引入第三方推送），回前台刷新终态。

```plantuml
@startuml
participant "移动 App" as App
participant "自部署服务\nLinux 或 Windows" as Srv

== 配对（一次性） ==
Srv -> Srv : 桌面端生成配对二维码\nURL + token + 证书指纹
App -> Srv : 扫码后 GET /auth/info\n校验证书指纹 + token
Srv --> App : 鉴权通过 + 服务信息
App -> App : 持久化配对档案

== 实时拍照与远程处理 ==
App -> Srv : POST /uploads 建上传会话
Srv --> App : session_id
loop 连续拍照
  App -> Srv : POST 单张照片入会话
  Srv --> App : 文件回执
end
App -> Srv : POST /tasks 引用上传会话
Srv --> App : task_id
App -> Srv : WebSocket 订阅任务进度
Srv --> App : 进度帧（OCR、精修、输出）
Srv --> App : 终态帧 completed
App -> Srv : GET result.json 与 assets
App -> App : 移动端渲染结果
@enduml
```

### 6.5 验收口径

- Android + iOS 真机：扫码配对（含指纹校验失败的负路径）→ 连拍 10+ 张 → 远程处理 → 渲染含图片/表格/公式的结果；弱网（飞行模式切换）下上传重试与断线恢复可用。
- 服务端新增面（/pair/qr、TLS）有单测 + 与 App 的契约测试（mock 服务端跑 App 集成测试）。

## 7. G3：SaaS 架构设计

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

面向"知识库/图书馆系统批量转档"这类机器对机器集成，在 `/api/v1` 基础上补四件事（自部署形态即可交付前三件，不依赖 SaaS）：

1. **Webhook 回调（解 O-1）**：任务建立时可带 `callback_url`；终态（completed/failed）POST 回调，HMAC-SHA256 签名（配对时约定 secret），指数退避重试 ≤5 次，投递失败落任务 warnings 可查。
2. **一步式提交**：新增 `POST /convert`——单请求 multipart 提交多文件（或 `source_url` 由服务端拉取）+ 任务配置，内部展开为"会话+任务"；支持 `Idempotency-Key` 头防重复提交。现有三步交互式流程不动。
3. **Schema 版本化**：`result.json` 顶层加 `schema_version`（当前定 `"1"`），JSON Schema 文件入库 `docs/schemas/`，破坏性变更递增版本并保留上一版兼容期。
4. **API key 体系与计费（计费已确认入范围）**：自部署轻量版——多 token（命名、创建、吊销，替代单一 device token 共享给外部系统），不计费；SaaS 版并入租户模型（§7.2），开放 API 按用量计费——计量事件（页数/任务数/导出次数）落表 + 计费网关（对接支付渠道），均入 P4 范围。同时显式划分 public/internal 端点：public 子集进对外 OpenAPI 文档（`/docs` 保留全量供自部署调试）。

## 9. 演进路线

```plantuml
@startuml
left to right direction
skinparam componentStyle rectangle

[P0 平台抽象双柱\nStorage + ProcessSupervisor] as P0
[P1 Windows + WSL2 单机\n依赖 Storage 收口] as P1
[P2 移动配对 + App MVP\n依赖 TLS / QR] as P2
[P2.5 开放 API 自部署版\nwebhook + convert + schema] as P25
[P3 队列化 + Repository\n依赖 Storage] as P3
[P4 SaaS 多租户\n计量 + 计费 + 门户] as P4

P0 --> P1
P0 --> P2
P0 --> P25
P0 --> P3
P3 --> P4
@enduml
```

| 阶段 | 内容 | 关键验收 | 量级 |
|---|---|---|---|
| P0 | Storage + ProcessSupervisor 接口化，行为不变 | ProcessSupervisor、Storage 接口/LocalFS 与生产调用点 #10 已完成 | 中 |
| P1 | Windows：WSL GPU/性能 spike + 生产运行时 + 托管 `.wsl` + Windows 外壳 + 更新/回滚/卸载 + 认证 | [Windows/WSL2 专项设计](windows-wsl2-product-architecture.md) §11–§14 | 大 |
| P2 | 移动：TLS + 配对 QR + RN App MVP | §6.5 | 大（App 从零） |
| P2.5 | 开放 API：webhook + /convert + schema_version + 多 token | 外部系统集成 e2e demo（mock 知识库收 webhook） | 小 |
| P3 | 队列化 + PostgreSQL + Redis + S3 实现 + EventBus | §7.3 压测 | 大 |
| P4 | 多租户 + API key + 配额计量 + **计费网关** + 桌面端点禁用 + 运维面 | 多租户隔离测试 + 计量计费对账 | 大 |

P1/P2/P2.5 三条线在 P0 之后可按优先级任意排序或穿插；P3→P4 严格串行。每阶段立项时按 issue-workflow 规范拆子 issue、先对齐 API 签名、mock 自测拿证据再联调。

## 10. 工程度自评

- **刚刚好**：平台抽象仍只保留已有真实调用方的 Storage 与 ProcessSupervisor；Windows 首版把整个
  Linux Core 放进 WSL，避免再造 Windows 原生后端和远程 OCR 传输层。
- **过度工程风险与规避**：① 不上 K8s/微服务化 core；② 不做设备管理/推送服务/mDNS；③ 不移植
  vLLM 到 Windows 原生；④ 不强制 Docker Desktop；⑤ 不同时维护两套完整桌面后端。
- **欠工程风险与规避**：① WSL 不是一页安装说明，必须交付签名安装、健康检查、更新回滚、备份卸载和
  企业失败形态；② Storage 调用点与 WSL ext4 数据根未收口前不得封装发行物；③ 移动端跳过 TLS 直接
  上架会被 iOS ATS 卡住——P2 内置自签 + pinning 不可砍。

## 11. 决策记录（2026-07-11 用户确认）

| # | 问题 | 决策 |
|---|---|---|
| Q1 | 移动 App 技术栈 | **React Native + Expo**（接受推荐） |
| Q2 | SaaS 规模与节奏 | **本机 docker-compose 自测先行**，后期迁更高算力云服务；架构按云就绪设计（§7.2 演进节奏） |
| Q3 | Windows 加速 | **历史决策，已由 Q6 覆盖主路径**：仍不接受无提示 basic 降级；原生候选保留为后续兼容研究，不阻塞 WSL 商业首版 |
| Q4 | 开放 API 计费 | **含计费**：计量事件 + 计费网关入 P4（§8.4） |
| Q5 | 仓库策略 | **2026-07-30 决策覆盖原同步方案**：本仓库是私有商业后继；公版冻结在 `19ca6b1` 历史基线，不自动回流 feature/修复；任何主动公开须经 `OSS_EXPORT` 审批 |
| Q6 | Windows 首版形态 | **Windows 外壳 + 托管 WSL2 Linux Core/OCR**：RTX 30/40 先认证；Windows 原生档和其他 GPU 后端不进入首版关键路径 |

## 12. 相关文档

- [阻碍点评审报告](pro-blockers-review.md)
- [Windows 外壳与 WSL2 运行时详细设计](windows-wsl2-product-architecture.md)
- [开源基线与商业闭源边界](commercial-boundary.md)
- [现有系统架构](architecture.md)
- [部署指南](deployment.md)
- [结构化 JSON 导出](json-export.md)
