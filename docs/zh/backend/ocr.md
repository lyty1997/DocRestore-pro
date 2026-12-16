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

# OCR 层（ocr/）

## 1. 职责

将文档照片转换为含 grounding 标签的 markdown 文本，同时裁剪插图区域。模型常驻 GPU，支持连续处理多张照片。

## 2. 文件清单

| 文件 | 职责 |
|---|---|
| `ocr/base.py` | `OCREngine` Protocol + `WorkerBackedOCREngine` 公共基类 + 契约文件名常量 |
| `ocr/engine_manager.py` | **引擎生命周期管理器**（按需切换，自动管理 ppocr-server） |
| `ocr/router.py` | OCR 引擎工厂（根据模型标识符创建引擎） |
| `ocr/deepseek_ocr2.py` | DeepSeek-OCR-2 **子进程客户端**（JSON Lines IPC） |
| `ocr/paddle_ocr.py` | PaddleOCR 子进程客户端（JSON Lines IPC） |
| `ocr/column_filter.py` | 侧栏检测与过滤（grounding 坐标分析） |
| `ocr/preprocessor.py` | 图片预处理（动态分辨率 + tile 切分，仅 worker 内使用） |
| `ocr/ngram_filter.py` | NoRepeatNGram 循环抑制（仅 worker 内使用） |
| `scripts/deepseek_ocr_worker.py` | DeepSeek-OCR-2 worker 进程（vLLM 推理，独立 conda 环境） |
| `scripts/paddle_ocr_worker.py` | PaddleOCR worker 进程（布局分析 + server 调用，独立 conda 环境） |

Linux production 的 Paddle-only 发行形态不使用开发 Conda 自动探测，详见
[Paddle runtime 与模型供应链契约](../paddle-runtime-supply-chain.md)：client/server 两套固定 Python 3.12
离线环境、basic/structure/VL 全部显式模型目录，以及聚合 profile 的精确 readiness 握手。

开发模式的 basic 默认显式使用 PP-OCRv6；若 PaddleOCR 或 PaddleX 低于 3.7，初始化会在加载模型前
报错并提示运行 `bash scripts/setup_paddle_ocr.sh --client-only` 升级开发环境。需要暂时保留旧环境时，
可在构造 `OCRConfig` 时显式将 `paddle_basic_text_det_model` 和 `paddle_basic_text_rec_model` 分别设为
`PP-OCRv5_server_det` 和 `PP-OCRv5_server_rec`；这不改变生产 profile。两项模型名与运行时版本
均参与缓存指纹，不自动降级或自动安装依赖。

## 3. 对外接口

### 3.1 OCREngine Protocol（ocr/base.py）

其他模块（Pipeline）通过此接口调用 OCR 层。

```python
ProgressFn = Callable[[str], None]  # 分阶段进度消息回调

class OCREngine(Protocol):
    async def initialize(self, on_progress: ProgressFn | None = None) -> None:
        """加载模型到 GPU。on_progress 推送长耗时初始化的分阶段消息"""
        ...

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        """单张 OCR，结果写入 output_dir/{image_stem}_OCR/，返回 PageOCR"""
        ...

    async def ocr_batch(
        self,
        image_paths: list[Path],
        output_dir: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[PageOCR]:
        """逐张调用 ocr()，每完成一张回调 on_progress(current, total)"""
        ...

    async def shutdown(self) -> None:
        """释放 GPU 资源"""
        ...

    @property
    def is_ready(self) -> bool: ...
```

**契约文件名常量**（`ocr/base.py`，与 worker 脚本共用）：

```python
OCR_RESULT_FILENAME = "result.mmd"           # grounding 已解析、图片已裁剪替换的 markdown
OCR_RAW_RESULT_FILENAME = "result_ori.mmd"   # 原始输出（含 grounding 标签）
OCR_DEBUG_COORDS_FILENAME = "debug_coords.jsonl"
```

> worker 脚本（`scripts/*_ocr_worker.py`）运行在独立 conda 环境无法 import 后端模块，所以同名字面量需要与这些常量**手工同步**。

**调用约定**：
- 必须先 `initialize()` 再调用 `ocr()` / `ocr_batch()`
- `initialize(on_progress)` 的两类回调不要混淆：`ProgressFn = Callable[[str], None]`（模型加载阶段推文字消息），`ocr_batch` 的 `on_progress` 是 `Callable[[int, int], None]`（逐张进度）
- `output_dir` 由 Pipeline 传入，`ocr()` 在其下创建 `{image_stem}_OCR/` 子目录
- `ocr()` 返回的 `PageOCR.raw_text` 含 grounding 标签，`cleaned_text` 为空
- `ocr()` 内部完成 grounding 解析 + 图片裁剪，结果写入 `PageOCR.output_dir`
- `ocr_batch()` 逐张调用，不做批量推理（需要中间结果做滚动合并）

### 3.2 WorkerBackedOCREngine（ocr/base.py）

DeepSeek/Paddle 两类引擎都通过独立 conda 环境的 subprocess worker 实现，`WorkerBackedOCREngine(ABC)` 抽出公共骨架：

- worker 脚本定位（`_find_worker_script` 支持绝对路径 + 仓库相对回退）
- subprocess 启动（使用 `OCRConfig.worker_stdio_buffer_bytes` 作为 stdio 缓冲上限，默认 16MB，避免大图 grounding JSON 触发 `LimitOverrunError`）
- JSON Lines 命令往返（`_send_command`）与协议失步恢复（`_pending_resync` /
  `_pending_seq` 状态）
- `ocr_batch` / `shutdown` / `_restart_worker` 默认实现

子类必须实现：`engine_name` / `worker_script_path` 类属性、`_get_python_path` / `_get_timeout` /
`_build_subprocess_env` / `_build_init_cmd` / `ocr`。进程启动与终止统一走
[ProcessSupervisor](process-supervisor.md)，子类不再实现 `_terminate_process`。

## 4. 依赖的接口

| 来源 | 使用 |
|---|---|
| `models.py` | `PageOCR`, `Region` |
| `pipeline/config.py` | `OCRConfig` |

不依赖其他处理层模块。

## 5. 内部实现

### 5.1 EngineManager（ocr/engine_manager.py）

引擎生命周期管理器，核心组件。按需切换 OCR 引擎（PaddleOCR ↔ DeepSeek-OCR-2），同一时刻只有一个引擎占用 GPU。

```python
class EngineManager:
    def __init__(
        self,
        default_config: OCRConfig,
        gpu_lock: asyncio.Lock,
    ) -> None: ...

    async def ensure(
        self,
        ocr: OCRConfig | None = None,
    ) -> OCREngine:
        """确保引擎匹配请求的模型，必要时切换。

        `ocr` 为 None 时使用 `default_config`，否则视为本次请求的
        完整 OCRConfig 快照（由上游合成，EngineManager 内部不再合并）。

        切换时序：
        1. switch_lock 防止并发切换
        2. gpu_lock 等待当前 OCR 操作完成
        3. shutdown 旧 worker
        4. 仅当 provider / GPU / VL server 配置变化时切换 ppocr-server
        5. 创建 + initialize 新 worker
        """

    async def shutdown(self) -> None:
        """应用关闭时：shutdown 引擎 + ppocr-server"""
```

**ppocr-server 自动管理**：
- PaddleOCR 需要先启动 ppocr genai_server。EngineManager 在切换到 PaddleOCR 时自动以子进程启动 server，切走时自动关闭。
- worker 与 server 使用不同复用边界：仅切换 `paddle_use_doc_unwarping` 时只重建 worker，并复用同一
  模型、GPU 和 server 配置下已就绪的 ppocr-server；不得为客户端预处理开关重复冷启动 vLLM。
- 启动后通过 TCP 端口轮询健康检查，探测超时 `paddle_server_connect_timeout`（默认 `2.0s`），轮询间隔 `paddle_server_poll_interval`（默认 `2.0s`）；总超时 `paddle_server_startup_timeout`。单次身份探测的 connect、request drain、完整受限响应读取与连接关闭共享一个绝对 deadline，且该 deadline 不得晚于剩余 startup deadline；逐字节慢速响应不能刷新超时预算。
- 关闭策略：SIGTERM → wait(`paddle_server_shutdown_timeout`，默认 `10.0s`) → SIGKILL。

**配置语义**：`ensure()` 直接接收完整 `OCRConfig`（或 `None`）。请求级字段合成由 API 路由层一次性完成，下游各层（TaskManager / Pipeline / EngineManager）只认完整快照，不再做字段级合并。

**GPU 选择**：`OCRConfig.gpu_id` 默认 `None`，表示"自动"。显式值只接受规范的非负十进制物理索引
（`0` 或无前导零的至多三位数字）；拒绝空白、换行、逗号分隔多卡、UUID 和其它可注入
`CUDA_VISIBLE_DEVICES`/日志的字符串。`EngineManager.ensure()` 入口会调
`docrestore.ocr.gpu_detect.pick_best_gpu()` 落地成具体物理索引，再通过 `CUDA_VISIBLE_DEVICES` 传给
ppocr-server 和 DeepSeek worker。自动推荐优先更高 CUDA compute capability，其次空闲显存、总显存和
物理索引；前端任务表单调用 `GET /api/v1/gpus`（返回 `gpus + recommended`）渲染下拉；"自动（推荐）"
项不提交字段，后端再次调 `pick_best_gpu` 保持权威。

### 5.1.1 硬件感知 OCR 加速 Profile

服务端启动时会在 `_auto_configure_paddle()` / `_auto_configure_deepseek()` 之后调用 `apply_ocr_acceleration_profile()`，按部署机器硬件生成最终 `OCRConfig`。这是服务端可信配置，不通过前端任务请求开放底层 vLLM / worker 参数。

配置字段：
- `ocr_acceleration_profile: "auto" | "manual" | "gpu_server" | "gpu_balanced" | "gpu_low" | "cpu" | "cpu_structure" = "auto"`
- `resolved_ocr_acceleration_profile: str` — 启动后记录实际命中的 profile
- `ocr_acceleration_reason: str` — 记录选择依据，供日志 / 调试查看
- `ocr_cpu_threads: int` — CPU profile 下 PaddleOCR basic 使用的线程数；0 表示自动，profile 解析后会落成实际值
- `GET /api/v1/ocr/status` 会返回当前生效的 profile、选择原因、pipeline、batch size、CPU 线程数、显存比例和上下文长度，便于确认实际跑在哪个硬件档位。
- 环境变量 `DOCRESTORE_OCR_ACCELERATION_PROFILE` 可强制指定 profile；`manual` 表示完全保留显式配置，不自动调参。

`auto` 规则（保守阈值）：
- 无 NVIDIA GPU：`cpu`，切到 PaddleOCR `basic`，不启动 ppocr-server。
- GPU 总显存 ≥24GB、空闲 ≥18GB、CUDA compute capability ≥8：`gpu_server`，启高吞吐 batch（`ocr_batch_size=8`），放开 PaddleOCR-VL CUDA graph。
- GPU 总显存 ≥12GB、空闲 ≥8GB：`gpu_balanced`，保留 PaddleOCR-VL 能力，但降低上下文和 batch（`ocr_batch_size=2`、`max_model_len=4096`、`max_tokens=4096`）。
- 低于上述阈值：`gpu_low`，降级到 PaddleOCR `basic`，优先保证能跑，牺牲版面 / 裁图 / markdown 结构能力。

`cpu_structure`（低硬件保插图档，issue #1 调研结论落地，见 `docs/zh/cpu-ocr-illustration-spike.md`）：
- 显式指定（非 `auto` 命中，`auto` 无 GPU 时仍走 text-only `cpu`）。走 PaddleOCR **PP-StructureV3** 的"甜点"配置：
  轻量 OCR `PP-OCRv6_medium`（det+rec，与 `cpu`/basic 同款）+ 大版面 `PP-DocLayout_plus-L`（高召回）+
  **关**表格/公式识别 + 图表区域裁图。当前 3072 detector 策略下代表页
  实测峰值 RSS **~6.4 GiB**，按 16 GiB 系统内存部署；早期 736/min 策略的
  ~3.1 GiB / 8 GiB 结论不再是当前生产配置。密集插图召回 6/6。
- 相对 `cpu`(text-only) 的增益：**保留插图/图表**（版面检测 → 裁图 → `<img>` 引用进 Markdown，复用现有
  sidecar 链路）。相对 GPU VL 放弃：表格 HTML 化 / 公式 LaTeX 化（那需 server OCR + table/formula 重模块，
  ~15 GiB，与低硬件冲突，留给 GPU）。
- 关键实现约束：PP-StructureV3 构造须传 `enable_mkldnn=False`（paddle 3.3 的 oneDNN executor 在 PIR 下抛
  `ConvertPirAttribute2RuntimeAttribute NotImplementedError`，仅设环境变量不够）；CPU profile 隐藏 CUDA。
- 输出与 VL 同构（`parsing_res_list` + `imgs/` + `{stem}.md`），worker 复用 vl 的 `_extract_coordinates` /
  `_reorganize_output`；主进程 `_build_layout_regions` 的图片区域标签集按 pipeline 区分：structure 含
  `{image, chart, table, figure}`（甜点下 table 也裁成 `<img>`），vl 仍 `{image, chart}`（table 走 HTML）。
- structure 显式使用 `text_det_thresh=.4`、`box_thresh=.3`、`unclip_ratio=1.1`、
  `limit_side_len=3072/max`。CPU/GPU 内容级细扫中 `.25~.3125` 正文相同，`.325` 已出现真实召回断崖，
  因而取 `.3`；3072 只下采样 DB detector，不能把整页 UVDoc/layout 输入统一降到 2048（流程图页实测回归）。
  这些参数不注入 basic 或 PaddleOCR-VL。
- 资源目标按 **16GB 系统内存**设计：单 worker、单页串行，进程 RSS 硬验收线为 14GiB，给系统和主进程
  预留约 2GiB；当前代表页实测峰值约 6.4GiB。`cpu_structure` 是显式质量档，`cpu` 仍是低资源
  text-only basic 档，两者不能用同一任务结果互相归因。

### UVDoc 坐标真相源

PP-StructureV3 / PaddleOCR-VL 的 layout、文本检测和识别实际运行在
`doc_preprocessor_res.output_img` 上。UVDoc 是非线性稠密形变，即使输出宽高与输入相同，其 bbox 也不能
直接叠加到 UVDoc 前的 content crop，更不能按宽高比例反算。

- geometry cache schema v6 把 structure/VL 的像素空间显式区分为 `input` / `derived`。worker 只有在
  本次方向分类与去畸变都关闭、Paddle 运行态声明未使用文档预处理，并且 OCR 输入的解码数组与
  `doc_preprocessor_res.output_img` 在 shape、dtype、内容上完全相同时，才写
  `coordinate_space=input`，直接复用输入图而不生成 `coordinate_image.png`。任何条件未知或像素不同都
  保守写 `coordinate_space=derived` 并保存一份无损坐标图；禁止只凭开关、相同宽高或 profile 名称猜测
  identity。
- worker 在最终 `result.mmd` 完成后把 `coordinates.json` 作为最后 commit marker 落盘；manifest 对两种
  空间都绑定 OCR 输入 SHA-256、正文 SHA-256、配置指纹和实际 `image_size`，`derived` 额外绑定坐标图
  SHA-256。加载端重新计算适用文件的哈希；仅格式和尺寸匹配仍可能是同尺寸串页，不能据此复用正文/layout。
  生成插图的版本还把 `images/` 下的裁图摘要写入 `crop_sha256`。旧缓存含图却缺摘要时重新识别。
  Paddle 各模式在推理前记录实际输入摘要，提交和响应前核对，发生变化则清理本轮缓存并返回失败。
  模型按路径读图，还须在预测前后核对设备号、文件号、长度、修改和状态变更时间，避免在
  模型读图期间改写又还原的文件被签为同一版。[时间分辨率取决于文件系统](https://docs.python.org/3/library/os.html#os.stat_result.st_ctime_ns)。
  主进程保留首遍输入摘要，侧栏二次 OCR 不得替换此页的来源身份。
  basic 与 structure/VL 均从校验过的同一份字节解析正文。只给 basic 恢复清单实际登记的行框，
  校验结束后不重新打开正文或行框路径。插图在复制时再次比对，防止识别到交付之间换版。
  schema v5 及更早缓存不隐式迁移，按 cache miss 重跑。每轮 worker 推理前还必须删除旧
  `result.mmd`、Paddle 临时
  Markdown 与图片目录；本轮没有实际生成新的 `{stem}.md` 时直接失败，禁止用旧正文与新 bbox 生成
  一份哈希自洽但页面错配的 manifest。worker 在创建或遍历 `{stem}_OCR` 前必须拒绝该目录本身是
  symlink，并校验其解析路径仍在 `output_dir` 下；目录内的 symlink 只 unlink 链接本身，绝不递归跟随。
- `PageOCR.coordinate_space` 明确记录 `input` / `derived`；`geometry_image_path` 始终指向 bbox 所属的
  实际像素图，`geometry_sha256` 绑定其文件字节，`image_size` 描述该空间，`image_path` 仍保留原始照片
  作为稳定页键。`input` 不等于“无几何”，不能用 `geometry_image_path=None` 表示本优化状态。
- structure/VL 缓存必须同时具备正文、坐标和与声明空间一致的几何证据：`input` 要求调用方提供的本次
  OCR 输入 hash/尺寸匹配，`derived` 要求 OCR 目录内固定坐标图及 hash 匹配；缺任一项时重跑。侧栏
  cropped cache 必须绑定确定的 `{stem}_cropped.png`，不能拿首遍输入代验。basic 行级 OCR 不使用
  geometry cache schema v6，但必须遵守下述独立缓存清单契约。
- 启用侧栏过滤时，必须先确认首遍 cache 绑定当前源图，再从首遍 bbox 重放当前侧栏决策。当前已无需
  裁剪时直接使用首遍结果，不读取稳定路径上残留的 cropped cache；仍需裁剪时，只有
  `{stem}_cropped.png` 是非 symlink 普通文件，且解码像素等于当前坐标图按当前裁剪框所得像素，才可
  继续用该 PNG 校验并复用 cropped cache。cropped cache 缺失、损坏或输入像素不一致时补跑第二遍
  OCR，不能静默返回旧 cropped 正文，也不能退回仍含侧栏的首遍结果。
  首遍底图从同一份字节计算摘要并解码。复用时，核对过像素的 PNG 摘要还必须等于第二遍
  清单登记的输入摘要。重裁时，对[内存编码](https://docs.opencv.org/4.x/d4/da8/group__imgcodecs.html)
  的 PNG 求摘要，原子替换后核对 worker 实际读入的摘要。校验完成才把首遍输入身份交给
  上层。读图期间换版再还原也不能将另一份正文绑定给当前原件。
- pipeline 不再复制 geometry image，而是为每个原始页原子写 `.ocr_geometry/{original_stem}.json`，记录
  原图或任务输出内实际底图的相对路径、坐标空间、SHA-256 和尺寸。API 发现 `.ocr_geometry` 后只信该
  清单：原图页在返回 layout 前重验任务当前源图字节与 OpenCV 解码尺寸，并返回 404 让前端使用 source
  image；任务输出图按清单返回，sidecar 页尺寸也必须与 ref 一致。清单缺失、损坏、越界或 hash 不符时
  禁止回退旧目录启发式。只有没有该目录的旧任务才沿用
  `.ocr_processed` → 透视矫正图 → content crop。新清单提交后清理旧 `.ocr_processed` 图片。
- UVDoc 输出触边只说明存在截边风险，不能靠总字数自动选择重跑结果。候选必须保留基线内部高置信正文，
  并能证明新增内容来自风险边缘；不满足时保留基线并报告质量告警。
- structure/VL 初始化、运行态或几何握手失败必须直接报错并清理半初始化 worker；禁止自动切回
  不产 bbox/插图的 basic，以免状态仍显示 structure/VL 而结果已静默降级。

### DeepSeek 正文缓存

单页与批量共用 `.deepseek-cache.json`。以实际 OCR 输入的 SHA-256、引擎与侧栏参数指纹、
worker 返回的正文摘要、区域及逐张裁图摘要核对缓存，保留该页的尺寸和结束状态。
worker 对送入 [Pillow 解码的字节流](https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.open)
计算输入摘要。主进程核对请求前、worker 读取、推理完成后三处摘要。批量响应逐项核对输入路径、
输出目录和总数，顺序或来源不一致时不签发该批缓存。缺少输入摘要的旧 worker 须与主进程一起升级。
同一标签里的多张图逐张编号。裁剪失败保留编号空位，不能借用历史同名图或让后图前移。
只读核验过的同一份正文字节，不加载其他引擎留下的行框。缺少清单、输入、正文或裁图改变时重新识别。
推理完成后复核输入，
再[原子替换](https://docs.python.org/3/library/os.html#os.replace)清单。

### basic 行级 OCR 缓存清单

代码模式的首遍 OCR 和“代码栏二次 OCR”都会经过 Paddle basic。手动裁剪和代码栏增强可能反复使用
稳定输出路径；如果只按 `result.mmd` 是否存在判断缓存命中，改变裁剪框后可能把旧 `text_lines.jsonl`
当成本轮 bbox，并被新的几何引用重新签名。因此 basic 使用独立的原子缓存清单，不与 structure/VL 的
geometry schema 混用：

- 清单至少绑定实际 OCR 输入 SHA-256、`result.mmd` SHA-256、`text_lines.jsonl` SHA-256（或明确记录
  本轮不存在该文件），以及影响 basic 推理结果的配置指纹；输入路径相同不代表内容相同。
- 加载缓存时重新计算上述文件哈希；清单缺失、版本过旧、字段损坏、文件存在状态不一致、哈希或配置指纹
  不匹配，一律视为 cache miss 并重新 OCR，不能回退到只检查文件名的旧行为。
- worker 成功产出并确认正文、行级 sidecar 与输入均可读后，才以临时文件加原子替换写入清单，清单是
  本轮 basic 缓存的最后 commit marker；清单提交失败可保留本轮内存结果，但下次必须 cache miss，失败或
  半成品不能成为下一轮缓存。
- 同一契约同时覆盖代码模式首遍整页/手动裁剪 OCR 与代码栏二次 OCR，确保后续发布的 bbox 几何引用
  始终对应本轮实际像素输入。

Pipeline 的 OCR producer 会按 `OCRConfig.ocr_batch_size` 分块调用 `engine.ocr_batch()`；只有引擎类真实实现该方法时才启用，避免测试 mock 动态属性误判。DeepSeek worker 已支持 vLLM continuous batching；PaddleOCR 当前默认 `ocr_batch()` 仍是逐张兼容路径，后续可单独把 ppocr-server HTTP 并发补上。

工程取舍：
- 这是**刚刚好**的抽象：把硬件选择集中在 OCR 层入口，避免在 API、前端和 Pipeline 到处散落显存阈值。
- 不是过度工程：没有做复杂 benchmark 自学习或远程硬件数据库；阈值来自当前模型与项目实测，必要时可通过 `manual`/强制 profile 逃生。
- 不是欠工程：正式 Pipeline 已消费 batch 配置，低显存机器不会继续按 12GB VL 默认硬顶。

### 5.2 DeepSeekOCR2Engine（ocr/deepseek_ocr2.py）

**子进程客户端**，通过 JSON Lines 协议与 `scripts/deepseek_ocr_worker.py` 通信。后端不直接依赖 vLLM/torch。
缺口重识别使用任务的侧栏过滤配置；启用时复用首次识别的区域过滤和必要的裁剪重识别，
结果直接返回调用方，不覆盖逐页 OCR 缓存。
首次识别和重识别都从同一份内存字节计算 `input_sha256` 并解码。补缺时按首次 OCR 选用的
输入摘要分别核对当前页与下一页，换版或缺少对应摘要的识别结果不进入补缺缓存或精修器。

```python
class DeepSeekOCR2Engine:
    def __init__(self, config: OCRConfig) -> None:
        self._config = config
        self._process: SupervisedProcess | None = None
        self._ready = False
        self._pending_resync = False  # 上一响应待 drain

    async def initialize(self) -> None:
        """启动 worker 子进程（deepseek_ocr conda 环境），发送 initialize 命令"""

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        """发送 ocr 命令，worker 完成推理 + grounding + 裁剪，返回 PageOCR"""

    async def reocr_page(
        self, image_path: Path, *, expected_sha256: str | None = None,
    ) -> str:
        """对整页重新 OCR（gap fill 用），返回清洗后的 markdown"""

    async def shutdown(self) -> None:
        """发送 shutdown 命令，终止子进程"""
```

**通信协议**（JSON Lines over stdin/stdout）：
- 请求：`{"cmd": "initialize", ...}` | `{"cmd": "ocr", ...}` | `{"cmd": "reocr_page", ...}` | `{"cmd": "shutdown"}`
- 响应：`{"ok": true, "raw_text": "...", "regions": [...], ...}` | `{"ok": false, "error": "..."}`

**协议失步恢复**：取消操作（CancelledError）可能导致 stdin/stdout 错位，`_desync` 标志触发下次调用前自动重启 worker。

**worker 内部**（`scripts/deepseek_ocr_worker.py`，运行在 deepseek_ocr conda 环境）：
- 加载 vLLM AsyncLLMEngine + ImagePreprocessor
- OCR 流程：预处理 → 推理 → 侧栏过滤与必要的裁剪重识别 → grounding 解析和图片裁剪
- 使用 `asyncio.new_event_loop()` 驱动 vLLM async API

## 6. 输出目录结构

每张照片产出独立目录（文件名来自 `ocr/base.py` 中的 `OCR_*_FILENAME` 常量）：

```
{task_output}/{image_stem}_OCR/
├── result_ori.mmd          # 原始输出（含 grounding 标签）→ OCR_RAW_RESULT_FILENAME
├── result.mmd              # grounding 已解析、图片已裁剪替换的 markdown → OCR_RESULT_FILENAME
├── debug_coords.jsonl      # 侧栏过滤调试坐标（可选）→ OCR_DEBUG_COORDS_FILENAME
├── result_with_boxes.jpg   # 布局可视化
└── images/                 # 裁剪的插图（0.jpg, 1.jpg, ...）
```

### 5.4 ColumnFilter（ocr/column_filter.py）

侧栏检测与过滤模块。输入照片为拍摄的在线文档（语雀等），页面可能包含左栏导航目录和右栏大纲，混入正文会干扰聚类和去重。

```python
class ColumnFilter:
    def __init__(self, min_sidebar_count: int = 5) -> None: ...

    def parse_grounding_regions(self, raw_text: str) -> list[GroundingRegion]:
        """从 result_ori.mmd 解析 grounding 区域及文本"""

    def detect_boundaries(self, regions: list[GroundingRegion]) -> ColumnBoundaries:
        """自适应检测列边界（阈值来自 ColumnFilterThresholds：
        左栏 x1<left_candidate_max_x1 且 x2<=left_candidate_max_x2；
        右栏 x1>=right_candidate_min_x1 且 width<right_candidate_max_width）"""

    def filter_regions(self, regions, boundaries) -> list[GroundingRegion]:
        """过滤侧栏区域，只保留正文"""

    def rebuild_text(self, content_regions: list[GroundingRegion]) -> str:
        """从正文区域重建 grounding 文本（保留标签格式）"""

    def needs_reocr(self, total_count, content_count) -> bool:
        """正文占比 <20% 或 >95% → 需要裁剪重跑"""

    def compute_crop_box(self, boundaries, image_width, image_height) -> tuple:
        """归一化坐标 → 像素坐标裁剪框"""
```

**混合策略**：
1. 第一遍 OCR → grounding 坐标 → 检测侧栏 → 用正文区域的 grounding 文本重建输出
2. 如果正文区域占比异常 → 裁剪图片到正文区域，重新 OCR

**配置项**（OCRConfig）：

- `paddle_use_doc_unwarping: bool = False` — 只对明显卷曲的纸质书页开启 UVDoc。屏幕拍摄、平整纸页、
  扫描件和 PDF 渲染页保持关闭；`basic`、DeepSeek、代码模式和 PPT 模式不支持。该值同时进入 worker
  构造参数、首遍 `predict()`、EngineManager 匹配维度和 geometry cache 指纹。侧栏裁剪后的二次 OCR
  始终固定为 `false`，避免重复非线性变形。structure/VL 初始化或几何握手失败会直接报错并回收
  worker，不再自动降成不产 bbox/插图的 basic。
- `enable_column_filter: bool = False` — 启用坐标侧栏过滤（PaddleOCR 精度不足，默认关）
- `column_filter_min_sidebar: int = 5` — 最少侧栏区域数才触发过滤
- `column_filter_thresholds: ColumnFilterThresholds` — 具体阈值（见下表）

**ColumnFilterThresholds**（所有坐标归一化到 `0..coord_range`）：

| 字段 | 默认 | 说明 |
|---|---|---|
| `chrome_y_threshold` | `80` | 浏览器 Chrome 区域 y 轴上界，避开浏览器标签栏 |
| `min_sidebar_y_spread` | `300` | 候选区域最小纵向跨度，排除聚集顶部的标签 |
| `left_candidate_max_x1` / `left_candidate_max_x2` | `100` / `220` | 左栏候选识别（x1 上界 + x2 上界） |
| `right_candidate_min_x1` / `right_candidate_max_width` | `800` / `200` | 右栏候选识别（x1 下界 + 最大宽度） |
| `left_boundary_padding` / `right_boundary_padding` | `20` / `20` | 边界扩展像素 |
| `left_filter_padding` | `40` | 左侧过滤额外 padding |
| `full_width_threshold` | `700` | 视为全宽元素的最小宽度 |
| `main_content_ratio_threshold` | `0.3` | 分栏验证阈值 |
| `min_validation_count` | `3` | 分栏验证最少样本数 |
| `content_min_ratio` / `content_max_ratio` | `0.2` / `0.95` | 正文占比触发裁剪重跑的边界 |
| `coord_range` | `999` | 归一化坐标上界（与模型约定一致） |

**额外输出文件**：
- `result_ori_filtered.mmd` — grounding 过滤后的文本（当走过滤路径时）
- `result_ori_reocr.mmd` — 裁剪重跑的原始输出（当走重跑路径时）

### 5.5 PaddleOCREngine（ocr/paddle_ocr.py）

PaddleOCR-VL 的 [官方预测接口](https://www.paddleocr.ai/main/en/version3.x/pipeline_usage/PaddleOCR-VL.html)
支持 `repetition_penalty`、`temperature` 和生成长度上限。本仓当前 VL worker 未主动设置重复惩罚；
已安装 PaddleX 的 vLLM server 客户端可向请求传递该值，而其本地模型路径会忽略该参数。重复惩罚会
改变正常代码和表格的输出，不能仅依据参数存在就默认启用；必须区分独立参数消融与后处理折叠。
[HPD-Parsing 文档](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/pipeline_usage/HPD-Parsing.en.md)
对该另一模型的重复输出举例使用 `1.05`；本仓将它作为 VL 消融值，不把该建议当作 VL 的通用默认值。

通过 subprocess 调用独立 conda 环境中的 PaddleOCR，实现环境隔离。

**两个引擎的统一架构**：

| | DeepSeek-OCR-2 | PaddleOCR |
|---|---|---|
| 运行方式 | subprocess worker（deepseek_ocr env） | subprocess worker（ppocr_client env）+ genai_server（ppocr_vlm env） |
| 环境隔离 | conda env `deepseek_ocr` | 两个 conda env（ppocr_vlm + ppocr_client） |
| GPU 占用 | worker 内部加载 vLLM | genai_server 独立管理 |
| 启动方式 | EngineManager 自动启动 worker | EngineManager 自动启动 ppocr-server + worker |
| 通信协议 | JSON Lines over stdin/stdout | JSON Lines over stdin/stdout |

**ppocr-server 自动管理**：EngineManager 在切换到 PaddleOCR 时自动启动 ppocr genai_server 子进程，无需手动执行 `start.sh ppocr-server`。切换到其他引擎时自动关闭。

**两种运行模式**：

1. **Server 模式**（推荐，EngineManager 默认）：`paddle_server_url` 非空
   - EngineManager 自动启动 genai_server 子进程
   - worker 中 `PaddleOCRVL(vl_rec_backend="vllm-server", vl_rec_server_url=...)`
   - VLM 推理交给 genai_server，worker 只做布局分析

2. **本地模式**（兼容）：`paddle_server_url` 为空且 `paddle_server_python` 为空
   - worker 中 `PaddleOCRVL()` 本地推理
   - 不需要 genai_server
   - 适合单机简单场景

```python
class PaddleOCREngine:
    def __init__(self, config: OCRConfig) -> None:
        self._config = config
        self._process: SupervisedProcess | None = None

    async def initialize(self) -> None:
        """启动 worker 子进程，传递 server 配置（scripts/paddle_ocr_worker.py）"""

    async def ocr(self, image_path: Path, output_dir: Path) -> PageOCR:
        """
        通过 JSON Lines 协议与 worker 通信：
        1. 发送 {"cmd": "ocr", "image_path": "...", "output_dir": "..."}
        2. worker 调用 PaddleOCRVL.predict()（自动走 server 或本地）
        3. worker 整理输出目录（重命名 imgs/ → images/，重命名图片为 0.jpg, 1.jpg）
        4. 返回 PageOCR（从 markdown 解析图片引用构造 regions）
        """

    async def shutdown(self) -> None:
        """发送 shutdown 命令，终止子进程"""
```

**通信协议**（JSON Lines over stdin/stdout）：
- 请求：`{"cmd": "initialize", "server_url": "...", "server_model_name": "..."}` | `{"cmd": "ocr", ...}` | `{"cmd": "shutdown"}`
- 响应：`{"ok": true, ...}` | `{"ok": false, "error": "..."}`

**配置项**（OCRConfig）：

| 字段 | 默认值 | 说明 |
|------|--------|------|
| `paddle_python` | `""` | ppocr_client conda 环境的 python 路径（自动检测） |
| `paddle_server_python` | `""` | ppocr_vlm conda 环境的 python（EngineManager 启动 server 用，自动检测） |
| `paddle_server_url` | `""` | genai_server URL（非空启用 server 模式；为空时按 `host/port/api_version` 自动拼装） |
| `paddle_server_host` | `"localhost"` | 自动构造 URL 的主机名 |
| `paddle_server_port` | `8119` | ppocr-server 端口 |
| `paddle_server_api_version` | `"v1"` | server 兼容的 OpenAI API 版本段 |
| `paddle_server_startup_timeout` | `300` | ppocr-server 启动总超时（秒） |
| `paddle_server_connect_timeout` | `2.0` | 单次端口可达性探测超时（秒） |
| `paddle_server_poll_interval` | `2.0` | 启动就绪轮询间隔（秒） |
| `paddle_server_shutdown_timeout` | `10.0` | 关闭阶段 SIGTERM 等待（超时后升级 SIGKILL） |
| `paddle_server_model_name` | `"PaddleOCR-VL-1.6-0.9B"` | server 端模型名称 |
| `paddle_ocr_timeout` | `300` | 单张 OCR 超时（秒） |
| `paddle_restart_interval` | `20` | 每 N 张重启 worker（server 模式建议 `0`） |
| `paddle_worker_script` | `""` | worker 脚本路径；空串回退仓库内默认（支持绝对路径） |
| `paddle_min_image_size` | `64` | 过滤宽或高小于此值的小图标（px） |
| `worker_terminate_timeout` | `5.0` | worker 进程 terminate 等待超时（paddle/deepseek 共用） |
| `worker_stdio_buffer_bytes` | `16 * 1024 * 1024` | worker 子进程 stdio 单行缓冲上限；大图 grounding JSON 单行可能超 asyncio 默认 64KB，放大避免 `LimitOverrunError`（两引擎共用） |

**DeepSeek-OCR-2 配置项**（OCRConfig）：

| 字段 | 默认值 | 说明 |
|------|--------|------|
| `deepseek_python` | `""` | deepseek_ocr conda 环境的 python 路径（自动检测） |
| `deepseek_ocr_timeout` | `600` | 单张 OCR 超时（秒，DeepSeek 推理较慢） |
| `deepseek_worker_script` | `""` | worker 脚本路径；空串回退仓库内默认（支持绝对路径） |
| `model_path` | `"models/DeepSeek-OCR-2"` | 本地权重路径（非 HuggingFace repo id） |
| `gpu_memory_utilization` | `0.75` | vLLM GPU 显存占比 |
| `max_model_len` / `max_tokens` | `8192` / `8192` | vLLM 上下文与生成长度 |
| `base_size` / `crop_size` | `1024` / `768` | 全局视图尺寸 / 局部 tile 尺寸 |
| `min_crops` / `max_crops` | `2` / `6` | 动态 tile 切分数量范围 |
| `normalize_mean` / `normalize_std` | `(0.5, 0.5, 0.5)` / `(0.5, 0.5, 0.5)` | ToTensor 后的归一化参数（需与骨干网络训练一致） |
| `ngram_size` / `ngram_window_size` | `20` / `90` | 循环抑制 ngram 长度 / 滑窗大小 |
| `ngram_whitelist_token_ids` | `{128821, 128822}` | 白名单 token（表格标签 `<td>`/`<tr>` 等不参与循环抑制） |
| `prompt` | `"<image>\nFree OCR.\n<\|grounding\|>Convert the document to markdown."` | 提示词 |

**输出适配**：
- PaddleOCR 原始输出：`{stem}.md` + `imgs/*.jpg`
- 适配为 OCREngine 约定：`result.mmd` + `images/0.jpg, 1.jpg, ...`
- 在独立目录接收重编号的裁图，避免 `10.jpg` 等文件覆盖未移动的源图。
  对 Markdown 与 HTML 图片引用按原名一次性映射到 `images/`，普通正文路径和代码示例保持原样。
  PPOCR 客户端使用 [markdown-it-py](https://markdown-it-py.readthedocs.io/en/latest/using.html)
  判定实际图片。过滤图标时只移除相应图片，原始引用不能认领其他裁图重编号后使用的名称。
  只对解析后可见的图片改名。按[成稿规则](../../../backend/docrestore/output/markdown_refs.py)
  保护公式内示例和代码，金额之间的正文插图仍需核实。客户端和主进程分别在隔离环境中
  解析同一批样例，核对公式原文、图片顺序与实际字节。structure/VL 握手指纹加入图片引用
  规则版本，旧缓存不再复用。basic 不处理这些图片，沿用原指纹。
  从独立 HTML 表格结束的下一行起恢复 Markdown 语法。客户端与成稿解析器核对表后
  围栏里的图片示例及实际图片引用，避免对示例改名并漏掉真实插图。
  过滤前数量与位置一致时，版面记录以可选的布尔字段 `crop_filtered` 标出图标位置。
  首识和缓存重读都跳过这些位置，损坏的区域仍占用其引用。版面图片数量与显示引用无法
  一一对应时不按序猜配，保留正文图片与可用区域。

**限制**：
- 不支持 `reocr_page()`（PaddleOCR 不需要 gap fill 的 re-OCR）
- 不支持 `reset_cache()`（无 prefix cache 机制）

### 5.6 OCR Router（ocr/router.py）

OCR 引擎工厂函数，根据模型标识符创建对应引擎实例。EngineManager 内部调用此函数。

```python
def create_engine(model: str, config: OCRConfig) -> OCREngine:
    """根据模型标识符创建引擎。

    支持的模型：
    - "deepseek/ocr-2" 或 "deepseek" → DeepSeekOCR2Engine
    - "paddle-ocr/ppocr-v4" 或 "paddle-ocr" → PaddleOCREngine
    """
```

**注意**：引擎选择和切换由 EngineManager 负责，router 只是工厂函数。

## 7. 设计决策

### 7.1 为什么用 Free OCR + grounding 组合？
- Free OCR 提供高质量文本识别
- grounding 提供 bbox，可裁剪插图
- 组合使用兼得两者优势

### 7.2 为什么统一为子进程 worker 架构？
- PaddleOCR 和 DeepSeek-OCR-2 的依赖不兼容（vllm 0.8.5 vs 0.9+，torch 2.6 vs 2.8），不能合并 conda 环境
- 统一子进程架构使后端成为轻量协调器，不直接依赖 torch/vllm
- 两个引擎使用相同的 JSON Lines 协议，代码模式一致
- EngineManager 按需切换引擎，同一时刻只有一个占 GPU，前端选择即时生效

### 7.3 为什么 PaddleOCR 额外需要独立 server？
- PaddleOCR 的 VLM 推理（GPU 密集）由 genai_server 管理，worker 只做布局分析
- server/client 分离允许独立部署到不同 GPU
- EngineManager 自动管理 server 生命周期，用户无需手动启动

### 7.4 协议失步恢复
- 取消操作（asyncio.CancelledError）可能导致 JSON Lines 协议失步（写了请求但没读响应）
- `_pending_resync` / `_pending_seq` 记录待消费响应；下次调用先按序号 drain，drain 超时才重启 worker
- 适用于 DeepSeek 和 PaddleOCR 两个引擎

### 7.5 Windows/WSL2 产品复用

Windows 商业首版把 FastAPI、Pipeline 和 OCR 全部运行在托管 WSL2 发行版中，因此本章的 Linux
EngineManager、Worker 协议和 POSIX ProcessSupervisor 继续作为运行事实源。Windows 外壳不直接启动
OCR Worker；GPU 预检、发行版生命周期和跨边界数据路径见
[Windows 外壳与 WSL2 运行时架构](../windows-wsl2-product-architecture.md)。
