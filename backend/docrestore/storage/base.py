# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Storage 抽象：产物存取的平台无关契约（#9 / Pro P0.1）。

设计与冻结签名见 ``docs/zh/backend/storage.md``。要点：

- **key 空间**：``"<area>/<rel_path>"``，``area`` 是受管区（本地对应一个根目录，
  对象存储对应 bucket/前缀）。``rel_path`` 允许多层，用于承载 ``{doc_dir}/`` 、
  ``images/`` 、 ``.exports/`` 、 ``debug/`` 等既有目录结构。
- **越界语义**：本模块只做与实现无关的**词法**校验（分段合法性、控制字符、绝对
  路径）；"解析后必须严格落在受管区根下"这条**边界**判定属实现内部（本地实现吸收
  ``pipeline/path_guard.py`` 的 ``resolve()`` + 严格子路径语义，对象存储天然无路径
  穿越问题）。
- **子进程边界**：``local_workspace`` / ``absorb`` 是显式逃生口。pandoc / weasyprint
  （``output/exporters/base.py``）与 OCR worker（``scripts/paddle_ocr_worker.py``）只吃
  真实本地路径，不可能经字节流中转——把这个约束写进接口，而不是藏在实现里靠巧合工作。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NoReturn, Protocol

#: key 分段符（与平台路径分隔符无关，key 永远用 ``/``）。
KEY_SEPARATOR = "/"

#: 默认流式读块大小（1 MiB）。
DEFAULT_CHUNK_SIZE = 1 << 20

#: 非法的 key 分段：空段、当前目录、父目录（``..`` 穿越在词法层就拒）。
_FORBIDDEN_SEGMENTS = frozenset({"", ".", ".."})


class StorageArea(StrEnum):
    """受管区。枚举值即 key 首段。

    两个取值不是提前抽象，而是现实里本来就有两个根：设了 ``DOCRESTORE_WORK_ROOT``
    时产物落工作根，而上传会话仍由 ``api/upload.py`` 的 ``mkdtemp`` 落在系统临时
    目录，两者会分叉。
    """

    #: 任务产物（``output_dir`` 子树）：可写、可删。
    OUTPUTS = "outputs"
    #: 上传会话文件：可写、可删，带会话 TTL 清理。
    UPLOADS = "uploads"


@dataclass(frozen=True, slots=True)
class StorageStat:
    """对象元信息。

    只给 ``Content-Length`` 与导出缓存命中判定用得上的两项，不预留 etag 等对象存储
    专有字段——本地文件系统没有对应概念，留空字段等于埋一个"看着有其实永远是 None"
    的坑，等 #16 真接 S3 时再按需扩。
    """

    #: 字节数。
    size: int
    #: 最后修改时间（纳秒，取 ``stat().st_mtime_ns``）。
    mtime_ns: int


class StorageError(Exception):
    """Storage 层错误基类。调用方可用它一把兜住本层所有可预期失败。"""


class StorageKeyNotFoundError(StorageError, FileNotFoundError):
    """key 不存在。

    同时继承 ``FileNotFoundError``：#10 收口期间已有的 ``except FileNotFoundError``
    分支继续成立，迁移过程不会因为换了异常类型而静默改变行为。
    """


class StorageKeyInvalidError(StorageError, ValueError):
    """key 非法（词法不合规）或越界（解析后不在受管区根下）。

    同时继承 ``ValueError``，与 ``pipeline/path_guard.py`` 的
    ``OutputDirRejected(ValueError)`` 同构；``api`` 层按 400 映射。
    """


def _reject(key: str, reason: str) -> NoReturn:
    """统一的 key 拒绝出口：抛 ``StorageKeyInvalidError`` 并带上原值与原因。"""
    raise StorageKeyInvalidError(f"非法 key（{reason}）: {key!r}")


def _has_control_char(value: str) -> bool:
    """是否含 ASCII 控制字符（含 NUL）或 DEL —— 落盘前一律拒。"""
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def validate_key_syntax(key: str) -> tuple[StorageArea, str]:
    """校验 key 词法并拆成 ``(area, rel_path)``；非法抛 ``StorageKeyInvalidError``。

    校验项（与实现无关，任何 ``Storage`` 实现都适用）：

    1. 非空、不以 ``/`` 开头（绝对路径）；
    2. 不含反斜杠、NUL 或其他 ASCII 控制字符（反斜杠一并拒，避免 Windows 分隔符
       混入 key 空间造成两种写法指向同一对象）；
    3. 首段必须是已知 ``StorageArea``；
    4. ``rel_path`` 至少一段，且任何一段不得为 ``""`` / ``"."`` / ``".."``。

    第 4 条同时保证 ``"outputs"`` 这种"光有受管区、没有相对路径"的 key/prefix 被拒
    —— 否则 ``delete_prefix("outputs")`` 就等于授权删掉整个工作根（镜像
    ``path_guard`` 拒绝 ``output_dir`` 等于工作根本身的理由）。

    参数:
        key: 待校验的 key 或 prefix。

    返回:
        ``(受管区, 相对路径)``；相对路径用 ``/`` 分段、无前后缀分隔符。
    """
    if not key:
        _reject(key, "空值")
    if key.startswith(KEY_SEPARATOR):
        _reject(key, "不得为绝对路径")
    if "\\" in key:
        _reject(key, "不得含反斜杠")
    if _has_control_char(key):
        _reject(key, "含控制字符")

    head, _, rest = key.partition(KEY_SEPARATOR)
    try:
        area = StorageArea(head)
    except ValueError:
        _reject(key, f"未知受管区 {head!r}")

    segments = rest.split(KEY_SEPARATOR)
    if not rest or any(seg in _FORBIDDEN_SEGMENTS for seg in segments):
        _reject(key, "相对路径为空或含空段 / . / ..")

    return area, KEY_SEPARATOR.join(segments)


def make_key(area: StorageArea, *parts: str) -> str:
    """拼 key 并过词法校验：``make_key(OUTPUTS, "t1", "images/0.jpg")``。

    ``parts`` 内部允许自带 ``/``（拼接后统一重新分段校验），便于调用方直接传相对
    路径片段而不必自己拆。

    参数:
        area: 受管区。
        parts: 相对路径片段，至少一个非空片段。

    返回:
        合法 key 字符串。
    """
    key = KEY_SEPARATOR.join((area.value, *parts))
    validate_key_syntax(key)
    return key


class Storage(Protocol):
    """产物存取契约。冻结签名见 ``docs/zh/backend/storage.md`` §5。

    实现约定：

    - 所有方法在 key 词法非法或越界时抛 ``StorageKeyInvalidError``；
    - 除文档明示的幂等方法（``delete`` / ``delete_prefix``）外，key 不存在抛
      ``StorageKeyNotFoundError``；
    - 其余 ``OSError``（权限、磁盘满、EISDIR 等）**原样上抛不包装**——不吞、不降级、
      不用空结果冒充成功。
    """

    async def put(self, key: str, data: bytes | Path) -> None:
        """写入 ``key`` 并覆盖同名对象；父目录按需创建，落位必须原子。

        ``data`` 为 ``Path`` 时表示"从本地文件导入"（大文件不必先读进内存）。
        """
        ...

    async def get_bytes(self, key: str) -> bytes:
        """全量读取。大对象请用 ``open_read_stream``，避免整块进内存。"""
        ...

    def open_read_stream(
        self, key: str, *, chunk_size: int = DEFAULT_CHUNK_SIZE,
    ) -> AsyncIterator[bytes]:
        """返回按 ``chunk_size`` 分块的异步迭代器（**非 async def**）。

        句柄在首次迭代时打开、迭代结束或提前关闭时在 ``finally`` 释放，因此可直接
        交给 ``StreamingResponse``。key 不存在的错误在**首次迭代**时才抛——调用方要
        给 404 必须先 ``stat()`` / ``exists()`` 探一次（现有端点本来就是先探再返回）。
        """
        ...

    async def exists(self, key: str) -> bool:
        """对象是否存在。目录不算对象 → ``False``。"""
        ...

    async def stat(self, key: str) -> StorageStat:
        """取对象元信息；不存在抛 ``StorageKeyNotFoundError``。"""
        ...

    async def copy(
        self, src_key: str, dst_key: str, *, overwrite: bool = True,
    ) -> None:
        """库内拷贝。

        源不存在抛 ``StorageKeyNotFoundError``；``overwrite=False`` 且目标已存在时
        ``FileExistsError`` 原样上抛（调用方自行决定跳过还是报错）。
        """
        ...

    async def delete(self, key: str) -> None:
        """删除单个对象。**幂等**：不存在时静默返回，不抛。"""
        ...

    async def list_keys(self, prefix: str) -> list[str]:
        """递归列出 ``prefix`` 下的**对象** key（不含目录本身），已排序。

        ``prefix`` 不存在返回空列表；``prefix`` 同样要过 key 词法校验。
        """
        ...

    async def delete_prefix(self, prefix: str) -> int:
        """删除 ``prefix`` 下整棵子树，返回删除的对象数。

        **幂等**：不存在返回 ``0``。越界判定内置——调用方不必也不应在外面再补一层
        边界校验。
        """
        ...

    def local_workspace(
        self, prefix: str,
    ) -> AbstractAsyncContextManager[Path]:
        """产出一个可交给子进程 / 外部工具的**本地目录**（async 上下文管理器）。

        本地实现零拷贝返回真实目录（这正是"行为不变"的来源），退出不清理；对象存储
        实现（#16）改为下载到临时目录、退出时清理。**在其中写出的内容必须显式
        ``absorb`` 才算入库**，详见 ``absorb``。
        """
        ...

    async def absorb(self, local_dir: Path, prefix: str) -> None:
        """把 ``local_workspace`` 目录内的新增/修改内容收回 ``prefix``。

        本地实现是空操作（目录本身就在库内），但**必须调用**：对象存储实现里不调就
        静默丢数据，是典型"本地能跑、生产丢"的埋雷。因此本地实现会校验 ``local_dir``
        确实是该 ``prefix`` 的落点，不符抛 ``StorageKeyInvalidError``，让错用在开发期
        就暴露而不是留到 #16。
        """
        ...

    async def presign_download(
        self, key: str, ttl_seconds: int,
    ) -> str | None:
        """返回带时效的下载直链。

        不支持预签名的实现返回 ``None``，调用方回退到流式读。
        """
        ...
