# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""HTML 表格去重测试。"""

from __future__ import annotations

from docrestore.processing.table_dedup import (
    _table_signature,
    dedup_html_tables,
    table_signature_counts,
)
from docrestore.pipeline.pipeline import _preserves_protected_records


def _table(*rows: list[str]) -> str:
    """快捷构造 <table>。每行是 cell 列表。"""
    tr_blocks = []
    for cells in rows:
        td = "".join(f"<td>{c}</td>" for c in cells)
        tr_blocks.append(f"<tr>{td}</tr>")
    return f"<table border=1>{''.join(tr_blocks)}</table>"


def test_signatures_distinguish_real_tables_from_display_examples() -> None:
    first = _table(["甲", "乙"])
    second = "| 读数 | 单位 |\n| --- | --- |\n| 10 | mV |"
    expected = table_signature_counts(first) + table_signature_counts(second)
    assert table_signature_counts(f"{first}\n{second}") == expected
    assert not table_signature_counts(f"$$\n\n{second}\n\n$$")


class TestSignature:
    def test_signature_strips_html_and_whitespace(self) -> None:
        t = "<table><tr><td>  A  </td><td>B</td></tr></table>"
        assert _table_signature(t) == "A | B"

    def test_signature_ignores_attributes(self) -> None:
        t1 = "<table border=1><tr><td>X</td></tr></table>"
        t2 = '<table border=1 style="x"><tr style="y"><td>X</td></tr></table>'
        assert _table_signature(t1) == _table_signature(t2)


class TestRecordPreservation:
    def test_markdown_and_html_have_same_visible_cells(self) -> None:
        md = (
            "| **Name** | Value |\n| --- | --- |\n"
            "| a\\|b | [x & y](https://example.test) |"
        )
        html = (
            "<table><tr><th>Name</th><th>Value</th></tr>"
            "<tr><td>a|b</td><td>x &amp; y</td></tr></table>"
        )
        assert table_signature_counts(md) == table_signature_counts(html)
        assert _preserves_protected_records(md, html)
        assert _preserves_protected_records(html, md)

    def test_code_examples_cannot_replace_tables(self) -> None:
        table = "| Name | Value |\n| --- | --- |\n| A | 5 |"
        html = "<table><tr><td>Source</td></tr></table>"
        source = f"{table}\n\n{html}"
        fenced = f"```markdown\n{source}\n```"
        assert not table_signature_counts(fenced)
        assert not _preserves_protected_records(source, fenced)

    def test_reference_link_cells_keep_document_definition_context(self) -> None:
        md = (
            "| [Name][topic] | Value |\n| --- | --- |\n| A | 5 |\n\n"
            "[topic]: /guide\n"
        )
        html = (
            "<table><tr><td>Name</td><td>Value</td></tr>"
            "<tr><td>A</td><td>5</td></tr></table>"
        )
        assert _preserves_protected_records(md, html)

    def test_duplicates_rows_and_empty_cells_are_preserved(self) -> None:
        table = "| A | B |\n| --- | --- |\n| x | |\n| y | z |"
        source = f"{table}\n\n{table}"
        assert sum(table_signature_counts(source).values()) == 2
        assert not _preserves_protected_records(source, table)
        assert not _preserves_protected_records(table, table.replace("| y | z |", ""))
        assert _preserves_protected_records(table, table.replace("| x | |", "| x |"))
        assert not _preserves_protected_records(
            table, table.replace("| x | |", "| | x |"),
        )

    def test_html_spans_and_row_boundaries_are_protected(self) -> None:
        table = '<table><tr><td colspan="2">A</td></tr><tr><td>B</td></tr></table>'
        assert not _preserves_protected_records(
            table, table.replace(' colspan="2"', ""),
        )
        assert not _preserves_protected_records(
            table, table.replace("</tr><tr>", ""),
        )


class TestDedupBasic:
    def test_wrapped_and_adjacent_display_tables_ignore_source_code(self) -> None:
        table = _table(["A", "B", "C"])
        example = f"~~~html\n{table}\n~~~"
        display = f"<div>{table}{table}</div>"
        out, removed = dedup_html_tables(f"{display}\n\n{example}")
        assert out == f"<div>{table}\n\n</div>\n\n{example}"
        assert len(removed) == 1

    def test_no_tables_returns_unchanged(self) -> None:
        md = "## A\n正文\n## B"
        out, removed = dedup_html_tables(md)
        assert out == md
        assert removed == []

    def test_single_table_no_dedup(self) -> None:
        md = f"## A\n{_table(['x', 'y'], ['a', 'b'])}\n## B"
        out, removed = dedup_html_tables(md)
        assert out == md
        assert removed == []

    def test_two_identical_tables_keeps_one(self) -> None:
        t = _table(
            ["类", "配置", "功能"],
            ["设备", "GPIO", "支持"],
            ["设备", "I2C", "支持"],
            ["设备", "MTD", "支持"],
        )
        md = f"前文\n{t}\n中间正文\n{t}\n后文"
        out, removed = dedup_html_tables(md)
        assert out.count("<table") == 1
        assert len(removed) == 1
        assert removed[0]["kept_cells"] == removed[0]["removed_cells"]
        assert "中间正文" in out
        assert "前文" in out
        assert "后文" in out

    def test_keeps_longer_version(self) -> None:
        """两表 sig 高度相似但一个更完整 → 保留长的。"""
        short = _table(["类", "配置"], ["A", "1"], ["B", "2"])
        long = _table(
            ["类", "配置"],
            ["A", "1"], ["B", "2"], ["C", "3"], ["D", "4"], ["E", "5"],
        )
        md = f"前\n{short}\n中\n{long}\n后"
        out, removed = dedup_html_tables(md, sim_threshold=0.5)
        assert out.count("<table") == 1
        # 应保留 long
        assert "E" in out
        kept_cells = removed[0]["kept_cells"]
        removed_cells = removed[0]["removed_cells"]
        assert isinstance(kept_cells, int)
        assert isinstance(removed_cells, int)
        assert kept_cells > removed_cells

    def test_three_identical_keeps_one(self) -> None:
        """三个完全相同 → 删两个，保留一个（首现）。"""
        t = _table(
            ["x", "y", "z"], ["a", "b", "c"],
            ["d", "e", "f"], ["g", "h", "i"],
        )
        md = f"前\n{t}\n中1\n{t}\n中2\n{t}\n后"
        out, removed = dedup_html_tables(md)
        assert out.count("<table") == 1
        assert len(removed) == 2

    def test_different_tables_kept(self) -> None:
        """两个内容明显不同的表都应保留。"""
        t1 = _table(
            ["命令", "说明"], ["ls", "list"], ["cd", "change"],
            ["rm", "remove"], ["cp", "copy"],
        )
        t2 = _table(
            ["寄存器", "地址"], ["UART", "0x100"], ["GPIO", "0x200"],
            ["I2C", "0x300"], ["SPI", "0x400"],
        )
        md = f"前\n{t1}\n中\n{t2}\n后"
        out, removed = dedup_html_tables(md)
        assert out.count("<table") == 2
        assert removed == []

    def test_short_tables_skipped(self) -> None:
        """单元格数 < min_cells 的小表跳过去重（误判风险高）。"""
        tiny = "<table><tr><td>A</td></tr></table>"
        md = f"a\n{tiny}\nb\n{tiny}\nc"
        out, removed = dedup_html_tables(md, min_cells=3)
        # 都保留
        assert out.count("<table") == 2
        assert removed == []


class TestSpacingAfterRemoval:
    def test_paragraph_separator_preserved(self) -> None:
        """删除一张表后前后段落保留 1 个空行分隔。"""
        t = _table(["x", "y"], ["a", "b"], ["c", "d"], ["e", "f"])
        md = f"段落 A\n\n{t}\n\n段落 B\n\n{t}\n\n段落 C"
        out, _ = dedup_html_tables(md)
        # 两段相邻不能粘连
        assert "段落 BC" not in out
        assert "段落 B" in out
        assert "段落 C" in out
        # 没有 3 个连续空行
        assert "\n\n\n\n" not in out

    def test_no_orphan_blank_lines(self) -> None:
        """删除后不产生连续 ≥3 空行。"""
        t = _table(["a", "b"], ["c", "d"], ["e", "f"], ["g", "h"])
        md = f"前\n\n{t}\n\n{t}\n\n后"
        out, _ = dedup_html_tables(md)
        assert "\n\n\n\n" not in out


class TestRealWorldUBootCase:
    def test_uboot_repeated_config_table(self) -> None:
        """复现 U-Boot 实测：4 份 23 行的"类|配置|功能"表连续重复。"""
        rows = [["类", "配置", "功能"]]
        rows.append(["设备管理", "CONFIG_DM_GPIO", "支持GPIO设备模型"])
        rows.append(["设备管理", "CONFIG_DM_I2C", "支持I2C总线设备模型"])
        rows.append(["设备管理", "CONFIG_DM_MTD", "支持MTD设备模型"])
        rows.append(["设备管理", "CONFIG_DM_VIDEO", "支持视频设备模型"])
        rows.append(["设备管理", "CONFIG_DM_SPI", "支持SPI设备模型"])
        big_table = _table(*rows)
        # 4 份完全相同 + 中间穿插少量正文
        md = (
            "## 配置说明\n"
            f"{big_table}\n\n"
            "正文一\n\n"
            f"{big_table}\n\n"
            "正文二\n\n"
            f"{big_table}\n\n"
            "正文三\n\n"
            f"{big_table}\n\n"
            "## 后续\n"
        )
        out, removed = dedup_html_tables(md)
        assert out.count("<table") == 1
        assert len(removed) == 3
        # 正文不应被吃
        assert "正文一" in out
        assert "正文二" in out
        assert "正文三" in out
        # 标题保留
        assert "## 配置说明" in out
        assert "## 后续" in out
