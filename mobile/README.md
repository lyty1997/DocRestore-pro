<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# DocRestore Android

这是 DocRestore 的 Android-only React Native + Expo development build。当前目录只承载 #54 的工程基线、
原生平台 probe 和测试入口；产品相机、配对、持久队列与上传分别由后续 issue 实现。

## 前置环境

- Node.js 22.13 以上、23 以下；
- JDK 17；
- Android SDK Platform 36、Build Tools 35/36、NDK 27.1.12297006 与 CMake 3.22.1；
- 运行 Android 17 兼容 probe 时另装 Platform/Build Tools 37；
- 真机执行需要 `adb`，但仓库和证据不得记录 device serial。

Expo Go 不包含本项目 Kotlin module，不能用于运行或验收。

development build 的 Metro 明文流量只允许走设备回环地址。Expo SDK 57 会把 `--localhost` 生成的
native/dev-client URL 规范化为 `127.0.0.1`；debug/debugOptimized 因而只精确放行 `localhost` 与
`127.0.0.1`，其他明文目标仍由 base policy 拒绝。`npm start` 已默认固定到 `localhost`。真机调试先建立
端口反向映射并启动开发服务器：

```bash
adb reverse tcp:8081 tcp:8081
npm start
```

另一个终端运行 `npm run android`；该命令只构建、安装并用回环 URL 唤起 dev-client，不会再启动一个暴露
到 LAN 的内置 Metro。不要直接改用裸 `expo run:android`。

不得为方便调试恢复 Expo 模板默认的全局明文网络权限；业务内容无论构建类型都只允许进入 Kotlin 的
TLS 1.3 transport。

## 命令

```bash
npm ci
npm run quality
npm run prebuild:android
npm run test:kotlin
npm run build:debug
```

Android 17 的新局域网权限使用隔离 profile：

```bash
npm run prebuild:android:api37
npm run test:kotlin:prepared
npm run build:debug:prepared
```

`prebuild:*` 会重建 ignored 的 `android/` 目录。原生测试构建会核验最终 app/test manifests：baseline 的
测试包不得声明局域网权限，API 37 的 `com.docrestore.platform.test` 必须 target 37 并声明
`ACCESS_LOCAL_NETWORK`。`test:instrumented:prepared` 只在已连接、已登记的真机上运行；CI 只编译
instrumentation APK，不把 emulator 结果冒充真机证据。所有设计与脱敏矩阵见
[Android 工程基线](../docs/zh/android-platform-baseline.md)。

## 边界

- 不生成或维护 `ios/`，没有 iOS/HarmonyOS script；
- 不使用 EAS/Expo 云构建，不需要 Expo 账号或发布签名密钥；
- 配对与业务请求只能由 Kotlin 的唯一 LAN transport 发送，JS `fetch` 不得进入内容链；
- probe 只使用虚构内容，并清理自身创建的文件、相册项、Keystore alias 和 WorkManager work。
