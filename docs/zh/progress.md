<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# 开发进度

## 2026-12-01 · #144 真实笔记的实体脱敏对照

固定原有 OCR，在 16 份、495 页笔记上比较保守遮盖、模型一致才遮盖和只采纳逐处复核决定的本机成稿。
两套模型取交集保住了 39 处已核实术语，同时放过了基线能保护的署名和版权持有人。保留保守默认值，
本机正式稿以完整输入指纹、位置和类型采纳具体纠错。角色署名、具名邮箱和版权记录从原始字段确认，
PPT 成稿、定位与精修缓存复用字段保护。

定版后取另外 6 份、138 页笔记，不提供复核决定。盲测修复了一处版权持有人残留，仍有一处已核实
技术词误删。22 份成稿共 392 个插图引用，版本间行号、路径和文件内容一致，3 个原有失效引用仍在。
20 份另走本机精修回显共 57 次，每次核对用户消息和预测文本。上述结论限于核对过的文本与产物。
盲测封存后，交付稿另校正该处术语和 4 段经本机核实的技术说明。后端全量 2,974 项通过，27 项跳过。
[本机复核与出件契约](backend/privacy.md#81-结构化脱敏与-markdown-保真144-第一步)

## 2026-11-30 · #144 用同一份转录核对请求、成稿和下载

在普通文档任务启动时确定实际使用的精修器。关闭精修与模型留空都走本地成稿检查。
跨页标签和值在连续正文上识别，再把编辑投影回带锚点的预览和定位。表格退出条件与前端
GFM 核对，另覆盖代理域名后缀、IPv6 范围和带重音的西文署名。

裁图在本地按来源登记，文档和 PPT 共用请求编号、复制结果与版面引用。HTML 图片属性止于自身
闭引号。JSON、ZIP 和单图下载只从任务结果的文档目录读取发布资源，JSON 的几何与版面使用发布
页号。分段补回缺少的段落或词间空白并保留模型修正的缩进。代码诊断按请求源码映射列号。

用本机 PP-OCRv6 在 CPU 上识别两张按已知转录生成的图片，六行与转录逐行相同。
把两份输入各自经 `process_many` 成稿，输出逐字一致，三处敏感值全部遮盖，`12 mm` 保留，
两次任务都没有模型调用。该实验只衡量这两张合成页。[脱敏约定](backend/privacy.md#81-结构化脱敏与-markdown-保真144-第一步)

同一组 40 项对照在本轮修改前的工作区快照有 29 项失败，修复后全部通过。将补丁独立应用到
本地 `main`（`049f535`）后，同组 40 项也全部通过。转录损坏的反向对照中，显式关闭 NER
且将 `Author` 误写成 `Auth0r` 时，可靠字段规则仍识别不到该署名。
本地后端全量 2,970 项通过、27 项跳过，其中 19 项缺少 OCR 测试样本。前端 347 项和移动端
19 项测试通过，前端 lint 有两条已有的 Fast Refresh 提示。用户笔记批次保留原有产物。

## 2026-11-30 · #144 脱敏结果在精修、归并和发布之间的传递

上一轮验证了完整图片引用可还原，却遗漏目录名在脱敏后插入、再被硬切的顺序。一个旧测试还要求在
下载图片名中保留原图名。现在页名与裁图在生成引用时登记，请求只用编号。两类版面索引读取实际
发布路径，缺口从登记的本地页重新 OCR，结果标题取自交付正文。ZIP 和单图下载都使用本次发布清单。
同一测试核对原图与下载字节、版面索引、改过代号的标题、旧文件拒绝下载，以及用户新截的图可以下载。

另一组反例来自重复判断。空的处理结果曾恢复成原文；已在原文确认的重拍范围会被脱敏稿重新判定；
表格解析把普通段落的中断规则用于表体。现在保留空页状态，以相邻原页的上下文确认敏感值并归并，
表体通过正常流块解析续行。测试覆盖跨页标签和凭据值、真正的下一列、模型修正的缩进和回显。
60 页列表的最后一页历史前缀由 63,341 字符降至 1,079 字符。44 项同输入对照在修改前的工作区快照
有 22 项失败，修改后全部通过。在干净的本地 `main`（`049f535`）上应用补丁后，同一组 44 项也全部通过。
本地后端全量 2,943 项通过、27 项跳过，其中 19 项缺少 OCR fixture。前端 347 项通过，类型检查通过，
lint 有两条既有 Fast Refresh 告警。隐私对照使用合成 OCR 和模拟传输，真实文档批次本轮未重跑。

## 2026-11-30 · #144 数学块、跨页表格与精修代号

预览插件、OCR 分页和精修分段曾对相同的竖线得出不同的单元格边界。现在逐页扫描复用相邻原文的
Markdown 块上下文，去重时识别的重叠决定本页起点。页锚点和插图目录单独检查，重组时沿用原切点的
空白。16 项四页对照在本轮修改前的工作区快照全部失败，修复后全部通过。对照同时检查模拟请求、
`prediction` 和下载正文，覆盖数学和代码围栏、普通表格，以及跨多个请求后仍应保留的备注。

文档精修把每个原词的任务引用作为不可切分的单元，本地实体检测恢复原拼写后再判断整名。
相同展示代号可以对应不同源图及源码标识符。代码修复和审计按本地源码与同组头文件诊断，模型请求只携带
已检查的源码窗口和诊断字段。真实 `g++` 接受正确补丁并拒绝引入更多语法错误的补丁。
用本机实体模型和模拟传输更换八个任务编号后，八次请求均遮盖完整姓名。另复核带称谓、加粗和列表的
署名、已完全遮盖的候选状态、图片字节、质量报告与缺口警告。详见[设计与验收依据](backend/pii-entity-overredaction-fix.md#本地成稿的输入与交付)。

将同一组 37 项入口对照运行在修改前后的代码上，旧快照失败 27 项，当前全部通过。717 份合成
Markdown 与前端安装的 `remark-gfm` 和 `remark-math` 逐份比对了表格行位置。将补丁独立应用到
本地 `main` 快照后，145 项脱敏、分段、渲染、真实编译及流程兼容性用例通过。真实文档批次本轮未重跑。
后端全量 2,917 项通过、27 项跳过，其中 19 项缺少本机 OCR 测试数据。前端 347 项通过，类型检查通过，
lint 报两条已有的 Fast Refresh 告警。改动涉及的 25 个 Python 文件通过 Ruff 和严格类型检查。

## 2026-11-30 · #144 关闭精修时按原文归并、绑定插图和脱敏

关闭精修的普通文档曾在本地归并前把自定义词换成任务引用，再按精修长度切段。现在直接使用
清洗后的页原文判断跨页重叠、绑定插图文件，并在成稿上一次确定要替换的位置。定位块复用
同一批编辑。续跑时清理该模式的旧调试正文。启用隐私保护时，重复标题和表格的质量信号
只记录计数及可用的记录位置；缺口列表与缺页警告使用同一份展示文件名。

同一组 10 项合成端到端检查在改动前 9 项失败，改动后全部通过。真正重复的照片归并一次，
只在手机号和项目字段上不同的两条记录都保留。另核对了正文与版面中的署名、长行和插图位置、
输出图片与源图的字节、磁盘质量报告与任务质量接口的响应，以及缺口和落盘警告的一致性。
用前端预览实际启用的 Markdown 插件解析两份测试成稿，展示代号为普通文字或含方括号时，
图片都在署名后的同一行号，且指向已复制的文件。全量后端测试 2,873 项通过、27 项跳过；
补上未开启脱敏时重复标题报告原有字段的精确断言后，复跑流水线、渲染、质量报告及选择性续跑
相关测试，89 项通过。

脚注与数学块中的凭据、带称谓或 Markdown 格式的署名、候选复核状态仍有可复现反例。
开启精修时，部分姓名与自定义词相交仍可能漏遮盖，任务引用也仍会影响切段及代码诊断。
下一项验收是把预览语法、可见文字与原文位置对齐。真实文档批次此次未重新处理。
见[分步修复与验收条件](backend/pii-entity-overredaction-fix.md#本地成稿的输入与交付)。

## 2026-11-30 · #144 表格、凭据和代号来源复核

复现评审的五个反例。表格分隔行现在只能把同一容器中上一段的末行转为表头，所有结构化检测共用
单元格边界。公网跳转地址内的目标按主机与查询参数独立识别。单引号凭据区分完整 shell 词与转义字符串，
保留后续命令。原文、实际生成的代号和缓存中的代号引用分别保留来源，成稿和定位导出才展开任务引用。

55 项合成对照在上轮快照失败 26 项，本轮全部通过。另将 3,240 组表格输入与前端
`remark-gfm` 对照，表头及数据行位置全部一致。通过模拟传输核对了文档、PPT 的用户消息、
`prediction`、成稿、定位及缓存续跑，代码审计另核对了序列化后的相关片段。

用本地中英文 spaCy 模型复核此前的三份真实对照稿。FFmpeg 和 Chromium 旧实现分别因跨行 NER
命中丢失 11 和 7 次换行。修正后，USB、FFmpeg、Chromium 的原文和成稿分别同为 620、2,888、
4,204 行，14、12、147 个插图引用的目标、顺序和所在块起始行一致。USB 原文第 5 行有一个
本地引用在原始输出目录中也无法解析。此次真实样本在内存中检查，覆盖插图与行结构，实体的语义准确性仍需复核。

本地全量后端测试 2,867 项通过、27 项跳过，其中 19 项缺少 OCR 测试数据。隐私测试 189 项全部通过。
前端测试 347 项通过，类型检查通过，lint 有两条既有 Fast Refresh 告警。涉及本轮改动的 16 个
Python 文件通过 Ruff 和严格类型检查。将补丁独立应用到干净的 `main` 快照后，另跑了凭据、
链接、代号来源及跨行实体的 48 项验证，全部通过。

## 2026-11-30 · #144 统一脱敏的原文边界

凭据和实体字段共用基于 `markdown-it-py` 块解析的原文坐标。表头、无竖线数据行和代码块
按块类型处理。凭据在真正的单元格末尾停止，恢复 Unicode 空白和跨行值的兼容性。
代号和可靠字段在取得完整命中后按范围包含去重，保留有效的实体范围扩展及名称后的说明。
关闭精修时按实际原图和 OCR 目录保护页锚点和插图引用，继续按原文区间为定位块应用正文编辑。

相关后端回归 320 项通过、8 项跳过。24 组表头和数据行与前端 `remark-gfm` 解析结果一致。
用上一轮快照执行同一组正反例，21 项重新暴露缺陷。模拟精修核对了用户消息、
`prediction` 和成稿；本地生成的 Markdown 与 HTML 插图引用均通过文件复制和位置检查。
在干净 `main` 快照上验证补丁可独立应用。全量后端测试在沙箱中超时，期间看到的 10 个测试失败
均在干净基线复现，涉及 OCR 环回监听和 LibreOffice 幻灯片转换。真实文档批次的保真验收仍待完成。

## 2026-11-29 · #144 第一步评审修复

凭据规则按表格边界确定单元格，保留闭合引号、反引号和相邻单元格。实体词表保留配置的代号，
同时遮盖包含同形词的更长实体。组织说明与有名称证据的机构字段分别处理。

关闭精修的正文分段与精修词表、段缓存解耦。版面文字复用成稿已执行的脱敏范围，无法对齐或
检查失败时省略该块。关闭精修的脱敏任务跳过预脱敏重组稿，续跑清除该文件的旧副本。
本地用干净 `main` 验证补丁可独立应用，并导入 `PIIGuard` 执行关闭脱敏路径。
后端相关回归 284 项通过、8 项跳过，前端 347 项通过。五组模拟精修逐一核对用户消息、
`prediction` 和成稿。全量后端测试超时，干净基线的 OCR 服务测试也无法在沙箱绑定环回端口。

## 2026-11-29 · #144 关闭精修的文档实体脱敏

文档保留本地 NER 的原文位置。检测按重叠窗口执行，明确区分检查成功、待复核、未完成及关闭实体
检测。关闭精修的文档成稿按位置遮盖，保留同形术语、署名后的构建说明和计量单位。模型不可用时，
任务结果和文档元数据标记脱敏未完成，已确认的字段及结构化敏感值仍遮盖。流式精修、PPT 定位和
离线插图包仍待分项接入。详见 [文档实体按位置脱敏](backend/pii-entity-overredaction-fix.md#144-文档实体按位置脱敏)。

使用本机中英文 spaCy 模型核对三份技术样本。USB、Linux 和 Chromium 在复核稿中分别保留
1119/1119、455/455、8/8 次。在正式稿中分别保留 1112/1119、264/455、6/8 次，说明仍有模型直接
误检。现有成稿未覆盖，本轮未验证插图打包。

## 2026-11-29 · #144 结构化脱敏保真

第一步的结构化脱敏项已在本地实现。凭据仅替换值，表格分隔符、引号和尾注释保留。邮箱、内部链接
和自定义词基于同一份原文识别，合并相交命中。其余验收项见 [Issue #144](https://github.com/lyty1997/DocRestore-pro/issues/144)。

本地相关回归 201 项通过。沿正常文档处理入口另测 8 个合成用例，覆盖精修关闭与模拟云端回显。
核对了最终 Markdown、模拟请求正文和 `prediction`。未使用真实云端传输或重跑已有文档。

## 2026-11-28 · 修复 CI 系统 Python 基线漂移

PR #142 首次运行中，GitHub `ubuntu-latest` 已变为 Ubuntu 26.04，Quality 与 Python 3.11 lane 在
固定 rootfs Python 3.12 的前置断言处退出，未执行测试。将这两个 lane 固定为 `ubuntu-24.04`，保留
原有 alias、符号链接及可执行文件校验；Android 与图表 lane 继续使用原配置。远端复验结果以对应
提交的 CI 终态为准。

## 2026-11-28 · Paddle basic 旧运行时兼容检查

**结果**：basic 显式选用 PP-OCRv6 时，worker 在模型构造前检查实际加载的 PaddleOCR 和 PaddleX
版本；低于 3.7 或版本不可识别时返回升级指引，既不自动修改环境，也不静默切换模型。开发调用方仍可
显式选择 v5 检测与识别模型；缓存配置区分模型名，握手继续绑定实际运行时版本。生产 profile 的固定
模型与运行时校验不变。设计见 [OCR 层](backend/ocr.md)。

**验证**：相关 worker 和 OCR 测试 146 项通过，覆盖模拟的旧版、混装、预发布、未知版本与显式 v5
配置；受影响 Python 文件的 mypy strict 和 Ruff 通过。当前机器为 PaddleOCR 3.7，未在真实 3.6
环境进行推理或端到端复现；升级指引须由使用者在开发环境自行执行。

## 2026-11-28 00:02 +08:00 · 核查与对齐 PaddleOCR v6 / VL-1.6 模型链路

**核查结果**：确认 PyPI/GitHub 当前最新稳定版为 `paddleocr==3.7.0` / `paddlex==3.7.2`（PP-OCRv6
与 PaddleOCR-VL-1.6，尚无 PP-OCRv7 / VL-1.7+）；本机 `ppocr_client` 与 `ppocr_vlm` Conda 环境及
`~/.paddlex/official_models/` 缓存均已具备 `PP-OCRv6_medium_det`、`PP-OCRv6_medium_rec`、
`PaddleOCR-VL-1.6`、`PP-DocLayoutV3`、`PP-DocLayout_plus-L` 与 `UVDoc`。

**改动**：
- [paddle_ocr.py](../../backend/docrestore/ocr/paddle_ocr.py)：开发模式下 `basic` pipeline 也显式向
  worker 透传 `basic_text_det_model` / `basic_text_rec_model`；`_geometry_config_fingerprint()` 中
  `basic_profile` 由 `"PP-OCRv5-default"` 改为 `"explicit-models"` 并绑定检测/识别模型名。
- [paddle_ocr_worker.py](../../scripts/paddle_ocr_worker.py)：`handle_initialize()` 的 `basic` 分支
  在未提供 `*_model_dir` 时也向 `PaddleOCR()` 显式传 `text_detection_model_name` /
  `text_recognition_model_name`，消除对隐式默认映射的依赖；同步 `config.py`、`pipeline.py` 与
  前后端文档中残留的 `PP-OCRv5` 描述。
- 补充 `test_paddle_ocr.py` 与 `test_paddle_ocr_worker_profile.py` 单元测试，并将本机 `docrestore`
  Conda 环境 editable origin 重新对齐至当前 checkout。

**验证**：`mypy --strict backend tests scripts`、`ruff check backend tests scripts`、`check_secrets.py`、
`check_docs_links.py`、`check_license_boundary.py`、`check_python_checkout.py`、`git diff --check`、
338 项 OCR/配置/worker 单元测试，以及 RTX 4070 SUPER（`gpu_balanced`）上 `PP-OCRv6_medium`（`basic`）
与 `PaddleOCR-VL-1.6-0.9B`（`vl`）实图冒烟全部通过（未处理 `/mnt/TrueNAS_Share` 业务数据）。

## 2026-11-02 21:00 +08:00 · 历史公开快照分享素材

**结果**：按用户指定使用 `test_images/screen_photos/`，选取项目 README 首页实拍；Git blob 比对确认
与公开基线 `19ca6b1:test_images/1.jpg` 字节一致。使用该快照未经修改的 OCR worker、本地 PP-OCRv5
basic / CPU 复跑成功；显式关闭 oneDNN 以避开当前依赖的 PIR 兼容问题，未调用 LLM，保留真实识别误差。
展示页并列输入与原始输出第 4–14 行，明确标为处理结果展示排版；未将其冒充历史应用截图或完整链路验收。

**交付**：本地生成目录 `output/public-share/docrestore-20260703/` 包含主图、替代分享稿、来源说明、公开
核对记录、元数据和验证回执；分享稿已登记 `previewImage` / `previewImageAlt` / `previewImageSource`。
主图为 `1600×1000`、单帧静态 WebP、`106,056` 字节，无 EXIF/XMP/ICC；已查看最终画面，未见隐私或
真实凭证。目录按现有规则作为本地产物忽略，不纳入源码或安装包分发；可复用来源说明和精确哈希留在
交付目录。没有修改业务代码、历史公开仓或外部文章。

**公开边界**：替代稿能力按 `2026-07-03 / 19ca6b1` 的本地 Git 源码核对，明确其余模式/导出未在本轮
实测。未取得既有正文，不能声称其逐句审阅通过；素材实际权属及公开用途仍待提供者确认，元数据保持
`approved: false`。本轮未发布、提交或推送，也未改变商业安装包 `C0` 状态。

**验证**：主图尺寸、字节上限、单帧/元数据、源图未变及公开 blob 一致、节选逐字一致检查通过；改动
文档 typos、文档链接、密钥扫描、许可边界和 diff 检查通过。分享输出目录另做补充密钥扫描，通过。
运行兼容经验已写入 [已知问题](known-issues.md)。没有运行前后端全量测试。

## 2026-09-07 10:07 +08:00 · 提交 GPT-6 Astra 提示词精简

按用户“提交并推送”授权，将本轮 19 个文件的提示词精简、评估和记录组成一批提交，目标为私有仓库
`origin/dev`。`pre-commit run --all-files` 全部通过，覆盖 mypy、Ruff、typos、前端 typecheck / lint /
Vitest、密钥、文档链接和许可边界；技能专项验证见下条记录。本条仅记录提交前证据，推送结果和对应
commit 的 CI 终态随本轮交付报告给出，不预写成功。

## 2026-09-07 10:00 +08:00 · GPT-6 Astra 提示词链路精简

**结果**：完成仓库 workflow、rules、skills 评估与精简，依据及静态对照见
[提示词链路设计](codex-prompt-design.md)。15 份固定提示词源文本从 `32,791` 降至 `20,378` bytes
（减少 `37.9%`）；启动读取从 4 份 / `16,582` B 降至 2 份 / `6,429` B（减少 `61.2%`）。这些是含许可头
的 UTF-8 体积，不代表 API token 或实际时延。评估、索引与本记录不计入该固定集合。

**改动**：AGENTS 持有项目边界与通用工作流，旧 global / workflow / Claude / hook 入口仅保留导航；
topics 按实际操作加载专项，修正条件确认漂移与旧产品事实。语言、Git / Issue、Markdown 和技能移除
重复说明，保留用户六项工作原则、隐私 / 许可 / Q6、资源回收、原生 gate 和实际验证要求；两个公开基线
skill 补充 Apache 来源与商业修改声明。全局同名技能只评估，仓库通过路径明确选择本地实现。

**验证**：typos、文档链接、密钥扫描、许可边界与 diff 检查通过；两个 skill 元数据和隐藏文件的补充
密钥检查通过。合成 PlantUML 经失败见证、修复写回、最终两图编译与查看；合成 16-bit TIFF 预览为
`1280×256` uint8，已查看且原图哈希不变。六种执行 / 授权情境完成静态复核，未执行模型 A/B。
未改变辅助脚本、业务 OCR/LLM prompt、模型配置或 CI；本轮无 commit、push 或外部状态写入。

## 2026-09-07 08:26 +08:00 · 提交用户工作原则并交付 #115 修复

**改动**：按用户“提交并推送”要求，将工作区已有的 `AGENTS.md` 六条工作原则原样纳入独立提交，包含
第一性原理、对抗审查、自主消融、列明不确定性、独立思考与高内聚低耦合。本次交付同时包含此前已分批
提交的消融记录 `e2cf5bb`、F1 修复 `8afe3f593ab501dcf4842bc04308c2392e29d0c0` 与 F2 修复 `2373ad4`，
目标为私有仓库的 `origin/dev`。

**提交前验证**：规则与进度的 typos、文档链接、secret scan、license boundary 和 `git diff --check` 通过。
本条记录提交前已取得的证据；推送结果及最终精确 head 的远端 CI 终态随本轮交付报告给出，不预写成功。
本批只归档工作规则和进度，不改变 #115 的设计内容，也不启动 #116 或修改远端 Issue/依赖关系。

## 2026-09-07 00:15 +08:00 · #115 F2 修复：同 snapshot 的 capability 正反例

**结果**：本轮已修复上次消融发现的 F1/F2 两处设计缺口。F1 先独立提交为
`8afe3f593ab501dcf4842bc04308c2392e29d0c0`；本批在
[§17.5–§17.8](managed-local-llm-design.md) 为 H 新增 AP=`managed-local-llm/validation-authority-public` v1，
与 A1 共用相同 document shape/version，但显式公开 `complete`。AP 正例先 final-valid，负例仅将顶层
root selector 换成 A1，document、contexts、operation、source-role 与 snapshot 全部固定，A1 仍在 capability
门拒绝且 target Draft/typed/binder 均零调用。guard-lift 后 A1 调用一次 accept binder 并 final-valid，
不能把此消融结果充当未消融候选的合法正例。

**最小范围与版本**：选择新增 AP，避免把 AX v1 的 capability 改为 complete 而改变既有 root observable。
旧七项 descriptor 逐字段保留；新 H 为八个 descriptor、七个 root selector，独立材料 identity 是
`validation-h-public-authority-v1`。四条完整正例 S/AP/B1/B2 同步到八项 B-H metadata、CLI 两渠道八次正例
及 §17.8 最低矩阵；AP→A1 的 CLI 负例同样只改 selector。production root/bundle 集合、五个 wire version
及现有算法不变，新 H 是不同注入输入，旧 H/导出 bytes/实验/已审定 policy 保留原身份。同步澄清 guard-lift
后进入明确更后层/trace 与观察不变的 masked case，继续要求精确 expected；同 snapshot 和正例先 passed
规则保持。相关复用经验已写入 [已知问题](known-issues.md)。

**独立复核与实测范围**：两名独立审查者核对新增 AP、版本约束及四节引用一致性，未发现本次补丁的阻断项。
主审从 `e2cf5bb` 读取旧文档，实际比较七行 descriptor 全部字节相同、唯一新增为 AP；上轮进度与 FAIL 记录
也保持原字节。`/tmp/docrestore-115-f2-ap-probe/replay.py` 在合成数据上完成标准 Draft、opaque-id grammar、
单字段差异及八项 annotation shape 检查；AX context 仍通过 Draft，但不匹配 B1 required identity。该脚本
的 stdout 可重建同目录 `results.json`，完整协议 trace 在这份材料中明确标为规范推断。标准库还复算
success stdout 为 53 bytes、capability error 为 203 bytes（均含 LF），后者规范 exit 为 2；没有实际启动 CLI
进程或 loader。临时材料不属于 #116 的正式 oracle。

另用 `/tmp/docrestore-115-f2-execution-model/model.py` 实际运行六项局部模型观察：AP 与其 capability
guard-lift 控制项相同，target Draft/typed/binder 计数各 1；A1 负例各 0，单独移除 capability 门后各 1 并
accept；B1/A1 正例的 context/target binder 各 1，B1/AX inventory 反例的两类 binder 均 0。计数来自该窄模型
的实际分支执行；模型只接收预先合法的已解析合成值，使用局部 shape 谓词，没有实现 raw/wrapper/dispatch、
标准 Draft 引擎或完整协议。脚本 Ruff、strict mypy 与主审复跑通过，JSON 结果保存在同目录 `results.json`。

**验证与边界**：设计、台账、进度的 typos、文档链接、secret scan、license boundary 与 `git diff --check`
通过。没有添加生产代码、schema、fixture 或正式 runner，formal candidate executed 仍为 0；本轮针对两项
缺口的复核通过，不替代八节全量审定、oracle-selfcheck 或 candidate conformance PASS。仍需另行明确的点是
既有“删除 binder registry 项”故障注入与同 snapshot 材料身份的映射；本批没有为它扩大 snapshot 例外。
没有 push、PR、远端 Issue/依赖写入或启动 #116；用户已有 `AGENTS.md` 修改保留且不纳入提交。

## 2026-09-07 00:10 +08:00 · #115 F1 修复：error tuple 正反例与 registry 一致

**结果**：修正 [§17.4](managed-local-llm-design.md) 的最低反例表：更换 stage/category 后，只在完整 tuple
未登记时拒绝；完整 record 仍命中合法 spec 时必须接受。新增三个精确向量：最小 contract error 的
`root-dispatch→canonical-dispatch` 仍合法；`root-dispatch→semantic-binding` 与
`contract-invalid→invocation-invalid`（stage 保持 root-dispatch）均为 envelope-invalid。producer 仍禁止对
同一 spec override 派生字段，即使覆盖结果碰巧是另一合法 spec。

**验证**：独立审查与 `/tmp/docrestore-115-f1-repair/verify.py` 的局部查表复验通过；两个合法跨 spec 替换
accept，两个字段自身已登记但 tuple 未登记的替换 reject，四项 positive control 均先 accept。脚本的 Ruff、
strict mypy 通过，结果保存在同目录 `result.json`；这些是临时静态模型，不是正式 consumer/oracle 执行。
设计与进度的 typos、文档链接、secret scan、license boundary、`git diff --check` 通过。

**范围与版本**：本批只修设计 owner 与记录，registry entry、consumer 算法及其定义的 bytes 不变，五个 wire
version 不升级；后续 oracle 必须绑定修订后的设计 commit。保留上轮 FAIL 和旧实验材料。F2 此时仍待修，
本批不声称 #115 重新获得正式 PASS；没有 push、PR、Issue 写入或 #116 实现。工作区已有的用户
`AGENTS.md` 修改保留且不纳入本批提交。

## 2026-09-06 23:53 +08:00 · #115 消融完成：两处设计闭合缺口

**结果**：一轮消融及交叉复核已完成；对“八节设计足以唯一建立 oracle”的本轮复核结论为 **FAIL**。
在未消融的基线中复现两处缺口：§17.4 最低反例表与合法 error tuple 的 expected 冲突；§17.5 的 A1 空
capability 见证无法满足 §17.8 的同 snapshot 单轴合法正例要求。两项应在 #116 正式物化前完成所属设计
修复与复核。下方旧 #115/#132 PASS 记录是当时的验收事实，本条保留后来发现的反证，不将历史记录改写
为当时已知。本轮 GitHub 只读，远端 #115/#132 仍是 completed；没有把本地 FAIL 冒充已经更新的原生 gate。

**基线与方法**：固定 commit `3d61f39981ad41a9b795d194f084da06c7b50205`，设计见
[公共机器协议 §17](managed-local-llm-design.md)。设计文件为 `305,308` bytes，实验前后 SHA-256 均为
`f3dfe705b311546fedd4748cc2bbd109840e85d73dc0ae53c13d43fa3bb844e5`。使用 Python `3.13.5`、
离线 `jsonschema 4.23.0`、`typos-cli 1.44.0` 和 Git `2.43.0`；只用合成值和标准工具，没有读取 candidate
模块、历史 golden 或用户内容。先确定文字推导的正例与见证，再对局部条件做单项移除；两个独立分段审查
的结果由主审交叉核对。没有完成人工材料审定，临时探针不是 #116 正式 oracle，正式 candidate executed
始终为 `0`，oracle-selfcheck 未运行。

**F1：合法 error tuple 被反例表笼统列为拒绝**。以 §17.4 已给出的合法 error 为正例：

```json
{"action":"none","category":"contract-invalid","params":{},"reason_code":"protocol-version-missing","retryable":false,"stage":"root-dispatch"}
```

仅把 `stage` 改为 `canonical-dispatch`，其余五字段完全不变。中央 registry 显式允许
`P(value_role)` 的 external-document 投影与 canonical version dispatcher 的四个版本 reason；consumer
又规定按完整 tuple 查表，因此该 record 仍合法。局部查表实测为 accept；但同节最低单轴矩阵把“换成另一个
spec 的 stage/category”无条件规定为 `protocol-error-envelope-invalid`。这不是消融造成的缺口，而是完整
规范的两个 expected 不一致。修复边界应为 §17.4：区分“改后 tuple 未登记”的负例和“改后仍命中另一合法
spec”的正例，再核对版本影响；不能让 #116 自行选择一边或扩大拒绝范围。

**F2：A1 capability 负例没有符合自身协议的 positive twin**。固定 H 中 A1 的
`document={schema_version:1,authority_id:"subject-01"}` 与 `contexts=[]`。§17.5 要求顶层 complete 因
capability `[]` 拒绝；§17.8 同时要求每个 complete negative 的 twin 使用相同 snapshot，仅改一个轴，且
在同次 candidate/run 中先 final-valid。实际用标准 Draft 验证器检查 H 的七个 descriptor：

| descriptor | 固定 A1 document 的 Draft 结果 | complete capability | 空 inventory 匹配 | 可作 final-valid twin |
| --- | --- | --- | --- | --- |
| S | reject | 有 | 是 | 否 |
| A1 | accept | 无 | 是 | 否 |
| A2 | reject（const=2） | 无 | 是 | 否 |
| AX | accept | 无 | 是 | 否 |
| P | reject | 无 | 是 | 否 |
| B1 | reject | 有 | 否 | 否 |
| B2 | reject | 有 | 否 | 否 |

A1/A2 共用 root_name，H 实际只有六个不同 root selector；固定 document version=1 时 A2 是不可达的额外
枚举行。仅改 root selector 的六种选择都无正例；仅改其他输入，A1 capability 仍为空；修改 capability 则
改变 snapshot，违反 twin 的同 snapshot 条件。忽略 capability guard 后 A1 可以 final-valid 是规范推断，
不能把这个 guard-lift 当成原始 candidate 必须先 passed 的正例。应建立明确的 scoped 设计修复：由
§17.5/§17.8 owner 决定可物化的 twin/snapshot 关系，若扩充 H，同步检查 §17.6 的 B-H 和 §17.8 最低矩阵。
本轮不擅自新增 H root 或放宽 positive gate。

**局部消融观察**：共运行下列 14 个窄范围探针，覆盖八节；正例控制均保留原观察。表中“放行/拒绝”只指
所列局部条件或标准工具，不表示已运行完整协议。不同观察面不能合成一个 candidate mutation score。

| ID / owner | 移除或错误替代的条件 | 见证与完整条件下的观察 | 消融后的实测与限制 |
| --- | --- | --- | --- |
| E1 / §17.1 | 精确 integer 类型 | `1→true`：dispatcher 拒绝 | Python membership 错选 v1；后续 Draft/typed 仍可拒绝，需观察首拒 |
| E2 / §17.2 | 形成 map 前检查重复 key | H-S document 再加同值 `schema_version:1`：重复拒绝 | 默认 JSON 折叠成原合法 object；后层不能恢复重复信息 |
| E3 / §17.3 | sequence 保序 | `['b','a']` 的 canonical bytes 保持原序 | 错误排序变成 `['a','b']` 的 bytes；两输入均合法，须比较 bytes |
| E4 / §17.3 | domain key/literal 隔离 | 用完整 literal 冒充 API key：未知 domain | alias 实现产生同一 94-byte 规范摘要输入和相同 SHA-256；key 来源信息已丢失 |
| E5 / §17.4 | stage namespace membership | 将 reason `protocol-version-missing` 当 stage：M 拒绝 | 混合 allowlist 的 M 放行，但完整 tuple 仍拒绝；仅证明 isolated seam |
| T1 / §17.5 | 尊重 P context binder 的 reject | B2 的 `allow:true→false`：trace 只有 P reject | 小模型继续 A1/B2 并接受；B2 未重复 P.allow，未被该层其他谓词遮蔽 |
| T2 / §17.6 | exporter 保留声明顺序 | B2 的 `[policy,authority]` 被词法排序：顺序错 | 局部 snapshot equality 为 false；按规范 loader 仍应拒绝，未运行真实 loader |
| T3 / §17.7 | argv 禁止缩写 | `--stdin→--std`：严格 argparse 拒绝 | 默认 allow_abbrev 接受；未启动真实 CLI，后续成功只是条件推断 |
| T4 / §17.8 | required 分母来自 policy | 删除 required case：材料 closure 失败 | 改用发现数仍不能绕过 closure；不能据此证明分母 guard 独立必要 |
| L1 / §17.2、§17.6 | raw integer token 门 | `1→1.0`：精确 token 类型条件拒绝 | 标准 Draft integer/const:1 接受；没有运行 bounded scanner |
| L2 / §17.6 | B0 顶层 `not:{}` | 直接整包验证 `{}`、null、1：全部拒绝 | 去 not 后标准 validator 全接受；两份 bundle 仍 metaschema-valid，真实 loader 应另拒缺字段 |
| L3 / §17.6 | artifact 完整 bytes equality | B0 少一个 LF，`226→225` bytes：drift | parse 后 equality 看不见差异；未调用 production exporter/check |
| L4 / §17.7 | stdout 完整 bytes equality | success 少一个 LF，`53→52` bytes：不匹配 | parse 后 equality 相同；未启动 CLI 进程 |
| L5 / §17.7 | valid 与 exit 的一致性 | success bytes 不变，仅 exit `0→1`：不匹配 | 只看 valid 会放行；为固定结果消费小模型 |

L2 没有合法的 direct-instance 正例，控制项是 B0 的 metaschema 有效性，不把它登记为有完整 positive twin
的正式 negative。E1/E5、T2/T4 也保留后层拒绝或遮蔽证据，不将它们包装成 full-pipeline 逃逸。另有一处
**待澄清措辞**：§17.8 前段允许 guard-lift 后进入明确更后层/trace，末项控制试验却笼统否定“仍由另一 guard
拒绝”；应区分首次 stage/trace 已改变与观察完全不变。本轮只列澄清项，不增加确定缺陷计数。

**文档门敏感性**：从固定 commit 用 `git archive` 导出全部 `691` 个 tracked 文件，只在隔离副本逐节清空
§17.1–§17.8 正文，保留该三级标题和其他所有字节；每份变体独立从基线生成，不累计删除。每次按下列顺序
运行四门，基线与八份变体共 `36` 次有效调用均 exit `0`：

```bash
typos --config _typos.toml docs/zh/managed-local-llm-design.md
python3 scripts/check_docs_links.py
python3 scripts/check_secrets.py
git diff --check -- docs/zh/managed-local-llm-design.md
```

| 正文消融 | 净删除 UTF-8 bytes | 拼写 / 链接 / 密钥 / 空白 exit |
| --- | ---: | --- |
| baseline | 0 | 0 / 0 / 0 / 0 |
| §17.1 | 15,454 | 0 / 0 / 0 / 0 |
| §17.2 | 14,259 | 0 / 0 / 0 / 0 |
| §17.3 | 30,488 | 0 / 0 / 0 / 0 |
| §17.4 | 38,877 | 0 / 0 / 0 / 0 |
| §17.5 | 26,804 | 0 / 0 / 0 / 0 |
| §17.6 | 17,310 | 0 / 0 / 0 / 0 |
| §17.7 | 14,155 | 0 / 0 / 0 / 0 |
| §17.8 | 24,403 | 0 / 0 / 0 / 0 |

四门对这组语义删除的检出率为 `0/8`；它们只检查拼写、链接存在性/索引、密钥模式与空白，结果不能证明
这些约束冗余。第四门使用独立 snapshot 内无 commit 的临时 Git index；没有修改真实仓库 index。首轮
`git diff --no-index --check` 因隐含差异退出语义，对八份变体返回 `1` 且无输出；原始结果单独保留，改用
上述等价空白门复跑后才形成此表，未把差异 exit 当成语义检出。初始目录探测误用不存在的 `src/docrestore`
与 `.typos.toml`，已按实际 `backend` 和 `_typos.toml` 更正。

**复跑证据**：下列临时脚本与 JSON 均保留在本机 `/tmp`，不属于持久 oracle 资产，清理临时目录后不保证
继续存在；本条的精确 commit、构造方式、见证和结果表作为持久实验记录。没有提交 Python/schema/fixture/
runner，也没有增加生产入口。

```bash
python3 /tmp/docrestore-115-ablation-early/probe.py
python3 /tmp/docrestore-115-ablation-late/replay.py
python3 /tmp/docrestore-115-ablation-local/probes.py
python3 /tmp/docrestore-115-ablation-gates/run_ablation.py
```

early 的结果是同目录 `result.json`；late/local/gates 是 `results.json`，其中 late 脚本把可重建结果写到
stdout。gates 的 JSON 包含各命令完整 argv、cwd、退出码、输出、删除边界和九份文件的 SHA-256；首轮结果
另存 `results-no-index.json`。本轮没有模型推理、联网用户资料、资源上限全量向量、真实 CLI/loader/binder
执行或正式 conformance 验收；这是一轮设计消融，不是八节全量正确性证明。

**执行清单**：

- [x] 复核八节的独立消融见证、正例与遮蔽关系。
- [x] 运行基线与八份文档消融副本的四项文档门，保留退出码和哈希。
- [x] 交叉复核 F1/F2；保留 FAIL，不直接修改冻结设计或重录 expected。
- [x] 本条 typos、Markdown links/index、secret scan、license boundary 与 `git diff --check` 全部通过；
  按既有分批提交要求只提交本轮实验记录。

**交付边界**：本轮仅修改本进度条目；设计 SHA-256、旧进度记录与生产文件不变。没有 push、PR、合并或
远端 Issue/依赖写入，因此没有新增远端 CI run；本地文档门通过与上方设计复核 FAIL 是两个独立结果。

## 2026-09-06 22:57 +08:00 · #115 按 DAG 全部收口，九项 completed

**最终结果**：[#115 公共机器协议设计包](https://github.com/lyty1997/DocRestore-pro/issues/115) 已于
`2026-09-06T14:57:11Z` 以 `completed` 关闭，九个原生 Sub-issues #124–#132 全部 completed，汇总为
`9/9 (100%)`。[#132 正式 PASS 审计](https://github.com/lyty1997/DocRestore-pro/issues/132#issuecomment-5560021590)
先于包级关闭完成；[#115 包级 PASS 证据](https://github.com/lyty1997/DocRestore-pro/issues/115#issuecomment-5560042849)
已回读，正文中过期的“当前唯一 ready 是 #124”也已更新为实际收口与 gate 导航。

**分批交付**：按用户“分批提交改动”的要求，原工作区 #128 验收记录先由 `1b58d84` 单独保存；本轮三个
design leaf 各自独立提交、独立 PR，并按 DAG 完成 main 验收与 Issue 关闭：

| Issue / owner | 设计提交 | PR / main merge | main CI 与正式验收 |
|---|---|---|---|
| #129 / §17.6 bundle | [`874d0a1`](https://github.com/lyty1997/DocRestore-pro/commit/874d0a1bbdf76a859aad3180c289b3dd4c444889) | [#137](https://github.com/lyty1997/DocRestore-pro/pull/137) / `40394555f907a2f8678a2c19811c6f267c2bf1bf` | [CI 34036671362](https://github.com/lyty1997/DocRestore-pro/actions/runs/34036671362)、[PASS](https://github.com/lyty1997/DocRestore-pro/issues/129#issuecomment-5559750912)；`14:07:48Z` completed |
| #130 / §17.7 CLI | [`c7e56e1`](https://github.com/lyty1997/DocRestore-pro/commit/c7e56e1ed7fd177599f0e1c07ee2a97a15fd967a) | [#138](https://github.com/lyty1997/DocRestore-pro/pull/138) / `92b9983c997b8e94191e85ab72b7004f529a9208` | [CI 34037110986](https://github.com/lyty1997/DocRestore-pro/actions/runs/34037110986)、[PASS](https://github.com/lyty1997/DocRestore-pro/issues/130#issuecomment-5559805729)；`14:16:15Z` completed |
| #131 / §17.8 oracle 治理 | [`b0c62a4`](https://github.com/lyty1997/DocRestore-pro/commit/b0c62a45ac0be7b68a3efc1b0fd7104daf2daa56) | [#139](https://github.com/lyty1997/DocRestore-pro/pull/139) / `64e807948904f832e98b1b06fa5c4ffa467ae522` | [CI 34038802206](https://github.com/lyty1997/DocRestore-pro/actions/runs/34038802206)、[PASS](https://github.com/lyty1997/DocRestore-pro/issues/131#issuecomment-5559990318)；`14:46:17Z` completed |

#129/#130 同层的 PR 可先运行检查；#131 保持 draft，直到两个原生前置都正式 completed 后才解除 draft 并
合入。#132 只做审计与进度记录，于 `14:51:41Z` 因明确 PASS 关闭，没有在 gate 内改设计或放宽谓词。表内
时间均为 2026-09-06 UTC，三次 main run 的 `headSha` 分别精确匹配各自 merge commit，run 与所有 job 均为
`completed/success`；最终 main 的 Android API 36 与 API 37 两个平台步骤也均成功。四个分批提交已同步 dev，
精确 b0c62a4 的 [dev CI 34036039591](https://github.com/lyty1997/DocRestore-pro/actions/runs/34036039591) 为
`completed/success`。最终收口记录另作独立进度提交。

**设计与证据**：新增三节分别冻结 schema 包装/annotation/export/check、CLI invocation/bytes/exit 与独立
oracle 的来源/manifest/计数/变更顺序。逐提交 exact-scope 复核确认只新增所属小节及允许的 §11.3、§17 导航
或 §14 引用；去掉这些范围后与各自父提交逐字相等，上游五节未改。各 main design blob 又分别与对应设计
提交相等，原有 #128 记录及其后的历史进度逐字保留。独立内存复核覆盖 14 个 JSON blocks、B0 的 226 bytes、
B-H 七个 root 的离线 Draft refs、CLI 的 209/53/197-byte 示例与 377-byte 上界，以及十二字段 case、六字段
expected 和八状态计数。上述是设计/标准 validator/算术核验，不是 #116 runner 或 production candidate 执行。

**正式文档门**：#132 的 typos（design/roadmap/progress）、Markdown link/index、secret scan、commercial
license boundary、scoped pre-commit 与 `git diff --check` 全部实际复跑退出 `0`；另核对从 `16b0ac5` 到最终
main 的 commit-range diff。普通与 commit-msg hooks 均通过，没有绕过门禁；全量代码、前端与 Android
检查由上述精确 CI 成功证据覆盖。

**最终原生 DAG**：关闭后再次逐节点回读 #115、#124–#132 和 #116 的 blocked-by；包内仍为 10 节点、12 条
最小直接边，无缺失、无重复、无自依赖和环：`#124 → (#125,#126,#127) → #128 → (#129,#130) → #131 →
#132 → #115`。所有历史前置均 completed，`#115 → #116` 边保留且 #116 的活动 blocker 为 `0`。
#115 的原生父项仍是 OPEN #107，其汇总为 `1/9 (11%)`；没有提前关闭 #107/#116。本轮只放行 #116 的独立
oracle 物化，不自动开始该任务，也不宣称业务 contract、托管 LLM 或 F0/L1-START/W0/C0 已完成。

**外部状态与边界**：远端变更限于私有 DocRestore-pro 的 dev/临时 PR 分支、三次 PR/main 合入、#129–#132
与 #115 的 PASS 评论/关闭及 #115 两行状态导航；未改标签、负责人、milestone、父子归属或依赖边。旧 `gh pr
edit` 的 Projects classic 查询失败后，先回读再改用 REST 更新 PR base；TLS 超时也只补查/补做确认未成功的
请求，没有重复发评论或创建 PR。没有修改 Python、schema、fixture、runner、exporter、CLI、数据库、API/UI
或模型，没有处理用户资料；提交与 CI 均仅服务本轮 docs-only 设计交付。

## 2026-09-06 20:59 +08:00 · #131 独立 oracle 治理设计

**DAG 本地前置**：#129 已由 `874d0a1` 完成本地设计提交，#130 已由 `c7e56e1` 完成本地设计提交，两批均通过
普通与 commit-msg hooks。以这两份已验证设计继续 #131；远端三项仍未关闭，提交不冒充已合入 main 的正式
交付证据。

**#131 交付**：只新增 `managed-local-llm-design.md` §17.8 并在 §14 加最小验收引用。冻结人工审定设计/vector
作为 expected 的唯一来源、六字段 policy、十二字段 case record、六字段 expected observation、正例前置与
guard-lift 证据、八种互斥状态及两条计数等式。明确 oracle-selfcheck 与 candidate-conformance 分开、前者
可以在 production package 不存在时通过，但 candidate executed/pass 必须仍为零。设计 → oracle → candidate
分三个提交边界；混改 expected/candidate 默认禁止。

**控制试验闭合**：故意破坏传输并验证 harness_error 的试验单独进入固定 control suite，不加入普通 required
cases；真实 candidate 仍必须重放 stdout sink failure，控制证据不增加 executed/pass。正常 case 意外遇到同类
故障仍记 harness_error/FAIL，不能挪到控制试验消除失败。来源独立、单轴与人工审定不能只靠自报 review_id
证明；材料 digest 只证明完整性，禁止从不受信实际输出生成内容/路径/异常的 equality oracle。

**验证**：typos、Markdown link/index、secret scan、`git diff --check` 通过；独立文档 shape/算术复核确认
示例 exact `12` 个 case member、`6` 个 expected member，`required = 六种未执行状态 + executed` 与
`executed = passed + failed` 一致。全部通过、混合八状态和“一条失败正例加两条阻塞负例”的计数均符合定义。
按 `c7e56e1` 比较，§17.1–§17.7 原文未改，业务设计与 roadmap 未改；没有创建 fixture/runner、运行 candidate
或读写用户数据。#116 的 oracle 物化与真实 conformance 验收仍属于后续任务。

## 2026-09-06 20:56 +08:00 · #130 CLI 设计与分批提交

**顺序与提交**：按用户“分批提交改动”的要求，先以 `1b58d84` 保存原工作区 #128 正式验收记录，再以
`874d0a1` 单独提交 #129 的 §17.6、§11.3 引用与该项进度。两批普通/commit-msg hook 全部通过；#130/#131
保持为后续独立批次。当前只做本地 commit，未 push、合并 PR 或修改远端 Issue 状态。

**#130 交付**：只新增 `managed-local-llm-design.md` §17.7 并更新 §17 的直接导航。冻结显式且互斥的
stdin/file source、拒绝 inline/降级参数、两字段 CLI invocation、整份 raw scan 共用预算、复用 §17.5 的
完整验证 barrier，以及三字段 canonical machine result 加一个 LF。退出码唯一为 success `0`、contract
invalid `1`、invocation/raw invalid `2`、internal failure `3`；缺 context、binder 正常拒绝与 binder 缺失的
类别不混用。stdout sink 失败只允许固定 stderr token，不拼接第二条 JSON。

**验证**：typos、Markdown link/index、secret scan、license boundary、scoped pre-commit 与
`git diff --check` 通过。独立标准库复算文档示例：紧凑 S invocation `209` bytes、success stdout `53` bytes、
inventory failure stdout `197` bytes（均含 LF），完整错误输出上界 `327 + 50 = 377` bytes；JSON shape、
canonical key 顺序与所有 reason 的 §17.4 owner 引用一致。上游 §17.1–§17.5 逐字未改；没有创建或执行
production CLI、binder、fixture，也没有读取用户内容。远端验收与 #132 的最终提交证据另行收口。

## 2026-09-06 20:35 +08:00 · #115 剩余 DAG：#129 bundle 设计与本地验证

**执行清单**：远端原生 Sub-issues 回读为 #124–#128 completed、#129–#132 OPEN；#129/#130 的唯一直接
前置均为 completed #128。按 `#129 → #130 → #131 → #132 → #115` 逐项推进，其中 #129/#130 实为同一
拓扑层，#131 仍须二者全部完成。当前 #129 设计和本地门禁完成，#130/#131 待实施，#132 待最终审计；正式
关闭还需要可追溯提交与远端验收证据，不能把本地草稿写成 gate PASS。

**#129 交付**：只新增 `managed-local-llm-design.md` §17.6 并修正 §11.3 直接引用。冻结七字段 Draft
2020-12 bundle、独立 version/id、包内 ref graph、完整 root descriptor annotation、portable/typed/semantic
覆盖、集合排序与声明顺序保留、canonical UTF-8 加一个 LF，以及只比较不改写的 byte-drift check。错误全部
引用 §17.4 静态 spec；受信 bundle 损坏归 internal failure，instance 仍保持 §17.5 首拒层与 authority 归责。
没有恢复历史 candidate 常量、业务 root、schema/exporter/CLI/oracle 或 fixture。

**验证**：Issue 指定的 typos、Markdown link/index、secret scan、`git diff --check` 均退出 `0`。仅在内存中
用标准 `jsonschema 4.23.0` 核验文档虚构向量：B0 包装精确 `226` bytes（包括 LF）；Draft 接受合法 root，拒绝
unknown member、错 literal version 与 boolean ID，同时接受留给 typed 的 `bad/id`、留给 raw 的 `1.0` 与
留给 binder 的 `missing-01`；删 annotation 仍能 Draft PASS，证明必须由 bundle loader 单独检查。只替换/删除
末尾 LF 保持 JSON 值不变却改变 bytes。独立片段比较确认 §17.1–§17.5 原文完全未改。

**边界**：保留工作区原有的 2026-09-04 #128 验收记录。当前改动未 commit/push，尚无本轮 CI；GitHub 只有
只读查询，没有关闭 Issue、修改 DAG 或发送评论。未读取用户内容或操作 OCR/LLM/数据库/外部服务。

## 2026-09-04 · #128 正式验收关闭，#129 未实施并保持开放

**#128 验收结论**：[#128 root、context envelope 与验证层](https://github.com/lyty1997/DocRestore-pro/issues/128)
的唯一交付边界、五项必须谓词、正反例、完成定义与非目标逐项验收为 `PASS`。主设计提交为
[`76705b2`](https://github.com/lyty1997/DocRestore-pro/commit/76705b2515d170db3efc9f98ad896791a670edbd)，
入口归责与 descriptor guard closure 根修为
[`16b0ac5`](https://github.com/lyty1997/DocRestore-pro/commit/16b0ac5dc25480242b8935db9627029e39b25d7b)；
二者已由 [#136](https://github.com/lyty1997/DocRestore-pro/pull/136) 合入 main merge commit
[`4ed64d3`](https://github.com/lyty1997/DocRestore-pro/commit/4ed64d39bf06b0453462264064f7d6ac72fcecb3)。
main 精确 [CI `33772998515`](https://github.com/lyty1997/DocRestore-pro/actions/runs/33772998515) 的
`headSha` 等于该 merge commit，run 与 Quality、Python 3.11、Diagram、Android API 36 debug/native、Android
17 compatibility probe 均为 `completed/success`。

**完成定义复核**：§17.5 已让 `(root_name,schema_version)` descriptor 原子拥有 Draft/typed shape、
standalone/bound、完整 required context identity、semantic binder 与 public capability；validation envelope v1
精确携带 target/context document，没有路径、环境或“当前 registry”旁路。全 envelope raw scan、outer
dispatch/Draft/typed、document dispatch、全 Draft barrier、全 typed barrier、inventory、context binders 与
target binder 的顺序唯一，公开成功只来自 `complete/final-valid`。conformance-only H 同时覆盖 standalone、
单/多 context 正例以及 unknown root/version、inventory、binder、authority 和跳层反例，并用空 capability、
同形异 root、standalone binder reject 与反词法 declaration-order trace 淘汰忽略 descriptor metadata 的实现；
所有失败继续复用 §17.4 稳定脱敏错误，未定义的 runtime-owned envelope 路径没有被扩成半套协议。

**#129 验收结论**：[#129 Draft 2020-12 bundle 与 byte-drift 协议](https://github.com/lyty1997/DocRestore-pro/issues/129)
为 `NOT READY`，保持 OPEN，不能以 `completed` 误关。当前 main 在 §17.5 后直接进入 §18，§11.3 仍把 schema
bundle 指向“§17 后续所属小节”，§17.5 还明确不提前定义 #129 的 Draft annotation；Issue 无交付评论、无关联
PR。Draft dialect、bundle id/version、`$defs`/roots/descriptor metadata、portable/typed/semantic annotation、
确定性排序与编码/newline、只比较不改写的 byte-drift check，以及三层 validator/binder 分歧时的 fail-closed
vectors 均尚未冻结，故“仅凭规范实现 exporter/gate”的完成定义不成立。永久未通过证据见
[#129 评论](https://github.com/lyty1997/DocRestore-pro/issues/129#issuecomment-5528678274)；本轮没有用关闭状态
掩盖未实施工作。

**DAG 与远端写入复核**：关闭前 #128 的 `blocked by #125/#126/#127` 均已 completed，直接 blocking 开放
#129/#130；[PASS 评论](https://github.com/lyty1997/DocRestore-pro/issues/128#issuecomment-5528652634) 回读
确认后，#128 以 `completed` 关闭，时间为 `2026-09-03T16:17:30Z`。关闭后所有历史依赖边保留，#129/#130
的活动 blocker 均为 0；二者继续共同 blocking #131，故 #131 仍有两个活动 blocker，#132 继续受 #131 阻塞，
#115 继续受 #132 阻塞并 blocking #116。#115 与父项 #107 均 OPEN；其九个 Sub-issues 精确为 #124–#128
五项 completed、#129–#132 四项 open，汇总 `5/9 (56%)`。远端只新增 #128 PASS 评论并关闭 #128、在 #129
新增 NOT READY 评论；未修改标签、负责人、milestone、父子或依赖关系，也未关闭 #129/#130/#131/#132/
#115/#107。

**验证与本地状态**：Issue 指定的 `typos`、Markdown link/index、secret scan 与从前一 main 基线到
`4ed64d3` 的 `git diff --check` 本轮复跑全部通过；独立 completion assertion 明确得到
`#128 PASS / #129 subsection ABSENT`；本进度写入前 main 与 dev 上目标两文档 tree 一致。进度写入后的
scoped pre-commit 进一步通过 typos、secret、docs link/index 与 commercial license boundary。验收前 main
相对 `7cecbc8` 只修改允许的 `managed-local-llm-design.md` 与本进度，没有业务 root/schema/CLI/oracle/fixture
或实现改动。未读取用户内容或修改其他外部状态；本进度同步尚未 commit/push。

## 2026-09-03 · #128 review follow-up 的入口归责与 descriptor guard 闭包

**复核结论**：五条 P2 均为真实契约缺陷，不是实现偏好。§17.5 一面允许 `runtime-owned` envelope 重读，
一面又把 wrapper、version dispatcher 与 inventory 无条件登记为 `invocation`，同一损坏输入会失去
`internal-failure/repair` 归责；H 虽声明空 public capability、完整 `(role,root,version)` identity、standalone
binder 必须生效及 descriptor declaration order，却分别缺少可到达的 capability 拒绝、同形异 root、context
binder reject 和非词法顺序见证。错误实现即使忽略四项 descriptor metadata，仍可通过原 vectors，故不能留给
#116 的 candidate/oracle 自行解释。

**根因与修正**：这与历史 CLI 只消费 `ContractRoot.adapter`、未消费分散 binder 的问题同属“声明没有闭合到
唯一执行计划”；同时复发了 #126/#127 review 已发现的 masked witness 模式——输入最终被其他 guard 拒绝，
却被误算为目标约束的覆盖。本轮把根治条件固定为 `descriptor-owned guard → barrier 中的唯一消费点 → 可判别
结果或精确调用 trace`。为避免不必要范围膨胀，直接删除 #128 没有 owner 的 `runtime-owned validation
envelope` 路径，保留 §17.4 对 runtime-owned document/registry/cache 的既有规则；未来若真要重读完整 envelope，
必须一次登记 raw/version/wrapper/inventory 的 repair 投影及双入口 vectors，不能靠本轮顺带扩出半套协议。

H 新增与 A1 同 shape/version、只改变 root identity 的 AX，并用 `A1→AX` 单轴 mutation 验证完整 context
三元组；以 capability=`[]` 的合法 A1 作为 public 顶层 target，固定在 target Draft/typed/binder 前返回
`protocol-invocation-invalid`。P 改用会对 typed `allow=false` 正常 reject 的 standalone binder，反例固定只调用
P、绝不调用 A1 或 B2 target binder；B2 declaration order 改成反词法 `policy→authority`，而初始 wire order
保持 `authority→policy`，两个 wire 排列都必须产生 `P→A1→B2` 的同一精确 trace 和 mapping order。最后将
capability、role、root、version、context binder reject 与 declaration order 列为新增 guard 时必须同步满足的
conformance closure，防止继续逐条补 sentinel。

**范围与验证**：改动仍仅限 #128 允许的 `managed-local-llm-design.md` §17.5 与本进度，不修改 §17.4 error
registry/version、业务 root/binder、Draft/schema、CLI、oracle、fixture 或实现代码，也不推进 #129/#130。
目标设计的 `typos`、Markdown link/index、secret scan、`git diff --check` 已通过；独立 scalar sanity check
确认 AX root 及新增 Draft/typed/binder keys 均符合 §17.4 grammar，结构断言确认 runtime path 已移除且
capability/root/binder/order 四组新见证均存在；目标两文档的 scoped pre-commit 进一步通过 typos、secret、
docs link/index 与 commercial license boundary。尚未 commit/push，也未修改 GitHub 状态或读取用户内容。

## 2026-09-03 · #128 root/context envelope 与不可降级验证层

**开工与交付结论**：开始实施
[#128 root、context envelope 与验证层](https://github.com/lyty1997/DocRestore-pro/issues/128)。远端原生关系
回读确认它仍为 OPEN、父项为 OPEN #115，三个直接 `blocked by` #125/#126/#127 均已按 `completed` 关闭，
活动 blocker 为 `0`；它继续直接 blocking OPEN #129 与 #130。#115 的九个 Sub-issues 精确为 #124–#127
四项 completed、#128–#132 五项 open，汇总 `4/9 (44%)`。因此本轮只启动已放行的 #128，不提前推进或关闭
#129/#130/#115/#107，也不删除历史依赖边。

**协议落地**：`managed-local-llm-design.md` 新增 §17.5，把每个精确 `(root_name,schema_version)` 的 validation
descriptor projection 冻结为八个 required closed member：root/version、Draft root key、strict typed shape key、
standalone/bound、required context 三元组、semantic binder key 和 public capability。standalone 与空 context、
bound 与非空 context 双向一致，但两者都必须解析并实际调用 binder；公开 root 只可能声明 `complete`，不存在
`draft_only`、`typed_only`、`schema_only` 或 `skip_binding`。descriptor、context root、validator、binder 与
§17.3 metadata 必须来自同一 immutable snapshot；缺 key、重复、损坏、bound-context recursion 或中途漂移均
作为 runtime-owned root registry failure 关闭，不能降级成单文档 valid。

validation envelope v1 恰含 `validation_envelope_version/root_name/document/contexts` 四个顶层 member；每个
context wrapper 恰含 `role/root_name/document`，版本只存在于各 document 的 root-local `schema_version`，没有
两份 version 优先级。identity 精确为 target `(root,version)` 与 context `(role,root,version)`；context 只是
envelope 内的 exact document，不能由路径、DB handle、“当前 registry”、环境变量或 release 默认补齐。完整
raw envelope 共用一次 §17.2 预算，outer schema 不展开业务 root/`uniqueItems`，避免把 document/context 缺陷
提前错归为 invocation structural failure。

**层序、错误与 vectors**：complete validation 固定为整 envelope raw/encoding/scan → envelope dispatch 与
wrapper Draft/typed → target 后 contexts 的 root dispatch → 全 document Draft barrier → 全 document typed
barrier → context inventory → standalone context binders → target binder → `final-valid`。inventory 少/多/重复、
错 role/root/已登记错 version 使用 invocation `semantic-binding/protocol-binding-invalid`；typed-valid 但
authority 不存在使用 document-role binding-invalid；binder 正常 reject 与 descriptor/binder 缺失或宿主异常
分别归 input binding failure 和 internal failure。所有结果只复用 §17.1–§17.4 已冻结 stable error，且禁止
payload、dynamic path/index、binder/异常文本进入 machine/log/audit/doctor 表面。

为让 #116 在业务 root 尚不存在时独立物化，§17.5 定义不进入 production registry/schema/public selector 的
conformance-only snapshot H：S、B1、B2 分别覆盖 standalone、单 context 与双 context 正例；A1/A2 是只有
`schema_version` 不同的同形已登记 context，使 wrong-version case 真正越过 dispatcher 到达 inventory，避免
再次用全局 unknown 值制造假覆盖。其余单轴 twins 覆盖未知 target root、异 root 已知 version、少/多/重复
context、错 role、typed-valid authority 缺失、context structural invalid、binder registration 缺失、out-of-band
跳层 selector 与 envelope 内伪造 `validation_level`；多缺陷 vectors 另固定 target-before-context、全 Draft
before-any-typed、全 typed-before-any-binder 的首拒顺序。

**反复性与根因**：这不是首次漏调一个函数。历史 R1 在 `a882d5f` 为 operation response 新增独立
`validate_operation_response_binding`，R2 的 `9c59acb` 又新增只接 `root + stdin document` 的 validator CLI，
R3 的 `1cda946` 再新增 import mutation binder；但 `ContractRoot` 始终只有 `name + Pydantic adapter`，
`CROSS_CONTRACT_INVARIANTS`、binder 函数与 CLI allowlist 分散，最终 R4-01 仍证明 CLI 只调用
`validate_contract_document` 就能把不存在 authority 的 typed-valid response 报为成功。根因修复是让唯一 root
descriptor 原子拥有完整验证计划，并让 public success 只能来自 `complete` capability，不是再给两个历史业务
root 加条件分支。

**范围与验证**：实际改动仅是 #128 允许的 `managed-local-llm-design.md` §17.5、§11.3 精确导航和本进度；H
只是 conformance harness 输入，不登记业务 root/binder，也未创建/修改 Python、schema、exporter、CLI、oracle、
fixture、数据库、API/UI 或 #129/#130 小节。flat standalone context 限制是为 v1 消除递归依赖、cycle 与未冻结
拓扑首拒的必要闭合条件，不是扩建业务能力；需要 bound context recursion 时必须显式升级 envelope/root/bundle。
`known-issues.md` 没有活动 D0 条目且允许路径不含该台账，本轮不制造重复记录。目标两文档的 `typos`、
Markdown link/index、secret scan、commercial license boundary、`git diff --check` 与 scoped pre-commit 均
通过；conformance scalar/envelope 独立复算确认全部 root/key/opaque ID grammar、JSON round-trip 和 H 的
`U−V(B1)={2}` 可达关系成立。未读取用户内容、下载/启动模型或修改 GitHub 状态，本轮远端调用只有
Issue/DAG 只读核验；尚未 commit/push。

## 2026-09-03 · #127 正式验收收口并放行 #128

**验收结论**：[#127 安全标量、稳定错误与脱敏参数](https://github.com/lyty1997/DocRestore-pro/issues/127)
的唯一交付边界、五项必须谓词、正反例、完成定义与非目标逐项验收为 `PASS`。主设计提交为
[`d4fb19f`](https://github.com/lyty1997/DocRestore-pro/commit/d4fb19f6894691824c0463aa6c39bddf0f335329)，
可达性/确定性首拒/nominal witness 根修为
[`c3757d2`](https://github.com/lyty1997/DocRestore-pro/commit/c3757d24511458e6aec140577a885b023a6d116a)；二者已由
[#135](https://github.com/lyty1997/DocRestore-pro/pull/135) 合入 main merge commit
[`7cecbc8`](https://github.com/lyty1997/DocRestore-pro/commit/7cecbc8244c3005c09a87c9659dea7ac999f5bf0)。目标两文档在
`c3757d2` 与 `7cecbc8` 的 tree 内容完全相同，main 精确
[CI `33714368437`](https://github.com/lyty1997/DocRestore-pro/actions/runs/33714368437) 的 `headSha` 等于
`7cecbc8244c3005c09a87c9659dea7ac999f5bf0`，run 为 `completed/success`，Quality、Diagram、Python 3.11、
Android API 36 debug/native 与 Android 17 compatibility probe 全部 `completed/success`。

**完成定义复核**：§17.4 已为 protocol version、root/domain、registry key/canonical algorithm、reason、
stage/action、enum/param key、business/capability code、opaque ID、SHA-256、nonnegative integer 与 strict
boolean 冻结完整 grammar、大小写、segment、inclusive min/max 和单轴反例。stable protocol error 是恰含六个
required field 的 closed record，category/source-role/spec tuple、retry/action、canonical order 与 327-byte
保守上界唯一；params registry 只有 `empty`、`protocol-reason`、`revision-conflict` 三种 exact flat shape，
没有自由 string、嵌套、path、exception、secret 或 raw value 旁路。`layer|before|after × 14 observations` 的
42 项 durable-state matrix 全部归一为逐字节相同 `protocol-state-unknown`；未知 spec/非法 override/params 走
预验证 singleton，不会递归触发 Pydantic/host exception。

**可判别性与根因验收**：source role 在首 byte/value 前固定，contract、invocation 与 internal failure 不会
混淆；producer/error registry 满足 §17.1–§17.3 `(stage,reason)` 闭合关系，consumer 首拒、深度不可变和脱敏
审计面均已冻结。follow-up 以唯一 requiredness owner 让 set missing-key 通过所有前置层，以宿主无关
preflight/set encounter order 和 `D/A/K/U/S-order` 多缺陷 vectors 固定首次 reason，并以生产 target validator
实际复用、oracle 独立 expected 的 `M(T,l)` 淘汰跨 namespace 共用 membership allowlist。每个 guard witness
还必须满足“前层可达、只改目标轴、错误接受 mutant 会改变结果”，从机制上收口历史反复出现的 masked
witness，而不是再补一个 sentinel 或最终 `REJECT` 示例。

**范围与原生关系（写入前）**：提交只修改允许的 `managed-local-llm-design.md` 与本进度；§11.4 只做
business/protocol projection owner 消歧，未补齐业务错误码全表，也未实现异常类、Pydantic model、parser、
root/schema/CLI/oracle runner 或 fixture。§17.3 的 follow-up 是保证 #127 稳定首拒可执行的必要跨叶一致性
修复，不改变合法 canonical bytes、预算、reason/version 或业务 root/domain，不是不必要范围膨胀。
#127 原生父项是开放 #115、无 Sub-issues，唯一 `blocked by` 是已 completed 的 #124，唯一 `blocking` 是开放
#128；#128 的 AND gate 写入前精确为 `#125 closed + #126 closed + #127 open`。关闭 #127 后只能令 #128
无活动 blocker 并可开始，不能自动关闭 #128、#115、#107，也不删除任何历史依赖边。

**验证与外部状态**：Issue 明列的 `typos`、Markdown link/index、secret scan、`git diff --check` 本轮重跑
全部通过；此前 scoped pre-commit、三路独立终审及 dev/PR/main 三轮精确 CI 也全部成功。永久证据见
[#127 正式验收评论](https://github.com/lyty1997/DocRestore-pro/issues/127#issuecomment-5521790848)；评论回读
确认内容与作者后，Issue 以 `completed` 关闭，远端回读为 `CLOSED`，关闭时间
`2026-09-03T06:54:41Z`。关闭后 #127 的 `blocked by #124` 与 `blocking #128` 原生边均保留；#115 仍 OPEN，
九个 Sub-issues 精确为 #124–#127 四项 completed、#128–#132 五项 open，汇总 `4/9 (44%)`；#128 仍 OPEN，
三项 `#125/#126/#127` blocked-by 历史边全部 completed、活动 blocker 为 `0`；#107 仍 OPEN。本轮远端只新增
一条 PASS 评论并关闭 #127，没有修改标签、负责人、milestone、父子关系或依赖边，也未关闭任何父项/下游。

## 2026-09-03 · #126/#127 follow-up review 的可达性、首拒与可判别见证根修

**复核结论**：最新三条 P2 都是真实契约缺陷，不是实现偏好。conformance descriptor S 同时把 `id` 设为
typed required 与 set composite-key component，删除它会在 `typed-validation` 停止，不可能得到已经承诺的
`protocol-canonical-set-key-missing`；direct typed canonical preflight 虽要求检查整树，却没有规定 object
member 的宿主无关遍历与同层多缺陷优先级；stage/reason 和 params-key/action 两个 nominal vectors 又会被
完整 error tuple/exact params shape 二次拒绝，即使错误实现共用 membership allowlist 也能得到相同最终结果。
根修后的独立终审还发现相同首拒缺口延伸到紧邻的 `canonical-array-validation`：缺 `id` 已可达该层后，先按
index 遇见 missing 与先全局查 duplicate/unsorted 的实现仍可能给出不同 reason，若不一并处理只是在层间转移
缺陷。

**反复性与根因**：S 的潜在冲突由 `b5c3838` 同时引入 required `id` 与 delete-`id` witness，`d4fb19f` 再冻结
typed-before-set 的稳定错误后变成显式互斥；这复发了 `ce57a43` 已修的“raw float 未通过 scan 却被拿来见证
version dispatcher”跨层可达性问题。旧 `169d2bc` 的 canonicalizer 正是按宿主 `Mapping.items()` 立即递归、
最后才 `sort_keys`，而 `ce57a43` 重建 direct preflight 时只继承资源预算，没有继承 `37ab25c` 对 raw scan 的
确定性首拒。nominal 见证则是第三次出现“错误实现也能保持负例为 reject”：`1304872` 已把全局未知 root
version 改为 known-in-other-root 差集，`635ce5d` 又把不存在的 `/v2` domain literal 改为已登记 `/v1`
literal-in-wrong-slot，本轮虽推广了差集量词，却遗漏了 tuple/shape masking。共同根因不是三个字符串写错，而是
目标 guard、前置层和最终外层拒绝分开维护，缺少“前层可达 + 单轴 mutation + guard mutant 必须改变结果”的
统一判别门。

**根因修复**：§17.3 现要求每个 set key component 显式选择唯一缺失 owner。S 的 `kind` 保持
`typed-shape-required`，`id` 改为 shape 可选但存在时必须为 signed integer，并由
`set-extractor-required` 拥有最终必填性；因此删 `kind` 唯一为 typed-invalid，删 `id` 则先通过 typed shape、
再唯一为 set-key-missing，既不放宽最终合法 set 也不改既有正例 bytes。direct preflight 固定为有界
depth-first preorder：array 按 index，object 先做顺序无关 key admission，再按 Unicode scalar key order 访问
value；node/string/key/member/cycle 的本地顺序也已冻结，并以 `D1/D2 × 两种相反宿主插入顺序` 固定
type-invalid 与 non-nfc 的唯一首拒；`A1/A2`、`K1`、`U1` 又分别淘汰 array 全局 reason priority、坏 key
first-seen 返回和 preflight 私用 UTF-16 comparator。set validator 复用同一 canonical path 顺序，固定
outer-before-nested、item index、component declaration 与前项比较；`S-order-1/2/3` 形成
missing→duplicate→unsorted→missing 的多缺陷判别环，任何固定全局 reason priority 至少失败一项。

§17.4 新增所有 guard witness 共用的 reachability/mutation-killing 规则，并把 nominal 隔离从容易被外层拒绝
遮蔽的最终 error 改为 conformance-only `M(T,l)` membership 投影。stage 与
`param-key@protocol-reason` 现在都有 target positive、已登记异 namespace source literal 及 target reject 三项
直接断言；完整 envelope/params 的拒绝只算二级集成检查，不能冒充 allowlist 隔离证据。digest family 继续依靠
typed provenance，而不是错误套用 string registry membership。

**范围判断与外部状态**：前两项落在已关闭 #126 的 §17.3，但直接决定 #127 §17.4 是否能给出唯一、可执行的
stable error，属于必要跨叶一致性修复；第三项完全属于 #127。改动只触及
`managed-local-llm-design.md` 的 canonical/set/error 事实源和本进度，没有改变资源数值、合法 canonical bytes、
既有 stage/reason、业务 root/domain、schema、CLI、business error 表，也没有进入 #128、独立 oracle 治理、
实现、测试或 fixture；`M(T,l)` 只是把生产 nominal guard 直接暴露给 conformance 的设计投影，没有定义产品 API 或实现，
不属于不必要范围膨胀。旧 candidate 已由 `b7771f4` 撤销，`known-issues.md` 没有活动 D0 条目，故不建立
重复台账。本轮未修改 GitHub Issue/依赖或其他远端状态；提交、push 与 CI 证据以本次 Git 交付记录为准。

**验证**：目标两文档的 `typos`、Markdown link/index、secret scan、`git diff --check` 与 scoped pre-commit
全部通过，pre-commit 的文档、secret 与商业许可门均为 `Passed`，代码/前端 hooks 按 docs-only 路径正确跳过。
Python 复算 `U+E000=57344 < U+1F600=128512` 且 combining twin 非 NFC；Node 同样复算 code point，却证明
默认 UTF-16 sort 会把 U+1F600 放在 U+E000 前，故 U1 能真实淘汰该 mutant。三路独立只读终审分别覆盖
前层可达/stable mapping、全部 traversal/mutation-killing vectors，以及历史/M 独立性/范围；终审曾继续发现
set 同层与 array/key/Unicode 三类残留，修复后重复审计最终一致 `PASS`，未留 P1/P2。

## 2026-09-02 · #127 安全标量、稳定错误与未知值归一根修

**开工与交付结论**：推进 [#127](https://github.com/lyty1997/DocRestore-pro/issues/127) 的 docs-only 设计叶子。
远端只读回查确认它仍为 `OPEN`、原生父项为 #115、唯一 `blocked by` 为已关闭 #124，并直接 blocking 开放的
#128；#128 的 `#125 closed + #126 closed + #127 open` AND gate 当前只剩 #127 这一项 active blocker，故
已满足开工条件。§17.4 现冻结公共 scalar grammar、stable protocol error record、中央 spec/params registry、
三类 category、source-role 投影、深度不可变/确定性 bytes、未知值总函数归一及非泄漏审计表面；§17 总导航与
§11.4 只做必要引用和 action/params owner 消歧。

**协议与 vectors**：schema/version integer、root、domain、registry key/canonical algorithm、reason、stage、
error action、enum/param key、business code、opaque ID、SHA-256、nonnegative revision/count 与 strict boolean
均有完整字符集、segment、大小写、min/max 及 at/+1/非法字符 vectors；root/domain 的 derived total cap 不被
重复伪装成独立覆盖轴。grammar PASS 不等于 registry/provenance PASS，known-in-other-namespace 矩阵用已登记
canonical algorithm、domain key、reason、action 与 digest nominal type 互换，淘汰共用 allowlist/alias。
stable error 恰有六个 required closed field，canonical order 固定；当前 protocol specs 全部 empty params，
保守 grammar maxima 下 record 精确上界为 327 bytes、depth 1、7 nodes、6 members。三个 params shape 只有
`empty`、`protocol-reason`、`revision-conflict`，不存在 allowed-key subset、自由 string 或嵌套旁路。

**category 与不可二次失败**：入口在首 byte/value 前固定
`external-document | invocation | runtime-owned` source role，分别投影到
`contract-invalid | invocation-invalid | internal-failure`，所以相同 raw/parser reason 在用户 document、CLI
invocation 与损坏 registry/cache 上不会错误归责。producer 只能以 trusted spec ID 构造，未知 spec、非法
override 或 params 错误直接返回预验证 `protocol-error-construction-failed` singleton；consumer 则按冻结顺序
区分 envelope-invalid 与 params-invalid。durable transition 以
`layer|before|after × grammar-safe/空白/slash/backslash/LF/NUL/65与257字符/null/bool/int/array/object` 的 42 项
矩阵证明所有危险 observation 都得到逐字节相同 `protocol-state-unknown`，且 raw value 的原文、长度、截断、
basename、escape、base64、hash/HMAC 或异常类型均不能进入 wire、HTTP detail、状态、日志、audit 或 doctor。

**反复性与根因**：历史 `169d2bc` 把通用 regex-safe string、浅可变 params 与 error construction 混在一起；
R1-09 后的 `a882d5f` 只给 saga 单入口补 unknown sentinel，R2-01 后的 `9c59acb` 又只补 MappingProxy，
`1cda946` 仍把 raw transition before/after 拼进 `phase`，最终 R4-12 证明含空白、路径字符或超长值会在构造
稳定错误时二次抛 Pydantic `ValidationError`。`b8f25c7` 曾物化这些 witness，但整套旧 candidate/WIT 已由
`b7771f4` 撤销。共同根因是 unknown normalization、spec 派生和 deep-freeze 分散，合法迁移正例又从未攻击
错误构造本身；本轮以“先总函数归类、再静态构造”的跨入口协议收口，而非再补一个状态 sentinel/catch。

**范围判断与外部状态**：本轮只新增 `managed-local-llm-design.md` §17.4、最小对齐 §17 导航/§11.4，并更新
本进度；没有枚举/改变 `LOCAL_LLM_*` 业务 code/HTTP 全表，没有进入 parser、状态机业务语义、§17.2 数值、
§17.3 bytes 算法、#128 root/context、Draft/schema、CLI I/O/output/exit、oracle、实现、测试或 fixture，不是
不必要范围膨胀。
`known-issues.md` 无活动 D0 条目是旧实现撤销后的正确状态，本轮不建立重复台账。GitHub 仅做只读关系核验，
未评论、改标签/负责人/关系或关闭 Issue。开工时同文件尚有 #126 post-close 修订，现已先拆为独立提交
`635ce5d`；#127 只承载本标题/§17.4 与最小引用对齐，没有把 #126 历史补丁混入本次交付。

**验证**：Python 与 Node 独立复算 root/domain/key/reason/stage/action/code/opaque 最大值和 stable error
上界，结果逐项一致为 `128/160/96/96/64/64/96/128/327`；error 结构计数复核为 depth 1、7 nodes、6
members。目标两文档的 `typos`、Markdown link/index、secret scan、`git diff --check` 与 scoped pre-commit
全部通过，后者的文档、secret 与商业许可门均为 `Passed`。三路独立只读终审分别覆盖 error/source-role
闭合、grammar/算术/nominal namespaces 以及历史/远端/范围，最终均为 `PASS`，未留 P1/P2。本文档级 PASS
不替代后续对精确提交/CI 的正式验收，也不提前关闭 #127。该判断只是 `d4fb19f` 当时的历史快照，已被上方
2026-09-03 follow-up 的三条可判别反例推翻；当前状态以上方根修及其重新验证为准。

## 2026-09-02 · #126 post-close review 的入口矩阵与 domain selector 根修

**复核结论**：post-close review 的两条 P2 都是真实缺陷。§17.3 虽要求 composite 对完整
`{domain,payload}` envelope 计 typed/output 预算，follow-up 新增的 at/+1 表却没有把 bare canonical 与
composite 两种入口分开；`nest(64)`、`arr(1,048,575)`、`obj(262,144)` 作为 payload 包装后分别变成 depth
`65`、`1,048,578` nodes、`262,146` members，和“at-limit 必须接受”冲突。domain 反例又把未登记 `/v2`
literal 放入 key slot；同时接受正规 key 与**已登记** `/v1` literal alias 的错误实现仍会拒绝 `/v2`，因而能
通过现有 vectors。两条都不是实现偏好，错误实现可以违反正文却保持既有向量全绿。

**反复性与共同根因**：资源缺口由 `ce57a43` 同一轮 direct typed 预算修复引入，说明只补“完整 envelope
也计数”的正文、再照抄 bare raw 数值，没有闭合 `bare | composite × budget axis`；domain 缺口来自
`b5c3838` 的首版向量，并复发 `1304872` 已处理的“用全局未知值无法证明 nominal axis 隔离”模式。#124 当时
已因全局未知 root version 无法淘汰跨 root allowlist，改为 `R × (U − V(r))` known-but-wrong-axis 门。本轮共同
根因仍是全称谓词与手写 witness 分开维护，没有从入口变换和 registry 当前 snapshot 推导正交判别矩阵；不是
分别漏减两个 node 或写错一个版本尾缀。

**根因修复**：§17.3 现把 bare canonical 与 conformance composite 拆成两张独立矩阵。对当前登记 domain，
完整 `E(P)` 相对 payload 固定增加 `1` depth、`2` nodes、`2` members 与 `66` canonical bytes，并据此物化
depth `nest(63/64)`、node `arr(1,048,573/1,048,574)`、member `obj(262,142/262,143)` 及完整 document
`67,108,864/67,108,865` bytes 的 composite at/+1；per-string/int64 也明确在两种入口分别执行。domain
selector 则对每个登记映射 `key → literal` 强制把**已登记 literal**放进 key slot 并拒绝；当前具体 `/v1`
witness 会淘汰 dual-entry alias，实现不能再靠拒绝不存在的 `/v2` 假通过，也没有为测试凭空登记 fake domain。

**范围判断**：两项都直接属于 #126 拥有的 canonical/composite 预算与 digest-domain dispatch vectors，修复
只修改 §17.3 和必要进度事实源；未改变 §17.2 数值、既有 reason/domain、业务 root/payload、#127 error
envelope、schema、CLI、oracle、实现或测试，不是不必要范围膨胀。#126 的关闭与依赖关系是既成远端事实，
本轮没有评论、重开、关闭或修改任何 GitHub Issue/关系；本地修订尚未提交或 push。

**验证**：wrapper 与六条 composite 预算轴由 Python、Node 和独立向量审计分别复算一致；除上述 headline
数值外，depth/node/member plus-one 的其他结构与输出预算均合法，string envelope 精确为 `16,777,284`/
`50,331,716` bytes，output vectors 均为 `7` nodes、`2` members、depth `2`。目标文档 `typos`、Markdown
链接、secret scan、`git diff --check` 与 scoped pre-commit 全部通过，后者的文档、secret、商业许可门均为
`Passed`。三路独立只读终审分别复核规范、历史/范围和完整算术，最终一致 `PASS`，未留 P1/P2。

## 2026-09-02 · #126 正式验收收口并保留 #128 AND gate

**验收结论**：[#126 canonical JSON、数组语义与摘要域](https://github.com/lyty1997/DocRestore-pro/issues/126)
的唯一交付边界、五项必须谓词、正反例、完成定义与非目标逐项验收为 `PASS`；永久证据见
[#126 正式验收评论](https://github.com/lyty1997/DocRestore-pro/issues/126#issuecomment-5508203535)。主设计提交为
[`b5c3838`](https://github.com/lyty1997/DocRestore-pro/commit/b5c38388b7fb4bd29b7ced17eea890208935534c)，
follow-up 根修提交为
[`ce57a43`](https://github.com/lyty1997/DocRestore-pro/commit/ce57a43a8b2a31c738dcf1b4132d84a9104d7cd5)；精确
[push CI `33616967147`](https://github.com/lyty1997/DocRestore-pro/actions/runs/33616967147) 的 `headSha` 与后者
完全一致，run 为 `completed/success`，Quality、Diagram、Python 3.11、Android 四项 job 均为
`completed/success`。Issue 随后以 `completed` 关闭，远端回读关闭时间为 `2026-09-02T10:34:06Z`。

**完成定义复核**：§17.3 已完整冻结 closed canonical value 代数、NFC/scalar key comparator、逐字节 UTF-8/
escape/分隔符、sequence-default 与 descriptor-owned set、复合 key/missing/equal/nested 行为、registry-owned
versioned composite digest、exact-bytes digest 的 nominal 分型和非泄漏拒绝；公共 31/51/68/85/94-byte、
signed integer 两端、sequence 顺序差异及两类 digest 双向误用 vectors 均可由规范独立写出。follow-up 又以
113-byte OpenAI wire positive twin 关闭合法 non-NFC/fraction 被 canonical 误拒的问题，以唯一 raw float 首拒
关闭 §17.1/§17.2 冲突，并让 direct typed canonical 继承完整 tree/output 预算、alias/cycle 与 64 MiB at/+1。
三路独立只读审计最终一致为 `PASS`，其中向量审计执行 `49` 项独立检查。

**范围与根因**：两份交付相对 #125 基线只修改 `docs/zh/managed-local-llm-design.md` 与必要的本进度事实源；
未列 #108–#113 业务 domain/payload 全集，未定义后续 error envelope/schema/CLI/oracle，也未实现 serializer、
代码、测试或 fixture。§17.1 的小范围修订是 #124/#125 已冻结结果间的必要一致性纠错，没有新增 version
literal/reason、放宽 strict parser 或进入 #127，不属于无关范围膨胀。反复问题的共同根因已收口为 D0 raw
contract、internal typed canonical 与 OpenAI wire 三种表示混淆，以及分节验收缺少跨层组合复核，而非用
normalize、fixed-point 或单一长度判断继续打局部补丁。

**原生关系与外部状态复核**：#126 在父项 #115 的九个原生 Sub-issues 中已为 `closed`，唯一 `blocked by`
仍是已关闭 #124，唯一直接 `blocking` 仍是开放 #128；没有删除历史依赖边。#128 的原生 `blocked_by` 精确保留
`#125 closed + #126 closed + #127 open`，其 active blocker 因而只剩 #127，关闭 #126 没有提前放行 #128、
关闭 #115 或跳过 AND gate。远端只新增上述一条 PASS 评论并把 #126 以 completed 关闭；未修改标签、负责人、
milestone、父子关系或依赖边，无超时重试或不确定写入。

上述 `PASS` 是关闭当时的历史快照，后来被本页上方 post-close review 的两条可判别反例推翻；Issue 的关闭
动作仍是历史事实，但不能把该评论当成本轮修订已经验收的证据。

## 2026-09-02 · #126 follow-up review 的入口分层与 typed 预算根修

**复核结论**：后续 review 的一条 P1、两条 P2 都是真实缺陷。§7.5 把实际 OpenAI request object 直接送入
NFC-only/no-float canonical v1，会拒绝合法的 U+0065 U+0301 message 和 `0.7`/`0.95` sampling，normalize/
定点改写又会改变真实请求；§17.1 把 raw `1.0` 同时指定给 version dispatcher，而 §17.2 要求它更早在
bounded scan 终止；§17.3 的 direct typed adapter 只有“封闭/有限”字样，没有继承 depth/node/member/string
与总输出预算，仍可能先触发 recursion/OOM。三条都能以单轴输入重现，不是实现偏好或误报。

**反复性与共同根因**：`b99cec90` 已把 OpenAI wire object 误称为 canonical JSON，旧 `169d2bc` 仅用
`*_millionths` 局部避开 float，却仍让 non-NFC 用户正文落入 canonical 拒绝；同源 fixture 又只有 NFC 文本和
整数 sampling，没有合法 wire positive twin。随后 #124、#125 分别冻结 version dispatcher 与 raw parser，
却未做两层首次拒绝的笛卡尔复核；#125 把资源预算精确限定到 raw 路径后，#126 恢复 direct typed 入口时又
丢失“所有 canonical 调用共享有界 normalization”的跨 sibling 不变量。根因是把 D0 raw contract、internal
typed canonical material 与上游 OpenAI wire bytes 三种表示混为一体，并继续按小节独立验收，而非只漏一个
float 或 `max_depth` 条件。

**根因修复**：§7.5 现先冻结实际出站 immutable bytes `B`，以 exact-bytes SHA-256 得到 `H(B)`，socket 必须
发送同一份 `B`；request-body 独立 composite domain 只在 canonical-safe payload 中承诺 nominal `H(B)`，
不再 canonicalize 原始 message/float。fractional sampling 的 inference material 必须由后续 descriptor 登记
无损 typed 表示和到 wire token 的唯一映射，禁止复用历史比例或静默 round。§17.1 的 version 类型矩阵明确
只覆盖通过 strict scan 的六类 JSON value，删除不可达 float 分支，并固定 raw `1.0/1e0` 唯一为
`bounded-json-scan / protocol-json-float-forbidden`。§17.3 新增三入口表和统一 typed preflight：复用 §17.2
的 depth/node/member/per-string/int64 口径，完整 composite envelope 计数，canonical document 另以 64 MiB
为 inclusive 上限；无环 tree、alias occurrence 与 cycle 行为也已冻结，partial bytes/digest 不得发布。

**独立向量与范围判断**：新增四字符串 sequence 的 canonical 输出 at/+1，精确为 `67,108,864`/
`67,108,865` bytes，其他 node/member/string/depth 轴均合法；alias `[child,child]` 计 `5` nodes，self-cycle
拒绝。OpenAI boundary vector 保留 U+0065 U+0301 和两个 fraction，精确为 `113` bytes，hex 明示内容，
SHA-256 由 Node、GNU `sha256sum` 与 OpenSSL 独立复算为
`1c92f2510ce6788264f70392ba3b520f8ddb2d5224a02834bd7fd925b8fd76fe`。P1 与 typed 预算本来就在 #126 的
canonical/exact-digest 边界；float 首拒是已关闭 #124/#125 之间的必要一致性纠错，虽修改 §17.1，却没有新增
version 行为/reason、放宽 §17.2 或进入 #127 的 error envelope，因此是显式的跨叶修复，不是不必要范围膨胀。
本轮未定义业务 root/domain 全表、schema/CLI/oracle、实现或测试，也未修改 GitHub Issue/关系。

**验证**：目标两文档的 `typos`、Markdown 链接、secret scan、`git diff --check` 与 scoped pre-commit 全部
通过；pre-commit 的文档、secret 与商业许可门均为 `Passed`，非文档 hook 按路径正确跳过。三路独立只读终审
分别复核历史/范围、跨层首次拒绝和所有 bytes/预算算术，最终均为 `PASS`，未留 P1/P2。本轮仅形成未提交的
本地文档改动，没有 commit、push、Issue 评论/关闭或依赖关系写入。

## 2026-09-02 · #126 canonical JSON、数组语义与摘要域

**结论**：推进 [#126](https://github.com/lyty1997/DocRestore-pro/issues/126) 的 docs-only 设计叶子，在
`managed-local-llm-design.md` 新增 §17.3。canonical v1 现已冻结为封闭 JSON typed-value 代数、Unicode
17.0.0 NFC 只验证不修复、按 Unicode scalar sequence 排 object key、精确 UTF-8/escape/分隔符/零空白/零
末尾换行的逐字节算法；bool 与 integer 分型，float、非 string key、宿主类型和隐式 adapter 转换均不进入
值域。§7.1 的“数组排序”歧义已改为 sequence 默认保序，§7.5 的两处 `a | b | c` 摘要示意改为 §17.3
closed typed payload + versioned domain-separated envelope，并要求 inference/operation/request/cache-key
四类业务摘要各自登记独立 domain。

**数组与摘要边界**：canonicalizer 不重排任何 array。只有精确 root/version descriptor 完整登记的 array
slot 才是 set，且输入必须按登记 composite key 严格递增并拒绝 missing/equal key；nested array 不继承外层
set，业务 root 后续必须逐 slot 登记，公共层不猜字段、comparator 或业务 domain。composite digest 精确为
`SHA-256(canonical-v1({"domain": D, "payload": P}))`，domain 只能来自中央 registry 并自带 `/vN`；raw
exact-bytes SHA-256 使用独立语义/API，不 decode、canonicalize 或加 envelope。两类结果虽同为 64 个小写 hex，
typed field 不得混用或在 mismatch 后换算法兜底。本轮只登记 vector 专用
`managed-local-llm/canonical-conformance/v1`，未枚举 #108–#113 的业务 payload/domain。

**独立 vectors**：canonical 正例覆盖 null、空 object/array、typed zero、signed integer 两端、两种 sequence
次序、完整 escape、能区分 UTF-16 默认排序的 U+E000/U+1F600 key，以及 synthetic descriptor 下的预排序
set 和“首 component 相同、次 component 决胜”；单轴反例覆盖误排序 sequence、unsorted/duplicate/missing-key set、non-NFC、float、非 string key、
unsupported host type、错误 domain/version 和两类 digest 混用。94-byte composite envelope 先按规范手工
写定，再由 Node `crypto` 与 GNU `sha256sum` 独立复算为
`2d3b4bb599dc1f391198817304a85d69d583ae206d31314e4f289d7044c9060c`；顺序改为 `["a","b"]` 后独立值为
`e442e75c66e17cc989e074f42183feeafa89270d6013d461380aa106aa13a028`。exact `{}`、`{} + LF` 与
composite empty payload 也分别冻结不同 digest，预期值不来自 Python candidate/exporter。

**历史根因与范围**：旧 `169d2bc` 曾由 candidate 的 Python `json.dumps` 和 exporter 自行生成 expected
bytes，隐式接受 `Enum`/`BaseModel`/宿主 sequence，并允许任意 domain string；后续 WIT 又只系统化覆盖
parser 资源轴，未独立冻结 escape、array 或 digest envelope。这是“实现、golden 与 oracle 同源”的反复验收
根因，不是缺少一个局部 vector。本轮没有恢复旧代码/业务 domain 表，也未修改 §17.1/§17.2 的 version/raw
reason、后续稳定错误 envelope、root/schema/CLI/oracle、roadmap、known-issues、代码、测试或 fixture。

**DAG、验证与外部状态**：#126 唯一原生前置仍是已完成的 #124，自身继续直接 blocking #128；#128 的 AND
gate 仍为 `#125 closed + #126 open + #127 open`，本轮没有评论、关闭或修改任何 Issue/关系。文档改动已通过
`typos`、Markdown 链接、secret scan、`git diff --check` 与两文件 scoped pre-commit；独立只读复核
逐项复算全部 bytes/digest，并在补齐四 domain、lexicographic 次级 key、S shape/binding 和双向 digest 混用
后曾报告未留 P1/P2；该判断后来被本页上方 follow-up review 的入口/跨层反例推翻，以新条目为准。未读取、
复制或上传用户图书、客户内容、模型或运行时数据。#126 保持开放，待提交/push 与后续正式验收。

## 2026-09-02 · #125 正式验收收口并保留 #128 AND gate

**验收结论**：[#125 strict JSON 资源预算与拒绝层](https://github.com/lyty1997/DocRestore-pro/issues/125)
完成定义逐项验收为 `PASS`；永久证据见
[#125 验收评论](https://github.com/lyty1997/DocRestore-pro/issues/125#issuecomment-5503878392)。交付提交为
[`37ab25c`](https://github.com/lyty1997/DocRestore-pro/commit/37ab25c30e9de75b6ca08014078d66a90034b34c)，
精确 [push CI `33582237674`](https://github.com/lyty1997/DocRestore-pro/actions/runs/33582237674) 的
`headSha` 与该提交一致，run 为 `completed/success`，Diagram、Python 3.11、Quality、Android 四项 job 均为
`completed/success`。Issue 随后以 `completed` 正式关闭，远端回读为 `CLOSED`，关闭时间为
`2026-09-02T03:28:44Z`。

**完成定义与范围复核**：§17.2 已同时冻结精确数值/单位、root/depth/node/member/key/array/string/integer
计数、decode 前 raw byte gate、解析后层次、固定非泄漏 `protocol-json-*` reason，以及最小/at/plus-one 与
小型单轴反例；用户已确认提高容量，图书源文件/完整正文仍走文件、页/chunk、摘要或受管引用而不内嵌为无界
JSON。提交只修改允许的 `managed-local-llm-design.md` 与当轮 `progress.md`；未规定 canonical output bytes，
未修改错误 envelope、root/schema/CLI/oracle、roadmap、代码、测试或 fixture。历史 `169d2bc` 只保留为失败
证据，没有恢复旧数值或递归 parser 为规范。

**原生关系复核**：#125 在父项 #115 的原生 Sub-issues 中已为 `closed`；自身唯一 `blocked by` 仍是已关闭的
#124，唯一直接 blocking 仍是开放的 #128。#128 的原生 `blocked_by` 精确保持为 `#125 closed + #126 open +
#127 open`，因此关闭 #125 只满足三项 AND gate 中的一项，没有删除依赖边或提前放行 #128。#126、#127 可
继续并行推进，#115/#128 及其后续节点均未关闭。

**外部状态与边界**：远端只新增一条 #125 PASS 评论并将该 Issue 以 completed 关闭；未修改标签、负责人、
milestone、父子关系或依赖边。关闭后逐项回读 Issue、父项 Sub-issues、#125 双向 dependencies 与 #128
`blocked_by` 均成功，无超时重试或不确定写入。本轮验收未修改设计、代码、schema、fixture、CLI 或 oracle，
未读取、复制或上传用户图书、客户内容、模型或运行时数据。

## 2026-09-02 · #125 strict JSON 输入预算与拒绝层

**结论与产品取舍**：完成 [#125](https://github.com/lyty1997/DocRestore-pro/issues/125) 的 docs-only 本地设计
边界。用户考虑纸书/图书批量录入后明确要求提高容量；§17.2 最终冻结单份 raw JSON 为 64 MiB、root depth
从 `0` 起且最大 `64`、value node 为 `1,048,576`、全文 object member 为 `262,144`、单个 key/value string
为 `16,777,216` 个 Unicode scalar value 且 strict UTF-8 不超过 48 MiB，integer 保持 signed 64-bit。node
计 root/container/scalar value 而不计 key，member 跨所有嵌套 object 累加，array item 只按 value node 计；
调用方不得按入口/root 覆盖这些数值。

**图书容量的根因边界**：提高协议上限不等于把整本书塞入 JSON。照片、PDF/PPTX、逐页 OCR、完整
Markdown、图片和知识库正文仍走文件、页/chunk、摘要或受管引用；源文件与最终文档可以超过 64 MiB，未来
内容 root 也必须按 operation token/chunk 预算分块。这样同时保留大规模录入能力和可审计的 parser 内存面，
避免用继续调高 recursion、单字符串或无界 DOM 掩盖错误的数据面设计。图书页数不会要求更深对象或更宽整数，
因此 depth 64 与 signed 64-bit 没有随容量误放宽。

**拒绝协议与见证**：首次拒绝顺序固定为 `raw-byte-gate → encoding-gate → bounded-json-scan → version →
typed → semantic → canonical`；byte cap 在 UTF-8 decode 前执行，其余预算在完整物化前执行，不依赖 Python
recursion、Pydantic、`MemoryError` 或 OOM。稳定 `protocol-json-*` reason 覆盖 raw plus-one、BOM、invalid/
truncated UTF-8、truncated JSON、depth/node/member、任意深度 duplicate、孤立 surrogate、string code-point/
byte、non-NFC、float、NaN/Infinity 与 signed integer overflow，且不携带 key/value/path/raw bytes/底层异常。
NFC 判定固定使用 Unicode 17.0.0 / UAX #15 Revision 57 数据，不随宿主 Python/Unicode database 漂移；raw
parser 不拒绝 unknown field，closed typed schema 才拥有该分类。五类预算分别冻结最小、at-limit 和只让目标
轴越界的 plus-one generator，小型单轴反例另逐项给出唯一 stage/reason。

**反复性、历史与范围判断**：历史 `169d2bc` 曾使用 16 MiB、depth 64、100,000 nodes 和 8 Mi character 等
Python 常量，但没有独立 member/string-byte 预算、完整计数算法或稳定 reason，并在 `json.loads` 后递归遍历，
会让语言 recursion/异常文本先于协议拒绝；旧数值和实现只保留为失败证据，不恢复为规范。此次用一份计数表、
一份拒绝表和生成式边界矩阵共同拥有全称谓词，针对的是旧 #78 多轮 review 中“正文要求与手写 witness 漂移”
的根因。只新增 strict JSON 小节并修正 §7.1、§14.2、§17 直接导航；没有修改 canonical、错误 envelope、
root/schema/CLI/oracle、roadmap、代码、测试或 fixture，不属于不必要的范围膨胀。

**验证与外部状态**：`typos docs/zh/managed-local-llm-design.md docs/zh/progress.md`、
`python3 scripts/check_docs_links.py`、`python3 scripts/check_secrets.py` 与 `git diff --check` 均退出 0；独立算术
复核确认 raw、node、member、string code-point/byte 的 at/plus-one 构造彼此仍在其他公共预算内；changed-files
`pre-commit` 的 typos、secret、文档链接/索引与商业许可边界全部通过，其余非文档 hook 按路径正确跳过。
GitHub 只读确认 #125 为 OPEN 且前置 #124 为 CLOSED；未修改 Issue、父子/依赖、标签、负责人或 milestone，
#125 等待本地变更审查、提交后再正式收口。未读取、复制或上传用户图书、客户内容、模型或运行时数据。

## 2026-09-01 · #124 正式收口并放行并行设计叶子

**结论**：[#124 契约族、版本与升级规则](https://github.com/lyty1997/DocRestore-pro/issues/124) 已在
完成证据评论中记录明确 `PASS`，随后以 `completed` 正式关闭。交付已由
[#133](https://github.com/lyty1997/DocRestore-pro/pull/133) 合入 `main`，merge commit 为
`8edd14a7d0c5924df9b1ab6d3176cfbbf72a80cb`；对应
[main CI](https://github.com/lyty1997/DocRestore-pro/actions/runs/33503377694) 为
`completed / success`，Quality、Python 3.11、Diagram 与 Android 四项 job 全部成功。

**原生关系复核**：#124 在父项 #115 的原生 Sub-issues 中为 `closed`，自身无 `blocked by`，并继续原生
blocking #125、#126、#127。三项各自的唯一原生前置仍精确指向 #124，但该前置状态现为 `closed`，因此均已
解除执行阻塞；没有删除依赖边来伪造放行。#128 仍由 #125、#126、#127 三项 AND 阻塞，收口路径没有提前
跨层放行。首次并发反查时只有 #126 的 dependency 读取遇到一次 TLS handshake timeout；确认其他端点成功后
仅重读该端点并取得同样的 `#124 closed` 结果，没有重复任何写操作。

**外部状态与边界**：远端只新增一条 #124 完成证据评论并把 Issue 关闭为 completed；未改变标签、负责人、
milestone、父子关系或依赖边，也未关闭 #115/#125–#128。未修改设计、代码、schema、fixture、CLI 或用户
内容；下一项可从已放行的 #125、#126、#127 中选择，顺序执行时优先 #125。

## 2026-09-01 · #124 follow-up review 的版本矩阵与 Python 发行身份根修

**复核结论**：后续 review 的五条 P2 都有真实缺陷依据。质量脚本用 `PYTHONPATH` 置顶当前 source 后，
`importlib.metadata` 仍可选中旧 checkout 的 `.dist-info`；本机证据同时出现当前
`backend/docrestore/__init__.py`、旧 PEP 610 editable origin、碰巧相同的 `1.0.0` version 和缺失的
`runtime-host` entry point。设计侧则确实把 `.llm_cache/v2` 目录名误写成 cache root 的
`schema_version=2`；稳定拒绝表只用全局未知 `3` 测 root version，又由 `*-dispatch` 缩写漏掉 root 类型错误，
并把 canonical 排除在跨轴冒充向量之外。

**反复性与根因**：质量污染是 2026-07-10 起旧问题的第二个解析面。`121db4e` 只约束 module finder，上一轮
review 又据 `docrestore.__file__` 误判为已经根修；根因是把 Python package identity 简化成 import path，
没有同时核对独立的 distribution metadata/entry-point identity。协议四条则是 #124 连续第二轮出现“正文
全称量词正确、手写反例子集不完整”，与旧 #78 四轮 review 的谓词/见证漂移同源；另把 cache layout 名当
公共 schema 版本，说明版本 provenance 没有坚持“只能由 registry 显式登记”。

**根因修复**：新增 `scripts/check_python_checkout.py`，在 pytest 前联合验证当前 module 文件、PEP 610
editable origin、`pyproject.toml` 与 distribution 的 name/version、以及 `project.scripts` 与
`console_scripts`；任一不一致就阻止 pytest，并给出同一解释器的重新安装命令。§7.5 明确 cache `v2`/`schema`
不是公共 root/version；§17.1 以五轴 owner/类型/dispatcher 表驱动统一 mutation 矩阵，完整量化五个 missing、
`5 × 4` 个 axis-mismatch、四个 integer 轴与 canonical 的类型族及未知 literal。root registry 另冻结
`R × (U − V(r))` 完备拒绝门，首次出现只属于另一 root 的版本时必须同变更物化具体
`root-dispatch / protocol-version-unsupported` vector。

**范围判断与验证**：五项均在 #124 协议事实源或质量门禁唯一入口内，不是不必要的范围膨胀；但为当前矩阵
凭空登记 cache v2/fake v2 root 会改写业务契约，属于范围膨胀，故当前诚实记录 `U={1}`，只冻结未来 registry
变为异版本集合时的强制门。新增门禁纯逻辑回归 `9 passed`；两份 Python 文件的 strict mypy 与 Ruff 通过，
`bash -n scripts/check_quality.sh` 通过。真实旧 editable 环境被 preflight 精确拒绝为 origin 与 entry-point
漂移，且没有继续产生混合 pytest 结果；changed-files `pre-commit` 的全仓 strict mypy、Ruff、typos、secret、
文档链接和商业许可门全部通过。当前机器未重新 editable install，故不把完整 `check_quality.sh`/pytest 写成
通过；这正是新门应暴露的环境前置。没有修改全局 Python 安装、用户内容、运行时数据或远端 Issue。

## 2026-09-01 · #124 review 缺陷复核与质量台账根因收口

**复核结论**：review 的两条 P2 均为真实缺陷。§17.1 虽要求 `canonical_algorithm` 必须是 JSON string，
但稳定拒绝表只覆盖字段缺失和未知 string；`protocol-version-type-invalid` 原行又只量化 integer 版本轴，
因此非 string canonical 值确实可能被不同实现归为 type-invalid、unsupported 或更晚层错误。另一方面，
`scripts/check_quality.sh` 已在 `121db4e` 把 source import 绑定当前 checkout，但唯一已知问题台账仍把该步骤
描述为裸 `pytest`，并保留“失败可忽略”的旧指引，足以把真实回归误判为机器噪声。

**反复性与根因**：canonical 的具体错误类型不是同一行历史修复的 literal regression，但它重现了旧 #78
四轮 review 后已经确认的谓词完备性问题：类型 MUST 与单轴反例分开维护，首版表只展开四类 integer 轴，
没有先按所有 JSON 类型族穷举唯一 string 轴。pytest 环境污染则从 2026-07-10 起被多轮任务用命令级
`PYTHONPATH=backend` 反复绕开，统一入口直到 `121db4e` 才根修；修复说明却只写入 WIT-03 批次，没有关闭
原始问题 owner。`b7771f4` 撤销 WIT 资产时保留通用脚本修复、删除批次说明，于是旧指引重新成为唯一当前
口径。根因是跨轴分类没有统一决策顺序，以及通用门禁不变量错误依附于可撤销功能记录，而不是需要新的局部
pytest 绕法。

**修复**：§17.1 现冻结“字段缺失/跨轴冒充 → 精确 JSON 类型 → 已登记 literal”的 dispatcher 分类顺序；
`protocol-version-type-invalid` 明确同时覆盖 integer 与 canonical string 轴。integer 轴的非类型 vector 完整
覆盖 boolean/string/float/null/array/object，canonical 轴完整覆盖 integer/float/boolean/null/array/object，
均在所属 dispatcher 首次且唯一拒绝；类型正确但未知的 canonical string 才是 unsupported。已知问题原条目
改为“已修复”，删除机器特定命令与可忽略失败指引，并把 `python -I` watchdog/benchmark 情况保留为相关但
独立边界。当轮只验证了 module source，尚未识别 distribution metadata/entry-point 是独立解析面；该结论已由
上方 follow-up review 纠正并完成根修。

**验证与边界**：`bash -n scripts/check_quality.sh` 通过；显式把当前 `backend` 放在旧 checkout 之前时，
`docrestore.__file__` 解析到当前仓库，`python3 -m pytest --tb=short -q tests/test_models.py` 为 `16 passed`。
`typos`、Markdown 链接、secret scan 与 `git diff --check` 均通过。本轮只修改设计、已知问题和进度文档，
未修改脚本、代码、测试、schema 或 fixture，未运行完整 Python suite，未读取用户内容，也未修改远端
Issue。

## 2026-09-01 · #124 契约族、版本与升级规则

**结论**：完成 [#124](https://github.com/lyty1997/DocRestore-pro/issues/124) 的 docs-only 设计边界。在
[托管本地 LLM L1 详细设计](managed-local-llm-design.md)新增 §17 公共机器协议及 §17.1 版本小节，分别冻结
contract document root、validation envelope、schema bundle、canonical algorithm 与 CLI protocol 五个独立
版本轴。document 以 `(root_name, schema_version)` 精确派发，新 D0.1 root 从 integer `1` 开始；managed
cache 的 `v2` 只是内部 layout 名，不登记 public root/version。envelope/bundle/CLI 当前 literal 均为 integer `1`，canonical
当前 literal 为 `docrestore-canonical-json-v1`。所有字段必填且严格类型，未知值、bool/数字字符串、跨轴版本
冒用和“当前最新”推断都在所属 dispatcher fail-closed。

**升级与所有权**：冻结 root shape/语义、validation 编排、bundle 结构、canonical bytes、digest domain 和
CLI I/O/退出语义各自的最小升版集合；closed root 新增可选字段也必须升 root version，同版本实现只有在
accept/reject、首次拒绝阶段、稳定 reason 和 machine bytes 全部不变时才合法。`root_name`、versioned digest
domain 与 `reason_code` 分别归单一 registry owner，调用方不得复制枚举或自行拼接。正例覆盖五类当前
literal、旧 reader 的精确已知版本和同版本实现；单轴反例固定 `*-dispatch` / `canonical-conformance` 与
`protocol-version-*`、`protocol-root-unknown`、`protocol-canonical-byte-drift`、
`protocol-digest-domain-unknown`。§7.1、§11.3–§11.4 与 §15 D0 仅做直接导航对齐；roadmap 未改。

**独立依据与历史边界**：[RFC 8259](https://www.rfc-editor.org/rfc/rfc8259)和
[JSON Schema Draft 2020-12 Core](https://json-schema.org/draft/2020-12/json-schema-core)只作为 JSON 类型、
UTF-8、instance/dialect 通用依据，不替代项目版本策略。历史 `169d2bc` 不作为规范来源：未采纳全局
`CONTRACT_SCHEMA_VERSION`、root 名重复 `_v1`、历史 bundle `$id` 或 CLI 行为；只采用
`docrestore-canonical-json-v1`，独立理由是它明确产品域、非 JCS 自定义规则和 bytes 级升级点。

**验证与边界**：`typos docs/zh/managed-local-llm-design.md docs/zh/managed-local-llm-roadmap.md
docs/zh/progress.md`、`python3 scripts/check_docs_links.py`、`python3 scripts/check_secrets.py` 和
`git diff --check` 均退出 0。本轮未修改代码、测试、schema、fixture、脚本或 roadmap，未下载/启动模型，
未读取、复制或上传用户内容。GitHub 只读核对 #124、父项 #115 与后续 #125–#132；未修改 Issue 状态、标签、
负责人、父子或依赖，#124 继续保持 OPEN，等待本地改动进入审查/提交后再收口远端状态。

## 2026-09-01 · #115 细分公共机器协议设计包

**结论**：原 [#115](https://github.com/lyty1997/DocRestore-pro/issues/115) 同时要求冻结版本、资源预算、
canonical bytes、稳定错误、验证 envelope、schema、CLI 和 oracle 治理，仍超过单一设计 PR；现已从 leaf
改为 package，并新增 9 个原生 Sub-issues：[#124 版本与升级规则](https://github.com/lyty1997/DocRestore-pro/issues/124)、
[#125 strict JSON 资源预算](https://github.com/lyty1997/DocRestore-pro/issues/125)、
[#126 canonical/数组/摘要域](https://github.com/lyty1997/DocRestore-pro/issues/126)、
[#127 安全标量/稳定错误](https://github.com/lyty1997/DocRestore-pro/issues/127)、
[#128 root/context/验证层](https://github.com/lyty1997/DocRestore-pro/issues/128)、
[#129 Draft bundle/byte-drift](https://github.com/lyty1997/DocRestore-pro/issues/129)、
[#130 CLI 输入输出/退出码](https://github.com/lyty1997/DocRestore-pro/issues/130)、
[#131 oracle 所有权/变更协议](https://github.com/lyty1997/DocRestore-pro/issues/131) 和
[#132 设计冻结验收 gate](https://github.com/lyty1997/DocRestore-pro/issues/132)。#124–#131 均为 docs-only
design leaf，只拥有指定公共协议小节；#132 除 GitHub 审计和 progress 外不得修改设计。

**原生 DAG 与收口**：展开 #115 共 10 个节点，最小直接边为
`#124 → (#125,#126,#127) → #128 → (#129,#130) → #131 → #132 → #115`，共 12 条且无环；拓扑层次为
`[#124] → [#125,#126,#127] → [#128] → [#129,#130] → [#131] → [#132] → [#115]`。#115 已被 #132
原生阻塞，既有 `#115 → #116` 保持不变；只有 #132 记录无 TBD、无隐含默认且全部文档门通过的明确
`PASS` 后，#115 才能关闭并放行独立 oracle 物化。当前唯一无 blocker 的最深层事项是 #124。

**远端复核与边界**：GitHub 返回 #115 的 Sub-issues 精确为 #124–#132，九项均为 `OPEN`、唯一父项
#115，逐项 `blocked_by` 为 `[]`、`[124]`、`[124]`、`[124]`、`[125,126,127]`、`[128]`、
`[128]`、`[129,130]`、`[131]`；#115 为 `[132]`，#116 仍为 `[115]`。首次并发反查时权限自动审查
超时且未返回读取结果，随后改为串行只读核验；没有重复任何父子/依赖写操作。审计记录见
[#115 评论](https://github.com/lyty1997/DocRestore-pro/issues/115#issuecomment-5489670468)。本轮没有开始
#124、没有修改设计正文/roadmap、fixture、schema、CLI 或代码，也未读取、复制或上传用户内容。

## 2026-09-01 · #107 第二层拆解与公共协议收口门

**结论**：把 [#107 契约协议/独立 oracle](https://github.com/lyty1997/DocRestore-pro/issues/107) 拆成 9 个
PR 规模的原生 Sub-issues：[#115 公共协议与数值设计冻结](https://github.com/lyty1997/DocRestore-pro/issues/115)、
[#116 独立 protocol oracle](https://github.com/lyty1997/DocRestore-pro/issues/116)、
[#117 安全标量与稳定错误](https://github.com/lyty1997/DocRestore-pro/issues/117)、
[#118 有界 strict JSON](https://github.com/lyty1997/DocRestore-pro/issues/118)、
[#119 canonical JSON/域分离摘要](https://github.com/lyty1997/DocRestore-pro/issues/119)、
[#120 root/envelope/分层验证](https://github.com/lyty1997/DocRestore-pro/issues/120)、
[#121 Draft 2020-12/schema byte-drift](https://github.com/lyty1997/DocRestore-pro/issues/121)、
[#122 机器验证 CLI/绑定分派](https://github.com/lyty1997/DocRestore-pro/issues/122) 和
[#123 公共协议独立验收](https://github.com/lyty1997/DocRestore-pro/issues/123)。每个 leaf 正文均固定允许路径、
设计谓词、合法正例、单轴反例、独立 oracle 来源、完成命令与非目标；#123 是只允许 `PASS` 关闭的 gate。

**根因与执行顺序**：当前设计虽要求“有界 strict JSON”和稳定 CLI，却尚未冻结精确资源上限、root/context
envelope 与机器退出协议；旧 `169d2bc` 的实现常量不能反向成为规范。因此当轮把唯一入口 #115 定义为
纯设计 leaf（其后按上方记录继续拆为 package），随后才允许 #116 以不导入 production 的人工预期建立
oracle；候选原语必须在 oracle 后实现。该轮仅拆解，没有自动开始 #115，也未修改设计、fixture、schema
或代码；当轮唯一无 blocker 的 #107 子项是 #115。

**原生 DAG 与收口**：10 个展开节点的最小直接边为 `#115 → #116 → #117 → (#118, #119)`、
`#118/#119 → #120 → #121 → #122 → #123 → #107`，共 10 条边且无环；拓扑层次为
`[#115] → [#116] → [#117] → [#118,#119] → [#120] → [#121] → [#122] → [#123] → [#107]`。
#107 已被 #123 原生阻塞；既有 `#107 → (#108,#109,#110)` 保持不变，普通 leaf 关闭不会提前放行后续语义包。

**远端复核与边界**：GitHub 返回 #107 的 Sub-issues 精确为 #115–#123，九项均为 `OPEN`、唯一父项 #107，
逐项 `blocked_by` 精确为 `[]`、`[115]`、`[116]`、`[117]`、`[117]`、`[118,119]`、`[120]`、`[121]`、
`[122]`；#107 的 `blocked_by=[123]`，#108/#109/#110 仍各为 `[107]`。首次读取 Sub-issues 列表遇到一次
TLS handshake timeout；确认其他读取成功后只重读失败端点并取得上述完整结果，没有重复任何写操作。审计记录见
[#107 评论](https://github.com/lyty1997/DocRestore-pro/issues/107#issuecomment-5489058070)。未读取、复制或上传
用户内容；外部状态仅为私有 GitHub Issue、父子、依赖和审计评论。

## 2026-09-01 · #78 第一层重新拆分与原生收口门

**结论**：把重新打开的 [#78](https://github.com/lyty1997/DocRestore-pro/issues/78) 从单一超大实现项改为
`D0.1` 阶段包，并新增 8 个原生 Sub-issues：[#107 契约协议/独立 oracle](https://github.com/lyty1997/DocRestore-pro/issues/107)、
[#108 四模式/legacy/task identity](https://github.com/lyty1997/DocRestore-pro/issues/108)、
[#109 catalog/artifact/license/semantic identity](https://github.com/lyty1997/DocRestore-pro/issues/109)、
[#110 registry operation/idempotency/import upload](https://github.com/lyty1997/DocRestore-pro/issues/110)、
[#111 calibration/selection/generation authority](https://github.com/lyty1997/DocRestore-pro/issues/111)、
[#112 ownership/lease/task saga](https://github.com/lyty1997/DocRestore-pro/issues/112)、
[#113 管理响应/公共投影/跨文档绑定](https://github.com/lyty1997/DocRestore-pro/issues/113) 和
[#114 D0.1 最终 gate](https://github.com/lyty1997/DocRestore-pro/issues/114)。#78 新增 `type:epic`，但仍是
#77 的唯一原生 D0.1 子项；本轮只拆一层，不把一级工作包伪装成已经可执行的叶子任务。

**执行边界**：#107–#113 在继续拆成 PR 规模叶子，或经独立评审证明本包就是单一可审查改动之前，不授权
编码。后续叶子必须固定允许路径、设计谓词、合法正例、单轴反例、独立 oracle 来源和完成命令，并先冻结
witness/oracle 再写候选 contract；候选模块、exporter 和 candidate golden 不能生成自己的判题依据。旧
`169d2bc`、四轮 review 与 WIT-00～04 继续只作为历史证据，不恢复为当前实现或完成事实。

**原生 DAG**：最小直接边为 `#107 → (#108, #109, #110)`、`#109/#110 → #111`、
`#108/#111 → #112`、`#111 → #113`、`#112/#113 → #114`、`#114 → #78`。#114 只有在独立矩阵覆盖
12 条合法流程、全部原子负例和 raw/typed/JSON Schema/跨 row/history/authority/response/投影/byte-drift
验证层，且无 blocked/skip/xfail 后明确记录 `D0.1 PASS` 才能关闭；失败必须回到所属工作包继续拆 scoped
leaf，不能在 gate 内扩大实现或放宽谓词。

**远端复核与边界**：GitHub 返回 #78 的 Sub-issues 精确为 #107–#114，8 项均为 `OPEN`、
`priority:backlog`、唯一父项 #78；逐项 `blocked_by` 与上述 10 条内部直接边完全一致。#78 另被 #114 原生
阻塞，且仍原生阻塞 #79/#80；#77 的 26 个直接 Sub-issues 未改变，因此内部重构没有提前放行 D0.2/L0，
也没有改变 Android P0/R1 优先级。未实现、下载或启动模型/runtime，未修改 Pipeline、数据库、API/UI，未
读取、复制或上传用户内容；外部状态仅为私有 GitHub Issue 标题、标签、正文、父子与依赖关系。

## 2026-09-01 · #78 撤销旧实现并重新开始

**结论**：撤销 #78 首版契约提交 `169d2bc` 以及其上的 WIT-00～04 五个提交，删除 typed contract、静态
schema、golden/negative fixture、独立 review matrix/oracle/runner/materialized fixture 及其质量门接线。
除本条重新开始记录和通用质量入口修复外，代码树已与 #78 实现前基线 `5fcae216` 逐字节一致；采用可审计
revert，不 force-push 或混入同期 Android/runtime 等无关改动。此前四轮修复和 WIT 结果只保留为历史提交
证据，不再代表当前实现或冻结状态。质量入口只保留与 #78 无关的当前 checkout 绑定：用当前
`backend` 置顶 `PYTHONPATH` 后执行 `python3 -m pytest`，防止本机旧 editable install 导入另一仓库；全部
WIT 专用 checker/runner 调用仍已删除。

**重新开始原因与边界**：#78 同时承担模式与 legacy、身份摘要、registry/operation/upload/calibration/
selection/saga、公共投影、schema/golden 和验收体系，跨度超过单一可审查交付；原完成谓词没有先展开为
独立正例、跨行/历史/authority 原子谓词，导致 review 按已见缺口递增、production/exporter 与 oracle 同源，
阶段边界持续漂移。重新实施前必须先把 #78 拆成原生 Sub-issues 与独立最终 gate，每个叶子任务固定一个
语义簇和主要验证层，并写清允许修改范围、非目标、正例、反例及完成命令；拆分完成前不进入 production
编码。

**远端状态**：GitHub [#78](https://github.com/lyty1997/DocRestore-pro/issues/78) 已重新打开，旧完成评论已
明确撤销。按用户确认，远端与本地 `codex/managed-llm-review4-snapshot` 分支均已删除；未创建替代 tag、
Release 或快照分支。未下载/启动模型，未读取用户任务数据，也未改变现有 Pipeline 行为。

**验证**：排除本条进度与上述通用质量入口后，工作树相对 `5fcae216` 无差异；全量 pre-commit 通过
strict mypy、Ruff、typos、前端 typecheck/lint/347 tests、secret、文档链接和商业许可门。完整质量脚本的
同批门及移动端 19 tests 通过；修正 checkout 绑定后，pytest 正确从当前仓库收集 `2781 items / 3 skipped`，
随后再次停在已登记的 `tests/api/test_code_mode_e2e.py` 本机事件循环不终止点，连续 30 秒无输出后人工
中断，因此不宣称本地全量 pytest 通过，最终完整门由 push 后的 clean CI 复核。

## 2026-08-29 · main 合并 CI watchdog PID 发布竞态收口

**结论**：`dev → main` PR #105 的四项门禁全部通过并合并为 `995f553`；main push CI 随后两次在不同
watchdog 真进程测试中读取到空 PID 文件。两次失败都发生在 Python 3.11，Python 3.12 主质量门、Android
API 36/37 和图表均通过，确认不是本轮 Android 代码回归，而是既有测试同步谓词的真实竞态。

**根因与修复**：`1d7b8f1` 引入的 fixture 用 `Path.write_text()` 发布 PID，但 `_wait_path*` 只等待目录项
存在；open/truncate 到内容写入之间的空文件窗口会让 `int(read_text())` 抛 `ValueError`。现在所有 PID
消费者统一等待“内容可解析且对应存活进程身份”，缺失、空值、非法值和失效 PID 都继续等待；普通 ready
marker 与 PID identity 的完成谓词分离。新增确定性空/非法占位回归，避免再依赖调度概率。

**验证与边界**：Ruff 与 strict mypy 通过；确定性回归及两条同步 SIGKILL/进程组用例通过。本机 Python
3.12 asyncio 子进程 waiter 仍可能在已有 returncode 后不唤醒，未把该机器局部噪声归因给此次测试修复；
最终以 dev、PR 与 main 的 Python 3.11/3.12 CI 终态复核。未修改 production watchdog/supervisor、Android
产品代码、用户数据或发行边界。

## 2026-08-29 · Android 六项 review 缺陷复核与最终产物门禁

**结论**：逐条复核确认第二轮 review 的六项报告都是真实缺陷，并已完成修复。API 37 真机入口此前安装
`com.docrestore.platform.test` library test APK，却只在 `:app` manifest 声明局域网权限；默认 Expo 命令
仍选择 LAN host。应用/测试 manifest 还遗漏 `CAMERA` 隐含的后摄与 autofocus 可选覆盖，以及 WorkManager
`SystemForegroundService` 的 `dataSync` type；MediaStore 只查 `SIZE` 未回读，FGS probe 未检查 component/type，
CameraX provider deadline 则误归 `internal_error`。相邻审计还修正 TLS deadline/线程清理假绿与 WorkManager
wrapped timeout 分类。

**历史与根因**：上述具体实现都来自 Android 基线提交 `6024f8a`，除开发命令外此前未改，不是同一行反复
回归。默认命令是前一日 `f1de4c7` localhost 修复未闭环的同类复发：当时只把显式 localhost URL 与网络
allowlist 连起来，未验证 package script 默认入口。其余缺陷共同暴露“源配置/能编译不等于最终 consumer
APK 与 probe 完成谓词正确”：已有内容完整性、Future deadline 和 cleanup ownership 经验没有转成 Android
跨 capability 的负向门禁。详细复盘已写入 [known-issues](known-issues.md)。

**修复**：`npm start` 默认固定 `--localhost`；`npm run android` 禁用内置 bundler，并只在该 CLI 进程内
把 dev-client URL 固定到 `127.0.0.1`。Gradle 按冻结 target 36/37 选择 profile-aware androidTest manifest，
API 37 测试包独立声明 `ACCESS_LOCAL_NETWORK`。新增 namespace-aware 的最终 merged manifest policy，强制
app/test 两包的 package/target、profile permission、camera/camera.any/autofocus 可选性、FGS permissions 与
`dataSync` type；instrumentation 再用 `PackageManager` 复核 component 已启用。MediaStore 重新打开 URI、
读取并解码校验 1×1 白色 PNG；Camera/TLS/WorkManager 以纯 JVM deadline classifier 区分主体 timeout、环境
观察窗和 cleanup failure；FGS 静态前提不全明确返回 `failed/dependency_not_ready`。

**验证与边界**：移动 typecheck、ESLint、Expo config 与 Vitest 为 `5 files / 19 tests passed`；Kotlin JVM
为 `21 tests / 0 failed`。baseline/API 37 两套 clean prebuild 后均完成 Kotlin 单测、instrumentation APK
编译、严格 Lint、完整 Debug APK 与 app/test packaged-manifest verifier。AAPT2 对两档二进制再次确认
baseline app/test 均 target 36 且不声明局域网权限，API 37 app 与 `com.docrestore.platform.test` 均
target 37 且声明该权限；两档三项相机 feature 均 not-required，WorkManager service type 都为
`0x1 (dataSync)`。API 37 仍保留 AGP 8.12.0 只认证到 compile SDK 36 的上游
告警，不用 suppress 掩盖。当前没有登记真机，不能宣称局域网授权/拒绝/撤销、MediaStore OEM 行为、
CameraX 或 FGS 前后台限制已通过设备验收；未读取、复制或上传用户内容，未创建 commit、tag 或 push。

## 2026-08-29 · 托管本地 LLM 设计与 GitHub Issue 五项对齐修正

**结论**：关闭一键部署设计与 GitHub WBS 的五处漂移。L1 首次设置统一为许可/下载、发起校准、确认
profile、显式启用四个决定点；production catalog 的质量准入与本机 eligibility 分层，管理面展示全部
production 条目及不合格原因，只有 `eligible=true` 可安装；许可审计属于 eligibility，用户
`license_accepted` 只作为 install/import 的独立动作前置条件。

**版本与运行时边界**：路线 D6 和详细设计统一为 L1 不做后台 retention/quota。更新、release 升级、
selection 变化、磁盘水位或 revision 数量都不会自动淘汰已安装模型，空间只由用户显式 delete 回收；自动
清理留到 L2 另行冻结引用保护、cleanup owner 和恢复契约。Linux 候选继续继承既有八个可写根，MLLM 只使用
其中 `cache-root`、`models-root`、`tasks-root`、`logs-root` 四个命名空间，不缩减 runtime 边界。

**Issue 与远端事实源**：同步修正 [#84](https://github.com/lyty1997/DocRestore-pro/issues/84) 的
eligibility/许可分层、[#86](https://github.com/lyty1997/DocRestore-pro/issues/86) 的显式删除边界、
[#100](https://github.com/lyty1997/DocRestore-pro/issues/100) 的 catalog 可见性与四步用户决定，以及
[#102](https://github.com/lyty1997/DocRestore-pro/issues/102) 的八根继承契约。#77 继续以 `blob/dev` 链接
设计事实源；此前本地领先的 DAG 修正与本轮文档一并同步到 `dev` 后，该链接不再落后一版。

GitHub 写后复核确认 #77 仍精确包含 26 个 Linux Sub-issues；连同 #75 和独立 W0 #101，共 28 个 OPEN
节点、35 条直接边、18 个拓扑波次，无环。四个被编辑 Issue 的唯一父项和原生 blocked-by 分别保持
#84←#104、#86←#85、#100←#95/#99、#102←#100；#101 仍唯一归属 Windows Epic #13。

**验证与边界**：文档 `typos`、Markdown 链接、密钥扫描、商业许可证边界、`git diff --check` 和全量
pre-commit 通过。未实现、下载或启动模型/runtime，未改变 Pipeline、网络、用户数据或发行行为；外部状态
只涉及私有仓库的上述 Issue 正文与 `dev` 分支，不创建 tag/Release，也不向客户或其他主体分发。

## 2026-08-29 · 托管本地 LLM Issue DAG 修正与 GitHub 原生关系落地

**结论**：修正 #77 初次拆解中“正文有图、GitHub 原生关系为空”的执行缺口。新建独立开工门
[#104](https://github.com/lyty1997/DocRestore-pro/issues/104)，把 F0 评测结果与 L1 开工权限分离；Linux
主图现在由 #77 的 26 个原生 Sub-issues 和 33 条内部最小直接依赖组成。加上 Android R1
[#75](https://github.com/lyty1997/DocRestore-pro/issues/75) 到 #104 的默认跨 Epic 优先级边，以及 W0
[#101](https://github.com/lyty1997/DocRestore-pro/issues/101) 的独立边，共复核 28 个相关节点、35 条直接边，
无环且可收敛。

**条件门与归属修正**：

- [#83](https://github.com/lyty1997/DocRestore-pro/issues/83) 从直接开工 gate 改为可记录 `F0 PASS/FAIL` 的
  Evaluation；PASS 必须证明同一 production 组合的 semantic identity 与绑定 allocation 同时通过，禁止跨
  候选拼证据。
- #104 默认原生 blocked by #83 与 #75；只有用户留下明确重排优先级记录时，才可同步移除 #75 依赖。
  [#84](https://github.com/lyty1997/DocRestore-pro/issues/84) 与
  [#87](https://github.com/lyty1997/DocRestore-pro/issues/87) 只直接依赖 #104，因此 F0 FAIL 结案不会误放行。
- #101 删除对 #77 的双父表述，原生归入 Windows
  [#13](https://github.com/lyty1997/DocRestore-pro/issues/13)；#13 原正文已有的 #12/#46/#48 也一并补为
  原生 Sub-issues。#101 继续由 #81 阻塞，但不参与 Linux #77 的关闭计数。
- [#91](https://github.com/lyty1997/DocRestore-pro/issues/91) 明确只用冻结 admission port、fake gate 与合成
  lease 验证 service 级切换；[#93](https://github.com/lyty1997/DocRestore-pro/issues/93) 负责 production
  `ProcessingAdmissionGate`、跨库 saga 和真实 TaskManager 切换/排空 E2E，消除隐藏反向依赖。
- [#103](https://github.com/lyty1997/DocRestore-pro/issues/103) 改为只有 `L1 PASS` 才可关闭；失败运行保留
  证据、挂接修复项并保持 OPEN，避免最终 gate 以 FAIL 关闭后让 Epic 假收敛。

**原生 DAG 复核**：GitHub 返回 #77 的 Sub-issues 精确为 #78–#100、#102–#104，#13 的 Sub-issues 为
#12/#46/#48/#101；逐节点 `blockedBy` 与正文最小直接边零差异。包含外部 #75 和独立 #101 的拓扑共有
18 个波次，关键路径为
`#78 → #80 → #81 → #82 → #83 → #104 → #84 → #85 → #86 → #90 → #91 → #92 → #93 → #97 → #99 → #100 → #102 → #103`。
所有 28 个相关节点当前均为 OPEN；#103 是 Linux 唯一终点，#101 是 Windows 支线终点。

**规则沉淀**：新增 [`codex-rules/rules/github-issues.md`](../../codex-rules/rules/github-issues.md)，并接入
根 `AGENTS.md` 与 `codex-rules/topics.md`。以后创建 Issue 必须在同一工作流建立并反查原生 Sub-issues/
`blocked by`，对条件门建独立 gate，检查单一父归属、传递约简、环、关键路径和 PASS-only 收口；只写正文
引用不得汇报为 DAG 已建立。相关经验同步到 [known-issues](known-issues.md)。

**边界**：本轮修改私有 GitHub Issue 标题、正文、标签和原生关系，以及本地规则/设计/进度文档；没有实现、
下载或启动模型/runtime，没有改变 Pipeline、网络、隐私或发行行为，未读取、复制或上传用户/客户内容，
未 commit、push、创建 tag/Release 或对外分发。

## 2026-08-28 · 托管本地 LLM 一键部署 GitHub Issue 拆解

> 本节记录首次正文拆解；父子、依赖、条件门和 W0 归属已由上节原生 DAG 修正覆盖，执行时以 #77/#104
> 当前原生关系和正文为准。

**结论**：在私有仓库建立总跟踪 Epic
[#77](https://github.com/lyty1997/DocRestore-pro/issues/77)，把已冻结的 D0/L0/F0、L1-A–F 和独立 W0
拆为 26 个可独立验收的开放子 Issue。所有新事项统一保留在 `priority:backlog`，没有改变 Android
[#14](https://github.com/lyty1997/DocRestore-pro/issues/14) 的唯一 P0 主线，也没有据此启动产品编码。

| 批次 | 跟踪 Issue |
|---|---|
| D0 契约与 fixture | [#78 schema golden](https://github.com/lyty1997/DocRestore-pro/issues/78)、[#79 corpus/token/阈值](https://github.com/lyty1997/DocRestore-pro/issues/79) |
| L0 internal smoke | [#80 固定 runtime/UDS 契约](https://github.com/lyty1997/DocRestore-pro/issues/80)、[#81 sandbox/进程原语/0.5B smoke](https://github.com/lyty1997/DocRestore-pro/issues/81) |
| F0 产品可行性门 | [#82 候选与认证 harness](https://github.com/lyty1997/DocRestore-pro/issues/82)、[#83 semantic + allocation 裁决](https://github.com/lyty1997/DocRestore-pro/issues/83) |
| L1-A 供应链 | [#84 内置 catalog policy](https://github.com/lyty1997/DocRestore-pro/issues/84)、[#87 control registry](https://github.com/lyty1997/DocRestore-pro/issues/87)、[#85 双 staging store](https://github.com/lyty1997/DocRestore-pro/issues/85)、[#86 artifact 生命周期](https://github.com/lyty1997/DocRestore-pro/issues/86) |
| L1-B service/platform | [#88 Linux bootstrap/cgroup](https://github.com/lyty1997/DocRestore-pro/issues/88)、[#89 FD-to-inode sandbox spawn](https://github.com/lyty1997/DocRestore-pro/issues/89)、[#90 generation service](https://github.com/lyty1997/DocRestore-pro/issues/90)、[#91 停机切换/回滚](https://github.com/lyty1997/DocRestore-pro/issues/91) |
| L1-C Pipeline | [#92 intent/snapshot 迁移](https://github.com/lyty1997/DocRestore-pro/issues/92)、[#93 admission/lease saga](https://github.com/lyty1997/DocRestore-pro/issues/93)、[#94 token-aware operation](https://github.com/lyty1997/DocRestore-pro/issues/94)、[#95 cache v2/execution summary](https://github.com/lyty1997/DocRestore-pro/issues/95) |
| L1-D calibration | [#96 allocation selector](https://github.com/lyty1997/DocRestore-pro/issues/96)、[#97 独占编排/确认/失效](https://github.com/lyty1997/DocRestore-pro/issues/97) |
| L1-E 管理产品 | [#98 loopback/bootstrap session](https://github.com/lyty1997/DocRestore-pro/issues/98)、[#99 typed 管理 API](https://github.com/lyty1997/DocRestore-pro/issues/99)、[#100 设置 UI](https://github.com/lyty1997/DocRestore-pro/issues/100) |
| L1-F Linux 候选 | [#102 clean-root/SBOM/verify-install](https://github.com/lyty1997/DocRestore-pro/issues/102)、[#103 最终再认证与总验收](https://github.com/lyty1997/DocRestore-pro/issues/103) |
| 独立 W0 | [#101 真实 WSL2 bootstrap/sandbox/Launcher 技术门](https://github.com/lyty1997/DocRestore-pro/issues/101) |

**依赖与关闭门**：[#83](https://github.com/lyty1997/DocRestore-pro/issues/83) 只有明确记录 `F0 PASS` 才能
解除 L1-A 阻塞；候选全部失败时保留裁决证据并停止后续实现。W0
[#101](https://github.com/lyty1997/DocRestore-pro/issues/101) 不阻塞 Linux L1，通过也只允许给 Windows Epic
[#13](https://github.com/lyty1997/DocRestore-pro/issues/13) 增加后续集成 WBS。Linux 最终门
[#103](https://github.com/lyty1997/DocRestore-pro/issues/103) 通过仍只代表内部技术候选；任何外部发行继续受
C0 [#47](https://github.com/lyty1997/DocRestore-pro/issues/47) 阻断。

**远端复核**：GitHub 返回 #78–#103 恰好 26 个 MLLM 子 Issue，全部为 `OPEN`，均带
`enhancement`、`priority:backlog`、`area:server`，且正文引用 #77。父 Epic 的 task list 恰好覆盖这 26 项，
无缺失或重复。并行建单时一条 registry 请求超时，经标题查询确认远端未创建后补建为 #87，并修正 #85/#86
的依赖；最终正文无无效依赖占位符。

**边界**：本轮只修改私有 GitHub Issue 元数据和本进度记录；没有实现、下载或启动模型/runtime，没有改变
Pipeline、网络、隐私或发行行为，未读取、复制或上传用户/客户内容。

## 2026-08-28 · 托管本地 LLM 评审建议落地与条件冻结

> 本节覆盖同日较早的“L1 详细设计冻结”和 35–55 人日路线估算；产品取舍保持冻结，L1 实现契约改为
> 有条件冻结，当前仍未实现任何托管本地 LLM 产品能力。

**前置产品门**：接受设计评审的六项建议，把生产模型可行性从 L1-F 前移为 F0。D0 冻结 corpus、mandatory
operation 与 token boundary 后，先在目标 CPU/RAM 档评估 2–4 个现实候选；必须存在同一 production 组合，
其 semantic identity 通过完整质量矩阵、且绑定 allocation 同时通过 RAM/swap/verified-start/吞吐硬线，
再满足移动垂直门或用户明确重排的 `L1-START` 才允许进入 L1-A。0.5B
Qwen 继续只作 internal smoke，不能用“链路可通”替代产品质量证据。语义质量认证与 threads/batch/slots 的
allocation 资源认证已经拆层，避免把完整 corpus 机械乘以每个资源 tuple；allocation 造成语义差异时仍须
完整再认证。

**平台与安全门**：L1 首个可交付支持矩阵收窄为 Linux x86_64 CPU-first；WSL2 在 W0 前只算待验证目标。
W0 要在真实 `.wsl` rootfs 选定 root-owned systemd/等价 privileged bootstrap，向 UID 1000 runtime 委派
cpu/memory/pids cgroup v2，并实测 `clone3` 原子 placement、namespace/seccomp、最小 mount、Launcher 控制
通道及升级/terminate/卸载恢复；失败时稳定报告 platform sandbox unsupported，不退到裸进程/rlimit，也不
宣称 WSL 一键兼容。每次 generation 启动改为在同一只读 FD 上完整 hash、前后复核 inode/stat，再把该 FD
只读挂入 sandbox；禁止 hash 后按 pathname 重开。启动指标拆为 preflight hash、spawn-to-ready 和
verified-start，因 hash 已读取 GGUF，未受控 page cache 不得标 cold-cache。

**范围与管理面**：L1 采用 ADR-MLLM-001——catalog/blocklist/license 只随 verified DocRestore release 内置，
删除自建 JCS/Ed25519 在线 sequence/expiry/revocation/key-rotation 链和 `check_updates` API。远程目录、即时
撤销与跨 release 完整离线 bundle 移到 L2，进入实现前另立 ADR 并优先采用 TUF；L1“离线导入”明确只上传
一个与当前内置条目精确匹配的 GGUF。Linux 管理入口新增 desktop helper → 0600 Unix control socket → 短
TTL 单次 bootstrap code → `HttpOnly; SameSite=Strict` session → Host/Origin/CSRF 的完整首屏路径，解决浏览器
初次导航无法附带 Bearer 的缺口；Windows/WSL 继续由 Launcher 控制通道负责同类交换。

**计划与一致性**：撤回 35–55 人日及其 L2/L3 派生累计数字，按 D0/L0/F0、供应链、service/platform、
Pipeline、calibration、管理产品和 Linux 发行候选拆出首版 90–155 人日 WBS，并要求在 F0、L1-B 后重估；
W0 另记 5–10 人日技术门，不等同 Windows 产品交付。路线中的 `degraded` 已收敛为 `ready + warnings[]`，
readiness profile 统一为 `balanced-v1`，L2 重复的目录/更新/离线范围改成 TUF 远程 metadata 与完整 bundle。

**边界**：本轮只修改 [L1 详细设计](managed-local-llm-design.md)、
[阶段路线](managed-local-llm-roadmap.md)与本进度事实源；没有实现或启动 manager、下载器、registry、sandbox、
模型服务、校准器、管理 API/UI，也没有改变 BYO `provider=local` 行为。

**验证**：详细设计的 2 个 PlantUML 块完成修改前提取/编译、修改后提取/编译、写回和再次全量编译，均
2/2 通过；目标三文档的 `typos`、Markdown 链接、密钥扫描、商业许可证边界和 `git diff --check` 通过。
此次没有运行产品代码测试，没有下载模型、启动推理服务或创建 commit/tag/push。

## 2026-08-28 · 托管本地 LLM L1 详细设计冻结

**结论**：新增 [托管本地 LLM L1 详细设计](managed-local-llm-design.md)，把已确认的“用户手动下载/
更新、用户手动性能校准、只展示完整任务合格模型、硬件不足时建议显式 cloud/`no_refine`、明确停机切换”
下沉为可实现契约。L1 先限定 Linux/WSL x86_64 CPU-first：固定 `llama-server` binary/依赖，普通 catalog
只含精确 GGUF 质量门通过项，更新检查也必须由用户触发；当前 BYO `provider=local + api_base` 不自动迁成
托管模式。

**根因级补强**：下载在 `cache-root` 完整校验后复制到 `models-root` 内部 staging，再次全量校验；物理 GGUF
blob 与 logical artifact 分层 no-replace 发布，每次 rename 同时 fsync source/destination parent，共享 blob
只在无逻辑引用时删除。实际 selection、blob/artifact、operation/action 幂等 ledger、append-only revocation、
cleanup owner、lease、generation、calibration 和 license acceptance 收口到
`tasks-root/local-llm/registry.sqlite3`。沙箱外只运行有硬上限的 GGUF envelope parser；完整 native load 强制在
PID/IPC/user/mount/network 隔离、最小 `/proc`、无 capability/额外 FD/网络的 sandbox 内。启动明确使用
`isolate_group + die_with_parent`，并在 `spawn` 返回后的首个 await 前调用现有 `ProcessSupervisor` 显式 track；
终态 operation/stopped generation 都不得遗留 cleanup owner。

**Pipeline 与产品契约**：任务 intent 分为 `managed_local`、`external_local`、`cloud`、`no_refine`，另存
服务端 resolved snapshot，并冻结旧 task 的逐类 backfill/reject 矩阵。TaskManager-owned shared/exclusive
processing gate 覆盖四模式及 API/内部/retry/resume；`local_only` × 四模式在 OCR 前 fail-closed，连
`no_refine` 也全程持 egress-policy lease。身份拆为 generation 共享的 inference identity 与 operation
fingerprint，cache v2 再绑定包含具体 retry hint/title/page/messages/sampling 的完整 canonical request body。
所有请求由实际 generation 计算完整 chat body token 数。本机校准只在 catalog 已认证 tuple 中按固定
`balanced-v1` hard filter、统计和 tie-break 推荐，不改变 correctness。切换先关新 task admission，让已有任务
完成，归零后才关 request gate、停旧启新；target/rollback/start 共用单一 generation commit/owner-transfer
事务，任何时刻最多一个模型进程。

**管理与边界**：冻结独立 loopback management app 的 typed operation API、action 幂等 ledger、一次性 import
upload attempt、校准 confirm、selection clear、稳定错误、状态/readiness、首次设置 UX、故障注入矩阵和
D0–L1-F 实施顺序；业务 LAN router 与 Android gateway 不挂管理 mutation。同步修正路线图的跨盘安装、
artifact/operation 状态混用、单层 fingerprint 和校准语义漂移，
并更新架构、部署、LLM/API 模块及根/中文/后端索引。当前仍只有 BYO OpenAI 兼容端点，未实现下载器、
registry、sandbox、受管进程、cache v2、校准器、管理 API 或 UI，也未改变移动 R0/R1 优先级。

**验证**：详细设计内 2 个 PlantUML 块完成提取、编译、写回和再次编译，最终 2/2 通过；`typos`、Markdown
链接检查、密钥扫描、商业许可证边界和 `git diff --check` 通过。此次只修改文档，没有运行产品代码测试，
也没有下载模型、启动推理服务、创建 commit/tag 或 push；精确 runtime/model/许可/质量/性能与 C0 仍是
编码或发行前的实证门。

## 2026-08-28 · Android review 缺陷复核与异步所有权收口

**结论**：review 报告的两个问题都是真实缺陷。Expo SDK 57 内锁定的 Expo CLI 57.0.18 会把
`--localhost` 对应的 native/dev-client URL host 规范化为 `127.0.0.1`，旧 debug Network Security Config 只放行
`localhost`，会在 base cleartext 拒绝策略下阻断 Metro。WorkManager probe 又只在 enqueue future
成功后登记 `enqueued=true`；future 超时或在 work 可能已持久化后失败时会漏掉同名取消，却误报
`cleanup=complete`。

**历史与根因**：两段具体实现均由 `6024f8a` 首次引入，本轮前没有同路径历史修复，不是字面意义上的反复
回归。P1 是把 CLI 参数名当成最终网络目标，prebuild 门也只检查单个正向 substring，未连接锁定 Expo
CLI 的真实 URL 与 Android allowlist。P2 虽是新实现，但重犯了 #8/#9/#26 和 runtime 所有权评审中已
记录的缺陷类型：把“异步 operation 已确认成功”与“副作用提交后已取得清理责任”混成一个布尔状态；
已有经验没有被新 Android 模块继承为跨语言契约和故障注入测试。

**修复**：debug/debugOptimized 只精确放行 `localhost` 与 `127.0.0.1`，禁止子域；base 继续拒绝其他
明文目标，main/release 不引用 debug 配置。共享 policy、Expo URL 契约测试和严格 prebuild verifier
共同用独立 canonical XML 精确比对把两个直属 domain 绑定到唯一 cleartext opt-in，并拒绝额外/注释伪
结构、manifest 格式/namespace 绕过与非 debug 泄漏；拆分 allow/deny `domain-config` 和注释伪元素的反例
会明确失败，无 `application` 的合法 release overlay 不误拒。WorkManager 生命周期核心拆成纯 Kotlin：
`enqueueUniqueWork` 正常返回 operation 即取得 cleanup ownership，早于等待 future；后续 confirmed、
timeout 或 exceptional completion 均按同一不可猜名称取消并等待，取消失败/超时覆盖主体结果为
`cleanup_failed`，只有同步提交在取得 owner 前失败才返回 `cleanup=not_applicable`。该不变量已同步到
Android 基线与已知问题台账，作为后续异步资源实现的通用约束。

**验证与边界**：baseline/API 37 两套 clean Expo prebuild 及安全 verifier 均通过；移动 typecheck、
ESLint、Expo config 与 Vitest 为 `4 files / 13 tests passed`。API 36 标准 Android Gradle 门完成 9 条
Kotlin 单测、instrumentation APK 编译和严格 Lint，完整 Debug APK 也构建成功；对 APK 的 AAPT2 反编译
确认 merged manifest 为 `usesCleartextTraffic=false` 且引用 debug config，编译后 config 仍只有两个直属
回环地址、base deny 与唯一 domain allow。没有真机，不能宣称 Metro/WebSocket 或 WorkManager OEM 行为已
实测。文档链接、typos、密钥扫描、商业许可证边界和 `git diff --check` 通过；未读取、复制或上传用户内容，
未创建 commit、tag 或 push。

## 2026-08-28 · 托管本地 LLM 路线评审决策收口

**结论**：完成 [托管本地 LLM 路线](managed-local-llm-roadmap.md) 的首轮设计评审并冻结产品取舍。
普通用户 catalog 只展示通过当前完整 refine 任务质量矩阵的开放权重/开源模型，0.5B 等不合格小模型仅作
内部 smoke；模型检查更新、下载、更新和导入均由用户显式发起，不存在后台自动下载/激活。性能 profile
也改为用户在实际机器上手动发起合成 benchmark，由系统联合测试参数并推荐，用户确认后保存。

**失败与切换语义**：模型切换采用用户可见停机，不做双模型热切：阻止新任务、有界排空、停旧、启新、
smoke 后才提交，候选失败则重启旧 revision。机器无法运行任一合格模型时，不降低质量门；普通任务只建议
用户显式配置云端 LLM 或关闭 refine，`local_only` / `lab_report` 不显示云端选项，只能显式创建带“未经
LLM 精修”标记的本地草稿，或继续保持阻塞。该选择不是运行时 fallback，要求 LLM 的 profile 不能把草稿
标成完整处理。

**设计补强**：新增模型/runtime/template/采样参数统一的 `inference_fingerprint` 与 cache v2 迁移门；
固定并加固 `llama-server` argv/env 和实际 OpenAI 子集；模型网络 operation 与 `local_only` 准入互斥；
事务安装使用无覆盖原子提交；性能证据至少覆盖 3 次独立 server 启动并区分冷/暖缓存。BYO
`provider=local` 不再仅凭名称宣称数据不出本地，实际边界由 `api_base` 决定。路线估算调整为更保守的累计
区间：L0 6–10、L1 35–55、L2 60–90、L3 90–130+ 人日；L0 不挤占移动 R0/R1，L1 仍受移动垂直门或
用户明确重排优先级约束。

**边界**：本轮只收口设计与跨文档契约，没有实现管理 API、模型下载器、受管进程、cache v2、校准器或
UI，也未改变当前 BYO 本地 LLM 的运行行为。`typos`、Markdown 链接检查、密钥扫描、商业许可证边界和
`git diff --check` 均通过；本轮未修改 PlantUML 或产品代码，未运行图编译和代码测试。

## 2026-08-27 · 托管本地 LLM 一键部署与 Pipeline 内化路线

> 本节记录初稿与当日 spike；其中工作量和待确认决策已由 2026-08-28 评审结论覆盖。

**结论**：新增 [托管本地 LLM 路线](managed-local-llm-roadmap.md)，把“已有 OpenAI 兼容本地端点
connector”和“产品内一键安装/使用”明确拆开。首个托管后端默认采用固定版本 `llama.cpp`、独立
`llama-server` 子进程和 CPU-first profile；binary 进入不可变 runtime prefix，GGUF 进入可写
`models-root` 并以受信 catalog、完整 SHA-256、`fsync` 和原子 rename 管理。托管端点只监听 loopback
并由 Pipeline 内部注入；现有手工 `api_base` 保留为 `external_local` 高级模式。Android 只消费主服务的
脱敏可用性状态，不安装模型或直连 LLM；`lab_report` / `local_only` 不满足本地模型准入时失败关闭，
禁止自动转云。

**路线与工作量**：L0 内部 smoke 累计 4–6 人日；L1 Linux/WSL CPU-first 一键产品闭环累计
20–30 人日（约 4–6 周）；L2 加 GPU/OCR 统一资源协调、离线包和长期运维累计 30–45 人日（约
6–9 周）；L3 从当前全项目基线连同尚未实现的 Windows Installer/Launcher/WSL2 产品层累计
50–70+ 人日（约 10–14+ 周）。这些数字是累计估算，不能逐行相加；外部法务等待、硬件采购和发行审核
不计入。L0 可按默认方向推进，L1 编码前仍需确认生产模型、交付来源、GPU 阶段、版本保留、管理入口和
严格本地失败语义。

**实测依据与边界**：在 48 逻辑 CPU、无 GPU 环境用官方 `Qwen2.5-0.5B-Instruct Q4_K_M` GGUF
接通现有 Pipeline；16 推理线程/16 batch 线程/3 槽时常驻约 792 MiB，首轮完整 warmup 6.55 秒，
已预热顺序请求中位数 1.49 秒，3 并发 wall time 13.07 秒，Pipeline 单段精修 1.86 秒、追加整篇精修
5.42 秒。合成事实 6/6 保留且无截断/GAP/warning，但模型未可靠去除故意重复并产生额外/嵌套 code
fence，因此 0.5B 只作为 smoke/doctor，不作为生产默认。线程超配到 24/48/3 槽时并发 wall time
退化到 27.25 秒，路线已把“按槽分配 CPU 预算”写成回归门；Xet `.incomplete` 不能凭长度判完整的实测
也已转成完整重读摘要与原子提交要求。

**文档同步与验证**：根/中文/后端索引、架构、部署和 LLM 模块文档已链接专项路线并标明“尚未实现”；
没有修改产品代码或把目标 API 冒充当前契约。`typos`、Markdown 链接检查、密钥扫描、商业许可证边界、
全量 PlantUML 编译和 `git diff --check` 通过。

## 2026-08-27 · Android CI CameraX 严格 lint 修复

**结论**：补齐 Android command-line tools 后，远端 API 36 冷构建进入原生 lint，并确认
`androidx.camera:camera-camera2` 与 `camera-lifecycle` 固定的 `1.6.1` 已落后于稳定版 `1.6.2`；项目
启用 `warningsAsErrors`，因此 `GradleDependency` 提示按设计阻断构建。两个 CameraX 组件现同步升级到
`1.6.2`，不通过 lint baseline 或关闭规则掩盖版本漂移。

**验证与边界**：本地重新执行 API 36 原生单测、instrumentation APK 编译、Android Lint 与 Debug APK
构建；远端结果见修复提交对应 CI。本次只做 CameraX patch 升级，不改变相机业务契约、权限、SDK 基线
或真机验收结论。

## 2026-08-27 · Android CI command-line tools 入口修复

**结论**：首次推送 Android 工程后，GitHub `ubuntu-24.04` runner 的 `mobile-android` job 在安装 SDK
步骤以 exit 127 失败；job 原始日志确认根因是 `sdkmanager: command not found`，并非 Kotlin、Gradle
或移动源码失败。CI 现先通过 `android-actions/setup-android@v4` 建立 Android SDK 环境，显式锁定
command-line tools 22 的 build `15859902`，再安装原先固定的 API 36/37、Build Tools 35/36/37、
NDK 27.1.12297006 与 CMake 3.22.1。

**验证与边界**：本地 YAML 解析、typos、文档链接、密钥扫描、许可证边界和 `git diff --check` 通过；
修复后的远端 Android job 结果见本轮后续 CI。此次只修正 hosted runner 工具入口，不改变 Android
版本基线、真机验收范围、应用代码或发行边界。

## 2026-08-25 · #54 Android 工程基线与平台 probe（工程部分完成）

**结论**：已建立 Android-only 的 React Native + Expo development build 工程、最小 Kotlin 平台模块、
API 36 主线与 API 37 隔离兼容 profile，并把两档原生编译纳入 CI。#54 目前不能关闭：本机没有 #63
要求的两台 Android 真机和受控 LAN；仪器测试只完成 APK 编译，不能把它记作 Camera、MediaStore、
Keystore、NSD、TLS、WorkManager 或前台服务的真机通过证据。

**工程与安全边界**：

- 新增 `mobile/` 私有工程，精确锁定 Expo SDK 57、React Native 0.86.2 与 React 19.2.3；只生成
  Android，不创建 iOS/HarmonyOS target。主线固定 `minSdk=29 / compileSdk=36 / targetSdk=36`，
  API 37 只作为独立 probe profile。
- 新增 `docrestore-platform` Expo/Kotlin module 与脱敏 bridge contract，覆盖 CameraX、MediaStore、
  no-backup 存储、Keystore AES/EC、NSD、ZXing、loopback TLS 1.3 mTLS、指定 Wi-Fi `Network`、通知、
  WorkManager 和前台服务前置条件共 12 项 capability。probe 创建的文件、相册项、key alias 和 work
  必须清理；清理失败不能被主体步骤成功掩盖。
- 冻结业务网络为 Kotlin 平台 `Network.openConnection(URL)` + 加固 `HttpsURLConnection`；JS
  `fetch`、第二套 OkHttp、进程级网络绑定、宽松 hostname verifier 和 transport 内隐藏重试均由契约测试
  禁止。这里完成的是平台决策与 probe，生产配对/mTLS transport 仍归 #65。
- Expo debug 包全局 `usesCleartextTraffic=false`，只允许 `localhost` 供 `adb reverse` 后的 Metro 使用；
  prebuild 校验同时固定 `allowBackup=false`、禁用 Expo updates、拒绝旧共享存储权限，并核对 Gradle
  wrapper URL、SHA-256 和超时。
- CI 新增 Android job，固定 JDK 17、API 36/37.0、Build Tools 35/36/37、NDK 27.1.12297006 和
  CMake 3.22.1；根质量门、商业许可证检查和第三方审计范围同步覆盖 `mobile/`。

**验证证据**：

- `npm --prefix mobile run quality`：typecheck、ESLint、Expo config 和 9 个 Vitest 用例通过；Kotlin
  unit test 4/4 通过。
- API 36 与 API 37 profile 均完成安全 prebuild、`testDebugUnitTest`、
  `assembleDebugAndroidTest`、Android Lint 和 `:app:assembleDebug`；两档完整 Debug APK 均成功生成。
- API 36 APK manifest 实测为 `minSdk=29 / targetSdk=36`，不声明 `ACCESS_LOCAL_NETWORK`；API 37
  APK 为 `targetSdk=37` 且只在该 profile 声明此权限。两档均为 `allowBackup=false`、
  `usesCleartextTraffic=false`，debug 网络配置只放行 `localhost`。
- API 37 构建保留 Android Gradle Plugin 8.12.0 仅测试到 compile SDK 36 的上游告警，不将该 profile
  冒充生产支持。其余源码弃用告警来自 Expo development build 依赖；自有 Kotlin module 的
  warnings-as-errors Lint 已通过。
- 根 `scripts/check_quality.sh` 已通过 strict mypy（360 个源码文件）、Ruff、typos、前端 347 个测试、
  移动质量门、密钥扫描、文档链接和商业许可证边界；随后全量 pytest 收集 2780 项、skip 3 项，但在未被
  本轮修改的 `tests/api/test_code_mode_e2e.py::TestCodeModeE2E::test_files_index_and_dir_emitted`
  持续静默超过 6 分钟。隔离重跑并启用 60 秒 faulthandler 后仍在事件循环等待、执行器线程空闲，超过
  90 秒未结束，已人工中止（exit 130）；因此本轮不宣称全量 Python suite 通过。

**未完成门与边界**：设备 A/B 登记、真实 capability 执行、局域网权限授予/拒绝/撤销、OEM 后台行为、
DHCP/客户端隔离/切网/响应丢失和真实网关 mTLS 均继续受 #63 阻塞，#54 保持开放。未读取或上传用户/客户
内容，未使用 Expo 账号、发布签名密钥或云构建，未创建 Release/tag、commit 或 push。

## 2026-08-25 · Android Issue 依赖重构与细粒度收敛门

**结论**：复核 #14/#54–#62 后确认产品范围合理，但初版任务链无法顺滑收敛：#58 的耐久
`unit.accepted` 依赖持久 CaptureSession/CaptureUnit，而该能力被整体放在 #59 之后的旧 #60；#55/#57
又没有区分首次无客户端证书的 pairing bootstrap 与正式 mTLS API。现已按“先事实源、再集成、最后真机
gate”重构，避免 R0 临时持久化、配对宽松旁路和 R1 大 issue 膨胀。

**设计契约修正**：

- R0 新增最小持久 CaptureSession/CaptureUnit 收件内核与幂等流式接收；只验收唯一
  `unit.accepted`，不提前实现 finalize、Pipeline 或 Staging。R1 在同一 Repository 上增加页面 revision、
  finalize、Pipeline 适配、事件日志和 StagedDocument。
- 服务身份密钥与本地 CA 分工并用 identity document 绑定；网关明确分成 mDNS discovery、服务身份已
  pin 的受限 TLS bootstrap、逐设备 mTLS operational API 和 loopback 管理面。pairing 状态固定为
  `created → claimed → awaiting_confirmation → issued → consumed`，R0 不预做自动续期/身份备份。
- R1 最小准入原子创建默认 Library 下的 `Source.admitted`、首个 ArtifactRevision 与 EvidenceAnchor；
  KnowledgeChunk、全文/向量索引和 `Source.ready` 留到 R2，避免 #62 暗带一套索引系统。
- R0 参考验收环境固定 native Linux + 至少两台 Android 真机 + 可注入 DHCP/客户端隔离/换网/响应丢失
  的受控 LAN；Windows/WSL2 不替代首轮证据。

**GitHub Issue 重构**：

- 重写父 Epic [#14](https://github.com/lyty1997/DocRestore-pro/issues/14) 与原任务
  [#54](https://github.com/lyty1997/DocRestore-pro/issues/54)–
  [#62](https://github.com/lyty1997/DocRestore-pro/issues/62)：#54/#55 分别成为 Android 平台决策与
  服务身份/PKI 网关骨架；#56 只做加密 CaptureJournal；#57 只做服务端配对状态机；#58 只做 Android
  Worker；#59 只验收 R0 耐久收件；#60 只做 finalize/Pipeline；#61/#62 去掉页序编辑和服务端处置膨胀。
- 新增 R0 Gate/子任务：[#63 参考环境](https://github.com/lyty1997/DocRestore-pro/issues/63)、
  [#64 mDNS/LAN endpoint](https://github.com/lyty1997/DocRestore-pro/issues/64)、
  [#65 Android 注册/mTLS transport](https://github.com/lyty1997/DocRestore-pro/issues/65)、
  [#66 MediaStore 双路协调](https://github.com/lyty1997/DocRestore-pro/issues/66)、
  [#67 Capture Repository](https://github.com/lyty1997/DocRestore-pro/issues/67) 与
  [#68 幂等流式收件](https://github.com/lyty1997/DocRestore-pro/issues/68)。
- 新增 R1 子任务与关闭门：[#69 Staging Repository](https://github.com/lyty1997/DocRestore-pro/issues/69)、
  [#70 事件补拉](https://github.com/lyty1997/DocRestore-pro/issues/70)、
  [#71 服务端页面 revision](https://github.com/lyty1997/DocRestore-pro/issues/71)、
  [#72 Android 页序编辑](https://github.com/lyty1997/DocRestore-pro/issues/72)、
  [#73 最小知识库准入](https://github.com/lyty1997/DocRestore-pro/issues/73)、
  [#74 导出/丢弃状态机](https://github.com/lyty1997/DocRestore-pro/issues/74) 与
  [#75 R1 真机闭环验收](https://github.com/lyty1997/DocRestore-pro/issues/75)。
- #61/#62 正文区分“可用冻结 fixture 开始”与“关闭前必须真实联调”，保留 Android/服务端并行窗口；
  #59/#75 分别成为 R0/R1 硬门。批量创建超时后补建产生的重复 #76 已明确指向 #74 并以
  `not planned` 关闭，不承载独立范围。

**依赖主链**：Gate 0 `#63 → (#54 || #55)`；R0 在 Android 的 `#54 → #56 → #66`、服务端的
`#55 → (#64 || #67) → (#57/#68)` 收敛后，经 #65/#58 汇合到 #59；R1 由 #69/#71 提供 Staging 与
revision 事实源，#60/#70 生成出文/事件，#61/#72/#62 完成 Android 体验，#73/#74 完成处置，最后由
#75 关闭 Epic。完整依赖与验收谓词以 #14 正文为准。

**验证**：`typos`、`python3 scripts/check_docs_links.py`、`python3 scripts/check_secrets.py`、
`python3 scripts/check_license_boundary.py` 与 `git diff --check` 均 exit 0。线上自动复核 #54–#75 共 22 个
子 issue：12 个 P0、10 个 P1，全部开放、均被 #14 task list 覆盖且正文引用父 Epic；预期依赖节点 22 个、
无环、无缺失引用或开放标题重复，误建 #76 状态为 closed。

**边界**：本轮只修改设计文档、进度/已知问题和私有 GitHub Issue 元数据；没有实现移动/服务端代码，
没有创建安装包、Release/tag、commit 或 push，也没有读取、上传或修改用户/客户内容。

## 2026-08-25 · Android-only 移动主线与 GitHub Issue 拆解

> 本节记录首次拆解；其依赖关系已由上节同日重构覆盖，执行时以 #14 当前正文为准。

**结论**：移动 R0/R1 平台范围收窄为 Android。沿用 React Native + Expo development build，但
MediaStore、Keystore、NSD/mDNS、网络绑定、mTLS 与可靠后台执行由最小 Kotlin 原生模块承担；不创建
iOS target、签名、CI 或空壳任务。HarmonyOS 只在 Android 使用需求得到验证且出现明确用户后另立技术
spike，不预先承诺源码、原生模块或安装包兼容。

**GitHub 排期调整**：

- 新建 `priority:p0`、`priority:p1`、`priority:backlog`、`area:mobile`、`area:server`、
  `platform:android`、`type:epic` 与 `gate:release` 八个标签，把优先级从易漂移的标题约定变为可查询
  元数据；标题仍保留阶段前缀便于列表扫描。
- 除被重构为 Android 父 Epic 的 [#14](https://github.com/lyty1997/DocRestore-pro/issues/14) 外，原开放
  事项 [#12](https://github.com/lyty1997/DocRestore-pro/issues/12)、
  [#13](https://github.com/lyty1997/DocRestore-pro/issues/13)、
  [#15](https://github.com/lyty1997/DocRestore-pro/issues/15)、
  [#16](https://github.com/lyty1997/DocRestore-pro/issues/16)、
  [#17](https://github.com/lyty1997/DocRestore-pro/issues/17)、
  [#47](https://github.com/lyty1997/DocRestore-pro/issues/47) 与
  [#49](https://github.com/lyty1997/DocRestore-pro/issues/49) 均进入 `priority:backlog`，并逐项留下排期
  说明。#47 同时保留 `gate:release`：它不占当前 Android 功能排期，但任何 Pro 对外发行前仍不可绕过。
- #14 已从旧“Android/iOS + token/TLS + React Native MVP”占位重写为
  **“Android 局域网采集与本地出文闭环” P0 Epic**，正文固定快门双路、同 LAN、服务身份 pinning、
  逐设备 mTLS、结束后出文、显式处置、无官方中继以及 Android/HarmonyOS/iOS 平台边界。

**R0 子任务（全部 P0）**：

- [#54 Android 工程基线与真机能力矩阵](https://github.com/lyty1997/DocRestore-pro/issues/54)；
- [#55 移动接入网关、服务身份与 mDNS](https://github.com/lyty1997/DocRestore-pro/issues/55)；
- [#56 快门双路保存与加密持久队列](https://github.com/lyty1997/DocRestore-pro/issues/56)；
- [#57 一次性配对、身份 pinning 与逐设备 mTLS](https://github.com/lyty1997/DocRestore-pro/issues/57)；
- [#58 LAN-only 后台续传与 unit.accepted 幂等回执](https://github.com/lyty1997/DocRestore-pro/issues/58)；
- [#59 Android 真机局域网故障矩阵与 R0 验收](https://github.com/lyty1997/DocRestore-pro/issues/59)。

依赖固定为：#54/#55 可并行，#56 依赖 #54，#57 依赖 #54/#55，#58 依赖 #55/#56/#57，#59
验收全部 R0 工作；模拟器、mock 或单次 happy path 不能替代 #59 的至少两台 Android 真机证据。

**R1 子任务（全部 P1）**：

- [#60 持久 CaptureSession、finalize 与 Staging API](https://github.com/lyty1997/DocRestore-pro/issues/60)；
- [#61 相机优先会话 UI、页序编辑与连续出文进度](https://github.com/lyty1997/DocRestore-pro/issues/61)；
- [#62 StagedDocument 预览与录入/导出/丢弃](https://github.com/lyty1997/DocRestore-pro/issues/62)。

#60 依赖 #59，#61 依赖 #56/#58/#60，#62 依赖 #60/#61。R1 只实现最小默认 Library 准入边界；完整
Collection、多源浏览、全文检索和 embedding 仍属于 R2。

**设计同步与遗留门**：根工作流、README、中英文文档入口、个人图书馆产品设计、移动连接专项、Pro
架构和历史阻碍评审均已明确 Android-only 首发范围。`lab_report` 的系统相册与 Google Photos/厂商
相册/MDM 自动同步冲突继续保留为场景上线前安全门；通用 R0/R1 可先推进，但不能借局域网或
`local_only` 宣称实验照片全链零外流。

**验证与边界**：GitHub 开放事项复核显示 #14/#54–#59 是唯一 `priority:p0` 集合，#60–#62 为
`priority:p1`，上述七个原开放事项均有 `priority:backlog`，#47 另有 `gate:release`。完整
`pre-commit run --all-files` 通过 strict mypy、Ruff、typos、前端 typecheck/lint/Vitest、密钥扫描、文档
链接与商业许可边界；`bash scripts/check_diagrams.sh` 复核全仓 19 张 PlantUML 全部通过，另有
`git diff --check` 通过。当前设计文档已无
`Android + iOS`、`Android/iOS`、`iOS/Android` 或 `iOS Photos` 的现行双端表述。未修改产品代码，未创建
移动工程、安装包、Release/tag、commit 或 push；外部状态改动仅为私有仓库标签、Issue 标题/正文/评论
与新增任务，未读取、上传或修改用户/客户内容。

## 2026-08-24 · 移动连接四次确认：官方不运营中继，远程采用用户自管基础设施

**结论**：用户确认当前只交付手机与本地服务端的局域网基础闭环。DocRestore 不建设或运营公网协调面、
中继和临时对象存储，不经手用户远程内容与流量，也不承担带宽费用；未来异地访问只兼容用户自有
overlay VPN、公网 IP/域名接入网关或用户 VPS 上的自建中继。DocRestore 提供的是满足明确前置条件后的
安全接入、签名安装制品和自检工具，不把它宣传成无需公网资源与运维的“零配置穿透”。

**设计落地**：

- 新增 `mobile-connectivity.md` 作为移动发现、配对、传输、服务身份和未来远程责任边界的专项事实源；
  用组件图固定用户手机、用户处理设备、用户自管远程基础设施与“官方公网数据面不存在”的所有权边界。
- R0/R1 固定 `lan_only`：mDNS 只发现 endpoint 候选，`server_id` 与身份公钥 pin 才是服务身份；二维码
  使用五分钟、单次高熵 pairing session，用户确认后签发逐设备 mTLS 证书。当前全局 device token 只属
  Web/API 兼容面，不再作为未来手机长期凭据。
- 将网络路径 `route_policy=lan_only` 与处理出云 `processing_policy=local_only` 分开。移动会话尤其
  `lab_report` 在进入 Pipeline 前拒绝 cloud OCR/LLM/embedding，能力不足时 fail-closed，不能因为手机
  连的是局域网就默认服务端不会出云。
- 快门上传继续以 App 加密持久队列、单元幂等键、内容哈希和服务端落盘回执为可靠性事实；只有
  `unit.accepted` 后才能推进 finalize 或清理对应队列，HTTP 成功和 WS 在线均不能冒充服务端已接收。
- 未来远程分为用户自有 overlay VPN、公网 Access Gateway 和用户自建 Relay/Connector。三者复用同一
  `server_id`、逐设备凭据、CaptureSession 与上传协议；自建 Relay 按不可信处理、不持有内容密钥，
  首版只在线转发、不暂存密文。R1 通过后先验证用户 VPN 手动 endpoint，不与局域网主链并行建设。
- “一键部署”定义为签名 CLI/安装器在用户已具备 VPS/公网 IP、域名和 443 等前置后完成最小权限安装、
  配置、doctor、资源限制、更新与卸载；相关发行物仍受商业 `C0`、依赖/SBOM 和真实安装包复核阻塞。
- 同步修正 README、文档索引、当前架构、Pro 架构、部署指南、历史阻碍评审、已知问题和 PII 专项中的
  旧“长期 token 入码”“任意地址都安全”“官方云中继哑管道”表述；历史实现事实保留并增加目标设计覆盖
  说明。

**新识别的实施门**：系统相册可能由 iCloud Photos、Google Photos 或厂商服务自动同步，DocRestore
无法跨平台可靠证明其已关闭。这与 `lab_report` 严格不出云和“每次快门必存系统相册”存在冲突。当前
保留用户已经确认的通用双路行为，同时把实验 profile 的相册策略列为编码前待确认项；推荐实验照片先存
App 私有加密资料夹、系统相册显式可选。在该取舍确认前，不把实验报告 profile 标记为可安全交付。

**实施门**：本轮只写设计，不修改移动端、后端、网关或安装器代码，不启动公网服务，也不创建中继。
下一步仍是 R0 真机 spike；远程专项必须等局域网可靠性与隐私门通过，并另做威胁模型和部署复现。

**验证**：按 PlantUML 技能完成修改前编译、专项图提取/编译/写回和最终全量编译；新连接设计 1 张、
个人产品设计 2 张、Pro 架构 4 张图在 PlantUML 1.2026.1 下均 exit 0 且 PNG 非空；全仓
`bash scripts/check_diagrams.sh` 复核的 19 张图也全部通过。全仓 `typos`、
`python3 scripts/check_docs_links.py`、`python3 scripts/check_secrets.py`、
`python3 scripts/check_license_boundary.py` 与 `git diff --check` 均 exit 0。许可证门首次发现公开基线派生的
`pii-local-ner.md` 缺混合 SPDX 标记，已补齐 Apache 来源与 Pro 修改声明后复验通过。
未读取、上传或修改任何用户/客户资料，未调用 OCR/LLM，也未触发任何外部网络或账户状态。

## 2026-08-24 · 移动连接范围三次确认：局域网优先，不建设中继

**结论**：用户确认 R0/R1 先完成手机与本地服务处于同一局域网时的连接。公网协调、CGNAT/NAT 穿透、
路由器自动端口映射和中继不进入首版；当前无法提供足够简单、可审计的一次性自助中继部署，不以
复杂运维前置条件阻塞移动采集验证。手机离开配对服务所在局域网时，原图和 finalize 意图继续保存在 App
加密队列，回到该局域网并重新验证同一服务身份后续传，禁止改投公网或云端。

**设计落地**：

- 配对档案和 CaptureSession 固定 `server_id`，不固定易受 DHCP 影响的 host/IP。R0 将 mDNS 纳入必做
  发现能力，但广播只提供协议版本、`server_id` 和端口；候选地址必须再次通过 pinned identity 校验，
  不能信任服务名或广播本身。
- 撤回“二维码直接携带长期共享 device token”的候选。桌面端改为生成至少 128 bit 随机、五分钟过期、
  单次使用的 pairing session；二维码携带服务身份指纹、初始 LAN 地址和一次性 secret。App 在系统安全
  存储生成设备密钥，用户在桌面确认后由本地服务签发可独立撤销的逐设备客户端证书。
- 移动 API 首版只开放 HTTPS/TLS 1.3，并以服务身份 pinning + mTLS 双向认证；非环回明文 HTTP、错误
  指纹、过期/重放二维码、伪造同名 mDNS 和撤销设备证书都必须 fail-closed。内容哈希只用于幂等、断点
  恢复和重复检测，不能代替 TLS 身份验证。
- React Native 继续采用 Expo development build，不把 Expo Go 当生产运行时；mDNS、pinning、mTLS、
  系统安全存储和可靠后台上传由受控原生模块承载。移动端资料库、搜索与问答在首版同样要求配对服务处于
  同一局域网，离网不承诺完整资料库副本。
- R0 验收新增无互联网局域网、DHCP 换址、Wi-Fi/蜂窝切换、客户端隔离、App/服务重启和错误身份负路径；
  流量必须只到身份匹配的同一局域网服务。路线和决策记录新增 D9/Q9，入口文档不再暗示首版支持异地
  访问。

**实施门**：本轮只更新设计，不修改移动端或后端代码。下一步 R0 应先做真机技术 spike，验证 iOS/
Android 的局域网权限、mDNS、逐设备证书、系统后台传输和加密队列，再冻结移动配对 API 与证书生命周期；
不为未来中继预留会改变当前安全边界的暗通道。

**验证**：个人产品文档 2 张图和 Pro 架构 4 张图均按 PlantUML 技能完成修改前编译、临时源修改编译、
写回和全量再编译，固定 PlantUML 1.2026.1 下全部 exit 0 且 PNG 非空；`typos`、
`python3 scripts/check_docs_links.py`、`python3 scripts/check_secrets.py` 与 `git diff --check` 均 exit 0。
未读取、上传或修改任何用户/客户资料，未启动公网服务、NAT 穿透或中继，也未触发外部状态。

## 2026-08-24 · 产品转型与移动链路二次确认：本地出文、显式入库

**结论**：根据本轮用户调研与二次产品确认，目标产品从“一次性照片转 Markdown 工具”调整为移动优先
的个人图书馆，但拍摄不直接产生手机端暂定文字，也不自动进入知识库。每次快门同时保存系统相册，并把
同一拍摄单元持久化到 App 加密队列，后台只上传到本会话绑定的已配对本地服务端；用户结束拍摄且全部
页面送达后，本地 Core 生成连续文档。用户预览后再明确选择录入个人知识库、仅导出或丢弃服务端副本。
实验报告等保密内容全链本地处理，服务不可用或本地模型缺失时 fail-closed，禁止云端自动回退。

**设计落地**：

- 新增并修正 `personal-library-product.md` 作为目标产品事实源，明确“快门双路”“后台上传不等于上传页”
  “先出暂存文档、再决定是否入库”“移动主链只连接本地服务”和“万能输入是适配器契约而非首版全格式
  承诺”等原则。
- 将拍摄暂存域与个人知识库域分开：`CaptureSession / CaptureUnit / StagedDocument /
  AdmissionDecision` 先承接连拍、双路回执、后台续传和出文；只有显式 `library-import` 成功后才创建
  `Library / Source / SourceUnit / ArtifactRevision / EvidenceAnchor / KnowledgeChunk`。录入前不得
  建全文索引、embedding 或问答上下文。
- 候选 API 改为无 Library 前缀的 capture session → unit → finalize → staged document，并单列录入、
  仅导出和删除端点；当前 `/uploads → /tasks` 只允许作为 R1 内部适配且必须落 staging，不再是移动用户
  旅程或长期产品契约。
- 把课堂 PPT、实验报告、纸书/图书系统电子化收敛为共享摄取 Core 上的 `CaptureProfile`。实验数值、
  单位和样品编号必须回到原图区域，禁止 LLM 静默猜测；`lab_report` 强制 `local_only`，问答无来源
  证据时必须拒答。
- 路线调整为 R0 真机相册/加密队列/本地配对与失败恢复 spike → R1 本地出文、staging 和三种用户处置
  闭环 → R2 显式资料库录入/多源/全文检索 → R3 引用式问答 → R4 课堂与实验模板 → R5 纸书批量和
  专业 API。Windows/WSL2 是本地计算节点；多租户 SaaS 和计费网关继续后移。
- 同步更新根工作流、README、中英文文档入口、当前系统架构、Pro 多端架构、历史阻碍点评审和
  Windows/WSL2 专项设计，持续区分“当前已实现”和“目标能力”，避免产品文案制造假交付。

**实施门**：本轮只更新设计，不修改产品代码。移动本地处理、快门双路和显式入库已经确认；编码前仍需
冻结暂存保留期、多台本地服务的会话绑定、首个场景顺序、收费假设与 SaaS 优先级。R0 只实测相册、队列、
后台传输、配对/TLS、断网与重启恢复，不再调研手机 OCR provider。

**验证**：个人产品文档 2 张图和 Pro 架构 4 张图均按 PlantUML 技能完成“修改前编译 → 提取修改 →
写回 → 全量再编译”闭环，固定 PlantUML 1.2026.1 下全部 exit 0 且 PNG 非空；`typos`、
`python3 scripts/check_docs_links.py`、`python3 scripts/check_secrets.py` 与 `git diff --check` 均 exit 0。
未读取、上传或修改任何用户/客户资料，未运行 OCR、调用外部 LLM、创建发行物或触发外部状态。

## 2026-08-24 · 全量功能回归与 W0 Linux VM 性能漂移复测

**结论**：当前 `dev` 未发现功能回归；PaddleOCR-VL 20 页输出契约保持稳定，少量文本差异经原图复核是
链接下划线格式与标点/空格识别更准确，不是内容丢失。热路径相对 2026-07-31 同机初始基线小幅变慢约
3%～4%，两轮耗时区间仍重叠。冷初始化首个单样本慢 22.64%，后续同机提交级 A/B、阶段计时和页缓存
干预已排除产品初始化代码回归：差异由未控制的首次进程文件页缓存、2 秒 readiness 轮询量化及其余不可复现
的宿主 I/O/调度抖动叠加。仓库尚未定义同机 Linux 回归阈值，本轮不把 Windows/WSL 的 90% 吞吐、
1.15 倍 P95 门禁挪作不同口径的正式判定，也不把这次 Linux VM 复测冒充 W0 发布认证。

**环境与可比口径**：

- 测试起点为干净 `dev`，HEAD `cdc90647ed1aaab8e5704cb24a30fafc0df7b645`；Ubuntu 24.04.3、
  Linux 6.14.0-36、RTX 4070 SUPER 12 GB、驱动 580.95.05，与基线环境一致，启动前 GPU 为
  15 MiB / 0%。
- 20 张输入逐文件 SHA-256、`scripts/bench_ocr.py` SHA-256
  `98c0c10e0fa763645f194142a2ccce461ba3fbc53b233c5113eb0b47f52ef456` 和 low-memory backend
  YAML SHA-256 `ee87914e16c81c86fcade6734cdd605bfd9ca17bf744d8c248791a3bef71e571` 均与结构化基线
  完全一致。PaddleOCR 3.7.0、PaddleX 3.7.2、PaddlePaddle 3.3.0、vLLM 0.10.2、torch 2.8.0、
  transformers 4.57.6 等运行依赖版本也未变化。
- 原基线命令首次启动在 production watchdog 处 fail-loud：本机 `docrestore` conda 环境的旧 editable
  安装不含当前 `docrestore.supervisor`，而 watchdog 的 `python -I` 会忽略父进程 `PYTHONPATH`。确认
  GPU、端口和进程均已清理后，复用测试认可的方式创建一次性 control venv，将当前
  `backend/docrestore` 投影到其隔离 site-packages，再用该解释器完成测量；未改写全局 conda 环境。

**功能回归**：

- 沙箱外运行 `PYTHONPATH=backend bash scripts/check_quality.sh`，统一门禁 exit 0：strict mypy
  360 个 source、Ruff、typos、前端 typecheck/lint、secret scan、文档链接和许可边界均通过；前端
  `347 passed`，Python `2756 passed / 27 skipped / 3 warnings`。19 条 OCR fixture 缺失仍为
  `19/19` 基线，未扩大零执行范围；两条 Fast Refresh warning 和三条第三方 deprecation warning 均为
  既有告警。
- 两轮各 20 页均产出非空 `result.mmd`，40/40 `coordinates.json` 可解析且 schema 完整，坐标空间均为
  `input`，总版面项仍为 554。当前两轮 17/20 页字节完全一致，优于旧基线 15/20；其余三页的最低字符
  相似度为 0.999221。
- 当前 40 份 OCR 文本中，37 份字节命中旧基线两轮中的既有变体；三份新变体来自两张屏拍。逐原图核对：
  一张把蓝色下划线的 `litellm` 恢复成下划线 LaTeX，另一张把 `api_base=` 空格及 `DedupConfig —` 的
  破折号识别得更准确，未发现正文缺失或语义退化。

**性能结果**（20 页、warmup 1、串行 batch=1、2 runs）：

| 指标 | 2026-07-31 基线 | 2026-08-24 当前 | 相对变化 |
|---|---:|---:|---:|
| 冷初始化 | 58.702 s | 71.990 s | +22.64% |
| 1 页 warmup | 11.017 s | 12.022 s | +9.12% |
| 20 页平均耗时 | 73.078 s | 75.158 s | +2.85% |
| 热吞吐 | 0.273679 页/s | 0.266108 页/s | -2.77% |
| 单页 P95 | 6.7566 s | 7.0275 s | +4.01% |
| GPU 峰值显存 | 8803 MiB | 8803 MiB | 0% |

当前两轮分别为 77.732 / 72.583 秒，旧基线为 75.458 / 70.699 秒；P50 为 2.976 秒、屏拍 P95
4.484 秒、PDF 页 P95 10.762 秒。GPU trace 共 483 个 500 ms 样本，利用率 mean/P95/max 为
16.1% / 67% / 100%，峰值温度 77°C、峰值功耗 173.17 W。正常关闭后无 Python/OCR/vLLM/benchmark
遗留进程，8119 端口未监听，GPU 回到 15 MiB / 0%。原始 OCR 与 trace 只保存在 Git ignore 的本机
`output/bench/w0_linux_vm_regression_20260824_control/`，未提交、上传或触碰客户数据。

**冷启动归因补测**：

- `init_elapsed` 只包住 `EngineManager.ensure()`，不含首张 OCR。使用同一个 Python 3.12.13 control
  interpreter，交替运行当前 HEAD 与原基线提交 `9b4ba2b26bb5fc3d0f2e8896cc4a618be544e35a` 各三次；
  每次均从 15 MiB / 0% GPU、8119
  未监听且无 OCR 进程开始。当前为 `63.291 / 63.261 / 61.191 s`（均值 `62.581 s`），原提交为
  `60.865 / 60.996 / 60.720 s`（均值 `60.860 s`）。当前 Paddle worker/layout 阶段均值约
  `6.16 s`，原提交约 `6.06 s`，没有出现十几秒的新 worker 初始化开销；差异集中在 server readiness。
- 原提交只以 TCP 端口可连接作为 server ready；当前必须读取 `/v1/models` 并确认唯一模型身份。两者默认
  都按 2 秒间隔轮询，完成时刻跨过一个轮询窗时会多记约 2 秒。仅在一次性配置中把轮询间隔缩到 0.1 秒，
  当前为 `59.313 s`，原提交为 `59.688 s`；去除采样量化后当前没有变慢。模型身份校验是正确性/供应链
  边界，不能为追求冷启动数字退回 TCP-only；若后续优化，应缩短或事件化等待并保留身份校验。
- 对当前 0.1 秒轮询路径做只读 cache 干预：向内核提示回收两份模型共 `2,062,460,651` bytes 的干净
  文件页后，初始化从 `59.313 s` 增至 `61.474 s`（`+2.161 s`）；再回收两个 OCR conda 环境中实际
  相关的 vLLM/torch/Paddle/PaddleX 等包与模型共 `13,426,557,487` bytes 的干净文件页后，增至
  `64.553 s`（`+5.240 s`）。文件内容未修改，实验后正常运行已重新填充所需页缓存。
- 首个 `71.990 s` 样本的 GPU trace 相对随后稳定样本，首次达到 200 MiB 从 `21.019 s` 推迟到
  `23.521 s`，首次达到 8 GiB 从 `47.536 s` 推迟到 `54.043 s`；延迟在 GPU 高负载前及模型/原生库
  装载期间逐步累积，启动前后均无其它 GPU 进程。已直接证明其中至少 `5.240 s` 来自文件页缓存冷暖；
  剩余一次性差异未能稳定复现，现有证据只能归到更广的宿主 I/O/调度状态，不能进一步编造单一代码根因。
- 因此 2026-07-31 的 `58.702 s` 单样本和本轮首个 `71.990 s` 单样本不具备冷启动回归判定力：二者
  readiness 契约不同，也都没有记录文件页缓存状态。后续 cold-start 基准至少要固定同一 readiness 契约，
  分开报告 warm-page/cold-page 口径，记录 server/worker 阶段，并采用不少于三次独立进程启动的
  median/range。全部诊断结束后 GPU 回到 15 MiB / 0%，8119 未监听且无 OCR/vLLM/benchmark 残留。

## 2026-08-24 · runtime review 六项补漏与二次减熵

**结论**：首轮 review 的 6 项均为真实 gap；二次交叉审计没有停在“测试能过”，又清除了首版修复中的
TOCTOU、显式 post-commit cleanup/readback 和取消/信号分类窗口。实现、回归与设计事实源已同步。本轮没有构建或发布 `.wsl`/
安装包，没有触碰客户数据、远端服务或 Git 历史，`C0` 发行门状态不变。

- production OCR 初始化把异常对象直接交给 `stable_failure_summary()`；坏 `__str__` 不再越过中央边界。
- controlled base 从私有目录创建开始统一清理 `BaseException`，发布前组装摘要/计数/结果，成功后不再
  重读大 tar 或调用外层 `rmtree`。package/base scratch 不再依赖隐式 `TemporaryDirectory.__exit__`；清理再失败时
  保留原控制流异常并尽力附固定 note，普通失败归一化为稳定 `ControlledBaseError`。
- 新增共享 Linux no-replace 发布原语：package lock 与 combined provenance 都先写入、设置元数据并
  `fsync` 私有临时文件，再以 `renameat2(RENAME_NOREPLACE)` 一步发布。原 hardlink + inode 回滚分支已删除，
  `os.replace` 也不再覆盖耗时构建期间出现的并发 target；摘要、计数与返回结果在发布前闭合。descriptor
  创建前先登记不可猜临时名，close 前移交可重试 owner；终态未知时只上报、不按 fd/inode 重试，也不引入会污染
  调用线程的 signal mask。rename 前也移交路径 owner，仅在 syscall 明确失败时重新接管，避免终态未知时误删并发复用路径。
- 正常终止后的 registry 摘管失败归一化为 `PROCESS_TERMINATION_UNCONFIRMED`；取消路径中的同类失败保留
  owner/writer 但不改写原 `CancelledError`，调用方仍可二次确认并锁存。
- watchdog 按 `signal.valid_signals()` 与可配置性分类：真实终止路径中的 `SIGKILL` 和 Linux libc 保留信号
  跳过非法 handler reset 与无意义 unblock 并直接镜像，不再把真实负信号返回码误报为 125。
- production manifest/readiness 示例使用唯一 required Paddle aggregate profile、当前 PaddleOCR 3.7.0、
  PaddleX 3.7.2、PaddlePaddle 3.3.0 与完整模型身份，host/state/API 测试 fixture 同步 canonical 版本；
  `models=[]` 明确为 host 不可达的历史兼容分支。

**验证**：原子发布/base/provenance 精确回归 `63 passed`，OCR、runtime host/state/API、构建、ownership 与
watchdog 的沙箱外受影响合集 `180 passed`。完整统一门禁为 Python
`2752 passed / 27 skipped / 3 warnings`、frontend `347 passed`、strict mypy `360 source`；Ruff、typos、
frontend typecheck/lint、secret scan、文档链接与 358 条路径变化的 license boundary 全部通过。19 条 OCR fixture
缺失基线未扩大。

**同日后续 P2 复核**：确认递归清理的 `FileNotFoundError` 还需区分顶层目录与已枚举子项。base、
package-lock scratch 和外层临时输出现在统一在异常后复查顶层路径；只有顶层确实缺失才接受幂等成功，子项
竞态则显式失败并阻止发布。新增四条精确回归；Python 3.12 的 atomic/base/provenance 合集 `67 passed`，相关
Ruff 与 strict mypy 通过。

## 2026-08-20 · runtime 关停、身份握手、隐私与 staging 评审缺口收口

**结论**：复核代码评审提出的 11 项缺陷后，确认均可在当前实现中触发，已按既有生产契约全部修复。
本轮只修改内部 Linux runtime、后端与测试/设计文档；没有构建、发布或分发新的 `.wsl`/安装包，没有
触碰客户数据、远端 issue、Git 历史或外部服务，`C0` 发行门状态不变。

**进程所有权与 runtime 状态**：

- worker graceful command 或 worker/server `terminate_tree()` 被取消后，仍以原受管句柄执行零宽限强杀
  和确认；只有确认整组消失才清句柄，否则保留 worker/server owner 并永久锁存 termination failure，
  `ensure()` 不得叠加第二套 GPU 进程。未知 engine 的取消结果也保守保留句柄并阻断重建。
- 首次 OCR warmup 已完成、但顶层 `mark_ready()` 因模型/profile 身份拒绝时，先同步锁存 manager 的
  runtime rejection，再在 GPU/switch 锁内关闭 worker/server；即使清理失败，后续状态与业务请求也不能
  复用或重建被拒绝身份。server `/v1/models` 的连接、写入、完整响应读取和关闭改为共享单一绝对
  deadline，并受剩余 startup deadline 限制，慢速逐字节响应不能刷新预算。
- production lifespan 单资源超时不再使用会等待取消收口完成的 `wait_for`；达到绝对 deadline 后取消并
  强引用跟踪未完成 task、回收其最终结果，同时立即继续 TaskManager、Pipeline 和 DB 等后续步骤。

**隐私与鉴权**：

- `slide_rectify` 与 `content_crop` 的明确客户 basename 统一作为 `PathLike` 交给 production 日志边界，
  含空格、无扩展名或未知扩展名的名称不再依赖有限正则猜测。中央稳定异常摘要捕获第三方 `__str__`
  乃至类型身份渲染抛出的任意 `BaseException`，回退为安全类型身份 HMAC，确保 TaskManager 仍持久化
  `FAILED`。
- production 在默认 device token 无法创建/持久化时以稳定 `TOKEN_PERSIST_FAILED` 拒绝启动；只有开发
  入口可保留临时认证 token，且来源标为 `unknown`，不伪装成可读取和轮换的 `device_file`。

**构建原子性与供应链门禁**：

- controlled base 的两个入口在 `resolve()` 前验证 `source_root` 的词法绝对性并逐级 `lstat` 拒绝
  symlink；已有空 target 由 `os.replace()` 直接原子替换，不再先删目录制造空窗或在发布失败时丢失目标。
- runtime prefix 的私有 wheel 快照须在 target 发布前删除并确认消失；清理失败保持 target 未发布。
  frontend `.js`/`.mjs`/`.css` 从同一个 `O_NOFOLLOW` descriptor 读取、扫描内联 source map 并复制，
  消除扫描与二次按路径打开之间的原子替换窗口。

**验证证据**：新增 21 项精确回归全部通过；受影响的 9 个测试文件合并回归为 `443 passed`。完整
`scripts/check_quality.sh` 各功能门完成：strict mypy 检查 358 个 source、Ruff、typos、TypeScript
typecheck、secret scan、文档链接和前端 42 个文件/347 tests 均通过；完整 Python 为
`2723 passed / 27 skipped / 3 warnings`，其中 19 条仍是既有 OCR fixture 缺失基线，未扩大零覆盖面。
首次完整门禁发现 `slide_rectify.py` 的公开基线混合许可声明缺失；补齐 Apache-2.0 与商业后继 SPDX
标记后，license boundary 独立复跑通过 358 条路径变化；纳入本条进度与已知问题文档后，完整统一门禁
再次运行并以 exit 0 结束。

## 2026-08-20 · issue #50：第二位置加密备份与外部恢复演练闭环

**结论与边界**：schema v2 加密备份已写入本人受控局域网 NAS 的专用目录，并直接从该第二存储位置完成
独立恢复复验；这次演练闭合 #50 的 Linux 侧第二位置验收。NAS 只保存备份文件，没有在 NAS 上安装程序、
修改服务配置或运行 DocRestore；Windows/WSL 设备就绪后的再次传输与复验仍是条件项，移交 #12/#13
跟踪，不作为 #50 的 Linux/运维收口门槛，也不用本次 Linux 演练替代 W0/Windows 真机验收。

**外部物料与访问边界**：

- 备份运行名为 `docrestore-pro-20260819T231712Z-eb9b86213cda`。源仓创建时工作树干净，记录
  `dev` HEAD `eb9b86213cda4adb32034667feb94dfcdaa18bc8`、8 个 refs、1 个 symbolic ref 和 537 个
  commits；manifest SHA-256 为
  `21a1930741213f6b4f49a39f3c0b943211bd0b44905ac62092b7be76b922cee3`。
- 口令由开发机仓库外的 `0600` 普通文件单独保存，没有写入仓库、NAS、日志或对话内容。NAS 通过开发机
  临时 CIFS 挂载映射为当前用户，专用目录为 `0700`、密文为 `0600`；记录中不保存 NAS 地址、share、
  挂载点或口令绝对路径。
- 复制先写同目录隐藏 partial，逐文件 SHA-256 与本机 staging 完全一致并 `sync`，再原子改名为最终
  run。外部复验通过后已删除本机加密 staging、明文 bundle 临时目录和摘要临时文件；NAS 最终副本与
  分离保存的口令是保留物料。

**恢复证据**：

- 直接以 NAS 最终目录运行 `scripts/offline_backup.py verify`，在全新的本机临时恢复根中完成 bundle
  解密、`git bundle verify`、bare fetch、HEAD/symbolic refs/refs 摘要/commit 数量比对与
  `git fsck --full`，恢复结果为上述 `dev` HEAD、8 refs、1 symbolic ref、537 commits。
- `source.bundle.enc` 为 42,966,992 bytes，SHA-256
  `e501c8e7f63dc7618f5aec88a5f7a4c0d9abfdacb2dd9c91a80d87bf04129a46`；结构化 snapshot 为 1 份。
  `benchmark-evidence.tar.gz.enc` 为 23,468,848 bytes，SHA-256
  `1575b97e21b81db23453b6e21c27016c62fefe5364f530f6768d04868eead4ca`；解密流复核覆盖 181 个文件、
  192,565,511 bytes，证据树 SHA-256 为
  `9df2529aca8bff842e7643c06c2afd031945497f8822f48c73e79e629b1706f4`。
- manifest、verification 及各自认证 sidecar 均通过；最终 verification 明确记录
  `bundle_restore_verified=true`、`git_fsck_verified=true`、`evidence_tree_verified=true` 和
  `remote_ci_verified=false`。全过程未向公开仓、公开 registry 或第三方网盘上传私有材料，也未备份
  模型。

**异常处置与门禁**：

- 首次创建按设计 fail-loud：2026-07-31 遗留、已被 PID 1 收养的 `gpu_sampler.py` 与 `nvidia-smi`
  仍在向后来改名的 aborted benchmark CSV 追加数据，导致解密复验发现证据总字节数不一致；partial
  自动清理，没有生成假成功备份。按进程身份、打开文件和父子关系确认后发送正常 `SIGTERM`，两进程
  均退出；证据树连续复核稳定后重建成功。该强杀父 benchmark 可遗留独立 session sampler 的问题已
  登记到 `known-issues.md`，不在 #50 中用宽松快照绕过。
- 沙箱内完整 pytest 再次停在已登记的 `test_code_mode_e2e.py` event-loop 唤醒问题；沙箱外完整串行运行
  `PYTHONPATH=backend bash scripts/check_quality.sh`、`bash scripts/check_diagrams.sh` 和
  `pre-commit run --all-files` 全部通过。Python 为 `2706 passed / 27 skipped`，其中 19 条是既有 OCR
  fixture 缺失基线；前端为 42 个文件、347 tests passed，lint 仅 2 条既有 Fast Refresh warning、无
  error。mypy strict 358 个 source、Ruff、typos、secret scan、文档链接、许可边界和全部 PlantUML 均
  通过；本地结果没有冒充远端 CI。

## 2026-08-14 · #48 Linux internal-only rootfs 技术闭环

**状态与边界**：#46 的 Paddle-only 自包含 OCR / 模型供应链已经在 Linux 真实 GPU/Office 环境闭合。
#48 本轮只收口 Linux technical artifact：代码、聚焦回归、静态门禁、受控 base、独立 A/B prefix 与
最终 `.wsl` 的确定性证据，以及 clean-rootfs GPU/Office 动态验收均已完成。本制品始终为
`internal-only`、`c0-approved=false`，不包含 Windows 导入、launcher、注册表、WebView2、升级/卸载
或真机生命周期，也不代表 #47 `C0` 已批准，不得发布或对外交付。

**受控 base 与 provenance**：

- base 从固定 Ubuntu 24.04 `linux/amd64` OCI manifest digest 出发，安全处理 OCI layer/whiteout，随后在
  `--network none` 下只消费同一离线闭包。package lock 精确登记 361 个包（354 个 `.deb`、7 个由固定
  OCI layer 继承），覆盖 CPython 3.12/venv/headers、glibc、GCC/binutils、LibreOffice 24.2.7、
  pandoc 3.1.3 与受控 fonts；361 份 notice、dpkg ownership、installed-tree digest 和九项 capability
  证据形成闭环。独立 A/B base 的规范 tar 字节一致，SHA-256 均为
  `fa8467d78026f228a174009418f172023d36e3ed6f6fd3bf23819ebb87f92b62`；package lock SHA-256 为
  `9c7704d334a4cf3536cf63bdd47ccf470648ae02b10323e7f2822fb371c17384`，base build lock 与合并后
  provenance SHA-256 分别同为 `847843d88854e37ee689dca4edfebda1516ecef5142fb92db7e0ceb4610a213f` 与
  `b08816b1efd797b43a79ed1a21837b84687b6095794bcac3ff89586854c29228`。
- materializer 先复核完整上游 dpkg payload，再只清理名称精确为 `ubuntu` 且 UID/GID 精确为 1000 的
  预置账户、同名组、shadow/gshadow、附加组成员和 subordinate ID；其他身份占用 1000 或交叉文件不一致
  一律 fail-closed。改写后的账户文件重新进入 owner、逐文件 SHA-256、installed-tree、base tar 与
  build lock，不能用清理前的上游 md5 冒充最终内容。
- 固定 `libllvm20:amd64@1:20.1.2-0ubuntu1~24.04.3` 的
  `/usr/lib/x86_64-linux-gnu/libLLVM.so.20.1` 带有指向不存在 guest 目录的上游
  `DT_RUNPATH=$ORIGIN/../lib`。materializer 只在 package/version/architecture、`.deb` SHA-256、owner、
  原始文件 SHA-256 与原 search path 全部精确匹配时原位删除该 tag 并覆盖旧 dynstr；变更后的文件、
  installed-tree、base tar、provenance 与 SBOM 全部重新计算，未创建虚假的 `/usr/lib/lib`，也未放宽
  rootfs native 结构、RPATH/RUNPATH 与 control Python 直接依赖门。
- 构建入口只接受严格 provenance schema v2。base fragment 绑定 OCI digest/diffID、package lock、清理
  路径、package→file owner、notice 与 capability；合并器先执行完整 #46 release verifier，再按唯一
  `.dist-info/RECORD`、模型 profile 和 manifest role 给 prefix 的每个非目录成员建立精确归属。未知来源、
  占位许可证、未登记文件或 hash/size 漂移都不能生成技术 SBOM。
- rootfs verifier 扫描 base 与 prefix 的全部 ELF，校验格式、machine、`PT_INTERP`、`DT_NEEDED` 字符串
  结构及 RPATH/RUNPATH；interpreter 与每个 search directory 都按 guest 语义解析，不借用目标文件父目录、
  构建 cwd、宿主 `LD_LIBRARY_PATH` 或 `ldd`。control Python 的 interpreter 与 direct `DT_NEEDED` 继续按
  冻结 terminal path/hash/size/mode 精确闭合；Paddle/torch/vLLM 的可选 native 对象则由最终 clean-rootfs
  production import、GPU 与 Office 动态验收覆盖。只有显式 WSL external-driver allowlist 可由平台注入，
  宿主 GPU driver 不进入 artifact。
- PEM 内容门禁只对
  `usr/lib/x86_64-linux-gnu/libgnutls.so.30.37.1` 的上游 GnuTLS FIPS/KAT 公开向量设置整文件身份例外；
  路径、文件 SHA-256、dpkg owner/source/version、`.deb` 输入、installed-tree、SBOM component 与上述
  package lock 必须全部精确匹配，且 leak marker/source-map 扫描仍执行。该例外不得泛化到 ELF、包或目录。

**staging 与 A/B prefix 确定性**：

- wheel 在安装前进入不可变快照；NumPy、Ray、pandas、LiteLLM、模型 `.gitattributes` 和 PyCryptodome
  `Crypto/SelfTest/**` 只按确认过的精确路径处理。PyCryptodome 裁剪仅允许 Paddle client/server，要求整树
  普通文件全部由直接 `pycryptodome-*.dist-info/RECORD` 唯一拥有且 hash/size 匹配，固定执行“原子更新
  RECORD → 删除整树 → 复核”；control/其他角色、symlink、特殊文件、未登记或多 owner 均拒绝。
- pure-Python wheel 中 ELF 的 RPATH/RUNPATH 只保留有效 guest 相对搜索项，并同步更新唯一 RECORD 的
  hash/size；绝对、空、越界或不存在项不会随 prefix 交付。rootfs 复制阶段不再用二次静默删除掩盖
  staging 缺口。
- clean-rootfs 容器中的 `runtime-host` 合法作为 PID namespace 的 PID 1。watchdog 旧参数门误拒
  `expected_parent_pid=1`，导致监督器在 target 启动前固定返回 125；现只拒绝小于 1 的 PID，PPID 精确
  匹配与 liveness pipe EOF fail-closed 语义不变，并由真实 watchdog/target/session/pipe 回归覆盖。
- 两个不同绝对 source root 使用相同冻结输入独立构建，最终各含 62,310 个普通文件；DocRestore wheel
  SHA-256 为 `f33c2ea011fe7a7bc6eb877c5f629ea7117744fec969274cdd09ea348cbdd0e0`，逻辑 source
  inventory SHA-256 均为 `5333581c07fbcce339cda91d0ade54bd52a6fda74f55c424fe6ea740e3a1b886`，source
  revision 为 `worktree-5333581c07fbcce339cda91d0ade54bd52a6fda7`。A/B prefix
  `diff -qr --no-dereference` 无差异，manifest、runtime dependencies 与 Paddle profile SHA-256 分别同为
  `022fe560aa66e10e79c41f42bb3229691f04c06d59afb1314668bed13e2b03e2`、
  `ab4a736e373562ff901a038594cc828cf62e0b9ddde0d4d7e396e3078e3e11c1` 与
  `c2b2cd0aaebc1093da793d0a6e343950963a7713a482b3caf2509deac5c141d6`；prefix 内容与元数据
  inventory SHA-256 分别同为 `858df84be58fc57e8e6415e8262c39d20817a98452c25dae3b0ddcc16cb80e4e`
  与 `6f09e0321ef54c16f21ee2b0d3c0958a1fce606c67c4c0b75dba7692de1c141e`，A/B regular file
  不共享 inode。

**最终制品与动态证据**：

- 独立 A/B `.wsl` 均为 11,701,539,554 bytes、88,914 个 rootfs member，SHA-256 均为
  `0926e767e2ba7f73765cf922b4f0d5e90be3ea337ab2ae6d2a621f110b231be7`；`cmp` 逐字节一致，
  且 A/B regular file 的 device/inode 交集为空。
- A/B `artifact-inventory.json`、`sbom.cdx.json`、`notices-input.json` 与 `INTERNAL-ONLY.txt`
  逐字节一致，SHA-256 分别为 `6c783305012344a3425e788c2a3558305ee991384133a56d566293fe22c966d5`、
  `9da44c0ecf3f57a35f9f5d100c33ad08b2490ffb7ced6069f93106d401dc7d0a`、
  `8d0ab6ccbb3f62afb8be334fe164fd6e793bc49fdc2ab68fc5623fe6068661c7` 与
  `228659ad372f132fbf785e970e136712d825ba07740482ef159fda9933535c0a`。notices tree 的内容与
  元数据 inventory SHA-256 分别同为 `1fc0fdedcf3e991b0de5ed80a3dab278c410423f9741854480710b4c9f30685b`
  与 `e79f2c047803d84e6b15861987d2e69c715a371b3b181a1554e82a97e2eec944`；完整 artifact tree
  对应摘要分别为 `ed3886300447289802568220f9112749697e8212528af4326fd9234fb5f551f9` 与
  `463010c97bfcc2d8d4c0aacdad3f5720092b030f7c15b6f1ecaf2f1759d31442`。
- 直接导入 `.wsl` 后，在无 checkout、宿主 prefix/Python/stdlib/headers/system library/pandoc bind，
  `--network none`、rootfs 只读、UID/GID 1000 和最小可写根条件下的 install verify、profile readiness、
  malformed 隔离、document-VL+DOCX、code-basic+ZIP、PPT-VL+PPTX、`503 starting → 200 ready`、日志/环境
  sentinel、GPU active、SIGTERM exit 0、进程/端口/GPU/registry/lease 清理均通过。证据目录为
  `/tmp/docrestore48-clean-rootfs-final.pid1-v6.AL9YkW`；`final.json` 与 `artifacts/final.json` 字节一致，
  SHA-256 为 `7122873cc5c2036cd353ad445eb6af6d01b159c4660c1bbff6282838ec96b2ee`，状态为
  `passed`；`evidence-digests.json` 覆盖其余 34 个 artifact 文件且逐项摘要通过。
- NVIDIA Container Toolkit 为 `--gpus device=0` 向 guest 注入 103 个新增和 18 个元数据变更路径；精确
  policy 只允许受控 NVIDIA `/etc`、`/run`、`/usr` A/C 项，并继续拒绝删除、应用路径和未知库。
  `HostConfig.ReadonlyRootfs=true` 与 guest `/` 为只读同时成立。首次 finalizer 的“diff 必须为空”误判后
  未重跑业务链；image identity/layer 与 ports-clear 只由已存在的 import 和 sanitized container inspect
  离线推导，`image-derivation.json` 明确不声称新增 raw image-inspect 采样。
- 运行前后 `.wsl` SHA-256 均为
  `0926e767e2ba7f73765cf922b4f0d5e90be3ea337ab2ae6d2a621f110b231be7`，verify before/after 均通过；
  最终进程、18080/18119 端口、GPU compute、registry、临时 registry、lease、容器、镜像与挂载均无残留。

**最终门禁**：staging、base materializer、provenance merge、rootfs artifact 与 watchdog 聚焦组合为
`221 passed`。显式绑定本仓 `backend` 后，全仓 `scripts/check_quality.sh` 通过：strict mypy 检查 358 个
source file，完整 Python 回归为 `2706 passed, 27 skipped, 3 warnings`（19 条既有 OCR fixture 缺失零执行
基线未扩大），前端 Vitest 为 `347 passed`；Ruff、typos、TypeScript typecheck、secret scan、文档链接、
license boundary 与 `git diff --check` 均通过。首次在受限 sandbox 运行 pytest 时因异步 I/O 停在
`ep_poll`，宿主同命令已越过对应测试并完整通过，不把被中止的 sandbox 运行计作门禁证据。

## 2026-08-13 · #46 Paddle-only 自包含 OCR / 模型供应链 Linux 闭环

**结论**：#46 在本机 Linux Paddle-only 边界内已完成代码与真实 GPU/Office 验收。这不包含
DeepSeek，也不代表 #47 C0 对外发行生效、#48 clean-rootfs/WSL artifact 完成或任何 Windows
实现。本轮没有修改远端 issue 状态。

**自包含与供应链**：

- staging 从三套离线 wheel 闭包构建固定 `/usr/bin/python3.12` control、Paddle client 和
  Paddle vLLM server；所有 wheel 在 pip 前进入私有不可变快照，安装后复核 distribution、
  RECORD、hash/size、许可材料、native 边界与 `-B -I` import/probe。server 闭包锁定
  PaddleX 3.7.2、torch 2.8.0+cu128、vLLM 0.10.2、xformers 0.0.32.post1 与本机从源码重建的
  flash-attn 2.8.2 wheel（SHA-256 `af7512e38e41c2c4a05fe1ebf6121925fe18f2b34bc15b79bdb097ff8af55bd7`）。
- aggregate profile 固定为 `docrestore-paddle-suite@paddleocr-3.7.0-v1`；六个模型的逻辑槽位、
  model ID、40 位 revision、必需文件、YAML/JSON/PIR/safetensors 身份与整树摘要均 fail-closed，
  并拒绝未水合 Git LFS pointer。host 只从已验 manifest/profile 派生固定解释器、worker、
  server bootstrap、backend config 与 model dirs；worker 在构造 Paddle pipeline 前独立复核同一套身份。
- production 只暴露 canonical Paddle provider/model。子进程使用最小环境，拒绝 token、代理、
  compiler、Python/Conda 与 loader 注入。固定 `server-bootstrap` 在任何第三方 import 前清除
  `LD_AUDIT` / `LD_LIBRARY_PATH` / `LD_PRELOAD`，并阻止 OpenCV 后续写回泄漏到 vLLM 孙进程。
- readiness 按切换、受控 worker restart、非预期进程死亡与模型握手迁移，不再伪报旧
  `ready`。production worker/server 由 watchdog + 持久 ownership registry 绑定，TERM/KILL 每阶段
  复核 PID/starttime/PGID/SID/UID；未确认清理时 fail-loud。Uvicorn 0.52 的 graceful signal replay
  在 host 清理边界内消费，SIGINT/SIGTERM 可正常 exit 0 并完成 registry/lease 收口；
  `force_exit` 仍映射为 `RUNTIME_SHUTDOWN_FAILED`，SIGKILL 语义不变。

**可重现构建证据**：

- 最终 DocRestore wheel SHA-256 为
  `8c30b5a254f86738d9071537526425a00d088abd74a1432d11a1d4d83f2feb53`；两个不同绝对 source root 和
  target 顺序构建出 `/tmp/docrestore-paddle-prefix-closed-a.6OvlpI` 与
  `/tmp/docrestore-paddle-prefix-closed-b.0VwHV0`，共同 source revision 为
  `worktree-a03f15800bf697a700dc9469ceaf925d5145c757`。
- 两份 prefix 各含 62,659 个普通文件，从空 cwd 执行 `runtime-host --verify-install --json`
  均返回 `RUNTIME_INSTALL_VALID`，且验证前后未改写 prefix。manifest/profile/dependencies SHA-256
  分别为 `a7856a0776833b2316fb42e4d5a0346d78b947b2a84785d0820b6a524708aa47`、
  `218968b323a066822a35ca38ca7e2dc3cb82e9bff2874c777368fee08f8a83c5`、
  `72b313e551ea26ef35247c95a398876f4e4bb2dc99a4bd65f4648b6b162815a0`；两树逐文件字节/元数据
  fingerprint 均为
  `fc0b815134878b7f70de68905d5fd22a1cbd30cfa03fa091243829d48c48a374:ade6f0a8c16b122abb29b173b1badea028a5daaf63748865a952704db10abac3`。
- 提交前已清理失败构建、重复 B prefix、私有 source-root、probe、编译解包目录与失败 evidence；本机仅保留
  可复核的最终 A prefix、最终 DocRestore/flash-attn wheel 和成功 evidence，历史双构建摘要仍由上述
  manifest/profile/dependencies 与逐树 fingerprint 固定。

**真实 Linux GPU/Office 验收**：

- 在固定 Paddle 镜像 digest `sha256:7f5ddd587a2deffd7adf8fbba0627e30740c907afb85a3a1b8cfb30939acb5f0`
  中使用 RTX 4070 SUPER，容器 `--network none`、prefix 只读、production UID 65534 运行。最终
  evidence 为 `/tmp/docrestore-paddle46-final-evidence.I6J9Q7`，
  `artifacts/final.json` 记录 `status=passed`，prefix 验收前后 tree SHA-256 同为
  `ed961bdedbcd89adb82e1e368b578444edda0ef5721d6c0867469317f7e47089`，前后 install verify 一致。
- 故意 malformed 图片任务失败后 runtime 仍回到 exact `ready`；真实 document-VL 完成 Markdown +
  DOCX，code-basic 完成 `app.py`/files index/ZIP，ppt-VL 完成 Markdown + PPTX。basic↔VL 两次
  切换都观察到 HTTP 503 `starting` 后回到 HTTP 200 `ready`；source image、result schema、ZIP/OOXML
  成员与字节摘要均经证。
- Phase A 的两个进程组、4 个直接进程及 6 个登记进程通过环境审计，未发现
  token、代理、compiler、Python/Conda 或 LD 注入；query/log sentinel 无泄漏。优雅 SIGTERM
  exit 0 后端口、进程、GPU、registry 全清，lease 为 0 bytes。Phase B 在 exact ready/GPU active
  后 SIGKILL host，watchdog 清理两组且端口/GPU 回基线；同 roots 重启后再次 exact ready，
  7 个旧 PID/starttime/PGID 身份全部消失，最终优雅关闭再次完整收口。caller cwd 保持空、
  验收容器/GPU compute app/18080/18119 监听均无残留。

**门禁与剩余边界**：供应链、host/OCR/readiness、supervisor/watchdog、API/UI 的聚焦回归，
Ruff、strict mypy、TypeScript typecheck/lint、Vitest、文档链接、PlantUML、license boundary、secret scan 与
`git diff --check` 均已通过；最后的 loader bootstrap 回归为 52 passed，host signal 回归为
27 passed。提交前完整 Python 回归为 `2607 passed, 27 skipped`（19 条既有 OCR fixture 缺失零执行，
基线未扩大），前端 Vitest 为 `347 passed`，`pre-commit run --all-files` 全部通过。C0 仍因正式 EULA、
第三方/模型再分发结论、最终 SBOM/签名/真实发行包复核
而关闭；本 prefix 只是 internal-only Linux 验收制品。当时 #48 的完整 base provenance、全量 ELF
结构/guest search path、control Python direct-needed terminal 门与 clean-rootfs/WSL 动态验收仍是独立
后续，不用本次 GPU 容器证据替代。

## 2026-08-13 · #46 Paddle aggregate profile 固定身份收口

Paddle-only aggregate profile 的首版身份固定为
`docrestore-paddle-suite@paddleocr-3.7.0-v1`。control schema、stager 与 builder CLI 共享同一组常量，
CLI 为兼容既有自动化保留两个必填参数，但只接受唯一固定值；stager 在创建 target 前再次 fail-closed。
host 独立核对顶层 runtime manifest 的 aggregate model，worker 不导入 control package，在脚本内复制固定
常量并同时核对调用参数和 profile 内容，因而顶层 manifest、profile 与 worker 参数即使对任意 label
保持彼此自洽，也不能伪装成 canonical 供应链身份。本轮没有触碰 Windows 支持或 supervisor/watchdog。

回归覆盖 schema、stager、CLI、host 及 worker 两侧身份漂移：profile/worker/CLI 完整测试组
`75 passed`，host/stager 相关回归 `25 passed`；相关 10 个 Python 文件 strict mypy 与 Ruff check 通过。

## 2026-08-13 · #46 受管进程终止 fail-loud 与 PGID 复用防护

`ProcessSupervisor` 新增稳定 `ProcessTerminationError`（`PROCESS_TERMINATION_UNCONFIRMED`）：
SIGKILL 后确认超时或 `/proc`/信号异常时保留内存与持久登记并向调用方传播，不再正常返回。
独占组终止全程固定 `ManagedProcessGroup` 身份快照，TERM 与 KILL 前分别复核；宽限窗口内保存身份已
消失时不向可能复用的同数字 PGID 发 KILL。同步恢复在 KILL 后有界确认并返回 bool，未确认时拒绝新
host 启动。

production track 顺序收口为 registry 原子提交 → atexit 注册 → 内存发布；callback 注册失败不回滚
registry，重复 track 的既有 callback 读取 ready 后刷新 snapshot。Paddle worker/server 在终止未确认时
保留受管句柄并锁存 manager failure，后续 `ensure`/spawn 一律重抛稳定错误，只有完整 host 重启恢复后
才能重建。本轮未重建 prefix，也未实现 Windows 支持。

验证：supervisor 完整聚焦 `63 passed`，OCR manager + Paddle worker `124 passed`；本轮相关 strict
mypy 13 个源文件、Ruff 与 `git diff --check` 通过。

## 2026-08-13 · OCR canonical capability 与显式 model 拒绝

OCR 请求语义收口为“仅省略时继承服务端默认”：任务与 warmup 显式传入历史或错误
`paddle-ocr/*` 时原样进入 production profile 守卫并返回结构化 400，不再静默改写。
warmup `model` 改为可省略，后端从 `EngineManager.default_config` 落地 canonical model。
`GET /ocr/status` 新增稳定 `default_model` 与 `available_providers`，同源前端以此统一驱动
选择、预热、状态匹配和任务提交；Paddle-only production 只展示 profile model，不展示
DeepSeek 或历史 `ppocr-v4`。能力未加载时表单 fail closed，不用前端硬编码伪装服务端能力。

定向验证：后端 OCR API/请求守卫 `45 passed`；前端 TaskForm/NER/API client `42 passed`；
TypeScript typecheck 通过，ESLint 无错误（仅两条既有 Fast Refresh warning）。用 production
Paddle-only mock capability 完成 1440×1800 真实 Chrome 截图复核，选择器只显示 PaddleOCR，没有
DeepSeek 选项，布局无溢出。本轮没有触碰 Windows 路径。

## 2026-08-13 · Paddle VL profile/version 固定映射收口

production Paddle profile 新增必填 `server.pipeline_version`，并把 VL 身份冻结为三项固定映射：模型
artifact ID `PaddleOCR-VL-1.6`、PaddleX server registry 名 `PaddleOCR-VL-1.6-0.9B`、client
pipeline version `v1.6`。staging spec/CLI 在复制前拒绝三项漂移，host 只从已验证 profile 注入
pipeline version；production init 显式传入 worker，worker 再独立校验 profile、调用参数和
`vl-recognition` artifact，校验通过后才构造 Paddle pipeline。开发模式不带 production profile 的既有
版本选择保持不变。本轮没有触碰或声称完成 Windows 路径。

定向回归覆盖 server 名误用 artifact ID、artifact ID 误用 server 名、profile/调用参数 version 漂移，
并断言 worker 的 `PaddleOCRVL(**kwargs)` 构造调用收到固定 server 名与 `v1.6`。相关五个测试文件
合并运行结果为 `179 passed, 5 skipped`；worker profile 专项为 `24 passed`，Linux loopback server
编排为 `49 passed`。相关六个源文件 strict mypy、Ruff、Markdown 文档检查与 `git diff --check` 均通过。

## 2026-08-12 · issues #46/#48：发行门禁复核缺陷收口

对 Linux-only runtime 与内部 rootfs 制品做完整构建链复核后，确认并修复九类不能作为取舍接受的缺陷。
rootfs builder 不再把连续的默认敏感内容签名打进自身 wheel，完整 prefix 扫描无需设置源码例外；base tar
的 hardlink 在物化为普通文件后按每个最终路径重新计入逻辑展开上限。source map 门禁统一识别大小写、
`=` 两侧空白、跨扫描 chunk 的内联 `data:`，并拒绝 `.js.map.gz` / `.css.map.br` 等复合 suffix，不能靠
压缩外层或格式差异绕过。

staging 对 wheel 安装前后的 control Python 绑定 descriptor、inode、mode、size 与 SHA-256，并在再次
执行该解释器前拒绝任何 distribution 声明固定 venv `bin`；console script 删除会先核验唯一 RECORD
owner 与 hash/size、原子同步 RECORD，再删除物理文件，最终所有 RECORD 目标与 site-packages 普通文件
都必须形成一对一闭环。PEP 610 清理只处理直接 `*.dist-info/direct_url.json`，包内同名资源保留；
`licenses/`、`license_files/` 及直接 `LICENSE` / `LICENCE` / `NOTICE` / `COPYING*` 材料在任何 bytecode
或开发子树裁剪前先验唯一 owner 与非空 hash/size，许可证目录中的合法 `examples/tests` 保留，其余
`.git` / `__pycache__` 等仍 fail-closed。

production 日志脱敏移到 `Logger.makeRecord` 的 post-`extra` 边界：异常正文、traceback、`exc_text`、
`stack_info` 与预格式化 traceback 全部收敛为稳定码和进程随机密钥 HMAC 引用，同时保持真实 Uvicorn
`AccessFormatter` 五元组及 TTY `DefaultFormatter.color_message` 契约。明确的客户代码文件名调用点改传
`PathLike`，`.cc` / `.py` / `BUILD` / `Makefile` 均不再落盘。host 强制 `lifespan=on`，除 startup 状态外
还检查 Uvicorn 的 `shutdown_failed` 与 `error_occurred`，资源关闭失败以
`RUNTIME_SHUTDOWN_FAILED` 非零退出。

项目 Python 3.12 下 staging + rootfs 聚焦回归为 `81 passed`，完整 runtime 为 `168 passed`；全量后端
为 `2390 passed, 27 skipped`，其中 19 项仍是既有 OCR fixture 缺失零执行，基线没有扩大。全仓 strict
mypy 检查 338 个文件、Ruff、typos、前端 typecheck/lint/Vitest `345 passed`、密钥扫描、文档链接、
license boundary 与 `git diff --check` 全部通过。质量脚本最后的裸 `pytest` 仍会命中机器上指向另一
checkout 的旧 editable 安装；以项目 Python 3.12 和显式 `PYTHONPATH=backend` 跑上述全量回归通过，
没有用修改 staging 或测试 fallback 掩盖环境污染。此次仍未实现或声称 Windows 导入、launcher、注册表、
WebView2 或真机生命周期；真实 GPU/Office、完整模型供应链与 C0 继续保持 Open。

首次 push 触发的 CI run `31588974409` 中 Diagram 成功，Quality 在后端测试阶段失败：runner 仍用
Python 3.11 重打出 `cp311` native wheel，却把它交给固定 `/usr/bin/python3.12` 的 control；另一个
runner 差异是 `python-is-python3` 提供 `/usr/bin/python` alias，使 `sys._base_executable` 偏离固定
`python3` symlink。修复不放宽 production
ABI：Quality lane 改用 3.12，新增全量 3.11 backend compatibility lane；其中只有五项需要从当前
解释器重打 `cp312` native wheel 的完整 staging 用例按 `cache_tag` 明确 skip，其余 runtime 测试照常
执行。两个 lane 均先移除该兼容 alias 并断言固定 `python3 -> python3.12`；base probe 仍只接受
`/usr/bin/python3`，没有新增 production allowlist。后续 CI run `31590919063`（head `6a0186e`）最终为
`success`：Quality gates（4m44s）、Python 3.11 compatibility（1m46s）和 Diagram compile check（45s）
三个 job 全部通过。

## 2026-08-12 · issues #46/#48：Linux-only production runtime 与内部 rootfs 制品

按 `#10/#8 → #46 → #48` 的依赖链推进，但明确不实现 Windows 导入、launcher、注册表、WebView2、
卸载或真机生命周期代码。#46 先冻结 Linux runtime 契约并落地 `runtime-host`：release prefix 与八个可写根
显式分离，生产装配禁止源码树/Conda 自动探测，Storage、数据库、临时目录、模型、配置和日志全部由绝对
路径注入；启动前校验 manifest、Python/stdlib/ELF 依赖、worker/config 精确路径与前端摘要，提供鉴权
readiness、稳定错误码、SPA fallback、进程 lease、有界启动/关闭和生产日志脱敏。持久化任务在
create/hydrate/retry/resume 时只复用业务字段，并以当前 runtime 的 provider allowlist、解释器、worker、
server 与模型路径重建 OCR 配置，不能借旧快照重新启用源码树或未声明 provider。

staging builder 以离线 wheelhouse 和已构建前端生成唯一上游 prefix，严格 allowlist，移除测试/benchmark/
example 子树并同步校验 wheel `RECORD`，拒绝 symlink、特殊文件、路径逃逸和 loader/Python/Conda/PIP 环境
注入；wrapper 固定 `/usr/bin/python3.12`、`-B -I`，从自身位置解析 prefix。内部 #48 builder 只在 Linux
生成确定性 gzip rootfs artifact，绑定 base provenance、Python stdlib 投影、ELF 身份、逐文件 inventory、
CycloneDX 技术骨架与 notices，并在复制和最终归档后重新核验；没有调用 `wsl.exe` 或生成 PowerShell。

真实 staging 使用 66 个本地依赖 wheel 与前端 production build，生成含 7,950 个文件的 prefix；从空
工作目录清除 Python/Conda/loader 注入后，`runtime-host --verify-install --json` 返回
`RUNTIME_INSTALL_VALID`，build id 为 `w1-linux-20260812-final`。真实 host 在 loopback 上验证了 healthz
200、readiness 未鉴权 401、鉴权后因 OCR 初始化失败返回 503、SPA deep-link 200；Uvicorn access/default
log 均正常格式化且没有内部 traceback，错误日志只含稳定码和 HMAC 引用。SIGINT 后应用完整 shutdown，host/OCR
端口均释放且没有残留进程；退出后同一 prefix 再次完整 verify 通过。项目 Python 3.12 的完整 runtime
套件为 `114 passed`，全仓 Python 回归为 `2340 passed, 27 skipped`；27 项均为既有条件跳过，其中 19 项
因未入库 OCR fixture 零执行，基线没有扩大。全仓 strict mypy 检查 338 个文件通过。

这不是 OCR 成功验收：production server interpreter 在 `-I` 下能导入 PaddleOCR/PaddleX/vLLM，却缺少
PaddlePaddle，说明现有外部环境依赖 user site、并非自包含制品；runtime 因此正确 fail-closed。stager
目前仍声明 `models=[]`，worker 也未形成 required/optional engine profile 与精确
`model_revision/model_manifest_digest` 供应链，不能满足模型版本验收。完整 OCR/Office/models 外部运行时
尚未全部受 manifest 约束，递归 ELF closure、未知第三方绕过 XDG/专用变量写入 passwd HOME、host
`SIGKILL` 后孙进程处理、完整 base clean-rootfs 动态 smoke、真实 GPU/Office、Windows 实机和 C0 均未
闭合。因此 #46/#48 保持 Open，只把 Linux 可独立完成且已有证据的阶段交付落地。

## 2026-08-12 · issue #46：Linux production runtime 安全与生命周期收口

在不实现 Windows/WSL 实机路径的边界内，补齐 Linux host 的剩余 fail-closed 契约。lease 在任何
`chmod` / truncate 前以及 release 时复核 owner 与 hardlink 数，拒绝外部 inode 且不修改目标；八个
可写根除字面路径互斥外，还按 `(st_dev, st_ino)` 拒绝实体别名，并逐根执行不跟随 symlink 的
write/file-fsync/unlink/directory-fsync 探针。manifest/host 不再按 basename 搜索 worker/config：worker
绑定固定 `libexec/docrestore/` 路径，config 只允许固定目录的直接 JSON/YAML 文件，serve 在创建 roots
前完成所需 artifact 解析。

Uvicorn 运行函数返回后若从未进入 `started`，host 现在以 `RUNTIME_START_FAILED` 非零退出。production
lifespan 使用独立的 15 秒逐资源关闭上限，某步超时或异常仍继续释放后续资源；production startup
rollback / shutdown 日志与向上异常只携带稳定码和固定步骤名，开发入口仍保留 traceback。该上限与
Uvicorn 的 HTTP graceful shutdown CLI 契约相互独立，没有新增或复用第二份 Uvicorn 配置。

验证包括 runtime hardening 聚焦 `43 passed`，其余 runtime 非 staging 组合通过；API lifecycle 在项目
Python 3.12 环境为 `12 passed`，并通过对应 Ruff、format check 与 strict mypy。当前 shell 的测试进程是
Python 3.13，staging fixture 会从已安装 distribution 生成 `cp313` 的 `pydantic-core` wheel，而 builder
按产品契约固定 `/usr/bin/python3.12`，因此该环境下 staging 为 `12 passed / 4 failed`，四项都在 pip
兼容性检查处终止、尚未运行到本轮 manifest 逻辑；未通过修改 staging 或加入 fallback 掩盖解释器错误。

本轮没有修改 HOME，也没有触碰 rootfs、Windows/WSL、安装器或发行逻辑。启动时 inode 身份快照不能
替代 mount namespace；有权在进程运行中重新挂载目录的主体仍需后续 sandbox/mount 隔离。C0、真实
Linux GPU/Office、Windows 实机与完整发行验收继续保持关闭。

## 2026-08-12 · issue #10/#8：Storage 依赖链验收闭环

补齐 #10 代码合入后缺失的验收证据。以直接父提交 `70a0364` 与实现提交 `0c227ad` 运行同一确定性
三模式 API harness，文档/代码/PPT 均完成上传、处理、预览和下载；两边 24 个完整输出文件未经规范化的
集合、大小与 SHA-256 全同。下载 ZIP 仅 entry mtime 不同，解压后的逐文件摘要全同，未把容器元数据
差异误报成字节相等。

实测确认 issue 原验收文字存在矛盾：父提交三个 FileResponse 端点没有 HEAD route，`curl -I` 为 405；
实现提交新增 HEAD 后为 200。验收据此修正为 GET/Range 状态、响应头与内容前后等价，HEAD 405→200 是
明确兼容增强。当前实现再用真实 Linux GPU 完成三模式：书页照片走 PaddleOCR-VL；临时连续行号 IDE 页
走 Paddle basic 并生成源文件；屏摄照片走 PaddleOCR-VL 并成功导出 PPTX。task asset、processed image、
upload file 均取得 HEAD 200 与 Range 206，ZIP/PPTX 完整性通过；结束后端口、worker 与 GPU 进程无残留。
脱敏后的详细证据见 [issue #10 验收报告](issue-10-storage-acceptance.md)。

验证：PR #51 的 Quality/Diagram CI 全绿；当前提交聚焦 Storage/API/TaskManager 为 `134 passed`。
真实运行同时复现了 shell 仅有 `http_proxy`、缺 `NO_PROXY` 时 OCR worker 把 localhost 请求送进代理的
问题，已把处理经验补回唯一 known-issues 台账。#10 与 P0 Epic #8 具备关闭条件；下一依赖项为 #46
Linux production runtime，本轮边界明确不实现任何 Windows/WSL 实机代码。

## 2026-07-23 11:46 CST · issue #40/#41 验收阻塞项闭环

为 #40 补齐可重复执行的内容级回归：验收工具从 CPU A6 候选与 GPU VL 参考 Markdown 产物规范化生成
不含明文的 trigram 指纹，提交的快照不包含相机文件名、OCR 正文关键词或旧乱码字面量；测试会重新计算
逐页 precision/recall/F1、好页字符比、总字符比、RSS 与受控耗时门禁，不能靠预写 `passed` 绕过。10 页验收
字符比 `96.775%`，逐页最差 precision/recall `91.002%/86.128%`，好页字符比 `99.702%`，峰值 RSS
`6,380 MiB`，候选/基线耗时 `239/314 s`，全部满足 issue 约定。

为 #41 使用同一批五页 schema v5 基线输入重跑当前 schema v6：逐页 `result.mmd` 和规范化
`label+bbox` 摘要均 `5/5` 相同，bbox 总数保持 `40`，所有 manifest 均为 `coordinate_space=input`
且不生成 `coordinate_image.png`。旧 worker 与 Pipeline 两轮共 10 个重复 PNG、`74,672,096 B`，当前
归零；逐页尺寸、计数、存储和新旧耗时已写入独立验收报告。derived、裁剪、resume、旧 schema 失效及
hash/path/symlink fail-closed 继续由既有聚焦测试覆盖。

新增验收工具、两份脱敏快照和 6 项正反回归。#40/#41 相关聚焦测试 `154 passed`；完整质量门禁通过
strict mypy（294 个源文件）、Ruff、typos、前端 typecheck/lint、Vitest `344 passed`、文档链接、密钥
扫描及后端 `1990 passed, 29 skipped`。19 项 OCR fixture 缺失零执行保持既有基线；ESLint 仅有 2 条
既有 Fast Refresh warning，pytest 仅有 1 条依赖弃用 warning。本次 9 个变更文件的 pre-commit 全部
通过；全仓模式仍会重现既有的分批 mypy 环境误报及把两张 PNG 当文本扫描的 typos 误报。

## 2026-07-23 00:11 CST · 手动裁剪编辑态保持整图预览尺寸

修复手动裁剪从无框预览进入编辑态后竖图明显缩小的问题。根因是预览图按可用宽度展示，而输入裁剪
编辑器复用了固定 `52vh / 560px` 高度的缩放视口；`fitRegion` 为保证整高裁剪框完整可见会取宽高缩放
的较小值并保持 `zoom=1`，因此短窗口里的竖图被高度反向压窄。现由 `CropZoomViewport` 暴露原图宽高比，
仅 `CropPanel` 专用视口改为按该比例随宽度撑高并保留最小操作高度；插图重截对话框和代码放大镜继续
使用固定高度，既有“框完整可见”几何也未改回曾被否决的宽度强放大。

新增组件宽高比输出与竖图同尺寸几何回归测试。完整质量门禁通过 strict mypy（292 个源文件）、Ruff、
typos、前端 typecheck/lint、Vitest `344 passed`、文档链接、密钥扫描及后端
`1984 passed, 29 skipped`；19 项 OCR fixture 缺失零执行保持既有基线。真实 Chrome 对照页测得同一
竖图选择前后均为 `560.0px` 宽，上下边框及 8 个手柄完整可见，截图保存为
`screenshots/current.crop-size.png`；临时验证页面已删除。

## 2026-07-22 23:06 CST · 文档 / PPT / 代码模式分离输入预处理

按模式拆清照片预处理入口：文档模式提供默认开启的“自动正文裁剪”和独立手动裁剪；PPT 模式提供默认
开启的“自动透视矫正”和独立手动裁剪；代码模式只提供手动裁剪，“代码栏二次 OCR”移入代码识别高级
设置并默认关闭。切换模式会清掉当前手动框，新输入源会清掉手动状态并恢复各模式默认开关，避免上一批
照片的选择串到下一批。代码/PPT 的界面、预热、状态匹配和任务提交分别锁定 Paddle basic / Paddle VL，
文档模式继续保留用户 OCR 选择。

手动框对三种模式均为逐页最高优先级，不再叠加该页自动正文检测或透视矫正；“保持整图”以全幅框作为
显式 no-op sentinel，既不重编码图片，也不会因删除框而重新触发自动处理。“恢复自动处理”才删除该页框。
代码/PPT 打开手动面板时以 `suggest=false` 只列图片和尺寸，不运行文档正文检测。文档自动裁剪开关写入
`OCRConfig.enable_content_crop` 任务快照，retry/resume 保持用户选择，且不能绕过服务端总开关。

代码手动裁剪同时收紧了坐标与缓存根契约：`PageOCR.ocr_input_path` 记录真实 OCR 输入，布局分析和代码栏
二次 OCR 均使用同一像素空间；basic 页逐页发布 `input` geometry ref，`/code-layout` 对来源映射、ref
路径/hash/OpenCV 尺寸、坐标空间和 bbox 边界全量 fail-closed，混合原图/裁剪页不再猜底图。Paddle basic
缓存新增原子 manifest，绑定输入、正文、行级 sidecar、配置和运行时版本；worker 与主进程统一 OpenCV
解码尺寸，修复 EXIF Orientation 手机 JPEG 导致缓存永不命中和 geometry unavailable。

验证：后端新增/相关聚焦回归累计 `161 passed`，前端定向 Vitest `40 passed`；完整质量门禁通过全仓
strict mypy（292 个源文件）、Ruff、typos、密钥扫描、文档链接、前端 typecheck/lint、Vitest
`342 passed` 和后端 `1984 passed, 29 skipped`。19 项 OCR fixture 缺失零执行仍为既有基线，未扩大；
ESLint 仅保留 `MarkdownWysiwygEditor.tsx` 2 条既有 Fast Refresh warning，pytest 仅有 1 条依赖弃用
warning。已生成并逐张实看 `screenshots/current.doc.png`、`current.code.png`、`current.ppt.png`，三模式入口、
默认值、代码高级设置和 OCR 锁定显示均符合设计。

## 2026-07-22 19:24 CST · bbox identity 坐标空间零复制与权威底图引用

先建立 GitHub issue #41 固化边界和验收，再实现 geometry cache schema v6。Paddle structure/VL worker
不再依据 profile 或宽高猜测：只有运行态明确未用文档预处理，且 `output_img` 与本次 OCR 输入的 OpenCV
解码数组在 shape、dtype、像素上完全相同，才标记 `coordinate_space=input`，直接引用输入文件；UVDoc
或任何像素变化都走 `derived`，保留唯一一份无损 `coordinate_image.png`。manifest 同时绑定输入、正文、
配置与适用底图 hash；旧 schema、混合字段、输入替换、裁剪页错绑等情况一律 cache miss。

`PageOCR` 补齐坐标空间和 geometry hash。Pipeline 对 structure/VL 原子发布逐页
`.ocr_geometry/{stem}.json`，原图、content crop、透视矫正图、侧栏二次裁剪图均复用已有文件，derived 图
也只引用 OCR cache 中唯一实体，不再复制到 `.ocr_processed`。API 在权威目录存在时只按清单的路径、
hash、尺寸读取；损坏、缺失、越界、symlink 或 unavailable 页 fail-closed，且不回退可能残留的旧处理图；
无 `.ocr_geometry` 的历史任务继续沿用旧启发式。离线 UVDoc 评估器同步理解 input/derived，identity 不再因
没有坐标 PNG 被误报为几何降级。basic 文字 OCR 不进入这套 geometry 契约，自动无 GPU 的 cpu/basic 与
低显存 GPU 的 gpu_low/basic 选择行为未改变。

最终安全审查补齐四个运行期边界：裁剪缓存只有先通过当前原图绑定的首遍 v6 cache 才能复用；缓存正文、
manifest 与行级文件 symlink 在读取前拒绝；每轮在引擎初始化前清理旧 layout/PPT sidecar、全部旧页/
孤儿页 ref 和 legacy 副本，避免首图失败、页数减少及 structure→basic 混代；API 对 original ref 重验
当前源图 hash 与 OpenCV 解码尺寸，并核对 sidecar/ref 尺寸。图片验证统一使用 OpenCV，EXIF Orientation=6
手机 JPEG 不会再因 Pillow 元数据宽高与 OCR 像素空间相反而误丢 layout。

验证：geometry 聚焦测试 `140 passed`；Ruff 通过，13 个改动源/测试文件 strict mypy 通过；正确
`PYTHONPATH=backend` 下全量后端 `1941 passed, 29 skipped`（19 项 OCR fixture 缺失基线未扩大）；前端
typecheck、lint 与 329 项 Vitest、typos、密钥扫描、文档链接和 `git diff --check` 通过。完整门禁的全仓
mypy 仍有 ngram/preprocessor/DeepSeek 既有 5 条类型错误；裸 pytest 仍受环境中指向旧 checkout 的
editable 安装污染，已用显式 `PYTHONPATH` 完成全量替代验证。既有 5 页样本的输入约 7.48 MB，旧坐标
PNG 共约 37.34 MB 且 Pipeline 还会再复制一轮；identity 分支现在可避免约 74.7 MB 重复 PNG，同时保留
bbox、颜色采样、resume 和前端 overlay 所需的真实像素空间。

## 2026-07-19 23:36 CST · doc-unwarping 评估器修复 + 裁剪面板手动按钮位置

对 `dev` 分支未合并改动跑 xhigh 代码评审（workflow-backed），确认并修复两处正确性 bug：
`scripts/evaluate_doc_unwarping.py` 坐标图软降级被当致命错误（`_candidate_paths` 见空坐标路径
硬抛）、以及 `main()` 逐页循环无隔离导致单页失败丢整轮聚合。前者改为软降级返回 `None` + `[degrade]`
留痕、`CandidateRun.coordinate_image` 可空；后者加逐页 `try/except` + `PageFailure`/`failed_pages`
汇总 + 报告“失败页”表，聚合结果始终写盘。新增 4 项脚本用例覆盖（pytest 通过）。

同轮确认的清理（行为不变，已核实指标不变）：删 `_MetricGains` 三个死字段、基线锚点只算一次线程
传递、`_prepare_candidate_input` 复用 `rgb` 省一份全分辨率拷贝、`_sha256_file` 改用
`hashlib.file_digest`。评审报告 #3（非四边形 polygon 倾斜）与 #4（曲面矫正风险提示删除）按用户决定不动。

前端：开启正文裁剪后未检测到正文框（`box=null`）的图没有自动框选，把手动裁剪按钮从下方 stage 提示
上移到顶部导航行、紧邻“删除此图”（`CropPanel.tsx`，复用既有 `addManualBox` 与 `crop.addBox` 文案，
无新 key/CSS）；新增 `CropPanel.test.tsx` 三项用例 + `tests/setup.ts` 补 `scrollIntoView` 桩，前端
全量 329 用例通过。

**遗留**：`tests/ocr/test_deepseek_engine.py` 3 项因本机未配置 DeepSeek-OCR-2 python 路径失败（环境
缺配置，与本次改动无关）。工作区另有用户进行中的 `codex-rules/` 规则重组未提交，本次未触碰。

## 2026-07-19 22:09 CST · 分层固化项目规则与 Git 工作流

参考项目的“根入口 + 加载索引 + 专项规则”结构，在仓库新增 `codex-rules/`：
`global-AGENTS.md` 规定加载顺序和优先级，`topics.md` 按任务路由，`rules/` 分别承载 Codex 工作流、
质量门禁、Python / 资源安全、TypeScript / UI、Markdown / PlantUML、测试数据和 Git 工作流。
`AGENTS.md` 现只保留项目边界、事实源和入口，`CLAUDE.md` 与 `.codex/hooks/README.md` 改为兼容导航，
避免三处复制同一规范。

用户提供的 Git 规范完整落在 `codex-rules/rules/git-workflow.md`，包括工作区保护、默认 `codex/` 分支、
显式 commit / push 授权、提交正文、敏感边界、`git commit -F` 和 CI 的 `completed + success` 验收闭环。
既有 `docs/zh/known-issues.md` 继续作为唯一问题台账，未复制第二份。

为使新规则参与日常质量门禁，`typos`、密钥扫描和 Markdown 链接 pre-commit 触发范围，以及完整质量门禁的
拼写扫描范围均覆盖 `codex-rules/` 与全部规则入口（`AGENTS.md`、`CLAUDE.md`、hook 说明）。未改动
`commit-msg` 的主题校验逻辑或 CI workflow；正文要求和 CI 观察仍由 Git 专项规则约束。工程判断：按现有
职责拆为七份专项规则，既避免 `AGENTS.md` 继续膨胀，也不照搬参考项目的交易专用规则，属于刚刚好。遗留：无。

验证：`git diff --check`、`pre-commit validate-config`、`bash -n scripts/check_quality.sh`、
`python3 -m py_compile scripts/check_secrets.py`、规则链接检查和密钥扫描均通过；本次文件的
`pre-commit run --files ...` 中 mypy、ruff、typos、密钥扫描和文档链接检查均通过。完整
`bash scripts/check_quality.sh` 的 mypy、ruff、typos、前端 typecheck / lint / Vitest（40 文件、326 项）、
密钥和链接检查通过，但裸 `pytest` 从工作区外的旧路径
`/home/lyty/work/personal_projects/test/DocRestore/backend` 导入 `docrestore`，收集阶段报 14 个既有 ImportError。
全量 `pre-commit run --all-files` 另受既有 OCR 模块 3 个 mypy 错误及把现有 PNG 作为文本扫描的 typos 误报
阻断；两者均不由本次规则改动引入。

## 2026-07-19 16:21 CST · 曲面矫正入口与全站滑块视觉调整

将任务表单原先位于 OCR 区域、单独占栏的“曲面书页畸变矫正”移到“图片来源”标题右侧，并使用与正文
裁剪、LLM 精修、脱敏功能一致的 checkbox 滑块。适用范围与缺字恢复说明嵌入同一个右侧纵向块，直接位于
曲面矫正标题下方，不再从“图片来源”左侧单独起行，也不恢复独立分隔栏或告警框。不支持 UVDoc 的 OCR
档位仍会禁用滑块，并在同一说明位置解释可用档位；简体中文、繁体中文和英文短文案同步。

全站四处 `.toggle-slider` 改用独立主题色变量，不再复用浅色主题的暗黄主色。深色保留清晰的亮蓝开启态
和蓝灰关闭态；浅色经实图二次调整为低饱和青墨蓝开启态和暖石灰关闭态，既呼应 Logo 青蓝，又融入米白
纸张与棕金主色。滑块圆点统一为近白色，并分别提供 hover、focus、disabled 与主题化轨道描边。原先
`display:none` 的 checkbox 改为 1px visually-hidden，补上可见焦点环；同时提高 toggle label 选择器
优先级，确保统一的 inline-flex 间距实际生效。

本次只调整入口布局与展示密度，文档模式 + PaddleOCR 的显示条件、默认关闭、切换后重置预热状态、
预热参数和任务提交字段均未改变，也没有接入自动判断。相比保留独立配置栏会继续挤占主流程空间，
改全局主色又会无关影响按钮、标签页和进度条，因此局部修改 TaskForm 并增加 switch 专用颜色变量属于
刚刚好。

验证：TaskForm 定向 Vitest `8 passed`；前端全量 Vitest 40 个文件 `326 passed`；TypeScript typecheck、
ESLint 和 `git diff --check` 通过（ESLint 仅保留 `MarkdownWysiwygEditor.tsx` 2 条既有 Fast Refresh
warning）。按 UI 规范启动 Vite，生成并实看深色桌面 `screenshots/current.png`（1440×1800）、浅色
桌面 `screenshots/current-light.png`（1440×1800）和窄屏 `screenshots/current-narrow.png`
（768×1000）：说明紧贴曲面矫正标题，开/关颜色清晰且不再呈暗黄，来源选择器无重叠，OCR 区不再出现
独立曲面矫正栏。

## 2026-07-19 05:51 CST · UVDoc 无感自动选择离线实测：有效但暂不接生产

按“不给用户增加负担”的方向实现了独立 UVDoc off/on 评估器：复用 production CPU structure A6 与
`content_crop`，同一 worker 逐页生成隔离候选，保存逐行 evidence、输入 SHA、正文摘要、坐标图、逐页
决策、耗时、运行时版本和峰值 RSS。候选可增加 `5%` 背景色安全边距，避免 UVDoc 固定画布把贴边正文
整列裁掉。worker 的 `rec_boxes/rec_polys/rec_texts/rec_scores` 证据改为显式 opt-in，正常任务不承担
额外响应序列化和 IPC 开销；多结果或缺字段证据 fail-loud。

纯规则选择器严格校验数组、有限数、bbox/polygon 和分数；联合比较字符加权均分、P10、行倾斜、高置信
正文与边缘聚集，并新增总字符量下限、精确重复长行、内部锚点有序召回门禁，堵住“删掉低分正文后均分
上升”“整页重复”“文字全在但顺序打乱”三类有害误选。候选独占补边时两边画布不同，edge 指标只记录、
不参与硬拒绝或评分，避免把空白边距当改善。

真实 PaddleOCR `3.7.0` / PaddleX `3.7.2` / PaddlePaddle `3.3.0`、16 CPU 线程完整复跑 5 页：2 张
平整屏摄均保留基线（有害采用 `0/2`）；3 张人工确认 UVDoc 改善的曲面页中选中 2 张、漏选 1 张。两张
命中页在移除 edge 信号后综合分仍为 `3.500`，漏选页为 `1.277`。基线合计 `285.6 s`，候选
`332.3 s`，双跑约为单基线 `2.16×`；峰值 `6398 MiB`。使用大图预览技能压缩并实看坐标图，确认补边
缓解整列首字符裁切，但双页残片和残余 OCR 错误尚未完全消失。

结论：曲面矫正和补边确有实质效果，自动选择也有可用信号；但当前曲面召回仅 `2/3`、无条件 A/B 延迟
翻倍，且规则尚未保护图片块、layout 标签和块级阅读顺序。本轮不改 API、缓存、前端或生产默认，不移除
现有显式开关，也不增加用户操作。总字符量下限不能证明语义覆盖，等量邻页污染和轻微变体重复仍可能
绕过，因此此时直接上线属于欠工程；保留离线实验器并以 shadow 决策积累独立
留出集属于刚刚好；当前就训练新分类器属于过度工程。

验证：真实生产同路径 A/B 5 页完成并正常 shutdown；选择器、worker 证据和评估器预处理定向 pytest
`50 passed`；mypy strict 290 个文件、全量 Python ruff、typos、secret scan、文档链接和
`git diff --check` 通过。完整 `check_quality.sh` 的静态检查、前端 typecheck/lint 与 326 项 Vitest 均
通过；首次 pytest 被外部旧 checkout 的 `PYTHONPATH` 污染而收集错模块，固定到当前 `backend` 后正确
收集 1933 项，但在既有 API 用例完成后无输出卡住，数分钟确认无进度后中止，因此不把全量 Python 测试
冒充通过。遗留是增加低成本曲面触发门控、布局/图片一致性证据和独立留出集，再评估
是否把显式开关降级为仅高级设置。工作区未提交、未 push。

## 2026-07-18 16:17 CST · UVDoc review 三项生命周期与缓存一致性修复

针对屏幕照片 UVDoc 显式开关补丁的 review，修复三处生产边界问题。第一，EngineManager 将 PaddleOCR-VL
worker 与 ppocr-server 的复用边界拆开：UVDoc 或其它 worker-only 参数变化时只关闭并重建 worker；
已就绪 server 按真实进程身份（resolved GPU、Python、端口、模型、backend config）复用，不再重复冷启动
vLLM。provider、pipeline 或 server 身份变化仍完整停启；新 worker 初始化失败只清理半成品并保留可重试的
server，应用 shutdown 仍统一回收整个进程组。空 `paddle_server_url` 在首次启动落地后会传给复用的新 worker。

第二，TaskForm 切换到 DeepSeek 时显式提交 `paddle_use_doc_unwarping=false`，避免服务端默认值为 `true` 时
`exclude_none` 合并继续继承 Paddle 专用配置、最终因非法组合返回 400；开关虽隐藏，请求语义仍完整。
第三，几何缓存 schema 升至 5，manifest 新增必填 `coordinate_image_sha256`。worker 对 OpenCV 实际编码的
PNG 字节取摘要，并保持 manifest 最后提交；加载端重算正文与坐标图两份 SHA-256。同尺寸、格式合法但来自
另一页的 PNG、缺失/非法摘要及哈希阶段写盘故障均 fail-closed，不再发布错位 bbox 或颜色采样结果。

最终只读审查进一步发现：若旧 `result.mmd` 尚在，而本轮 `save_to_markdown()` 没写出 `{stem}.md`，仅校验
哈希仍可能把“旧正文 + 新几何”重新签成表面自洽的 manifest。现已补齐同轮事务边界：每轮推理前同时
fail-loud 清理旧正文、`text_lines.jsonl`、全部 Paddle 临时 Markdown、`imgs/images` 和几何产物；symlink
只 unlink、不递归跟随。structure/VL 只接受本轮新建的非 symlink 普通 `{stem}.md`，不再回退内存
`res.text` 或旧结果；所有 pipeline 的失败路径都会清理正文与几何半成品。fresh 空 Markdown 仍按合法
空页返回，保持既有“本次可交付、下次不复用空缓存”的语义。清理前新增独立目录安全阶段：拒绝
`{stem}_OCR` 自身是 symlink，mkdir 前后都验证解析路径位于物理 `output_dir` 根内；校验失败直接返回且
绝不进入清理，避免删除链接目标。合法的 `output_dir` 软链仍以其真实目录为根正常工作。

验证：EngineManager、Paddle 主进程与 worker 联合定点 pytest 98 项通过，TaskForm Vitest 8 项通过；
按 UI 规范重新生成并查看 `screenshots/current.png`，开关说明、风险提示和整体布局正常。完整
最终 `scripts/check_quality.sh` 在非沙箱环境通过：mypy strict 286 个文件、ruff、typos、TypeScript
typecheck、secret scan、文档链接检查均通过；前端 40 个文件 326 项、Python 1881 项通过，29 项按既有
fixture/环境条件跳过（19 项 OCR fixture 零执行基线未扩大），仅保留 2 条既有 Fast Refresh warning 与
1 条依赖弃用 warning。worker 定点 25 项通过，其中新增同轮事务与目录边界回归 8 项。受限沙箱内 pytest
曾在首个 API 文件后停止输出，确认不是计算进度后中止，并在正常主机环境完成最终重跑；
`git diff --check` 通过。最终只读复核未发现剩余 P1/P2，本批修复与验证已完成。

## 2026-07-18 03:14 CST · 屏幕照片 UVDoc 误矫正修复与曲面书页显式开关

**根因与内容证据**：PaddleX 3.7.2 的 layout parsing 在顶层预处理字段缺失时会沿用开启态，导致
`cpu_structure` 虽未显式请求，仍对屏幕照片运行 UVDoc。使用同一 medium structure 模型与 A6 检测参数
做受控 A/B：屏拍页关闭后保留 `README`、完整“处理流程”、1–5 条安装步骤和 9 个 bbox；开启后
`README`/“处理流程”整段消失，第 5 步变成无意义文本，多框贴 `x=0`。反向在明显卷曲书页上，关闭时
首段与代码块大面积乱码，开启后恢复 `force_sig_info`、`SIGSEGV`、`search_exception_table`、`good_area`
等连贯内容。结论是按输入几何显式分流，而不是靠字数或一刀切参数。

**生产实现**：新增任务字段 `paddle_use_doc_unwarping=false` 和前端“曲面书页畸变矫正”开关；屏幕拍摄、
平整纸页、扫描件和 PDF 渲染页默认关闭，明显卷曲纸页手动开启。DeepSeek、basic、代码/PPT 模式 fail-fast
返回 `OCR_OPTION_UNSUPPORTED`。structure 的 PaddleX 顶层配置、structure/VL 构造器和每次 `predict()`
均显式固定方向分类为 false，并透传同一 UVDoc 值；开关变化参与 EngineManager 匹配。预热同时携带
pipeline 与 UVDoc，防止状态/预热配置串用。

**失败与能力边界**：structure/VL 初始化、PaddleX 实际运行态或几何握手不一致时会回收半初始化 worker
并 fail-loud，禁止自动降成不产 bbox/插图的 basic 后伪装成功。HTTP 建任务/预热、OCR 工厂和 Pipeline
模式入口都拒绝 DeepSeek/basic/代码/PPT 与 UVDoc 的非法组合。状态 API 分开返回“当前 worker pipeline”
和“服务端文档默认 pipeline”，前端不会再因上一笔代码任务留下 basic 而错误锁死文档曲面开关。

**缓存与运行态**：几何 schema 升级；配置指纹纳入首遍/二遍预处理策略，worker 再混入真实
PaddleOCR/PaddleX/PaddlePaddle 版本并握手，缺失或非法握手 fail-loud。侧栏二次 OCR 继续固定关闭 UVDoc。
真实运行态验证覆盖 CPU structure 和 GPU VL 的 false/true 构造：关闭时不加载 UVDoc，开启时加载，
版本为 PaddleOCR 3.7.0 / PaddleX 3.7.2 / PaddlePaddle 3.3.0。

**验证**：前端定向 Vitest 24 项、`tsc -b` 和最终 1440×1800 截图通过；Python 受影响路径 82 项、
状态/Manager 49 项、mypy strict 286 个文件和 ruff 通过。完整 `scripts/check_quality.sh` 复跑通过：
前端 40 个文件 326 项、Python 1854 项通过，29 项因仓库既有 fixture/环境条件跳过（零覆盖基线未扩大），
另有 2 条既有 Fast Refresh warning。屏幕页关闭 UVDoc 在 CPU structure 与 GPU VL 上都更完整。卷曲
双页照片出现已记录的 pipeline 跷跷板：CPU structure 开启后从大面积乱码恢复；GPU VL 关闭时主文
首行更准但混入右页，开启时去掉右页却损伤贴边首字符，因此生产文案要求先裁正文、再 A/B，而不承诺
卷曲页一律开启。本批尚未提交、未 push。

## 2026-07-17 21:09 CST · 前端正文裁剪区域补充使用建议

在任务表单的“正文裁剪”开关下新增醒目提示：拍摄的文档照片强烈建议手动裁剪至正文区域，规范的 PDF
等电子文档无需裁剪。简中、繁中、英文文案同步，并新增组件渲染回归测试。定向 Vitest（2 项）、
TypeScript 类型检查和 ESLint 均通过；已在真实任务表单中完成 1440×1100 截图检查，提示位置、间距与换行正常。

## 2026-07-17 15:32 CST · issue #40 内容级调优与 UVDoc 几何契约落地

**状态**：本条取代当天较早的“候选回退、尚未修复”中间结论。此前按输出字数选出的阈值已否决；本轮
统一以逐页实读、字符编辑距离、三字符片段 precision/recall/F1、首尾行、幻觉、图片块和 bbox 对齐验收。

**根因**：issue 对“默认文本检测参数导致正文缺失”的方向判断成立，但大框来源需修正。默认
`box_thresh=.6` 过滤真实逐行框后，PaddleX 才用多行 layout bbox 调单行 recognizer；可视大框主要是
layout fallback，不是 DB detector 直接黏行。参数修复后的剩余首字/页尾缺失来自 UVDoc 非线性形变把
贴边像素推出固定画布；bbox 也属于 `doc_preprocessor_res.output_img`，不能叠到去畸变前的 crop。

**联合实测**：structure 的最终共同参数为
`det_thresh=.4 / box_thresh=.3 / unclip=1.1 / limit=3072 max`。代表集 CPU 三字符片段 F1
从 `.7934` 提升到 `.9339`，最差页从 `.6640` 提升到 `.9034`；CPU/GPU Markdown 相同，额外验证集
平均 F1 约 `.9512/.9508`，未发现设备跷跷板。CPU 单进程峰值约 6.4GiB，低于 16GiB 部署的
14GiB OCR 拒绝线。整条 pipeline 降采样在纯文本页和流程图页之间出现页面类型跷跷板，因此只限制
text detector，UVDoc/layout 保留原生输入。

**路线结论**：水平投影无法稳定拆开弯曲重叠行，也会漏掉“识别高分但只吐第一行”的失败；直接用
整页 DBNet 行替换 layout fallback 在关键缺口为空或只命中相邻行，会删除正确正文，二者均拒绝。
`PP-OCRv5_server_det` 内容无稳定收益，CPU 峰值约 24.8–34.0GiB，超过资源线。局部多视图原型在两张
难页继续把 F1 提升到约 `.9717/.9420`，好页字节级不变，极端峰值合计估算约 11.8GiB；但风险行、
部分 ROI 和候选分组仍含人工/oracle 信息，暂不进入生产默认。

**已落地**：worker 在最终正文完成后保存无损 `coordinate_image.png`，最后提交带配置指纹和正文 SHA-256
的 `coordinates.json`；主进程对 hash、指纹、PNG、尺寸、目录边界和 symlink fail-closed 校验。
`PageOCR`、颜色采样、sidecar 与前端处理图统一使用 UVDoc 坐标真相源；侧栏二次 OCR 固定使用 PNG，
显式关闭第二次 UVDoc，resume 时还会从首遍 bbox 重放裁剪决策。basic/structure 降级、失败重跑和旧缓存
都清理或拒绝不完整几何。架构、README、部署、OCR、已知问题和本实测报告已同步到 16GB 口径。

**验证**：新增/受影响的 worker、OCR 几何缓存、发布及 API 路径安全定向用例共 31 项通过；ruff、
Python 编译和 `git diff --check` 通过。真实 CPU/GPU worker 均产出尺寸匹配的 PNG/manifest，正文
字节级一致；对 UVDoc 图二次识别且关闭 unwarping 后，图像和正文也字节级一致。长命令均使用硬超时；
最终事务 schema 的真实 CPU 冒烟约 66 秒完成并正常 shutdown，manifest/result hash 完全一致；
开发服务的正常常驻 Paddle worker 未误杀。
仓库部分既有异步测试同进程串跑仍会在 pytest 退出阶段无输出卡住，本轮按用例拆进程并加硬超时完成相关
验收，因此不把未完成的全量 `check_quality.sh` 冒充通过。

**工程判断与遗留**：A6 参数 + UVDoc 坐标真相源与已证实根因、16GB 资源边界相称，属于刚刚好。
把当前半人工多视图脚本直接上线属于欠工程；后续若继续，应先自动化风险触发、ROI 排序、单调行匹配、
画布外 bbox 映射和内容接受门禁。当前工作区未提交、未 push。

## 2026-07-15 · Codex bwrap loopback / CUDA 根因诊断与修复

**主题**：Ubuntu 24.04 上 Codex 默认沙箱被
`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted` 拦截；此前临时放开 bwrap 后，
Codex 启动的本机计算又看不到 CUDA。

**根因证据**：
- 主机启用 `kernel.apparmor_restrict_unprivileged_userns=1`，但未安装 `apparmor-profiles` /
  `apparmor-utils`，专用 `bwrap-userns-restrict` profile 不存在；`bwrap` 创建 user namespace 后转入通用
  `unprivileged_userns` profile，而该 profile 用 `audit deny capability` 剥夺 capability。
- 同一次最小复现对应的 kernel audit 明确拒绝 `CAP_SETPCAP` 和 `CAP_NET_ADMIN`；Codex 实际调用包含
  `--unshare-user --unshare-net`，因此 bwrap 为新 net namespace 配置 loopback 地址时收到 `EPERM`。
- 实际调用还包含 `--dev /dev`；bubblewrap 定义该选项为在目标挂载新的 devtmpfs，不继承宿主机
  `/dev/nvidia0`、`/dev/nvidiactl`、`/dev/nvidia-uvm` 等节点。因此 loopback 绕过后，沙箱内 CUDA 仍不可见。
  宿主机 `nvidia-smi` 正常识别 RTX 4070 SUPER（driver 580.95.05），设备节点和驱动库均存在，排除宿主驱动故障。

**判断**：此前执行 `sysctl ...=0` 只是绕过 AppArmor userns 限制，并不会关闭 CUDA；它让 bwrap 进入
下一阶段后，才暴露 Codex `--dev /dev` 的设备隔离。影响范围是 bwrap/Codex 沙箱子进程，不是宿主机全局。
全局关闭 AppArmor 限制属于**欠工程**（扩大所有 unprivileged userns 的攻击面且不解决 GPU 透传）；为 bwrap
加载专用 profile 仅解决启动问题；普通任务保留沙箱、可信 GPU worker/命令在沙箱外运行属于当前**刚刚好**的边界。
自行维护 Codex/bwrap GPU 设备透传补丁在官方未提供设备 allowlist 前属于**过度工程**。

**修复与验收**：用户安装 `apparmor-profiles` / `apparmor-utils`（AppArmor 更新至
`4.0.1really4.0.1-0ubuntu0.24.04.7`），复制并加载专用 `bwrap-userns-restrict` profile；全局
`kernel.apparmor_restrict_unprivileged_userns` 保持安全值 `1`。普通受限命令和宿主机直接执行
`codex sandbox /usr/bin/true` 均通过，沙箱 profile 为 `bwrap//&unpriv_bwrap (enforce)`，loopback 地址存在，
验收窗口无新增 bwrap AppArmor DENIED。宿主机 `nvidia-smi` 仍正常识别 RTX 4070 SUPER（driver 580.95.05，
Default compute mode），证明修复未影响 CUDA；沙箱内 `/dev/nvidia0` 缺失符合 `--dev /dev` 的预期隔离。

**遗留**：GPU worker/可信 CUDA 命令仍需在沙箱外按需运行。诊断工具曾意外把旧 GitHub PAT 带入会话输出；
用户已撤销旧 token，随后 `gh api user` / `gh api rate_limit` 验证 keyring 凭据仍可用。后续不再输出完整环境。

## 2026-07-15 · 修复 PaddleOCR-VL server 模式 400（max_completion_tokens too large）

**主题**：12GB 卡（gpu_balanced，RTX 4070 SUPER）跑 VL OCR 报
`Exception from the 'vlm' worker: 400 - 'max_completion_tokens' is too large: 4096`。

**根因**：vLLM 强制 `prompt + max_tokens <= max_model_len`；lowmem yaml 把服务端 `max_model_len`
钉死 4096，而 PaddleOCR-VL 识别端把每块生成上限 `max_new_tokens` 写死 4096（库内 `pipeline.py`，
不随服务端变），二者相等 → 零输入余量 → 任何请求必炸。**server 模式这条链路属潜伏 bug、从没工作过**
（之前只验过 VL 本地/CPU 与 gpu_server 无-yaml 分支）。

**修复**：`resources/ppocr_vl_backend_lowmem.yaml` `max_model_len` 4096→8192（8192−4096=4096 ≥ 单块
图像输入上界 ~2048，留 2048 余量；0.9B 模型 12GB 卡 VRAM 无压力）；同步 `hardware_profile.py`
gpu_balanced 配置字段（`max_model_len=8192, max_tokens=4096`，且 `max_tokens < max_model_len`）；
更新 `test_hardware_profile.py`（加 `assert max_tokens < max_model_len` 守不变式）与
`test_ocr_endpoints.py` 回显断言。不改客户端（4096 库内写死、构造器不暴露）。

**验证**：改动文件 mypy/ruff/typos 绿；`pytest tests/ocr/test_hardware_profile.py
tests/api/test_ocr_endpoints.py` **17 passed**。已记 `known-issues.md`（含防回潮不变式）。
**遗留**：生效需实机重启后端（genai_server 启动时读一次 yaml）；VRAM/首启 "No available memory
for cache blocks" 需实机复跑确认（8192 上下文 + enforce_eager，预期无压力）。

## 2026-07-15 · OCR bench 运行时 cpu/内存采样 + ASCII 可视化

**主题**：`scripts/bench_cpu_ocr.py` 抓 cpu/mem/time 且运行时可视化，服务 `cpu_structure` 甜点档实机基准。

**完成内容**：
- **`CpuMemSampler`**：后台线程按 `--sample-interval` 秒（默认 1，0=关）周期采样本进程 cpu%
  （`/proc/self/stat` utime+stime，含所有线程，可 >100%）/ RSS（`/proc` VmRSS），predict 阻塞时也实时
  打印到 stderr；`threading.Event` 控停 + `join` 回收，纯 `/proc` 实现无需 psutil（遵并发规范）。
- **ASCII 汇总图**：跑完在 stdout 渲染 cpu%峰值/均值、峰值内存条形图（参考 8GiB 机）+ cpu/rss 时间线
  sparkline + 逐页耗时条。
- **`summary.json` 新增字段**：`avg_cpu_percent` / `total_cpu_seconds` / `per_page_cpu_percent` /
  `logical_cpus` / `cpu_mem_samples`（原始采样序列供后处理）。
- **甜点档跑法**：`--route structure --mobile --big-layout --no-table --no-formula`（轻 OCR `PP-OCRv6_medium`
  + 大版面 `PP-DocLayout_plus-L`，无额外下载），配 `--sample-interval 1` 即得实时曲线 + 收尾 ASCII 图。

**验收证据**：`ruff`/`mypy --strict`/`typos`/`py_compile` 均绿（仅改 1 script）；隔离测试单核 burn→cpu≈100%、
ASCII 渲染符合预期、`--help` 正常。PR #37 合并 main（`50a64de`），PR CI 与 main push CI 均绿。

## 2026-07-15 · 前端局域网访问（FRONTEND_HOST）

**主题**：实机前端起来后局域网设备打不开 `localhost:5173`。

**根因**：① `localhost` 指访问设备自己，局域网设备须用实机 IP；② vite dev server 默认只绑 `127.0.0.1`
（`vite.config.ts` 未设 `server.host`，`start.sh` 起 vite 无 `--host`）→ 换 IP 也连不上。

**修复**：`start.sh` 加 `FRONTEND_HOST` 变量（默认 `127.0.0.1` 安全），`start_frontend` 传 `--host "$FRONTEND_HOST"`；
设 `0.0.0.0` 时打印实机 IP 提示（`hostname -I`）。**后端无需改绑定**——前端 `/api` 由 vite 在实机本机 proxy
转发到 `127.0.0.1:8000`，后端不直接暴露到局域网。文档：deployment §2.3 局域网说明（含安全提示：dev 代理不校验
token，仅可信局域网用）+ §3.1 变量表。

**验证**：`bash -n` + typos；docs-links/secrets 绿；仅改 `.sh`/`.md`，未动 `vite.config.ts`。用法
`FRONTEND_HOST=0.0.0.0 ./scripts/start.sh all`。

## 2026-07-15 · 前端 Node/npm 安装脚本 + 实机代理坑

**主题**：实机 `start.sh all` 报 `npm: command not found`（无系统 Node）；补前端环境安装。另定位实机代理坑。

**实机联调定位**：
- `cpu_structure` 实机验证**通过**（`start.sh backend` 单独跑正常，profile 生效）；之前 `all` 模式的
  `PaddleOCR worker 意外退出`（空错误信息）是 npm 失败触发 shutdown **误杀正在初始化的 worker**，非环境问题。
- **代理坑**：实机全局配了科学上网代理（`http_proxy=127.0.0.1:8118`），把国内镜像流量也塞进翻墙隧道 →
  CONNECT 到清华成功但 TLS 握手超时。解法：国内镜像**不走代理**（`unset http_proxy` 直连即通，已验证）。

**完成内容**：
- **新增 `scripts/setup_frontend.sh`**：conda-forge 装 `nodejs=22`（对齐 CI）到 `docrestore` 环境（不依赖系统级
  Node/sudo）+ `npm install` 前端依赖；`--env`/`--node` 可调。
- **`scripts/start.sh` `start_frontend` 加固**：`npm` 缺失时自动激活 `docrestore` 环境（兼容 `frontend` 单模式）；
  仍缺失给清晰报错指向 `setup_frontend.sh`，且 `return 0` 不阻断后端（不埋雷）。
- **`scripts/setup_cn.sh` 扩展**：临时 condarc 加 `conda-forge` 镜像 channel；`--with-frontend` 调 setup_frontend；
  `export npm_config_registry=npmmirror`（子进程 npm 继承）；收尾提示按是否装前端切 `start.sh all`/`backend`。
- **文档**：deployment.md §2.0 补 `--with-frontend`/conda-forge/npm 镜像 + **代理注意**；§2.2 补 conda 版 Node 安装；
  README CN 块补前端 + 代理提示。

**验收证据**：三脚本 `bash -n` + typos 通过；`--help`/非法参数 fail-fast；**stub 桩追踪 `--with-frontend` 编排**
（backend → paddle `--client-only` → frontend，`npm_config_registry`/CONDARC 正确继承，收尾提示切 `all`，exit=0）；
docs-links/secrets 绿。

**遗留**：实机镜像真实可达性 + 前端 Node 安装仍须实机复测（本机不在大陆网络）。本批待用户确认提交。

## 2026-07-14 · 中国大陆网络镜像环境配置脚本

**主题**：实机在中国大陆时，`setup_backend.sh` 的 `conda create` 卡死 `repo.anaconda.com`（`HTTP 000
CONNECTION FAILED`）。为大陆网络提供走国内镜像的一键配置脚本。

**完成内容**：
- **新增 `scripts/setup_cn.sh`**（中国大陆一键环境配置，**零全局污染**）：
  - conda：生成临时 condarc（`CONDARC` 指向它），`default_channels` 重定向到清华/USTC 镜像（绕开
    `repo.anaconda.com` 与 anaconda ToS）；`custom_channels.nvidia` 让 server 装 cuda-toolkit 也走镜像。
  - pip：`export PIP_INDEX_URL`（子进程 pip 含 paddleocr 内部调用全继承）；HF：`export HF_ENDPOINT=hf-mirror`。
  - **连通性自检**（不埋雷）：启动即 curl 探测所选镜像，`http_code=000`（超时/连不上）立即 fail-fast 提示换源。
  - GPU 探测：无 GPU 默认跳过 VL server（flash-attn 编译需 GPU），`--force-server` 可强装。
  - 参数：`--backend-only`/`--client-only`/`--no-server`/`--paddle=cpu|gpu|auto`/`--mirror=tuna|ustc`。
  - 编排复用现有 `setup_backend.sh` + `setup_paddle_ocr.sh`（环境变量继承），不重复造轮子。
- **改造 `scripts/setup_paddle_ocr.sh`**：client 支持 `PADDLE_VARIANT=cpu|gpu|auto`（默认 gpu 保持兼容），
  cpu 版走百度官方 `.../stable/cpu/` 源；`auto` 用 `nvidia-smi` 探测。cpu_structure 纯 CPU 装 cpu 版即可。
- **文档**：`deployment.md` §2.0 中国大陆镜像章节 + §3.2 补 `PADDLE_VARIANT`；`known-issues.md` 记网络坑与避坑
  （别写用户全局 `~/.condarc`、paddle 走百度源、模型走 BOS）；README 加一句指引。

**验收证据**：`bash -n` 两脚本通过；`--help`/非法参数 fail-fast；condarc 两源 YAML 合法；镜像 URL 拼写经 curl
核验（清华路径对但本机 IP 被限流 403、USTC 302 可达、paddle/hf-mirror 200）；**stub 桩追踪 5 场景编排**（无GPU跳server、
`--no-server --paddle=cpu`、有GPU装both、`--backend-only`、`--mirror=ustc`）全部符合设计，CONDARC/PIP_INDEX_URL/
HF_ENDPOINT 正确继承子脚本、零改 `~/.condarc`；typos / check_docs_links / check_secrets 绿。

**遗留**：本机不在大陆网络，镜像**实机真实可达性**须实机复测（脚本已内置连通性自检兜底）；`--mirror` 目前仅
tuna/ustc（阿里 anaconda 路径不同构，未纳入）。本批未提交，待用户确认。

- **完成内容**：核实 2026-07-11 全量评审 low 汇总的 24 条（4 确认 + 20 未验证线索），逐条取证裁决。
  - **代码修复 16 条**：start.sh 二次 Ctrl+C 组杀（C1）；PUT results 错误码契约 404/409/400（C2）；App.tsx 取消任务 `.catch`（C3）；TaskManager.shutdown 多轮 drain 收敛 cancel 分支新 spawn 的 task（U1）；paddle_ocr 裁剪整体入线程池 + 关闭 PIL 句柄（U2）；ws_task_progress 并发 receive 感知断连（U3）+ finally 退订收窄告警不静默（U8）；upload 会话级锁消解 input_kind 竞态（U4）；app.py lifespan 启动段 try/except 回滚（U5）；pipeline refine 开关改读请求级 llm 快照（U6）；多处事件循环内同步文件 IO 入线程池（U9）；egress_gate provider=local 仅环回短路、非环回落闸防 PII 绕过（U12）；TaskDetail 结果拉取失败透出错误态（U14）；useTaskRunner startTask ocr 补 exclude_images（U15）；test_pipeline 收窄到 AuthenticationError（U20）。
  - **文档修复 4 条**：data-models RedactionRecord.kind 枚举 + PIIConfig 缺字段 + PipelineConfig 缺 ppt/content_crop/pdf（C4/U19）；api.md retry 不复用 output_dir（U17）；privacy.md §2 模块结构补 guard/ner/ner_install/markup（U18）。
  - **记录接受 / 延后 4 条**：stage 临时目录 TTL（U7）、幂等键（U10）、流式下载（U11）、token 明文入 URL（U16）——见 known-issues.md「#30 low 批次中按比例保留的事项」。U13（像素守卫）保留 PIL 默认。
  - **新增/更新回归**：`test_egress_gate`（+4 U12）、`test_task_manager`（+1 U1 drain）、`test_ws_next_progress`（+3 U3）、`TaskDetailResultsError.test.tsx`（+2 U14）；`test_update_result` 改断言到新错误码（C2）。
- **验收**：`check_quality.sh` 全绿；CI 两 job 观察转绿；证据贴回 #30 后关闭。
- **遗留**：U7/U10/U11/U16 属特性级 / 规模化，延后到对应 epic。

## 2026-07-13 - #22 编辑器公式占位替换跳过代码块（high）修复并验收

- **根因**：`markdownRoundtrip.ts / mathToPlaceholders` 在 `marked.parse` 前对**全文**裸
  `replaceAll` 抽取 `$...$`/`$$...$$` 为占位元素，不排除围栏/行内代码。含成对 `$` 的 shell/awk
  代码（`if [ "$a" = "$b" ]`、`echo $HOME$USER`）被注入 `<span data-math-inline>`；该 span 落在
  `<pre><code>` 里是**字面文本**，turndown 的 `mathInline` 规则只认元素节点、还原不了，用户在
  WYSIWYG 里改别处一字保存即把占位串写回代码块并 PUT 覆盖后端原文——**不可逆数据损坏**。
- **修复**：新增共享工具 `protectedRegions.ts / transformOutsideCode`（按"代码区 vs 非代码"切分，
  只对非代码片段做变换）；`mathToPlaceholders` 改走它，只在代码区外替换公式。同时把 `markdown.ts /
  escapeNonHtmlTags`（#27，同类"代码区不转义标签"）一并改走同一工具，消除两处重复的代码区正则漂移
  （保护范围差异——转义场景连公式区一起保护、占位场景要变换公式——留各调用方在非代码片段内处理）。
- **回归证据**：`mathRoundtrip.test.ts` 新增"代码块保护（#22）"4 用例（围栏/行内/Tiptap 全链路
  代码内 `$` 逐字保留 + 代码块外真公式仍抽取往返）；修复前 3 条复现失败，修复后全绿。新增
  `protectedRegions.test.ts` 8 条单测锁切分语义。
- **门禁**：`check_quality.sh` EXIT=0，前端 vitest 全绿。文档 `editor-math-design.md` §5/§9.3 补记代码区
  保护取舍。

## 2026-07-13 - #29 后端设计文档漂移成批更新并验收（8 处）

逐条对照当前实现更新 3 个后端设计文档，消除与实现相反的表述（纯文档，无代码/测试改动）：
- **api.md（4 处）**：① OCRConfigRequest 删除已因 #32/#33 移除的 `paddle_python`/`paddle_server_url`/
  `paddle_server_model_name`，补 `exclude_images` + allowlist 安全说明；② CreateTaskRequest 补 `ppt`/
  `crop_boxes` 两个已实现字段；③ 端点总览补 14 个漏登记端点（healthz/auth/crop/quality/layout/code-layout/
  processed-image/crop-figure/ner·ocr·gpus）+ `/download?formats=docx,pdf` 参数 + §2 文件清单补 5 个文件；
  ④ §6 错误响应从"MVP traceback"改为结构化 `{code,detail,params}` + 任务 error 200 字符摘要 + debug/error.txt。
- **pipeline.md（2 处 + 1 连带）**：⑤ process_tree/process_many 补 `ppt`/`overrides`、Task 补 `code`/`ppt`、
  create_task 补 `code`/`ppt`；⑥ §9.3 把"fail-fast"纠正为 `return_exceptions=True` 部分失败聚合语义
  （附集成方注意：FAILED 任务 results 可能非空）；连带修 §8.6 同类"MVP 错误"陈述。
- **data-models.md（2 处）**：⑦ PipelineResult.warnings 从 `list[str]` 改为结构化 `list[PipelineWarning]`
  并补 `error` 字段 + 消费方契约；⑧ LLMConfig.timeout 默认 600→60 并补 `timeout_per_1k_chars_s`/`timeout_max_s`
  线性放大机制。
- **门禁**：`check_quality.sh` EXIT=0（含 check_docs_links + typos），文档链接与索引完整性通过。

## 2026-07-13 - #28 质量门禁缺口修复并验收（3 处）

- **#28.1 删除引用未入库数据集的 18 条永久 skip 测试**：15 条依赖从未提交的 `tests/fixtures/age8-probe-basic`
  （assembly 5 / ide_layout 3 / ide_meta_extract 3 / grouping 3 / renderer 1）、2 条依赖 output/ spike 产物、
  1 条依赖 `test_images/PPT`——CI 与本机都零执行（死代码），且写死 `age8-probe-basic`/`page06835`/`f"{stem}.JPG"`
  违反红线。与此前用户确认删除的 `test_age8_e2e.py` 一脉相承，逐块 anchor 定位删除，保留同文件内合成 fixture
  真跑单测（覆盖由 `test_code_mode_e2e.py` 自包含 + 109 条单测承载），并清理连带失效 import/常量/docstring。
  用户决策：删除。
- **#28.2 mypy --strict 扩到 tests/ 与 scripts/**：`check_quality.sh` 原裸跑 `mypy --strict`（packages=["docrestore"]
  只查 backend 98 文件），与 pre-commit 逐文件覆盖 backend|tests|scripts 漂移——`--no-verify`/网页编辑可让
  tests/scripts 的类型错误绿灯入库。改为 `mypy --strict backend tests scripts`（284 文件），并修掉暴露的
  4 类错误：slide_rectify 入参 float32、paddle_ocr_worker `int(object)` 先取局部量再收窄、test_export_xlsx 从
  真源 html_table 导入避 no-implicit-reexport、pptx 单列 `follow_imports=skip` 让两模式对 RGBColor 判定一致。
- **#28.3 pre-commit typos entry 去机器绝对路径**：`entry: /usr/local/bin/typos/typos`（本机解压目录布局）
  在 CI/cargo/brew 标准安装（typos 是 PATH 单文件）下 executable not found，逼开发者 --no-verify 绕过整套
  门禁。改 `entry: typos` 走 PATH 解析。
- **门禁**：`check_quality.sh` EXIT=0（mypy 284 文件），vitest 303 用例、pytest 1793 passed / **29 skipped**
  （较修复前 47 减 18，OCR skip 仍 19/19 基线内）。

## 2026-07-13 - #27 逻辑正确性缺陷修复并验收（3 处）

- **#27.1 熔断告警订阅 key 未归一 → 前端收不到 llm_unavailable**：`pipeline._subscribe_breaker` 用原始
  `llm_cfg.model` 订阅，而 `_call_llm` 的 breaker key 经 `_normalize_model_id` 归一（自定义 api_base +
  非 provider/ 前缀模型名时加 `openai/` 前缀）。二者是不同 breaker 单例 → 订阅落在永不 OPEN 的实例上，
  provider 故障时"LLM 暂不可用，降级"提示永远推不出。改：订阅前复用同一个 `_normalize_model_id` 归一。
- **#27.2 update_result_markdown 写 sink 守卫校错变量**：只校验 `task.output_dir` 在受信工作根内，实际写
  入目标却是 DB 水合、从未校验的 `result.output_path`（及同目录 sidecar）。同一威胁模型（#34 DB 篡改/
  历史越界行）下越界 output_path 可致任意路径写入。补 `output_dir_within_root(str(result.output_path))`
  二次校验，镜像 `delete_task` 对真实 sink 的防线，越界拒写不落盘。
- **#27.3 escapeNonHtmlTags 不跳过代码区 → 预览 `&lt;vector&gt;`**：`markdown.ts` 只跳过公式区，代码块/
  行内代码中的 `<...>`（`#include <vector>`、`List<String>`）被转义成实体，而 CommonMark 在代码上下文
  不解码实体 → 预览显示字面 `&lt;vector&gt;`。扩展受保护区间正则，把围栏代码块 ```` ``` ```` 与行内代码
  `` `...` `` 排在 `<...>` 之前一并跳过。
- **回归**：`test_breaker_subscribe_key_27.py`（2）+ `test_output_path_guard_27.py`（2）+ markdown.test.ts
  "跳过代码区（#27）"（5）。
- **门禁**：`check_quality.sh` EXIT=0，vitest 303 用例、pytest 1793 passed / 47 skipped（OCR skip 19/19 基线内）。

## 2026-07-13 - #26 并发/资源生命周期红线修复并验收（4 处）

- **#26.1 vLLM 取消路径漏 SIGKILL + 提前脱管**：`engine_manager._stop_ppocr_server` 原在 killpg 前就
  `_untrack_pgid`，且 `wait_for` 抛 `CancelledError` 未捕获会跳过 SIGKILL 升级——无响应进程组既无人再杀、
  也不在 atexit/SIGHUP 兜底名单，独占 GPU 显存。改：捕获 `CancelledError` 分支强制 SIGKILL 后 `raise`，
  `_untrack_pgid` 与句柄清空移进 `finally`（杀之后才脱管）。
- **#26.2 上传会话生命周期**：过期清理原按 `created_at` 判定→分批/慢速上传超 1h 被 rmtree；写盘与清理
  无互斥→孤儿文件 + 事后 404。`upload.py` 给 `UploadSession` 增 `last_activity`（上传/完成刷新）与
  `active_uploads` 活跃计数，`cleanup_expired_sessions` 只清 `active_uploads==0 且 last_activity 超 TTL`。
- **#26.3 task_id 碰撞无声串档**：`uuid4().hex[:8]` 仅 32 位熵，碰撞时内存/DB 双向覆盖旧任务且无信号。
  `task_manager` 抽 `_generate_task_id`——以启动即水合的 `self._tasks` 为碰撞池，命中即重生成，连续
  `_MAX_TASK_ID_ATTEMPTS=8` 次才退 12 位 id 兜底，绝不覆盖。
- **#26.4 WS 旧连接污染新任务**：`useTaskRunner` 的 open/message/close 仅靠组件级 isMounted 守卫（仅卸载
  时 false），reset/取消任务后旧连接的 message/close 仍 setProgresses / 跑 REST 确认，把 UI 拉回旧任务
  "处理失败"弹框。抽 `isConnectionLive`（wsRef===本连接）与 `isPostCloseConfirmLive`（close 后 wsRef===
  undefined）两个纯谓词并复用于四处守卫，旧连接一律作废。
- **回归**：`test_stop_ppocr_cancel_26.py`（2）+ `test_task_id_collision_26.py`（4）+ test_upload.py
  `TestUploadLifecycleGuards26`（3）+ `wsConnectionGuard.test.ts`（7）。
- **门禁**：`check_quality.sh` EXIT=0，vitest 38 文件 298 用例、pytest 1789 passed / 47 skipped（OCR skip 19/19 基线内）。

## 2026-07-13 - #25 "静默吞失败/假成功"红线违规修复并验收（4 处）

- **代码模式缺页透出**：`pipeline.py` 抽出 `_code_result_warnings`，部分页缺行级 OCR 时追加
  `PipelineWarning("code_pages_missing_lines")` 进 result.warnings（DB 落盘 + 三语 i18n 软提示），
  不再仅打日志静默丢整页代码。
- **OCR 空缓存不复用**：`paddle_ocr.py` 缓存命中校验 `raw_text.strip()` 非空，空 result.mmd 不复用、
  重新 OCR；新鲜 OCR 空结果也留痕告警，杜绝"空结果冒充成功 + 固化空页"。
- **持久化断裂可见**：`database.py` 的 `update_status`/`complete_task_with_results` 校验 UPDATE
  `rowcount==0` 留痕；`task_manager._persist_new_task` INSERT 失败把失败挂到内存 `task.error`
  （get_task 对用户可见），不再 fire-and-forget 静默。
- **前端真实失败留痕**：`client.ts` 抽出 `logUnexpectedError`（404 静默、其它 console.error），
  DocCodePreview 3 处 + CodeViewer 1 处空/半吞 catch 统一走它，不再把 500/网络/鉴权伪装成空态。
- **回归**：`test_silent_failure_25.py`（7）+ `test_paddle_ocr.py`（2）+ `logUnexpectedError.test.ts`（4）。
- **门禁**：`check_quality.sh` EXIT=0，vitest 37/291、pytest 1780 passed / 47 skipped。

## 2026-07-13 - #23/#24 门禁缺口修复并验收（前端 vitest 上门禁 + OCR skip 可见性）

- **#23 前端 vitest 纳入门禁**：`frontend/tests` 36 文件 287 用例此前无 `test` 脚本、从未被任何
  自动门禁执行。`package.json` 增 `test`(vitest run)；`check_quality.sh` 前端环节 + CI quality job
  纳入 `npm run test`；`.pre-commit-config.yaml` 增 `frontend-vitest` hook；CLAUDE.md/AGENTS.md 门禁
  链路同步。现存 287 用例全绿，无需先修。CI quality job 日志已见 vitest 全量执行且通过。commit `6476568`。
- **#24 require_ocr_data 永久 skip 可见性**：19 条依赖 `require_ocr_data` 的测试（WS 契约/路径穿越
  安全断言/pipeline e2e/routes/integration）在无 GPU 门禁环境永久 skip，被"47 skipped"掩盖成绿灯错觉。
  取向：真跑需把 `_OCR` fixture 绑定当前数据集 stem（违反"禁止写死数据集标识符"红线）或自带独立
  fixture 数据集（需用户确认），故落 acceptance 第二支——`tests/conftest.py` 统一 skip 理由为常量
  `OCR_DATA_SKIP_REASON`，新增 session 钩子在终端摘要醒目呈现该类 skip 数量+理由+逐条 nodeid，并对
  数量设默认基线 `OCR_SKIP_BASELINE=19`（`DOCRESTORE_OCR_SKIP_MAX` 可覆盖）硬告警：>基线即判 session
  失败，防零覆盖面无声扩大。回归 `tests/test_ocr_skip_guard.py` 7 条 + 守卫三态实证。fixture 数据集
  取向留用户决策。
- **门禁**：`check_quality.sh` EXIT=0（含 vitest 全量 + OCR skip 横幅"19/19 基线内"），pytest
  1771 passed / 47 skipped。

## 2026-07-13 - #19 流式分段 overlap 段边界重复修复并验收

- **问题**：`StreamSegmentExtractor` 把上一段末 5 行前置拼进本段（供 LLM 去重），但非 LLM 路径
  （refiner=None / 精修异常回退 / 熔断 OPEN / PII block_cloud）原样返回，`_reassemble` 纯 join →
  最终 `document.md` 每个段边界重复约 5 行；LLM 路径 `overlap_before` 恒空、从未告知模型。
- **修复**：`segmenter.py` 新增 `last_overlap_lines` 属性暴露段首 overlap 行数（不改 2-tuple 返回签名）；
  `pipeline.py` 新增 `_split_overlap_head` 按行数切开段首 overlap 与正文，`_refine_segment_with_cache`
  加 `overlap_lines` 参数——非 LLM 路径返回**剥除段首 overlap 的正文**（消除段边界重复），LLM 路径把
  段首 overlap 作为 `overlap_before` 定位串告知模型（系统提示早已支持该字段，此前从未填充）。overlap 在
  redact 之后按行数切分，缓存键仍用完整 text，PII 与 resume 行为不变。
- **回归**：`tests/pipeline/test_stream_overlap_dedup.py`（13 条）——纯函数边界 + refiner=None/异常回退
  剥除 + LLM 路径 overlap_before + 端到端多段文档 reassemble 后内容行多重集 **== 输入**（无重复无丢失，
  断言从输入派生），并对照旧行为断言"确有逐行重复"证明修复承载。前后对照：60 行唯一内容 → 旧 75 行
  (重复 15) / 新 60 行 (重复 0)。
- **伴生 RateController 冷启动**：修复后段边界不再重复，"段更密"变无害，故本次不动 warmup，留后续可选优化。
- **门禁**：`PYTHONPATH=$PWD/backend bash scripts/check_quality.sh` → EXIT=0（mypy/ruff/typos/前端/
  secrets/docs-links/pytest 1764 passed 47 skipped）。

## 2026-07-13 - 数据完整性三连修复（#18 / #20 / #21）完成并验收

- **提交**：`cd3b88e`（`fix(core): 数据完整性三连——持久层 rollback / 共享 output_dir 保护 /
  上传同名消解`）。三条 high 缺陷均补回归测试、对照旧代码复现（含实测证据），full
  `check_quality.sh` 全绿（mypy/ruff/typos/前端/secrets/docs-links/pytest 1751 passed 47 skipped）。
- **#18 持久层零 rollback**：`database.py` 新增 `_write_txn` 上下文管理器统一写事务边界，`execute`
  失败或协程取消（`except BaseException` 覆盖 `CancelledError`）时显式 `rollback` 后重抛；5 个运行时
  写方法全部改走它，杜绝半开事务被下一个无关写者的 `commit` 连带提交造成的“终态但零结果”不可恢复态。
  `task_manager._persist_results` 落库失败改为留痕不埋雷（不退化成“只写状态不写结果”，DB 行经回滚保持
  非终态、重启 `_recover_interrupted` 安全恢复）。回归：`executemany` 抛 `OperationalError` 后断言
  ①任务状态不变 ②无关写者 commit 不携带半开事务。
- **#20 delete/cleanup 误删共享 output_dir**：`delete_task` 先摘记录再按引用判定，新增
  `_output_dir_referenced`（内存 + DB 全状态扫描，DB 失败 fail-safe 保留目录）——仅当目录不再被任何
  任务引用才 `rmtree`，镜像 `image_dir` 的引用保护；`resume_task` 把“active 检查 + create_task”放进
  同一把 `self._lock` 内原子完成，防双击产生两个共享同目录的并发任务。回归 5 条 + `repro_20.py` 对照
  复现（无护栏时删 A 直接毁 B 工作目录）。
- **#21 上传同名静默覆盖**：新增 `_dedupe_relpath`（镜像 stage 路径 `_allocate_link_name`，仅对文件名
  加 `_1` 后缀、保留子目录前缀），`upload_files` 维护 `used_relpaths` 逐份避让；一并修复超限第二份
  `unlink` 连带删掉第一份的加重变体。回归 4 条，对照旧代码全部复现（含加重变体 `len(files)==0`）。
- **已知本地坑复现**：`docrestore` editable 陈旧指向 `personal_projects/test/DocRestore`，本地跑
  pytest 须 `PYTHONPATH=$PWD/backend` 才用本仓库代码（CI 走 `pip install -e` 自动正确）。
- **下一步**：#19 流式分段 overlap → #23/#24 门禁 → medium 批次；Pro 版 #9 开工顺序由用户定。

## 2026-07-12 - 全量评审（设计+实现）完成，34 条确认缺陷入 issues #18–#30

- **评审方式**：7 维度（并发/后端正确性/API 持久化/安全隐私/前端/设计文档一致性/测试门禁）xhigh
  串行 workflow（防限额，全程同时仅 1 个 subagent），60 条去重发现 → 40 条 medium+ 逐条对抗验证
  → **确认 34 / 否决 6**，另 20 条 low 线索透出。全程撞限额 2 次，靠 workflow 断点续跑（缓存回放
  已完成 agent）零重复消耗接力完成，总计 47 个 agent、约 3.4M tokens。
- **High 8 条（7 个 issue，两条 DB 同根因合并）**：#18 持久层零 rollback 半开事务污染（实测复
  现）、#19 流式分段 overlap 在非 LLM 路径成品重复正文（实测复现）、#20 delete_task 误删 resume
  共享 output_dir、#21 上传同名覆盖谎报成功、#22 编辑器数学占位符破坏代码块、#23 前端 vitest 从
  未进门禁、#24 19 条 OCR 测试永久 skip。
- **Medium 22 条按主题 5 个 issue**：#25 静默吞失败/假成功红线违规（4 处）、#26 并发与生命周期
  （4 处）、#27 逻辑正确性（3 处）、#29 后端文档漂移（8 处）、#28 质量门禁缺口（3 处）。
- **Low 汇总 1 个 issue**：#30（4 条已确认 + 20 条未验线索 + 各维度 finder 轻量备注原文）。
- **否决 6 条**均有验证 agent 的反驳证据（如 upload rmtree 实际在 to_thread、PII fail-closed 有
  warning 透出等），留在评审 JSON 的 rejected 节备查。
- **issue 质量**：每条含失败场景 + 折叠的对抗验证证据（多条带实测复现脚本结论）+ 修复方向 + 验
  收标准（回归测试留证后才可关闭）。
- **下一步**：修复顺序建议 #18/#20/#21（数据完整性）→ #19 → #23/#24（门禁）→ medium 批次；与
  Pro 版 #9 开工顺序由用户定。

## 2026-07-11 - Pro 版 issues 建立（#8–#17）+ Windows 开发环境策略固化

- **设计文档已提交推送**：ff4024c（`docs(core): add Pro edition blockers review and architecture
  draft`），CI 双 job 绿，diagrams job 编译新增 3 张图通过。
- **GitHub issues #8–#17 建立**（按 issue-workflow 规范）：P0 Epic #8（子 issue：#9 Storage 接口与
  本地实现 / #10 调用点收口 blocked-by #9 / #11 ProcessSupervisor POSIX 收口）、P1.0 Windows 加速
  选型 spike #12（可与 P0 并行）、P1 Windows Epic #13（blocked-by #11+#12）、P2 移动 App #14、
  P2.5 开放 API 自部署版 #15、P3 SaaS 队列化 #16（blocked-by #8）、P4 多租户计费 #17（blocked-by
  #16）。可开工子 issue（#9/#10/#11/#12）均含 API 签名草案与 mock 自测验收门槛。
- **Windows 开发环境策略（用户确认，写入 pro-architecture.md §5.6）**：不整体迁移到 Windows 开发；
  三层分工——Linux 主开发（全部代码含 Windows 分支）+ windows-latest CI（无 GPU 可覆盖的全部验证：
  单测全量、Job Object 哑子进程树、启动器冒烟）+ Windows 实机仅两个节点（#12 spike 与 P1 验收，需
  NVIDIA 独显，无实机可租云 GPU Windows）。§5.5 验收口径同步微调（无 GPU 项允许同机禁用 CUDA 或
  VM 覆盖）。排期含义：#9 → #11 不等 Windows 机器即可开工。
- **顺带发现**：旧 issue #5（JSON 结构化导出）、#6（PPTX 输入）对应功能已合入（c32c288 /
  fd39738），可关闭——留用户决定。
- **下一步**：从 #9 开工（Storage 接口定义与本地 FS 实现）。

## 2026-07-10 - Pro 版立项：阻碍点评审 + 架构草案（Windows / 移动 App / SaaS / 开放 API）

- **背景**：用户提出在公版基础上做私有 Pro 版，四大新能力——① Windows 部署（本地跑通全功能、硬
  件自检测智能配置）；② Android/iOS App 配对连接自部署服务、实时拍照远程处理移动端渲染；③ SaaS
  7×24 高并发；④ 开放接口对接知识库/图书馆系统。要求先评审现状 block 点、再出架构草案。
- **评审报告**：新增 `docs/zh/pro-blockers-review.md`。串行内联通读 engine_manager / database /
  task_manager / app / auth / config / hardware_profile / gpu_detect / base / upload / routes /
  start.sh 后按四维度定级：Windows 4 硬阻塞（killpg 等 POSIX API 在正常 shutdown 主路径、vLLM 无
  Windows 原生支持、bash+setsid 脚本、conda `which` 探测）；移动 2 硬阻塞（无配对发现、无 TLS）；
  SaaS 6 硬阻塞（任务执行内嵌 API 进程、全量任务驻内存、SQLite、本地路径贯穿全栈、无租户模型、
  进度/上传会话单进程态）；开放 API 1 硬阻塞（无 webhook）。同时清点有利基础：硬件 auto profile、
  pynvml/nvidia-smi 双路径 Windows 可用、device token 已预留手机配对语义、ppocr-server 已支持异机
  部署、OCR worker JSON Lines 协议可演化为远程推理服务。
- **架构草案**：新增 `docs/zh/pro-architecture.md`（约 420 行，3 张 PlantUML 图全部
  `java -jar plantuml.jar` 真编译通过：总体分层组件图 / SaaS 部署组件图 / 移动配对时序图）。核心
  决策：换底盘不换引擎（core 零重写）；P0 先立 `Storage` + `ProcessSupervisor` 两根抽象柱子（
  Repository/TaskQueue/EventBus 刻意推迟到 P3 避免死代码）；部署形态矩阵 D1-D4 由装配层选择实现、
  core 不感知形态；Windows 用 Job Object 等价 killpg+PDEATHSIG、vLLM 靠"原生 basic 档 + 远程 VL +
  WSL2"三档绕行不硬移植；移动端二维码配对（URL+token+自签证书指纹 pinning）+ React Native 建议；
  SaaS 走 PG/Redis/S3 + worker 池；开放 API 补 webhook/一步提交/schema_version/多 token。演进路线
  P0 → {P1 Windows, P2 移动, P2.5 开放 API} 并行 → P3 队列化 → P4 多租户。文末列 5 个开放问题
  （App 技术栈、SaaS 规模、Windows 降级预期、计费范围、私有仓库策略）待用户确认。
- **验证**：`check_docs_links.py` / `check_secrets.py` / typos / `check_diagrams.sh`（全仓 10 张图
  含新增 3 张）全绿；两份新文档已入 `docs/zh/README.md` 索引（新增"Pro 版规划"分类）。
- **协作机制**：应用户要求固化"禁止并行 subagent、重活串行、撞额度墙等 5 小时续作"协议入项目
  memory；本次评审全程主会话内联串行完成，未开任何 subagent。
- **决策确认（2026-07-11）**：五个开放问题全部获用户确认——① App 技术栈 React Native + Expo；
  ② SaaS 本机 docker-compose 自测先行、后期迁高算力云；③ Windows 不接受只有 basic 降级，§5.3 扩充
  为原生加速候选矩阵（VL paddle 原生推理首选 / llama.cpp GGUF+Vulkan / transformers 直跑 /
  DirectML+OpenVINO 增强 basic 档）+ P1.0 选型 spike 作为 P1 首个子 issue；④ 开放 API 含计费（计量
  + 计费网关入 P4）；⑤ 本仓库即私有 Pro 版，公版另仓库按 feature 做 upstream（已存项目 memory
  `repo-strategy`）。草案状态改为"已确认，可立项拆解"，§11 改写为决策记录。
- **遗留**：未动任何代码；下一步按 issue-workflow 拆 P0（Storage + ProcessSupervisor 抽象）子
  issue 开工。本次未提交（是否提交由用户决定）。

## 2026-07-10 - 参考 project-scaffold 补工程脚手架（CI / 提交门禁 / 密钥扫描 / 文档链接门禁）

- **背景**：参考另一项目抽象出的通用脚手架 `project-scaffold`，按"只取缺少的、适合本项目的，不
  简单复制"原则查缺补漏。核心证据：`AGENTS.md` 原第 100 行自己写着"本仓库目前尚无
  `.github/workflows`，此项待接入 CI 后生效"；且最近一次提交刚把提交规范升级为中英双语格式，
  与 scaffold 的 commit-msg 校验逐字符一致，但本仓库没有任何东西在强制。scaffold 里契约词表防
  漂移、跨机协同预览、`codex-rules/` 多文件拆分、`.claude/` 本地规则副本这几块判断为不适合（内容
  站/多机协作场景专用，硬套会制造与本仓库现状矛盾的第二套真相源），未吸收。
- **CI**：新增 `.github/workflows/ci.yml`，`quality` job（ubuntu-latest）跑
  `bash scripts/check_quality.sh`；`diagrams` job 用固定版本 `plantuml-1.2026.1.jar`（SHA256 与本机
  `/home/lyty/work/envcfg/plantuml-1.2026.1.jar` 逐字节核对一致）编译校验 `docs/` 下全部 5 处
  PlantUML 图。新增 `scripts/check_diagrams.sh` 复用既有 `.codex/skills/plantuml-in-markdown` 技能脚
  本做提取/编译，不重新发明逻辑。
- **提交信息门禁**：没有新开 scaffold 的 `.githooks/`（会和本仓库已用的 `pre-commit` 框架争
  `core.hooksPath`），改为把校验正则移植成 `scripts/check_commit_msg.sh`，挂到
  `.pre-commit-config.yaml` 的 `commit-msg` stage（需额外 `pre-commit install --hook-type commit-msg`
  才生效）。
- **密钥扫描 / 文档链接门禁**：`scripts/check_secrets.py`、`scripts/check_docs_links.py`（零依赖
  Python，而非照搬 scaffold 的 Node ESM——根目录本无 `package.json`）。密钥扫描刻意不扫
  `tests/`（Python 测试固件的假 token/密码已由 ruff `S105`/`S106` + 既有 `# noqa` 把关，另开一套
  `pragma: allowlist secret` 标注体系只会冲突）；"不带引号 keyword=value"规则只对 shell/YAML 等配置
  文件生效，避免把 `token = get_token()` 这类正常 Python/TS 变量赋值大批量误报（实测过，直接照搬
  scaffold 全量规则会在 backend 源码里炸出十几处误报）。跑出 5 处历史误报（环境变量名常量、
  tokenizer 特殊 token 字面量、正则注释里的 URL 示例）逐条打 `pragma: allowlist secret` 消音。
  文档链接门禁按本仓库双语目录结构适配（`docs/zh/README.md` 索引 `docs/zh/` 全部文档、
  `docs/en/README.md` 索引 `docs/en/` 全部文档，而不是 scaffold 单层索引），实跑后揪出 6 处真实断链
  （`docs/en` 遗留的 `ws_progress.md`/`result_delivery.md`/`scheduler.md` 幻链、`pdf-mode.md` 指向本地
  生成产物的链接）和 22 处未入索引的文档（`docs/zh/README.md` 18 处、`docs/en/README.md` 4 处，多是
  PII 专题设计文档和后续新增的功能设计文档），全部修复。
- **其它脚手架件**：`.editorconfig`/`.gitattributes`（裁剪掉 scaffold 里不适用的 `.ps1`/`.githooks`
  条目）、`.github/pull_request_template.md`（检查项换成本项目实际红线：隐私脱敏契约、UI 截图验证、
  `check_quality.sh`、`progress.md`）、`.github/CODEOWNERS`（单人维护，最小版 `* @lyty1997`）。
- **顺手修复的环境阻断**：`mypy --strict` 在检查任何业务代码前就因 numpy 2.5.0 stub 用 PEP 695
  `type` 语句、而 `pyproject.toml` 配的是 `python_version = "3.11"` 而硬 abort；`ignore_errors`/
  `follow_imports=skip` 都拦不住（失败在 stub 解析成 AST 这一步，早于 per-module 规则）。改
  `python_version` 为 `"3.12"`（本机实际开发环境就是 3.12.13）后 **mypy --strict 98 个源文件全绿**，
  之前被 abort 挡住、从未真正跑到的文件也一并过了。详见 `docs/zh/known-issues.md` 新增两条。
- **前端**：`frontend/tsconfig.app.json` 补齐全局 TS 规范要求但此前缺失的
  `noPropertyAccessFromIndexSignature`，打开后暴露 39 处 `obj.prop`（应为 `obj["prop"]`）的索引签名
  访问，逐条改完，`typecheck`/`lint` 0 error、`vitest run` 287 passed。
- **验证**：`bash scripts/check_quality.sh` 全绿（mypy/ruff/typos/前端 typecheck+lint/密钥扫描/文档
  链接门禁），唯独脚本裸 `pytest` 步骤在本机因**历史遗留的 editable 安装指向另一个旧 checkout**
  报 `ModuleNotFoundError`（与本次改动无关，CI 里全新安装不会复现，详见 known-issues.md）；改用
  `PYTHONPATH=backend .../envs/docrestore/bin/python -m pytest --tb=short -q` 拿到权威信号
  **1741 passed / 47 skipped**，与改动前基线一致，无回归。`scripts/check_diagrams.sh` 对现有 5 处
  PlantUML 图实跑通过。`scripts/check_commit_msg.sh` 用合规/不合规/merge 例外几种提交信息文件手工
  验证退出码，未触发真实 `git commit`。
- **遗留**：CI 是否真正在 GitHub Actions 上跑绿需要实际 push 触发验证——本次未主动 push，由用户
  确认后 push，按 `git-workflow.md` 规矩跟踪到转绿为止。用户提出"整个应用需要能在 Windows 平台部署
  运行"，范围远超本次脚手架任务（涉及 `engine_manager.py` 的 `SIGHUP`/`killpg`、pipeline 子进程的
  `start_new_session`+`PDEATHSIG` 等 Linux 专属机制，需要独立的跨平台子进程生命周期管理设计），已存
  项目 memory，按用户既有规范应作为独立任务先出设计文档再动工，本次未展开。本次未提交（是否提交
  由用户决定）。

## 2026-07-07 03:15 CST - #6 续²：PPTX 左侧改为逐页真实幻灯片渲染图（推翻文件卡方案）

- **背景/纠偏**：上一条（23:55）把「左侧预览」做成了一个 PPTX 文件名卡片（点击下载原文件）。用户澄清真实诉求是**左侧逐页显示幻灯片内容**、与右侧还原 Markdown 对比，且那个文件名按钮点了只会下载 .pptx（浏览器不渲染）＝「打不开」。原 `docs/zh/pptx-input.md` 把「渲染幻灯片截图 / 引入 LibreOffice」列为非目标，正是左侧空白的根因。经用户确认改用 **LibreOffice 渲染真实幻灯片**（本机已装 soffice）。
- **设计文档**：改写 `docs/zh/pptx-input.md`——§1 增补「左侧逐页幻灯片渲染图」目标、§2.2 记录 soffice→pdf→pdfium 取舍、§5 幻灯片图落 image_dir 命名、§8 新增数据流（含 PlantUML 活动图，已 `java -jar plantuml.jar` 真编译 540×542 通过）/marker 对齐/fail-closed。
- **后端**：新增 `render/pptx_slides.py`（`soffice --headless --convert-to pdf`，唯一 UserInstallation 临时 profile 避单实例锁 + start_new_session + 超时 killpg + stderr 捕获，复用 `run_export_command` 子进程纪律）→ 复用 `render_pdf_to_dir`（新增 `page_word` 参数，默认 `page` 不改 PDF 行为）栅格化成 `{stem}_slide_{N:04d}.png`。`pptx_to_markdown` 的 page marker 改引用该文件名（与「marker=源图文件名」约定一致，左右滚动同步）。`_ingest_pptx` 在成功解析后把幻灯片渲染进 image_dir（单落根/多落 `{stem}/`），**fail-closed**：soffice 缺失/失败只记 `pptx_slides_unavailable` warning + 日志留痕，不阻断 Markdown。混合输入自检改用 `_has_foreign_images`（忽略自产 `*_slide_NNNN.png`，避免 resume 误判）。新增 warning code 三语 i18n。
- **前端（推翻文件卡）**：幻灯片渲染图即普通图片，走**现有图片链路**（与 PDF 逐页 PNG 完全同路），左侧直接逐页显示。删除上一条新增的 `filterSourceFilesForDoc`/`sourceDocumentKey`/源文件卡 UI/`.source-file-*` CSS 及相关测试；`SourceImagePanel`/`DocCodePreview` 回到 images-only。后端 `source-images` 的 `files` 字段保留（图片+原文件清单，前端暂不渲染，供未来「下载原文件」）。
- **验证**：逐文件 mypy/ruff/typos hook 全绿；`pytest tests/` **1741 passed / 47 skipped**（+6：3 幻灯片渲染 + 3 ingest，含真 soffice 渲染、fail-closed 降级、resume 守卫）；前端 `typecheck` + `lint`（0 error，2 既存 warn）+ `vitest` **287 passed**。**端到端实测**：脚本造 3 页 PPTX 走 `process_tree`，真实产出 `review_slide_000{1,2,3}.png`（60/106/62 KB，CJK 标题/要点/表格清晰）并已发用户查看，marker `review_slide_0001.png` 与文件名对齐。
- **遗留**：未起全栈跑浏览器截图（需后端+前端+建 pptx 任务）；已用「真实渲染图 + 前端复用 PDF 同款图片链路 + 组件测试」替代论证。`files` 字段前端未消费。未提交，待用户「提交」。

## 2026-07-06 23:55 CST - #6 续：PPTX 输入的左侧原文件预览（已被上一条推翻，保留存档）

- **主题**：为 PPTX/PDF 输入补上左侧「原文件」预览对比。图片仍显缩略图；PPTX/PDF 渲染成可点击文件卡（新标签打开）。承接被中断任务，完成收尾 + 修复首轮门禁暴露的 4 处问题。
- **后端**：`/source-images` 响应新增 `files`（`{name, kind}`，kind ∈ image/pdf/pptx），旧 `images` 字段保留兼容；`list_source_images` 扫描逻辑拆 `_source_file_kind` + `_scan_source_files` 两个模块级 helper（C901 12→合规）；`get_source_image` 支持 PDF/PPTX 后缀，404 文案「图片不存在」→「源文件不存在」。顺带修 `render/pptx.py` 两处既存门禁失败：`_is_picture_shape` 返回 Any（包 `bool()`）、`serie`→`series` 拼写。
- **前端**：`SourceFilePayload` schema + `files` 字段（zod `.default([])`）；`SourceImagePanel` 把 `files` 映射为带 `kind` 的列表项，`SourceImageList` 对非图片渲染 `.source-file-card`；`sourceImages.ts` 的 `sourceDocumentKey` 对齐后端 `safe_pptx_stem` 净化规则（去字符串 spread 改正则、`replaceAll`）；`CodeViewer`/`imageNameToListItem` 补 `kind` 字段；三语标题「原图（点击放大）」→「原文件」；App.css 新增文件卡样式（复用主题变量）。
- **修复的首轮门禁问题**：list_source_images 复杂度、404 文案、`DocCodePreview.test.ts` 两处字符串误写成真实换行（未终止字符串）、`sourceImages.ts` 3 条 lint；另修 `FigureCropDialog.test.tsx` 两处 mock 缺 `files` 导致的 tsc 报错。
- **验证**：逐文件 mypy/ruff/typos hook 全绿；`PYTHONPATH=backend .../docrestore/bin/python -m pytest tests/` **1735 passed / 47 skipped**；前端 `npm run typecheck` 通过、`npm run lint` 0 error（保留既有 2 条 Fast Refresh warning）、`vitest run` **289 passed / 36 files**。新增回归：后端 `files` 三类断言 + PPTX 字节；前端 PPTX 文件卡渲染（无 img、href/target/badge 断言）。
- **遗留**：未跑活体 Playwright 截图（需真实 PPTX 任务 + 双服务），改以组件渲染级测试验证卡片结构；沿用 #5 记录的 `check_quality.sh` 整包 mypy/pytest 环境阻断。本批未提交，待用户「提交」。

## 2026-07-06 22:41 CST - #6 支持 PPTX 输入并输出 Markdown

- **主题**：支持直接输入 `.pptx`，解析为 Markdown + images/，与图片/PDF 输入三类互斥。
- **设计**：新增 `docs/zh/pptx-input.md`，选用 `python-pptx` 直接解析而非 LibreOffice/栅格化；范围限定为文本、表格、图片和 chart 元数据，复杂 SmartArt/动画不承诺像素级还原。
- **后端**：新增 `docrestore.pipeline.render.pptx`，输出 `document.md` 与 `.document.anchored.md`；`Pipeline.process_tree()` 在 OCR/PDF 前旁路 PPTX，单 PPTX 落根、多 PPTX 分子目录，坏文件转 `PipelineResult.error`；上传、create_task、filesystem browse、server source stage 均支持 `.pptx` 并保持图片/PDF/PPTX 三类互斥。
- **前端**：上传文件类型判断、accept MIME、互斥提示、上传预览占位卡和三语 i18n 增加 PPTX。
- **验证**：`ruff check` 本次触碰 Python 文件通过；docrestore 环境目标 pytest `36 passed, 4 skipped, 1 warning`；前端 `npm run typecheck` 通过；`npm run lint` 0 error（保留既有 `MarkdownWysiwygEditor.tsx` Fast Refresh warning）；相关 vitest `19 passed`。
- **视觉验证**：启动 `npm run dev -- --host 127.0.0.1 --port 3000`，Playwright 截图 `screenshots/current.png`（1440×1054）并生成 `screenshots/current.snapshot.md`；上传提示完整显示、无重叠或横向溢出。控制台 502 为未启动后端时 Vite proxy 访问 `/api/v1/*` 失败。
- **遗留**：未跑 `bash scripts/check_quality.sh`，沿用 #5 记录的环境阻断；`scripts/screenshot.js` 仍不存在，按既有替代路径使用 Playwright 截图。

## 2026-07-06 12:17 CST - #5 结构化 JSON 验收与小修

- **主题**：验收用户提交的 #5 机器可读 JSON 结构化输出与对外 API 端点。
- **结论**：主线设计与实现对齐：`build_document_json` 统一重组内容/几何/语义三层，API 端点与 `?formats=json` 复用同一构建函数，code 模式返回 `JSON_NOT_AVAILABLE` 或 zip 跳过。
- **修复**：补两处小偏差：单行 `<table>...</table>` 解析立即闭合，避免吞掉后续段落；无几何 sidecar 时按契约省略 `layout` 字段，而不是返回 `layout: null`。新增对应回归断言。
- **验证**：#5 针对性回归 `48 passed`；`ruff check` 触碰文件通过；前端 `npm --prefix frontend run typecheck` 通过、`lint` 0 error（保留既有 Fast Refresh warning）；`PYTHONPATH=backend /home/lyty/work/ai/env/anaconda3/envs/docrestore/bin/python -m pytest --tb=short` 全量通过：`1721 passed, 47 skipped, 1 warning`。
- **遗留**：`bash scripts/check_quality.sh` 仍受环境阻断：整包 `mypy --strict` 先停在 numpy stub `Type statement is only supported in Python 3.12 and greater`；脚本直接调用的 `pytest` 命中旧/未同步包路径，需带 `PYTHONPATH=backend` 或修正环境后再作为统一门禁使用。

## 2026-07-05 20:52 CST - #3 脱敏功能增加误识别风险提示

- **主题**：在脱敏功能说明下方提示用户“可能误识别破坏文档内容”。
- **完成**：`TaskForm` 脱敏区域新增 `taskForm.piiRiskNote` 文案；三语 i18n 同步；新增轻量 warning 样式，提示位于脱敏描述和自定义敏感词输入区之间。
- **验证**：前端 `npm run typecheck` 通过；`npm run lint` 通过但保留既有 `MarkdownWysiwygEditor.tsx` Fast Refresh warning；沿用正在运行的 Vite dev server，用 Playwright 滚动到脱敏区域并截图验证提示未重叠、未溢出。
- **遗留**：无。

## 2026-07-05 20:47 CST - #4 API Token 服务端管理与前端 UI

- **主题**：API Token 设置从“仅本地保存/清除”扩展为可管理默认 device token；环境变量 Token 仍由部署环境管理。
- **完成**：新增受保护的 `POST /api/v1/auth/token` 与 `DELETE /api/v1/auth/token`。生成操作会轮换 device token、写入配置文件并仅本次返回新 token；删除操作会撤销当前 token、轮换服务端 token 但不返回明文，前端清除本地保存值并提示重新读取。`env` / `unknown` / `insecure` 来源不允许 UI 管理。
- **前端**：Token 设置弹窗新增“生成新 Token / 撤销服务端 Token”操作区；未保存有效 token 时禁用服务端操作；环境变量来源展示部署管理提示；弹窗在矮视口下增加内部滚动，避免按钮和标题被裁切。
- **验证**：`tests/api/test_auth.py` 27 passed；相关 `ruff check` 通过；前端 `npm run typecheck` 通过；`npm run lint` 通过但保留既有 `MarkdownWysiwygEditor.tsx` Fast Refresh warning；按 UI 规范启动 `npm run dev -- --host 127.0.0.1 --port 3000`，用 Playwright 打开 Token 弹窗并截图验证布局，仓库无 `scripts/screenshot.js` 可用。
- **遗留**：未做后端真实运行实例的手工 curl 联调；下一项继续处理脱敏误识别风险提示。

## 2026-07-05 14:42 CST - #2 CPU OCR 线程数自动扩展

- **主题**：CPU profile 不再固定 4 线程，按逻辑 CPU 自动扩展并支持环境变量覆盖。
- **完成**：新增 `OCRConfig.ocr_cpu_threads`，`DOCRESTORE_OCR_CPU_THREADS` 可配置线程数；`cpu` profile 默认按逻辑核数自动，封顶 16，显式配置可超过封顶；`PaddleOCREngine` 向 worker 传 `cpu_threads`，worker 用该值设置 `OMP_NUM_THREADS` / `MKL_NUM_THREADS` 和 PaddleOCR `cpu_threads`；`/api/v1/ocr/status` 返回实际 `ocr_cpu_threads`。
- **文档**：更新 README、部署文档、OCR 文档、数据模型文档和 `scripts/start.sh --help`。
- **验证**：`tests/test_config.py`、`tests/ocr/test_hardware_profile.py`、`tests/ocr/test_paddle_ocr.py`、`tests/scripts/test_paddle_ocr_worker.py`、`tests/api/test_ocr_endpoints.py` 共 72 passed；相关 `ruff check`、`mypy`、`bash -n scripts/start.sh`、`git diff --check` 通过。

## 2026-07-05 14:22 CST - 提交 OCR 硬件自适应改动并创建 CPU 插图/图表调研 Issue

- **主题**：按用户要求先提交当前 OCR 硬件自适应、CPU profile 加固、状态接口与文档测试改动，再创建后续 CPU 保留插图/图表路线调研 issue，暂不写生产代码。
- **完成**：提交 `fffb3d5 feat(ocr): 增加硬件自适应 OCR 配置`；创建 GitHub issue #1「调研 CPU 模式保留插图和图表的 OCR 路线」，范围限定为路线 3（CPU layout/structure pipeline）与路线 4（CPU 跑 VL/VLM 文档解析）的硬件成本、性能、输出质量对比。
- **参考**：issue 正文引用 PaddleOCR latest、PP-StructureV3、PaddleOCR-VL、推理引擎配置、多硬件使用指南。
- **遗留**：未开始实现 CPU 保留插图/图表链路；下一步应先跑 issue 中定义的 spike 和对比报告。

## 2026-07-05 11:49 CST - 修复 PaddleOCR CPU oneDNN/PIR 兼容失败

- **主题**：用户实测 CPU profile 任务失败，PaddleOCR basic 抛 `(Unimplemented) ConvertPirAttribute2RuntimeAttribute not support [pir::ArrayAttribute<pir::DoubleAttribute>]`，栈位于 Paddle oneDNN executor。
- **判断**：该错误来自 Paddle CPU / oneDNN 路径，不是旧 vLLM/GPU 链路；当前 `nvidia-smi` 仅远程桌面占 185MiB，无 ppocr-server / vLLM / OCR worker 残留。
- **修复**：`scripts/paddle_ocr_worker.py` 在 CPU profile 下除 `device="cpu"` 外，显式设置 `enable_mkldnn=False`、`mkldnn_cache_capacity=0`、`cpu_threads`，并设置 `FLAGS_use_mkldnn=0` / `FLAGS_enable_mkldnn=0` / `FLAGS_use_onednn=0`，绕开 oneDNN/MKLDNN；CPU OCR 完成后跳过 `_clear_gpu_cache()`，避免 CPU 路径再触碰 torch/cuda。
- **验证**：确认本机 `ppocr_client` 环境 `PaddleOCR.__init__` 支持 `**kwargs`；扩展目标回归 86 passed；相关 `ruff check` 与 `mypy` 通过。
- **遗留**：需用户重新启动后端并重跑 CPU 任务做真实样张验证；若 PaddleOCR 版本仍在 CPU native 路径失败，需要进一步评估锁定 Paddle/PaddleOCR 版本或新增 OCR CPU 专用轻量引擎。

## 2026-07-05 00:23 CST - 修正 CPU Profile 仍占 GPU 与旧包导入问题

- **主题**：用户实测 `DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu` 后仍看到 vLLM / GPU 显存 9GB+，且 `/ocr/status` 返回 `UNAUTHORIZED` 未见新增字段。
- **定位**：`UNAUTHORIZED` 是鉴权层提前拦截，需带有效 token 后才会返回 OCR status 字段；当前运行中的 uvicorn 工作目录在 `DocRestore-pro`，但同一 Python 解释器 `import docrestore` 实际落到 `/home/lyty/work/personal_projects/test/DocRestore/backend/docrestore/__init__.py`，导致 8000 端口跑的是旧 checkout。进程列表也显示 ppocr-server / worker 路径来自旧 checkout。
- **修复**：`scripts/start.sh` 在启动后端前强制 `PYTHONPATH=$PROJECT_ROOT/backend:$PYTHONPATH`，确保 uvicorn 优先加载当前 checkout 源码；help 示例补 `DOCRESTORE_OCR_ACCELERATION_PROFILE`。
- **CPU 加固**：`PaddleOCREngine` 在 CPU profile 下向 worker 初始化命令传 `device=cpu`；`scripts/paddle_ocr_worker.py` 初始化 basic pipeline 时显式 `PaddleOCR(device="cpu")`，不再只依赖 `CUDA_VISIBLE_DEVICES=""`。
- **验证**：`bash -n scripts/start.sh` 通过；用当前运行后端的同一 Python 解释器验证前置 `PYTHONPATH` 后 import 到 `DocRestore-pro/backend/docrestore`；扩展目标回归 `tests/test_config.py`、`tests/ocr/test_hardware_profile.py`、`tests/ocr/test_paddle_ocr.py`、`tests/scripts/test_paddle_ocr_worker.py`、`tests/api/test_ocr_endpoints.py` 与相关 pipeline 测试共 85 passed；相关 `ruff check` 与 `mypy` 通过。
- **遗留**：未自动杀掉当前仍在运行的旧 uvicorn / ppocr-server / worker 进程；需要用户停止旧服务后从当前仓库重新启动，或明确授权后由 Codex 清理这些进程。

## 2026-07-04 23:02 CST - README 补充 OCR Profile 配置入口

- **主题**：把 `DOCRESTORE_OCR_ACCELERATION_PROFILE` 的设置方式和 `/api/v1/ocr/status` 查询方式同步到根目录 `README.md`，方便部署时直接查阅。
- **完成**：README 环境变量表新增 OCR 硬件自适应 profile；启动示例新增强制 CPU/basic OCR；OCR 引擎说明段补充 `auto/manual/gpu_server/gpu_balanced/gpu_low/cpu` 含义、重启要求和状态查询字段。
- **验证**：人工核对 README 表格、命令块和指向 `docs/zh/deployment.md#4-ocr-引擎配置` 的锚点。

## 2026-07-04 22:40 CST - 暴露当前 OCR 硬件 Profile 状态

- **主题**：补齐 OCR 硬件自适应配置的可观测性，避免只能从启动日志判断当前到底命中了哪个 profile。
- **完成**：`GET /api/v1/ocr/status` 新增返回 `ocr_acceleration_profile`、`resolved_ocr_acceleration_profile`、`ocr_acceleration_reason`、`paddle_pipeline`、`ocr_batch_size`、`gpu_memory_utilization`、`max_model_len`、`max_tokens` 和 `paddle_server_backend_config`。`EngineManager` 保存当前生效 `OCRConfig`，引擎切换后 status 反映当前配置；未初始化时返回启动默认配置。
- **文档**：`docs/zh/backend/ocr.md` 与 `docs/zh/deployment.md` 增加通过 `/api/v1/ocr/status` 查看实际硬件 profile 的说明。
- **验证**：`tests/api/test_ocr_endpoints.py` 与 `tests/ocr/test_hardware_profile.py` 通过；相关 `ruff check` 与 `mypy` 通过。

## 2026-07-04 19:20 CST - 落地硬件感知 OCR 加速 Profile

- **主题**：把 OCR 显存/CPU 调研推进为可运行配置：服务启动时按部署机器 GPU/显存自动选择 OCR 加速 profile，强 GPU 服务器放大 batch/吞吐，普通 PC 自动降级到低显存或 CPU 可跑路径。
- **完成**：新增 `backend/docrestore/ocr/hardware_profile.py`，提供 `auto/manual/gpu_server/gpu_balanced/gpu_low/cpu` 六档 profile；`auto` 按 NVIDIA GPU 总显存、可用显存、compute capability 决策。`DOCRESTORE_OCR_ACCELERATION_PROFILE` 可强制覆盖，`manual` 保留用户显式配置。
- **配置效果**：`gpu_server` 面向 24GB+ 服务器，batch 8、较大上下文并启用 vLLM CUDA graph；`gpu_balanced` 面向 12GB 桌面卡，batch 2、`max_model_len/max_tokens=4096`、较低 `gpu_memory_utilization` 并使用低显存 PaddleOCR-VL backend YAML；`gpu_low`/`cpu` 强制退到 `paddle-ocr/ppocr-v4` basic pipeline、batch 1，避免 VL/server 形态硬吃显存。
- **Pipeline 行为修复**：正式 `_ocr_producer` 已消费 `OCRConfig.ocr_batch_size`，对支持 `ocr_batch()` 的引擎按 batch 预处理、推理、发布结果；之前 batch 主要只在 bench/直接调用中生效。
- **CPU 路线**：`cpu` profile 会隐藏 CUDA、关闭 GPU monitor，并让 `EngineManager` 使用 CPU 目标，不再默认挑 GPU `0`。这是“能跑”的 fallback，不保证完整 VL 版面/公式/Markdown 结构质量。
- **文档**：更新 `docs/zh/backend/ocr.md`、`docs/zh/deployment.md`、`docs/zh/backend/data-models.md`，记录 profile 决策、环境变量、各硬件档位、工程取舍和低硬件能力边界。
- **验证**：硬件 profile 单测、配置默认值测试、正式 Pipeline batch 测试、相关 pipeline 回归均通过；`ruff check` 与 `mypy` 针对改动文件通过。
- **遗留**：尚未在真实 4GB GPU 上跑峰值显存实测；Paddle worker 的 HTTP server 并发队列仍未做，当前主要通过 Pipeline batch 提升吞吐；PPT 模式仍依赖 VL 能力，低硬件强退 basic 后会牺牲版面还原质量。`tests/pipeline/test_pdf_ingest.py` 在当前环境因缺 `pypdfium2` 未能纳入回归。

## 2026-07-04 18:30 CST - OCR 显存/CPU 路线调研

- **主题**：摸排 OCR 模块显存占用与低硬件门槛可行性，目标评估 PaddleOCR-VL / DeepSeek-OCR-2 是否能从 9GB+ 降到 4GB 内，以及纯 CPU / llama.cpp / ktransformers 路线是否可作为生产方案。
- **本地代码结论**：当前 OCR 通过独立 worker/conda 环境运行，`EngineManager` 保证同一时刻只有一个 OCR 引擎占 GPU；正式 Pipeline 的 `_ocr_producer` 仍逐张 `engine.ocr()`，没有走 `engine.ocr_batch()`，所以 `OCRConfig.ocr_batch_size=4` 主要影响 bench / 直接调用，不是当前正式任务显存高的根因。
- **显存来源判断**：PaddleOCR-VL 的 ppocr-server 走 vLLM，仓库默认 `ppocr_vl_backend.yaml` 为 12GB 卡能启动而设 `enforce_eager: true` + `gpu_memory_utilization: 0.92`，会主动预留大块 KV cache；DeepSeek worker 走 BF16 vLLM，默认 `max_model_len=8192` / `max_tokens=8192` / `gpu_memory_utilization=0.75`。显存高主要来自框架预留、KV cache、视觉 token / activation、BF16 权重和完整文档解析 pipeline，而非仅参数量。
- **事实纠正**：PaddleOCR-VL-1.6 约 1.0B params；DeepSeek-OCR-2 Hugging Face 卡片显示 3B params / BF16，不是 0.9B。两者不能只按 0.9B 文本模型估算显存。
- **本机状态**：RTX 4070 SUPER 12GB 当前仅远程桌面占约 185MiB，无 ppocr-server / vLLM / OCR worker 残留；历史 9GB+ 不是脏进程导致。
- **可落地优化方向**：新增服务端低显存预设（非前端任意覆盖）更合适：DeepSeek 方向先试 `max_model_len=4096/2048`、`max_tokens=2048/1024`、`gpu_memory_utilization=0.35~0.5`、`vllm_disable_mm_preprocessor_cache=True`、`vllm_swap_space_gb=0`、`ocr_batch_size=1`、必要时降 `max_crops/base_size/crop_size`；PaddleOCR-VL 方向新增 backend YAML（低 `gpu_memory_utilization`，可评估 `kv_cache_memory_bytes`）并接受吞吐下降。4GB 内运行完整 VL pipeline 预计风险很高，需以实测为准。
- **CPU/替代引擎判断**：PaddleOCR 官方文档列出 x64 CPU 可走 PaddlePaddle 手动安装，适合作为慢速 fallback；DeepSeek 官方示例仍以 CUDA + BF16/flash-attn/vLLM 为主。llama.cpp 已支持多模态和若干预量化视觉模型，PaddleOCR-VL / DeepSeek-OCR 相关 OCR 模型仍需按特定 prompt/input 结构验证，适合作为新引擎 spike；ktransformers 当前更偏 CPU-GPU 异构 LLM/MoE 推理，未见对本项目这两类 OCR VLM 的直接生产路径，暂不应作为首选。
- **遗留**：未改默认运行配置；若要落地低显存/CPU 模式，建议先更新 `docs/zh/backend/ocr.md`/`deployment.md` 设计，再实现服务端 profile 字段或环境变量，最后用 `scripts/bench_ocr.py` 加低显存 preset 跑 PaddleOCR-VL / DeepSeek 各 1-3 张图的 init、峰值显存、单页耗时、输出质量对比。

## 2026-07-03 - README 中英双语对齐代码现状

- **主题**：README 正文最后一次内容更新停在 2026-05-26，其后 Epic A（PDF 输入）/ PPT 模式 / Epic D（多格式导出）/ Epic E（bbox 高亮·版面全览·放大镜）/ 默认鉴权 / v1.0.0 均未反映。按代码现状同步 `README.md` + `README.en.md`（双语 1:1）。
- **硬性事实纠正**：`BACKEND_HOST` 默认 `0.0.0.0`→`127.0.0.1`（start.sh 已改仅本机）、`PPOCR_MODEL` `1.5`→`1.6`、后端 API 访问地址、修一处既有失效链接 `docs/en/progress.md`（英文进度不存在，改指 `docs/zh/progress.md` 并标注 Chinese）。
- **新增章节**：「访问鉴权（Token）」——默认 fail-closed device token（落 `~/.config/docrestore/device_token`、`cat` 获取）、`DOCRESTORE_API_TOKEN` 显式 token、`DOCRESTORE_ALLOW_INSECURE` 逃生口（仅绑环回）、HTTP `Bearer`/`?token=` 与 WS `?token=` 携带方式、`GET /auth/info` 免鉴权探询、`/healthz` 免鉴权探针。
- **功能补充**：顶部加三模式表（文档/代码/PPT 互斥三选一）；PDF 逐页渲染入口；使用清单补 Tiptap 编辑器 / 重截插图 / 版面全览 / 源图放大镜；配置区补 `CodeRestoreConfig`/`PowerPointRestoreConfig`/`PdfRenderConfig`/`ContentCropConfig`/`enable_refine`；REST 示例每条补 `Authorization: Bearer $TOKEN`、加模式切换注释与 `?formats=docx,pdf,xlsx,pptx` 导出；输出说明补 `.exports/` 缓存；文档链接补中文功能专题。
- **自检**：README 内所有 `docs/**.md` 链接均存在（✅）、`typos` 无问题、鉴权小节标题↔锚点一致；`run_e2e.py --ocr-model paddle-ocr/ppocr-v4` 经核为引擎标识符（模型名另由参数控，默认已 1.6）与代码一致、未改。中英行数 319/318。
- **遗留**：`docs/zh/README.md`/`docs/en/README.md`（完整文档入口）及各模块文档是否同步过时未在本次范围内核查；未提交（待用户指示）。

## 2026-07-02 - Epic E 收尾 · #89（反向联动）/ #91（行级 bbox）不做（no plan）

- **主题**：用户决策 Epic E 收尾于 **E1–E8 块级方案**，剩余两个 phase-2 子任务 **#89（反向联动）、#91（行级 bbox 精度）均不做（no plan）**，回退相关代码与文档改动。设计真相源 `docs/zh/cursor-bbox-highlight.md` **新增 §18** 记录决策与理由。
- **#89 反向联动**：曾实现并 `--no-ff` 合入 dev（点原图版面块 → 反查定位 markdown 正文块 + 橙色 flash，`reverseBlockLocate.ts` 复用 `blockMatch` 对称反查）。**无技术阻塞，纯范围收窄**。按决策 `git reset --hard` 回退 dev 到 E8 合并点 `9868c5e`，删除 `feature/s-e89-reverse-linkage` 分支（commit `a263092`/`cb7706c` 仍在 reflog，可恢复）。
- **#91 行级 bbox**：仅有一次「调研 + 2 spike（未写生产代码）」的文档提交（`8ddbca0`），一并回退。结论：三条候选路（VL 免费出行框 / 纯 CV 投影切行 / 块裁剪重跑 basic）逐一不划算，**根本拦路虎=文档模式无「光标行↔源图行」可对齐信号**（VL `LayoutBlock.text` 零 `\n`、编辑器是 LLM 精修重排文字）；issue 本身即警告「切行不准会比块级更差」。完整论证已落 §18.2。
- **附带隐患**：#91 调研查清一处**块级也存在、非 #91 引入**的隐患（resume 缓存命中不重建 `layout_regions`，部分 resume 可能用残缺 `.layout.json` 覆盖首跑完整 sidecar）——已记入 `known-issues.md` 另行跟踪。
- **GitHub**：子 issue **#89、#91 关闭为 not planned**；父 issue #74 据此收口（Epic E 块级方案 E1–E8 已闭环）。
- **门禁**：代码回退到已绿的 E8 合并点 `9868c5e`（原 EXIT=0 / pytest 1661 / vitest 281），本次仅文档改动。

## 2026-07-02 - Epic E · E8 版面全览叠加层（#92，仿 mineru.net 彩色版面图）

- **主题**：Epic E 正向高亮（E1–E6）已全部落地后，实现 #92「版面全览」——源图叠**整页全部**版面块的彩色分类框（按 `label` 着色）+ 阅读序角标，可开关，达 mineru.net 版面图效果。设计真相源 `docs/zh/cursor-bbox-highlight.md` §17。
- **关键洞察 + 决策 D1**：叠加层所需数据 `.layout.json`（含 PPT 回退 `.ppt_layout.json`）已全含（bbox/label/image_size），唯一「新」信息是阅读序 `index`。而 `index` = blocks **列表位置**，从 OCR `layout_regions`（有序）→ sidecar → API → zod → 前端**全程保序**。**偏离 issue 原文（用户拍板）**：不落 sidecar，改由 API 层 `get_task_layout` 两路（doc `enumerate(page.blocks)`、ppt 回退 `enumerate(page.regions)`）派生 → **doc 模式现有任务零重跑**，不动 sidecar/pipeline，无向后兼容分支；payload 仍显式带 `index` 字段（前端用 `block.index`，比裸数组下标稳）。
- **后端**（仅 2 文件）：`schemas.LayoutBlockPayload` 加 `index: int`；`routes.get_task_layout` 两路 `enumerate` 派生。`test_layout_endpoint.py` doc + ppt 两路断言 `index` 从 0 递增。
- **前端**：新建 `features/task/layoutCategory.ts`（`categoryColor(label)`→分类色，标题蓝/正文绿/表格橙/图紫/公式青/页眉页脚灰/参考粉/印章金，未知落 fallback 灰；用逗号 `rgb()/rgba()` 语法避 jsdom 丢样式）+ `components/LayoutOverlay.tsx`（全块彩框 + `index+1` 角标，复用 `bboxRect` 换算）；`SourceImageList`/`SourceImagePanel` 加 `layoutPages`+`showOverlay`（按 `filename===pageKey` 逐图铺该页全览，在单块橙色高亮之下共存）；`DocCodePreview` 加「版面全览」toggle（`canHighlight && layout!==undefined` 才显示、默认关、离开高亮态复位）；i18n 三语 `sourceImages.layoutOverlay`；`App.css` 加 `.layout-overlay-box`/`.layout-overlay-badge`。
- **工程判断：刚刚好**——1 派生字段 + 1 overlay 组件 + 1 色表 + 1 toggle，全程复用地基（现有 `/layout` 端点、`bboxRect`、SourceImageList cell）；不引入稳定块 ID（全览是展示非联动）。
- **门禁**：`check_quality.sh` EXIT=0（mypy --strict / ruff / typos / tsc -b / eslint 0 error / pytest **1661** passed）+ 前端 vitest **281** passed（270→281：layoutCategory 4 + LayoutOverlay 5 + SourceImageList 全览 2）。
- **视觉**：无头 chrome 静态 harness 用**现有文档任务真实 `.layout.json`（E8 前生成、无 `index` 字段）** + 真实裁剪图（1418×1646 content_crop 处理图）复刻 overlay/CSS/色表/公式截图 —— 14 块彩框逐一精准框住（header 灰 / 标题蓝 / 正文绿 / 表格橙），阅读序角标 1..13 递增、半透明填充不遮正文。**sidecar 无 `index` 仍正确出序号，端到端实证 D1 零重跑**。
- **遗留**：无（#92 闭环）。Epic E 剩 #89（E5 反向联动）、#91（E7 行级 bbox 精度）两个 phase-2 —— **后续决策为不做（no plan），见本文件顶部 2026-07-02 收尾条目**。

## 2026-07-01 - 补跑 ultracode 审查 Sweep/Synthesize 并收口 10 处发现

- **背景**：上一批（commit `93ca8d0`）的多 agent 审查在 Sweep（补漏）/Synthesize（合并去重）两步撞会话额度中断，覆盖对 finder 未触达文件不完整。本次重跑该缺失段（含针对性指令：系统覆盖 finder 漏掉的边界/测试/i18n 文件 + 复审 `93ca8d0` 自身是否引入回归）。10 finder → 23 候选 → 逐点对抗式 verify → 保留 12 条、驳回 4 条。**关键结论：多数确证缺陷是 `93ca8d0` 自己引入的回归**——正是这段补漏审查的价值所在。
- **确证并修复（CONFIRMED）**：
  - **放大预览裂图**：`SourceImageList` lightbox onClick 改传原图 `src`（原传 `displaySrc` 处理图 URL，404 回退只改 `<img>.src` 不改闭包 → 点开全屏裂图；全屏无 bbox 叠框本就该用原图）。
  - **i18n 插值被 `$` 吃字**：`t()` 用 `String.prototype.replaceAll(pattern, 字符串)` 会把值里 `$&`/`$'`/`` $` ``/`$<name>` 当替换模式解释（OCR 文件名含 `$` 序列时降级警告文案 garble）。抽 `config.interpolate` 改**函数式替换**（按字面插入）一处根治全项目 `t()` 插值 + 补 `tests/i18n/interpolate.test.ts` 锁定。
  - **log_redaction「零分配快路径」写反**：`"token=" in item or "token=" in item.lower()` 对无 token 的公共日志行第一个 `in` 恒 False → 仍走 `.lower()`、还多一次 `in`（脱敏仍正确、但注释误导且略慢）。退回 `"token=" in item.lower()`。<!-- pragma: allowlist secret -->
  - **`/auth/info` 给 `unknown` 来源发错 token 路径**：`unknown`（注入式，token 非取自设备文件）不再回传 `token_file`（原前端引导 `cat` 到空/过期文件）。
- **安全 + 正确性修复（PLAUSIBLE）**：
  - **`/auth/info` 免鉴权泄露 device_token 绝对路径**（含 OS 用户名/home 布局）：新增 `_is_loopback_client`，**仅来源确为 device_file 且请求来自本机回环**才回传路径；远程/LAN 客户端拿 `None`（token 本由部署者带外下发）。补 2 个测试（远程客户端 + unknown 来源均 → None）。
  - **pdf 逐页 except 顺带吞编程 bug**：`RecursionError`/`NotImplementedError` 是 `RuntimeError` 子类，先 `isinstance` 判定上抛再吞坏页，名实相符。
  - **frozen dataclass + 可变 dict 的 hash 陷阱**：`PipelineWarning` 显式 `__hash__`（`(code, sorted items)`），避免默认 hash 触碰 `params` dict 令 `set()`/dict key 当场 `TypeError`。
  - **路径穿越守卫第三份拷贝漂移**：`_find_processed_image` 改调 `_resolve_doc_dir_target` 单点守卫，`get_processed_image` 去掉重复内联 doc_dir 校验（非法 doc_dir 由 400 改 404，与 `/layout`、`/code-layout` 同口径；`name` → 400 守卫保留，受测试固定）。
  - **两处悬停热路径推测性优化**：`codeLineMagnifier.pageXExtent`（WeakMap 按 fileIndex 缓存 per-page x 并集）+ `blockMatch.normalizedCandidate`（WeakMap 缓存候选块归一化）——均按对象弱引用缓存、GC 自动释放、行为不变。
- **决策**：⑧ 采「loopback 门控」（用户拍板，优于移除/接受）；清理 ⑨（两套 404 回退 hook 强抽公共件）判过度工程**跳过**，仅做 ⑩⑪ 性能（用户拍板）。
- **门禁**：`check_quality.sh` EXIT=0（mypy --strict 93 文件 / ruff / typos / tsc -b / eslint 0 error / pytest **1661** passed）+ 前端 vitest **270** passed。
- **遗留**：无（补漏批次闭环）。分支 `bugfix/ultracode-review-fixes`（本批未 push）。

## 2026-07-01 - 收口 ultracode 代码审查发现的多处缺陷

- **主题**：对 `main...HEAD`（101 文件）跑 workflow 版多 agent 代码审查（xhigh），合并去重后逐条修复所有通过验证的发现（1 条 style 被判 refuted 不改）。分支 `bugfix/ultracode-review-fixes`，commit `93ca8d0`。
- **正确性缺陷**：
  - **docx 导出静默损坏**：`docx.py` 第二趟 pandoc 补 `-t docx`。原实现靠扩展名推断，`export_to_cache` 传 `.docx.tmp` 原子写临时路径时 pandoc 判成 HTML、exit 0 不报错，下游把 HTML 冒充 `.docx`（Word 打不开）。
  - **code layout 放大镜端到端断头 + 裁剪坐标错位**：`CodeFileLayoutPayload` 补 `line_map`（#5 精修行映射本已算好却被 API drop）+ `CodeLayoutPayload` 补 `processed`（代码模式现支持手动裁剪，行 bbox 落裁剪图坐标系）；路由复用文档侧 `_has_processed_files`，前端 `CodeSourceMagnifier` processed 时改显处理图（404 回退原图，回退态绑 preferredSrc 免 stale）。
  - **PDF 单页隔离退化**：`pdf.py` 逐页 except 加宽 `RuntimeError`（pdfium 绑定层对坏页抛的非 PdfiumError 通用异常不再冲出丢整份 PDF）；`AttributeError`/`MemoryError` 仍上抛。
  - **前端小修**：DocCodePreview 警告 key 带 index（重复警告不折叠）；SourceImageList/CodeSourceMagnifier `<img>` key 绑 displaySrc，处理图 404 回退不再 stale 致裂图。
- **后端降级警告 i18n 重构（#96 收尾）**：硬编码中文 warning 改结构化 `PipelineWarning(code, params)`，前端 `taskDetail.warnings.*` 三语本地化；DB 向后兼容旧任务裸中文串（`legacy` 包裹不丢失，`legacy: "{text}"` 模板统一走 t()）。贯穿 models/pipeline/database/task_manager/schemas/routes + 前端 schema/DocCodePreview/三语 locale + 测试。
- **token 上手引导**：`/auth/info` 增 `token_file` 回传真实设备令牌路径（遵循 XDG/平台约定，仅路径无值），取代前端硬编码 `~/.config/docrestore/device_token`（设 XDG 或 macOS/Windows 会指错文件）。
- **复用/效率**：抽 `output/sidecar_common.py`（`as_int_pair/quad` + JSON 读写）三 sidecar 去重；`routes._resolve_doc_dir_target` 路径穿越守卫单点化；`client.ts fetchOptionalLayout`；前端 `bboxRect.ts`；schemas 复用 `auth.TokenSource`；`_write_doc_layout_sidecar` PII 脱敏电池整体 offload 线程（不再阻塞事件循环）；log_redaction 零分配快路径。
- **规范**：清理测试/文档中硬编码 `DSC*` 数据集标识（仅本 PR 新增处，历史日志不动）。
- **门禁**：`check_quality.sh` EXIT=0（mypy --strict / ruff / typos / tsc / eslint / pytest 1659 passed）+ 前端 vitest 262 passed。
- **遗留**：docx `-t docx` 修复无单测（需 pandoc，靠审查 verify agent 复现佐证）；审查的 Sweep/Synthesize 两步因会话额度中断，未覆盖 finder 未触达文件（覆盖不完整）。

## 2026-06-30 - 收口访问日志明文 token 泄露 + 前端缺 token 引导

- **主题**：用户反馈两点——① 后端访问日志出现 `?token=<明文>` 明文 token（`<img>`/`<a>`/WS 走 query param 鉴权，uvicorn 默认 access formatter 原样打印请求行）；② 自部署用户不清楚缺 token 时去哪获取、怎么填。
- **完成**（分支 `bugfix/token-leak-and-onboarding`）：
  - **日志脱敏**：新增 `api/log_redaction.py`（`AccessLogTokenRedactor` 挂 `uvicorn.access` **+ `uvicorn.error`**，遍历 record.args 所有字符串项把请求行 query string 里的 token/api_token/access_token 值替换成 `<redacted>`），`create_app` 幂等安装。鉴权链路零改动。**对抗式审计抓出 HIGH 漏点**：WS 握手日志走 `uvicorn.error`、URL 在 args[1]（非 access 的 args[2]），最初只挂 access 会漏脱——改为遍历 args + 双 logger 修复，并补 `AccessFormatter` 集成测试锁定契约。
  - **缺 token 引导**：免鉴权 `GET /auth/info` 返回 `{auth_required, token_source}`（**不含 token 值**）；`auth.py` 记 token 来源 + getter + device_file 启动日志补「`cat <路径>` 获取」操作指引。前端 `useAuthStatus` 派生 `needsToken`、`MissingTokenBanner` 顶部横幅、`TokenSettings` 按来源定制「如何获取 Token」步骤、`errors.api.unauthorized` 文案可操作化；三语 i18n 同步。
  - **测试**：后端 `test_log_redaction.py` + `test_auth.py` 扩（source 解析 + `/auth/info` 免鉴权可读不含 token 值）；前端 `MissingTokenBanner`/`TokenSettings`/`useAuthStatus`/`getAuthInfo`。门禁 EXIT=0（后端 1657 passed / 前端 typecheck+lint 0 error）。
  - **文档**：`known-issues.md` 新增专段（根因/修复/红线/测试）。
- **红线**：`/auth/info` 与日志只暴露 token 来源/路径、绝不暴露 token 值；横幅仅在服务明确要求 token 且本地无 token 时弹（insecure / 拉取失败不弹，避免误报）。
- **遗留**：无。

## 2026-06-30 - 修复 #95 PII 含撇号/连字符西文人名漏脱出云

- **主题**：错误处理审计遗留的 PII 召回缺陷——`_looks_like_name` 把含撇号的西文人名（`O'Brien`/`d'Angelo`）整条丢弃 → 不脱敏直接出云。
- **根因**：词表净化用的 `_MARKUP_CHARS` 含半角撇号 `'`/双引号 `"`，把"人名内合法标点"误当"markup 结构字符"。spaCy NER 正向判定的含撇号人名进 lexicon 后被这道闸否决整条放走（§A `split_protected` 落地后本可由词边界安全替换）。
- **完成**：
  - `redactor.py` 收窄 `_MARKUP_CHARS`（剔除 `'` `"`，保留真结构字符）；含撇号/连字符人名进 `_sub_in_free` 词边界精确替换。
  - `tests/privacy/test_redactor.py` 补 #95 召回/精度测试：放行 `O'Brien`/`d'Angelo`/`Jean-Paul`/`Smith & Co`；回归断言 `;'>kcat`/`\mu`/`L)-aspartate` 仍丢弃、缩写词不被误替；端到端 `apply_lexicon` 断言出云文本被脱敏。privacy 115 passed。
  - 文档：`pii-entity-overredaction-fix.md` §3-B2 收窄说明；`known-issues.md` 标 #95 已修 + 独立解决段。
- **遗留**：无（#95 闭环）。分支 `bugfix/pii-apostrophe-name-95`。

## 2026-06-30 - 修复 #96 VL 退本地 / PDF 缺页 降级透到任务侧

主题：用户指派"继续推进 #96"——两处降级（VL 缺 server python 退本地、PDF 部分缺页）已记 warning
但只在服务端日志，用户侧不可见。

设计（先调查 workflow 映射现有管线 → 出方案经用户确认两项推荐：全部 warning 都显示 + VL 双通道）：
复用本就存在但端到端断头的 `PipelineResult.warnings` 通道 + 前端已轮询的 `/ocr/status`，不改"降级不失败"。

完成（分支 `bugfix/degradation-visibility-96`）：
- **warnings 端到端**：`task_results.warnings` 列(_migrate_add_column)+ResultRow+_normalize_results 五元组
  (兼容三/四)+两 INSERT+get_results(_parse_warnings_json 防御)+task_manager 持久化/水合+
  TaskResultResponse+/result·/results+前端 schema(zod default)+DocCodePreview 琥珀软横幅。
  副作用：既有静默的段截断/缺口 warning 现在也可见（不埋雷）。
- **案 1 VL 退本地**：EngineManager._degraded_reason(两 fallback 置位/起 server 顶部+shutdown 清)→
  /ocr/status degraded_reason→TaskForm 徽章提示；任务侧由生产者在本任务 ensure() 时刻**同步捕获**
  原因码(degraded_sink)→_engine_degraded_warnings(reason) 追加到 warnings（doc/ppt/code 统一）。
  **review 抓到并发缺陷**：原在结果汇总处读引擎全局 live 标志，混模式并发任务会互相污染（code 误报 /
  VL 降级被并发任务清掉漏报）→ 改 per-task 同步捕获修复。
- **案 2 PDF 缺页**：render_pdf_to_dir 返 PdfRenderResult(rendered,expected)；_expand_pdfs 回传缺页
  map(按 doc_dir)；process_tree 经 _apply_pdf_missing_warnings 注入对应成功结果。
- 红线：降级只进 warnings 不进 error（error 会翻 FAILED）。
- 测试：DB 往返/三四五元组兼容、EngineManager 两 fallback、_apply_pdf_missing_warnings+
  _engine_degraded_warnings、/ocr/status degraded_reason、PdfRenderResult；门禁后端 689 passed、前端 247 passed。
- review workflow 对抗式复核（见结论）。

遗留：UI 软横幅 / 徽章无运行 dev server 截图（环境无 dev server / 截图脚本），靠 tsc + 数据流测试验证。
环境内 pypdfium2/DeepSeek-OCR python 未配，相关用例预存失败（非本次回归）。

## 2026-06-30 - 修复 #94 代码模式 repair/audit 大病态文件不收敛卡死

主题：用户指派"解掉 #94"——代码模式 `rewrite` 任务在真实大 C++ 文件上 repair 循环不收敛、
任务卡死 12+ 分钟需手动 cancel。

根因（先跑对抗式核验 workflow 确认，推翻 issue 原假设）：**非** repair↔audit 死循环，而是
`DiagnosticCodeRepairer.repair` 的**单趟逐窗口循环窗口数无上限**——病态 OCR 大文件出几十个
失败行窗口，每窗口一次 ~30s LLM + 一次 g++ 串行跑就是十几分钟；`_CODE_REPAIR_LARGE_FILE_LINE
_THRESHOLD=400` 守卫是 syntax_dirty 之后的 elif，对大+脏文件失效。附带 4 个 code 进度 i18n 键
从未进前端、UI 显示裸键，且进度只在整文件修完才报一次。

完成（先 verify workflow 定位 → 实现 → review workflow 对抗式复核）：
- `code_repair.py`：窗口预算上限 12（取前 N 保升序，不按严重度重排以守 `_shift_range` 不变量）+
  连续无改善早停 3（从窗口 1 起计、落 patch 清零、`reject_diagnostic_worse` 同等计数）+ 超大文件
  熔断 60000 字符（`is_oversized_for_repair`，repair/audit 共用，熔断后 audit 不再发 LLM/g++）+
  audit patch 防御封顶 24；被跳过/早停/熔断范围全进 `flags`+`unresolved`（不埋雷）。
- `pipeline.py`：`repair(progress_cb=...)` 逐窗口上报（新键 `progress.codeRepairWindow`）；
  `codeLayout` 起始帧补 `current:"0"` 让一条 i18n 文案兼容两处调用。
- 前端 i18n：补齐 codeLayout/codeGroup/codeRefine/codeRender + codeRepairWindow 到 zh-CN/en/zh-TW
  （TS `TranslationKey` 强制三语对齐）。
- 测试：`TestRepairConvergenceBounds` 6 例；门禁 tests/llm 159 passed、前端 247 passed + typecheck/lint 绿。
- review 复核：0 blocker/major，1 needs_judgment（熔断只 gate repair 未 gate audit）→ 已在 audit 加
  同闸口熔断闭合。

遗留：无（#94 可关）。环境内 `pypdfium2`/DeepSeek-OCR python 未配，7 个无关用例预存失败（非本次回归）。

## 2026-06-29 - 回退 PPT 模式自动 content_crop（§14.2）

主题：用户问"任务 121528c1 的 PPT 模式怎么自动裁剪了几张图？记得 PPT 没前置裁剪"。

排查结论：**非 bug，是 2026-06-25 §14.2 有意加的功能**——用户当时拍板把文档模式的正文
自动裁剪扩到 PPT（矫正后串联）。用户记忆停在改动前。任务 121528c1（PPT+矫正）9 张图里
5 张被自动裁（`.content_crop/*_after_crop.jpg`、OCR 目录 `*_after_crop_OCR`），4 张只矫正。

决策（用户确认）：**回退**。屏摄幻灯无固定正文列、矫正后再自动裁易误伤图文版式 →
PPT 恢复为「只做透视矫正、不自动裁剪」（手动框仍可用）。

完成（分支 `bugfix/error-handling-hardening`）：
- 后端 `pipeline.py`：PPT 重新纳入 `skip_content_crop`
  （`skip = code_cfg.enable or ppt_cfg.enable or is_pdf_rendered_dir`）。
- `routes.py` `_processed_source_variants`：移除已不可能产生的链末 `_after_crop` 变体，探测序
  收敛为 `_after`（PPT 矫正）→ `_crop`（文档/手动裁剪）。
- 测试：删 `test_layout_endpoint.py::test_processed_image_prefers_chained_after_crop`（场景已不存在）；
  新增 `tests/pipeline/test_ppt_content_crop_skip.py`（PPT 不产 `.content_crop` + 文档模式同图对照证非空转）。
- 文档：`doc-content-crop.md §14`/§14.2/§14.3 标注回退；`known-issues.md` 记录。
- 门禁：相关 70 测全绿（layout/content_crop/pdf_ingest/ppt_refine/ppt_layout/process_tree/新测）。

## 2026-06-29 18:33:14 CST - 错误处理审计：掩盖问题的兜底（landmine）批量整改

主题：用户问"开发过程中是否加了很多兜底把问题掩盖住了？要优雅的错误处理不是埋雷"。
对 343 个 `except` + 32 个 `suppress` + 55 个前端 `catch` 做多 agent 审计 + 对抗式核验。

总评：**不算埋雷成性**——只有 4 个真地雷 + ~23 borderline，地雷密度对 33k LOC 很低；
项目错误处理底子不错（多有日志 / 用 `result.error`·`flags`·`quality_report` 暴露 / PII fail-closed）。
唯一成体系反模式 = **输出/渲染链路的"静默数据丢失"**（看似完整实缺、只服务端日志、不进 error、用户无感）。

完成（分支 `bugfix/error-handling-hardening`，4 组 commit）：
- **A 组（4 地雷 + 9 测试）** `9acd469`：renderer 死图引用记 warning；pdf 缺页不写完成态
  （新增 `expected_pages`，重跑重试）+ 收窄 except；llm `refine`/`final_refine` 空响应当失败回退；
  database ALTER 收窄到 `OperationalError` 判 duplicate。
- **B 组（medium 后端 + 3 测试）** `c86bfeb`：egress_gate 云端无策略记 warning（fail-open 可见）；
  engine_manager VL 退本地告警说明质量降级；task_manager 收集失败上抛触发清理 fail-safe（防误删）、
  删除失败不报成功（防幽灵任务）。
- **C 组（前端 5 处）** `3800aef`：新增 `isNotFoundError`，TaskDetail/DocCodePreview/useTaskProgress/
  useTaskRunner/SidebarTaskList 区分 404 与真错误，不再把失败伪装成正常空态/无限处理中。
- **D 组（low 16 文件）** `bb7f5e1`：~20 处静默丢弃补 warning/debug 计数 + 收窄 except；
  ocr/base & pipeline final_refine 取消透传（不吞 CancelledError）。

验证：`bash scripts/check_quality.sh` **EXIT=0**（mypy --strict / ruff / typos / 前端 tsc+eslint；
pytest 1624 passed, 45 skipped；前端 vitest 247 passed；eslint 仅 2 个既有 Fast Refresh warning）。
文档：`docs/zh/known-issues.md` 新增"错误处理 landmine 批量整改"含 6 条新代码必守原则。

遗留（已建 issue 跟踪）：**#95** redactor `_looks_like_name` 撇号人名漏脱需配 PII 召回测试再收窄过滤
（本批仅加丢弃计数）；**#96** engine_manager VL 退本地 / pdf 缺页已记 warning 但未透到任务 `result.error`/前端。

## 2026-06-26 20:47:00 CST - 536759e 之后改动全面 review

按 code-review 口径审查 `536759e52622154ad70acac8aac7ffc0c2c84963..HEAD`：范围 39 commits / 118 files / 约 1.48 万行新增，重点看 Epic A/C/D/E、PII、导出缓存、代码源图放大镜与前端高亮链路。

发现需修复问题：PII 结构保护把 markdown 链接 label 一并保护导致链接文字实体不脱敏，且 `$$...$$` display math 未完整保护；导出缓存仅以 `document.md` 为 key 且直接写目标 cache path，存在 stale export 与并发半成品 zip 风险；代码放大镜在代码精修改行数后仍按 OCR 原始行 bbox 映射，可能错行。另有既有问题被新功能继承：代码源图 stem 含点时 `sourcePage.indexOf('.')` 截断错误。

验证：`bash scripts/check_quality.sh` 通过（mypy/ruff/typos/前端 tsc+eslint；pytest 1588 passed, 45 skipped；eslint 2 个既有 Fast Refresh warning）。

## 2026-06-26 20:30:55 CST - Epic A-E issue 交付复核与收口

复核 GitHub issue 与 `dev` 提交记录：

- **Epic A**：#72/#75/#76 已关闭，PDF 输入后端+前端完整交付。
- **Epic B**：当前 GitHub issue 树中未找到独立 Epic B；本轮无可审查/关闭对象。
- **Epic C**：C1 #77 已关闭，前端公式渲染已交付。
- **Epic D**：#73 与 D1-D5 #78-#82 已关闭，docx/pdf/xlsx/pptx 导出与后续 PPT 版面定位增强已交付。
- **Epic E**：父 issue #74 仍保持打开，因为 E5 #89、E7 #91、E8 #92 仍是未完成 phase-2 范围；本次关闭已落地但未关的子 issue #83/#84/#85/#88/#90，并逐个补充提交与验证说明。

结论：A/C/D 可视为完整交付；E 的已实现子集可交付，但 Epic E 不能整体关闭。未发现需要新开 bug 的阻断问题；#93 仍开放但属于代码模式源图放大镜，不在 Epic A-E 本轮范围内。

## 2026-06-24 - Epic E（光标 ↔ 原图 bbox 高亮，#74）E1/E2/E3 全部落地

设计 `docs/zh/cursor-bbox-highlight.md`（用户已确认）。编辑器里光标所在段 → 右侧原图对应版面块
高亮成矩形。**架构反转**：不让「块→bbox 映射」穿透 dedup+精修（#83 原列「核心难点」，已证不可逆/脆弱），
改成**展示期、页级模糊匹配**——sidecar 按页存块 bbox（OCR 期数据，早于 dedup/精修），前端光标移动时
在「该页少量候选块」里模糊匹配 raw OCR 文字定位 bbox。

- **E1 后端坐标层（#83）**：新建 `output/layout_sidecar.py`（纯模块，镜像 `ppt_layout.py` round-trip，
  减熵到 `bbox+label+text`，反序列化「坏块跳过不整页失败」）；`pipeline._write_doc_layout_sidecar`
  在文档模式收尾落 `.layout.json`，文字过同一 PII 出云闸口 `redact_for_cloud`（与 document.md 同口径）；
  非 VL/无区域不落盘 fail-safe；dot 前缀天然不进下载 zip（zip 显式 allowlist）。
- **E2 API 载荷（#84）**：`LayoutPayload` + 独立懒加载端点 `GET /tasks/{id}/layout?doc_dir=`
  （doc_dir 边界守卫 `resolve`+`is_relative_to`，与 `get_task_code_file` 同口径），无 sidecar → 404；
  新增 `LAYOUT_NOT_FOUND` + 三语 i18n；前端 `LayoutPayloadSchema` + `getTaskLayout`（404→undefined 不弹错）。
- **E3 前端 overlay（#85）**：`features/task/blockMatch.ts`（§8 归一化+最长公共子串模糊匹配，阈值 0.5 退化不高亮）+
  `features/task/blockHighlight.ts`（域类型 `CursorBlock`/`SourceImageHighlight` + `computeBlockHighlight`，
  下沉 features 避免反向依赖）+ `BlockHighlightOverlay`（复用 CropEditor bbox→% 换算，分母用 payload
  `image_size` 避 decode race）+ 编辑器 `blockAtCursor`（光标顶层块 `$from.node(1).textContent` + 最近前置
  pageAnchor，debounce 80ms）→ `SourceImageList` 仅命中页叠框（`data-page` 移到 `.source-image-cell` 承载
  相对定位，scroll-sync 零回归）。**未改 `markdownSanitize.ts`**（overlay 非 markdown 渲染，纠正 #85 顾虑）。
- **本期范围**：编辑器光标驱动 / 只做正向 / 文档模式（PPT 矫正图坐标系不符显示图，前端高亮延后 phase-2）。

**证据/门禁**：后端 mypy --strict 全绿（88 文件）+ Epic E 后端 21 测（layout_sidecar 12 + doc sidecar 4 +
layout 端点 5），output+pipeline 397 回归绿；前端 203 测全绿（新增 blockMatch 10 + blockHighlight 6 +
overlay 3 + SourceImageList 3 + blockAtCursor 真实 Tiptap 3 + client 3）+ typecheck/lint 干净；
**真机静态 harness 截图**核对 overlay 落段精准、非命中页无框。**未提交**（待用户「提交」）。

## 2026-06-24 - Epic D Phase-2b 增强：positioned-pptx 区域颜色采样 + 字号估计

设计 `docs/zh/ppt-layout-export.md` §11。让 positioned-pptx 重排文字接近原屏摄图的颜色与字号
（此前固定 14pt 纯黑无背景）。设计先经 3 路对抗式 design panel 收敛算法，再实现：

- **`ocr/region_color.py`（新）**：捕获期纯函数 `sample_region_color(img_rgb, bbox)`——量化直方图
  取色（8 级 / 512 桶）+ **面积判前后景**（少数簇=文字、多数簇=背景，对暗色模式成立）+ 全套弃权
  守卫（对比 / 占比 / 尺寸）+ fail-safe。`paddle_ocr.ocr()` 经 `_attach_region_colors`（to_thread）接入。
- **数据/序列化**：`LayoutRegion` / `PptLayoutRegion` 加 `fg_color/bg_color`；`ppt_layout` to/from_dict
  容错读写（缺键 / 非法→None，**向后兼容旧无色 sidecar、不 bump version**）；`layout_region_from_ocr` 透传。
- **渲染**：`pptx._add_positioned_text` 施前景色 + **条件背景填充**（近白不填、深色 / banner 填，浅字才可见）+
  **渲染期字号** `_positioned_font_pt`（EMU 盒高 / 行数 / 行距，clamp + 宽度护栏）；表格施前景色保留 `_TABLE_PT`。
  `RGBColor` untyped 构造经 `_rgb` Any 间接屏蔽 `no-untyped-call`（全量 mypy 才暴露、per-file hook 漏）。
- **真机调优（关键）**：合成单测全过但真机 3 slide 13 区域 **12 个弃权**——根因 JPEG / 抗锯齿把底色散到
  邻桶、`frac_bg` 0.35 太严。据真机把量化 16→8 级、frac_bg 0.35→0.15 → 12/13 采到合理色（表格正确弃权）。
  复用 Phase-2b 残留 `.rectified/` + 真 sidecar bbox **免 GPU 标定**；详见 known-issues。
- **真机 E2E**：真 sidecar 注入采样色 → 导出 positioned pptx → soffice 渲染目视：暗蓝 banner 正确填深底浅字、
  正文深字浅底、2D 版面 + 字号比例忠实还原（503 / 508）。

**证据/门禁**：新增 22 测试（region_color 9 + ppt_layout 色 5 + export_pptx 色/字号 7 + sidecar 透传 1），
`bash scripts/check_quality.sh` 全绿（1527 passed）。已提交 `a772f62`（dev）。

### 跟进修复：相机白平衡偏色被原样搬进 pptx（用户报）

用户反馈：拍照白平衡偏蓝，本该白的背景被采成淡蓝、渲染填成蓝背景——**过度忠实复刻拍摄缺陷**。
修复：`region_color.estimate_white_balance` 整页估每通道增益（白点=95 百分位背景白，`gain=255/白点`，
限幅 + 暗色主题守卫），`_attach_region_colors` 估一次传 `sample_region_color`，增益只施于输出色
（守卫仍用未校正色）；渲染「视为白底」判别由「≥240」改 `_is_effectively_white`（最暗≥200 且通道极差≤30，
吸残留偏色又不误伤真彩浅色）。真机重渲染：白底还原白、仅真彩 banner 填色。详见 known-issues。
新增 6 测试（WB 2 + effectively_white 4），门禁全绿（**1533 passed, 45 skipped**）。**未提交**（待用户确认）。

## 2026-06-18 - Epic A A2（#76 前端 PDF 输入）落地 → Epic A 收口

按设计 `docs/zh/pdf-mode.md` 实现 A2 前端，分支 `feature/s-a1-pdf-render`，提交 `019f97d`：

- **新建 `frontend/src/features/task/fileKind.ts`**：纯逻辑类别判定模块
  （`fileKind` / `isPdfFilename` / `isAcceptedFilename` / `classifySelection`，导出
  `IMAGE_EXTENSIONS` / `PDF_EXTENSION` / `ALLOWED_EXTENSIONS` / `ACCEPT_ATTR`），便于单测复用。
- **`FileUploader.tsx`**：`accept` 加 `application/pdf`、白名单加 `.pdf`；选择时
  **互斥预校验**（图片与 PDF 混选→红框提示且不发起上传，对应后端 D6 闸一/闸二的客户端前置）；
  「选择图片文件」按钮文案改「选择文件」。
- **`UploadPreviewPanel.tsx`**：`.pdf` 不能 `<img>`，改渲染占位卡——`<a target=_blank>`
  PDF 角标，点击新标签页打开；图片仍走原 `<img>` + lightbox。
- **i18n 三语**：`fileUploader.fileTypeHint`（含 PDF + 互斥说明）/ 新增
  `fileUploader.mixedInputError` / `uploadPreview.pdfDocument` / `noImages` 文案泛化。
- **`App.css`**：`.upload-preview-pdf` 占位卡（4:3 同图片缩略图）+ `.upload-mixed-warning` 红框。

**证据/门禁**：新增 3 个测试文件共 14 例（`fileKind.test.ts` 10 + `FileUploader.test.tsx` 2
+ `UploadPreviewPanel.test.tsx` 2），frontend vitest 135 passed；
`check_quality.sh` EXIT=0（mypy / ruff / typos / 前端 typecheck + lint / 后端 pytest 1392 passed）。
**视觉验证**（Playwright + dev server + 真实后端 insecure 回环）：①空闲态按钮+PDF/互斥提示
②混选红框告警 ③真实上传单 PDF→预览面板 PDF 占位卡渲染正确，三张截图均已核对（验证产物已清理未入库）。

**Epic A（#72）收口**：A1 后端 + A2 前端全部落地，PDF 输入端到端打通
（上传 PDF → 摄取入口逐页渲染 → 复用 OCR→去重→精修 → 一 PDF 一文档）。
**遗留**：本分支累计 7 commit 待合 dev（届时 release PR 收口 `Fixes #72 #75 #76`）；
后续 Epic 未开工——C1 `#77`（公式渲染）/ Epic D `#73` / Epic E `#74`。

## 2026-06-18 - Epic A A1（#75 后端 PDF 输入）落地

按设计 `docs/zh/pdf-mode.md` 实现 A1 后端，分支 `feature/s-a1-pdf-render`，3 个有证据闭环：

- **A1-①**（`ab41422`）：新建 `backend/docrestore/pipeline/render/pdf.py`
  `render_pdf_to_dir`（pypdfium2 逐页渲染 RGB PNG）——幂等 sentinel `.render_done.json`
  / 坏页跳过 / 损坏 PDF 上浮 / `max_pages` 截断 / `max_long_side` 降采样 / `safe_pdf_stem`
  净化 / 零填充命名自动加宽；新增 `PdfRenderConfig`（`PipelineConfig.pdf`，仅服务端默认）；
  `pyproject.toml` 加 pypdfium2 + mypy override。单测 10 例。
- **A1-②**（`536759e`）：`process_tree` 摄取入口插 `_expand_pdfs`（单 PDF 落根命中
  `process_many` 快路 / 多 PDF 分子目录）；坏 PDF 转占位失败合入复用部分失败聚合；
  抽 `_process_subdirs` 化解 C901；content_crop 对 PDF 渲染页跳过（sentinel 判定 D8）；
  pypdfium2 改懒加载。集成测 5 例。
- **A1-③**（`332bb3d`）：上传 `.pdf` 放行 + PDF 200MB 按 ext 分流；全图片 xor 全 PDF
  互斥双闸（upload_files 闸一 + create_task `_has_mixed_input` 闸二）。测试 6 例。

**证据/门禁**：每步过 `check_quality` 等价检查；最终 mypy 78 文件 0 错 / ruff / typos /
pytest 1392 passed, 0 failed。过程坑：Pillow JPEG 懒加载（已入 known-issues）；
ruff hook 比项目 gate 严（ASYNC240/C901 项目 ignore 但 hook 拦，按本文件惯例 to_thread + 抽函数解决）。

**遗留**：~~A2（#76 前端）未开工~~ **已落地（见本文件顶部 2026-06-18 A2 条目）**。

## 2026-06-17 - Epic A（PDF 输入）设计定稿

**背景**：MinerU vs PaddleOCR-VL benchmark 结论「不引入 MinerU、维持 PaddleOCR-VL」
（见 `output/bench/quality/report.md`）后，基于现状设计 6 个 feature 并建 GitHub issue 树
（Epic A `#72` / C1 `#77` / Epic D `#73` / Epic E `#74`，14 个 issue）。本次完成 **Epic A
（PDF 输入）设计**。

**方法**：ultracode workflow 并行 7 子系统只读核查 → 综合设计 → 对抗式挑刺（9 agent）。
挑刺揪出 6 处必补欠工程，全部吸收进设计。

**设计定稿**（`docs/zh/pdf-mode.md`，用户确认 Q1–Q5）：
- 架构：**摄取入口渲染**（非上传时）、**单 PDF 落 `image_dir` 根命中 `process_many` 快路、
  多 PDF 分 `{stem}/` 子目录**；复用 `process_tree` 多文档 / `IncrementalMerger` 跨页 /
  source-images 锚点三套机制，核心流式链路一行不动。引擎 `pypdfium2`（Apache，bench 已验证）。
- 6 处必补：D2 渲染幂等（`.render_done.json` sentinel，防 resume 重渲染+缓存键漂移）/
  D4 `{stem}_page_NNNN.png` 前缀强制（防多 PDF basename 串页）/ D5 `pdf_stem` 安全净化 /
  D6 互斥双闸（`create_task` 兜底闸从零新增）/ D8 content_crop 对 PDF 默认关 / D9 长边上限。
- 确认项：content_crop 默认关 / PDF 上限 200MB / max_pages 500 截断+警告 /
  配置仅服务端默认 / zip 不打源 PDF。

**产出**：`docs/zh/pdf-mode.md`（含 PlantUML 数据流图，已编译验证 exit 0）；
`architecture.md` §6.3 + `README.md` 索引同步。

**遗留**：A1（`#75` 后端）/ A2（`#76` 前端）实现待开工；建议先闭环 A1 自包含核心
（`render/pdf.py` + `PdfRenderConfig` + 单测，Pillow 造多页 PDF fixture）再做 pipeline 接入与前端。

## 2026-06-03 - 统一 LLM 精修开关 + PPT 按页精修（替代失效的 llm_polish）+ code-review

**背景**：对 PPT 还原模式（AGE-83，S0–S6 刚合并 dev）做了一轮 max-effort code-review，
随后用户实测反馈 **PPT 模式的 `llm_polish` 无效**——`_ppt_pipeline` 只记 warning 占位、
从未真正调用精修器。用户要求：**所有模式用同一个 LLM 精修开关统一控制是否精修，
PPT 模式不再单独设功能**。

**设计决策**（用户确认）：精修默认**开**（保持文档/代码模式现状）；文档模式=分段精修
（与 OCR 并行），**PPT 模式=按页精修**（同样在出队循环内与 producer OCR 重叠）。

**改动**：
- `LLMConfig.enable_refine: bool = True`（统一开关）；删除 `PowerPointRestoreConfig.llm_polish`。
- `Pipeline._get_refiner` 单点拦截：有效 `enable_refine=False` → 返回 None，文档/代码/PPT
  既有 `if refiner is None: 跳过` 路径统一生效；`initialize` 同步加守卫。
- `_ppt_pipeline` 重构：逐页出队 → `rewrite_image_refs_to_ocr_dir` → 按页 `_refine_segment_with_cache`
  （复用文档段级精修的缓存+截断兜底）→ 单页保序组装；签名改为 `(queue, output_dir, report_fn, *, llm, total, quality)`。
- `render_ppt_document` 加可选 `bodies` 参数（按页预精修正文，None 时维持内部 rewrite）。
- API：`LLMConfigRequest.enable_refine`；删 `PowerPointRestoreConfigRequest.llm_polish`；client.ts/useTaskRunner 同步。
- 前端：删 PPT 专属润色 toggle + `pptPolish`，新增独立「LLM 精修」单一 toggle（默认开，全模式生效）→ `llm.enable_refine`；三语 i18n（`refineTitle/refineDesc` + `progress.pptPage`，删 `pptPolishLabel`）。
- 顺带修 review 发现的 PPT 重试丢配置：`retry_task`/`resume_task` 转发 `ppt=task.ppt`，`get_task_async` 补 `code=row.code`。

**验证**：`bash scripts/check_quality.sh` 全绿（mypy --strict 66 文件 0 错 / ruff / typos /
前端 tsc + eslint / pytest 998 passed, 45 skipped）。新增 `tests/pipeline/test_ppt_refine.py`
（按页精修保序 + 统一开关关闭跳过）+ `test_ppt_renderer.py` 加 bodies 用例。设计文档
`ppt-mode.md`（含 §15 变更记录 + PlantUML 重编译验证）/ `architecture.md` 同步。

**review bug 跟踪（4 个全修复，用户确认）**：① ✅ `slide_rectify.rectify()` numpy view 别名导致 height
重复乘 `(1+ratio)`、矫正图竖向拉伸 ~20%（角点取 .copy() 再外扩 + 回归测试）；② ✅ PPT 强制 VL（新增
`_ocr_config_for_ppt_mode` + `_ocr_config_for_mode` 分派器，仿代码模式强制 basic；官方文档结论：PPT 还原所需
markdown+LaTeX+裁图+阅读序只有 PaddleOCR-VL 能产，非质量对比是能力匹配，故不做 4 路 bake-off）；③ ✅
`_rectify_sync` 落盘段整体包 try/except(OSError,cv2.error) 回退原图，兑现"任何失败回退原图"契约 + 回归测试；
④ ✅ `_order_corners` 旋转四边形角点塌缩（改极角排环 + 4 角互异测试）。质量门禁全绿（pytest 1001 passed, 45 skipped）。


## 2026-06-02 - PaddleOCR-VL 1.5 → 1.6 全面升级（废弃 1.5）+ 12G 显存 OOM 修复

**背景**：PPT 还原 spike（AGE-84）选定 VL-1.6 为主引擎后，进一步对比 1.5 vs 1.6——化学结构页两者≈等价
（1.6 在视觉折行处把正文断成两段、略差），但**表格页 1.6 明显胜**：表结构 7 列正确（1.5 错乱成 8 列 +
重复 Organism 列 + 幻影 `$c$` 列），实体 ID OCR 也更准（P31116 vs P3I116）。故全面升级、废弃 1.5。

**环境**（分支 `feature/vl16-upgrade`）：`ppocr_vlm`（server）+ `ppocr_client`（client/worker）均
`pip -U paddleocr[doc-parser]` 从 3.4.0 升 **3.6.0**（vllm 0.10.2 / torch 2.8-cu128 / flash_attn 2.8.2 复用不重编）；
临时验证 env `ppocr_vlm16` 用后删除。

**代码改动**：
- commit `86717e6`：`OCRConfig.paddle_server_model_name`→1.6 + 新增 `paddle_pipeline_version="v1.6"`；
  `paddle_ocr.py` init_cmd 透传 pipeline_version；`paddle_ocr_worker.py` `PaddleOCRVL(pipeline_version=...)`；
  start.sh / run_e2e / bench / docs(zh+en) 全部 1.5→1.6。
- commit `38530e9`（OOM 修复）：paddleocr 3.6 的 VL-1.6 在 12G 卡开 CUDA graph 会 `No available memory for the
  cache blocks`。新增 `backend/docrestore/resources/ppocr_vl_backend.yaml`（`enforce_eager: true` +
  `gpu_memory_utilization: 0.92`），`OCRConfig.paddle_server_backend_config` 默认指向它，`start.sh` 透传
  `--backend_config`（`PPOCR_BACKEND_CONFIG` 可覆盖/置空——≥16G 显存换 CUDA graph 提速）。

**验证（e2e 通过）**：VL-1.6 server 带 backend_config 正常启动（不再 OOM）；文档模式
`PaddleOCRVL(pipeline_version="v1.6", vllm-server)` 从 ppocr_client 出 markdown（472 字符、内容正确）；
代码模式 basic PP-OCRv5 在 3.6 出 28 行行级结果。`tests/` 无 1.5 残留，pre-commit（mypy/ruff/typos）全过。

**架构澄清**：VL-1.6 server（ppocr_vlm vllm）**文档模式 + PPT 模式共用**；代码模式走 basic PP-OCRv5
**纯本地**（ppocr_client，不起 server）。

**遗留**：① `feature/vl16-upgrade` 分支未合并 dev（待 review/merge）；② `paddle_pipeline_version` 新字段的
docs/backend 说明待补；③ PPT 还原模式本体（S1 设计 AGE-85 起）待开工。


## 2026-05-31 - 代码模式碎片化诊断 + 跨页归类重构设计（方案 1+4，已确认待实现）

**背景**：chromium 显示子系统代码数据集（157 张 IDE 截图）跑代码模式，本应收敛成 **8 个真实源文件**，
实际产出 **16 个**，半数是从真实文件掉下来的「幽灵碎片」（`ui/g/`、`giesz.cc`、`c/gl_surface_egl.h`、
双下划线 `__gles2.h`、`gpu_mojo/media/client/linux.cc` 等）。

**诊断（已对照原图 + `text_lines.jsonl` 中间结果坐标确认）**：代码正文 OCR 没问题，崩在「从 IDE 界面壳子
（标题栏/标签/面包屑）反推文件名+路径」这条零容错元数据链——三层防线全被 OCR 噪声击穿：①面包屑「唯一真相」
本身被污染（丢点 `gles2.h`→`gles2h`、漏字符 `gl`→`g`、图标 `C`→目录 `c`、文件名碎块当多级目录）；
②标签兜底抓到灰色 preview 标签（OCR 看不到高亮、`×` active 正则脆）+ 窗口标题噪声过滤脆（`-src[`→`-sic[`）；
③`_merge_near_duplicate_filenames` 开口太窄（精确 dir 分桶 + 10% 比例硬闸把 18% 双下划线变体判成独立文件）。

**设计产出**：`docs/zh/backend/processing.md` **§3.6**（含 2 张已 `java -jar plantuml.jar` 真编译验证的活动图；
按用户要求直接写进代码模式章节，不另起 references 文档）。核心原则「行号+行内容 > 文件名」：文件名（方案 1 清洗后）
只提候选，行号重合区内容一致性裁决归属。四 Stage——S0 每页行账本完整性校验（保证源干净）→ S1 batch 文件名归一
（高置信词表 snap 碎片）→ S2 行号锚定跨页归类（重合区内容一致性三分支 + garbage 碎片跨桶救援）→ S3 共识合并 +
命名 + provenance。已拆 4 个 sub-issue（S0→S1→S2→S3）。

**用户确认的三点调整**：①阈值用经验初值、落地后多数据集调参；②line provenance **必做**（可溯源调试）；
③文档迁入 processing.md §3.6（删原 references 独立文档）。**新增「文件名/路径 run 级加权共识恢复」小节**回答用户提问
——先用行号+内容确认 run，再对 run 内全部名字观测做**路径分段投票 + 段内字符级共识**（替代现有整串投票），并把
窗口标题栏 filename 纳入票池。

**Linear issue 树**（team claude-code-team / project DocRestore）：父 **AGE-78**，子 **AGE-79 S0**（行账本校验，无依赖）/
**AGE-80 S1**（文件名归一，无依赖）/ **AGE-81 S2**（行号锚定归类，blocked-by S0+S1）/ **AGE-82 S3**（共识合并+命名+
provenance+端到端回归，blocked-by S2）。依赖已用 blocks/blocked-by 连好；各子 issue 含 API 契约 + 「无输入输出证据不得 Done」门槛。

**S0（AGE-79）已落地**（分支 `feature/s0-line-ledger`，commit 7da65f4）：新增 `processing/code_line_ledger.py`
（`build_line_ledger`：行号单调性按视觉 y / 重复行 / inferred / 回查原图 OCR 忠实性 + 回填 OCR score 作 confidence），
pipeline 逐页用该栏源 `layout.columns[idx]` 建账本、列级 flag 并入 `col.flags`（经 quality_report 暴露）。9 单测全过，
`tests/processing`+`tests/pipeline` 427 passed 无回归。AGE-79 → Done，已贴证据。

**S1（AGE-80）已落地**（commit 6028c48）：新增 `processing/code_path_reconcile.py`（`build_vocabulary` 加权词表 +
`build_canonical_map` 传递解析 + `reconcile_paths` 少数派碎片 snap，同扩展名硬约束 + stem 距离≤1 + minority 守门 +
等距 ambiguous，原值留痕 `path_candidates(source=vocab)`），pipeline 在 group 前对全 batch reconcile。**实测修了一个
误并 bug**：`snap_filename_max_distance` 2→1，否则 `x11`↔`x11xv`(差"xv"两字符的真实文件)被错并。真实 16-path 验证
精确 snap 4 个真噪声碎片、garbage/跨扩展名留 S2、x11/x11xv 不误并。12 单测过，439 passed 无回归。AGE-80 → Done。

**S2（AGE-81）实现完成待校准**（commit 5d6b9e7，状态 In Review）：`group_into_files` 签名扩展 (ledgers, config)，
新增 `_overlap_verdict`（confirm/conflict/weak/insufficient 四态）+ `_annotate_overlap_status`（仅标注零回归）+
`_cross_bucket_rescue`（garbage 碎片靠行号重合 confirm 归并，无命中标 orphan_unrescued）。pipeline 累积 ledgers 传入。
**真实端到端**（157 页中间结果离线复跑）：baseline 16（精确等于线上）→ S1 13 → S1+S2 **9**；giesz/openmax/.c 三个
garbage 碎片精确救援，第 4 个 gpu_mojo 拆名碎片与邻页重合且填补行号缺口但 OCR 噪声致一致率 0.56/0.75 落 weak 带，
按设计安全留 orphan。10 单测全过 449 passed 无回归。**校准发现**：θ_high=0.9 对真实 OCR 偏严（同文件重合落 weak），
是否放宽待用户拍板，未擅自在单数据集放宽安全阈值。

用户选「weak + 行号桥接」校准（commit 3c162b2）：跨桶救援接受 weak（多数行一致非冲突）+ orphan 填补 run 行号缺口
（结构桥接）的情形，标 cross_bucket_rescued_weak。**真实端到端 16 → 8 全达成**（gpu_mojo 拆名碎片经桥接归位）。
12 S2 单测全过，451 passed 无回归。AGE-81 → Done。S0/S1/S2 三步落地，文件碎片化问题在该数据集上根治。

**S3（AGE-82）已落地**（commit ec3cb88）：`_merge_columns_by_line_no` 改多数共识（替换 keep-first）+ `line_provenance`
（行号→胜出页，可溯源）；`recover_canonical_path` 取代整串投票做 run 级命名（uniform no-op 防腐安全 / filename 加权投票+
同长度字符共识 / dir 仅由含 dir 观测分段投票不被 dir-less 投没 / 段数并列偏好更完整路径 / 低置信标 consensus_low）；
删两个死代码 helper。

**双数据集端到端泛化验证**（直接复跑 `*_OCR/` 中间产物完整代码路径）：124772c5 **16→8**（全部正确）、e8e88280
**7→6**（零误并：BUiLD.gn/openmax_status.h/两个 250+ 页大文件各自保留；_unknown 页被正确吸收；目录前缀保住）。
baseline 精确等于线上输出，护栏在未见数据全部成立。39 新单测 + 全量 994 passed（3 个 deepseek 为预存环境失败，
非回归）。**AGE-78（父）+ S0/S1/S2/S3 全 Done，碎片化根治。**

**遗留**：①窗口标题栏 filename 纳入命名票池（低优先 follow-up，需 ide_meta_extract 增量，当前命名已正确）；
②θ 阈值多数据集进一步标定；③**已合并 dev**（merge 6d51d9e，feature 分支已推送 origin 备份），待真实任务端到端验证。
详见 memory [[code_mode_fragmentation_diagnosis]] / [[linear_workspace]]。

## 2026-05-30 - 文档减熵：全量对齐流式实现 + 删 DOC_BOUNDARY 残留

**背景**：前几轮删了批量路径死代码（DOC_BOUNDARY 簇 / strip_repeated_lines / dedup 访问器）后，
docs/ 仍大量描述**流式重构前的批量版架构**——pipeline.md §5 流程图画的是"OCR 全收齐→合并→分段→
reassemble"串行模型，§10 整章是 DOC_BOUNDARY 多文档聚类，`process_many` 还写"返回 list"。真正描述
现行实现的反而是被标"历史参考"的 streaming-pipeline.md，事实源被写反了。本轮以**当前代码为唯一真相源**
（逐符号 grep 核实存活/删除），把活文档全面对齐流式生产者/消费者架构。

**改动范围**（zh + en 各 7 文件 1:1）：
- **pipeline.md**：§3.1 签名补 `code`/`controller`、`process_many` 改返回**单个** `PipelineResult`；
  §5 流程图重写为「OCR 生产者 `_ocr_producer` ∥ 流式消费者 `_stream_process`（IncrementalMerger
  增量合并 + RateController 自适应 L* 切段 + 满 5 页异步取 PII lexicon）→ `_finalize_single_doc`
  （reassemble→gap fill→final refine→程序化去重兜底→render）」；§4 依赖表 dedup→IncrementalMerger /
  segmenter→StreamSegmentExtractor / 加 RateController；删 §10 多文档整章并重编号 §11→§10、§12→§11；
  修死测试引用 `test_process_tree_parallel.py`→`test_process_tree.py`、不存在的 `_stream_and_collect`。
- **architecture.md**：§3 数据流改流式（删 step⑧边界检测、step③去 strip_repeated_lines）；删 §5.4
  多文档边界检测、§5.5→§5.4；§6.3 删已落地的"流式 Pipeline 实施"未来项。
- **processing.md**：删 §3.2 strip_repeated_lines；§3.2 合并 IncrementalMerger(生产)+PageDeduplicator(基准)；
  §3.3 分段以 StreamSegmentExtractor 为生产路径、DocumentSegmenter 为参考；后续小节重编号。
- **llm.md / data-models.md / api.md**：删 `detect_doc_boundaries` 协议+实现+prompt 块、删 §3.11
  `DocBoundary` 模型并重编号、`extract_first_heading` 措辞改为设 `doc_title`、api 多项归因改 process_tree 子目录。
- **references/streaming-pipeline.md**：历史档不逐行改，仅顶部加 2026-05-29 dated 更正 + 对"保留给下一版"
  句加删除线，纠正已被推翻的前瞻声明。

**验证**：活文档（排除 progress/archive/streaming-pipeline 历史档）grep 12 个死符号**零残留**；
en/zh 章节重编号一致（pipeline §1-11、data-models §3.1-3.16，无悬空交叉引用）。

**遗留**：无。详见 memory [[docs_streaming_alignment]] / [[doc_boundary_removed]]。

## 2026-05-29 - 删除 DOC_BOUNDARY 文档聚合死代码 + tests 减熵审计

**背景**：审计 tests/（约 1076 用例）发现一批过时/空转/冗余测试。其中 DOC_BOUNDARY 文档聚合
那套"保留给下一版"的代码，经核实代码模式用的是独立的 `group_into_files`（页列→源文件）聚合，
从未复用 DOC_BOUNDARY；用户确认文档模式也不再用 → 保留理由被证伪，整体清除。

**删除范围**（生产零调用，调用方只在测试自我循环）：
- 后端：`models.py::DocBoundary`；`llm/prompts.py` 4 个符号（`_DOC_BOUNDARY_PATTERN` /
  `parse_doc_boundaries` / `DOC_BOUNDARY_DETECT_SYSTEM_PROMPT` / `build_doc_boundary_detect_prompt`）；
  `llm/base.py` 抽象+具体 `detect_doc_boundaries`（连带删 `import json`）；`pipeline.py` 两段死簇
  （`_split_by_doc_boundaries`/`_resolve_split_points`/`_build_sub_docs`/`_resolve_sub_output_dir`
  与 `_detect_doc_boundaries`/`_insert_doc_boundaries`，连带删失效 import `Region`/`sanitize_dirname`）。
- 测试：删 `test_doc_boundary.py`/`test_doc_split.py`/`test_boundary_gap_combo.py` 整文件 +
  `test_process_tree.py::TestProcessTreeDocTitleDir` + `test_full_chain_mocked.py::TestMultiDocFullChain`；
  手术编辑 `test_base_semaphore.py`/`test_concurrent_tasks.py`/`test_selective_rerun.py` 去掉
  `detect_doc_boundaries` 入口/mock/fake 方法。
- 前端：删 zh-CN/zh-TW/en 三处 `progress.docBoundary` key + 更新 progressPhase.ts 注释。

**保留**（活路径仍用）：`extract_first_heading` / `_HEADING_RE`（pipeline 取文档标题）、`_PAGE_MARKER_RE`。

**验证**：后端 mypy --strict + ruff 全过（mypy 仅剩 ocr torch 类型预存噪声）；前端 `npm run typecheck` 过；
pytest pipeline+llm+processing 561 passed/67 skipped、api+其余 258 passed/10 skipped；收集 1076→1054 无报错。

**遗留**：见下方"续二"。详见 memory [[test_suite_audit]] / [[doc_boundary_removed]]。

### 续：清理旧集成测试 + 空转测试（同日）

**A. 整删 6 个模块级 skip 的旧集成测试**（绑定旧串行 pipeline 接口，>1 月未改，功能已被单元测试接住）：
`test_truncation.py` / `test_warnings_e2e.py` / `test_pii_integration.py` / `test_local_provider_e2e.py` /
`test_process_tree_parallel.py` / `test_full_chain_mocked.py`。删前已 grep 确认无其它文件 import 其 helper/fixture。

**B. 删空转测试**（仅删"断言不验证行为"的，保留装配契约/解耦不变量测试）：
- `test_prompts.py`：删 2 个纯 prompt 关键词断言（`test_system_prompt_keywords` / `test_preserves_page_markers`）；
  **保留**结构/meta 位置/prefix 顺序/no-truncation 等装配契约测试（细读后确认非空转，原审计过度标记）。
- `test_pii_detect_prompt.py`：删 2 个关键词断言，保留 verbatim 透传契约（3 个）。
- `test_code_restore_config.py`：删 4 个纯 pydantic 赋值回读，保留默认值守卫 + `TestCodeModeOcrDecoupling` 解耦不变量。
- `test_router.py`：3 个 `assert not None` **强化为 isinstance**（空转→真路由覆盖），非删除。

**验证**：改动文件 35 passed；pipeline+llm+privacy 342 passed/16 skipped；全量收集 1054→1010、无 collection error。
`test_gap_fill_prompt.py` 细读后全部保留（测输入嵌入 + 条件分支 + fill_gap mock 行为，非空转）。

### 续二：preprocessor 收集报错修复 + 代码模式 e2e 重复核查（同日）

**① 修 `test_preprocessor.py` 收集报错**：`preprocessor.py:27` 模块级 `import torchvision`，缺它会让
本文件 collection error（而非 skip）。补 `pytest.importorskip("torchvision")`，与已有 `importorskip("torch")`
一致 → 缺 torchvision 时优雅 skip。

**② 代码模式 e2e"三层重复"核查 → 结论：基本不是真重复**（审计再次过度标记，同 prompt 误标）：
- `test_code_file_grouping`(单元) / `test_age8_e2e`(处理链验收) / `test_code_mode_e2e`(HTTP API 层) 是健康
  测试金字塔，各抓不同失败面，**不删**。
- `test_age8_compile_classify.py` 是 `_classify_errors`（OCR 噪声 vs sysroot 分类启发式）的专属单元测试，
  `compile_check` 只间接覆盖编排层，两者不重叠，**不删**。
- **唯一删除**：`test_age8_e2e.py`（217 行/7 用例）——fixture `tests/fixtures/age8-probe-basic` 从未提交 git、
  自始至终一次没跑过；其产物级断言已被真在跑的 `test_code_mode_e2e.py`（自包含合成 fixture）覆盖。用户确认删除。

**验证**：全量收集 1010→1003、无 collection error；全量 960 passed / 41 skipped。
**已知预存失败（与本次无关）**：`test_deepseek_engine.py` 3 个 fail——本机缺 DeepSeek vLLM worker venv，
其 skipif 只挡 torch/GPU 没挡 worker 路径未配（独立 test 卫生问题，文件本次未碰）。

## 2026-05-29 - 仓库整体减熵：归档老 progress / references 加 STATUS / .gitignore 收尾

通读 backend / frontend / docs / scripts 全量代码与文档后，对疑似 legacy 项逐条核实，多数被
误报（memory 中"已决策保留项"明确保留），实际可减熵的有限。本轮处理：

- **docs/progress.md → docs/progress.archive.md**：项目根的旧进度档案（2492 行，2026-03-14
  ~ 2026-05-11）改名归档，顶部加 banner 说明"当前事实源为 `docs/zh/progress.md`"。修
  `docs/zh/backend/performance_toolkit.md` / `docs/en/backend/performance_toolkit.md`
  指向；更新 `docs/README.md` / `docs/zh/README.md` / `docs/en/README.md` 索引（en
  README 原本的 `progress.md` 死链改为指 `../zh/progress.md` + archive）。
- **docs/zh + en/backend/references/*.md（6 份）顶部加 STATUS 标签**：明确 streaming-pipeline
  / pipeline-parallel / deepseek-ocr2 三份均为历史参考，当前以 `pipeline/` 代码 + 模块
  事实源文档为准；防止未来维护者被旧设计 dict 签名 / 参数名误导。
- **.gitignore 补 `test_images/Chromium_VDA_code`**：本机符号链接（→ `/mnt/TrueNAS_Share/
  chromium/chromium_decode/code/`），与已 ignore 的 `TMedia_source_code` 同类，git status
  不再挂残留。

**未动（核实后确认是有意保留，非 legacy）**：
- `parse_doc_boundaries` / `_split_by_doc_boundaries` / `DocBoundary` / `detect_doc_boundaries`
  —— 多文档聚类逻辑，下一版代码照片还原恢复时复用
- `tests/pipeline/test_process_tree.py`（仅末尾 `TestProcessTreeDocTitleDir` 标 skip，前
  3 个 class 仍 active）与 `tests/pipeline/test_boundary_gap_combo.py`（全 skip）——
  streaming-pipeline.md 明确"代码还原版解锁"
- `compile_*` / `_legacy_compile_status` / `legacy_compile_failure` —— 前端 CodeViewer
  仍硬依赖兼容字段
- `_legacy_analytical_l_star()` —— rate_controller 冷启动 fallback，注释明确
- `FixtureOCREngine` / 所有 `scripts/*` / 所有 i18n key / 所有 CSS class —— 引用核查全部命中
- memory `MEMORY.md` 28 索引 ↔ 28 文件完全一致，无垃圾

**未做（用户选项决议）**：`docs/en/known-issues.md` 仍未补（本轮范围限 legacy 清理，i18n
缺失另行处理）。

工程量：9 文件改动 + 1 rename，无源码改动。

## 2026-05-28 - 全量文档校齐：TextLine / 代码模式 OCR 契约 / 前端代码模式审查 / WYSIWYG 编辑器

通读项目文档与代码后对齐近期改动遗留的几处不一致：

- **zh + en `backend/data-models.md`**：新增 §3.2 `TextLine`（代码模式抽象产物，与 OCR
  provider 解耦），§3.3 `PageOCR` 补 `text_lines` 字段与生命周期"代码模式必填"说明；
  原 3.3~3.16 顺延为 3.4~3.17，无对外引用断裂。
- **en `architecture.md` §6**：补 §6.2 "OCR Contract for Code Mode" 与 §6.3
  "Current Boundaries and Future Extensions"，与 zh 同步；原 "Future Extension
  Directions" 内容并入 §6.3。
- **en `README.md` Core capabilities**：补 "Code mode" 一条，与 zh 6 条对齐。
- **en `frontend/features.md`**：补 §7 "Code Mode Review"（覆盖 files-index /
  CodeViewer / 编辑态实时诊断 / localStorage 接受记录），并把断裂的 §5.5/§6/§7 改回
  连续编号 §5~§11，结构与 zh 完全 1:1。
- **zh + en `frontend/features.md` 组件结构**：在 `TaskResult` 下补
  `MarkdownWysiwygEditor`，在 `TaskDetail` 下补 `CodeViewer`。
- **zh + en `frontend/tech-stack.md` §1 核心技术**：新增 "Markdown WYSIWYG 编辑：
  @tiptap/react 3.22 + StarterKit + extension-image/link/placeholder/table"。

工程量：zh 4 文件 + en 5 文件，无源码改动。无新增 §标号引用，文档内章节号自洽。

## 2026-05-28 - 代码模式设计文档补全（zh + en）

继前一项清理后，按"先评估、再按缺口补"补全代码模式设计文档。zh 覆盖度（命中行数）：
`pipeline.md` 0→14、`llm.md` 0→9、`data-models.md` 7→21、`processing.md` 20→保持
但补 §2 一行 + §3.6 决策由来 + 数据对象专节）；en 同步跟齐。

补充内容：
- **processing.md §2 补 code_column_ocr.py**（zh + en）：原 §2 漏列。
- **data-models.md §3.13~§3.16 新增代码模式数据对象专节**（zh + en）：`PathCandidate` /
  `IDEMeta` / `CodeLine`+`CodeColumn` / `PageColumn` / `SourceFile`，逐字段对齐
  `processing/code_file_grouping.py` / `code_assembly.py` / `ide_meta_extract.py` 真相源。
- **en/data-models.md 补两个历史 en/zh 漂移**：原 en 缺 `CodeRestoreConfig`（§4.8）和
  `CodeDiagnostic`（§4.9），`PipelineConfig` 还漏 `code` 字段；本轮整改后 en §4.8~4.10 与
  zh 完全对齐。
- **pipeline.md §11 新增"代码模式编排"**（zh + en）：覆盖 `code.enable` 入口分支 /
  OCR 强制 basic / 链路顺序 / 错误处理 / 并发与资源 / 输出兼容；§11 相关文档顺延 §12。
- **llm.md §5.6/§5.7/§5.8 新增**（zh + en）：`CodeLLMRefiner`（refine/rewrite 双模式 +
  chunk + 回退）/ `DiagnosticCodeRepairer`（窗口 + 行号重映射 B7 C2 + 行数守恒 +
  共置兄弟 B7 C13）/ `CodeConsistencyAuditor`（变行数必重诊断 B7 C3 + 接受门）。
- **en/processing.md 补缺失的 §3.5 Code Mode Processing Chain**（同步上轮决策由来由 §3.5
  顺延为 §3.6），§4 Dependencies 补 `CodeRestoreConfig` 与 `code_file_grouping.py` 两行。

工程量：zh 5 文件改动、en 4 文件改动；新增 ~330 行文档，无源码改动。门禁未跑（无 Python
源码变更，post-edit hook 不触发）。

## 2026-05-28 - 迭代垃圾清理 + AGE-71 多任务调度需求拆分

Linear：在 claude-code-team（key AGE）/ DocRestore 项目下新建 feature **AGE-71**（按硬件
资源与 LLM 响应自适应并行/队列调度），拆 6 个子任务 AGE-72~77（设计先行 AGE-77 → 调度层
AGE-72 / 探测信号 AGE-73 / 决策策略 AGE-74 / API AGE-75 / 前端 AGE-76），全部归入 DocRestore。

迭代垃圾清理：
- **AGE-8 历史设计文档合并入主线**：把代码模式布局识别的设计决策由来（v1 像素几何切分失败
  → v2 行号锚点不变量 → v3 回滚强插入/中心点归类/num_range 上限）与 1259 张/6 数据集鲁棒性
  结论（IDE 99.82%、文档误判 0%、栏数 1/2/3 自适应）凝练进 `backend/processing.md §3.6`（zh）
  与 en 对应小节；删除 `age-8-ide-code.md`/`age-8-robustness-report.md`/`age-58-code-mode-quality-plan.md`
  （zh+en 共 5 篇），清理 docs/README、zh/README、zh/backend/README 索引引用。
- **开发期一次性脚本删除（12 个）**：age8 probe/analyze/e2e/robust/validate 系列 + age50_seed_fixture
  + analyze_tables（均 0 测试/代码依赖）。保留 age8_compile_check/stub_includes（有测试+前端引用）、
  bench_*/gpu_sampler/compare_profile/run_e2e（config.py + 参考文档引用的性能工具集）、worker/setup/start。
- **磁盘中间产物清理**（均已 gitignore，约 23MB）：test_images/*_OCR、outputs/preview、output、
  data/age50-fixture-images、screenshots、.playwright-mcp(225 张)、debug_image；**保留 data/docrestore.db** 运行库与工具缓存。

遗留：
- `docs/en/backend/processing.md` 缺 §3.5 代码模式处理链路（zh 有，历史 en 同步遗漏），本轮已补"设计决策由来"
  小节但未补链路描述，属既有 en/zh 漂移，单独排期。
- `test_images/Chromium_VDA_code` 为新增 IDE 数据集，建议比照其他数据集补进 .gitignore。

## 2026-05-27 22:50 CST - 代码模式 B7+B4 多 agent 评审与缺陷修复

对 dev 相对 main 的 128 提交按阶段分段评审（B1-B7），本轮完成 B7（AGE-58 诊断/精修）
与 B4（AGE-8 代码模式核心）两段的严重项 + 中优先级修复，并清理数据集特定关键词。

完成内容：
- **CLAUDE.md 质量门禁约定**：同步 codex 的 `scripts/check_quality.sh` + `pre-commit`
  入口；`.gitignore` 解禁 CLAUDE.md、排除 `.claude/*.env`（密钥）与 `.claude/skills/`。
- **B7 修复（9 commit）**：C1 column 二次 OCR `zip(strict)` 崩溃；C7 code_context
  `read_text` 容错；C5/C6 ocr_postfix 误伤正则收紧；C13 诊断子进程进程组兜底；
  C2/C3/C4 scoped repair 行号重映射 + 行数守恒 + audit 重诊断；C11/C12 阻塞 IO 移出
  事件循环 + PUT 串行化；C8/C9 诊断失败行兜底抽取 + 纯语法工具归类；C19 实时诊断
  同目录 `#include` 解析；C23 OCR 噪声列号还原源列。
- **数据集关键词清理（1 commit，~47 文件）**：chromium/openmax/DSC* → 中性占位
  （app/core/widget、page<N> 等），测试 fixture 输入与断言成对替换；保留浏览器
  Chrome 区域术语与 package-lock.json。
- **B4 严重修复（4 commit）**：G2 code_assembly 不再静默丢栏内代码行；H1 目录兼容
  改全连接（空目录不桥接不同目录）；H3 消歧后缀全局唯一；H2 renderer 防同名覆盖 +
  非法字符清洗 + per-file try/except；H5 落实 code.enable→OCR basic 自动切换。
- **B4 中优先级修复（1 commit）**：G4 char_width 按东亚全角加权；G6 缺号检测剔除
  尾部离群行号；G7 栏归属中心点兜底；G8 行号非递减计数 + max>min；H4 breadcrumb
  重叠去重受像素重叠约束。

验证：
- 各修复均带回归用例，逐文件过 `mypy --strict` + `ruff` + `typos` + pre-commit。
- 全量 `pytest`：989 passed（数据集清理后）/ 767 passed（B4 后子集），0 fail；
  `tests/ocr` 的 3 fail+1 error 为本机缺 torchvision/DeepSeek 模型的环境问题，与本轮无关。
- **真实数据 E2E（用户跑全量 272 图 before/after 对比）**：聚合脏度指标（OCR 错/CJK
  噪声/格式/杂散数字）持平互有正负，质量报告内容一致、每文件状态一致 → 无质量下降；
  大文件 615 行差异主要是 LLM 非确定性；可确定归因的确定性改动（如 C5 `1/`→`//`）均向好。

遗留问题：
- **B1/B2/B3/B5/B6 段未评审**（性能并行/流式 v2/质量链/回归 WYSIWYG/后续修复）。
- G3（indent 基线均匀平移保留相对结构）、G5（跨页按行号拼接为合理约定）经评估非缺陷，未改。
- E2E 因 LLM 随机性无法单次严格隔离"代码效果 vs 采样噪声"；如需严格对比应设 temperature=0。
- `.gitignore` 数据目录名已中性化为 `ide_code_sample`，本地 `test_images/Chromium_VDA_code`
  目录现为未跟踪状态，需手动重命名或保留（不入库）。

## 2026-05-14 22:59:47 CST - AGE-63 路径置信度参与代码文件分组

完成内容：
- `code_file_grouping` 的 canonical filename / dir 选择改为优先使用路径置信度总和，再看频次和长度，避免低置信 OCR 变体覆盖高置信路径候选。
- 多 segment 合并时，如果存在低置信路径参与，会写入 `code.grouping.low_confidence_path_merged` 风险 flag。
- 保持 `group_into_files(PageColumn)` 入口兼容，内部开始消费 AGE-62 的 `path_confidence`，为后续更彻底的 `CodeSegment` 分组重写铺路。
- 补充分组测试，覆盖低置信 filename 变体、兼容目录合并时的高置信目录选择和低置信合并 flag。

验证：
- `python -m pytest tests/processing/test_ide_meta_extract.py tests/processing/test_code_file_grouping.py tests/output/test_code_renderer.py tests/api/test_code_mode_e2e.py tests/api/test_zip_code_mode.py -q`：通过，54 passed, 7 skipped。
- `ruff check backend/docrestore/processing/ide_meta_extract.py backend/docrestore/processing/code_file_grouping.py backend/docrestore/output/code_renderer.py tests/processing/test_ide_meta_extract.py tests/processing/test_code_file_grouping.py tests/output/test_code_renderer.py`：通过。

遗留问题：
- 本次仍保留 PageColumn 输入，尚未完全改成 `group_segments_into_files()`；同页多 column 归同路径的强约束仍沿用既有 `_enforce_one_page_one_file()`。

## 2026-05-14 22:53:13 CST - AGE-62 代码来源置信度建模

完成内容：
- 新增 `PathCandidate`，`IDEMeta` 保留 breadcrumb、tab、peer 等路径候选、原始文本、候选来源和置信度。
- `IDEMeta` 新增 `path_confidence`，保留旧的 `filename` / `path` / `language` 字段，确保现有分组逻辑兼容。
- 新增 `CodeSegment` 与 `segment_from_page_column()`，把每张图每个 column 转成可审计的最小来源单元。
- `files-index.json` 新增 `path_confidence` 与 `source_segments`，每个 segment 包含来源页、column、bbox、行号范围、选中路径、路径候选和 flags。
- 补充测试覆盖 breadcrumb/tab 候选、tab fallback、peer 补全、segment provenance 和 renderer 索引输出。

验证：
- `python -m pytest tests/processing/test_ide_meta_extract.py tests/processing/test_code_file_grouping.py tests/output/test_code_renderer.py -q`：通过，45 passed, 7 skipped。
- `python -m pytest tests/api/test_code_mode_e2e.py tests/api/test_zip_code_mode.py -q`：通过，7 passed。
- `ruff check backend/docrestore/processing/ide_meta_extract.py backend/docrestore/processing/code_file_grouping.py backend/docrestore/output/code_renderer.py tests/processing/test_ide_meta_extract.py tests/processing/test_code_file_grouping.py tests/output/test_code_renderer.py`：通过。

遗留问题：
- AGE-62 只建立 provenance 和置信度数据面；AGE-63 才会把分组逻辑切到 `CodeSegment` / `PathCandidate`。

## 2026-05-14 22:44:33 CST - AGE-61 代码模式质量报告闭环

完成内容：
- `files-index.json` 新增代码模式质量摘要：组合后的 `flags`、`source_file_flags`、`source_column_flags`、来源页/column 计数和轻量 `quality` 字段。
- 新增 `detect_code_mode_quality()`，把 `code.refine.truncated`、大 gap 折叠、缺失行号、未知文件名、meta fallback、unpaired code、路径安全降级等代码模式风险写入 `.quality_report.json`。
- `merged_pages` 仅作为规模信息保留，不单独生成质量 issue，避免把大文件多页合并误判为失败。
- 代码模式 pipeline 在渲染后接入质量检测，新任务会产出非空代码质量报告。
- 补充 renderer 和 quality report 单元测试，覆盖 flags 聚合、旧索引兼容、代码模式 issue 生成和路径安全降级。

验证：
- `python -m pytest tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py tests/api/test_zip_code_mode.py tests/api/test_code_mode_e2e.py -q`：通过，35 passed, 1 skipped。
- `ruff check backend/docrestore/output/code_renderer.py backend/docrestore/pipeline/quality_report.py backend/docrestore/pipeline/pipeline.py tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py`：通过。

遗留问题：
- AGE-61 只建立质量可观测性闭环，不改变分组、OCR 或 LLM 修复策略；后续继续 AGE-62。

## 2026-05-14 18:37:20 CST - AGE-58 实现路径拆分为子 issue

完成内容：
- 在 Linear 中将 AGE-58 拆成 9 个 child issue：AGE-61 到 AGE-69，覆盖质量报告、`CodeSegment` / `PathCandidate`、分组重写、UI 噪声与确定性清理、多语言诊断、小窗口 LLM 修复、全文件一致性 pass、二次裁剪 OCR 和可选代码库上下文。
- 为子 issue 添加父子关联到 AGE-58，并设置关键依赖关系：AGE-62 依赖 AGE-61，AGE-63/AGE-64 依赖 AGE-62，AGE-65 依赖 AGE-61/AGE-64，AGE-66 依赖 AGE-62/AGE-65，AGE-67 依赖 AGE-66，AGE-68 依赖 AGE-62/AGE-64，AGE-69 依赖 AGE-62/AGE-66。
- 在 AGE-58 留下拆分总览评论，说明主线最短闭环和增强线执行顺序。
- 更新 `docs/zh/backend/age-58-code-mode-quality-plan.md`，新增 Linear 子 issue 拆分表。

验证：
- Linear 返回的子 issue 编号与父子关联已确认。

遗留问题：
- 尚未开始实现；建议从 AGE-61 开始建立质量报告闭环。

## 2026-05-14 18:29:52 CST - AGE-58 小段后全文件一致性修复设计

完成内容：
- 补充 AGE-58 修复方案 9.1 节，明确小段修复后可以做全文件 pass，但定义为“全文件一致性审计 + 受限 patch”，不是整文件重写。
- 设计 prompt 组织原则：区分 `editable ranges` 与 `read-only excerpts`，全局上下文可包含 file outline、symbol table、imports/includes、诊断、前序局部修复摘要、重复 OCR 混淆和 unresolved 项。
- 明确大文件不发送完整代码，改用 outline、diagnostics、numbered excerpts、suspicious ranges 和 previous repairs 组织上下文。
- 要求全文件 pass 输出结构化 JSON patch，绑定原始行号范围；未列入 editable range 的问题只能返回候选范围，不能直接修改。
- 已在 Linear AGE-58 同步该补充。

验证：
- 文档级补充，无代码测试。

遗留问题：
- 后续实现需要设计 editable range 生成策略、patch 应用器和诊断恶化回退机制。

## 2026-05-14 18:26:20 CST - AGE-58 小片段关联修复设计补充

完成内容：
- 补充 AGE-58 修复方案中“小片段 LLM 修复”的关键边界：小片段不是只给 LLM 局部十几行，而是“编辑范围小、只读上下文大”。
- 新增 `CodeRepairContext` 草案，包含编辑行号范围、局部代码、所在符号、文件 outline、诊断、相关片段、路径候选和来源页。
- 明确关联修复流程：先输出修复计划和依赖判断，再生成一个或多个 scoped patch；不能因为需要上下文就退回整文件 rewrite。
- 约束证据不足的业务逻辑问题必须保留 unresolved / OCR-Q，不允许 LLM 强行猜。
- 已在 Linear AGE-58 同步该补充。

验证：
- 文档级补充，无代码测试。

遗留问题：
- 后续实现时需要决定 `CodeRepairContext` 的 parser/linter 数据来源，以及多语言 file outline 的最小可行实现。

## 2026-05-14 18:14:49 CST - AGE-58 代码模式质量修复方案

完成内容：
- 新增 `docs/zh/backend/age-58-code-mode-quality-plan.md`，把代码模式质量修复拆成质量可观测性、column segment 建模、路径候选置信度、UI 噪声过滤、确定性 OCR 清理、诊断驱动 LLM、小片段修复、二次裁剪 OCR 和可选代码库上下文。
- 明确修复主线不依赖参考源码，必须泛化到多项目、多语言；参考源码匹配只作为可插拔增强，不绑定 示例、C/C++ 或任何固定项目结构。
- 修正质量判断口径：多页归并到少量源文件对大文件是合理现象，`merged_pages` 只作为风险信号，不能单独作为失败条件。
- 更新后端文档索引，新增 AGE-58 方案入口。
- 更新已知问题，记录“代码模式质量不能只看归并文件数量”的复用经验。
- 已在 Linear AGE-58 补充修复方案文档位置、设计口径和推荐实施顺序。

验证：
- 已核对 `docs/zh/architecture.md`、`docs/zh/backend/age-8-ide-code.md`、`docs/zh/backend/age-8-robustness-report.md`、`docs/zh/known-issues.md` 和代码模式相关实现模块后撰写方案。

遗留问题：
- 尚未进入实现；推荐后续先做 Phase 0-2：代码质量报告、`CodeSegment` / `PathCandidate`、UI 噪声过滤与确定性 OCR 清理。

## 2026-05-14 17:45:38 CST - AGE-58 代码模式质量偏差排查

完成内容：
- 对比内部 IDE 代码截图数据集原始照片、`/tmp/docrestore_b5950355` OCR 中间产物与 `files/` 最终代码产物，确认最终偏差不是单一 OCR 识别率问题。
- 定位主要质量损失来源：整屏 OCR 混入 VSCode 顶栏、breadcrumb、搜索框、Loading 遮罩、底部 Terminal/Marketplace 等 UI 噪声；双栏 IDE 截图被按不稳定路径 OCR 过度归并；`files-index.json` 中多个文件带 `code.refine.truncated`，LLM 修复基本未能作用于大文件。
- 抽样确认 PP-OCR basic 对可见代码行能提供可用行级 bbox 与部分文本，但暗色主题小字号、红色语法高亮、拍摄透视和低对比会造成 `//`、下划线、大小写、引号、括号和标点的系统性错误。
- 已在 Linear AGE-58 补充排查结论与分阶段优化方案，后续应优先做版面裁剪、路径/分组置信度和编译驱动修复，而不是只切换 OCR 引擎。

验证：
- 抽样查看 `page06835.JPG`、`page06853.JPG`、`page07032.JPG` 原图，分别覆盖双栏初始页、右侧头文件 Loading 遮罩、搜索框遮挡与后段行号页。
- 抽样读取对应 `text_lines.jsonl`、`files-index.json` 和最终 `widget_decode_helper.cc`、`widget_decode_helper.h`、`BUILD.gn`、`gles2_dmabuf_to_egl_image_translator.cc` 产物进行交叉比对。

遗留问题：
- AGE-58 仍需实现代码模式质量门禁、双栏裁剪重 OCR、路径候选校正、行号连续性分组和编译/LLM 小片段修复；本次仅完成归因和方案同步。

## 2026-05-14 16:41:51 CST - 修复代码模式未切 PP-OCR basic 导致 text_lines 为空

完成内容：
- 定位失败原因：代码模式的 fail-fast 校验本身正确，问题是前端只提交 `code.enable=true`，没有把默认 PaddleOCR 任务显式切到 `paddle_pipeline="basic"`；后端默认 `vl` pipeline 不产出 `PageOCR.text_lines`，因此 272 页全部被判定为缺少行级 bbox。
- `OCRConfigRequest` 新增 `paddle_pipeline: Literal["basic", "vl"] | None`，允许请求级覆盖 PaddleOCR pipeline。
- `TaskForm` 在默认 PaddleOCR 且开启代码模式时提交 `ocr.model="paddle-ocr/ppocr-v4"` 与 `ocr.paddle_pipeline="basic"`；选择 DeepSeek 等非 PaddleOCR 引擎时不强塞 Paddle 专用字段，保留 OCR 抽象边界。
- 补充前端回归测试，锁住“勾选代码模式 → 默认 PaddleOCR 请求 basic pipeline”的行为。
- 更新已知问题文档，明确 `text_lines` 校验与前端显式 basic 请求的关系。

验证：
- `npm exec vitest -- --run tests/components/TaskForm.test.tsx`：通过，1 个测试。
- `npm run typecheck`：通过。
- `npm run lint`：通过；仅输出 ESLint 多 tsconfig 性能提示。
- `python -m pytest tests/api/test_create_task_code_mode.py -q`：通过，9 passed；pytest-asyncio 输出 loop scope deprecation warning。
- `ruff check backend/docrestore/api/schemas.py tests/api/test_create_task_code_mode.py`：通过。

遗留问题：
- “预加载引擎”接口当前只按 model/GPU 判断 ready，没有把 `paddle_pipeline` 暴露到状态响应；即使预热了 VL，任务提交 basic 后 EngineManager 仍会按 pipeline 维度切换，不影响正确性，但预热提示还不够精确。

## 2026-05-13 17:39:03 CST - AGE-57 代码模式 Review 窗口 IDE 化

完成内容：
- `CodeViewer` 从纯 `<pre>` 升级为轻量 IDE 视图：代码区显示 gutter 行号、按语言 token 着色，并根据 `compile_failing_lines` 高亮编译/语法失败行。
- 新增代码文件在线编辑入口，编辑后通过 `PUT /tasks/{task_id}/files/{file_path}` 保存回 `output_dir/files/`；后端路径校验沿用代码文件读取边界，只允许写已存在的代码产物。
- 保存成功后同步更新前端内存索引与后端 `files-index.json` 的 `line_count` / `line_no_range`，避免文件列表行数长期显示旧值。
- 抽出 `features/task/codeSyntax.ts` 维护轻量语法 token 化逻辑，覆盖 C/C++、Python、JS/TS、Shell、JSON/Markdown 等常见代码模式输出。
- 补充中英文/繁中文案，完善桌面和窄屏样式；窄屏下代码路径独占一行，避免被编辑按钮挤压断行。

验证：
- `npm exec vitest -- --run tests/components/CodeViewer.test.tsx`：通过，4 个测试。
- `npm run typecheck`：通过。
- `npm run lint`：通过；仅输出 ESLint 多 tsconfig 性能提示。
- `python -m pytest tests/api/test_code_mode_e2e.py -q`：通过，3 passed；pytest-asyncio 输出 loop scope deprecation warning。
- `ruff check backend/docrestore/api/routes.py backend/docrestore/api/schemas.py backend/docrestore/api/errors.py tests/api/test_code_mode_e2e.py`：通过。
- Vite dev server + Playwright 视觉验证：已生成 `screenshots/current.png` 和 `screenshots/current-mobile.png`；桌面与移动宽度均无横向溢出，错误行、语法着色、行号和编辑按钮显示正常。

遗留问题：
- 本次视觉验证使用注入的代码模式 DOM fixture 覆盖样式；因 FastAPI 后端未启动，Vite 首页请求 `/api/v1/tasks`、`/api/v1/gpus`、`/api/v1/ocr/status` 出现 502，这不影响代码视图样式验证。后续可增加真实已完成代码模式任务 fixture 做端到端截图。
- 轻量语法着色不是完整语言解析器，不能跨行识别块注释/多行字符串；当前定位是 Review 窗口可读性增强，复杂 IDE 语义能力仍建议后续接入成熟编辑器库。

## 2026-05-13 11:03:00 CST - 修复多文档预览路径型 page marker 同步回归

完成内容：
- 定位回归原因：共享原图列表统一把左侧源图 `data-page` 归一化为裸文件名，但 Markdown 的 `<!-- page: ... -->` 若带相对路径，右侧锚点仍使用原始路径，导致左右锚点 key 不一致。
- `injectPageAnchors()` 改为用同一套 `imageNameToPageKey()` 归一化 page marker，保证 `section/p2.jpg` 注入为 `data-page="p2.jpg"`。
- `filterImagesForDoc()` 同时支持 page marker 原文和归一化后的 page key 匹配，保留带输入子目录的多文档过滤能力。
- 补充回归测试，覆盖带相对路径的 page marker 源图过滤和 Markdown 锚点归一化。

验证：
- `npm exec vitest -- --run tests/components/DocCodePreview.test.ts tests/features/task/markdown.test.ts tests/hooks/useScrollSync.test.ts`：通过，30 个测试。
- `npm exec vitest -- --run tests/components/CodeViewer.test.tsx`：通过，2 个测试。
- `npm run typecheck`：通过。
- `npm run lint`：通过；仅输出 ESLint 多 tsconfig 性能提示。

遗留问题：
- 若同一个任务中不同输入子目录存在同名图片，且 page marker 只保留裸文件名、`doc_dir` 又无法提供输入目录线索，前端仍只能匹配到全部同名页；需要后端在 page marker 中稳定保留输入相对路径才能彻底消除歧义。

## 2026-05-12 23:18:00 CST - 抽象预览滚动与原图列表复用

完成内容：
- 新增 `SourceImageList` 共享组件，统一文档模式与代码模式的原图列表渲染、`data-page` 锚点写入和点击放大 lightbox 行为。
- 新增 `sourceImagePreview` 数据模型工具，集中维护源图文件名到 page key 的转换规则，避免两个模式各自拆文件名。
- 新增 `usePreviewScrollSync`，把预览场景固定为 `continuous` 同步策略；文档模式与代码模式都通过该 hook 接入底层 `useScrollSync`。
- `SourceImagePanel` 收敛为文档模式外壳组件，底层列表复用 `SourceImageList`；`CodeViewer` 移除内联原图列表和 lightbox 实现。

验证：
- `npm exec vitest -- --run tests/components/CodeViewer.test.tsx tests/components/DocCodePreview.test.ts tests/hooks/useScrollSync.test.ts`：通过，16 个测试。
- `npm run typecheck`：通过。
- `npm run lint`：通过；仅输出 ESLint 多 tsconfig 性能提示。
- `pytest tests/output/test_code_renderer.py -q`：通过，8 passed, 1 skipped。
- `ruff check backend/docrestore/output/code_renderer.py tests/output/test_code_renderer.py`：通过。
- `mypy --strict backend/docrestore/output/code_renderer.py tests/output/test_code_renderer.py`：通过。
- Vite dev server + FastAPI + 本地 `age50-fixture` 任务完成 Playwright 验证：文档模式源图列表存在共享锚点；代码模式代码正文与原图列表锚点一致，双向滚动同步仍生效；页面无 console error。

遗留问题：
- 当前抽象覆盖原图列表与同步策略；代码正文锚点生成仍保留在 `CodeViewer`，因为它依赖代码模式专有的 `source_page_ranges` 与文件内容行号。

## 2026-05-12 22:43:00 CST - 代码模式结果与原图同步滚动

完成内容：
- `files-index.json` 新增向后兼容的 `source_page_ranges` 字段，记录每个 `source_pages` 对应来源页的起止行号，供前端把代码位置映射回原图。
- 代码模式 `CodeViewer` 复用 `useScrollSync`：代码正文按来源页行号插入隐形 `data-page` 锚点，右侧原图使用同名锚点，实现代码与原图双向同步滚动。
- 旧代码模式任务没有 `source_page_ranges` 时，前端按 `source_pages` 顺序均分代码正文生成锚点，保留历史产物可预览性。
- 代码模式窄宽度布局改为纵向堆叠，避免三栏网格把代码栏挤到不可读，保证同步滚动区域仍可操作。
- 补充前端组件测试与后端 renderer 测试，覆盖新索引字段、代码/原图同名锚点和旧索引兼容。

验证：
- `pytest tests/output/test_code_renderer.py -q`：通过，8 passed, 1 skipped。
- `npm exec vitest -- --run tests/components/CodeViewer.test.tsx tests/hooks/useScrollSync.test.ts`：通过，12 个测试。
- `npm run typecheck`：通过。
- `npm run lint`：通过；仅输出 ESLint 多 tsconfig 性能提示。
- `ruff check backend/docrestore/output/code_renderer.py tests/output/test_code_renderer.py`：通过。
- `mypy --strict backend/docrestore/output/code_renderer.py tests/output/test_code_renderer.py`：通过。
- Vite dev server + FastAPI + 本地 `age50-fixture` 代码模式任务完成 Playwright 视觉验证；窄宽度和桌面宽度布局正常，页面无 console error。浏览器实测代码正文与原图列表均有同名 `data-page` 锚点，窄宽度下代码滚动会同步原图列表，原图滚动会同步代码位置。

遗留问题：
- `source_page_ranges` 对大 gap 折叠后的显示行映射仍是基于原始行号的近似位置；如后续需要像 IDE 一样逐行精确，可在后端索引中输出渲染后行号映射。

## 2026-05-12 14:01:38 CST - 前端预览连续滚动同步优化

完成内容：
- 将文档预览的源图/Markdown 同步滚动从顶部跳转式 `start` 对齐改为 `continuous` 连续映射。
- `useScrollSync` 新增基于视口中心的 page 区间比例映射：屏幕中间文本落在当前 page 的哪个相对位置，源图列表就滚到同 page 区间的对应位置，并保持在视口中间。
- 最后一页没有下一锚点时，使用锚点元素高度或剩余内容高度计算连续比例，避免末页同步退化为固定位置。
- 程序化滚动防递归标记改为只标记被同步侧，避免用户连续滚动源侧时后续 scroll 事件被 150ms 窗口吞掉。
- 补充 `continuous` 模式单元测试，覆盖比例映射和连续滚动源侧不被阻断。

验证：
- `npx vitest run tests/hooks/useScrollSync.test.ts`：通过，10 个测试。
- `npm run typecheck`：通过。
- `npm run lint`：通过；仅输出 ESLint 多 tsconfig 性能提示。
- Vite dev server + Playwright 截图验证首页正常渲染，控制台无 warning/error。当前没有可直接复现的已完成预览任务页面，滚动行为以 hook 单元测试覆盖。

遗留问题：
- 若后续需要更贴近真实视觉，可增加带已完成任务 fixture 的前端集成页或 e2e 测试，用真实源图高度和 Markdown 锚点验证滚动同步手感。

## 2026-05-12 18:36:14 CST - 代码模式 OCR 解耦与失败状态持久化

完成内容：
- 移除 `code.enable=true` 时 API / `PipelineConfig` 对 PaddleOCR `paddle_pipeline` 的自动改写；代码模式改为依赖 `PageOCR.text_lines` 抽象契约。
- 代码模式在未获得任何行级 OCR 输出时明确失败，提示当前 OCR 引擎缺少 `PageOCR.text_lines`，避免静默产出空源文件。
- retry / resume 新任务继承原任务 `CodeRestoreConfig`；对旧 bug 产生的无 code 快照任务，从 `files-index.json` 或 `files/` 代码产物做最小兼容推断。
- `task_results` 增加子文档级 `error` 持久化，重启后可恢复部分失败 tab 的错误状态。
- 更新架构文档与已知问题，明确代码模式的 OCR 抽象边界。

验证：
- `pytest tests/test_code_restore_config.py tests/api/test_create_task_code_mode.py tests/persistence/test_database.py tests/pipeline/test_task_manager.py tests/pipeline/test_code_mode_ocr_contract.py`：通过，64 个测试。
- `ruff check ...`（本次改动相关文件）：通过。
- `mypy --strict ...`（本次改动相关后端与测试文件）：通过。
- `bash scripts/check_quality.sh`：通过；895 passed, 73 skipped。前端 lint 仅输出 ESLint 多 tsconfig 性能提示。

遗留问题：
- 若未来引入新的 OCR 引擎，需要在对应引擎中填充 `PageOCR.text_lines` 才能用于代码模式。

## 2026-05-12 20:13:49 CST - 修复多子文档预览源图过滤

完成内容：
- 定位 `58c941046bab5159d695025d7bf9b15765534fa7` 后多子文档部分 tab 不滚动的问题：前端只按 `doc_dir/` 过滤源图，但边界检测产生的 `doc_dir` 是输出子目录名，不一定对应输入图片路径前缀。
- 新增 `features/task/sourceImages.ts`，优先从当前子文档 Markdown 的 `<!-- page: ... -->` 标记提取页文件名来匹配源图。
- 对 `section/输出标题` 这类“输入子目录 + 边界拆分输出目录”场景，逐级剥掉尾部输出目录后再匹配源图前缀。
- 保留无 page marker 时按 `doc_dir/` 前缀过滤的旧行为。
- 补充前端单元测试，覆盖扁平边界拆分、子目录内边界拆分、无页标记兼容和页标记去重。

验证：
- `npx vitest run tests/components/DocCodePreview.test.ts tests/hooks/useScrollSync.test.ts tests/features/task/markdown.test.ts`：通过，28 个测试。
- `npx vitest run`：通过，57 个测试。
- `npm run typecheck`：通过。
- `npm run lint`：通过；仅输出 ESLint 多 tsconfig 性能提示。
- Vite dev server + Playwright 首页截图完成；因后端服务未启动，控制台出现 `/api/v1/tasks`、`/api/v1/gpus`、`/api/v1/ocr/status` 的 502，不影响本次前端渲染检查。

遗留问题：
- 当前没有可直接加载的已完成多子文档任务 fixture，真实任务页的滚动手感仍建议后续用 e2e fixture 覆盖。

## 2026-05-14 23:08:19 CST - AGE-64 代码模式 OCR 后处理与 UI 噪声过滤

完成内容：
- 新增 `clean_code_ocr_text()`，在代码模式渲染前过滤 IDE/VS Code 强信号 UI 噪声行，并以空行保留原始行数。
- 保留 `correct_ocr_artifacts()` 兼容入口，扩展语言感知规则：`//` 注释前缀错识恢复、C/C++ 预处理指令大小写规范化。
- 代码模式 pipeline 接入后处理结果 flags，`files-index.json` 与 `.quality_report.json` 可追踪 UI 噪声过滤、孤立 OCR 伪字形过滤和行数保持。
- 补充多语言与安全回归测试，避免 Python 注释语义、字符串字面量和普通代码行被误过滤。

验证：
- `python -m pytest tests/processing/test_ocr_postfix.py tests/pipeline/test_quality_report.py tests/output/test_code_renderer.py tests/api/test_code_mode_e2e.py tests/api/test_zip_code_mode.py -q`：通过，78 passed, 1 skipped。
- `ruff check backend/docrestore/processing/ocr_postfix.py backend/docrestore/pipeline/pipeline.py backend/docrestore/pipeline/quality_report.py tests/processing/test_ocr_postfix.py tests/pipeline/test_quality_report.py`：通过。

遗留问题：
- 当前只做确定性强规则过滤；弱信号 UI 噪声和跨行语义修复留给 AGE-65/AGE-66 的关联与全文修复链路处理。

## 2026-05-14 23:20:50 CST - AGE-65 多语言语法诊断接入

完成内容：
- 新增 `CodeDiagnosticRunner`，支持 Python/JSON/TOML/XML/YAML 标准解析与 JS/TS/C/C++/Go/Rust 外部工具诊断；工具缺失降级为 `tool_unavailable`。
- 代码模式 pipeline 启用诊断，renderer 将新 `diagnostic` 对象和旧 `compile_status`、`compile_failing_lines` 等兼容字段写入 `files-index.json`。
- `.quality_report.json` 新增 `code_diagnostic` 阶段，记录语法失败、语义失败、工具缺失和诊断运行失败。
- 补充 fake 工具链单测，覆盖工具存在、工具缺失、语法失败行号提取、语义失败分类、索引回填与质量报告记录。

验证：
- `python -m pytest tests/processing/test_code_diagnostics.py tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py tests/api/test_code_mode_e2e.py tests/api/test_zip_code_mode.py -q`：通过，46 passed, 1 skipped。
- `ruff check backend/docrestore/processing/code_diagnostics.py backend/docrestore/output/code_renderer.py backend/docrestore/pipeline/pipeline.py backend/docrestore/pipeline/quality_report.py tests/processing/test_code_diagnostics.py tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py`：通过。

遗留问题：
- 当前诊断是单文件低成本检查，不加载项目完整依赖图；`semantic_dirty` 更多表示缺上下文或依赖，后续修复窗口应优先使用 `syntax_dirty` 行。

## 2026-05-14 23:31:22 CST - AGE-66 诊断驱动 scoped code repair

完成内容：
- 新增 `CodeRepairContext` / `DiagnosticCodeRepairer`，基于语法诊断失败行生成小编辑窗口，prompt 携带只读上下文、outline、来源页、路径候选和相关片段。
- LLM scoped repair 输出修复计划、依赖判断和 JSON patch；patch 只能落在 `edit_range` 内，越界或解析失败即回退该窗口。
- patch 应用后重新运行轻量诊断；诊断结果恶化时回退 patch，证据不足时保留 unresolved。
- 代码模式 LLM 前新增预诊断：有 `syntax_dirty` 行时走 scoped repair；大文件缺少诊断窗口时跳过整文件 LLM，避免常态 `code.refine.truncated`。
- 质量摘要与质量报告补充 `code.repair.*` 风险标记。

验证：
- `python -m pytest tests/llm/test_code_repair.py tests/llm/test_code_refine.py tests/processing/test_code_diagnostics.py tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py tests/api/test_code_mode_e2e.py -q`：通过，68 passed, 1 skipped。
- `ruff check backend/docrestore/llm/code_repair.py backend/docrestore/llm/code_refine.py backend/docrestore/llm/prompts.py backend/docrestore/processing/code_diagnostics.py backend/docrestore/output/code_renderer.py backend/docrestore/pipeline/pipeline.py backend/docrestore/pipeline/quality_report.py tests/llm/test_code_repair.py tests/llm/test_code_refine.py tests/processing/test_code_diagnostics.py tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py`：通过。

遗留问题：
- 当前 scoped repair 的相关片段选择仍是同目录启发式；更强的跨文件符号关联可在后续 issue 中基于 outline / import/include 图继续增强。

## 2026-05-15 04:05:47 CST - AGE-67 小段修复后的全文件一致性审计 pass

完成内容：
- 新增 `CodeConsistencyAuditor` 与 `CodeConsistencyAuditContext`，在 scoped repair 后读取全文件 outline、symbol table、只读摘录、诊断、未解决项与重复 OCR 混淆。
- 审计 prompt 只允许输出绑定行号的受限 JSON patches；未授权范围的问题只能返回 `candidate_ranges`。
- patch 应用前校验必须落在 `editable_ranges` 内；试图修改只读范围、解析失败或输出截断会回退。
- patch 应用后重新运行轻量诊断；诊断恶化时回退该 patch。
- pipeline 在诊断驱动 scoped repair 后追加全文件一致性审计，质量摘要与质量报告补充 `code.audit.*` 标记。

验证：
- `python -m pytest tests/llm/test_code_repair.py tests/llm/test_code_refine.py tests/processing/test_code_diagnostics.py tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py tests/api/test_code_mode_e2e.py -q`：通过，74 passed, 1 skipped。
- `ruff check backend/docrestore/llm/code_repair.py backend/docrestore/llm/prompts.py backend/docrestore/output/code_renderer.py backend/docrestore/pipeline/pipeline.py backend/docrestore/pipeline/quality_report.py tests/llm/test_code_repair.py`：通过。

遗留问题：
- 当前 repeated OCR confusion 使用字符归一启发式生成候选行；后续可结合语言 parser token 与项目符号索引降低误报。

## 2026-05-15 04:12:38 CST - AGE-68 代码 column 裁剪增强二次 OCR

完成内容：
- 新增 `code_column_ocr` 模块，基于 `IDELayout` 行号锚点和 column 行生成 per-column crop bbox。
- crop 预处理支持灰度、自适应对比度、对比度增强、锐化和 2x/3x 放大，并将 crop OCR bbox 回映射到原图坐标系。
- 代码模式 pipeline 增加可选 `secondary_column_ocr`，开启后先用整图 OCR 识别 layout，再对每个 column 裁剪增强重跑 OCR，保留 tab/sidebar/terminal 等首轮 layout provenance。
- API 请求与 `CodeRestoreConfig` 增加二次 OCR 配置项；默认关闭，避免不支持临时 crop OCR 的环境增加成本或失败。
- 补充单测覆盖裁剪边界、增强缩放、bbox 回映射和双栏 crop OCR 集成。

验证：
- `python -m pytest tests/processing/test_code_column_ocr.py tests/test_code_restore_config.py tests/api/test_create_task_code_mode.py tests/api/test_code_mode_e2e.py tests/output/test_code_renderer.py -q`：通过，36 passed, 1 skipped。
- `ruff check backend/docrestore/processing/code_column_ocr.py backend/docrestore/pipeline/config.py backend/docrestore/api/schemas.py backend/docrestore/pipeline/pipeline.py tests/processing/test_code_column_ocr.py tests/test_code_restore_config.py tests/api/test_create_task_code_mode.py`：通过。

遗留问题：
- 当前二次 OCR 默认关闭；真实数据集需要开启 `code.secondary_column_ocr=true` 后做抽样对比，确认不同 OCR 引擎对 crop 临时图的行级输出质量。

## 2026-05-15 04:21:44 CST - AGE-69 可选 CodeContextProvider

完成内容：
- 新增离线 `CodeContextProvider` Protocol 与 `LocalCodeContextProvider`，支持本地参考源码目录的 `list_files`、`search_paths`、`search_snippets`。
- 支持多语言文件发现、shebang 识别、路径 fuzzy match、片段检索，并默认跳过 `.git`、`node_modules`、build/cache 等目录。
- `CodeRestoreConfig` / API 请求增加 `context_root`，默认空字符串关闭；非法或空路径返回 None，主流程不受影响。
- pipeline 在提取 IDE meta 后追加 `reference` 来源的 `PathCandidate`，不覆盖 OCR path。
- scoped repair / consistency audit 的 `related_snippets` 接入参考源码片段，作为只读证据传入 LLM prompt。

验证：
- `python -m pytest tests/processing/test_code_context.py tests/llm/test_code_repair.py tests/test_code_restore_config.py tests/api/test_create_task_code_mode.py tests/api/test_code_mode_e2e.py -q`：通过，43 passed。
- `ruff check backend/docrestore/processing/code_context.py backend/docrestore/llm/code_repair.py backend/docrestore/pipeline/config.py backend/docrestore/api/schemas.py backend/docrestore/pipeline/pipeline.py tests/processing/test_code_context.py tests/llm/test_code_repair.py tests/test_code_restore_config.py tests/api/test_create_task_code_mode.py`：通过。

遗留问题：
- 当前 snippet 检索基于 token 命中和文件路径启发式；后续可加离线 symbol index 和 import/include 图提高召回质量。

## 2026-05-15 04:26:34 CST - AGE-58 代码模式质量改进子任务收口

完成内容：
- AGE-61 至 AGE-69 子 issue 已全部完成并在 Linear 标记 Done。
- 已提交并评论每个子 issue 的 commit URL，覆盖质量报告、来源建模、文件分组、噪声过滤、多语言诊断、scoped repair、全文一致性审计、column 二次 OCR 和可选代码库上下文。
- AGE-69 提交 `b0e87bcf0cba5e894384829e504628de079629c8`，补齐离线 `CodeContextProvider` 后，AGE-58 当前实现路径已闭环。

验证：
- AGE-69 相关测试：`python -m pytest tests/processing/test_code_context.py tests/llm/test_code_repair.py tests/test_code_restore_config.py tests/api/test_create_task_code_mode.py tests/api/test_code_mode_e2e.py -q`：通过，43 passed。
- AGE-69 相关 ruff：通过。
- AGE-69 commit hook：`mypy --strict`、`ruff`、`typos` 通过。

遗留问题：
- AGE-58 父 issue 建议进入 review/验收阶段；需要用真实代码图片任务开启 `secondary_column_ocr` 与可选 `context_root` 后跑一轮对比，确认 OCR 偏差、路径合并和 LLM 修复质量是否达到预期。

## 2026-05-19 00:17:22 CST - 代码诊断审查标注与依赖错误降级

完成内容：
- `CodeDiagnostic` 增加 `items` 结构化行级标注和 `dependency_errors`，用于前端审查波浪线与 tooltip。
- C/C++ 诊断 target 支持 `include_root`，renderer 与内存诊断会把输出根目录传给 `gcc/g++ -I`，避免生成文件间的本地 include 被误判为缺失。
- 缺失头文件类错误分类为 `dependency_dirty` / `dependency`，不再作为 `syntax_dirty` 驱动 LLM 语法修复。
- files-index 前端 schema 增加 `diagnostic` 和 `diagnostic.items`；CodeViewer 使用结构化诊断渲染红色/黄色/语义波浪线和行 tooltip。
- 用 `/tmp/docrestore_02bca34c` 的 `widget_decode_helper.cc` 验证：诊断越过本地生成头文件，停在外部 `base/compiler_specific.h`，状态为 `dependency_dirty`。

验证：
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/processing/test_code_diagnostics.py tests/output/test_code_renderer.py -q`：通过，20 passed, 1 skipped。
- `/home/lyty/work/ai/env/anaconda3/bin/ruff check backend/docrestore/processing/code_diagnostics.py backend/docrestore/output/code_renderer.py tests/processing/test_code_diagnostics.py tests/output/test_code_renderer.py`：通过。
- `npm run typecheck`：通过。
- `npm run lint`：通过。
- `npx vitest run tests/components/CodeViewer.test.tsx`：通过，5 passed。
- Playwright 打开 `http://127.0.0.1:5173/` 完成截图验证；页面自身 API 502 来自未启动后端，不影响本次静态 UI 渲染检查。

遗留问题：
- 第二轮 stub header 复诊断尚未实现；当前只把真实缺失依赖降级为审查标注。后续可在 dependency pass 后生成空 stub 继续暴露被 include 阻挡的真实语法 OCR 错误。
- GN/BUILD 文件仍缺专门诊断与文件名大小写归一，可作为下一步独立优化。

## 2026-05-19 12:28 CST - 代码模式多语法错误复诊断

完成内容：
- `CodeDiagnosticRunner` 增加恢复式复诊断：首轮语法错误后，在临时副本中屏蔽已定位错误行并重复运行解析器/工具，继续收集后续独立语法错误。
- Python/JSON/TOML 解析型诊断改为多轮收集；Python 对疑似复合语句头会同步清空缩进 suite，避免残留缩进错误遮挡后续顶层错误。
- C/C++、JS/TS、Go、Rust 等外部工具诊断在语法错误场景下复跑临时副本，合并去重后的多条 `diagnostic.items`。
- 前端 `CodeViewer` 增加多条 syntax diagnostic 回归测试，确认多处红色波浪线和 tooltip 都能渲染。
- `docs/zh/known-issues.md` 新增“代码语法诊断不能只停在首个错误”条目，沉淀本次处理策略。

验证：
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/processing/test_code_diagnostics.py -q`：通过，12 passed。
- `/home/lyty/work/ai/env/anaconda3/bin/ruff check backend/docrestore/processing/code_diagnostics.py tests/processing/test_code_diagnostics.py`：通过。
- `./node_modules/.bin/vitest run tests/components/CodeViewer.test.tsx`：通过，6 passed。
- `npm run lint`：通过。
- `npm run typecheck`：通过。
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/output/test_code_renderer.py tests/llm/test_code_repair.py -q`：通过，24 passed, 1 skipped。

遗留问题：
- 复诊断是行级恢复策略，能暴露后续独立语法错误，但对跨多行未闭合括号/字符串等强耦合错误仍可能只能保留已收集结果。

## 2026-05-19 18:27 CST - 代码编辑实时诊断与可接受标注

完成内容：
- 修正复诊断策略：C/C++ 缺失 include 这类 dependency 行也会在临时副本中屏蔽后继续检查，避免只停在第一个头文件错误。
- 新增 `POST /tasks/{task_id}/code-diagnostics`，对代码模式源文件草稿做只读实时诊断，不保存文件。
- `CodeViewer` 编辑态增加 350ms debounce 实时语法检查；诊断结果同步到行号 gutter 和诊断列表。
- 用户可按条“接受此诊断”，例如代码片段中可接受的缺失头文件；接受记录按任务、文件、行内容和诊断信息写入浏览器 localStorage，并可一键恢复。
- 保存代码文件后会把当前实时诊断回写到前端索引状态，避免保存后仍显示旧诊断。

验证：
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/processing/test_code_diagnostics.py -q`：通过，13 passed。
- `/home/lyty/work/ai/env/anaconda3/bin/ruff check backend/docrestore/processing/code_diagnostics.py backend/docrestore/api/routes.py backend/docrestore/api/schemas.py tests/processing/test_code_diagnostics.py`：通过。
- `./node_modules/.bin/vitest run tests/components/CodeViewer.test.tsx`：通过，7 passed。
- `npm run typecheck`：通过。
- `npm run lint`：通过。
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/output/test_code_renderer.py tests/llm/test_code_repair.py -q`：通过，24 passed, 1 skipped。
- Vite + Playwright 打开 `http://127.0.0.1:5173/` 并截图 `docrestore-code-diagnostics-home.png`，控制台无 error。

遗留问题：
- 编辑态红色/黄色标注当前落在 gutter 和诊断列表；原生 textarea 内部无法直接画逐行红色波浪线，若要做到完全 IDE 式内联波浪线，需要后续替换为 CodeMirror/Monaco 等编辑器组件。

## 2026-05-20 18:27 CST - OCR 中文噪声语法标注补强

完成内容：
- 复现 `/tmp/docrestore_02bca34c/files/app/core/widget/gles2_dmabuf_to_egl_image_translator.cc` 漏标：当前诊断只返回 3 个缺失 include，未到第 90 行 `if(hEglImage 二 EGL_NO_IMAGE_KHR){ 王`。
- 在工具诊断后追加不依赖编译器的 OCR 噪声词法扫描：忽略注释、块注释和字符串，只扫描代码区 CJK / 全角字符。
- 噪声扫描结果以 `syntax` / `ocr_noise_non_ascii` 合并进 `diagnostic.items`；即使编译器被 include 或语义错误短路，也能标出代码区中文/全角 OCR 噪声。
- 前端补充回归：接受 include 依赖诊断后，后续 OCR 噪声语法诊断仍保留显示。
- 真实文件验证：`gles2_dmabuf_to_egl_image_translator.cc` 现在返回 line 90、column 15、`ocr_noise_non_ascii`，消息包含 `OCR noise character '二' appears in code`。

验证：
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/processing/test_code_diagnostics.py -q`：通过，14 passed。
- `/home/lyty/work/ai/env/anaconda3/bin/ruff check backend/docrestore/processing/code_diagnostics.py tests/processing/test_code_diagnostics.py`：通过。
- `./node_modules/.bin/vitest run tests/components/CodeViewer.test.tsx`：通过，8 passed。
- `npm run typecheck`：通过。
- `npm run lint`：通过。
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/output/test_code_renderer.py tests/llm/test_code_repair.py -q`：通过，24 passed, 1 skipped。

遗留问题：
- 词法扫描目前只报每行第一个 OCR 非 ASCII 噪声字符；同一行多个噪声可通过修复第一处后再次诊断暴露。

## 2026-05-20 18:35 CST - 编译器复诊断 include stub 落地

完成内容：
- 确认上一版并未真正生成缺失头文件 stub，只是错误地把 dependency 行号当作当前 `.cc` 行去屏蔽；对 include 链路里的缺失头文件无效。
- `_collect_additional_tool_diagnostics` 改为从 `missing_include` 诊断消息提取头文件路径，在临时 `__include_stubs__` 下生成 stub header，并把该目录加入编译器 `-I`。
- C/C++ 复诊断增加临时 prelude header，提供常见 EGL/GLuint 等占位类型，减少缺依赖造成的无效阻塞。
- 复诊断现在会迭代新增缺失 include stub，同时继续收集编译器后续语法错误，再把 dependency 和 syntax items 合并去重。
- 真实文件验证：`gles2_dmabuf_to_egl_image_translator.cc` 诊断从只返回 3 个 dependency，变为包含 include dependency、编译器后续 syntax errors，以及 line 90 的 `expected unqualified-id before 'if'` 和 `ocr_noise_non_ascii`。

验证：
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/processing/test_code_diagnostics.py -q`：通过，14 passed。
- `/home/lyty/work/ai/env/anaconda3/bin/ruff check backend/docrestore/processing/code_diagnostics.py tests/processing/test_code_diagnostics.py`：通过。
- `./node_modules/.bin/vitest run tests/components/CodeViewer.test.tsx`：通过，8 passed。
- `npm run typecheck`：通过。
- `npm run lint`：通过。
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/output/test_code_renderer.py tests/llm/test_code_repair.py -q`：通过，24 passed, 1 skipped。

遗留问题：
- 生成的 stub header 只为复诊断暴露更多语法错误，不代表依赖语义真实存在；前端仍应允许用户把缺依赖标注为可接受。

## 2026-05-20 19:44 CST - CodeLLMRefiner 分块避免 token 截断

完成内容：
- 修复代码模式 `CodeLLMRefiner` 整文件 refine 容易触发 `finish_reason=length, raw_len=0` 的问题。
- `refine` 模式新增按行/字符数自动切块：超过 80 行或 3500 字符的 SourceFile 分块调用 LLM，避免输出 JSON 超出 provider token 上限。
- 每个 chunk 仍保持行数守恒；单个 chunk 截断、JSON 失败或行数变化时，只回退该 chunk，不再导致整个 SourceFile 回退原文。
- 分块结果会合并 corrections / unresolved，并按原文件行号偏移；flags 增加 `code.refine.chunked=N`、`code.refine.chunk_truncated=i` 等审计信息。
- `rewrite` 模式暂不自动分块，因为 rewrite 允许重排行，盲切会破坏语义边界。
- 已更新 `docs/zh/known-issues.md`，记录 CodeLLMRefiner 整文件截断处理策略。

验证：
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/llm/test_code_refine.py -q`：通过，21 passed。
- `/home/lyty/work/ai/env/anaconda3/bin/python -m pytest tests/llm/test_code_refine.py tests/llm/test_code_repair.py tests/output/test_code_renderer.py tests/pipeline/test_quality_report.py -q`：通过，66 passed, 1 skipped。
- `/home/lyty/work/ai/env/anaconda3/bin/ruff check backend/docrestore/llm/code_refine.py backend/docrestore/processing/code_diagnostics.py backend/docrestore/api/routes.py backend/docrestore/api/schemas.py tests/llm/test_code_refine.py tests/processing/test_code_diagnostics.py`：通过。

遗留问题：
- 当前分块按行数/字符数切，不做函数级语法边界识别；后续可用诊断窗口或轻量 parser 进一步按函数/类边界切分。

## 2026-05-22 12:36 CST - 文档事实源整理与代码模式现状同步

完成内容：
- 扫描 `docs/`、后端、前端、测试和脚本结构，确认会影响开发判断的过期点主要集中在文档入口、模块索引、代码模式 API/前端/processing 说明。
- 更新根 README、`docs/README.md` 和 `docs/zh/README.md`，明确 `docs/zh/` 当前模块文档优先，`progress.md` 是迭代流水，AGE / references 默认是历史设计记录。
- 更新系统架构和后端索引，把代码模式当前链路补齐为 `PageOCR.text_lines` → IDE 布局 → 代码栏组装 → SourceFile 分组 → LLM 精修/修复 → 轻量诊断 → `files/` / `files-index.json`。
- 更新 `processing.md`、`data-models.md`、`api.md` 和 `frontend/features.md`，补齐 `CodeRestoreConfig`、`CodeDiagnostic`、代码模式文件 API、实时诊断 API、CodeViewer 编辑态诊断与接受诊断机制。
- 修正根 README 和历史专题文档中的旧链接，为 AGE-8 / AGE-58 文档加历史状态提示，并更新 `CodeViewer.tsx` 顶部注释，避免旧描述影响代码开发。

验证：
- `rg --files docs backend frontend tests scripts .codex`：完成工程结构扫描。
- `git diff --check`：通过。
- `npm run typecheck`：通过。

遗留问题：
- 英文文档仍有较多历史 AGE / references 表述，本次只在双语总入口标明事实源优先级；后续如需要对外发布英文文档，应单独同步当前代码模式 API 和前端说明。
- AGE 历史文档未逐篇改写，保留为设计记录；开发时仍应以模块文档和代码为准。

## 2026-05-28 CST - `_split_by_compatible_dir` 回退全连接为单连接（消除 OCR dir 噪声拆桶回归）

完成内容：
- 用户对照 baseline `12d71f4c` 与回归运行 `3b556ce7` 的 `.quality_report.json`、`files-index.json`，定位 Chromium VDA 数据集文件数 7→14、warn 20→37 的回归。
- 锁定根因：`f8d16c1` 把 `code_file_grouping._split_by_compatible_dir` 的兼容判定从单连接 `any` 改为全连接 `all`，本意堵"空 dir 桥接 a/x↔b/x"边缘 case，但实际让 OCR 把面包屑 `/` 误识为 `7`、漏识、多识空段产出的同源 dir 噪声变体（如 `media7gpu7openmax/...h`、`media/gpu/openmax/-/...h`）无法再借空 dir 桥接回 canonical 主桶，被拆成 1–2 张照片的孤立小桶独立丢给 audit/repair，触发截断 + 编译失败。
- 验证机制：用 baseline `e74eab0` 与 HEAD 的 `code_file_grouping.py` 各自跑同一份 PageColumn 输入，文件数分别 10 vs 14，差 4 个 dir 噪声变体；确认 `f8d16c1` H1 是唯一回归源。
- 中间试过方案 A（在 `_merge_near_duplicate_filenames` 之前加一道 `_merge_near_duplicate_dirs` 兜底合并），但用户判定"在屎山上打补丁"不优雅，回退。
- 选择直接 revert H1：把 `any` 改回（保留 `f8d16c1` H3 `_disambiguate_duplicate_paths` 唯一后缀修复，它是独立真实问题），在 `_split_by_compatible_dir` 注释里写明取舍依据（OCR 噪声常态压倒 a/x↔b/x 理论边缘 case），删除 `test_empty_dir_does_not_bridge_different_dirs` 回归用例。
- revert 后用户重跑得到 `80d16349`：文件数 14→7、warn 37→21、audit.truncated 10→5、repair.truncated 9→5、diagnostic.syntax_dirty 12→5，全面恢复 baseline。
- 提交 `f6b06a8`，pre-commit mypy/ruff/typos 均通过。

验证：
- `python -m pytest tests/processing/test_code_file_grouping.py -q`：20 passed, 3 skipped（age8-spike fixture 已删）。
- `python -m pytest tests/processing tests/output tests/pipeline -q`：460 passed, 72 skipped。
- 用同一份 OCR 数据跑 `group_into_files` probe：文件数从 14 降回 10，4 个噪声变体（`media7gpu7openmax/...h`、`media7gpu/openmax/...h`、`media/gpu/openmax/-/...h`、`media/gpu/openmaxom/bu/...cc`）被正确并回 canonical 主桶。
- 真实 pipeline 跑 `80d16349`：files/ 树与 baseline 100% 一致，document.md 仅差 4 行（缩进微调）。

遗留问题：
- `80d16349` 中 `openmax_status.h` 出现 LLM `repair.truncated`（baseline 是 `repair.applied=1`），导致 OCR 噪声字符（如 `王`、枚举名首字母 `E` 误识为 `F`、`StatusTraits {` 误识为 `StatusTraits Y` 等）残留——属 LLM 输出长度抖动，与本次 revert 无关；可考虑独立排期 `code_repair` 的 truncated 重试或 max_tokens 自适应策略。
- baseline 也合不到的 3 个剩余 noisy 变体（`media/gpu7openmax/...h`、`media/openmax_..._accelerator.h`、`media/openmax_..._accelerator.cc`）是 `_dirs_compatible` 旧规则盲区（compact 既不等也不互为后缀且不空），不在本次回归范围；若未来要堵 a/x↔b/x 桥接，正确做法是先在 `_dirs_compatible` 内为非空 compact 加 Levenshtein ≤ 2 容忍再换全连接（方案 B），不要直接砍单连接。

## 2026-06-03 CST - PPT 还原模式 S1 设计定稿 + OpenSpec 生成（AGE-85）

> **注（2026-06-04 更新）**：项目随后弃用 OpenSpec，`openspec/` 已整体删除、PPT 设计真相源回归 `docs/zh/ppt-mode.md`。本条为历史记录，其中 OpenSpec 相关步骤（change / spec / validate）均已废止。

完成内容：
- 基于 S0 选型结论（AGE-84：VL-1.6 主引擎 + 透视矫正必需 + 化学结构裁图，剔除 MinerU/dots），产出 PPT 模式 S1 设计文档 `docs/zh/ppt-mode.md`（约 560 行，含三模式分支架构组件图 + 端到端流水线活动图，均经 PlantUML 真编译验证）。
- 架构定位：流式 Pipeline 第三消费者分支 `_ppt_pipeline`，与文档/代码模式互斥三选一，共享 `_ocr_producer` + `page_queue`。链路 S2 透视矫正(逐页前处理 hook) → S3 VL-1.6 doc_parser 识别+自动裁图 → S4 逐页保序组装合并 document.md。
- 关键决策（用户 2026-06-03 拍板 6 项）：A 不跨页去重（每页独立幻灯片）；B LLM 轻润色默认关 + 前端透出开关（按 OCR 效果决定）；C 前端 radio 三选一互斥（替代 codeMode toggle）；D 信任 VL 阅读序、留 S3 实测回退 region bbox 排序；E 页间分隔线 + page marker；F DB ppt 列同 code 列机制。
- 复用 `PageOCR`（VL markdown 入 raw_text、裁图入 Region.cropped_path）、`PipelineResult`、两阶段图片引用、前端多文档展示；净新增 `slide_rectify.py` + `ppt_renderer.py` + 1 config + 1 request schema + 1 消费者分支 + producer hook + 前端三选一 + DB migration（工程量评估「刚刚好」）。设计文档 §7 已列 17 处接入点 文件:行。
- 首次在项目引入 OpenSpec（CLI v1.2.0，`openspec init --tools claude`）：生成 change `add-ppt-restore-mode`，含 proposal/design/tasks + 4 个 capability spec（ppt-perspective-rectify / ppt-page-recognition / ppt-document-assembly / ppt-mode-integration，对应 S2–S5）。
- 同步 `docs/zh/architecture.md`（§3 数据流加 PPT 分支、§6.3 扩展边界加指针，均标注「设计中」）。

验证：
- `bash ~/.claude/skills/plantuml-in-markdown/scripts/extract_and_compile.sh docs/zh/ppt-mode.md`：2 张图 exit 0、非空 PNG。
- `openspec validate add-ppt-restore-mode --strict`：valid，退出码 0（0/32 tasks）。

遗留问题：
- OpenCV(cv2) 既未在 `pyproject.toml` 声明也未在生产 env 安装 → S2(AGE-86) 接入第一步必须补（tasks 1.1）。
- B/D 两项留实测口：VL 单页阅读序可靠性、LLM 轻润色收益均待 S3 真图实测决定。
- 下一步：S2（AGE-86）透视矫正开工（待用户确认）。

## 2026-06-03 CST - PPT 模式 S2 透视矫正落地（AGE-86）

完成内容：
- 新增 `backend/docrestore/processing/slide_rectify.py`：`detect_slide_quad`（Otsu 亮区→最大外轮廓→approxPolyDP 取4角）/ `rectify`（warpPerspective 转正视图 + 顶边上抬 20% 补暗标题栏）/ `rectify_page`（异步入口 `asyncio.to_thread`，落盘 `.rectified/` before/after，失败回退原图不中断）。
- 模块纯图像处理、不依赖 `PipelineConfig`（解耦）；pipeline 接入（`_ocr_producer` 逐页 hook）留 S5/AGE-89 tasks 4.7。
- 依赖 `opencv-python-headless` 加进 `pyproject.toml` + 装入 docrestore env（cv2 4.13.0）；cv2 加 mypy override。
- 单测 `tests/processing/test_slide_rectify.py` 8 例：合成图确定性（检测/角点排序/矫正/小亮块过滤）+ `rectify_page` 落盘与回退；断言从输入派生。

验证：
- `pytest tests/processing/test_slide_rectify.py`：8 passed。
- 真图 `test_images/PPT` **9/9 全命中**：1706×1279 屏摄 → ~1200×970 正视图，强透视拉正、标题栏完整、吊顶/观众裁掉（before/after 对照留存 `/tmp/ppt_rectify_evidence`）。
- processing 全量 284 passed 无回归。
- commit `01ad20b`（分支 `feature/ppt-restore-mode`）；AGE-86 → Done。

遗留问题：
- 矫正对当前 9 张屏摄 100% 命中；更复杂场景（下边缘被观众严重遮挡、屏幕强反光）鲁棒性待 S6 全量/更多数据验证。
- pipeline 接入 + `.rectified/` 打包排除留 S5。

## 2026-06-03 CST - PPT 模式 S3 VL doc_parser 识别验证（AGE-87）

完成内容：
- 起 PaddleOCR-VL-1.6 vllm-server（`EngineManager.ensure`，启动 ~50s），对 S2 矫正后 3 张真图跑 `doc_parser`，验证 S1 设计 §11-C/§14-D 关键假设。
- **化学结构裁图覆盖** ✓：化学骨架式/SMILES 反应路径裁成 `images/*.jpg`（HTML img 引用），不误转文字（501 页裁 2 张、503 页裁 11 张）。
- **公式 LaTeX** ✓：数据表内 kcat 单位 `$1/s$`、`$^{+}$` 转 LaTeX；数据表识别为 HTML table（Entry/Gene/Organism/kcat/EC 共 7 列，EC 号准确）。
- **阅读序可靠** ✓：标题→正文→图→表→说明顺序正确 → **决策 D 确认：信任 VL 阅读序，不引入 region bbox 排序**（§11-C/§14-D 关闭）。

验证：
- 3 张矫正图 OCR 成功：raw_text 414/269/2365 字，regions 2/1/11；产出 `{stem}_OCR/result.mmd` + `images/`。
- GPU 干净释放（server shutdown 无 vllm 孤儿残留）；证据留存 `/tmp/ppt_ocr_out`。

遗留问题：
- 2.1（PPT OCR 配置确保 vl、不走 code 强制 basic）属 S5 `ocr_effective` 分支代码，留 S5/AGE-89。
- 本次验证 3 张（化学页 + 数据表页）；全量 9 张及更多版式覆盖在 S6 E2E。

## 2026-06-03 CST - PPT 模式 S4 ppt_renderer 多页保序合并（AGE-88）

完成内容：
- 新增 `backend/docrestore/output/ppt_renderer.py::render_ppt_document`：单页按 VL 阅读序组装 → 多页按输入文件序合并单 `document.md`，**不跨页去重**（每页独立幻灯片），复用 `Renderer.render` 做图片复制/marker 处理/写盘。
- 重构 `processing/dedup.py`：抽出 module 级 public `rewrite_image_refs_to_ocr_dir`（图片引用加 `{stem}_OCR` 前缀），`PageDeduplicator._rewrite_image_refs` 委托，文档/PPT 模式共用单一真相源。
- **修 `output/renderer.py` 图片正则不支持中文/Unicode 文件名 bug**：`[A-Za-z0-9_.]+` → markdown `[^/)]+` / HTML `[^/]+`，文档模式同受益；已记 `known-issues.md`。
- LLM 轻润色（3.4）移至 S5 `_ppt_pipeline`（render 纯组装）。

验证：
- 单测 `tests/output/test_ppt_renderer.py` 5 例：保序 / 不跨页去重 / HTML img 重写+复制 / marker 磁盘去内存留 / 分隔线。
- 回归 tests/output + pipeline + processing/test_dedup **223 passed**（含 renderer 正则改动）。
- **真实端到端**（S2 矫正 → S3 VL doc_parser → S4 组装）：3 页真实 PageOCR → `document.md` 3840 bytes，保序合并（FGRFP→NeoPathTP→REME）+ 分隔线 + 5 张中文文件名裁图复制 + 数据表 HTML/LaTeX + 化学结构图引用，阅读序正确。
- commit `0fbd7f6`（分支 `feature/ppt-restore-mode`）。

遗留问题：
- LLM 轻润色在 S5 `_ppt_pipeline` 接入。
- 真实验证 3 页；全量 9 页 + 多版式 E2E 在 S6。

## 2026-06-03 CST - PPT 模式 S5 全栈接入（AGE-89）

完成内容：
- **后端**（commit `13ace55`）：`config` PowerPointRestoreConfig + PipelineConfig.ppt；`schemas` 请求 schema + CreateTaskRequest.ppt；`errors` APIErrorCode.MODE_CONFLICT；`routes` ppt_cfg 合成 + code/ppt 互斥校验；`task_manager` Task.ppt + `database` DB ppt 列 migration（同 code 列机制）；`pipeline` process_tree/process_many/_stream_pipeline 签名加 ppt + `elif ppt_cfg.enable` → `_ppt_pipeline` + `_ocr_producer` 矫正 hook（逐页 rectify_page，page.image_path 改回原图名）+ 新增 `_ppt_pipeline`（保序组装，润色占位）。
- **前端**（commit `2b12ddd`）：TaskForm codeMode toggle → mode radio 三选一（文档/代码/PPT 互斥）+ PPT 润色开关；useTaskRunner/client ppt 透传；i18n 3-locale；App.css radio 样式。
- `slide_rectify` ImageBGR 改 `cv2.typing.MatLike`（适配 opencv 4.13 自带 stub）。

验证：
- 全量 backend mypy **Success（65 files）**；后端 **613 passed** 无回归。
- 前端 `tsc -b` + eslint 通过；**playwright 视觉验证**：radio 三选一并列、选 PPT 切换描述 + 显示润色开关。

遗留：
- 4.11 下载打包排除 `.rectified/` 留 S6（点目录，影响小）。
- LLM 轻润色 `_ppt_pipeline` 占位（开启记 warning 未接入）；完整实现后续。
- 下一步 S6（AGE-90）：全量 9 图 E2E + 质量门禁 + 文档收尾。

## 2026-06-03 CST - PPT 模式 S6 全量 E2E + 质量门禁（AGE-90，父 AGE-83 闭环）

完成内容：
- 完整 Pipeline 跑 PPT 模式 on `test_images/PPT` 全 **9 图**（`process_tree(ppt=PowerPointRestoreConfig(enable=True))`，与前端建任务同链路）：9 图屏摄 → 矫正（`.rectified/` 18 张 before/after）→ VL `doc_parser` 识别 → `_ppt_pipeline` 组装。
- 产出 `document.md` 9636 bytes，**9 页 marker 全保序**（页序 = 输入文件序），14 张裁图复制，无错误；三类内容齐全（文字 + 公式 LaTeX + 化学/表格裁图引用）。
- 4.11 确认：下载打包白名单仅 `document.md` + `images/**`，`.rectified/` 天然排除，无需改动。

验证：
- **质量门禁全绿**：backend mypy --strict Success(65) + ruff All passed + typos OK + 后端 613 passed；前端 `tsc -b` + eslint + playwright 视觉验证。
- GPU shutdown 干净释放（15 MiB）。
- 父 AGE-83 + S0–S6（AGE-84~90）全部 Done。

遗留：
- LLM 轻润色 `_ppt_pipeline` 占位（开启记 warning 未接入）；完整实现后续。
- 英文文档 `docs/en/` PPT 模式同步留后续。
- **PPT 还原模式 S0–S6 全部完成**；`feature/ppt-restore-mode` 待合并 `dev`。

## 2026-06-03 CST - max-effort code-review 第二轮修复（复审上一轮提交，4 项）

背景：对上一轮提交（统一精修 + 首轮 4 修）再跑 max-effort code-review，发现 4 项并按用户确认修复。

完成内容：
- **#1 隐私回归（最高优先级）**：统一 `enable_refine` 拦截点在 `_get_refiner` 无条件返回 None，连带关掉 PII 实体检测（`_delayed_pii_detect`）与代码头脱敏（`_redact_code_headers`）的 LLM 客户端 →“关精修 + 开脱敏”时人名/机构名泄漏。修法：`_get_refiner(llm, *, for_refine=True)`，PII 等用途传 `for_refine=False`（只看 model）；`initialize` 预建 refiner 去掉 `enable_refine` 前置；代码模式 base_refiner 改 `for_refine=False`，精修两段另按 `enable_refine` gate。
- **#2 PPT 不跨页去重**：新增 `SLIDE_REFINE_SYSTEM_PROMPT`（只修格式、保留公式/裁图、不去重）；`RefineContext.is_slide` → `build_refine_prompt` 选 slide prompt；`_refine_segment_with_cache(slide_mode=True)` 透传 + 4 处重试 ctx 带 `is_slide`；缓存独立 `slide` 命名空间。
- **#3 `_order_corners` 旋转误标**：改“y 排序分上下、组内分左右”（取代上一轮极角 + x+y 锚点），旋转下标号仍正确，回归断言标号正确。
- **#4 `rectify` 退化 sliver**：新增 `_MIN_RECTIFIED_SIDE_PX=16`，任一边低于阈值回退原图，不产竹签图喂 OCR。
- **顺带前端 UI**：处理模式三选一与 LLM Provider 选择统一为「整框背景染色 + 无 radio 小圆点」的分段按钮样式（`.mode-radio-option--active` 比照 `.llm-provider-option--active`，两处 radio input 视觉隐藏但保留可聚焦）。Playwright 截图验证选中态整框染色且点击切换正确。

验证：
- backend `mypy --strict` Success(65) + `ruff` All passed + `typos` OK；**pytest 1011 passed, 45 skipped**（新增 11 个回归用例：get_refiner for_refine 解耦 ×4 / prompts slide 选择 ×2 / cache slide 命名空间 ×2 / ppt_refine is_slide ×1 / slide_rectify 旋转标号 + sliver ×2）。
- 前端未改动（`enable_refine` 已透出），沿用上次门禁绿。

遗留：
- 低优先级 review 项记入 `known-issues.md`：关精修仍报“精修第 X 页”文案、`progress.pptDone` 死键、`_ocr_config_*` 克隆、retry 无 PPT 兜底、关精修建空 `.llm_cache/`。
- 英文文档 `docs/en/` 同步仍留后续。

## 2026-06-04 CST - review 第二轮低优先级 5 项清理

完成内容（清空上一条「遗留」里的低优先级 review 项）：
- **进度文案**：`_ppt_pipeline` 按 `refining` 分支——关精修报 `progress.pptPagePlain`「处理第 X 页」，不再误报「精修第 X 页」。
- **死 i18n 键**：删除从不发射的 `progress.pptDone`（en/zh-CN/zh-TW）；新增 `progress.pptPagePlain`（三语）。
- **去克隆**：`_ocr_config_for_code_mode` / `_ocr_config_for_ppt_mode` 合一为参数化 `_ocr_config_force_pipeline(ocr, default_ocr, pipeline_name)`，两薄封装分别传 basic / vl。
- **retry PPT 兜底**：新增 `TaskManager._retry_ppt_config`（对称 `_retry_code_config`），`task.ppt` 为空时用 `output_dir/.rectified/` 推断回 PPT 模式；retry/resume 改走它。
- **空缓存目录**：`_ppt_pipeline` 段级缓存 `enabled=enable_cache and (refiner is not None)`，关精修时不再建空 `.llm_cache/`。

验证：
- backend `mypy --strict` Success(66) + `ruff` + `typos` + 前端 `tsc -b` + `eslint` 全绿；**pytest 1016 passed, 45 skipped**（新增 5 用例：retry/resume PPT 兜底 ×2、`_ocr_config_for_ppt_mode` 强制/穿透 ×3；并扩充 `test_ppt_refine_disabled_skips` 断言 pptPagePlain + 无 `.llm_cache/`）。
- `known-issues.md` 对应「暂缓」清单改记为「已清理（2026-06-04）」。

遗留：
- 前端 `TaskProgress` stage 标签未本地化 `ppt_refine`/`ppt_render`/`ppt_page` 仅为次要技术 token 展示（message_key 主文案已本地化），后续顺手再清。
- 英文文档 `docs/en/` 同步仍留后续。

## 2026-06-04 CST - max-effort code-review 第三轮（复审 52a9f4c+806f7d9）4 修 + 前端韧性

背景：对前两笔未推送提交再跑 max-effort code-review（9 路 finder + 逐条源码核实），修复 4 项并按用户确认处理。

完成内容：
- **#2 键盘焦点回归**：模式 / Provider 选择器隐藏原生 radio 后无焦点指示（WCAG 2.4.7）。给 `.mode-radio-option` / `.llm-provider-option` 各加 `:focus-within { outline }`，键盘 Tab/方向键导航整框可见。
- **#3 slide 重试引用不存在规则**：UI 噪音重试提示硬编码「请按 system 规则 11-13」，但 `SLIDE_REFINE_SYSTEM_PROMPT` 只有规则 1-8。修法：slide prompt 新增规则 8（页内 UI 噪音清理：`复制代码`/工具栏行，原规则 8→9）使代码截图幻灯片首轮即清；重试提示去掉规则编号、改自带删除指令（对文档版 11-13 与 slide 版规则 8 都成立）。
- **#4 `_retry_ppt_config` 兜底**：retry/resume 改 `ppt = _retry_ppt_config(task) if code is None else None`（代码/PPT 互斥，避免旧 output_dir 同时残留两类产物时 code+ppt 同传 create_task）；`.rectified/` 推断命中打 info 日志（不再静默），docstring 写明 `rectify=False`/全回退/自定义目录的局限（仅影响丢快照旧任务，新任务靠持久化 `task.ppt`）。
- **Vite 报错刷屏 + 卡死需重启（用户报）**：根因 (1) Vite 8 对 HTTP 代理错误无条件打日志（`configure` 改不掉、且已返回 502）；(2) 前端 `listGpus`/`getOcrStatus`/`listTasks` 三处挂载请求只打一次、失败即静默放弃，后端后起也不再拉 → 必须重启前端。修法：新增 `frontend/src/lib/retry.ts::retryUntilSuccess`（退避 1/2/4/8s 末值循环、卸载即停），接入三处挂载 effect → 后端就绪后界面自动恢复、无需重启。

验证：`mypy --strict` Success(66) + `ruff` + `typos` + 前端 `tsc` + `eslint` 全绿；**pytest 1019 passed, 45 skipped**（新增 3 用例：slide UI 规则 / slide 重试提示自洽 / retry 互斥优先 code）。

决策 / 遗留：
- **review #1（实体脱敏）经复核更正**：「PPT 把人名/机构名送云端」非 PPT 独有——文档模式主精修同样把人名/机构名原样送云端（实体词表只用于 gap-fill）；结构化 PII 已由 producer 正则全模式入云前脱敏。属全链路既有行为、非本 diff 引入。用户拍板「全链路精修前脱敏（流式+输出兜底）」，设计已落 `docs/zh/backend/privacy.md §9`（项目自有文档体系，不走 OpenSpec），待实现。
- #2 焦点态 CSS 未跑 Playwright 截图验证（需起整套栈 + 键盘 Tab），待补。
- 英文文档 `docs/en/` 同步仍留后续。

## 2026-06-04 CST - #1 全链路实体脱敏前置（流式+输出兜底）落地

背景：max-effort review #1 复核确认人名/机构名实体脱敏只覆盖 gap-fill、未覆盖主精修与输出（全链路缺口）。用户拍板「全链路精修前脱敏（流式+输出兜底）」，设计落 `backend/privacy.md §9`（弃用 OpenSpec）。本条为实现。

完成内容：
- **核心**：`_refine_segment_with_cache` 加 `redactor`/`entity_lexicon` kwargs，缓存查找前 `redact_snippet`（缓存键用脱敏后文本，resume 一致）；文档主分段与 PPT 按页共用此入口。
- **助手**：抽 `_detect_entities(text, llm, pii_cfg)`，`_delayed_pii_detect` 委托它；PPT 与短文档兜底复用。
- **文档模式**：`_stream_process` 建 redactor + 透传 lexicon 到 `_try_extract_and_refine`/尾段；页数不足阈值结尾补建词表；`_finalize_single_doc` render 前对 `doc.markdown` 输出兜底。
- **PPT 模式**：`_ppt_pipeline` 接 `pii_cfg`，积累页文本到阈值建词表、每页精修前应用，组装前对 `bodies` 输出兜底（覆盖早窗口页）；调度处传 `pii_cfg`。
- **约束如实保留**：实体检测本身把文本送所配置 refiner（云端则上云一次），要名字完全不出本机需配 local provider。

验证：`mypy --strict` Success(66) + `ruff` + `typos` + 前端 `tsc`+`eslint` 全绿；**pytest 1025 passed, 45 skipped**（新增 `tests/pipeline/test_entity_redaction.py` 6 用例：核心脱敏 / 无词表不改 / 检测开关 ×2 / PPT 输出兜底 / 关脱敏零改动且不调检测）。`privacy.md §9` 标已落地、`known-issues.md` 对应条目标已闭环。

遗留：
- #2 焦点态 CSS 仍未 Playwright 截图验证（待补）。
- 英文文档 `docs/en/` 同步仍留后续。

## 2026-06-04 - code-review max 全量审查 → GitHub issues (#8–#22) + 修复前 3 项（#10/#8/#9）

**背景**：对全项目做 max-effort code-review（9 维度 finder 并行 + 逐条 Read 核验），
聚焦控制流/数据流的传输中断与异常，确认 15 个真实问题。用户决定从 Linear 切到
GitHub 管理，已建 issue #8–#22 + Milestone「code-review 修复（控制流/数据流）」
（severity/area/code-review 标签）。本条为按优先级修复前 3 项（同一异常路径根因簇）。

**修复**：
- **#10（CRITICAL，privacy）**：`block_cloud_on_detect_failure`（默认 True）声明即死代码、
  零读取 → 实体检测失败时仍把含人名/机构名的整段送云端。新增 `Pipeline._should_block_cloud`
  （仅"开 PII + 要求人名/机构名脱敏 + 检测返回 None + flag 真"时阻断），文档模式
  `_stream_process` 与 PPT 模式 `_ppt_pipeline` 检测失败即置 `refiner=None`，
  `_finalize_single_doc` 加 keyword-only `block_cloud` 跳过 gap fill + final refine 两处云端调用。
- **#8（HIGH，中断）**：`_stream_pipeline` 旧 `finally: await ocr_task` 不取消生产者 →
  消费者提前退出后生产者跑完所有图才结束（阻塞 shutdown / 遗弃任务 / GPU 空转）。改
  try/except/finally：except 先 `ocr_task.cancel()` 再 suppress await、保留原异常上抛；
  成功路径保留 try 外 await 让生产者真实异常浮现。
- **#9（HIGH，异常）**：`_call_llm` 用 `except Exception` 不覆盖 CancelledError →
  HALF_OPEN 探测被取消时 `_probe_in_flight` 永久泄漏、全局熔断卡死。新增
  `LLMCircuitBreaker.on_probe_aborted` 清占位（不计成功/失败），`_call_llm` 包 try +
  `except asyncio.CancelledError` 调用它后原样上抛。

**验证**：每项独立 commit（`Fixes #N`）+ 补测试；mypy/ruff/typos 全绿（PostToolUse + pre-commit）；
pytest 1035 passed（新增 `test_entity_redaction.py` +6 / `test_producer_cancel.py` +1 /
`test_circuit_breaker.py` +3）。pipeline 套件 209、llm 套件 139 全过。
（环境缺失：cv2 未装致 `test_slide_rectify` 收集失败、DeepSeek 路径未配致 3 个 ocr 用例失败，
均与本次改动无关、修复前同样失败。）

**遗留**：#11–#22 共 12 项待修（Milestone 跟踪）。代码模式 `_redact_code_headers` 的检测失败
fail-closed 未纳入本次（结构不同：头部仅本地 redact，是否经 code_refine 外发待单独评估）。

## 2026-06-04（续）- code-review 第 2 批：持久化韧性（#14/#15）

**背景**：接 #10/#8/#9 后的第 2 批，拣关联紧、风险可控的持久化两项，一个分支收掉。

**修复**：
- **#14（HIGH，persistence）**：`load_persisted_tasks` 的 try/except 只裹 `get_results`，
  `TaskStatus(row.status)` / `get_task`（含 config JSON 解析）/ `fromisoformat(created_at)` 全裸奔 →
  一条损坏/旧版行抛 ValueError 冒出分页循环、该行之后所有任务重启后从 UI 消失。把单条 row
  解析整体包进 try/except，失败 log + `continue` 跳过坏行。
- **#15（MEDIUM，persistence）**：`_persist_results` 先 `update_status`(commit) 再
  `insert_results`(commit) 两次独立事务，崩溃落中间 → "completed 但零结果"不可恢复。`database`
  加 `complete_task_with_results`（单事务 UPDATE + INSERT 一次 commit），`_persist_results` 改走它；
  抽 `_normalize_results` 复用。

**验证**：每项补测试（`TestLoadPersistedResilience` 坏行先于好行仍装回好行；`complete_task_with_results`
原子写 / 空结果各 1）；mypy/ruff/typos 全绿；pytest 1038 passed。合并后 issue 随 dev→main 关闭。

**遗留**：#11/#12/#13/#16/#17/#18/#19/#20/#21/#22 共 10 项待修。

## 2026-06-04（自查补全）- #25 代码模式 fail-closed（#10 残留）

**背景**：#10 合并后自查发现只覆盖文档 / PPT，**代码模式漏了**——`_redact_code_headers` 实体检测
失败时只 log 退化成 regex + 自定义词（header 人名/机构名未脱），且不返回失败信号，随后
`_code_pipeline` 把 `src.merged_text` 经 `code_refine / repair / audit` 送云端、无闸门。建 issue
**#25** 跟踪并当场补全。

**修复**：`_redact_code_headers` 改返回 `block_cloud: bool`（检测已尝试且失败 + flag 真）；
`_code_pipeline` 在 refine 闸门加 `and not pii_block_cloud`，跳过整段云端 refine/repair/audit
（退化为不精修的本地输出）。

**验证**：`tests/pipeline/test_code_pii_header.py::TestRedactCodeHeadersFailClosed` +4
（检测抛错→True / flag 关→False / 检测成功→False / 无 refiner→False）；全量 1039 passed。

## 2026-06-04（续）- code-review 第 3 批：API 生命周期/传输（#11/#16）

**背景**：#10/#8/#9 + #14/#15 + #25 全合并 dev 后继续推进；本批拣 API 侧两项清晰、低风险的
（shutdown 数据丢失 + WS 终结帧丢失），独立文件、两个 commit 分别闭环。用户决定 review bug
全修完再合 main。

**修复**：
- **#11（HIGH，api）**：`cleanup_all_sessions`（shutdown 调用）无条件 rmtree 所有 upload_dir，
  而 TTL 清理专门跳过被引用目录 → 重启把已持久化任务的源图擦掉。加可选 `referenced` 参数
  跳过被引用目录；`app.py` shutdown 传 `manager.collect_referenced_image_dirs()`（含所有终态任务）。
- **#16（MEDIUM，api）**：终结帧只 publish 一次、无订阅者时不缓存，`subscribe_progress` 建空
  Queue 不回灌 → 客户端在终结帧后订阅则 `q.get()` 永久阻塞。订阅时若 `task.progress` 非空即
  `put_nowait` 回灌一帧，晚到订阅者立刻拿到终态并退出。

**验证**：`test_upload.py`（被引用目录保留/未引用删除）+ `test_task_manager.py`（终结后订阅 →
队列已 seed 终结帧）；全量 1044 passed。

**遗留**：原始 15 项里待修 8 项：#12 #13 #17 #18 #19 #20 #21 #22。

## 2026-06-04（续）- code-review 第 4 批：OCR worker 传输（#18/#19）+ #17 重判

**修复**：
- **#18（MEDIUM，ocr）**：DeepSeek init 另起协程 readline 同一 `process.stderr`，与基类 stderr
  drain 并发读 → `StreamReader` 抛 RuntimeError、init 进度静默失效（潜在 drain 死亡 → pipe 写满
  挂死）。改单一读者：drain 加可选逐行 `on_line` hook（`_dispatch_stderr_line` 转 `_stderr_line_hook`），
  `_send_init_command` 装进度解析 hook、finally 摘除；删死代码 `_stream_stderr_progress`。
- **#19（MEDIUM，ocr）**：`_send_ocr_batch_all` 按 `enumerate(items_raw)` 建 results，worker 返回
  项数 < chunk 时缺页被悄悄省略 + `ocr_batch` 末尾 `if p in results` 又静默丢 → 返回页列变短、
  下游索引错位。加 `len(results)==len(chunk)` 硬校验（缺页抛错）+ `ocr_batch` 缺页即抛兜底。

**#17 重判（NOT a clean bug）**：原审"resync 复用 OCR 超时致下一页冻结数分钟、建议改短超时"——
深读 `_send_command` 发现 `_pending_resync` 是在"命令已发、worker 正在处理"时被取消才置位，残留
响应会在 worker 完成那次 OCR 时到达；**短超时会过早重启正在干活的 worker**，原建议是错的。当前
"用 OCR 超时 drain，超时才 restart"是可辩护的权衡（复用热 worker vs 重启 reload 成本）。已在 issue
#17 记录重判，倾向 wontfix 或仅加可配置中等超时，待用户定。

**验证**：`tests/ocr/test_worker_transmission.py`（drain 逐行 hook / 批量短响应抛错）；全量 1046 passed。

**遗留**：原始 15 项里待修 6 项：#12 #13 #20 #21 #22（+ #17 待定）。

## 2026-06-04（续）- code-review 第 5 批：实体输出消毒（#13）+ heading 去重连续性（#20）+ #17 关闭

**#17 关闭**：用户采纳 wontfix（方案 A），已 `gh issue close 17 --reason "not planned"` 并附重判说明。

**修复**：
- **#13（HIGH，privacy）**：LLM 实体输出未消毒即全局子串替换 → 整篇被打碎。
  - 检测侧 `cloud.py` 新增 `_coerce_str_list` 类型守卫：`person_names`/`org_names` 必须是
    `list[str]`，裸字符串 `"Alice"` 不再 `list()` 逐字符拆成 `['A','l','i','c','e']`；顶层非
    dict 按检测失败 fail-closed 抛 `RuntimeError`。
  - 替换侧 `redactor.py` `_replace_entities` 加最小长度(≥2)+非纯标点守卫(`_is_safe_entity`)，
    跳过单字"的"/纯标点幻觉；异常高频(>50)/超长(>64)实体告警仍执行。
- **#20（HIGH，processing）**：heading 去重 `_should_merge` 的 `truncated_prefix` 路径用子序列
  总和判定（散点子序列在短文本+共享词时极易达 0.9）→ 误删内容不同的同标题节。追加连续性
  闸门 `contiguous_anchor_ratio=0.5`：要求存在一段足够长的【连续】匹配块作截断锚。实测真截断
  连续块占比 0.727、散点仅 0.083，0.5 闸门两侧裕度充足；旧 0.9 子序列阈值保留不变。

**验证**：`test_cloud_truncation.py`（+裸串不拆字/混类型过滤/顶层数组抛错/`_coerce_str_list` 单测）
+ `test_redactor.py`（+`_is_safe_entity` 阈值/单字·纯标点跳过/2 字名仍替/高频告警）
+ `test_heading_dedup.py`（+散点子序列两节都保留）；全量 1061 passed（3 个 deepseek 失败为环境
缺 worker 路径，基线即失败）。

**遗留**：原始 15 项里待修 3 项：#12 #21 #22（#17 已 wontfix 关闭）。

## 2026-06-04（续）- code-review 第 6 批（收官）：取消竞态/行号误读/symlink 预览（#12/#21/#22）

**背景**：原始 15 项最后 3 项，修完即满足"全修完再 dev→main"。

**修复**：
- **#12（MEDIUM，pipeline）**：cancel_task 与 run_task（成功/取消/异常）多路并发写终态、无
  "终态即终"守卫 → "已取消任务最终 COMPLETED"或"已完成被标 FAILED"。新增单一真相源
  `_finalize(task_id, status)`（锁内重检，已终态则放弃返回 False），五处终态写全部改走它；
  抽 `_handle_unexpected_failure` 降 run_task 圈复杂度；cancel_task 在 `_finalize` 失败后重读
  状态区分 COMPLETED（取消失败）vs FAILED（取消已生效）。
- **#21（MEDIUM，processing）**：`code_assembly:144` `sorted(key=int(text))` 行号 88 误读成 8 会被
  排到列顶。复核发现 `NUMERIC_RE=^\d{1,4}$` 已挡 ValueError，真正未修的是误读重排。新增
  `_ordered_line_numbers`：排序键改 y_top（物理真相，同 ledger `_y_monotonic_outliers` 前提）+
  int() try/except 兜底 + 单调性修正（读数 ≤ 前值即误读 → prev+1 + inferred）。
- **#22（HIGH，api）**：`get_source_image` 先 `resolve()` 跟随 symlink 再校验；`_stage_files` 用
  `symlink_to` 把外部源图软链进 stage 目录 → resolve 落到 image_dir 之外 → 包含校验 False →
  整个服务端源图预览 404。改为对【未跟随 symlink】的词法拼接路径做越界校验，再用 `is_file()`
  跟随软链确认目标存在。

**验证**：`TestFinalizeRace`(#12) + `_ordered_line_numbers` 两用例(#21) +
`test_serves_symlinked_staged_image`(#22)；全量 1067 passed（cv2/deepseek 环境模块除外），
mypy --strict + ruff + typos 全绿。

**收官**：原始 15 项全部闭环（11 项已修 + #17 wontfix + 自查新增 #25 已修）。dev 满足"全修完"
条件，下一步合并 dev→main，`Fixes #N` 在默认分支自动关闭 issue。

## 2026-06-05 - 修复：新建任务完成后预览空白（需切历史再回来才出）

**现象**：新建任务跑完，结果区卡在"暂无可用结果"，进一次历史详情再切回才刷出预览。

**根因**：前端时序竞态。`TaskResult` 用"挂载时一次性吃 props + `key={taskId}` 重挂载"模式刷新，
而 `useTaskRunner` 完成路径先 `setStatus("completed")`（App 立即挂载 `TaskResult`，此刻
`allResults` 仍为 `[]`）再 `await fetchResult`；taskId 不变 → 迟到的结果永远进不来。切历史会卸载
组件，回来时以已填充数据重挂载，故"绕一圈能好"。

**修复**：`useTaskRunner` 两条完成路径（轮询 + WS 关闭兜底）统一改为「先 `await fetchResult` 再
`setStatus("completed")`」。历史详情 `TaskDetail` 走 reactive `docResults`，本就不受影响、未改。

**验证**：用户确认修复生效；`npm run typecheck` + `eslint` 全绿。详见 known-issues.md 同名条目。

**遗留**：无（`useTaskRunner` 完成时序无现成测试桩，为一行排序修复新搭 WS+fetch mock 属过度工程，
未加）。

## 2026-06-05（续）- 代码模式预览加载提速（A+B+C+D 两阶段）

**问题**：代码模式打开上千行源文件要好几秒。根因不在 fetch（纯 text()），而在 CodeViewer
只读视图整文件一次性渲染、每个语法 token 一个 `<span>`、分词写在 render 里无缓存 →
1000 行 ≈ 1.5w DOM 节点一次性 layout/paint。设计见 `docs/zh/frontend/code-viewer-perf.md`。

**Phase1（commit 2ca4e16，低风险无布局变更）**：
- A：`useMemo` 缓存整文件分词（key=content+language+path）；
- B：`visibleDiagnostics` 仅编辑态计算（只读不再 O(N·D) 空转）；
- C：`.code-line` 加 `content-visibility:auto`，浏览器跳过视口外行 layout/paint。

**Phase2（commit 688c7dd，行级虚拟化）**：
- 纯函数 `computeLineWindow`（features/task/lineWindow.ts）算可视行区间 + overscan，8 例单测；
- 固定行高 + 上下 spacer 只渲染可视窗口；page 锚点改绝对定位 overlay 与窗口解耦，
  始终在 DOM 供 `useScrollSync` 量测；rowH 挂载实测纠偏；切文件回顶；rAF 节流 + ResizeObserver；
- jsdom 无 ResizeObserver → 新增 `tests/setup.ts` 桩 + vitest `setupFiles`；
  CodeViewer 新增虚拟化用例（2000 行只渲染 <100 行 + 大 spacer）。

**验证**：typecheck + eslint 全绿；vitest 76 passed（仅 `TaskForm.test.tsx` 1 例为**既有无关失败**，
clean HEAD 同样失败：查询 `#code-mode-toggle` 在 mock source 前置下不渲染）。

**遗留**：① Phase2 视觉跟手/锚点对齐需用真实代码模式任务人工复核（无代码模式测试数据，jsdom 无布局）；
② 既有 `TaskForm` 用例 `#code-mode-toggle` 失败待单独排查（与本次无关）。

## 2026-06-05（续）- 修复文档/PPT 预览同步滚动水合后失效（commit 26ed7a3）

**现象**：文档/PPT 模式"原图↔markdown"左右同步滚动不跟随，代码模式正常。用户疑为前端虚拟化
回归——已排除（文档/PPT 不挂载 CodeViewer，CSS 仅作用 .code-*，同步链路文件零改动）。

**根因（后端持久化缺口）**：同步滚动靠 markdown 的 `<!-- page -->` 标记→右栏 `[data-page]` 锚点。
`document.md` 落盘按设计剥除 marker（下载版），带 marker 版只在内存。任务从 DB 水合（重启/历史）
时从磁盘剥除版重读 → 锚点全失。代码模式锚点来自 files-index.json（持久化）故不受影响。
证据链：merged_raw(10)→reassembled(9)→final_refined(9)→document.md(0)。

**修复**：`Renderer.render` 额外落带 marker sidecar `.document.anchored.md`（PPT 同路径覆盖）；
水合 `_read_hydration_markdown` 优先读 sidecar 回退 document.md；编辑保存同步刷新 sidecar；
下载/assets 不含 sidecar。详见 known-issues.md 同名条目。

**验证**：新增 6 例单测（renderer 落 sidecar/strip + 水合优先/回退/空）；tests/output+pipeline+api
全量 363 passed。用真实产物 backfill：3/6 文档子目录逐字符等价回填成功，3 个 mismatch 安全跳过、
PPT 无 final_refined 源——这几个需重跑。

**遗留**：① 老任务无 sidecar，需重跑或 backfill（PPT 无 backfill 源）；② 后端已水合在内存的任务需
重启才会经新 reader 读到 backfill 的 sidecar。

## 2026-06-06 - PII 脱敏链路审计 + 新增凭据/token 检测器

**审计**：逐链路确认"上云端 LLM 精修前脱了什么"。结构化（手机/邮箱/身份证/银行卡）与自定义词由
producer 逐页 `redact_regex_only` 入队前脱掉，✅ 不上云、连 debug/cache 都干净。人名/机构名靠 LLM
检测，⚠️ 检测调用本身 + 早窗口/短文档段精修会外发（"完全脱敏不现实"，用户认可）。详见
known-issues.md「PII 脱敏链路审计」。

**小修**：新建任务表单重排（commit f6ce85b）——模式选择置顶、LLM 精修开关与配置相邻；浏览器截图
验证布局正确。

**主修（commit 1e4a68a）**：补上密码/用户名/账号/token 的检测空缺——`redact_structured_pii` 新增
step-0 凭据检测器（label 锚定 KV + URL 内联 user:pass@ + sk-/ghp_/AKIA/JWT），走 producer 正则层
→ 上云前、落盘前即抹掉。偏向宁多勿漏、技术正文不误伤，`redact_credential` 默认开可关。
表驱动重构 `redact_structured_pii` 降圈复杂度。

**验证**：新增 9 例凭据单测（正例 + 误报守卫）；`redact_regex_only` 端到端验证（密码/URL 凭据/
sk-key/用户名/账号/自定义词全中，token bucket/CONFIG_X=Y 不误伤）；tests/privacy+pipeline+output+api
全量 406 passed。

**遗留**（known-issues 已记）：人名/机构名云端曝光（需本地 NER/先检测后精修）；代码模式正文未脱；
debug/cache 实体脱敏前留底（landmine B）。均另排期。

## 2026-06-06（续）- PII 早窗口防泄漏（commit 51f0b38）

**问题**：流式/PPT 在实体词表（人名/机构名）建好前就把早窗口分段/页送云端精修 → 前 ~5 页
（或 ≤5 页短文档全部）的人名/机构名在脱敏前外发。

**修复**：开 PII 且要求实体脱敏时（新增 `_entity_redaction_pending` 门控），词表就绪前只攒页不送
云端，就绪后一次性追平：
- 文档 `_stream_process`：循环内按门控跳过 `_try_extract_and_refine`，检测后（含短文档兜底）补一次
  `try_extract` 追平（drain 全部已切分段，幂等）。
- PPT `_ppt_pipeline`：抽 `_finish_page` 闭包，早窗口页入 `pending` 缓存，阈值/短文档检测后统一追平；
  fail-closed 检测失败则推迟页退原文。

**附带收益**：分段送云端前已脱敏 → `reassembled/final_refined` dump 与 `.llm_cache` 对早窗口段也不再
留人名明文。磁盘留底只剩 `merged_raw/cleaned`（检测输入，默认 debug 才落盘）。

**验证**：红绿——禁用门控时 doc+ppt 用例均失败（refine 收到原始人名），开启则过；新增 3 例
（门控单测 + 文档/PPT 早窗口集成）。tests/pipeline+privacy+output+api+llm 全量 555 passed。

**遗留**：人名/机构名检测调用本身仍上云一次（LLM 检测固有，需本地 NER 才能免）；代码模式正文未脱。

## 2026-06-06（续）- 代码模式正文 PII 脱敏（commit 21f72cc）

**问题**：代码正文（行级 bbox 组装，绕过 producer 的 cleaned_text 脱敏）里的敏感信息会随
code_refine/repair/audit 外发云端；此前只脱前导注释 header。

**修复**：`_redact_code_headers` 改名 `_redact_code_pii`，分 header/body 差异化处理——header 走
`redact_snippet`（regex + 实体 lexicon + 自定义词），正文走 `redact_regex_only`（结构化 PII +
凭据/token + 自定义词，**不做实体脱敏**以保 import 路径/namespace/标识符不被误伤，AGE-50）。
无 header 文件也照常脱正文；fail-closed 不变。

**验证**：端到端实测——硬编码 `password="..."` / `sk-token` / URL 内联凭据 / 正文邮箱 / 电话均脱掉，
`#include` 路径与 `Zhang_counter` 等 name-like 标识符不动。`test_code_pii_header.py` 翻转正文邮箱
断言 + 新增正文凭据/标识符用例；全量 835 passed（cv2 模块除外）。

**取舍/遗留**：凭据 KV 在正文里可能误伤 `password=<expr>` 右侧表达式（宁多勿漏，`redact_credential`
可关）；正文注释里的人名/机构名仍可能上云（正文不做实体脱敏）。

## 2026-06-06（续）- OCR 退化重复行致 token 爆炸 + 尾页消失（修复）

**现象**：处理约 150 帧拍摄的内部文档（含 GDB 内存 dump 截图）时精修烧掉 28M+ token、后端刷屏
`finish_reason=length` + `段 6 截断递归到达上限`，且 100+ 张插图最终只剩 6 页 12 张、尾页整段丢失。

**根因（单一）**：OCR 把内存 dump 字节串（`pui8Src=0x... "..."`）识别成 `wm`/`nt`/`mu` 等 1–4 字符
短单元重复成百上千次的退化行（清洗后单行 8093 字符）。这一行既让 LLM 陷入重复生成直到截断、触发
depth-3 二分递归重试（→ token 爆炸），又因截断吞掉段内后续 page marker 导致 `reassembled.md` 只剩
8 个 marker（07564–07570）、`merged_raw.md` 仍有全 152 个 → 尾页 07571–07715 连内容带图全丢。
旧清洗漏掉：`remove_repetitions` 只比段落级相似度、`remove_garbage` 只删非可读字符，`wm` 全字母放行。

**修复（root cause）**：`OCRCleaner` 新增 `collapse_degenerate_runs`，逐页清洗最前折叠短单元超长重复
（`(.{1,4}?)\1{8,}` + 60 字符阈值），giant line 进 merger/segmenter/refine 前消失。守卫：纯分隔符单元
（`-=*#_~|+.`）的 `====`/`####`/`----` 不折叠、短于 60 字符不动；线性匹配无灾难性回溯。

**验证**：真实垃圾页 18217→2225 字符（最长行 8093→227，dump 上下文保留）；7 例红绿单测；性能 128K
退化行→47 字符 5.6ms；processing+pipeline 511 passed、全量 1091 passed（3 个 DeepSeek 失败为本机
未配 python 路径的预存环境问题，与改动无关）。

**遗留（另排期）**：折叠只覆盖"短单元重复"；非重复超长单行（minified JS/base64）仍可能触发同款尾页
丢失，彻底兜底需 segment 层按字符硬切 + reassemble 做"页 marker 数 merged_raw vs reassembled"守卫。
本样本 giant line 唯一来源即退化重复（次长行仅 229 字符），故折叠已完全覆盖，硬切守卫不急做。

## 2026-06-06（续）- user@host + 内部 URL 纳入上云前脱敏

**背景**：排查上一条 OCR 退化 bug 时顺带发现样本含 `scp ... qiangming@30.21.162.200`（用户名@IP）
与内部平台 URL `aliyuque.antfin.com/theadiotsw/...`（作者 handle + 文档 ID），既有脱敏链路漏掉。
用户确认纳入；两处决策：内部 URL=私有 IP 自动脱 + 可配置域名后缀；user@host=IP 与主机名都脱。

**实现**（`privacy/patterns.py` 新增两个结构化检测器，接入 `redact_structured_pii` 表驱动 steps；
文档/代码模式上云前的 `redact_regex_only` 自动获得）：
- `_HOST_TARGET_RE`（`redact_host`，`[主机地址]`）：`user@IPv4` + `user@单 label 主机名`，user
  含人名一起脱。**只接 IP 与无点主机名**，带点 FQDN/邮箱域名交邮箱步骤（lookahead
  `(?![A-Za-z0-9.-])` 拦 FQDN 前缀），避免关 email 时把 `user@a.com` 误切成 `[主机地址].com`。
- `_URL_LIKE_RE`（`redact_internal_url`，`[内部链接]`）：私有/回环 IP 的 URL 零配置即脱；host 命中
  `sensitive_url_domains` 后缀（配 `antfin.com` 覆盖语雀）的整条 URL 脱；公网链接原样保留。
- 顺序：credential → id_card → email → **host** → phone → bank_card → **internal_url**（email 先于
  host 吃带 TLD 的 user@domain.tld；host 先于 url 把 user@IP 整体脱掉）。
- 新增 `PIIConfig`：`redact_host`/`redact_internal_url`（默认开）、`host_placeholder`/
  `internal_url_placeholder`、`sensitive_url_domains: list[str]`（默认空）。

**修了一处自引回归**：host 主机名分支初版收 FQDN，导致关 `redact_email` 时 `user@example.com` 被
切成 `[主机地址].com`，碰挂既有 `test_email_disabled`。改为只接单 label + lookahead 后修复。

**验证**：`TestHostTargetRedaction`（6 例）+ `TestInternalUrlRedaction`（8 例）红绿；误伤守卫
（`@staticmethod`/`@提及`/`@types/node`/`config.json`/`v1.2.3`/公网链接）全过；全量 1105 passed
（排除 cv2 + 预存环境失败的 DeepSeek）。

**遗留**：`user@FQDN` 在关 email 时既不被邮箱也不被 host 脱（边缘，关 email 即选择保留）；裸公网 IP
（非 user@、非 URL 形态）不脱；内部 URL 的公网平台域名需用户显式配 `sensitive_url_domains` 才生效。

## 2026-06-06（续）- 文档模式正文区自动裁剪（content_crop，S1–S3 后端 MVP）

**需求**：屏摄文档照片含左导航 / 右大纲 / 顶部 UI，文档模式无行号锚定时这些会污染正文 OCR，
用户此前靠人工裁剪规避。要自动化裁剪 + 兼容已裁剪图。设计文档 `docs/zh/doc-content-crop.md`。

**关键验证（先验证再实现）**：用真实样本证伪了"复用 PPT slide_rectify"——它找最大亮矩形，
对白底文档只会框整屏含左右栏；代码暗色 IDE 0 检出。真实需求是"正文区检测裁剪"（版面分析）。
`crop_compare` 金标准（模板匹配定位）显示人工裁剪正文列约 x∈[750,2500]。

**算法（S1，commit 84e090d）**：`detect_content_lr`——自适应二值化 + 横向膨胀连行 +
中带垂直投影 + **去边缘伪影** + 低阈值取文本列（正文连续、与侧栏间深沟壑~2-3% 被分隔）+
取**包含图像中心**的连续列段（正文居中先验，规避左导航密集导致峰值误锚）。实测各张稳定排除
左右栏（左界~930 右界~2400），偏保守（宁窄不切正文），剩余微差交前端微调。

**跳过判据（S2）**：`compute_crop_box`——框宽占比 >0.9（无侧栏/已裁剪）或 <0.2（误检）→ 跳过
恒等放行，兼容用户已人工裁剪的历史图。

**接入（S3，commit 53c23a8）**：`crop_page` 异步入口（仿 slide_rectify，任何失败回退原图）；
`ContentCropConfig`（enable 默认开）挂 PipelineConfig；`_ocr_producer` OCR 前 PPT 矫正 / 文档裁剪
二选一；`process_many` 仅文档模式（非 code 非 ppt）启用。

**验证**：合成三栏图排除侧栏 / 铺满图跳过 / crop_page 落盘回退，12 例；全量 1130 passed。

**待续**：S4 后端裁剪框检测 API + S5 前端裁剪预览 + 拖拽微调（用户已定要前端微调，半自动兜底）。
MVP 只做左右边界 + 纵向整高；上下边界精修 / 多平台 / 透视矫正叠加留阶段 2。

## 2026-06-07 - PPT 模式按需矫正：根治 VL 图表碎裂（commit 2f59787）

**现象**：用户实测 PPT 模式同一张幻灯片（509《REME案例》）图被裁得稀碎——一张化学反应图被按单个
分子拆成 3 片；文档模式反而 1 张完整。

**排查链**（真实样本 + 实跑验证）：① 两模式同用 PaddleOCR-VL（`force_pipeline` 只改 pipeline 名），
唯一差别是 PPT 跑**矫正图**、文档跑**原图**。② 实跑 PPT+rectify=OFF → 图恢复完整（509 切 6→4、引用
1 张完整）。③ 但加按需矫正后用 bbox 裁小仍碎 → 进一步实测发现**根因不是 warp，是"把幻灯片裁到占满
画面"**：幻灯片相对尺度被放大后 VL 按更高分辨率把图表/化学结构切碎；保持原图尺寸则完整。

**修复**（`slide_rectify` 按需）：`_quad_skew` 量四边形偏离正矩形程度；偏斜 ≤ `rectify_max_skew_deg`
（默认 8°）= 近正视 → `_mask_surroundings` 只**遮黑屏幕四边形外周边、保原图尺寸、不 warp/不缩放**
（去周边满足用户"保留裁剪"要求，又不改幻灯片相对尺度 → 图完整）；偏斜 > 阈值 = 强透视屏摄 → 仍完整
warp。`PowerPointRestoreConfig.rectify_max_skew_deg`；`_ocr_producer` 透传。

**实测**：这批 4–5° 偏斜走遮黑分支，509 从 3 碎片恢复 **1 张完整图**、503 切图 11→9，处理图保持
1706×1279。新增 5 例单测；全量 1135 passed。

**关键教训**：VL 切图粒度对"内容相对尺度"敏感——裁小/放大内容会触发更细的结构切分。改变 OCR 输入
图（矫正/裁剪/缩放）时要警惕这点。

## 2026-06-08~09 - content_crop S4 后端 API + S5 前端裁剪预览微调（半自动闭环）

**S4（commit ee22b1a）**：`POST /crop/detect`（detect_boxes_for_dir 复用 compute_crop_box 给每张图
建议框，纵向整高 (x0,0,x1,h)，box=null=无需裁剪）；`CreateTaskRequest.crop_boxes`（图名→框）建任务前
`_apply_requested_crop` 就地预裁剪（apply_crop_boxes 覆盖原图，路径穿越守卫）——跑裁剪后的图，
content_crop 已裁剪判据自动跳过不二次裁，**无需把框穿过 pipeline/DB**。`GET /crop/image` 按 image_dir+
名取图供前端预览（SourcePicker 只给路径不给上传会话，故需此端点）。

**S5（commit b0a6082 + e09186b）**：方案 A（OCR 前确认）。`CropEditor` 可拖拽(移动)/8 手柄缩放的框
（原图像素坐标 + 显示等比缩放 + 框外压暗 + setPointerCapture）；`CropPanel` 拉 detect→逐图微调→上报框；
`TaskForm` 文档模式 + 已选源时显示开关 + 面板，提交把框作为 crop_boxes 传后端；useTaskRunner/client
透传 + getCropImageUrl；i18n 三语 crop.*；CSS。修预存失败（模式选择器重排把 #code-mode-toggle 改
#mode-code 测试没同步）。

**验证**：CropEditor 渲染单测 2 例（框百分比定位 + 8 手柄）、detect/apply/路径穿越 3 例；前端 77 passed、
后端全量通过。**交互拖拽的视觉验证需完整栈（后端 + 上传），留待实测**。

**content_crop 全链路收尾**：S1 检测算法 → S2 已裁剪跳过 → S3 producer 自动裁剪（默认开）→ S4 检测
API + 预裁剪 → S5 前端预览微调。文档模式默认自动裁正文区去左右栏污染；用户可手动微调框。阶段 2
（上下边界精修 / 多平台 / 透视叠加）留后续。

## 2026-06-09 - 回退 PPT 按需矫正（2f59787）：mask 净中性，碎图是 VL 固有限制

**起因**：用户实测发现 PPT 按需矫正（近正视只遮黑周边不 warp）虽治好 509，但 503/508 碎得更多。

**逐张三方对比**（document.md 引用图片数，9 张幻灯片合计）：warp(原始)=14、mask(我改的)=14、no-rectify=12
但**漏图**（501 两张插图全丢，OCR 0 切图）。结论：**三种图像变换都治不了碎图，总碎图数恒定 ~14**——
碎图是 PaddleOCR-VL doc_parser 把一张图按单个结构拆成多个 layout 区域的固有行为，VL backend 配置
（`ppocr_vl_backend.yaml` 仅 vLLM 参数）无切图粒度旋钮可调。mask 改动只是把碎图从 509/501 挪到 503/508，
**净中性、非真改善**（我之前只盯 509 验证、没看全局，是疏忽）。

**决策（用户拍板）**：`git revert 2f59787` 回退 mask 改动，恢复原始 warp 行为，碎图当 VL 固有限制接受。
slide_rectify 回到 warp-only（13 passed）；processing+pipeline 539 passed。

**真正的解法（未做，备选）**：后处理**合并空间相邻的切图**（按 grounding 坐标找相邻块、合并成一张、改写
markdown 引用），不依赖图像变换、对所有幻灯片管用，但是独立的中等工程。需要时再起。


## 2026-06-09 - 编辑模式手动重截插图 + 编辑器图片渲染修复

**背景**：PPT/文档模式 OCR 偶有插图被切碎或漏图（VL doc_parser 固有限制，见上节）。给用户一个兜底：
在编辑器里看到坏图时，自己从源图重新框选完整插图、裁出插入。复用 content_crop S5 的 `CropEditor`
（可拖拽/8 手柄缩放框）。用户确认范围**含编辑器图片渲染修复**（之前 Tiptap 编辑视图里图片是 `images/`
相对路径，根本不渲染）。

**三部分**：
1. **后端** `POST /tasks/{id}/crop-figure` {source_filename, box, doc_dir?} → 从源图按框裁块存
   `output_dir/{doc_dir}/images/manual_N.jpg`（`crop_region_to_images`，序号取现存 manual_* 最大 +1 防覆盖），
   返回 markdown 相对引用 `images/manual_N.jpg`。源图解析沿用 get_source_image 的词法包含+跟随 symlink
   校验；doc_dir 走 `_validate_doc_dir` 防穿越；显式动作失败要暴露（读图失败 ValueError→404、写盘
   OSError→500），**不静默回退**（与逐页裁剪契约相反）。
2. **编辑器图片渲染修复**：`MarkdownWysiwygEditor` 加 `taskId`/`docDir` props。`markdown.ts` 新增
   `editorImagesToAssetUrls`（灌入前 `images/`→asset URL，编辑视图才能渲染图；**不**剥 `_OCR/images`、不注
   page-anchor，保证 round-trip 无损）与 `editorAssetUrlsToImages`（保存前逆变换回 `images/`，取 URL 最后一个
   `images/` 起片段、丢 token 与 docDir 前缀、只动本任务 asset）。`valueToHtml`/`htmlToValue` 单点拦截。
3. **前端** `FigureCropDialog`（列源图→下拉选→隐藏图测自然尺寸→CropEditor 框选→确认 cropFigure→回调
   asset_path），编辑器工具栏「🖼 插入截图」按钮 `setImage({src})` 插入（asset URL，保存时逆变换）；
   DocCodePreview 透传 taskId/docDir；client `cropFigure`；schema `CropFigureResponse`；i18n 三语 figureCrop.*；
   CSS 模态对话框。

**验证**：后端 crop_region 单测 5 例（裁块/序号递增/跳过已存在最大/越界夹取/缺图 raise）+ 路由 6 例
（裁剪落 images/、doc_dir 子目录、404 任务/源图、400 穿越源图名/非法 doc_dir）；前端 markdown 正逆变换
8 例（round-trip 无损 + 不剥 _OCR + 丢 docDir 前缀 + 不动外链）+ FigureCropDialog 渲染/确认 3 例。
全栈门禁绿：前端 typecheck/lint/90 测试、后端 mypy --strict + ruff + 相关测试通过。

**注**：交互拖拽/真实插图渲染的视觉验证需完整栈（后端+上传+OCR 产物），留待实测。


## 2026-06-09 - 重截插图自动锚定到光标所在页

**背景**：上节「插入截图」对话框默认选中源图列表**第一张**，用户编辑某页插图坏图时还要手动在下拉里
翻找当前页对应的源图。改为打开对话框时自动锚定到光标所在页的源图。

**实现**：
- `MarkdownWysiwygEditor` 新增 `pageAtCursor(editor)`：从文档头 `nodesBetween(0, selection.from)` 扫到光标，
  取途中最后一个 `pageAnchor` 节点的 `page` 属性（即 `<!-- page: 原图名 -->` 的原图基名）。点「🖼 插入截图」
  时（toolbar 按钮 `onMouseDown preventDefault` 保住选区）捕获该页名存入 `cursorPage` state，传给对话框。
- `FigureCropDialog` 新增 `cursorPage` prop + `matchSourceByPage(sources, cursorPage, docDir)`：源图列表是相对
  `image_dir` 路径（多文档带子目录前缀），页标记只含基名 → 按**基名**匹配；多张同名时优先取 `docDir` 前缀下
  那张；无匹配回退列表首张（即旧行为）。加载源图后据此 `setSelected`，匹配成功置 `autoMatched` 显示提示
  「已自动选中光标所在页的源图，可在上方下拉切换」（三语 `figureCrop.fromCursorPage`），用户手动改选即清除提示。
- 配合 `handleFigureConfirm` 仍在保住的光标处 `setImage` 插入 → 源图与插入位置都落在同一页，真正「锚定到光标所在页」。

**验证**：前端 typecheck/lint 绿；FigureCropDialog 测试 6 例（原 3 + 新增 3：基名匹配自动选中并提示 /
多文档按 docDir 前缀锚定 / 无匹配回退首张且不提示）。视觉/交互验证同上节，需完整栈实测。


## 2026-06-09 - 预览 ↔ 编辑器互切保位（双向）

**背景**：进入编辑模式时编辑器从头开始，丢失预览时所在位置。用户要求双向保位：进入编辑落到
预览所在位置，保存/退出编辑回预览也落到编辑所在位置。

**复用既有锚点机制**：预览（`.markdown-preview`，`injectPageAnchors` 注的 `[data-page]`）和编辑器
（Tiptap `PageAnchor` 节点渲染的 `[data-page]`）共用同一套页锚点。`useScrollSync` 里早有
`getCenterPagePosition`（取视口中心的 `{page key, 区间比例}`）和连续映射数学，只是私有。

**改动**：
- `useScrollSync.ts`：导出 `PagePosition` 类型 + `getCenterPagePosition`；新增 `scrollToPagePosition`
  （把 `{key, ratio}` 落到同 page 同比例居中处）。把原 `getContinuousTargetScrollTop` 的映射逻辑抽成
  共用 `pagePositionToScrollTop`（行为零变化，原 continuous 测试精确值全过）。
- `MarkdownWysiwygEditor`：改 `forwardRef` 暴露 `getPagePosition()` 句柄；加 `initialPagePosition` prop，
  编辑器就绪后双 rAF 等 ProseMirror 锚点布局完，滚到该位置（`editor.view.dom.closest(.wysiwyg-editor-content)`
  反查滚动容器）。无页标记则不动（留在顶部）。
- `DocCodePreview`：`enterEdit` 抓预览 `getCenterPagePosition` → 传 `initialPagePosition`；
  `leaveEdit(restore)`——预览/保存按钮 `restore=true`（抓编辑器位置，预览重挂后双 rAF 落位、用完即清），
  切文档/切代码视图 `restore=false`（语境已变不保位）。

**验证**：前端 typecheck/lint 绿，全量 99 测试通过；useScrollSync 测试 +6（取中心 page+比例 / 按位置落位 /
**跨不同布局容器 round-trip 对齐** / 找不到锚点不动 / 无页标记返回 undefined / 最后一页按剩余比例）。
真实浏览器滚动验证需完整栈 + 多页任务（当前前端 dev server 502、任务列表空），留待实测；纯函数几何
已由单测覆盖（逻辑风险点在此），残留风险仅为真实浏览器里的布局时序（已用双 rAF 兜底）。


## 2026-06-09 - 截图四角校正（旋转 + 透视矫正）

**背景**：人工框选的插图常带旋转 / 透视畸变（屏摄、斜拍）。给「重截插图」对话框加四角校正：
用户放 4 个角点定界，后端透视变换矫正为正视图。**复用 PPT 模式的 OpenCV warp**（slide_rectify）。

**模式（用户拍板）**：保留矩形裁剪（默认）+ 新增四角校正，对话框内开关切换；向后兼容。

**后端**：
- `slide_rectify.warp_quad(image, quad) -> ImageBGR | None`：从 `rectify` 抽出的纯透视变换（**不做
  PPT 专用的顶边上抬**），按给定角点顺序映射到正矩形，退化（任一边 < 16px）返回 None。不改 `rectify`
  避免动 PPT 路径（接受 ~6 行重复）。
- `content_crop.crop_quad_to_images(src, images_dir, quad)`：读图 → 角点夹取到图内 → 按**固定角色顺序
  信任、不几何重排**（否则旋转插图会被重标角点矫正成错向）建 Quad → warp_quad → 存 manual_N.jpg。
  显式动作失败要暴露：读图失败 ValueError→404、退化 `DegenerateQuadError`→400、写盘 OSError→500。
- schemas：`CropPoint{x,y}` + `CropQuad{tl,tr,br,bl}`；`CropFigureRequest.box` 改可选 + 加 `quad`。
- 路由：quad 优先 / box 次之 / 皆空 400；新错误码 `INVALID_CROP_REGION`。抽 `_crop_figure_sync`
  helper 降复杂度（C901）。

**前端**：
- 新 `QuadCropEditor`：图 + 4 个固定角色（tl/tr/br/bl）可拖角点 + SVG 叠加（evenodd 镂空压暗外区 +
  描边四边形），复用 CropEditor 的指针捕获模式。
- `FigureCropDialog`：模式开关；切到四角时用当前矩形框作初始四角（boxToQuad）；按模式发 box 或 quad。
- schemas.ts/client.ts：CropQuad 类型、cropFigure body box?/quad?；i18n 三语 figureCrop.modeRect/
  modeQuad/quadHint + errors.api.invalid_crop_region；App.css quad-editor 样式。

**验证**：mypy --strict（68 文件）/ ruff / 前端 typecheck+lint 全绿；后端 +6 测试（warp_quad 旋转矫正
确定性断言"旋转白方块→正视白方块白占比>0.9" + 退化→None；路由 quad 路径 / quad 优先于 box / 皆空 400 /
退化 quad 400），前端 +5（QuadCropEditor 角点定位 + polygon 点序；对话框切四角模式确认带 quad 非 box）。
透视变换正确性由 warp_quad 单测覆盖（核心逻辑风险）；交互拖拽 / 真实插图视觉验证需完整栈，留待实测。


## 2026-06-09 - 裁剪对话框铺满窗口 + 实时矫正预览

**背景**：裁剪编辑器原限 520px 偏小；矫正效果要确认后才看得到。要求两栏：编辑器铺满 +
右侧实时渲染矫正结果（随拖动更新）。纯前端。

**实时预览（核心）**：四角校正的预览需要真·透视变换，且要实时——用 CSS `matrix3d`（4 点单应性）
让 GPU 变换，免后端往返。
- 新 `features/task/perspective.ts`：经典 4 点投影标定（adjugate / basisToPoints / general2DProjection），
  `quadToRectProjection(tl,tr,br,bl,w,h)` 求把源图四边形映射到正矩形的 3×3 投影矩阵，`matrix3dFromQuad`
  转成 CSS matrix3d 列主序字符串。方向与后端 `warp_quad` 一致（源四边形 → 正矩形）。
- 新 `RectifiedPreview`：按四边形边长算输出宽高 → 等比缩放进预览框 → `<img>` 按源图自然尺寸渲染 +
  `transform-origin:0 0` + matrix3d，容器 overflow:hidden 裁出正视结果。矩形 / 四角共用（矩形传由框
  生成的轴对齐四边形，退化为纯裁剪）。

**铺满 + 两栏**：`FigureCropDialog` 编辑区改 `.figure-crop-stage` 两栏（编辑器 flex:1 铺满 + 右侧
预览），窄屏 flex-wrap 堆叠；对话框 `width: min(640→1080px, 96vw)`；`.figure-crop-canvas .crop-editor/
.quad-editor` 去 520px 上限（只在对话框内覆盖，不动 CropPanel 建任务页）。编辑器 scale 仍按
`naturalWidth/clientWidth`（图 width:100% 不 letterbox，列变宽则换算更细，math 仍成立）。

**验证**：前端 typecheck/lint 全绿，全量 108 测试通过；+6（perspective 4 角精确映射 round-trip /
轴对齐中点 / matrix3d 16 数有限；RectifiedPreview 套 matrix3d+自然尺寸 / 退化空框；对话框加载后出预览框）。
**matrix3d 的 CSS 列主序排布 + 套在自然尺寸 img 上**是最易错处、jsdom 测不了真实渲染，需完整栈眼检；
投影数学本身已由 round-trip 单测兜死。


## 2026-06-11 - 重做裁剪缩放联动：原图随框缩放铺开，移除独立预览窗

**背景**：上一笔"两栏实时矫正预览"被否决——用户要的是**原图随裁剪框缩放、在窗口内铺开**，
而非旁边再开一个窗口渲染结果。交互拍板：拖动中视图稳定，**松手后自动缩放**（平滑过渡）。

**方案**：单一画面 + 缩放视口。
- 新 `features/task/cropFit.ts`（纯几何）：`fitRegion(vw,vh,iw,ih,region)` 算内容层变换——
  整图适配视口的基准尺寸（baseWidth/Height）+ zoom（框铺满视口 78%，下限 1、上限 2 CSS px/源
  像素防模糊放大）+ 平移（框中心对准视口中心，夹取不露空）；`quadBBox` 取四点外接框。
- `FigureCropDialog`：编辑器包进 `.figure-crop-viewport`（固定高 min(58vh,680px)、overflow
  hidden）+ `.figure-crop-zoom` 内容层（宽高=基准尺寸，translate+scale 内联，transition
  0.25s 平滑落位）。图加载 / 切模式 / 拖拽松手 / 窗口 resize 时 refit。
- `CropEditor`/`QuadCropEditor`：加可选 `onDragEnd`（pointerUp 时回调）；指针换算
  `clientWidth` → `getBoundingClientRect().width`（计入外层 transform scale，CropPanel 不受影响）。
- 手柄/框线反缩放：内容层写 CSS 变量 `--crop-zoom`，手柄 `scale(1/z)`、box 边框
  `calc(2px/z)`、quad 描边 `stroke-width calc(2/z)`——放大后视觉尺寸恒定（新增
  `types/css-vars.d.ts` 声明合并允许 style 写 `--xxx`，免 as 断言）。
- **删除** `RectifiedPreview` / `perspective.ts` 及其测试、i18n previewLabel、两栏 CSS（保留
  价值被否决，按减熵原则连根清）。

**验证**：typecheck/lint 全绿，110 测试通过（-8 预览/perspective，+7 cropFit 纯函数：整图
zoom=1 居中 / 小框中心对准 / 封顶 2/s0 / 贴边夹取 / 短维度居中 / 非法尺寸 undefined；对话框用例改
断言视口内出编辑器且无 .figure-crop-preview）。**真实浏览器 Playwright 实测**（真任务 c5cee22a）：
初始 scale=1.300（=0.78/0.6 设计值）→ 收框松手 2.891，框占视口 78%、中心偏差 <0.1px，手柄恒
14/16px；四角模式切换保位、外扩角点松手回落 2.32，描边视觉 ≈2px（calc 与祖先 scale 相乘正确）。


## 2026-06-11 - 编辑模式源图随文本同步滚动

**背景**：预览模式左侧源图栏随 markdown 滚动连续同步（usePreviewScrollSync + data-page 锚点），
编辑模式此前被显式禁用（rightScrollEl 仅预览容器）。要求编辑模式也支持同款图随文滚。

**方案**（复用现有机制，纯接线）：
- `MarkdownWysiwygEditor` 新增可选 prop `onScrollContainerChange?: (el?) => void`：编辑器就绪后
  把滚动容器（`.wysiwyg-editor-content`，内含 PageAnchor 渲染的 `[data-page]` 锚点）回调给外层，
  卸载时无参调用清空解绑。
- `DocCodePreview`：新增 `editorScrollEl` state 接住容器，加第二路
  `usePreviewScrollSync(leftScrollEl, editorScrollEl, editMode && …)`——与预览那路
  （`!editMode && …`）互斥启用，同一锚点连续映射策略，手感一致。进入编辑时
  initialPagePosition 落位的程序化滚动会顺带把源图栏对齐到位。

**验证**：typecheck/lint 全绿，110 测试通过（同步引擎已有 useScrollSync.test.ts 覆盖，本次为
纯接线 + 真浏览器实测）。Playwright 实测（真任务 c5cee22a，两侧各 20 锚点）：编辑器滚 9000→
左栏跟到 3850、滚 20000→7513；反向左栏回 0→编辑器跟到 320；两侧视口中心 page key 一致
（DSC07965.JPG）；切回预览模式原同步回归正常。console 仅既有 files-index 404 探测与 tiptap
duplicate link 警告，与本次无关。


## 2026-06-11 - content_crop 鲁棒化：相对核 + 质量选段 + 歧义守卫

**背景**：用户问"侧栏裁剪对宽度不一/数目不一是否鲁棒，还是只能处理当前样本"。系统性合成
实验（侧栏数目/宽度/沟壑/分隔线/偏心/分辨率/深色）+ 36 张真实原图证实三个样本调校假设：
固定像素核分辨率耦合（低分辨率沟壑被填平，100px 沟壑桥接成 ratio 0.89 误当正文）、硬中心
先验偏拍时选错列可丢整列正文、沟壑分隔线桥接侧栏。用户拍板直接修。

**改造**（`processing/content_crop.py`，详见 doc-content-crop.md §12）：
- 膨胀/平滑核按图宽等比（0.0345w / 0.007w），校准样本 w=3488 上与旧版严格等效——等效单次核
  是 (121,**5**) 不是 (121,3)：旧版 (61,3)×2 迭代纵向也膨胀 2px，核高少 1px 列段碎裂、右边界
  收窄 76–216px（回归实测踩坑）。
- 选段 = 质量(投影积分) × 中心距离衰减，替代硬中心先验+最宽 fallback；修复偏拍选错列。
- 歧义守卫：选中段不含画面中心且有 ≥0.25× 质量更靠中心的竞争段 → None 放行（宁可不裁）。
- **分隔线"二值图减除细竖线"方案已证伪弃用**：真实正文内部靠表格边框维持投影连续，删线拆
  正文（36 张回归 7 张劣化）；已在设计文档记"勿再尝试"。

**验证**：真实 36 张回归 35 张与旧版逐像素一致（±2%w），1 张（DSC07964 稀疏术语页）发现**旧版
真实误裁**——裁到左导航 [70,819] 丢全部正文，新守卫修复为放行（红框可视化实锤）。合成矩阵：
单/双/宽/窄侧栏、0.5×/1×/3× 分辨率、深色、偏拍+稀疏宽栏全 OK；窄沟壑 <5%w 从误裁变安全放行。
新增 TestRobustness 12 例参数化测试；mypy --strict 66 文件 / ruff / typos / 全量 1149 passed。


## 2026-06-11 - 裁剪面板 UI 四连修：入口 / 全黑 / 缩略图选图 / 源图预览

**背景**：用户实测反馈建任务"手动调整正文裁剪框"四个问题：入口不显眼（裸 checkbox 断行）、
打开后整页全黑、所有图全量列出（面板撑到 1.4 万 px）、选服务器图片时不知道选的是哪张。

**根因（全黑）**：`.crop-editor-box` 用 `box-shadow: 0 0 0 9999px rgba(0,0,0,.35)` 做框外
压暗且 `.crop-editor` 无裁剪——34 个编辑器同屏各叠一层全屏 35% 黑罩，(0.65)^34≈0 整页全黑。
**修复演进**：先加 `overflow:hidden` 裁 shadow → 实测裁掉贴边手柄外半（本面板框纵向整高，
上下手柄永远贴边，Playwright 角点命中测试抓到拖拽失效）→ 终版**弃 box-shadow，改框四周
4 块精确遮罩 div**（pointer-events:none），不叠加、不裁手柄。

**其余三项**：
- 入口：改与 LLM 精修/脱敏同款 `pii-section + toggle-switch` 区块（标题"正文裁剪"+开关+说明）；
  i18n `crop.toggle` → `crop.title`/`crop.desc` 三语。
- 面板：CropPanel 重构为"横向滚动缩略图条（lazy 加载）+ 单图编辑器（同屏只挂一个）"，
  面板高度 14517px → 819px；编辑器放宽 min(860px,100%)；显示 `i / N · 文件名`。
- 源图预览：SourcePicker 服务器浏览加右侧预览栏（复用 GET /crop/image），点选文件即渲染
  该图 + 文件名，navigate 时清空；列表+预览两栏 flex，窄屏堆叠。

**验证**（Playwright 全流程实测）：文件点选预览实图加载 ✓；开关区块与精修一致 ✓；面板 34
缩略图 + 单编辑器、图不黑 ✓；缩略图切换 1/34→5/34 换图保框 ✓；拖 e 手柄 363→263 生效、
se 角点 elementFromPoint 命中 handle ✓；重截插图对话框回归（4 遮罩+8 手柄、压暗一致）✓。
typecheck/lint 全绿，110 测试通过。


## 2026-06-11 - 裁剪面板补充：上一张 / 下一张切换键

CropPanel 编辑器上方加导航条：`‹ 上一张`｜`i / N · 文件名`（居中）｜`下一张 ›`，到边界禁用
不回绕；切图（按钮或缩略图）后激活缩略图自动 `scrollIntoView` 滚进可视区。i18n 三语
crop.prev/next。Playwright 实测：首张 prev 禁用、连点 next 至 6/34、回退 5/34、激活缩略图
始终可见；typecheck/lint 0 错，110 测试通过。


## 2026-06-11 - 裁剪面板：侧边切换键 + 任务级删除图片（exclude_images）

**侧边切换键**：上一张/下一张从标题行移到图框左右两侧纵向居中（.crop-stage flex 三列：
‹ 键 | 编辑器 | › 键），到边界禁用；标题行改为"i / N · 文件名 + ✕ 删除此图"。

**删除图片（核心：任务级排除，绝不动磁盘源文件）**：
- 后端：`OCRConfig.exclude_images: list[str]`（相对根 image_dir，与 crop_boxes 同 key 空间）——
  挂 OCR 配置使请求合成（model_copy）/DB 持久化/resume 全部复用现有机制零迁移。
  `resolve_excluded_paths`（拒绝 `..`/绝对路径越界 key；**不 resolve 软链**——stage 目录源图
  是外部软链，resolve 会越界判废，与 scan_images 未 resolve 路径同构比对）；process_tree 根目录
  解析后经 _process_leaf/process_many 下传 `exclude_abs`，`_scan_task_images` 统一扫描+过滤
  （直调场景按本目录自行解析）；剩余为空的叶子目录整个跳过，全空报"图片已全部被排除"。
  `_apply_requested_crop` 跳过被排除图（排除是任务级的，不该就地预裁剪其磁盘文件）。
- 前端：CropPanel 改列出**全部**图（无框图纯预览+提示"不裁剪仍可删除"）；✕ 删除当前图→
  选中位移到下一张（末张前移）；缩略图条下"已排除 N 张（点击文件名恢复）"清单；
  框上报自动剔除被删图。TaskForm `cropExcluded` state → 提交并入 `ocr.exclude_images`
  （exclude 单独存在也会触发 ocr 覆盖块）；关开关清空。client/useTaskRunner 类型透传。

**验证**：后端 mypy --strict/ruff 全绿，新增 tests/pipeline/test_exclude_images.py 5 例（解析
正常/越界拒绝/空、软链身份保持、子目录 key 叶子比对），全量 1154 passed；前端 typecheck/lint
0 错、110 测试。Playwright E2E：侧键与图框纵向居中偏差 0px 且分居两侧；删 2 张→排除清单 2 项、
计数 36→34；恢复 1 张精确回滚选中；拦截建任务 POST 实测 payload `ocr.exclude_images` 只含未恢复
的 1 张、其框已从 crop_boxes 剔除（33=34-1）。


## 2026-06-12 - 缩放视口复用：输入图裁剪面板获得插图重截同款联动

**需求**：把重截插图对话框的"拖框松手 → 原图自动缩放铺开"效果复用到建任务的输入图裁剪面板。

**抽取共用组件 CropZoomViewport**（FigureCropDialog 内嵌视口逻辑外提）：固定尺寸视口 +
内容层 translate+scale（cropFit 纯几何）+ --crop-zoom 手柄反缩放 + resize 自动重算；
命令式 `refit(region)` 供外层拖拽松手/切模式触发；切图由外层换 key 重挂、initialRegion
挂载落位一次。FigureCropDialog 重构为调用方（删内部 view/refit/resize 逻辑，行为零变化）。

**关键几何坑——纵向整高框在 both 模式下 zoom 恒为 1**：正文框纵向取整高（content_crop
MVP），fitRegion 取两方向最小 → 高度项 0.78×vh/(图高×s0) ≡ 0.78 < 1 被 clamp 钉死，复用
后看不到任何放大。解法：fitRegion 加 `axis: "both"|"width"`，面板用**宽度主导**（框宽铺满
78%，纵向溢出由视口裁剪居中）——整高框上下边贴图边本无调整意义，核心操作的 e/w 手柄随
中心对齐始终可见；对话框保持 both 不变。

**验证**：typecheck/lint 0 错，111 测试（+1 width 模式：both 钉 1 vs width 1.95 + 水平中心
对齐 + 纵向夹取）。Playwright 实测：面板初始 scale 2.989（此前恒 1）→ 收框松手 3.456 →
切下一张重挂回 3.01，e/w 手柄视口内可见；对话框回归初始 1.300（0.78/0.6 设计值）→ 收框
1.562 → 切四角校正保位，与重构前行为一致。


## 2026-06-12 - 裁剪面板缩放回调：框完整可见填满窗口（width 模式否决回滚）

**用户反馈**：宽度主导铺开太大，纵向整高框的上下边整个溢出视口无法选中，过犹不及。

**回滚**：fitRegion 删 axis 参数恢复"两方向取最小、框始终完整可见"；CropZoomViewport 删
fitAxis prop；CropPanel 不再传 width。整高框 zoom 钳在 1 = 框纵向 100% 填满视口、水平居中
压暗——**这就是预期行为**，已在 fitRegion 注释 + 单测注释双处记"width 模式已被用户否决勿
重试"（替换原 width 用例为"钳 1 即满窗"断言）。

**验证**：typecheck/lint 0 错、111 测试；Playwright 实测 scale=1、框纵向填满 100% 且完整
可见（boxInVp）、上边手柄可选中向下拖 60px（裁页眉场景）生效。


## 2026-06-12 - 裁剪面板：无框图补人工裁剪选项

**用户反馈**："未检测到侧栏不裁剪"的图也需要人工裁剪入口（检测漏判 / 想顺手去页眉）。

- 无框图预览下方加「手动框选裁剪」：初始化居中 80% 宽 × 整高的框（与检测框同形态）进入
  编辑器+缩放视口，之后与有框图完全同链路（boxes 上报 → crop_boxes）。
- 对称加「不裁剪此图」（标题行，有框时显示）：移除该图框回到不裁剪状态——检测误检或手动
  框后悔都有退路，避免单向门。后端零改动（boxes 状态机天然支持增删）。
- i18n 三语 crop.addBox/removeBox，noBoxHint 改短句。

**验证**：typecheck/lint 0 错、111 测试。Playwright 实测（DSC07963——恰是歧义守卫放行的
稀疏术语页）：点手动框选→编辑器+视口出现、拖 e 手柄 -60px 生效；点不裁剪→回到纯预览+
入口按钮，闭环成立。


## 2026-06-12 - 修复手动裁剪框静默失效：废弃就地预裁剪，改任务级 OCRConfig.crop_boxes

**用户报障**：任务 8caabe3f 手动微调正文裁剪"没生效一样"，笔记本屏幕被当插图截进正文。
取证：14 张 NAS 原图全部仍全尺寸 → 手动框确实没应用。根因：NAS 是 CIFS 只读挂载，旧版
`apply_crop_boxes` 就地覆盖原图时 `cv2.imwrite` 失败返回 False 无检查 → **静默丢失**。

**修复**（详见 doc-content-crop.md §13）：手动框改任务级 `OCRConfig.crop_boxes`，OCR 前由
`crop_page_manual` 裁到任务输出目录，绝不写用户目录；`ImageOverrides`（排除+用户框）根入口
解析整体下传。一并根治：可写目录原图被覆盖毁坏（S4 遗留风险）、stage 软链源框静默跳过、
多目录任务 `_process_leaf` 漏传排除清单的隐藏 bug；手动框上下边（y0/y1）真正生效。
`apply_crop_boxes` 删除。前端零改动。

**验证**：mypy --strict 66 文件 / ruff 全绿，1159 passed（+crop_page_manual 3 例 +
resolve_crop_boxes/ImageOverrides 4 例，-apply_crop_boxes 2 例）。真实 E2E：软链 stage 2 张 +
手动框建任务（关精修）→ `.content_crop/DSC07963_crop.JPG` 精确 1500×1700（上下边生效）、
OCR 目录 `_crop_OCR`、NAS 原图完好 3488×2624。

**遗留说明**：用户报障里"笔记本屏幕被当插图"另一半原因是前景笔记本叠在正文列内、OCR 版面
模型把它判为 image 块——手动框生效后用户可收 y1 裁掉下方笔记本；纯靠算法的"插图块后过滤"
另行排期。

## 2026-06-13 - 堵 g++/gcc 诊断 LFI 残留面：`#import` / `#include_next`（#1d）

**背景**：#1/#1b/#1c 已堵住直接 #include LFI、传递性兄弟头、宏 include、非 UTF-8 头旁路。
ultrareview 复审指出仍剩一个同类高危：C/C++ 中和逻辑只认 `#include`，真实 gcc 同样处理
`#import "/x"` 与 `#include_next "/x"`（按路径读文件并回显内容），sentinel 复现 LFI 仍成立。

**修复**（`processing/code_diagnostics.py`，详见 known-issues.md「#1d」）：把读文件预处理指令集合
从 `include` 扩到 `include | include_next | import`。`_C_INCLUDE_DIRECTIVE_RE` 与 `_C_INCLUDE_RE`
两条正则同步扩展，`\b` 词边界确保 `#define IMPORT` / `#includex` 不误命中。中和策略不变：
绝对/越级字面量中和、非字面量目标一律中和。相对名 `#include_next` 只命中受控影子树 `-I`，非 LFI 升级。

**验证**：mypy --strict / ruff / typos 全绿；`TestUnsafeIncludeNeutralization` 40 例过（含真实 gcc
端到端 import/include_next × c/cpp 无泄漏 e2e），`test_code_diagnostics.py` 60 例全过。临时还原旧正则
复现 4 例失败，证明回归测试有效拦截。

**遗留**：security_audit_2026_06_13 清单里的 High（paddle_python exec / SSRF / output_dir rmtree /
默认放行鉴权 / PII 上云脱敏绕过 / api_key 明文入库）尚未处理，另行排期。

## 2026-06-13 - 安全审查 #35：默认放行鉴权 → fail-closed 自动生成 token + bind 守卫

**背景**：security_audit High #35——未配 `DOCRESTORE_API_TOKEN` 即完全放行，叠加默认
`BACKEND_HOST=0.0.0.0` → 开箱全网未授权可达，放大同批 RCE/SSRF/rmtree/PII 面。这是安全批次
（LFI 已 PR #51 进 dev）的第一项 High 修复，从干净 dev 开 `bugfix/35-fail-closed-auth`。

**设计偏离（用户确认）**：issue 原方案「仅绑 loopback 或拒启」会挡掉「桌面服务 + 手机配对」方向的
手机端（手机需 LAN/远程够到桌面）。改为等价或更强的 fail-closed：默认自动生成持久 device token、
始终强制校验、永不裸奔；loopback-only 仅保留为 insecure 逃生口的约束。详见 deployment.md §3.5。

**改动**：
- `auth.py`：`configure_auth_from_env()` 三选一（显式 token / insecure 逃生口 / 默认自动生成持久
  token，`secrets.token_urlsafe(32)`，跨平台配置目录 + POSIX 0600）；`enforce_bind_safety()`
  insecure+非环回拒启；保留底层 `configure_auth(token)` 不破坏现有测试。
- `app.py::create_app`：接入解析层 + bind 守卫；可选 `DOCRESTORE_CORS_ORIGINS` allowlist（默认空）。
- `start.sh`：默认 host 0.0.0.0 → 127.0.0.1；export `DOCRESTORE_BIND_HOST`。
- 设计文档 `deployment.md` §3.5「鉴权与网络暴露」（三种 token 模式 + bind 守卫 + CORS + 偏离说明）。

**验证**：`tests/api/test_auth.py` 19 passed（+11 新例：token 三来源 + bind 守卫）；`create_app()`
三路集成冒烟过（显式起 / insecure+0.0.0.0 拒启 / 默认自动生成落地）；mypy --strict + ruff + typos
全绿，tests/api 132 passed 9 skipped。详见 known-issues.md「#35」。

**遗留**：High 余项 #32/#33（paddle_python RCE + api_base SSRF，同根因，建议同一 PR）、#34
（output_dir rmtree）、#36（PII 绕过）、#37（api_key 明文）；手机配对完整传输层（二维码 + mesh/
中继）待客户端形态敲定后单独设计。

## 2026-06-13 - 安全审查 #32+#33：请求级覆盖基础设施字段 → RCE + SSRF 根治

**主题**：堵住「创建任务请求体覆盖基础设施字段」这条攻击链——`paddle_python` 任意二进制执行（RCE，
#32）、`paddle_server_url` / `llm.api_base` 指向攻击者/内网（SSRF + 数据外泄，#33）。同根因（请求级
`model_copy` 不区分业务/基础设施字段），一个 PR 修。分支 `bugfix/32-33-request-override-rce-ssrf` off dev。

**改动**：
- `api/schemas.py`：`OCRConfigRequest` 删 `paddle_python` / `paddle_server_url` /
  `paddle_server_model_name`（基础设施字段不再暴露给请求；pydantic 默认丢弃；前端零引用）。
- `api/routes.py`：新增 `_OCR_INFRA_OVERRIDE_DENY` denylist，`_resolve_ocr_config` 合成生效配置时
  二次剔除解释器/worker 脚本/服务地址（防 schema 回归）；`create_task` 对请求级 `llm.api_base` 过
  SSRF 守卫（`to_thread` 包 DNS），失败 `400 LLM_API_BASE_REJECTED` 不建任务。
- `api/url_guard.py`（新）：`validate_outbound_api_base`——仅 http/https；解析 host 全部 IP，私网/
  链路本地(含元数据 169.254)/保留/多播/未指定拒；**环回放行**（本地 LLM）；IPv4-mapped 旁路按内嵌
  IPv4 判定；可选 `DOCRESTORE_LLM_API_BASE_ALLOWLIST` host 白名单逃生口（命中即放行，含内网中转站）。
- `api/errors.py`：新增 `LLM_API_BASE_REJECTED` 错误码；前端 i18n 三 locale 同步。
- 设计文档 `deployment.md` §3.6「请求级配置覆盖安全」+ `DOCRESTORE_LLM_API_BASE_ALLOWLIST` env 表。

**验证**：新增 `tests/api/test_url_guard.py`（21 例）+ `tests/api/test_override_security.py`（12 例）；
tests/api + tests/llm 共 **312 passed 10 skipped**；mypy --strict + ruff + typos 全绿；前端本地
`tsc -b` + eslint 通过（hook 的 npx 工具链误报已用项目本地链复核）。详见 known-issues.md「#32 / #33」。

**偏离说明**：issue #33 写「连环回一起拦」，但本地 LLM（provider=local）合法 api_base 即
`http://localhost:11434/v1`，照搬误杀该功能 → 环回放行（高价值目标元数据/内网横向仍拦），LAN
本地 LLM 走白名单。**残留**：DNS rebinding 未防（需 connect 级 IP pin，过度工程暂不做）。

**遗留**：High 余项 #34（output_dir rmtree）、#37（api_key 明文）、#36（PII 绕过，工作量最大）按序推进，
各开 `bugfix/{N}-...` off 最新 dev；整批安全 issue 进 dev 后用一个 release PR 收口 dev→main。

## 2026-06-13 - #32/#33 自查跟进：覆盖 denylist→allowlist 硬化（PR #54）

**背景**：#32/#33 落地后自查 sink 兜底，发现 denylist `_OCR_INFRA_OVERRIDE_DENY` 不完整——漏列
`paddle_server_host` / `paddle_server_port`（与已覆盖的 `paddle_server_url` 同为 SSRF 出站目标，
`build_default_paddle_server_url()` 用 host:port 拼地址）、`model_path`（vLLM 任意路径加载权重 →
pickle 潜在 RCE）、`paddle_server_api_version`。**当前不可利用**（这些字段不在 `OCRConfigRequest`
schema），但 denylist 的职责正是兜未来 schema 误改，漏列给了「已完整」的假象。

**修复**（`bugfix/ocr-override-allowlist` → PR #54 rebase 合 dev `b37f135`）：
- `routes.py`：`_OCR_INFRA_OVERRIDE_DENY` 翻成 allowlist `_OCR_SAFE_OVERRIDE_ALLOW`，
  `_resolve_ocr_config` 过滤条件反向（`key in allowlist`）。默认拒绝、只放行 5 个业务字段
  （`model`/`gpu_id`/`exclude_images`/`paddle_pipeline`/`paddle_ocr_timeout`），对 schema 漂移免疫。
- `schemas.py`：`OCRConfigRequest` docstring 同步（新增字段须登记 allowlist，否则请求级覆盖静默丢弃）。
- 测试：危险字段清单补全 host/port/model_path 等同类项并断言**均不在 allowlist**；新增 **allowlist 与
  `OCRConfigRequest` 字段集恒等**断言（schema 新增字段忘登记即失败）；`test_override_security` 扩到 18 例。
- 文档：`deployment.md` §3.6 措辞同步 + 补「**设了白名单后环回不再自动放行**」UX 警告；
  `known-issues.md`「#32/#33」记录硬化与教训。

**验证**：`test_url_guard`(21) + `test_override_security`(18) = 40 passed；tests/api + tests/llm
**318 passed 10 skipped**；mypy --strict + ruff + typos 全绿（pre-commit Passed）。

**教训**：allowlist（默认拒绝、只放行已知安全字段）优于 denylist（逐一枚举危险字段）——后者总会漏同类
字段。dev 现领先 main **7 个 commit**（4 LFI + #35 + #32/#33 + 本次硬化）。


## 2026-06-13 - 安全审查 #34：output_dir 无边界 → DELETE 任意目录删除根治

**背景**：六分区安全审查 High 项 #34。`output_dir` 请求级原样带入，删除任务时
`shutil.rmtree(output_dir, ignore_errors=True)`。构造非法 `image_dir`（任务快速进 FAILED 终态）+
`output_dir=/home/user/work`，`DELETE /tasks/{id}` 即递归删掉整棵工作区、静默不可逆；叠加 #35（默认放行
鉴权）= 未授权可达。与 #32/#33 同类：基础设施级请求可控量无边界。

**修复**（`bugfix/34-output-dir-boundary`，新增 `pipeline/path_guard.py`，两道防线）：
- **受信工作根** `resolve_work_root()`：默认系统临时目录（默认输出 `{tempdir}/docrestore_{id}` 的父），
  env `DOCRESTORE_WORK_ROOT` 拓宽（持久化产物逃生口，镜像 #33 白名单 env）。
- **建任务准入** `routes._resolve_output_dir`：空串归一 None 走安全默认；显式值过 `validate_output_dir`——
  `resolve()` 折叠 `..` / 符号链接后须严格落工作根下（≠ 根本身），越界 `400 OUTPUT_DIR_REJECTED` 不建任务。
  抽成 helper 是因内联校验把 `create_task` 圈复杂度顶到 12 > 10（ruff C901）。
- **删除 sink 二次校验** `delete_task`：rmtree 前过 `output_dir_within_root`（TOCTOU 防御：历史越界任务 /
  DB 篡改 / 漏接路径）——越界拒删、绝不触碰目录、任务留列表让用户察觉。
- `errors.py` 新增 `OUTPUT_DIR_REJECTED` + 三语 i18n。

**明确判定**：`image_dir` 不约束（只读输入、全链路从不被删，合法指向 NAS 外部只读路径，加边界反而误杀）；
唯一危险 rmtree sink 就 `output_dir`（`upload_dir` / `stage_dir` 均服务端 `mkdtemp` 天然受信）。

**验证**：新增 `tests/api/test_output_dir_boundary.py`（17 例）+ `test_task_manager.py::TestDeleteTaskBoundary`
（2 例）。tests/api + tests/pipeline 全量 **425 passed 17 skipped** + mypy --strict + ruff + typos 全绿
（pre-commit Passed）。`deployment.md` §3.7 新增 + `known-issues.md` #34 条目。

**教训**：请求级可控量落到 rmtree / 写 / exec 等 sink，先锚定受信根再做 resolve 后严格子路径校验，sink 处
二次校验防 TOCTOU。dev 领先 main **9 个 commit**（前 8 + 本次 #34）；High 余 **#36 / #37**，整批进 dev 后
一个 release PR 收口 dev→main。

## 2026-06-14 - 安全审查 #37：api_key 明文入库 → 落库排除 + 水合回填 + 存量清洗

**问题**：`database.py::insert_task` 把含 `api_key` 的 `LLMConfig` 整体 `model_dump_json()` 落 `tasks.llm`
列，明文凭据随 DB 文件 / 备份 / 快照长期留存（#37，High）。

**修复**（`bugfix/37-api-key-plaintext`，三处）：
- **落库排除**：`insert_task` → `model_dump_json(exclude={"api_key"})`。审计确认 `LLMConfig.api_key` 是
  `config.py` 唯一凭据字段（OCR / PII / code / ppt 无），只锁它。
- **水合回填**：新增 `llm/credentials.py::refill_api_key_from_env`（仅当 key 空才从 `DOCRESTORE_LLM_API_KEY`
  回填，`model_copy` 不覆盖显式 key / 不原地改）；两个水合点 `load_persisted_tasks` / `get_task_async` 统一
  过它 → resume 走的 `task.llm` 运行期可用。环境变量名常量与 `app.py` 启动回填共用。
- **存量清洗**：`initialize` 阶段 `_scrub_persisted_api_keys` 抹历史行明文 key（幂等、容错损坏 JSON）。

**resume 契约**：key 不再持久化 → resume / 重启依赖环境变量回填，运维须把云端 key 配在环境。

**验证**：`test_database.py`（落库 raw 无 key / 清洗存量 / 幂等容错）+ `test_credentials.py`（4 例）+
`test_task_manager.py`（端到端水合回填）。受影响模块全绿（persistence + llm + pipeline 69 passed、
api 189 passed 9 skipped）+ mypy --strict + ruff + typos。`deployment.md` §3.4 补凭据持久化小节 +
`known-issues.md` #37 条目。

**教训**：持久化配置快照必须剔除凭据字段（`exclude`），凭据走环境运行期回填；存量数据补一次性清洗，否则
只修新写入、老泄漏仍在。dev 领先 main **10 个 commit**（前 9 + 本次 #37）；**High 余 #36**（PII 上云前脱敏
被绕过，工作量最大），整批进 dev 后一个 release PR 收口 dev→main。

## 2026-06-14 - 安全审查 #36：PII 上云前脱敏被多路绕过（文档/代码/PPT 全审）

**问题**（#36，High，最后一个 High）：「上云前脱敏」承诺被三条路径绕过，标准部署（启动级 `pii.enable=False`、
前端单次任务开 PII 走**请求级** `pii_cfg`）下用户以为开了 PII 实则多路失效：
- **①** 代码模式 `_redact_code_pii` 把**原始** header 拼接后 `detect_pii_entities(combined)` 裸送云端，结构化
  PII 的 regex 脱敏在该云端调用之后才执行。
- **②** `_finalize_single_doc`(:2177) / `_fill_one_gap`(:3047) 读 `self._config.pii`（默认 False）而非请求级
  `pii_cfg` → gap-fill re-OCR 文本（绕过 producer 逐页 regex 的全新文本）+ 最终输出实体兜底恒不脱敏。
- **③** 代码 prompt 的 `file_path` / `related_snippets`（含外部 `context_root` 片段）/ `path_candidates` /
  `diagnostics`（g++ `summary` 回显源码行）未脱敏随 prompt 外发。

**修复**（`bugfix/36-pii-cloud-redaction-bypass`）：
- **①**：拼 `combined` 前先对每个 header `redact_regex_only`，再送检；人名仍保留供实体检测。
- **②**：`pii_cfg` 一路透传 `_stream_process → _finalize_single_doc → _maybe_fill_gaps → _fill_gaps →
  _fill_one_gap`，:2177 / :3047 改用请求级配置，禁止回落 `self._config.pii`。
- **③**：`_make_regex_redactor(pii_cfg)` 建 `redact_regex_only` 函数下传 `CodeLLMRefiner` /
  `DiagnosticCodeRepairer` / `CodeConsistencyAuditor`；在 `json.dumps` **之前**对四类字段按字段脱敏（先脱后
  序列化 → 占位符引号被 json 转义，绝不破坏 JSON）；snippets / path / 诊断只 regex 不做实体替换（防误伤标识符）。

**PPT 模式经全审为干净**：`_ppt_pipeline` 自 §9 起即正确透传 `pii_cfg` + producer 逐页 regex + 每页精修前
`redact_snippet` + 组装兜底 + fail-closed，无误读，本次不改（已核验，不遗漏）。

**验证**：5 个新增/强化回归测试覆盖 ①②③（含 ② 最终输出「回退 bug 必失败」反验证：临时还原 :2177 为
`self._config.pii` 后该测试确失败）+ 对照「未开 PII 不脱」；PII + 代码模式相关 **140 passed**，全量
**1296 passed 41 skipped**（3 个 DeepSeek 失败为本机未配 OCR python 路径的既有环境问题，stash 后净树同样失败，
与本次无关）。mypy --strict + ruff + typos 全绿（pre-commit Passed）。`privacy.md` §10 新增设计 +
`known-issues.md` #36 条目。

**教训**：「上云前脱敏」须把请求级配置贯穿每个云端 sink（深层 helper 不回落启动默认）、脱敏必须在拼 prompt /
送检之前（顺序写反等于没脱）、覆盖所有进 prompt 的字段（路径 / 外部片段 / 诊断同样外发）；结构化字段脱敏放在
`json.dumps` 之前，序列化层兜住占位符转义。dev 领先 main **11 个 commit**（前 10 + 本次 #36）；**6 个 High
安全 issue（#32–#37）全部修复进 dev**，下一步整批一个 release PR 收口 dev→main（届时 `Fixes #N` 自动关闭）。

## 2026-06-14 — PII 脱敏统一重构 S1（PIIGuard 抽取 + 收口，行为不变）

**背景**：#36 修复后用户提「文档/代码/PPT 三模式统一 PII 路径，不要分模式管理」→ 设计文档
`docs/zh/backend/pii-unification.md`（已确认）：统一到一个 `PIIGuard`；结构化 PII 文档/PPT 前置、代码
header `full` + body `tokens_only`；人名/机构名改本地 NER。分步 S1→S2→S3→S4，分支 `feature/pii-unify`。

**S1a**（commit `5efa655`）：新建 `backend/docrestore/privacy/guard.py::PIIGuard`——`redact_structured`
（= 现 `redact_regex_only`）+ `redact_for_cloud`（= 现 `redact_snippet`），`profile="full"` 逐字节包住现
行为，`profile="tokens_only"` 留 S2（显式 NotImplementedError）。`tests/privacy/test_guard.py` 6 个等价性
单测证明 guard == `PIIRedactor`（逐字节）。

**S1b**（commit `62ea9d5`）：`pipeline.py` 所有脱敏调用点收口到 guard——producer 逐页 / 段精修 / gap-fill /
finalize 输出兜底 / `_redact_code_pii`（header+body）/ PPT 每页；线程态形参 `redactor: PIIRedactor|None`
改名 `guard: PIIGuard|None`（`_try_extract_and_refine` / `_refine_segment_with_cache`）。改完 `pipeline.py`
**零**直接构造 `PIIRedactor` / 直调 `redact_regex_only` / `redact_snippet`。`_make_regex_redactor` 暂留
（S2 删）内部改走 guard；`test_entity_redaction.py` 2 处直调 helper 随形参改名同步更新。

**验证**：脱敏链路 157 + `pipeline`/`llm`/`api` 582 测试全绿；mypy/ruff/typos 干净（pre-commit Passed；
`ocr/ngram_filter.py`+`ocr/preprocessor.py` 3 处 torch Tensor 子类型告警为既有，另排）。**行为零变化**。

**下一步**：S1（收口）完成 → **S2**（代码 header `full` / body `tokens_only` 分档 + 新增 `tokens_only`
正则原语 + 删 `_make_regex_redactor`，**行为变更**：正文不再被全量正则改坏 `password=expr`）；S3 本地 NER
单独里程碑。`feature/pii-unify` 暂未进 dev。

## 2026-06-14 — PII 统一 S2（代码正文降 tokens_only，行为变更）

**变更**：代码**正文 body** 的结构化脱敏从 `full`（全量正则）降为 `tokens_only`——仅高置信密钥 token
（`sk-`/`gh?_`/`AKIA`/JWT）+ 自定义词，**不再跑** KV/手机/邮箱/卡/host/url 全量正则。核心收益：正文不再
被改坏（`password = get_secret()` 右侧不再被 KV 正则吞成 `[凭据]`），硬编码 `sk-`/`AKIA` 密钥仍被拦。
代价（用户「稳一点」取舍）：正文里的非 token PII（邮箱/手机/字面量密码）不再脱。

**范围决策（§9.5，2026-06-14 用户确认「只降正文」）**：仅代码 body 降档；代码**头部注释**仍 `full`；代码
**prompt 字段**（`file_path`/`related_snippets`/`path_candidates`/`diagnostics`）**保持 `full`**——不削弱
#36 vector ③ 的 PII 保护，`_make_regex_redactor` **保留**（不删，原计划的「删/并入」否决）；文档/PPT 正文
不变（仍 `full`）。

**落地**：
- `patterns.py`：新增 `redact_tokens_only_pii`（仅 `_TOKEN_FORMAT_RE`，受 `redact_credential` 开关）。
- `redactor.py`：新增 `PIIRedactor.redact_tokens_only`（token 原语 + 自定义词，无实体替换）。
- `guard.py`：`profile="tokens_only"` 落地（`redact_structured`/`redact_for_cloud` 删 NotImplementedError）。
- `pipeline.py`：`_redact_code_pii` body 行改 `redact_structured(body, profile="tokens_only")`（唯一行为改动）。

**验证**：privacy + 代码 PII + #36 回归 **141 passed**（含 #36 prompt 字段 full 的
`test_redact_masks_prompt_fields` 仍绿，证明 vector ③ 未削弱）+ 新增 tokens_only 单测（patterns/redactor/
guard）覆盖「token 脱 / KV 代码不改坏 / 手机邮箱不脱 / 开关关闭」；`pipeline`/`llm`/`api` **582 全绿**；
mypy/ruff/typos 干净。

**下一步**：S3 本地 NER（LAC+GLiNER benchmark，本地优先）单独里程碑。`feature/pii-unify` 累计
S1a+S1b+S2，暂未进 dev。

## 2026-06-14 — PII 统一 S3 本地 NER 后端（选 spaCy；GLiNER/LAC 弃用）

**方向**：人名/机构名检测从云端 LLM 改本地 NER，兑现「名字不出本机」。动手前调研推翻 §9 原定
「LAC+GLiNER benchmark」——**GLiNER 弃用**（硬依赖 `transformers≥4.51.3` 撞 vllm/DeepSeek-OCR 锁定的
`4.46.3`，装上破坏 OCR 环境）、**LAC 弃用**（2021 停更 + paddle 强耦合）；**选 spaCy CNN**（`zh/en_core_web_md`，
禁 `trf`）零 torch/transformers 不撞 OCR venv。用户决策：双模默认 + 报错→提示→一键环境配置（点确认自动装）。
设计文档 `docs/zh/backend/pii-local-ner.md`（已确认）。

**落地（分支 `feature/pii-unify-s3` off dev）**：
- **S3.1** `privacy/ner.py`：`SpacyEntityDetector`（进程级惰性单例，PERSON/ORG 并集去重）+ `probe_availability`
  廉价探测（`find_spec` 不加载模型）+ `LocalEntityDetector` 协议 + `NERUnavailableError`。
- **S3.2** `PIIGuard.detect_entities` + `PIIConfig.ner_backend(spacy|none)`/`ner_models`。
- **S3.3** Pipeline 5 处检测改 `guard.detect_entities`（去 llm 依赖 + `asyncio.to_thread` 卸载阻塞）；
  `_should_block_cloud` 补 `ner_backend==none` 短路；`_redact_code_pii` 去 refiner 参数。
- **S3.4a** `GET /ner/status` + 任务创建 fail-fast 400 `NER_BACKEND_UNAVAILABLE`（`remediable=true`）。
- **S3.4b** `NERSetupManager` 一键装包子进程（pip/spacy download 进当前 venv 免重启，concurrency 全规范
  + 模型名白名单）+ `POST /ner/setup`/`GET /ner/setup/status`，挂 lifespan shutdown。

**验证**：pipeline+privacy **328 passed**；api **204 passed**（含 ner 端点 15 例）；全量 **1327 passed**
（3 个 DeepSeek 失败为 pre-existing 环境缺失，`git stash` 验证基线同样失败，非本次回归）；mypy/ruff/typos 干净。

**下一步**：S3.5 前端一键配置 UX（截图验证）/ S3.6 `setup_ner.sh` + benchmark 留证（需装 spaCy 跑）/
S3.7 文档收尾 + PR base dev。云端 `detect_pii_entities` 暂留待 S4 清理。

## 2026-06-14 — PII 统一 S3.5 前端 NER 一键配置 UX（commit `b70dd01`）

**落地**：TaskForm 开启隐私脱敏后探测本地 NER 并就地补环境（人名/机构名脱敏依赖本地模型，数据不出本机）。
- `client.ts` 增 `getNerStatus`/`startNerSetup`/`getNerSetupStatus`；`schemas.ts` 两 zod schema（`NerStatusResponse`/`NerSetupStatusResponse`）。
- `TaskForm.tsx`：开 PII → `GET /ner/status`；`available=false` 时内联告警 + 缺失模型列表 + 「一键配置本地 NER 环境」按钮，**并禁止提交**（与后端 fail-fast 一致，名字不裸送云端）。点按钮 → `POST /ner/setup` → 轮询 `GET /ner/setup/status` 显示 spinner + 日志尾行；`done` 复检清告警放行，`failed` 显错误 + 重试，`409` 转轮询；卸载清理定时器。
- 3 语 i18n（`taskForm.ner*` + `errors.api.ner_*`）；`App.css` 告警/进度/就绪样式。

**验证**：新增 `tests/components/TaskFormNer.test.tsx` 4 例（注入 mock，不依赖真实 spaCy）+ 既有 `TaskForm.test.tsx` mock 补 3 函数；前端门禁全绿（vitest **115 passed** / `tsc -b` / `eslint`）。Playwright 对真实后端（insecure 本机）实测：告警态、安装态（流式 pip 下载日志）两屏 live 通过；就绪态由 unit test 覆盖（真实模型走 GitHub release 下载较慢，live ready 截图待下载完成补录）。

**遗留**：S3.6 benchmark（spaCy 模型安装完即可跑）/ S3.7 文档转已落地 + PR base dev。

## 2026-06-14 — PII 统一 S3.6 本地 NER benchmark 留证（commit `3431bc2`）

**落地**：切本地 NER 前的对照证据（pii-local-ner.md §7 三件套）。
- 自建金标 `tests/privacy/fixtures/ner_eval.jsonl`（26 条中英文短句，**非用户数据集**，含人名/机构 + 电话/邮箱/身份证干扰项）。
- `scripts/benchmark_ner.py`：PER/ORG 严格 P/R/F1 + 宽松召回（边界容忍）+ 主进程 CPU 测速 + 可选 `--cloud` 云端银标（失败优雅跳过）。
- `scripts/setup_ner.sh`：幂等装 spaCy(`.[ner]`) + `zh/en_core_web_md`。
- `docs/zh/backend/ner-benchmark.md`：实跑结论。

**实测**（docrestore env，spaCy 已装 zh+en_core_web_md）：人名 PER 召回 **0.92**（严格＝宽松）/精确 0.67；机构 ORG 召回 0.74、宽松 0.87/精确 0.81；单段 **8.8ms** CPU、吞吐 ~4.7k 字符/秒。**判定达标，按计划切本地 NER**——人名（隐私最关键）召回高；机构名缺口由结构化正则 + 自定义词兜底；精确率偏低是 over-redact（多脱敏）方向，对隐私安全。云端银标因 `.env` 网关 key 与 `GLM_API_KEY` 不匹配本次跳过（脚本支持，待补正确 key 复跑）。

**遗留**：S3.7 文档转已落地（pii-local-ner.md 状态、privacy.md/pipeline.md 同步、云端 detect_pii_entities 标死路）+ 整批 PR base dev（用户选「只做 S3.6」，S3.7 待确认）。

## 2026-06-14 — PII 统一 S3.7 收口 + 整批 PR（commit `4077657`/`4393e38`，PR #59）

**落地**（无行为改动，文档 + docstring）：
- 文档转「已落地」：`pii-local-ner.md` 状态、`pii-unification.md`（§5.1 spaCy 取代 LAC/GLiNER 超代记 + §6 S3 已落地/S4 待删）、`privacy.md`（§10.5 本地 NER 接缝 + §4.2 banner）、`pipeline.md`（模块表补 guard/ner + §8.3）、`llm.md`（detect 死路 banner）；en/ 三篇镜像同步。
- 代码 docstring：`guard.py` 修正过期「本类暂不含 detect_entities」；`cloud.py`/`redactor.py` 的 `detect_pii_entities` / `redact_for_cloud(refiner)` 标 `deprecated` 死路待 S4。

**整批 PR**：`feature/pii-unify-s3`（S3.1–S3.7，~14 commit）→ **PR #59 base dev**。门禁全绿：mypy 72 文件 0 错 / ruff / 前端 vitest 115 + tsc + eslint / pytest **1329 passed, 42 skipped**（除 3 个 pre-existing DeepSeek 环境缺失）。

**遗留（S4）**：删云端 `detect_pii_entities`（base/cloud）+ `PIIRedactor.redact_for_cloud(refiner)` 死路代码。PR #59 合 dev 后，整批 S1–S3 随 dev→main 时关 #36 相关。

## 2026-06-15 — PII 统一 S4 删除云端检测死路代码

**落地**（纯删除，无行为变化——删的是 S3 起已不被生产调用的死路；PR #59 已合 dev）：
- 云端实体检测方法链整链删除：`CloudLLMRefiner.detect_pii_entities` + `BaseLLMRefiner.detect_pii_entities` 默认实现 + `LLMRefiner` Protocol 声明；`CloudLLMRefiner` 收缩为 `BaseLLMRefiner` 薄子类（仅作 `provider="cloud"` 选型标识）。
- `llm/prompts.py`：删 `build_pii_detect_prompt` + `PII_DETECT_SYSTEM_PROMPT`。
- `llm/cloud.py`：删私有 helper `_extract_json_payload` / `_coerce_str_list` / `_CODE_FENCE_RE`（`_extract_json_payload` 在 `code_refine.py` 另有独立副本，不受影响）。
- `privacy/redactor.py`：删 `PIIRedactor.redact_for_cloud(text, refiner)`（async）+ 不再依赖的 `LLMRefiner` import；模块 docstring 改「实体词表由外部本地 NER 提供，本模块只按词表替换」。`redact_snippet`/`redact_regex_only`/`redact_tokens_only` 活路保留。
- `scripts/benchmark_ner.py`：删 `--cloud` 云端银标对照（`cloud_agreement` + 3 个 cloud 参数 + `asyncio`/`os` import）。
- 测试：删 `tests/llm/test_pii_detect_prompt.py`（整文件）；`test_cloud_truncation.py` 删 helper/PII 解析用例（保留截断检测）；`test_redactor.py` 删 redact_for_cloud 用例（长度降序覆盖改 `redact_snippet(lexicon)` 版保留）；`test_local.py`/`test_base_semaphore.py` 去 detect_pii_entities；6 个 pipeline fake refiner 的 detect_pii_entities 残桩清零。
- **区分保留**：`PIIGuard.redact_for_cloud(text, lexicon, *, profile)`（sync 活路闸口，与被删 async 同名不同类）全程未动。

**文档**（13 处 zh/en）：死路 banner 翻「已删除（2026-06-15）」+ 删把已删符号当现行 API 的描述——`privacy.md` §3.1 改展示 PIIRedactor 现行方法、§4.2/§7 改本地 NER；`llm.md` Protocol/CloudLLMRefiner 段；`pipeline.md`/`README.md`/`pii-unification.md`/`pii-local-ner.md`/`ner-benchmark.md`/`pipeline-parallel.md`/`architecture.md`/`deployment.md`/`known-issues.md`；保留「本地 NER 取代云端」迁移说明性引用。

**验证**：净删除 16 文件 +34/−548 行（1 文件删）；`mypy --strict` 74 文件 0 错 / ruff / typos（含 docs）/ **pytest 1307 passed, 45 skipped, 0 failed**；grep 确认 `detect_pii_entities` / `build_pii_detect_prompt` / `PIIRedactor.redact_for_cloud(refiner)` 代码零残留（仅余说明性注释）。

**遗留**：PR base dev 待提/合；dev→main 整批 release 时关 #36 相关。

## 2026-06-15 — #67 出云闸口下沉（PII 统一 S5，分支 `feature/s-cloud-egress-gate`）

**触发**：dev→main release 评审揪出两个 PII fail-closed 绕过实证——N1（dup-H2 重试在 `block_cloud` 守卫外，fail-closed 时仍发整篇 markdown 上云）、N2（实体 lexicon 从未线程化到 code 诊断，g++/clang 回显源码行里的人名照样上云）。根因：`pii-unification.md` §3.1「所有云端调用点只走闸口」是**约定**而非结构强制。

**设计**（先行 + 用户确认，落 `docs/zh/backend/pii-cloud-egress-gate.md`）：把 fail-closed 与实体兜底**下沉到全后端唯一出云点 `BaseLLMRefiner._call_llm`**（grep 证实零旁路）。机制经用户拍板选**方案 A / ContextVar**（与 `_call_llm` 既有 `current_profiler()` 惯例一致、task-local 正解并发子目录串味、零 Protocol/调用点签名改动）。关键判断：**闸口只做「仅实体 lexicon 替换」**（精确串替换，对代码标识符/import 路径一律安全），结构化脱敏的 profile 分档继续留字段级上游——彻底化解「共享出口无法分档」与 #36 tokens_only 回归两难。

**落地**：
- 新建 `llm/egress_gate.py`：`CloudEgressPolicy`（block_cloud/lexicon/guard，task 内 mutate）+ `_egress_policy` ContextVar + `egress_scope()`/`update_egress_policy()`/`current_egress_policy()` + `CloudEgressBlockedError`（仿 `LLMCircuitOpenError` 继承 RuntimeError）+ `enforce_egress(kwargs, provider)`（local/无策略短路 → block_cloud 抛错 → messages 非 system + prediction.content 仅实体兜底）。
- `privacy/redactor.py` 暴露 `apply_lexicon`；`privacy/guard.py` 加 `redact_entities_only(text, lexicon)`（仅实体、不跑结构化）。
- `llm/base.py._call_llm` 入口（熔断前）调 `enforce_egress`。
- `pipeline/pipeline.py`：`process_many` 每 leaf 安装 `egress_scope`（task-local 隔离）；doc(`_stream_process` finalize 前)/code(`_redact_code_pii` 改返 `(block_cloud, lexicon)` + `_code_pipeline` 同步)/ppt(两检测点) 三模式 `update_egress_policy`；N1 源头双保险 `if not truncated and not block_cloud`。
- 文档：`pii-unification.md` 补 S5 状态指针 + §3.1「约定→强制」更正注脚。

**测试**：新增 `tests/llm/test_egress_gate.py` 12 例（block 全入口 0 出云 / 实体兜底 / system 不脱 / prediction 脱 / local 不脱不拒 / guard None 不脱 / 幂等 / **并发隔离两 leaf 互不串味**）；`test_code_pii_header.py` 适配元组返回 + 强化 lexicon 回传断言。

**验证**：`scripts/check_quality.sh` 全绿（mypy --strict / ruff / typos / 前端 typecheck+lint / **pytest 1319 passed, 45 skipped**）。#36 的 code/实体回归全过。

**字段级加固（2026-06-16 追加，纵深防御）**：`_make_regex_redactor(pii_cfg, lexicon)` 非空时走 `redact_for_cloud`（结构化+实体）；`_code_pipeline` 传 `code_lexicon`；`build_consistency_audit_context` 经新 `_redact_unresolved_item` 对 `unresolved_items.context/note` 脱敏（**闸口够不到结构化 PII 的唯一缝**——闸口只兜底实体）。+5 测试（unresolved 脱敏 with/without redact、`_make_regex_redactor` lexicon/无 lexicon/未开）。设计文档 §5 标已落地 + 加 PlantUML 出云闸口时序图（`extract_and_compile.sh` 编译 exit 0）。

**遗留**：commit/PR 待用户授权后合 dev；dev→main release 时 `Fixes #67`。

## 2026-06-16 medium 严重度 issue 批量收口（#62 + #38–#50 + #61/#63/#64/#65）

分支 `feature/s-medium-issues`（从 dev 切），按 area 串行逐个有证据闭环，9 个 commit：

- **A #62 安全边界四连（HIGH，同根 #33/#34）**：resume/retry 复用持久化 `api_base` 重过 SSRF 守卫（`routes._revalidate_reused_api_base`）；`output_dir` 边界守卫下沉到写 sink（`update_result_markdown`）与 `resume_task`（`path_guard`）；无鉴权模式无法确认 bind host 时 fail-closed 拒启；device token 改 `os.open(O_EXCL\|0600)` 原子建消除 write→chmod 窗口期。
- **B #63+#61 privacy**：`ner_install._kill_proc` SIGTERM→grace→SIGKILL+`wait()` 回收、清理移入 `finally`（覆盖取消/泛异常）；NER `reset_detector_cache`（装后免重启生效，修 fail-closed 永久停用）；自定义词替换幂等（占位符当保护区）；内链 URL 覆盖 `[IPv6]`。
- **C #38/#39/#40 OCR worker**：ppocr-server stdout drain 提前到 `_wait_server_ready` 前（防 64KB pipe 死锁）；`_read_response` `errors=replace` + 超 buffer 单行捕获 → `_restart_worker`；`ensure()` 快速路径加 `is_switching` 守卫堵 TOCTOU。
- **D #41 persistence**：写事务加 `asyncio.Lock` 串行化（5 个写方法），读不加锁（WAL）。
- **E #42/#65 code_diagnostics**：preexec 增 `RLIMIT_DATA`、二次 `communicate` 带 timeout+kill 兜底；`_neutralize_into` 补 5MB 上限；修正 RLIMIT_CPU 误导注释；中和门改显式登记表 `_LANG_NEEDS_INCLUDE_SANITIZE`（go 显式登记不需中和）。
- **F #43/#44/#45 pipeline**：`cancel_task` 抢赢 `_finalize` 后补发终结帧（WS 不再永挂）；多子目录仅云端流式精修才等冷启动（`_will_stream_refine`，免白等 60s）；精修异常/熔断回退返回 `used_refiner=False`（不污染 RateController 吞吐桶）。
- **G #50 api**：`_resolve_crop_image` 补后缀白名单（与 `crop_figure` 对齐）。
- **H #64 契约**：`PIIConfigRequest` 暴露 `ner_backend`/`redact_person_name`/`redact_org_name`（无 spaCy 可结构化-only 脱敏，抽 `_resolve_pii_config`）；请求级 api_key resume 限制按 issue 验收「或文档化」分支落 known-issues + credentials docstring。
- **I #46/#47/#48/#49 前端**：rehypeRaw 后接 rehype-sanitize 白名单（`markdownSanitize.ts`，保 `data-page` 锚点、去 XSS）；上传预览图 `getUploadFileUrl` 带 token；`fetchResult` 退避重试不静默吞、失败翻 failed；`CreateTaskBody.llm.provider` 显式契约 + pii NER opt-out 字段。

**门禁**：`bash scripts/check_quality.sh` EXIT=0（mypy --strict 75 文件 ✓ / ruff ✓ / typos ✓ / 前端 typecheck+eslint ✓ / pytest 1364 passed 45 skipped；前端 vitest 121 passed）。

**遗留**：本批为 medium + HIGH #62，**不含** cleanup #66（用户确认暂缓）+ 评审0615 #62 之外未列项。待开 `feature/s-medium-issues → dev` PR（合并后这些 issue 随下一次 dev→main release `Closes` 关闭）。

## 2026-06-16 #66 cleanup 合集（评审0615 纯清理项）

PR #69 合入 dev 后，应用户「先做 #66」收尾最后一个评审0615 项。分支 `feature/s-cleanup-66`，9 个子项一个 commit（`refactor(core)`）：

1. `_extract_json` 两份（code_refine/code_repair）合并为 `llm/json_extract.extract_json` + 删悬空 docstring。
2. `app.py _auto_configure_llm` api_key 改走 `credentials.refill_api_key_from_env` 单点回填。
3. `code_diagnostics` 抽 `_is_traversal_or_absolute` 统一三处分段越级/空判定（绝对路径检测各站点口径不同——`Path.is_absolute`/`startswith('/')`/前导点——**故意不收敛**，避免削弱任一处 LFI 检查）。
4. `ner.py spacy.load(enable=["ner"])` 跳过 tagger/parser 提速。
5. `code_diagnostics` 加 run 级 `_MirrorCache`：批量诊断同语言共享 -I 根镜像只镜一次（O(N×M)→O(M)），**按 language 键**防跨语言中和规则错用；per-target body 放置不变（防 basename 碰撞）。
6. `pipeline._fill_one_gap` 改由 `_fill_gaps` 建一次 `PIIGuard` 下传（原每 gap 重建含 NER 初始化）。
7. 三文件 license header 补全为 13 行模板。
8. `test_auth` 加模块级 autouse fixture 还原 `_API_TOKEN`/`_INSECURE_MODE` 防顺序 flaky。

**门禁**：`bash scripts/check_quality.sh` EXIT=0（mypy 76 文件 / ruff / typos / 前端 / pytest 1371 passed 45 skipped）。待开 `feature/s-cleanup-66 → dev` PR。至此评审0615（#61–#66）代码层全部落 dev，仅余 dev→main release 收口关闭 issue。

## 2026-06-18 服务器源选择器对 PDF 放行（小修复）

**问题**：选择服务器路径时只能选目录、不能选单个文件——根因是服务器浏览（`/filesystem/dirs`）与暂存（`/sources/server`）沿用 `routes.py` 的 `_IMAGE_EXTS`（仅 6 种图片，不含 `.pdf`），导致浏览目录时 PDF 文件被 `_build_dir_entry` 过滤掉、直传 PDF 路径被 `_resolve_stage_path` 400 拒。本地上传走 `fileKind.ts`/`upload.py` 的 PDF 口径，故"本地能选单 PDF、服务器不能"。

**改动**（设计见 `docs/zh/pdf-mode.md` §11）：
- `routes.py` 新增 `_BROWSE_FILE_EXTS = _IMAGE_EXTS | {".pdf"}`（与上传 `_ALLOWED_EXTENSIONS` 同口径，源图预览/裁剪仍用窄口径 `_IMAGE_EXTS`）；`_build_dir_entry` 列出 + `_resolve_stage_path` 校验改用之。
- `_stage_files` 加"全图片 xor 全 PDF"互斥（复用 `MODE_CONFLICT`），与闸一（上传）/闸二（建任务）对称，混合早拒。
- 前端 `SourcePicker.tsx`：文件项图标按类型 📄/🖼；PDF 不走 `<img>` 缩略图，用 📄 占位（+`App.css .server-picker-preview-pdf`）。
- i18n `sourcePicker.emptyDir` 三语补"PDF"。

**下游零改动**（已核验）：单 PDF symlink → 临时目录 → 闸二 `_has_mixed_input` 对仅 PDF 放行 → `_expand_pdfs` 用 `iterdir()`+`is_file()`（跟随 symlink、文件名后缀即 `.pdf`）正确识别 → 复用既有 `render_pdf_to_dir`。

**门禁**：后端 `pytest tests/api/test_routes.py -k "Browse or Stage"` 11 passed（含新增 browse 列 PDF / stage 受单 PDF / stage 拒混合 3 例）；前端项目 eslint 干净（hook 内 npx ESLint 10.5.0 与 eslint-plugin-react 版本不兼容报 `getFilename`，非本次代码）、`tsc -b` 通过、vitest 组件 35 passed。

**遗留**：UI 视觉验证（📄 图标 + PDF 占位预览）需后端+前端栈起来 + 目录内有 PDF 才能截图实景，未跑；逻辑由 typecheck/单测覆盖。

## 2026-06-18 文档/PPT 预览数学公式渲染（KaTeX）

**需求**：OCR/LLM 产出的 `$...$` / `$$...$$` 公式在预览界面被当普通文本原样显示，需渲染成数学；文档模式与 PPT 模式都要支持。

**实现**（两模式共用 `DocCodePreview` 一处渲染入口）：
- 新增依赖 `katex@0.16.47`（与 rehype-katex 内置版对齐，避免 CSS/JS 类名错位）+ `remark-math@6` + `rehype-katex@7`。
- `markdownSanitize.ts` 集中导出共享插件链 `PREVIEW_REMARK_PLUGINS=[remarkGfm,remarkMath]` / `PREVIEW_REHYPE_PLUGINS=[rehypeRaw,[rehypeSanitize,schema],rehypeKatex]`，组件与测试共用避免漂移。**顺序关键**：KaTeX 放 sanitize 之后，使其 MathML/带样式 span 不被剥掉；不可信 HTML 已先过 sanitize，KaTeX `trust:false`（默认）输出无 XSS。schema 多放行 `div.className`（让 remark-math 的 `math-display` 占位类存活供 katex 识别）。KaTeX `throwOnError:false`：坏公式渲红字不崩页。
- `DocCodePreview.tsx` 改用共享插件链 + `import "katex/dist/katex.min.css"`。
- `markdown.ts` 加 `normalizeDisplayMath`：把"整行就是一条 `$$...$$`"（OCR 常压成一行）拆成独占行的 display 形式，否则 micromark 退化成行内；`escapeNonHtmlTags` 改为跳过公式区，避免 LaTeX 里的 `<`/`>` 被误转义。接入 `preprocessMarkdown`。

**验证**：前端全量 vitest 145 passed（含新增 KaTeX display/inline/容错/sanitize 共存、normalizeDisplayMath、escape 跳过公式区用例）；tsc -b ✓；`npm run build` ✓（KaTeX 字体/CSS 正确打包）；Playwright 实渲用户原始公式截图——能渲染、display 居中、无 katex-error。

**遗留/边界**：
- 用户示例公式渲染成功但矩阵塌成单行——根因是 **OCR/LLM 抽取质量**（`\ ` 反斜杠空格当成空格未换行应为 `\\`、`\mathbf{1}{m×m}` 缺下标 `_`、`\operatorname{L o w e r T r i}` 字母被拆带空格），非渲染问题。需在 LLM 精修 prompt / OCR 侧治本，不做脆弱的字符串硬替换。
- Tiptap 编辑器（编辑模式）暂不渲染公式（marked→HTML 不识别数学），公式以纯文本编辑；如需所见即所得需加自定义 math 节点，单独排期。
- 单 `$` 行内公式：remark-math 默认把 `$...$` 当行内数学，文档里字面 `$`（价格）可能误判，技术文档场景可接受。

## 2026-06-18 OCR LaTeX 抽取治本（精修 prompt）+ 编辑器公式渲染设计

承接上一条（预览侧 KaTeX 渲染）：渲染管线 OK，但用户公式矩阵塌成单行是 **OCR/LLM 抽取
质量**问题，治本在精修 prompt。

**#2 已实现**（`backend/docrestore/llm/prompts.py`，3 套独立 prompt 中改 2 套）：
- 文档分段 `REFINE_SYSTEM_PROMPT`：原本**完全没提公式**，新增"## 数学公式 LaTeX 规范化"小节
  （规则 18–21）：保数学含义不变（禁求值/化简/臆造），只修 OCR 语法错误——矩阵/方程组环境内
  `\ `（反斜杠+空格）/裸空格行分隔还原 `\\`、合并 `\operatorname{}`/`\mathrm{}` 内被拆标识符
  （`L o w e r T r i`→`LowerTri`）、补漏标的下标/上标、配平括号。
- PPT 按页 `SLIDE_REFINE_SYSTEM_PROMPT`：规则 3 由"公式原样保留、不得改写"改写为"保留含义
  +修 OCR 语法错误"，化解"原样保留 vs 修语法"的张力。
- 整篇 `FINAL_REFINE_SYSTEM_PROMPT`：**不动**（纯跨段去重职责；公式已在分段级修好，加进去会
  破坏其单一职责）。
- 不做脆弱字符串硬替换（`\ ` 是合法 LaTeX 控制空格，盲替误伤）；靠 LLM 理解语义来修。
- 改 prompt 自动使 LLM 磁盘缓存 fingerprint 变化（旧结果失效、重精修），符合预期。
- 测试 `tests/llm/test_prompts.py` 加 `test_both_prompts_have_latex_normalization_rule`；
  既有断言（跨页/不做跨页去重/复制代码）不受影响。`pytest tests/llm/` 149 passed 1 skipped。

**#1 已出设计**（`docs/zh/frontend/editor-math-design.md`）：文档模式 Tiptap 编辑器公式渲染。
现状：编辑器走 `markdownRoundtrip.ts`（marked/turndown）另一条链路，公式不渲染且 round-trip
可能被 `_`/`\` 转义破坏。设计分两期：①保真（round-trip 把公式当原子保护 + turndown 规则，
**先做、最痛**）②渲染+交互（接 Tiptap 官方 `@tiptap/extension-mathematics` 或自定义 Math 节点，
`data-latex` 为唯一真相，KaTeX NodeView + 双击编辑）。**待用户确认分期与方案 A/B 后实现**。

## 2026-06-18 编辑器公式渲染 阶段1（round-trip 保真，方案 B）

用户确认：分两期、方案 B（自定义 Math 节点 + KaTeX，与预览同栈）。先做阶段 1 保真。

- 现状/动机：文档模式 Tiptap 编辑器走 `markdownRoundtrip.ts`（marked/turndown）另一条链路，
  公式不渲染且 round-trip 会被 `_`/`\` 转义破坏（marked 当强调、turndown 转义）。
- 实现：
  · `mathNodes.ts`（新）：`MathInline`(inline atom)/`MathBlock`(block atom)，原始 LaTeX 存
    `data-latex`（唯一真相），atom 节点以源码态 `$...$` 显示——本期不渲染但不被改坏。
  · `markdownRoundtrip.ts`：`mathToPlaceholders` 在 marked 前把 `$$..$$`/`$..$` 抽成
    `data-math-display`/`data-math-inline` 占位（先块后行内避免 `$$` 被拆；占位非空避开
    turndown blank 丢弃；latex 进 data-latex 属性，marked/turndown 都不解析）；turndown 加
    `mathInline`/`mathBlock` 规则只读 data-latex 还原 `$..$`/`$$..$$`。
  · `MarkdownWysiwygEditor.tsx` 注册两节点；`App.css` 加源码态样式。
- 验证：`tests/features/task/mathRoundtrip.test.ts` 10 用例（string 两端 + **经 Tiptap 全链路**
  幂等，覆盖矩阵 `\\`、下标 `_`、`\alpha` 命令）全过；前端全量 vitest 155 passed；tsc -b ✓；
  项目 eslint ✓；`npm run build` ✓。
- 阶段 2（待实现）：MathInline/MathBlock 加 KaTeX NodeView + 双击编辑 + 输入规则。设计见
  `docs/zh/frontend/editor-math-design.md` §9。

## 2026-06-18 编辑器公式渲染 阶段2（KaTeX NodeView + 双击编辑）

承接阶段 1（保真）。给 `MathInline`/`MathBlock` 加 KaTeX NodeView，实现编辑器内所见即所得 +
双击编辑。

- `mathNodes.ts`：`createMathNodeView(displayMode)` —— `katex.render` 渲染 latex（throwOnError
  false / strict false，坏公式渲红字不崩）；双击进编辑（block=textarea / inline=input，回车提交、
  Esc 取消、block Shift+回车换行），`setNodeMarkup` 写回 data-latex。NodeView **只影响编辑态显示，
  不参与序列化**（getHTML 走 renderHTML 仍输出 data-latex）→ 阶段 1 round-trip 保真零回归。
  事件用 addEventListener（联合元素类型经 HTMLElement 引用调用规避类型重载丢失）。
- `MarkdownWysiwygEditor.tsx` 引入 `katex/dist/katex.min.css`（CSS 不进 mathNodes 以免污染单测
  导入图）；`App.css` 公式样式改为渲染态 + hover/selected/编辑框。
- 验证：`mathNodeView.test.ts` 6 用例（渲染 .katex/.katex-display、双击弹源码框、回车提交更新
  属性+重渲染+序列化同步、坏公式不抛错）；前端全量 vitest 161 passed；tsc -b ✓；项目 eslint ✓；
  build ✓；**Playwright 实测真实 Tiptap 编辑器**：块矩阵+行内公式 KaTeX 渲染、双击块公式弹出
  完整 LaTeX 源码框，两张截图通过。
- 至此编辑器公式两期均落地。未做（可选）：输入规则 / 工具栏「插入公式」（主场景是编辑 OCR
  已产出公式）。设计见 `docs/zh/frontend/editor-math-design.md` §9。

## 2026-06-22 编辑器「插入公式」按钮 + MathLive 可视化编辑设计（ultracode 研究工作流）

承接编辑器公式两期。用户要"插入公式按钮 + 不懂 LaTeX 也能所见即所得编辑"。

**插入按钮（已实现）**：`mathNodes.ts` 导出 `insertMathNode(editor, displayMode)`——插入空 math 节点
后扫描选中它 → `selectNode` 检测空 latex 自动进入编辑（免再双击）；块级插入会拆段，故用"扫描最后
一个同类空节点"选中而非选区反推位置。工具栏（`MarkdownWysiwygEditor.tsx`）加行内 `$x$` / 块级
`$x$▦` 两按钮；三语 i18n `editor.insertMathInline`/`insertMathBlock`。
- 验证：`mathNodeView.test.ts` 加 2 用例（插入块级→空节点+自动编辑框+提交序列化 / 插入行内）；
  前端全量 vitest 163 passed；tsc/eslint/build ✓；**Playwright 实测真实编辑器**：光标处插入、已有
  公式不被破坏、自动弹编辑框，截图通过（注意：默认选区落在已有公式上会替换之，真实"光标在正文"
  流程正常）。

**MathLive 可视化编辑设计（待确认）**：跑了 ultracode 研究工作流（8 agents：MathLive 简报 + 替代方案
对比 + 4 路对抗式真包/真浏览器验证）。结论落 `editor-math-design.md` 第三期（§10-16）：
- 选 **MathLive**（v0.110/MIT，五项交集唯一全中），作「第二编辑形态」非替换（整体替换=过度工程：
  地基级焦点摩擦 + 225KB + 碰过即规范化；完全不做=欠工程）。保留 textarea 作源码精确回退。
- 四大硬约束（吸收对抗验证）：① round-trip 判据用 `input`-dirty 标志而非 getValue 字符串比较（碰过
  即整段规范化 all-or-nothing）；② jsdom 测 MathLive 会让 CI 退出码=1，单测 mock 桩、真测走 Playwright；
  ③ ProseMirror 焦点不可共享 + `setContent` 中途销毁丢内容 + StrictMode 单例泄漏；④ 资源最低风险，
  字体白嫖 katex CSS、`soundsDirectory=null`、零打包增量。
- 分期 3a 依赖/资源 → 3b NodeView 接 math-field + dirty 闸口（先做 round-trip 真浏览器 spike）→ 3c
  源码回退+i18n。**待用户确认 §16 四问后开工**。

## 2026-06-22 编辑器可视化公式编辑 MathLive 集成（第三期 3a/3b/3c 全实现）

用户拍板：MathLive 作第二编辑形态（保留 textarea 源码回退）+ 行内块级一起上 + 接受规范化取舍。
按设计 `editor-math-design.md` §10-17 分三期实现，逐期真浏览器出证据。

- **3a**：装 `mathlive@0.110.0`，动态 `import()` 拆独立 chunk（gzip 219KB 不进首屏）；
  `soundsDirectory=null`、字体白嫖 katex CSS（零增量）。真 Chromium spike：未编辑 5/5 逐字保真。
- **3b**（`mathNodes.ts`）：`createMathNodeView` 重构——`enterEdit` 默认 `mountVisual` 挂 `<math-field>`
  （行内 inline-math/块级 math，桌面 focusin 弹虚拟键盘），加载失败 `mountSource` 回退 textarea；
  **dirty 闸口**：`input` 置 dirty，`finishEdit` 仅 dirty 才 `getValue`、否则按 `sessionLatex` 0 腐蚀还原；
  `stopEvent=editing&&dom.contains`；`destroy` 清监听。**R2 守卫** `isMathEditing()` 计数 +
  `MarkdownWysiwygEditor` 编辑中跳过 `setContent`（防销毁 math-field 丢内容）。
- **3c**：math-field/textarea 右上角「切换源码↔可视化」toggle（i18n title 经扩展 options 注入）；
  三语 `editor.mathEditSource`/`mathEditVisual`；App.css 容器/键盘/toggle 样式。
- **测试**：`mathNodeView.test.ts` mock mathlive 让编辑回退源码，验 dirty 闸口隔离（改 value 不触发
  input → 不写回）+ 插入/编辑/Esc；可视/规范化走 Playwright。前端 vitest 165 passed；tsc/eslint/build 绿。
- **Playwright 实测真实编辑器**：双击矩阵→math-field+虚拟键盘弹出、`</>`切源码显逐字 latex、`∑`切回、
  blur 提交 0 腐蚀渲回 KaTeX、i18n 标题正确，截图通过。
- **未做（可选）**：输入规则 typed `$$`/`$x$` 自动成节点；切 tab 中途编辑公式 setContent 暂跳过（罕见）。

## 2026-06-22 启动脚本就绪探测改打免鉴权 /healthz（消 401 洪流）

`./scripts/start.sh all` 启动时刷出大量 `GET /api/v1/ocr/status 401 Unauthorized`，
并误报「后端 30s 内未响应」。

- **根因**：默认开启 device token 鉴权（fail-closed），而 `wait_for_backend()` 的就绪探测
  用 `curl -sf` 打**需要鉴权**的 `/api/v1/ocr/status`、不带 token → 后端回 401 →
  `curl -f` 视作失败 → 整 30s 窗口一直重试（每次刷一条 401），耗尽后误判「未响应」
  （后端其实早已就绪，前端加载带 token 后即 200）。
- **修复**：就绪探测本该打**免鉴权存活端点**（liveness 职责是证明 uvicorn 绑定 + lifespan
  完成，非鉴权）。新增 `health_router`（`routes.py`，镜像 `ws_router` 不挂 auth），`app.py`
  以 `include_router(health_router, prefix="/api/v1")` 装配（无 `_auth_deps`）；`GET /api/v1/healthz`
  仅回 `{"status":"ok"}`（不泄露版本/内部状态）。`start.sh` 探测 URL 改为 `/healthz`，
  `curl -sf` 命中 200 即就绪 → 401 归零 + 一次命中不再误判超时。
- **验证**：`tests/api/test_auth.py::TestHealthz`（配 token 时 /healthz 仍免鉴权 200）；
  整 `tests/api/` 228 passed/9 skipped；对真实 `create_app()`（配 token）运行时断言
  `/healthz` 依赖 `[]`、`/ocr/status` 依赖数 1。

## 2026-06-22 关 LLM 精修时按模式隐藏/改名进度区第二轨

需求：用户没开 LLM 精修时，进度区不该再展示「LLM 精修」进度。

- **现状根因**：前端 `progressPhase.phaseOfStage` 把**所有非 ocr/init 的 stage**
  （clean/merge/refine/gap_fill/final_refine/render/ppt_*/code_*）全归入 "llm" 桶，
  那条名为「LLM 精修」的轨**实为整条后处理轨**。关精修时它在文档模式只剩一闪而过的
  render（噪声），在 PPT/代码模式仍承载逐页渲染/归类等真实进度。
- **决策（与用户确认，方案 B）**：精修开→不变（全模式「LLM 精修」）；精修关 + 文档模式→
  **隐藏**第二轨；精修关 + PPT/代码模式→**保留**但改名「后处理」（`taskProgress.phasePostprocess`，三语）。
- **信号链**：新建任务流从表单 `refineEnabled` + 模式经 `useTaskRunner`（新增 `refineEnabled`/`mode`
  状态，startTask 捕获、reset 复位）透传给 `TaskProgress`；任务详情/resume 从后端取——
  `TaskResponse` 新增 `enable_refine`/`mode`（`_build_task_response` 派生：`task.llm.enable_refine`
  回退 pipeline 默认；`_resolve_task_mode` 按 code→ppt→doc），前端 schema 加同字段（`.default()`
  兼容旧后端，**不用 `.catch()`**——unicorn/prefer-top-level-await 会把 zod `.catch` 误判成 Promise 链）。
- **TaskProgress** 计算 `showLlm = refineEnabled || mode !== "doc"` + 动态 `llmLabel`，
  `PhaseRows` 据此条件渲染第二轨（OCR 轨永远在）。
- **验证**：前端新增 `tests/components/TaskProgress.test.tsx`（jsdom 真渲染断言 5 组合的轨可见性+标签）；
  后端 `tests/api/test_task_response_mode.py`（_resolve_task_mode 四态 + TaskResponse 默认值）。
  前端 170 vitest + 全量 lint/tsc + 生产构建绿；后端 tests/api 233 passed。无 CSS 改动。
- **已知范围外**：用户开精修但未配 model（后端"将跳过 LLM 精修"）时该轨仍显示「LLM 精修」——
  当前只按用户的精修开关判定，不接 model 可用性；属另一议题。

## 2026-06-23 Epic D Phase-1：输出导出 docx/PDF（下载时按需）

按设计 `docs/zh/export-mode.md` 实现 Epic D（#73）Phase-1，dev 分支三次提交
`3ebda39`(D1) / `66e4555`(D2) / `f85f9d2`(D3)。

- **关键架构决策（与用户确认，偏离 #78 原文）**：导出是**已落盘 `document.md` 的纯函数**，
  故走**下载时按需**而非「建任务时勾选」——避免把 `export_formats` 穿过 8 跳 pipeline+DB+表单
  的过度工程，改动收敛在 `output/exporters/` + 下载路由一处（呼应 Epic #73「收敛一处」目标）。
- **D1 骨架（#78）**：新增 `output/exporters/`（`Exporter` 协议 + 注册表 + 缓存 + 子进程纪律）；
  下载路由 `GET /tasks/{id}/download?formats=docx,pdf`（fail-closed 白名单 + `asyncio.to_thread`
  + `.exports/` 内容哈希缓存 + 产物以 `document.{ext}` 入 zip，空 formats 行为不变）；
  错误码 `EXPORT_FORMAT_UNSUPPORTED/TOOL_UNAVAILABLE/FAILED` 三语；前端 `DownloadControls`
  下载区格式勾选（TaskResult/TaskDetail 复用，`getDownloadUrl(formats)` 拼参）。
- **D2 docx（#79）**：`pandoc gfm+tex_math_dollars → docx`（HTML 表格 / 公式 OMML / 图片嵌入）；
  复用 `base.run_export_command` 子进程纪律（独占进程组/rlimit/超时/killpg/fail-closed）。
- **D3 PDF（#80）**：**spike 否决 weasyprint MathML**（上标/分数/根号塌陷 + annotation 重影），
  改 `pandoc --mathjax`（保留 TeX）→ **KaTeX(Node) 预渲染**（`output:'html'` 免重影）→
  `weasyprint`（挂 `katex.min.css`）。目视：上标/分数/根号/积分/`pmatrix` 全正确，与前端 #77 一致。
  仅含公式文档才需 Node/katex（`has_math` 探测），缺则 fail-closed 503。
- **新增依赖（部署见 deployment.md §1.3，均可选 fail-closed）**：pandoc（docx/pdf）、
  weasyprint+cairo/pango（pdf）、Node+katex（含公式 pdf）。本机已装：pandoc 2.12（env bin 软链）、
  weasyprint 69.0、pypdf 6.14、Node 22 + 复用 `frontend/node_modules/katex@0.16.47`。
- **证据**：`bash scripts/check_quality.sh` 全绿（mypy/ruff/typos/前端 tc+lint/pytest
  **1431 passed, 45 skipped**）；导出新增测试后端 12（D1 plumbing 用假导出器解耦 + D2 docx + D3 pdf
  round-trip）+ 前端 4（DownloadControls）；D1/D3 前端/PDF 视觉均截图确认。
- **遗留 / 范围外**：Phase-2 **D4 xlsx（#81）/ D5 pptx（#82）未做**——需先在 pipeline 旁路落
  表格行列 / 逐页版式**结构化 IR**（当前 `<table>` 不透明、PPT 逐页 bbox 在 `pipeline.py:1389`
  压扁），是独立大工程，设计 §9 已记旁路点；与 #74 E1 富 IR 相关。生产若不部署
  `frontend/node_modules`，需另让后端可达 katex 包。

### 2026-06-23 · Epic D Phase-2a：D4 xlsx + D5 pptx（下载时纯函数）

承 Phase-1，按更新后的 `export-mode.md` §9 实现 D4/D5（dev 工作区，**待提交**）。
Phase-2 勘察（5 路并行只读）+ **4 轮 pandoc spike** 推翻了「需先落 pipeline 结构化 IR」的初判：

- **D4 xlsx（#81）**：`document.md` 表格本就是 HTML `<table>`（携带 `colspan/rowspan`）——它**就是**
  结构化 IR。`xlsx.py` 用 `html.parser` 解析 → openpyxl 每表一 sheet（occupancy 算法处理合并区、
  数字单元格转数值），无表退化为单 `Document` sheet。**无需改 pipeline**。
- **D5 pptx（#82）**：spike 实证 `pandoc -t pptx` **无法让图文同处一张 slide**（块级图片必单独成页、
  内联图片被丢），不满足「每页一 slide、图文在一起」→ **改用 python-pptx 自拼页**（与用户确认）：
  按 `---` 切页（doc 模式回退按 `#`）、每页一 slide=标题框+正文框+图片（`<img>`/`![]()` 都解析、
  PIL 缩放线性排版），公式留 TeX 文本（lite 不渲染）。
- **延后（Phase-2b，并入 #74 富 IR）**：PPT 按 region bbox 精确定位（需逐页版式 IR，且 per-region
  文本不干净存在，收益不确定）。
- **新增依赖**：openpyxl / python-pptx（均纯 Python 无系统库，懒导入 fail-closed 503）；入 `pyproject`
  主依赖 + mypy override + deployment.md §1.3 矩阵。
- **证据**：`bash scripts/check_quality.sh` 全绿（**1455 passed, 45 skipped**，Phase-1 基线 1431 → +24）；
  新增后端测试 23（xlsx 12 + pptx 11，含真 round-trip：合并区 `B1:C1`/`A2:A3`、数值为 int、
  slide 数=页数、`<img>`+`![]()` 双图嵌入、公式 TeX 文本在）+ 前端 1（Excel+PPT 拼参）+ zip 白名单 1；
  两导出器模块自测留输入输出证据（xlsx 合并/数值、pptx 2 slide 图文同页）。
- **范围**：与用户两次拍板——本轮 Phase-2a 两个都做下载时纯函数（非 pandoc、非 bbox）；注册表加两行、
  下载路由零改、四格式选择器（docx/pdf/xlsx/pptx）。

### 2026-06-23 · Epic D 修复：pptx 漏 HTML 标记 + docx 丢表格/图片（用户报告）

**现象**：同一份 `document.md`，导出 **PDF 正常**，但 ①pptx 把 `<table ...>`/`<div ...>`
原始 HTML 标记当字面文本铺在 slide 上、表格没渲染；②docx 丢失全部表格与图片只剩文本。

**根因（同类，"原始 HTML 不被目标 writer 认"）**：
- docx：单遍 `pandoc -f gfm -t docx` 把 HTML `<table>`/`<img>` 当 `RawBlock html` 保留，
  **docx writer 直接丢弃原始 HTML** → 表 + HTML 图消失（仅 `![]()` 图侥幸留）。PDF 正常因目标即 HTML。
  旧测试用 GFM 管道表（pandoc 原生认），测不出该回归。
- pptx：自拼页时整行文本直塞文本框，HTML 标记一并塞。

**修复**：
- docx 改**两遍 HTML 中转**：`pandoc gfm+tex_math_dollars -t html5 --mathml`（原始 `<table>/<img>`
  内联、`$..$`→MathML）→ `pandoc -f html -t docx`（HTML reader 转原生表/图、MathML→OMML）。
  **`--mathml` 而非 `--mathjax`** 是关键（`--mathjax` 产 `\(..\)`，HTML reader 不解析回数学→OMML 丢）。
- pptx 改**按块解析**：一页拆有序块（正文/表格/图片），`<table>` 复用新公共件 `html_table.py`
  渲染成**原生 pptx 表格**（含合并区），散文剥 HTML 标签只留文本，竖向堆叠。
- 抽公共件 `output/exporters/html_table.py`（HTML 表解析：网格 + 合并区 + 尺寸），xlsx/pptx 共用。

**证据**：`bash scripts/check_quality.sh` 全绿（**1461 passed, 45 skipped**，+6：html_table 5 + pptx 净 +1）；
用户原文复现：docx tables=1/images=2/OMML=True、pptx slide1 原生表格+图无 HTML 漏出。
测试据实改用 **HTML `<table>` + HTML `<img>`** 锁回归。详见 known-issues.md + export-mode.md §6/§9.2。

## 2026-06-24 - Epic D Phase-2b（PPT 版面定位导出）子任务 1+2

设计真相源 `docs/zh/ppt-layout-export.md`（spike 已验证）。分 4 个有序子任务逐个有证据闭环。

**子任务 1：捕获 `LayoutRegion`**（commit `677e3e2`）
- `models.py` 新增 `LayoutRegion`（bbox+label+content+image_ref）+ `PageOCR.layout_regions`（引擎可选）。
- `paddle_ocr.py` `_build_layout_regions` 从手头 `coordinates_raw`+`raw_text` 构造：文字类保留
  block 文字；image/chart 按**阅读序**认领 `raw_text` 第 k 个 `<img src>` 为 `image_ref`。与侧栏检测
  解耦、非 VL 引擎自然为空，全链路 fail-safe。15 个纯函数单测 + `test_ocr_success` 扩 e2e。

**子任务 2：`.ppt_layout.json` 落盘 + 坐标变换纯函数**（本次）
- 新建 `output/ppt_layout.py`（纯模块）：数据模型 `PptLayout/Page/Region` + §5 坐标变换
  （`compute_canvas_emu` 首页长宽比定画布、`region_box_emu` letterbox 居中 + clamp）+ 序列化
  round-trip + fail-safe 反序列化 + 磁盘 I/O。图片区域 `resolve_output_image_ref` 镜像
  `Renderer` 命名映射成 `images/{stem}_N.ext`。
- `pipeline.py` `_write_ppt_layout_sidecar`：`_ppt_pipeline` 装配后落 sidecar。文字区域 content
  过**同一 PII 出云闸口**（`redact_for_cloud`，与 `document.md` 同口径脱敏），非 VL/无区域 →
  `build_ppt_layout` 返回 None 不落盘（导出端退竖排），落盘失败仅告警不阻断。
- 21 个纯函数单测 + 3 个集成测试（落盘+映射 / 非 VL 不落盘 / 开 PII 脱敏一致）。

**证据**：`bash scripts/check_quality.sh` 全绿（**1500 passed, 45 skipped**，mypy 88 文件）。

**子任务 3：导出器 positioned 渲染分支 + fail-safe 退竖排**（2026-06-24）
- `pptx.py` 加 `_build_presentation` 分发：`load_ppt_layout` 合法 → `_build_positioned`（画布按
  sidecar 尺寸、逐页逐区域 `region_box_emu` 定位渲染——`image_ref`→图、`label==table`→原生表、
  else→文本框，box 内居中/对齐）；任一异常 → `logger.warning` 退 `_build_block_flow`（现状竖排，
  零回归）；某页无可用区域（bbox 全非法）→ 按 idx 退该页竖排。
- 抽 `_populate_table` 公共件（块流/定位共用单元格填充+合并）。`export()` 改走分发器。
- 3 个真导出测试（python-pptx 读回）：定位落点（标题框/原生表/图落在 `region_box_emu` 区间）、
  损坏 sidecar 退块流（2 slide）、非法 bbox 逐页退竖排（标题按 idx 对齐）。
- **证据**：门禁全绿（**1503 passed, 45 skipped**，mypy 88 文件）。

**子任务 4：开精修时 sidecar 仍 raw（决策 C 简化）**（2026-06-24）
- **用户决策 C**：positioned pptx 区域文字**始终用 raw**（0 额外 LLM 调用），原设计的「区域 idx
  锚点精修 + 重挂」**否决**——它需对每页区域 payload 额外跑一次 LLM（与页级 body 精修是两份文本），
  与「不新增调用」冲突，而短幻灯片文字 raw 通常够用。
- **无新增渲染/精修代码**：精修只动 `bodies`（→ `document.md`），不碰捕获的 `layout_regions`
  （→ sidecar），故 sidecar 天然 raw、无论精修开关。本子任务=锁定该保证 + 文档对齐。
- 回归测试：`enable_refine=True` + stub 精修器加前缀 → 断言前缀只进 `document.md`、sidecar 区域
  内容仍 raw。设计文档 §2/§3/§4.2/§4.3/§6/§7/§8/§9/§10 全面改写为决策 C（idx 锚点机制标注否决）。
- **证据**：门禁全绿（**1504 passed, 45 skipped**，mypy 88 文件）。

**Phase-2b 收口**：捕获 → 落盘 → 定位渲染 → 开精修隔离，四子任务闭环；关精修版面定位端到端打通。

## 2026-06-24 - Epic D Phase-2b 真机 E2E 验证（活 VL OCR）+ 修一个跨组件命名 bug

真机 E2E：活 PaddleOCR-VL-1.6（EngineManager 自启 vllm-server）跑 3 张代表 slide（503 表/图/chart、
507 文字、508 多图）→ `_ppt_pipeline` 捕获 + 落 `.ppt_layout.json` → 导出 positioned pptx →
soffice 渲染 + bbox 叠加图目视。

**抓到并修复真 bug**：sidecar 图片 `image_ref` 丢 `_after` 前缀（矫正模式 OCR 跑在 `{stem}_after.jpg`、
裁图落 `images/{stem}_after_N.jpg`，但 `_write_ppt_layout_sidecar` 误用被 producer 改回原图的
`image_path.stem`）→ 导出器解析不到图。修：改用 `page.output_dir.name` 去 `_OCR` 的同源命名 stem。
附带把 `_stream_pipeline` 吞生产者异常的 `suppress` 改成 `_cancel_producer_log_real` 记录真异常
（否则被「OCR producer 未产出任何页」掩盖，难定位）。详见 known-issues.md。

**目视结论（全部正确）**：
- sidecar bbox 叠加到矫正图：标题/正文/表格/图片/chart 各区域 bbox 精准框住对应内容、`image_size`
  与矫正图尺寸一致。
- positioned pptx 渲染：503 还原「标题居顶 + 左反应式图 + 右说明文字 + 右下柱状图 + 左下原生表格」、
  508 还原「标题 + 中部大架构图 + 下方多行文字」——**2D 版面忠实还原原 slide**，远胜竖向堆叠。
- 4 个图片引用全部对上真裁图文件。

**证据**：门禁全绿（**1505 passed, 45 skipped**，mypy 88 文件）+ E2E 渲染图/叠加图（/tmp/e2e_vis/）。
Phase-2b 关精修版面定位**真机验证通过**。

## 2026-06-24 - Epic E Phase-2 E4：只读预览 hover 高亮（#88）

把光标→原图 bbox 高亮从「仅 WYSIWYG 编辑器」扩到**只读预览模式**，**零新算法**，复用 phase-1
全部地基（`getTaskLayout` + `computeBlockHighlight` + `matchBlock` + `BlockHighlightOverlay` +
`SourceImageList` overlay）。

**改动**：
- 新增纯函数 `features/task/previewBlockAtPointer.ts`，**镜像** `blockAtCursor`：块=命中元素向上到
  `.markdown-preview` 直接子节点（对应编辑器 `$from.node(1)` depth-1，列表/表格整块），文本=`textContent`，
  页=该块**最近前置** `[data-page]` 锚点（`compareDocumentPosition` 取文档序前最后一个）。
- `DocCodePreview.tsx`：`canHighlight` 去掉 `editMode` 约束（预览+编辑两模式都取 layout、都传
  `highlight`）；预览容器挂 `onMouseMove`(debounce 80ms)→`previewBlockAtPointer`→`setCursorBlock`、
  `onMouseLeave` 清空；`editMode` 切换复位 + 卸载清定时器。
- 设计文档 `cursor-bbox-highlight.md` §12 落 E4 设计与镜像语义对照表。

**验证**：
- 单测 `previewBlockAtPointer.test.ts`(9)：hover 段落/标题/块内子元素 → 正确 {page,text}；
  容器外/空块/无前置页/null/包裹形态锚点等退化路径全覆盖。全量前端 **212 passed**（203→212）。
- `tsc -b`（全项目）+ `eslint` 0 error（仅 2 条既有 react-refresh warning）。
- 真机视觉验证：忠实 harness（真图 1.jpg 3018×2753 + E3 同款 overlay 标记/CSS + 真实匹配算法）
  截三态——hover 第一段→上区蓝框、hover 第二段→框下移、移出→清空，% 换算精确（240/3018 等）。
- overlay 组件与 E3 逐字复用（已像素核对），E4 仅新增触发交互，无视觉改动。

**状态**：实现 + 验证完成，**未提交**（待用户「提交」）。phase-2 下一步建议 #89 反向联动。

## 2026-06-25 - Epic E Phase-2 E6：PPT 模式光标→bbox 高亮（#90）

用户实测「光标在文档上原图不高亮」，定位根因：被测任务是 **PPT 模式（rectify=true）**，而
E3/E4 是**纯文档模式特性**——PPT 只落 `.ppt_layout.json` 不落 `.layout.json`，且 bbox 在矫正图
坐标系而源图栏显原图（§7 早标延后）。本次让高亮覆盖 PPT 模式（设计 §13）。

**关键决策**：`.ppt_layout.json` 已含高亮全部所需（filename=原图名/marker 对齐、image_size=矫正图尺寸、
regions[].bbox=矫正图坐标 + content），**零 pipeline 改动、现有 PPT 任务无需重跑**——让 API 回退读它。

**改动**（复用 E1-E4 全链）：
- 后端 `api/routes.py` `get_task_layout`：`.layout.json` 缺失时回退 `load_ppt_layout`，
  `regions→blocks`(`content→text`)、`rectified=True`；新端点 `GET /tasks/{id}/rectified-image?name=&doc_dir=`
  服务 `.rectified/{stem}_after{suffix}`（镜像 `get_source_image` 词法越界守卫，缺失 404）。
- 后端 `schemas.py`：`LayoutPayload.rectified: bool = False`。
- 前端 `schemas.ts`(`rectified` 入 zod)/`client.ts`(`getRectifiedImageUrl`)；
  `SourceImageList` 在 `rectified` 时 img 显矫正图 URL（`data-page`/pageKey 仍原图名保三键对齐），
  `onError` 一次性回退原图（未矫正页 bbox 本就原图坐标，回退即对）。

**坐标系**：原图 1706×1279 → 矫正图 1205×809；bbox/image_size 同在矫正图系，源图栏改显矫正图即对齐。

**验证**：后端 `test_layout_endpoint.py` 9 passed（+4：PPT 回退/rectified-image 200·404·400）、API 全目录
253 passed 零回归；前端 217 passed（+5：getRectifiedImageUrl 3 + SourceImageList 矫正图 src 2）；
tsc -b + `npm run lint` 0 error。**真机视觉**：现有 PPT 任务真实 `.ppt_layout.json` 全部 region bbox 按 %
叠真实矫正图 `_after.jpg`，标题/正文/双图/footer 精准框住内容。

**状态**：实现+验证完成，**未提交**（待用户「提交」）。现有 PPT 任务零重跑即可高亮。

## 2026-06-25 - 修复文档模式光标高亮错位（content_crop 坐标系）+ 「处理图」机制通用化

用户报「光标高亮框非常不准、没开精修」。真机实测（注入 device token 打开任务 d47b5c3e）定位：
文档模式 + content_crop（正文裁剪，默认开），`.layout.json` image_size=[1418,1646]=裁剪图、
原图 [2467,1646]——bbox 裁剪图坐标 vs 显示原图 → 左偏 ~20% + 拉宽 1.74×。根因通用
（`pipeline.py:2047` 预处理后坐标系随处理图），#90 只解了 PPT。

**修复**（设计 §15，决策=泛化「显处理图」而非重跑）：
- 后端：`LayoutPayload.rectified`→`processed`；`get_task_layout` 按「探 .rectified/.content_crop
  目录有文件」统一判 `processed`；`rectified-image` 端点→`processed-image`，逐 variant 探
  `.rectified/{stem}_after` + `.content_crop/{stem}_crop`，均无→404。
- 前端：`getRectifiedImageUrl`→`getProcessedImageUrl`（打 /processed-image）；`SourceImageList`
  `rectified`→`processed`，processed 时 img 显处理图、onError 回退原图（逐页混合自洽）。
- **现有任务零重跑**（裁剪图/矫正图已在盘）。

**验证**：后端 test_layout_endpoint 11 passed（+content_crop layout/processed-image）、API 255 passed
零回归；前端 217 passed、tsc+lint 0 error；**真机视觉**用用户实际任务真实裁剪图 `_crop`(1418×1646)+
真实 bbox 叠加，标题/双表/各块精准框住（对比修复前原图上左偏拉宽）。

**状态**：实现+验证完成，**未提交**。注：被测后端当时已停，真机 harness 验证用真实裁剪图+bbox；
端到端活机验证需重启后端加载新代码（Vite 前端已热更新带新代码）。

## 2026-06-25 - 图片/图表块高亮（image_ref 匹配）+ 高亮框改橙色

用户报「插图图片不高亮、图表不高亮、换橙色」。

**根因**：image/chart 区域 OCR 无文字（content=""），文字模糊匹配命中不了；光标落图片块时
textContent 空，块检测直接返回 undefined。表格有 HTML 文字已可匹配。

**修复**（设计 §16）：
- 图片按 **image_ref** 精确匹配：后端 `LayoutBlock`/payload 加 `image_ref`，
  `_write_doc_layout_sidecar` 用 `resolve_output_image_ref(ocr_stem, region.image_ref)` 算输出引用
  `images/{stem}_N.ext`（与 markdown `<img src>` 一致，已验证）；前端 `extractImageRef` 取 `<img src>`
  的 `images/xxx`，`previewBlockAtPointer`/`blockAtCursor` 无文字块时取图片引用，`computeBlockHighlight`
  有 imageRef 走精确匹配。to_dict/from_dict + zod 向后兼容（旧 sidecar 无字段→空）。
- 橙色：`.block-highlight-overlay` 改独立 `#f97316`（不动共享 `--color-primary`，避免波及按钮）。

**验证**：后端 test_layout_sidecar 30 passed（+image_ref 3 测）+ resolve 值一致性验证；前端 222 passed
（+image 5 测）、tsc+lint 0 error。

**限制**：image_ref 是 sidecar 新字段 → **图片高亮需重跑任务**（现有 .layout.json 无此字段）；橙色即时生效
（前端热更新）。

**状态**：实现+单测完成，**未提交**。活机图片高亮验证待重跑任务 + 重启后端。

## 2026-06-25 - content_crop 扩到代码（手动）/ PPT（自动串联）模式

用户：让代码、PPT 模式也支持文档模式那种正文裁剪。决策（用户拍板）：代码=人工裁剪开关不自动；
PPT=自动 content_crop 且矫正后串联。

**实现**（设计 doc-content-crop.md §14）：
- 后端 `skip_content_crop = code_cfg.enable or is_pdf_rendered_dir`（去掉 PPT）；代码模式坐标依赖强
  + 已有列裁剪 + content_crop 不适配 IDE → 仍跳过自动裁剪（保留手动框）。
- producer 预处理由互斥 `elif` 改**串联**：`if 手动框(独占) else { 矫正(若开) → content_crop(若开) }`。
  PPT+矫正 → `.rectified/{stem}_after.jpg` 再裁 → `.content_crop/{stem}_after_crop.jpg`，各步 fail-safe。
- 高亮 `_processed_source_variants` 加链末变体，探测序 `_after_crop`→`_after`→`_crop`（命中最深处理图对齐）。
- 前端 TaskForm：手动裁剪面板/`cropBoxes` 的 `mode==='doc'` gating 放开到代码模式（`cropAllowed=doc||code`）；
  后端 `user_box` 分支本就 mode 无关，零改动生效。

**验证**：后端 layout 端点 12 passed（+串联 `_after_crop` 优先命中）、pipeline+api 534 passed 零回归；
前端 222 passed、tsc+lint 0 error。

**澄清（经核实非 bug，2026-06-25）**：曾标「代码模式手动裁剪后源图锚点 overlay 按原图坐标可能错位」，
逐行核对否定——代码模式源图不画任何 bbox 叠加层（`BlockHighlightOverlay` 仅文档/PPT 传 `highlight` 时渲染），
唯一 `code-page-anchor` 画在代码正文列、不叠图上；源图显原图、同步靠 pageKey=原图名（裁剪后 `image_path`
还原），页级同步不受裁剪影响 → 无可见错位。决策：代码模式源图保持显原图（需完整 IDE 上下文，用户拍板）。
producer 串联未单测（需 mock OCR 引擎）→ 靠设计 + 端点测 + 活机 PPT 跑验证。

**状态**：实现+测试完成，**未提交**。活机验证（PPT 串联裁剪 + 代码手动裁剪 UI）待重启服务。

---

## 2026-06-26 代码模式源图放大镜（#93，悬停行→原图局部放大 + 底部缩略图）

**主题**：代码模式右侧源图整张缩在窄栏看不清 → 给一个跟随鼠标的「源图放大镜」：悬停某代码行 →
在 IDE 编辑栏顶部放大显示**该行±1 行**对应的原图局部，整张源图退化为**界面最下方**缩略图条并标记
当前行所属那张。设计 `docs/zh/code-source-magnifier.md`。

**决策**：精确·行级坐标（后端导出已算好但被丢弃的 `CodeLine.bbox`）；悬停驱动（只读查看器无真光标）；
放大镜嵌编辑栏顶部、缩略图条落界面最下方全宽（用户拍板）。

**完成**（B1→F5 逐个有证据闭环）：
- **B1** `output/code_layout_sidecar.py` 纯模块：`build_code_layout(sources)` 逐行取胜出页 bbox
  （重叠区按 `line_provenance`），`.code_layout.json` 只含 `line_no+page+bbox`、无正文 → 零 PII 面、无需脱敏；
  宽松反序列化（坏行/坏文件跳过）。15 单测。
- **B2** `_code_pipeline` 在 `render_code_files` 后 `_write_code_layout_sidecar`（失败仅告警不阻断）。3 测。
- **B3** `GET /tasks/{id}/code-layout` + `CodeLayoutPayload` + `CODE_LAYOUT_NOT_FOUND` 三语 i18n
  （doc_dir 越界守卫，无 processed——代码模式 bbox 恒原图坐标）。端点测 5（命中/越界 404/无 sidecar 404）。
- **F1** schema + `getTaskCodeLayout`(404→undefined) + 单测（含 3 新用例）。
- **F2** `features/task/codeLineMagnifier.ts`：`buildLineIndex` + `computeMagnifierRegion`
  （line±1 **同页** bbox 并集，跨页边界只并同页那侧；当前行无 bbox 就近回退；`focus`=当前行框）。8 单测。
- **F3** CodeViewer 接线：拉 layout 建索引；代码容器 `onMouseMove` 取最近 `[data-line]`(=line_no) →
  `hover{path,lineNo}`（绑 path 切档自动失效）→ `computeMagnifierRegion`；放大镜 `<CodeSourceMagnifier>`
  复用 `CropZoomViewport`（自然尺寸探测 + 同图换行命令式 refit）+ `BlockHighlightOverlay` 描当前行；
  底部 `SourceImageList`(新增 `activePageKey`) 当前页橙描边。撤右源图 aside + 去纵向 scroll-sync。
- **F4** CSS：`.code-viewer` 由 `220px 1fr 220px` 改 `220px 1fr` + 行 `minmax(0,1fr) auto`，
  缩略图 `grid-column:1/-1` 全宽底部；放大镜复用 `.figure-crop-viewport`(高度改 `min(24vh,260px)`)，
  `:has(.code-magnifier-probe)` 探测期保高防塌陷，focus 框按 `--crop-zoom` 反缩放保细线。
- **F5** 静态 harness（`devHarness/` + `harness.html` + public 喂图，8000 静态服务器经 Vite 代理命中）+
  Playwright 截图核对：放大镜在编辑栏顶部显原图局部放大（文字清晰可读）、橙色 focus 框框住当前行、
  底部缩略图当前页橙描边——**harness 临时件已删**。

**复用件（零造轮子）**：`CropZoomViewport`+`fitRegion`（bbox→纯 CSS 放大）、Epic E `layout_sidecar`+
`/layout`+`getTaskLayout` 模板、`SourceImageList`+`ImageLightbox`、`pageKeyBySourcePage`。

**门禁**：`check_quality.sh` EXIT=0（mypy/ruff/typos 绿，前端 tsc+eslint 绿，后端 pytest 1588 passed/45 skipped）。

**状态**：实现+测试+视觉验证完成，**未提交**。真机 E2E（真实代码模式 OCR 跑出 `.code_layout.json` 后悬停验证）
需 GPU+vLLM 起任务，待用户需要时再跑（行级数据流已由 F2 单测 + 静态 harness 覆盖）。

**优化（行宽恒定，2026-06-26）**：用户反馈「保持放大镜行宽，无需把文字动态全部铺开」。根因 `fitRegion`
按**每行 region 宽度**铺满视口 78% → 行长不同则缩放系数不同、字号「呼吸」。修法：`computeMagnifierRegion`
的 region **横向恒取当前页所有行的 x 并集**（`pageXExtent`，固定行宽参考），纵向才用 ±1 band → 宽 >> 高、
`fitRegion` 宽度主导 → zoom 恒定，短行不铺开、字号稳定，只纵向跟随光标；`focus` 仍是当前行真实框。
F2 加「同页不同行宽」用例（9 passed）；静态 harness 长行/短行双放大镜截图核对字号一致。门禁 EXIT=0。

**增量（编辑态光标跟随 + 放大镜收高，2026-06-26）**：用户「编辑模式也加上跟随高亮，编辑光标在哪
就高亮哪一行」+「放大镜区域太高，收小」。设计 §11。改动：
- **统一活动行**：`hover{path,lineNo}` → `activeLine`，语义升为「来源：只读悬停 *或* 编辑光标」。
  `<CodeSourceMagnifier>` 本就常驻渲染，原编辑态因无 mousemove 停在上次悬停行；现编辑态由
  `handleEditorCaret` 驱动。两态 DOM 互斥（编辑无 `.code-content-text`、只读无 textarea）不串扰。
- **光标行映射**：纯函数 `lineIndexAtOffset(text,offset)`（数 `selectionStart` 前换行，越界钳制）→
  `displayLineNumber=line_no_range[0]+idx` 还原 OCR `line_no`（== sidecar 键 == 只读 `data-line`），
  喂同一 `computeMagnifierRegion`，零新链路。textarea 挂 `onSelect/onKeyUp/onClick/onFocus`（React
  `onSelect` 覆盖键鼠移动，余为跨浏览器与测试兜底；`activeLine` 按 `(path,lineNo)` 去重）。
- **gutter 当前行高亮**：编辑行号槽当前行加 `current-line` 类（橙左条+微底色，与缩略图 `.active`
  同色 #f97316），直接满足「高亮哪一行」字面诉求。
- **放大镜收高**：`min(24vh,260px)` → `min(15vh,160px)`（viewport + 探测期 min-height 同步）。
- **坑**：`activeLine?.path === selectedPath` **不收窄** `activeLine`（两者皆 undefined 时相等为真）→
  全量 `tsc` 报 TS18048（逐文件 hook 的 tsc 漏报），改显式 `activeLine !== undefined &&` 前置守卫。
- **证据**：`lineIndexAtOffset` 单测 5 例（空/首/中/尾/越界，合并 codeLineMagnifier 14 passed）；
  CodeViewer 编辑光标测（置 `selectionStart`→keyUp→gutter `current-line` 行 2→3 + 缩略图 `.active`，
  10 passed）；门禁 `check_quality.sh` **EXIT=0**（1588 passed/45 skipped + tsc/lint/mypy/ruff/typos 绿）；
  静态 harness Playwright 截图核对放大条收窄 + gutter 橙高亮。
- **对抗式审查 + 修复（设计 §11.1）**：4 视角 finder→逐条 verify，6 条全 low、无功能 bug，修 3 项——
  **A** 多行选区按 `selectionDirection` 取焦点端（原只读 `selectionStart` 跟到选区顶端）；
  **B** `useEffect([editing])` 清 `activeLine` 防跨态「幽灵当前行」（textarea 无 autofocus，`onFocus` 兜底失效）；
  **C** `.current-line` 改**纯结构高亮**（橙条+底色，删 `color/font-weight`）避免压住诊断行号错误红，
  截图验证「既诊断又当前=红字+橙条」并存。新增选区方向测 + 切态清空测；前端 vitest **241 passed**，
  门禁 **EXIT=0**。已提交 dev：`feat(core)` 4338bd9 + `feat(tui)` b50350f + `docs(core)` 96287b0。
- **D 死代码清理（独立 `refactor(tui)`）**：grep 全仓确证代码路径无 `[data-page]`/`useScrollSync` 消费方
  （消费方全在文档/PPT 路径）后，移除 `CodePageAnchor`/`buildCodePageAnchors`/`clampLineIndex`/`codePageAnchors`
  useMemo + 只读 overlay span + `.code-content-text .code-page-anchor` CSS + stale 注释；两测改断言**存活**的
  源图缩略图（`.source-image-cell` 的 `data-page`，不依赖 `source_page_ranges`），覆盖未丢。
  前端 vitest 241 passed、门禁 EXIT=0。

**当前行高亮改整行背景带（2026-06-26，用户反馈，设计 §11.2）**：用户「高亮框不要边、只要整行背景
染色，边框太粗挡住正文，且有动态缩放效果，整行染色更好避免动态缩放渲染」。两改：
- **`focus` 横向铺满固定行宽**（`codeLineMagnifier.ts`）：由「当前行真实窄框」改 `[ref.x0, line.y0, ref.x1,
  line.y1]`——x 复用 `region` 同份 `pageXExtent`（页行宽并集），同页内 left/width **恒定**、仅纵向跟随
  → 行长不再驱动宽度跳变（动态缩放根因之一）。
- **CSS 无边框半透明带**（`.code-magnifier-viewport .block-highlight-overlay` 覆盖）：`border:none` +
  `border-radius:0` + `background: rgb(249 115 22 / .2)`（正文透出）+ `transition:none`（不再独立动画，
  随 `figure-crop-zoom` 的 `transform` 一体平移贴住当前行，消「overlay 0.12s vs 图层 0.25s」异步错位）。
  base `.block-highlight-overlay`（Epic E 文档高亮共用）不动，仅放大镜作用域覆盖。
- **证据**：`codeLineMagnifier` 短行用例 `focus` 由 `[10,20,60,40]`→`[10,20,200,40]`（整行带）；前端
  vitest **241 passed**、门禁 `check_quality.sh` **EXIT=0**（1588 passed/45 skipped）；harness 旧/新并排
  Playwright 截图核对（旧=橙描边贯穿 `clean(`、右端切词；新=无边框全幅半透明带、`cleaned = clean(text)`
  透出可读、横幅到 viewport 端）。harness 临时件已删。

---

## 2026-06-26 23:10 CST — code review 6 条发现修复（PII / 导出 / 放大镜）

**主题**：对用户提交的 6 条 review 发现逐条对抗式核验（6/6 成立，2 条下调/限定严重度），再实现修复。
全程门禁 `check_quality.sh` **EXIT=0**（后端 pytest 1615 passed/45 skipped、mypy 91 文件无问题；前端
vitest 247 passed、tsc+eslint 绿）。**未提交**（待用户「提交」）。

**clear-bugfix（4 条，直接修）**：
- **#1 PII 漏脱链接 label**（高）：`privacy/markup.py` 结构正则把整个 `[label](url)` 当保护段，label 里
  人名/机构名既不进 NER 也不替换 → 随文上云泄露。修：图片仍整段保护、链接拆为只保护 `](目标)`、放出
  label 进脱敏。单一真相源，redactor/ner 零改动。测 redactor +1、新建 `test_markup.py`（mask_structure +
  split_protected）。
- **#2 `$$...$$` display math 未保护**（中高）：正则只匹配行内 `$...$`，display math 被拆成两个 `$$`、
  中间正文落自由段被替换 / 暴露给云端 NER。修：加 `\$\$.*?\$\$` 分支并**列在行内 `$...$` 之前**（DOTALL）。
- **#4 导出写盘非原子**（中高）：`routes._ensure_export_product` check-then-act + exporter 直写最终路径，
  并发下载可能把半成品打进 zip。修：新 `export_to_cache`（`tempfile.mkstemp` 同目录 + `os.replace` 原子落位），
  4 个 exporter 零改动。测 `test_export_atomic.py`（探测半成品不可见 + 并发两写仍完整 + 无临时残留）。
- **#6 含点 stem 解析错**（低）：`CodeViewer.tsx` `stemFromSourcePage` 用 `indexOf(".")` 把 `a.b.col0`
  截成 `a` → 含点文件名源图反查失败、放大镜失效。修：改 `/\.col\d+$/` 剥尾。测 CodeViewer +1。

**需拍板（用户已选）**：
- **#3 导出缓存 key 只哈希 document.md → stale**（核验下调中低，crop-figure 反例不成立、窗口极窄）：
  **选「重跑时清空缓存」**。`base.clear_export_caches(root)` 删子树所有 `.exports/`，在 `resume_task`
  复用 output_dir 前调（`asyncio.to_thread`）。测 +2。
- **#5 放大镜精修后错行**（仅 rewrite/repair 真改行数触发）：**选「行映射方案（全程可用）」**，设计 §12。
  **实现取舍**：弃勘察设计的「穿透 refiner 逐 return + patch 重建 + compose」（12+5 项、compose 易写反），
  改 `pipeline:1889` 单点 `difflib.SequenceMatcher` 对原文 vs 精修文求 `line_map`（`build_refined_line_map`），
  refiner 零改动、无 compose、blast radius ~4+3。原则「不放大优于错放」：仅 `equal` 段精确映回原 OCR
  `line_no`，改写/新增行 → `None` 不放大。三档零回归退化为 identity（守恒→空 / 旧 sidecar 缺键 / 映射空）。
  落点：`SourceFile.refined_line_map` + sidecar `line_map`（非空才输出、宽松反序列化）+ 前端
  `buildLineMaps`/`mapDisplayLineToRaw`/`resolveMagnifierTarget`。测后端 build_refined_line_map 7 +
  序列化 5、前端映射 4。坑：zod `.default([])` 让 `line_map` infer 必填 → 3 处既有 fixture 补 `line_map: []`
  （全项目 `tsc -b` 才报）；测试 null 用豁免注释具名常量 `NO_SRC`。

**遗留**：本批未提交；#2 的 `\[...\]`/`\(...\)` 两种 LaTeX 定界符同源暴露未一并补（小步起见，待定）。

---

## 2026-07-06 #5 机器可读 JSON 结构化输出 + 对外 API 端点（对抗式审查后收口）

**主题**：#5 落地——三层重组（内容 `document.md` ⊕ 几何 sidecar ⊕ 语义 `.doc_meta.json`）产出
超集 JSON；新增对外 `/api/v1` 只读端点供外部机器消费；`?formats=json` 进导出注册表打包下载。
设计见 `docs/zh/json-export.md`，端点见 `docs/zh/backend/api.md §3.3`。

**新增/改动**：`output/block_geo_match.py`（逐字移植前端 `blockMatch.ts` 模糊匹配）、
`output/doc_meta_sidecar.py`（`.doc_meta.json` 语义 sidecar）、`output/exporters/json_exporter.py`
（`build_document_json` 三层重组 + `JsonExporter` 注册）、`pipeline.py`（收尾落 `.doc_meta.json`）、
`api/routes.py`（`/result.json` + `/results/{i}/result.json` + zip 跳过 code）、`api/errors.py`
（`JSON_NOT_AVAILABLE`）、三语 i18n。测：block_geo_match 13 / doc_meta 9+2 / json_exporter 8 /
endpoint 9 / zip 4。

**三项锁定决策**：精简 sidecar + 构建时重组（非预烘焙 JSON）；code 模式不产 JSON（只出源码）；
`?detail=content|full` 开关（content 省 layout + 块级 geometry）。**诚实边界**（用户确认近似路径）：
图片 `image_ref` 精确、源页锚点精确、页内 bbox 模糊带 score/`null`。`redaction_summary` v1 诚实留空
（管线 `redaction_records` 恒空，待独立增量接入）。

**对抗式审查（18 agent workflow：6 维 finder × 逐条 refute-verify）**：12 findings → **7 confirmed 全修**：
- **[高] F3** `_parse_blocks` 串页：marker 行先进页再冲刷 → 上一页尾段错记新页。修：**页切换前按旧页
  先冲刷挂起段落**（`dedup` 逐页 marker+body 无空行相接，是每个多页文档的必现路径）。
- **[中] F4** 围栏/表格内跨页锚点泄漏进 `blocks[].text/html` 且块后正文继承旧页。修：`_clean_inner_line`
  剥内联锚点 + 追踪末尾页，块归起始页、末尾页续用。
- **[中] F2** `pdf_pages_missing` warning 在 sidecar 首次落盘后才追加 → JSON 漏缺页降级信号、与 DB 分叉。
  修：`_apply_pdf_missing_warnings` 返回变更结果，`process_tree` 收尾 `_rewrite_doc_meta_for_pdf` 重写。
- **[中] F7** 索引端点 `not result.markdown` 短路把 code 模式误报 `TASK_RESULT_NOT_READY`。修：改
  `if result.error:`，交由 `build_document_json` 抛 `JSON_NOT_AVAILABLE`，与直取端点一致。
- **[中] F0** `page_only` 方法/局部 geometry 未进 §5 契约。修文档：method 闭集 `image_ref|text_fuzzy|
  page_only`，明确“页精确 bbox 落空”形态，删从未产出的 `none`。
- **[低] F8** 越界复用 `TASK_RESULT_NOT_READY`（400 与 404 同码）。修：新增
  `TASK_RESULT_INDEX_OUT_OF_RANGE` + 三语 i18n。
- **[低] F1** `html_table` 用 `html` 键无 `text`，未进契约。修文档：§5 记 `html` 为表格专有字段。
- **5 findings 判伪**（保留）：F5 layout 透传 PII（dedup 只删精确重叠行、词表覆盖 raw，无泄漏）、
  F10 短标题子串误配满分（真实 bbox 落在正确页，属已披露近似）、F11/F6/F9 均经溯源反驳。

**门禁**：ruff/typos/前端 typecheck+lint（0 error）全绿；`pytest` **1720 passed / 47 skipped**（+7 新回归测）。
mypy 逐文件 hook 全绿；整包 mypy 被 numpy stub 环境问题阻断（与本改动无关，见下"已知坑点"）。

**遗留/待接入**：`redaction_summary` 待管线累加 redactor 计数；页内 bbox「几何级精确」可镜像代码模式
`build_refined_line_map`（拆为 #5 后独立增量）。本批未提交，待用户「提交」。

---

## 2026-07-14 · issue #1 调研 spike：CPU 保留插图/图表 OCR 路线

**主题**：验收 Epic 时确认 #1（调研 CPU 模式保留插图/图表的 OCR 路线）未做，实测两条路线后出报告并关闭。

**完成内容**：
- **基准工具** `scripts/bench_cpu_ocr.py`（独立，跑 `ppocr_client` conda 环境）：支持
  structure/vl/basic × cpu/gpu × 核数/max-side/子模块开关（`--table/--formula/--chart/--mobile/--big-layout`），
  采集 init/单页/批量耗时、峰值 RSS、GPU 触碰、从产物 markdown 派生质量指标（插图引用/HTML 表格/LaTeX/裁图）。
- **报告** `docs/zh/cpu-ocr-illustration-spike.md`（325 行，已入 `docs/zh/README.md` 索引），覆盖 #1 全部 6 条验收。
- **实测证据** `output/spike1/`（各 run summary.json + 逐页 markdown/裁图）。样本用 `test_images/`（屏拍/强畸变书页/arXiv 富文本 PDF；pdf/pdf_pages/spike_sample 已 gitignore）。

**关键结论**：
- 路线 4（PaddleOCR-VL 本地纯 CPU）**判死**：纯 CPU init 崩（SiglipAttention 无条件查 GPU 算力）、补丁后 538s/页、9.5GB；本地 GPU 模式实测挂死；生产走 vllm-server。
- 路线 3（PP-StructureV3 CPU）可用但默认全模块 ~15GB RSS。**关键发现：内存大头是 server 版 OCR**。
- **甜点配置 = PP-OCRv6_medium（现状已用）+ 大版面 PP-DocLayout_plus-L + 关表/公式 = 3.1GB / 71s页 / 密集插图召回 6/6**，装得进 8GB，不引入新依赖。
- **推荐**：新增 `cpu_structure` profile（甜点）；保留 `cpu`（text-only）；完整结构化（表→HTML/公式→LaTeX）留 GPU 或 ≥32GB。

**遗留**：
- 本机为 48C/251G 服务器（非低配机），绝对耗时是乐观下界；真实低配机需实机复测（可并 #12）。
- `cpu_structure` profile 的实现是独立 feature（本 spike 不写生产代码），待另开 issue 承接。
- paddle 坑：oneDNN PIR 崩需构造器传 `enable_mkldnn=False`；已加 `paddle` 到 pyproject mypy override。
- 本批未提交，待用户「提交」。

---

## 2026-07-14 · issue #32 实现：新增 cpu_structure profile（承接 #1）

**主题**：把 #1 调研推荐的"甜点配置"落地为生产 `cpu_structure` profile——CPU 低硬件保插图/图表。

**完成内容**（8 文件，独立 commit）：
- **profile 枚举与解析** `hardware_profile.py` + `config.py`：`OCRAccelerationProfile` /
  `OCRConfig.ocr_acceleration_profile` / `paddle_pipeline` 均加 `cpu_structure` / `structure` 取值；
  `apply_ocr_acceleration_profile` 新增 `cpu_structure` 分支（纯 CPU 隐藏 GPU、`paddle_pipeline=structure`、
  甜点模型档默认 `PP-DocLayout_plus-L` + `PP-OCRv6_medium_det/rec`）。
- **worker structure 分支** `paddle_ocr_worker.py::handle_initialize`：`pipeline="structure"` 构造
  `PPStructureV3`（关表格/公式/图表识别、大版面 + 轻 OCR、CPU 必传 `enable_mkldnn=False`）；输出与 vl 同构，
  `handle_ocr` 复用非-basic 路径。main() dispatch 透传 3 个 structure 模型档字段。
- **主进程对接** `paddle_ocr.py`：`_build_layout_regions` 图片区域标签集按 pipeline 区分
  （structure=`{image,chart,table,figure}`，vl=`{image,chart}`）；`_build_init_cmd` / `_build_subprocess_env`
  纳入 `cpu_structure`；**降级留痕**：`initialize` 覆盖——structure 初始化失败 → `logger.warning` + 切 basic
  重启重初始化（不硬失败整单、不静默、不假装成功），单张推理失败仍 fail-loud `raise`。
- **单测**（5 新增，从输入派生断言、不写死数据集关键字）：profile 解析、pipeline-aware 标签集、
  `_build_init_cmd` structure 透传、降级回退（断言告警留痕 + pipeline 序列 `[structure, basic]`）；
  worker dispatch 回归测自动覆盖新 3 参数透传。

**验收证据**（端到端走完整生产路径 `apply_ocr_acceleration_profile("cpu_structure")` → `PaddleOCREngine`
→ structure worker → sidecar，样图 `test_images/spike_sample/s5_pdf_figures.jpg`）：
- **集成**：Markdown 6 个 `<img>` 引用 + `{stem}_OCR/images/` 落 6 张裁图（0-5.jpg）；17 版面区域 6 个认领
  image_ref → **插图召回 6/6**。
- **资源**：worker 峰值 RSS **2.8 GiB**（≤4 GiB 门槛）、`CUDA_VISIBLE_DEVICES=""` 不触碰 GPU。
- 证据 JSON 见 `output/spike1/integration_cpu_structure/evidence.json`（gitignore）；已贴 issue #32。

**遗留**：
- `bench_cpu_ocr.py` 的绝对耗时仍是 48C 服务器乐观下界，真实低配机实机复测可并 Windows OCR 选型 #12。
- 非目标（未做）：表→HTML / 公式→LaTeX 结构化（需 server OCR + 重模块 ~15 GiB，留 GPU 或高配 `cpu_structure_full`）。

---

## 2026-07-25 · issue #9 实现：Storage 接口定义与本地 FS 实现（Pro P0.1）

**主题**：切出 Pro 版第一根平台抽象柱子 `Storage`（S-4），冻结签名 + 本地 FS 实现 + 单测证据。
本 issue **不切任何调用点**（收口在 #10），Linux 行为零变化。

**动手前的签名对齐**（issue #9 要求"与 P0.2 调用方逐字段对齐后冻结"，实测发现草案 4 处偏差）：
- 草案六个方法**装不下子进程边界**：pandoc/weasyprint（`exporters/base.py:99` + `run_export_command`）与
  OCR worker（`paddle_ocr_worker.py` 的 `predict(str(img_path))`）只吃真实本地路径 → 加
  `local_workspace()` / `absorb()` 逃生口（用户 2026-07-25 决策 1）。
- 草案缺目录级方法 → 补 `exists`/`stat`/`copy`/`delete_prefix`（决策 3；四个都有实测调用点）。
- 草案 key 空间 `{task_id}/{kind}/{name}` 单层 `name` 装不下 `{doc_dir}/`、`.exports/`、`debug/` →
  改 `<area>/<rel_path>` 多层；且 key **从绝对路径反算**而非按 task_id 拼（`output_dir` 请求级可指定 +
  resume 复用父目录，拼 key 会改现行为）。
- 只读输入 `image_dir` **不纳入** Storage（决策 2）：`path_guard.py:34` 刻意不约束它，纳管等于强制复制
  进受管区 = 行为变化，与 #8 里程碑冲突。

**完成内容**：
- **设计文档** `docs/zh/backend/storage.md`（309 行，含组件图，已入 `docs/zh/README.md` 与
  `backend/README.md` 索引）：冻结 13 个方法的逐方法契约、key 空间与五条校验规则、错误形态与 HTTP
  映射、本地实现语义逐条对齐现状、#10 收口范围实测清单、工程度自评。
- **接口层** `backend/docrestore/storage/base.py`：`Storage` Protocol、`StorageArea`（outputs/uploads
  两个受管区 = 现实里本来就有两个根）、`StorageStat`（size + mtime_ns，不预留 etag 空字段）、
  `StorageError` / `StorageKeyNotFoundError(+FileNotFoundError)` / `StorageKeyInvalidError(+ValueError)`、
  `validate_key_syntax` / `make_key` 词法校验。
- **本地实现** `backend/docrestore/storage/local.py`：key↔路径双向映射（`path_for_key` /
  `key_for_path`，后者标注为**过渡桥**，#16 迁 DB 存 key 后删除）；越界判定吸收 `path_guard` 的
  `resolve()` + 严格子路径 + 不等于根本身；`put` 原子写照抄 `exporters/base.py:138-148` 的
  mkstemp+os.replace（`Path` 入参走 `copy2` 保 mtime）；`delete_prefix` 不用 `ignore_errors=True`；
  列举时越界符号链接条目跳过但 `logger.warning` **留痕**；`absorb` 本地是 no-op 但校验入参一致性
  （防"本地能跑、S3 期静默丢数据"）。

**验收证据**：
- 单测 `tests/storage/` **58 用例全绿**（`test_storage_keys.py` 27 + `test_local_storage.py` 31）：
  15 条非法 key 参数化、symlink 逃逸、`delete_prefix("outputs")` 被拒、目录不算对象、并发写同 key
  只见完整值且无 tmp 残留、`local_workspace` 零拷贝、`absorb` 拒外来目录。
- `mypy --strict backend tests scripts`：301 文件 Success；`ruff check backend tests scripts`：passed；
  `check_secrets` / `check_docs_links` / `check_diagrams` 全绿。
- 全量回归 **2048 passed / 29 skipped**（改造前同环境 1990 / 29，净增 58，OCR skip 基线 19/19 未扩大）。

**遗留**：
- 环境坑（非代码问题）：本机 `docrestore` conda env 的 editable `.pth` 指向
  `/home/lyty/work/personal_projects/test/DocRestore/backend`（**第三个**旧 checkout），裸 `pytest`
  报 `ModuleNotFoundError: docrestore.storage`；真信号用 `PYTHONPATH=backend <env>/bin/python -m pytest`。
  本次为排查此项往该 env 装了 `hatchling`，但 editable 重装仍缺 `editables`，**未重指 `.pth`**（会影响
  另一个 checkout，超出本 issue 范围）。CI 全新安装不受影响。
- 给 #10 的两条前置：① issue 正文列的直读点只有 3 个且行号已漂移，实测应为 8 个（补 `routes.py:719`
  crop / `:2448` processed-image / `upload.py:413` upload-session-file）；② `FileResponse` →
  `StreamingResponse` 会少 `ETag`/`Last-Modified` 响应头，属行为变化，建议 #10 先经 `path_for_key` 保留
  `FileResponse`，等 P3 真有对象存储再切。
- 已提交到分支 `feature/s9-storage-interface`（独立 commit），验收证据已贴 issue #9。

## 2026-07-26 · issue #11 实现（[P0.3] ProcessSupervisor 接口与 POSIX 实现收口）

**主题**：把散落在 `ocr/` 的 POSIX 进程管理收进 `ProcessSupervisor` 抽象，调用方只依赖接口；
Linux 侧对外可观察行为不变，为 P1 Windows（Job Object，#13）留出实现位。

**动手前的签名冻结**：设计文档 [`docs/zh/backend/process-supervisor.md`](backend/process-supervisor.md)
（308 行，含真编译过的组件图），与 issue 草案有 4 处**被调用点逼出来的**差异，已逐条写进 §4.4 并经用户确认：
- `spawn` 增 `die_with_parent`：ppocr-server 设 PDEATHSIG、两个 worker 不设，无此开关就得二选一改现状。
- `scan_stale` 收 `StaleScanRule` 而非 `list[str]`：vLLM 孤儿判定是"cmdline 命中**且** ppid==1"。
- 新增 `terminate_stale`：启动扫描要"扫完就杀"，否则 `killpg` 会重新漏回 `engine_manager`。
- `terminate_tree` 内部 `finally: untrack`：把 #26 的"先杀后摘名单"不变式关进抽象，调用方无从写错。

**完成内容**：
- **接口层** `backend/docrestore/supervisor/base.py`（198 行）：`ProcessSupervisor` Protocol（6 方法）、
  `StdioSpec`（三条流 + buffer_limit）、`SupervisedProcess`（记住 `isolate_group`，终止时无需调用方再判断）、
  `StaleScanRule` / `StaleProcess`。刻意不出现 `pgid` / `killpg` / `SIGHUP` 等 POSIX 词汇。
- **POSIX 实现** `backend/docrestore/supervisor/posix.py`（400 行）：四层兜底整体搬入；兜底名单是
  **实例**状态（测试天然隔离），SIGHUP handler 是**模块级**资源 + `WeakSet` 遍历所有存活实例
  （抽象后两个实例并存不会互相覆盖 handler，收口前是单例不存在此问题）；`DEFAULT_STDIO_LIMIT`
  显式钉住 asyncio 的 64KB 默认值，不随上游漂移；`track_for_emergency_cleanup` 拒绝非独占进程组的句柄
  （非组长 pid 传给 `killpg` 会误杀调用方自己的进程组）。
- **调用点收口**：`engine_manager.py` 净减 187 行（+71 / -258），`cleanup_stale_ppocr_servers` 保留为
  领域包装（只剩"哪些 cmdline 算 ppocr 残留"这条知识 + 按进程组去重）；`ocr/base.py` 的 worker 启停
  统一走 supervisor，删掉抽象方法 `_terminate_process`，`_start_new_session` 改名
  `_isolate_process_group`（去 POSIX 词汇）；`paddle_ocr.py` / `deepseek_ocr2.py` 各删一份 terminate 实现；
  `router.create_engine` / `EngineManager` / `WorkerBackedOCREngine` 均可注入 supervisor（默认取进程级单例）。
- **两处有意的行为收敛**（已写入设计文档 §5 对照表）：DeepSeek worker 原 `except (TimeoutError, Exception)`
  会把编程错误伪装成"已处理"，收窄；两个 worker 的取消路径补上 SIGKILL 兜底后重抛，与 ppocr-server 对齐。
- **不留兼容 shim**：模块级 `_track_pgid` / `_kill_pgid_sync` / `_extract_paddleocr_pgid` 等直接删除，
  相关测试随实现迁走——留薄壳会出现"两个入口做同一件事"，属典型埋雷。

**验收证据**：
- 单测：`tests/supervisor/` **36 例**（terminate_tree 时序 / 兜底名单幂等 / SIGHUP 多实例清扫 /
  `/proc` 扫描规则两侧）+ `engine_manager` 编排断言 **9 例**；迁走 16 例，**净增 29 例**。
- 全量回归 **2077 passed / 29 skipped**（改造前同环境 2048 / 29，净增 29 与用例账目对得上，
  OCR skip 基线 19/19 未扩大）。
- `mypy --strict backend tests scripts` 304 文件 Success；`ruff` / `typos` / 前端 typecheck+lint+test /
  `check_secrets` / `check_docs_links` / `check_diagrams` 全绿。
- **实机等价验证**（issue 明确要求的对照证据）：`scripts/verify_supervisor_orphan.py` 用真实进程 + 真实
  信号验证四层兜底（三层替身复现 ppocr-server 形态，cmdline 带真实匹配关键字，`/proc` 扫描命中真 cmdline）。
  收口后与改造前（worktree 检出 `1143303`）各跑一轮，**7 条判定输出 `diff` 无差异**，两轮后 `ps` 无残留。

**遗留**：
- 替身构造坑（已修）：engine 替身原本往继承来的 stdout 管道写日志，backend 被 `kill -9` 后读端关闭 →
  下次写吃 SIGPIPE 直接死掉，把"孤儿存活 → 靠启动扫描兜底"掩盖成"看起来自己就干净了"。改 `DEVNULL` 后稳定。
- 本期未接管（设计文档 §7 已登记）：`privacy/ner_install.py` 的 killpg（一次性任务，生命周期语义不同）、
  `output/exporters/base.py` 的同步 `Popen` + `communicate` 超时模型（强收会糅两套模型）、
  worker 补 PDEATHSIG（是增强不是收口，会改现状行为）、`psutil` 替代 `/proc`（本期不引新依赖）。
- Windows 实现（Job Object）留给 P1 #13：`default_supervisor()` 就是将来按 `sys.platform` 分派的落点。

---

## 2026-07-26 · OCR review 修复：cropped 缓存串代与几何验收清单串页

**主题**：修复 review 指出的两处静默数据错误风险，使侧栏二次 OCR cache 与 identity 几何验收继续
遵守“输入像素 + 正文 + bbox 同代绑定、任一不一致 fail-closed”的既有契约。

**完成内容**：
- cropped cache 不再只凭当前 base cache 有效和旧 `{stem}_cropped.png` 自身有效就直接复用。resume
  先从绑定当前源图的 base bbox 重放侧栏决策：当前无需裁剪时只返回 base；仍需裁剪时逐像素比较当前
  坐标图按当前裁剪框所得区域与稳定 cropped PNG，匹配后才继续用 v6 manifest 校验正文/bbox，不匹配则
  重建裁剪输入并二次 OCR。空文件、坏图、symlink、非普通文件或 OpenCV 解码错误均按 cache miss 处理。
- `verify_ocr_acceptance.py create-geometry` 的清单投影补回 `input_sha256` / `result_sha256`。构建快照前
  对每份 schema v6 manifest 核对实际输入与对应 before/after Markdown；字段缺失、格式错误或摘要串页
  均在写快照前失败。schema v5 的优化前基线继续兼容，几何摘要仍只含 `label+bbox`。
- 同步更新 OCR 架构、模块设计、issue #41 验收报告和已知问题经验；没有读取或修改真实 OCR 样本、
  用户任务产物及外部状态。

**回归与验证**：
- `PYTHONPATH=backend python -m pytest tests/ocr/test_paddle_ocr.py
  tests/scripts/test_verify_ocr_acceptance.py -q`：Python 3.12 环境下 `69 passed`。
- issue #41 仓库 fixture 复验：5 页、40 bbox、正文/几何精确非回归与零重复 PNG 门禁继续通过。
- 改动 Python 文件 `ruff check`、`mypy --strict` 通过；文档 `typos`、链接检查、密钥扫描及
  `git diff --check` 通过。
- 完整 `check_quality.sh` 已通过 310 个 Python 源文件 strict mypy、Ruff、全仓拼写、前端
  typecheck/lint 与 `344 passed`、密钥及文档链接检查；后端全量 pytest 见下述环境遗留。

**遗留**：本机裸门禁的 pytest 先受已登记的旧 editable `.pth` 影响而误导入另一 checkout；显式
`PYTHONPATH=backend` 后可收集当前仓库 `2115` 项，但停在与本轮无关的 code-mode API 异步用例。单独用
45 秒 watchdog 复现为
`TestCreateTaskCodeFlowsToManager::test_code_enable_persists_to_task` 长时间等待 event loop，未产生断言
失败；排除首个 code-mode E2E 文件后同样停在该用例，因此本轮未把全量后端写成通过。本次修改涉及的
两份测试文件已在门禁同一 Python 3.12 环境完整通过。本轮不改变 OCR 模型、裁剪算法或历史快照格式。

## 2026-07-26 · issue #10 收口清单去漂移 + `.env_example` 补后端 LLM 变量

**主题**：#11 合入后回到 #10（Storage 调用点收口）的准备工作：正文清单与实际代码已漂移，先把
真相源校准，避免开工时按错行号改错文件。顺手补齐 `.env_example` 对后端 LLM 配置的误导。

**完成内容**：
- `.env_example`：补 `DOCRESTORE_LLM_MODEL` / `DOCRESTORE_LLM_API_BASE` / `DOCRESTORE_LLM_API_KEY`
  三行（`api/app.py:186` `_auto_configure_llm` 实际读取的变量），并注明仓库里没有任何代码自动加载
  `.env`（无 python-dotenv），必须 `source`；原有 `GLM_/KIMI_/GEMINI_API_KEY` 标清只服务
  `run_e2e.py` / `bench_pipeline_parallel.py` 的 `--llm-api-key-env`，与后端配置无关。
- `docs/zh/backend/storage.md` §8 按 `dc16e0f` 逐点重测重写，拆成 8.1 写入 / 8.2 受管区读取 /
  8.3 `image_dir` 读取（不收口）/ 8.4 `FileResponse` 决策 / 8.5 删除，共 27 个调用点标注行号与目标方法。
  修掉三处实质错误：①原表把 `get_crop_image` / `get_source_image` 列进收口清单，与自己的决策 2
  和 §3 图里 `ROU -> IMG : 直读` 冲突（`image_dir` 可能是 NAS 路径或 symlink stage 目录，无法映射 key）；
  ②漏了 8 个受管区读取点（`files-index` / `files/{path}` / `code-diagnostics` / `quality` /
  `layout` / `code-layout` / `processed-image` / `upload-session-file`）；
  ③删除点行号指到了编辑保存 markdown 的写守卫（`task_manager.py:817`）而非真正的 `rmtree`（`:989,1032`）。
- 新增 §8.4 记录用户决策：**不**把 `FileResponse` 换成 `StreamingResponse`。实测 starlette 1.3.1 的
  `FileResponse` 基于 `stat()` 自动补 `ETag` / `Last-Modified` / `Range`，`StreamingResponse` 三者都没有，
  切换即改响应头，与 #8「Linux 行为零变化」冲突。三个端点只收口「取路径」（`path_for_key`），
  流式读 / presigned URL 推到 P3（#16）连同响应头变化一次评估。
- issue #10 正文按同一口径重写（两步走：先 `gh issue view --json` 落盘 + 非空校验，再
  `gh issue edit --body-file`），并把验收项补上「三个 `FileResponse` 端点响应头改造前后一致（`curl -I` 证据）」
  与「`image_dir` 四处直读点不应出现在 diff 里」。

**遗留**：#10 尚未开工（本轮只校准清单与决策，不动任何代码）。`result.json` 端点与
`_build_result_zip_bytes` 走 core 侧函数（吃 `Path`），归类为 core 收口而非 API 直读，实现时需确认
`local_workspace` 是否够用。

## 2026-07-30 · 历史开源基线与商业闭源边界

**主题**：用户确认前身 `lyty1997/DocRestore` 保持历史开源，`DocRestore-pro` 后续走全闭源商业后继；
先固定不可撤回的公开边界和商业许可生效门，不把“仓库 private”误当成已经完成换证。

**完成内容**：

- 新增 [`docs/zh/commercial-boundary.md`](commercial-boundary.md)，采用“历史开源版冻结 + 全闭源商业
  后继”，明确不走持续回流的 Open Core。按 O（已公开）、P（商业）、T（第三方）、C（客户）四类资产
  划界，并覆盖源码、prompt、测试、文档、接口、品牌、模型、客户定制和发行物。
- 通过 GitHub 只读 API 与本地历史交叉确认：公开 `main=19ca6b1`、`dev=a9fd935`（两者 tree 相同）、
  `v1.0.0=477e13e`；第一条私有后继提交为 `fffb3d5`。公开基线至审计 HEAD `9f2601c` 有 65 个提交、
  258 个变更文件，文本约 `+45,792/-2,333` 行；当前私仓 collaborator API 只返回所有者本人，
  但历史访问和离线副本仍需本人确认。
- 明确 `fffb3d5` 不是商业许可自动生效点：当前根 LICENSE、README、Sidebar 和数百个文件头仍指向
  Apache-2.0。将 `19ca6b1..C0^` 定为待换证区，只有完成权属、依赖、许可文本、provenance 和发行物
  审计后，才以显式 `C0` 提交建立商业许可边界。
- 将 `pro-architecture.md` 原“按 feature 向公版同步”的 Q5 决策更新为“公版冻结、默认不回流，
  主动公开须经 `OSS_EXPORT` 审批”；同步更新根 README 许可状态、两级文档索引、`AGENTS.md` 项目边界
  与 `codex-rules/topics.md` 规则路由，确保后续任务不会继续套用 Apache 前提。
- 登记即时供应链阻塞：`setup_mineru.sh` 无版本固定地安装当前 MinerU，自定义许可含收入/MAU 门槛与
  在线服务署名义务；商业发行默认限定为开发/benchmark-only 并排除，除非锁版本后通过法务审核。

**验证与遗留**：

- Git 祖先关系、公开/私有 SHA、tree 一致性、diff 统计和文件头数量均已只读复核；公开仓未修改，
  未创建 tag、Release 或外部交付物。
- 文档门禁见本轮验证记录。实际换证、批量文件头迁移、EULA、第三方通知、SBOM 和 CI 许可门禁均未
  实施；开始前仍需确认商业持权主体法定全称、私仓历史接收人、公开仓运营方式与主要签约法域。

## 2026-07-30 · 仓库级商业许可证迁移

**主题**：用户确认当前持权主体为个人、未来可能转公司，并确认 `DocRestore-pro` 从未向其他人开放、
共享或交付；据此实施仓库级专有许可迁移，同时保留历史 Apache-2.0 权利，不把本轮伪装成已可外发的
正式 EULA / `C0`。

**完成内容**：

- 根 `LICENSE` 改为混合许可路由：除明确的开源/第三方材料外，私有期自研材料适用
  `LicenseRef-DocRestore-Commercial`。商业声明采用 no standalone grant，取得仓库或源码本身不自动
  获得专有材料的使用、复制、修改或分发权。
- 原根 Apache-2.0 全文逐字节保存在 `LICENSES/Apache-2.0.txt`；新增商业许可文本、`COPYRIGHT.md`、
  `OPEN_SOURCE_PROVENANCE.md`、阻塞式 `THIRD_PARTY_NOTICES.md`、`TRADEMARKS.md` 与
  `legal/drafts/EULA.template.txt`。EULA 文件明确是不可随产品分发的草案，法定姓名、联系信息、法域、
  授权计量和责任条款补齐前不生成正式 `EULA.txt`。
- 按公开基线 `19ca6b1` 做逐路径迁移：公开未改文件继续 Apache-2.0；公开后修改文件和保守识别的复制
  派生文件保留原 Apache 头并增加
  `Apache-2.0 AND LicenseRef-DocRestore-Commercial` 显著修改声明；仅私有期全新且无第三方来源迹象
  的文件改用纯商业 SPDX。未对 JSON/图片硬塞非法注释。
- 单列 11 张公开基线路径迁移图片、10 张书页实拍、2 份 OCR fixture 与派生 Paddle 配置；书页照片和
  fixture 权利未核验，默认禁止进入商业发行物。记录完整 Git 历史仍含迁移前带 Apache 头的私有 blob，
  因此客户交付和未签协议的协作均不得包含 `.git`。
- 中英文 README、`pyproject.toml`、前端 `package.json` / lock 与 Sidebar 统一为商业产品口径；
  Sidebar 去除把整个产品标成 Apache-2.0 的旧文案，并移除未经确认的个人法定姓名展示。
- 新增 `scripts/check_license_boundary.py` 及纯逻辑测试，校验公开基线可达、Apache 正文逐字节保留、
  商业/混合文件头、provenance 例外、包元数据、Sidebar 和 EULA/第三方声明的阻塞状态；接入完整质量
  门禁、pre-commit 和 CI，CI 使用完整历史复现公开基线。
- Python 包元数据升级为 PEP 639：
  `Apache-2.0 AND LicenseRef-DocRestore-Commercial`，并固定 `hatchling>=1.27`。实际构建 wheel 后确认
  `.dist-info/licenses/` 同时包含根许可、Apache 全文、商业 LicenseRef、版权、开源来源、第三方声明和
  商标政策；EULA 草案未进入 wheel。
- 同步更新 `commercial-boundary.md`、Pro 架构状态、规则入口和文档索引；没有改动公开仓、没有创建
  commit/tag/Release，也没有对外发送任何文件。

**验证与遗留**：

- `python3 scripts/check_license_boundary.py` 已通过，检查相对公开基线的 264 条当前路径变化；新增门禁
  测试 `3 passed`，严格 mypy（312 个源文件）、Ruff、typos、前端 typecheck/lint、Vitest
  `344 passed`、密钥扫描、文档链接和 `git diff --check` 均通过。
- 完整 pytest 未得到终态：收集 `2119` 项（另 2 项环境 skip）后，现有
  `tests/api/test_code_mode_e2e.py` 首项超过其声明超时时间仍空等；faulthandler 显示事件循环停在
  selector，排除该文件后的套件也在早期 API 测试停止推进。本轮未修改这些业务测试逻辑，不把中断写成
  通过；新增许可证门禁的聚焦测试已单独通过。
- 外部发行 `C0` 仍被以下事项阻塞：个人法定姓名与签约法域、律师审核后的正式 EULA、锁定的依赖/模型
  清单、第三方许可证与再分发审计、SBOM、发行 allowlist、安装器/容器许可表面和真实交付物逐文件复核。

## 2026-07-30 · 第三方许可开发期审计

**主题**：在商业安装包尚未启动、产品仍需继续开发的前提下，先扫描 Python/npm、OCR/NER 模型、
GPU/外部工具、Logo/图标和测试素材，区分“可以闭源商用”“可以使用但交付有条件”和“当前不得进入
商业发行物”，不提前创建 `C0`。

**完成内容**：

- 新增 [`docs/zh/third-party-license-audit.md`](third-party-license-audit.md)，明确本轮是源码树和
  manifest 的开发期审计，不是最终安装包 notice/SBOM。Python 依赖大多使用 `>=`，Paddle/DeepSeek
  模型和部分安装命令仍动态解析，因此本机 Conda 环境、模型缓存和当前解析样本均不得当成发行清单。
- 轻量 Python 主运行时总体使用 MIT/BSD/Apache 等兼容许可；NumPy、OpenCV、PDFium 等二进制 wheel
  必须从最终 artifact 原样收集完整第三方许可证。`easydict` 为 LGPL-3.0，首版商业包建议替换；DeepSeek
  上游列出的 PyMuPDF 不在当前项目安装路径中，维持未批准状态。
- PaddlePaddle/PaddleOCR/PaddleX、DeepSeek-OCR-2 主体与已核模型卡原则上兼容商用，但当前 PaddleX
  解析样本中的 `aistudio-sdk` 未找到明确再分发许可；OCR/GPU 环境在解决该问题、锁版本/hash、逐项
  审 NVIDIA redistributable 范围前不得整体随包交付。MinerU 继续限定为开发/评测并排除。
- 前端 lock 共 650 个非根路径条目、643 个唯一规格；运行图 199 个唯一版本全部为
  MIT/BSD-2-Clause/ISC，未发现 GPL/AGPL/LGPL/MPL/未知。登记 `@arnog/colors@0.5.0` notice 缺口、
  KaTeX 字体/OFL-1.1、Marked 附加通知和禁止交付 `node_modules` 等条件。
- spaCy 与官方中英文 `*_core_web_md` 3.8.0 模型包均标记 MIT，同时要求保留官方来源清单；正式构建
  不得使用 `spacy download latest`，改为固定 wheel/hash。
- 本地核对 `logo_light.png` 的 C2PA 声明确认为 Google Generative AI/SynthID 产物；当前 Logo 可作
  开发占位，但不视为权属清晰、可独占的正式商业品牌。书页/屏幕照片、相关 fixture、未使用的第三方
  社交图标和模型缓存全部排除商业发行。
- 扩充根 `THIRD_PARTY_NOTICES.md` 的当前发现和阻塞清单；在商业边界文档中增加“权属—仓库许可—
  客户合同—订单—技术授权—第三方 carve-out—收款税务”的分工，并明确个人法定姓名只进入最终
  EULA/合同、订单和凭证，不写入源码文件头或提交身份证号。

**验证与遗留**：

- 本轮只修改许可/设计文档，没有生成、打包或对外发送安装器、容器、wheel、模型或前端 bundle；
  `C0` 保持暂缓。
- `python3 scripts/check_license_boundary.py`、文档链接、敏感信息扫描、typos 和 `git diff --check`
  均通过；许可证门禁聚焦测试 `3 passed`。测试需显式使用仓库 `backend` 作为 import path，未运行与
  本轮文档改动无关的完整业务测试。
- 发行路线启动后仍须按 Windows/Linux、CPU/GPU 建精确 lock/hash，生成真实 artifact 的 SBOM 和
  notice，解决 `aistudio-sdk`、`easydict`、`@arnog/colors`、NVIDIA runtime 和正式 Logo，再执行
  逐文件 allowlist 审计。

## 2026-07-30 · 移除弃用的第三方文档解析链

**主题**：按产品决策彻底停止使用 MinerU，删除仓库内的安装、执行和成对评测入口；保留与该组件无关、
仍可独立验证 PaddleOCR-VL 产品链路的通用 benchmark 工具。历史进度与冻结归档继续保留已经发生过的
选型事实，不把历史记录改写成“从未评测”。

**完成内容**：

- 删除 `scripts/setup_mineru.sh`、`scripts/bench_quality/run_mineru.py`、仅用于双系统盲评的
  `judge.py` 和对比报告 `report.py`，同时移除仓库内相应 mypy 生成缓存。
- 保留 `render_inputs.py` 与 `run_paddle.py`，将输入渲染说明改为 PaddleOCR-VL 单引擎质量评测契约，
  不再要求已弃用组件的环境或产物。
- 清理当前商业边界、第三方许可审计和 notices 中的组件条目；PDF/PPT 与 bbox 高亮设计改为
  “PaddleOCR-VL 唯一主链 + DocRestore 自研展示层”的独立契约，源码注释不再声明第三方实现参考。
- 许可证边界门禁新增删除状态处理及单元测试：删除公开基线文件不需要读取不存在的文件头，但其他新增、
  修改、复制和重命名路径仍执行原有商业/混合许可检查。

**验证与遗留**：

- 活跃代码、配置、当前设计与许可文档中对 `MinerU` / `magic-pdf` / `magic_pdf` 零命中；剩余命中仅在
  `docs/zh/progress.md` 和冻结 `docs/progress.archive.md` 的历史记录中。
- `python3 scripts/check_license_boundary.py` 通过（相对公开基线检查 272 条路径变化）；Ruff 与严格
  mypy 对受影响 Python 脚本通过；许可证门禁和 Paddle worker 聚焦测试 `36 passed`。
- 前端 typecheck、lint 通过（lint 保留 2 条与本轮无关的 Fast Refresh warning）；版面色表与 overlay
  聚焦测试 `2 files / 9 tests passed`。
- typos、Markdown 链接、敏感信息扫描和 `git diff --check` 均通过。未删除仓库外的 Conda 环境、
  用户级模型缓存或其他主机资源，也未生成或对外分发安装包、模型或 benchmark 产物。

## 2026-07-30 · Windows 外壳 + 托管 WSL2 产品架构

**主题**：在 Windows 用户需要完整 OCR、vLLM 又不支持 Windows 原生的前提下，将首版商业桌面形态
收敛为“Windows 安装器/Launcher/WebView2 + 托管 WSL2 Linux Core/OCR + 本机 NVIDIA GPU”，并把
可安装、可更新、可诊断、可安全卸载的产品契约写成专项设计，而不是只给开发者一组 WSL 命令。

**完成内容**：

- 新增
  [`docs/zh/windows-wsl2-product-architecture.md`](windows-wsl2-product-architecture.md)，作为
  Windows 控制面、托管发行版、GPU 认证、loopback 网络、跨边界数据流和完整生命周期的设计真相源。
  主路线已经确认；随机端口、租约、更新和删除等详细取舍仍待评审，文档不冒充已实现。
- 首版只认证仍受支持的 Windows 11 x64、WSL2 ≥2.4.4 与 RTX 30/40 候选机型；RTX 50 单独认证，
  RTX 20/低显存/无 NVIDIA GPU 显式进入 basic 或远程候选，不静默伪装成完整 VL。发布性能门禁固定为
  同机对照：热机 20 页吞吐不低于原生 Linux 90%，热机单页 P95 不高于原生 Linux 1.15 倍。
- 冻结 Windows/WSL 所有权边界：FastAPI、Pipeline、SQLite、OCR、模型和工作区全部留在 WSL ext4；
  Windows 只做安装、授权、启停、健康检查、文件导入导出、UI 和诊断。禁止用 `/mnt/c`、`\\wsl$`、
  全局 `.wslconfig` 或 `wsl --shutdown` 走捷径。
- 补全 `.wsl` 构建与注册、`wsl-distribution.conf`、前台 `runtime-host`、框架/模型级 GPU smoke、
  定向终止和结构化错误码。Launcher 与 runtime 使用租约回收崩溃/注销后的残留进程，避免 vLLM
  无主占用 GPU。
- 生产 SPA 改为由 WSL FastAPI 同源提供，明确 Host/Origin、CSP、CSRF、WebSocket 和短期 session
  契约；登记当前 query token 实现差距。WSL/VHDX 不是可信或源码保护边界，静态数据依赖 ACL 与
  BitLocker，本机管理员、同用户进程和 WSL root 不在防护范围。
- 更新流程增加 maintenance lock、停写、SQLite WAL checkpoint/close、DB 副本迁移、单写者和
  release/DB generation 原子切换；新版本开始接单后禁止回滚到旧快照丢弃新任务。完整卸载前的有效
  备份必须位于产品删除根之外并完成 hash、可读和恢复抽检。
- 同步修订 Pro 总体架构、部署、OCR、Storage、ProcessSupervisor、历史阻碍报告、商业边界和中英文
  文档索引，Windows 原生 Job Object/basic 保留为未来兼容轨，不再阻塞首版主路径。

**验证与遗留**：

- 新设计 3 个、Pro 总体架构 4 个、ProcessSupervisor 1 个 PlantUML 块均完成提取、编译、写回和
  再编译；全仓图表门禁通过。
- Markdown 链接、typos、敏感信息扫描、许可证边界门禁与 `git diff --check` 均通过。本轮是纯设计
  变更，没有修改运行代码，也没有生成安装器、rootfs、模型包或外部交付物。
- W0 Windows 实机/GPU 性能 spike、生产 runtime、同源 session、租约、签名发行版、更新回滚和
  Windows CI 均尚未实现；正式 EULA、依赖/模型再分发、SBOM、代码签名和外部发行 `C0` 继续阻塞。

## 2026-07-30 · 工作区分批提交与许可证迁移锚点

**主题**：按许可迁移、MinerU 清理和 Windows/WSL2 架构三个独立责任边界提交现有工作区，并在提交后
回填不可预先生成的许可证迁移 SHA。

**完成内容**：

- `20edfc7af9e205a06fa5c2db92f831aa0562fec1` 固化仓库级商业许可、第三方审计、文件头、产品许可表面
  与许可门禁，作为正式 `LICENSE_MIGRATION_SHA`。
- `7817025` 独立删除 MinerU 安装/评测链及当前引用；`b27f4aa` 独立提交 Windows 外壳 + 托管 WSL2
  产品架构和同步文档。
- `OPEN_SOURCE_PROVENANCE.md`、商业边界事实源和许可证检查器改为校验真实迁移 SHA 是当前 `HEAD`
  的祖先；外部发行 `C0_SHA` 继续保持 pending。

**验证与遗留**：

- 每批提交前均完成 staged diff/路径边界检查；许可聚焦测试、Ruff、聚焦 mypy、前端
  typecheck/lint、文档链接、PlantUML、敏感信息和许可门禁按改动范围通过。
- 全量 pre-commit 的 Ruff、前端 typecheck/lint/Vitest、敏感信息、文档和许可门禁通过；全量 mypy
  仍被既有 OCR 类型错误阻塞，`typos --all-files` 仍会把未改 PNG Logo 当文本扫描。二者未用放宽门禁
  或修改无关业务代码掩盖。
- 本轮只在本地 `dev` 分支创建提交，未 push、未创建 tag/Release，也未对外分发源码或发行物。

## 2026-07-30 · 修复 pre-commit 全量门禁

**主题**：清除许可证迁移后全量 pre-commit 暴露的 OCR 类型错误与 Logo 二进制误扫，同时统一本地
提交门禁和 CI 质量脚本的 mypy 检查集合。

**完成内容**：

- 将 ngram logits、测试辅助函数和预处理输入的静态注解从 dtype 专用 Tensor 别名调整为
  `torch.Tensor`，不改变运行时 dtype；对 transformers 未标注工厂使用带原因的最小范围忽略并立即
  收窄返回类型。
- DeepSeek 真机测试通过 `pytest.importorskip("torch")` 表达可选依赖，避免严格类型检查中的
  模块与 `None` 重赋值。
- pre-commit 的 mypy hook 改为单次检查 `backend tests scripts`，与 `check_quality.sh` 对齐；
  typos hook 只接收 pre-commit 识别出的文本文件，PNG Logo 不再进入拼写检查。
- 两个曾受并行 pre-commit 临时 stash 竞态影响的 Logo 已用 Git binary diff 精确恢复，并核对
  SHA-256 与 `HEAD` 一致；后续 pre-commit 验证必须串行执行。

**验证与遗留**：

- 严格 mypy 全项目检查通过（309 个源文件）；受影响 Python 文件 Ruff 通过。
- OCR 聚焦测试 `13 passed, 4 skipped`；跳过项均为缺少 GPU、模型或测试图片的既有真机条件。
- 完整 `pre-commit run --all-files` 通过，覆盖严格 mypy、Ruff、typos、前端 typecheck/lint/Vitest、
  敏感信息、文档链接和许可证边界；`git diff --check` 通过。
- 本轮未改变 OCR 运行行为，没有提交、push、创建 tag/Release 或对外分发产物。

## 2026-07-31 · 修复输入裁剪 review 的 stage 软链与视口同步问题

**主题**：闭环两条 P2 review：服务器文件 stage 后 PPT 手动裁剪图片 404，以及“保持整图”后裁剪状态
与缩放视口不一致。

**完成内容**：

- 抽取 crop/source 共用词法文件解析器：拒绝空名、绝对路径、`..` 和任意中间级软链目录；允许
  `_stage_files` 创建的最终级图片软链，但链接名与真实目标都必须是白名单后缀普通文件，断链、
  目录目标和伪装图片后缀均拒绝。普通嵌套上传目录保持可用；校验后锁定当时解析出的真实目标，
  避免响应前替换 stage 叶子软链而改变读取对象。
- `/crop/image` 不再因最终软链解析到 stage 根外而误报 404；任务源文件端点同步收紧中间软链边界。
  设计文档明确：叶子软链例外依赖当前鉴权后的单用户自部署信任模型，多租户形态必须改用 stage handle
  与服务端清单。
- `CropPanel` 点击“保持整图”时复用同一个 `fullBox` 更新提交状态并立即调用
  `zoomRef.current?.refit(fullBox)`；回归测试用真实 ref handle 形状锁定同步调用。
- 同步更新后端 API / 存储边界、前端交互契约和已知问题台账。

**验证与遗留**：

- 当前工作区源码下的后端同步聚焦回归 `12 passed`；受影响 3 个 Python 文件 strict mypy 与 Ruff
  通过。覆盖标准 `_stage_files` → crop resolver、普通嵌套目录、合法叶子软链、根内/根外中间软链、
  绝对/`..`、非图片/伪装后缀、断链和目录目标。
- 前端聚焦 Vitest `2 files / 6 tests`、全量 Vitest `42 files / 344 tests`、typecheck 通过；
  ESLint 0 error，保留 `MarkdownWysiwygEditor.tsx` 既有 2 条 Fast Refresh warning。
- typos、密钥扫描、Markdown 链接、`git diff --check` 通过。串行全量 pre-commit 中 mypy、Ruff、
  typos、前端 typecheck/lint/Vitest、密钥与文档 hook 均通过；唯一失败是本轮开始前已存在的 Logo
  工作区改动：`logo_light.png` 为 PNG，而许可边界脚本把相对公开基线的修改归为 text/mixed。
- 已启动本地 Vite 并检查 `screenshots/current.png`；主表单渲染正常。本轮没有视觉布局变更，
  “保持整图”状态同步由交互回归直接验证。截图同时暴露既有 `logo_dark.png` 被删除并改名为
  `logo-dark.png`、而 `Sidebar.tsx` 仍引用旧名，暗色 Logo 显示破图；未在本 review 修复中改动该资产。
- 本机 `docrestore` editable install 仍指向另一 checkout，测试已按既有台账用 `PYTHONPATH=backend`
  锁定当前源码。当前环境走 `AsyncClient` 或直接触发 `asyncio.to_thread` / `FileResponse` 的 API 用例
  仍会无输出挂起，因此新增 source-images HTTP 断言未在本机跑到终态，不冒充通过；同步 resolver
  回归锁住本次核心路径。Windows junction 拒绝依赖逐级真实路径比较，本轮未在 Windows 实机验证。
- 未提交、push、创建 tag/Release，未触碰用户数据或外部系统；临时 Vite 服务已停止。

## 2026-07-31 · 精确放行替换后的商业二进制 Logo

**主题**：修复许可门禁把公开基线路径上的替换 PNG 当成 mixed 文本读取的问题，同时避免扩展名级豁免。

**完成内容**：

- 新增 `commercial-binary` 许可分类，仅包含
  `frontend/public/logo_dark.png` 与 `frontend/public/logo_light.png` 两个精确路径，分别绑定 raw
  SHA-256 `763dc858…e4eee9`、`78515eb4…8d35c7`。
- 当前两个下划线文件名均存在并与 `Sidebar.tsx` 引用一致；上一轮截图记录的暗色 Logo 临时改名状态
  已由用户后续替换消除，不再是运行时遗留。
- 仓库契约无条件校验两张资产存在、非 symlink、普通文件、PNG 签名和内容哈希；删除明确失败，路径
  变化还必须在 `OPEN_SOURCE_PROVENANCE.md` 同时记录精确路径与 SHA-256。近似文件名、其他 PNG 和
  新增二进制不获放行。
- provenance、商业边界、第三方审计与通知同步区分：公开基线旧 light Logo 的 Google C2PA/SynthID
  历史仍保留；当前替换 payload 未携带该元数据，但正式对外品牌发布仍需创作/委托、工具条款、素材与
  转让证据，门禁通过不等于 `C0` 或商标权审批完成。
- 已知问题台账记录“二进制资产不可嵌 SPDX”应采用精确路径、哈希与格式校验，不得塞入
  `SPECIAL_PATHS` 或按 `.png` 整体跳过。

**验证**：

- 许可门禁纯逻辑测试 `9 passed`；覆盖精确 allowlist、近似路径不放行、正常 PNG、缺失/改名、symlink、
  非 PNG、哈希漂移、删除和 provenance 哈希漂移。
- `python3 scripts/check_license_boundary.py` 通过，共检查相对公开基线的 289 条路径变化。
- 受影响脚本/测试 strict mypy、Ruff、typos、文档链接和 `git diff --check` 通过。
- 串行 `pre-commit run --all-files` 全部通过：mypy、Ruff、typos、前端 typecheck/lint/Vitest、
  密钥扫描、文档链接与商业许可边界均为绿色。
- 未提交、push、创建 tag/Release 或对外分发资产。

## 2026-07-31 · W0 本机 Linux VM PaddleOCR-VL 初始基线

**主题**：在开始 Windows/WSL2 实机对照前，先固定当前本机 PaddleOCR-VL 的可复现性能分母。当前
Linux 运行在 QEMU/KVM 虚拟机并使用 GPU 直通，因此本轮只记为 Linux VM 初始基线，不冒充裸机
Linux 或已经完成 W0 认证。

**环境与口径**：

- 代码为 `9b4ba2b26bb5fc3d0f2e8896cc4a618be544e35a`；Ubuntu 24.04.3、Linux 6.14，
  48 vCPU AMD EPYC 7K62、251 GiB RAM。
- GPU 为 RTX 4070 SUPER 12 GB（12282 MiB）、驱动 580.95.05、compute capability 8.9；
  benchmark 手工指定当前 `gpu_balanced` 对应的
  `backend/docrestore/resources/ppocr_vl_backend_lowmem.yaml`，模型为 PaddleOCR-VL-1.6-0.9B。
  脚本没有调用硬件 profile resolver，故有效配置中的 resolved profile 仍为空，不能把这次运行记录成
  自动解析到 `gpu_balanced`。
- 输入固定为 `test_images/screen_photos` 11 页和 `test_images/pdf_pages` 前 9 页，共 20 页、
  13,479,711 bytes；按 `相对路径 + 文件 SHA-256 + 换行` 顺序拼接后的清单 SHA-256 为
  `d1d1c7e655c6728f56803cb48b65e92eb88f0817395b4646ed48c0fce2b10a57`。
- 为取得真实逐页延迟，使用 `--batch-size 1`。当前 `PaddleOCREngine.ocr_batch()` 本身仍逐页调用
  `ocr()`，因此与产品 `gpu_balanced` 的 batch=2 在 Paddle 执行路径上等价；batch≥2 时现有
  benchmark 只会把整轮时长均摊到每页，不能计算真实 P95。
- 脱敏后的硬件、依赖、模型、有效参数、输入清单、40 个逐页样本、结果与原始证据哈希已固化到
  [`benchmarks/w0/20260731-linux-vm-rtx4070-super-paddleocr-vl.yaml`](../../benchmarks/w0/20260731-linux-vm-rtx4070-super-paddleocr-vl.yaml)；
  原始 OCR 目录继续只在本机 `output/` 保存。

```bash
conda run -n docrestore python scripts/bench_ocr.py \
  --engine paddle-ocr \
  --preset baseline \
  --images-root test_images \
  --subdirs screen_photos,pdf_pages \
  --output output/bench/w0_linux_vm_paddle_gpu_balanced_p95_20260731_1124 \
  --gpu-id 0 \
  --warmup 1 \
  --runs 2 \
  --batch-size 1 \
  --limit 20 \
  --gpu-sample-interval-ms 500 \
  --backend-config backend/docrestore/resources/ppocr_vl_backend_lowmem.yaml
```

**结果与验真**：

- 冷初始化 58.702 秒，1 页 warmup 11.017 秒；两轮 20 页分别 75.458 / 70.699 秒，
  平均 73.078 秒，热吞吐 0.2737 页/秒。
- 40 个真实逐页样本按 inclusive 线性分位口径统计：mean 3.6539 秒、P50 2.8580 秒、
  P95 6.7566 秒、min 1.3411 秒、max 10.4759 秒。屏拍 22 个样本的 P95 为 4.3156 秒；
  PDF 页 18 个样本的 P95 为 10.3091 秒。
- 500 ms GPU trace 共 435 个采样，覆盖初始化至关闭：峰值显存 8803 MiB、GPU 利用率
  mean/P95/max 为 17.9% / 70% / 100%、峰值温度 76°C、峰值功耗 174.50 W。均值包含模型启动、
  CPU 前后处理和空档，不能解释成纯推理利用率。
- 两轮均为 20/20 非空 `result.mmd`、20/20 可解析且字段完整的 `coordinates.json`，共 554 个
  `input` 坐标空间版面项。15/20 页两轮字节完全一致；另 5 页的字符序列相似度为
  0.992864～0.999395，说明生成链存在小幅非确定性，不能把“文件存在”代替语义质量验收。
- 正常关闭后未发现 `paddleocr` / `vllm` / worker / benchmark 孤儿进程，8119 端口不再监听，
  GPU 回到 15 MiB 空闲基线。原始产物约 3.0 MiB，位于上述 Git ignore 目录；其中含 OCR 正文，
  不提交、不上传，按敏感数据处理。

**限制与下一步**：

- 这是 QEMU GPU 直通 Linux VM 数据，不满足“同一物理机器原生 Linux 与 WSL2”的最终认证口径；
  后续同机对照必须复用相同 commit、模型、backend YAML、输入清单和分位算法。
- warmup 后的第 20 个计时页命中当前 `paddle_restart_interval=20` 的 client worker 重启策略；
  本轮保留该真实产品成本。后续 W0 runner 应同时区分纯热推理与含生命周期策略的端到端指标。
- 现有脚本尚未自动采集 CPU/主机内存/磁盘、分阶段时间、环境清单、导出正确性和 50 个连续任务稳定性；
  本轮只完成一个初始性能分母，不代表 §11 的 W0 发布门禁已经通过。

## 2026-07-31 · 校准 Windows/WSL、C0 与商业验证 Issue 路线

**主题**：在 GitHub-hosted Actions 暂不可用、Windows/WSL 实机 benchmark 延后期间，把仍可本地推进的
生产运行时、发行物前置、商业合规和客户发现工作纳入可独立验收的 issue，避免重复创建 Storage 任务。

**完成内容**：

- 复核 [#10 Storage 生产调用点收口](https://github.com/lyty1997/DocRestore-pro/issues/10)：正文已于
  2026-07-26 写明 27 个调用点、4 个 `image_dir` 排除点、3 个 `FileResponse` 响应头等价检查及回归
  门禁；当前状态是“验收已定义、尚未实施”，因此未创建重复 issue。
- 将 [#12](https://github.com/lyty1997/DocRestore-pro/issues/12) 从已淘汰的 Windows 原生
  Paddle/llama.cpp spike 校准为 W0 WSL2 GPU 可行性与同机 benchmark；加入本机可先完成的 runner
  清单和最终 90% 吞吐、1.15 倍 P95 门禁，明确现有 Linux VM 数据不能关闭 W0。
- 将 [#13](https://github.com/lyty1997/DocRestore-pro/issues/13) 更新为当前已确认的“Windows 外壳 +
  托管 WSL2 Linux 运行时”Epic，并挂接 W0–W5 路线、依赖与最终产品验收。
- 新建 [#46 W1 Linux 生产 runtime](https://github.com/lyty1997/DocRestore-pro/issues/46)，由 #10 阻塞；
  验收覆盖 `runtime-host`、静态 SPA、固定数据根、脱离源码 checkout 启动和无孤儿进程。
- 新建 [#48 W2 可复现 WSL/staging artifact](https://github.com/lyty1997/DocRestore-pro/issues/48)，由
  #46 阻塞；技术构建可在内部推进，但对外分发继续受 C0 控制。
- 新建 [#47 C0 商业发行生效门](https://github.com/lyty1997/DocRestore-pro/issues/47)，统一跟踪权属、
  依赖/模型锁、许可证 allowlist、真实 artifact SBOM、EULA、签名和逐文件复核。
- 新建 [#49 商业验证 v0](https://github.com/lyty1997/DocRestore-pro/issues/49)，跟踪 ICP 假设、权利
  清晰演示、定向触达、访谈和付费试点信号；C0 前不分发 Pro 二进制或处理真实敏感客户材料。
- 新建 [#50 离线备份与无 Actions 同步](https://github.com/lyty1997/DocRestore-pro/issues/50)，跟踪
  `git bundle`、第二位置恢复演练、ignored benchmark 原始证据独立备份和本地质量门禁。

**验证与边界**：

- 通过 GitHub CLI 复查 #10、#12、#13、#46–#50 均为 Open，远端标题和链接存在。
- 本轮只改变私有仓库 issue/规划元数据和本进度记录；没有修改产品代码、运行测试、push commit、
  创建 Release/tag、分发二进制或触碰客户数据。

## 2026-07-31 · issue #50：离线加密备份工具与本机恢复演练

**主题**：在 GitHub-hosted Actions 不可用时，把私有 Git 历史、已提交 benchmark snapshot 和 ignored
原始证据做成可独立复验的加密备份；不把“本地通过”冒充远端 CI。

**完成内容**：

- 新增 `scripts/offline_backup.py`，提供 `create` / `verify` 两个命令：创建 `git bundle --all`，经
  `git bundle verify` 后仅保留 AES-256 密文；恢复到独立 bare 仓，逐项核对 HEAD、refs 摘要、commit
  数量并运行 `git fsck --full`。
- ignored 的 `output/bench/` 和显式 allowlist 输入直接以流式 tar 进入 OpenSSL，不落明文中间包；使用
  AES-256-CBC + PBKDF2-HMAC-SHA512，并以独立派生 key 做 Encrypt-then-HMAC-SHA256。复验时先验密文
  HMAC，再流式解密重算文件树，不把 OCR 原始内容解压到磁盘。
- 结构化 `benchmarks/w0/` snapshot 从记录的 `HEAD` Git blob 导出，不读取脏工作树；恢复时同时核对
  blob identity、SHA-256 和路径映射。manifest 与 verification 保持明文可审计，但分别由带随机盐的
  PBKDF2-HMAC-SHA256 sidecar 认证，不写备份根、源仓或口令绝对路径。
- 新增 `docs/zh/offline-backup.md` 和 11 个聚焦测试，锁定真实 Git refs / symbolic refs 恢复、raw +
  ignored 输入往返、dirty snapshot 仍取 HEAD、元数据篡改、目标与恢复根重叠、原子写 symlink、口令
  权限和证据路径穿越。
- 2026-08-11 提交前复核修复四类完整性缺口：旧 manifest/verification 未认证，可同步篡改 snapshot
  与摘要或伪造 clean/remote-CI；`--allow-dirty` 会复制工作树 snapshot；bundle/fetch 会把 symbolic
  ref 展平；固定 `.verification.json.tmp` 可经预置 symlink 覆盖当前用户可写的仓外文件。当前 schema
  v2 已 fail-loud，并拒绝密文目标、临时明文恢复根和源码树相同或互相嵌套。
- 修正 `ocr/preprocessor.py` 对已安装/未安装 `transformers` 两种 mypy 环境的类型漂移：将 tokenizer
  工厂先收窄为稳定 callable，移除会在一侧环境变成 `unused-ignore` 的局部豁免。

**本机证据**：

- 2026-07-31 首轮 schema v1 演练曾从密文恢复 `dev` HEAD
  `3d9935bc9d88909e9cf49cd708b702df86a10003`，共 10 个 refs、525 个 commits；恢复仓
  `git fsck --full`、refs/object-id 摘要和 HEAD 全部一致。2026-08-11 的 schema v2 安全加固后，这组
  数据只作为历史演练证据，不替代新 schema 在第二位置的独立复验。
- 加密证据包覆盖 181 个文件、8,263,021 bytes：包含 raw benchmark 树和 snapshot 实际引用但未受
  Git 跟踪的 9 张 PDF 页输入；结构化 snapshot 另有 1 份。
- 当前工作区非干净，manifest 明确记录 bundle 不含未提交修改；本机 staging 只用于演练，不作为第二
  存储位置或完成验收。

**验证与遗留**：

- schema v2 聚焦验证：`tests/scripts/test_offline_backup.py` 为 `11 passed`；相关 mypy strict、Ruff
  check / format 与 `git diff --check` 通过。
- 首轮 sandbox 内全量脚本的 pytest 停在 `tests/api/test_code_mode_e2e.py`；诊断确认线程完成回调已进入
  event loop ready 队列，但 sandbox 的 SelectorEventLoop self-pipe 未唤醒。相同 py3.12 环境在 sandbox
  外聚焦复跑为 `3 passed in 0.43s`，且父提交同样可复现 sandbox 挂起，故没有用业务兜底掩盖工具限制。
  2026-08-11 随后在 sandbox 外完整运行 `PYTHONPATH=backend bash scripts/check_quality.sh` 通过：mypy
  strict 313 文件、Ruff、typos、密钥扫描、文档链接和许可边界全绿；Python 为
  `2168 passed / 27 skipped`，前端为 `42 files / 344 tests passed`，lint 仅有 2 条既有 Fast Refresh
  warning、无 error。27 个 skip 中 19 个是已登记的真实 OCR fixture 缺失基线，未扩大零覆盖面。
- 首次 `dev` push 被 GitHub `GH007` 邮箱隐私保护拒绝，远端未发生变化。仅对 10 个未推送提交重建
  作者/提交者邮箱为 `56671513+lyty1997@users.noreply.github.com`，逐条确认 tree、message、姓名与时间
  均未变化，并把许可证迁移锚点更新为新祖先 `20edfc7`。历史 benchmark 与 schema v1 恢复证据仍保留
  实际运行时的旧 SHA `9b4ba2b26bb5fc3d0f2e8896cc4a618be544e35a` /
  `3d9935bc9d88909e9cf49cd708b702df86a10003`；对应待发布的同 tree 提交为
  `ac922f47257bf330563018dc177a973224c85329` / `70a03640f85de85768a33ede7c522dba81d9dc04`。
- 已发现本人局域网 NAS 这一独立 CIFS 存储，但当前以只读方式挂载；把含私有 Git 历史和 OCR/输入证据
  的**加密密文**写入该具体外部位置仍需用户明确授权，故尚未把 #50 标记完成，也未开始 #10。
- 本轮不创建 Release/tag，也不向公开 registry/remote 或第三方网盘上传；远端操作仅限私有
  `DocRestore-pro` 的 `dev -> main` 流程。恢复口令未写入仓库、日志或对话输出；Windows 设备侧传输与
  复验继续作为设备就绪后的条件项。

## 2026-07-31 · issue #10：Storage 生产调用点收口

**结论**：本地 LocalFS 形态的生产调用点已经收口，达到 #10 的代码验收口径；这不等于已经可以直接
替换 S3/MinIO，SQLite 从绝对路径迁到 key 与对象存储实现仍属于 #16。

**完成内容**：

- `create_app()` 每个应用只创建一个 `LocalFileSystemStorage`，同一实例挂到 app state，并注入
  `TaskManager` 与应用级 `UploadRuntime`；上传会话不再使用模块全局表，双 app 相互隔离，启动回滚和
  shutdown 均清除旧 manager。
- `TaskManager` 成为完整输出工作区 owner：文档、代码、PPT 三模式都在
  `local_workspace(prefix)` 内运行 Pipeline，正常、异常和取消路径均在终态提交前 `absorb`；默认
  output_dir 也从注入 Storage 的 outputs 根生成。DB 水合与 Markdown 编辑改走 Storage，并拒绝
  跨任务 prefix 的历史/篡改结果路径。
- API 的 assets、files-index、代码读写与诊断、quality、layout/code-layout、result.json、download
  和 processed image 已按简单对象或短工作区接入 Storage；`FileResponse` 保留 GET/HEAD、ETag、
  Last-Modified、Accept-Ranges 和 Range 206。crop/source 四条外部 `image_dir` 读取保持排除项。
- 上传继续按 64 KiB 流式写工作区，预览/单删/TTL/shutdown 分别使用路径桥、对象删除和 prefix 删除；
  upload/complete/delete 统一会话锁，拿锁后重验 completed。清理失败保留记录可重试，取消清理等待
  物理删除完成，任务引用按 canonical 路径识别 `dir/.` 与目录软链别名。上传请求取消、异常或 absorb
  失败会回滚当前半文件和本请求所有尚未登记的已完成文件；创建任务在 session lock 内完成认领，TTL
  清理拿锁后重新收集引用，关闭旧 snapshot 误删窗口。
- shutdown 将预热、NER、TaskManager、上传清理、Pipeline 和 DB 拆为隔离步骤：前序失败不阻断后续
  资源释放，最后传播首个异常，并始终清除迁移期全局 manager 引用。
- 任务删除改为 canonical prefix 协调与 Storage → DB → 内存事务；共享 prefix 不删产物，Storage
  失败不动元数据，DB 失败可幂等重试。取消任务先等失败产物 absorb，取消删除先等实际 rmtree 收尾，
  active/resume/delete/create 不再并发复用同一工作区。
- `LocalFileSystemStorage.list_keys(prefix)` 只返回规范 prefix 自身或子 key；同受管根内指向兄弟任务
  的叶子软链会跳过并留痕。质量报告只降级 JSON/编码损坏，权限、磁盘等 I/O 错误不再伪装成空报告。

**验证证据**：

- 专项：TaskManager `85 passed`，upload `35 passed`，Storage routes `12 passed`、wiring
  `2 passed`、output boundary `17 passed`；最新 upload + Storage route 定向组合 `47 passed`；
  API + Pipeline + Storage 合并回归 `834 passed / 17 skipped`。
- 完整 `PYTHONPATH=backend bash scripts/check_quality.sh` 通过：Python
  `2162 passed / 27 skipped`（OCR fixture 19/19 基线未扩大）、前端
  `42 files / 344 tests passed`，mypy strict 313 文件、ruff、typos、密钥扫描、文档链接和许可边界
  全绿。前端 lint 仅有既有 Fast Refresh 2 条 warning，无 error。
- `docs/zh/backend/storage.md` 的 PlantUML 在最终文档写回后重新提取编译通过。

**边界与遗留**：

- `image_dir` 仍可指向 NAS/stage/上传目录，不强制复制进 outputs；PDF/PPTX ingest 的派生 PNG 写入是
  既有例外。输入全量纳管、多租户 prefix 和 S3/MinIO 留 #16/#17。
- 19 条真实 OCR fixture 用例在本机无对应数据而按已登记基线 skip；本轮没有把 skip 当作真跑证据。
- 未修改远端 issue、未 commit、未 push，也未开始 Windows/WSL benchmark。
