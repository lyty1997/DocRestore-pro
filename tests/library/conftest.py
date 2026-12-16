# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""不读真实用户内容，所有文件和身份均只在用例临时目录。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from docrestore.api.auth import require_auth
from docrestore.api.library import Workspace, router, workspace

from docrestore.library.contracts import Principal
from docrestore.library.settings import LibrarySettings
from docrestore.library.store import Store


@dataclass
class Clock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def settings(tmp_path: Path) -> LibrarySettings:
    return LibrarySettings(
        db_root=tmp_path / "db", config_root=tmp_path / "config",
        library_root=tmp_path / "library",
    )


@pytest.fixture
def store(settings: LibrarySettings, clock: Clock) -> Iterator[Store]:
    instance = Store(settings, clock=clock)
    instance.open()
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def owner(store: Store) -> Principal:
    return Principal(store.id, "owner")


@pytest.fixture
def library_app(store: Store, owner: Principal) -> FastAPI:
    app = FastAPI()
    app.state.library = store
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[require_auth] = lambda: None
    app.dependency_overrides[workspace] = lambda: Workspace(store, owner)
    return app


@pytest.fixture
async def desk(library_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=library_app), base_url="http://test/api/v1/",
    ) as client:
        yield client
