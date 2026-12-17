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

# DocRestore 系统架构

> 本文描述**当前已实现的文档还原引擎**，不把规划能力写成现状。已确认的个人移动图书馆目标、相册与
> 本地后台双路、暂存/显式入库、资料库领域和引用式问答边界见
> [个人移动图书馆产品设计](personal-library-product.md)。后续实现先更新本文及对应模块文档，再修改代码。

#144 对代码、PPT 照片与 PDF 页的扩展按
[出云准入专项设计](backend/pii-cloud-egress-gate.md#代码ppt-与-pdf-扩展)执行，
分别核验源码位置、版面降级和私有工作区生命周期；图片像素不由文本脱敏覆盖。
私有 OCR 在写入前登记受管进程，终止未确认时保留受保护的工作区。独立下载的
部分遮盖稿在所选格式内标明检查状态，包括 XLSX 的第一张工作表。

## 1. 项目概述

DocRestore 将连续拍摄的文档照片还原为格式化的 Markdown 文档（含插图）。

核心挑战：
- 相邻照片存在重叠，OCR 输出会包含重复/循环内容，需要算法级去重并拼接为连续正文
- 需要尽可能保持原文档结构（标题、列表、表格、代码块、插图引用）
- 代码模式需要从 IDE 屏幕照片恢复源文件，保留来源页、行号范围和诊断信息，便于人工审查
- OCR 模型常驻 GPU，支持连续处理多张照片；LLM 精修可配置云端/本地提供方

## 2. 系统架构

```
┌───────────────────────────────────────────────────────────┐
│                        Web 前端层                         │
│       React SPA（上传、进度展示、结果预览、任务历史）      │
└───────────────────────┬───────────────────────────────────┘
                        │ HTTP + WebSocket（Bearer Token）
┌───────────────────────▼───────────────────────────────────┐
│                         对外 API 层                        │
│       FastAPI REST + WebSocket + 分片上传 + Token 鉴权      │
│  /tasks  /uploads  /sources  /filesystem  /results  ...    │
└───────────────────────┬───────────────────────────────────┘
                        │
┌───────────────────────▼───────────────────────────────────┐
│                      Pipeline 编排层                       │
│    TaskManager（SQLite 持久化）+ Pipeline（调度/进度）     │
└─────────┬───────────┬───────────┬───────────┬─────────────┘
          │           │           │           │
┌─────────▼───┐ ┌─────▼─────┐ ┌───▼────────┐ ┌────▼─────┐ ┌────▼─────┐
│   OCR 层     │ │ 清洗/去重  │ │ PII/隐私层  │ │  LLM 层   │ │  输出层   │
│ OCREngine(*) │ │ Cleaner+   │ │ Redactor(*) │ │ Refiner(*)│ │ Renderer  │
│ EngineManager│ │ Dedup+Merge│ │（可选）     │ │（可选）   │ │           │
└──────────────┘ └───────────┘ └─────────────┘ └───────────┘ └───────────┘
(* 抽象接口，可替换实现)
```

### 2.1 层次职责

| 层 | 职责 | 输入 | 输出 |
|---|---|---|---|
| Web 前端 | 用户交互、进度展示、结果预览 | 用户操作 | HTTP/WS 请求 |
| API 层 | 接收请求、任务管理、进度推送 | HTTP/WS 请求 | JSON 响应 |
| Pipeline 层 | 编排处理流程、调度各阶段 | 任务配置 + 图片目录 | `PipelineResult` |
| 处理层 | 独立处理逻辑（OCR/清洗/LLM/输出） | 上一阶段数据对象 | 本阶段数据对象 |

### 2.2 工程评估

这个四层架构是**刚刚好**的：
- 不是过度工程：OCR、去重合并、隐私脱敏、LLM 精修、输出渲染在依赖（GPU/云端）与失败模式上完全不同，天然需要隔离
- 不是欠工程：如果把 OCR/去重/LLM/脱敏混在一起，会导致替换后端、调试与回归验证都非常困难
- 抽象 OCR/LLM/隐私接口是必要的：明确要求后端可配置，并需要在失败时可降级

## 3. 数据流

文档模式是**流式生产者/消费者**：OCR 边产出、LLM 边消费，一个目录视为一篇文档。

```
文档模式（_stream_pipeline）：
  ① OCR 生产者：逐页 OCR → ② 清洗 → ③ 可选来源范围 PII 检查 → 入 page_queue
                                     ∥（并发）
  ④ 流式消费者：逐页增量合并 → ⑤ 按 L* 切段 → ⑥ LLM 段级精修
       （⑦ 满 5 页异步取 PII lexicon）
  收齐后终结化：⑧ 重组 → ⑨ 缺口补充(可选) → ⑩ 整篇精修(可选)
              → ⑪ 程序化去重兜底 → ⑫ 输出 → 单个 PipelineResult

代码模式分支（_code_pipeline）：
  ① OCR text_lines → ② IDE 布局/行号列识别 → ③ 代码栏组装
    → ④ 跨页按路径/文件名分组为 SourceFile → ⑤ LLM 字符级精修/修复
    → ⑥ 轻量诊断 → ⑦ 输出 files/、files-index.json 和兼容 Markdown

PPT 模式分支（_ppt_pipeline，见 ppt-mode.md）：
  ① S2 透视矫正(逐页前处理) → ② VL-1.6 doc_parser 版面识别 + 化学结构裁图
    → ③ 逐页出队 + 按页 LLM 精修(统一开关 enable_refine，与 OCR 重叠)
    → ④ 单页保序组装 → ⑤ 多页按原序合并(不去重)
    → ⑥ 输出 document.md、images/
```

启用隐私时，首轮和代码栏二次 OCR、画布子进程均属于同一私有工作区的写者生命周期；
未确认写者退出前不得回收该目录。代码实体检查未完成时，独立质量报告只公开稳定问题类型、
数值与未完成提示，具体来源和诊断自由文本留在私有工作区。

详细说明（文档模式）：
- ① 文档照片先识别画布，在画布上运行 PP 版面和文字行识别，再把正文候选送入所选 OCR 引擎。
  显式选择 DeepSeek 或 Paddle basic/structure 时仍使用画布前置；现有 PP/VL 纠错和成稿核验不适用，
  质量报告与任务结果须标示未核验，不能伪装为通过。默认 PaddleOCR-VL 保持完整核验。
  裁框危及正文或图表时保留整幅画布。关闭自动裁剪时识别整张原图，手动框以原图坐标确定识别范围。
  三种输入都保留本轮 PP、VL 与最终 Markdown 的核验。PDF 渲染页按原页识别，代码与 PPT 使用各自的模式。
  PDF 渲染目录的页面先按独立自然页保留，不能仅因页尾与页首同文判为照片重拍；真实重拍
  仍需来源证据，质量报告提示待核对。当前 PDF 身份按渲染目录标记判定，混有照片时也采取保留。
  隐私任务另关联相邻页可逐字定位的重叠实体；精修前须等待整份 PDF 页检查，来源证据无法
  关联时报告检查未完成并阻止外发。该等待增加首段延迟与内存占用。
  PP 前置逐页发布进度，连续无新页完成时才触发前置超时；VL 的页数单独上报。
- ② 清洗保留未经定位确认的长重复并报告复核线索。链接目的地属于文档结构。
  多页文档在归并后核对跨页的代码、公式和表格，再清除独立按钮和压缩正文空行。
  来源与精修稿使用相同规则，受保护的示例被误删时回退至来源。
  阅读定位、结构化标题和幻灯片分页也核对完整 HTML 示例范围。示例内部的空行
  不应让后半段被当作新章节。历史导出和界面从整篇核对顶层页标，跳过示例内的注释。
  登记页界可以落在同一段代码的中间，显示时将定位节点放在完整代码之后。
  同页相邻段落即使同文也可能来自独立区域，缺少位置证据时保留并提示复核。仅屏摄文档在
  逐页识别后对照主栏、同一横向栏位内的菜单、同页文字与跨页顺序清除导航。详见[正文裁剪](doc-content-crop.md)
  和[页内清洗](backend/processing.md#51-ocrcleaner-清洗流程)。
  仅当编号、同栏位置和正文唯一映射共同证明相邻列表项颠倒时调整顺序；代码、表格和无法
  唯一映射的块保持原样，并保留原始 OCR 以供复核。
  搜索、首页和目录控件即使被识别为带合并单元格的界面表，也须结合侧栏几何及连续菜单证据判定；
  清除前逐格核对原文和跨行跨列信息，不将普通数据表当作导航；误标为算法的右侧大纲单块仅在
  同页左侧界面证据、带界面图标的标题、多个短标签及独立主栏同时成立时处理。
  若裁图已移除左侧菜单，同轮画布证据经过来源、底图、裁框和文字框验证后可辅助确认左右界面；
  右栏文字及位置仍需与 VL 独立块相互对应，不能只凭标题删除正文。
  清单记录来源哈希、画布回原图的变换、PP 框与置信分，以及实际 VL 输入。画布、模型或核验证据
  失败时任务报错，有待复核线索时向任务结果和质量报告写提示。支持范围、
  坐标与隐私约束见[正文裁剪](doc-content-crop.md#正式文档照片流程)。
  清洗后、归并前执行可验证的局部纠错并记录原文、候选及证据；初始 OCR
  与几何缓存不改。完成后重新核验成稿中是否保留修正，未解决线索仍提示复核，具体规则见
  [证据约束的局部纠错](doc-content-crop.md#证据约束的局部纠错)。
- ③ 普通文档在任务启动时确定实际可用的精修器。关闭精修或缺少精修器时，无论是否启用脱敏，
  都在本机直接归并清洗页并绑定插图，不经过仅为模型回复准备的分段和全文相似去重。
  启用脱敏时，从连续阅读正文取得脱敏编辑，映射回带页锚点的预览和定位。
  本机复核决定绑定整份输入、具体位置和实体类别。正式稿只采纳已核实的模型误检。
  任务级复核编号不会降低精修请求中的身份保护。
  文档精修在相邻清洗页原文上确认重叠和跨页的 Markdown 块，再按原文位置执行结构化与实体检查。
  关闭脱敏时，精修仍须保留来源 H2、同名异值字段、表格和插图的归属与顺序。
  同段拆行字段和重复标题下可对齐的无标签值也参与核对，缺失时回退到来源并提示。
  记录已分别定位后，普通说明文字可以改写。
  原页或版面已确认的实体位置随重叠范围投影到实际保留的正文和定位块；版面整块有 OCR 差异时，
  可用包含实体的逐字上下文在本页唯一定位，无法唯一映射时任务失败并
  记录不含原文的原因码。关闭精修的本地成稿也对照版面证据，见[实体脱敏设计](backend/pii-entity-overredaction-fix.md)。
  本机离线照片命令可显式生成受保护的逐处复核清单，覆盖正文模型命中和未能唯一定位的
  版面模型命中；用户确认后重验来源和决定再交付，可靠字段和结构化敏感范围仍强制保护；
  完全同文且无可靠字段约束的候选可由用户显式分组保留，单项敏感决定优先。未经确认的候选
  不进入正式稿，也不放宽精修请求策略。
  模型回复中新确认的来源编辑在本任务内绑定原文范围，比较和回退时复用；无法安全定位则阻止交付。
  同页多处同文只有各出现位置的遮盖投影完全一致时才共用版面展示；结果不同则不发布该区域。
  无法投影的版面区域不交付，并在结果和语义 sidecar 中报告受影响页数。
  用户要求检查的实体未能全部核查时，允许下载部分遮盖稿。文档和 PPT 的 Markdown
  正文开头保留可见的未完成说明；编辑、重新下载和格式导出继续携带该状态。
  默认阻止向任何目标发送未完成检查的内容。
  本轮页标记绑定任务和文字摘要；模型回复、重识别文本及缓存命中独立复查。
- 文档精修为每组原词和展示代号生成任务内引用。流式切段保留完整引用，本地实体检测还原原词后识别整名。
  插图先按原目录绑定并复制，随后正文和定位产物展开展示代号。段缓存使用文本与引用序号，续跑时绑定本次任务。
- ④ 增量合并使用清洗页的来源重叠行数；空的清洗结果也是有效正文。启用 PII 时，文档和 PPT
  在引入页名、裁图目录时登记本地来源，用编号传递引用。下载正文、插图和两类定位索引共享发布路径，
  缺口补充按编号查回本地页，预览页锚点在本机还原。相邻页重叠结合已发布来源的有限字段上下文，
  实际合并决定供本机脱敏位置投影使用。
  OCR 清洗回退和几何引用警告在隐私任务中不输出来源路径或异常正文。
  任务失败出口按实际隐私配置保护异常摘要和调试文件；不安全的旧失败调试文件禁止复用，原文件保留。
  普通照片的相邻清洗原页若有首尾近似重叠但不能精确归并，保留两页并报告候选的页序与行范围；
  候选在脱敏前按紧邻来源检查，不能由相同遮盖值或非相邻来源触发，也不作为删除依据。精确候选
  须等实际归并结果确定后再决定是否报告，避免前序来源字段冲突使其保留时漏掉复核提示。
  清洗、重叠判定、脱敏定位与精修上下文共用 Markdown 的行边界。行内分隔符不得导致
  误删、误报新的页标或把其他行的遮盖位置投影到正文。
- 代码栏以行级 OCR 结果组装，不使用清洗后的页面正文；超长重复线索须检查实际组装行，关联来源栏、
  文件索引与质量报告。代码可能合法包含重复字符串或标识符，不能仅凭线索改写或删除。
  同路径同行号只有两条不同且非空的候选、票数并列时，先比较可回查的直接行号；两者均可信时，仅在数值和
  字符串一致、差异并非只有空白且识别置信度有足够差距时暂选较高分。核对数值时包括
  [特殊浮点值](https://toml.io/en/v1.0.0#float)和同一行的量值注释，字符串还要比较
  [相邻字面量的组合](https://docs.python.org/3.12/reference/lexical_analysis.html#string-literal-concatenation)。
  同值出现在不同的语句、参数或数组位置时，按[分隔符次序](backend/processing.md)保留分歧。
  Ruby 单字符字符串即使没有引号也按字面量保护。
  其他情况沿用既有投票与顺序，
  全部候选、实际选择和选择依据仍保留待核对；置信度不是原文真值。
- PPT 矫正按上抬比例估计顶部范围，其中包含文字时报告来源页和区域数，供用户区分深色标题与屏幕
  工具栏；任务可关闭上扩而保留透视矫正。范围是近似线索，不自动删除文字，也不适用于手动裁框或
  矫正失败回退。
- OCR 页正文为空时在质量报告保留来源页复核提示；代码模式若已有可用的行级文字则不以空页正文误报。
  该提示不判断原图是否为空白，也不自动填补页眉、页脚或正文。
- 长重复本身不能证明识别幻觉：未经来源确认的精确及近似循环均保留并提示复核，不能仅凭形状截断
  正文、数值、编号或表格单元格。启用精修时，文档发现该线索后停用后续模型处理并保留整篇来源；
  PPT 跳过对应页精修，代码跳过可能共享上下文的整批精修与审计，均报告未精修原因。
- ⑤ 流式切段：`StreamSegmentExtractor` 按 `RateController` 运行时自适应段长 L* 从增长中的文本切段
- ⑥ LLM 精修：逐段修复 markdown 结构，解析 Gap 标记，检测模型截断（`finish_reason == "length"` 或启发式行数比），命中 `LLMCache` 跳过；失败回退原文
  缓存只读取已验证的普通文件，写入使用同目录独占临时文件；私有缓存进一步限制文件所有者、权限和硬链接。
- LLM 入口对所有目标执行任务脱敏策略，策略缺失或不一致时拒发；当前本机传输尚不能证明不会重定向。
  详见 [出云准入](backend/pii-cloud-egress-gate.md#144-出云准入的显式策略与目标判定)。
- ⑦ PII 实体检测（可选）：满 5 页后异步本地 NER 检测（`PIIGuard.detect_entities`，spaCy）取 `EntityLexicon`，供缺口补充 re-OCR 片段复用
- ⑧ 重组从切点两侧取得原文段落和词间分隔，补齐模型回复中缺失的部分。正文行首的精修缩进随结果保存。
- ⑨ 缺口补充（可选）：以原页为来源，读取生产者实际选定的 OCR 输入图进行重识别；
  `OCREngine.reocr_page()` 仍经过 GPU 锁。新文本含长重复线索时保留缺口并报告，避免未经确认
  的重复进入模型或被删除；其他文本按请求级隐私配置送入 `LLMRefiner.fill_gap()`，异常按单个缺口处理。
- ⑩ 整篇精修（可选）按本轮归并使用的页名选择切点，包括跨代码、表格和公式的页界。
  脱敏模式使用本轮请求代号。拼接后重新检查完整文档并提取缺口。
- ⑪ 隐私任务保留无来源证据的重复表、章节和普通正文段落，对段级、缓存命中、完整重组、
  整篇拼接和发布前结果检查 HTML / Markdown 表格与章节；普通段落在完整文档或完整幻灯片页
  中按渲染文字逐次、保序匹配。无精修的非隐私文档同样检查最终清理是否保全这些记录。
  无法证明保留时回退对应来源并报告；格式变化可保留，
  正文改写也可能触发回退。
  普通精修与隐私精修均核对来源表格、插图的所属标题及阅读顺序。普通精修还核对同名 H2 的
  差异记录。重组、整篇缓存读取与发布前共用这些检查，无法对齐时回退并报告。
  以交付端的表格结束位置和成对公式范围确定可见记录。紧接表格的下一行照常核对。
  独立公式作为一段记录参与核对，公式内的示例不能替代实际的标题、表格和插图。
  代码块视觉行号和残留 UI 噪音仍作轻量清理。
- ⑫ 输出：关闭精修时按原文位置执行成稿脱敏，保留已知页锚点和本地插图引用；`Renderer`
  汇总插图复制/重命名，写入 `output_dir/document.md`。隐私任务须同时写入含检查告警的文档元数据。
- 代码模式输出：`render_code_files()` 写出 `output_dir/files/**`、`files-index.json` 和 `document.md`；`files-index.json` 是前端 CodeViewer 的文件列表、来源页、质量 flags 与诊断事实源
- 代码栏二次 OCR 只作为对照：逐栏比较首轮与二次识别的文字、数量和回映坐标，组装仍使用首轮。
  差异及空结果进入质量报告，候选本身不能证明更准确；隐私任务不将原始候选写入交付产物。
- 代码文件身份以本栏实际观察的路径为依据；词表归一、近似路径、同行号与相似代码只能形成候选，
  不能单独证明两个来源属于同一文件。来源路径不足或不同的片段独立保留并提示复核；同一明确路径
  的页面仍可归为一组。跨页重叠只有可信共享行的原文和缩进完全一致、且组内不存在其他同行号分歧
  时才标为确认。同行号不同候选连同来源页、栏和坐标交付到代码索引；隐私任务须先对候选所在栏
  按源码策略检查和脱敏，无法可靠映射或检查未完成时阻止未检查的候选交付。
- 代码修复按实际脱敏区间生成请求引用。基线、补丁和一致性审计在本机用原始拼写及同组头文件诊断。
  请求传递已脱敏的源码窗口、错误码和位置，发布时将命中的引用展开为对应的展示值。

## 4. 目录结构

```
docrestore/
├── backend/docrestore/
│   ├── api/              # FastAPI 应用与路由（REST + WebSocket + 文件上传）
│   ├── pipeline/         # Pipeline 编排与调度
│   ├── ocr/              # OCR 引擎（子进程 worker + EngineManager 按需切换）
│   ├── processing/       # 清洗、去重、IDE 布局、代码组装与诊断
│   ├── privacy/          # PII 脱敏
│   ├── llm/              # LLM 精修（云端/本地）与代码精修/修复
│   ├── persistence/      # SQLite 任务持久化
│   ├── library/          # 显式启用的个人资料库、暂存与版本所有权
│   ├── output/           # Markdown 渲染与代码模式文件输出
│   ├── utils/            # 工具函数
│   └── models.py         # 数据模型
├── frontend/             # React 19 + TypeScript + Vite 前端
├── tests/                # 测试
├── docs/                 # 文档
└── scripts/              # 安装与启动脚本
```

## 5. 关键技术决策

### 5.1 OCR 引擎选择与按需切换
- 主引擎：PaddleOCR（轻量级文档解析）
- 备用引擎：DeepSeek-OCR-2（高精度 grounding OCR，需大显存 GPU）
- **统一子进程架构**：两个引擎均以 subprocess worker 运行在各自的 conda 环境中，通过 JSON Lines 协议通信，后端不直接依赖 torch/vllm
- **EngineManager**：按需切换引擎，同一时刻只有一个引擎占用 GPU。前端选择引擎后，后端自动启动/关闭对应 worker 和 ppocr-server
- OCR Router：统一工厂函数，根据模型标识符创建对应引擎
- **basic 模型兼容**：开发环境显式选择 PP-OCRv6 时，worker 在构造模型前检查 PaddleOCR 与
  PaddleX 均不低于 3.7；不兼容时报告升级方式，不静默切换模型。开发者可显式配置受旧环境支持的
  v5 模型；模型名和真实运行时版本均进入缓存指纹。生产环境继续以固定 profile 校验运行时与模型。
- **文档去畸变策略**：文档照片依赖 PP 和 VL 的同一几何底图，须关闭 UVDoc。
  单独处理 PDF 时，Paddle 的 structure/VL 仍支持显式选择 UVDoc 非线性重映射，默认关闭。
  构造 worker 与每次 `predict()` 都必须传同一布尔值，不依赖 Paddle/PaddleX 默认参数；文档方向分类
  固定关闭。该值是 EngineManager worker 复用和 geometry cache 指纹的一部分，变化时必须重建
  worker 并使旧几何缓存失效；仅切换该值时，VL 使用的模型、GPU 与 server 配置没有变化，必须保留
  已就绪的 ppocr-server，避免无意义的 vLLM 冷启动。structure/VL 的初始化、运行态或几何握手失败
  必须 fail-loud，禁止自动退为不产版面 bbox/插图的 basic 后伪装成功。客户端切换到非 Paddle
  provider 时必须显式清除该 Paddle 专用值，不能继承服务端的 `true` 默认值。
- **bbox 像素空间契约**：structure/VL 必须显式产出 `PageOCR.coordinate_space`，并把
  `image_size`、layout bbox、颜色采样、sidecar 和前端底图绑定到同一像素空间。worker 只有在本次
  文档预处理明确未生效，且 `doc_preprocessor_res.output_img` 与 OCR 输入的解码像素 shape、dtype、内容
  都完全相同时，才可标记为 `input`：此时 `geometry_image_path` 直接引用经 SHA-256 与尺寸校验的
  OCR 输入，不重复写 `coordinate_image.png`。任何像素变化（包括 UVDoc 非线性形变）均标记为
  `derived`，继续保存一份无损坐标图；不能只凭 UVDoc 开关或宽高相同推断 identity，更不能按比例把
  bbox 反算回输入图。geometry manifest schema v6 将输入 SHA-256、正文 SHA-256、配置指纹、坐标空间
  和（仅 `derived`）坐标图 SHA-256 绑定为同一缓存单元，任一不一致即 fail-closed；旧 schema 缓存明确
  失效重跑。新一轮推理必须先隔离旧正文与图片产物，只有本轮实际生成新的 Markdown 后才能提交
  manifest，禁止给旧 `result.mmd` 重新签名。Paddle basic 不伪装成 geometry schema，而使用独立
  `basic_cache.json` commit marker，绑定实际输入、`result.mmd`、`text_lines.jsonl`（含明确不存在状态）、
  输入尺寸和 basic 配置/真实运行时版本指纹；缺清单或任一哈希不符即重跑。这样手动裁剪或代码栏增强即使
  复用稳定文件名，也不会把旧行级 bbox 重新签给新底图。侧栏二次 OCR 的 cropped cache 是首遍 cache 的
  从属事务：resume 必须先用绑定当前源图的首遍 bbox 重放当前裁剪决策；当前页已无需裁剪时直接返回首遍
  结果，需要裁剪时还必须确认稳定路径上的 cropped PNG 确由当前首遍坐标图和当前裁剪框生成，之后才可复用
  cropped 正文与 bbox。Pipeline 原子写逐页 geometry reference，前端处理图 API
  只按该清单读取本轮的原图/content crop/矫正图/UVDoc 图/侧栏裁剪图，不再复制图片；没有清单的旧任务
  才沿用目录探测。每轮 OCR 在引擎初始化前先失效旧 layout/PPT/code sidecar、全部旧页/孤儿页 ref 和
  legacy 坐标副本；structure/VL 随即建立空权威目录，basic/其他引擎则移除该目录，避免首图失败、页数减少或
  structure→basic 重跑混用上一代 bbox。代码模式虽强制 basic，但其行级 bbox 同样需要逐页底图真相源：
  Pipeline 以本轮实际 `ocr_input_path`、`image_size` 和 SHA-256 合成 `coordinate_space=input` 的权威 ref，
  原图页与手动裁剪页可在同一任务中分别引用，禁止再靠目录级 `.content_crop` 猜测。非代码 basic/其他
  引擎仍移除权威目录。API 对 `original` ref 还必须重验任务当前源图 hash 与 OpenCV
  解码尺寸，并要求 sidecar 页尺寸等于 ref 尺寸。清理前必须拒绝 OCR 目录自身的 symlink，并确认解析
  路径仍位于请求的 `output_dir` 内，不能沿目录链接删除输出根之外的同名文件。
- **Storage 边界**：#10 以应用级 `LocalFileSystemStorage` 单实例承接受信工作根；`TaskManager`
  是整次 Pipeline 输出工作区的 owner，API/upload 在受管对象边界访问同一实例。Pipeline/Renderer
  继续使用工作区 `Path`，外部 `image_dir`（NAS、stage 软链或上传完成目录）不强行映射成 outputs key；
  完整契约见 [Storage 专项设计](backend/storage.md) §8。
- **Linux 生产运行时**：生产入口以绝对数据根和经 manifest 校验的只读 prefix 组装 FastAPI、OCR worker、
  同源构建后 SPA 与单一 Storage 实例；运行时不依赖源码 checkout、`PYTHONPATH`、Conda 激活、Node、Vite
  或 Nginx。固定根、readiness、生命周期和 staging 契约见
  [Linux 生产运行时](linux-production-runtime.md)。

### 5.2 去重算法
- 相邻页按来源行的首尾查找完整精确重叠，保留空白、数值和代码差异。
- 至少两条不同的非空行才可作为重叠证据，附近同名字段冲突时保留；行级匹配不能证明全文记录保真。

### 5.3 LLM 精修策略
- 流式按标题/空行切段，段长 L* 由 `RateController` 运行时自适应
- 相邻段保留 backward overlap 提供上下文（拼入段文本，由 LLM 精修时去重）
- 支持云端（litellm）和本地（OpenAI 兼容 API：vLLM / ollama / llama.cpp）两种 provider
- 当前本地 provider 仍要求用户自行部署端点；产品内托管 `llama.cpp`、模型生命周期、readiness 和
  Pipeline 内部端点注入属于 [托管本地 LLM 路线](managed-local-llm-roadmap.md)，L1 的目标组件与事务
  契约见 [详细设计](managed-local-llm-design.md)；两者均尚未实现
- 截断双层检测：模型 `finish_reason` + 输出/输入行数比启发式阈值（`LLMConfig.truncation_*`）
- 代码 refine 模式对大 SourceFile 按行数/字符数自动切块，单个 chunk 失败只回退该 chunk；rewrite 模式不自动切块

### 5.4 并发模型
- GPU 串行（`asyncio.Lock` 保护 OCR 调用 + 引擎切换）
- `EngineManager.switch_lock` 防止并发切换，等待当前 OCR 操作释放 `gpu_lock` 后再切换引擎
- 无组级并发（单任务独占 GPU）；任务级并发由 TaskManager 控制
- **流式并行已落地**：`process_many` 内 OCR 生产者与 LLM 消费者并发；`process_tree` 多子目录用最长目录 warmup cold start 后并发，共享一个 `RateController`。设计反转由来见 `docs/zh/backend/references/streaming-pipeline.md`，事实源以 `pipeline/` 代码和 `backend/pipeline.md` 为准

## 6. 扩展性设计

### 6.1 可替换组件
- OCR 引擎：实现 `OCREngine` Protocol
- LLM 精修：实现 `LLMRefiner` Protocol
- PII 脱敏：实现 `PIIRedactor` 接口

### 6.2 代码模式的 OCR 契约
- 代码模式不绑定具体 OCR provider，不应在 API 或配置层强制切换到 PaddleOCR。
- 代码模式只依赖抽象产物 `PageOCR.text_lines`：任意 OCR 引擎只要填充行级
  `bbox/text/score`，即可接入 IDE 布局分析链路。
- 当前 OCR 引擎未提供 `text_lines` 时，代码模式应明确失败并提示能力缺失，
  而不是静默跳过页面或退化为文档模式。
- 跨编辑器栏粘连的路径框需要以对应栏局部图复识；两种裁图一致才可用于
  文件身份，原候选、分歧和来源均可审计。局部图不修改首轮 OCR 或代码文本，
  不能复识时保留独立来源并提示；整栏二次 OCR 默认仍关闭。

### 6.3 当前边界与未来扩展
- **电脑端准入边界**　[资料库](wiki-rag-admission.md#81-服务与存储)由应用生命周期持有，
  与转换共用工作台认证。关闭时不挂载路由，不创建资料库。启用后由独立根管理内容与限制记录，
  在数据库根维护独立的 `library.db`，在配置根固定库标识和限制终点。输入适配器只接收
  已交付结果或主动提供的文本。暂存、导出、确认与删源各自有持久决定，转换流程不承担录入职责。
  转换开始写入前须完成任务登记，按实际交付子目录检查重用。任务与资料库从同一 Storage
  前缀取得规范工作目录。转换任务库同时保存登记路径和实际工作根，认领、交付和续跑复核
  两者一致。别名轮换后仍按原工作根履行回收责任。转换任务库记录旧任务失去的
  交付范围，删除新任务不会把目录交还给旧任务。原件随正文提供同版依据，缺失时保留正文。
  实施、审查与实测范围见 [#173 验收记录](wiki-admission-acceptance.md)。
- **2026-12-16 首版边界**　暂搁 Android 开发，[电脑端 Wiki 资料库与引用式 RAG](wiki-rag.md)已定稿，
  按 [#171](https://github.com/lyty1997/DocRestore-pro/issues/171) 分期验收。
  单用户实例共享资料和索引，主题库负责分类。工作台复用现有图文联动，在有可比底稿时逐字高亮差异。
  已有结果和直接文档共用暂存、原件对照、显式准入和来源版本。直入文档先确定处理策略再调用 Pipeline。
  检索服务在各路召回前统一解析 `##` 标签与显式范围，后续取证和反链沿用本轮范围并复核权限。
  [暂存与录入详细设计](wiki-rag-admission.md)区分短期上传、已发布暂存和长期引用。录入后可自动
  建议分类和关联，用户采纳后才生效。[阅读与主题](wiki-rag-reading.md)提供固定位置和生成依赖，
  [检索](wiki-rag-retrieval.md)统一候选范围与取证，[Agent 和模型适配](wiki-rag-integration.md)
  按目的核验交付。遵循 [W1–W34](personal-library-product.md#164-电脑端首版冻结清单)，第三方 Agent
  通过 CLI 和 Skill 查阅普通资料、提交待审成果。深度研究在宿主侧执行。后续能力按[验收总表](wiki-rag-verification.md)复核。
- **目标产品已调整（2026-08-24，尚未实现）**：现有 Task/Pipeline 将下沉为高保真处理 Core，其上新增
  持久捕获会话、Staging、Library/Source/Revision、搜索索引和引用式问答。每次移动快门保存系统相册
  并在同一局域网内后台同步已配对本地服务；离网时保留加密队列，R0/R1 不做公网发现、NAT 穿透或
  中继。结束拍摄后先生成暂存文档，用户明确同意后才录入知识库。移动端不得继续暴露“先上传完整批次、
  再创建任务”，也不得在录入前建立索引；详细分层、领域对象和路线见
  [personal-library-product.md](personal-library-product.md)。DocRestore 不运营公网中继；未来异地接入只
  兼容用户自有 VPN、公网网关或用户自建中继，并以
  [mobile-connectivity.md](mobile-connectivity.md) 为专项设计事实源。
- 代码模式已支持 IDE 代码照片 → 源文件、来源图片联动、轻量诊断和单文件编辑保存；仍可继续增强函数级切块、项目级依赖图和成熟代码编辑器组件
- **PPT 还原模式（S0–S6 已落地）**：屏摄幻灯片 → 保序 `document.md`（文字 + 公式 LaTeX + 化学结构裁图），第三消费者分支 `_ppt_pipeline` 与文档/代码模式互斥三选一；设计见 [ppt-mode.md](ppt-mode.md)，子任务树 AGE-83
- **PDF 输入支持（Epic A）**：PDF 逐页渲染（pypdfium2）→ 复用现有 OCR→去重→精修链路，一个 PDF = 一篇文档；摄取入口渲染、单 PDF 落根命中快路、多 PDF 分子目录；设计见 [pdf-mode.md](pdf-mode.md)。
- **PPTX 输入支持（#6）**：PPTX 通过 `python-pptx` 直接解析为 Markdown + images/，不新增第四种处理模式、不进入 OCR；单 PPTX 落根，多 PPTX 分子目录；设计见 [pptx-input.md](pptx-input.md)。
- 前端多文档结果展示已落地基础导航；后续可补真实 fixture 的端到端视觉验证

## 7. 相关文档

- [后端文档索引](backend/README.md)
- [前端文档索引](frontend/README.md)
- [部署指南](deployment.md)
- [Linux 生产运行时与独立 staging 契约](linux-production-runtime.md)
- [Pro 总体架构](pro-architecture.md)
- [个人移动图书馆产品设计](personal-library-product.md)
- [移动连接与用户自托管远程接入设计](mobile-connectivity.md)
- [托管本地 LLM 路线（目标，尚未实现）](managed-local-llm-roadmap.md)
- [托管本地 LLM L1 详细设计（目标，尚未实现）](managed-local-llm-design.md)
- [Windows 外壳与 WSL2 运行时架构](windows-wsl2-product-architecture.md)
- [开发进度](progress.md)
