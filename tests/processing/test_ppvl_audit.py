# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""PP 与 VL 比较的坐标、内容和资源完整性反例。"""

from __future__ import annotations

import pytest

from docrestore.models import LayoutRegion
from docrestore.processing.ppvl_audit import AuditIssue, audit_page
from docrestore.processing.ppvl_evidence import PageEvidence


def _evidence(
    layout: list[dict[str, object]] | None = None,
    lines: list[dict[str, object]] | None = None,
    guard: list[dict[str, object]] | None = None,
) -> PageEvidence:
    return PageEvidence.model_validate({
        "input_sha256": "a" * 64,
        "layout": layout or [], "guard_layout": guard or [], "lines": lines or [],
    })


def _codes(issues: list[AuditIssue]) -> set[str]:
    return {issue.code for issue in issues}


def test_replacement_character_is_reviewed_even_without_model_disagreement() -> None:
    text = "prefix\ufffdsuffix"
    region = LayoutRegion((20, 30, 180, 70), "text", text)
    issues = audit_page(_evidence(), (200, 100), None, (200, 100), [region], text, text)
    issue, = [item for item in issues if item.code == "vl_replacement_character"]
    assert issue.source == "vl_region"
    assert issue.bbox == region.bbox
    assert issue.severity == "review"
    raw_only = audit_page(_evidence(), (200, 100), None, (200, 100), [], text, text)
    issue, = [item for item in raw_only if item.code == "vl_replacement_character"]
    assert issue.source == "page"


def test_figure_one_to_many_uses_canvas_offset_and_union() -> None:
    """两个相邻 VL 图片框共同覆盖 PP 图，不应当误报缺图。"""
    evidence = _evidence(layout=[{
        "bbox": [200, 150, 700, 500], "label": "image", "score": 0.8,
    }])
    regions = [LayoutRegion((100, 50, 350, 400), "image", ""),
               LayoutRegion((350, 50, 600, 400), "image", "")]
    issues = audit_page(evidence, (1000, 800), (100, 100, 900, 700), (800, 600),
                        regions, "图片引用", "成稿", raw_image_hashes=["a", "b"],
                        final_image_hashes={"a", "b"})
    assert not issues


def test_a_different_image_on_the_page_does_not_hide_missing_figure() -> None:
    """整页有图不能代替对应位置的图；低分和旧版无分数分别保留。"""
    evidence = _evidence(layout=[
        {"bbox": [100, 100, 400, 400], "label": "image", "score": 0.53},
        {"bbox": [550, 100, 800, 400], "label": "image"},
        {"bbox": [100, 500, 400, 700], "label": "image", "score": 0.1},
    ])
    regions = [LayoutRegion((550, 100, 800, 400), "image", "")]
    issues = audit_page(evidence, (1000, 800), None, (1000, 800), regions,
                        "有别处的图", "成稿")
    missing = [issue for issue in issues if issue.code == "figure_missing_in_vl"]
    assert len(missing) == 1
    assert missing[0].bbox == (100, 100, 400, 400)
    assert missing[0].score == 0.53
    assert evidence.layout[1].score is None


def test_guard_detected_figure_is_checked_without_duplicate_alarm() -> None:
    figure = {"bbox": [100, 100, 400, 400], "label": "image", "score": 0.8}
    guard_only = audit_page(_evidence(guard=[figure]), (500, 500), None, (500, 500),
                            [], "", "")
    assert any(issue.code == "figure_missing_in_vl" and issue.source == "guard_layout"
               for issue in guard_only)
    both = audit_page(_evidence(layout=[figure], guard=[figure]), (500, 500), None,
                      (500, 500), [], "", "")
    assert sum(issue.code == "figure_missing_in_vl" for issue in both) == 1


def test_crop_clipping_and_table_figure_are_separate_review_reasons() -> None:
    """主模型和保护模型的跨界证据均保留，表格中的图不能冒充已导出。"""
    evidence = _evidence(
        layout=[{"bbox": [150, 150, 500, 500], "label": "image", "score": 0.91}],
        guard=[{"bbox": [70, 120, 180, 600], "label": "table", "score": 0.8}],
        lines=[{"bbox": [70, 120, 160, 150], "text": "body text", "score": 0.95}],
    )
    table = LayoutRegion((50, 50, 400, 400), "table", "<table></table>")
    issues = audit_page(evidence, (800, 800), (100, 100, 700, 700), (600, 600),
                        [table], "表格", "表格")
    assert {"crop_clips_layout", "crop_clips_line", "figure_inside_table"} <= _codes(
        issues,
    )
    assert any(issue.source == "guard_layout" for issue in issues)


def test_entirely_excluded_figure_is_not_mistaken_for_safe_crop() -> None:
    evidence = _evidence(layout=[{
        "bbox": [610, 200, 790, 500], "label": "image", "score": 0.8,
    }])
    issues = audit_page(evidence, (800, 800), (0, 0, 600, 800), (600, 800),
                        [], "content", "content")
    assert "crop_excludes_layout" in _codes(issues)


def test_text_difference_preserves_minus_and_final_missing() -> None:
    """一对多 VL 文本块需正确拼接；数字、符号差异和导出丢失分开报警。"""
    text = "voltage -10 V"
    evidence = _evidence(lines=[{
        "bbox": [100, 100, 300, 140], "text": text, "score": 0.99,
    }])
    regions = [LayoutRegion((100, 100, 200, 140), "text", "voltage "),
               LayoutRegion((200, 100, 300, 140), "text", "-10 V")]
    normal = audit_page(evidence, (600, 400), None, (600, 400), regions, text, text)
    assert not normal
    changed = [regions[0], LayoutRegion(regions[1].bbox, "text", "10 V")]
    different = audit_page(evidence, (600, 400), None, (600, 400), changed, text, text)
    assert "text_disagreement" in _codes(different)
    omitted = audit_page(evidence, (600, 400), None, (600, 400), regions, text, "其他")
    assert "matched_text_missing_final" in _codes(omitted)


def test_short_numeric_value_is_not_skipped() -> None:
    evidence = _evidence(lines=[{
        "bbox": [100, 100, 200, 140], "text": "-10", "score": 0.99,
    }])
    region = LayoutRegion((100, 100, 200, 140), "table", "10")
    issues = audit_page(evidence, (400, 300), None, (400, 300), [region], "10", "10")
    assert "text_disagreement" in _codes(issues)


def test_short_numeric_value_outside_crop_is_reported() -> None:
    evidence = _evidence(lines=[{
        "bbox": [650, 100, 700, 140], "text": "-10", "score": 0.99,
    }])
    issues = audit_page(evidence, (800, 800), (0, 0, 600, 800), (600, 800),
                        [], "", "")
    assert "crop_excludes_line" in _codes(issues)


def test_empty_page_and_missing_final_image_are_reported() -> None:
    evidence = _evidence(layout=[{
        "bbox": [100, 100, 400, 300], "label": "image", "score": 0.9,
    }])
    issues = audit_page(evidence, (500, 400), None, (500, 400), [], "", "")
    assert {"figure_missing_in_vl", "vl_empty_with_pp_content"} <= _codes(issues)
    region = LayoutRegion((100, 100, 400, 300), "image", "")
    issues = audit_page(evidence, (500, 400), None, (500, 400), [region], "图", "",
                        raw_image_hashes=["image-digest"], final_image_hashes=set())
    assert "vl_image_missing_final" in _codes(issues)


def test_empty_vl_with_only_pp_text_layout_requires_review() -> None:
    evidence = _evidence(layout=[{
        "bbox": [100, 100, 400, 300], "label": "text", "score": 0.9,
    }])
    issues = audit_page(evidence, (500, 400), None, (500, 400), [], "", "")
    assert "vl_empty_with_pp_content" in _codes(issues)


def test_empty_vl_without_pp_content_does_not_silently_pass() -> None:
    issues = audit_page(_evidence(), (500, 400), None, (500, 400), [], "", "")
    assert "vl_empty_without_pp_content" in _codes(issues)


def test_vl_text_block_loss_is_reported_even_without_pp_line() -> None:
    body = "alpha beta gamma"
    region = LayoutRegion((20, 30, 300, 80), "text", body)
    issues = audit_page(
        _evidence(), (400, 300), None, (400, 300), [region], body, "其他",
    )
    assert "vl_block_missing_final" in _codes(issues)
    kept = audit_page(_evidence(), (400, 300), None, (400, 300), [region], body, body)
    assert "vl_block_missing_final" not in _codes(kept)


def test_invalid_coordinate_space_is_an_error() -> None:
    evidence = _evidence()
    with pytest.raises(ValueError, match="底图尺寸"):
        audit_page(evidence, (800, 600), (100, 100, 700, 500), (800, 600), [], "", "")
    with pytest.raises(ValueError, match="VL 区域框"):
        audit_page(evidence, (800, 600), None, (800, 600),
                   [LayoutRegion((0, 0, 900, 100), "text", "x")], "", "")


def test_excluded_navigation_and_unchanged_normal_text() -> None:
    evidence = _evidence(lines=[
        {"bbox": [10, 30, 80, 60], "text": "navigation", "score": 0.99},
        {"bbox": [200, 50, 400, 80], "text": "valid body", "score": 0.99},
    ])
    body = LayoutRegion((200, 50, 400, 80), "text", "valid body")
    issues = audit_page(evidence, (600, 400), None, (600, 400), [body],
                        "valid body", "valid body", excluded_boxes=[(0, 0, 100, 100)])
    assert not issues


def test_long_identifier_loop_is_a_signal_not_a_rewrite() -> None:
    unit = "_node_link"
    raw = f"int name{unit * 200}(void);"
    issues = audit_page(_evidence(), (500, 400), None, (500, 400), [], raw, raw)
    assert "vl_degenerate_loop" in _codes(issues)
    assert raw.endswith("(void);")


def test_repeated_code_is_review_signal_without_rewriting() -> None:
    from docrestore.processing.cleaner import OCRCleaner

    raw = '```c\nprintf("' + "%08x, " * 60 + '");\n```'
    assert OCRCleaner().collapse_degenerate_runs(raw) == raw
    issues = audit_page(_evidence(), (500, 400), None, (500, 400), [], raw, raw)
    assert "vl_degenerate_loop" in _codes(issues)


@pytest.mark.parametrize("wrapper", ['![image]({})', '<img src="{}">'])
def test_repeated_link_destination_is_not_a_loop_signal(wrapper: str) -> None:
    raw = wrapper.format("/folder" * 50)
    issues = audit_page(_evidence(), (500, 400), None, (500, 400), [], raw, raw)
    assert "vl_degenerate_loop" not in _codes(issues)
