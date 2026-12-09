# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""验证普通段落的来源次数和阅读顺序。"""

import pytest

from docrestore.processing.record_preservation import (
    preserves_distinct_record_fields,
    preserves_prose_paragraphs,
    preserves_tables_and_images,
)


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("**First record.**\n\nSecond record.\n\nFirst record.", True),
        ("First record.\n\nSecond record.", False),
        ("First record.\n\nFirst record.\n\nSecond record.", False),
        ("First record.\n\nSecond record.\n\n```\nFirst record.\n```", False),
        ("First record.\n\nSecond record.\n\n# First record.", False),
        ("First record.\n\nSecond record.\n\n<span hidden>First record.</span>", False),
        ("First record.\n\nSecond record.\n\n<div hidden>\n\nFirst record.\n\n</div>",
         False),
        ("First record.\n\nSecond record.\n\n<div style='display:none'>\n\n"
         "First record.\n\n</div>", False),
        ("First record.\n\nSecond record.\n\n<details>\n\nFirst record.\n\n</details>",
         False),
        ("First record.\n\nSecond record.\n\n![First record.](image.png)", False),
        ("First record.\n\nSecond record.\n\n`First record.`", False),
    ],
)
def test_paragraph_occurrences_and_formatting(output: str, *, expected: bool) -> None:
    source = "First record.\n\nSecond record.\n\nFirst record."
    assert preserves_prose_paragraphs(source, output) is expected


def test_unchanged_inline_code_can_coexist_with_new_formatting() -> None:
    source = "Run `command` now.\n\nOriginal text."
    output = "Run `command` now.\n\n**Original text.**"
    assert preserves_prose_paragraphs(source, output)


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("## Log\n\n**Contact:** 1001\n\n改写的普通正文。\n\n"
         "## Log\n\nContact：1002", True),
        ("## Log\n\nContact: 1001\n\n## Log\n\n其他正文。", False),
        ("## Log\n\nContact: 1001\n\nContact: 1002\n\n## Log\n\n其他正文。", False),
        ("## Log\n\nContact: 1002\n\n## Log\n\nContact: 1001", False),
        ("## Log\n\nContact: 1001\n\n## Log\n\n"
         "<div hidden>\n\nContact: 1002\n\n</div>", False),
        ("## Log\n\nContact: 1001\n\n<div hidden>\n\n## Log\n\n</div>\n\n"
         "Contact: 1002\n\n## Log\n\n其他正文。", False),
        ("## Log\n\nContact: 1001\n\n## Log\n\n```\nContact: 1002\n```", False),
        ("## Log\n\nContact: 1001\n\n## Log\n\n![Contact: 1002](image.png)", False),
    ],
)
def test_distinct_fields_preserve_value_section_and_order(
    output: str, *, expected: bool,
) -> None:
    source = "## Log\n\nContact: 1001\n\n原文。\n\n## Log\n\nContact: 1002"
    assert preserves_distinct_record_fields(source, output) is expected


def test_unconflicted_fields_do_not_block_normal_refinement() -> None:
    source = "## Log\n\nContact: 1001\n\n原文。"
    output = "## Log\n\nContact: 1002\n\n改写后的正文。"
    assert preserves_distinct_record_fields(source, output)


def test_distinct_fields_without_headings_keep_occurrence_order() -> None:
    source = "Contact: 1001\n\nContact: 1002"
    assert preserves_distinct_record_fields(source, source)
    assert not preserves_distinct_record_fields(
        source, "Contact: 1002\n\nContact: 1001",
    )


@pytest.mark.parametrize("prefix", ["", "Contact:\n"])
def test_repeated_section_keeps_its_unlabelled_or_wrapped_value(prefix: str) -> None:
    values = [prefix + value for value in ("Station A", "Station B")]
    def doc(first: str, second: str) -> str:
        return "\n\n".join(f"## Entry\n\nShared text.\n\n{v}" for v in (first, second))

    source = doc(*values)
    revised = source.replace("Shared text.", "New text.")
    assert preserves_distinct_record_fields(source, revised)
    assert not preserves_distinct_record_fields(source, doc(*reversed(values)))
    assert not preserves_distinct_record_fields(source, doc(values[0], ""))
    assert not preserves_prose_paragraphs(source, doc("\n\n".join(values), ""))


def test_wrapped_fields_without_sections() -> None:
    source = "Sensor:\nOne\n\nSensor:\nTwo"
    assert preserves_distinct_record_fields(source, source.replace(":\n", ": "))
    assert not preserves_distinct_record_fields(source, source.replace("Two", "One"))


def test_tables_and_images_keep_mixed_reading_order_and_same_title_occurrence() -> None:
    table = "| Item |\n| --- |\n| Volt |"
    html = "<table><tr><th>Item</th></tr><tr><td>Volt</td></tr></table>"
    figure = "![plot][curve]"
    ref = "[curve]: page_OCR/images/1.png"
    header = "## Test"
    source = "\n\n".join([header, table, figure, header, table, ref])
    reformatted = source.replace(table, html).replace("##", "###")
    assert preserves_tables_and_images(source, reformatted)
    for blocks in ([header, figure, table, header, table],
                   [header, table, header, figure, table],
                   [header, table, header, table, f"`{figure}`"]):
        assert not preserves_tables_and_images(source, "\n\n".join([*blocks, ref]))


def test_images_and_tables_require_visible_contents_and_keep_nearby_text() -> None:
    table = "<table><tr><td>Item</td></tr></table>"
    image = '<img src="images/1.png">'
    source = f"Start\n\n{image}{table}\n\nEnd"
    assert preserves_tables_and_images(source, source.replace("Start", "**Start**"))
    for hidden in (
        source.replace(image, f"<template>{image}</template>"),
        source.replace("<img ", "<img hidden "),
        source.replace(table, f'<div style="display:none">{table}</div>'),
        source.replace("Item", "<span hidden>Item</span>"),
        source.replace(image + table, table + image),
        f"Start\n\nEnd\n\n{image}{table}",
    ):
        assert not preserves_tables_and_images(source, hidden)


def test_longer_repeated_section_retains_its_additional_field() -> None:
    source = "## Entry\n\nCommon\n\n## Entry\n\nCommon\n\nAdditional record"
    assert preserves_distinct_record_fields(source, source.replace("Common", "Shared"))
    assert not preserves_distinct_record_fields(
        source, source.replace("Additional record", "Common"),
    )
    assert preserves_distinct_record_fields(source, source.replace("## ", "### "))
    assert not preserves_distinct_record_fields("## One\n\nAlpha\n\n## Two\n\nBeta",
                                               "## One\n\nAlpha")


@pytest.mark.parametrize("title", ["", "## Readings\n\n"])
def test_unlabelled_records_in_one_section_cannot_disappear(title: str) -> None:
    source = title + "Station A\n\nStation B\n\nInstrument note."
    revised = source.replace("note", "annotation")
    assert preserves_distinct_record_fields(source, revised)
    for replacement in ("", "Station A\n\n", "<span hidden>Station B</span>\n\n"):
        assert not preserves_distinct_record_fields(
            source, source.replace("Station B\n\n", replacement),
        )
    assert not preserves_distinct_record_fields(
        source, title + "Station B\n\nStation A\n\nInstrument note.",
    )
