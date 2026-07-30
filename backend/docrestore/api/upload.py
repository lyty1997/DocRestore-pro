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
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import aiofiles
from fastapi import APIRouter, Form, UploadFile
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

#: 收集"仍被某个 task 引用的 upload_dir"的回调类型。cleanup 会跳过这些
#: 目录，避免把正在被预览/浏览的任务原图误删。None 表示无约束（退化为
#: 旧行为：只按 TTL 清理）。
ReferencedDirsProvider = Callable[[], Awaitable[set[str]]]

logger = logging.getLogger(__name__)

upload_router = APIRouter()

# 允许的扩展名：图片 + PDF + PPTX。一批上传三类输入互斥（闸见 upload_files）。
_IMAGE_EXTENSIONS = frozenset({
    ".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif",
})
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
    completed: bool = False
    files: dict[str, UploadedFileRecord] = field(default_factory=dict)
    #: 会话级串行锁（#30 U4）：input_kind 判定在无锁下于请求开头读一次，两个并发
    #: 请求对同一空会话可各自确立不同类型（图片 vs PDF/PPTX 混入同一目录）。持此锁
    #: 串行化「读 session_kind → 写文件 → 登记 files」的临界区，消解竞态。
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# 内存管理（不持久化）
_sessions: dict[str, UploadSession] = {}


def _secure_filename(name: str) -> str:
    """安全化文件名：只保留字母数字和常见字符。"""
    # 移除路径分隔符和危险字符
    cleaned = name.replace("/", "_").replace("\\", "_").replace("\x00", "")
    # 只保留基本可打印字符
    result = "".join(
        c for c in cleaned
        if c.isalnum() or c in (".", "-", "_", " ")
    )
    return result.strip() or "unnamed"


def _validate_extension(filename: str) -> str | None:
    """校验文件扩展名，返回小写扩展名或 None。"""
    suffix = Path(filename).suffix.lower()
    if suffix in _ALLOWED_EXTENSIONS:
        return suffix
    return None


@upload_router.post("/uploads", response_model=UploadSessionResponse)
async def create_upload_session() -> UploadSessionResponse:
    """创建上传会话，分配临时目录。"""
    session_id = f"upl_{uuid.uuid4().hex[:8]}"
    upload_dir = Path(tempfile.mkdtemp(prefix="docrestore_upl_"))

    session = UploadSession(
        session_id=session_id,
        upload_dir=upload_dir,
    )
    _sessions[session_id] = session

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


def _resolve_upload_target(
    session: UploadSession,
    filename: str,
    paths: list[str] | None,
    idx: int,
) -> tuple[Path, str]:
    """确定文件的保存路径：优先使用 paths 中的相对路径。"""
    rel_path: str | None = None
    if paths is not None and idx < len(paths) and paths[idx]:
        rel_path = _secure_relpath(paths[idx])

    if rel_path is None:
        rel_path = _secure_filename(filename)
    return session.upload_dir / rel_path, rel_path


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


def _cleanup_empty_parents(root: Path, path: Path) -> None:
    """删除文件后清理 root 之下的空目录。"""
    current = path.parent
    while current != root and current.is_relative_to(root):
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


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
    file: UploadFile, target: Path, filename: str, *, max_bytes: int,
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

        if too_large:
            target.unlink(missing_ok=True)  # noqa: ASYNC240
            return None
        return size
    except Exception:
        logger.exception("上传文件失败: %s", filename)
        target.unlink(missing_ok=True)  # noqa: ASYNC240
        return None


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
    files: list[UploadFile],
    paths: list[str] | None = Form(default=None),  # noqa: B008
) -> UploadFilesResponse:
    """上传文件到指定会话目录。

    可选 paths 字段：与 files 一一对应的相对路径（含子目录），
    用于保留目录结构。不传则所有文件平铺到会话根目录。
    """
    session = _sessions.get(session_id)
    if session is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NOT_FOUND, 404, "上传会话不存在",
        )

    if session.completed:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_COMPLETED, 400,
            "会话已完成，不可继续上传",
        )

    # 标记进行中 + 刷新最近活动：清理循环据此跳过本会话、并按活动时间而非
    # created_at 判定过期，杜绝 rmtree 与写盘并发 / 慢速上传超 1h 被误删（#26）。
    session.active_uploads += 1
    session.last_activity = datetime.now()
    try:
        # 会话级串行锁（#30 U4）：input_kind 判定 + 写文件 + files 登记必须原子，
        # 防两个并发请求对同一空会话确立不同类型 / 串档。跨会话各自持锁互不阻塞。
        async with session.lock:
            uploaded: list[str] = []
            failed: list[str] = []
            # 图片 / PDF / PPTX 三类互斥：首个文件确立会话类型，后续异类进 failed
            session_kind = _session_input_kind(session)
            # 已占用的 relative_path 集合（跨请求已保存 + 批内已写成功），供 #21
            # 同名冲突消解。上传循环串行，成功一份即登记，下一份据此避让。
            used_relpaths: set[str] = {
                record.relative_path for record in session.files.values()
            }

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
                    failed.append(filename)  # 混合输入拒绝（全图片 xor 全 PDF）
                    continue

                max_bytes = (
                    _MAX_FILE_SIZE_MB
                    if kind == _IMAGE_KIND
                    else _MAX_DOC_SIZE_MB
                ) * 1024 * 1024
                _resolved, relative_path = _resolve_upload_target(
                    session, filename, paths, idx,
                )
                # #21 同名冲突消解：避免第二个同名文件截断覆盖第一个却仍谎报成功
                relative_path = _dedupe_relpath(relative_path, used_relpaths)
                target = session.upload_dir / relative_path
                target.parent.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240

                result = await _save_uploaded_file(
                    file, target, filename, max_bytes=max_bytes,
                )
                if result is None:
                    failed.append(filename)
                else:
                    # 登记已占用名，供批内后续同名文件避让（循环串行，成功即生效）
                    used_relpaths.add(relative_path)
                    session.file_count += 1
                    session.total_bytes += result
                    relative = str(target.relative_to(session.upload_dir))
                    file_id = f"upf_{uuid.uuid4().hex[:12]}"
                    session.files[file_id] = UploadedFileRecord(
                        file_id=file_id,
                        filename=target.name,
                        relative_path=relative_path,
                        size_bytes=result,
                    )
                    uploaded.append(relative)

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
async def list_upload_session_files(session_id: str) -> UploadSessionFilesResponse:
    """列出上传会话中的文件，用于上传后预览。"""
    session = _sessions.get(session_id)
    if session is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NOT_FOUND, 404, "上传会话不存在",
        )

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
async def get_upload_session_file(session_id: str, file_id: str) -> FileResponse:
    """提供上传会话中的单个图片文件，用于上传后预览。"""
    session = _sessions.get(session_id)
    if session is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NOT_FOUND, 404, "上传会话不存在",
        )

    record = session.files.get(file_id)
    if record is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_FILE_NOT_FOUND, 404, "上传文件不存在",
        )

    target = (session.upload_dir / record.relative_path).resolve()
    if not target.is_relative_to(session.upload_dir.resolve()) or not target.is_file():
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_FILE_NOT_FOUND, 404, "上传文件不存在",
        )

    return FileResponse(path=target)


@upload_router.delete(
    "/uploads/{session_id}/files/{file_id}",
    response_model=UploadSessionFileDeleteResponse,
)
async def delete_upload_session_file(
    session_id: str,
    file_id: str,
) -> UploadSessionFileDeleteResponse:
    """删除上传会话中的单个文件。"""
    session = _sessions.get(session_id)
    if session is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NOT_FOUND, 404, "上传会话不存在",
        )

    if session.completed:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_COMPLETED, 400,
            "会话已完成，不可删除文件",
        )

    record = session.files.get(file_id)
    if record is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_FILE_NOT_FOUND, 404, "上传文件不存在",
        )

    target = session.upload_dir / record.relative_path
    target.unlink(missing_ok=True)  # noqa: ASYNC240
    _cleanup_empty_parents(session.upload_dir, target)

    session.files.pop(file_id, None)
    session.file_count = len(session.files)
    session.total_bytes = sum(item.size_bytes for item in session.files.values())

    return UploadSessionFileDeleteResponse(
        session_id=session_id,
        file_id=file_id,
        remaining_count=session.file_count,
    )


@upload_router.post(
    "/uploads/{session_id}/complete",
    response_model=UploadCompleteResponse,
)
async def complete_upload(session_id: str) -> UploadCompleteResponse:
    """完成上传会话，返回可用于创建任务的 image_dir。"""
    session = _sessions.get(session_id)
    if session is None:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NOT_FOUND, 404, "上传会话不存在",
        )

    if session.completed:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_COMPLETED, 400, "会话已完成",
        )

    if session.file_count == 0:
        raise ApiBusinessError(
            APIErrorCode.UPLOAD_SESSION_NO_FILES, 400, "会话中无文件",
        )

    session.completed = True
    # 刷新活动时间：complete 后用户常停留在参数配置页，过期计时从 complete 起算，
    # 而非从会话创建起算，避免配置期间会话被清（#26）。
    session.last_activity = datetime.now()
    logger.info(
        "上传完成: %s, %d 个文件, %d 字节",
        session_id, session.file_count, session.total_bytes,
    )

    return UploadCompleteResponse(
        session_id=session_id,
        image_dir=str(session.upload_dir),
        file_count=session.file_count,
        total_size_bytes=session.total_bytes,
    )


async def cleanup_expired_sessions(
    referenced_dirs_provider: ReferencedDirsProvider | None = None,
) -> None:
    """清理超时的上传会话（后台定期调用）。

    `referenced_dirs_provider` 若提供，会先查一份"仍被任务引用的 upload_dir"
    集合；命中的 session 即便 TTL 到期也不删，防止前端预览原图时被清理拖死
    （历史 bug：task.image_dir 复用 upload_dir，1h 后 upload 被清 → 原图 404
    → 前端烂图占位）。provider=None 时退回纯 TTL 清理（便于测试）。
    """
    import shutil

    now = datetime.now()
    # 过期判定：按最近活动时间（上传/完成刷新）而非 created_at，且跳过进行中的
    # 上传会话（active_uploads>0）——分批/慢速上传超 1h 或正在写盘时不会被误删（#26）。
    expired = [
        sid for sid, s in _sessions.items()
        if s.active_uploads == 0
        and (now - s.last_activity).total_seconds() > _SESSION_TTL_SECONDS
    ]
    if not expired:
        return

    referenced: set[str] = set()
    if referenced_dirs_provider is not None:
        try:
            referenced = await referenced_dirs_provider()
        except Exception:
            logger.exception(
                "收集活跃任务的 upload_dir 失败，按保守策略跳过本轮清理"
            )
            return

    skipped: list[str] = []
    for sid in expired:
        session = _sessions.get(sid)
        if session is None:
            continue
        if str(session.upload_dir) in referenced:
            # 仍被任务引用（running / 或历史终态任务尚未 delete）
            skipped.append(sid)
            continue
        _sessions.pop(sid, None)
        shutil.rmtree(session.upload_dir, ignore_errors=True)
        logger.info("清理过期上传会话: %s", sid)

    if skipped:
        logger.debug(
            "跳过清理（仍被任务引用）: %d 个 session", len(skipped),
        )


async def start_cleanup_task(
    referenced_dirs_provider: ReferencedDirsProvider | None = None,
) -> asyncio.Task[None]:
    """启动后台清理任务。"""
    async def _loop() -> None:
        while True:
            await asyncio.sleep(_CLEANUP_INTERVAL_SECONDS)
            await cleanup_expired_sessions(referenced_dirs_provider)

    return asyncio.create_task(_loop())


def cleanup_all_sessions(referenced: set[str] | None = None) -> None:
    """清理所有上传会话（app shutdown 时调用）。

    `referenced` 提供时跳过仍被任务引用的 upload_dir，避免把已持久化任务的源图
    在重启时 rmtree 擦掉（resume / retry / 源图预览依赖它，与 TTL 清理同策略）。
    None 时清全部（旧行为，便于测试）。
    """
    import shutil

    ref = referenced or set()
    for session in _sessions.values():
        if str(session.upload_dir) in ref:
            continue
        shutil.rmtree(session.upload_dir, ignore_errors=True)
    _sessions.clear()
