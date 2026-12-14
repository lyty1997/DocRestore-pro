# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""#193 从原始字节重取章节、同文块、公式、脚注、跨页和物理表格。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from docrestore.library.candidate import Asset, Unit
from docrestore.library.contracts import LibraryError, Principal, digest, new_id
from docrestore.library.objects import Ref
from docrestore.library.reading import parse_reading
from docrestore.library.spans import Lines, Reading, ReadingBudget
from docrestore.library.stage_views import load_stage
from docrestore.library.store import Store
from docrestore.output.exporters.html_table import build_grid, parse_one_table

from .code_support import code_task
from .stage_support import assert_unadmitted, prepare
from .task_support import fixture_task


def unit(text: str) -> Unit:
    data = text.encode()
    ref = Ref(id=new_id(), role="body", size=len(data), sha256=digest(data))
    return Unit(name="test", body=ref)


def parse(text: str, fmt: Literal["markdown", "code"] = "markdown") -> Reading:
    return parse_reading(unit(text), text.encode(), fmt)


def test_budget_counts_crlf_and_inline_anchors() -> None:
    rows = ["first", "second"]
    text = "\r\n".join(rows) + "\r\n"
    reading = parse_reading(unit(text), text.encode(), "txt",
                            budget=ReadingBudget(lines=2))
    assert len(reading.blocks) == len(rows)
    with pytest.raises(LibraryError, match="READING_LIMIT_EXCEEDED"):
        parse_reading(unit(text), text.encode(), "txt", budget=ReadingBudget(blocks=1))
    text = "a $x$ and $y$"
    with pytest.raises(LibraryError, match="READING_LIMIT_EXCEEDED"):
        parse_reading(unit(text), text.encode(), "markdown",
                      budget=ReadingBudget(anchors=2))


async def test_a_b_round_trip(
    tmp_path: Path, store: Store, owner: Principal, library_app: FastAPI,
    desk: AsyncClient,
) -> None:
    fx = fixture_task(tmp_path)
    library_app.state.task_manager = fx.manager
    a = await prepare(desk, fx.request().model_dump())
    _, item = load_stage(store, owner, a["stage_id"])
    assert item.snapshot == a["snapshot"]
    raw = fx.sample.result.read_bytes()
    lines = Lines(raw)
    reading = item.units[0].reading
    assert reading is not None
    assert reading.line_starts == lines.starts
    assert reading.body_sha256 == digest(raw)
    stored = {part.span.first_line: part for part in reading.blocks}
    for row in (3, 5, 9):
        part = stored[row]
        assert lines.read(part.span) == raw.splitlines()[row - 1].decode()
        assert part.span.last_line == row
    assert lines.read(stored[5].span) == lines.read(stored[9].span)
    assert stored[5].span.start != stored[9].span.start
    assert stored[5].parent != stored[9].parent
    assert stored[9].headings == [stored[1].ordinal, stored[7].ordinal]
    pages = [a.detail["page"] for n in (5, 9)
             for a in stored[n].anchors if a.kind == "candidate"]
    assert pages == list(fx.sample.pages)

    manual = fx.sample.manual.read_bytes()
    uploaded = await desk.post(
        "staged-uploads", files={"file": (fx.sample.manual.name, manual)},
    )
    b = await prepare(desk, {"kind": "upload", **uploaded.json()})
    _, second = load_stage(store, owner, b["stage_id"])
    reading = second.units[0].reading
    assert reading is not None
    table_block = reading.blocks[-1]
    original = Lines(manual)
    raw_table = "\n".join(manual.decode().splitlines()[-3:])
    assert original.read(table_block.span) == raw_table
    table = table_block.table
    assert table is not None
    assert table.grid == [[1, 2], [3, 4]]
    cell = table.cells[-1]
    assert (cell.row, cell.column) == (2, 2)
    assert cell.headers == [2]
    assert cell.row_keys == [3]
    for num, field in ((2, 1), (3, 0), (4, 1)):
        row = 4 if num == 2 else 6
        expected = manual.decode().splitlines()[row].split("|")[1 + field].strip()
        assert original.read(table.cells[num - 1].value) == expected
    assert_unadmitted(store)


def test_html_span_and_headers() -> None:
    prefix = "## 范围🪶\n\n"
    html = (
        '<table>\n<thead><tr><th rowspan="2">行</th><th colspan="2">高度</th></tr>\n'
        '<tr><th>左 (cm)</th><th>右 (cm)</th></tr></thead>\n'
        '<tbody><tr><th scope="row" rowspan="2">甲</th>'
        '<td>1</td><td><em>2</em>&amp;3</td></tr>\n'
        '<tr><td colspan="2">合并</td></tr></tbody>\n</table>'
    )
    text = prefix + html + "\n"
    lines = Lines(text.encode())
    result = parse(text)
    block = result.blocks[1]
    assert lines.read(block.span) == html
    assert block.headings == [0]
    table = block.table
    assert table is not None
    grid = [[1, 2, 2], [1, 3, 4], [5, 6, 7], [5, 8, 8]]
    assert table.grid == grid
    originals, merges = build_grid(parse_one_table(html))
    assert len(table.cells) == len(originals)
    assert len(merges) == 4
    assert table.cells[6].headers == [2, 4]
    assert table.cells[6].row_keys == [5]
    assert table.cells[7].headers == [2, 3, 4]
    assert table.cells[7].row_keys == [5]
    assert lines.read(table.cells[6].value) == "<em>2</em>&amp;3"
    assert lines.read(table.cells[6].element) == "<td><em>2</em>&amp;3</td>"
    assert [(c.row - 1, c.column - 1) for c in table.cells] == list(originals)
    assert len([a for a in block.anchors if a.kind == "cell"]) == 8


def test_markdown_escapes_empty_and_crlf() -> None:
    text = "段\r\n\r\n| 列 | 表头 |\r\n|--|--|\r\n| 甲\\|乙 | a🪶 |\r\n| 丙 |  |\r\n"
    table = parse(text).blocks[-1].table
    assert table is not None
    lines = Lines(text.encode())
    assert [lines.read(c.value) for c in table.cells] == [
        "列", "表头", r"甲\|乙", "a🪶", "丙", "",
    ]
    assert table.cells[-1].value.first_line == 6


@pytest.mark.parametrize("body", [
    "<table><tr></tr><tr><td>甲</td></tr></table>",
    "<table><tr><td><table><tr><td>值</td></tr></table></td></tr></table>",
    '<table><tr><td rowspan="99999999">空</td></tr></table>',
    '<table><tr><td>1</td><td rowspan="2">2</td></tr>'
    '<tr><td colspan="2">3</td></tr></table>',
    "|甲|乙|\n|---|---|\n|1|2|3|",
    "|甲|乙|\n|---|---|\n|1|",
])
def test_misaligned_grid(body: str) -> None:
    block = parse(body).blocks[0]
    assert block.table is None
    assert block.reason == "TABLE_UNALIGNED"
    assert Lines(body.encode()).read(block.span) == body
    assert [a.kind for a in block.anchors] == ["text"]


def test_candidate_pages_and_invalid_hints() -> None:
    first = "第一段"
    second = "第二段"
    body = (first + "\n" + second).encode()
    item = unit(body.decode())
    split = len(first.encode())
    item.evidence["pages"] = [
        {"page": "p", "start": 0, "end": split},
        {"page": "q", "start": split + 1, "end": len(body)},
    ]
    item.evidence["aligned_body"] = digest(body)
    part, = parse_reading(item, body, "document").blocks
    pages = [a for a in part.anchors if a.kind == "candidate"]
    assert [Lines(body).read(a.span) for a in pages] == [first, second]
    item.evidence["pages"] = [{"page": "p", "start": 1, "end": split}]
    block, = parse_reading(item, body, "document").blocks
    assert [a.kind for a in block.anchors] == ["text"]
    item.evidence["aligned_body"] = new_id()
    item.evidence["pages"] = [{"page": "p", "start": 0, "end": split}]
    block, = parse_reading(item, body, "document").blocks
    assert [a.kind for a in block.anchors] == ["text"]
    with pytest.raises(LibraryError, match="OBJECT_DIGEST_MISMATCH"):
        parse_reading(item, body + body, "document")


def test_math_and_footnote() -> None:
    inline = "$-2.00$"
    footnote = "[^1]"
    math = "$$\na^2 + b^2\n$$"
    text = f"读数 {inline} {footnote}\n\n{math}\n\n{footnote}: 备注\n"
    lines = Lines(text.encode())
    blocks = parse(text).blocks
    assert [b.kind for b in blocks] == ["paragraph", "formula", "footnote"]
    assert [lines.read(a.span) for b in blocks for a in b.anchors
            if a.kind != "text"] == [inline, footnote, math, text.splitlines()[-1]]


async def test_code_lines(tmp_path: Path, store: Store, owner: Principal) -> None:
    fx = await code_task(tmp_path)
    item = await fx.prepare(store, owner, 1)
    source = item.units[0]
    data = store.objects.read(item.attempt.holder, source.body)
    reading = parse_reading(source, data, "code")
    extracted = [Lines(data).read(b.span) for b in reading.blocks]
    assert extracted == data.decode().splitlines()
    assert [b.span.first_line for b in reading.blocks
            if any(a.kind == "line_box" for a in b.anchors)] == [1, 4]
    assert source.assets[0].ref.id not in reading.model_dump_json()
    assert reading.blocks[2].span.start == reading.blocks[2].span.end


def test_independent_tables_and_explicit_row_header() -> None:
    first = (
        '<table>\n<tr><th>A</th><th>B</th></tr>\n\n'
        '<tr><td>甲</td><th scope="row">乙</th></tr>\n</table>'
    )
    second = '<table><tr><td>丙</td></tr></table>'
    text = first + "\n" + second + "\n" + second
    result = parse(text)
    lines = Lines(text.encode())
    assert [lines.read(b.span) for b in result.blocks] == [first, second, second]
    table = result.blocks[0].table
    assert table is not None
    assert table.cells[2].row_keys == [4]
    assert table.cells[3].row_keys == []


def test_inline_code_excludes_only_its_own_symbols() -> None:
    formula = "$z_{1}$"
    note = "[^x]"
    text = f"行内 \x60$code$\x60 {formula} 与 {note}"
    result = parse(text)
    lines = Lines(text.encode())
    positions = [lines.read(a.span) for a in result.blocks[0].anchors[1:]]
    assert positions == [formula, note]


@pytest.mark.parametrize("image", [
    "![scan](images/scan.png)", '<img src="images/scan.png">', "![scan][photo]",
])
def test_attachment_after_multiline_literal(image: str) -> None:
    name = "images/scan.png"
    text = f"`example {image}\r\ncontinued` {image}\r\n\r\n[photo]: {name}\r\n"
    src = unit(text)
    src.assets.append(Asset(name=name, media_type="image/png", ref=Ref(
        id=new_id(), role="attachment", size=3, sha256=digest(b"png"),
    )))
    reading = parse_reading(src, text.encode(), "markdown")
    anchor, = [a for b in reading.blocks for a in b.anchors if a.kind == "attachment"]
    assert anchor.span.first_line == anchor.span.last_line == 2
    assert Lines(text.encode()).read(anchor.span) == text.splitlines()[1]


@pytest.mark.parametrize(("first", "more"), [
    ("- ", "  "), ("> ", "> "), ("> 1. ", ">    "),
])
def test_nested_table_and_inline_evidence(first: str, more: str) -> None:
    rows = ["示例 $x$ [^a]", "", "| 头 | 值 |", "| --- | --- |", "| 甲 | 乙 |",
            "", "`$not_math$` and $y$"]
    text = first + ("\r\n" + more).join(rows)
    reading = parse(text)
    lines = Lines(text.encode())
    grid, = [b.table for b in reading.blocks if b.table]
    assert [lines.read(c.value) for c in grid.cells] == ["头", "值", "甲", "乙"]
    assert grid.cells[-1].headers == [2]
    assert [lines.read(a.span) for b in reading.blocks for a in b.anchors
            if a.kind in ("formula", "footnote")] == ["$x$", "[^a]", "$y$"]
    assert all(a.span.end <= b.span.start
               for a, b in zip(reading.blocks, reading.blocks[1:], strict=False))


def test_nested_ragged_table_keeps_reason() -> None:
    text = "> | a | b |\n> |---|---|\n> | x |"
    block, = parse(text).blocks
    assert block.table is None
    assert block.reason == "TABLE_UNALIGNED"
    assert Lines(text.encode()).read(block.span) == text
