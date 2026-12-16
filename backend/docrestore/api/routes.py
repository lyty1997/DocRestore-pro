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
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""REST/WS 路由定义"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import ipaddress
import json
import logging
import zipfile
from collections.abc import AsyncIterator, Collection, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.websockets import WebSocketDisconnect

from docrestore.api.errors import APIErrorCode, ApiBusinessError
from docrestore.api.upload import (
    _get_upload_runtime,
    reserve_upload_reference,
)
from docrestore.api.url_guard import validate_outbound_api_base

from docrestore.api.auth import (
    current_token_source,
    device_token_path,
    is_auth_required,
    require_auth_ws,
    rotate_device_token,
)

from docrestore.api.schemas import (
    ActionResponse,
    ApiTokenCreateResponse,
    ApiTokenDeleteResponse,
    AuthInfoResponse,
    BrowseDirsResponse,
    CodeDiagnosticResponse,
    CodeFileLayoutPayload,
    CodeLayoutPayload,
    CodeLineBoxPayload,
    CreateTaskRequest,
    CropBox,
    CropDetectItem,
    CropDetectRequest,
    CropDetectResponse,
    CropFigureRequest,
    CropFigureResponse,
    CropQuad,
    CustomSensitiveWord,
    DiagnoseCodeFileRequest,
    DirEntry,
    GPUInfoResponse,
    GPUListResponse,
    LayoutBlockPayload,
    LayoutPagePayload,
    LayoutPayload,
    NERSetupStatusResponse,
    NERStatusResponse,
    OCRStatusResponse,
    PIIConfigRequest,
    OCRWarmupRequest,
    ProgressResponse,
    SourceFilePayload,
    SourceImagesResponse,
    StageServerSourceRequest,
    StageServerSourceResponse,
    TaskCleanupRequest,
    TaskCleanupResponse,
    TaskListItem,
    TaskListResponse,
    TaskResponse,
    TaskResultResponse,
    WarningPayload,
    TaskResultsResponse,
    UpdateCodeFileRequest,
    UpdateMarkdownRequest,
    UpdateMarkdownResponse,
)
from docrestore.ocr.gpu_detect import list_gpus, pick_best_gpu
from docrestore.ocr.router import _parse_model
from docrestore.models import PipelineResult, TaskProgress
from docrestore.source_formats import PHOTO_SUFFIXES as _IMAGE_EXTS
from docrestore.source_formats import is_page_filename
from docrestore.source_links import STAGE_PREFIX, register_links
from docrestore.pipeline.config import (
    CodeRestoreConfig,
    CustomWord,
    LLMConfig,
    OCRConfig,
    PdfRenderConfig,
    PIIConfig,
    PowerPointRestoreConfig,
)
from docrestore.output.exporters import (
    SUPPORTED_FORMATS,
    ExportFailed,
    ExportToolUnavailable,
    JsonExportNotAvailable,
    build_document_json,
    export_cache_path,
    export_content_hash,
    export_to_cache,
    get_exporter,
)
from docrestore.output.exporters.json_exporter import Detail
from docrestore.output.code_layout_sidecar import (
    CodeLayout,
    load_code_layout,
    matches_layout,
    matches_source,
)
from docrestore.output.code_renderer import CODE_MODE_MARKER_FILENAME
from docrestore.output.code_renderer import code_file_path as _validate_code_file_path
from docrestore.output.doc_meta_sidecar import with_entity_check_notice
from docrestore.output.markdown_refs import registered_page_names
from docrestore.output.renderer import ImageManifestError, published_images
from docrestore.output.geometry_reference import (
    GeometryReferenceLookup,
    any_processed_geometry_reference,
    geometry_references_are_authoritative,
    load_geometry_reference,
)
from docrestore.pipeline.task_manager import (
    OutputDirectoryBusyError, OutputOwnershipUnavailable,
)
from docrestore.pipeline.quality_report import (
    DOCUMENT_NOT_READY,
    PRIVATE_OUTPUT_CONFLICT,
    document_delivery_ready,
    protect_incomplete_code_report,
    quality_report_allows_private_reuse,
    report_has_issue,
    validate_private_output_tree,
)
from docrestore.privacy.ner import probe_availability
from docrestore.privacy.sanitization import stable_failure_summary
from docrestore.processing.content_crop import (
    DegenerateQuadError,
    crop_quad_to_images,
    crop_region_to_images,
    list_crop_images,
)
from docrestore.storage.base import (
    StorageArea,
    StorageKeyInvalidError,
    StorageKeyNotFoundError,
    validate_key_syntax,
)
from docrestore.utils.async_lifecycle import finish_before_cancel

if TYPE_CHECKING:
    from docrestore.ocr.engine_manager import EngineManager
    from docrestore.pipeline.render.pdf import PreviewPages
    from docrestore.pipeline.task_manager import Task, TaskManager
    from docrestore.privacy.ner_install import NERSetupManager

logger = logging.getLogger(__name__)

router = APIRouter()
ws_router = APIRouter()  # WebSocket 路由（不挂 HTTP 认证，WS 用 require_auth_ws）
health_router = APIRouter()  # 存活探针（不挂鉴权，供启动脚本/外部监控探测）


@health_router.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """无鉴权存活探针。

    职责仅是证明 uvicorn 已绑定且 lifespan 已进入服务阶段；production OCR
    仍可能处于后台 warmup，不能把本端点当 readiness。它**不返回任何内部状态 /
    版本**，避免信息泄露。启动脚本 liveness 探测可打此端点：
    避免反复打鉴权端点刷 401 噪声，并被 fail-closed 401 误判成「后端未响应」。
    """
    return {"status": "ok"}


def _is_loopback_client(request: Request) -> bool:
    """请求是否来自本机回环（127.0.0.0/8 / ::1，含 IPv4-mapped）。

    ``request.client`` 缺失或地址不可解析 → 保守判为**非**本机（不暴露路径）。
    """
    client = request.client
    if client is None:
        return False
    try:
        host = ipaddress.ip_address(client.host)
    except ValueError:
        return False
    mapped = getattr(host, "ipv4_mapped", None)
    if mapped is not None:  # ::ffff:127.0.0.1 → 归一成 IPv4 再判回环
        host = mapped
    return host.is_loopback


def _visible_device_token_file(request: Request) -> str | None:
    """按回环门控返回 device token 文件路径；绝不读取 token 值。"""
    source = current_token_source()
    if source == "device_file" and _is_loopback_client(request):
        return str(device_token_path())
    return None


@health_router.get("/auth/info", include_in_schema=False)
async def auth_info(request: Request) -> AuthInfoResponse:
    """无鉴权：返回是否需要 API Token 及 token 来源（**绝不返回 token 值**）。

    前端拿到 token 前需先读它，故挂在免鉴权 health_router 上。用途：
    - ``auth_required=False``（insecure）→ 前端不提示设 token，避免误报；
    - 需要 token 时按 ``token_source`` 给「在部署机器上如何获取 token」的指引
      （device_file → cat 配置文件；env → 向部署者索取/查环境变量）。

    ``token_file``：device token 文件的**真实路径**（遵循 XDG / 平台约定），
    供前端显示精确 ``cat <path>``，取代硬编码默认路径（XDG 或非 Linux 会指错）。
    该路径含部署机 OS 用户名/目录布局，属内部信息，故**仅当来源确为 device_file
    且请求来自本机回环**才回传（本机操作者才需 cat 该文件）；远程/LAN 客户端拿
    ``None``，token 由部署者带外下发、不应看到路径。``unknown`` 来源（注入式，
    token 非取自该文件）一律不回传。**只暴露路径、绝不含 token 值**。
    """
    source = current_token_source()
    return AuthInfoResponse(
        auth_required=is_auth_required(),
        token_source=source,
        token_file=_visible_device_token_file(request),
    )


@router.post("/auth/token")
async def create_api_token(request: Request) -> ApiTokenCreateResponse:
    """轮换默认 device token，并只在本次响应返回新 token 明文。"""
    token = rotate_device_token()
    return ApiTokenCreateResponse(
        token=token,
        token_source=current_token_source(),
        token_file=_visible_device_token_file(request),
    )


@router.delete("/auth/token")
async def delete_api_token(request: Request) -> ApiTokenDeleteResponse:
    """撤销当前默认 device token：轮换但不返回新 token 明文。"""
    rotate_device_token()
    return ApiTokenDeleteResponse(
        token_source=current_token_source(),
        token_file=_visible_device_token_file(request),
    )


# 由 app.py 在 lifespan 中注入
_task_manager: TaskManager | None = None


def set_task_manager(manager: TaskManager | None) -> None:
    """注入 TaskManager 实例。

    测试中允许传入 None 以清理全局状态。
    """
    global _task_manager  # noqa: PLW0603
    _task_manager = manager


def _get_manager() -> TaskManager:
    """获取 TaskManager，未初始化时报 500"""
    if _task_manager is None:
        raise ApiBusinessError(
            APIErrorCode.SERVICE_NOT_INITIALIZED, 500, "服务未初始化",
        )
    return _task_manager


def _output_prefix(manager: TaskManager, output_dir: str | Path) -> str | None:
    """把任务绝对输出目录映射为 ``outputs/...`` prefix。

    P0 的 SQLite 仍保存绝对路径，因此这里显式使用 LocalFS 过渡桥；路径不在受管根
    时返回 ``None``，由各端点按其既有 400/404 契约映射，不能全局改写错误码。
    """
    try:
        return manager.storage.key_for_path(
            StorageArea.OUTPUTS,
            Path(output_dir),
        )
    except (OSError, RuntimeError, StorageKeyInvalidError):
        return None


def _storage_key(prefix: str, *relative_parts: str) -> str:
    """在已校验 prefix 下拼对象 key，并再次执行 Storage 词法校验。"""
    key = "/".join((prefix, *relative_parts))
    validate_key_syntax(key)
    return key


def _require_storage_child(
    manager: TaskManager,
    prefix: str,
    key: str,
) -> None:
    """拒绝对象借受管区内 symlink 逃出当前任务 prefix。"""
    validate_key_syntax(prefix)
    validate_key_syntax(key)
    if not key.startswith(f"{prefix}/"):
        raise StorageKeyInvalidError("对象 key 不在当前任务 prefix 内")
    prefix_path = manager.storage.path_for_key(prefix)
    child_path = manager.storage.path_for_key(key)
    if child_path == prefix_path or not child_path.is_relative_to(prefix_path):
        raise StorageKeyInvalidError("对象解析后不在当前任务 prefix 内")


def _relative_path_from_key(prefix: str, key: str) -> Path | None:
    """把 prefix 下的 key 还原为短工作区相对路径；越界返回 ``None``。"""
    marker = f"{prefix}/"
    if not key.startswith(marker):
        return None
    relative = PurePosixPath(key.removeprefix(marker))
    if (
        relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
        or "." in relative.parts
    ):
        return None
    return Path(*relative.parts)


async def _require_nonempty_output_prefix(
    manager: TaskManager,
    output_dir: str,
    error_code: APIErrorCode,
    message: str,
) -> str:
    """为只读工作区确认 prefix 已有对象，避免 GET 因 mkdir 改变状态。"""
    prefix = _output_prefix(manager, output_dir)
    if prefix is None or not await manager.storage.list_keys(prefix):
        raise ApiBusinessError(error_code, 404, message)
    return prefix


async def _require_output_sidecar(
    manager: TaskManager,
    output_dir: str,
    doc_dir: str,
    filenames: tuple[str, ...],
    error_code: APIErrorCode,
    message: str,
) -> str:
    """确认至少一个 sidecar 是当前任务 prefix 内的真实对象。"""
    prefix = _output_prefix(manager, output_dir)
    safe_doc_dir = _validate_doc_dir(doc_dir)
    if prefix is None or safe_doc_dir is None:
        raise ApiBusinessError(error_code, 404, message)
    for filename in filenames:
        relative = (
            f"{safe_doc_dir}/{filename}" if safe_doc_dir else filename
        )
        key = _storage_key(prefix, relative)
        try:
            _require_storage_child(manager, prefix, key)
        except StorageKeyInvalidError:
            continue
        if await manager.storage.exists(key):
            return prefix
    raise ApiBusinessError(error_code, 404, message)


def _to_custom_words(
    raw: list[CustomSensitiveWord] | list[str],
) -> list[CustomWord]:
    """将 API 层敏感词列表（字符串或对象）转换为 CustomWord dataclass。

    兼容旧式纯字符串列表与新的 {word, code?} 对象列表；code 空串和 None 等价。
    """
    result: list[CustomWord] = []
    for item in raw:
        if isinstance(item, str):
            if item:
                result.append(CustomWord(word=item))
        else:
            word = item.word
            if word:
                result.append(
                    CustomWord(word=word, code=item.code or ""),
                )
    return result




def _document_asset(
    asset_path: str, doc_dirs: list[str],
) -> tuple[str, PurePosixPath] | None:
    """从已登记的文档定位资源，返回所属文档和文档内路径。"""
    path = PurePosixPath(asset_path)
    if path.is_absolute() or ".." in path.parts:
        return None
    for directory in sorted(doc_dirs, key=len, reverse=True):
        if path.is_relative_to(directory):
            rel = path.relative_to(directory)
            if rel == PurePosixPath("document.md") or (
                len(rel.parts) >= 2 and rel.parts[0] == "images"
            ):
                return directory, rel
    return None


@contextmanager
def _download_markdown(source: Path, *, incomplete: bool) -> Iterator[Path]:
    """旧任务仅在导出时补可见说明，保留原稿和相对图片目录。"""
    if incomplete:
        original = source.read_bytes().decode()
        delivered = with_entity_check_notice(original, incomplete=True)
        if delivered != original:
            with NamedTemporaryFile(
                dir=source.parent, prefix=".partial-", suffix=".md",
            ) as f:
                f.write(delivered.encode())
                f.flush()
                yield Path(f.name)
            return
    yield source


def _build_result_zip_bytes(
    output_dir: Path,
    doc_dirs: list[str],
    *,
    export_formats: list[str] | None = None,
    incomplete_dirs: Collection[str] = (),
    code_dirs: Collection[str] = (),
    page_keys_by_dir: Mapping[str, set[str] | None] | None = None,
    private: bool = False,
) -> bytes:
    """打包任务结果为 zip 字节。

    单文档（doc_dirs 为空或只有空字符串）：document.md + images/
    多文档：{doc_dir}/document.md + {doc_dir}/images/ × N

    ``export_formats``（Epic D）：额外按需把每个 doc_dir 的 ``document.md`` 导出成
    docx/pdf 等格式（产物名 ``document.{ext}``）一并写入 zip；为空则零行为变化。
    本函数为阻塞调用（含导出子进程/IO），由下载路由用 ``asyncio.to_thread`` 包裹。
    """
    formats = [fmt for fmt in export_formats or [] if fmt != "json"]
    include_json = "json" in (export_formats or [])
    output_root = output_dir.resolve(strict=False)
    buf = io.BytesIO()
    documents = doc_dirs or [""]
    skipped = 0
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for index, d in enumerate(documents):
            doc_dir = output_dir / d
            incomplete = d in incomplete_dirs
            # ZipFile 写入后无法撤回单个条目，先核对本册依赖的交付记录。
            try:
                published = published_images(doc_dir, output_root)
                data = _zip_json(
                    doc_dir, output_root, incomplete=incomplete,
                    page_keys=page_keys_by_dir.get(d) if page_keys_by_dir else None,
                ) if include_json else None
            except (OSError, UnicodeError, ImageManifestError):
                logger.warning("ZIP 跳过交付记录不可读的分册，打包序号 %d", index)
                skipped += 1
                continue
            _add_doc_to_zip(
                zf, doc_dir, d, output_root, published=published, incomplete=incomplete,
                code_mode=d in code_dirs, private=private,
            )
            if data is not None:
                zf.writestr((PurePosixPath(d) / "document.json").as_posix(), data)
            _add_exports_to_zip(
                zf, doc_dir, d, formats, output_root, incomplete=incomplete,
            )

    if skipped == len(documents):
        raise _pending_delivery()
    return buf.getvalue()


def _parse_export_formats(raw: str | None) -> list[str]:
    """解析 ``?formats=docx,pdf``：fail-closed 白名单 + 保序去重。

    空 / None → ``[]``（退化为纯 markdown zip，零行为变化）。
    含未知 / 未启用格式 → ``ApiBusinessError(EXPORT_FORMAT_UNSUPPORTED, 400)``。
    """
    if not raw:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for part in raw.split(","):
        fmt = part.strip().lower()
        if not fmt or fmt in seen:
            continue
        if fmt not in SUPPORTED_FORMATS:
            raise ApiBusinessError(
                APIErrorCode.EXPORT_FORMAT_UNSUPPORTED,
                400,
                f"不支持的导出格式: {fmt}",
                params={"format": fmt, "supported": sorted(SUPPORTED_FORMATS)},
            )
        seen.add(fmt)
        result.append(fmt)
    return result


def _ensure_export_product(doc_md: Path, fmt: str) -> Path:
    """生成（或命中缓存复用）单个 doc_dir 的导出产物，返回产物路径。

    缓存键覆盖正文和当前格式依赖的插图与版面，命中即复用。
    依赖缺失 → 503；导出失败 → 500（均 fail-closed，携带 i18n params）。
    """
    exporter = get_exporter(fmt)
    if exporter is None:  # 已由 _parse_export_formats 白名单挡过；防御性兜底
        raise ApiBusinessError(
            APIErrorCode.EXPORT_FORMAT_UNSUPPORTED, 400,
            f"不支持的导出格式: {fmt}", params={"format": fmt},
        )

    doc_dir = doc_md.parent
    content_hash = export_content_hash(doc_md, fmt)
    cache = export_cache_path(doc_dir, exporter.suffix, content_hash)
    if cache.is_file():
        return cache

    try:
        exporter.ensure_available()
        # 临时文件 + os.replace 原子落位，避免并发下载读到半成品（详见 export_to_cache）
        export_to_cache(exporter, doc_md, doc_dir / "images", cache)
    except ExportToolUnavailable as exc:
        raise ApiBusinessError(
            APIErrorCode.EXPORT_TOOL_UNAVAILABLE, 503,
            f"导出依赖不可用: {exc.tool}",
            params={"tool": exc.tool, "format": fmt},
        ) from exc
    except ExportFailed as exc:
        raise ApiBusinessError(
            APIErrorCode.EXPORT_FAILED, 500,
            f"导出失败: {fmt}",
            params={"tool": exc.tool, "format": fmt},
        ) from exc
    return cache


def _zip_json(
    doc_dir: Path, output_root: Path, *, incomplete: bool, page_keys: set[str] | None,
) -> str | None:
    """按本轮页标、版面及裁图生成 JSON。代码分册只跳过此格式。"""
    doc_md = doc_dir / "document.md"
    if not _zip_safe_file(doc_md, output_root):
        return None
    try:
        payload = build_document_json(
            doc_md, doc_dir / "images", incomplete=incomplete, page_keys=page_keys,
        )
    except JsonExportNotAvailable:
        logger.info("该分册不产出结构化 JSON，已跳过此格式")
        return None
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _add_exports_to_zip(
    zf: zipfile.ZipFile,
    doc_dir: Path,
    prefix: str,
    formats: list[str],
    output_root: Path,
    *, incomplete: bool,
) -> None:
    """把选定格式的二进制导出产物以 ``document.{ext}`` 写入 ZIP。"""
    doc_md = doc_dir / "document.md"
    if not formats or not _zip_safe_file(doc_md, output_root):
        return
    for fmt in formats:
        with _download_markdown(doc_md, incomplete=incomplete) as source:
            product = _ensure_export_product(source, fmt)
        suffix = product.suffix.lstrip(".")
        if not _zip_safe_file(product, output_root):
            continue
        arcname = (
            f"{prefix}/document.{suffix}" if prefix else f"document.{suffix}"
        )
        zf.write(product, arcname=arcname)


def _add_code_to_zip(
    zf: zipfile.ZipFile, directory: Path, prefix: str, output_root: Path,
) -> None:
    """只打包本次索引声明的文件，避免把复用目录内的其他源码一并交付。"""
    index = directory / "files-index.json"
    if not _zip_safe_file(index, output_root):
        return
    raw = index.read_bytes()
    entries = _parse_code_index(raw)
    base = prefix + "/" if prefix else ""
    zf.writestr(base + index.name, raw)
    for entry in entries:
        name = str(entry["path"])
        path = directory / "files" / name
        if _zip_safe_file(path, output_root) and path.resolve() == path.absolute():
            zf.write(path, arcname=base + "files/" + name)


def _add_doc_to_zip(
    zf: zipfile.ZipFile,
    doc_dir: Path,
    prefix: str,
    output_root: Path,
    *, published: frozenset[str] | None, incomplete: bool,
    code_mode: bool, private: bool,
) -> None:
    """将单个文档目录写入 zip：
    - 文档模式：``document.md`` + ``images/``
    - 代码模式叠加：索引和所列源码
    """
    doc_path = doc_dir / "document.md"
    if _zip_safe_file(doc_path, output_root):
        arcname = f"{prefix}/document.md" if prefix else "document.md"
        if incomplete:
            zf.writestr(arcname, with_entity_check_notice(
                doc_path.read_bytes().decode("utf-8"), incomplete=True,
            ))
        else:
            zf.write(doc_path, arcname=arcname)

    if published is not None:
        for image in sorted(published):
            if _zip_safe_file(doc_dir / image, output_root):
                arcname = f"{prefix}/{image}" if prefix else image
                zf.write(doc_dir / image, arcname=arcname)
    else:
        _add_subtree_to_zip(zf, doc_dir, "images", prefix, output_root)

    if code_mode and not incomplete:
        _add_code_to_zip(zf, doc_dir, prefix, output_root)
    report = doc_dir / ".quality_report.json"
    if _zip_safe_file(report, output_root):
        arcname = f"{prefix}/{report.name}" if prefix else report.name
        if not _zip_protected_code_report(
            zf, report, arcname, incomplete=incomplete, code_mode=code_mode,
            private=private,
        ):
            zf.write(report, arcname=arcname)


def _zip_protected_code_report(
    zf: zipfile.ZipFile, path: Path, arcname: str, *,
    incomplete: bool, code_mode: bool, private: bool,
) -> bool:
    """旧代码部分稿的报告在读取时按本轮契约保护。"""
    marker = (path.parent / CODE_MODE_MARKER_FILENAME).is_file()
    if not (incomplete or code_mode or private):
        return False
    report = _decode_quality_report(path.read_bytes())
    is_code = code_mode or marker or report_has_issue(report, "code.", prefix=True)
    unchecked = incomplete or report_has_issue(
        report, "privacy.entity_check_incomplete",
    )
    if not (is_code and unchecked):
        return False
    protected = protect_incomplete_code_report(report)
    zf.writestr(arcname, json.dumps(protected, ensure_ascii=False, indent=2))
    return True


def _zip_safe_file(path: Path, output_root: Path) -> bool:
    """仅允许真实普通文件入包；拒绝 symlink 与解析后越出任务工作区。"""
    if path.is_symlink():
        return False
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    return resolved.is_file() and resolved.is_relative_to(output_root)


def _add_subtree_to_zip(
    zf: zipfile.ZipFile,
    doc_dir: Path,
    subdir: str,
    prefix: str,
    output_root: Path,
) -> None:
    """把 ``doc_dir/subdir/`` 整树写入 zip（保持相对路径）。不存在则跳过。"""
    sub_root = doc_dir / subdir
    if sub_root.is_symlink():
        return
    try:
        resolved_root = sub_root.resolve(strict=True)
    except (OSError, RuntimeError):
        return
    if (
        not resolved_root.is_dir()
        or not resolved_root.is_relative_to(output_root)
    ):
        return
    for p in sorted(sub_root.rglob("*")):
        if not _zip_safe_file(p, output_root):
            continue
        rel = p.relative_to(doc_dir).as_posix()
        arcname = f"{prefix}/{rel}" if prefix else rel
        zf.write(p, arcname=arcname)


def _build_task_response(task_id: str) -> TaskResponse:
    """构建 TaskResponse（复用逻辑）。"""
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    progress = None
    if task.progress is not None:
        progress = ProgressResponse.model_validate(
            dataclasses.asdict(task.progress),
        )

    # 任务级 LLM 精修开关 + 处理模式，供前端进度区调整「LLM 精修」轨展示。
    # task.llm 为 None 表示用 pipeline 默认配置（默认 enable_refine=True）。
    default_refine = manager.pipeline.config.llm.enable_refine
    enable_refine = (
        task.llm.enable_refine if task.llm is not None else default_refine
    )
    return TaskResponse(
        task_id=task.task_id,
        status=task.status.value,
        progress=progress,
        error=task.error,
        enable_refine=enable_refine,
        mode=_resolve_task_mode(task),
    )


def _resolve_task_mode(task: Task) -> str:
    """从任务配置推导处理模式（doc/code/ppt）。

    代码模式与 PPT 模式在创建时互斥，故按 code → ppt → doc 顺序判定即可。
    """
    if task.code is not None and task.code.enable:
        return "code"
    if task.ppt is not None and task.ppt.enable:
        return "ppt"
    return "doc"


async def _ws_next_progress(
    websocket: WebSocket,
    q: asyncio.Queue[TaskProgress],
) -> TaskProgress | None:
    """并发等「下一条进度」与「客户端事件」，供 ws_task_progress 复用（#30 U3）。

    - 队列先到 → 返回进度对象。
    - 客户端主动发帧（非断连）→ 返回 None，调用方 ``continue``。
    - 原始 ASGI 断连帧转换为 ``WebSocketDisconnect``，优先于同轮进度。
    - 同时读到普通消息与进度时保留进度，尤其是只发一次的终态。
    """
    receive = asyncio.create_task(websocket.receive())
    progress = asyncio.create_task(q.get())
    try:
        await asyncio.wait({receive, progress}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # 调用方取消时也要回收两边的等待，防止遗留读者取走后续进度。
        receive.cancel()
        progress.cancel()
        # 此时连接也可能被取消。保留外层取消原因，避免再次打断接收端收尾。
        await finish_before_cancel(asyncio.gather(
            receive, progress, return_exceptions=True,
        ))

    if not receive.cancelled():
        event = receive.result()
        if event["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(event["code"], event.get("reason"))
    return None if progress.cancelled() else progress.result()


def _log_ws_unsubscribe_failure(
    manager: TaskManager,
    task_id: str,
    exc: Exception,
) -> None:
    """记录 WS 退订失败，production 不输出异常原文或 traceback。"""
    if manager.pipeline.config.ocr.production_runtime:
        logger.warning(
            "WS 退订进度失败（task=%s）: %s",
            task_id,
            stable_failure_summary("TASK_WS_UNSUBSCRIBE_FAILED", exc),
        )
    else:
        logger.warning(
            "WS 退订进度失败（task=%s）", task_id, exc_info=True,
        )


@ws_router.websocket("/tasks/{task_id}/progress")
async def ws_task_progress(
    task_id: str,
    websocket: WebSocket,
    _auth: None = Depends(require_auth_ws),
) -> None:
    """WebSocket：实时推送任务进度（AGE-12）。"""
    await websocket.accept()

    try:
        manager = _get_manager()
    except HTTPException:
        await websocket.close(code=1011)
        return

    task = manager.get_task(task_id)
    if task is None:
        await websocket.close(code=1008)
        return

    q = await manager.subscribe_progress(task_id)
    if q is None:
        await websocket.close(code=1008)
        return

    try:
        progress: TaskProgress | None = task.progress or TaskProgress(
            stage="ocr",
            message="等待开始",
            message_key="progress.waiting",
        )
        last: TaskProgress | None = None
        while True:
            # 跳过订阅时已作为首帧发出的快照。内容相同的新事件仍正常推送。
            if progress is not None and progress is not last:
                await websocket.send_json(dataclasses.asdict(progress))
                last = progress
                # 发送过程中任务可能刚结束，须等对应的终结帧也发完才能关闭。
                if not progress.subtask and progress.stage in ("completed", "failed"):
                    await websocket.close()
                    return
            progress = await _ws_next_progress(websocket, q)
    except WebSocketDisconnect:
        return
    finally:
        # 退订失败不能静默吞（项目红线：禁止 suppress(Exception) 静默）。降到
        # warning 让失败可见，同时不因退订异常污染正常的连接收尾（#30 U8）。
        try:
            await manager.unsubscribe_progress(task_id, q)
        except Exception as exc:
            _log_ws_unsubscribe_failure(manager, task_id, exc)


@router.get("/tasks", response_model=TaskListResponse)
async def list_tasks(
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> TaskListResponse:
    """分页查询任务列表"""
    manager = _get_manager()

    # 限制 page_size 范围
    page_size = max(1, min(page_size, _PAGE_SIZE_MAX))
    page = max(1, page)

    result = await manager.list_tasks(
        status=status, page=page, page_size=page_size,
    )
    return TaskListResponse(
        tasks=[
            TaskListItem.model_validate(dataclasses.asdict(t))
            for t in result.tasks
        ],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
    )


@router.post("/crop/detect", response_model=CropDetectResponse)
async def detect_crop_boxes(req: CropDetectRequest) -> CropDetectResponse:
    """列出手动裁剪需要的原图和尺寸；保留旧客户端的响应字段。"""
    image_dir = Path(req.image_dir)
    if not await asyncio.to_thread(image_dir.is_dir):
        raise ApiBusinessError(
            APIErrorCode.IMAGE_NOT_FOUND, 404, "图片目录不存在",
        )
    raw = await asyncio.to_thread(list_crop_images, image_dir)
    return CropDetectResponse(
        images=[
            CropDetectItem(name=name, width=w, height=h) for name, w, h in raw
        ],
    )


def _safe_relative_file_path(name: str) -> Path | None:
    """把文件名解析为安全相对路径；绝对路径和 ``..`` 路径段返回 None。"""
    if not name:
        return None
    relative = Path(name)
    if relative.anchor or ".." in relative.parts:
        return None
    return relative


def _resolve_lexical_file(
    root_dir: str | Path,
    name: str,
    allowed_suffixes: frozenset[str],
) -> Path | None:
    """解析根目录下可读取文件，仅允许最终文件自身为 symlink。

    根目录先解析为真实路径，候选文件则保留词法路径完成边界检查：这样服务端
    stage 目录中指向外部源文件的最终级 symlink 可以读取。普通子目录允许存在，
    但从根目录到候选文件父目录之间的任何 symlink 都会被拒绝，避免借软链目录
    逃逸。最终目标还必须是白名单后缀普通文件，防止用
    ``alias.jpg -> secret.env`` 绕过白名单。校验通过后返回当时解析出的真实目标，
    避免 FileResponse 打开前替换 stage 叶子软链而改变响应对象。
    """
    relative = _safe_relative_file_path(name)
    if relative is None:
        return None

    try:
        root = Path(root_dir).resolve(strict=True)
        if not root.is_dir():
            return None
        candidate = root / relative
        if not candidate.is_relative_to(root):
            return None

        current = root
        for part in relative.parts[:-1]:
            current /= part
            resolved_current = current.resolve(strict=True)
            if resolved_current != current or not resolved_current.is_dir():
                return None

        candidate_suffix = candidate.suffix.lower()
        if candidate_suffix not in allowed_suffixes:
            return None
        resolved_candidate = candidate.resolve(strict=True)
        if (
            not resolved_candidate.is_file()
            or resolved_candidate.suffix.lower() not in allowed_suffixes
        ):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved_candidate


def _resolve_crop_image(image_dir: str, name: str) -> Path | None:
    """解析 image_dir + 相对名为安全路径；越界 / 非文件 / 非图片后缀返回 None。

    后缀白名单校验与姊妹端点 ``_crop_figure_sync`` 对齐（#50）：仅有路径穿越防护
    不够——攻击者可借本端点读 image_dir 内任意类型文件（误放的 .env/.key/源码）。
    """
    return _resolve_lexical_file(image_dir, name, _IMAGE_EXTS)


@router.get("/crop/image")
async def get_crop_image(image_dir: str, name: str) -> FileResponse:
    """从 image_dir 按相对名取一张图（供前端裁剪预览显示）。带路径穿越防护。"""
    target = await asyncio.to_thread(_resolve_crop_image, image_dir, name)
    if target is None:
        raise ApiBusinessError(
            APIErrorCode.IMAGE_NOT_FOUND, 404, "源文件不存在",
        )
    return FileResponse(target)


def _validate_doc_dir(doc_dir: str | None) -> str | None:
    """校验多文档子目录：返回安全相对路径（空串=根 output_dir）；非法返回 None。"""
    if not doc_dir:
        return ""
    if (
        "\\" in doc_dir
        or any(ord(char) < 32 or ord(char) == 127 for char in doc_dir)
    ):
        return None
    p = PurePosixPath(doc_dir)
    if p.is_absolute() or ".." in p.parts or "." in p.parts:
        return None
    return doc_dir


def _task_source(
    root: Path, filename: str, suffixes: frozenset[str], current: PreviewPages | None,
) -> Path | bytes | None:
    """预览和手动裁图共用输入版本，派生图直接使用核验过的字节。"""
    from docrestore.pipeline.render.pdf import hidden_render_image, preview_digest

    target = _resolve_lexical_file(root, filename, suffixes)
    if target is None:
        return None
    path = root / filename
    expected = preview_digest(path, current)
    if expected is None:
        return None if hidden_render_image(path, current, {}) else target
    if path.is_symlink():
        return None
    try:
        data = target.read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == expected else None


def _crop_figure_sync(
    src_root: Path,
    filename: str,
    out_images: Path,
    box: CropBox | None,
    quad: CropQuad | None,
    current: PreviewPages | None,
) -> str:
    """解析源图（词法包含 + 跟随 symlink）并按 quad/box 裁剪，供线程池调用。

    quad 优先（四角透视校正），否则 box（矩形裁剪）。源图不存在 / 越界 →
    ``FileNotFoundError``；裁剪层的异常（``ValueError`` / ``DegenerateQuadError``
    / ``OSError``）原样上抛由路由分类。两者皆 None 不可达（路由已校验）。
    """
    from docrestore.output.renderer import publish_manual_image

    try:
        published_images(out_images.parent, out_images.parent)
    except (ImageManifestError, OSError, UnicodeError) as exc:
        raise _pending_delivery() from exc
    source = _task_source(src_root, filename, _IMAGE_EXTS, current)
    if source is None:
        raise FileNotFoundError(filename)
    if quad is not None:
        pts = (
            (quad.tl.x, quad.tl.y),
            (quad.tr.x, quad.tr.y),
            (quad.br.x, quad.br.y),
            (quad.bl.x, quad.bl.y),
        )
        name = crop_quad_to_images(source, out_images, pts)
    elif box is not None:
        name = crop_region_to_images(
            source, out_images, (box.x0, box.y0, box.x1, box.y1),
        )
    else:
        raise ValueError("缺少裁剪区域")
    try:
        publish_manual_image(out_images.parent, name)
    except (OSError, ValueError):
        (out_images / name).unlink(missing_ok=True)
        raise
    return name


def _checked_crop_directory(req: CropFigureRequest) -> str:
    if _safe_relative_file_path(req.source_filename) is None:
        raise ApiBusinessError(APIErrorCode.INVALID_FILENAME, 400, "非法文件名")
    doc_rel = _validate_doc_dir(req.doc_dir)
    if doc_rel is None:
        raise ApiBusinessError(APIErrorCode.INVALID_FILENAME, 400, "非法文档目录")
    if req.quad is None and req.box is None:
        raise ApiBusinessError(
            APIErrorCode.INVALID_CROP_REGION, 400, "缺少裁剪区域（box 或 quad）",
        )
    return doc_rel


@router.post(
    "/tasks/{task_id}/crop-figure",
    response_model=CropFigureResponse,
)
async def crop_figure(
    task_id: str,
    req: CropFigureRequest,
) -> CropFigureResponse:
    """编辑模式手动重截插图：从某张源图按框裁一块存进文档 images/，返回引用路径。

    供用户在编辑器里看到被切碎 / 缺失的插图时，自己框选源图重新截一张完整图插入。
    裁剪图落 ``output_dir/{doc_dir}/images/manual_N.jpg``，返回 markdown 相对引用
    ``images/manual_N.jpg``（多文档的 doc_dir 前缀由前端 asset URL 重写时补）。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    filename = req.source_filename
    doc_rel = _checked_crop_directory(req)
    src_root = Path(task.image_dir)
    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.WRITE_FAILED, 500, "裁剪图写盘失败",
        )

    async def crop() -> str:
        async with manager.storage.local_workspace(prefix) as workspace:
            out_images = workspace / doc_rel / "images"
            name = await asyncio.to_thread(
                _crop_figure_sync, src_root, filename, out_images,
                req.box, req.quad, _preview_dirs(task),
            )
            await manager.storage.absorb(workspace, prefix)
            return name

    try:
        directory = Path(task.output_dir) / doc_rel
        async with manager.hold_delivery(task, directory, write=True):
            leaf = _delivery_leaf(manager, prefix, doc_rel)
            registered = any(r.doc_dir == doc_rel and not r.error for r in task.results)
            if leaf is None or not await _published_leaf(
                manager, task, leaf, registered=registered, require_body=True,
            ):
                raise _pending_delivery()
            name = await finish_before_cancel(crop())
    except OutputDirectoryBusyError as exc:
        raise _ownership_conflict(exc) from exc
    except DegenerateQuadError as exc:
        raise ApiBusinessError(
            APIErrorCode.INVALID_CROP_REGION, 400, "四角区域退化，无法矫正",
            params={"reason": str(exc)},
        ) from exc
    except StorageKeyInvalidError as exc:
        raise ApiBusinessError(
            APIErrorCode.WRITE_FAILED, 500, "裁剪图写盘失败",
            params={"reason": str(exc)},
        ) from exc
    except (FileNotFoundError, ValueError) as exc:
        raise ApiBusinessError(
            APIErrorCode.IMAGE_NOT_FOUND, 404, "源图不存在或无法读取",
        ) from exc
    except OSError as exc:
        raise ApiBusinessError(
            APIErrorCode.WRITE_FAILED, 500, "裁剪图写盘失败",
            params={"reason": str(exc)},
        ) from exc

    return CropFigureResponse(asset_path=f"images/{name}")


def _requested_crop_boxes(
    req: CreateTaskRequest,
) -> dict[str, tuple[int, int, int, int]]:
    """请求中的手动裁剪框（剔除被任务排除的图）。

    框走任务级 ``OCRConfig.crop_boxes``：OCR 前由 pipeline 裁到任务输出目录，
    **绝不写用户目录**——旧版"建任务前就地覆盖原图"在只读挂载（NAS）上
    cv2.imwrite 静默失败致框默默丢失，可写时又会毁原图，已废弃。
    """
    if not req.crop_boxes:
        return {}
    excluded = (
        set(req.ocr.exclude_images)
        if req.ocr is not None and req.ocr.exclude_images is not None
        else set()
    )
    return {
        name: (b.x0, b.y0, b.x1, b.y1)
        for name, b in req.crop_boxes.items()
        if name not in excluded
    }


#: OCR 请求级覆盖 allowlist：**只**放行这些业务级安全字段，其余一律拒——
#: 含将来误加进 ``OCRConfigRequest`` 的基础设施字段。基础设施字段＝解释器/
#: worker 脚本（可控即 RCE）+ server host/url/model_path（可控即 SSRF /
#: 任意权重加载），只由服务端配置注入（#32 / #33）。用 allowlist 而非
#: denylist：默认拒绝、对 schema 漂移免疫，无需逐一枚举危险字段。新增安全
#: 字段须同步登记到这里，否则其请求级覆盖被静默丢弃（与 schemas.py 的
#: ``OCRConfigRequest`` 字段保持同步）。
_OCR_SAFE_OVERRIDE_ALLOW = frozenset({
    "model",
    "gpu_id",
    "exclude_images",
    "enable_content_crop",
    "paddle_pipeline",
    "paddle_use_doc_unwarping",
    "paddle_ocr_timeout",
})


def _resolve_ocr_config(
    req: CreateTaskRequest,
    default_ocr: OCRConfig,
) -> OCRConfig | None:
    """合成任务 OCR 配置：请求级覆盖 + 手动裁剪框（任务级生效）。

    手动框随 OCR 配置入 DB 持久化，resume 自动沿用。只有
    ``_OCR_SAFE_OVERRIDE_ALLOW`` 内的业务字段可被请求覆盖；基础设施字段
    （解释器 / worker 脚本 / 推理服务地址）不在 allowlist 内一律丢弃，
    绝不被请求覆盖（#32 / #33）。
    """
    ocr_cfg: OCRConfig | None = None
    if req.ocr is not None:
        override = {
            key: value
            for key, value in req.ocr.model_dump(exclude_none=True).items()
            if key in _OCR_SAFE_OVERRIDE_ALLOW
        }
        if override:
            ocr_cfg = default_ocr.model_copy(update=override)
    crop_boxes = _requested_crop_boxes(req)
    if crop_boxes:
        ocr_cfg = (ocr_cfg or default_ocr).model_copy(
            update={"crop_boxes": crop_boxes},
        )
    return ocr_cfg


def _guard_paddle_doc_unwarping(
    ocr: OCRConfig,
    *,
    code: CodeRestoreConfig | None = None,
    ppt: PowerPointRestoreConfig | None = None,
) -> None:
    """拒绝 UVDoc 与 provider、pipeline 或任务模式不兼容的组合。"""
    if not ocr.paddle_use_doc_unwarping:
        return

    provider, _ = _parse_model(ocr.model)
    context: str | None = None
    detail: str | None = None
    if provider != "paddle-ocr":
        context = "ocr_model"
        detail = f"OCR 模型 {ocr.model}"
    elif code is not None and code.enable:
        context = "code_mode"
        detail = "代码模式"
    elif ppt is not None and ppt.enable:
        context = "ppt_mode"
        detail = "PPT 模式"
    elif ocr.paddle_pipeline == "basic":
        context = "paddle_basic"
        detail = "PaddleOCR basic pipeline"

    if context is None or detail is None:
        return
    raise ApiBusinessError(
        APIErrorCode.OCR_OPTION_UNSUPPORTED,
        400,
        f"{detail} 不支持 paddle_use_doc_unwarping；"
        "该选项仅适用于 PaddleOCR vl/structure 文档模式",
        params={
            "option": "paddle_use_doc_unwarping",
            "context": context,
        },
    )


def _guard_ocr_provider_available(ocr: OCRConfig) -> None:
    """拒绝 production manifest 未声明的 OCR provider。

    开发入口的 ``allowed_providers=None`` 保持既有多引擎行为；独立
    runtime 由 host 把已验证 worker protocol 转成非空 allowlist。
    """
    allowed_providers = ocr.allowed_providers
    if allowed_providers is None:
        return
    provider, _ = _parse_model(ocr.model)
    if provider not in allowed_providers:
        raise ApiBusinessError(
            APIErrorCode.OCR_OPTION_UNSUPPORTED,
            400,
            f"OCR provider {provider} 未包含在当前 runtime 制品中",
            params={"option": "model", "context": "runtime_provider"},
        )
    if (
        ocr.production_runtime
        and provider == "paddle-ocr"
        and ocr.model != f"paddle-ocr/{ocr.paddle_profile_id}"
    ):
        raise ApiBusinessError(
            APIErrorCode.OCR_OPTION_UNSUPPORTED,
            400,
            "OCR 模型未绑定当前 runtime Paddle profile",
            params={"option": "model", "context": "runtime_model"},
        )


_DEVELOPMENT_OCR_PROVIDERS = ("paddle-ocr", "deepseek")


def _available_ocr_providers(ocr: OCRConfig) -> list[str]:
    """返回当前制品可用的 canonical provider，作为 UI 能力事实源。"""
    if ocr.allowed_providers is None:
        return list(_DEVELOPMENT_OCR_PROVIDERS)
    return list(ocr.allowed_providers)


def _resolve_output_dir(
    req: CreateTaskRequest,
    manager: TaskManager,
) -> str | None:
    """归一并校验请求级 ``output_dir``（#34 边界守卫）。

    空串 / 纯空白 → ``None``：交给 ``create_task`` 生成服务端安全默认
    ``{tempdir}/docrestore_{id}``。用户显式指定的必须落在应用 Storage 的 outputs
    根下，越界即抛
    ``ApiBusinessError(OUTPUT_DIR_REJECTED, 400)`` fail-fast 不建任务——否则该目录
    会在任务删除时被 ``rmtree`` 递归删除。这里只做"准入校验"，透传去空白后的原始
    路径串（不改写路径形态，删除 sink 会再二次解析校验兜底 TOCTOU）。
    """
    output_dir = (req.output_dir or "").strip() or None
    if output_dir is None:
        return None
    try:
        manager.storage.key_for_path(
            StorageArea.OUTPUTS,
            Path(output_dir),
        )
    except (OSError, RuntimeError, StorageKeyInvalidError) as exc:
        raise ApiBusinessError(
            APIErrorCode.OUTPUT_DIR_REJECTED, 400,
            f"输出目录被安全策略拒绝：{exc}",
            params={"reason": str(exc)},
        ) from exc
    return output_dir


def _private_output_conflict() -> ApiBusinessError:
    return ApiBusinessError(
        APIErrorCode.OUTPUT_DIR_REJECTED, 409, PRIVATE_OUTPUT_CONFLICT,
        params={"reason": PRIVATE_OUTPUT_CONFLICT},
    )


async def _check_private_output(output_dir: str | None, private: bool) -> None:
    """在分配任务 ID 前拒绝复用原始证据，避免通过新 ID 读取旧任务产物。"""
    if output_dir is None or not private:
        return
    try:
        await asyncio.to_thread(validate_private_output_tree, Path(output_dir))
    except (OSError, ValueError) as exc:
        raise _private_output_conflict() from exc


def _ownership_conflict(exc: OutputDirectoryBusyError) -> ApiBusinessError:
    if isinstance(exc, OutputOwnershipUnavailable):
        return ApiBusinessError(
            APIErrorCode.TASK_ACTION_CONFLICT, 503, "暂时无法核实输出目录归属",
        )
    return ApiBusinessError(
        APIErrorCode.TASK_ACTION_CONFLICT, 409, "输出目录已被复用或正在使用",
    )


@asynccontextmanager
async def _hold_output(
    manager: TaskManager, task: Task, prefix: str, *, quality: bool = False,
) -> AsyncIterator[None]:
    """单次输出读取覆盖归属核验、索引与实际取数。"""
    try:
        root = _output_prefix(manager, task.output_dir)
        if root is None:
            raise OutputDirectoryBusyError(task.output_dir, "复用")
        async with manager.hold_result_batch(
            task, root, {prefix}, quality=quality,
        ) as owned:
            if prefix not in owned:
                raise OutputDirectoryBusyError(task.output_dir, "复用")
            yield
    except OutputDirectoryBusyError as exc:
        raise _ownership_conflict(exc) from exc


def _delivery_leaf(manager: TaskManager, prefix: str, directory: str) -> str | None:
    try:
        document = _storage_key(
            prefix, (PurePosixPath(directory) / "document.md").as_posix(),
        )
        _require_storage_child(manager, prefix, document)
        return _output_prefix(manager, manager.storage.path_for_key(document).parent)
    except StorageKeyInvalidError:
        return None


async def _published_leaf(
    manager: TaskManager, task: Task, leaf: str, *, registered: bool,
    require_body: bool = False,
) -> bool:
    private = (task.pii or manager.pipeline.config.pii).enable
    if private and not registered:
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_NOT_READY, 404, "尚无此文档结果",
        )
    if not registered and (
        task.status.value != "completed" or task.results
        or task.published_reports is not None
    ):
        # 未发布本轮结果的目录可能仍存有上轮文件，失败占位也不能认领。
        return False
    try:
        ready = await finish_before_cancel(asyncio.to_thread(
            document_delivery_ready, manager.storage.path_for_key(leaf),
            private=private, registered=registered,
        ))
        if ready and registered and require_body:
            return await manager.readable_document(leaf)
        return ready
    except StorageKeyInvalidError:
        return False
    except (OSError, ValueError) as exc:
        if private:
            raise _private_output_conflict() from exc
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_NOT_READY, 409, "核验状态不可读",
        ) from exc


@asynccontextmanager
async def _ready_directories(
    manager: TaskManager, task: Task, prefix: str | None, *, write: bool = False,
) -> AsyncIterator[list[str]]:
    if prefix is None:
        yield []
        return
    registered = {r.doc_dir for r in task.results if not r.error}
    leaves = {
        directory: leaf for directory in _result_doc_dirs(manager, prefix, task)
        if (leaf := _delivery_leaf(manager, prefix, directory)) is not None
    }
    try:
        async with manager.hold_result_batch(
            task, prefix, set(leaves.values()), write=write,
        ) as owned:
            yield [
                directory for directory, leaf in leaves.items()
                if leaf in owned and await _published_leaf(
                    manager, task, leaf, registered=directory in registered,
                )
            ]
    except OutputDirectoryBusyError as exc:
        raise _ownership_conflict(exc) from exc


def _pending_delivery() -> ApiBusinessError:
    return ApiBusinessError(
        APIErrorCode.TASK_RESULT_NOT_READY, 409, DOCUMENT_NOT_READY,
    )


def _requested_result_dir(task: Task, request: Request) -> str | None:
    try:
        index = int(request.path_params.get("result_index", 0))
    except ValueError:
        return None
    if not 0 <= index < len(task.results):
        return None
    if task.results[index].error == DOCUMENT_NOT_READY:
        raise _pending_delivery()
    if task.results[index].error:
        return None
    return task.results[index].doc_dir


async def _check_code_geometry(
    manager: TaskManager, task: Task, leaf: str, directory: str,
) -> None:
    """源码与版面共用交付限制；普通版面不能泄出代码部分稿的行框和路径。"""
    if not task.code_available(directory):
        raise ApiBusinessError(APIErrorCode.LAYOUT_NOT_FOUND, 404, "暂无可用版面")
    await _read_code_index(manager, leaf)


async def _check_document_delivery(
    task_id: str, request: Request,
) -> AsyncIterator[None]:
    """按本次读取的分册占用到响应发送结束，覆盖 FileResponse 延迟打开文件。"""
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        yield
        return
    prefix = _output_prefix(manager, task.output_dir)
    asset = request.path_params.get("asset_path")
    geometry = asset is None and request.url.path.endswith(
        ("/layout", "/processed-image"),
    )
    if asset is not None:
        directories = _result_doc_dirs(manager, prefix, task) if prefix else []
        found = _document_asset(asset, directories)
        if found is None:
            raise ApiBusinessError(APIErrorCode.ASSET_NOT_FOUND, 404, "资源不存在")
        directory = found[0]
    elif geometry:
        directory = request.query_params.get("doc_dir", "")
    else:
        result_dir = _requested_result_dir(task, request)
        if result_dir is None:
            yield
            return  # 由原端点返回未完成、越界或失败子文档的状态。
        directory = result_dir
    leaf = (_delivery_leaf(manager, prefix, directory)
            if prefix and _validate_doc_dir(directory) is not None else None)
    if leaf is not None:
        async with _hold_output(manager, task, leaf):
            registered = any(
                r.doc_dir == directory and not r.error for r in task.results
            )
            code_layout = geometry and directory in task.code_directories()
            if await _published_leaf(
                manager, task, leaf, registered=registered,
                require_body=asset is not None or (geometry and not code_layout),
            ):
                if code_layout:
                    await _check_code_geometry(manager, task, leaf, directory)
                yield
                return
    if geometry:
        raise ApiBusinessError(APIErrorCode.LAYOUT_NOT_FOUND, 404, "暂无可用版面")
    raise _pending_delivery()


async def _revalidate_reused_api_base(llm: LLMConfig | None) -> None:
    """resume/retry 复用持久化 ``llm.api_base`` 时重过 SSRF 守卫（#62，关联 #33）。

    ``api_base`` 会持久化（不像 api_key 被排除）；历史失败任务可能存了建于守卫
    之前 / 白名单收紧之前的内网 / 云元数据地址，续跑/重试若不重校验等于绕过 #33。
    DNS 解析阻塞，包进 ``to_thread`` 避免卡事件循环。
    """
    if llm is not None and llm.api_base:
        await asyncio.to_thread(validate_outbound_api_base, llm.api_base)


def _resolve_pii_config(
    pii_req: PIIConfigRequest | None, default_pii: PIIConfig,
) -> PIIConfig | None:
    """合成请求级 PII 覆盖到完整 ``PIIConfig``（None=不覆盖，下游用默认）。

    除 enable / 自定义词外，暴露 ner_backend / 人名 / 机构名脱敏开关（#64）：
    无 spaCy 环境可只做结构化（手机/邮箱/卡号）正则脱敏，把 ner_backend 设
    "none" 或关人名/机构名脱敏即可，避免 _guard_ner_backend 硬 400。
    """
    if pii_req is None:
        return None
    update: dict[str, object] = {}
    if pii_req.enable is not None:
        update["enable"] = pii_req.enable
    if pii_req.reviewed_local_entities is not None:
        update["reviewed_local_entities"] = pii_req.reviewed_local_entities
    if pii_req.custom_sensitive_words is not None:
        update["custom_sensitive_words"] = _to_custom_words(
            pii_req.custom_sensitive_words,
        )
    if pii_req.ner_backend is not None:
        update["ner_backend"] = pii_req.ner_backend
    if pii_req.redact_person_name is not None:
        update["redact_person_name"] = pii_req.redact_person_name
    if pii_req.redact_org_name is not None:
        update["redact_org_name"] = pii_req.redact_org_name
    return default_pii.model_copy(update=update)


def _guard_ner_backend(pii_cfg: PIIConfig) -> None:
    """请求级 fail-fast：开实体脱敏但本地 NER 不可用 → 400（名字不裸送云端）。

    仅当 ``enable`` + (人名|机构名) + ``ner_backend="spacy"`` + spaCy 或配置模型不可用
    时拒绝。响应 ``params.remediable=true`` + ``missing_models``，前端据此弹一键配置
    入口（POST /ner/setup，S3.4b）。``ner_backend="none"`` 或关实体脱敏均放行（知情
    放弃）。探测不加载模型（``find_spec``，廉价）。详见 pii-local-ner.md §5。
    """
    if not pii_cfg.enable:
        return
    if not (pii_cfg.redact_person_name or pii_cfg.redact_org_name):
        return
    if pii_cfg.ner_backend != "spacy":
        return
    spacy_installed, installed, missing = probe_availability(pii_cfg.ner_models)
    if spacy_installed and installed:
        return
    raise ApiBusinessError(
        APIErrorCode.NER_BACKEND_UNAVAILABLE, 400,
        "本地 NER 未就绪：开启了人名/机构名脱敏但 spaCy 或模型未安装。请一键配置"
        "本地 NER 环境，或关闭人名/机构名脱敏 / 将 ner_backend 设为 none。",
        params={
            "remediable": True,
            "spacy_installed": spacy_installed,
            "missing_models": missing,
            "models": list(pii_cfg.ner_models),
        },
    )


def _top_level_input_kinds(image_dir: Path) -> set[str]:
    """根层非图片结构化输入类型：PDF / PPTX。"""
    kinds: set[str] = set()
    for p in image_dir.iterdir():
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext == ".pdf":
            kinds.add("pdf")
        elif ext == ".pptx":
            kinds.add("pptx")
    return kinds


def _has_mixed_input(
    image_dir_str: str, pdf: PdfRenderConfig | None = None, *, private: bool = False,
) -> bool:
    """image_dir 是否混合图片 / PDF / PPTX（三类输入互斥兜底闸）。

    PDF/PPTX 只看根层（上传 / 直传约定），图片递归看，忽略同类派生页。
    不存在的目录返回
    False，交 pipeline 报错。
    """
    from docrestore.pipeline.pipeline import has_foreign_images

    image_dir = Path(image_dir_str)
    if not image_dir.is_dir():
        return False
    kinds = _top_level_input_kinds(image_dir)
    if len(kinds) != 1:
        return len(kinds) > 1
    return has_foreign_images(
        image_dir, "slide" if "pptx" in kinds else "page", pdf,
        verify_legacy_slides=not private,
    )


async def _guard_input_kind(
    source: str, pdf: PdfRenderConfig, *, private: bool,
) -> None:
    if await asyncio.to_thread(_has_mixed_input, source, pdf, private=private):
        raise ApiBusinessError(
            APIErrorCode.MODE_CONFLICT, 400,
            "一批输入要么全是图片、要么全是 PDF、要么全是 PPTX，不可混合",
        )


def _has_selected_photo(source: Path, ocr: OCRConfig) -> bool:
    """按流水线的叶目录、排除清单和 PDF 标记辨别实际待处理的照片。"""
    from docrestore.pipeline.pipeline import (
        find_image_dirs,
        resolve_excluded_paths,
        scan_images,
    )
    from docrestore.pipeline.render import is_pdf_rendered_dir

    if not source.is_dir() or _top_level_input_kinds(source):
        return False
    excluded = resolve_excluded_paths(source, ocr.exclude_images)
    return any(
        image not in excluded
        for leaf in find_image_dirs(source) if not is_pdf_rendered_dir(leaf)
        for image in scan_images(leaf)
    )


async def _guard_task_ocr(
    source: str, ocr: OCRConfig, code: CodeRestoreConfig, ppt: PowerPointRestoreConfig,
) -> None:
    """创建、重试和续跑使用同一组 OCR 配置约束。"""
    from docrestore.pipeline.canvas_ocr import validate_canvas_request

    if code.enable and ppt.enable:
        raise ApiBusinessError(
            APIErrorCode.MODE_CONFLICT, 400,
            "代码模式与 PPT 模式不能同时启用",
        )
    _guard_ocr_provider_available(ocr)
    try:
        validate_canvas_request(ocr)
    except ValueError as exc:
        _guard_paddle_doc_unwarping(ocr, code=code, ppt=ppt)
        if (not code.enable and not ppt.enable
                and await asyncio.to_thread(_has_selected_photo, Path(source), ocr)):
            raise ApiBusinessError(
                APIErrorCode.OCR_OPTION_UNSUPPORTED, 400, str(exc),
                params={"option": "ocr", "context": "document_photo"},
            ) from exc


@router.post("/tasks", response_model=TaskResponse)
async def create_task(
    req: CreateTaskRequest,
    request: Request,
) -> TaskResponse:
    """创建任务，后台执行 Pipeline。

    本路由是 API 增量字段 → 完整 Config 的唯一合成点：对每类 Config
    取 pipeline 的默认值，`model_copy(update=...)` 叠加请求中的非空字段，
    然后把完整 Config 往下游传（TaskManager / DB / Pipeline 不再做合并）。
    """
    logger.info("收到创建任务请求: image_dir=%s", req.image_dir)
    manager = _get_manager()
    runtime = _get_upload_runtime(request)
    async with reserve_upload_reference(runtime, req.image_dir):
        return await _create_task_with_reserved_source(req, manager)


async def _create_task_with_reserved_source(
    req: CreateTaskRequest,
    manager: TaskManager,
) -> TaskResponse:
    """在匹配上传会话的锁内校验输入并登记任务，关闭 TTL 删除竞态。"""

    # 输入互斥兜底（绕过上传层的服务器源 / 直传 image_dir）：图片 / PDF / PPTX
    # 三类不能混合。FS 扫描包 to_thread。
    defaults = manager.pipeline.config
    pii_cfg = _resolve_pii_config(req.pii, defaults.pii)
    await _guard_input_kind(
        req.image_dir, defaults.pdf, private=(pii_cfg or defaults.pii).enable,
    )

    llm_cfg: LLMConfig | None = None
    if req.llm is not None:
        # 请求级 api_base 先过 SSRF 守卫：私网/链路本地/内网/非白名单拒，
        # 环回放行（本地 LLM）。失败 400 fail-fast 不建任务，
        # DNS 解析包进 to_thread（#33）。
        if req.llm.api_base:
            await asyncio.to_thread(
                validate_outbound_api_base, req.llm.api_base,
            )
        llm_cfg = defaults.llm.model_copy(
            update=req.llm.model_dump(exclude_none=True),
        )

    # OCR 覆盖 + 手动裁剪框（任务级，见 _requested_crop_boxes 注释）
    ocr_cfg = _resolve_ocr_config(req, defaults.ocr)

    # 本地 NER fail-fast（S3）：开人名/机构名脱敏但 spaCy/模型未就绪 → 400 不建任务，
    # 避免名字裸送云端或白跑 OCR。校验"有效"配置（请求级覆盖后；ner_* 仍走 defaults）。
    _guard_ner_backend(pii_cfg if pii_cfg is not None else defaults.pii)

    code_cfg: CodeRestoreConfig | None = None
    if req.code is not None:
        code_cfg = defaults.code.model_copy(
            update=req.code.model_dump(exclude_none=True),
        )

    ppt_cfg: PowerPointRestoreConfig | None = None
    if req.ppt is not None:
        ppt_cfg = defaults.ppt.model_copy(
            update=req.ppt.model_dump(exclude_none=True),
        )

    await _guard_task_ocr(
        req.image_dir, ocr_cfg or defaults.ocr, code_cfg or defaults.code,
        ppt_cfg or defaults.ppt,
    )

    # output_dir 边界守卫（#34）：越界 400 不建任务，否则该目录会在任务删除时
    # 被 rmtree（任意目录递归删除）。详见 _resolve_output_dir。
    output_dir = _resolve_output_dir(req, manager)
    await _check_private_output(output_dir, (pii_cfg or defaults.pii).enable)

    try:
        task = manager.create_task(
            image_dir=req.image_dir,
            output_dir=output_dir,
            llm=llm_cfg,
            ocr=ocr_cfg,
            pii=pii_cfg,
            code=code_cfg,
            ppt=ppt_cfg,
        )
    except OutputDirectoryBusyError as exc:
        raise ApiBusinessError(
            APIErrorCode.TASK_ACTION_CONFLICT, 409,
            "输出目录正被其它操作占用，请稍后重试",
        ) from exc
    logger.info("任务已创建: task_id=%s", task.task_id)
    bg = asyncio.create_task(
        manager.run_task(task.task_id),
        name=f"run-task-{task.task_id}",
    )
    try:
        manager.register_running_task(task.task_id, bg)
    except BaseException:
        # register_running_task 抛出（极少见，例如 dict 被外部篡改）时
        # 必须 cancel bg，否则 create_task 启动的协程完全脱管
        bg.cancel()
        raise
    logger.info("后台任务已启动，准备返回响应")
    return TaskResponse(
        task_id=task.task_id,
        status=task.status.value,
    )


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(task_id: str) -> TaskResponse:
    """查询任务状态和进度（含父子任务信息）"""
    return _build_task_response(task_id)


async def _result_item(
    manager: TaskManager, task: Task, result: PipelineResult, *, ready: bool,
) -> TaskResultResponse:
    """单篇与列表共用交付状态。不可读的正文不公开缓存预览、标题或页名。"""
    preview = (
        await manager.result_preview(task, result)
        if ready and not result.error else None
    )
    available = preview is not None or result.error not in ("", DOCUMENT_NOT_READY)
    return TaskResultResponse(
        task_id=task.task_id,
        output_path=str(result.output_path),
        markdown=preview or "",
        doc_title=result.doc_title if available else "",
        doc_dir=result.doc_dir,
        page_names=registered_page_names(
            preview, result.page_keys,
        ) if preview is not None else None,
        error=result.error if available else DOCUMENT_NOT_READY,
        warnings=[
            WarningPayload(code=w.code, params=w.params)
            for w in result.warnings if available
        ],
    )


@router.get("/tasks/{task_id}/result", dependencies=[Depends(_check_document_delivery)])
async def get_result(
    task_id: str,
) -> TaskResultResponse:
    """获取已完成任务的结果。"""
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    if task.status.value != "completed" or task.result is None or task.result.error:
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_NOT_READY, 404, "任务尚未完成或已失败",
        )

    item = await _result_item(manager, task, task.result, ready=True)
    if item.error:
        raise _pending_delivery()
    return item


@router.get("/tasks/{task_id}/results")
async def get_results(
    task_id: str,
) -> TaskResultsResponse:
    """获取任务已有的全部文档结果列表。

    放宽规则（2026-04-21）：completed 和 failed 都返回，只要 results 非空。
    failed 任务里每个成功子文档可正常预览；失败子文档的 `error` 非空，
    前端据此切换展示（错误文本 vs markdown）。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    if not task.results:
        raise ApiBusinessError(
            APIErrorCode.TASK_NO_RESULTS, 404,
            "任务尚无结果（未完成或根级错误）",
        )

    prefix = _output_prefix(manager, task.output_dir)
    async with _ready_directories(manager, task, prefix) as directories:
        ready = set(directories)
        return TaskResultsResponse(
            task_id=task.task_id,
            results=[
                await _result_item(manager, task, r, ready=r.doc_dir in ready)
                for r in task.results
            ],
        )


async def _build_result_json(
    doc_md: Path, detail: Detail, result: PipelineResult,
) -> JSONResponse:
    """从 ``document.md`` 构建机器可读结构化 JSON 响应（offload 线程池）。

    代码模式 / 缺 ``document.md`` → :class:`JsonExportNotAvailable` → 404。
    """
    try:
        payload = await finish_before_cancel(asyncio.to_thread(
            build_document_json, doc_md, doc_md.parent / "images", detail=detail,
            incomplete=result.entity_check_incomplete, page_keys=result.page_keys,
        ))
    except JsonExportNotAvailable as exc:
        raise ApiBusinessError(
            APIErrorCode.JSON_NOT_AVAILABLE, 404,
            "该结果不产出结构化 JSON（代码模式或缺 document.md）",
        ) from exc
    except (OSError, UnicodeError, ImageManifestError) as exc:
        raise _pending_delivery() from exc
    return JSONResponse(content=payload)


async def _build_stored_result_json(
    manager: TaskManager,
    output_dir: str,
    result: PipelineResult,
    detail: Detail,
) -> JSONResponse:
    """在任务短工作区内复用同步 JSON exporter。"""
    prefix = _output_prefix(manager, output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.JSON_NOT_AVAILABLE, 404,
            "该结果不产出结构化 JSON（代码模式或缺 document.md）",
        )
    try:
        document_key = manager.storage.key_for_path(
            StorageArea.OUTPUTS,
            Path(result.output_path),
        )
    except StorageKeyInvalidError as exc:
        raise ApiBusinessError(
            APIErrorCode.JSON_NOT_AVAILABLE, 404,
            "该结果不产出结构化 JSON（代码模式或缺 document.md）",
        ) from exc
    relative = _relative_path_from_key(prefix, document_key)
    if relative is None:
        raise ApiBusinessError(
            APIErrorCode.JSON_NOT_AVAILABLE, 404,
            "该结果不产出结构化 JSON（代码模式或缺 document.md）",
        )
    try:
        _require_storage_child(manager, prefix, document_key)
        if not await manager.storage.exists(document_key):
            raise ApiBusinessError(
                APIErrorCode.JSON_NOT_AVAILABLE, 404,
                "该结果不产出结构化 JSON（代码模式或缺 document.md）",
            )
    except StorageKeyInvalidError as exc:
        raise ApiBusinessError(
            APIErrorCode.JSON_NOT_AVAILABLE, 404,
            "该结果不产出结构化 JSON（代码模式或缺 document.md）",
        ) from exc
    async with manager.storage.local_workspace(prefix) as workspace:
        return await _build_result_json(workspace / relative, detail, result)


@router.get("/tasks/{task_id}/result.json",
            dependencies=[Depends(_check_document_delivery)])
async def get_result_json(
    task_id: str, detail: Detail = "full",
) -> JSONResponse:
    """首个子文档的机器可读结构化 JSON（对外接口层，#5）。

    镜像 ``/result``：任务 completed 且 result 非空才返回。代码模式 / 缺
    ``document.md`` → 404。``?detail=content`` 省 layout + 块级 geometry（轻量体）。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在")
    if task.status.value != "completed" or task.result is None or task.result.error:
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_NOT_READY, 404, "任务尚未完成或已失败",
        )
    return await _build_stored_result_json(
        manager, task.output_dir, task.result, detail,
    )


@router.get("/tasks/{task_id}/results/{result_index}/result.json",
            dependencies=[Depends(_check_document_delivery)])
async def get_result_index_json(
    task_id: str, result_index: int, detail: Detail = "full",
) -> JSONResponse:
    """按索引获取子文档的机器可读结构化 JSON（多文档，对外接口层，#5）。"""
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在")
    if not task.results:
        raise ApiBusinessError(
            APIErrorCode.TASK_NO_RESULTS, 404, "任务尚无结果（未完成或根级错误）",
        )
    if result_index < 0 or result_index >= len(task.results):
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_INDEX_OUT_OF_RANGE, 400, "结果索引越界",
            params={"index": result_index},
        )
    result = task.results[result_index]
    # 仅拦真正失败的子文档；代码模式 / 缺 document.md 交由 build_document_json
    # 抛 JsonExportNotAvailable → JSON_NOT_AVAILABLE，与直取端点一致（#5 审查 F7）。
    if result.error:
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_NOT_READY, 404, "该子文档未成功产出",
        )
    return await _build_stored_result_json(manager, task.output_dir, result, detail)


@router.put(
    "/tasks/{task_id}/results/{result_index}",
    response_model=UpdateMarkdownResponse,
    response_model_exclude_none=True,
)
async def update_result_markdown(
    task_id: str,
    result_index: int,
    req: UpdateMarkdownRequest,
) -> UpdateMarkdownResponse:
    """更新指定文档的 Markdown 内容（人工精修）。

    错误码契约（#30 C2）：与 GET 结果端点（``get_result_index_json``）一致地区分
    「任务不存在(404) / 未完成(409) / 索引越界(400 INDEX)」，不再把三者一律压成
    400 MARKDOWN_UPDATE_FAILED。后者只保留给真正的写失败——写 sink 边界越界 /
    落盘异常（``manager.update_result_markdown`` 通过这些路径才返回非空 error）。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在")
    if not task.can_edit_results:
        raise ApiBusinessError(
            APIErrorCode.TASK_ACTION_CONFLICT, 409, "任务未完成，无法编辑",
        )
    if result_index < 0 or result_index >= len(task.results):
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_INDEX_OUT_OF_RANGE, 400, "结果索引越界",
            params={"index": result_index},
        )

    error = await manager.update_result_markdown(
        task_id, result_index, req.markdown,
    )
    if error == DOCUMENT_NOT_READY:
        raise _pending_delivery()
    if error == PRIVATE_OUTPUT_CONFLICT:
        raise _private_output_conflict()
    if error is not None:
        # 成稿仍须核对当前归属、交付占用和写入边界。
        raise ApiBusinessError(
            APIErrorCode.MARKDOWN_UPDATE_FAILED, 400, error,
            params={"reason": error},
        )

    saved = task.results[result_index]
    return UpdateMarkdownResponse(
        task_id=task_id, message="保存成功",
        markdown=saved.markdown if saved.markdown != req.markdown else None,
        page_names=registered_page_names(saved.markdown, saved.page_keys),
    )


@router.head(
    "/tasks/{task_id}/assets/{asset_path:path}",
    include_in_schema=False,
    dependencies=[Depends(_check_document_delivery)],
)
@router.get("/tasks/{task_id}/assets/{asset_path:path}",
            dependencies=[Depends(_check_document_delivery)])
async def get_task_asset(task_id: str, asset_path: str) -> Response:
    """受限访问任务输出资源（AGE-13）。

    支持父任务和子任务。子任务的 output_dir 指向聚类组目录。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.ASSET_NOT_FOUND, 404, "资源不存在",
        )

    asset = _document_asset(asset_path, _result_doc_dirs(manager, prefix, task))
    if asset is None:
        raise ApiBusinessError(
            APIErrorCode.ASSET_NOT_FOUND, 404, "资源不存在",
        )
    try:
        directory, rel = asset
        key = _storage_key(prefix, (PurePosixPath(directory) / rel).as_posix())
        _require_storage_child(manager, prefix, key)
        if not await manager.storage.exists(key):
            raise ApiBusinessError(
                APIErrorCode.ASSET_NOT_FOUND, 404, "资源不存在",
            )
        target = manager.storage.path_for_key(key)
        if rel == PurePosixPath("document.md") and any(
            r.doc_dir == directory and r.entity_check_incomplete for r in task.results
        ):
            data = await finish_before_cancel(manager.storage.get_bytes(key))
            markdown = data.decode("utf-8")
            return Response(with_entity_check_notice(markdown, incomplete=True),
                            media_type="text/markdown")
        if rel.parts[0] == "images":
            root = manager.storage.path_for_key(prefix)
            published = await finish_before_cancel(asyncio.to_thread(
                published_images, root / directory, root,
            ))
            if published is not None and rel.as_posix() not in published:
                raise ApiBusinessError(APIErrorCode.ASSET_NOT_FOUND, 404, "资源不存在")
    except (StorageKeyInvalidError, StorageKeyNotFoundError) as exc:
        raise ApiBusinessError(
            APIErrorCode.ASSET_NOT_FOUND, 404, "资源不存在",
        ) from exc
    except (OSError, UnicodeError, ImageManifestError) as exc:
        raise _pending_delivery() from exc

    return FileResponse(path=target)


def _require_code_result(task: Task) -> None:
    if not task.code_available(""):
        raise ApiBusinessError(
            APIErrorCode.CODE_DIR_NOT_FOUND, 404, "任务根目录未交付代码文件",
        )


@router.get("/tasks/{task_id}/files-index")
async def get_task_files_index(
    task_id: str,
) -> list[dict[str, object]]:
    """返回 AGE-8 代码模式的 ``files-index.json``。

    没跑代码模式 / 任务未完成 / 索引不存在 → 404。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.FILES_INDEX_NOT_FOUND, 404,
            "任务未生成代码索引（非代码模式或未完成）",
        )
    async with _hold_output(manager, task, prefix):
        _require_code_result(task)
        return await _read_code_index(manager, prefix)


async def _read_code_index(
    manager: TaskManager, prefix: str,
) -> list[dict[str, object]]:
    index_key = _storage_key(prefix, "files-index.json")

    try:
        _require_storage_child(manager, prefix, index_key)
        raw = await finish_before_cancel(manager.storage.get_bytes(index_key))
        return _parse_code_index(raw)
    except (StorageKeyInvalidError, StorageKeyNotFoundError) as exc:
        raise ApiBusinessError(
            APIErrorCode.FILES_INDEX_NOT_FOUND, 404,
            "任务未生成代码索引（非代码模式或未完成）",
        ) from exc
    except OSError as exc:
        raise ApiBusinessError(
            APIErrorCode.FILES_INDEX_PARSE_ERROR, 500,
            f"索引解析失败: {exc}",
            params={"reason": str(exc)},
        ) from exc


def _parse_code_index(raw: bytes) -> list[dict[str, object]]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiBusinessError(
            APIErrorCode.FILES_INDEX_PARSE_ERROR, 500, "索引解析失败",
        ) from exc
    if not isinstance(data, list):
        raise ApiBusinessError(
            APIErrorCode.FILES_INDEX_BAD_FORMAT, 500, "索引格式异常（非数组）",
        )
    paths: set[str] = set()
    for entry in data:
        path = entry.get("path") if isinstance(entry, dict) else None
        rel = _validate_code_file_path(path) if isinstance(path, str) else None
        if rel is None or rel.as_posix() != path or path in paths:
            raise ApiBusinessError(
                APIErrorCode.FILES_INDEX_BAD_FORMAT, 500, "索引路径无效或重复",
            )
        paths.add(path)
    return data


def _indexed_file(
    entries: list[dict[str, object]], rel: PurePosixPath,
) -> dict[str, object]:
    for entry in entries:
        if entry["path"] == rel.as_posix():
            return entry
    raise ApiBusinessError(APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在")


@router.get("/tasks/{task_id}/files/{file_path:path}")
async def get_task_code_file(
    task_id: str,
    file_path: str,
) -> Response:
    """返回 AGE-8 代码模式渲染的源文件文本内容。

    路径限定在 ``output_dir/files/`` 下；任何 ``..`` / 绝对路径 / 非法
    字符 → 404，避免任意文件读取。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    rel = _validate_code_file_path(file_path)
    if rel is None:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        )

    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.CODE_DIR_NOT_FOUND, 404, "代码目录不存在",
        )
    async with _hold_output(manager, task, prefix):
        _require_code_result(task)
        _indexed_file(await _read_code_index(manager, prefix), rel)
        files_prefix, key = await _existing_code_file(manager, prefix, rel)
        return await _read_code_file(manager, files_prefix, key)


async def _existing_code_file(
    manager: TaskManager, prefix: str, rel: PurePosixPath,
) -> tuple[str, str]:
    files_prefix = _storage_key(prefix, "files")
    target_key = _storage_key(files_prefix, rel.as_posix())
    try:
        _require_storage_child(manager, prefix, files_prefix)
        _require_storage_child(manager, files_prefix, target_key)
        target_exists = await manager.storage.exists(target_key)
        files_keys = (
            [] if target_exists else await manager.storage.list_keys(files_prefix)
        )
    except StorageKeyInvalidError as exc:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        ) from exc
    if not target_exists:
        if not files_keys:
            raise ApiBusinessError(
                APIErrorCode.CODE_DIR_NOT_FOUND, 404, "代码目录不存在",
            )
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        )

    return files_prefix, target_key


async def _read_code_file(
    manager: TaskManager, files_prefix: str, target_key: str,
) -> Response:
    try:
        _require_storage_child(manager, files_prefix, target_key)
        raw = await finish_before_cancel(manager.storage.get_bytes(target_key))
        content = raw.decode(
            "utf-8",
            errors="replace",
        )
    except (StorageKeyInvalidError, StorageKeyNotFoundError) as exc:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        ) from exc
    except OSError as exc:
        raise ApiBusinessError(
            APIErrorCode.READ_FAILED, 500,
            f"读取失败: {exc}",
            params={"reason": str(exc)},
        ) from exc

    return Response(content=content, media_type="text/plain; charset=utf-8")


@router.post(
    "/tasks/{task_id}/code-diagnostics",
    response_model=CodeDiagnosticResponse,
)
async def diagnose_task_code_file(
    task_id: str,
    req: DiagnoseCodeFileRequest,
) -> CodeDiagnosticResponse:
    """对代码模式源文件草稿做只读实时诊断。"""
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    rel = _validate_code_file_path(req.file_path)
    if rel is None:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        )

    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        )
    async with _hold_output(manager, task, prefix):
        _require_code_result(task)
        return await _diagnose_code_file(manager, prefix, rel, req.content)


async def _diagnose_code_file(
    manager: TaskManager, prefix: str, rel: PurePosixPath, content: str,
) -> CodeDiagnosticResponse:
    from docrestore.processing.code_diagnostics import diagnose_text

    files_prefix = _storage_key(prefix, "files")
    target_key = _storage_key(files_prefix, rel.as_posix())
    try:
        _require_storage_child(manager, prefix, files_prefix)
        _require_storage_child(manager, files_prefix, target_key)
        target_exists = await manager.storage.exists(target_key)
    except StorageKeyInvalidError as exc:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        ) from exc
    if not target_exists:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        )

    entry = _indexed_file(await _read_code_index(manager, prefix), rel)
    language = entry.get("language")
    async with manager.storage.local_workspace(prefix) as workspace:
        files_root = workspace / "files"
        target = files_root / Path(*rel.parts)
        diagnostic = await finish_before_cancel(asyncio.to_thread(
            diagnose_text,
            path=rel.as_posix(),
            language=language if isinstance(language, str) and language else None,
            text=content,
            include_root=files_root,
            # 草稿在隔离临时目录诊断，传入真实兄弟目录让同目录 #include 可解析，
            # 避免对依赖同目录头文件的 C/C++ 草稿误报缺失依赖（B7 C19）。
            extra_include_roots=[target.parent],
        ))
    return CodeDiagnosticResponse.model_validate(diagnostic.to_index_dict())


# 串行化代码文件保存：write_text + files-index 的 read-modify-write 必须互斥，
# 否则并发 PUT 会相互覆盖、丢失另一文件的 line_count 更新（B7 PUT 竞态）。
_CODE_FILE_WRITE_LOCK = asyncio.Lock()


@router.put(
    "/tasks/{task_id}/files/{file_path:path}",
    response_model=ActionResponse,
)
async def update_task_code_file(
    task_id: str,
    file_path: str,
    req: UpdateCodeFileRequest,
) -> ActionResponse:
    """保存 AGE-8 代码模式渲染的单个源文件。

    只允许写入已存在的 ``output_dir/files/`` 子文件，禁止通过新建路径扩大
    可写范围；保存后同步更新 ``files-index.json`` 的行数摘要。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    rel = _validate_code_file_path(file_path)
    if rel is None:
        raise ApiBusinessError(
            APIErrorCode.FILE_NOT_FOUND, 404, "文件不存在",
        )

    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.CODE_DIR_NOT_FOUND, 404, "代码目录不存在",
        )
    index_key = _storage_key(prefix, "files-index.json")

    try:
        # 文件 + 索引 RMW 共用同一 Storage，并用锁串行化避免并发覆盖（B7 PUT）。
        async with _CODE_FILE_WRITE_LOCK, manager.hold_delivery(task, write=True):
            _require_code_result(task)
            files_prefix, target_key = await _existing_code_file(manager, prefix, rel)
            await finish_before_cancel(_write_code_file_and_index(
                manager,
                prefix,
                files_prefix,
                target_key,
                index_key,
                rel,
                req.content,
            ))
    except OutputDirectoryBusyError as exc:
        raise _ownership_conflict(exc) from exc
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        StorageKeyInvalidError,
    ) as exc:
        raise ApiBusinessError(
            APIErrorCode.WRITE_FAILED, 500,
            f"保存失败: {exc}",
            params={"reason": str(exc)},
        ) from exc

    return ActionResponse(task_id=task_id, message="代码文件已保存")


def _count_code_lines(content: str) -> int:
    """按前端编辑器的 ``\\n`` 语义统计显示行数。"""
    return 0 if content == "" else content.count("\n") + 1


async def _write_code_file_and_index(
    manager: TaskManager,
    prefix: str,
    files_prefix: str,
    target_key: str,
    index_key: str,
    rel: PurePosixPath,
    content: str,
) -> None:
    """经 Storage 写入代码文件并刷新 files-index；调用方持锁串行化。"""
    _require_storage_child(manager, prefix, files_prefix)
    _require_storage_child(manager, files_prefix, target_key)
    entries = await _read_code_index(manager, prefix)
    item = _indexed_file(entries, rel)
    # 旧任务首次编辑后也不再用旧行框给新稿定位。已有的来源摘要只读。
    item.setdefault("source_binding", {})
    # 诊断与编译状态只适用于当时的字节，PUT 本身没有执行诊断。
    for key in list(item):
        if key in ("diagnostic", "quality") or key.startswith("compile_"):
            del item[key]
    line_count = _count_code_lines(content)
    item["line_count"] = line_count
    raw_range = item.get("line_no_range")
    if isinstance(raw_range, list) and raw_range and isinstance(raw_range[0], int):
        start = raw_range[0]
        item["line_no_range"] = [start, start + line_count - 1] if line_count else []
    updated = (json.dumps(entries, ensure_ascii=False, indent=2) + "\n").encode()
    _require_storage_child(manager, prefix, index_key)
    await manager.storage.put_with_sidecar(
        target_key, content.encode("utf-8"), index_key, updated,
    )


def _result_doc_dirs(
    manager: TaskManager,
    prefix: str,
    task: Task,
) -> list[str]:
    """过滤历史/篡改结果中的越界 doc_dir，并保序去重。"""
    result: list[str] = []
    seen: set[str] = set()
    raw_dirs = (
        [r.doc_dir for r in task.results if not r.error] if task.results else [""]
    )
    for raw in raw_dirs:
        doc_dir = _validate_doc_dir(raw)
        if doc_dir is None or doc_dir in seen:
            continue
        try:
            document_key = _storage_key(
                prefix,
                f"{doc_dir}/document.md" if doc_dir else "document.md",
            )
            _require_storage_child(manager, prefix, document_key)
        except StorageKeyInvalidError:
            continue
        result.append(doc_dir)
        seen.add(doc_dir)
    return result


@router.get("/tasks/{task_id}/download")
async def download_task_result(
    task_id: str, formats: str | None = None,
) -> Response:
    """下载任务结果 zip（AGE-13）。

    可选 ``?formats=docx,pdf``（Epic D）：额外把 ``document.md`` 按需导出成对应格式
    一并打进 zip（白名单校验，缺依赖 fail-closed）。不带 formats 时行为不变。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    export_formats = _parse_export_formats(formats)
    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_NOT_READY, 404, "任务尚未完成或已失败",
        )

    # 收集子目录列表；跳过失败的子文档（markdown 未落盘，没什么可下载的）
    async with _ready_directories(
        manager, task, prefix, write=bool(export_formats),
    ) as doc_dirs:
        if not doc_dirs and _result_doc_dirs(manager, prefix, task):
            raise _pending_delivery()
        return await _download_ready(manager, task, prefix, doc_dirs, export_formats)


async def _download_ready(
    manager: TaskManager, task: Task, prefix: str, doc_dirs: list[str],
    export_formats: list[str],
) -> Response:

    # 每册独立核验，不能因相邻成稿存在就把本册残余的图片和质量报告写入 ZIP。
    doc_dirs = [
        directory for directory in doc_dirs
        if (leaf := _delivery_leaf(manager, prefix, directory)) is not None
        and await manager.readable_document(leaf)
    ]
    if not doc_dirs:
        raise ApiBusinessError(
            APIErrorCode.TASK_RESULT_NOT_READY, 404, "任务尚未完成或已失败",
        )

    # 导出含阻塞子进程/IO（pandoc/weasyprint），offload 到线程池避免阻塞事件循环。
    async with manager.storage.local_workspace(prefix) as workspace:
        zip_bytes = await finish_before_cancel(asyncio.to_thread(
            _build_result_zip_bytes,
            workspace,
            doc_dirs,
            export_formats=export_formats,
            incomplete_dirs={r.doc_dir for r in task.results
                             if r.entity_check_incomplete},
            code_dirs=task.code_directories(),
            page_keys_by_dir={r.doc_dir: r.page_keys
                              for r in task.results if not r.error},
            private=(task.pii or manager.pipeline.config.pii).enable,
        ))
        if export_formats:
            await manager.storage.absorb(workspace, prefix)
    filename = f"docrestore_{task.task_id}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        },
    )


# ── 源图片访问 ──────────────────────────────────────────

_SOURCE_DOC_EXTS = frozenset({".pdf", ".pptx"})
_SOURCE_FILE_EXTS = _IMAGE_EXTS | _SOURCE_DOC_EXTS


_SourceKind = Literal["image", "pdf", "pptx"]


def _source_file_kind(suffix: str) -> _SourceKind | None:
    """源文件后缀 → 类型标记（image/pdf/pptx）；不支持的后缀返回 None。"""
    if suffix in _IMAGE_EXTS:
        return "image"
    if suffix == ".pdf":
        return "pdf"
    if suffix == ".pptx":
        return "pptx"
    return None


def _preview_dirs(task: Task) -> PreviewPages | None:
    """没有分册结果时沿用目录预览，已有结果时排除预览失败和未交付的分册。"""
    if not task.results:
        return None
    return {
        Path(task.image_dir) / result.doc_dir: result.preview_pages
        for result in task.results
        if not result.error
        and not any(w.code == "pptx_slides_unavailable" for w in result.warnings)
    }


def _scan_source_files(
    img_dir: Path, current: PreviewPages | None = None,
) -> tuple[list[str], list[SourceFilePayload]]:
    """递归扫描 image_dir，返回 (图片相对名列表, 源文件条目列表)。

    图片同时进 images（保持旧契约）与 files；PDF / PPTX 只进 files。
    两者均按相对路径排序，目录不存在时返回空列表。
    """
    from docrestore.pipeline.render.pdf import RenderManifest, hidden_render_image

    if not img_dir.is_dir():
        return [], []
    manifests: dict[Path, RenderManifest | None] = {}
    images: list[str] = []
    files: list[SourceFilePayload] = []
    for p in sorted(img_dir.rglob("*")):
        if not p.is_file():
            continue
        kind = _source_file_kind(p.suffix.lower())
        if kind is None:
            continue
        rel = p.relative_to(img_dir).as_posix()
        if kind == "image":
            if hidden_render_image(p, current, manifests):
                continue
            images.append(rel)
        files.append(SourceFilePayload(name=rel, kind=kind))
    return images, files


def _decode_quality_report(raw: bytes) -> dict[str, object]:
    """解析单份质量报告；根节点必须是 JSON object。"""
    parsed: object = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("质量报告根节点不是 JSON object")
    return {str(key): value for key, value in parsed.items()}


async def _read_quality_report(
    manager: TaskManager,
    key: str,
) -> dict[str, object] | None:
    """从 Storage 读取单份质量报告；损坏报告留痕后跳过。"""
    try:
        raw = await finish_before_cancel(manager.storage.get_bytes(key))
        return _decode_quality_report(raw)
    except ValueError as exc:
        # 不静默跳过：扫到文件却解析失败时，返回的"无问题"实为数据缺失，
        # 记 warning 避免把"报告损坏"伪装成"质量良好"误导用户。
        logger.warning(
            "质量报告解析失败，跳过（'无问题'可能实为数据缺失）: %s: %s",
            key,
            exc,
        )
        return None


def _quality_report_key_is_safe(
    manager: TaskManager,
    prefix: str,
    key: str,
) -> bool:
    """质量报告 key 必须词法且解析后均留在当前任务 prefix。"""
    if not key.startswith(f"{prefix}/"):
        logger.warning("质量报告列举跳过跨任务 key: %s", key)
        return False
    if PurePosixPath(key).name != ".quality_report.json":
        return False
    try:
        _require_storage_child(manager, prefix, key)
    except StorageKeyInvalidError:
        logger.warning("质量报告列举跳过越界 key: %s", key)
        return False
    return True


async def _task_quality_reports(
    manager: TaskManager, prefix: str, task: Task,
) -> list[dict[str, object]]:
    """同一输出树的报告必须全部可用于本次任务后才能向调用者发布。"""
    private = (task.pii or manager.pipeline.config.pii).enable
    code_mode = (task.code or manager.pipeline.config.code).enable
    result_dirs = {r.doc_dir for r in task.results if r.error != DOCUMENT_NOT_READY}
    incomplete_dirs = {r.doc_dir for r in task.results if r.entity_check_incomplete}
    registered_code = task.code_directories()
    reports: list[dict[str, object]] = []
    keys = await manager.storage.list_keys(prefix)
    code_markers = {
        PurePosixPath(key).parent for key in keys
        if PurePosixPath(key).name == CODE_MODE_MARKER_FILENAME
    }
    if private and any(".ppvl_runs" in PurePosixPath(key).parts for key in keys):
        raise _private_output_conflict()
    for key in keys:
        if not _quality_report_key_is_safe(manager, prefix, key):
            continue
        parent = PurePosixPath(key).relative_to(prefix).parent.as_posix()
        directory = "" if parent == "." else parent
        current = not task.results or directory in result_dirs
        if current and task.published_reports is not None:
            relative = PurePosixPath(key).relative_to(prefix).as_posix()
            current = relative in task.published_reports
        if not current and not private:
            continue
        try:
            report = await _read_quality_report(manager, key)
        except StorageKeyNotFoundError:
            # 转换可能已撤下刚列出的旧报告。
            continue
        if private and not quality_report_allows_private_reuse(report):
            raise _private_output_conflict()
        if current and report is not None:
            unchecked = (directory in incomplete_dirs or report_has_issue(
                report, "privacy.entity_check_incomplete",
            ))
            is_code = (
                code_mode or directory in registered_code
                or PurePosixPath(key).parent in code_markers
                or report_has_issue(report, "code.", prefix=True)
            )
            if unchecked and is_code:
                report = protect_incomplete_code_report(report)
            reports.append(report)
    return reports


@router.get("/tasks/{task_id}/quality")
async def get_task_quality_report(task_id: str) -> dict[str, object]:
    """返回任务级质量报告（.quality_report.json）。

    process_tree 多子目录时合并所有子目录的报告；单目录直接返回。
    没有报告（老任务或任务失败前）返回空 issues + 空 summary。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    prefix = _output_prefix(manager, task.output_dir)
    if prefix is None:
        return {"summary": {"total": 0}, "issues": []}
    async with _hold_output(manager, task, prefix, quality=True):
        reports = await _task_quality_reports(manager, prefix, task)
    if not reports:
        return {"summary": {"total": 0}, "issues": []}
    if len(reports) == 1:
        return reports[0]

    # 多子目录：合并 issues 列表，聚合 summary 计数
    merged_issues: list[dict[str, object]] = []
    for report in reports:
        issues = report.get("issues", [])
        if isinstance(issues, list):
            merged_issues.extend(issues)
    return {
        "summary": {"total": len(merged_issues)},
        "issues": merged_issues,
    }


@router.get(
    "/tasks/{task_id}/source-images",
    response_model=SourceImagesResponse,
)
async def list_source_images(task_id: str) -> SourceImagesResponse:
    """列出任务的源图片 / 源文件名（按文件名排序）。"""
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    # FS 扫描阻塞，offload 线程池（扫描逻辑见 _scan_source_files）。
    images, files = await asyncio.to_thread(
        _scan_source_files, Path(task.image_dir), _preview_dirs(task),
    )
    return SourceImagesResponse(task_id=task_id, images=images, files=files)


@router.get("/tasks/{task_id}/source-images/{filename:path}")
async def get_source_image(task_id: str, filename: str) -> Response:
    """提供单个源文件（图片 / PDF / PPTX，含路径穿越防护）。"""
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    # 路径安全校验
    if _safe_relative_file_path(filename) is None:
        raise ApiBusinessError(
            APIErrorCode.INVALID_FILENAME, 400, "非法文件名",
        )

    # 仅最终文件可为 symlink；普通嵌套目录允许，中间级 symlink 一律拒绝。
    source = await asyncio.to_thread(
        _task_source, Path(task.image_dir), filename, _SOURCE_FILE_EXTS,
        _preview_dirs(task),
    )

    if source is None:
        raise ApiBusinessError(
            APIErrorCode.IMAGE_NOT_FOUND, 404, "源文件不存在",
        )
    if isinstance(source, bytes):
        return Response(content=source, media_type="image/png")
    return FileResponse(path=source)


def _processed_source_variants(
    task: Task,
) -> list[tuple[str, str, str | None]]:
    """处理图 ``(目录, 名称标记, 固定后缀)``，按 bbox 真相源优先级。

    OCR 前预处理把图喂 OCR、坐标随处理图（§13/§15）。PPT 矫正产 ``_after``、文档/手动
    裁剪产 ``_crop``，二者互斥（PPT 不自动裁剪，2026-06-29 回退 §14.2 矫正后串联），命中
    即与 bbox 坐标系对齐。矫正目录取任务 ppt 配置（默认 ``.rectified``）；裁剪目录走默认
    ``.content_crop``。
    """
    rectify_dir = (
        task.ppt.rectify_debug_dir if task.ppt is not None else ".rectified"
    )
    return [
        (".ocr_processed", "_ocr", ".png"),
        (rectify_dir, "_after", None),
        (".content_crop", "_crop", None),
    ]


def _has_processed_files(
    target_dir: Path,
    task: Task,
    page_names: list[str] | None = None,
    *,
    output_dir: Path | None = None,
) -> bool:
    """处理图目录是否有文件 → 决定 ``LayoutPayload.processed``（须显处理图对齐）。"""
    authoritative = any_processed_geometry_reference(target_dir)
    if authoritative is not None:
        if page_names is None:
            return authoritative
        return any(
            load_geometry_reference(target_dir, name).image_path is not None
            for name in page_names
        )
    output_root = (
        output_dir if output_dir is not None else Path(task.output_dir)
    ).resolve(strict=False)
    page_root = target_dir.resolve(strict=False)
    if not page_root.is_relative_to(output_root):
        return False
    for dirname, _tag, _suffix in _processed_source_variants(task):
        variant = Path(dirname)
        if variant.is_absolute() or ".." in variant.parts:
            continue
        try:
            directory = (target_dir / variant).resolve(strict=True)
            if not directory.is_relative_to(page_root):
                continue
            if directory.is_dir() and any(
                p.resolve(strict=True).is_relative_to(page_root)
                and p.is_file()
                for p in directory.iterdir()
            ):
                return True
        except (OSError, RuntimeError):
            continue
    return False


def _find_processed_image(
    output_dir_str: str,
    doc_dir: str,
    name: str,
    variants: list[tuple[str, str, str | None]],
) -> Path | None:
    """逐 variant 目录按原图名找处理图（``{stem}{tag}{suffix}``），越界/缺失跳过。

    ``doc_dir`` 穿越守卫复用 ``_resolve_doc_dir_target`` 单点实现（拒 ``..``/绝对 +
    resolve 后 ``is_relative_to``，不跟随 symlink），避免此处再抄一份而与之漂移；
    命中候选再 ``is_file`` 跟随确认存在。非法 ``doc_dir`` → None（调用方 404）。
    """
    output_dir = Path(output_dir_str).resolve(strict=False)
    target_dir = _resolve_doc_dir_target(output_dir, doc_dir)
    if target_dir is None:
        return None
    geometry = load_geometry_reference(target_dir, name)
    if geometry.authoritative:
        return geometry.image_path
    original = Path(name)
    for dirname, tag, fixed_suffix in variants:
        variant = Path(dirname)
        if variant.is_absolute() or ".." in variant.parts:
            continue
        suffix = fixed_suffix or original.suffix
        try:
            candidate = (
                target_dir / variant / f"{original.stem}{tag}{suffix}"
            ).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not candidate.is_relative_to(target_dir) or not candidate.is_file():
            continue
        if candidate.suffix.lower() not in _IMAGE_EXTS:
            continue
        return candidate
    return None


def _authoritative_geometry_lookups(
    target_dir: Path,
    page_names: list[str],
    *,
    image_dir: Path,
    doc_dir: str,
) -> dict[str, GeometryReferenceLookup] | None:
    """新任务返回逐页权威查询；``original`` 绑定任务当前源页。"""
    if not geometry_references_are_authoritative(target_dir):
        return None
    source_dir = _resolve_geometry_source_dir(image_dir, doc_dir)
    return {
        name: load_geometry_reference(
            target_dir,
            name,
            original_image_path=(source_dir / name if source_dir else None),
        )
        for name in page_names
    }


def _geometry_lookup_is_usable(
    lookup: GeometryReferenceLookup,
    image_size: tuple[int, int],
) -> bool:
    """ref 可承载 bbox，且 sidecar 与权威 ref 必须是同一像素空间。"""
    reference = lookup.reference
    return (
        reference is not None
        and reference.source_kind != "unavailable"
        and reference.image_size == image_size
    )


def _validated_code_geometry_pages(  # noqa: C901 — 权威 ref 全量 fail-closed 校验
    target_dir: Path,
    code_layout: object,
    *,
    image_dir: Path,
    doc_dir: str,
) -> list[str] | None:
    """权威模式下验证 code sidecar 的全部来源页，任一异常整体 fail-closed。"""
    if not geometry_references_are_authoritative(target_dir):
        return []
    source_dir = _resolve_geometry_source_dir(image_dir, doc_dir)
    if source_dir is None:
        return None

    source_by_stem: dict[str, Path | None] = {}
    try:
        source_images = [
            path
            for path in source_dir.iterdir()
            if path.is_file() and path.suffix.lower() in _IMAGE_EXTS
        ]
    except OSError:
        return None
    for source in source_images:
        source_by_stem[f"./{source.name}"] = source
        # 历史键未带扩展名，重名时不可任选一个来源。
        source_by_stem[source.stem] = (
            source
            if source.stem not in source_by_stem
            else None
        )

    files = getattr(code_layout, "files", None)
    if not isinstance(files, list):
        return None
    page_lines: dict[str, list[object]] = {}
    for file_layout in files:
        lines = getattr(file_layout, "lines", None)
        if not isinstance(lines, list):
            return None
        for line in lines:
            page_id = getattr(line, "page", None)
            if not isinstance(page_id, str):
                return None
            stem, separator, column = page_id.rpartition(".col")
            if not separator or not stem or not column.isdigit():
                return None
            page_lines.setdefault(stem, []).append(line)
    if not page_lines:
        return None

    page_names: list[str] = []
    for stem, lines in page_lines.items():
        source_image = source_by_stem.get(stem)
        if source_image is None:
            return None
        lookup = load_geometry_reference(
            target_dir,
            source_image.name,
            original_image_path=source_image,
        )
        reference = lookup.reference
        if (
            reference is None
            or reference.source_kind == "unavailable"
            or reference.coordinate_space != "input"
        ):
            return None
        width, height = reference.image_size
        for line in lines:
            bbox = getattr(line, "bbox", None)
            if (
                not isinstance(bbox, tuple)
                or len(bbox) != 4
                or bbox[0] < 0
                or bbox[1] < 0
                or bbox[2] <= bbox[0]
                or bbox[3] <= bbox[1]
                or bbox[2] > width
                or bbox[3] > height
            ):
                return None
        page_names.append(source_image.name)
    return page_names


def _resolve_geometry_source_dir(
    image_dir: Path,
    doc_dir: str,
) -> Path | None:
    """解析 ``task.image_dir/doc_dir``，只允许最终页文件是 stage symlink。

    ``image_dir`` 本身先归一为真实根；其下 ``doc_dir`` 必须是无 symlink 的真实
    目录，防止被篡改的中间目录把页名带出任务源根。最终页路径不 resolve，交由
    geometry ref 校验按当前字节读取，从而兼容服务 `_stage_files` 创建的文件软链。
    """
    root = image_dir.resolve(strict=False)
    relative = Path(doc_dir)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    lexical = root / relative
    if not lexical.is_relative_to(root):
        return None
    try:
        resolved = lexical.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if resolved != lexical or not resolved.is_dir():
        return None
    return resolved


def _resolve_doc_dir_target(output_dir: Path, doc_dir: str) -> Path | None:
    """把可选 ``doc_dir``（多文档相对子目录）解析为 ``output_dir`` 下的目标目录。

    边界守卫：拒穿越（``..`` / 绝对路径）与 resolve 后越界（词法 ``is_relative_to``
    不跟随 symlink）；``doc_dir`` 空 → 直接返回 ``output_dir``。非法 → None（调用方
    404 / 视作无数据）。layout / code-layout 两端点同口径复用，避免路径穿越守卫多处
    复制后漂移（加固只改此一处）。
    """
    if not doc_dir:
        return output_dir
    if ".." in Path(doc_dir).parts or Path(doc_dir).is_absolute():
        return None
    target_dir = (output_dir / doc_dir).resolve(strict=False)
    if not target_dir.is_relative_to(output_dir):
        return None
    return target_dir


@router.get(
    "/tasks/{task_id}/layout",
    response_model=LayoutPayload,
    dependencies=[Depends(_check_document_delivery)],
)
async def get_task_layout(
    task_id: str,
    doc_dir: str = "",
) -> LayoutPayload:
    """返回任务版面高亮载荷 ``.layout.json``（Epic E：光标↔原图 bbox 高亮）。

    可选 ``doc_dir``（多文档场景的相对子目录）；单文档留空读根 output_dir。
    无 sidecar（非 VL 引擎 / 老任务 / 文档模式未产出版面）→ 404 优雅，
    前端 client 把 404 视作「无版面数据、不高亮」，不弹错误。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )
    prefix = await _require_output_sidecar(
        manager,
        task.output_dir,
        doc_dir,
        (".layout.json", ".ppt_layout.json"),
        APIErrorCode.LAYOUT_NOT_FOUND,
        "版面数据不存在",
    )

    def _load(output_dir: Path) -> LayoutPayload | None:
        from docrestore.output.layout_sidecar import load_doc_layout
        from docrestore.output.ppt_layout import load_ppt_layout

        # doc_dir 边界守卫（拒 .. / 绝对路径 / 越界，layout/code-layout 同口径）。
        target_dir = _resolve_doc_dir_target(output_dir, doc_dir)
        if target_dir is None:
            return None

        # 文档模式：.layout.json。无预处理→bbox 原图坐标；content_crop→裁剪图坐标。
        doc_layout = load_doc_layout(target_dir)
        if doc_layout is not None:
            page_names = [page.filename for page in doc_layout.pages]
            doc_lookups = _authoritative_geometry_lookups(
                target_dir,
                page_names,
                image_dir=Path(task.image_dir),
                doc_dir=doc_dir,
            )
            valid_doc_pages = (
                doc_layout.pages
                if doc_lookups is None
                else [
                    page
                    for page in doc_layout.pages
                    if _geometry_lookup_is_usable(
                        doc_lookups[page.filename],
                        page.image_size,
                    )
                ]
            )
            if not valid_doc_pages:
                return None
            processed = _has_processed_files(
                target_dir,
                task,
                [page.filename for page in valid_doc_pages],
                output_dir=output_dir,
            )
            return LayoutPayload(
                processed=processed,
                pages=[
                    LayoutPagePayload(
                        filename=page.filename,
                        image_size=page.image_size,
                        blocks=[
                            LayoutBlockPayload(
                                bbox=block.bbox,
                                label=block.label,
                                # 阅读序按 blocks 列表位置派生（有序、零重跑，§17.2）。
                                index=i,
                                text=block.text,
                                image_ref=block.image_ref,
                            )
                            for i, block in enumerate(page.blocks)
                        ],
                    )
                    for page in valid_doc_pages
                ],
            )

        # PPT 模式回退：.ppt_layout.json，bbox 在矫正图坐标系。regions.content→text。
        ppt_layout = load_ppt_layout(target_dir)
        if ppt_layout is not None:
            page_names = [page.filename for page in ppt_layout.pages]
            ppt_lookups = _authoritative_geometry_lookups(
                target_dir,
                page_names,
                image_dir=Path(task.image_dir),
                doc_dir=doc_dir,
            )
            valid_ppt_pages = (
                ppt_layout.pages
                if ppt_lookups is None
                else [
                    page
                    for page in ppt_layout.pages
                    if _geometry_lookup_is_usable(
                        ppt_lookups[page.filename],
                        page.image_size,
                    )
                ]
            )
            if not valid_ppt_pages:
                return None
            processed = _has_processed_files(
                target_dir,
                task,
                [page.filename for page in valid_ppt_pages],
                output_dir=output_dir,
            )
            return LayoutPayload(
                processed=processed,
                pages=[
                    LayoutPagePayload(
                        filename=page.filename,
                        image_size=page.image_size,
                        blocks=[
                            LayoutBlockPayload(
                                bbox=region.bbox,
                                label=region.label,
                                # PPT 同样按 regions 位置派生（§17.2）。
                                index=i,
                                text=region.content,
                                image_ref=region.image_ref,
                            )
                            for i, region in enumerate(page.regions)
                        ],
                    )
                    for page in valid_ppt_pages
                ],
            )
        return None

    async with manager.storage.local_workspace(prefix) as workspace:
        payload = await finish_before_cancel(asyncio.to_thread(_load, workspace))
    if payload is None:
        raise ApiBusinessError(
            APIErrorCode.LAYOUT_NOT_FOUND, 404, "版面数据不存在",
        )
    return payload


@router.get(
    "/tasks/{task_id}/code-layout",
    response_model=CodeLayoutPayload,
)
async def get_task_code_layout(
    task_id: str,
    doc_dir: str = "",
) -> CodeLayoutPayload:
    """返回代码任务行级版面 ``.code_layout.json``（#93：悬停行↔原图局部放大）。

    可选 ``doc_dir``（多文档相对子目录）；单文档留空读根 output_dir。代码模式
    支持任务级手动裁剪，bbox 属于逐页实际 OCR 输入。新任务存在权威 geometry
    目录时，sidecar 引用的每一页都必须通过当前源图/处理图 hash、尺寸与 bbox
    边界校验；任一页不可用则整体 404，禁止前端回退原图叠加错位 bbox。老任务
    无权威目录时保持 legacy 行为。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )
    if not task.code_available(doc_dir):
        raise ApiBusinessError(
            APIErrorCode.CODE_LAYOUT_NOT_FOUND, 404, "代码版面数据不存在",
        )
    root = _output_prefix(manager, task.output_dir)
    leaf = (_delivery_leaf(manager, root, doc_dir)
            if root and _validate_doc_dir(doc_dir) is not None else None)
    if leaf is None:
        raise ApiBusinessError(
            APIErrorCode.CODE_LAYOUT_NOT_FOUND, 404, "代码版面数据不存在",
        )
    async with _hold_output(manager, task, leaf):
        return await _read_code_layout(manager, task, doc_dir)


def _current_code_layout(directory: Path) -> CodeLayout | None:
    """在同一读占用内过滤不再对应交付版本的文件，不误伤其余文件。"""
    layout = load_code_layout(directory)
    if layout is None:
        return None
    index = directory / "files-index.json"
    if not _zip_safe_file(index, directory):
        return None if layout.requires_binding or index.is_symlink() else layout
    try:
        entries = {item["path"]: item for item in _parse_code_index(index.read_bytes())}
    except (ApiBusinessError, OSError):
        return None
    files = []
    for file in layout.files:
        entry = entries.get(file.path)
        if entry is None:
            continue
        if not layout.requires_binding and "source_binding" not in entry:
            files.append(file)
            continue
        source = directory / "files" / file.path
        try:
            if (_zip_safe_file(source, directory)
                    and source.resolve() == source.absolute()
                    and matches_layout(entry, file)
                    and matches_source(entry, source.read_bytes())):
                files.append(file)
        except (OSError, ValueError):
            continue
    if not any(f.lines for f in files):
        return None
    return dataclasses.replace(layout, files=files)


async def _read_code_layout(
    manager: TaskManager, task: Task, doc_dir: str,
) -> CodeLayoutPayload:
    prefix = await _require_output_sidecar(
        manager,
        task.output_dir,
        doc_dir,
        (".code_layout.json",),
        APIErrorCode.CODE_LAYOUT_NOT_FOUND,
        "代码版面数据不存在",
    )

    def _load(output_dir: Path) -> CodeLayoutPayload | None:
        # doc_dir 边界守卫（拒 .. / 绝对路径 / 越界，layout/code-layout 同口径）。
        target_dir = _resolve_doc_dir_target(output_dir, doc_dir)
        if target_dir is None:
            return None

        code_layout = _current_code_layout(target_dir)
        if code_layout is None:
            return None
        geometry_pages = _validated_code_geometry_pages(
            target_dir,
            code_layout,
            image_dir=Path(task.image_dir),
            doc_dir=doc_dir,
        )
        if geometry_pages is None:
            return None
        # processed：代码模式手动裁剪（§14.1）后行 bbox 在裁剪图坐标系，前端放大镜
        # 须改显处理图才对齐（与文档 LayoutPayload.processed 同口径、复用同一探测）。
        processed = _has_processed_files(
            target_dir,
            task,
            geometry_pages or None,
            output_dir=output_dir,
        )
        return CodeLayoutPayload(
            processed=processed,
            files=[
                CodeFileLayoutPayload(
                    path=file_layout.path,
                    lines=[
                        CodeLineBoxPayload(
                            line_no=line.line_no,
                            page=line.page,
                            bbox=line.bbox,
                        )
                        for line in file_layout.lines
                    ],
                    # #5 精修行映射：sidecar 已算好，透传给前端放大镜做行号换算
                    # （rewrite/repair 增删行后，缺此映射悬停会放大错行）。
                    line_map=list(file_layout.line_map),
                )
                for file_layout in code_layout.files
            ],
        )

    async with manager.storage.local_workspace(prefix) as workspace:
        payload = await finish_before_cancel(asyncio.to_thread(_load, workspace))
    if payload is None:
        raise ApiBusinessError(
            APIErrorCode.CODE_LAYOUT_NOT_FOUND, 404, "代码版面数据不存在",
        )
    return payload


@router.head(
    "/tasks/{task_id}/processed-image",
    include_in_schema=False,
    dependencies=[Depends(_check_document_delivery)],
)
@router.get("/tasks/{task_id}/processed-image",
            dependencies=[Depends(_check_document_delivery)])
async def get_processed_image(
    task_id: str,
    name: str,
    doc_dir: str = "",
) -> FileResponse:
    """按来源页读取几何引用绑定的 OCR 底图，供前端在相同像素坐标叠加版面框。

    画布任务使用本轮权威引用核对来源与处理图，旧任务按其既有的目录约定读取。
    """
    manager = _get_manager()
    task = manager.get_task(task_id)
    if task is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    # name 必须是单层原图基名（无目录分隔/穿越）→ 400。doc_dir 的穿越/绝对守卫下沉到
    # _find_processed_image → _resolve_doc_dir_target（非法 doc_dir → 无匹配 → 404，
    # 与 /layout、/code-layout 同口径），不在此重复一份词法校验。
    if not is_page_filename(name):
        raise ApiBusinessError(
            APIErrorCode.INVALID_FILENAME, 400, "非法文件名",
        )

    variants = _processed_source_variants(task)
    prefix = await _require_nonempty_output_prefix(
        manager,
        task.output_dir,
        APIErrorCode.IMAGE_NOT_FOUND,
        "处理图不存在",
    )
    async with manager.storage.local_workspace(prefix) as workspace:
        target = await finish_before_cancel(asyncio.to_thread(
            _find_processed_image,
            str(workspace),
            doc_dir,
            name,
            variants,
        ))
        if target is None:
            raise ApiBusinessError(
                APIErrorCode.IMAGE_NOT_FOUND, 404, "处理图不存在",
            )
        try:
            target_relative = target.relative_to(workspace)
            target_key = _storage_key(
                prefix,
                PurePosixPath(*target_relative.parts).as_posix(),
            )
        except (StorageKeyInvalidError, ValueError) as exc:
            raise ApiBusinessError(
                APIErrorCode.IMAGE_NOT_FOUND, 404, "处理图不存在",
            ) from exc
    try:
        _require_storage_child(manager, prefix, target_key)
        if not await manager.storage.exists(target_key):
            raise ApiBusinessError(
                APIErrorCode.IMAGE_NOT_FOUND, 404, "处理图不存在",
            )
        response_path = manager.storage.path_for_key(target_key)
    except (StorageKeyInvalidError, StorageKeyNotFoundError) as exc:
        raise ApiBusinessError(
            APIErrorCode.IMAGE_NOT_FOUND, 404, "处理图不存在",
        ) from exc

    return FileResponse(path=response_path)


# ── 任务管理操作 ──────────────────────────────────────


@router.post("/tasks/{task_id}/cancel", response_model=ActionResponse)
async def cancel_task(task_id: str) -> ActionResponse:
    """取消运行中的任务"""
    manager = _get_manager()
    result = await manager.cancel_task(task_id)

    if result is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    if result:
        raise ApiBusinessError(
            APIErrorCode.TASK_ACTION_CONFLICT, 409, result,
            params={"reason": result},
        )

    return ActionResponse(
        task_id=task_id,
        message="任务已取消",
    )


@router.delete("/tasks/{task_id}", response_model=ActionResponse)
async def delete_task(task_id: str) -> ActionResponse:
    """删除任务及其产物"""
    manager = _get_manager()
    result = await manager.delete_task(task_id)

    if result is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )

    if result:
        raise ApiBusinessError(
            APIErrorCode.TASK_ACTION_CONFLICT, 409, result,
            params={"reason": result},
        )

    return ActionResponse(
        task_id=task_id,
        message="任务及产物已删除",
    )


@router.post("/tasks/cleanup", response_model=TaskCleanupResponse)
async def cleanup_tasks(req: TaskCleanupRequest) -> TaskCleanupResponse:
    """批量清理指定状态的任务（仅允许 completed / failed）。

    对 100+ 历史任务场景，逐个调用 DELETE /tasks/{id} 会产生大量往返，
    此接口一次性清理并返回汇总结果。
    """
    allowed = {"completed", "failed"}
    invalid = [s for s in req.statuses if s not in allowed]
    if invalid:
        raise ApiBusinessError(
            APIErrorCode.CLEANUP_STATUSES_INVALID, 400,
            f"仅允许清理终态任务（completed / failed），非法状态: {invalid}",
            params={"invalid": invalid},
        )
    if not req.statuses:
        raise ApiBusinessError(
            APIErrorCode.CLEANUP_STATUSES_EMPTY, 400, "statuses 不能为空",
        )

    manager = _get_manager()
    deleted_ids, errors = await manager.cleanup_tasks(req.statuses)
    return TaskCleanupResponse(
        deleted=len(deleted_ids),
        failed=len(errors),
        deleted_ids=deleted_ids,
        errors=[f"{tid}: {msg}" for tid, msg in errors],
    )


async def _recover_task(task_id: str, *, resume: bool) -> ActionResponse:
    """只恢复一次配置，预检通过后才允许清理缓存和登记任务。"""
    manager = _get_manager()

    async def check(
        task: Task, code: CodeRestoreConfig | None, ppt: PowerPointRestoreConfig | None,
    ) -> None:
        defaults = manager.pipeline.config
        await _guard_input_kind(
            task.image_dir, defaults.pdf, private=(task.pii or defaults.pii).enable,
        )
        await _guard_task_ocr(
            task.image_dir, manager.rebind_ocr_for_runtime(task.ocr) or defaults.ocr,
            code or defaults.code, ppt or defaults.ppt,
        )
        await _revalidate_reused_api_base(task.llm)

    action = manager.resume_task if resume else manager.retry_task
    try:
        result = await action(task_id, check=check)
    except OutputDirectoryBusyError as exc:
        raise _ownership_conflict(exc) from exc
    if result is None:
        raise ApiBusinessError(
            APIErrorCode.TASK_NOT_FOUND, 404, "任务不存在",
        )
    if isinstance(result, str):
        raise ApiBusinessError(
            APIErrorCode.TASK_ACTION_CONFLICT, 409, result,
            params={"reason": result},
        )
    bg = asyncio.create_task(
        manager.run_task(result.task_id), name=f"run-task-{result.task_id}",
    )
    try:
        manager.register_running_task(result.task_id, bg)
    except BaseException:
        bg.cancel()
        raise
    return ActionResponse(
        task_id=result.task_id,
        message="已创建续跑任务" if resume else "已创建重试任务",
    )


@router.post("/tasks/{task_id}/retry", response_model=ActionResponse)
async def retry_task(task_id: str) -> ActionResponse:
    """重试失败的任务，从头处理并写入新目录。"""
    return await _recover_task(task_id, resume=False)


@router.post("/tasks/{task_id}/resume", response_model=ActionResponse)
async def resume_task(task_id: str) -> ActionResponse:
    """续跑失败的任务，复用原输出目录中经核验的 OCR 缓存。"""
    return await _recover_task(task_id, resume=True)


# ── 文件系统浏览 ────────────────────────────────────────


_IMAGE_COUNT_CAP = 9999
_PAGE_SIZE_MAX = 100  # 任务列表分页上限（防止单次拉取过大结果）
_STAGE_FILES_MAX = 5000  # 单次服务器侧文件暂存最大数量（防止滥用/超时）

# 服务器浏览 / stage 可选输入文件扩展名：图片 + PDF + PPTX，与本地上传
# upload._ALLOWED_EXTENSIONS 同口径（源图预览/裁剪仍用窄口径 _IMAGE_EXTS）。
_BROWSE_FILE_EXTS = _IMAGE_EXTS | {".pdf", ".pptx"}


def _count_top_images(dir_path: Path) -> int | None:
    """浅扫描目录，统计顶层图片文件数；不可读返回 None。

    达到 _IMAGE_COUNT_CAP 后停止并返回该上限值（前端可展示 "9999+"）。
    """
    import os

    count = 0
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                try:
                    if not entry.is_file(follow_symlinks=True):
                        continue
                except OSError:
                    continue
                ext = Path(entry.name).suffix.lower()
                if ext in _IMAGE_EXTS:
                    count += 1
                    if count >= _IMAGE_COUNT_CAP:
                        return _IMAGE_COUNT_CAP
    except (PermissionError, OSError):
        return None
    return count


def _build_dir_entry(child: Path, with_files: bool) -> DirEntry | None:
    """将目录项转换为 DirEntry；跳过返回 None。

    with_files=True 时目录条目额外携带 image_count（顶层图片数预览），
    并列出图片 / PDF 文件（_BROWSE_FILE_EXTS，与本地上传同口径）。
    """
    try:
        if child.is_dir():
            image_count = _count_top_images(child) if with_files else None
            return DirEntry(
                name=child.name, is_dir=True, image_count=image_count,
            )
        if with_files and child.is_file():
            if child.suffix.lower() not in _BROWSE_FILE_EXTS:
                return None
            try:
                size: int | None = child.stat().st_size
            except OSError:
                size = None
            return DirEntry(name=child.name, is_dir=False, size_bytes=size)
    except PermissionError:
        return None
    return None


def _scan_dir(p: str, with_files: bool) -> BrowseDirsResponse:
    """同步扫描目录。"""
    target = Path(p).expanduser().resolve()
    if not target.is_dir():
        raise ApiBusinessError(
            APIErrorCode.BROWSE_NOT_DIR, 400,
            f"路径不是目录: {target}",
            params={"path": str(target)},
        )

    try:
        children = sorted(target.iterdir(), key=lambda x: x.name.lower())
    except PermissionError:
        raise ApiBusinessError(  # noqa: B904
            APIErrorCode.BROWSE_PERMISSION_DENIED, 403,
            f"无权限访问: {target}",
            params={"path": str(target)},
        )

    entries: list[DirEntry] = []
    for child in children:
        if child.name.startswith("."):
            continue
        entry = _build_dir_entry(child, with_files)
        if entry is not None:
            entries.append(entry)

    parent = str(target.parent) if target.parent != target else None
    return BrowseDirsResponse(
        path=str(target), parent=parent, entries=entries,
    )


@router.get("/filesystem/dirs", response_model=BrowseDirsResponse)
async def browse_dirs(
    path: str = "~", include_files: bool = False,
) -> BrowseDirsResponse:
    """列出指定路径下的子目录和（可选）文件，供前端来源选择器使用。

    - path 为 "~" 时展开为用户主目录
    - 默认仅列出目录；include_files=True 时额外返回图片 / PDF 文件
      （_BROWSE_FILE_EXTS，与本地上传同口径）
    - 不可读的目录/文件跳过（不报错）
    """
    return await asyncio.to_thread(_scan_dir, path, include_files)


# ── 服务器源 stage（将已有文件聚合为 image_dir）──────────
#
# 设计：用户在服务器文件浏览器中多选一批图片后，调用本接口，
# 后端在 tempfile.mkdtemp() 目录中为每个文件创建符号链接，返回
# 临时目录路径作为 image_dir，可直接传给 create_task。
# 文件名冲突时追加数字后缀防止覆盖。


def _resolve_stage_path(raw: str) -> Path:
    """校验单个 stage 路径：绝对、可解析、普通文件、图片或 PDF 扩展名。"""
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise ApiBusinessError(
            APIErrorCode.STAGE_PATH_NOT_ABSOLUTE, 400,
            f"路径必须为绝对路径: {raw}",
            params={"path": raw},
        )
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ApiBusinessError(  # noqa: B904
            APIErrorCode.STAGE_PATH_UNRESOLVABLE, 400,
            f"路径无法解析: {raw} ({exc})",
            params={"path": raw, "reason": str(exc)},
        )
    if not real.is_file():
        raise ApiBusinessError(
            APIErrorCode.STAGE_PATH_NOT_FILE, 400,
            f"不是普通文件: {real}",
            params={"path": str(real)},
        )
    if real.suffix.lower() not in _BROWSE_FILE_EXTS:
        raise ApiBusinessError(
            APIErrorCode.STAGE_PATH_BAD_EXT, 400,
            f"不支持的文件类型: {real}",
            params={"path": str(real)},
        )
    return real


def _allocate_link_name(base: str, used: set[str]) -> str:
    """为 symlink 分配唯一文件名，冲突时追加 _1/_2/... 后缀。"""
    if base not in used:
        return base
    stem, ext = Path(base).stem, Path(base).suffix
    idx = 1
    while True:
        candidate = f"{stem}_{idx}{ext}"
        if candidate not in used:
            return candidate
        idx += 1


def _stage_files(raw_paths: list[str]) -> StageServerSourceResponse:
    """同步执行文件校验 + 符号链接创建。"""
    import shutil
    import tempfile

    resolved = [_resolve_stage_path(raw) for raw in raw_paths]

    # 图片 / PDF / PPTX 三类互斥：与上传层闸一、建任务闸二对称，混合在此早拒，
    # 避免先 stage 出临时目录、再被 create_task 闸二（_has_mixed_input）打回。
    kinds: set[str] = set()
    for p in resolved:
        ext = p.suffix.lower()
        if ext in _IMAGE_EXTS:
            kinds.add("image")
        elif ext == ".pdf":
            kinds.add("pdf")
        elif ext == ".pptx":
            kinds.add("pptx")
    if len(kinds) > 1:
        raise ApiBusinessError(
            APIErrorCode.MODE_CONFLICT, 400,
            "一批输入要么全是图片、要么全是 PDF、要么全是 PPTX，不可混合",
        )

    stage_dir = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX))
    used_names: set[str] = set()
    try:
        for src in resolved:
            name = _allocate_link_name(src.name, used_names)
            used_names.add(name)
            (stage_dir / name).symlink_to(src)
        register_links(stage_dir, used_names)
    except (OSError, ValueError, RuntimeError) as exc:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise ApiBusinessError(
            APIErrorCode.STAGE_SYMLINK_FAILED, 500, "服务器输入链接创建或登记失败",
            params={"path": str(stage_dir), "reason": type(exc).__name__},
        ) from exc

    logger.info(
        "服务器源 stage 完成: %d 个文件 → %s",
        len(resolved), stage_dir,
    )
    return StageServerSourceResponse(
        image_dir=str(stage_dir),
        file_count=len(resolved),
    )


@router.post("/sources/server", response_model=StageServerSourceResponse)
async def stage_server_source(
    req: StageServerSourceRequest,
) -> StageServerSourceResponse:
    """将服务器上已有文件 stage 为可作为 image_dir 使用的临时目录。

    - 每个路径必须绝对、存在、为普通文件、扩展名在 _IMAGE_EXTS 内
    - 服务端创建 /tmp/docrestore_src_xxx 目录，为每个文件创建符号链接
    - 返回临时目录路径，调用方使用后自行管理生命周期（不自动清理）
    """
    if not req.paths:
        raise ApiBusinessError(
            APIErrorCode.STAGE_PATHS_EMPTY, 400, "paths 不能为空",
        )
    if len(req.paths) > _STAGE_FILES_MAX:
        raise ApiBusinessError(
            APIErrorCode.STAGE_TOO_MANY_FILES, 400,
            f"单次最多 {_STAGE_FILES_MAX} 个文件",
            params={"max": _STAGE_FILES_MAX},
        )

    return await asyncio.to_thread(_stage_files, req.paths)


# ── OCR 引擎预热 ──────────────────────────────────────────


def _get_engine_manager(request: Request) -> EngineManager:
    """从 app.state 获取 EngineManager 实例。"""
    em: EngineManager | None = getattr(request.app.state, "engine_manager", None)
    if em is None:
        raise ApiBusinessError(
            APIErrorCode.ENGINE_MANAGER_NOT_INITIALIZED, 500,
            "EngineManager 未初始化",
        )
    return em


@router.get("/ocr/status", response_model=OCRStatusResponse)
async def get_ocr_status(request: Request) -> OCRStatusResponse:
    """查询当前 OCR 引擎状态。"""
    em = _get_engine_manager(request)
    ocr_config = em.current_config
    default_ocr = em.default_config
    return OCRStatusResponse(
        current_model=em.current_model,
        default_model=default_ocr.model,
        available_providers=_available_ocr_providers(default_ocr),
        current_gpu=em.current_gpu,
        current_gpu_name=em.current_gpu_name,
        is_ready=em.is_ready,
        is_switching=em.is_switching,
        degraded_reason=em.degraded_reason,
        ocr_acceleration_profile=ocr_config.ocr_acceleration_profile,
        resolved_ocr_acceleration_profile=(
            ocr_config.resolved_ocr_acceleration_profile
        ),
        ocr_acceleration_reason=ocr_config.ocr_acceleration_reason,
        paddle_pipeline=ocr_config.paddle_pipeline,
        default_paddle_pipeline=default_ocr.paddle_pipeline,
        paddle_use_doc_unwarping=ocr_config.paddle_use_doc_unwarping,
        ocr_batch_size=ocr_config.ocr_batch_size,
        ocr_cpu_threads=ocr_config.ocr_cpu_threads,
        gpu_memory_utilization=ocr_config.gpu_memory_utilization,
        max_model_len=ocr_config.max_model_len,
        max_tokens=ocr_config.max_tokens,
        paddle_server_backend_config=ocr_config.paddle_server_backend_config,
    )


@router.get("/ner/status", response_model=NERStatusResponse)
async def get_ner_status(request: Request) -> NERStatusResponse:
    """本地 NER 可用性探测（不加载模型）。前端开人名/机构名脱敏时拉取。"""
    pii_cfg = _get_manager().pipeline.config.pii
    spacy_installed, installed, missing = probe_availability(pii_cfg.ner_models)
    return NERStatusResponse(
        available=spacy_installed and bool(installed),
        setup_available=not bool(
            getattr(request.app.state, "production", False),
        ),
        spacy_installed=spacy_installed,
        configured_models=list(pii_cfg.ner_models),
        installed_models=installed,
        missing_models=missing,
    )


def _get_ner_setup(request: Request) -> NERSetupManager:
    """从 app.state 获取 NERSetupManager（lifespan 注入）。"""
    mgr: NERSetupManager | None = getattr(
        request.app.state, "ner_setup", None,
    )
    if mgr is None:
        raise HTTPException(status_code=500, detail="NER 安装管理器未初始化")
    return mgr


def _guard_ner_setup_available(request: Request) -> None:
    """不可变 production 制品不得启动或轮询运行时安装。"""
    if not bool(getattr(request.app.state, "production", False)):
        return
    raise ApiBusinessError(
        APIErrorCode.NER_SETUP_UNAVAILABLE,
        409,
        "production runtime 为不可变制品，NER 依赖必须在构建时安装",
    )


@router.post("/ner/setup", response_model=NERSetupStatusResponse)
async def start_ner_setup(request: Request) -> NERSetupStatusResponse:
    """一键安装本地 NER 环境（spaCy + 模型，装进当前 venv）。

    单任务串行：已有安装在跑 → 409。模型集取服务端配置 ``pii.ner_models``（白名单），
    pip / spacy download 幂等（已装跳过）。进度轮询 ``GET /ner/setup/status``。
    """
    _guard_ner_setup_available(request)
    mgr = _get_ner_setup(request)
    pii_cfg = _get_manager().pipeline.config.pii
    try:
        started = await mgr.start(pii_cfg.ner_models)
    except ValueError as exc:
        raise ApiBusinessError(
            APIErrorCode.NER_SETUP_INVALID_MODEL, 400, str(exc),
        ) from exc
    if not started:
        raise ApiBusinessError(
            APIErrorCode.NER_SETUP_IN_PROGRESS, 409,
            "本地 NER 环境安装已在进行中，请等待完成",
        )
    return NERSetupStatusResponse.model_validate(mgr.status())


@router.get("/ner/setup/status", response_model=NERSetupStatusResponse)
async def get_ner_setup_status(request: Request) -> NERSetupStatusResponse:
    """轮询本地 NER 环境安装进度（state / log / error）。"""
    _guard_ner_setup_available(request)
    return NERSetupStatusResponse.model_validate(
        _get_ner_setup(request).status(),
    )


@router.get("/gpus", response_model=GPUListResponse)
async def list_available_gpus() -> GPUListResponse:
    """枚举系统可见的 GPU + 推荐索引。

    前端据此渲染"GPU 选择"下拉；"自动"项默认 value="" 交给后端的
    `pick_best_gpu()`。GPU 探测不抢 gpu_lock，允许并发调用。
    """
    gpus = await asyncio.to_thread(list_gpus)
    return GPUListResponse(
        gpus=[
            GPUInfoResponse(
                index=g.index,
                name=g.name,
                memory_total_mb=g.memory_total_mb,
                memory_free_mb=g.memory_free_mb,
                compute_capability=g.compute_capability,
            )
            for g in gpus
        ],
        recommended=pick_best_gpu(gpus),
    )


@router.post("/ocr/warmup")
async def warmup_ocr_engine(
    req: OCRWarmupRequest,
    request: Request,
) -> dict[str, str]:
    """预加载指定 OCR 引擎（后台异步，立即返回）。"""
    em = _get_engine_manager(request)
    manager = _get_manager()

    # gpu_id=None 先落地成推荐值，便于 is_ready 匹配和日志可读
    target_gpu = req.gpu_id or pick_best_gpu() or "0"

    # 用服务端默认值补齐未传字段，再校验最终生效配置。无效组合必须在
    # ready/switching 快速返回前 fail-fast，不能因当前状态掩盖错误请求。
    default_ocr = em.default_config
    effective_model = default_ocr.model if req.model is None else req.model
    update: dict[str, object] = {
        "model": effective_model,
        "gpu_id": target_gpu,
    }
    if req.paddle_pipeline is not None:
        update["paddle_pipeline"] = req.paddle_pipeline
    if req.paddle_use_doc_unwarping is not None:
        update["paddle_use_doc_unwarping"] = (
            req.paddle_use_doc_unwarping
        )
    warmup_config = default_ocr.model_copy(update=update)
    _guard_paddle_doc_unwarping(warmup_config)
    _guard_ocr_provider_available(warmup_config)

    # 已匹配且就绪 → 直接返回
    if (
        em.is_ready
        and em.current_model == effective_model
        and em.current_gpu == target_gpu
        and em.current_config.paddle_pipeline
        == warmup_config.paddle_pipeline
        and em.current_config.paddle_use_doc_unwarping
        == warmup_config.paddle_use_doc_unwarping
    ):
        return {"status": "ready", "message": "引擎已就绪"}

    # 正在切换 → 返回 switching 状态
    if em.is_switching:
        return {"status": "switching", "message": "引擎正在切换中"}

    async def _do_warmup() -> None:
        """后台执行引擎预热。"""
        try:
            await em.ensure(warmup_config)
            logger.info(
                "OCR 引擎预热完成: %s (GPU %s, pipeline=%s, UVDoc=%s)",
                effective_model, target_gpu, warmup_config.paddle_pipeline,
                warmup_config.paddle_use_doc_unwarping,
            )
        except asyncio.CancelledError:
            # 应用 shutdown 时 TaskManager 会 cancel 所有后台任务
            logger.info("OCR 引擎预热被取消")
            raise
        except Exception as exc:
            if warmup_config.production_runtime:
                logger.warning(
                    "OCR 引擎预热失败: %s",
                    stable_failure_summary("OCR_WARMUP_FAILED", exc),
                )
            else:
                logger.warning("OCR 引擎预热失败", exc_info=True)

    # 通过 TaskManager 统一追踪，shutdown 时 cancel + gather
    manager.spawn_background(_do_warmup(), name=f"ocr-warmup-{effective_model}")
    return {"status": "accepted", "message": "引擎预热已开始"}
