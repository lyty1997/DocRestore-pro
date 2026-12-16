# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""用空浏览器与四轮独立服务演练准入、删除、停服核查和恢复。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from docrestore.library.contracts import new_id
from docrestore.library.schema import connect
from docrestore.output.doc_meta_sidecar import (
    INCOMPLETE_ENTITY_NOTICE, DocMeta, write_doc_meta,
)
from docrestore.persistence.database import TaskDatabase
from tests.runtime.test_library_host import ROOT, live_server
from tests.support.wiki_rag_samples import WikiSamples, make_wiki_samples


async def seed(base: Path) -> WikiSamples:
    sample = make_wiki_samples(base / "outputs" / "delivery")
    task = new_id()
    images = base / "inputs" / "capture"
    images.mkdir(parents=True)
    db = TaskDatabase(str(base / "db/docrestore.db"))
    await db.initialize()
    try:
        await db.insert_task(task, "pending", str(images), str(sample.result.parent))
        await db.complete_task_with_results(
            task, "completed", [(str(sample.result), sample.result.stem, "")],
        )
    finally:
        await db.close()
    return sample


def browser(
    client: httpx.Client, phase: str, sample: WikiSamples, hold: Path, output: Path,
) -> None:
    node = shutil.which("node")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not node or not chrome:
        raise RuntimeError("需要 Node 和 Chrome")
    data = {
        "target": str(client.base_url).split("/api/")[0],
        "testIdentity": client.headers["authorization"].removeprefix("Bearer "),
        "chrome": chrome, "phase": phase, "hold": str(hold), "output": str(output),
        "notice": INCOMPLETE_ENTITY_NOTICE, "manual": str(sample.manual),
        "body": sample.result.read_text("utf-8"), "query": sample.query,
    }
    subprocess.run(  # noqa: S603 固定测试脚本，以本次合成输入运行
        [node, str(ROOT / "tests/support/library_browser.mjs")],
        cwd=ROOT, input=json.dumps(data), text=True, check=True, timeout=160,
        env={"NODE_PATH": os.environ.get("NODE_PATH", ""),
             "HOME": str(output), "PATH": os.defpath},
    )


def restore_copy(base: Path) -> None:
    """只移走本轮临时目录内的合成主库，保留独立控制目录。"""
    (folder,) = (base / "library/backups").iterdir()
    medium = shutil.copytree(folder, base / "offline" / folder.name)
    manifest = json.loads((medium / "manifest.json").read_bytes())
    assert manifest["counts"]["sources"] == 3
    assert manifest["counts"]["revisions"] == 4
    assert len(manifest["objects"]) == 3
    failed = base / "failed"
    failed.mkdir()
    database = base / "db/library.db"
    database.rename(failed / "library.db")
    (base / "library/objects").rename(failed / "objects")
    for action in ("verify", "restore"):
        publish = action == "restore"
        command = [
            sys.executable, "-B", "-m", "docrestore.library.maintenance", action,
            "--db-root", str(base / "db"), "--config-root", str(base / "config"),
            "--library-root", str(base / "library"), "--backup", str(medium),
        ]
        if publish:
            command.append("--publish")
        run = subprocess.run(  # noqa: S603 仓内命令，仅访问本轮合成实例
            command, env={"PATH": os.defpath, "PYTHONPATH": str(ROOT / "backend")},
            cwd=base, capture_output=True, check=True, timeout=45,
        )
        report = json.loads(run.stdout)
        assert database.exists() is publish
        assert report["published"] is publish
        assert report["from_sequence"] == 2
        assert report["to_sequence"] == 3
        assert report["sources"] == report["revisions"] == report["objects"] == 2
        assert report["excluded_objects"] == report["removed_sources"] == 1
        print(action, {k: v for k, v in report.items() if type(v) is int})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    out = parser.parse_args().output.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as parent:
        base = Path(parent)
        sample = asyncio.run(seed(base))
        hold = base / "hold"
        with live_server(base, None, enabled=True, hold=hold) as client:
            browser(client, "before", sample, hold, out)
            hold.touch()
            result = client.post("staged-documents", json={
                "kind": "text", "format": "txt", "name": sample.distractor.name,
                "body": sample.distractor.read_text("utf-8"),
            })
            assert result.status_code == 202
        with live_server(base, None, enabled=True, hold=hold) as client:
            browser(client, "after", sample, hold, out)
            with connect(base / "db/library.db") as db:
                print("暂存终态", [tuple(row) for row in db.execute(
                    "SELECT state,count(*) FROM stages GROUP BY state"
                )])
                for name in ("sources", "revisions", "jobs", "blocks", "anchors"):
                    count = db.execute(
                        f"SELECT count(*) FROM {name}"  # noqa: S608
                    ).fetchone()[0]
                    assert count == 0
            browser(client, "admission", sample, hold, out)
            write_doc_meta(sample.result.parent, DocMeta())
            browser(client, "append", sample, hold, out)
            with connect(base / "db/library.db") as db:
                for name, expected in (
                    ("sources", 3), ("revisions", 4), ("jobs", 8),
                ):
                    value = db.execute(
                        f"SELECT count(*) FROM {name}"  # noqa: S608
                    ).fetchone()[0]
                    assert value == expected
                print("录入终态", [tuple(row) for row in db.execute(
                    "SELECT state,count(*) FROM jobs GROUP BY state"
                )])
                links = [
                    f"sources/{row[0]}/revisions/{row[1]}/blocks"
                    for row in db.execute(
                        """SELECT s.id,r.id FROM sources s JOIN revisions r
                        ON r.source=s.id WHERE s.name='document'"""
                    )
                ]
                other = db.execute(
                    "SELECT id,current_revision_id FROM sources WHERE name='manual.md'"
                ).fetchone()
                link = f"sources/{other[0]}/revisions/{other[1]}/blocks"
            before = client.get(link)
            assert before.status_code == 200
            assert len(links) == 2
            browser(client, "remove", sample, hold, out)
            assert all(client.get(link).status_code == 404 for link in links)
        with live_server(base, None, enabled=True, hold=hold) as client:
            assert all(client.get(link).status_code == 404 for link in links)
            with connect(base / "db/library.db") as db:
                assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
                assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 4
            print("重启后两个旧链接都停读，剩余 2 个来源与 4 项待办")
        restore_copy(base)
        with live_server(base, None, enabled=True, hold=hold) as client:
            assert all(client.get(path).status_code == 404 for path in links)
            assert client.get(link).json() == before.json()
            with connect(base / "db/library.db") as db:
                for name in ("jobs", "grants", "stages", "backup_runs", "cursors"):
                    assert db.execute(
                        f"SELECT count(*) FROM {name}"  # noqa: S608
                    ).fetchone()[0] == 0
            print("原实例恢复后重启，A 两版继续停读，B 固定版本和锚点完全一致")


if __name__ == "__main__":
    main()
