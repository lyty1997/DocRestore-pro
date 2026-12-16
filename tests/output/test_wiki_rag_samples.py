# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""核对 #172 的合成资料能提供预期证据。未实现的 Wiki 路由另行验收。"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from markdown_it import MarkdownIt
from PIL import Image

from docrestore.api.routes import _build_result_zip_bytes
from docrestore.output.code_renderer import CODE_MODE_MARKER_FILENAME
from docrestore.output.doc_meta_sidecar import (
    INCOMPLETE_ENTITY_NOTICE,
    DocMeta,
    write_doc_meta,
)
from docrestore.output.exporters.json_exporter import build_document_json
from tests.support.wiki_rag_samples import (
    make_correction_batch,
    make_group_budget_table,
    make_original_variant,
    make_scope_distractors,
    make_wiki_samples,
)


def test_export_distinguishes_equal_paragraphs_without_images(tmp_path: Path) -> None:
    """同文页标只证明有两个候选位置，不能凭空恢复图片和精确框。"""
    sample = make_wiki_samples(tmp_path)
    payload = build_document_json(sample.result, sample.result.parent / "images")
    document = payload["document"]
    assert isinstance(document, dict)
    source = sample.result.read_text(encoding="utf-8")
    assert document["markdown"] == source
    lines = source.splitlines()
    assert lines[4] == lines[8]
    assert sample.query in lines[2]
    paragraphs = [b for b in document["blocks"] if b["type"] == "paragraph"]
    assert [b["text"] for b in paragraphs] == [lines[2], lines[4], lines[8]]
    repeated = paragraphs[1:]
    assert len({b["index"] for b in repeated}) == len(repeated)
    assert tuple(b["geometry"]["page"] for b in repeated) == sample.pages
    assert all(b["geometry"]["bbox"] is None for b in repeated)
    assert all(b["geometry"]["match"]["method"] == "page_only" for b in repeated)
    assert payload["assets"] == []
    assert payload["warnings"] == [
        {"code": sample.warning.code, "params": sample.warning.params},
    ]


def test_incomplete_result_keeps_notice_and_warning(tmp_path: Path) -> None:
    """即使交付目录相同，未完成的检查也必须能从导出结果中辨认。"""
    sample = make_wiki_samples(tmp_path)
    payload = build_document_json(
        sample.result, sample.result.parent / "images", incomplete=True,
    )
    document = payload["document"]
    assert isinstance(document, dict)
    assert document["markdown"].startswith(INCOMPLETE_ENTITY_NOTICE)
    warnings = payload["warnings"]
    assert isinstance(warnings, list)
    assert {w["code"] for w in warnings} == {
        sample.warning.code, "pii_entity_check_incomplete",
    }


@pytest.mark.parametrize("incomplete", [False, True])
def test_archive_signals_depend_on_formats(tmp_path: Path, incomplete: bool) -> None:
    """同一成稿用默认下载和附 JSON 对照，检查独立下载的正文仍能表达检查状态。"""
    sample = make_wiki_samples(tmp_path)
    for include_json in (False, True):
        data = _build_result_zip_bytes(
            sample.result.parent, [], export_formats=["json"] if include_json else [],
            incomplete_dirs=[""] if incomplete else [],
        )
        with ZipFile(BytesIO(data)) as archive:
            text = archive.read(sample.result.name).decode()
            assert text.startswith(INCOMPLETE_ENTITY_NOTICE) == incomplete
            assert text.endswith(sample.result.read_text(encoding="utf-8"))
            if not include_json:
                assert archive.namelist() == [sample.result.name]
                continue
            payload = json.loads(archive.read("document.json"))
            assert payload["document"]["markdown"] == text
            warnings = {entry["code"] for entry in payload["warnings"]}
            assert ("pii_entity_check_incomplete" in warnings) == incomplete


def test_partial_code_archive_has_no_private_mode_marker(tmp_path: Path) -> None:
    """缺代码清单的部分稿不能指望内部模式文件随包交付。"""
    sample = make_wiki_samples(tmp_path)
    out = sample.result.parent
    (out / CODE_MODE_MARKER_FILENAME).touch()
    data = _build_result_zip_bytes(out, [], code_dirs=[""], incomplete_dirs=[""])
    with ZipFile(BytesIO(data)) as archive:
        assert archive.namelist() == [sample.result.name]
        text = archive.read(sample.result.name).decode()
        assert text.startswith(INCOMPLETE_ENTITY_NOTICE)


def test_quality_can_change_without_a_body_change(tmp_path: Path) -> None:
    """正文完全相同的两次导出，仅可归属的告警不同。"""
    sample = make_wiki_samples(tmp_path)
    out = sample.result.parent
    before = build_document_json(sample.result, out / "images")
    write_doc_meta(out, DocMeta())
    after = build_document_json(sample.result, out / "images")
    assert before.keys() == after.keys()
    assert {key for key in before if before[key] != after[key]} == {"warnings"}


def test_original_is_separate_from_the_delivered_text(tmp_path: Path) -> None:
    """取消测试需能区分独立原图和仍需保留的正文。"""
    sample, photo = make_original_variant(tmp_path)
    assert photo.name == sample.pages[0]
    assert not photo.is_relative_to(sample.result.parent)
    assert photo.read_bytes() != sample.result.read_bytes()
    with Image.open(photo) as image:
        image.verify()


def test_markdown_hits_and_table_positions(tmp_path: Path) -> None:
    """直入两份文件均含查询词，限域必须依赖实际分类。"""
    sample = make_wiki_samples(tmp_path)
    parser = MarkdownIt().enable("table")
    for path, line in ((sample.manual, 3), (sample.distractor, 1)):
        text = path.read_text(encoding="utf-8")
        tokens = parser.parse(text)
        hits = [t for t in tokens if t.type == "inline" and sample.query in t.content]
        assert [t.map for t in hits] == [[line - 1, line]]
        assert hits[0].content == text.splitlines()[line - 1]
    manual = parser.parse(sample.manual.read_text(encoding="utf-8"))
    assert [t.map for t in manual if t.type == "tr_open"] == [[4, 5], [6, 7]]


def _bigram_text(text: str) -> str:
    """仅用于基准实验，把连续汉字转换为 FTS5 可分词的重叠二元词。"""
    def split(match: re.Match[str]) -> str:
        word = match.group()
        pairs = " ".join(word[i:i + 2] for i in range(len(word) - 1))
        return f" {pairs} "

    return re.sub(r"[\u4e00-\u9fff]+", split, text)


def test_distractors_fill_the_fts_candidate_budget(tmp_path: Path) -> None:
    """用真实 FTS5 比较截断前后的范围过滤，只验证夹具有区分度。"""
    sample = make_wiki_samples(tmp_path)
    outside = make_scope_distractors(tmp_path / "outside", sample.query)
    inside = (sample.result, sample.manual)
    assert len({path.read_bytes() for path in outside}) == len(outside) == 30
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(body, allowed UNINDEXED)")
        for path in (*inside, *outside):
            body = _bigram_text(path.read_text(encoding="utf-8"))
            db.execute("INSERT INTO docs VALUES (?, ?)", (body, path in inside))
        ranked = db.execute(
            "SELECT rowid, allowed, bm25(docs) FROM docs WHERE docs MATCH ? "
            "ORDER BY bm25(docs), rowid", (sample.query,),
        ).fetchall()
        assert len(ranked) == len(inside) + len(outside)
        assert ranked[29][2] < ranked[30][2]
        assert not [row for row in ranked[:30] if row[1]]
        filtered = db.execute(
            "SELECT rowid FROM docs WHERE docs MATCH ? AND allowed = 1 "
            "ORDER BY bm25(docs), rowid LIMIT 30", (sample.query,),
        ).fetchall()
        assert {row[0] for row in filtered} == {row[0] for row in ranked if row[1]}
        assert len(filtered) == len(inside)


@pytest.mark.parametrize("conflict", [True, False])
def test_seven_distinct_evidence_groups(tmp_path: Path, conflict: bool) -> None:
    """从输入还原七组证据，区分第七个主体和原主体的第二种值。"""
    path = make_group_budget_table(tmp_path / "groups", conflict=conflict)
    source = path.read_text(encoding="utf-8")
    tokens = MarkdownIt().enable("table").parse(source)
    cells = [token.content for token in tokens if token.type == "inline"]
    header = source.splitlines()[0].split("|")[1:-1]
    assert cells[:2] == [cell.strip() for cell in header]
    rows = list(zip(cells[2::2], cells[3::2], strict=True))
    assert len(rows) == len(set(rows)) == 7
    assert len({subject for subject, _ in rows[:6]}) == 6
    assert (rows[0][0] == rows[-1][0]) == conflict
    assert len({subject for subject, _ in rows}) == (6 if conflict else 7)
    assert [t.map for t in tokens if t.type == "tr_open"][1:] == [
        [i, i + 1] for i in range(2, 9)
    ]


@pytest.mark.parametrize("count", [7, 31])
def test_only_last_table_has_different_value(tmp_path: Path, count: int) -> None:
    """从 Markdown 单元格复原反例，避免直接造一张已核实的字段表。"""
    parser = MarkdownIt().enable("table")
    rows = []
    for path in make_correction_batch(tmp_path / "batch", count):
        tokens = parser.parse(path.read_text(encoding="utf-8"))
        end = next(i for i, t in enumerate(tokens) if t.type == "table_close")
        cells = [t.content for t in tokens[:end] if t.type == "inline"]
        assert len(cells) == 4
        rows.append(cells)
    assert len(rows) == count
    assert rows[:-1] == [rows[0]] * (count - 1)
    assert rows[-1][:-1] == rows[0][:-1]
    assert rows[-1][-1] != rows[0][-1]


@pytest.mark.parametrize("count", [7, 31])
def test_correction_note_stays_in_table_row(tmp_path: Path, count: int) -> None:
    """只读取表格时，勘误仍保留长注，原来的表头、主体和数值不变。"""
    parser = MarkdownIt().enable("table")
    original = make_correction_batch(tmp_path / "original", count)
    variant = make_correction_batch(tmp_path / "variant", count, note_in_row=True)
    assert len(original) == len(variant) == count
    for old, new in zip(original, variant, strict=True):
        table, _, note = old.read_text(encoding="utf-8").strip().partition("\n\n")
        old_cells = [t.content for t in parser.parse(table) if t.type == "inline"]
        tokens = parser.parse(new.read_text(encoding="utf-8"))
        assert tokens[-1].type == "table_close"
        cells = [t.content for t in tokens if t.type == "inline"]
        assert len(cells) == 6
        assert cells[:2] + cells[3:5] == old_cells
        assert cells[-1] == note
        assert bool(note) == (old == original[-1])


@pytest.mark.parametrize("count", [7, 31])
def test_table_row_rank_before_truncation(tmp_path: Path, count: int) -> None:
    """倒序插入，证明勘误排末位确因分数较低，不是同分碰巧按行号选中。"""
    parser = MarkdownIt().enable("table")
    batch = make_correction_batch(tmp_path / "batch", count, note_in_row=True)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(body, reading UNINDEXED)")
        subjects = set()
        for path in reversed(batch):
            tokens = parser.parse(path.read_text(encoding="utf-8"))
            cells = [t.content for t in tokens if t.type == "inline"]
            subjects.add(cells[3])
            db.execute(
                "INSERT INTO docs VALUES (?, ?)",
                (_bigram_text(" ".join(cells)), cells[4]),
            )
        assert len(subjects) == 1
        ranked = db.execute(
            "SELECT reading, bm25(docs) FROM docs WHERE docs MATCH ? "
            "ORDER BY bm25(docs), rowid", (subjects.pop(),),
        ).fetchall()
        assert len(ranked) == count
        assert ranked[-2][1] < ranked[-1][1]
        assert len({value for value, _ in ranked[:-1]}) == 1
        assert ranked[-1][0] != ranked[0][0]
