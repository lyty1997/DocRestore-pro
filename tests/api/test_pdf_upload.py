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

"""结构化文档上传放行 + 图片 / PDF / PPTX 三类互斥双闸。"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient

from docrestore.api.routes import _has_mixed_input


def test_has_mixed_input(tmp_path: Path) -> None:
    """兜底闸判定：单类输入不算混合；跨类输入才算混合。"""
    pure_pdf = tmp_path / "pdf"
    pure_pdf.mkdir()
    (pure_pdf / "a.pdf").write_bytes(b"x")
    assert _has_mixed_input(str(pure_pdf)) is False

    pure_pptx = tmp_path / "pptx"
    pure_pptx.mkdir()
    (pure_pptx / "a.pptx").write_bytes(b"x")
    assert _has_mixed_input(str(pure_pptx)) is False

    pure_img = tmp_path / "img"
    pure_img.mkdir()
    (pure_img / "a.jpg").write_bytes(b"x")
    assert _has_mixed_input(str(pure_img)) is False

    mixed_root = tmp_path / "mix"
    mixed_root.mkdir()
    (mixed_root / "a.pdf").write_bytes(b"x")
    (mixed_root / "b.jpg").write_bytes(b"x")
    assert _has_mixed_input(str(mixed_root)) is True

    mixed_docs = tmp_path / "mix_docs"
    mixed_docs.mkdir()
    (mixed_docs / "a.pdf").write_bytes(b"x")
    (mixed_docs / "b.pptx").write_bytes(b"x")
    assert _has_mixed_input(str(mixed_docs)) is True

    mixed_sub = tmp_path / "mix_sub"
    mixed_sub.mkdir()
    (mixed_sub / "a.pptx").write_bytes(b"x")
    sub = mixed_sub / "sub"
    sub.mkdir()
    (sub / "c.png").write_bytes(b"x")
    assert _has_mixed_input(str(mixed_sub)) is True

    assert _has_mixed_input(str(tmp_path / "nonexistent")) is False


@pytest.mark.asyncio
async def test_document_extensions_in_allowed(api_client: AsyncClient) -> None:
    """新建上传会话的 allowed_extensions 透出 .pdf 和 .pptx。"""
    resp = await api_client.post("/api/v1/uploads")
    assert resp.status_code == 200
    allowed = resp.json()["allowed_extensions"]
    assert ".pdf" in allowed
    assert ".pptx" in allowed


@pytest.mark.asyncio
async def test_upload_pdf_accepted(api_client: AsyncClient) -> None:
    """单独上传 PDF 被放行（不进 failed）。"""
    sid = (await api_client.post("/api/v1/uploads")).json()["session_id"]
    files = [("files", ("doc.pdf", b"%PDF-1.4 fake", "application/pdf"))]
    up = await api_client.post(f"/api/v1/uploads/{sid}/files", files=files)
    assert up.status_code == 200
    body = up.json()
    assert body["total_uploaded"] == 1
    assert body["failed"] == []


@pytest.mark.asyncio
async def test_upload_pptx_accepted(api_client: AsyncClient) -> None:
    """单独上传 PPTX 被放行（不进 failed）。"""
    sid = (await api_client.post("/api/v1/uploads")).json()["session_id"]
    files = [
        (
            "files",
            (
                "deck.pptx",
                b"pptx fake",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ),
        ),
    ]
    up = await api_client.post(f"/api/v1/uploads/{sid}/files", files=files)
    assert up.status_code == 200
    body = up.json()
    assert body["total_uploaded"] == 1
    assert body["failed"] == []


@pytest.mark.asyncio
async def test_mixed_upload_rejected_gate_one(api_client: AsyncClient) -> None:
    """同一会话混传 jpg + pdf → 首文件确立类型，异类进 failed（闸一）。"""
    sid = (await api_client.post("/api/v1/uploads")).json()["session_id"]
    files = [
        ("files", ("a.jpg", b"img-bytes", "image/jpeg")),
        ("files", ("b.pdf", b"%PDF-1.4 fake", "application/pdf")),
    ]
    up = await api_client.post(f"/api/v1/uploads/{sid}/files", files=files)
    assert up.status_code == 200
    body = up.json()
    assert body["total_uploaded"] == 1
    assert "b.pdf" in body["failed"]


@pytest.mark.asyncio
async def test_mixed_pptx_upload_rejected_gate_one(
    api_client: AsyncClient,
) -> None:
    """同一会话混传 pptx + pdf → 第二个异类进 failed（闸一）。"""
    sid = (await api_client.post("/api/v1/uploads")).json()["session_id"]
    files = [
        (
            "files",
            (
                "deck.pptx",
                b"pptx fake",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ),
        ),
        ("files", ("b.pdf", b"%PDF-1.4 fake", "application/pdf")),
    ]
    up = await api_client.post(f"/api/v1/uploads/{sid}/files", files=files)
    assert up.status_code == 200
    body = up.json()
    assert body["total_uploaded"] == 1
    assert "b.pdf" in body["failed"]


@pytest.mark.asyncio
async def test_create_task_mixed_dir_rejected_gate_two(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """直传含 PDF + 图片的 image_dir → 400（闸二兜底）。"""
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    (mixed / "a.pdf").write_bytes(b"x")
    (mixed / "b.jpg").write_bytes(b"x")
    create = await api_client.post(
        "/api/v1/tasks", json={"image_dir": str(mixed)},
    )
    assert create.status_code == 400


@pytest.mark.asyncio
async def test_create_task_mixed_pptx_dir_rejected_gate_two(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """直传含 PDF + PPTX 的 image_dir → 400（闸二兜底）。"""
    mixed = tmp_path / "mixed_docs"
    mixed.mkdir()
    (mixed / "a.pdf").write_bytes(b"x")
    (mixed / "b.pptx").write_bytes(b"x")
    create = await api_client.post(
        "/api/v1/tasks", json={"image_dir": str(mixed)},
    )
    assert create.status_code == 400


@pytest.mark.asyncio
async def test_create_task_pure_pdf_dir_ok(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """纯 PDF 目录 → 闸二放行，任务可创建。"""
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    (pdfs / "a.pdf").write_bytes(b"x")
    create = await api_client.post(
        "/api/v1/tasks", json={"image_dir": str(pdfs)},
    )
    assert create.status_code == 200


@pytest.mark.asyncio
async def test_create_task_pure_pptx_dir_ok(
    api_client: AsyncClient, tmp_path: Path,
) -> None:
    """纯 PPTX 目录 → 闸二放行，任务可创建。"""
    pptxs = tmp_path / "pptxs"
    pptxs.mkdir()
    (pptxs / "a.pptx").write_bytes(b"x")
    create = await api_client.post(
        "/api/v1/tasks", json={"image_dir": str(pptxs)},
    )
    assert create.status_code == 200
