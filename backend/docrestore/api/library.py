# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""仅在显式启用后挂载的个人资料库工作台。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote

from fastapi import (
    APIRouter, Body, Depends, Form, Header, Query, Request, Response, UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from starlette.types import Receive, Scope, Send
from collections.abc import Callable, Coroutine
from typing import Any

from docrestore.api.auth import is_auth_required, require_auth
from docrestore.api.routes import _is_loopback_client
from docrestore.library import (
    admission, backup, cleanup, jobs, removals, sources, stage_views,
)
from docrestore.library.contracts import LibraryError, Principal
from docrestore.library.decisions import Key
from docrestore.library.journal import Id
from docrestore.library.selection import Approval, Choice
from docrestore.library.staging import Group, Submission, reserve
from docrestore.library.candidate import Policy
from docrestore.library.store import Store
from docrestore.library.text import InputOrigin, upload
from docrestore.utils.async_lifecycle import finish_before_cancel


class LibraryRoute(APIRoute):
    """避免默认校验响应回显正文、绝对路径或提交字段。"""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        # 读和停读覆盖实际 ASGI 交付。写请求先解析正文，避免慢上传占用交付锁。
        store: Store | None = getattr(scope["app"].state, "library", None)
        if store and (
            scope["method"] in {"GET", "DELETE"} or self.name == "export_stage"
        ):
            async with store.delivery:
                await super().handle(scope, receive, send)
        else:
            await super().handle(scope, receive, send)

    def get_route_handler(self) -> Callable[
        [Request], Coroutine[Any, Any, Response]  # FastAPI 的协程发送类型
    ]:
        handler = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                response = _error("LIBRARY_INVALID_REQUEST", 422)
            except LibraryError as exc:
                response = _error(exc.code, exc.status)
            except (OSError, sqlite3.Error, ValidationError):
                response = _error("LIBRARY_STORAGE_INVALID", 503)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response

        return guarded


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"code": code, "detail": code, "params": {}},
    )


router = APIRouter(route_class=LibraryRoute, dependencies=[Depends(require_auth)])


@dataclass(frozen=True)
class Workspace:
    store: Store
    principal: Principal


def workspace(request: Request) -> Workspace:
    if not is_auth_required():
        raise LibraryError("LIBRARY_UNAVAILABLE", 503)
    store: Store = request.app.state.library
    principal = Principal(store.id, "owner", local=_is_loopback_client(request))
    return Workspace(store, principal)


Session = Annotated[Workspace, Depends(workspace)]


@router.get("/libraries")
async def libraries(session: Session) -> dict[str, object]:
    metadata = await session.store.run(session.store.metadata, session.principal)
    return {"libraries": [metadata]}


@router.post("/staged-uploads", status_code=201)
async def staged_upload(
    session: Session, file: UploadFile,
    origin: Annotated[InputOrigin, Form()] = "unknown",
    processing_policy: Annotated[str, Form()] = "{}",
    encoding: Annotated[str | None, Form(max_length=32)] = None,
) -> dict[str, str]:
    try:
        policy = Policy.model_validate_json(processing_policy)
    except ValidationError:
        raise LibraryError("LIBRARY_INVALID_REQUEST", 422) from None
    if file.size is None or not file.filename:
        raise LibraryError("UNSUPPORTED_INPUT", 422)
    return await session.store.run(
        upload, session.store, session.principal, file.file, file.size,
        file.filename, origin, policy, encoding,
    )


OptionalKey = Annotated[Key | None, Header(alias="Idempotency-Key")]


def attachment(output: stage_views.Download) -> Response:
    disposition = "attachment; filename*=UTF-8''" + quote(output.filename, safe="")
    return Response(output.payload, media_type="application/octet-stream",
                    headers={"Content-Disposition": disposition})


@router.post("/staged-documents", status_code=202)
async def submit_stage(
    request: Request, session: Session,
    body: Annotated[Submission, Body(discriminator="kind")],
    key: OptionalKey = None,
) -> dict[str, str]:
    async def register() -> str:
        store = session.store
        operation = await store.run(reserve, store, session.principal, body, key)
        store.preparations.enqueue(operation, getattr(request.app.state,
                                                      "task_manager", None))
        return operation

    return {"operation_id": await finish_before_cancel(register())}


@router.get("/staged-documents")
async def list_stages(
    session: Session, group: Group, cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict[str, object]:
    return await session.store.run(
        stage_views.operations, session.store, session.principal, group, cursor, limit,
    )


@router.get("/operations/{operation}")
async def operation_info(operation: str, session: Session) -> dict[str, object]:
    removal = await session.store.run(
        removals.lookup, session.store, session.principal, operation,
    )
    if removal:
        return removal
    return await session.store.run(
        stage_views.operation_info, session.store, session.principal, operation,
    )


@router.delete("/operations/{operation}", status_code=204)
async def dismiss_operation(operation: str, session: Session) -> Response:
    await session.store.run(
        stage_views.dismiss, session.store, session.principal, operation,
    )
    return Response(status_code=204)


@router.post("/operations/{operation}/cleanup")
async def retry_cleanup(operation: str, session: Session) -> dict[str, object]:
    if await session.store.run(
        removals.lookup, session.store, session.principal, operation,
    ):
        return await session.store.run(
            removals.retry, session.store, session.principal, operation,
        )
    return await session.store.run(
        cleanup.retry, session.store, session.principal, operation,
    )


@router.get("/staged-documents/{stage}")
async def preview(stage: str, session: Session) -> dict[str, object]:
    return await session.store.run(
        stage_views.preview, session.store, session.principal, stage,
    )


@router.get("/staged-documents/{stage}/assets/{ref}")
async def read_asset(stage: str, ref: str, session: Session) -> Response:
    return attachment(await session.store.run(
        stage_views.asset, session.store, session.principal, stage, ref,
    ))


@router.post("/staged-documents/{stage}/exports")
async def export_stage(
    stage: str, session: Session, key: OptionalKey = None,
) -> Response:
    return attachment(await session.store.run(
        stage_views.export, session.store, session.principal, stage, key,
    ))


@router.delete("/staged-documents/{stage}")
async def discard(
    stage: str, session: Session, key: OptionalKey = None,
) -> dict[str, object]:
    return await session.store.run(
        cleanup.discard, session.store, session.principal, stage, key,
    )


@router.post("/staged-documents/{stage}/comparison")
async def comparison(
    stage: str, session: Session, body: Choice,
) -> dict[str, object]:
    return await session.store.run(
        admission.compare, session.store, session.principal, stage, body,
    )


RequiredKey = Annotated[Key, Header(alias="Idempotency-Key")]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.post("/staged-documents/{stage}/library-import")
async def library_import(
    request: Request, session: Session, stage: str, body: Approval, key: RequiredKey,
) -> dict[str, object]:
    async with session.store.delivery:
        return await admission.admit(
            session.store, session.principal,
            getattr(request.app.state, "task_manager", None), stage, body, key,
        )


@router.get("/libraries/{library}/entries")
async def entries(
    library: str, session: Session, cursor: str | None = None, limit: PageSize = 25,
) -> dict[str, object]:
    return await session.store.run(
        sources.entries, session.store, session.principal, library, cursor, limit,
    )


@router.get("/sources/{source}")
async def source_info(source: str, session: Session) -> dict[str, object]:
    return await session.store.run(
        sources.info, session.store, session.principal, source,
    )


@router.get("/sources/{source}/revisions/{revision}/blocks")
async def read_blocks(
    source: str, revision: str, session: Session, block_id: str | None = None,
    cursor: str | None = None, limit: PageSize = 25,
) -> dict[str, object]:
    return await session.store.run(
        sources.blocks, session.store, session.principal, source, revision,
        block_id, cursor, limit,
    )


@router.get("/sources/{source}/revisions/{revision}/assets/{ref}")
async def revision_asset(
    source: str, revision: str, ref: str, role: sources.AssetRole, session: Session,
) -> Response:
    return attachment(await session.store.run(
        sources.asset, session.store, session.principal, source, revision, ref, role,
    ))


@router.get("/libraries/{library}/removals")
async def pending_removals(library: str, session: Session) -> dict[str, object]:
    return await session.store.run(
        removals.pending, session.store, session.principal, library,
    )


@router.delete("/sources/{source}")
async def delete_source(
    source: Id, session: Session, expected_revision_id: Id, key: RequiredKey,
    response: Response,
) -> dict[str, object]:
    result = await session.store.run(
        removals.delete, session.store, session.principal, source,
        expected_revision_id, key,
    )
    if result["state"] != "deleted":
        response.status_code = 202
    return result


@router.post("/sources/{source}/reindex")
async def reindex(
    source: Id, session: Session, body: jobs.Reindex, key: RequiredKey,
) -> dict[str, object]:
    return await session.store.run(
        jobs.reindex, session.store, session.principal, source, body, key,
    )


@router.post("/libraries/{library}/backups", status_code=201)
async def backup_library(
    library: Id, session: Session, body: backup.BackupRequest,
) -> dict[str, object]:
    session.principal.require(library, write=True)
    manifest = await session.store.run(
        backup.create, session.store, session.principal, body,
    )
    return {
        "backup_id": manifest.backup_id,
        "checkpoint": manifest.checkpoint.sequence,
        "sources": manifest.counts["sources"],
        "revisions": manifest.counts["revisions"],
        "objects": len(manifest.objects),
    }
