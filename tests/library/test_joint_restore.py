# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""跨入口同库备份和恢复。只用临时任务、真实渲染器及工作台权限。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI
from httpx import AsyncClient
from pptx import Presentation

from docrestore.api.library import Workspace, workspace
from docrestore.library import removals
from docrestore.library.contracts import Principal, new_id
from docrestore.library.restore import restore
from docrestore.library.store import Store
from docrestore.pipeline.render import pptx_to_markdown

from .admit_support import Json, admit, read, url
from .code_support import code_task
from .restore_support import lose_primary, medium
from .stage_support import counts, pasted, prepare
from .task_support import fixture_task


async def _files(desk: AsyncClient, receipt: Json, page: Json) -> dict[str, bytes]:
    files = {}
    for unit in page["units"]:
        for asset in unit["assets"]:
            ref = asset["ref"]
            path = url(receipt) + "/assets/" + ref["id"]
            result = await desk.get(path, params={"role": ref["role"]})
            assert result.status_code == 200
            files[ref["id"]] = result.content
    return files


async def _code_and_ppt(
    root: Path, store: Store, desk: AsyncClient, app: FastAPI,
) -> tuple[list[Json], Json]:
    fx = await code_task(root / "batch")
    app.state.task_manager = fx.manager
    items = await asyncio.gather(*(
        prepare(desk, fx.request(i).model_dump()) for i in (2, 0, 1)
    ))
    # 同名相对文件的三个版本分别来自三个目录，仅第二个放弃对照材料。
    results = [
        await admit(desk, store, item, keep=i != 1) for i, item in enumerate(items)
    ]
    excluded = items[1]["units"][0]["assets"][0]["ref"]
    assert await fx.manager.delete_task(fx.task.task_id) == ""
    slides = fixture_task(root / "slides")
    app.state.task_manager = slides.manager
    path = slides.photo.parent / "deck.pptx"
    ppt = Presentation()
    slide = ppt.slides.add_slide(ppt.slide_layouts[0])
    slide.shapes.title.text = slides.sample.query
    ppt.save(path)
    output = slides.sample.result.parent
    rendered = pptx_to_markdown(path, output, safe_stem=path.stem)
    slides.task.results[0].markdown = rendered.markdown
    item = await prepare(desk, slides.request().model_dump())
    results.append(await admit(desk, store, item))
    assert await slides.manager.delete_task(slides.task.task_id) == ""
    path.unlink()
    return results, excluded


async def test_mixed_library_after_loss(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient,
    library_app: FastAPI,
) -> None:
    fx = fixture_task(tmp_path / "doc")
    library_app.state.task_manager = fx.manager
    item = await prepare(desk, fx.request().model_dump())
    victim = await admit(desk, store, item)
    unit = item["units"][0]
    original = unit["assets"][0]["ref"]
    # 另一入口合法持有相同正文，不因此继承被删除来源的原图或页映射。
    text = await admit(desk, store, await prepare(desk, pasted(unit["text"])))
    assert await fx.manager.delete_task(fx.task.task_id) == ""
    fx.photo.unlink()
    versions, excluded = await _code_and_ppt(tmp_path, store, desk, library_app)
    versions.append(text)
    before = [await read(desk, entry) for entry in versions]
    assets = [
        await _files(desk, entry, page)
        for entry, page in zip(versions, before, strict=True)
    ]
    assert list(map(len, assets)) == [1, 0, 1, 1, 1]
    assert before[-1]["units"][0]["body"]["sha256"] == unit["body"]["sha256"]
    assert "pages" not in before[-1]["units"][0]["evidence"]
    media = medium(store, owner, tmp_path)
    assert not (media / "objects" / excluded["sha256"]).exists()
    result = removals.delete(
        store, owner, victim["source_id"], victim["revision_id"], new_id(),
    )
    assert result["shared_objects"] == 1
    lose_primary(store, tmp_path)
    report = restore(store.settings, media, publish=True)
    assert report.sources == report.revisions == len(versions)
    assert report.removed_sources == report.excluded_objects == 1
    assert report.objects == 8
    restored = Store(store.settings)
    await restored.start()
    try:
        library_app.state.library = restored
        library_app.dependency_overrides[workspace] = lambda: Workspace(restored, owner)
        assert (await desk.get(url(victim) + "/blocks")).status_code == 404
        assert not restored.objects.object_path(original["sha256"]).exists()
        assert not restored.objects.object_path(excluded["sha256"]).exists()
        for entry, page, files in zip(versions, before, assets, strict=True):
            current = await read(desk, entry)
            assert current == page
            assert await _files(desk, entry, current) == files
        assert counts(restored)["refs"] == 9
        assert counts(restored)["jobs"] == 0
    finally:
        await restored.shutdown()
