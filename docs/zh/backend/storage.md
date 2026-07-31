<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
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
| 调用点切换 | ❌ 一个都不切 | #10 |
| S3/MinIO 实现、DB 存 key 的 schema 迁移 | ❌ | #16 |
| 多租户 key 前缀 | ❌ | #17 |

**硬约束：Linux 行为零变化。**本地实现是对现有磁盘行为的**封装**，不是重写——落点路径、
原子性、幂等性、mkdir 时机都与现状逐条对齐（§6 逐项标注抄自哪里）。

Windows 商业首版仍使用 `LocalFileSystemStorage`，但整个后端位于 WSL2，数据根必须落 WSL ext4。
Windows 原图通过 loopback 上传一次，结果通过下载 API 返回一次；`/mnt/c` 与 `\\wsl$` 不作为 OCR、
SQLite、模型或缓存工作目录。该目标依赖 #10 完成生产调用点收口，目前尚未实现，详细边界见
[Windows/WSL2 产品架构](../windows-wsl2-product-architecture.md)。

## 2. 决策记录（2026-07-25 用户确认）

1. **子进程边界给显式逃生口**：`local_workspace()` / `absorb()` 进接口。理由：pandoc / weasyprint
   （[`exporters/base.py:99`](../../../backend/docrestore/output/exporters/base.py) 的
   `export(doc_md: Path, assets_dir: Path, out_path: Path)` + `run_export_command`）与 OCR worker
   （`scripts/paddle_ocr_worker.py` 的 `predict(str(img_path))`，且自己往盘上写裁图）**只吃真实本地路径**，
   不可能经 `get_bytes` / stream 中转。把"这里必须有本地盘"写进接口，而不是藏在实现里靠巧合工作。
2. **只读输入 `image_dir` 不纳入 Storage**：[`path_guard.py:34`](../../../backend/docrestore/pipeline/path_guard.py)
   已明确 `image_dir` 刻意不受守卫约束（合法指向 NAS 等外部只读路径，加边界会误杀正常用法）。纳入
   Storage 就得在建任务时强制复制进受管区 = 行为变化 + 多一份全量拷贝，与 #8 里程碑「Linux 行为零变化 +
   产物逐字节一致」直接冲突。SaaS 形态靠"上传即入 Storage"这条既有路径解决，留 #17。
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

package "调用方（#10 收口）" {
  [output/renderer.py] as REN
  [output/exporters/*] as EXP
  [api/routes.py] as ROU
  [api/upload.py] as UPL
  [pipeline/task_manager.py] as TM
}

package "抽象层（#9 本期）" {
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

database "image_dir\n外部只读输入\n不纳入 Storage" as IMG

REN -down-> API
EXP -down-> API
ROU -down-> API
UPL -down-> API
TM -down-> API

API .down.> ERR : 错误形态
API <|.down. LOC
API <|.down. S3
LOC -down-> OUT : key <-> 路径双向映射
LOC -down-> UPD
ROU -right-> IMG : 直读（决策 2）

note right of API
  子进程边界逃生口
  local_workspace() -> Path
  absorb(local_dir, prefix)
  pandoc / weasyprint / OCR worker
  只吃真实本地路径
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
这是典型的"本地能跑、生产静默丢"埋雷。因此：① 它进接口而不是留在实现里；② #10 的每个写路径都要显式
调用（本地是语义占位）；③ 本地实现对入参做一致性校验，让错用在开发期就炸出来，而不是等到 P3。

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
`tenant_id` key 前缀（#17）｜任何调用点切换（#10）｜`Repository`/`TaskQueue`/`EventBus`
（pro-architecture §2 原则 4，推迟到 #16）。

## 8. #10 收口范围（实测清单）

issue #10 正文只举了 3 个 API 直读点（assets / download / source-images）且行号已漂移。
**以本表为准**（行号为 2026-07-26 实测，`dc16e0f`）。

### 8.1 写入点

| 位置 | 现状 | 收口后 |
|---|---|---|
| `output/renderer.py:78` + `:97,105` | `images_dir.mkdir` + aiofiles 写 `document.md` / anchored sidecar | `put` |
| `output/renderer.py:136-137` | `exists` 判定 + `shutil.copy2` OCR 裁图 | `exists` + `copy` |
| `output/sidecar_common.py:51-57` | `write_json_sidecar` | `put` |
| `output/exporters/base.py:121-150` | `export_to_cache`（mkstemp + `os.replace`）→ `.exports/` | `local_workspace` + `put` |
| `output/code_renderer.py:83,106-107,185,189` | `files/` 整树 + `files-index.json` + `document.md` | `put` |
| `pipeline/task_manager.py:145-151` | `debug/error.txt` | `put` |
| `pipeline/task_manager.py:817,827` + `:841,844` | 编辑保存 markdown：双重 `output_dir_within_root` 写守卫（#62/#27）+ aiofiles 写 `document.md` 与 anchored 副本 | `put`（守卫内置） |
| `api/upload.py:354` + `:243` | `target.parent.mkdir` + `_save_uploaded_file` 流式写 | `put` |
| `api/routes.py:1591` → `:1621` `_write_code_file_and_index` | 写 `files/` 下源文件 + `files-index.json` RMW（锁串行化） | `get_bytes` + `put` |

### 8.2 读取点（受管区，需收口）

issue 正文举的 `assets` / `download` 两行确实在此表内（行号都已漂移），**其余 8 行 issue 都没提**；
它举的第三行 `source-images` 反而属 §8.3 不收口：

| 位置 | 现状 | 收口后 |
|---|---|---|
| `api/routes.py:1362,1386` `get_task_asset` | `FileResponse` | `path_for_key` + `FileResponse`（见 8.4） |
| `api/routes.py:1408,1417` `get_task_files_index` | `read_text` 读 `files-index.json` | `get_bytes` |
| `api/routes.py:1464,1476` `get_task_code_file` | `read_text` 读 `files/` 下源文件 | `get_bytes` |
| `api/routes.py:1513-1527` `diagnose_task_code_file` | 读 `files/` + `files-index.json` 判语言 | `exists` + `get_bytes` |
| `api/routes.py:1722-1747` `download_task_result` | `_build_result_zip_bytes` 扫 `output_dir` 整树组 zip | `local_workspace` + `list_keys` |
| `api/routes.py:1828-1831` `get_task_quality_report` | `rglob(".quality_report.json")` + `read_text` | `list_keys` + `get_bytes` |
| `api/routes.py:2219,2270` `get_task_layout` | 读 `.layout.json` / ppt layout sidecar | `get_bytes` |
| `api/routes.py:2361` `get_task_code_layout` | 读 `.code_layout.json` | `get_bytes` |
| `api/routes.py:2440,2448` `get_processed_image` | `_find_processed_image` 探 variant 目录 + `FileResponse` | `exists` + `path_for_key`（见 8.4） |
| `api/upload.py:413,433` `get_upload_session_file` | `FileResponse`（`uploads` 区） | `path_for_key` + `FileResponse` |

另有 `api/routes.py:1287,1315` 的 `result.json` 端点经 `_build_result_json:1253` 读
`document.md` + `images/`，但它调的是 `output/json_export` 的 core 函数（吃 `Path`），
属**core 侧**收口，不算 API 直读；`_build_result_zip_bytes` 内的 `_add_doc_to_zip:451`、
`_add_subtree_to_zip:477` 同理，随 download 一行处理。

### 8.3 读取点（`image_dir`，按决策 2 保持直读，**不收口**）

| 位置 | 读自 |
|---|---|
| `api/routes.py:700-708,712-719` `get_crop_image` | 请求参数 `image_dir` |
| `api/routes.py:667,700` `/crop/detect` | 同上 |
| `api/routes.py:1874-1876` `list_source_images` | `task.image_dir` 扫描 |
| `api/routes.py:1907,1925` `get_source_image` | `task.image_dir`（stage 目录含 symlink，见 #22） |

这四处是 §3 图里 `ROU -right-> IMG : 直读（决策 2）` 那条边。`image_dir` 可能是上传会话目录
（恰在 `uploads` 区）、也可能是 NAS/本地任意只读路径或 `_stage_files` 建的 symlink stage 目录 ——
无法统一映射成 key，纳管即行为变化。**issue #10 原文把 source-images 列进收口清单是错的**，
以本节为准。

`/crop/image` 对相对名采用未跟随软链的词法边界检查：绝对路径、`..`、非图片后缀以及从根到父目录
之间的任意 symlink 均拒绝；最终文件自身可为 symlink，以兼容 `_stage_files` 创建的 stage 输入。
不得先解析最终文件再做包含判断，否则合法 stage 软链会因目标位于原目录而被误判为越界。
该叶子软链例外建立在当前“鉴权后的单用户自部署 + `image_dir` 来自本服务输入流程”信任前提上；
现有原始路径参数无法证明软链创建者。若升级为多租户服务，必须改用不透明 stage handle 与服务端清单，
不能继续把客户端传入的任意本机目录视为租户隔离边界。

### 8.4 保留 `FileResponse`（2026-07-26 用户决策）

不把 `FileResponse` 换成 `StreamingResponse(open_read_stream(...))`：切换会丢掉 `ETag` /
`Last-Modified` / `Range`（实测 starlette 1.3.1 的 `FileResponse` 三者都基于 `stat()` 自动生成，
`StreamingResponse` 一个都没有），前端图片预览的条件请求与断点续传行为都会变 —— 与 #8 里程碑
「Linux 行为零变化」直接冲突。

因此 #10 的三个 `FileResponse` 端点（`get_task_asset` / `get_processed_image` /
`get_upload_session_file`）只把**取路径**这一步收口：走本地实现的 `path_for_key`（§4 标注的过渡桥），
拿到 `Path` 后照旧 `FileResponse`。真正的流式读 / presigned URL 推到 P3（#16）有对象存储时再做 ——
那时本地路径不复存在，响应头变化与存储后端切换一起发生、一次评估。

### 8.5 删除点

| 位置 | 现状 | 收口后 |
|---|---|---|
| `pipeline/task_manager.py:989,1032` | `output_dir_within_root` 二次守卫（#34 TOCTOU）+ 引用护栏（#20）+ `rmtree` | `delete_prefix`（守卫内置，引用护栏留在调用方） |
| `api/upload.py:255,260,464` | 超限/失败/删文件 `unlink(missing_ok=True)` | `delete` |
| `api/upload.py:560,594` | 会话过期 / shutdown 清理 `rmtree` | `delete_prefix` |
| `output/exporters/base.py:167,175` | `rglob(".exports")` 逐个 `rmtree` | `list_keys` + `delete_prefix` |

## 9. 自测验收（issue #9 门槛）

- [x] 单测覆盖 §5.1 全部方法正路径 + 边界：不存在 key、越界 key（`../` 穿越 / 绝对路径 / symlink 逃逸 /
      `prefix` 等于根本身）、非法分段（`.` / `..` / 空段 / 反斜杠 / 控制字符）、未知 area、并发写同 key
      → `tests/storage/`（58 用例：`test_storage_keys.py` 27 + `test_local_storage.py` 31）
- [x] path_guard 越界语义收进本地实现，正负路径证据贴 issue
      → 15 条非法 key 参数化 + symlink 逃逸 + `key_for_path` 反向越界 + `delete_prefix("outputs")` 被拒
- [x] `mypy --strict backend tests scripts`（301 文件 Success）+ `ruff check backend tests scripts`
      （All checks passed）绿；全量回归 **2048 passed / 29 skipped**（改造前 1990 passed / 29 skipped，
      净增 58，skip 基线 19/19 未扩大）

实测环境注记：本机 `docrestore` conda env 的 editable `.pth` 指向另一个旧 checkout，裸 `pytest`
会 `ModuleNotFoundError: docrestore.storage`。真回归信号用
`PYTHONPATH=backend <env>/bin/python -m pytest`；CI 每次全新安装不受影响
（`pyproject.toml` 的 `packages = ["backend/docrestore"]` 递归含新子包）。

## 10. 工程度自评

**刚刚好。**签名里 13 个方法**每一个都有实测调用点**（§8 逐行对应），没有一个是猜的；只做一个实现；
不引入 `Repository`/`TaskQueue`/`EventBus`；`area` 只有两个、且都是现实中已存在的两个根；
`local_workspace`/`absorb` 是**暴露约束**而非增加能力。

**欠工程风险已规避**：若不补 `delete_prefix` 而让调用方继续自己 rmtree，`path_guard` 的边界语义
就会留在 Storage 外面 —— 等于抽象没兜住最危险的那个操作（#34 的原始事故正是 rmtree）。

## 11. 相关文档

- [Pro 版架构草案](../pro-architecture.md) §2 / §7.2
- [Windows/WSL2 产品架构](../windows-wsl2-product-architecture.md) —— WSL ext4 数据根与跨边界传输
- [Pro 版阻碍点评审](../pro-blockers-review.md) S-4
- [Pipeline](pipeline.md)｜[API](api.md)｜[后端架构总览](README.md)
