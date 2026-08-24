<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# Pro 版能力阻碍点评审（现状 → 四大目标）

> 评审对象：当前 `dev` 分支全量代码与文档。
> 评审目标：找出阻碍以下四大 Pro 能力的 block 点，供 [pro-architecture.md](pro-architecture.md) 架构草案立项。
>
> 1. **Windows 部署**：本地跑通、对齐 Linux 全功能、硬件自检测智能配置
> 2. **移动 App**（Android/iOS）：配对连接自部署服务、实时拍照、远程处理、移动端渲染
> 3. **SaaS 服务**：7×24 高并发稳定运行
> 4. **开放接口**：对接知识库、图书馆系统等外部系统
>
> 本文保留立项时的阻碍证据和备选路线。Windows 首发路线现已确定为“Windows 外壳 + 托管 WSL2
> 运行时”；当前产品边界和验收条件以
> [windows-wsl2-product-architecture.md](windows-wsl2-product-architecture.md) 为准。
>
> **2026-08-24 状态补充**：个人移动图书馆转型把移动目标从“远程操作现有任务”提升为“系统相册与
> 本地待传队列双路 + 持久捕获/暂存 + 结束后出文 + 显式知识库准入”。因此本文“移动改造最小、只缺
> 配对与 TLS”的结论只保留为历史评审
> 证据，不再作为实现范围；当前事实源见
> [personal-library-product.md](personal-library-product.md) 与更新后的
> [pro-architecture.md](pro-architecture.md)。
>
> **2026-08-24 局域网范围补充**：R0/R1 只实现手机与本地服务处于同一局域网时的发现、配对和加密
> 同步；不做公网发现、NAT 穿透、路由器自动端口映射或中继。本文旧段落中的“远程处理”、长期 token
> 入码和
> mDNS 后移均为历史候选，不是当前实现契约。DocRestore 不运营中继；未来异地访问仅提供用户自管
> VPN、公网网关或自建中继的接入/部署工具，见 [移动连接设计](mobile-connectivity.md)。
>
> **2026-08-24 平台范围补充**：R0/R1 只实现 Android。本文标题和历史证据中的 Android/iOS 双端目标
> 不再是当前排期；HarmonyOS 仅在后续需求成立后另立技术 spike，iOS 当前不开发。

## 0. 总览

| 能力 | 结论 | 硬阻塞数 | 主要矛盾 |
|---|---|---|---|
| Windows 部署 | **可行，中等改造** | 4 | 进程管理 Linux-only；vLLM 无 Windows 原生支持 |
| 移动 App | **可行，改造最小** | 2 | 缺配对发现机制；缺 TLS |
| SaaS 高并发 | **架构级改造** | 6 | 单进程内存态 + SQLite + 本地盘路径贯穿全栈 |
| 开放接口 | **可行，增量补齐** | 1 | 缺 webhook 与 API key 管理，其余是增强项 |

阻塞等级定义：
- **硬阻塞**：不改就无法达成目标（功能跑不起来 / 架构撑不住）
- **需增强**：能凑合跑但达不到目标质量（体验/安全/稳定性缺口）
- **有利基础**：现有设计已为该目标铺路，Pro 版应直接复用

---

## 1. Windows 部署

### 1.1 硬阻塞

**W-1：进程组管理 API 是 POSIX-only，正常关闭路径在 Windows 直接崩**
- 证据：`backend/docrestore/ocr/engine_manager.py:69`（`os.killpg` + `signal.SIGTERM`）、`engine_manager.py:657`（`_stop_ppocr_server` 内 killpg）、`backend/docrestore/ocr/deepseek_ocr2.py:190`（worker 终止 killpg）。
- `os.killpg` / `os.getpgid` 在 Windows 上不存在（`AttributeError`）。这不只是"兜底能力缺失"——**正常 shutdown 主路径**（切换引擎、应用关闭）就会炸。
- 四层兜底（atexit killpg / PDEATHSIG / SIGHUP / `/proc` 扫描）中：`_prctl_set_pdeathsig`（`engine_manager.py:92`）与 `cleanup_stale_ppocr_servers`（`:164`）已有 `sys.platform != "linux"` 守卫会静默跳过，SIGHUP 安装（`:122`）有 try/except 容错——守卫住了"不崩"，但 Windows 上**等价能力为零**：后端被强杀后，占 GPU 的孤儿推理进程无人清理。
- 解法方向：抽象 `ProcessSupervisor` 接口，Windows 实现用 **Job Object**（`CREATE_SUSPENDED` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`，等价 PDEATHSIG+killpg 二合一）+ 启动扫描用 `psutil` 按 cmdline 匹配（等价 `/proc` 扫描）。

**W-2：vLLM 推理栈无 Windows 原生支持，VL/DeepSeek 引擎跑不起来**
- 证据：`docs/zh/deployment.md:28`（明确 Linux-only）；PaddleOCR-VL 走 `paddleocr genai_server --backend vllm`（`engine_manager.py:549`）；DeepSeek-OCR-2 worker 直接依赖 vLLM。vLLM 官方不支持 Windows 原生（仅 WSL2）。
- 影响范围：`paddle_pipeline="vl"`（文档/PPT 模式默认）与 DeepSeek 引擎。`basic`（PP-OCRv5，代码模式与 CPU 档位用）的 paddlepaddle 有 Windows 版，**不受阻**。
- 解法方向（三选组合，见架构草案）：① Windows 原生档位 = `basic` pipeline（CPU/GPU）；② 复用现有"client/server 分离"能力（`setup_paddle_ocr.sh --client-only`、`paddle_server_url` 可指远端）把 VL server 留在 Linux 机器/WSL2；③ WSL2 一键部署文档路径。**不建议**尝试在 Windows 原生移植 vLLM（不可控上游）。

**W-3：全部安装/启动脚本是 bash + conda + setsid**
- 证据：`scripts/start.sh`（`setsid`、`kill -PGID`、`trap`、`jobs -p`）、`setup_backend.sh` / `setup_paddle_ocr.sh` / `setup_deepseek_ocr.sh` / `setup_ner.sh` 全是 bash。
- 解法方向：跨平台 Python 启动器 `scripts/start.py`（uvicorn 编程式启动 + ProcessSupervisor），安装走 PowerShell 脚本或统一 Python 安装器；conda 依旧可用（Miniconda Windows 版成熟）。

**W-4：conda 环境探测命令 Windows 不兼容**
- 证据：`backend/docrestore/api/app.py:82`——`conda run -n <env> which python`。Windows 无 `which`。
- 解法方向：改 `conda run -n <env> python -c "import sys;print(sys.executable)"`，一处小改，顺带修 Linux 语义（更可靠）。

### 1.2 需增强

- **PDF 导出（weasyprint）** 在 Windows 需要 GTK 运行库，安装复杂。已是可选能力且 fail-closed（`deployment.md` Epic D 表），Windows v1 可接受"缺依赖返回 503"，文档写清即可。
- **`_config_dir()` 之外的数据目录**：`db_path="data/docrestore.db"`（`pipeline/config.py:482`）与默认 `output_dir` 落 `tempfile.gettempdir()`（`task_manager.py:291`）是相对路径/临时目录语义，Windows 服务化部署需要显式数据根目录约定。
- 测试套件中的 POSIX 假设（信号/进程组相关用例）需要平台标记（`pytest.mark.skipif`）与 Windows CI job。

### 1.3 有利基础（直接复用）

- **硬件自检测智能配置已有核心实现**：`ocr/hardware_profile.py` 的 `auto` 档位按 GPU 显存/算力自动落 `gpu_server`/`gpu_balanced`/`gpu_low`/`cpu` 并调参（batch、显存占用、CUDA graph、CPU 线程数）；`ocr/gpu_detect.py` 走 pynvml → nvidia-smi 双路径，**两者在 Windows 均可用**。Pro 版只需扩维度（内存/磁盘/无 NVIDIA 卡机型），不需要从零做。
- `api/auth.py:90` `_config_dir()` 已处理 `%APPDATA%`——配置目录已跨平台。
- worker 子进程统一 JSON Lines 协议（`ocr/base.py`），协议本身平台无关。

---

## 2. 移动 App（Android/iOS）

### 2.1 硬阻塞

**M-1：缺配对发现机制**
- 现状：连接自部署服务 = 手动查 IP:端口 + `cat ~/.config/docrestore/device_token` 手抄 token（`api/auth.py:229` 启动日志指引）。桌面浏览器可忍，手机上不可用。
- 解法方向：服务端生成**配对二维码**（含 `https://host:port` + token + 服务指纹），App 扫码即配对；局域网可选 mDNS 广播发现。auth.py 的 device token 机制注释里已写明"手机配对即用此 token"（`auth.py:23`），语义现成，只缺发现/换发通道。

**M-2：无 TLS，token 与文档图片明文过网**
- 现状：uvicorn 裸 HTTP；`?token=` 还会出现在 URL（虽有访问日志脱敏 `log_redaction.py`）。
- 影响：局域网明文可嗅探；iOS ATS 默认拒绝非 HTTPS 请求（要逐域名豁免声明，上架审核风险）；远程（非局域网）访问完全不可接受。
- 解法方向：内置自签证书 + 配对时随二维码下发证书指纹（App 端 pinning），或文档化反代（caddy 一行 TLS）。本项目"隐私优先"定位下，这也是补齐产品承诺。

### 2.2 需增强

- **任务完成通知**：仅 WS 在线推送（`routes.py:531`）；App 退后台 WS 断开即失联。v1 可用前台轮询 `/tasks/{id}` 凑合，v2 再考虑本地通知 + 保活策略；**不建议**引入第三方推送（与隐私定位冲突）。
- **上传会话是内存态**（`api/upload.py:97` `_sessions` dict，TTL 1h）：服务重启丢会话。移动端"实时拍照逐张上传"恰好匹配现有 per-file POST 模型，风险可控；但弱网重传/断点语义要在 App 侧做好（幂等重传同名文件）。
- **移动端渲染**：结果为 markdown + 资产端点（`/tasks/{id}/assets/...`）+ 结构化 JSON（`/result.json`），App 可原生渲染或 WebView 复用 Web 只读视图。不阻塞，但 Web 前端无移动端响应式布局，直接 WebView 套壳体验差，需要专门的移动结果页。

### 2.3 有利基础

- 鉴权（Bearer + `?token=`，WS query token）、分片上传会话、WS 进度、取消/重试/续跑、结构化错误码 + 三语 i18n——移动端所需的服务端 API 面**基本齐全**。
- CORS 显式 allowlist（`api/app.py:392`）——若走 Capacitor/WebView 方案已有开关。

---

## 3. SaaS 7×24 高并发

> 这是四个目标中唯一需要**架构级改造**的。现状是优秀的单机单进程架构，但六个支柱全是单机假设。

### 3.1 硬阻塞

**S-1：任务执行内嵌 API 进程，无法水平扩展**
- 证据：`pipeline/task_manager.py:428` `run_task` 直接在 uvicorn 进程内 `await pipeline.process_tree(...)`；GPU 锁是进程内 `asyncio.Lock`（`scheduler.py`）。
- 影响：一个 uvicorn 进程 = API + 编排 + OCR 调度 + LLM 调用全绑死；进程挂 = 全挂；无法加机器扩容；滚动发布必然杀任务。
- 解法方向：API 与 worker 分离，任务经消息队列（Redis Streams / RabbitMQ）分发；GPU 节点跑 OCR worker、无状态编排 worker 跑 LLM/组装。

**S-2：全量任务驻内存**
- 证据：`task_manager.py:146` `_tasks: dict` 内存缓存 + `:161` `load_persisted_tasks` 启动**全量**装回（含逐任务读盘 markdown）。
- 影响：多副本间状态不一致（根本无法多副本）；任务数增长 → 启动时间与内存线性膨胀；这是"桌面应用"语义。
- 解法方向：状态收敛到 DB 为唯一真相源，内存仅做 LRU 缓存；WS 订阅走外部 pub/sub。

**S-3：SQLite 单文件持久化**
- 证据：`persistence/database.py:179`（单 aiosqlite 连接 + 进程内 `_write_lock` 串行写）。
- 影响：单写者、无跨机访问、无连接池；`_recover_interrupted`（`database.py:517`）重启把所有 processing 一刀切标失败——SaaS 滚动发布下不可接受。
- 解法方向：Repository 层抽象，SaaS 形态切 PostgreSQL；任务改"可重入队"语义（worker 心跳 + 可见性超时），而非重启即失败。

**S-4：本地文件路径贯穿全栈（最大的重构面）**
- 证据：`image_dir`/`output_dir` 以**本地绝对路径**身份存 DB（`database.py:46`）、进 API 响应、被 `FileResponse` 直接读盘（`routes.py:1241` assets、`:1577` download）；上传落 `tempfile` 目录；`path_guard.py` 以"受信工作根"目录树做安全边界。
- 影响：多机 worker 与 API 副本看不到彼此的盘；这是对象存储（S3/MinIO）改造点，且路径语义渗透 pipeline/renderer/exporters/routes 四层，**改造面最广，必须最先抽象**。
- 解法方向：`Storage` 接口（`put/get/list/presign`），本地 FS 与 S3 双实现；DB 存储 storage key 而非路径。

**S-5：无租户/用户模型，无配额计量**
- 证据：`tasks` 表无 owner/tenant 列（`database.py:45`）；全服务一个静态 token（`auth.py:69` 模块级单值）；`/filesystem/dirs`、`/sources/server`（`routes.py:2341,2457`）直接浏览服务器文件系统——多租户下是安全洞，SaaS 必须整条禁用。
- 解法方向：tenant_id 贯穿（DB 列 + storage key 前缀 + API key 归属）+ per-tenant 配额/限流/用量计量；桌面形态编译期/配置期关闭多租户走单用户路径。

**S-6：进度推送与上传会话绑定单进程**
- 证据：`task_manager.py:149` `_subscribers` 进程内队列；`upload.py:97` `_sessions` 进程内 dict。
- 解法方向：进度事件发 Redis pub/sub，任意 API 副本的 WS 连接都能订阅；上传会话入 Redis/DB。

### 3.2 需增强

- **可观测性**：现状 logging 齐全但无 metrics/tracing 输出（Prometheus/OTel）；7×24 SLO 运营的前提。
- **限流/背压**：LLM 并发有全局 semaphore（`app.py:285`）与 circuit breaker（`llm/circuit_breaker.py`），但 API 层无请求限流、上传无带宽控制。
- **密钥管理**：LLM api_key 不落库（#37 已做，好底子），SaaS 需要按租户托管密钥（KMS/信封加密）。

### 3.3 有利基础

- pipeline 各阶段协议化可替换（OCREngine/LLMRefiner/PIIRedactor）；OCR worker 已是独立子进程 + JSON Lines 协议 → 演化为**远程 OCR 服务**只差一层传输替换（stdio → HTTP/gRPC）。
- ppocr-server 本来就是 HTTP 服务且支持异机部署——GPU 推理池的雏形。
- LLMCache、RateController、并发 semaphore、结构化 warnings——高并发下的成本与质量护栏已有。
- PII 治理链（regex + 本地 NER + 云端 egress gate）是 SaaS 的合规卖点，直接复用。

---

## 4. 开放接口（知识库/图书馆系统对接）

### 4.1 硬阻塞

**O-1：无回调（webhook）机制**
- 现状：任务完成只有 WS/轮询，外部系统集成（知识库批量转档）需要服务端回调 + 签名 + 重试。这是系统间集成的标配，缺了就只能让对方轮询。

### 4.2 需增强

- **API key 体系**：单静态 token 无法给不同外部系统发独立凭据/独立限额/独立吊销。依赖 S-5 的租户模型（自部署形态可做轻量版：多 token + 名称 + 吊销）。
- **一步式提交接口**：现状"建上传会话 → 逐文件 POST → 建任务"三步（`upload.py:120` → `routes.py:969`）适合交互式前端；机器对机器场景需要单请求提交（multipart 一把梭或 URL 拉取）+ 幂等键。
- **Schema 版本化承诺**：`/result.json` 结构化输出已落地（`docs/zh/json-export.md:207`），但 JSON schema 无 `schema_version` 字段与兼容性承诺；对外集成后 schema 变更会破坏下游。
- **OpenAPI 对外发布**：FastAPI 自带 openapi.json，但部分端点 `include_in_schema=False`，且无"对外稳定子集"标注——应显式划分 public/internal API。

### 4.3 有利基础

- `/api/v1` 前缀已就位（`app.py:407`）——版本演进有锚点。
- 结构化 JSON 导出（blocks/tables/layout）+ md/docx/pdf/xlsx/pptx 多格式导出——知识库 ingest 的理想输出面。
- 结构化错误码（`api/errors.py`，code+params）——机器可判别错误，比裸 message 强。

---

## 5. 评审结论

1. **不存在推倒重来的理由**。核心资产（pipeline 三模式、OCR 子进程协议、硬件 profile、PII 治理、导出矩阵）全部平台无关、形态无关，Pro 版是"换底盘不换引擎"。
2. **改造的公共前置只有两个抽象**：`Storage`（S-4，同时服务 SaaS 与移动资产走 CDN 的未来）和 `ProcessSupervisor`(W-1，同时服务 Windows 与 SaaS worker 托管)。先立这两根柱子，四个目标各自独立推进、互不阻塞。
3. **风险最高项**：S-4 存储抽象（渗透面广）> S-1 队列化（并发语义重写）> W-2 vLLM（上游不可控，靠部署形态绕过而非硬移植）。
4. 四个目标的建议顺序与形态矩阵见 [pro-architecture.md](pro-architecture.md)。
