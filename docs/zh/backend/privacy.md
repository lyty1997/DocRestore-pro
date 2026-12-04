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

# PII 脱敏层

## 1. 概述

PII（Personally Identifiable Information）脱敏层在文档发送到云端 LLM 前，对敏感信息进行脱敏处理，降低隐私风险。

位置：`backend/docrestore/privacy/`

文档和 PPT 启用 PII 时，原始 OCR 和中间稿使用任务输出树之外的本机私有临时目录；
文档照片的前置版面、纠错和 PP/VL 核验也在该目录运行。
成稿先经过该任务的脱敏策略，核验读取实际交付的脱敏 Markdown。脱敏引起的文字差异也可能进入待查统计。
任务目录接收成稿、带页锚的本机预览、渲染器登记的交付插图、脱敏定位和质量摘要。
显式启用精修缓存时使用按请求脱敏配置隔离的私有版本；读取结果重新检查，
旧版未验证缓存必须先由用户处理或换输出目录。
预览框从裁图经画布映射回原始照片，质量摘要只含计数，详细原文、局部截图与日志随临时目录清理。
插图沿用交付清单机制，文字脱敏不具备图片像素涂黑能力。核验失败或任务取消时不发布本轮成稿。

## 2. 模块结构

```
privacy/
├── guard.py        # PIIGuard —— 统一脱敏闸口（§3/§10 引用的核心；串起正则 + 实体检测）
├── patterns.py     # 结构化 PII 正则（凭据/主机/内部 URL/手机/邮箱/身份证/银行卡）
├── redactor.py     # PIIRedactor + EntityLexicon（自定义词表 / 人名 / 机构名替换）
├── ner.py          # SpacyEntityDetector —— 本地 spaCy NER（人名/机构名，上云前脱敏）
├── ner_install.py  # 本地 NER 模型一键安装（NERSetupManager 驱动）
└── markup.py       # 结构跨度识别（代码/数学/链接/标签）——实体脱敏保护区单一真相源
```

## 3. 核心接口

### 3.1 PIIRedactor

```python
class PIIRedactor:
    def __init__(self, config: PIIConfig) -> None: ...

    def redact_snippet(
        self, text: str, lexicon: EntityLexicon | None,
    ) -> tuple[str, list[RedactionRecord]]:
        """对短片段（如 re-OCR 文本）做脱敏：结构化正则 + 自定义词，
        再复用已有 `EntityLexicon` 替换人名/机构名（词表为 None 则退化为仅正则）。"""

    def redact_regex_only(
        self, text: str,
    ) -> tuple[str, list[RedactionRecord]]:
        """仅结构化正则 + 凭据 + 自定义词脱敏，不做实体替换（供流式 producer 逐页先行）。"""

    def redact_tokens_only(
        self, text: str,
    ) -> tuple[str, list[RedactionRecord]]:
        """仅高置信密钥（sk-/gh?_/AKIA/JWT）+ 自定义词脱敏，供代码正文 body 用，
        不跑 KV/手机/邮箱全量正则以免吞坏代码。"""
```

> 送云端的统一闸口是 `PIIGuard.redact_for_cloud(text, lexicon, *, profile)`（sync，第二参数
> 是 lexicon），实体词典由本地 NER `PIIGuard.detect_entities(text)` 产出，见 §10.5。
> 原 `PIIRedactor.redact_for_cloud(text, refiner)`（async、依赖云端 refiner 检测实体）已于
> S4 删除（2026-06-15）。

### 3.2 EntityLexicon

```python
@dataclass(frozen=True)
class EntityLexicon:
    """本地 NER 检测到的实体词典（不可变，便于跨页复用）。"""
    person_names: tuple[str, ...]
    org_names: tuple[str, ...]
```

> 实体检测失败或未开人名/机构名开关时，`PIIGuard.detect_entities` 返回 `None` 作为 lexicon
> （调用方需判空，`redact_snippet(text, None)` 退化为仅正则）。

## 4. 脱敏策略

### 4.1 结构化 PII（正则）

- 手机号：`1[3-9]\d{9}`
- 邮箱：标准邮箱正则
- 身份证：18 位（含校验位）
- 银行卡：13-19 位 + Luhn 校验

默认替换占位符（均可在 `PIIConfig` 中覆盖）：
- 手机：`[手机号]`（`phone_placeholder`）
- 邮箱：`[邮箱]`（`email_placeholder`）
- 身份证：`[身份证号]`（`id_card_placeholder`）
- 银行卡：`[银行卡号]`（`bank_card_placeholder`）

### 4.2 实体检测（本地 NER）

> **S3（2026-06-14）起本地 NER**：`PIIGuard.detect_entities`（spaCy）检测人名/机构名，名字不出
> 本机；其取代的原云端 `detect_pii_entities` 方法链已于 S4 删除（2026-06-15）。详见 §10.5。

现行本地 NER 路径：
- 调用 `PIIGuard.detect_entities(text)`（`privacy/ner.py::SpacyEntityDetector`）检测人名/机构名
- 返回 `EntityLexicon`（`person_names` / `org_names`），检测失败或未开开关时返回 `None`
- 构建 EntityLexicon 并替换实体

默认替换占位符：
- 人名：`[人名]`（`person_name_placeholder`）
- 机构名：`[机构名]`（`org_name_placeholder`）

## 5. 配置

`CustomWord` / `PIIConfig` 都是 pydantic `BaseModel`（全部配置统一迁移到 pydantic）。

```python
class CustomWord(BaseModel):
    """自定义敏感词条目。code 非空时用它做替换，否则回落到 custom_words_placeholder。"""
    model_config = ConfigDict(frozen=True)  # 可 hash
    word: str
    code: str = ""

class PIIConfig(BaseModel):
    enable: bool = False                          # 是否启用 PII 脱敏
    block_cloud_on_detect_failure: bool = True    # 实体检测失败时是否阻断云端调用
    custom_sensitive_words: list[CustomWord] = []
    custom_words_placeholder: str = "[敏感词]"    # 未指定代号时的默认占位符
    # 其它字段详见 data-models.md §4.8
```

API 层 `CustomSensitiveWord`（`api/schemas.py`）是 pydantic 请求模型，接受 `list[str] | list[{word, code?}]`；路由 `_to_custom_words()` 将其统一转为 `CustomWord` 进入 `pii_override`。

### 自定义敏感词 → 代号映射

为了缓解同一占位符大量重复造成的阅读困难，允许用户为每个敏感词指定独立代号：

- `CustomWord(word="张伟", code="化名A")` → 文本中 `张伟` 被替换为 `化名A`。
- `CustomWord(word="某公司")`（未填 code）→ 回落为默认占位符 `[敏感词]`。
- 替换顺序仍按 `word` 长度降序，防止短词先匹配（如「张伟」先于「张伟强」）。
- `RedactionRecord` 按实际使用的 placeholder 聚合计数，多代号场景产生多条记录。

直接复用脱敏函数返回的文本时，内存结果携带已生成区间。重新从文件读取的普通字符串按新原文检查。
文档精修按原词和展示值分配任务内引用。切段会保留完整引用，本地实体检测先恢复原词，确保部分命中的
自定义词仍可被完整的人名覆盖。插图引用先绑定原始 OCR 目录。目录名含任务引用时，以原目录名的摘要
生成输出图片名，同一展示代号下的不同图片各自保存。随后展开正文和定位文件的展示值。
精修缓存把字面文本与引用序号分别保存。续跑按配置和输入匹配摘要，再将序号绑定到本次任务的引用。

代码精修的请求引用仅在本次运行内可逆。每个实际遮盖的值保留独立来源，基线诊断、修复和审计在本机
使用原始拼写，相关头文件也采用相同视图。编译器可能在自由文本中回显部分源码，有引用时请求只发送
诊断分类、错误码、行号和已脱敏的源码窗口。模型移动过的引用在发布时仍展开为原先确定的展示值。

## 6. 失败策略

- 正则脱敏失败：记录 warning，继续流程
- 本地 NER 实体检测失败 + `block_cloud_on_detect_failure=True`：跳过所有云端 LLM 调用
- 本地 NER 实体检测失败 + `block_cloud_on_detect_failure=False`：仅使用正则脱敏结果

## 7. 数据流

```
MergedDocument（合并后）
    │
    ▼ 结构化脱敏 + 实体替换（早期批量版整篇路径，流式版见 §9）
    ├─ 正则脱敏（手机/邮箱/身份证/银行卡）
    ├─ 本地 NER 实体检测（可选，人名/机构名，PIIGuard.detect_entities）
    └─ 实体替换（PIIGuard.redact_for_cloud(text, lexicon)）
    │
    ▼ (脱敏后文本, RedactionRecord[], EntityLexicon)
    │
    → 进入 LLM 精修阶段
```

## 8. 注意事项

- 文件名：`patterns.py` 不是 `regex.py`（避免 mypy 模块名冲突）
- 银行卡校验：使用 Luhn 算法降低误报
- 实体检测：走本地 NER（`PIIGuard.detect_entities`，spaCy），与 LLM provider 无关，名字不出本机
- re-OCR 脱敏：缺口补充时的 re-OCR 文本也需要脱敏

### 8.1 结构化脱敏与 Markdown 保真（#144 第一步）

结构化敏感值在原始输入上识别。凭据的键、分隔空白、引号和值分开定位，保留 Unicode 空白、跨行
缩进、引号、反引号与尾注释。普通行和代码块内的竖线可以是凭据的一部分。凭据和实体字段共用
Markdown 块解析识别的表头和数据行。只有这些行内的未转义竖线才是单元格边界，省略竖线的数据行
仍归属原表格。表头和分隔行从所属列表或引用块取得，数据行须属于同一容器。数学围栏内的竖线按
公式内容读取，脚注正文按自身缩进解析，脚注内仍可包含真实表格。与预览一致的块边界供所有结构化规则共用。
相邻文档照片共享原文块上下文和已确认的重叠行数。跨页上下文只保留当前容器和块的必要起始行。
表格的数据行可被独立 HTML 块打断。启用 PII 时，生成页锚点和插图引用前先登记本地来源，
请求使用编号，下载图片使用来源无关的名字。版面索引、补缺口和预览各自通过同一份登记读取对应字段。
下载包仅收录本次登记并发布的插图。结果标题从已展开的最终正文提取。
文档任务在启动时取得实际可用的精修器。没有精修器时，生产、归并、成稿检查与调试输出统一走本地路径。
本地检查在去掉系统页标记的连续正文上取证，将编辑映回原始位置，供预览锚点与定位共用。
本机接口 `PIIGuard.redact_document(..., for_review=True)` 返回成对的 `review_spans` 和
`review_ids`。核实某次模型命中属于技术用语后，可在同一输入的任务配置
`pii.reviewed_local_entities` 中传入该编号。整份检查输入、字符区间或实体类别改变时，
旧决定失效。本地正式稿与定位共用结果，精修请求继续保守遮盖。可靠署名和显式敏感词优先。
角色署名、提交记录的具名邮箱以及带年份的版权署名可在本机按字段识别。PPT 的页正文与
版面文字各保留完整来源，能对齐的区域复用页内编辑，独有的页眉页脚使用版面来源的检查结果。
对外发布 JSON 时，块、页和版面共用发布页编号。JSON 资源、压缩包和单图读取采用同一文档的发布清单。
原图键仅用于本地关联。清洗页第一次交给脱敏模块前，按页内出现顺序为 OCR 裁图分配编号，
保存编号到原始裁图的映射。只有本次登记的目标才能从该映射复制图片。
已登记的系统引用在创建、切段、精修和渲染之间保持完整，正文中的同形词照常检查。
代码修复请求中的诊断位置以传给模型的源码为准，无法确定列号时保留行号。
表格即使跨页、跨精修请求，已检查的单元格仍沿用原来的边界。成稿按可见正文解析表格，已知来源页的
锚点保留原文坐标。拼接精修结果时恢复原文切点两侧的空白。
shell 单引号中的反斜杠是普通字符，赋值后的下一条命令保留。带语言标记的代码
按其引号语法定位。无语言标记且两种解释都成立时优先保留完整 shell 词后的命令。找不到闭合定界符时，遮盖开引号之后
至行或单元格末尾的值。代码正文的
`tokens_only` 档位沿用既有规则。

邮箱和内部链接等规则独立识别原文。短命中与整条敏感链接相交时，编辑范围须覆盖两者，保留链接的外围
定界符。公网链接的主机通过检查后，继续在参数中识别敏感地址。自定义词在同一份原文上精确匹配，整段命中跨行内代码时也照常替换。相交区间合为一次替换，
用最长命中的占位符，范围相同则按规则顺序。自动链接和 `mailto:` 中只遮盖邮箱值，保留原有定界符。
只有实际替换生成的代号才有来源证据。原文里恰好与代号同形的姓名和更长实体，照常参加字段与实体检查。
自动检测的一个命中可跨多个物理行。应用替换时逐行保留换行、空行、缩进和块前缀，按一个命中统计。
定位文本复用每行实际执行的编辑区间。
进度见 [Issue #144](https://github.com/lyty1997/DocRestore-pro/issues/144)。

## 9. 全链路实体脱敏前置（流式版 · 已落地 2026-06-04）

> 以下是历史实现。文档和 PPT 的现行逐范围检查、失败与缓存契约见
> [#144 出云准入](pii-cloud-egress-gate.md#144-出云准入的显式策略与目标判定)。

> §7 的 `redact_for_cloud(MergedDocument)` 是早期**批量版**整篇脱敏路径。当前**流式版** Pipeline 的 PII 脱敏分散在 producer 与精修链路，见本节。来源：max-effort code-review #1 复核（2026-06-04），用户拍板「全链路精修前脱敏（流式 + 输出兜底）」。

### 9.1 流式版现状

- **结构化 PII（正则）**：精修路径及 PPT 在 OCR 入队前执行结构化规则。关闭精修的普通脱敏文档在本机用原文归并和绑定插图，随后用一次成稿检查合并规则、显式词和实体编辑。见 [本地成稿的输入与交付](pii-entity-overredaction-fix.md#本地成稿的输入与交付)。
- **实体 PII（人名 / 机构名）**：文档模式 `_stream_process` 在积累到 `_PII_DETECT_THRESHOLD` 页后调一次 `_delayed_pii_detect` → 本地 NER `PIIGuard.detect_entities` 构建 `EntityLexicon`（S3 前为云端 `detect_pii_entities`，已于 S4 删除）。

### 9.2 缺口

`EntityLexicon` 目前**只用于 gap-fill 重 OCR 片段**（`_fill_one_gap` 内 `redact_snippet`）。文档主分段精修、PPT 按页精修、最终输出**都未应用它** → 开了 `redact_person_name` / `redact_org_name`，人名 / 机构名仍原样进入云端精修调用、并留在最终输出。属**全链路既有缺口**（文档 + PPT 都中招），非 PPT 独有、非某次提交引入。

### 9.3 设计：流式 + 输出兜底

应用点（复用现成 `redact_snippet(text, lexicon)`，gap-fill 既有路径不动）：

1. **文档主分段**：`_stream_process` 把 `entity_lexicon` 透传到分段精修点，在 `_refine_segment_with_cache` 调用前 `redact_snippet(seg_text, lexicon)`。
2. **PPT 每页**：`_ppt_pipeline` 签名加 `pii_cfg`，按已收页文本构建 lexicon，每页精修前 `redact_snippet(body, lexicon)`。
3. **最终输出兜底**：`_finalize_single_doc` 组装末尾 `redact_snippet(final_md, lexicon)`，覆盖 lexicon 就绪前已精修的"早窗口"段；PPT 组装结果同样兜底。

关键约束 / 决策：

- 保持文档流式（不收齐全文），早窗口靠输出兜底覆盖。
- 实体检测走本地 NER（`PIIGuard.detect_entities`，S4 已取代原「沿用所配置 refiner」的云端检测，2026-06-15），名字不出本机；详见 §10.5。
- `lexicon=None`（未开 name 开关 / 检测失败）→ `redact_snippet(text, None)` 退化为仅正则，零改动、不阻断精修。

### 9.4 验收

- 文档主分段、PPT 每页送精修前：词表内人名 / 机构名已替换。
- 早窗口已精修段含人名 → 最终 `document.md` 兜底后不含。
- `pii.enable=False` 或两 name 开关都关 → 精修入参 / 输出与基线完全一致。
- 检测失败（lexicon=None）→ 仅正则，不抛异常、不阻断。

落地（已实现，2026-06-04）：

- [x] 核心：`_refine_segment_with_cache` 加 `redactor` + `entity_lexicon` kwargs，
  在缓存查找前 `redact_snippet`（缓存键用脱敏后文本，resume 一致）；文档主分段
  与 PPT 按页共用此入口。
- [x] 助手：抽 `_detect_entities(text, llm, pii_cfg)`（`_delayed_pii_detect` 委托它），
  PPT 与短文档兜底复用。
- [x] 文档：`_stream_process` 建 `redactor` + 透传 `entity_lexicon` 到
  `_try_extract_and_refine` 与尾段；页数不足阈值时结尾补建一次词表。
- [x] PPT：`_ppt_pipeline` 接 `pii_cfg`，积累页文本到阈值建词表、每页精修前应用，
  组装前对 `bodies` 做输出兜底（覆盖早窗口页）。
- [x] 输出兜底：`_finalize_single_doc` render 前对 `doc.markdown` 再 `redact_snippet`。
- [x] 回归：`tests/pipeline/test_entity_redaction.py`（核心脱敏 / 无词表不改 /
  检测开关 / PPT 输出兜底 / 关脱敏零改动且不调检测）；`check_quality.sh` 全绿
  （pytest 1025 passed）。

## 10. 上云前脱敏多路绕过修复（#36 · 2026-06-14）

> 来源：2026-06-13 安全审查（High）。§9 落地后仍有三条路径绕过「上云前脱敏」。标准部署（启动级 `PIIConfig.enable=False`、前端按单次任务开 PII）下用户以为开了 PII，实则多路失效。

### 10.1 三条绕过路径与修复

| # | 绕过点 | 现象 | 修复 |
|---|---|---|---|
| ① | `_redact_code_pii`（代码模式 header 实体检测） | `combined` 用**原始** header 拼接后 `detect_pii_entities(combined)` 云端调用，结构化 PII 的 regex 脱敏在该调用**之后**才执行 → 注释里 `Author: 张三 <a@corp.com>` 的邮箱/手机随 combined 裸送云端 | 拼 `combined` **前**先对每个 header `redact_regex_only`（结构化 PII / 凭据 / 自定义词先掉）；人名不被 regex 触及，实体检测仍正常 |
| ② | `_finalize_single_doc`(:2177) / `_fill_one_gap`(:3047) | 读 `self._config.pii`（启动默认 `enable=False`）而非**请求级** `pii_cfg` → 用户单次开 PII 走请求级，这两个 gate 恒 False → gap-fill re-OCR 文本（绕过 producer 逐页 regex 的全新文本）与最终输出实体兜底**不脱敏** | `pii_cfg` 一路透传 `_stream_process → _finalize_single_doc → _maybe_fill_gaps → _fill_gaps → _fill_one_gap`，全程用请求级配置，禁止回落 `self._config.pii` |
| ③ | 代码 prompt 的 `file_path` / `related_snippets`（含外部 `context_root` 片段）/ `path_candidates` / `diagnostics` | refine/rewrite/repair/audit prompt 把上述字段拼进云端调用，未脱敏；其中 repair 诊断在脱敏前算（g++ `summary=output[:1000]` 带 caret 时回显含 PII 的源码行） | 请求级 `pii_cfg` 建 `redact_regex_only` 函数下传三类 refiner；在 `json.dumps` **之前**对这些字段按字段脱敏 |

### 10.2 关键设计

- **请求级配置单一真相源**：`pii_cfg = pii or self._config.pii`（`_stream_pipeline`）一次解析后，三模式分支与所有下游 helper 全用 `pii_cfg`；启动级 `self._config.pii` 仅作为「请求未带」时的回退默认，不在任何 helper 里二次读取。
- **代码 prompt 先脱后序列化**：vector ③ 的脱敏发生在构造 dataclass / 拼 f-string **之前**，`json.dumps` 随后对占位符里任何引号（用户可自定义 placeholder / custom word code）正确转义 → 绝不破坏 JSON。snippets / path / diagnostics 只 `redact_regex_only`（结构化 PII + 凭据 + 自定义词，**不做实体替换**，避免误伤 import 路径 / namespace / 标识符，与 `_redact_code_pii` 正文处理同口径）。
- **PPT 模式经核查为干净**：`_ppt_pipeline` 自 §9 起即正确透传 `pii_cfg`、producer 逐页 regex、每页精修前 `redact_snippet`、组装兜底 + fail-closed，无 `self._config.pii` 误读，本次不改。

### 10.3 验收（已实现，2026-06-14）

- [x] ②：请求级开 PII（`self._config.pii.enable=False`）时 gap-fill re-OCR 文本与最终输出确被脱敏 —— `test_request_level_pii_redacts_reocr_text` / `test_finalize_output_uses_request_pii_when_startup_off`（含「回退 bug 必失败」反验证）。
- [x] ①：header 含 `<a@corp.com>` 时送 `detect_pii_entities` 的入参邮箱 / 手机已掩码、人名仍保留 —— `test_header_structured_pii_masked_before_detect`。
- [x] ③：`file_path` / 外部参考片段 / `diagnostics` 里结构化 PII 在 prompt 中已脱敏且产物仍是合法 JSON —— `test_redact_masks_prompt_fields` / `test_file_path_redacted_in_refine_prompt` + 对照 `test_no_redact_leaves_prompt_fields_raw`。
- [x] 门禁：`mypy --strict` / `ruff` / `typos` 全绿；PII + 代码模式相关测试 140 passed。

### 10.4 后续统一（PIIGuard 收口 + 代码正文 tokens_only，2026-06-14）

#36 修复后把三模式脱敏统一到 `PIIGuard`（`redact_structured` / `redact_for_cloud`，详见
[PII 统一设计](pii-unification.md)）：

- **S1**：所有脱敏调用点收口到 `PIIGuard`，行为逐字节不变。
- **S2 代码档位差异化**：代码**正文 body** 降 `tokens_only`（仅高置信密钥 `sk-`/`gh?_`/`AKIA`/JWT
  + 自定义词），不再跑 KV/手机/邮箱全量正则——否则 `password = get_secret()` 右侧被吞坏代码；
  代码**头部注释**仍 `full`（真 PII 都在注释里）。**prompt 字段（file_path/片段/path_candidates/
  diagnostics）保持 `full`**，不削弱 #36 vector ③ 的保护；文档/PPT 正文不变（仍 `full`）。

### 10.5 本地 NER：人名/机构名不出本机（S3，2026-06-14 已落地）

实体检测从**云端 LLM**（`refiner.detect_pii_entities`）迁到**本地 NER**（spaCy `zh/en_core_web_md`，
CNN，零 torch/transformers，不撞 OCR venv），兑现「名字不出本机」。接缝从 LLM 层下移到隐私层：

- `PIIGuard.detect_entities(text) -> EntityLexicon | None`（`privacy/ner.py::SpacyEntityDetector`，
  进程级惰性单例，PERSON→persons / ORG→orgs）**取代** `CloudLLMRefiner.detect_pii_entities`；
  Pipeline 5 处检测调用点全部改接，`asyncio.to_thread` 卸载阻塞；新增
  `PIIConfig.ner_backend ("spacy"|"none")` + `ner_models`。
- **fail-fast**：开人名/机构名脱敏但 spaCy/模型未装 → 建任务 400 `NER_BACKEND_UNAVAILABLE`
  （`remediable=true`）；`GET /ner/status` 探测 + `POST /ner/setup` 一键装环境（前端 TaskForm 三态 UX）。
- **fail-closed**：运行期检测异常 → `lexicon=None`，`block_cloud_on_detect_failure` 阻断云端精修。
- **已于 S4 删除（2026-06-15）**：原 `PIIRedactor.redact_for_cloud(refiner)`（async）、
  云端 `detect_pii_entities`（`CloudLLMRefiner` / `BaseLLMRefiner` / `LLMRefiner` Protocol）、
  `build_pii_detect_prompt` + `PII_DETECT_SYSTEM_PROMPT`、§9.3 原「检测沿用所配置 refiner」约束
  —— 均已被本地 NER 取代，对应代码（`llm/cloud.py`/`base.py`/`prompts.py`/`privacy/redactor.py`）已清除。
- 选型（spaCy 而非 LAC/GLiNER，含环境冲突原委）与 benchmark 留证：见
  [pii-local-ner.md](pii-local-ner.md) §1 / [ner-benchmark.md](ner-benchmark.md)（人名召回 0.92 达标）。

## 11. Production runtime 日志隐私边界

production host 在导入应用前安装进程级 `Logger.makeRecord` 后置边界；它在标准
`LogRecordFactory` 与 `extra` 合并完成后只处理一次，确保 Uvicorn 的 `color_message`
也在脱敏范围。开发入口不安装，仍保留原始异常和 traceback 供本地调试。production
记录遵守以下强制边界：

- 带 `exc_info` / `exc_text` 的整条记录不得保留自由格式 message、traceback 或异常正文，
  统一收敛为稳定码
  `RUNTIME_LOG_EXCEPTION` 与进程随机密钥生成的 HMAC-SHA256 引用；异常对象同时作为
  `%s` 参数时也应用同一规则，`stack_info` 必须清除。Starlette/Uvicorn 把 lifespan traceback
  已格式化为普通 message 的情形也必须识别并整条不可逆化，不能因 `exc_info=None` 绕过边界。
  中央稳定摘要必须捕获异常 `__str__`、类型身份读取或编码期间抛出的任意 `BaseException`，渲染失败时只用
  安全的类型身份生成引用，不能让摘要过程覆盖原始业务失败或阻断任务终态持久化。调用方必须把异常对象
  原样交给摘要器，不能在参数求值阶段先执行 `str(exc)`，否则恶意或故障的 `__str__` 会绕过中央边界。
- Uvicorn `AccessFormatter` 的五元组与 `DefaultFormatter` 的 `color_message` 仍保留逐项
  脱敏后的位置参数；异常 access record 使用固定安全五元组，异常 `color_message` 必须与正文使用同一
  不可逆引用。日志隐私不得以破坏 formatter 契约或输出字面 `%s` / `%d` 为代价。
- 客户代码文件名是原始文件名，包括 `.cc` / `.py` 以及无扩展名的 `BUILD` /
  `Makefile`。不在中央脱敏器中把所有普通字符串猜成文件名；明确的文件名/路径
  日志调用必须传 `PathLike`，由 production factory 统一替换为 `<path>`，开发日志仍显示
  原值。即使调用方只希望记录 basename，也必须构造 `PathLike` 参数，不能先取 `.name` 退化成普通字符串。

验收必须使用真实 `logging.Formatter` 与 Uvicorn formatter，并覆盖普通参数化日志、
`AccessFormatter` 五元组、TTY `DefaultFormatter` color template、`exc_info` / 预格式化
traceback、异常 access/color 组合，以及代码诊断的真实文件名记录路径。

## 12. 相关文档

- [PII 统一设计](pii-unification.md) - PIIGuard 收口 + 代码正文 tokens_only + 本地 NER 规划
- [PII 本地 NER 详细设计](pii-local-ner.md) - S3 spaCy 选型 + 接缝 + 一键环境配置
- [PII 实体脱敏误伤修复](pii-entity-overredaction-fix.md) - 结构损坏 + 误检根因与修复设计（替换层结构保护 + 词边界 + 词表净化）
- [NER benchmark 留证](ner-benchmark.md) - S3.6 spaCy 召回/速度实测
- [数据模型](data-models.md) - `RedactionRecord`, `PIIConfig`
- [LLM 层](llm.md) - 云端 `detect_pii_entities` 已于 S4 删除（2026-06-15），本地 NER 取代
- [Pipeline](pipeline.md) - PII 脱敏在数据流中的位置
