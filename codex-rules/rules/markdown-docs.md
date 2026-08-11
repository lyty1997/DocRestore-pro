<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# Markdown 文档与 PlantUML

## 文档

- `docs/` 的专项文档是对应模块的真相源；摘要只保留结论与指针。设计变化同步检查
  `docs/README.md` 和对应中文索引。
- 相对链接按源文件目录计算；新增或重命名文档后运行 Markdown 链接门禁。
- 文档、结构图、流程图、时序图和状态图使用可维护的文本源；极简目录树除外，禁止 ASCII art、Mermaid、
  截图或二进制 SVG / PNG 代替图源。

## PlantUML

- 图表统一使用带完整 `@startuml ... @enduml` 的 ```` ```plantuml ```` 围栏。
- 本机默认 jar：`/home/lyty/work/envcfg/plantuml-1.2026.1.jar`。
- 每次新增、修改或调试 PlantUML 图时，必须使用 `.codex/skills/plantuml-in-markdown` 的流程：选图、提取、
  编译、修复、写回并再次验证。
- 结构 / 依赖优先组件图，调用链用时序图，状态机用状态图，流程 / 算法用活动图；图不能替代文字契约。
