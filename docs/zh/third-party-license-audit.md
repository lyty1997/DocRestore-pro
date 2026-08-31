<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# DocRestore Pro 第三方许可审计（开发期）

> 审计日期：2026-07-30
>
> 状态：**已完成源码树与当前依赖声明的第一轮审计；不代表任何安装包已经获准对外分发。**
>
> 本文用于工程决策，不替代适用法域律师的正式意见。外部发行 `C0` 已按产品计划暂缓；继续开发不受影响，
> 但新增依赖、模型和素材必须在进入发行路径前登记。

## 1. 结论

当前可以继续采用“闭源商业产品 + 开源/第三方组件”的架构，第三方组件不会因为被产品使用而变成
DocRestore 的专有资产。审计结果分为三类：

| 级别 | 含义 | 当前代表项 |
|---|---|---|
| A：可继续使用 | 上游许可原则上兼容闭源商用；发行时仍须锁版本、保留许可和版权通知 | 轻量 Python 主运行时、前端运行依赖、Paddle/DeepSeek 主体代码和模型 |
| B：有条件 | 可以设计合规交付，但需要额外 notice、源码可得性、可替换性、精确物料或单独协议 | OpenCV/PDFium、LGPL 库、KaTeX 字体、NVIDIA runtime、Pandoc/LibreOffice |
| X：发行阻塞或排除 | 当前没有足够再分发依据，或附加条件不适合首版产品 | `aistudio-sdk`、未处理的 `easydict`、未核权图片和现有品牌素材 |

因此，**轻量主程序适合作为未来首个商业包的候选；当前完整 Paddle/DeepSeek/GPU 开发环境不应直接复制
给客户**。这不是说 OCR 不能商业化，而是商业安装包必须从精确锁定的物料重新构建，不能把现有 Conda
环境、模型缓存或整个工作目录压缩后交付。

## 2. 审计范围与限制

本轮核对了：

- `pyproject.toml` 的 Python 直接依赖、optional extras 和本机解析样本；
- `scripts/setup_*.sh` 中的 pip、Conda、Git 和模型下载入口；
- `frontend/package-lock.json` 的完整依赖图、已安装包元数据与许可证文件；
- PaddleOCR、DeepSeek-OCR-2、spaCy 模型、PDF/Office 导出工具和 NVIDIA runtime；
- 仓库内 Logo、图标、字体入口、测试图片和 OCR fixture。

本轮仍不能形成最终 `THIRD_PARTY_NOTICES` 或 SBOM，原因是：

1. Python 主依赖大多只写 `>=`，没有跨 Windows/Linux、CPU/GPU 的 lock 与 hash；
2. PaddleOCR、PaddleX、DeepSeek 仓库和模型仍有动态解析或可变 `main`；
3. 当前没有真实 Windows 安装包、OCI 镜像或 `frontend/dist` 可做逐文件审计；
4. 本机环境和缓存包含历史、开发及评测组件，不能视为产品物料清单。

下文的“可商用”是上游许可层面的初步结论，不等于“当前这个未锁定版本可以原样随包分发”。

## 3. Python 主运行时

### 3.1 直接依赖

| 组件 | 当前上游许可判断 | 工程处理 |
|---|---|---|
| `aiofiles` | Apache-2.0 | 保留 LICENSE；如实际包带 NOTICE，一并保留 |
| `aiosqlite` | MIT | 保留版权和 MIT 全文 |
| `fastapi` | MIT | 同上 |
| `litellm` core | MIT | 仅使用 MIT core，不引入上游另行商业许可的 enterprise 内容 |
| `numpy` | BSD/MIT/0BSD/Zlib/CC0 等组合 | 原样保留实际 wheel 的完整 licenses，包括 OpenBLAS/GCC runtime notices |
| `opencv-python-headless` | OpenCV Apache-2.0，wheel 含原生第三方组件 | 原样保留 `LICENSE.txt` 和 `LICENSE-3RD-PARTY.txt`；按实际 wheel 处理 FFmpeg 等 LGPL 义务 |
| `openpyxl` | MIT | 保留版权和 MIT 全文 |
| `Pillow` | MIT-CMU | 保留完整许可及名称使用限制 |
| `pypdfium2` | wrapper 为 Apache-2.0 OR BSD-3-Clause，PDFium 另含多项第三方许可 | 保留实际 wheel 的 `BUILD_LICENSES`/许可集合，不能只写 wrapper 许可 |
| `python-pptx` | MIT | 保留版权和 MIT 全文 |
| `python-multipart` | Apache-2.0 | 保留 LICENSE/NOTICE |
| `uvicorn` | BSD-3-Clause | 保留版权、条件和免责声明 |
| `websockets` | BSD-3-Clause | 同上 |

这些依赖整体与闭源商用兼容，但二进制 wheel 的实际义务比 PyPI 首页的一行 `License` 更宽。尤其
NumPy、OpenCV 和 PDFium 必须从最终 wheel 收集原始许可文件，不能用一份通用 BSD/Apache 文本替代。

### 3.2 OCR 与 NER extras

| 组件 | 许可 | 决策 |
|---|---|---|
| `einops` | MIT | A；锁版本后可进入候选物料 |
| `addict` | MIT | A；锁版本后可进入候选物料 |
| `easydict` | LGPL-3.0 | B/X；开发可用，商业包优先替换。若保留，须按 LGPL 设计动态可替换、notice、源码可得性和 EULA 例外 |
| spaCy | MIT | A；锁定 exact wheel |
| `en_core_web_md` 3.8.0 | 模型包标记 MIT，来源清单含 OntoNotes、WordNet、CC0 vectors | A；原样携带模型的 LICENSE 与 `LICENSES_SOURCES` |
| `zh_core_web_md` 3.8.0 | 模型包标记 MIT，来源清单含 OntoNotes 和 Explosion vectors | A；原样携带模型的 LICENSE 与来源清单 |

spaCy 的中英文模型不是仅凭“spaCy 代码是 MIT”推导得出结论；本轮核对的是 3.8.0 官方模型条目。正式
构建不得再用 `python -m spacy download` 动态选择最新版，必须固定官方 wheel、SHA256 和来源清单。

`easydict` 并不会因为 LGPL 自动要求整个 DocRestore 开源，但它会显著增加冻结式 Windows 安装包的
合规设计。首版更稳妥的选择是删除/替换该依赖，或先不把 DeepSeek OCR 环境随包交付。

### 3.3 开发与契约测试依赖

| 组件 | 许可 | 决策 |
|---|---|---|
| `jsonschema` | MIT | A；仅用于 WIT-03 的独立 Draft 2020-12 契约观测，放在 `dev` extra，不加入产品 runtime 依赖或客户发行物 |

本项在开发环境核对的版本为 `4.23.0`，package metadata 声明 MIT；它仍遵循 `C0` 的精确版本/
hash 规则，且不因当前是 dev dependency 而允许将整个本机开发环境打入发行物。

## 4. OCR、模型与 GPU 栈

### 4.1 主体许可

| 组件 | 上游许可 | 当前结论 |
|---|---|---|
| PaddlePaddle / PaddleOCR / PaddleX | Apache-2.0 | 本体可闭源商用；保留许可、NOTICE 和修改声明 |
| PaddleOCR-VL、PP-OCRv5/v6、版面模型 | 当前官方模型卡通常标记 Apache-2.0 | 只打包实际使用的模型，并逐个锁 revision、文件 hash 和模型卡 |
| DeepSeek-OCR-2 代码与官方权重 | Apache-2.0 | 可商用；当前 `main` 和模型下载未锁定，尚不可进入发行物 |
| PyTorch / torchvision | BSD-3-Clause | 本体兼容；实际 CUDA wheels 另含 NVIDIA 专有组件 |
| vLLM / transformers / tokenizers | Apache-2.0 | 本体兼容；传递依赖和实际 wheel 仍需锁定 |
| FlashAttention | BSD-3-Clause | 本体兼容；保留通知 |

### 4.2 当前阻塞

1. **`aistudio-sdk` 未找到明确再分发许可。** 当前 PaddleX 解析样本将其作为必需依赖；PyPI 元数据为
   `License: UNKNOWN`，wheel 未见 LICENSE/COPYING/NOTICE，源码头使用“All Rights Reserved”。
   在上游补充明确授权或提供书面许可前，不得随商业包分发。
2. **下载身份不固定。** `setup_deepseek_ocr.sh` 克隆可变 `main`，模型下载未固定 revision；Paddle
   安装脚本也会动态解析 `paddleocr[doc-parser]` 和生成式服务依赖。
3. **传递依赖有弱 copyleft。** 实际 Paddle/vLLM 解析结果可能包含 FFmpeg、Qt、`crc32c`、
   `cssutils`、`encutils`、`soxr` 等 LGPL 组件。它们通常可以与闭源软件共同分发，但必须按最终
   artifact 履行 notice、源码可得性、修改/替换和适用的 relink 要求。
4. **NVIDIA 不是普通开源依赖。** CUDA、cuDNN、cuBLAS 等只能按 NVIDIA EULA 中明确的
   redistributable 范围交付。不能把完整 CUDA toolkit、Conda GPU 环境或本机 `.so`/`.dll` 集合复制
   给客户。
5. DeepSeek 上游 requirements 还列出 PyMuPDF；项目当前安装脚本并未安装它。PyMuPDF 是
   AGPL-3.0/商业双许可，后续不得因“补齐上游依赖”而未经审批加入闭源发行物。

现阶段建议把 OCR/GPU 环境视为独立可选物料：开发机继续使用，产品安装包则等待分平台 lock、模型清单
和再分发方案。若希望先做在线安装器，可以由安装器下载经批准的精确组件，但“客户现场下载”也不自动
消除许可证义务或服务条款限制。

## 5. 前端依赖与字体

`frontend/package-lock.json` 当前记录 650 个非根路径条目、643 个唯一 `name@version`。运行依赖图
有 200 个路径条目、199 个唯一规格：

- MIT：195；
- BSD-2-Clause：2；
- ISC：2；
- GPL/AGPL/LGPL/MPL/未知：0。

因此，前端运行代码原则上适合闭源商业分发。开发图中的 MPL-2.0、CC-BY-4.0 等目前仅作为
build/test/lint 工具；只交付 Vite 静态产物时通常不进入运行包，**不得把 `node_modules` 作为产品
内容一起交付**。

仍需处理：

1. `@arnog/colors@0.5.0` 声明 MIT，但 tarball 缺 LICENSE 和可还原的版权 notice，上游仓库链接已
   失效；它会经 MathLive/compute-engine 进入运行图。`C0` 前必须升级、替换，或取得上游正式 notice，
   不能自行猜测版权行。
2. KaTeX 包级为 MIT，但发行产物会带入受 SIL Open Font License 1.1 管理的字体/部分 glyph 数据。
   必须随包携带 MIT、OFL-1.1 和对应字体版权；修改、子集化字体时另审 Reserved Font Name 要求。
3. Marked 的完整 LICENSE 还包含原始 Markdown 实现的 BSD 式通知；随包保留上游完整文件，不要仅生成
   一份通用 MIT 文本。
4. `rehype-katex`、`remark-math` 的 tarball 没独立许可文件，但官方 monorepo 提供 MIT
   notice；最终 notices 应从官方源补入。
5. lock 的 `resolved` 指向 npm 镜像。正式构建应在干净环境执行 `npm ci`，校验 integrity，并记录
   批准的 registry/mirror；现有 `node_modules` 有 extraneous 包，不得作为 SBOM 输入。

当前没有 `frontend/dist`，所以本轮只能确认“锁文件运行图上界”；最终 bundle 仍须重新扫描。

## 6. 外部工具、运行时与基础环境

| 工具/环境 | 当前判断 | 首版建议 |
|---|---|---|
| WeasyPrint | BSD-3-Clause，本体兼容 | 若随包交付，继续审其 Cairo/Pango/字体等系统依赖 |
| Pandoc | GPL-2.0-or-later，当前以独立进程调用 | 可合规商用，但随包分发须提供 GPL notice/对应源码；首版可作为客户前置依赖 |
| LibreOffice | MPL-2.0/LGPL 及大量第三方组件 | 首版作为外部前置依赖；若内嵌安装则原样保留完整许可证集合 |
| Node.js | MIT + 大量 bundled third-party notices | 若只用来构建前端，不进入运行包；若公式运行时需要 Node，则按真实发行物审计 |
| Chromium | BSD-3-Clause 主体 + 大量第三方组件 | 当前仅开发截图脚本使用，排除产品包 |
| OpenSSL CLI | 当前仅供 `scripts/offline_backup.py` 在本人受控设备上加密与复验私有备份 | 作为主机/WSL 运维前置依赖，不加入 Python 产品运行依赖、不复制系统二进制；若未来随包交付，按实际锁定版本纳入 SBOM、notice 与许可复核 |
| Conda/Anaconda | 工具、发行版和 channel 内容分别受各自条款约束 | 不复制现有 Anaconda 环境；Windows 优先评估独立 Python runtime、Miniforge/micromamba |
| CUDA/NVIDIA | 专有 EULA | 客户安装驱动，或仅交付明确允许再分发的 runtime/经审核的官方镜像 |

Linux、Windows 或容器并不改变上游许可证，但会改变实际进入包中的 wheel、DLL、字体、系统库和
runtime，因此必须按平台分别生成 lock、SBOM 和 notice。

## 7. 图片、Logo、图标和测试数据

| 资产 | 发现 | 处理 |
|---|---|---|
| `test_images/book_photos/` | 10 张书页实拍，含书籍内容及 EXIF | 仅内部测试；禁止进入安装包、Demo、宣传图和支持包 |
| `test_images/screen_photos/` | 11 张公开基线测试照片 | 仍按开发测试数据处理，不进入运行包；用于宣传前逐张复核、去 EXIF |
| OCR acceptance JSON | 主要是 hash/指标，但与书页样本关联 | 仅内部测试，不随商业包交付 |
| `frontend/public/icons.svg` | 含 GitHub、Discord、X、Bluesky 品牌图形，当前未使用 | 从商业构建 allowlist 排除；第三方商标不因源码许可而获得使用权 |
| 公开基线 `logo_light.png` | C2PA 元数据明确记录由 Google Generative AI 创建并应用 SynthID | 作为公开历史与 provenance 保留；不把旧 payload 当作当前专有品牌资产 |
| 当前 `logo_dark.png`、`logo_light.png` | 2026-07-31 由持权主体替换；当前 payload 未携带旧文件的 Google C2PA/SynthID 元数据，精确路径与 SHA-256 已纳入商业二进制门禁 | 可用于内部开发；对外品牌发布前仍须保存设计源文件、创作/委托记录、工具条款、素材清单和必要转让 |
| `favicon.svg` | 已进入公开前身，来源记录不足 | 品牌发布前替换或补齐来源与权利记录 |
| KaTeX webfonts | 会通过前端 CSS 进入真实 bundle | 作为 OFL-1.1 第三方字体交付，不标为 DocRestore 专有资产 |

Apache-2.0 的公开代码许可不等于第三方商标许可；C2PA 只证明该文件的生成/编辑来源，不建立可独占的
权利链；反过来，当前文件不再携带 C2PA/SynthID 也不自动证明权属。产品仍在开发，当前替换 Logo
可以继续用于本地界面，但在注册商标、宣传或正式销售前仍要补齐可审计的创作与权利证据。

## 8. 开发期规则与 `C0` 前任务

### 8.1 现在就执行

- 新增 Python/npm/系统依赖时记录用途、来源和预期发行形态；
- 测试图片、模型缓存、整个 Conda 环境和 `node_modules` 保持在发行 allowlist 之外；
- 不新增 PyMuPDF、AGPL/SSPL、非商用或无明确许可证组件，除非先做商业许可决策；
- 不把“本机能运行”当成“允许复制给客户”。

### 8.2 安装包路线启动后执行

1. 按 Windows/Linux、CPU/GPU 分别生成精确 lock、hash 和下载源；
2. 选择有限的 OCR 模型并固定 Git commit、model revision 和逐文件 SHA256；
3. 从真实 wheel、npm bundle、模型包和 native runtime 生成 CycloneDX/SPDX SBOM；
4. 原样收集每个 artifact 内的 LICENSE/NOTICE/字体许可和对应源码提供方式；
5. 解决 `aistudio-sdk`、`easydict`、`@arnog/colors`、NVIDIA runtime 和正式 Logo；
6. 用显式 allowlist 构建真实 Windows 安装包/容器，再做逐文件许可证与泄漏复核。

`C0` 只有在“最终交付物里的每一个文件都能说明来源、版本、hash、许可和再分发依据”时才可通过。

## 9. 主要上游依据

- [PaddleOCR License](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE)
- [PaddlePaddle License](https://github.com/PaddlePaddle/Paddle/blob/develop/LICENSE)
- [PaddleOCR-VL-1.6 模型卡](https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.6)
- [DeepSeek-OCR-2 仓库](https://github.com/deepseek-ai/DeepSeek-OCR-2)
- [DeepSeek-OCR-2 模型卡](https://huggingface.co/deepseek-ai/DeepSeek-OCR-2)
- [spaCy 中文模型 3.8.0](https://spacy.io/models/zh#zh_core_web_md)
- [spaCy 英文模型 3.8.0 元数据](https://raw.githubusercontent.com/explosion/spacy-models/master/meta/en_core_web_md-3.8.0.json)
- [`easydict` PyPI](https://pypi.org/project/easydict/)
- [`aistudio-sdk` PyPI](https://pypi.org/project/aistudio-sdk/)
- [`pypdfium2` PyPI](https://pypi.org/project/pypdfium2/)
- [OpenCV Python wheel third-party licenses](https://github.com/opencv/opencv-python/blob/master/LICENSE-3RD-PARTY.txt)
- [PyMuPDF 许可说明](https://pymupdf.readthedocs.io/en/latest/faq/index.html)
- [NVIDIA CUDA EULA](https://docs.nvidia.com/cuda/pdf/EULA.pdf)
- [LibreOffice licenses](https://www.libreoffice.org/licenses/)
- [Pandoc 官网与 GPL 说明](https://pandoc.org/)
- [KaTeX License/OFL 来源](https://github.com/KaTeX/KaTeX/blob/v0.16.47/src/stretchy.ts#L73-L76)
- [SIL OFL FAQ](https://openfontlicense.org/ofl-faq/)
- [Marked 完整许可证](https://github.com/markedjs/marked/blob/v18.0.2/LICENSE.md)
- [Anaconda legal](https://www.anaconda.com/legal)
- [Google 对 C2PA/SynthID 的说明](https://support.google.com/gemini/answer/16722517)
