<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# TypeScript / JavaScript 与前端验证

## TypeScript / JavaScript

- `tsconfig.json` 必须启用 strict 系列约束，包括 `strict`、`noUncheckedIndexedAccess`、
  `exactOptionalPropertyTypes`、`noImplicitOverride`、`noFallthroughCasesInSwitch`、
  `forceConsistentCasingInFileNames`、`verbatimModuleSyntax`、`noPropertyAccessFromIndexSignature`。
- 禁止 `any`；使用 `unknown` 后收窄。禁止 `@ts-ignore`；确需例外时使用带说明的 `@ts-expect-error`。
- 函数返回值显式标注；泛型必须有约束。
- 外部输入、环境变量和文件解析结果必须用 zod schema 校验，并从 schema 派生类型。
- 禁止空 `catch {}`；`catch (err: unknown)` 必须收窄后处理或重新抛出。
- 禁止 fire-and-forget async；必须 `await` 或 `.catch()`。
- 事件监听器、定时器、stream 和数据库连接必须在作用域结束时清理。
- 禁止 `eval()`、`new Function()`、`innerHTML`；URL 用 `URLSearchParams`，SQL 用参数化查询。
- 测试优先使用 Vitest，文件名 `*.test.ts`，异步测试必须 await 断言。

## UI 验证

每次修改 UI 后必须完成视觉验证：

1. 确认开发服务器正在运行，例如 `npm run dev`。
2. 运行 `node scripts/screenshot.js http://localhost:3000/你修改的页面`。
3. 查看 `screenshots/current.png`。
4. 发现问题立即修复并再次截图。
5. 没有截图验证的 UI 修改视为未完成。
