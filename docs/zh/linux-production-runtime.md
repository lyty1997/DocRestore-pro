<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# Linux 生产运行时与独立 staging 契约

> 状态：issue #46 的实现事实源。本文只定义 Linux runtime 与内部 staging prefix；不实现 Windows
> launcher、`wsl.exe` 调用、`.wsl` 安装/导入、Windows 进程回收、签名、更新或真实 WSL 环境验证。
> 后续 WSL 发行物必须整体消费本文定义的 staging prefix，不能在打包时回到源码树补文件。

## 1. 目标与边界

生产入口 `runtime-host` 在前台拥有 FastAPI、OCR worker 和由 OCR worker 启动的服务进程，提供同源
React SPA，并把所有可写状态限制在调用方显式声明的数据根。它必须能从已安装 prefix 在空工作目录启动，
运行时不依赖源码 checkout、`PYTHONPATH`、Conda 激活命令、Node.js、Vite 或 Nginx。

本阶段交付：

- Linux 前台 host、固定根目录、单一 `LocalFileSystemStorage` 注入；
- 构建后 SPA 的同源托管；
- 带稳定状态码及精确构建/协议/模型信息的 readiness；
- 安装布局和 manifest 的 fail-closed 校验；
- 内部 staging prefix 构建及 `--verify-install` 离线检查；
- 正常退出、初始化失败和受控强制终止的资源回收语义。

本阶段不交付：

- 任何 Windows/WSL 实机安装或运行代码；
- `.wsl`、MSIX、安装器、Windows WebView2 外壳、Job Object、更新器或签名；
- EULA、对外发行许可或已通过 `C0` 的安装包；
- 运行时 PDF 公式导出的 Node/KaTeX 去依赖。#46 的导出验收限 Markdown 与对应 Office 格式。

开发入口 `scripts/start.sh` 可以继续为源码开发保留自动探测和多进程便利逻辑，但它不是生产入口。

## 2. 运行时目录模型

### 2.1 只读 prefix

安装后的 prefix 是单次构建的只读 release tree：

```text
<prefix>/
├── bin/runtime-host
├── runtime/
│   └── control/                       # 安装了 docrestore wheel 的控制面 venv
├── libexec/docrestore/
│   ├── paddle_ocr_worker.py
│   └── deepseek_ocr_worker.py         # 仅在 manifest 声明时要求存在
└── share/docrestore/
    ├── config/
    │   └── paddle-backend.yaml
    ├── frontend/
    │   ├── index.html
    │   └── assets/**
    ├── runtime-manifest.json
    └── runtime-dependencies.json
```

manifest 内的 release 路径一律相对 prefix；解析后必须仍位于 prefix 内，且不可通过 symlink 逃逸。
host 启动前校验 schema、版本、路径、类型和 SHA-256。结构无效时不得监听端口。

`venv --copies` 只把 Python 解释器入口复制进 prefix，不会复制 base stdlib、ELF loader
或共享库。因此首版不把 `runtime/control` 伪装成可重定位 Python distribution，而是显式采用
`rootfs-system-v1` 契约：

- guest 控制面 Python 路径固定为 `/usr/bin/python3.12`，base prefix 为 `/usr`，stdlib 为
  `/usr/lib/python3.12`；补丁版本不写死在代码中，由构建时 metadata 和 base provenance 精确绑定；
- stager 拒绝 Conda、用户 HOME、`/usr/local` 或其他隐式 base Python，严格重写 `pyvenv.cfg`，
  并校验隔离模式下的 `sys.base_prefix`、`sys._base_executable`、stdlib 与 `sys.path`；
  `sys._base_executable` 必须精确为 `/usr/bin/python3`，并证明该 symlink 指向 `python3.12` 且与版本化
  executable 的逐字节身份一致。builder/rootfs 不得额外提供会让 CPython 优先选中未声明路径的
  `/usr/bin/python` alias，也不接受 `/usr/local`、Conda、其他目录或其他 Python 次版本；
- `runtime-dependencies.json` 记录 control executable 哈希、`/usr/bin/python3` symlink 原始 target 与终端
  身份、Python ABI、stdlib 投影整树摘要、ELF interpreter 及 executable 直接 `DT_NEEDED` 的解析
  路径/哈希；控制面解释器不允许 `RPATH` 或 `RUNPATH`；
- stdlib 投影不包含 `__pycache__`、`.pyc` / `.pyo` 和顶层 `test/`。摘要绑定规范路径、
  类型、规范 mode、内容和 symlink 的最终普通文件；路径逃逸、断链、循环和目录目标均失败关闭；
- #48 只能在已审计 base rootfs 中逐项交叉验证该契约；仅通过 prefix manifest 不等于
  clean rootfs 已可运行。

`runtime-host --verify-install` 与正式 serve 共用同一 dependencies 校验，避免“离线检查通过、
真实启动才发现 base Python 不匹配”。该契约只闭合控制面 Python；Paddle / DeepSeek 解释器、
模型、Office 与其他系统 ABI 仍需后续 rootfs 物料与真实 Linux 验收，不得由本字段推导为已完成。
ELF v1 只显式枚举 Python executable 的直接依赖；这些共享库的递归 `DT_NEEDED` closure 仍依赖 #48 的
base provenance/包文件清单和最终 clean-rootfs 动态加载验收，后续 schema 扩展前不得宣称递归 closure 已闭合。
`readelf` / `ldd` 只属于 stager 的构建审计工具，不得成为 production rootfs 的隐藏运行依赖；host 以已绑定
的 executable hash 证明动态段未变，再逐一复核记录的 interpreter/direct-needed 终端文件身份。

### 2.2 可写根

所有根都必须由绝对路径显式传入。host 会创建缺失目录，但拒绝根目录别名、彼此包含、指向 prefix、
symlink 逃逸以及依赖调用者当前目录的相对路径。

| 参数 | 当前映射 | 允许内容 |
|---|---|---|
| `--db-root` | `PipelineConfig.db_path = <root>/docrestore.db` | SQLite 与同目录事务文件 |
| `--inputs-root` | `StorageArea.UPLOADS` | 上传 session、已提交输入对象 |
| `--outputs-root` | `StorageArea.OUTPUTS` | Pipeline task workspace、预览、导出缓存 |
| `--tasks-root` | runtime 协调状态 | host 锁、PID/租约、清理标记；不冒充 Pipeline workspace |
| `--models-root` | OCR/版型的显式模型根 | 已声明模型与只读缓存 |
| `--cache-root` | `TMPDIR/TMP/TEMP` 和第三方 cache | 临时文件、下载/编译 cache |
| `--logs-root` | runtime/访问/LLM timing 日志 | 脱敏日志 |
| `--config-root` | 鉴权与本地配置 | token/config；权限由部署者控制 |

现有 TaskManager 的 workspace、`.llm_cache` 和 `.exports` 都属于 outputs Storage 契约，因此 #46 不做
一次高风险的物理拆分。`tasks-root` 只承载运行时协调状态；若以后要拆 Pipeline task state，必须新增明确的
Storage area 和迁移设计。

host 必须先以无副作用的 `RuntimeSettings` 完成边界解析，并完整校验 manifest 与 dependencies；只有两项都
通过后，才创建可写 roots、安装日志脱敏器并导入应用。这样坏 prefix 的 verify/serve 都不会留下数据目录或
日志副作用。可写根创建后必须通过两层实体校验：八个根的 `(st_dev, st_ino)` 必须两两不同，避免 bind
mount 或其他路径别名绕过字面路径互斥；每个根必须实际完成一次不跟随 symlink 的排他创建、write、file
`fsync`、unlink 与 directory `fsync`，失败时清理 probe 文件并以 `RUNTIME_STORAGE_INVALID` 失败关闭。只有这些检查
通过后才创建各类 cache 子目录。随后 host 在导入应用和 LLM 模块之前一次性固定环境和可写 roots，并把 cwd
固定到声明的
`cache-root`：`TMPDIR` / `TMP` / `TEMP`、XDG
cache/config/data/state、Hugging Face、Torch、Paddle/PaddleX、vLLM、Triton、CUDA、Matplotlib、Numba
cache，以及 LLM timing log 都必须落到显式 `cache-root` / `config-root` / `logs-root`；内部 HTTP 流量的
`NO_PROXY` 与 `no_proxy` 必须显式包含 loopback。环境同时移除 `PYTHONHOME`、`PYTHONPATH`、
`VIRTUAL_ENV` 与 Conda 激活标记，设置 `PYTHONDONTWRITEBYTECODE=1`、`PYTHONNOUSERSITE=1`，但不改写
用户 HOME；wrapper/host 同时清除 `LD_AUDIT`、`LD_LIBRARY_PATH`、`LD_PRELOAD`，避免绕开已记录的 ELF
解析身份。生产组装不得依赖当前目录、`/tmp`、用户 cache 或现有 Conda 自动探测。
首版不覆盖 `HOME`，因此仍需后续 sandbox/mount namespace 验收来证明未适配第三方不会写入用户目录。

## 3. 配置与生产组装

`RuntimeSettings` 是生产装配的唯一事实源，至少包含：

- prefix、manifest、frontend 与八个可写根；
- loopback bind host/port；
- API token 配置；
- 每个 OCR backend 的 client/server interpreter、worker 路径、配置和模型路径；
- required/optional engine profile。

`runtime-host` 默认只允许 loopback 地址，且 production entrypoint 无条件拒绝
`DOCRESTORE_ALLOW_INSECURE`；必须使用显式 API token 或固定 `config-root` 中的 device token。即使只监听
loopback，也不能把本机其他进程或浏览器请求当作天然可信。生产路径只构造一次
`LocalFileSystemStorage`，再把同一实例注入 FastAPI、上传 API、TaskManager 和导出链路。

`--graceful-shutdown-timeout` 默认 30 秒，只接受 1 到 300 秒，并直接传给 uvicorn 的 graceful shutdown
上限；不得使用 `None` 形成 HTTP 请求或后台 task 无限等待。它与应用 lifespan 的逐资源关闭上限是两个独立
契约：后者使用代码内的明确常量，不重用 CLI 参数。超时后的进程级升级与 Windows 回收仍属于后续 launcher
工作，本阶段不实现 Windows 代码。

serve 模式只支持 `<prefix>/bin/runtime-host` wrapper：它固定 control interpreter、`-B -I`、清理
Conda/Python 路径变量并设置内部 provenance 标记；直接调用 wheel console entrypoint 必须失败关闭。
`--verify-install` 可以作为无服务副作用的诊断入口，但 stager 成功前必须从空 cwd 和不含 HOME/Python/Conda
继承项的清洁子进程环境实际执行交付 wrapper，并检查稳定成功 JSON。仅“写出了 manifest”不算构建成功。
stager 自己创建 venv、离线安装 wheel 和执行 `pip check` 的全部本地构建子进程也必须移除 `PIP_*`、
Conda/Python 虚拟环境标记以及 `LD_AUDIT`、`LD_LIBRARY_PATH`、`LD_PRELOAD`；调用方环境不能改变 wheel
安装结果或在构建审计进程中注入未声明动态库。
production 启动外部 Paddle server 时同样必须给固定解释器传 `-I`；否则 cache cwd 中名为 `paddle/` 的
数据目录会先于 site-packages 被当成 namespace package，既可令真实 GPU 初始化失败，也允许调用者 cwd
或用户 site 影响导入。开发入口保留原命令形态以便本地调试。

应用工厂保留开发兼容默认值；production 调用必须显式提供 `PipelineConfig`、Storage、runtime context，
并设置 `auto_configure=False`。缺少 production 必需项是启动错误，不自动退回 checkout、当前目录、默认
Conda 环境或 fixture OCR。

host 还必须把 manifest `protocols.workers` 映射为 OCR provider allowlist：`paddle` 对应
`paddle-ocr`，`deepseek` 对应 `deepseek`。API 与引擎工厂都要拒绝未声明 provider；不得因
请求选了未打包引擎，就回到源码树 worker、PATH/Conda 探测或其他隐式 fallback。

production prefix 不携带 pip/setuptools，也不允许运行时修改安装环境。因此
`POST /api/v1/ner/setup` 在 production 固定返回 `NER_SETUP_UNAVAILABLE`；spaCy 与模型
必须作为锁定构建输入进入 wheel/rootfs 和 SBOM，不得在客户任务时联网安装。

## 4. Manifest 与安装校验

`runtime-manifest.json` 使用整数 `schema_version`。首版至少包含：

```json
{
  "schema_version": 1,
  "build": {
    "runtime_version": "1.0.0",
    "core_version": "1.0.0",
    "source_revision": "40-hex-or-dirty-build-id",
    "build_id": "immutable-id"
  },
  "protocols": {
    "api": "v1",
    "workers": {"paddle": "jsonl-v1"}
  },
  "frontend": {
    "path": "share/docrestore/frontend",
    "version": "1.0.0",
    "digest": "sha256-tree-digest"
  },
  "files": [
    {"path": "libexec/docrestore/paddle_ocr_worker.py", "sha256": "...", "role": "worker"}
  ],
  "models": []
}
```

首版 builder 强制 `runtime_version == core_version == docrestore wheel version`；版本不一致在复制或创建目标
前失败，不能生成一个随后必被 verifier 拒绝的 prefix。

`files` 是严格 allowlist，不是方便性的抽样清单。stager 只复制 wheel 安装结果、显式 worker/config、构建后
frontend 和 manifest 文件；不得夹带 `.git`、源码 checkout、tests、内部 docs、`node_modules`、source
map、cache、凭据、客户输入或输出。`runtime-dependencies.json` 保存精确 Python/npm/系统 ABI 和外部驱动
要求，供 #48 的 inventory/SBOM 继续消费；它本身不代表 `C0` 通过。

上游 wheel 可以合法携带仅供其自身开发使用的 `test`、`tests`、`benchmark`、`benchmarks` 或 `examples`
目录，因此不能在 wheel 输入审计阶段仅因这些成员存在而拒绝整个依赖。stager 必须在离线安装和 `pip check`
成功后、生成 dependencies/manifest 前，对已安装 control tree 执行一次失败关闭的发行面裁剪：

- 只裁剪目录名与上述五个名称完全相等的 subtree；不得用模糊匹配扩大删除面。每个 site-packages 直接
  `.dist-info/licenses/`、`.dist-info/license_files/` 的完整后代，以及该 `.dist-info` 的直接
  `LICENSE*`、`LICENCE*`、`NOTICE*`、`COPYING*` 文件都是许可证材料，以上目录名和文件名前缀按大小写
  不敏感匹配；即使其中存在 `test`、`examples` 等同名目录也必须保留。每份许可证材料必须由所属
  distribution 的唯一 `RECORD` 行声明，且 hash 与 size 都不得省略并须匹配。它们仍须通过普通文件类型、
  symlink/特殊文件拒绝、路径边界和 manifest allowlist 的独立安全审计，`.git`、`__pycache__`、bytecode、
  `node_modules` 等其他禁止项不因位于许可证树而豁免；
- 删除任何 subtree 前，先完整遍历 control tree，拒绝 symlink、socket、FIFO、device 等特殊文件；禁止用
  “反正随后会删除”掩盖异常文件类型；
- 每个已安装 `.dist-info` 必须有且只有一个位置正常、CSV 三列结构正常的 `RECORD`。每条路径按其
  site-packages 根解释，允许指向 control tree 内的合法脚本，但拒绝绝对路径、非 POSIX 路径、控制字符、
  规范化后越过 control tree、重复目标和异常 hash/size 字段；
- 待删 subtree 中的每个普通文件必须由恰好一个 distribution `RECORD` 声明；无 owner、多 owner、
  `RECORD` 声明了 subtree 内不存在的文件，或 subtree 为空而无法证明归属时都失败关闭。全部检查通过后，
  才从各自 owner 的 `RECORD` 精确删除对应行并删除目录；其他行及许可证文件不变；
- `control/bin/` 最终只保留复制的 Python；删除 pip 生成的 console script 前，必须按解析后的精确目标找到
  唯一 owner、校验 `RECORD` 中存在的 hash/size，并同步移除该 owner `RECORD` 的精确行。不得只删物理
  文件而留下失真的安装图；
- 外层 builder 在执行 wheel 安装前，须以不跟随 symlink 的 descriptor 记录 `control/bin/python` 的普通
  文件类型、mode、device/inode、size 与 SHA-256；安装返回后立即用同一规则复核，并在再次执行该路径做
  `pip check` 前解析全部 `RECORD`。任一 identity 变化，或任一 distribution 声明拥有 `python`、Python
  alias、activation script 等 venv 固定 bin 文件，都必须失败关闭；wheel 的 `.data/scripts/python` 不得
  获得一次作为解释器执行的机会；
- 只删除 site-packages 直接 `*.dist-info/direct_url.json` 这一 PEP 610 安装来源元数据，并按解析后的
  精确目标同步 owner `RECORD`；不得用 basename 或后缀匹配删除包内同名资源；
- 裁剪后继续使用与 manifest 相同的禁止路径扫描，并重新解析全部 `RECORD`：除规范的 `RECORD` 自身外，
  每一行必须指向仍存在的普通文件，保证最终 prefix 与安装图都不再包含被裁剪目标。许可证目录的路径名
  例外只免于开发目录裁剪，不豁免文件类型、RECORD 归属与内容 allowlist 检查。任何 bytecode 删除前必须
  先完成许可证材料审计，防止未登记的 `licenses/__pycache__` 或 `.pyc` 被删除后逃过 owner 检查；最终
  site-packages 中每个物理普通文件都必须恰好有一个 `RECORD` owner，不设置隐式例外。

frontend 复制阶段对 `.js`、`.mjs`、`.css` 扩展名按 ASCII 大小写不敏感识别；这些文件中的内联
`sourceMappingURL` 允许常规空白但一律拒绝，不能依赖 Vite 当前恰好输出小写扩展名或无空白格式。任一
复合 suffix 中出现独立 `.map` 段的文件也必须排除，包括 `.js.map.gz`、`.css.map.br` 及大小写变体。

这一步只缩小内部 Linux prefix 的第三方交付面，不改变依赖许可证判断，也不代表这些 wheel 已通过 `C0`
再分发审核。

role 不能只绑定 basename。worker 只能出现在协议对应的固定 release 路径：Paddle 为
`libexec/docrestore/paddle_ocr_worker.py`，DeepSeek 为
`libexec/docrestore/deepseek_ocr_worker.py`。config 只能是 `share/docrestore/config/` 的直接子文件，且扩展名只能是
JSON/YAML；host 必须按该精确路径解析，不得在 release tree 中按同名文件搜索。

`runtime-host --verify-install --json` 不启动 HTTP 或 GPU 服务，必须完成：

1. manifest/schema/版本检查；
2. 所有声明路径的边界、类型与哈希检查；
3. frontend index 和整树 digest 检查；
4. 已安装 core import、控制面版本和 worker 协议声明检查；
5. 以稳定 JSON 和非零退出码报告首个失败。

## 5. Readiness 契约

`GET /api/v1/healthz` 继续是无需鉴权的 liveness，只表达 HTTP 进程存活，不泄露构建和模型信息。
`GET /api/v1/runtime/readiness` 使用现有 Bearer 鉴权；只有 `ready` 返回 HTTP 200，`starting`、`failed`、
`stopping` 均返回 503。响应不包含绝对路径、异常原文、token、客户文件名或 OCR 文本。

固定首版结构：

```json
{
  "schema_version": 1,
  "status": "ready",
  "code": "RUNTIME_READY",
  "build": {
    "runtime_version": "1.0.0",
    "core_version": "1.0.0",
    "source_revision": "...",
    "build_id": "..."
  },
  "protocols": {"api": "v1", "workers": {"paddle": "jsonl-v1"}},
  "frontend": {"version": "1.0.0", "digest": "..."},
  "components": [
    {"name": "paddle", "status": "ready", "runtime_versions": {"paddleocr": "..."}}
  ],
  "models": []
}
```

稳定码至少包括：

- `RUNTIME_STARTING`、`RUNTIME_READY`、`RUNTIME_STOPPING`；
- `RUNTIME_MANIFEST_INVALID`、`RUNTIME_VERSION_MISMATCH`；
- `RUNTIME_STORAGE_INVALID`、`RUNTIME_FRONTEND_INVALID`；
- `OCR_INIT_FAILED`、`MODEL_VERSION_MISMATCH`。

后台 OCR warmup 失败必须持久化 `failed` 与稳定码，不能只写 warning 后继续报告 ready。manifest 声明的
精确 worker/model 版本应与初始化握手比对；required 组件不匹配即 503，optional 组件可以在结构中明确
标为 unavailable，但不得伪装 ready 或静默换引擎。

顶层 `status` 是握手结果的派生值，不是“任意一个组件已就绪”的可写布尔值。只要 manifest
`models` 非空，就必须至少声明一个 required model；所有 required model 都完成
`model_id + model_revision + model_manifest_digest` 精确握手后，顶层才能从 `starting`
派生为 `ready`。一个引擎最多声明一个 required model；model 引擎必须已在
`protocols.workers` 声明，模型身份不得重复，且 `models` 必须按
`(engine, id, revision, manifest_digest, required)` 稳定排序，以保证同一 manifest 只有
一种握手解释。

模型的状态也按自身身份派生：引擎尚未握手时为 `starting`；精确匹配的身份才是
`ready`；引擎已完成握手但该 optional model 未精确匹配时必须是 `unavailable`，不得
因其他 model 或顶层已 ready 而被带成 ready。已精确握手的 model 在另一个 required
组件失败时仍保留自身 `ready` 事实，顶层独立报告 `failed`。

`models=[]` 仅是当前 Paddle 默认包的兼容模式：Paddle worker 完成必备运行时版本握手后
可令顶层 ready，但这个模式没有声明或核对精确模型物料，**不满足精确模型验收**，
不得作为 #46 模型供应链已闭合的证据。

## 6. 同源 SPA

FastAPI 在所有 API 与 WebSocket route 注册完成后挂载构建产物。路由规则：

- `/api/v1/**`、OpenAPI 和 WebSocket 永远由后端 route 优先处理，未知 API 返回 API 404；
- 存在的静态文件按原路径返回；
- 无扩展名的前端路由才 fallback 到 `index.html`；
- 缺失 asset、路径穿越、symlink escape 和缺失 `index.html` 必须失败，不返回伪成功 HTML；
- runtime 启动不调用 Node、Vite 或 Nginx。

## 7. 生命周期与失败语义

host 在前台接收 `SIGINT`/`SIGTERM`，顺序停止接单、标记 `RUNTIME_STOPPING`、等待当前任务的有限宽限期，
再通过 ProcessSupervisor 关闭 OCR worker 和其受管服务。production lifespan 对每个资源关闭步骤单独应用明确的有界上限；
一步超时或异常必须记录稳定 code 后继续后续清理，不得把异常原文、路径或 traceback 写入 production 日志。受管
子进程的内部关闭升级仍由 ProcessSupervisor 在其自身契约内执行。退出前关闭 SQLite、删除 host 协调锁，并
验证监听端口已释放。lease 文件在任何 `chmod` / truncate / 诊断写入前必须是当前 euid 拥有、`st_nlink == 1`
的普通文件；hardlink、外部 owner 或 symlink 都以 `RUNTIME_STORAGE_INVALID` 拒绝，且不得修改目标内容或 mode。

`uvicorn.Server.run()` 返回不等于启动成功。若 server 从未进入 `started`、lifespan startup 失败或运行函数以
启动失败形式返回，host 必须转换为稳定 `RUNTIME_START_FAILED` 和非零退出码。production startup rollback 的日志也只记该
稳定 code；开发入口可保留 traceback 用于调试。

“受控强制终止”在 #46 中精确定义为：host 收到 `SIGTERM` 后宽限超时，对受管子进程组执行 KILL。
Linux 无法让已经收到 `SIGKILL` 的 host 再运行清理代码，且当前 OCR 服务存在孙进程，因此不能宣称
`kill -9 runtime-host` 后即时零孤儿。首版对 host 自身 `SIGKILL` 的保证是下一次启动先执行有边界的 stale
lease 扫描，只清理 manifest/lease 能证明属于本 prefix 与本 runtime instance 的进程；不得按进程名全局
杀进程。这一恢复闭环必须在声称完整满足“host SIGKILL”前另行故障注入验证。

结构、Storage 或 frontend 校验失败发生在监听前并非零退出；OCR 初始化失败允许 HTTP 进程保留以提供
鉴权后的 503 readiness 和稳定错误码。任务级失败不得把 runtime 误标为 failed，但必须释放该任务占用的
worker/GPU 锁并保持后续请求可用。

## 8. 隐私与日志

生产日志允许记录时间、稳定错误码、任务不透明 ID、阶段、耗时、版本和资源摘要。默认禁止记录：

- OCR 文本、Markdown/Office 内容、原图字节；
- 原始文件名、可识别客户路径、完整输入/输出绝对路径；
- Bearer token、API key、cookie、entitlement 或完整环境变量；
- worker 请求/响应原文。

异常必须映射为稳定码；详细 traceback 仅能进入受控本地诊断日志，并先经过 path/secret redaction。验收使用
sentinel OCR 文本、文件名、token 和绝对路径扫描 stdout/stderr 与 logs 根。

## 9. 验收矩阵

### 9.1 无 GPU 的每次构建门禁

- 构建 wheel 和 frontend，生成全新 prefix；
- 两次独立 staging 的 inventory/manifest 在剥离明确 build id 后可重现；
- `--verify-install --json` 通过；篡改/越界/symlink/缺 index 用例 fail-closed；
- 在空 cwd 且 unset `PYTHONPATH`、`CONDA_PREFIX`、`VIRTUAL_ENV` 后启动；
- liveness、鉴权 readiness 的 starting/failed/ready/stopping 状态与 schema；
- SPA deep-link、asset、API 404 和 traversal；
- 启动前后对 prefix、cwd 和所有声明根做 tree diff，只允许声明根写入；
- 日志 sentinel 扫描；targeted pytest、strict mypy、Ruff、frontend quality 与全量门禁。

### 9.2 Linux GPU/Office 发行候选门禁

- 从 staging prefix 完成 upload → 文档/代码/PPT OCR → preview → Markdown/对应 Office 导出；
- readiness 中的实际 worker/model 版本与 manifest 一致；
- 正常退出、OCR 初始化失败、任务失败、SIGTERM 超时升级 KILL 后，检查端口、worker、server、GPU 占用；
- host `SIGKILL` 只在 stale-lease 恢复闭环有证据后列为通过，否则作为明确遗留项；
- 记录输入/配置/产物 manifest 与 SHA-256，但不把客户内容提交仓库。

确定性 fixture 只用于单元/集成测试，不是生产 fallback，也不能替代这一真实 Linux 验收。

## 10. 与后续依赖的关系

- #46 完成本文的 Linux runtime 与独立 staging prefix；
- #48 只能把该 prefix 作为整体输入，增加确定性 rootfs、双净构建、inventory/SBOM 和内部 artifact；
- WSL `--install`/`--import`、默认用户、GPU、localhost、ACL 与 Windows 生命周期验证留给 W3/W5；
- C0 在正式 EULA、第三方/模型再分发、SBOM、签名和真实安装包复核前仍关闭。

相关事实源：[系统架构](architecture.md)、[部署指南](deployment.md)、
[Storage](backend/storage.md)、[ProcessSupervisor](backend/process-supervisor.md)、
[商业发行边界](commercial-boundary.md)、[Windows/WSL2 产品架构](windows-wsl2-product-architecture.md)。
