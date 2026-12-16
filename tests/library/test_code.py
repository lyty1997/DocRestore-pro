# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#191 同名源码、逐行映射、同版冲突与兼容部分稿。"""

import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from docrestore.api import routes
from docrestore.api.errors import ApiBusinessError
from docrestore.api.routes import update_task_code_file
from docrestore.api.schemas import UpdateCodeFileRequest
from docrestore.library.contracts import LibraryError, Principal, canonical, digest
from docrestore.library.delivery import current_delivery
from docrestore.library.store import Store
from docrestore.models import PipelineWarning
from docrestore.output.code_layout_sidecar import (
    CODE_LAYOUT_FILENAME, build_code_layout, build_refined_line_map, write_code_layout,
)
from docrestore.output.code_renderer import CODE_MODE_MARKER_FILENAME, render_code_files
from docrestore.output.doc_meta_sidecar import (
    INCOMPLETE_ENTITY_NOTICE,
    DocMeta,
    WarningEntry,
    write_doc_meta,
)
from docrestore.persistence.database import TaskDatabase
from docrestore.processing.code_file_grouping import SourceFile, group_into_files

from .code_support import _column, code_task
from .task_support import fixture_task


@pytest.mark.parametrize("refined", [False, True])
async def test_collapsed_gap_uses_actual_line_numbers(
    tmp_path: Path, store: Store, owner: Principal, refined: bool,
) -> None:
    fx = fixture_task(tmp_path)
    fx.task.results[0].warnings = [PipelineWarning("code_files_summary", {"files": 1})]
    numbers = [1, *range(60, 121)]
    column = _column("page", [f"x{n}" for n in numbers])
    column.meta.filename = column.meta.path = "sample.py"
    for row, n in zip(column.column.lines, numbers, strict=True):
        row.line_no = n
    source, = group_into_files([column])
    assert "code.grouping.large_gap_collapsed" in source.flags
    original = source.merged_text
    if refined:
        source.merged_text = original.replace("x1\n", "rewritten\n", 1)
        source.refined_line_map = build_refined_line_map(
            original, source.merged_text, 1,
        )
    folder = fx.sample.result.parent
    rendered = await render_code_files([source], folder)
    layout = build_code_layout(rendered.delivered_sources)
    assert layout is not None
    write_code_layout(folder, layout)
    item = await fx.prepare(store, owner)
    unit, = item.units
    boxes = unit.evidence["boxes"]
    assert isinstance(boxes, list)
    rows = source.merged_text.splitlines()
    expected = {rows.index(f"x{n}") + 1: n for n in numbers if not refined or n != 1}
    assert {b["line"]: b["line_no"] for b in boxes if isinstance(b, dict)} == expected
    assert layout.files[0].line_map[rows.index("x117")] == 117
    # 还原旧索引及其有效摘要。即使旧版布局自洽，也不能证明大缺口后的位置。
    path = folder / "files-index.json"
    entry, = json.loads(path.read_bytes())
    entry.pop("line_map_basis")
    binding = entry.pop("source_binding")
    binding["index"] = digest(canonical(entry))
    entry["source_binding"] = binding
    path.write_bytes(canonical([entry]))
    legacy = await fx.prepare(store, owner)
    assert legacy.units[0].evidence["boxes"] == []
    assert "CODE_BOXES_UNAVAILABLE" in legacy.units[0].missing


async def test_hidden_source_and_collision_still_deliver(
    tmp_path: Path, store: Store, owner: Principal,
) -> None:
    fx = fixture_task(tmp_path)
    paths = [".github/scripts/verify.py", "_github/scripts/verify.py", "src/m.py",
             "src/.config", "src/_config/init.py"]
    sources = [
        SourceFile(p, Path(p).name, "python", [_column(str(i), [str(i)])],
                   str(i), 1, (5, 5))
        for i, p in enumerate(paths)
    ]
    fx.task.results[0].warnings = [
        PipelineWarning("code_files_summary", {"files": len(paths)}),
    ]
    root = fx.sample.result.parent
    rendered = await render_code_files(sources, root)
    layout = build_code_layout(rendered.delivered_sources)
    assert layout is not None
    write_code_layout(root, layout)
    key = fx.task.task_id
    with patch.object(routes, "_get_manager", return_value=fx.manager):
        index = await routes.get_task_files_index(key)
        assert index[0]["original_path"] == paths[0]
        assert len({e["path"] for e in index}) == len(paths)
        with pytest.raises(ApiBusinessError) as hidden:
            await routes.get_task_code_file(key, paths[0])
        assert hidden.value.status_code == 404
        reply = await routes.download_task_result(key)
        with zipfile.ZipFile(io.BytesIO(bytes(reply.body))) as archive:
            for entry, src in zip(index, sources, strict=True):
                name = str(entry["path"])
                read = await routes.get_task_code_file(key, name)
                assert read.body == archive.read("files/" + name) == (
                    src.merged_text + "\n"
                ).encode()
    item = await fx.prepare(store, owner)
    assert [u.name for u in item.units] == [e["path"] for e in index]
    assert all(u.evidence["precision"] == "line_box" for u in item.units)
    private = await render_code_files(sources, tmp_path / "private", private=True)
    entries = json.loads(private.index_path.read_bytes())
    assert [e["path"] for e in entries] == [e["path"] for e in index]
    assert all("original_path" not in e for e in entries)


@pytest.mark.parametrize(("original", "final"), [
    ("a\nb\n", "a\nb\n"), ("a\nb", "a\nnew\n"), ("a\nb", "a\nb"),
    ("a\nb\n\n", "a\nb\n\n"),
])
async def test_bound_line_endings(
    tmp_path: Path, owner: Principal, store: Store, original: str, final: str,
) -> None:
    fx = fixture_task(tmp_path)
    fx.task.results[0].warnings = [PipelineWarning("code_files_summary", {"files": 1})]
    rows = original.split("\n")
    source = SourceFile(
        "a.py", "a.py", "python", [_column("first", rows)],
        final, len(rows), (5, 4 + len(rows)),
        refined_line_map=build_refined_line_map(original, final, 5),
    )
    folder = fx.sample.result.parent
    await render_code_files([source], folder)
    layout = build_code_layout([source])
    assert layout is not None
    write_code_layout(folder, layout)
    item = await fx.prepare(store, owner)
    unit, = item.units
    assert "CODE_BOXES_UNAVAILABLE" not in unit.missing
    boxes = unit.evidence["boxes"]
    assert isinstance(boxes, list)
    assert [b["line"] for b in boxes if isinstance(b, dict)] == (
        [1, 2] if original == final else [1]
    )
    assert store.objects.read(item.attempt.holder, unit.body) == (
        final if final.endswith("\n") else final + "\n"
    ).encode()


async def test_code_per_document(
    tmp_path: Path, owner: Principal, store: Store,
) -> None:
    fx = await code_task(tmp_path)
    for number, label in enumerate(("root", "left", "right")):
        item = await fx.prepare(store, owner, number)
        directory = fx.task.results[number].output_path.parent
        raw = (directory / "files-index.json").read_bytes()
        index = json.loads(raw)[0]
        unit, = item.units
        body = store.objects.read(item.attempt.holder, unit.body)
        assert body == (directory / "files" / unit.name).read_bytes()
        assert body.startswith(label.encode())
        assert digest(body) == index["source_binding"]["body"]
        assert unit.evidence["precision"] == "line_box"
        boxes = unit.evidence["boxes"]
        assert isinstance(boxes, list)
        assert [b["line"] for b in boxes if isinstance(b, dict)] == [1, 4]
        assert all(b["page"] == label + ".col0" for b in boxes if isinstance(b, dict))
        assert unit.evidence["conflict_lines"] == [5]
        material, = unit.assets
        assert material.ref.role == "comparison"
        assert material.comparison_kind == "ocr"
        conflict = store.objects.read(item.attempt.holder, material.ref)
        assert json.loads(conflict) == index["line_conflicts"]
        assert label + "2" not in item.model_dump_json()


@pytest.mark.parametrize("variant", ["edited", "legacy", "missing", "map", "index"])
async def test_text_only(
    tmp_path: Path, store: Store, owner: Principal, variant: str,
) -> None:
    fx = await code_task(tmp_path)
    directory = fx.task.results[2].output_path.parent
    path = directory / "files-index.json"
    layout = directory / CODE_LAYOUT_FILENAME
    source = directory / "files/src/m.py"
    if variant == "edited":
        text = source.read_bytes().replace(directory.name.encode(), b"xxxxx")
        source.write_bytes(text)
    elif variant == "missing":
        layout.unlink()
    elif variant == "map":
        raw = json.loads(layout.read_bytes())
        raw["files"][0]["line_map"][1] = raw["files"][0]["line_map"][0]
        layout.write_bytes(canonical(raw))
    else:
        index = json.loads(path.read_bytes())
        if variant == "legacy":
            index[0].pop("source_binding")
        else:
            index[0]["line_no_range"][0] += 1
        path.write_bytes(canonical(index))
    item = await fx.prepare(store, owner, 2)
    unit = item.units[0]
    assert unit.evidence["precision"] == "file_line"
    assert unit.evidence["boxes"] == []
    assert store.objects.read(item.attempt.holder, unit.body) == source.read_bytes()
    if variant not in {"missing", "map"}:
        assert "CODE_MAPPING_UNVERIFIED" in unit.missing
        assert unit.assets == []
        assert not unit.evidence.get("quality")


@pytest.mark.parametrize(("variant", "reason"), [
    ("index", "CODE_INDEX_REQUIRED"), ("file", "CODE_FILE_MISSING"),
    ("duplicate", "CODE_PATH_AMBIGUOUS"), ("link", "RESULT_NOT_DELIVERED"),
    ("alias", "CODE_PATH_AMBIGUOUS"), ("unknown", "CODE_INDEX_INVALID"),
])
async def test_deny_incomplete(
    tmp_path: Path, owner: Principal, store: Store, variant: str, reason: str,
) -> None:
    fx = await code_task(tmp_path)
    directory = fx.task.results[1].output_path.parent
    path = directory / "files-index.json"
    source = directory / "files/src/m.py"
    if variant == "index":
        path.unlink()
    elif variant == "unknown":
        path.write_bytes(canonical({"version": 2}))
    elif variant in {"link", "file"}:
        source.unlink()
        if variant == "link":
            source.symlink_to(directory.parent / "files/src/m.py")
    else:
        index = json.loads(path.read_bytes())
        if variant == "duplicate":
            index.append(index[0])
            # 数量与登记一致，单独验证相同路径不能重复。
            fx.task.results[1].warnings = [
                PipelineWarning("code_files_summary", {"files": 2}),
            ]
        else:
            index[0]["path"] = "../" + index[0]["path"]
        path.write_bytes(canonical(index))
    with pytest.raises(LibraryError, match=reason):
        await fx.prepare(store, owner, 1)
    assert not any(store.objects.usage().values())
    assert (await fx.prepare(store, owner, 2)).format == "code"


async def test_partial_compatibility(
    tmp_path: Path, owner: Principal, store: Store,
) -> None:
    fx = await code_task(tmp_path)
    path = fx.task.results[1].output_path
    (path.parent / "files-index.json").unlink()
    (path.parent / CODE_LAYOUT_FILENAME).unlink()
    (path.parent / CODE_MODE_MARKER_FILENAME).touch()
    with pytest.raises(LibraryError, match="CODE_INDEX_REQUIRED"):
        await fx.prepare(store, owner, 1)
    content = INCOMPLETE_ENTITY_NOTICE + "\n\n" + path.read_text("utf-8")
    path.write_text(content, "utf-8")
    item = await fx.prepare(store, owner, 1)
    assert item.format == "code"
    assert item.decision.isolated
    assert len(item.refs) == 1
    saved = store.objects.read(item.attempt.holder, item.units[0].body)
    assert saved == path.read_bytes()


@pytest.mark.parametrize("change", ["put", "file", "layout", "index", "missing"])
async def test_task_layout_requires_matching_code_evidence(
    tmp_path: Path, change: str,
) -> None:
    fx = await code_task(tmp_path)
    directory = fx.task.results[0].output_path.parent
    task_id = fx.task.task_id
    with patch("docrestore.api.routes._get_manager", return_value=fx.manager):
        payload = await routes.get_task_code_layout(task_id)
        name = payload.files[0].path
        path = directory / "files" / name
        text = path.read_text("utf-8").upper()
        if change == "put":
            edit = UpdateCodeFileRequest(content=text)
            await update_task_code_file(task_id, name, edit)
        elif change == "file":
            path.write_text(text, "utf-8")
        elif change == "layout":
            changed = json.loads((directory / CODE_LAYOUT_FILENAME).read_bytes())
            changed["files"][0]["lines"][0]["bbox"][0] += 1
            (directory / CODE_LAYOUT_FILENAME).write_bytes(canonical(changed))
        elif change == "index":
            changed = json.loads((directory / "files-index.json").read_bytes())
            changed[0]["line_no_range"][0] += 1
            (directory / "files-index.json").write_bytes(canonical(changed))
        else:
            (directory / "files-index.json").unlink()
        with pytest.raises(ApiBusinessError) as error:
            await routes.get_task_code_layout(task_id)
        assert error.value.status_code == 404
        sibling = await routes.get_task_code_layout(task_id, "left")
        assert sibling.files[0].path == name


async def test_declared_count_and_edit_lock(
    tmp_path: Path, owner: Principal, store: Store,
) -> None:
    fx = await code_task(tmp_path)
    with patch("docrestore.api.routes._get_manager", return_value=fx.manager):
        async with current_delivery(store, fx.manager, fx.request()) as selected:
            unit = selected.units[0]
            edit = UpdateCodeFileRequest(content=unit.body.decode().upper())
            with pytest.raises(ApiBusinessError) as blocked:
                await update_task_code_file(fx.task.task_id, unit.name, edit)
            assert blocked.value.status_code == 409
        await update_task_code_file(fx.task.task_id, unit.name, edit)
    changed = await fx.prepare(store, owner)
    assert changed.units[0].evidence["boxes"] == []
    assert changed.provenance["seal"] != selected.seal
    fx.task.results[1].warnings = [PipelineWarning("code_files_summary", {"files": 2})]
    with pytest.raises(LibraryError, match="CODE_INDEX_INCOMPLETE"):
        await fx.prepare(store, owner, 1)


async def test_conflicting_box_does_not_replace_missing_winner(
    tmp_path: Path, owner: Principal, store: Store,
) -> None:
    fx = await code_task(tmp_path, missing_winner=True)
    item = await fx.prepare(store, owner, 2)
    boxes = item.units[0].evidence["boxes"]
    assert isinstance(boxes, list)
    assert [b["line"] for b in boxes if isinstance(b, dict)] == [4]
    assert item.units[0].evidence["conflict_lines"] == [5]


@pytest.mark.parametrize("result_count", [None, 1])
async def test_sidecar_count_is_checked_per_item(
    tmp_path: Path, owner: Principal, store: Store, result_count: int | None,
) -> None:
    fx = await code_task(tmp_path)
    result = fx.task.results[1]
    result.warnings = [] if result_count is None else [
        PipelineWarning("code_files_summary", {"files": result_count}),
    ]
    directory = result.output_path.parent
    write_doc_meta(directory, DocMeta(warnings=[
        WarningEntry("code_files_summary", {"files": 2}),
    ]))
    if result_count is None:
        # 本轮未登记代码汇总，旧索引、旧元数据和请求模式都不能单独证明归属。
        fx.task.code = fx.manager.pipeline.config.code.model_copy(
            update={"enable": True},
        )
        with pytest.raises(LibraryError, match="RESULT_NOT_DELIVERED"):
            await fx.prepare(store, owner, 1)
        return
    with pytest.raises(LibraryError, match="CODE_INDEX_INCOMPLETE"):
        await fx.prepare(store, owner, 1)
    assert len((await fx.prepare(store, owner, 2)).units) == 1
    write_doc_meta(directory, DocMeta(warnings=[
        WarningEntry("code_files_summary", {"files": "1"}),
    ]))
    assert len((await fx.prepare(store, owner, 1)).units) == 1


async def test_code_edit_failure_restores_file_and_index(tmp_path: Path) -> None:
    fx = await code_task(tmp_path)
    root = fx.task.results[0].output_path.parent
    index = root / "files-index.json"
    file = root / "files/src/m.py"
    before = file.read_bytes(), index.read_bytes()
    edit = UpdateCodeFileRequest(content="x = 4\n")
    put = fx.manager.storage.put
    calls = 0

    async def fail_second(key: str, data: bytes | Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("第二次写入失败")
        await put(key, data)

    with (
        patch("docrestore.api.routes._get_manager", return_value=fx.manager),
        patch.object(fx.manager.storage, "put", side_effect=fail_second),
        pytest.raises(ApiBusinessError) as blocked,
    ):
        await update_task_code_file(fx.task.task_id, "src/m.py", edit)
    assert blocked.value.status_code == 500
    assert (file.read_bytes(), index.read_bytes()) == before


async def test_code_edit_requires_output_ownership(tmp_path: Path) -> None:
    fx = await code_task(tmp_path)
    root = fx.task.results[0].output_path.parent
    index = root / "files-index.json"
    file = root / "files/src/m.py"
    before = file.read_bytes(), index.read_bytes()
    edit = UpdateCodeFileRequest(content=before[0].decode().upper())
    disconnected = TaskDatabase(str(tmp_path / "unavailable.db"))
    with patch("docrestore.api.routes._get_manager", return_value=fx.manager):
        with (
            patch.object(fx.manager, "_db", disconnected),
            pytest.raises(ApiBusinessError) as blocked,
        ):
            await update_task_code_file(fx.task.task_id, "src/m.py", edit)
        assert blocked.value.status_code == 503
        assert (file.read_bytes(), index.read_bytes()) == before
        await update_task_code_file(fx.task.task_id, "src/m.py", edit)
        assert file.read_bytes() == edit.content.encode()
