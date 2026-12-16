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

<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modified this file after 2026-07-03.
-->

# DocRestore 部署指南

> 本文描述当前 Linux 源码/开发部署。Windows 商业安装包尚未实现；其已确认目标架构、支持矩阵和
> 安装/更新/卸载契约见
> [Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md)。本文中的 bash、Conda
> 和 Vite 命令不能作为 Windows 产品安装说明。目标移动端的局域网网关、一次性配对、mTLS 和未来
> 用户自管远程部署也尚未实现，以 [移动连接设计](mobile-connectivity.md) 为准，不能把本页开发服务器
> 暴露方式当成移动产品安全方案。

## 1. 环境要求

### 1.1 硬件
- GPU：NVIDIA GPU；完整 PaddleOCR-VL auto 档候选要求总显存 ≥12GB 且启动前空闲 ≥8GB，低于该
  阈值走 basic/低显存档；DeepSeek-OCR-2 当前按 ≥16GB 候选评估
- CPU：4 核以上
- 内存：16GB 以上
- 磁盘：50GB 以上（模型 + 数据）

### 1.2 软件
- 操作系统：Linux（推荐 Ubuntu 20.04+）
- Python：3.11+
- Node.js：18+（前端）
- CUDA：12.8（PaddleOCR 默认）或 11.8（DeepSeek-OCR-2）
- Conda：Miniconda / Anaconda

### 1.3 文档导出依赖（可选，Epic D）

导出为 **docx / PDF / xlsx / pptx**（下载区勾选）是**可选**能力：缺依赖时该格式 **fail-closed**
（返回 503，前端三语提示），用户仍可下载 markdown zip。依赖须装在**后端运行所在环境**
（`docrestore` conda env），因为后端用 `shutil.which("pandoc")` / `python -m weasyprint --version` /
`shutil.which("node")` / `import openpyxl` / `import pptx` 探测。详见 [export-mode.md](export-mode.md)。

| 导出能力 | 依赖 | 安装 |
|---|---|---|
| **docx** | pandoc（二进制 ~150MB） | `conda install -n docrestore -c conda-forge pandoc` 或系统 `apt install pandoc` |
| **PDF（无公式）** | pandoc + weasyprint + cairo/pango 系统库 | pandoc 同 docx，`pip install weasyprint`，Ubuntu 另需 `apt install libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 libffi-dev` |
| **PDF（含公式）** | 上述 + Node.js + katex 包 | 前端 `npm install` 已带 `frontend/node_modules/katex`；后端经 Node 调用它做公式预渲染（无公式的 PDF 不需 Node） |
| **xlsx**（D4） | openpyxl（纯 Python，无系统库） | `pip install openpyxl`（已入 `pyproject` 主依赖） |
| **pptx**（D5） | python-pptx（纯 Python，无系统库；图片缩放复用 Pillow） | `pip install python-pptx`（已入 `pyproject` 主依赖） |

> 公式 PDF 用 KaTeX（与前端 `#77` 同引擎，视觉一致）。KaTeX 是 JS-only，故需 Node 运行时。
> 若生产部署**不**保留 `frontend/node_modules`，需另让后端可达 `katex` 包（如单独 `npm i katex`）。

## 2. 快速开始

### 2.0 中国大陆网络：镜像加速安装（可选）

大陆网络直连 `repo.anaconda.com`（conda repodata）与 `pypi.org`（pip）会超时/极慢，
典型报错是 `CondaHTTPError: HTTP 000 CONNECTION FAILED` 或 `ReadTimeoutError`。
用 `scripts/setup_cn.sh` 走国内镜像一键安装：

```bash
# 后端 + PaddleOCR（client 的 paddle 版本按 nvidia-smi 自动探测；无 GPU 自动跳过 VL server）
bash scripts/setup_cn.sh

# 仅后端；仅装 client（低硬件保插图 cpu_structure 只需 client）
bash scripts/setup_cn.sh --backend-only
bash scripts/setup_cn.sh --no-server --paddle=cpu

# 额外装前端（Node.js/npm，用于 start.sh all 起页面）
bash scripts/setup_cn.sh --no-server --paddle=cpu --with-frontend

# 换中科大镜像（默认清华 tuna）
bash scripts/setup_cn.sh --mirror=ustc
```

镜像覆盖方式（**进程内生效，不修改用户 `~/.condarc` 与 `pip.conf`**，可逆）：

| 源 | 覆盖方式 | 默认镜像（清华） |
|----|---------|-----------------|
| conda | 临时 condarc（`CONDARC` 指向它）重定向 `default_channels` + `conda-forge` | `mirrors.tuna.tsinghua.edu.cn/anaconda` |
| pip | `export PIP_INDEX_URL`（子进程 pip 含 paddleocr 内部调用均继承） | `pypi.tuna.tsinghua.edu.cn/simple` |
| PaddlePaddle | 官方源（国内可达，无需镜像） | `paddlepaddle.org.cn/packages/stable/{cpu,cu126}` |
| npm（前端） | `export npm_config_registry`（`--with-frontend` 时） | `registry.npmmirror.com` |
| HuggingFace | `export HF_ENDPOINT` | `hf-mirror.com` |

> **代理注意**：若实机配了科学上网代理（`http_proxy`/`https_proxy`），国内镜像**不应走代理**
> （翻墙隧道会绕远/TLS 超时）。跑安装前先 `unset http_proxy https_proxy`，或给国内镜像域名设 `no_proxy`。

脚本启动即做**连通性自检**：所选镜像不通立即 fail-fast 并提示换源（`--mirror=ustc`），
不会拖到 `conda create` 才崩。甜点档 OCR 模型（`PP-DocLayout_plus-L` / `PP-OCRv6_medium_*`）
走百度 BOS，国内可达，首次运行自动下载。装完直接跑：

```bash
DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu_structure ./scripts/start.sh backend
```

> 非大陆网络无需本节，直接用下面 §2.1 的原始脚本即可。

### 2.1 安装环境

**步骤 1：后端环境（必需）**

```bash
git clone <repo-url> && cd docrestore

# 安装轻量级后端环境（无 GPU 依赖）
bash scripts/setup_backend.sh
```

创建 `docrestore` conda 环境，仅含 FastAPI/uvicorn/litellm 等后端依赖。

**步骤 2：OCR 引擎环境（至少安装一个）**

**PaddleOCR（推荐）**：

```bash
# 安装 server + client 两个 conda 环境
bash scripts/setup_paddle_ocr.sh

# 仅安装 server（适合专用 GPU 机器）
bash scripts/setup_paddle_ocr.sh --server-only

# 仅安装 client（server 在其他机器上）
bash scripts/setup_paddle_ocr.sh --client-only
```

创建的环境：
- `ppocr_vlm`：genai_server（VLM 推理，占用 GPU）
- `ppocr_client`：worker（布局分析 + 调用 server）

**DeepSeek-OCR-2（备用）**：

```bash
# 安装 OCR 引擎 + vendor + 模型
bash scripts/setup_deepseek_ocr.sh

# 跳过模型下载（需手动下载）
bash scripts/setup_deepseek_ocr.sh --skip-model
```

创建 `deepseek_ocr` conda 环境（Python 3.12），安装 PyTorch 2.6.0 + vLLM 0.8.5 + flash-attn 2.7.3。

**四环境总览**：

| 环境 | 安装脚本 | 用途 | GPU |
|------|---------|------|-----|
| `docrestore` | `setup_backend.sh` | 后端服务（FastAPI/uvicorn/litellm） | 否 |
| `ppocr_vlm` | `setup_paddle_ocr.sh` | PaddleOCR genai_server | 是 |
| `ppocr_client` | `setup_paddle_ocr.sh` | PaddleOCR worker | 否 |
| `deepseek_ocr` | `setup_deepseek_ocr.sh` | DeepSeek-OCR-2 worker | 是 |

### 2.2 安装前端

已有系统级 Node.js（≥ 20）时直接：

```bash
cd frontend && npm install
```

无系统 Node（或不想装系统级 / 无 sudo）时，用 `setup_frontend.sh` 把 Node.js 装进
`docrestore` conda 环境——`start.sh` 起前端时会激活该环境找到 `npm`/`npx`：

```bash
bash scripts/setup_frontend.sh            # conda-forge 装 nodejs=22 + npm install
bash scripts/setup_frontend.sh --node=20  # 指定 Node 大版本
```

> 大陆网络：`bash scripts/setup_cn.sh --with-frontend` 会连同前端一并装（走 npmmirror 源）。

### 2.3 启动服务

```bash
# 一键启动后端 + 前端
bash scripts/start.sh all

# 局域网/手机访问前端：vite 绑 0.0.0.0，其他设备用「实机局域网 IP」打开（不是 localhost）
FRONTEND_HOST=0.0.0.0 bash scripts/start.sh all   # → http://<实机IP>:5173/
```

> **局域网访问说明**：`localhost` 永远指访问设备自己；别的设备要用**实机的局域网 IP**。
> 前端 `/api` 请求由 vite dev server 在实机本机 proxy 转发到后端（`127.0.0.1:8000`），所以
> **后端无需改绑定**（`BACKEND_HOST` 保持 `127.0.0.1`，不直接暴露到局域网）。注意：开了
> `FRONTEND_HOST=0.0.0.0` 后，**同网段任何设备都能经前端使用后端 API**（dev 代理不校验 token），
> 仅建议在可信局域网内使用，且不满足目标移动端的 TLS/mTLS 安全门。

OCR 引擎由 EngineManager 按需管理：首次提交任务时自动启动对应引擎（包括 PaddleOCR 的 ppocr-server），无需手动启动。前端切换引擎后，后端自动释放旧引擎 GPU 并启动新引擎。

```bash
# 也可分别启动
bash scripts/start.sh backend   # 后端 API：http://0.0.0.0:8000
bash scripts/start.sh frontend  # 前端页面：http://localhost:5173
```

> **手动启动 ppocr-server（可选）**：如果不使用 EngineManager 自动管理，仍可手动启动：
> ```bash
> bash scripts/start.sh ppocr-server
> ```

服务启动后：
- 后端 API：`http://0.0.0.0:8000/api/v1`
- 前端页面：`http://localhost:5173`
- PaddleOCR server：`http://localhost:8119`（EngineManager 自动启动，或手动启动）

## 3. 环境变量配置

### 3.1 启动脚本变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `BACKEND_HOST` | `127.0.0.1` | 当前后端监听地址。非环回只供受控开发/迁移并需 token（见 §3.5）；目标手机端改走独立 HTTPS/mTLS 网关 |
| `BACKEND_PORT` | `8000` | 后端监听端口 |
| `FRONTEND_HOST` | `127.0.0.1` | Vite 监听地址。默认仅本机；局域网/手机访问改 `0.0.0.0`，用实机 IP 打开（`http://<实机IP>:5173`） |
| `FRONTEND_PORT` | `5173` | 前端开发服务器端口 |
| `PPOCR_GPU_ID` | 空（自动） | PaddleOCR server 使用的 GPU；留空时由 `gpu_detect.pick_best_gpu` 自动推荐 |
| `PPOCR_PORT` | `8119` | PaddleOCR server 端口 |
| `PPOCR_MODEL` | `PaddleOCR-VL-1.6-0.9B` | PaddleOCR 模型名 |
| `DOCRESTORE_OCR_ACCELERATION_PROFILE` | `auto` | OCR profile：`auto`/`manual`/`gpu_server`/`gpu_balanced`/`gpu_low`/`cpu`/`cpu_structure` |
| `DOCRESTORE_OCR_CPU_THREADS` | `0` | `cpu`/`cpu_structure` 线程数；`0` 表示按逻辑核数自动（默认最多 16） |

### 3.2 PaddleOCR 安装变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `PPOCR_GPU_MEMORY_UTIL` | `0.85` | 显存利用率 |
| `CUDA_VERSION` | `12.8` | CUDA 工具链版本 |
| `PADDLE_VARIANT` | `gpu` | client 的 paddle 变体：`gpu` \| `cpu` \| `auto`（`nvidia-smi` 探测） |
| `PADDLE_GPU_VERSION` | `3.3.0` | paddlepaddle-gpu 版本 |
| `PADDLE_CPU_VERSION` | `3.3.0` | paddlepaddle（cpu）版本 |
| `FLASH_ATTN_VERSION` | `2.8.2` | flash-attn 版本 |

### 3.3 DeepSeek-OCR-2 安装变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `CUDA_TAG` | `cu118` | CUDA 版本标签 |
| `VLLM_WHL` | — | 本地 vllm whl 路径（跳过下载） |

### 3.4 LLM API 配置

LLM 精修走 [litellm](https://docs.litellm.ai/) 调用，支持 **云端** 和 **本地** 两种 provider。

#### 云端模式（默认）

创建 `.env`，按所用模型选 key：

```bash
# LLM API Key（根据所用模型选择，litellm 按 model 名自动选用）
GEMINI_API_KEY=sk-xxx
OPENAI_API_KEY=sk-xxx
GLM_API_KEY=sk-xxx

# 走中转站时另外指定 base
OPENAI_API_BASE=https://your-proxy.com/v1
```

人名/机构名实体识别走本地 NER（spaCy，`privacy/ner.py`），名字不出本机，与 regex 脱敏叠加；不再依赖 LLM provider（原云端 LLM 实体检测已于 S4 删除，2026-06-15）。

#### 本地兼容端点（BYO）

接入任意 OpenAI 兼容的本地服务；是否需要 API Key 由该端点决定：

| 后端 | 启动示例 | 默认 api_base |
|------|---------|--------------|
| ollama | `ollama serve` + `ollama pull qwen2.5:14b` | `http://localhost:11434/v1` |
| vLLM | `vllm serve Qwen/Qwen2.5-14B-Instruct --port 8001` | `http://localhost:8001/v1` |
| llama.cpp | `llama-server -m model.gguf --port 8080` | `http://localhost:8080/v1` |

`provider=local` 只表示使用 `LocalLLMRefiner`，实际数据边界由 `api_base` 指向的服务决定。只有端点确实是
同机 loopback，或经过单独审计的用户自部署边界时，才能声明精修内容未发往第三方；仅凭 provider 名称
不能证明 `local_only`。实体识别仍走本地 NER（spaCy，与 provider 无关），regex 脱敏叠加其上。
loopback 服务的 `.env` API Key 可留空；若服务要求认证则按其文档配置。

> 当前本地模式仍是 BYO 接入：用户需要自行安装模型、启动服务并配置 `api_base`。DocRestore 托管
> `llama.cpp`、模型下载/校验、启停、更新回滚和 Pipeline 自动绑定的一键能力尚未实现；目标边界与
> 分期见 [托管本地 LLM 路线](managed-local-llm-roadmap.md)，L1 的 registry、事务、管理 API、sandbox、
> token budget 与停机切换契约见 [L1 详细设计](managed-local-llm-design.md)。

#### 凭据持久化策略（api_key 不落库，#37）

任务配置快照会持久化进 SQLite（供重启水合、resume / retry 复用），但 **`api_key` 绝不入库**——落库时 `LLMConfig` 以 `exclude={"api_key"}` 序列化，避免明文凭据随 DB 文件 / 备份 / 快照长期留存。

代价与对策：

- **重启 / resume 任务需要 LLM 时，凭据从环境变量回填**。把云端 key 配在环境（litellm 直读的 `OPENAI_API_KEY` / `GEMINI_API_KEY` / `GLM_API_KEY` 等），或设 `DOCRESTORE_LLM_API_KEY`（仅当配置内 key 为空时回填，绝不覆盖请求里显式带入的 key）。**别只在创建任务的请求体里传一次 key** 就指望 resume 时还在——它不会被持久化。
- **存量库自动清洗**：旧版本曾把含明文 key 的配置整体入库；服务启动时一次性把历史 `tasks.llm` 里的 `api_key` 字段抹除（幂等，损坏行跳过）。升级后首次启动即生效，备份里的旧 key 建议一并轮换。

### 3.5 鉴权与网络暴露（安全）

> 当前实现安全基线：**服务永不以「未鉴权」状态对外可达**（fail-closed）。bearer token 解决当前
> HTTP/API 的匿名访问问题，但不能提供传输机密性、逐设备撤销或服务身份 pinning，因此不是目标移动
> 配对方案。移动产品非环回访问要求见 [移动连接设计](mobile-connectivity.md)。

#### Token 三种来源（按优先级）

| 优先级 | 触发条件 | 行为 |
|--------|----------|------|
| 1 | 设置了 `DOCRESTORE_API_TOKEN`（非空） | 用该 token 校验所有 HTTP/WS 请求 |
| 2 | 未设 token，但 `DOCRESTORE_ALLOW_INSECURE=1` | **无鉴权逃生口**：仅供本机调试，且只允许绑定 loopback（见下方 bind 守卫），否则拒绝启动 |
| 3 | 默认（未设 token，未开 insecure） | **自动生成**强随机 device token，持久化到本地配置目录并打印；重启复用，当前 Web/API 客户端不失效 |

device token 持久化路径（跨平台）：

- Linux/macOS：`$XDG_CONFIG_HOME/docrestore/device_token`，未设 `XDG_CONFIG_HOME` 时退化 `~/.config/docrestore/device_token`
- Windows：`%APPDATA%\docrestore\device_token`
- 文件权限 POSIX 下 `0600`（仅 owner 读写）；落地失败则本次用内存临时 token（重启后需重新配对，会打 warning）

这个自动生成的 token 只服务当前 Web/API 兼容面。目标移动配对会另行创建短期、单次使用的 pairing
session，并在用户确认后签发逐设备客户端证书；二维码不得携带该长期共享 token。

#### 请求携带 token

- HTTP：`Authorization: Bearer <token>`（标准），或 `?token=<token>` query（`<img src>` / `<a href>` 等无法设 Header 的场景）
- WebSocket：仅 `?token=<token>`（浏览器原生 WS API 不支持自定义 Header）
- 缺/错 token → `401 UNAUTHORIZED`（结构化错误体）

#### bind 守卫（防误开放）

`DOCRESTORE_ALLOW_INSECURE=1`（无鉴权）时，启动校验绑定地址 `DOCRESTORE_BIND_HOST`（由 `start.sh` 导出）：

- 环回（`127.0.0.1` / `::1` / `localhost`）→ 放行，打高危 warning
- 非环回（`0.0.0.0` / 局域网 IP 等）→ **拒绝启动**，提示「要对外暴露请配置 `DOCRESTORE_API_TOKEN`」
- `DOCRESTORE_BIND_HOST` 未设（如直接 `uvicorn` 起、无法判定）→ 放行但打 warning，提醒 insecure 仅应用于 loopback

有 token（模式 1 或 3）时，当前 bind 守卫允许绑定非环回地址并校验每个请求，但明文 HTTP 仍可能泄露
token 与内容，不能称为“任意地址都安全”。`BACKEND_HOST=0.0.0.0` 只供受控开发/迁移场景；目标移动
发布必须通过独立 HTTPS/mTLS 接入网关，核心后端继续保持 loopback。

#### CORS

API 默认**不挂** CORS 中间件（最严格：浏览器跨源请求被拦）。主要客户端是手机 App / 同源 Web UI，通常无需 CORS。确有浏览器跨源场景时，用 `DOCRESTORE_CORS_ORIGINS`（逗号分隔的 origin allowlist）显式放行，默认空=不放行任何跨源。

#### 与安全审查 issue #35 的偏离说明

issue #35 原修复方案写的是「未配 token 时仅绑 loopback 或拒启」。当时为保留桌面服务被其他客户端访问
的能力，改为“默认自动生成 token + 始终 fail-closed”，解决未鉴权暴露；该历史修复不等于移动传输
安全已经完成。2026-08-24 的目标设计进一步收口为“核心 loopback + 独立移动 HTTPS/mTLS 网关”，R0/R1
仅同一局域网，未来远程由用户自管基础设施承载。

### 3.6 请求级配置覆盖安全（防 RCE / SSRF）

创建任务时请求体可携带配置覆盖（`ocr` / `llm` 等），但**基础设施字段绝不接受请求级覆盖**（#32 / #33）：

- **OCR 基础设施字段**——解释器路径（`paddle_python` / `paddle_server_python`）、worker 脚本、推理服务地址（`paddle_server_url` / `paddle_server_host` / `paddle_server_port` / `model_path` 等）已从请求 schema 移除，合成生效配置时再用 **allowlist 默认拒绝**、只放行登记过的业务字段（`model` / `gpu_id` / `exclude_images` / `paddle_pipeline` / `paddle_ocr_timeout`）。这样即便将来 schema 误加同类基础设施字段也进不了生效配置。可控即任意二进制执行（RCE）或把页面图发往攻击者/内网（SSRF），故只由服务端配置注入。
- **LLM `api_base`**（中转站地址）保留请求级可填，但过 SSRF 守卫：
  - 仅允 `http` / `https`；
  - 解析 host 的全部 IP，落入**私网（RFC1918）/ 链路本地（含云元数据 `169.254.169.254`）/ 保留 / 多播 / 未指定** → 拒绝（`400 LLM_API_BASE_REJECTED`）；
  - **环回（`127.0.0.1` / `::1` / `localhost`）放行**——同机本地 LLM（ollama / vLLM）的合法目标；
  - 可选白名单逃生口（见下）。

| 环境变量 | 默认 | 作用 |
|----------|------|------|
| `DOCRESTORE_LLM_API_BASE_ALLOWLIST` | 空 | LLM `api_base` 的 host 白名单（逗号分隔）。**空**=不启用白名单，按上面 SSRF 规则放行公网+环回、挡私网/内网；**非空**=只许命中白名单的 host（命中即放行，含你信任的**内网中转站**——把 LAN 上的本地 LLM 接进来就靠这个） |

> ⚠️ **白名单与环回的交互**：一旦设了 `DOCRESTORE_LLM_API_BASE_ALLOWLIST`，白名单即「唯一真相」，**环回不再自动放行**——未命中一律拒。若你既用云/内网中转站、又跑同机本地 LLM，需把本地 LLM 的 host **字面量**也写进白名单（`localhost` 与 `127.0.0.1` / `::1` 是不同字面量，按你 `api_base` 实际填的那个加）。

**与 issue #33 的偏离说明**：issue 写「拦截私网 / **环回** / 链路本地」。但「本地 LLM」（provider=local）的合法 `api_base` 就是 `http://localhost:11434/v1` 这类环回地址，照搬会误杀该功能。故环回放行（单用户桌面下环回 SSRF 价值极低，高价值目标——云元数据、内网横向——仍拦），LAN 上的本地 LLM 走白名单逃生口。

**残留风险**：DNS rebinding（校验时解析到公网、litellm 实际发包时 TTL 过期重绑内网）未防——需 connect 级 IP pin，属过度工程，已记入 known-issues 暂不实现。

### 3.7 输出目录边界（防任意目录删除）

任务 `output_dir`（请求级可填，前端「输出目录」输入框）在**删除任务时**会被 `shutil.rmtree` 递归删除。若不设防，构造一个非法 `image_dir` 让任务快速进终态（FAILED），再 `DELETE /tasks/{id}`，即可让服务进程删除任意目录（数据丢失、`ignore_errors=True` 静默不可逆）（#34）。

守卫：`output_dir` 必须**严格落在受信工作根之下**（`resolve()` 折叠 `..` / 符号链接后判定，且不能等于工作根本身——等于根＝授权删整个根）：

- 建任务时越界 → `400 OUTPUT_DIR_REJECTED`，不建任务；
- 删除时 rmtree 前**再次**校验（TOCTOU 防御：覆盖建任务校验前就存在的历史越界任务、DB 篡改）——越界则**拒删、绝不触碰目录**，任务保留在列表里让你察觉异常。

| 环境变量 | 默认 | 作用 |
|----------|------|------|
| `DOCRESTORE_WORK_ROOT` | 空（=系统临时目录） | 受信工作根。**空**=系统临时目录（正是默认输出 `{tempdir}/docrestore_{id}` 的父目录）；**非空**=用它做工作根。**想把产物落到持久化目录**（如 `/data/docrestore`）、或让自定义 `output_dir` 指向非临时路径时，必须把该目录（或其祖先）设为工作根，否则越界被拒。 |

> ⚠️ 默认只允许 `output_dir` 落在系统临时目录下（重启 / `/tmp` 清理策略可能擦除）。要**持久化产物**，请设 `DOCRESTORE_WORK_ROOT` 指向持久目录，再让 `output_dir` 落在其下。

`image_dir` 不施加同约束：它是**只读输入**、从不被删除，且合法用法会指向 NAS / 外部只读目录——加边界反而误杀正常用法（详见 known-issues #34）。

### 3.8 在本机启用个人资料库

默认关闭。开发服务沿用[工作台鉴权](#35-鉴权与网络暴露安全)，认证关闭时不能启用。
以下是在已安装后端依赖的 Linux 本机上创建独立测试实例的例子。先准备好现有的认证配置，
从仓库根启动单进程服务。命令不包含凭据。

```bash
root="$HOME/.local/share/docrestore-library-demo"
mkdir -p -m 700 "$root"/{db,library,config,outputs,uploads}
export DOCRESTORE_ENABLE_LIBRARY=1
export DOCRESTORE_DB_ROOT="$root/db"
export DOCRESTORE_LIBRARY_ROOT="$root/library"
export DOCRESTORE_CONFIG_ROOT="$root/config"
export DOCRESTORE_WORK_ROOT="$root/outputs"
export TMPDIR="$root/uploads"
export DOCRESTORE_LLM_TIMING_LOG=""
python -m uvicorn docrestore.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

- 在另一终端运行 `npm --prefix frontend run dev -- --host 127.0.0.1`，按 Vite 显示的地址打开，
  认证后进入「个人资料库」或访问 `/#library`。选择「添加资料」，可粘贴、上传 Markdown 或 TXT，
  也可按任务子项选择已交付的文档、PPT 或代码。仅导出后仍可在到期前确认录入。
- 示例使用空任务库。要继续使用已有任务，数据库根应指向原 `docrestore.db` 所在目录，
  工作根须仍覆盖原任务输出。原库不会自动搬迁。请核对[各根隔离与迁移条件](wiki-rag-admission.md#81-服务与存储)。
- 核对版本和原件保留范围后点击「确认录入」。从「已录入」选择当前或历史版本。
  暂存不会随正式库备份恢复。删除来源影响全部版本，已下载副本和备份单独保管。
  备份、核查和发布步骤见[同实例恢复](wiki-rag-admission.md#55-正式库备份与原实例恢复)。
- 生产 host 使用 `--enable-library` 和 `--library-root`，详见[可写根](linux-production-runtime.md#22-可写根)。
  以上为开发演练。请保留原实例的控制目录和配置根，不能随备份一起回滚。

## 4. OCR 引擎配置

### 4.1 引擎选择

通过 `OCRConfig.model` 指定，支持以下标识符：

| 标识符 | 引擎 | 说明 |
|--------|------|------|
| `paddle-ocr/ppocr-v4`（默认） | PaddleOCR | 轻量级，独立 conda 环境 |
| `paddle-ocr` | PaddleOCR | 简写形式 |
| `deepseek/ocr-2` | DeepSeek-OCR-2 | 高精度 grounding OCR |
| `deepseek` | DeepSeek-OCR-2 | 简写形式 |

**GPU 选择**：`OCRConfig.gpu_id`（默认 `None`）统一控制两个引擎使用的 GPU。未显式指定时，后端在启动 ppocr-server 前调用 `docrestore.ocr.gpu_detect.pick_best_gpu()` 自动挑选 GPU（优先 CUDA compute capability，其次空闲显存、总显存）；前端任务表单会调用 `GET /api/v1/gpus` 拉取列表并允许用户在下拉中切换；也可通过环境变量 `PPOCR_GPU_ID` 显式指定。

**OCR 硬件自适应**：`DOCRESTORE_OCR_ACCELERATION_PROFILE=auto` 为默认值。后端启动时会按 GPU/CPU 能力自动调整 OCR 加速参数：高显存 GPU 服务器使用更大的 `ocr_batch_size` 和高吞吐 vLLM 参数；12GB 级桌面卡走均衡 profile；低显存 GPU / 无 GPU 会降级到 PaddleOCR `basic`，优先保证能跑。启动后可请求 `GET /api/v1/ocr/status` 查看 `resolved_ocr_acceleration_profile`、`ocr_acceleration_reason`、`ocr_batch_size`、`ocr_cpu_threads` 等实际生效配置。

可强制指定：

```bash
# 完全保留显式 OCR 配置，不自动改 batch / 上下文 / pipeline
DOCRESTORE_OCR_ACCELERATION_PROFILE=manual bash scripts/start.sh backend

# 普通无 GPU PC：强制 CPU/basic fallback
DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu DOCRESTORE_OCR_CPU_THREADS=8 bash scripts/start.sh backend

# 纯 CPU 下以 structure 识别 PDF 渲染页，建议系统内存 ≥16GB
DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu_structure DOCRESTORE_OCR_CPU_THREADS=16 bash scripts/start.sh backend

# GPU 服务器：强制高吞吐 profile
DOCRESTORE_OCR_ACCELERATION_PROFILE=gpu_server bash scripts/start.sh backend
```

普通文档照片要求可用的 PaddleOCR-VL，前置 PP 默认使用 CPU。当前 VL 服务依赖 CUDA。
仅支持 basic 或 structure 的配置可用于相应的代码或 PDF 任务，无法单独完成照片成稿核验。

文档照片须关闭 `ocr.paddle_use_doc_unwarping` 和 VL 二次裁图，以便将版面证据绑定到同一底图。
单独处理 PDF 时可按 Paddle 档位选择 UVDoc，默认关闭。切换该值会重建 OCR worker 并使旧几何缓存失效。

### 4.2 PaddleOCR 配置

PaddleOCR 使用独立 conda 环境，分为 server（VLM 推理）和 client（布局分析 + 调用 server）。

**EngineManager 自动管理**（推荐）：

后端启动时自动检测 ppocr_client 和 ppocr_vlm 两个 conda 环境的 python 路径。首次提交 PaddleOCR 任务时，EngineManager 自动启动 ppocr-server 子进程并等待就绪。

**手动启动 server**（可选）：

```bash
# 使用 start.sh
bash scripts/start.sh ppocr-server

# 自定义 GPU 和端口
PPOCR_GPU_ID=0 PPOCR_PORT=9119 bash scripts/start.sh ppocr-server
```

**OCRConfig 关键字段**：

| 字段 | 说明 |
|------|------|
| `paddle_python` | ppocr_client conda 环境的 python 路径（自动检测） |
| `paddle_server_python` | ppocr_vlm conda 环境的 python（EngineManager 启动 server 用，自动检测） |
| `paddle_server_url` | server URL（自动配置为 `http://localhost:{port}/v1`） |
| `paddle_server_port` | ppocr-server 端口（默认 8119） |
| `paddle_server_startup_timeout` | server 启动超时秒数（默认 300） |
| `paddle_server_host` / `paddle_server_port` / `paddle_server_api_version` | 自动拼接 `paddle_server_url`（默认 `http://localhost:8119/v1`） |
| `paddle_server_model_name` | server 模型名（默认 `PaddleOCR-VL-1.6-0.9B`） |
| `paddle_ocr_timeout` | 单张 OCR 超时秒数（默认 300） |
| `paddle_restart_interval` | 每 N 张重启 worker（server 模式建议设 0） |

> `paddle_server_python` 为空时跳过 server 自动启动，回退到本地推理模式。

### 4.3 DeepSeek-OCR-2 配置

DeepSeek-OCR-2 同样以子进程 worker 运行在独立 conda 环境中，由 EngineManager 按需启动。

**OCRConfig 关键字段**：

| 字段 | 说明 |
|------|------|
| `deepseek_python` | deepseek_ocr conda 环境的 python 路径（自动检测） |
| `deepseek_ocr_timeout` | 单张 OCR 超时秒数（默认 600，DeepSeek 推理较慢） |
| `model_path` | 模型目录路径（默认 `models/DeepSeek-OCR-2`） |
| `gpu_memory_utilization` | GPU 显存占用比例（默认 0.75） |

模型需手动下载：

```bash
huggingface-cli download deepseek-ai/DeepSeek-OCR-2 \
  --local-dir models/DeepSeek-OCR-2
```

### 4.4 LLM 配置

`LLMConfig` 字段（`backend/docrestore/pipeline/config.py`）：

| 字段 | 默认 | 说明 |
|------|------|------|
| `provider` | `"cloud"` | `"cloud"` 走云端/BYO API；`"local"` 走 BYO OpenAI 兼容服务。人名/机构检测始终走本地 NER，与 provider 无关 |
| `model` | — | litellm 模型名；本地服务建议带 `openai/` 前缀（OpenAI schema 兜底） |
| `api_base` | `""` | 自定义 API 地址；空值会交给 litellm 默认路由。BYO 本地模式必须显式配置，当前 config model 尚未强制非空 |
| `api_key` | `""` | 留空时由 litellm 从 `.env` 自动读取；BYO 端点不要求认证时才可留空 |
| `enable_refine` | `true` | 文档、代码、PPT 共用的任务级 LLM 精修开关；关闭后只运行 OCR/程序化阶段 |
| `max_chars_per_segment` | `8000` | 当前按字符估算的分段上限；托管 L1 会替换为精确 tokenizer 的 operation token budget |
| `max_concurrent_requests` | `3` | 全局并发上限（跨 pipeline 共享 asyncio.Semaphore） |
| `code_refine_mode` | `"refine"` | 代码模式：`refine` 行数守恒；`rewrite` 允许重排（需更强模型） |

#### 云端示例

```yaml
llm:
  provider: "cloud"
  model: "openai/gemini-3-flash-preview-nothinking"
  api_base: "https://poloai.top/v1"
  api_key: ""                # 为空时从环境变量自动读取
```

#### 本地示例（ollama）

```yaml
llm:
  provider: "local"
  model: "openai/qwen2.5:14b"            # ollama 拉取的模型 tag
  api_base: "http://localhost:11434/v1"  # ollama OpenAI 兼容端点
  api_key: ""                            # 本地服务无需鉴权
```

#### 本地示例（vLLM）

```yaml
llm:
  provider: "local"
  model: "openai/Qwen/Qwen2.5-14B-Instruct"
  api_base: "http://localhost:8001/v1"
  api_key: ""
```

> 前端 UI 上的"Provider"radio 与本字段一一对应；REST API 在 `POST /api/v1/tasks` 请求体的 `llm` 字段里传，详见 [API 文档](backend/api.md) 和 README §REST API 示例。

## 5. 验证安装

### 5.1 后端健康检查

```bash
curl http://127.0.0.1:8000/health
# 预期输出：{"status": "ok"}
```

### 5.2 运行测试

```bash
# 后端测试
pytest

# 前端测试
cd frontend && npm test
```

### 5.3 端到端测试

```bash
conda activate docrestore
source .env

# 使用 PaddleOCR（默认）
python scripts/run_e2e.py \
  --input test_images \
  --output output/test \
  --paddle-server-url http://localhost:8119/v1

# 使用 DeepSeek-OCR-2
python scripts/run_e2e.py \
  --input test_images \
  --output output/test \
  --ocr-model deepseek/ocr-2
```

## 6. 生产部署

> 本节的 systemd + Nginx 配置是既有源码/服务器部署方式。面向独立发行 prefix 的生产入口、固定数据根、
> 同源 SPA、readiness 和安装校验以 [Linux 生产运行时与独立 staging 契约](linux-production-runtime.md)
> 为准；独立 prefix 不依赖 Nginx、Node、Vite、源码 checkout 或 Conda 激活命令。

### 6.1 后端（systemd）

创建 `/etc/systemd/system/docrestore.service`：

```ini
[Unit]
Description=DocRestore API
After=network.target

[Service]
Type=simple
User=docrestore
WorkingDirectory=/path/to/docrestore
Environment="PATH=/path/to/conda/envs/docrestore/bin"
ExecStart=/path/to/conda/envs/docrestore/bin/python -m uvicorn docrestore.api.app:create_app --factory --host 0.0.0.0 --port 8000
Restart=always

[Install]
WantedBy=multi-user.target
```

ppocr-server 由 EngineManager 自动管理，无需额外 systemd service。如果需要独立部署 ppocr-server（例如在专用 GPU 机器上），可额外创建一个 service：

```ini
[Unit]
Description=PaddleOCR GenAI Server
After=network.target

[Service]
Type=simple
User=docrestore
Environment="PATH=/path/to/conda/envs/ppocr_vlm/bin"
# 需要固定到某张 GPU 再设置（留空则让 vLLM 自行枚举所有可见 GPU）
# Environment="CUDA_VISIBLE_DEVICES=0"
ExecStart=/path/to/conda/envs/ppocr_vlm/bin/paddleocr genai_server --model_name PaddleOCR-VL-1.6-0.9B --backend vllm --port 8119
Restart=always

[Install]
WantedBy=multi-user.target
```

启动服务：

```bash
# 仅后端（ppocr-server 由 EngineManager 自动管理）
sudo systemctl enable docrestore
sudo systemctl start docrestore

# 如需独立部署 ppocr-server
sudo systemctl enable docrestore docrestore-ppocr
sudo systemctl start docrestore-ppocr docrestore
```

### 6.2 前端（Nginx）

构建前端：

```bash
cd frontend && npm run build
```

Nginx 配置：

```nginx
server {
    listen 80;
    server_name your-domain.com;

    root /path/to/docrestore/frontend/dist;
    index index.html;

    location / {
        try_files $uri $uri/ /index.html;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

## 7. 故障排查

### 7.1 GPU 相关

```bash
nvidia-smi                                              # GPU 可用性
nvcc --version                                          # CUDA 版本
python -c "import torch; print(torch.cuda.is_available())"  # PyTorch GPU 支持
```

### 7.2 依赖冲突

DeepSeek-OCR-2 环境中 vllm 和 transformers 版本冲突：
- vllm 0.8.5 要求 transformers ≥ 4.51
- DeepSeek-OCR-2 要求 transformers == 4.46.3
- 解决：先装 vllm，再强制降级 transformers（`setup_deepseek_ocr.sh` 已处理）

PaddleOCR 与 DeepSeek-OCR-2 依赖不兼容，因此使用独立 conda 环境隔离。

### 7.3 代理问题

如果系统设置了 `http_proxy`，curl 访问 localhost 会走代理导致超时：

```bash
# 方式一：curl 加参数
curl --noproxy localhost http://127.0.0.1:8000/health

# 方式二：设置环境变量（建议加到 .bashrc）
export no_proxy="localhost,127.0.0.1"
```

### 7.4 日志查看

```bash
# systemd 部署
journalctl -u docrestore -f

# 开发模式
tail -f logs/docrestore.log
```

## 8. 相关文档

- [系统架构](architecture.md)
- [后端架构](backend/README.md)
- [前端架构](frontend/README.md)
- [托管本地 LLM 路线（目标，尚未实现）](managed-local-llm-roadmap.md)
- [托管本地 LLM L1 详细设计（目标，尚未实现）](managed-local-llm-design.md)
- [Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md)
