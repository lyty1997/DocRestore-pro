<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# DocRestore

将一组文档屏幕拍摄照片（或 PDF）还原为原文格式的 Markdown 文档，并可按需导出为 docx / pdf / xlsx / pptx。

> **产品方向（设计阶段）**：DocRestore 将演进为移动优先的个人图书馆。每次快门同时保存系统相册，并
> 在同一局域网内后台同步到用户已配对的本地服务端；用户结束拍摄后得到多页连续、高保真的文档，再
> 决定是否录入个人知识库。首版不提供公网、NAT 穿透或中继；离开该局域网时保留加密待传队列。当前
> 版本仍是下述批量还原工具，目标能力和分阶段边界见
> [个人移动图书馆产品设计](docs/zh/personal-library-product.md)。DocRestore 不运营中继；未来远程接入
> 使用用户自管基础设施，专项边界见
> [移动连接与用户自托管远程接入设计](docs/zh/mobile-connectivity.md)。首个移动实现只支持 Android；
> HarmonyOS 等真实需求成立后另做兼容性评估，当前不开发 iOS。

**处理流程**：照片 / PDF 逐页渲染 → OCR → 清洗 → 去重合并 → PII 脱敏（可选） → LLM 精修 → 缺口补充 → Markdown 输出

**三种还原模式**（互斥三选一）：

| 模式 | 适用输入 | 产物 |
|------|---------|------|
| 文档模式（默认） | 书籍 / 论文 / 网页文档的屏摄照片或 PDF | `document.md`（含裁剪插图、公式、表格） |
| 代码模式 | IDE 代码截图 | 还原的源文件 + `files-index.json` + 语法诊断 |
| PPT 模式 | 幻灯片屏摄照片 | 逐页保序合并的 `document.md`（透视矫正 + 化学结构裁图） |

## 环境要求

- Linux（推荐 Ubuntu 20.04+）
- Python 3.11+，Node.js 18+
- NVIDIA GPU（运行 OCR 引擎；DeepSeek-OCR-2 需 ≥ 16GB 显存）
- LLM API Key（litellm 兼容：OpenAI / GLM / Claude / Gemini 等）

## 安装

```bash
git clone <repo-url> && cd docrestore

# 1. 后端环境（必需，无 GPU 依赖）
bash scripts/setup_backend.sh

# 2. OCR 引擎环境（至少安装一个）
bash scripts/setup_paddle_ocr.sh      # PaddleOCR（推荐）
bash scripts/setup_deepseek_ocr.sh    # DeepSeek-OCR-2（备用）

# 3. 前端
cd frontend && npm install && cd ..
```

> **中国大陆网络**：conda/pip 官方源会超时，改用国内镜像一键安装（零全局污染，
> 详见 [docs/zh/deployment.md §2.0](docs/zh/deployment.md)）：
> ```bash
> bash scripts/setup_cn.sh                  # 后端 + PaddleOCR，paddle 版本自动探测
> bash scripts/setup_cn.sh --with-frontend  # 连同前端 Node.js/npm 一并装
> ```
> 若实机配了科学上网代理，安装前先 `unset http_proxy https_proxy`（国内镜像不走代理）。

四个 conda 环境各司其职（详见 [docs/zh/deployment.md](docs/zh/deployment.md)）：

| 环境 | 用途 | GPU |
|------|------|-----|
| `docrestore` | 后端服务（FastAPI/litellm） | 否 |
| `ppocr_vlm` | PaddleOCR genai_server | 是 |
| `ppocr_client` | PaddleOCR worker | 否 |
| `deepseek_ocr` | DeepSeek-OCR-2 worker | 是 |

## 启动

```bash
# 一键启动（后端 + 前端）
bash scripts/start.sh all

# 查看完整帮助
bash scripts/start.sh --help
```

访问前端 http://localhost:5173（后端 API 在 http://127.0.0.1:8000/api/v1）。

> 后端默认 **fail-closed 鉴权**：首次访问前端需在「Token 设置」填入 device token（见下方 [访问鉴权](#访问鉴权token)）。

### 启动模式

| 模式 | 说明 |
|------|------|
| `all`（默认） | 同时启动后端 + 前端，等后端 lifespan 就绪后再拉前端 |
| `backend` | 仅启动后端（uvicorn + `docrestore.api.app`） |
| `frontend` | 仅启动前端（Vite dev server） |
| `ppocr-server` | 仅启动 PaddleOCR `genai_server`（vLLM 后端，独立进程） |
| `-h` / `--help` | 显示帮助 |

### 环境变量

可在命令前导出覆盖默认值：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `BACKEND_HOST` | `127.0.0.1` | 当前后端监听地址；非环回只供受控开发/迁移并需 token，目标手机端改走独立 HTTPS/mTLS 网关 |
| `BACKEND_PORT` | `8000` | 后端监听端口 |
| `FRONTEND_PORT` | `5173` | Vite dev server 端口 |
| `PPOCR_GPU_ID` | 留空 | 绑定 GPU 编号；留空则不导出 `CUDA_VISIBLE_DEVICES`，由 vLLM 自动枚举 + `gpu_detect.pick_best_gpu` 按显存挑卡 |
| `PPOCR_PORT` | `8119` | PaddleOCR `genai_server` 端口 |
| `PPOCR_MODEL` | `PaddleOCR-VL-1.6-0.9B` | PaddleOCR 模型名 |
| `DOCRESTORE_OCR_ACCELERATION_PROFILE` | `auto` | OCR 硬件自适应档位：`auto`/`manual`/`gpu_server`/`gpu_balanced`/`gpu_low`/`cpu`/`cpu_structure` |
| `DOCRESTORE_OCR_CPU_THREADS` | `0` | `cpu`/`cpu_structure` 的线程数；`0` 表示按逻辑核数自动（默认最多 16），可显式设更高 |

鉴权相关环境变量见下方 [访问鉴权](#访问鉴权token)。

示例：

```bash
BACKEND_PORT=8080 bash scripts/start.sh backend       # 后端改 8080
PPOCR_GPU_ID=1 bash scripts/start.sh ppocr-server     # 绑 GPU 1 启 OCR server
DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu DOCRESTORE_OCR_CPU_THREADS=8 bash scripts/start.sh backend  # 强制 CPU/basic OCR，使用 8 线程
DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu_structure DOCRESTORE_OCR_CPU_THREADS=16 bash scripts/start.sh backend  # 纯 CPU 保版面/插图质量档，建议系统内存 ≥16GB
FRONTEND_PORT=3000 bash scripts/start.sh frontend     # 前端改 3000
```

### 退出

`Ctrl+C` 触发优雅关闭：SIGTERM → 最长 20s 等 lifespan 跑完 OCR / vLLM 清理 → SIGKILL 兜底。连按两次 `Ctrl+C` 立即强杀所有子进程。

OCR 引擎由 `EngineManager` 按需管理：前端选择引擎并提交任务后，后端自动启动对应 worker（含 ppocr-server），切换引擎时自动释放旧引擎 GPU。

OCR 硬件自适应默认使用 `DOCRESTORE_OCR_ACCELERATION_PROFILE=auto`：高显存服务器走 `gpu_server` 高吞吐，12GB 级桌面卡走 `gpu_balanced`，低显存 GPU 走 `gpu_low`，无 GPU / 强制 CPU 走 `cpu`。`gpu_low` 和 `cpu` 会降级到 PaddleOCR basic，优先保证能跑。纯 CPU 机器若处理拍摄质量不佳、卷曲或需保留版面/插图的文档，应显式使用 `cpu_structure`；它不运行 VL 模型，采用 PP-StructureV3，当前单 worker 实测峰值约 6.4GB，部署按 **16GB 系统内存、16 线程**验收。若需完全保留手写 OCR 参数，设为 `manual`。修改该变量后需重启后端。

前端“曲面书页畸变矫正”默认关闭。屏幕拍摄、平整纸页、扫描件和规范 PDF 等电子文档都应保持
关闭；手机/相机拍摄且纸页明显卷曲时才考虑开启。请先手动裁到单页正文；若开启后出现首字/页末缺失，
应关闭后重试。该开关使用 UVDoc 非线性重映射，误用于平面内容可能拉伸或裁掉页边文字。
`cpu`/`gpu_low` 的 basic OCR 不支持此开关；纯 CPU 需要先使用 `cpu_structure`（建议系统内存 ≥16GB）。

`cpu_structure` 与同管线的 GPU structure 共用一套内容级验证参数：
`text_det_thresh=0.4`、`text_det_box_thresh=0.3`、`text_det_unclip_ratio=1.1`、
`text_det_limit_side_len=3072`、`text_det_limit_type=max`。这个 3072 只限制文本 detector，
不会把 layout 或显式开启后的 UVDoc 整页输入统一降到 3072。

启动后可查询当前实际命中的档位和参数：

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8000/api/v1/ocr/status | jq
```

重点看 `resolved_ocr_acceleration_profile`、`ocr_acceleration_reason`、`paddle_pipeline`、`paddle_use_doc_unwarping`、`ocr_batch_size`、`ocr_cpu_threads`、`gpu_memory_utilization`、`max_model_len`。详细说明见 [docs/zh/deployment.md](docs/zh/deployment.md#4-ocr-引擎配置)。

> 若系统设置了 `http_proxy`，访问 localhost 需先 `export no_proxy="localhost,127.0.0.1"`。

## 访问鉴权（Token）

后端**默认 fail-closed**：服务永不以未鉴权状态对外可达。Token 按优先级三选一（`backend/docrestore/api/auth.py`）：

1. **显式 token**：设 `DOCRESTORE_API_TOKEN=<自定义token>`，用于当前受控 API/开发访问；不是目标移动
   配对凭据。
2. **无鉴权逃生口**：设 `DOCRESTORE_ALLOW_INSECURE=1`，仅供本机调试，且 bind 守卫**只允许绑定环回地址**（`127.0.0.1`/`::1`）。
3. **默认**：自动生成强随机 **device token** 并持久化到 `~/.config/docrestore/device_token`（POSIX，0600 权限；Windows 为 `%APPDATA%\docrestore\device_token`），重启复用。

### 首次访问怎么拿 token

```bash
# 读取默认 device token（服务端启动日志也会打印此路径，不打印 token 值）
cat ~/.config/docrestore/device_token
```

把它填进当前 Web 前端「Token 设置」即完成当前 API 鉴权。目标移动端尚未实现，将使用一次性扫码、服务
身份 pinning 和逐设备 mTLS，不复用该长期共享 token；见
[移动连接设计](docs/zh/mobile-connectivity.md)。前端可先请求免鉴权的 `GET /api/v1/auth/info` 判断是否
需要 token 及其来源（`token_source`，**绝不返回 token 值**）。

### 请求携带方式

| 场景 | 携带方式 |
|------|---------|
| HTTP（含 REST API / 下载） | `Authorization: Bearer <token>`，或 `?token=<token>` query（`<img>`/`<a>` 等无法设 Header 时） |
| WebSocket（实时进度） | 仅 `?token=<token>`（浏览器原生 WS API 不支持自定义 Header） |
| 存活探针 `GET /api/v1/healthz` | 免鉴权（供启动脚本 / 监控探测） |

| 鉴权环境变量 | 说明 |
|-------------|------|
| `DOCRESTORE_API_TOKEN` | 显式静态 token（非空即启用，优先级最高） |
| `DOCRESTORE_ALLOW_INSECURE` | `1/true/yes/on` 开启无鉴权模式（仅允许绑环回，否则拒启） |
| `DOCRESTORE_BIND_HOST` | 传给 bind 守卫的实际绑定地址；`start.sh` 已自动按 `BACKEND_HOST` 注入 |

## 配置

### LLM 接入

LLM 精修通过 [litellm](https://docs.litellm.ai/) 调用，支持 **云端** 和 **本地** 两种 provider。

#### 模式 A：云端（默认）

调用 OpenAI / GLM / Claude / Gemini / 中转站等任意 OpenAI 兼容服务。在项目根创建 `.env`：

```bash
# 选其一即可（litellm 按 model 名自动选 key）
OPENAI_API_KEY=sk-xxx
GLM_API_KEY=sk-xxx
GEMINI_API_KEY=sk-xxx

# 走中转站时另外指定 base
OPENAI_API_BASE=https://your-proxy/v1
```

云端模式额外会调一次 LLM 做 PII 实体识别（人名/机构名），与 regex 脱敏叠加。

#### 模式 B：本地（数据不出本地）

接入任意 OpenAI 兼容的本地服务，例如：

| 后端 | 启动示例 | api_base |
|------|---------|----------|
| ollama | `ollama serve` + `ollama pull qwen2.5:14b` | `http://localhost:11434/v1` |
| vLLM | `vllm serve Qwen/Qwen2.5-14B-Instruct --port 8001` | `http://localhost:8001/v1` |
| llama.cpp | `llama-server -m model.gguf --port 8080` | `http://localhost:8080/v1` |

不需要在 `.env` 里设 API Key（留空或随便填即可）。本地模式下 PII 实体识别会跳过，只跑 regex 脱敏，**数据不会发送到任何外部服务**。

#### 在哪里配 provider

- **前端 UI**：任务表单 → "LLM 精修配置" 展开 → "Provider" radio（云端 API / 本地服务），同行下方填 `Model Name` / `API Base URL` / `API Key`，可勾"记住配置"持久化到 localStorage
- **REST API**：在请求体的 `llm` 字段里传，示例见下方
- **配置文件**：`backend/docrestore/pipeline/config.py::LLMConfig` 改默认值，或挂 yaml 注入

### 其它运行时配置

通过 `PipelineConfig`（`backend/docrestore/pipeline/config.py`，pydantic BaseModel）控制：

- `OCRConfig` — 引擎选择、GPU id、图片预处理、侧栏过滤
- `DedupConfig` — 行级模糊匹配阈值、重叠上下文行数
- `LLMConfig` — provider（cloud/local）、模型、API 地址、分段大小、截断检测、全局并发上限（`max_concurrent_requests`）、统一精修总开关（`enable_refine`，文档 / 代码 / PPT 三模式共用）
- `OutputConfig` / `PIIConfig` — 输出格式、PII 脱敏
- `CodeRestoreConfig` — 代码模式开关、二级列 OCR、上下文根目录
- `PowerPointRestoreConfig` — PPT 模式开关、透视矫正
- `PdfRenderConfig` — PDF 逐页渲染 DPI、页数上限（默认 500）、降采样长边
- `ContentCropConfig` — 文档模式正文区自动裁剪（去左右侧栏 / 顶部 UI，仅文档模式生效）

字段说明详见 [docs/zh/backend/data-models.md](docs/zh/backend/data-models.md)。

## 使用

### Web 前端

启动后访问 http://localhost:5173：
- 上传图片 / PDF 或选择服务器路径创建任务，表单里选文档 / 代码 / PPT 模式
- WebSocket 实时进度（OCR / 清洗 / 精修 / 输出）
- Markdown 预览（多文档子文档切换）+ Tiptap 所见即所得编辑器人工精修 + 导出下载（zip / docx / pdf / xlsx / pptx）
- 光标 ↔ 原图 bbox 高亮联动、版面全览叠加层（彩色分类框 + 阅读序角标）、编辑模式手动重截插图（矩形 / 四角透视校正）
- 代码模式任务可查看 `files-index.json`、源文件、来源图片、实时诊断标注和源图放大镜
- 任务历史：分页、状态筛选、取消 / 重试 / 删除

### 命令行（端到端）

```bash
conda activate docrestore && source .env
python scripts/run_e2e.py \
  --input test_images \
  --output output/test \
  --ocr-model paddle-ocr/ppocr-v4
```

### REST API

完整接口契约见 [docs/zh/backend/api.md](docs/zh/backend/api.md)，示例：

```bash
# 默认 device token 鉴权：所有 REST / 下载请求都需带 token（无鉴权模式可省略）
TOKEN=$(cat ~/.config/docrestore/device_token)

# 最小创建任务（用 .env / yaml 里的 LLM 默认值）
curl -X POST http://localhost:8000/api/v1/tasks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"image_dir": "/path/to/images", "output_dir": "/path/to/output"}'

# 指定云端 LLM
curl -X POST http://localhost:8000/api/v1/tasks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "image_dir": "/path/to/images",
    "output_dir": "/path/to/output",
    "llm": {
      "provider": "cloud",
      "model": "openai/gpt-4o-mini",
      "api_base": "https://your-proxy/v1",
      "api_key": "sk-xxx"
    }
  }'

# 切到本地 LLM（ollama 示例：API Key 可省略）
curl -X POST http://localhost:8000/api/v1/tasks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "image_dir": "/path/to/images",
    "output_dir": "/path/to/output",
    "llm": {
      "provider": "local",
      "model": "openai/qwen2.5:14b",
      "api_base": "http://localhost:11434/v1"
    }
  }'

# 切换还原模式：文档为默认，代码 / PPT 分别传 code.enable / ppt.enable（三选一）
#   "code": {"enable": true}   # 代码模式
#   "ppt":  {"enable": true}   # PPT 模式
# image_dir 里放 .pdf 会自动逐页渲染（一批要么全图要么全 PDF）

# 下载 zip 结果（默认含 document.md + 裁剪插图）
curl -O -H "Authorization: Bearer $TOKEN" \
  http://localhost:8000/api/v1/tasks/{task_id}/download

# 额外导出多格式（打进同一个 zip）
curl -O -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v1/tasks/{task_id}/download?formats=docx,pdf,xlsx,pptx"
```

> `model` 名前缀建议保留 `openai/`：本地服务都走 OpenAI schema，加上前缀避免 litellm 因不识别厂商而报 `LLM Provider NOT provided`。后端 `_normalize_model_id` 在 `api_base` 非空时也会自动兜底。

## 输出说明

```
output_dir/
├── {文档标题}/              # 每个文档组一个子目录（单文档时退化为一组）
│   ├── document.md         # 还原后的 Markdown
│   └── images/             # 裁剪插图
└── {stem}_OCR/             # 各照片 OCR 中间结果（原始文本 + grounding 裁剪图）
```

无法自动补全的内容缺口会在 Markdown 中插入 GAP 标记，附带原图文件名。多格式导出（docx / pdf / xlsx / pptx）在下载时按需从 `document.md` 生成，缓存在各文档目录的 `.exports/` 下。

## 开发与测试

```bash
conda activate docrestore

# 后端检查
ruff check backend/
mypy --strict backend/docrestore/
pytest

# 前端检查与测试
cd frontend && npm run lint && npm test
```

## 项目结构

```
docrestore/
├── backend/docrestore/   # 后端（api / ocr / processing / llm / privacy / pipeline / persistence / output）
├── frontend/             # 前端（React 19 + Vite + TypeScript strict）
├── scripts/              # 安装 / 启动 / 端到端脚本
├── tests/                # 后端测试
└── docs/                 # 设计文档（架构 / 部署 / 后端 / 前端 / 进度）
```

## 文档 / Documentation

- [中文文档](docs/zh/README.md) | [English Docs](docs/en/README.md)
- [系统架构](docs/zh/architecture.md) | [Architecture](docs/en/architecture.md)
- [部署指南](docs/zh/deployment.md) | [Deployment](docs/en/deployment.md)
- [后端文档](docs/zh/backend/README.md) | [Backend](docs/en/backend/README.md)
- [前端文档](docs/zh/frontend/README.md) | [Frontend](docs/en/frontend/README.md)
- [开发进度](docs/zh/progress.md)

**功能专题（中文）**：[PDF 输入](docs/zh/pdf-mode.md) · [PPT 还原](docs/zh/ppt-mode.md) · [PPT 版面导出](docs/zh/ppt-layout-export.md) · [多格式导出](docs/zh/export-mode.md) · [光标↔bbox 高亮](docs/zh/cursor-bbox-highlight.md) · [代码源图放大镜](docs/zh/code-source-magnifier.md) · [正文区裁剪](docs/zh/doc-content-crop.md)

## 许可状态 / License status

DocRestore Pro 是混合许可的闭源商业软件。除文件头、
[开源来源记录](OPEN_SOURCE_PROVENANCE.md)和
[第三方声明](THIRD_PARTY_NOTICES.md)明确列出的 Apache-2.0 基线及第三方组件外，DocRestore Pro
的私有期自研代码与修改适用
[`LicenseRef-DocRestore-Commercial`](LICENSES/LicenseRef-DocRestore-Commercial.txt)，保留所有权利。
仅取得本仓库或源码副本不会自动获得使用、复制、修改或分发专有材料的许可。

截至
[`19ca6b1`](https://github.com/lyty1997/DocRestore/tree/19ca6b1444758d076d5c3e66b78f68d0066a4694)
的历史公开版本继续按 Apache License 2.0 提供，既有开源权利不受本次迁移影响。许可证作用域以根
[`LICENSE`](LICENSE)为准；正式对外发行仍须先完成第三方依赖清单、发行物 SBOM 与经律师审核的 EULA。
完整边界和发行门禁见
[开源基线与商业闭源边界](docs/zh/commercial-boundary.md)。
