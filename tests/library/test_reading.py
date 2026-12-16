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
from docrestore.output.markdown_refs import (
    image_locations, image_spans, rendered_tables,
)

from .admit_support import admit, read
from .code_support import code_task
from .stage_support import assert_unadmitted, pasted, prepare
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
    '<table><tr><td headers="absent">1</td></tr></table>',
    '<table><tr><th id="a">X</th><th id="a">Y</th><td headers="a">1</td></tr></table>',
    '<table><tbody><tr><th scope="rowgroup">A</th><td>1</td></tr>'
    '<tr><td>2</td><td>3</td></tr></tbody></table>',
    '<table><tr><th scope="colgroup">A</th><th>B</th></tr></table>',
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


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_display_formula_spanning_pages_is_one_original_span(newline: str) -> None:
    formula = newline.join(["$$", "a+b", "", "=c", "$$"])
    body = "正文" + newline * 2 + formula + newline * 2 + "尾段"
    data = body.encode()
    split = data.index(b"=c")
    item = unit(body)
    item.evidence["aligned_body"] = digest(data)
    item.evidence["pages"] = [
        {"page": "left.png", "start": 0, "end": split},
        {"page": "right.png", "start": split, "end": len(data)},
    ]
    blocks = parse_reading(item, data, "document").blocks
    assert [b.kind for b in blocks] == ["paragraph", "formula", "paragraph"]
    anchors = blocks[1].anchors
    lines = Lines(data)
    assert [lines.read(a.span) for a in anchors if a.kind == "formula"] == [formula]
    parts = [lines.read(a.span) for a in anchors if a.kind == "candidate"]
    assert len(parts) == 2
    assert "".join(parts) == formula


def test_display_formula_with_literal_assets() -> None:
    formula = (
        "$$\n\\text{![例](images/p.jpg)}\n\n\\text{<img src='images/q.jpg'>}\n"
        "\\text{<table><tr><td>示例</td></tr></table>}\n$$"
    )
    table = "<table><tr><td>实值</td></tr></table>"
    body = f"{formula}\n\n![图](images/real.jpg)\n\n{table}"
    assert [src for _, _, src, _ in image_locations(body)] == ["images/real.jpg"]
    assert [m[0] for m in rendered_tables(body)] == [table]
    first = parse(body).blocks[0]
    assert first.kind == "formula"
    assert Lines(body.encode()).read(first.span) == formula


@pytest.mark.parametrize("example", [
    "![例](images/p.jpg)", "<img src='images/p.jpg'>",
    "<table><tr><td>示例</td></tr></table>", "[变量](http://example.invalid)",
    "`name`",
])
@pytest.mark.parametrize("delimiter", ["$", "$$"])
def test_inline_math_has_priority_over_embedded_syntax(
    example: str, delimiter: str,
) -> None:
    formula = delimiter + "\\text{" + example + "}\n+1" + delimiter
    body = f"一式 {formula} 同行 ![图](images/real.jpg) 与 $x$"
    assert [src for _, _, src, _ in image_locations(body)] == ["images/real.jpg"]
    assert not list(rendered_tables(body))
    lines = Lines(body.encode())
    assert [lines.read(a.span) for b in parse(body).blocks for a in b.anchors
            if a.kind == "formula"] == [formula, "$x$"]


@pytest.mark.parametrize("template", [
    "单价 $20 {image} 和 $30", "单价 $20 {image}$30",
    "前 $ {image}$，后 $z$", r"前 \${image}$，后 $z$",
    "前 $x\n\n{image}+y$", "前 $x{image} 未闭合",
])
def test_unpaired_currency_does_not_hide_a_picture(template: str) -> None:
    body = template.format(image="![图](images/real.jpg)")
    assert [src for _, _, src, _ in image_locations(body)] == ["images/real.jpg"]


@pytest.mark.parametrize(("text", "expected"), [
    ("一式 $a<t\n+c>d$", ["$a<t\n+c>d$"]),
    ("式 $a\r\n+b$ 和 $z$", ["$a\r\n+b$", "$z$"]),
    ("式 $a\r+b$ 和 $z$", ["$a\r+b$", "$z$"]),
    ("式 $a\r![标](images/p.png) [^b]$ 与 [^c]",
     ["$a\r![标](images/p.png) [^b]$", "[^c]"]),
    ("两段 $x\r \t\r+y$", []),
    ("两段 $x\n\n+y$", []),
    ("~~~md\n$$\na+b\n\n=c\n$$\n~~~\n\n$x$", ["$x$"]),
    ("$$\n未闭合\n\n# 标题\n\n[^x]: 注", ["[^x]: 注"]),
    ("示例\n$$\nx\n\n=y\n$$\n说明 $z$", ["$$\nx\n\n=y\n$$", "$z$"]),
    (r"单价 $a\$b$ 与 $c$", [r"$a\$b$", "$c$"]),
    (r"两条 \\$x$ 与 \\[^a]，一条 \$y\$ 和 \[^b]", ["$x$", "[^a]"]),
    ("$$a$$ 与 $$b$$", ["$$a$$", "$$b$$"]),
    ("$$\na\n$$\n说明\n$$\nb\n$$", ["$$\na\n$$", "$$\nb\n$$"]),
    (r"\[a\] 以及 \[b\]", [r"\[a\]", r"\[b\]"]),
    (r"价格 $20,000 和 $30,000。式 $c$", ["$c$"]),
    (r"[^a]: 说明 $x$ 和 [^b]", [r"[^a]: 说明 $x$ 和 [^b]", "$x$", "[^b]"]),
    ("残缺 [^ 中间 $x$ 与 [^good]", ["$x$", "[^good]"]),
    ("[^坏 [^好]: 说明 $x$", ["[^好]", "$x$"]),
    (r"参看 [^a\]b] 以及 [^c\[d]", [r"[^a\]b]", r"[^c\[d]"]),
    (r"[^a\]b]: 说明 $x$ 和 [^c]", [r"[^a\]b]: 说明 $x$ 和 [^c]", "$x$", "[^c]"]),
    ("| 项 | 值 |\n|---|---|\n| $a$ | [^b] |", ["$a$", "[^b]"]),
    ('正文 <a href="x/$a$" title="[^other]">$b$</a>', ["$b$"]),
    ("[$x$](https://example.invalid/$bad$) 和 $y$", ["$x$", "$y$"]),
    ("<https://example.invalid/$bad$> 和 $x$", ["$x$"]),
    ("<code>$a$ [^other]</code> 与 $b$", ["$b$"]),
    ("段 [^a] ![标签](images/$x$.jpg) 和 $b$", ["[^a]", "$b$"]),
    ("[显示][id$x$] 与 $b$\n\n[id$x$]: https://example.invalid", ["$b$"]),
])
def test_inline_evidence_matches_exact_delimiters(
    text: str, expected: list[str],
) -> None:
    lines = Lines(text.encode())
    evidence = [lines.read(a.span) for b in parse(text).blocks for a in b.anchors
                if a.kind in ("formula", "footnote")]
    assert evidence == expected


@pytest.mark.parametrize("scope", ["ROW", "Row", "row"])
def test_mixed_case_explicit_row_header(scope: str) -> None:
    text = (
        "<table><tr><th>A</th><th>B</th></tr>"
        f'<tr><td>记录</td><th scope="{scope}">乙</th></tr></table>'
    )
    table = parse(text).blocks[0].table
    assert table is not None
    assert table.cells[2].row_keys == [table.cells[3].number]


def test_html_headers_take_priority_over_position() -> None:
    text = (
        '<table><tr><th id="a">甲</th><th id="b">乙</th></tr>'
        '<tr><th id="r" scope="row">一</th><td headers="r a">2</td></tr>'
        '<tr><td>三</td><td headers="">无表头</td></tr></table>'
    )
    table = parse(text).blocks[0].table
    assert table is not None
    assert table.cells[3].headers == [1]
    assert table.cells[3].row_keys == [3]
    assert table.cells[-1].headers == table.cells[-1].row_keys == []


@pytest.mark.parametrize("prefix", ["", "> ", "- "])
@pytest.mark.parametrize("middle", ["", "文字与 $x$"])
def test_same_line_tables_and_text(prefix: str, middle: str) -> None:
    tables = [f"<table><tr><td>{x}</td></tr></table>" for x in ("甲", "乙")]
    tail = "补充说明 [^a]"
    text = prefix + middle.join(tables) + tail
    lines = Lines(text.encode())
    blocks = parse(text).blocks
    assert [lines.read(b.span) for b in blocks if b.table] == tables
    assert [lines.read(b.span) for b in blocks if not b.table] == (
        [middle, tail] if middle else [tail]
    )
    assert [lines.read(a.span) for b in blocks for a in b.anchors
            if a.kind in ("formula", "footnote")] == (
        ["$x$", "[^a]"] if middle else ["[^a]"]
    )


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


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("example", [
    "# 伪章节", "[^a]: 注释", "段落 $bad$ [^a]", "$$\n公式\n$$",
    "| 项 | 值 |\n|---|---|\n| $bad$ | [^a] |",
    "<table><tr><td>示例</td></tr></table>",
])
def test_html_code_spanning_blocks_keeps_only_source_evidence(
    newline: str, example: str,
) -> None:
    raw = (
        f"# 真章节\n\n前 $a$ <code>示例\n\n{example}\n\n"
        "结尾 $bad$ [^b]</code> 说明 $b$ [^c]\n\n下一段"
    )
    text = raw.replace("\n", newline)
    lines = Lines(text.encode())
    blocks = parse(text).blocks
    assert [b.ordinal for b in blocks if b.kind == "heading"] == [0]
    assert blocks[-1].headings == [0]
    assert all(b.table is None and b.reason is None for b in blocks)
    assert [lines.read(a.span) for b in blocks for a in b.anchors
            if a.kind in ("formula", "footnote")] == ["$a$", "$b$", "[^c]"]
    actual = "".join(lines.read(b.span) for b in blocks)
    assert actual.replace(newline, "") == raw.replace("\n", "")


@pytest.mark.parametrize("template", [
    r"前 \{tick} {visible} \{tick} 后",
    r"前 \{tick} {tick}$hidden$ [^x]{tick} {visible}",
    r"前 \\{tick}$hidden$ [^x]\{tick} {visible}",
    r"前 \{tick}{tick}$hidden$ [^x]{tick} {visible}",
])
def test_inline_opening_escape_does_not_hide_evidence(template: str) -> None:
    formula, note = "$x$", "[^a]"
    text = template.format(tick=chr(96), visible=f"{formula} 与 {note}")
    lines = Lines(text.encode())
    assert [lines.read(a.span) for b in parse(text).blocks for a in b.anchors
            if a.kind != "text"] == [formula, note]


@pytest.mark.parametrize("tail", [False, True])
@pytest.mark.parametrize(("prefix", "more"), [
    ("", ""), ("> ", "> "), ("- ", "  "), ("> 1. ", ">    "),
])
def test_text_after_html_table_is_not_another_table(
    tail: bool, prefix: str, more: str,
) -> None:
    table = "<table><tr><td>甲</td></tr></table>"
    caption = "说明 $x$"
    text = f"{prefix}{table}\r\n{more}{caption}"
    if tail:
        text += f"\r\n{more}{table}"
    first, second, *rest = parse(text).blocks
    assert len(rest) == int(tail)
    assert all(block.table is not None for block in rest)
    assert first.table is not None
    assert second.reason is None
    assert second.kind == "paragraph"
    lines = Lines(text.encode())
    assert lines.read(second.span) == more + caption
    assert lines.read(first.table.cells[0].value) == "甲"
    assert [a.kind for a in second.anchors] == ["text", "formula"]
    assert lines.read(second.anchors[1].span) == "$x$"


@pytest.mark.parametrize("prefix", ["> ", "- ", "> 1. ", "1. > "])
@pytest.mark.parametrize("content", ["注释", "多段 注释"])
def test_nested_footnote_keeps_source_bytes(prefix: str, content: str) -> None:
    definition = f"{prefix}[^a]: {content}"
    text = f"引用 [^a]\r\n\r\n{definition}"
    lines = Lines(text.encode())
    blocks = parse(text).blocks
    assert [b.kind for b in blocks] == ["paragraph", "footnote"]
    assert [lines.read(a.span) for b in blocks for a in b.anchors
            if a.kind == "footnote"] == ["[^a]", definition]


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


@pytest.mark.parametrize(("prefix", "tail"), [
    ("", ""), ("表前 $a$ ", " 表后 $b$"), ("<div>", "</div>"),
    ("> 说明 ", " 后注 [^a]"), ("<!-- 说明 --> ", " [^b]"),
    ("前言\r\n次行 ", "\r\n后文"), ("<div>\r\n标题 ", "\r\n</div>"),
])
@pytest.mark.parametrize("end", ["</table>", "</TABLE >"])
def test_wrapped_table_agrees_with_export(prefix: str, tail: str, end: str) -> None:
    table = "<table><tr><td>甲</td></tr>" + end
    text = prefix + table + tail
    assert [m[0] for m in rendered_tables(text)] == [table]
    lines = Lines(text.encode())
    blocks = parse(text).blocks
    grid, = [b for b in blocks if b.table]
    assert grid.table
    assert lines.read(grid.span) == table
    assert lines.read(grid.table.cells[0].value) == "甲"
    actual = "".join(lines.read(b.span) for b in blocks)
    assert actual.replace("\r\n", "") == text.replace("\r\n", "")
    assert [lines.read(a.span) for b in blocks for a in b.anchors
            if a.kind in ("formula", "footnote")] == [
        mark for mark in ("$a$", "$b$", "[^a]", "[^b]") if mark in text
    ]


@pytest.mark.parametrize("before", [r"甲\|乙 ", r"", r"`!\|` "])
@pytest.mark.parametrize("alt", ["图", r"甲\|乙"])
def test_escaped_cell_keeps_real_image_after_example(before: str, alt: str) -> None:
    name = "images/a.png"
    image = f"![{alt}]({name})"
    text = f"> |甲|乙|\r\n> |---|---|\r\n> |`{image}`|{before}{image}|"
    src = unit(text)
    src.assets.append(Asset(name=name, media_type="image/png", ref=Ref(
        id=new_id(), role="attachment", size=3, sha256=digest(b"png"),
    )))
    block, = parse_reading(src, text.encode(), "markdown").blocks
    assert [a.detail["name"] for a in block.anchors if a.kind == "attachment"] == [name]
    start = text.rindex(image)
    assert list(image_spans(text)) == [(start, start + len(image), name)]


def test_repeated_table_images_preserve_occurrence_order() -> None:
    paths = ["images/a.png", "images/b.png", "images/a.png"]
    row = " | ".join(f"![]({p})" for p in paths)
    text = f"| 甲 | 乙 | 丙 |\r\n|---|---|---|\r\n| {row} |"
    src = unit(text)
    for name in paths[:2]:
        src.assets.append(Asset(name=name, media_type="image/png", ref=Ref(
            id=new_id(), role="attachment", size=3, sha256=digest(b"png"),
        )))
    block, = parse_reading(src, text.encode(), "markdown").blocks
    assert [a.detail["name"] for a in block.anchors if a.kind == "attachment"] == paths
    assert [pos for _, pos, _, _ in image_locations(text)] == [
        i for i, char in enumerate(text) if char == "!"
    ]


def test_shared_line_attachments_belong_to_their_own_fragment() -> None:
    first = '<table><tr><td>甲<img src="images/a.png"></td></tr></table>'
    middle = '图注<img src="images/b.png">'
    last = '<table><tr><td>乙</td></tr></table>'
    text = first + middle + last
    src = unit(text)
    for name in ("images/a.png", "images/b.png"):
        src.assets.append(Asset(name=name, media_type="image/png", ref=Ref(
            id=new_id(), role="attachment", size=3, sha256=digest(b"png"),
        )))
    lines = Lines(text.encode())
    blocks = parse_reading(src, text.encode(), "markdown").blocks
    assert [lines.read(b.span) for b in blocks] == [first, middle, last]
    assert [(lines.read(b.span), lines.read(a.span), a.detail["name"])
            for b in blocks for a in b.anchors if a.kind == "attachment"] == [
        (first, first, "images/a.png"), (middle, middle, "images/b.png"),
    ]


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


@pytest.mark.parametrize("after", [
    "<em>图注</em> $x$ [^a]", "<span title='$bad$'>图注</span> $x$ [^a]",
    "<code>示例 $bad$</code> $x$ [^a]", "<!-- 注释 $bad$ -->\n图注 $x$ [^a]",
    "<pre>示例 $bad$ [^b]</pre> 图注 $x$ [^a]",
    "<pre><code>\n\n示例 $bad$ [^b]\n\n</code></pre> 图注 $x$ [^a]",
    "<code>\n示例 $bad$ [^b]\n</code> 图注 $x$ [^a]",
    "<https://example.invalid/$bad$> 图注 $x$ [^a]",
    "~~~text\n示例 $bad$ [^b]\n~~~\n正文 $x$ [^a]",
])
async def test_formatted_caption_after_html_table(
    desk: AsyncClient, store: Store, after: str,
) -> None:
    body = "<table><tr><td>甲</td></tr></table>\n" + after
    item = await prepare(desk, pasted(body))
    result = await read(desk, await admit(desk, store, item))
    assert result["blocks"][0]["table"] is not None
    spans = [
        a["span"] for block in result["blocks"] for a in block["anchors"]
        if a["kind"] in ("formula", "footnote")
    ]
    assert [body.encode()[s["start"]:s["end"]].decode() for s in spans] == [
        "$x$", "[^a]",
    ]
