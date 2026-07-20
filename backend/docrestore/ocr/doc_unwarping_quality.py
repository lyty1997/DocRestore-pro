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

"""UVDoc 基线/候选的保守质量选择器。

选择器只消费 Paddle structure 的结构化逐行结果，不把“输出更长”当成改善。
外部结果会先经过严格的 Pydantic 校验；几何或数组契约损坏时直接抛出
``ValidationError``，避免以残缺证据做自动决策。
"""

from __future__ import annotations

import math
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from statistics import median
from typing import Annotated, Literal, Self, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator

FiniteFloat: TypeAlias = Annotated[float, Field(allow_inf_nan=False)]
OCRScore: TypeAlias = Annotated[
    float,
    Field(strict=True, ge=0.0, le=1.0, allow_inf_nan=False),
]
ImageDimension: TypeAlias = Annotated[int, Field(strict=True, gt=0)]

# 这些常量是离线准入规则的一部分。改动阈值时应同时重跑真实平页/曲面页矩阵。
HIGH_CONFIDENCE_SCORE = 0.90
EDGE_MARGIN_RATIO = 0.015
INTERNAL_MARGIN_RATIO = 0.03
MIN_BASELINE_CHARACTERS = 12
MIN_BASELINE_HIGH_CONFIDENCE_CHARACTERS = 8
MIN_BASELINE_TRIGRAMS = 8
MIN_BASELINE_TRIGRAM_RECALL = 0.85
MIN_BASELINE_ORDERED_RECALL = 0.80
MAX_OUT_OF_BOUNDS_RATIO = 0.02
MAX_OUT_OF_BOUNDS_INCREASE = 0.01
MIN_HIGH_CONFIDENCE_RETAIN_RATIO = 0.80
MIN_TOTAL_CHARACTER_RETAIN_RATIO = 0.80
MAX_EDGE_RATIO_INCREASE = 0.08
MIN_NEW_EDGE_LINE_COUNT = 2
MAX_ABSOLUTE_EDGE_CHARACTER_RATIO = 0.25
MAX_DUPLICATE_CHARACTER_RATIO = 0.30
MAX_DUPLICATE_RATIO_INCREASE = 0.15
MIN_TILT_LINE_COUNT = 8
MIN_COMPOSITE_GAIN = 1.5
MIN_POSITIVE_SIGNALS = 2


class OverallOCRResult(BaseModel):
    """Paddle ``overall_ocr_res`` 中参与择优的字段。"""

    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    rec_boxes: list[list[FiniteFloat]]
    rec_polys: list[list[list[FiniteFloat]]]
    rec_texts: list[str]
    rec_scores: list[OCRScore]

    @model_validator(mode="after")
    def validate_line_contract(self) -> Self:
        """校验数组对齐、bbox 方向及 polygon 非退化约束。"""
        lengths = {
            len(self.rec_boxes),
            len(self.rec_polys),
            len(self.rec_texts),
            len(self.rec_scores),
        }
        if len(lengths) != 1:
            raise ValueError(
                "rec_boxes/rec_polys/rec_texts/rec_scores 必须逐行一一对应",
            )

        for index, box in enumerate(self.rec_boxes):
            if len(box) != 4:
                raise ValueError(f"rec_boxes[{index}] 必须恰好包含 4 个坐标")
            x1, y1, x2, y2 = box
            if x1 >= x2 or y1 >= y2:
                raise ValueError(
                    f"rec_boxes[{index}] 必须满足 x1 < x2 且 y1 < y2",
                )

        for index, polygon in enumerate(self.rec_polys):
            if len(polygon) < 3:
                raise ValueError(f"rec_polys[{index}] 至少需要 3 个顶点")
            if any(len(point) != 2 for point in polygon):
                raise ValueError(
                    f"rec_polys[{index}] 的每个顶点必须恰好包含 x/y",
                )
            if len({(point[0], point[1]) for point in polygon}) != len(polygon):
                raise ValueError(f"rec_polys[{index}] 含重复顶点并已退化")
            if _polygon_area(polygon) <= 1e-9:
                raise ValueError(f"rec_polys[{index}] 面积为零并已退化")
        return self


class StructureOCRResult(BaseModel):
    """一份 structure 候选快照。

    Paddle 的真实 JSON 把 ``width/height`` 放在 structure 顶层，把逐行字段
    放在 ``overall_ocr_res``；该模型直接匹配这一外部契约，并忽略与择优无关
    的 layout、模型配置等额外字段。
    """

    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    width: ImageDimension
    height: ImageDimension
    overall_ocr_res: OverallOCRResult


class DocUnwarpingMetrics(BaseModel):
    """单个 OCR 候选的尺度无关质量指标。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    line_count: int
    character_count: int
    character_weighted_mean_score: float
    score_p10: float
    high_confidence_character_count: int
    left_right_edge_character_ratio: float
    left_right_edge_line_count: int
    out_of_bounds_character_ratio: float
    duplicate_line_character_ratio: float
    robust_line_tilt_degrees: float
    tilt_line_count: int
    internal_high_confidence_trigram_count: int


DocUnwarpingChoice: TypeAlias = Literal["baseline", "candidate"]
DocUnwarpingReason: TypeAlias = Literal[
    "baseline_evidence_insufficient",
    "candidate_empty",
    "candidate_out_of_bounds",
    "body_text_lost",
    "baseline_text_not_preserved",
    "baseline_reading_order_not_preserved",
    "high_confidence_text_lost",
    "candidate_text_repeated",
    "new_edge_concentration",
    "candidate_metric_regressed",
    "quality_gain_insufficient",
    "candidate_quality_improved",
]


class DocUnwarpingDecision(BaseModel):
    """可序列化、可审计的自动择优结论。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    selected: DocUnwarpingChoice
    reason: DocUnwarpingReason
    baseline_metrics: DocUnwarpingMetrics
    candidate_metrics: DocUnwarpingMetrics
    baseline_internal_trigram_recall: float
    baseline_internal_ordered_recall: float
    edge_metrics_compared: bool
    composite_gain: float
    positive_signal_count: int

    @property
    def use_candidate(self) -> bool:
        """是否采用 UVDoc 候选。"""
        return self.selected == "candidate"


def select_doc_unwarping_candidate(
    baseline: object,
    candidate: object,
    *,
    compare_edge_metrics: bool = True,
) -> DocUnwarpingDecision:
    """严格校验两个 structure 结果并保守选择 UVDoc 候选。

    所有硬拒绝都先于综合评分。只有至少两类独立改善信号、没有关键指标
    回归且综合增益越过保守阈值时才选择候选；其余情况一律保留基线。
    """
    baseline_result = StructureOCRResult.model_validate(baseline)
    candidate_result = StructureOCRResult.model_validate(candidate)
    # 基线内部锚点原文及其 trigram 只提取一次，供质量指标、trigram 召回、
    # 顺序召回三处复用，避免对 baseline 重复做 NFKC 归一化与 polygon 顶点扫描。
    baseline_anchor_texts = _internal_high_confidence_texts(baseline_result)
    baseline_anchor_trigrams = _all_trigrams(baseline_anchor_texts)
    baseline_metrics = calculate_doc_unwarping_metrics(
        baseline_result,
        precomputed_anchor_trigrams=baseline_anchor_trigrams,
    )
    candidate_metrics = calculate_doc_unwarping_metrics(candidate_result)
    trigram_recall = _baseline_internal_trigram_recall(
        baseline_result,
        candidate_result,
        baseline_ngrams=baseline_anchor_trigrams,
    )
    ordered_recall = _baseline_internal_ordered_recall(
        baseline_result,
        candidate_result,
        baseline_texts=baseline_anchor_texts,
    )

    hard_rejection = _hard_rejection_reason(
        baseline_metrics,
        candidate_metrics,
        trigram_recall=trigram_recall,
        ordered_recall=ordered_recall,
        compare_edge_metrics=compare_edge_metrics,
    )
    if hard_rejection is not None:
        return _baseline_decision(
            hard_rejection,
            baseline_metrics,
            candidate_metrics,
            trigram_recall,
            ordered_recall,
            compare_edge_metrics,
        )

    gains = _metric_gains(
        baseline_metrics,
        candidate_metrics,
        trigram_recall,
        compare_edge_metrics=compare_edge_metrics,
    )
    if gains.mean_score < -0.015 and gains.score_p10 < -0.03:
        return _baseline_decision(
            "candidate_metric_regressed",
            baseline_metrics,
            candidate_metrics,
            trigram_recall,
            ordered_recall,
            compare_edge_metrics,
            composite_gain=gains.composite,
            positive_signal_count=gains.positive_signal_count,
        )
    if (
        gains.positive_signal_count < MIN_POSITIVE_SIGNALS
        or gains.composite < MIN_COMPOSITE_GAIN
        or not gains.primary_signal_present
    ):
        return _baseline_decision(
            "quality_gain_insufficient",
            baseline_metrics,
            candidate_metrics,
            trigram_recall,
            ordered_recall,
            compare_edge_metrics,
            composite_gain=gains.composite,
            positive_signal_count=gains.positive_signal_count,
        )
    return DocUnwarpingDecision(
        selected="candidate",
        reason="candidate_quality_improved",
        baseline_metrics=baseline_metrics,
        candidate_metrics=candidate_metrics,
        baseline_internal_trigram_recall=trigram_recall,
        baseline_internal_ordered_recall=ordered_recall,
        edge_metrics_compared=compare_edge_metrics,
        composite_gain=gains.composite,
        positive_signal_count=gains.positive_signal_count,
    )


def _hard_rejection_reason(
    baseline: DocUnwarpingMetrics,
    candidate: DocUnwarpingMetrics,
    *,
    trigram_recall: float,
    ordered_recall: float,
    compare_edge_metrics: bool,
) -> DocUnwarpingReason | None:
    """返回首个确定性风险；``None`` 表示可进入综合评分。"""
    if (
        baseline.character_count < MIN_BASELINE_CHARACTERS
        or baseline.high_confidence_character_count
        < MIN_BASELINE_HIGH_CONFIDENCE_CHARACTERS
        or baseline.internal_high_confidence_trigram_count
        < MIN_BASELINE_TRIGRAMS
    ):
        return "baseline_evidence_insufficient"
    if candidate.character_count == 0:
        return "candidate_empty"
    if (
        candidate.out_of_bounds_character_ratio > MAX_OUT_OF_BOUNDS_RATIO
        and candidate.out_of_bounds_character_ratio
        > baseline.out_of_bounds_character_ratio + MAX_OUT_OF_BOUNDS_INCREASE
    ):
        return "candidate_out_of_bounds"
    if trigram_recall < MIN_BASELINE_TRIGRAM_RECALL:
        return "baseline_text_not_preserved"
    if ordered_recall < MIN_BASELINE_ORDERED_RECALL:
        return "baseline_reading_order_not_preserved"
    if (
        candidate.high_confidence_character_count
        < baseline.high_confidence_character_count
        * MIN_HIGH_CONFIDENCE_RETAIN_RATIO
    ):
        return "high_confidence_text_lost"
    if (
        candidate.character_count
        < baseline.character_count * MIN_TOTAL_CHARACTER_RETAIN_RATIO
    ):
        return "body_text_lost"
    if (
        candidate.duplicate_line_character_ratio
        >= MAX_DUPLICATE_CHARACTER_RATIO
        and candidate.duplicate_line_character_ratio
        > baseline.duplicate_line_character_ratio + MAX_DUPLICATE_RATIO_INCREASE
    ):
        return "candidate_text_repeated"
    if compare_edge_metrics and _has_new_edge_concentration(
        baseline,
        candidate,
    ):
        return "new_edge_concentration"
    return None


def _has_new_edge_concentration(
    baseline: DocUnwarpingMetrics,
    candidate: DocUnwarpingMetrics,
) -> bool:
    """检测 UVDoc 把多行压到固定画布边缘的截字风险。"""
    edge_ratio_increased = (
        candidate.left_right_edge_character_ratio
        > baseline.left_right_edge_character_ratio + MAX_EDGE_RATIO_INCREASE
    )
    new_edge_lines = (
        candidate.left_right_edge_line_count
        >= baseline.left_right_edge_line_count + MIN_NEW_EDGE_LINE_COUNT
    )
    return edge_ratio_increased and (
        new_edge_lines
        or candidate.left_right_edge_character_ratio
        >= MAX_ABSOLUTE_EDGE_CHARACTER_RATIO
    )


def calculate_doc_unwarping_metrics(
    result: StructureOCRResult,
    *,
    precomputed_anchor_trigrams: Counter[str] | None = None,
) -> DocUnwarpingMetrics:
    """计算字符加权、边缘和 polygon 倾斜指标。

    ``precomputed_anchor_trigrams`` 允许调用方传入已算好的高置信 trigram，
    避免对同一结果重复提取锚点文本；``None`` 时按当前结果即时计算。
    """
    overall = result.overall_ocr_res
    character_weights = [_character_count(text) for text in overall.rec_texts]
    character_count = sum(character_weights)
    weighted_score_sum = sum(
        score * weight
        for score, weight in zip(
            overall.rec_scores,
            character_weights,
            strict=True,
        )
    )
    mean_score = (
        weighted_score_sum / character_count if character_count else 0.0
    )
    score_p10 = _weighted_quantile(
        overall.rec_scores,
        character_weights,
        0.10,
    )
    high_confidence_count = sum(
        weight
        for score, weight in zip(
            overall.rec_scores,
            character_weights,
            strict=True,
        )
        if score >= HIGH_CONFIDENCE_SCORE
    )
    edge_count = 0
    edge_line_count = 0
    out_of_bounds_count = 0
    line_tilts: list[float] = []
    for box, polygon, weight in zip(
        overall.rec_boxes,
        overall.rec_polys,
        character_weights,
        strict=True,
    ):
        if weight <= 0:
            continue
        if _is_at_left_or_right_edge(box, polygon, result.width):
            edge_count += weight
            edge_line_count += 1
        if _is_out_of_bounds(box, polygon, result.width, result.height):
            out_of_bounds_count += weight
        line_tilts.append(_polygon_line_tilt_degrees(polygon))

    anchor_trigrams = (
        precomputed_anchor_trigrams
        if precomputed_anchor_trigrams is not None
        else _internal_high_confidence_trigrams(result)
    )
    return DocUnwarpingMetrics(
        line_count=len(overall.rec_texts),
        character_count=character_count,
        character_weighted_mean_score=mean_score,
        score_p10=score_p10,
        high_confidence_character_count=high_confidence_count,
        left_right_edge_character_ratio=(
            edge_count / character_count if character_count else 0.0
        ),
        left_right_edge_line_count=edge_line_count,
        out_of_bounds_character_ratio=(
            out_of_bounds_count / character_count if character_count else 0.0
        ),
        duplicate_line_character_ratio=_duplicate_line_character_ratio(
            overall.rec_texts,
        ),
        robust_line_tilt_degrees=_robust_line_tilt(line_tilts),
        tilt_line_count=len(line_tilts),
        internal_high_confidence_trigram_count=sum(anchor_trigrams.values()),
    )


class _MetricGains(BaseModel):
    """选择器内部使用的差值与综合分。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    mean_score: float
    score_p10: float
    composite: float
    positive_signal_count: int
    primary_signal_present: bool


def _metric_gains(
    baseline: DocUnwarpingMetrics,
    candidate: DocUnwarpingMetrics,
    trigram_recall: float,
    *,
    compare_edge_metrics: bool,
) -> _MetricGains:
    mean_gain = (
        candidate.character_weighted_mean_score
        - baseline.character_weighted_mean_score
    )
    p10_gain = candidate.score_p10 - baseline.score_p10
    high_confidence_gain = (
        candidate.high_confidence_character_count
        - baseline.high_confidence_character_count
    ) / max(baseline.high_confidence_character_count, 1)
    tilt_gain = _relative_tilt_gain(baseline, candidate)
    edge_gain = (
        baseline.left_right_edge_character_ratio
        - candidate.left_right_edge_character_ratio
        if compare_edge_metrics
        else 0.0
    )

    mean_score_signal = mean_gain >= 0.015
    p10_signal = p10_gain >= 0.025
    high_confidence_signal = high_confidence_gain >= 0.08
    tilt_signal = (
        baseline.robust_line_tilt_degrees
        - candidate.robust_line_tilt_degrees >= 1.0
        and tilt_gain >= 0.20
    )
    edge_signal = compare_edge_metrics and edge_gain >= 0.04
    positive_signals = sum((
        mean_score_signal,
        p10_signal,
        high_confidence_signal,
        tilt_signal,
        edge_signal,
    ))
    high_confidence_ratio = (
        candidate.high_confidence_character_count
        / baseline.high_confidence_character_count
    )
    composite = (
        _clamp(mean_gain / 0.02)
        + _clamp(p10_gain / 0.04)
        + _clamp(tilt_gain / 0.30)
        + 0.50
        * _clamp(math.log(high_confidence_ratio) / math.log(1.10))
        + 0.75 * _clamp(edge_gain / 0.08)
        - 2.0 * _clamp((0.95 - trigram_recall) / 0.15, 0.0, 1.0)
    )
    return _MetricGains(
        mean_score=mean_gain,
        score_p10=p10_gain,
        composite=composite,
        positive_signal_count=positive_signals,
        primary_signal_present=(
            mean_score_signal or p10_signal or tilt_signal
        ),
    )


def _relative_tilt_gain(
    baseline: DocUnwarpingMetrics,
    candidate: DocUnwarpingMetrics,
) -> float:
    """只在双方都有至少八条正文行时比较相对倾斜改善。"""
    if (
        baseline.tilt_line_count < MIN_TILT_LINE_COUNT
        or candidate.tilt_line_count < MIN_TILT_LINE_COUNT
    ):
        return 0.0
    if baseline.robust_line_tilt_degrees > 0.0:
        return (
            baseline.robust_line_tilt_degrees
            - candidate.robust_line_tilt_degrees
        ) / baseline.robust_line_tilt_degrees
    return -1.0 if candidate.robust_line_tilt_degrees > 0.0 else 0.0


def _baseline_decision(
    reason: DocUnwarpingReason,
    baseline: DocUnwarpingMetrics,
    candidate: DocUnwarpingMetrics,
    trigram_recall: float,
    ordered_recall: float,
    edge_metrics_compared: bool,
    *,
    composite_gain: float = 0.0,
    positive_signal_count: int = 0,
) -> DocUnwarpingDecision:
    return DocUnwarpingDecision(
        selected="baseline",
        reason=reason,
        baseline_metrics=baseline,
        candidate_metrics=candidate,
        baseline_internal_trigram_recall=trigram_recall,
        baseline_internal_ordered_recall=ordered_recall,
        edge_metrics_compared=edge_metrics_compared,
        composite_gain=composite_gain,
        positive_signal_count=positive_signal_count,
    )


def _baseline_internal_trigram_recall(
    baseline: StructureOCRResult,
    candidate: StructureOCRResult,
    *,
    baseline_ngrams: Counter[str] | None = None,
) -> float:
    if baseline_ngrams is None:
        baseline_ngrams = _internal_high_confidence_trigrams(baseline)
    if not baseline_ngrams:
        return 1.0
    candidate_ngrams = _all_trigrams(candidate.overall_ocr_res.rec_texts)
    retained = sum((baseline_ngrams & candidate_ngrams).values())
    return retained / sum(baseline_ngrams.values())


def _baseline_internal_ordered_recall(
    baseline: StructureOCRResult,
    candidate: StructureOCRResult,
    *,
    baseline_texts: list[str] | None = None,
) -> float:
    """按字符最长公共子序列近似保护基线正文阅读顺序。"""
    source_texts = (
        baseline_texts
        if baseline_texts is not None
        else _internal_high_confidence_texts(baseline)
    )
    baseline_text = "\n".join(
        _normalize_anchor_text(text)
        for text in source_texts
    )
    if not baseline_text:
        return 1.0
    candidate_text = "\n".join(
        normalized
        for text in candidate.overall_ocr_res.rec_texts
        if (normalized := _normalize_anchor_text(text))
    )
    matched = sum(
        block.size
        for block in SequenceMatcher(
            None,
            baseline_text,
            candidate_text,
            autojunk=False,
        ).get_matching_blocks()
    )
    return matched / len(baseline_text)


def _internal_high_confidence_trigrams(
    result: StructureOCRResult,
) -> Counter[str]:
    return _all_trigrams(_internal_high_confidence_texts(result))


def _internal_high_confidence_texts(
    result: StructureOCRResult,
) -> list[str]:
    overall = result.overall_ocr_res
    texts: list[str] = []
    for box, polygon, text, score in zip(
        overall.rec_boxes,
        overall.rec_polys,
        overall.rec_texts,
        overall.rec_scores,
        strict=True,
    ):
        if score < HIGH_CONFIDENCE_SCORE:
            continue
        xs = [box[0], box[2], *(point[0] for point in polygon)]
        ys = [box[1], box[3], *(point[1] for point in polygon)]
        if (
            min(xs) <= result.width * INTERNAL_MARGIN_RATIO
            or max(xs) >= result.width * (1.0 - INTERNAL_MARGIN_RATIO)
            or min(ys) <= result.height * INTERNAL_MARGIN_RATIO
            or max(ys) >= result.height * (1.0 - INTERNAL_MARGIN_RATIO)
        ):
            continue
        if len(_normalize_anchor_text(text)) >= 6:
            texts.append(text)
    return texts


def _duplicate_line_character_ratio(texts: list[str]) -> float:
    """估计精确重复长行占比，短标签重复不作为整页复制证据。"""
    normalized_lines = [
        normalized
        for text in texts
        if len(normalized := _normalize_anchor_text(text)) >= 6
    ]
    total = sum(len(text) for text in normalized_lines)
    if total == 0:
        return 0.0
    seen: set[str] = set()
    duplicate_characters = 0
    for text in normalized_lines:
        if text in seen:
            duplicate_characters += len(text)
        else:
            seen.add(text)
    return duplicate_characters / total


def _all_trigrams(texts: list[str]) -> Counter[str]:
    trigrams: Counter[str] = Counter()
    for text in texts:
        normalized = _normalize_anchor_text(text)
        trigrams.update(
            normalized[index:index + 3]
            for index in range(max(len(normalized) - 2, 0))
        )
    return trigrams


def _normalize_anchor_text(text: str) -> str:
    """锚点只保留字母、数字、汉字等字母数字字符及下划线。"""
    return "".join(
        character
        for character in unicodedata.normalize("NFKC", text).casefold()
        if character.isalnum() or character == "_"
    )


def _character_count(text: str) -> int:
    return sum(not character.isspace() for character in text)


def _is_at_left_or_right_edge(
    box: list[float],
    polygon: list[list[float]],
    width: int,
) -> bool:
    xs = [box[0], box[2], *(point[0] for point in polygon)]
    margin = width * EDGE_MARGIN_RATIO
    return min(xs) <= margin or max(xs) >= width - margin


def _is_out_of_bounds(
    box: list[float],
    polygon: list[list[float]],
    width: int,
    height: int,
) -> bool:
    xs = [box[0], box[2], *(point[0] for point in polygon)]
    ys = [box[1], box[3], *(point[1] for point in polygon)]
    return min(xs) < 0.0 or max(xs) > width or min(ys) < 0.0 or max(ys) > height


def _polygon_line_tilt_degrees(polygon: list[list[float]]) -> float:
    """按 polygon 上下边估计文字行方向，输出 ``0..90`` 度。"""
    # Paddle 的 rec_polys 顺序为左上、右上、右下、左下。
    if len(polygon) == 4:
        top_angle = _normalized_angle_degrees(
            polygon[1][0] - polygon[0][0],
            polygon[1][1] - polygon[0][1],
        )
        bottom_angle = _normalized_angle_degrees(
            polygon[2][0] - polygon[3][0],
            polygon[2][1] - polygon[3][1],
        )
        return float(median((abs(top_angle), abs(bottom_angle))))
    dx, dy = _farthest_pair_vector(polygon)
    return abs(_normalized_angle_degrees(dx, dy))


def _normalized_angle_degrees(dx: float, dy: float) -> float:
    angle = math.degrees(math.atan2(dy, dx))
    while angle > 90.0:
        angle -= 180.0
    while angle < -90.0:
        angle += 180.0
    return angle


def _robust_line_tilt(line_tilts: list[float]) -> float:
    """返回 ``median(abs(angle)) + MAD``；正文少于 8 行时禁用。"""
    if len(line_tilts) < MIN_TILT_LINE_COUNT:
        return 0.0
    center = float(median(line_tilts))
    mad = float(median(abs(value - center) for value in line_tilts))
    return center + mad


def _farthest_pair_vector(polygon: list[list[float]]) -> tuple[float, float]:
    best_dx = 0.0
    best_dy = 0.0
    best_distance = -1.0
    for left_index, left in enumerate(polygon):
        for right in polygon[left_index + 1:]:
            dx = right[0] - left[0]
            dy = right[1] - left[1]
            distance = dx * dx + dy * dy
            if distance > best_distance:
                best_dx = dx
                best_dy = dy
                best_distance = distance
    return best_dx, best_dy


def _polygon_area(polygon: list[list[float]]) -> float:
    area_twice = 0.0
    for index, point in enumerate(polygon):
        next_point = polygon[(index + 1) % len(polygon)]
        area_twice += point[0] * next_point[1] - next_point[0] * point[1]
    return abs(area_twice) / 2.0


def _weighted_quantile(
    values: list[float],
    weights: list[int],
    quantile: float,
) -> float:
    weighted_values = sorted(
        (value, weight)
        for value, weight in zip(values, weights, strict=True)
        if weight > 0
    )
    total_weight = sum(weight for _, weight in weighted_values)
    if total_weight == 0:
        return 0.0
    target = total_weight * quantile
    cumulative = 0
    for value, weight in weighted_values:
        cumulative += weight
        if cumulative >= target:
            return value
    return weighted_values[-1][0]


def _clamp(value: float, lower: float = -1.0, upper: float = 1.0) -> float:
    return min(max(value, lower), upper)
