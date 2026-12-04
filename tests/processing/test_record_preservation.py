# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""验证普通段落的来源次数和阅读顺序。"""

import pytest

from docrestore.processing.record_preservation import (
    preserves_distinct_record_fields,
    preserves_prose_paragraphs,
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
