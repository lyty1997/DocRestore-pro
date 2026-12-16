# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#194 准入、回执、保留范围与追加比较。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import DEFAULT, patch

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from docrestore.library.contracts import new_id
from docrestore.library.journal import history
from docrestore.library.schema import check_integrity, connect
from docrestore.library.store import Store
from docrestore.output.doc_meta_sidecar import DocMeta, write_doc_meta
from docrestore.output.exporters.json_exporter import build_document_json
from docrestore.pipeline.render import pdf
from tests.pipeline.test_pdf_ingest import _build_pipeline
from tests.support.pdf_fixtures import make_pdf

from .admit_support import (
    admit, approve, choice, compare, read, stage_url, submit, url,
)
from .stage_support import assert_unadmitted, counts, pasted, prepare
from .task_support import fixture_task


async def test_approval_and_lost_response(store: Store, desk: AsyncClient) -> None:
    item = await prepare(desk, pasted("# 来源\n\n首段\n\n末段"))
    grant = approve(choice(store, item))
    for missing in ("retained_ids", "confirmed", "collections", "policy_hash"):
        partial = {k: v for k, v in grant.items() if k != missing}
        assert (await submit(desk, item, partial)).status_code == 422
    assert (await desk.post(
        stage_url(item) + "/library-import", json=grant,
    )).status_code == 422
    for bad in (
        {"retained_ids": [new_id()]}, {"intent": "append"}, {"confirmed": 1},
        {"retained_ids": [item["units"][0]["body"]["id"]]},
    ):
        assert (await submit(desk, item, {**grant, **bad})).status_code == 422
    for bad in (
        {"snapshot": "0" * 64}, {"policy_version": 10}, {"state_version": 99},
        {"policy_hash": "0" * 64},
    ):
        bad_response = await submit(desk, item, {**grant, **bad})
        assert bad_response.json()["code"] == "SNAPSHOT_CHANGED"
    assert_unadmitted(store)
    key = new_id()
    first, second = await asyncio.gather(
        submit(desk, item, grant, key), submit(desk, item, grant, key),
    )
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    saved = first.json()
    assert not saved["reused"]
    assert saved["operation_id"] == item["operation_id"]
    assert "首段" not in first.text
    assert (await submit(desk, item, grant, key)).json() == saved
    conflict = await submit(desk, item, {**grant, "retained_ids": []}, key)
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert (await submit(desk, item, grant)).json()["code"] == "STAGE_CLOSED"
    assert (await desk.delete(stage_url(item))).status_code == 409
    state = counts(store)
    assert state["receipts"] == state["sources"] == state["revisions"] == 1
    assert state["jobs"] == 2
    assert state["blocks"] == state["anchors"] == 3
    assert state["refs"] == state["artifacts"] == 2
    assert state["objects"] == 1
    assert state["stage_units"] == 0
    listing = (await desk.get(f"libraries/{store.id}/entries")).json()
    assert len(listing["items"]) == 1
    assert not listing["items"][0]["collections"]
    info = (await desk.get("sources/" + saved["source_id"])).json()
    assert {j["kind"] for j in info["jobs"]} == {"fulltext", "suggestion"}
    assert {j["state"] for j in info["jobs"]} == {"waiting"}
    first_page = await read(desk, saved, limit="1")
    page = await read(desk, saved, cursor=first_page["next_cursor"])
    block = page["blocks"][0]
    assert block["parent_id"] == first_page["blocks"][0]["block_id"]
    assert block["text"].strip() == "首段"
    assert block["span"]["first_line"] == 3
    assert (await read(desk, saved, block_id=block["block_id"]))["blocks"] == [block]


async def test_confirm_same_bytes_after_export(
    store: Store, desk: AsyncClient,
) -> None:
    item = await prepare(desk, pasted("相同原件"))
    initial = approve(choice(store, item))
    assert (await desk.post(stage_url(item) + "/exports")).status_code == 200
    assert (await submit(desk, item, initial)).json()["code"] == "SNAPSHOT_CHANGED"
    item = (await desk.get(stage_url(item))).json()
    selected = choice(store, item, keep=False)
    original = item["units"][0]["assets"][0]["ref"]
    diff = await compare(desk, item, selected)
    assert diff["same_hashes"] == [original["sha256"]]
    rejected = await submit(desk, item, approve(selected))
    assert rejected.json()["code"] == "RETENTION_CONFIRMATION_REQUIRED"
    assert_unadmitted(store)
    saved = await admit(desk, store, item, keep=False)
    page = await read(desk, saved)
    assert page["units"][0]["assets"] == []
    assert page["units"][0]["evidence"] == {}
    assert page["blocks"][0]["text"] == "相同原件"
    link = url(saved) + "/assets/" + original["id"]
    assert (await desk.get(link, params={"role": "original"})).status_code == 404
    with connect(store.path) as db:
        assert db.execute("SELECT role FROM refs").fetchall()[0][0] == "body"
        assert db.execute("SELECT count(*) FROM refs").fetchone()[0] == 1
        query = "SELECT 1 FROM stages WHERE manifest IS NOT NULL"
        assert not db.execute(query).fetchone()


@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("alias", [True, False])
async def test_photo(
    desk: AsyncClient, tmp_path: Path, store: Store, library_app: FastAPI, keep: bool,
    alias: bool,
) -> None:
    fx = fixture_task(tmp_path)
    if alias:
        root = fx.sample.result.parent
        registered = root.with_name("alias")
        registered.symlink_to(root, target_is_directory=True)
        fx.task.output_dir = str(registered)
    library_app.state.task_manager = fx.manager
    with patch.object(fx.manager.pipeline, "process_tree") as ocr:
        item = await prepare(desk, fx.request().model_dump())
        ref = item["units"][0]["assets"][0]["ref"]
        saved = await admit(desk, store, item, keep=keep)
        ocr.assert_not_called()
    page = await read(desk, saved)
    assets = page["units"][0]["assets"]
    assert bool(assets) is keep
    path = url(saved) + "/assets/" + ref["id"]
    assert (await desk.get(path, params={"role": "comparison"})).status_code == 404
    photo = await desk.get(path, params={"role": "original"})
    assert store.objects.object_path(ref["sha256"]).exists() is keep
    if keep:
        assert photo.content == fx.photo.read_bytes()
    else:
        assert photo.status_code == 404
        assert ref["sha256"] not in str(page)
        assert ref["id"].encode() not in store.path.read_bytes()


async def test_pdf_limit_survives_cache_stage_and_revision(
    desk: AsyncClient, tmp_path: Path, store: Store, library_app: FastAPI,
) -> None:
    fx = fixture_task(tmp_path)
    library_app.state.task_manager = fx.manager
    root = tmp_path / "pdf"
    root.mkdir()
    path = root / "scan.pdf"
    fx.task.image_dir = str(root)
    output = fx.sample.result.parent
    pipe = _build_pipeline()
    pipe.config.pdf.max_pages = 1
    make_pdf(path, ["first", "last"])
    payload = fx.request().model_dump()
    for cached in (False, True):
        with patch.object(pdf, "_save_pdf_page", wraps=pdf._save_pdf_page) as save:
            fx.task.results = await pipe.process_tree(root, output)
        assert save.call_count == (0 if cached else 1)
        notice = {"code": "pdf_pages_truncated", "params": {"count": 1}}
        assert notice in [w.to_dict() for w in fx.task.results[0].warnings]
        exported = build_document_json(
            fx.sample.result, output / "images", detail="full",
        )
        warnings = exported["warnings"]
        assert isinstance(warnings, list)
        assert notice in warnings
        item = await prepare(desk, payload)
        assert notice in item["quality"]["warnings"]
        assert not item["units"][0]["assets"]
        if not cached:
            first = await admit(desk, store, item)
            stored = await read(desk, first)
            assert notice in stored["metadata"]["quality"]["warnings"]
    make_pdf(path, ["first", "second", "last"])
    fx.task.results = await pipe.process_tree(root, output)
    later = await prepare(desk, payload)
    assert later["units"][0]["text"] == item["units"][0]["text"]
    changes = await compare(desk, later, choice(store, later, first))
    assert "quality" in changes["changed"]
    assert not changes["reuse"]

    # 计划的两页中一页损坏，另有两页未计划，两个原因须各自计数。
    make_pdf(path, ["first", "second", "third", "last"])
    pipe.config.pdf.max_pages = 2
    with patch.object(pdf, "_save_pdf_page", wraps=pdf._save_pdf_page,
                      side_effect=[DEFAULT, OSError("bad page")]):
        fx.task.results = await pipe.process_tree(root, output)
    partial = await prepare(desk, payload)
    warnings = partial["quality"]["warnings"]
    assert {"code": "pdf_pages_truncated", "params": {"count": 2}} in warnings
    assert {"code": "pdf_pages_missing", "params": {"count": 1}} in warnings


async def test_changed_warning_and_stale_base(
    desk: AsyncClient, tmp_path: Path, store: Store, library_app: FastAPI,
) -> None:
    fx = fixture_task(tmp_path)
    library_app.state.task_manager = fx.manager
    payload = fx.request().model_dump()
    first = await prepare(desk, payload)
    prior = await admit(desk, store, first)
    same = await prepare(desk, payload)
    reused = await admit(desk, store, same, prior)
    assert reused["reused"]
    assert prior["revision_id"] == reused["revision_id"]
    assert counts(store)["jobs"] == 2
    stale = await prepare(desk, payload)
    write_doc_meta(fx.sample.result.parent, DocMeta())
    rejected = await submit(desk, stale, approve(choice(store, stale, prior)))
    assert rejected.json()["code"] == "SNAPSHOT_CHANGED"
    next_item = await prepare(desk, payload)
    assert first["units"][0]["text"] == next_item["units"][0]["text"]
    comparison = await compare(desk, next_item, choice(store, next_item, prior))
    assert comparison["changed"] == ["quality"]
    assert not comparison["reuse"]
    key = new_id()
    saved = await admit(desk, store, next_item, prior, key=key)
    assert saved["revision_id"] != prior["revision_id"]
    assert not saved["reused"]
    old = await read(desk, prior)
    current = await read(desk, saved)
    assert not old["current"]
    assert current["current"]
    assert old["metadata"]["quality"]["warnings"]
    assert not current["metadata"]["quality"]["warnings"]
    wrong_block = old["blocks"][0]["block_id"]
    assert (await desk.get(
        url(saved) + "/blocks", params={"block_id": wrong_block},
    )).status_code == 404
    another = await prepare(desk, payload)
    refused = await submit(desk, another, approve(choice(store, another, prior)))
    assert refused.json()["code"] == "REVISION_CHANGED"
    independent = await admit(desk, store, another)
    assert independent["source_id"] != saved["source_id"]
    assert counts(store)["jobs"] == 6
    fx.sample.result.unlink()
    body = approve(choice(store, next_item, prior))
    replay = await submit(desk, next_item, body, key)
    assert replay.json() == saved
    head, log = history(store.settings, store.id)
    assert head.sequence == 2
    assert [r.change.kind for r in log] == ["replace", "committed"]
    with connect(store.path) as db:
        check_integrity(db)
        assert db.execute(
            "SELECT count(*) FROM jobs WHERE state='superseded'"
        ).fetchone()[0] == 2

async def test_admitted_with_discard_cleanup_pending(
    store: Store, desk: AsyncClient,
) -> None:
    item = await prepare(desk, pasted("行一\r\n行二"))
    key = new_id()
    with patch.object(store.objects, "_remove", side_effect=OSError):
        saved = await admit(desk, store, item, keep=False, key=key)
        assert (await read(desk, saved))["current"]
        cleanup = "operations/" + item["operation_id"]
        outstanding = (await desk.get(cleanup)).json()
        assert outstanding["state"] == "discarding"
        assert outstanding["reason"] == "CLEANUP_FAILED"
        assert (await desk.get(stage_url(item))).status_code == 409
    repeated = await submit(desk, item, approve(choice(store, item, keep=False)), key)
    assert repeated.json() == saved
    assert (await desk.post(cleanup + "/cleanup")).json()["state"] == "admitted"
    assert counts(store)["jobs"] == 2
    assert counts(store)["objects"] == 1
    assert (await read(desk, saved))["current"]
