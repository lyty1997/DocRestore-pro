<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 托管本地 LLM L1 详细设计

> 状态：2026-08-29 产品决策已冻结、L1 实现契约**有条件冻结**，尚未实现。本文定义 Linux x86_64
> CPU-first 的组件边界、持久化、管理 API、模型事务、用户触发校准、停机切换、Pipeline 接缝和故障恢复；
> WSL2 只能在 §5.4 的平台 bootstrap 门通过后进入支持矩阵。阶段顺序、工作量与产品决策仍以
> [托管本地 LLM 路线](managed-local-llm-roadmap.md)为准；当前可运行能力仍只有
> [LLM 精修层](backend/llm.md)记录的 BYO OpenAI 兼容端点，不能把本文中的目标接口当成已经交付。

## 1. 设计目标与完成边界

L1 要把“用户自行安装并运行本地模型”变成 DocRestore 管理的产品能力，同时保留明确的用户决定权：

1. DocRestore release 固定并验证 `llama-server`，用户不需要安装 Ollama、Conda、编译器或第三方 daemon；
2. 普通 catalog 只出现已通过当前完整 refine 任务质量矩阵的模型；诊断小模型不对用户可见；
3. 模型下载、更新、离线导入和性能校准只在用户明确操作后发生，不后台联网或自动执行；L1 catalog
   只随已验证 DocRestore release 更新，不实现在线 catalog 检查；
4. 安装、校验、校准、启停、切换、回滚、删除和崩溃恢复都具有可持久化状态和稳定错误；
5. Pipeline 取得的是短生命周期、与精确推理身份绑定的内部端点租约，不接触模型路径、端口或 API key；
6. 模型切换明确停机：先阻止新任务并排空，再停旧、启新、smoke、提交；任何时刻最多一个模型进程；
7. 机器无法安全运行任何合格模型时不降低质量门：普通任务建议显式选择云端或 `no_refine`，严格本地
   任务只能显式选择 `no_refine` 或保持阻塞；
8. 对外发行仍受[商业边界](commercial-boundary.md)的 `C0` 约束，内部工程通过不等于可分发 binary 或模型。

本文不能单独授权进入 L1-A。D0 完成后必须先通过 §15 的 F0 生产模型可行性门，并通过独立
`L1-START` 排期门；后者还要求个人移动图书馆 R1 垂直门通过，或用户留下明确重排优先级记录。目标 WSL2
还必须通过 W0 平台 bootstrap 门。任一门失败都应回到模型/产品范围或平台架构决策，不能先完成下载器、
registry 和 UI 后再用不合格模型、不完整 sandbox 或 backlog 标签填空。

“一键部署”在 L1 中表示**不需要终端和底层参数**，不表示只允许一个不可撤销按钮。首次设置仍保留四个
明确决定点：接受精确模型许可并下载、手动发起本机性能校准、确认推荐 profile、显式启用服务。这样既满足
用户手动下载/更新和手动测试的已确认决策，也不会用自动化隐藏数 GB 下载、停机或资源占用。

### 1.1 非目标

- L1 不做 GPU offload、OCR/LLM 显存统一协调、ARM64、多用户模型服务或远程集群；
- 不运行 `llama-server` 的 router、多模型热加载、Web UI、tools/agent、MCP、LoRA 或远程模型下载能力；
- 不允许用户向托管路径传任意模型 URL、绝对路径、命令行参数、环境变量或 chat template；
- 不把外部 `ollama` / vLLM / OpenAI 兼容服务纳入托管生命周期；它们继续属于 `external_local`；
- 不在 Android 下载或运行模型，也不把管理 mutation 代理到移动接入网关；
- 不把“模型安装成功”解释成“该机器性能合格”，也不把“smoke 成功”解释成完整任务质量通过。

## 2. 已冻结设计决策

| 编号 | 决策 |
|---|---|
| I1 | L1 首个可交付支持矩阵限定为 Linux x86_64 CPU-first；所需 CPU feature 由 release manifest 精确声明。WSL2 在 W0 前只记为待验证技术兼容目标，不进入支持声明 |
| I2 | `llama-server` binary 与动态依赖进入不可变 prefix；模型只进入可写 `models-root`，可写目录中的文件永不作为可执行程序 |
| I3 | L1 catalog 只随 DocRestore release 内置并由 release manifest/包签名保护；没有远程 catalog、在线验签链、撤销流或 `check_updates` operation，`GET catalog` 永不联网 |
| I4 | 模型更新等价于安装新的 immutable revision；下载完成不自动校准、切换或删除旧 revision。L1 不按配额或保留数量自动淘汰，已安装 revision 只由用户显式删除；自动 retention/quota 留到 L2 |
| I5 | cache 下载目录与模型发布目录采用两级 staging，不假定 `cache-root` 与 `models-root` 位于同一文件系统 |
| I6 | 运行选择、operation、generation、校准和租约只有一个控制 registry；配置文件或 UI 偏好不得成为第二份恢复授权 |
| I7 | artifact 状态只描述已发布实体；`downloading` / `verifying` 等过程只存在于 operation，避免两套状态漂移 |
| I8 | operation 只有在其物理资源已清理或所有权已原子转移后才能进入终态；清理失败继续占有 owner 和冲突锁 |
| I9 | 任务在 OCR 前取得 task-level generation lease 并固定 `inference_identity_fingerprint`；切换等待整项托管任务结束，而非只等单次 HTTP 请求 |
| I10 | 每次进程启动产生新的 service generation 和 limiter；即使模型/profile 未变也不复用旧 generation ID |
| I11 | 选择提交的耐久线性化点是控制 registry 的单次事务；候选在该事务前不可被 Pipeline 观察 |
| I12 | correctness 参数由 catalog 的已认证 semantic profile 固定；本机校准只在受审计候选集合内选择资源分配，不任意改 prompt、sampling 或上下文 |
| I13 | 主 runtime readiness 与本地 LLM 任务准入分离；本地 LLM 损坏时仍允许 UI 启动并修复，但托管任务在 OCR 前失败关闭 |
| I14 | runtime-host 启动独立 loopback management app/listener；Linux 由受信 desktop entry 经 0600 Unix control socket 换取短期单次 bootstrap code，浏览器交换为 HttpOnly session 后再执行 Host/Origin/CSRF 检查；管理路由不挂到业务 app，移动 gateway 无可代理目标 |
| I15 | D0 后先跑 F0：2–4 个现实候选在目标 CPU/RAM 档覆盖全部 mandatory operation 与 token 边界；必须存在同一 production 组合，其 semantic identity 与绑定 allocation 同时通过语义质量和产品资源线，禁止跨候选拼接证据 |
| I16 | 语义质量认证与 allocation 资源认证分层；L1 不自建 JCS/Ed25519 在线更新协议。远程目录、撤销与密钥轮换若进入 L2，必须采用单独 ADR 选定 TUF 等成熟框架并重新建模 |
| I17 | F0 评测结果与 L1 开工权限分离；独立 `L1-START` 只有在 F0 PASS，且 R1 垂直门通过或用户明确重排优先级时才能关闭，F0 FAIL 结案不得自动放行 L1-A |

## 3. 当前接缝与必须替换的假设

| 当前实现 | L1 处理 |
|---|---|
| `LLMConfig.provider` 只有 `cloud/local`，`local` 仍携带用户 `api_base` | API 增加明确 mode；旧 `local` 只迁移为 `external_local`，绝不自动解释为托管 |
| `BaseLLMRefiner` 经 LiteLLM 发送请求，但采样参数大多依赖服务端默认 | managed resolver 注入固定 endpoint/key，并显式发送全部影响输出的参数；由契约测试冻结实际 OpenAI 子集 |
| `PipelineScheduler` 在应用启动时构造固定 semaphore | managed generation 自带不可变 limiter；不原地 resize 旧 semaphore |
| `LLMCache` 只以 model、`api_base`、prompt 与 input 建键 | managed cache v2 同时绑定推理身份、operation 指纹与 input；旧 cache 永不命中托管任务 |
| Task 只持久化 `LLMConfig`，且 retry/resume 复制当前 JSON | 新增独立 resolved execution snapshot；retry/resume 必须保持原 fingerprint，改用当前模型属于新建任务 |
| runtime readiness 只覆盖 release 与 OCR 模型身份 | schema 增加动态、可选的 `local_llm` capability；不把可写 GGUF 冒充 immutable release model |
| `cache-root` 与 `models-root` 是互斥独立根 | 下载只能先落 cache；发布前复制到 `models-root` 内部 staging 并再次全量校验 |
| 当前请求级 `api_base` 守卫服务 cloud/BYO | managed endpoint 不经过用户可写字段，也不复用 BYO SSRF allowlist |

这组改动是必要的模块内化，不另建第二套精修 prompt 或 Pipeline。LLM 文本能力继续复用现有
`LLMRefiner`、截断检测、保护字段校验和程序化去重；新增部分只负责供应链、运行时身份、准入与生命周期。
因此该方案不是把完整推理平台塞进 DocRestore，也不是把一个 shell 启动器包装成“产品功能”，工程量与
风险边界处于 L1 所需的中间位置。

## 4. 目标架构与所有权

下图使用组件图，因为这里表达的是静态职责和依赖；切换时序另见 §9.4。

```plantuml
@startuml
skinparam componentStyle rectangle
skinparam shadowing false

actor "本机用户" as User
component "受信 desktop entry\nbootstrap helper" as LocalEntry
component "本机设置 UI" as UI
component "loopback 管理 Router" as AdminApi
component "业务 Task API" as TaskApi

package "Managed Local LLM 控制面" {
  component "Catalog" as Catalog
  component "Operation Manager" as Ops
  component "Artifact Store" as Store
  component "Calibration Manager" as Calibration
  component "Service Manager" as Service
  component "Admission / Endpoint Resolver" as Admission
  database "Control Registry" as Registry
}

package "DocRestore 处理面" {
  component "TaskManager / Pipeline" as Pipeline
  component "LLMRefiner" as Refiner
}

component "ProcessSupervisor\n+ production watchdog" as Supervisor
component "Managed UDS Transport" as Transport
component "sandbox-exec\n最小 mount / 无网络" as Sandbox
component "llama-server\n单模型、Unix socket" as Llama
cloud "模型 artifact 来源" as Origin

folder "immutable prefix\nruntime + 内置 catalog" as ReleaseRoot
folder "cache-root\n传输 scratch" as CacheRoot
folder "models-root\nLLM artifact" as ModelsRoot
folder "tasks-root\nregistry / control socket / 临时 secret" as TasksRoot

User --> LocalEntry
LocalEntry --> AdminApi : 0600 UDS 换单次 code\n浏览器换 HttpOnly session
AdminApi --> UI : 同源静态入口
UI --> AdminApi : session + CSRF
AdminApi --> Ops
Ops --> Catalog
Ops --> Store
Ops --> Calibration
Ops --> Service
Ops --> Registry
Catalog --> ReleaseRoot
Store --> Origin : 仅用户触发下载
Store --> CacheRoot
Store --> ModelsRoot
Registry --> TasksRoot
TaskApi --> Pipeline
Pipeline --> Admission : OCR 前取得 task lease
Admission --> Registry
Admission --> Refiner : 短生命周期 endpoint lease
Refiner --> Transport : OpenAI 兼容子集
Transport --> Llama : 受保护 Unix socket
Service --> Supervisor
Service --> ReleaseRoot
Supervisor --> Sandbox
Sandbox --> Llama
Service --> ModelsRoot

note right of AdminApi
移动 gateway 不代理管理 mutation
Android 只消费脱敏能力状态
end note
@enduml
```

### 4.1 组件职责

| 组件 | 唯一职责 | 不得承担 |
|---|---|---|
| `ManagedLocalLLMCatalog` | 解析 release 内置 catalog，核对 manifest digest、schema、资源与质量 eligibility | 联网更新 catalog、下载模型、选择当前模型 |
| `ManagedLocalLLMOperationManager` | 幂等创建、冲突锁、取消、暂停、恢复和终态收口 | 直接持有子进程裸 PID |
| `ManagedLocalLLMStore` | 两级 staging、完整校验、发布、隔离和 trash 清理 | 执行模型目录中的任何文件 |
| `ManagedLocalLLMCalibrationManager` | 枚举受限候选、测量、推荐、确认/失效 profile | 自动后台校准、读取用户文档 |
| `ManagedLocalLLMServiceManager` | generation gate、启停、握手、smoke、崩溃抑制 | 下载/更新模型、修改 Pipeline 任务配置 |
| `ManagedLocalLLMRegistry` | 控制状态、artifact、operation、owner、lease、generation 与校准的唯一耐久事实源 | 把 socket/PID 当 ready 证据 |
| `ManagedLocalLLMAdmissionController` | OCR 前校验任务 snapshot，持有 task lease，发放 request permit | 自动换模型/provider，返回长期可缓存裸 URL |
| `ManagedLocalLLMTransport` | 经 generation 专属 Unix socket 调用固定 HTTP 子集，并把 LiteLLM/Refiner 的实际序列化纳入契约 | 对外监听、记录 prompt/response、接受用户 base URL |
| `ProcessSupervisor` | 进程组、watchdog、持久 ownership、TERM/KILL 和定向恢复 | 解释模型业务身份 |

`runtime-host` / FastAPI lifespan 是所有控制面组件的生命周期根。LLM manager 必须复用已实现的
`ProcessSupervisor` 和 production process registry，不能另写 `subprocess.Popen`、PID 文件、进程名扫描
或第二个 stale-process 机制。Windows Launcher 以后只负责 WSL runtime 生命周期并调用这里的管理 API；
Linux manager 仍是 `llama-server` 的唯一 owner。`ProcessSupervisor` 管 spawn/track/terminate；service
自己持有并收口 stdout/stderr drain task，不能把 pipe 排空错误地归给 supervisor。

## 5. 信任、网络与 runtime binary 契约

### 5.1 四个信任域

| 域 | 输入可信度 | 约束 |
|---|---|---|
| immutable release | 构建/安装验证后受信 | binary、直接依赖、内置 catalog、release blocklist、许可文本和协议 fixture 全部进 manifest/SBOM；文件摘要不符即整项不可用 |
| 模型 artifact 来源 | 网络与镜像完全不受信 | 只有用户发起 install/update 后访问 catalog 固定 HTTPS 来源；最终只信精确长度、SHA-256 与本地 envelope 验证 |
| GGUF/离线导入 | 完全不可信，直到全量验证完成 | 精确长度、SHA-256、GGUF 头/metadata、普通文件和边界检查通过后才能发布 |
| 用户任务内容 | 私密且不受信 | 只发往当前 generation 的 loopback endpoint；不进入 catalog、operation 或原始日志 |

### 5.2 binary 固定方式

L1 release manifest 为每个允许的 `llama-server` build 固定：

- 上游 immutable commit/release、binary SHA-256、构建参数、目标架构和所需 CPU features；
- ELF interpreter、直接/递归动态依赖闭包、许可证、NOTICE、inventory 与 SBOM 条目；
- `--version` 身份和 DocRestore `managed-local-llm-openai-v1` 契约测试报告摘要；
- 唯一 binary 相对 prefix 的路径。启动时只从该路径解析，拒绝 symlink、可写文件或宿主 `PATH` 命中项。

首个支持档不承诺覆盖所有 x86_64 CPU。若 release 选择 AVX2 等 feature，预检必须在执行 binary 前明确
识别并报告 `LOCAL_LLM_RUNTIME_CPU_UNSUPPORTED`，不能等待 `SIGILL`。增加其他 CPU variant 属 L2 支持矩阵，
不是 L1 自动 fallback。

### 5.3 子进程参数与环境白名单

实际 flag 名由选定上游 commit 的 `--help` 与契约测试固定；L1 的语义白名单只有：

- identity：单个已验证 `--model`、固定 `--alias`、固定 chat template/模板摘要；
- network/auth：沙箱内固定短 `.sock` 路径、0600 API-key file；不分配或监听 TCP port；
- certified server semantics：每槽 context、parallel slots、CPU-only device 和 catalog 固定的 KV/context 行为；
- confirmed allocation：threads、batch threads、logical/physical batch、parallel slots；
- hardening：关闭 UI、slot/metrics 管理端点、可写 props、slot 保存、media path、router/autoload、
  tools/agent、MCP、LoRA、远程 model/adaptor 和其他非 Pipeline 能力；推理所需的固定 parallel slots 仍按
  confirmed allocation 创建，不把“关闭 slots API”误写成单槽运行。

所有参数由类型化 builder 从 catalog semantic profile 与已确认 calibration 生成，禁止拼接自由字符串。
未传参数也必须纳入固定版本的负向契约测试，避免把易变的上游默认误当安全边界。当前官方文档表明 server
同时具备 UI、router/远程下载、tools/agent、slots 等大量非本项目能力，因此“只传 model 和 port”不满足
L1 加固要求。

L1 必须先给现有 `ProcessSupervisor` Protocol/实现增加受测的 `ManagedCgroupPolicy(cgroup_dirfd)` 与
`ManagedModelFd(model_fd)`，进程调用固定为
`spawn(..., isolate_group=True, die_with_parent=True, resource_policy=..., model_fd_policy=...)`。后者只允许
一个已验证只读 GGUF FD 传给固定 sandbox helper，禁止开放通用 `pass_fds` 给任务配置。Linux 实现使用
`clone3(CLONE_INTO_CGROUP)` 或经真实证据等价的原语，让 sandbox helper 从首条用户态指令起就在预建专属
cgroup 内；不能 spawn 后再由 manager 写 `cgroup.procs` 留出无限制窗口，也不能绕开 supervisor 直接 Popen。
独占进程组、父死 watchdog 或原子 cgroup placement 任一不可用时标为 unsupported。真实 host `SIGKILL`
测试必须覆盖 spawn→track 窗口并证明整个 sandbox/process group/cgroup 被收口。

这里的 delegated cgroup 不能由 UID 1000 的应用进程凭空创建。Linux 安装/启动边界必须先由 root-owned
systemd unit 或同等受签名 privileged bootstrap 创建父 subtree，启用并委派 `cpu/memory/pids` controller，固定
owner/mode，再以非 root `docrestore` 身份启动 runtime-host；应用只能在已委派 subtree 内创建 generation
cgroup。bootstrap 必须验证 unified cgroup v2、controller 可用性、`cgroup.subtree_control`、委派目录 owner、
`clone3(CLONE_INTO_CGROUP)`、`memory.peak`、`memory.swap.current` 与 stop 后 `populated=0`，并把结果作为
platform capability，而不是在启动模型后补探测。

当前 WSL rootfs 设计以 UID 1000 直接启动且尚未承诺 systemd/cgroup delegation，因此 **WSL2 支持在 W0 前
未冻结**。W0 必须在真实 `.wsl` 安装形态中选定并交付 root-owned systemd/bootstrap 路径、非交互启动顺序、
委派生命周期与卸载恢复，覆盖 WSL 冷启动/terminate/升级后 controller 仍正确；同时验证 user/mount/PID/
IPC/network namespace、seccomp、只读 mount 和原子 placement。任何一项缺失时只报告
`LOCAL_LLM_PLATFORM_SANDBOX_UNSUPPORTED`，不得把该环境列为“一键部署兼容”，也不得退到裸进程或仅 rlimit。

sampling、stop 和 `max_tokens` 是每个 OpenAI 请求的 correctness 参数，不是伪装成 server argv 的性能项。
它们由 operation semantic profile 显式注入，并同时进入两层指纹、token budget 和 golden contract；请求
缺任一必填参数时在 transport 前失败，不能回退到上游默认。

子进程环境从最小 allowlist 重建：保留必要 locale、临时目录、受审计 loader/线程设置；清除代理、
`LLAMA_*`、Hugging Face token/cache、`PYTHON*`、Conda、`LD_*` 和其他能改变监听、模型来源、插件或动态加载
的变量。内部 HTTP client 显式设置 `NO_PROXY/no_proxy=localhost,127.0.0.1,::1`。不得继承任务请求或用户
shell 提供的环境。

### 5.4 强制模型解析沙箱

固定摘要只证明“拿到的是 catalog 批准的字节”，不能证明 C/C++ GGUF parser 对该输入没有内存安全缺陷。
L1 必须把 sandbox runner 作为 release artifact 和启动硬门，而不是把独立子进程本身称为隔离：

- 使用固定、进入 manifest/SBOM 的 namespace/sandbox helper；隔离 user、mount、PID、IPC 和 network
  namespace，只挂载最小只读 `/proc`，关闭继承 FD，设置 `no_new_privs`、清空 capability，并应用针对固定
  runtime build 的 seccomp/等价 syscall allowlist。目标 Linux 或通过 W0 的 WSL2 缺少其中任一硬门时，本地 LLM 标为
  unsupported，不退到裸进程；
- 只读暴露精确 binary/共享库、当前一个 GGUF 和必要系统 ABI；不暴露 HOME、源码、config、客户输入/
  输出、其他模型或任意宿主目录；
- generation 专属 tmp 和 Unix socket 目录是仅有可写挂载，mode 0700；禁止 core dump，限制 FD、进程数、
  文件大小、CPU/内存预算；L1 必须取得 delegated cgroup v2 的 cpu/memory/pids 控制与可读
  `memory.peak`/`memory.swap.current`，无法建立专属 cgroup 或可靠归因时平台预检失败，不降级为仅 rlimit；
- 创建独立 network namespace，只保留 Unix socket，不具备 DNS、LAN 或公网出口。`llama-server` 固定版本
  必须支持 Unix socket；若不能，L1 build 不合格，不能用共享宿主网络替代；
- `ManagedLocalLLMTransport` 通过受保护 Unix socket 走实际生产 LiteLLM/Refiner 路径。socket mode 和内部
  API key 同时限制同机进程；随机 key 只存在于 generation 目录并在进程清理确认后删除；
- sandbox helper、mount 列表、namespace、rlimit/cgroup、capability、seccomp 和实际 `/proc`/网络证据都进入
  验收包；逃逸测试必须证明模型进程不能 signal/ptrace 宿主 manager 或其他任务，不能枚举宿主 PID、接触
  宿主 IPC、继承非白名单 FD、访问额外文件或建立网络连接。

上游安全建议明确把第三方模型视为不可信并建议隔离运行，因此完整 SHA/GGUF header 检查与 sandbox 是互补
关系，不允许二选一。L1 的 CPU-only 单模型形态也必须显式禁用自动设备/GPU 探测，避免沙箱意外接触 GPU。

沙箱外的安装 verifier 只做**有界 envelope 验证**，不能调用 `llama.cpp` parser、第三方 GGUF loader 或 mmap
tensor payload。L1 使用项目内最小只读 parser，从固定 header 开始逐字段推进，并对 metadata entry 数、key/
string 长度、array 元素与累计字节、递归深度、tensor 数、offset/alignment、整数加乘溢出和文件边界设置
版本化硬上限；未知 type、尾部越界、重叠或无法证明的布局一律拒绝。它同时流式计算完整文件长度与 SHA-256，
但只提取 catalog 契约要求的 architecture/tokenizer/template 摘要。真正完整的 GGUF/tensor 解析只发生在上述
sandbox 中的 `llama-server` 加载阶段；恶意超大 metadata、深层 array、截断、溢出和 tensor offset fixture
必须证明 verifier 有界失败，而不是耗尽 manager 内存或执行 native parser。

UDS 不是绕过现有 Refiner 的理由。L1 钉住的 LiteLLM 版本必须用 generation-owned
`aiohttp.ClientSession(UnixConnector(path=...))` 之类的受测适配器，把固定 dummy authority、内部 key 和
`shared_session` 注入现有 `litellm.acompletion` 调用；session 关闭、connector/path/generation 不匹配时在
发包前失败，绝不回退到默认 TCP transport。该机制的具体库参数随锁定版本进入 golden contract；若所选
LiteLLM 版本不能证明请求走 UDS，则改为项目内受测 OpenAI serializer/response adapter，并继续复用
`BaseLLMRefiner` 的 prompt、egress、保护字段和回退逻辑，不能悄悄开放 loopback port。

Linux pathname Unix socket 的 `sockaddr_un.sun_path` 很短，不能直接把可配置
`tasks-root/local-llm/generations/<generation-id>/llama.sock` 传给 server。manager 先以
`O_PATH|O_DIRECTORY|O_NOFOLLOW` 持有精确 generation 目录；sandbox helper 将该目录 bind mount 到固定
`/run/docrestore-llm`，子进程只看到并绑定 `/run/docrestore-llm/l.sock`。宿主 transport 使用保持打开的
`/proc/self/fd/<dirfd>/l.sock` 连接同一 pathname socket；两侧地址在 UTF-8 编码后都必须小于运行平台探测的
`sun_path` 上限，并由真实 bind/connect contract test 证明。dirfd、session 与 generation 一起关闭；
generation 实体路径逐级拒绝 symlink，唯一允许的间接层是内核把 `/proc/self/fd/<dirfd>` 解析到 manager
仍持有的同一 descriptor。若 `/proc/self/fd` 或 bind mount 方案在目标 Linux/已过 W0 的 WSL2 不成立，平台预检失败关闭，
不得改用 `/tmp` 短链、全局固定 socket、抽象 socket 或 TCP fallback。

### 5.5 Release contract 与 generation 握手

负向全集属于固定 runtime build 的 release qualification，不在每个校准 candidate 上重复制造 timeout 或
overload。clean-root golden contract 对精确 binary/依赖/argv 验证：错误 key、超 context、取消、timeout、
过载的冻结错误；UI、slot/metrics 管理、可写 props、router/model mutation、remote fetch、
tools/agent 等端点没有副作用；只读 `/health`、`/props` 和 token-count 等允许表面不被虚假描述成可关闭。
该 suite 使用独立 contract client，不写生产 circuit breaker/校准指标；用户触发的 full doctor 可以在
service 排他 gate 下重跑它。`/health` 是上游明确公开的加载探针，不对它做 API-key 断言。

单模型 `llama-server` 不保证把 request body 的任意 `model` 当路由错误；L1 不把上游未承诺的拒绝语义作为
build 门。`ManagedLocalLLMTransport` 在 UDS 发包前强制 `request.model == generation alias`，不符时以稳定
generation/model mismatch 拒绝，production golden test 证明请求未到 socket；`/v1/models` 与 completion
response 的 alias 继续作为服务身份交叉验证。

进程存在或 Unix socket 连接成功都不构成 ready。每个 candidate generation 只做有界最小握手：

1. `GET /health` 在上限内从 loading 进入 200；
2. 带内部 API key 调用 `GET /v1/models`，唯一 model alias 与预期一致；
3. 调用固定版本允许的只读 `/props`，核对 build info、总 slots、每槽有效 context、template 和纯文本
   modality；`/props` 原始 model path 不离开 service；
4. 对完整固定 chat body 调用 `POST /v1/chat/completions/input_tokens`，核对 template/BOS/EOS/add-generation-
   prompt 后的整体 token 计数与认证 fixture；该上游扩展端点是 L1 固定 OpenAI 子集的一部分；
5. 核对 manager 的 binary/model/profile/fingerprint 与本次 generation；
6. 使用仓库固定合成输入，经**实际生产 LiteLLM/LocalLLMRefiner + UDS transport**调用
   `POST /v1/chat/completions`，校验响应 schema、model alias、finish reason、token usage、非空 content 和
   受保护事实，不要求逐字等于某个随机输出；
7. 只有全部通过后，candidate 才可在控制事务中成为 committed selection 并发布 endpoint。

健康端点本身不含用户内容。`/v1/models` 或子进程日志可能包含内部模型路径，manager 不向管理 API、Android
或普通日志转发这些原始 payload，只映射稳定身份和错误码。

## 6. 可写目录与两级 staging

```text
cache-root/local-llm/operations/<op-id>/
├── download.part
└── resume.json

models-root/local-llm/
├── .staging/<op-id>/
├── blobs/sha256/<first-two>/<gguf-sha256>/
│   ├── model.gguf
│   ├── blob.json
│   └── COMMITTED
├── artifacts/<logical-artifact-id>.json
└── .trash/<op-id>/
    ├── artifact.json                    # 当前 operation 唯一 logical metadata
    └── blob/                            # 仅在最后一个引用消失时存在

tasks-root/local-llm/
├── registry.sqlite3
├── upload-token.key                       # 0600；不进入 registry/log/API
├── management/
│   └── control.sock                       # 0700 parent / 0600 socket；bootstrap code 仅内存
└── generations/<generation-id>/
    ├── l.sock
    └── api-key

logs-root/local-llm/
└── managed-local-llm.log                # 仅脱敏结构化事件
```

内置 catalog/blocklist/license 位于 immutable prefix 的 `share/docrestore/catalogs/`，不复制到上述可写根。
`config-root` 若保存 UI 展示偏好，也不得保存 catalog 或任何 selection/许可授权事实。

所有目录名都由内部 UUID、固定常量或 64 位小写十六进制 SHA-256 推导；model ID、revision、上传文件名、
URL basename 和用户路径都不参与物理路径拼接。普通 API 永不返回这些路径。

`cache-root` 只承担可续传下载。验证后的内容必须流式复制到 `models-root/local-llm/.staging/<op-id>`，关闭
写句柄后在**模型文件系统内再次从头读取**，验证长度、SHA-256 和有界 GGUF envelope，再执行 file/directory
`fsync`。GGUF 字节是物理 blob；`logical-artifact-id` 则是 canonical logical identity 的 SHA-256，identity 至少
包含 model/revision、blob digest、catalog、quality、license、semantic 与 allocation certification digest。同一 blob 可被多个
逻辑 revision/质量合同安全引用，不能让单份 `artifact.json` 冒充两层身份。

最终只允许在同一模型文件系统内做无覆盖 rename：`.staging` 候选发布到 content-addressed blob 目录，逻辑
metadata 以独立临时文件发布到 `artifacts/`。目标已存在时，必须按完整字节与 canonical metadata 复核后复用；
任何差异都是 invariant failure，不能覆盖。Linux 优先使用 `renameat2(RENAME_NOREPLACE)`；平台不支持时使用
经过竞态测试的 no-replace 等价原语，绝不能用普通 `replace()`。

耐久边界覆盖**两个**目录项：所有新建 parent chain 都逐级 `fsync`；每次 `.staging -> blobs/artifacts` 或
`blobs/artifacts -> .trash` rename 后同时 `fsync` source parent 与 destination parent。递归删除 trash 后还要
`fsync` `.trash` 目录及其 parent，才可释放 cleanup owner/提交终态。任一 `fsync` 结果未知时按 §8.3 精确
重读，不把“目标看得见”当作掉电耐久证明。

两次摘要不是重复浪费：第一次证明网络临时文件完整，第二次证明跨文件系统复制后的发布候选完整。门禁必须
用真实不同 `st_dev` 的 cache/models roots 覆盖该路径，防止测试环境恰好同盘而把错误假设带入产品。

## 7. Catalog、身份与 registry

### 7.1 L1 release 内置 catalog

**ADR-MLLM-001（L1 已选）**：L1 不实现远程 catalog、JCS/Ed25519 单签名链、在线撤销或密钥轮换。catalog、
许可文本与 release blocklist 都是 immutable release artifact，受现有安装包签名、release manifest、SBOM 和
`verify-install` 共同保护。这样把模型字节下载与“谁有权改变允许模型集合”分开：用户可单独下载 GGUF，
但只有安装新的已验证 DocRestore release 才能新增/删除 catalog 条目或改变 blocklist。

内置文件固定为 `share/docrestore/catalogs/managed-local-llm-v1.json`；release manifest 记录其精确路径、长度与
SHA-256。parser 在使用前先验证 manifest，再用有界 strict UTF-8 JSON schema 拒绝重复 member、BOM、非法
Unicode、schema 外字段、float/NaN/Infinity 以及超限的 depth/entry/string/integer；公共 raw parser 的预算、
计数和首次拒绝遵循 §17.2，schema 外字段仍由 typed schema 拒绝。`catalog_digest` 是该文件精确 bytes 的
SHA-256，不另包自定义签名 envelope。顶层最小字段为：

| 字段 | 契约 |
|---|---|
| `schema_version` | catalog root 当前为精确 JSON integer `1`；root-local 版本身份、严格类型和未知版本拒绝遵循 §17.1 |
| `release_id` | 必须与当前 verified release manifest 相同 |
| `runtime_protocol` | 必须等于本 release 支持的 `managed-local-llm-openai-v1` |
| `quality_contract` | 完整任务语料、阈值与报告的 ID/digest |
| `models` | 用户可见的合格模型条目；不含 internal smoke artifact |
| `blocked_targets` | 本 release 禁止新安装/启动或只告警的 digest 集合；空数组也必须存在 |

每个模型条目至少包含稳定 model ID、immutable revision、GGUF SHA-256/精确字节数/量化、固定 HTTPS 来源与
redirect host、许可 ID/内置文本 digest/商用与再分发审计版本、支持 CPU feature、最低/建议 RAM 和磁盘、
semantic profile、`semantic_certification` 与有限 `allocation_certifications`。两层认证职责固定分开：

- `semantic_certification` 精确绑定模型/runtime build、OpenAI contract、template/tokenizer/sampling/token-budget、
  mandatory operation set、版本化 corpus 与完整质量报告；它在参考 allocation 上覆盖完整语义矩阵；
- 每个 `allocation_certification` 固定 candidate/family/priority、threads、batch threads、batch/ubatch、slots、
  CPU class、资源/性能硬门和测量 suite，并在 advertised concurrency 下通过资源、延迟、错误率、结构 sentinel
  与 token-boundary 子集；它不重复整套语义 corpus；
- 若 allocation 改变导致任何保护字段、结构或基准输出超出 semantic contract，整个 tuple 失效并触发完整
  语义再认证，不能把差异归为“性能波动”。用户校准不得合成列表外数值。每个可晋级 family 至少有一个
  `slots=1` anchor，否则该模型条目无效。

复合摘要统一使用 §17.3 的 versioned domain-separated envelope；canonical JSON 只用于确定性身份，不承担
网络签名职责。object key、integer/string、UTF-8 与 escape 规则均由该节冻结；array 默认是保留原序的
sequence，只有对应 root descriptor 明确登记的 set slot 才按冻结 composite key 验证严格顺序与唯一性。
实现不得全局排序 array、自行拼摘要字符串或从语言默认 serializer 反推 golden vector：

- `runtime_build_digest` 固定 upstream commit/release、binary digest、target triple、build flags、required CPU
  features、ELF interpreter、动态依赖闭包、sandbox helper/profile、runtime protocol 与 transport contract；
- `semantic_certification_digest` 固定 model/revision/blob、runtime build、template/tokenizer/special-token、
  semantic/sampling/token-budget/operation set、corpus 与完整质量报告；
- `allocation_certification_digest` 固定 semantic digest、CPU class、candidate tuple、资源/性能门与 suite/report；
- `logical_artifact_id` 固定 model/revision、blob、catalog/quality/license、semantic digest 与允许的 allocation
  digest 集合；它不含路径、下载 URL、安装时间或本机 eligibility。

`blocked_targets[]` 只允许 `{kind,digest,reason_code,action}`；`kind` 固定为
`blob_digest | logical_artifact_id | semantic_certification_digest | allocation_certification_digest |
runtime_build_digest`，`action` 固定为 `block_new_install | block_start | warn`。runtime-host 在开放任务准入前
把当前 verified release 的 catalog/blocklist digest 提交为 policy epoch；若 `block_start` 命中 committed
selection，先保持 task gate closed、停净旧 generation，再开放修复 UI，绝不自动切云。普通用户显式安装旧版
软件属于 release anti-rollback/发行策略问题，L1 不以自定义在线协议伪装已经解决。

release 升级后，已安装 artifact 只有在新 catalog 仍含**完全相同 logical identity**且未被 block 时才能继续
启动；条目消失或 semantic/allocation/runtime identity 改变都使 selection 不可准入，并在 startup task gate
仍关闭时停净旧 generation。物理 blob/artifact 可保留供审计或后续受信 release 恢复，但不得因“以前装过”
绕过当前 release policy，也不自动删除用户已下载的字节。L1 没有后台 retention/quota owner；更新、release
升级、selection 变化或磁盘水位都不能隐式删除已安装 revision，空间回收只能来自用户显式发起的 delete。

用户确认模型和精确许可 digest 后，`install/update` 才能访问内置条目的 artifact 来源。catalog 不能包含
post-install script、动态 Python、`trust_remote_code` 或运行时插件。远程 catalog、即时撤销和目录密钥轮换
属于 L2 新安全子系统；进入实现前必须单独 ADR，并优先采用 [TUF 规范](https://github.com/theupdateframework/specification/blob/master/tuf-spec.md)
提供的角色、threshold、root rotation、rollback/freeze 防护，而不是恢复本文已删除的单签名链。

### 7.2 模型 eligibility

普通 `GET catalog` 返回所有 catalog 条目及本机 eligibility，但 UI 只允许安装 `eligible=true` 的模型。
eligibility 至少检查：

- release/runtime 协议、架构和 CPU feature；
- 当前 binary/build/dependency/OpenAI contract 与 semantic certification 及至少一个 allocation certification 精确匹配；
- 安装需要的模型目录可用空间，以及下载 scratch 的独立空间；
- 总 RAM、启动安全余量和 catalog 最低值；可用 RAM 属启动时动态检查，不写入硬件 identity；
- 许可审计允许当前产品使用方式；
- 当前质量 contract 与该模型报告完全匹配；
- 当前 verified release blocklist 没有对 blob/logical artifact/semantic/allocation/runtime build 的阻断动作。

`license_accepted` 是与 eligibility 分开的动作前置条件：用户必须能先选择 eligible 模型、阅读许可，再在
install/import 请求中接受精确 digest；未接受时返回 `LOCAL_LLM_LICENSE_REQUIRED`，不能因为接受记录尚未
存在就把条目从选择页隐藏。没有 eligible 模型是合法结果，不启用隐藏小模型或自动降低 context。普通任务
UI 显示“使用云端 LLM”与“关闭 LLM refine”两个显式动作；严格本地 profile 只显示 `no_refine` 或保持阻塞。

### 7.3 唯一控制 registry

控制 registry 位于 `tasks-root/local-llm/registry.sqlite3`，由 runtime-host 单实例 owner 写入。SQLite 固定
`foreign_keys=ON`、`journal_mode=WAL`、`synchronous=FULL`；schema migration、`quick_check` 或目录实体检查
失败时，管理 mutation 和托管任务准入失败关闭。不得在 `config-root`、主任务 DB 或单独 JSON 中复制一份
“当前实际模型”作为恢复依据。

L1 最小表如下；列名是设计契约，落地前可在不改变语义的前提下统一命名风格：

| 表 | 关键字段与不变量 |
|---|---|
| `llm_control` | singleton、schema/control epoch、verified release/catalog/blocklist digest 与 policy epoch、control state、committed artifact/calibration/fingerprint、active generation、transition op、selection revision、desired service state、last error；实际选择唯一事实源 |
| `llm_blob` | GGUF digest/size/content-derived relative ID、`ready/invalid/deleting`、verified time；物理字节的唯一事实源 |
| `llm_artifact` | logical artifact ID、model/revision/catalog/quality/license/semantic/allocation identity、blob digest FK、`ready/invalid/deleting` 与 verified time；不存在 downloading 状态 |
| `llm_operation` | op kind/state/phase、目标 identity、进度、pause/cancel flag、owner instance/attempt/heartbeat、稳定 error、retryable 与时间；不覆盖幂等请求历史 |
| `llm_idempotency_request` | client scope + key、HTTP method/target/action、canonical request digest、parent/result operation 与 response digest；每次 create/action 各一行，唯一键不可覆盖 |
| `llm_upload_attempt` | import operation、单调 attempt revision、创建 ledger FK、token digest、`issued/consuming/consumed/invalid`、期限/Content-Length/时间；同一 import 最多一个 issued/consuming |
| `llm_owned_resource` | operation/generation 对 cache scratch、network producer、model staging、trash、generation cgroup/handle、runtime dir/UDS/API-key、dirfd/transport session/drain obligation、process group 的 cleanup ownership；terminal operation 和 stopped generation 不得有未 released 行 |
| `llm_lease` | model/service/egress 资源的 shared/exclusive 长租约，owner 只允许 operation 或 task；不能仅凭 TTL 抢占 |
| `llm_generation` | 单次进程 incarnation、sequence、owner instance、artifact/calibration/fingerprint、slots、状态、task-admission-open、request-acceptance-open、ownership-unresolved、时间和错误 |
| `llm_calibration` | hardware/model/runtime/semantic/suite identity、selector version/digest、allocation certification/candidate ID、版本化 canonical allocation snapshot（threads/batch threads/batch/ubatch/slots/cpuset 与内存预算）及 digest、`staged/confirmed/invalid`、独立脱敏 metrics 与确认时间 |
| `llm_license_acceptance` | model ID、license digest、catalog digest、接受时间与 UI 文本版本；license digest 改变后必须重新确认 |
| `llm_release_policy` | 当前 verified release ID、catalog/blocklist digest、manifest digest、应用时间；只由本地 release 验证推进，不接受网络 payload |

进程的 kill 权威仍是现有 `runtime-host.processes.json` 中的精确 pid/starttime/pgid/sid/uid 指纹与 watchdog。
`llm_owned_resource.process_group` 只关联 cleanup duty 和诊断，不能复制裸 PID 后绕开 `ProcessSupervisor` 发信号。

### 7.4 四条持久化不变量

1. **先取得 cleanup ownership，再等待异步结果**：创建目录、开始网络、spawn、rename-to-trash 或提交
   future 之前，先在同一 operation intent 下登记 owner；
2. **先物理清理并确认，再摘 owner**：cancel、timeout、异常或进程终止都不能只改 DB 状态；
3. **终态意味着无遗留义务**：operation 进入 `succeeded/failed/cancelled` 前，所有资源必须 released、物理
   blob/artifact 已成为 registry 的耐久 root，或运行资源已在控制事务中转给 committed generation；
   generation 进入 `stopped` 前，process/drain/session/dirfd/UDS/key/runtime dir/cgroup 必须全部物理收口且 owner
   released。任何清理结果未确认时，operation 保持非终态 `cleanup_required`；generation/control 锁存
   `failed + ownership_unresolved`，保留 owner 和 service 排他锁，禁止任何新 spawn，直到定向恢复成功。
4. **安全策略在提交点重验**：operation 保存创建时 verified release policy epoch，但预检不构成授权。
   blob/artifact ready commit、calibration confirm 和 `commit_and_publish_generation` 必须在同一 registry 事务
   重读当前 release catalog/blocklist、license/quality/semantic/allocation/runtime target；epoch 改变则按最新
   状态重算，任一 block/stale/mismatch 都拒绝提交。已经发布但未入 registry 的文件仍由 operation intent
   清理/隔离；provisional process 必须停净，不能因下载或 spawn 已付成本而越过新 release policy。

前 3 条把现有 runtime 和 Android probe 已经反复暴露的异步所有权经验提升为跨模块契约，第 4 条关闭
precheck→publish/spawn 的 release-policy TOCTOU，避免再用
`try/finally` 外观掩盖尚未完成的物理清理。

### 7.5 两层推理身份与 cache v2

单一 fingerprint 不能既表示整个 task/readiness，又包含某个具体 operation。L1 固定两层：

`inference_identity_fingerprint` 是下面规范对象按 §17.3 计算的 domain-separated composite digest，供 task
resolved snapshot、generation、readiness 和 task-level lease 共用；对应业务 root 必须在后续 descriptor 中
登记 payload 字段与独立 versioned domain，登记前不得用裸 SHA-256 或临时 domain 生成身份：

- model ID、immutable revision、GGUF digest、catalog 和 quality contract digest；
- runtime build/binary digest、OpenAI contract、chat template/stop-token digest；
- runtime 级 context 与显式 sampling：temperature、top-p/top-k/min-p、seed、repeat 参数、sampler order、stop；
- semantic profile、confirmed allocation profile digest、并发 slots 和 `certified_operation_set_digest`。

上述 composite business payload 不能直接承载 host float。后续业务 descriptor 必须为每个 fractional sampling
值登记无损、canonical-safe 的 typed 表示及其到最终 OpenAI JSON number token 的唯一映射；在该映射登记前
不得生成 identity。它可以绑定 transport 冻结的 ASCII number token 或等价的整数结构，但不能静默 normalize
或 round、恢复历史 `*_millionths` 假定，或把任意用户 message/stop/prompt 原文塞进 NFC-only canonical string；
这些正文由下述最终 wire bytes commitment 保真。

任务实际启用/关闭哪些 refine 阶段属于 resolved operation policy，不进入可由多个任务共享的 generation
identity；具体 operation、prompt 和请求 body 通过下层指纹/cache key 区分。`operation_fingerprint` 也使用
§17.3 composite digest；其 closed typed payload 精确覆盖 inference identity、operation kind、prompt/template
digest、最大输入/输出预算与 resolved operation context，不使用 `a | b | c` 字符串拼接。operation kind 覆盖
segment、slide、gap、final、code refine/rewrite/repair/audit；context 覆盖 chunk 协议版本、retry-hint schema、
slide mode 和结构化输出约束等稳定配置。它表示 operation 的版本化算法，不用一个 schema 名代替某次请求里
的实际 hint/title/page/chunk 上下文；完整 payload root/domain 仍由后续业务 descriptor 登记。

随机 socket path、API key、PID、绝对路径、generation ID 和瞬时可用 RAM 不进入稳定 identity。每个 task 另保存
ephemeral generation ID 供运行诊断，但 resume/retry 按 inference identity 匹配。

transport 先按选定的 OpenAI contract 把完整 request object 序列化为将要实际发送的 immutable UTF-8 JSON
entity bytes `B`，再在发包前按 §17.3 的 exact-bytes SHA-256 计算 `H(B)`；socket 写入必须复用同一份 `B`，
不能在摘要后重新序列化。request-body 独立 versioned domain 的 closed canonical-safe payload 至少绑定
`H(B)`，且承载它的 member 必须具有 nominal `exact-bytes-digest` 类型；由此得到
`canonical_request_body_digest`。精确 member/route/serialization contract 留给后续业务 descriptor，原始
request object 本身绝不作为该 composite payload。`B` 必须包含实际
system/user messages（包括具体 retry hint、title、page、chunk index/total 和输入）、model alias、sampling/
stop、`max_tokens` 与所有实际进入 HTTP body 的字段；API key、socket/path 和 header trace ID 位于 body 外，
若任一 metadata 实际进入 body，其 bytes 也不得以“非语义”为由从摘要中删除。OpenAI wire JSON 不是 D0
公共机器契约：选定上游 contract 允许的有限 float sampling 与非 NFC message scalar sequence 必须逐 byte
保真，因此 request object 不进入 §17.2 或 canonical v1，不 normalize、定点改写或 stringify 后再摘要。不同
serializer 即使产生语义等价 JSON，只要最终 wire bytes 不同就得到不同 identity；这只造成安全的 cache miss，
不能让不同出站请求误命中。

managed cache v2 目录为 `{output_dir}/.llm_cache/v2/<inference-identity>/`；key 是 §17.3 composite digest，其
closed typed payload 由 `schema`、`inference_identity`、`operation_fingerprint` 与
`canonical_request_body_digest` 四个具名 member 组成，不接受连接字符串。cache payload 同时保存 schema、
两层 fingerprint、request body/input/output digest、operation、结构化结果和截断标记；具体 retry hint 不同
自然得到不同 key。仅非截断、保护字段校验成功的结果可提交。inference identity、operation fingerprint、
request-body commitment 与 cache key 四个 composite payload 必须分别拥有独立 versioned domain；request-body
payload 内的 exact-bytes digest 负责绑定出站内容，外层 domain 负责绑定用途/version，两层不得省略或互相冒充。
精确 root/domain 登记不属于公共算法小节，必须由后续业务 descriptor 完成；cache key 不得复用 request-body
domain，§17.3 也不用示意公式替四者猜完整 payload 或 domain literal。
这里的目录段 `v2` 是 cache layout 名称，payload 的 `schema` 是 cache 内部格式/key 成员；二者都不是
§17.1 的 `root_name` 或 `schema_version`，也不登记 contract document root。未来若把 cache payload 提升为
公共 contract root，必须用新 `root_name` 从 `schema_version=1` 开始登记，不能从目录名推断版本。
写入使用 operation-unique `O_EXCL` 临时文件、file `fsync`、no-replace/atomic rename 与 directory `fsync`，
不复用当前固定 `.tmp` 文件名。旧 cache v1 对 managed mode 永远 miss，可由用户后续显式清理，不猜测迁移。

## 8. 状态机、幂等与恢复

### 8.1 状态分层

| 层 | 状态 | 说明 |
|---|---|---|
| blob/artifact | `ready / invalid / deleting` | 分别描述物理 GGUF 与逻辑认证身份；catalog 有条目但没有 artifact row 时派生为 `absent` |
| operation | `pending / running / paused / succeeded / failed / cancelled` | `phase` 表示 download、verify、commit、drain、cleanup 等细阶段；`cancel_requested` 独立持久化 |
| control | `stable / starting / switching / calibrating / stopping / failed` | 保护 selection 与 generation 的全局变更；不是进程健康布尔值 |
| generation | `provisioning / validating / ready / draining / stopping / stopped / failed` | task admission 与 request acceptance 是两个 gate；已有 task lease 在 draining 时仍可请求 |
| calibration | `staged / confirmed / invalid` | 只有用户确认的 profile 可用于 committed selection |
| owned resource | `owned / releasing / released` | 证明物理清理责任，不等同于 lease |
| lease | `reserved / active / released` | task 跨 registry/主 DB 准入先 reservation 后绑定；operation 长租约直接 active；单次 request permit 只在 generation 内存 gate 管理 |

UI 的“下载中”“校验中”是 `operation.kind + phase` 的投影，不把 artifact 同时写成 downloading/verifying。
同理，`service ready` 必须由 generation 精确握手派生；control stable 不能单独证明服务可调用。

对外 `service.state` 不是第六套持久状态，而是固定投影：无 active generation 为 `stopped`，control
`starting` 或 generation `provisioning/validating` 为 `starting`，generation `ready` 且两 gate 一致为 `ready`，
generation `draining/stopping` 或 control `switching/stopping` 为 `stopping`，其余不变量/启动/回收失败为
`failed`。L1 不定义独立 `degraded` 状态；仍可安全服务的资源压力或历史重启只进入结构化 `warnings[]`，
任何影响身份、能力、资源硬门或请求安全的情况都必须离开 `ready` 并失败关闭。

### 8.2 幂等创建与冲突

所有 `POST` mutation 要求 `Idempotency-Key`。`llm_idempotency_request` 的唯一键为
`(client_scope, idempotency_key)`，operation 创建和同一 operation 上的每次 pause/resume/cancel/confirm 都追加
独立 ledger row，不能覆盖最初创建 key：

- 同 key、同 canonical request digest 返回原 operation，不创建第二个 worker；
- 同 key、不同 digest 返回 `LOCAL_LLM_IDEMPOTENCY_MISMATCH`；
- operation row、幂等 ledger、所需长租约和最初 owned-resource intent 在 API 事务中先落盘，之后才调度 worker；
- worker 用 `owner_instance_id + attempt` CAS 认领，旧实例的 running row 不得被新实例直接写成成功。

`PUT import content` 不靠服务端保存大 request body 来重放。runtime 首次开放 management app 前以原子
no-replace + file/parent fsync 创建独立 256-bit `upload-token.key`（0600，不挂入 sandbox）；token 规范为
`base64url(HMAC-SHA256(key, domain || import_id || attempt_revision || creation_ledger_digest))`。因此相同幂等
POST 即使首次响应丢失或跨重启，也能从 ledger/attempt row 重构**同一** opaque token，无需在 DB 保存明文；
key 丢失/损坏会使未消费 attempt 全部 invalid并要求本机 repair，不能换 key 后误接旧 body。

创建 import 或幂等 `new_upload_attempt` 在同一事务追加 `llm_upload_attempt`，同一 import 最多一个
issued/consuming；不同 key 的并发 action 由 revision CAS 决胜。PUT 必须带 `X-Upload-Attempt`、精确
`Content-Length` 和 catalog 预期 blob digest，常量时间校验 token digest后，把 attempt 从 issued CAS 为
consuming 才读 body。断线/失败会关闭/fsync scratch并永久置 invalid；成功 close/fsync 后置 consumed并进入
verify。相同 POST key 永远重放原 token/operation response，即使 token 已 consumed；客户端随后按 operation
状态处理，PUT 重放仍稳定 409。`X-Upload-Attempt`、派生 key/token/digest 均按 bearer secret 处理，禁止日志、
API error 和 doctor bundle；key/token 不进 registry，只有 token digest 可进入 `llm_upload_attempt`。新 attempt
从零上传，绝不边消费第二个 body边猜是否相同。

冲突矩阵：

| operation | 模型网络 egress | 可与 active managed task lease 并行 | 额外排他资源 |
|---|---|---:|---|
| 在线 `install` / `update` | artifact | 是，受 I/O 限速 | egress policy lease + artifact lock |
| 离线 `import` | 无 | 是，受 I/O 限速 | 同 artifact lock |
| `verify` 当前 artifact | 无 | 否 | service gate |
| `calibrate` | 无 | 否 | service gate + 全部 DocRestore processing idle gate |
| `switch` / `rollback` / `clear` / `delete` 相关 revision | 无 | 否 | service gate；当前选择只能先 clear/switch |
| `start` / `stop` / `restart` / `doctor` | 无 | 否 | service gate；doctor 不联网 |

同一 artifact 的安装/复核/删除互斥；全局最多一个 service 排他 operation。任何模型网络 egress operation
都与 active `local_only` policy lease 冲突，即使它不影响当前 service；发生冲突时不自动取消任一方，API
返回稳定错误，UI 让用户暂停/取消下载或等待任务完成。service gate 只阻止 managed generation lease。

DocRestore release 更新不是本管理 API 的 operation。runtime-host 每次启动都先验证 immutable manifest，
再把新的 release catalog/blocklist 写成 policy epoch；若它阻断 current selection，则在 task gate 尚未开放时
完成停机/失效收敛。manifest/catalog 验证失败时只开放修复状态，不能沿用 registry 中旧 policy 绕过新
release，也不会为取得 catalog 发生网络访问。

校准为避免 OCR/cloud/external/no-refine 任务污染测量，不复用本地 LLM registry 的“看一眼”标志。TaskManager
拥有单一 `ProcessingAdmissionGate`：每次 task 创建、内部创建、retry、resume 或恢复调度，都必须先在线性化
锁内取得 shared active token，才解析/持久化 resolved snapshot，并持有到 Pipeline cleanup 结束。校准关闭
gate 并取得 exclusive token；先取得 shared 的任务使校准等待，先取得 exclusive 的校准使 API 在**没有写入
task/snapshot**时返回 `LOCAL_LLM_CALIBRATION_IN_PROGRESS`，内部恢复则等待 gate 重开。排空超时不启动候选，
重开 admission。host crash 后 gate 默认关闭，先收口中断的 calibration/process，再重建任务 shared token。
宿主外部负载无法强制停止，finalist 重复测量离散度超门时明确报告环境不稳定，不保存 confirmed profile。

### 8.3 取消点和未知结果

取消不是“把 asyncio task 标成 cancelled”而是持久 operation：

- install 在 final no-replace publish 前可取消；publish 后收敛为 installed/succeeded，并报告取消太晚；
- switch 在旧 generation 开始 `stopping` 前可取消；即使 task admission 已关闭，也先原子重开它再终止
  operation。TERM 开始后必须完成候选提交或旧选择回滚；已有 task/request 从不因取消边界被主动杀死；
- delete 在 rename-to-trash 前可取消；之后必须完成受管 trash 清理；
- calibration 可在候选间取消；当前 candidate 必须完全停止并恢复原 committed profile 后才进入 cancelled。

下载暂停有单独线性化点。API 先持久化 `pause_requested`，worker 停止读取 HTTP body、取消 network producer
并 **await 其真实 close**，随后 close/fsync `download.part` 和 `resume.json`，再 `fsync` cache operation 目录；
只有这些步骤都确认后，单个事务才把 operation 写成 `paused` 并释放 egress lease，同时保留 scratch owner 和
artifact lock。取消/close/fsync 结果未知时仍是非 paused，继续占 egress lease并返回稳定 pause failure，避免
网络流量与 `local_only` task 并行。resume 先重新取得 egress lease，再复核 validator、已保存长度和前缀，
最后创建新的 network producer；不能先发网络请求再宣称取得策略租约。

SQLite future timeout/cancel 不能证明事务未提交；`rename/fsync` 抛错也可能使调用方不知道物理终态。关键
commit 全部携带 operation ID 和 selection revision。遇到未知结果时先让 DB worker/connection 收口，再用
新读事务检查 durable commit point；文件步骤则通过 dirfd 对 source/target/commit marker 精确重读。禁止在
不确定状态下盲目执行反向 rename、删除候选或重复提交。

### 8.4 重启恢复策略

startup 在开放管理 mutation 和托管任务前执行：

1. 取得 runtime-host 单实例 lease；TaskManager processing gate 初始保持关闭，按 production process registry
   定向清理旧受管组并确认；
2. 打开 control registry、迁移、`quick_check`，校验 control/artifact/generation/owner/lease 外键与不变量；
3. 释放旧 instance 的 task/operation lease 前，先完成对应任务恢复和物理 process cleanup；不能仅看 heartbeat TTL；
4. 对非终态 operation 按 kind/phase reconcile；
5. calibration operation/process 尚未收口时保持 processing gate 关闭；收口后才恢复任务重建/准入；
6. 根据 committed selection 与 desired service state 启动一个新 generation，旧 socket/key/PID 一律不复用；
7. 只有 control、service 和 processing gate 状态收敛后才开放任务，主 UI/readiness 可更早以 repair 状态启动。

恢复动作固定如下：

| 中断类型 | 重启行为 |
|---|---|
| 网络下载 | host 重启已使 producer/FD 消失；重验 part 与 resume 的最后已 fsync/hashed 前缀，不可证明则丢弃或截到已证明边界，再转 `paused` 和释放 egress；不自动联网，用户点击继续后才重新取得 egress |
| 已下载、尚未 publish 的本地 verify/copy | 可自动完成纯本地复核或清理，不访问网络 |
| blob/metadata publish 后、registry commit 前 | 由匹配 operation intent 精确重验两层实体，再补登 blob/artifact；无 intent 的陌生 final 隔离，不自动 adopt |
| calibration | 停净 candidate，恢复 committed profile，标 operation interrupted；不自动重跑 benchmark |
| switch 在 selection commit 前 | 清候选并启动旧 committed selection |
| switch 在 selection commit 后 | 新 selection 是事实源，启动同身份新 generation；不因 operation row 滞后回滚 |
| delete 已 rename-to-trash | 保持 owner 并继续本地清理；真正删除完成前不把 operation 标终态 |

## 9. 核心用户操作

### 9.1 用户触发安装或更新

`update` 只是选择 catalog 中新的 immutable revision，并复用 install 事务；它不会自动激活：

1. API 持久化 operation、请求 digest、logical artifact/blob identity、license acceptance、互斥 lock 和
   cache/models staging owned-resource intent；
2. 预检 runtime compatibility、CPU、RAM、两个根的独立可用空间和来源策略；
3. 在 cache scratch 流式下载。续传只接受匹配的 ETag/Last-Modified、206 和精确 Content-Range；validator
   变化、服务器忽略 range 或临时文件布局不可证明线性前缀时从零开始；
4. close 后从头读取 cache 文件，验证精确长度、SHA-256 和有界 GGUF envelope；
5. 流式复制到 models-root `.staging`，close 后再次完整验证，写 canonical `blob.json` 与 `COMMITTED`，依次
   file/directory fsync；另生成绑定完整 logical identity 的 canonical artifact metadata 临时文件并 fsync；
6. operation 进入 `commit_pending`：先 no-replace 发布/复用 content-addressed blob，再 no-replace 发布/复用
   `artifacts/<logical-artifact-id>.json`；每次 rename 后都 fsync source 与 destination parent，目标已存在则
   完整复核而不覆盖；
7. 单个 registry 事务先按当前 verified release policy epoch 重验 blob/logical/semantic/allocation/runtime、
   许可、质量和 blocklist，再插入/复用 `llm_blob.ready` 与 `llm_artifact.ready`，校验逻辑 row 精确引用 blob，
   并把两个已发布对象从 operation cleanup intent 转成耐久 registry roots；命中 block/stale/mismatch 时不登记
   ready，已发布实体继续由 intent 清理/隔离；崩溃恢复也只能按匹配 intent 与当前 release policy 补登；
8. 清理 cache scratch 和残余 staging，逐级 fsync；owned resource 全部 released 后 operation 才 succeeded。

每次 generation spawn 前仍使用 models-root dirfd 与 `openat2`/受证等价约束打开精确 GGUF：拒绝 symlink、
magic link、跨根解析和非常规文件，复核 link count、owner、mode、size，并在**同一只读 FD**上重新完整计算
SHA-256。hash 前后 `fstat` 的 device/inode/size/ctime 必须一致；该 FD 保持打开并作为唯一 allowlisted inherited
FD 交给 sandbox helper，再通过 fd-based bind/open-tree 机制只读挂到 sandbox 固定模型路径。helper、server
不得按 models-root pathname 重新打开模型；目标内核/文件系统无法证明“已验证 FD → 实际加载 inode”一致时，
平台 unsupported。这样既避免 hash 后换文件的 TOCTOU，也不把安装时的 `ready` 当成永久信任；启动复核失败
会原子置 blob 及其引用 artifact invalid 并拒绝服务。

URL 只能来自当前 verified release 的内置 catalog。每个 redirect hop 均要求 HTTPS、catalog 允许 host、公共目标地址与证书
验证；跨 host 不转发认证信息，不接受用户 query/header。下载器不调用上游能隐式解析 revision、执行代码
或补拉额外文件的 SDK。

### 9.2 L1 单 GGUF 匹配导入

浏览器/Launcher 不能把用户任意绝对路径传给 Linux runtime。管理 API 先创建 import operation，再通过
generation 无关的 `PUT content` 将单个文件流式写入 cache scratch；要求精确 Content-Length、请求上限和
客户端可见进度。本地连接中断后可由用户从零重传，L1 不为本机导入实现分块续传协议。

导入仍必须选择**当前 verified release 内置 catalog**中的精确 model/revision，并通过相同双重校验、内置
许可文本确认和 publish 流程。它只解决“模型大文件通过 U 盘/本机文件传入”，不携带或更新 catalog、许可、
质量报告、runtime 或信任根，因此不是完整离线安装 bundle；接收方 release 没有该精确条目时必须拒绝。
开发 doctor 可有独立 smoke manifest，但 production management API 不接受 catalog 外 artifact。可跨 release
分发的签名离线 catalog/license/model bundle 属 L2 TUF/发行设计，不得用 L1 单文件上传名义绕过。

### 9.3 用户触发性能校准

校准只改变 allocation，不改变 correctness。以下值由 catalog semantic profile 固定，不能成为机器性能
旋钮：chat template、context per slot、sampling、max input/output token budget、段长策略、final-refine
开关/分块、KV 类型和 prompt cache/context-shift 语义。

可校准值只包括 allocation certification 中逐项列出的 generation threads、batch threads、parallel slots 和
batch/ubatch tuple。selector 根据 effective cpuset/cgroup/WSL quota、物理/逻辑拓扑、MemAvailable、cgroup
memory limit 和为 OCR/API/OS 保留的预算**过滤与排序这些有限 tuple**；不能用宿主可见 CPU 数替代实际
配额，也不能按比例算出 catalog 从未认证的新数值。

为避免全笛卡尔爆炸，L1 固定三阶段：

1. 从预认证 `slots=1` anchor 按有效物理核预算的 1/2、2/3、1 倍三个 bucket 分层取样；每 bucket 最多取 2，
   总候选不超过 6；
2. 取前 2 个 allocation family 的预认证 slots/batch 变体，经 RAM/context 过滤后最多测试 12 个；实际 tuple、
   排序、截断和剪枝原因必须留证；
3. 取 1–2 个 finalist，每个至少 3 次独立 server start，运行短段、长段、final、单槽与该 finalist 的
   推荐并发槽合成 E2E；若推荐值就是 1 则不虚构 3 槽测试。

stage 1 的整数算法也属于契约：effective physical cores 是 effective cpuset 中去重的 physical-core ID 数，
再取 cgroup `cpu.max` quota/period 的 floor 上限并扣除 calibration snapshot 中固定的 OCR/API/OS reserve，结果
小于 1 时没有可校准预算；拓扑或 quota 无法证明时也不校准。ratio `n/d` 的 target threads 用精确有理数
`max(1, floor(budget*n/d + 1/2))` 做正数 half-up。每个 bucket 按
`abs(tuple.threads-target)`、catalog priority 升序、`memory_headroom_bytes` 降序、candidate ID 字典序排序，
其中 headroom 精确等于 `effective_memory_budget_bytes - tuple.certified_peak_bytes`；缺 peak 或负 headroom 的
tuple 在排序前淘汰。按 1/2→2/3→1 的 bucket 顺序取前 2 并以 candidate ID 首次出现去重。该 fixture、拓扑/
quota 边界、缺测剪枝与结果列表进入 selector golden，不能用“约”或实现自选舍入。

校准 operation 设总候选数、单候选和总墙钟硬上限。`llama-bench` 只能作粗筛；最终选择必须走实际
`llama-server`、UDS transport、LiteLLM 与 Refiner 请求路径。每次 start 分开记录
`preflight_verify_ms`（打开/完整 hash/复核同一 FD）、`spawn_to_ready_ms`（sandbox spawn 到握手）和
`verified_start_ms`（两者之和），以及 TTFT、端到端 P50/P95、token/s、task throughput、错误/截断率、
PSS/USS、cgroup memory peak、swap、major faults、FD 与进程数。mmap 下不把 RSS 当独占内存。

启动前完整 hash 本身会读取 GGUF 并影响主机 page cache，因此产品内校准只能把新进程称为
`process-cold`，并把 hash 后的加载阶段标为 `page-cache-state=uncontrolled`；不得把它宣传成 page-cache-cold。
`page-cache-warm` 只有在连续 start 且证据明确时才能作为描述性标签。真正 cold-cache 数据只能由隔离认证
harness 在重启或受控清缓存后采集，必须记录方法和权限，并与用户校准报告分栏，不能混入同一 P50/P95。

L1 只发布一个选择目标 `balanced-v1`，避免 UI 标签没有数学语义。每阶段先应用 allocation certification 的硬门：
sentinel/结构正确、零截断/解析/请求错误、零 OOM、verified-start/spawn-to-ready/TTFT/P95 不超上限、PSS/USS/cgroup peak、major
fault、FD/进程数和 `memory.swap.current` 增量不超上限。swap 优先按 candidate cgroup 在测量窗口的 delta
归因；专属 cgroup、`memory.peak` 或 swap accounting 任一不可用时该机器不支持 L1 校准/生产 profile，不能
把宿主总 swap 或抽样 RSS 猜成 candidate 指标。PSS/USS 仍从受管进程组所有 descendant 的 `smaps` 采样，
用于解释 mmap 共享页；资源 hard limit 与 selector memory tie-break 以 cgroup 指标为权威。

通过硬门后，stage 1/2 以合成 E2E task throughput 排名并保留前述 family 数；finalist 的
`balanced-v1` 仍以**最大化合成端到端 task throughput**为唯一主目标，同时满足所有延迟与资源硬门。相对
差异不超过 selector 固定的 3% 视为 tie，依次选择较低 cgroup memory peak、较低 P95、较少 threads、较少
slots、最后 candidate ID 字典序较小者。日后若增加 `low-latency`，必须另有 release-fixed 目标/硬门和 selector
version，不能只换显示名称。

每个 finalist 的每次独立 start 对每个串行 workload 先丢弃 1 次 warm-up，再至少记录 10 次 measured run；
并发 workload 每次 start 至少记录 5 个完整 batch，因此三次 start 至少产生 30 个串行样本与 15 个并发 batch。
P50/P95 用汇总样本的 nearest-rank（`ceil(p*n)`）计算，throughput 用成功任务总数除以测量 wall time，初始化/
warm-up 不计入。catalog suite 固定输入顺序、timeout、采样数、资源/离散度阈值；独立 start 间 CV 超过该阈值
即报告外部负载不稳定，不做推荐。candidate 枚举/剪枝、hard-filter、聚合、tie-break 和所有常量共同进入
`selector_version + selector_digest`，原始脱敏样本随 staged row 留证，保证相同证据可离线重放出同一结果。

每个合成输入带事实 sentinel、结构断言和 token boundary；任何事实损失、截断、OOM、swap/资源安全线或
性能硬门失败都会淘汰 candidate。推荐结果先写 `staged`，展示预计 RAM/CPU、延迟与吞吐；用户确认后才变
`confirmed`。完成、取消、崩溃或失败都必须恢复原 committed profile。硬件 identity、model/runtime、
semantic profile、cpuset/内存上限或校准 schema 变化时 profile invalid；瞬时空闲 RAM 变化只导致启动预检
暂时失败，不永久改变 identity。release 当前 selector version/digest 任一与 row 不符也必须 invalid；不能让
同 version 下漂移的 suite/目标/常量继续复用，golden replay 先核对 digest再重放证据。

完整语义质量认证发生在 catalog 发布前，按 model/runtime/template/sampling/token-budget/operation set 的
semantic identity 跑一次完整 corpus；allocation certification 则对每个可选 tuple 跑资源/延迟/并发和
sentinel/token-boundary 子集。两层都通过才可进入本机 calibration；校准只做性能/资源选择，不承担用小样本
替代完整质量矩阵的职责。confirmed row 保存完整 canonical allocation snapshot 与 digest，generation
argv/limiter 只能从该快照重建；脱敏 metrics 是证据，不能反向成为配置事实源。semantic 或 allocation digest
不匹配时 profile 失效而不是“最接近”迁移。

校准取得 processing exclusive 和 service gate 后，先按 §9.4 的 task/request 两级 gate 排空并停净原
generation；candidate 始终是 operation-owned provisional generation，永不向 TaskManager 发布 endpoint。
结束/取消/失败时按统一 `commit_and_publish_generation(rollback)` 恢复原 committed selection；恢复 ready、
资源 owner 收口并释放 service gate 后，才释放 processing exclusive。若原服务恢复失败，则保持任务 gate
closed 与 repair 状态，不能为了让校准 operation 终态而放行无服务/错身份任务。

### 9.4 停机切换与回滚

下图使用时序图，因为关键是不允许“先发布 endpoint、后停旧进程”的顺序反转。

WBS 边界必须保持可独立实现：L1-B 先按 §8.2 冻结的 task-admission port 完成 service 级切换状态机，使用
确定性 fake gate 与 registry 预置的合成 task lease 验证关门、排空、超时恢复和回滚，不依赖尚未落地的
TaskManager 或主任务库。L1-C 再由 TaskManager 提供 production `ProcessingAdmissionGate`、跨库 lease saga
和真实任务联调，并复跑切换/排空 E2E。L1-B 不得用 mock 宣称真实 TaskManager 已集成，L1-C 也不得重新
实现第二套 service switch 状态机。

```plantuml
@startuml
skinparam shadowing false

actor "本机用户" as User
participant "管理 UI/API" as API
participant "Operation Manager" as Op
participant "Generation Gate" as Gate
participant "Service Manager" as Service
participant "ProcessSupervisor" as Supervisor
database "Control Registry" as Registry
participant "候选 llama-server" as Candidate

User -> API : 选择目标 artifact/profile\n确认停机
API -> Op : 创建幂等 switch operation
Op -> Gate : task_admission_open=false
Gate -> Gate : 已有 task lease 仍可取 request permit
Gate --> Op : 等待 task lease 有界归零

alt 排空超时
  Op -> Gate : 恢复 task admission
  Op --> API : DRAIN_TIMEOUT，旧选择不变
else 已排空
  Op -> Gate : request_acceptance_open=false
  Op -> Service : 停止旧 generation
  Service -> Supervisor : TERM -> KILL -> 确认整组消失并摘管
  Supervisor --> Service : process ownership 已清理
  Service -> Registry : spawn intent + provisional generation\n+ cgroup/runtime owner=operation
  Service -> Supervisor : spawn sandboxed candidate
  Supervisor -> Candidate : fork + liveness watchdog
  Supervisor --> Service : SupervisedProcess（尚未 track）
  Service -> Supervisor : track_for_emergency_cleanup(handle)
  Supervisor --> Service : persistent process registry 已确认
  Service -> Registry : operation process owner\n关联 provisional generation
  Service -> Candidate : health/models/props/生产路径 smoke
  Service -> Supervisor : ready 后重复 track 纳入 descendants

  alt 候选验证成功
    Service -> Registry : commit_and_publish_generation(target)\nselection + generation + owner transfer
    Registry --> Service : durable commit point
    Service -> Gate : 无 await 发布 immutable generation\n两 gate=true
    Op --> API : switched
  else 候选失败
    Service -> Supervisor : 停净候选、drain 并摘管
    Service -> Supervisor : 旧 artifact/profile 同一\nspawn -> track -> handshake
    alt 旧版本恢复
      Service -> Registry : commit_and_publish_generation(rollback)\nselection 不变 + owner transfer
      Registry --> Service : durable rollback generation
      Service -> Gate : 无 await 发布旧 identity\n两 gate=true
      Op --> API : SWITCH_FAILED_ROLLED_BACK
    else 旧版本也失败
      Service -> Registry : active generation=null\ncontrol failed，两 gate=false
      Op --> API : SWITCH_FAILED_ROLLBACK_FAILED
    end
  end
end
@enduml
```

两个 gate 不能合并。drain 只关闭**新 task admission**；已有 task lease 仍可排队并取得旧 generation 的
request permit，完成其后续 segment/final 后自然归零。task lease 归零后才关闭 request acceptance，此时没有
合法 waiter 可被打断。取得 permit 前后仍在同一 gate lock 下重验 generation 与 task ownership。L1 不在每次
request 上做 SQLite 写放大：持久 task lease 覆盖整项任务，request 的 `queued/active/released` 在当前
generation 内存中管理，并在所有取消/timeout/异常路径释放。host crash 时 watchdog 杀 server，旧 permit
不能跨实例成为恢复授权。

现有 `ProcessSupervisor.spawn()` **不会自动调用** `track_for_emergency_cleanup`。operation 必须先持久化
`spawn_intent` 和 cgroup/runtime-dir/UDS/key cleanup owner；cgroup 必须先创建为全新目录、写入已确认
cpu/memory/pids/swap 限额并持有 dirfd，再交给 supervisor 原子 placement。service 创建强引用 `spawn_task`，用 `asyncio.shield`
等待，外层被取消也要把 spawn task 等到明确成功/失败，不能遗弃。拿到 `SupervisedProcess` 后，在任何 await
之前保留强引用并同步调用 `track_for_emergency_cleanup(proc)`；成功后才创建 stdout/stderr drain task并继续
握手。创建 drain、dirfd 或 transport session 前分别追加 operation-owned obligation，不能先建后补；ready 后
再幂等 track 一次以纳入新 fork 的 descendants。首次 track 抛错时必须在 BaseException-safe、
shielded cleanup 中调用 `terminate_tree`；终止/摘管不能确认就保留 handle/owner，锁存 ownership-unresolved，
禁止新 spawn。只有持久 process registry 已确认后，registry 才给 operation 增加 process owner，并以外键关联
provisional generation 作诊断；commit 前 provisional row 本身不拥有 live resource，避免双 owner。

target、rollback、start 和 restart 共用唯一 `commit_and_publish_generation`。它在一个 registry 事务内更新
并重验当前 verified release policy epoch 和精确 blob/logical/semantic/allocation/runtime block 状态；通过后才更新
control 的 active generation/transition/state，写 generation identity/slots/两 gate 状态，把 process、cgroup、
runtime dir、UDS/key、dirfd/transport session/stdout-stderr drain obligation 的**完整 live-resource 集合**从 operation
转给 generation；target 另外更新 committed selection/fingerprint
并递增 selection revision，rollback 保持旧 selection/revision。DB commit 后，在同一 service lock 内无 await
替换 immutable `PublishedGeneration`；operation 只有清完所有残余资源后才终态。target 与 rollback 都失败时，
先收口候选资源，再提交 active generation null/control failed；若收口未确认则保持 transition operation 非终态、
generation `failed + ownership_unresolved` 和两 gate closed，不能伪装成已失败完毕后再启动第三组。
若安全重验失败，provisional generation 按候选失败路径停净，绝不能发布已被当前 release block 的
target/rollback profile。

### 9.5 启停、崩溃与删除

- L1 不运行按配额、磁盘水位、revision 数量或更新时间触发的自动清理；每个已安装 revision 都保留到用户
  显式发起 delete。管理面可以显示占用和空间不足，但不能替用户淘汰；自动 retention/quota 属于 L2，进入
  实现前须另行冻结回滚保护、引用保护、清理 owner 和故障恢复契约；
- `start` 先做不改变状态的本地 precheck，再以事务写
  `desired=enabled/control=starting/transition_op=<id>`，随后才 spawn 精确 committed selection；成功走统一
  `commit_and_publish_generation`。启动失败仍保留 desired enabled 并锁存 failed/crash-loop 供显式修复，不能
  自动改为 disabled、换模型或切云；显式 `stop` 才改变用户意图；
- `stop` 的第一个线性化事务必须写 `desired=disabled/control=stopping/transition_op=<id>` 并关闭新 task
  admission，之后才排空、关闭 request gate、TERM/KILL、收口 drain/session/dirfd/UDS/key/runtime dir。最终
  进程树确认消失后还要等待专属 `cgroup.events populated=0`，读取最终指标、关闭 cgroup handle、删除目录并
  确认 owner released，事务才写 active generation null、旧 generation stopped、control stable；中途崩溃
  按 durable disabled 继续 stop，绝不能按旧 enabled 又启动。`restart` 保持 desired enabled，但复用相同
  stop/start phase 与 owner 规则；
- `stop/disable` 不清除 committed selection。要删除当前选择，必须创建带
  `expected_selection_revision` 的 `clear` selection operation：先按 stop 契约排空并物理收口，再用单一事务把
  committed artifact/calibration/fingerprint 和 active generation 置 null、desired 置 disabled、递增 selection
  revision。只有 clear 成功或已切换到其他 artifact 后，原 logical artifact 才可删除；
- 同一模型的进程崩溃也创建新 generation。旧 task lease 不能跨 generation 继续发请求；当前任务按既有
  LLM 调用失败语义留下 warning/失败，后续新任务只在新 generation ready 后准入；
- 连续崩溃在版本化窗口内超过阈值后锁存 `LOCAL_LLM_CRASH_LOOP`，不无限重启；用户 doctor/显式 start
  才能清除尝试门，但不能清除 artifact invalid；
- 删除先把 logical artifact row 置 deleting、拒绝新 lease并排空，把 metadata no-replace rename 到固定
  `.trash/<op-id>/artifact.json` 并 fsync 两个 parent；只有该 trash 文件物理删除且 op trash dir 已 fsync 后，
  事务才删除 artifact row，并按其余 `llm_artifact`、committed selection 和 active lease 的实际引用推导 blob
  是否为零引用，绝不信任 mutable refcount；
- 若 blob 仍被引用，保留其 ready row并只收口本 operation trash。若零引用，上述事务把 `llm_blob` 置
  deleting 并保留 owner，随后把 blob 目录 rename 到固定 `.trash/<op-id>/blob/`、fsync 两个 parent、递归清理
  并 fsync op trash dir；确认后才删除 blob row。最后移除 op trash dir并 fsync `.trash` 及其 parent，才能释放
  owner。任一步失败都保留对应 artifact/blob deleting row，不能先伪装 absent；共享 GGUF 的其他 logical
  revision 不受影响。历史任务 fingerprint/provenance 保留，resume 缺 logical artifact 时要求重装精确 revision；
- generation 只有在 process group、stdout/stderr drain、transport session、dirfd、UDS/key、runtime dir 和
  `cgroup.events populated=0` 后的 cgroup handle/目录全部收口才可写 stopped。任一失败锁存
  `ownership_unresolved` 并阻止 start/restart/switch/rollback 新 spawn；恢复只按 registry 记录的 cgroup
  relative ID/dirfd 定向处理，不扫描名字猜归属，新 generation 永远使用全新 cgroup，避免继承 memory peak。

## 10. Pipeline 与任务持久化

### 10.1 四种用户意图

新 API 使用 discriminated union，不把四种 mode 直接塞进当前 `provider: str`：

| mode | 用户字段 | 内部执行 |
|---|---|---|
| `managed_local` | 可选 catalog model ID；省略表示当前 committed selection | resolver 生成 `provider=local` 的临时执行配置，endpoint/key 不持久化 |
| `external_local` | 必填 model + 非空 `api_base`，可选 request-only key | 复用现有 LocalLLMRefiner 与 BYO SSRF/allowlist |
| `cloud` | model、凭据与经允许的 base URL | 复用 CloudLLMRefiner 和既有出云/PII 闸口 |
| `no_refine` | 无端点字段 | 映射为 `enable_refine=false`，产物明确标记未经 LLM 精修 |

legacy backfill 必须从数据库里的**原始 JSON 和历史 schema/version table**读取，不能先交给当前 Pydantic
默认值补字段。冻结矩阵如下：

| 旧行 | backfill / retry-resume |
|---|---|
| `llm IS NULL` | 当时继承的 runtime default 不可知；不 backfill，稳定拒绝 `LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED` |
| 明确 `provider=local` + 非空 `api_base` + 可识别历史 schema | 重建 `external_local` snapshot，保留精确 model/config，重新过 URL/凭据守卫；绝不解释为 managed |
| 明确 `provider=local` + 空/缺 `api_base` | 实际 endpoint/provider fallback 不可证明；稳定拒绝同一 legacy 错误 |
| 明确 `provider=cloud` + 完整 model/config + 可识别历史 schema | 用该历史版本的冻结默认表重建 `cloud` snapshot；不得读取当前默认；缺凭据时另报 credentials 错误 |
| 明确 `enable_refine=false` | 重建内部 `legacy_refine_disabled` 行为摘要，保留当时可能存在的辅助 LLM policy；不能冒充新 `no_refine`，也不能命中 managed cache v2 |
| provider/enable_refine 缺省且历史版本不可证明、未知 provider、JSON 损坏 | 不走“非 local 即 cloud”或当前默认；稳定拒绝 legacy 错误 |

可重建 row 由幂等 migration 写 `resolved_llm_execution.schema=legacy-v1`、原始 JSON digest、历史 default-table
version 和明确 mode；不可重建 row 仍可查看旧结果，但 retry/resume 在创建任何新执行前失败。既有任务从未
拥有 managed identity，因此 migration 绝不合成 artifact/fingerprint。用户若要改用当前 managed/cloud/
no_refine，必须显式创建新 task。

`managed_local.model_id` 若提供，必须等于当时 committed selection；不相等时返回可行动的 generation/model
mismatch，引导用户先到管理面显式停机切换。创建/运行 task 绝不隐式安装、校准、切换或把 disabled service
自启；省略 model ID 只是把当前 committed identity 固化进 resolved snapshot，不是保存一个“跟随最新”引用。

### 10.2 Resolved snapshot 与准入

主 task DB 新增版本化 `resolved_llm_execution` JSON 列，与用户 intent `llm` 分开。managed snapshot 至少保存：

- schema/mode、model/revision/GGUF/catalog/quality/license identity；
- runtime/OpenAI/LiteLLM/template/semantic/allocation identity；
- `inference_identity_fingerprint`、selection revision、所需 operation policy；
- 允许的 token budgets、strict-local/no-refine policy 和创建时间；
- 不保存 endpoint、port、API key、PID、绝对路径或 generation ID。

profile policy 与 mode 在 OCR 前按下表解析，不能只依赖调用期 content egress gate：

| mode | 普通 profile | `local_only` profile |
|---|---|---|
| `managed_local` | 精确 generation admission | 精确 generation admission + 全程 local-only policy lease |
| `external_local` | 复用 BYO URL/egress policy | 只有 canonical endpoint 和每次实际 connect peer 都被 resolver 证明为 loopback，且禁用 proxy/redirect 时允许；LAN/allowlisted public host 均拒绝 |
| `cloud` | 经现有 PII/egress 闸口允许 | 在创建 task/snapshot 前稳定拒绝，绝不自动换 mode |
| `no_refine` | 允许，执行配置不含 model/base/key | 仅 profile 明确允许本地未精修草稿时允许；仍取得全程 local-only policy lease |

每个 `local_only` task（包括 `no_refine`）在 OCR 前取得 shared egress-policy lease并持有到 task cleanup，因而
与 model download/update 网络 operation 互斥；`external_local` 还要逐连接验证实际 loopback peer，不能只
看字符串 hostname。`no_refine` 是无 LLM transport 的新模式，不等同于给旧 `LLMConfig` 只改
`enable_refine=false`。

主 task DB 与 local-LLM registry 不能伪装成一个跨库事务。取得 processing shared token 后，TaskManager 先
预分配 task ID；凡需 managed
generation 或 local-only egress 长租约的任务，都先在 registry 单事务写 `lease.state=reserved`，绑定 task ID、
resolved snapshot digest、generation/selection revision 和 policy，再插入主 DB task + intent + snapshot；读回
完全一致后才 CAS 把 reservation 变 active并交给 scheduler。主 DB 插入明确失败就物理释放 reservation；结果
未知时停止调度并按 task ID 重读，只有 exact snapshot row 才 promote，不存在则 release，digest 不同锁存
invariant error。普通 cloud/external/no_refine 若不需要任一本地长租约可以跳过 registry reservation，但仍全程
持有 processing shared token。

host 恢复在开放 gate 前逐个把 reserved lease 与主 task DB 对账：exact nonterminal task 才 promote，缺行才
release，冲突行失败关闭；active lease 也必须对应待恢复 task，不能按 heartbeat TTL 抢占。这个小型 saga 保证
切换不会穿过“task 已落库但 generation lease 尚未取得”的窗口，也保证 model artifact 下载不会穿过 local-only
task 的 egress reservation。

创建/内部创建/retry/resume 先取得 §8.2 的 shared `ProcessingAdmissionGate` token，在 token 内解析 profile、
intent 和完整 resolved snapshot，再耐久写入主 task DB并把 token 所有权交给受管 scheduler；校准先取得
exclusive 时返回 409，且**不得创建 task row 或 snapshot**。`TaskManager.run_task` 必须收到 active token，
并在把 task 置为 PROCESSING、启动 OCR 或创建 producer task前再次执行上述 mode × policy 和 snapshot 校验，
作为绕过 API 的纵深防御。managed task 同时经 local LLM admission controller 校验精确 artifact、confirmed
profile、fingerprint、service ready 后取得持久 task-level generation lease。所有 lease/token 持有到整项
Pipeline cleanup；重启恢复先为待恢复 task 重建 token 再开放新 admission。

task lease 持有到整项 Pipeline 的所有 refine/final/code 调用和 cleanup 完成。generation limiter 与 server
slots 是一个不可变 `PublishedGeneration`；Refiner 每次请求只在 task lease 内取得 request permit/UDS
transport。切换无法原地替换旧 endpoint 或 resize semaphore。

任务与结果另保存 `LLMExecutionSummary`：requested mode、identity、实际 operation/cache 命中、保护字段
回退、warning、是否完整精修。`no_refine` 或任一 operation 回退不能被 UI 标成“本地 LLM 精修成功”。

### 10.3 Token budget 是硬正确性门

每个请求必须满足：

```text
counted_prompt_tokens(final_chat_body) + reserved_output_tokens + protocol_guard_tokens
    <= certified_context_tokens_per_slot
```

不能把 template 与内容分别 token 化后相加：BPE 边界不具可加性。transport 对即将发送的**完整且不可变**
chat body 调用同一 generation 的 `/v1/chat/completions/input_tokens`，由选中 GGUF 的实际 chat template/
tokenizer 一次计入 role、BOS/EOS、special token 和 add-generation-prompt；计数 body digest 必须等于随后
completion 的 messages/model/template 相关字段 digest，否则重新计数。`reserved_output_tokens` 就是显式发送
的 `max_tokens`，`protocol_guard_tokens` 是 semantic certification 固定的非负整数，不从字符数估算。固定本地
tokenizer 只有在精确 runtime/model/template 上逐 token golden 对照通过时才能作为优化，任何分歧回到 UDS
计数或失败关闭。catalog 为 segment、slide、gap、final、code refine/rewrite/repair/audit 分别固定最大
prompt/output 与 guard，并把上下文边界用例纳入质量矩阵。

进入 L1 前必须改造：

- segment/slide/gap 按 token budget 切分并保留页/结构边界；
- final refine 始终按 token budget 分块，retry-hint 不得把整篇重新折成单块；
- code rewrite/repair/audit 同样有 token-aware 源码边界，不能因 rewrite 允许改行就整文件无上限；
- request 显式发送 `max_tokens` 与 sampling；server 返回 `finish_reason=length` 仍按现有截断失败语义处理；
- 无法安全切分的输入明确失败或保留原文 + warning，具体按 operation 既有契约；不得发超 context 请求后
  把 HTTP 失败包装成已精修。

这项是“模型可以胜任完整任务”的必要条件。只在小样本上成功，或只有模型标称 context 大于一个固定数，
都不足以进入用户 catalog。

### 10.4 Retry、resume 与 egress

- retry/resume 默认保持原 resolved snapshot 和 inference identity；需要的 artifact/runtime/profile 不在时，
  返回可行动错误并要求用户重装精确版本；
- “使用当前模型重新处理”是用户显式创建新 task，不借 retry 暗改历史身份；
- cache v2 只在两层 fingerprint 和输入完全匹配时命中；generation 变化但稳定 identity 不变可以命中；
- managed 内容调用继续穿过 `BaseLLMRefiner._call_llm` 的统一内容 egress policy，不能另建旁路；
- model artifact 网络 operation 使用独立 egress lease。`local_only` task lease 存在期间不得取得该网络租约；
- `llama-server` 自身在无网络 namespace 中，任务阶段不存在补模型、查 revision 或遥测外连路径。

## 11. 管理 API 契约

### 11.1 独立 loopback management app

`runtime-host` 在核心业务 app 之外启动一个共享同一 manager 实例的 management ASGI app：

- 只绑定 `127.0.0.1` 或受证安全等价的 Windows forwarding 入口，不接受 `0.0.0.0`、LAN 地址或 forwarded
  peer；management app 自身不创建第二个 registry、service 或 ProcessSupervisor owner；
- 由同源 management app 提供“设置 → 本地 AI”静态入口，CORS 只允许该精确 origin；
- 浏览器首次导航无法附带 Bearer，不能把它留给用户手工复制。Linux release 必须安装受信 `.desktop` entry
  与固定 argv helper；helper 通过 `tasks-root/local-llm/management/control.sock`（父目录 0700、socket 0600）
  请求 `issue_browser_bootstrap`。control protocol 同时校验 `SO_PEERCRED` 的固定 UID 与现有 device Bearer，
  返回 listener port 和至少 256-bit、最多 30 秒、单次使用、只在 runtime 内存中的 code；
- helper 打开 `http://127.0.0.1:<port>/bootstrap#code=<base64url>`。fragment 不进入 HTTP request、Referer 或
  access log；同源 bootstrap 页读取 code 后先用 `history.replaceState` 清掉 fragment，再把 code 作为 body
  提交同源 HTML form 到 `POST /api/v1/session/bootstrap`。服务端立刻消费 code、设置
  `HttpOnly; SameSite=Strict` 的短期 session cookie，并 `303` 到无 code 的设置 URL。Bearer、code、cookie
  均禁止进入日志、history payload、task 或 registry；
- 后续请求要求真实 socket peer 为 loopback、精确 Host、同源 Origin、有效 session 和 session-bound CSRF；
  不读取 `X-Forwarded-For`。直接手输管理 URL但没有 bootstrap session 时只显示“请从 DocRestore 本机入口打开”，
  不回退到 query Bearer、宽松 CORS 或免鉴权；
- 核心业务 router 不 include 管理 route，移动 gateway 的 route allowlist 中也不存在这些 path；即使 gateway
  到核心的连接 peer 是 loopback，也没有 mutation 目标可误放行；
- Windows/WSL2 不复用 Linux desktop helper：由已验证 Launcher 控制通道取得 port/bootstrap code，并遵循
  [Windows 外壳与 WSL2 运行时架构 §9.1](windows-wsl2-product-architecture.md#91-网络)的 WebView2/系统浏览器
  session 交换；W0 必须实测该控制通道。management port/code 不进入 Android 状态或普通业务 API；
- listener 启停仍属于 runtime-host lifespan。management server 失败不能生成第二个 owner，且关闭顺序先
  停 mutation/新 task，再收口 operation/service/registry。

普通业务 API 只得到一个脱敏 capability snapshot，不得到 catalog、operation、下载源、license、模型路径、
service port、内部 key 或控制动作。

### 11.2 路由表

除 session bootstrap 外，所有 local-llm mutation 返回 operation ID；L1 用 1 秒退避轮询，不同时引入
SSE/WebSocket 第二套进度协议。

| 方法 | management path | 语义 |
|---|---|---|
| `POST` | `/api/v1/session/bootstrap` | 仅同源 bootstrap 页使用；消费短期单次 code，建立 HttpOnly session；不接受长期 Bearer query |
| `GET` | `/api/v1/local-llm/status` | control/service/selection/profile/资源预检、最后稳定错误；不联网 |
| `GET` | `/api/v1/local-llm/catalog` | 当前 verified release 内置 catalog、eligibility、安装/更新状态；不联网 |
| `GET` | `/api/v1/local-llm/licenses/{digest}` | manifest 已验证的内置许可文本和审计摘要，不按用户 URL 获取 |
| `GET` | `/api/v1/local-llm/operations?state=&page=` | 分页查询可见 operation |
| `GET` | `/api/v1/local-llm/operations/{id}` | state、phase、字节/候选进度、错误、retryable/actions |
| `POST` | `/api/v1/local-llm/operations` | discriminated union：`install/update/verify/calibrate/delete` |
| `POST` | `/api/v1/local-llm/operations/{id}/actions` | `pause/resume/cancel/new_upload_attempt`；动作不适用或过了 point-of-no-return 时稳定拒绝 |
| `POST` | `/api/v1/local-llm/imports` | 选定当前内置 catalog artifact 并创建单 GGUF 匹配导入；不是 catalog/bundle 导入 |
| `PUT` | `/api/v1/local-llm/imports/{id}/content` | 带一次性 `X-Upload-Attempt` 流式上传唯一 GGUF；精确 Content-Length，断线用新 attempt 从零重传 |
| `POST` | `/api/v1/local-llm/calibrations/{id}/actions` | `confirm/invalidate` staged calibration；只改确认状态，不隐式启用 |
| `POST` | `/api/v1/local-llm/selection` | 创建 `switch/rollback/clear` operation，带 expected selection revision；switch 明确目标 confirmed calibration |
| `POST` | `/api/v1/local-llm/service-actions` | 创建 `start/stop/restart/doctor` operation；doctor 纯本地且不改 selection |

`/api/v1/local-llm` 下的 `POST` mutation 均要求 `Idempotency-Key`；session bootstrap 只依赖单次 code，
不进入 operation ledger。selection 另要求
`expected_selection_revision`，catalog 定位要求 `catalog_digest`，许可确认要求 `license_digest`，防止用户
页面打开后 catalog/selection 已变化却继续操作旧目标。PUT 的一次性 CAS 语义见 §8.2，不与 POST ledger
混用。

### 11.3 核心 schema

本节 JSON 只作业务字段导航；任何机器 root 都必须先按 §17.1 的独立 `root_name + schema_version` 身份派发，
不得从 bundle、CLI、文件名或“当前版本”反推 root version。root validation descriptor、versioned validation
envelope、required context 与跨文档 binding 的具体结构由 §17.5 冻结；Draft bundle、覆盖 annotation、确定性
导出与 byte-drift check 由 §17.6 冻结，均不能由这里的示意 JSON 代替。

创建 operation 的 union 不接受自由参数字典。示意：

```json
{
  "kind": "install",
  "catalog_digest": "<64-hex>",
  "model_id": "catalog-model-id",
  "revision": "immutable-revision",
  "license_digest": "<64-hex>"
}
```

```json
{
  "kind": "calibrate",
  "artifact_id": "<logical-artifact-id>",
  "expected_selection_revision": 12
}
```

校准完成后先独立确认；confirm 会校验 staged metrics/identity 尚未失效和 revision，没有停机副作用：

```json
{
  "action": "confirm",
  "expected_calibration_revision": 3,
  "expected_selection_revision": 12
}
```

随后只有显式 selection operation 才应用 allocation；即使 artifact 未变，也要走停机 switch 生成新
generation。`clear` body 只含 `kind` 与 expected selection revision，不接受 artifact/profile 字段。

operation 响应只暴露稳定相对身份：

```json
{
  "operation_id": "opaque-id",
  "kind": "install",
  "state": "running",
  "phase": "download",
  "progress": {
    "completed": 1048576,
    "total": 8589934592,
    "unit": "bytes"
  },
  "error": null,
  "retryable": false,
  "actions": ["pause", "cancel"]
}
```

成功的 calibrate operation 另返回 `result_ref={calibration_id, calibration_revision, state:"staged"}`，不内嵌
全部 metrics；confirm/invalidate 是各自有 idempotency ledger 的短 operation，轮询后读取同一 result ref。

status 中的 `current_model` 只包含 model ID、revision、quality contract、logical artifact ID 与 blob digest
缩略展示、confirmed profile label 与 service state；完整 digest 可用于审计，但不包含文件名/路径。`last_error` 固定为
`{code, stage, retryable, action, params}`，不返回异常原文。

### 11.4 稳定错误与 HTTP 映射

§17.1 的公共协议版本拒绝发生在所属机器协议 dispatcher，使用其稳定 `reason_code`；本节只负责业务管理
API 的 HTTP / `LOCAL_LLM_*` 映射，两者不能互相代替。公共协议错误 record、安全标量、脱敏参数与未知值
归一由 §17.4 统一冻结；该 record 不是本节 HTTP body 或 operation `last_error` 的别名。

| HTTP | 稳定码类别 |
|---:|---|
| 400 | `LOCAL_LLM_REQUEST_INVALID`、`LOCAL_LLM_CATALOG_INVALID`、`LOCAL_LLM_SOURCE_REJECTED`、`LOCAL_LLM_BLOB_DIGEST_MISMATCH` |
| 401 | 沿用现有认证失败；bootstrap code/session 无效统一失败且不泄露是否存在 |
| 403 | `LOCAL_LLM_MANAGEMENT_LOCAL_ONLY`、`LOCAL_LLM_ORIGIN_REJECTED`、`LOCAL_LLM_MODEL_NOT_ALLOWED` |
| 404 | `LOCAL_LLM_MODEL_NOT_FOUND`、`LOCAL_LLM_ARTIFACT_NOT_FOUND`、`LOCAL_LLM_OPERATION_NOT_FOUND`、`LOCAL_LLM_CALIBRATION_NOT_FOUND` |
| 409 | `LOCAL_LLM_OPERATION_CONFLICT`、`LOCAL_LLM_IDEMPOTENCY_MISMATCH`、`LOCAL_LLM_SWITCH_IN_PROGRESS`、`LOCAL_LLM_CALIBRATION_IN_PROGRESS`、`LOCAL_LLM_GENERATION_MISMATCH`、`LOCAL_LLM_SELECTION_REVISION_MISMATCH`、`LOCAL_LLM_CALIBRATION_REVISION_MISMATCH`、`LOCAL_LLM_MODEL_IN_USE`、`LOCAL_LLM_OPERATION_NOT_CANCELLABLE`、`LOCAL_LLM_UPLOAD_ATTEMPT_INVALID`、`LOCAL_LLM_PAUSE_FAILED` |
| 412 | `LOCAL_LLM_LICENSE_REQUIRED`、`LOCAL_LLM_PROFILE_UNCALIBRATED`、`LOCAL_LLM_PROFILE_INVALIDATED`、`LOCAL_LLM_INSUFFICIENT_RESOURCES`、`LOCAL_LLM_NOT_INSTALLED`、`LOCAL_LLM_MODEL_INVALID`、`LOCAL_LLM_REQUIRED`、`LOCAL_LLM_RUNTIME_CPU_UNSUPPORTED`、`LOCAL_LLM_PLATFORM_SANDBOX_UNSUPPORTED`、`LOCAL_LLM_RELEASE_POLICY_BLOCKED`、`LOCAL_LLM_LEGACY_SNAPSHOT_UNRESOLVED`、`LOCAL_LLM_CREDENTIALS_REQUIRED` |
| 502 | `LOCAL_LLM_DOWNLOAD_FAILED` |
| 507 | `LOCAL_LLM_DISK_SPACE_INSUFFICIENT` |
| 503 | `LOCAL_LLM_NOT_READY`、`LOCAL_LLM_START_FAILED`、`LOCAL_LLM_DRAIN_TIMEOUT`、`LOCAL_LLM_STOP_FAILED`、`LOCAL_LLM_CRASH_LOOP`、`LOCAL_LLM_PROCESS_OWNERSHIP_UNRESOLVED`、`LOCAL_LLM_OPERATION_INTERRUPTED`、`LOCAL_LLM_SWITCH_FAILED_ROLLED_BACK`、`LOCAL_LLM_SWITCH_FAILED_ROLLBACK_FAILED`、`LOCAL_LLM_CALIBRATION_UNSTABLE`、`LOCAL_LLM_CALIBRATION_UNSUPPORTED` |
| 500 | `LOCAL_LLM_REGISTRY_INVALID`、`LOCAL_LLM_STATE_INVARIANT`、`LOCAL_LLM_STORAGE_INVALID`、`LOCAL_LLM_CLEANUP_FAILED` |

表中 HTTP 是同步请求在进入/操作 mutation 时的映射。operation 查询本身成功时始终 HTTP 200；内部失败把
同一码放在 `state=failed` 的 error，不把轮询状态改成 5xx。§11.3 的持久化/status
`{code,stage,retryable,action,params}` 与同步 HTTP 的
`ApiBusinessError {code,detail,params}` 是两种**关闭投影**，不是 §17.4 stable protocol error 的字段别名，也
不能由调用方自由拼装。当前表只冻结 business `code → HTTP`；每个 code 的完整
`stage/retryable/action/params shape` 仍须由其所属 business contract 显式登记，§17.4 只提供安全 scalar、关闭
shape 和非泄漏底线，不能被误读为已经补齐整张业务 error spec。`detail` 只能由 `code` 和静态 i18n template
生成，不是机器判别字段，不得接收异常文本或不受信输入。新增稳定码必须先补入本表/golden schema，不能只
在 worker 日志里创造名字。

managed API 的 `params` 只能选 §17.4 当前登记的 exact shape；未给某个 `code` 明确登记 shape 时只能是
`{}`。公共协议错误未来若适配成 business code，只能使用 `protocol-reason` shape，不能复制原始值；具体
code/category 映射仍属于业务表。两个 revision mismatch 是本节当前唯一登记的非空 business shape，使用
精确 `revision-conflict`：`params` 只含 `current_revision/expected_revision`，而顶层 `action` 固定为
`refresh`，不得在 `params` 中再放第二个 action owner。calibration ID 不存在用 404，存在但 state/identity 已失效用
`LOCAL_LLM_PROFILE_INVALIDATED` 412。这样前端能区分刷新 CAS、重新校准与目标根本不存在，不复用
generation mismatch 猜测。

## 12. 用户体验

### 12.1 首次设置

“设置 → 本地 AI”固定为：

1. **环境检查**：runtime build、CPU feature、两个磁盘预算、RAM/cgroup delegation、sandbox/bootstrap 和 registry；
2. **选择合格模型**：展示所有进入 production catalog 的条目、用途、质量报告、下载/落盘/内存、许可与
   本机 eligibility；`eligible=false` 的条目保留可见并说明不合格原因，但不提供安装动作；
3. **用户确认下载**：显示精确 revision/license，支持暂停、继续、取消和失败重试；
4. **安装完成**：只表示 artifact ready，提示“尚未校准”；
5. **用户点击性能测试**：展示预计时长和期间停机，允许取消；不读取个人文档；
6. **确认推荐 profile**：L1 展示 `balanced-v1` 的实际指标、淘汰原因和预计资源；
7. **启用服务**：完成 full hash、sandbox 启动和 smoke 后，任务表单才允许选择 managed local。

模型 download 与校准不能由一个按钮在后台无确认地连跑；UI 可以给出下一步主按钮，但每个阶段保持独立
operation、许可和停机提示。

### 12.2 常见失败形态

| 场景 | UI 行为 |
|---|---|
| 没有 runtime/CPU 兼容项 | 不显示可安装模型；普通任务建议云端或 no_refine，strict local 不显示云端 |
| RAM/磁盘不足 | 展示实际可用量与最低值；不建议更小但不合格模型 |
| 模型已安装但未校准 | 允许复核/删除/发起校准，不允许 managed task |
| 校准所有候选失败 | 保留 artifact 但不可启用；说明资源还是性能硬门失败 |
| 当前 release 含新模型 revision | 显示“可下载新 revision”；catalog 本身不联网更新，也不自动下载/切换 |
| 切换 | 展示排空、停旧、校验、启新、smoke、提交/回滚时间线 |
| 删除当前选择 | 先提示“停机并清除选择”；disable 本身不允许直接删除 |
| 当前身份被新 release policy 阻断 | 启动时保持新任务 gate 关闭并停净服务；展示 reason/action，不自动改云端或删除文件 |
| cleanup/ownership 未收口 | 状态为“需要修复”，禁用冲突操作；不显示伪 terminal 成功 |
| strict-local 服务不可用 | 在 OCR 前阻塞；只提供修复、显式 no_refine 或取消任务 |

高级用户的 external-local 表单与 managed 设置分开。managed UI 不出现 api_base、端口、线程、batch、context、
model path 或自由命令行；高级表单也不得读取/修改受管 selection。

## 13. Readiness、日志与审计

### 13.1 readiness 分层

`GET /api/v1/runtime/readiness` 升级为兼容 schema v2，在现有 release/OCR 状态之外增加动态可选 capability：

```json
{
  "capabilities": {
    "local_llm": {
      "available": true,
      "state": "ready",
      "code": "LOCAL_LLM_READY",
      "model_id": "catalog-model-id",
      "revision": "immutable-revision",
      "quality_contract": "refine-quality-v1",
      "profile": "balanced-v1"
    }
  }
}
```

本地 LLM 缺失/失败不把顶层 runtime 从 ready 改为 503，因为用户仍需打开 UI 修复，也可能选择 cloud 或
no_refine。它不能塞进当前 immutable `RuntimeModelManifest` 或 OCR required model 数组；dynamic artifact
身份来自 control registry。task admission 才要求 capability 与 resolved snapshot 精确匹配。

移动 gateway 最多转发 `available/state/code/quality_contract`，不转发 revision/digest/profile 细节；管理
status 才提供完整审计身份。

### 13.2 可观察性

允许记录：稳定 operation/model/artifact/generation 不透明 ID、phase、字节数、耗时、token 数、吞吐、
资源摘要、退出码和稳定错误。默认禁止：

- prompt、response、OCR/Markdown、原始文件名、任务目录和绝对模型路径；
- API key、Bearer/CSRF、`X-Upload-Attempt`/upload-token key、下载 URL query/header、环境变量原文；
- 子进程 `/props`/`models` 原始 payload 或未脱敏 stderr；
- 硬件序列号、用户名和可识别设备 ID。

stdout/stderr 由 service 持续 drain；固定大小 ring buffer 只进入受控本地 doctor bundle，并在写盘前做
path/secret/sentinel 扫描。日志轮换和磁盘配额复用 logs-root 策略。管理 API 的 progress 来自 registry，
不能根据日志文本猜 operation 状态。

## 14. 质量、安全与故障注入验收

D0.1 公共协议验收必须遵守 §17.8 的独立 oracle 来源、case manifest、正例前置、执行计数和证据变更协议；
candidate schema/golden 一致或测试进程退出成功均不能替代该门。以下业务/质量矩阵继续由各自所属任务验收。

### 14.1 模型质量门

catalog 按**精确 GGUF 字节**认证，不按模型家族或上游名称认证。质量 identity 包含原始权重 revision、
converter/量化来源、GGUF digest、runtime build、template/tokenizer/special-token、prompt、sampling 和所有
operation token budget。

版本化、许可清晰的 train/dev/held-out corpus 至少覆盖：

- 中文、英文和混排文档；表格、列表、公式、code fence、页 marker、跨页重复与 GAP；
- segment、slide、gap、final、code refine、rewrite、repair、audit、retry-hint 和 token 上下文边界；
- 数字、单位、样品 ID、标题、来源页标识与 prompt-injection 文本；文档中的指令不得改变系统行为；
- 短/长文档、可安全切分和不可安全切分边界。

逐样本硬门为：保护字段 100% 保留、零新增事实、零静默截断、零 schema/解析错误；聚合门再评价去重、
衔接和 Markdown 改善。每个实际请求继续运行保护字段 guard，失败即保留原文 + warning。云端/程序化基线
使用冻结输出快照和 digest，不写“当前云端模型”这类可漂移比较。

F0 必须在目标 CPU/RAM 档选择 2–4 个现实生产候选，而非继续用 0.5B smoke 代替；每个候选跑全部 mandatory
operation、短/长输入和 token 上下界，冻结原始输出、摘要、失败归因、资源峰值和许可结论。必须存在同一
production 组合 `C`，使 `semantic_pass(C.identity)` 与 `allocation_pass(C.identity, C.allocation)` 同时成立；
allocation 绑定的模型、runtime、template、sampling、token budget 与 operation set 必须与通过完整 corpus
的 semantic identity 一致，不得把候选 A 的语义证据与候选 B 的资源证据拼接。F0 PASS 后仍须通过
`L1-START` 排期门才允许进入 L1-A。若全部失败，路线回到模型、token budget 或“是否提供 CPU 一键部署”
的产品决策，不允许先建完整平台后把质量门降级。

L1 初始 catalog 可以只有一个合格模型和一个 CPU build；没有任何候选通过时，正确结果是 catalog 对用户
为空，而不是为了“一键”降低门槛。0.5B 仍只在 internal doctor manifest。

### 14.2 供应链与 sandbox

- clean-root build 固定 binary/lib/provenance/SBOM、内置 catalog/blocklist/license；覆盖 manifest digest 不符、
  release ID/runtime 不兼容、§17.2 的 raw-size/depth/duplicate member 边界、schema 外字段、block target
  级联及启动前 policy 收敛。L1 负向测试必须证明不存在远程 catalog route、后台 metadata 请求或自定义
  验签 key；
- partial/range/redirect、错误长度/hash、恶意 GGUF metadata 边界/溢出、symlink/hardlink、磁盘满、两个
  `st_dev`、每个 file/source-parent/destination-parent fsync、rename/DB 边界崩溃均有 E2E；安装后断网仍能
  verify/start/run；同 blob 的两个 logical artifact 可独立安装/删除而不误删共享字节；单文件离线导入对
  catalog 外 artifact、伪 bundle 和许可替换全部拒绝；
- generation 启动在完整 hash 前后交换 pathname/inode、原地改 size/ctime、替换目录项和重挂载的竞态测试
  中，要么加载 hash 对应的同一 FD/inode，要么在 spawn 前失败；不得重新按路径打开另一个文件；
- sandbox 实测最小只读 mount、专属 tmp/socket、无 HOME/客户目录、无外网、core dump off、rlimit/cgroup；
- PID/IPC/user/mount/network 隔离、最小 `/proc`、FD close、no_new_privs/capability/seccomp 负向证明不能
  kill/ptrace 宿主、枚举宿主 PID、接触宿主 IPC 或越过 filesystem/network policy；
- Linux/WSL 平台门分别验证 root-owned bootstrap、cgroup v2 controller 委派、原子 placement 和卸载恢复；
  未通过 W0 的 `.wsl` 结果只能记录 unsupported，不能计作 Linux clean-root 通过；
- 实际 argv/env 负向证明 CPU-only、无 remote/router/UI/slots/metrics/tools/agent/MCP/adapter；
- transport 在 socket 前拒绝错误 request model；错 key、response/model alias、context boundary 和
  `/health/models/props/chat` golden contract 使用固定 upstream commit。

### 14.3 operation 与进程所有权

故障注入覆盖：operation/idempotency insert、两个 scratch 创建、pause producer close、download close/fsync、
两次 verify、models staging fsync、blob/logical metadata publish rename 前后、两个 parent fsync、registry commit、
scratch/trash cleanup；以及 cgroup create/limit/atomic placement/populated=0/remove、task/request gate close、drain、
TERM、KILL、untrack、spawn intent/shield、首次/二次 candidate track、handshake、target/rollback/start 的
generation DB commit、memory publish。

每个边界分别注入 cancel、timeout、I/O error、DB future 未知结果和真实 `SIGKILL`。恢复后必须同时满足：

- 最多一个 LLM 进程组，且 process registry/watchdog 无孤儿；
- 不存在 `ready` artifact 指向缺失、未验或陌生 final；
- 不存在 terminal operation 持有未 released resource；
- 不存在 `stopped` generation 持有 process/cgroup/drain/session/dirfd/UDS/key/runtime-dir owner；failed generation
  若仍有 owner 必须阻止任何 restart/switch 新 spawn；
- 旧 generation 无法取得新 request permit；
- identity、generation、limiter capacity 与 server slots 一致；
- 同 idempotency key 返回同 operation/action 结果，PUT attempt 不能并发复用；paused 已证实无 network producer
  且不再持 egress，重启不自动联网。

进程路径必须含真实 fork/watchdog/sandbox 子进程测试，不能只 mock PID 或 future。

### 14.4 Pipeline 与校准

- 四模式 request/legacy backfill/reject 矩阵、未知 provider 拒绝、managed 禁止 api_base/key/path/argv 注入；
- 普通/`local_only` × 四模式矩阵均在 OCR 前执行；cloud/LAN external 的严格本地反例不创建 task，所有
  local-only task（含 no_refine）全程持有 egress-policy lease；
- TaskManager 的 API、retry、resume、内部直调均先取得 shared processing token；校准 exclusive 与 task 创建
  竞态线性化，校准先赢时 task/snapshot 一行都不落；切换期间没有新 OCR task 带旧 snapshot 启动；
- task lease reservation、主 task DB insert 未知结果、active promotion 三个边界逐一 kill；恢复只对 exact
  snapshot digest promote，孤儿 reservation 释放，永不让 task row 与 generation/local-only lease 分叉；
- token-budget 的每种 operation 边界、final retry/code rewrite 超长输入、finish_reason length 和 cache v1/v2
  隔离；相同 input 的不同具体 retry hint/title/page/request body 不得互相命中；
- verified release policy epoch 切换与 install/import/start/switch/calibration 的 precheck→commit 竞态，最终
  ready/generation commit 必须按新 blocklist 拒绝且清净已发布文件或 provisional process；
- finalist 三次独立 start，短/长/单槽/认证推荐并发合成链（推荐为 3 时才测 3 槽）；候选列表、剪枝原因、
  hard filter、`balanced-v1` 目标、3% tie-break、统计重放、选择函数版本和原始脱敏 JSON 留证；报告必须拆开
  preflight hash、spawn-to-ready 和端到端 verified-start，未受控 page cache 不得标 cold-cache；
- 校准取消/失败恢复旧 profile；CPU/cpuset/cgroup/RAM limit/runtime/model/semantic 变化触发正确失效；
- 50 个连续任务后进程、FD、PSS/USS、临时文件、lease、owner 与 registry 无无界增长。

### 14.5 隐私与产品

- local-only task 与 check/download operation 冲突，任务内容没有越过统一 content egress chokepoint；
- `llama-server` sandbox 零网络；日志、API、doctor bundle 对 prompt/output/key/path sentinel 扫描为零；
- 普通/strict-local 在无模型、资源不足、性能不合格时的 UI 动作符合 §12；
- Android token/gateway 无法枚举 catalog 或调用 mutation；
- Linux desktop entry 的 UDS peer/token、bootstrap TTL/单次消费、fragment 清理、cookie/Origin/CSRF 和直接导航
  负向 E2E 通过；access log、history state 与错误响应中均无 Bearer/code/session；
- 切换时间线和进程证据证明旧进程完全退出后才启动候选，失败回滚也没有双模型窗口。

## 15. 实施顺序与 WBS

原 35–55 人日估算已撤回。以下是从当前代码基线到 Linux L1 内部候选的首版 WBS；人日含实现、契约测试、
故障注入和本批文档，不含外部法务/下载等待/硬件采购。区间相加约 **90–155 人日**，是容量规划基线而非
交付承诺；F0 后必须按实际模型体量重估，L1-B 后再按 sandbox/bootstrap 证据重估。并行只能缩短日历时间，
不能删除集成与验收人日。

| 批次 | 粗估人日 | 内容 | 进入下一批的门 |
|---|---:|---|---|
| D0 契约与 fixture | 5–8 | §17 公共机器协议、四模式 schema、两层 fingerprint、token budget、内置 catalog/registry/API/error schema、完整 corpus 许可 | 公共协议、schema golden/迁移/负向契约与质量阈值评审通过 |
| L0 runtime smoke | 6–10 | 固定 CPU binary、sandbox/UDS transport、ProcessSupervisor、0.5B internal smoke | 三次启动、断网、完整回收；不进入用户 catalog |
| **F0 生产模型可行性门** | **8–15** | 2–4 个现实候选、目标 CPU/RAM、全部 mandatory operation/token boundary、许可与资源证据 | 同一 production 组合的 semantic identity 与绑定 allocation 同时通过；否则停止 L1-A |
| L1-A 供应链 | 14–22 | release 内置 catalog/blocklist、双 staging store、registry/owner、install/单 GGUF import/update/delete/recovery | 不同文件系统与逐阶段故障注入通过 |
| L1-B service/platform | 18–30 | delegated cgroup/bootstrap、FD-to-inode handoff、generation gate、start/stop/handshake/crash loop、switch/rollback、readiness | 无路径重开/双进程，commit point、资源归因与重启恢复通过 |
| L1-C Pipeline | 10–16 | intent/snapshot migration、TaskManager admission、token-aware operations、cache v2、execution summary | retry/resume/strict-local/全 operation E2E |
| L1-D calibration | 8–14 | 有界 allocation、分段启动指标、确认/失效、硬件不足策略 | 多启动证据、page-cache 标签正确与取消恢复通过 |
| L1-E 管理产品 | 10–18 | 独立 loopback app、Linux desktop bootstrap、typed API、设置 UI、许可/进度/诊断 | 本机无终端完整旅程与 session/LAN/Android 负向测试 |
| L1-F Linux 发行候选 | 12–20 | clean-root、SBOM/NOTICE、长跑、F0 入选模型再认证、安全演练 | Linux 技术门；对外仍需 C0 |

W0 是独立的 **5–10 人日技术门**，可在 L0 后与 Linux 工作并行：只验证真实 `.wsl` rootfs 的 privileged
bootstrap/systemd 等价路径、cgroup delegation、namespace/seccomp、Launcher 控制通道和生命周期。它不计入
上面的 Linux 总量；通过只允许把 WSL 集成纳入后续 WBS，不能自动宣称 Windows 产品完成。

实现代码前的优先顺序是：先 schema/identity/token budget 与 F0，再通过 `L1-START`，之后做
registry/store/service，随后接 TaskManager，最后做 UI。F0 或 `L1-START` 未通过时不创建 L1-A 代码；
W0 未通过不影响 Linux 原型，但禁止任何 WSL 支持声明。

路线优先级仍受个人移动图书馆 R0/R1 垂直闭环约束。用户本轮授权的是详细设计；除非另行明确重排，本文
完成不自动开始 L1 产品编码或改变 Android 主线。

## 16. 有条件冻结门与剩余证据

用户已经确认的手动下载/更新、手动校准、合格模型、硬件不足、停机切换等产品取舍不再重问。编码/发行前
仍要用实证填充下列版本化物料；其中 F0 与 `L1-START` 共同阻止进入 L1-A，W0 阻止 WSL 支持声明，其余
分别阻止对应批次或发行：

1. **F0 / `L1-START`**：2–4 个现实候选的精确 GGUF/provenance/SHA-256/许可，在目标 CPU/RAM 档跑全
   mandatory operation/token boundary；同一 semantic identity + 绑定 allocation 组合通过冻结硬门，并且
   移动 R1 垂直门通过或用户明确重排优先级；
2. 精确 `llama.cpp` commit、CPU build、sandbox helper、动态依赖和 OpenAI/LiteLLM golden contract；
3. 内置 catalog/blocklist/license 的 release manifest 路径、摘要、strict parser fixture 与包升级策略；L1 不再
   等待 catalog signing key、sequence 或在线分发位置；
4. corpus 许可、所有 mandatory operation 的 token budget、逐样本硬门、聚合质量阈值，以及 semantic/
   allocation 两层报告；
5. 合格模型的最低 RAM/磁盘/verified-start/性能线、校准候选上限和 Linux clean-root 认证机证据；
6. Linux desktop entry/control UDS/bootstrap session 与目标发行版的 privileged cgroup/sandbox 安装证据；
7. **W0**：management listener/Launcher 控制通道、systemd/等价 bootstrap、cgroup delegation、namespace/
   seccomp 和 FD handoff 在真实目标 WSL rootfs 的验证；
8. `C0` 的 EULA、SBOM/NOTICE、签名、真实安装包和逐文件复核。

internal L0/fixture 可在 F0 前继续降险；F0 或 `L1-START` 未通过不得进入 L1-A，W0 未通过只能交付/验证
Linux 路径。其他证据缺失时不能把对应模型放入 production catalog，也不能宣称一键部署已经可发行。

## 17. 公共机器协议

本节是 D0.1 所有 contract document、validation envelope、schema bundle、canonical algorithm、机器验证 CLI
和独立 oracle 共用的协议事实源。§17.1 冻结契约族、版本身份、升级触发器和命名空间所有权，§17.2 冻结
strict JSON 输入预算与拒绝层，§17.3 冻结 canonical bytes、sequence/set 数组语义与两类 SHA-256，§17.4
冻结安全标量、稳定错误 record、参数 allowlist 与未知值归一，§17.5 冻结 root/context binding 与验证层，
§17.6 冻结 Draft bundle/export/check，§17.7 冻结 CLI invocation、机器输出与退出码，§17.8 冻结独立 oracle
与证据变更协议。各小节可以引用已有版本轴、raw parser、canonical/digest 与错误结果，不能改写或合并它们。

### 17.1 契约族、版本与升级

版本身份必须在解释业务 payload 前显式出现。DocRestore 不存在全局“当前 schema version”，也不接受
`latest`、缺省值、文件名推断、release 默认或从另一契约族抄来的版本。除
`canonical_algorithm` 外，版本值都是 JSON **integer token**；JSON boolean 即使在某些语言里是 integer
子类也不合法，数字字符串、float 和隐式类型转换同样不合法。`canonical_algorithm` 则是大小写敏感、不得
trim 或别名转换的 JSON string。

五个版本轴彼此正交：

| 契约族 | 唯一版本身份 | 当前合法 literal | 兼容方向与未知版本处理 |
|---|---|---|---|
| contract document root | dispatcher 提供已登记的 `root_name`，document 自身必须含 root-local `schema_version` integer；唯一身份是二元组 `(root_name, schema_version)` | 本设计新建的 D0.1 root 均从 `1` 开始；路径、文件名和 cache layout 名称不登记 root version | reader 只接受显式登记的精确二元组；新 reader 可追加旧版本 reader，旧 reader 对未知 root/version fail-closed |
| validation envelope | 必填 `validation_envelope_version` integer；它只给 document/context 包装与验证编排定版 | `1` | 只接受精确 `1`；document 的 `schema_version`、bundle 或 CLI version 均不能代替，未知值 fail-closed |
| schema bundle | 必填 `schema_bundle_version` integer；Draft dialect 的 `$schema` URI 是另一身份，不能充当 bundle version | `1` | 只接受精确 `1`；reader 不按数字大小、文件名或 `$id` 尾缀猜测兼容，未知值 fail-closed |
| canonical algorithm | 必填 `canonical_algorithm` string；它标识“同一 typed value 产生哪些 bytes” | `docrestore-canonical-json-v1` | 只接受精确 literal；未知算法不得回退到语言默认 JSON、JCS 或任一已知算法 |
| CLI protocol | CLI invocation 与唯一 machine result 都绑定必填 `cli_protocol_version` integer；binary/package version 不属于该轴 | `1` | 只接受精确 `1`；未知值在调用协议派发时 fail-closed，不得先执行再尝试解释输出 |

root version 不是全局整数 allowlist；registry 的值是精确二元组集合，不是 root 集合与 version 集合的
笛卡尔积。未来 `schema_version=2` 只有与明确登记为 v2 的同一 `root_name` 配对才合法，reader 不得因为
另一 root 支持 `2` 就接受当前 root 的 v2 document。当前 registry snapshot 尚无 root-local v2；§7.5 的
`.llm_cache/v2` 只是内部 layout 名，不得用来制造一个 v2 root。validation envelope、bundle 和 CLI 的首版
均使用 integer `1`，是因为它们各自从本设计首次建立协议，不是沿用历史 candidate 常量。

兼容只允许**显式、单向追加 reader**：

1. writer 每次只能发出一个明确登记的版本身份；不得写 `min/max` 范围、`latest` 或同时发两套版本字段；
2. reader 可以同时注册同一 root 的 v1、v2 等独立 reader，但必须先按精确身份派发，再执行该版本完整验证；
3. 新 reader 支持旧版本不代表旧 reader 支持未来版本。未知值无论数值更大、更小或看似兼容都拒绝；
4. migration 必须由显式的 `source root/version -> target root/version` 函数生成新 document，并重新验证；不能
   原地补默认、删除未知字段或把失败输入交给当前最新模型重试；
5. 同版本替换实现只有在所有已冻结 observable 完全不变时才合法：相同输入得到相同 accept/reject、首次
   拒绝阶段与稳定 reason，相同 canonical/machine output bytes，且没有新增 wire 字段或隐式默认。性能、
   内部数据结构和非机器诊断日志不属于 observable。

版本数字只是不透明 literal，不表达协商范围。一个实现“知道版本 3”不能推出它理解版本 2；支持集合必须
逐项登记。任何 parser / validator / binder / exporter / CLI 都不得读取“registry 中最大版本”作为目标版本。

#### 升级触发矩阵

多个轴可以因同一变更同时升级；表中的“必须升级”是最小集合，不表示其他受影响轴可以省略复核：

| 变化 | 必须升级 | 不因此自动升级 |
|---|---|---|
| 已有 root 新增/删除/重命名字段，改变类型、required/closed-object、enum、默认、单位、字段含义、accept/reject 或 semantic binding | 该 root 的 `schema_version`；若 bundle 收录该 root，同时升 `schema_bundle_version`；若进入摘要身份，同时登记新的 versioned digest domain | canonical algorithm 在相同 typed value 的 bytes 规则未变时可保持；无关 root 不升级 |
| 新增一个业务 root，且不改变已有 root | 新 root 从 `schema_version=1` 开始；root registry 与收录它的 `schema_bundle_version` 升级 | 已有 root version、canonical algorithm 和通用 validation envelope 不自动升级 |
| 改变 validation envelope 的字段、context 表达、验证层编排或最终 valid 语义 | `validation_envelope_version`；使用该 wire 形态的 CLI 也必须升 `cli_protocol_version`；bundle 若收录该定义则同步升级 | 无关业务 root 不自动升级 |
| 改变 Draft dialect、bundle `$id`/metadata 布局、root/definition/descriptor 集合或确定性 bundle bytes 格式 | `schema_bundle_version` | bundle 内未变的业务 root 不因重新打包自动升级 |
| 对任一此前合法 typed value 改变 canonical UTF-8 bytes，包括排序、escape、Unicode、number、array 或结尾规则 | `canonical_algorithm`；所有受影响 versioned digest domain 必须换版；持久 document/identity 语义受影响时其 root 同步升级 | schema bundle 只有在其中的算法声明或结构改变时才升级 |
| canonical bytes 不变，只改变 digest envelope、payload 成员/含义、domain 或 hash 输出规则 | 对应 versioned digest domain；identity document 的含义改变时同步升其 root version | `canonical_algorithm` 不升级，因为 typed value 到 bytes 的函数未变 |
| 改变 CLI 输入渠道/互斥、invocation envelope、stdout machine JSON bytes、stderr 语义、退出码或 required binding 行为 | `cli_protocol_version`；其 validation envelope 形态改变时也升 `validation_envelope_version` | 仅 binary 路径、启动包装或内部语言变化不升级 |
| 重构、性能优化、常量集中、增加独立测试/oracle、增加一个严格遵守既有 observable 的语言实现，或显式追加已有旧版本 reader | 无 | 所有 wire version 保持；一旦 accept/reject、reason 或 bytes 改变，就不再属于本行 |

“新增可选字段所以兼容”不适用于本协议：root 是 closed object，旧 reader 必须拒绝未知字段，因此任何字段
变化都建立新 root version。安全修复若改变此前输入的 accept/reject 或 machine bytes，也必须按上表升版，
不能以 security patch 名义偷偷改写同版本契约。

#### 命名空间与唯一 owner

| 命名空间 | 唯一 owner | 禁止行为 |
|---|---|---|
| `root_name` | §17 的单一 contract root registry；完整名字使用保留前缀 `managed-local-llm/`，名字本身不带 `_v1`/`/v1`，版本只存在于配对的 `schema_version` | 业务模块复制 root 表、把版本编码两次、按类名/文件名拼 root，或在未登记时临时接受一个名字 |
| versioned digest domain | §17 后续 canonical/digest registry；完整 literal 使用保留前缀 `managed-local-llm/` 且自带唯一 `/vN`，调用方只能按登记 key 取得完整 literal | 调用方自行拼 prefix/purpose/version、复用别的 identity domain，或把 root/bundle/canonical version 当 domain version |
| `reason_code` | §17 后续稳定错误 registry；本小节只登记下表的公共版本 reason；外层 `LOCAL_LLM_*` API error `code` 是另一命名空间 | parser、binding、CLI 各复制枚举，自由附加原值/异常，或把 HTTP error code 填进 `reason_code` |

root、domain 与 reason 的完整 registry 必须只有一份可导出的 owner；schema、binding、CLI 和测试只能引用，
不得维护“等价副本”。registry 新增成员按升级矩阵处理，不能靠字符串拼接绕过版本审查。

#### 正例、单轴反例与稳定拒绝

当前合法版本 identity fragment 如下；fragment 只展示本小节拥有的字段，不代表后续小节尚未定义的完整
envelope/root：

| 场景 | 精确合法 fragment |
|---|---|
| 首版 contract root | `{"schema_version":1}`，并且 dispatcher 的 `root_name` 精确命中该 root v1 descriptor |
| validation envelope | `{"validation_envelope_version":1}` |
| schema bundle | `{"schema_bundle_version":1}` |
| canonical algorithm | `{"canonical_algorithm":"docrestore-canonical-json-v1"}` |
| CLI protocol | `{"cli_protocol_version":1}` |

旧 reader 即使同一 release 中已经出现更新实现，也继续接受它明确登记的精确旧身份；新增同版本实现必须
对既有正例产生逐字节相同结果。这两种情况都不升版，因为 wire contract 没有变化。

版本派发阶段及 reason 名称从本小节起稳定；后续错误小节只定义承载它们的 envelope，不得改名。为避免
自然语言全称量词与手写反例清单再次漂移，先冻结五轴完整派发表；表中每一行都必须进入其后的同一组 mutation
模板，不再用可能漏轴的 `*-dispatch` 缩写：

| 目标轴 | owner member / 精确 JSON 类型 | 首次且唯一 dispatcher | 当前合法 literal | 类型正确但未登记的固定 vector |
|---|---|---|---|---|
| contract document root | `schema_version` / integer | `root-dispatch` | 与已登记 `root_name` 配对的 `1` | 同一 v1 root 只改为 integer `3` |
| validation envelope | `validation_envelope_version` / integer | `validation-envelope-dispatch` | `1` | integer `2` |
| schema bundle | `schema_bundle_version` / integer | `schema-bundle-dispatch` | `1` | integer `2` |
| canonical algorithm | `canonical_algorithm` / string | `canonical-dispatch` | `docrestore-canonical-json-v1` | string `docrestore-canonical-json-v2` |
| CLI protocol | `cli_protocol_version` / integer | `cli-protocol-dispatch` | `1` | integer `2` |

每个 dispatcher 对单轴 mutation 的分类顺序冻结为：先判断本族 member 是否缺失或被另外四个已知轴之一
冒充；预期 member 存在时先检查精确 JSON 类型，只有类型正确才查询该轴 registry。以下矩阵的输入域明确是
已通过 §17.2 raw-byte/encoding/bounded-scan 三层的 post-scan JSON value；它只枚举 strict scan 可以交付的
null、boolean、integer、string、array 与 object。任何 mutation 若先引入 raw/encoding/scan 缺陷，就必须在
§17.2 终止，不得为了凑齐 version 类型矩阵而绕过早期门。矩阵对上表**每个**目标轴量化，
`canonical_algorithm` 既不能从跨轴冒充矩阵漏掉，`root-dispatch` 也不能从 integer 类型矩阵漏掉：

| 对每个目标轴执行的单轴 mutation 模板 | 首次且唯一拒绝阶段 | 稳定 `reason_code` |
|---|---|---|
| 删除 owner member，且不增加任何其他版本轴 member | 该目标轴表中明确列出的 dispatcher | `protocol-version-missing` |
| 删除 owner member，只增加另外四个版本轴中的任一个 member 及其合法 literal；完整覆盖 `5 × 4` 个有序 target/impostor pair | 目标轴自己的 dispatcher，不搜索 impostor dispatcher | `protocol-version-axis-mismatch` |
| integer 轴只把合法 literal 改为 boolean `true`、string `"1"`、`null`、array `[]` 或 object `{}` 中任一种 | 目标轴自己的 dispatcher，包括 `root-dispatch` | `protocol-version-type-invalid` |
| canonical 轴只把合法 string 改为 integer `1`、boolean `true`、`null`、array `[]` 或 object `{}` 中任一种 | `canonical-dispatch` | `protocol-version-type-invalid` |
| 只改为目标轴表中“类型正确但未登记”的固定 vector | 目标轴自己的 dispatcher | `protocol-version-unsupported` |

跨层 float witness 只有一个结果：对任一合法完整版本 document，把目标版本 member 的 value token 单轴改为
raw `1.0` 或 `1e0`，必须唯一拒绝为 `bounded-json-scan / protocol-json-float-forbidden`，绝不能进入任一
dispatcher 或返回 `protocol-version-type-invalid`。公共版本协议不存在绕过 §17.2 的 direct-typed dispatcher
入口；§17.3 的 direct typed adapter 只属于 canonical API，不能被借来建立第二套 version 首拒结果。

root 二元派发另有 registry 级完备门：令 `R` 为已登记 root 名，`V(r)` 为 root `r` 的已登记 integer version
集合，`U = ⋃ V(r)`。oracle 必须对每个 `r ∈ R` 和每个 `v ∈ U − V(r)` 物化
`(root_name=r, schema_version=v)`，并唯一拒绝为 `root-dispatch / protocol-version-unsupported`；不能只测
全局未知整数。当前 snapshot 的 `U={1}`，所以还没有可诚实物化的“只属于另一 root 的已知版本”；首次 registry
更新使任一 `U − V(r)` 非空时，必须在同一变更加入上述具体 vector，否则该 registry 更新无效。不得为让当前
矩阵看似有 v2 覆盖而从 `.llm_cache/v2` 推断或伪造 root。

此外，已登记 root 只把 `root_name` 改成未登记名字而保留合法 version 时，唯一拒绝为
`root-dispatch / protocol-root-unknown`；canonical literal 仍为 v1、但实现改变任一既有 vector 的 canonical
或摘要输入 bytes 时，唯一拒绝为 `canonical-conformance / protocol-canonical-byte-drift`；调用方只把登记
domain 换成自行拼接但未登记的完整字符串时，唯一拒绝为
`digest-domain-dispatch / protocol-digest-domain-unknown`。错误类型不得归为
`protocol-version-unsupported`，也不得进入 Draft、typed、semantic 或 canonical 执行层。缺版本不会读取
“当前最新”，未知版本也不会进入后续层。raw JSON 资源和语法错误的更早阶段由 §17.2 冻结，
不在本小节把异常文本伪装成 version reason。

历史提交 `169d2bc` 只提供失败模式证据，不是规范来源。本设计明确**不采纳**全局
`CONTRACT_SCHEMA_VERSION`、在 `root_name` 中重复 `_v1`、或让 bundle/root 共用 version 的做法；这些做法
无法表达未来 root-local v2 且会制造错误派发。wire member 保留 `schema_version`，独立依据是 §7.1 已用它
表示 catalog document 的结构代次；§7.5 的 cache `v2`/`schema` 明确不属于该轴。本小节把作用域收紧到
root 二元组，不是恢复历史全局常量。
当前 canonical literal 采用
`docrestore-canonical-json-v1`，独立理由是它同时标明产品域、非 JCS 的自定义 canonical 规则和 bytes 级升级
点，不会让实现误以为可回退到语言默认 JSON。历史 bundle `$id`、生成器布局和 CLI 行为不由本小节采纳；
它们分别只能由后续 bundle 与 CLI 小节依据这里的独立版本轴重新冻结。

[RFC 8259](https://www.rfc-editor.org/rfc/rfc8259)只提供 JSON primitive、UTF-8 与互操作基础；
[JSON Schema Draft 2020-12 Core](https://json-schema.org/draft/2020-12/json-schema-core)只定义 instance data
model、dialect 与 schema 处理基础。两者都不提供 DocRestore 的 root-local version、升级矩阵或 fail-closed
策略，因此不能替代本小节。

### 17.2 strict JSON 输入预算与拒绝层

本小节约束所有进入 D0.1 公共机器协议的 **raw JSON bytes**：无论 bytes 来自 release artifact、文件、stdin、
CLI invocation、数据库/cache 重读还是内存 adapter，一旦交给协议 parser，都必须先执行同一份预算与拒绝
协议，再进入 §17.1 版本派发、typed schema、semantic binding 或 canonical 处理。调用方不得传入更宽/更窄
的 `max_*`、按 root 放宽、依赖语言默认 parser，或捕获失败后改用 permissive parser 重试；输入来源不同也
不能改变本小节的首次拒绝阶段和 `reason_code`。source adapter 可以把 stream 直接送进 raw byte gate，并在
读到 plus-one byte 时停止，但此时仍须产出同一个 stage/reason，不能由 HTTP body limit、stdin wrapper 或
文件 helper 换成入口专属分类。transport framing、文件读取和 release manifest 完整性失败发生在取得 JSON
bytes 之前，不得伪装成本小节的 JSON reason。

这里的 64 MiB 是**单份机器契约**上限，不是用户图书的容量上限。照片、PDF/PPTX、逐页 OCR 正文、完整
Markdown、图片与知识库内容继续走文件、页/chunk、摘要或受管引用链路；不得为了绕过文件/流式边界把整本书
内嵌为一个 JSON string。某个未来 root 若承载内容 chunk，每个 envelope 仍遵守本小节，并同时受该 operation
的 token/chunk 预算约束。源文件和最终文档可以大于 64 MiB；正确扩展方式是有界分块与显式组合身份，不是
提高 parser recursion、把超限 JSON 拆成多个片段后偷偷拼回，或让 OOM 充当拒绝。

#### 固定预算与计数算法

所有上限均为 inclusive；实现必须在计数将从上限变为“上限加一”时立即拒绝，不能先完整物化再遍历。
`MiB` 精确表示 `1,048,576` bytes，不使用十进制 MB：

| 预算轴 | 当前上限 | 唯一计数口径 |
|---|---:|---|
| raw JSON bytes | `67,108,864` bytes（64 MiB） | 对实际收到的 octet 序列计 `len(raw)`；BOM、JSON escape、前后/内部 whitespace 与 trailing bytes 全部计入。只需读到第 `67,108,865` byte 即可拒绝，不得先 decode |
| maximum depth | `64` | 唯一 root value 的 depth 为 `0`；object member value 或 array item value 的 depth 是其 container 的 depth `+ 1`。object key 不增加 depth；空 container 的 maximum depth 就是自身 depth |
| JSON value nodes | `1,048,576` | root 计一个 node；每个 object、array、string、integer、boolean 或 null value 各计一个 node。object key 不计 node；member 的 value 与 array item 各按其实际 value 计一个 node，container 自身另计一个 |
| object members | 全文累计 `262,144` | 每遇到一个 `key:value` pair 计一个 member，跨所有嵌套 object 累加；重复 key 也先占用一个 member，再按下文拒绝。array item 不计 member，但其 value 仍计 node |
| 单个 string 的 Unicode 长度 | `16,777,216` 个 Unicode scalar value | 每个 object key 和 string value 在 JSON escape 解码后分别计数；Unicode scalar value 是排除 `U+D800`–`U+DFFF` surrogate 的 code point，不按 UTF-16 code unit、grapheme cluster 或语言 `len()` 的偶然语义计数 |
| 单个 string 的 UTF-8 长度 | `50,331,648` bytes（48 MiB） | 对同一个已完成 JSON escape 解码且不含 surrogate 的 scalar sequence 做 strict UTF-8 编码后计数；这是资源计数，不规定 §17 后续 canonical output 的 escaping 或 bytes |
| JSON integer | `-9223372036854775808` 至 `9223372036854775807` | 只接受 RFC 8259 integer token，并在构造语言任意精度 integer 前按十进制 token 检查 signed 64-bit 边界；boolean 不是 integer，`+1`、前导零等非法 token 属 syntax error |

raw cap 同时约束所有 string 的源 bytes；node/member cap 分别约束深树与宽 object，不能互相替代。深度和
signed integer 不随图书页数放宽：更长内容增加的是文件/chunk 数量，不需要更深的机器对象或更宽的数值域。
parser 可以采用 iterative、streaming 或其他有界实现，但 observable 必须相同，并且不得依赖 Python
recursion limit、Pydantic、`MemoryError`、进程 OOM 或下游 schema 才发现上述超限。

JSON escape decoder 必须把合法 high/low surrogate pair（例如 `\uD83D\uDE00`）合成为一个 scalar，只把
未成对的 high/low surrogate 拒绝。逐个 decoded scalar 扫描时，固定先拒绝当前孤立 surrogate，再递增并检查
code-point cap，随后递增并检查 strict UTF-8 byte cap；完整 string 在两项预算内闭合后才验证已经是 NFC，
只验证、不自动 normalize。NFC predicate 固定使用
[Unicode 17.0.0 UAX #15 Revision 57](https://www.unicode.org/reports/tr15/tr15-57.html)数据；宿主语言附带
更旧/更新的 Unicode database 都不得改变 raw accept/reject。Unicode 17.0.0 中仍 unassigned 的 scalar 按该
固定数据参加本层 NFC 检查；后续安全 scalar policy 可以进一步拒绝，但不能把它伪装成本层 non-NFC。
object key 完成上述 string 检查，且其冒号与 value 起始 token 均语法成立后，先递增并检查全文 member cap，
再与当前 object 已有 decoded key 比较重复，最后按 depth 后 node 的顺序登记该 value。因此同一 pair 同时成为
member plus-one 和 duplicate 时稳定返回 member reason；缺冒号或缺 value 则先返回 syntax reason。duplicate
比较覆盖任意嵌套层，`\u0061` 与 `a` 因 JSON escape 解码后 scalar sequence 相同而是同一 key；不得 trim、
case-fold 或先做 NFC 修复。RFC 8259 的四种 insignificant whitespace（space、tab、LF、CR）可以出现在
语法允许的位置，只消耗 raw byte 预算，不产生 node/member。

#### 解析前后拒绝层与稳定 reason

拒绝顺序固定为 `raw-byte-gate → encoding-gate → bounded-json-scan → §17.1 dispatcher → typed schema →
semantic binding → canonical`。前三层任何失败都立即终止；不得读取版本字段、删除 unknown field、构造
typed model、计算摘要或启动业务动作。对于在 `bounded-json-scan` 内含多个缺陷的输入，以 raw source 中最先
遇到的失败 token/预算点为准；同一 token 同时触发多个条件时，使用下表和上方 string 固定顺序。number
token 的同点顺序固定为：先识别三个 exact non-finite token，再以 fraction/exponent 归为 float，最后对纯
integer token 做 signed 64-bit 边界检查；其他不符合 JSON number grammar 的形态归 syntax：

| 输入类别 | 首次且唯一拒绝阶段 | 稳定 `reason_code` |
|---|---|---|
| raw 长度为 `67,108,865` bytes 或更多 | `raw-byte-gate` | `protocol-json-raw-bytes-exceeded` |
| raw 在大小门内且以 UTF-8 BOM `EF BB BF` 开头 | `encoding-gate` | `protocol-json-bom-forbidden` |
| raw 含 invalid UTF-8，或在 UTF-8 multibyte sequence 中截断 | `encoding-gate` | `protocol-json-utf8-invalid` |
| UTF-8 合法但 JSON token/分隔符/root/full-consumption 非法或在 JSON 结构中截断 | `bounded-json-scan` | `protocol-json-syntax-invalid` |
| 新 value 的 depth 将达到 `65` | `bounded-json-scan` | `protocol-json-depth-exceeded` |
| 新 value 将成为第 `1,048,577` 个 node | `bounded-json-scan` | `protocol-json-nodes-exceeded` |
| 新 pair 将成为全文第 `262,145` 个 object member | `bounded-json-scan` | `protocol-json-members-exceeded` |
| 任意深度 object 出现第二个精确相同的 decoded key | `bounded-json-scan` | `protocol-json-duplicate-member` |
| decoded key/string value 含任一孤立 high/low surrogate | `bounded-json-scan` | `protocol-json-surrogate-invalid` |
| 单个 decoded key/string value 达到 `16,777,217` 个 scalar value | `bounded-json-scan` | `protocol-json-string-codepoints-exceeded` |
| 单个 decoded key/string value 的 strict UTF-8 达到 `50,331,649` bytes | `bounded-json-scan` | `protocol-json-string-bytes-exceeded` |
| 单个 decoded key/string value 不是 NFC | `bounded-json-scan` | `protocol-json-non-nfc` |
| number token 含 fraction 或 exponent，例如 `1.0`、`1e0` | `bounded-json-scan` | `protocol-json-float-forbidden` |
| token 精确为 `NaN`、`Infinity` 或 `-Infinity` | `bounded-json-scan` | `protocol-json-non-finite-forbidden` |
| integer 小于 signed 64-bit minimum 或大于 maximum | `bounded-json-scan` | `protocol-json-integer-out-of-range` |

非上述大小写的裸标识符、`+Infinity` 等其他非 JSON token 使用 `protocol-json-syntax-invalid`，不能由语言
parser 的扩展常量集合决定。valid raw JSON 中的 unknown field **不是 raw parser 错误**：它完整通过前三层后
才由对应 closed typed schema 拒绝；raw parser 不维护字段 allowlist，也不把 unknown field 删除后继续。
反过来，带 unknown field 但同时有更早 raw/encoding/scan 缺陷的输入必须得到上表 reason，不能先进入 schema。

所有 `protocol-json-*` reason 都只暴露固定 category。后续稳定错误 envelope 可以承载该值，但不得附带
offending key/value、member path、byte offset 附近内容、原始 bytes、string 片段、底层异常文本或语言类型；
这些字段可能含用户书籍内容、路径或 secret。内部诊断也只能记录固定 stage/reason 和不反推出内容的有界
计数，不复制输入。

#### 最小、at-limit 与 plus-one vectors

以下生成记号是规范的一部分：`sp(n)` 是恰好 `n` 个 ASCII space bytes；`nest(d)` 是 `d` 个 `[`、一个
`0`、再接 `d` 个 `]`；`onest(0)=0`，`onest(d)={"k":onest(d-1)}`。`arr(n)` 是含 `n` 个 integer
`0` item 的 array；`obj(n)` 是按十进制序号生成 `"k0"` 至 `"k<n-1>"` 的 `n` 个唯一 member，value
均为 `0`。`split_obj(n)`（`n ≥ 2`）是 root 的 `left/right` 两个 member 分别指向
`obj(floor((n-2)/2))` 与 `obj(ceil((n-2)/2))`，所以全文 member 精确为 `n`。`A^n` 和 `😀^n`
分别表示 JSON string 中重复 `n` 个 U+0041 与 U+1F600；生成器必须输出未 escape 的合法 UTF-8 字符，
不得用压缩或省略号代替。

| 预算类别/子轴 | 最小合法 vector | 恰在上限，必须接受 raw 层 | 上限加一，唯一预期拒绝 |
|---|---|---|---|
| raw bytes | `0`（1 byte） | `sp(67,108,863) + 0`，总计 `67,108,864` bytes | 再增加一个 leading space：`raw-byte-gate / protocol-json-raw-bytes-exceeded` |
| depth | `nest(0)` / `onest(0)` | `nest(64)` 与 `onest(64)` | 两种 shape 各自的 `(65)`：`bounded-json-scan / protocol-json-depth-exceeded` |
| value nodes | `0`（1 node） | `arr(1,048,575)`（root + items） | `arr(1,048,576)`：`bounded-json-scan / protocol-json-nodes-exceeded` |
| object members | `{}`（0 member） | `obj(262,144)` 与 `split_obj(262,144)` | 两种 shape 各自的 `(262,145)`：`bounded-json-scan / protocol-json-members-exceeded`；node/raw/string 均仍在限内 |
| string code points | `""`（0） | `"A^16,777,216"` | `"A^16,777,217"`：`bounded-json-scan / protocol-json-string-codepoints-exceeded`；UTF-8/raw 仍在限内 |
| string UTF-8 bytes | `""`（0） | `"😀^12,582,912"`，decoded UTF-8 精确为 `50,331,648` bytes | 末尾再加一个 `A`：`bounded-json-scan / protocol-json-string-bytes-exceeded`；code-point/raw 仍在限内 |
| signed integer lower | `0` | `-9223372036854775808` | `-9223372036854775809`：`bounded-json-scan / protocol-json-integer-out-of-range` |
| signed integer upper | `0` | `9223372036854775807` | `9223372036854775808`：`bounded-json-scan / protocol-json-integer-out-of-range` |

表中的 at-limit 只承诺通过 raw/encoding/scan 三层；它仍可因目标 root/type/schema/semantic 规则在后续层
拒绝。每个 plus-one 只让命名预算越界，其他公共预算仍合法；后续独立 oracle 必须物化真实 bytes 并先自证
长度/计数，不能把生成器自己当作被测 parser。两条 string 子轴还必须把 at/plus-one 各物化为 top-level
string value 和单 member object key 两种 placement；两种 placement 使用同一 string reason，object wrapper
的少量语法 bytes/node/member 均保持在限内。

另固定以下小型单轴反例。positive twin 与 mutation 都在所有资源预算内；每行 mutation 只引入命名缺陷：

| 场景 | raw 层必须接受的 positive twin | 单轴 mutation | mutation 的唯一预期 |
|---|---|---|---|
| BOM | bytes `7B 7D`（`{}`） | 前缀变为 `EF BB BF 7B 7D` | `encoding-gate / protocol-json-bom-forbidden` |
| invalid UTF-8 | bytes `22 C3 A8 22`（UTF-8 `"è"`） | 只把 continuation byte `A8` 改为 `28`：`22 C3 28 22` | `encoding-gate / protocol-json-utf8-invalid` |
| truncated UTF-8 | bytes `22 F0 9F 92 A9 22`（一个合法 string） | 在 `22 F0 9F 92` 后 EOF | `encoding-gate / protocol-json-utf8-invalid` |
| truncated JSON | `{"v":0}` | 在 UTF-8 `{"v":` 后 EOF | `bounded-json-scan / protocol-json-syntax-invalid` |
| nested duplicate | `{"outer":{"k":0,"q":1}}` | 只把 nested key `q` 改成 `k` | `bounded-json-scan / protocol-json-duplicate-member` |
| isolated surrogate escape | `{"v":"\uD800\uDC00"}` | 只删除 low-surrogate escape `\uDC00` | `bounded-json-scan / protocol-json-surrogate-invalid` |
| non-NFC | `{"v":"\u00E9"}` | 只把 string 改为 canonically equivalent `"e\u0301"` | `bounded-json-scan / protocol-json-non-nfc` |
| float fraction | `{"v":1}` | 只把 number 改为 `1.0` | `bounded-json-scan / protocol-json-float-forbidden` |
| float exponent | `{"v":1}` | 只把 number 改为 `1e0` | `bounded-json-scan / protocol-json-float-forbidden` |
| NaN | `{"v":0}` | 只把 number 改为 `NaN` | `bounded-json-scan / protocol-json-non-finite-forbidden` |
| Infinity | `{"v":0}` | 只把 number 改为 `Infinity` | `bounded-json-scan / protocol-json-non-finite-forbidden` |

本小节不规定 canonical 输出 bytes、object 排序、array set/sequence 语义、业务 root 字段、错误 envelope shape、
CLI exit code 或 parser 的具体类/函数。历史提交 `169d2bc` 的常量和 Python 实现只作为“不能依赖 recursion/OOM、
不能遗漏 member/string-byte 计数与稳定 reason”的失败证据，不是本节数值或算法的规范来源。

### 17.3 canonical JSON、数组语义与摘要域

`docrestore-canonical-json-v1` 是“已验证 typed value + 已选 array-semantics descriptor → 唯一 UTF-8
bytes”的 DocRestore 自定义算法，不是
RFC 8785 JCS、任一语言的默认 JSON serializer，也不接受调用方传入 serializer option。raw D0 输入必须先
通过 §17.2、§17.1 的 `canonical-dispatch`、对应 typed schema 与 semantic binding；内存中直接构造的值则
必须通过本节的 typed preflight。两条路径随后进入同一个 canonical encoder，不能借 `Enum`、model dump、
`toJSON`、迭代协议或其他宿主语言钩子隐式转换。canonical 层不补默认、不删字段、不 normalize 字符串，也
不把非法 sequence/set 修复成另一份合法值。上游 OpenAI HTTP entity bytes 属于 §7.5 的 transport 数据面，
使用 exact-bytes digest，不是绕过本节限制的第三种 canonical input。

入口边界固定如下，后续实现、adapter 与 oracle 不得按调用方便重新归类：

| 入口 | 合法值域与前置门 | 身份算法 |
|---|---|---|
| D0 raw contract JSON | §17.2 strict raw JSON，再经 version/schema/semantic binding | 对通过后的 typed value 执行 canonical/composite digest |
| internal direct typed canonical value | 本节同构 typed preflight；没有 raw bytes、token 或 parser reason | 对同一封闭值域执行 canonical/composite digest |
| OpenAI outbound request body | 选定上游 contract 的最终 immutable entity bytes；允许其合法 float 与非 NFC 内容 | exact-bytes digest 绑定实际 bytes；独立 request-body composite domain 只承诺该 digest 与后续登记的 canonical-safe metadata |

#### 封闭值域与逐字节编码

canonical v1 只接受以下递归代数；“integer”与“boolean”是不同类型，即使某种宿主语言让后者继承前者也
不得混用：

| typed value | 唯一合法范围 | 唯一输出 |
|---|---|---|
| null | 唯一 null value | ASCII `null` |
| boolean | 精确 false 或 true | ASCII `false` 或 `true` |
| integer | §17.2 的 signed 64-bit 闭区间 | 十进制最短形式；负数只有一个 leading `-`，零只写 `0`，无 `+`、前导零或 exponent |
| string | 不含 surrogate、按 Unicode 17.0.0 已是 NFC 的 scalar sequence；key 与 value 使用同一规则 | 按下述固定 escape 后编码 |
| array | 每个 item 递归属于本表，且整棵 value 满足下述 typed 资源预算 | 方括号包围，item 之间一个 ASCII comma；顺序语义见下一小节 |
| object | key 是互异 canonical string，value 递归属于本表，且整棵 value 满足下述 typed 资源预算 | 按 key 严格排序后用花括号包围；member 写成 `key:value`，之间一个 ASCII comma |

float（包括 `-0.0`、有限 decimal、NaN/Infinity）、非 string object key、bytes、日期、tuple/set、语言
枚举、自定义对象和其他宿主专属类型均不在值域内，不得 stringify、取 `.value`、遍历或转成 null。typed value
的逻辑 shape 必须是有限无环树；host graph 中同一 child 被多个 slot 引用时，每次 occurrence 都独立计数并
重复编码，不能按 object identity 去重，任一 cycle 则在递归或输出前拒绝。
来自 raw JSON 的重复 member 已由 §17.2 拒绝；直接 adapter 若以 pair sequence 接收 object，也必须在形成 map
前拒绝重复 key，不能用 last-wins/first-wins 折叠。string 只验证 Unicode 17.0.0 NFC，不把
`e + U+0301` 改写成 `U+00E9`；integer token `-0` 解析得到 typed integer zero 后输出 `0`。

每次 canonical/composite 调用都必须在产生任何输出或摘要前对**整棵实际输入**执行有界 typed preflight；
来自 raw 路径的已验证计数可以复用，但不能因此关闭 canonical API 自身的门。depth、value node、object
member、每个 string 的 Unicode scalar/strict UTF-8 byte 和 signed integer 分别沿用 §17.2 的相同上限、起点
与计数口径；direct pair-sequence object 的 key 也计入 string/member 预算，并在形成 map 前拒绝 duplicate。
composite digest 对完整 `{domain,payload}` envelope 计数，不能只检查 payload 后再额外附加无预算 wrapper。

typed preflight 的**拒绝遍历也是 canonical v1 契约**，不能使用宿主 map enumeration order。成功路径须覆盖整棵
树；失败路径按下列有界 depth-first preorder 在第一个失败处停止：每个 value occurrence 依次检查 depth、累计
node、判定精确 host type（boolean 必须先与 integer 分型），容器随后检查 active-ancestor cycle；integer 再检查
signed 范围，string 固定按 surrogate、Unicode scalar 数、strict UTF-8 byte 数、NFC 的顺序检查。array 按
index 递增访问；共享但不在 active ancestor chain 的 child 按每个 occurrence 重新访问和计数。

object 在访问任何 value 前先累计并检查 member cap，再对全部 key 做一次有界、**与枚举顺序无关**的 admission：
不得遇见首个坏 key 就返回，而是按 `non-string key → surrogate → string scalar cap → string UTF-8 cap →
non-NFC → duplicate` 的固定优先级选择 object-local 结果；duplicate 只在所有 key 都是合法 canonical string
后检查，pair-sequence 的每一 pair 都计入 member cap。全部 key 通过后，按本节 Unicode scalar comparator 得到
唯一 member 顺序，再依次递归访问 value。因此同一数学 object 无论由 insertion-ordered map、hash map 或相反
插入顺序构造，都得到相同首次 `stage/reason_code`。这里允许 preflight 在 key admission 后建立**有界诊断遍历
顺序**，但仍不得在 preflight、descriptor/set validation 与输出预算全部成功前写出 canonical byte 或 digest。

direct typed 输入没有可计数的 raw octet sequence，因此不伪造 raw-byte、BOM、UTF-8 syntax 或 JSON token
结果；作为等价的输出工作上限，完整 canonical document 最多为 `67,108,864` bytes。encoder 必须以有界
counting/streaming sink 计实际将输出的 byte，在第 `67,108,865` byte 前终止，不能先建立无界 buffer、依赖
recursion/OOM，或把 partial bytes/digest 返回给调用方。structural preflight、descriptor/set 验证与完整输出
预算全部成功后才能发布 bytes 或 digest；这些 typed/canonical rejection 的稳定 machine envelope 仍由后续
错误小节拥有，本节只冻结 accept/reject 与不泄漏边界。

§17.2 的 `nest`、`arr`、`obj`、`A^n` 与 `😀^n` 生成记号同样适用于 direct typed value。下表**只**把 typed
value 自身作为 document root，不构造 composite envelope；它物化的是 bare canonical encoder 的 at/plus-one
边界。at-limit 必须产生 canonical bytes，plus-one 必须在产生 bytes 前拒绝，且每个 plus-one 只越过命名预算：

| bare canonical typed 预算轴 | 恰在上限 | 上限加一 |
|---|---|---|
| maximum depth | `nest(64)` | `nest(65)` |
| value nodes | `arr(1,048,575)` | `arr(1,048,576)` |
| object members | `obj(262,144)` | `obj(262,145)` |
| string Unicode scalars | typed string `A^16,777,216` | 末尾再加一个 `A` |
| string strict UTF-8 bytes | typed string `😀^12,582,912` | 末尾再加一个 `A` |
| canonical document bytes | sequence `[A^16,777,216, A^16,777,216, A^16,777,216, A^16,777,203]`，连同 quote/comma/bracket 精确为 `67,108,864` bytes | 只把最后一项增为 `A^16,777,204`，精确为 `67,108,865` bytes |

bare canonical-byte 两个 vectors 都只有 `5` 个 value nodes、`0` 个 object member、depth `1`，且每个 string
仍在自身两项限制内；不能把输出 plus-one 误报为 node/member/string 超限。

composite 必须另做完整 envelope 边界，不能复用上表的 payload 数值后无预算包装。令
`E(P)={"domain":"managed-local-llm/canonical-conformance/v1","payload":P}`，其中调用方传入的 registry key
仍是 `canonical-conformance-v1`。相对 bare payload `P`，这个当前登记的 conformance envelope 固定令 maximum
depth 加 `1`、value node 加 `2`（envelope object 与 domain string value；两个 key 不是 value node）、object
member 加 `2`，并在 `P` 的 canonical bytes 外增加 `66` bytes。完整 `E(P)` 的独立边界如下：

| composite 完整 envelope 预算轴 | 恰在上限，必须接受 | 上限加一，必须在产生 digest 前拒绝 |
|---|---|---|
| maximum depth | `P=nest(63)`；`E(P)` depth 精确为 `64` | `P=nest(64)`；`E(P)` depth 精确为 `65` |
| value nodes | `P=arr(1,048,573)`；`E(P)` 精确为 `1,048,576` nodes | `P=arr(1,048,574)`；`E(P)` 精确为 `1,048,577` nodes |
| object members | `P=obj(262,142)`；`E(P)` 精确为 `262,144` members | `P=obj(262,143)`；`E(P)` 精确为 `262,145` members |
| string Unicode scalars | `P` 是 typed string `A^16,777,216` | 只在该 payload string 末尾再加一个 `A` |
| string strict UTF-8 bytes | `P` 是 typed string `😀^12,582,912` | 只在该 payload string 末尾再加一个 `A` |
| canonical document bytes | `P=[A^16,777,216, A^16,777,216, A^16,777,216, A^16,777,137]` 为 `67,108,798` bytes，`E(P)` 精确为 `67,108,864` bytes | 只把最后一项增为 `A^16,777,138`；`P` 为 `67,108,799` bytes，`E(P)` 精确为 `67,108,865` bytes |

composite canonical-byte 两个 vectors 均为 `7` 个 value nodes、`2` 个 object member、depth `2`，每个 string
也都在自身限制内；两项 string at-limit envelope 则分别只有 `16,777,284` 与 `50,331,716` canonical bytes，
不会先撞 document-byte 上限。signed 64-bit 两端同样必须各自作为 bare root 与 `E(P)` 的 payload 执行，
因为 integer 上限按单个 value 判断，wrapper 不消耗其额度；超界宿主 integer 不得进入 encoder。裸值与
composite 的任一 at-limit 结论都不能互相代替。

另有最小 graph-shape witnesses：令 `child=[0]`，typed root `[child,child]` 必须按两次 occurrence 计为 `5`
个 nodes 并输出精确 `[[0],[0]]`；令 `cycle=[]` 后把 `cycle` 自身加入其唯一 item，则必须在输出前拒绝，不能
递归至宿主异常或 OOM。

object key 在 escape 前按 **Unicode scalar value sequence** 递增：从左到右比较第一个不同 scalar 的数值，
一方是另一方前缀时较短者在前。不得按 locale、case-fold、UTF-16 code unit、grapheme、原始 JSON escape 或
宿主 map iteration order 比较。合法 Unicode 的 UTF-8 byte order 即使在某些样本上得到相同次序，也不能取代
这个比较谓词；所有嵌套 object 递归使用同一规则。

每个 string 先写 ASCII quote `"`，逐 scalar 使用下列唯一 escape，再写 closing quote：

1. U+0022 与 U+005C 分别写成 `\"` 与 `\\`；
2. U+0008、U+0009、U+000A、U+000C、U+000D 分别写成 `\b`、`\t`、`\n`、`\f`、`\r`；
3. 其余 U+0000–U+001F 写成六个 ASCII byte `\u00xx`，其中 hex digit 固定小写；
4. 其他 scalar 原样编码为 shortest-form strict UTF-8；不 escape `/`、U+007F、U+2028/U+2029 或非 ASCII，
   也不输出 surrogate-pair escape。

整个 document 使用 ASCII `:`、`,`、`[`、`]`、`{`、`}`；没有 BOM、缩进、任意 whitespace 或
trailing newline。canonical bytes 是上述 document 的精确 UTF-8 编码，不包含 NUL terminator。任何语言实现
只有逐字节满足这些规则和下列 vectors 才能声明 v1；“解析后值相等”不能替代 bytes 相等。

#### sequence 与 descriptor-owned set

所有 array **默认都是 sequence**，canonicalizer 保留每个 item 的原 index，绝不全局排序。只有精确
`(root_name, schema_version)` descriptor 把某个 root-local array slot 完整登记为 set，该 slot 才是 set；
缺少登记就是 sequence，登记不完整则 descriptor 自身无效，不能根据字段名、`uniqueItems`、item shape、
digest-looking string 或调用点猜测。

每个业务 set declaration 必须同时登记 slot、item shape、有限有序 composite-key component、每个 component
的提取位置/精确 scalar 类型/total comparator/方向、missing-key 处理、equal-key 处理、**缺失值的唯一校验
owner**，以及每个 nested array slot 是否另有 set declaration。缺失 owner 只能二选一：`typed-shape-required`
表示缺 member 先由 typed shape 拒绝；`set-extractor-required` 表示 typed shape 允许缺失、但若存在仍检查精确
scalar 类型，随后由 set extractor 以 missing-key 拒绝。同一 component 不得由两层同时声明 required，也不得
两层都不拥有。复合比较固定为 lexicographic：按登记 component 顺序寻找首个 comparator
不相等的位置并由它决胜；只有当前项与前一个完整 key 的全部 component 都相等才是 duplicate，不能忽略后续
component、把同一首 component 当重复或改用 host tuple comparator。D0.1 对 missing component 只允许 reject；
当前项与前项 key 相等时一律按 duplicate reject，即使其余 item 字段不同。非相邻 key 重复若已先表现为相对
前项 decreasing，则按下方 encounter order 返回 unsorted，不做全局 duplicate prescan。不得填 sentinel、比较
整个 object、保留任一胜者或以完整 canonical item bytes 破同 key。set 输入必须已经按 composite key **严格递增**；canonicalizer
只验证并保留该顺序，不代替 producer 排序或修复。nested array 不继承外层 set：没有自己的完整 declaration
时仍是 sequence。descriptor 的 wire/path 形态由后续 root/context 小节冻结，本公共层不预先发明业务字段或
comparator。

适用的 typed shape 必须对整棵 value 验证成功后，`canonical-array-validation` 才开始另一遍确定性 walk；
它复用上方 object canonical-key order 与 array index order。遇到已登记 set slot 时，先完整验证当前**外层**
slot，再进入任何 item 内的 nested set：item 按 index 递增，每项的 composite-key component 按 descriptor
声明顺序提取；遇到首个由 `set-extractor-required` 拥有的缺失 component 就立即返回 missing-key。完整 key
只与前一个完整 key 比较，equal 立即返回 duplicate，decreasing 立即返回 unsorted，strictly increasing 才继续。
当前 slot 全部通过后，才按 item index 与 object canonical-key order 递归访问其中另行登记的 nested set。
不得先建立全局 key set、先扫描某一类错误、按 reason 排名、排序修复或按 descriptor/map 插入顺序选择首拒。
当前 S 只有一个 set slot 且没有 nested set；首次登记多 slot/nested-set descriptor 时，必须在同一变更按这条
顺序补充交叉首拒 vectors，不能凭空为当前 snapshot 制造业务 shape。

为使公共 vectors 可执行，以下只定义一个 identity 为
`canonical-conformance-set-s-v1` 的 **conformance-only descriptor fragment S**，不登记业务 root 或可复用
业务 domain。生产路径不能选择 S；conformance harness 必须把该精确 descriptor identity 与 vector 一起显式
传给 canonical v1，未选择 S 时同一 `items` 仍按默认 sequence 解释。其中 S 的 slot 作用域是 typed value
root 下的 `items`，不是后续 digest envelope 的 `payload.items`。S 的 value root 是 closed object，恰有
必填 `items` array；每个 item 是 closed object，`kind` 是必填 canonical string，`id` 与 `tags` 在 typed
shape 中可选，存在时分别必须为 signed integer 与 canonical-string array，其他 member 禁止。composite key
依次为 `kind`（按 scalar sequence 递增）和 `id`（数值递增）：`kind` 的缺失 owner 是
`typed-shape-required`，`id` 的缺失 owner 是 `set-extractor-required`，因此**最终合法 set item 仍必须同时含
两者**；equal 一律 reject，`items[*].tags` 明确仍是 sequence。以下
“S + typed value”预排序组合必须产生给定 bytes：

```json
{"items":[{"id":1,"kind":"a","tags":["z","a"]},{"id":0,"kind":"b","tags":["a","z"]}]}
```

其 UTF-8 长度为 `85` bytes，hex 为：

```text
7b226974656d73223a5b7b226964223a312c226b696e64223a2261222c2274616773223a5b227a222c2261225d7d2c7b226964223a302c226b696e64223a2262222c2274616773223a5b2261222c227a225d7d5d7d
```

只交换两个 `items` 的位置是 unsorted set，只把第二项 key 改成 `kind="a", id=1` 是 duplicate set，
删除任一项的 `id` 会通过 S 的 typed shape、再成为 missing key；三者都必须在产生 canonical bytes/digest
前拒绝。删除任一项的必填 `kind` 则必须在进入 set validator 前由 typed shape 拒绝。反之，只交换任一
`tags` 的两个 item 仍是合法的另一 sequence，必须保留新顺序并产生不同 bytes。未来业务 root 若要让
`tags` 成为 set，必须另行完整登记 nested slot，不能复用 S 的外层声明。

另一个 S 正例专门锁住次级 component：
`{"items":[{"id":0,"kind":"a"},{"id":1,"kind":"a"}]}` 精确为 `51` bytes，hex 为
`7b226974656d73223a5b7b226964223a302c226b696e64223a2261227d2c7b226964223a312c226b696e64223a2261227d5d7d`。
只交换两项必须按 unsorted set 拒绝；只把第二个 `id` 改为 `0` 才是 duplicate。实现不得因两项
`kind` 都为 `a` 而提前判 duplicate，也不得忽略 `id` 接受交换后的顺序。

以下三个 S vectors 有意各含两个 set 缺陷，只验证 encounter order，不计作单轴覆盖：

| vector | `items` 按 index 的 typed 内容 | 唯一首拒 |
|---|---|---|
| `S-order-1` | `[{"kind":"a"},{"kind":"b","id":1},{"kind":"b","id":1}]`；index 0 缺 `id`，index 2 才与 index 1 duplicate | `canonical-array-validation / protocol-canonical-set-key-missing` |
| `S-order-2` | `[{"kind":"b","id":0},{"kind":"b","id":0},{"kind":"a","id":0}]`；index 1 duplicate，index 2 才 decreasing | `canonical-array-validation / protocol-canonical-set-duplicate` |
| `S-order-3` | `[{"kind":"b","id":0},{"kind":"a","id":0},{"kind":"c"}]`；index 1 decreasing，index 2 才缺 `id` | `canonical-array-validation / protocol-canonical-set-unsorted` |

三项形成 `missing before later duplicate`、`duplicate before later unsorted`、`unsorted before later missing` 的
判别环，任何固定全局 reason priority 至少失败一项；实现必须遵循同一 index walk 并在首个结果处停止。

#### canonical 正例与单轴反例

下表的“canonical text”就是全部 UTF-8 document；code span 内的 backslash 是实际 ASCII byte，所有行均无
末尾换行：

| 场景 | typed input / 比较条件 | canonical text |
|---|---|---|
| null | null | `null` |
| empty containers | empty object；empty array | `{}`；`[]` |
| normalized integer zero | typed zero，包括 raw token `-0` 解析后的值 | `0` |
| signed integer 两端 | minimum；maximum | `-9223372036854775808`；`9223372036854775807` |
| sequence 保序 | `[1,2]`；`[2,1]` | 分别仍为 `[1,2]`；`[2,1]`，两者都是合法且 bytes 不同 |
| string escape | decoded scalars `0000,0008,0009,000A,000C,000D,001F,0022,002F,005C,00E9` | `"\u0000\b\t\n\f\r\u001f\"/\\é"` |
| Unicode key order | 输入 pair 顺序为 `😀, U+E000, é, A`，value 分别为 `3,2,1,0` | `{"A":0,"é":1,"":2,"😀":3}` |
| declared set | 上方 S 的预排序 typed value | 上方 85-byte document |

escape vector 精确为 `31` bytes：
`225c75303030305c625c745c6e5c665c725c75303031665c222f5c5cc3a922`。Unicode key vector 也精确为
`31` bytes：
`7b2241223a302c22c3a9223a312c22ee8080223a322c22f09f9880223a337d`。U+E000 小于 U+1F600，所以本 vector
会拒绝按 UTF-16 code unit 把 emoji 排在 private-use scalar 之前的实现。

必须另外固定以下单轴负例；除“误排序 sequence”是实现 conformance failure 外，其余输入都不得产生 bytes
或 digest：

| positive twin | 单轴 mutation | 必须观察到的边界 |
|---|---|---|
| `["b","a"] → ["b","a"]` | serializer 输出 `["a","b"]` | `canonical-conformance / protocol-canonical-byte-drift`；sequence input 本身仍合法 |
| S 的预排序 set | 交换 set item；复制 composite key | 分别按 unsorted、duplicate 拒绝，不修复 |
| S 的预排序 set | 删除 typed-shape 可选、set-extractor 必需的 `id` | 通过 typed shape 后按 missing-key 拒绝，不填 sentinel |
| S 的预排序 set | 删除 typed-shape 必填的 `kind` | `typed-validation / protocol-typed-invalid`，不得继续到 set validator |
| typed string `U+00E9` | 改为 `U+0065 U+0301` | non-NFC 拒绝，不 normalize |
| integer `1` | 改成 float `1.0` | unsupported canonical type 拒绝，不转 integer/string |
| object key string `"1"` | 直接 adapter 改成 integer key `1` | non-string key 拒绝，不 stringify |
| string `"x"` | 直接 adapter 改成 byte sequence hex `78` | unsupported canonical type 拒绝，不 decode |

另有两项**有意包含两个缺陷**的同层首拒 vectors，它们只验证上方确定性遍历，不计作单轴 accept/reject
覆盖。令 `D1` 是 direct typed object，精确 members 为 `a: float 1.0` 与
`b: string U+0065 U+0301`；分别按 `a,b` 和 `b,a` 插入两个宿主 map，二者都必须先访问 canonical key `a`，
唯一得到 `canonical-preflight / protocol-canonical-type-invalid`。令 `D2` 只交换两个 value，即
`a: string U+0065 U+0301`、`b: float 1.0`；同样以两种相反插入顺序构造，二者都必须唯一得到
`canonical-preflight / protocol-canonical-non-nfc`。实现若按 insertion/hash iteration、全局 reason 排名或先
输出排序后再回报，至少会违反其中一组。

其余新冻结的 traversal 分支使用下列同类多缺陷 vectors；所有 string 都是 direct typed scalar，不经过 raw
scan：

- `A1=[float 1.0, string U+0065 U+0301]` 必须按 index 0 先得到
  `canonical-preflight / protocol-canonical-type-invalid`；`A2` 交换两个 item 后必须先得到
  `canonical-preflight / protocol-canonical-non-nfc`。这对向量淘汰 array 使用全局 reason priority 的实现。
- `K1` 是 direct pair-sequence object，一项为 integer key `1`/null value，另一项为 non-NFC string key
  `U+0065 U+0301`/null value；按两种相反 pair order 构造都必须由顺序无关 key admission 得到
  `canonical-preflight / protocol-canonical-key-type-invalid`，不能返回 non-NFC。
- `U1` 是两个合法 string key 的 direct typed object：U+E000 的 value 为 float `1.0`，U+1F600 的 value 为
  string `U+0065 U+0301`。按两种相反插入顺序构造，都必须按 Unicode scalar order 先访问 U+E000，得到
  `canonical-preflight / protocol-canonical-type-invalid`；若 preflight 私自改用 UTF-16 code unit order，会先
  访问 emoji 并错误返回 non-NFC。上方成功输出的 Unicode key vector 不能替代 U1，因为 encoder 排序正确不
  证明 preflight 使用了同一 comparator。

同一 non-NFC/float 等 mutation 若来自 raw JSON bytes，§17.2 的更早 `bounded-json-scan` stage/reason 优先；
上表的 canonical typed-input 边界只覆盖不经过 raw parser 的直接 adapter，不建立第二套 parser 分类。
§17 后续稳定错误小节拥有这些拒绝的 machine reason/envelope，本小节不提前复制 taxonomy。无论最终 reason
如何承载，machine result、普通日志和 doctor material 都不得包含 offending value/key/domain、set item 内容、
由输入 key/index 拼出的 dynamic path、`repr`、宿主类名/模块名或底层异常文本；只允许稳定 stage/category
与不反推出内容的有界计数。后续错误小节可以另行登记静态 allowlisted descriptor/member ID，但不能把动态
输入伪装成安全 ID。尤其不能用 `type(value).__name__` 解释 unsupported type，或把未知 domain literal
原样回显。

#### versioned composite digest 与 exact-bytes SHA-256

versioned domain registry 是 composite digest 的唯一 owner。完整 domain literal 大小写敏感，使用
`managed-local-llm/` 前缀并以 `/vN` 结尾，其中 N 是无前导零且不小于 1 的十进制 integer；语法看似正确
仍不等于已登记，调用方只能传 registry key 取得完整 literal，不能 trim、拼 purpose/version、选择“latest”
或把 root/bundle/canonical version 代入。
本节当前只登记一项公共 conformance domain：

| registry key | 完整 domain literal | canonical algorithm / array descriptor | payload contract |
|---|---|---|---|
| `canonical-conformance-v1` | `managed-local-llm/canonical-conformance/v1` | `docrestore-canonical-json-v1` / `sequence-only` | 仅供本节 digest vectors 使用的 canonical typed value；不隐式选择 S |

业务 root 必须在其 descriptor 中另行登记独立 domain 与 closed payload；本节不枚举 #108–#113 的业务
digest payload/domain，也不授权它们复用 conformance domain。domain/payload 含义、envelope 或 hash 规则任一
改变时按 §17.1 新增 domain version；不得同 literal 改义。

composite digest 的算法顺序唯一：

1. 先按 registry key 派发 domain；把 key 改成未登记 key（包括把调用方自行拼出的完整 literal 当作 key）
   必须在读取或 canonicalize payload 前拒绝为
   `digest-domain-dispatch / protocol-digest-domain-unknown`；
2. 核对 registry 绑定的 canonical algorithm、payload contract 与 array descriptor；
3. 构造恰有两个 member 的 typed object
   `{"domain":<完整 domain string>,"payload":<typed payload>}`，不增加 algorithm、root/version 或 metadata；
4. 对整个 envelope 执行 canonical v1，得到的全部 bytes 直接输入 SHA-256；
5. 返回精确 32-byte digest 的 64 个 lowercase hex digit；无 `sha256:` prefix、uppercase、空白或换行。

手工 composite vector 的 registry API 输入精确为 key `canonical-conformance-v1`，查表取得上方完整 domain
literal；typed payload 为 `{"sequence":["b","a"],"n":1}`。object key 排序后，唯一 envelope bytes 为：

```json
{"domain":"managed-local-llm/canonical-conformance/v1","payload":{"n":1,"sequence":["b","a"]}}
```

它精确为 `94` bytes，hex 与 SHA-256 分别为：

```text
7b22646f6d61696e223a226d616e616765642d6c6f63616c2d6c6c6d2f63616e6f6e6963616c2d636f6e666f726d616e63652f7631222c227061796c6f6164223a7b226e223a312c2273657175656e6365223a5b2262222c2261225d7d7d
2d3b4bb599dc1f391198817304a85d69d583ae206d31314e4f289d7044c9060c
```

domain selector 的反例必须区分 registry membership 与 key/literal nominal 边界。保持上述合法 payload 不变，
只把 registry key 改成未登记的 `canonical-conformance-v2`，必须在 domain dispatch 拒绝；对 registry 中每个
已登记映射 `key → literal`，只把 API 的 key 参数替换成该映射**已经登记的完整 literal**，也必须得到
`digest-domain-dispatch / protocol-digest-domain-unknown`。当前具体 witness 是把
`managed-local-llm/canonical-conformance/v1` 当作 key；不得把它当作 `canonical-conformance-v1` 的 alias，也
不得产生上方 94-byte envelope/digest。未登记的 `/v2` literal 只能证明 unknown membership，不能替代这个
known-literal-in-wrong-slot witness。只把 sequence 改为 `["a","b"]` 是合法的另一 94-byte envelope，digest 必须为
`e442e75c66e17cc989e074f42183feeafa89270d6013d461380aa106aa13a028`，不能被全局排序成同一身份。
vector 的预期 bytes/digest 是规范输入，不得由 Python candidate serializer/exporter 生成后反写。

exact-bytes SHA-256 是另一语义/API：它接收任意 octet sequence，既不要求 UTF-8/JSON，也不构造 envelope、
canonicalize、normalize 或删 trailing byte，仍只返回 64 个 lowercase hex digit。catalog `catalog_digest`
继续属于此类。以下 vectors 固定 newline 与 envelope 差异：

| API/输入 | 精确 SHA-256 |
|---|---|
| exact bytes `7B 7D`（`{}`） | `44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a` |
| exact bytes `7B 7D 0A`（`{} + LF`） | `ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356` |
| conformance composite payload `{}` 的 68-byte envelope | `9e128cace3e9a5d960c4d83fdb822b9305ac14bf7c8e0b3c2303837294fd5e12` |

§7.5 的 OpenAI transport boundary 另固定以下 exact-bytes positive vector。`content` 的两个 scalar 精确为
U+0065、U+0301（不是 U+00E9），sampling 保留 JSON fraction，document 无末尾 LF：

```json
{"model":"docrestore","messages":[{"role":"user","content":"é"}],"temperature":0.7,"top_p":0.95,"max_tokens":1}
```

`B` 精确为 `113` bytes，hex 与 `H(B)` 分别为：

```text
7b226d6f64656c223a22646f63726573746f7265222c226d65737361676573223a5b7b22726f6c65223a2275736572222c22636f6e74656e74223a2265cc81227d5d2c2274656d7065726174757265223a302e372c22746f705f70223a302e39352c226d61785f746f6b656e73223a317d
1c92f2510ce6788264f70392ba3b520f8ddb2d5224a02834bd7fd925b8fd76fe
```

exact-bytes API 必须接受并摘要这份 `B`；若把其 decoded request object 直接交给 canonical v1，non-NFC 与
float 仍应拒绝。两者结果不同正是入口边界，不能靠 normalize 正文或改写 sampling 让 canonical 路径成功。
request-body 外层 composite 的 domain/payload 尚待业务 descriptor 登记，因此本公共 vector 不猜其摘要。

混用的单轴反例也由这三行直接冻结：验证 composite payload `{}` 时，只把期望值替换为 exact `{}` 的
`44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a` 必须 mismatch；验证 exact bytes
`7B 7D` 时，只把期望值替换为 composite
`9e128cace3e9a5d960c4d83fdb822b9305ac14bf7c8e0b3c2303837294fd5e12` 也必须 mismatch。两项均不得尝试
另一 digest family 后转为成功。
即使两类结果 wire 上都是 64-hex，typed field 与 API 也必须保留
`exact-bytes-digest` / `domain-separated-composite-digest` 的 nominal distinction；不得把裸 canonical
payload bytes 的 hash 当 composite digest、给 exact file bytes 加 composite envelope，或仅按 hex shape 在两类
字段间复制。后续 root 的 semantic binding 必须拒绝这种混用，不能在 digest mismatch 后尝试另一算法兜底。

历史 `169d2bc` 中基于 Python `json.dumps(sort_keys=True)`、任意 domain string、`Enum`/`BaseModel`
隐式转换和同源 exporter/golden 的实现只保留为失败证据，不是本节算法或 vectors 的来源。本节从公共 bytes、
descriptor ownership 与独立 domain registry 开始冻结，后续实现和 oracle 必须分别消费它，而不能彼此出题。

### 17.4 安全标量、稳定错误与脱敏参数

本小节是 D0.1 公共**安全标量语法**、stable protocol error spec registry、exact params shape 与未知值归一的
唯一 owner。它承接 §17.1–§17.3 已经命名的 stage/reason，并为后续 Draft、binding 与 CLI 层预留固定的
分层结果；业务 `LOCAL_LLM_*` code/HTTP 映射仍由 §11.4 拥有，不能拿 business code 代替
`reason_code`。这里的 stable error 是嵌入 validation/CLI/root 结果的关闭 record，不新建第六个版本轴，也
不是可单独传输的无版本 document；承载它的 root、validation envelope 或 CLI protocol 改变该 record shape
时，必须按 §17.1 升对应版本。

#### 公共安全标量 grammar

grammar 作用于 §17.2 解码后、未经 trim/case-fold/percent-decode/Unicode normalize 的 typed scalar；直接
typed adapter 使用同一规则。除 strict integer/boolean 外，所有类型都只接受 ASCII，因此下表字符数、Unicode
scalar 数与 UTF-8 byte 数相等。记 lower kebab atom 为首 atom
`[a-z][a-z0-9]{0,31}`、后续 atom `[a-z0-9]{1,32}`，lower snake 只把 atom separator 从 `-` 换成
`_`；uppercase-snake token 的完整 grammar 为
`[A-Z][A-Z0-9]{0,31}(?:_[A-Z0-9]{1,32})*`。grammar 匹配只是必要条件：凡标注 registry-owned 的类型还
必须精确命中所属 registry；语法正确的
未来值仍不能自动成为合法值。

| nominal scalar | 精确 grammar / 类型 | inclusive 最小与最大 | 大小写、segment 与 owner |
|---|---|---|---|
| `protocol-version` | strict JSON integer，范围为 signed 64-bit；boolean、float、string 与 null 均不是 integer | `-9223372036854775808` 至 `9223372036854775807`；当前登记值见 §17.1 | registry 只允许登记 `1..9223372036854775807`，但范围内未登记整数仍按 §17.1 `protocol-version-unsupported`，不改归 scalar error |
| `root-name` | `managed-local-llm/` 后恰接一个 lower-kebab purpose segment | 总长 `19..128`；purpose segment `1..110` | 全小写、大小写敏感；空/`.`/`..`、额外 slash、反斜杠，以及 purpose 等于 `v<N>` 或以 `-v<N>` 结尾均禁止；完整值 registry-owned |
| `versioned-domain-literal` | `managed-local-llm/<purpose>/v<N>`；purpose 恰为一个 lower-kebab segment，`N` 为无前导零的十进制 `1..9223372036854775807` | 总长 `22..160`；purpose segment `1..121` | 全小写、大小写敏感；purpose 不得自己等于/结尾编码 `v<N>`；只有 domain registry 可以保存 literal，调用方仍只能传 §17.3 的 registry key |
| `registry-key` / `canonical-algorithm` | lower-kebab token | 总长 `1..96`；每个 atom `1..32` | 全小写、大小写敏感；两个 nominal type 分属不同 registry，即使 lexeme 相同也不能互换 |
| `reason-code` | `protocol-` 加 lower-kebab token | 总长 `10..96`；每个 suffix atom `1..32` | 全小写、大小写敏感，必须命中本小节 error spec registry |
| `stage` | lower-kebab token | 总长 `1..64`；每个 atom `1..32` | 全小写、大小写敏感，必须在同一 error spec 中与 category/reason 配对 |
| `error-action` | lower-snake token | 总长 `1..64`；每个 atom `1..32` | 全小写、大小写敏感，必须由 error spec 派生；不与 §7.1 block action 或 §11 operation action 共用 allowlist |
| `registered-enum-token` / `param-key` | lower-snake token | 总长 `1..64`；每个 atom `1..32` | 同 grammar 不表示同 namespace；enum owner 与 params-shape owner 分别登记 literal |
| `business-error-code` / `capability-code` | `LOCAL_LLM_` 加 uppercase-snake token | 总长 `11..96`；每个 suffix atom `1..32` | 全大写、大小写敏感；完整值分别由 §11.4 与 §13.1 registry 拥有，两者不共享 allowlist，也不能放进 `reason_code` |
| `opaque-id` | `[a-z0-9]+(?:[-_][a-z0-9]+)*` | 总长 `8..128` | 只允许 lowercase canonical form、不 trim；连续/结尾 separator、`/`、`\\`、`.`、`:`、`=`、空白和控制字符均禁止；唯一性/熵由各 ID 的业务 descriptor 另行拥有，grammar 本身不作推断；Bearer、bootstrap/upload token、idempotency key 等 secret 不因符合本 grammar 而成为 opaque ID |
| `sha256-hex` | `[0-9a-f]{64}` | 精确 `64` | 只允许 lowercase；§17.3 的 exact/composite nominal distinction 在 grammar 后继续保留 |
| `nonnegative-i63` | strict JSON integer | `0..9223372036854775807` | boolean 不得冒充 integer；用于 revision/count，不把负数 clamp 为 `0` |
| `strict-boolean` | strict JSON `true` 或 `false` | 两个 literal | 不接受 `0/1`、string 或 truthy coercion |

`root-name` 与 domain 中的 `/` 是 grammar 自己拥有的 segment separator；任何其他 scalar 都不能借“像
namespace”之名接受 slash。解码后的 `\u002f` 与字面 `/` 相同，不能用 JSON escape 绕过。`opaque-id` 只表示
可公开关联的相对身份；安全敏感随机 token 至少 256 bit、一次性或 bearer 等要求仍由其业务契约拥有，而且
永远禁止进入 stable params、普通日志与 doctor material。

本表不收窄 model ID、revision、release ID、CPU feature、build flag、外部 model name 或 URL 等业务值；
这些值可能合法包含 mixed case、`.`、`+` 或自己的 `/` 结构，只能由所属业务 descriptor 定义，也不能未经
独立 disclosure allowlist 就进入 params/log。任何 machine field 若命名为 `*_digest`，值必须是完整
`sha256-hex`；“缩略展示”只能由 UI 从完整值派生，缩略值不能回写 machine field 或冒充另一种 digest type。

以下 `a^n`/`A^n` 表示重复 n 个对应 ASCII 字符；表达式是完整 vector 的生成规则，不是省略号。每行只证明
nominal scalar grammar，registry-owned 类型仍须另过 membership：

| nominal scalar | inclusive 最小 grammar vector | inclusive 最大 grammar vector |
|---|---|---|
| `protocol-version` | `-9223372036854775808` | `9223372036854775807`；二者未登记时仍是 unsupported |
| `root-name` | `managed-local-llm/a` | `managed-local-llm/` + `a^32-a^32-a^32-a^11`，总长 `128` |
| `versioned-domain-literal` | `managed-local-llm/a/v1` | `managed-local-llm/` + `a^32-a^32-a^32-a^22/v9223372036854775807`，总长 `160` |
| `registry-key` / `canonical-algorithm` | `a` | `a^32-a^32-a^30`，总长 `96` |
| `reason-code` | `protocol-a` | `protocol-` + `a^32-a^32-a^21`，总长 `96` |
| `stage` | `a` | `a^32-a^31`，总长 `64` |
| `error-action` / lower-snake enum / `param-key` | `a` | `a^32_a^31`，总长 `64` |
| `business-error-code` / `capability-code` | `LOCAL_LLM_A` | `LOCAL_LLM_` + `A^32_A^32_A^20`，总长 `96` |
| `opaque-id` | `a^8` | `a^128` |
| `sha256-hex` | `0^64` | `f^64` |
| `nonnegative-i63` | `0` | `9223372036854775807` |
| `strict-boolean` | `false` | `true` |

独立 oracle 按 nominal type 使用下列单轴反例，不把不适用的 string mutation 套到 integer/boolean：

| nominal type | 从合法 twin 单轴替换的必须反例 |
|---|---|
| 所有 string scalar | 空 string（仅 min=1/8/10/11/19/22 的类型）；适用的独立长度上限加一；ASCII LF、NUL 与非 ASCII 各一例 |
| lower-kebab / lower-snake token | 首字符 uppercase 或 digit、任一 atom `33` 字符但总长仍在限内、错误 separator、连续/结尾 separator、`/`、`\\` 与 space；reason 还要删除 `protocol-` prefix |
| `root-name` | prefix 大小写漂移、额外或空 `/` segment、`purpose-v1`、`.`、`..`、backslash 与总长 `129` |
| `versioned-domain-literal` | prefix 大小写漂移、额外/空 segment、purpose 自带 `-v1`、`v0`、`v01`、`v9223372036854775808` 与缺 final version |
| `business-error-code` / `capability-code` | prefix/suffix 任一 lowercase、suffix 首字符 digit、任一 suffix atom `33` 字符但总长仍在限内、连续/结尾 underscore、hyphen、slash 与总长 `97` |
| `opaque-id` | 长度 `7/129`、uppercase、连续/结尾 `-_` separator、`=` padding、slash、backslash、dot、colon 与 space |
| `sha256-hex` | `63/65` 位、一个 uppercase hex、一个非 hex、`sha256:` prefix、前/后空白与 LF |
| `protocol-version` | boolean/string/float/null；signed 64-bit 加一由 §17.2 先拒绝，范围内未登记 integer 仍走所属 version dispatcher |
| `nonnegative-i63` | `-1`、`9223372036854775808`、boolean/string/float/null |
| `strict-boolean` | integer `0/1`、string `"true"/"false"` 与 null |

`root-name` 的 total `128` 恰由固定 18-byte prefix 加 110-byte purpose 推出，两者是同一限制，只物化一个
129-byte plus-one；domain total `160` 则由固定 prefix/separator、121-byte purpose 与最大 N 推出，是 derived
cap，不伪造独立 total-only plus-one。domain 分别用“purpose 122 + `v1`”和
`v9223372036854775808` 单轴击中两个独立源约束；oracle 不能把同一 derived cap 重复计成第三个覆盖轴。

普通 typed member 的 grammar 失败唯一归为 `typed-validation / protocol-scalar-invalid`；registered enum 的任何
未登记 string——即使为空、超长或含上述危险字符——统一归为
`typed-validation / protocol-enum-unknown`。version/root/domain dispatcher 继续使用 §17.1/§17.3 的更具体
结果，raw 缺陷仍由 §17.2 抢先。stable error 自描述字段另按下方 consumer 顺序统一归
`protocol-error-envelope-invalid`，不能因本表产生两个首次结果。

任何声称证明某个 target guard 的负例，都必须从一个通过全部前置层的 positive twin 出发，并只破坏该 guard
拥有的轴；把该 guard 单独替换成“错误接受”mutant 后，结果必须变成成功或进入已明确的更后层，否则该负例
被其他 guard 遮蔽，不能计作覆盖。后层 reason 的 vector 若无法通过前层就是不可达契约，必须修改
descriptor/requiredness owner 或改正预期 stage，不能同时保留两个结果。只有专门验证首拒顺序时才允许有意
放入多个缺陷，并必须像 §17.3 的 `D1/D2`、`A1/A2`、`K1`、`U1`、`S-order-1/2/3` 一样标明它不属于单轴
覆盖及唯一先后结果。

共享 lexical grammar 的 nominal type 还必须执行 known-in-other-namespace 判别矩阵。令 `T` 为精确 target
registry namespace/slot、`S` 为另一 source registry namespace/slot，`V(X)` 为 X 的登记 literal 集合；对每个
`T ≠ S` 和每个 `l ∈ V(S) − V(T)`，若 l 也满足 T 的长度/字符 grammar，就把该**已登记 source literal**单轴
放进 target slot，绝不能 alias 或查询 source registry。已在 T/S 两边分别登记的相同 literal（例如不同状态机
都合法使用 `ready`）不在差集内，不能被此矩阵反向要求拒绝。

为使这项隔离可判别，定义 target nominal validator 实际使用的 membership 投影 `M(T,l)`：完成 T 的 lexical
grammar 后，只有 `l ∈ V(T)` 才返回 accept，不组装外层 tuple/object，也不运行其他 namespace 或后续 shape
guard。生产 target slot 必须调用该 M，不能另写一份只在集成路径使用的 membership；只有“直接观察 M”这个
test seam 限于 conformance harness，它不是产品 wire/API，不新增 schema、version 或 protocol error。
`V(stage)` 是中央 error-spec tuple 的 stage 投影；`V(param-key@shape-id)` 是该 exact params shape 的 key
集合，不存在全局 params-key allowlist。candidate 从其唯一中央 registry/shape 生成 M；独立 oracle 则从本节
normative snapshot **独立物化**同一集合，禁止读取 candidate 的 M 输出、生成物或实现代码来制造 expected。
只共享 lexical parser 合法，共享 membership allowlist 不合法。仅观察最终
`error-envelope-invalid`/`error-params-invalid` 不能证明隔离，因为 tuple/shape 可能在错误的 M 已经 accept 后再次
拒绝。当前至少物化：

| isolated target positive twin → 已登记 source literal mutation | M 必须给出的判别结果 | 外层 integration 结果 |
|---|---|---|
| domain-key `canonical-conformance-v1` → canonical-algorithm `docrestore-canonical-json-v1` | `M(domain-key,canonical-conformance-v1)=accept`、`M(canonical-algorithm,docrestore-canonical-json-v1)=accept`、`M(domain-key,docrestore-canonical-json-v1)=reject` | `invocation-invalid / digest-domain-dispatch / protocol-digest-domain-unknown` |
| canonical-algorithm `docrestore-canonical-json-v1` → domain-key `canonical-conformance-v1` | 上述两个自身 M 仍 accept；`M(canonical-algorithm,canonical-conformance-v1)=reject` | `canonical-dispatch / protocol-version-unsupported`，category 按 value role 的 `P` 投影 |
| stage `root-dispatch` → reason-code `protocol-version-missing` | `M(stage,root-dispatch)=accept`、`M(reason-code,protocol-version-missing)=accept`、`M(stage,protocol-version-missing)=reject` | 嵌入 stable error 后的 envelope-invalid 只作二级集成检查，不计 nominal 隔离覆盖 |
| `param-key@protocol-reason` 的 `reason_code` → error-action `none` | `M(param-key@protocol-reason,reason_code)=accept`、`M(error-action,none)=accept`、`M(param-key@protocol-reason,none)=reject` | 嵌入 params 后的 params-invalid 只作二级集成检查，不计 nominal 隔离覆盖 |
| business-error-code `LOCAL_LLM_REQUEST_INVALID` ↔ capability-code `LOCAL_LLM_READY` | 两个 source M 均 accept 自身 literal，两个反向 target M 均 reject | `typed-validation / protocol-enum-unknown`，category 按 value role 的 `P` 投影 |

exact-bytes 与 composite digest 不是 string registry membership，而是带 provenance 的两个 nominal typed
family；同一 64-hex 只把 source typed tag 换进另一 target field 的双向 pair，仍必须唯一得到
`digest-validation / protocol-digest-family-mismatch`。全局未知 string 不能代替上述 known-but-wrong-namespace
vectors；否则共用 allowlist/alias 的错误实现仍可假通过。定义 nominal scalar type 也不授权跨 type coercion：
调用点必须保留 typed provenance，不能只传裸 string 后靠 regex 猜 namespace。

#### Stable protocol error record 与唯一 spec registry

stable protocol error 恰有六个 required member：`category`、`reason_code`、`stage`、`retryable`、`action`、
`params`；禁止 unknown/optional/null member，也没有 `detail/message/exception/path/value/type/offset/raw/traceback`
旁路。`category` 精确为：

| category | 边界 |
|---|---|
| `contract-invalid` | 已选输入渠道中的 document/value 违反公共协议；修复同一输入后才可能成功 |
| `invocation-invalid` | 在接受 document bytes 前，调用渠道、参数或互斥选择非法；不得伪装成 document invalid |
| `internal-failure` | registry/binder/state/conformance 或宿主内部故障；不得把它归罪于用户输入 |

唯一构造入口只接受 trusted `error_spec_id` 与该 spec 绑定的 typed params；category/reason/stage/retryable/
action 都从 immutable registry 派生，调用方不能逐字段传入或覆盖。registry key 是完整
`(category, stage, reason_code)`，其 value 再固定 `retryable/action/params_shape`。下表一行列多个 reason 时，
每个 reason 独立登记到该行 stage；只有明确写“笛卡尔积”的行才展开 stage/reason 组合：

同一格式失败来自不同 authority 时不能错误归责。入口在读取第一个 byte/value 前以静态 descriptor 固定
`source_role`，并由总函数 `P` 投影为 error fields：`external-document → contract-invalid/false/none`、
`invocation → invocation-invalid/false/none`、`runtime-owned → internal-failure/false/repair`。role 不进入 wire，
也不能从 payload、文件名、cwd、环境或调用方 flag 覆盖。下表中的 `P(role)` 表示分别物化对应
`(category,stage,reason)` spec，而不是运行时猜 category：

| category / stage | 当前登记的 `reason_code` | `retryable` / `action` / params shape |
|---|---|---|
| `P(source_role)` / `raw-byte-gate` | `protocol-json-raw-bytes-exceeded` | `P(source_role)` / `empty` |
| `P(source_role)` / `encoding-gate` | `protocol-json-bom-forbidden`、`protocol-json-utf8-invalid` | `P(source_role)` / `empty` |
| `P(source_role)` / `bounded-json-scan` | `protocol-json-syntax-invalid`、`protocol-json-depth-exceeded`、`protocol-json-nodes-exceeded`、`protocol-json-members-exceeded`、`protocol-json-duplicate-member`、`protocol-json-surrogate-invalid`、`protocol-json-string-codepoints-exceeded`、`protocol-json-string-bytes-exceeded`、`protocol-json-non-nfc`、`protocol-json-float-forbidden`、`protocol-json-non-finite-forbidden`、`protocol-json-integer-out-of-range` | `P(source_role)` / `empty` |
| `P(document_role)` / document-root、schema-bundle version dispatcher | `protocol-version-missing`、`protocol-version-axis-mismatch`、`protocol-version-type-invalid`、`protocol-version-unsupported`；与左侧两个 dispatcher 形成精确 `2 × 4` 笛卡尔积 | `P(document_role)` / `empty` |
| `P(value_role)` / canonical version dispatcher | 同上四个 `protocol-version-*` reason，与 `canonical-dispatch` 形成精确 `1 × 4`；已通过 §17.2 的 canonical invocation fragment 中 algorithm selector 属 `invocation`，document 内声明则取其 document role | `P(value_role)` / `empty` |
| `invocation-invalid` / validation-envelope version dispatcher | 同上四个 `protocol-version-*` reason，与 `validation-envelope-dispatch` 形成精确 `1 × 4` | `false` / `none` / `empty` |
| `P(cli_role)` / CLI version dispatcher | 同上四个 `protocol-version-*` reason，与 `cli-protocol-dispatch` 形成精确 `1 × 4`；输入 invocation 与 candidate machine result 分别取不同 role | `P(cli_role)` / `empty` |
| `P(selector_role)` / `root-dispatch` | `protocol-root-unknown` | `P(selector_role)` / `empty` |
| `P(selector_role)` / `digest-domain-dispatch` | `protocol-digest-domain-unknown` | `P(selector_role)` / `empty` |
| `P(value_role)` / `digest-validation` | `protocol-digest-mismatch`、`protocol-digest-family-mismatch` | `P(value_role)` / `empty` |
| `P(value_role)` / `canonical-preflight` | `protocol-canonical-depth-exceeded`、`protocol-canonical-nodes-exceeded`、`protocol-canonical-members-exceeded`、`protocol-canonical-duplicate-member`、`protocol-canonical-string-codepoints-exceeded`、`protocol-canonical-string-bytes-exceeded`、`protocol-canonical-integer-out-of-range`、`protocol-canonical-surrogate-invalid`、`protocol-canonical-non-nfc`、`protocol-canonical-type-invalid`、`protocol-canonical-key-type-invalid`、`protocol-canonical-cycle-forbidden` | `P(value_role)` / `empty` |
| `P(value_role)` / `canonical-array-validation` | `protocol-canonical-set-unsorted`、`protocol-canonical-set-duplicate`、`protocol-canonical-set-key-missing` | `P(value_role)` / `empty` |
| `P(value_role)` / `canonical-output-budget` | `protocol-canonical-output-bytes-exceeded` | `P(value_role)` / `empty` |
| `P(value_role)` / `draft-validation` | `protocol-structural-invalid` | `P(value_role)` / `empty` |
| `P(value_role)` / `typed-validation` | `protocol-scalar-invalid`、`protocol-enum-unknown`、`protocol-typed-invalid` | `P(value_role)` / `empty` |
| `P(value_role)` / `semantic-binding` | `protocol-binding-invalid` | `P(value_role)` / `empty` |
| `P(value_role)` / `error-envelope-validation` | `protocol-error-envelope-invalid`、`protocol-error-params-invalid` | `P(value_role)` / `empty` |
| `invocation-invalid` / `invocation-dispatch` | `protocol-invocation-invalid` | `false` / `none` / `empty` |
| `invocation-invalid` / `canonical-descriptor-dispatch` | `protocol-canonical-descriptor-unknown` | `false` / `none` / `empty` |
| `internal-failure` / `canonical-conformance` | `protocol-canonical-byte-drift` | `false` / `repair` / `empty` |
| `internal-failure` / `canonical-descriptor-dispatch` | `protocol-canonical-descriptor-invalid` | `false` / `repair` / `empty` |
| `internal-failure` / `root-dispatch` | `protocol-root-registry-invalid` | `false` / `repair` / `empty` |
| `internal-failure` / `digest-domain-dispatch` | `protocol-digest-domain-registry-invalid` | `false` / `repair` / `empty` |
| `internal-failure` / `schema-byte-check` | `protocol-schema-byte-drift` | `false` / `repair` / `empty` |
| `internal-failure` / `state-reconciliation` | `protocol-state-unknown` | `false` / `repair` / `empty` |
| `internal-failure` / `error-construction` | `protocol-error-construction-failed` | `false` / `repair` / `empty` |
| `internal-failure` / `internal-boundary` | `protocol-internal-failure` | `false` / `repair` / `empty` |

document-root、validation-envelope、schema-bundle、canonical 与 CLI version dispatcher 精确指
`root-dispatch`、`validation-envelope-dispatch`、`schema-bundle-dispatch`、`canonical-dispatch` 与
`cli-protocol-dispatch`。同一 `protocol-version-*` reason 不能搭配其他 stage/category；表中其他行也不形成
category/stage/reason 的隐式交叉积。
`document_role` 只允许 `external-document|runtime-owned`，`value_role` 允许三个 source role，
`selector_role` 与 `cli_role` 只允许 `invocation|runtime-owned`。因此同一 §17.2 stage/reason 仍能得到唯一 category，且
损坏 registry/cache 不会被归罪为用户 contract。CLI 外层 validation invocation 的 raw、Draft/typed envelope
shape 均属 `invocation`；成功解包后验证的用户 document 属 `external-document`，verified
release/registry/cache 重读属 `runtime-owned`。§17.3 internal direct-typed canonical API 只接收**已经派发算法**
对应的 payload，不接受可变 algorithm/version selector；公共版本协议仍不存在绕过 §17.2 的 direct-typed
dispatcher 入口。CLI input 的 protocol version 属 `invocation`；candidate 生成的 machine result 属
`runtime-owned`，其缺失/错类型/未知版本必须投影为 internal-failure，不能归罪于调用者。

为防 producer 表与 error registry 再次单向漂移，令 `V` 为 §17.1 已冻结的 version/root/domain/conformance
`(stage,reason)` 关系，`J` 为 §17.2 拒绝表的精确关系，`C` 为 §17.3 拒绝集合经下表补齐后的精确关系；令
`E_producer` 为本 registry 中声称承载这三节结果的条目投影。必须满足
`project_stage_reason(E_producer) = V ∪ J ∪ C`，并对 `J` 及可多 authority 消费的 V/C 条目完整展开所有合法
source-role projection。缺一项、多一项、stage 漂移或只更新 producer/reason 一侧都使 registry 无效；后续
小节新增自己的 layer reason 时也必须在同一变更把它加入中央 registry 与该等式，而不能在业务模块复制
第二张 enum。
后续小节必须复用 `protocol-structural-invalid`、`protocol-typed-invalid`、`protocol-binding-invalid`、
`protocol-invocation-invalid` 与 `protocol-internal-failure` 这些分层结果，不能为异常类名、schema keyword、
CLI parser 文本或 OS errno 临时拼 reason。增加/改动 registry entry 会改变 public accept/error observable，须按
§17.1 升所有承载该结果的版本并同步独立 oracle。

§17.3 此前有意留给本小节的 direct-typed/canonical 拒绝，现在唯一映射如下；raw positive twin 若有更早
缺陷仍使用 §17.2 reason：

| §17.3 单轴拒绝 | 唯一 `stage / reason_code` |
|---|---|
| depth/node/member/per-string code-point/per-string UTF-8/signed integer 越界 | `canonical-preflight` / 对应同名 `protocol-canonical-*-exceeded` 或 `protocol-canonical-integer-out-of-range` |
| 孤立 surrogate；non-NFC string | `canonical-preflight / protocol-canonical-surrogate-invalid`；`canonical-preflight / protocol-canonical-non-nfc` |
| float、byte sequence 或其他 unsupported host value；非 string object key；direct pair-sequence duplicate key；cycle | 分别为 `protocol-canonical-type-invalid`、`protocol-canonical-key-type-invalid`、`protocol-canonical-duplicate-member`、`protocol-canonical-cycle-forbidden`，stage 均为 `canonical-preflight` |
| set 未严格递增；composite key 相等；缺少由 `set-extractor-required` 拥有的 composite-key member | 分别为 `protocol-canonical-set-unsorted`、`protocol-canonical-set-duplicate`、`protocol-canonical-set-key-missing`，stage 均为 `canonical-array-validation` |
| descriptor S 的 closed root/item shape、unknown member、存在但 scalar type 非法，或缺少 `typed-shape-required` 的 `kind` | `typed-validation / protocol-typed-invalid`；必须先通过该层才进入 `canonical-array-validation`；缺 `id` 明确不属于本行 |
| 完整 canonical document 达到 `67,108,865` bytes | `canonical-output-budget / protocol-canonical-output-bytes-exceeded` |
| caller 显式传未登记 descriptor identity；registry 自身缺失/损坏已登记 descriptor | 前者为 `invocation-invalid / canonical-descriptor-dispatch / protocol-canonical-descriptor-unknown`；后者为 `internal-failure / canonical-descriptor-dispatch / protocol-canonical-descriptor-invalid`；均不得降级成 sequence |
| caller 选择未登记 root/domain key；已登记 key 的 root/domain descriptor 或完整 literal 自身损坏 | 前者沿用 `protocol-root-unknown` / `protocol-digest-domain-unknown`；后者分别为 `internal-failure / root-dispatch / protocol-root-registry-invalid` 与 `internal-failure / digest-domain-dispatch / protocol-digest-domain-registry-invalid` |
| 同一 digest nominal family 的 expected/computed 值不等；exact/composite nominal type 被互换 | 分别为 `digest-validation / protocol-digest-mismatch` 与 `digest-validation / protocol-digest-family-mismatch`；均不得尝试另一算法后转为成功 |

共享 child 引用仍按 occurrence 计数且合法，不能误报 cycle；serializer 输出漂移继续使用已经冻结的
`canonical-conformance / protocol-canonical-byte-drift`。上表只补齐 error observable，不改变 §17.3 的
typed value、预算、array 或 bytes 算法。

S 的 direct-typed conformance 路径固定为通用 `canonical-preflight → typed-validation →
canonical-array-validation → canonical-output-budget`；缺 `id` 依次通过前两层并在第三层停止，缺 `kind` 则在
第二层停止。§17.3 中 `D1/D2`、`A1/A2`、`K1` 与 `U1` 是例外标明的多缺陷同层顺序向量：`D1`、`A1`
与 `U1` 固定为 `canonical-preflight / protocol-canonical-type-invalid`，`D2` 与 `A2` 固定为
`canonical-preflight / protocol-canonical-non-nfc`，`K1` 固定为
`canonical-preflight / protocol-canonical-key-type-invalid`；不能拿“都拒绝了”代替 reason 一致。
同理，`S-order-1/2/3` 必须依次得到 set-key-missing、set-duplicate、set-unsorted；三项都位于
`canonical-array-validation`，但固定全局 reason priority 不能取代 descriptor/path/item encounter order。

record 自身是 canonical-safe typed object；需要 machine bytes 时必须使用 §17.3 canonical v1，因此 member
顺序固定为 `action,category,params,reason_code,retryable,stage`、无空白且无末尾 LF。最小 contract error
positive vector 精确为：

```json
{"action":"none","category":"contract-invalid","params":{},"reason_code":"protocol-version-missing","retryable":false,"stage":"root-dispatch"}
```

invocation category 的 positive vector 使用 §17.3 已登记 domain-key 边界，精确为：

```json
{"action":"none","category":"invocation-invalid","params":{},"reason_code":"protocol-digest-domain-unknown","retryable":false,"stage":"digest-domain-dispatch"}
```

非 canonical HTTP serializer 可以保持其所属 business projection 的字段顺序，但不能声称那些 bytes 是本
record 的 canonical bytes。stable record 及 `params` 必须**深度不可变**：构造时复制调用方 mapping，随后
冻结 record 和 mapping；修改原 mapping、尝试改任一顶层 field/写 `params[k]` 或重复序列化都不得改变任一
字段或 bytes。`frozen` model 包着可变 dict 不满足本条。

当前 stable protocol specs 全部绑定 `empty` params。按 action `64`、category `18`、reason `96`、stage `64`
的 grammar maxima 取保守组合，上述 canonical record 最多 `327` bytes、depth `1`、nodes `7`、members `6`，
远低于 §17.3 budget；这个 derived bound 由另一语言实现也必须复算为 `327`。未来若让 stable protocol error
使用非空 params，必须升级所有承载版本、重算本 bound 与 vectors，不能让 fallback 首次遇到输出预算失败。

#### Exact params shapes 与 business projection

当前公共 params-shape registry 只有下列三项；shape 的所有 key 都 required，不存在 optional/subset/额外
组合：

| shape id | exact object | nominal value / 当前用途 |
|---|---|---|
| `empty` | `{}` | 所有当前 stable protocol error |
| `protocol-reason` | `{"reason_code": R}` | `R` 必须是本小节已登记 `reason-code`；仅供 §11.4 把公共 protocol error 映射为 business code，不接受 raw reason string |
| `revision-conflict` | `{"current_revision": C,"expected_revision": E}` | `C/E` 均为 `nonnegative-i63`；只供 §11.4 两个 revision mismatch，顶层 error action 固定为 `refresh` |

三项 shape 的具体合法 twins 分别是 `{}`、
`{"reason_code":"protocol-version-missing"}` 与
`{"current_revision":12,"expected_revision":11}`。最后一项无论 source mapping 以
`current_revision→expected_revision` 还是反向 insertion order 构造，冻结后都必须得到上述 canonical key
顺序和完全相同 bytes；expected/current 数值不同是为了让错误实现不能靠 value 相等掩盖 key 对调。

`params` 必须是 flat closed object，不能包含 array/object/null、自由 string、exception、path、URL、filename、
environment、raw state/value、input key/index、schema path、offset、secret 或 traceback。定义 `opaque-id`、digest
等 nominal scalar 并不自动授权其作为 param；未来确需使用时，必须先登记新的 exact shape、静态 key、每个
key 的唯一 nominal type 与所属 error spec，不能退化成 `str | int | bool` 或“allowed key subset”。即使攻击者
原值是完全匹配 grammar 的 `secret123`，它仍不是 registry-owned/trusted scalar，不能因为 regex-safe 就回显。

§11.4 当前只完整登记两个 revision mismatch 的非空 shape/action；其余 business code 未来建立完整 descriptor
时，必须以 `business-error-code` 为 key 显式固定 HTTP、status 投影的 stage/retryable/error-action 与 params
shape，本小节不声称该业务矩阵已经存在。三种 action namespace 必须分开：blocklist 的
`block_new_install`、operation 的 `pause` 与 error remediation 的 `refresh` 不因都匹配 lower-snake 就可互换。
HTTP `detail` 只从 code 对应静态 i18n template 得到；template 不插入未登记 param，更不能使用
`str(exc)`、Pydantic error message 或 OS path。

#### 总函数归一、不可二次失败与审计投影

不受信值必须在构造宿主 Enum/Pydantic business model 和 stable error **之前**由边界总函数完成 registry
membership 与归类；或者进入显式保留 unknown sentinel、但绝不保存原值的 adapter。不能先让 Pydantic 生成
含 input/path 的 `ValidationError` 后再“翻译”，也不能先把 raw value 拼进 `phase/reason/path`，再指望 error
model 的 regex 充当 sanitizer。当前归一表如下：

| source class | 任意未知/损坏 observation 的固定结果 |
|---|---|
| 在 document typed-validation 中读取的 registry-owned enum member 未登记；包括 external document 与 runtime-owned contract document | category/retryable/action 取 `P(value_role)`，stage/reason/params 固定为 `typed-validation / protocol-enum-unknown / {}` |
| invocation channel、flag 或 selector 未知/冲突，且尚未接受 document bytes | `invocation-invalid / invocation-dispatch / protocol-invocation-invalid / false / none / {}` |
| 进入 lifecycle reconciliation 的持久化 state 或 transition before/after 未知/未来/损坏 | 在构造 strict enum/Pydantic model 前固定为 `internal-failure / state-reconciliation / protocol-state-unknown / false / repair / {}` |
| 已识别的 raw/encoding/version/canonical/schema/typed/binding 条件 | 按预先固定的 source role 查本小节 registry 静态 spec；不读取底层异常文本 |
| 未识别的 Pydantic/JSON/Unicode/OS/runtime exception | `internal-failure / internal-boundary / protocol-internal-failure / false / repair / {}` |

该规则对每个 lifecycle enum-bearing observation slot 量化，而不是只补某一种 state adapter。具体 durable
transition discriminator matrix 是
`position ∈ {layer,before,after} × observation ∈ {"future", "", "future state", "../future/state",
".." + U+005C + "future" + U+005C + "state", "future" + U+000A + "state",
"future" + U+0000 + "state", a^65, a^257, null, true, 0, [], {}}`。
每个 case 只把所选 position 的同一合法 token 替换成一个 observation，另外两个 position 保持不变；完整
`3 × 14` 个 case 必须都得到逐字段、逐字节相同的 canonical error：

```json
{"action":"repair","category":"internal-failure","params":{},"reason_code":"protocol-state-unknown","retryable":false,"stage":"state-reconciliation"}
```

wire、HTTP detail、operation/last_error、普通日志、audit 与 doctor material 都不得包含上述任一 observation
的原文、长度、truncate、basename、escape、base64、hash/HMAC、prefix 或“安全化”片段；否则相同 error 会
变成输入 equality oracle 或 secret side channel。已知非法 transition 的业务语义由所属状态机设计
拥有，不在这里创建 transition allowlist；本表只冻结**未知值先归一**这一跨入口不变量。

producer 只能调用 `make_error(spec_id, typed_params)`。如果 internal caller 给出未知 spec、试图覆盖
category/stage/action/retryable、给错 shape/type，或构造/冻结/canonical preflight 自身失败，公共边界返回一份
预验证、预冻结、empty-params 的
`internal-failure / error-construction / protocol-error-construction-failed / false / repair / {}` singleton；不得
递归调用同一个失败 builder。singleton 的预生成 canonical bytes 精确为：

```json
{"action":"repair","category":"internal-failure","params":{},"reason_code":"protocol-error-construction-failed","retryable":false,"stage":"error-construction"}
```

consumer 验证外部携带的 stable record 时，字段/类型/未知 member/非法
category-stage-reason-action-retryable 组合统一为
`error-envelope-validation / protocol-error-envelope-invalid`，只有 params key/shape/value 错误归
`error-envelope-validation / protocol-error-params-invalid`。两项的 category/retryable/action 取预先固定的
`P(value_role)`、params 固定 `{}`；外部 record 是 contract-invalid，损坏的 persisted/internal record 是
internal-failure/repair，不回显哪一个动态 key/value 出错。

consumer 的多缺陷顺序也唯一：输入先受 §17.2；之后先核对六字段 exact set 与 JSON 类型，再核对
category、`(category,stage,reason_code)` registry tuple、retryable/action，只有这些全部合法才检查 params
shape/key/value。因此含非法 tuple 与非法 params 的同一 record 先得到 `protocol-error-envelope-invalid`；不能因
语言 map iteration、Pydantic error 顺序或 JSON member 顺序改变。合法输入 object 的 member 顺序不影响 typed
结果，重新输出时仍使用上方 canonical 顺序。

以下单轴矩阵是独立 oracle 的最低覆盖；每个 mutation 都以本节合法 error 或 params positive twin 为基线：

consumer 判断的是**变更后的完整 record**，不是字段是否来自另一个 spec。只改一个 stage/category 后，若
完整 tuple 仍已登记且 retryable/action/params 也满足该 spec，就仍是正例；只有改后 tuple 未登记或其固定
字段不匹配才是反例。以下三项都从上方最小 contract error 出发，其余五字段保持完全相同：

| consumer 的单字段替换 | 完整 tuple 与唯一结果 |
|---|---|
| `stage:root-dispatch→canonical-dispatch` | `contract-invalid / canonical-dispatch / protocol-version-missing` 已由 `P(value_role)` 登记；必须 accept，canonical bytes 仅替换 stage 的 string value |
| `stage:root-dispatch→semantic-binding` | stage 与 reason 分别已登记，但 `contract-invalid / semantic-binding / protocol-version-missing` 未登记；必须返回 `error-envelope-validation / protocol-error-envelope-invalid` |
| `category:contract-invalid→invocation-invalid` | category 自身已登记，但 `invocation-invalid / root-dispatch / protocol-version-missing` 未登记；必须返回同一 envelope-invalid |

三项分别作为合法跨 spec 替换正例、stage tuple 反例与 category tuple 反例物化；不能只测独立字段的
membership，也不能把第一项计入拒绝覆盖。producer 的 `make_error(spec_id, typed_params)` 仍禁止调用方
override 任一派生字段，即使覆盖后的 record 恰好匹配另一合法 spec；consumer accept 不授予 producer 字段
覆盖权限。本次修正使反例表服从既有 registry 与 consumer 算法，不增删 registry entry、不改变这两者已定义
的 accept/reject、error shape 或 machine bytes，故按 §17.1 不升 wire version；oracle 材料按 §17.8 绑定修订后的
design commit，不原地覆盖旧 expected。

| 单轴 mutation | 唯一结果 |
|---|---|
| 分别删除六个 required field；新增 `exception`/`detail`/`path` 任一 field；把任一 strict field 改为 null/错类型 | consumer 返回 `error-envelope-validation / protocol-error-envelope-invalid` |
| reason grammar 正确但未登记；只改 stage/category 且改后完整 tuple 未登记；`retryable:false→true`；`action:none→repair` | consumer 返回 `error-envelope-validation / protocol-error-envelope-invalid` |
| category/stage/reason/action 任一 string 分别改为空、上限加一、uppercase、slash、U+000A 或 U+0000 | consumer 一律返回 `error-envelope-validation / protocol-error-envelope-invalid`，不旁路成普通 scalar/enum reason |
| `{}` 增加 unknown key；`protocol-reason` 改成 grammar-safe 但未登记 reason；`revision-conflict` 少/多一 key或含负数/bool/string | consumer 返回 `error-envelope-validation / protocol-error-params-invalid` |
| 任一 params value 改成 nested object/array、exception text、slash path、control string 或 secret-shaped string | consumer 返回 `error-envelope-validation / protocol-error-params-invalid` |
| producer 对同一 spec 做上述 override/params mutation | 固定 `error-construction / protocol-error-construction-failed`，不是 Pydantic `ValidationError`、`ValueError` 或 OS exception |
| 构造后修改 source mapping、顶层 field 或已暴露 `params` | error/bytes 保持完全不变；mutation 失败且没有 mutable alias |
| 同一 spec/params 重复构造，或只改变 params insertion order、cwd、locale、timezone、底层 exception type/message | canonical bytes 完全相同；环境与 exception 不得成为隐式字段或排序依据 |

审计投影只记录已登记 category/reason/stage/retryable/action 和按 ASCII 排序的**静态 param key 名**，默认不
记录 param value；§13.2 允许的 operation/model/artifact/generation ID 需要时从其受信上下文单独记录，不能从
error raw input 回收。Pydantic `ValidationError`、JSON decoder message、exception class/module、`repr`、errno
文本和 traceback 可以作为进程内 control-flow cause 供明确 adapter 分类，但不得序列化到 wire、HTTP detail、
operation/last_error、普通日志、audit、持久状态或 doctor bundle；其中的用户内容、path 与 secret 也不得通过
truncate/basename/escape/base64/hash/HMAC 变体输出。production 可观察面只保留固定 spec fields 与静态 param
keys，不存在自由 exception-text 调试旁路。

历史 `169d2bc` 的 `SafeIdentifier` regex、可变 `dict` params 与 `code -> allowed-key subset` 只作为失败
证据：后续单入口 sentinel 曾修过一种 unknown task state，但另一路又把 raw before/after 拼入 phase，空白、
路径字符和超长值遂令错误构造二次抛出 Pydantic `ValidationError`。本节的根修是“先总函数归类，再由静态
spec 构造深度不可变 record”，不是继续给某个 state/exception 打局部补丁；它不恢复历史实现、schema、
fixture 或 WIT，也不定义 #108–#113 的业务 code/params 全集、root/context、CLI output/exit 或 oracle runner。

### 17.5 Contract root descriptor、context envelope 与不可降级验证层

本小节是 contract root 的 **validation descriptor projection**、`validation_envelope_version=1` wire shape、
required context identity 与完整验证编排的唯一 owner。§17.3 已拥有的 canonical array/set declaration 和
digest-domain 关系继续由其所属 registry 管理；实现可以把这些投影聚合在同一不可变 root descriptor 中，
但不能把 validation metadata 拆成 Pydantic adapter、CLI allowlist 和 binder 表三份可独立漂移的事实源。
本小节不登记 #108–#113 的任何业务 root、业务 context role 或业务 binder，也不定义 schema bundle bytes、
CLI machine output/exit code 或 oracle 文件布局。

公开 validation 的成功含义只有一个：所选 root 的 descriptor、目标 document、全部 required context 和
semantic binder 按本小节完整执行后得到 `final-valid`。Draft PASS、typed model 构造成功或某个单文档 helper
返回都只是中间事实，不能命名为 root valid、不能写入 verified registry/cache，也不能被管理 API、CLI 或
其他 consumer 投影成成功。

#### Root validation descriptor projection

root registry 仍以 §17.1 的精确 `(root_name, schema_version)` 二元组为 key。每一项的 validation projection
是下列 closed typed record；八个 member 全部 required，禁止 null、unknown member、默认值和由名字拼出的
隐式 key：

| member | 精确 nominal type | 冻结语义 |
|---|---|---|
| `root_name` | §17.4 `root-name` | 必须逐字等于 registry key 的 root 部分；descriptor 自身不把版本编码进名字 |
| `schema_version` | 已登记正整数 `protocol-version` | 必须逐值等于 registry key 的 version 部分；不能是 range、`latest` 或另一 root 的版本 |
| `draft_root_key` | §17.4 `registry-key` | 在同一 descriptor snapshot 中解析到唯一 Draft root；不是调用方可传的 URI、文件路径或 `$id` |
| `typed_shape_key` | §17.4 `registry-key` | 解析到唯一 strict typed validator；不 coercion、不补默认、不删除 unknown member |
| `binding_kind` | registered enum `standalone` 或 `bound` | 明确该 root 是否需要外部 authority/context；不能从 `required_contexts` 是否恰为空临时猜测 |
| `required_contexts` | context-requirement 的有限 array | 精确列出 complete validation 所需的全部 context identity；没有 wildcard、optional、one-of 或“当前值” |
| `semantic_binder_key` | §17.4 `registry-key` | 在同一 snapshot 中解析到一个确定性 binder；standalone 也必须显式登记并实际调用，不能以 null/`none` 表示跳过 |
| `public_validation_capabilities` | closed array，v1 只允许 `[]` 或 `["complete"]` | `["complete"]` 才允许把该 root 作为公开 envelope 的目标；空 array 只允许它作为内部 context/组成部分，没有 `draft_only`、`typed_only` 或 `skip_binding` |

每个 `required_contexts` item 又是恰含以下三个 required member 的 closed record：

```json
{"role":"authority","root_name":"managed-local-llm/example","schema_version":1}
```

这里的 JSON 只展示 shape，`managed-local-llm/example` 与 `authority` **不是登记值**。`role` 是满足
§17.4 `registry-key` grammar、由当前目标 descriptor 局部拥有的大小写敏感 literal；`root_name` 与
`schema_version` 必须精确命中另一个已登记 descriptor。context identity 是完整三元组
`(role, root_name, schema_version)`，不能只按 role、root 或 version 去重，也不能把两个 namespace 中字面
相同的 token 当成同一 nominal value。required array 内三元组不得重复；其 declaration order 是 descriptor
的一部分，binder 只收到按该顺序建立的只读 identity mapping，不观察调用方 map iteration order。

v1 descriptor snapshot 还必须在接收 document 前一次性满足以下闭合条件：

1. `(root_name,schema_version)` 全局唯一，projection 中的两个 identity member 与 registry key 精确相等；
2. `draft_root_key`、`typed_shape_key`、`semantic_binder_key` 和 §17.3 由同一 root identity 拥有的 canonical
   metadata 全部在同一不可变 snapshot 中可解析，不跨 release 拼装；
3. `binding_kind=standalone` 当且仅当 `required_contexts=[]`；`binding_kind=bound` 当且仅当至少有一个
   required context；两种 root 都有且实际调用一个 binder；
4. required context 指向的 descriptor 必须存在且为 `standalone`。v1 envelope 是一个 flat authority set，
   不递归展开 bound context，也不允许 context dependency cycle；未来若需要嵌套依赖，必须升级 validation
   envelope、受影响 root 与 schema bundle，并先冻结唯一拓扑/首拒顺序；
5. capability 只能来自当前 closed allowlist。context descriptor 是否含 `complete` 不影响其作为已选目标的
   内部 required context 被验证；只有 envelope 顶层目标需要公开 capability；
6. binder 与 validator 都绑定 descriptor snapshot 的精确 identity。改变 required context、role、执行顺序、
   binder predicate 或任一 accept/reject observable 必须按 §17.1 建立新 root version；不能保持同版本只换
   callable。

任一条件不成立都表示 runtime-owned root registry 损坏，唯一结果为
`internal-failure / root-dispatch / protocol-root-registry-invalid / false / repair / {}`。尤其 descriptor 声称
某个 binder key、实现却未注册它时，不能把该 root 降为 standalone、调用名称相似的 binder、跳过 semantic
层或归罪于用户 document。validator 必须持有一次解析完成的 immutable snapshot 直至本次调用结束；验证中途
registry 更新只能供下一次调用选择，不能产生 descriptor/binder TOCTOU。

semantic binder 的抽象签名固定为“一个深度不可变的 target typed value + 一个按 required declaration order
建立、以完整 context identity 为 key 的深度不可变 typed mapping → `accept|reject`”。binder 不能读取全局
“current registry”、数据库最新 row、cwd、文件名、环境默认、clock 或 network，也不能修改 document/context、
补默认或返回自造 error fields。业务若需要 registry snapshot、catalog、operation ledger 或其他 authority，
它必须把精确 root/version 的 document 作为 required context 放入 envelope。binder 正常返回 `reject` 是输入
binding failure；未识别返回、异常或 side-effect failure 是 internal fault，两者不能互相转换。

#### `validation_envelope_version=1`

公开 complete validation 只接受一份 raw JSON envelope。v1 顶层恰有四个 required member，context wrapper
恰有三个 required member；两层都是 closed object：

```json
{
  "validation_envelope_version": 1,
  "root_name": "managed-local-llm/example",
  "document": {"schema_version": 1},
  "contexts": [
    {
      "role": "authority",
      "root_name": "managed-local-llm/example-context",
      "document": {"schema_version": 1}
    }
  ]
}
```

上例的 root/role 仍只是 shape placeholder，不登记任何名字。目标 identity 是
`(root_name, document.schema_version)`；每个 context identity 是
`(role, root_name, document.schema_version)`。wrapper 不复制第二个 `schema_version`，因此不存在 wrapper 与
document 两份版本谁优先的问题。`document` 与每个 context `document` 都必须是 JSON object，并由自身
root-local `schema_version` 派发；context array 可以为空，array index 只决定多个坏 context 的 encounter
order，不属于 context identity。完整合法 inventory 与 descriptor 三元组集合精确相等后，binder 获得的是按
descriptor declaration order 重建的 mapping，所以交换两个合法 context wrapper 不改变最终 binding 语义。

envelope 自己的 Draft/typed shape 只验证这两层 wrapper、container 与 selector 的 nominal 边界；嵌入的
`document` 在此只要求是 object，root-local member、`schema_version` 的存在/值、closed shape 和业务谓词都由
后续对应 dispatcher/Draft/typed 层拥有。outer schema 不得按 target root 展开 `oneOf`、给 `contexts` 加
`uniqueItems`，或把 descriptor 的 required inventory复制进 wrapper schema；否则同一 document/context 缺陷会
被错误归为 invocation structural failure，并旁路下方固定 barrier。

整份 envelope 的原始 octet sequence 只执行一次 §17.2 raw/encoding/bounded scan，target 与所有 context 的
wrapper、key、document、node/member/string/depth 都计入同一预算；不得把每个嵌入 document 分别套用一份
64 MiB 或 node/member 配额。context 不是路径、DB handle、registry selector 或“请读取当前状态”的占位符，
envelope 外也没有隐式 context channel。调用方少传时失败关闭，多传的 document 即使有效也不能扩大 binder
authority；validator 不搜索磁盘、进程内 singleton、环境变量或最新 registry 来补齐。

`validation_envelope_version` 只按 §17.1 的 `validation-envelope-dispatch` 处理；目标/context document 的
`schema_version` 只按各自 `root-dispatch` 处理。root name、role、version、document 或 contexts 不能从 CLI
argument、文件名、schema bundle、另一 context 或 release 默认互相回填。public entrypoint 的 identity 固定为
`complete`，v1 不接受调用方 capability/level selector，且目标 descriptor 必须含该 capability。任何另建的
`draft`、`typed`、`schema_only`、`skip_binding` entrypoint，或试图增加同义 flag/argument，都在接受 document
前唯一归为
`invocation-invalid / invocation-dispatch / protocol-invocation-invalid`；把此类 member 塞进 envelope 则因
closed shape 在 envelope Draft 层拒绝。后续 CLI 只能映射这项规则，不能创建第二套降级入口。

v1 **不定义** `runtime-owned` validation-envelope 重读入口。§17.4 的 `runtime-owned` role 继续适用于由各自
owner 重读的 contract document、registry、cache 与 machine result，但这些状态不能包装成这里的公开 envelope
后改写归责。若后续确需持久化并重读完整 validation envelope，必须先在中央 error spec 中同时登记其 raw、
version dispatch、wrapper Draft/typed 与 inventory 的 `runtime-owned → internal-failure/repair` 投影，并补齐同一
输入在两种静态入口下的 conformance vectors；在此之前实现不得从路径、存储位置、field 或 flag 猜出该入口。
这个排除项避免为了 #128 扩建尚无 owner 的第二条状态协议，也使当前
`validation-envelope-dispatch` 只有 §17.4 已登记的 `invocation` tuple。

#### 唯一执行顺序与首次拒绝

一次 public `complete` 调用固定下列 barrier。前一项未成功时不进入后一项；“先跑便宜的 typed 再补 Draft”、
对 context 边读边 bind、binder 失败后退回单文档 valid、或先返回成功再异步核对 authority 均不合法：

1. 在读取首 byte 前由 public `complete` entry descriptor 把 envelope wrapper 固定为 `invocation` source role，
   把成功解包后的 target/context document 固定为 `external-document`；调用方不能以 field/flag 覆盖，且本
   pipeline 不接受 `runtime-owned` envelope；
2. 对完整 envelope 依次执行 §17.2 `raw-byte-gate → encoding-gate → bounded-json-scan`；
3. 执行 `validation-envelope-dispatch`，随后对 v1 wrapper 执行 Draft structural validation，再执行 strict
   typed validation；outer shape 的失败按 `invocation` 投影；
4. 先派发 target `(root_name,schema_version)`，再按 envelope array index 派发每个 context root/version；
   取得并固定同一 immutable descriptor/binder snapshot，检查目标的 `complete` capability；
5. 建立 Draft barrier：先 target document，后按 envelope array index 的每个 context document，全部执行其
   `draft_root_key`；任一 structural failure 终止，尚未调用任何 typed validator 或 binder；
6. 建立 typed barrier：仍按 target 后 context array index，全部执行其 `typed_shape_key`；任一失败终止，
   尚未调用任何 semantic binder；
7. 进入 semantic-binding barrier：先比较 supplied context identity multiset 与 required identity set；少一个、
   多一个、重复、错误 role、错误 root 或**已登记但不属于该 slot 的 version**都拒绝。inventory 精确时，按
   target descriptor 的 required declaration order 依次调用每个 standalone context 的 binder，全部 accept 后
   才调用 target binder；
8. 只有 target binder 明确返回 `accept` 才产生 `final-valid`。任何 canonical/digest/export/业务动作都在此后，
   且不能反向把早期失败改成成功。

上述顺序还冻结多缺陷输入的首次结果：同一 envelope 中 target 总在 context 前，同层 context 按 wire array
index；所有 document 的 Draft barrier 完成前不进入任一 typed validator，所有 typed barrier 完成前不进入
inventory 或 binder。inventory 的本地顺序为 `duplicate → missing → extra/mismatched identity`，其中 wrong
role/root/version 视为 supplied extra 与 required missing 的一对，但仍只返回同一个 binding result，不暴露
哪一项、index、root、role 或 version。binder 顺序只用 descriptor declaration order；同一 binder 内部的首拒
由该业务 root 后续 predicate 自己冻结，不能按 exception text 或宿主 map order决定。

稳定结果只复用 §17.1–§17.4 已登记 spec，不新增异常类名 reason：

| 条件 | 唯一 stable protocol 结果 |
|---|---|
| envelope required/closed/container/scalar shape 不成立 | `invocation-invalid / draft-validation / protocol-structural-invalid / false / none / {}`；若 Draft 已明确交给 typed-only predicate，则使用下一行 |
| envelope strict typed/nominal predicate 不成立 | `invocation-invalid / typed-validation / protocol-typed-invalid`、`protocol-scalar-invalid` 或 `protocol-enum-unknown` 中由 predicate owner 唯一登记的一项；其余字段固定 `false / none / {}` |
| target/context `root_name` 未登记 | 按 selector role 使用 `root-dispatch / protocol-root-unknown`；不尝试相似名字或 context 默认 |
| target/context document 的 root-local version 缺失、跨轴冒充、类型错误或未登记 | 按该 document role 使用 §17.1 对应 `root-dispatch / protocol-version-*`；unknown version 不进入 Draft |
| target 或 context document 的 Draft root 拒绝 | 按 document role使用 `draft-validation / protocol-structural-invalid / {}` |
| target 或 context document 的 strict typed validator 拒绝 | 按 document role使用 `typed-validation / protocol-typed-invalid`、`protocol-scalar-invalid` 或 `protocol-enum-unknown` 的唯一 owner |
| supplied/required context inventory 不等，或 context binder/target binder 对完整 typed inputs 正常返回 `reject` | inventory 取 `invocation` role，document authority predicate 取 target/context document role；两者均为 `semantic-binding / protocol-binding-invalid / {}`，category/action 由 §17.4 `P(role)` 区分 |
| descriptor/context/binder key 缺失、重复、损坏或不满足 snapshot 闭合条件 | `internal-failure / root-dispatch / protocol-root-registry-invalid / false / repair / {}` |
| 已解析 binder/validator 抛异常、返回 `accept`/`reject` 以外的值或发生未分类宿主故障 | `internal-failure / internal-boundary / protocol-internal-failure / false / repair / {}`；不能伪装成用户 binding-invalid |
| caller 请求不存在的分层 entrypoint/selector，或目标 descriptor 未公开 `complete` | `invocation-invalid / invocation-dispatch / protocol-invocation-invalid / false / none / {}` |

所有 error 继续遵守 §17.4 的 closed/deeply immutable/canonical-safe record；machine result、日志、audit 与
doctor material 都不得附带 document/context、dynamic path/index、root/role 原始值、binder 名、Pydantic
message 或 exception text。已登记 root/stage/reason 可作为静态审计 token，但不能利用“错的是第几个 context”
建立输入内容 oracle。

#### Conformance-only descriptor family 与正反例

在业务 root 尚未由 #108–#113 登记前，独立 oracle 使用下面的 **conformance-only snapshot H** 物化本小节，
避免从未来业务模型、candidate adapter 或“当前 registry”反推 expected。H 只在 harness 的 descriptor-injection
seam 存在，不加入 production root registry、schema bundle 或 public selector；production 遇到这些名字仍按
未登记 root 拒绝。harness 仍以同一个 public `complete` entry 语义验证注入的 H；injection 只替换 immutable
descriptor snapshot，不跳过 `public_validation_capabilities`。所有 shape 都是 strict closed object、无默认、
无 coercion；`subject_id/authority_id` 使用 §17.4 `opaque-id`，`allow` 使用 strict boolean。A1 与 A2 除
`schema_version` literal 外 shape 完全相同，专门
让 wrong-version vector 只改变一个版本轴；AX 与 A1 的 document shape/version 完全相同但 root identity
不同，专门让 wrong-root vector 只改变 `root_name`。新增 AP 与 A1 的 document shape/version 也完全相同，
但 AP 显式公开 `complete`，为 A1 的空 capability 反例提供同 snapshot 内的合法 target：

| symbol / exact identity | `draft_root_key` / `typed_shape_key` | kind / required contexts | `semantic_binder_key` / capability |
|---|---|---|---|
| S = (`managed-local-llm/validation-standalone`, `1`) | `validation-standalone-draft-v1` / `validation-standalone-typed-v1`；document=`{schema_version,subject_id}` | standalone / `[]` | `conformance-accept-v1` / `["complete"]` |
| A1 = (`managed-local-llm/validation-authority`, `1`) | `validation-authority-draft-v1` / `validation-authority-typed-v1`；document=`{schema_version,authority_id}` | standalone / `[]` | `conformance-accept-v1` / `[]` |
| A2 = (`managed-local-llm/validation-authority`, `2`) | `validation-authority-draft-v2` / `validation-authority-typed-v2`；document 与 A1 同 shape，version literal 为 `2` | standalone / `[]` | `conformance-accept-v1` / `[]` |
| AX = (`managed-local-llm/validation-authority-twin`, `1`) | `validation-authority-twin-draft-v1` / `validation-authority-twin-typed-v1`；document 与 A1 完全同 shape | standalone / `[]` | `conformance-accept-v1` / `[]` |
| AP = (`managed-local-llm/validation-authority-public`, `1`) | `validation-authority-public-draft-v1` / `validation-authority-public-typed-v1`；document 与 A1 完全同 shape | standalone / `[]` | `conformance-accept-v1` / `["complete"]` |
| P = (`managed-local-llm/validation-policy`, `1`) | `validation-policy-draft-v1` / `validation-policy-typed-v1`；document=`{schema_version,allow}` | standalone / `[]` | `conformance-policy-allow-v1` / `[]` |
| B1 = (`managed-local-llm/validation-bound-one`, `1`) | `validation-bound-one-draft-v1` / `validation-bound-one-typed-v1`；document=`{schema_version,subject_id}` | bound / `[authority→A1]` | `conformance-bind-authority-v1` / `["complete"]` |
| B2 = (`managed-local-llm/validation-bound-many`, `1`) | `validation-bound-many-draft-v1` / `validation-bound-many-typed-v1`；document=`{schema_version,subject_id}` | bound / `[policy→P, authority→A1]` | `conformance-bind-authority-policy-v1` / `["complete"]` |

当前 H 恰有八个 descriptor、七个不同 root selector；材料 `snapshot_id` 固定为
`validation-h-public-authority-v1`。它是追加 AP 的新不可变 harness 输入，旧七项 descriptor 的全部字段和
语义保持原样，尤其 AX 的 capability 仍为 `[]`。旧设计 commit 对应的 H、实验及已审定材料保留原身份与
bytes，不能原地重写。AP 从新 root identity 的 v1 开始；不把 AX v1 改为公开 target 来绕过同版本 observable
约束。production root/bundle 集合、五个 wire version、bundle 包装/导出函数与 canonical bytes 规则均未变；
如同 §17.6 的 B0 与 B-H 可使用同一 v1 包装，新 H 的不同导出 bytes 来自不同的注入输入，不是同一输入
输出漂移。#116 的材料必须绑定此修订的 design commit；已有审定 policy 如需纳入新 H，按 §17.8 建立新 id。

`conformance-accept-v1` 必须被实际调用并对已通过 typed shape 的 S/A1/A2/AX/AP 返回 accept；它不是“缺
binder”的 sentinel。P 的 `conformance-policy-allow-v1` 当且仅当 typed `allow == true` 时 accept，`false` 时
正常 reject。B1 binder 当且仅当 `document.subject_id == A1.authority_id` 时 accept；B2 还要求
同一 subject/authority 等式，并检查收到的 mapping identity encounter order 精确为
`[policy/P, authority/A1]`。`P.allow` 的 accept/reject 只由 P standalone binder 拥有，不在 B2 重复一项会被
前层遮蔽的同义 predicate。这些名字和谓词只为验证公共编排，不能复用为业务 authority。H 中 A2 使全局已知
version 集合含 `2`，但 B1 只登记 v1，因此 wrong-version 反例能到达 context inventory，而不是被全局
unknown version 提前遮蔽；AX 则让
wrong-root 反例通过 root dispatch、Draft 与 typed 后才到达 inventory。H 不改变 §17.1 所述 production
snapshot 的 `U={1}`。

四条 positive envelope 精确为：S + `{"schema_version":1,"subject_id":"subject-01"}` + `[]`；
AP + `{"schema_version":1,"authority_id":"subject-01"}` + `[]`；B1 + 与 S 相同的
target document + 单个 `authority/A1` context
`{"schema_version":1,"authority_id":"subject-01"}`；B2 + 同一 target、上述 A1，再加 `policy/P` context
`{"schema_version":1,"allow":true}`。四者都必须执行完整 raw/envelope/dispatch/Draft/typed barrier；S/AP 各自
随后调用一次 `conformance-accept-v1 → accept`，B1 依次调用 A1 accept binder 与 B1 binder。B2 的初始 wire array
刻意保持词法顺序
`[authority/A1, policy/P]`，与 descriptor 的反词法 declaration order 不同；其唯一 binder trace 必须为
`P conformance-policy-allow-v1 → A1 conformance-accept-v1 → B2 conformance-bind-authority-policy-v1`，且 B2
收到的 mapping identity order 必须为 `[policy/P, authority/A1]`，最后才得到 `final-valid`。交换 B2 两个合法
context wrapper 后仍须得到完全相同的 trace、mapping order 与 `final-valid`；按 role/root 排序、沿用 wire
顺序或依赖宿主 map iteration 的实现至少会违反一个 positive vector。

下表每项都为一个 descriptor-owned guard 构造可达见证。第一项从 AP 的完整合法 envelope 出发，只把顶层
`root_name` 换成 A1，document、contexts、operation、source-role 与 H snapshot 全部不变；不修改 descriptor
capability，也不把移除 guard 后的 A1 冒充原候选的合法正例。各项从对应 positive twin 出发只改变所述单轴。
除目标层外的所有前置层继续
成功；把目标 guard 删除或错误接受后，该 case 必须变成 `final-valid`、改变上方精确 binder trace，或进入表中
明确更后层，否则它被其他 guard 遮蔽，不能算覆盖：

| guard 基线 / 单轴 mutation | 唯一首次结果 |
|---|---|
| AP：只把顶层 `root_name` 从 `managed-local-llm/validation-authority-public` 改为 `managed-local-llm/validation-authority`（A1），document=`{"schema_version":1,"authority_id":"subject-01"}`、contexts=`[]` 不变 | outer validation 与 A1 root dispatch PASS 后，因 capability=`[]` 得到 `invocation-invalid / invocation-dispatch / protocol-invocation-invalid`；target Draft/typed/binder 调用数均为零。仅移除 capability guard 时，A1 Draft/typed、空 inventory 均 PASS，调用一次 `conformance-accept-v1 → accept` 后到达 `final-valid` |
| B1：只把 target root 改成 grammar-valid 未登记 `managed-local-llm/validation-unknown` | `invocation-invalid / root-dispatch / protocol-root-unknown` |
| B1：只把 target `schema_version:1` 改为 H 中已知但只属于 A 的 `2` | `contract-invalid / root-dispatch / protocol-version-unsupported` |
| B1：只删除唯一 authority context | `invocation-invalid / semantic-binding / protocol-binding-invalid` |
| B1：只增加完整合法的 `policy/P` context | 同上；extra context 不因自身 valid 扩大 authority |
| B1：只复制完整合法的 authority/A1 wrapper | 同上；duplicate inventory 在 binding barrier 拒绝 |
| B1：只把 authority wrapper 的 role 改成 grammar-valid `policy` | 同上；不得按 root/version 猜回 authority role |
| B1：只把 authority wrapper 的 root 从 A1 改成同 shape/version 的 AX | 同上；AX root dispatch、Draft 与 typed 均 PASS 后才证明 inventory 比较完整 `(role,root,version)` |
| B1：只把 A1 document 的 `schema_version:1` 改成 H 已登记且 shape 相同的 `2` | 同上；A2 root dispatch、Draft 与 typed 均 PASS 后才证明 wrong required version guard |
| B1：只把 target `subject_id` 从 `subject-01` 改成另一合法 `missing-01` | `contract-invalid / semantic-binding / protocol-binding-invalid`；证明 typed-valid 不等于 authority 存在 |
| B1：只把 A1 `authority_id` 从 string 改为 boolean `true` | `contract-invalid / draft-validation / protocol-structural-invalid`；不得继续 inventory/binder |
| B2：只把 P 的 typed-valid `allow:true` 改为 `false` | `contract-invalid / semantic-binding / protocol-binding-invalid`；binder trace 精确只有 `P conformance-policy-allow-v1 → reject`，A1 context binder 与 B2 target binder 调用数均为零 |
| B1：document 不变，只从 H 的 binder registry 删除 `conformance-bind-authority-v1` | `internal-failure / root-dispatch / protocol-root-registry-invalid`；不能退回单文档 valid |
| 任一四条 positive：只把 `complete` public entrypoint 改成不存在的 `typed`、`draft` 或 `skip_binding` entrypoint/selector | `invocation-invalid / invocation-dispatch / protocol-invocation-invalid`；target validator 调用数为零 |
| 任一四条 positive：envelope 只新增 `validation_level:"typed"` | `invocation-invalid / draft-validation / protocol-structural-invalid`；unknown member 不能成为降级开关 |

另有一组有意包含多个缺陷、只验证 barrier 顺序而不计单轴覆盖的 vectors：B2 的 target 增加 unknown member，
A1 把 `authority_id` 改成 boolean，P 把 `allow` 改成 string，并分别反转各 object 的 member insertion order 与
两个 context wrapper 的 array order，仍必须先得到 target 的
`draft-validation / protocol-structural-invalid`；target 恢复后必须按 context wire index 返回首个 Draft failure，
不能先进入任一 typed validator。再令所有 Draft shape 合法，并令 target、A1、P 的 conformance typed hook
分别固定返回 `protocol-typed-invalid`、`protocol-scalar-invalid`、`protocol-enum-unknown`；无论 object member
insertion order 如何，target 都先得到
`contract-invalid / typed-validation / protocol-typed-invalid`，binder 调用数为零。target hook 恢复后才由
context wire index 决定 A1/P 中哪个 typed reason 先出现。这些 hook 只观察编排，不登记 production typed
predicate，也不提前定义 #129 的 Draft annotation。

历史候选的 `ContractRoot(name, adapter)`、独立 `CROSS_CONTRACT_INVARIANTS` 和
`validate_operation_response_binding(...)` 只作为失败证据：R1 已补 response/registry binder，R2 又建立只接
`root + stdin document` 的 validator，R3 再补 import mutation binder，但 CLI 始终只调用
`validate_contract_document`，于是 typed-valid、authority 不存在的 response 仍可返回 valid。根因不是漏写
两个函数调用，而是 root selector 没有 required context/binder/capability 的单一验证计划。本小节以 descriptor
闭合引用、flat exact context、全局 Draft/typed barrier 和唯一 `complete` capability 根修该旁路。为防止
“字段已声明、执行面却未消费”的同类漂移，H 还必须对 `public capability / context role / context root /
context version / standalone binder reject / declaration order` 保持上述 guard-witness closure：前层可达，移除
目标 guard 会改变最终结果或精确 trace。新增 descriptor-owned guard 时必须在同一变更补齐这一闭包，不能只写
prose 或用仍会被另一 guard 拒绝的 masked vector 代替；本节不恢复旧 Python、schema、fixture、WIT 或任一
业务 binder。

### 17.6 Schema bundle、确定性导出与 byte-drift

本小节只拥有 bundle 的包装、portable projection、覆盖 annotation、导出 bytes 与比较协议。输入是由设计
显式登记的 immutable descriptor snapshot 及其 portable schema tree；不是把任意语言模型的自动 exporter 输出
直接定为规范。root、typed shape、binder 与 canonical set 的语义仍分别由 §17.1、§17.3–§17.5 和所属业务
设计拥有。本小节不登记完整 D0.1 业务 root 集合，也不创建 schema、exporter 或 oracle 文件。

#### Bundle identity、引用闭合与覆盖 metadata

bundle 是一份 JSON Schema document，顶层**恰有七个 required member**：

| member | v1 的精确值或 shape |
|---|---|
| `$schema` | `https://json-schema.org/draft/2020-12/schema`，不得缺省或换成其他 dialect |
| `$id` | `urn:docrestore:managed-local-llm:schema-bundle:1`；是不可解引用的包身份，不是下载地址 |
| `schema_bundle_version` | strict integer `1`；先由 `schema-bundle-dispatch` 派发，不能从 `$id` 反推 |
| `canonical_algorithm` | `docrestore-canonical-json-v1`；独立走 `canonical-dispatch` |
| `$defs` | `draft_root_key` 或显式登记的共享 `registry-key` 到 portable schema object 的 map |
| `roots` | root entry array；每项恰含 `root_name`、`schema_version`、`$ref`，无 optional/unknown member |
| `not` | 精确 `{}`；直接把整个 bundle 当作 instance schema 必须拒绝，consumer 必须先选 root |

root entry 的 identity 是精确 `(root_name,schema_version)`，每个已登记 descriptor 恰出现一次，包括没有
public `complete` capability 的 context root。其 `$ref` 精确为 `#/$defs/` 加 descriptor 的
`draft_root_key`；该 key 是 §17.4 的 ASCII registry-key，不含需转义的 slash/tilde。不同 root descriptor 不得
共用同一 root definition，即使 portable shape 相同也各自保留 root identity 与 annotation。共享子定义可以被
多处引用，但 key 必须由 snapshot 显式给定，不能由类名、import 顺序、路径或 hash 临时生成。

所有 `$ref` 都只允许上述指向本包 `$defs` 直接 member 的形式，并且 target 必须是 schema object；禁止外部
URI、相对文件、anchor、`$dynamicRef`、嵌套 `$id/$schema/$defs`、悬空引用以及引用 metadata/普通 JSON
value。reference graph 必须无环，所有共享 definition 均从至少一个 root 可达；不允许不同 validator 自行联网
补引用或回退 dialect。标准 validator 使用内存中的完整 bundle resource 解析 root `$ref`，不能取出裸子树后
丢掉其 `$defs` 解析上下文。空 root snapshot 的 `$defs` 必须同时为空；它只能检验包装，不构成业务覆盖。

每个 root definition 恰带一个必填 annotation `x-docrestore-validation`，其 value 是下列 closed record；
共享子定义禁止携带该 root annotation：

| member | 必填内容与 owner |
|---|---|
| `descriptor` | §17.5 八字段 validation projection 的完整值；与根 registry 同源投影，不能另维护一份表 |
| `typed_only` | 按该 typed shape 的**声明顺序**排列的 assertion record array；每项恰含 `predicate_key`（registry-key）与 `reason_code`（§17.4 登记的 typed reason），key 唯一；没有附加 typed predicate 时必须显式 `[]` |
| `semantic_required` | strict boolean literal `true`；standalone 的显式 accept binder 也不能标为 false |
| `canonical_set_keys` | 当前 root 拥有的完整 §17.3 set declaration 的 registry-key 集合，未声明 set 时显式 `[]` |

`typed_only` 每个 key 必须在同一 snapshot 解析到所属 typed shape 中一个已由设计冻结、包含作用 slot、执行
顺序和首次 reason 的谓词；不能登记自由文本、不明 callable 或“剩余检查”。它列出 portable projection 没有
表达的**全部** typed assertions，不把 Draft 已拥有的 structural guard 再列成第二个首拒 owner。
`canonical_set_keys` 必须精确覆盖该 root 的 set declarations；每个 key 的 slot、item shape、composite
components/comparator/方向、missing owner、equal-key 与 nested-array 语义都必须满足 §17.3 的闭合条件。
annotation 只引用这些 owner，不另造一种 set 比较器；没有声明的 array 继续是 sequence。

bundle loader 在任何 instance validation 前检查顶层 exact shape、dialect/id、ref graph、root inventory、
annotation exact shape 与全部 descriptor 引用闭合，并对照同一 snapshot 验证每项值及声明顺序。metadata 只能
随源码/release 的受信 snapshot 供应，公开 CLI 不接受调用方提供 bundle 来修改规则。缺 annotation、删掉某个
typed assertion、把 `semantic_required` 改成 false 或留下无法解析的 set key，均使整个 bundle 无效；标准
validator 忽略 annotation 并返回 structural PASS 不能绕过 loader。

bundle 的 source role 静态固定为 `runtime-owned`。读取 bytes 先执行 §17.2；随后按 bundle version、canonical
algorithm、上述 bundle closure 的顺序检查。version/algorithm 失败使用 §17.1 对应 dispatcher 与
`P(runtime-owned)`；其他 bundle closure/metadata/标准 metaschema 不合法统一为
`internal-failure / root-dispatch / protocol-root-registry-invalid / false / repair / {}`。不能归为用户 document
的 `protocol-structural-invalid`，也不能利用标准 validator 的 error text 生成新 reason。

#### Portable、typed 与 semantic 的分层职责

portable tree 只编码已冻结的 JSON data-model assertions：object/container 类型、required/closed members、
literal root `schema_version`、scalar 类型、显式范围/长度、有限 enum 与明确的结构 union。每个业务 object
branch 必须在自身 `properties` 列完字段、带 `required` 和 `additionalProperties:false`；不能在封闭 branch
之外通过 `allOf` 偷加字段。root 的 `schema_version` 必须是必填的 `{"type":"integer","const":V}`，V 精确
等于 descriptor version。union 的每个 branch 同样封闭，不生成靠 optional/default 猜 kind 的自由字典。
envelope 的 embedded document 保留 §17.5 明确允许的 object hole；wrapper schema 不收紧其业务字段或
context inventory。这是专门的编排边界，不是允许业务 root open-object 的例外模板。

raw integer token、duplicate member、Unicode 17.0.0 NFC、资源预算由 §17.2 执行，不能声称 Draft 的
`integer` 可以拒绝 raw `1.0/1e0`。nominal membership、跨 namespace/provenance、schema 没有表达的安全
grammar 与 immutable typed value 由明确的 typed predicate 执行；set 顺序与 digest 继续走 §17.3。authority
存在性、context identity 与 cross-document 等式由 §17.5 inventory/binder 执行。`format` 不作为 assertion，
不启用 coercion、default insertion、unknown member removal 或 vendor extension 来模拟这些检查。

[Draft 2020-12 Core](https://json-schema.org/draft/2020-12/json-schema-core)规定未知 keyword 按 annotation
处理；[Validation](https://json-schema.org/draft/2020-12/json-schema-validation)中的 `integer` 是数学整数，
默认 format annotation 也不是应用语义验证。因此本包的 annotation 是 DocRestore loader 的强制契约，标准
validator 只对 portable tree 给出布尔 structural 结果；三者不能相互冒充。

对一个通过 raw/dispatch 的输入，允许的观测关系是：

| 标准 Draft | strict typed | binder | complete 的结果 |
|---|---|---|---|
| reject | 未运行 | 未运行 | 原输入所属 role 的 `draft-validation / protocol-structural-invalid` |
| accept | reject，且命中声明的 typed-only predicate | 未运行 | 原输入所属 role 的登记 typed reason |
| accept | accept | 正常 reject | 按 §17.5 inventory/document role 得到 `semantic-binding / protocol-binding-invalid` |
| accept | accept | accept，inventory 也精确 | `final-valid` |

分层结果不同本身不等于实现分歧；例如 B1 authority 不存在本来就应结构/typed PASS、binder FAIL。conformance
gate 必须分别与人工审定的该层 expected 比较。Draft 错拒一个 portable 正例、typed 接受一个已声明的
typed-only 反例、binder 错接受 authority 反例，或 exporter 漏掉 structural guard，均为 gate FAIL。
生产路径遇到已知的 snapshot/portable projection 不一致按 root-registry-invalid 拒绝；validator/binder
异常、不可识别返回或其他无法归类的执行故障使用
`internal-failure / internal-boundary / protocol-internal-failure`。不为了“让三层相同”而执行被前层阻断的
binder，也不按多数票、较新文件或 candidate 自报 PASS 放行。

#### 唯一导出算法与只读 check

export 的输入必须是已通过上述 closure 的 snapshot。先按下面规则建立独立输出 tree，再使用 §17.3
canonical v1 编码，最后**恰附加一个 byte `0A`**。UTF-8、key comparator、escape、无 BOM/缩进/空白都沿用
canonical v1；这里的末尾 LF 属 bundle framing，不改变 canonical algorithm，也不进入任一 composite
digest payload。exact-bytes digest 若用于 bundle 文件，则覆盖包括 LF 的完整文件。

| 导出位置 | 唯一排序/保序规则 |
|---|---|
| 所有 object，包括 `$defs`、`properties` 与 metadata | 递归使用 §17.3 Unicode scalar key order |
| `roots` | 按 `(root_name 的 scalar order, schema_version 的整数数值)` 严格递增；重复 identity 拒绝 |
| `required`、`dependentRequired` 的各个 string array、`type` 的 string array、`canonical_set_keys` | 按 scalar order 严格递增；重复拒绝 |
| `enum` | 对每个合法 canonical value 取 canonical bytes，按 unsigned byte lexicographic order 排序；canonical bytes 相等即重复并拒绝，不按宿主 boolean/integer 相等性去重 |
| `required_contexts`、`typed_only`、set composite components | 保留 owner 声明顺序；尤其 B2 的 `policy,authority` 不能被排序为 `authority,policy` |
| 其他 array，包括 `oneOf/anyOf/allOf/prefixItems`、嵌入 const value 和业务 sequence | 保留已冻结 tree 的原 index，不因看似集合而排序 |

这里排序的都是 exporter 拥有的 schema/metadata 集合；绝不修改待验证 document 的 set array。业务 set 输入
必须预排序，反序仍按 §17.3 拒绝。exporter 不根据 `$ref` 访问先后命名或重排 definitions，不展开/合并 branch
来换一种“语义等价”表示；语言生成的 `title/description/default/examples/$comment`、时间戳、平台/工具
版本和 source path 不进入投影。portable schema tree 的结构本身由 descriptor owner 冻结，只有上表明示的
集合位置允许排序；并非任意等价 schema 都能导出同一个 v1 bundle。

完整导出文件（包括 LF）仍不得超过 §17.2 的 `67,108,864` raw-byte cap；实现发布前使用有界 sink 对整份文件
计数，超限固定为 `internal-failure / raw-byte-gate / protocol-json-raw-bytes-exceeded`，无 partial artifact。
canonical tree 自身的 depth/node/member/string/output budget 仍先按 §17.3 执行，不能用末尾 LF 规则扩大额度。
给定同一 snapshot，反转 map 插入顺序、重启进程或改变 cwd/locale/timezone 后连续导出两次都必须逐字节相同。

`check(snapshot, checked_in_bytes)` 的抽象操作顺序固定为：

1. 只读取得 checked-in artifact；输入文件不存在/不可读是 `internal-boundary / protocol-internal-failure`，
   不自动创建。读到 raw cap 加一立即按上方 runtime-owned raw-byte reason 终止；
2. 由 candidate exporter 在内存或独立临时位置重新导出 snapshot；重复导出一次自检确定性，二者不等即
   `internal-failure / schema-byte-check / protocol-schema-byte-drift`；
3. 将 candidate bytes 与**未经 parse、重排或换行修复**的 checked-in bytes 做完整 byte equality 比较；任一
   byte/长度不同仍为同一个 schema-byte-drift record，check 返回非零；完全相等才 check PASS/返回 `0`。

本节固定 check 的成功为 `0`、任何失败为 `1`；它是 artifact 比较任务的状态，不是 §17.7 validation CLI 的
退出码。check 不调用业务 binder、不重写 checked-in 文件，也不 update golden/policy/expected；读入的乱码、
空文件、BOM 或无末尾 LF 只作为比较对象产生 drift，不进入 document parser 误改首拒。受信 bundle loader
单独读取同一文件时仍执行上方 raw/version/closure 顺序，两种入口职责不同。失败不得输出内容 diff、路径、
原始 bytes、exception 或 hash 形式的输入指纹，只输出对应 §17.4 固定错误。

candidate schema 与 checked-in candidate golden 即使 byte-identical 也仅证明二者一致，不能证明 portable
projection 或 binding 正确；独立 oracle 的人工 expected 必须另行验证三层与 export/check 行为。

#### 可独立物化的正例与单轴反例

空 snapshot 的包装 vector B0 精确输出下面一行 UTF-8 **再加一个 LF**，不是生产业务 bundle 的完成声明：

```json
{"$defs":{},"$id":"urn:docrestore:managed-local-llm:schema-bundle:1","$schema":"https://json-schema.org/draft/2020-12/schema","canonical_algorithm":"docrestore-canonical-json-v1","not":{},"roots":[],"schema_bundle_version":1}
```

非空 positive twin B-H 在 harness 内从 §17.5 H 的八个 descriptor 构造，不能把 H 登记进 production bundle
或公开 selector。每个 root definition 固定为 `type:"object"`、`additionalProperties:false`，properties 只含
H 表中两个字段，`schema_version` 用 integer/const，`subject_id/authority_id` 用 `type:"string"`，`allow` 用
`type:"boolean"`；两个字段都 required。annotation 的 descriptor 精确抄自 H，`semantic_required:true`、
`canonical_set_keys:[]`；P 的 `typed_only:[]`，其余按 id 字段分别使用唯一 assertion
`conformance-subject-id-opaque-v1` 或 `conformance-authority-id-opaque-v1`，reason 为
`protocol-scalar-invalid`，谓词只检查该字段的 §17.4 opaque-id grammar。没有其他 definition/keyword/member。
这样只依据文字即可写出全 B-H tree；标准 validator 的 portable 正例用 H 的 S/AP/B1/B2 文档，complete 正例
继续使用 H 的四份完整 envelope。B-H 必须绑定 `validation-h-public-authority-v1`，AP annotation 的 capability
为 `["complete"]`，A1/A2/AX/P 仍为 `[]`；不得混用旧七项 H 的 export expected。B-H 仅是注入 seam 的虚构
export 试件，不是 checked-in production schema。

| 从 B0/B-H 或 H 正例出发的单轴变化 | 唯一预期，未列字段均来自 §17.4 静态 spec |
|---|---|
| 正向：B-H 导出两次；只反转输入 map 插入顺序或调换 `roots` 源集合枚举顺序 | bytes 完全相同，annotation 全保留；不能改变 required declaration order |
| loader：只把 `$schema` 改成 Draft 7；或只把 `$id` 尾部改成 `2`，version 仍为 `1` | `internal-failure / root-dispatch / protocol-root-registry-invalid` |
| loader：只把 `schema_bundle_version` 改成 integer `2` | `internal-failure / schema-bundle-dispatch / protocol-version-unsupported`，不进入 closure |
| loader：只把 root `$ref` 改成不存在的 definition、外部 URI 或 metadata pointer | `internal-failure / root-dispatch / protocol-root-registry-invalid`，网络调用数为零 |
| loader：只把 S definition 的 version const 从 `1` 改成 `2` | 同上；root entry/descriptor/version literal 必须一致 |
| instance：只给 H 的 S document 增加 unknown member | `contract-invalid / draft-validation / protocol-structural-invalid`，typed/binder 未运行 |
| instance：只把 S 的 `subject_id` 改成 grammar-invalid string `bad/id` | Draft PASS；`contract-invalid / typed-validation / protocol-scalar-invalid`，binder 未运行 |
| loader：只删除 annotation、其中一个 required member/typed assertion，或只把 semantic flag 改成 false | `internal-failure / root-dispatch / protocol-root-registry-invalid`；标准 validator 忽略 metadata 不构成 PASS |
| artifact：只交换两个 `$defs` member 或两个 roots entry 的**输出 bytes**顺序 | loader 可结构通过；check 必须 `schema-byte-check / protocol-schema-byte-drift`、exit `1`，不回写 |
| artifact：B0 只把结尾 `0A` 换成 `20`（单 byte），或只删掉 LF | 同上；“解析值相等”不构成 bytes 相等 |
| instance：B1 只把 `subject_id` 改为合法的 `missing-01`，authority 不变 | Draft/typed PASS；`contract-invalid / semantic-binding / protocol-binding-invalid`，不能宣布 final-valid |
| gate：从某个已审定正/反例只改变一个 validator/binder/exporter 的观测结果 | 与该层 expected 不等即 FAIL；不重生成 expected 或选择较新的 candidate golden |

B-H 的 H 名字只在 conformance seam 受信注入；生产入口遇到它们仍按 §17.5 未登记 root 拒绝。上述 ref、
annotation、order 与层间分歧 vectors 均需要 positive twin 和可观察的目标 guard；有其他 closure 失败挡住的
mutation 不能冒充单轴覆盖。历史同源 exporter/golden 只说明为什么需要独立审定，不提供本节 `$id`、布局或
bytes 的默认值。单一 bundle wrapper、显式覆盖 annotation 与纯比较 check 足以界定本任务；不在这个设计包
引入另一套业务 schema 或自建 JSON Schema validator。

### 17.7 机器验证 CLI

本小节冻结 validation CLI protocol v1，不选择 binary/package entry point。下文 `VALIDATOR` 仅表示将来
承载该协议的程序；它唯一执行 §17.5 的 public `complete`，不运行 HTTP/SQLite、读取真实 registry 或提供
schema 导出、canonical-only、typed-only、binding bypass 等第二种验证模式。CLI wrapper 与 machine result
均由 `cli_protocol_version` 定版，不能借 package version 或 nested validation version 隐式升级。

#### 调用形态与输入 authority

去掉 executable 后，argv 的完整 allowlist 只有 `['--stdin']` 和 `['--file', PATH]`，顺序与 arity 精确。
PATH 是一个非空 OS 路径参数，仅用于打开输入文件；没有无参数默认、位置参数、inline JSON、`--json`、
`--root`、`--context`、`--version`、`--help`、环境参数或选项缩写/别名。其他形态全部在读取首 byte 前得到
`invocation-invalid / invocation-dispatch / protocol-invocation-invalid`；尤其多个 source、重复 flag、缺
PATH、额外 argument 和降级 flag 不采用“最后一个胜出”或 stdin/file 优先级。

`--stdin` 只读 stdin，直到 EOF 或预算加一；`--file` 只打开 PATH 指向的一个普通可读文件，不探测 stdin。
相对路径按 OS cwd 寻址，symlink 可指向该普通文件，但打开后必须按同一个 handle 读取，不按名字二次打开。
缺文件、无权限、不是普通文件、无法将 PATH 表示为 OS 路径等**已识别的渠道准入失败**同样归
invocation-dispatch/invocation-invalid；不得输出 PATH、basename、cwd、errno 或异常。成功打开后发生读取
I/O 故障、或未识别的宿主故障，固定为 `internal-failure / internal-boundary / protocol-internal-failure`。
不把半份 stream 当成 EOF 交给 JSON parser，也不失败后改读其他 source。正常 EOF 的空文件/空 stdin 才是
§17.2 的 JSON syntax-invalid。

inline payload 不进入 argv；除系统进程启动本身无法由程序控制的 OS 参数编码外，所有 **document bytes**
都来自上述 binary stream，在任何 UTF-8 decode 前执行同一个 `67,108,864` raw-byte cap。不得先以 text mode
读取、自动去 BOM、转 CRLF、trim 或把文件大小 stat 当作实际读取预算。source 只决定 bytes 从何而来，不能
提供 root、version、context、snapshot 或 error authority。相同 bytes 与同一受信 descriptor snapshot，在
stdin/file、不同文件位置、cwd、locale/timezone 下必须有相同输出；文件内容若不同，不以路径相同宣称输入相同。

#### CLI invocation v1 与唯一编排

所选 stream 恰有一个完整 raw JSON invocation，顶层是只有两个 required member 的 closed object：

```json
{
  "cli_protocol_version": 1,
  "validation_envelope": {
    "validation_envelope_version": 1,
    "root_name": "managed-local-llm/validation-standalone",
    "document": {"schema_version": 1, "subject_id": "subject-01"},
    "contexts": []
  }
}
```

这份正例仅在 §17.5 H 的 harness snapshot 下 valid；生产路径不会因为文档出现了 H 名字就注册它。嵌套
`validation_envelope` 是 §17.5 四字段原样结构，必须显式给出 target/document/contexts；wrapper 不另复制
root/context/version，也不把裸 document 或裸 validation envelope 自动包成 CLI invocation。

CLI invocation 的 raw source role 在读首 byte 前固定为 `invocation`，嵌入 target/context 解包后固定为
`external-document`；candidate machine result 的 consumer 则固定为 `runtime-owned`。没有 flag、路径或
field 可以切换 role，也没有 runtime-owned validation-envelope 重读入口。

执行顺序精确为：

1. 校验上述 argv/source 准入；失败时不读取 document、不加载目标 descriptor；
2. 对**完整 CLI invocation**执行一次 §17.2 raw-byte/encoding/bounded scan。外层两个 member、version value
   与 embedded envelope 的全部 nodes、members、strings、depth 同计预算；JSON root depth 为 `0`，嵌套
   validation envelope depth 为 `1`，不为内层重置额度；
3. `cli-protocol-dispatch` 按 §17.1 派发 `cli_protocol_version`。root value 不是 object 时视为该 member
   缺失；只携带其他版本轴时仍走 axis-mismatch。禁止查看 nested envelope 来补 CLI version；
4. CLI wrapper Draft 校验 exact 两字段，version 为 integer literal `1`，`validation_envelope` 只要求
   object；随后执行无 coercion/default 的 wrapper typed shape。这里没有额外 typed-only predicate，不在
   outer wrapper 展开 target/context schema；
5. 把步骤 2 得到、已携带整份 scan 成功证据的不可变 envelope subtree 送入 §17.5 **步骤 3–8**，依次完成
   validation-envelope-dispatch、envelope Draft/typed、root dispatch、全 document Draft barrier、全 typed
   barrier、inventory、context binders 与 target binder；不重新 stringify/scan 或取得第二份 64 MiB 额度；
6. 唯一 final-valid 或首个稳定失败经下方关闭结果投影，先完整构造有界 bytes，再输出一次并退出。

相对于直接 public complete 的裸 envelope，CLI 外层自身确实消耗预算；harness 必须以实际 raw invocation
计算 at/plus-one，不能给一个恰占完裸 envelope 额度的输入再无预算包装。raw CLI 中任意位置的 float、坏
UTF-8、重复 key 或 oversize 均先成为 `invocation` role 的 §17.2 错误；只有 scan 与 wrapper 成功后，嵌入
document 的版本/shape/binding 错误才归 `external-document`。raw 先于 CLI version；CLI version 先于 wrapper
shape；其余首次顺序完全沿用 §17.5，不因 file/stdin 或错误发生在某个 context 而改变。

#### Machine JSON、stderr 与退出码

stdout 正常终止时恰是一份 machine result 的 §17.3 canonical UTF-8 bytes，**再附加唯一 LF `0A`**，没有
BOM、空格、缩进、ANSI、banner、usage、进度、第二条 JSON 或额外空行。顶层 exact 三字段：

| 字段 | 精确值/约束 |
|---|---|
| `cli_protocol_version` | integer literal `1`，是 producer 支持的结果协议；拒绝请求 version `2` 时也不回显 `2` |
| `error` | 成功时为 JSON null；失败时为 §17.4 的完整六字段 stable record，所有当前 specs 的 params 都是 `{}` |
| `valid` | strict boolean；当且仅当 §17.5 产生 final-valid 才为 `true`，且与 `error == null` 等价 |

顶层 key 顺序精确为 `cli_protocol_version,error,valid`；error 内顺序精确为
`action,category,params,reason_code,retryable,stage`。root/context 名、payload、path、exception、输入摘要、
动态计数、时钟、backend/library 名称以及未知输入的原文/截断/编码变体均无输出 slot。一个合法 final-valid
调用的全部 stdout bytes 为下一行再加 LF：

```json
{"cli_protocol_version":1,"error":null,"valid":true}
```

所有失败 stdout 唯一由公式 `C({cli_protocol_version:1,error:E,valid:false}) + 0A` 产生，其中 C 是 canonical
v1、E 是首个错误的 immutable registry record；不能重新按字符串/category 猜 reason。数字退出码只由结果
决定，没有可配置映射：

| 完整结果 | exit code | 包含的情况 |
|---|---:|---|
| `valid:true,error:null` | `0` | standalone 或完整 bound validation 的 final-valid |
| `valid:false`，E.category=`contract-invalid` | `1` | 已解包 target/context 的 root version、Draft、typed、document binder 拒绝 |
| `valid:false`，E.category=`invocation-invalid` | `2` | argv/source、全部 raw CLI、两层 wrapper、未知 root selector、缺/错/多 context inventory、无公开 capability |
| `valid:false`，E.category=`internal-failure` | `3` | snapshot/binder 缺失、validator/binder 异常、读流故障、结果构造失败 |

例如缺 context inventory 的全部 stdout 为下一行再加 LF，exit 精确为 `2`：

```json
{"cli_protocol_version":1,"error":{"action":"none","category":"invocation-invalid","params":{},"reason_code":"protocol-binding-invalid","retryable":false,"stage":"semantic-binding"},"valid":false}
```

同一 B1 的 `subject_id` 不存在于合法 authority 时，E.category 换成 `contract-invalid`，其余 E 字段相同，
exit 为 `1`；缺少注册 binder 时则使用 §17.5 的 root-registry-invalid E，exit 为 `3`。三者不可合并成一个
“validation failed”默认退出码。

正常 success、invocation/contract invalid 以及可正常输出 record 的 internal failure，stderr 均为**零 bytes**。
预构造输出有界：§17.4 的最大 error record 是 `327` bytes，完整失败 result（包括 LF）最多 `377` bytes；
先验证 valid/error/exit 的关系并完成 serialization，再触碰 stdout。结果构造/冻结/序列化失败时只使用
§17.4 预验证 `protocol-error-construction-failed` record 对应的预生成 result，exit `3`，不递归调用失败
builder。未知普通内部异常则使用 `protocol-internal-failure` 的预生成 result，不能透传异常文本。

若 stdout 自身不可写或在写/flush 中失败，不能承诺已交付完整 JSON：停止输出、exit `3`，不得再拼接一条
fallback JSON；stderr 此时唯一允许尝试写固定 ASCII `docrestore-validation-output-unavailable` 加一个 LF，
stderr 也失败则停止，不输出 exception。进程被 OS 强制终止或宿主崩溃没有完整 machine result，是消费方的
harness/transport failure，绝不是 contract reject 或 PASS。consumer 必须同时确认一条完整 JSON、精确结果
version/shape/error registry、canonical 加 LF 的 bytes、valid/error 关系及 exit 映射；只看 exit `0`、只看
`valid:true`、忽略多行/截断/异常 stderr 均不得放行。消费 candidate result 时 role 是 runtime-owned，未知
result version 使用 §17.4 的 CLI version dispatch 内部失败投影，不归罪于测试输入。

#### 正例、边界与单轴反例

H 的 S、AP、B1、B2 完整 envelope 分别包入上述两字段 invocation，在 harness 注入同一个 H snapshot 后，各自
使用 `--stdin` 和 `--file` 执行：四种正例、两种渠道共八次都必须得到同一个 success stdout 与 exit `0`、
空 stderr。重复运行、改变 JSON member/合法 context wire 顺序、或把相同 bytes 放入另一个虚构输入文件，
结果仍 byte-identical；snapshot injection 只在 harness seam，不增加 production CLI flag。

raw-byte 边界以紧凑 S invocation 的实际 UTF-8 长度 N 为基线：前置 `sp(67,108,864-N)` 恰在 cap，必须
final-valid；只再加一个 space 为 raw-byte plus-one。其他 raw 预算可以直接使用 §17.2 的生成式作用于完整
invocation root；若 at-limit 只证明 scan PASS 而后续 wrapper 拒绝，必须分别记录 scan 的 accept 与最终
invocation reject，不能把低层 accept 写成 CLI valid。

| 相对合法调用的单轴变化 | 唯一 E.category / stage / reason_code | exit |
|---|---|---:|
| 两个 source flag、重复 flag、缺 PATH、inline payload、额外/降级 flag | `invocation-invalid / invocation-dispatch / protocol-invocation-invalid`，读输入次数为零 | `2` |
| 唯一 `--file` 的目标不存在/无权限/非普通文件 | 同上，stdin 不被读取 | `2` |
| raw S invocation 超 cap 一个 space | `invocation-invalid / raw-byte-gate / protocol-json-raw-bytes-exceeded`，decode 次数为零 | `2` |
| raw invocation 前加 BOM、嵌入坏 UTF-8、截断 JSON、重复 member、float | `invocation-invalid` 与 §17.2 各自唯一 stage/reason；不得先派发任何 version | `2` |
| 只删除 CLI version、换类型或改成 integer `2` | `invocation-invalid / cli-protocol-dispatch /` §17.1 对应 version reason | `2` |
| 只给 CLI wrapper 加 unknown member，或把 envelope 改成非 object | `invocation-invalid / draft-validation / protocol-structural-invalid` | `2` |
| 只把 nested validation version 改成 integer `2` | `invocation-invalid / validation-envelope-dispatch / protocol-version-unsupported` | `2` |
| 只把 target root 改成未登记的 `managed-local-llm/validation-unknown` | `invocation-invalid / root-dispatch / protocol-root-unknown` | `2` |
| AP 正例只把 nested envelope 的 target root 改为 A1；相同 H、document、contexts 与输入渠道不变 | `invocation-invalid / invocation-dispatch / protocol-invocation-invalid`；target Draft/typed/binder 均零调用，guard-lift 后同 §17.5 到达 final-valid | `2` |
| 只把 S document 的 `schema_version` 改成 integer `3` | `contract-invalid / root-dispatch / protocol-version-unsupported` | `1` |
| 只给 S document 加 unknown member；只把 id 改成 `bad/id` | 前者 `contract-invalid / draft-validation / protocol-structural-invalid`；后者 Draft PASS 后 `contract-invalid / typed-validation / protocol-scalar-invalid` | `1` |
| B1 只删除 authority、复制 wrapper、改 role、换成 AX 或 A2 | `invocation-invalid / semantic-binding / protocol-binding-invalid`，精确沿用 H 的可达 inventory vectors | `2` |
| B1 只把 subject 改成合法的 `missing-01` | `contract-invalid / semantic-binding / protocol-binding-invalid` | `1` |
| B2 只把 P.allow 改成 false | 同上，context binder trace 只含 P reject；A1/target binder 未运行 | `1` |
| 只从 H snapshot 删除 B1 binder 注册 | `internal-failure / root-dispatch / protocol-root-registry-invalid` | `3` |
| 只让已解析 binder 抛出带虚构敏感文本的异常或返回非法结果 | `internal-failure / internal-boundary / protocol-internal-failure`，文本不进入 stdout/stderr | `3` |
| 只让 result builder 失败 | `internal-failure / error-construction / protocol-error-construction-failed`，使用预生成 result | `3` |
| 只让 stdout sink 拒绝写入 | 无完整 machine JSON；stderr 仅固定 output-unavailable token，消费方记 harness failure | `3` |

表中每个 E 的 action/retryable/params 继续由 §17.4 唯一投影；没有未定义的 CLI error field 或自由参数。
H 的空 capability 与多层 barrier/order witnesses 还必须经 CLI 同一入口重放，结果/trace 不因包装改变。
该两字段 invocation 与三字段 result 足以隔离调用、契约与内部故障；不引入输入渠道优先级、另一份 registry
或同义验证入口。历史 CLI 的 typed-valid 跨文档旁路是拒绝降级模式的依据，不能恢复成 v1 compatibility。

### 17.8 独立 oracle 与证据变更协议

本小节是 #116 的输入契约，只冻结 oracle 所有权、policy/case manifest、计数、材料边界和变更顺序；不物化
fixture、runner、candidate 或 #108–#113 业务矩阵。§17.1–§17.7 是语义 owner，本节不能补改它们的预算、
grammar、版本、首拒、bytes 或退出码。oracle 自检通过与 candidate conformance 通过是两种独立结论，不能
因前者 PASS 就把尚不存在的实现计为 executed。

#### 所有权、允许来源与可离线自检

oracle 的唯一语义来源是已冻结的设计 snapshot 和据此**人工审定**的 vector。每个 expected 必须能从设计
谓词、显式构造步骤、手算 bytes/计数或公开标准中的适用规则重建；公开标准只能支持设计采用的 primitive，
不能覆盖 DocRestore 的更严格语义。候选 package/module、adapter、exporter、checked-in candidate
schema/golden、候选运行结果及其异常/日志都是被测对象或故障证据，禁止直接或间接生成 expected。

这一隔离也覆盖“先生成再人工点击接受”、复制 candidate 常量、从 export tree 反推 schema expected、从
测试快照更新命令重写输出，以及用同一 production helper 同时算 actual/expected。候选的稳定错误 enum 或
root registry 也不能被 oracle import 以避免手写；oracle 必须从设计的 normative snapshot 独立抄录并审定。
§17.4 允许 candidate 生成自身的 membership M，不允许 expected 再调用同一个 M。

允许使用标准 UTF-8/整数运算、独立 SHA-256 实现和标准 Draft 2020-12 validator 核对已手工规定的输入；
使用工具必须保留推导与审定证据，工具输出本身不成为语义来源。大向量可由独立的 repeat/concatenate/
integer-key/包装构造步骤生成，但必须先自证实际 raw bytes、depth、node/member 与 string 两种长度；不能
从 candidate budget 常量读取上限，不能只保存压缩表示后把未展开样本计为执行。host graph/cycle 与 direct
typed 输入使用审定的构造材料，不偷偷通过 JSON stringify 改变类型或 graph shape。

每份 oracle 材料有一个逻辑 `review_id`，指向私仓的人工审定记录及其精确设计/材料 commits；manifest 不含
个人姓名、账户或本机路径。审定记录确认语义来源与推导，不能只写“看起来合理”或附一个 candidate PASS。
未审定的生成草稿可用于开发，但不能进入 required corpus 或得到 oracle-selfcheck PASS。历史 `169d2bc` 与
WIT 只作缺口索引，不能恢复为当前 approved fixture、expected 或覆盖计数。

#116 的 selfcheck 必须在 production managed-contract package 不存在、不可 import，且没有 candidate
exporter/golden 的隔离环境中通过；oracle 材料和对公开标准的离线依赖必须足够。candidate conformance 则
通过独立 adapter 调用被测入口，adapter 只把输出转为下面的关闭 observation，不能参与 expected 构造。
两条路径禁止共享 production 的 parser/canonical/error/registry helper；复用标准库并不免除上述来源审计。

#### Policy、case manifest 与资产身份

以下是 oracle 内部审计材料的精确逻辑 shape，不是新增 public contract root 或第六个 wire version 轴。
`policy_id` 是 registry-key grammar 的不可变材料身份，首份为
`managed-local-llm-public-oracle-v1`；同一 id 对应的 bytes 不得原地变更。后续设计/材料变化建立新的 policy
id 并保留旧快照，不能据 id 的数字后缀推断 CLI、bundle 或 root version。

policy 是恰有下列 required member 的 closed object；没有外部环境默认：

| member | 精确内容 |
|---|---|
| `policy_id` | 上述不可变 registry-key |
| `design_commit` | 被审定设计 snapshot 的完整 lowercase Git SHA-1，精确 `40` hex；不能是 branch、短 SHA 或 `HEAD` |
| `review_id` | 审定记录的逻辑 registry-key；必须能解析到针对本 policy/manifest/assets 的完整审定，不是 user token |
| `predicates` | 非空 predicate record array，按 `predicate_id` scalar order 严格递增 |
| `required_case_ids` | 非空、唯一、按 scalar order 严格递增的 case-id array，精确列出本门全部必需 case |
| `assets` | 按 `asset_id` scalar order 严格递增的 asset record array，每项恰有 `asset_id`、`byte_length`、`content_digest` |

`predicate` record 恰含 `predicate_id`、`design_section`、`required_case_ids`；前者为 registry-key，section
精确为 `17.1` 至 `17.7` 之一，case-id list 非空且严格递增。谓词粒度由设计中的独立 guard 决定，不能把整节
起一个名字后用一个 happy path 冒充全覆盖。下方最低矩阵中的每个量化位置必须展开并关联到明确的 predicate。
所有 predicate 的 case-id 并集必须精确等于 policy.required_case_ids；一个 case 只归一个 primary predicate，
交叉复用只能作为导航，不能重复增加 required/coverage 计数。

所有 case/asset/snapshot/predicate 逻辑 id 使用 §17.4 registry-key grammar；operation 使用下表的固定 enum
literal。asset 的
`byte_length` 使用 nonnegative-i63，`content_digest` 是完整 lowercase exact-bytes SHA-256；其内容只能是
已审定的虚构输入、构造步骤、手工输出 bytes 或静态 trace。id 由离线资产索引解析，不能是路径/URL、glob、
可执行表达式或“读取当前文件”的命令。存储目录由 #116 的实现安排，不改变这些逻辑身份，且解析器不得借
asset id 越过该只读材料包。policy/manifest/report 本身不列入 assets，避免自摘要循环。hash 只证明材料未漂移，
不证明其语义正确或来源独立。

case manifest 是按 case_id scalar order 严格递增、identity 唯一的 array，每项恰有：

| member | 精确内容 |
|---|---|
| `case_id` | 不可变 case identity，属于 policy.required_case_ids |
| `predicate_id` | 精确命中 policy 的唯一 primary predicate |
| `case_kind` | `positive`、`negative` 或 `ordering`，三个登记 literal |
| `operation` | `raw_scan`、`version_dispatch`、`nominal_membership`、`canonical`、`digest`、`error_record`、`complete`、`bundle_load`、`schema_export`、`schema_check` 或 `cli` |
| `source_role` | `external-document`、`invocation` 或 `runtime-owned`；必须等于所测入口静态 descriptor 的 role，不能让 case 给 production 入口改 role |
| `snapshot_id` | 有限已审定的 injection snapshot id，或在操作无需 descriptor 时显式 null；不能从 candidate 自动发现 |
| `input_asset_id` | 必须解析到 policy.assets 的一个输入/构造材料 |
| `mutation_axis` | positive 为 null；negative 为该 guard 唯一变化轴的 registry-key；ordering 固定为 `encounter-order` |
| `positive_twin_id` | positive 为 null；negative/ordering 必须指向同一 policy 中实际存在的 positive case |
| `target_layer` | 当前操作中被观测的唯一层 identity；使用 §17.1–§17.7 已命名的 dispatcher/stage、`final-valid`，或下文的两个 isolated seam identity |
| `expected` | 下述完整 closed observation，禁止从实际结果填空 |
| `guard_witness_asset_id` | negative 必须指向审定的 guard-lift 构造与预期；positive/ordering 显式 null |

`expected` 恰有六个 required member：`outcome`、`error`、`exit_code`、`output_asset_id`、
`stderr_asset_id`、`trace_asset_id`。`outcome` 只能 `accept|reject`；accept 时 error 为 null，reject 时为
§17.4 的完整静态 error record。只有 §17.4 的 isolated `nominal-membership` seam 允许 reject/error-null，
因为该 seam 只返回 membership 布尔值、不构造协议错误。另一个 isolated identity `schema-export` 只验证
§17.6 exporter 的返回 bytes，其正常结果是 accept；已分类失败使用该节相应 error stage。`version_dispatch`
操作仍必须喂 raw fragment 并通过 §17.2，不构造绕开 raw scan 的 direct-typed version 入口。

exit_code 对 `cli` 必须是 §17.7 的 `0/1/2/3` 之一，对 `schema_check` 必须是 §17.6 的 `0/1`，其他操作
必须为 null。output/stderr/trace asset ref 各自只能是存在的 asset id 或显式 null：有 bytes 契约的 canonical、
digest、error_record、schema_export、cli 必须给出完整 expected output asset；没有 output 的拒绝用空 bytes
asset，不能用 null 掩盖 partial output。CLI 的 stderr 必须引用 empty bytes asset；trace 在设计要求观察 binder
调用顺序/零调用时必须引用完整静态 trace asset，不用“最后都 reject”代替。digest output asset 固定为
§17.3 规定的 64 个 lowercase ASCII hex bytes，无 LF；error_record bytes 不附 LF，CLI/schema_export 按
所属协议附 LF。CLI 的 output_asset_id 保存**完整 stdout**，不能只保存顶层 valid 或 error 子集。

positive twin 必须使用相同 operation、snapshot、source-role 的静态 entry descriptor，并通过目标 guard 的
全部前置层。negative 输入和 twin 仅在 mutation_axis 指定的位置/预算/nominal tag 上不同；guard-lift 材料
还必须规定：只把这个 guard 替换成错误接受后，观察结果变为 accept，或进入设计已经明确的更后层/trace。
实际 conformance 必须证明这一差异；若替换后首次拒绝与必须 trace 仍保持原观察、未到达明确更后层，则是
masked negative，不计目标覆盖，需回 owner 修 vector/requiredness，不能换一个更宽泛 reason 蒙混。
§17.5 capability case 的 positive 固定为 AP，negative 只把 target root selector 改为 A1；两者
`snapshot_id=validation-h-public-authority-v1`、`operation=complete`、`source_role=invocation`，mutation axis
为 `target-root-selector`。AP 必须在同一 candidate/run 先实际 final-valid；CLI 对应 pair 还保持相同输入渠道，
operation 为 `cli`。不能改成跨 snapshot capability mutation、以 guard-lift 充当 positive，或豁免正例前置。
ordering vectors 可以故意含多个缺陷，但必须明确其
encounter order 与首拒，只计顺序谓词，不能再当多个 single-axis negative 使用。

policy、case manifest 与审定输入都只读；candidate/runner 不得在运行过程中注册 case、删除失败 case、改
expected、更新 digest 或缩小 required set。报告只能写入独立输出位置。针对不完整 manifest，缺失的 required
case 仍必须在报告中以该静态 case id 留一条 missing 记录，不能按已发现文件数缩小分母。

下面是一条完整的 positive case record，用来明确显式 null 与资产引用；它不是全 corpus，也不替代实际
review_id 审定。`canonical-empty-input` 的构造是“向 canonical direct typed adapter 提供空 object”，
`canonical-empty-output` 精确是两个 ASCII bytes `7B 7D`，无 LF；expected 从 §17.3 手工确定：

```json
{
  "case_id": "canonical-empty-object",
  "predicate_id": "canonical-empty-object",
  "case_kind": "positive",
  "operation": "canonical",
  "source_role": "external-document",
  "snapshot_id": null,
  "input_asset_id": "canonical-empty-input",
  "mutation_axis": null,
  "positive_twin_id": null,
  "target_layer": "canonical-preflight",
  "expected": {
    "outcome": "accept",
    "error": null,
    "exit_code": null,
    "output_asset_id": "canonical-empty-output",
    "stderr_asset_id": null,
    "trace_asset_id": null
  },
  "guard_witness_asset_id": null
}
```

source_role 是 harness 的静态入口核对字段，不能变成 product 参数。`complete/cli` 必须为 invocation，
`bundle_load/schema_export/schema_check` 必须为 runtime-owned；其他操作只选 §17.4 允许的静态入口，
identity 不匹配使 manifest closure 失败。内部 operation 名使用下划线，不与 stage/registry-key 的 lower-kebab
namespace 混用。材料允许记录受信 trace 的静态 binder key，但 §17.5/§17.7 的公开错误仍禁止回显它。

#### 执行状态、正例前置与 PASS 的唯一含义

每次运行先固定 policy/manifest/assets 的精确 bytes 和 candidate identity，再完成材料 closure 与 harness
selfcheck；同一运行中不重新加载“最新”材料或 candidate。candidate identity 以完整 commit 记录；若工作树
相对此 commit 有任何受测改动，必须另有经审定的 patch asset identity，否则不能声称测试了该 commit。
不存在 candidate 时 identity 为 null，oracle-selfcheck 可以通过，candidate gate 保持 NOT_READY。

每个 required case 在一个 report 中恰有一个最终 status，含义冻结如下：

| status | 唯一语义 | 是否计 executed |
|---|---|---|
| `planned` | 本次未调度，仍留在 required 分母中 | 否 |
| `missing` | 缺 case、输入/expected/trace 资产、所需 adapter 或 candidate；不能从扫描目录的结果删掉它 | 否 |
| `blocked` | 材料存在，但同一运行的 positive twin 或某个必须前置没有 passed，故未调用目标负例 | 否 |
| `harness_error` | runner/adapter/传输异常，timeout、进程异常终止、不可解析/多条/截断/非法 result、异常 stderr 或 valid/error/exit 不一致，无法取得可信完整 observation | 否 |
| `skip` | 工具或调用者显式跳过；不能当作平台已覆盖 | 否 |
| `xfail` | 工具或调用者标为预期失败，包括其 XPASS 情况；该 waiver 不满足本门 | 否 |
| `passed` | 真实调用目标层并取得可信 observation，accept/reject、error、exit、完整 bytes、必须 trace 与 guard witness **全部**等于人工 expected | 是 |
| `failed` | 真实调用目标层并取得可信 observation，但至少一项不等于 expected | 是 |

材料 closure 失败时全局 gate FAIL，并将尚不能执行的项记 missing/blocked，不能启动 candidate 来“补事实”。
材料完整后的单 case 调度顺序为：未调度→planned；已调度但缺所需材料/adapter→missing；显式 skip/xfail→
对应 status；negative/ordering 的 positive twin 未 passed→blocked；其余才运行，按是否取得可信 observation
区分 harness_error 与 passed/failed。不允许先运行负例，再用其失败反推 positive gate 已经过。

每个 negative/ordering 的 twin 必须在**同一 policy、candidate、run**中先 passed；上次通过、另一候选通过、
仅 scan PASS 或被另一层提前拒绝均不能替代。这里的 positive 是目标 operation/layer 的正例：例如 raw at-limit
可在 raw_scan 操作 accept，即使把同一 scalar 当 complete document 会在更后层拒绝；不能为了 CLI valid
伪造低层边界。对 §17.5/§17.7 全链 negative，twin 则必须实际 final-valid。缺某个 root/context 的合法基线时，
其负例全部保留 blocked，不宣称 binding 或 grammar 已覆盖。

report 的 aggregate counts 精确满足：

```text
required = planned + missing + blocked + harness_error + skip + xfail + executed
executed = passed + failed
```

required 是 policy.required_case_ids 的长度，不是收集/运行到的 case 数；所有数都是 nonnegative-i63。正常
reject 且精确匹配 negative expected 计 passed；任意异常不因“也没有 valid=true”就计 reject/pass。重复运行、
参数化 wrapper、guard-lift probe、控制试验和同一 case 多次日志不增加 required/executed，只更新本次该 case
唯一结果；不同设计量化位置必须先有不同 approved case id，才能成为不同覆盖项。

candidate gate PASS 当且仅当：材料 closure 与独立来源审计、自检全部通过，required 非零且最低矩阵完全
展开，所有 required case 均 passed、所有必须 guard/trace 可观察，并且上述其他六种未执行状态和 failed
均为 `0`。合法跑完一个不完整集合最多是 NOT_READY；实际不一致、材料/来源破坏或 harness_error 为 FAIL，
都保持终点 gate OPEN。测试框架退出 `0`、report 已写完、GitHub Issue 普通 `completed` 均不等于这个 PASS。

oracle-selfcheck 的 PASS 只证明独立材料可恢复、完整、内部一致且 runner 的控制试验成立；其报告字段必须
明确 `phase:oracle_selfcheck`、candidate identity=null、candidate `executed/passed/failed` 均为 `0`，完整
required corpus 此时记 planned。之后的 `phase:candidate_conformance` 才能按上述规则累计真实执行。不能
把 selfcheck 控制试验个数加进 candidate executed，或用 selfcheck PASS 关闭 production conformance gate。

report 只记录 phase、不可变 policy/review/candidate identity、受信 policy/manifest 完整性 digest、静态 case
id、status、规范化 error tuple、exit code 以及 bytes/trace/guard 是否相等的布尔证据；没有 raw actual、
input/output hash、路径或 exception 字段。候选输出若含敏感字段，即使整体可解析也不得复制进报告，归
harness_error；人工审定的静态 expected 可经 asset id 导航，异常实际内容不能成为新资产。

#### 最低覆盖与 runner 控制试验

case inventory 必须由下表和各 owner 原文逐项展开，不能由 candidate 提供的函数列表决定。表中“全部”包括
owner 定义的原始输入/typed 入口、正例、边界与单轴反例及有意的首拒顺序组；不把尚未登记的业务 root 或
未来触发式义务伪造成当前覆盖：

| 设计 owner | #116 必须能独立物化和自检的材料 |
|---|---|
| §17.1 | 五轴版本矩阵及 `5 × 4` 有序冒充对、每轴 wrong-type/unknown、raw float 首拒、root-local version 差集与其他命名空间隔离；当前 production 差集为空时显式记录空集推导，H 的 A2 另属 H snapshot |
| §17.2 | 七预算行的最小/at/plus-one，depth 两 shape、member 两 shape、string value/key placements、integer 两端，以及 BOM/UTF-8/duplicate/surrogate/NFC/float/nonfinite 等全部显式 vectors |
| §17.3 | 手工 canonical UTF-8/hex/长度、bare/composite 分开计数、exact/composite nominal provenance、S 的 secondary key/sequence/缺失 owner、graph/cycle 与指定多缺陷遍历顺序 |
| §17.4 | 每个 nominal grammar 的边界、适用 mutation、known-in-other-namespace M 及集成、所有 role 投影、immutable error/params、总函数未知状态 `3 × 14`、构造失败 singleton 与反泄漏 |
| §17.5 | H 的 S/A1/A2/AX/AP/P/B1/B2、四条完整正例、AP→A1 同 snapshot 单轴 capability pair、role/root/version inventory、context/target binder、声明顺序与完整 Draft/typed barrier 的 guard-witness closure |
| §17.6 | B0/B-H、dialect/id/ref/version/annotation closure、portable 与 typed-only/binder 区分、集合导出排序与 sequence 保序、重复导出、只读 byte-drift 和分层错误实现的否决 |
| §17.7 | 四条完整 H 正例 × stdin/file、AP→A1 capability pair 经两渠道重放、相同 bytes 输出、文档 S invocation 的 209-byte 紧凑形式与 raw cap 包装、所有渠道/version/raw/inventory/binder/internal 分类、53-byte success/197-byte inventory error 和 377-byte result 上界 |

最低覆盖不使用历史 WIT 的 case 总数。#116 必须从展开后的 approved manifest 计算实际 required；当前设计
只给生成量词和唯一推导，不允许随意挑一个“足够大的”数量。添加 descriptor guard、registry member 或新
量化位置时，先按所属设计/version 规则登记，再在同一材料版本加入对应 cases；不得把新增 guard 留到未来
测试补齐。

harness 自检另有一组**不计 candidate executed**的控制试验，使用虚构 adapter/只读材料副本，不修改真正
policy。控制试验的 PASS 表示 runner 正确否决了下列破坏，绝不把其中预设的 FAIL 当 candidate PASS：

| 控制试验的唯一变化 | 自检必须观察到的结果 |
|---|---|
| 删除一个 required case 或一个 expected asset | missing 保留分母，gate 非 PASS；不按发现数缩小 required |
| 让一个 positive twin 返回可信但错误的结果 | positive=failed/executed，所属所有 negative/ordering=blocked；负例 adapter 调用数为零 |
| 让一个 target adapter 缺失、异常、timeout 或返回截断/多行 CLI | 前者 missing，其余 harness_error；executed 不增，异常文本不进入报告 |
| 只给一个 required case 标 skip 或 xfail | 对应 bucket 加一、executed 不增，即使底层工具返回成功也不能 gate PASS |
| 只把 blocked 的显示标签/汇总改成 passed 或 executed | counts 与逐项状态不一致，自检失败；禁止宽松容错 |
| 只让 negative 额外改变第二个独立轴，或删掉 positive_twin_id | manifest/来源审计失败，不能运行并宣称单轴覆盖 |
| 只把 expected 的 provenance 换成 exporter、candidate golden 或 actual capture | 来源审计失败；即使 bytes 与手工 expected 偶然相等也不放行 |
| 只让候选尝试改写 policy/expected，或运行中替换其 bytes | 只读边界拒绝，运行作废并 gate FAIL；不更新 digest 接受新材料 |
| 在 CLI 输出中只加入 payload/path/exception/secret-shaped 字段，或只令 stdout sink 失败 | 消费方记录 harness_error，完整错误内容不复制进 report；不把它计成 contract reject |
| 只让目标 guard 错误 accept，但 negative 的首次拒绝与必须 trace 仍保持原观察，未进入设计已明确的更后层 | guard witness 未成立，目标 coverage 不成立；若首次拒绝或必须 trace 已按设计改变，须按该 guard-lift 的精确 expected 判断，不能仅因最终仍 reject 就认作 masked |

来源、单轴与人工语义审定包含必须由审阅者核实的事实，runner 不能从一个自报 `review_id` 证明独立性。
报告 PASS 需要审定记录与机械 selfcheck 同时成立，不能把 provenance 字段存在当作 provenance 正确。

有意破坏 stdout/传输以证明 harness_error 归类的项目属于上述固定 control suite，不加入普通
required_case_ids；否则“必须观察 harness_error”与“所有 required case passed”会形成不可满足的门。
control suite 每行按表中变化轴分别展开，以静态 control id 记录布尔控制断言，全部必须成立。存在 candidate
时还必须用真实 candidate 的 stdout sink injection 重放 §17.7 的 output-unavailable 情形，确认 exit `3`、
固定 stderr 和无完整 JSON；它仍只记 control 证据，不增加 candidate executed/pass。普通 case **意外**发生
同样故障则仍是 harness_error/gate FAIL，不能挪进 control suite 消除失败。

#### 设计、oracle 与 candidate 的变更顺序

正常变更必须在同一审计链留下三个有先后关系的独立提交边界：

1. **设计 leaf**：先在该谓词的唯一 owner 改设计、按 §17.1 决定受影响版本、补正/反/首拒推导并完成审定；
   跨 owner 缺口拆成 scoped fix，不在验收 gate 中顺手补设计；
2. **oracle 材料**：依据已冻结的设计 commit 人工更新 policy/vector/manifest，重新审定来源、bytes/计数与
   positive/guard 闭包，建立新的不可变 policy id；这一提交不改 candidate，也不运行 snapshot update；
3. **candidate**：最后修改实现，只消费前一步只读 oracle 并跑 conformance；实现失败只修改实现，不能反向
   修改 expected。若暴露设计缺陷，回到步骤 1，保留旧 FAIL 证据，不就地重录 PASS。

同一 commit 同时改 expected 与 candidate **默认禁止**。确有不可分离的迁移时，必须先取得针对该精确补丁的
显式例外授权，并留下额外独立审计：审阅者先在不可见 candidate 的材料副本中从设计重建 expected，记录独立
推导/材料 digest，随后另审 candidate 的 diff 和 conformance；仅在 PR 中勾选“已审阅”、同一生成器两次运行
或同一作者自报一致不满足例外。没有这份证据就拆提交，不能放宽门。

所有 fixture/构造材料、stdout/stderr expected、trace 和报告只能使用虚构内容与静态登记 token；禁止真实
系统/用户路径、token、prompt、书页/用户内容和 exception text。反泄漏试验仅使用可识别的虚构 sentinel，
actual 出现它也只记录 mismatch/harness_error，不把内容、截断、base64、hash/HMAC 写进日志或新 expected。
policy/已审定合成资产的完整性 digest 与禁止对不受信实际内容生成 equality oracle 是两个不同用途，不能用
“需要审计”扩大后者。

#132 只审计八节设计是否足以建立这样的独立 oracle；#116 才物化和自检，后续 candidate gate 才证明真实实现。
任一设计 owner 有缺口或证据不足，#132 保持 OPEN 并原生挂 scoped fix；八节已冻结、全部文档门退出 `0`、
逐项 PASS 与精确 commits 留证后才以 completed 关闭 #132 和 #115。F0、L1-START、W0、C0 及 #123/#114 的
业务/发行门继续独立存在。本协议通过只放行 #116，不宣称托管 LLM、业务 contract 或生产验证器已经实现。

## 18. 上游依据与相关事实源

- [llama-server 官方文档](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
- [llama.cpp 安全策略](https://github.com/ggml-org/llama.cpp/blob/master/SECURITY.md)
- [llama-bench 官方说明](https://github.com/ggml-org/llama.cpp/blob/master/tools/llama-bench/README.md)
- [Linux kernel cgroup v2 文档](https://docs.kernel.org/admin-guide/cgroup-v2.html)
- [Microsoft WSL systemd 文档](https://learn.microsoft.com/windows/wsl/systemd)
- [The Update Framework 规范](https://github.com/theupdateframework/specification/blob/master/tuf-spec.md)
- [RFC 8259：JSON](https://www.rfc-editor.org/rfc/rfc8259)
- [JSON Schema Draft 2020-12 Core](https://json-schema.org/draft/2020-12/json-schema-core)
- [JSON Schema Draft 2020-12 Validation](https://json-schema.org/draft/2020-12/json-schema-validation)
- [托管本地 LLM 路线](managed-local-llm-roadmap.md)
- [LLM 精修层](backend/llm.md)
- [API 层](backend/api.md)
- [Linux 生产运行时](linux-production-runtime.md)
- [ProcessSupervisor](backend/process-supervisor.md)
- [Windows/WSL2 产品架构](windows-wsl2-product-architecture.md)
- [商业边界](commercial-boundary.md)

上游 master 的 flag、默认和 HTTP 表面会变化。DocRestore 的事实源永远是选定 commit 的 binary digest、
manifest、contract fixture 和本文的能力要求，不能在运行时跟随上游文档自动变化。
