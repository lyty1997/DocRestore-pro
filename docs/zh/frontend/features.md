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

# 前端功能设计

## 1. 核心用户路径

1. 通过 `SourcePicker` 选择图片来源（三选一）：
   - **本地上传**：`FileUploader` 拖拽/选择文件 → 分片上传会话 → `UploadPreviewPanel` 预览与删改 → 完成后获取临时 `image_dir`
   - **服务器浏览**：`DirectoryPicker` 浏览服务器目录，直接选中现有 `image_dir`
   - **服务器文件聚合**：多选服务器文件 → `POST /sources/server` → 符号链接临时目录
2. `TaskForm` 填写 `output_dir` + 可选高级配置（LLM 模型 / OCR 引擎 / PII 设置）→ 创建任务；可选点击 **预加载引擎** 提前触发后端 OCR 引擎切换。“输入预处理”按模式展示：文档为“自动正文裁剪 + 手动裁剪”，PPT 为“自动透视矫正 + 手动裁剪”，代码仅显示手动裁剪；手动框三模式共用并保持最高优先级。代码栏裁剪增强后的二次 OCR 独立放在“代码识别高级设置”，不与输入裁剪混称。OCR 选择、状态匹配、预热和提交共用同一有效目标：选项由 `/ocr/status` 的 `default_model + available_providers` 能力事实源驱动，代码明确锁定可用的 Paddle basic，PPT 明确锁定可用的 Paddle VL，不能让界面预热不可用 provider 而正式任务改跑另一模型
3. `TaskProgress` 展示实时进度（WebSocket 优先，轮询降级）；`SourceImagePanel` 同步展示当前处理的源图片
4. `TaskDetail` 汇总：普通文档任务由 `TaskResult` 展示 Markdown（含图）+ 多子文档导航；代码模式任务由 `CodeViewer` 展示源文件、来源图片和诊断标注
5. 下载（`/download` zip）/ 人工精修保存（`PUT /results/{index}` 或 `PUT /files/{path}`）/ 重试 / 删除

PPT 自动透视矫正可独立关闭顶边扩展。表单、任务启动函数和 HTTP 客户端共用 PPT 请求类型，
明确发送 `rectify_top_extend_ratio` 的 0 或 0.2，避免关闭时沿用服务端默认值。

手动裁剪从整图预览进入编辑态时，视口按原图宽高比随可用宽度撑开，整图的基准显示尺寸不得小于进入
编辑态前的预览；裁剪框缩小后的自动落位只会保持或放大图片，不能再由固定视口高度把竖图整体缩小。
用户把已有框切换为“保持整图”时，同一个全幅 sentinel 必须同时写入提交状态并传给
`CropZoomViewport.refit`；`initialRegion` 只负责挂载时落位，不能让裁剪状态已恢复整图而视口仍停在旧局部。

## 2. 状态管理

### 2.1 任务状态
```typescript
type TaskStatus = "idle" | "pending" | "processing" | "completed" | "failed"

interface TaskState {
  taskId: string | null
  status: TaskStatus
  progress?: TaskProgress
  resultMarkdown?: string
  error?: string
}
```

### 2.2 进度状态
```typescript
interface TaskProgress {
  stage: string        // ocr/clean/merge/refine/render
  current: number
  total: number
  percent: number
  message: string
}
```

### 2.3 WebSocket 状态
```typescript
type WSState = "connecting" | "open" | "closed" | "error"

interface ProgressState {
  wsState: WSState
  pollingEnabled: boolean
}
```

## 3. 进度获取策略

### 3.1 WebSocket 优先
- 新建与历史详情共用进度订阅。历史详情先查一次状态，仍在处理才连 WebSocket。
  换任务、停订或首个终态会结束对应的一次订阅，同时作废请求、超时和连接回调，
  即使原页面组件仍挂载也不能恢复旧订阅。断连后由 REST 核实任务终态。
- 新建时清除上次任务 ID 和结果。重置、卸载或发起新一轮任务后，上轮的创建回执、
  WebSocket、终态确认、轮询和结果重试都不能再改变界面或资料库默认选项。
- 创建任务后立即建立 `WS /api/v1/tasks/{task_id}/progress`
- 连接成功：接收实时进度推送
- 连接失败/断开：自动降级到轮询

### 3.2 轮询降级
- 轮询间隔：1 秒
- 调用 `GET /api/v1/tasks/{task_id}` 获取状态
- 到达终态（completed/failed）后停止轮询
- 首个有效终态负责结束订阅和获取结果。即使还有旧的查询在途，也不得重复交付或恢复处理中状态。
- 若相邻轮询的响应次序颠倒，已显示的进度不被旧请求覆盖。终态仍以首个确认的响应为准。

### 3.3 结果获取
- 任务完成后调用 `GET /api/v1/tasks/{task_id}/results`
- 历史详情先确认完成或失败再请求分册。部分成功的任务仍展示可用内容，不让提前返回的
  空结果阻止交付。订阅取得终态响应后直接显示该响应的状态与失败原因。
  部分失败时可以编辑和保存已交付的成功分册。
- 从侧栏或详情删除任务后同步清除同一任务的新建入口结果及资料库默认选择。
  清理回执到达时若已开始其他任务，只移除被删除的任务。
- 获取 markdown 内容和输出路径
- 预览与富文本编辑共用 [micromark](https://github.com/micromark/micromark/tree/main/packages/micromark)
  的原文位置。只改写实际图片、它使用的引用定义以及 HTML 插图的目标，保留标题和替代文字。
  围栏、缩进代码和行内代码中的图片、页标和公式示例不参与替换。块级和行内公式里的图片写法
  保留原文，紧贴公式内容的结束符之后仍正常改写实际插图。独立页标才转为定位节点。
  编辑器重组页界后再处理图片，公式占位内容不生成额外图片请求或链接。
  源图列表使用同一批页标，按处理时的输入叶目录匹配。缺页时不借用相邻分册或下层同名图片。
  有[分册登记](../backend/api.md)时按 `page_names` 区分真实页界与同形注释。
  跨页代码（含行内代码）、表格和[公式](https://github.com/micromark/micromark-extension-math)
  整体属起始页。预览及富文本编辑把内部的真实页界放在完整内容之后，示例仍留在原处。
  HTML 表格以实际标签配对，嵌套时等到外层表格结束，同一行的相邻表格分别定位。
  属性和注释里的同形文字不参与配对。编辑器回写的列定义交给原有 HTML 清理流程，
  不将列宽标签显示为正文。
  [Turndown 的 GFM 表格规则](https://github.com/mixmark-io/turndown-plugin-gfm/blob/master/src/tables.js)
  会保留无表头的 HTML 表格。输出这类表格前也从公式节点取回原始 LaTeX，以文本写入单元格。
  再打开时，仅在表格内已定位的公式中反转一层 [HTML 文本序列化](https://html.spec.whatwg.org/multipage/parsing.html#escapingString)
  对尖括号、与号和不换行空格的转义。先处理页界和真实图片，公式中的示例仍是文字。
  单元格内的示例页标按文字保留，即使紧邻上一行正文也不丢失。
  HTML 预排版段落中有真实图片或链接时保留这些节点及前后空白，保存为 HTML。
  纯代码仍使用[默认代码块](https://github.com/ueberdosis/tiptap/blob/main/packages/extension-code-block/src/code-block.ts)，
  代码里的标签示例保持字面形式。
  对指向 `images/` 的普通链接，只在[编辑器校验](https://tiptap.dev/docs/editor/extensions/marks/link#isalloweduri)
  时用显式相对路径 `./images/`。保存仍采用原来的地址。
  两端先将 OCR 紧贴公式内容的块级定界符移到独占行，避免把余下正文读入公式。
  编辑器按解析器认定的公式范围保存 LaTeX，保留行内公式换行，不把源图名中的美元符号当公式。
  预览和编辑共用单美元符号的行内规则。按 [Pandoc](https://pandoc.org/MANUAL.html#extension-tex_math_dollars)
  约定，定界符内侧不紧邻空白，未转义的结束符后不紧接数字。金额之间的插图仍按图片解析。
  公式占位元素中的换行先用字符引用表示，防止页界留下的空行提前结束
  [HTML 块](https://spec.commonmark.org/0.31.2/#html-blocks)。读取节点时恢复原换行。
  若代码或公式围栏至文末仍未闭合，放置后续节点时用原样围栏结束显示区，
  以免节点变成可见内容。预览不改原稿。源图列表包括跨页的后续页。旧结果缺少登记时沿用顶层注释识别。
  编辑器高亮和重截插图均使用光标页的完整登记名，保留属于文件名的前导空格。
  打开成稿时把[初始光标](https://tiptap.dev/docs/editor/api/commands/selection/set-text-selection)
  放在可输入文字的位置，避免第一次输入或插入截图直接替换首页页标。用户仍可主动选中和删除页标。
  重截插图时仅在当前输入叶自动定位光标页，缺页则优先展示本册首图，
  不提示已匹配。本册登记的页均不可用时不自动加载其他源图，用户可从下拉列表主动选择。
  仅无登记的历史分册沿用按标题尝试父目录的兼容规则。
  切换分册时撤下旧图的高亮和版面，等本册版面就绪才使用处理图。
  编辑回写时只还原当前任务的本地插图。

## 4. 组件结构

```
App
├── Sidebar
│   ├── SidebarTaskList      # 任务历史列表（/tasks 分页）
│   └── TokenSettings        # 认证 token 配置（本地存储）
├── SourcePicker             # 来源选择：上传 / 服务器目录 / 服务器文件
│   ├── FileUploader         # 分片上传会话（/uploads 系列）
│   ├── UploadPreviewPanel   # 上传预览、单文件删除
│   └── DirectoryPicker      # 服务器目录浏览（/filesystem/dirs）
├── TaskForm                 # 表单（output_dir、LLM/OCR/PII 覆盖）
├── TaskDetail               # 已创建任务的详情视图
│   ├── TaskProgress         # 进度展示（WS + 轮询降级）
│   ├── SourceImagePanel     # 源图片查看器（/source-images）
│   ├── TaskResult           # 子文档 tab + Markdown 渲染 + 精修/下载
│   │   └── MarkdownWysiwygEditor  # 文档模式手工精修用 Tiptap WYSIWYG 编辑器
│   └── CodeViewer           # 代码模式源文件列表、编辑器、诊断和来源图片联动
├── BackToTopButton          # 长 Markdown 辅助
└── ConfirmDialog            # 删除/取消确认
```

i18n：`src/i18n/context.tsx` 提供 `useTranslation()` Hook；语言包分 zh-CN / zh-TW / en 三份，切换时写入 `localStorage`。

## 5. 图片引用重写

Markdown 中的图片引用需要重写为 assets API 路径，兼容多文档子目录：

- 单文档：`images/xxx.jpg` → `/api/v1/tasks/{task_id}/assets/images/xxx.jpg`
- 多文档：子文档中的 `images/xxx.jpg` → `/api/v1/tasks/{task_id}/assets/{doc_dir}/images/xxx.jpg`

预览与编辑使用 `mapImageTargets` 按 Markdown 的语法位置改写有效图片地址，
通过当前结果的 `doc_dir` 定位资源，保留代码示例中的原文。
HTML 插图只改写首个 `src` 属性中的有效地址，保留引号内的首尾空白和其他属性，
与[成稿的图片引用](../json-export.md)一致。
跨行引用使用 [micromark 的令牌内容](https://github.com/micromark/micromark/tree/main/packages/micromark-util-types)
比较标签和识别 HTML 属性，原文上的引用块标记及缩进保持原样。图注或链接文字可含行内代码，
图片替代文字中嵌入的示例不单独加载或改写。
编辑器可能把图文共用的引用定义展开成独立的图片和链接。保存时两处指向本任务图片的
临时资源地址都要还原为相对路径，包含富文本表格中的 HTML 链接。普通文字、代码、
其他任务地址和外链保留原文。
[编辑器图片](https://tiptap.dev/docs/editor/extensions/nodes/image)使用行内节点，
保留图片所在段落及其链接。独占段落的图沿用居中显示，重截图可插到光标处。

## 6. OCR 引擎预热

`TaskForm` 顶部的 **预加载引擎** 按钮允许用户在提交任务前先把模型/GPU 切到目标位置，避免第一张图等待引擎冷启动。

| 状态 | 触发条件 | 按钮文案 | 旁注文字 |
|---|---|---|---|
| `idle` | 初始 / 切换下拉框后重置 | "预加载引擎" | — |
| `warming` | POST `/ocr/warmup` 返回 `accepted/switching` | "引擎加载中..." | — |
| `ready` | warmup 返回 `ready` 或轮询 `/ocr/status` 命中 | "预加载引擎"（按钮 disabled） | "已就绪"（绿色） |
| `error` | warmup 调用抛异常 | "预加载引擎" | "加载失败"（红色） |

实现要点（`TaskForm.tsx`）：
- 挂载时查询 `/ocr/status`，先用 `default_model` 解析本部署的 canonical 默认模型，并按 `available_providers` 过滤 OCR 选项，再用同一目标判断当前模型/GPU 与 `is_ready`；production Paddle-only 制品只显示 profile 模型，不显示 DeepSeek 或历史 `ppocr-v4`
- 开发入口返回两个 provider 时保留 PaddleOCR / DeepSeek 双引擎体验；能力字段缺失属于响应 schema 错误，不以硬编码选项伪装服务端能力
- 用户切换 OCR 引擎或 GPU 下拉框 → `engineStatus` 重置回 `idle`
- 进入 `warming` 后启动 3s 轮询 `/ocr/status`，命中目标且 `is_ready` 立即停止；最长 60s 自动放弃以释放定时器
- `useRef<setInterval>` 在卸载时 `clearInterval`

## 7. 代码模式审查

`TaskDetail` 检测到根目录有非空 `files-index.json` 时提供代码模式审查入口。
文档视图展示各分册的兼容成稿，修改它不改动索引中的源码。两种视图的交付状态分开判断。

- `GET /tasks/{task_id}/files-index` 获取文件索引，索引项包含路径、语言、来源页、行号范围、质量 flags 和 `diagnostic`。
- 选中文件后按需 `GET /tasks/{task_id}/files/{path}` 读取源文件正文。
- `CodeViewer` 左侧显示文件列表，中间显示代码正文或编辑 textarea，底部按 `source_pages` 反查 `/source-images` 中的原图。隔离页按 `./完整文件名.colN` 匹配，旧页名有歧义时不展示该页缩略图或放大图。
- 非编辑态使用 `diagnostic.items` 和兼容 `compile_*` 字段渲染行号 gutter 标注与 tooltip。
- 编辑态对草稿内容做 350ms debounce，调用 `POST /tasks/{task_id}/code-diagnostics` 获取实时诊断；保存时调用 `PUT /tasks/{task_id}/files/{path}`。
- 文件完成加载后才能编辑，保存期间本文件只读且不能切换文件。查看器内的未保存草稿
  按任务和路径分别保留，查看同一任务的文档预览不会卸载代码查看器。
  切回文件时重新核对草稿底稿。如果底稿已变化，清除旧诊断和行框，保留草稿供复制，
  提示用户取消编辑以查看新底稿。保存成功后清除旧诊断，归并候选沿用原始行号。
  实时诊断只用于当前草稿。历史诊断明确超出文件行范围且符合显示行范围时才按显示行定位。
- 用户可按条接受可解释诊断（例如缺失 include），接受记录按任务、文件、诊断信息和当前行文本写入 `localStorage`，可一键恢复。

代码模式编辑器基于原生 textarea，诊断标注落在 gutter 和列表中；若需要 IDE 式内联波浪线，应独立评估 CodeMirror/Monaco 替换。文档模式的手工精修走 Tiptap 实现的 `MarkdownWysiwygEditor`（见第 4 节组件结构）。

打开资料库时保留当前任务编辑器及内存草稿，返回同一任务可继续编辑。
同一个任务的完成页和历史详情共用编辑器。首次展示直接接收本次拉取的结果。
查看另一任务后再回来时重新核对分册，避免重新显示保存前或已经失效的成稿。
切换语言只改变文案，部分成功任务的重试、继续、删除等操作失败时保留成功分册和编辑器。
重试或继续成功时刷新任务列表，只有仍在原任务详情时才自动打开后继。
用户若已打开资料库或改选其他任务，迟到的操作回执不改变当前选择。删除只撤下对应的任务。
文档草稿按分册区分。预览显示当前草稿，往返代码模式、切换分册或重复点击编辑不会还原为旧成稿。
保存期间暂时禁用输入和分册切换。收到成功回执后同步成稿并清除对应草稿，失败时保留供重试。
核对回执的任务 ID，采用服务端补回脱敏提示后的预览和本册页名。未返回正文时沿用送出稿。
点击取消只丢弃当前分册的修改。
资料库只读取已保存的成稿。切换到其他任务或刷新浏览器不承诺保留草稿。

## 8. 下载功能

点击"下载结果"按钮：
```typescript
const downloadResult = async (taskId: string) => {
  const response = await fetch(`/api/v1/tasks/${taskId}/download`)
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `docrestore-${taskId}.zip`
  a.click()
  URL.revokeObjectURL(url)
}
```

## 9. 错误处理

### 9.1 网络错误
- API 调用失败：显示错误提示，允许重试
- WebSocket 断开：自动降级轮询

### 9.2 任务失败
- 显示错误摘要
- 可选展开详细 traceback（折叠面板）

## 10. 资源清理

组件卸载时必须清理：
- WebSocket 连接：`ws.close()`
- 轮询定时器：`clearInterval()`
- AbortController：`abort()`

## 11. 相关文档

- [技术栈](tech-stack.md)
- [后端 API](../backend/api.md)
