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

# 机器可读 JSON 结构化导出（#5）

> 设计真相源。实现落地以本文档契约为准；字段以 `backend/docrestore/output/exporters/json_exporter.py` 与本文 §5 契约互为校验。

## 1. 背景与目标

当前主输出是 Markdown / 二进制导出（docx/pdf/xlsx/pptx）。issue #5 要求**额外产出机器可读 JSON**，供下游机器消费；并在**对外 API 层**（`/api/v1`，架构 `architecture.md:38` 的"对外 API 层"）新增端点，让外部调用方直接取这份 JSON —— 与 #4 刚落地的 API Token 管理组成"外部拿 token → 调 JSON 接口"的对接链路。

**核心洞察（决定取数路线）**：OCR 引擎一手输出是 **markdown**（`result.mmd` + 含 grounding 坐标标签的 `result_ori.mmd`），不是 JSON；bbox / 版面 / 行级等几何信息是 pipeline 从 grounding 标签**解析出来的内存态**，部分已落 sidecar。因此对外 JSON 是一份**超集**：

- **既保留几何级信息**（bbox / 版面 / 页），供需要精确还原的消费端（如图书馆系统）；
- **又带最终 markdown 的内容质量**（LLM 精修、跨页去重合并后），供只要正文的消费端（DB / Agent）与二次结构化消费端（Wiki）。

两者以**块级重组对齐**：把 Epic E 高亮"markdown 块 ↔ layout region bbox"那套模糊匹配（`frontend/src/features/task/blockMatch.ts` 的 `matchBlock`）从**前端运行时**下沉到**后端构建时**，烘进产物，并如实带上匹配置信度。

### 消费端画像（契约设计的驱动）

| 消费端 | 取用字段 | detail |
|---|---|---|
| 数据库 | `document.markdown` / `blocks[].text`（表格读 `blocks[].html`） | `content` |
| Agent（LLM 易读） | `document.markdown` | `content` |
| Wiki（二次结构化） | `blocks` + `layout` | `full` |
| 图书馆系统（几何级还原） | `blocks[].geometry` + `layout` + `pages` | `full` |

## 2. 范围与非目标

**范围**：文档模式（doc）与 PPT 模式（ppt）产出对外 JSON。

**非目标（明确不做）**：
- **代码模式（code）不产 JSON** —— 代码模式的交付物是还原出的**源码文件**（`files/` + `files-index.json`），JSON 结构化对它无意义。JSON 端点命中代码任务时返回明确错误（§8），`?formats=json` 下载对代码 doc_dir **跳过**（不失败整包）。
- 不改 OCR / 清洗 / LLM / 脱敏任何处理逻辑；只在**输出层**新增一个精简 sidecar + 在**导出层/API 层**新增读取与重组。
- 不引入新的几何算法：块↔几何 join 复用高亮既有匹配语义，仅移植到 Python。

## 3. 数据源与落盘现状

| 数据 | 来源 | 落盘现状 |
|---|---|---|
| 最终 markdown（精修/去重后） | `document.md` | ✅ 磁盘 |
| 几何：块级 bbox+label+raw文字+image_ref（doc） | `.layout.json`（`output/layout_sidecar.py`） | ✅ 磁盘 |
| 几何：区域 bbox+label+content+image_ref（ppt） | `.ppt_layout.json`（`output/ppt_layout.py`） | ✅ 磁盘 |
| `warnings`（i18n code+params） | `PipelineResult` | ✅ DB（已在 `/results` 透出） |
| `gaps`（内容缺口） | `PipelineResult` | ❌ **仅内存，重启即丢** |
| `redaction_records`（PII 安全：kind/method/placeholder/count） | `PipelineResult` | ❌ **仅内存，重启即丢** |
| `.quality_report.json` | 独立诊断报告 | ✅ 磁盘，但**非** gaps/脱敏 |

**结论**：几何与 markdown 已在磁盘；唯一缺口是 `gaps` / `redaction_summary` 仅内存态 → 需在输出层落一个**精简 meta sidecar**（§7），使对外 JSON 离线可重现、重启不丢。

> 几何 sidecar 里块的 `text` 是 **raw OCR 文字（脱敏后）**，不是精修文；最终 markdown 是**跨页去重合并**后的，几何是**逐页**的（含重叠/重复）。因此几何↔内容不是 1:1，join 必须模糊 + 带置信度（§6）。

## 4. 取数与重组架构

**单一构建函数** `build_document_json(doc_dir, *, detail) -> dict`，被 API 端点与导出器共用。三层在**构建时**重组（现算，不预烘 JSON 落盘，便于将来改进 join）：

1. **内容层** ← `.document.anchored.md`（带 `<!-- page -->` marker 的预览版；缺失则退 `document.md`、页归属为空）：正则解析为块列表（heading / paragraph / code / html_table / image），走 marker 时每块记录**精确源页**；文本为**精修后内容质量**（块文本已剥除 marker）。
2. **几何层** ← 按模式选 `.layout.json`（doc）或 `.ppt_layout.json`（ppt）：逐页 bbox + label + raw文字/content + image_ref + image_size。
3. **语义层** ← `.doc_meta.json`（§7）：gaps + redaction_summary + warnings。

重组：对每个内容块，用 §6 匹配求其几何（bbox/page/label/置信度）；无置信匹配 → `geometry: null`（不塞假 bbox）。`pages` 从几何层逐页汇总；`assets` 从 markdown 图片引用派生（沿用现有 exporter 逻辑）。

**模式判别**（构建时从磁盘探测，写入顶层 `mode`）：
- doc_dir 根有 `files-index.json` → **code** → JSON 不适用（端点报错 / zip 跳过）；
- 否则有 `.ppt_layout.json` → **ppt**；
- 否则 → **doc**（含无几何 sidecar 的退化 doc，见 §10）。

## 5. JSON 契约（schema_version 1）

> 现有未提交的 `json_exporter.py` 是"仅 markdown 反解 + sidecar 原样透传"的有损版，**直接重定义**为下面这套超集（无已发布消费者，无迁移债）。

```jsonc
{
  "schema_version": 1,
  "format": "docrestore.document",
  "mode": "doc",                       // doc | ppt（code 不产 JSON）
  "document": {
    "title": "工作报告",               // 取首个 H1/H2，回退文件名
    "markdown": "# 工作报告\n\n...",    // 完整精修 markdown（content 与 full 均含）
    "blocks": [
      {
        "index": 0,
        "type": "heading",             // heading|paragraph|code|html_table|image
        "text": "工作报告",            // 精修后内容
        "level": 1,                    // heading 专有
        "language": "python",          // code 专有
        "html": "<table>...</table>",  // html_table 专有（表格内容在此，无 text 字段）
        "images": [{"alt": "", "path": "images/x_1.jpg"}],  // 段内图片引用（可选）
        "geometry": {                  // detail=content 时整体省略；见下"匹配语义"
          "page": "IMG_0001.JPG",      // 源页始终精确（页锚点）
          "image_size": [3018, 2753],  // bbox 坐标空间
          "bbox": [240, 180, 1400, 260],
          "label": "paragraph_title",
          "match": {"method": "text_fuzzy", "score": 0.91}  // 见下"匹配语义"
        }
      }
    ]
  },
  "pages": [                           // 页面列表（几何层汇总）
    {"filename": "IMG_0001.JPG", "image_size": [3018, 2753], "block_count": 6}
  ],
  "assets": [                          // 图片列表（markdown 引用派生 + 存在性/大小）
    {"path": "images/x_1.jpg", "alt": "", "exists": true, "size_bytes": 20480}
  ],
  "unreferenced_assets": [{"path": "images/orphan.jpg", "size_bytes": 1024}],
  "warnings": [{"code": "SEGMENT_TRUNCATED", "params": {"n": "2"}}],
  "gaps": [{"after_image": "IMG_0003.JPG", "filled": true}],
  "redaction_summary": [
    {"kind": "person_name", "method": "regex", "placeholder": "化名A", "count": 3}
  ],
  "layout": { /* 对应模式 sidecar 原样透传；detail=content 时省略 */ }
}
```

**块字段按类型异构**：`text` 是通用内容路径（heading/paragraph/code 都有）；`level`
仅 heading、`language` 仅 code、`html` 仅 html_table（表格内容在 `html`，**不产 `text`**——
消费端遍历块取表格内容须读 `html`）、`images` 段内图片（可选）。

**匹配语义（`geometry.match.method`，闭集三值）**：

- `image_ref`：图片块按图片相对路径**精确**命中（score=1.0）。
- `text_fuzzy`：文字块与源页 OCR 区域**模糊**命中（带 score，页内 bbox 近似）。
- `page_only`：**仅知源页、bbox 落空**——此时 `geometry` 非 null 但 `bbox`/`label` 为
  `null`、score=0.0（诚实：页锚点精确，页内定位未达阈值，绝不塞假 bbox）。

`geometry` 整体为 `null` 仅当**源页也未知且无任何命中**。`detail=content` 时整块省略。

### 逐字段来源

| 字段 | 来源 | detail=content |
|---|---|---|
| `mode` / `document.title` | 探测 / 首标题 | ✅ |
| `document.markdown` | `document.md` | ✅ |
| `document.blocks[].{index,type,text,level,language,html,images}` | markdown 反解 | ✅ |
| `document.blocks[].geometry` | 几何层 + §6 匹配 | ❌ 省略 |
| `pages` | 几何层逐页汇总 | ✅（无几何则空数组） |
| `assets` / `unreferenced_assets` | markdown 引用 + 磁盘 | ✅ |
| `warnings` / `gaps` / `redaction_summary` | `.doc_meta.json` | ✅ |
| `layout` | 几何 sidecar 透传 | ❌ 省略 |

## 6. 块 ↔ 几何匹配（移植高亮，带置信度）

### 6.1 精度边界（**已与用户确认：v1 走诚实近似**）

关键事实：`.layout.json` 是 `pipeline.py:1605` **逐页从 `page.layout_regions` 直接建的**——原始逐页 OCR 区域，`text` = raw OCR 脱敏后；它与最终 `document.md` 是**两条独立线**，pipeline **未保留"最终块 ↔ 源区域"血缘**。最终文本经 **去重合并 + PII + LLM refine** 三轮清洗，其中 **LLM refine 改写措辞 + 去重决定哪页胜出**是发散源（PII 不是——两侧走同一 `redact_for_cloud` 闸口，`pipeline.py:1585`，占位符对齐）。因此**能精确的粒度分类型**：

| 元素 | v1 精度 | 依据 |
|---|---|---|
| 插图 / 图表 | ✅ **精确** | `image_ref` 精确串（`images/{stem}_N.ext` 与 `<img src>` 逐字一致，全链保真） |
| 源页归属 `geometry.page` | ✅ **精确到页** | `.document.anchored.md` 的 `<!-- page: xxx -->` 锚点（`renderer.py:39` `ANCHORED_DOCUMENT_FILENAME`） |
| 页内文字块 `bbox` | ⚠️ **近似** | 模糊文字相似度（raw OCR ↔ 精修文，阈值 0.5），带 `score`，不命中 `null` |

**未来增量（非本期）**：页内文字块的"几何级精确"可镜像代码模式 `build_refined_line_map`（`code_layout_sidecar.py:137`，difflib 跨精修对齐 + `line_provenance` 选胜出页）——需在合并阶段透传源区域血缘，pipeline 改动大，收益主要是消除模糊误命中，故拆为 #5 之后的独立增量。

### 6.2 匹配实现

后端新增纯函数 `output/block_geo_match.py`，**逐字对齐**移植 `blockMatch.ts` 语义（避免造第二套算法，前后端可交叉验证）：

- `normalize_for_match(text)`：转小写 → 去空白/标点/符号（`\s\p{P}\p{S}`）→ 截前 40 字；
- `overlap_score(a,b)`：一者为另一者子串 → 1.0；否则最长公共子串 / 较短串长；
- `match_block(candidates, cursor_text)`：候选里取重合度最高者，`< 0.5` → None（**不匹配优于错匹配**）。

**分类型匹配**（构建时先用 `.document.anchored.md` 的页锚点给每个内容块定**精确页**，再据此收窄候选）：
- 图片块（image）：按 `image_ref` **精确匹配**该页几何块，`method="image_ref"`、`score=1.0`；
- 文字块（heading/paragraph/html_table）：候选**收窄到本页**几何块（页锚点已知），精修文 ↔ raw文字 `match_block` 求 bbox，`method="text_fuzzy"` + `score`（页内收窄大幅减少跨页误配）；
- 页已知但无候选/低于阈值：`method="page_only"`、`bbox`/`label`=`null`、score=0.0（源页仍精确）；页与 bbox 都无 → `geometry=null`。

**诚实红线（不埋雷）**：join 是启发式，`match.score`、`method` 与 `geometry:null` **如实透出**，消费端可按 `score` 阈值/`method` 自行取舍，绝不用假 bbox 冒充精确。`geometry.page` 始终精确（即便 `bbox` 落空也给出源页）。

## 7. 新增落盘：`.doc_meta.json`

新增纯模块 `output/doc_meta_sidecar.py`（dataclass + 宽松序列化，镜像 `layout_sidecar.py` 风格），在输出层落盘：

```jsonc
{
  "version": 1,
  "gaps": [{"after_image": "IMG_0003.JPG", "filled": true}],
  "redaction_summary": [{"kind": "person_name", "method": "regex", "placeholder": "化名A", "count": 3}],
  "warnings": [{"code": "SEGMENT_TRUNCATED", "params": {"n": "2"}}]
}
```

- **落点（实现）**：`Pipeline._write_doc_meta_sidecar` 在 `_stream_pipeline` 收尾、`result.warnings` 补全**引擎降级项之后**调用（doc/ppt 走，代码模式 `code_enabled=True` 内部跳过），每个 doc_dir 落一份 `output_dir/{doc_dir}/.doc_meta.json`。选这个 seam 而非 per-mode 方法内，是为了拿到**已终结的** warnings。写失败仅 `logger.warning` 不阻断主流程（降级留痕，见 §10）。
- **PII 面**：`redaction_summary` 只含 kind/method/placeholder/count（`RedactionRecord` 设计即不含原文 PII，`models.py:152`）；`gaps` 只留 `after_image` + `filled`（缺口的补充正文已在 `document.markdown` 内，不重复且不额外暴露上下文）；`warnings` 是 i18n code+params。**全字段 PII 安全**，符合 #5"不写敏感内容进 JSON"。
- **v1 限制（已与用户确认）**：管线当前把 `redaction_records` 恒设为 `[]`（redactor 计数在 `guard.redact_for_cloud` 各 seam 被丢弃），故 `redaction_summary` **v1 诚实留空**（空数组，非假数据）。落盘/构建链路已就绪，待独立增量把 redactor 计数累加进 `PipelineResult.redaction_records` 即自动生效。`gaps` / `warnings` v1 即为真实数据。
- dot 前缀=内部文件，不进下载 zip / asset 白名单。

## 8. 对外 API 端点（`/api/v1`）

新增两个只读端点，挂在主 `router`（`app.py:406-407` 已统一 `Depends(require_auth)`，自动继承 device/API token 鉴权 → 天然是"对外对接"端点）：

| 方法 | 路径 | 描述 |
|---|---|---|
| `GET` | `/tasks/{id}/result.json?detail=full` | 首个子文档结构化 JSON（镜像 `/result`） |
| `GET` | `/tasks/{id}/results/{index}/result.json?detail=full` | 按索引取单个子文档（镜像 `/results` + index） |

- **响应**：`application/json`，由 `build_document_json` **实时构建**（纯文件读 + 正则 + 匹配，无子进程，offload 到 `asyncio.to_thread`）。
- **`detail`**：类型为 `Literal["full","content"]`，`full`（默认）= 超集；`content` = 省 `layout` + `blocks[].geometry`（DB/Agent 轻量体，减少转换损耗）。非法值由 FastAPI 查询校验拦为 **422**（比自定义 400 更符合"查询参数校验失败"语义）。
- **code 模式拒绝**：`build_document_json` 探测到 code（`files-index.json`/`.code_layout.json`）或缺 `document.md` → 抛 `JsonExportNotAvailable`，端点映射 `ApiBusinessError(JSON_NOT_AVAILABLE, 404, "该结果不产出结构化 JSON（代码模式或缺 document.md）")`。新增错误码 `JSON_NOT_AVAILABLE`（`errors.py` 枚举 + 三语 i18n `errors.api.json_not_available`）。
- **未完成/不存在/越界**：沿用现有语义（任务不存在 / 未完成 404；索引越界 400）。
- **安全**：doc_dir 由 `task.results` 的受控 `doc_dir` 派生，不接受用户任意路径；`build_document_json` 内 asset 解析沿用现有路径穿越守卫（`_safe_relative_asset`）。

## 9. 导出器注册（`?formats=json` → zip）

- `JsonExporter` 注册进 `EXPORTERS`（`exporters/__init__.py:40`），`suffix="json"`。`?formats=json` 走现有 `_ensure_export_product` 缓存 + 原子落位（`export_to_cache`）链路，把 `document.json` 打进下载 zip。
- **缓存键**：现有按 `document.md` 内容哈希。JSON 还依赖几何 sidecar + `.doc_meta.json`，**但这些在同一次任务收尾一并生成、之后不变**，且"重跑清缓存"（`clear_export_caches`）已覆盖 resume 场景，故复用现有键安全。
- **code doc_dir 跳过**：`_add_exports_to_zip` 捕获 `JsonExportNotAvailable` → `continue`（跳过该 doc_dir 的 json，`logger.info` 留痕），不使整包失败；其余格式/产物照常。

## 10. 向后兼容与旧任务降级

- **旧任务无 `.doc_meta.json`**：`warnings/gaps/redaction_summary` 退化为空数组；不报错。端点与导出器统一只读磁盘 sidecar（不掺 `task.result` 内存态），保证同一 doc_dir 的 JSON 两条路径一致。
- **无几何 sidecar 的 doc**（非 VL 引擎/捕获失败）：`pages=[]`、所有块 `geometry=null`、`layout` 省略；`document.markdown` + `blocks.text` 仍完整 → JSON 仍可用（内容级消费端无损）。
- **降级留痕**：`.doc_meta.json` 写失败 `logger.warning`；构建时任一子源缺失按上面退化并保持顶层稳定字段，不静默改变结构。

## 11. 安全

- **PII**：见 §7，meta 三字段与 markdown 均为**出云闸口脱敏后**产物；不写密钥/内部绝对路径（`layout` 透传的是相对引用与像素坐标，无路径泄露）。
- **路径穿越**：asset/几何解析复用现有 `_safe_relative_asset`（拒绝绝对路径 / `..`，`resolve` + `is_relative_to` 双检）。
- **鉴权**：端点继承 `require_auth`；外部对接用 API Token（#4）。

## 12. 测试计划

| 层 | 用例（从输入派生断言，禁写死数据集标识符） |
|---|---|
| `block_geo_match` | normalize/overlap/match 阈值边界、子串命中、空串、平手取先遇 |
| `doc_meta_sidecar` | to_dict/from_dict 往返、坏字段宽松跳过、缺文件→None |
| `build_document_json`（doc） | 构造 md+`.layout.json`+meta fixture → 断言 blocks 精修文本、geometry 命中/`null`、pages 汇总、warnings/gaps/redaction 透出 |
| `build_document_json`（ppt） | `.ppt_layout.json` fixture → `mode=ppt`、几何 join |
| `detail=content` | 断言无 `layout` / `blocks[].geometry`，其余在 |
| code 跳过 | 造 `files-index.json` → 端点 404 `JSON_NOT_AVAILABLE`、zip 无 json |
| 端点 | `/result.json` 命中/未完成 404/越界 400/`detail` 非法 400 |
| 导出 | `?formats=json` → zip 内 `document.json` 可解析且 schema 版本正确 |

覆盖率目标：新模块 ≥ 80%。断言"含关键内容"时从 fixture 输入派生关键短语，不写死固定串（遵 CLAUDE.md 测试规则）。

## 13. 工程评估

**刚刚好**：
- 不欠工程：几何 + 内容 + 语义三层各有独立失败模式与消费端，超集 + `detail` 开关正好覆盖 DB/Agent/Wiki/图书馆四类需求；缺口字段落盘使产物离线可重现。
- 不过度工程：不预烘 JSON 落盘（现算，避免陈旧 + markdown 重复存）；不造新匹配算法（移植高亮既有语义）；code 明确不做（交付物是源码文件）。
- 复用优先：`matchBlock` 语义、`layout_sidecar` 序列化风格、`export_to_cache` 原子落位、`_safe_relative_asset` 守卫、`/result`+`/results` 路由范式，均复用。

## 14. 落地清单（子任务，逐个有证据闭环）

1. `output/block_geo_match.py`（移植 matchBlock）+ 单测。
2. `output/doc_meta_sidecar.py`（dataclass/序列化）+ 单测。
3. 输出层落 `.doc_meta.json`（doc/ppt 收尾）+ 单测（含写失败告警）。
4. 重写 `output/exporters/json_exporter.py`：`build_document_json(doc_dir, *, detail)` 三层重组 + 模式判别 + `JsonExporter`；注册进 `EXPORTERS`。
5. API 端点 `/result.json` + `/results/{index}/result.json` + `detail` + `JSON_NOT_AVAILABLE` 错误码（三语 i18n）+ 端点测。
6. `?formats=json` zip 集成 + code doc_dir 跳过 + 集成测。
7. 文档：本文定稿 + `export-mode.md` 增 json 格式 + `api.md` §3.3 增端点 + 必要时 `architecture.md`。
8. 质量门禁 `scripts/check_quality.sh` EXIT=0；`docs/zh/progress.md` 收尾 + memory。
9. 独立 commit（#5 验收第 4 条）。

