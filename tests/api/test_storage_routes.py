# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""API 任务产物路由的 Storage 调用点回归（#10）。"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from httpx import AsyncClient, Response
from PIL import Image

from docrestore.api import routes
from docrestore.api.errors import ApiBusinessError
from docrestore.api.schemas import CreateTaskRequest
from docrestore.api.upload import (
    UploadRuntime,
    UploadSession,
    cleanup_expired_sessions,
)
from docrestore.models import PipelineResult, PipelineWarning
from docrestore.output.code_layout_sidecar import (
    CodeFileLayout,
    CodeLayout,
    CodeLineBox,
    write_code_layout,
)
from docrestore.output.layout_sidecar import (
    DocLayout,
    LayoutBlock,
    LayoutPage,
    write_doc_layout,
)
from docrestore.pipeline.task_manager import Task, TaskStatus
from docrestore.storage.base import StorageArea, make_key
from docrestore.storage.local import LocalFileSystemStorage


class RecordingStorage(LocalFileSystemStorage):
    """记录路由使用的 Storage 方法与 key，不改变本地实现行为。"""

    def __init__(self, roots: dict[StorageArea, Path]) -> None:
        super().__init__(roots)
        self.calls: list[tuple[str, str]] = []

    def _record(self, method: str, value: str) -> None:
        self.calls.append((method, value))

    def path_for_key(self, key: str) -> Path:
        self._record("path_for_key", key)
        return super().path_for_key(key)

    def key_for_path(self, area: StorageArea, path: Path) -> str:
        self._record("key_for_path", str(path))
        return super().key_for_path(area, path)

    async def put(self, key: str, data: bytes | Path) -> None:
        self._record("put", key)
        await super().put(key, data)

    async def get_bytes(self, key: str) -> bytes:
        self._record("get_bytes", key)
        return await super().get_bytes(key)

    async def exists(self, key: str) -> bool:
        self._record("exists", key)
        return await super().exists(key)

    async def list_keys(self, prefix: str) -> list[str]:
        self._record("list_keys", prefix)
        return await super().list_keys(prefix)

    @asynccontextmanager
    async def local_workspace(self, prefix: str) -> AsyncIterator[Path]:
        self._record("local_workspace", prefix)
        async with super().local_workspace(prefix) as workspace:
            yield workspace

    async def absorb(self, local_dir: Path, prefix: str) -> None:
        self._record("absorb", prefix)
        await super().absorb(local_dir, prefix)


@pytest.fixture(autouse=True)
def _inline_asyncio_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """本文件关注调用边界；同步执行线程任务，避免测试依赖 executor 时序。"""

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)


def _install_storage(tmp_path: Path) -> tuple[RecordingStorage, Path]:
    """把当前 API fixture 的 manager 换成带记录能力的应用级 Storage。"""
    assert routes._task_manager is not None
    outputs = tmp_path / "outputs"
    storage = RecordingStorage(
        {
            StorageArea.OUTPUTS: outputs,
            StorageArea.UPLOADS: tmp_path / "uploads",
        }
    )
    routes._task_manager._storage = storage
    return storage, outputs


def _inject_task(
    task_id: str,
    output_dir: Path,
    *,
    image_dir: Path | None = None,
    results: list[PipelineResult] | None = None,
) -> Task:
    """注入一个完成态任务，并按需附上产物结果。"""
    assert routes._task_manager is not None
    task = Task(
        task_id=task_id,
        status=TaskStatus.COMPLETED,
        image_dir=str(image_dir or output_dir / "sources"),
        output_dir=str(output_dir),
    )
    task.results = results or []
    routes._task_manager._tasks[task_id] = task
    return task


def _assert_call(
    storage: RecordingStorage,
    method: str,
    value: str,
) -> None:
    assert (method, value) in storage.calls


def _write_code_outputs(output_dir: Path) -> None:
    """生成代码对象、两类版面 sidecar 与质量报告。"""
    source = output_dir / "files" / "src" / "main.py"
    source.parent.mkdir(parents=True)
    source.write_text("print('old')\n", encoding="utf-8")
    (output_dir / "files-index.json").write_text(
        json.dumps(
            [
                {
                    "path": "src/main.py",
                    "language": "python",
                    "line_count": 1,
                    "line_no_range": [1, 1],
                }
            ]
        ),
        encoding="utf-8",
    )
    (output_dir / ".quality_report.json").write_text(
        json.dumps(
            {
                "summary": {"total": 1},
                "issues": [{"code": "sample"}],
            }
        ),
        encoding="utf-8",
    )
    write_doc_layout(
        output_dir,
        DocLayout(
            pages=[
                LayoutPage(
                    filename="page.png",
                    image_size=(100, 80),
                    blocks=[LayoutBlock((1, 2, 90, 70), "text", "正文")],
                )
            ]
        ),
    )
    write_code_layout(
        output_dir,
        CodeLayout(
            files=[
                CodeFileLayout(
                    path="src/main.py",
                    lines=[CodeLineBox(1, "page.col0", (1, 2, 90, 20))],
                )
            ]
        ),
    )


@pytest.mark.asyncio
async def test_code_edit_retires_diagnostics_for_previous_bytes(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    _, outputs = _install_storage(tmp_path)
    folder = outputs / "code-task"
    _write_code_outputs(folder)
    _inject_task("edited", folder, results=[PipelineResult(
        folder / "document.md", "",
        warnings=[PipelineWarning("code_files_summary", {"files": 1})],
    )])
    index = folder / "files-index.json"
    entry, = json.loads(index.read_bytes())
    entry.update(
        compile_status="failed", compile_error="old syntax", compile_failing_lines=[1],
        compile_syntax_errors=1, diagnostic={"status": "syntax_dirty"},
        flags=["code.merge.line_disagreement"],
        quality={"severity": "warn", "risk_codes": ["code.diagnostic.syntax_dirty"]},
    )
    index.write_text(json.dumps([entry]))
    base = "/api/v1/tasks/edited/"
    saved = await api_client.put(
        base + "files/src/main.py", json={"content": "print('new')\n"},
    )
    assert saved.status_code == 200
    response = await api_client.get(base + "files-index")
    assert response.status_code == 200
    updated, = response.json()
    assert updated == json.loads(index.read_bytes())[0]
    assert not any(k == "diagnostic" or k.startswith("compile_") for k in updated)
    assert updated["flags"] == entry["flags"]
    assert "code.diagnostic.syntax_dirty" not in json.dumps(updated)


@pytest.mark.asyncio
async def test_object_and_workspace_routes_use_storage(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """files/code/diagnostics/quality/layout 均走对应 Storage 边界。"""
    storage, outputs = _install_storage(tmp_path)
    output_dir = outputs / "code-task"
    _write_code_outputs(output_dir)
    _inject_task("storage-code", output_dir, results=[PipelineResult(
        output_dir / "document.md", "",
        warnings=[PipelineWarning("code_files_summary", {"files": 1})],
    )])
    prefix = "outputs/code-task"

    storage.calls.clear()
    index = await api_client.get("/api/v1/tasks/storage-code/files-index")
    assert index.status_code == 200
    _assert_call(storage, "get_bytes", f"{prefix}/files-index.json")

    storage.calls.clear()
    source = await api_client.get(
        "/api/v1/tasks/storage-code/files/src/main.py",
    )
    assert source.status_code == 200
    assert source.text == "print('old')\n"
    _assert_call(storage, "exists", f"{prefix}/files/src/main.py")
    _assert_call(storage, "get_bytes", f"{prefix}/files/src/main.py")

    previous = output_dir / "files" / "previous.py"
    previous.write_text("previous")
    stale_url = "/api/v1/tasks/storage-code/files/previous.py"
    stale = await api_client.get(stale_url)
    overwrite = await api_client.put(stale_url, json={"content": "other"})
    draft = await api_client.post(
        "/api/v1/tasks/storage-code/code-diagnostics",
        json={"file_path": "previous.py", "content": "other"},
    )
    assert [r.status_code for r in (stale, overwrite, draft)] == [404, 404, 404]
    assert previous.read_text() == "previous"

    storage.calls.clear()
    diagnostic = await api_client.post(
        "/api/v1/tasks/storage-code/code-diagnostics",
        json={
            "file_path": "src/main.py",
            "content": "print('draft')\n",
        },
    )
    assert diagnostic.status_code == 200
    assert diagnostic.json()["language"] == "python"
    _assert_call(storage, "get_bytes", f"{prefix}/files-index.json")
    _assert_call(storage, "local_workspace", prefix)

    storage.calls.clear()
    code_layout_url = "/api/v1/tasks/storage-code/code-layout"
    assert (await api_client.get(code_layout_url)).status_code == 200
    _assert_call(storage, "local_workspace", prefix)

    storage.calls.clear()
    updated = await api_client.put(
        "/api/v1/tasks/storage-code/files/src/main.py",
        json={"content": "print('new')\nprint('line 2')\n"},
    )
    assert updated.status_code == 200
    _assert_call(storage, "put", f"{prefix}/files/src/main.py")
    _assert_call(storage, "get_bytes", f"{prefix}/files-index.json")
    _assert_call(storage, "put", f"{prefix}/files-index.json")
    assert (output_dir / "files" / "src" / "main.py").read_text(
        encoding="utf-8"
    ) == "print('new')\nprint('line 2')\n"

    storage.calls.clear()
    quality = await api_client.get("/api/v1/tasks/storage-code/quality")
    assert quality.status_code == 200
    assert quality.json()["summary"]["total"] == 1
    _assert_call(storage, "list_keys", prefix)
    _assert_call(storage, "get_bytes", f"{prefix}/.quality_report.json")

    storage.calls.clear()
    layout = await api_client.get("/api/v1/tasks/storage-code/layout")
    assert layout.status_code == 200
    _assert_call(storage, "local_workspace", prefix)

    storage.calls.clear()
    # 保存已替换正文，唯一一份旧行框失效。
    assert (await api_client.get(code_layout_url)).status_code == 404
    _assert_call(storage, "local_workspace", prefix)


def _assert_file_headers(response: Response) -> None:
    """断言 Starlette FileResponse 的缓存/断点续传元信息。"""
    headers = response.headers
    assert headers["etag"]
    assert headers["last-modified"]
    assert headers["accept-ranges"] == "bytes"


@pytest.mark.asyncio
async def test_delivery_routes_use_workspace_and_file_bridge(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """asset/处理图/result.json/download 覆盖本地路径桥与短工作区。"""
    storage, outputs = _install_storage(tmp_path)
    output_dir = outputs / "doc-task"
    output_dir.mkdir(parents=True)
    markdown = "# Storage route\n\n正文。\n"
    document = output_dir / "document.md"
    document.write_text(markdown, encoding="utf-8")
    processed = output_dir / ".ocr_processed" / "page_ocr.png"
    processed.parent.mkdir()
    processed.write_bytes(b"processed-image")
    write_doc_layout(
        output_dir,
        DocLayout(
            pages=[
                LayoutPage(
                    filename="page.png",
                    image_size=(100, 80),
                    blocks=[LayoutBlock((1, 2, 90, 70), "text", "正文")],
                )
            ]
        ),
    )
    _inject_task(
        "storage-doc",
        output_dir,
        results=[
            PipelineResult(
                output_path=document,
                markdown=markdown,
                doc_dir="",
            )
        ],
    )
    prefix = "outputs/doc-task"

    for method in ("GET", "HEAD"):
        storage.calls.clear()
        asset = await api_client.request(
            method,
            "/api/v1/tasks/storage-doc/assets/document.md",
        )
        assert asset.status_code == 200
        _assert_file_headers(asset)
        if method == "HEAD":
            assert asset.content == b""
        _assert_call(storage, "exists", f"{prefix}/document.md")
        _assert_call(storage, "path_for_key", f"{prefix}/document.md")

    storage.calls.clear()
    ranged = await api_client.get(
        "/api/v1/tasks/storage-doc/assets/document.md",
        headers={"Range": "bytes=0-3"},
    )
    assert ranged.status_code == 206
    assert ranged.content == document.read_bytes()[:4]
    assert ranged.headers["content-range"].startswith("bytes 0-3/")

    for method in ("GET", "HEAD"):
        storage.calls.clear()
        image = await api_client.request(
            method,
            "/api/v1/tasks/storage-doc/processed-image",
            params={"name": "page.png"},
        )
        assert image.status_code == 200
        _assert_file_headers(image)
        if method == "HEAD":
            assert image.content == b""
        _assert_call(storage, "local_workspace", prefix)
        _assert_call(
            storage,
            "path_for_key",
            f"{prefix}/.ocr_processed/page_ocr.png",
        )

    processed_range = await api_client.get(
        "/api/v1/tasks/storage-doc/processed-image",
        params={"name": "page.png"},
        headers={"Range": "bytes=0-0"},
    )
    assert processed_range.status_code == 206
    assert processed_range.content == b"p"
    assert processed_range.headers["content-range"].startswith("bytes 0-0/")

    storage.calls.clear()
    result = await api_client.get(
        "/api/v1/tasks/storage-doc/result.json",
    )
    assert result.status_code == 200
    assert result.json()["document"]["markdown"] == markdown
    _assert_call(storage, "local_workspace", prefix)

    storage.calls.clear()
    download = await api_client.get(
        "/api/v1/tasks/storage-doc/download",
        params={"formats": "json"},
    )
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert {"document.md", "document.json"} <= set(archive.namelist())
    _assert_call(storage, "exists", f"{prefix}/document.md")
    _assert_call(storage, "local_workspace", prefix)
    _assert_call(storage, "absorb", prefix)


@pytest.mark.asyncio
async def test_crop_and_source_readers_stay_outside_storage(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """crop/source 的四个 image_dir 读取入口继续直接读受控源目录。"""
    storage, outputs = _install_storage(tmp_path)
    image_dir = tmp_path / "source-images"
    image_dir.mkdir()
    source = image_dir / "page.png"
    Image.new("RGB", (16, 12), "white").save(source)
    _inject_task(
        "storage-source",
        outputs / "source-task",
        image_dir=image_dir,
    )
    storage.calls.clear()

    for suggest in (True, False):
        detected = await api_client.post(
            "/api/v1/crop/detect",
            json={"image_dir": str(image_dir), "suggest": suggest},
        )
        assert detected.status_code == 200
        assert detected.json()["images"] == [{
            "name": "page.png", "width": 16, "height": 12, "box": None,
        }]

    crop_image = await api_client.get(
        "/api/v1/crop/image",
        params={"image_dir": str(image_dir), "name": "page.png"},
    )
    assert crop_image.status_code == 200

    listing = await api_client.get(
        "/api/v1/tasks/storage-source/source-images",
    )
    assert listing.status_code == 200
    assert listing.json()["images"] == ["page.png"]

    source_image = await api_client.get(
        "/api/v1/tasks/storage-source/source-images/page.png",
    )
    assert source_image.status_code == 200
    assert storage.calls == []


@pytest.mark.asyncio
async def test_read_workspaces_do_not_create_missing_output_dir(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """只读工作区端点在 prefix 不存在时应 404，且不得因 local_workspace 建目录。"""
    storage, outputs = _install_storage(tmp_path)
    output_dir = outputs / "missing-task"
    document = output_dir / "document.md"
    _inject_task(
        "storage-missing",
        output_dir,
        results=[PipelineResult(
            output_path=document,
            markdown="",
            doc_dir="",
        )],
    )

    requests = [
        ("/api/v1/tasks/storage-missing/result.json", None),
        ("/api/v1/tasks/storage-missing/layout", None),
        ("/api/v1/tasks/storage-missing/code-layout", None),
        (
            "/api/v1/tasks/storage-missing/processed-image",
            {"name": "page.png"},
        ),
    ]
    for url, params in requests:
        storage.calls.clear()
        response = await api_client.get(url, params=params)
        assert response.status_code == 404
        assert not output_dir.exists()
        assert not any(
            method == "local_workspace"
            for method, _value in storage.calls
        )


@pytest.mark.asyncio
async def test_sibling_symlinks_cannot_cross_task_prefix(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """受管 outputs 内的叶子/目录 symlink 也不能越过当前任务 prefix。"""
    storage, outputs = _install_storage(tmp_path)
    task_output = outputs / "task-a"
    sibling_output = outputs / "task-b"
    task_output.mkdir(parents=True)
    sibling_files = sibling_output / "files"
    sibling_files.mkdir(parents=True)
    sibling_document = sibling_output / "document.md"
    sibling_document.write_text("sibling secret", encoding="utf-8")
    sibling_source = sibling_files / "main.py"
    sibling_source.write_text("print('unchanged')\n", encoding="utf-8")
    write_doc_layout(sibling_output, DocLayout(pages=[LayoutPage(
        filename="page.png",
        image_size=(10, 10),
        blocks=[LayoutBlock((0, 0, 5, 5), "text", "secret")],
    )]))
    write_code_layout(sibling_output, CodeLayout(files=[CodeFileLayout(
        path="main.py",
        lines=[CodeLineBox(1, "page.col0", (0, 0, 5, 5))],
    )]))

    (task_output / "document.md").symlink_to(sibling_document)
    (task_output / ".layout.json").symlink_to(
        sibling_output / ".layout.json",
    )
    (task_output / ".code_layout.json").symlink_to(
        sibling_output / ".code_layout.json",
    )
    (task_output / "files").symlink_to(
        sibling_files,
        target_is_directory=True,
    )
    (task_output / "files-index.json").write_text(
        json.dumps([{"path": "main.py", "language": "python"}]),
        encoding="utf-8",
    )
    _inject_task("storage-symlink", task_output)

    asset = await api_client.get(
        "/api/v1/tasks/storage-symlink/assets/document.md",
    )
    assert asset.status_code == 404

    update = await api_client.put(
        "/api/v1/tasks/storage-symlink/files/main.py",
        json={"content": "print('overwritten')\n"},
    )
    assert update.status_code == 404
    assert sibling_source.read_text(encoding="utf-8") == "print('unchanged')\n"

    layout = await api_client.get(
        "/api/v1/tasks/storage-symlink/layout",
    )
    code_layout = await api_client.get(
        "/api/v1/tasks/storage-symlink/code-layout",
    )
    assert layout.status_code == 404
    assert code_layout.status_code == 404


@pytest.mark.asyncio
async def test_download_skips_unsafe_doc_dirs_and_symlink_assets(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """ZIP 只消费已验证 doc_dir，且不跟随 subtree 内的 symlink。"""
    storage, outputs = _install_storage(tmp_path)
    output_dir = outputs / "download-a"
    sibling_dir = outputs / "download-b"
    images_dir = output_dir / "images"
    images_dir.mkdir(parents=True)
    sibling_dir.mkdir(parents=True)
    document = output_dir / "document.md"
    document.write_text("# safe\n", encoding="utf-8")
    sibling_document = sibling_dir / "document.md"
    sibling_document.write_text("# sibling secret\n", encoding="utf-8")
    (images_dir / "leak.md").symlink_to(sibling_document)
    _inject_task(
        "storage-download-safe",
        output_dir,
        results=[
            PipelineResult(
                output_path=document,
                markdown="# safe\n",
                doc_dir="",
            ),
            PipelineResult(
                output_path=sibling_document,
                markdown="# sibling secret\n",
                doc_dir="../download-b",
            ),
        ],
    )

    response = await api_client.get(
        "/api/v1/tasks/storage-download-safe/download",
    )
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        assert "document.md" in names
        assert "images/leak.md" not in names
        assert not any(".." in Path(name).parts for name in names)
        assert b"sibling secret" not in response.content


@pytest.mark.asyncio
async def test_code_backslash_paths_keep_not_found_semantics(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """Storage 禁止的反斜杠路径应在 API validator 映射成既有 404。"""
    _storage, outputs = _install_storage(tmp_path)
    output_dir = outputs / "code-backslash"
    _write_code_outputs(output_dir)
    _inject_task("storage-backslash", output_dir)

    get_response = await api_client.get(
        "/api/v1/tasks/storage-backslash/files/foo%5Cbar.py",
    )
    put_response = await api_client.put(
        "/api/v1/tasks/storage-backslash/files/foo%5Cbar.py",
        json={"content": "bad"},
    )
    diagnostic_response = await api_client.post(
        "/api/v1/tasks/storage-backslash/code-diagnostics",
        json={"file_path": "foo\\bar.py", "content": "bad"},
    )
    assert {
        get_response.status_code,
        put_response.status_code,
        diagnostic_response.status_code,
    } == {404}


@pytest.mark.asyncio
async def test_create_maps_output_delete_race_to_conflict(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """显式 output_dir 正被删除时，创建端点稳定映射现有 409 业务语义。"""
    storage, outputs = _install_storage(tmp_path)
    image_dir = tmp_path / "empty-source"
    image_dir.mkdir()
    output_dir = outputs / "deleting"
    assert routes._task_manager is not None
    routes._task_manager._deleting_output_prefixes.add(
        storage.key_for_path(StorageArea.OUTPUTS, output_dir),
    )

    response = await api_client.post(
        "/api/v1/tasks",
        json={
            "image_dir": str(image_dir),
            "output_dir": str(output_dir),
        },
    )
    assert response.status_code == 409
    assert "输出目录正被其它操作占用" in response.json()["detail"]


@pytest.mark.asyncio
async def test_create_task_reserves_matching_upload_source(
    api_client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /tasks 必须在上传引用 reservation 内完成输入检查与任务登记。"""
    _storage, _outputs = _install_storage(tmp_path)
    image_dir = tmp_path / "source"
    image_dir.mkdir()
    observed: list[str] = []

    @asynccontextmanager
    async def recording_reservation(
        _runtime: UploadRuntime,
        source: str,
    ) -> AsyncIterator[None]:
        observed.append(source)
        yield

    monkeypatch.setattr(
        routes,
        "reserve_upload_reference",
        recording_reservation,
    )

    response = await api_client.post(
        "/api/v1/tasks",
        json={"image_dir": str(image_dir)},
    )

    assert response.status_code == 200
    assert observed == [str(image_dir)]


@pytest.mark.asyncio
async def test_ttl_cleanup_wins_before_task_claim_returns_404(
    api_client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TTL 先锁定并删除上传目录时，随后 POST /tasks 不得登记或重建输入。"""
    del api_client  # fixture 负责安装真实 TaskManager
    storage, _outputs = _install_storage(tmp_path)
    assert routes._task_manager is not None
    manager = routes._task_manager
    prefix = make_key(StorageArea.UPLOADS, "claim-cleanup-first")
    upload_dir = storage.path_for_key(prefix)
    upload_dir.mkdir(parents=True)
    (upload_dir / "a.jpg").write_bytes(b"source")
    expired = datetime.now() - timedelta(hours=2)
    session = UploadSession(
        session_id="cleanup-first",
        prefix=prefix,
        upload_dir=upload_dir,
        created_at=expired,
        last_activity=expired,
    )
    runtime = UploadRuntime(storage, {session.session_id: session})
    app = FastAPI()
    app.state.upload_runtime = runtime
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/tasks",
            "headers": [],
            "app": app,
        },
    )

    original_delete_prefix = storage.delete_prefix
    delete_started = asyncio.Event()
    allow_delete = asyncio.Event()
    delete_calls = 0

    async def blocked_delete_prefix(key_prefix: str) -> int:
        nonlocal delete_calls
        delete_calls += 1
        delete_started.set()
        await allow_delete.wait()
        return await original_delete_prefix(key_prefix)

    monkeypatch.setattr(storage, "delete_prefix", blocked_delete_prefix)
    cleanup_task = asyncio.create_task(
        cleanup_expired_sessions(
            runtime,
            manager.collect_referenced_image_dirs,
        ),
    )
    await asyncio.wait_for(delete_started.wait(), timeout=1)
    task_ids_before = set(manager._tasks)  # noqa: SLF001
    create_operation = asyncio.create_task(
        routes.create_task(
            CreateTaskRequest(image_dir=str(upload_dir)),
            request,
        ),
    )
    await asyncio.sleep(0)
    assert not create_operation.done()

    allow_delete.set()
    await cleanup_task
    with pytest.raises(ApiBusinessError) as exc_info:
        await create_operation

    assert exc_info.value.status_code == 404
    assert set(manager._tasks) == task_ids_before  # noqa: SLF001
    assert delete_calls == 1
    assert session.session_id not in runtime.sessions
    assert not upload_dir.exists()


@pytest.mark.asyncio
async def test_output_prefix_symlink_loop_maps_to_not_found(
    api_client: AsyncClient,
    tmp_path: Path,
) -> None:
    """损坏 output_dir 的 resolve 异常按资源不存在处理，不漏成 500。"""
    _storage, outputs = _install_storage(tmp_path)
    loop = outputs / "loop"
    outputs.mkdir(parents=True)
    loop.symlink_to(loop, target_is_directory=True)
    _inject_task("storage-loop", loop)

    response = await api_client.get(
        "/api/v1/tasks/storage-loop/assets/document.md",
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_quality_storage_io_error_is_not_reported_as_empty(
    api_client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storage I/O 故障必须上抛，不能伪装成 ``200 total=0``。"""
    storage, outputs = _install_storage(tmp_path)
    output_dir = outputs / "quality-io-error"
    output_dir.mkdir(parents=True)
    (output_dir / ".quality_report.json").write_text(
        '{"summary": {"total": 1}, "issues": []}',
        encoding="utf-8",
    )
    _inject_task("storage-quality-io", output_dir)

    async def fail_read(_key: str) -> bytes:
        raise OSError("injected quality read failure")

    monkeypatch.setattr(storage, "get_bytes", fail_read)

    with pytest.raises(OSError, match="injected quality read failure"):
        await api_client.get("/api/v1/tasks/storage-quality-io/quality")
