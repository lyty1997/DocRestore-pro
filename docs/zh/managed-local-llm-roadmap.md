<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 托管本地 LLM：部署、模型生命周期与 Pipeline 内化路线

> 状态：路线设计，2026-08-29 产品取舍已确认、L1 实现契约有条件冻结，尚未实现。本文定义托管本地 LLM
> 的目标边界、阶段、验收门和工作量；F0 生产模型门与独立 `L1-START` 排期门通过前不得进入 L1-A，
> W0 平台门通过前不得宣称 WSL2 兼容。当前可用能力仍以 [LLM 精修层](backend/llm.md)、
> [部署指南](deployment.md) 和代码为准。L1 的组件、registry、事务、管理 API、Pipeline 身份和恢复契约
> 已在 [L1 详细设计](managed-local-llm-design.md) 有条件冻结；两者冲突时，路线负责阶段和产品边界，详细设计
> 负责 L1 实现契约。

## 1. 目标与事实源边界

DocRestore 已能把 `provider=local` 的精修请求发给用户自行启动的 OpenAI 兼容服务，但“能调用本地
端点”不等于“产品内化了本地 LLM”。本路线要把下列职责收进 DocRestore 的受管运行时：

- 提供经过版本和摘要约束的推理 runtime，不要求用户先安装 Ollama、vLLM 或手工启动服务；
- 只展示通过完整任务质量门的开放权重/开源模型及其大小、许可和资源要求；L1 catalog 只随 verified
  DocRestore release 更新，模型下载、更新或单 GGUF 匹配导入均由用户显式发起，系统负责校验、激活、
  回滚和删除；
- 在强制 sandbox 中启停只暴露受保护 Unix socket 的本地推理进程，并把健康状态、日志和明确错误纳入运行时；
- 为 Pipeline 注入内部端点和模型身份，用户不再为托管模式填写 `api_base`；
- 对 `local_only` / `lab_report` 等严格本地任务失败关闭，禁止因本地模型不可用而自动转云；
- 在 Linux、后续 Windows Launcher/WSL2 和 Android 客户端之间保持单一所有权与安全边界。

本文是“托管本地 LLM”专项路线的事实源，不重定义以下既有契约：

- Pipeline 的精修、截断、回退和缓存语义由 [LLM 精修层](backend/llm.md) 与
  [Pipeline 编排](backend/pipeline.md) 定义；
- Linux prefix、八个可写根、readiness 和进程退出契约由
  [Linux 生产运行时](linux-production-runtime.md) 定义；
- Windows 进程所有权、WSL2 生命周期和发行门由
  [Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md) 定义；
- Android 只连接已配对的同局域网主服务，不运行、下载或管理 LLM；移动边界由
  [个人移动图书馆产品设计](personal-library-product.md) 和
  [移动连接设计](mobile-connectivity.md) 定义；
- runtime、模型再分发、SBOM 和安装包发布仍受
  [商业边界](commercial-boundary.md) 的 C0 门约束。

这是一条服务端使能路线，不调整个人移动图书馆 R0/R1 的优先级，也不把公网发现、NAT 穿透、
DocRestore 运营中继、手机端推理或多用户模型托管纳入当前范围。L1-A 的开始权限由独立
`L1-START` gate 承载，不能只靠 backlog 标签或正文提醒维持顺序。

## 2. “一键部署”的完成定义

面向普通用户时，“一键”不是把多条 shell 命令包装成按钮，而是满足下面的完整闭环：

1. 用户在本机管理界面选择一个已通过完整任务质量门的模型；界面先展示下载量、磁盘占用、最低内存、
   许可和适用场景。太小或未通过质量门的诊断模型不进入普通用户 catalog。
2. 只有用户点击下载、更新或导入并确认许可后，系统才执行环境预检、断点下载或单 GGUF 匹配导入、全量
   摘要校验和原子安装；不得后台轮询后自动下载或自动更新模型。L1 没有在线 catalog 检查，新增允许项只随
   verified DocRestore release 到达。
3. 用户显式启动性能校准后，系统用合成输入测试候选线程、batch 和并发槽组合，给出推荐 profile；
   用户确认后才保存并用于任务，不要求用户手工理解或填写底层参数。
4. 系统按已确认 profile 启动固定版本的推理进程，直到 OpenAI 兼容端点通过能力握手。
5. Pipeline 只通过内部解析结果使用该端点，并在任务快照中记录模型和 runtime 的可复现身份。
6. 重启、崩溃、升级、磁盘不足、模型损坏和卸载均有可观察状态、稳定错误和恢复路径。
7. 安装完成后可以断网运行；严格本地任务不会访问任何云端 LLM，也不会静默换模型或降级到云端。

首次在线安装允许因模型下载耗时而不是“瞬时完成”。一键的判断标准是无需终端、Conda、手工端口、
第三方 daemon 或 YAML 配置，而不是替用户决定何时联网、隐藏真实下载/校验进度或自动运行性能测试。

## 3. 当前基线与缺口

| 能力 | 当前状态 | 本路线要求 |
|---|---|---|
| Pipeline 本地精修 | 已实现 `LocalLLMRefiner`，可调用 OpenAI 兼容端点 | 保留该接口，新增托管端点解析和模型身份快照 |
| 任务配置 | 前端/API 可填写 `provider`、`model`、`api_base` | 托管模式只选 profile；外部本地服务继续作为高级 BYO 模式 |
| 进程监督 | 已有 POSIX `ProcessSupervisor` 与进程组回收能力 | 用同一抽象管理推理进程、输出排空、超时和父进程退出 |
| Linux runtime | 已有不可变 prefix、八个可写根和 OCR readiness | manifest/readiness 尚未描述 LLM artifact、模型状态和 required/optional 关系 |
| 模型供应链 | OCR 已有精确 revision、树摘要和 staging 契约 | LLM 尚无产品内 catalog、下载事务、单 GGUF 匹配导入、回滚和删除契约 |
| 资源调度 | OCR 有 GPU lock；LLM 请求 semaphore 在应用启动时固定 | CPU profile 尚未绑定 server 槽与任务准入；GPU LLM 尚未与 OCR 统一仲裁 |
| Windows 产品层 | 有设计，Launcher/Installer 尚未实现 | 后续由 Launcher 调用 Linux 内部管理面，不在 Windows 再建一套推理实现 |
| Android | 已建立 Android-only 工程与平台 probe | 只消费脱敏后的可用性状态，不提供安装、更新、删除或直接访问 LLM endpoint |

因此，当前最可复用的是 Pipeline connector、配置模型、进程监督和 Linux runtime 边界；主要新增工作集中在
artifact/model 生命周期、管理面、资源 profile、状态持久化、故障恢复、UI 和发行审计。

## 4. 2026-08-27 本地 spike 证据

本次路线评估已用官方 `Qwen2.5-0.5B-Instruct` 的 `Q4_K_M` GGUF 对现有 Pipeline 做过 CPU-only
小型验证。该证据只回答“链路能否接通、资源量级如何”，不能把 0.5B 模型提升为生产默认。

### 4.1 固定输入

| 项目 | 值 |
|---|---|
| 模型文件 | `qwen2.5-0.5b-instruct-q4_k_m.gguf` |
| 文件大小 | 491,400,032 bytes |
| SHA-256 | `74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db` |
| 推理后端 | `llama.cpp` 的 `llama-server`，CPU-only |
| 主机观测 | 48 个逻辑 CPU，无可用 GPU |
| 优化配置 | 推理线程 16、batch 线程 16、并行槽 3 |

### 4.2 观测结果

| 场景 | 结果 |
|---|---|
| 常驻内存 | 约 792 MiB RSS |
| 首次完整 refiner warmup | 6.55 秒 |
| 已预热顺序请求中位数 | 1.49 秒 |
| 3 并发请求 | wall time 13.07 秒，0.230 request/s |
| Pipeline 单段精修 | 1.86 秒 |
| Pipeline 加整篇 final refine | 5.42 秒 |
| 合成事实保留 | 6/6；没有截断、GAP 或 warning |

线程超配会显著恶化吞吐：`-t24 -tb48 -np3` 的 3 并发 wall time 为 27.25 秒、0.110 request/s。
这只说明线程、batch 和槽数需要联合实测，不能把“可见线程数”原样分配给 server；不能从该单机观测
推导“每槽线程数相乘”一类通用公式。

质量方面，0.5B 模型没有可靠移除故意注入的重复内容，并出现额外或嵌套 Markdown code fence。结论是：

- 现有 Pipeline 到本地 OpenAI 兼容端点的连接和执行路径可用；
- 小模型适合安装诊断、离线 smoke 和性能基线；
- 生产“均衡”档必须用真实文档语料重新选择模型并通过内容保真门，不能默认采用 0.5B。

因此生产模型选择不再留到 L1-F。D0 冻结 corpus/operation/token budget 后，F0 必须先在目标 CPU/RAM 档
评估 2–4 个现实候选，覆盖全部 mandatory refine operation 与短/长/token 边界；必须存在同一个 production
组合，其 semantic identity 通过完整质量门，且绑定该 identity 的 allocation 同时通过
RAM/swap/verified-start/吞吐产品线，才允许进入 L1-A。不得把候选 A 的语义结果与候选 B 的资源结果拼成
一次 PASS。若无候选通过，路线必须回到模型、预算或 CPU-only 产品承诺，不先建设完整平台再降低质量门。

下载过程中还观察到 Hugging Face Xet 的 `.incomplete` 文件不能按普通线性前缀推断完整性。实现必须在
下载结束后重新读取完整文件并校验可信 catalog 中的摘要，不能仅依据文件长度或临时文件名宣布成功。

## 5. 已确认技术方向

以下产品方向已经本轮设计评审确认。L1 的实际 API/schema、状态和工作分解由
[L1 详细设计](managed-local-llm-design.md) 有条件冻结；F0/W0、模型、runtime、语料、阈值和发行物仍须
通过对应实证门与 C0。

### 5.1 首个托管后端

- 首个托管后端采用固定版本的 `llama.cpp` / `llama-server`，利用 GGUF 在 CPU 上形成最低可用闭环；
- runtime 作为独立子进程运行，不把 C/C++ 推理库直接加载进 FastAPI 进程；
- 托管路径不依赖宿主机预装 Ollama，不在任务执行时调用包管理器或动态编译；
- vLLM、Ollama 和用户自建 OpenAI 兼容服务保留为高级 BYO 接入，不进入首版一键生命周期；
- GPU offload 放到 L2，L0/L1 先用 CPU-first 降低与 PaddleOCR/vLLM 的显存竞争和硬件矩阵复杂度。

选择 `llama.cpp` 的原因是其提供 OpenAI 兼容 HTTP server、GGUF 和 CPU/GPU 执行路径，且项目本身使用
MIT 许可证；但二进制构建参数、间接依赖和每个模型的许可仍必须分别审计，不能由上游仓库许可证代替
完整 C0 结论。

### 5.2 artifact 分层

| 物料 | 所有权与位置 | 更新方式 |
|---|---|---|
| `llama-server` 及直接 runtime 依赖 | 生产 release 的只读 prefix；进入 manifest、inventory 和 SBOM | 随 DocRestore release 更新和回滚 |
| 模型 catalog、blocklist 与许可文本 | 不可变 prefix；由 release manifest/安装包签名保护 | 只随 DocRestore release 更新；L1 不在线获取 metadata |
| GGUF 模型 | 既有 `models-root` 下的 LLM 专属命名空间 | 单独安装、验证、激活、回滚和删除 |
| 下载临时文件 | `cache-root` 下的 operation 专属目录 | 只承担可续传传输 scratch；不得直接 rename 到模型目录 |
| 运行选择、状态、许可与租约 | `tasks-root/local-llm/registry.sqlite3` | 唯一控制事实源；host 独占写入，崩溃后可恢复 |
| 脱敏日志 | `logs-root` | 按既有日志保留策略轮换 |
| UI 偏好 | `config-root` | 只保存非授权展示偏好；不得复制 catalog、实际 selection 或许可接受记录 |

模型不能塞进不可变 prefix，否则每次切换模型都会变成整包升级；推理二进制也不能下载到可写模型目录后
直接执行，否则会绕开生产 manifest、依赖闭包和商业发行审计。

**ADR-MLLM-001** 已选择“L1 只用 release 内置 catalog”。L1 删除自建 JCS/Ed25519 单签名、在线 sequence/
expiry/revocation/key rotation 子系统；用户仍可按内置条目单独下载大模型字节。远程目录、即时撤销与跨
release 离线 bundle 若进入 L2，必须另立安全 ADR，优先采用 [TUF](https://github.com/theupdateframework/specification/blob/master/tuf-spec.md)
的角色、threshold、root rotation、rollback/freeze 防护，不恢复一次性自定义签名链。
已安装 artifact 在 release 升级后只有仍被新 catalog 以完全相同 logical identity 列出且未 block 才能启动；
否则保留字节供审计，但 selection 失败关闭，不能用历史安装授权覆盖当前 release policy。

### 5.3 网络与调用边界

- `llama-server` 在无网络 namespace 中只绑定 generation 专属 Unix socket，不监听 TCP；主 FastAPI 是
  Android/桌面访问的唯一业务入口，独立 loopback management app 是唯一管理入口；
- 托管端点由 runtime 内部注入，任务请求不能覆盖 host、port、scheme 或认证信息；
- UDS client 禁止继承代理；其他 runtime 内部 HTTP 显式设置 `NO_PROXY/no_proxy`，健康检查和推理请求
  不能被系统代理转发；
- 固定版本必须支持并显式启用 API key 文件；同时显式关闭 Web UI、浏览器 CORS、slot 保存、远程模型/
  adapter 获取、tools/agent/router 和其他非 Pipeline 必需能力。启动器只传受信 allowlist 参数和最小环境，
  不继承可改变监听、模型、认证或远程来源的 `LLAMA_*` / 代理变量；
- Unix socket mode/API key 不承诺防御同一用户下已被攻陷的本机进程；GGUF 解析仍须经过最小只读文件视图、
  无网络、资源受限的强制 sandbox，不能把独立进程或摘要校验冒充隔离；
- 用户显式发起的安装/更新是唯一允许访问模型来源的阶段。任务执行阶段不得联网补文件、拉 tokenizer 或
  解析远端 revision；不得后台检查后自动下载或更新模型；
- 固定版本的实际 OpenAI 兼容子集必须用契约测试冻结，不以上游“兼容”表述代替端点、字段和错误语义验证；
- 外部 BYO 模式继续经过现有 `api_base` SSRF/allowlist 约束，不能与托管内部端点共用用户可写字段。

## 6. 目标组件与所有权

| 组件 | 职责 | 明确不负责 |
|---|---|---|
| `ManagedLocalLLMCatalog` | 验证并解析 release 内置 catalog/blocklist、模型许可、资源门和完整性身份 | 不联网更新，不下载，不启动进程 |
| `ManagedLocalLLMStore` | 断点下载/单 GGUF 匹配导入、全量校验、fsync、原子提交、回滚和删除 | 不选择 Pipeline provider |
| `ManagedLocalLLMProfileResolver` | 按 CPU、内存、模型和并发预算解析确定性启动参数 | 不静默换到另一个模型或云端 |
| `ManagedLocalLLMService` | 通过 `ProcessSupervisor` 启停 sandbox 进程、排空输出、健康/能力握手和回收 | 不接受来自任务的任意命令行 |
| `ManagedLocalLLMRegistry` | 持久化 artifact、选择、operation、资源 owner、lease、generation 与校准 | 不把进程 PID 当作模型已就绪证据 |
| `ManagedLocalLLMEndpointResolver` | 向 Pipeline 返回短生命周期内部端点、模型身份和调用预算 | 不把端点返回给 Android 或普通任务 API |
| `ManagedLocalLLMAdmissionController` | 把已确认 profile 的 server 槽、任务请求和 service generation 绑定为同一准入预算 | 不在运行中原地修改旧 semaphore |
| runtime readiness 聚合器 | 区分 optional unavailable 和任务/profile required | 不把“0.5B smoke 可启动”解释为生产质量通过 |
| loopback 管理面/Launcher UI | 展示预检、进度、许可、诊断和恢复动作 | 不通过配对 LAN API 暴露安装/删除权限 |

组件名称是目标职责名，不是已经冻结的 Python 类型或模块路径；精确职责、表、API 和错误码以
[L1 详细设计](managed-local-llm-design.md) 为准，具体 Python 签名仍在对应实现模块中冻结。

## 7. 状态机与持久化契约

### 7.1 模型安装状态

| 状态 | 含义 | 允许的下一步 |
|---|---|---|
| `ready` | 已原子提交，可被选择 | 激活、复核、删除 |
| `invalid` | 摘要、格式、许可 metadata 或边界校验失败 | 清理、重新安装；禁止启动 |
| `deleting` | 已阻止新租约，等待使用者退出并回收 | `absent` 或明确失败 |

没有 artifact row 时派生为 `absent`；`downloading`、`verifying` 等 UI 状态来自 operation 的 `kind + phase`，
不能同时写进 artifact，避免两套恢复状态漂移。“当前选中模型”是 registry 中的独立控制状态，不把
`active` 混进 artifact。切换前只确认目标 artifact 为 `ready`；
真正激活时必须排空并停止旧进程，候选完成启动握手和一次 smoke 后才事务性提交选择。旧 revision 的
artifact 至少保留到候选提交成功，供失败时重新启动回滚，但旧、新模型进程不得同时运行。

### 7.2 服务状态

| 状态 | 就绪语义 |
|---|---|
| `stopped` | 没有受管进程，可能按需冷启动 |
| `starting` | 进程已创建但尚未通过健康和能力握手 |
| `ready` | PID/进程组、模型摘要、API schema 和最小推理均匹配预期 |
| `stopping` | 拒绝新租约，等待在途调用的有界退出 |
| `failed` | 启动、握手、运行或回收失败；保存稳定错误与脱敏诊断 |

仅“Unix socket 可连接”或“进程存在”都不能进入 `ready`。握手至少核对预期模型、兼容接口、上下文上限和一次
不含用户内容的固定 smoke；超时后必须终止完整进程组。L1 不持久化独立 `degraded`：仍可安全服务的资源
压力或历史重启放在 `ready + warnings[]`；影响身份、能力或资源硬门时必须进入 `failed`。该服务视图由详细
设计的 control/generation 状态固定投影，不另建一套恢复状态。

### 7.3 管理 operation 状态

安装、导入、更新、复核、校准、切换和删除都使用可持久化 operation：
`pending`、`running`、`paused`、`succeeded`、`failed`、`cancelled`。同一模型的冲突 operation 必须
被互斥；服务重启后，`running` 不能直接冒充继续成功，而应根据临时文件、已提交目录和校验记录恢复、
转为 `paused` 或明确失败。operation 只有在物理资源已清理或 ownership 已原子转交后才可进入终态；
清理失败必须保持 `cleanup_required` phase 和冲突锁。

状态记录至少包含：operation ID、动作、catalog 版本、模型 ID/revision、期望摘要、已完成字节数、开始/结束
时间、最后稳定错误、临时路径的受管相对标识。不得记录文档 prompt、模型原始输出、API key 或任意可执行
命令字符串。

## 8. 模型供应链与事务安装

### 8.1 catalog 最小字段

普通用户 catalog 只返回通过当前版本完整任务质量矩阵的模型；任何一项必需任务未通过时，条目都不可见，
即使它能启动或更适合低配机器也不得降低门槛。若用户机器承担不了任一合格模型，catalog 可以没有可安装
选项，并引导用户显式选择云端 LLM 或关闭 LLM refine。`local_only` 场景不得显示云端选项。

每个用户可见模型条目至少固定：

- 稳定 `model_id`、展示名、上游仓库和 immutable revision；
- artifact 文件名、精确字节数、SHA-256、GGUF 架构/量化和预计落盘占用；
- 模型许可证 SPDX/自定义标识、许可文本来源、是否允许商业使用与再分发的审计结论版本；
- 最低/建议 RAM、CPU 指令集、上下文上限、完整 `semantic_certification` 与有限
  `allocation_certifications`；
- chat template 或可验证的模板来源、stop token 与 OpenAI 兼容 model 名；
- 完整能力矩阵版本、质量报告身份、适用任务和性能定位；所有可见模型都必须胜任当前公开的完整精修任务；
- artifact 来源列表和来源策略。镜像之间必须交付同一摘要，不能以 URL 身份代替内容身份。

完整 corpus 只按 model/runtime/template/sampling/token-budget/operation set 的 semantic identity 认证；每个
allocation tuple 另跑资源、延迟、并发、结构 sentinel 与 token-boundary 子集。两层都通过才可见，但不再把
完整 corpus 乘以每个 threads/batch/slots tuple。若某 tuple 造成语义结果超出 contract，它必须失效并触发
完整语义再认证，不能按性能噪声放行。

0.5B Qwen 等未通过完整质量门的 artifact 只存在于开发/doctor manifest，不进入普通 catalog API、UI 或
生产自动选择，也不能成为任何合格模型的隐式 fallback。

### 8.2 下载与提交

只有本机用户显式创建 `install` / `update` operation 后才允许在线下载；启动、任务创建、readiness、
doctor 或 catalog 展示都不得隐式触发网络下载。在线下载流程必须：

1. 在 `cache-root` 创建不可预测、operation 专属且不跟随 symlink 的临时目录；
2. 对可信来源实施 HTTPS、重定向和目标 host 策略，记录来源而不记录敏感 query；
3. 只在服务端确认的 range 语义下续传；不把稀疏/分块临时文件的长度当作完整性证据；
4. 下载结束后关闭写句柄，重新从头读取 cache 文件并计算 SHA-256，同时用有硬上限的项目内 parser 验证
   GGUF header、metadata/tensor layout、offset/overflow/文件边界；完整 native parse 只在 sandbox；
5. 流式复制到 `models-root` 内部的 operation staging，关闭后在模型文件系统再次全量验证；物理 GGUF blob
   与绑定 model/revision/catalog/quality/license/semantic/allocation certification 的 logical artifact metadata 分层发布；
6. 对候选文件/目录执行 `fsync`，再从模型 staging 以“目标必须不存在”的同文件系统原子提交原语发布；每次
   rename 后都 `fsync` source 与 destination parent，新建 parent chain 也逐级 fsync；禁止假设两根同盘或用
   覆盖式 rename；
7. 最后在唯一控制 registry 事务登记/复用 blob 与 logical artifact，再清理 cache/staging；任何前置步骤失败
   都不得产生 `ready` 记录，共享 blob 只在不存在 logical artifact/selection/lease 引用时物理删除。

L1 离线导入复用同一校验与原子提交路径，只把“下载器”换成受控上传；输入是单个 GGUF，必须匹配当前
verified release 内置 catalog 的精确 model/revision/length/hash，并确认其内置许可。它不携带 catalog、许可、
质量报告、runtime 或信任根，不是完整离线 bundle；接收方 release 没有该条目时拒绝。跨 release 的签名
catalog/license/model bundle 留到 L2 TUF/发行设计。

### 8.3 更新、回滚与删除

- 更新检查、下载和安装均由用户显式发起；系统可以展示已知更新，但不后台轮询、自动下载或自动激活；
- 更新安装到新的 immutable revision 目录，不原地覆盖正在使用的模型；下载完成不等于切换完成；
- 模型切换采用用户可见的停机流程：先阻止新 task lease；已有 task 仍可完成其后续 LLM 请求并有界排空，
  归零后才关闭 request gate并确认旧进程已停止，之后才
  启动目标 revision、完成握手和合成 smoke，最后提交选择；任何时刻不得同时运行两个模型进程；
- 目标启动或 smoke 失败时必须停止候选并重启旧 revision；旧 revision 恢复成功后报告“切换失败、已回滚”，
  旧 revision 也无法恢复时进入 `failed`，不得让任务打到身份未提交的候选进程；
- 回滚只指向已验证的旧 revision，不重新解释一个可变上游标签；
- stop/disable 不会清除 committed selection；删除当前 logical artifact 前必须先显式切换，或用带 revision
  CAS 的 clear operation 停机并清空选择；删除前获取排他租约，拒绝删除当前在途任务使用的 revision；
- 删除范围必须从 registry 中的受管实体解析并复核 models-root 边界，禁止接受任意绝对路径；
- 删除模型不删除任务结果和模型身份快照；若 resume 所需 revision 不在，应明确要求重新安装该精确版本。

## 9. 进程、资源与 readiness

### 9.1 生命周期

- runtime host 是 `llama-server` 的唯一 owner，通过现有 `ProcessSupervisor` 启动独立进程组；
- 启动参数由受信 profile 组装，`shell=False`，模型路径来自已验证 registry；Unix socket、API key 文件、
  model、线程、batch、上下文和槽数均由明确 allowlist 生成，任务字段不能追加参数；
- 每次 spawn 用 models-root dirfd 打开精确普通文件，在同一只读 FD 上完整 hash，并复核 hash 前后
  device/inode/size/ctime；该 FD 直接交给 sandbox helper 做 fd-based 只读挂载，server 不得再按 pathname
  打开模型。无法证明“已验证 FD = 实际加载 inode”的平台失败关闭；
- 启动前从最小环境重建子进程环境，清除代理和未列入契约的 `LLAMA_*` 变量；固定关闭 Web UI、通配
  CORS、slot 持久化和远程加载等非必需表面，若目标版本无法加固则该 runtime 不得进入 L1；
- stdout/stderr 必须持续排空并脱敏，不能因 pipe 填满阻塞推理；
- 扩展现有 `ProcessSupervisor` 以接受专属 cgroup dirfd，并用 `clone3(CLONE_INTO_CGROUP)`/受证等价原语
  原子 placement；同时固定 `isolate_group=True`、`die_with_parent=True`，不能先 spawn 再 attach；
- L1 要求 delegated cgroup v2 的 cpu/memory/pids 与 `memory.peak`/`memory.swap.current`，用于硬限制和可归因
  校准；目标 Linux 或已过 W0 的 WSL2 缺失时本地 LLM unsupported，不以 RSS/宿主 swap 猜测；
- 委派必须由 root-owned systemd unit 或同等受签名 privileged bootstrap 在 runtime-host 前创建并验证；非 root
  应用只管理已委派 subtree。当前 UID 1000 直启、未承诺 systemd/cgroup delegation 的 WSL rootfs 不满足该门；
- W0 必须在真实 `.wsl` 形态验证 bootstrap/升级/卸载、controller 委派、user/mount/PID/IPC/network namespace、
  seccomp、只读 mount 和原子 placement。未通过时只报告 platform unsupported，不把 WSL 列为兼容；
- graceful stop 有明确上限，超时后升级到进程组终止并确认无受管后代；
- stop 还要等待 `cgroup.events populated=0`、读取最终指标并删除专属 cgroup，失败保留 owner并阻止新 spawn；
- 同一 host 只允许一个 owner 租约；孤儿扫描使用 PID/starttime/进程组身份，不能仅凭进程名误杀；
- 连续崩溃采用有界退避并进入 `failed`，不能无限自启消耗 CPU 或刷日志。

### 9.2 用户触发的 CPU 性能校准

L1 保留一个只供开发/doctor 使用的安全 `smoke_cpu`，但普通任务的生产 profile 必须来自用户在实际机器上
显式发起的性能校准。校准器只过滤、排序并测试当前 release `allocation_certifications` 中的有限 tuple，绝不生成新
参数；用户不需要填写线程数。它至少联合考察：

- 可用逻辑/物理核、为 OCR/API/操作系统保留的 CPU 预算、server 线程/batch 线程和并发槽数；
- 总 RAM、模型映射、固定 context/KV 预算、预认证 batch 候选和安全余量；
- 平台指令集、固定 binary build 和当前模型 revision。

线程、batch 和槽数是同一 `llama-server` 的联合参数，必须通过测量选择，不使用“每槽线程 × 槽数”之类
未经后端语义证明的通用公式。L1 只冻结 `balanced-v1`：先过 correctness/OOM/swap/延迟/资源 hard filter，
再最大化合成端到端 task throughput；3% 内平局依次按更低内存、P95、threads、slots 和 candidate ID 决胜。
每个 finalist 至少 3 次独立 start，按固定 warm-up/样本数报告 nearest-rank P50/P95、throughput、
PSS/USS/cgroup peak、swap 和跨 start CV；启动时间必须拆为完整 hash 的 `preflight_verify_ms`、
`spawn_to_ready_ms` 和端到端 `verified_start_ms`。启动前 hash 已读取 GGUF，所以产品内只能声称 process-cold，
page cache 未受控时不得标 cold-cache；真正 cold-cache 只由隔离认证 harness 单列。证据可按 selector digest
离线重放。后台不得自动运行或读取用户文档。context、token budget、分段/final 策略、prompt 与 sampling
属正确性契约，不得由校准修改。

校准结果以硬件摘要、模型 SHA-256、runtime build、能力矩阵和校准 schema 为键；任一身份变化后结果失效，
需用户重新发起并确认。UI 展示 `balanced-v1` 推荐、淘汰原因和预计占用，用户确认后才写入生产
profile。若所有合格模型/profile 都不能满足冻结的最低性能与资源安全线，不推荐更小的不合格模型：普通任务
只建议用户显式改用云端 LLM 或关闭 LLM refine；严格本地任务只允许关闭 refine 或保持阻塞。

校准 operation 取得服务排他租约和 TaskManager processing exclusive，在各候选参数间有界停启同一模型；
期间阻止新的 OCR/cloud/external/no-refine 等全部 DocRestore processing task，并排空已有任务，向用户展示
预计时长、停机状态和取消动作。完成、取消或失败后恢复原已确认 profile；网络型模型 operation 与
`local_only` 任务的互斥规则同样适用，校准本身不得成为隐式下载入口。

当前 `PipelineScheduler` 的 LLM semaphore 在应用启动时创建，L1 不能只改变 `llama-server --parallel`
或 status 就宣称新 profile 生效。已确认 profile 必须同时生成新的 service generation 与准入 limiter；
切换/校准先排空旧 generation，再原子发布新端点和预算。实际在途 LLM 请求不得超过 server 槽数，失败
恢复旧 profile 时也必须恢复匹配的旧 limiter。

### 9.3 GPU 后续门

GPU offload 只有在 L2 的统一资源协调器落地后才能进入支持矩阵。当前 OCR `gpu_lock` 与 LLM semaphore
互不知道对方的显存占用；直接给 `llama-server` GPU 会与 PaddleOCR-VL/vLLM 争抢显存，造成不可预测 OOM。

L2 至少要提供 OCR/LLM 共同的显存预算、模型装载租约、任务优先级、驱逐/冷启动策略和 OOM 后恢复测试。
在此之前，GPU 参数只能用于开发实验，不能出现在普通用户的已认证 profile 中。

### 9.4 聚合 readiness

系统启动 readiness 与任务准入必须分开：

- 没有安装本地 LLM 时，若服务还允许不精修或云端一般任务，主 runtime 可为 ready，但状态必须报告
  `local_llm.available=false`；
- 用户选择托管本地精修时，任务准入必须要求精确模型 revision 已安装、校准结果有效且服务 `ready`；
  不满足时任务不进入 OCR 长链，返回可行动错误；
- 对普通、非敏感任务，可行动错误只建议用户另行显式选择 `cloud` 或 `no_refine`；错误处理本身不得修改
  provider 或自动重试到云端；
- `lab_report` 等严格本地 profile 不得提供或接受云端选项。用户可以在任务开始前显式选择 `no_refine`，
  以本地 OCR/程序化处理生成明确标记“未经过 LLM 精修”的暂存结果；这是一份新的任务配置，不是运行时
  静默降级。若某 profile 的完成定义强制要求 LLM，则继续阻塞，不能把该草稿标成 profile 已完成；
- 对已经开始的普通任务，单段调用失败是否回退原文仍遵循现有 Pipeline 语义，但结果必须保留 warning 和
  精确模型身份，不能宣称完整精修成功。

候选稳定错误包括：`LOCAL_LLM_NOT_INSTALLED`、`LOCAL_LLM_MODEL_INVALID`、
`LOCAL_LLM_INSUFFICIENT_RESOURCES`、`LOCAL_LLM_START_FAILED`、`LOCAL_LLM_NOT_READY`、
`LOCAL_LLM_PROFILE_UNCALIBRATED`、`LOCAL_LLM_SWITCH_IN_PROGRESS`、`LOCAL_LLM_REQUIRED` 和
`LOCAL_LLM_OPERATION_CONFLICT`；完整稳定码与 HTTP 映射已经冻结在[详细设计 §11.4](managed-local-llm-design.md#114-稳定错误与-http-映射)。

## 10. Pipeline、配置与审计

### 10.1 配置分流

目标上保留四种明确模式：

| 模式 | 用户输入 | 端点来源 | 失败策略 |
|---|---|---|---|
| `managed_local` | 选择产品 profile/model | runtime 内部 resolver | 严格本地任务失败关闭；普通任务按显式策略处理 |
| `external_local` | 高级用户填写 model/api_base | 现有配置与 SSRF 门 | 不由 DocRestore 管理进程或模型 |
| `cloud` | 云模型和凭据配置 | litellm provider | 必须通过既有出云/PII 闸口 |
| `no_refine` | 用户明确关闭 LLM refine | 无 LLM 端点 | 只运行 OCR/程序化阶段，产物明确标记未精修 |

实现时可以保持内部 `provider=local` 与现有 refiner 兼容，但对 API/UI 不能继续用一个含混的“local”同时表示
“DocRestore 托管”和“用户自管”。`no_refine` 是产品模式名，不预先要求新增同名 provider；实现可映射到
现有 LLM disabled 配置，但必须持久化用户的明确选择和未精修结果状态。迁移必须兼容旧任务快照，不能把旧
`api_base` 自动解释为托管配置。可重建与拒绝矩阵以[详细设计 §10.1](managed-local-llm-design.md#101-四种用户意图)
为准；`llm=None`、空 local base、未知/缺省 provider 等不可证明身份不得读取当前默认来补历史。

### 10.2 两层指纹、任务快照与缓存身份

L1 定义版本化、规范序列化的 `inference_identity_fingerprint`，供 endpoint resolver、任务快照、
readiness 握手和 generation/task lease 共用。它至少覆盖：

- `model_id`、immutable revision、GGUF SHA-256、catalog 与质量矩阵版本；
- `llama.cpp` release/build、runtime manifest 和经契约测试的 OpenAI 兼容 schema 版本；
- chat template/stop token 摘要、semantic profile 和已认证 operation 集合摘要；
- 上下文上限，以及显式发送的 temperature、top-p/top-k、seed、max tokens 等所有影响输出的采样参数；
- 已确认资源 profile 与并发槽。task 实际启用的 segment/final/code 等策略只进入 resolved operation policy
  和具体请求/cache，不进入可由多个任务共享的 generation identity。

随机 Unix socket path、短期 API key、PID 和绝对模型路径不进入稳定指纹。所有影响输出的服务端默认值必须在
DocRestore 侧钉死并显式发送；不能因升级 `llama-server` 后默认值变化而复用旧缓存。

当前 cache 只按 model、`api_base`、prompt 和 input 建键，无法区分同名模型的不同 GGUF/runtime/template。
L1 另以推理身份、具体 operation、prompt/template、输入/输出预算和版本化 context 生成稳定
`operation_fingerprint`；cache v2 key 再绑定即将发送的 canonical request body digest，覆盖具体 retry hint、
title/page/chunk、完整 messages、sampling 和 max tokens。旧 cache 不得被托管模式命中，可保留到独立清理
流程，不做猜测式迁移。

创建任务时保存推理身份指纹和版本化 resolved snapshot，不记录瞬时资源观测、内部 API key、endpoint、PID
或绝对路径。resume/retry 必须解析相同指纹；所需 revision、
runtime 或模板缺失时明确失败并要求用户决定重装还是创建新任务，不得自动使用“当前最新模型”改变历史输出。
每次请求租约还要绑定 service generation，模型停机切换期间不发新请求，避免快照身份与实际进程错配。

每种 segment/slide/gap/final/code operation 还必须用实际 generation 对即将发送的完整 chat body 做精确
token count，证明 `counted_prompt + reserved output + guard <= certified context per slot`。无法安全切分时失败或保留原文并
显式 warning，不能先发超 context 请求再把失败包装成已精修。

### 10.3 隐私与日志

- 托管调用只发送当前 Pipeline 已授权的段落到 generation 专属 Unix socket，不向 catalog/download 服务
  发送用户内容；
- 安装遥测默认不包含文件名、prompt、输出、目录、任务 ID 或用户模型内容；若未来加入遥测，必须另行设计同意门；
- 健康 smoke 使用仓库内固定合成输入，不读取用户任务；
- 日志只保留模型/operation 的非敏感标识、耗时、token 数、退出码和稳定错误；原始 prompt/response 默认不落日志；
- 模型下载/更新与云端任务分别取得可审计 egress 租约；网络型模型 operation 与已准入或
  在途 `local_only` 任务互斥，冲突时排队或返回稳定错误，不靠“用户大概不会同时点击”维持边界；
- `local_only` 负向验收按任务调用链证明其内容和请求未越过统一 egress chokepoint。若测试要求主机级
  “零外连”，必须在排除并发普通云任务和用户手动下载 operation 的独占测试窗口内声明该结论，不能把
  同机其他、可归因的联网动作误记为隐私违规，也不能用它掩盖目标任务真实出云。

## 11. 管理 API 与用户体验目标

### 11.1 管理面隔离

安装、导入、激活、更新、删除、启动和停止属于设备管理能力，不能直接暴露在 Android 使用的已配对 LAN
业务 API 上。目标部署应采用独立 loopback 管理面，由本机 Web UI 或 Windows Launcher 调用；只读、脱敏的
“本地精修是否可用”可以进入普通受鉴权状态 API。

即使管理面监听 loopback，也要使用当前设备 token/本机确认并校验真实 socket peer；不能信任客户端提供的
`X-Forwarded-For`。Windows 形态中，Launcher 管 WSL2/发行版生命周期，Linux runtime 继续管理
`llama-server`，避免形成两个进程 owner。

Linux 浏览器首次导航不能附带 Bearer，因此 L1 必须安装受信 desktop entry/helper：helper 经 0600 Unix
control socket 与 `SO_PEERCRED + device token` 换取短 TTL、单次 bootstrap code，使用 URL fragment 打开同源
bootstrap 页；页面 POST code 后换成 `HttpOnly; SameSite=Strict` session、清空 fragment，再用 session-bound
CSRF 调用 API。直接输入 URL 不得降级到 query token 或免鉴权。Windows/WSL2 则由 Launcher 控制通道发放
同类 code；两条路径都必须做无终端 E2E 和日志/历史 secret 扫描。

### 11.2 L1 API 摘要

以下是已冻结管理表面的摘要；精确路径、schema、幂等/取消、错误与 HTTP 映射见
[L1 详细设计 §11](managed-local-llm-design.md#11-管理-api-契约)：

| 动作 | 路径 | 返回重点 |
|---|---|---|
| 查询状态 | `GET /api/v1/local-llm/status` | 安装/服务/readiness、当前模型、资源 profile、最后错误 |
| 查询 catalog | `GET /api/v1/local-llm/catalog` | 仅返回完整质量门通过项，以及大小、许可、资源要求、安装状态 |
| 创建操作 | `POST /api/v1/local-llm/operations` | operation ID；install/verify/update/calibrate/delete，import 走独立上传入口 |
| 查询操作 | `GET /api/v1/local-llm/operations/{id}` | 阶段、已完成字节、总字节、速度、错误、可重试性 |
| 单 GGUF 匹配导入 | `POST /api/v1/local-llm/imports` + `PUT .../content` | 只匹配当前内置 catalog；一次性 upload attempt，断线用新 attempt 从零上传 |
| 确认校准 | `POST /api/v1/local-llm/calibrations/{id}/actions` | staged 结果的 confirm/invalidate；确认本身不启用 |
| 激活/清除模型 | `POST /api/v1/local-llm/selection` | switch/rollback/clear；预计停机、排空/停止/启动/smoke/回滚阶段 |
| 服务控制 | `POST /api/v1/local-llm/service-actions` | start/stop/restart/doctor 的有界状态 |

L1 使用 operation 轮询，不同时引入事件推送；普通 LAN router 不挂载 mutation route。当前代码尚未实现
这些路径，[API 文档](backend/api.md) 只将它们列为目标契约，不能据此调用生产服务。

### 11.3 用户旅程

本机“设置 → 本地 AI”至少展示：

- 未安装、下载中、校验中、可用、需修复，以及当前 release 内新 revision 可下载等真实状态；
- 每个合格模型的适用用途、质量报告、下载/落盘大小、预计内存和许可入口；未通过完整任务门的小模型不展示；
- 预检失败的具体资源与所需空间，不用“安装失败”吞掉根因；
- 只有用户点击后才运行的模型下载/更新，可取消/重试下载，以及复核、回滚和安全删除；catalog 本身不联网检查；
- 当前实际模型、CPU/GPU profile、服务健康、最近错误，以及用户手动发起的性能校准和一键 doctor；
- 切换模型前说明会暂停新的 LLM 任务并短暂停机；展示排空、停止旧模型、启动候选、smoke 和回滚进度；
- 机器无法安全运行任一合格本地模型时，普通任务建议用户显式配置云端 LLM 或关闭 refine；严格本地任务
  只提供关闭 refine/继续保持阻塞，不显示会破坏策略的云端动作；
- 严格本地 profile 的锁定说明，以及“不会自动转云”的显式承诺。

Android 只显示服务端返回的“可本地精修/当前质量档/不可用原因”，不显示模型路径、端口、下载源或管理按钮。

## 12. 分阶段路线与完成门

原 L1 35–55 人日及其派生累计区间已撤回：它把模型可行性、sandbox/cgroup、供应链、状态恢复、Pipeline、
校准、管理鉴权/UI 和发行资格压成了一个数字。新估算按 WBS 统计设计/API、实现、故障注入、文档和内部
验收，不含外部法务等待、模型下载带宽、Windows 认证硬件采购和应用商店审核；F0 与 L1-B 后必须用实证
再次重估，区间不是交付承诺。

L0 只是可随时停止的内部降险 spike，不能挤占个人移动图书馆 R0/R1 主线。L1 产品编码只有在 R0/R1
垂直闭环通过其既定门，或用户另行明确调整优先级后才能开始；本文不能凭路线存在自动改变项目顺序。
GitHub 上使用独立 `L1-START` gate 表达这个条件：它同时要求 `F0 PASS`，并要求 R1 垂直门通过，或者附有
用户明确重排优先级的可审计记录。F0 评测可以以 `FAIL` 留证结束，但 `L1-START` 不得因此关闭；默认的 R1
原生依赖只有在用户明确选择替代分支时才能同步移除。

### L0：内部托管 smoke（6–10 人日）

目标是把已验证的手工 spike 变成可重复的开发闭环，不作为用户发行功能。

范围：

- 固定一个经 SHA-256 验证的 0.5B smoke GGUF 和本地 `llama-server` 开发来源；
- 实现最小 manager：确定性 CPU 参数、sandbox/UDS 启停、健康/能力握手、完整进程组回收；
- 为开发配置提供 `managed_local` 解析，Pipeline 不再手填端口；
- 增加合成文档 E2E、可复现实验采集、并发 benchmark 和父进程退出/服务崩溃测试；
- 记录模型/runtime identity 和基础 status，不做下载 UI、发行打包或 GPU。

完成门：

- 新环境按文档准备 artifact 后，一条开发命令可完成启动、Pipeline 精修、停止和无孤儿检查；
- 断网运行通过，任务期间零外部连接；
- 固定合成事实 100% 保留，无截断；0.5B artifact 仅存在于开发 manifest，不进入用户 catalog；
- 证据包固定模型/runtime SHA、完整启动参数、输入或摘要、原始指标与 token 数；在至少 3 次独立 server
  启动上分开报告 preflight hash、spawn-to-ready 和 verified-start；启动前 hash 已读取模型，未受控 page cache
  不得标 cold-cache。16 线程/3 槽只作为该主机历史点，不成为通用 profile。

### F0：生产模型产品可行性门（8–15 人日）

F0 发生在 D0 corpus/token contract 之后、L1-A 之前，不是 L1-F 的收尾 benchmark：

- 选取 2–4 个现实生产候选，固定模型 revision、GGUF/conversion provenance、许可和 runtime build；
- 在至少一个目标 CPU/RAM 档跑全部 mandatory operation、短/长输入和 token 上下界；
- 对 semantic identity 跑完整语义 corpus，对候选 allocation 跑资源/延迟/并发与 sentinel/token-boundary 子集；
- 冻结原始输出/摘要、逐样本失败、RAM/cgroup peak/swap、preflight/spawn/verified-start、吞吐和许可证据。

只有存在一个 production 组合 `C`，使 `semantic_pass(C.identity)` 与
`allocation_pass(C.identity, C.allocation)` 同时成立，F0 才成功。allocation 必须绑定同一精确模型、runtime、
template、sampling、token budget 与 operation set 的 semantic identity；不得跨候选拼接证据。全部失败时
停止 L1-A，回到模型、token budget 或 CPU-only 产品承诺；不得用 0.5B smoke 或尚未跑完的候选占位。

### L1：Linux 可交付的一键本地 LLM（从当前基线粗估 90–155 人日）

目标是完成 Linux x86_64 CPU-first 产品闭环。该粗估包含 D0、L0、F0 与 L1-A–F；并行可缩短日历时间，
不能删掉集成人日。WSL2 不计入该区间，也不因 Linux 通过而自动兼容。

| WBS | 人日 | 独立交付物 |
|---|---:|---|
| D0 契约/fixture | 5–8 | schema、身份、token budget、内置 catalog、完整 corpus/阈值 |
| L0 runtime smoke | 6–10 | 固定 binary、sandbox/UDS、监督与 0.5B internal smoke |
| F0 模型门 | 8–15 | 同一 production 组合的 semantic identity + 绑定 allocation 产品证据 |
| L1-A 供应链 | 14–22 | 内置 catalog/blocklist、store/registry、事务与恢复 |
| L1-B service/platform | 18–30 | privileged cgroup bootstrap、FD handoff、generation/切换/回收 |
| L1-C Pipeline | 10–16 | 四模式、snapshot、lease、token-aware request、cache v2 |
| L1-D calibration | 8–14 | 有界 allocation、分段启动指标、确认/失效 |
| L1-E 管理产品 | 10–18 | desktop bootstrap/session、typed API、设置 UI |
| L1-F Linux 候选 | 12–20 | clean-root、再认证、长跑、安全演练、SBOM/NOTICE |

范围：

- 把固定 `llama-server` 和依赖纳入不可变 prefix、manifest、inventory、SBOM 和 verify-install；
- 建立随 release 内置、只含完整质量门通过项的 model catalog/blocklist/许可展示，以及用户触发的在线
  下载/更新、单 GGUF 匹配导入、全量摘要与无覆盖原子提交；
- 完成 registry、operation 恢复、模型选择、更新/回滚/删除和故障诊断；
- 扩展 runtime settings/readiness，接入加固后的 `ProcessSupervisor` 启动和结构化脱敏日志；
- 落地 managed/external/cloud/`no_refine` 配置迁移、两层指纹/cache v2、任务身份快照和 `local_only` 准入；
- 实现用户触发的本机性能校准、结果确认/失效语义，以及显式停机切换与失败回滚；
- 实现 loopback 管理 API、Linux desktop bootstrap/session 和桌面 Web UI，不向 LAN 暴露 mutation；
- 只把 F0 已通过候选在最终 runtime/build 上再认证后发布到 catalog，不把“寻找第一个可用模型”拖到 L1-F；
- 覆盖损坏下载、磁盘满、socket 冲突/权限错误、kill、重启、旧 revision resume 和连续任务资源泄漏测试。

完成门：

- 从干净已安装 runtime 出发，普通用户无需终端即可显式下载、校准、启用、处理、重启、更新和卸载模型；
- install 后断网可用，完整摘要和许可身份可审计；坏 artifact 永远不能进入 `ready`；
- 选择本地精修的 `lab_report`/`local_only` 在模型缺失、启动失败或不满足资源门时于 OCR 前失败，零云端
  回退；用户另行显式创建的 `no_refine` 任务只产出带标记的本地草稿；
- 用户 catalog 中每个模型都有通过第 13 节的 semantic 认证和至少一个 allocation 认证；0.5B 只保留在
  internal doctor/smoke manifest；
- Linux clean-root 验收通过；对外发行仍需独立完成 C0，内部通过不等于可向客户分发。

### W0：WSL2 sandbox/bootstrap 技术门（5–10 人日，不是产品交付）

W0 可在 L0 后与 Linux 路径并行，但必须使用真实目标 `.wsl` rootfs，而不是普通 Linux 宿主代测：

- 选定 root-owned systemd unit 或同等 privileged bootstrap，证明 UID 1000 runtime-host 只使用已委派的
  cpu/memory/pids subtree；覆盖冷启动、`wsl --terminate`、升级和卸载恢复；
- 实测 `clone3(CLONE_INTO_CGROUP)`/等价原子 placement、`memory.peak`/swap accounting、populated=0；
- 实测 user/mount/PID/IPC/network namespace、seccomp、最小 `/proc`、只读 FD-to-model mount 和 UDS；
- 实测 Launcher 控制通道、bootstrap session、Host/Origin/CSRF 与无孤儿退出。

W0 失败不阻止 Linux L1，但 WSL2 必须保持 `LOCAL_LLM_PLATFORM_SANDBOX_UNSUPPORTED`。W0 通过只允许把
WSL 集成加入后续 WBS；Windows 普通用户产品仍须 L3 Installer/Launcher/C0。

### L2：硬件适配、远程目录安全与长期维护（增量需在 L1 后重估）

目标是扩展性能档和运维可靠性，而不破坏 L1 的 CPU 退路。

范围：

- OCR/LLM 统一 CPU、RAM、GPU/显存资源协调器；
- 经认证硬件上的 GPU offload、驱逐、冷启动和 OOM 恢复矩阵；
- 多个合格模型档，以及基于独立 ADR/TUF 的远程 catalog、即时撤销、root rotation、用户手动检查 metadata
  和跨 release 签名离线 catalog/license/model bundle；模型下载/激活仍需用户确认；
- 8 小时以上长跑、混合 OCR/LLM 压力、崩溃循环抑制、磁盘配额和日志轮换；
- 不同 CPU 指令集、低内存和受限磁盘的兼容 profile 与可解释不可用；不得为覆盖低配机器把未通过质量门的
  小模型加入用户 catalog。

完成门：

- GPU 模式不会与 OCR 形成不可控显存争用；故障可回到已验证 CPU profile 或明确失败；
- 每个认证 profile 都有准确的吞吐、PSS/USS/cgroup memory peak/显存和质量报告；
- 更新中断、断电等价恢复、旧版本回滚和离线包路径通过故障注入。

### L3：Windows 产品集成与发行（W0 与 Linux L1 后重新估算）

当前尚未实现的 Windows Installer/Launcher/WSL2 产品层不能继续沿用原 90–130+ 累计区间。W0 只消除
sandbox/bootstrap 架构不确定性；待 Windows 基础设施实际状态和 Linux L1 接口稳定后，再按增量集成、真实
硬件认证、生命周期与发行门建立单独 WBS。

范围：

- Launcher 调用 WSL 内 loopback 管理面，展示安装、下载、状态、修复和退出进度；
- 模型写入受管 WSL data/models root，不复制到 Windows 临时目录或应用安装目录；
- Installer/update/uninstall 保留用户模型的默认策略、显式清理选项和回滚；
- 完成 Windows 认证机型、休眠/唤醒、WSL shutdown、GPU 转发和孤儿回收测试；
- 完成 binary/model/依赖许可、SBOM、签名、真实安装包和 C0 发行复核；
- Android 只消费配对主服务的状态和任务能力，不管理 LLM 生命周期。

完成门：

- Windows 普通用户从安装到本地精修不进入 WSL 终端；退出/升级/卸载不遗留受管进程；
- 认证 CPU/GPU 档与错误提示和实际能力一致；
- C0 的 EULA、第三方/模型审计、SBOM、签名和真实安装包门全部完成后，才允许对外宣称可发行。

## 13. 验收矩阵

### 13.1 功能与恢复

- 干净安装、断点续传、取消/重试、单 GGUF 匹配导入、激活、切换、复核、回滚和删除均有 E2E；
- 模型部分下载、错误长度、错误摘要、截断 GGUF、不可写磁盘和磁盘满均失败关闭；
- server 启动超时、socket 冲突/权限错误、握手模型不符、运行中崩溃和连续崩溃进入稳定、可恢复状态；
- API/host 非正常退出后没有孤儿进程；重启不会把陈旧 PID 或 operation 标为 ready；
- 切换 E2E 证明新任务被阻止、在途调用有界排空、旧进程完全停止后才启动候选，且从未出现双模型进程；
  候选失败时旧 revision 可恢复并保留原选择；
- 校准期间阻止所有新 processing task 并排空当前任务，只运行单一模型进程；完成、取消、崩溃后都恢复原 profile，且不会触发
  下载或泄露用户内容；
- profile 切换后，Pipeline 准入 limiter、service generation 和 server 槽数保持一致；压力测试中在途请求
  不超过已确认预算，不复用启动时遗留的旧 semaphore；
- managed task 的 resume/retry 只接受相同 `inference_identity_fingerprint`；存量 BYO/cloud task 按详细设计
  的原始 JSON + 历史 schema 矩阵生成 legacy snapshot digest，不可重建时稳定失败。两者都不得命中 cache v1
  或其他 revision 的结果。

### 13.2 隐私与安全

- `llama-server` 只暴露 sandbox 内 generation 专属 Unix socket，宿主 TCP/LAN 均不能直连；
- 实际 argv/env 验收显式固定认证、监听和能力关闭项；Web UI、通配 CORS、slot 持久化、远程加载和任务
  参数注入均有负向测试；
- paired Android token 不能调用安装、更新、删除或服务控制 API；
- 任务请求不能覆盖托管 endpoint、binary、模型路径或启动参数；
- 下载重定向、代理、来源 host、symlink/path traversal、恶意单文件导入和伪 bundle 均有负向测试；
- 启动/readiness/doctor 不会隐式下载；L1 没有远程 catalog route，只有本机用户创建的 install/update
  operation 能取得模型 artifact 来源 egress；
- 网络型模型 operation 与 `local_only` 准入互斥；`local_only` 任务在模型安装完成后断开外网仍成功，并
  通过 egress chokepoint 证明其内容和调用没有离开本机；
- 日志、registry、任务快照和错误响应不包含 prompt、原始输出、API key 或本机任意路径。

### 13.3 质量与性能

用户 catalog 中的每个 semantic identity 都需在版本化语料集上满足完整公开任务矩阵；不提供“只支持部分
refine 操作”的用户可见小模型。每个 allocation tuple 另通过资源/延迟/并发与 sentinel/token-boundary 子集，
不把完整 corpus 乘以 tuple 数；allocation 造成语义差异时必须触发完整再认证。语义矩阵至少覆盖当前启用的
segment refine、slide refine、gap fill、final refine、代码 refine/rewrite/repair/audit、retry-hint 以及各
profile 的提示词变化，并满足：

- 数值、单位、样品 ID、标题层级和来源页标识 100% 保留；不得新增无来源事实；
- 截断检测、GAP 和 code fence/表格/列表结构完整性不低于现有云端/程序化基线；
- 重复消除、跨页衔接和 Markdown 修复达到单独冻结的阈值，不能只报告“请求成功”；
- 数值、单位、样品 ID、页标识等保护字段在每次实际输出上接受程序化校验；校验失败时保留原文和明确
  warning，不让模型输出静默越过测试语料之外的事实门；
- 分别报告 preflight 完整 hash、spawn-to-ready、端到端 verified-start、首 token、整段、final refine、单槽
  与认证/推荐并发（推荐为 3 时才测 3 槽）吞吐、PSS/USS/cgroup memory peak、swap 和失败率；mmap 场景不以
  RSS 充当独占内存；产品内 hash 后加载不得标 cold-cache；
- 50 个连续合成/脱敏任务后，进程数、FD、PSS/USS、磁盘临时文件和 registry 状态无无界增长。

阈值、语料版本、候选模型和“机器可胜任”的最低延迟/RAM 安全线必须在 L1 benchmark 设计中冻结。每台
实际机器的生产 profile 还须由用户手动发起校准，在至少 3 次独立启动上记录冷/暖数据并确认推荐结果。
本文的 0.5B spike 数字只作为内部诊断性能起点，不构成生产质量或通用性能验收线。

### 13.4 供应链与平台

- binary、共享库、模型、内置 catalog/blocklist、许可文本、构建参数和来源均可追溯到不可变身份；
- L1 catalog/update metadata 不联网；模型只在用户确认后下载，无后台自动更新路径；L2 若启用远程
  metadata，必须由 TUF ADR 和用户手动检查门覆盖；
- `verify-install` 能离线复核 runtime，模型 doctor 能重新读取完整 artifact 复核摘要；
- runtime 不依赖源码 checkout、用户 HOME、Conda 激活、系统 Ollama 或任务时动态安装；
- Linux clean-root 先通过；WSL2 先过 W0，Windows 只有在 Launcher/Installer 与真实 WSL/硬件矩阵通过后才
  进入支持声明；
- 外部发行前完成商业边界要求的模型再分发结论，不能只依据模型页面上的宽松许可证名称。

## 14. 已确认决策与条件门

| 决策 | 已确认结论 |
|---|---|
| D1 用户模型目录 | 只展示通过当前完整任务质量矩阵的模型；太小或未通过项不进入普通 catalog，0.5B 仅内部 smoke |
| D2 模型下载/更新 | 模型只由用户显式下载、更新或单 GGUF 匹配导入；不得后台自动下载、更新或激活 |
| D3 性能分配 | 用户在实际机器上手动发起合成 benchmark；系统联合测试参数并推荐，用户确认后保存 profile |
| D4 模型切换 | 明确停机切换：阻止新任务、排空、停旧、启新、smoke、提交；失败重启旧版本，禁止双模型并行 |
| D5 GPU 阶段 | L1 CPU-first；GPU 放到 L2 统一 OCR/LLM 资源协调之后 |
| D6 版本保留 | L1 更新后保留全部已安装 revision，不按配额、磁盘水位或保留数量自动淘汰；仅用户显式删除可回收空间，自动 retention/quota 留到 L2 |
| D7 管理入口 | Linux desktop entry 用 UDS/bootstrap code 换 HttpOnly session；Windows 后续由 Launcher 调用；Android 仅消费只读脱敏状态 |
| D8 硬件不足 | 不降低模型质量门；普通任务建议用户显式选云端或 `no_refine`，严格本地只允许 `no_refine` 或阻塞 |
| D9 身份与缓存 | 推理身份与 operation 指纹分层；任务/readiness/租约用前者，cache v2 再绑定后者与输入 |
| D10 进程安全 | 固定并加固 `llama-server` argv/env 与 OpenAI 子集；强制 privileged cgroup bootstrap、同 FD hash→mount、无网络最小 sandbox |
| D11 出网证明 | 模型网络 operation 与 `local_only` 互斥；按统一 egress chokepoint 证明任务内容不出本机 |
| D12 排期顺序 | L0 不挤占移动 R0/R1；独立 `L1-START` 仅在 F0 PASS，且移动垂直门通过或用户明确重排后关闭；撤回 35–55 人日，按 90–155 人日首版 WBS 在 F0/L1-B 后重估 |
| D13 catalog 安全边界 | L1 只用 release 内置 catalog/blocklist/license；远程目录/撤销/完整离线 bundle 移到 L2，并须独立 TUF ADR |
| D14 前置实证门 | F0 必须有同一现实 semantic identity + 绑定 allocation 组合通过；再经 `L1-START` 才进 L1-A；W0 未通过不得宣称 WSL2 兼容 |

上述产品与架构取舍不再作为 L1 待确认项，管理 API/schema、cache、错误、状态、校准边界和 WBS 已进入
[L1 详细设计](managed-local-llm-design.md)。L1-A 编码前先过 F0 与 `L1-START`；发行前还需精确 binary/argv、内置 catalog
manifest、模型许可、token budget、质量/性能阈值、Linux sandbox/bootstrap 与 C0 证据。WSL 支持另受 W0
阻断，不得用暂定默认替代。

## 15. 主要风险与控制

| 风险 | 控制 |
|---|---|
| 平台建完才发现生产模型不可用 | F0 前置评估 2–4 个现实候选；同一 semantic identity + 绑定 allocation 通过后再过 `L1-START` 才进入 L1-A |
| 小模型请求成功但破坏文档 | 未通过完整矩阵就不进入用户 catalog；内容级语料门与运行时保护字段校验 |
| CPU 超配导致吞吐反降 | 用户触发的联合参数实测；至少 3 次独立启动；不把 16 线程/3 槽泛化到其他主机 |
| 不完整下载被误判成功 | 完整重读 SHA-256、精确长度、GGUF 校验、fsync 和无覆盖原子提交 |
| hash 后按路径重开加载了不同文件 | 同一只读 FD 完整 hash、前后 stat，再 fd-based 只读挂载给 sandbox；无法证明则 unsupported |
| 完整 hash 污染冷启动指标 | 分拆 preflight/spawn/verified-start；page cache 未受控时不标 cold-cache |
| 托管端点被用户请求改写 | endpoint resolver 内部注入；managed/external 配置类型分离 |
| 本地模型不可用时泄露到云 | `local_only` 准入失败关闭；负向网络测试；禁止自动 provider fallback |
| GPU 与 OCR 抢显存 | L1 CPU-first；L2 统一资源协调后才开放 GPU |
| 进程/socket 泄漏 | 单一 owner、进程组监督、能力握手、有界退出和孤儿扫描 |
| WSL 无 cgroup 委派却误称 sandbox 完整 | W0 实机验证 root-owned bootstrap/systemd 等价路径与 controller/namespace/seccomp；失败不进支持矩阵 |
| 浏览器首屏无法携带 Bearer | Linux desktop helper 经 0600 UDS 发单次 code，换 HttpOnly session；Host/Origin/CSRF 与 secret 扫描 E2E |
| 模型更新破坏 resume/cache | 稳定推理指纹和 cache v2；任务固定 revision；停机切换并保留上一版本 |
| 切换时身份与实际进程错配 | service generation 租约；切换期间阻止请求；停旧后启新，失败重启旧版本 |
| 模型下载与严格本地任务并发出网 | 用户 install/update operation 与 `local_only` 准入/运行互斥；L1 catalog 不联网 |
| 许可证允许使用但不允许分发 | 每个 artifact 独立审计；C0 未完成只允许 internal artifact |
| Windows/Linux 形成双控制面 | Launcher 只编排 WSL/调用管理面；Linux runtime 是 LLM 进程唯一 owner |

## 16. 明确不做

- 不把 Ollama 安装器或任意第三方 daemon 当作 DocRestore 首版托管 runtime；
- 不在 FastAPI 进程内直接加载模型，也不在任务开始时 `pip install`、编译或下载缺失依赖；
- L1 不在线检查 catalog，也不后台下载/更新模型；不在未获用户确认时运行本机性能校准；
- 不把单 GGUF 匹配导入描述成可跨 release 的完整离线 bundle；
- 不为低配机器向用户展示未通过完整任务质量门的小模型；用户 catalog 可以为空；
- 不允许手机直接连接 `llama-server`，不在 Android 设备部署 GGUF；
- 不在 L1 支持多租户配额、远程集群调度、模型训练/微调或用户上传任意可执行模型插件；
- 不把“本机运行”自动等同于“全链零外流”；系统相册云同步与 `lab_report` 冲突仍受产品 Q6 安全门约束；
- 不因本地模型质量不足而静默改用云端，也不把回退原文包装成已完成精修；
- 不在没有 C0 证据时对外发布 binary/model 包或宣称 Windows 一键安装已经完成。

## 17. 上游参考

- [llama.cpp 项目与运行方式](https://github.com/ggml-org/llama.cpp)
- [llama-server 官方文档](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
- [llama.cpp MIT License](https://github.com/ggml-org/llama.cpp/blob/master/LICENSE)
- [Linux kernel cgroup v2 文档](https://docs.kernel.org/admin-guide/cgroup-v2.html)
- [Microsoft WSL systemd 文档](https://learn.microsoft.com/windows/wsl/systemd)
- [The Update Framework 规范](https://github.com/theupdateframework/specification/blob/master/tuf-spec.md)
- [Qwen2.5-0.5B-Instruct GGUF 文件](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/tree/main)
- [Qwen2.5-0.5B-Instruct License](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/blob/main/LICENSE)

这些链接只用于上游能力和本次 spike 的来源追溯；DocRestore 的最终支持模型、构建物、摘要、许可和再分发
结论必须由版本化 catalog、SBOM 与商业审计固定，不能跟随上游可变页面自动变化。
