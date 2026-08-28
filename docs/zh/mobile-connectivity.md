<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 移动连接与用户自托管远程接入设计

> 状态：**局域网 R0/R1、Android 首发范围与远程责任边界已确认（2026-08-25），尚未实现**。
>
> 本文是移动端发现、配对、传输、服务身份和未来远程接入方式的专项事实源。产品旅程、暂存与知识库
> 准入以 [个人移动图书馆产品设计](personal-library-product.md) 为准；当前源码部署仍以
> [部署指南](deployment.md) 为准。本文中的目标接口和安装工具不得表述为已经交付。

## 1. 已确认决策

1. R0/R1 只交付手机与处理服务位于同一局域网时的自动发现、一次性配对、加密传输和失败恢复。
2. DocRestore 不建设、运营或代管公网协调面、中继、临时对象存储，也不承担用户远程流量费用。
3. 首版不做 CGNAT/NAT 穿透、STUN/TURN、路由器自动端口映射或公网服务发现。异网时手机保留
   加密队列，不能改投公网或第三方服务。
4. 未来远程能力采用 **Bring Your Own Infrastructure（BYOI）**：用户可自行准备 overlay VPN、公网
   IP/域名，或在自己的 VPS 部署中继。DocRestore 只提供兼容的安全接入网关、连接器、签名安装制品和
   自检工具。
5. 即使中继由用户自行管理，也必须按不可信基础设施设计：中继不得取得内容解密密钥，首版自托管中继
   不提供服务端离线时的密文暂存。
6. 网络位置与处理位置是两条独立策略：`lan_only` 只约束手机把数据送到哪里；`local_only` 约束收到
   数据后的 OCR、LLM、embedding 和临时存储能否访问外部服务。局域网连接不能替代服务端出云闸口。
7. R0/R1 只实现 Android。HarmonyOS 等到真实需求成立后另立兼容性 spike，不能默认复用 Android 原生
   能力；iOS 不进入当前实现、构建、签名、CI 与真机验收。

这组取舍牺牲首版异地可达性，换取更小的攻击面、可验证的隐私承诺和无需官方承担的数据托管/流量责任。
它属于当前阶段的刚好工程：连接抽象保留未来扩展，但不提前实现公网系统。

## 2. 目标、非目标与术语

### 2.1 R0/R1 目标

- 无互联网时也能在同一局域网发现、配对并完成十页以上连续拍摄上传。
- DHCP 换址后重新找到同一个服务身份，而不是把 IP 地址当成身份。
- 每台手机拥有独立、可撤销的凭据；二维码秘密短期、单次使用，不成为长期 bearer token。
- 快门不等待相册或网络 I/O；原图、顺序、双路状态和 finalize 意图均可跨 App/服务重启恢复。
- R0 参考服务端固定为 native Linux，先消除 Windows/WSL2、容器网络和多种 mDNS 行为对真机证据的歧义；
  其他宿主形态后续另做兼容验收。
- 非环回 operational API 只接受 TLS 1.3 + mTLS；首次配对仅有受限、服务身份已 pin 的 TLS bootstrap
  例外。错误身份、错误网络或策略冲突均 fail-closed。
- `local_only` 会话在进入 Pipeline 前完成服务端策略验证，不能先处理到一半再发现云 provider。

### 2.2 非目标

- 不自动扫描整个网段，不把同名 mDNS 广播或私网 IP 当成可信服务。
- 不把当前全局 device token 延伸为移动端长期凭据。
- 不因 Wi-Fi 客户端隔离、局域网不可达或本地模型缺失而自动启用云端路径。
- 不在 R0/R1 集成第三方 VPN SDK、系统 VPN Extension 或自定义 QUIC 打洞。
- 不创建 iOS 空壳工程或双平台抽象层，也不为尚未立项的 HarmonyOS 提前引入条件分支和兼容依赖。
- 不把未来自托管工具称为“零前置的一键内网穿透”；公网 IP、域名、VPS、VPN 账户和相应费用仍由用户
  准备并负责。

### 2.3 规范术语

| 术语 | 含义 |
|---|---|
| `server_id` | 由服务长期身份公钥派生的稳定标识；不是主机名、IP、端口或 TLS 叶证书哈希 |
| `endpoint` | 到某个 `server_id` 的候选网络地址；可随 DHCP、VPN 或用户配置变化 |
| `connection_profile` | 手机保存的服务身份、逐设备凭据引用、允许路由和候选 endpoint 集合 |
| `route_policy` | 允许使用的网络路径；R0/R1 固定为 `lan_only` |
| `processing_policy` | 服务端内容处理边界；保密会话固定为 `local_only` |
| `access_gateway` | 唯一允许移动端访问的窄 API 面；核心 FastAPI、OCR worker 和文件系统接口不直接暴露 |
| `self_hosted_relay` | 用户在自己控制的公网主机部署的字节转发面；不属于 DocRestore 官方基础设施 |

## 3. 总体结构与所有权边界

下面使用组件图表达静态职责、所有权和允许的数据路径。虚线部分只是未来兼容方向，不进入 R0/R1。

```plantuml
@startuml
left to right direction
skinparam componentStyle rectangle

package "用户手机" {
  [移动 App\n相机 + 加密队列] as App
  [系统相册] as Album
}

package "用户控制的处理设备" {
  [局域网发现\nmDNS] as Discovery
  [移动接入网关\n身份 pinning + mTLS] as Gateway
  [DocRestore Core\nOCR + 连续归并 + 本地策略] as Core
  [本地 Staging / Library] as Storage
  [未来可选 Connector\n只建立出站连接] as Connector
}

package "未来：用户自管远程基础设施" {
  [用户自选 overlay VPN] as VPN
  [用户公网接入点\n域名 + 443] as PublicGateway
  [用户自建盲中继\n不持有内容密钥] as Relay
}

cloud "DocRestore 官方公网数据面\n不存在" as NoCloud

App --> Album : 路径 A：保存照片
App --> Discovery : R0/R1 局域网发现候选
Discovery --> Gateway : 返回地址，不授予信任
App --> Gateway : 路径 B：TLS 1.3 + mTLS\n幂等上传
Gateway --> Core : loopback / 受限内部接口
Core --> Storage : 暂存；确认后才入库

App ..> VPN : 后续用户显式配置
VPN ..> Gateway : 复用同一服务身份
App ..> PublicGateway : 后续公网直连
PublicGateway ..> Gateway : 同机或用户控制反代
App ..> Relay : 后续端到端密文
Relay ..> Connector : 转发密文字节
Connector ..> Gateway : loopback

App -[hidden]-> NoCloud
NoCloud -[hidden]-> Relay
@enduml
```

DocRestore 官方不出现在照片、OCR 文本、知识库、问答或中继流量的数据路径中。发行站点、许可证和更新
检查若未来存在，也必须与用户内容面物理和逻辑隔离；不能因为能下载更新就获得内容上传能力。

## 4. R0/R1 局域网连接契约

### 4.1 服务身份与一次性配对

服务端首次初始化时生成持久服务身份密钥、本地 TLS 根和服务证书。服务身份与证书签发体系职责分离，
但必须有可验证绑定：

- `server_id = SHA-256(SPKI(service_identity_public_key))`；TLS 叶证书可以轮换，`server_id` 不随之变化。
- 本地 CA 只负责签发网关叶证书和逐设备客户端证书；服务身份密钥对包含 `server_id`、协议 epoch 与
  `ca_spki_hash` 的 identity document 签名。App 以二维码中的身份指纹校验该文档，再验证当前 TLS 链
  属于已绑定 CA，不能把“证书链有效”误当成“仍是原服务”。R0 不实现无感 CA 轮换；CA 丢失或更换按
  服务身份恢复流程处理，无法证明原绑定时要求所有设备重新配对。
- 身份私钥只保存在用户处理设备的受限配置目录；重装或身份密钥丢失视为新服务，所有手机必须重新配对。
- 桌面本机受认证界面创建至少 128 bit 随机、五分钟过期、单次使用的 pairing session。
- 二维码只包含协议版本、`server_id`、身份公钥指纹、初始局域网 endpoint、`pairing_id`、一次性 secret
  和过期时间；不包含全局 device token、服务端私钥或可长期复用的 bearer credential。
- App 在系统安全存储中生成不可导出的设备密钥。桌面显示设备名与短校验码，经用户确认后签发逐设备
  客户端证书；配对 session 随即销毁。
- 服务端可按设备查看最近使用时间、权限和证书状态，并可单独撤销。有效设备可在原 mTLS 通道内续期；
  已过期、被撤销或私钥丢失时必须重新配对。

pairing session 的最小状态机固定为
`created → claimed → awaiting_confirmation → issued → consumed`，并允许从未消费终态进入
`expired/cancelled`。每次状态推进必须持久、单调且具备请求指纹；同一 secret 不能领取两台设备，签发
结果只能被原设备公钥消费。R0 只收敛首次配对、单设备撤销与重新配对；自动续期和身份备份不进入关键
路径。

现有 Web/API 的全局 bearer token 只属于当前实现兼容面，不能直接进入上述二维码或替代逐设备证书。

### 4.2 发现、候选地址与连接选择

R0 广播 `_docrestore._tcp.local`，TXT 记录只允许包含协议版本、`server_id` 和移动网关端口：

1. App 只在用户授予局域网权限且当前 Wi-Fi 可用时查询 mDNS，不进行网段扫描。
2. mDNS、二维码和最近成功地址都只能生成 endpoint 候选，不能改变既有信任。
3. 候选必须满足 R0 的本地地址/接口策略，并在 TLS 握手中匹配 pinned 服务身份；任何一项失败即拒绝。
4. 同一 `server_id` 因 DHCP 获得新地址时可以更新最近 endpoint；同名服务、相同端口或相似设备名不能
   触发自动换服。
5. 一个 `CaptureSession` 从创建到处置始终绑定一个 `server_id`。切换服务必须新建会话，或走未来单独
   设计的显式迁移，不能在后台自动选择另一台可达机器。

移动原生层还必须验证“只经当前获准 Wi-Fi 发送、禁止蜂窝代发”的平台可行性。若系统 API 无法证明
请求使用了允许接口，该次传输保持待同步；不能用“目标是私网地址”代替实际路由验证。

### 4.3 移动接入网关

移动接入网关是本地网络唯一暴露面，并按信任阶段分成四类表面：

1. mDNS 只广播候选 endpoint，不承载业务请求，也不授予信任；
2. 配对 bootstrap 路由只接受 TLS 1.3、服务身份 pinning、未过期的一次性 secret 与严格限流；首次
   配对尚无客户端证书，因此该路由不要求 mTLS，且只能推进上节 pairing 状态机；
3. CaptureSession、上传、finalize、暂存读取和处置属于 operational 路由，非环回必须同时通过服务身份
   pinning 与逐设备 mTLS；
4. pairing 创建/确认、设备列表、撤销和策略修改只在 loopback 或受控本机管理面开放，移动 bootstrap
   无权调用。

除上述受限 bootstrap 例外外，非环回业务 API 只监听 HTTPS 并要求 TLS 1.3 + mTLS：

- 核心 FastAPI、OCR worker、LLM endpoint、文件浏览、管理接口继续监听 loopback 或受控内部接口。
- 网关按设备、会话和单元授权，只暴露配对、CaptureSession、上传、finalize、暂存预览、显式入库、
  导出和撤销所需的最小 API。
- 管理操作不能仅凭“来自局域网”授权；删除、设备管理和策略修改需要独立权限与本机确认。
- 请求 URL、访问日志和错误信息不得包含 pairing secret、客户端证书、原始文件名、正文或问题内容。
- Wi-Fi 客户端隔离、系统防火墙或端口冲突只返回可诊断错误，不自动配置路由器端口、反向隧道或公网代理。

### 4.4 加密队列与可靠上传

每次快门先建立本地 `CaptureUnit`，再并行推进系统相册和处理队列：

- App 私有队列中的原图采用独立内容密钥加密，密钥封装材料存入系统安全存储；队列数据库至少保护
  `server_id`、会话、顺序、文件位置、内容哈希和两路状态。
- 系统后台上传必须从持久文件发起，不能依赖只存在于 JavaScript 内存中的图片字节或定时器。
- 单元提交携带稳定 `unit_id`、ordinal、内容 SHA-256、大小、协议版本和 `Idempotency-Key`；断线重试
  不创建重复页面。
- R0 服务端必须先落地最小持久 `CaptureSession/CaptureUnit` Repository，再开放单元接收。会话归属、
  请求指纹、blob 引用和接受状态在同一提交边界内恢复；进程内 upload session 不能作为可靠性事实源。
- `unit.accepted` 只在服务端完成落盘、哈希验证和会话归属提交后返回。HTTP 请求成功、网关已收字节或
  WS 在线都不能代替该回执。
- 用户结束拍摄时先持久化 finalize 意图。仍有单元未取得 `unit.accepted` 时会话保持 `sync_pending`；
  收齐后才允许进入 `finalizing`。
- 只有服务端确认接收且相册路径已有独立终态后，App 才清理对应队列密文。相册失败不能因上传成功而
  消失，上传失败也不能回滚已经写入的相册资产。

### 4.5 两个独立的本地策略

移动会话必须同时携带并由服务端强制以下策略：

| 策略 | R0/R1 值 | 约束 |
|---|---|---|
| `route_policy` | `lan_only` | App 只尝试当前局域网内、身份匹配的 endpoint；异网保持队列 |
| `processing_policy` | `local_only` | OCR、LLM、embedding、暂存和索引均不得访问外部内容处理服务 |

`local_only` 不是“优先本地”：

- 服务端在接受会话和 finalize 前解析最终配置，任何 cloud provider、外部 `api_base`、远程 OCR endpoint
  或外部 embedding endpoint 均拒绝创建/处理。
- 所有出云调用继续受统一 egress chokepoint 约束；不能只靠 UI 隐藏云选项。
- 任务仍选择本地 LLM 精修而模型缺失、加载失败或资源不足时，在 OCR 长链前返回稳定错误并保留原图/
  暂存证据，不自动回退云端或低保真路径。用户可以在处理前另行显式选择 `no_refine`，只生成带“未经过
  LLM 精修”标记的本地 OCR/程序化草稿；这是新任务配置，不是运行时 fallback，云端选项对严格本地
  profile 始终不可用。
- PII 脱敏只能降低显式云任务的风险，不能把外部推理重新定义为 `local_only`。
- `lab_report` 锁定 `lan_only + local_only`，普通客户端和请求字段均无权解除；管理员改变组织策略需另建
  会话并留下审计记录。

### 4.6 Android 平台实现边界

- UI 与共享类型沿用 React Native + Expo development build；Expo Go 不作为生产或验收环境。需要可靠
  系统语义的能力通过最小 Kotlin 原生模块暴露，不能依赖 JavaScript 内存、定时器或仅前台回调。
- 相册路径使用 Android `MediaStore`；App 队列原图位于禁止系统自动备份的私有目录，内容密钥由
  Android Keystore 保护。相册资产和队列密文分别记录终态，任何一侧成功都不能覆盖另一侧失败。
- 局域网发现使用 Android NSD/mDNS；网络选择基于 `ConnectivityManager`、`NetworkCapabilities` 和
  明确的 Wi-Fi `Network`。上传 socket/HTTP client 必须绑定或证明使用该网络，不能只检查目标私网 IP。
- R0/R1 的唯一业务 transport 使用指定 `Network.openConnection(URL)` 创建的加固
  `HttpsURLConnection`；JS `fetch`、process-wide `bindProcessToNetwork` 和第二套 OkHttp 上传 client
  均不得发送配对、原图、状态或处置请求。连接关闭自动重定向并只启用 TLS 1.3，重试由持久
  WorkManager 按幂等状态决定；详细版本、取消和 JS/Kotlin 边界见
  [Android 工程基线](android-platform-baseline.md)。
- NSD 可能给出易变 host/IP，因此 TLS 校验不能把 IP 当成身份，也不能用 `HostnameVerifier { true }`
  绕过不匹配。严格 verifier 必须同时验证已 pin 的 `server_id`、服务签名 identity document、绑定 CA
  SPKI 与 serverAuth 叶证书；任一不一致均 fail-closed。
- 可延迟重试使用持久 WorkManager 作业；需要持续上传时必须按目标 Android 版本验证 foreground service
  类型、通知与后台限制。所有 worker 都从磁盘队列恢复，不持有相机页面内存字节。
- 设备私钥在 Android Keystore 内生成且不可导出；二维码、证书 pinning、mTLS 与客户端证书轮换需要在
  至少两台受支持 Android 真机上覆盖成功和失败路径。
- HarmonyOS 后续若立项，必须重新验证上述六类平台能力并决定复用 React Native 还是单独实现；Android
  APK、Gradle 模块或测试通过不构成 HarmonyOS 支持证据。当前不生成或维护任何 iOS artifact。

## 5. 连接档案与状态

实现前冻结的最小概念结构如下，字段名仍可在 API 专项设计中调整：

| 字段 | 约束 |
|---|---|
| `profile_id` | App 内稳定标识，不作为服务身份 |
| `server_id` | 必填且不可被 endpoint 更新覆盖 |
| `identity_fingerprint` | 首次扫码固定，握手时验证 |
| `device_credential_ref` | 指向系统安全存储，不保存明文私钥 |
| `route_policy` | R0/R1 只能是 `lan_only` |
| `endpoints` | mDNS/二维码/最近成功地址产生的带来源和时间戳候选 |
| `last_verified_at` | 最近一次完整身份验证时间，不等同于最近网络可达时间 |
| `revocation_state` | `active / renewal_required / revoked` |

用户可见连接状态固定区分：

| 状态 | 含义 | 禁止行为 |
|---|---|---|
| `local_ready` | 同一局域网内已验证同一个 `server_id` | 不暗示处理已经完成 |
| `waiting_for_local_network` | 配对服务不在当前允许网络 | 不尝试公网、蜂窝或其他服务 |
| `identity_mismatch` | 地址可达但身份与 pin 不符 | 不提供“一次忽略继续” |
| `authorization_required` | 设备证书过期、撤销或权限不足 | 不回退共享 token |
| `syncing` | 有单元正在幂等上传 | 不用进度条冒充服务端已落盘 |
| `server_accepted` | 服务端已验证并持久提交单元 | 才允许推进 finalize/清理对应队列 |
| `processing_blocked` | `local_only` 能力或资源不满足 | 不自动切云端 |

## 6. 未来用户自管远程接入

远程能力只能在 R0/R1 局域网闭环通过真机验收后单独立项。三种方式共享同一个 `server_id`、逐设备凭据、
CaptureSession 和上传协议；差别只在 endpoint 如何到达。

| 方式 | 适用条件 | 用户责任 | DocRestore 后续交付 |
|---|---|---|---|
| 用户自选 overlay VPN | 用户愿意安装并管理 Tailscale、NetBird、ZeroTier 或组织 VPN | 账户、网络、ACL、费用与可用性 | 支持显式 VPN endpoint；不集成或代管 VPN 控制面 |
| 用户公网直连 | 处理设备拥有公网 IP/可控端口，或组织已有 HTTPS ingress | 公网 IP、域名、DNS、443、防火墙与证书条件 | `access_gateway` 安装/自检；核心 API 继续不公网暴露 |
| 用户自建反向中继 | 处理设备和手机均可能位于 CGNAT，用户有自己的公网 VPS | VPS、域名、公网 443 入口、流量、日志、更新与故障恢复 | `relay + connector` 签名制品、配置生成和诊断工具 |

### 6.1 Overlay VPN

这是最早可兼容、实现成本最低的异地路径。用户先用自己的网络工具让手机和服务端互通，再在 App 中
显式导入 endpoint。DocRestore 仍验证原 `server_id` 和逐设备证书；VPN 地址、账户登录或“同一 tailnet”
不能替代应用层身份。该路径属于高级设置，第三方客户端、许可、平台 VPN 权限和支持责任不由 DocRestore
隐藏或代管。

### 6.2 公网直连接入网关

只有移动接入网关可以监听公网 `443`。部署工具负责生成最小配置并验证核心服务仍只在 loopback；用户
负责域名、DNS、公网端口和主机安全。首次移动配对仍应在本机界面或原局域网完成，之后由已配对设备显式
启用公网 endpoint；不得在公网开放匿名配对或通过搜索 `server_id` 找设备。

### 6.3 用户自建反向中继

处理设备上的 Connector 主动连接用户 VPS，所以本地无需入站公网端口；手机连接用户 VPS 后，由 Relay
把流量送入该出站通道。该设计必须满足：

- Relay 不持有内容密钥，也不能伪造本地服务身份；端到端 mTLS 或等价的应用层端到端加密必须跨过 Relay。
- Relay 只看到连接 IP、时间、大小、频率和必要路由标识；这些元数据仍属于用户需要评估的泄露面。
- 第一版只做在线转发，不落盘、不提供服务端离线 store-and-forward；服务端离线时继续由手机加密队列
  保管并重试。
- Connector 只访问本机移动网关的受限内部接口，不能让 Relay 获得任意 FastAPI、文件系统、管理 API
  或 OCR worker 访问能力。
- Relay/Connector 配置、协议和加密套件必须另做威胁模型、第三方依赖审计和安全测试后冻结；当前不得
  为它在 R0/R1 留一个无鉴权反向代理入口。

## 7. 自托管“一键部署”交付契约

“一键”定义为：**用户满足公开前置条件后，由签名工具完成确定性安装、配置和自检**，不是替用户获得
公网资源、操作第三方账户或承担长期运维。

Access Gateway、Relay、Connector 和安装器都属于新的商业发行物。当前只能进行内部设计与 spike；在
[商业边界](commercial-boundary.md) 的 `C0` 发行门通过、依赖/SBOM/安装包复核完成前，不得把候选脚本、
容器或二进制对外交付为可用产品。

### 7.1 前置条件必须先显示

| 模式 | 硬前置 |
|---|---|
| Overlay VPN | 用户已经在手机和服务端安装、登录并配置可互访网络 |
| 公网直连 | 公网 IP 或组织 ingress、域名解析、可用 443 和受支持系统 |
| 自建中继 | 一台用户控制的公网 VPS、域名、可用 443，以及本地处理设备可主动出站访问 |

任一前置不满足时，安装器应指出具体缺口并停止；不得静默改用 DocRestore 官方服务器、公共临时隧道或
不受支持的 HTTP。

### 7.2 后续工具表面

命令名是候选，不在本轮冻结为 CLI 兼容承诺：

| 候选动作 | 责任 |
|---|---|
| `docrestore remote install` | 安装 Access Gateway、Relay 或 Connector 的选定角色，注册系统服务 |
| `docrestore remote doctor` | 检查 DNS、端口、证书、版本、出站连接、核心 loopback 边界和磁盘/流量限制 |
| `docrestore remote link` | 在本机授权界面把远程 endpoint 绑定到既有 `server_id`，生成短期导入二维码 |
| `docrestore remote status` | 展示角色、连接、证书到期、资源限制和最近错误；不显示内容或密钥 |
| `docrestore remote update` | 只接受签名制品，展示迁移和回滚条件 |
| `docrestore remote uninstall` | 停止服务并列出配置/日志/密钥/内容是否保留，由用户明确选择 |

工具至少自动完成：最小权限账户、受限目录、密钥生成、系统服务、日志脱敏、连接/并发/单文件大小限制、
健康检查、配置备份提示和诊断包脱敏。Docker Compose 可作为透明的高级部署形式，但不能成为普通用户
必须理解的产品界面；不使用不可审计的 `curl | sh` 作为唯一安装渠道。

### 7.3 责任边界

| 主体 | 负责 | 不负责 |
|---|---|---|
| DocRestore | 协议安全默认、签名制品、最小权限配置、升级兼容、自检与明确错误 | 运营用户 VPS、承担带宽账单、备份用户数据、保证第三方网络可用 |
| 用户/机构 | 公网资源、域名、账户、主机补丁、防火墙、日志/流量、备份和组织合规 | 修改 DocRestore 协议来绕过身份与加密门禁 |
| VPN/VPS 提供方 | 按其合同提供网络或主机 | 获得 DocRestore 内容明文或自动成为可信处理方 |

自托管不会消除软件供应方对安全默认和漏洞修复的责任，也不会让 DocRestore 获得用户基础设施的运维
控制权。产品文案必须分别说明“软件提供方责任”和“部署运营责任”。

## 8. 威胁模型与隐私口径

| 威胁 | 设计响应 | 残余风险 |
|---|---|---|
| 局域网嗅探/篡改 | TLS 1.3 + mTLS | 端点被攻陷后 TLS 无法保护已解密内容 |
| 伪造 mDNS/地址复用 | mDNS 只给候选；校验 pinned `server_id` | 服务身份私钥被盗需撤销并重新配对 |
| 二维码泄露/重放 | 高熵、五分钟、单次使用 + 桌面确认 | 用户同时确认错误设备仍可能授权攻击者 |
| 手机遗失 | 系统安全存储、队列加密、逐设备撤销 | 已进入系统相册的副本服从手机相册/云备份策略 |
| 用户 VPS 被入侵 | 端到端身份与加密；Relay 无内容密钥 | IP、时间、流量大小等元数据可见，可被丢包或延迟 |
| 服务端配置了云 provider | `local_only` 服务端闸口在处理前拒绝 | 非保密、用户显式云任务仍按其配置出云 |
| 服务端或磁盘被盗 | 最小权限、建议系统盘加密、备份加密 | 端点静态数据保护取决于用户设备和密钥管理 |

不能宣传的表述包括：“只要端到端加密就等于数据没有外流”“自托管天然安全”“局域网天然可信”以及
“一键部署无需公网、域名或运维”。

### 8.1 系统相册的独立风险

Android 系统相册可能受 Google Photos、厂商相册或组织 MDM 策略自动同步。DocRestore 无法可靠判断
这些同步是否真正关闭，所以“每次快门必存系统相册”与 `lab_report` 的严格不出云承诺存在产品冲突。

R0 可以验证通用/课堂场景的双路链路，但在 `lab_report` 实现前必须由用户另行确认以下取舍之一：

1. 保持系统相册必存，但产品只能提示用户/机构负责关闭相册云同步，不能宣称结构化保证零外流；或
2. `lab_report` 改存 App 私有加密资料夹，系统相册成为显式可选路径，从结构上兑现 `local_only`。

该取舍未确认前，不得把实验报告 profile 标记为可安全交付；也不能通过读取或猜测用户云相册设置来制造
“已安全”的假证明。

## 9. 分阶段实施与验收门

| 时点 | 交付 | 关键验收 | 明确不做 |
|---|---|---|---|
| 产品 R0 | Android 真机相册 + 加密队列；mDNS；一次性扫码；服务身份 pinning；逐设备 mTLS；最小持久 CaptureSession/CaptureUnit 收件内核 | 无互联网同 LAN 连拍 10+ 页；重启/响应丢失后仍只产生唯一 `unit.accepted`；DHCP 换址、错误身份、撤销证书和客户端隔离负路径 | finalize、Staging、Pipeline 出文、iOS、HarmonyOS、远程、自托管工具、P2P、云回退 |
| 产品 R1 | finalize 状态协调；Pipeline 适配；本地 Staging；事件补拉；Android 会话/预览与显式录入/导出/丢弃 | 相册/队列独立回执；异网保持；回网完整出文；`local_only` 处理零内容出云；录入前零 Source/索引 | iOS、HarmonyOS、资料库问答、异地访问 |
| R1 后兼容验证 | 用户自有 overlay VPN + 手动 endpoint | 身份不随 VPN 地址改变；断网不丢单；无第三方 SDK 嵌入 | 官方 VPN/控制面 |
| 远程专项立项 | 公网 Access Gateway 或 Relay/Connector 二选一 spike | 独立威胁模型、安全审计、双 CGNAT 实测、移动后台传输、卸载与回滚 | 官方中继、密文暂存 |
| 自托管交付 | 签名安装制品、doctor、资源上限、诊断和文档 | 全新 VPS/处理机可重复部署；核心 API 不暴露；Relay 无法解密；流量由用户账户承担 | “零前置”承诺 |

远程专项不与 R0/R1 并行建设。只有局域网闭环达到可靠性和隐私门，且用户确实需要异地访问时，才选择
优先支持公网直连还是反向中继。

## 10. 决策记录与待确认项

### 10.1 已确认

| # | 决策 |
|---|---|
| C1 | R0/R1 只做同一局域网，不做 NAT/CGNAT 穿透或公网中继 |
| C2 | DocRestore 不运营中继、不经手用户远程内容和流量 |
| C3 | 未来远程属于用户自管基础设施；支持 overlay VPN、公网网关和用户自建中继三类路径 |
| C4 | 提供的是满足前置条件后的签名安装/自检工具，不承诺无公网资源的零配置穿透 |
| C5 | 服务身份独立于 endpoint；所有路径复用 `server_id`、逐设备凭据和 CaptureSession |
| C6 | 自建中继也按不可信处理，不能取得内容密钥；第一版不暂存用户密文 |
| C7 | 网络 `lan_only` 与处理 `local_only` 分开强制，禁止本地连接后静默云回退 |
| C8 | R0/R1 只实现 Android；HarmonyOS 需求成立后另立 spike；iOS 不进入当前路线与验收 |

### 10.2 实现前仍需确认

| # | 取舍 | 当前推荐 |
|---|---|---|
| P1 | `lab_report` 的相册路径 | 使用 App 私有加密资料夹；系统相册改为显式可选，避免相册云同步破坏严格本地承诺 |
| P2 | R1 后首个远程兼容面 | 先支持用户自有 overlay VPN 的手动 endpoint，不嵌入第三方 VPN SDK |
| P3 | 自托管首个角色 | 先做公网 Access Gateway；只有双 CGNAT 用户需求得到验证后再做 Relay/Connector |
| P4 | 服务身份备份 | 加密导出恢复包；恢复原身份需显式验证，缺失则重新配对全部设备 |

## 11. 相关文档

- [个人移动图书馆产品设计](personal-library-product.md)
- [Pro 基础设施与多端架构](pro-architecture.md)
- [当前系统架构](architecture.md)
- [部署指南](deployment.md)
- [后端 API](backend/api.md)
- [LLM 层](backend/llm.md)
- [出云闸口](backend/pii-cloud-egress-gate.md)
- [隐私层](backend/privacy.md)
- [商业边界](commercial-boundary.md)
