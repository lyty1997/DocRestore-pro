# PPTX 输入支持（#6）

> 真相源：本文件。PPTX 是输入摄取能力，不新增第四种处理模式；输出仍是 Markdown + images/。

## 1. 背景与目标

当前 PPT 模式主要面向屏摄幻灯片图片。#6 要求用户可直接输入 `.pptx`，产出 Markdown，保留页序、文字和可提取图片/图表。

目标：
- 支持本地上传、服务器 source stage 和直传 `image_dir` 中的 `.pptx`。
- 一个 PPTX = 一篇文档；多个 PPTX = 多个 `PipelineResult`。
- 输出 `document.md`，图片落 `images/` 并用相对 Markdown 引用。
- 依赖缺失时 fail-closed，错误信息指向 `python-pptx`。

非目标：
- 不把 PPTX 渲染成幻灯片截图后再 OCR。
- 不引入 LibreOffice / unoconv / Playwright 等系统级依赖。
- 不承诺复杂 SmartArt、动画、嵌入对象或动态图表的像素级还原。

## 2. 方案选择

| 候选 | 取舍 | 结论 |
|---|---|---|
| LibreOffice headless 渲染 | 保真更强，但系统依赖重，部署差异大，失败模式复杂 | 暂不选 |
| unoconv / playwright | 仍依赖外部办公套件或浏览器渲染链路 | 暂不选 |
| python-pptx 直接解析 | 纯 Python，项目已作为运行时依赖用于 PPTX 导出；可稳定抽取文本、表格、图片和 chart 元数据 | 选用 |

工程判断：**刚刚好**。直接解析能离线测试、部署稳定，并避免把可结构化的 PPTX 先栅格化再 OCR；边界也清晰，复杂视觉对象以可读摘要降级，不伪装成高保真截图。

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
- 图片只写入输出目录的 `images/`，不复用用户输入路径。
- 原始 `.pptx` 不作为 source image 暴露，`source-images` 对 PPTX 输入可为空。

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
- 前端测试：文件类型 helper、上传互斥预校验、预览占位卡支持 PPTX。
