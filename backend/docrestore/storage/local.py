# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""``Storage`` 的本地文件系统实现 —— **现行为封装，不是重写**（#9 / Pro P0.1）。

逐条对齐现状（改一处就是行为变化，改前先回 ``docs/zh/backend/storage.md`` §6）：

- 原子写：同目录 ``mkstemp`` → 写 → ``os.replace``
  （抄 ``output/exporters/base.py::export_to_cache``）
- 父目录创建：``mkdir(parents=True, exist_ok=True)``（抄 ``output/renderer.py``）
- 幂等删除：``unlink(missing_ok=True)``（抄 ``api/upload.py``）
- 子树删除：``shutil.rmtree`` 且**不吞错**（抄 ``pipeline/task_manager.py``）
- 越界判定：``resolve()`` + 严格子路径 + 不等于根本身（抄 ``pipeline/path_guard.py``）

阻塞 I/O 口径：单次 ``stat`` / ``mkdir`` / ``unlink`` 这类一个 syscall 的元数据操作直接
调（项目已在 ruff 全局 ignore ``ASYNC240`` 确认该口径）；**可能很慢的**读写全量字节、
``copy2``、``rmtree``、目录树遍历一律 ``asyncio.to_thread``，流式读走 ``aiofiles``。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import stat as stat_module
import tempfile
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import aiofiles

from docrestore.pipeline.path_guard import resolve_work_root
from docrestore.storage.base import (
    DEFAULT_CHUNK_SIZE,
    StorageArea,
    StorageKeyInvalidError,
    StorageKeyNotFoundError,
    StorageStat,
    make_key,
    validate_key_syntax,
)

logger = logging.getLogger(__name__)


def default_roots() -> dict[StorageArea, Path]:
    """默认受管区根目录。

    ``outputs`` 复用 ``path_guard.resolve_work_root()``（env ``DOCRESTORE_WORK_ROOT``，
    未设则系统临时目录）；``uploads`` 取系统临时目录，即 ``api/upload.py`` 的
    ``mkdtemp(prefix="docrestore_upl_")`` 落点。

    **为何向上依赖 pipeline.path_guard**：``DOCRESTORE_WORK_ROOT`` 的解析口径是安全
    相关语义，两份实现一旦漂移就是边界漏洞，单一真相源优先于层次洁癖。#10 收口时
    path_guard 的语义整体搬进本模块，届时这个反向依赖消失。
    """
    return {
        StorageArea.OUTPUTS: resolve_work_root(),
        StorageArea.UPLOADS: Path(tempfile.gettempdir()).resolve(),
    }


class LocalFileSystemStorage:
    """把受管区根目录下的真实文件系统包成 ``Storage``。"""

    def __init__(self, roots: Mapping[StorageArea, Path]) -> None:
        """按受管区 → 根目录建实现。

        每个根都过 ``resolve()``：与候选 key 路径同一解析口径，避免根本身处于符号
        链接下（如 macOS ``/tmp`` → ``/private/tmp``、pytest ``tmp_path``）造成
        ``is_relative_to`` 误判——理由同 ``path_guard.validate_output_dir``。

        参数:
            roots: 必须覆盖 ``StorageArea`` 全部取值；缺任何一个直接抛
                ``ValueError``（不静默回退到某个默认根，否则某个 area 会悄悄写错地方）。
        """
        self._roots: dict[StorageArea, Path] = {
            area: Path(path).resolve() for area, path in roots.items()
        }
        missing = sorted(area.value for area in StorageArea if area not in self._roots)
        if missing:
            raise ValueError(f"缺少受管区根目录: {missing}")

    # ── key ↔ 路径映射 ────────────────────────────────────────────

    @property
    def managed_roots(self) -> tuple[Path, ...]:
        """返回实际注入的受管根，用于校验独立资料库的边界。"""
        return tuple(self._roots.values())

    def path_for_key(self, key: str) -> Path:
        """key → 绝对路径；词法非法或越界抛 ``StorageKeyInvalidError``。

        越界判定吸收 ``path_guard`` 语义：``resolve()`` 折叠 ``..`` 并跟随已存在的
        符号链接段，随后要求结果**严格**落在受管区根下（等于根本身也拒——那等于授权
        操作整个工作根）。路径尚不存在时 ``resolve()`` 仍按词法折叠，故建目录前的
        校验同样有效。
        """
        area, rel_path = validate_key_syntax(key)
        root = self._roots[area]
        resolved = (root / rel_path).resolve()
        if resolved == root or not resolved.is_relative_to(root):
            logger.warning(
                "key 越界，拒绝: key=%s resolved=%s root=%s", key, resolved, root,
            )
            raise StorageKeyInvalidError(
                f"key 必须落在受管区 {root} 之下（当前解析为 {resolved}）: {key!r}",
            )
        return resolved

    def key_for_path(self, area: StorageArea, path: Path) -> str:
        """绝对路径 → key（**过渡桥**，不属 ``Storage`` 契约）。

        存在的唯一理由：P0 不动 DB schema（``persistence/database.py`` 仍存绝对路径），
        而 ``output_dir`` 是请求级用户可指定、resume 还会复用父任务目录，按 ``task_id``
        拼 key 会改掉这两条现行为。#16 把 DB 迁到存 key 之后本方法删除。
        """
        root = self._roots[area]
        resolved = path.resolve()
        if resolved == root or not resolved.is_relative_to(root):
            raise StorageKeyInvalidError(
                f"路径不在受管区 {root} 之下: {path}",
            )
        return make_key(area, *resolved.relative_to(root).parts)

    # ── 单对象 ────────────────────────────────────────────────────

    async def put(self, key: str, data: bytes | Path) -> None:
        """写入并覆盖；父目录按需创建，落位原子（见 ``_put_sync``）。

        ``data`` 为 ``Path`` 时是"从本地文件导入"：源文件不存在时 ``shutil.copy2`` 的
        ``FileNotFoundError`` 原样上抛——源是 key 空间之外的本地路径，不该伪装成
        ``StorageKeyNotFoundError``。
        """
        target = self.path_for_key(key)
        await asyncio.to_thread(_put_sync, target, data)

    async def get_bytes(self, key: str) -> bytes:
        """全量读取；不存在抛 ``StorageKeyNotFoundError``。"""
        target = self.path_for_key(key)
        try:
            return await asyncio.to_thread(target.read_bytes)
        except FileNotFoundError as exc:
            raise StorageKeyNotFoundError(f"key 不存在: {key!r}") from exc

    async def put_with_sidecar(
        self, key: str, data: bytes, sidecar_key: str, sidecar: bytes,
    ) -> None:
        """调用方须持有独占写入和取消保护。主文件替换失败时恢复先写入的预览或索引。"""
        if self.path_for_key(key) == self.path_for_key(sidecar_key):
            raise StorageKeyInvalidError("主文件与附属文件不能指向同一对象")
        try:
            previous = await self.get_bytes(sidecar_key)
        except StorageKeyNotFoundError:
            previous = None
        await self.put(sidecar_key, sidecar)
        try:
            await self.put(key, data)
        except BaseException:
            if previous is None:
                await self.delete(sidecar_key)
            else:
                await self.put(sidecar_key, previous)
            raise

    def open_read_stream(
        self, key: str, *, chunk_size: int = DEFAULT_CHUNK_SIZE,
    ) -> AsyncIterator[bytes]:
        """返回分块异步迭代器。key 校验**立即**执行，打开文件推迟到首次迭代。

        越界 key 在调用点就抛（便于路由 400），而"不存在"只能在迭代时才知道——调用方
        要 404 必须先 ``stat()`` / ``exists()``。
        """
        if chunk_size <= 0:
            raise ValueError(f"chunk_size 必须为正: {chunk_size}")
        target = self.path_for_key(key)
        return _iter_chunks(target, key, chunk_size)

    async def exists(self, key: str) -> bool:
        """对象是否存在；目录不算对象 → ``False``。"""
        return self.path_for_key(key).is_file()

    async def stat(self, key: str) -> StorageStat:
        """取 size + mtime_ns；不存在抛 ``StorageKeyNotFoundError``。

        目标是目录时同样抛"不存在"：目录不是对象，返回目录 inode 的 size 会是个
        看起来成功、实际无意义的答案（与 ``exists`` 的口径保持一致）。
        """
        target = self.path_for_key(key)
        try:
            raw = target.stat()
        except FileNotFoundError as exc:
            raise StorageKeyNotFoundError(f"key 不存在: {key!r}") from exc
        if not stat_module.S_ISREG(raw.st_mode):
            raise StorageKeyNotFoundError(f"key 不是对象（非普通文件）: {key!r}")
        return StorageStat(size=raw.st_size, mtime_ns=raw.st_mtime_ns)

    async def copy(
        self, src_key: str, dst_key: str, *, overwrite: bool = True,
    ) -> None:
        """库内拷贝（复用 ``put`` 的原子落位与 ``copy2`` 保 mtime 语义）。

        ``overwrite=False`` 时先探后拷，与现状 ``renderer.py`` 的
        "``src.exists() and not dst.exists()`` 才 copy2" 逐条同构（含同样的先探后写
        竞态——本期只封装不改语义）。
        """
        src = self.path_for_key(src_key)
        dst = self.path_for_key(dst_key)
        if not overwrite and dst.exists():
            raise FileExistsError(f"目标 key 已存在: {dst_key!r}")
        try:
            await asyncio.to_thread(_put_sync, dst, src)
        except FileNotFoundError as exc:
            raise StorageKeyNotFoundError(f"源 key 不存在: {src_key!r}") from exc

    async def delete(self, key: str) -> None:
        """幂等删除单个对象（不存在静默返回）。目录传进来会抛 ``IsADirectoryError``。"""
        self.path_for_key(key).unlink(missing_ok=True)

    # ── 前缀（目录）级 ────────────────────────────────────────────

    async def list_keys(self, prefix: str) -> list[str]:
        """递归列出 ``prefix`` 下对象 key，已排序；不存在返回空列表。

        ``prefix`` 指向单个对象时返回它自己（对齐对象存储的前缀命中语义，避免"明明有
        东西却返回空列表"这种静默错答）。目录内的符号链接即使仍落在同一受管根，
        解析后也必须属于规范化 prefix；指向兄弟 prefix 的条目跳过并留 warning。
        """
        area, _ = validate_key_syntax(prefix)
        base = self.path_for_key(prefix)
        normalized_prefix = self.key_for_path(area, base)
        return await asyncio.to_thread(
            self._list_sync, area, base, normalized_prefix,
        )

    def _list_sync(
        self,
        area: StorageArea,
        base: Path,
        normalized_prefix: str,
    ) -> list[str]:
        """遍历目录树取 key（阻塞，由 ``list_keys`` 放进线程）。"""
        if base.is_file():
            return [normalized_prefix]
        if not base.is_dir():
            return []
        keys: list[str] = []
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            try:
                key = self.key_for_path(area, path)
            except StorageKeyInvalidError:
                # 目录内有指向根外的符号链接（篡改/历史残留）：跳过但**留痕**，
                # 不让一个坏条目炸掉整次列举，也不静默把它当不存在。
                logger.warning("列举时跳过越界条目: %s", path)
                continue
            if not (
                key == normalized_prefix
                or key.startswith(f"{normalized_prefix}/")
            ):
                # 最终级文件软链可仍落在受管根内，却解析到请求 prefix 的兄弟
                # 子树；它不是根越界，但同样不能借列举泄漏兄弟对象。
                logger.warning(
                    "列举时跳过规范 prefix 外条目: path=%s key=%s prefix=%s",
                    path,
                    key,
                    normalized_prefix,
                )
                continue
            keys.append(key)
        return sorted(keys)

    async def delete_prefix(self, prefix: str) -> int:
        """删除 ``prefix`` 下整棵子树，返回删除的对象数；不存在返回 ``0``。

        不用 ``ignore_errors=True``：删除失败要抛出来让调用方感知（#34 的教训正是
        ``rmtree(ignore_errors=True)`` 静默且不可逆）。越界判定已内置在
        ``path_for_key``，调用方不必也不应在外面再补一层。
        """
        base = self.path_for_key(prefix)
        return await asyncio.to_thread(_delete_prefix_sync, base)

    def output_dependencies(self, original: str, key: str) -> set[Path]:
        """规范路径抹去了沿途的链接和 .. 之前的目录。只收集这些额外依赖。"""
        area, relative = validate_key_syntax(key)
        start = Path(original).absolute()
        if start == self._roots[area] / relative:
            return set()
        dependencies: set[Path] = set()
        pending = [start]
        visited: set[Path] = set()
        while pending:
            path = pending.pop()
            for entry in (path, *path.parents):
                if entry in visited:
                    break
                visited.add(entry)
                if entry.name == "..":
                    dependencies.add(entry.parent.resolve())
                elif entry.is_symlink():
                    link = entry.parent.resolve() / entry.name
                    dependencies.add(link)
                    pending.append(link.parent / link.readlink())
        return dependencies

    async def delete_unshared(self, prefix: str, references: Mapping[str, str]) -> int:
        """分开保护共享子树和到达其他输出所需的路径，沿途独占的文件仍须回收。"""
        base = self.path_for_key(prefix)

        def protected_paths() -> tuple[set[Path], set[Path]]:
            keep = set()
            via: set[Path] = set()
            for original, key in references.items():
                if key.startswith(prefix + "/"):
                    child = self.path_for_key(key)
                    if base == child or not child.is_relative_to(base):
                        raise StorageKeyInvalidError("保留目录不在待删除子树内")
                    keep.add(child)
                via.update(
                    path for path in self.output_dependencies(original, key)
                    if path.is_relative_to(base)
                )
            return keep, via

        if references:
            keep, via = await asyncio.to_thread(protected_paths)
            if keep or via:
                return await asyncio.to_thread(_delete_unshared_sync, base, keep, via)
        return await self.delete_prefix(prefix)

    # ── 子进程 / 外部工具边界 ─────────────────────────────────────

    @asynccontextmanager
    async def local_workspace(self, prefix: str) -> AsyncIterator[Path]:
        """产出可交给子进程的本地目录。

        本地实现**零拷贝返回真实目录**（这正是"行为不变"的来源），退出不清理；对象
        存储实现（#16）改为下载到临时目录并在退出时清理。目录不存在则创建。
        """
        base = self.path_for_key(prefix)
        base.mkdir(parents=True, exist_ok=True)
        yield base

    async def absorb(self, local_dir: Path, prefix: str) -> None:
        """本地为空操作，但**校验入参一致性**。

        本地实现下不调 ``absorb`` 也照样能跑，而对象存储实现里不调就静默丢数据 ——
        典型"本地能跑、生产丢"。这里断言 ``local_dir`` 确实是该 ``prefix`` 的落点，
        让错用（拿别处的临时目录来 absorb）在开发期就炸，而不是留到 #16。
        """
        expected = self.path_for_key(prefix)
        actual = local_dir.resolve()  # noqa: ASYNC240 - 单次路径解析，口径同模块 docstring
        if actual != expected:
            raise StorageKeyInvalidError(
                f"absorb 的目录与 prefix 不符: dir={actual} expected={expected}",
            )

    # ── 直链 ──────────────────────────────────────────────────────

    async def presign_download(self, key: str, ttl_seconds: int) -> str | None:
        """本地无预签名能力，恒返回 ``None``（调用方回退流式读）。

        仍做两件事，避免"永远返回 None"掩盖调用方的错用：``ttl_seconds`` 非正抛
        ``ValueError``；key 不存在抛 ``StorageKeyNotFoundError``。
        """
        if ttl_seconds <= 0:
            raise ValueError(f"ttl_seconds 必须为正: {ttl_seconds}")
        if not await self.exists(key):
            raise StorageKeyNotFoundError(f"key 不存在: {key!r}")
        return None


def _put_sync(target: Path, data: bytes | Path) -> None:
    """原子写：同目录临时文件 → 写/copy2 → ``os.replace``（阻塞，需放线程）。

    临时文件与目标同目录（同一文件系统）保证 ``os.replace`` 是原子 rename；读者只会
    看到"不存在"或"完整对象"，并发写同 key 是"最后写者胜"且两份都完整。任一步失败
    都清理临时文件并上抛原异常。语义抄自 ``output/exporters/base.py::export_to_cache``。
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        if isinstance(data, bytes):
            tmp_path.write_bytes(data)
        else:
            # copy2 保留 mtime——与 renderer 复制 OCR 裁图的现行为一致。
            shutil.copy2(data, tmp_path)
        os.replace(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)


def _delete_unshared_sync(base: Path, keep: set[Path], via: set[Path]) -> int:
    """不沿树内链接递归，未共享的整棵分支沿用原来的删除逻辑。"""
    ancestors = via | {parent for path in keep | via for parent in path.parents}
    pending = [base]
    count = 0
    while pending:
        directory = pending.pop()
        if not directory.exists():
            continue
        for path in directory.iterdir():
            if path in keep:
                continue
            if path.is_symlink():
                if path in ancestors:
                    continue
                path.unlink()
                count += 1
            elif path in ancestors:
                pending.append(path)
            else:
                count += _delete_prefix_sync(path)
    return count


def _delete_prefix_sync(base: Path) -> int:
    """删子树并返回删除的文件数（阻塞，需放线程）。"""
    if base.is_file():
        base.unlink(missing_ok=True)
        return 1
    if not base.is_dir():
        return 0
    count = sum(1 for path in base.rglob("*") if path.is_file())
    shutil.rmtree(base)
    return count


async def _iter_chunks(
    target: Path, key: str, chunk_size: int,
) -> AsyncIterator[bytes]:
    """按块产出文件内容；句柄在 ``async with`` 退出时释放（含提前关闭迭代器）。"""
    try:
        async with aiofiles.open(target, "rb") as handle:
            while chunk := await handle.read(chunk_size):
                yield chunk
    except FileNotFoundError as exc:
        raise StorageKeyNotFoundError(f"key 不存在: {key!r}") from exc
