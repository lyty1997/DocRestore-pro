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
- 创建任务后立即建立 `WS /api/v1/tasks/{task_id}/progress`
- 连接成功：接收实时进度推送
- 连接失败/断开：自动降级到轮询

### 3.2 轮询降级
- 轮询间隔：1 秒
- 调用 `GET /api/v1/tasks/{task_id}` 获取状态
- 到达终态（completed/failed）后停止轮询

### 3.3 结果获取
- 任务完成后调用 `GET /api/v1/tasks/{task_id}/result`
- 获取 markdown 内容和输出路径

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

实现方式：react-markdown 自定义 `img` 组件，通过当前 result 的 `doc_dir` 拼接 prefix。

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

`TaskDetail` 检测到任务存在 `files-index.json` 时进入代码模式审查视图。核心数据流：

- `GET /tasks/{task_id}/files-index` 获取文件索引，索引项包含路径、语言、来源页、行号范围、质量 flags 和 `diagnostic`。
- 选中文件后按需 `GET /tasks/{task_id}/files/{path}` 读取源文件正文。
- `CodeViewer` 左侧显示文件列表，中间显示代码正文或编辑 textarea，右侧按 `source_pages` 反查 `/source-images` 中的原图并同步滚动。
- 非编辑态使用 `diagnostic.items` 和兼容 `compile_*` 字段渲染行号 gutter 标注与 tooltip。
- 编辑态对草稿内容做 350ms debounce，调用 `POST /tasks/{task_id}/code-diagnostics` 获取实时诊断；保存时调用 `PUT /tasks/{task_id}/files/{path}`。
- 用户可按条接受可解释诊断（例如缺失 include），接受记录按任务、文件、诊断信息和当前行文本写入 `localStorage`，可一键恢复。

代码模式编辑器基于原生 textarea，诊断标注落在 gutter 和列表中；若需要 IDE 式内联波浪线，应独立评估 CodeMirror/Monaco 替换。文档模式的手工精修走 Tiptap 实现的 `MarkdownWysiwygEditor`（见第 4 节组件结构）。

打开资料库时保留当前任务编辑器及内存草稿，返回同一任务可继续编辑。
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
