<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# Android 工程基线与平台能力门

> 状态：**#54 工程基线已选定，真机支持范围尚未冻结（2026-08-25）**。
>
> 本文是 Android 工程版本、JS/Kotlin 边界、平台 probe 与唯一移动 transport 的专项事实源。两台真机和
> 受控 LAN 由 #63 提供；在其证据齐全前，本文中的 API 范围只能用于工程和兼容性 probe，不能对外宣称
> 已支持。连接身份、配对和上传协议继续以 [移动连接设计](mobile-connectivity.md) 为准。

## 1. 当前结论

### 1.1 Android-only 工程

| 项目 | #54 基线 | 约束 |
|---|---|---|
| App 形态 | React Native + Expo development build | 不使用 Expo Go；必须能装入自研 Kotlin module |
| Expo / React Native | Expo SDK 57 / React Native 0.86 | 使用稳定 release 与精确 lock，不使用 canary/beta |
| Node.js | 22.13 以上、23 以下 | 与 Expo SDK 57 最低要求一致，CI 使用 Node 22 |
| JDK | 17 | Android Gradle Plugin 只用 JDK 17；JDK 8 不视为可构建环境 |
| Native toolchain | Build Tools 35/36、NDK 27.1.12297006、CMake 3.22.1 | 明确安装 Expo/RN 实际解析版本，禁止构建时漂移式自动补包 |
| Probe 构建 | `minSdk=29`、`compileSdk=36`、`targetSdk=36` | API 29 是减少旧存储分支的工程候选，不代表已完成市场支持承诺 |
| Android 17 lane | `compileSdk=37`、`targetSdk=37` 的独立 probe profile；SDK package 为 `platforms;android-37.0` | 只验证新局域网权限/后台行为，不产发行包，不替代 Expo 官方兼容矩阵 |
| 目标平台 | 仅 Android | 不生成 `ios/`，不保留 iOS script；HarmonyOS 不建兼容层 |

选择 API 29 作为 probe 最低版本，是因为相册双路可以统一使用 scoped `MediaStore` 与 `IS_PENDING`，不必
先实现一套 API 28 及以下的共享存储权限分支再删除。这个取舍属于当前规模的刚好工程：它显著减少隐私和
崩溃一致性分支，但最终最低版本仍必须结合两台真机、用户设备分布和 OEM 后台限制在 #54 关闭前确认。

Expo SDK 57 官方基线仍是 compile/target 36；因此生产候选不擅自升级到 37。Android 17 对 target 37
应用强制 `ACCESS_LOCAL_NETWORK`，而 target 36 不能证明拒绝/撤销路径，所以工程提供隔离的 API 37
probe profile。只有 Expo/React Native 官方支持、API 37 profile 构建通过并在当前系统真机完成权限
授予、拒绝、撤销、mDNS 与 TCP 连接矩阵后，才允许升级主 target。

版本选择依据：

- [Expo SDK 版本与 Android 支持矩阵](https://docs.expo.dev/versions/latest/)
- [Expo 本地 development build](https://docs.expo.dev/guides/local-app-development/)
- [React Native Android 环境要求](https://reactnative.dev/docs/set-up-your-environment)
- [Android 17 局域网权限](https://developer.android.com/privacy-and-security/local-network-permission)

### 1.2 唯一移动 HTTP/TLS transport

R0/R1 的配对 bootstrap 与 operational API 统一使用 Kotlin 原生 transport：

`android.net.Network.openConnection(URL)` + 加固的 `HttpsURLConnection`。

不使用 JS `fetch`、Expo 网络 API、进程级 `bindProcessToNetwork` 或第二套 OkHttp client 发送配对、原图、
状态和处置请求。React Native 自身可继续为 development tooling 使用其网络栈，但业务模块不得调用它。
Expo 模板在 debug overlay 中默认恢复全局明文流量；本工程通过本地 config plugin 把 base cleartext 固定
为拒绝，只为设备回环的 `localhost` 与 `127.0.0.1` 开精确例外，且两者都禁止匹配子域。Expo SDK 57 会把
`expo start --localhost` 的 native/dev-client URL host 规范化为 `127.0.0.1`，所以安全门必须校验实际生成的
运行时地址，不能把 CLI 参数名当作网络目标。真机 Metro 必须使用 `adb reverse tcp:8081 tcp:8081` 与
`expo start --localhost`，不得放行局域网 IP、`0.0.0.0` 或其他明文目标。`npm start` 必须默认固定
`--localhost`；`npm run android` 不得启动 Expo 内置的 LAN bundler，并须把其用于唤起 dev-client 的
manifest URL host 固定为 `127.0.0.1`，复用另一个终端中已启动的回环 Metro。release/main manifest 不存在
network security config 明文例外。测试必须把 package scripts、锁定 Expo CLI 生成的真实 URL 与 Android
精确 allowlist 连起来；prebuild 门还须用独立 canonical XML 精确比对，确认两个地址都是唯一
`cleartextTrafficPermitted=true` 的 `domain-config` 直属项，不能把 domain 集合与 opt-in 分开计数，也不能
把注释中的伪元素当成有效策略后误报通过。

选择平台 transport 的原因：

1. `Network.openConnection` 明确保证该连接全部流量走指定 `Network`，与 `lan_only` 的“证明使用获准
   Wi-Fi”契约直接对应；不会影响进程内 Metro、更新检查或其他连接。
2. `HttpsURLConnection` 可使用 Android Keystore 私钥初始化的 `SSLContext` 完成逐设备 mTLS，也能
   包装 `SSLSocketFactory` 只启用 TLS 1.3。
3. React Native 0.86.2 当前传递暴露 OkHttp 4.9.2；业务另引 OkHttp 5 会让同一 APK 发生全局依赖解析，
   难以证明不会改变 React Native 网络 ABI。为了 #54 的平台 probe 去 shade 一套 HTTP 栈又属于过度
   工程，故不选。

transport 契约冻结如下：

| 维度 | 冻结行为 |
|---|---|
| 网络 | 每次 call 必须传入仍具 `TRANSPORT_WIFI` 的 Android `Network`；不得 process-wide bind |
| 协议 | URL 只允许 `https`；TLS socket 只启用 `TLSv1.3`；明文、降级和用户“一次忽略”均不存在 |
| 服务身份 | 校验配对时 pin 的 `server_id`、服务签名 identity document、绑定 CA SPKI 与 serverAuth 叶证书；IP/host 不是身份 |
| 主机校验 | 允许用严格的服务身份 verifier 处理 NSD 返回的 IP；禁止 `HostnameVerifier { true }` 或仅比较私网地址 |
| 客户端身份 | 私钥只在 Android Keystore；`KeyManager` 按连接档案选择唯一 alias；不得导出到 JS/文件 |
| 重定向 | 关闭自动重定向；3xx 作为稳定错误，防止离开已验证 endpoint |
| 重试 | transport 内不自动重试；#58 的 WorkManager 仅按幂等键和持久状态决定重试 |
| 取消 | call 持有单一 connection；取消时设置原子标记并 `disconnect()`，响应后再次检查取消状态 |
| 超时 | connect/read/write 使用有界配置；任何超时只返回稳定 code，不返回 URL、证书或正文 |
| 日志 | 只记录 operation、稳定错误码、字节数和耗时分桶；不记录 endpoint、alias、原始文件名或内容 |

Android `Network` 对连接绑定的官方语义见
[Network API](https://developer.android.com/reference/android/net/Network)。生产 transport 的证书与请求实现
由 #65/#58 完成；#54 只冻结选择、执行 capability probe 和阻止第二套业务 client。

## 2. JS / Kotlin 所有权边界

### 2.1 JavaScript / TypeScript 拥有

- 页面导航、用户显式意图、可访问性文案与状态渲染；
- 对 Kotlin 返回值做 zod 校验，把未知 payload 当协议错误；
- 以稳定 ID 查询状态和发命令，不持有原图字节、私钥、证书或未落盘上传 body；
- App 前台生命周期内订阅 native event，并在卸载时解除订阅。

### 2.2 Kotlin 拥有

- CameraX 生命周期与拍摄回执、`MediaStore` 写入和 no-backup 私有目录；
- Keystore key、队列加密、CaptureJournal 的事务和崩溃恢复；
- NSD/mDNS、二维码解码、Wi-Fi `Network` 选择、服务身份验证、TLS 1.3/mTLS；
- 唯一 `HttpsURLConnection` transport、持久 WorkManager 与必要的 foreground service/通知；
- 从磁盘读取上传内容、取消 I/O、错误归一化和脱敏事件。

禁止通过 bridge 传递 `ByteArray` 原图、私钥、证书私钥、数据库路径或 connection object。JS 进程被系统
回收后，拍摄队列和上传状态必须仍由 Kotlin/磁盘事实源恢复。

### 2.3 API 草案与 issue 所有权

| API | JS 输入/输出 | 原生语义 | 实现 issue |
|---|---|---|---|
| `getProbeEnvironment()` | 无 → 脱敏 API/target 信息 | 不读取设备唯一标识 | #54 |
| `runPlatformProbe(capability)` | 枚举 → `ProbeResult` | native coroutine；稳定失败码；不返回异常文本 | #54 |
| `captureUnit(sessionId, ordinal)` | 稳定 ID → 双路受理回执 | 不把图片字节返回 JS；相册和队列独立终态 | #66 |
| `enrollConnection(qrPayload)` | 已校验 schema → 档案 ID/状态 | Keystore、pinning、mTLS 凭据 | #65 |
| `discoverPairedServer(profileId)` | 档案 ID → 候选状态 | NSD 仅发现，身份复验后才更新 endpoint | #65 |
| `scheduleSessionSync(sessionId)` | 稳定 ID → worker ID/状态 | 持久 WorkManager；磁盘队列；唯一 transport | #58 |
| `cancelSessionSync(sessionId)` | 稳定 ID → 取消受理 | 取消 worker/call，不删除未确认单元 | #58 |

后续 issue 可以细化字段，但不能改变所有权：若需要把原图、私钥或上传重试搬到 JS，必须重新走设计门，
不能用临时 Expo package 绕过。

### 2.4 线程、生命周期与错误边界

- Expo module 的异步方法使用 module lifecycle 绑定的 Kotlin coroutine；Activity 销毁时取消需要 Activity
  的前台操作，但不取消已经持久提交的 worker。
- Camera、MediaStore、Keystore、NSD 和 TLS probe 不在 JS/UI 线程做阻塞 I/O。
- WorkManager 只从磁盘 journal 恢复；JS timer、React component state 和未持久 Promise 都不是重试源。
- native 对外只返回 `supported / needs_permission / manual_required / blocked / unsupported / failed` 与稳定
  code。未知 capability、权限拒绝、无 Wi-Fi、系统配额和内部异常必须可区分；原始异常只进入本地受限
  调试日志，证据文件不得收集异常 message/stack。
- 主体操作的确定截止异常返回 `failed/timeout`；环境观察窗到期可按能力语义返回 `blocked`，清理等待到期
  必须返回 `failed/cleanup_failed`。标准 `Future` 包装的截止异常仍按其根因分类，不能统一吞成
  `internal_error` 或 `operation_rejected`；线程中断不冒充 timeout，并须恢复 interrupt 标志。

## 3. Probe 契约

### 3.1 能力清单

| capability | 自动 probe 的完成谓词 | 必须人工/真机补充 |
|---|---|---|
| `camera` | 可选 camera/后摄/autofocus manifest 前提成立，CameraX provider 可在截止内初始化并发现后摄 | 授权/拒绝、打开/关闭、锁屏/切后台、连续 10 页 |
| `media_store` | 写入虚构 1×1 PNG，重新打开 URI 回读并解码校验尺寸/像素，随后删除本 probe 资产 | 相册可见、空间不足、权限/厂商相册失败表现 |
| `no_backup_storage` | no-backup 目录写入、读取、fsync、删除随机 probe bytes | App 升级/备份恢复与低存储 |
| `keystore_aes` | 不可导出 AES-GCM key 完成加解密并删除 alias | 锁屏、系统升级、清数据、硬件级别记录 |
| `keystore_device_key` | 不可导出 EC key 完成签名/验签并删除 alias | 客户端证书签发、撤销和私钥丢失 |
| `nsd` | `_docrestore._tcp.` discovery start/stop 回调或结构化失败 | 真实服务、DHCP 换址、同名伪造、客户端隔离 |
| `qr_decode` | ZXing 对内存生成的虚构二维码编码/解码一致 | 相机弱光、反光、距离、错误/过期二维码 |
| `tls13_mtls` | Android Keystore 双 alias 在 loopback 完成 TLS 1.3 双向认证 | #55 真实网关、错误 CA/身份/撤销证书 |
| `wifi_network` | 找到 Wi-Fi `Network` 且能创建绑定 socket factory | Wi-Fi↔蜂窝/VPN 切换、无互联网同 LAN、禁止代发 |
| `notifications` | 通知能力/权限返回明确状态 | 拒绝/撤销、OEM 通知开关 |
| `work_manager` | 唯一 probe work 可入队并取消 | 进程杀死、重启、Doze、OEM 自启动限制 |
| `foreground_service` | manifest/权限/通知前提有结构化判断，包括 WorkManager service 的 `dataSync` type | 前后台启动限制、长传、用户停止、系统配额 |

所有自动 probe 使用虚构内容，并清理自己创建的 alias、文件、相册项和 work。清理失败必须返回 `failed`，
不能把主体步骤成功覆盖清理失败。

异步提交型 probe 必须把“提交已确认完成”和“已取得清理责任”分开建模：side-effecting 提交 API 正常返回
后、等待其 completion future 之前即取得清理责任。后续等待超时或抛错只表示提交终态未知，仍须按本 probe
的不可猜唯一名称执行幂等清理并等待清理 operation 完成；只有该等待成功才可返回 `cleanup=complete`。
WorkManager probe 因而必须在 `enqueueUniqueWork` 返回后无条件承担 `cancelUniqueWork` 责任，不能用 enqueue
future 是否已完成来决定是否取消。

Manifest 能力门必须检查 Gradle merge 后的最终 app 与 standalone library instrumentation manifests，不能用
Expo 配置、模块源 manifest 或“APK 编译成功”替代。两种 APK 都须显式取消 `CAMERA` 隐含的后摄与 autofocus
硬件筛选，并为 WorkManager `SystemForegroundService` 声明 `dataSync`；API 37 profile 的实际被测包
`com.docrestore.platform.test` 还必须以 target 37 声明 `ACCESS_LOCAL_NETWORK`，baseline 测试包则不得携带。
最终产物门通过后，真机仍须用 `PackageManager` 复核同一静态前提，再执行授权、拒绝与撤销矩阵。

### 3.2 脱敏结果 schema

```json
{
  "schemaVersion": 1,
  "capability": "keystore_aes",
  "status": "supported",
  "code": "ok",
  "apiLevel": 36,
  "targetSdk": 36,
  "cleanup": "complete"
}
```

禁止加入序列号、Android ID、IMEI、MAC、SSID/BSSID、IP、证书、公私钥、文件绝对路径、用户账号、原图、
正文或异常 stack。设备型号只在人工矩阵中以非唯一的型号系列记录，自动结果只区分 `physical/emulator`。

## 4. #63 / #54 共享真机矩阵

### 4.1 当前资源状态（2026-08-25）

| 资源 | 当前证据 | 状态 |
|---|---|---|
| 参考 Linux 候选主机 | Ubuntu 24.04.3 LTS、x86_64；Node 22.22.0；Python 3.13.5 | 候选；服务 runtime 仍需按项目 Python 3.12 事实源启动 |
| Android toolchain | 本轮已用隔离工具链验证 Temurin 17.0.20.1、Android command-line tools 22、Gradle 9.3.1、API 36/37.0、Build Tools 35/36/37、NDK 27.1.12297006 与 CMake 3.22.1；下载摘要均先校验 | 纯编译 blocker 已解除；系统默认 JDK 8 不得参与构建，隔离临时工具链也不能替代 #63 的可复现参考主机 |
| 设备 A | 未登记 | blocker |
| 设备 B | 未登记 | blocker |
| 受控 LAN | 未登记可重复的 DHCP/隔离/切网/响应丢失注入 | blocker |

### 4.1.1 本轮工程证据

| profile / 门禁 | 2026-08-25 结果 | 尚不能证明 |
|---|---|---|
| TypeScript contract | typecheck、ESLint、Expo config 与 9 个 Vitest 用例通过 | 原生 API 在 OEM 真机上的行为 |
| baseline API 36 | 安全 prebuild、4 个 Kotlin unit test、instrumented APK 编译、Android Lint、`assembleDebug` 均通过；APK manifest 复核为 `minSdk=29 / targetSdk=36`，无 `ACCESS_LOCAL_NETWORK` | 两台真机安装、权限交互、后台/切网和 probe 运行 |
| API 37 probe | 同一组 prebuild、unit、instrumented compile、Lint 与 `assembleDebug` 均通过；profile 单独声明 `ACCESS_LOCAL_NETWORK` | Expo 当前 Android Gradle Plugin 对 API 37 的生产支持，以及权限授予/拒绝/撤销实测 |
| CI | 独立 Android job 固定安装两套 SDK，分别重建 API 36 与 API 37 profile | GitHub runner 不能替代 Camera、Keystore、MediaStore、NSD 和 OEM 后台行为 |

API 37 构建会明确报告 Expo 当前 Android Gradle Plugin 8.12.0 只测试到 compile SDK 36；该告警刻意
保留，不以 `android.suppressUnsupportedCompileSdk` 隐藏。构建中的其余 Kotlin/Gradle 弃用提示来自 Expo
development build 依赖，不来自 `docrestore-platform` 自有源码。当前只完成
`assembleDebugAndroidTest`，没有设备可执行 `connectedDebugAndroidTest`，因此 §3.1 的任何 capability 都
尚无真机成功证据。

### 4.2 设备登记模板

只登记非唯一信息；`device_alias` 使用 `A/B`，不能写 adb serial、MAC、账号或可识别昵称。

| 字段 | 设备 A | 设备 B |
|---|---|---|
| 厂商 / 型号系列 | 待填 | 待填 |
| Android / API level | 待填 | 待填 |
| 安全补丁月份 | 待填 | 待填 |
| 可用空间分桶 | 待填 | 待填 |
| Camera/Wi-Fi 特征 | 待填 | 待填 |
| OEM 后台/自启动策略 | 待填 | 待填 |
| baseline/API37 probe build SHA | 待填 | 待填 |

### 4.3 每次证据记录模板

| 字段 | 允许值 |
|---|---|
| `run_id` | 日期 + 设备别名 + build SHA 短前缀，不含设备 ID |
| `network_case` | `same_lan_no_internet / dhcp_change / client_isolation / other_wifi / cellular / vpn / offline` |
| `capability` | §3.1 枚举 |
| `status/code` | 脱敏 schema 的稳定值 |
| `expected/observed` | 状态机与计数；禁止正文、原文件名和原图 |
| `traffic_evidence` | 目标类别、协议、方向和字节数分桶；禁止完整 IP/MAC/证书 |
| `cleanup` | `complete / failed`；失败必须保留 blocker |

## 5. 完成门与升级策略

#54 只有同时满足以下条件才可关闭：

1. `mobile/` 的 lock、TypeScript/Vitest/ESLint、Android prebuild、Kotlin unit/instrumented test、
   Android Lint 与 `assembleDebug` 可重复通过，且不需要发布签名密钥或 Expo 账号；
2. 设备 A/B 的每个 §3.1 capability 均有成功或结构化失败证据；
3. baseline target 36 与 API 37 profile 均实测新局域网权限和后台限制，最终最低版本已明确；
4. 唯一 transport 的 TLS 1.3、客户端证书、错误身份、指定 Wi-Fi、取消和响应丢失路径有证据；
5. 任何不支持项已回写本文、#54 与后续 issue，未加入 JS timer、宽松 TLS 或静默网络降级。

升级 Expo/React Native、target SDK、CameraX、WorkManager 或二维码库时，必须更新 lock，重跑两台真机的
相应 probe，并明确是否改变权限、后台配额、TLS provider 或原生 API。仅通过 TypeScript/CI 不能替代
真机重新认证。
