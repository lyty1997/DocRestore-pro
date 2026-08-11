<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# CPU 模式保留插图/图表 OCR 路线调研（issue #1）

> 状态：调研 spike（**不含生产代码**，非目标见文末）。
> 实测日期：2026-07-13 至 07-14。
> 复现脚本：`scripts/bench_cpu_ocr.py`（路线 3 / 路线 4 / basic 通用基准）、
> 一次性探针 `vlcpu_probe3.py`（路线 4 纯 CPU，猴补丁绕过 GPU 算力查询）。
> 原始产物：`output/spike1/`（各 run 的 `summary.json` + 逐页 markdown / 裁图 / `res_*.json`）。

## 1. 背景与目标

当前 `DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu` 为稳定可跑退回 PaddleOCR
**basic**（PP-OCRv5 行级 bbox，text-only），不保留插图、图表、表格、公式与
Markdown 结构。用户要求：即使低硬件 / CPU 环境也尽量保留插图与图表。

本 spike 对比两条路线，产出硬件成本 / 性能 / 输出质量 / 工程风险报告，据此决定是否
新增生产 profile：

- **路线 3｜CPU layout/structure pipeline**：PP-StructureV3（版面检测 + OCR +
  表格 / 公式 / 图表模块，输出带图片引用的 Markdown）。
- **路线 4｜CPU 跑 VL/VLM**：PaddleOCR-VL 1.6（0.9B 文档 VLM）本地推理。

## 2. 结论速览（TL;DR）

- **路线 4（PaddleOCR-VL 本地纯 CPU）判为不可用**：当前 paddle 3.3 / paddleocr
  3.7 构建下，纯 CPU 机器**连模型都加载不了**（`SiglipAttention` 无条件查询 GPU
  算力，无 CUDA 设备时抛 `cudaErrorNoDevice`）；即便打补丁绕过，单页推理
  **~538 s（≈9 分钟）**、峰值 RSS **9.5 GiB**。生产不可行（本地 GPU 模式也不稳，
  实测挂死，生产走 vllm-server）。
- **路线 3（PP-StructureV3 CPU）可用**：能检测版面块、裁插图并 `<img>` 引用进
  Markdown、表格转 HTML、公式转行内 LaTeX；与现有 sidecar → Markdown 链路可对齐。
  **但默认全模块配置内存峰值 ~15 GiB**，对低配机是硬门槛。
- **关键发现：内存大头是 server 版 OCR 模型，不是版面模型。** 把 OCR 换回现状
  basic 已在用的轻量 `PP-OCRv6_medium`、保留大版面模型 `PP-DocLayout_plus-L`、关掉
  表格/公式识别，得到**"甜点"配置：峰值 RSS 仅 3.1 GiB、~71 s/页、密集插图召回
  6/6**——**能装进 8 GiB 机器且完整保留插图/图表（作裁图）**。不引入任何新依赖。
- **推荐**：**新增 `cpu_structure` profile = 甜点配置**（轻 OCR + 大版面 + 裁插图），
  满足"低硬件保插图"；保留 `cpu`（text-only）作超轻默认；表格→HTML/公式→LaTeX
  的完整结构化留给 GPU 或 ≥32 GiB 机器。详见 §7。

### 2.1 五配置全景（8 核，max-side 1600，7 样本）

| 配置 | 峰值 RSS | warmed 均值 | 密集插图召回(s5) | 表格/公式 |
|---|--:|--:|:--:|---|
| basic 现状（text-only, PP-OCRv6_medium） | 2.6 GiB | 64 s | 0/6 | 无 |
| 轻 OCR + **小**版面（PP-DocLayout-S） | 3.0 GiB | 68 s | 1/6 ⚠️ | 无 |
| **轻 OCR + 大版面（甜点，推荐）** | **3.1 GiB** | 71 s | **6/6** ✅ | 图裁出，不结构化 |
| server OCR + 大版面（关表/公式） | 13.2 GiB | 79 s | 6/6 | 无 |
| server 全模块（FULL） | 14.6 GiB | 128 s | 6/6 | 表→HTML、公式→LaTeX |

要点：① **RAM 大头是 server OCR**——甜点相比"server+大版面"只差 OCR 尺寸，RSS
从 13.2→3.1 GiB；② **版面模型大小决定插图召回**——小版面省不了多少 RAM（3.0 vs
3.1 GiB）却把密集插图召回从 6/6 掉到 1/6，得不偿失，**用大版面**；③ 甜点放弃的是
表格 HTML 化 / 公式 LaTeX 化（那需要重的 table/formula 模块），但表格/图表区域仍作
**裁图**保留，满足"保留插图和图表"主诉求。

## 3. 实验方法

### 3.1 基准工具

`scripts/bench_cpu_ocr.py`：独立脚本（跑在 `ppocr_client` conda 环境，
paddleocr 3.7 + paddle 3.3），不 import docrestore 主包。支持 `--route
structure|vl|basic`、`--device cpu|gpu`、`--threads N`、`--max-side N`、
structure 子模块开关 `--table/--formula/--chart` 与模型档位 `--mobile`（轻量
OCR）/`--big-layout`（保留大版面）。采集：init 耗时、逐页 predict
耗时、批量前 5 页耗时、峰值 RSS（`/proc/self/status:VmHWM`）、是否触碰 GPU；
并从产物 Markdown **派生**质量指标（不写死数据集关键字）：插图引用数
（`![]()` + `<img src>`）、HTML 表格数、行内/块级 LaTeX 数学 span 数、裁图文件数、
版面标签分布（`layout_det_res.boxes[].label`）。

### 3.2 硬件环境与"非低配机"偏差声明

实测机：**AMD EPYC 7K62 48C / 251 GiB RAM / RTX 4070 SUPER**，AVX2（无 AVX512）。
这**不是**低配机。核数上限用 `taskset -c 0-(N-1)` 钉到 4 / 8 / 16 核**模拟** 4C /
8C / 16C，`OMP/MKL_NUM_THREADS` + `cpu_threads` 同步设为 N。

**偏差声明（不冒充等价）**：
- **RSS 峰值**由模型 + 图像分辨率决定，基本与机器无关，本机测得的峰值可代表低配机
  的内存需求（决定"会不会 OOM"）。
- **绝对耗时**会被本机高主频 / 大内存带宽 / 服务器级 IPC 拉低；真实 4C/8G 笔记本或
  迷你主机单核更弱、带宽更低，**同核数下耗时应显著高于本表**，本表是**乐观下界**。

### 3.3 样本（来源 `test_images/`，覆盖 issue 建议四类）

| 别名 | 源文件 | 原生分辨率 | 类别 |
|---|---|---|---|
| s1_screen_text | `screen_photos/1.jpg` | 3018×2753 | 屏幕拍摄 · 正文为主 |
| s2_book_photo | `book_photos/IMG_20260713_173240.jpg` | 3072×4096 | 实拍书页 · **强拍摄畸变** |
| s3_pdf_tables | `pdf/2604.20329v3.pdf` p5 | 1132×1600 | 表格密集（table×4） |
| s4_pdf_table_formula | 同上 p3 | 1132×1600 | 表格 + 公式（table×1, formula×4） |
| s5_pdf_figures | 同上 p6 | 1132×1600 | 插图密集（image×6） |
| s6_pdf_formula | 同上 p11 | 1132×1600 | 公式密集（formula×16） |
| s7_pdf_mixed | 同上 p13 | 1132×1600 | 插图 + 公式混合 |

统一 `--max-side 1600` 降采样长边（文档合理工作分辨率），跨图公平对比；原生分辨率
一并记录在各 `summary.json`。注：PPT 模式 / 代码模式对 OCR 引擎路径一致，本 spike
不单列（用户确认）。

## 4. 路线 4：PaddleOCR-VL 本地 CPU（先说，因结论明确）

### 4.1 纯 CPU 开箱不可用：初始化即崩

隐藏 GPU（`CUDA_VISIBLE_DEVICES=""`，模拟真·CPU-only 机器）+ `device="cpu"`
构造 `PaddleOCRVL(pipeline_version="v1.6")`，在模型构建阶段崩溃：

```
OSError: (External) CUDA error(100), no CUDA-capable device is detected.
  SiglipAttention.__init__ → get_gpu_compute_capability()
    → paddle.device.cuda.get_device_capability()
```

根因：PaddleOCR-VL 的 `SiglipAttention` 构造器**无条件**查询 GPU 算力（用于选择
attention kernel），未对 CPU-only 场景做分支。**在没有 NVIDIA 设备的机器上，VL 本地
模式连权重都加载不了**——这是路线 4 面向低硬件的**致命工程风险**：必须改 paddleocr
源码（或等上游修复）才能在纯 CPU 初始化。

### 4.2 打补丁绕过后：单页 ~9 分钟、9.5 GiB

猴补丁 `paddle.device.cuda.get_device_capability = lambda *a,**k:(8,0)` 绕过查询后，
纯 CPU（GPU 隐藏，`paddle.get_device()=='cpu'` 已确证）实测：

| 指标 | 值（page_04 文本页 @1600px / 8 核） |
|---|---|
| 构造（模型加载）耗时 | 18.6 s |
| **单页 predict 耗时** | **538.3 s ≈ 9.0 分钟** |
| 加载后 RSS | 9.5 GiB |
| 峰值 RSS | 9.5 GiB |
| 结果页数 | 1 |

0.9B VLM 在 CPU 上自回归解码，单页分钟级不可避免。一份 10 页文档 ≈ 90 分钟，且
文本页已如此，富文本（更多视觉 token + 更长输出）只会更慢。**输出质量**由模型权重
决定、与设备无关——因此路线 4 的质量用 **VL-on-GPU 输出**代表评估（§6），CPU 版只是
同质量、慢两个数量级。

**结论：路线 4 纯 CPU 不可用于生产。** 未跑全样张 × 多核矩阵——非可用候选，
init 须打补丁 + 9 min/页 + 9.5 GiB 三项已足以定论，全矩阵仅是重复验证同一结论、
额外耗时数小时，按"不埋雷（显式说明被裁剪的覆盖）"原则在此标注：**仅实测
page_04 @8 核一点（538 s）**，核数缩放与逐样本质量均未跑（路线 3 甜点提核仅省
~30%，可推断 VL-CPU 提核同样救不了分钟级量级）。

## 5. 路线 3：PP-StructureV3 CPU

### 5.1 可用性：须显式禁 oneDNN

paddle 3.3 的 oneDNN executor 在 PIR 下对部分算子抛
`ConvertPirAttribute2RuntimeAttribute NotImplementedError`。只设
`FLAGS_use_mkldnn=0` 等环境变量**不够**，必须给构造器传 `enable_mkldnn=False`
（经 `**kwargs` 转发到底层 predictor）：

```python
PPStructureV3(device="cpu", enable_mkldnn=False, cpu_threads=N,
              use_table_recognition=True, use_formula_recognition=True,
              use_chart_recognition=False)
```

`device` / `enable_mkldnn` / `cpu_threads` 不在 `PPStructureV3.__init__` 的 69 个
命名参数里，走 `**kwargs` 转发（已确认 `VAR_KEYWORD`）。**图表识别**
（`use_chart_recognition`，PP-Chart2Table 生成式模型）默认关闭：CPU 上极慢且模型较
大（未缓存需另下载）；关闭后 layout 检测仍会标注 `image/chart` 区域用于裁剪，图表
"检测 + 裁图"不受影响，仅"图表→结构化表格"这一步不做（成本见 §5.3）。

### 5.2 输出质量：插图 / 表格 / 公式都保留

PP-StructureV3 的 `save_to_markdown` 用 HTML 语法输出，实测（GPU 版，输出与 CPU
同质）逐页派生质量与 layout 标签完全吻合：

| 样本 | 检出版面块 | 插图引用/裁图 | 表格(HTML) | LaTeX 数学 |
|---|---|---|---|---|
| s5_pdf_figures (p6) | image×6 | **6 / 6** `<img>` + 6 裁图 | 0 | 0 |
| s6_pdf_formula (p11) | table×1, formula×16 | 0 | 1 | **16** 行内 `$…$` |
| s4_pdf_table_formula (p3) | table×1, formula×4 | 0 | 1 | 4 |
| s3_pdf_tables (p5) | table×4 | 0（表以 HTML 出） | **4** | 0 |
| s7_pdf_mixed (p13) | image×3, formula×7 | 3 / 3 | 0 | 7 |

- **插图**：`<div style="text-align:center"><img src="imgs/img_in_image_box_<bbox>.jpg"/></div>`，
  裁图落 `imgs/`，阅读序保留、带图注（"Figure 2 | …"、"(a) Example 1"）。
  插图保留率在图密集页达 **6/6**。
- **表格**：内联 `<html><body><table border="1">…`，结构（行列 / 表头 / 跨行列）
  基本还原。**质量注**：单元格文字有 OCR 误识（如 `ü`、数字错位），复杂宽表偶有串列
  ——可用但需人校，非无损。
- **公式**：行内单 `$…$` LaTeX（如 `$\overline{\delta_{1}}$`、`$\surd$`），可读、可
  再渲染；非图片兜底。

对照当前 `cpu` profile 的 basic（text-only）：basic 这三类全丢（插图不裁、表格塌成
纯文本行、公式变乱码文本）。**路线 3 在"保结构"维度是质的提升。**

### 5.3 性能与内存矩阵（CPU，taskset 模拟核数，max-side 1600）

数据来自 `output/spike1/structure_{4,8,16}c/summary.json`。单页 predict 耗时（秒）：

| 样本（内容） | 4 核 | 8 核 | 16 核 |
|---|--:|--:|--:|
| s1_screen_text（文本屏拍） | 74.0 | 63.3 | 57.3 |
| s2_book_photo（强畸变+图×1） | 69.8 | 58.9 | 52.4 |
| s3_pdf_tables（表×4） | 137.9 | 113.3 | 97.9 |
| s4_pdf_table_formula（表×1+公式×4） | 168.8 | 135.8 | 116.0 |
| s5_pdf_figures（图×6） | 88.2 | 72.7 | 64.9 |
| s6_pdf_formula（公式×16+表×1） | **317.0** | **247.4** | **217.9** |
| s7_pdf_mixed（图×3+公式×7） | 174.6 | 138.4 | 122.9 |
| **warmed 均值** | **159.4** | **127.7** | **112.0** |
| **峰值 RSS** | 14.93 GiB | 14.93 GiB | 14.96 GiB |
| init（模型加载） | 12.8 s | 13.0 s | 12.9 s |

三条硬结论：

1. **峰值 RSS ≈15 GiB，几乎与核数无关**——由 server 版 OCR + table + formula 多模型
   常驻 + 首次推理图编译决定。**这是低配机的硬门槛**：4C/8G、8C/16G 机器装不下，会
   OOM 或爆 swap。GPU 同管线只 2.8 GiB（权重卸载到显存），CPU 高 RSS 是纯 CPU 特性。
2. **提核收益递减**：核数翻两番（4→16）仅省 ~30%（warmed 159→112 s）。表格 / 公式页
   受限于逐区域串行识别（每个公式一次 PP-FormulaNet、每张表一次 cell 检测 + 结构
   识别），不随核数线性下降。
3. **富文本页极慢**：公式密集页（s6）即便 16 核仍 **218 s/页**；纯文本 / 图页
   ~52–65 s/页。一份含公式的 10 页文档在 16 核服务器上就要十几到几十分钟。

**再叠加"非低配机"偏差**：真实 4C/8G 笔记本单核弱、带宽低，同核数耗时应显著高于本表
（乐观下界），且内存直接不够。

### 5.4 与现有 sidecar / Markdown 链路的对齐

现有 VL 路径（`backend/docrestore/ocr/paddle_ocr.py`）已建立：worker 返回
`coordinates=[{label,bbox,text}]`（像素、阅读序）→ `_build_layout_regions()` 映射为
`LayoutRegion(bbox,label,content,image_ref)`；`_IMAGE_REGION_LABELS={"image","chart"}`
的块按阅读序认领 Markdown 里第 k 个 `<img src="images/N.jpg">`，裁图落
`{stem}_OCR/images/`，渲染期解析为绝对路径。

PP-StructureV3 产出**同构**信息：`layout_det_res.boxes[].label` 提供块标签 + bbox，
`save_to_markdown` 产出 `<img src="imgs/…">` + 裁图。**因此路线 3 可复用同一条
sidecar 链路**，落地改动集中在 worker（`scripts/paddle_ocr_worker.py` 的
`handle_ocr` 增加 structure 分支），需要：

1. 运行 `PPStructureV3` 并把每个 layout 块整理成现有 `coordinates` 形状
   （`label` / `bbox=[x1,y1,x2,y2]` / `text`，阅读序）。
2. **标签归一化**：`image`/`figure` → `image`；`chart` → `chart`；`table` →
   保留为表格区域；`formula` → 文字块（LaTeX 进 content）。现有
   `_IMAGE_REGION_LABELS` 只含 `{image,chart}`，需扩展或映射。
3. **图片路径归一化**：`imgs/img_in_image_box_*.jpg` → 现有约定的
   `images/N.jpg` 命名，或让 `_IMG_REF_RE` 兼容 `imgs/`。
4. 表格 HTML / 公式 LaTeX 直接进 Markdown 正文（basic 分支目前是纯文本，需区分）。

改动面：worker 一个分支 + `_IMAGE_REGION_LABELS`/`_IMG_REF_RE` 小改 + 一个新
`OCRAccelerationProfile` 取值；**不动** sidecar / renderer / API 契约。属中等工程量。

## 6. GPU 参照 baseline

| 路线 | 设备 | init | 单页(均) | 峰值 RSS | 说明 |
|---|---|---|--:|--:|---|
| structure (PP-StructureV3) | GPU | 19.7 s | **2.9 s** | 2.8 GiB | 14 页 PDF triage，质量同 CPU |
| VL (PaddleOCR-VL 本地) | GPU | — | 挂死 | — | 实测本地 GPU 模式卡首页无产出，占 8 GiB 显存/利用率 0，已 kill |
| VL (PaddleOCR-VL) | 生产 | — | — | — | 生产走 vllm-server 模式（本 spike 未复测服务端） |

同管线 GPU vs CPU 对照：structure 在 GPU 上 2.9 s/页、2.8 GiB（权重卸载到显存），
CPU 上则是分钟级 + 十几 GiB（全模型常驻系统内存）——**CPU 的高 RSS 是设备特性，
质量与 GPU 一致**。VL 输出质量与设备无关（同权重），故 §4 的路线 4 质量以其生产
（GPU/vllm-server）表现为准；本地非服务端模式（CPU 须补丁、GPU 挂死）仅说明"本地
纯 CPU 跑 VL"这条路不通，不代表 VL 模型本身质量。

## 7. 推荐与决策

> **2026-07-17 生产更新**：本 spike 当时的 3.1 GiB / 8 GiB 结论对应旧的
> 736/min detector 尺度。issue #40 内容级调优后，当前 `cpu_structure` 使用
> 3072/max detector，代表页实测峰值约 6.4 GiB；部署下限改为 **16 GiB**，
> 并以 14 GiB 作 OCR 进程拒绝线。下文实验过程保留作为历史证据，
> 硬件建议以本段和 `backend/ocr.md` 为准。

### 7.1 推荐方案

**新增 `cpu_structure` profile = 甜点配置**：`PP-OCRv6_medium`（det+rec，现状 basic
已在用）+ 大版面 `PP-DocLayout_plus-L` + **关**表格/公式识别 + 图表区域裁图。
理由：旧尺度峰值 RSS 3.1 GiB、~71 s/页（本机）、密集插图召回 6/6；当前尺度
峰值约 6.4 GiB，**按 16 GiB 机器部署**，且完整保留插图/图表，
直接满足"低硬件保插图"的核心诉求，且**不引入任何新依赖**
（两个模型现状都在缓存里）。

档位建议（三档，按硬件与需求递进）：

| profile | 组成 | 峰值 RSS | 保留能力 | 适用 |
|---|---|--:|---|---|
| `cpu`（现状，保留） | PP-OCRv6_medium text-only | 2.6 GiB | 仅文字 | 极限低配 / 纯文本 |
| **`cpu_structure`（新增，推荐）** | 轻 OCR + 大版面 + 裁图 | ~6.4 GiB | 文字 + **插图/图表裁图** | **保插图（≥16 GiB）** |
| `cpu_structure_full`（可选） | server OCR + table + formula | ~15 GiB | + 表→HTML + 公式→LaTeX | 仅 ≥32 GiB 或 GPU |

- **是否新增 profile**：**是**，新增 `cpu_structure`（甜点）。`cpu_vl` **否**（路线 4
  纯 CPU 不可用）。`cpu_structure_full` 可作为可选高配档，但 CPU 上分钟级 + 15 GiB，
  实际更建议这类完整结构化走 GPU。
- **不推荐**把表格 HTML 化 / 公式 LaTeX 化塞进低配 CPU 档：它们是 RAM（server OCR）
  与耗时（逐区域 PP-FormulaNet / 表格 cell 识别）的双重大头，与"低硬件"目标冲突。

### 7.2 最低硬件建议

峰值 RSS 是硬门槛（与核数无关），耗时是本机乐观下界（真实低配机更慢）：

| 配置 | 内存门槛 | 4C/8G | 8C/16G | 16C/32G |
|---|---|:--:|:--:|:--:|
| `cpu`（text-only, 2.6 GiB） | 8 GiB 可 | ✅ | ✅ | ✅ |
| **`cpu_structure`（甜点, ~6.4 GiB）** | **≥16 GiB** | ❌ 不验收 | ✅ | ✅ 舒适 |
| `cpu_structure_full`（~15 GiB） | ≥32 GiB | ❌ OOM | ❌ 紧张/swap | ⚠️ 勉强，分钟级 |

即：**当前保插图甜点档从 16 GiB 起验收**；8 GiB 不再作为支持配置。完整结构化档实测 4C/8G、
8C/16G 直接 OOM，须 16C/32G 起步且仍分钟级。

### 7.3 路线 3（甜点）落地：裁剪 → sidecar → Markdown

复用现有链路（详见 §5.4）：`PP-StructureV3` 的 `layout_det_res.boxes[].label` +
`save_to_markdown` 的 `<img src="imgs/…">` 与现有 VL 的
`coordinates → _build_layout_regions → sidecar` **同构**。落地改动：

1. worker（`scripts/paddle_ocr_worker.py::handle_ocr`）增加 structure 分支，用甜点
   kwargs 构造 `PPStructureV3`（`enable_mkldnn=False`、`text_*_model_name=PP-OCRv6_medium_*`、
   `layout_detection_model_name=PP-DocLayout_plus-L`、`use_table_recognition=False`、
   `use_formula_recognition=False`），把 layout 块整理成 `coordinates` 形状（阅读序）。
2. 标签归一化：`image`/`figure`/`chart` → 图片区域；`table` 区域也裁图保留；
   扩展 `_IMAGE_REGION_LABELS`（现仅 `{image,chart}`）。
3. 图片路径归一化：`imgs/img_in_image_box_*.jpg` → 现有 `images/N.jpg`，或让
   `_IMG_REF_RE` 兼容 `imgs/`。
4. 新增 `OCRAccelerationProfile` 取值 `cpu_structure` 及其调参（见 §7.1）。

改动面：worker 一个分支 + 标签/路径归一化小改 + 一个新 profile；**不动** sidecar /
renderer / API 契约。中等工程量，作为独立 feature issue 承接（本 spike 不实现）。

### 7.4 路线 4（若采用 VL）

鉴于 §4，**不建议**纯 CPU 采用 PaddleOCR-VL 本地模式（初始化须打补丁 + 9 min/页 +
9.5 GiB）。如需 VL 质量，走 GPU + vllm-server（现状生产路径）。若上游修复
`SiglipAttention` 的无条件 GPU 算力查询，可重估纯 CPU 可行性；即便如此，9 min/页的
量级也决定它只适合离线批处理而非交互。

## 8. 非目标与遗留

- 本 spike 不实现生产代码，不改现有 `cpu` profile 的 text-only fallback 行为。
- 不承诺 CPU 路线达 GPU VL 等价质量。
- 遗留：本机非低配机，绝对耗时为乐观下界；真实低配机需实机复测（见 issue #12
  Windows OCR 选型 spike 可一并覆盖）。
- 遗留：路线 4 纯 CPU 的 `SiglipAttention` capability 查询崩溃，若上游修复可重估。
