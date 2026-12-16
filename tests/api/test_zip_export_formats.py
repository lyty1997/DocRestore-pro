# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Epic D · D1 导出层骨架：下载 zip 按 ``?formats=`` 追加导出产物测试。

覆盖：formats 解析（fail-closed 白名单 / 去重 / 大小写）、产物入 zip、
多文档命名空间隔离、缓存复用与缓存目录不泄漏、依赖缺失 / 导出失败 fail-closed。

断言「输出含关键内容」时从**输入派生**关键行（CLAUDE.md 测试规则），不写死数据集关键词。
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import Image

from docrestore.api import routes
from docrestore.api.errors import APIErrorCode, ApiBusinessError
from docrestore.api.routes import _build_result_zip_bytes, _parse_export_formats
from docrestore.output.exporters import EXPORT_CACHE_DIRNAME
from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE
from docrestore.output.exporters.base import ExportFailed, ExportToolUnavailable

#: 输入 markdown 的关键标题行（断言从此派生，不写死数据集关键词）
_HEADING = "# 季度营收汇总"
_MARKDOWN = f"{_HEADING}\n\n正文一段。\n\n![图](images/p1.jpg)\n"


def _make_doc(out: Path) -> None:
    """构造一个最小 document.md + images/ 的 output_dir。"""
    out.mkdir(parents=True, exist_ok=True)
    (out / "document.md").write_text(_MARKDOWN, encoding="utf-8")
    images = out / "images"
    images.mkdir()
    (images / "p1.jpg").write_bytes(b"\xff\xd8")  # JPEG magic


def _names(data: bytes) -> set[str]:
    return set(zipfile.ZipFile(io.BytesIO(data)).namelist())


def _pptx_images(out: Path) -> list[bytes]:
    data = _build_result_zip_bytes(out, [], export_formats=["pptx"])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        deck = archive.read("document.pptx")
    with zipfile.ZipFile(io.BytesIO(deck)) as slides:
        return [slides.read(k) for k in slides.namelist() if k.startswith("ppt/media/")]


@pytest.mark.parametrize("change", ["image", "publication", "unpublished"])
def test_binary_export_tracks_delivered_images(tmp_path: Path, change: str) -> None:
    _make_doc(tmp_path)
    photo = tmp_path / "images/p1.jpg"
    Image.new("RGB", (8, 8), "red").save(photo)
    manifest = tmp_path / ".pptx_images"
    manifest.write_text("images/p1.jpg\n")
    if change != "unpublished":
        assert _pptx_images(tmp_path) == [photo.read_bytes()]
    if change == "image":
        Image.new("RGB", (8, 8), "blue").save(photo)
        assert _pptx_images(tmp_path) == [photo.read_bytes()]
    else:
        manifest.write_text("")
        assert _pptx_images(tmp_path) == []
    assert photo.exists()


@pytest.mark.parametrize("cached", [False, True])
def test_xlsx_keeps_inline_separators_in_one_row(
    tmp_path: Path, *, cached: bool,
) -> None:
    import openpyxl

    record = "标识\u2028样本\u2029分组\x85读数"
    body = (record + "\r\n下一行\r结尾").encode()
    (tmp_path / "document.md").write_bytes(body)
    if cached:
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        old = openpyxl.Workbook()
        old.active["A1"] = record.splitlines()[0]
        old.save(cache / f"v3-{hashlib.sha256(body).hexdigest()[:16]}.xlsx")
        old.close()
    data = _build_result_zip_bytes(tmp_path, [], export_formats=["xlsx"])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        book = openpyxl.load_workbook(io.BytesIO(archive.read("document.xlsx")))
        try:
            assert list(book["Document"].values) == [(record,), ("下一行",), ("结尾",)]
        finally:
            book.close()


@pytest.mark.parametrize("cached", [False, True])
def test_xlsx_reparses_table_after_upgrade(tmp_path: Path, *, cached: bool) -> None:
    """旧版把结束标签含空白的表当作普通文本，升级后须按格交付。"""
    import openpyxl

    cell = "样本 A"
    text = f"<table><tr><td>{cell}</td><td>58</td></tr></TABLE >\n"
    (tmp_path / "document.md").write_text(text, encoding="utf-8")
    if cached:
        old = openpyxl.Workbook()
        old.active.title = "Document"
        old.active["A1"] = text.strip()
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        old.save(cache / f"v2-{hashlib.sha256(text.encode()).hexdigest()[:16]}.xlsx")
        old.close()
    result = _build_result_zip_bytes(tmp_path, [], export_formats=["xlsx"])
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        book = openpyxl.load_workbook(io.BytesIO(archive.read("document.xlsx")))
    try:
        assert list(book.active.values) == [(cell, 58)]
    finally:
        book.close()


@pytest.mark.parametrize("prefix", ["", "\ufeff\r\n  ", "说明中的示例\n\n"])
@pytest.mark.parametrize("kind", ["json", "pptx", "xlsx", "download"])
def test_partial_notice_uses_the_first_nonempty_paragraph(
    tmp_path: Path, prefix: str, kind: str,
) -> None:
    """直接导出、旧版下载和表格投影对首段未完成提示的判定相同。"""
    import openpyxl
    from pptx import Presentation

    cell = "sample 7"
    notice = INCOMPLETE_ENTITY_NOTICE
    body = (prefix + notice + "\n\n"
            f"<table><tr><td>{cell}</td><td>48</td></tr></table>\n")
    path = tmp_path / "document.md"
    path.write_bytes(body.encode())
    partial = not prefix.startswith("说明")
    data = _build_result_zip_bytes(
        tmp_path, [""], export_formats=[kind] if kind != "download" else ["json"],
        incomplete_dirs=[""] if kind == "download" and partial else [],
    )
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if kind == "pptx":
            slides = Presentation(io.BytesIO(archive.read("document.pptx"))).slides
            assert (len(slides) == 2) is partial
            if partial:
                assert any(s.has_text_frame and notice in s.text
                           for s in slides[0].shapes)
            assert any(s.has_table for s in slides[-1].shapes)
        elif kind == "xlsx":
            book = openpyxl.load_workbook(io.BytesIO(archive.read("document.xlsx")))
            try:
                assert (book.active["A1"].value == notice) is partial
                assert list(book["Table 1"].values) == [(cell, 48)]
            finally:
                book.close()
        elif kind == "json":
            payload = json.loads(archive.read("document.json"))
            warnings = {w["code"] for w in payload["warnings"]}
            assert ("pii_entity_check_incomplete" in warnings) is partial
        else:
            assert archive.read("document.md").decode().count(notice) == 1
    assert path.read_bytes() == body.encode()


@pytest.mark.parametrize("old_cache", [False, True])
async def test_incomplete_xlsx_opens_with_notice_and_keeps_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient,
    *, old_cache: bool,
) -> None:
    """从 ZIP 打开真实工作簿，旧稿、去掉提示的编辑稿及旧缓存都须提示。"""
    import openpyxl

    from docrestore.models import PipelineResult, PipelineWarning
    from docrestore.pipeline.config import PIIConfig
    from docrestore.pipeline.task_manager import Task, TaskStatus
    from docrestore.storage.base import StorageArea
    from docrestore.storage.local import LocalFileSystemStorage

    cell = "sample 47"
    body = f"<table><tr><td>{cell}</td><td>18</td></tr></table>\n"
    out = tmp_path / "out"
    out.mkdir()
    source = out / "document.md"
    source.write_text(body, encoding="utf-8")
    manager = routes._get_manager()
    monkeypatch.setattr(manager, "_storage", LocalFileSystemStorage({
        StorageArea.OUTPUTS: tmp_path, StorageArea.UPLOADS: tmp_path / "uploads",
    }))
    task = Task("xlsx", TaskStatus.COMPLETED, str(tmp_path), str(out),
                pii=PIIConfig(enable=True))
    monkeypatch.setitem(manager._tasks, task.task_id, task)
    if old_cache:
        legacy = openpyxl.Workbook()
        legacy.active["A1"] = cell
        digest = hashlib.sha256((INCOMPLETE_ENTITY_NOTICE + "\n\n" + body).encode())
        cache = out / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        legacy.save(cache / f"{digest.hexdigest()[:16]}.xlsx")
        legacy.close()
    for incomplete in (True, False):
        task.results = [PipelineResult(source, body, warnings=(
            [PipelineWarning("pii_entity_check_incomplete")] if incomplete else []
        ))]
        response = await api_client.get(
            f"/api/v1/tasks/{task.task_id}/download?formats=xlsx",
        )
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            wb = openpyxl.load_workbook(io.BytesIO(archive.read("document.xlsx")))
        try:
            if incomplete:
                assert wb.active["A1"].value == INCOMPLETE_ENTITY_NOTICE
                assert wb.active.sheet_state == "visible"
            else:
                assert wb.sheetnames == ["Table 1"]
            assert list(wb["Table 1"].values) == [(cell, 18)]
        finally:
            wb.close()


class _FakeOkExporter:
    """确定性假导出器（zip 装配 plumbing 测试用，不依赖 pandoc/weasyprint）。

    suffix 跟随请求格式，``export`` 内嵌源 markdown，便于断言从输入派生关键内容。
    """

    tool = "fake"

    def __init__(self, suffix: str) -> None:
        self.suffix = suffix

    def ensure_available(self) -> None:
        return

    def export(self, doc_md: Path, assets_dir: Path, out_path: Path) -> None:  # noqa: ARG002
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(f"FAKE-{self.suffix}\n".encode() + doc_md.read_bytes())


@pytest.fixture
def fake_exporters(monkeypatch: pytest.MonkeyPatch) -> None:
    """把注册表换成确定性假导出器，隔离 zip 装配 plumbing 与真实工具。"""
    monkeypatch.setattr(routes, "get_exporter", lambda fmt: _FakeOkExporter(fmt))


class TestParseExportFormats:
    """``_parse_export_formats``：fail-closed 白名单 + 去重 + 大小写归一。"""

    def test_empty_is_noop(self) -> None:
        assert _parse_export_formats(None) == []
        assert _parse_export_formats("") == []

    def test_dedup_and_casefold(self) -> None:
        assert _parse_export_formats("docx, PDF ,docx") == ["docx", "pdf"]

    def test_unknown_format_rejected(self) -> None:
        with pytest.raises(ApiBusinessError) as ei:
            _parse_export_formats("docx,rtf")
        assert ei.value.code is APIErrorCode.EXPORT_FORMAT_UNSUPPORTED
        assert ei.value.status_code == 400

    def test_phase2_formats_accepted(self) -> None:
        # Phase-2a 新增 xlsx/pptx 进白名单（注册表自动纳入）
        assert _parse_export_formats("xlsx,pptx") == ["xlsx", "pptx"]


@pytest.mark.usefixtures("fake_exporters")
class TestExportsInZip:
    """选定格式 → ``document.{ext}`` 进 zip；空 formats 行为不变。

    用假导出器隔离 zip 装配 plumbing，不依赖 pandoc/weasyprint。
    """

    def test_no_formats_unchanged(self, tmp_path: Path) -> None:
        out = tmp_path / "doc"
        _make_doc(out)
        names = _names(_build_result_zip_bytes(out, [], export_formats=None))
        assert names == {"document.md", "images/p1.jpg"}

    @pytest.mark.parametrize("fmt", ["pdf", "docx"])
    def test_display_math_does_not_reuse_unrendered_cache(
        self, tmp_path: Path, fmt: str,
    ) -> None:
        body = b"$$\na+b\n\n=c\n$$\n"
        (tmp_path / "document.md").write_bytes(body)
        old = hashlib.sha256(body + b"\0legacy\0").hexdigest()[:16]
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        (cache / f"{old}.{fmt}").write_bytes(b"unrendered")
        data = _build_result_zip_bytes(tmp_path, [], export_formats=[fmt])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.read("document.md") == body
            assert archive.read(f"document.{fmt}").endswith(body)

    @pytest.mark.parametrize("fmt", ["pptx", "xlsx"])
    def test_notice_before_body_retires_unlabelled_office_cache(
        self, tmp_path: Path, fmt: str,
    ) -> None:
        body = ("\ufeff\n\n" + INCOMPLETE_ENTITY_NOTICE + "\n\nBody.").encode()
        (tmp_path / "document.md").write_bytes(body)
        prefix, tail = ("v3-", b"") if fmt == "xlsx" else ("", b"\0legacy\0")
        old = hashlib.sha256(body + tail).hexdigest()[:16]
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        (cache / f"{prefix}{old}.{fmt}").write_bytes(b"unlabelled")
        data = _build_result_zip_bytes(tmp_path, [], export_formats=[fmt])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.read(f"document.{fmt}").endswith(body)

    @pytest.mark.parametrize("fmt", ["pptx", "xlsx"])
    def test_formula_examples_do_not_reuse_old_media_cache(
        self, tmp_path: Path, fmt: str,
    ) -> None:
        body = rb"Value $\text{<table><tr><td>A</td></tr></table>}$"
        (tmp_path / "document.md").write_bytes(body)
        prefix, tail = ("v3-", b"") if fmt == "xlsx" else ("", b"\0legacy\0")
        old = hashlib.sha256(body + tail).hexdigest()[:16]
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        (cache / f"{prefix}{old}.{fmt}").write_bytes(b"old-table")
        data = _build_result_zip_bytes(tmp_path, [], export_formats=[fmt])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.read(f"document.{fmt}").endswith(body)

    def test_pptx_ignores_old_cache_split_inside_html_example(
        self, tmp_path: Path,
    ) -> None:
        body = b"<code>\n\n# Example\n\n---\n\n</code>\n\n# Title"
        (tmp_path / "document.md").write_bytes(body)
        old = hashlib.sha256(body + b"\0markdown-lines-v1\0\0legacy\0").hexdigest()[:16]
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        (cache / f"{old}.pptx").write_bytes(b"stale")
        data = _build_result_zip_bytes(tmp_path, [], export_formats=["pptx"])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.read("document.pptx").endswith(body)

    @pytest.mark.parametrize("fmt", ["pdf", "docx", "xlsx", "pptx"])
    def test_table_and_slide_boundaries_retire_previous_cache(
        self, tmp_path: Path, fmt: str,
    ) -> None:
        body = (
            "A\u2028B\u2028C\n\n---\n\nnext".encode() if fmt == "pptx"
            else b"<table><tr><td>A</td></tr></table>\n~~~html\n<img>\n~~~"
        )
        (tmp_path / "document.md").write_bytes(body)
        prefix, tail = ("v3-", b"") if fmt == "xlsx" else ("", b"\0legacy\0")
        old = hashlib.sha256(body + tail).hexdigest()[:16]
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        (cache / f"{prefix}{old}.{fmt}").write_bytes(b"stale")
        data = _build_result_zip_bytes(tmp_path, [], export_formats=[fmt])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.read("document.md") == body
            assert archive.read(f"document.{fmt}").endswith(body)

    @pytest.mark.parametrize("fmt", ["pdf", "docx"])
    def test_cr_only_lines_do_not_reuse_collapsed_paragraphs(
        self, tmp_path: Path, fmt: str,
    ) -> None:
        body = b"start\r\rfirst\r\rsecond\r"
        (tmp_path / "document.md").write_bytes(body)
        old = hashlib.sha256(body + b"\0legacy\0").hexdigest()[:16]
        cache = tmp_path / EXPORT_CACHE_DIRNAME
        cache.mkdir()
        (cache / f"{old}.{fmt}").write_bytes(b"stale")
        data = _build_result_zip_bytes(tmp_path, [], export_formats=[fmt])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.read("document.md") == body
            assert archive.read(f"document.{fmt}").endswith(body)

    def test_docx_added_with_derived_content(self, tmp_path: Path) -> None:
        out = tmp_path / "doc"
        _make_doc(out)
        data = _build_result_zip_bytes(out, [], export_formats=["docx"])
        names = _names(data)
        assert "document.docx" in names
        # D1 stub 内嵌源 markdown：断言含从输入派生的标题行
        body = zipfile.ZipFile(io.BytesIO(data)).read("document.docx").decode()
        assert _HEADING in body

    def test_docx_and_pdf_added(self, tmp_path: Path) -> None:
        out = tmp_path / "doc"
        _make_doc(out)
        names = _names(
            _build_result_zip_bytes(out, [], export_formats=["docx", "pdf"]),
        )
        assert {"document.docx", "document.pdf"} <= names

    def test_multi_doc_namespaced(self, tmp_path: Path) -> None:
        out = tmp_path / "multi"
        out.mkdir()
        _make_doc(out / "a")
        _make_doc(out / "b")
        names = _names(
            _build_result_zip_bytes(out, ["a", "b"], export_formats=["docx"]),
        )
        assert {"a/document.docx", "b/document.docx"} <= names

    def test_cache_reused_and_not_leaked(self, tmp_path: Path) -> None:
        out = tmp_path / "doc"
        _make_doc(out)
        # 首次导出 → 落缓存
        _build_result_zip_bytes(out, [], export_formats=["docx"])
        cache_dir = out / EXPORT_CACHE_DIRNAME
        cached = list(cache_dir.glob("*.docx"))
        assert len(cached) == 1
        # 再次导出命中缓存（不新增文件）
        data = _build_result_zip_bytes(out, [], export_formats=["docx"])
        assert len(list(cache_dir.glob("*.docx"))) == 1
        # 缓存目录不裸打进 zip，只暴露干净的 document.docx
        assert not any(
            n.startswith(EXPORT_CACHE_DIRNAME) for n in _names(data)
        )


class _StubExporter:
    """可注入异常的假导出器（fail-closed 路径测试用）。"""

    suffix = "docx"
    tool = "pandoc"

    def __init__(
        self, *, on_ensure: Exception | None, on_export: Exception | None,
    ) -> None:
        self._on_ensure = on_ensure
        self._on_export = on_export

    def ensure_available(self) -> None:
        if self._on_ensure is not None:
            raise self._on_ensure

    def export(self, doc_md: Path, assets_dir: Path, out_path: Path) -> None:  # noqa: ARG002
        if self._on_export is not None:
            raise self._on_export
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("ok", encoding="utf-8")


class TestExportFailClosed:
    """缺依赖 → 503；导出失败 → 500（均 fail-closed 带 i18n params）。"""

    def test_tool_unavailable_maps_503(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        out = tmp_path / "doc"
        _make_doc(out)
        stub = _StubExporter(
            on_ensure=ExportToolUnavailable("pandoc"), on_export=None,
        )
        monkeypatch.setattr(routes, "get_exporter", lambda _fmt: stub)
        with pytest.raises(ApiBusinessError) as ei:
            _build_result_zip_bytes(out, [], export_formats=["docx"])
        assert ei.value.code is APIErrorCode.EXPORT_TOOL_UNAVAILABLE
        assert ei.value.status_code == 503
        assert ei.value.params.get("tool") == "pandoc"

    def test_export_failed_maps_500(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        out = tmp_path / "doc"
        _make_doc(out)
        stub = _StubExporter(
            on_ensure=None,
            on_export=ExportFailed("pandoc", "docx", "boom"),
        )
        monkeypatch.setattr(routes, "get_exporter", lambda _fmt: stub)
        with pytest.raises(ApiBusinessError) as ei:
            _build_result_zip_bytes(out, [], export_formats=["docx"])
        assert ei.value.code is APIErrorCode.EXPORT_FAILED
        assert ei.value.status_code == 500
