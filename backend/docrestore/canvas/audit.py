#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""离线核对本轮画布 PP 证据、VL 逐页输出和成稿，生成私有复核报告。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
from bisect import bisect_right
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal, TypedDict, cast
from urllib.parse import quote

import cv2
import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError

from docrestore.models import LayoutRegion
from docrestore.source_formats import PHOTO_SUFFIXES, is_page_filename
from docrestore.ocr.base import OCREngine
from docrestore.ocr.engine_manager import EngineManager
from docrestore.output.geometry_reference import load_geometry_reference
from docrestore.output.markdown_refs import (
    exact_table_span,
    iter_page_markers,
    rendered_images,
    rendered_tables,
)
from docrestore.output.renderer import strip_page_markers
from docrestore.pipeline.config import OCRConfig
from docrestore.privacy.markup import markdown_blocks, mask_source_ranges
from docrestore.processing.ppvl_audit import AuditIssue, audit_page
from docrestore.processing.ppvl_correction import correct_table_columns
from docrestore.processing.ppvl_evidence import PageEvidence
from docrestore.processing.ppvl_review import (
    Resolution,
    ReviewPage,
    group_review_issues,
    resolve_document_issues,
)
from docrestore.processing.preocr_experiment import Box

from docrestore.canvas.private_cli import private_ocr_command

_SUFFIXES = PHOTO_SUFFIXES | {".webp"}
_HASH = r"^[0-9a-f]{64}$"
_RETRY_PRIORITY = {
    "vl_empty_with_pp_content": 0,
    "vl_empty_without_pp_content": 0,
    "figure_missing_in_vl": 1,
    "figure_inside_table": 1,
    "crop_clips_layout": 2,
    "crop_clips_line": 2,
    "crop_excludes_layout": 2,
    "crop_excludes_line": 2,
    "vl_degenerate_loop": 3,
}
_ISSUE_TEXT = {
    "crop_clips_layout": "裁框可能截断版面区域",
    "crop_clips_line": "裁框可能截断文字行",
    "crop_excludes_layout": "前置版面区域位于裁框外，需核对是否为正文",
    "crop_excludes_line": "前置文字位于裁框外，需核对是否为正文",
    "figure_inside_table": "前置图片位于 VL 表格区域，需核对图片是否保留",
    "figure_missing_in_vl": "前置图片没有匹配的 VL 图片区域",
    "text_disagreement": "同一位置的文字识别不一致",
    "text_missing_in_vl": "前置文字没有匹配的 VL 文字区域",
    "text_visible_in_figure": "文字位于已保留图片内，未核实能否文本检索（提示）",
    "table_column_disagreement": "PP 文字位置与 VL 表格列位不一致，需核对行列关系",
    "table_cell_missing": "PP 在表格列中识别到 VL 单元格缺少的文件名，需核对",
    "table_column_check_unavailable": "表格超出列位检查资源上限，需单独核对",
    "matched_text_missing_final": "两次识别匹配的文字未在本页成稿找到，可能跨页归并",
    "vl_block_missing_final": (
        "VL 正文块未在本页成稿完整匹配，可能是跨页归并、去重或清洗"
    ),
    "vl_empty_with_pp_content": "前置检测到内容但 VL 原始结果为空",
    "vl_empty_without_pp_content": "PP 与 VL 都没有可用内容，无法确认是否为空白页",
    "vl_replacement_character": "VL 输出包含无法还原的替代字符，需核对原图",
    "vl_degenerate_loop": "VL 原始结果存在超长精确循环",
    "vl_image_without_reference": "VL 图片区域没有匹配的原始图片引用",
    "vl_image_missing_final": "VL 原始图片未在本页成稿引用中找到相同内容",
}
_STATUS_TEXT = {
    "review_required": "待复核",
    "no_detected_issue": "未发现已定义的异常",
    "auto_resolved": "已自动消解已定义的复核线索",
    "failed": "证据错误",
    "not_requested": "未启用",
    "not_selected": "超过本次重试上限",
    "not_needed": "未触发重试",
    "completed_review_required": "已重试，仍须复核",
}


class _CanvasSignals(BaseModel):
    model_config = ConfigDict(extra="ignore")
    navigation_boxes: list[Box] = Field(default_factory=list)
    outline_boxes: list[Box] = Field(default_factory=list)
    toolbar_boxes: list[Box] = Field(default_factory=list)


class _CanvasPage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source: str
    source_sha256: str = Field(pattern=_HASH)
    candidate: str
    candidate_sha256: str = Field(pattern=_HASH)
    canvas_size: tuple[PositiveInt, PositiveInt]
    preprocess_image: str
    preprocess_image_sha256: str = Field(pattern=_HASH)
    layout_evidence: str
    layout_evidence_sha256: str = Field(pattern=_HASH)
    content_box: Box | None
    content_box_space: Literal["canvas"]
    evidence: _CanvasSignals


class _CanvasManifest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["canvas-structure"]
    pages: list[_CanvasPage]


class _VLRegion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bbox: Box
    label: str
    text: str
    crop_filtered: bool = False


class _VLCoordinates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[6]
    coordinate_space: Literal["input"]
    image_size: tuple[PositiveInt, PositiveInt]
    input_sha256: str = Field(pattern=_HASH)
    result_sha256: str = Field(pattern=_HASH)
    crop_sha256: dict[str, str] = Field(default_factory=dict)
    fingerprint: str
    coordinates: list[_VLRegion]


class _CorrectionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region_index: int = Field(ge=0)
    line_indices: tuple[int, ...]
    status: Literal["corrected", "review"]
    reason: str
    before: str
    after: str
    row: int
    unmatched_line_indices: tuple[int, ...]
    before_sha256: str = Field(pattern=_HASH)
    after_sha256: str = Field(pattern=_HASH)


class _CorrectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    page: str
    raw_sha256: str = Field(pattern=_HASH)
    pp_evidence_sha256: str = Field(pattern=_HASH)
    vl_input_sha256: str = Field(pattern=_HASH)
    attempts: list[_CorrectionItem]


class _ReportRow(TypedDict, total=False):
    page: str
    status: str
    error_type: str
    canvas_sha256: str
    source_sha256: str
    pp_evidence_sha256: str
    vl_input_sha256: str
    vl_result_sha256: str
    vl_runtime_fingerprint: str
    crop_box: Box | None
    missing_layout_scores: int
    issue_counts: dict[str, int]
    original_issue_counts: dict[str, int]
    resolved_issue_counts: dict[str, int]
    issues: list[dict[str, object]]
    review_groups: list[dict[str, object]]
    figure_candidates: list[dict[str, object]]
    retry: dict[str, object]
    references: dict[str, str]
    corrections: list[dict[str, object]]


@dataclass
class _AuditedPage:
    name: str
    canvas: Path
    canvas_sha256: str
    source_sha256: str
    pp_evidence_sha256: str
    vl_input_sha256: str
    vl_result_sha256: str
    vl_runtime_fingerprint: str
    evidence: PageEvidence
    canvas_size: tuple[int, int]
    excluded: list[Box]
    issues: list[AuditIssue]
    missing_scores: int
    crop_box: Box | None
    regions: list[LayoutRegion] = field(default_factory=list)
    raw_text: str = ""
    final_text: str = ""
    raw_image_hashes: list[str] = field(default_factory=list)
    final_image_hashes: list[str] = field(default_factory=list)
    resolved: dict[int, Resolution] = field(default_factory=dict)
    final_markup: str | None = None
    final_tables: list[str] | None = None

    def review_page(self) -> ReviewPage:
        """构造纯核验层输入；调用方此前已验证相关来源。"""
        visible = self.final_text if self.final_markup is None else self.final_markup
        return ReviewPage(
            self.name,
            self.evidence,
            self.regions,
            self.crop_box,
            self.raw_text,
            visible,
            self.raw_image_hashes,
            self.final_image_hashes,
            self.issues,
        )


def _sha(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _inside(root: Path, relative: str) -> Path:
    """不信任清单和 Markdown 路径；只允许读取指定根内的普通文件。"""
    part = PurePosixPath(relative)
    if not relative or "\\" in relative or part.is_absolute() or ".." in part.parts:
        raise ValueError("相对路径非法")
    path = (root / part).resolve(strict=True)
    if not path.is_relative_to(root.resolve(strict=True)) or not path.is_file():
        raise ValueError("引用越出证据目录或不是文件")
    return path


def _image(path: Path) -> NDArray[np.uint8]:
    image = cv2.imdecode(
        np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR
    )
    if image is None:
        raise ValueError("证据图片无法解码")
    return cast(NDArray[np.uint8], image)


def _image_hashes(root: Path, markdown: str) -> list[str]:
    return [_sha(_inside(root, ref)) for _, ref in rendered_images(markdown)]


def _snapshot(source: Path, root: Path, name: str) -> Path:
    """固定核验实际读取的 Markdown 字节及其展示图片，保留相对路径。"""
    original = _inside(source, name)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    snapshot = root / name
    shutil.copyfile(original, snapshot)
    for ref in {
        ref for _, ref in rendered_images(snapshot.read_text(encoding="utf-8"))
    }:
        image = _inside(source, ref)
        target = root / ref
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(image, target)
    return snapshot


def _page_references(
    name: str,
    page: _CanvasPage,
    source: Path,
    pp_dir: Path,
    snapshots: Path,
    output: Path,
) -> dict[str, str]:
    """提供可跳转的只读证据路径；文件移动后相对链接可能需要重建。"""
    paths = {
        "原图": _inside(source, name),
        "画布": _inside(pp_dir, page.preprocess_image),
        "送识裁图": _inside(pp_dir, page.candidate),
        "PP 版面证据": _inside(pp_dir, page.layout_evidence),
        "VL 原文": _inside(snapshots, f"{Path(page.candidate).stem}_OCR/result.mmd"),
        "完整成稿": _inside(snapshots, "final/document.md"),
    }
    return {label: os.path.relpath(path, output) for label, path in paths.items()}


def _page_spans(anchored: str, names: list[str]) -> dict[str, tuple[int, int]]:
    """按已验证的页锚分割成稿，避免别页重复内容掩盖本页缺失。"""
    markers = list(iter_page_markers(anchored, set(names)))
    if [marker.group(1) for marker in markers] != names:
        raise ValueError("最终页锚与来源页不一致")
    return {
        name: (
            marker.end(),
            markers[index + 1].start() if index + 1 < len(markers) else len(anchored),
        )
        for index, (name, marker) in enumerate(zip(names, markers, strict=True))
    }


def _page_contents(anchored: str, names: list[str]) -> dict[str, str]:
    return {
        name: anchored[start:end]
        for name, (start, end) in _page_spans(anchored, names).items()
    }


def _verify_canvas(
    page: _CanvasPage, pp_dir: Path, original: Path
) -> tuple[Path, PageEvidence]:
    if _sha(original) != page.source_sha256:
        raise ValueError("来源图片哈希不一致")
    canvas = _inside(pp_dir, page.preprocess_image)
    candidate = _inside(pp_dir, page.candidate)
    evidence_path = _inside(pp_dir, page.layout_evidence)
    if (
        _sha(canvas) != page.preprocess_image_sha256
        or _sha(candidate) != page.candidate_sha256
        or _sha(evidence_path) != page.layout_evidence_sha256
    ):
        raise ValueError("画布、候选图或版面证据哈希不一致")
    evidence = PageEvidence.model_validate_json(evidence_path.read_bytes())
    if evidence.input_sha256 != page.preprocess_image_sha256:
        raise ValueError("PP 版面与画布底图不一致")
    image = _image(canvas)
    if (image.shape[1], image.shape[0]) != page.canvas_size:
        raise ValueError("画布尺寸与清单不一致")
    crop = page.content_box or (0, 0, *page.canvas_size)
    x0, y0, x1, y1 = crop
    if not (
        0 <= x0 < x1 <= page.canvas_size[0] and 0 <= y0 < y1 <= page.canvas_size[1]
    ):
        raise ValueError("正文框不属于画布")
    if not np.array_equal(_image(candidate), image[y0:y1, x0:x1]):
        raise ValueError("候选图像素与画布裁框不一致")
    return canvas, evidence


def _audit_one(
    page: _CanvasPage,
    source_dir: Path,
    pp_dir: Path,
    vl_dir: Path,
    final_text: str,
    final_hashes: list[str],
    snapshots: Path,
) -> _AuditedPage:
    name = Path(page.source).name
    if not is_page_filename(name):
        raise ValueError("来源文件名非法")
    original = _inside(source_dir, name)
    canvas, evidence = _verify_canvas(page, pp_dir, original)
    lookup = load_geometry_reference(vl_dir, name, original_image_path=original)
    reference = lookup.reference
    if (
        not lookup.authoritative
        or reference is None
        or reference.coordinate_space != "input"
    ):
        raise ValueError("VL 几何证据不可用或不属于 OCR 输入")
    image_path = lookup.image_path or original
    if reference.geometry_sha256 != page.candidate_sha256:
        # 保留原图且未裁剪时，JPEG 与无损 PNG 字节不同，必须逐像素相等。
        if (
            page.content_box is not None
            or reference.geometry_sha256 != page.source_sha256
            or not np.array_equal(_image(image_path), _image(canvas))
        ):
            raise ValueError("VL 底图与 PP 候选不一致")
    cache_name = f"{Path(page.candidate).stem}_OCR"
    coordinate_file = _inside(vl_dir, f"{cache_name}/coordinates.json")
    raw_file = _snapshot(coordinate_file.parent, snapshots / cache_name, "result.mmd")
    data = _VLCoordinates.model_validate_json(coordinate_file.read_bytes())
    if (
        data.input_sha256 != reference.geometry_sha256
        or data.result_sha256 != _sha(raw_file)
        or data.image_size != reference.image_size
    ):
        raise ValueError("VL 缓存与原文、输入或坐标底图不一致")
    raw_text = raw_file.read_text(encoding="utf-8")
    regions = [LayoutRegion(v.bbox, v.label, v.text) for v in data.coordinates]
    excluded = page.evidence.navigation_boxes + page.evidence.outline_boxes
    raw_hashes = _image_hashes(raw_file.parent, raw_text)
    issues = audit_page(
        evidence,
        page.canvas_size,
        page.content_box,
        data.image_size,
        regions,
        raw_text,
        final_text,
        excluded_boxes=excluded,
        raw_image_hashes=raw_hashes,
        final_image_hashes=set(final_hashes),
    )
    missing = sum(
        item.score is None for item in [*evidence.layout, *evidence.guard_layout]
    )
    return _AuditedPage(
        name,
        canvas,
        page.preprocess_image_sha256,
        page.source_sha256,
        page.layout_evidence_sha256,
        data.input_sha256,
        data.result_sha256,
        data.fingerprint,
        evidence,
        page.canvas_size,
        excluded,
        issues,
        missing,
        page.content_box,
        regions,
        raw_text,
        final_text,
        raw_hashes,
        final_hashes,
    )


def _verify_corrections(
    page: _AuditedPage,
    record_path: Path,
) -> tuple[list[dict[str, object]], dict[int, Resolution]]:
    """独立重算候选，只有成稿唯一保留的修改才能消解原线索。"""
    record = _CorrectionRecord.model_validate_json(record_path.read_bytes())
    if (
        record.page != page.name
        or record.raw_sha256 != page.vl_result_sha256
        or record.pp_evidence_sha256 != page.pp_evidence_sha256
        or record.vl_input_sha256 != page.vl_input_sha256
    ):
        raise ValueError("纠错记录与核验输入不一致")
    results: list[dict[str, object]] = []
    resolutions: dict[int, Resolution] = {}
    for item in record.attempts:
        before_sha = hashlib.sha256(item.before.encode()).hexdigest()
        after_sha = hashlib.sha256(item.after.encode()).hexdigest()
        if before_sha != item.before_sha256 or after_sha != item.after_sha256:
            raise ValueError("纠错内容哈希不一致")
        status: str = item.status
        if status == "corrected":
            if exact_table_span(page.raw_text, item.before) is None:
                raise ValueError("纠错原表无法唯一对应 VL 原文")
            crop = page.crop_box or (0, 0, *page.canvas_size)
            recomputed = correct_table_columns(
                page.evidence,
                crop,
                page.regions,
                item.before,
                page.excluded,
            )
            candidates = [
                attempt
                for attempt in recomputed.attempts
                if attempt.status == "corrected"
                and attempt.region_index == item.region_index
            ]
            if (
                len(candidates) != 1
                or candidates[0].after != item.after
                or candidates[0].row != item.row
                or candidates[0].line_indices != item.line_indices
                or candidates[0].unmatched_line_indices != item.unmatched_line_indices
            ):
                raise ValueError("纠错候选无法由原始证据重现")
            tables = (
                page.final_tables
                if page.final_tables is not None
                else [match[0] for match in rendered_tables(page.final_text)]
            )
            if tables.count(item.after) == 1:
                status = "retained_in_final"
                for index, issue in enumerate(page.issues):
                    if (
                        issue.source == "vl_region"
                        and issue.index == item.region_index
                        and issue.code
                        in {"table_column_disagreement", "vl_block_missing_final"}
                    ):
                        resolutions[index] = Resolution(
                            "exact_pp_table_correction",
                            page.name,
                            after_sha,
                        )
            else:
                status = "not_retained_in_final"
        results.append(
            {
                "region_index": item.region_index,
                "status": status,
                "reason": item.reason,
                "row": item.row,
                "line_indices": list(item.line_indices),
                "unmatched_line_indices": list(item.unmatched_line_indices),
                "before_sha256": before_sha,
                "after_sha256": after_sha,
            }
        )
    return results, resolutions


def _review_regions(page: _AuditedPage, output: Path) -> list[dict[str, object]]:
    """将每个待复核区域保存为局部图；页级线索仍链接画布。"""
    groups = group_review_issues(page.review_page(), set(page.resolved))
    image = _image(page.canvas)
    result: list[dict[str, object]] = []
    for index, group in enumerate(groups, 1):
        record: dict[str, object] = {
            "kind": group.kind,
            "members": list(group.members),
            "bbox": group.bbox,
        }
        if group.bbox is not None:
            x0, y0, x1, y1 = group.bbox
            pad_x, pad_y = 48, 32
            bounds = (
                max(0, x0 - pad_x),
                max(0, y0 - pad_y),
                min(page.canvas_size[0], x1 + pad_x),
                min(page.canvas_size[1], y1 + pad_y),
            )
            target = output / ".复核区域" / page.name / f"{index:03d}.png"
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not cv2.imwrite(
                str(target), image[bounds[1] : bounds[3], bounds[0] : bounds[2]]
            ):
                raise OSError("待复核区域写入失败")
            record.update(
                {
                    "image": str(target.relative_to(output)),
                    "image_box": bounds,
                    "image_sha256": _sha(target),
                }
            )
        result.append(record)
    return result


def _figure_candidates(page: _AuditedPage, output: Path) -> list[dict[str, object]]:
    """只保存分歧涉及的 PP 图像像素；不替换正文。"""
    result: list[dict[str, object]] = []
    image = _image(page.canvas)
    for issue in page.issues:
        visual_crop = False
        if issue.code in {"crop_clips_layout", "crop_excludes_layout"}:
            layout = (
                page.evidence.layout
                if issue.source == "pp_layout"
                else page.evidence.guard_layout
            )
            visual_crop = layout[issue.index].label in {
                "image",
                "chart",
                "table",
                "formula",
            }
        if (
            issue.code not in {"figure_missing_in_vl", "figure_inside_table"}
            and not visual_crop
        ):
            continue
        if issue.bbox is None:
            raise ValueError("待复核图缺少画布坐标")
        x0, y0, x1, y1 = issue.bbox
        target = output / "待复核图" / (f"{page.name}-{issue.source}-{issue.index}.png")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not cv2.imwrite(str(target), image[y0:y1, x0:x1]):
            raise OSError("待复核图写入失败")
        result.append(
            {
                "issue": issue.code,
                "bbox": issue.bbox,
                "score": issue.score,
                "path": str(target.relative_to(output)),
                "sha256": _sha(target),
            }
        )
    return result


def _retry_order(page: _AuditedPage) -> tuple[int, str]:
    priority = min(
        (
            _RETRY_PRIORITY.get(issue.code, 4)
            for i, issue in enumerate(page.issues)
            if issue.severity == "review" and i not in page.resolved
        ),
        default=5,
    )
    return priority, page.name


async def _retry_pages(
    pages: list[_AuditedPage],
    output: Path,
    config: OCRConfig,
) -> dict[str, dict[str, object]]:
    """每页最多重跑画布及一个图像区域；候选不自动覆盖首轮结果。"""
    manager = EngineManager(config, asyncio.Lock())
    results: dict[str, dict[str, object]] = {}
    try:
        engine = await manager.ensure()
        if manager.degraded_reason:
            raise RuntimeError("本地 VL 引擎发生降级")
        for page in pages:
            attempts: list[dict[str, object]] = []
            try:
                first, retry_issues = await _retry_one(
                    engine,
                    page,
                    page.canvas,
                    None,
                    output,
                    "整画布",
                )
                initial_codes = {
                    issue.code
                    for i, issue in enumerate(page.issues)
                    if issue.severity == "review" and i not in page.resolved
                }
                retry_codes = {
                    issue.code for issue in retry_issues if issue.severity == "review"
                }
                attempts.append(first)
                retry_figures = {
                    (issue.source, issue.index)
                    for issue in retry_issues
                    if issue.severity == "review"
                    and issue.code in {"figure_missing_in_vl", "figure_inside_table"}
                }
                figure = next(
                    (
                        issue
                        for i, issue in enumerate(page.issues)
                        if i not in page.resolved
                        and issue.code
                        in {"figure_missing_in_vl", "figure_inside_table"}
                        and (issue.source, issue.index) in retry_figures
                        and issue.bbox is not None
                    ),
                    None,
                )
                if figure is not None and figure.bbox is not None:
                    local_path, local_box = _make_retry_region(
                        page, figure.bbox, output
                    )
                    second, local_issues = await _retry_one(
                        engine,
                        page,
                        local_path,
                        local_box,
                        output,
                        "图像局部",
                    )
                    second["target_source"] = figure.source
                    second["target_index"] = figure.index
                    second["signals"] = sorted(
                        {
                            issue.code
                            for issue in local_issues
                            if issue.severity == "review"
                            and (
                                issue.code
                                in {
                                    "vl_empty_with_pp_content",
                                    "vl_empty_without_pp_content",
                                    "vl_degenerate_loop",
                                    "vl_image_without_reference",
                                }
                                or (
                                    issue.source == figure.source
                                    and issue.index == figure.index
                                    and issue.code
                                    in {"figure_missing_in_vl", "figure_inside_table"}
                                )
                            )
                        }
                    )
                    attempts.append(second)
                results[page.name] = {
                    "status": "completed_review_required",
                    "attempts": len(attempts),
                    "results": attempts,
                    "signals_no_longer_seen": sorted(initial_codes - retry_codes),
                    "remaining_signals": sorted(retry_codes),
                }
            except Exception as exc:  # noqa: BLE001 — 每页失败必须留证并继续核对其他页。
                results[page.name] = {
                    "status": "failed",
                    "attempts": len(attempts) + 1,
                    "results": attempts,
                    "error_type": type(exc).__name__,
                }
    finally:
        await manager.shutdown()
    return results


def _make_retry_region(page: _AuditedPage, bbox: Box, output: Path) -> tuple[Path, Box]:
    """为局部重试保留带少量边距的画布像素及其坐标。"""
    x0, y0, x1, y1 = bbox
    pad_x = max(2, round((x1 - x0) * 0.04))
    pad_y = max(2, round((y1 - y0) * 0.04))
    box = (
        max(0, x0 - pad_x),
        max(0, y0 - pad_y),
        min(page.canvas_size[0], x1 + pad_x),
        min(page.canvas_size[1], y1 + pad_y),
    )
    if _sha(page.canvas) != page.canvas_sha256:
        raise ValueError("重试前画布哈希变化")
    image = _image(page.canvas)
    target = output / "重试输入" / f"{page.name}_region.png"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not cv2.imwrite(str(target), image[box[1] : box[3], box[0] : box[2]]):
        raise OSError("局部重试输入写入失败")
    return target, box


async def _retry_one(
    engine: OCREngine,
    page: _AuditedPage,
    image_path: Path,
    crop: Box | None,
    output: Path,
    kind: str,
) -> tuple[dict[str, object], list[AuditIssue]]:
    """执行一次重试并校验原始结果、几何及图片引用。"""
    expected_sha = page.canvas_sha256 if crop is None else _sha(image_path)
    if _sha(image_path) != expected_sha:
        raise ValueError("重试输入哈希变化")
    target = output / "重试结果" / page.name / kind
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    recognized = await engine.ocr(image_path, target)
    expected_size = (
        page.canvas_size if crop is None else (crop[2] - crop[0], crop[3] - crop[1])
    )
    if (
        recognized.coordinate_space != "input"
        or recognized.geometry_sha256 != expected_sha
        or recognized.image_size != expected_size
    ):
        raise ValueError("重试几何与输入不一致")
    ocr_dir = recognized.output_dir
    if ocr_dir is None or not (ocr_dir / "result.mmd").is_file():
        raise ValueError("重试未写入原始 OCR")
    raw_file = ocr_dir / "result.mmd"
    if raw_file.read_text(encoding="utf-8") != recognized.raw_text:
        raise ValueError("重试文件与返回原文不一致")
    hashes = _image_hashes(ocr_dir, recognized.raw_text)
    issues = audit_page(
        page.evidence,
        page.canvas_size,
        crop,
        recognized.image_size,
        recognized.layout_regions,
        recognized.raw_text,
        recognized.raw_text,
        excluded_boxes=page.excluded,
        raw_image_hashes=hashes,
        final_image_hashes=set(hashes),
    )
    return (
        {
            "kind": kind,
            "input_sha256": expected_sha,
            "canvas_box": crop,
            "result": str(raw_file.relative_to(output)),
            "result_sha256": _sha(raw_file),
        },
        issues,
    )


def _write_summary(  # noqa: C901 — 一次写完同轮逐页复核报告的可选栏目。
    output: Path,
    report: dict[str, object],
    rows: list[_ReportRow],
) -> None:
    (output / "核验报告.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    lines = [
        "# PP 与 VL 核验报告",
        "",
        "本报告记录差异和局部纠错，不证明识别正确。",
        "初始 OCR 原文未被覆盖；候选是否保留在最终成稿见逐页记录。",
        "文字不一致可能由任一模型误识造成，需对照原图；图片内文字不保证可检索。",
        "自动消解只说明完整材料逐字或逐字节在相邻页成稿保留，"
        "不证明重复次数、位置、顺序或事实正确。",
        "疑似代码行号仅归组，仍待核查；重试不会自动消解或覆盖成稿。",
        "",
    ]
    counts = report.get("summary")
    if isinstance(counts, dict):
        lines.extend(
            [
                f"初始待复核线索：{counts.get('initial_review_issues', 0)}；"
                f"自动消解：{counts.get('auto_resolved_issues', 0)}；"
                f"剩余：{counts.get('remaining_review_issues', 0)}；"
                f"待核查区域：{counts.get('review_groups', 0)}。",
                "",
            ]
        )
    if report.get("global_error"):
        lines.extend([f"证据错误：{report['global_error']}", ""])
    for row in rows:
        name = row["page"]
        status = row["status"]
        lines.extend([f"## {name}", "", f"状态：{_STATUS_TEXT.get(status, status)}"])
        if row.get("error_type"):
            lines.append(f"证据错误：{row['error_type']}")
        if row.get("references"):
            links = " · ".join(
                f"[{label}]({quote(path, safe='/')})"
                for label, path in row["references"].items()
            )
            lines.append(f"- {links}")
        if row.get("missing_layout_scores"):
            lines.append(f"- 历史 PP 版面框未保存分数：{row['missing_layout_scores']}")
        for code, count in row.get("resolved_issue_counts", {}).items():
            lines.append(f"- 已自动消解：{_ISSUE_TEXT.get(code, code)}：{count}")
        retained: Counter[tuple[str, str]] = Counter()
        for item in row.get("issues", []):
            resolution = item.get("resolution")
            if isinstance(resolution, dict):
                retained[
                    (str(resolution["retained_page"]), str(resolution["method"]))
                ] += 1
        for (other, method), count in retained.items():
            if method == "exact_pp_table_correction":
                lines.append(f"- 已核实本页局部纠错保留在成稿：{count} 条线索")
            else:
                material = (
                    "文字" if method == "exact_text_in_adjacent_final" else "图片"
                )
                lines.append(f"- 相邻页 {other} 中有相同{material}：{count} 条")
        for correction in row.get("corrections", []):
            correction_status = str(correction.get("status"))
            label = {
                "retained_in_final": "局部修正已保留在成稿",
                "not_retained_in_final": "候选未在成稿唯一保留，仍需核查",
                "review": "证据不足，未修改",
            }.get(correction_status, correction_status)
            missing = correction.get("unmatched_line_indices", [])
            count = len(missing) if isinstance(missing, list) else 0
            lines.append(f"- {label}；未补入的疑似文件名 {count} 处")
        for code, count in row.get("issue_counts", {}).items():
            lines.append(f"- {_ISSUE_TEXT.get(code, code)}：{count}")
        for group in row.get("review_groups", []):
            kind = str(group["kind"])
            label = (
                "疑似代码行号，仍待核查"
                if kind == "possible_code_line_numbers"
                else _ISSUE_TEXT.get(kind, kind)
            )
            members = group["members"]
            count = len(members) if isinstance(members, list) else 0
            location = group.get("image")
            if isinstance(location, str):
                lines.append(f"  - [{label}]({quote(location, safe='/')})：{count} 条")
            else:
                lines.append(f"  - {label}（页级，查看画布）：{count} 条")
        for item in row.get("figure_candidates", []):
            lines.append(f"- [待复核图]({item['path']})，置信分 {item['score']}")
        retry = row.get("retry", {})
        if retry.get("status"):
            retry_status = str(retry["status"])
            lines.append(f"- 重试状态：{_STATUS_TEXT.get(retry_status, retry_status)}")
        retry_results = retry.get("results")
        if isinstance(retry_results, list):
            for item in retry_results:
                if isinstance(item, dict) and item.get("result"):
                    lines.append(
                        f"- [{item.get('kind', '本地重试')}]({item['result']})"
                        "；仍需复核"
                    )
        lines.append("")
    (output / "00_阅读报告.md").write_text("\n".join(lines), encoding="utf-8")


@private_ocr_command()
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path, help="完整文档的原图目录，只读")
    parser.add_argument("pp_dir", type=Path, help="canvas-structure 预处理目录，只读")
    parser.add_argument("vl_dir", type=Path, help="同一文档的 VL 任务输出目录，只读")
    parser.add_argument("output_dir", type=Path, help="新建私有核验目录")
    parser.add_argument("--include", action="append", default=[], metavar="NAME")
    parser.add_argument(
        "--pipeline-output",
        action="store_true",
        help="允许将核验放入 VL 任务的 .ppvl_runs 子目录",
    )
    parser.add_argument(
        "--retry", action="store_true", help="对异常页按优先级各重跑一次画布"
    )
    parser.add_argument(
        "--retry-limit", type=int, default=3, help="本次最多重试页数，默认 3"
    )
    parser.add_argument("--paddle-python", type=Path)
    parser.add_argument("--paddle-server-python", type=Path)
    parser.add_argument(
        "--model-root", type=Path, default=Path.home() / ".paddlex/official_models"
    )
    parser.add_argument("--gpu-id", default="0")
    parser.add_argument("--server-port", type=int, default=18279)
    args = parser.parse_args()
    if args.retry_limit < 1:
        parser.error("--retry-limit 必须为正数")
    if args.retry and (args.paddle_python is None or args.paddle_server_python is None):
        parser.error("--retry 需要本地 --paddle-python 和 --paddle-server-python")
    source = args.source_dir.resolve(strict=True)
    pp_dir = args.pp_dir.resolve(strict=True)
    vl_dir = args.vl_dir.resolve(strict=True)
    output = args.output_dir.resolve()
    inside_vl = output.is_relative_to(vl_dir)
    allowed_inside_vl = (
        args.pipeline_output
        and output.is_relative_to(vl_dir / ".ppvl_runs")
        and output.name == "review"
    )
    if (
        output.is_relative_to(source)
        or output.is_relative_to(pp_dir)
        or (inside_vl and not allowed_inside_vl)
    ):
        parser.error("输出不能位于来源或已有结果目录内")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        _execute(args, source, pp_dir, vl_dir, output)
    except Exception as exc:  # noqa: BLE001 — 全局证据失败须落盘，不伪装成空结果。
        _write_summary(
            output,
            {
                "version": 2,
                "status": "failed",
                "global_error": type(exc).__name__,
                "pages": [],
            },
            [],
        )
        print(f"核验证据错误：{type(exc).__name__}")  # noqa: T201 — 独立核验命令。
        raise SystemExit(1) from exc


@private_ocr_command()
def _execute(  # noqa: C901 — 逐页证据验证、跨页消解和最终发布保持有序。
    args: argparse.Namespace,
    source: Path,
    pp_dir: Path,
    vl_dir: Path,
    output: Path,
) -> None:
    """校验证据并产出单篇文档的独立核验记录。"""
    manifest = _CanvasManifest.model_validate_json(
        (pp_dir / "manifest.json").read_bytes()
    )
    indexed = {Path(page.source).name: page for page in manifest.pages}
    if len(indexed) != len(manifest.pages):
        raise ValueError("PP 清单的来源文件名重复")
    originals = sorted(
        p for p in source.iterdir() if p.is_file() and p.suffix.lower() in _SUFFIXES
    )
    selected_names = set(getattr(args, "include", []))
    if selected_names:
        if len(selected_names) != len(args.include) or any(
            Path(name).name != name or name in {".", ".."} for name in selected_names
        ):
            raise ValueError("所选输入文件名无效或重复")
        originals = [p for p in originals if p.name in selected_names]
        if {p.name for p in originals} != selected_names:
            raise ValueError("所选输入图片不存在")
    if not originals:
        raise ValueError("原图为空")
    names = [p.name for p in originals]
    if any(name not in indexed for name in names):
        raise ValueError("PP 清单缺少来源页")
    if len({Path(indexed[name].candidate).stem.casefold() for name in names}) != len(
        names
    ):
        raise ValueError("不同来源页共用画布 OCR 缓存身份")
    anchored = (vl_dir / ".document.anchored.md").read_text(encoding="utf-8")
    snapshots = output / ".正文快照"
    final_snapshot = _snapshot(vl_dir, snapshots / "final", "document.md")
    final_text = final_snapshot.read_text(encoding="utf-8")
    spans = _page_spans(anchored, names)
    if strip_page_markers(anchored, set(names)) != final_text:
        raise ValueError("带页锚正文与最终成稿不一致")
    # 图片引用与代码上下文按整篇解析，避免页界落在跨页围栏或引用式链接中。
    markup = mask_source_ranges(anchored, markdown_blocks(anchored).literal_ranges)
    line_starts = [0, *(i + 1 for i, char in enumerate(anchored) if char == "\n")]
    body_starts = [spans[name][0] for name in names]
    tables: dict[str, list[str]] = {name: [] for name in names}
    for match in rendered_tables(anchored):
        index = bisect_right(body_starts, match.start()) - 1
        if index >= 0 and match.end() <= spans[names[index]][1]:
            tables[names[index]].append(match[0])
    image_hashes: dict[str, list[str]] = {name: [] for name in names}
    for row, ref in rendered_images(anchored):
        if row is None:
            raise ValueError("无法将插图引用定位到原文页")
        index = bisect_right(body_starts, line_starts[row]) - 1
        if index >= 0:
            image_hashes[names[index]].append(_sha(_inside(final_snapshot.parent, ref)))
    audited: list[_AuditedPage] = []
    errors: dict[str, str] = {}
    candidates: dict[str, list[dict[str, object]]] = {}
    for original in originals:
        try:
            start, end = spans[original.name]
            page = _audit_one(
                indexed[original.name],
                source,
                pp_dir,
                vl_dir,
                anchored[start:end],
                image_hashes[original.name],
                snapshots,
            )
            page.final_markup = markup[start:end]
            page.final_tables = tables[original.name]
            found = _figure_candidates(page, output)
            audited.append(page)
            candidates[page.name] = found
        except (OSError, ValueError, ValidationError) as exc:
            errors[original.name] = type(exc).__name__
    by_name = {page.name: page for page in audited}
    corrections: dict[str, list[dict[str, object]]] = {}
    correction_files: dict[str, Path] = {}
    correction_dir = (
        output.parent / "corrections"
        if getattr(args, "pipeline_output", False)
        else None
    )
    if correction_dir is not None and correction_dir.is_symlink():
        raise ValueError("纠错目录不得是符号链接")
    for page in audited:
        try:
            if correction_dir is not None:
                path = (
                    correction_dir / f"{Path(indexed[page.name].candidate).stem}.json"
                )
                if path.is_symlink():
                    raise ValueError("纠错记录不得是符号链接")
                if path.is_file():
                    corrections[page.name], local_resolutions = _verify_corrections(
                        page, path
                    )
                    page.resolved.update(local_resolutions)
                    correction_files[page.name] = path
        except (OSError, ValueError, ValidationError, cv2.error) as exc:
            errors[page.name] = type(exc).__name__
    # 成稿唯一性需要全篇可靠：任何一页证据不通过都不能成为别页的见证。
    cross_page = (
        {} if errors else resolve_document_issues([p.review_page() for p in audited])
    )
    groups: dict[str, list[dict[str, object]]] = {}
    for page in audited:
        if page.name not in errors:
            page.resolved.update(cross_page.get(page.name, {}))
            groups[page.name] = _review_regions(page, output)
    needing_review = sorted(
        (
            p
            for p in audited
            if p.name not in errors
            and any(
                issue.severity == "review" and i not in p.resolved
                for i, issue in enumerate(p.issues)
            )
        ),
        key=_retry_order,
    )
    selected = needing_review[: args.retry_limit] if args.retry else []
    retries: dict[str, dict[str, object]] = {}
    if selected:
        try:
            model_root = args.model_root.resolve(strict=True)
            config = OCRConfig(
                paddle_pipeline="vl",
                gpu_id=args.gpu_id,
                ocr_acceleration_profile="gpu_balanced",
                paddle_server_host="127.0.0.1",
                paddle_server_port=args.server_port,
                paddle_python=str(args.paddle_python),
                paddle_server_python=str(args.paddle_server_python),
                paddle_server_model_dir=str(model_root / "PaddleOCR-VL-1.6"),
                paddle_vl_layout_model_dir=str(model_root / "PP-DocLayoutV3"),
            )
            retries = asyncio.run(_retry_pages(selected, output, config))
        except Exception as exc:  # noqa: BLE001 — 初始化失败不能掩盖首轮核验结果。
            retries = {
                page.name: {
                    "status": "failed",
                    "attempts": 0,
                    "error_type": type(exc).__name__,
                }
                for page in selected
            }
    rows: list[_ReportRow] = []
    for name in names:
        if name in errors:
            rows.append({"page": name, "status": "failed", "error_type": errors[name]})
            continue
        page = by_name[name]
        review = [
            issue
            for i, issue in enumerate(page.issues)
            if issue.severity == "review" and i not in page.resolved
        ]
        pending = "not_requested" if not args.retry else "not_selected"
        retry = retries.get(name, {"status": pending if review else "not_needed"})
        retry_failed = retry.get("status") == "failed"
        references = _page_references(
            name, indexed[name], source, pp_dir, snapshots, output
        )
        if name in correction_files:
            references["纠错记录"] = os.path.relpath(correction_files[name], output)
        rows.append(
            {
                "page": name,
                "status": "failed"
                if retry_failed
                else (
                    "review_required"
                    if review
                    else "auto_resolved"
                    if page.resolved
                    else "no_detected_issue"
                ),
                "canvas_sha256": page.canvas_sha256,
                "crop_box": page.crop_box,
                "source_sha256": page.source_sha256,
                "pp_evidence_sha256": page.pp_evidence_sha256,
                "vl_input_sha256": page.vl_input_sha256,
                "vl_result_sha256": page.vl_result_sha256,
                "vl_runtime_fingerprint": page.vl_runtime_fingerprint,
                "missing_layout_scores": page.missing_scores,
                "references": references,
                "original_issue_counts": dict(
                    Counter(
                        issue.code
                        for issue in page.issues
                        if issue.severity == "review"
                    )
                ),
                "resolved_issue_counts": dict(
                    Counter(page.issues[i].code for i in page.resolved)
                ),
                "issue_counts": dict(
                    Counter(
                        issue.code
                        for i, issue in enumerate(page.issues)
                        if i not in page.resolved
                    )
                ),
                "issues": [
                    {
                        **asdict(issue),
                        "state": (
                            "auto_resolved"
                            if i in page.resolved
                            else "review"
                            if issue.severity == "review"
                            else "info"
                        ),
                        "resolution": asdict(page.resolved[i])
                        if i in page.resolved
                        else None,
                    }
                    for i, issue in enumerate(page.issues)
                ],
                "review_groups": groups[name],
                "figure_candidates": candidates[name],
                "corrections": corrections.get(name, []),
                "retry": retry,
            }
        )
    retry_failures = sum(row.get("status") == "failed" for row in retries.values())
    status = (
        "failed"
        if errors or retry_failures
        else ("review_required" if needing_review else "no_detected_issue")
    )
    initial_count = sum(
        sum(row.get("original_issue_counts", {}).values()) for row in rows
    )
    resolved_count = sum(
        sum(row.get("resolved_issue_counts", {}).values()) for row in rows
    )
    report: dict[str, object] = {
        "version": 2,
        "status": status,
        "pages": rows,
        "summary": {
            "initial_review_issues": initial_count,
            "auto_resolved_issues": resolved_count,
            "remaining_review_issues": initial_count - resolved_count,
            "review_groups": sum(len(row.get("review_groups", [])) for row in rows),
            "retained_corrections": sum(
                item.get("status") == "retained_in_final"
                for row in rows
                for item in row.get("corrections", [])
            ),
            "unretained_corrections": sum(
                item.get("status") == "not_retained_in_final"
                for row in rows
                for item in row.get("corrections", [])
            ),
        },
        "final_sha256": _sha(final_snapshot),
        "pp_manifest_sha256": _sha(pp_dir / "manifest.json"),
        "retry_policy": {
            "enabled": args.retry,
            "limit": args.retry_limit,
            "max_attempts_per_page": 2,
            "replaces_original": False,
        },
        "thresholds": {
            "pp_layout_score": 0.45,
            "pp_line_score": 0.90,
            "crop_coverage": 0.98,
            "figure_coverage": 0.80,
            "line_region_overlap": 0.05,
        },
    }
    _write_summary(output, report, rows)
    print(  # noqa: T201 — 独立核验命令的无正文摘要。
        f"核验完成：{len(rows)} 页，自动消解 {resolved_count} 条，"
        f"待复核 {len(needing_review)} 页，"
        f"证据错误 {len(errors)} 页，重试失败 {retry_failures} 页"
    )
    if errors or retry_failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
