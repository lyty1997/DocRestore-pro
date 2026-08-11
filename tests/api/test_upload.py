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

"""文件上传 API 测试"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.datastructures import UploadFile as StarletteUploadFile

from docrestore.api.upload import (
    UploadRuntime,
    UploadSession,
    _SESSION_TTL_SECONDS,
    cleanup_all_sessions,
    cleanup_expired_sessions,
    reserve_upload_reference,
    upload_router,
)
from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import TaskManager
from docrestore.storage.base import StorageArea, make_key
from docrestore.storage.local import LocalFileSystemStorage


class RecordingLocalFileSystemStorage(LocalFileSystemStorage):
    """记录上传边界调用，并可按 prefix 注入删除失败。"""

    def __init__(self, roots: dict[StorageArea, Path]) -> None:
        super().__init__(roots)
        self.workspace_prefixes: list[str] = []
        self.absorbed_prefixes: list[str] = []
        self.path_keys: list[str] = []
        self.deleted_keys: list[str] = []
        self.deleted_prefixes: list[str] = []
        self.fail_delete_prefixes: set[str] = set()

    def path_for_key(self, key: str) -> Path:
        self.path_keys.append(key)
        return super().path_for_key(key)

    @asynccontextmanager
    async def local_workspace(
        self,
        prefix: str,
    ) -> AsyncIterator[Path]:
        self.workspace_prefixes.append(prefix)
        async with super().local_workspace(prefix) as path:
            yield path

    async def absorb(self, local_dir: Path, prefix: str) -> None:
        self.absorbed_prefixes.append(prefix)
        await super().absorb(local_dir, prefix)

    async def delete(self, key: str) -> None:
        self.deleted_keys.append(key)
        await super().delete(key)

    async def delete_prefix(self, prefix: str) -> int:
        self.deleted_prefixes.append(prefix)
        if prefix in self.fail_delete_prefixes:
            raise OSError(f"注入 delete_prefix 失败: {prefix}")
        return await super().delete_prefix(prefix)


def _make_runtime(
    root: Path,
    *,
    recording: bool = False,
) -> UploadRuntime:
    """创建根目录隔离的本地上传运行时。"""
    roots = {
        StorageArea.OUTPUTS: root / "outputs",
        StorageArea.UPLOADS: root / "uploads",
    }
    for path in roots.values():
        path.mkdir(parents=True)
    storage = (
        RecordingLocalFileSystemStorage(roots)
        if recording
        else LocalFileSystemStorage(roots)
    )
    return UploadRuntime(storage)


@asynccontextmanager
async def _runtime_client(
    runtime: UploadRuntime,
) -> AsyncIterator[AsyncClient]:
    """给指定 runtime 建一个最小上传应用客户端。"""
    app = FastAPI()
    app.state.upload_runtime = runtime
    app.include_router(upload_router, prefix="/api/v1")
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        yield client


@pytest.fixture
def upload_runtime(tmp_path: Path) -> UploadRuntime:
    """每个测试独占 Storage 与会话表。"""
    return _make_runtime(tmp_path / "runtime")


@pytest.fixture
async def api_client(
    upload_runtime: UploadRuntime,
) -> AsyncIterator[AsyncClient]:
    """只装上传路由的测试应用，显式挂应用级 runtime。"""
    async with _runtime_client(upload_runtime) as client:
        yield client
    await cleanup_all_sessions(upload_runtime)


async def _seed_session(
    runtime: UploadRuntime,
    sid: str,
    *,
    filename: str = "a.jpg",
    content: bytes = b"x",
    created_at: datetime | None = None,
    last_activity: datetime | None = None,
    active_uploads: int = 0,
) -> UploadSession:
    """在 runtime 的 uploads 根内创建一条真实会话及对象。"""
    prefix = make_key(StorageArea.UPLOADS, f"docrestore_test_{sid}")
    async with runtime.storage.local_workspace(prefix) as upload_dir:
        await runtime.storage.put(
            make_key(
                StorageArea.UPLOADS,
                f"docrestore_test_{sid}",
                filename,
            ),
            content,
        )
        await runtime.storage.absorb(upload_dir, prefix)
    session = UploadSession(
        session_id=sid,
        prefix=prefix,
        upload_dir=upload_dir,
        created_at=created_at or datetime.now(),
        last_activity=last_activity or datetime.now(),
        active_uploads=active_uploads,
    )
    runtime.sessions[sid] = session
    return session


class TestUpload:
    """上传流程测试"""

    @pytest.mark.asyncio
    async def test_create_session(self, api_client: AsyncClient) -> None:
        """POST /uploads 创建上传会话"""
        resp = await api_client.post("/api/v1/uploads")
        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"].startswith("upl_")
        assert data["max_file_size_mb"] > 0
        assert len(data["allowed_extensions"]) > 0

    @pytest.mark.asyncio
    async def test_upload_valid_file(self, api_client: AsyncClient) -> None:
        """上传有效图片文件"""
        # 创建会话
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        # 上传文件
        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("test.jpg", b"fake-image-data", "image/jpeg"))],
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"] == sid
        assert len(data["uploaded"]) == 1
        assert data["total_uploaded"] == 1
        assert len(data["failed"]) == 0

    @pytest.mark.asyncio
    async def test_upload_invalid_extension_rejected(
        self, api_client: AsyncClient
    ) -> None:
        """上传不支持的扩展名文件应失败"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        # .pdf 已是合法输入（Epic A），用 .txt 验证无效扩展名仍被拒
        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("doc.txt", b"fake-text", "text/plain"))],
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["uploaded"]) == 0
        assert "doc.txt" in data["failed"]

    @pytest.mark.asyncio
    async def test_upload_mixed_files(self, api_client: AsyncClient) -> None:
        """混合上传：有效和无效文件"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[
                ("files", ("a.png", b"png-data", "image/png")),
                ("files", ("b.txt", b"text-data", "text/plain")),
                ("files", ("c.jpg", b"jpg-data", "image/jpeg")),
            ],
        )
        data = resp.json()
        assert len(data["uploaded"]) == 2
        assert data["total_uploaded"] == 2
        assert "b.txt" in data["failed"]

    @pytest.mark.asyncio
    async def test_complete_upload(self, api_client: AsyncClient) -> None:
        """完成上传会话返回 image_dir"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("img.jpg", b"data", "image/jpeg"))],
        )

        resp = await api_client.post(f"/api/v1/uploads/{sid}/complete")
        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"] == sid
        assert data["file_count"] == 1
        assert data["total_size_bytes"] > 0
        assert len(data["image_dir"]) > 0

    @pytest.mark.asyncio
    async def test_complete_empty_session_rejected(
        self, api_client: AsyncClient
    ) -> None:
        """空会话不可完成"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        resp = await api_client.post(f"/api/v1/uploads/{sid}/complete")
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_upload_to_completed_session_rejected(
        self, api_client: AsyncClient
    ) -> None:
        """已完成会话不可再上传"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("img.jpg", b"data", "image/jpeg"))],
        )
        await api_client.post(f"/api/v1/uploads/{sid}/complete")

        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("img2.jpg", b"data2", "image/jpeg"))],
        )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_complete_waits_for_queued_upload(
        self,
        api_client: AsyncClient,
        upload_runtime: UploadRuntime,
    ) -> None:
        """complete 与 upload 共用锁，响应中的计数必须包含先排队的上传。"""
        response = await api_client.post("/api/v1/uploads")
        sid = response.json()["session_id"]
        await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("first.jpg", b"first", "image/jpeg"))],
        )
        session = upload_runtime.sessions[sid]

        await session.lock.acquire()
        try:
            uploading = asyncio.create_task(
                api_client.post(
                    f"/api/v1/uploads/{sid}/files",
                    files=[
                        ("files", ("second.jpg", b"second", "image/jpeg")),
                    ],
                ),
            )
            for _ in range(100):
                if session.active_uploads == 1:
                    break
                await asyncio.sleep(0)
            assert session.active_uploads == 1

            completing = asyncio.create_task(
                api_client.post(f"/api/v1/uploads/{sid}/complete"),
            )
            await asyncio.sleep(0)
            assert not completing.done()
        finally:
            session.lock.release()

        upload_response, complete_response = await asyncio.gather(
            uploading,
            completing,
        )
        assert upload_response.status_code == 200
        assert complete_response.status_code == 200
        assert complete_response.json()["file_count"] == 2
        assert session.completed is True

    @pytest.mark.asyncio
    async def test_queued_upload_rechecks_completed_inside_lock(
        self,
        api_client: AsyncClient,
        upload_runtime: UploadRuntime,
    ) -> None:
        """排队期间会话若已完成，拿锁后必须拒绝，不能继续提交文件。"""
        response = await api_client.post("/api/v1/uploads")
        sid = response.json()["session_id"]
        session = upload_runtime.sessions[sid]

        await session.lock.acquire()
        try:
            uploading = asyncio.create_task(
                api_client.post(
                    f"/api/v1/uploads/{sid}/files",
                    files=[("files", ("late.jpg", b"late", "image/jpeg"))],
                ),
            )
            for _ in range(100):
                if session.active_uploads == 1:
                    break
                await asyncio.sleep(0)
            assert session.active_uploads == 1
            session.completed = True
        finally:
            session.lock.release()

        upload_response = await uploading
        assert upload_response.status_code == 400
        assert session.file_count == 0
        assert session.active_uploads == 0

    @pytest.mark.asyncio
    async def test_cancelled_upload_rolls_back_whole_uncommitted_batch(
        self,
        api_client: AsyncClient,
        upload_runtime: UploadRuntime,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """后一个文件取消时，前一个已写完但未登记的文件也必须回滚。"""
        response = await api_client.post("/api/v1/uploads")
        sid = response.json()["session_id"]
        await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("valid.jpg", b"valid", "image/jpeg"))],
        )
        session = upload_runtime.sessions[sid]
        original_read = StarletteUploadFile.read
        second_read_started = asyncio.Event()
        partial_reads = 0

        async def block_second_read(
            file: StarletteUploadFile,
            size: int = -1,
        ) -> bytes:
            nonlocal partial_reads
            chunk = await original_read(file, size)
            if file.filename != "partial.jpg":
                return chunk
            partial_reads += 1
            if partial_reads == 2:
                second_read_started.set()
                await asyncio.Future()
            return chunk

        monkeypatch.setattr(StarletteUploadFile, "read", block_second_read)
        uploading = asyncio.create_task(
            api_client.post(
                f"/api/v1/uploads/{sid}/files",
                files=[
                    (
                        "files",
                        (
                            "batch-complete.jpg",
                            b"batch-complete",
                            "image/jpeg",
                        ),
                    ),
                    (
                        "files",
                        (
                            "partial.jpg",
                            b"x" * (3 * 64 * 1024),
                            "image/jpeg",
                        ),
                    ),
                ],
            ),
        )
        await asyncio.wait_for(second_read_started.wait(), timeout=1)
        uploading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await uploading

        assert session.active_uploads == 0
        assert session.file_count == 1
        assert {record.filename for record in session.files.values()} == {
            "valid.jpg",
        }
        assert not (session.upload_dir / "batch-complete.jpg").exists()
        assert not (session.upload_dir / "partial.jpg").exists()

        completed = await api_client.post(
            f"/api/v1/uploads/{sid}/complete",
        )
        assert completed.status_code == 200
        assert completed.json()["file_count"] == 1

    @pytest.mark.asyncio
    async def test_upload_to_nonexistent_session(self, api_client: AsyncClient) -> None:
        """不存在的会话返回 404"""
        resp = await api_client.post(
            "/api/v1/uploads/upl_nonexistent/files",
            files=[("files", ("img.jpg", b"data", "image/jpeg"))],
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_complete_nonexistent_session(self, api_client: AsyncClient) -> None:
        """不存在的会话完成返回 404"""
        resp = await api_client.post("/api/v1/uploads/upl_nonexistent/complete")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_upload_with_directory_structure(
        self, api_client: AsyncClient
    ) -> None:
        """上传文件并指定相对路径，保留子目录结构"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        # httpx 混合 files + data 需要统一放 files 参数
        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[
                ("files", ("a.jpg", b"img-a", "image/jpeg")),
                ("files", ("b.jpg", b"img-b", "image/jpeg")),
                ("files", ("c.jpg", b"img-c", "image/jpeg")),
                ("paths", (None, "sub1/a.jpg")),
                ("paths", (None, "sub1/b.jpg")),
                ("paths", (None, "sub2/c.jpg")),
            ],
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_uploaded"] == 3
        # 返回的 uploaded 应包含子目录路径
        assert "sub1/a.jpg" in data["uploaded"]
        assert "sub2/c.jpg" in data["uploaded"]

        # 完成并检查目录结构
        resp = await api_client.post(f"/api/v1/uploads/{sid}/complete")
        assert resp.status_code == 200
        image_dir = resp.json()["image_dir"]

        upload_dir = Path(image_dir)
        assert (upload_dir / "sub1" / "a.jpg").exists()
        assert (upload_dir / "sub1" / "b.jpg").exists()
        assert (upload_dir / "sub2" / "c.jpg").exists()

    @pytest.mark.asyncio
    async def test_upload_paths_traversal_rejected(
        self,
        api_client: AsyncClient,
        upload_runtime: UploadRuntime,
    ) -> None:
        """路径穿越攻击应被拒绝，回退到安全文件名"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[
                ("files", ("evil.jpg", b"img-data", "image/jpeg")),
                ("paths", (None, "../../etc/evil.jpg")),
            ],
        )
        assert resp.status_code == 200
        data = resp.json()
        # 路径穿越被拒绝后回退到安全文件名
        assert data["total_uploaded"] == 1
        # 文件应保存在会话目录内，不会穿越
        session = upload_runtime.sessions[sid]
        for f in session.upload_dir.rglob("*"):
            if f.is_file():
                assert str(f).startswith(str(session.upload_dir))


class TestUploadSameNameConflict:
    """#21：同名文件冲突消解——不静默覆盖、不谎报成功、删其一不误伤另一。"""

    @pytest.mark.asyncio
    async def test_same_name_files_get_distinct_targets(
        self,
        api_client: AsyncClient,
        upload_runtime: UploadRuntime,
    ) -> None:
        """同一请求上传两张同名图片：两份内容各自完好、记录 relative_path 不同。"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]

        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[
                ("files", ("IMG_0001.jpg", b"first-photo", "image/jpeg")),
                ("files", ("IMG_0001.jpg", b"second-photo", "image/jpeg")),
            ],
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_uploaded"] == 2
        assert len(data["uploaded"]) == 2
        # 两条 uploaded 路径互不相同（第二份被消解为 IMG_0001_1.jpg）
        assert len(set(data["uploaded"])) == 2

        # 两份物理文件内容各自完好，无覆盖
        session = upload_runtime.sessions[sid]
        contents = {
            f.read_bytes() for f in session.upload_dir.rglob("*") if f.is_file()
        }
        assert contents == {b"first-photo", b"second-photo"}

        # 列表接口：两条记录 relative_path 不同
        listing = await api_client.get(f"/api/v1/uploads/{sid}/files")
        records = listing.json()["files"]
        assert len(records) == 2
        assert len({r["relative_path"] for r in records}) == 2

    @pytest.mark.asyncio
    async def test_delete_one_same_name_keeps_other(
        self,
        api_client: AsyncClient,
    ) -> None:
        """删除同名两文件之一，另一条记录内容仍可预览（不共享物理文件）。"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]
        await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[
                ("files", ("dup.jpg", b"content-A", "image/jpeg")),
                ("files", ("dup.jpg", b"content-B", "image/jpeg")),
            ],
        )
        listing = await api_client.get(f"/api/v1/uploads/{sid}/files")
        records = listing.json()["files"]
        assert len(records) == 2

        # 删除第一条，第二条仍可预览且内容完整（未被共享文件的 unlink 误伤）
        first_id = records[0]["file_id"]
        second_id = records[1]["file_id"]
        deleted = await api_client.delete(
            f"/api/v1/uploads/{sid}/files/{first_id}",
        )
        assert deleted.status_code == 200

        preview = await api_client.get(
            f"/api/v1/uploads/{sid}/files/{second_id}",
        )
        assert preview.status_code == 200
        assert preview.content in (b"content-A", b"content-B")

    @pytest.mark.asyncio
    async def test_same_name_across_requests_deduped(
        self,
        api_client: AsyncClient,
        upload_runtime: UploadRuntime,
    ) -> None:
        """跨请求同名：第二次上传同名文件被消解，不覆盖第一次的产物。"""
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]
        await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("x.jpg", b"req1", "image/jpeg"))],
        )
        await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[("files", ("x.jpg", b"req2", "image/jpeg"))],
        )
        session = upload_runtime.sessions[sid]
        contents = {
            f.read_bytes() for f in session.upload_dir.rglob("*") if f.is_file()
        }
        assert contents == {b"req1", b"req2"}
        assert session.file_count == 2

    @pytest.mark.asyncio
    async def test_oversized_second_same_name_preserves_first(
        self,
        api_client: AsyncClient,
        upload_runtime: UploadRuntime,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """加重变体：同名第二份超限被拒时，其 unlink 不得删掉第一份已成功文件。

        旧实现里两份解析到同一 target：第二份 open('wb') 先截断第一份，超限后 unlink
        再把它整份删掉。冲突消解后 target 互不相同，超限份只删自己的 target。
        """
        # 先建会话（此时上限仍是整数，create 响应校验通过）
        resp = await api_client.post("/api/v1/uploads")
        sid = resp.json()["session_id"]
        # 再把图片上限压到 ~52 字节，让小文件过、稍大文件超限（只影响本次上传路径）
        monkeypatch.setattr(
            "docrestore.api.upload._MAX_FILE_SIZE_MB",
            0.00005,
        )
        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[
                ("files", ("big.jpg", b"ok", "image/jpeg")),  # 2 字节，过
                ("files", ("big.jpg", b"x" * 200, "image/jpeg")),  # 200 字节，超限
            ],
        )
        data = resp.json()
        assert data["total_uploaded"] == 1
        assert "big.jpg" in data["failed"]
        # 第一份完好（旧代码会因共享 target 被 open('wb') 截断 + unlink 连带销毁）
        session = upload_runtime.sessions[sid]
        files = [f for f in session.upload_dir.rglob("*") if f.is_file()]
        assert len(files) == 1
        assert files[0].read_bytes() == b"ok"


class TestUploadStorageBoundary:
    """#10：应用级 runtime 与 Storage 调用边界。"""

    @pytest.mark.asyncio
    async def test_two_runtimes_isolate_sessions(
        self,
        tmp_path: Path,
    ) -> None:
        """两个 FastAPI app 即使挂同一 router，也不共享上传会话。"""
        runtime_a = _make_runtime(tmp_path / "a")
        runtime_b = _make_runtime(tmp_path / "b")
        try:
            async with (
                _runtime_client(runtime_a) as client_a,
                _runtime_client(runtime_b) as client_b,
            ):
                created = await client_a.post("/api/v1/uploads")
                sid = created.json()["session_id"]

                assert sid in runtime_a.sessions
                assert sid not in runtime_b.sessions
                foreign = await client_b.get(
                    f"/api/v1/uploads/{sid}/files",
                )
                assert foreign.status_code == 404
        finally:
            await cleanup_all_sessions(runtime_a)
            await cleanup_all_sessions(runtime_b)

    @pytest.mark.asyncio
    async def test_streaming_workspace_absorb_preview_and_delete(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """创建/上传走工作区+absorb，读取固定 64 KiB，预览和单删走 Storage。"""
        runtime = _make_runtime(tmp_path / "recording", recording=True)
        storage = runtime.storage
        assert isinstance(storage, RecordingLocalFileSystemStorage)

        read_sizes: list[int] = []
        original_read = StarletteUploadFile.read

        async def tracked_read(
            file: StarletteUploadFile,
            size: int = -1,
        ) -> bytes:
            read_sizes.append(size)
            return await original_read(file, size)

        monkeypatch.setattr(StarletteUploadFile, "read", tracked_read)
        payload = b"x" * (2 * 64 * 1024 + 17)
        try:
            async with _runtime_client(runtime) as client:
                created = await client.post("/api/v1/uploads")
                sid = created.json()["session_id"]
                session = runtime.sessions[sid]

                uploaded = await client.post(
                    f"/api/v1/uploads/{sid}/files",
                    files=[
                        ("files", ("large.jpg", payload, "image/jpeg")),
                    ],
                )
                assert uploaded.status_code == 200
                assert uploaded.json()["total_uploaded"] == 1
                assert read_sizes
                assert set(read_sizes) == {64 * 1024}

                assert storage.workspace_prefixes == [
                    session.prefix,
                    session.prefix,
                ]
                assert storage.absorbed_prefixes == [
                    session.prefix,
                    session.prefix,
                ]

                listing = await client.get(
                    f"/api/v1/uploads/{sid}/files",
                )
                file_id = listing.json()["files"][0]["file_id"]
                key = make_key(
                    StorageArea.UPLOADS,
                    session.prefix.removeprefix("uploads/"),
                    "large.jpg",
                )
                full_preview = await client.get(
                    f"/api/v1/uploads/{sid}/files/{file_id}",
                )
                assert full_preview.status_code == 200
                assert full_preview.content == payload
                assert full_preview.headers["accept-ranges"] == "bytes"
                assert "etag" in full_preview.headers
                assert "last-modified" in full_preview.headers

                head = await client.head(
                    f"/api/v1/uploads/{sid}/files/{file_id}",
                )
                assert head.status_code == 200
                assert head.content == b""
                assert head.headers["content-length"] == str(len(payload))
                assert head.headers["etag"] == full_preview.headers["etag"]
                assert (
                    head.headers["last-modified"]
                    == (full_preview.headers["last-modified"])
                )

                preview = await client.get(
                    f"/api/v1/uploads/{sid}/files/{file_id}",
                    headers={"Range": "bytes=0-0"},
                )
                assert preview.status_code == 206
                assert preview.content == b"x"
                assert preview.headers["content-range"] == (f"bytes 0-0/{len(payload)}")
                assert preview.headers["accept-ranges"] == "bytes"
                assert preview.headers["etag"] == full_preview.headers["etag"]
                assert key in storage.path_keys

                deleted = await client.delete(
                    f"/api/v1/uploads/{sid}/files/{file_id}",
                )
                assert deleted.status_code == 200
                assert key in storage.deleted_keys
                assert not await storage.exists(key)
        finally:
            await cleanup_all_sessions(runtime)

    @pytest.mark.asyncio
    async def test_delete_rechecks_completed_inside_lock(
        self,
        tmp_path: Path,
    ) -> None:
        """排队删除拿锁后若会话已完成，必须保留文件并返回 400。"""
        runtime = _make_runtime(tmp_path / "delete-complete")
        try:
            async with _runtime_client(runtime) as client:
                created = await client.post("/api/v1/uploads")
                sid = created.json()["session_id"]
                await client.post(
                    f"/api/v1/uploads/{sid}/files",
                    files=[("files", ("keep.jpg", b"keep", "image/jpeg"))],
                )
                listing = await client.get(
                    f"/api/v1/uploads/{sid}/files",
                )
                file_id = listing.json()["files"][0]["file_id"]
                session = runtime.sessions[sid]

                await session.lock.acquire()
                try:
                    deleting = asyncio.create_task(
                        client.delete(
                            f"/api/v1/uploads/{sid}/files/{file_id}",
                        ),
                    )
                    await asyncio.sleep(0)
                    assert not deleting.done()
                    session.completed = True
                finally:
                    session.lock.release()

                deleted = await deleting
                assert deleted.status_code == 400
                assert file_id in session.files
                assert (session.upload_dir / "keep.jpg").is_file()
        finally:
            await cleanup_all_sessions(runtime)

    @pytest.mark.asyncio
    async def test_ttl_delete_failure_retains_session_for_retry(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """TTL delete_prefix 失败不先摘记录；下轮成功后收敛。"""
        runtime = _make_runtime(tmp_path / "ttl-failure", recording=True)
        storage = runtime.storage
        assert isinstance(storage, RecordingLocalFileSystemStorage)
        expired = datetime.now() - timedelta(
            seconds=_SESSION_TTL_SECONDS + 10,
        )
        session = await _seed_session(
            runtime,
            "retry",
            created_at=expired,
            last_activity=expired,
        )
        storage.fail_delete_prefixes.add(session.prefix)

        await cleanup_expired_sessions(runtime)

        assert "retry" in runtime.sessions
        assert session.upload_dir.exists()  # noqa: ASYNC240
        assert "保留待重试" in caplog.text

        storage.fail_delete_prefixes.clear()
        await cleanup_expired_sessions(runtime)
        assert "retry" not in runtime.sessions
        assert not session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_ttl_delete_in_progress_rejects_new_upload(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """delete_prefix await 期间不让新请求抓旧 session 并重建已删 prefix。"""
        runtime = _make_runtime(tmp_path / "ttl-race", recording=True)
        storage = runtime.storage
        assert isinstance(storage, RecordingLocalFileSystemStorage)
        expired = datetime.now() - timedelta(
            seconds=_SESSION_TTL_SECONDS + 10,
        )
        session = await _seed_session(
            runtime,
            "race",
            created_at=expired,
            last_activity=expired,
        )
        original_delete_prefix = storage.delete_prefix
        delete_started = asyncio.Event()
        allow_delete = asyncio.Event()

        async def blocked_delete_prefix(prefix: str) -> int:
            delete_started.set()
            await allow_delete.wait()
            return await original_delete_prefix(prefix)

        monkeypatch.setattr(
            storage,
            "delete_prefix",
            blocked_delete_prefix,
        )
        cleanup_task = asyncio.create_task(
            cleanup_expired_sessions(runtime),
        )
        try:
            await delete_started.wait()
            async with _runtime_client(runtime) as client:
                response = await client.post(
                    f"/api/v1/uploads/{session.session_id}/files",
                    files=[("files", ("late.jpg", b"late", "image/jpeg"))],
                )
            assert response.status_code == 404
        finally:
            allow_delete.set()
            await cleanup_task

        assert session.session_id not in runtime.sessions
        assert not session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_cancelled_ttl_delete_settles_before_shutdown_retry(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """取消 TTL 清理仍等物理删除；shutdown 不得并发第二次删同一 prefix。"""
        runtime = _make_runtime(tmp_path / "cancelled-delete", recording=True)
        storage = runtime.storage
        assert isinstance(storage, RecordingLocalFileSystemStorage)
        expired = datetime.now() - timedelta(
            seconds=_SESSION_TTL_SECONDS + 10,
        )
        session = await _seed_session(
            runtime,
            "cancelled",
            created_at=expired,
            last_activity=expired,
        )
        original_delete_prefix = storage.delete_prefix
        delete_started = asyncio.Event()
        allow_delete = asyncio.Event()
        calls = 0

        async def blocked_delete_prefix(prefix: str) -> int:
            nonlocal calls
            calls += 1
            delete_started.set()
            await allow_delete.wait()
            return await original_delete_prefix(prefix)

        monkeypatch.setattr(
            storage,
            "delete_prefix",
            blocked_delete_prefix,
        )
        cleanup_task = asyncio.create_task(
            cleanup_expired_sessions(runtime),
        )
        await asyncio.wait_for(delete_started.wait(), timeout=1)
        cleanup_task.cancel()
        await asyncio.sleep(0)

        assert not cleanup_task.done()
        assert session.cleanup_in_progress is True

        shutdown_task = asyncio.create_task(cleanup_all_sessions(runtime))
        await asyncio.sleep(0)
        assert calls == 1
        assert not shutdown_task.done()

        allow_delete.set()
        with pytest.raises(asyncio.CancelledError):
            await cleanup_task
        await shutdown_task

        assert calls == 1
        assert session.session_id not in runtime.sessions
        assert not session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_shutdown_attempts_remaining_sessions_after_failure(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """一个 prefix 删除失败不阻断 shutdown 尝试后续会话。"""
        runtime = _make_runtime(tmp_path / "shutdown-failure", recording=True)
        storage = runtime.storage
        assert isinstance(storage, RecordingLocalFileSystemStorage)
        failed = await _seed_session(runtime, "failed")
        removed = await _seed_session(runtime, "removed")
        storage.fail_delete_prefixes.add(failed.prefix)

        await cleanup_all_sessions(runtime)

        assert storage.deleted_prefixes == [
            failed.prefix,
            removed.prefix,
        ]
        assert "failed" in runtime.sessions
        assert failed.upload_dir.exists()  # noqa: ASYNC240
        assert "removed" not in runtime.sessions
        assert not removed.upload_dir.exists()  # noqa: ASYNC240
        assert "保留待重试" in caplog.text

        storage.fail_delete_prefixes.clear()
        await cleanup_all_sessions(runtime)


class TestCleanupExpiredSessions:
    """cleanup_expired_sessions 行为：TTL + 引用保护。

    回归测试对应 2026-04-23 的 bug：task.image_dir 复用 upload_dir，
    1h 后 cleanup_expired_sessions 把目录整个 rmtree，导致前端"原图预览"
    变烂图。修复后引用中的 upload_dir 必须被跳过。
    """

    @pytest.mark.asyncio
    async def test_expired_session_without_reference_is_removed(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """无引用的过期 session：删 prefix 后从 runtime 摘除。"""
        sid = "upl_orphan"
        session = await _seed_session(
            upload_runtime,
            sid,
            created_at=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            # 过期判定改按 last_activity（#26）：把最近活动也设到 TTL 之外才算过期
            last_activity=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
        )

        await cleanup_expired_sessions(upload_runtime)

        assert sid not in upload_runtime.sessions
        assert not session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_expired_session_with_reference_is_preserved(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """被任务引用的过期 session：保留目录 + 保留 runtime 条目。

        关键场景：task.image_dir = upload_dir，用户在 1h+ 后仍预览原图，
        cleanup 必须跳过。
        """
        sid = "upl_referenced"
        session = await _seed_session(
            upload_runtime,
            sid,
            created_at=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            # 过期判定改按 last_activity（#26）：把最近活动也设到 TTL 之外才算过期
            last_activity=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
        )

        async def referenced() -> set[str]:
            return {str(session.upload_dir)}

        await cleanup_expired_sessions(upload_runtime, referenced)

        assert sid in upload_runtime.sessions, "被引用的 session 不应从内存弹出"
        assert session.upload_dir.exists(), (  # noqa: ASYNC240
            "被引用的 upload_dir 不应被 rmtree"
        )
        assert (session.upload_dir / "a.jpg").exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_expired_session_with_dot_alias_reference_is_preserved(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """持久化为 ``upload_dir/.`` 的等价引用也必须命中 TTL 保护。"""
        expired = datetime.now() - timedelta(
            seconds=_SESSION_TTL_SECONDS + 10,
        )
        session = await _seed_session(
            upload_runtime,
            "upl_dot_alias",
            created_at=expired,
            last_activity=expired,
        )

        async def referenced() -> set[str]:
            return {f"{session.upload_dir}/."}

        await cleanup_expired_sessions(upload_runtime, referenced)

        assert session.session_id in upload_runtime.sessions
        assert session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_task_claim_after_snapshot_blocks_ttl_delete(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """首轮空快照后在 reservation 内真实登记任务，二查必须保住输入。"""
        expired = datetime.now() - timedelta(
            seconds=_SESSION_TTL_SECONDS + 10,
        )
        session = await _seed_session(
            upload_runtime,
            "claim-race",
            created_at=expired,
            last_activity=expired,
        )
        assert isinstance(
            upload_runtime.storage,
            LocalFileSystemStorage,
        )
        manager = TaskManager(
            Pipeline(PipelineConfig()),
            storage=upload_runtime.storage,
        )
        first_snapshot_taken = asyncio.Event()
        provider_calls = 0

        async def referenced() -> set[str]:
            nonlocal provider_calls
            provider_calls += 1
            if provider_calls == 1:
                first_snapshot_taken.set()
            return await manager.collect_referenced_image_dirs()

        async with reserve_upload_reference(
            upload_runtime,
            str(session.upload_dir),
        ):
            cleanup_task = asyncio.create_task(
                cleanup_expired_sessions(upload_runtime, referenced),
            )
            await asyncio.wait_for(first_snapshot_taken.wait(), timeout=1)
            task = manager.create_task(str(session.upload_dir))

        await cleanup_task

        assert provider_calls == 2
        assert manager.get_task(task.task_id) is task
        assert session.session_id in upload_runtime.sessions
        assert session.upload_dir.exists()  # noqa: ASYNC240
        await manager.shutdown()

    @pytest.mark.asyncio
    async def test_provider_exception_defers_cleanup(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """provider 抛异常时保守跳过本轮，不误删已引用目录。"""
        sid = "upl_probe_fail"
        session = await _seed_session(
            upload_runtime,
            sid,
            created_at=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            # 过期判定改按 last_activity（#26）：把最近活动也设到 TTL 之外才算过期
            last_activity=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
        )

        async def broken() -> set[str]:
            raise RuntimeError("DB unavailable")

        await cleanup_expired_sessions(upload_runtime, broken)

        assert sid in upload_runtime.sessions
        assert session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_cleanup_all_skips_referenced_dir(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """#11：shutdown 全量清理跳过被任务引用的 upload_dir，只删未引用的。"""
        referenced = await _seed_session(upload_runtime, "ref")
        orphan = await _seed_session(
            upload_runtime,
            "orphan",
            filename="b.jpg",
            content=b"y",
        )

        await cleanup_all_sessions(
            upload_runtime,
            {str(referenced.upload_dir)},
        )

        # 被引用目录/记录保留，未引用目录先删成功再摘记录
        assert referenced.upload_dir.exists()  # noqa: ASYNC240
        assert (referenced.upload_dir / "a.jpg").exists()  # noqa: ASYNC240
        assert "ref" in upload_runtime.sessions
        assert not orphan.upload_dir.exists()  # noqa: ASYNC240
        assert "orphan" not in upload_runtime.sessions

    @pytest.mark.asyncio
    async def test_cleanup_all_skips_symlink_alias_reference(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """shutdown 引用保护须识别指向同一上传目录的目录软链。"""
        session = await _seed_session(upload_runtime, "symlink-ref")
        alias = session.upload_dir.parent / "referenced-alias"
        alias.symlink_to(session.upload_dir, target_is_directory=True)

        await cleanup_all_sessions(upload_runtime, {str(alias)})

        assert session.session_id in upload_runtime.sessions
        assert session.upload_dir.exists()  # noqa: ASYNC240


class TestUploadLifecycleGuards26:
    """#26.2 回归：过期判定按 last_activity + 进行中会话（active_uploads>0）豁免。

    修复前 cleanup 按 created_at 判定，分批/慢速上传超 1h 就被 rmtree；且写盘
    与清理并发无互斥，会留下孤儿文件 + 事后 404。修复后：只清 active_uploads==0
    且 last_activity 超 TTL 的会话，杜绝上述两类误删。
    """

    @pytest.mark.asyncio
    async def test_recent_activity_preserved_despite_old_created_at(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """created_at 早已超 TTL、但 last_activity 仍新：判定按活动时间，不清。"""
        sid = "upl_slow_batch"
        session = await _seed_session(
            upload_runtime,
            sid,
            # 会话创建于很久以前（分批上传拖过 1h），但最近仍在活动
            created_at=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 300,
            ),
            last_activity=datetime.now(),
        )

        await cleanup_expired_sessions(upload_runtime)

        assert sid in upload_runtime.sessions, (
            "last_activity 仍新的慢速上传会话不应按 created_at 被误删"
        )
        assert session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_in_flight_upload_skips_cleanup(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """active_uploads>0（正在写盘）即便 last_activity 超 TTL 也跳过，防孤儿文件。"""
        sid = "upl_in_flight"
        session = await _seed_session(
            upload_runtime,
            sid,
            created_at=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            last_activity=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            active_uploads=1,  # 有请求正在写盘
        )

        await cleanup_expired_sessions(upload_runtime)

        assert sid in upload_runtime.sessions, (
            "active_uploads>0 的会话不应被清理（否则 rmtree 与写盘并发）"
        )
        assert session.upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_idle_expired_by_last_activity_is_cleaned(
        self,
        upload_runtime: UploadRuntime,
    ) -> None:
        """active_uploads==0 且 last_activity 超 TTL：正常清理（不误留）。"""
        sid = "upl_idle_expired"
        session = await _seed_session(
            upload_runtime,
            sid,
            # created_at 反而较新，验证判定只看 last_activity
            created_at=datetime.now(),
            last_activity=datetime.now()
            - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            active_uploads=0,
        )

        await cleanup_expired_sessions(upload_runtime)

        assert sid not in upload_runtime.sessions
        assert not session.upload_dir.exists()  # noqa: ASYNC240
