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
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""PDF 渲染模块 render_pdf_to_dir / safe_pdf_stem 的单元测试。

造 PDF fixture 用 Pillow（runtime 依赖）：``Image.save(save_all=True)``。
不可用 reportlab（非依赖）/ pypdfium2（只渲不造）。断言全部从入参派生，
不写死任何数据集标识符。
"""

from __future__ import annotations

import json
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pypdfium2 as pdfium
import pytest
from PIL import Image

from docrestore.pipeline.config import PdfRenderConfig
from docrestore.pipeline.render.pdf import render_pdf_to_dir, safe_pdf_stem
from tests.support.pdf_fixtures import make_pdf


def test_safe_pdf_stem_sanitizes() -> None:
    """净化：Path.stem 剥目录、括号/空格转下划线折叠、保留 CJK、空回退 pdf。"""
    assert safe_pdf_stem("report.pdf") == "report"
    assert safe_pdf_stem("a b).pdf") == "a_b"  # 空格 + ) → _ 并折叠去尾
    assert safe_pdf_stem("../../etc/passwd.pdf") == "passwd"  # Path.stem 剥目录
    assert safe_pdf_stem("中文报告.pdf") == "中文报告"  # CJK 保留
    assert safe_pdf_stem(".pdf") == "pdf"  # 空 stem 回退


def test_safe_pdf_stem_collision_is_callers_job() -> None:
    """文档化：净化后撞名（去重由调用方负责，本函数不去重）。"""
    assert safe_pdf_stem("a b.pdf") == safe_pdf_stem("a_b.pdf") == "a_b"


@pytest.mark.parametrize("changed", ["photo", "original", "naming"])
def test_legacy_migration_requires_same_page_and_source(
    tmp_path: Path, changed: str,
) -> None:
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["one", "two"])

    def render() -> dict[str, str]:
        return dict(render_pdf_to_dir(
            pdf, tmp_path, cfg=PdfRenderConfig(), name_prefix="doc_",
            preserve_inputs=True,
        ).previous_pages)

    assert not render()
    marker = tmp_path / ".render_done.json"
    record = json.loads(marker.read_bytes())
    pages = record.pop("pages")
    del record["previous_pages"], record["from_snapshot"]
    if changed == "photo":
        Image.new("RGB", (42, 24)).save(tmp_path / "doc_page_0002.png")
    elif changed == "original":
        make_pdf(pdf, ["one", "replacement"])
    else:
        record["naming"] = "other"
    marker.write_text(json.dumps(record))
    before = {name: (tmp_path / name).read_bytes() for name in pages}
    first = "doc_page_0001.png"
    expected = {first: pages[first]} if changed == "photo" else {}
    assert render() == expected
    assert render() == expected
    assert before == {name: (tmp_path / name).read_bytes() for name in pages}


def test_render_basic(tmp_path: Path) -> None:
    """3 页 PDF → 3 个零填充命名 PNG，字典序 = 页序，均为有效 RGB 图。"""
    labels = ["PG-ONE", "PG-TWO", "PG-THREE"]
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, labels)
    out = tmp_path / "out"

    count = render_pdf_to_dir(
        pdf, out, cfg=PdfRenderConfig(), name_prefix="doc_",
    ).rendered

    assert count == len(labels)
    names = sorted(p.name for p in out.glob("doc_page_*.png"))
    assert names == [
        f"doc_page_{i:04d}.png" for i in range(1, len(labels) + 1)
    ]
    for name in names:
        with Image.open(out / name) as im:
            assert im.mode == "RGB"
            assert min(im.size) > 0


def test_render_does_not_replace_photo_created_while_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "doc.pdf"
    make_pdf(source, ["one"])
    photo = tmp_path / "doc_page_0001.png"
    original = Image.Image.save

    def add_photo(image: Image.Image, *args: Any, **kwargs: Any) -> None:
        original(image, *args, **kwargs)
        original(Image.new("RGB", (11, 21)), photo)

    with monkeypatch.context() as patch:
        patch.setattr(Image.Image, "save", add_photo)
        with pytest.raises(ValueError, match="占用"):
            render_pdf_to_dir(
                source, tmp_path, cfg=PdfRenderConfig(), name_prefix="doc_",
                preserve_inputs=True,
            )
    with Image.open(photo) as check:
        assert check.size == (11, 21)
    result = render_pdf_to_dir(
        source, tmp_path, cfg=PdfRenderConfig(), name_prefix="doc_",
        preserve_inputs=True,
    )
    assert result.pages[0][0] == "doc__2_page_0001.png"


def test_distinct_document_renders_serialize_pdfium(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只拦截打开动作，不让两个真实 PDFium 调用重叠。"""
    first, second = tmp_path / "one.pdf", tmp_path / "two.pdf"
    make_pdf(first, ["first"])
    make_pdf(second, ["second"])
    started, overlapping, release = Event(), Event(), Event()

    def open_document(path: str) -> None:
        if Path(path).name == first.name:
            started.set()
            release.wait(5)
        else:
            overlapping.set()
        raise ValueError("stopped")

    monkeypatch.setattr(pdfium, "PdfDocument", open_document)
    with ThreadPoolExecutor(2) as executor:
        futures = [
            executor.submit(
                render_pdf_to_dir, first, tmp_path / "a", cfg=PdfRenderConfig(),
            ),
        ]
        assert started.wait(3)
        futures.append(executor.submit(
            render_pdf_to_dir, second, tmp_path / "b", cfg=PdfRenderConfig(),
        ))
        try:
            assert not overlapping.wait(0.3)
        finally:
            release.set()
        for future in futures:
            with pytest.raises(ValueError, match="stopped"):
                future.result()
        assert overlapping.is_set()


def test_sentinel_records_digest(tmp_path: Path) -> None:
    """渲染完成落 .render_done.json，记录哈希 + 页数。"""
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A", "B"])
    out = tmp_path / "out"

    render_pdf_to_dir(pdf, out, cfg=PdfRenderConfig(), name_prefix="d_")

    data = json.loads((out / ".render_done.json").read_text(encoding="utf-8"))
    assert data["rendered"] == 2
    assert data["source_pages"] == 2
    assert data["expected_pages"] == 2  # 完整渲染：expected == rendered
    assert len(data["pdf_sha256"]) == 64


def test_retry_recognizes_both_versions_after_partial_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docrestore.pipeline.render.pdf import RenderManifest

    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["first", "second"])
    options = PdfRenderConfig()
    old = render_pdf_to_dir(pdf, tmp_path, cfg=options, preserve_inputs=True)
    make_pdf(pdf, ["changed one", "changed two"])
    replace = Path.replace
    second = tmp_path / old.pages[1][0]

    def fail_second(path: Path, target: Path) -> Path:
        if target == second:
            raise OSError("synthetic failure")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_second)
        with pytest.raises(OSError, match="synthetic failure"):
            render_pdf_to_dir(pdf, tmp_path, cfg=options, preserve_inputs=True)
    interrupted = RenderManifest.model_validate_json(
        (tmp_path / ".render_done.json").read_bytes(),
    )
    assert interrupted.pdf_sha256 != old.pdf_sha256
    assert interrupted.page_source(*old.pages[1]) == old.pdf_sha256
    current = render_pdf_to_dir(pdf, tmp_path, cfg=options, preserve_inputs=True)
    assert not current.previous_pages
    assert sorted(p.name for p in tmp_path.glob("*.png")) == list(dict(old.pages))
    assert all(dict(current.pages)[n] != sha for n, sha in old.pages)
    again = render_pdf_to_dir(pdf, tmp_path, cfg=options, preserve_inputs=True)
    assert again == current


def test_history_without_source_only_suppresses_duplicate_pages(tmp_path: Path) -> None:
    """以前只记历史页摘要的清单仍可去重，但不能为改名的页继承排除选择。"""
    from docrestore.pipeline.pipeline import ImageOverrides
    from docrestore.pipeline.render.pdf import PdfRenderResult

    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["body"])

    def render(width: int) -> PdfRenderResult:
        return render_pdf_to_dir(
            pdf, tmp_path, cfg=PdfRenderConfig(zero_pad=width),
            name_prefix="doc_", preserve_inputs=True,
        )

    render(3)
    render(4)
    marker = tmp_path / ".render_done.json"
    saved = json.loads(marker.read_bytes())
    saved.pop("previous_sources", None)
    marker.write_text(json.dumps(saved))
    previous = tmp_path / "doc_page_001.png"
    selection = ImageOverrides(frozenset({previous}), {})
    for width in (4, 5):
        current = render(width)
        effective = selection.with_renders(tmp_path, {tmp_path: current})
        assert effective.selected(tmp_path) == [tmp_path / current.pages[0][0]]


def test_cancel_during_pdf_page_leaves_no_finished_render_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取消正在编码的页后不再渲染后页，也不能把部分结果当成本次完成。"""
    pdf = tmp_path / "src.pdf"
    labels = ["A", "B", "C"]
    make_pdf(pdf, labels)
    out = tmp_path / "out"
    stop = Event()
    saved = 0
    save = Image.Image.save

    def cancel_in_save(image: Image.Image, *args: Any, **kwargs: Any) -> None:
        nonlocal saved
        saved += 1
        stop.set()
        save(image, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Image.Image, "save", cancel_in_save)
        with pytest.raises(CancelledError):
            render_pdf_to_dir(pdf, out, cfg=PdfRenderConfig(), cancelled=stop)
    assert saved == 1
    assert not list(out.glob("*.png"))
    assert not (out / ".render_done.json").exists()
    previous = out / "page_0001.png"
    previous.touch(mode=0o600)
    retried = render_pdf_to_dir(pdf, out, cfg=PdfRenderConfig(), cancelled=Event())
    assert retried.rendered == len(labels)
    assert previous.stat().st_mode & 0o777 == 0o600


def test_idempotent_short_circuit(tmp_path: Path) -> None:
    """完整页命中不重写，替换同名 PNG 后不能再命中。"""
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A", "B"])
    out = tmp_path / "out"
    cfg = PdfRenderConfig()

    first = render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_").rendered
    page = out / "d_page_0002.png"
    stamp, original = page.stat().st_mtime_ns, page.read_bytes()
    second = render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_").rendered

    assert first == second == 2  # 返回缓存页数
    assert page.stat().st_mtime_ns == stamp
    page.write_bytes(original + b"changed")
    render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_")
    assert page.read_bytes() == original


def test_sentinel_busts_on_content_change(tmp_path: Path) -> None:
    """PDF 内容变（哈希变）则缓存失效，重新渲染新页数。"""
    pdf = tmp_path / "doc.pdf"
    out = tmp_path / "out"
    cfg = PdfRenderConfig()
    make_pdf(pdf, ["A", "B"])
    render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_")

    make_pdf(pdf, ["A", "B", "C"])  # 覆盖同名 PDF，内容变 3 页
    count = render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_").rendered

    assert count == 3
    assert (out / "d_page_0003.png").exists()


def test_max_pages_truncates(tmp_path: Path) -> None:
    """页数超 max_pages 截断前 N 页。"""
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A", "B", "C", "D", "E"])
    out = tmp_path / "out"

    count = render_pdf_to_dir(
        pdf, out, cfg=PdfRenderConfig(max_pages=2), name_prefix="d_",
    ).rendered

    assert count == 2
    names = sorted(p.name for p in out.glob("d_page_*.png"))
    assert names == ["d_page_0001.png", "d_page_0002.png"]


def test_zero_pad_auto_widen(tmp_path: Path) -> None:
    """零填充位数不足时按总页数自动加宽，保证字典序 = 页序。"""
    labels = [str(i) for i in range(12)]
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, labels)
    out = tmp_path / "out"

    count = render_pdf_to_dir(
        pdf, out, cfg=PdfRenderConfig(zero_pad=1), name_prefix="",
    ).rendered

    assert count == 12
    names = sorted(p.name for p in out.glob("page_*.png"))
    # width = max(1, len("12")) = 2 → page_01..page_12
    assert names == [f"page_{i:02d}.png" for i in range(1, 13)]


def test_long_side_downscale(tmp_path: Path) -> None:
    """超大幅面页按比例降采样到 max_long_side。"""
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A"], size=(300, 400))  # 200dpi 渲染长边约 1112
    out = tmp_path / "out"

    render_pdf_to_dir(
        pdf, out, cfg=PdfRenderConfig(max_long_side=400), name_prefix="",
    )

    with Image.open(out / "page_0001.png") as im:
        assert max(im.size) == 400


def test_render_returns_rendered_and_expected(tmp_path: Path) -> None:
    """返回 PdfRenderResult：完整渲染 rendered == expected（#96 缺页判据=差值）。"""
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A", "B", "C"])
    out = tmp_path / "out"

    result = render_pdf_to_dir(pdf, out, cfg=PdfRenderConfig(), name_prefix="d_")

    assert result.rendered == 3
    assert result.expected == 3
    assert result.expected - result.rendered == 0  # 无缺页


def test_render_expected_reflects_max_pages_cap(tmp_path: Path) -> None:
    """expected = min(源页数, max_pages)：截断不算缺页（expected==rendered）。"""
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A", "B", "C", "D"])
    out = tmp_path / "out"

    result = render_pdf_to_dir(
        pdf, out, cfg=PdfRenderConfig(max_pages=2), name_prefix="d_",
    )

    assert result.rendered == 2
    assert result.expected == 2  # 截断后预期也是 2，差值 0


def test_corrupt_pdf_propagates(tmp_path: Path) -> None:
    """损坏 / 加密 PDF 的 PdfDocument 构造异常上浮，交调用方处理。"""
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 not really a pdf \x00\x01")
    out = tmp_path / "out"

    with pytest.raises(pdfium.PdfiumError):
        render_pdf_to_dir(bad, out, cfg=PdfRenderConfig(), name_prefix="")


def test_incomplete_render_not_cached_as_complete(tmp_path: Path) -> None:
    """缺页的 sentinel（rendered < expected_pages）不算命中：重跑重试缺页。

    防止"坏页被跳过 → sentinel 把残缺渲染永久标记为完成 → resume 不再补渲"。
    """
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A", "B"])
    out = tmp_path / "out"
    cfg = PdfRenderConfig()

    render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_")
    # 篡改 sentinel 模拟"上次只成功渲染 1/2 页"，并删掉第 2 页 PNG
    sentinel = out / ".render_done.json"
    data = json.loads(sentinel.read_text(encoding="utf-8"))
    data["rendered"] = 1
    sentinel.write_text(json.dumps(data), encoding="utf-8")
    (out / "d_page_0002.png").unlink()

    count = render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_").rendered

    assert count == 2  # 不短路，重渲染补回缺页
    assert (out / "d_page_0002.png").exists()


def test_legacy_sentinel_without_expected_is_rebuilt(tmp_path: Path) -> None:
    """旧 sentinel 无完整页证明，重渲并恢复缺页。"""
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, ["A", "B"])
    out = tmp_path / "out"
    cfg = PdfRenderConfig()

    render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_")
    sentinel = out / ".render_done.json"
    data = json.loads(sentinel.read_text(encoding="utf-8"))
    del data["expected_pages"]  # 模拟旧格式 sentinel
    sentinel.write_text(json.dumps(data), encoding="utf-8")
    (out / "d_page_0002.png").unlink()

    count = render_pdf_to_dir(pdf, out, cfg=cfg, name_prefix="d_").rendered

    assert count == 2
    assert (out / "d_page_0002.png").exists()
