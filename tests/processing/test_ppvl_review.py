# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""自动消解的证据边界与复核区域归组。"""

from __future__ import annotations

from dataclasses import replace

from docrestore.models import LayoutRegion
from docrestore.processing.ppvl_audit import AuditIssue
from docrestore.processing.ppvl_evidence import PageEvidence
from docrestore.processing.ppvl_review import (
    ReviewPage,
    group_review_issues,
    resolve_document_issues,
)


def _page(name: str, text: str, final: str, *, label: str = "text") -> ReviewPage:
    evidence = PageEvidence.model_validate({
        "input_sha256": "a" * 64, "layout": [], "guard_layout": [],
        "lines": [{"bbox": [10, 10, 200, 30], "text": text, "score": 0.99}],
    })
    return ReviewPage(
        name, evidence, [LayoutRegion((10, 10, 200, 30), label, text)], None,
        text, final, [], [], [AuditIssue("vl_block_missing_final", "vl_region", 0)],
    )


def test_resolution_uses_the_same_table_and_math_boundaries_as_delivery() -> None:
    text = "specimen -10.5 mV remains stable"
    current = _page("current.png", text, "")
    table = "<table><tr><td>标题</td></tr></table>"
    previous = _page("previous.png", text, f"{table}\n{text}")
    assert resolve_document_issues([previous, current])[current.name]
    for template in (
        "$$\n\n{}\n\n$$", "<code>\n\n{}\n\n</code>",
        "<table><tr><td>\n\n{}\n\n</td></tr></table>",
    ):
        example = replace(previous, final=template.format(text))
        assert not resolve_document_issues([example, current]).get(current.name)


def test_exact_retained_block_resolves_only_the_missing_content_signal() -> None:
    text = "specimen -10.5 mV remains stable"
    previous = _page("previous.png", text, text)
    current = _page("current.png", text, "")
    current.issues.append(AuditIssue("text_disagreement", "pp_line", 0))
    resolved = resolve_document_issues([previous, current])
    assert set(resolved[current.name]) == {0}
    assert resolved[current.name][0].retained_page == previous.name
    assert resolved[current.name][0].method == "exact_text_in_adjacent_final"
    assert len(resolved[current.name][0].content_sha256) == 64


def test_cross_page_resolution_rejects_missing_or_ambiguous_evidence() -> None:
    text = "specimen -10.5 mV remains stable"
    current = _page("current.png", text, "")
    same = _page("other.png", text, text)
    changed_value = replace(same, raw=text.replace("-10.5", "10.5"))
    changed_space = replace(same, final=text.replace(" mV", "  mV"))
    negated_context = replace(same, final=f"not {text}")
    table_context = replace(same, final=f"| value |\n| --- |\n| {text} |\n")
    code_context = replace(same, final=f"```\n{text}\n```\n")
    different_region = replace(same, regions=[
        LayoutRegion((10, 10, 200, 30), "table", text),
    ])
    no_raw = replace(same, raw="")
    repeated_final = replace(same, final=f"{text}\n{text}")
    middle = _page("middle.png", "unrelated long material", "")
    cases: list[list[ReviewPage | None]] = [
        [changed_value, current], [changed_space, current], [negated_context, current],
        [table_context, current], [code_context, current], [different_region, current],
        [no_raw, current], [repeated_final, current], [same, middle, current],
        [same, None, current],
    ]
    for pages in cases:
        assert not resolve_document_issues(pages).get(current.name)


def test_structured_and_code_material_never_auto_resolve_as_plain_text() -> None:
    for text, label in (("<table><tr><td>value 10</td></tr></table>", "table"),
                        ("measurement = -10.5;", "algorithm"),
                        ("measurement = -10.5;", "text"),
                        ("short", "text")):
        previous = _page("previous.png", text, text, label=label)
        current = _page("current.png", text, "", label=label)
        assert not resolve_document_issues([previous, current])[current.name]


def test_line_resolution_requires_its_entire_unique_region() -> None:
    body = "The complete region contains reference material."
    previous = _page("previous.png", body, body)
    current = _page("current.png", body, "")
    issue = AuditIssue("matched_text_missing_final", "pp_line", 0, related=(0,))
    current = replace(current, issues=[issue])
    resolution = resolve_document_issues([previous, current])[current.name][0]
    assert resolution.retained_page == previous.name
    other = replace(previous, raw="reference material", final="reference material")
    assert not resolve_document_issues([other, current])[current.name]


def test_image_resolution_requires_identical_unique_neighbor_bytes() -> None:
    first = _page("first.png", "long enough plain text", "")
    second = _page("second.png", "other unrelated material", "")
    digest = "b" * 64
    first = replace(first, raw_image_hashes=[digest],
                    issues=[AuditIssue("vl_image_missing_final", "vl_image", 0)])
    second = replace(second, raw_image_hashes=[digest], final_image_hashes=[digest])
    result = resolve_document_issues([first, second])[first.name][0]
    assert result.method == "exact_image_in_adjacent_final"
    assert result.content_sha256 == digest
    missing = replace(second, raw_image_hashes=[])
    assert not resolve_document_issues([first, missing])[first.name]
    assert not resolve_document_issues([
        first, replace(second, final_image_hashes=[digest, digest]),
    ])[first.name]


def test_numbered_code_is_grouped_but_every_signal_still_needs_review() -> None:
    lines: list[dict[str, object]] = []
    issues = []
    code: list[str] = []
    for number in range(10, 17):
        y = 10 + (number - 10) * 30
        text = f"read_value_{number}();"
        lines.extend([
            {"bbox": [10, y, 30, y + 20], "text": str(number), "score": 0.99},
            {"bbox": [50, y, 250, y + 20], "text": text, "score": 0.99},
        ])
        code.append(text)
        issues.append(AuditIssue("text_disagreement", "pp_line", len(lines) - 2,
                                 (10, y, 30, y + 20), related=(0,)))
    evidence = PageEvidence.model_validate({
        "input_sha256": "a" * 64, "layout": [], "guard_layout": [], "lines": lines,
    })
    region = LayoutRegion((0, 0, 600, 300), "algorithm", "\n".join(code))
    page = ReviewPage("page.png", evidence, [region], None, "", "", [], [], issues)
    groups = group_review_issues(page, set())
    code_group, = [g for g in groups if g.kind == "possible_code_line_numbers"]
    assert set(code_group.members) == set(range(len(issues)))
    assert all(issues[i].severity == "review" for i in code_group.members)
    assert code_group.bbox is not None
    assert code_group.bbox[2] > 30
    # 仅有递增数值而没有同一行的代码见证，不被当作代码行号。
    unrelated = replace(page, regions=[replace(region, content="unrelated")])
    assert all(g.kind != "possible_code_line_numbers"
               for g in group_review_issues(unrelated, set()))
    # 表格中的数字序列也不能走代码行号归组。
    table = replace(page, regions=[replace(region, label="table")])
    assert all(g.kind != "possible_code_line_numbers"
               for g in group_review_issues(table, set()))
    grouped = [i for group in groups for i in group.members]
    assert sorted(grouped) == list(range(len(issues)))
