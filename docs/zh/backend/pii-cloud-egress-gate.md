<!--
Copyright 2026 @lyty1997
Licensed under the Apache License, Version 2.0 (the "License").
-->

<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modified this file after 2026-07-03.
-->

# 出云闸口下沉设计（#67：把「约定」变「结构强制」）

## #144 出云准入的显式策略与目标判定

### 代码、PPT 与 PDF 扩展

代码模式保留既有源码正文 `tokens_only` 档位和行结构；文件前置注释的人名、机构名按
该文件中的原文位置检测，不把一次模型命中传播到其他同词位置。检测未完成时仍执行可用的
结构化遮盖，默认阻止模型调用，并在任务结果与 Markdown 首段明确提示；此时不交付
未附独立提示的源码文件或文件索引。源码正文仍不按普通文档检测人名或机构名，因此启用
该模式不代表代码正文中的所有身份信息都已遮盖。模型新生成内容、诊断和请求字段仍须分别
检查，不能以来源已检查替代新输入检查。精修、修复和一致性审计须绑定已检查源码的摘要与
本次实际请求；消息修改或出现未支持字段时拒绝传输。
前置注释中能识别为常见许可证名称的短语按技术术语处理；有署名上下文或用户明确配置的
敏感词仍须遮盖。名称识别不等于许可证合规判断，标准标识可参考
[SPDX 许可证列表](https://spdx.org/licenses/)。
已知许可证短语和文件扩展名仅在送实体模型时等长遮蔽，结构化规则仍检查完整原文；
文件名主体、路径中的人名和许可证以外的署名仍独立检查。代码部分稿携带不含正文和路径的
模式标记，供 JSON 及 ZIP 导出识别，不能以未检查的源码索引充当标记。
代码实体检查未完成时，独立质量报告只保留稳定问题代码、等级及可核对的数值；源码路径、
文件名、来源页名称、标志原文和诊断自由文本均不交付，报告自身明确标示检查未完成。
旧任务的质量接口和 ZIP 也按结果状态保护报告，不以代码部分稿正文中的提示代替报告提示。
源码前置注释和代码请求中的文本字段使用原字符坐标。对前置注释，字段规则和实体模型
读取注释正文。即使模型漏识别，明确的 `Author:` 等署名仍按字段规则遮盖。块注释包含
未加星号的内行，结束符后的代码使用正文策略。缩进、反引号及尖括号中的文字同样进入
实体检测，原有缩进和标点保留。文档模式继续按 Markdown 结构识别正文。
四空格在两类输入中的含义不同，见 [CommonMark 缩进代码块](https://spec.commonmark.org/0.31.2/#indented-code-blocks)。

PPT 照片与 PDF 页继续使用整页实体检测。版面实体不能可靠对应正文时，不把该版面当作
已核验结果；若可保留已执行的结构化遮盖，则按检查未完成处理，正文显式提示、定位降级，
默认阻止后续外发。不得用一次模糊匹配全局改写同词，也不得把该状态标为检查完成。
已发现的版面敏感证据无法映射时，即使显式允许模型检测失败放行，也不外发该未核查内容；
仍保留其他已唯一定位的遮盖编辑。
PDF 自然页保留与隐私关联分别决策：仅沿逐字对应的相邻页重叠传递实体坐标；同名及等价变体
缺少可靠关联或独立遮盖时标记未完成。精修路径在整份 PDF 页完成上述检查后才发布任何分段，
尾页映射失败时也阻止前页先发。该策略按 PDF 渲染目录生效，增加首段延迟及内存占用。
待复核候选也沿该重叠保留各自位置；目前 PDF 入口没有本机逐处复核所需的来源哈希，
底层候选与决定的合成测试不表示 PDF 交互复核已受支持。
原始 OCR、预处理图及未检查的中间文件应留在私有工作区；取消任务时先等待已启动的阻塞
写入结束，再清理工作区，失败报告不能预先断言清理成功。等待 GPU 锁及可取消的异步 OCR
不应被整体屏蔽；内置 worker 命令已发出后仍可能写盘，只在该命令及阻塞写入处等待收尾，
代码栏二次 OCR 与首轮 OCR 共用本轮私有工作区的写者登记及取消收尾，
画布预处理和成稿核验的子进程也在启动前登记待确认写者，取得进程身份后转为进程组登记。
若启动中断或登记失败而无法确认写者身份及退出，保留私有目录及待确认登记；已确认终止则可回收。
命令包含写入管道在内的等待受响应超时约束；超时后仍需终止和重建 worker，整个取消过程
没有固定上限。发送私有写入命令前记录受管写者，收到序号匹配的响应后撤销登记。终止未获确认时，
任务报告 `PROCESS_TERMINATION_UNCONFIRMED`，私有目录继续以 `0700` 隔离。
后续私有任务只在同一内核启动和 PID 命名空间内确认写者或独占进程组已退出后回收目录。
环境、登记或存活状态无法确认时继续隔离。私有任务的取消接口在终止未确认时返回 409 和同一
原因码。外接 OCR 引擎须自行保证取消后不会再写入工作区。普通 PDF 任务取消时直接返回，
渲染线程在页边界停止，私有任务另等待在途渲染退出。取消与进程可见性的依据见
[Python 取消屏蔽](https://docs.python.org/3.12/library/asyncio-task.html#shielding-from-cancellation)
及 [Linux PID 命名空间](https://man7.org/linux/man-pages/man7/pid_namespaces.7.html)。
旧代码输出目录无法证明已经完成本轮检查时保留旧文件并要求更换目录；空的权威几何目录可
安全复用。图片像素不做脱敏，原图、PDF 渲染页和插图仍可能包含
敏感内容；PDF 原有摄取入口会在输入目录生成未遮盖的页面图。PPTX 文件的结构化直解析仍不
支持隐私脱敏，启用脱敏时明确拒绝，PPT 照片模式不受该限制。

验收使用合成源码、PPT 页和 PDF 页分别覆盖同词不同上下文、实体检测失败、布局歧义、
发送请求、下载产物及取消时的磁盘状态；真实样本对照另列配置和覆盖范围。

下方较早章节记录当时的实体词表和闸口方案；若与本节及下一节的 #144 契约不同，以后者为准。

### 本轮实现契约：来源范围、模型回复与缓存

文档和 PPT 的来源页在任何精修之前按相邻原页窗口或完整幻灯片执行结构化与实体
位置检查；检查结果投影到本页正文与可对齐的定位区域。检测窗口包含尾页及相邻页
上下文，保留已确认的来源重叠，不把一次实体命中扩散到同形术语。定位无法可靠
投影时不发布该区域。独立的重识别结果和模型生成文本是新输入，必须重新检查。
已检查片段的校验记录只在当前任务和固定提示模板内有效，不能因相同子串或新上下文
复用；实体检查仍覆盖包含片段的整个请求，跨越片段边界的结构化编辑则拒发。

出云闸口对文档 / PPT 请求中所有动态消息及 prediction 再执行位置检查，仅代码内
逐字匹配的固定 system 模板可跳过。未知消息结构或未列入当前请求契约的附加字段拒发；
策略存在或首窗词表就绪不能作为其余输入已检查的证明。当前请求结构无法检查或
检查失败时，默认在传输前拒绝，并将未完成状态传播到任务结果；用户显式选择
检测失败放行时保留未完成提示。代码模式继续使用其已有的源码档位和引用契约。

模型回复、各缺口字段和缓存条目均按请求配置检查，再用于后续请求或发布；不能
检查时默认回退到已检查的来源内容，且不写缓存。脱敏缓存使用独立版本与配置
指纹；历史未验证缓存留在原目录，脱敏任务不得复用该目录，避免将旧明文混进
受保护交付。图片像素仍不属于文本脱敏范围，NER 成功不表示模型零漏检；任务设置
明确提示图片及代码、公式内实体的限制。

文档源页在脱敏前确认的重拍重叠仍由归并器处理。脱敏后的相同占位符不能证明
两条原始记录相同，故隐私任务不再使用无来源证据的表格和 H2 相似度去重；模型
精修必须保留来源 HTML 和 Markdown 表格的单元格记录以及章节标题的数量，否则回退
该次精修并提示。标题层级可以修正，但不能以代码示例充当来源标题。逐段检查之外，
还以完整来源核对重组及发布前结果，并以整篇来源核对分块精修的拼接结果，以覆盖跨段表格和
补缺口、清洗对表结构的影响。核验失败时回退整份来源并丢弃对应模型缺口。无法判定的普通正文记录是否被
模型改写仍需另行核验，不能将此检查描述为全文保真证明。
完整重组校验失败时，本轮使用过的段缓存一并失效，防止恢复模型后续跑仍反复命中
未经完整来源验证的片段；其他段和整篇缓存不受影响。

本节覆盖下文历史设计中“空地址视为本机”和“缺少策略放行”的行为。空地址交由模型库
选择默认路由，不能依赖 provider 标签推断本机。即使请求地址为环回，进程代理、LiteLLM
全局地址和模型回退也可能改变目的地；当前 HTTP 客户端还会跟随重定向。单靠初始 URL
不能证明最终传输只在本机。#144 已确认所有目标均执行同一脱敏策略，包括显式环回、
空地址和非环回地址。按策略核验实际传输字段与拒发次数。

调用方须安装任务级策略并明确声明是否启用脱敏；开启脱敏时还须明确文档或代码模式。
策略缺失、声明与 guard 不一致，或
要求实体检查且检查尚未就绪并配置了失败阻断时，在实际传输、限流和熔断之前拒绝。
显式关闭脱敏时允许外发；要求脱敏但显式关闭 NER 或显式关闭检测失败阻断时沿用请求的
配置。拒绝走现有精修失败回退。本机请求在显式关闭脱敏或满足已配置检查时仍可调用。
直接调用 `BaseLLMRefiner` 的集成方也需在调用协程安装 `egress_scope`；只有任务确实
关闭脱敏时才使用 `CloudEgressPolicy(pii_enabled=False)`，不能用空策略代替未知状态。
检测失败使任务策略锁存阻断后，段级回退直接使用本次输入，不得从旧缓存恢复内容。
代码模式所有来源均无前置注释时，空实体词表表示无需检查且已就绪；尚未检查或
所需检查失败仍不得伪装为空结果。
私有缓存使用配置指纹隔离，命中时重新检查并更新已修正条目；不兼容的旧缓存不会
被读取或自动删除。

缓存续跑还须限制文件本身：读缓存时拒绝符号链接与非普通文件；私有缓存还要求文件
只由当前用户持有、权限不向其他用户开放且没有其他硬链接。读取通过打开的文件描述符
核验后才解析；平台无法阻止跟随文件符号链接时不读取私有缓存。写入采用同目录独占
创建的随机临时文件并原子替换，既不跟随历史临时文件，也不覆盖已经发现的目标软链。
私有缓存操作失败仅记录不含路径和异常正文的原因；缓存未命中或不可用时仍按既有
出云检查及失败策略处理。这不声称能抵御同一用户并发替换整个缓存目录。

隐私任务的 OCR 清洗回退和几何引用发布 / 清理警告只记录阶段、结果和可用的页序号，
不记录来源路径、文件名或可能回显原始内容的异常堆栈；未启用隐私的任务仍保留详细诊断。
关闭正文摘录的质量报告写入日志只记录问题数，不记录输出路径。此约束针对上述入口，
不把其他组件或第三方日志视为已经审计。
多目录隐私任务的调度日志及协程名称只用序号；质量报告写入失败仍记录失败，但不输出路径
和异常堆栈，既有任务失败或回退行为不变。

隐私任务的分段重试提示和 UI 噪音质量条目只使用计数。定位索引写入失败时报告受影响页数，
导出沿用本轮正文。文档语义文件承载脱敏未完成等告警；写入失败时终止本次脱敏交付，
使用固定原因码，避免 JSON 导出把缺失的检查状态呈现为无告警。

任务管理器以任务快照中的隐私配置为准；快照缺省时使用流水线默认配置。隐私任务异常统一
发布已列出的安全原因码或不可逆失败摘要，不向任务 API、日志或 `debug/error.txt` 写入
原始异常；显式关闭隐私的开发任务仍保留既有详细诊断。复用目录若存在旧的失败调试文件，
在改动交付前拒绝复用并保留该文件，由用户选择其他目录。
直接调用多目录入口时，隐私任务的空输入或全部排除错误同样不回显来源路径。

验收以模拟传输接收次数为准：空地址、非环回和环回地址均不得绕过阻断；本机环回在
显式关闭脱敏或检查完成时仍可发送。缺失策略、缺失 guard、检测未就绪及成功空词表
分别验证。该准入不声称模型传输或重定向本身限于本机。
词表就绪只代表首窗的旧检查已完成，**不证明**后续页面、重试或模型回复全部已检查。
各来源按上面的新契约单独检查，已检查的调用片段在本次调用内绑定，不能沿用其他任务的标记。

### 文档与 PPT 的交付面及核验入口

| 读取位置 | 检查的内容与边界 | 合成回归 |
|---|---|---|
| 分段、整篇、重试和补缺的模型请求 | 任务策略检查每条动态消息及启用的 prediction。补缺使用请求页号。无策略或默认阻断已锁存时，传输次数为零；一次成功发送后发生的新失败阻止后续发送 | [实际传输参数](../../../tests/llm/test_egress_gate.py)、[缺口和新输入](../../../tests/pipeline/test_entity_redaction.py) |
| 下载正文、预览、JSON 与定位 PPTX | 新生成文本复查后使用。可靠署名与同形技术词按出现位置处理。区域跨越无法确定的编辑时，省略该定位或使用本页正文竖排，元数据记录受影响页数 | [正文、版面和实际导出](../../../tests/pipeline/test_pii_early_window.py) |
| 磁盘缓存与续跑 | 私有缓存以策略版本及配置隔离，初写和命中均检查；已使用的段缓存导致完整重组丢记录时予以失效。检查中途失败且策略阻断时不复用旧条目 | [污染条目复查](../../../tests/pipeline/test_entity_redaction.py)、[中途失败后续跑](../../../tests/pipeline/test_llm_cache_integration.py) |
| 质量报告和任务 API | 隐私报告按页序和计数定位已登记但缺少源文件的裁图、重试及去重信号；语义文件承载任务警告。旧原始报告与私有报告不能混用 | [磁盘、接口与 ZIP](../../../tests/pipeline/test_pii_early_window.py) |
| 私有工作区、调试文件与日志 | 原始 OCR、模型复核资料和局部推理文件只供本机处理；正式 ZIP 按交付清单取文件。旧明文缓存与失败调试文件使目录拒绝复用。应用的任务失败及版面写入日志只暴露安全诊断；第三方自行启用的调试记录没有这个保证 | [私有交付](../../../backend/docrestore/pipeline/private_canvas.py)、[运行时日志边界](privacy.md#11-production-runtime-日志隐私边界) |

逐处复核清单处于 `review_required` 时只在本机等待决定，单独生成清单的模式以
`pii_layout_review_required` 结束，正式正文、定位文件均待确认。确认后重新匹配来源及位置。
普通自动模式对模型候选作保守遮盖；`complete` 只描述已执行配置中的检查。空命中可以正常
交付，模型误检和漏检仍须在真实原文上复核。

用户确认允许下载实体检查未完成的部分遮盖稿。文档和 PPT 成稿在正文首段标明
“脱敏检查未完成”，说明仍可能含有敏感内容，任务及结构化 JSON 同时保留
`pii_entity_check_incomplete`。单文件、ZIP、编辑后重新下载都保留提示；
PPTX 用首页说明，后续页面沿用已有定位或竖排内容。含表格的 XLSX 在首个工作表显示
相同提示，原表的单元格坐标和数值类型保留。旧版工作簿缓存须重新生成。检查成功且无命中时正常交付。

加载已交付的历史分册时，任务警告、语义文件、质量报告和正文首段各自可以证明检查未完成。
预览、单项下载、ZIP、结构化 JSON 与人工保存都沿用观察到的限制。内部页标不属于正文，
预览和保存时按剥除已核对页标的成稿检查首段，避免移动提示和页标后重复插入或丢失警告。
只有提示的旧稿经过编辑和重启后仍须提示。代码部分稿不提供独立文件、索引或源码版面。
同批其它分册独立判断。
缺少模式快照的历史任务按分册登记、代码标记和报告判别代码部分稿，质量接口与 ZIP 均保护
未完成检查的报告，不能由当前默认配置解除限制。
任务允许下载带提示的部分稿，进入资料库后继续遵循[隔离预览限制](../wiki-rag-admission.md)。

| 检查结果 | 模型传输 | 正文与定位导出 | 任务与接口 |
|---|---|---|---|
| 已完成，含零命中 | 按本任务配置放行已检查的本次请求 | 发布检查后的正文和可对应的定位 | 正常读取结果 |
| 显式本机复核，存在待判定项 | 生成清单的流程不调用精修 | 等待按原文位置确认，保留本机受保护清单 | 本机命令报告待复核，清单排除在任务下载之外 |
| 要求实体检查，检测失败或中途失败 | 默认从失败起阻止受影响的请求；显式允许失败放行时仍报告未完成 | 部分稿在正文首段、PPTX 首页或 XLSX 首张工作表提示未完成 | 结果与 JSON 含 `pii_entity_check_incomplete`，本轮质量报告同步记录 |

> 状态：**设计已确认，实现中**（2026-06-15）。机制采用**方案 A / ContextVar**（用户拍板，§3.4）。
> 分支：`feature/s-cloud-egress-gate`。
> 触发：2026-06-15 dev→main release 评审揪出两个 PII fail-closed 绕过实证（N1/N2），
> 证明 [pii-unification.md](pii-unification.md) §3.1「所有云端调用点只走闸口 `redact_for_cloud`」
> 是**约定**而非**结构强制**——任何漏审字段 / 新增调用点都能静默逃逸。
> 这是 PII 统一的 **S5**：把脱敏与 fail-closed 从「每个调用点自觉执行」下沉为「所有出云必经的单点强制」。

## 1. 问题：约定 ≠ 强制

[pii-unification.md](pii-unification.md) 把**脱敏动作**收进了 `PIIGuard.redact_for_cloud`，#36/#10 也把
fail-closed 逻辑接进了主路径。但「**是否 block_cloud**」与「**实体 lexicon 是否施加**」
仍由**每个云端调用点手动判断 / 手动接**——这是审计式（denylist），不是结构上不可绕过的单闸。
本轮评审抓到两个实证：

- **N1（fail-closed 被绕过）**：`pipeline/pipeline.py:2116` `_maybe_retry_final_refine_on_dup_h2`
  落在 `2100` 行 `if not block_cloud:` 守卫**之外**（仅受 `2115` 行 `if not truncated:` 控）。
  PII 实体检测失败 + `block_cloud_on_detect_failure=True`（用户明确要求 fail-closed）时，
  文档若存在重复 H2 标题，本路径仍把**整篇未脱敏 markdown** 发往云端。
  调用链：`2116 → _do_final_refine(3306) → _get_refiner(3182)` 在 `3209/_create_refiner(633)`
  **重新派生**出一个真实 refiner（绕过 `_stream_process` 设的 `refiner=None` 段级防线）
  `→ _final_refine(3334) → refiner.final_refine(llm/base.py:366) → _call_llm(238) → litellm.acompletion(285)`。
  根因：dup-H2 重试（`69c33a3`，2026-04-24）比 `#10` 守卫（`9ec71bf`，2026-06-04）早 6 周落地，**被漏包进守卫**。

- **N2（实体 lexicon 从未线程化到 code 诊断）**：`llm/code_repair.py` 的 `_redact_diag_dict` 对诊断自由文本
  （`summary` / `items[].message`，由 g++/clang **回显原始源码行**）只施加了结构化脱敏，
  **实体 lexicon（人名/机构名）从没接进**（该文件内 `lexicon` 出现 0 次）。诊断字段用的 `redact`
  是 `_make_regex_redactor`（`pipeline/pipeline.py:383`）产出的闭包 = `guard.redact_structured`（无 lexicon）。
  出错行附近注释里的 `// Author: 张三` 照样上云。根因：`_make_regex_redactor` 注释「不做实体替换，避免误伤
  import 路径/标识符」——这个理由**只对结构化正则成立**，被误用来连「精确实体串替换」一起跳过了
  （实体替换是精确 `str.replace`，「张三」→「[人名]」绝不会动 `import os`）。

**共同根因**：散点强制 = 每个调用点都对、漏一处就泄一处。N1 是漏了一个 `block_cloud` 守卫，
N2 是漏了一条 lexicon 支路。治本 = 把强制点收敛成**唯一一个、所有出云必经、调用点无法绕过**的闸口。

## 2. 目标与非目标

**目标**
- 出云的 fail-closed（block_cloud 拒发）与实体脱敏兜底，从「调用点自觉」下沉为「**单一 chokepoint 强制**」。
- 新增任何云端调用点，**无需记得做任何事**，也不可能把未脱敏 / fail-closed 该拦的内容发出去。
- N1：fail-closed 时 dup-H2 重试不发云端（闸口拒发 + 源头守卫双层）。
- N2：诊断 / file_path / 正文注释里的人名机构名送云前被实体脱敏（闸口统一施加 lexicon）。
- 覆盖 `messages` 之外的同源出云字段（`prediction.content`），跳过 `system` 指令文本。

**非目标**
- 不改结构化正则规则本身（`patterns.py` 不动），**不改结构化脱敏的分档策略**（doc/PPT=full、
  code body=tokens_only、code header / prompt 字段=full 全部维持 §9.5 决策）。
- 不改流式生产者/消费者并行模型。
- 不引入策略引擎 / 插件化脱敏管线（过度工程）。
- 不删除现有字段级脱敏（保留为纵深防御；闸口是兜底层，不是替代层）。

## 3. 核心设计：闸口下沉到 `BaseLLMRefiner._call_llm`

### 3.1 为什么是 `_call_llm`（唯一 chokepoint，已 grep 证实零旁路）

全后端 LLM 出云**唯一**网络出口是 `llm/base.py:285` `litellm.acompletion(**kwargs)`，
封装在 `BaseLLMRefiner._call_llm`（`base.py:238`）。grep 全 `backend/` **零命中**任何
直接 `litellm.completion` / `AsyncOpenAI` / `chat.completions` / `litellm.embedding` 旁路。
六条出云路径——doc 段级 `refine`、gap `fill_gap`、整篇 `final_refine`、code `refine`/`repair`/`audit`——
**全部汇入 `_call_llm`**（code 三个 refiner 内部都调 `self._base._call_llm`）。

`CloudLLMRefiner` 与 `LocalLLMRefiner` 都是 `BaseLLMRefiner` 的**空壳子类**（无方法覆盖），
共用同一个 `_call_llm`。因此闸口只需加固这一个方法，且**必须按 provider 区分**（本地不出云不脱）。

**复用既有 chokepoint，不新建发云函数**：现状 `_call_llm` 已是「熔断 + 限流 + 发包」的收口点，
只是对 `kwargs` 零检查零脱敏（收口点 ≠ 闸口）。把它从收口点**升级成闸口**最省改动、最难绕过——
新增任何出云调用都必经它。

### 3.2 闸口做两件事（都按 provider 短路本地）

`_call_llm` 入口（`provider == "cloud"` 且策略存在时）强制：

1. **block_cloud 拒发（堵 N1）**：`if policy.block_cloud: raise CloudEgressBlockedError(...)`，
   在 `breaker.before_call()` **之前**抛——不占 semaphore、不计费、不触发熔断 `on_failure`。
   六条路径的调用方现状**均有** `try/except → 回退原文/reassembled`（`_refine_segment_with_cache`、
   `fill_gap`、`_final_refine` 的 `gather(return_exceptions=True)`、code 三 refiner 各自的 except），
   异常天然被接住 = 「这一步退原文」，与现有 fail-closed 行为一致。

2. **仅实体 lexicon 兜底脱敏（堵 N2）**：对 `kwargs["messages"]` 中 `role != "system"` 的 `content`
   与 `kwargs["prediction"]["content"]`（若存在），施加**仅实体替换**
   `guard.redact_entities_only(content, policy.lexicon)`（人名/机构精确串替换）。**不跑结构化正则**。

`provider == "local"`：整段闸口**短路**（既不查 block_cloud 也不脱敏——本地数据不出本机，无需脱）。
策略缺失（`None`，如单元测试直接构造 refiner）：闸口**不介入**，保持旧行为（向后兼容）。

```plantuml
@startuml
title 出云闸口（#67）：_call_llm 单点强制
skinparam shadowing false
participant "精修调用点\n(refine、fill_gap、final_refine、code repair·audit)" as Caller
participant "BaseLLMRefiner._call_llm" as Call
participant "enforce_egress (egress_gate)" as Gate
participant "ContextVar _egress_policy" as Ctx
participant "PIIGuard.redact_entities_only" as Guard
participant "熔断器 + litellm.acompletion" as Cloud

Caller -> Call : kwargs（messages、prediction）
activate Call

Call -> Gate : enforce_egress(kwargs, provider)
activate Gate
alt provider == local 或 无策略
  Gate --> Call : 放行（本地/兼容：不脱不拒）
else provider == cloud 且策略存在
  Gate -> Ctx : 读任务级策略
  Ctx --> Gate : CloudEgressPolicy
  alt block_cloud == true
    Gate --> Call : raise CloudEgressBlockedError
  else 正常出云
    Gate -> Guard : 脱 messages（非 system）+ prediction.content
    Guard --> Gate : 仅实体替换（不跑结构化）
    Gate --> Call : 放行（已脱敏）
  end
end
deactivate Gate

alt 未被拒发
  Call -> Cloud : acompletion(脱敏后 kwargs)
  activate Cloud
  Cloud --> Call : 响应
  deactivate Cloud
  Call --> Caller : RefinedResult
else block_cloud 拒发
  Call --> Caller : 既有 except 回退原文（堵 N1）
  note right of Caller : 不占 semaphore、不计熔断
end
deactivate Call
@enduml
```

### 3.3 为什么「仅实体 lexicon」是安全的兜底（零 #36 回归，化解 critique high #3）

闸口是 doc/code/PPT **共享**出口，`kwargs` 里没有可靠信号区分「这是 code 路径」。
草案曾设想在闸口按 profile 跑结构化（full/tokens_only），但这无法在共享出口稳定区分，
对 code 的 `to_prompt_json`（内含 tokens_only 正文）跑 full 结构化会改坏 `password = get_secret()`，
破坏 #36 的回归。**解法：闸口绝不跑结构化，只做实体替换。**

实体替换（`redactor.py:201 _apply_lexicon`）只对 lexicon 里的**精确人名/机构串** `str.replace`：
- 不碰标识符 / import 路径 / namespace（它们不在 lexicon 里）→ 不破 code body 的 tokens_only 取舍。
- 对 doc/PPT/code header：上游已 `redact_for_cloud(full+lexicon)` 替过 → 闸口幂等 no-op。
- 对 code 诊断/file_path/body 注释：上游**没**施 lexicon（N2）→ 闸口补上 = N2 修复。

即「实体 lexicon 是唯一一种施加到任何出云文本都安全的脱敏」。结构化脱敏的 profile 复杂度
继续留在**字段级上游**（已正确分档），闸口不碰。于是 critique high #3（profile 无法在闸口分档）
直接消失——闸口根本不做需要分档的那件事。

### 3.4【待确认决策】策略如何到达闸口：ContextVar（推荐）vs 每次调用参数

闸口要读到三样**任务级**值：`block_cloud: bool`、`lexicon: EntityLexicon | None`、
`guard: PIIGuard`（构造 / 已构造）。三者都是**一个任务一份**（非每次调用不同），
关键约束是 `process_tree` 并发子目录（`asyncio.gather` 多 leaf）**不能串味**
（A 子目录 `block_cloud=True` 被 B 子目录覆盖）。两个方案：

**方案 A：ContextVar（推荐）**
- 模块级 `_egress_policy: ContextVar[CloudEgressPolicy | None]`，`_call_llm` 用 `.get()` 读。
- 每个模式在**自己的 per-document 协程作用域内** `set()` 策略（`with` 上下文管理器，`finally` `reset`），
  并在 `block_cloud`/`lexicon` 就绪时更新（per-task 持有对象，mutation 任务隔离）。
- **为什么推荐**：①`_call_llm` 紧邻处已在用 contextvar——`current_profiler()`（`base.py:248`）取
  同类「任务级环境态」，闸口读策略与之完全一致，是该模块的**既有惯例**；②contextvar **天生 task-local**
  （`asyncio.gather` 对每个 coroutine 复制 context），只要在 leaf 协程内 `set` 就**不串味**——
  正是 critique high #2「共享实例串味」的标准解法（contextvar 不是共享可变状态，是任务本地态）；
  ③**零签名改动**：不动 `LLMRefiner` Protocol、不动六个调用点签名、不动 `code_repair.py`/`code_refine.py`
  （它们调 `self._base._call_llm`，闸口在共享 base 一处生效，code 路径自动覆盖）、不动现有单测调用方。
- **代价/纪律**：策略「隐式」，必须**在 leaf 任务内** `set`（若在 `gather` 之前的父作用域 set 会被子任务共享）。
  靠并发隔离测试 + 全局「block_cloud ⇒ 0 次出云」测试兜底（§8）。

**方案 B：每次调用显式参数（critique 推荐）**
- `_call_llm(kwargs, *, egress: CloudEgressPolicy | None = None)`，并给 `refine`/`fill_gap`/`final_refine`
  （含 Protocol）+ code 三 refiner 的公开方法各加 `egress` 形参，六个调用点显式传当前任务值。
- **优点**：策略「显式可审计」，调用点读签名即见；无 contextvar 作用域纪律。
- **代价**：改动面大（Protocol + 8 签名 + 6 调用点 + code 两文件 + 现有单测调用方都要补 `egress`）；
  `egress=None` 默认仍可被遗忘（与 N 类 bug 同形），靠同一组测试兜底。

> **已确认采用方案 A（ContextVar）**（用户拍板 2026-06-15）。理由：与 `_call_llm` 处既有
> `current_profiler()` 惯例一致、task-local 正解串味、改动最小（不动 Protocol / code 两文件 / 现有测试）；
> 安全性由「§8 全局 block_cloud ⇒ 0 出云」这条整体测试结构化兜底，而非靠每个调用点记得传参。

### 3.5 覆盖盲点（critique 全部吸收）

| 盲点 | 现状风险 | 闸口处理 |
|---|---|---|
| `prediction.content`（`base.py:223-226`） | `enable_prediction=True` 时把 `raw_markdown`/`markdown` 原文作为第二载荷出云，messages 级脱敏覆盖不到 | 闸口对 `kwargs["prediction"]["content"]` 一并施实体脱敏；block_cloud 拒发本就拦整次调用 |
| `system` message（`prompts.py` 各 `build_*`） | 对 system 指令文本做脱敏会污染示例占位 / 指令短语，降精修质量 | 闸口**跳过** `role == "system"` 的 content |
| 本地 LLM 误脱 / 误拒 | Cloud/Local 共用 `_call_llm` | 闸口最前 `if provider == "local": 放行`（不脱不拒） |
| `unresolved_items.context/note`（`code_repair.py:521-523` `asdict` 直出） | audit 上下文自由文本裸发 | 闸口 messages 级实体兜底覆盖（自由文本里的人名被替）；字段级加固见 §5 可选项 |

## 4. N1 修复：闸口 + 源头双层（纵深防御）

1. **闸口层（治本）**：`_maybe_retry_final_refine_on_dup_h2 → _do_final_refine → _final_refine →
   refiner.final_refine → _call_llm`，无论绕过多少上层守卫，**最终必经 `_call_llm`**。
   fail-closed 时策略 `block_cloud=True` → 闸口在 `breaker.before_call` 之前抛 `CloudEgressBlockedError`，
   整篇 markdown **一字不出云**；`_final_refine` 的 `gather(return_exceptions=True)`（`base.py` / `3334`）
   接住异常 → 回退原 doc。**前提**：`3209/_create_refiner` 派生的 refiner 必须能读到 `block_cloud=True`——
   方案 A 由 contextvar 携带（refiner 实例无状态，绕不过）；方案 B 由 `egress` 参数沿
   `_do_final_refine → _final_refine → final_refine` 穿透。

2. **源头层（双保险）**：把 `pipeline/pipeline.py:2115` 的 `if not truncated:` 改为
   `if not truncated and not block_cloud:`（等价于把 dup-H2 重试挪进 `2100` 的 `if not block_cloud:` 块内）。
   fail-closed 时重试根本不发起，连闸口都不必触发。即便将来再加新的 `final_refine` 旁路，闸口仍兜底。

两层缺一仍安全：只有闸口 → 重试仍发起但被拒发退原文；只有源头 → 闸口冗余但无害。

## 5. N2 修复：闸口统一实体兜底（主修）+ 字段级加固（可选）

- **主修（闸口）**：闸口对所有出云 `messages`（非 system）+ `prediction.content` 统一施 `redact_entities_only`。
  code 诊断 `summary`/`items[].message`、`file_path`、正文注释里的人名机构名因此被替换——**无需改
  `code_repair.py`/`code_refine.py`**（方案 A 下 code 路径经 `self._base._call_llm` 自动覆盖）。
  `lexicon` 出现次数从 0 变正数（在闸口侧）。

- **字段级加固（纵深防御，已落地 2026-06-16）**：在「送进闸口前」就脱（更早、双保险），让 code 模式的
  `prompt_redact` 也带 lexicon：①`_redact_code_pii` 把检测到的 `lexicon`（原仅喂 header）一并返回（已改为
  返回 `(block_cloud, lexicon)`）；②`_make_regex_redactor(pii_cfg, lexicon)` 非空时内部走
  `guard.redact_for_cloud(text, lexicon)`（结构化 + 实体）替代 `redact_structured`；③`code_repair.py` 的
  `build_consistency_audit_context` 经新 helper `_redact_unresolved_item` 把 `unresolved_items.context/note`
  也过 `redact`——**这一项尤其重要**：unresolved 自由文本是闸口够不到结构化 PII 的唯一缝（闸口只兜底实体），
  字段级在此补结构化（手机/邮箱）。结构化分档不变（prompt 字段仍 `full`，§9.5）。

## 6. 迁移清单（方案 A / ContextVar 口径）

| 文件:行 | 符号 | 改动 | 修 |
|---|---|---|---|
| `llm/egress_gate.py`（新建） | `CloudEgressPolicy` / `_egress_policy` ContextVar / `egress_scope()` ctxmgr / `CloudEgressBlockedError` | frozen dataclass(`block_cloud`,`lexicon`,`guard`) + 模块级 ContextVar + `with` 设/复位 + 业务异常（接入 `AppError`/`ApiBusinessError`） | 基建 |
| `privacy/guard.py` | `PIIGuard.redact_entities_only(text, lexicon)` | 新增公开方法，委托 `self._redactor._apply_lexicon`（仅实体、不跑结构化）；`enabled`/`lexicon=None` 时原样返回 | 基建 |
| `llm/base.py:238` | `BaseLLMRefiner._call_llm` | 入口加闸口：`provider!="local"` 且策略存在 → `block_cloud` 抛 `CloudEgressBlockedError`（before breaker）；对 `messages`(非 system)+`prediction.content` 施 `redact_entities_only`。local / 策略 None 全短路 | N1+N2 治本 |
| `pipeline/pipeline.py:1853-1973` | `_stream_process`（doc/PPT） | 在 per-document 协程内 `egress_scope(policy)`；`block_cloud`/`entity_lexicon` 就绪时更新策略（`1875/1900-1906` 处） | N1 |
| `pipeline/pipeline.py:1488-1521` | `_code_pipeline` code 段 | 在 code 任务作用域 `egress_scope(policy)`（`_redact_code_pii` 返回 `block_cloud`/lexicon 之后） | N2 |
| `pipeline/pipeline.py:2115` | `_finalize_single_doc` dup-H2 守卫 | `if not truncated:` → `if not truncated and not block_cloud:`（源头层双保险） | N1 |
| `pipeline/pipeline.py:2375 / 3104 / 3422` | `refine` / `fill_gap` / `final_refine` 调用点 | 方案 A 下**不改**（闸口经 contextvar 生效）；仅验证不被破坏（已手动脱敏处幂等叠加） | 验证 |
| `llm/code_repair.py` / `code_refine.py` | 三 code refiner | 方案 A 下**不改**（调 `self._base._call_llm`，闸口自动覆盖） | 验证 |

> 方案 B 口径下，最后两行从「不改/验证」变为「加 `egress` 形参并透传」，且 Protocol + 6 调用点 + 现有单测同步——故 §3.4 推荐 A。

## 7. 风险与缓解（逐条吸收 critique）

| 风险 | 缓解 |
|---|---|
| **本地 LLM 误脱/误拒**（Cloud/Local 共用 `_call_llm`） | 闸口最前 `if provider=="local": 放行`；测试断言 local 路径 messages 不被改写、不被拒发 |
| **并发子目录串味**（`process_tree` 多 leaf 共享 `self._refiner`） | 方案 A：contextvar task-local，**必须在 leaf 协程内 set**；并发隔离测试（一 leaf `block_cloud=True`、一 `False`，断言互不影响）。方案 B：值随调用传，天然隔离 |
| **code tokens_only 被误伤**（#36 的 35 项回归） | 闸口**只做实体替换、绝不跑结构化**（§3.3）；跑 #36 回归套件断言 `password=expr` 类正文不被改坏 |
| **system prompt 被污染** | 闸口跳过 `role=="system"` |
| **`prediction.content` 漏脱** | 闸口对 `prediction.content` 一并脱；`enable_prediction` 默认 False，但显式处理不留隐式 fail-open |
| **`CloudEgressBlockedError` 未被接住 → 整任务崩** | 已核实六路径均有 except 回退；重点验证 N1 链 `_maybe_retry → _do_final_refine → _final_refine` 的 `gather(return_exceptions=True)` 走「异常→回退原文」而非「静默成功空结果」 |
| **熔断误触发 / 占 semaphore** | 拒发在 `breaker.before_call` 之前，不计 `on_failure`、不占 semaphore；测试断言熔断计数不变 |
| **性能：大文档重复扫描** | 闸口只做实体替换（有界精确串替换），**不**重跑全量结构化正则；对已替过的 doc/PPT 幂等 no-op，成本远低于草案的「messages 级 full 重扫」 |
| **lexicon 时序**（早窗口闸口生效但 lexicon 未就绪） | 保留现有 `_entity_redaction_pending` 早窗口推迟 + `refiner=None`，不因有闸口拆推迟；策略对象的 lexicon 随就绪更新 |
| **`ner_backend=none` 知情放弃** | `_should_block_cloud` 语义不变（`block_cloud=False`），闸口不拒发 |

## 8. 测试计划

- **N1 整体（结构兜底，最关键）**：构造「未截断 + 含重复 H2 + `block_cloud=True`（模拟 NER 失败）」doc 任务，
  **mock `litellm.acompletion` 断言全程 0 次调用**（覆盖 dup-H2 重试路径），输出退回本地组装文档。
  这条「block_cloud ⇒ 0 出云」是抓任何未来 N1 类绕过的整体安全网。
- **N1 闸口单测**：给带 `block_cloud=True` 策略 + `provider=cloud` 调 `final_refine` → 断言抛
  `CloudEgressBlockedError` 且未调 litellm；`provider=local` 同策略断言正常放行。
- **N2 实体兜底**：code 任务诊断 `summary` 含 g++/clang 回显且回显行带 `// Author: 张三`、lexicon 含「张三」→
  断言送达 `_call_llm` 的 messages 里「张三」被替成占位符；`file_path` `/Users/张三/` 同样被替。
- **本地 LLM 不脱**：`provider=local` 任务，断言 messages 原文（含人名）原样送达、不被拒发。
- **code §9.5 / 35 项回归**：跑 #36 既有 code 回归套件，断言全绿、`password = get_secret()` 类正文不被改坏。
- **prediction / system**：`enable_prediction=True` 断言 `prediction.content` 被实体脱敏；断言 `system` content 不被改写。
- **并发隔离**：`process_tree` 两 leaf（一 `block_cloud=True`、一 `False`）→ 断言前者 0 出云、后者正常，互不串味。
- **幂等**：对已实体脱敏的 messages 再过闸口，输出不变。
- **doc/PPT/gap 现路径不回归**：段级 `2350`、gap `3093-3101`、PPT `1248` 叠加闸口后输出快照不变。
- 断言一律从输入派生（不写死数据集标识符，遵循项目测试规则）。

## 9. 工程量评估

**判定：刚刚好（偏精简）。**
- 复用既有唯一 chokepoint `_call_llm` 而非新建发云函数 / 新拦截层；方案 A 下改动集中在
  `base.py._call_llm` + 一个新 `egress_gate.py` + `guard` 一个新方法 + 三处 `egress_scope` 设置 + 一行源头守卫——
  **不动 Protocol、不动 code 两文件、不动现有测试调用方**（不过度）。
- 把 block_cloud 与 lexicon 从「每个调用点手动」下沉为「必经强制」，**根治** N1/N2 两类系统性缺陷
  而非各打补丁（不欠）。
- 保留纵深防御（N1 闸口+源头、字段级加固可选）符合 fail-closed 安全场景应有的冗余，
  但没到引入策略引擎/插件化管线的过度。
- 闸口只做「唯一安全可统一施加」的实体替换，结构化分档留在字段级——不为假想扩展性提前抽象。

## 10. 相关文档

- [pii-unification.md](pii-unification.md) — PII 统一总设计（本设计是其 S5：把 §3.1「只走闸口」的约定变结构强制）
- [pii-local-ner.md](pii-local-ner.md) — 本地 NER（lexicon 来源）
- [privacy.md](privacy.md) — 现状 PII 脱敏层
- [pipeline.md](pipeline.md) — Pipeline 数据流与出云调用点
- GitHub issue **#67**（治本 umbrella，含 N1/N2 验收）；关联 #10 / #36 / #61 / #62
