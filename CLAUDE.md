<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# DocRestore Claude Code 兼容指南

本文件为 Claude Code 提供导航，不维护独立的项目规范副本。规则冲突时始终以根目录
[`AGENTS.md`](AGENTS.md)、已确认设计文档和 `codex-rules/` 为准。

## 首次加载顺序

1. 阅读 [`AGENTS.md`](AGENTS.md)。
2. 阅读 [`codex-rules/global-AGENTS.md`](codex-rules/global-AGENTS.md) 与
   [`codex-rules/topics.md`](codex-rules/topics.md)，按当前任务加载专项规则。
3. 阅读 [`docs/README.md`](docs/README.md) 和相关中文设计文档；仅在相关时读取
   [`docs/zh/known-issues.md`](docs/zh/known-issues.md)。

## 项目速览

- DocRestore 将连续拍摄的文档图片还原为 Markdown；PaddleOCR 是主 OCR，DeepSeek-OCR-2 是备用。
- GPU 优先留给 OCR，LLM 默认经可配置云端接口运行。
- 当前优先交付“文档照片 -> Markdown”，IDE 代码照片到源文件属于后续迭代。
- `docs/zh/` 是当前实现设计的主要事实源，`docs/zh/progress.md` 是迭代记录而非接口契约。

## 常用质量命令

```bash
# 与 CI 对齐的完整质量门禁
bash scripts/check_quality.sh

# 全量提交前检查；提交信息 hook 需额外安装
pre-commit run --all-files
pre-commit install
pre-commit install --hook-type commit-msg
```

Python、前端、Markdown、测试数据和 Git 的具体要求分别以
[`codex-rules/rules/`](codex-rules/rules/) 下的对应规则为准。历史文档中提到“CLAUDE.md 测试规则”时，
应按 [`test-data-rules.md`](codex-rules/rules/test-data-rules.md) 解释。
