---
name: plantuml-in-markdown
description: 创建、修改或修复 Markdown 内的 PlantUML 图并实际编译验证；普通文字和链接编辑不触发。
---

<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# Markdown 中的 PlantUML

先读源码并按含义选图：结构用组件图，调用用时序图，步骤 / 分支用活动图，生命周期用状态图。
保留独占一行的 `plantuml` 围栏和完整 `@startuml ... @enduml`。

从仓库根目录提取并逐图编译：

```bash
plantuml_run_dir=$(mktemp -d /tmp/docrestore-puml.XXXXXX)
bash .codex/skills/plantuml-in-markdown/scripts/extract_and_compile.sh path/to/doc.md "$plantuml_run_dir"
```

- 输出目录必须新建：脚本会删除其中 `g*.puml/png/err`；不得在待修复目录重新提取。
  默认 jar 为 `/home/lyty/work/envcfg/plantuml-1.2026.1.jar`，可用 `PUML_JAR` 覆盖。
- 按错误行修复源码；临时 `.puml` 修好后，用 `python3 scripts/write_back.py <文档> <提取目录>` 写回
  （脚本相对本 skill）。仅适用标准围栏且块数 / 顺序匹配的文档；同文重复块用定位补丁。
- 写回后核对 diff，并在新临时目录编译最终 Markdown。预期块数须匹配且非零，所有编译退出码为 0、
  stderr 为空、图片可解码；查看变更图的实际渲染，核对标签与关系。只有图片文件不代表编译成功。
- 缺 Java / jar 则明确编译未完成；私有图源不自动上传公共渲染服务。语法问题按当前编译诊断处理。
