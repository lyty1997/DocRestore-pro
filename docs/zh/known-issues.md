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

# 已知问题

## 代码脱敏的技术词误判与部分稿模式（2026-12-10，已修复）

默认实体模型可能把 `main.cpp` 和整个许可证短语识别为机构；当模型命中只部分跨越技术词
保护区时，检查会误报未完成，进而阻止精修和独立源码交付。现只在实体检测输入中等长屏蔽
已知源码扩展名和完整常见许可证短语，结构化规则仍检查原文，名称、署名和自定义敏感词
不作全局豁免。默认模型在合成代码入口的样例通过，并非所有文件名和许可证形式的准确率保证。

未完成的代码部分稿此前没有索引和代码版面文件，JSON 导出器会误判为普通文档。现交付不含
源码和路径的代码模式标记，两个 JSON 接口及 ZIP 格式导出据此保持代码模式的既有行为。
发布代码产物时先写入模式标记，全部产物就绪后再提交本轮质量报告，避免中途读取误判模式
或把待完成交付看成已完成。
首轮失败留下的空权威几何目录允许安全复用；非空、符号链接和其他无法核实的旧产物仍拒绝。

另一个反例是带缩进的源码署名被 Markdown 当作代码块，导致检查成功却漏掉署名。现按源码
坐标检查前置注释和代码请求字段。仅修正缩进语义时，本机默认中英文模型仍漏掉合成的
`// Author: Cedar Ridge`。现在字段规则也读取去掉注释符的等长文本，块注释按结束符切分，
同一行紧随的代码仍按正文处理。许可证和结构化值的遮盖区间先排序、合并，再等长屏蔽。
回归同时核对模型收到的文字、精修请求及独立源码中的实际位置。

实体模型失败后，代码路径和诊断报告此前仍可能保留未经核查的人名。现在部分稿的质量报告在
发布和读取时只保留已知问题代码、固定说明和数值；报告自身提示检查未完成。旧报告的质量接口和
ZIP 在读取时执行相同保护，不改写旧文件。未知问题类型以隐藏详情的通用条目保留，不能据此
恢复具体诊断；已完成的代码任务与普通任务保留原报告。

本机装有实体模型而 CI 没有时，单独 mock 旧 guard 的检测入口不能模拟完整失败：源码路径的
位置检查使用独立入口。旧端到端断言还要求交付源码索引，与未完成检查只交付带提示部分稿的
契约冲突。测试须同时固定两处检测状态，验证失败时不发生模型传输，并保留检测就绪的正例。
质量报告接口增加参数后，替身也须遵守相同签名，否则与脱敏无关的照片裁剪测试会统一失败。

## PPT / PDF 脱敏映射失败与临时工作区清理竞态（2026-12-10，部分缓解）

对同一批本机 OCR 快照回放时，`6c05d19` 的 PPT 及两份 PDF 在默认本机实体脱敏下完成；
`e13627c` 则在版面实体与正文映射阶段报告 `pii_layout_mapping_ambiguous`，三组均未交付
成稿。单独关闭人名或机构名识别仍失败，同时关闭两者后才完成；这只是消融，不能用来证明
隐私安全。当前遇到无法可靠映射的版面实体时保留其余已定位的遮盖，禁用该版面和模型传输，
在正文与任务状态明确标记检查未完成，允许下载部分遮盖稿。真实样本三组仍是部分稿，未能证明
无法映射的内容已遮盖；定位与完整脱敏仍需继续改进。

同一 PPT 失败路径两次出现工作区清理竞态：一次删除目录时报非空并掩盖原异常，另一次失败
返回后有两张预处理原图被重新写入私有临时目录，而质量报告声称工作区已清理。实验中目录的
父目录权限为 `0700`，但未经遮盖的文件不应延长驻留。本机通过控制透视矫正线程复现：取消并
等待 OCR 生产者后，`asyncio.to_thread` 中的工作仍能在清理完成后重建目录。现对前处理、OCR、
交付写入及 PDF 渲染等路径等待实际线程结束，并移除未经核实的“已清理”提示。合成阻塞写入
测试覆盖 PPT 生产者故障、重复取消与代码渲染重复取消；不能据此推断所有系统级清理异常均已覆盖。
后续审查发现把整段 OCR 协程屏蔽会使等锁与普通异步等待无法取消。现在恢复这些等待的取消，
只等待内置 worker 已发出的写入命令和阻塞写入；合成真实子进程覆盖了写盘与重复取消。
worker 超时后还要终止及重建，只有确认重建成功才允许重试 OCR。私有命令发出前登记写者，
取消与终止失败相遇时以终止未确认为准。合成子进程在此后仍能写入原私有目录；下一任务确认
同一 PID 命名空间的进程或独占进程组已退出后才能回收。第三方引擎的后台写入需单独验证。

代码栏二次 OCR 曾绕过首轮写者登记；画布子进程终止未确认时、画布快照线程在取消后写盘时，
也能复现目录被提前删除。二次 OCR 和画布子进程现共享本轮私有目录的写者登记，快照线程在
私有任务中等待结束；普通任务的线程取消行为保持原样。画布子进程在启动前先登记未知写者，
成功取得进程组身份后再转为可核验的登记。启动或身份登记中断时未知标记会保留，无法自动确认
安全的目录不会自动回收；若随后确认进程终止则回收，否则须先查明写者确已退出再处置。
合成子进程和线程测试验证了上述窗口，
不代表对第三方 OCR 引擎或所有后台写入的完整审计。

PDF 现有摄取仍会把未遮盖的渲染页写到输入目录，图片像素和插图本身也未由文本脱敏覆盖；
源目录只读时该入口无法完成渲染。PPTX 结构化输入在启用隐私时明确拒绝，尚未实现对应的
正文、插图及预览隐私处理，不能把 PPT 照片模式的结果视作 PPTX 直解析的验证。

## 模型回显中的记录错位与部分遮盖稿丢失告警（2026-12-10，#144）

全文计数相同仍可能出现两张表互换章节、插图藏入模板、或借下一节的相同文字填补缺失记录。
复查需沿模拟模型、完整重组和下载包对照来源，允许格式转换，并核对同名标题的次序、表格行列及
跨度、可见插图及前后仍能对应的段落。重复节只有无标签尾段能区分时应保留其值；若两节已由
其他差异值分别定位，附加说明可以改写。外部样式与一般正文的语义等价仍需独立判断。

仅在 API 或 JSON 中报告实体检查未完成，会使脱离应用的 Markdown 失去警示；定位 PPTX 直接读取
版面文件，也可能跳过 Markdown 的提示。部分遮盖稿须在正文及导出物内实际可见。核验时同时打开
单文件、ZIP 内正文、PPTX 及真实 XLSX 工作簿，并在保留旧数据库告警的情况下移除旧稿中的
提示，验证重新下载及编辑后的行为。XLSX 曾只保留 HTML 表格，连首段提示也一起丢失；
现写入可见的首张说明页，并更新缓存键，防止命中旧工作簿。已登记裁图缺少源文件可按页报告，
识别阶段没有图片框的原照仍须回到图像核对。

## FastAPI 与 OpenTelemetry 日志接口不兼容（2026-12-05，临时限制）

FastAPI 0.165.1 的原生遥测按位置调用 OpenTelemetry 的 `get_logger`；
[OpenTelemetry 1.46.0](https://github.com/open-telemetry/opentelemetry-python/releases/tag/v1.46.0)
将可选参数改为仅关键字，致使普通 HTTP 请求抛出 `TypeError`。CI #158 的 Python 3.11
和主质量作业均复现该失败；隔离环境固定 FastAPI，只将 OpenTelemetry 从 1.46.0 切换到
1.45.3，同一请求从失败变为 200。项目依赖暂限制 `opentelemetry-api<1.46`，避免全新
安装解析出已知不兼容组合；上游修复后应重新验证再移除限制。此约束可能与要求 1.46 及以上
的其他组件产生安装冲突，应显式解决，不应强行忽略依赖检查。

## 屏摄跨页重叠与截断代码（2026-12-04，部分修复）

来源相邻页的精确行重叠曾只搜索末尾 20 行，较短的重复前缀可能先被采纳，保留后续重复；
单一模板行反复出现也会被误当成重拍。现按原始物理行寻找完整首尾重叠，至少要求两条不同的
非空行；重叠两侧附近出现同名异值字段时保留两页。代码缩进、字符串空格和其他空白差异不被
归一化。该字段检查只覆盖可识别的单行字段，不能证明所有正文记录均已可靠对齐。

增量归并曾以累计成稿尾部代替上一张来源页：中间页全部重拍时，第三页可能匹配更早的正文而误删
独立记录。现只从相邻来源页产生候选，并检查成稿尾部与相邻字段；脱敏精修生产者以内存保留最近
32 行中的字段上下文，避免跨多张重拍丢失冲突字段。实际接纳的重叠决定供本机版面脱敏投影使用；
连续重拍时仅沿每一步都能唯一定位的来源值传递，歧义继续失败。复用 OCR 页时清除上个任务的
归并决定。上述检查仍不涵盖所有无标签、跨行字段，也不识别 OCR 字符不同的重拍。

屏摄侧栏的搜索、首页和目录有时被识别成含合并单元格的控件表，旧版因此无法建立同栏菜单证据。
现在仅对三个独立控件、短界面符号、同栏连续菜单及独立主栏共同成立的情况识别，整表按单元格
内容与行列跨度核对；数据值、正文同名内容及表格结构差异保留。右侧大纲也可能被误标为算法，
单个多行块须同时具备确定的界面图标标题、至少八条不同的短标签、左侧界面与独立主栏证据才处理。

同轮两份真实照片回放中，20 页样本删除了已核对的侧栏内容；52 页样本删除一块经视觉核对的大纲，
非空删除行均来自该块。两者图片引用仍与来源字节及顺序一致，但质量报告仍有待复核线索。视觉核对
发现 52 页多处代码重复；其中一处两页的同轮 PP 行均支持后一页写法，现行自动归并仍不能安全处理
其中的 OCR 差异，不能以模糊相似度删除。独立私有试稿分别处理两处正文和六处代码重叠，保留的代码
仍可能有识别错误，不能视为整篇验收。第三份照片样本的一页原图有内容图而同轮正文与插图均为空，
属独立 OCR 缺口；相邻前页虽有同一图的裁图，但右侧被截断，不能视为完整恢复。空页相邻后页
还显示另一幅完整图，同轮 OCR 仅有少量文字且没有图片引用，后一页的插图则是另一幅图。

后续依据原照追加核对三组代码重拍。前两组保留更完整的后一页；第三组两次 OCR 的重叠部分只差
一个界面折叠符号，也在独立试稿中保留更完整的后一页，删除前一页 13 行。试稿的 8 张插图字节和
顺序保持一致；这些视觉决定尚未形成通用自动规则，代码本身及其他页仍需核验。
进一步核对两组后，试稿累计处理 11 组代码重拍：一组按原照和同轮文字证据补回后一页漏识别的
注释与字符；另一组的某行右端在两张照片中均被截断，两次识别的末尾不同，因此在试稿中保留两种
候选并明确标注未确认。插图引用、字节和顺序不变；不得将局部复核当成全文验收。

局部特征配准在 6 组视觉确认重拍中有 2 组未得到强一致信号；4 组非相邻对照也未达到同一条件。
这只是小样本对照，不能把配准失败当作无重叠，也不能把配准成功当作代码字符或记录字段相同。

20 页照片的视觉总览进一步发现，左侧目录在部分页面仍被反复写入成稿。该页控件与下方目录被 OCR
分为不同的横向栏组，后续较短菜单还会替换先前的跨页识别线索，因而并非每个目录项都能匹配到。
单纯保留全部历史线索在这份样本中可额外识别部分目录，但合成对照表明菜单变化后会误删独立正文中
与旧目录同形的列表，不能安全地作为通用规则。照片逐框确认后另生成 20 页独立试稿，从 13 页
移除 184 行目录，图片字节和顺序不变；仍需能区分界面身份及真实正文的通用来源证据。

另一份样本中，同页控件和缩进目录也被拆到不同横向组。在固定 OCR 的一页对照中，把横向相交的
区域按传递连通合组，可额外选中 18 个经原照确认的侧栏区域并从正文去掉 13 行；合成反例中，
相同规则却会选中 6 条独立正文记录，而基线未选中这些记录。因此没有采用该规则。此结果只覆盖
一张真实照片和一个反例，不能据此估计整批召回率或误删率；仍需可靠区分界面身份与正文来源。

## 隐私任务的普通段落与版面歧义（2026-12-04，部分修复）

无脱敏文档也会在未启用精修器时进入分段及全文相似去重，导致来源中不同的相似表格和同名前缀
章节被删除。现关闭精修时直接按来源归并，保留相邻照片有来源证据的重叠处理；非隐私精修路径的
候选表格 / 章节去重还须满足来源记录计数，无法证明时保留去重前结果并记录。独立的无脱敏任务
不得继承复用 OCR 页的实体检查失败状态。计数下限仍不证明同形记录的精确位置或阅读顺序。

进一步的合成反例中，关闭脱敏后模型保留两个同名 H2，却删掉第二条记录的联系方式；仅核对标题
计数无法发现。现对来源中同名异值的可识别单行字段核验各自 H2 内的次数、顺序和值，分段重组和
整篇精修后均检查；整篇缓存写入前和读取后也检查，不合格的旧整篇缓存失效。不满足时回退来源、
失效本轮使用的段缓存并提示。隐藏标题、隐藏字段、代码块和图片替代文字不能充当可见证据。普通
段落可以继续改写；无字段标签、跨行字段和其他结构未由此证明保真。

精修只核对表格和标题时，模型可把两条脱敏后同形的普通记录删成一条。现按完整文档或完整
幻灯片页的可见段落逐次、保序核对；无法确认保留时回退已检查来源并提示，失效未通过核验的
缓存。代码块、图片替代文字与隐藏内容不能代替正文；隐藏状态需沿外层 HTML 容器传递，不能
只检查段落内部。分段切开代码围栏时须等重组后再核对。

版面整块因 OCR 差异不能对齐，但实体相邻上下文在清洗页唯一时，可按原文坐标补充该处编辑。
关闭精修的本地成稿可延后歧义核验；仅在所有可能位置已独立遮盖或纯模型命中经精确复核放行时
交付。可靠字段不能放行；受保护范围只有经用户确认的纯模型误检可以原样保留，确定敏感则停止交付。
同形块阅读序与前后块约束的对照在一份真实照片样本中未
减少待定命中，因此未纳入实现。正文使用 HTML 实体、URL 编码或行内格式表达同一实体时，逐字
位置不存在并不等于实体不存在；不能安全定位的等价形式须失败，不能静默放行。

离线照片命令支持生成本机逐处复核清单并在用户决定后重新核验；相交候选须成组作出一致决定。
单行结构内的可映射等价变体也须带保护标记进入复核；结构定义复用实体脱敏规则，用户判为敏感时
仍不能改写结构。等价检查不能通过删除已遮盖内容凭空拼出误报，也不能把合法生成代号当作原文；
空或不可见占位符确实拼出待保护名称时仍安全失败。
带隐藏 HTML 或其他难以保证可见性的格式代号按可能不可见处理，避免把隐藏节点当作分隔符。
跨行模型命中的物理拆分结果可能仅为数字；不能把该片段再当成独立名称在整页扩散，应以完整模型
证据映射可定位的整体候选。长表格行须完整交给用户复核，整体清单超过大小上限时显式失败。
清单的使用和限制见
[照片流程](doc-content-crop.md#版面实体的本机逐处复核)。模型漏检与编码形式无法定位仍需另行检查。

模型自动遮盖与版面歧义复核原先是两套候选：正文中被自动遮盖的技术词无法通过歧义清单放行。
本机会话现把未经可靠字段覆盖的正文模型命中也纳入同源复核，并允许同文组选择保留或遮盖；
可靠字段及结构化范围继续单独保护。句号等跨行模型命中的纯标点拆分结果不能作为独立名称扩散。
随后发现唯一映射的版面模型命中仍可绕开清单直接遮盖，现同样列入复核；纯模型候选与独立主机
地址规则部分相交时，可放行模型误报，但规则命中的地址范围仍受原配置保护。
52 页按用户决定生成的首份私有尝试稿有额外人名 / 机构名标记，至少一组保留项出现次数不足，
另有 2568 条 PP/VL 待核对线索，不能作为通过验收的成稿。后续根据用户决定重跑 20 / 52 页：
指定词各两处已遮盖，同轮原文中选择保留的模型候选在对应页面的出现次数未减少，图片引用与来源
校验通过；但仍分别有 526 / 2499 条 PP/VL 待核对线索，统计匹配不能证明精确位置或 OCR 完整。
用户明确允许的主机地址仅在该次
复核任务中保留，默认主机规则不变。20 页同轮 PP 在裁框外的 133 条归一化长度不少于 4 的行中，
有 25 条未在任一 VL 原始页找到，另有一处图像未匹配及替换字符、疑似重复线索，尚未逐处判定。152 页
样本中有 5 页 VL 正文为空，PP 检测到文字，同配置重试未恢复；不能将清单生成视为样本验收通过。
已核对文字均在 VL 输入范围内，VL 版面主要落到 Markdown 默认忽略的页眉和页码；关闭版面检测与
分片可恢复部分文字，但仍存在未匹配 PP 行。五页同轮页眉 / 页码区域总共分别只识别出
19、4、6、8、4 个字符，单独取消类别过滤不能恢复正文；不能将部分识别视为完整或静默替换。
以核验过摘要的同轮
证据调用既有单页审计，5 页均产生 `vl_empty_with_pp_content` 待复核信号；这不是成稿恢复。

## 隐私任务的完整记录、缓存与插图交付（2026-12-03）

段缓存和按段表格检查都只能看到局部：实体检查失败后的锁存状态可能未传入缓存分支，
跨段表格则可能在每段都不构成完整表。现在阻断状态覆盖缓存复查及结果使用；隐私任务
按实际渲染的 HTML / Markdown 表和标题核对完整来源、重组及发布前结果。整篇精修的
多块拼接也核对原文，失败回退来源并提示，同时失效本轮使用的段缓存，避免续跑反复命中。
标题允许调整层级和行内格式，但代码示例和同名标题不能冒充丢失的章节。
回复新识别的来源敏感范围须先绑定原文并贯穿回退；不能定位时失败，不能依赖回退后复检再次命中。
结构化规则和 NER 命中重叠时须保留合并前实体证据；模型新造的凭据字段不应反过来污染来源分类。

缓存目录原来只检查私有目录本身，固定名称的临时文件和结果文件可跟随旧软链；合成反例在文档和
PPT 续跑中均能复现目录外文件被覆盖或读取。现使用独占创建的同目录临时文件，读取前以文件描述符
核验类型；私有缓存再核验所有者、权限和硬链接。已发现的目标软链不覆盖，不安全缓存作为未命中，
私有缓存日志不记录路径与异常正文。该保护不覆盖同一用户并发替换整个缓存目录的情况。

OCR 结果文件缺失但内存正文可用时，清洗器原先在回退日志打印来源路径；几何引用异常还会输出
文件名和异常堆栈，质量报告写入日志则包含输出路径。现针对隐私任务隐藏这些路径与异常正文，
几何警告保留页序号，质量报告保留问题数；普通任务保留原诊断。仅验证上述入口，不代表其他
组件及第三方日志已经完成审计。

多目录调度曾在日志及协程名中使用原始子目录名；PPT 报告写入失败也会记录完整异常。现隐私
任务只记录分册序号和失败阶段。更早的输入预检异常还会被任务管理器开发模式写入任务错误、
日志和 `debug/error.txt`，绕过文档流水线的失败保护。现在任务管理器按请求快照或默认配置
判断隐私，发布安全原因或不可逆摘要，不写原始失败调试文件；显式关闭隐私仍保留原有诊断。
复用目录已有旧版 `debug/error.txt` 时拒绝该目录、保留原文件并提示换目录。该处理不代表
所有第三方或其他组件日志已经审计。

代码无前置注释时用空词表表示无需实体检查；有注释且检测失败仍按配置阻断。
照片、PDF 与 PPT 的私有插图区域使用渲染器的同页复制记录映射到交付文件，未发布的
区域不返回已清除的私有路径。直接调用模型的测试按实际输入显式设置出云策略；
本机 OCR 样本启用脱敏且实体检查失败时拒发。
真实 OCR 测试日志只保留段数、长度和缺口数量，不打印来源正文及缺口上下文。

这些检查覆盖可识别的完整表格、标题及普通 Markdown 段落，但不能证明模型复制的同形内容具有
相同来源，也不覆盖任意自定义 HTML 块或插图像素。实体模型本身仍可能误检或漏检；跨段 OCR
缺漏不能由记录计数证明不存在。

## 可选 NER 环境与隐私测试隔离（2026-12-03）

CI 的开发依赖不包含可选 spaCy 和实体模型；本机安装模型会掩盖测试对 NER 的隐式依赖。
只验证手机号、邮箱的用例显式关闭 NER；实体识别用例注入可控检测器，并分别覆盖检测失败时
拒绝实际传输。旧词表不能代表新正文已检查，也不应让测试依赖全局同形词替换。

## 版面实体证据与跨页正文投影（2026-12-03）

正文和版面各自识别后，丢弃版面命中或把已检查的页重新送进不同上下文而覆盖原编辑，均可能让
确定的实体漏入精修请求或成稿。现将实体编辑绑定到清洗原页坐标，重拍区域随实际留存页迁移，
定位块复用编辑。只有可唯一对齐的位置才发布；存在无法消解的歧义时任务以安全原因码失败。
跨页代码块和无法对齐的定位块分别保护，不能为了掩盖身份破坏格式或全局替换技术同形词。
已检查的重复区域无需因其他区域有编辑而重投影；真正无法投影时在结果和语义 sidecar 报告页数。

## 照片备用引擎、页数和代码保真（2026-12-03）

照片画布与 PP/VL 核验原先共用同一个准入判断，导致 basic 和 DeepSeek 被挡在任务入口外。
现将引擎选择与 VL 专属核验分开：备用引擎仍走 PP 画布前置，交付结果明确标记尚未经过
PP/VL 核验。它仍依赖本机 Paddle client 与画布模型；不意味着可以完全卸载 Paddle。
basic 只产生行级 OCR，表格、插图和版面还原能力不能等同 VL。

单个来源文件在流水线中代表一页；多页 TIFF 在应用排除清单后统一拒绝，须先拆页。
重复清洗保护代码、字符串、链接和 HTML 代码区域；其中的超长重复仍会作为复核线索报告，
不能因重复就直接判定可删除。画布子进程的脱敏失败只发布白名单阶段与原因码，原始日志和
未脱敏证据随私有工作区销毁。开发安装可显式下载固定 revision 的画布模型；已有权重的结构
和摘要可检查，但仅凭本地文件无法证明其上游 revision。

## 屏摄导航进入正文与长片段循环（2026-12-01）

同一侧栏可能在相邻截图里识别成多个标题、一个多行代码块或一个单列 HTML 表格。定位 JSON
中的成稿文本匹配也可能将含通用短词的正文指向边栏。文档清洗改用 OCR 时的同页版面和文本，
给跨页重复菜单附加顺序证据。没有足够证据的片段保留。回归同时核对菜单、正文日志、表和插图；
只统计关键词减少会漏掉激进遮盖造成的性能采样行丢失。

更广的真实样本还暴露两种漏检：菜单的“首页”可能带图标，右侧大纲的标题可能连同界面图标被
识别成一行。现在识别这些控件，并用大纲标题限定栏的横向范围；普通目录标题和相邻正文保留。
无 LLM 不意味着能判断所有版面，未识别的侧栏仍可能进入成稿。

前置屏幕候选的真实 OCR 出现双列导航表（第二列为空值或界面图标）和右侧单列大纲，旧清洗只接受
单列表且无法从配对界面识别纯“大纲”。现在要求左侧搜索、首页、目录和图标组合同时成立，再结合
位置及跨度识别配对大纲；跨行表按整体核对，数据表、图片重叠与无同页证据的目录保留。界面文档中
可能有与导航外观相同的真实内容，规则仍需人工抽查。

前置实验首次对照把候选图放在任务输出目录之外，几何引用被正确标为 unavailable，流水线丢弃该页
版面后无法运行侧栏清洗；该组直接成稿不能作为有效对比。随后以 OCR 输入哈希校验缓存并在任务输出
内放置同字节底图，重新发布有效引用、清洗及导出。屏幕候选可能改善设备图标，也可能使可见代码
在 OCR 原始结果里丢行或误识；目前不迁移。相同输入的两次生成也可能不同，不能把每项差异都归因
于预处理。

自动正文裁剪在无侧栏页面上可能切断长句或流程图。新增候选框跨界检查，发现长结构或同侧多段
结构横穿边界时保留原图。该检查不能证明框外没有独立内容；已知裁好的输入仍应关闭自动裁剪，
而保留原图可能让浏览器界面再次进入 OCR 版面。

PP-Structure 正文裁图实验中，一张宽表格只检出页底两个文字块，初版裁框丢掉右侧图表；行检测
却识别出了图表中的文字。后续候选将正文栏中不相交的文字行也纳入，并可用第二版面模型的图表框
辅助扩边。该页图表原本已被界面遮挡，裁图只能保留照片中可见部分。文字行与版面都可能漏检，
第二模型也可能误检，不能由此保证其他页面不误裁；该路径仍是独立实验。
对该页检测出的表格局部再次运行两种本地版面模型，结果仍只有整表框；后续 OCR 将图中文字并进
单元格，未导出独立插图。保住截图像素不等于成稿保住插图。

另有路径、格式串和类型片段的超长精确循环超出原有 1–4 字符单元上限，整行删除会连带丢失
命令、正文或所在表格。折叠仅作用于游程，保留审计标记。详见[清洗契约](backend/processing.md#51-ocrcleaner-清洗流程)。

完整文档复测又发现普通标识符循环：代码截图的 OCR 原文生成约 8,600 字符的下划线词组循环，
成稿中原样残留；原图没有该循环。长单元正则能找到重复，但技术片段判据不认可普通标识符。
现对非引号或链接中极长、精确重复的下划线标识符保留样本和折叠计数；逐页原始 OCR 不变。旧实页
回放后最长行从 8,689 降到 68 字符，合成测试还核对正式成稿、代码上下文、短循环及字符串和链接。
标识符也可能确实很长，折叠标记仍需对照来源；多样的非精确循环不保证检出。

画布加版面复测中，前置 PP 在一张屏摄流程图上给出图像框，后续 VL 的该页原始结果却为空；图像
像素在画布和候选裁图中仍可见。前置版面与后续 OCR 各自检测，不能认为前置检出就等于成稿保留。
实验从前置框另存待复核图，不自动补入正文；同一轮有两篇文档仍把点赞图标导出为插图。
其中一篇的新成稿还存在重复章节标题及参考表。自动识别缺图、正确排序、过滤图标和区分重复内容
与跨页独有内容尚未解决，不可据此迁移默认入口。

后续独立核验实验按哈希和画布坐标比对 PP、VL 与按页锚划分的成稿，发现分歧时保留截图与本地重试
候选。已知漏图页的画布重试仍为空，局部重试找回照片中可见的流程图部分；没有自动合入成稿。
四份文档 40 页全部触发待复核，行块切分和跨页归并等会增加提示，尚未完成标注和阈值校准。
不能以复核提示数代替误识率，也不能据模型一致认定事实正确或表格结构完整。

同一画布换用不同代的 PP 文字检测与识别权重，即使版面模型没变，也会改变正文边界。
同机 CPU 对照中三页送给 VL 的裁图全部变动，最大的下边界差 82 像素。
安装包的画布前置按独立模型槽及权重摘要绑定；诊断迁移差异先逐页比对送识图哈希，再比较 VL 与成稿。

实页检查发现代码截图的连续行号被分别当成与整块代码不一致的数字。仅凭数字递增或靠左不足以
证明它是行号：可能是真实数据。实验入口结合代码区域与同一行文字归组，仍保留每条原始待核查
线索；经相邻页原文和成稿逐字、逐块核实的材料才可消解特定缺失提示，仍不证明事实或阅读顺序。
四篇实文 724 条初始线索中 9 条满足该保守规则，715 条仍待核查；按位置归为 306 组，不能把组数
下降当成识别错误率下降。图片与表格漏识、侧栏以及语义错误仍未解决，不能据此开启自动入库。

画布与核验接入开发流水线后的四篇复测中，40 页原图、画布、PP 证据、VL 输入及运行指纹均与上轮
一致，但只有 36 页 VL 原文逐字节相同；两篇成稿发生变化。其中一页 VL 输出表格 `tr` 数由
10 变 8，数字片段统计减少 4 个；另页 `tr` 数由 19 变 18，数字片段也有增减。标签数变化不等于
真实漏行，仍须对照原图；两轮复核的线索总数却相同，证明当前 PP/VL 提示不能替代表格逐行核对，
也不能据提示数断言两次内容一致。本次没有把推理差异归因于流水线接入或证明新一轮更准确。
对照照片进一步确认，其中一页将子系统文字并入了相邻列；人工抽查的七个文件名两轮均存在，仍不足以
证明列间关系正确。新规则只在完整未合并表头和多条高分重复标识符同时有几何证据时提示疑似错列，
不改表格。40 页、23 个 VL 表格的旧结果均未触发；本轮结果触发已确认的 1 处，并在单页真实流水线
复用经过哈希校验的同一 VL 缓存复现。随后单页命令重新运行 VL，一次已抽查的子系统文字回到原列、
另一次再次出现线索；不能仅依据某次重试或未触发来自动覆盖成稿。样本未逐表标注，不能据此估计
召回率或排除其他错列。

对同一真实表格进一步检查，首轮 VL 不仅将两个标签混入交付列，该行还有三个照片中可见的交付项
未落入交付列；先前在全文找到这几个文件名，并不能证明它们在此表的单元格关系正确。整页 VL 重试
虽把标签放回对应列，却把一个文件名识别成包含替代字符的错误内容，并重复或错配说明。相邻照片
覆盖同一表格，其 VL 也出现错字、幻觉和行列错配。对表格局部运行本机 PP 表格识别，得到 25 个
单元格框，但表头和列序出现明显错误。模型有框或复核规则未触发，均不足以证明可以整表覆盖。
按原图人工核对后另存了仅改一行两个单元格的示范副本：原文字均保留，补入三条前置文字行可见的
交付项，其余文稿逐字节不变。该例不是自动修复，也未对整篇或跨页重复表格完成质量验收；不得
据此自动替换原文或认定入库安全。

后续接入逐页局部纠错：对原始证据和候选再次核验，真实反例中两个错列标签可移动且原字符守恒；
三个疑似遗漏的文件名被另列为待核查，没有自动补写。四篇 40 页受控缓存回放只有该表发生一次
局部修正，其余表格未逐项标注。另一次真实单页重新识别没有触发错列规则，输出却包含替代字符和
其他文字错配；替代字符现按区域或页级提示，普通流畅错字仍可能漏检。不同检查的未命中不能当作
正确性认证，也不能直接作为知识库入库许可。
实页渲染还发现，仅把错列标签逐项换行会与另一列的数据错开。纠错现按文字框垂直重叠排列两列，
对疑似缺项只保留空位；重叠关系不唯一时不修改。部分导出器仍会折叠单元格换行，不能据导出文本
推断其中的逐项配对。

回放发现旧的同名 H2 去重会通过空章节间接连接两段不同正文，再删除其中一段。
审计记录中被删章节与最终保留者的匹配结果为 `no_match` 即可复现。逐项与最终保留者
直接比较，避免从正文移除原文独有的段落和插图。
高相似度和子序列也可能漏掉指令中的否定词，压缩空白会丢失代码缩进；标题正则还会将
围栏代码中的 Markdown 示例当作章节。只在真实 Markdown 标题间做逐字对照，保留有差异的文本。

复核又发现同侧的独立读数会借用相邻菜单的证据；反过来，要求所有框共享一条竖线会漏掉
多级大纲中的缩进项。先按横向栏位匹配，允许条目直接与菜单控件或大纲标题对齐，再用纵向
条目、主栏与原文确认。PDF 渲染页保留原页导航。裁图与另一来源页同名时，输入哈希只保证
当次识别所读的像素，不能阻止后一页覆盖已登记的缓存；须连同插图、几何及成稿一起验证页身份。

代码示例和实际表格、图片、页锚使用同一套拼写。核验应读取 Markdown 的块与引用上下文，
成稿缺图仍须报错，代码中出现改后表不能消解线索。历史报告须链接本轮实际验证的原文、成稿
和插图。任一页证据校验失败时，其他页面的跨页消解失去依据。对脱敏重跑，任务根准入与质量
接口均须核对已排除的叶子；已有原始证据不能留给新脱敏任务作为可读取产物。

## 历史快照复跑受到新 OCR 默认值影响（2026-11-02，运行参数规避）

为分享素材复跑公开基线 `19ca6b1` 的 OCR worker 时，当前 PaddleOCR `3.7.0` 默认选择 PP-OCRv6，
CPU 推理触发 oneDNN/PIR 的 `ConvertPirAttribute2RuntimeAttribute` 错误；仅设置 MKLDNN 环境变量
未能关闭该路径。保持历史 worker 文件不改，由临时运行包装显式指定 `ocr_version=PP-OCRv5`、
`device=cpu`、`enable_mkldnn=false` 和 4 线程后，指定样例的实际 OCR 成功。

历史源码 SHA 不足以复现旧运行环境，宣传与评测须同时记录依赖版本、显式参数和真实产物，不能把当前
依赖的复跑描述为旧环境的完整重建。本次参数规避不修改生产实现，也不代表完整 Pipeline 已通过。

## Codex 提示词重复加载与确认门漂移（2026-09-07，已修复）

旧 AGENTS / global / workflow 重复加载要求，global 将条件确认扩大为一律确认，Claude 入口还保留旧
产品方向。通用要求已合并到 AGENTS，专项按实际操作加载；skills 保留脚本约束与真实验证。维护时核对
约束归属与任务读取集合，避免再次复制；评估及证据见 [提示词链路精简](codex-prompt-design.md)。

## #115 公共协议正反例不闭合（2026-09-07，设计已修复）

**现象**：设计消融发现，§17.4 的最低反例表把仍已登记的跨 spec tuple 笼统列为拒绝；§17.5 的 A1 空
capability 负例又缺少 §17.8 所要求的同 snapshot、单轴、先 final-valid 的合法正例。普通文档门通过无法
排除这些语义矛盾，完整实验与修复证据见 [开发进度](progress.md)。

**处理**：[公共机器协议设计](managed-local-llm-design.md) 以完整 error tuple 为准，明确合法替换与未登记
组合的不同 expected，同时保留 producer 不可覆盖派生字段的边界。H 追加独立公开 root AP，保留旧七项
descriptor；AP→A1 只改顶层 selector，为 capability guard 提供可达正反例。新 H 使用独立材料身份，B-H、
CLI 与 oracle 最低覆盖同步，不放宽同 snapshot、正例先 passed 或既有 root 同版本 observable 约束。

**可复用约束**：反例先从权威 registry/关系式求出非法差集，不能只凭“来自另一 spec”判负；每个完整链路
负例先证明同材料 snapshot 内存在合法 twin，再核对单轴变化及移除目标 guard 后的精确观察。后层仍 reject
时检查首次拒绝/必须 trace 是否按设计改变，不能只看最终布尔值。文档语义复核、普通文档门与正式 oracle
执行分别记录；本次只闭合上述两项设计缺口，未运行正式 candidate/runner。

## #41 identity 坐标空间重复保存 bbox 底图（2026-07-22，已修复）

**现象**：structure/VL 即使关闭 UVDoc、方向分类也固定关闭，仍把
`doc_preprocessor_res.output_img` 重新编码为 `coordinate_image.png`；Pipeline 随后再复制一份到
`.ocr_processed`。现有 UVDoc 评估集 5/5 页中，OCR 输入与坐标图逐像素完全一致；输入文件约
0.7–2.1 MB，重复 PNG 约 3.3–10.5 MB，bbox 本身则已在 `coordinates.json`。

**边界**：不能普遍删除底图。UVDoc 是非线性稠密形变；侧栏二次裁剪、resume、颜色采样和前端 overlay
也必须取得 bbox 的真实像素平面。仅凭开关关闭或宽高相同无法证明 identity。只跳过复制也不够：旧
content crop / 矫正图可能残留，API 若继续按目录优先级猜测，会把本轮 bbox 叠到上一轮处理图。

**处理**：geometry cache 升级为 schema v6，显式区分 `coordinate_space=input|derived`。worker
只有在 Paddle 运行态确认未预处理且输出与 OCR 输入解码像素精确相同时才用 `input`，manifest 绑定
输入/正文 hash 后直接引用输入图；否则用 `derived` 并保留一份无损坐标图。Pipeline 不再复制图片，
而是原子写逐页 `.ocr_geometry` 权威清单；API 发现清单后只按其中路径/hash 取图，绝不回退旧启发式。
任一 hash、路径、symlink、正文或空间声明不一致仍 fail-closed；旧 geometry schema 明确失效。设计与
验收记录见 [issue #41 identity 几何缓存验收报告](issue-41-geometry-cache-acceptance.md)。

**证据**：identity、同尺寸像素漂移、runtime 预处理声明、input 无 PNG 的 fresh/cache、derived 单图、
输入/父原图替换、旧 schema、裁剪二次 OCR、运行代次清理、孤儿页、原子引用、tombstone、EXIF 旋转图、
API hash/path/尺寸/symlink 拒绝和旧任务兼容等 140 项聚焦回归通过；Ruff 与 13 个改动源/测试文件的
strict mypy 通过。相同 5 页在 schema v5 基线与当前 v6 重跑间，`result.mmd` 和规范化
`label+bbox` 摘要均 `5/5` 相同，bbox 总数保持 `40`；v6 全部声明 `input` 且不生成坐标 PNG。输入共
约 7.48 MB，旧流程两轮重复 PNG 共 `74,672,096 B`，当前为 `0 B`。仓库快照不保存相机文件名或 OCR
正文，并由验收脚本重新校验逐页摘要、计数和零复制约束。

**后续评审补强（2026-07-26）**：稳定的 cropped 路径本身不能证明它仍属于当前源图。源图替换后的
首轮重跑可能写出“不再需要侧栏裁剪”的新 base cache，却留下上一代 cropped PNG/OCR；旧实现下一次
resume 只分别校验新 base 与旧 cropped 自身，仍会返回上一页正文和 bbox。现改为先从绑定当前源图的
base bbox 重放裁剪决策：无需裁剪就只返回 base；仍需裁剪时，还要逐像素确认 cropped PNG 等于当前
坐标图按当前裁剪框所得结果，之后才校验并复用 cropped manifest，否则重建第二遍输入与 OCR。
同轮发现 `create-geometry` 虽会对输入和 Markdown 独立取摘要，却丢弃 v6 manifest 自带的
`input_sha256` / `result_sha256`，串页清单也能被重组为表面自洽的快照；现对每份 v6 清单先核对实际
输入与对应 before/after Markdown，缺字段或摘要不一致均在写快照前 fail-closed，旧 schema 基线仍只作
兼容读取。

## 已裁剪照片仍可能被自动正文裁剪误判（2026-07-22，已修复）

**现象**：文档模式默认运行 `content_crop`。它虽有“正文占满宽度则原样放行”的启发式，但已裁剪照片
仍可能因留白、分栏或稀疏正文被误判为含侧栏，再裁一次后丢失正文。此前前端只有“手动微调裁剪框”
开关；关闭该面板的真实含义反而是继续自动裁剪，用户无法表达“这批输入已经裁好，请保持原图”。

**根因**：是否已人工裁剪是输入来源事实，不能从像素版面可靠反推。把自动检测的安全放行判据当成唯一
决策源，会让误判变成不可控的数据损失；同时把手动编辑器开关与自动策略隐式耦合，界面语义也不完整。

**处理**：新增任务级 `OCRConfig.enable_content_crop`，默认 `true` 并随 OCR 完整快照持久化；服务端
`PipelineConfig.content_crop.enable` 仍是总开关，两者同时开启才自动检测。文档模式前端把“自动正文裁剪”
和“手动预览与调整”拆为两个独立开关，前者显式提交 true/false，已裁剪输入可关闭；后者仍可单独开启，
`crop_boxes` 手动框始终优先。代码、PPT、PDF、PPTX 继续按既有门禁跳过自动裁剪，任务重试 / 继续沿用
原选择；该输入相关选择不写 `localStorage`，选择新图片来源时也恢复模式默认值，避免关闭状态误粘到
下一批未裁原图。

**模式边界补充（2026-07-22 用户确认）**：统一“输入预处理”入口但不统一算法。PPT 展示独立的
`ppt.rectify` 透视矫正开关，代码不展示正文自动裁剪；文档 / PPT / 代码均可使用手动 `crop_boxes`。
代码栏二次 OCR 是 OCR 后的代码识别高级能力，单独命名、默认关闭。

**同轮发现的 basic 缓存串代风险**：手动裁剪图和代码栏增强图使用稳定输出路径；旧实现仅凭
`result.mmd` 存在就复用 basic 缓存，裁剪框或像素改变后可能继续读取旧 `text_lines.jsonl`，再把旧 bbox
发布到新底图。现以独立 `basic_cache.json` 最后提交标记绑定实际输入、正文、行级 sidecar、尺寸和
配置/运行时指纹；旧缓存、半成品或任一哈希不一致都重跑。经验是：任何会产坐标的缓存都必须同时绑定
“输入像素 + 正文 + 坐标 sidecar”，只给正文或输出路径做键不足以保证几何一致性。

**经验**：对可能删除内容的 CV 自动化，只靠“检测不到就放行”不足以替代用户意图；应同时提供显式
opt-out，并把自动策略与人工覆盖建模为两个正交状态。

## UVDoc 离线评估器：坐标图软降级被当致命错误 + 单页失败丢整轮聚合（2026-07-19，已修复）

**现象**（xhigh 代码评审发现，`scripts/evaluate_doc_unwarping.py`）：
- **坐标图软降级被硬失败**：worker 无法提交与正文绑定的坐标真相图时会软降级——仍返回
  `ok=True`、正文与逐行质量证据完整，只是 `coordinate_image_path=""`、`coordinates=[]`
  （worker `handle_ocr` 的 `geometry is None` 分支）。但评估器 `_candidate_paths` 见空坐标
  路径即抛 `RuntimeError("worker 未返回可信坐标图")`，把一个“降级但成功”的页面当成致命错误。
- **单页失败丢整轮聚合**：`main()` 逐页循环无 try/except，且 `summary.json`/`report.md` 只在
  循环后写。任一页抛错（坏图、软降级、content_crop 失败等）都会中断整轮，已处理页的聚合结果
  连同后续页一起丢失，只剩各页 `decision.json`。两个 bug 会叠加——软降级正是中断触发源之一。

**根因**：坐标图只是审计用可视化，不参与择优决策（决策只吃 `quality_evidence`），却被当成候选
必需产物做硬校验；批处理评测缺少“单页隔离 + 部分成功仍出聚合”的容错。

**处理**：
- `_candidate_paths` 返回类型改为 `tuple[Path, Path, Path | None]`：OCR 目录/正文缺失仍抛错，
  坐标图为空则视为软降级返回 `None`；`_run_candidate` 打印 `[degrade]` 告警留痕，
  `CandidateRun.coordinate_image` 改为 `Path | None`。降级在 stderr 与 `summary.json`（坐标图为
  null）双处可见，不静默吞。
- `main()` 逐页循环包 `try/except Exception`（`scripts/**` 已忽略 BLE001；批处理隔离且失败透到
  stderr + summary + report，非静默吞异常；`KeyboardInterrupt` 不属 `Exception`，Ctrl+C 仍生效）：
  失败页记入新增 `PageFailure`，计入 `EvaluationSummary.failed_pages/failed_page_count`，报告新增
  “失败页”表格；聚合结果无论有无失败页都写盘。
- 证据：`tests/scripts/test_evaluate_doc_unwarping.py` 新增软降级返回 `None`、缺 OCR 目录仍抛错、
  `main()` 单页失败隔离后仍写出 summary/report 并透出失败页等用例，`pytest` 通过。

**同轮评审确认的清理（行为不变）**：`_MetricGains` 删除只写不读且命名误导的
`high_confidence_ratio/tilt_ratio/edge_ratio` 三个死字段；`select_doc_unwarping_candidate` 把基线
锚点文本/trigram 由每对 A/B 重复算 3 次收敛为算一次并按参数线程传递；`_prepare_candidate_input`
直接粘贴已解码的 `rgb` 省掉一份全分辨率拷贝；`_sha256_file` 改用 `hashlib.file_digest`。

## #40 CPU 书页 OCR：检测召回、UVDoc 截边与 bbox 坐标（已修复并验收，2026-07-18）

**现象**：`cpu` profile 的 text-only basic 在卷曲书页上可产生字数接近但内容错误的
输出，且按契约不产出 structure layout；`cpu_structure` 降低默认检测阈值后能找回大部分
逐行正文，但贴边首字、页末行和 bbox 高亮仍可出错。

**根因**：默认 `box_thresh=.6` 会过滤真实的低分逐行框，layout 随后用多行大框调单行
recognizer；因此可视大框主要是 fallback，不是 DB detector 直接黏行。另一个独立根因是
UVDoc 的非线性形变：它可把贴边字符推出固定画布，且 layout bbox 属于 UVDoc 输出而不是
去畸变前的 crop。

**已落地**：

- structure 的 CPU/GPU 共用 `det_thresh=.4 / box_thresh=.3 / unclip=1.1 / 3072 max`；`.325`
  已在两端出现真实召回断崖，旧 `.3125` 不再使用。
- worker 保存无损 UVDoc 坐标图，最终 manifest 同时绑定配置指纹、正文 SHA-256 和坐标图 SHA-256；
  加载端重算两个文件哈希，不能只验 PNG 格式/尺寸。缓存、颜色采样、sidecar 和前端处理图共用同一
  像素空间；几何产物缺失、损坏或与正文/坐标图串代时 fail-closed 丢弃 bbox。新推理先清理旧正文、
  Paddle 临时 Markdown 与图片目录；本轮未生成新 Markdown 就失败，不能给旧 `result.mmd` 配新 bbox 后
  重新签出一份表面哈希合法的 manifest。清理前拒绝 `{stem}_OCR` 自身是 symlink 或解析到
  `output_dir` 外；目录内链接只 unlink，不跟随删除外部目标。
- 侧栏裁剪二次 OCR 固定用 PNG 并关闭第二次 UVDoc，避免 JPEG 损失和重复非线性变形。
- resume 遇到缺失/损坏的 cropped cache 会从首遍 bbox 重放侧栏决策，需要时补跑，不退回未裁正文。
- UVDoc 改为任务级显式开关且默认关闭：屏幕拍摄、平整纸页、扫描件和 PDF 渲染页保持关闭，只有明显
  卷曲书页才开启。构造器和每次 `predict()` 都显式传同一个值，方向分类固定关闭；开关变化会重建
  worker，并与 PaddleOCR/PaddleX/PaddlePaddle 运行时版本一起使旧几何缓存失效；仅切换开关时复用
  模型、GPU 和 server 配置未变的 ppocr-server，避免重复 vLLM 冷启动。前端切换到 DeepSeek 时显式
  发送 `paddle_use_doc_unwarping=false`，避免继承服务端的 Paddle 专用 `true` 默认值后被 API 拒绝。
- structure/VL 初始化、PaddleX 运行态或几何握手失败一律 fail-loud 并清理 worker，禁止自动降成
  不产 bbox/插图的 basic 后仍以 structure 状态继续，避免再次出现“字数接近但内容/版面错误”。
- 内容验收改为逐页实读 + precision/recall/F1 + 幻觉、首尾行、图片块和 bbox 联合门禁，
  禁止再以输出字数作为主指标。

**平面/曲面 A/B**：CPU structure 的屏幕拍摄页关闭 UVDoc 时保留 `README`、完整“处理流程”、1–5 条
安装步骤和 9 个 bbox；开启后整段“处理流程”与 `README` 消失，第 5 步变成无意义文本，多个 bbox
左边界塌到 `x=0`。GPU VL 同图方向一致：关闭组完整，开启组丢 `README` 并把第 5 步变成乱码。
明显卷曲书页在 CPU structure 上相反：关闭时首段和代码段大面积乱码，开启后恢复连贯正文。GPU VL
存在内容/几何跷跷板：关闭时主文更完整但混入右侧相邻页，开启时去掉相邻页却伤到贴边首字符。
因此开关默认关闭；明显卷曲页应先手动裁正文，再按实际首尾行/相邻页结果决定是否开启，不能用一套固定
UVDoc 策略覆盖所有 pipeline 和页面。

**自动选择离线复测（2026-07-19）**：在 production `content_crop` 后对 2 张平整页和 3 张曲面页运行
同进程 CPU structure off/on，候选使用 `5%` 安全补边。修正跨画布 edge 假信号并增加字符量下限、
精确重复和阅读顺序门禁后，平整页 `2/2` 保留基线，曲面页 `2/3` 采用候选、`1/3` 假阴性；双跑耗时约为单基线
`2.16×`，峰值约 `6.4 GiB`。这证明“补边 + UVDoc”对部分曲面页有效，但自动覆盖率和成本仍不足以
替代显式开关，因此没有改生产默认，也没有增加用户步骤。

**关闭验收（2026-07-23）**：把 10 页 CPU A6 候选与 GPU VL 参考产物规范化为不含明文的 trigram 摘要，
不提交相机文件名、正文关键词或旧乱码字面量。验收脚本从摘要重新计算门禁：候选/参考字符比
`96.775%`，平均 trigram F1 `94.254%`，逐页最差 precision/recall 为 `91.002%/86.128%`，好页字符比
`99.702%`；峰值 RSS `6,380 MiB`，受控口径耗时 `239/314 s`。全部满足 issue 约定的召回、幻觉、好页、
`8 GiB` 内存和无显著耗时退化要求；人工正文内容不再是测试源码中的固定关键词。

**仍有限制**：全局白边、全局降分辨率、server detector、水平投影切行和 DBNet 直出都已
证伪为回归、超内存或无法恢复画布外像素。局部多视图实验能继续找回边缘文字且不回归好页，
但当前仍含人工/oracle ROI 选择，未进入生产默认。自动 A/B 目前也只比较 OCR 文字证据，尚未覆盖图片块、
layout 标签和块级阅读顺序；总字符量不能证明正文语义覆盖，精确重复门禁也不识别轻微变体；候选独占
补边时左右 edge 指标不可跨坐标系比较。完整数据见
[issue #40 内容级调优实测报告](issue-40-cpu-structure-report.md)。

## PaddleOCR-VL server 模式：`max_completion_tokens is too large: 4096`（2026-07-15，已修）

**现象**：12GB 卡（gpu_balanced，如 RTX 4070 SUPER）跑 VL OCR，任务失败：
`Exception from the 'vlm' worker: Error code: 400 - 'max_tokens' or 'max_completion_tokens'
is too large: 4096. This model's maximum context length is 4096 tokens and your request has
14 input tokens (4096 > 4096 - 14)`。

**根因**：vLLM 强制 `num_prompt_tokens + max_tokens <= max_model_len`。而
- 服务端：`resources/ppocr_vl_backend_lowmem.yaml` 把 `max_model_len` 钉死 **4096**（gpu_balanced
  经 `--backend_config` 启 genai_server 用它）；
- 客户端：PaddleOCR-VL 识别端把每个版面块的生成上限 `max_new_tokens` **写死 4096**
  （`paddlex/inference/pipelines/paddleocr_vl/pipeline.py` `vlm_kwargs["max_new_tokens"]=4096`，
  经 `max_completion_tokens` 发给 vLLM，**不随服务端调整**）。
- 二者相等 → 输出请求占满整个上下文，任何输入（哪怕 14 token）都溢出。**server 模式这条链路
  等于从没能工作过**（潜伏 bug，之前只测过 VL 本地/CPU 模式与 gpu_server 无 yaml 分支）。

**解决**：把 lowmem yaml 的 `max_model_len` 抬到 **8192**（并同步 `hardware_profile.py` 的
gpu_balanced 配置字段与相关测试）。8192 − 4096(写死输出) = 4096 ≥ 2048(单块图像输入上界
`1605632/(28*28)`)，留 2048 余量；0.9B 模型 8192 上下文在 12GB 卡上 VRAM 无压力。**不改客户端**
（其 4096 是库内写死、构造器不暴露），只抬服务端上下文即可满足不变式。

**不变式（防回潮）**：VL server 的 `max_model_len` 必须 `> 4096 + 单块图像输入(~2048) = 6144`；
配置里 `max_tokens` 必须严格 `< max_model_len` 留输入余量。测试
`tests/ocr/test_hardware_profile.py` 已加 `assert cfg.max_tokens < cfg.max_model_len` 守此不变式。

**避坑**：gpu_server（≥24GB）分支 `paddle_server_backend_config=""` 不传 yaml，vLLM 用模型原生
上下文（远大于 4096），故不受此 bug 影响；只有走 lowmem yaml 的 gpu_balanced 会命中。**生效需重启
后端**（genai_server 子进程启动时读一次 yaml）。

## 中国大陆网络：conda/pip 官方源超时装不上依赖（2026-07-14，已提供脚本）

**现象**：大陆网络跑 `setup_backend.sh` / `setup_paddle_ocr.sh` 时，`conda create` 卡在
`repo.anaconda.com` 拉 repodata：`ReadTimeoutError` 反复重试后 `CondaHTTPError: HTTP 000
CONNECTION FAILED`；随后 `pip install` 走 `pypi.org` 也极慢。

**根因**：默认 conda channel（`defaults` → repo.anaconda.com）与默认 PyPI（pypi.org）在大陆
被限速/不可达，与代码无关，是网络问题。

**解决**：用 `scripts/setup_cn.sh` 走国内镜像（默认清华，可 `--mirror=ustc`）：
- conda：生成**临时 condarc**（`CONDARC` 环境变量指向它），`default_channels` 重定向到
  `mirrors.tuna.tsinghua.edu.cn/anaconda`——同时绕开 `repo.anaconda.com` 与 anaconda ToS。
- pip：`export PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`，子进程 pip（含 paddleocr
  内部 `install_genai_server_deps` 的 pip 调用）全部继承。
- HuggingFace：`export HF_ENDPOINT=https://hf-mirror.com`。
- **零全局污染**：不改用户 `~/.condarc` 与 `pip.conf`，全部进程内生效、退出即清理。
- **连通性自检**：启动即 curl 探测所选镜像，`http_code=000`（连不上/超时）立即 fail-fast 提示换源，
  不埋雷拖到 `conda create` 才崩。

**避坑**：① 别在脚本里写用户全局 `~/.condarc`（会覆盖用户既有精心配置，不可逆）——用 `CONDARC`
临时文件替代。② `paddlepaddle` 走百度官方源 `paddlepaddle.org.cn/packages/stable/{cpu,cu126}`，
本身国内可达，不要塞进 PyPI 镜像。③ 甜点档 OCR 模型走百度 BOS，国内可达，无需额外镜像。

## #30 low 批次中按比例保留的事项（2026-07-13 评估）

清理 #30（24 条 low 汇总）时，绝大多数已修复；下列 5 条经权衡后**记录接受 / 延后**
（非漏修）——单用户自部署威胁模型下价值低、或修复属特性级改动、或有误伤合法用例的风险。
提前暴露决策，避免日后当成「已覆盖」误判：

- **服务器 stage 临时目录无 TTL / 删除端点（U7，routes.py `stage_server_source`）**：
  产物是**符号链接目录**（占用极小，真实文件不复制），docstring 已明示「调用方自行
  管理生命周期」，靠 `/tmp` 老化回收。新增回收循环会触碰 startup/shutdown 顺序（并发
  规范敏感），收益不抵风险 → 延后到有真实磁盘压力时再做。
- **POST /tasks 无幂等键（U10）**：前端已 `disabled={isProcessing}` 防双击；跨请求
  幂等键属特性级设计（需请求指纹 / 去重存储）→ 延后到独立特性 issue。
- **下载 zip 全量进内存无流式（U11）**：受上传大小上限约束（图片 50MB / 文档 200MB），
  单用户场景内存可控；流式化（SpooledTemporaryFile / FileResponse + 后台清理）属规模化
  优化 → 延后到 SaaS 多租户阶段。
- **上传无显式像素 / 解压比守卫（U13）**：PIL 默认 `MAX_IMAGE_PIXELS`（DecompressionBomb
  守卫）仍生效；显式收紧全局阈值有**误伤合法高 DPI 扫描件**的风险，且解压炸弹在单用户
  威胁模型下是自伤 → 保留 PIL 默认，不加全局硬界。
- **Bearer token 以 `?token=` 明文入 URL（U16，auth.ts `appendTokenToUrl`）**：
  `<img>` / 下载 / WS 无法设 Header 是既有取舍；服务端访问日志已由 `log_redaction.py`
  脱敏 `?token=`。浏览器历史 / 中间代理仍可见——彻底解决需短时签名 URL / Cookie 方案
  （特性级）→ 延后。**部署提示：token 持有者可信是本项目威胁模型前提。**

## 编辑器数学公式占位替换污染代码块（#22，已修复 2026-07-13）

现象：
- 文档含成对 `$` 的 shell/awk 代码块（`if [ "$a" = "$b" ]`、`echo $HOME$USER`）进入文档模式
  WYSIWYG 编辑器后，代码内 `$...$` 被替换成 `<span data-math-inline data-latex="...">`。
- 该 span 在代码块内是字面文本，保存（turndown 回写）后原样写进代码块，且 PUT 覆盖后端原
  markdown——用户只改别处一字保存即固化污染，**不可逆**。

根因：
- `frontend/src/features/task/markdownRoundtrip.ts` 的 `mathToPlaceholders` 在 `marked.parse` 前对
  **整份 markdown** 裸 `replaceAll` 抽公式，不排除围栏/行内代码区。
- 与 `markdown.ts / escapeNonHtmlTags`（#27 预览侧标签转义未跳代码块）同类问题。

处理策略：
- 新增 `frontend/src/features/task/protectedRegions.ts` 的 `transformOutsideCode`：按"代码区（围栏
  ```...``` + 行内 `...`）vs 非代码"切分，只对非代码片段做变换，代码区逐字节保留。
- `mathToPlaceholders`（#22）与 `escapeNonHtmlTags`（#27）都改走它，单份代码区切分正则，避免漂移。
- 注意保护范围差异：转义场景把公式区也算保护（LaTeX 的 `<`/`>` 不转义），占位场景要变换公式，故
  工具只切"代码 vs 非代码"，公式差异各自在非代码片段里处理。
- 回归：`tests/features/task/mathRoundtrip.test.ts` 的"代码块保护（#22）" + `protectedRegions.test.ts`。

## LLM 短段截断无法二分

现象：
- 日志出现 `段 N 截断但无法继续二分（input=... 字符）→ 回退原文`。
- 常见于 1KB 左右的小段：输出被模型自报 `finish_reason=length`，或被行数比例启发式判定为疑似截断，但段落继续二分后子段会低于安全下限。

处理策略：
- 长段仍优先递归二分精修，避免单次响应 token 上限导致尾部丢失。
- 短段无法二分时，先带 `retry_hint` 对同一输入重试一次，明确要求完整保留输入内容。
- 重试仍截断或调用失败时回退原文，并保留 `truncated=True` 与质量报告，避免截断输出进入最终文档。

## CodeLLMRefiner 整文件输出截断

现象：
- 代码模式日志出现 `CodeLLMRefiner 输出被 token 上限截断（finish_reason=length, raw_len=0...）`。
- 即使显式调大 `max_tokens`，provider 也可能因为上下文/输出预算直接返回空内容并标记 `length`。
- 整个 `SourceFile` 回退原文会导致大块代码完全没有获得字符级 LLM 修复。

处理策略：
- `refine` 模式不要整文件硬顶 token；按行和字符数切成小块，每块独立调用 LLM。
- 每个 chunk 仍强制行数守恒；单个 chunk 截断、JSON 解析失败或行数变化时，只回退该 chunk，后续 chunk 继续处理。
- 汇总时拼回全部 chunk，并保留 `code.refine.chunked=N`、`code.refine.chunk_truncated=i` 等 flags 供质量报告和前端审查。
- `rewrite` 模式允许重排行，不做自动切块；需要依赖诊断窗口或人工小范围修复。

## LLM 误把重叠拍照页整页删除

现象：
- 产物中出现 `<!-- 本页内容与上一页完全重复，已去除 -->`。
- 原图只是拍照重叠：后一页与前一页有相同图表或段落，但仍包含新增列表项、后续段落或独立图片引用。

典型现场：
- `page07966.JPG` 与 `page07967.JPG` 都包含 SHL 结构图的一部分，但 `page07966.JPG` 仍有“概述”页下半部分与第 1/2 条内容，`page07967.JPG` 继续到第 3/4 条和后续段落；二者不是整页重复。

处理策略：
- prompt 明确 `![](images/0.jpg)` 与 HTML `<img src="...">` 图片占位符都必须保留。
- 禁止 LLM 用“本页内容与上一页完全重复，已去除”这类解释性注释替代页面内容。
- Pipeline 段级精修后检测此类注释，带 `retry_hint` 重试一次；重试仍出现或调用失败时回退原段并标记 `truncated=True`，避免坏结果写入 LLM 缓存。

## 代码模式不应耦合具体 OCR 引擎

现象：
- `code.enable=true` 时，如果 API 或全局配置强制改写 PaddleOCR 专用参数，会破坏“前端可任意选择 OCR 引擎”的设计。
- 如果所选 OCR 引擎未填充 `PageOCR.text_lines`，代码模式可能静默跳过全部页面，最终生成空的代码产物。
- 前端若只提交 `code.enable=true` 而没有为 PaddleOCR 显式提交 `paddle_pipeline="basic"`，
  后端会沿用默认 `vl` pipeline；PaddleOCR-VL 输出 markdown / layout 块，不输出
  `text_lines`，最终报“当前任务未获得任何行级 OCR 输出”。

处理策略：
- 代码模式只依赖 `PageOCR.text_lines` 这个 OCR 抽象产物，不在 API 或配置层强制切换 provider 或 provider 专用 pipeline。
- OCR 引擎可以自由实现行级输出；未实现时，代码模式应明确报错，提示当前引擎缺少行级 bbox 能力。
- retry/resume 必须保留 `CodeRestoreConfig`；历史任务若因旧 bug 丢失 code 快照，可从 `files-index.json` 或 `files/` 代码模式产物做最小兼容推断。
- 前端默认 PaddleOCR + 代码模式时，应把用户意图翻译成显式请求级 OCR 覆盖：
  `ocr.model="paddle-ocr/ppocr-v4"` + `ocr.paddle_pipeline="basic"`；API schema 必须接收该字段，
  否则 Pydantic 会丢掉前端意图。

## 代码模式质量不能只看归并文件数量

现象：
- 一批 IDE 代码照片最终可能只归并出少量源文件，看起来像“过度归并”。
- 如果真实项目里存在接近 3000 行的大文件，多页、多图合并到同一源文件是合理结果。
- 反过来，即使文件数量看似合理，也可能存在路径 OCR 污染、UI 噪声混入、跨栏错归或 LLM 截断。

处理策略：
- `merged_pages` 只能作为规模信息或风险信号，不能单独作为失败条件。
- 分组质量应结合路径候选置信度、行号区间连续性、column 来源、gap 折叠、语法/编译诊断和 UI 噪声命中判断。
- 大文件允许合并很多页，但每个 column segment 应保留来源页、行号范围、路径候选和 flags，供质量报告和前端 review 审计。
- 参考源码匹配只能作为可选增强，不应把代码模式绑定到 示例、C/C++ 或任何固定项目结构。

## 代码语法诊断不能只停在首个错误

现象：
- `ast.parse`、`node --check`、`gcc/g++ -fsyntax-only` 等解析/编译工具遇到严重语法错误时，可能只返回第一处错误。
- `#include` 缺失头文件属于依赖错误，但会阻挡 C/C++ 编译器继续暴露后续 OCR 造成的真实语法错误。
- 某些 OCR 噪声（例如代码表达式里的 `二`、孤立 `王`、全角括号/逗号）不一定能被编译器走到；如果前面有依赖或语义错误，纯编译器诊断会漏标。
- 代码模式前端依赖 `diagnostic.items` 渲染红色波浪线；如果后端只产出第一条 item，后续独立 OCR 语法错误不会被标注。

处理策略：
- 诊断器第一次发现语法错误后，只在临时副本中屏蔽已定位的语法错误行，重新运行同一解析器/工具，继续收集后续独立语法错误。
- 对缺失 include 这类 dependency，不能只按行屏蔽；应从编译器错误中提取缺失头文件路径，在临时 include root 里生成 stub header，并把该 root 追加到编译器 `-I` 后继续复诊断。
- 对 C/C++、Python、JS/TS、Go、Rust 等代码文本额外做轻量词法扫描，忽略注释和字符串，标出代码区中的 CJK / 全角字符 OCR 噪声，避免被编译器短路吞掉。
- Python 复诊断屏蔽疑似复合语句头时，同时清空其缩进 suite，避免残留缩进错误再次阻塞后续顶层错误。
- 复诊断不得修改用户文件；最多迭代有限次数，无法恢复时保留已收集的诊断。
- 前端继续以 `diagnostic.items` 为唯一行级标注源，多条 syntax item 应分别渲染红色波浪线和 tooltip；编辑态实时诊断结果可被用户按条接受/隐藏。

## 多子文档预览源图过滤导致滚动同步失效

现象：
- 文档边界检测把同一输入目录拆成多个子文档后，部分子文档左侧源图列表为空或不含当前文档页，右侧 Markdown 滚动无法同步到源图。
- 根因是前端把 `doc_dir` 同时当成输出目录和输入源图目录前缀；边界拆分产生的 `doc_dir` 是输出标题目录，不一定存在于 `/source-images` 返回的相对路径中。

处理策略：
- 优先从当前子文档 Markdown 的 `<!-- page: ... -->` 标记提取页集合，用页文件名匹配源图。
- `doc_dir` 只作为输入目录前缀线索；当 `doc_dir` 形如 `输入子目录/输出标题` 时，逐级剥掉尾部标题目录后再匹配。
- 没有 page marker 时才退回旧的 `doc_dir/` 前缀过滤，保持输入子目录拆分场景兼容。

## Renderer 图片引用正则不支持中文/Unicode 文件名（PPT 模式 S4 暴露）

现象：
- `output/renderer.py::_rewrite_and_copy_images` 的 markdown / HTML 图片正则原用 `[A-Za-z0-9_.]+` 匹配 `{stem}_OCR` 的 stem，只覆盖 ASCII 文件名。
- 输入照片文件名含中文（如 `微信图片_20260428...`）时 stem 含中文字符，正则不匹配 → 图片引用既不重写也不复制，`document.md` 的 `<img src>` 仍指向不存在的相对路径，`images/` 为空。
- 文档模式因测试数据多为 ASCII 文件名未暴露；PPT 模式 S4 用真实中文文件名照片时显现。

处理策略：
- stem 字符类从 `[A-Za-z0-9_.]+` 放宽为排除路径分隔/定界符：markdown 用 `[^/)]+`（排除 `/` `)`），HTML 用 `[^/]+`（排除 `/`），靠后续 `_OCR/images/` 与 `)` / `"` 锚定回溯，兼容任意 Unicode 文件名。
- 图片引用加 OCR 目录前缀的逻辑抽到 `processing/dedup.py::rewrite_image_refs_to_ocr_dir`（module 级 public），文档模式与 PPT 模式共用，避免规则分叉。
- 回归：tests/output + tests/pipeline 全通过；真实 3 页中文文件名照片 → `document.md` + 5 张 `{中文stem}_N.jpg` 正确复制。

## 统一 LLM 精修开关不能连带关掉 PII 实体检测

现象：
- 引入统一 `LLMConfig.enable_refine` 后，把开关拦截点放进 `_get_refiner`（`enable_refine=False` → 返回 None），会同时关掉**非精修**用途的 LLM 客户端——`_delayed_pii_detect`（文档模式人名/机构名检测）与 `_redact_code_headers`（代码头脱敏）都经 `_get_refiner` 取 refiner。
- 后果：用户“关精修 + 开脱敏”时，正则只兜手机/邮箱/身份证/银行卡，人名/机构名检测被精修开关连带关掉，泄漏到云端 LLM 与输出。属隐私回归（max-effort review 第二轮 #1）。

处理策略：
- 区分“精修策略”与“LLM 客户端能力”：`_get_refiner(llm, *, for_refine=True)`。精修调用点用默认 `True`（受 `enable_refine` 约束）；PII 等非精修用途显式传 `for_refine=False`（只看 `model` 是否配置，不看 `enable_refine`）。
- `initialize` 预建 `self._refiner` 不再以 `enable_refine` 为前置条件——它是客户端能力，关精修也要可用。
- 代码模式 `base_refiner` 用 `for_refine=False` 取（供 PII 头脱敏），字符级精修 / pre-refine 诊断两段另按 `enable_refine` 各自 gate。
- 通则：凡新增“统一开关”集中拦截某个多用途方法时，先盘点该方法的全部调用点用途，避免把无关功能一并关停。

## PPT 按页精修的 prompt / 角点 / 退化四边形（review 第二轮其余三项）

现象与对策详见 `ppt-mode.md` §15「max-effort code-review 第二轮修复」。要点：
- PPT 每页独立 → 用 `SLIDE_REFINE_SYSTEM_PROMPT`（**不跨页去重**，否则误删合理重复的标题/页脚），缓存走独立 `slide` 命名空间（按 slide prompt 指纹，不与文档分段缓存串味）。
- `_order_corners` 改“按 y 排序分上下、组内按 x 分左右”（取代极角 + x+y 锚点）：旋转/强倾斜下标号仍正确，回归断言标号正确而非仅 4 角互异。
- `rectify` 退化 sliver（任一边 < `_MIN_RECTIFIED_SIDE_PX=16`）回退整张原图，不产 1×N 竹签图喂坏 OCR。

已清理（2026-06-04，原暂缓 5 项全做）：
- 关精修时改报 `progress.pptPagePlain`「处理第 X 页」（refining 分支控制），不再误报「精修第 X 页」。
- 删除从不发射的死 i18n 键 `progress.pptDone`（三语）。
- `_ocr_config_for_code_mode` / `_ocr_config_for_ppt_mode` 合一为参数化 `_ocr_config_force_pipeline(ocr, default_ocr, pipeline_name)`，两薄封装分别传 basic / vl。
- 新增 `TaskManager._retry_ppt_config`（对称 `_retry_code_config`）：retry/resume 时 `task.ppt` 为空则用 `output_dir/.rectified/` 推断回 PPT 模式，不再静默退回文档模式。
- `_ppt_pipeline` 段级缓存 `enabled=enable_cache and (refiner is not None)`：关精修时禁用缓存、不再建空 `.llm_cache/` 目录。

## Vite 代理报错刷屏 + 后端后起前端卡死需重启（review 第三轮，用户报）

现象：后端未就绪时先启动前端 → Vite 终端刷一串 `[vite] http proxy error ... ECONNREFUSED`，且界面长期不可用、必须重启前端才能开始新任务。

根因：
- Vite 8 对 HTTP 代理错误**无条件**打日志（`node.js` proxyMiddleware；自定义 `server.proxy.configure` 的 error 处理器改不掉，且 Vite 已自行返回 502，浏览器侧拿到的是 502 而非 "Failed to fetch"）——所以改 `vite.config.ts` 无法静音该日志。
- 前端 `listGpus` / `getOcrStatus`（`TaskForm`）与 `listTasks`（`SidebarTaskList`）三处挂载请求只打一次、失败 `catch {}` 静默放弃，后端随后就绪也不再拉取 → 必须重启前端。

处理策略：
- 新增 `frontend/src/lib/retry.ts::retryUntilSuccess(task, delaysMs)`：退避重试（默认 1/2/4/8s 末值循环）直到任务成功（不抛异常）即停，effect 卸载时取消挂起重试。
- 三处挂载 effect 改走它（`fetchTasks` 返回 bool 供重试判定）→ 后端就绪后界面自动恢复、无需重启；代理报错从「瞬间一串 + 永久死」变「少量间隔重试 + 就绪即停」。
- 注意：Vite 代理日志本身无法在 `vite.config.ts` 静音，只能靠降低请求频率缓解。

## 实体（人名/机构名）脱敏未覆盖主精修与输出（全链路，已闭环 2026-06-04）

现象（max-effort review #1 复核更正）：开 `redact_person_name`/`redact_org_name` 时，结构化 PII（手机/邮箱/身份证/银行卡）由 producer 正则在入云端前对全模式（含 PPT）脱敏；但 LLM 实体（人名/机构名）词表 `_delayed_pii_detect` 只用于文档模式 gap-fill 重 OCR 片段——**主分段精修 / PPT 按页精修 / 最终输出都未用它**，人名/机构名原样进云端 + 留输出。非 PPT 独有、非某次 diff 引入，属全链路既有缺口。

处理（**已实现 2026-06-04，设计与落地见 `backend/privacy.md §9`**）：检测沿用所配置 refiner（积累 N 页后建一次 lexicon），lexicon 应用到 doc 主分段精修入参 + PPT 每页精修入参 + 最终输出兜底（早窗口靠输出兜底覆盖），保持文档流式。约束：LLM 实体检测本身要把文本送 LLM，检测调用仍上云一次——要名字完全不出本机需配 local provider。回归：`tests/pipeline/test_entity_redaction.py`（6 用例）。

## block_cloud_on_detect_failure 失效，检测失败仍外发实体（#10，已修复 2026-06-04）

现象：
- `PIIConfig.block_cloud_on_detect_failure`（默认 True，语义"实体检测失败就不外发"）全 backend 零读取、声明即死代码。
- LLM 实体检测抛错时 `_detect_entities` 仅 log 并返回 `entity_lexicon=None`，下游照常把含真实人名/机构名的整段送云端精修 → 隐私 fail-closed 承诺从未兑现。

根因：`entity_lexicon is None` 一个信号混淆了三种情形（未开脱敏 / 早窗口未检测 / 检测失败），下游无法区分"失败"并据此阻断。

处理策略：
- 新增 `Pipeline._should_block_cloud(lexicon, pii_cfg)`：仅"开 PII + 要求人名/机构名脱敏 + 检测返回 None（失败）+ flag 为真"时返回 True；检测成功（含查无实体的空词表）/未开脱敏/早窗口均不误判。
- 文档模式 `_stream_process`、PPT 模式 `_ppt_pipeline` 的检测点命中失败即置 `refiner=None`（后续段/页退原文）；`_finalize_single_doc` 加 keyword-only `block_cloud`，为真时跳过 gap fill 与 final refine 两处云端调用。
- 注意：实体检测调用本身仍要把文本送 LLM；本修复阻断的是检测失败后的"后续精修外发"。回归：`test_entity_redaction.py` 的 `_should_block_cloud` 四分支 + PPT fail-closed 阻断/flag 关不阻断。

## OCR 生产者任务在中断时不被取消（#8，已修复 2026-06-04）

现象：
- `_stream_pipeline` 旧 `finally: await ocr_task` 前缺 `ocr_task.cancel()`，`page_queue` 又是无界队列。
- 消费者提前退出（用户取消 / shutdown / 内部异常）后，生产者仍持 `gpu_lock` 把剩余图全 OCR 完才结束 → `manager.shutdown()` 阻塞数分钟、取消形同失效、GPU 空转；CancelledError 在途时还可能就地再抛而遗弃仍在跑的生产者。

处理策略：
- `try` 改 `try/except/finally`：`except BaseException` 先 `ocr_task.cancel()` 再 `suppress(CancelledError, Exception)` await，吞清理异常、保留消费者原异常 `raise`。
- 成功路径保留 try 外 `await ocr_task`：生产者已在自身 finally `put(None)` 收尾，这里 await 让其真实异常（如某页 OCR 失败）浮现为任务失败，而非静默截断文档。
- 回归：`tests/pipeline/test_producer_cancel.py`（消费者抛错 → 生产者被取消、未跑完所有图、原异常上抛）。

## 熔断器半开探测被取消时永久卡死（#9，已修复 2026-06-04）

现象：
- `_call_llm` 用 `except Exception` 捕获，`CancelledError`（BaseException）不被捕获。
- HALF_OPEN 探测调用被取消（用户取消任务 / shutdown / wait_for 超时）时 `on_success`/`on_failure` 都不执行，`before_call` 设的 `_probe_in_flight` 永久泄漏 → 该 `(model, api_base)` 全局单例熔断器此后每次调用 fail-fast，整进程段级精修退化为原文直到重启。

处理策略：
- 新增 `LLMCircuitBreaker.on_probe_aborted`：清除 `_probe_in_flight`（不计成功/失败、不触发退避），状态不变，下次调用可重新探测。
- `_call_llm` 把 rate_limit 获取 + api_call 整段包进 `try`，新增 `except asyncio.CancelledError` 调用 `on_probe_aborted` 后原样上抛，覆盖 `before_call` 之后到 `on_success/on_failure` 之间的全部取消窗口。
- 回归：`tests/llm/test_circuit_breaker.py` 的 `TestProbeCancellation`（取消后可重探/恢复 CLOSED；并以"不清除即第二次 before_call fail-fast"佐证修复必要）。

## 历史任务还原被单条损坏行中断（#14，已修复 2026-06-04）

现象：
- `load_persisted_tasks` 的 `try/except` 只裹 `get_results`；`TaskStatus(row.status)`、`get_task`（内部 `LLMConfig.model_validate_json`）、`datetime.fromisoformat(row.created_at)` 全裸奔。
- 一条旧版/损坏行（status 不在枚举、config JSON 损坏、时间格式异常）抛 `ValueError` 冒出分页 `while` → 该行之后的所有任务重启后从 UI 静默消失。

处理策略：
- 把单条 row 的解析（`get_task` → `Task(...)`）整体包进 `try/except`，失败 `logger.exception` + `continue` 跳过坏行，不中断整个分页加载。
- 回归：`tests/pipeline/test_task_manager.py::TestLoadPersistedResilience`（坏行 `created_at` 更新 → DESC 先处理；断言好行仍装回、坏行被跳过）。

## 结果落库非原子，崩溃留下"完成但零结果"（#15，已修复 2026-06-04）

现象：
- `_persist_results` 先 `update_status('completed')`（commit）再 `insert_results`（commit），两次独立事务。
- 两 commit 之间进程被杀 → `tasks` 行已是终态、`task_results` 为空；`_recover_interrupted` 只修 pending/processing，无法补救 → 永久"完成但无结果可下载"。

处理策略：
- `database` 新增 `complete_task_with_results`：单事务内 UPDATE 状态 + 批量 INSERT 结果，一次 commit（崩溃落在 commit 前 → 状态仍是 processing，可被 recover 修复）。
- `_persist_results` 改走该原子方法；抽 `_normalize_results` 供 `insert_results` 与新方法复用。
- 注意：单连接 aiosqlite 下并发写仍可能互相提交（更深的隔离问题，不在本条范围）。回归：`tests/persistence/test_database.py`（原子写 / 空结果各 1）。

## 代码模式不尊重 block_cloud_on_detect_failure（#25 = #10 残留，已修复 2026-06-04）

现象：
- #10 只让文档 / PPT 模式 fail-closed；自查发现**代码模式**仍漏。
- `_redact_code_headers` 实体检测失败时只 log、退化成"仅 regex + 自定义词"（header 人名/机构名未脱），且**不向上游返回失败信号**；随后 `_code_pipeline` 把 `src.merged_text` 经 `code_refine` / `code_repair` / `code_audit` 送云端，无 fail-closed 闸门 → 开 PII + 检测失败 + flag 真时仍外发含真实姓名的代码头。

处理策略：
- `_redact_code_headers` 改返回 `block_cloud: bool`（实体检测**已尝试且失败** + `block_cloud_on_detect_failure` 为真）。
- `_code_pipeline` 在 `refine_on` 闸门加 `and not pii_block_cloud`，跳过整段 refine / repair / audit 云端循环（退化为不精修的本地输出）。
- 回归：`tests/pipeline/test_code_pii_header.py::TestRedactCodeHeadersFailClosed`（检测抛错→True / flag 关→False / 检测成功→False / 无 refiner→False）。

## shutdown 全量清理擦掉已持久化任务源图（#11，已修复 2026-06-04）

现象：
- `cleanup_all_sessions`（app shutdown 调用）无条件 `shutil.rmtree` 每个 upload_dir，无引用跳过；而 TTL 路径 `cleanup_expired_sessions` 专门跳过被任务引用的目录。
- 完成任务的 `image_dir` 指向某 upload_dir → 优雅重启时被删 → 重启后 resume/retry 对空目录跑、源图预览 404（重新引入 2026-04-23 修过的"烂图 bug"）。

处理策略：
- `cleanup_all_sessions(referenced=None)` 加可选引用集合，命中的 upload_dir 跳过不删；`None` 时清全部（旧行为，测试用）。
- `app.py` shutdown 传 `await manager.collect_referenced_image_dirs()`（含内存 + DB 全部终态任务的 image_dir）。
- 回归：`tests/api/test_upload.py::TestCleanup::test_cleanup_all_skips_referenced_dir`。

## 终结进度帧丢失致 WS 客户端永久阻塞（#16，已修复 2026-06-04）

现象：
- `publish_progress` 仅当此刻有订阅者才广播；终结帧（completed/failed）只发一次、不缓存；`subscribe_progress` 建空 `Queue(maxsize=1)`、不回灌当前状态。
- 客户端若在终结帧 publish 之后才订阅（小/缓存任务在 WS 连上前就完成）→ `await q.get()` 再无后续 publish，永久阻塞（WS 循环的状态重检在 `q.get()` 之后救不了）。

处理策略：
- `subscribe_progress` 订阅时若 `task.progress` 非空，立即 `put_nowait` 回灌一帧，让晚到订阅者立刻拿到最新状态（含终态）并据此退出。
- 回归：`tests/pipeline/test_task_manager.py::TestProgressPubSub::test_subscribe_seeds_current_progress_after_terminal`。

## DeepSeek init 进度并发读同一 stderr 致失效（#18，已修复 2026-06-04）

现象：
- 基类 `_start_worker_process` 起 stderr drain 读 `process.stderr`；DeepSeek `_send_init_command` 又起协程 `_stream_stderr_progress` 读同一 `StreamReader`。
- `StreamReader` 不允许并发 `readline()` → RuntimeError，init 进度（vLLM 加载 30-120s）静默失效；若调度反转 drain 死亡 → stderr pipe 写满、worker 阻塞挂死。

处理策略：
- 单一读者：`_drain_stream_to_logger` 加可选逐行 `on_line` 回调，`_start_worker_process` 传 `self._dispatch_stderr_line`（转当前 `_stderr_line_hook`）。
- `_send_init_command` 不再起第二个读者，装一个解析进度的逐行 hook、init 结束（成功/异常/取消）即在 finally 摘除；删死代码 `_stream_stderr_progress`。
- 回归：`tests/ocr/test_worker_transmission.py::test_drain_routes_each_line_to_on_line`。

## DeepSeek 批量 OCR 静默丢页致下游索引错位（#19，已修复 2026-06-04）

现象：
- `_send_ocr_batch_all` 按 `enumerate(items_raw)` 建 results，worker 返回项数 < 请求 chunk 时缺失页被悄悄省略；`ocr_batch` 末尾 `[results[p] for p in image_paths if p in results]` 又把缺页静默丢掉。
- 结果：返回的 PageOCR 页列比输入短，下游页索引/去重整体错位。

处理策略：
- `_send_ocr_batch_all` 加 `len(results)==len(chunk)` 硬校验，缺页抛 RuntimeError（含缺失页名）。
- `ocr_batch` 末尾改为"缺页即抛"的兜底防线，不再 `if p in results` 静默过滤。
- 回归：`tests/ocr/test_worker_transmission.py::test_batch_raises_on_missing_pages`。

## resync 复用 OCR 超时（#17，重判为非 bug / wontfix 已关闭 2026-06-04）

现象（原审）：某页 OCR 被取消后 `_pending_resync` 置位，下次 `ocr()` 在 `_resync_if_needed` 用 `_get_timeout()`（300s/600s）drain 残留，worker 假死时下一页冻结数分钟。

重判（2026-06-04）：`_pending_resync` 仅在"命令已发、worker 正在处理该 OCR"被取消时置位，残留响应会在 worker 完成那次 OCR 时到达。原建议的"短超时即 restart"会**过早重启正在干活的 worker**、丢弃热进程，是错的。当前"用 OCR 超时 drain、超时才 restart"是可辩护的权衡（复用热 worker vs restart reload 成本）。

处理策略：倾向 wontfix；若要改，只加一个可配置的中等 resync 超时（默认不变），不强制短超时。已在 GitHub issue #17 记录重判；用户采纳 wontfix，issue 已关闭（not planned）。

## LLM 实体输出未消毒即全局替换致整篇打碎（#13，已修复 2026-06-04）

现象：
- 检测侧 `cloud.py::detect_pii_entities` 用 `list(data.get("person_names", []))`：LLM 偶发把字段写成裸字符串 `"Alice"`，`list("Alice")` → `['A','l','i','c','e']`。
- 替换侧 `redactor.py::_replace_entities` 仅 `if not name: continue`，无最小长度/纯标点校验，对每名全局 `str.replace`。
- 后果：文档里每个 a/l/i/c/e 被替成占位符；或 LLM 幻觉单字"的"/"人"被全篇替换 → 整篇打碎，且发往云端并作为最终输出，不可逆。

处理策略：
- 检测侧新增 `_coerce_str_list`：非 list 一律丢弃（裸字符串视为字段缺失），list 内仅留去空格后非空 `str`；顶层非 dict 抛 `RuntimeError`（fail-closed，交由调用方决定是否阻断云端）。
- 替换侧 `_is_safe_entity`：长度 ≥2 且含至少一个 alnum 字符（`str.isalnum()` 对中文返回 True，借此排除纯标点）；异常高频(>50)/超长(>64)实体记 WARNING 仍执行。
- 回归：`tests/llm/test_cloud_truncation.py::TestCoerceStrList` + `TestDetectPiiEntitiesJsonParse`（裸串/混类型/顶层数组）；`tests/privacy/test_redactor.py::TestIsSafeEntity` + `TestEntityReplaceSafety`。

## heading 去重子序列总和误删同名异容节（#20，已修复 2026-06-04）

现象：
- `_should_merge` 的 `truncated_prefix` 路径：`match_size = sum(b.size for b in m2.get_matching_blocks())` 把离散匹配块求和，是有序子序列长度而非连续子串。
- 两个同标题节（如 `## 参数`）内容确实不同，但短节字符作为有序子序列散落长节里（短文本+共享词时极易达 90%）→ `asymm ≥ 0.9` → 短节被静默删除（reason 误标 `truncated_prefix`）。属"去重删了非重复项"。

当时处理策略：
- 保留 0.9 子序列阈值，追加连续性闸门 `contiguous_anchor_ratio=0.5`：用 `find_longest_match().size / len(short)` 要求存在一段足够长的【连续】匹配块作截断锚。
- 实测：真截断（短=长前缀+少量 OCR 噪声尾）连续块占比 0.727；散点子序列仅 0.083；0.5 闸门两侧裕度充足。
- 2026-12-01 又复现了该阈值漏掉否定词、空章节桥接等问题，当前改为逐字一致或完整前缀
  才合并，带 OCR 差异的候选保留；回归见本台账的“屏摄导航进入正文与长片段循环”。

## 取消 vs 完成竞态致任务终态错乱（#12，已修复 2026-06-04）

现象：
- `cancel_task` 检查 `status ∈ {PENDING, PROCESSING}` 后于锁内直接写 FAILED；`run_task` 成功路径写 COMPLETED。两路独立无守卫地覆盖终态。
- `asyncio.Lock` 空闲 acquire 走不挂起快路径，`bg.cancel()` 的 CancelledError 不在此投递；`process_tree` 刚返回与 `cancel_task` 并发 → "已取消的任务最终 COMPLETED"或"已完成的任务被标 FAILED"（结果已落库却显示失败）。

处理策略：
- 引入单一真相源 `_finalize(task_id, new_status, *, results, error)`：锁内重检，若已是终态（COMPLETED/FAILED）则放弃返回 False，否则原子应用并返回 True。
- run_task 的成功 / 部分失败 / CancelledError / 未预期异常四路 + cancel_task 全部改走 `_finalize`，先到终态者赢；持久化/广播仅在本次抢到终态时执行。
- cancel_task 在 `_finalize` 返回 False 后重读状态：COMPLETED → 取消失败返回错误；FAILED → 取消已生效返回成功。
- 抽 `_handle_unexpected_failure` 降低 run_task 圈复杂度（C901）。
- 回归：`tests/pipeline/test_task_manager.py::TestFinalizeRace`。

## 代码模式按 OCR 行号排序致误读重排 / 崩溃（#21，已修复 2026-06-04）

现象：
- `code_assembly.py:144` `sorted(line_no_lines, key=lambda ln: int(ln.text.strip()))`：行号 88 被 OCR 读成 8 → 该行排到列顶并以 line_no=8 进 ledger / 合并，制造大段虚假缺号。
- 复核：`NUMERIC_RE=^\d{1,4}$`（两端锚定）已保证行号是纯数字，`int()` 在此路径不会抛 ValueError（issue 的崩溃描述属过度推断）；真正未修的是误读值重排。

处理策略：
- 新增 `_ordered_line_numbers`：① 排序键改 `bbox[1]`（y_top）——照片垂直顺序是物理真相（与 `code_line_ledger._y_monotonic_outliers` 同一前提），误读不重排；② `int()` 包 try/except 防御兜底（日后放宽正则不崩）；③ 单调性修正——读数 ≤ 前一已接受值即误读离群，改 `prev+1` 推断并标 `is_inferred_line_no`。
- `anchor.num_range` 由同批 OCR 读数派生（可能含离群点），仅用作首行无前值时的下界兜底，不作硬边界。
- 回归：`tests/processing/test_code_assembly.py::test_ordered_line_numbers_sorts_by_y_not_misread_value` + `test_ordered_line_numbers_handles_unparsable`。

## 服务端源图预览跟随 symlink 后越界校验致全 404（#22，已修复 2026-06-04）

现象：
- `get_source_image` 用 `(img_dir/filename).resolve()` 跟随软链后再 `is_relative_to(img_dir.resolve())`；但 `_stage_files` 用 `symlink_to` 把服务端源文件软链进 stage 目录、指向外部真实路径。
- 任何"服务器目录"建的任务：`list_source_images` 能列出软链，但 `get_source_image` resolve 到外部路径 → 包含校验 False → `IMAGE_NOT_FOUND`，整个服务端源图预览不可用。

处理策略：
- 不对拼接路径 `resolve()`；改对【未跟随 symlink】的词法拼接路径 `img_dir/filename` 做 `is_relative_to` 越界校验（filename 上游已禁 `..` 与前导 `/`），再用 `is_file()` 跟随软链确认目标存在。
- stage 内软链均由本服务 `_stage_files` 创建、指向用户显式选定且已校验的图片，放行其目标安全。
- 回归：`tests/api/test_source_images.py::TestGetSourceImage::test_serves_symlinked_staged_image`（既有 `..`/绝对路径穿越用例仍 400）。

## 新建任务完成后预览空白，需切历史记录再回来才刷出（已修复 2026-06-05）

现象：
- 新建任务页任务跑完，结果区 `TaskResult` 卡在"暂无可用结果"；进一次历史记录详情再切回新建任务页，预览才正常出现。

根因（前端时序竞态）：
- `TaskResult` 刻意采用"挂载时一次性吃 props"模式（`useState(() => [...initialResults])`），靠 App 的 `key={taskId}` 重挂载来刷新；`taskId` 在结果到达前就已确定、不会变。
- 但 `useTaskRunner` 完成路径顺序是「先 `setStatus("completed")` 再 `await fetchResult`」：状态一翻，App 立即挂载 `TaskResult`，此刻 `allResults` 仍是 `[]` → 组件吃到空数组；随后结果到达，`taskId` 未变不重挂载 → 永远停在空态。
- 切到历史详情会让 `isCreateMode` 翻 false 卸载 `TaskResult`，切回时以已填充的 `allResults` 重挂载 → 误以为"绕一圈能修好"。

处理策略：
- `useTaskRunner` 两条完成路径（轮询 `handlePollResponse` + WS 关闭兜底）统一改为「先 `await fetchResult(tid)` 再 `setStatus("completed")`」，保证状态翻 completed 时 `allResults` 已就绪，`TaskResult` 首挂载即拿到数据。
- 历史详情 `TaskDetail` 走 `useTaskProgress` + 自持 reactive `docResults`（`getTaskResults → setDocResults` 直传），本就不受该竞态影响，无需改动。
- 通用经验：凡"挂载时一次性吃 props + key 重挂载"的展示组件，其数据必须在「门控状态翻终态之前」就位，否则同 key 下的迟到数据永远进不来。

## 文档/PPT 预览左右同步滚动在水合后失效（已修复 2026-06-05）

现象：
- 文档模式、PPT 模式的"原图 ↔ markdown"左右同步滚动不跟随；代码模式同步滚动正常。

根因：
- 文档/PPT 同步滚动靠 markdown 里的 `<!-- page: 文件名 -->` 标记（前端 `injectPageAnchors`
  转成右栏 `[data-page]` 锚点，`useScrollSync` 按它对齐）。
- `Renderer.render` 按设计把磁盘 `document.md` 剥除 marker（下载/交付版），带 marker 的"预览版"
  只通过返回值留在内存（`PipelineResult.markdown`）。
- 任务一旦从 DB **水合**（后端重启 / 看历史任务），`task_manager.load_persisted_tasks` 用
  `_read_text_or_empty(document.md)` 从磁盘**剥除版**重读 markdown → 右栏零锚点 →
  `getCenterPagePosition` 返回 undefined → 同步滚动静默失效。
- 代码模式锚点来自 `files-index.json` 的 `source_page_ranges`（落盘持久化），水合后仍在，
  故只有文档/PPT 中招。证据链：`debug/merged_raw.md`(10) → `reassembled.md`(9) →
  `final_refined.md`(9) → `document.md`(0)，marker 在落盘那步被剥光。

处理策略：
- `Renderer.render` 额外落一份带 marker 的 sidecar `.document.anchored.md`（PPT 经同一 render
  路径自动覆盖）；`document.md` 仍剥除版。
- 水合新增 `_read_hydration_markdown`：优先读 sidecar（带锚点），缺失/空时回退 `document.md`。
- 编辑保存 `update_result_markdown` 同步刷新 sidecar，防"已渲染文档的旧 sidecar 未更新"。
- 下载 zip / assets 接口均不含 sidecar（dot 前缀 + 白名单只放 `document.md`），下载保持干净。
- 老任务（无 sidecar）需重跑生成；或用 `debug/final_refined.md` 经渲染器同款图片重写回填
  sidecar，并以 `strip_page_markers(sidecar)==document.md` 为逐字符等价守卫（不等则跳过重跑）。

## PII 脱敏链路审计：上云端精修前能拦什么（2026-06-06）

结论（"上 LLM 精修前是否脱敏"）：

| 类别 | 检测器 | 上云端精修前去掉？ |
|---|---|---|
| 手机/邮箱/身份证/银行卡 | regex | ✅ producer 逐页 `redact_regex_only`（`pipeline.py:1587`）入队前 |
| **密码/用户名/账号/token** | **regex（本次新增）** | ✅ 同上，走 `redact_structured_pii` step-0 凭据检测器 |
| 自定义敏感词 | 精确匹配 | ✅ 同上，连本地 debug/cache 都不留明文 |
| 人名/机构名 | 本地 NER `PIIGuard.detect_entities`（spaCy，S4 起；原云端 LLM `detect_pii_entities` 已于 S4 删除 2026-06-15） | ⚠️ 部分：**早窗口已修**（词表就绪前不送云端）；S4 起检测改本地 NER（`privacy/ner.py`），名字不出本机，不再有云端检测调用曝光 |

**已修 1（2026-06-06，commit 1e4a68a）**：新增凭据/token regex 检测器（label 锚定 KV +
URL 内联 `user:pass@` + sk-/ghp_/AKIA/JWT 已知格式），补上密码/用户名/账号/token 的空缺。
因在 producer 入队前的正则层执行，上云与落盘前即抹掉。偏向宁多勿漏，技术正文不误伤，
`redact_credential` 默认开可关。

**已修 2（2026-06-06，commit 51f0b38）——早窗口防泄漏**：开 PII 且要求实体脱敏时
（`_entity_redaction_pending`），实体词表就绪前只攒页不送云端精修，就绪后一次性追平
（文档 `_stream_process` 用 `try_extract` 追平；PPT `_ppt_pipeline` 用 pending 缓存 +
`_finish_page` 闭包追平）。代价是词表就绪前的"先攒后发"流式延迟。**附带收益**：分段送云端前
已脱敏 → `reassembled.md` / `final_refined.md` dump 与 `.llm_cache`（按 enable_cache，非
debug-gated）对早窗口段也不再留人名明文。红绿验证：`tests/pipeline/test_pii_early_window.py`。

**已修 3（2026-06-06，commit 21f72cc）——代码模式正文 PII**：`_redact_code_headers`
改名 `_redact_code_pii`，正文也脱敏——header 走 `redact_snippet`（regex + 实体 + 自定义词），
正文走 `redact_regex_only`（结构化 PII + 凭据/token + 自定义词，**不做实体脱敏**以保 import
路径 / namespace / 标识符）。实测硬编码 password/sk-token/URL 凭据/正文邮箱/电话均在送云端
refine/repair/audit 前脱掉，`Zhang_counter` 等 name-like 标识符不动。取舍：凭据 KV 在正文里
可能误伤 `password=<expr>` 右侧（`redact_credential` 可关）。回归：`test_code_pii_header.py`。

**未修遗留（已知，另排期）**：
1. **人名/机构名检测调用曝光（已于 S4 闭环 2026-06-15）**：原云端实体检测（`detect_pii_entities`）
   要把文本给 LLM 才能认（用云端 provider 时即外发一次）；早窗口段精修曝光已修，但检测调用本身仍上云。
   S4 起检测迁到本地 NER（`PIIGuard.detect_entities` → `privacy/ner.py` spaCy），名字不出本机，云端检测
   调用曝光已彻底消除——本条「彻底规避检测曝光需本地 NER」的补法已落地。
2. **代码模式正文里的人名/机构名**：正文只做 regex/凭据/自定义词脱敏，**不做实体脱敏**（实体检测
   会把变量名/namespace 当人名误替换，AGE-50）。故正文注释里的人名/机构名仍可能上云。header 的
   人名/机构名已脱。
3. **磁盘留底（landmine B，剩余）**：检测**输入**性质的 dump —— `debug/merged_raw.md` 与
   `debug/*_cleaned.md`（producer 输出，实体检测前）—— 仍含人名明文，但**仅默认 `debug=True`
   时落盘**（用户关 debug 即无此留底）。`reassembled/final_refined` 与 `.llm_cache` 已被「已修 2」
   清掉早窗口人名。彻底补法：PII 开启时关 debug 或对检测输入 dump 也延迟到脱敏后。

## OCR 退化重复行致 token 爆炸 + 文档尾页整段消失（已修复 2026-06-06）

**现象**：处理一份约 150 帧拍摄的内部文档（chromium 零拷贝优化，正文含 GDB backtrace /
内存 dump 截图）时，① 精修阶段烧掉 **28M+ token**，后端刷屏
`LLM 输出因 token 上限被截断（finish_reason=length）` + `段 6 截断递归到达上限 depth=3，回退到原文`；
② 原本 100+ 张插图的文档最终只剩 **6 页 12 张图**，尾页内容整段丢失。

**根因（单一）**：OCR 撞上内存 dump 的不可读字节串（`pui8Src=0x3fcc792000 "..."`）时产生
**退化重复幻觉**——把字节识别成 `wm`/`nt`/`mu`/`00` 这类 1–4 字符短单元，重复成百上千次，
清洗后仍是**单行 8093 字符**。这一行同时引爆两个症状：
- **token 爆炸**：喂给云端 LLM 精修 → 模型陷入同款 `wm` 重复生成直到 `finish_reason=length`
  截断 → 触发 `_maybe_retry_on_truncation` 二分递归（depth=3），多段叠加 → 28M token。
- **尾页消失**：含 giant line 的段精修时 LLM 把 token 耗在垃圾上、走不到段内后续的
  page marker 就截断；截断恢复未能完整保住尾部 → `reassembled.md`（= join(refined_results)）
  只剩 8 个 page marker（DSC07564–07570），而 `merged_raw.md` 仍有全部 152 个。
  逐级放大佐证：清洗 8093 → merged 28117 → reassembled 126069 字符（LLM 每过一手又多生成）。

**为何旧清洗漏掉**：`remove_repetitions` 只按**空行分段**比对相邻段落相似度（管不了单行内重复）；
`remove_garbage` 只删**连续非可读字符**（CJK/ASCII 字母数字属"可读"，明确保留）。`wm`/`nt` 全是
ASCII 字母 → 两道防线都放行。

**修复（commit 见下）**：`OCRCleaner` 新增 `collapse_degenerate_runs`，在逐页清洗**最前**就地
折叠短单元（≤4 字符）超长重复游程（`DEGENERATE_RUN_RE = (.{1,4}?)\1{8,}`，真正阈值由
`DEGENERATE_RUN_MIN_CHARS=60` 在回调按字符数把关），保留行首上下文 + 留可见折叠标记。
giant line 在进 merger/segmenter/refine 前消失 → 三个症状同源消除。
- **误伤守卫**：纯分隔符单元（`DEGENERATE_DIVIDER_CHARS = -=*#_~|+.` 与空白）的重复不折叠，
  保护 markdown 下划线 `====` / 代码 banner `####` / 分隔线 `----`；短于 60 字符的重复不动。
- **性能/安全**：反向引用游程线性匹配无灾难性回溯（实测 128K 退化行 → 47 字符仅 5.6ms，
  50K 随机串 / 56K 正常文档原样不动 < 6ms）。
- **实测**：真实垃圾页 `DSC07570_cleaned.md` 18217 → 2225 字符（降 88%），最长行 8093 → 227，
  dump 上下文 `...pui8Src=0x3fcc792000 "ntntnt…` 可读保留。
- **红绿验证**：`tests/processing/test_cleaner.py::TestCollapseDegenerateRuns`（7 例：真实 2 字符游程 /
  十六进制 0 / 阈值下不动 / markdown 分隔符保护 / 正文代码不动 / 不跨行 / clean() 端到端）。

**残留风险（未修，另排期）**：折叠只针对"短单元重复"。若未来出现**非重复**的超长单行
（如 50KB minified JS / base64 blob），仍可能触发同款"段截断吞尾页"。彻底兜底需在 segment 层
加按字符数硬切 + reassemble 阶段做"页 marker 数 merged_raw vs reassembled"守卫（缺失即从
merged_raw 补回尾部）。本文档场景里 giant line 唯一来源就是退化重复（次长行仅 229 字符），
故折叠已完全覆盖；硬切守卫留待真有非重复巨行需求时再做，避免过度工程。

**顺带发现并已修（user@host + 内部 URL 脱敏，2026-06-06）**：该样本正文里
`scp ... qiangming@30.21.162.200`（用户名@IP）与源 URL `aliyuque.antfin.com/theadiotsw/...`
（内部 Yuque + 作者 handle）属 PII，但 `user@host`（无密码）不被凭据 regex（`user:pass@host`）
命中、URL 作者 handle 也未脱。已在 `privacy/patterns.py` 新增两个结构化检测器并接入
`redact_structured_pii` 表驱动 steps（文档/代码模式上云前的 `redact_regex_only` 自动覆盖）：

- **`_HOST_TARGET_RE`（`redact_host`，默认开，占位 `[主机地址]`）**：脱 `user@IPv4` 与
  `user@单 label 主机名`，user（常含人名）一起脱。**只接 IP 与无点主机名**——带点 FQDN /
  邮箱域名（`user@a.b.com`）交邮箱步骤，主机名分支末尾 `(?![A-Za-z0-9.-])` lookahead 拦住
  FQDN 前缀，避免关掉 `redact_email` 时把 `user@domain.com` 误切成 `[主机地址].com`。
  邮箱 step 先于 host，吃掉带 TLD 的 `user@domain.tld`。
- **`_URL_LIKE_RE`（`redact_internal_url`，默认开，占位 `[内部链接]`）**：私有/回环 IP
  （`ipaddress.is_private/is_loopback`）的 URL **零配置即脱**；host 命中
  `sensitive_url_domains` 后缀（用户配 `antfin.com` 即覆盖语雀）的 URL 整条（含路径里的
  作者 handle / 文档 ID）脱。**非私有 / 非配置域名的公网链接（github/stackoverflow）原样保留**
  （回调 `m.group(0)`），不误伤。支持无 scheme 裸域名（OCR 文档常无 `http://`）。

误伤守卫验证：`@staticmethod`/`@提及`/`@types/node`/`config.json`/`v1.2.3` 全不动；邮箱仍走
邮箱步骤占位 `[邮箱]`。红绿：`tests/privacy/test_patterns.py::TestHostTargetRedaction`（6 例）
+ `TestInternalUrlRedaction`（8 例）。**遗留**：`user@FQDN` 在关 `redact_email` 时既不被邮箱也
不被 host 脱（边缘，用户主动关 email 即选择保留邮箱形态）；裸公网 IP（非 user@、非 URL）不脱。

## 编辑模式（Tiptap）长文档只显示第一屏、无法下滑（2026-06-09，已修）

**现象**：编辑模式只能显示/编辑文档开头一屏，鼠标无法向下滚动看后续内容。用户在 PPT 模式首次发现。

**与模式无关**：文档模式与 PPT 模式编辑共用同一组件（`DocCodePreview` → `MarkdownWysiwygEditor`）
与同一份 CSS，编辑器里**没有任何按模式的分支**。触发条件是**编辑器渲染高度 > 可视区（~80vh）即被裁**，
与是文档还是 PPT、正文多长无关——论文本量文档模式通常**更长**，只会更早触发。之所以在 PPT 先暴露：
**预览**路径（`.markdown-preview`）把 `overflow-y:auto` 直接挂在滚动元素上、无包裹层，两种模式都正常滚；
**只有编辑器**有下面的包裹层缺陷，所以"谁先去编辑一篇超过一屏的文档"就先撞上，恰好是 PPT。PPT 即便正文
稀疏也易超一屏，因整个 deck（多页 + 大幅居中插图）合进一个 `document.md`，但这是诱因不是根因。

**根因**：CSS flex 链断在 Tiptap 的 `<EditorContent>` 包裹层。`.wysiwyg-editor`（`height:80vh;
display:flex; flex-direction:column; overflow:hidden`）下，滚动样式 `flex:1; overflow-y:auto`
原本加在 `.ProseMirror` 上——但 `.ProseMirror` 不是 `.wysiwyg-editor` 的**直接**子项，中间隔着
`<EditorContent>` 渲染的一个**无样式 div** 包裹层。该包裹层是真正的 flex 直接子项，默认
`flex:0 1 auto` + `display:block`，按内容撑满整篇文档高度；`.ProseMirror` 的 `flex:1` 因父级非
flex 容器而失效、`overflow-y:auto` 因自身高度=内容高度而不触发。包裹层超出 80vh 的部分被
`.wysiwyg-editor` 的 `overflow:hidden` 裁掉且无滚动条 → 只露第一屏。

**浏览器实测证据**（最小复刻 60 段、editor 可视 ~390px）：修前包裹层 7725px、裁掉 7333px、
`scrollable=false`；修后包裹层成为滚动容器、可滚到底、末段可见。

**修复**：给 `<EditorContent className="wysiwyg-editor-content">`，CSS 让**包裹层**承担滚动
（`flex:1; min-height:0; overflow-y:auto`；`min-height:0` 让其能在 flex 容器内收缩到 80vh 以下从而
触发滚动），`.ProseMirror` 改为自然高度 + `min-height:100%`（短文档仍填满可点区域）。

**教训**：给第三方组件（Tiptap/EditorContent 等）做 flex 滚动布局时，确认 `flex`/`overflow`
落在**真正的直接子项**上——组件常在你的容器与内容之间插一层无样式包裹 div，样式加错层级会
静默失效。

## g++/gcc 诊断 LFI：`#import` / `#include_next` 绕过 `#include` 中和（#1d，已修复 2026-06-13）

**现象**：代码诊断的 C/C++ 不安全 include 中和只识别 `#include`（`_C_INCLUDE_RE` /
`_C_INCLUDE_DIRECTIVE_RE` 只匹配 `# include`）。真实 gcc 同样处理 `#import "/x"` 与
`#include_next "/x"`，按路径读取外部文件并把内容当编译错误上下文回显——这两条指令未被中和，
sentinel 复现 `marker in blob == True`，构成与 #1/#1b/#1c 同类的任意文件读取（LFI）。

**根因**：预处理读文件指令不止 `#include` 一种。`#import`（gcc 当作 include-once 的 include）
和 `#include_next` 都会真实打开目标文件；`#include_next` 还会用相对名沿 `-I` 搜索路径解析。
旧正则只认 `#include`，漏掉这两个同类面。

**修复**（`backend/docrestore/processing/code_diagnostics.py`）：把读文件指令集合扩到
`include | include_next | import`：
- 指令本体 `_C_INCLUDE_DIRECTIVE_RE = r"^\s*#\s*(?:include(?:_next)?|import)\b"`，`\b` 词边界使
  `#define IMPORT` / `#includex` 这类非真实指令不误命中。
- 字面量 `_C_INCLUDE_RE` 同步扩展，从这三条指令里提取路径。
- 策略不变：绝对/越级字面量中和；非字面量目标（宏/计算式）一律中和。
- 相对名 `#include_next "h.h"` 不属于 LFI 升级——它只能命中 `-I` 搜索路径，而诊断的 `-I` 全是
  已逐文件中和的影子树，本身受控（非任意文件读）。真正的 LFI 原语是绝对/越级字面量与非字面量。

**验证**：真实 gcc 端到端取证——未修时 `#import "/abs/sentinel"` 与 `#include_next "/abs/sentinel"`
均把 marker 回显进诊断（`does not name a type`）；修后该行变注释、sentinel 不被读取，
`marker not in blob`。新增参数化单测（import/include_next × c/cpp）+ 11 条 `_neutralize` 单元用例，
`TestUnsafeIncludeNeutralization` 40 例全过；临时还原旧正则可复现 4 例失败，证明回归测试非空转。

## API 默认未配 token 即完全放行：fail-closed 自动生成 token + bind 守卫（#35，已修复 2026-06-13）

**现象**：未设 `DOCRESTORE_API_TOKEN` 时鉴权依赖直接 `return` 放行（`auth.py` 旧 :73/:101），仅打
一行 warning；而 `start.sh` 默认 `BACKEND_HOST=0.0.0.0`。两者叠加 → 开箱即「全网未授权可达」，把
同批 RCE（paddle_python）/ 任意 rmtree（output_dir）/ SSRF / PII 等面从「需认证」降级为「未授权可达」。

**根因**：鉴权是 fail-open 默认（无 token = 放行），且默认绑定所有接口。

**为何不照搬 issue 原方案（仅绑 loopback）**：产品方向是「桌面服务 + 手机配对」，手机要从局域网/
远程够到桌面，纯 loopback 会挡掉手机端。故改为**等价或更强**的 fail-closed：永不以未鉴权状态对外可达。

**修复**：
- `auth.py` 新增 `configure_auth_from_env()` 三选一解析（fail-closed）：① 显式 `DOCRESTORE_API_TOKEN`；
  ② `DOCRESTORE_ALLOW_INSECURE=1` 无鉴权逃生口（仅本机调试）；③ 默认**自动生成强随机 device token**
  （`secrets.token_urlsafe(32)`），持久化到用户配置目录（Linux `~/.config/docrestore/`、Windows
  `%APPDATA%\docrestore\`，POSIX 0600），重启复用——即手机配对用的 pairing secret。
- `enforce_bind_safety()` bind 守卫：insecure 无鉴权模式下绑定非环回地址（如 `0.0.0.0`）→
  `RuntimeError` 拒启；环回放行；无法判定（未设 `DOCRESTORE_BIND_HOST`）放行但告警。有 token 时
  任意地址都安全（每请求都校验）。
- `app.py::create_app` 接入 `configure_auth_from_env()` + `enforce_bind_safety()`；新增可选
  `DOCRESTORE_CORS_ORIGINS` allowlist（默认空 = 不挂 CORS，最严格）。
- `start.sh`：默认 `BACKEND_HOST` 0.0.0.0 → 127.0.0.1；启动 uvicorn 前 export `DOCRESTORE_BIND_HOST`
  供守卫校验。

**验证**：`tests/api/test_auth.py` 19 passed（新增 token 三来源解析 + bind 守卫共 11 例）；`create_app()`
三路集成冒烟——显式 token 正常起 / insecure+0.0.0.0 真拒启 / 默认自动生成 43 字符持久 token 并落地。
mypy --strict + ruff + typos 全绿，tests/api 132 passed。

**教训**：安全默认必须 fail-closed。「方便开发」的 fail-open 默认在绑 0.0.0.0 时就是公网洞。面向手机
配对的服务，正确解法不是「锁死 loopback」，而是「默认即有凭据、永不裸奔」，凭据顺带成为配对密钥。

**2026-08-24 目标设计补充**：上述修复解决的是当前 API 的“未鉴权暴露”，末句“凭据顺带成为配对
密钥”已被移动产品设计取代。共享 bearer token 不提供传输加密、服务身份 pinning 或逐设备撤销，不能
直接进入手机二维码；目标形态采用核心 loopback、独立 HTTPS/TLS 1.3 移动网关、一次性 pairing session
和逐设备 mTLS。R0/R1 仅同一局域网，未来远程只使用用户自管基础设施；见
[移动连接设计](mobile-connectivity.md)。当前实现尚未具备这些能力，不能把本条“已修复”误读为移动
传输安全已经交付。

## 移动可靠上传的 issue 不能先于耐久事实源（2026-08-25，设计已纠正）

**现象**：初版 Android issue 链要求 R0 的上传任务在服务端“落盘、哈希验证和会话归属提交”后返回
`unit.accepted`，但持久 `CaptureSession/CaptureUnit` Repository 与幂等请求指纹被整体塞进 R1 的
finalize/Staging 任务。照此实施只有两种结果：R0 先写一套必然废弃的临时持久化，或把 HTTP 2xx/文件
落盘误当成耐久提交，都会在进入 R1 时返工。

同一轮还暴露了配对信任阶段冲突：网关若笼统规定“所有非环回 API 必须 mTLS”，首次配对又不可能已经
持有客户端证书，开发时就会被迫开一个未设计的宽松旁路。

**处理原则**：

- 按可证明提交边界拆任务：R0 先实现最小持久 CaptureSession/CaptureUnit Repository，再实现流式接收
  和唯一 `unit.accepted`；R1 只增加页面修订、finalize、Pipeline、Staging、事件和三向处置。
- 按信任阶段拆网关：mDNS 只发现；bootstrap 使用服务身份 pinning + 一次性 secret，不要求客户端证书；
  operational API 才要求逐设备 mTLS；创建/确认/撤销只在 loopback 管理面。
- 每个 issue 只拥有一个事实源或一种故障边界，并区分“可用 fixture 开始”与“关闭前必须真实联调”；
  阶段末另设真机 gate，不能用模块单测拼出端到端结论。
- 任务依赖必须从验收谓词反推：任何 issue 声称“耐久、唯一、可恢复”，其 Repository、幂等键、崩溃
  恢复和故障注入资源必须已经存在，不能排在后续阶段。

本次重构见 [移动连接设计](mobile-connectivity.md) 与 GitHub Epic #14；它只修正设计/实施顺序，不代表
移动能力已经编码交付。

## GitHub Issue DAG 不能只存在于正文（2026-08-29，已纠正）

**现象**：托管本地 LLM 初次拆解把父子、`Blocked by` 和条件门全部写进 Issue 正文，但 GitHub 原生
Sub-issues 与 dependencies 为空。正文图虽然无环，却不能可靠生成 ready queue、父项 roll-up 或阻止提前
开工；评测 Issue 若以 `FAIL` 关闭，还会被普通“前置已关闭”语义误判为放行。独立 WSL2 spike 同时引用
Linux/Windows 两个父 Epic，也让 Linux Epic 的终点不唯一。

**处理原则**：

- 原生 Sub-issues 与 `blocked by` 是执行图事实源，正文/task list 只作导航；建单后必须反查原生关系，不能
  把“正文引用父 Issue”汇报成“已建立子 Issue”。
- 原生依赖只保留传递约简后的直接硬前置；非阻塞消费写 `Related`。写入后核对节点/边、单一父归属、环、
  拓扑波次、关键路径和唯一最终 gate。
- PASS/FAIL 评测与开工权限分离。条件逻辑使用独立 gate；评测可用 FAIL 留证结束，但 gate 只有满足明确
  PASS 谓词才关闭。GitHub 的 AND 关系不能直接表达 OR，默认挂当前有效前置；用户选择替代分支时必须在
  留下决策证据的同时更新原生关系。
- 跨 Epic 任务只保留一个原生父项。其他路线用依赖或 Related 链接关联，不让独立支线误阻塞主 Epic。

本次修正把 Linux L1 的开工权限独立为 #104，把 #101 原生归入 Windows Epic #13，并将 #77 的 26 个
Sub-issues 与 33 条内部直接边全部写入 GitHub 原生关系；完整执行要求已固化在
[GitHub Issue 工作流](../../codex-rules/rules/github-issues.md)。

## GitHub Ubuntu runner 不再保证 `sdkmanager` 在 PATH（2026-08-27，已修复）

**现象**：Android CI 在 `ubuntu-latest` 的 “Install pinned Android SDKs” 首行以 exit 127 失败；runner
镜像虽能配置 JDK，但日志明确显示 `sdkmanager: command not found`，后续移动依赖与构建步骤均未执行。

**处理原则**：不能把 hosted runner 的预装 Android SDK 或 PATH 当成稳定契约。CI 先使用
`android-actions/setup-android@v4` 建立 SDK command-line tools 与许可环境，并把工具版本锁定到
command-line tools 22 的 build `15859902`；随后仍由显式 `sdkmanager` 参数安装固定的 Platform、
Build Tools、NDK 与 CMake。setup action 只补工具入口，不取代仓库自己的版本清单，也不允许使用
`latest` 隐式漂移。

## Android 严格 lint 会因已固定依赖出现新 patch 而阻断（2026-08-27，已修复）

**现象**：本地验证时 CameraX `1.6.1` 尚未触发错误；远端冷构建重新解析依赖元数据后，Android Lint
发现 `camera-camera2` 与 `camera-lifecycle` 已有稳定版 `1.6.2`。由于模块启用 `warningsAsErrors`，两条
`GradleDependency` 提示使 `:docrestore-platform:lintDebug` 正确失败。

**处理原则**：严格 lint 是依赖漂移门禁，不为恢复 CI 添加 baseline、禁用 `GradleDependency` 或降低
告警等级。先确认报告针对稳定 patch，再同步升级同一组件族、重跑原生单测、instrumentation APK 编译、
lint 与应用 Debug 构建；若必须停留旧版，应记录明确兼容原因并只对精确坐标做有期限的抑制。

## 请求级覆盖基础设施字段：RCE（paddle_python）+ SSRF（api_base / paddle_server_url）（#32 / #33，已修复 2026-06-13）

**现象**：创建任务的请求体里，OCR/LLM 配置覆盖经 `routes.py` 的 `model_copy(update=req.*.model_dump())`
无差别叠进生效配置，连**基础设施字段**也能被请求覆盖：
- `ocr.paddle_python` → OCR worker 以攻击者指定的任意已存在二进制为 `argv[0]` 启动（`ocr/base.py`
  `create_subprocess_exec`，仅 `Path.exists()` 校验）→ **任意本地命令执行（RCE）**。
- `ocr.paddle_server_url` / `llm.api_base` → OCR 页面图 / LLM 文本（可能含原文、PII）被 POST 到攻击者
  或内网地址 → **SSRF + 数据外泄**，无地址白名单。
- 叠加同批 #35（默认放行鉴权）= 未授权 RCE/SSRF 面。

**根因**：请求级覆盖把「业务可调字段」和「基础设施字段」混在同一个 `model_dump()` 里整体 `model_copy`，
没有区分哪些字段允许外部控制。

**修复**：
- **删字段（schema 层）**：`OCRConfigRequest` 移除 `paddle_python` / `paddle_server_url` /
  `paddle_server_model_name`，pydantic 默认 `extra=ignore` 直接丢弃请求里这些键；前端零引用、无破坏。
- **sink 兜底（allowlist，2026-06-13 自查硬化）**：`routes.py::_resolve_ocr_config` 用
  `_OCR_SAFE_OVERRIDE_ALLOW` **默认拒绝**、只放行登记过的业务字段（`model` / `gpu_id` /
  `exclude_images` / `paddle_pipeline` / `paddle_ocr_timeout`）。初版用 denylist 逐一枚举危险字段，
  自查发现漏了 `paddle_server_host` / `port`（与 `paddle_server_url` 同为 SSRF 出站目标）、`model_path`
  （任意权重加载 → pickle RCE）等同类项——翻成 allowlist 后默认 deny，对 schema 漂移免疫，无需再追问
  「危险字段列全没」。配套测试加 allowlist 与 `OCRConfigRequest` 字段集恒等断言，schema 新增字段忘登记即失败。
- **api_base SSRF 守卫**：新增 `api/url_guard.py::validate_outbound_api_base`——仅 http/https；解析 host
  全部 IP，私网 / 链路本地（含元数据）/ 保留 / 多播 / 未指定一律拒；**环回放行**（本地 LLM 合法目标）；
  可选 `DOCRESTORE_LLM_API_BASE_ALLOWLIST` 白名单逃生口（含内网中转站）。`create_task` 对请求级
  `api_base` 校验（DNS 走 `to_thread`），失败 `400 LLM_API_BASE_REJECTED`、不建任务。

**为何环回放行（偏离 issue #33「连环回一起拦」）**：provider=local 的合法 api_base 就是
`http://localhost:11434/v1`，照搬会误杀本地 LLM。单用户桌面下环回 SSRF 价值极低，元数据
（169.254 链路本地）/ 内网横向仍拦；LAN 上的本地 LLM 走白名单。

**验证**：`tests/api/test_url_guard.py`（21 例：SSRF 各目标拦截 / 环回+公网放行 / scheme /
DNS 解析路径 / 白名单逃生口）+ `tests/api/test_override_security.py`（18 例：schema 丢弃 / sink
allowlist 兜底 / 业务字段仍生效 / 危险字段不在 allowlist / allowlist 与 schema 字段集恒等 /
端点级 400）。两文件 40 passed；tests/api + tests/llm 全量 + mypy --strict + ruff + typos 全绿。

**残留**：DNS rebinding（校验后 TTL 重绑内网）未防，需 connect 级 IP pin，过度工程暂不做。

**教训**：请求级配置覆盖必须显式区分「业务字段（可外控）」与「基础设施字段（只服务端）」，默认 deny
基础设施字段。落地用 **allowlist（默认拒绝、只放行已知安全字段）优于 denylist（逐一枚举危险字段）**——
后者总会漏同类字段（本次就漏了 `paddle_server_host` / `model_path`），且每加一个新字段都得重新自问
「危险吗」。出站地址只要请求级可控就必须过 SSRF 白/黑名单，并把云元数据端点（169.254.169.254）
当一等公民拦截目标。

## output_dir 无边界校验：DELETE 任务 rmtree 任意目录（#34，已修复 2026-06-13）

**现象**：`output_dir` 由创建任务请求体原样带入（`routes.py` → `manager.create_task(output_dir=req.output_dir)`），
删除任务时 `task_manager.py::delete_task` 对其 `shutil.rmtree(output_dir, ignore_errors=True)`。构造
`{"image_dir": "/不存在", "output_dir": "/home/user/work"}`：非法 `image_dir` 让任务**快速进 FAILED**
（终态即可删），随后 `DELETE /tasks/{id}` 删掉整棵 `/home/user/work` → **任意目录递归删除、静默不可逆**。
叠加 #35（默认放行鉴权）= 未授权可达。

**根因**：`output_dir` 是请求级可控的「写/删」路径却无任何边界约束——与 #32/#33 同一类（基础设施级可控量
无白名单）。`rmtree` 是 sink，输入未受信即等于授权删任意目录。

**修复**（两道防线，新增 `pipeline/path_guard.py`）：
- **受信工作根**：`resolve_work_root()` 默认系统临时目录（正是默认输出 `{tempdir}/docrestore_{id}` 的父），
  env `DOCRESTORE_WORK_ROOT` 可拓宽（持久化产物的逃生口，镜像 #33 白名单 env）。
- **准入校验（建任务）**：`routes._resolve_output_dir` 把空串归一为 None（走安全默认），用户显式指定的过
  `validate_output_dir`——`resolve()` 折叠 `..` / 符号链接后必须**严格落在工作根下**（且 ≠ 根本身），
  越界 `400 OUTPUT_DIR_REJECTED` 不建任务。
- **sink 二次校验（删除，TOCTOU 防御）**：`delete_task` rmtree 前再过 `output_dir_within_root`——覆盖建任务
  校验前就存在的历史越界任务、DB 篡改、未来漏接的建任务路径；越界则**拒删、绝不触碰目录**，任务保留在列表里。

**image_dir 不约束（明确判定）**：`image_dir` 是**只读输入**、全链路从不被删除（`collect_referenced_image_dirs`
只用于上传清理时**跳过**被引用目录，是保护而非删除），且合法用法会指向 NAS / 外部只读目录——加同约束反而
误杀正常用法。故只锁 `output_dir`（唯一危险 rmtree sink；`upload_dir` / `stage_dir` 均为服务端 `mkdtemp`
生成，天然受信）。

**验证**：`tests/api/test_output_dir_boundary.py`（17 例：严格子目录放行 / 根本身拒 / 兄弟越界拒 / `..` 逃逸拒 /
符号链接逃逸拒 / 空值拒 / 非抛版判定 / env 工作根来源 / `_resolve_output_dir` 归一与 400 / 端点 400）+
`tests/pipeline/test_task_manager.py::TestDeleteTaskBoundary`（2 例：越界拒删且目录完好 / 自定义根下正常删）。
tests/api + tests/pipeline 全量 **425 passed 17 skipped** + mypy --strict + ruff + typos 全绿。

**教训**：凡「请求级可控 → 落到 rmtree / 写文件 / exec 等 sink」的路径量，都要先锚定**受信根**再做 `resolve()`
后的严格子路径校验，且 sink 处二次校验防 TOCTOU（建时校验只挡正门，符号链接 / DB 篡改靠 sink 兜底）。
只读输入与可删输出要分开对待——别给只读输入也一刀切套删除边界。

## api_key 明文持久化进 SQLite（#37，已修复 2026-06-14）

**现象**：创建任务时 `LLMConfig`（含用户 `api_key`）整体 `model_dump_json()` 落库到 `tasks.llm` 列
（`persistence/database.py`）。API 响应面虽不回显 key，但 **DB 文件 / 备份 / 快照 / 误共享即泄漏长期凭据**。

**根因**：持久化层把配置快照「整体序列化」时未区分「业务配置」与「凭据字段」——`api_key` 是运行期凭据，
不该和 model / timeout 等配置一起落盘。

**修复**（落库排除 + 水合回填 + 存量清洗）：
- **落库排除**：`insert_task` 改 `llm.model_dump_json(exclude={"api_key"})`——key 字段根本不进 DB。全量
  审计确认 `LLMConfig.api_key` 是 `config.py` 里**唯一**凭据字段（OCR / PII / code / ppt 均无），故只锁它。
- **水合回填**：新增 `llm/credentials.py::refill_api_key_from_env`——从 DB 还原（重启水合 / resume）出的
  `LLMConfig` 其 key 为空，仅当为空时从环境 `DOCRESTORE_LLM_API_KEY` 回填（`model_copy` 返回新对象，
  不覆盖显式 key、不原地改）。两个水合点（`load_persisted_tasks` / `get_task_async`）统一过它——resume
  走的 `task.llm` 因此运行期可用。环境变量名常量与 `app.py` 启动回填共用单一真相源。
- **存量清洗**：`initialize` 阶段 `_scrub_persisted_api_keys` 把历史行 `tasks.llm` 内已落的明文 key 从
  JSON 中移除（幂等：已干净行不重写；JSON 损坏行跳过），清除「备份之外、仍在主库里」的存量泄漏面。

**resume 凭据契约**：api_key 不再持久化 → **resume / 重启后必须能从环境拿到 key**。运维须把云端 key 配在
环境（litellm 直读的 `OPENAI_API_KEY` 等，或 `DOCRESTORE_LLM_API_KEY`），别指望「请求体传一次 key」跨重启。

**验证**：`tests/persistence/test_database.py`（落库 raw 串无 key / 启动清洗存量 / scrub 幂等且容错损坏行）+
`tests/llm/test_credentials.py`（4 例：空才回填 / 显式 key 不被覆盖 / 无环境 / 空白环境）+
`test_task_manager.py::test_get_task_async_refills_api_key_from_env`（端到端：落库无 key、水合回填环境 key）。
受影响模块全绿（persistence + llm + pipeline + api，mypy --strict + ruff + typos）。

**教训**：持久化「配置快照」时必须把**凭据字段从序列化中剔除**（`exclude`），凭据走环境变量在运行期回填——
落盘的应是「可分享的配置」，不含「不可分享的密钥」。且要给存量数据补一次性清洗，否则只修了新写入、老泄漏仍在。

## PII 上云前脱敏被多路绕过（#36，已修复 2026-06-14）

**现象**：「上云前脱敏」是项目核心承诺，但 §9 全链路脱敏落地后仍有三条路径让敏感内容以原文送达云端。
标准部署启动级 `PIIConfig.enable=False`、用户在前端按单次任务开 PII（走**请求级** `pii_cfg`），却在多处失效：
- **①（代码模式 header 裸送）**：`_redact_code_pii` 把所有非空 leading-comment header **拼接后原样**
  `detect_pii_entities(combined)`（云端），结构化 PII 的 regex 脱敏在该云端调用**之后**才执行 → 注释里
  `Author: 张三 <a@corp.com>` 的邮箱 / 手机随 `combined` 裸送云端。
- **②（gap-fill / 最终输出读错配置）**：`_fill_one_gap`(:3047) 与 `_finalize_single_doc`(:2177) 判
  `self._config.pii.enable`（启动默认 False）而非请求级 `pii_cfg` → 用户单次开的 PII 在 gap-fill re-OCR
  文本（**绕过 producer 逐页 regex 的全新文本**）与最终输出实体兜底处恒不脱敏。
- **③（代码 prompt 源码片段 / 路径 / 诊断不脱）**：refine/rewrite/repair/audit prompt 把 `file_path` /
  `related_snippets`（含外部 `context_root` 参考片段）/ `path_candidates` / `diagnostics` 拼进云端调用未脱敏；
  其中 repair 诊断在脱敏前算，g++ `summary=output[:1000]` 带 caret 时会回显含 PII 的源码行。

**根因**：请求级 `pii_cfg` 只透传到三模式分支入口，未贯穿到深层 helper（②回落启动级配置）；脱敏与「拼 prompt /
送检」的**先后顺序**在代码模式被写反（①先送后脱）；代码 prompt 的非 `merged_text` 派生字段（路径 / 外部片段 /
诊断）从未纳入脱敏面（③）。

**修复**：
- **①**：拼 `combined` **前**先对每个 header `redact_regex_only`，再 `detect_pii_entities`；lexicon 仍基于
  （已结构化脱敏的）注释，人名照常检测。
- **②**：`pii_cfg` 一路透传 `_stream_process → _finalize_single_doc → _maybe_fill_gaps → _fill_gaps →
  _fill_one_gap`，:2177 / :3047 改用请求级 `pii_cfg`，禁止回落 `self._config.pii`。
- **③**：请求级 `pii_cfg` 建 `redact_regex_only` 函数（`_make_regex_redactor`）下传 `CodeLLMRefiner` /
  `DiagnosticCodeRepairer` / `CodeConsistencyAuditor`；在 `json.dumps` **之前**对 `file_path` /
  `related_snippets` / `path_candidates` / `diagnostics` 按字段脱敏——先脱后序列化，`json.dumps` 对占位符里
  任何引号（用户可自定义 placeholder / code）正确转义，**绝不破坏 JSON**。

**PPT 模式经核查为干净**：`_ppt_pipeline` 自 §9 起即正确透传 `pii_cfg`、producer 逐页 regex、每页精修前
`redact_snippet` + 组装兜底 + fail-closed，无 `self._config.pii` 误读，本次不改。

**验证**：`test_request_level_pii_redacts_reocr_text`（②gap-fill）/ `test_finalize_output_uses_request_pii_when_startup_off`
（②最终输出，含「回退 bug 必失败」反验证）/ `test_header_structured_pii_masked_before_detect`（①送检入参已掩码）/
`test_redact_masks_prompt_fields` + `test_file_path_redacted_in_refine_prompt` + 对照 `test_no_redact_leaves_prompt_fields_raw`
（③prompt 字段脱敏且产物合法 JSON）。PII + 代码模式相关 140 passed，全量 1296 passed（3 个 DeepSeek 失败为本机
未配 OCR python 路径的既有环境问题，与本次无关），mypy --strict + ruff + typos 全绿。

**教训**：「上云前脱敏」要把**请求级配置贯穿到每一个云端 sink**（深层 helper 不得回落启动默认）、**脱敏必须在
拼 prompt / 送检之前**（顺序写反等于没脱）、并覆盖**所有**进 prompt 的字段（不止正文，路径 / 外部片段 / 诊断同样
外发）。结构化字段脱敏放在 `json.dumps` 之前，序列化层天然兜住占位符转义。

## 请求级 api_key 任务重启后不可 resume（#64，已知限制 2026-06-16）

**现象**：用请求体 `llm.api_key` 建的任务，服务重启后 resume / retry 时云端精修缺 key，
每段 401 被 `except` 回退原文，**静默产出未精修结果**且无错误暴露。

**根因**：#37 把 `api_key` 排除出 DB（明文持久化是长期凭据泄漏面），DB 水合只能从环境变量
`DOCRESTORE_LLM_API_KEY` 回填（`llm/credentials.refill_api_key_from_env`）。若原 key 来自请求体
而非环境，重启后无处可回填 → 水合出的 `LLMConfig.api_key` 为空。

**为何不在 resume 入口硬拦**：`provider="cloud"` + 空 key 并非总是错误——指向**无鉴权本地/中转
代理**（环回 api_base）的合法用法同样空 key，一刀切 400 会误伤既有可用任务（回归）。无法在
resume 时区分「请求级 key 丢失」与「本就无需 key」，故按 issue #64 验收的「**或文档化**」分支处理。

**规避**：需 resume 的云端精修任务，把 key 配进环境变量 `DOCRESTORE_LLM_API_KEY`（重启后水合自动
回填），而非仅放请求体；或重新建任务并在请求体重新提供 key。本地 LLM 用 `provider="local"`，不受影响。

## Pillow 首次 RGB→PDF 保存 KeyError 'JPEG'（Epic A 渲染，2026-06-18）

**现象**：在全新 Python 进程里第一步就 `Image.new("RGB", ...).save(path, save_all=True,
append_images=[...])` 存多页 PDF，报 `KeyError: 'JPEG'`（`PdfImagePlugin._write_image`
里 `Image.SAVE["JPEG"]` 不存在）；但 `features.check("jpg")` 明明为 True。

**根因**：Pillow 插件**懒加载**。`Image.save()` 只触发 `preinit()`，而 PDF 保存对 RGB 页
用 JPEG(DCTDecode) 编码，需要完整 `Image.init()` 注册的 `Image.SAVE["JPEG"]` 处理器。
若进程内此前没有任何操作触发全量 init（如 `features.check`、open 一张 jpg），`Image.SAVE`
里就没有 JPEG，保存即 KeyError。与 libjpeg 是否安装**无关**（本机 jpg 支持正常）。

**规避**：造 PDF（fixture / 任何 RGB→PDF）前显式 `Image.init()`。已在
`tests/pipeline/render/test_pdf.py::_make_pdf` 落地。生产渲染路径用 pypdfium2 读 PDF、
不走 Pillow 存 PDF，不受影响。

## 开 PII 误伤英文专有名词 / 图片标识符（已修复 2026-06-18）

现象：
- 开启 PII（人名/机构名脱敏）后，输出大量误伤：`FGRFP→[机构名]FP`、图片 src `..._501_94_after_1.jpg→..._[机构名]_1.jpg`、LaTeX `\mu→[人名]`、HTML `break-word;'>kcat→break-word[人名]`、`Metallosphaera sedula→[人名] sedula`。
- 关 PII 输出正常——问题专属实体（人名/机构名）替换路径，结构化 regex 脱敏无辜。

根因（两层相乘）：
- 检测层：`pipeline` 把含图片引用/HTML/LaTeX/代码的**完整 markdown** 喂给通用 spaCy NER，把 `xxx.jpg`/`;'>kcat`/`\mu`/整句误检为人名/机构名。
- 替换层：`redactor._replace_entities` 用无词边界、无结构豁免的 `str.replace`，一条坏词全文穿透（词内子串 `FGR`→`FGRFP`、图片 src、HTML 属性、LaTeX）。

处理策略（详见 [pii-entity-overredaction-fix.md](backend/pii-entity-overredaction-fix.md)）：
- A 替换层结构感知：新增 `privacy/markup.py` 结构跨度单一真相源；实体替换只在自由文本段、ASCII 实体加词边界。
- B 检测层：检测前 `mask_structure` 抹掉结构再喂 NER；`_looks_like_name` 净化丢弃文件名/markup 碎片/数字串/整句。
- 残留：通用 NER 对"长得像名字的领域词"（物种名/期刊名）在正文里的误检属固有精度上限（设计 N1），结构已零损坏；如仍嫌噪可后续加英文停用表（设计 D1）。

## 结构化脱敏吞掉凭据定界符或遗漏重叠敏感值（#144）

旧实现在替换凭据时吞掉包裹值的引号，普通反引号值含空格时只遮盖首段。手机号先被替换时，
内部链接扫描会在占位符处提前终止。短邮箱命中也会让包含该邮箱的显式敏感词无法精确匹配。

修复将凭据分隔符与值分别定位。仅在确认的 Markdown 表格中用未转义竖线划分单元格，原文上的
结构化规则与显式敏感词命中合并后一次写回。核对合成输入的最终 Markdown、模拟请求正文和
`prediction`，同时验证仅高置信 token 的代码正文档位。见 [结构化脱敏契约](backend/privacy.md#81-结构化脱敏与-markdown-保真144-第一步)。

评审回归确认，标题或列表可直接结束表格，凭据不得继续在竖线处截断。带引号的值须按实际单元格
边界解析。单引号末尾的字面反斜杠及内网 URL 外的反引号均有合成正反例。自定义代号的保护仅
覆盖代号范围，包含同形词的更长实体仍会遮盖。

后续合成回归发现，凭据扫描曾以换行限制代替实际单元格边界，漏掉 Unicode 空白和跨行值；
实体字段与凭据还各自推断表格结构。现在由同一 Markdown 块解析提供表头、行和分隔位置。
凭据按此限制值范围，恢复普通正文的分隔空白兼容性。字段保护列标题，缩进代码和表格正文按各自语义处理。

列表或引用里的表头可以来自上一段的延迟续行，只有所属容器里的分隔行才能确认它。过早把表头提升
到顶层会截断表外凭据。预览解析器现作为合成输入的对照。所有结构化检测都在同一单元格范围内读取，
保证内网 URL 不会覆盖下一列。公网 URL 的查询参数可以包含独立的内网目标，需要在同一遍识别。

只核对 CommonMark 会漏掉预览启用的 GFM 脚注和数学围栏。它们既能结束上一张表格，也能改变
后续行的所属块。现在按所属容器解析数学围栏和脚注。用同一输入核对前端插件、模拟请求的正文与
`prediction`、本地成稿，并以真正的下一列保留备注作为反向对照。

同一围栏拆到两张照片时，第二页独立解析仍会截断值。文档生产者按原文重叠续接上一页所处的块。
分段只补查归并新增的文件引用，成稿解析真实表格时识别本次任务的页锚点。流式拼接按原切点恢复
空白，避免回显时多出空行，截断长表。四页对照同时检查有无照片重叠、公式与代码围栏、长表下一列，
以及关闭精修时的落盘正文。

独占一行的 HTML 标签暴露了另一处语义差异。表体内的新块与段落中断条件不同，现在让正常的流块
规则先认领下一行，再决定是否追加表行。清洗页允许产生空串，只有尚未清洗才可读取原文。文档精修
保留相邻原页，按一次真实重叠切出各页应贡献的内容，跨切点的结构化编辑从连续原文投影。
列表只携带活跃容器及叶块的语法，避免从第一项开始重解析。IPv4 范围的连字符仅在两端独立成址时连接端点。

同一份转录按页插入内部锚点后，曾把凭据标签和值送入两个独立检查。成稿现在检查连续正文，
再按原坐标向预览和定位投影。同一文本从引用或列表中的表格退出时，紧接的延迟续行由前端
GFM 解析结果判定能否成为下一张表头。地址对照覆盖代理后缀和方括号 IPv6 范围两端。

## 本地文档的一次实体误判扩散为全文同词替换（#144）

原精修链路只在首批页建立实体词表；合成文档和 PPT 的第六页首次出现实体时，
模拟请求正文与 prediction 均会漏出。现按相邻页窗口或整张幻灯片检查原文位置，
对重识别、模型回复和缓存命中分别复查，成功空结果与中途失败分别报告。实体检查
绑定本任务与原文，不能用旧任务标记或首窗词表冒充覆盖证据。

出云策略缺失或状态与脱敏配置不一致时，LLM 传输入口会拒绝调用；实体词表尚未就绪
且请求要求失败阻断时同样拒绝。旧的本机短路假定初始地址就是最终目的地，但代理、
模型库路由和 HTTP 重定向可改变目标；在传输受控并验证之前，本机和云端共用策略。
文档与 PPT 检测失败时回传未完成状态，脱敏任务不再发布正文调试稿。该改动不代表
实体模型不会误检或漏检。详见 [出云准入](backend/pii-cloud-egress-gate.md#144-出云准入的显式策略与目标判定)。
旧版缓存不能复用，原文件保留；新版本按配置隔离并在读写前检查。PDF 和 PPT 的
原始 OCR 使用私有临时工作区，禁用隐私任务性能剖析，失败只发布固定原因。
已检查来源的标识绑定任务和提示模板，不能借同形子串或跨越来源边界的新凭据
跳过检查；模型返回与缓存内容作为新输入复检。任务设置说明图片和代码内实体
未覆盖的范围。
隐私任务不再仅凭脱敏后相似度删除表格或章节，并在模型删表或删章节时回退；普通
正文的所有记录是否完整仍需来源级验收。代码块内的实体和图片像素未由实体模型自动检查。

词表只记录文本值，无法区分具体署名和同形术语。关闭精修的文档现在按原文偏移脱敏，并以有界窗口
覆盖长文。显式复核稿保留可疑的模型命中，正式稿会遮盖有效命中，仍可能遮掉模型直接误判的术语。
真实笔记对照发现，中英模型一致才遮盖会漏掉原有署名和版权持有人。本地复核编号只对核实的那一次
模型命中有效，正文变化后失效。提交记录中的邮箱与署名需要分别检查，视觉行号和注释前缀可出现在
字段左侧。PPT 也会产生只在版面出现的页眉、页脚，须从版面的完整来源投影这些区域。
评审回归确认，定位词表一旦提前传给正文就会重新引入全词替换。成稿改为给同页唯一对齐的定位块
复用实际替换区间，对齐失败时省略文字。已启用 PII 的本地成稿省略脱敏前的重组调试稿。
具有歧义的机构字段须有额外的机构证据，避免覆盖组织说明。
所有检测保留实体全名的原文上下文，仅实际写入的代号区间可以豁免。曾按配置反查代号字面，
导致同名作者在正文和出云请求中均被放行。拼段时传递任务引用，缓存保留文本与引用的区别，
使真正的代号和作者能各自正确处理。字段与模型命中相交时保留有效的
完整名称范围。成稿扫描以流水线提供的本地页锚点与插图引用为边界，保持预览、原图及定位的关联。
三份离线样本中有两份因跨行 NER 命中丢失换行，即使插图引用未改，后续插图的行号也会提前。
自动命中的统计保留完整范围，正文渲染与定位投影共同使用保留原始行界的编辑。

关闭精修的普通文档曾沿用模型请求的中间文字。先换代号会拆散姓名、改变两页的重叠判断，
也会让切段器从内部引用中间切开。插图绑定和质量报告各自再读取这份中间稿，分别出现文件未复制
和原始标题随报告发布。该入口现以清洗页归并，先绑定图片，再从同一份正文执行及投影编辑。
报告保留重复记录数和索引。验收要实际打开输出图、读取质量 API，并对照真实重叠和仅敏感字段不同的记录。
开启精修时曾把展示用的字符串提前交给分段器、图片解析器和编译器。现按来源分配引用，切点避开引用内部，
先绑定图片再展开显示。代码请求单独记录实际遮盖区间，补丁与基线均还原到本地源码后编译。
回归同时检查正确和错误的补丁、同一展示名下的不同标识符、长行上所有可能的引用切点，以及模型失败后返回的图片。
署名字段从可见文字回到原文范围。显式候选稿根据实际遮盖范围区分完整覆盖和部分覆盖。
把原图名嵌进已检查的正文再切段，会让敏感目录绕过检查。页名和目录现在在插入时绑定到任务编号；
补缺口按编号取回原图，公开裁图路径从复制记录传给正文和两类版面索引。复核要同时下载
Markdown、ZIP 和单张插图，并在同一个输出目录预置上一轮遗留的文件，验证它无法通过两类下载取得。
精修开关打开但模型为空时，实际没有客户端；各阶段必须共用同一次客户端选择。本地成稿覆盖带重音
字母的署名。裁图进入文本检查前按本页序号绑定，用户配置的同形词仍能在图注和正文中替换。JSON
导出的页名、版面与资源也须按同一份发布记录核对。恢复原文分段空白与投影编译器列号时，都从
原切点映射到实际交付给下一阶段的文本。见 [结构化 JSON 发布](json-export.md)。
见 [文档实体按位置脱敏](backend/pii-entity-overredaction-fix.md#144-文档实体按位置脱敏)。

## 导出 pptx 漏出 HTML 标记 + docx 丢表格/图片（Epic D Phase-2a，已修复 2026-06-23）

现象（用户报告）：
- **pptx**：slide 上出现一长串 `<table border=1 style='...'>...` 与 `<div style="text-align:center;">a)</div>`
  原始 HTML 标记当字面文本；表格没渲染成表格。
- **docx**：表格与图片**全部丢失**，只剩纯文本；同一份 `document.md` 导出 **PDF 正常**。

根因（同一类，"原始 HTML 不被目标 writer 认"）：
- **docx**：`document.md` 的表是 HTML `<table>`、配图常含 HTML `<img>`。单遍 `pandoc -f gfm -t docx`
  把原始 HTML 当 `RawBlock html` 保留，而 **docx writer 直接丢弃原始 HTML** → 表格 + HTML 图片消失
  （仅 `![]()` 图片侥幸保留）。PDF 正常是因为 PDF 链路目标是 HTML（`-t html5`），原始 HTML 原样透传、
  weasyprint 原生渲染。测试此前用 GFM 管道表（pandoc 原生认）测不出该回归。
- **pptx**：自拼页时把整行文本直接塞进文本框，`<table>`/`<div>` 标记当普通文本一起塞。

修复：
- **docx 改两遍 HTML 中转**：`pandoc gfm+tex_math_dollars -t html5 --mathml`（原始 `<table>/<img>` 内联、
  `$..$`→MathML）→ `pandoc -f html -t docx`（HTML reader 把 `<table>/<img>` 转原生、MathML→OMML）。
  **`--mathml` 而非 `--mathjax`** 是关键：`--mathjax` 产 `\(..\)`，HTML reader 不再解析回数学（OMML 丢失）。
- **pptx 改按块解析**：一页拆成有序块（正文/表格/图片），`<table>` 复用公共解析层 `html_table.py`
  渲染成**原生 pptx 表格**（含合并区），散文剥 HTML 标签只留文本，竖向堆叠。
- 测试据实改用 **HTML `<table>` + HTML `<img>`**（真实 `document.md` 格式）锁回归：docx 断言
  `document.tables` 有派生单元格 + `inline_shapes >= 2`；pptx 断言原生表格有派生单元格 + 文本框无 `<table`/`<div` 漏出。
- 详见 [export-mode.md](export-mode.md) §6（docx 两遍）/§9.2（pptx 按块）。

## PPT 版面定位 sidecar 图片引用丢失 `_after` 前缀（E2E 实测发现，已修复 2026-06-24）

**现象**：真机 E2E（活 VL OCR 跑 3 张 PPT slide）后，`.ppt_layout.json` 的图片区域
`image_ref` 形如 `images/{stem}_4.jpg`，但盘上真实裁图是 `images/{stem}_after_4.jpg`，
导出器 `_resolve_image` 解析不到 → positioned pptx 图片区域空缺。

**根因**：PPT 模式 `rectify=True` 时 OCR 跑在矫正后图 `{stem}_after.jpg` 上，`PageOCR.output_dir`
= `{stem}_after_OCR`，`Renderer` 按它命名裁图为 `images/{stem}_after_N.jpg`；但 producer
（`pipeline.py:1964`）把 `page.image_path` **改回了原图**（stem 无 `_after`），而
`_write_ppt_layout_sidecar` 误用 `page.image_path.stem` 算最终引用 → 少了 `_after`。
`document.md` 的图引用正常，因 `Renderer` 自己用 `page.output_dir.name` 算。

**修复**：sidecar 改用与 `Renderer`/`rewrite_image_refs_to_ocr_dir` **同源**的命名 stem——
`page.output_dir.name` 去掉 `_OCR` 后缀（兼容 `{stem}_after_OCR` / `{stem}_cropped_OCR` /
`{stem}_OCR`），fallback `page.image_path.stem`。回归单测 `test_ppt_layout_sidecar.py::
test_sidecar_image_ref_uses_ocr_dir_stem_after_rectify` 锁定。

**附带**：`_stream_pipeline` 原 `contextlib.suppress(Exception)` 把 OCR 生产者真实异常吞掉、
被消费者「未产出任何页」掩盖，排障困难——改为抽 `_cancel_producer_log_real` 取消后 `warning`
记录生产者真异常（不改变抛出语义），便于日后定位 OCR 失败根因。

**教训**：跨组件「同一资源的命名」必须单一真相源（这里是 OCR 目录名），不能各算各的；纯函数单测
用 `{stem}_OCR` 凑巧 stem 相同测不出，**真机 E2E（矫正后 stem 含 `_after`）才暴露**。

## PPT 区域取色：合成测试通过但真机几乎全弃权（量化过细 + frac_bg 阈值太严）

**现象（2026-06-24）**：positioned-pptx 区域颜色采样（§11）合成像素图单测全过（黑字白底 / 暗色模式 /
彩字取色全对、弃权用例全 None），但拿真机 3 slide 的真 VL 区域跑，**13 个文字区域里 12 个弃权**、
只剩 1 个采到色——功能在真实幻灯片上几乎不生效。

**根因**：弃权守卫 `frac_bg`（最大量化桶占样本比例）门槛 0.35 把真机文字区域全卡掉。诊断打印各区域
守卫值发现：contrast / Δlum 都很高（195~252 / 108~144，**明显是文字区**，前景背景分离良好），唯独
`frac_bg` 普遍 0.13~0.39（中位 0.25）卡在 0.35 下。深层原因是**真机屏摄的 JPEG 压缩 + 抗锯齿
把单一底色散布到多个相邻量化桶**：背景虽占 70%+ 像素，但 16 级量化（`>>4`，桶宽 16）下被噪声 ±8
劈成 2×2×2 个邻桶，最大单桶只兜住 ~25%。合成图底色**完全均匀**（单桶 ~85%）所以测不出。

**修复**：量化粒度 16 级（`>>4`）→ **8 级（`>>5`，桶宽 32）**，噪声 ±8 多落同桶；frac_bg 阈值
0.35 → **0.15**（真机文字区 8 级下 frac_bg 中位升到 0.35、最小 0.17）。代表色仍取**桶内真实像素均值**，
粗量化不损色精度（只影响分桶聚合）。改后真机 12/13 文字区采到合理色（表格因 contrast<60 正确弃权），
暗色蓝底 banner 正确取浅前景 / 深背景；合成弃权用例（纯色块 / 低对比 / 双色块 / 噪声）仍全 None。

**教训**：**纯合成测试无法替代真机调参**——合成图的「完美均匀色块」掩盖了真实屏摄的 JPEG / 抗锯齿
色散，阈值在合成上随便定都过、到真机才暴露过严。涉及「从真实退化图像采统计量」的阈值，**必须拿真机
数据标定**（复用 Phase-2b 残留 `.rectified/` + 真 sidecar bbox，免 GPU 即可标定）。

## PPT 区域取色：相机白平衡偏色被原样搬进 pptx（白底拍成蓝→填成蓝背景）

**现象（2026-06-24，用户报）**：positioned-pptx 颜色采样把**相机拍摄的色差**原样还原——拍照白平衡
偏蓝，本该白的背景被采成淡蓝（如 `(135,167,230)`），渲染就把白底文本框填成蓝色，导出 slide 背景发蓝。

**根因**：采样如实反映像素，但像素本身带相机偏色。**过度忠实**地复刻了拍摄缺陷而非原始幻灯片。

**修复**：加全局**白平衡校正**。`estimate_white_balance(arr)` 整页估每通道增益 `gain_c=255/白点_c`
（白点=每通道 95 百分位=背景白），把背景白映射回真白；增益限幅 4.0、白点最亮通道 <100 则不校正
（暗色主题不强制白化）。增益**只施于最终输出色**（守卫仍用未校正色，真机标定阈值不动）。配套把渲染
「视为白底不填」规则从「各通道≥240」改成 **`_is_effectively_white`：最暗通道≥200 且通道极差≤30**
（浅且近中性）——因校正后白底落浅中性灰（`(210,224,229)` 这类 <240），饱和度判别既吸残留偏色、
又不误伤真彩浅色（浅蓝 `(200,220,255)` 极差 55 仍填）。真机重渲染：白底还原白、仅真彩 banner 填色。

**教训**：「还原原文」≠「复刻照片」——采样统计量会把**拍摄链路的系统性偏差**（白平衡 / 曝光 / 色偏）
一并搬进结果。凡「从照片采颜色 / 亮度」的特征，须在采样前 / 后做一次**拍摄畸变归一化**（白平衡是最常见的一项）。

## Epic E：源图 `data-page` 锚点从 `<img>` 移到外层 wrapper，破坏按 data-page 取 img 的测试

现象（Epic E E3）：为承载 bbox 高亮 overlay，`SourceImageList` 把每张 `<img>` 包进
`.source-image-cell`（`position:relative`），并把 `data-page` 从 `<img>` **移到外层 cell div**。
`CodeViewer.test.tsx` 原断言 `.code-source-images-list [data-page="X"]` 取到的元素有 `alt` 属性
（旧结构 data-page 在 img 上），结构变更后该选择器命中的是 cell div（无 `alt`）→ `getAttribute("alt")` 返回 null 失败。
per-file lint/tsc hook 看不出（跨文件、运行期 DOM 断言），全量 `npx vitest run` 才暴露。

处理策略：
- 结构变更后，**按 data-page 取的是锚点容器，不再是图片本身**；要图片标识改查内层 `[data-page="X"] img` 的 `alt`。
- scroll-sync 仍按 `[data-page]` 定位：cell 紧裹 img、垂直 offsetTop 等价，锚点数量不变，**零回归**（勿在 cell 与 img 上同时打 data-page，否则双锚点扰乱连续映射）。
- **教训**：改动共享底层组件（`SourceImageList` 被文档+代码模式共用）的 DOM 结构后，必须跑**全量**前端测试，不能只信 per-file hook。

## 前端 `unicorn/no-useless-undefined`：箭头/回调里禁 `return undefined`，函数声明里放行

现象（Epic E E3）：在 `useMemo(() => { if (x) return undefined; ... })` 这类**箭头回调**里写
`return undefined` 被 `unicorn/no-useless-undefined` 判错；但同样的 `return undefined` 写在**具名函数声明**
（如 `function computeBlockHighlight(): T | undefined { if (...) return undefined; }`）里却放行。
直接把 `undefined` 当实参传（`fn(LAYOUT, undefined)`）也被该规则判为「useless」。

处理策略：
- 需要早返回 `undefined` 的逻辑，抽成**具名函数声明**（顺带更可单测）；箭头/memo 只调用它。
- 传 `undefined` 实参时改用具名变量（`const noCursor: T | undefined = undefined; fn(a, noCursor)`），
  或对可选参数直接省略（`fn(a)`）。
- 此约定与 codebase 既有写法一致（既有代码用三元 `cond ? undefined : val` 而非 `return undefined` 语句）。

## 前端 lint：`Element.textContent` 非空 + `unicorn/no-null` 拿真实 null 的写法

现象（Epic E E4，#88）：
- `block.textContent ?? ""` 被 `@typescript-eslint/no-unnecessary-condition` 判错——本项目 DOM 类型里
  `Element.textContent` 推断为 `string`（非 `string | null`），`?? ""` 左侧不可能为空 → 多余。
  对 `Element`（非裸 `Node`）直接 `block.textContent.trim()` 即可（Element 的 textContent 运行期恒为字符串）。
- 单测里要传「运行期 null」给入参（如模拟 `e.target` 为 null）时，**禁止写 `null` 字面量**
  （`unicorn/no-null`），也别用 `x ?? null` 把 `undefined` 转 null（同样判错）。

处理策略：
- 取真实 null 用 `container.querySelector(".does-not-exist")`（落空返回真 `null`，类型 `Element | null`），
  既覆盖 null 运行期路径，又不写字面量。
- 纯函数入参若既可能 null 又可能 undefined，签名直接放宽到 `Element | null | undefined`，
  调用侧（`querySelector` 返回 `Element|null`、`at(-1)` 返回 `Element|undefined`）都能直传，免去 `?? null` 转换。

## 光标高亮在 PPT 任务上不亮：是「文档模式特性 + PPT 坐标系」而非缺陷（#90）

现象：用户在 PPT 模式任务里把光标放文档上，右侧原图不出现 bbox 高亮框。

根因（排查链）：
- 该任务 `ppt.enable=true, rectify=true`（DB `tasks.ppt` 字段、`.rectified/` 目录、`*_after_OCR` 可佐证）。
- E3/E4 高亮是**纯文档模式**：只读 `.layout.json`（`_write_doc_layout_sidecar` 仅在 `_finalize_single_doc`
  调用），PPT 模式只落 `.ppt_layout.json` → `/layout` 404 → 前端 fail-safe 不高亮。
- 即便有数据，PPT bbox 在**矫正图 `_after.jpg`** 坐标系，源图栏却显**原图**（透视矫正后长宽比已变）→ 不对齐。

处理：#90 让 `/layout` 在 `.layout.json` 缺失时回退读 `.ppt_layout.json`（含 filename/image_size/regions），
置 `rectified=true`；前端据此把源图栏改显矫正图 `_after.jpg`（坐标系对齐）。**现有 PPT 任务零重跑即可高亮**。

排查教训：报「功能不工作」先确认**被测任务的模式/配置**（查 DB `tasks` 行 + output_dir 里落了哪种
sidecar），别假设是代码 bbox bug——很多「不工作」是数据/模式不匹配（旧任务无 sidecar、PPT vs 文档）。

## 前端 zod `.default()` 让 `z.infer` 类型字段变**必填**（输出类型）

现象（#90）：`LayoutPayloadSchema` 加 `rectified: z.boolean().default(false)` 后，`type LayoutPayload =
z.infer<...>` 的 `rectified` 是**必填** `boolean`（zod 的 output 类型含默认值后的字段），导致测试里
手写的 `LayoutPayload` 字面量（缺 `rectified`）`tsc -b` 报 TS2741。per-file hook 的逐文件 tsc 看不出
（错在**别的**测试文件引用该类型），全量 `npm run typecheck`(`tsc -b`) 才暴露。

处理：给所有手写该类型的测试 fixture 补上新字段（`rectified: false`）。生产代码不受影响——它走
`handleResponse`→zod 解析，`.default()` 在解析期补值，无需手写。

## 光标高亮框「非常不准」：OCR 前预处理坐标系不匹配（通用，#90 只解了 PPT）

现象：文档模式光标高亮框水平方向严重错位（左偏 + 拉宽），**没开 LLM 精修也错**（排除匹配问题）。

根因（`pipeline.py:2047`）：OCR 前任一预处理——PPT 透视矫正 / content_crop 正文裁剪（**默认开**）/
手动裁剪——后，`ocr_input` 是处理图，OCR 出的 `image_size`+`layout_regions.bbox` 在**处理图坐标系**，
但 `page.image_path` 被改回原图（marker/源图按原名匹配）。Epic E sidecar 落的就是处理图坐标，而
源图栏显示**原图** → bbox 与显示图坐标系不符。实测 content_crop：裁剪图 1418 宽、原图 2467 宽，
标题框画在 3%–81% 而实际 ~23%–68%，左偏 ~20% + 拉宽 1.74×。

排查关键证据：浏览器注入 device token（`~/.config/docrestore/device_token`，localStorage key
`docrestore_api_token`）打开真实任务，hover 块后 `evaluate` 抓 overlay 的 `style.left/width` +
`img.naturalWidth` 一比就实锤（naturalWidth=原图 2467 vs image_size=裁剪 1418）。

处理（§15）：把 #90 的「显处理图」机制**通用化**——`rectified`→`processed`、`rectified-image`→
`processed-image`（逐 variant 探 `.rectified/_after` + `.content_crop/_crop`）。`processed` 按
**探处理图目录是否有文件**统一判定；源图栏对处理页改显处理图、`onError` 回退原图（未处理页 bbox
本在原图系，逐页混合自洽）。**现有任务零重跑**（裁剪图/矫正图已在盘）。

教训：**任何「OCR 在变换后的图上跑、却把坐标当原图用」都会错位**。新增预处理（去畸变/裁剪/旋转）
时，要么把 bbox 变换回原图坐标，要么前端显示处理图——二选一，别让两个坐标系混着用。

## resume 缓存命中可能用残缺 `.layout.json` 覆盖首跑完整 sidecar（待跟踪）

来源：调研 Epic E #91（行级 bbox，已决定不做，见 `cursor-bbox-highlight.md` §18）时附带查清，**块级方案
也存在、非 #91 引入**，故单列跟踪。

现象/风险：`.layout.json` 只在**首跑** `_finalize_single_doc` 落盘（bbox 取自 OCR 期 `layout_regions`）。
resume 时若 OCR/精修缓存命中，`layout_regions` 不重建（VL 块坐标无持久化回读），部分 resume 路径可能以
残缺（甚至空）的 sidecar 覆盖首跑写好的完整 sidecar，导致 Epic E 高亮/版面全览在 resume 后失效或不全。

暂缓处理（未修）：优先级低于已闭环的块级功能。若将来修复，方向是 **resume 命中时跳过 sidecar 重写**
（保留首跑产物），或把 `layout_regions` 一并持久化以便 resume 回读重建。修前先复现：对同一任务先跑成功、
再触发 resume，比对 `.layout.json` 前后是否被截短/清空。

## localhost 请求被环境代理截获：curl 502 或 OCR worker `Connection error`

现象：`curl http://127.0.0.1:8000/...` 返回 `502 ... (Privoxy@localhost)`，但服务其实正常。
另一种表现是后端和 ppocr-server 都正常监听，但 Paddle worker 请求
`http://localhost:<port>/v1` 报 `Connection error`，server 完全收不到请求。根因相同：进程继承了
`http_proxy`/`https_proxy`，却没有 `NO_PROXY/no_proxy`，HTTP 客户端把 loopback 请求送进代理。

处理：本地 curl 加 `--noproxy '*'`；启动服务前同时设置
`NO_PROXY=no_proxy=localhost,127.0.0.1`，或从 runtime 环境移除这两个代理变量。只修 curl 不够，OCR
worker 也必须继承 loopback bypass。Playwright/浏览器可能使用自有网络栈，不能以其成功反证 worker
环境正确。生产 runtime 必须显式装配 bypass，不能依赖调用者 shell 恰好有 `NO_PROXY`。

## 错误处理：掩盖问题的兜底（landmine）批量整改（2026-06-29 审计）

现象 / 背景：
- 全量审计 343 个 `except` + 32 个 `suppress` + 55 个前端 `catch`，找出"掩盖问题的兜底"。
- 总评：项目错误处理底子不错（多数有日志 / 用 `PipelineResult.error`/`flags`/`quality_report`
  暴露失败 / PII 默认 fail-closed / 大量窄类型 except），地雷密度低。
- **唯一成体系反模式 = 输出/渲染链路的"静默数据丢失"**：产出"看似完整其实缺东西"的产物，
  只有服务端日志（或无日志），不进 `result.error`，用户无感。

根因（4 个真地雷，已修）：
- `output/renderer.py` `_copy_image`：源图缺失仍重写引用 → `document.md` 死图引用，零日志。
- `pipeline/render/pdf.py`：单页渲染 `except Exception` 吞编程 bug；缺页被 sentinel 永久缓存
  （`_read_sentinel` 只校 sha 不校 `rendered==expected_pages`）；调用方丢弃返回值缺页不进 error。
- `llm/base.py` `refine`/`final_refine`：`content or ""` 把模型空响应当成"成功精修成空文档"，
  小段还写进缓存污染 resume。
- `persistence/database.py` `_migrate_add_column`：`suppress(Exception)` 裹裸 ALTER，吞磁盘满/锁/语法错。

处理策略（**新代码必须遵守的四条**）：
1. **静默处补日志**：宽/窄 except 后若 `pass`/`continue`/`return 默认值`，至少 `logger.warning`
   （或 debug，视严重度），让失败可见。完全静默 = 缺陷，哪怕是窄类型。
2. **收窄 except 类型**：只兜可预期的运行/IO 异常（`OSError`/`ValueError`/库自有异常），别用宽
   `except Exception` 顺手吞掉 `KeyError`/`AttributeError`/`TypeError` 等编程 bug——它们应崩出来。
   构造对象（pydantic 等）尽量移出 try，避免校验 bug 被当成"读取失败"。
3. **丢弃的数据要透出**：被跳过/丢失的项收集进 `skipped`/`missing` 计数，透到 `result`/日志
   （范式见 `output/code_renderer.py` 的 `logger + skipped[]`）；产物层截断要在产物里留可见标记
   （如 xlsx 截断行）。
4. **区分"预期不适用"与"真实失败"**：前端 `catch` 用 `isNotFoundError`（`ApiError.httpStatus===404`）
   把 404（任务未完成/非代码模式）与 500/网络/解析错误分开——404 静默、其它 `console.error`，
   不能把请求失败伪装成"正常空态"或"无限处理中"。
5. **取消必须透传**：`suppress`/`except` 不要包含 `asyncio.CancelledError`；`gather(return_exceptions=True)`
   的结果若是 `CancelledError` 要 `raise` 而非当普通失败回退（项目约定"CancelledError 一路传播"）。
6. **安全边界 fail-closed 优先 / 至少可见**：出云 PII 闸口在云端 provider 无策略时记 warning
   （生产路径恒装策略，命中即接线 bug）；删除/清理失败不报成功（DB 删除失败返回错误，避免重启幽灵任务）；
   引用集合收集失败上抛让清理跳过本轮（fail-safe），不返回残缺集合误删在用目录。

提交：分支 `bugfix/error-handling-hardening`，A/B/C/D 四组 commit；门禁全绿。

遗留（建 issue 跟踪，未在本批改代码逻辑）：
- ~~**#95** `privacy/redactor.py` `_looks_like_name` 把含撇号/连字符的西文人名（O'Brien 等）整条丢弃~~
  → **已修（2026-06-30）**：收窄 `_MARKUP_CHARS` 剔除撇号/双引号，配 PII 召回/精度测试。详见
  「PII 含撇号/连字符西文人名漏脱出云（#95）」段。
- ~~**#96** VL 退本地 / PDF 缺页 降级未透到任务侧~~ → **已修**，详见「VL 退本地 / PDF 缺页 降级未透到任务侧（#96）」段。

## PPT 模式不应自动裁剪（§14.2 已回退）

现象：
- 用户反馈"PPT 模式任务（如 121528c1）自动裁掉了几张幻灯图，记得 PPT 没有前置裁剪"。

根因：
- 2026-06-25 §14.2 曾有意把文档模式的正文自动裁剪（content_crop）扩到 PPT（透视矫正后串联裁剪），
  PPT 从 `skip_content_crop` 移出。屏摄幻灯无固定正文列，矫正后再自动裁会误伤图文版式。

处理策略（2026-06-29 回退）：
- PPT 重新纳入 `skip_content_crop`（`skip = code_cfg.enable or ppt_cfg.enable or is_pdf_rendered_dir`），
  PPT 只做透视矫正、**不自动裁剪**；需要裁剪走手动框（任务级 `crop_boxes`，独占、模式无关）。
- 前端把透视矫正明确标成 PPT 专用自动预处理并提供任务级开关；不要再把它命名为正文自动裁剪。
- `_processed_source_variants` 移除链末 `_after_crop` 变体（PPT 不再产）。
- 回归测试 `tests/pipeline/test_ppt_content_crop_skip.py` 锁定：PPT 不产 `.content_crop`，文档模式同图作对照。
- 历史任务（如 121528c1）已落盘的 `.content_crop/*_after_crop.*` 是回退前产物，重跑该任务即不再裁剪。

## 代码模式 repair/audit 在大病态文件上不收敛卡死（#94）

现象：
- 代码模式 `rewrite` 任务在真实大 C++ 文件上长时间卡死（实测 12+ 分钟无进展、需手动 cancel）。
  `llm_timing.log` 显示对**同一文件**反复发 ~30s LLM 调用、`input_chars` 恒定，但始终不前进。
- `enable_refine=false` 或 `refine` 模式（行数守恒）不受影响。

根因（对抗式核验确认，非 issue 原假设的 repair↔audit 死循环）：
- `DiagnosticCodeRepairer.repair` 是**单趟**逐窗口循环（`for context in contexts`），每个窗口
  无条件发一次 ~30s LLM 调用 + 一次 g++ 重诊断，**窗口数无任何上限**。
- 病态 OCR 大文件产生大量 `syntax_dirty` 失败行 → `_merge_line_windows` 出十几~几十个窗口，
  串行跑就是十几分钟。`input_chars` 恒定是因为每个窗口 prompt 的大头是全文件共享的
  outline/diagnostics（一次算好、各窗口复用），局部行只占极小比例。
- 既有 `_CODE_REPAIR_LARGE_FILE_LINE_THRESHOLD=400` 守卫是 syntax_dirty `if` 之后的 `elif`，
  **对大+脏文件失效**（只挡 clean 大文件的 refine）。
- 附带：进度只在整文件修完才上报一次，且 4 个 code 模式进度键（codeLayout/codeGroup/
  codeRefine/codeRender）**从未进过前端 i18n**，UI 直接显示裸键字符串。

修复（`backend/docrestore/llm/code_repair.py` + `pipeline.py` + 前端 i18n）：
- **窗口预算上限** `_MAX_REPAIR_WINDOWS=12`：超限只处理前 N 个（已按 start_line 升序，
  不按严重度重排——重排会破坏 `_shift_range` 偏移不变量），其余窗口范围作为 `unresolved` 透出。
- **连续无改善早停** `_MAX_REPAIR_NO_IMPROVEMENT=3`：从第 1 个窗口起计、每落一个 patch 清零、
  `reject_diagnostic_worse` 与无 patch 同等计数；零落 patch 的病态文件约 3 窗口（~90s）即放弃回退。
- **超大文件熔断** `_MAX_REPAIR_CHARS=60000`：正文超限直接跳过、回退原文 + warning，失败行透出；
  `repair` 与 `audit` 共用同一闸口（`is_oversized_for_repair`），熔断后 audit 也不再发 LLM/跑 g++。
- **audit 防御封顶** `_MAX_AUDIT_PATCHES=24`（每 patch 一次 g++ 重诊断，封顶极端响应）。
- **逐窗口进度上报**：`repair(progress_cb=...)` → 新键 `progress.codeRepairWindow`，前端不再长时间停在
  「归类得到 N 个源文件」；同时补齐 4 个缺失 code 进度键到 zh-CN/en/zh-TW（TS 类型强制三语对齐）。
- 不埋雷：所有被跳过/早停/熔断的范围都进 `flags` + `unresolved`，让“哪段没修”可见。

测试：`tests/llm/test_code_repair.py::TestRepairConvergenceBounds`（早停 / 落 patch 清零 / 窗口预算 /
repair 与 audit 超大熔断 / progress_cb 逐窗上报，6 例）；既有 21 例无回归。

坑点：`radius=1` 时相邻窗口间隔须 ≥4 才不合并（`start <= 上一窗口 end+1` 即并），构造多窗口测试
用步长 4；步长 3 会塌成一个窗口导致预算上限测不到。

## VL 退本地 / PDF 缺页 降级未透到任务侧（#96）

背景：错误处理审计（#96）的两处 medium——已从「静默」改「记 warning」，但失败信号仍只在服务端
日志、未到任务 `result` / 前端，用户侧不可见。

根因（调查确认）：项目本有 `PipelineResult.warnings`「流程警告」字段，且已被段截断/缺口填补复用，
但**端到端断头**——从不写 DB、不进 `TaskResultResponse`、前端无渲染（write-only 死字段）；
`/ocr/status` 是前端唯一在轮询的引擎通道，但 VL 退本地后仍报 `pipeline=vl`，降级不可见。

修复（复用 `warnings` 通道 + `/ocr/status`，不改「降级不失败」）：
- **warnings 端到端接通**：`task_results` 加 `warnings` 列（`_migrate_add_column` 幂等迁移，
  JSON 数组）+ `ResultRow`/`_normalize_results`(五元组兼容三/四) + 两条 INSERT + `get_results`
  (`_parse_warnings_json` 防御解析) + `task_manager` 持久化/水合 + `TaskResultResponse.warnings`
  + `/result`·`/results` + 前端 `TaskResultResponseSchema.warnings`(zod default) + `DocCodePreview`
  琥珀色软横幅（区别 error 红色失败态）。**副作用**：既有静默的段截断/缺口 warning 现在也可见（不埋雷）。
- **案 1 VL 退本地**（引擎全局 + 任务级双通道）：`EngineManager._degraded_reason`
  （两 fallback 置 `vl_no_server_python`/`vl_server_python_missing`，起 server 顶部 + `_shutdown_current`
  清）→ `degraded_reason` property → `OCRStatusResponse` + `/ocr/status` → 前端徽章提示（建任务前
  即可见、可先修配置）；任务侧由生产者在**本任务 `ensure()` 时刻同步捕获**原因码到 `degraded_sink`
  （`_switch_lock` 已序列化、读写间无 await），经 `_engine_degraded_warnings(reason)` 在 `_stream_pipeline`
  末追加到任务 `warnings`（doc/ppt/code 统一一处）。**绝不在结果汇总处读引擎全局 live 标志**——
  review 抓到：并发混模式任务会互改全局 `degraded_reason`，导致 code 任务误报 VL 降级（false positive）
  或 VL 任务的降级被并发任务 `_shutdown_current` 清掉而漏报（false negative，恰好打回 #96 要治的静默降级）。
- **案 2 PDF 缺页**（按文档）：`render_pdf_to_dir` 返回 `PdfRenderResult(rendered, expected)`；
  `_expand_pdfs` 回传缺页 map（按 `doc_dir`：单 PDF=""、多 PDF=stem）；`process_tree` 用
  `_apply_pdf_missing_warnings` 注入到对应成功结果（坏页跳过仍出可用页、任务仍 COMPLETED）。

红线：降级**只进 `warnings`、绝不进 `error`**（`error` 非空会被 `task_manager` 翻成 FAILED）。
缓存命中即「上次渲染完整」（`_read_sentinel` 仅 `rendered==expected` 命中）→ 缓存路径 expected==rendered。

测试：DB warnings 往返 + 三/四/五元组兼容；EngineManager 两 fallback 置 degraded_reason；
`_apply_pdf_missing_warnings` 按 doc_dir 匹配 + `_engine_degraded_warnings`；/ocr/status 透 degraded_reason；
`render_pdf_to_dir` 返回 rendered/expected（截断不算缺页）。门禁后端 689 passed、前端 247 passed。

坑点：`render_pdf_to_dir` 返回类型从 `int` 改 `PdfRenderResult` NamedTuple，调用方/测试断言须改
`.rendered`（否则 `PdfRenderResult==int` 永假）；`/ocr/status` 测试 mock 须补 `degraded_reason` 字符串
（否则 MagicMock 属性触发 pydantic 校验失败）；前端无运行 dev server / 截图脚本，UI 验证靠 tsc +
数据流测试（软横幅 / 徽章为简单条件渲染）。

## PII 含撇号/连字符西文人名漏脱出云（#95）

背景：错误处理审计（2026-06-29）发现的 PII 召回缺陷，该批仅补"丢弃计数"可观测、过滤逻辑未改，单独立项。

根因（调查确认）：`privacy/redactor.py` 的 `_looks_like_name`（词表净化第二道闸）用 `_MARKUP_CHARS`
判定候选是否"像名字"，**该集含半角撇号 `'` 与双引号 `"`**。spaCy NER 会把 `O'Brien` / `d'Angelo`
正向判定为 PERSON 并以 `ent.text` 原样（含撇号）进 `EntityLexicon`；到替换层 `_looks_like_name`
因撇号命中 `_MARKUP_CHARS` 把整条候选丢弃 → **不脱敏、直接进送云文本**。问题在于把"markup 结构
字符"与"人名内合法标点"混为一谈：§A `split_protected` 落地后撇号已落自由文本、`_sub_in_free` 走词边界
本可安全替换，B2 这条丢弃比结构所需更宽，确定性放走一类真实西文人名出云，且漏替对用户不可见。

修复（收窄结构字符集，不改三重防护架构）：
- `_MARKUP_CHARS` 由 `/\<>${};'"()[]|=`` 收窄为 `/\<>${};()[]|=``——剔除 `'` 与 `"`（人名内合法标点），
  保留真结构字符。含撇号/连字符人名（`O'Brien`/`d'Angelo`/`Jean-Paul`）现进 `_sub_in_free`，纯 ASCII 走
  词边界精确替换（`(?<![0-9A-Za-z])…(?![0-9A-Za-z])`，不吃词内子串）。
- overredaction 防护不退化：`;'>kcat` 这类碎片仍因 `;`/`>` 被丢弃；`\mu`（含 `\`）、`L)-aspartate`（含 `)`）、
  文件名（扩展名规则）、整句（长度）、数字串（字母占比）均不受影响。

测试（`tests/privacy/test_redactor.py`）：`_looks_like_name` 放行 `O'Brien`/`d'Angelo`/`Jean-Paul`/`Smith & Co`、
仍丢弃 `;>cell`/`a<b`/`L)-aspartate`/`\mu`；端到端 `apply_lexicon` 断言含撇号人名/带 `&` 机构名在出云文本
被脱敏、缩写词（`don't`，不在词表）不被误替、`;'>kcat` 碎片仍不替。断言全部从入参派生（无写死数据集标识）。
门禁：privacy 115 passed。

红线/取舍：仍是"召回换精度"——若 NER 误把缩写词判为人名才会过脱敏，但词表只含 NER 正向判定项，
且安全边界（人名出云 false-negative）优先收窄。高危结构化 PII（手机/邮箱/证件/卡）走 `redact_structured_pii`
本不受此影响。

## 访问日志泄露明文 API Token + 前端缺 token 引导（token-leak-and-onboarding）

背景：用户反馈后端访问日志出现形如
`"GET /api/v1/tasks/<id>/source-images/x.JPG?token=<明文> HTTP/1.1" 200` 的行——
明文 API Token 被写进日志；同时自部署用户不清楚「缺 token 时去哪拿、怎么填」。

### 一、访问日志泄露明文 token

根因：`<img src>` / `<a href>` / WebSocket 这些浏览器无法设置 `Authorization` Header 的场景，
鉴权走 `?token=<token>` query param（`auth.require_auth` 的备选通道，前端 `appendTokenToUrl` 拼接）。
而 `start.sh` 仅 `--log-level info` 启动 uvicorn，**未配 log filter**，uvicorn 原样打印请求行
（含 query string），token 即配对密钥被明文落两类日志（等同泄露）：HTTP 走 `uvicorn.access`
（`'%s - "%s %s HTTP/%s" %d'`，URL 在 args[2]），**WebSocket 握手走 `uvicorn.error`**
（`'%s - "WebSocket %s" [accepted]'`，URL 在 args[1]）——后者最初被漏掉，由对抗式审计补出。

修复（脱敏 filter，不动鉴权链路）：新增 `backend/docrestore/api/log_redaction.py`，在
`uvicorn.access` **与 `uvicorn.error`** 两个 logger 上各挂 `AccessLogTokenRedactor`
（`logging.Filter`），在 record 进 formatter 前**遍历 `args` 所有字符串项**逐一把
`token`/`api_token`/`access_token` 值正则替换成 `<redacted>`（保留参数名便于排错）。
`create_app` 早期幂等 `install_access_log_redaction()`（uvicorn 已先 configure_logging 配好两 logger）。
query param 鉴权本身照常解析，零行为变化。

坑点：① WS 握手日志走 `uvicorn.error` 而非 `uvicorn.access`，URL 在 args[1] 不是 args[2]——
故 filter 不能写死下标，须遍历 args（顺带消除 uvicorn 改 record 结构后静默失效的隐患，
新增 `AccessFormatter` 集成测试锁定契约）。② 前置 `[?&]` 锚点确保只动 query 参数、不误伤自由文本
里的 "token=" 子串；filter 恒返回 True（只改写不丢弃）；args 为空时退回扫 msg 兜底。
③ 已知限制（低危）：只识别字面 key 拼写，百分号编码 key（如 `%74oken=`）不脱敏——正常前端恒发
字面 `?token=`，构造此类请求只泄露攻击者自己已持有的 token。

### 二、前端缺 token 引导

根因：服务默认自动生成 device token 落地 `~/.config/docrestore/device_token`（0600），
`start.sh` 不回显 token 值（安全），用户不知从何获取；前端 401 只弹通用「缺少或无效的 API Token」，
无获取指引；且 insecure 无鉴权模式下也无从判断是否真需要 token。

修复：
- 后端新增**免鉴权** `GET /api/v1/auth/info`（挂 health_router），返回
  `{auth_required, token_source}`（**绝不含 token 值**）。`auth.py` 记录 `_TOKEN_SOURCE`
  （env / device_file / insecure / unknown）+ `is_auth_required()` / `current_token_source()` getter。
  device_file 分支启动日志补「`cat <路径>` 获取 + 填前端」操作指引（只打印路径不打印值）。
- 前端 `useAuthStatus` 拉 `/auth/info` + 读本地 token 派生 `needsToken`（服务要求 token 且本地无 token）；
  `MissingTokenBanner` 顶部横幅提示去设置（insecure 不弹，避免误报）；`TokenSettings` 按 `token_source`
  定制「如何获取 Token」步骤（device_file → `cat ~/.config/docrestore/device_token`；env → 向部署者索取）；
  `errors.api.unauthorized` 文案改为可操作（指向「API Token 设置」）。三语 i18n 同步。

红线：`/auth/info` 与启动日志**只暴露 token 来源/路径、绝不暴露 token 值**；`needsToken` 仅在
`auth_required===true` 且本地无 token 时为真，`/auth/info` 拉取失败（authRequired=undefined）不弹横幅。

测试：后端 `test_log_redaction.py`（脱敏 + 幂等安装）+ `test_auth.py` 扩（source 解析 + `/auth/info`
免鉴权可读且不含 token 值）；前端 `MissingTokenBanner` / `TokenSettings`（按来源定制指引）/ `useAuthStatus`
（needsToken 派生 4 路）/ `getAuthInfo`（zod 校验）。

## mypy --strict 在 numpy stub 上硬 abort（已修复 2026-07-10）

背景：接入 CI（`.github/workflows/ci.yml`）前跑 `bash scripts/check_quality.sh` 复检，
`mypy --strict` 在检查任何业务代码之前就整体报错退出：

```
numpy/__init__.pyi:737: error: Type statement is only supported in Python 3.12 and greater  [syntax]
Found 1 error in 1 file (errors prevented further checking)
```

根因：本机 numpy 2.5.0 的内置 stub（`__init__.pyi`）用了 PEP 695 `type X = ...` 语法；
而 `pyproject.toml` 的 `[tool.mypy] python_version = "3.11"` 让 mypy 按 3.11 语法解析所有
stub，PEP 695 语句直接触发解析期硬错误（不是普通类型错误，`ignore_errors`/`follow_imports = skip`
都拦不住，因为失败发生在把 `.pyi` 解析成 AST 这一步，早于任何per-module 规则生效）。

排查过的无效方案：`[mypy-numpy.*] ignore_errors = true`（同样拦不住解析期错误）；
`[mypy-numpy] follow_imports = skip`（对 `import numpy as np` 这种直接导入无效，
只影响被间接 import 的模块）。

修复：`python_version` 改成 `"3.12"`（本机实际开发环境 `envs/docrestore` 就是
Python 3.12.13，`requires-python = ">=3.11"` 只是允许的下限、并未被本地或 CI 实测验证过，
`python_version` 只影响 mypy 自身的类型检查假设，不影响 `requires-python` 声明的运行时下限，
也不影响 CI 里实际跑代码的解释器版本）。改完本地 `mypy --strict` **98 个源文件全绿**，
之前被 abort 挡住、从未被真正检查过的文件也一并过了。

**Linux runtime 后续更新（2026-08-12）**：runtime stager 已把 production control ABI 固定为
Python 3.12，但 CI Quality lane 仍停在 3.11。fixture 会从 pytest 解释器的已安装 distribution 重打
`pydantic-core`，于是生成 `cp311` wheel 后交给固定 3.12 control 安装，门禁正确拒绝，却让 CI 在进入
业务断言前失败。Quality lane 现对齐 Python 3.12；另保留 Python 3.11 backend compatibility lane。
该 lane 仍运行完整 `test_dependencies.py` 和 staging 的其余门禁，只让五项必须把当前解释器 native
wheel 安装进固定 3.12 control 的完整构建用例按 `cache_tag` 明确 skip，继续为
`requires-python >=3.11` 的应用与非 ABI 专属边界提供真实执行证据，不能用伪造 native wheel tag
代替兼容性。
同轮确认 GitHub runner 预装的 `python-is-python3` 会增加 `/usr/bin/python` alias；CPython 按 venv
launcher basename 优先选中该路径，使 `sys._base_executable` 偏离冻结的 `/usr/bin/python3`。两个 CI
lane 都先移除该 alias，并断言 `/usr/bin/python3 -> python3.12` 与版本化 executable 存在，而不是把
隐式路径加入 allowlist；production 继续复核终端 hash/size/mode、stdlib 与 ELF 身份，未放宽 rootfs
边界。

**2026-11-28 runner 漂移**：`ubuntu-latest` 切换到 Ubuntu 26.04 后，PR #142 的 Quality 和 Python
3.11 lane 在上述系统 Python 3.12 契约检查处失败，尚未进入依赖安装或测试。两个 lane 固定使用
`ubuntu-24.04`，保留原有路径及 alias 断言；其他不依赖该契约的 lane 不变。固定 runner 版本是选择
匹配的系统基线，不代替 CI 实际运行与最终 production rootfs 验收。

## 本机质量脚本曾混合不同 checkout 的源码与发行身份（已根修 2026-09-01）

**历史现象**：2026-07-10 至 2026-08-31，直接运行 `bash scripts/check_quality.sh` 时，末尾裸
`pytest --tb=short` 可能在收集阶段对多个较新模块（如 `docrestore.output.block_geo_match`、
`docrestore.output.doc_meta_sidecar`、`docrestore.ocr.hardware_profile`）报 `ModuleNotFoundError`，或从
`docrestore.pipeline.render` 导入较新符号（`PptxIngestUnavailable` 等）时报 `ImportError`。

**根因与反复性**：conda `envs/docrestore` 环境里的 editable 安装曾实际指向另一个旧 checkout，而旧质量
脚本只调用 PATH 中的 `pytest`，没有把“必须验证当前 checkout”编码为入口不变量；多轮任务在命令行临时加
`PYTHONPATH=backend` 取得真实信号，却没有修正统一入口，所以同一污染被反复遇到。提交 `121db4e` 把绝对
`$ROOT/backend` 放到 `PYTHONPATH` 首位，解决了 module source 解析；其说明又因依附于后来撤销的 WIT-03
批次而没有及时回写本条原始 owner，这是第一次台账漂移。

2026-09-01 的后续 review 证明该根修仍不完整：`PYTHONPATH` 只改变 `import docrestore` 的 source lookup，
不会改变 `importlib.metadata.distribution/version("docrestore")` 或 distribution 提供的 console entry points。
实测可同时出现 `docrestore.__file__` 来自当前 `backend`，但 PEP 610 `direct_url.json` 仍指向旧 checkout、
distribution version 恰好同值且当前声明的 `runtime-host` entry point 缺失。`runtime/manifest.py`、`api/app.py`
和包装测试因而可能在当前代码上读取旧发行身份。反复根因是把 Python package identity 错误简化成单一 import
path；实际上 source finder 与 distribution metadata 是两套独立解析面，版本碰巧相等也不能证明同源。

**根因修复与当前规则**：`scripts/check_python_checkout.py` 现在联合校验四项不变量：module 必须精确来自当前
`backend/docrestore/__init__.py`；active distribution 必须以 PEP 610 editable origin 指向当前 checkout；
distribution name/version 必须与当前 `pyproject.toml` 相同；其 `console_scripts` 必须与
`project.scripts` 精确一致。`scripts/check_quality.sh` 在同一个置顶 `PYTHONPATH` 和同一个 `python3` 下先执行
该 preflight，只有全部同源才运行 pytest；不一致时 fail-loud、给出对该解释器重新 editable install 的命令，
且禁止继续产出可被误读的混合环境测试结果。CI 已有 `pip install -e ".[dev]"`，满足同一入口契约。本条不再
允许忽略统一质量脚本的 preflight 或 pytest 失败；source、metadata、version、entry point 任一漂移都属于
门禁回归。

**相关但独立的 2026-08-24 测试隔离边界（仍有效）**：`PYTHONPATH` 会被 production watchdog 使用的
`python -I` 主动忽略，
因此真实 watchdog/ownership 回归不能再假设父测试解释器的 editable 安装指向当前 checkout。相关测试
统一把当前 `backend/docrestore` 投影到一次性 control venv，再以该解释器启动 watchdog/target；这样旧
editable 既不会制造 `ModuleNotFoundError` 假失败，也不会让另一 checkout 的旧代码产生假通过。

**相关但独立的 2026-08-24 benchmark 复测边界（仍有效）**：同一机器状态还会影响
`scripts/bench_ocr.py`。该脚本只把当前
`backend` 插入父进程 `sys.path`；`PosixProcessSupervisor` 随后以父进程 `sys.executable -I -m
docrestore.supervisor.watchdog` 启动隔离 watchdog，仍会读旧 editable 安装。复用 2026-07-31 的原命令时，
因此在 ppocr-server 启动前 fail-loud 为 `ModuleNotFoundError: docrestore.supervisor`，没有产生可比较的
GPU 数据。当前本机复测通过一次性 `system_site_packages=True` control venv 投影当前包完成，不改写全局
conda 环境。后续 benchmark runner 应在启动 GPU 前验证隔离解释器实际导入路径，或显式接收/构造已安装
当前包的 control interpreter；在此之前不能把父进程能导入当前 checkout 当成 benchmark 可运行证据。

## 持久层写路径零 rollback，半开事务被下一写者连带提交（#18，已修复 2026-07-13）

现象：
- 共享单连接（#41 写锁串行化）下，所有写方法在 `execute` 与 `commit` 之间发生异常或协程被 cancel 时无任何 `rollback`（全文件零 rollback）。
- `complete_task_with_results` 的 `UPDATE(status=completed)` 已执行、`executemany(结果)` 抛错（磁盘满 / IO 错 / 外键失败）→ 未提交的 UPDATE 残留在连接上，被随后 `update_status(另一任务)` 的 `commit()` 连带提交 → `tasks` 行呈 completed 但 `task_results` 为空的不可恢复终态，且污染跨任务事务边界。#15 的原子写只解决“两次 commit 之间崩溃”，未覆盖“语句级失败不回滚”。

处理策略：
- `database` 新增 `_write_txn` async 上下文管理器：锁内执行 → 正常收尾 `commit`；`except BaseException` 兜住普通异常与 `CancelledError` 两条路径统一 `rollback` 后重抛（取消路径尽力而为，`suppress(Exception)` 不吞二次取消）。5 个运行时写方法（insert_task / update_status / insert_results / complete_task_with_results / delete_task）全部改走它。
- `task_manager._persist_results` 落库失败不再退化成“只写 failed 状态、不写 results”（那正是要消灭的不可恢复态）：DB 行经回滚保持非终态，重启 `_recover_interrupted` 安全恢复为 failed；日志升级为说明降级后果。
- 回归：`tests/persistence/test_database.py::test_write_failure_rolls_back_no_cross_writer_leak`（`executemany` 抛 `OperationalError` 后断言 ①任务状态不变 ②无关写者 commit 不携带半开事务，独立连接只读已提交快照判定）。

## delete_task/cleanup 误删 resume 共享的 output_dir（#20，已修复 2026-07-13）

现象：
- `delete_task`/`cleanup_tasks` 只校验被删任务自身状态就 `rmtree(output_dir)`，不检查该目录是否正被 resume 出的任务共享。
- 失败任务 A 被『继续』出任务 B（`resume_task` 复用 `A.output_dir`）→ 删除 A（或一键清理 failed）→ 连根删掉 B 仍在用的工作目录（B 可 PROCESSING，或已 COMPLETED 且含用户手工编辑产物，B 仍显示 COMPLETED 但资产 404）。双击『继续』还会产生两个共享同一 output_dir 的并发任务互相覆写。

处理策略：
- `delete_task` 先摘除本任务记录（内存 + DB）再判断引用，最后才 rmtree——摘除在前关闭“删除中途又被 resume 复用”竞态窗口。新增 `_output_dir_referenced`（内存 + DB 全状态扫描；DB 失败 fail-safe 返回 True 保留目录），仅当目录不再被任何任务引用才 rmtree，镜像 `collect_referenced_image_dirs` 对 `image_dir` 的引用保护。
- `resume_task` 防双击：把“in-memory active(pending/processing) 检查 + create_task”放进同一把 `self._lock` 内原子完成（活跃任务只存在于内存，重启后 `_recover_interrupted` 复原为 failed，故只需扫内存；create_task 同步不 await）。
- 回归：`tests/pipeline/test_task_manager.py::TestDeleteTaskSharedOutputDir`（3 条：PROCESSING/COMPLETED 共享保留、引用计数删最后一个才 rmtree）+ `TestResumeDoubleClick`（顺序 + 并发 gather 各 1 条）。

## 上传同名文件静默覆盖并谎报成功（#21，已修复 2026-07-13）

现象：
- 同会话上传两个同名文件（不传 paths），`_resolve_upload_target` 返回相同 target，`aiofiles.open('wb')` 无声截断覆盖第一份，但响应仍报两个 uploaded、留两条指向同一路径的记录；删除其一 unlink 共享文件，另一条记录预览 404。
- 加重变体：同名第二份超限时，`open('wb')` 已截断第一份、`unlink` 再把它整份删掉——第一份已成功文件被连带销毁。

处理策略：
- 新增 `_dedupe_relpath`（镜像服务器 stage 路径的 `_allocate_link_name`）：`rel_path` 已占用时对**文件名**追加 `_1`/`_2` 后缀、保留目录前缀。`upload_files` 维护 `used_relpaths`（跨请求=已存文件；批内=本轮成功文件，循环串行成功即登记），逐份写盘前消解。
- 各文件 target 消解后互不相同，超限第二份的 `unlink` 只删自己的 target，不再连带删第一份——加重变体一并修复。
- 回归：`tests/api/test_upload.py::TestUploadSameNameConflict`（4 条：同请求两同名内容各存 / 删其一另一可预览 / 跨请求去重 / 超限第二份不毁第一份）。

## 流式分段 overlap 在非 LLM 路径直达成品造成段边界重复（#19，已修复 2026-07-13）

现象：
- `StreamSegmentExtractor._compose_with_overlap` 把上一段末 N 行（默认 5）前置拼进本段文本，设计意图为"由 LLM 精修时去重"。但非 LLM 路径——refiner=None（enable_refine=False 一级开关）/ 段级精修抛异常回退原文 / 熔断 OPEN fail-fast / PII 实体检测失败 block_cloud——原样返回段文本，`_reassemble` 纯 `"\n".join` 拼接，最终 `document.md` 每个段边界重复约 N 行，无任何程序化机制移除。
- LLM 正常路径也仅靠模型自发去重：`RefineContext.overlap_before` 恒为空字符串，系统提示从未告知模型"段首这 N 行是与上一段重复的 overlap"。

处理策略：
- `segmenter.py` 新增只读属性 `last_overlap_lines`，暴露最近一次 `try_extract`/`extract_remaining` 组合进段首的 backward overlap 行数（`_compose_with_overlap` 更新、`reset` 清零）。不改动 2-tuple 返回签名，既有约 10 处解包测试保持兼容。
- `pipeline.py` 新增纯函数 `_split_overlap_head(text, n)`：按前 N 个换行把段首 overlap 与正文切开，不依赖 overlap 内容匹配（对脱敏后文本稳定，脱敏不增删换行）；`n<=0` 或段不足 N 行有明确退化语义（后者整段视作 overlap、正文空，避免把正文误当 overlap 漏切）。
- `_refine_segment_with_cache` 新增 `overlap_lines` 参数：refiner=None / 精修异常回退时返回**剥除段首 overlap 的正文**，消除段边界重复；LLM 路径把段首 overlap 作为 `overlap_before` 定位串传入 `RefineContext` 告知模型去重（系统提示 prompts.py:101-103 早已支持该字段）。overlap 在 redact **之后**按行数切分——PII 与 overlap_before 一致脱敏无泄漏；缓存键仍用完整 text（含 overlap），resume 命中行为不变。流式循环 / 尾段两处调用点在提取后立即捕获 `last_overlap_lines` 传入（下一次提取会覆盖）。
- 伴生 RateController 冷启动（enable_refine=False 时 L* 停在 1500、段更密）：修复后段边界不再重复，"段更密"变无害，故未改 warmup，留后续可选优化。
- 回归：`tests/pipeline/test_stream_overlap_dedup.py`（13 条）——`_split_overlap_head` 边界 + refiner=None/异常回退剥除 + LLM 路径 overlap_before + 端到端真实 `StreamSegmentExtractor`+refiner=None 多段文档 reassemble 后内容行多重集 == 输入（断言从输入派生），对照旧行为断言逐行重复证明修复承载。前后对照（60 行唯一内容、target=800、overlap=5）：旧 75 行 (重复 15) → 新 60 行 (重复 0)。

## 前端 vitest 测试从未被任何质量门禁执行（#23，已修复 2026-07-13）

现象：
- `frontend/package.json` 无 `test` 脚本；`check_quality.sh` 前端只跑 typecheck+lint；CI quality job 只调 check_quality.sh；pre-commit 仅 frontend-tsc/frontend-eslint。→ `frontend/tests/` 36 个 vitest 文件（287 用例）从未被自动门禁执行，类型正确的行为回归可全绿合入（曾真实发生：CodeViewer.test.tsx 因 DOM 结构变更失败，全靠手动 `npx vitest run` 才拦住）。

处理策略：
- `frontend/package.json` scripts 增 `"test": "vitest run"`。
- `scripts/check_quality.sh` 前端环节在 typecheck+lint 后增 `npm --prefix frontend run test`（CI quality job 只调该脚本，经此自动覆盖）。
- `.pre-commit-config.yaml` 新增 `frontend-vitest` local hook（`files: ^frontend/.*\.(ts|tsx|js|jsx)$`，前端源/测试变更触发全量 vitest）。
- CLAUDE.md/AGENTS.md 门禁链路描述同步补 vitest。现存 287 用例全绿，无需先修。
- 连带自然修正：deployment.md 教用户 `cd frontend && npm test` 此前必报 Missing script，现有效。

## require_ocr_data 依赖测试在无 GPU 门禁环境永久 skip、零回归保护（#24，已修复 2026-07-13）

现象：
- 19 条依赖 `require_ocr_data` 的测试（WS 进度契约 3 / result_delivery 含 assets 路径穿越安全断言 2 / routes 4 / pipeline e2e 7 / integration 3）在无 GPU、且未入库 `_OCR` fixture 的门禁环境永久 skip（`ocr_data_dir` 恒 None）。裸 pytest 只汇总"47 skipped"，安全/契约/e2e 断言零执行却被 CI 全绿掩盖，产生虚假安全感。

处理策略：
- 取向：真跑这 19 条需把 `_OCR` fixture 绑定当前 `./test_images` 的 stem（违反红线"禁止写死数据集标识符"）或自带独立 fixture 数据集（较大改造，issue 明确"需用户确认取向"），故落 acceptance 第二支"醒目呈现 skip 原因与数量 + 数量告警"，fixture 数据集取向留用户决策。
- `tests/conftest.py` 统一 skip 理由为常量 `OCR_DATA_SKIP_REASON`（单一真相源，避免统计钩子字符串漂移）；新增 session 钩子：`pytest_runtest_logreport` 去重收集该类 skip、`pytest_terminal_summary` 打醒目红色横幅（数量+理由+逐条 nodeid+"CI 全绿不代表这些路径已验证"）、`pytest_sessionfinish` 在数量 > 基线时判 session 失败。
- 数量告警默认启用：`OCR_SKIP_BASELINE=19`（当前门禁基线），`DOCRESTORE_OCR_SKIP_MAX` 可覆盖、非法回退基线；GPU 环境真跑 count=0 不触发。新增缺 fixture 用例使 count>19 → 本地与 CI 同时转红，迫使补 fixture 或显式上调基线（可见确认），防零覆盖面无声扩大。
- 回归：`tests/test_ocr_skip_guard.py`（7 条：上限解析 env 覆盖/非法回退/基线正整数 + skip 理由三元组提取）+ 守卫三态实证（无 env→19/19 exit0、=19→exit0、=18→exit1）。

## "静默吞失败/假成功"红线违规成批修复（#25，已修复 2026-07-13，4 处）

现象与处理：
- **代码模式部分页缺行级 OCR 静默丢失**：缺 text_lines 的页（其它页正常）仅 `logger.warning`+`continue`，成品 files/ 缺整页代码而任务 COMPLETED、结果侧零信号。→ `pipeline.py` 抽 `_code_result_warnings`，`missing_line_pages` 非空追加 `PipelineWarning("code_pages_missing_lines", {count,pages})` 进 result.warnings（DB 落盘 + zh-CN/en/zh-TW i18n 软提示）。
- **OCR 缓存命中不校验非空**：`if result_mmd.exists()` 仅判存在即复用，空 result.mmd（模糊/过暗/worker 崩溃残留）当成功页永久固化。→ `paddle_ocr.py` 缓存命中先 load 再校验 `raw_text.strip()`，空则不复用、告警后重新 OCR；新鲜 OCR 空结果也留痕告警。
- **新任务持久化 fire-and-forget + UPDATE 不校验 rowcount**：INSERT 失败仅 logger.exception 无用户信号，UPDATE 对缺失行静默 no-op。→ `database.py` 两处 UPDATE 校验 `cursor.rowcount==0` 留痕；`_persist_new_task` INSERT 失败把失败挂到内存 `task.error`（get_task 内存态对用户可见），不改 status 避免与 run_task 抢改。
- **前端空 catch 伪装失败为空态**：`listSourceImages().catch(()=>{})` 全静默、`getTaskLayout`/`getTaskCodeLayout` catch 吞非 404 真错误。→ `client.ts` 抽 `logUnexpectedError`（404 静默、其它 console.error），DocCodePreview 3 处 + CodeViewer 1 处统一走它。
- 回归：`tests/pipeline/test_silent_failure_25.py`（7）+ `tests/ocr/test_paddle_ocr.py`（2 缓存）+ `frontend/tests/api/logUnexpectedError.test.ts`（4）。

## 并发/资源生命周期红线成批修复（#26，已修复 2026-07-13，4 处）

现象与处理：
- **#26.1 vLLM 取消路径漏 SIGKILL 且提前脱管**：`EngineManager._stop_ppocr_server` 先 SIGTERM→`wait_for(proc.wait())`，超时才 SIGKILL；但 `_untrack_pgid(pid)` 写在 killpg **之前**，且关闭协程被 `cancel()` 时 `wait_for` 抛 `CancelledError` 未捕获会直接冒泡、跳过 SIGKILL 升级——一个无响应的 vLLM 进程组由此既脱离了 atexit/SIGHUP/PDEATHSIG 兜底名单（已 `_untrack_pgid`）、又没被 SIGKILL 收掉，独占 GPU 显存直到手动清。→ 捕获 `proc.pid` 局部量；新增 `except asyncio.CancelledError` 分支 `contextlib.suppress(ProcessLookupError, OSError)` 内 `os.killpg(pid, SIGKILL)` 后 `raise`（不吞取消）；`_untrack_pgid(pid)` + 清 `_ppocr_drain_tasks`/`_ppocr_server_proc` 全移进 `finally`（杀之后才脱管，符合并发规范"killpg → finally 清句柄"顺序）。回归 `tests/ocr/test_stop_ppocr_cancel_26.py`（2：取消路径断言 SIGKILL 在 untrack 之前 + 正常关闭 finally 仍 untrack 一次）。
- **#26.2 上传会话过期误删 + 写盘/清理并发孤儿**：`cleanup_expired_sessions` 按 `created_at` 判 TTL——分批/慢速上传（大量图片、弱网）跨过 1h 时，仍在写盘的会话目录被整个 rmtree；且清理与 `upload_files` 无互斥，rmtree 与 `aiofiles.open('wb')` 并发→半截文件/孤儿 + 事后预览 404。→ `UploadSession` 增 `last_activity`（`upload_files` 进出、`complete_upload` 均刷新）与 `active_uploads` 活跃计数（`upload_files` 入口 +1、`finally` -1）；`cleanup_expired_sessions` 过期集合改为 `active_uploads==0 且 (now-last_activity)>TTL`——进行中会话豁免、判定跟随真实活动而非创建时刻。回归 `tests/api/test_upload.py::TestUploadLifecycleGuards26`（3：created_at 老但 last_activity 新→不清 / active_uploads>0→跳过 / active_uploads==0 且 last_activity 超 TTL→正常清），另有 3 条既有清理测试同步补 `last_activity` 语义。
- **#26.3 task_id 碰撞双向无声串档**：`create_task` 用 `uuid.uuid4().hex[:8]`（32 位熵）作 task_id 且不校验唯一性，长期部署累积任务后碰撞不可忽略（≈1 万任务 ~1%）：碰撞时 `self._tasks[id]=task` 无声覆盖旧任务内存态，DB 主键冲突又让新任务的 `update_status`/`complete_task_with_results` 写到旧任务行——内存与 DB 双向串档、零信号。→ 抽 `_generate_task_id()`：`self._tasks` 启动即由 `load_persisted_tasks` 水合全部 DB 历史任务，是现成碰撞池，候选命中即重生成、`logger.warning` 留痕；连续 `_MAX_TASK_ID_ATTEMPTS=8` 次碰撞（几乎不可能）退到 `hex[:12]` 兜底并 `logger.error`，绝不覆盖。回归 `tests/pipeline/test_task_id_collision_26.py`（4：碰撞重生成 / 无碰撞取首候选 / 恒碰撞退 12 位 / create_task 不覆盖旧任务内存态）。
- **#26.4 WS 旧连接事件污染新任务界面**：`useTaskRunner.connectWs` 的 open/message/close 三个 handler 原只用组件级 `isMountedRef`（仅整个组件卸载时才 false）守卫。用户取消任务 `reset()` 回 idle、或快速切换任务新建连接后，旧 WS 连接的 message 仍会 `setProgresses` 污染新任务进度、旧 close 仍会跑 REST 终态确认把 UI 拉回旧任务的"处理失败"弹框——组件没卸载，isMounted 守不住。→ 抽两个纯谓词：`isConnectionLive(isMounted, currentWs, eventWs)`（=`isMounted && currentWs===eventWs`，wsRef 已被 cleanup/reset 清空或被新连接换走则本连接作废）用于 open/message/close 三处；`isPostCloseConfirmLive(isMounted, currentWs)`（=`isMounted && currentWs===undefined`，close handler 已把 wsRef 清 undefined，若确认期间新任务 connectWs 让 wsRef 重新赋值则放弃）用于 close 后的异步 REST 确认。回归 `frontend/tests/features/task/wsConnectionGuard.test.ts`（7：两谓词的存活/卸载/连接被换走/wsRef 清空各态）。

## 逻辑正确性缺陷成批修复（#27，已修复 2026-07-13，3 处）

现象与处理：
- **#27.1 熔断器告警订阅落在永不 OPEN 的裸 key breaker 上**：`pipeline.py:1355` 用原始 `llm_cfg.model` 调 `_subscribe_breaker`，注释明言"与 `_call_llm` 用同一 key"；但 `_call_llm` 的 breaker key 来自 `_build_kwargs` → `_normalize_model_id`（`llm/base.py:114-115`：api_base 非空且 model 头不在 `_LITELLM_KNOWN_PROVIDERS` 时返回 `openai/{model}`），而 `get_breaker`/`_endpoint_key` 不做任何归一，`"deepseek-v4-flash|base"` 与 `"openai/deepseek-v4-flash|base"` 是两个独立单例。`subscribe_open` 是实例级 listener、无全局广播，所有失败记录都走归一化 key 的 `_call_llm`——订阅的那个实例永不 OPEN，`llm_unavailable` 进度帧（唯一发射点）在"自定义 api_base + 非 provider/ 前缀模型名"（中转站/vLLM/DeepSeek/GLM，正是 `_normalize_model_id` 的目标场景）下永不可达，前端收不到"LLM 暂不可用已降级"提示。→ `_subscribe_breaker` 内 `get_breaker` 前复用同一个 `_normalize_model_id(model, api_base)` 归一（单一真相源，不复制归一逻辑），订阅与 `_call_llm` 落在同一 breaker 单例。回归 `tests/pipeline/test_breaker_subscribe_key_27.py`（2：订阅落在归一化 key breaker、打开它触发进度帧 + 反向对照裸 key 是另一 breaker 打开不触发；空 model 返回 no-op）。
- **#27.2 update_result_markdown 越界任意写**：`task_manager.py:812` 的写 sink 守卫（#62）只校验 `task.output_dir` 在受信工作根内，但 823/825 行实际写入目标是 DB 水合、从未校验的 `result.output_path` 及其同目录 sidecar（`with_name(ANCHORED_DOCUMENT_FILENAME)`）。`load_persisted_tasks` 直接 `Path(r.output_path)` 塞进 `PipelineResult`，全链路无 output_path vs 工作根的校验。同一威胁模型（known-issues #34：DB 篡改/历史越界行）下，篡改某行 `output_path=/home/user/.bashrc`、`status=completed`、`tasks.output_dir` 正常在根内 → `PUT /tasks/{id}/results/{i}` → output_dir 守卫通过 → 用户提交的 markdown 被写到任意路径。`delete_task` 对同类威胁在 rmtree 前做了对真实 sink 的二次校验，此处漏掉对等防线。→ `result = task.results[result_index]` 后补 `output_dir_within_root(str(result.output_path))` 二次校验（sidecar 与 output_path 共父目录，校验 output_path 即覆盖两者），越界记 `logger.warning` 并返回错误串拒写、不触碰磁盘。回归 `tests/pipeline/test_output_path_guard_27.py`（2：越界 output_path 拒写且 evil.md/sidecar 均不落盘；对照组根内 output_path 正常写入不误伤）。
- **#27.3 代码块内 `<...>` 被转义成实体、预览失真**：`frontend/src/features/task/markdown.ts:64` 的 `escapeNonHtmlTags` 正则只捕获并跳过数学公式区，对围栏代码块 / 行内代码无识别，代码块内 `<vector>`、`<String>` 不在 `ALLOWED_TAG_RE` 白名单会被替换为 `&lt;...&gt;`；react-markdown 按 CommonMark 规范把代码上下文里的实体当**字面文本**渲染（remark 先解析代码块、不经 rehype-raw），用户在预览看到 `#include &lt;vector&gt;`、`` `List&lt;String&gt;` ``，与实际内容不符（保存内容不受影响，仅预览失真；`architecture.md` 明确把"代码块"列为需保持的原文档结构，非刻意取舍）。→ 扩展受保护区间正则为 `/(```[\s\S]*?```|`[^`\n]*`|\$\$...\$\$|\$...\$)|<([^>]*)>/g`：把围栏代码块与行内代码排在 `<...>` 分支**之前**，扫描到代码区起始即整段吞掉、内部标签不再单独匹配；handler 对受保护区间原样返回。回归 `frontend/tests/features/task/markdown.test.ts` "跳过代码区（#27）"（5：围栏/行内代码内 `<...>` 保真、区外照常转义、块间标签照常转义、preprocessMarkdown 端到端 `<vector>` 不被转义）。

## 质量门禁缺口成批修复（#28，已修复 2026-07-13，3 处）

现象与处理：
- **#28.1 18 条测试引用从未入库的机器本地数据而永久 skip（死代码 + 红线违规）**：15 条依赖 `tests/fixtures/age8-probe-basic`（该目录从未提交 git，`docs/zh/progress.md` 明载"自始至终一次没跑过"）、2 条依赖 `.gitignore` 的 output/ spike 产物、1 条依赖 `test_images/PPT`，在 CI 与本机都零执行；且 `test_code_renderer.py`、`test_code_assembly.py`、`test_ide_meta_extract.py` 等写死数据集目录名 `age8-probe-basic`/`age8-spike`、stem `page06835`、大写后缀 `f"{stem}.JPG"`，违反 CLAUDE.md 测试红线"禁止写死数据集标识符、后缀大小写须兼容"。项目此前已因同一理由删除 `test_age8_e2e.py`（217 行/7 用例，用户确认），这 18 条是那轮漏网。→ 用户决策删除：用 anchor 定位逐块删除 8 个文件里的 spike/PPT 集成测试块（中间块删后接缝规整为 2 空行、EOF 块删到文件尾），保留同文件内的合成 fixture 单测（手工构造输入、断言从输入派生），并清理连带失效的 import/常量/docstring；链路产物级覆盖由自包含合成 fixture 的 `test_code_mode_e2e.py` + 109 条真跑单测承载。回归证据：8 文件删后 109 passed / 0 skipped，全量 skip 由 47 降至 29（减 18），OCR skip 仍 19/19 基线。
- **#28.2 CI 的 mypy --strict 只查 backend、与 pre-commit 覆盖面漂移**：`pyproject.toml` 的 `[tool.mypy] packages=["docrestore"]` 仅在命令行无文件参数时生效，`check_quality.sh` 裸跑 `mypy --strict` 实测只查 backend 98 文件；而 `.pre-commit-config.yaml` 的 mypy hook 是 `pass_filenames: true` + `files ^(backend|tests|scripts)/`，逐文件覆盖 tests/scripts。两套门禁检查集合不等——`--no-verify` 提交 / GitHub 网页编辑等 CI-only 路径可让 tests/scripts 的静态类型错误绿灯入库（CI pytest 只兜运行期错误）。→ `check_quality.sh` 改为 `mypy --strict backend tests scripts`（284 文件），并逐条消化暴露的类型错误：① `test_slide_rectify.py` 打乱点 `.astype(np.float32)` 对齐 `_order_corners` 入参；② `paddle_ocr_worker.py` 先把 `request.get("cpu_threads")` 绑到局部量再 `isinstance` 收窄后 `int()`（两次分开调用无法传递收窄）；③ `test_export_xlsx.py` 的 `_build_grid`/`_parse_tables` 从真源 `html_table` 导入而非 xlsx 的私有别名再导出，消除 `no-implicit-reexport`；④ python-pptx 装了 py.typed 但函数多半无标注，whole-project 模式报 `no-untyped-call`、逐文件模式当 Any，两模式漂移——把 pptx 单列 override `follow_imports=skip` 统一当 Any，无需散落 `type: ignore`。
- **#28.3 pre-commit typos entry 写死机器特定绝对路径**：`.pre-commit-config.yaml` 的 typos hook `entry: /usr/local/bin/typos/typos`——该布局（`/usr/local/bin/typos` 是解压目录、二进制在其内）仅当前开发机存在；CI（`sudo install ... /usr/local/bin/typos` 装成文件）与 cargo/brew 标准安装都把 typos 放 PATH 上的单文件，该路径不存在。其他协作者 `pre-commit install` 后提交时 typos hook 报 executable not found（非 skip，直接失败阻断提交），只能 `--no-verify` 连带绕过 mypy/ruff/secret-scan/commit-msg 全部门禁；与 `check_quality.sh` 用目录探测 + `command -v` 兼容两种布局的可移植意图不一致。→ 改 `entry: typos` 走 PATH 解析（CI/cargo/brew/本机 conda 都在 PATH 上），一行修复。

## 后端设计文档漂移成批更新（#29，已修复 2026-07-13，8 处）

现象：`docs/zh/backend/` 的 api.md / pipeline.md / data-models.md 多处与实现背离，且漂移点集中在对外 API 契约面，会误导集成方与运维（纯文档，防护/行为本身正确）：
- **api.md**：① OCRConfigRequest 仍列 `paddle_python`/`paddle_server_url`/`paddle_server_model_name`（已因 #32/#33 RCE/SSRF 移除、被 `_OCR_SAFE_OVERRIDE_ALLOW` 静默丢弃），文档在引导使用被安全策略禁止的字段；② CreateTaskRequest 缺 `ppt`/`crop_boxes`，PPT 模式整个入口在契约文档中不存在；③ 端点总览漏约 14 个已实现端点 + `/download?formats` + §2 文件清单漏 5 个文件；④ §6/§7 仍称错误是 MVP 非结构化 traceback，实际已是 `{code,detail,params}` + 任务 error 200 字符摘要 + debug/error.txt。
- **pipeline.md**：⑤ §3.1/§3.2 接口签名滞后（process_tree/process_many 缺 ppt/overrides、Task 缺 code/ppt、create_task 缺 code/ppt）；⑥ §9.3 声称"任一子目录异常即 fail-fast"，实际 `return_exceptions=True` 部分失败聚合——FAILED 任务 results 可能非空，按文档写的重试/清理会漏处理已生成子文档。
- **data-models.md**：⑦ PipelineResult.warnings 记为 `list[str]` 且缺 error 字段，实际是结构化 `list[PipelineWarning]`（code+params，#96 i18n）+ error 部分失败占位契约；⑧ LLMConfig.timeout 记默认 600s，实际 60s + `timeout_per_1k_chars_s`/`timeout_max_s` 线性放大（偏差 10 倍，误导调参）。

处理：逐条对照当前代码核实后更新文档到实现，连带修 pipeline.md §8.6 同类"MVP 错误"陈述；`scripts/check_docs_links.py` + typos 通过。本质是存量清欠——"接口变更必须同步文档"的维护规则已有，后续靠评审 checklist 执行。

## 验收替身写继承管道，SIGPIPE 把"孤儿存活"掩盖成"自己就清理干净了"（#11，2026-07-26）

**现象**：`scripts/verify_supervisor_orphan.py` 第一版跑出来"启动扫描命中孤儿进程组"FAIL，但紧接着的
"启动扫描后 engine 已被清理"却 PASS —— 扫描明明返回空列表，孙进程却确实消失了，两条判定自相矛盾；
且重复跑时结果在"存活"与"消失"之间摆动。

**根因**：替身链是 verifier → backend → server → engine，engine 的 stdout 是**从 server 继承来的管道**，
读端在 backend 手里。engine 启动时 `print("engine ready", flush=True)`；如果 `kill -9 backend` 发生在
这次写之前（Python 解释器启动约几十毫秒，是个真实竞态），读端已关闭 → 写触发 **SIGPIPE，默认动作直接终止**。
于是 engine 自己死了，看上去像"根本不需要启动扫描兜底"，把本来要验的性质（孤儿存活 → 靠 D 层清理）
整条掩盖掉。

**修复**：engine 替身不再写继承管道，`Popen(..., stdout=DEVNULL, stderr=DEVNULL)`；顺带消掉
engine 与 server 抢同一条 stdout 导致 backend `json.loads` 解析到错行的隐患。

**教训**：
- 验收脚本里的替身进程**不要往继承来的管道写日志**——父进程一死，替身会因 SIGPIPE 自杀，
  而自杀的表现常常与"被正确清理"难以区分，属于会给出假绿/假红的观测装置缺陷。
- 两条判定互相矛盾（一条说没清理、一条说清理了）时，先怀疑**观测装置**而不是被测实现；
  这里正是"扫描没命中"与"进程消失了"同时成立，指向第三方原因。

## pre-commit 全量门禁被类型桩和二进制文件误报阻塞（#28 后续补强，已修复 2026-07-30）

**现象**：

- `mypy` 同时暴露 5 处存量问题：用 `torch.FloatTensor` / `torch.LongTensor` 作为静态窄类型后，
  `torch.full()`、`unsqueeze()` 等在当前 PyTorch 类型桩中返回通用 `torch.Tensor`；第三方
  `AutoTokenizer.from_pretrained()` 又缺少完整类型签名；可选 `torch` 导入把同一名称先推断为模块、
  再赋值 `None`，严格模式均拒绝。
- pre-commit 的 `typos` hook 用宽泛路径接收全部普通文件，又没有声明文件类型。目录遍历时 typos
  会自行跳过二进制，但 pre-commit 把两个 PNG Logo 作为显式参数传入后，PNG 数据块被误判为大量拼写错误。
- 在脏工作区并行启动两个 pre-commit 进程时，两者会竞争各自的临时 stash/restore；本次曾让两个 PNG
  工作区文件被错误恢复，虽已按 Git binary diff 反向恢复并核对与 `HEAD` 哈希一致，但该执行方式不安全。

**修复与约束**：

- OCR 张量的公共接口与局部变量统一标注为 `torch.Tensor`，运行时构造器和 dtype 不变；仅在
  `AutoTokenizer` 无类型工厂调用处加入带说明的单点 `no-untyped-call` 忽略，并立即收窄到公开基类。
  可选 `torch` 测试改用 `pytest.importorskip()`，不再制造 `Module | None` 赋值冲突。
- mypy hook 固定执行 `mypy --strict backend tests scripts` 且不接收分批文件名，与
  `scripts/check_quality.sh` 使用同一全项目检查集合，避免 pre-commit 分批语义再次漂移。
- typos hook 增加 `types: [text]`；当前 547 个范围内 tracked 文件中只排除两个 PNG，其余 545 个文本
  文件仍受检查。不要用 Logo 文件名白名单掩盖后续新增二进制资产。
- 同一工作区的 pre-commit 必须串行执行，尤其在存在未提交改动时；不得并行运行不同 hook 或
  `--all-files` 实例。

## 输入手动裁剪的 stage 预览与整图视口不同步（review P2，已修复 2026-07-31）

**现象**：

- “服务器浏览 → 使用选中文件”会由 `_stage_files` 在 stage 根下创建指向原目录的最终级软链。
  `/crop/detect` 能列出并解码这些图片，但旧 `/crop/image` 先解析最终软链、再要求真实目标仍位于
  stage 根内，导致缩略图和裁剪编辑器全部 404。
- 已有普通裁剪框时点击“保持整图”，提交状态虽已切为全幅 sentinel，`CropZoomViewport` 却仍停在旧框
  的局部缩放。`initialRegion` 只在组件挂载时使用，同文件名的 `key` 不变，因此不会自动重置视口。

**修复与约束**：

- 新增共用词法文件解析器：只解析真实根目录，显式拒绝空名、绝对路径和 `..`；普通嵌套目录逐级要求
  `resolve(strict=True)` 后仍等于词法路径，从而同时拒绝根内、根外中间软链和 Windows junction；
  最终文件可为 stage 软链，但链接名与真实目标都必须是白名单后缀普通文件，断链、目录目标和
  `alias.jpg -> secret.env` 均 fail-closed。边界校验完成后返回当时解析出的真实目标，避免响应前替换
  stage 叶子软链而改变读取对象；`/crop/image` 与任务源文件端点共用该边界。
- 叶子软链例外依赖当前鉴权后的单用户自部署信任模型；原始 `image_dir` 参数不能证明链接创建者。
  多租户形态必须改为不透明 stage handle + 服务端清单，不能把本机路径当租户隔离边界。
- “保持整图”构造一次 `fullBox`，既写入 `boxes`，也立即调用 `zoomRef.current?.refit(fullBox)`；
  视口与提交状态在同一交互中同步，不依赖重新挂载或窗口 resize。
- 回归覆盖标准 `_stage_files` → 裁剪解析流程及 11 类路径边界，并在 CropPanel 用真实 ref handle 形状
  断言全幅框立即传给 `refit`。

## 商业二进制 Logo 被文本 SPDX 门禁误拒（已修复 2026-07-31）

**现象**：两张替换 Logo 都是有效 PNG，但它们沿用公开基线中的路径，Git 状态为 `M`。旧许可门禁把
所有修改路径统一归类为 mixed 文本并尝试 UTF-8 读取，因而报
`text license class mixed is not UTF-8`。把路径放进 `SPECIAL_PATHS` 或按 `.png` 全局跳过虽能消红，
却会让删除、改名、伪造和其他未审图片一起绕过。

**处理**：新增仅含 `logo_dark.png` / `logo_light.png` 两个精确路径的商业二进制清单，并绑定当前
payload 的 raw SHA-256。仓库契约无条件校验资产存在、非 symlink、普通文件、PNG 签名和内容哈希；
路径变化还必须在 `OPEN_SOURCE_PROVENANCE.md` 同时出现精确路径与哈希，删除明确报错。近似文件名、
其他 PNG 和新增二进制仍走原许可分类，不获得扩展名级豁免。

**边界**：当前替换文件不再携带旧公开 light Logo 的 Google C2PA/SynthID 元数据，但元数据消失不证明
作者身份或独占商标权。该放行只解决源码树许可门禁；正式品牌发布前仍须留存设计源文件、创作/委托记录、
工具条款、第三方素材清单和必要转让。

## Storage 收口中的路径别名、取消删除与“空结果”假成功（#10，已修复 2026-07-31）

**现象**：

- 旧 #20 以词法 `normpath(output_dir)` 协调共享、resume 与删除；同一物理目录可借目录软链形成不同
  字符串，绕过 marker 后误删或并发覆写。`list_keys(taskA)` 也可能把指向同一受管根内 taskB 的叶子
  软链解析成兄弟 key，泄漏到质量报告或下载扫描。
- `rmtree` 经 `asyncio.to_thread` 启动后，取消外层 coroutine 并不会停止线程。若此时提前清 marker，
  新任务或 shutdown 可复用同一 prefix，与仍在运行的物理删除并发。
- upload、complete、单文件 delete 未统一拿会话锁，排队上传可在 complete 已返回后继续提交；
  TTL/shutdown 又用原始目录字符串比对任务引用，`dir/.` 或目录软链别名会漏保护。
- 上传请求在写完部分 chunk 后被取消时，半文件既没有会话元数据也没有后续清理入口；TTL 先取任务
  引用 snapshot、`POST /tasks` 随后才登记任务时，还可能按旧 snapshot 删除刚被认领的上传目录。
- lifespan shutdown 原先是一条连续 await 链；NER、TaskManager 或上传清理任一失败，会跳过后续
  Pipeline / DB 释放，并可能遗留指向已关闭 app 的全局 manager。
- 质量报告读取把 Storage `OSError` 与 JSON 损坏一起吞掉，最终 `200 total=0` 会把“磁盘读取失败”
  伪装成“没有质量问题”；损坏 `output_dir` 的软链环还可能让路径解析异常漏成非预期 500。

**修复与约束**：

- 生命周期协调统一使用 `LocalFileSystemStorage.key_for_path()` 得到的 canonical prefix；任何对象还要
  同时满足“词法 key 属于当前 prefix”和“解析后路径属于当前 prefix”。`list_keys(prefix)` 的返回值
  不得出现兄弟 key，即使软链目标仍在同一受管根内。
- TaskManager 是完整 Pipeline 输出工作区的 owner；正常、异常、取消路径均在终态提交前完成
  `absorb`。删除事务固定为 Storage → DB → 内存；取消删除时 `shield` 并等待物理删除真正结束后再
  清 marker。该事务取代 #20 的“先摘记录再 rmtree”旧策略。
- upload / complete / 单文件 delete 共用 session lock，拿锁后重验会话身份与 `completed`；
  TTL/shutdown 的引用集合先 canonicalize，清理取消同样等待实际 `delete_prefix` 收尾。上传取消、
  异常或 absorb 失败会在释放锁前回滚当前半文件和本请求所有尚未登记的已完成文件；任务认领也持
  同一锁完成登记，TTL 清理拿锁后再取一次引用，让清理与认领形成确定性先后关系。
- shutdown 把每个资源释放动作隔离执行，前一步失败只记录，后续 manager、上传、Pipeline、DB 仍按
  顺序尝试；全部完成后传播最早异常，并在 `finally` 中无条件清除全局 manager。
- 数据损坏（JSON/UTF-8）可以记录并跳过；权限、磁盘、设备等 I/O 失败必须上抛，不得降级成空结果。
  安全边界的 `Path.resolve()` 同时捕获 `OSError` / `RuntimeError`，再按端点原有 400/404 契约映射。
- `image_dir` 仍不纳入 outputs Storage，但不能再笼统称为全链路只读：照片/源图 API 直读，PDF/PPTX
  ingest 现有派生 PNG 写入是明确例外；输入全量纳管留后续 issue。

**回归**：`tests/pipeline/test_task_manager.py` 覆盖三模式工作区、canonical 共享、取消收尾和删除事务；
`tests/api/test_upload.py` 覆盖会话串行化、上传取消整批回滚、删除取消、等价引用和任务认领竞态；
`tests/api/test_storage_routes.py` 覆盖跨任务软链、FileResponse、路径解析与 I/O 失败；
`tests/api/test_storage_wiring.py` 覆盖 shutdown 前序失败仍释放后续资源；`tests/storage/test_local_storage.py`
锁定 `list_keys` 不泄漏兄弟 prefix。

## 离线备份元数据未认证、snapshot 脱离 HEAD 与原子写 symlink（#50，已修复 2026-08-11）

**现象与风险**：

- bundle 与 benchmark 密文各自有 HMAC，但明文 `manifest.json` / `verification.json` 没有认证。攻击者可
  同步替换 snapshot 和清单中的 SHA-256，或伪造“工作树干净”“远端 CI 已通过”，旧 verify 仍可能通过。
- `git ls-files` 只用于枚举，随后 `copy2` 读取工作树；`--allow-dirty` 会把未提交 snapshot 当作已提交
  证据，父目录 symlink 还可能把仓外明文带入备份。bundle 与 fetch 也会把非 `HEAD` symbolic ref 展平
  成 direct ref，而旧摘要只比较 refname + object-id，无法发现语义丢失。
- JSON 原子写使用可预测的 `.verification.json.tmp` 并跟随既有 symlink。对外部备份目录执行 verify 时，
  可覆盖当前用户有权写入的任意仓外文件。密文目标与临时明文恢复根还可相同或互相嵌套，使崩溃残留的
  明文落到备份介质。

**修复与约束**：schema v2 为 manifest 与 verification 分别增加带随机盐的 PBKDF2-HMAC-SHA256
sidecar，任何清单字段或 snapshot 摘要在使用前先认证；snapshot 直接从记录的 `HEAD` blob 导出，并在
恢复仓反查 blob identity。恢复时重建并核对非 `HEAD` symbolic refs 与 `HEAD` 目标。JSON 写入改用
同目录 `mkstemp` / `O_EXCL` 随机临时文件后原子替换；密文目标、恢复根和源码树必须两两无包含关系。
OpenSSL 流式 stderr 改写入受管临时文件，避免 `PIPE` 无人持续 drain 导致背压卡死。

**回归**：`tests/scripts/test_offline_backup.py` 共 11 项，覆盖联合篡改 manifest + snapshot、篡改既有
verification、dirty snapshot 必须来自 HEAD、固定临时名 symlink、三种目录重叠、symbolic ref 往返、
密文/证据恢复、口令权限与路径穿越。

## Linux production runtime 的文件实体与生命周期假成功（#46，已修复 2026-08-12）

**现象与风险**：

- host lease 只拒绝 symlink 和非普通文件；同一 inode 的 hardlink 会在拿锁时被 `chmod` / truncate，
  从而修改声明根之外的文件，且没有验证 owner。可写根只做词法互斥和 `mkdir`，bind mount 等 inode
  别名可让两个用途落到同一实体，目录存在也不能证明 write/fsync/unlink 真正可用。
- manifest 把 worker/config role 绑定到 basename；同名文件放在任意 release 目录仍可能被 host 选中。
  `uvicorn.Server.run()` 在 lifespan startup 失败时可以返回，旧 host 无条件返回 0，形成启动假成功。
- 应用 shutdown 虽会在前一步异常后继续，但每一步都可无限等待；production startup rollback/shutdown
  还会用 traceback 记录任意异常原文，可能把客户路径或 secret 带入日志。

**修复与约束**：

- lease 在任何 mode/内容修改前以及 release 清空前都复核普通文件、`st_nlink == 1` 与
  `st_uid == geteuid()`；不满足时只释放 descriptor，不改目标。八个可写根打开为不跟随 symlink 的
  directory descriptor，按 `(st_dev, st_ino)` 拒绝实体别名，并逐根完成排他探针创建、write、file
  `fsync`、unlink 与 directory `fsync`，失败统一映射 `RUNTIME_STORAGE_INVALID`。
- Paddle/DeepSeek worker 固定到 `libexec/docrestore/` 的精确路径，config role 只允许
  `share/docrestore/config/` 的直接 JSON/YAML 子文件；serve 在创建 roots 前按精确 config 名完成解析。
  Uvicorn 返回后必须已进入 `started`，否则转换成 `RUNTIME_START_FAILED` 与非零退出。
- production lifespan 为每个资源释放步骤设置独立、明确的有界上限；某步超时/异常会记录稳定 code
  并继续后续清理。production startup rollback 和 shutdown 不记录异常原文或 traceback，开发入口仍
  保留详细 traceback。

**边界与回归**：root inode 检查是启动时快照，不替代 mount namespace；有权在运行中重新挂载目录的
主体仍需后续 sandbox/mount 隔离。项目明确不覆盖 `HOME`，未适配第三方写 HOME 的风险保持登记。
`tests/runtime/test_runtime_config.py`、`test_runtime_manifest.py`、`test_runtime_host.py` 覆盖 inode alias、
探针清理、固定 release 路径、hardlink/owner 无修改与 Uvicorn 假成功；API lifecycle 测试覆盖逐步超时
继续清理和 production 日志不泄漏 sentinel。

**后续发行复核补强（2026-08-12）**：首次实现仍有几组不能视为取舍的边界缺陷，现已继续收口：

- rootfs 默认内容哨兵以连续字节存在于随 wheel 安装的 builder 源码中，导致完整 prefix 必然扫描命中
  自身。签名现由源码分段在运行时构造，不跳过任何文件；回归把真实 `backend/docrestore` package tree
  放入安装布局后走完整 builder。hardlink 完成解析并物化为普通文件后，必须按每个最终 regular 路径
  重新累计逻辑展开量，再执行 fixed overlay；共享 payload 不能让最终归档绕过展开上限。
- source map 内容扫描以流式状态机统一大小写、ASCII 空白和 chunk 边界语义；路径门禁检查全部复合
  suffix，`.map.gz` / `.map.br` 同样拒绝。外部 `.map` URL 可以通过，但内联 `data:` 与实际 map 文件
  不能交付。
- staging 删除 console script 前先按精确路径找到唯一 RECORD owner、核对 hash/size 并原子重写；最终
  每条 RECORD 目标必须存在，site-packages 每个普通文件必须有唯一 owner。`direct_url.json` 只允许清理
  direct dist-info 的 PEP 610 文件，不能按 basename 误删包资源。许可证识别覆盖 `licenses/`、
  `license_files/` 与 direct `LICENSE` / `LICENCE` / `NOTICE` / `COPYING*`，在任何 bytecode 或开发目录
  清理前先验证唯一 owner 与非空 hash/size；许可证材料中的合法 `examples/tests` 不裁剪，其余禁止目录
  仍拒绝。wheel 安装前后的 control Python 还绑定 descriptor/inode/mode/size/SHA-256，并在再次运行前
  拒绝 distribution 声明固定 venv `bin`，避免安装输入先覆盖解释器、后由 `pip check` 执行。
- production 日志必须在 `Logger.makeRecord` 合并 `extra` 后统一处理，否则 Uvicorn `color_message` 可绕过
  脱敏；异常记录整条收敛为稳定码与进程内 HMAC，且清空 traceback、`exc_text`、`stack_info`，同时保留
  AccessFormatter 五元组和 DefaultFormatter 彩色模板的安全结构。明确的客户文件名参数传 `PathLike`，
  不能靠有限扩展名列表猜测代码文件名。Uvicorn shutdown 失败可能只落在 `shutdown_failed` 或
  `error_occurred` 而正常返回；host 强制 `lifespan=on` 并检查两者，以 `RUNTIME_SHUTDOWN_FAILED` 非零退出。
- host lease 诊断 JSON 与原子 ownership registry 不能组成跨文件原子事务；若恢复还交叉依赖诊断内容，
  host 在 registry 提交后、诊断覆盖前被 SIGKILL 会令后续启动永久拒绝。恢复现只以 registry 为真相源，
  lease inode 负责 `flock` 与 device/inode 绑定，JSON 仅诊断；同 release scope 的 build id 漂移允许回收。
  atexit、SIGHUP、正常 TERM→KILL 与启动恢复也不能向裸 PGID 发信号：每次 TERM/KILL 前都重新要求至少
  一个保存的 `pid + starttime + pgid + sid + uid` 精确命中，避免两阶段间 PGID 复用误杀。
  新组必须先原子提交 registry 再发布 atexit/SIGHUP 内存项；后者失败也保留登记。同步恢复 KILL 后有界
  确认，未确认则拒绝新 host，避免写入与发布窗口留下无归属孙进程。

这些回归在 2026-08-12 当时只闭合 Linux 构建/日志/生命周期的阶段边界；下节记录其后对模型、自包含
OCR runtime 和内部 rootfs 技术缺口的最终处置，不用历史结论覆盖新证据。

## Linux Paddle/runtime 历史缺口已解决（#46 Resolved；#48 Linux technical Resolved，2026-08-14）

**结论**：本条原来登记的 `models=[]`、隔离 Paddle server 缺少 PaddlePaddle、模型/Office 未受
manifest 约束、只校验 control Python 直接 ELF 依赖、强杀后孙进程缺少证据等问题，已经由 #46 的
Paddle-only 自包含供应链和真实 Linux GPU/Office 验收解决，#46 已闭合。canonical aggregate profile
固定六个模型的 id/revision/content/tree digest 与八个 slot；control、Paddle client/server、worker、
backend config 和模型均由不可变 prefix 契约约束，不再读取 user site 或靠开发环境泄漏启动；Office/
pandoc 则由 #48 的受控 base 契约锁定。正常关闭和 SIGKILL 恢复都已有 registry/lease、端口、进程组与
GPU 回基线证据。

**#48 Linux technical 状态**：代码、静态门、最终 artifact 与动态验收均已完成。固定 Ubuntu 24.04 OCI
输入和 361-package 离线闭包
经安全 layer/whiteout 物化、精确 dpkg ownership/notice 与账户清理生成确定性 base；严格 schema v2
provenance 合并器先执行完整 #46 release verifier，再覆盖 prefix 的每个非目录成员。rootfs verifier 已对
base/prefix 全部 ELF 执行格式、machine、`PT_INTERP`、`DT_NEEDED` 字符串结构与 guest RPATH/RUNPATH
门，并对 control Python 的 interpreter/direct-needed terminal 精确闭合；Paddle/torch/vLLM 的可选 native
对象由最终 clean-rootfs production import、GPU 与 Office 动态验收覆盖。staging 已用唯一 RECORD
owner/hash/size 闭合开发物裁剪与 ELF search-path 规范化。独立 A/B base tar 与 62,310-file prefix 均已
逐字节一致；
GnuTLS FIPS/KAT PEM 只存在一个由路径、整文件 hash、package/owner/source/version、`.deb`、
installed-tree、SBOM component 和 package lock 共同绑定的精确例外，不存在按 ELF、包或目录跳过扫描。

clean-rootfs 首轮还发现 namespace PID 1 的 host 被 watchdog 参数门误拒：旧实现把合法的
`expected_parent_pid=1` 判为无效并在 target 启动前固定返回 125。参数门现只拒绝小于 1 的值，PPID 精确
匹配与 liveness writer/EOF 双条件未放宽，真实 watchdog/target/session/pipe 回归覆盖 PID 1 与 PID 0
边界。

**最终证据**：最终 A/B `.wsl` 均为 11,701,539,554 bytes、88,914 个 rootfs member，SHA-256
同为 `0926e767e2ba7f73765cf922b4f0d5e90be3ea337ab2ae6d2a621f110b231be7`；归档、三份 sidecar、
notices tree、双重 `INTERNAL-ONLY.txt` 与完整 artifact tree 均逐字节/元数据一致，且两套 regular file
不共享 inode。直接导入该 `.wsl` 后的 clean-rootfs GPU/Office、只读/断网/最小挂载、三模式导出、切换
readiness、sentinel、优雅退出与零残留均通过；证据目录为
`/tmp/docrestore48-clean-rootfs-final.pid1-v6.AL9YkW`，`final.json` SHA-256 为
`7122873cc5c2036cd353ad445eb6af6d01b159c4660c1bbff6282838ec96b2ee`，状态为 `passed`。
NVIDIA runtime 注入只按精确 A/C path policy 接受；image layer 与 ports-clear 是从本次已有 import/inspect
证据离线推导并显式标记，不冒充重新采样或重跑业务链。本结论不重新打开已经解决的 `models=[]` 或外部
OCR runtime 历史缺口。

**剩余产品边界（不阻塞 Linux 技术闭环）**：

- Windows `.wsl` 安装/导入、localhost/GPU、launcher、注册表、WebView2、升级/卸载与真机生命周期仍属于
  W3/W5；当前明确不实现、不验收，也不用 Linux 容器证据冒充 Windows 结果。
- 正式 EULA、第三方/模型许可批准、完整发行 SBOM、签名、真实安装包复核与 `C0` tag 仍属于 #47。
  #48 产物只允许标记 `internal-only`、`c0-approved=false`，不得发布或对外交付；#47 的关闭状态不影响
  #48 Linux technical 证据本身是否成立。

## runtime 所有权、关停与 staging 原子性评审缺口（已修复 2026-08-20）

**现象与风险**：同轮评审确认 11 个可触发缺口：OCR worker/server 的 graceful 或终止步骤被取消后会
提前丢失受管句柄并允许重建第二套 GPU 进程；首次 `mark_ready` 身份拒绝后 manager 仍可能公开 ready；
单次 server 身份读取可被慢速逐字节响应无限刷新；production 逐资源 `wait_for` 会等待吞取消的
`rmtree` 永久退出。日志还把部分明确客户 basename 降成普通字符串，异常摘要会被恶意 `__str__`
再次打断，device token 落盘失败时会启动一个操作者无法取得的认证状态。构建侧另有相对/symlink
`source_root` 被 `resolve` 洗白、空 target 先删后换、wheel 快照在发布后才清理，以及 frontend
source-map 扫描与复制二次打开的 TOCTOU 窗口。

**处理**：取消收口统一保留原句柄执行强杀确认，未确认时保留 owner 并锁存不可恢复终止失败；runtime
身份拒绝先同步锁存 manager，再关闭当前 worker/server。server probe 与 startup 使用嵌套的绝对
deadline；lifespan 超时 task 取消后由强引用集合和回调继续跟踪，不阻断下一资源。明确 basename 改传
`PathLike`，异常摘要渲染捕获 `BaseException`，production token 持久化失败直接拒启。base 输入在
`resolve` 前做词法与逐级 symlink 校验并直接原子替换空 target；wheel 快照在发布前确认删除；frontend
从同一个 `O_NOFOLLOW` descriptor 完成扫描和复制。

**可复用经验**：取消异常只描述调用协程，不代表受管资源已经消失；任何清句柄、解锁重建或发布 target
的动作都必须建立在可验证的物理终态上。安全扫描若与消费不共享 descriptor/私有副本，路径本身不能充当
文件身份。production 默认生成的凭据若无法持久化和交付给操作者，应 fail-closed，而不是用不可访问的
随机值制造表面认证成功。

**证据**：21 项精确回归与受影响文件合并回归 `443 passed`；完整 Python 回归为
`2723 passed / 27 skipped`，前端 347 tests、strict mypy 358 source、Ruff、typos、secret scan、文档
链接和许可边界均通过。19 条 OCR fixture 缺失基线未扩大。本轮没有以 Linux 单元/集成证据替代真实
Windows/WSL 或 `C0` 发行验收。

**2026-08-24 后续 review 与二次减熵**：首轮 review 提出的 6 个 gap 均属实；再次交叉审计还发现首版
修复中的相邻窗口并继续收口。OCR 初始化调用方直接把异常对象交给中央摘要器。受控 base 从私有目录创建
开始覆盖全部 `BaseException` 清理，复用发布前摘要，并在成功发布后停止外层 `rmtree`。package lock 与
combined provenance 删除 hardlink/回滚和 `os.replace` 两套分支，统一通过 Linux
`renameat2(RENAME_NOREPLACE)` 排他发布；摘要、计数与结果在提交前闭合，成功后没有显式的临时目录项
清理/readback 尾巴，并发胜者也不会被覆盖。普通发布失败遇到二次清理失败时上报清理失败并保留原 cause；
控制流 `BaseException` 则保留原对象，并在其 `__notes__` 可用时尽力添加无路径 note。原生文件/
`TemporaryDirectory` 上下文的 `__exit__` 同样可能在 close/rmtree 失败时改写 body 的控制流异常；本路径改用
底层 descriptor 和已知 UUID scratch 路径的显式生命周期，普通 base cleanup 失败也归一化为无路径的
`ControlledBaseError`。

正常关停的 registry `untrack` 失败统一成为 `ProcessTerminationError`，取消路径则保留登记与 writer、继续
传播原 `CancelledError`，供调用方二次确认和锁存。watchdog 只为 Python 可配置信号恢复 handler/mask；
`SIGKILL` 与 Linux 32/33 等 libc 保留信号直接自转发。生产 manifest/readiness 示例固定为当前 required
Paddle aggregate profile、真实三项 package version 与三项 model identity；`models=[]` 只保留为 host
不可达的历史状态机分支。

可复用约束：异常边界消费异常对象本身；资源终态同时要求物理进程和持久所有权收口；排他文件发布应优先
使用一步 no-replace 原语消除显式“提交后再清理/回滚”状态，而不是用 `lstat + unlink` 伪造 inode 条件删除；
可前移的摘要、计数与结果构造也必须在提交前闭合。该约束不能消除 syscall 提交与进程异步死亡间的确认歧义。
对声称保留 `BaseException` 的路径，还必须审计所有隐式 `__exit__` 和多资源 cleanup 的优先级。watchdog 按平台
可配置性分类信号；设计示例必须同时满足当前 schema、host 前置门和 canonical 物料事实。
descriptor close 抛错后的 FD 终态同样不可由 fd number/inode 安全重查；应在 close 前移交可重试 owner、只调用
一次 close，并接受极窄中断下 FD 由进程退出回收的保守边界，不能用条件重试换取误关并发复用 FD 或线程 mask 污染。
创建侧应先登记不可猜临时名再排他 open，确保 syscall 返回与 FD owner 登记之间的中断至少能移除具名目录项。
发布侧在 rename 前移交路径 owner，只在原语明确返回失败时重新接管；终态未知时保留可识别残留，也不能用路径
重查换取并发误删。

**2026-08-28 托管本地 LLM 设计扩展（尚未实现）**：多个受管 writable root 是相互独立的挂载边界，
`cache-root` 与 `models-root` 即使在开发机上同盘也不能形成产品假设。网络 scratch 先在 cache 完整重读，
随后流式复制到 models 内部 staging，再次全量校验/fsync；物理 content-addressed blob 与 logical artifact
metadata 分层 no-replace publish，不能让同一 GGUF 的多个认证身份共享一份可被误删的 metadata。跨目录
rename 后 source/destination parent 都要 fsync，trash 递归删除后也要 fsync trash 及 parent；不同 `st_dev`
必须成为门禁。实际 selection、operation/action 幂等、revocation、cleanup owner 与 generation 也必须进入
单一控制 registry，不能与 `config-root` JSON 拼成跨文件“事务”。异步 spawn 仍需先登记 intent，返回 handle
后在首个 await 前显式持久 track；operation 终态和 generation stopped 都以物理资源已收口为必要条件。
专项契约见
[托管本地 LLM L1 详细设计](managed-local-llm-design.md)。

**2026-08-29 设计/Issue 对齐复核**：production catalog 只收录通过质量门的模型，但管理面仍须返回其中
全部条目及本机 eligibility；机器不兼容项保持可见并说明原因，只有 `eligible=true` 才能安装。许可审计
结论属于 eligibility，用户 `license_accepted` 则是 install/import 的独立动作前置条件，不能靠隐藏条目
代替许可确认。L1 不实现后台 retention/quota：更新、release 升级、selection 变化和磁盘水位都不自动删除
已安装 revision，只有用户显式 delete 可以回收空间；自动淘汰留到 L2 重新冻结 owner、引用保护和恢复契约。
Linux 发行候选始终继承既有八个可写根，MLLM 只占用其中 `cache/models/tasks/logs` 四个命名空间，不能把
“使用四根”误写成“运行时只有四根”。首次设置的校准确认与 selection 启用是两个决定点，因此完整流程
固定为许可/下载、发起校准、确认 profile、显式启用四个决定点。

**2026-08-24 后续递归清理复核**：Python 3.11/3.12 的 `shutil.rmtree()` 可能在同 UID 并发清理者先删除
已枚举子项时向外抛出该子项的 `FileNotFoundError`。旧边界把任意层级的该异常都当作顶层目录已消失，会让
materializer 私有树进入后续规范化和发布，也会令 package-lock scratch 或外层临时输出静默残留。现在两条
生命周期共用同一递归删除原语：异常后重新 `lstat` 顶层路径，只有顶层确实不存在才接受幂等成功；顶层仍存在
则继续进入稳定清理失败边界并阻止发布。可复用约束是：递归删除中的子项 `ENOENT` 不能证明整个受管资源已经
消失，清理成功必须由顶层物理终态确认。四条精确回归覆盖 base/package-lock 不发布、外层清理显式失败和顶层
确实消失的幂等路径；Python 3.12 的 atomic/base/provenance 合集 `67 passed`，相关 Ruff 与 strict mypy 通过。

## 单次 OCR 冷启动基准未控制页缓存与 readiness 契约（2026-08-24，测量口径未修复）

**现象**：2026-08-24 复用 W0 工作负载时，当前 HEAD 的首个 `init_elapsed` 为 `71.990 s`，相对
2026-07-31 单样本 `58.702 s` 看似回退 22.64%；但同机连续复测可回到 `61.191～63.291 s`，且原基线
提交在当天也变成 `60.720～60.996 s`。只比较两次单样本会把宿主状态和计时契约变化误报成代码回归。

**根因与实证**：

- W0 只记录一次初始化，未固定 Linux 文件页缓存状态；PaddleOCR-VL server、1.93 GB 模型、vLLM/torch
  原生库和 Paddle client/layout 模型的首次进程冷读均落在 `init_elapsed` 内。只读
  `POSIX_FADV_DONTNEED` 实验中，仅回收模型页使 0.1 秒轮询结果从 `59.313 s` 增到 `61.474 s`；回收
  实际相关 OCR runtime 包与模型页后增到 `64.553 s`，已因果确认至少 `5.240 s` 是页缓存冷暖差异。
- 基线提交的 readiness 只检查 TCP 可连接；当前会读取 `/v1/models` 并确认唯一模型身份。默认 2 秒
  轮询使就绪时刻偶尔多跨一个采样窗。同一 control interpreter、同机交替三轮的当前/原提交均值为
  `62.581 / 60.860 s`；把两者轮询都临时缩到 0.1 秒后为 `59.313 / 59.688 s`，产品初始化链没有回归。
- 首个慢样本的 GPU trace 在首次 GPU 分配前已多等约 2.5 秒，达到 8 GiB 又累计多等约 6.5 秒；不是
  显存占用冲突或新增 worker 初始化阶段。未被 cache 干预解释且无法复现的余量只能保守归为宿主 I/O/调度
  状态，不能伪造更细的单一根因。

**后续约束**：冷启动回归必须用同一 readiness 语义，至少三次独立进程启动并报告 median/range；明确区分
warm-page 与经受控方法得到的 cold-page 口径，并拆分 server ready、Paddle worker ready 阶段。不能为减少
约一个轮询窗退回 TCP-only，因为模型身份校验属于正确性和供应链边界。当前 benchmark runner 尚未自动
记录/控制这些条件，所以该测量口径问题仍未修复；在工具补齐前，不得用 W0 的单个初始化值设回归门禁。

## benchmark 父进程被强杀后遗留独立 session GPU sampler（#50 演练发现，未修复 2026-08-20）

**现象与风险**：`bench_ocr.py` 以 `start_new_session=True` 启动 `gpu_sampler.py`，正常异常路径会在
`finally` 中执行 `SIGTERM -> wait -> SIGKILL`；但 benchmark 父进程若被 `SIGKILL`，Python `finally`
无法运行，独立 session 的 sampler 与 `nvidia-smi` 会被 PID 1 收养并继续写 `gpu_trace.csv`。目录随后
即使改名为 aborted，打开的 inode 仍持续增长，既浪费进程/GPU 查询资源，也使离线证据无法形成一致快照。

**本次处置与保护效果**：#50 外部演练首次创建时，离线备份工具在流式解密复验阶段发现证据总字节数
不一致并自动清理 partial，没有签发假成功 verification。通过进程开始时间、PPID/UID、cmdline、打开
文件 inode 和父子关系确认这是 2026-07-31 遗留 sampler 后，按 sampler 自身契约发送 `SIGTERM`；
sampler 将信号转发给 `nvidia-smi`，两者正常退出，证据树连续复核无变化后才重建备份。

**后续约束**：当前只完成现场清理，未修改 benchmark 生命周期。后续应在性能工具设计中为 sampler
增加明确的父进程 liveness 契约，并以真实父进程强杀回归验证 sampler、`nvidia-smi` 和输出文件停止；
终止前仍须复核保存的进程身份，不能仅凭可能复用的裸 PID 杀进程。离线备份继续保持 fail-loud，不能以
忽略活动文件、复制过程中重试单文件或放宽 tree digest 作为兜底。

## Android debug 回环地址与 WorkManager 清理所有权缺口（已修复 2026-08-28）

**现象与复核**：Android 工程基线首次实现后有两个可触发缺陷。其一，文档与 debug Network Security
Config 只放行 `localhost`，但锁定的 Expo CLI 57.0.18 会把 `expo start --localhost` 的 native/dev-client
URL host 规范化为 `127.0.0.1`；base cleartext 又固定为拒绝，因此 `adb reverse` 正确建立后，设备仍会
阻断 Metro bundle/WebSocket。其二，WorkManager probe 把 `enqueued=true` 放在
`enqueueUniqueWork(...).result.get(...)` 成功之后；future 超时或在 work 已持久化后失败时会跳过
`cancelUniqueWork`，却返回 `cleanup=complete`。

**历史与根因**：两段 Android 代码均由 `6024f8a` 首次引入，本轮前没有同路径历史修复，不是 literal regression。
P1 的根因是把 CLI 参数名误当成最终网络目标，且 prebuild 门只做单个 substring 正向检查，没有连接“Expo
实际 URL → Android 精确 allowlist”。P2 虽是新代码，却重犯 #8/#9/#26 与 runtime 所有权评审已经记录的
问题类型：把“异步 operation 已确认成功”与“副作用提交后已取得清理责任”混为一个布尔状态；新 Android
模块又没有继承相应的故障注入测试，所以已有跨语言经验没有变成可执行门禁。

**修复与可复用约束**：debug/debugOptimized 的明文 allowlist 精确为 `{localhost, 127.0.0.1}`，两项均
`includeSubdomains=false`，base 继续拒绝，release/main 不引用该配置；prebuild 用独立 canonical XML 精确
比对把两项直属 domain 绑定到唯一 cleartext opt-in，并拒绝额外/注释伪结构、非 debug 资源或 manifest
泄漏；release overlay 合法省略 `application` 时不误拒。依赖契约测试用锁定 Expo CLI 生成真实 dev-client
URL。异步提交 API
正常返回即取得 cleanup ownership，必须早于任何 future wait；等待超时/失败只表示终态未知，仍须按不可猜
唯一名幂等取消并等待取消完成。取消失败或超时必须覆盖主体结果为 `cleanup_failed`，同步提交在取得 owner
前失败则标为 `cleanup=not_applicable`。这条所有权规则不区分 Python、Kotlin、进程、文件或 WorkManager。

**回归边界**：JVM 单测注入 completed、timeout、exceptional 与同步抛错 future，覆盖“入队等待超时但
随后完成仍按同名取消”、持久化后 operation 失败仍取消、取消超时覆盖主体结果和提交前失败不伪报已清理。
Network Security 回归另用拆分成 allow/deny 两个 `domain-config`、把全部安全元素藏进注释的反例锁住旧
verifier 假绿窗口，并覆盖无 `application` release overlay。
prebuild/编译只能证明配置与代码契约；没有真机时不得把它写成 Metro/WebSocket 或 WorkManager OEM 行为已
实测通过。

## Android capability probe 的最终产物与负路径门禁缺口（已修复 2026-08-29）

**现象与复核**：第二轮 Android review 的六项报告均为真实缺陷。API 37 真机入口实际安装的是
`com.docrestore.platform.test` library test APK，它不合并 `:app` manifest，因而没有
`ACCESS_LOCAL_NETWORK`；默认 `npm start`/`npm run android` 又回退到 Expo LAN host，与回环-only
Network Security Config 冲突。最终 manifest 还保留了 `CAMERA` 隐含的后摄与 autofocus 必需筛选，且
WorkManager `SystemForegroundService` 没有 `dataSync` type。运行期 probe 只查询 MediaStore `SIZE`、没有
回读解码 PNG，CameraX provider 的截止异常会落成 `internal_error`，前台服务 probe 也未检查 component/type。
相邻审计同时确认 TLS 主体 timeout 会被压成 `operation_rejected`，executor 未在截止内退出仍可能假报
cleanup complete。

**历史与根因**：上述具体脚本、manifest 和 probe 均由 `6024f8a` 首次引入，此后除默认开发网络这一调用面
外没有被反复修改，不是同一行的 literal regression。默认命令则是 `f1de4c7` localhost 修复未闭环：当时
只校验手工构造的 `hostType=localhost` 与 allowlist，没有把 package script 入口纳入门禁。更深层是已有经验
没有横向转成 Android 可执行契约：#40 已要求内容产物不能只验格式/尺寸，前一轮刚为 WorkManager 建立
deadline/cleanup 故障注入，但新 runner 仍集中实现 12 项 capability、主要依赖 happy-path instrumentation；
CI 又只把“源配置正确/能编译”当成“实际 app/test APK 语义正确”。因此本轮不是逐行偶发，而是最终产物、
负路径和调用入口三层门禁同时缺失。

**修复与可复用约束**：`start` 默认固定 `--localhost`；`android` 同时禁用内置 bundler，并只为该 CLI
进程把 dev-client URL host 固定到 `127.0.0.1`。API 37 根据 prebuild 持久化的 target 选择专用 androidTest
manifest，baseline 不携带局域网权限。namespace-aware 的 merged manifest verifier 在每次原生测试/Debug
构建后同时检查真实 package/target、profile permission、三项可选 camera feature、两项 FGS permission 与
WorkManager `dataSync`；伪 Android namespace 不能骗过门禁，真机 instrumentation 再用 `PackageManager`
复核同一静态前提。以后 capability 依赖不得只查 Expo config、模块源 manifest 或 app APK，更不能把 app
权限外推到另一个 instrumentation package。

MediaStore 现在重新打开 URI、读取字节并以 PNG signature、Bitmap decode、`1×1`/白像素完成谓词；读取、
解码或校验失败仍进入统一删除责任。CameraX 的确定 deadline 返回 `failed/timeout`；纯 JVM classifier 只把
直接或标准 Future wrapper 内的 concurrent/socket timeout 归为 deadline，Wi-Fi 观察窗仍是
`blocked/no_wifi_network`，清理截止仍是 `cleanup_failed`，interrupt 不冒充 timeout。TLS 复用同一分类，
并要求 socket/future/executor cleanup 全部确认后才删除 alias/报告完成。前台服务只有在实际 package 同时
声明权限、component 存在且启用、service type 含 `dataSync` 后才返回 `manual_required`，否则明确
`failed/dependency_not_ready`。

**验证边界**：纯 JVM 覆盖 MediaStore 内容、deadline wrapper/interrupt、TLS executor cleanup、FGS 静态
组合和 WorkManager wrapped timeout；Vitest 把默认 CLI、锁定 Expo URL、精确网络策略与最终 manifest 反例
串成门禁。baseline/API 37 均须 clean prebuild，随后运行 Kotlin 单测、instrumentation APK 编译、严格
Lint、完整 Debug APK 与两个 merged manifest verifier。当前没有登记真机，以上仍不能替代局域网权限
授予/拒绝/撤销、相册 OEM 行为或前后台 FGS 的设备矩阵。

## watchdog 真进程测试把 PID 路径存在误当成完整发布（已修复 2026-08-29）

**现象与复核**：`dev` push 与 `dev → main` PR 的 Python 3.11/3.12 门均通过，但 merge commit 的 Python
3.11 job 在 `test_target_exit_reaps_stubborn_descendant_then_mirrors_exit` 读取 PID 时得到空串；只重跑失败
job 后，又在 `test_host_sigkill_after_target_fork_kills_whole_group` 的另一个 PID 文件复现同一
`ValueError`。两次均是路径已经存在、内容仍为空，production watchdog 行为和其余 2744 条测试未失败。

**历史与根因**：相关真实进程 fixture、`_wait_path*` 与直接 `int(path.read_text())` 均由 `1d7b8f1`
首次引入，此前没有同路径修复，不是业务回归。辅助函数把这些文件称为“原子发布”，实际 fixture 使用
`Path.write_text()`：open/truncate 会先让目录项可见，再写入 PID；等待方只轮询 `is_file()`，因此把
“资源名称已出现”错误地当成“内容已提交”。调度较慢或 Python 3.11 runner 更容易命中这个 TOCTOU 窗口，
重复运行通过不能证明同步契约正确。

**修复与可复用约束**：新增统一的 published-identity reader，缺失、空值、非法整数或已经不存在的 PID
都视为尚未发布；同步/异步等待必须拿到可解析且仍存活的 `(pid, start_time_ticks)` 身份才继续。四处 PID
消费全部改用该原语，普通 ready marker 仍只表达“路径已出现”，不混用两种完成谓词。确定性回归先写入
空文件和非法内容，再写当前进程 PID，锁住“存在不等于完成”；以后任何跨进程文件信号都必须按消费者真正
需要的终态等待，不能用名称出现替代内容提交。

**验证边界**：Ruff 与 strict mypy 通过；确定性空占位回归和两条同步 SIGKILL/进程组用例通过。本机
Python 3.12 的 asyncio 子进程 watcher 仍有台账既有的 returncode 已到但 waiter 未唤醒噪声，因此异步
watchdog 终态以独立 CI Python 3.11/3.12 门复核，不把本机整文件超时写成产品失败。
