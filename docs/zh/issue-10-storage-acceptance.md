<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# issue #10：Storage 生产调用点收口验收报告

日期：2026-08-12

## 1. 验收对象与口径

实现提交为 `0c227add17eeee8ceeb92728d476df5b989146ec`，直接父提交为
`70a03640f85de85768a33ede7c522dba81d9dc04`。历史对照使用同一确定性 OCR fixture、同一输入和配置，
关闭 LLM、PII、debug 与 profiling，分别从两个提交启动真实 Uvicorn API，覆盖 upload、TaskManager、
Pipeline 三模式分支、output 和 Storage 编排。该对照验证存储改造的行为等价性，不替代真实模型质量验证。

真实模型验收在当前整合提交 `e052792812478ac622e774238d2f734adccf7948` 上完成，运行环境为 Linux、
NVIDIA GeForce RTX 4070 SUPER 12 GB；文档与 PPT 使用 PaddleOCR-VL，代码使用 Paddle basic。未配置 LLM，
因此本报告只证明 OCR、预览、下载与 Office 导出链路，不声称验证云端精修质量。

## 2. 历史前后确定性对照

文档、代码、PPT 三模式均完成：创建上传会话 → 上传 → complete → 创建任务 → 等待 `completed` →
读取预览/代码文件 → 下载 ZIP。

- 两边完整输出树均为 24 个文件，未规范化的文件集合、大小和逐文件 SHA-256 完全相同；清单摘要均为
  `dcb88c4d6f0c635fee9363b220fd53aa50588e66c10ce54aebcf4d3e95962c41`。
- 三个下载 ZIP 的容器摘要不同，差异仅为 ZIP entry 的 DOS mtime；解压后的文件集合、大小和逐文件
  SHA-256 完全相同，清单摘要均为
  `db1d6cdf07c6573dcdc859e943169c295d6e7bfc07ce921a4d96a45a4ad6f527`。因此验收结论是稳定交付内容
  逐字节等价，不能把容器元数据差异表述成 ZIP 文件本身逐字节相同。

## 3. `FileResponse` 验收口径修正

固定三个目标文件的 mtime 后，用真实 Uvicorn 与 curl 对直接父提交和实现提交采集：

| 端点 | 改造前 GET | 改造后 GET | 改造前 HEAD | 改造后 HEAD | 改造前 Range | 改造后 Range |
|---|---:|---:|---:|---:|---:|---:|
| task asset | 200 | 200 | 405 | 200 | 206 | 206 |
| processed image | 200 | 200 | 405 | 200 | 206 | 206 |
| upload session file | 200 | 200 | 405 | 200 | 206 | 206 |

三个端点的 GET 与 `Range: bytes=0-0` 在前后提交中的状态、目标响应头和 body SHA-256 完全相同。直接父
提交没有显式 HEAD route，所以 `curl -I` 为 `405 Allow: GET`；实现提交新增 HEAD 后为 200，并返回
`ETag`、`Last-Modified`、`Accept-Ranges`。issue 原先要求“`curl -I` 改造前后一致”在事实层不可能成立，
验收口径据此修正为：GET/Range 保持等价，HEAD 405→200 是显式兼容增强。

## 4. 真实 Linux 三模式 E2E

| 模式 | 真实输入/引擎 | 任务 | 预览 | 下载/导出 |
|---|---|---|---|---|
| 文档 | 仓库书页照片 / PaddleOCR-VL | `1c53ce8b` completed | `results` 200 | ZIP 完整性通过，SHA-256 `578a0473…96e9` |
| 代码 | 临时浏览器渲染的连续行号 IDE 页 / Paddle basic | `b252c65e` completed | `files-index` 与 `files/app.py` 200 | ZIP 含 Markdown、源文件和索引，SHA-256 `dcb48e8e…00cb` |
| PPT | 仓库屏摄照片 / PaddleOCR-VL | `d06dff3f` completed | `results` 200 | `formats=pptx` 成功，ZIP 与内含 PPTX 完整性通过，SHA-256 `81c5b0cb…137` |

代码验收图只存在临时目录，用真实 Paddle basic 识别，不进入仓库、生产输入或 fallback。仓库现有
`screen_photos` 是 README 页面，没有代码模式要求的连续行号锚点；对它们的两次真实运行按设计明确失败，
未伪装成成功。

另以带显式裁剪的真实文档任务 `1b1cc24a` 验证 processed image。当前实现的三个端点均取得：

- HEAD 200，含 `ETag`、`Last-Modified`、`Accept-Ranges`；
- `Range: bytes=0-0` 为 206，含 `Content-Range`，响应体长度 1；
- task asset、processed image、upload session file 的完整 GET 均可读。

验收结束后后端、Paddle worker、ppocr-server 与 EngineCore 均退出，端口 18010/18119 无监听，
`nvidia-smi --query-compute-apps` 无遗留计算进程。

## 5. 自动化与结论

- PR #51 的 Quality 与 Diagram CI 均为 success；完整质量门禁记录为后端 2168 tests 及前端门禁全绿。
- 当前提交聚焦复跑 Storage/API/TaskManager 为 `134 passed`。
- `image_dir` 四处外部输入直读未迁入 Storage；实现签名与 #9 冻结契约一致。

据以上证据，#10 按修正后的可实现口径完成。对象存储、DB key schema、多租户 prefix 仍分别属于
#16/#17，不由本验收扩张。
