# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""本人工作台 HTTP 轮询及读回，供逐项和联验共用。"""

from __future__ import annotations

import asyncio
from typing import Any

from httpx import AsyncClient

from docrestore.library.schema import connect, tables_at, VERSION
from docrestore.library.store import Store


def pasted(text: str, days: int = 30) -> dict[str, object]:
    return {"kind": "text", "format": "markdown", "body": text, "retention_days": days}


async def wait_item(
    desk: AsyncClient, operation: str, expected: str = "pending",
) -> dict[str, Any]:
    async with asyncio.timeout(15):
        while True:
            response = await desk.get("operations/" + operation)
            assert response.status_code == 200
            item: dict[str, Any] = response.json()
            if item["state"] != "preparing":
                assert item["state"] == expected, item.get("reason")
                return item
            await asyncio.sleep(0.01)


async def prepare(
    desk: AsyncClient, payload: dict[str, object], expected: str = "pending",
    *, key: str | None = None,
) -> dict[str, Any]:
    result = await desk.post(
        "staged-documents", json=payload,
        headers={"Idempotency-Key": key} if key else {},
    )
    assert result.status_code == 202, result.text
    item = await wait_item(desk, result.json()["operation_id"], expected)
    if expected == "failed":
        return item
    preview = await desk.get("staged-documents/" + item["stage_id"])
    assert preview.status_code == 200, preview.text
    data: dict[str, Any] = preview.json()
    return data


def counts(store: Store) -> dict[str, int]:
    with connect(store.path) as db:
        return {
            table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608
            for table in tables_at(VERSION)
        }


def assert_unadmitted(store: Store) -> None:
    tables = counts(store)
    assert not {name: count for name, count in tables.items()
                if count and name in {"sources", "revisions", "blocks", "anchors",
                                      "jobs", "vectors", "chunks", "suggestions"}}
