# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#196 停服工具的明确发布边界和脱敏回执。"""

import json
from pathlib import Path

import pytest
from httpx import AsyncClient

from docrestore.library.contracts import Principal
from docrestore.library.maintenance import main
from docrestore.library.store import Store

from .admit_support import admit
from .restore_support import lose_primary, medium
from .stage_support import pasted, prepare


async def test_explicit_publish(
    tmp_path: Path, store: Store, owner: Principal, desk: AsyncClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await admit(desk, store, await prepare(desk, pasted("只给阅读者")))
    backup = medium(store, owner, tmp_path)
    roots = store.settings
    options = [
        "--db-root", str(roots.db_root), "--library-root", str(roots.library_root),
        "--config-root", str(roots.config_root), "--backup", str(backup),
    ]
    for invalid in (["verify", "--publish"], ["restore"]):
        with pytest.raises(SystemExit) as rejected:
            main([*invalid, *options])
        assert rejected.value.code == 2
        assert "--publish" in capsys.readouterr().err
    assert main(["verify", *options]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "LIBRARY_ALREADY_OPEN"}
    assert main(["verify", "--db-root", "relative", *options[2:]]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "LIBRARY_SETTINGS_INVALID"}
    lose_primary(store, tmp_path)
    for command in (["verify"], ["restore", "--publish"]):
        assert main([*command, *options]) == 0
        raw = capsys.readouterr().out
        assert str(tmp_path) not in raw
        assert "只给阅读者" not in raw
        report = json.loads(raw)
        assert report["sources"] == 1
        assert report["published"] is (command[0] == "restore")
        assert store.path.exists() == report["published"]
