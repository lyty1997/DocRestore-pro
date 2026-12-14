/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 简体中文翻译（默认语言，也是翻译键的来源）
 */

export const zhCN = {
  // ── 通用 ──
  "common.cancel": "取消",
  "common.confirm": "确认",
  "common.delete": "删除",
  "common.save": "保存",
  "common.saving": "保存中...",
  "common.saveFailed": "保存失败",
  "common.retry": "重试",
  "common.loading": "加载中...",
  "common.close": "关闭",
  "common.clear": "清除",
  "common.enabled": "已开启",
  "common.disabled": "已关闭",
  "common.preview": "预览",
  "common.edit": "编辑",
  "common.dateLocale": "zh-CN",

  // ── 状态（任务列表 + 任务详情共用）──
  "status.pending": "等待中",
  "status.processing": "处理中",
  "status.completed": "已完成",
  "status.failed": "已失败",

  // ── 侧边栏 ──
  "sidebar.newTask": "新建任务",
  "sidebar.expandSidebar": "展开侧边栏",
  "sidebar.collapseSidebar": "折叠侧边栏",
  "sidebar.expand": "展开",
  "sidebar.collapse": "折叠",
  "sidebar.switchDayMode": "切换日间模式",
  "sidebar.switchNightMode": "切换夜间模式",
  "sidebar.dayMode": "☀ 日间模式",
  "sidebar.nightMode": "☾ 夜间模式",
  "sidebar.apiTokenSettings": "API Token 设置",
  "sidebar.apiToken": "API Token",
  "sidebar.resizeSidebar": "调整侧边栏宽度",
  "sidebar.copyright": "© 2026 DocRestore Pro",
  "sidebar.licenseSummary": "Apache License 2.0",

  // ── 任务列表 ──
  "taskList.title": "任务列表",
  "taskList.empty": "暂无任务",
  "taskList.loadMore": "加载更多",
  "taskList.deleteItem": "删除此任务",
  "taskList.cannotDeleteRunning": "任务运行中，请先取消再删除",
  "taskList.deleteConfirmTitle": "删除任务",
  "taskList.deleteConfirmMessage": "确定删除任务 {id} 及其全部产物吗？此操作不可恢复。",
  "taskList.clearFinished": "清理已结束",
  "taskList.clearFinishedTitle": "清理已结束任务",
  "taskList.clearFinishedMessage": "将删除 {count} 个已完成/失败的任务及其产物。此操作不可恢复，继续吗？",
  "taskList.deleteFailed": "删除失败",
  "taskList.clearFinishedResult": "已删除 {ok} 个，失败 {fail} 个",

  // ── 输入预处理与手动裁剪 ──
  "crop.title": "正文裁剪",
  "crop.manualSectionTitle": "手动裁剪",
  "crop.autoTitle": "自动正文裁剪",
  "crop.autoDesc": "自动检测并裁掉正文外的左右侧栏；输入已经裁剪好的文档照片时请关闭。",
  "crop.manualTitle": "手动预览与调整",
  "crop.manualDesc": "逐张自行框选并可拖拽微调；提交的手动框会直接作为该图片的输入区域，并具有最高优先级。",
  "crop.recommendation": "已裁剪的文档照片请关闭自动正文裁剪；带导航栏或大纲栏的完整屏摄照片可保持开启。",
  "crop.hint": "点击缩略图切换图片；拖动方框移动、拖四周手柄缩放，框住送入 OCR 的内容区域。",
  "crop.detecting": "加载图片与裁剪信息中…",
  "crop.detectFailed": "图片与裁剪信息加载失败，请重试或关闭手动调整。",
  "crop.noneToCrop": "当前没有可手动裁剪的图片。",
  "crop.prev": "上一张",
  "crop.next": "下一张",
  "crop.delete": "删除此图",
  "crop.noBoxHint": "未设置手动框，将按当前模式自动处理。",
  "crop.addBox": "手动框选裁剪",
  "crop.keepFullImage": "保持整图",
  "crop.restoreAuto": "恢复自动处理",
  "crop.excludedLabel": "已排除 {count} 张，本次任务跳过（点击文件名恢复）：",
  "pptPreprocess.title": "幻灯片矫正与裁剪",
  "pptPreprocess.rectifyTitle": "自动透视矫正",
  "pptPreprocess.rectifyDesc": "自动检测幻灯片四边并校正透视；输入已是正视图时可关闭。",
  "pptPreprocess.extendTitle": "保留深色标题栏",
  "pptPreprocess.extendDesc": "向上扩展矫正区域；照片含编辑器工具栏时可关闭，但需确认深色标题没有被裁掉。",

  // ── 任务表单 ──
  "taskForm.sourceLabel": "图片来源",
  "taskForm.outputDirLabel": "输出目录",
  "taskForm.outputDirPlaceholder": "留空则自动生成到 /tmp/docrestore_xxx",
  "taskForm.browse": "浏览...",
  "taskForm.ocrEngine": "OCR 引擎",
  "taskForm.gpu": "GPU",
  "taskForm.paddleOcrName": "PaddleOCR-VL（推荐）",
  "taskForm.paddleOcrDesc": "轻量快速，适合常规文档，CPU/GPU 均可运行",
  "taskForm.deepseekOcrName": "DeepSeek-OCR-2",
  "taskForm.deepseekOcrDesc": "高精度大模型，适合复杂版面，需要 GPU",
  "taskForm.codeOcrLockedName": "PaddleOCR basic（代码模式固定）",
  "taskForm.codeOcrLockedHint":
    "代码模式固定使用 PaddleOCR basic，以获得行级文字与坐标；预加载和正式任务使用同一档位。",
  "taskForm.pptOcrLockedName": "PaddleOCR VL（PPT 模式固定）",
  "taskForm.docUnverifiedHint": "仍使用 PP 画布前置；当前引擎不支持 PP/VL 纠错和成稿核验。",
  "taskForm.pptOcrLockedHint":
    "PPT 模式固定使用 PaddleOCR VL，以保留公式、结构与阅读顺序；预加载和正式任务使用同一档位。",
  "taskForm.engineWarmup": "预加载引擎",
  "taskForm.engineWarming": "引擎加载中...",
  "taskForm.engineReady": "已就绪",
  "taskForm.engineError": "加载失败",
  "taskForm.engineDegraded":
    "已请求 PaddleOCR-VL 但将退回本地推理（paddle_server_python 未配置或路径无效），OCR 结果与 VL 模式不符，请检查配置",
  "taskForm.docUnwarpingTitle": "曲面书页畸变矫正",
  "taskForm.docUnwarpingDesc":
    "仅卷曲书页开启；屏幕/PDF/扫描/平整页请关闭，页边缺字时关闭重试。",
  "taskForm.docUnwarpingUnsupported":
    "当前 OCR 档位不支持曲面矫正，请使用 GPU VL 或 cpu_structure。",
  "taskForm.gpuAuto": "自动选择（推荐）",
  "taskForm.gpuAutoWithHint": "自动（{hint}）",
  "taskForm.llmConfigExpanded": "▾ LLM 精修配置",
  "taskForm.llmConfigCollapsed": "▸ LLM 精修配置",
  "taskForm.providerLabel": "Provider",
  "taskForm.provider_cloud": "云端 API",
  "taskForm.provider_local": "本地服务",
  "taskForm.providerHint_cloud":
    "走 litellm 调用云端模型，含 LLM 实体识别（PII 增强）。需要填写 API Key。",
  "taskForm.providerHint_local":
    "通过本地 OpenAI 兼容服务（vLLM / ollama / llama.cpp）调用，数据不出本地；PII 实体识别跳过、仅 regex 脱敏。API Base 填本地地址，例如 http://localhost:11434/v1。",
  "taskForm.modelName": "模型名称",
  "taskForm.modelNamePlaceholder": "例如 openai/gpt-4o、openai/glm-5",
  "taskForm.apiBaseUrl": "API Base URL",
  "taskForm.apiBaseUrlPlaceholder": "例如 https://poloai.top/v1（必须含 /v1 等版本号）",
  "taskForm.apiBaseUrlWarning": "URL 通常以 /v1 之类的版本号结尾，当前填写的地址可能被中转站识别为首页，确认继续？",
  "taskForm.apiKey": "API Key",
  "taskForm.apiKeyPlaceholder": "留空使用服务器默认密钥",
  "taskForm.apiKeyToggleShow": "显示密钥",
  "taskForm.apiKeyToggleHide": "隐藏密钥",
  "taskForm.rememberConfig": "记住配置",
  "taskForm.llmHint":
    "不填则跳过 LLM 精修，仅输出 OCR 原始结果。模型名称使用 litellm 格式（provider/model）。",
  "taskForm.storageWarning": " 配置（含 API Key）将以明文存储在浏览器本地。",
  "taskForm.codeModeTitle": "IDE 代码模式",
  "taskForm.codeModeDesc":
    "上传 IDE 编辑器截图时启用：输出独立源文件（.cc/.h/.gn/.py/...）到 files/，不再合成单份 Markdown。",
  "taskForm.codeAdvancedCollapsed": "▸ 代码识别高级设置",
  "taskForm.codeAdvancedExpanded": "▾ 代码识别高级设置",
  "taskForm.secondaryColumnOcrTitle": "代码分栏二次 OCR",
  "taskForm.secondaryColumnOcrDesc":
    "首轮整图 OCR 定位代码栏后，对各栏增强并重跑 OCR；会增加耗时，默认关闭。",
  // ── 处理模式三选一（文档 / 代码 / PPT 互斥）──
  "taskForm.modeLabel": "处理模式",
  "taskForm.mode_doc": "文档模式",
  "taskForm.mode_code": "代码模式",
  "taskForm.mode_ppt": "PPT 模式",
  "taskForm.docModeDesc":
    "默认模式：文档照片还原为带格式的 Markdown，跨页自动去重合并。",
  "taskForm.pptModeDesc":
    "屏摄幻灯片还原为保序 Markdown：自动透视矫正，文字 + 公式（LaTeX），化学结构 / 图表裁剪为图片。",
  "taskForm.refineTitle": "LLM 精修",
  "taskForm.refineDesc":
    "对文档 / 代码 / PPT 所有模式生效：开启则用 LLM 精修识别结果（文档分段、PPT 按页），关闭则只输出 OCR 清洗文本。",
  "taskForm.piiTitle": "脱敏功能",
  "taskForm.piiDesc":
    "开启后自动检测并脱敏手机号、邮箱、身份证号等隐私信息。也可添加自定义敏感词，无需开启即生效。",
  "taskForm.piiRiskNote":
    "实体识别可能误检或漏检，代码或公式中的人名和机构名可能未被识别，插图像素不会脱敏。请在分享前检查。",
  "taskForm.piiWordPlaceholder": "输入自定义敏感词，按回车添加",
  "taskForm.piiCodePlaceholder": "代号（可选，留空用默认占位符）",
  "taskForm.piiWordAdd": "添加",
  "taskForm.piiWordRemove": "移除 {word}",
  // ── 本地 NER（人名/机构名脱敏依赖本地模型，数据不出本机）──
  "taskForm.nerReady": "本地 NER 已就绪：人名 / 机构名将在本机识别脱敏",
  "taskForm.nerUnavailableTitle": "人名 / 机构名脱敏需要本地 NER 环境",
  "taskForm.nerUnavailableDesc":
    "已开启隐私脱敏：人名 / 机构名用本地模型识别（数据不出本机，不上云）。当前未检测到 spaCy 或语言模型。一键配置后即可使用；配置完成前无法开始处理。",
  "taskForm.nerMissingModels": "缺少模型：{models}",
  "taskForm.nerSetupBtn": "一键配置本地 NER 环境",
  "taskForm.nerSetupRetry": "重试配置",
  "taskForm.nerSetupRunning":
    "正在安装本地 NER 环境（首次需下载语言模型，请耐心等待）…",
  "taskForm.nerSetupFailed": "配置失败：{error}",
  "taskForm.nerSetupHint":
    "将向后端当前 Python 环境安装 spaCy 与中英文语言模型（约 150MB），仅需一次。",
  "taskForm.nerSetupUnavailable":
    "当前是不可变生产制品，无法在运行时安装依赖。请使用已预装本地 NER 的发行物。",
  "taskForm.nerBlockedSubmit":
    "请先完成本地 NER 环境配置，或在不需要人名 / 机构名脱敏时关闭隐私脱敏。",
  "taskForm.startProcessing": "开始处理",

  // ── 任务进度 ──
  "taskProgress.stageInit": "引擎初始化",
  "taskProgress.stagePreprocess": "画布与版面识别",
  "taskProgress.stageOcr": "OCR 识别",
  "taskProgress.stageClean": "文本清洗",
  "taskProgress.stageMerge": "去重合并",
  "taskProgress.stageRefine": "LLM 精修",
  "taskProgress.stageRender": "渲染输出",
  "taskProgress.waiting": "等待开始",
  "taskProgress.taskLabel": "任务：{taskId}",
  "taskProgress.polling": "轮询",
  "taskProgress.subtasksLabel": "并行处理 {count} 个子文档",
  "taskProgress.phaseOcr": "OCR",
  "taskProgress.phaseLlm": "LLM 精修",
  "taskProgress.phasePostprocess": "后处理",
  "taskProgress.mainLabel": "主进度",
  "taskProgress.streamingCount": "第 {current} 小段（流式切分）",
  // 服务端结构化进度消息（pipeline report_fn 下发的 message_key 对应）
  "progress.waiting": "等待开始",
  "progress.canvasPreprocess": "画布和 PP 版面识别 {current}/{total}",
  "progress.ocrPage": "OCR {current}/{total}...",
  "progress.refineStream": "流式精修 第 {index} 小段",
  "progress.refineSegment": "精修第 {current}/{total} 段...",
  "progress.gapFill": "补充缺口 {current}/{total}...",
  "progress.finalRefine": "整篇文档级精修...",
  "progress.finalRefineChunks": "整篇文档级精修...（{chunks} 块并行）",
  "progress.piiRedaction": "PII 脱敏...",
  "progress.render": "渲染输出...",
  "progress.completed": "处理完成",
  "progress.cancelled": "任务取消",
  "progress.failed": "处理失败",
  "progress.llmUnavailable":
    "LLM provider 暂不可用（{model}），已熔断 {cool_down_s}s，相关段级精修降级为原文",
  "progress.pptPage": "PPT 模式：精修第 {current}/{total} 页",
  "progress.pptPagePlain": "PPT 模式：处理第 {current}/{total} 页",
  "progress.pptRender": "PPT 模式：组装文档...",
  "progress.codeLayout": "代码模式：分析版面 {current}/{total}",
  "progress.codeGroup": "代码模式：归类得到 {count} 个源文件",
  "progress.codeRefine": "代码模式：LLM 精修 {current}/{total}",
  "progress.codeRepairWindow":
    "代码模式：修复第 {current}/{total} 个文件（窗口 {window}/{windows}）",
  "progress.codeRender": "代码模式：写出 {count} 个文件",

  // ── 任务结果 ──
  "taskResult.title": "处理结果",
  "taskResult.downloadZip": "下载结果（zip）",
  "taskResult.exportLabel": "附加导出：",
  "taskResult.exportFormat_docx": "Word",
  "taskResult.exportFormat_pdf": "PDF",
  "taskResult.exportFormat_xlsx": "Excel",
  "taskResult.exportFormat_pptx": "PPT",
  "taskResult.docTab": "文档 {index}",
  "taskResult.processNew": "处理新文档",
  "taskResult.resetBtn": "重新开始",

  // ── 任务详情 ──
  "taskDetail.title": "任务详情",
  "taskDetail.idLabel": "ID: {taskId}",
  "taskDetail.cancelTask": "取消任务",
  "taskDetail.cancelConfirm": "确定要取消任务 {taskId} 吗？",
  "taskDetail.deleteTask": "删除任务",
  "taskDetail.deleteConfirm":
    "确定要删除任务 {taskId} 及其所有产物吗？此操作不可撤销。",
  "taskDetail.downloadZip": "下载结果（zip）",
  "taskDetail.errorLabel": "错误：",
  "taskDetail.loadingResults": "加载结果...",
  "taskDetail.docPreview": "文档预览",
  "taskDetail.noResults": "暂无可用结果",
  "taskDetail.resultsError": "加载任务结果失败，请稍后重试",
  "taskDetail.docSummaryAll": "全部 {total} 个子文档已完成",
  "taskDetail.docSummaryPartial": "已完成 {done}/{total}，{failed} 个失败",
  "taskDetail.docFailedTitle": "此子文档处理失败",
  "taskDetail.docFailedHint": "可点击页头的“继续”按钮，复用已完成内容、仅重跑失败部分。",
  "taskDetail.warnings.pdf_pages_missing": "源 PDF 渲染缺失 {count} 页（坏页已跳过），文档不完整",
  "taskDetail.warnings.pptx_slides_unavailable": "未生成幻灯片预览（LibreOffice 不可用），还原 Markdown 不受影响",
  "taskDetail.warnings.vl_fell_back_to_local": "请求了 PaddleOCR-VL 但退回了本地推理（paddle_server_python 未配置或路径无效），OCR 结果与 VL 模式不符",
  "taskDetail.warnings.engine_degraded": "OCR 引擎降级：{reason}",
  "taskDetail.warnings.segment_truncated": "段 {index} 精修输出疑似被截断",
  "taskDetail.warnings.document_truncated": "整篇文档级精修输出疑似被截断",
  "taskDetail.warnings.pii_entity_check_incomplete": "人名和机构名脱敏检查未完成，文档可能仍含敏感内容",
  "taskDetail.warnings.pii_layout_unavailable": "{count} 页的脱敏文字无法可靠对应版面，部分原图定位不可用；导出 PPTX 时受影响页面改用竖排正文",
  "taskDetail.warnings.pii_reply_projection_failed": "模型回复无法与已检查的原文安全对齐，已回退原文",
  "taskDetail.warnings.pii_reply_redaction_fallback": "模型回复中新发现来源敏感内容，已遮盖并回退受影响的精修内容",
  "taskDetail.warnings.pii_record_preservation_fallback": "无法确认处理结果完整保留来源内容，已回退至来源",
  "taskDetail.warnings.pii_profiling_disabled": "为避免记录来源内容，本次脱敏任务已关闭性能剖析",
  "taskDetail.warnings.ppvl_review_required": "PP 与 VL 发现 {count} 条待核查线索，已归为 {groups} 组；请查看质量报告",
  "taskDetail.warnings.ppvl_audit_unavailable": "所选 OCR 不支持 PP/VL 纠错与成稿核验，结果尚未经该核验",
  "taskDetail.warnings.gap_unfilled": "缺口（{after_image} 之后）未能自动补充",
  "taskDetail.warnings.repeat_review_skipped": "发现待核对的长重复，已保留来源并跳过相关精修或补缺；请对照原图和质量报告",
  "taskDetail.warnings.repeat_review_required": "发现待核对的长重复，已保留识别结果；请对照原图和质量报告",
  "taskDetail.warnings.code_files_summary": "代码模式：{files} 个文件，{skipped} 个跳过",
  "taskDetail.warnings.code_pages_missing_lines": "代码模式：{count} 页缺行级 OCR 输出被跳过（{pages}），成品缺这些页的代码，请检查这些页的 OCR",
  "taskDetail.warnings.legacy": "{text}",
  "taskDetail.loadError": "加载任务信息失败",
  "taskDetail.loadingTask": "加载任务信息...",
  "taskDetail.cancelFailed": "取消失败",
  "taskDetail.deleteFailed": "删除失败",
  "taskDetail.retryFailed": "重试失败",
  "taskDetail.retryHint": "从头跑，不复用输出目录（会重新 OCR 所有图）",
  "taskDetail.resumeTask": "继续",
  "taskDetail.resumeHint": "复用原输出目录，跳过已 OCR 的图、只补跑未完成部分",
  "taskDetail.resumeFailed": "继续任务失败",
  "taskDetail.viewModeDoc": "文档模式",
  "taskDetail.viewModeCode": "代码模式",

  // ── 代码模式视图（AGE-50） ──
  "codeViewer.loadingIndex": "加载文件索引...",
  "codeViewer.indexError": "加载索引失败",
  "codeViewer.empty": "代码模式未生成任何源文件",
  "codeViewer.filesTitle": "源文件 ({count})",
  "codeViewer.lines": "行",
  "codeViewer.flags": "{count} 个标记",
  "codeViewer.lineConflicts": "{count} 行来源有分歧，展开核对候选",
  "codeViewer.conflictLine": "原始行号 {line}",
  "codeViewer.mergeSelection": "归并时选中",
  "codeViewer.selectionDirectAnchor": "暂选依据：直接识别的行号，请核对原图",
  "codeViewer.selectionConfidence": "暂选依据：识别分数较高，请核对原图",
  "codeViewer.selectionMajority": "暂选依据：多数来源一致，请核对原图",
  "codeViewer.selectionFirst": "暂选依据：最先出现的来源，请核对原图",
  "codeViewer.loadingFile": "加载文件...",
  "codeViewer.fileError": "加载文件失败",
  "codeViewer.sourcePagesTitle": "原图来源",
  "codeViewer.sourcePagesCount": "{count} 张原图来源（点击展开）",
  "codeViewer.noSourceImages": "无对应原图",
  "codeViewer.magnifierHint": "悬停代码行查看其原图局部放大",
  "codeViewer.editAreaLabel": "编辑代码文件内容",
  "codeViewer.saveError": "保存代码文件失败",
  "codeViewer.liveDiagnosticPending": "正在检查...",
  "codeViewer.liveDiagnosticError": "实时语法检查失败",
  "codeViewer.diagnosticsTitle": "当前诊断 ({count})",
  "codeViewer.acceptDiagnostic": "接受此诊断",
  "codeViewer.clearAcceptedDiagnostics": "恢复已接受诊断",
  "codeViewer.acceptedDiagnostics": "已接受 {count} 条诊断",
  "codeViewer.compile.passed": "编译通过",
  "codeViewer.compile.failed": "编译失败",
  "codeViewer.compile.skipped": "跳过编译",

  // ── WYSIWYG 编辑器 ──
  "editor.placeholder": "在这里编辑文档…",
  "editor.paragraph": "正文",
  "editor.h1": "标题 1",
  "editor.h2": "标题 2",
  "editor.h3": "标题 3",
  "editor.h4": "标题 4",
  "editor.bold": "加粗 (Ctrl+B)",
  "editor.italic": "斜体 (Ctrl+I)",
  "editor.strike": "删除线",
  "editor.inlineCode": "行内代码",
  "editor.bulletList": "无序列表",
  "editor.orderedList": "有序列表",
  "editor.blockquote": "引用",
  "editor.hr": "水平分隔线",
  "editor.insertTable": "插入表格",
  "editor.link": "链接",
  "editor.insertFigure": "插入截图（从源图重新框选插图）",
  "editor.insertMathInline": "插入行内公式",
  "editor.insertMathBlock": "插入块级公式",
  "editor.mathEditSource": "切到 LaTeX 源码",
  "editor.mathEditVisual": "切到可视化编辑",
  "editor.linkPrompt": "输入链接 URL（留空清除链接）",
  "editor.undo": "撤销 (Ctrl+Z)",
  "editor.redo": "重做 (Ctrl+Y)",

  // ── 重新截取插图对话框 ──
  "figureCrop.title": "重新截取插图",
  "figureCrop.hint": "选一张源图，拖动方框框住要插入的插图区域，确认后插入到光标处。",
  "figureCrop.loading": "加载源图列表中…",
  "figureCrop.noSources": "没有可用的源图",
  "figureCrop.sourceLabel": "源图",
  "figureCrop.fromCursorPage": "已自动选中光标所在页的源图，可在上方下拉切换",
  "figureCrop.modeRect": "矩形裁剪",
  "figureCrop.modeQuad": "四角校正",
  "figureCrop.quadHint": "把 4 个角点分别拖到插图的左上 / 右上 / 右下 / 左下角，确认后自动旋转 + 透视校正为正视图。",  "figureCrop.confirm": "裁剪并插入",
  "figureCrop.submitting": "裁剪中…",

  // ── App 级别 ──
  "app.processingFailed": "处理失败",
  "app.unknownError": "未知错误",

  // ── 回到顶部 ──
  "backToTop.label": "回到顶部",

  // ── Token 设置 ──
  "tokenSettings.title": "API Token",
  "tokenSettings.hintPrefix": "对应服务端环境变量 ",
  "tokenSettings.hintSuffix": "。未设置时留空即可。",
  "tokenSettings.placeholder": "粘贴 API Token",
  "tokenSettings.ariaLabel": "API Token 设置",
  "tokenSettings.howToTitle": "如何获取 Token？",
  "tokenSettings.howToDeviceStep1": "在运行后端服务的电脑上打开终端",
  "tokenSettings.howToDeviceStep2": "运行命令查看自动生成的 token：",
  "tokenSettings.howToDeviceStep3": "复制输出的 token，粘贴到下方输入框并保存",
  "tokenSettings.howToDeviceNote":
    "首次启动后端时会自动生成该 token 并保存在上述文件，重启后保持不变。",
  "tokenSettings.howToEnvStep1": "Token 由部署者通过环境变量 ",
  "tokenSettings.howToEnvStep1Suffix": " 设置",
  "tokenSettings.howToEnvStep2":
    "向部署该服务的人索取该 token，或查看启动配置，复制后粘贴到下方保存",
  "tokenSettings.insecureNote":
    "当前服务运行在本机无鉴权模式，无需设置 Token。",
  "tokenSettings.generate": "生成新 Token",
  "tokenSettings.generating": "生成中...",
  "tokenSettings.revoke": "撤销服务端 Token",
  "tokenSettings.revoking": "撤销中...",
  "tokenSettings.deviceManageHint":
    "可轮换或撤销服务端自动生成的 device token；操作需要当前已保存的有效 Token。",
  "tokenSettings.manageNeedsSavedToken":
    "先保存当前有效 Token，才能在 UI 中生成或撤销服务端 device token。",
  "tokenSettings.envManagedNote":
    "当前 Token 由部署环境变量管理，不能在 UI 中生成或删除。",
  "tokenSettings.unmanagedNote":
    "当前 Token 来源不支持在 UI 中生成或删除。",
  "tokenSettings.createSuccess": "已生成并保存新 Token，旧 Token 已失效。",
  "tokenSettings.deleteSuccess":
    "当前 Token 已撤销。请在部署机器重新读取 device token 后再保存。",
  "tokenSettings.deleteConfirm":
    "撤销后当前浏览器保存的 Token 会立即失效，需要重新读取并保存新 Token。继续吗？",
  "tokenSettings.operationFailed": "Token 操作失败",
  // ── 缺少 Token 顶部横幅 ──
  "tokenBanner.message": "未设置 API Token，无法访问后端服务",
  "tokenBanner.action": "去设置",

  // ── 文件上传 ──
  "fileUploader.selectFiles": "选择文件",
  "fileUploader.selectDir": "选择目录",
  "fileUploader.fileTypeHint":
    "支持 JPG、PNG、BMP、TIFF 图片，或 PDF/PPTX 文档。同一批只能全是图片、全是 PDF 或全是 PPTX，不可混合。选择目录时自动遍历子目录。",
  "fileUploader.mixedInputError":
    "同一批输入只能全是图片、全是 PDF 或全是 PPTX，不可混合。请分批上传。",
  "fileUploader.uploading": "正在上传... {uploaded} / {total}",
  "fileUploader.cancelUpload": "取消上传",
  "fileUploader.uploadComplete": "上传完成：{count} 个文件",
  "fileUploader.skippedFiles": "跳过 {count} 个不支持的文件",
  "fileUploader.useUploaded": "使用已上传文件",
  "fileUploader.confirmed": "已确认",
  "fileUploader.reselect": "重新选择",
  "fileUploader.uploadFailed": "上传失败",

  // ── 目录选择 ──
  "dirPicker.title": "选择输出目录",
  "dirPicker.currentPath": "当前路径：",
  "dirPicker.parentDir": ".. (上级目录)",
  "dirPicker.emptyDir": "（空目录）",
  "dirPicker.newDirPlaceholder": "输入新目录名（可选，留空则使用当前目录）",
  "dirPicker.selectWithDir": "选择: {path}/{dir}",
  "dirPicker.selectPath": "选择: {path}",
  "dirPicker.accessError": "无法访问目录",

  // ── 原图面板 ──
  "sourceImages.title": "原文件",
  "sourceImages.lightboxAlt": "放大查看",
  "sourceImages.layoutOverlay": "版面全览",

  // ── 上传预览 ──
  "uploadPreview.title": "上传预览",
  "uploadPreview.photoCount": "{count} 张照片",
  "uploadPreview.groupCount": "{count} 张",
  "uploadPreview.ungrouped": "未分组",
  "uploadPreview.noImages": "当前没有可用文件",
  "uploadPreview.deleting": "删除中...",
  "uploadPreview.pptxDocument": "PPTX 文档（点击在新标签页打开）",
  "uploadPreview.pdfDocument": "PDF 文档（点击在新标签页打开）",

  // ── 来源选择（本地/服务器） ──
  "sourcePicker.localTab": "本地",
  "sourcePicker.serverTab": "服务器",
  "sourcePicker.currentPath": "当前路径：",
  "sourcePicker.parentDir": ".. (上级目录)",
  "sourcePicker.emptyDir": "（当前目录下无图片/PDF 和子目录）",
  "sourcePicker.useThisDir": "使用当前目录",
  "sourcePicker.useSelectedFiles": "使用选中的 {count} 个文件",
  "sourcePicker.confirmed": "已选择：{path}",
  "sourcePicker.reset": "重新选择",
  "sourcePicker.browseError": "浏览目录失败",
  "sourcePicker.stageError": "服务器文件登记失败",
  "sourcePicker.fileCheckboxAria": "选择 {name}",
  "sourcePicker.pathPlaceholder": "直接输入服务器路径（可选）",
  "sourcePicker.goPath": "跳转",
  "sourcePicker.sizeKB": "{size} KB",
  "sourcePicker.imageCount": "{count} 张",

  // ── API 业务错误（与后端 APIErrorCode 一一对应，code 小写后查 errors.api.<code>）──
  "errors.api.mode_conflict": "模式冲突：文档 / 代码 / PPT 三选一互斥",
  "errors.api.ocr_option_unsupported":
    "当前 OCR 配置不支持曲面书页畸变矫正，请使用 GPU VL 或 cpu_structure。",
  "errors.api.llm_api_base_rejected":
    "LLM 中转地址（api_base）被安全策略拒绝：必须是公网 http(s) 地址，" +
    "或在服务端白名单内（禁止私网 / 内网 / 链路本地地址）",
  "errors.api.output_dir_rejected":
    "输出目录（output_dir）被安全策略拒绝：必须落在服务端受信工作根之下" +
    "（默认系统临时目录，可由 DOCRESTORE_WORK_ROOT 配置），" +
    "以防误删工作根外的任意目录",
  "errors.api.unauthorized":
    "缺少或无效的 API Token，请在侧边栏「API Token 设置」中配置",
  "errors.api.service_not_initialized": "服务未初始化",
  "errors.api.engine_manager_not_initialized": "OCR 引擎管理器未初始化",
  "errors.api.task_not_found": "任务不存在",
  "errors.api.task_result_not_ready": "任务尚未完成或已失败",
  "errors.api.task_no_results": "任务尚无结果（未完成或根级错误）",
  "errors.api.task_result_index_out_of_range": "结果索引越界",
  "errors.api.task_action_conflict": "任务状态冲突：{reason}",
  "errors.api.asset_not_found": "资源不存在",
  "errors.api.file_not_found": "文件不存在",
  "errors.api.image_not_found": "图片不存在",
  "errors.api.code_dir_not_found": "代码目录不存在",
  "errors.api.files_index_not_found": "任务未生成代码索引（非代码模式或未完成）",
  "errors.api.files_index_parse_error": "代码索引解析失败：{reason}",
  "errors.api.files_index_bad_format": "代码索引格式异常（非数组）",
  "errors.api.layout_not_found": "版面数据不存在",
  "errors.api.code_layout_not_found": "代码版面数据不存在",
  "errors.api.read_failed": "读取失败：{reason}",
  "errors.api.invalid_filename": "非法文件名",
  "errors.api.markdown_update_failed": "保存失败：{reason}",
  "errors.api.invalid_crop_region": "裁剪区域无效（缺少或退化的框 / 四角点）",
  "errors.api.upload_session_not_found": "上传会话不存在",
  "errors.api.upload_session_completed": "会话已完成，不可继续操作",
  "errors.api.upload_session_no_files": "会话中无文件",
  "errors.api.upload_file_not_found": "上传文件不存在",
  "errors.api.cleanup_statuses_empty": "statuses 不能为空",
  "errors.api.cleanup_statuses_invalid":
    "仅允许清理终态任务（completed / failed），非法状态：{invalid}",
  "errors.api.stage_paths_empty": "paths 不能为空",
  "errors.api.stage_too_many_files": "单次最多 {max} 个文件",
  "errors.api.stage_path_not_absolute": "路径必须为绝对路径：{path}",
  "errors.api.stage_path_unresolvable": "路径无法解析：{path}（{reason}）",
  "errors.api.stage_path_not_file": "不是普通文件：{path}",
  "errors.api.stage_path_bad_ext": "不支持的文件类型：{path}",
  "errors.api.stage_symlink_failed": "创建符号链接失败：{path} → {reason}",
  "errors.api.browse_not_dir": "路径不是目录：{path}",
  "errors.api.browse_permission_denied": "无权限访问：{path}",
  "errors.api.ner_backend_unavailable":
    "本地 NER 未就绪：已开启人名 / 机构名脱敏但 spaCy 或语言模型未安装。请在任务表单中一键配置本地 NER 环境，或关闭隐私脱敏。",
  "errors.api.ner_setup_in_progress": "本地 NER 环境安装进行中，请稍候。",
  "errors.api.ner_setup_invalid_model": "非法的模型名，已拒绝安装。",
  "errors.api.ner_setup_unavailable":
    "当前为不可变生产制品，本地 NER 需由发行物预装。",
  "errors.api.export_format_unsupported": "不支持的导出格式：{format}",
  "errors.api.json_not_available":
    "该结果不产出结构化 JSON（代码模式或缺 document.md）。",
  "errors.api.export_tool_unavailable":
    "导出依赖未安装：{tool}。请在服务器安装后重试，或改用 zip（markdown）下载。",
  "errors.api.export_failed": "导出失败（{format}），请重试或改用 zip 下载。",

  // ── HTTP 状态码诊断 hint ──
  "errors.http.413":
    "请求体过大（HTTP 413）。检查 starlette MultiPartParser / 反向代理的 max body size。",
  "errors.http.504":
    "网关超时（HTTP 504）。后端处理超过代理超时阈值，可调大 vite proxyTimeout 或后端 keep-alive。",
  "errors.http.5xx": "后端错误。查看 backend 日志确认堆栈。",

  // ── 前端客户端层错误（network / parse） ──
  "errors.client.parseFailed": "响应解析失败：非合法 JSON",
  "errors.client.parseFailedHint":
    "可能后端返回了 HTML（502/504 网关页）或被中间件改写。",
  "errors.client.uploadNetworkFailed":
    "上传失败（{count} 张 / {sizeMb} MB / {elapsedMs}ms）：{detail}",
  "errors.client.uploadNetworkFailedHint":
    "浏览器未拿到 HTTP 响应。常见原因：① Vite proxy / 反向代理超时断流（已加大到无限，旧 dev server 需重启生效）；② 后端进程崩溃或 OOM（看 backend 日志）；③ /tmp 写满（df -h /tmp）；④ 上传体积超出 starlette MultiPartParser 限制。本批文件：{filenames}。排查：F12 Network 看具体 net::ERR_*；或临时直连 http://127.0.0.1:8000/api/v1 旁路 proxy 复测。",

  // ── 任务/上传 hook 兜底文案 ──
  "errors.task.runFailed": "任务失败",
  "errors.task.runFailedWithReason": "任务失败：{reason}",
  "errors.task.resultFetchFailed": "结果拉取失败，请稍后重试",
  "errors.task.createFailed": "创建任务失败",
  "errors.upload.confirmFailed": "确认上传失败",
  "errors.upload.deleteFailed": "删除图片失败",
  "errors.upload.noneSucceeded": "没有文件上传成功",
  "errors.upload.batchFailed":
    "第 {batch}/{total} 批失败（已成功 {uploaded}/{count}）：\n{cause}",
  "errors.unknown": "未知错误",
} as const satisfies Record<string, string>;

/** 翻译键类型——从 zhCN 自动推导，其他 locale 文件必须实现全部 key */
export type TranslationKey = keyof typeof zhCN;
