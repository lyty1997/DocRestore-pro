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

# API 层（api/）

## 1. 职责

API 层对外暴露 REST API 与 WebSocket：

- 创建任务（异步执行）
- 查询任务状态与进度
- 获取最终结果（markdown + 输出路径）
- 下载单任务结果 zip（`document.md` + `images/`）
- 受限静态资源访问（白名单 + 路径穿越防护）
- 代码模式文件索引、源文件读取/保存和编辑态实时诊断

API 层只依赖 Pipeline 层（调度/任务管理/结果模型），不直接依赖 OCR/处理/LLM/输出等内部实现细节。

[个人图书馆 API 设计](../wiki-rag.md#71-本地-api-草案)单独定义处理前策略、暂存、准入、
逐字校对与主题库管理。搜索、问答和 CLI 共享 [`##` 标签范围](../wiki-rag.md#65-用主题标签限定搜索)。
检索后按本轮 `scope_ref` 读取原文、证据和反链，每次复核有效授权。当前任务和上传 API 不提供
这些端点，现有设备令牌不直接授予 Agent。
[暂存和录入契约](../wiki-rag-admission.md#3-暂存期限和处置)从暂存成功发布起算 30 天默认期限，
独立于现有上传会话。本人可在空浏览器中从[暂存列表](../wiki-rag-admission.md#31-重启后找回未决定项)
续办。录入仅采用本人确认的实际保留清单。命中与证据分别续查，均须校验原范围。
[范围与分页](../wiki-rag-retrieval.md#21-确定本轮能读什么)和[外部适配](../wiki-rag-integration.md)
要求检索、发送和交付前分次复核。计划中的只读桥与工作台分开鉴权。

## 2. 文件清单

| 文件 | 职责 |
|---|---|
| `api/app.py` | FastAPI 应用创建、生命周期管理、PipelineScheduler 注入、异常处理器注册 |
| `api/routes.py` | REST/WS 路由定义（业务路由 + `health_router` 存活探针 + `ws_router` 进度） |
| `api/schemas.py` | Pydantic 请求/响应模型 |
| `api/upload.py` | 上传会话路由（`/uploads`）与会话生命周期管理 |
| `api/auth.py` | 设备令牌鉴权（`require_auth` / `require_auth_ws`、token 配对） |
| `api/errors.py` | 结构化错误码 `APIErrorCode` + `ApiBusinessError` + 异常处理器（`{code, detail, params}`） |
| `api/url_guard.py` | 出网 URL 白名单校验（SSRF 防护，#33） |
| `api/log_redaction.py` | 日志脱敏（避免密钥/token 泄漏到日志） |

## 3. 对外接口（/api/v1）

### 3.1 FastAPI 应用（api/app.py）

```python
def create_app(config: PipelineConfig | None = None) -> FastAPI:
    """创建 FastAPI 应用。

    - lifespan/startup：初始化 Pipeline（可能加载 OCR 模型）
    - shutdown：按依赖顺序逐项释放资源；单步失败不跳过后续步骤，最终传播最早异常
    """
    app = FastAPI(title="DocRestore", version="0.1.0")
    app.include_router(router, prefix="/api/v1")
    return app
```

production lifecycle 额外执行 fail-closed 约束：启动段失败时只记录稳定码
`RUNTIME_START_FAILED`，不得把异常正文、绝对路径或 traceback 写入生产日志；开发入口仍保留 traceback
供定位。应用资源关闭使用 `api.app.PRODUCTION_SHUTDOWN_STEP_TIMEOUT_SECONDS` 定义的逐步骤有界等待，
某一步超时或异常仍继续释放后续资源，production 日志只包含稳定码 `RUNTIME_SHUTDOWN_FAILED` 与固定步骤名。
该常量只约束 FastAPI lifespan 内的资源关闭，不复用、也不替代 Uvicorn 的连接级 graceful shutdown
配置。production host 强制启用 ASGI lifespan。Uvicorn 会把应用发出的
`lifespan.shutdown.failed` 收敛为 server 状态后正常返回；若 lifespan task 在发送该消息前异常退出，则只置
`error_occurred`。host 必须在 `Server.run()` 返回后同时检查这些状态：startup 失败映射
`RUNTIME_START_FAILED`，shutdown failed 或已启动后的 lifespan error 映射
`RUNTIME_SHUTDOWN_FAILED` 并非零退出，不能仅凭 `server.started` 把清理失败误报为成功。

device token 文件是鉴权边界，不按普通配置文件读取或覆盖。已有文件必须是不经过 symlink 的单链接普通文件；
POSIX 下 owner 必须是当前进程用户、mode 必须为 `0600`，内容必须满足生成器的 URL-safe 长度与字符集。
读取通过 `O_NOFOLLOW` + `fstat` 在同一 descriptor 上复核；异常类型、权限或内容一律 fail-closed，不能把
不安全文件当作“不存在”后回退内存 token。轮换在进程内串行，使用同目录随机 `O_EXCL` 临时文件，完整写入并
执行 file `fsync` 后原子替换，再 directory `fsync`；任一步失败不得让磁盘 token 与进程内 token 静默分叉，
API 只返回稳定失败原因，不回显路径或底层异常正文。

### 3.2 数据结构（api/schemas.py）

API 层使用 pydantic `BaseModel`（同源：请求侧 `*Request` + 响应侧 `*Response`）。以下按主题分组列出关键 schema；完整字段以 `backend/docrestore/api/schemas.py` 为准。

**请求级配置覆盖**（`CreateTaskRequest` 的可选子对象 `llm` / `ocr` / `pii` / `code` / `ppt`，所有字段均可选，未填写则继承服务启动默认值）：

```python
class LLMConfigRequest(BaseModel):
    provider: Literal["cloud", "local"] | None = None
    model: str | None = None
    api_base: str | None = None
    api_key: str | None = None
    max_chars_per_segment: int | None = None
    code_refine_mode: str | None = None
    enable_refine: bool | None = None

class OCRConfigRequest(BaseModel):
    # 安全约束（#32 / #33）：基础设施字段绝不在此暴露。paddle_python /
    # *_worker_script 可控 = 任意本地二进制执行（RCE）；paddle_server_url /
    # paddle_server_model_name 可控 = 把页面图 POST 到攻击者/内网地址（SSRF +
    # 数据外泄）。这些只由服务端配置注入、不接受请求级覆盖；routes 合成时另有
    # _OCR_SAFE_OVERRIDE_ALLOW allowlist（默认拒绝）做 sink 兜底，非白名单键静默丢弃。
    model: str | None = None               # 如 "paddle-ocr/ppocr-v4" / "deepseek/ocr-2"
    gpu_id: str | None = None              # CUDA_VISIBLE_DEVICES
    exclude_images: list[str] | None = None  # 任务级排除的输入图（相对 image_dir）
    enable_content_crop: bool | None = None  # 文档照片自动正文裁剪；默认 true，可按任务关闭
    paddle_pipeline: Literal["basic", "vl", "structure"] | None = None
    paddle_use_doc_unwarping: bool | None = None  # 默认 false；文档照片固定关闭
    paddle_ocr_timeout: int | None = None

class CustomSensitiveWord(BaseModel):
    word: str
    code: str | None = None                # 为空则使用 custom_words_placeholder

class PIIConfigRequest(BaseModel):
    enable: bool | None = None
    # 兼容 list[str]（纯字符串）和 list[CustomSensitiveWord]（对象）两种写法
    custom_sensitive_words: list[CustomSensitiveWord] | list[str] | None = None

class CodeRestoreConfigRequest(BaseModel):
    enable: bool | None = None
    output_files_dir: str | None = None
    secondary_column_ocr: bool | None = None
    secondary_column_ocr_scale: int | None = None
    secondary_column_ocr_padding_px: int | None = None
    secondary_column_ocr_contrast: float | None = None
    secondary_column_ocr_sharpness: float | None = None
    context_root: str | None = None
```

路由 `_to_custom_words()` 统一将两种形态转为 `list[CustomWord]`，写入 `pii_override`。

**任务生命周期**：

```python
class CreateTaskRequest(BaseModel):
    image_dir: str
    output_dir: str | None = None
    llm: LLMConfigRequest | None = None
    ocr: OCRConfigRequest | None = None
    pii: PIIConfigRequest | None = None
    code: CodeRestoreConfigRequest | None = None
    ppt: PowerPointRestoreConfigRequest | None = None   # PPT 还原模式（与 code 互斥），见 ppt-mode.md
    # 手动裁剪框（图名 → 框，原图坐标系）：文档/代码/PPT 图片模式共用；某页有框时
    # 直接按框处理并跳过该页的模式专用自动预处理。全图框是显式保持原图的 no-op sentinel；
    # 没有框则交还所属模式自动链路。字段契约见 doc-content-crop.md。
    crop_boxes: dict[str, CropBox] | None = None

class ProgressResponse(BaseModel):
    stage: str; current: int; total: int; percent: float; message: str

class TaskResponse(BaseModel):
    task_id: str
    status: str                            # pending / processing / completed / failed
    progress: ProgressResponse | None = None
    error: str | None = None

class ActionResponse(BaseModel):
    task_id: str; message: str = ""

class UpdateMarkdownRequest(BaseModel):
    markdown: str

class UpdateMarkdownResponse(ActionResponse):
    markdown: str | None = None
    page_names: list[str] | None = None

class UpdateCodeFileRequest(BaseModel):
    content: str

class DiagnoseCodeFileRequest(BaseModel):
    file_path: str
    content: str
```

**任务结果（多子目录兼容）**：

```python
class TaskResultResponse(BaseModel):
    task_id: str
    output_path: str
    markdown: str
    doc_title: str = ""                    # 文档标题（取首个标题）
    doc_dir: str = ""                      # 相对 task.output_dir 的子目录名
    page_names: list[str] | None = None    # 当前 Markdown 内可核对的独立页标

class TaskResultsResponse(BaseModel):
    task_id: str
    results: list[TaskResultResponse]      # process_tree 多子目录可产生 >1 项
```

**任务列表（持久化，分页）**：

使用任务库时，列表状态、分册数与总条数取自同一次已提交的读取。
结果持久化期间可能暂时晚于本会话的任务详情，不能提前显示随后回滚的状态或分册。

```python
class TaskListItem(BaseModel):
    task_id: str; status: str
    image_dir: str; output_dir: str
    error: str | None = None
    created_at: str
    result_count: int = 0                  # 该任务产出的子文档数量

class TaskListResponse(BaseModel):
    tasks: list[TaskListItem]
    total: int; page: int; page_size: int  # page_size 上限 100
```

**来源选择（本地上传 / 服务器文件）**：

```python
class DirEntry(BaseModel):
    name: str
    is_dir: bool
    size_bytes: int | None = None          # is_dir=False 时携带
    image_count: int | None = None         # is_dir=True 时可选携带

class BrowseDirsResponse(BaseModel):
    path: str
    parent: str | None = None
    entries: list[DirEntry]                # 当 include_files=True 时包含文件

class StageServerSourceRequest(BaseModel):
    paths: list[str]                       # 绝对路径，上限 5000 项
class StageServerSourceResponse(BaseModel):
    image_dir: str                         # 由临时目录 + 符号链接组成
    file_count: int

class SourceImagesResponse(BaseModel):
    task_id: str
    images: list[str]
```

**代码模式文件与诊断**：

```python
class CodeDiagnosticItemResponse(BaseModel):
    line: int
    column: int = 0
    severity: str = "error"
    category: str = "syntax"          # syntax / semantic / dependency
    code: str = ""                    # 如 parse_error / missing_include
    message: str = ""
    source: str = ""                  # parser/tool 名

class CodeDiagnosticResponse(BaseModel):
    path: str
    language: str
    status: str                        # syntax_clean / syntax_dirty / dependency_dirty / ...
    category: str
    summary: str = ""
    failing_lines: list[int] = []
    syntax_errors: int = 0
    semantic_errors: int = 0
    dependency_errors: int = 0
    items: list[CodeDiagnosticItemResponse] = []
    tool: str = ""
    duration_ms: int = 0
```

**分片上传会话**（前端 `FileUploader` 流程使用）：

```python
class UploadSessionResponse(BaseModel):
    session_id: str
    max_file_size_mb: int
    allowed_extensions: list[str]

class UploadFilesResponse(BaseModel):
    session_id: str
    uploaded: list[str]
    total_uploaded: int
    failed: list[str]

class UploadFileItem(BaseModel):
    session_id: str; file_id: str
    filename: str; relative_path: str
    size_bytes: int; created_at: str

class UploadSessionFilesResponse(BaseModel):
    session_id: str
    files: list[UploadFileItem]

class UploadSessionFileDeleteResponse(BaseModel):
    session_id: str; file_id: str
    remaining_count: int

class UploadCompleteResponse(BaseModel):
    session_id: str
    image_dir: str
    file_count: int
    total_size_bytes: int
```

**OCR 引擎按需预热**（前端 TaskForm "预加载引擎" 按钮使用）：

```python
class OCRWarmupRequest(BaseModel):
    model: str | None = None    # 省略时使用服务端 canonical default
    gpu_id: str | None = None   # 为 None 时后端 pick_best_gpu 自动选
    paddle_pipeline: Literal["basic", "vl", "structure"] | None = None
    paddle_use_doc_unwarping: bool | None = None

class OCRStatusResponse(BaseModel):
    current_model: str
    default_model: str          # 服务端 canonical default，不随上一笔任务漂移
    available_providers: list[str]  # 当前制品实际可用的 canonical provider
    current_gpu: str
    current_gpu_name: str = "" # 可读型号，便于前端显示
    is_ready: bool       # _engine.is_ready
    is_switching: bool   # _switch_lock.locked()
    paddle_pipeline: str = ""          # 当前 worker 实际 pipeline
    default_paddle_pipeline: str = ""  # 服务端文档任务默认 pipeline
    paddle_use_doc_unwarping: bool = False

class GPUInfoResponse(BaseModel):
    index: str
    name: str
    memory_total_mb: int
    memory_free_mb: int | None = None
    compute_capability: str | None = None

class GPUListResponse(BaseModel):
    gpus: list[GPUInfoResponse]
    recommended: str | None = None
```

### 3.3 路由（api/routes.py + api/upload.py）

端点总览：

| 方法 | 路径 | 描述 |
|---|---|---|
| `GET` | `/tasks?status=&page=&page_size=` | 分页列出任务（`status` 过滤，`page_size` 上限 100） |
| `POST` | `/tasks` | 创建任务并立即启动 |
| `GET` | `/tasks/{id}` | 查询任务状态 |
| `GET` | `/tasks/{id}/result` | 单文档结果（多文档时返回首项） |
| `GET` | `/tasks/{id}/results` | 多文档结果列表（`TaskResultsResponse`） |
| `GET` | `/tasks/{id}/result.json?detail=full\|content` | 首个子文档机器可读结构化 JSON（#5，对外对接） |
| `GET` | `/tasks/{id}/results/{result_index}/result.json?detail=` | 按索引取子文档结构化 JSON（多文档） |
| `PUT` | `/tasks/{id}/results/{result_index}` | 更新指定子文档 Markdown（按索引定位，人工精修） |
| `GET` | `/tasks/{id}/assets/{asset_path:path}` | 受限资源访问（白名单 + 路径穿越防护） |
| `GET` | `/tasks/{id}/files-index` | 读取代码模式 `files-index.json`；非代码模式或未完成返回 404 |
| `GET` | `/tasks/{id}/files/{file_path:path}` | 读取代码模式 `files/` 下已有源文件文本 |
| `PUT` | `/tasks/{id}/files/{file_path:path}` | 保存代码模式已有源文件，并同步 `files-index.json` 行数摘要 |
| `POST` | `/tasks/{id}/code-diagnostics` | 对代码模式源文件草稿做只读实时诊断，不保存文件 |
| `GET` | `/tasks/{id}/download?formats=docx,pdf` | 下载任务结果 zip（含多文档子目录）；可选 `formats` 白名单额外导出 docx/pdf 打进 zip（缺依赖 fail-closed），不带则纯 markdown |
| `GET` | `/tasks/{id}/quality` | 读取质量报告 `.quality_report.json` |
| `GET` | `/tasks/{id}/layout` | 文档模式版面叠加数据（前端块高亮/裁剪定位） |
| `GET` | `/tasks/{id}/code-layout` | 代码模式版面叠加数据 |
| `GET` | `/tasks/{id}/processed-image` | 按逐页 geometry reference 获取 bbox 底图；原图 ref 在 `/layout` 读取期重验当前源图 hash/OpenCV 尺寸，输出图重验受限路径/hash/尺寸；无新清单的旧任务才按 `.ocr_processed`、透视矫正图、content crop 依次探测 |
| `POST` | `/tasks/{id}/crop-figure` | 对结果内插图按框二次裁剪 |
| `GET` | `/tasks/{id}/source-images` | 列出任务输入图片文件名 |
| `GET` | `/tasks/{id}/source-images/{filename:path}` | 获取任务输入源图片文件 |
| `POST` | `/tasks/{id}/cancel` | 取消运行中的任务 |
| `POST` | `/tasks/{id}/retry` | 重试失败的任务（创建新任务，**新 output_dir**，从头跑） |
| `POST` | `/tasks/{id}/resume` | 在仍持有完整输出目录时继续失败任务。新任务复用原目录，OCR 校验输入与缓存后跳过命中页。LLM 按段核对缓存，隐私模式使用独立目录 |
| `DELETE` | `/tasks/{id}` | 删除任务及产物 |
| `POST` | `/tasks/cleanup` | 批量清理终态任务（仅允许 `completed` / `failed`）|
| `WS` | `/tasks/{id}/progress` | WebSocket 进度推送（受 `require_auth_ws` 保护） |
| `GET` | `/filesystem/dirs?path=&include_files=` | 服务器目录浏览 |
| `POST` | `/sources/server` | 将服务器文件 stage 为 `image_dir`（符号链接，上限 5000） |
| `POST` | `/uploads` | 创建上传会话 |
| `POST` | `/uploads/{sid}/files` | 上传一批文件（支持 `paths` 保留相对路径） |
| `GET` | `/uploads/{sid}/files` | 列出会话内文件 |
| `GET` | `/uploads/{sid}/files/{fid}` | 预览会话内单个文件 |
| `DELETE` | `/uploads/{sid}/files/{fid}` | 删除会话内单个文件 |
| `POST` | `/uploads/{sid}/complete` | 完成会话，返回可用于 `image_dir` 的临时目录 |
| `POST` | `/crop/detect` | 列出原图相对名和尺寸，供用户画框。兼容旧请求字段 `suggest`，每页初始 `box` 为空。自动裁图在任务内执行。 |
| `GET` | `/crop/image` | 获取裁剪预览图；按未跟随软链的词法路径校验 `image_dir` 边界，拒绝绝对路径、`..` 和中间级链接，仅允许最终文件为软链；链接名与真实目标均须为图片后缀，目标须为普通文件 |
| `GET` | `/ocr/status` | OCR 引擎就绪状态 |
| `POST` | `/ocr/warmup` | 预热 OCR 引擎（首图前加载模型） |
| `GET` | `/gpus` | 列出可用 GPU |
| `GET` | `/ner/status` | 本地 NER 后端就绪状态 |
| `POST` | `/ner/setup` | 一键安装本地 NER 环境（触发 pip / spacy download 子进程，见 pii-local-ner.md） |
| `GET` | `/ner/setup/status` | 查询 NER 安装进度 |
| `GET` | `/auth/info` | 鉴权信息（是否需要 token、token 来源）；`include_in_schema=False`、`health_router` 不挂鉴权 |
| `POST` | `/auth/token` | 配对/写入设备令牌 |
| `DELETE` | `/auth/token` | 撤销设备令牌 |
| `GET` | `/healthz` | 存活探针；`include_in_schema=False`、`health_router` 不挂鉴权，供启动脚本/监控探测 |
| `GET` | `/runtime/readiness` | 仅 production runtime 挂载；使用 Bearer 鉴权，只有 OCR/版本握手完成的 `ready` 返回 200，其余状态返回 503 |

> 路由分三组：业务路由（`router`，挂 `require_auth` 统一鉴权）、`ws_router`（WS，用 `require_auth_ws`）、`health_router`（`/healthz`、`/auth/info`，不挂鉴权且 `include_in_schema=False`）；上传路由在 `api/upload.py` 的 `upload_router`。完整签名与响应模型以 `routes.py` / `upload.py` 及 OpenAPI（`/docs`）为准。

`/healthz` 只表达 HTTP 进程存活，不能证明后台 OCR warmup 已完成。独立 production prefix 的启动方必须轮询
`/runtime/readiness` 并校验稳定码、build/protocol/component/model 版本；固定 schema 见
[Linux 生产运行时](../linux-production-runtime.md) §5。

代码模式的 `/tasks/{id}/code-layout` 与 `/processed-image` 共用 `.ocr_geometry` 权威清单。新任务存在该目录
时，layout 返回前逐页验证 original/output ref 的路径、SHA-256、OpenCV 解码尺寸与 `input` 坐标系，并
检查每行 bbox 非退化且落在对应 ref 的解码尺寸内；任一页 unavailable、缺失、损坏或越界即 404，不回退
旧目录或原图后继续暴露 bbox。仅无权威目录的历史任务保留兼容行为。
索引与行框共用 `来源页.colN`。隔离页使用 `./scan.png.col0` 等带扩展名标识，
只在分册内按完整文件名查表。历史 `scan.col0` 需要唯一对应一张图片才允许反查。
新交付按索引绑定分别检查源码、索引字段与行框摘要，`/code-layout` 仅返回三者一致的文件，
全部缺失或失配时返回 404。旧交付无绑定时仍可使用历史行框，手改后撤下对应文件的行框。

#### POST /api/v1/tasks — 创建任务

- 行为：创建任务记录 → `asyncio.create_task(run_task(...))` 异步运行 → 立即返回 `TaskResponse`
- 可选字段 `llm`、`ocr`、`pii` 覆盖服务启动时的配置。路由合成完整快照，任务与续跑沿用同一请求选择。
- 文档照片固定使用画布预处理、PP 版面识别、PaddleOCR-VL 与成稿核验。创建、重试和续跑时，
  若选中的照片配置了其他引擎、其他 Paddle pipeline、UVDoc 或 VL 二次裁图，API 在登记任务前返回
  `400 OCR_OPTION_UNSUPPORTED`。代码、PPT、PDF 渲染页和直接解析的 PPTX 各按原有输入契约处理。
- `ocr.enable_content_crop=false` 让无手动框的照片保留全幅。指定 `crop_boxes` 的照片以原图像素框作为
  此页画布。两者都经过 PP、VL 和成稿核验。`ppt.rectify` 控制 PPT 透视矫正，`code.secondary_column_ocr` 控制代码栏识别增强。
- 文档照片在质量报告写入本轮核验摘要、任务登记成功结果后开放正文、插图和导出。批量 ZIP 只收录可交付的分册。
  运行中可从 `/tasks/{id}/quality` 查看核验状态。核验已完成且仍有待复核线索时，成稿可读并附线索数量。
  未认领或已被替代的任务不能读取报告。认领后首份报告发布前返回空列表。
  终态公布后可立即读取已交付结果，包括部分失败批次的成功分册。
  已登记分册后，质量接口只汇总本任务的分册报告，私有输出仍先核验全树。
  PPTX 直解析的插图、ZIP 与资料库共用本轮抽取清单，旧图片即使仍在磁盘也不参与交付。

请求示例：

```json
{
  "image_dir": "/path/to/images",
  "output_dir": "/path/to/output",
  "llm": {
    "model": "openai/glm-5",
    "api_key": "<YOUR_API_KEY>"
  },
  "ocr": {
    "model": "paddle-ocr/ppocr-v4",
    "gpu_id": "1",
    "enable_content_crop": false
  },
  "pii": {
    "enable": true,
    "custom_sensitive_words": [
      {"word": "张伟", "code": "化名A"},
      "公司内部代号"
    ]
  },
  "code": {
    "enable": false,
    "context_root": ""
  }
}
```

响应示例：

```json
{
  "task_id": "a1b2c3d4",
  "status": "pending",
  "progress": null,
  "error": null
}
```

#### GET /api/v1/tasks/{task_id} — 查询任务状态

响应示例（处理中）：

```json
{
  "task_id": "a1b2c3d4",
  "status": "processing",
  "progress": {
    "stage": "ocr",
    "current": 5,
    "total": 26,
    "percent": 19.2,
    "message": "正在 OCR 第 5 张照片..."
  },
  "error": null
}
```

响应示例（完成）：

```json
{
  "task_id": "a1b2c3d4",
  "status": "completed",
  "progress": null,
  "error": null
}
```

#### GET /api/v1/tasks/{task_id}/result — 单文档结果（兼容）

- 仅当任务 `completed` 且 `task.result` 非空时返回 `TaskResultResponse`
- 多文档任务返回首项；完整列表使用 `/results`
- 任务未完成/不存在：HTTP 404

响应示例：

```json
{
  "task_id": "a1b2c3d4",
  "output_path": "/path/to/output/doc-1/document.md",
  "markdown": "# 标题\n\n...",
  "doc_title": "工作报告",
  "doc_dir": "doc-1"
}
```

#### GET /api/v1/tasks/{task_id}/results — 多文档结果列表

返回 `TaskResultsResponse`，`results` 中每项对应一个子文档（单文档任务长度为 1，`doc_title` / `doc_dir` 可能为空）。
单项和多项响应共用可空的 `page_names`。按原文位置仅返回 Markdown 中独立出现、唯一且
能核对[分册登记](data-models.md)的文件名。未就绪和失败分册不提供页名。老任务可能没有登记，
此时客户端沿用顶层注释规则。空数组表示没有可用页标，不能扩大到目录内全部图片。
页标的独立行与 Markdown 使用相同的行边界（LF、CRLF、CR）。登记、预览和保存时均按此判断，
行内的 Unicode 行分隔符和段落分隔符保持原文。
结果列表和下载各在一次请求中核对一次[输出归属](pipeline.md)，逐分册判断可读性。
读取期间保留分册占用，拦住交叠写入。失去归属的分册不影响其他分册。
预览以占用期间读到的 UTF-8 成稿为准。成稿缺失或不可读时，单篇预览和保存返回 409，
列表在原位置标明该册未就绪。保留清理责任的历史记录不能据此取出旧预览或重新写出产物。
合法的零字节成稿仍能打开和编辑。代码模式的源码交付独立核对文件索引。
单项读取从核验到取得完整内容都持有共享占用，包括代码索引、源码、诊断、版面和质量报告。
文件响应持有至发送结束，依赖 [FastAPI 0.118 起的请求清理时序](https://fastapi.tiangolo.com/advanced/advanced-dependencies/)。
临时写入冲突返回 409，归属查询不可用返回 503，可稍后重试。

#### GET /api/v1/tasks/{task_id}/result.json — 机器可读结构化 JSON（#5）

对外对接端点：把最终产物重组为一份超集 JSON（内容 ⊕ 几何 ⊕ 语义），供外部机器消费。设计与契约见 `docs/zh/json-export.md`。

- 覆盖**文档 / PPT** 模式；**代码模式不产 JSON**（交付源码文件）→ `404 JSON_NOT_AVAILABLE`。
- `result.json` 镜像 `/result`（首个子文档）；`results/{result_index}/result.json` 按索引取（多文档）。
- `?detail=full`（默认）返回超集；`?detail=content` 省 `layout` + 块级 `geometry`（DB/Agent 轻量体）。非法 `detail` → 422。
- 响应 `application/json`，`build_document_json` 实时构建（offload 线程池），继承主 router 的 `require_auth` 鉴权（配合 API Token）。
- 顶层稳定字段有 `mode`、`document.{title,markdown,blocks[]}`、`pages`、`assets`、`warnings`、
  `gaps`、`redaction_summary`。`full` 有版面时另带 `layout`。块 `geometry` 的 `match.{method,score}`
  表示匹配方式和分数。图片可按引用精确匹配，文字框为近似定位，缺页锚点时命中页也可能来自全局
  匹配，见 [JSON 导出精度边界](../json-export.md#62-匹配实现)。

#### PUT /api/v1/tasks/{task_id}/results/{result_index} — 人工精修保存

- `result_index` 是 `task.results` 中的下标（0 起）
- 请求体 `UpdateMarkdownRequest { markdown: str }`，由 `TaskManager.update_result_markdown()` 回写到 `output_path` 并同步内存态
- 成功时返回 `task_id` 与 `message`。若服务补回脱敏未完成提示，另返回实际保存的预览
  `markdown`。原样保存时省略正文。已登记页名的任务还返回保存后的 `page_names`，
  可为空数组。客户端按任务核对回执，再更新预览和底稿。
- 独占编辑先写预览，最后原子替换成稿并更新内存。成稿替换失败时恢复原预览，重启时也以可核对的成稿为准。
- 内存和预览保留定位注释，下载正文移除本册登记的独立页标。旧任务只移除能用原成稿
  核实且仍在草稿中的预览页标，其他同形注释属于正文。没有需要移除的页标时，
  保留草稿首尾换行。不把原件的同版证明转给人工改写稿。
- 部分失败批次允许独立编辑已经交付的成功分册，批次仍为失败，失败分册不可编辑。
  任务不存在返回 404，任务未结束或目标分册的交付核验未通过返回 409。编辑占用期间
  重新核对目标分册，其他已交付分册仍可独立保存。下标越界、登记页标重复等输入错误返回 400。

#### WS /api/v1/tasks/{task_id}/progress — 实时进度推送

- WebSocket 连接，发送端先推送初始进度，随后增量推送进度事件，任务终止时关闭连接
- 当前已有进度时首帧只发送一次，尚未终止且没有进度时首帧为等待开始。画布预处理使用 `preprocess` 阶段。
  任务级终态与进度同时可见。连接正常时，发出 `completed` 或 `failed` 帧再关闭。
  若发送上一帧时任务结束，仍需交付终态。结果落库期间和重启完成加载后重连均只发送终态。
  客户端普通消息与进度同时到达时仍发送进度。收到断连事件即退出，异常或取消也会回收
  队列和连接上的等待任务并退订。
- 握手时通过 `require_auth_ws` 校验；未认证或任务不存在返回 1008/1011 关闭码
- payload 与 `TaskProgress` dataclass 字段一致（`stage/current/total/percent/message`）
- 当前契约以本文件和 `tests/api/test_ws_progress.py` 为准

#### GET /api/v1/tasks/{task_id}/assets/{asset_path:path} — 受限资源访问

- 白名单：`document.md` / `images/**` / `{doc_dir}/document.md` / `{doc_dir}/images/**`
- 资源、ZIP、导出与资料库按分册的[本轮图片清单](pipeline.md)共同核对附件。
  版面和处理图同样只读取本轮登记的分册，历史无分册记录的任务沿用原读取方式。
  已登记的成稿失效后不能用遗留附件或版面继续编辑，手动重截也不能据此重建目录。
- 安全策略（`_validate_asset_path` + 当前任务 Storage prefix 归属校验）：
  - 拒绝绝对路径、`..`、`.` 等非法片段
  - key 必须在当前任务 prefix 下，解析后的本地路径也必须仍属于该 prefix，防止软链接跨任务/路径穿越
- 用于前端预览/增量加载资源。

#### 代码模式文件 API

这些接口只访问 `task.output_dir/files/` 和根目录 `files-index.json`。`file_path` 会拒绝绝对路径、`.`、`..` 和空片段；保存接口只允许覆盖已存在文件，不允许通过 API 新建任意路径。
成功分册须在任务结果里登记 `code_files_summary`。读取、保存和诊断要求相对路径在当期
索引中恰好出现一次。代码版面也核对相应分册。复用目录留下的其他文件不交付。

- `GET /tasks/{task_id}/files-index`：返回 `files-index.json` 数组。没有代码模式产物、任务未完成或索引不存在时返回 404。
- `GET /tasks/{task_id}/files/{file_path:path}`：返回 `text/plain; charset=utf-8` 源文件内容。
- `PUT /tasks/{task_id}/files/{file_path:path}`：请求体 `{ "content": "..." }`，写回已有源文件，并更新索引中的 `line_count` / `line_no_range`。
  取得索引和分册写占用后复核代码交付状态。若排队期间该册已变为部分遮盖稿，
  源码和索引均不得改写。
- `POST /tasks/{task_id}/code-diagnostics`：请求体 `{ "file_path": "src/a.cc", "content": "..." }`，在临时文件中调用 `diagnose_text()`，返回 `CodeDiagnosticResponse`。该接口不保存草稿内容，前端编辑态 debounce 调用它渲染实时诊断列表。

`files-index.json` 中的 `diagnostic` 是当前行级标注事实源。诊断按文件内从 1 开始的行序定位，
旧字段 `compile_status`、`compile_failing_lines`、`compile_error` 仅用于兼容历史产物。
手改保存不执行诊断，清除该文件的旧诊断、编译状态和旧质量摘要，保留归并时的来源与分歧记录。
资料库不能把未经同版校验的诊断摘要当作新稿的质量证据。

#### GET /api/v1/tasks/{task_id}/download — 下载结果 zip

- 根据 `task.results` 的 `doc_dir` 列表打包：
  - 单文档（`doc_dir` 为空）：`document.md` + `images/`
  - 多文档：每个子文档占一层子目录
  - 代码分册附本轮索引及索引内的源码，隐私检查未完成时仅提供受限稿和受保护的报告
- 只打包具有可读 `document.md` 的分册，其余分册的附件和导出一并排除。
  已通过归属与发布核验的分册中没有可读成稿时返回 404。
- 写入该册的首个条目前核验插图清单，请求 JSON 时也检查对应的页标预览。清单损坏、
  多份并存或所需页标不可读时，排除依赖该记录的分册并留痕。没有可打包分册时返回 409。
  单独读取插图、导出 JSON 及手动裁图遇到自己所需的清单损坏时同样返回 409。
  正文仍可独立预览。旧稿没有这些可选文件时沿用旧版行为。

zip 结构示例（多文档）：

```
doc-1/document.md
doc-1/images/...
doc-2/document.md
doc-2/images/...
```

#### GET /api/v1/tasks/{task_id}/source-images[/{filename:path}] — 源图片访问

- `/source-images`：返回 `SourceImagesResponse { task_id, images: list[str] }`，`images` 为相对 `image_dir` 的 POSIX 路径，按名称排序（`rglob` 扫描在线程池中执行）
- 列表和单文件读取都排除摘要可核实的历史渲染页。已有结果时，未交付分册、失败或预览
  不可用的分册也不提供派生页。原件和用户照片保留，复用同一输入创建任务时，混合输入
  检查仅豁免对应格式的已核验派生图。
- 新交付的 PDF、PPTX 逐页核对任务登记的预览摘要。同名页被换版后从旧任务列表撤下，
  逐件请求返回 404。单页响应发送已核验的 PNG 字节，避免响应途中重开已换版的文件。
  没有逐页记录的历史结果沿用目录清单判定，用户原始文件仍按当前输入目录提供。
- `POST /tasks/{task_id}/crop-figure` 同样核对来源页。矩形和四角裁图都直接解码核验过的
  预览字节。裁图前在任务写占用内复核目标分册的交付状态，未通过时不新增图片或修改清单。
- `/source-images/{filename:path}`：返回单个源文件；拒绝绝对路径与 `..`，允许普通嵌套目录；只解析
  `image_dir`，候选文件保留词法路径并校验仍在根内。根到最终文件之间的每级父目录都必须
  `resolve(strict=True)` 后与原词法路径相同且为目录，因此中间级 symlink、Windows junction /
  reparse 路径一律拒绝。最终文件自身可为 symlink，以兼容 `/sources/server` 的 stage 结构；链接名和
  最终真实目标的后缀都必须在 `_SOURCE_FILE_EXTS`（图片、PDF、PPTX）内，且目标必须是普通文件；
  校验通过后返回当时解析出的真实目标，避免响应前替换 stage 叶子软链而改变读取对象。

`/crop/image` 与任务源文件端点共用上述结构校验。当前产品按本机单用户、自部署的受信输入目录模型运行，
这两个预览入口允许最终级软链，不能据此证明其创建者。[资料库暂存](../wiki-rag-admission.md)
另核对服务器选图时登记的链接与目标身份。若未来把预览端点开放到多租户或不受信网络，
必须先改为服务端 stage handle / manifest 定位根目录，
不能继续接受任意 `image_dir`。

#### POST /api/v1/tasks/{task_id}/cancel | /retry & DELETE /api/v1/tasks/{task_id}

- `cancel`：取消运行中的任务；非运行态返回 409
- 重试和续跑在登记前按本次实际输入重新检查图片、PDF、PPTX 互斥。历史配置恢复和
  OCR 预检使用同一次判断，服务默认值不得同时开启另一种模式。旧模式探测期间若输出
  暂被占用返回 409，归属查询失败返回 503，均不登记新任务。
- `resume` 仅复用仍持有完整输出目录的失败任务。未取得或已失去归属时不探测旧模式、不清理导出缓存。
- `retry`：将失败任务的 `image_dir / config snapshot`（`llm/ocr/pii/code/ppt`）复制为新任务并启动，**不复用原 `output_dir`**（`create_task` 自动生成新的，从头跑；与上表一致，续跑复用 `output_dir` 走 `resume`），响应 `task_id` 为新任务 ID
- `DELETE`：删除任务记录与产物目录；任务仍在运行时返回 409
- 新任务登记的输出别名改指后，`DELETE` 仍只回收原工作根，`resume` 拒绝切换目标。
  旧任务缺少工作根记录且没有分册路径可核对时，若原目录消失或是别名，返回 409，保留原记录。

#### POST /api/v1/tasks/cleanup — 批量清理终态任务

- 请求：`TaskCleanupRequest { statuses: list[str] }`，仅允许 `"completed"` / `"failed"`；
  传入其他状态（如 `pending`/`processing`）或空数组 → 400（运行中的任务不可清理，安全兜底）
- 响应：`TaskCleanupResponse { deleted: int, failed: int, deleted_ids: list[str], errors: list[str] }`
- 实现：`TaskManager.cleanup_tasks` 合并内存 + DB 的目标集合后逐个调用 `delete_task`，
  单个失败记入 `errors`（形如 `"<task_id>: <原因>"`）不影响其他条目

#### GET /api/v1/filesystem/dirs — 服务器目录浏览

- `path` 支持 `~` 展开，默认 `~`
- `include_files=True` 时：目录条目附带 `image_count`（顶层图片数预览，封顶 9999），文件条目附带 `size_bytes`，仅列出 `_IMAGE_EXTS` 内的文件
- 不可读目录/文件静默跳过；隐藏项（以 `.` 开头）不列出

#### POST /api/v1/sources/server — 服务器文件聚合为 image_dir

- 请求：`StageServerSourceRequest { paths: list[str] }`，每条必须是绝对路径、存在、普通文件、后缀在 `_IMAGE_EXTS`
- 数量上限 `_STAGE_FILES_MAX=5000`
- 后端在 `tempfile.mkdtemp(prefix="docrestore_src_")` 中为每个源文件创建符号链接，名称冲突时追加 `_1/_2/...`
- 同目录的 `.docrestore-sources.json` 只保存链接和目标文件身份摘要，数量统计只含原件。
  资料库只在受管私有临时目录中重验登记的末级链接，无法核对时原件列为缺件。
- 返回临时目录路径（调用方使用后自行管理，不自动清理）

#### 上传会话链（/api/v1/uploads/...）

前端 `FileUploader` 组件使用以下流程：

| 步骤 | 方法 | 路径 | 说明 |
|---|---|---|---|
| 建会话 | `POST` | `/uploads` | 返回 `session_id`、`max_file_size_mb=50`、允许扩展名 |
| 上传 | `POST` | `/uploads/{sid}/files` | multipart，可选 `paths` 字段保留相对路径 |
| 列表 | `GET` | `/uploads/{sid}/files` | `UploadFileItem[]`，按 `relative_path` 排序 |
| 预览 | `GET` | `/uploads/{sid}/files/{fid}` | 图片二进制（路径穿越防护） |
| 删文件 | `DELETE` | `/uploads/{sid}/files/{fid}` | 删除并清理空父目录；会话已完成时 400 |
| 完成 | `POST` | `/uploads/{sid}/complete` | 标记会话完成，返回 `image_dir`（临时目录）可直接喂给 `create_task` |

- 会话 TTL `_SESSION_TTL_SECONDS=3600`，后台 `_CLEANUP_INTERVAL_SECONDS=1800` 轮询清理
- 上传状态属于应用级 `UploadRuntime`（同一 app 的会话表 + `app.state.storage`），不再使用模块全局
  `_sessions`；不同 app / 测试 client 的会话严格隔离
- 上传写入在 `storage.local_workspace(session.prefix)` 内保持 64 KiB 流式，结束调用 `absorb`；
  预览保留 `FileResponse`，单文件删除走 `delete`，TTL / shutdown 走 `delete_prefix`；上传请求被
  取消、抛异常或 absorb 失败时，先回滚当前半文件与本请求所有尚未登记的已完成文件，再传播主失败
- TTL / shutdown 清理先删 Storage prefix 再摘 session；删除失败保留记录供重试并留痕，shutdown
  仍继续释放 TaskManager / Pipeline / DB
- `POST /tasks` 认领上传目录与 TTL 清理共用 session lock：任务在锁内完成校验和内存登记，清理在
  锁内重取任务引用，因此旧引用 snapshot 不能误删刚成为任务输入的目录

#### GET /api/v1/ocr/status — 查询当前 OCR 引擎状态

- 返回值包含 `current_model/default_model/available_providers/current_gpu/current_gpu_name/is_ready/is_switching/paddle_pipeline/default_paddle_pipeline/paddle_use_doc_unwarping`；`default_model` 与 `available_providers` 来自服务端默认 OCR 配置，是前端选择器的能力事实源，不随上一笔任务切换漂移；`paddle_pipeline` 是当前 worker 实际值，`default_paddle_pipeline` 是下一笔文档任务的服务端默认值，不能把上一笔代码任务留下的 basic 当成文档能力
- 开发入口未设置 provider allowlist 时，`available_providers` 返回项目内建的 canonical provider；production 则严格返回 manifest 映射出的非空 allowlist。#46 的 Paddle-only 制品因此只返回 `paddle-ocr`，前端不得继续展示 DeepSeek 或历史 Paddle alias
- `app.state.engine_manager` 未挂载时返回 500（注入引擎或未启动 lifespan 的测试场景）

#### GET /api/v1/gpus — 枚举可用 GPU + 推荐索引

- 返回 `GPUListResponse { gpus: GPUInfoResponse[], recommended: str | None }`；`docrestore.ocr.gpu_detect.list_gpus()` 优先 pynvml、退回 `nvidia-smi`，结果进程级缓存
- `recommended` 来自 `pick_best_gpu()`（优先 CUDA compute capability，其次空闲显存、总显存、索引升序）
- 前端 TaskForm 挂载时调用；返回为空或接口失败时 UI 降级为"仅 '自动' 一项"

#### POST /api/v1/ocr/warmup — 触发引擎预热

- 请求可带 `model/gpu_id/paddle_pipeline/paddle_use_doc_unwarping`；`model` 省略或传 `null` 时取服务端 `default_model`，`gpu_id` 省略或传 `null` 时路由调 `pick_best_gpu()` 落地为具体物理索引再传给 `ensure()`。显式 `gpu_id` 只接受 `0` 或无前导零的至多三位十进制物理索引；空白、换行、逗号、多卡列表和 UUID 均在 schema 边界返回 422
- 显式 `model` 表示调用方要求该精确身份，必须原样经过 provider/profile 守卫。production 中其他 provider、历史 Paddle snapshot 或任意错误 `paddle-ocr/*` 均返回结构化 400，不得静默改写成当前 profile。`POST /tasks` 的请求级 OCR model 使用同一语义：仅省略时继承默认，显式错误时 fail-fast
- 响应 `{ status, message }`：
  - `ready`：当前引擎已就绪且 model/gpu_id/pipeline/UVDoc 都匹配，立即返回
  - `switching`：`EngineManager._switch_lock` 被持有（其它请求触发的切换正在进行中）
  - `accepted`：用 `manager.pipeline.config.ocr.model_copy(update={...})` 合成完整 `OCRConfig`，再由 `TaskManager.spawn_background` 受管地调用 `engine_manager.ensure(config)`，立即返回；shutdown 会 cancel + gather
- 后台预热失败仅 `logger.warning`，不会写回 API 响应；前端通过轮询 `/ocr/status` 自行判断终态
- warmup 的 `paddle_use_doc_unwarping=true` 只接受 PaddleOCR `vl/structure`，DeepSeek / `basic` 返回
  `400 OCR_OPTION_UNSUPPORTED`；warmup 请求不含任务模式。创建任务时，代码模式和 PPT 模式也会返回同一
  结构化错误。内部直接调用 OCR 工厂或 Pipeline 时则抛 `ValueError`，同样不会静默忽略

### 3.4 托管本地 LLM 管理 API（目标，尚未实现）

当前主业务 app 没有模型安装、更新、校准、切换或服务控制路由。L1 目标是在 `runtime-host` 中启动独立的
loopback management app，与业务 app 共享唯一 manager，但不把 mutation route 挂入本文件上面的 LAN
router，也不允许移动 gateway 代理。目标表面固定为 `/api/v1/local-llm/status`、`catalog`、`licenses`、
`operations`、`imports`、`calibrations`、`selection` 和 `service-actions`；POST mutation 使用
`Idempotency-Key` 并返回可轮询 operation，import content PUT 改用一次性 upload-attempt CAS，不同时引入
SSE/WebSocket。

精确路径、discriminated request/response、selection revision、取消边界、稳定错误和 HTTP 映射见
[托管本地 LLM L1 详细设计 §11](../managed-local-llm-design.md#11-管理-api-契约)。这些 schema 尚未出现在
`api/schemas.py`，不能把目标文档当作当前可调用接口。四种任务意图 `managed_local`、`external_local`、
`cloud`、`no_refine` 同样属于目标 schema；现有 `provider=local` 只表示 BYO OpenAI 兼容端点。

## 4. 依赖的接口

| 来源 | 使用 |
|---|---|
| `pipeline/task_manager.py` | `TaskManager`, `Task`, `TaskStatus` |
| `pipeline/scheduler.py` | `PipelineScheduler`（在 app.py/lifespan 中注入/初始化） |
| `pipeline/config.py` | `PipelineConfig` |
| `models.py` | `TaskProgress`, `PipelineResult` |
| `storage/local.py` | app 级 `LocalFileSystemStorage` 与 P0 key/path 过渡桥 |
| 目标 `ManagedLocalLLMManager` / `ProcessingAdmissionGate` Protocol | 仅独立 loopback management app 的模型控制，以及业务 TaskManager 的 OCR 前 mode/policy 准入；尚未实现 |

**当前业务 app** 不直接依赖 OCR、处理、LLM 或输出实现层；它通过 TaskManager/Protocol 取能力。目标
management app 可以依赖受窄化的 managed manager Protocol，但仍不得直接构造 store、registry、service 或
ProcessSupervisor，也不得把管理 route include 回业务 router。

## 5. 内部实现要点

- **当前请求级配置合成**（`create_task`）：现有业务路由是旧 schema 下“增量字段 → 完整 Config”的合成点。
  L1 四模式落地后，所有入口先经 TaskManager-owned processing admission/resolver 生成版本化 intent + resolved
  execution snapshot；management app 不参与任务配置合成。下游 Pipeline 仍不得临时读取当前默认改写快照。
- **后台执行**：`asyncio.create_task(manager.run_task(...))` + `manager.register_running_task()`；取消/删除时 TaskManager 负责中断并清理 handle。
- **Storage 生命周期**：`create_app()` 创建单个 LocalFS 实例并同时注入 `TaskManager` /
  `UploadRuntime`；业务路由经 manager 访问同一实例。复杂的 result.json / ZIP / 导出 helper 使用短
  `local_workspace`，简单受管读写使用对象方法；crop/source 的外部 `image_dir` 保持直接读取。
  shutdown 的资源步骤彼此隔离，全部尝试后传播首个失败，且始终清除迁移期全局 manager 引用；production
  对每个资源步骤独立执行有界等待，超时或异常只记录稳定码与步骤名并继续后续清理。
- **任务删除事务**：未共享目录按“删除中 marker → 引用检查 → Storage prefix 删除 → DB 删除 →
  内存摘除”提交。Storage 失败不动元数据，DB 失败保留记录并可幂等重试。共享目录只删当前记录，
  同一事务撤销[旧任务的交付归属](pipeline.md)。引用核对失败时保留记录和产物。
- **WebSocket 广播**：`TaskManager.subscribe_progress()` 返回单生产者多消费者的 `asyncio.Queue`（maxsize=1 背压），连接断开时 `unsubscribe_progress()`。
- **Assets 安全**：`_validate_asset_path` 先做词法白名单，再以当前任务 Storage prefix 校验
  `key` 的词法与解析后归属；既拒绝路径穿越，也拒绝同一 outputs 根内借软链跨到兄弟任务。
- **Zip 组装**：`_build_result_zip_bytes` 在内存中用 `ZIP_DEFLATED` 组装；空 `doc_dir` 走根目录，非空走子目录前缀。
- **按需引擎预热**：`lifespan` 中创建完 `EngineManager` 后，用 `asyncio.create_task` 后台调用 `engine_manager.ensure()` 预热默认引擎（不阻塞服务可用性，失败仅记 warning）；`/ocr/warmup` 也走同一条路径，但允许调用方覆盖 `model/gpu_id`。`EngineManager` 暴露 `current_gpu / is_ready / is_switching` 三个只读属性供 `/ocr/status` 直接映射。

## 6. 错误响应（结构化）

错误响应已全面结构化（`api/errors.py`），不再暴露内部堆栈：

- **业务错误（4xx/5xx 响应体）**：`ApiBusinessError` 序列化为 `{code, detail, params}`——`code` 是机器可读的 `APIErrorCode`（`StrEnum`，40+ 错误码，如 `NER_BACKEND_UNAVAILABLE` / `OUTPUT_DIR_REJECTED`），`detail` 是用户友好中文，`params` 携带分支所需上下文（如 `remediable` / `missing_models`）。处理器在 `app.py` 经 `add_exception_handler` 全局注册。**对外集成方应按 `code` 分支处理，而非字符串匹配 `detail`。**
- **任务失败（`TaskResponse.error`）**：收敛为「类型名 + 截断 200 字符摘要」（`task_manager.py`：`f"{type(exc).__name__}: {str(exc)[:200]}"`），**不含路径/堆栈**。完整 traceback 仅在 `config.debug=True` 时落盘到 `{output_dir}/debug/error.txt` 供排障，不进 API 响应。

业务错误响应体示例：

```json
{
  "code": "NER_BACKEND_UNAVAILABLE",
  "detail": "本地 NER 后端未就绪，请先在设置里安装",
  "params": { "remediable": true, "missing_models": ["zh_core_web_trf"] }
}
```

任务失败查询响应示例（GET `/api/v1/tasks/{task_id}`，`failed` 状态）：

```json
{
  "task_id": "a1b2c3d4",
  "status": "failed",
  "progress": { "stage": "ocr", "current": 3, "total": 26, "percent": 11.5, "message": "..." },
  "error": "OCRTimeoutError: 第 3 张 OCR 超时（300s）"
}
```

## 7. 后续迭代

- [CLI 与 Skill](../wiki-rag-integration.md#1-cli-与-skill)复用同机服务，按操作独立授权查询与提交待审内容。
