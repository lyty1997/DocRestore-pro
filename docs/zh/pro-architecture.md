<!--
Copyright 2026 @lyty1997

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

# DocRestore Pro 版架构草案

> 状态：**已确认（2026-07-11，决策记录见 §11），可立项拆解**（按 issue-workflow 规范逐子 issue 推进，P0 先行）。
> 前置阅读：[pro-blockers-review.md](pro-blockers-review.md)（现状阻碍点评审，本文编号 W-*/M-*/S-*/O-* 均引用该报告）。

## 1. 背景与目标

公版（当前 `dev`）是完整的单机全栈文档还原工具。Pro 版在其上叠加四大能力：

| # | 能力 | 一句话目标 |
|---|---|---|
| G1 | Windows 部署 | Windows 本地跑通 Linux 上全部现有功能，支持各种硬件规格，自检测智能配置性能 |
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
| 存储 | 本地 FS | 本地 FS | 本地 FS | S3/MinIO |
| 持久化 | SQLite | SQLite | SQLite | PostgreSQL |
| 任务执行 | API 进程内 | API 进程内 | API 进程内 | 队列 + worker 池 |
| 进度推送 | 进程内 WS | 进程内 WS | 进程内 WS | Redis pub/sub → WS |
| OCR 推理 | 本机 GPU（vl/basic） | 本机 basic，VL 走远程/WSL2 | 本机 GPU | GPU 节点池 |
| 鉴权 | device token | device token | device token + 配对 QR + TLS | 租户 API key |
| 进程管理 | POSIX（killpg 等四层兜底） | Windows Job Object | 按宿主平台 | 容器编排托管 |
| 多租户 | 无（单用户） | 无 | 无 | tenant_id 贯穿 |
| 桌面语义端点（/filesystem 等） | 开 | 开 | 开 | **禁用** |

形态由启动配置决定（如 `DOCRESTORE_DEPLOYMENT=desktop|server|saas`），装配层据此选择抽象实现；core 不感知形态。

## 5. G1：Windows 支持设计

### 5.1 ProcessSupervisor 抽象（解 W-1）

现状进程管理逻辑集中在 `ocr/engine_manager.py`（ppocr-server 进程组）与 `ocr/base.py` + 两个引擎子类（worker 进程），切点收敛、适合抽接口：

```python
class ProcessSupervisor(Protocol):
    async def spawn(self, argv, *, env, stdio) -> SupervisedProcess: ...
    async def terminate_tree(self, proc, *, grace_seconds: float) -> None: ...
    def track_for_emergency_cleanup(self, proc) -> None: ...   # atexit/信号兜底
    def scan_stale(self, patterns: list[str]) -> list[StaleProc]: ...  # 启动扫描
```

| 能力 | POSIX 实现（现有逻辑收口） | Windows 实现（新增） |
|---|---|---|
| 进程树整体终止 | `start_new_session` + `killpg`（TERM→grace→KILL） | **Job Object**：子进程挂入 job，`TerminateJobObject` 一击全灭 |
| 父死子亡兜底 | `prctl(PR_SET_PDEATHSIG, SIGKILL)` | Job Object `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`（父进程句柄关闭即全杀，天然覆盖 kill -9 场景） |
| 终端断开兜底 | SIGHUP handler | 不适用（Windows 无 SIGHUP；控制台关闭事件由 Job Object 兜底） |
| 残留扫描 | 遍历 `/proc` 匹配 cmdline | `psutil.process_iter` 匹配 cmdline（跨平台库，Linux 侧也可顺势统一） |

实现要点：
- Windows 侧依赖 `pywin32`（或 ctypes 直调 kernel32），作为 `sys.platform == "win32"` 条件依赖。
- `engine_manager.py` 模块级四层兜底函数（`_kill_pgid_sync`/`_prctl_set_pdeathsig`/`_sighup_handler`/`cleanup_stale_ppocr_servers`）全部收进 POSIX 实现类，模块只依赖接口——这是 P0 的回归验收点：**Linux 行为逐字节不变**。
- `asyncio` 子进程在 Windows 用 Proactor 事件循环（Python 3.8+ 默认），stdio PIPE 协议不变。

### 5.2 启动与安装（解 W-3 / W-4）

- 新增跨平台启动器 `scripts/start.py`：argparse 模式（backend/frontend/all）、uvicorn 编程式启动、前端 dev server 子进程经 ProcessSupervisor 托管；`start.sh` 保留为 Linux 兼容入口（内部转调或并存过渡）。
- conda 探测修复：`conda run -n <env> which python` → `conda run -n <env> python -c "import sys;print(sys.executable)"`（`api/app.py:82`，同时提升 Linux 侧可靠性）。
- 安装：`setup_backend.ps1` + `setup_paddle_ocr.ps1`（basic/client 部分）；conda Windows 版成熟，脚本逻辑与 bash 版一一对应。DeepSeek 安装脚本不移植（见 5.3）。
- 数据目录显式化：`db_path` 与工作根默认落 `%LOCALAPPDATA%\docrestore`（POSIX 落 `~/.local/share/docrestore`），替代相对路径 `data/` 与 `tempfile` 语义（W 需增强项）。

### 5.3 OCR 能力档位策略（解 W-2）

vLLM 无 Windows 原生支持是**上游硬约束，不移植、只绕行**。但绕行不等于只剩降级——Windows 上的加速选型分两层：**保底三档**（现有能力，零验证风险）与**原生加速候选**（P1 先跑选型 spike 再定型，用户已确认要求探索原生加速而非接受降级，见 §11 Q3）。

**保底三档**（接入现有 `hardware_profile.py` 的 auto 决策链）：

| 档位 | 内容 | 能力 |
|---|---|---|
| ① 原生 basic | PP-OCRv5（paddlepaddle Windows 版，CPU/GPU 均可） | 代码模式**完整**（本就用 basic）；文档/PPT 模式**降级**（无 VL 版面识别，精度下降，任务 warnings 透出降级原因——复用 #96 机制） |
| ② 远程 VL | `paddle_server_url` 指向 Linux 机器 / WSL2 里的 ppocr-server（**现有能力**，`setup_paddle_ocr.sh --client-only` 已支持异机部署） | 全功能，需一台 Linux GPU 机或本机 WSL2 |
| ③ WSL2 全栈 | 整个后端跑 WSL2，Windows 只跑浏览器 | 全功能，文档化部署路径，不改代码 |

**Windows 原生加速候选**（P1.0 选型 spike 逐项实测，按优先级）：

| 候选 | 原理 | 硬件覆盖 | 状态与风险 |
|---|---|---|---|
| A. VL paddle 原生推理 | 不经 vllm server，paddle inference 直跑 VL-0.9B——代码里已有"退回 worker 内本地推理"分支雏形（`engine_manager.py:510` 降级路径），paddlepaddle-gpu 官方支持 Windows CUDA | NVIDIA | **首选**。无 continuous batching 吞吐低于 vLLM，但单用户桌面场景大概率够用；需实测 Windows 上 VL 算子完整性与单页耗时 |
| B. llama.cpp GGUF 跑 VL-0.9B | 社区已有 PaddleOCR-VL 的 GGUF 转换与 llama.cpp 支持（以 spike 实测为准）；CUDA / **Vulkan** / CPU 三后端 | NVIDIA + **AMD/Intel（Vulkan）**——最契合"支持各种硬件规格" | 需验证量化后版面识别精度与 grounding 输出完整性；worker 协议需加 llama.cpp 适配 |
| C. DeepSeek-OCR-2 transformers 原生 worker | 绕开 vLLM，torch Windows CUDA + transformers 直跑 | NVIDIA ≥16G 显存 | flash-attn 在 Windows 构建困难，需关闭（更慢）；仅作高显存机备选 |
| D. ONNX Runtime DirectML / OpenVINO | PP-OCRv5 det/rec 模型经 Paddle2ONNX 转 ONNX（RapidOCR 有成熟先例） | **任意 DX12 GPU（AMD/Intel/NVIDIA）**、Intel iGPU/NPU | 只加速 basic 管线，不解决 VL；给无 N 卡机器的①档提速，独立推进不阻塞主线 |

- **P1.0 选型 spike**（P1 的首个子 issue）：Windows 实机按 A→B 顺序验证两条硬标准——单页耗时 ≤ 可接受阈值、输出与 Linux VL 结果逐字段对齐（含版面块与 grounding）。任一候选通过即定为 Windows 原生 VL 档；全不通过才落回保底①+②组合。D 作为 basic 档增强独立立项。
- auto profile 在 Windows 上的落点：NVIDIA GPU → 原生 VL 档（spike 定型后）或①(GPU)；无 NVIDIA 但有 DX12 GPU → D 加速的①；纯 CPU → ①(CPU)。`gpu_detect.py` 的 pynvml/nvidia-smi 双路径 Windows 原生可用，无需改造；非 NVIDIA 卡探测（DXGI/OpenVINO 设备枚举）随 D 落地。
- **不埋雷**：任何 VL→basic 降级必须走 `degraded_reason` + 任务 warnings 显式透出（机制已有），绝不静默。

### 5.4 硬件自检测智能配置扩展

现有 `auto` 档位（GPU 显存/算力 → gpu_server/gpu_balanced/gpu_low/cpu 自动调参）保留为核心。Pro 版扩展：
- 探测维度补 **系统内存、磁盘可用量、CPU 型号/核数**，启动时输出一份"体检报告"（新增 `GET /system/profile`），前端设置页可视化展示落档理由（`ocr_acceleration_reason` 已有，补齐展示面）。
- LLM 并发（`max_concurrent_requests`）、OCR batch、上传大小限制按内存档位联动建议值。
- 探测失败 fail-safe 到 cpu 档并 warning（现有行为，保持）。

### 5.5 验收口径

- Windows 11 实机跑通：安装 → 启动 → 上传 → 三模式任务 → 导出（docx/xlsx/pptx；PDF 视 GTK 依赖 fail-closed 可接受）→ 关闭无孤儿进程（任务管理器验证 + 强杀后端后 GPU 进程被 Job Object 带走）。"无 GPU 机"验收项用同一台禁用 CUDA 或虚拟机覆盖。
- CI 增加 `windows-latest` job：单测全量（POSIX-only 用例平台标记 skip）+ mypy/ruff。
- 现有 Linux CI 全绿不回归。

### 5.6 开发环境与验证策略（已确认 2026-07-11）

Windows 支持的开发**不整体迁移到 Windows 环境**，按三层分工：

| 层 | 覆盖内容 | 环境 |
|---|---|---|
| Linux 主开发 | 全部代码编写（含 Windows 分支代码，配 `sys.platform` 守卫与平台标记单测）、P0.3 POSIX 实现、启动器/conda 探测/数据目录主体逻辑、mypy/ruff/全量门禁 | 现有 Linux 工作机，工具链不动 |
| Windows CI（windows-latest） | 单测全量（POSIX 用例平台标记 skip）、Job Object 哑子进程树行为验证（spawn → 强杀 → 无孤儿，无需 GPU）、启动器冒烟——无 GPU 可覆盖的全部验证 | GitHub Actions，随 push 自动跑 |
| Windows 实机（仅两个节点） | ① P1.0 加速选型 spike（#12）：paddle 原生 VL / llama.cpp 的速度与精度必须实卡；② P1 最终验收（§5.5）：端到端安装 → 三模式 → 导出 → 强杀无孤儿 | Windows 11 + NVIDIA 独显；无实机时租云 GPU Windows（AWS g4dn / Azure NV 系列）短时验证 |

- 实机验证方式：靶机装 OpenSSH Server，从 Linux 侧 SSH / VS Code Remote 执行验证命令，不切换主工作环境；spike 阶段到真机前看一次端到端体验即可。
- 排期含义：#9（Storage）→ #11（ProcessSupervisor POSIX 侧）**不等 Windows 机器即可开工**；实机需求只锁定在 #12 与 P1 收尾两个时点，届时无实机则按云 GPU 方案执行、不阻塞排期。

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
- 接口：`put/get/open_stream/list/delete/presign_upload/presign_download`，key 形如 `{tenant}/{task}/{kind}/{name}`。
- 本地实现 = 现行为封装（路径不变，回归验收）；S3 实现 P3 交付。
- DB 从存"本地绝对路径"改为存 storage key；`FileResponse` 直读盘的端点（assets/download/source-images）改为经 Storage 流式读或 302 预签名 URL。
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

```
P0 平台抽象双柱 ──┬── P1 Windows 单机（依赖 ProcessSupervisor）
（Storage +       ├── P2 移动配对 + App MVP（依赖 TLS/QR，不依赖 P1/P3）
 ProcessSupervisor）├── P2.5 开放 API 自部署版（webhook + /convert + schema 版本，不依赖 P3）
                  └── P3 队列化 + Repository（依赖 Storage）── P4 SaaS 多租户 + 计量计费 + 门户
```

| 阶段 | 内容 | 关键验收 | 量级 |
|---|---|---|---|
| P0 | Storage + ProcessSupervisor 接口化，行为不变 | 全量回归绿（1700+ 用例）；Linux 行为零变化 | 中 |
| P1 | Windows：**P1.0 加速选型 spike** + 启动器/安装脚本/Job Object/OCR 档位/数据目录/Windows CI | §5.5 + spike 实测报告 | 中 |
| P2 | 移动：TLS + 配对 QR + RN App MVP | §6.5 | 大（App 从零） |
| P2.5 | 开放 API：webhook + /convert + schema_version + 多 token | 外部系统集成 e2e demo（mock 知识库收 webhook） | 小 |
| P3 | 队列化 + PostgreSQL + Redis + S3 实现 + EventBus | §7.3 压测 | 大 |
| P4 | 多租户 + API key + 配额计量 + **计费网关** + 桌面端点禁用 + 运维面 | 多租户隔离测试 + 计量计费对账 | 大 |

P1/P2/P2.5 三条线在 P0 之后可按优先级任意排序或穿插；P3→P4 严格串行。每阶段立项时按 issue-workflow 规范拆子 issue、先对齐 API 签名、mock 自测拿证据再联调。

## 10. 工程度自评

- **刚刚好**：P0 只切两个接口，且切点都在现有代码的天然收敛处（进程管理集中在 engine_manager/base，文件读写集中在 renderer/exporters/routes 的少数入口）；core 零改动；抽象数量刻意压到最少（Repository/TaskQueue/EventBus 推迟到用得上的 P3）。
- **过度工程风险与规避**：① 不上 K8s/微服务化 core——SaaS 初期 docker-compose 三件套（PG/Redis/MinIO）+ 裸 worker 进程即可撑目标并发，编排升级留到有真实规模数据后；② 不做设备管理/推送服务/mDNS——单用户自部署场景二维码闭环足够；③ 不移植 vLLM 到 Windows——用部署形态绕过上游硬约束。
- **欠工程风险与规避**：① Windows 若只给 WSL2 文档路径则"支持各种硬件规格"落空——必须交付原生 basic 档位（§5.3 ①）；② SaaS 若跳过 Storage 抽象直接堆机器，本地路径语义会在多机下炸成事故——P0 前置不可省；③ 移动端跳过 TLS 直接上架会被 iOS ATS 卡住——P2 内置自签 + pinning 不可砍。

## 11. 决策记录（2026-07-11 用户确认）

| # | 问题 | 决策 |
|---|---|---|
| Q1 | 移动 App 技术栈 | **React Native + Expo**（接受推荐） |
| Q2 | SaaS 规模与节奏 | **本机 docker-compose 自测先行**，后期迁更高算力云服务；架构按云就绪设计（§7.2 演进节奏） |
| Q3 | Windows 加速 | **不接受只有 basic 降级**——扩充原生加速候选矩阵（§5.3：VL paddle 原生推理为首选，llama.cpp/Vulkan 次之，DirectML/OpenVINO 增强 basic 档），P1.0 选型 spike 定型 |
| Q4 | 开放 API 计费 | **含计费**：计量事件 + 计费网关入 P4（§8.4） |
| Q5 | 仓库策略 | **本仓库（DocRestore-pro）即私有 Pro 版**；公版在另一仓库作 upstream，按 feature 粒度同步 |

## 12. 相关文档

- [阻碍点评审报告](pro-blockers-review.md)
- [现有系统架构](architecture.md)
- [部署指南](deployment.md)
- [结构化 JSON 导出](json-export.md)
