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

# Pipeline 编排层（pipeline/）

## 1. 职责

Pipeline 是端到端编排层，负责把各处理模块按确定顺序串起来，并对任务生命周期、进度上报、GPU 资源进行统一管理。

核心职责：

- **文档处理流水线**：
  OCR → 清洗 → 去重合并 → PII 脱敏（可选）→ 分段精修 → 重组 → 缺口补充（可选）→ 整篇精修（可选）→ 输出
- **任务生命周期**：由 `TaskManager` 驱动 `Pipeline.process()`，维护任务状态（PENDING/PROCESSING/COMPLETED/FAILED）。
- **输入摄取**：根层 PDF 会先渲染为页图再进入 OCR；根层 PPTX 会直接解析为 Markdown + images/，不进入 OCR。
  脱敏任务在分流前核对整个输出树。PPTX 直解析尚不支持隐私脱敏，启用时在写入正文和预览前拒绝。
  PPTX 直解析发布前移除上一版的质量、语义和版面记录。取消时等正文与原件绑定、
  幻灯片预览的在途写入退出，再释放输出目录。
  以 `.pptx_images` 登记直解析插图，普通 OCR 用 `.public_images`，私有图文用
  `.published_images`。只按最后成功发布的这一份清单提供图片，发布空清单照样生效。
  普通代码模式发布空图片清单并失效上一轮预览正文。文件留在磁盘不代表交付。
  手工裁图在分册写占用内先核对当前清单，合并新图后在同目录
  [原子替换清单](https://docs.python.org/3/library/os.html#os.replace)，登记失败回收本次裁图。
  旧版无清单的历史任务保留原来的读取方式。多种清单并存或格式损坏时无法确定本轮插图，
  禁止按文件顺序猜测，保留文件供检查。
  当源图名含空格、括号或 URL 分隔符等字符时，复用同名页的独立缓存与摘要文件名，
  原页名仍用于来源定位。页标的冒号后只消费一个分隔空格，保留页名开头的空格及单个
  `>`。行分隔符或 `-->` 会截断[页标注释](https://spec.commonmark.org/0.31.2/#html-blocks)，
  输入含这些字符时，在送识前明确报错，避免下载版出现原始页名。
  渲染器只改写经 Markdown 解析确认的目标，支持带嵌套方括号、
  行内代码或转义字符的替代文字。无效语法保持原文。
  任务重启、资料库和 JSON 导出共用预览校验。预览须等于成稿或能按生成规则剥除独立页标后还原
  成稿，无法核对时只使用成稿。整篇精修分块后按来源补齐缺少的分隔，不裁剪行末空格。
  整篇精修只在归并时登记的唯一页标前分块。脱敏模式采用任务内页名，不向请求补入原名。
  截断重试的局部文本没有完整页表，优先避开所有独立候选行周围的重叠区。此处只决定
  如何划分请求，不能据候选行删除正文或授予原图访问权。
  预览和下载保留代码、公式及完整表格内的空行、首行缩进及行末空格。跨页的代码
  和表格按起始页标记块，后续正文使用最近的有效页标。示例里的同形标记保留为正文。
  分段重组、整篇精修、缓存复用和发布前，核对归并稿的完整页标行顺序、次数及可比正文所在页。
  标记本身可能跨代码围栏或 HTML 块，因此不能只数顶层 HTML 注释。页标缺失、复制、换名、
  重排或保留的正文跨页移动时，保留已核对的输入稿，撤销不合格缓存并报告来源保留告警。
  同页内的格式调整仍可采用。页标校验无法证明任意改写后的文字与来源语义一致。
  有登记名单时仅剥离名单内的独立页标，其他同形注释即使位于顶层也保留在成稿中。
  本机直接成稿没有模型请求页名，不能把形似模型页号的示例从原文扣除。生成时同一登记
  页名出现多次且无法区分示例和页界时，停止发布该分册。脱敏检查不豁免这些同名行。
  [结果接口](api.md)、导出和资料库使用分册在转换时的名单，重启和编辑不从当前目录补录文件名。
  预览只有剥离本册登记的唯一标记才能复原成稿时，才可用于绑定照片和定位。
  对旧预览仅兼容剥离页标后才相接的空行，不通过压缩预览内原有的连续空行来推断同版。
  PDF 渲染清单保留仍在磁盘上的历史页摘要。只排除同名且摘要仍匹配的旧页，
  缓存命中也复核。未证实的混入图片照常识别，提示核对，不绑定整份 PDF。
  输入树内渲染时，若目标页名已被无法核实的文件占用，整册改用未占用的页名前缀，
  保留原文件。独立的渲染缓存目录仍可重建损坏页。
- **脱敏照片**：PP 画布、VL 读数与逐页纠错证据在输出树外的私有工作区核验。成功后交付渲染器登记
  的插图、脱敏正文、原图坐标的脱敏定位块及质量计数。下一次脱敏照片任务回收异常退出的私有工作区，
  并保留仍由其他进程使用的目录。已有公开证据、旧代码或原始 OCR 产物须另选目录。
  原图、预览和图片像素的边界见[脱敏层](privacy.md)。
- **成稿交付**：照片页所在文档有本轮 PP/VL 完成摘要并已登记成功结果后，API 才提供正文、插图和导出。
  显式选择非 VL 引擎时，以本轮“PP/VL 不适用、未核验”的质量标记和已登记结果区分可交付文件；
  不能将它报告成核验通过。画布前置失败的脱敏诊断只发布固定原因码和阶段。
  混合任务的 ZIP 只打包可交付文档，结果列表标出待核验文档并保留分册索引。
  质量接口核对输出归属。当前处理任务可读本轮原子发布的报告，排除认领前的旧报告。
  在该次转换上下文中，报告原子替换成功后登记实际路径。新任务在本进程内只汇总已登记报告，
  无需扫描旧树猜测修改时间或文件号。报告替换、状态清理等在途写入结束后方可释放目录。
  每轮开始前撤下旧的语义文件。质量报告由本轮待核验报告替换，没有待核验阶段的分册直接撤下旧报告。
  普通任务写入失败时只保留缺项，避免资料库、ZIP 和 JSON 把上轮的质量问题或警告归到本轮。
  认领输出时将 `tasks.published_reports` 置为空清单，在终态事务内记录实际发布的相对路径。
  取消请求可先在内存标记普通任务失败。待本轮写者收尾后再持久化取消原因和报告清单。
  终态写入须等本任务登记成功，不能在登记失败时更新同 ID 的历史记录。
  若异步登记被中断，更新终态和删除时重查任务库。只有 ID、创建时间、输入和输出路径
  均属于本次登记且尚未认领输出的记录可继续收尾。未取得归属的内存项不能遮住同 ID 的历史持有人。
  关停时等待已公布终态的结果事务结束，部分交付与全部成功遵守相同边界。
  异常退出也要在释放输出目录前完成失败登记和开发模式的诊断写入。
  重启后同时核对归属、分册和清单。空清单不回读存量报告，旧记录的 NULL 保留历史核对方式。
  无画布运行记录与核验标记的历史任务沿用原有读取方式。
  PDF 和 PPTX 的预览页记录取自渲染结果，与分册一同持久化。多个任务可共用输入目录，
  每个任务只展示与自身记录相符的派生图。当前渲染清单只用于辨认本任务未登记的历史派生图。
  升级时按输入类型核验旧清单。PDF 仍需核对原件摘要。[直解析幻灯片](../pptx-input.md)
  只将中间 PDF 用于绘图，在分册内逐张比对本轮重绘结果。
  在过滤空分册和准备 OCR 输入之前，按[同页核验](../pdf-mode.md)将任务的排除选择与
  手动裁剪框应用到改名的 PDF 页。用户照片和未核实的历史文件仍按原路径处理。
- **进度上报**：通过 `on_progress` 回调（API/WS 层转发）持续推送 `TaskProgress`。
- **并发与资源**：
  - GPU 串行：OCR 及 re-OCR 使用 `asyncio.Lock` 串行化（跨任务共享锁由 Scheduler 提供）。
  - LLM 限流：所有 LLM API 调用（refine / fill_gap / final_refine）通过
    `scheduler.llm_semaphore`（由 `LLMConfig.max_concurrent_requests` 构造）限流，
    上限对**所有同时运行的 pipeline** 生效。详见 §9.2。

> 历史变更：早期基于坐标 / 文本特征的聚类、以及后来的 LLM 文档边界检测（`DOC_BOUNDARY`）均已移除（见 §9.4 历史说明）。现在「一个叶子目录 = 一篇文档」：`process_many()` 返回单个 `PipelineResult`，`process_tree()` 每个叶子目录一份、聚合为 `list[PipelineResult]`。

## 2. 文件清单

| 文件 | 职责 |
|---|---|
| `pipeline/config.py` | `PipelineConfig` 总配置（含 `db_path`；详见 [data-models.md](data-models.md)） |
| `pipeline/pipeline.py` | `Pipeline` 核心编排器 |
| `pipeline/task_manager.py` | `TaskManager` 任务生命周期管理 |
| `pipeline/scheduler.py` | `PipelineScheduler` 全局调度器（详见 §9） |

## 3. 对外接口

### 3.1 Pipeline（pipeline/pipeline.py）

```python
class Pipeline:
    def __init__(self, config: PipelineConfig) -> None: ...

    def set_ocr_engine(self, engine: OCREngine) -> None: ...
    def set_engine_manager(self, em: EngineManager) -> None: ...
    def set_refiner(self, refiner: LLMRefiner) -> None: ...

    async def initialize(self) -> None: ...

    async def process_tree(
        self,
        image_dir: Path,
        output_dir: Path,
        on_progress: Callable[[TaskProgress], None] | None = None,
        llm: LLMConfig | None = None,
        gpu_lock: asyncio.Lock | None = None,
        pii: PIIConfig | None = None,
        ocr: OCRConfig | None = None,
        code: CodeRestoreConfig | None = None,
        ppt: PowerPointRestoreConfig | None = None,   # PPT 还原模式（与 code 互斥）
    ) -> list[PipelineResult]: ...

    async def process_many(
        self,
        image_dir: Path,
        output_dir: Path,
        on_progress: Callable[[TaskProgress], None] | None = None,
        llm: LLMConfig | None = None,
        gpu_lock: asyncio.Lock | None = None,
        pii: PIIConfig | None = None,
        ocr: OCRConfig | None = None,
        code: CodeRestoreConfig | None = None,
        ppt: PowerPointRestoreConfig | None = None,
        controller: RateController | None = None,
        overrides: ImageOverrides | None = None,      # 图级覆盖（如按框预裁剪、排除图）
    ) -> PipelineResult: ...

    async def shutdown(self) -> None: ...
```

**调用约定**：

- 必须先 `initialize()` 再 `process_tree()` / `process_many()`；任务结束后调用 `shutdown()` 释放资源。
- `process_tree()` 是统一入口：自动识别单/多子目录结构，最终委托给 `process_many()`，返回 `list[PipelineResult]`（每个叶子目录一份，单目录长度为 1）。多子目录时先用最长目录 warmup cold start，再 `asyncio.gather` 并发剩余（详见 §9.3）。
- `process_many()` **一个目录视为一篇文档**，返回**单个** `PipelineResult`；不做 LLM 文档聚合拆分。内部以「OCR 生产者 + 流式消费者」并发执行（详见 §5）。
- `controller`：`RateController` 实例。`process_tree` 并行分支会创建一个**共享** controller 传入各 `process_many`，使冷启动采样与自适应段长在子目录间复用；为 `None` 时由 `process_many` 内部临时创建。
- `gpu_lock`：
  - 若由 `PipelineScheduler` 传入，则可实现**跨任务** OCR/re-OCR 串行；
  - 不传时 Pipeline 将创建默认锁，只能保证**单次调用内**串行。
- `llm` / `ocr` / `pii`：**完整 Config 快照**，代表本次请求的最终配置；为 `None` 时 pipeline 使用 `self.config` 中的默认值。Pipeline 内部不再做"默认 dict + override dict"式合并——这一合成动作由 API 路由层在收到请求时一次性完成。
- 文档照片必须通过画布、PP 版面、PaddleOCR-VL、局部纠错和成稿核验。手动框、关闭自动裁剪
  只改变送识区域，两种情况仍生成可核对的 PP 与 VL 几何。任务、服务端均允许自动裁剪且本页
  没有手动框时采用画布内的自动正文候选。详见[文档照片流程](../doc-content-crop.md#正式文档照片流程)。
- **EngineManager 集成**：调用 `set_engine_manager()` 后，OCR 引擎延迟初始化——首次 OCR 时由 EngineManager.ensure() 按需创建。`set_ocr_engine()` 仍可用于测试注入。

### 3.2 TaskManager（pipeline/task_manager.py）

```python
@dataclass
class Task:
    task_id: str
    status: TaskStatus  # PENDING / PROCESSING / COMPLETED / FAILED
    image_dir: str
    output_dir: str
    llm: LLMConfig | None = None       # 完整快照，None 即用默认
    ocr: OCRConfig | None = None
    pii: PIIConfig | None = None
    code: CodeRestoreConfig | None = None   # 代码还原模式快照
    ppt: PowerPointRestoreConfig | None = None  # PPT 还原模式快照（与 code 互斥）
    progress: TaskProgress | None = None
    results: list[PipelineResult] = field(default_factory=list)
    error: str | None = None
    created_at: datetime = field(default_factory=datetime.now)

class TaskManager:
    def __init__(
        self,
        pipeline: Pipeline,
        scheduler: PipelineScheduler | None = None,
        db: TaskDatabase | None = None,
        storage: LocalFileSystemStorage | None = None,
    ) -> None: ...

    @property
    def pipeline(self) -> Pipeline: ...  # 供 API 层读取默认 Config 合成请求快照

    def create_task(
        self,
        image_dir: str,
        output_dir: str | None = None,
        llm: LLMConfig | None = None,
        ocr: OCRConfig | None = None,
        pii: PIIConfig | None = None,
        code: CodeRestoreConfig | None = None,
        ppt: PowerPointRestoreConfig | None = None,
    ) -> Task: ...

    async def run_task(self, task_id: str) -> None: ...

    def get_task(self, task_id: str) -> Task | None: ...

    async def subscribe_progress(self, task_id: str) -> asyncio.Queue[TaskProgress] | None: ...
    async def unsubscribe_progress(self, task_id: str, q: asyncio.Queue) -> None: ...

    def publish_progress(self, task_id: str, progress: TaskProgress) -> None: ...
```

**关键行为**：

- **无父子任务**：每个 `Task` 对应一次 `Pipeline.process()`。
- **隐私快照**　登记时复制请求或服务默认的有效 `PIIConfig`，本次执行、重试和重启后
  的交付沿用同一份配置。旧任务库缺少快照时按启用隐私处理，禁止据当前默认值解除限制。
- **模式恢复**　重试和续跑保留已知的代码及 PPT 配置，包括关闭选项。新任务落库时补齐服务默认值，
  登记前按服务默认值与显式选项合成后的模式检查互斥。普通文档不根据输出目录残留切换模式。
  仅旧任务两份快照都缺失并持有目录时才按产物推断。恢复出的代码或 PPT 模式优先于
  当前服务的相反默认值，预检与登记使用同一规则。核对产物归属时数据库不可用则明确告知重试。
  取消续跑需等导出缓存清理完成再释放目录。
- `run_task()` 状态流转：
  - PENDING → PROCESSING →（调用 `pipeline.process_tree(...)`）→ COMPLETED/FAILED
- **Storage 工作区 owner**：`TaskManager` 把 `output_dir` 映射成 `outputs/...` prefix，
  在 `storage.local_workspace()` 返回的真实路径内调用 `process_tree()`，正常、失败和取消路径均按
  `docs/zh/backend/storage.md` §8.2 执行 `absorb`。Pipeline 与 Renderer 保持 `Path` 契约，不直接
  依赖 Storage。
- **默认输出根**：未显式传 `output_dir` 时，从同一 Storage 的 outputs 根生成
  `docrestore_<task_id>`，确保 `DOCRESTORE_WORK_ROOT` 同时约束创建、处理和删除。
- **复用后的交付归属**　启用任务库时，异步登记成功后才允许执行转换。写入前确认归属，
  登记或归属持久化失败不得落成稿或调试文件。按 Storage 路径分段核对相同及父子目录，
  创建、执行、续跑、交付与删除的并发占用覆盖交叠范围。交付按实际子文档核对，未重用的
  兄弟文档仍可访问。删除任务时保护仍有引用的树。若只有后代目录共享，立即回收
  其他文件和子树，失败保留任务记录供重试。相同或祖先目录仍有引用时由最后的持有人回收。
  整个目录失效记入 `output_superseded`，仅子树失效以 `task_output_exclusions` 记录旧任务 ID
  和被重用的 Storage 前缀。写入前撤销旧归属，删除后继时同事务补齐历史记录。
  新任务登记时 `output_claimed=0`，仅在撤销旧归属的同一事务置为 1。未取得归属就失败的
  任务不能读取、裁图、编辑或清理目录，删除只清记录。重启后仍遵守此限制。失败分册只有
  错误信息，加载时不从磁盘读取上轮残留的正文。批次中的成功分册不受影响。
  接收转换结果和加载历史记录时，先按分册目录核对唯一登记和实际成稿位置。
  目录相同时不得按先后次序猜测，实际文件属于另一册时也不能代为交付。保留原下标，
  不读取、打包或改写不确定的分册。任务根目录可用别名，核对时采用 Storage 规范前缀。
  同步登记时固定实际工作根。认领、交付与续跑要求登记路径仍指向该根。历史共享关系按
  实际工作根比较，别名撤下或切换后不能把旧归属转交给新目录。删除时按[原工作根](storage.md)
  回收，任务中断且没有登记任何成稿时也适用。
  历史任务载入时，若分册有唯一的原落点但登记路径暂时不符，仅加载登记信息。
  恢复原路径后，在取得相应分册的读取或写入占用时再核对正文和检查记录。
  首次并发访问共用同一次核对。重复分册、撤销记录和不可读的检查状态仍然阻止交付。
  等候任务库核对归属期间，外部目录别名仍可发生变化。核对返回后重新确认落点，
  续跑预检结束后也要先确认落点再清理旧导出缓存。
  历史任务的分册警告或检查记录损坏且无法确定交付限制时，按该册未就绪处理。
  列表保留下标和失败原因，隐藏该册的标题、告警内容、正文和质量报告，不影响其余分册。
  分册查询失败或条数与任务清单不符时跳过这条历史记录，下次加载可重试，任务库和回收责任
  保持不变。只有核实过的零分册旧记录才适用旧版根目录读取规则。
  纯内存管理器同样在核对成功后才取得归属。只读核对允许取消，仅给写事务和内存同步加
  [取消保护](https://docs.python.org/3/library/asyncio-task.html#shielding-from-cancellation)。
  归属事务仅接受待处理或处理中的登记。取得任务库写锁和提交前都核对调用任务仍在处理，
  已请求取消时回滚归属变更，保留原持有人。提交开始后等归属和内存同步完才退出。
  续跑和旧模式推断在打开工作区前核对整棵树的归属，失去归属后只能换目录重试。批量预览和下载在读取
  期间协调写入，一次核对历史记录，按各分册的规范路径独立判断。
  同一分册的读取按请求计数，暂存取证、预览和普通下载可共享。编辑、生成导出缓存、
  转换、删除和续跑互斥。已登记的待启动写者优先于新来的读取、编辑、删除和旧模式探测。
  同步建任务也拒绝与待启动写者重叠。旧任务尚未水合时，在读取占用内重查持久化身份与撤销状态。
  待启动和运行中的临时占用由任务管理器协调。查询历史持有人只取已取得归属的任务，
  不能从数据库中可能滞后的运行状态推断回收责任。未取得归属就取消的写者即使仍在写入
  终态，也不妨碍原持有人读取或回收。重启时先将中断任务标为失败，再加载持久化归属。
  任务库的读写共享同一个连接，遵守 [SQLite 连接内的可见性规则](https://www.sqlite.org/isolation.html)。
  一次详情及排除项查询、列表及总数查询、分册或历史持有人查询均与完整写事务互斥。
  避免把随后回滚的结果或撤销记录装入历史快照。磁盘读取和正文解析在数据库锁外进行。
  加载历史任务期间若发生认领或删除，丢弃尚未发布的旧快照并重新分页核对。
  工作区交付完成、终态及分册结果同时可见后，结果落库期间允许同一任务共享读取，仍阻止写入和删除。
  单分册读取与批量读取都以任务根识别当前写者，再按实际分册检查归属。
  临时冲突整次请求可重试，不能把繁忙分册当作核验失败或从 ZIP 悄悄剔除。
  [兼容加列](https://www.sqlite.org/lang_altertable.html#alter_table_add_column)为历史记录
  保留 `output_claimed=1` 和 `output_superseded=0` 的默认值，仍需核对同目录和父子目录。
  再次加载和按 ID 取任务都保留失效状态。
  删除前同时核对内存与任务库的 ID、路径、创建时间。载入失败的记录仍持有其输出，
  无法判明先后时拒绝交付或编辑。旧版本已经删掉后继且无其他证据的历史无法反推。
- **WS 进度推送**：采用 `subscribe → publish → unsubscribe` 模式。
  - 每个订阅队列 `Queue(maxsize=1)`，用于背压；慢消费者会丢弃中间进度，只保留最新一条。
  - 终态转换在同一次加锁内公布状态、结果、错误和进度，并在当前事件循环同步投递到队列。
    后续清理不能再用中间进度覆盖终态。重新加载时按持久化状态和分册结果恢复终态帧。
  - 取消一经接受，等待登记和更新终态都受取消保护。请求方断连不应让任务库停在待启动，
    已删除的记录和登记失败的任务仍不允许写入同 ID 历史记录。

## 4. 依赖的接口

Pipeline 是“全知”层，直接依赖所有处理模块：

| 来源 | 使用 |
|---|---|
| `models.py` | `PipelineResult/TaskProgress/MergedDocument/Gap/...` 等数据对象 |
| `pipeline/config.py` | `PipelineConfig` |
| `pipeline/scheduler.py` | `PipelineScheduler`（提供共享 `gpu_lock`） |
| `ocr/engine_manager.py` | `EngineManager`（按需切换引擎，管理 ppocr-server） |
| `ocr/base.py` | `OCREngine` Protocol |
| `processing/cleaner.py` | `OCRCleaner` |
| `processing/dedup.py` | `IncrementalMerger`（流式逐页增量合并） |
| `processing/segmenter.py` | `StreamSegmentExtractor`（流式增量切段） |
| `pipeline/rate_controller.py` | `RateController`（运行时自适应段长 L*，OCR/LLM 速率配速） |
| `llm/base.py` | `LLMRefiner` Protocol |
| `llm/cloud.py` | `CloudLLMRefiner`（云端实现：refine/fill_gap/final_refine；`detect_pii_entities` 已于 S4 删除（2026-06-15），本地 NER 取代） |
| `llm/local.py` | `LocalLLMRefiner`（本地实现：refine/fill_gap/final_refine） |
| `privacy/patterns.py` | 结构化 PII 正则（手机/邮箱/证件/银行卡等） |
| `privacy/guard.py` | `PIIGuard`（统一脱敏闸口：`redact_structured`/`redact_for_cloud`/`detect_entities`） |
| `privacy/ner.py` | `SpacyEntityDetector`（本地 NER 人名/机构名检测，S3 起取代云端 detect） |
| `privacy/redactor.py` | `PIIRedactor`（regex 脱敏 + 替换记录；现行公共方法 `redact_snippet`/`redact_regex_only`/`redact_tokens_only`；`redact_for_cloud(refiner)` 已于 S4 删除（2026-06-15）） |
| `output/renderer.py` | `Renderer`（渲染并写入最终 `document.md`） |

## 5. 编排流程图（流式：OCR 生产者 ∥ 流式消费者）

`process_many()`（实现 `_stream_pipeline`）启动两个并发协程，OCR 边产出、LLM 边消费，
`RateController` 在运行时自适应段长 L*。OCR 串行受 `gpu_lock` 保护，LLM 在引擎做精修时
GPU 已空出，OCR 可继续推进下一页——这是流式相对批量的核心收益。

```
Pipeline.process_many(image_dir, output_dir, ...) → PipelineResult（单文档）
    │
    ├─ scan_images(image_dir) → list[Path]
    ├─ controller = controller or RateController(llm)   # process_tree 传入共享实例
    ├─ page_queue: asyncio.Queue[PageOCR | None]
    ├─ 订阅熔断器 OPEN 事件 → llm_unavailable 进度帧（finally 里 unsubscribe）
    │
    ├──┬─ ① OCR 生产者 _ocr_producer（asyncio.Task）
    │  │    for each image:
    │  │      async with gpu_lock: page = engine.ocr(image, output_dir)
    │  │      cleaner.clean(page) → 质量检测 → 可选 redact_regex_only 逐页脱敏
    │  │      controller.record_ocr(dt, chars); page_queue.put(page)
    │  │      debug: {stem}_cleaned.md
    │  │    finally: page_queue.put(None)   # 哨兵，异常路径也必发
    │  │
    │  └─ ② 流式消费者 _stream_process
    │       merger = IncrementalMerger; extractor = StreamSegmentExtractor
    │       while (page := await page_queue.get()) is not None:
    │         merger.add_page(page)                       # 逐页增量合并去重
    │         if pii.enable and merger.page_count >= 5 and 未做过:
    │           entity_lexicon = _delayed_pii_detect(...)  # 收够页拿本地 NER lexicon（S3）
    │         _try_extract_and_refine(...)                 # 按 controller.target(L*) 切段
    │           → extractor.try_extract → refiner.refine（LLMCache 命中跳过；失败回退原文）
    │           → 累积 refined_results / all_gaps；controller.record_llm 反馈配速
    │       哨兵后：extract_remaining 处理尾段
    │       debug: merged_raw.md, rate_controller.json
    │
    └─ ③ 终结化 _finalize_single_doc（段全部收齐后）
         reassemble(refined_results) → doc            debug: reassembled.md
         → gap fill（可选 enable_gap_fill）：re-OCR(gpu_lock)+fill_gap，单 gap 异常降级
         → final refine（可选 enable_final_refine）：失败回退；重复 H2 触发一次带提示重做
         → 程序化兜底（0 LLM 成本）：dedup_html_tables / dedup_h2_sections
                                    / strip_code_block_line_numbers / strip_residual_ui_noise
         → parse_gaps 收残留 GAP → renderer.render → document.md
         → 汇总 warnings + extract_first_heading(doc_title) → PipelineResult
```

说明：

- **生产者/消费者解耦**：`page_queue` 作背压通道，`controller.set_queue_depth(qsize)` 反馈给配速器。
- **跨页清理**　多页文档的独立按钮和连续空行在归并后按完整结构判断。段级重试和报告
  只检查结构之外的独立语言按钮。流式切段中来自原文的同名行可能横跨页界，留到整篇处理。
  重复标题只检查真实的二级章节。精修结果和旧缓存都要核对来源中受保护的同名示例。
- **PII 流式策略**：OCR 生产阶段逐页 `redact_regex_only` 先行；满 `_PII_DETECT_THRESHOLD`（5）页后异步取一次 `EntityLexicon`（**本地 NER**，S3 起，原云端 detect；`asyncio.to_thread` 卸载），供 gap fill re-OCR 片段复用（详见 [privacy.md](privacy.md)）。
- **debug 中间产物**：定位各阶段差异，文件名以实现为准（`{stem}_cleaned.md` / `merged_raw.md` / `reassembled.md` / `rate_controller.json` 等）。
- **截断检测（truncation detection）**：识别 LLM 输出被长度截断的风险，以 warnings 透出，不中断流程。阈值见 [llm.md §6](llm.md#6-截断检测truncation-detection)。
- **PDF 页数**　按分册分别记录上限省略的页数 `pdf_pages_truncated`（源页数减本轮计划页数）
  和渲染失败的页数 `pdf_pages_missing`（计划页数减成功页数）。缓存命中同样计算，两项可并存。
  结果和文档元数据共用告警，暂存清单、录入与修订比较沿用同一质量信息。
- **代码模式**：`CodeRestoreConfig.enable=True` 时消费者换成 `_code_pipeline`，不做流式精修（详见 §10）。

## 6. 编程接口示例

```python
from pathlib import Path

from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline

pipeline = Pipeline(PipelineConfig())
await pipeline.initialize()

result = await pipeline.process_many(
    image_dir=Path("/path/to/photos"),
    output_dir=Path("/path/to/output"),
)
# result: PipelineResult（一个目录一篇文档）
# result.output_path          — .md 文件路径
# result.markdown             — markdown 内容
# result.warnings             — 流程警告信息（含截断检测等）
# result.redaction_records    — PII 脱敏统计（若启用）

await pipeline.shutdown()
```

> 多子目录输入请改用 `process_tree()`，它按叶子目录分别调用 `process_many()` 并把各自的单个 `PipelineResult` 聚合为 `list[PipelineResult]`（每个叶子一份）。

## 7. `_reassemble()` 拼接算法

```
_reassemble(refined_results: list[RefinedResult], merged_doc: MergedDocument) → MergedDocument:
    1. 取各段 refined_result.markdown
    2. 用 "\n" 拼接所有段
    3. 用拼接结果替换 merged_doc.markdown，保留 images 和 gaps
```

LLM 负责在精修时处理段间重叠的去重，`_reassemble()` 只做简单拼接。流式版在所有段从队列消费完毕后，于 `_finalize_single_doc()` 内调用本算法（再接 gap fill → final refine → 程序化兜底 → render）。

## 8. 错误处理策略

### 8.1 OCR 失败：Fail-fast

任一张照片 OCR 失败（GPU OOM、图片损坏等），整个任务立即标记为 FAILED，不跳过、不继续，避免产出不完整文档。

### 8.2 精修失败：重试后回退

- litellm 内置重试机制先处理瞬时错误（由 `LLMConfig.max_retries` 控制）
- 重试仍失败则该段/该阶段回退到未精修的原始 markdown，继续后续流程
- 最终产物可能有部分未精修段落，但尽量不丢内容

### 8.3 PII 脱敏失败策略（本地 NER 实体检测）

私有工作区在发布后销毁。文档照片、PDF 与 PPT 返回的插图区域统一指向实际交付文件；
未发布的裁图不会以失效的私有路径返回。各来源页的裁图身份以渲染器登记和复制结果为准。

当启用 PII 脱敏且需要本地 NER 实体检测时（S3 起，原云端 `detect_pii_entities`）：

- 若实体检测失败：
  - `PIIConfig.block_cloud_on_detect_failure=True` 时：标记 `cloud_blocked=True`，**跳过所有云端 LLM 阶段**（分段精修/缺口补充/整篇精修），仅产出 regex 脱敏后的结果，并记录 warning。
  - 若为 False：继续执行云端 LLM，但仍记录 warning。

### 8.4 Gap fill 失败策略：单 gap 异常降级

缺口补充阶段以“尽力而为”为原则：

- 单个 gap 的 re-OCR 或 fill_gap 失败：记录 warning，跳过该 gap，继续处理其他 gap 和后续流程。
- re-OCR 有缓存，避免同一页重复占用 GPU。
- 当前页或相邻页重识别无法核回首遍输入时，在质量报告中记录 `llm.gap_input_changed`，
  不传给补缺模型。缺口保留未填状态，不影响其余页面。
- 仅在当前页和下一页的边界可核对时插入补文。只有最后一页可直接追加到末尾。
  补文夹带页标或页序不符时报告 `llm.gap_page_mismatch`，保留该缺口，继续处理其余缺口。

### 8.5 中间产物保留

任务失败时已生成的 `{stem}_OCR/` 目录及各阶段 debug 产物保留在 output_dir 中，便于排查与手动恢复。

structure/VL 的 bbox 底图不再复制到 `.ocr_processed`。Pipeline 为每个原始页原子写
`.ocr_geometry/{original_stem}.json`：原图记录为 `original`，content crop、透视矫正图、UVDoc 图与侧栏
二次裁剪图记录为任务输出目录内的受限相对路径，并绑定 `coordinate_space`、SHA-256 与 `image_size`。
写入前验证 `PageOCR` 的 path/space/hash 同生同灭，路径必须是普通图片且不能越出当前文档输出目录；
无可信 geometry 时写 `unavailable` tombstone。清单提交后按页清理旧 `.ocr_processed` 复制物，清理失败
留痕但不影响坐标正确性，因为新 API 不再探测该旧目录。

每轮 OCR 在解析引擎前执行运行级失效：删除旧 `.layout.json` / `.ppt_layout.json` / `.code_layout.json`，
清空全部旧页及孤儿页 ref，并删除 legacy 坐标副本。structure/VL 与代码模式保持一个空的
`.ocr_geometry` 权威目录再逐页发布；
其中 structure/VL 使用 worker 几何证据，代码 basic 则对实际 `ocr_input_path` 计算 SHA-256、校验
`image_size` 后合成 `coordinate_space=input` ref。非代码 basic 与其他引擎移除该目录、继续使用自身既有
坐标规则。该顺序保证首图/引擎失败、ref 与 tombstone 双写失败、页数减少或模式重跑时，API 都不能把
上一代 bbox/底图冒充本轮结果。无 layout 的成功收尾也会删除旧 sidecar，作为第二道防线。

### 8.6 API 错误格式（结构化）

`Task.error` 已收敛为「类型名 + 截断 200 字符摘要，不含路径/堆栈」（`task_manager.py`）；完整 traceback 仅在 `config.debug=True` 时落盘到 `{output_dir}/debug/error.txt`，不进 API 响应。API 层业务错误为结构化 `{code, detail, params}`（`api/errors.py`），详见 `docs/zh/backend/api.md` §6。

## 9. 并发与资源策略

### 9.1 GPU 串行（asyncio.Lock）

- OCR 与 re-OCR 均通过 `asyncio.Lock` 串行化，避免多任务同时占用 GPU 导致 OOM。
- 推荐由 `PipelineScheduler.gpu_lock` 统一提供共享锁，实现跨任务串行。

### 9.2 LLM API 全局限流（asyncio.Semaphore）

- `PipelineScheduler.llm_semaphore` 由 `LLMConfig.max_concurrent_requests`（默认 3）
  构造，跨所有 pipeline 实例共享。
- `BaseLLMRefiner._call_llm()` 是所有 LLM 调用的统一出口：`refine` / `fill_gap` /
  `final_refine` 全部经此限流（云端实体检测 `detect_pii_entities` 已于 S4 删除（2026-06-15），
  人名/机构名实体检测改由本地 NER `PIIGuard.detect_entities` 承担，不出本机）。
- 注入路径：`api/app.py` lifespan 创建 Scheduler 后，
  `pipeline.set_llm_semaphore(scheduler.llm_semaphore)` → `Pipeline._create_refiner()`
  构造 `CloudLLMRefiner(cfg, semaphore=self._llm_semaphore)`。
- **Gap fill 三段锁序**（非嵌套，无死锁）：
  1. 分段 refine：持 `llm_semaphore` 调用 LLM；
  2. Re-OCR：释放 `llm_semaphore`，改持 `gpu_lock` 调用 `reocr_page`；
  3. `fill_gap`：释放 `gpu_lock`，重新获取 `llm_semaphore` 调用 LLM。

> 历史：`QueueConfig.max_concurrent_pipelines` / `pipeline_semaphore` 已废弃。
> 原因：粗粒度 pipeline 计数无法保护 API 限流；改为细粒度 LLM 调用计数，
> 语义更精确，OCR 仍由 `gpu_lock` 强制串行。

### 9.3 子目录并行（process_tree）

`process_tree` 发现 image_dir 下有多个叶子子目录时，用 `asyncio.gather` 并行调用
`process_many`，而不是串行 for 循环。每个子目录内部仍完整走 OCR → PII → LLM →
render 流水。实际并发度由底层锁决定：

- **OCR**：`gpu_lock` 强制串行（峰值并发 ≤ 1），防止 GPU OOM；
- **LLM**：`llm_semaphore` 限流（默认 3），多子目录的 refine/gap_fill 可并发进入；
- **PII / dedup / reassemble / render**：纯 CPU / IO，完全并行。

因此 subdir 1 进入 LLM 阶段（已释放 `gpu_lock`）时，subdir 2 的 OCR 可立即启动，
避免"做 LLM 时 GPU 空闲"。

**部分失败聚合（非 fail-fast）**：`_process_subdirs` 用 `asyncio.gather(..., return_exceptions=True)`——单个叶子目录抛异常**不**中止其余子目录，而是转成 `PipelineResult(error=...)` 占位并记 warning，其余子目录继续跑完（仅 `CancelledError` 例外，重新 raise 以正确响应取消）。上层 `TaskManager` 聚合为**部分失败**：只要有子目录失败，任务终态为 `FAILED`，但 `results` 保留成功子文档供 UI 预览，失败子文档以 `error` 非空、`markdown` 为空的占位形式存在（`_persist_results(status="failed")` 会持久化成功部分）。

> **集成方注意**：`FAILED` 任务的 `results` 可能非空——按重试/清理逻辑处理时须遍历 `results`，对 `error` 非空的失败子文档单独处理，不能假设"失败即无产物"。测试：`tests/pipeline/test_process_tree.py` 断言部分失败语义（bad 子目录 error 非空、good 子目录正常产出）。

部分失败任务中，用户可以单独保存成功分册的修改。与全部成功的任务一样，保存前须独占
对应目录，核对归属和交付状态。不得改写失败分册的残留文件或将整批改为完成。

> 测试：`tests/pipeline/test_process_tree.py` 覆盖单/多子目录入口与并行分支。

### 9.4 无组级并发

聚类已移除，所有图片视为同一份文档，因此不存在”组级并发”或”按组分裂任务”的调度逻辑。所有并发策略以”任务级”为边界。

> **历史**：曾有「LLM 文档聚类」设计——精修阶段检测 `DOC_BOUNDARY` 标记把合并文本拆成多个子文档。该路径连同 `parse_doc_boundaries` / `detect_doc_boundaries` / `DocBoundary` 等符号已于 2026-05-29 彻底删除（代码模式用独立的 `group_into_files` 聚合，从未复用 DOC_BOUNDARY；文档模式也不再用）。现在「一个叶子目录 = 一篇文档」，`process_many()` 只返回单个 `PipelineResult`。设计反转由来见 [references/streaming-pipeline.md](references/streaming-pipeline.md)。

## 10. 代码模式编排（`CodeRestoreConfig.enable=True`）

`PipelineConfig.code.enable=True` 时，`_stream_pipeline` 在启动 OCR 生产者后按 `code_cfg.enable` 二选一：消费者换成代码模式专用分支 `_code_pipeline`（而非 `_stream_process`），跳过普通模式的流式精修 / 增量合并 / 切段链路。

### 10.1 OCR 引擎强制 basic

代码模式强制把 OCR 切到 PaddleOCR `basic` pipeline（PP-OCRv6），因为只有 basic 输出行级 `text_lines`（含 bbox + 文本），代码栏组装依赖该输入；VL pipeline 不产 text_lines，启用代码模式会因无可组装内容而失败。请求级 `ocr` 覆盖经 `_ocr_config_for_code_mode` 统一改写，避免每个调用点重复判断（B4 H5）。

### 10.2 编排流程图（OCR 生产者 → 代码消费者顺序执行）

与文档模式不同，代码模式的消费者**不流式**：先把 OCR 队列排空，再对收齐的页顺序跑代码链。
OCR 生产者仍与文档模式共用（`gpu_lock` 串行），只是消费端换成 `_code_pipeline`。

```
Pipeline.process_many(code.enable=True) → PipelineResult（markdown=""）
    │
    ├─ ① OCR 生产者 _ocr_producer（同文档模式，gpu_lock 串行）→ page_queue
    │     代码模式经 _ocr_config_for_code_mode 强制 PaddleOCR basic（产 text_lines）
    │
    └─ ② 代码消费者 _code_pipeline（排空 page_queue 后顺序执行）
        │
        ├─ 1. 排空队列至哨兵；pages_ref 由 producer 填充（为空 → RuntimeError）
        │
        ├─ 2. 逐图组装 PageColumn（progress: code_layout）
        │     for page in pages_ref：
        │       无 text_lines → 记 missing_line_pages 并跳过
        │       analyze_layout(text_lines, image_size)
        │       [rerun_column_ocr*]            # code_cfg.secondary_column_ocr=True 才跑
        │       extract_ide_metas → [_augment_metas_with_code_context]  # context_root 提供时
        │       assemble_columns → PageColumn[]
        │     all_pcs 为空 → RuntimeError（区分“无行级输出” vs “无可组装代码列”）
        │
        ├─ 3. group_into_files(all_pcs) → SourceFile[]（progress: code_group）
        │     3.1 clean_code_ocr_text   OCR 保守纠错（行数保持，PII/LLM 之前）
        │     3.2 diagnose_source_files 预诊断 → pre_refine_diagnostics_by_path
        │     3.5 PII _redact_code_headers   仅 leading comment block（regex+lexicon+自定义词）
        │
        ├─ 4. LLM 精修（每个 SourceFile 独立串行；catch Exception 回退原文）（progress: code_refine）
        │     for src in sources：
        │       ├─ syntax_dirty   → DiagnosticCodeRepairer.repair → 重诊断 → CodeConsistencyAuditor.audit
        │       ├─ 大文件超阈值   → 跳过，标 code.repair.skipped_large_file_no_window
        │       └─ 其他           → CodeLLMRefiner.refine（mode=refine|rewrite）
        │
        ├─ 5. render_code_files → output_dir/files/<相对路径> + files-index.json + document.md
        │     detect_code_mode_quality → .quality_report.json（progress: code_render）
        │
        └─ PipelineResult(output_path=document.md, markdown="",
                          warnings=["code_mode: N files, M skipped"])
```

`*` 表示 `code_cfg.secondary_column_ocr=True` 时对识别出的 column 裁剪增强后二次 OCR（默认关）。
若任务先应用了手动 `crop_boxes`，首轮 `text_lines` 与 `image_size` 属于裁剪图像素空间；Pipeline 必须在
`PageOCR.ocr_input_path` 保留实际 OCR 输入，`analyze_layout` 与 `rerun_column_ocr` 都以它为准。原始
`PageOCR.image_path` 只承担来源页命名与前端页标识，禁止拿它的像素与裁剪图 bbox 混用。

启用二次 OCR 时，裁图识别结果先回映到首轮输入坐标，与首轮同栏按顺序比较文字和框；数量、文字或
位置不一致，以及二次结果为空或裁图不可用，均保留首轮组装输入并在对应来源栏和质量报告标记。
即使两轮一致也仍使用首轮，两个模型输出一致不能证明结果正确。候选为本轮本地处理数据；隐私任务
的原始候选随私有工作区回收，不进入报告或其他交付产物。只凭该对照不能自动采纳看似改善的文字。

跨页归类的模糊匹配仅提供候选；可信共享行的文字与缩进必须全部相同才能作为确认信号，其他同行号
分歧在归并质量报告中提示。报告不复制代码候选：本地仍须根据来源页、栏和原照核实；多数票选出的
正文不是冲突已解决的证明。`files-index.json` 对相同的未决风险也显示警告；跨桶救援、候选留存
及无可靠来源时的完整处理仍需继续验收。
同一孤页有多个可行归属时保留独立文件，并在质量报告和文件索引标注 `code.group.orphan_ambiguous`。

### 10.3 错误处理

- **整图无 text_lines**：跳过该页并记入 `missing_line_pages`，列表用于上报；其他页继续。
- **所有页都无 column**：`raise RuntimeError("代码模式：OCR producer 未产出任何页")`，由上层任务捕获写错误结果。
- **单 SourceFile 的 LLM 精修/repair/audit 失败**：`catch Exception` 回退原文，写日志和 quality flag，不中断同任务其他文件。
- **PII 失败**（本地 NER 实体检测异常，原云端 `detect_pii_entities` 已于 S4 删除）：与普通模式一致，单 SourceFile 降级跳过。
- **诊断器外部工具缺失**：`CodeDiagnosticRunner` 降级为 `tool_unavailable`，不让任务失败（见 [processing.md §3.5](processing.md)）。

### 10.4 并发与资源

- OCR producer 与 `_code_pipeline` 通过 `page_queue` 解耦，OCR 受 `gpu_lock` 串行；`_code_pipeline` 在 OCR 队列排空后顺序执行后续阶段。
- LLM 精修/repair/audit **逐文件串行**，不并发（避免对 LLM provider 同时打多个长上下文请求触发限流；当前 SourceFile 数量通常 ≤ 几十，串行可控）。
- 阻塞 IO（`diagnose_source_files`、`build_repair_contexts` 的 rglob/read_text）统一用 `asyncio.to_thread` 移出事件循环（B7 C12 / S3）。

### 10.5 输出与兼容

`_code_pipeline` 返回 `PipelineResult(output_path=document.md, markdown="")`：
- `output_path` 指向 `output_dir/document.md`（占位，兼容旧 UI 路由）
- `markdown` 为空，前端通过 `files-index.json` 单独渲染代码模式审查视图（见 [frontend/features.md §7](../frontend/features.md)）
- 文档预览接口在交付占用中读取兼容成稿，根目录和分册均可查看。兼容成稿不可用时，
  停用该文档预览和编辑，不影响按索引读取源码及其版面。兼容稿编辑与源码编辑各自保存。
- `warnings` 写一条 `code_mode: N files, M skipped` 摘要

## 11. 相关文档

- [数据模型](data-models.md)
- [OCR 层](ocr.md)
- [LLM 层](llm.md)
- [API 层](api.md)
