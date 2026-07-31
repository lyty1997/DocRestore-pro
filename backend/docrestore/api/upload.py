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

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""文件上传路由：会话管理 + 文件写入 + 清理"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Protocol, TypeVar

import aiofiles
from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import FileResponse

from docrestore.api.errors import APIErrorCode, ApiBusinessError
from docrestore.api.schemas import (
    UploadCompleteResponse,
    UploadFilesResponse,
    UploadFileItem,
    UploadSessionFileDeleteResponse,
    UploadSessionFilesResponse,
    UploadSessionResponse,
)
from docrestore.storage.base import (
    Storage,
    StorageArea,
    StorageKeyInvalidError,
    make_key,
    validate_key_syntax,
)

#: 收集"仍被某个 task 引用的 upload_dir"的回调类型。cleanup 会跳过这些
#: 目录，避免把正在被预览/浏览的任务原图误删。None 表示无约束（退化为
#: 旧行为：只按 TTL 清理）。
ReferencedDirsProvider = Callable[[], Awaitable[set[str]]]

logger = logging.getLogger(__name__)

upload_router = APIRouter()

_T = TypeVar("_T")


class UploadStorage(Storage, Protocol):
    """上传路由所需的本地路径桥。

    ``path_for_key`` 是 #10 迁移期保留 ``FileResponse`` 的过渡能力，不加入已冻结的
    ``Storage`` 契约；生产使用的 ``LocalFileSystemStorage`` 结构化满足本协议。
    """

    def path_for_key(self, key: str) -> Path:
        """把受管 key 映射为供 ``FileResponse`` 使用的本地绝对路径。"""
        ...


# 允许的扩展名：图片 + PDF + PPTX。一批上传三类输入互斥（闸见 upload_files）。
_IMAGE_EXTENSIONS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".bmp",
        ".tiff",
        ".tif",
    }
)
_PDF_EXTENSION = ".pdf"
_PPTX_EXTENSION = ".pptx"
_DOC_EXTENSIONS = frozenset({_PDF_EXTENSION, _PPTX_EXTENSION})
_ALLOWED_EXTENSIONS = _IMAGE_EXTENSIONS | _DOC_EXTENSIONS

# 输入类型标识（会话内互斥）
_IMAGE_KIND = "image"
_PDF_KIND = "pdf"
_PPTX_KIND = "pptx"

# 默认配置：PDF 多页/扫描件常超图片上限，单独放宽
_MAX_FILE_SIZE_MB = 50  # 图片单文件上限
_MAX_DOC_SIZE_MB = 200  # PDF / PPTX 单文件上限
_SESSION_TTL_SECONDS = 3600  # 1 小时
_CLEANUP_INTERVAL_SECONDS = 1800  # 过期上传会话清理轮询间隔（半小时）


@dataclass
class UploadedFileRecord:
    """上传会话中的单文件记录"""

    file_id: str
    filename: str
    relative_path: str
    size_bytes: int
    created_at: datetime = field(default_factory=datetime.now)


@dataclass
class UploadSession:
    """上传会话"""

    session_id: str
    prefix: str
    upload_dir: Path
    file_count: int = 0
    total_bytes: int = 0
    created_at: datetime = field(default_factory=datetime.now)
    #: 最近活动时间（上传 / 完成时刷新）。过期清理按它而非 created_at 判定，避免
    #: 分批 / 慢速上传超 1h 时把仍在用的会话误删（#26）。
    last_activity: datetime = field(default_factory=datetime.now)
    #: 进行中的 upload_files 请求数（活跃计数）。>0 时清理跳过该会话，杜绝
    #: rmtree 与写盘并发导致孤儿文件 + 事后 404（#26）。
    active_uploads: int = 0
    #: delete_prefix 在途标记。置位与路由读取之间无 await，防清理拿锁检查后在
    #: delete_prefix await 期间又有新请求抓到同一 session 并重建已删工作区。
    cleanup_in_progress: bool = False
    completed: bool = False
    files: dict[str, UploadedFileRecord] = field(default_factory=dict)
    #: 会话级串行锁（#30 U4）：input_kind 判定在无锁下于请求开头读一次，两个并发
    #: 请求对同一空会话可各自确立不同类型（图片 vs PDF/PPTX 混入同一目录）。持此锁
    #: 串行化「读 session_kind → 写文件 → 登记 files」的临界区，消解竞态。
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class UploadRuntime:
    """单个 FastAPI 应用拥有的上传状态与 Storage 实例。"""

    storage: UploadStorage
    sessions: dict[str, UploadSession] = field(default_factory=dict)


def _get_upload_runtime(request: Request) -> UploadRuntime:
    """从当前应用生命周期取上传运行时，未装配时明确报 500。"""
    runtime = getattr(request.app.state, "upload_runtime", None)
    if not isinstance(runtime, UploadRuntime):
        raise ApiBusinessError(
            APIErrorCode.SERVICE_NOT_INITIALIZED,
            500,
            "上传服务未初始化",
        )
    return runtime


def _get_session(runtime: UploadRuntime, session_id: str) -> UploadSession:
    """取当前可服务会话；不存在或正在整树清理均按既有 404 语义返回。"""
    session = runtime.sessions.get(session_id)
    if session is None or session.cleanup_in_progress:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NOT_FOUND,
            404,
            "上传会话不存在",
        )
    return session


def _ensure_current_session(
    runtime: UploadRuntime,
    session_id: str,
    expected: UploadSession,
) -> None:
    """拿会话锁后重验条目仍是同一对象；清理抢先完成时保持 404 语义。"""
    if _get_session(runtime, session_id) is not expected:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NOT_FOUND,
            404,
            "上传会话不存在",
        )


def _child_key(prefix: str, relative_path: str) -> str:
    """在已校验 prefix 下拼文件 key，并规范化相对路径中的 ``.``。"""
    area, prefix_path = validate_key_syntax(prefix)
    return make_key(area, prefix_path, *PurePosixPath(relative_path).parts)


def _canonical_dir(path: str | Path) -> str:
    """规范化目录引用，折叠 ``.``、相对路径和已存在的符号链接别名。"""
    try:
        resolved = Path(path).resolve(strict=False)
        return os.path.normcase(str(resolved))
    except (OSError, RuntimeError):
        # 损坏软链环等异常路径仍给出稳定的词法形式；调用方据此至少能保护
        # 完全相同的历史脏值，且不会因一条坏引用中断整轮清理。
        return os.path.normcase(
            os.path.abspath(os.path.normpath(os.fspath(path))),
        )


@asynccontextmanager
async def reserve_upload_reference(
    runtime: UploadRuntime,
    image_dir: str,
) -> AsyncIterator[None]:
    """任务认领上传目录时持有会话锁，关闭 TTL 引用检查的 TOCTOU 窗口。

    非上传目录直接透传。若清理已先拿锁并摘除会话，拿锁后的身份重验返回 404；
    若任务创建先拿锁，TaskManager 会在释放锁前写入内存任务，清理方随后二次收集
    引用即可看到该任务。
    """
    canonical = _canonical_dir(image_dir)
    matched = next(
        (
            (sid, session)
            for sid, session in runtime.sessions.items()
            if _canonical_dir(session.upload_dir) == canonical
        ),
        None,
    )
    if matched is None:
        yield
        return

    sid, session = matched
    async with session.lock:
        _ensure_current_session(runtime, sid, session)
        yield


def _secure_filename(name: str) -> str:
    """安全化文件名：只保留字母数字和常见字符。"""
    # 移除路径分隔符和危险字符
    cleaned = name.replace("/", "_").replace("\\", "_").replace("\x00", "")
    # 只保留基本可打印字符
    result = "".join(c for c in cleaned if c.isalnum() or c in (".", "-", "_", " "))
    return result.strip() or "unnamed"


def _validate_extension(filename: str) -> str | None:
    """校验文件扩展名，返回小写扩展名或 None。"""
    suffix = Path(filename).suffix.lower()
    if suffix in _ALLOWED_EXTENSIONS:
        return suffix
    return None


@upload_router.post("/uploads", response_model=UploadSessionResponse)
async def create_upload_session(request: Request) -> UploadSessionResponse:
    """创建上传会话，分配临时目录。"""
    runtime = _get_upload_runtime(request)
    while True:
        token = uuid.uuid4().hex
        session_id = f"upl_{token[:8]}"
        if session_id not in runtime.sessions:
            break
    prefix = make_key(StorageArea.UPLOADS, f"docrestore_upl_{token}")

    async with runtime.storage.local_workspace(prefix) as upload_dir:
        await runtime.storage.absorb(upload_dir, prefix)

    session = UploadSession(
        session_id=session_id,
        prefix=prefix,
        upload_dir=upload_dir,
    )
    runtime.sessions[session_id] = session

    logger.info("创建上传会话: %s → %s", session_id, upload_dir)
    return UploadSessionResponse(
        session_id=session_id,
        max_file_size_mb=_MAX_FILE_SIZE_MB,
        allowed_extensions=sorted(_ALLOWED_EXTENSIONS),
    )


def _secure_relpath(raw_path: str) -> str | None:
    """安全化相对路径：校验无路径穿越，返回清洗后的相对路径。

    返回 None 表示路径不合法（包含 .. 或绝对路径）。
    """
    # 统一分隔符
    normalized = raw_path.replace("\\", "/")

    # 拒绝绝对路径和路径穿越
    if normalized.startswith("/") or ".." in normalized.split("/"):
        return None

    # 对每段路径做安全化
    parts = normalized.split("/")
    safe_parts = [_secure_filename(p) for p in parts if p]
    if not safe_parts:
        return None

    return "/".join(safe_parts)


def _resolve_upload_relpath(
    filename: str,
    paths: list[str] | None,
    idx: int,
) -> str:
    """确定文件相对路径：优先使用 paths 中的安全相对路径。"""
    rel_path: str | None = None
    if paths is not None and idx < len(paths) and paths[idx]:
        rel_path = _secure_relpath(paths[idx])

    if rel_path is None:
        rel_path = _secure_filename(filename)
    return rel_path


def _dedupe_relpath(rel_path: str, used: set[str]) -> str:
    """同名冲突消解：``rel_path`` 已被占用时给文件名追加 ``_1``/``_2``… 后缀。

    修复 #21：上传同名文件时原实现让两个文件解析到同一 target，第二份 ``open('wb')``
    直接截断覆盖第一份，却仍对两份各报 uploaded、各建一条记录（两条 relative_path
    相同）——静默丢用户内容并谎报成功；随后删其一会 unlink 共享物理文件，另一条记录
    预览 404。镜像服务器 stage 路径的 ``_allocate_link_name``（routes.py，项目自身
    既有防覆盖标准）。仅对末段文件名加后缀，保留目录前缀（``paths`` 保留子目录结构
    的场景）。附带修复加重变体：消解后各文件 target 互不相同，超限第二份的 unlink
    只删自己的 target，不再连带删掉第一份已成功文件。
    """
    if rel_path not in used:
        return rel_path
    prefix, sep, base = rel_path.rpartition("/")
    stem, ext = Path(base).stem, Path(base).suffix
    idx = 1
    while True:
        candidate = f"{prefix}{sep}{stem}_{idx}{ext}"
        if candidate not in used:
            return candidate
        idx += 1


def _build_upload_file_item(
    session_id: str,
    record: UploadedFileRecord,
) -> UploadFileItem:
    """将上传文件记录转换为响应模型。"""
    return UploadFileItem(
        session_id=session_id,
        file_id=record.file_id,
        filename=record.filename,
        relative_path=record.relative_path,
        size_bytes=record.size_bytes,
        created_at=record.created_at.isoformat(),
    )


async def _save_uploaded_file(
    file: UploadFile,
    target: Path,
    key: str,
    storage: UploadStorage,
    filename: str,
    *,
    max_bytes: int,
) -> int | None:
    """流式写入上传文件（上限 max_bytes，按扩展名分流）。返回字节数，失败 None。"""
    try:
        size = 0
        too_large = False
        async with aiofiles.open(target, "wb") as f:
            while True:
                chunk = await file.read(64 * 1024)  # 64KB chunks
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    too_large = True
                    break
                await f.write(chunk)
    except asyncio.CancelledError as cancel_exc:
        cleanup_operation = asyncio.create_task(
            _discard_upload_target(target, key, storage),
            name=f"discard-upload-{target.name}",
        )
        await _wait_for_task_after_cancellation(cleanup_operation)
        if not cleanup_operation.cancelled():
            try:
                cleanup_operation.result()
            except Exception:  # noqa: BLE001
                logger.warning(
                    "上传取消后清理半文件失败: %s",
                    filename,
                    exc_info=True,
                )
        raise cancel_exc
    except Exception:
        logger.exception("上传文件失败: %s", filename)
        try:
            await _discard_upload_target(target, key, storage)
        except Exception:
            logger.exception("上传失败后清理半文件失败: %s", filename)
            raise
        return None
    if too_large:
        await _discard_upload_target(target, key, storage)
        return None
    return size


async def _discard_upload_target(
    target: Path,
    key: str,
    storage: UploadStorage,
) -> None:
    """同时清理 Storage 对象与尚未 absorb 的工作区半文件。"""
    storage_error: Exception | None = None
    try:
        await storage.delete(key)
    except Exception as exc:  # noqa: BLE001
        storage_error = exc
    try:
        target.unlink(missing_ok=True)
    except Exception:
        if storage_error is None:
            raise
        logger.warning(
            "清理上传工作区文件失败，Storage 删除异常仍作为主错误传播: %s",
            target.name,
            exc_info=True,
        )
    if storage_error is not None:
        raise storage_error


async def _rollback_uncommitted_uploads(
    storage: UploadStorage,
    targets: list[tuple[Path, str]],
) -> None:
    """尽力删除本请求已写成功、但尚未提交元数据的全部文件。"""
    first_error: Exception | None = None
    for target, key in reversed(targets):
        try:
            await _discard_upload_target(target, key, storage)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "回滚未提交上传文件失败: %s",
                target.name,
                exc_info=True,
            )
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error


@asynccontextmanager
async def _uncommitted_upload_batch(
    storage: UploadStorage,
) -> AsyncIterator[list[tuple[Path, str]]]:
    """把一次请求写成功的文件组成事务；异常/取消时整批回滚。"""
    targets: list[tuple[Path, str]] = []
    try:
        yield targets
    except asyncio.CancelledError:
        rollback_operation = asyncio.create_task(
            _rollback_uncommitted_uploads(storage, targets),
            name="rollback-upload-batch",
        )
        await _wait_for_task_after_cancellation(rollback_operation)
        if not rollback_operation.cancelled():
            try:
                rollback_operation.result()
            except Exception:  # noqa: BLE001
                logger.warning(
                    "上传取消后的批次回滚未完全成功",
                    exc_info=True,
                )
        raise
    except Exception:
        try:
            await _rollback_uncommitted_uploads(storage, targets)
        except Exception:
            logger.warning(
                "上传失败后的批次回滚未完全成功",
                exc_info=True,
            )
        raise


def _input_kind(ext: str) -> str:
    """扩展名 → 输入类型。"""
    if ext == _PDF_EXTENSION:
        return _PDF_KIND
    if ext == _PPTX_EXTENSION:
        return _PPTX_KIND
    return _IMAGE_KIND


def _session_input_kind(session: UploadSession) -> str | None:
    """会话已确立的输入类型（首个已上传文件决定；空会话返回 None）。

    会话内图片 / PDF / PPTX 三者互斥，故取任一已上传文件的扩展名即可判定。
    """
    for record in session.files.values():
        return _input_kind(Path(record.filename).suffix.lower())
    return None


@upload_router.post(
    "/uploads/{session_id}/files",
    response_model=UploadFilesResponse,
)
async def upload_files(
    session_id: str,
    request: Request,
    files: list[UploadFile],
    paths: list[str] | None = Form(default=None),  # noqa: B008
) -> UploadFilesResponse:
    """上传文件到指定会话目录。

    可选 paths 字段：与 files 一一对应的相对路径（含子目录），
    用于保留目录结构。不传则所有文件平铺到会话根目录。
    """
    runtime = _get_upload_runtime(request)
    session = _get_session(runtime, session_id)

    # 标记进行中 + 刷新最近活动：清理循环据此跳过本会话、并按活动时间而非
    # created_at 判定过期，杜绝 rmtree 与写盘并发 / 慢速上传超 1h 被误删（#26）。
    session.active_uploads += 1
    session.last_activity = datetime.now()
    try:
        # 会话级串行锁（#30 U4）：input_kind 判定 + 写文件 + files 登记必须原子，
        # 防两个并发请求对同一空会话确立不同类型 / 串档。跨会话各自持锁互不阻塞。
        async with session.lock:
            _ensure_current_session(runtime, session_id, session)
            if session.completed:
                raise ApiBusinessError(
                    APIErrorCode.UPLOAD_SESSION_COMPLETED,
                    400,
                    "会话已完成，不可继续上传",
                )
            uploaded: list[str] = []
            failed: list[str] = []
            pending_records: list[UploadedFileRecord] = []
            # 图片 / PDF / PPTX 三类互斥：首个文件确立会话类型，后续异类进 failed
            session_kind = _session_input_kind(session)
            # 已占用的 relative_path 集合（跨请求已保存 + 批内已写成功），供 #21
            # 同名冲突消解。上传循环串行，成功一份即登记，下一份据此避让。
            used_relpaths: set[str] = {
                record.relative_path for record in session.files.values()
            }

            async with (
                _uncommitted_upload_batch(runtime.storage) as batch_targets,
                runtime.storage.local_workspace(
                    session.prefix,
                ) as upload_dir,
            ):
                for idx, file in enumerate(files):
                    filename = file.filename or "unnamed"

                    # 校验扩展名
                    ext = _validate_extension(filename)
                    if ext is None:
                        failed.append(filename)
                        continue

                    kind = _input_kind(ext)
                    if session_kind is None:
                        session_kind = kind
                    elif kind != session_kind:
                        # 混合输入拒绝（全图片 xor 全 PDF/PPTX）
                        failed.append(filename)
                        continue

                    max_bytes = (
                        (_MAX_FILE_SIZE_MB if kind == _IMAGE_KIND else _MAX_DOC_SIZE_MB)
                        * 1024
                        * 1024
                    )
                    relative_path = _resolve_upload_relpath(
                        filename,
                        paths,
                        idx,
                    )
                    # #21 同名冲突消解：避免第二个同名文件截断覆盖第一个却仍谎报成功
                    relative_path = _dedupe_relpath(
                        relative_path,
                        used_relpaths,
                    )
                    target = upload_dir / relative_path
                    target.parent.mkdir(  # noqa: ASYNC240
                        parents=True,
                        exist_ok=True,
                    )
                    key = _child_key(session.prefix, relative_path)

                    result = await _save_uploaded_file(
                        file,
                        target,
                        key,
                        runtime.storage,
                        filename,
                        max_bytes=max_bytes,
                    )
                    if result is None:
                        failed.append(filename)
                        continue

                    # 批内先暂存；absorb 成功后再提交内存元数据，避免响应失败却留下
                    # 一条指向未入库对象的会话记录。
                    batch_targets.append((target, key))
                    used_relpaths.add(relative_path)
                    relative = str(target.relative_to(upload_dir))
                    file_id = f"upf_{uuid.uuid4().hex[:12]}"
                    pending_records.append(
                        UploadedFileRecord(
                            file_id=file_id,
                            filename=target.name,
                            relative_path=relative_path,
                            size_bytes=result,
                        )
                    )
                    uploaded.append(relative)

                await runtime.storage.absorb(upload_dir, session.prefix)

            for record in pending_records:
                session.files[record.file_id] = record
                session.file_count += 1
                session.total_bytes += record.size_bytes

            session.last_activity = datetime.now()
            return UploadFilesResponse(
                session_id=session_id,
                uploaded=uploaded,
                total_uploaded=session.file_count,
                failed=failed,
            )
    finally:
        # 无论正常 / 异常退出都要减计数，避免泄漏使会话永不被清理。
        session.active_uploads -= 1


@upload_router.get(
    "/uploads/{session_id}/files",
    response_model=UploadSessionFilesResponse,
)
async def list_upload_session_files(
    session_id: str,
    request: Request,
) -> UploadSessionFilesResponse:
    """列出上传会话中的文件，用于上传后预览。"""
    runtime = _get_upload_runtime(request)
    session = _get_session(runtime, session_id)

    items = [
        _build_upload_file_item(session_id, record)
        for record in sorted(
            session.files.values(),
            key=lambda record: record.relative_path,
        )
    ]
    return UploadSessionFilesResponse(session_id=session_id, files=items)


@upload_router.get(
    "/uploads/{session_id}/files/{file_id}",
)
@upload_router.head(
    "/uploads/{session_id}/files/{file_id}",
    include_in_schema=False,
)
async def get_upload_session_file(
    session_id: str,
    file_id: str,
    request: Request,
) -> FileResponse:
    """提供上传会话中的单个图片文件，用于上传后预览。"""
    runtime = _get_upload_runtime(request)
    session = _get_session(runtime, session_id)

    record = session.files.get(file_id)
    if record is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_FILE_NOT_FOUND,
            404,
            "上传文件不存在",
        )

    target: Path | None = None
    try:
        key = _child_key(session.prefix, record.relative_path)
        target = runtime.storage.path_for_key(key)
        exists = await runtime.storage.exists(key)
    except StorageKeyInvalidError:
        exists = False
    if not exists or target is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_FILE_NOT_FOUND,
            404,
            "上传文件不存在",
        )

    return FileResponse(path=target)


@upload_router.delete(
    "/uploads/{session_id}/files/{file_id}",
    response_model=UploadSessionFileDeleteResponse,
)
async def delete_upload_session_file(
    session_id: str,
    file_id: str,
    request: Request,
) -> UploadSessionFileDeleteResponse:
    """删除上传会话中的单个文件。"""
    runtime = _get_upload_runtime(request)
    session = _get_session(runtime, session_id)

    async with session.lock:
        _ensure_current_session(runtime, session_id, session)
        if session.completed:
            raise ApiBusinessError(
                APIErrorCode.UPLOAD_SESSION_COMPLETED,
                400,
                "会话已完成，不可删除文件",
            )

        record = session.files.get(file_id)
        if record is None:
            raise ApiBusinessError(
                APIErrorCode.UPLOAD_FILE_NOT_FOUND,
                404,
                "上传文件不存在",
            )

        key = _child_key(session.prefix, record.relative_path)
        await runtime.storage.delete(key)

        session.files.pop(file_id, None)
        session.file_count = len(session.files)
        session.total_bytes = sum(
            item.size_bytes for item in session.files.values()
        )

        return UploadSessionFileDeleteResponse(
            session_id=session_id,
            file_id=file_id,
            remaining_count=session.file_count,
        )


@upload_router.post(
    "/uploads/{session_id}/complete",
    response_model=UploadCompleteResponse,
)
async def complete_upload(
    session_id: str,
    request: Request,
) -> UploadCompleteResponse:
    """完成上传会话，返回可用于创建任务的 image_dir。"""
    runtime = _get_upload_runtime(request)
    session = _get_session(runtime, session_id)

    async with session.lock:
        _ensure_current_session(runtime, session_id, session)
        if session.completed:
            raise ApiBusinessError(
                APIErrorCode.UPLOAD_SESSION_COMPLETED,
                400,
                "会话已完成",
            )

        if session.file_count == 0:
            raise ApiBusinessError(
                APIErrorCode.UPLOAD_SESSION_NO_FILES,
                400,
                "会话中无文件",
            )

        session.completed = True
        # 刷新活动时间：complete 后用户常停留在参数配置页，过期计时从 complete 起算，
        # 而非从会话创建起算，避免配置期间会话被清（#26）。
        session.last_activity = datetime.now()
        logger.info(
            "上传完成: %s, %d 个文件, %d 字节",
            session_id,
            session.file_count,
            session.total_bytes,
        )

        return UploadCompleteResponse(
            session_id=session_id,
            image_dir=str(session.upload_dir),
            file_count=session.file_count,
            total_size_bytes=session.total_bytes,
        )


def _is_expired(session: UploadSession, now: datetime) -> bool:
    """会话当前是否满足 TTL 清理条件。"""
    return (
        not session.cleanup_in_progress
        and session.active_uploads == 0
        and (now - session.last_activity).total_seconds() > _SESSION_TTL_SECONDS
    )


async def _collect_referenced_dirs(
    provider: ReferencedDirsProvider | None,
) -> set[str] | None:
    """取引用目录；provider 失败返回 None，调用方据此保守跳过整轮。"""
    if provider is None:
        return set()
    try:
        return {_canonical_dir(path) for path in await provider()}
    except Exception:
        logger.exception(
            "收集活跃任务的 upload_dir 失败，按保守策略跳过本轮清理",
        )
        return None


async def _wait_for_task_after_cancellation(
    operation: asyncio.Task[_T],
) -> None:
    """忽略重复外层取消，直到已启动的必要收尾真正终止。"""
    while not operation.done():
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            continue
        except Exception:  # noqa: BLE001
            break


def _finish_cancelled_delete(
    runtime: UploadRuntime,
    sid: str,
    session: UploadSession,
    delete_operation: asyncio.Task[int],
    failure_message: str,
) -> None:
    """取消路径收敛会话状态；删除失败保留条目供后续重试。"""
    if delete_operation.cancelled():
        session.cleanup_in_progress = False
        return
    try:
        delete_operation.result()
    except Exception:  # noqa: BLE001
        session.cleanup_in_progress = False
        logger.warning(failure_message, sid, exc_info=True)
        return
    if runtime.sessions.get(sid) is session:
        runtime.sessions.pop(sid, None)


async def _delete_session_prefix(
    runtime: UploadRuntime,
    sid: str,
    session: UploadSession,
    *,
    failure_message: str,
) -> bool:
    """删会话 prefix；成功才摘记录，失败留存供重试。"""
    session.cleanup_in_progress = True
    delete_operation = asyncio.create_task(
        runtime.storage.delete_prefix(session.prefix),
        name=f"delete-upload-{sid}",
    )
    try:
        await asyncio.shield(delete_operation)
    except asyncio.CancelledError as cancel_exc:
        # LocalFS delete_prefix 内部是 to_thread(rmtree)：取消外层 await 不会
        # 停止物理删除。必须等真实删除结束后再释放会话锁/marker，避免 shutdown
        # 或下一轮 TTL 并发发起第二次整树删除。
        await _wait_for_task_after_cancellation(delete_operation)
        _finish_cancelled_delete(
            runtime,
            sid,
            session,
            delete_operation,
            failure_message,
        )
        raise cancel_exc
    except Exception:
        session.cleanup_in_progress = False
        logger.exception(failure_message, sid)
        return False
    if runtime.sessions.get(sid) is session:
        runtime.sessions.pop(sid, None)
    return True


async def cleanup_expired_sessions(  # noqa: C901
    runtime: UploadRuntime,
    referenced_dirs_provider: ReferencedDirsProvider | None = None,
) -> None:
    """清理超时的上传会话（后台定期调用）。

    `referenced_dirs_provider` 若提供，会先查一份"仍被任务引用的 upload_dir"
    集合；命中的 session 即便 TTL 到期也不删，防止前端预览原图时被清理拖死
    （历史 bug：task.image_dir 复用 upload_dir，1h 后 upload 被清 → 原图 404
    → 前端烂图占位）。provider=None 时退回纯 TTL 清理（便于测试）。
    """
    now = datetime.now()
    # 过期判定：按最近活动时间（上传/完成刷新）而非 created_at，且跳过进行中的
    # 上传会话（active_uploads>0）——分批/慢速上传超 1h 或正在写盘时不会被误删（#26）。
    expired = [sid for sid, s in runtime.sessions.items() if _is_expired(s, now)]
    if not expired:
        return

    referenced = await _collect_referenced_dirs(referenced_dirs_provider)
    if referenced is None:
        return

    skipped: list[str] = []
    for sid in expired:
        session = runtime.sessions.get(sid)
        if session is None:
            continue
        if _canonical_dir(session.upload_dir) in referenced:
            # 仍被任务引用（running / 或历史终态任务尚未 delete）
            skipped.append(sid)
            continue
        # 与 upload_files 共用会话锁，并在拿锁后重新检查活跃/过期状态：
        # snapshot 与真正删除之间若新请求已开始，不能把它的工作区整棵删掉。
        async with session.lock:
            if runtime.sessions.get(sid) is not session:
                continue
            if not _is_expired(session, datetime.now()):
                continue
            # 首轮引用快照与真正拿到 session.lock 之间，POST /tasks 可能刚认领
            # 该 upload_dir。任务创建也持同一会话锁；此处锁内二次收集，才能让
            # “先认领者胜出”，避免拿旧快照删除刚成为任务输入的 prefix。
            latest_referenced = await _collect_referenced_dirs(
                referenced_dirs_provider,
            )
            if latest_referenced is None:
                return
            if _canonical_dir(session.upload_dir) in latest_referenced:
                skipped.append(sid)
                continue
            deleted = await _delete_session_prefix(
                runtime,
                sid,
                session,
                failure_message="清理过期上传会话失败，保留待重试: %s",
            )
            if not deleted:
                continue
            logger.info("清理过期上传会话: %s", sid)

    if skipped:
        logger.debug(
            "跳过清理（仍被任务引用）: %d 个 session",
            len(skipped),
        )


async def start_cleanup_task(
    runtime: UploadRuntime,
    referenced_dirs_provider: ReferencedDirsProvider | None = None,
) -> asyncio.Task[None]:
    """启动后台清理任务。"""

    async def _loop() -> None:
        while True:
            await asyncio.sleep(_CLEANUP_INTERVAL_SECONDS)
            await cleanup_expired_sessions(
                runtime,
                referenced_dirs_provider,
            )

    return asyncio.create_task(_loop())


async def cleanup_all_sessions(
    runtime: UploadRuntime,
    referenced: set[str] | None = None,
) -> None:
    """清理所有上传会话（app shutdown 时调用）。

    `referenced` 提供时跳过仍被任务引用的 upload_dir，避免把已持久化任务的源图
    在重启时 rmtree 擦掉（resume / retry / 源图预览依赖它，与 TTL 清理同策略）。
    None 时清全部（旧行为，便于测试）。
    """
    ref = {_canonical_dir(path) for path in (referenced or set())}
    for sid, session in list(runtime.sessions.items()):
        async with session.lock:
            if runtime.sessions.get(sid) is not session:
                continue
            if _canonical_dir(session.upload_dir) in ref:
                continue
            # shutdown 不能因一个残留目录中断后续资源释放；失败记录留在 runtime，
            # 既不谎报成功，也允许调用方在仍持有 runtime 时再次重试。
            await _delete_session_prefix(
                runtime,
                sid,
                session,
                failure_message="shutdown 清理上传会话失败，保留待重试: %s",
            )
