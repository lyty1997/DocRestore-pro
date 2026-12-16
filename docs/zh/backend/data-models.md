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

# 数据对象与配置（models.py + pipeline/config.py）

## 1. 职责

定义所有模块间传递的数据结构和配置项，是整个项目的"公共语言"。所有其他模块依赖本模块，本模块不依赖任何其他模块。

规划中的[个人图书馆对象](../wiki-rag.md#41-存储与版本)由资料库模块持有。标签与顶层主题库是多对多关系。
全文与字段索引同代发布，质量告警和向量进度独立记录。个人校对、来源版本、生成依赖、索引任务及
片段向量不改变现有 `PipelineResult` 的含义。
[快照与引用](../wiki-rag-admission.md#51-不变量)分开记录原件、正文和校对底稿的权限。
修订比较覆盖质量告警、缺口、检查结论与定位精度。已确认的字段与普通校对标记分开，
待审建议不参与检索。[恢复](../wiki-rag-admission.md#53-持久化与恢复)只接收正式库，
另核备份之后的限制决定和可信终点。
详见[阅读映射和派生输入](../wiki-rag-reading.md)与[索引发布记录](../wiki-rag-retrieval.md#11-从已录入修订到可见代次)。

## 2. 文件清单

| 文件 | 职责 |
|---|---|
| `backend/docrestore/models.py` | 跨模块数据对象（dataclass） |
| `backend/docrestore/pipeline/config.py` | 配置（pydantic BaseModel，嵌套结构） |

> 数据对象全部 `@dataclass`；配置从 dataclass 迁移到 pydantic `BaseModel`，使用 `model_copy(update=...)` 合并请求级覆盖、`model_dump_json()` / `model_validate_json()` 序列化。

## 3. 数据对象（models.py）

按数据流顺序排列：OCR 产物 → 合并中间产物 → 合并结果 → LLM 分段/精修 → 脱敏记录 → 最终输出 → 进度。

### 3.1 Region

```python
@dataclass
class Region:
    """图片中检测到的区域（插图/截图）"""
    bbox: tuple[int, int, int, int]   # 像素坐标 (x1, y1, x2, y2)
    label: str                         # 区域描述
    cropped_path: Path | None = None   # 裁剪后保存路径（OCR 阶段填充）
```

### 3.2 TextLine

```python
@dataclass
class TextLine:
    """单行文字识别结果（OCR 引擎提供的行级 bbox + text）"""
    bbox: tuple[int, int, int, int]  # (x1, y1, x2, y2) 像素坐标
    text: str
    score: float
```

**用途**：代码模式的抽象产物，与具体 OCR provider 解耦。任意 OCR 引擎只要填充 `PageOCR.text_lines`，即可接入 IDE 布局分析链路（见 `processing/ide_layout.py`、`processing/code_assembly.py`）。

### 3.3 PageOCR

```python
@dataclass
class PageOCR:
    """单张照片的 OCR 结果"""
    image_path: Path                   # 原始照片路径
    image_size: tuple[int, int]        # bbox 所属像素空间尺寸 (width, height)
    raw_text: str                      # OCR 原始输出（含 grounding 标签）
    cleaned_text: str = ""             # 清洗后的纯文本（cleaner 填充）
    regions: list[Region] = field(default_factory=list)
    output_dir: Path | None = None     # 该页输出目录：{output_dir}/{image_stem}_OCR/（OCR 层保证填充，下游可断言非 None）
    has_eos: bool = True               # 是否正常结束（无 eos 可能是循环输出截断）
    text_lines: list[TextLine] = field(default_factory=list)  # 行级 bbox + text + score；代码模式必填，文档模式可空
    ocr_input_path: Path | None = None  # Pipeline 实际送入 worker 的预处理图；原图输入时也显式记录
    layout_regions: list[LayoutRegion] = field(default_factory=list)
    coordinate_space: Literal["input", "derived"] | None = None  # bbox 像素空间来源；无几何时为空
    geometry_image_path: Path | None = None  # bbox 所属实际像素图；input 可直接引用 OCR 输入
    geometry_sha256: str | None = None  # geometry_image_path 文件字节摘要
    ocr_input_sha256: str | None = None  # 引擎核验的首遍 OCR 输入摘要，独立于 bbox 底图
    crop_sha256: dict[str, str] | None = None  # 本轮 OCR 可交付裁图的相对路径与摘要
```

**生命周期**：
- OCR 层创建，填充 `image_path`、`image_size`、`raw_text`、`regions`、`output_dir`、`has_eos`，以及代码模式所需的 `text_lines`；Pipeline 在逐页发布前把本轮实际送入 worker 的路径写入 `ocr_input_path`，再把 `image_path` 恢复为原始来源页标识
- DeepSeek 和 Paddle 命中磁盘缓存时同时带回核验过的 `ocr_input_sha256`。引擎内部裁栏仍继承
  首遍摘要。绑定 PDF 时直接输入与渲染清单核对，手动裁剪输入与实际裁剪图核对。
- 两个引擎在识别与缓存路径上都以 `crop_sha256` 登记本轮裁图，空字典表示无可交付裁图。
  其他已经单独管理图片的输入链路可不提供。下载前复核实际复制的字节，缺失或不符按裁图缺失报告。
- structure/VL 有可信 bbox 时同时填充 `layout_regions`、`coordinate_space`、`geometry_image_path` 与
  `geometry_sha256`：`input` 表示底图与该次 worker OCR 输入逐像素一致，`derived` 表示底图是 UVDoc 等
  预处理后的独立像素平面；两者都不是软降级，无几何输出才统一留空
- 清洗层填充 `cleaned_text`
- 去重层读取 `cleaned_text` 进行合并
- 代码模式从 `text_lines` 进入 IDE 布局识别链路；`image_size` 与 `text_lines.bbox` 均绑定
  引擎核验过的首轮输入字节。发布代码行框时按识别摘要复核底图，换版则标记底图不可用，
  同时停用该页依赖底图的二次识别。旧引擎没有提供摘要时仍按发布时的文件校验。
  手动裁剪后启用代码栏二次 OCR 时必须从 `ocr_input_path` 对应的预处理图裁栏，不能用恢复后的原图
  `image_path`；Pipeline 还会用 `ocr_input_path` + SHA-256 为代码 basic 页发布 input-space geometry ref，
  供 API 精确选择原图或手动裁剪底图。OCR 引擎若不支持行级输出，应在代码模式下明确报告能力缺失而不是
  静默退化

### 3.4 MergeResult

```python
@dataclass
class MergeResult:
    """两页合并的中间结果"""
    text: str                          # 合并后的文本
    overlap_lines: int                 # 检测到的重叠行数
    similarity: float                  # 重叠区域的匹配相似度
```

### 3.5 Gap

```python
@dataclass
class Gap:
    """内容缺口"""
    after_image: str                   # 缺口出现在哪张照片之后（文件名，如 page57.jpg）
    context_before: str                # 缺口前的上下文（最后几行）
    context_after: str                 # 缺口后的上下文（开头几行）
    filled: bool = False               # 是否已通过 re-OCR + LLM 自动补充
    filled_content: str = ""           # 补充的内容
```

### 3.6 MergedDocument

```python
@dataclass
class MergedDocument:
    """合并后的完整文档"""
    markdown: str                      # 合并去重后的 markdown
    images: list[Region] = field(default_factory=list)   # 所有插图
    gaps: list[Gap] = field(default_factory=list)         # 检测到的内容缺口
```

### 3.7 Segment

```python
@dataclass
class Segment:
    """文档分段（供 LLM 逐段精修）"""
    text: str                          # 分段文本
    start_line: int                    # 在原文中的起始行号
    end_line: int                      # 在原文中的结束行号
```

### 3.8 RefineContext

```python
@dataclass
class RefineContext:
    """LLM 精修上下文"""
    segment_index: int                 # 当前段序号（从 1 开始）
    total_segments: int                # 总段数
    overlap_before: str                # 与前段重叠的上下文（空字符串表示第一段）
    overlap_after: str                 # 与后段重叠的上下文（空字符串表示最后一段）
```

### 3.9 RefinedResult

```python
@dataclass
class RefinedResult:
    """LLM 精修单段的结果"""
    markdown: str                      # 精修后的 markdown
    gaps: list[Gap] = field(default_factory=list)
    truncated: bool = False            # LLM 输出是否因 token 上限被截断
```

**截断检测**：Pipeline 通过两种方式检测截断：
1. LLM 返回的 `finish_reason == "length"` → 直接标记
2. 启发式行数比例：输入行数 > 20 且输出行数少于输入的 70% → 标记

### 3.10 RedactionRecord

```python
@dataclass
class RedactionRecord:
    """脱敏记录（不含原始 PII 文本）"""
    kind: str                          # 正则类："credential"|"id_card"|"email"|"host"|"phone"|"bank_card"|"internal_url"
                                       # 词表/实体类："custom_word"|"person_name"|"org_name"
    method: str                        # "regex" | "llm"
    placeholder: str                   # 替换占位符
    count: int                         # 替换次数
```

### 3.11 PipelineResult

```python
@dataclass
class PipelineResult:
    """Pipeline 处理的最终结果"""
    output_path: Path                  # 最终 .md 文件路径
    markdown: str                      # 最终 markdown 内容
    images: list[Region] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    # 结构化软降级警告（#96）：非字符串！是 code+params 对象，前端按 code 本地化渲染。
    warnings: list[PipelineWarning] = field(default_factory=list)
    redaction_records: list[RedactionRecord] = field(default_factory=list)  # PII 脱敏统计
    doc_title: str = ""                # 文档标题（取首个标题，extract_first_heading）
    doc_dir: str = ""                  # 相对 task.output_dir 的子目录名（单目录为 ""）
    # 子文档级错误占位：process_tree 某 leaf 失败时非空、markdown 可能为空；空串=成功。
    error: str = ""
    preview_pages: dict[str, str] | None = None  # 预览页名摘要 → 页图摘要，仅供服务内部核验
    page_keys: set[str] | None = None  # 分册登记的页标文件名摘要

@dataclass
class PipelineWarning:
    """软降级/不完整警告（#96）：i18n code + 参数，前端按 code 翻译渲染，后端不硬编码文案。

    向后兼容：DB 里旧任务的纯中文串反序列化为 code="legacy" + params={"text": 原串}。
    """
    code: str
    params: dict[str, str | int] = field(default_factory=dict)  # 值仅 str/int（可 JSON + i18n 插值）
```

`process_many()` 返回**单个** `PipelineResult`（一个目录一篇文档）。`process_tree()` 多子目录时每个叶子目录一份、聚合为 `list[PipelineResult]`，各自产物位于 `output_dir/{doc_dir}/` 下。

PDF 渲染结果 `PdfRenderResult` 包含成功页数、预期页数和 `pdf_sha256`。普通 PDF 文档和
直解析 PPTX 在交付目录写入 [OriginalBinding](../../../backend/docrestore/output/original.py)。
版本 1 记录种类、原件、成稿及带页标稿的摘要，不含源路径。是否可用须先核对
[任务归属](pipeline.md)，再验证[同版输入](../wiki-rag-admission.md)。

`task_results.warnings` 保存结构化警告数组，兼容旧任务的字符串数组、缺省空数组及历史 NULL。
若记录不可解码或不是数组，读取层单独标示警告不可用，不将内容写入日志。
任务管理器保留分册下标，停止该册的交付和编辑，避免抹去未完成实体检查的信号。

`task_results.preview_pages` 是可空 TEXT。PDF 和直解析 PPTX 在终态事务中保存每个分册
实际渲染页的 SHA-256 映射（UTF-8 文件名摘要到 PNG 内容摘要），不保存文件名明文或图片。
空对象表示无可交付预览，NULL 对应历史结果或无渲染步骤的分册。任务重载沿用当时的映射，
不能根据当下输入目录的渲染清单重新生成。

`task_results.page_keys` 与结果同事务写入，按[可空列迁移](https://www.sqlite.org/lang_altertable.html#alter_table_add_column)。
TEXT 保存该分册实际输入页名的 SHA-256 数组，沿用 `preview_pages` 的页名算法，覆盖普通文档照片、
幻灯片和渲染页。该记录仅区分页标和示例，不证明图片字节同版，不提供原件权限。
人工编辑不扩充登记。旧行及无此登记的模式保留 NULL，损坏记录按空集处理并记录告警。

任务表的 `output_root` 为可空 TEXT 列。新任务登记时从 Storage 规范前缀取得绝对工作目录，
随登记一起写入。`output_dir` 继续保留调用方使用的路径。旧行默认为 NULL。用历史分册的
输出路径和分册相对路径交叉核对目录。失败分册也记录了预期写入位置，只用于限制目录范围，
不能证明成稿存在或单独授权删除。目录冲突时保留记录，恢复登记路径后可重试。
旧任务没有分册记录时无法追溯原别名，只能核对仍在原处的直接目录。

任务表的 `published_reports` 为可空 TEXT 列。新任务认领目录后存储相对于任务输出根的
报告路径 JSON 数组，仅用于对照 Storage 列出的文件。旧行默认为 NULL，详见[本轮交付](pipeline.md)。

> **消费方契约（两处易踩坑）**：① `warnings` 是 `PipelineWarning` 对象列表（`{code, params}`），**不是** `list[str]`——直接拼接/字符串匹配会拿到对象；本地化展示按 `code` 翻译、`params` 插值（对外 JSON 形态见 `json-export.md`）。② `error` 字段是 `process_tree` 部分失败语义的关键：`error` 非空、`markdown` 可能为空的失败子文档**不能**当成功文档入库/展示，前端应显示错误文本而非预览。

### 3.12 TaskProgress

```python
@dataclass
class TaskProgress:
    """任务进度"""
    stage: str                         # ocr / clean / merge / refine / render 等（实现按阶段上报）
    current: int = 0
    total: int = 0
    percent: float = 0.0
    message: str = ""
```

实际使用的 `stage` 取值由 Pipeline 各阶段决定，常见值：`ocr` / `clean` / `merge` / `pii_redaction` / `refine` / `gap_fill` / `final_refine` / `render`；代码模式额外有 `code_layout` / `code_group` / `code_refine` / `code_render`。

### 3.13 PathCandidate / IDEMeta（代码模式）

`processing/ide_meta_extract.py` 从 IDE 顶栏 / tab / breadcrumb 解析每个 column 的文件路径候选。一张图可能给出多个候选（不同来源、不同置信度），Pipeline 选择置信度最高者作为最终路径。

```python
@dataclass(frozen=True)
class PathCandidate:
    path: str | None
    filename: str | None
    language: str | None
    source: Literal["breadcrumb", "tab", "peer", "reference", "content"]
    confidence: float                  # 0.0 ~ 1.0
    raw_text: str = ""
    flags: list[str] = field(default_factory=list)

@dataclass
class IDEMeta:
    column_index: int
    filename: str | None = None        # 例：widget_status.h
    path: str | None = None            # 例：app/core/widget/widget_status.h
    language: str | None = None
    tab_readable: bool = False         # 是否成功识别 tab 文件名
    breadcrumb_readable: bool = False
    raw_tab_lines: list[str] = field(default_factory=list)
    raw_breadcrumb_lines: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    path_candidates: list[PathCandidate] = field(default_factory=list)
    path_confidence: float = 0.0       # 已选路径的置信度
```

### 3.14 CodeColumn（代码模式）

`processing/code_assembly.py` 基于行号锚点把一张图的 OCR `text_lines` 组装为代码栏。`CodeLine` 是单行（行号 + 代码 + 缩进），`CodeColumn` 是同一图同一栏的所有 line 汇总。

```python
@dataclass
class CodeLine:
    line_no: int                       # 行号（OCR 抽取或数值序列推断）
    text: str                          # 不含前导空格的代码内容
    indent: int                        # 缩进字符数（按 char_width 推算）
    bbox: tuple[int, int, int, int] | None = None
    is_inferred_line_no: bool = False  # True = 行号靠数值序列推断而非 OCR 直读

@dataclass
class CodeColumn:
    column_index: int
    bbox: tuple[int, int, int, int]    # 该栏在原图坐标系的范围
    code_text: str                     # 完整代码文本（含缩进 + 换行）
    lines: list[CodeLine]
```

### 3.15 PageColumn（代码模式）

`processing/code_file_grouping.py` 把 `CodeColumn`（来自单张图单栏）与 `IDEMeta`（同栏文件路径候选）打包成 `PageColumn`，作为跨张归类的最小单元。

```python
@dataclass
class PageColumn:
    page_stem: str                     # 来源图片 stem，隔离页使用 ./完整文件名
    column_index: int                  # 该栏在所在图中的列序号
    meta: IDEMeta                      # 文件路径/语言候选
    column: CodeColumn                 # 代码栏组装结果
```

### 3.16 SourceFile（代码模式）

`group_into_files(all_pcs)` 按 path/filename 跨张归类，行号重叠只保留首份；无法确认的 gap 用 `flags` 标记。`SourceFile` 是代码模式 LLM 精修、ocr_postfix、render 阶段的输入输出单元。

```python
@dataclass
class SourceFile:
    path: str                          # canonical path（dir/filename 或仅 filename）
    filename: str
    language: str | None
    pages: list[PageColumn]            # 来源（按行号顺序）
    merged_text: str                   # 拼接后代码（精修阶段会改写）
    line_count: int
    line_no_range: tuple[int, int]
    flags: list[str] = field(default_factory=list)
```

常见 `flags` 取值：`code.group.gap_unknown`（跨页 gap 无法确认）/ `code.refine.*` / `code.repair.*` / `code.postfix.*`，由对应阶段写入。

## 4. 配置（pipeline/config.py）

配置全部使用 pydantic `BaseModel`。字段值按模块分组，下方给出关键字段（完整字段见 `backend/docrestore/pipeline/config.py`）。

### 4.1 ColumnFilterThresholds

侧栏检测阈值独立抽出，方便根据采集设备差异调参。

```python
class ColumnFilterThresholds(BaseModel):
    # 浏览器 Chrome 区域上界（y 轴）
    chrome_y_threshold: int = 80
    min_sidebar_y_spread: int = 300
    # 左右栏候选识别
    left_candidate_max_x1: int = 100
    left_candidate_max_x2: int = 220
    right_candidate_min_x1: int = 800
    right_candidate_max_width: int = 200
    # 边界扩展
    left_boundary_padding: int = 20
    right_boundary_padding: int = 20
    left_filter_padding: int = 40
    # 分栏验证
    full_width_threshold: int = 700
    main_content_ratio_threshold: float = 0.3
    min_validation_count: int = 3
    # 正文占比
    content_min_ratio: float = 0.2
    content_max_ratio: float = 0.95
    # 归一化坐标范围上界（paddle/deepseek grounding 坐标 0..coord_range）
    coord_range: int = 999
```

### 4.2 OCRConfig

字段较多，按子功能分组：

**模型与通用预处理**
- `model: str = "paddle-ocr/ppocr-v4"` — 统一模型标识符（以 `paddle-ocr/` 开头走 PaddleOCR，以 `deepseek/` 开头走 DeepSeek-OCR-2）
- `enable_content_crop: bool = True` — 任务级自动正文裁剪开关；仅当它与服务端 `PipelineConfig.content_crop.enable` 同时开启时，对文档照片的无手动框页面运行自动检测。随 OCR 快照持久化，重试 / 继续保持用户选择；`crop_boxes` 始终优先
- `model_path: str = "models/DeepSeek-OCR-2"` — DeepSeek 本地权重路径
- `gpu_memory_utilization`, `max_model_len`, `max_tokens`
- `base_size=1024` / `crop_size=768` / `max_crops=6` / `min_crops=2`
- `normalize_mean: tuple[float, float, float] = (0.5, 0.5, 0.5)` / `normalize_std`
- `ngram_size=20` / `ngram_window_size=90` / `ngram_whitelist_token_ids={128821, 128822}`
- `prompt: str` — OCR 提示词模板（含 `<|grounding|>`）
- `gpu_id: str | None = None` — `CUDA_VISIBLE_DEVICES`，两引擎通用；`None` 表示自动，`EngineManager.ensure()` 调 `gpu_detect.pick_best_gpu()` 推荐 OCR 默认卡

- `ocr_acceleration_profile: "auto" | "manual" | "gpu_server" | "gpu_balanced" | "gpu_low" | "cpu" = "auto"` — 服务端硬件自适应 profile；`manual` 保留显式配置
- `resolved_ocr_acceleration_profile: str` / `ocr_acceleration_reason: str` — 启动后记录实际命中的 profile 与选择依据
- `ocr_cpu_threads: int = 0` — CPU profile 下 PaddleOCR basic 线程数；`0` 表示自动，profile 解析后落成实际值

**侧栏过滤**
- `enable_column_filter: bool = False` — 默认关闭，PaddleOCR 精度不足
- `column_filter_min_sidebar: int = 5`
- `column_filter_thresholds: ColumnFilterThresholds`

**PaddleOCR 专用**
- `paddle_use_doc_unwarping: bool = False` — 曲面纸页 UVDoc 非线性去畸变；默认关闭以保护屏幕照片、平整纸页、扫描件和 PDF 渲染页，只有明显卷曲书页才显式开启。仅 `vl` / `structure` 支持，`basic` 不支持
- `paddle_python: str = ""` — PaddleOCR worker conda 环境 python 路径
- `paddle_ocr_timeout: int = 300` / `paddle_restart_interval: int = 20`
- `paddle_worker_script: str = ""` — 空串回退仓库内默认路径
- `paddle_server_url: str = ""` — 为空时 EngineManager 按 host/port/api_version 自动拼装
- `paddle_server_model_name: str = "PaddleOCR-VL-1.6-0.9B"`
- `paddle_min_image_size: int = 64`
- `paddle_server_python: str = ""` — ppocr_vlm conda 环境（启 server）
- `paddle_server_host: str = "localhost"` / `paddle_server_port: int = 8119` / `paddle_server_api_version: str = "v1"`
- `paddle_server_startup_timeout: int = 300` / `paddle_server_shutdown_timeout: float = 10.0` / `paddle_server_connect_timeout: float = 2.0` / `paddle_server_poll_interval: float = 2.0`

**子进程共用**
- `worker_terminate_timeout: float = 5.0` — SIGTERM 等待超时
- `worker_stdio_buffer_bytes: int = 16 * 1024 * 1024` — stdio 单行缓冲上限，避免大图 grounding JSON 超 asyncio 默认 64KB 触发 `LimitOverrunError`

**DeepSeek-OCR-2 专用**
- `deepseek_python: str = ""` / `deepseek_ocr_timeout: int = 600`
- `deepseek_worker_script: str = ""` — 空串回退默认路径

**辅助方法**
- `build_default_paddle_server_url() -> str` — 拼装 `http://{host}:{port}/{api_version}`

### 4.3 DedupConfig

```python
class DedupConfig(BaseModel):
    similarity_threshold: float = 0.8  # 行级模糊匹配阈值
    overlap_context_lines: int = 3     # 保留给 LLM 的重叠上下文行数
    search_ratio: float = 0.7          # 取 A 尾部 / B 头部的比例
    # 跨页频率过滤（文本级侧栏去除）
    repeated_line_threshold: float = 0.5  # 行出现页比例 ≥ 此值视为噪声
    repeated_line_min_pages: int = 4      # 总页数 < 此值跳过频率过滤
    repeated_line_min_block: int = 3      # 连续噪声行最小块大小（防误删孤立行）
```

### 4.4 LLMConfig

```python
class LLMConfig(BaseModel):
    provider: str = "cloud"            # "cloud" | "local"
    model: str = ""                    # litellm 模型名
    api_base: str = ""
    api_key: str = ""
    max_chars_per_segment: int = 8000
    segment_overlap_lines: int = 5
    max_retries: int = 2
    # 基础超时（秒）。默认 60（历史曾 600，改小以快速失败 + litellm 自动重试）。
    # 实际 timeout 按 input 字符数线性放大后 clamp 到 [60, timeout_max_s]，见 effective_timeout。
    timeout: int = 60
    timeout_per_1k_chars_s: float = 3.0   # 每 1000 input 字符额外给的秒数（大段 LLM 本身慢）
    timeout_max_s: int = 180              # 单次 timeout 上限，防超长 input 把超时放到天上
    enable_final_refine: bool = True
    enable_gap_fill: bool = True
    # 截断检测启发式
    truncation_ratio_threshold: float = 0.3   # 输出 < 输入 × (1 - ratio) 视为截断
    truncation_min_input_lines: int = 20      # 输入行数 ≤ 此值不触发启发式
    # 全局 LLM API 并发上限（跨所有 pipeline 共享的 asyncio.Semaphore 名额）
    max_concurrent_requests: int = 3
    # 精修结果磁盘缓存：{output_dir}/.llm_cache/ 下按内容哈希落盘，
    # resume 任务自动跳过已精修段；只缓存非截断的成功结果。
    enable_cache: bool = True
```

### 4.5 OutputConfig

```python
class OutputConfig(BaseModel):
    image_format: str = "jpg"
    image_quality: int = 95
```

### 4.6 CustomWord

自定义敏感词条目，可选代号。

```python
class CustomWord(BaseModel):
    model_config = ConfigDict(frozen=True)  # 可 hash
    word: str
    code: str = ""                     # 为空则回退 PIIConfig.custom_words_placeholder
```

### 4.7 PIIConfig

```python
class PIIConfig(BaseModel):
    enable: bool = False
    # 结构化 PII（regex）
    redact_phone: bool = True
    redact_email: bool = True
    redact_id_card: bool = True
    redact_bank_card: bool = True
    redact_credential: bool = True       # 凭据/token（password=/sk-/ghp_/AKIA/JWT 等）
    redact_host: bool = True             # user@host 连接目标（scp/ssh/rsync）
    redact_internal_url: bool = True     # 私有内网 IP / sensitive_url_domains 的 URL
    # 实体 PII（LLM/本地 NER 检测）
    redact_person_name: bool = True
    redact_org_name: bool = True
    # 占位符
    phone_placeholder: str = "[手机号]"
    email_placeholder: str = "[邮箱]"
    id_card_placeholder: str = "[身份证号]"
    bank_card_placeholder: str = "[银行卡号]"
    credential_placeholder: str = "[凭据]"
    host_placeholder: str = "[主机地址]"
    internal_url_placeholder: str = "[内部链接]"
    person_name_placeholder: str = "[人名]"
    org_name_placeholder: str = "[机构名]"
    # 自定义敏感词（每项可选代号）
    custom_sensitive_words: list[CustomWord] = []
    custom_words_placeholder: str = "[敏感词]"
    # 内部 URL 敏感域名后缀（如 antfin.com），host 命中即整体脱敏
    sensitive_url_domains: list[str] = []
    # 安全策略
    block_cloud_on_detect_failure: bool = True
    # 本地 NER（人名/机构名检测，上云前脱敏）
    ner_backend: Literal["spacy", "none"] = "spacy"
    ner_models: list[str] = ["zh_core_web_md", "en_core_web_md"]
```

### 4.8 CodeRestoreConfig

代码模式请求级配置，默认关闭。启用后 Pipeline 走 IDE 截图 → 源文件还原链路。

```python
class CodeRestoreConfig(BaseModel):
    enable: bool = False
    output_files_dir: str = "files"
    file_grouping_strategy: Literal["tab_breadcrumb", "content_only"] = "tab_breadcrumb"
    secondary_column_ocr: bool = False
    secondary_column_ocr_scale: int = 2
    secondary_column_ocr_padding_px: int = 6
    secondary_column_ocr_contrast: float = 1.35
    secondary_column_ocr_sharpness: float = 1.4
    context_root: str = ""              # 只读参考源码根目录，默认关闭
```

当前仅 `tab_breadcrumb` 分组策略可用；`content_only` 是保留枚举，不应在开发中按已实现能力使用。
`secondary_column_ocr` 默认关闭：开启后仅在首轮整图 OCR 与 IDE 行号锚点分析之后逐代码栏裁剪增强、二次
OCR，并把行 bbox 映射回首轮 OCR 输入坐标系；它不是文档正文自动裁剪，也不替代任务级手动 `crop_boxes`。

### 4.9 CodeDiagnostic

代码模式轻量诊断结果写入 `files-index.json` 的 `diagnostic` 字段，并通过实时诊断 API 返回给前端。

```python
@dataclass(frozen=True)
class CodeDiagnosticItem:
    line: int
    column: int = 0
    severity: str = "error"
    category: str = "syntax"       # syntax / semantic / dependency
    code: str = ""                 # parse_error / missing_include / ocr_noise_non_ascii 等
    message: str = ""
    source: str = ""               # parser 或工具名

@dataclass(frozen=True)
class CodeDiagnostic:
    path: str
    language: str
    status: str                     # syntax_clean / syntax_dirty / dependency_dirty / ...
    category: str
    summary: str = ""
    failing_lines: list[int] = field(default_factory=list)
    syntax_errors: int = 0
    semantic_errors: int = 0
    dependency_errors: int = 0
    items: list[CodeDiagnosticItem] = field(default_factory=list)
    tool: str = ""
    duration_ms: int = 0
```

旧字段 `compile_status`、`compile_failing_lines`、`compile_error` 由 `output/code_renderer.py` 从 `CodeDiagnostic` 派生，仅用于历史兼容。

### 4.10 PipelineConfig（总配置）

```python
class PipelineConfig(BaseModel):
    ocr: OCRConfig = Field(default_factory=OCRConfig)
    dedup: DedupConfig = Field(default_factory=DedupConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)
    pii: PIIConfig = Field(default_factory=PIIConfig)
    code: CodeRestoreConfig = Field(default_factory=CodeRestoreConfig)
    ppt: PowerPointRestoreConfig = Field(default_factory=PowerPointRestoreConfig)   # PPTX 还原
    content_crop: ContentCropConfig = Field(default_factory=ContentCropConfig)      # 内容裁剪
    pdf: PdfRenderConfig = Field(default_factory=PdfRenderConfig)                   # PDF 渲染摄取
    db_path: str = "data/docrestore.db"    # SQLite 持久化路径
    debug: bool = True                     # 落盘中间产物到 output_dir/debug/
    profiling_enable: bool = False         # Pipeline 全流程埋点
    profiling_output_path: str = ""        # 空串表示 {output_dir}/profile.json
```

> 任务并发上限从 `QueueConfig.max_concurrent_pipelines` 迁移为
> `LLMConfig.max_concurrent_requests`（语义更精确：限制的是 LLM API 调用并发，
> OCR 仍由 `scheduler.gpu_lock` 强制串行）。

## 5. 被谁依赖

| 消费方 | 使用的类型 |
|---|---|
| `ocr/` | `OCRConfig`, `PageOCR`, `Region` |
| `processing/cleaner.py` | `PageOCR` |
| `processing/dedup.py` | `PageOCR`, `MergeResult`, `MergedDocument`, `DedupConfig` |
| `processing/segmenter.py` | `Segment` |
| `processing/code_file_grouping.py` | `PageColumn`, `SourceFile` |
| `processing/code_diagnostics.py` | `CodeDiagnostic`, `CodeDiagnosticItem` |
| `llm/cloud.py` | `LLMConfig`, `RefineContext`, `RefinedResult`, `Gap` |
| `llm/local.py` | `LLMConfig`, `RefineContext`, `RefinedResult`, `Gap` |
| `privacy/` | `PIIConfig`, `RedactionRecord` |
| `output/renderer.py` | `MergedDocument`, `Region`, `OutputConfig` |
| `pipeline/` | `PipelineConfig`, `PipelineResult`, `TaskProgress`, 全部数据对象 |
| `pipeline/scheduler.py` | `LLMConfig.max_concurrent_requests` |
| `api/` | `TaskProgress`, `PipelineResult` |
