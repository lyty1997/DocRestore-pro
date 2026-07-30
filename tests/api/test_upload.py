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

import pytest
from httpx import AsyncClient

from docrestore.api.upload import _sessions


@pytest.fixture(autouse=True)
def _clear_sessions() -> None:
    """每个测试前清空上传会话。"""
    _sessions.clear()


class TestUpload:
    """上传流程测试"""

    @pytest.mark.asyncio
    async def test_create_session(
        self, api_client: AsyncClient
    ) -> None:
        """POST /uploads 创建上传会话"""
        resp = await api_client.post("/api/v1/uploads")
        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"].startswith("upl_")
        assert data["max_file_size_mb"] > 0
        assert len(data["allowed_extensions"]) > 0

    @pytest.mark.asyncio
    async def test_upload_valid_file(
        self, api_client: AsyncClient
    ) -> None:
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
    async def test_upload_mixed_files(
        self, api_client: AsyncClient
    ) -> None:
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
    async def test_complete_upload(
        self, api_client: AsyncClient
    ) -> None:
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
    async def test_upload_to_nonexistent_session(
        self, api_client: AsyncClient
    ) -> None:
        """不存在的会话返回 404"""
        resp = await api_client.post(
            "/api/v1/uploads/upl_nonexistent/files",
            files=[("files", ("img.jpg", b"data", "image/jpeg"))],
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_complete_nonexistent_session(
        self, api_client: AsyncClient
    ) -> None:
        """不存在的会话完成返回 404"""
        resp = await api_client.post(
            "/api/v1/uploads/upl_nonexistent/complete"
        )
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

        from pathlib import Path
        upload_dir = Path(image_dir)
        assert (upload_dir / "sub1" / "a.jpg").exists()
        assert (upload_dir / "sub1" / "b.jpg").exists()
        assert (upload_dir / "sub2" / "c.jpg").exists()

    @pytest.mark.asyncio
    async def test_upload_paths_traversal_rejected(
        self, api_client: AsyncClient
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
        session = _sessions[sid]
        for f in session.upload_dir.rglob("*"):
            if f.is_file():
                assert str(f).startswith(str(session.upload_dir))


class TestUploadSameNameConflict:
    """#21：同名文件冲突消解——不静默覆盖、不谎报成功、删其一不误伤另一。"""

    @pytest.mark.asyncio
    async def test_same_name_files_get_distinct_targets(
        self, api_client: AsyncClient,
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
        session = _sessions[sid]
        contents = {
            f.read_bytes()
            for f in session.upload_dir.rglob("*") if f.is_file()
        }
        assert contents == {b"first-photo", b"second-photo"}

        # 列表接口：两条记录 relative_path 不同
        listing = await api_client.get(f"/api/v1/uploads/{sid}/files")
        records = listing.json()["files"]
        assert len(records) == 2
        assert len({r["relative_path"] for r in records}) == 2

    @pytest.mark.asyncio
    async def test_delete_one_same_name_keeps_other(
        self, api_client: AsyncClient,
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
        self, api_client: AsyncClient,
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
        session = _sessions[sid]
        contents = {
            f.read_bytes()
            for f in session.upload_dir.rglob("*") if f.is_file()
        }
        assert contents == {b"req1", b"req2"}
        assert session.file_count == 2

    @pytest.mark.asyncio
    async def test_oversized_second_same_name_preserves_first(
        self, api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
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
            "docrestore.api.upload._MAX_FILE_SIZE_MB", 0.00005,
        )
        resp = await api_client.post(
            f"/api/v1/uploads/{sid}/files",
            files=[
                ("files", ("big.jpg", b"ok", "image/jpeg")),        # 2 字节，过
                ("files", ("big.jpg", b"x" * 200, "image/jpeg")),   # 200 字节，超限
            ],
        )
        data = resp.json()
        assert data["total_uploaded"] == 1
        assert "big.jpg" in data["failed"]
        # 第一份完好（旧代码会因共享 target 被 open('wb') 截断 + unlink 连带销毁）
        session = _sessions[sid]
        files = [f for f in session.upload_dir.rglob("*") if f.is_file()]
        assert len(files) == 1
        assert files[0].read_bytes() == b"ok"


class TestCleanupExpiredSessions:
    """cleanup_expired_sessions 行为：TTL + 引用保护。

    回归测试对应 2026-04-23 的 bug：task.image_dir 复用 upload_dir，
    1h 后 cleanup_expired_sessions 把目录整个 rmtree，导致前端"原图预览"
    变烂图。修复后引用中的 upload_dir 必须被跳过。
    """

    @pytest.mark.asyncio
    async def test_expired_session_without_reference_is_removed(
        self,
    ) -> None:
        """无引用的过期 session：rmtree + 从 _sessions 弹出。"""
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path

        from docrestore.api.upload import (
            UploadSession,
            _SESSION_TTL_SECONDS,
            cleanup_expired_sessions,
        )

        sid = "upl_orphan"
        upload_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_"))
        (upload_dir / "a.jpg").write_bytes(b"x")
        _sessions[sid] = UploadSession(
            session_id=sid,
            upload_dir=upload_dir,
            created_at=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            # 过期判定改按 last_activity（#26）：把最近活动也设到 TTL 之外才算过期
            last_activity=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
        )

        await cleanup_expired_sessions()  # provider=None，退回纯 TTL

        assert sid not in _sessions
        assert not upload_dir.exists()  # noqa: ASYNC240

    @pytest.mark.asyncio
    async def test_expired_session_with_reference_is_preserved(
        self,
    ) -> None:
        """被任务引用的过期 session：保留目录 + 保留 _sessions 条目。

        关键场景：task.image_dir = upload_dir，用户在 1h+ 后仍预览原图，
        cleanup 必须跳过。
        """
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path

        from docrestore.api.upload import (
            UploadSession,
            _SESSION_TTL_SECONDS,
            cleanup_expired_sessions,
        )

        sid = "upl_referenced"
        upload_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_"))
        (upload_dir / "a.jpg").write_bytes(b"x")
        _sessions[sid] = UploadSession(
            session_id=sid,
            upload_dir=upload_dir,
            created_at=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            # 过期判定改按 last_activity（#26）：把最近活动也设到 TTL 之外才算过期
            last_activity=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
        )

        async def referenced() -> set[str]:
            return {str(upload_dir)}

        await cleanup_expired_sessions(referenced)

        assert sid in _sessions, "被引用的 session 不应从内存弹出"
        assert upload_dir.exists(), (  # noqa: ASYNC240
            "被引用的 upload_dir 不应被 rmtree"
        )
        assert (upload_dir / "a.jpg").exists()  # noqa: ASYNC240

        # 清理测试副作用
        import shutil
        _sessions.pop(sid, None)
        shutil.rmtree(upload_dir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_provider_exception_defers_cleanup(self) -> None:
        """provider 抛异常时保守跳过本轮，不误删已引用目录。"""
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path

        from docrestore.api.upload import (
            UploadSession,
            _SESSION_TTL_SECONDS,
            cleanup_expired_sessions,
        )

        sid = "upl_probe_fail"
        upload_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_"))
        _sessions[sid] = UploadSession(
            session_id=sid,
            upload_dir=upload_dir,
            created_at=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            # 过期判定改按 last_activity（#26）：把最近活动也设到 TTL 之外才算过期
            last_activity=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
        )

        async def broken() -> set[str]:
            raise RuntimeError("DB unavailable")

        await cleanup_expired_sessions(broken)

        assert sid in _sessions
        assert upload_dir.exists()  # noqa: ASYNC240

        import shutil
        _sessions.pop(sid, None)
        shutil.rmtree(upload_dir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_cleanup_all_skips_referenced_dir(self) -> None:
        """#11：shutdown 全量清理跳过被任务引用的 upload_dir，只删未引用的。"""
        import shutil
        import tempfile
        from datetime import datetime
        from pathlib import Path

        from docrestore.api.upload import (
            UploadSession,
            cleanup_all_sessions,
        )

        ref_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_ref_"))
        (ref_dir / "a.jpg").write_bytes(b"x")
        orphan_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_orph_"))
        (orphan_dir / "b.jpg").write_bytes(b"y")
        _sessions["ref"] = UploadSession(
            session_id="ref", upload_dir=ref_dir, created_at=datetime.now(),
        )
        _sessions["orphan"] = UploadSession(
            session_id="orphan", upload_dir=orphan_dir,
            created_at=datetime.now(),
        )

        try:
            cleanup_all_sessions({str(ref_dir)})

            # 被引用目录保留，未引用目录被删
            assert ref_dir.exists()  # noqa: ASYNC240
            assert (ref_dir / "a.jpg").exists()  # noqa: ASYNC240
            assert not orphan_dir.exists()  # noqa: ASYNC240
        finally:
            shutil.rmtree(ref_dir, ignore_errors=True)
            shutil.rmtree(orphan_dir, ignore_errors=True)
            _sessions.clear()


class TestUploadLifecycleGuards26:
    """#26.2 回归：过期判定按 last_activity + 进行中会话（active_uploads>0）豁免。

    修复前 cleanup 按 created_at 判定，分批/慢速上传超 1h 就被 rmtree；且写盘
    与清理并发无互斥，会留下孤儿文件 + 事后 404。修复后：只清 active_uploads==0
    且 last_activity 超 TTL 的会话，杜绝上述两类误删。
    """

    @pytest.mark.asyncio
    async def test_recent_activity_preserved_despite_old_created_at(
        self,
    ) -> None:
        """created_at 早已超 TTL、但 last_activity 仍新：判定按活动时间，不清。"""
        import shutil
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path

        from docrestore.api.upload import (
            UploadSession,
            _SESSION_TTL_SECONDS,
            cleanup_expired_sessions,
        )

        sid = "upl_slow_batch"
        upload_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_"))
        (upload_dir / "a.jpg").write_bytes(b"x")
        _sessions[sid] = UploadSession(
            session_id=sid,
            upload_dir=upload_dir,
            # 会话创建于很久以前（分批上传拖过 1h），但最近仍在活动
            created_at=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 300,
            ),
            last_activity=datetime.now(),
        )

        try:
            await cleanup_expired_sessions()

            assert sid in _sessions, (
                "last_activity 仍新的慢速上传会话不应按 created_at 被误删"
            )
            assert upload_dir.exists()  # noqa: ASYNC240
        finally:
            _sessions.pop(sid, None)
            shutil.rmtree(upload_dir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_in_flight_upload_skips_cleanup(self) -> None:
        """active_uploads>0（正在写盘）即便 last_activity 超 TTL 也跳过，防孤儿文件。"""
        import shutil
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path

        from docrestore.api.upload import (
            UploadSession,
            _SESSION_TTL_SECONDS,
            cleanup_expired_sessions,
        )

        sid = "upl_in_flight"
        upload_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_"))
        (upload_dir / "a.jpg").write_bytes(b"x")
        _sessions[sid] = UploadSession(
            session_id=sid,
            upload_dir=upload_dir,
            created_at=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            last_activity=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            active_uploads=1,  # 有请求正在写盘
        )

        try:
            await cleanup_expired_sessions()

            assert sid in _sessions, (
                "active_uploads>0 的会话不应被清理（否则 rmtree 与写盘并发）"
            )
            assert upload_dir.exists()  # noqa: ASYNC240
        finally:
            _sessions.pop(sid, None)
            shutil.rmtree(upload_dir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_idle_expired_by_last_activity_is_cleaned(self) -> None:
        """active_uploads==0 且 last_activity 超 TTL：正常清理（不误留）。"""
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path

        from docrestore.api.upload import (
            UploadSession,
            _SESSION_TTL_SECONDS,
            cleanup_expired_sessions,
        )

        sid = "upl_idle_expired"
        upload_dir = Path(tempfile.mkdtemp(prefix="docrestore_test_"))
        (upload_dir / "a.jpg").write_bytes(b"x")
        _sessions[sid] = UploadSession(
            session_id=sid,
            upload_dir=upload_dir,
            # created_at 反而较新，验证判定只看 last_activity
            created_at=datetime.now(),
            last_activity=datetime.now() - timedelta(
                seconds=_SESSION_TTL_SECONDS + 10,
            ),
            active_uploads=0,
        )

        await cleanup_expired_sessions()

        assert sid not in _sessions
        assert not upload_dir.exists()  # noqa: ASYNC240
