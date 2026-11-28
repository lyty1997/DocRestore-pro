<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# TypeScript / JavaScript 与前端验证

## 编码

- 保持 `frontend/tsconfig*.json` 的 strict 系列约束，不降低现有检查。禁用 `any` / `@ts-ignore`，用
  `unknown` 收窄；确需类型例外用带说明的 `@ts-expect-error`。返回值显式标注，泛型有约束。
- 外部输入、环境变量与文件解析结果用 zod 校验并派生类型；catch 收窄后处理或重抛，不吞错。
- async 必须 await 或 catch；监听器、定时器、stream 和连接在作用域结束时回收。
- 禁止 `eval`、`new Function`、`innerHTML`；URL 参数用 `URLSearchParams`，SQL 参数化。
- 测试用 Vitest、`*.test.ts`，异步断言须 await。

## UI

UI 修改后，确认开发服务可达，执行 `node scripts/screenshot.js <修改页面的URL>` 并查看
`screenshots/current.png`；发现问题修复后重新截图。未查看实际截图不算完成。
