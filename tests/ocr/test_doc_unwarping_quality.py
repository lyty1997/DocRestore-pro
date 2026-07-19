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

"""UVDoc A/B 质量选择器测试。"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass

import pytest
from pydantic import ValidationError

from docrestore.ocr.doc_unwarping_quality import (
    StructureOCRResult,
    calculate_doc_unwarping_metrics,
    select_doc_unwarping_candidate,
)


@dataclass(frozen=True)
class _Line:
    """测试用 OCR 行。"""

    text: str
    score: float
    x1: float
    y1: float
    x2: float
    tilt_degrees: float = 0.0
    height: float = 24.0


def _result(
    lines: list[_Line],
    *,
    width: int = 1000,
    height: int = 1000,
    scale: int = 1,
) -> dict[str, object]:
    """构造与真实 Paddle structure JSON 同形的结果。"""
    boxes: list[list[float]] = []
    polygons: list[list[list[float]]] = []
    texts: list[str] = []
    scores: list[float] = []
    for line in lines:
        rise = math.tan(math.radians(line.tilt_degrees)) * (
            line.x2 - line.x1
        )
        polygon = [
            [line.x1 * scale, line.y1 * scale],
            [line.x2 * scale, (line.y1 + rise) * scale],
            [line.x2 * scale, (line.y1 + rise + line.height) * scale],
            [line.x1 * scale, (line.y1 + line.height) * scale],
        ]
        boxes.append([
            line.x1 * scale,
            min(line.y1, line.y1 + rise) * scale,
            line.x2 * scale,
            max(
                line.y1 + line.height,
                line.y1 + rise + line.height,
            ) * scale,
        ])
        polygons.append(polygon)
        texts.append(line.text)
        scores.append(line.score)
    overall: dict[str, object] = {
        "rec_boxes": boxes,
        "rec_polys": polygons,
        "rec_texts": texts,
        "rec_scores": scores,
        # 真实 overall_ocr_res 还会带这些字段，择优模型应安全忽略。
        "model_settings": {"use_doc_unwarping": True},
        "dt_polys": polygons,
    }
    return {
        "width": width * scale,
        "height": height * scale,
        "overall_ocr_res": overall,
        "layout_det_res": {"boxes": []},
    }


def _body_lines(
    *,
    scores: tuple[float, float, float, float] = (0.90, 0.88, 0.86, 0.84),
    tilt_degrees: float = 0.0,
) -> list[_Line]:
    texts = (
        "automatic document",
        "quality selection",
        "preserves body text",
        "without user burden",
    )
    return [
        _Line(
            text=text,
            score=score,
            x1=100.0,
            y1=100.0 + index * 120.0,
            x2=850.0,
            tilt_degrees=tilt_degrees,
        )
        for index, (text, score) in enumerate(zip(texts, scores, strict=True))
    ]


def _eight_body_lines(
    scores: tuple[float, float, float, float, float, float, float, float],
    *,
    tilt_degrees: float,
) -> list[_Line]:
    """构造足以启用 robust 倾斜指标的八行正文。"""
    return [
        _Line(
            text=f"reliable document body line {index}",
            score=score,
            x1=100.0,
            y1=60.0 + index * 100.0,
            x2=850.0,
            tilt_degrees=tilt_degrees,
        )
        for index, score in enumerate(scores)
    ]


def test_identical_results_keep_baseline_and_compute_weighted_metrics() -> None:
    """相同候选必须平局回基线，均分和 P10 按字符权重计算。"""
    lines = [
        _Line("abcdefghij", 0.90, 100.0, 100.0, 700.0),
        _Line("xy", 0.50, 100.0, 220.0, 700.0),
    ]
    baseline = _result(lines)

    decision = select_doc_unwarping_candidate(baseline, copy.deepcopy(baseline))

    assert decision.selected == "baseline"
    assert decision.reason == "quality_gain_insufficient"
    assert decision.baseline_internal_trigram_recall == 1.0
    assert decision.baseline_metrics.character_count == 12
    assert decision.baseline_metrics.character_weighted_mean_score == (
        pytest.approx((10 * 0.90 + 2 * 0.50) / 12)
    )
    assert decision.baseline_metrics.score_p10 == 0.50
    assert decision.baseline_metrics.high_confidence_character_count == 10


def test_only_more_text_is_not_enough_to_select_candidate() -> None:
    """只增加高置信文字量不构成采用 UVDoc 的充分证据。"""
    baseline_lines = _body_lines(scores=(0.91, 0.91, 0.91, 0.91))
    candidate_lines = [
        *baseline_lines,
        _Line("new neighboring page fragment", 0.91, 100.0, 620.0, 850.0),
    ]

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "quality_gain_insufficient"
    assert decision.candidate_metrics.character_count > (
        decision.baseline_metrics.character_count
    )
    assert decision.positive_signal_count == 1


def test_curved_page_with_multiple_quality_improvements_selects_candidate() -> None:
    """曲面页同时改善置信度、低分尾部和倾斜时采用候选。"""
    baseline_lines = _eight_body_lines(
        (0.92, 0.91, 0.88, 0.84, 0.82, 0.80, 0.78, 0.76),
        tilt_degrees=8.0,
    )
    candidate_lines = _eight_body_lines(
        (0.97, 0.96, 0.96, 0.95, 0.95, 0.94, 0.94, 0.93),
        tilt_degrees=0.8,
    )

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )

    assert decision.selected == "candidate"
    assert decision.reason == "candidate_quality_improved"
    assert decision.positive_signal_count >= 3
    assert decision.composite_gain >= 1.5
    assert decision.baseline_internal_trigram_recall == 1.0
    assert decision.candidate_metrics.robust_line_tilt_degrees < (
        decision.baseline_metrics.robust_line_tilt_degrees
    )


def test_candidate_dropping_low_confidence_body_is_rejected() -> None:
    """提高剩余行分数不能掩盖大段低置信正文被删除。"""
    baseline_lines = [
        *_eight_body_lines(
            (0.92, 0.92, 0.92, 0.92, 0.92, 0.92, 0.92, 0.92),
            tilt_degrees=7.0,
        ),
        *[
            _Line(
                text=f"uncertain but required paragraph {index}",
                score=0.55,
                x1=100.0,
                y1=870.0 + index * 40.0,
                x2=850.0,
                tilt_degrees=7.0,
            )
            for index in range(4)
        ],
    ]
    candidate_lines = _eight_body_lines(
        (0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99),
        tilt_degrees=0.5,
    )

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines, height=1200),
        _result(candidate_lines, height=1200),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "body_text_lost"


def test_candidate_repeating_entire_body_is_rejected() -> None:
    """整页重复不能靠高分和低倾斜通过候选择优。"""
    baseline_lines = _eight_body_lines(
        (0.92, 0.92, 0.92, 0.92, 0.92, 0.92, 0.92, 0.92),
        tilt_degrees=7.0,
    )
    improved_lines = _eight_body_lines(
        (0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99),
        tilt_degrees=0.5,
    )

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result([*improved_lines, *improved_lines]),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "candidate_text_repeated"
    assert decision.candidate_metrics.duplicate_line_character_ratio == 0.5


def test_candidate_reordering_body_is_rejected() -> None:
    """无序 trigram 全保留也不能掩盖阅读顺序已被打乱。"""
    baseline_lines = _eight_body_lines(
        (0.92, 0.92, 0.92, 0.92, 0.92, 0.92, 0.92, 0.92),
        tilt_degrees=7.0,
    )
    candidate_lines = list(reversed(_eight_body_lines(
        (0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99),
        tilt_degrees=0.5,
    )))

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "baseline_reading_order_not_preserved"
    assert decision.baseline_internal_trigram_recall == 1.0
    assert decision.baseline_internal_ordered_recall < 0.80


def test_candidate_only_padding_disables_cross_frame_edge_comparison() -> None:
    """候选独占补边时，edge ratio 只记录而不参与选择。"""
    baseline_lines = _eight_body_lines(
        (0.92, 0.91, 0.88, 0.84, 0.82, 0.80, 0.78, 0.76),
        tilt_degrees=8.0,
    )
    candidate_lines = [
        _Line(
            text=line.text,
            score=0.98,
            x1=0.0,
            y1=line.y1,
            x2=850.0,
            tilt_degrees=0.5,
        )
        for line in baseline_lines
    ]

    comparable = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )
    padded_frame = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
        compare_edge_metrics=False,
    )

    assert comparable.reason == "new_edge_concentration"
    assert padded_frame.selected == "candidate"
    assert padded_frame.edge_metrics_compared is False


def test_flat_page_harmful_unwarping_is_rejected() -> None:
    """平页候选即使均分略升，正文损坏和 bbox 贴边也必须拒绝。"""
    baseline_lines = _body_lines(scores=(0.94, 0.93, 0.95, 0.94))
    candidate_lines = [
        baseline_lines[0],
        _Line("garbled output", 0.97, 0.0, 220.0, 500.0),
        _Line("collapsed box", 0.97, 0.0, 340.0, 480.0),
        baseline_lines[3],
    ]

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )

    assert decision.selected == "baseline"
    assert decision.reason in {
        "baseline_text_not_preserved",
        "high_confidence_text_lost",
        "new_edge_concentration",
    }


def test_candidate_that_drops_edge_body_text_is_rejected() -> None:
    """不能以去掉页边正文换取内部文字看起来更整齐。"""
    edge_line = _Line(
        "important first edge paragraph",
        0.96,
        5.0,
        80.0,
        800.0,
    )
    internal_lines = _body_lines(scores=(0.94, 0.94, 0.94, 0.94))
    baseline_lines = [edge_line, *internal_lines]

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(internal_lines),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "high_confidence_text_lost"
    assert decision.baseline_internal_trigram_recall == 1.0


def test_candidate_with_two_new_edge_boxes_is_rejected() -> None:
    """正文仍存在时，新增两个贴边框和字符聚集也足以硬拒绝。"""
    baseline_lines = _body_lines(scores=(0.94, 0.94, 0.94, 0.94))
    candidate_lines = [
        baseline_lines[0],
        _Line(
            baseline_lines[1].text,
            0.94,
            0.0,
            baseline_lines[1].y1,
            750.0,
        ),
        _Line(
            baseline_lines[2].text,
            0.94,
            0.0,
            baseline_lines[2].y1,
            750.0,
        ),
        baseline_lines[3],
    ]

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "new_edge_concentration"
    assert decision.candidate_metrics.left_right_edge_line_count == 2


def test_candidate_merging_lines_into_one_edge_box_is_rejected() -> None:
    """行合并不能绕过触边门禁：字符高度聚集时仍应硬拒绝。"""
    baseline_lines = _body_lines(scores=(0.94, 0.94, 0.94, 0.94))
    merged_text = " ".join(line.text for line in baseline_lines)
    candidate_lines = [
        _Line(merged_text, 0.99, 0.0, 100.0, 850.0),
    ]

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "new_edge_concentration"
    assert decision.candidate_metrics.left_right_edge_line_count == 1
    assert decision.candidate_metrics.left_right_edge_character_ratio == 1.0


def test_candidate_with_new_out_of_bounds_text_is_rejected() -> None:
    """候选新增明显越界字符时先走硬拒绝。"""
    baseline_lines = _body_lines(scores=(0.93, 0.93, 0.93, 0.93))
    candidate_lines = [
        *baseline_lines,
        _Line("outside", 0.99, 900.0, 620.0, 1040.0),
    ]

    decision = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )

    assert decision.selected == "baseline"
    assert decision.reason == "candidate_out_of_bounds"
    assert decision.candidate_metrics.out_of_bounds_character_ratio > 0.02


@pytest.mark.parametrize(
    "invalid_case",
    [
        "string_width",
        "misaligned_arrays",
        "nan_score",
        "infinite_box",
        "reversed_box",
        "degenerate_polygon",
    ],
)
def test_invalid_external_structure_result_fails_explicitly(
    invalid_case: str,
) -> None:
    """错位、非有限数和坏几何不能静默转成质量分。"""
    raw = _result(_body_lines())
    overall = raw["overall_ocr_res"]
    assert isinstance(overall, dict)
    if invalid_case == "string_width":
        raw["width"] = "1000"
    elif invalid_case == "misaligned_arrays":
        texts = overall["rec_texts"]
        assert isinstance(texts, list)
        texts.pop()
    elif invalid_case == "nan_score":
        scores = overall["rec_scores"]
        assert isinstance(scores, list)
        scores[0] = math.nan
    elif invalid_case == "infinite_box":
        boxes = overall["rec_boxes"]
        assert isinstance(boxes, list)
        first_box = boxes[0]
        assert isinstance(first_box, list)
        first_box[0] = math.inf
    elif invalid_case == "reversed_box":
        boxes = overall["rec_boxes"]
        assert isinstance(boxes, list)
        boxes[0] = [400.0, 100.0, 100.0, 140.0]
    else:
        polygons = overall["rec_polys"]
        assert isinstance(polygons, list)
        polygons[0] = [
            [100.0, 100.0],
            [200.0, 100.0],
            [300.0, 100.0],
            [400.0, 100.0],
        ]

    with pytest.raises(ValidationError):
        StructureOCRResult.model_validate(raw)


def test_decision_and_geometry_metrics_are_scale_invariant() -> None:
    """等比例缩放图像和坐标不改变规则判断及归一化几何指标。"""
    baseline_lines = _eight_body_lines(
        (0.92, 0.91, 0.88, 0.84, 0.82, 0.80, 0.78, 0.76),
        tilt_degrees=7.0,
    )
    candidate_lines = _eight_body_lines(
        (0.97, 0.96, 0.96, 0.95, 0.95, 0.94, 0.94, 0.93),
        tilt_degrees=0.7,
    )
    original = select_doc_unwarping_candidate(
        _result(baseline_lines),
        _result(candidate_lines),
    )
    scaled = select_doc_unwarping_candidate(
        _result(baseline_lines, scale=4),
        _result(candidate_lines, scale=4),
    )

    assert scaled.selected == original.selected
    assert scaled.reason == original.reason
    assert scaled.positive_signal_count == original.positive_signal_count
    assert scaled.composite_gain == pytest.approx(original.composite_gain)
    assert (
        scaled.baseline_metrics.left_right_edge_character_ratio
        == pytest.approx(
            original.baseline_metrics.left_right_edge_character_ratio,
        )
    )
    assert scaled.baseline_metrics.out_of_bounds_character_ratio == (
        pytest.approx(
            original.baseline_metrics.out_of_bounds_character_ratio,
        )
    )
    assert scaled.baseline_metrics.robust_line_tilt_degrees == pytest.approx(
        original.baseline_metrics.robust_line_tilt_degrees,
    )


def test_empty_aligned_candidate_is_valid_but_never_selected() -> None:
    """空数组契约本身有效，但候选没有正文证据时保留基线。"""
    baseline = _result(_body_lines(scores=(0.93, 0.93, 0.93, 0.93)))
    candidate = _result([])

    decision = select_doc_unwarping_candidate(baseline, candidate)

    assert decision.selected == "baseline"
    assert decision.reason == "candidate_empty"
    candidate_model = StructureOCRResult.model_validate(candidate)
    metrics = calculate_doc_unwarping_metrics(candidate_model)
    assert metrics.character_count == 0
    assert metrics.score_p10 == 0.0
