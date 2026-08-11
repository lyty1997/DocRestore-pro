# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""生产运行时 readiness 与同源 SPA 接线。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Protocol, cast
from urllib.parse import unquote

from fastapi import APIRouter
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send


class RuntimeSnapshotProvider(Protocol):
    """readiness 只依赖状态快照，不绑定 runtime 实现类。"""

    def snapshot(self) -> object:
        """返回可 JSON 序列化的当前运行时快照。"""


def create_runtime_router(
    runtime_context: RuntimeSnapshotProvider,
) -> APIRouter:
    """创建绑定到单个 runtime context 的 readiness 路由。"""
    runtime_router = APIRouter()

    @runtime_router.get("/runtime/readiness", include_in_schema=False)
    async def readiness() -> JSONResponse:
        payload = jsonable_encoder(runtime_context.snapshot())
        if not isinstance(payload, dict):
            raise RuntimeError("runtime snapshot 必须编码为 JSON object")
        status_value = payload.get("status")
        status_code = 200 if status_value == "ready" else 503
        return JSONResponse(status_code=status_code, content=payload)

    return runtime_router


_BACKEND_ROUTE_ROOTS = frozenset({"api", "docs", "redoc"})
_FRONTEND_ASSET_ROOTS = frozenset({"assets", "static"})


def _get_route_path(scope: Scope) -> str:
    """返回扣除 ASGI mount root_path 后的请求路径。"""
    path = cast(str, scope["path"])
    root_path = cast(str, scope.get("root_path", ""))
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if len(path) > len(root_path) and path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


def _route_parts(path: str) -> tuple[str, ...]:
    """把 URL path 拆成不含空段的 POSIX 路径段。"""
    return tuple(part for part in path.replace("\\", "/").split("/") if part)


def _is_backend_path(path: str) -> bool:
    """未知后端 URL 不得被 SPA fallback 伪装成成功。"""
    parts = _route_parts(path)
    if not parts:
        return False
    return parts[0] in _BACKEND_ROUTE_ROOTS or parts[0] == "openapi.json"


def _is_unsafe_path(scope: Scope) -> bool:
    """在 StaticFiles 归一化前拒绝 traversal 与反斜杠路径。"""
    raw_path = scope.get("raw_path", b"")
    try:
        decoded_raw = unquote(raw_path.decode("ascii"))
    except UnicodeDecodeError:
        return True
    route_path = _get_route_path(scope)
    decoded_route = unquote(route_path)
    if "\x00" in decoded_raw or "\x00" in decoded_route:
        return True
    if "\\" in decoded_raw or "\\" in decoded_route:
        return True
    return ".." in _route_parts(decoded_raw) or ".." in _route_parts(decoded_route)


class ProductionSPA(StaticFiles):
    """只对真正的前端路由回退 ``index.html`` 的静态 ASGI 应用。"""

    def __init__(self, directory: Path) -> None:
        try:
            root = directory.resolve(strict=True)
        except OSError as exc:
            raise RuntimeError("生产 frontend 目录不存在或不可访问") from exc
        if not root.is_dir():
            raise RuntimeError("生产 frontend 路径不是目录")

        index_path = root / "index.html"
        try:
            resolved_index = index_path.resolve(strict=True)
        except OSError as exc:
            raise RuntimeError("生产 frontend 缺少 index.html") from exc
        if not resolved_index.is_file() or not resolved_index.is_relative_to(root):
            raise RuntimeError("生产 frontend 的 index.html 无效或越界")

        self._root = root
        self._index_path = resolved_index
        super().__init__(directory=root, html=False, follow_symlink=False)

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            raise RuntimeError("ProductionSPA 只接受 HTTP/WebSocket scope")
        if _is_unsafe_path(scope):
            await Response(status_code=404)(scope, receive, send)
            return
        await super().__call__(scope, receive, send)

    async def get_response(self, path: str, scope: Scope) -> Response:
        """优先静态文件；仅无扩展名前端路由回退到 index。"""
        route_path = _get_route_path(scope).lstrip("/")
        if _is_backend_path(route_path):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise

        parts = _route_parts(route_path)
        if parts and parts[0] in _FRONTEND_ASSET_ROOTS:
            return Response(status_code=404)
        if any(part.startswith(".") for part in parts):
            return Response(status_code=404)
        if PurePosixPath(route_path).suffix:
            return Response(status_code=404)

        candidate = self._root.joinpath(*parts)
        try:
            resolved_candidate = candidate.resolve(strict=False)
        except OSError:
            return Response(status_code=404)
        if not resolved_candidate.is_relative_to(self._root):
            return Response(status_code=404)

        stat_result = self._index_path.stat()
        return self.file_response(self._index_path, stat_result, scope)


def snapshot_provider(value: object) -> RuntimeSnapshotProvider:
    """在装配边界收窄鸭子类型，错误尽早暴露。"""
    snapshot = getattr(value, "snapshot", None)
    if not callable(snapshot):
        raise RuntimeError("runtime_context 缺少可调用的 snapshot()")
    return cast(RuntimeSnapshotProvider, value)


def snapshot_mapping(provider: RuntimeSnapshotProvider) -> Mapping[str, object]:
    """供轻量调用方读取并校验状态；不改变 context。"""
    payload = jsonable_encoder(provider.snapshot())
    if not isinstance(payload, dict):
        raise RuntimeError("runtime snapshot 必须编码为 JSON object")
    return cast(Mapping[str, object], payload)
