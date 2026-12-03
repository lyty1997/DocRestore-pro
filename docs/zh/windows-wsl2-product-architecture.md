<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0
-->

# DocRestore Pro Windows 外壳与 WSL2 运行时架构

> 状态：**主路线已确认（2026-07-30），详细安全、更新和卸载契约待评审；尚未实现、尚未通过
> Windows 实机认证，也未通过外部发行 `C0` 生效门**。
>
> 2026-12-02 起首方源码采用 Apache-2.0。本文中 `C0` 和商业 EULA 是此前商业安装计划的历史
> 表述，第三方素材、安装物料与真实设备的审计状态仍以实际证据为准。
>
> 2026-08-24 产品方向调整后，Windows 外壳与 WSL2 被定位为个人移动图书馆的电脑工作台和高保真
> Quality lane 计算节点；本文的安装、安全、运行时和数据边界仍有效，但独立于移动闭环的首发优先级已由
> [个人移动图书馆产品设计](personal-library-product.md) R0–R5 路线覆盖。
>
> 本文是 Windows 外壳、托管 WSL2 发行版、GPU 认证、跨边界网络与数据流、安装/更新/卸载生命周期的
> 设计真相源。OCR、Storage 与进程管理的内部契约仍分别以
> [OCR 层](backend/ocr.md)、[Storage](backend/storage.md) 和
> [ProcessSupervisor](backend/process-supervisor.md) 为准。

## 1. 决策摘要

DocRestore Pro 首个 Windows 商业版本采用：

> **Windows 安装器、启动器与 UI + 托管 WSL2 Linux 运行时 + 本机 NVIDIA GPU**

边界固定如下：

1. Windows 侧只负责安装、授权、启动、更新、健康检查、诊断、UI 和用户文件导入/导出。
2. FastAPI、TaskManager、Pipeline、SQLite、OCR Worker、PaddleOCR-VL/vLLM、模型和任务工作目录全部
   运行或存放在托管 WSL2 发行版中。
3. Windows 与 WSL 只通过受鉴权的 loopback HTTP/WebSocket 和启动控制通道通信；不把 `/mnt/c` 或
   `\\wsl$` 当作 OCR 工作目录。
4. WSL 内继续使用已经实现的 POSIX `ProcessSupervisor` 管理 OCR 进程树。Windows 外壳管理
   `wsl.exe` 和指定发行版的生命周期，不用 Job Object 代替 Linux 内部进程治理。
5. Windows 原生 basic OCR、原生 Job Object 和其他 GPU 后端保留为后续兼容路线，不阻塞首版。
6. 企业禁止 WSL、虚拟化或本机 GPU 时，产品应引导到“Windows 外壳 + 远程 Linux OCR”，不绕过组织
   策略。

该决策用成熟的 WSL CUDA 路线复用现有 Linux Core，避免同时维护 Windows 原生 Python 后端、两套
OCR 依赖和跨系统 OCR Worker 协议。vLLM 官方明确不原生支持 Windows，并将 WSL 列为 Windows 运行
路径；PaddleOCR-VL 的 vLLM/FastDeploy/SGLang 路线也要求 Linux/容器环境。

### 1.1 产品定位

- **支持**：当前登录用户的前台桌面应用、单机单用户、按需启动、可离线处理本地文档。
- **目标角色**：承载个人资料库权威副本、批量校对和高保真 OCR/连续归并；移动端只在与该运行时处于
  同一局域网时通过受鉴权接口使用，每次快门的后台路径同步到已配对本地运行时，结束后先生成
  StagedDocument，用户确认后才录入 Library；Staging/Library/LiveIngest 均尚未实现。
- **不支持**：Windows Service、RDS 多用户共享、一个 WSL 发行版跨 Windows 账户共享、无人值守
  7×24 服务器。
- 后台服务、多用户和集中式 GPU 属于远程 Linux Server/SaaS 形态，不在本文范围。

### 1.2 非目标

- 不把 WSL rootfs、容器或编译产物描述成不可提取的安全边界。
- 不在首版移植 vLLM 到 Windows 原生环境。
- 不承诺所有 NVIDIA、AMD 或 Intel GPU 都能运行完整 VL OCR。
- 不把 Docker Desktop 设为产品必需依赖；是否在 WSL 内部使用 OCI 镜像由构建 spike 决定。
- 不自动修改用户的默认 WSL 发行版、全局 `%USERPROFILE%\.wslconfig` 或其他发行版。
- 不调用会停止全部发行版的 `wsl --shutdown`。

## 2. 当前基础与目标增量

| 能力 | 当前状态 | Windows 产品需要补齐 |
|---|---|---|
| Linux FastAPI/Pipeline/OCR | 已实现 | 固化成生产运行时，不再依赖源码 checkout |
| OCR Worker JSON Lines 协议 | 已实现 | WSL 内原样复用 |
| POSIX ProcessSupervisor | 已实现 | WSL 内原样复用，补运行时入口与健康检查 |
| Storage Protocol + LocalFS | 接口与实现已完成 | 完成生产调用点收口，并固定 WSL ext4 数据根 |
| 硬件 Profile | Linux 已实现 | 增加 WSL/GPU/驱动/磁盘预检并做 Windows 实机认证 |
| Windows 安装器与外壳 | 未实现 | 新增签名安装、OOBE、启动器、UI 宿主和诊断 |
| 托管 `.wsl` 发行版 | 未实现 | 可复现构建、签名、SBOM、安装、升级、回滚与卸载 |
| Windows GPU 性能 | 未验证 | 与同机原生 Linux 做正确性、延迟、吞吐和稳定性对照 |
| DeepSeek-OCR-2 on WSL | 未验证 | 暂列实验档，不进入首版完整能力承诺 |

“上游技术支持”不等于“DocRestore 已认证”。只有通过 §4 矩阵与 §11 门禁的组合才能进入对外支持
清单。

## 3. 总体架构

本图是静态组件图，表达 Windows 控制面、WSL 运行面和物理 GPU 的所有权边界。

```plantuml
@startuml
left to right direction
skinparam componentStyle rectangle
skinparam packageStyle rectangle
skinparam defaultTextAlignment center

package "Windows 11（当前用户会话）" {
  [签名安装器 / 更新器] as Installer
  [DocRestore Windows Launcher\n授权 + 启停 + 健康检查 + 诊断] as Launcher
  [WebView2 / 系统浏览器\n同源 React SPA] as UI
  database "Host 控制数据\n配置 + 更新缓存 + 脱敏日志" as HostData
  [wsl.exe\n指定发行版控制] as WslExe
}

node "WSL2 VM" {
  package "DocRestoreProRuntime 托管发行版" {
    [runtime-host\n前台生命周期根] as RuntimeHost
    [FastAPI\nREST + WebSocket] as API
    [TaskManager + Pipeline] as Core
    [EngineManager] as Engine
    [PaddleOCR Worker] as Paddle
    [PaddleOCR-VL / vLLM Server] as VLLM
    [POSIX ProcessSupervisor] as Supervisor
    database "WSL ext4\nDB + inputs + outputs\nmodels + cache + logs" as Ext4
  }
}

cloud "Windows NVIDIA Driver\nWDDM + CUDA for WSL" as Driver
node "同一块物理 NVIDIA GPU" as GPU

Installer --> WslExe : 注册 / 更新指定发行版
Installer --> HostData : manifest + hash + 安装状态
Launcher --> WslExe : start / exec / terminate
WslExe --> RuntimeHost : 固定 argv，无 shell 拼接
Launcher --> API : 127.0.0.1\n鉴权 HTTP + WebSocket
Launcher --> UI : 打开就绪后的本地应用
API --> UI : 同源提供生产 SPA
UI --> API : 任务、进度、结果
API --> Core
Core --> Engine
Core --> Ext4
Engine --> Supervisor
Supervisor --> Paddle
Supervisor --> VLLM
Paddle --> Ext4
VLLM --> Driver : libcuda.so
Driver --> GPU
@enduml
```

### 3.1 Windows 控制面职责

Windows 外壳拥有：

- EULA 展示与接受证据；
- Windows/WSL/GPU/驱动/内存/磁盘预检；
- 托管发行版安装、精确版本核对和定向启停；
- entitlement 校验、一次性 UI bootstrap、更新和回滚；
- Windows 文件选择、单次上传、结果下载和用户显式备份；
- 运行状态、明确失败原因和脱敏诊断包。

Windows 外壳不拥有：

- OCR 模型进程、Linux 子进程树或 CUDA user-space 依赖；
- SQLite 和任务工作目录；
- 客户文档内容解析；
- 授权签发私钥、代码签名私钥或云端主密钥。

### 3.2 WSL 运行面职责

托管发行版拥有：

- 当前 Linux Core 的完整生产运行链；
- POSIX 进程树终止、孤儿扫描和 OCR 引擎切换；
- 本地 API、任务状态、SQLite、输入、输出、模型和缓存；
- GPU 框架级健康检查、模型加载和合成 OCR smoke test；
- 结构化运行日志和版本清单。

WSL 用户能够控制和修改自己的发行版，因此它是兼容性/部署边界，不是可信执行环境。第一方代码仍需按
商业发行方案编译和最小化交付，rootfs 中不得放置任何签发私钥或长期云端密钥。

## 4. 支持矩阵

### 4.1 首版完整功能认证范围

| 维度 | 首版正式口径 | 说明 |
|---|---|---|
| Windows | 仍处于微软支持期的 Windows 11 x64 | 不承诺 Windows 10、Windows Server 或 ARM64 |
| WSL | WSL2，Store/独立包版本 ≥2.4.4 | 使用现代 `.wsl` 发行格式；必须能返回 `wsl --version` |
| 会话 | 当前登录用户、前台桌面会话 | 发行版按用户注册，不做跨用户共享 |
| GPU | NVIDIA RTX 30/40 系列认证机型 | PaddleOCR-VL vLLM 路线要求 CC ≥8.0 |
| CUDA 驱动能力 | Windows 驱动支持 CUDA ≥12.6 | 驱动只装在 Windows；WSL 内不装 Linux display driver |
| 显存 | 进入认证的最低候选为总显存 ≥12GB、启动前空闲 ≥8GB | 商业推荐配置写 16GB；12GB 必须逐机型实测 |
| 系统内存 | 推荐 ≥32GB | 16GB 只作为兼容候选，不在实测前承诺完整 VL |
| 磁盘 | 运行时 + 模型 + 双版本回滚 + 工作空间的实测总量 | 安装器按精确 artifact 大小计算，不写死失真的固定值 |

PaddleOCR-VL 当前官方矩阵要求 PaddlePaddle/Transformers 使用 CC ≥7.0、CUDA ≥11.8，而 vLLM 使用
CC ≥8.0、CUDA ≥12.6；CC 7.x 即使可以启动也容易超时或 OOM。因此 DocRestore 的默认完整功能路线从
RTX 30 系列开始认证，而不是按 CUDA on WSL 的更宽泛最低支持范围承诺。

项目当前 `gpu_balanced` 的内部阈值是“总显存 ≥12GB、空闲 ≥8GB”，这是 Linux 运行 profile，不自动
等同于 Windows 产品认证规格。Windows 桌面和其他应用会占用同一块物理 GPU 的显存，首版对外推荐
16GB 更保守。

### 4.2 其他硬件

| 硬件/环境 | 首版状态 | 产品行为 |
|---|---|---|
| RTX 50 / Blackwell | 待单独认证 | 使用 PaddleOCR 官方 Blackwell 路线，不能复用普通镜像后直接宣称支持 |
| RTX 20 / CC 7.5 | 不进入完整 VL 承诺 | 可研究 PaddlePaddle 本地/basic，vLLM 完整档不推荐 |
| NVIDIA 8GB 或更低显存 | 不进入完整 VL 承诺 | 显式提示 basic/远程 Linux 选项，不静默冒充完整 VL |
| AMD / Intel GPU | 未认证 | WSL/ROCm/DirectML 能力不等于当前 Paddle/vLLM 链已支持 |
| 无 GPU | 兼容/远程候选 | CPU basic 或远程 Linux OCR；能力差异必须在任务前展示 |
| 企业禁用 WSL/虚拟化 | 本地运行不支持 | 输出明确策略诊断，允许连接远程 Linux OCR |

DeepSeek-OCR-2 当前依赖特定 CUDA/Torch/vLLM/FlashAttention 组合，且没有上游 WSL 验收矩阵。首版将其
标记为实验能力，只有独立通过正确性、稳定性和性能门禁后才能转为正式支持。

## 5. 发行物与目录

### 5.1 发行物分层

```text
DocRestore Pro Windows 发行物
├── signed-installer.exe / msi
├── launcher/
│   ├── DocRestore.exe
│   └── updater.exe
├── runtime/
│   ├── DocRestoreProRuntime.wsl    # 可复现构建的 Linux rootfs，内含生产 SPA
│   └── runtime-manifest.json       # 版本、SHA-256、签名与兼容矩阵
├── models/                         # 可选、独立签名和版本化
├── legal/
│   ├── EULA.txt
│   ├── THIRD_PARTY_NOTICES.md
│   └── SBOM
└── signatures/
```

托管 WSL rootfs 与 Windows 安装包一样属于对外发行物，必须遵守
[商业发行边界](commercial-boundary.md) §7/§8：

- 使用显式 allowlist 构建；
- 对第一方、公开基线、第三方依赖、Linux 基础包、CUDA user-space、字体和模型分别审计；
- 生成逐 artifact SBOM、哈希和签名；
- 不包含源码、测试、内部设计、评测数据、source map、调试符号、凭据和签名私钥；
- 正式 EULA、模型再分发权和 `C0` 通过前不得对外发放。

当前第三方/模型审计仍有阻塞项，因此本文定义的是目标结构，不代表现在已经可以制作并交付完整 rootfs。

### 5.2 Windows 目录

首版按用户安装，建议目录契约为：

```text
%LOCALAPPDATA%\Programs\DocRestore Pro\   # 签名外壳
%LOCALAPPDATA%\DocRestorePro\
├── runtime\                             # WSL VHDX 注册位置
├── updates\                             # 已验证但尚未应用的更新包
├── logs\                                # Windows 外壳脱敏日志
└── backup-staging\                      # 备份临时区，不能作为唯一有效备份
```

不得改写用户已有 Ubuntu/Debian 发行版。产品不主动执行 `wsl --set-default`；安装前若已有默认发行版，
安装后必须校验并在发生变化时恢复。若机器此前没有任何发行版，WSL 可能把唯一的产品发行版视为默认，
产品不能承诺不存在系统默认值，但所有自身命令仍必须显式指定 `DocRestoreProRuntime`。

### 5.3 WSL 目录

```text
/opt/docrestore/
├── releases/<version>/                  # 第一方编译产物和只读静态资源
└── current -> releases/<version>/

/var/lib/docrestore/
├── db/
├── tasks/
├── inputs/
├── outputs/
├── models/
└── config/

/var/cache/docrestore/
/var/log/docrestore/
/run/docrestore/
```

应用、可变客户数据、缓存和日志必须分区。任何升级不得通过覆盖 `/var/lib/docrestore` 更新程序。

## 6. 托管发行版配置

rootfs 使用微软现代 `.wsl` 格式，最低 WSL 版本 2.4.4。`/etc/wsl-distribution.conf` 与
`/etc/wsl.conf` 由构建产物提供，归 `root:root`、权限 `0644`。

目标 `/etc/wsl-distribution.conf`：

```ini
[oobe]
defaultUid=1000
defaultName=DocRestoreProRuntime

[shortcut]
enabled=false

[windowsterminal]
enabled=false
```

rootfs 构建时固定 `docrestore` 用户 UID 为 `1000`。发行版不提供交互式建用户流程，不创建独立开始菜单
入口或 Windows Terminal profile；产品只允许签名 Launcher 使用固定入口启动。

目标 `/etc/wsl.conf`：

```ini
[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false

[user]
default=docrestore

[gpu]
enabled=true
```

设计理由：

- 禁止自动挂载 Windows 盘，减少把 `/mnt/c` 误用成 OCR 工作区的机会；
- 运行时不需要从 Linux 启动任意 Windows 程序，也不需要继承 Windows PATH；
- 默认使用无密码、无 `sudo` 的专用 `docrestore` 用户；
- 保留 WSL GPU 半虚拟化。

rootfs 不包含 `/etc/resolv.conf`、kernel、initramfs 或密码哈希。若启用 systemd，必须遵守微软对自定义
发行版的 unit 兼容建议；首版不依赖 systemd 保活，因为 systemd service 本身不会保持 WSL 实例运行。

## 7. 安装与首次启动

本时序图表达首次安装和启动的调用顺序；任何失败都停在可诊断状态。

```plantuml
@startuml
actor 用户 as User
participant "签名安装器" as Installer
participant "Windows Launcher" as Launcher
participant "wsl.exe" as WSL
participant "runtime-host" as Runtime
participant "OCR / GPU probe" as Probe

User -> Installer : 接受正式 EULA，开始安装
Installer -> Installer : 校验 Windows / WSL / 磁盘 / 签名

alt WSL 缺失或版本过低
  Installer -> User : 请求管理员权限或重启\n给出明确原因
  Installer -> WSL : 经用户同意安装/更新 WSL
end

Installer -> WSL : 注册 DocRestoreProRuntime\n校验精确名称与 VERSION=2
WSL --> Installer : 发行版版本与 bootstrap 结果
Installer -> Launcher : 写入已验证 manifest
Launcher -> WSL : --distribution ... --user docrestore\n--exec /opt/docrestore/bin/runtime-host
WSL -> Runtime : 固定 argv 启动前台生命周期根
Runtime -> Probe : libcuda + framework + 显存\n模型加载 + 合成 OCR smoke

alt 完整健康检查通过
  Probe --> Runtime : READY + 结构化 profile
  Runtime --> Launcher : READY {port, version, nonce}
  Launcher -> Runtime : loopback 鉴权 readiness
  Launcher -> User : 打开本地 UI
else 任一检查失败
  Probe --> Runtime : FAILED {stable_error_code, detail}
  Runtime --> Launcher : 非零退出或 DEGRADED
  Launcher -> User : 展示修复动作或远程/basic 选项
end
@enduml
```

### 7.1 预检

安装器只读采集：

- Windows 版本、架构、可用内存和磁盘；
- `wsl.exe --version`、`--status`、`--list --verbose`；
- 虚拟化、重启要求和可观察的企业策略阻断；
- Windows NVIDIA 驱动、GPU 型号、compute capability 和显存；
- runtime/model artifact 的版本、哈希、签名和空间预算。

若 WSL 不存在，必须在用户同意后才提升权限执行 WSL 安装。企业策略阻止时，不得尝试绕过。

### 7.2 注册

- 安装前记录当前默认发行版；首选
  `wsl --install --from-file <artifact> --name DocRestoreProRuntime --location <product-runtime-dir> --no-launch`。
  安装器必须先用目标 WSL 版本的 `wsl --help` 验证所需选项，不能假定旧版命令形状。
- 若企业部署需要固定名称，允许使用
  `wsl --import DocRestoreProRuntime <InstallLocation> <RootfsFile> --version 2`。
- 注册后必须用 `wsl --list --verbose` 校验精确名称和 `VERSION=2`。
- 注册后校验安装前的默认发行版没有被改变；若已有默认值且被安装过程改变，立即恢复并验证。
- WSL 发行版按 Windows 用户注册；机器级安装器也必须在实际用户上下文完成该步骤。

所有 `wsl.exe` 调用必须使用参数数组和固定可执行路径，禁止把用户输入拼接进 PowerShell/Bash 字符串。

### 7.3 启动与就绪

启动器执行固定入口：

```text
wsl.exe --distribution DocRestoreProRuntime
        --user docrestore
        --exec /opt/docrestore/bin/runtime-host --foreground --json
```

`runtime-host` 是 Linux 侧前台生命周期根，负责启动 FastAPI 并通过现有 POSIX `ProcessSupervisor` 管理
OCR 子进程。启动成功必须同时满足：

1. `runtime-host` 前台进程仍存活；
2. `GET /api/v1/healthz` 可达；
3. 目标新增的鉴权 readiness 端点返回 runtime/core/model 精确版本；
4. GPU 与所选模型 smoke test 通过；
5. SQLite、输入、输出、模型和缓存目录均位于 WSL ext4 且可写。

仅 `nvidia-smi` 成功不能判为就绪。

## 8. 生命周期与故障形态

本图是产品运行时状态机，不把错误伪装成 READY。

```plantuml
@startuml
hide empty description

state "未安装" as Absent
state "等待前置条件" as Prereq
state "已安装 / 已停止" as Stopped
state "启动中" as Starting
state "GPU / 模型预热" as Warming
state "就绪" as Ready
state "显式降级" as Degraded
state "故障" as Failed
state "更新中" as Updating
state "回滚中" as RollingBack
state "保留数据待重装" as Preserved

[*] --> Absent
Absent --> Prereq : 安装开始
Prereq --> Stopped : WSL + 发行版校验通过
Prereq --> Failed : 策略 / 版本 / 空间失败
Stopped --> Starting : 用户启动
Starting --> Warming : API liveness 通过
Starting --> Failed : 启动超时 / 端口不可达
Warming --> Ready : GPU + 模型 smoke 通过
Warming --> Degraded : 用户明确接受 basic / 远程档
Warming --> Failed : 完整档失败且未接受降级
Ready --> Stopped : 优雅退出
Degraded --> Stopped : 优雅退出
Stopped --> Updating : 应用更新
Updating --> Stopped : 新版健康检查通过
Updating --> RollingBack : 迁移或健康检查失败
RollingBack --> Stopped : 旧版与数据恢复成功
RollingBack --> Failed : 回滚失败
Stopped --> Preserved : 卸载外壳但保留数据
Stopped --> Absent : 明确确认删除并 unregister
Preserved --> Stopped : 修复 / 重装
@enduml
```

稳定错误码至少覆盖：

| 错误码 | 含义 |
|---|---|
| `WSL_NOT_INSTALLED` | 未安装 WSL |
| `WSL_VERSION_UNSUPPORTED` | WSL 版本低于产品最低要求 |
| `VIRTUALIZATION_DISABLED` | 虚拟化/Virtual Machine Platform 不可用 |
| `ENTERPRISE_POLICY_BLOCKED` | 组织策略禁止 WSL、网络或所需执行文件 |
| `DISTRO_MISSING` | 产品发行版未注册 |
| `DISTRO_VERSION_MISMATCH` | rootfs/runtime 与 Windows 外壳不兼容 |
| `HOST_DRIVER_MISSING` | Windows NVIDIA 驱动不可用 |
| `CUDA_NOT_VISIBLE` | WSL 内未发现可用 CUDA device |
| `GPU_CC_UNSUPPORTED` | compute capability 不满足所选引擎 |
| `GPU_VRAM_INSUFFICIENT` | 启动前空闲显存不足 |
| `ENGINE_INIT_FAILED` | OCR/vLLM 初始化失败 |
| `MODEL_LOAD_FAILED` | 模型缺失、损坏或版本不兼容 |
| `LOOPBACK_UNREACHABLE` | Windows 无法通过 loopback 访问运行时 |
| `DISK_SPACE_INSUFFICIENT` | 安装、更新或任务工作空间不足 |

错误可以附带脱敏诊断和修复动作，但不得吞掉根因后无条件切换成 basic。

### 8.1 正常退出

```text
停止接收新任务
→ 等待当前任务完成，或按用户选择取消
→ 调用鉴权的 graceful shutdown
→ 等待 runtime-host 与 OCR 进程树退出
→ 超时后仅执行 wsl --terminate DocRestoreProRuntime
```

严禁使用 `wsl --shutdown`，因为它会停止用户的全部 WSL2 发行版。

Windows UI 关闭与产品退出应区分：关闭窗口可以保留托盘进程和热模型；“退出 DocRestore”才执行上述
停止流程。该行为需要在设置页明确展示，避免 GPU 被无感占用。

### 8.2 Launcher 异常退出与租约

正常退出不是唯一终止路径。Launcher 与 `runtime-host` 建立带会话 nonce 的双向租约：

- Launcher 每 5 秒通过鉴权控制通道续约；`runtime-host` 使用 monotonic clock 判断租约；
- 连续 30 秒没有合法续约时，runtime 先拒绝新任务并持久化可恢复状态，再在最多 60 秒内结束或取消
  当前任务、终止 OCR/vLLM 进程树并退出；
- Windows 睡眠/恢复造成租约过期时同样安全退出，由 Launcher 恢复后重新启动和预热，不让旧进程继续
  隐式占用 GPU；
- Launcher 每次启动先检查发行版状态、旧 runtime PID/boot ID、端口和 session nonce。发现无法认领的
  stale runtime 时先请求鉴权关闭，超时后只定向 `wsl --terminate DocRestoreProRuntime`，再启动新会话；
- Windows Job Object 只能约束 Windows 辅助进程，关闭 `wsl.exe` 客户端句柄不等于 WSL 内进程已退出，
  因此不能替代上述租约。

租约过期属于结构化故障，日志必须区分 Launcher 崩溃、Windows 注销/休眠和控制通道阻断；不得仅在
下一次人工启动时才释放 GPU。

## 9. 网络、鉴权与数据边界

### 9.1 网络

- Linux API 仅绑定 `127.0.0.1`，每次启动选择无冲突端口。
- Windows 通过 WSL localhost forwarding 访问，不创建 LAN `portproxy`，不监听 `0.0.0.0`。
- NAT 是支持基线；mirrored networking 只能由用户/企业选择，安装器不改全局 `.wslconfig`。
- 每次启动由 `runtime-host` 通过控制通道返回端口、版本和一次性 nonce。
- 生产 SPA 由同一个 FastAPI origin 提供，WebView2/系统浏览器只导航到该 origin；首版不使用
  `file://`、WebView 虚拟 host 或独立 Windows 静态服务器，因此生产 API 不启用宽泛 CORS。
- loopback 仍需鉴权并防 DNS rebinding：HTTP 校验精确 `Host`，WebSocket 同时校验 `Origin` 与会话
  凭据；CSP 默认只允许 `self`，所有写操作使用 CSRF token。
- WebView2 通过受控 `postMessage` 向已验证 origin 交付短期 bootstrap code，不把永久 device token
  注入页面或 URL。系统浏览器 fallback 的 code 必须高熵、短 TTL、单次使用；服务端交换为
  `HttpOnly`、`SameSite=Strict` session cookie 后立即 `303` 到无 code 的 URL。
- Windows SKU 禁用 `/filesystem`、`/sources/server` 等浏览 WSL 服务端文件系统的桌面端点；输入一律
  走上传 API，输出一律走下载/导出 API。

当前实现仍允许 HTTP `?token=`，WebSocket 也依赖 query token；生产 SPA 使用相对 `/api/v1`，但尚未
形成上述 Windows session、Host/Origin、CSRF 与 WebSocket 契约。W3 退出条件必须包括：Windows SKU
禁用永久 query token、WebSocket 改用短期 session 凭据、同源 SPA 和全部 origin 安全测试通过。

### 9.2 数据路径

Windows 原图只跨边界一次：

```text
Windows 文件选择
→ loopback 流式上传
→ /var/lib/docrestore/inputs/<task>
→ WSL ext4 内预处理 / OCR / Pipeline / 导出
→ loopback 下载最终结果到用户选择的 Windows 目录
```

模型、SQLite、缓存、临时图片、OCR 中间文件和大量小文件全部保留在 WSL ext4。微软明确建议 Linux
工具处理的数据放在 WSL 文件系统；Linux 高频读写 `/mnt/c` 会产生跨文件系统开销。

不得：

- 让 OCR Worker 直接处理 `/mnt/c/...`；
- 把 SQLite 或模型缓存放在 Windows 挂载盘；
- 通过 `\\wsl$` 轮询日志或任务状态；
- 在更新/卸载时默认复制或删除客户数据；
- 把客户输入写入 Windows 外壳日志、崩溃报告或遥测。

### 9.3 静态数据保护与威胁边界

- Windows 产品目录、VHDX 和 backup staging 的 ACL 只授予当前用户 SID、`SYSTEM` 和 Administrators；
  WSL `/var/lib/docrestore`、`/var/cache/docrestore` 与 `/var/log/docrestore` 目录默认 `0700`，客户数据
  文件默认 `0600`。
- VHDX 与用户导出备份首版不承诺应用层静态加密；磁盘失窃防护依赖用户或企业启用 BitLocker。备份目标
  不在 BitLocker 卷上时，UI 必须提示风险。
- 本机管理员、能够以同一 Windows 用户运行代码的进程，以及 WSL `root` 均不在该防护边界内。WSL
  rootfs 可被拥有该 Windows 账户的人导出或修改，不能把其中的代码、模型或授权材料视为不可提取。
- 若未来提供应用层加密，必须另行设计密钥恢复、升级、备份和企业托管；不得只加一个无法恢复的本机
  密钥后宣称“数据已加密”。

### 9.4 `.wslconfig`

`.wslconfig` 的内存、处理器、网络和防火墙设置影响用户的全部 WSL2 发行版。产品只检测：

- 当前 WSL VM 内存是否满足运行预算；
- `localhostForwarding`/网络策略是否阻断；
- 企业防火墙、VPN、代理是否造成可诊断失败。

若需要增加 WSL 内存，只展示建议和影响范围，由用户或 IT 确认后修改；产品不得自动覆盖文件，也不得为
使配置生效调用全局 `wsl --shutdown`。

## 10. GPU 就绪与 Profile

GPU 健康链按层验证：

```text
Windows host driver 可见
→ WSL libcuda 可见
→ Paddle/Torch CUDA device 可见
→ compute capability 满足
→ 空闲显存满足目标 profile
→ OCR engine 初始化
→ 精确模型加载
→ 内置合成图片 OCR smoke 通过
```

实现约束：

- Windows 安装位于产品认证 allowlist 且不低于最低安全版本的 NVIDIA production driver；不追逐未经
  认证的“最新版本”。
- WSL 由 Windows 驱动映射 `libcuda.so`，禁止安装 Linux NVIDIA display driver 或
  `cuda-drivers` 元包；仅安装经锁定的 CUDA user-space/toolkit 组件。
- WSL 的 NVML/`nvidia-smi` 能力可能不完整，进程表、利用率等字段不能作为唯一真相源。
- 最终判据是框架级 device 探测、目标模型实际加载和合成 OCR 结果，不是命令存在。
- Windows 桌面与 WSL 共享同一物理 GPU；profile 必须基于**启动时空闲显存**，并在运行时处理其他应用
  抢占导致的 OOM。
- 当前 `hardware_profile.py` 继续负责 OCR 参数落档；Windows 启动器只提供宿主/WSL 预检和结构化失败
  原因，不能复制第二套互相漂移的调参逻辑。

内置 smoke 图片必须是自有、无个人信息、许可清晰的合成资产；期望只验证引擎和结构契约，不把单张样本
当成 OCR 质量认证。

## 11. 性能设计与验收门禁

NVIDIA 的公开 WSL2 基准表明，长时间 GPU kernel 可以接近原生 Linux，而大量短 kernel 和频繁同步会
放大 VMBUS/launch latency。该结论只能用于制定测试方案，不能替代 DocRestore 实测。

### 11.1 对照方法

每个认证机型使用相同：

- 物理机器和 GPU；
- DocRestore runtime、模型、参数、batch 和测试集；
- 可比的 NVIDIA 驱动/CUDA 兼容组合；
- 原生 Linux 与 Windows/WSL2 两套环境。

分别测量：

- 冷启动：发行版启动、API ready、模型 ready；
- 热机单页 P50/P95；
- 20 页批处理总吞吐；
- CPU 预处理、GPU 推理、导出分阶段时间；
- 峰值显存、WSL 内存、Windows host 内存和磁盘；
- 50 个连续任务的 OOM、崩溃和孤儿进程；
- Windows 空闲桌面与有浏览器/视频/GPU 应用争用两种场景；
- WSL ext4 正常路径与 `/mnt/c` 负面对照。

### 11.2 首版性能门禁

| 指标 | 门禁 |
|---|---|
| 热机 20 页吞吐 | WSL2 ≥同机原生 Linux 的 90% |
| 热机单页 P95 | WSL2 ≤同机原生 Linux 的 1.15 倍 |
| 输出正确性 | 结构化字段、版面块、grounding 和导出结果满足同版本契约 |
| 稳定性 | 50 个连续任务无 OOM、无 runtime 崩溃、退出后无 OCR/GPU 孤儿 |
| 数据路径 | 正式测量不得以 `/mnt/c` 作为任务、模型、缓存或 DB 工作区 |

这些是 DocRestore 的发布门禁，不是当前已经达到的性能声明。未达标时先定位文件系统、冷启动、同步粒度
和 GPU 争用；不得通过降低 OCR 质量、缩小测试集或静默切 basic 让数字“通过”。

## 12. 安装、更新、备份与卸载

### 12.1 更新分层

更新分为三类：

1. Windows launcher/updater：使用 Windows 签名包更新。
2. WSL 平台：由用户或企业 IT 控制；产品只检查最低版本，不在后台擅自 `wsl --update`。
3. DocRestore Linux runtime 和模型：使用 DocRestore 签名 manifest 与 bundle 更新。

运行时更新：

```text
下载并验证 manifest、签名、SHA-256、兼容矩阵和磁盘预算
→ 获取 Windows + runtime maintenance lock，拒绝新任务
→ 等待当前任务完成，或按用户选择取消
→ 优雅停止 runtime/OCR，确认单一写者已退出
→ SQLite WAL checkpoint、关闭连接并 fsync
→ 创建可恢复快照并校验 hash/可读性
→ 安装到 /opt/docrestore/releases/<version>
→ 在 DB 副本上离线迁移并做完整性/契约验证
→ GPU / 模型 warm-up 与合成 smoke
→ 原子切换 release 与 DB generation
→ 启动完整健康检查，通过后才重新接收任务
→ 保留一个可回滚 release 和已验证 DB generation
```

迁移副本、旧 DB generation 与新 DB generation 必须有 manifest 和 schema 版本，任何时刻只有一个
runtime 拥有写锁。若在**重新开放任务前**失败，可原子恢复旧 release/DB generation；一旦新版本已经
接受任务，就禁止直接恢复升级前快照，因为这会丢失新任务。此时只有经过验证的向后兼容旧版、显式
down-migration，或保留现数据的 forward-fix 才能恢复服务。不能留在“程序新版、DB 半迁移”的混合状态，
也不能用覆盖活动 DB 的文件复制实现回滚。模型包独立版本、独立哈希、独立磁盘预算。

rootfs 基线或 Linux 系统包发生重大变更时，使用 side-by-side staging 发行版迁移；新发行版通过健康
与数据校验后才删除旧发行版。不在每次启动时运行无版本约束的 `apt upgrade`。

### 12.2 备份

用户备份以应用数据为单位，至少包含：

- SQLite 数据库；
- 任务输入/输出；
- 用户配置与授权恢复所需的非敏感标识；
- runtime/model 版本清单和校验信息。

整发行版 `wsl --export` 只作为支持工具，不是默认用户备份：它体积大、包含运行时和商业对象码，也不应
进入普通诊断包。

有效用户备份必须写到用户明确选择、且位于所有待删除产品根之外的目录。产品拒绝把目标设为
`%LOCALAPPDATA%\DocRestorePro`、安装目录、WSL VHDX 目录、发行版内部路径或本次卸载将删除的任何
目录。导出流程使用目标目录内的临时文件，完成 flush 后校验 manifest/hash、重新打开读取并做恢复抽检，
最后原子改名；`backup-staging` 中的副本永远不能作为允许 `--unregister` 的唯一证据。

### 12.3 卸载

卸载器先定向停止 `DocRestoreProRuntime`，再让用户明确选择：

- 卸载 Windows 外壳但保留发行版与数据；
- 导出并验证用户数据后完整删除。

只有用户明确选择完整删除、且备份验证完成后，才执行：

```text
wsl --unregister DocRestoreProRuntime
```

`--unregister` 会永久删除该发行版的全部数据。卸载器只能操作精确产品发行版名称，不删除其他 Linux
发行版，也不卸载用户共享的 WSL 平台；卸载器不得删除用户放在产品根之外的已验证备份。

## 13. 可观测性与支持

诊断包默认包含：

- Windows、WSL、发行版、runtime、core、模型和 launcher 版本；
- GPU 型号、compute capability、驱动和框架 CUDA 可见性；
- profile 选择、显存预算和稳定错误码；
- 端口/loopback 检查、磁盘和内存摘要；
- Windows 外壳与 WSL runtime 的脱敏日志；
- artifact manifest、SHA-256 与签名状态。

诊断包默认不包含：

- 客户原图、OCR 文本、Markdown 结果、文件名和可识别路径；
- API key、device token、cookie、entitlement 原文；
- 完整环境变量、用户目录列表或整个 WSL rootfs。

任何产品遥测必须显式 opt-in；本地故障诊断不等于授权上传。

## 14. 实施路线

| 阶段 | 范围 | 退出条件 |
|---|---|---|
| W0 可行性与性能 spike | 手工 WSL2 安装、PaddleOCR-VL、GPU smoke、Linux 对照 benchmark | RTX 30/40 代表机达到 §11 门禁，失败原因可定位 |
| W1 生产运行时 | 生产 launcher 入口、静态 SPA、固定数据根、Storage 调用点收口 | Linux runtime 脱离源码 checkout 可运行 |
| W2 发行版构建 | 可复现 `.wsl`、依赖锁、模型分包、allowlist、SBOM | artifact 可复现、逐文件审计通过；仍受 C0 控制 |
| W3 Windows 外壳 | 预检、安装、启动、readiness、同源 UI/session、租约、诊断 | 新机安装→任务→导出→异常退出回收闭环 |
| W4 更新与数据生命周期 | A/B runtime/DB generation、单写者迁移、回滚、外置备份、保留数据卸载 | 故障注入后无半更新、孤儿进程和数据丢失 |
| W5 认证与发行 | 硬件/驱动/WSL/企业策略矩阵、签名、EULA、C0 | 支持矩阵与已验证 artifact 绑定后才能交付 |

W1 的当前实现契约以 [Linux 生产运行时与独立 staging 契约](linux-production-runtime.md) 为准。W1/W2
阶段不实现 Windows/WSL 实机安装与运行代码；W2 只能整体消费 W1 staging prefix，不能从源码树补件。

关键依赖：

- 完成 Storage #10 生产调用点收口和 WSL ext4 数据根；
- 形成生产 FastAPI + 静态 SPA 启动入口；
- 第一方后端和 OCR Worker 的商业编译/最小交付方案；
- 正式 EULA、第三方/模型再分发审计、SBOM、签名和 `C0`；
- 至少一台 RTX 30 与一台 RTX 40 Windows 11 实机，RTX 50 单独认证；
- Windows CPU CI + Windows GPU 实机/租赁节点。

## 15. 工程度判断

这条路线是当前约束下的“刚刚好”：

- 不欠工程：包含安装、升级、回滚、卸载、GPU 真实 smoke、数据边界和企业失败形态，而不是只写一页
  `wsl --install` 操作说明。
- 不过度工程：首版不实现 Windows 原生 vLLM、不引入 Docker Desktop 强依赖、不建双后端、不做多用户
  Windows 服务。
- 保留扩展口：Windows 外壳未来可以连接远程 Linux OCR，Windows 原生 basic/其他 GPU 后端可以作为
  独立档位加入，但都不改变本文首版主路径。

## 16. 官方依据与相关文档

官方依据：

- [Microsoft：构建和分发自定义 `.wsl` 发行版](https://learn.microsoft.com/en-us/windows/wsl/build-custom-distro)
- [Microsoft：WSL 安装](https://learn.microsoft.com/en-us/windows/wsl/install)
- [Microsoft：WSL 基本命令与定向 terminate/unregister](https://learn.microsoft.com/en-us/windows/wsl/basic-commands)
- [Microsoft：WSL 网络与 localhost](https://learn.microsoft.com/en-us/windows/wsl/networking)
- [Microsoft：Windows/Linux 文件系统性能边界](https://learn.microsoft.com/en-us/windows/wsl/filesystems)
- [Microsoft：`wsl.conf` 与全局 `.wslconfig`](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)
- [Microsoft：systemd 不会独自保持 WSL 实例存活](https://learn.microsoft.com/en-us/windows/wsl/systemd)
- [Microsoft：WSL FAQ 与生产场景边界](https://learn.microsoft.com/en-us/windows/wsl/faq)
- [NVIDIA：CUDA on WSL User Guide](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
- [NVIDIA：WSL2 CUDA 性能特征](https://developer.nvidia.com/blog/leveling-up-cuda-performance-on-wsl2-with-new-enhancements/)
- [PaddleOCR-VL：硬件/推理后端矩阵](https://www.paddleocr.ai/main/en/version3.x/pipeline_usage/PaddleOCR-VL.html)
- [vLLM：GPU 安装与 Windows/WSL 边界](https://docs.vllm.ai/en/latest/getting_started/installation/gpu/)

项目文档：

- [Pro 总体架构](pro-architecture.md)
- [商业发行边界](commercial-boundary.md)
- [第三方许可审计](third-party-license-audit.md)
- [Linux/源码部署指南](deployment.md)
- [Linux 生产运行时与独立 staging 契约](linux-production-runtime.md)
- [OCR 层](backend/ocr.md)
- [Storage](backend/storage.md)
- [ProcessSupervisor](backend/process-supervisor.md)
