<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0
-->

# PPTX 输入支持（#6）

> 真相源：本文件。PPTX 是输入摄取能力，不新增第四种处理模式；输出仍是 Markdown + images/。

## 1. 背景与目标

当前 PPT 模式主要面向屏摄幻灯片图片。#6 要求用户可直接输入 `.pptx`，产出 Markdown，保留页序、文字和可提取图片/图表。

目标：
- 支持本地上传、服务器 source stage 和直传 `image_dir` 中的 `.pptx`。
- 一个 PPTX = 一篇文档；多个 PPTX = 多个 `PipelineResult`。
- 输出 `document.md`，图片落 `images/` 并用相对 Markdown 引用。
- 依赖缺失时 fail-closed，错误信息指向 `python-pptx`。
- **左侧「原文件」预览逐页显示幻灯片的真实渲染图**，与右侧还原 Markdown 逐页对比（复用现有源图/滚动同步链路）。

非目标：
- 不把 PPTX 幻灯片渲染图再喂 OCR —— 渲染图**只作预览对比**，Markdown 仍由 `python-pptx` 抽取。
- 不承诺复杂 SmartArt、动画、嵌入对象或动态图表的像素级还原。

## 2. 方案选择

### 2.1 内容抽取：python-pptx 直接解析

任务开启隐私脱敏时，流水线在开始摄取前拒绝 PPTX 输入。直解析同时产生正文、嵌入图片和逐页预览，
目前缺少覆盖这三类产物的脱敏流程；更换输出目录也不能使这类输入具备脱敏能力。

直接解析与计算原件摘要共用同一份 PPTX 字节。交付时将其与两份 Markdown 绑定，
供[资料库原件核对](wiki-rag-admission.md)使用。预览路径中的临时 PDF 摘要仅属于渲染缓存。

| 候选 | 取舍 | 结论 |
|---|---|---|
| LibreOffice headless 渲染后 OCR | 把可结构化文本先栅格化再 OCR，反而丢结构、慢、失败面大 | 不选 |
| python-pptx 直接解析 | 纯 Python，项目已作为运行时依赖；稳定抽取文本、表格、图片、chart 元数据 | **选用** |

### 2.2 幻灯片预览渲染：LibreOffice → PDF → pdfium（#6 增补）

原设计把「渲染幻灯片截图」与「引入 LibreOffice」都列为非目标；但左侧只有文件名、看不到每页内容、无法与还原结果对比，实际不可用。故**增补**：仅为**预览对比**渲染每页幻灯片图片。

| 候选 | 取舍 | 结论 |
|---|---|---|
| 前端渲染 .pptx | 浏览器无可靠 pptx 渲染库 | 不选 |
| 解析内容重建 HTML 卡片 | 无依赖，但左侧≈右侧（都是抽取内容），失去「原貌对比」价值 | 不选 |
| LibreOffice `--convert-to pdf` → pdfium 逐页栅格化 | 忠实原貌；**复用现有 PDF 栅格化**（`render_pdf_to_dir`）；仅新增 soffice 系统依赖，缺失时 fail-closed 降级 | **选用** |

工程判断：**刚刚好**。内容抽取仍走轻量 python-pptx；预览渲染复用 PDF 已验证的 pdfium 链路，只多一层 `soffice` 转换。soffice 不可用时不阻断 Markdown 产出，只挂软降级提示（见 §8）。

## 3. 数据流

1. API/上传层允许 `.pptx`，并执行输入类型互斥：图片 / PDF / PPTX 三者同批只能选一种。
2. `Pipeline.process_tree()` 入口先扫描根层 `.pptx`。
3. 若存在 PPTX，直接解析并写出结果，**不进入 OCR**、不持 `gpu_lock`。
4. 单 PPTX 写到 `output_dir/document.md`；多 PPTX 分别写到 `output_dir/{safe_stem}/document.md`。
5. 每页在 `.document.anchored.md` 中保留 `<!-- page: {safe_stem}_slide_0001 -->` 锚点；下载版 `document.md` 不含锚点。

## 4. 输出契约

每张 slide 转为一个 Markdown 小节：

```markdown
# Slide 标题

正文段落

<table>...</table>

![图片](images/deck_slide_0001_image_01.png)

## 图表：销售趋势

- 系列A: 一月=10, 二月=12

---
```

解析规则：
- 标题：优先取 title placeholder；否则取首个非空文本框首行；仍无则用 `Slide N`。
- 文本框：按段落读取，保留项目符号层级的缩进语义。
- 表格：转 HTML `<table>`，复用现有 Markdown/导出链路可读性。
- 图片：抽取 `PICTURE` shape 的二进制，写入 `images/`，文件名带 slide 序号和图片序号。
- 图表：读取 chart 标题、series 名称、category/value，输出为文本摘要；不能解析的数据跳过，不中断整页。
- group shape：递归遍历子 shape，并按 `top/left` 排序保持近似阅读顺序。

## 5. 文件命名与安全

- `safe_pptx_stem(name)` 与 PDF 的安全 stem 规则对齐：保留字母数字、`-_.` 和 CJK，其他字符折叠为 `_`，空值回退 `pptx`。
- 多 PPTX 净化后撞名时追加 `_2`、`_3`。
- 抽取的嵌入图片只写入输出目录的 `images/`，不复用用户输入路径。
- **幻灯片渲染图**写入 `image_dir`（单 PPTX 落根、多 PPTX 落 `{stem}/`），命名 `{stem}_slide_{N:04d}.png`，与 PDF 逐页 PNG 落 `image_dir` 的做法一致；`source-images` 端点复用现有 `image_dir` 扫描即可列出。
- 原始 `.pptx` 不进入逐页预览网格，仅在左侧栏顶部作为「下载原文件」链接暴露（`kind=pptx`）。

## 6. 互斥关系

PPTX 是输入类型，和文档/代码/PPT 三种处理模式正交。但因为 PPTX 直解析不进入 OCR，`ppt.enable=true` 不会触发屏摄 PPT 的矫正/OCR 分支。

输入批次互斥升级为三选一：
- 全图片：走现有图片 OCR 链路，可再选择文档/代码/PPT 模式。
- 全 PDF：先渲染为图片，再走现有 OCR 链路。
- 全 PPTX：直接解析为 Markdown，不走 OCR。

## 7. 测试计划

- `pptx` 解析单元测试：最小 PPTX fixture（标题、正文、表格、图片）→ `document.md` + `images/`。
- pipeline 集成测试：单 PPTX 落根、多 PPTX 分目录、损坏 PPTX 转 `PipelineResult.error`。
- API 测试：上传/服务器 stage 允许 `.pptx`；图片/PDF/PPTX 混选拒绝。
- **幻灯片渲染单元测试**：soffice 可用时 `render_pptx_to_dir` 产出 `{stem}_slide_0001.png`（`shutil.which("soffice") is None` 时 `skip`）；soffice 不可用路径（monkeypatch）→ 抛 `PptxSlideRenderUnavailable`、`_ingest_pptx` 挂 `pptx_slides_unavailable` warning 且不失败整篇。
- **续跑检查**　保留有渲染记录且摘要一致的幻灯片预览，验证缩页后仍可续跑。
  若同名照片没有记录或摘要已变化，在写入前按混合输入拒绝，保留照片字节。
- 前端测试：多文档源图按 `{stem}_slide_NNNN.png` marker 过滤到对应子文档；无图片时降级提示。

## 8. 幻灯片预览渲染（#6 增补）

### 8.1 数据流

```plantuml
@startuml
skinparam monochrome true
start
:_ingest_pptx(image_dir, output_dir);
:python-pptx 抽取 → document.md / .anchored.md
（每页 marker = {stem}_slide_{N:04d}.png）;
if (soffice 可用?) then (是)
  :soffice --headless --convert-to pdf
   （唯一 UserInstallation 临时 profile, 超时+killpg）;
  :render_pdf_to_dir(pdf, slides_out,
   name_prefix={stem}_, page_word="slide");
  :image_dir 得到 {stem}_slide_{N:04d}.png;
else (否/失败)
  :logger.warning + result.warnings
   += pptx_slides_unavailable;
endif
:返回 PipelineResult(markdown=anchored);
stop
@enduml
```

- `slides_out = image_dir`（单 PPTX）或 `image_dir/{stem}`（多 PPTX），与 PDF 的 `out_dir` 规则一致。
- soffice 转换在 `asyncio.to_thread` 内跑；子进程用唯一 `-env:UserInstallation` 临时 profile（避开 LibreOffice 单实例锁），带超时；超时/失败 `killpg` 收尾，`stderr` 捕获进日志。
- pdfium 栅格化复用 `render_pdf_to_dir`（新增 `page_word` 参数，默认 `page` 不改变 PDF 行为）：沿用其 sentinel 幂等、尺寸上限、坏页跳过。

### 8.2 marker 对齐

`pptx_to_markdown` 的每页 marker 改为引用渲染图文件名 `<!-- page: {stem}_slide_{N:04d}.png -->`，与 image/PDF 文档「marker=源图文件名」约定一致，左侧渲染图 `data-page` 与右侧正文按页对齐、支持左右滚动同步。

### 8.3 fail-closed 与降级

- soffice 缺失 / 转换失败 / 页数与幻灯片数不符：**不阻断** Markdown 产出；渲染图缺失时左侧该页不显示。
- 预览转换由 LibreOffice 打开与直解析时 PPTX 摘要一致的本机临时副本。
  发布时再次核对源文件、幻灯片数及固定页名。原件有变、缺页、截断或命名不一致时，
  该册不提供预览，避免错页对照或展示上一次的图片。正文与原件绑定不受预览成败影响。
- 关键降级挂 `PipelineResult.warnings`（新 warning code `pptx_slides_unavailable`，三语 i18n），前端软提示「未生成幻灯片预览（LibreOffice 不可用）」，绝不静默。
- 续跑与重试复用完整的渲染缓存。混合输入检查只豁免与本目录渲染记录逐件核对过的预览图，
  包括缩页后仍在磁盘的旧页。无法核实的同名图片按混合输入处理，避免覆盖原照片。
- 老版本的幻灯片记录只包含中间 PDF 的摘要。用 [LibreOffice 转换](https://help.libreoffice.org/latest/zh-CN/text/shared/guide/start_parameters.html)
  同一份幻灯片两次，中间 PDF 的字节可能变化。仅在清单命名、分册、总页数和页序一致时，
  用当前配置在临时目录重绘并逐页核对 PNG 摘要。预检不写输入目录，隐私任务不启动转换器。
  正式渲染再次核对相同文件，兼容旧页号宽度，已有同版预览不换写。无转换器或页图变化时
  保留照片并拒绝混合输入。此核对只用于区分输入，原件仍以直解析的 PPTX 字节为准。
  在单册和多册布局间切换时，复用 [PDF 预览的历史页规则](pdf-mode.md)，避免把根目录
  和同名子目录的同一张幻灯片同时列为当前页。
