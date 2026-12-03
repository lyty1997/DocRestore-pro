# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""同页画布证据与 VL 版面/成稿的保守分歧检查。

本模块只产出复核信号，不认定模型正确，不替换内容；调用方必须先校验输入哈希。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from html import unescape
from typing import Literal

from docrestore.models import LayoutRegion
from docrestore.processing.cleaner import OCRCleaner
from docrestore.processing.ppvl_correction import correct_table_columns
from docrestore.processing.ppvl_evidence import PageEvidence
from docrestore.processing.ppvl_table_audit import find_table_column_clues
from docrestore.processing.preocr_experiment import Box

_CONTENT_LABELS = frozenset({
    "text", "paragraph_title", "doc_title", "figure_title", "table", "image",
    "chart", "formula",
})
_FIGURE_LABELS = frozenset({"image", "chart"})
_OUTSIDE_LAYOUT_LABELS = frozenset({
    "image", "chart", "table", "formula", "doc_title", "paragraph_title",
})
_VL_TEXT_LABELS = frozenset({
    "text", "paragraph_title", "doc_title", "figure_title", "algorithm", "table",
    "formula",
})
_HTML_TAG_RE = re.compile(
    r"</?(?:table|thead|tbody|tfoot|tr|td|th|p|div|span|br|strong|em|code|pre)\b[^>]*>",
    re.I,
)


@dataclass(frozen=True)
class AuditIssue:
    """一条待核查信号，坐标属于 PP 画布；表格列位的 related 为 PP 行索引。"""

    code: str
    source: str
    index: int
    bbox: Box | None = None
    score: float | None = None
    coverage: float | None = None
    related: tuple[int, ...] = ()
    severity: Literal["review", "info"] = "review"


def _area(box: Box) -> int:
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _intersection(left: Box, right: Box) -> Box:
    return (max(left[0], right[0]), max(left[1], right[1]),
            min(left[2], right[2]), min(left[3], right[3]))


def _coverage(box: Box, boxes: list[Box]) -> float:
    """计算多个矩形的并集覆盖率，避免重叠块被重复计数。"""
    size = _area(box)
    if not size:
        return 0.0
    pieces = [
        piece for candidate in boxes if _area(piece := _intersection(box, candidate))
    ]
    xs = sorted({x for piece in pieces for x in (piece[0], piece[2])})
    total = 0
    for x0, x1 in zip(xs, xs[1:], strict=False):
        spans = sorted((p[1], p[3]) for p in pieces if p[0] < x1 and p[2] > x0)
        if not spans:
            continue
        start, end = spans[0]
        height = 0
        for lo, hi in spans[1:]:
            if lo > end:
                height += end - start
                start, end = lo, hi
            else:
                end = max(end, hi)
        total += (x1 - x0) * (height + end - start)
    return total / size


def _valid_box(box: Box, width: int, height: int) -> bool:
    return 0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height


def _in_excluded_area(box: Box, excluded: list[Box]) -> bool:
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return any(x0 <= cx <= x1 and y0 <= cy <= y1 for x0, y0, x1, y1 in excluded)


def _normalize(text: str) -> str:
    """忽略排版空白和常见 HTML 标签；保留大小写、数字和代码标点。"""
    text = _HTML_TAG_RE.sub("", text)
    return "".join(unicodedata.normalize("NFKC", unescape(text)).split())


def _shift_to_canvas(box: Box, crop: Box) -> Box:
    return (box[0] + crop[0], box[1] + crop[1], box[2] + crop[0], box[3] + crop[1])


def _validate_boxes(
    evidence: PageEvidence,
    canvas_size: tuple[int, int],
    crop: Box,
    vl_size: tuple[int, int],
    vl_regions: list[LayoutRegion],
    excluded: list[Box],
) -> None:
    """验证所有比较都在各自有效的像素边界内。"""
    width, height = canvas_size
    if not _valid_box(crop, width, height):
        raise ValueError("正文框不属于画布")
    if vl_size != (crop[2] - crop[0], crop[3] - crop[1]):
        raise ValueError("VL 底图尺寸与画布裁框不一致")
    if any(not _valid_box(box, width, height) for box in excluded):
        raise ValueError("界面证据框不属于画布")
    for region in vl_regions:
        if not _valid_box(region.bbox, *vl_size):
            raise ValueError("VL 区域框不属于实际 OCR 输入")
    for item in [*evidence.layout, *evidence.guard_layout]:
        if not _valid_box(item.bbox, width, height):
            raise ValueError("PP 证据框不属于画布")
    for line in evidence.lines:
        if not _valid_box(line.bbox, width, height):
            raise ValueError("PP 文字行框不属于画布")


def _layout_issues(
    evidence: PageEvidence, crop: Box, excluded: list[Box],
    figure_boxes: list[Box], table_boxes: list[Box], min_score: float,
) -> list[AuditIssue]:
    """检查内容跨裁框以及 PP 图像与 VL 图像/表格的几何分歧。"""
    issues: list[AuditIssue] = []
    layouts = (("pp_layout", evidence.layout), ("guard_layout", evidence.guard_layout))
    for source, layout in layouts:
        for index, item in enumerate(layout):
            if (item.label not in _CONTENT_LABELS
                    or _in_excluded_area(item.bbox, excluded)):
                continue
            if item.score is not None and item.score < min_score:
                continue
            coverage = _coverage(item.bbox, [crop])
            if item.label not in _FIGURE_LABELS or coverage < 0.98:
                continue
            if source == "guard_layout":
                primary = [r.bbox for r in evidence.layout
                           if r.label in _FIGURE_LABELS
                           and (r.score is None or r.score >= min_score)]
                if _coverage(item.bbox, primary) >= 0.80:
                    continue
            figure_coverage = _coverage(item.bbox, figure_boxes)
            if figure_coverage >= 0.80:
                continue
            table_coverage = _coverage(item.bbox, table_boxes)
            code = (
                "figure_inside_table" if table_coverage >= 0.50
                else "figure_missing_in_vl"
            )
            issues.append(AuditIssue(code, source, index, item.bbox, item.score,
                                     round(max(figure_coverage, table_coverage), 4)))
    return issues


def _line_issues(
    evidence: PageEvidence, crop: Box, excluded: list[Box],
    vl_regions: list[LayoutRegion],
    vl_boxes: list[Box], figure_boxes: list[Box], final_markdown: str, min_score: float,
) -> list[AuditIssue]:
    """以行几何找对应 VL 内容及最终正文，保留有歧义的差异。"""
    issues: list[AuditIssue] = []
    normalized_final = _normalize(final_markdown)
    for index, line in enumerate(evidence.lines):
        text = _normalize(line.text)
        short_non_numeric = len(text) < 4 and not any(c.isdigit() for c in text)
        if (line.score < min_score or short_non_numeric
                or _in_excluded_area(line.bbox, excluded)):
            continue
        crop_coverage = _coverage(line.bbox, [crop])
        if crop_coverage < 0.98:
            continue
        matches = tuple(sorted((
            i for i, region in enumerate(vl_regions)
            if region.label not in _FIGURE_LABELS
            and _coverage(line.bbox, [vl_boxes[i]]) >= 0.05
            and region.content.strip()
        ), key=lambda i: (vl_boxes[i][0], vl_boxes[i][1])))
        region_text = "".join(_normalize(vl_regions[i].content) for i in matches)
        if text and text in region_text:
            if text not in normalized_final:
                issues.append(AuditIssue("matched_text_missing_final", "pp_line", index,
                                         line.bbox, line.score, related=matches))
        elif _coverage(line.bbox, figure_boxes) >= 0.80:
            issues.append(AuditIssue(
                "text_visible_in_figure", "pp_line", index, line.bbox,
                line.score, severity="info",
            ))
        else:
            code = "text_disagreement" if matches else "text_missing_in_vl"
            issues.append(AuditIssue(code, "pp_line", index, line.bbox, line.score,
                                     related=matches))
    return issues


def crop_conflicts(
    evidence: PageEvidence,
    canvas_size: tuple[int, int],
    crop: Box,
    *,
    excluded_boxes: list[Box] | None = None,
    min_layout_score: float = 0.45,
    min_line_score: float = 0.90,
) -> list[AuditIssue]:
    """识别与裁框相交但未被完整保留的版面或文字，供前后两阶段复用。"""
    _validate_boxes(evidence, canvas_size, crop,
                    (crop[2] - crop[0], crop[3] - crop[1]), [], excluded_boxes or [])
    excluded = excluded_boxes or []
    issues: list[AuditIssue] = []
    layouts = (("pp_layout", evidence.layout), ("guard_layout", evidence.guard_layout))
    for source, regions in layouts:
        for index, region in enumerate(regions):
            if (region.label not in _CONTENT_LABELS
                    or _in_excluded_area(region.bbox, excluded)
                    or (region.score is not None and region.score < min_layout_score)):
                continue
            coverage = _coverage(region.bbox, [crop])
            if 0 < coverage < 0.98:
                issues.append(AuditIssue(
                    "crop_clips_layout", source, index, region.bbox,
                    region.score, round(coverage, 4),
                ))
            elif coverage == 0 and region.label in _OUTSIDE_LAYOUT_LABELS:
                issues.append(AuditIssue(
                    "crop_excludes_layout", source, index, region.bbox,
                    region.score, 0.0,
                ))
    for index, line in enumerate(evidence.lines):
        if line.score < min_line_score or _in_excluded_area(line.bbox, excluded):
            continue
        coverage = _coverage(line.bbox, [crop])
        if 0 < coverage < 0.98:
            issues.append(AuditIssue("crop_clips_line", "pp_line", index, line.bbox,
                                     line.score, round(coverage, 4)))
        elif coverage == 0 and (
            len(_normalize(line.text)) >= 4 or any(c.isdigit() for c in line.text)
        ):
            issues.append(AuditIssue("crop_excludes_line", "pp_line", index, line.bbox,
                                     line.score, 0.0))
    return issues


def _replacement_issues(
    raw: str, regions: list[LayoutRegion], boxes: list[Box],
) -> list[AuditIssue]:
    issues = [AuditIssue("vl_replacement_character", "vl_region", index, boxes[index])
              for index, region in enumerate(regions) if "\ufffd" in region.content]
    if "\ufffd" in raw and not issues:
        issues.append(AuditIssue("vl_replacement_character", "page", 0))
    return issues


def audit_page(
    evidence: PageEvidence,
    canvas_size: tuple[int, int],
    crop_box: Box | None,
    vl_size: tuple[int, int],
    vl_regions: list[LayoutRegion],
    raw_markdown: str,
    final_markdown: str,
    *,
    excluded_boxes: list[Box] | None = None,
    raw_image_hashes: list[str] | None = None,
    final_image_hashes: set[str] | None = None,
    min_layout_score: float = 0.45,
    min_line_score: float = 0.90,
) -> list[AuditIssue]:
    """在画布坐标上检查裁图、PP 对 VL、VL 对成稿；异常只标记。

    ``raw_image_hashes`` 按 VL 图片引用阅读序排列；调用方须校验文件真实哈希。
    使用内容的检测分数只是经验筛选，分数缺失的旧版证据不会被伪造为高分。
    """
    crop = crop_box or (0, 0, *canvas_size)
    excluded = excluded_boxes or []
    _validate_boxes(evidence, canvas_size, crop, vl_size, vl_regions, excluded)
    vl_boxes = [_shift_to_canvas(region.bbox, crop) for region in vl_regions]
    figure_boxes = [
        vl_boxes[i] for i, region in enumerate(vl_regions)
        if region.label in _FIGURE_LABELS
    ]
    table_boxes = [
        vl_boxes[i] for i, region in enumerate(vl_regions) if region.label == "table"
    ]
    issues = crop_conflicts(
        evidence, canvas_size, crop, excluded_boxes=excluded,
        min_layout_score=min_layout_score, min_line_score=min_line_score,
    )
    issues.extend(_layout_issues(
        evidence, crop, excluded, figure_boxes, table_boxes, min_layout_score,
    ))
    issues.extend(_line_issues(
        evidence, crop, excluded, vl_regions, vl_boxes, figure_boxes,
        final_markdown, min_line_score,
    ))
    issues.extend(
        AuditIssue(clue.code, "vl_region", clue.region_index,
                   clue.bbox, related=clue.line_indices)
        for clue in find_table_column_clues(evidence, crop, vl_regions, excluded)
    )
    proposals = correct_table_columns(
        evidence, crop, vl_regions, raw_markdown, excluded,
    )
    issues.extend(
        AuditIssue(
            "table_cell_missing", "vl_region", attempt.region_index,
            vl_boxes[attempt.region_index], related=attempt.unmatched_line_indices,
        )
        for attempt in proposals.attempts
        if attempt.unmatched_line_indices
    )
    issues.extend(_replacement_issues(raw_markdown, vl_regions, vl_boxes))
    final_text = _normalize(final_markdown)
    for index, region in enumerate(vl_regions):
        if region.label not in _VL_TEXT_LABELS:
            continue
        text = _normalize(region.content)
        if len(text) >= 4 and text not in final_text:
            issues.append(AuditIssue("vl_block_missing_final", "vl_region", index,
                                     vl_boxes[index]))

    if not raw_markdown.strip():
        content_regions = any(
            item.label in _CONTENT_LABELS
            and (item.score is None or item.score >= min_layout_score)
            and not _in_excluded_area(item.bbox, excluded)
            and _coverage(item.bbox, [crop]) >= 0.50
            for item in [*evidence.layout, *evidence.guard_layout]
        )
        content_lines = any(
            line.score >= min_line_score and bool(_normalize(line.text))
            and not _in_excluded_area(line.bbox, excluded)
            and _coverage(line.bbox, [crop]) >= 0.50
            for line in evidence.lines
        )
        has_pp_content = content_regions or content_lines or any(
            issue.code.startswith(("figure_", "text_", "crop_")) for issue in issues
        )
        code = (
            "vl_empty_with_pp_content" if has_pp_content
            else "vl_empty_without_pp_content"
        )
        issues.append(AuditIssue(code, "page", 0))
    if OCRCleaner().has_suspected_degenerate_run(raw_markdown):
        issues.append(AuditIssue("vl_degenerate_loop", "page", 0))

    if raw_image_hashes is not None and final_image_hashes is not None:
        expected_images = sum(region.label in _FIGURE_LABELS for region in vl_regions)
        if len(raw_image_hashes) < expected_images:
            issues.append(AuditIssue("vl_image_without_reference", "vl_page", 0))
        for index, digest in enumerate(raw_image_hashes):
            if digest not in final_image_hashes:
                issues.append(AuditIssue("vl_image_missing_final", "vl_image", index))
    return issues
