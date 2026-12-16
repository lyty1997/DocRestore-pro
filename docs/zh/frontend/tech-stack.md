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

# 前端技术栈

## 1. 核心技术

- **构建工具**：Vite 8
- **框架**：React 19
- **语言**：TypeScript 5.9（strict mode）
- **样式**：CSS Modules
- **Markdown 渲染**：react-markdown 10 + remark-gfm + rehype-raw + rehype-sanitize；数学公式 remark-math + rehype-katex（KaTeX）。插件链与 sanitize 白名单集中在 `src/features/task/markdownSanitize.ts`，文档/PPT 模式预览（`DocCodePreview`）共用。顺序关键：`rehypeRaw → rehypeSanitize → rehypeKatex`（KaTeX 放最后，使其输出不被 sanitize 剥掉；不可信 HTML 已先过 sanitize，KaTeX `trust:false` 输出无 XSS）。块级公式 `$$...$$` 经 `preprocessMarkdown` 的 `normalizeDisplayMath` 规范成独占行后才居中渲染（OCR 常压成一行）
- **Markdown WYSIWYG 编辑**：@tiptap/react 3.22 + StarterKit + extension-image/link/placeholder/table（文档模式手工精修使用，源码位于 `frontend/src/components/MarkdownWysiwygEditor.tsx`）
- **数据校验**：zod v4
- **i18n**：自建 Context（`src/i18n/`），支持 zh-CN / zh-TW / en 三语

源图列表、预览和富文本编辑共用[表格闭合规则](../wiki-rag-admission.md)。独立 HTML 表格与下一行
的页标、图注、公式或代码间缺少空行时，在渲染副本分段，再解析行内标记及图片。原稿坐标不变。
历史任务只把表格、代码和公式之外的顶层页标注释用于定位。已登记的独立页标可以跨越这些块，
行边界与 Markdown 一致，按 LF、CRLF 或 CR 判断。正文内的 Unicode 分隔符不另起一页。
[解析事件](https://github.com/micromark/micromark)可将跨空行的 HTML 分成多段。预览和编辑
从 HTML 事件核对成对的 `pre`、`code` 和 `table`，将登记的定位节点放在最外层闭合后。
避免把页名写入[编辑器代码块](https://tiptap.dev/docs/editor/extensions/nodes/code-block)。
HTML 代码内的美元符号在渲染副本按字面量显示，独占一行的公式示例也保留原来的换行。
登记以外的示例页标作为文字保留，不能进入源图列表或在编辑其他段落时丢掉。
行内公式逐行产生换行事件，与 [micromark 公式扩展](https://github.com/micromark/micromark-extension-math)
保持一致。HTML 表格内公式只在解析成节点后还原一层文本转义，再交给
[KaTeX](https://github.com/remarkjs/remark-math/tree/main/packages/rehype-katex)。
还原出的标签不能重新作为 Markdown 或图片解析。
列表项以表格或代码块起始时，为 Tiptap 补足首段，防止编辑其他位置后丢掉层级和编号。

## 2. TypeScript 配置

必须启用的编译选项：
- `strict: true`
- `noUncheckedIndexedAccess: true`
- `exactOptionalPropertyTypes: true`
- `noImplicitOverride: true`
- `noFallthroughCasesInSwitch: true`
- `forceConsistentCasingInFileNames: true`
- `verbatimModuleSyntax: true`
- `noPropertyAccessFromIndexSignature: true`

## 3. 代码质量规范

### 3.1 类型安全
- 禁止 `any`（用 `unknown` + 收窄）
- 禁止 `@ts-ignore`（用 `@ts-expect-error` + 注释）
- 禁止 `as` 断言（用 type guard / zod；`as const` 和测试 mock 除外）
- 函数返回值必须显式标注

### 3.2 运行时校验
- 外部输入（API 响应）必须 zod schema 校验
- 类型单源派生：`type Foo = z.infer<typeof FooSchema>`
- 环境变量必须走统一校验层

### 3.3 错误处理
- 禁止空 `catch {}`
- `catch(err: unknown)` 必须收窄后处理
- 业务错误继承 `AppError` 基类

### 3.4 资源清理
- 事件监听器 / `setInterval` / `setTimeout` 必须在组件卸载时清理
- WebSocket 连接必须在组件卸载时关闭
- 可取消异步操作用 `AbortController`

## 4. ESLint 规则

启用规则集：
- `@typescript-eslint/strict-type-checked`
- `@typescript-eslint/stylistic-type-checked`
- `eslint-plugin-unicorn`（推荐规则）

关键规则：
- `no-floating-promises`
- `no-misused-promises`
- `restrict-template-expressions`
- `no-unnecessary-condition`
- `prefer-nullish-coalescing`
- `switch-exhaustiveness-check`

## 5. 项目结构

```
frontend/
├── src/
│   ├── api/              # API 客户端与 zod schema
│   ├── components/       # UI 组件（SourcePicker / TaskForm / TaskDetail / TaskResult ...）
│   ├── features/task/    # 任务领域模块（状态管理、数据流）
│   ├── hooks/            # 自定义 Hook（useTheme 等）
│   ├── i18n/             # i18n Context + 语言包（zh-CN / zh-TW / en）
│   ├── App.tsx           # 根组件
│   └── main.tsx          # 入口
├── tests/                # vitest 单元测试（jsdom 环境）
├── public/               # 静态资源
└── vite.config.ts        # Vite 配置（dev proxy：/api → 127.0.0.1:8000）
```

## 6. 开发工具

### 6.1 启动命令
```bash
npm run dev      # 开发服务器
npm run build    # 生产构建
npm run preview  # 预览构建结果
npm run lint     # ESLint 检查
npm run test     # 运行测试
```

### 6.2 Vite Proxy
开发模式下，`/api` 请求代理到 `127.0.0.1:8000`（含 WebSocket）。

## 7. React 19 注意事项

- `FormEvent` 已废弃，使用 `action` 属性或原生事件类型
- `useTransition` / `useOptimistic` 等新 Hook 可选使用
- Server Components 暂不使用（纯 SPA）

## 8. 测试

- 框架：vitest 4（jsdom 环境）
- 配套：`@testing-library/react` + `@testing-library/user-event` + `@testing-library/jest-dom`
- 测试目录：`frontend/tests/`，镜像 `src/` 结构
- 覆盖率：核心功能 ≥ 80%

## 9. 相关文档

- [功能设计](features.md)
- [后端 API](../backend/api.md)
