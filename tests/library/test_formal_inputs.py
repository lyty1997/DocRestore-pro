# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""从正式工作台入口联验直入、实际任务与原件清理，固定阅读完全脱离上游。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from PIL import Image
from pptx import Presentation

from docrestore.library.schema import connect
from docrestore.library.store import Store
from docrestore.output.exporters.json_exporter import build_document_json
from docrestore.pipeline.render import pptx_to_markdown

from .admit_support import Json, admit, read, stage_url, url
from .code_support import code_task
from .stage_support import counts, pasted, prepare
from .task_support import fixture_task


async def test_page_evidence_is_local_to_the_requested_blocks(
    store: Store, desk: AsyncClient,
) -> None:
    raw = b"".join(f"row {i:06d}\r\n".encode() for i in range(100))
    upload = await desk.post("staged-uploads", files={"file": ("range.txt", raw)})
    item = await prepare(desk, {"kind": "upload", **upload.json()})
    saved = await admit(desk, store, item)
    first = await read(desk, saved)
    second = await read(desk, saved, cursor=first["next_cursor"])
    block = second["blocks"][-1]
    single = await read(desk, saved, block_id=block["block_id"])
    for page in (first, second, single):
        evidence = page["units"][0]["evidence"]
        rows = page["blocks"]
        assert len(evidence["lines"]) == len(rows)
        assert evidence["first_line"] == rows[0]["span"]["first_line"]
        for row, mapping in zip(rows, evidence["lines"], strict=True):
            original, reading, ending = mapping
            assert reading == row["span"]["start"]
            assert raw[original:].startswith((row["text"] + ending).encode())


async def _check(
    store: Store, desk: AsyncClient, item: Json, receipt: Json, data: bytes,
) -> Json:
    assert (await desk.get(stage_url(item))).status_code == 409
    with connect(store.path) as db:
        assert not db.execute("SELECT 1 FROM stage_units").fetchone()
        assert not db.execute("SELECT 1 FROM uploads").fetchone()
        assert not db.execute(
            "SELECT 1 FROM operations WHERE descriptor IS NOT NULL"
        ).fetchone()
        assert not db.execute("SELECT 1 FROM refs WHERE scope<>'revision'").fetchone()
    fixed = await read(desk, receipt)
    assert fixed["current"]
    assert fixed["blocks"]
    for block in fixed["blocks"]:
        span = block["span"]
        text = data[span["start"]:span["end"]].decode()
        assert text == block["text"]
        response = await read(desk, receipt, block_id=block["block_id"])
        assert response["blocks"] == [block]
    return fixed


@pytest.mark.parametrize("kind", ["markdown", "txt", "paste"])
async def test_direct_material(
    store: Store, desk: AsyncClient, kind: str,
) -> None:
    text = "# 合成来源\r\n\r\n保留格式\r\n\r\n末段"
    if kind == "paste":
        request = pasted(text)
        raw = text.encode()
    else:
        raw = text.encode("utf-16")
        upload = await desk.post(
            "staged-uploads", files={"file": (
                "direct.md" if kind == "markdown" else "direct.txt", raw,
            )},
        )
        assert upload.status_code == 201
        request = {"kind": "upload", **upload.json()}
    item = await prepare(desk, request)
    saved = await admit(desk, store, item)
    fixed = await _check(store, desk, item, saved, text.replace("\r\n", "\n").encode())
    ref = fixed["units"][0]["assets"][0]["ref"]
    response = await desk.get(url(saved) + "/assets/" + ref["id"] + "?role=original")
    assert response.content == raw
    assert len(fixed["units"][0]["evidence"]["lines"]) == 5


@pytest.mark.parametrize("template", [
    "![图][a]\n\n[a]: {name}", "![图](<{name}>)", '<img src = "{name}">',
    '<table><tr><td>甲</td></tr></table>图 <img src="{name}">',
    '<table><tr><td><img src="{name}"></td></tr></table>图注',
])
async def test_referenced_image_survives_admission(
    store: Store, desk: AsyncClient, tmp_path: Path, library_app: FastAPI,
    template: str,
) -> None:
    fx = fixture_task(tmp_path)
    library_app.state.task_manager = fx.manager
    images = fx.sample.result.parent / "images"
    image = images / "display.png"
    other = images / "literal.png"
    for path in (image, other):
        Image.new("RGB", (14, 10)).save(path)
    name = "images/" + image.name
    edited = template.format(name=name) + f"\n\n`![图](images/{other.name})`\n"
    assert await fx.manager.update_result_markdown(fx.task.task_id, 0, edited) is None
    item = await prepare(desk, fx.request().model_dump())
    unit, = item["units"]
    saved = await admit(desk, store, item)
    page = await read(desk, saved)
    assert [a["name"] for a in unit["assets"]] == [name]
    assert [a["detail"]["name"] for b in page["blocks"] for a in b["anchors"]
            if a["kind"] == "attachment"] == [name]
    payload = build_document_json(fx.sample.result, images)
    assets = payload["assets"]
    assert isinstance(assets, list)
    assert [a["path"] for a in assets] == [name]


@pytest.mark.parametrize("kind", ["document", "ppt", "attachment", "code"])
@pytest.mark.parametrize("keep", [True, False])
async def test_task_deleted(
    store: Store, desk: AsyncClient, kind: str, keep: bool,
    tmp_path: Path, library_app: FastAPI,
) -> None:
    fx = await code_task(tmp_path) if kind == "code" else fixture_task(tmp_path)
    library_app.state.task_manager = fx.manager
    index = 2 if kind == "code" else 0
    original = fx.photo
    root = fx.sample.result.parent
    expected_role = "original"
    if kind == "ppt":
        original = fx.photo.parent / "slides.pptx"
        ppt = Presentation()
        slide = ppt.slides.add_slide(ppt.slide_layouts[0])
        slide.shapes.title.text = fx.sample.query
        ppt.save(original)
        parsed = pptx_to_markdown(original, root, safe_stem=original.stem)
        fx.task.results[0].markdown = parsed.markdown
    elif kind == "attachment":
        original = root / "images/inline.png"
        Image.new("RGB", (22, 13)).save(original)
        edited = "正文\n\n![one](images/inline.png)\n"
        result = await fx.manager.update_result_markdown(fx.task.task_id, 0, edited)
        assert result is None
        expected_role = "attachment"
    data = original.read_bytes()
    body = fx.sample.result.read_bytes()
    if kind == "code":
        expected_role = "comparison"
        body = (root / "right/files/src/m.py").read_bytes()
        index_data = json.loads((root / "right/files-index.json").read_bytes())
        conflicts = index_data[0]["line_conflicts"]
    with patch.object(fx.manager.pipeline, "process_tree") as ocr:
        item = await prepare(desk, fx.request(index).model_dump())
        ref = item["units"][0]["assets"][0]["ref"]
        assert ref["role"] == expected_role
        saved = await admit(desk, store, item, keep=keep)
        ocr.assert_not_called()
    assert await fx.manager.delete_task(fx.task.task_id) == ""
    assert not root.exists()
    assert fx.manager.get_task(fx.task.task_id) is None
    if original.exists():
        original.unlink()
    page = await _check(store, desk, item, saved, body)
    assert page["metadata"]["format"] == ("document" if kind == "attachment" else kind)
    unit = page["units"][0]
    assert bool(unit["assets"]) == keep
    link = url(saved) + "/assets/" + ref["id"]
    for role in ("original", "attachment", "comparison", "preview"):
        response = await desk.get(link, params={"role": role})
        if role != expected_role or not keep:
            assert response.status_code == 404
        else:
            assert response.status_code == 200
            if kind == "code":
                assert response.json() == conflicts
            else:
                assert response.content == data
    assert store.objects.object_path(ref["sha256"]).exists() == keep
    anchors = [a for b in page["blocks"] for a in b["anchors"]]
    if kind == "code":
        lines = [a["detail"]["line"] for a in anchors if a["kind"] == "line_box"]
        assert lines == [1, 4]
        assert ("conflict_lines" in unit["evidence"]) == keep
        assert "right2" not in str(page)
    if kind == "attachment":
        assert any(a["kind"] == "attachment" for a in anchors) == keep
    assert counts(store)["refs"] == 1 + int(keep)
