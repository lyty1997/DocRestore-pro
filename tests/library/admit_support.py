# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""通过真实工作台路由逐项确认并固定回执中的版本。"""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient, Response

from docrestore.library.contracts import new_id
from docrestore.library.store import Store

Json = dict[str, Any]


def choice(
    store: Store, item: Json, prior: Json | None = None,
    *, keep: bool = True,
) -> Json:
    return {
        "library_id": store.id, "snapshot": item["snapshot"],
        "policy_hash": item["policy_hash"],
        "policy_version": item["decision"]["policy"]["version"],
        "state_version": item["state_version"],
        "retained_ids": [
            a["ref"]["id"] for unit in item["units"]
            for a in unit.get("assets", []) if a["retainable"] and keep
        ],
        "collections": [],
        **({
            "intent": "append", "source_id": prior["source_id"],
            "expected_revision_id": prior["revision_id"],
        } if prior else {"intent": "new"}),
    }


def approve(
    selected: Json, acknowledged: list[str] | None = None,
) -> Json:
    return {**selected, "confirmed": True, "acknowledged_hashes": acknowledged or []}


def stage_url(item: Json) -> str:
    return f"staged-documents/{item['stage_id']}"


def url(receipt: Json) -> str:
    return f"sources/{receipt['source_id']}/revisions/{receipt['revision_id']}"


async def compare(desk: AsyncClient, item: Json, selection: Json) -> Json:
    response = await desk.post(stage_url(item) + "/comparison", json=selection)
    assert response.status_code == 200, response.text
    data: Json = response.json()
    return data


async def submit(
    desk: AsyncClient, item: Json, body: Json, key: str | None = None,
) -> Response:
    return await desk.post(
        stage_url(item) + "/library-import", json=body,
        headers={"Idempotency-Key": key or new_id()},
    )


async def admit(
    desk: AsyncClient, store: Store, item: Json, prior: Json | None = None,
    *, keep: bool = True, key: str | None = None,
) -> Json:
    selection = choice(store, item, prior, keep=keep)
    diff = await compare(desk, item, selection)
    result = await submit(desk, item, approve(selection, diff["same_hashes"]), key)
    assert result.status_code == 200, result.text
    receipt: Json = result.json()
    assert receipt["state"] == "admitted"
    assert receipt["reused"] == diff["reuse"]
    return receipt


async def read(desk: AsyncClient, receipt: Json, **params: str) -> Json:
    response = await desk.get(url(receipt) + "/blocks", params=params)
    assert response.status_code == 200, response.text
    result: Json = response.json()
    assert result["revision_id"] == receipt["revision_id"]
    return result
