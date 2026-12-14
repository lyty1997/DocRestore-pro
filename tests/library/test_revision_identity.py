# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""固定正文，仅改变修订语义中的一项。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from docrestore.library.candidate import Policy
from docrestore.library.contracts import Principal
from docrestore.library.schema import connect
from docrestore.library.selection import Choice, candidate, revision_facets, select
from docrestore.library.store import Store

from .admit_support import admit, approve, choice, compare, submit
from .code_support import code_task
from .stage_support import assert_unadmitted, counts, pasted, prepare
from .task_support import fixture_task


async def test_facets(
    store: Store, desk: AsyncClient, owner: Principal,
    tmp_path: Path, library_app: FastAPI,
) -> None:
    fx = fixture_task(tmp_path)
    library_app.state.task_manager = fx.manager
    preview = await prepare(desk, fx.request().model_dump())
    options = Choice.model_validate(choice(store, preview))
    with connect(store.path) as db:
        item = candidate(db, owner, preview["stage_id"], options, store.clock())
        selected = select(db, owner, item, options)
    meta = selected.metadata
    decision = meta.decision
    unit = selected.units[0]
    quality: dict[str, object] = {**meta.quality}
    cases: list[tuple[str, dict[str, object], dict[str, object]]] = [
        ("quality", {"quality": {**quality, "gaps": [{"after_image": "p"}]}}, {}),
        ("quality", {"quality": {**quality, "issues": []}}, {}),
        ("quality", {"quality": {**quality, "warnings": [
            {"code": "SEGMENT_TRUNCATED", "params": {"n": 2}},
        ]}}, {}),
        ("quality", {"quality": {**quality, "redaction_scope": "same_version"}}, {}),
        ("check", {"decision": decision.model_copy(update={"check": "verified"})}, {}),
        ("policy", {"decision": decision.model_copy(update={
            "policy": Policy(version=2),
        })}, {}),
        ("missing", {}, {"missing": []}),
        ("materials", {}, {"assets": []}),
        ("evidence", {}, {"evidence": {**unit.evidence, "precision": "text"}}),
        ("format", {"format": "txt"}, {}),
    ]
    for key, change, update in cases:
        diff = revision_facets(
            meta.model_copy(update=change), [unit.model_copy(update=update)],
        )
        assert {k for k in diff if diff[k] != selected.facets[k]} == {key}


@pytest.mark.parametrize("change", ["policy", "retained", "relax"])
async def test_variants(
    store: Store, desk: AsyncClient, change: str,
) -> None:
    payload = pasted("同文")
    payload["processing_policy"] = {"local_only": True}
    prior = await admit(desk, store, await prepare(desk, payload))
    if change == "policy":
        payload["processing_policy"] = {"local_only": True, "version": 2}
    if change == "relax":
        del payload["processing_policy"]
    item = await prepare(desk, payload)
    plan = choice(store, item, prior, keep=change != "retained")
    if change == "relax":
        response = await submit(desk, item, approve(plan))
        assert response.status_code == 403
        assert counts(store)["revisions"] == 1
        return
    diff = await compare(desk, item, plan)
    assert diff["changed"] == (
        ["policy"] if change == "policy" else ["evidence", "materials"]
    )
    saved = await admit(desk, store, item, prior, keep=change != "retained")
    assert not saved["reused"]
    assert counts(store)["revisions"] == 2

async def test_private_task_flag_is_not_same_as_explicit_local_only(
    store: Store, desk: AsyncClient, library_app: FastAPI, tmp_path: Path,
) -> None:
    fx = await code_task(tmp_path)
    library_app.state.task_manager = fx.manager
    payload = {**fx.request(1).model_dump(), "processing_policy": {"local_only": True}}
    item = await prepare(desk, payload)
    assert fx.task.pii is not None
    fx.task.pii.enable = True
    result = await submit(desk, item, approve(choice(store, item)))
    assert result.status_code == 409
    assert result.json()["code"] == "SNAPSHOT_CHANGED"
    assert_unadmitted(store)


@pytest.mark.parametrize("location", ["delivery", "object"])
async def test_unselected_original_must_still_match(
    store: Store, desk: AsyncClient, tmp_path: Path,
    library_app: FastAPI, location: str,
) -> None:
    fx = fixture_task(tmp_path)
    library_app.state.task_manager = fx.manager
    item = await prepare(desk, fx.request().model_dump())
    ref = item["units"][0]["assets"][0]["ref"]
    target = fx.photo if location == "delivery" else store.objects.object_path(
        ref["sha256"],
    )
    target.write_bytes(b"changed")
    result = await submit(desk, item, approve(choice(store, item, keep=False)))
    assert result.status_code == 409
    assert result.json()["code"] == "SNAPSHOT_CHANGED"
    assert_unadmitted(store)
