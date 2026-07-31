# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""``LocalFileSystemStorage`` 行为契约（#9）。

对齐 ``docs/zh/backend/storage.md`` §5.2 逐方法契约与 §6 本地实现语义：原子写、
幂等删除、目录不算对象、子进程边界零拷贝、并发写同 key 只见完整值。
``roots`` / ``storage`` fixture 见 conftest.py。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import pytest

from docrestore.storage.base import (
    Storage,
    StorageArea,
    StorageKeyInvalidError,
    StorageKeyNotFoundError,
)
from docrestore.storage.local import LocalFileSystemStorage

DOC_KEY = "outputs/docrestore_t1/document.md"


def test_local_impl_satisfies_protocol(storage: LocalFileSystemStorage) -> None:
    """结构化一致性由 mypy --strict 在这条标注上把关（运行期只作冒烟）。"""
    contract: Storage = storage
    assert contract is storage


# ── 单对象读写 ────────────────────────────────────────────────


async def test_put_get_round_trip(storage: LocalFileSystemStorage) -> None:
    """字节原样往返，含非 ASCII 正文（产物是中文 markdown）。"""
    payload = "# 标题\n正文内容\n".encode()

    await storage.put(DOC_KEY, payload)

    assert await storage.get_bytes(DOC_KEY) == payload


async def test_put_creates_parent_dirs(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path],
) -> None:
    """多层 key 自动建父目录（镜像 renderer 的 mkdir(parents=True)）。"""
    await storage.put("outputs/t1/sub/deep/images/0.jpg", b"jpeg")

    target = roots[StorageArea.OUTPUTS] / "t1/sub/deep/images/0.jpg"
    assert target.read_bytes() == b"jpeg"


async def test_put_overwrites_and_leaves_no_temp_file(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path],
) -> None:
    """覆盖写生效，且临时文件不残留（原子落位后 tmp 已被 rename 掉）。"""
    await storage.put(DOC_KEY, b"old")
    await storage.put(DOC_KEY, b"new")

    assert await storage.get_bytes(DOC_KEY) == b"new"
    doc_dir = roots[StorageArea.OUTPUTS] / "docrestore_t1"
    assert list(doc_dir.glob(".*.tmp")) == []


async def test_put_from_path_preserves_mtime(
    storage: LocalFileSystemStorage, tmp_path: Path,
) -> None:
    """``Path`` 入参走 copy2 保 mtime——OCR 裁图复制的现行为不能变。"""
    src = tmp_path / "crop.jpg"
    src.write_bytes(b"binary-image-bytes")
    os.utime(src, ns=(1_234_567_891_000_000_000, 1_234_567_891_000_000_000))
    expected_mtime = src.stat().st_mtime_ns

    await storage.put("outputs/t1/images/s_0.jpg", src)

    meta = await storage.stat("outputs/t1/images/s_0.jpg")
    assert meta.size == len(b"binary-image-bytes")
    assert meta.mtime_ns == expected_mtime


async def test_put_from_missing_path_raises_file_not_found(
    storage: LocalFileSystemStorage, tmp_path: Path,
) -> None:
    """源是 key 空间之外的本地路径，缺失时不伪装成 ``StorageKeyNotFoundError``。"""
    with pytest.raises(FileNotFoundError) as excinfo:
        await storage.put(DOC_KEY, tmp_path / "nope.jpg")
    assert not isinstance(excinfo.value, StorageKeyNotFoundError)


async def test_get_bytes_missing_raises_not_found(
    storage: LocalFileSystemStorage,
) -> None:
    """不存在 → ``StorageKeyNotFoundError``，且兼容既有 ``FileNotFoundError`` 分支。"""
    with pytest.raises(StorageKeyNotFoundError) as excinfo:
        await storage.get_bytes(DOC_KEY)
    assert isinstance(excinfo.value, FileNotFoundError)


async def test_stream_reassembles_in_chunks(storage: LocalFileSystemStorage) -> None:
    """分块读拼回原文，且真的按 ``chunk_size`` 切（块数与大小可核）。"""
    payload = bytes(range(256)) * 4
    await storage.put(DOC_KEY, payload)

    stream = storage.open_read_stream(DOC_KEY, chunk_size=100)
    chunks = [chunk async for chunk in stream]

    assert b"".join(chunks) == payload
    assert [len(c) for c in chunks] == [100] * (len(payload) // 100) + [
        len(payload) % 100,
    ]


async def test_stream_rejects_non_positive_chunk_size(
    storage: LocalFileSystemStorage,
) -> None:
    """非正块大小是调用方 bug，立刻 ``ValueError``，不静默按默认值跑。"""
    with pytest.raises(ValueError, match="chunk_size"):
        storage.open_read_stream(DOC_KEY, chunk_size=0)


async def test_stream_rejects_invalid_key_immediately(
    storage: LocalFileSystemStorage,
) -> None:
    """越界 key 在**调用点**就抛（便于路由给 400），不必等到迭代。"""
    with pytest.raises(StorageKeyInvalidError):
        storage.open_read_stream("outputs/../etc/passwd")


async def test_stream_missing_key_raises_on_first_iteration(
    storage: LocalFileSystemStorage,
) -> None:
    """"不存在"只能在首次迭代时暴露——这正是路由必须先 stat 才能 404 的原因。"""
    stream = storage.open_read_stream(DOC_KEY)

    with pytest.raises(StorageKeyNotFoundError):
        await anext(stream)


async def test_exists_and_stat_treat_dir_as_absent(
    storage: LocalFileSystemStorage,
) -> None:
    """目录不算对象：``exists`` 为 False、``stat`` 抛不存在（口径一致）。"""
    await storage.put(DOC_KEY, b"body")

    assert await storage.exists(DOC_KEY) is True
    assert await storage.exists("outputs/docrestore_t1") is False
    assert await storage.exists("outputs/t_absent/x.md") is False
    with pytest.raises(StorageKeyNotFoundError):
        await storage.stat("outputs/docrestore_t1")


async def test_copy_duplicates_content(storage: LocalFileSystemStorage) -> None:
    """库内拷贝内容一致，目标父目录按需创建。"""
    await storage.put(DOC_KEY, b"source-body")

    await storage.copy(DOC_KEY, "outputs/docrestore_t1/backup/document.md")

    assert await storage.get_bytes("outputs/docrestore_t1/backup/document.md") == (
        b"source-body"
    )


async def test_copy_without_overwrite_rejects_existing_target(
    storage: LocalFileSystemStorage,
) -> None:
    """``overwrite=False`` 且目标已存在 → ``FileExistsError`` 原样上抛。"""
    await storage.put(DOC_KEY, b"src")
    await storage.put("outputs/docrestore_t1/copy.md", b"dst")

    with pytest.raises(FileExistsError):
        await storage.copy(DOC_KEY, "outputs/docrestore_t1/copy.md", overwrite=False)

    assert await storage.get_bytes("outputs/docrestore_t1/copy.md") == b"dst"


async def test_copy_missing_source_raises_not_found(
    storage: LocalFileSystemStorage,
) -> None:
    """源 key 缺失 → ``StorageKeyNotFoundError``（源在库内，映射成库内错误）。"""
    with pytest.raises(StorageKeyNotFoundError):
        await storage.copy(DOC_KEY, "outputs/docrestore_t1/copy.md")


async def test_delete_is_idempotent(storage: LocalFileSystemStorage) -> None:
    """删除后再删不抛（镜像 unlink(missing_ok=True)）。"""
    await storage.put(DOC_KEY, b"body")

    await storage.delete(DOC_KEY)
    await storage.delete(DOC_KEY)

    assert await storage.exists(DOC_KEY) is False


# ── 前缀（目录）级 ────────────────────────────────────────────


async def test_list_keys_is_recursive_sorted_and_covers_hidden_dirs(
    storage: LocalFileSystemStorage,
) -> None:
    """递归、排序、且覆盖 ``.exports/`` 这类隐藏目录（导出缓存就在那）。"""
    await storage.put("outputs/t1/document.md", b"a")
    await storage.put("outputs/t1/images/0.jpg", b"b")
    await storage.put("outputs/t1/.exports/hash.pdf", b"c")

    assert await storage.list_keys("outputs/t1") == [
        "outputs/t1/.exports/hash.pdf",
        "outputs/t1/document.md",
        "outputs/t1/images/0.jpg",
    ]


async def test_list_keys_on_object_returns_itself(
    storage: LocalFileSystemStorage,
) -> None:
    """prefix 指向单个对象时返回它自己，而不是"明明有东西却给空列表"。"""
    await storage.put(DOC_KEY, b"a")

    assert await storage.list_keys(DOC_KEY) == [DOC_KEY]


async def test_list_keys_missing_prefix_is_empty(
    storage: LocalFileSystemStorage,
) -> None:
    """不存在的 prefix 返回空列表（不抛）。"""
    assert await storage.list_keys("outputs/t_absent") == []


async def test_list_keys_skips_escaping_symlink_with_warning(
    storage: LocalFileSystemStorage,
    roots: dict[StorageArea, Path],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """根外符号链接条目跳过但**留痕**：不炸掉整次列举，也不静默当不存在。"""
    await storage.put("outputs/t1/document.md", b"real")
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"loot")
    (roots[StorageArea.OUTPUTS] / "t1" / "leak.md").symlink_to(outside)

    with caplog.at_level(logging.WARNING):
        keys = await storage.list_keys("outputs/t1")

    assert keys == ["outputs/t1/document.md"]
    assert any("越界" in record.message for record in caplog.records)


async def test_list_keys_skips_same_root_sibling_symlink_with_warning(
    storage: LocalFileSystemStorage,
    roots: dict[StorageArea, Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """同受管根的最终级软链也不能把兄弟 prefix 的对象混入列举结果。"""
    await storage.put("outputs/t1/document.md", b"own")
    await storage.put("outputs/sibling/secret.md", b"secret")
    sibling = roots[StorageArea.OUTPUTS] / "sibling" / "secret.md"
    (roots[StorageArea.OUTPUTS] / "t1" / "leak.md").symlink_to(sibling)

    with caplog.at_level(logging.WARNING):
        keys = await storage.list_keys("outputs/t1")

    assert keys == ["outputs/t1/document.md"]
    assert any(
        "规范 prefix 外" in record.message for record in caplog.records
    )


async def test_delete_prefix_removes_tree_and_counts_objects(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path],
) -> None:
    """删整棵子树并返回对象数（目录不计数）。"""
    await storage.put("outputs/t1/document.md", b"a")
    await storage.put("outputs/t1/images/0.jpg", b"b")

    removed = await storage.delete_prefix("outputs/t1")

    assert removed == 2
    assert not (roots[StorageArea.OUTPUTS] / "t1").exists()


async def test_delete_prefix_is_idempotent_and_handles_single_object(
    storage: LocalFileSystemStorage,
) -> None:
    """不存在返回 0；prefix 指向单个对象时删它并返回 1。"""
    assert await storage.delete_prefix("outputs/t_absent") == 0

    await storage.put(DOC_KEY, b"a")
    assert await storage.delete_prefix(DOC_KEY) == 1
    assert await storage.exists(DOC_KEY) is False


async def test_delete_prefix_refuses_area_root(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path],
) -> None:
    """``delete_prefix("outputs")`` 必须拒——否则等于授权删掉整个工作根（#34 教训）。"""
    await storage.put(DOC_KEY, b"a")

    with pytest.raises(StorageKeyInvalidError):
        await storage.delete_prefix("outputs")

    assert roots[StorageArea.OUTPUTS].is_dir()
    assert await storage.exists(DOC_KEY) is True


async def test_areas_are_isolated(storage: LocalFileSystemStorage) -> None:
    """两个受管区互不串味：同名相对路径落不同根。"""
    await storage.put("outputs/same/a.md", b"from-outputs")
    await storage.put("uploads/same/a.md", b"from-uploads")

    assert await storage.get_bytes("outputs/same/a.md") == b"from-outputs"
    assert await storage.get_bytes("uploads/same/a.md") == b"from-uploads"


# ── 子进程 / 外部工具边界 ─────────────────────────────────────


async def test_local_workspace_is_zero_copy_and_absorb_accepts_it(
    storage: LocalFileSystemStorage,
) -> None:
    """本地工作区就是库内真实目录：外部工具写进去的文件立刻可经 key 读到。"""
    async with storage.local_workspace("outputs/t1/export") as workspace:
        assert workspace.is_dir()
        (workspace / "out.pdf").write_bytes(b"%PDF-fake")
        await storage.absorb(workspace, "outputs/t1/export")

    assert await storage.get_bytes("outputs/t1/export/out.pdf") == b"%PDF-fake"


async def test_absorb_rejects_foreign_dir(
    storage: LocalFileSystemStorage, tmp_path: Path,
) -> None:
    """拿别处的目录来 absorb 直接抛——错用要在开发期炸，而不是等 #16 静默丢数据。"""
    foreign = tmp_path / "elsewhere"
    foreign.mkdir()

    with pytest.raises(StorageKeyInvalidError):
        await storage.absorb(foreign, "outputs/t1/export")


# ── 直链 ──────────────────────────────────────────────────────


async def test_presign_download_returns_none_for_existing_object(
    storage: LocalFileSystemStorage,
) -> None:
    """本地无预签名能力 → ``None``，调用方据此回退流式读。"""
    await storage.put(DOC_KEY, b"a")

    assert await storage.presign_download(DOC_KEY, ttl_seconds=60) is None


@pytest.mark.parametrize("ttl", [0, -1])
async def test_presign_download_rejects_non_positive_ttl(
    storage: LocalFileSystemStorage, ttl: int,
) -> None:
    """非正 ttl 是调用方 bug，不能被"反正返回 None"掩盖。"""
    await storage.put(DOC_KEY, b"a")

    with pytest.raises(ValueError, match="ttl_seconds"):
        await storage.presign_download(DOC_KEY, ttl_seconds=ttl)


async def test_presign_download_missing_key_raises_not_found(
    storage: LocalFileSystemStorage,
) -> None:
    """不存在的 key 抛不存在，而不是返回 None 让调用方误以为"只是不支持"。"""
    with pytest.raises(StorageKeyNotFoundError):
        await storage.presign_download(DOC_KEY, ttl_seconds=60)


# ── 并发 ──────────────────────────────────────────────────────


async def test_concurrent_put_same_key_yields_one_complete_value(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path],
) -> None:
    """并发写同 key："最后写者胜"且**只可能读到某一份完整值**，无半成品、无残留 tmp。"""
    payloads = [bytes([index]) * (index + 1) * 512 for index in range(8)]

    await asyncio.gather(*(storage.put(DOC_KEY, data) for data in payloads))

    final = await storage.get_bytes(DOC_KEY)
    assert final in payloads
    doc_dir = roots[StorageArea.OUTPUTS] / "docrestore_t1"
    assert list(doc_dir.glob(".*.tmp")) == []
