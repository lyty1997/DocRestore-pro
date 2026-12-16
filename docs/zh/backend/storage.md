<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0
-->

# Storage 抽象与本地文件系统实现

对应 issue #9（P0.1）；上游设计 [pro-architecture.md](../pro-architecture.md) §2 / §7.2，
阻碍点 [pro-blockers-review.md](../pro-blockers-review.md) S-4。本文是 Storage 契约的真相源，
签名冻结后 #10（调用点收口）与 #16（S3/MinIO 实现）都以本文为准。

## 1. 范围与定位

| 事项 | 本期（#9） | 后续 |
|---|---|---|
| `Storage` 接口定义 | ✅ 冻结签名 | — |
| 本地 FS 实现 | ✅ 现行为封装 | — |
| 单测 + 越界正负路径证据 | ✅ | — |
| 调用点切换 | ✅ 本地生产收口 | #10 |
| S3/MinIO 实现、DB 存 key 的 schema 迁移 | ❌ | #16 |
| 多租户 key 前缀 | ❌ | #17 |

**硬约束：Linux 行为零变化。**本地实现是对现有磁盘行为的**封装**，不是重写——落点路径、
原子性、幂等性、mkdir 时机都与现状逐条对齐（§6 逐项标注抄自哪里）。

Windows 商业首版仍使用 `LocalFileSystemStorage`，但整个后端位于 WSL2，数据根必须落 WSL ext4。
Windows 原图通过 loopback 上传一次，结果通过下载 API 返回一次；`/mnt/c` 与 `\\wsl$` 不作为 OCR、
SQLite、模型或缓存工作目录。#10 已完成本地生产调用点收口；后续 Linux runtime 与 WSL 封装继续消费
同一 Storage 契约，详细边界见
[Windows/WSL2 产品架构](../windows-wsl2-product-architecture.md)。

## 2. 决策记录（2026-07-25 用户确认）

1. **子进程边界给显式逃生口**：`local_workspace()` / `absorb()` 进接口。理由：pandoc / weasyprint
   （[`exporters/base.py:99`](../../../backend/docrestore/output/exporters/base.py) 的
   `export(doc_md: Path, assets_dir: Path, out_path: Path)` + `run_export_command`）与 OCR worker
   （`scripts/paddle_ocr_worker.py` 的 `predict(str(img_path))`，且自己往盘上写裁图）**只吃真实本地路径**，
   不可能经 `get_bytes` / stream 中转。把"这里必须有本地盘"写进接口，而不是藏在实现里靠巧合工作。
2. **输入 `image_dir` 不纳入 Storage**：[`path_guard.py:34`](../../../backend/docrestore/pipeline/path_guard.py)
   已明确 `image_dir` 刻意不受守卫约束（合法指向 NAS 等外部路径，加边界会误杀正常用法）。纳入
   Storage 就得在建任务时强制复制进受管区 = 行为变化 + 多一份全量拷贝，与 #8 里程碑「Linux 行为零变化 +
   产物逐字节一致」直接冲突。照片输入与源图 API 保持直读；PDF / PPTX 输入当前会在该目录旁生成派生 PNG，
   因而不能再笼统称整个 `image_dir` 为“只读”。这项既有例外不在 #10 扩张，输入全量纳管留 #17。
3. **目录级方法现在补齐**：`exists` / `stat` / `copy` / `delete_prefix` 进冻结签名。四个都有实测调用点
   （§8），#10 明确要求"与冻结签名零偏差，有偏差先回 #9 改签名"，不补等于预定一次返工。

另外三项由证据直接推出、不占决策：接口**全 async**（`renderer.py:88` 已用 aiofiles、routes 全走
`asyncio.to_thread`），不做同步孪生方法；错误加基类 `StorageError`，其余 `OSError` 原样上抛不包装；
`presign_upload` 不进本期签名（当前无任何调用方，抽象按需引入）。

## 3. 分层结构

```plantuml
@startuml
skinparam componentStyle rectangle
skinparam defaultFontName Sans
skinparam packageStyle rectangle
skinparam nodesep 14
skinparam ranksep 28

package "FastAPI 应用级生命周期" {
  [app.state.storage\nLocalFileSystemStorage 单实例] as APP
  [TaskManager] as TM
  [API routes] as ROU
  [UploadRuntime\n会话表 + Storage] as UPL
}

package "处理工作区" {
  [Pipeline / Renderer / Exporter\n继续使用 Path] as PIPE
}

package "抽象层（#9 冻结）" {
  interface Storage <<Protocol>> as API
  [StorageError 家族\nStorageStat / StorageArea] as ERR
}

package "实现层" {
  [LocalFileSystemStorage] as LOC
  [S3Storage\nP3 / #16] as S3
}

package "受管区（本地）" {
  database "outputs\nDOCRESTORE_WORK_ROOT\n默认 tempdir" as OUT
  database "uploads\ntempdir/docrestore_upl_*" as UPD
}

database "image_dir\n照片直读；PDF/PPTX 有派生写例外\n不纳入 Storage" as IMG

APP -down-> TM : 注入同一实例
APP -down-> UPL : 注入同一实例
TM -down-> API : 输出工作区 / 对象操作
ROU -down-> TM : 取 Storage
ROU -down-> API : 受管读写
UPL -down-> API : 上传流式工作区 / 删除
TM -right-> PIPE : local_workspace(Path)
PIPE -down-> OUT : 工作区内 Path I/O
TM -down-> API : absorb 后退出

API .down.> ERR : 错误形态
API <|.down. LOC
API <|.down. S3
LOC -down-> OUT : key <-> 路径双向映射
LOC -down-> UPD
ROU -right-> IMG : 直读（决策 2）
PIPE -right-> IMG : 输入读取 / 既有派生写

note right of API
  TaskManager 是输出工作区 owner
  local_workspace() -> Path
  Pipeline 完成或失败后 absorb()
  API 复杂同步 helper 使用短工作区
end note

note right of LOC
  越界判定吸收 path_guard 语义
  resolve() + 严格子路径 + 不等于根本身
  put 原子写 = mkstemp + os.replace
end note
@enduml
```

## 4. key 空间与受管区

```
key = "<area>/<rel_path>"      area ∈ {outputs, uploads}
```

| area | 本地根 | 由来 |
|---|---|---|
| `outputs` | `DOCRESTORE_WORK_ROOT`，未设则 `tempfile.gettempdir()` | 即 `path_guard.resolve_work_root()`，`output_dir` 必须严格落其下 |
| `uploads` | `tempfile.gettempdir()` | `upload.py:134` 的 `mkdtemp(prefix="docrestore_upl_")` 落点 |

**两个 area 不是提前抽象，是现实里本来就有两个根**：设了 `DOCRESTORE_WORK_ROOT` 时产物在工作根、
上传会话仍在系统临时目录，两者分叉。

key 示例（`rel_path` 允许多层，`{doc_dir}` / `.exports/` / `debug/` 都靠它承载）：

```
outputs/docrestore_<task_id>/document.md
outputs/docrestore_<task_id>/images/<stem>_0.jpg
outputs/docrestore_<task_id>/<doc_dir>/.exports/<content_hash>.pdf
outputs/docrestore_<task_id>/debug/error.txt
uploads/docrestore_upl_<rand>/<rel_path>
```

**key 不由 `task_id` 拼出来，而是从绝对路径反算**（本地实现的 `key_for_path(area, path)`）。原因：
`output_dir` 现在是**请求级用户可指定**的（`task_manager.py:324-334`，缺省才是
`{tempdir}/docrestore_{task_id}`），resume 还会复用父任务的 `output_dir`。按 `task_id` 拼 key 会
改掉这两条现行为。

`key_for_path` / `path_for_key` 是 **本地实现专有的过渡桥**，不进 `Storage` Protocol（S3 没有本地路径
概念）。它存在的唯一理由是 P0 不动 DB schema（`database.py:51-52` 仍存绝对路径）；#16 把 DB 迁到
存 key 之后这层桥即删除。**标注为过渡桥而非长期设计**，避免它悄悄沉淀成事实接口。

### key 校验规则（吸收 path_guard 语义）

1. 首段必须是已知 `area`，否则 `StorageKeyInvalidError`；
2. `rel_path` 至少一段；任何一段不得为 `""` / `"."` / `".."`；
3. 不得含 `\`、NUL 或其他 ASCII 控制字符；不得以 `/` 开头（绝对路径）；
4. `resolve()`（折叠 `..` 与符号链接）后必须**严格**落在 area 根之下，**等于根本身也拒**——
   镜像 `path_guard.py:99-107`，堵 `/tmp/evil -> /home/user/work` 这类符号链接逃逸；
5. `list_keys` / `delete_prefix` / `local_workspace` 的 `prefix` 同样过 1–4。因此
   `delete_prefix("outputs")` 被拒，不存在"误删整个工作根"的路径。

## 5. 冻结签名

### 5.1 Protocol

```python
class StorageArea(StrEnum):
    """受管区。值即 key 首段。"""
    OUTPUTS = "outputs"
    UPLOADS = "uploads"


@dataclass(frozen=True, slots=True)
class StorageStat:
    """对象元信息（够 Content-Length 与导出缓存命中判定用，不多给）。"""
    size: int
    mtime_ns: int


class Storage(Protocol):
    # —— 单对象 ——
    async def put(self, key: str, data: bytes | Path) -> None: ...
    async def get_bytes(self, key: str) -> bytes: ...
    def open_read_stream(
        self, key: str, *, chunk_size: int = 1 << 20,
    ) -> AsyncIterator[bytes]: ...
    async def exists(self, key: str) -> bool: ...
    async def stat(self, key: str) -> StorageStat: ...
    async def copy(
        self, src_key: str, dst_key: str, *, overwrite: bool = True,
    ) -> None: ...
    async def delete(self, key: str) -> None: ...

    # —— 前缀（目录）级 ——
    async def list_keys(self, prefix: str) -> list[str]: ...
    async def delete_prefix(self, prefix: str) -> int: ...

    # —— 子进程 / 外部工具边界（决策 1）——
    def local_workspace(
        self, prefix: str,
    ) -> AbstractAsyncContextManager[Path]: ...
    async def absorb(self, local_dir: Path, prefix: str) -> None: ...

    # —— 直链 ——
    async def presign_download(
        self, key: str, ttl_seconds: int,
    ) -> str | None: ...
```

### 5.2 逐方法契约

| 方法 | 语义 | key 不存在 | 备注 |
|---|---|---|---|
| `put` | 写入并**覆盖**；父目录按需创建；原子落位 | — | `bytes` 走 `to_thread(write_bytes)`，`Path` 走 `shutil.copy2`（保 mtime，与 `renderer.py:137` 现行为一致）。源 `Path` 缺失时 `FileNotFoundError` 原样上抛——源在 key 空间之外，不伪装成库内错误 |
| `get_bytes` | 全量读 | `StorageKeyNotFoundError` | 大文件用 `open_read_stream`，不要用它 |
| `open_read_stream` | 异步生成器，按 `chunk_size` 分块 | 首次迭代时抛 | **不是 `async def`**：返回生成器本身，在首次 `anext` 打开、`finally` 关闭。key 词法/越界错误在**调用点**立即抛（便于路由给 400）；要 404 必须先 `stat()`/`exists()`（现有端点本来就先探再返回）。`chunk_size ≤ 0` → `ValueError` |
| `exists` | 存在性 | 返回 `False` | 目录不算对象 → `False` |
| `stat` | size + mtime_ns | `StorageKeyNotFoundError` | 目标是**目录**时同样抛"不存在"（返回目录 inode 的 size 是个看着成功、实际无意义的答案，与 `exists` 口径一致） |
| `copy` | 库内拷贝 | 源不存在抛 `StorageKeyNotFoundError` | `overwrite=False` 且目标已存在 → `FileExistsError` 原样上抛。先探后拷的竞态与现状 `renderer.py:136-137` 同构（本期只封装不改语义） |
| `delete` | **幂等**删除单对象 | 静默返回（不抛） | 镜像 `upload.py:255` 的 `unlink(missing_ok=True)` |
| `list_keys` | 递归列 `prefix` 下**文件**，返回完整 key，已排序 | 返回 `[]` | 不列目录本身；`prefix` 指向单个对象时返回它自己（对齐对象存储前缀命中，避免"明明有东西却给空列表"）；目录内指向根外的符号链接条目跳过但 `logger.warning` **留痕** |
| `delete_prefix` | 删整棵子树，返回删除的文件数 | 返回 `0` | 镜像 `task_manager.py:817` 的 rmtree；越界判定内置，替掉外部再校验一次的 TOCTOU 补丁 |
| `local_workspace` | async CM，产出可交给子进程的本地目录 | 目录不存在则创建 | 本地实现**零拷贝返回真实目录**（这正是"行为不变"的来源），退出不删；S3 实现 P3 改为下载到临时目录、退出清理 |
| `absorb` | 把 `local_dir` 内容收回 `prefix` | — | 本地是 no-op，但**校验 `local_dir` 必须等于该 prefix 的真实路径**，不符抛 `StorageKeyInvalidError` |
| `presign_download` | 直链 | `StorageKeyNotFoundError` | 本地恒返回 `None` → 调用方回退流式读。仍校验 `ttl_seconds > 0`（否则 `ValueError`）与 key 存在性，避免"反正返回 None"掩盖调用方错用 |

**`absorb` 为什么不能省**：本地实现下它是空操作，写完不调也照样能跑；但 S3 实现里不调就**丢数据**。
这是典型的"本地能跑、生产静默丢"埋雷。因此：① 它进接口而不是留在实现里；② #10 由工作区 owner
（任务输出为 `TaskManager`，API 短工作区为对应路由）在边界退出前调用一次，不要求工作区内部每个
Renderer / Exporter 重复调用；③ 本地实现对入参做一致性校验，让错用在开发期就炸出来，而不是等到 P3。

### 5.3 错误形态与 HTTP 映射

```python
class StorageError(Exception): ...
class StorageKeyNotFoundError(StorageError, FileNotFoundError): ...
class StorageKeyInvalidError(StorageError, ValueError): ...
```

- 多继承是刻意的：`FileNotFoundError` 让 #10 迁移期已有的 `except FileNotFoundError` 继续成立；
  `ValueError` 与 `path_guard.OutputDirRejected(ValueError)` 同构（`path_guard.py:51-57`）。
- `#10` 映射口径：`StorageKeyNotFoundError` → 404（沿用端点现有 `APIErrorCode`，如 `IMAGE_NOT_FOUND`）；
  `StorageKeyInvalidError` → 400（镜像 `INVALID_FILENAME` / `OUTPUT_DIR_REJECTED`）。
- 其余 `OSError`（权限、磁盘满、EISDIR）**原样上抛不包装** → 500。不吞、不降级、不假装成功。

## 6. 本地实现语义（逐条对齐现状）

| 语义 | 做法 | 抄自 |
|---|---|---|
| 原子写 | 同目录 `mkstemp` → 写 → `os.replace`；失败清理临时文件后上抛原异常 | `exporters/base.py:138-148` |
| 父目录创建 | `mkdir(parents=True, exist_ok=True)` | `renderer.py:78`、`upload.py:354` |
| 幂等删除 | `unlink(missing_ok=True)` | `upload.py:255` |
| 子树删除 | `shutil.rmtree`，**不用** `ignore_errors=True`（#34 的教训正是静默且不可逆） | `task_manager.py:1032`、`exporters/base.py:175` |
| 越界判定 | `resolve()` + `is_relative_to` + `!= root` | `path_guard.py:96-107` |
| 阻塞 IO | 单 syscall 的元数据操作（`stat`/`mkdir`/`unlink`/`is_file`）直接调——项目已在 ruff 全局 `ignore = ["ASYNC240"]` 确认该口径；全量字节读写、`copy2`、`rmtree`、目录树遍历一律 `asyncio.to_thread`，流式读走 `aiofiles` | 项目 Python 规范 + `pyproject.toml` |
| 并发写同 key | 各写各的临时文件，`os.replace` 最后写者胜；读者只见完整旧值或完整新值 | `exporters/base.py` 的 docstring 结论 |

## 7. 不在本期

S3/MinIO 实现与 DB 存 key 迁移（#16）｜`presign_upload`（无调用方）｜`image_dir` 纳管（决策 2）｜
`tenant_id` key 前缀（#17）｜`Repository`/`TaskQueue`/`EventBus`
（pro-architecture §2 原则 4，推迟到 #16）。

## 8. #10 生产调用点收口设计（2026-07-31 校准）

issue #10 原始“27 个调用点”表是审计起点，不是完整边界：它漏了 DB 水合读取、质量/几何/profile/debug
产物和 Pipeline 内部大量 `Path` I/O，还把 `source-images` 这类外部输入误列为 Storage 对象。
若逐行机械替换，既会漏真实写入，又会把 Storage 侵入所有处理模块。本期改以以下不变量验收。

### 8.1 应用级实例与依赖注入

- 每次 `create_app()` 创建一个 `LocalFileSystemStorage(default_roots())`，同一实例挂
  `app.state.storage`，并注入 `TaskManager` 与应用级 `UploadRuntime`。
- 生产代码不设模块级 Storage setter。上传会话表归 `UploadRuntime` 所有，路由从 `Request.app.state`
  取运行时，两个 FastAPI app / 两个测试 client 不共享会话。
- `routes.py` 迁移期仍保留 TaskManager setter，但启动失败回滚和正常 shutdown 都必须
  `set_task_manager(None)`，不能把已关闭 app 的 manager 泄漏给下一个 app。
- shutdown 按“预热任务 → NER → TaskManager → 上传清理循环 → 被引用上传会话 → Pipeline → DB”
  逐项尝试释放；任一步失败只记录并继续，全部步骤结束后再抛最早异常。`set_task_manager(None)` 位于
  最外层 `finally`，不能因前序资源关闭失败而跳过。
- `LocalFileSystemStorage.key_for_path()` / `path_for_key()` 是 #10 的 `LocalPathStorage` 过渡桥；
  P0 仍由 SQLite 存绝对路径，所以本期**不是 S3-ready 完成态**。#16 改 DB 存 key 后删除该桥。

### 8.2 任务输出：一个有 owner 的工作区

- `TaskManager.run_task()` 把 `task.output_dir` 映射为 `outputs/...` prefix，进入
  `storage.local_workspace(prefix)` 后才调用 `Pipeline.process_tree()`。Pipeline、Renderer、
  exporter、质量报告、几何 sidecar、profile/debug 继续拿真实 `Path`，但所有输出都被该工作区包住。
- 正常返回时 `absorb(local_dir, prefix)` 成功后才提交任务终态。Pipeline 抛异常或任务取消时也
  收回部分产物，二次失败只留痕。所有路径等本次 `absorb` 退出才释放输出占用，重复取消也不例外。
- 工作区之外的 `debug/error.txt` 走 `put`，编辑保存两份 Markdown 走 `put_with_sidecar`。
- `load_persisted_tasks()` 的 `document.md` / `.document.anchored.md` 水合读取走 Storage；
  缺 anchored 时仍按既有语义回退 document，读取失败留 warning、不阻断其它历史任务水合。
  预览时在读取占用内重新核对当前成稿，只采用能还原它的带页标版本。保存时在独占内
  核验成稿可读性，防止把读取故障当成空稿。故障消除后可直接重试，其他分册独立可用。
- 默认输出目录从 Storage 的 `outputs` 根生成，不再直接拼 `tempfile.gettempdir()`；设置
  `DOCRESTORE_WORK_ROOT` 后，新任务、工作区和删除必须使用同一根。

### 8.3 API：简单对象操作与短工作区

- files-index、代码文件、diagnostics、quality report 等简单读写使用
  `get_bytes` / `put` / `exists` / `list_keys`；layout/code-layout 保留现有同步 loader，
  由路由放进只读短工作区。
- result.json、ZIP、导出缓存等现有同步 helper 仍以 `Path` 为契约；路由为它们打开短
  `local_workspace`，在线程中复用 helper。只读 helper 不调用 `absorb`，写入 `.exports` 等缓存的
  helper 在退出前调用 `absorb`。
- API 不直接拼受管绝对路径；先由任务的 `output_dir` 得 prefix，再拼相对 key。资产路径白名单、
  code path 校验和 endpoint 原有错误码保持不变，不能用全局“Storage invalid 一律 400”改写现有
  404/400 差异。

### 8.4 上传：应用级运行时与流式工作区

- `UploadRuntime` 持有同一个 Storage 和本 app 的 sessions；session 保存稳定 `uploads/...` prefix，
  同时保留与现有 `image_dir` 契约兼容的本地 `upload_dir`。
- 上传仍按 64 KiB 分块写入 `local_workspace(session.prefix)`，完成后 `absorb`；不得先把整个文件读成
  bytes，也不得把工作区文件再 `put(Path)` 自拷贝。一次请求的元数据提交前，所有已写成功 target
  构成同一批次；请求取消、异常或 `absorb` 失败时，先等待当前半文件和本批已完成文件从 Storage 与
  工作区全部回滚，再原样传播主失败，不能留下未登记却会被 Pipeline 扫描的孤儿输入。
- 预览走 `key -> path_for_key -> FileResponse`；删单文件走 `delete`；TTL 与 shutdown 走
  `delete_prefix`。
- upload / complete / 单文件 delete 共用会话锁，并在拿锁后重验当前 session 与 `completed`；
  `complete` 返回后不能再有排队上传或删除提交。
- TTL 清理必须先成功 `delete_prefix` 再从 sessions 摘记录；失败留 session 供下轮重试。shutdown
  尝试所有会话、逐项记录失败，随后仍继续释放 manager / pipeline / DB，不因一个残留目录中断关机；
  清理被取消时必须 `shield` 并等物理删除结束，不能提前释放 marker。任务引用与 session 目录均按
  canonical 路径比较，`dir/.` 或目录软链别名不能绕过源图保护。
- `POST /tasks` 若认领现存上传目录，必须在该 session lock 内完成输入校验与 TaskManager 登记；TTL
  清理拿锁后重新收集任务引用。清理先拿锁则任务得到 404，任务先拿锁则引用在释放前可见，禁止使用
  锁外旧 snapshot 删除刚被任务认领的输入。

### 8.5 `image_dir` 排除项

`/crop/detect`、`/crop/image`、`list_source_images`、`get_source_image` 继续直接访问 `image_dir`。
它可能是 NAS、服务器 stage 的叶子软链目录或上传完成后暴露的本地目录，无法统一映射成 outputs key。

`/crop/image` 保持词法边界检查且仅放行服务创建的最终级软链，不能先解析最终文件再做包含判断。
同时明确既有例外：PDF / PPTX ingest 会向输入目录写派生 PNG，因此“照片/源图 API 直接读取”不等于
“整个 image_dir 永远只读”。#10 不扩大或迁移该行为，后续输入纳管另立 issue。

### 8.6 任务删除事务与并发

共享判断按 Storage 解析后的目录段比较，包括相同路径与祖先、后代关系。交付和编辑
核对实际文档目录。运行、续跑和删除按整棵任务输出树占用。失效记录与写入前的事务
见[任务归属](pipeline.md)。查不到可靠归属时保留目录和任务记录。

删除输出时依次执行以下步骤。

1. 把[登记的实际工作根](data-models.md)映射为 canonical Storage prefix，确认规范路径仍匹配。
   已改指或撤下的别名不改变回收目标。原工作根自身无法核实时保留任务供重试。
   旧记录没有实际工作根时，以登记路径为准。若分册输出路径能证明冲突，或只有别名
   且没有任何分册落点记录，保留任务和目录供核实。旧任务仅有登记路径且需要实际回收时，
   要求直接目录仍在，先记录已核对的工作根，再清理。这样即使最后删记录失败，重启后
   仍能区分原目录已回收和旧别名已经消失。锁内登记 `_deleting_output_prefixes`。
   `_active_output_prefixes` / `_resuming_output_prefixes` 命中时拒绝删除，resume 和显式复用同
   prefix 的 create 同样必须拒绝。
2. 检查除当前任务外的内存和 DB 引用。相同或祖先目录仍有引用时由最后的持有人删除。
   待启动或处理中的任务即使尚未认领输出，也要在登记删除时保留它们的路径依赖。
   临时路径按原路径和规范前缀记录，不能据此撤销或替代同 ID 的历史归属。
   若旧任务没有落点记录且其别名现指向待回收范围，或旧分册对该范围的归属互相矛盾，
   两方均保留记录并报告冲突，待解除交叠后重试。尚未载入内存的任务也使用同一判断。
3. 无共享引用及路径依赖时调用 `storage.delete_prefix(prefix)`。LocalFS 按规范目录保留
   共享子树，另从每位持有人登记的路径核对途经的链接（含间接链接）和回退所需目录。
   即使目标位于相邻分支，也要保留访问所需的目录项，仍回收沿途独占的文件。删除期间，
   经该分支引用其他目录的新任务等清理完成后再登记。失败保留任务和 DB 记录。
4. 再删 DB 行，最后摘内存记录。该阶段一旦启动，即使收到取消也须等两者同步结束。
   DB 删除失败时产物可能已删，但记录保留，重试依靠幂等删除收敛。
5. 外层删除协程被取消时，仍用 `shield` 等待实际文件操作结束，随后在 `finally` 清除删除中标记。

这比旧 #20 的“先摘记录再 rmtree”更强：删除失败不会谎报成功或留下不可见孤儿，同时 marker 关闭了
删除期间又被 resume/create 复用的竞态窗口。

编辑成稿和源码时，LocalFS 的 `put_with_sidecar` 在独占目录和取消保护内先替换
附属文件（预览或索引），最后替换主文件。第二步写入失败时恢复原附属文件，没有原件时
撤回新建的附属文件。每个文件独立原子替换，进程中断仍需靠正文或源码摘要核对同版性。

### 8.7 `FileResponse` 与 HTTP 错误

`get_task_asset`、`get_processed_image`、`get_upload_session_file` 保留 `FileResponse`，仅把取路径
收口为 `path_for_key`。必须回归普通 GET/HEAD 的 `ETag`、`Last-Modified`、`Accept-Ranges`，以及
`Range: bytes=0-0` 的 `206 + Content-Range`。真正对象存储后再统一评估 302 预签名或流式响应。

`StorageKeyNotFoundError` 沿用各端点既有 404 code；`StorageKeyInvalidError` 由端点原有路径语义决定
400 或 404；权限、磁盘满等其余 `OSError` 原样成为 500，不吞、不降级。

### 8.8 #10 验收矩阵

| 类别 | 必须覆盖 |
|---|---|
| 生产 wiring | app / manager / upload runtime 使用同一 Storage；双 app 会话隔离；shutdown 逐项清理、首错后抛、清引用 |
| 输出工作区 | 文档、PPT、代码三模式均经 `local_workspace + absorb`；异常/取消保留主失败 |
| 水合与默认根 | anchored 优先回退、Storage 读取、`DOCRESTORE_WORK_ROOT` 默认输出 |
| API 受管 I/O | asset、files-index、code file/update、diagnostics、result.json、download、quality、layout/code-layout、processed image |
| 上传 | 64 KiB 流式、取消无半文件、预览、单删、TTL/shutdown、任务认领竞态、删除失败可重试、双 app 隔离 |
| 删除事务 | Storage 失败保记录/字节、DB 失败可重试、共享目录不删 prefix、删除中 resume/create 被拒 |
| FileResponse | ETag / Last-Modified / Accept-Ranges / Range 206 三个端点 |
| 排除项 | crop/source 四条保持 Storage-free；stage 最终级软链回归不退化 |

验收测试以调用边界/行为为准，不再用易随重构漂移的固定“27 行”数量冒充完整覆盖。

## 9. 自测验收（issue #9 门槛）

- [x] 单测覆盖 §5.1 全部方法正路径 + 边界：不存在 key、越界 key（`../` 穿越 / 绝对路径 / symlink 逃逸 /
      `prefix` 等于根本身）、非法分段（`.` / `..` / 空段 / 反斜杠 / 控制字符）、未知 area、并发写同 key
      → `tests/storage/`（59 用例：`test_storage_keys.py` 27 + `test_local_storage.py` 32）
- [x] path_guard 越界语义收进本地实现，正负路径证据贴 issue
      → 15 条非法 key 参数化 + symlink 逃逸 + `key_for_path` 反向越界 + `delete_prefix("outputs")` 被拒
- [x] 截至 #10 收口，`mypy --strict backend tests scripts`（313 文件 Success）+
      `ruff check backend tests scripts`（All checks passed）绿；全量回归
      **2162 passed / 27 skipped**，OCR fixture skip 基线 19/19 未扩大

实测环境注记：本机 `docrestore` conda env 的 editable `.pth` 指向另一个旧 checkout，裸 `pytest`
会 `ModuleNotFoundError: docrestore.storage`。真回归信号用
`PYTHONPATH=backend <env>/bin/python -m pytest`；CI 每次全新安装不受影响
（`pyproject.toml` 的 `packages = ["backend/docrestore"]` 递归含新子包）。

## 10. 工程度自评

**刚刚好。**#10 不把 Storage 逐层灌进 Pipeline/Renderer，而在真实边界设置一个工作区 owner；
API / upload 只在对象操作和短工作区处依赖 Storage。不引入 `Repository`/`TaskQueue`/`EventBus`；
`area` 只有两个、且都是现实中已存在的两个根。

**欠工程风险已规避**：若不补 `delete_prefix` 而让调用方继续自己 rmtree，`path_guard` 的边界语义
就会留在 Storage 外面 —— 等于抽象没兜住最危险的那个操作（#34 的原始事故正是 rmtree）。
**过度承诺已规避**：绝对路径 DB + `path_for_key` 仍是 LocalFS 过渡桥，#10 只完成 P0 本地生产收口，
不宣称当前实现可直接替换成 S3。

## 11. 相关文档

- [Pro 版架构草案](../pro-architecture.md) §2 / §7.2
- [issue #10 Storage 收口验收报告](../issue-10-storage-acceptance.md)
- [Windows/WSL2 产品架构](../windows-wsl2-product-architecture.md) —— WSL ext4 数据根与跨边界传输
- [Pro 版阻碍点评审](../pro-blockers-review.md) S-4
- [Pipeline](pipeline.md)｜[API](api.md)｜[后端架构总览](README.md)
