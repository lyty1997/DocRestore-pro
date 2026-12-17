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

"""Pipeline 核心编排器

OCR → 清洗 → 去重合并 → LLM 精修 → 缺口补充 → 输出。
支持单目录（LLM 文档聚类）和多子目录（物理分目录）两种输入结构。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import html
import json
import logging
import re
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import (
    AsyncIterator, Callable, Collection, Mapping, Sequence,
)
from dataclasses import dataclass, field, replace
from difflib import Match, SequenceMatcher
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import unquote

if TYPE_CHECKING:
    from docrestore.pipeline.canvas_ocr import CanvasRun
    from docrestore.pipeline.render import PdfRenderResult, PptxIngestResult
    from docrestore.processing.code_context import CodeContextProvider
    from docrestore.processing.code_diagnostics import CodeDiagnostic
    from docrestore.processing.code_file_grouping import SourceFile
    from docrestore.processing.ide_meta_extract import IDEMeta

import aiofiles

from docrestore.llm.base import BaseLLMRefiner, LLMRefiner
from docrestore.llm.cache import LLMCache
from docrestore.llm.cloud import CloudLLMRefiner
from docrestore.llm.egress_gate import (
    CloudEgressBlockedError,
    CloudEgressPolicy,
    current_egress_policy,
    egress_checked_texts,
    egress_scope,
    register_checked_code_source,
    update_egress_policy,
)
from docrestore.pipeline.quality_report import (
    QualityIssue,
    QualityReport,
    detect_cleaner_quality,
    detect_code_mode_quality,
    detect_final_refine_quality,
    detect_llm_segment_quality,
    find_duplicate_h2_titles,
    find_ui_noise,
    validate_private_output_tree,
)
from docrestore.processing.heading_dedup import (
    dedup_h2_sections,
    rendered_heading_counts,
)
from docrestore.processing.markdown_polish import (
    strip_code_block_line_numbers,
    strip_residual_ui_noise,
)
from docrestore.processing.record_preservation import (
    preserves_page_positions,
    preserves_plain_records,
    preserves_prose_paragraphs,
    preserves_tables_and_images,
    preserves_ui_examples,
)
from docrestore.processing.table_dedup import dedup_html_tables, table_signature_counts
from docrestore.llm.prompts import (
    extract_first_heading,
    parse_gaps,
)
from docrestore.processing.segmenter import StreamSegmentExtractor
from docrestore.processing.sidebar import SidebarFilter
from docrestore.models import (
    Gap,
    MergedDocument,
    PageOCR,
    PipelineResult,
    PipelineWarning,
    RefineContext,
    RefinedResult,
    TaskProgress,
)
from docrestore.ocr.base import OCREngine, OCRInputMismatch, private_ocr_write_scope
from docrestore.supervisor.base import ProcessTerminationError
from docrestore.ocr.engine_manager import EngineManager
from docrestore.output.geometry_reference import (
    GEOMETRY_REFERENCE_DIRNAME,
    LEGACY_GEOMETRY_DIRNAME,
    initialize_geometry_reference_directory,
    publish_geometry_reference,
    publish_unavailable_geometry_reference,
    remove_legacy_geometry_image,
)
from docrestore.output.markdown_refs import (
    iter_page_markers, markdown_lines, page_marker_candidates, page_marker_names,
    rendered_inline_text,
)
from docrestore.output.original import ORIGINAL_FILENAME, bind_original
from docrestore.output.renderer import PPTX_IMAGES_FILENAME, PageReferences, Renderer
from docrestore.output.doc_meta_sidecar import (
    DOC_META_FILENAME, with_entity_check_notice,
)
from docrestore.pipeline.config import (
    CodeRestoreConfig,
    ContentCropConfig,
    LLMConfig,
    OCRConfig,
    PdfRenderConfig,
    PIIConfig,
    PipelineConfig,
    PowerPointRestoreConfig,
)
from docrestore.pipeline.profiler import (
    MemoryProfiler,
    NullProfiler,
    Profiler,
    create_profiler,
    current_profiler,
    reset_current_profiler,
    set_current_profiler,
)
from docrestore.pipeline.rate_controller import RateController
from docrestore.pipeline.page_cache import (
    ocr_batches,
    page_asset_keys,
    page_cache_roots,
)
from docrestore.pipeline.private_canvas import (
    document_work_directory,
    project_private_layout,
    publish_private_document,
    validate_private_code_leaf,
    validate_private_photo_leaf,
)
from docrestore.utils.async_lifecycle import (
    finish_before_cancel as _finish_before_cancel,
)
from docrestore.privacy.aliases import (
    CodeRequestAliases, RedactedText, alias_scope, display_aliases,
)
from docrestore.privacy.document import DocumentRedaction
from docrestore.privacy.guard import PIIGuard
from docrestore.privacy.layout_review import (
    LayoutReviewCancelledError,
    LayoutReviewError,
    LayoutReviewProtectedError,
    LayoutReviewResourceError,
    LayoutReviewSession,
    ReviewItem,
    active_layout_review,
    candidate_id,
    source_digest,
)
from docrestore.privacy.markup import (
    MarkdownPageContext,
    STRUCTURE_SPAN_RE,
    mask_source_ranges,
    markdown_blocks,
    multiline_content_ranges,
)
from docrestore.privacy.ner import EntityOccurrence
from docrestore.privacy.patterns import RedactionSpan, apply_redaction_spans
from docrestore.privacy.redactor import EntityLexicon
from docrestore.processing.cleaner import OCRCleaner
from docrestore.source_formats import PHOTO_SUFFIXES as _IMAGE_EXTS
from docrestore.source_formats import preview_key
from docrestore.source_formats import scan_images as scan_images
from docrestore.processing.dedup import (
    AdjacentSourceReview,
    IncrementalMerger,
    PageDeduplicator,
    retain_field_context,
    rewrite_image_refs_to_ocr_dir,
)


#: 流式 Pipeline 延迟 PII 实体检测的页面阈值（见 streaming-pipeline §6）。
_PII_DETECT_THRESHOLD = 5


class _RepeatReviewRequired(RuntimeError):
    """重识别出现未确认的长重复，不能送入补缺模型。"""


async def _warn_unfilled_gap(
    quality: QualityReport | None, page: str, code: str, message: str,
) -> None:
    """公共日志只记静态原因，页标按质量报告的隐私规则处理。"""
    logger.warning("%s", message)
    if quality is not None:
        await quality.add(QualityIssue(
            stage="llm_gap_fill", code=code, severity="warn",
            page=page, message=message,
        ))


def _private_llm_cache_path(output_dir: Path, pii_cfg: PIIConfig) -> Path:
    """按脱敏策略隔离可续跑缓存；不复用旧版未检查的命名空间。"""
    values = pii_cfg.model_dump(mode="json")
    values["reviewed_local_entities"] = sorted(pii_cfg.reviewed_local_entities)
    fingerprint = hashlib.sha256(json.dumps(
        values, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    return output_dir / ".llm_cache_private_v2" / fingerprint

# 进度回调类型
class ReportFn(Protocol):
    """进度上报回调。

    - `message` 是服务端拼出的人类可读中文（CLI / 日志 / 老客户端 fallback）
    - `message_key` + `message_params` 是 i18n 入口，前端按当前语言渲染，
      服务端不写死任何语言
    """

    def __call__(
        self,
        stage: str,
        current: int,
        total: int,
        message: str = "",
        *,
        message_key: str = "",
        message_params: dict[str, str] | None = None,
    ) -> None:
        ...

# page marker 正则


_JOIN_SPACE = " \t\r\n"


def _ppt_extended_text_count(page: PageOCR, ratio: float) -> int:
    """估计透视矫正顶部上抬区域中的文字，供来源复核。"""
    width, height = page.image_size
    if (ratio <= 0 or width <= 0 or height <= 0
            or page.coordinate_space != "input" or page.geometry_sha256 is None
            or page.geometry_image_path != page.ocr_input_path):
        return 0
    boundary = height * ratio / (1 + ratio)
    return sum(
        bool(region.content.strip())
        and 0 <= region.bbox[0] < region.bbox[2] <= width
        and 0 <= region.bbox[1] < region.bbox[3] <= boundary
        for region in page.layout_regions
    )


async def _report_unmerged_exact_overlap(
    page: PageOCR, quality: QualityReport | None,
) -> None:
    """在实际归并完成后报告仍被保留的精确来源候选。"""
    candidate, page.source_exact_overlap_review = page.source_exact_overlap_review, None
    if quality is not None and candidate is not None and not page.source_overlap_before:
        await quality.add(QualityIssue(
            stage="merger", code="merger.overlap_review", severity="warn",
            page=page.image_path.name,
            message="相邻来源存在未确认重叠，已保留并待核对",
            metadata=candidate,
        ))


async def _write_incomplete_code_notice(path: Path) -> str:
    """保留源码块，并在独立 Markdown 的首段标记交付边界。"""
    async with aiofiles.open(path, encoding="utf-8") as file:
        markdown = await file.read()
    markdown = with_entity_check_notice(markdown, incomplete=True).replace(
        "\n\n", "\n\n实体检查未完成，暂不交付独立源码文件；"
        "已做部分遮盖的代码保留在下方。\n\n", 1,
    )
    async with aiofiles.open(path, "w", encoding="utf-8") as file:
        await file.write(markdown)
    return markdown


class _DocumentPageBuffer:
    """保留一张清洗页到下一页到达，先确定真实重拍范围，再发布不可回退的文本。"""

    def __init__(
        self, guard: PIIGuard, dedup: PageDeduplicator, references: PageReferences,
        *, defer_until_complete: bool = False, block_incomplete: bool = True,
    ) -> None:
        self.guard = guard
        self.dedup = dedup
        self.references = references
        self.context = MarkdownPageContext()
        self.pending: PageOCR | None = None
        self.field_context: list[str] = []
        self.deferred_pages: list[PageOCR] | None = [] if defer_until_complete else None
        self.block_incomplete = block_incomplete

    def advance(self, page: PageOCR | None) -> PageOCR | None:
        if self.deferred_pages is not None:
            if page is not None:
                self.deferred_pages.append(page)
            return None
        return self._advance_checked(page)

    def _advance_checked(self, page: PageOCR | None) -> PageOCR | None:
        ready = self.pending
        self.pending = page
        if ready is None:
            return None
        overlap = 0
        if page is not None:
            if page.source_join is None:
                overlap = self.dedup.source_overlap(
                    ready, page, context_before=self.field_context,
                )
                page.source_join = "\n" if overlap else "\n\n"
                page.source_overlap_before = overlap
            else:
                overlap = page.source_overlap_before or 0
        window = self.context.window(ready.text, page.text if page else None, overlap)
        source, blocks, start, end = window
        self.field_context = retain_field_context(
            self.field_context, source[start:end],
            separate_next=page is not None and not overlap,
        )
        kept = end - start
        pending_edits: list[RedactionSpan] = []
        for edit in ready.pii_source_edits:
            if edit.end <= kept:
                pending_edits.append(replace(edit, start=edit.start + start,
                                             end=edit.end + start))
                continue
            if page is None or not overlap or edit.start < kept:
                raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
            lines = markdown_lines(page.text, keepends=True)
            overlap_end = len("".join(lines[:overlap]))
            value = ready.text[edit.start:edit.end]
            target = _unique_text_offset(page.text, value, 0, overlap_end)
            if target is None:
                raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
            inherited = replace(edit, start=target, end=target + len(value))
            page.pii_source_edits += (inherited,)
            page.pii_layout_pending_edits += (inherited,)
        if any(
            edit.kind in {"person_name", "org_name"}
            and left < edit.end and edit.start < right
            for edit in pending_edits for left, right in blocks.literal_ranges
        ):
            raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
        window_edits: list[RedactionSpan] = []
        redacted, incomplete = self.guard.redact_page_range(
            source, blocks, start, end, extra_spans=tuple(pending_edits),
            applied_spans=window_edits,
        )
        _add_window_layout_edits(ready, window_edits, start, end)
        _project_pending_layout_edits(ready)
        ready.pii_layout_source_regions = ()
        ready.pii_layout_pending_edits = ()
        ready.cleaned_text = redacted
        ready.pii_source_edits = ()
        ready.pii_check_incomplete = ready.pii_check_incomplete or incomplete
        ready.pii_checked_sha256 = self.references.source_check_digest(ready.text)
        return ready

    def finish(self) -> list[PageOCR]:
        """PDF 保留页全部就绪后关联隐私证据，再按原页顺序检查和发布。"""
        pages = self.deferred_pages
        if pages is None:
            last = self.advance(None)
            return [last] if last is not None else []
        self.deferred_pages = None
        _link_preserved_page_evidence(pages, self.dedup)
        ready = [checked for page in pages
                 if (checked := self.advance(page)) is not None]
        last = self.advance(None)
        if last is not None:
            ready.append(last)
        mapping_incomplete = any(page.pii_layout_mapping_incomplete for page in ready)
        if mapping_incomplete or (
            self.block_incomplete and any(page.pii_check_incomplete for page in ready)
        ):
            for page in ready:
                page.pii_check_incomplete = True
                page.pii_layout_mapping_incomplete |= mapping_incomplete
        return ready


def _copy_preserved_overlap_edits(
    source: PageOCR, target: PageOCR, source_start: int, target_start: int,
    length: int,
) -> None:
    """沿逐字一致的边界复制实体及待复核候选，不合并来源页。"""
    for ambiguous, edits in (
        (False, source.pii_source_edits), (True, source.pii_layout_ambiguous_edits),
    ):
        for edit in edits:
            if edit.kind not in {"person_name", "org_name"}:
                continue
            if not (source_start <= edit.start < edit.end <= source_start + length):
                continue
            start = target_start + edit.start - source_start
            inherited = replace(edit, start=start, end=start + edit.end - edit.start)
            if ambiguous and inherited not in target.pii_layout_ambiguous_edits:
                target.pii_layout_ambiguous_edits += (inherited,)
            elif not ambiguous and inherited not in target.pii_source_edits:
                target.pii_source_edits += (inherited,)
                target.pii_layout_pending_edits += (inherited,)


def _link_preserved_page_evidence(
    pages: Sequence[PageOCR], dedup: PageDeduplicator,
) -> None:
    """自然页正文不去重；仅在可逐字定位的相邻重叠中双向关联实体。"""
    pairs = list(zip(pages, pages[1:], strict=False))
    for first, second in [*pairs, *reversed(pairs)]:
        overlap = dedup.source_overlap(first, second)
        if not overlap:
            continue
        left_lines = markdown_lines(first.text, keepends=True)
        right_lines = markdown_lines(second.text, keepends=True)
        left = "".join(left_lines[-overlap:]).removesuffix("\n").removesuffix("\r")
        right = "".join(right_lines[:overlap]).removesuffix("\n").removesuffix("\r")
        if left != right:
            continue
        first_start = len(first.text) - len("".join(left_lines[-overlap:]))
        _copy_preserved_overlap_edits(first, second, first_start, 0, len(left))
        _copy_preserved_overlap_edits(second, first, 0, first_start, len(left))
    for first, second in pairs:
        for source, target in ((first, second), (second, first)):
            for edit in (*source.pii_source_edits, *source.pii_layout_ambiguous_edits):
                if edit.kind not in {"person_name", "org_name"}:
                    continue
                value = source.text[edit.start:edit.end]
                if not value:
                    continue
                unlinked = any(
                    not any(span.start <= match.start()
                            and match.start() + len(value) <= span.end
                            for span in (*target.pii_source_edits,
                                         *target.pii_layout_ambiguous_edits))
                    for match in re.finditer(
                        r"(?=" + re.escape(value) + r")", target.text,
                    )
                )
                checked = DocumentRedaction(
                    target.text, "complete", applied_spans=target.pii_source_edits,
                )
                if unlinked or _has_unmapped_layout_variant(
                    target.text, value, checked,
                ):
                    target.pii_check_incomplete = True
                    target.pii_layout_mapping_incomplete = True
                    target.pii_layout_unavailable = True
                    target.layout_regions = []
                    target.pii_layout_source_regions = ()


def _add_window_layout_edits(
    page: PageOCR, edits: Sequence[RedactionSpan], start: int, end: int,
) -> None:
    """仅把窗口中新确认的页内编辑送去版面投影。"""
    for edit in edits:
        if edit.end <= start or edit.start >= end:
            continue
        if edit.start < start or edit.end > end:
            raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
        local = replace(edit, start=edit.start - start, end=edit.end - start)
        if local not in page.pii_source_edits:
            page.pii_source_edits += (local,)
            page.pii_layout_pending_edits += (local,)


def _source_join(text: str, cut: int) -> str:
    """记录切点两侧的分隔。最后一行的正文缩进随精修结果保留。"""
    left = right = cut
    while left > 0 and text[left - 1] in _JOIN_SPACE:
        left -= 1
    while right < len(text) and text[right] in _JOIN_SPACE:
        right += 1
    join = text[left:right]
    return join.rstrip(" \t") if "\n" in join or "\r" in join else join


def _missing_join(before: str, after: str, separator: str) -> str:
    """两段可以各自保留一部分分隔，补齐缺少的换行或词间空白。"""
    if not separator:
        return ""
    left = before[len(before.rstrip(_JOIN_SPACE)):]
    right = after[:len(after) - len(after.lstrip(_JOIN_SPACE))]
    if separator in left + right:
        return ""
    breaks = re.findall(r"[^\r\n]*(?:\r\n|[\r\n])", separator)
    if breaks:
        left_count = len(re.findall(r"\r\n|[\r\n]", left))
        right_count = len(re.findall(r"\r\n|[\r\n]", right))
        return "".join(breaks[left_count:max(0, len(breaks) - right_count)])
    return separator[len(left):max(0, len(separator) - len(right))]


_PAGE_DROP_COMMENT_RE = re.compile(
    r"<!--\s*本页内容与上一页[^>]*(?:重复|已去除)[^>]*-->",
)

logger = logging.getLogger(__name__)


def _document_page_ranges(
    markdown: str, page_names: Collection[str] = (),
) -> dict[str, tuple[int, int] | None]:
    """返回成稿中各唯一页锚点的正文范围；重名锚点没有可用的定位范围。"""
    ranges: dict[str, tuple[int, int] | None] = {}
    end = len(markdown)
    for marker in reversed(list(iter_page_markers(markdown, page_names))):
        name = marker.group(1)
        ranges[name] = None if name in ranges else (marker.end(), end)
        end = marker.start()
    return ranges


def _clear_unchecked_document_dumps(output_dir: Path) -> None:
    """脱敏任务复用目录时清除流水线曾经生成的中间正文。"""
    debug = output_dir / "debug"
    if debug.is_symlink():
        raise ValueError("脱敏任务的 debug 目录不能是符号链接")
    try:
        paths = list(debug.iterdir())
    except FileNotFoundError:
        return
    for path in paths:
        if path.name.endswith("_cleaned.md") or path.name in {
            "merged_raw.md", "reassembled.md", "after_gap_fill.md",
            "final_refined.md", "final_refined.retry.md",
        }:
            path.unlink(missing_ok=True)


def _unique_text_offset(
    text: str, fragment: str, start: int = 0, end: int | None = None,
) -> int | None:
    """仅在有唯一原文匹配时返回偏移。"""
    found = text.find(fragment, start, end)
    return found if found != -1 and text.find(fragment, found + 1, end) == -1 else None


def _layout_overlaps_edits(
    source: str, content: str, edits: Sequence[RedactionSpan],
) -> bool:
    """判断任一原文匹配是否触及编辑，不为大量重复区域建立位置列表。"""
    return any(source.find(
        content, max(0, edit.start - len(content) + 1),
        min(len(source), edit.end + len(content) - 1),
    ) != -1 for edit in edits)


def _uniform_layout_projection(
    source: str, content: str, checked: DocumentRedaction,
    start: int = 0, end: int | None = None,
) -> tuple[int, str | None]:
    """逐次比较脱敏结果，避免为大量同文位置保留列表。"""
    count = 0
    result: str | None = None
    pattern = re.compile(r"(?=" + re.escape(content) + r")")
    for match in pattern.finditer(source, start, len(source) if end is None else end):
        projected = checked.project(source, match.start(), match.start() + len(content))
        if projected is None or (count and projected != result):
            return 0, None
        result = projected
        count += 1
    return count, result


def _project_pending_layout_edits(page: PageOCR) -> None:
    """把重叠页继承的实体编辑投影到定位块；不确定的块不交付。"""
    if not page.pii_layout_pending_edits or not page.layout_regions:
        return
    source = page.text
    applied: list[RedactionSpan] = []
    text, _ = apply_redaction_spans(
        source, list(page.pii_source_edits), applied_spans=applied,
    )
    checked = DocumentRedaction(text, "complete", applied_spans=tuple(applied))
    regions = []
    for original, region in zip(
        page.pii_layout_source_regions, page.layout_regions, strict=True,
    ):
        if not original.content:
            regions.append(region)
            continue
        found = original.content in source
        overlaps = _layout_overlaps_edits(
            source, original.content, page.pii_layout_pending_edits,
        )
        if not found:
            overlaps = any(
                _layout_may_contain_redaction_fragment(
                    original.content, source[edit.start:edit.end],
                )
                for edit in page.pii_layout_pending_edits
            )
        if not overlaps:
            regions.append(region)
            continue
        _, content = _uniform_layout_projection(source, original.content, checked)
        if content is None:
            page.pii_layout_unavailable = True
        else:
            regions.append(replace(region, content=content))
    page.layout_regions = regions
    page.pii_layout_pending_edits = ()
    page.pii_layout_source_regions = ()


def _project_doc_layout_text(
    content: str, cleaned_page: str, page_range: tuple[int, int] | None,
    checked_document: tuple[str, DocumentRedaction],
) -> str | None:
    """只发布能对齐并完整应用成稿编辑的本地定位文字。"""
    if not content:
        return ""
    source, redaction = checked_document
    if page_range is None or redaction.status == "incomplete":
        return None
    count = sum(1 for _ in re.finditer(
        r"(?=" + re.escape(content) + r")", cleaned_page,
    ))
    found, projected = _uniform_layout_projection(
        source, content, redaction, *page_range,
    )
    if not count or count != found:
        return None
    return projected


def _unique_layout_context_offset(
    source: str, content: str, relative_start: int, relative_end: int,
) -> int | None:
    """在同一版面块中找唯一的实体附近原文，避免依赖少数字符的巧合。"""
    for radius in (64, 32, 16, 8, 4):
        start = max(0, relative_start - radius)
        end = min(len(content), relative_end + radius)
        surrounding = content[start:relative_start] + content[relative_end:end]
        if sum(char.isalnum() for char in surrounding) < 8:
            continue
        context_start = _unique_text_offset(source, content[start:end])
        if context_start is not None:
            return context_start + relative_start - start
    return None


def _has_unmapped_layout_variant(
    source: str, value: str, checked: DocumentRedaction,
    *, ignored: Sequence[RedactionSpan] = (),
) -> bool:
    """等价展示若不在逐字匹配或已遮盖范围内，不能凭空跳过版面证据。"""
    remaining = list(source)
    for match in re.finditer(r"(?=" + re.escape(value) + r")", source):
        remaining[match.start():match.start() + len(value)] = ["\ufffc"] * len(value)
    for edit in ignored:
        remaining[edit.start:edit.end] = ["\ufffc"] * (edit.end - edit.start)
    pending = "".join(remaining)
    opaque, _ = apply_redaction_spans(pending, [
        replace(edit, placeholder="\ufffc") for edit in checked.applied_spans
    ])
    # 格式化代号可能通过隐藏节点或 Markdown 语法变得不可见，不能依赖其分隔文字。
    def stable_placeholder(value: str) -> bool:
        return (any(char.isalnum() for char in value)
                and all(char.isalnum() or char in "[]（）() " for char in value))

    actual, _ = apply_redaction_spans(pending, [
        replace(
            edit, placeholder="\ufffc" if stable_placeholder(edit.placeholder) else "",
        )
        for edit in checked.applied_spans
    ])
    normalized = _normalize_reply_text(html.unescape(value))
    return any(
        _contains_reply_value(text, normalized)
        for remaining_text in (opaque, actual)
        for text in (
            _reply_visible_text(remaining_text),
            _normalize_reply_text(unquote(html.unescape(remaining_text))),
        )
    )


def _normalized_source_map(source: str) -> tuple[str, list[int], list[int]]:
    """归一化可编辑文本，并保留每个结果字符对应的原始起止位置。"""
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for index, char in enumerate(source):
        for normalized in unicodedata.normalize("NFKC", char).casefold():
            if unicodedata.category(normalized) == "Cf":
                continue
            if normalized.isspace():
                if not chars:
                    continue
                if chars[-1] == " ":
                    ends[-1] = index + 1
                    continue
                normalized = " "
            chars.append(normalized)
            starts.append(index)
            ends.append(index + 1)
    if chars and chars[-1] == " ":
        chars.pop()
        starts.pop()
        ends.pop()
    return "".join(chars), starts, ends


def _layout_protected_ranges(
    source: str, extra: Sequence[tuple[int, int]] = (),
) -> tuple[tuple[int, int], ...]:
    """复用实体脱敏的块和结构跨度，补充渲染器已确认的图片范围。"""
    return (
        *extra,
        *markdown_blocks(source).literal_ranges,
        *(match.span() for match in STRUCTURE_SPAN_RE.finditer(source)),
    )


def _normalized_layout_variants(
    source: str, value: str, checked: DocumentRedaction,
) -> tuple[tuple[int, int], ...]:
    """只接受能逐字符映射回连续原文的等价名称。"""
    masked = list(source)
    protected = _layout_protected_ranges(source)
    for start, end in ((span.start, span.end) for span in checked.applied_spans):
        masked[start:end] = ["\ufffc"] * (end - start)
    normalized, starts, ends = _normalized_source_map("".join(masked))
    target = _normalize_reply_text(html.unescape(value))
    if not target or "\ufffc" in target:
        return ()
    result: list[tuple[int, int]] = []
    for match in re.finditer(_reply_value_pattern(target), normalized):
        start, end = starts[match.start()], ends[match.end() - 1]
        raw = source[start:end]
        if raw == value:
            continue
        if ("\n" in raw or "\r" in raw or _normalize_reply_text(raw) != target
                or any(left < end and start < right
                       and not left <= start < end <= right
                       for left, right in protected)
                or any(left < end and start < right for left, right in result)):
            return ()
        result.append((start, end))
    return tuple(result)


def _defer_normalized_layout_variants(
    source: str, value: str, edit: RedactionSpan, checked: DocumentRedaction,
    *, field_resolved: bool = False,
) -> tuple[RedactionSpan, ...]:
    """等价变体可定位且没有其他未映射形式时，逐次交给本机复核。"""
    variants = _normalized_layout_variants(source, value, checked)
    if not variants:
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    candidates = tuple(replace(edit, start=start, end=end) for start, end in variants)
    if _has_unmapped_layout_variant(source, value, checked, ignored=candidates):
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    exact = tuple(
        replace(edit, start=match.start(), end=match.start() + len(value))
        for match in re.finditer(r"(?=" + re.escape(value) + r")", source)
    )
    if not field_resolved:
        return (*candidates, *exact)
    return tuple(
        replace(item, method="ner")
        for item in (*candidates, *exact)
        if not any(
            span.start <= item.start and item.end <= span.end
            for span in checked.applied_spans
        )
    )


def _layout_context_target(
    source: str, edit: RedactionSpan, offsets: Sequence[tuple[int, int, str]],
) -> int | None:
    for left, right, content in offsets:
        if left <= edit.start and edit.end <= right:
            region_start = _unique_text_offset(source, content)
            if region_start is not None:
                return region_start + edit.start - left
            return _unique_layout_context_offset(
                source, content, edit.start - left, edit.end - left,
            )
    return None


def _layout_entity_target(
    source: str, value: str, edit: RedactionSpan,
    offsets: Sequence[tuple[int, int, str]], checked: DocumentRedaction,
    lexical: DocumentRedaction,
) -> int | None:
    """用唯一正文块、块内上下文或唯一出现位置定位版面实体。"""
    def covered(spans: Sequence[RedactionSpan], start: int, end: int) -> bool:
        return any(span.start <= start and end <= span.end for span in spans)

    positions = [
        match.start() for match in re.finditer(r"(?=" + re.escape(value) + r")", source)
    ]
    if not positions or all(
        covered(checked.applied_spans, pos, pos + len(value)) for pos in positions
    ):
        return None
    target = _layout_context_target(source, edit, offsets)
    if target is None and len(positions) == 1:
        target = positions[0]
    if target is None or not covered(
        lexical.applied_spans, target, target + len(value),
    ):
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    if covered(checked.applied_spans, target, target + len(value)):
        return None
    return target


def _map_multiline_layout_evidence(
    source: str, value: str, edit: RedactionSpan, checked: DocumentRedaction,
    *, reliable: bool,
) -> list[RedactionSpan]:
    target = _normalize_reply_text(html.unescape(value))
    normalized, starts, ends = _normalized_source_map(source)
    if not target:
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    mapped: list[RedactionSpan] = []
    for match in re.finditer(_reply_value_pattern(target), normalized):
        start, end = starts[match.start()], ends[match.end() - 1]
        if (_normalize_reply_text(source[start:end]) != target
                or any(span.start < end and start < span.end for span in mapped)):
            raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
        mapped.append(replace(edit, start=start, end=end,
                              method="field" if reliable else "ner"))
    if not mapped or _has_unmapped_layout_variant(
        source, value, checked, ignored=mapped,
    ):
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    return mapped


def _overlapping_model_evidence(
    parent: RedactionSpan, evidence: Sequence[RedactionSpan],
) -> list[RedactionSpan]:
    """合并传递相交的模型范围，保留每种实体类别。"""
    cluster = [parent]
    left, right = parent.start, parent.end
    while True:
        added = [
            hit for hit in evidence
            if hit.method == "ner" and hit not in cluster
            and hit.start < right and left < hit.end
        ]
        if not added:
            return cluster
        cluster.extend(added)
        left = min(left, *(hit.start for hit in added))
        right = max(right, *(hit.end for hit in added))


def _defer_fragmented_layout_entities(
    source: str, layout_source: str, layout_entities: Sequence[RedactionSpan],
    layout_check: DocumentRedaction, checked: DocumentRedaction,
) -> tuple[list[RedactionSpan], set[int]]:
    """把跨行模型证据映射为整体，不能扩散其中单独的数字或单字。"""
    deferred: list[RedactionSpan] = []
    handled: set[int] = set()
    for index, edit in enumerate(layout_entities):
        fragment = layout_source[edit.start:edit.end]
        if index in handled or edit.method != "ner" or not fragment.isdecimal():
            continue
        parents = [
            hit for hit in layout_check.entity_evidence
            if hit.method == "ner" and hit.kind == edit.kind
            and hit.start <= edit.start < edit.end <= hit.end
            and ("\n" in layout_source[hit.start:hit.end]
                 or "\r" in layout_source[hit.start:hit.end])
        ]
        if not parents:
            continue
        parent = parents[0]
        cluster = _overlapping_model_evidence(parent, layout_check.entity_evidence)
        left = min(hit.start for hit in cluster)
        right = max(hit.end for hit in cluster)
        kinds = {hit.kind for hit in cluster}
        group = [
            i for i, hit in enumerate(layout_entities)
            if hit.start < right and left < hit.end
        ]
        if any(
            layout_entities[i].method != "ner" or layout_entities[i].kind not in kinds
            or layout_entities[i].start < left or layout_entities[i].end > right
            for i in group
        ):
            raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
        value = layout_source[left:right]
        reliable = any(
            hit.method != "ner" and hit.start < right and left < hit.end
            for hit in layout_check.entity_evidence
        )
        for kind in sorted(kinds):
            exemplar = next(hit for hit in cluster if hit.kind == kind)
            deferred.extend(_map_multiline_layout_evidence(
                source, value, exemplar, checked, reliable=reliable,
            ))
        handled.update(group)
    return deferred, handled


def _is_fragmented_model_punctuation(
    source: str, edit: RedactionSpan, evidence: Sequence[RedactionSpan],
) -> bool:
    """跨行模型命中的纯标点不是新的实体，可靠字段证据仍须保留。"""
    fragment = source[edit.start:edit.end]
    if (edit.method != "ner" or not fragment
            or any(not unicodedata.category(char).startswith("P") for char in fragment)
            or any(hit.method != "ner" and hit.start < edit.end and edit.start < hit.end
                   for hit in evidence)):
        return False
    return any(
        hit.method == "ner" and hit.kind == edit.kind
        and hit.start <= edit.start < edit.end <= hit.end
        and ("\n" in source[hit.start:hit.end] or "\r" in source[hit.start:hit.end])
        for hit in evidence
    )


class _LayoutMappingIncomplete(RuntimeError):
    """版面命中不能唯一对应正文，携带其他已可靠定位的编辑。"""

    def __init__(self, edits: tuple[RedactionSpan, ...] = ()) -> None:
        super().__init__("pii_layout_mapping_ambiguous")
        self.edits = edits


def _layout_entity_edits(  # noqa: C901 — 版面证据、复核与部分交付共用同一组坐标
    page: PageOCR, guard: PIIGuard, checked: DocumentRedaction,
    layout_source: str, layout_check: DocumentRedaction,
    *, defer_ambiguous: bool = False,
) -> tuple[tuple[RedactionSpan, ...], tuple[RedactionSpan, ...]]:
    """将版面确认而正文漏检的实体映射到清洗原页。"""
    source = page.text
    layout_entities = tuple(
        edit for edit in layout_check.applied_spans
        if edit.kind in {"person_name", "org_name"}
        and not (defer_ambiguous and _is_fragmented_model_punctuation(
            layout_source, edit, layout_check.entity_evidence,
        ))
    )
    names = {
        kind: tuple(sorted({layout_source[e.start:e.end] for e in layout_entities
                            if e.kind == kind}))
        for kind in ("person_name", "org_name")
    }
    lexical = guard.check_source_fields(source, lexicon=EntityLexicon(
        names["person_name"], names["org_name"],
    )) if layout_entities else checked
    offsets: list[tuple[int, int, str]] = []
    offset = 0
    for region in page.layout_regions:
        offsets.append((offset, offset + len(region.content), region.content))
        offset += len(region.content) + 1
    extra: list[RedactionSpan] = []
    incomplete = False
    ambiguous, handled = (
        _defer_fragmented_layout_entities(
            source, layout_source, layout_entities, layout_check, checked,
        ) if defer_ambiguous else ([], set())
    )
    for index, edit in enumerate(layout_entities):
        if index in handled:
            continue
        if edit.method == "ner" and any(
            evidence.method != "ner"
            and evidence.start < edit.end and edit.start < evidence.end
            for evidence in layout_check.entity_evidence
        ):
            edit = replace(edit, method="field")
        value = layout_source[edit.start:edit.end]
        if _has_unmapped_layout_variant(source, value, checked):
            if active_layout_review() is None:
                incomplete = True
                continue
            if not defer_ambiguous or active_layout_review() is None:
                raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
            target = _layout_context_target(source, edit, offsets)
            field_resolved = edit.method != "ner" and target is not None and any(
                span.start <= target and target + len(value) <= span.end
                for span in checked.applied_spans
            )
            ambiguous.extend(
                _defer_normalized_layout_variants(
                    source, value, edit, checked, field_resolved=field_resolved,
                ),
            )
            continue
        try:
            target = _layout_entity_target(
                source, value, edit, offsets, checked, lexical,
            )
        except PrivateProcessingFailure as exc:
            if exc.reason != "pii_layout_mapping_ambiguous":
                raise
            if not defer_ambiguous and active_layout_review() is None:
                incomplete = True
                continue
            if not defer_ambiguous:
                raise
            ambiguous.extend(
                replace(edit, start=match.start(), end=match.start() + len(value))
                for match in re.finditer(r"(?=" + re.escape(value) + r")", source)
            )
            continue
        if target is not None:
            extra.append(replace(edit, start=target, end=target + len(value)))
    if incomplete:
        raise _LayoutMappingIncomplete(tuple(extra))
    return tuple(extra), tuple(ambiguous)


def _check_slide_source(
    page: PageOCR, guard: PIIGuard, *, detect_source: bool = True,
    defer_ambiguous: bool = False,
) -> PageOCR:
    """检查幻灯片全文和版面全文，把实际编辑投影到可对齐区域。"""
    source = page.text
    checked = (guard.check_source_text(source) if detect_source
               else guard.check_source_fields(source))
    incomplete = page.pii_check_incomplete or checked.status == "incomplete"
    if not page.layout_regions:
        return replace(page, cleaned_text=checked.text, pii_layout_checked=True,
                       pii_check_incomplete=incomplete)
    # OCR 可把署名上下文只写入版面。先保留各块在版面文本中的原文坐标。
    layout_source = "\n".join(r.content for r in page.layout_regions)
    layout_check = guard.check_source_text(layout_source)
    incomplete = incomplete or layout_check.status == "incomplete"
    try:
        extra, ambiguous = _layout_entity_edits(
            page, guard, checked, layout_source, layout_check,
            defer_ambiguous=defer_ambiguous,
        )
    except _LayoutMappingIncomplete as exc:
        partial_applied: list[RedactionSpan] = []
        partial, _ = apply_redaction_spans(
            source, [*checked.applied_spans, *exc.edits], applied_spans=partial_applied,
        )
        return replace(
            page, cleaned_text=partial, layout_regions=[],
            pii_check_incomplete=True, pii_layout_unavailable=True,
            pii_layout_mapping_incomplete=True,
            pii_layout_checked=True, pii_source_edits=tuple(partial_applied),
            pii_layout_ambiguous_edits=(),
        )
    page = replace(page, pii_layout_ambiguous_edits=ambiguous)
    if extra:
        applied: list[RedactionSpan] = []
        text, _ = apply_redaction_spans(
            source, [*checked.applied_spans, *extra], applied_spans=applied,
        )
        checked = replace(checked, text=text, applied_spans=tuple(applied))
    source_edits = checked.applied_spans
    if incomplete:
        return replace(page, cleaned_text=checked.text, layout_regions=[],
                       pii_check_incomplete=True, pii_layout_unavailable=True,
                       pii_layout_checked=True, pii_source_edits=source_edits)
    regions = []
    offset = 0
    for region in page.layout_regions:
        left = offset
        offset += len(region.content) + 1
        if not region.content:
            regions.append(region)
            continue
        start = _unique_text_offset(source, region.content)
        if start is not None:
            content = checked.project(source, start, start + len(region.content))
        else:
            content = layout_check.project(layout_source, left, offset - 1)
        if content is not None:
            regions.append(replace(region, content=content))
        else:
            return replace(page, cleaned_text=checked.text, layout_regions=[],
                           pii_layout_unavailable=True, pii_layout_checked=True,
                           pii_source_edits=source_edits)
    return replace(page, cleaned_text=checked.text, layout_regions=regions,
                   pii_check_incomplete=False, pii_layout_checked=True,
                   pii_source_edits=source_edits)


def _adjacent_overlap_bounds(
    current: PageOCR, other: PageOCR, offset: int, length: int, *, forward: bool,
) -> tuple[int, int] | None:
    """确认当前位置位于实际重叠内，并返回另一页的对应范围。"""
    overlap = (other if forward else current).source_overlap_before or 0
    if overlap <= 0:
        return None
    current_lines = markdown_lines(current.text, keepends=True)
    other_lines = markdown_lines(other.text, keepends=True)
    if overlap > min(len(current_lines), len(other_lines)):
        return None
    if forward:
        if offset < len(current.text) - len("".join(current_lines[-overlap:])):
            return None
        return 0, len("".join(other_lines[:overlap]))
    if offset + length > len("".join(current_lines[:overlap])):
        return None
    return len(other.text) - len("".join(other_lines[-overlap:])), len(other.text)


def _local_edit_ranges(
    page: PageOCR, edit: RedactionSpan, index: int, pages: Sequence[PageOCR],
    ranges: Mapping[str, tuple[int, int] | None],
) -> list[tuple[int, int]]:
    """仅沿已采纳的重叠链寻找接管该文字的来源页。"""
    page_range = ranges.get(page.image_path.name)
    result = [page_range] if page_range is not None else []
    value = page.text[edit.start:edit.end]
    if not value:
        return result
    for step in (-1, 1):
        current = page
        current_index = index
        offset = edit.start
        while 0 <= current_index + step < len(pages):
            other = pages[current_index + step]
            bounds = _adjacent_overlap_bounds(
                current, other, offset, len(value), forward=step > 0,
            )
            if bounds is None:
                break
            other_range = ranges.get(other.image_path.name)
            if other_range is not None and other_range not in result:
                result.append(other_range)
            # 只有可唯一定位的来源值才能继续向下一页传递。
            next_offset = _unique_text_offset(other.text, value, *bounds)
            if next_offset is None:
                break
            current, current_index, offset = other, current_index + step, next_offset
    return result


def _local_edit_target(
    source: str, page: PageOCR, edit: RedactionSpan,
    candidates: Sequence[tuple[int, int]],
) -> int:
    """先按原文行定位；行无法对齐时仅接受唯一的正文值。"""
    value = page.text[edit.start:edit.end]
    line_start = page.text.rfind("\n", 0, edit.start) + 1
    line_end = page.text.find("\n", edit.end)
    if line_end < 0:
        line_end = len(page.text)
    line = page.text[line_start:line_end]
    targets: list[int] = []
    for left, right in candidates:
        line_pos = _unique_text_offset(source, line, left, right)
        if line_pos is not None:
            targets.append(line_pos + edit.start - line_start)
        else:
            value_pos = _unique_text_offset(source, value, left, right)
            if value_pos is not None:
                targets.append(value_pos)
    if len(set(targets)) != 1:
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    return targets[0]


def _covered_by_local_spans(
    source: str, redaction: DocumentRedaction, start: int, end: int,
) -> bool:
    if any(span.start <= start and end <= span.end for span in redaction.applied_spans):
        return True
    if "\n" not in source[start:end] and "\r" not in source[start:end]:
        return False
    pieces = tuple(multiline_content_ranges(source, start, end))
    return bool(pieces) and all(
        any(span.start <= left and right <= span.end
            for span in redaction.applied_spans)
        for left, right in pieces
    )


def _covered_or_reviewed_local_edit(
    source: str, redaction: DocumentRedaction, edit: RedactionSpan,
    start: int, end: int,
) -> bool:
    """可靠字段必须遮盖；纯模型命中可服从绑定完整正文的精确复核。"""
    return (_covered_by_local_spans(source, redaction, start, end)
            or _reviewed_local_edit(redaction, edit, start, end))


def _reviewed_local_edit(
    redaction: DocumentRedaction, edit: RedactionSpan, start: int, end: int,
) -> bool:
    return edit.method == "ner" and any(
        hit.start == start and hit.end == end and hit.kind == edit.kind
        for hit in redaction.reviewed_spans
    )


def _overlaps_protected(
    start: int, end: int, protected_ranges: tuple[tuple[int, int], ...],
) -> bool:
    return any(left < end and start < right for left, right in protected_ranges)


def _check_ambiguous_local_edit(
    source: str, redaction: DocumentRedaction, edit: RedactionSpan, value: str,
    candidates: Sequence[tuple[int, int]],
    protected_ranges: tuple[tuple[int, int], ...],
) -> None:
    """所有可能正文位置都须已有独立遮盖或该位置的精确复核。"""
    positions = {
        left + match.start()
        for left, right in candidates
        for match in re.finditer(
            r"(?=" + re.escape(value) + r")", source[left:right],
        )
    }
    if not positions or any(
        _overlaps_protected(pos, pos + len(value), protected_ranges)
        and not _reviewed_local_edit(redaction, edit, pos, pos + len(value))
        or not _covered_or_reviewed_local_edit(
            source, redaction, edit, pos, pos + len(value),
        )
        for pos in positions
    ):
        if active_layout_review() is None:
            raise _LayoutMappingIncomplete
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")


def _review_input_digest(pages: Sequence[PageOCR]) -> str:
    """校验原照片仍是本轮 OCR 的来源，并按页序绑定。"""
    if not pages:
        raise PrivateProcessingFailure("pii_layout_review_invalid")
    input_hashes: list[str] = []
    for page in pages:
        if (page.pii_review_input_sha256 is None
                or page.pii_review_input_count != len(pages)):
            raise PrivateProcessingFailure("pii_layout_review_invalid")
        try:
            with page.image_path.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            raise PrivateProcessingFailure("pii_layout_review_invalid") from None
        if actual != page.pii_review_input_sha256:
            raise PrivateProcessingFailure("pii_layout_review_invalid")
        input_hashes.append(actual)
    return hashlib.sha256("\n".join(input_hashes).encode("ascii")).hexdigest()


def _review_edit_positions(
    source: str, page: PageOCR, edit: RedactionSpan, known: bool,
    candidates: Sequence[tuple[int, int]],
    protected_ranges: tuple[tuple[int, int], ...],
) -> set[int]:
    if edit.kind not in {"person_name", "org_name"}:
        return set()
    value = page.text[edit.start:edit.end]
    if not value or value not in source:
        return set()
    if known:
        try:
            target = _local_edit_target(source, page, edit, candidates)
        except PrivateProcessingFailure:
            pass
        else:
            if edit.method == "ner":
                return {target}
            if not _overlaps_protected(target, target + len(value), protected_ranges):
                return set()
    positions = {
        left + match.start()
        for left, right in candidates
        for match in re.finditer(r"(?=" + re.escape(value) + r")", source[left:right])
    }
    if not positions:
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    return positions


def _review_candidate(
    source: str, redaction: DocumentRedaction, edit: RedactionSpan, pos: int,
    protected_ranges: tuple[tuple[int, int], ...],
) -> RedactionSpan | None:
    end = pos + edit.end - edit.start
    if _covered_or_reviewed_local_edit(source, redaction, edit, pos, end):
        if (_overlaps_protected(pos, end, protected_ranges)
                and not _reviewed_local_edit(redaction, edit, pos, end)):
            raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
        return None
    overlapping = any(
        span.method != "ner" and span.kind in {"person_name", "org_name"}
        and span.start < end and pos < span.end
        for span in redaction.entity_evidence
    )
    return replace(edit, start=pos, end=end,
                   method="field" if overlapping else edit.method)


def _collect_review_edits(
    source: str, redaction: DocumentRedaction, pages: Sequence[PageOCR],
    protected_ranges: tuple[tuple[int, int], ...],
) -> tuple[list[RedactionSpan], dict[str, tuple[int, int] | None]]:
    ranges = _document_page_ranges(source, {page.image_path.name for page in pages})
    pending: dict[tuple[int, int, str], RedactionSpan] = {}
    for edit in redaction.entity_evidence:
        if edit.method != "ner" or edit.kind not in {"person_name", "org_name"}:
            continue
        candidate = _review_candidate(
            source, redaction, edit, edit.start, protected_ranges,
        )
        if candidate is not None:
            pending[candidate.start, candidate.end, candidate.kind] = candidate
    for index, page in enumerate(pages):
        entries = [
            *((edit, False) for edit in page.pii_layout_ambiguous_edits),
            *((edit, True) for edit in page.pii_source_edits),
        ]
        for edit, known in entries:
            candidates = _local_edit_ranges(page, edit, index, pages, ranges)
            for pos in _review_edit_positions(
                source, page, edit, known, candidates, protected_ranges,
            ):
                candidate = _review_candidate(
                    source, redaction, edit, pos, protected_ranges,
                )
                if candidate is None:
                    continue
                key = (candidate.start, candidate.end, edit.kind)
                old = pending.get(key)
                if old is None or (old.method == "ner" and candidate.method != "ner"):
                    pending[key] = candidate
    ordered = sorted(
        pending.values(), key=lambda item: (item.start, item.end, item.kind),
    )
    return ordered, ranges


def _review_overlap_groups(edits: Sequence[RedactionSpan]) -> list[int | None]:
    """按原文相交及传递相交分组，互不相交的候选不指定组号。"""
    groups: list[int | None] = [None] * len(edits)
    start = 0
    group = 0
    while start < len(edits):
        end = start + 1
        last = edits[start].end
        while end < len(edits) and edits[end].start < last:
            last = max(last, edits[end].end)
            end += 1
        if end - start > 1:
            group += 1
            groups[start:end] = [group] * (end - start)
        start = end
    return groups


def _review_preview(
    source: str, redaction: DocumentRedaction, pii_cfg: PIIConfig,
) -> tuple[PIIGuard, DocumentRedaction, DocumentRedaction, DocumentRedaction]:
    guard = PIIGuard(pii_cfg.model_copy(update={
        "enable": True, "redact_credential": True, "redact_phone": True,
        "redact_email": True, "redact_id_card": True, "redact_bank_card": True,
        "redact_host": True, "redact_internal_url": True,
    }))
    preview_checked = guard.check_source_fields(source)
    preview_spans: list[RedactionSpan] = []
    preview_text, _ = apply_redaction_spans(
        source, [*redaction.applied_spans, *preview_checked.applied_spans],
        applied_spans=preview_spans,
    )
    preview_redaction = replace(
        redaction, text=preview_text, applied_spans=tuple(preview_spans),
    )
    context_spans: list[RedactionSpan] = []
    context_text, _ = apply_redaction_spans(
        source,
        [*preview_spans, *(hit for hit in redaction.entity_evidence
                           if hit.method == "ner")],
        applied_spans=context_spans,
    )
    context_redaction = replace(
        redaction, text=context_text, applied_spans=tuple(context_spans),
    )
    return guard, preview_checked, preview_redaction, context_redaction


def _review_context_fragment(
    source: str, start: int, end: int, redaction: DocumentRedaction,
) -> str | None:
    """裁到焦点两侧的模型范围仍以代号显示，不能露出被截开的实体。"""
    if redaction.status in {"incomplete", "review_required"}:
        return None
    if start >= end:
        return ""
    parts: list[str] = []
    cursor = start
    for edit in redaction.applied_spans:
        if edit.end <= start:
            continue
        if edit.start >= end:
            break
        left, right = max(start, edit.start), min(end, edit.end)
        parts.extend((source[cursor:left], edit.placeholder))
        cursor = right
    parts.append(source[cursor:end])
    return "".join(parts)


def _review_item(
    source: str, digest: str, edit: RedactionSpan, pages: Sequence[PageOCR],
    ranges: Mapping[str, tuple[int, int] | None], guard: PIIGuard,
    preview_checked: DocumentRedaction, preview_redaction: DocumentRedaction,
    context_redaction: DocumentRedaction,
    overlap_group: int | None, protected_ranges: tuple[tuple[int, int], ...],
) -> ReviewItem:
    page_info = next((
        (number, bounds) for number, page in enumerate(pages, 1)
        if (bounds := ranges.get(page.image_path.name)) is not None
        and bounds[0] <= edit.start < edit.end <= bounds[1]
    ), None)
    if page_info is None:
        raise PrivateProcessingFailure("pii_layout_review_invalid")
    page_number, bounds = page_info
    page_start = bounds[0]
    if source.startswith("\r\n", page_start):
        page_start += 2
    elif source.startswith("\n", page_start):
        page_start += 1
    line_start = max(page_start, source.rfind("\n", page_start, edit.start) + 1)
    line_end = source.find("\n", edit.end, bounds[1])
    if line_end < 0:
        line_end = bounds[1]
    parts = (
        _review_context_fragment(source, line_start, edit.start, context_redaction),
        preview_redaction.project(source, edit.start, edit.end),
        _review_context_fragment(source, edit.end, line_end, context_redaction),
    )
    if all(part is not None for part in parts):
        before, focus, after = (part or "" for part in parts)
        context = guard.redact_structured(f"{before}⟦{focus}⟧{after}")
    else:
        context = "本行无法安全展示，请核对原照片"
    if edit.kind not in {"person_name", "org_name"}:
        raise PrivateProcessingFailure("pii_layout_review_invalid")
    kind: Literal["person_name", "org_name"] = (
        "person_name" if edit.kind == "person_name" else "org_name"
    )
    return ReviewItem(
        id=candidate_id(digest, edit.start, edit.end, kind),
        page=page_number, line=source.count("\n", page_start, edit.start) + 1,
        column=edit.start - line_start + 1, kind=kind,
        overlap_group=overlap_group,
        protected=_overlaps_protected(edit.start, edit.end, protected_ranges),
        context=context, requires_mask=(
            edit.method != "ner" or any(
                span.kind in {"person_name", "org_name"}
                and span.start < edit.end and edit.start < span.end
                for span in preview_checked.entity_evidence
            )
        ),
    )


def _local_checked_spans(
    spans: Sequence[RedactionSpan], left: int, right: int,
) -> tuple[RedactionSpan, ...]:
    return tuple(
        replace(
            span, start=max(left, span.start) - left, end=min(right, span.end) - left,
        )
        for span in spans if span.start < right and left < span.end
    )


def _known_local_field_covered(
    source: str, redaction: DocumentRedaction, page: PageOCR, edit: RedactionSpan,
    candidates: Sequence[tuple[int, int]], *, known: bool,
) -> bool:
    if not known or edit.method == "ner":
        return False
    try:
        target = _local_edit_target(source, page, edit, candidates)
    except PrivateProcessingFailure:
        return False
    return _covered_by_local_spans(
        source, redaction, target, target + edit.end - edit.start,
    )


def _check_local_layout_variants(
    source: str, redaction: DocumentRedaction, pages: Sequence[PageOCR],
    pending: Sequence[RedactionSpan] = (),
    *, unresolved_pages: frozenset[int] = frozenset(),
) -> None:
    """只在原页和实际重拍接管范围检查未遮盖、未复核的等价表示。"""
    ranges = _document_page_ranges(source, {page.image_path.name for page in pages})
    for index, page in enumerate(pages):
        if index in unresolved_pages:
            continue
        entries = [
            *((edit, True) for edit in page.pii_source_edits),
            *((edit, False) for edit in page.pii_layout_ambiguous_edits),
        ]
        for edit, known in entries:
            if edit.kind not in {"person_name", "org_name"}:
                continue
            value = page.text[edit.start:edit.end]
            if not value:
                continue
            candidates = _local_edit_ranges(page, edit, index, pages, ranges)
            field_covered = _known_local_field_covered(
                source, redaction, page, edit, candidates, known=known,
            )
            reviewed = tuple(
                RedactionSpan(hit.start, hit.end, hit.kind, "")
                for hit in redaction.reviewed_spans
                if (edit.method == "ner" or field_covered) and hit.kind == edit.kind
            )
            eligible = tuple(
                span for span in pending if span.kind == edit.kind
                and (edit.method == "ner" or span.method != "ner" or field_covered)
            )
            for left, right in candidates:
                checked = replace(
                    redaction, applied_spans=_local_checked_spans(
                        redaction.applied_spans, left, right,
                    ),
                )
                ignored = _local_checked_spans((*eligible, *reviewed), left, right)
                if _has_unmapped_layout_variant(
                    source[left:right], value, checked, ignored=ignored,
                ):
                    raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")


def _resolve_local_review(
    session: LayoutReviewSession, source: str, pii_cfg: PIIConfig,
    inputs_sha256: str, items: Sequence[ReviewItem],
) -> dict[str, str] | None:
    try:
        return session.resolve(source, pii_cfg, inputs_sha256, items)
    except LayoutReviewCancelledError:
        raise PrivateProcessingFailure("pii_layout_review_cancelled") from None
    except LayoutReviewProtectedError:
        raise PrivateProcessingFailure("pii_layout_review_protected") from None
    except LayoutReviewResourceError:
        raise PrivateProcessingFailure("pii_layout_review_resource_failed") from None
    except LayoutReviewError:
        raise PrivateProcessingFailure("pii_layout_review_invalid") from None


def _group_technical_review_items(
    source: str, edits: Sequence[RedactionSpan], items: Sequence[ReviewItem],
) -> list[ReviewItem]:
    """只把原文字面和类别完全一致、可逐处放行的候选归为技术组。"""
    required_groups = {
        item.overlap_group for item in items
        if item.requires_mask and item.overlap_group is not None
    }
    buckets: dict[tuple[str, str], list[int]] = {}
    for index, (edit, item) in enumerate(zip(edits, items, strict=True)):
        if item.requires_mask or item.overlap_group in required_groups:
            continue
        value = source[edit.start:edit.end]
        buckets.setdefault((item.kind, value), []).append(index)
    result = list(items)
    group = 0
    for indexes in buckets.values():
        group += 1
        for index in indexes:
            result[index] = result[index].model_copy(update={"technical_group": group})
    return result


def _review_local_layout_edits(
    source: str, redaction: DocumentRedaction, pages: Sequence[PageOCR],
    protected_ranges: tuple[tuple[int, int], ...],
    pii_cfg: PIIConfig,
) -> DocumentRedaction:
    """仅显式开启本机复核时，按实际成稿位置收集并应用逐项决定。"""
    session = active_layout_review()
    if session is None:
        return redaction
    if redaction.status in {"incomplete", "review_required"}:
        raise PrivateProcessingFailure("pii_layout_review_invalid")
    inputs_sha256 = _review_input_digest(pages)
    ordered, ranges = _collect_review_edits(
        source, redaction, pages, protected_ranges,
    )
    _check_local_layout_variants(source, redaction, pages, ordered)
    guard, preview_checked, preview_redaction, context_redaction = _review_preview(
        source, redaction, pii_cfg,
    )
    digest = source_digest(source)
    items = [
        _review_item(
            source, digest, edit, pages, ranges, guard, preview_checked,
            preview_redaction, context_redaction, overlap_group, protected_ranges,
        )
        for edit, overlap_group in zip(
            ordered, _review_overlap_groups(ordered), strict=True,
        )
    ]
    items = _group_technical_review_items(source, ordered, items)
    decisions = _resolve_local_review(session, source, pii_cfg, inputs_sha256, items)
    if decisions is None:
        raise PrivateProcessingFailure("pii_layout_review_required")
    if session.mode == "interactive" and _review_input_digest(pages) != inputs_sha256:
        raise PrivateProcessingFailure("pii_layout_review_invalid")
    extra = []
    reviewed = list(redaction.reviewed_spans)
    for item, edit in zip(items, ordered, strict=True):
        if decisions[item.id] == "sensitive":
            extra.append(replace(edit, method="manual_review"))
        else:
            reviewed.append(EntityOccurrence(edit.start, edit.end, item.kind))
    applied: list[RedactionSpan] = []
    text, _ = apply_redaction_spans(
        source, [*redaction.applied_spans, *extra], applied_spans=applied,
    )
    return replace(redaction, text=text, applied_spans=tuple(applied),
                   reviewed_spans=tuple(reviewed))


def _project_known_local_edit(
    source: str, redaction: DocumentRedaction, page: PageOCR, edit: RedactionSpan,
    candidates: Sequence[tuple[int, int]],
    protected_ranges: tuple[tuple[int, int], ...],
) -> RedactionSpan | None:
    if edit.kind not in {"person_name", "org_name"}:
        return None
    value = page.text[edit.start:edit.end]
    if not value or value not in source:
        return None
    try:
        target = _local_edit_target(source, page, edit, candidates)
    except PrivateProcessingFailure as exc:
        if exc.reason != "pii_layout_mapping_ambiguous":
            raise
        _check_ambiguous_local_edit(
            source, redaction, edit, value, candidates, protected_ranges,
        )
        return None
    if _overlaps_protected(target, target + len(value), protected_ranges):
        if _reviewed_local_edit(redaction, edit, target, target + len(value)):
            return None
        if active_layout_review() is None:
            raise _LayoutMappingIncomplete
        raise PrivateProcessingFailure("pii_layout_mapping_ambiguous")
    if _covered_or_reviewed_local_edit(
        source, redaction, edit, target, target + len(value),
    ):
        return None
    return replace(edit, start=target, end=target + len(value))


def _project_local_layout_edits(
    source: str, redaction: DocumentRedaction, pages: Sequence[PageOCR],
    protected_ranges: tuple[tuple[int, int], ...],
    pii_cfg: PIIConfig,
) -> DocumentRedaction:
    """本地归并后，将清洗原页的版面证据映射回同一份成稿原文。"""
    redaction = _review_local_layout_edits(
        source, redaction, pages, protected_ranges, pii_cfg,
    )
    ranges = _document_page_ranges(source, {page.image_path.name for page in pages})
    extra: list[RedactionSpan] = []
    incomplete = False
    unresolved_pages: set[int] = set()
    for index, page in enumerate(pages):
        for edit in page.pii_layout_ambiguous_edits:
            value = page.text[edit.start:edit.end]
            if not value or value not in source:
                continue
            candidates = _local_edit_ranges(page, edit, index, pages, ranges)
            try:
                _check_ambiguous_local_edit(
                    source, redaction, edit, value, candidates, protected_ranges,
                )
            except _LayoutMappingIncomplete:
                incomplete = True
                unresolved_pages.add(index)
                page.layout_regions = []
                page.pii_layout_unavailable = True
                page.pii_layout_mapping_incomplete = True
        for edit in page.pii_source_edits:
            candidates = _local_edit_ranges(page, edit, index, pages, ranges)
            try:
                projected = _project_known_local_edit(
                    source, redaction, page, edit, candidates, protected_ranges,
                )
            except _LayoutMappingIncomplete:
                incomplete = True
                unresolved_pages.add(index)
                page.layout_regions = []
                page.pii_layout_unavailable = True
                page.pii_layout_mapping_incomplete = True
                continue
            if projected is not None:
                extra.append(projected)
    if extra:
        applied: list[RedactionSpan] = []
        text, _ = apply_redaction_spans(
            source, [*redaction.applied_spans, *extra], applied_spans=applied,
        )
        redaction = replace(redaction, text=text, applied_spans=tuple(applied))
    _check_local_layout_variants(
        source, redaction, pages, unresolved_pages=frozenset(unresolved_pages),
    )
    if incomplete:
        redaction = replace(redaction, status="incomplete")
    return redaction


# 井号注释排除 C/C++ 预处理指令。块注释读到结束符，兼容 OCR 从中间拍到的星号行。
_LEADING_CODE_COMMENT = re.compile(
    r"[ \t\r\n]*(?P<comment>/\*.*?(?:\*/|\Z)|"
    r"(?://|\*|#(?![ \t]*(?:include|define|undef|if|ifdef|ifndef|else|elif|endif|"
    r"pragma|error|warning|line)\b))[^\r\n]*)(?:[ \t]*(?:\r\n|[\r\n]|\Z))?",
    re.DOTALL,
)
_CODE_COMMENT_DELIMITER = re.compile(
    r"(?<![^\r\n])[ \t]*(?://+|/\*+|#+|\*+/?)|\*/(?=[ \t]*(?:[\r\n]|\Z))",
)

_CODE_REPAIR_LARGE_FILE_LINE_THRESHOLD = 400
_CODE_LICENSE_REFERENCE = re.compile(
    r"(?i)(?<![\w-])(?:(?:licensed|released|distributed)[ \t]+under[ \t]+"
    r"(?:(?:the|an?)[ \t]+)?)?"
    r"(?:bsd(?:-[234]-clause)?|mit|apache(?:-2\.0)?|"
    r"(?:l|a)?gpl(?:-\d+(?:\.\d+)?(?:-or-later)?)?|mpl(?:-2\.0)?|epl(?:-2\.0)?)"
    r"(?:[ \t]*-[ \t]*style)?[ \t]+licen[sc]e\b",
)
_CODE_IDENTITY_CONTEXT = re.compile(
    r"(?i)\b(?:authors?|copyright|maintainers?|contributors?|creators?|owners?|by|"
    r"affiliation|organisation|organization)\b|作者|署名|联系人|所属机构",
)


def _code_license_ranges(comment_text: str) -> tuple[tuple[int, int], ...]:
    """只把无署名上下文的已知许可证短语作为技术名称。"""
    ranges = []
    offset = 0
    for line in comment_text.splitlines(keepends=True):
        for match in _CODE_LICENSE_REFERENCE.finditer(line):
            if not _CODE_IDENTITY_CONTEXT.search(line, 0, match.start()):
                ranges.append((offset + match.start(), offset + match.end()))
        offset += len(line)
    return tuple(ranges)


def _split_leading_comment(text: str) -> tuple[str, str, str]:
    """返回原始头注释、等长的注释正文检测文本、余下源码。"""
    end = 0
    parts: list[str] = []
    while match := _LEADING_CODE_COMMENT.match(text, end):
        same_line = end > 0 and text[end - 1] not in "\r\n"
        if same_line and text[match.start("comment")] != "/":
            # 块注释后的 *ptr 等属于同一行源码。只有 // 和 /* 能另起注释。
            break
        part = _CODE_COMMENT_DELIMITER.sub(lambda m: " " * len(m[0]), match[0])
        if same_line:
            # 两条并列注释各自可以以 Author 等字段开头，检测时在其定界符处分行。
            part = "\n" + part[1:]
        parts.append(part)
        end = match.end()
    return text[:end], "".join(parts), text[end:]


def _split_overlap_head(
    text: str, overlap_lines: int,
) -> tuple[str, str]:
    """按行数切开段首 backward overlap 与正文（#19）。

    ``StreamSegmentExtractor`` 把上一段末 N 行前置拼进本段文本，供 LLM 精修时
    去重。非 LLM 路径（refiner=None / 精修回退 / 熔断 / PII block_cloud）不会去重，
    直接 ``_reassemble`` join 会让每个段边界重复这 N 行。此函数按 ``overlap_lines``
    行数把段首 overlap 与正文切开：正文部分用于拼接（已剥除重复），overlap 部分
    作为 ``overlap_before`` 定位串告知 LLM。

    - overlap 组合恒为「N 行 overlap + 换行 + 正文」，故按前 N 个换行切分即可，
      不依赖 overlap 内容匹配（对脱敏后文本也稳定：脱敏不增删换行）。
    - ``overlap_lines <= 0``：无 overlap，返回 ``("", text)``。
    - 段整体不足 N 行（退化：本段几乎全是 overlap）：整段视作 overlap、正文空，
      避免把正文误判成 overlap 漏切。

    返回 ``(overlap_head, body)``，``overlap_head`` 不含末尾换行。
    """
    if overlap_lines <= 0:
        return "", text
    idx = 0
    for _ in range(overlap_lines):
        nl = text.find("\n", idx)
        if nl == -1:
            # 不足 N 行：整段都是 overlap，无正文
            return text, ""
        idx = nl + 1
    return text[:idx].rstrip("\n"), text[idx:]


def _without_echoed_context(
    result: RefinedResult, sent: str, body: str,
) -> RefinedResult:
    """整段逐字回显时，段首的参考行已有确定来源。"""
    if body != sent and result.markdown == sent:
        return RefinedResult(markdown=body, gaps=result.gaps,
                             truncated=result.truncated)
    return result


def _project_reply_redaction(
    text: str, checked: DocumentRedaction, trusted: str,
) -> str | None:
    """不重复修改已检查来源；编辑跨越已检查和新文本时拒绝投影。"""
    if not trusted or not checked.applied_spans:
        return checked.text
    matching = ([(0, 0, len(text))] if text == trusted else [
        (block.a, block.b, block.size)
        for block in SequenceMatcher(
            None, trusted, text, autojunk=max(len(trusted), len(text)) > 4_000,
        ).get_matching_blocks() if block.size
    ])
    edits = []
    for edit in checked.applied_spans:
        if edit.method != "ner":
            if any(
                left <= edit.start and edit.end <= left + size
                and trusted[:origin + edit.start - left] == text[:edit.start]
                for origin, left, size in matching
            ):
                continue
            if any(left < edit.end and edit.start < left + size
                   for _, left, size in matching):
                return None
        edits.append(edit)
    return apply_redaction_spans(text, edits)[0]


def _reply_has_partial_source_overlap(
    trusted: str, value: str,
) -> bool:
    """实体仅部分来自来源时，不能推断其余来源应如何回退。"""
    if len(value) > 128:
        return True
    matching = SequenceMatcher(None, trusted, value, autojunk=False)
    for block in matching.get_matching_blocks():
        if not block.size:
            continue
        fragment = value[block.b:block.b + block.size]
        origin = block.a
        if any("\u3400" <= char <= "\u9fff" for char in fragment):
            return True
        word_start = origin == 0 or not trusted[origin - 1].isalnum()
        word_end = (origin + len(fragment) == len(trusted)
                    or not trusted[origin + len(fragment)].isalnum())
        significant = len(fragment.strip()) >= 2
        if word_start and word_end and significant and fragment.strip().isalnum():
            return True
    return False


def _same_reply_source_boundaries(
    trusted: str, start: int, text: str, edit: RedactionSpan,
) -> bool:
    """不把来源中更长词的一部分当成独立实体。"""
    source_before = trusted[start - 1:start].isalnum()
    reply_before = text[edit.start - 1:edit.start].isalnum() if edit.start else False
    end = start + edit.end - edit.start
    source_after = trusted[end:end + 1].isalnum()
    reply_after = text[edit.end:edit.end + 1].isalnum()
    return source_before == reply_before and source_after == reply_after


def _mapped_reply_source_offset(
    trusted: str, text: str, edit: RedactionSpan, matching: Sequence[Match],
) -> int | None:
    """只有独立且唯一对齐的回复编辑可以重放到来源。"""
    value = text[edit.start:edit.end]
    if not value:
        return None
    if value not in trusted:
        if _reply_has_partial_source_overlap(trusted, value):
            raise PrivateProcessingFailure("pii_reply_mapping_ambiguous")
        return None
    start = _unique_text_offset(trusted, value)
    if start is None or not any(
        block.a <= start and start + len(value) <= block.a + block.size
        and block.b + start - block.a == edit.start for block in matching
    ) or not _same_reply_source_boundaries(trusted, start, text, edit):
        raise PrivateProcessingFailure("pii_reply_mapping_ambiguous")
    return start


def _record_reply_source_edits(
    text: str, trusted: str, edits: Sequence[RedactionSpan],
) -> None:
    """把回复中有唯一来源证据的编辑绑定到原始行；歧义时禁止交付。"""
    if not trusted or not edits:
        return
    policy = current_egress_policy()
    matching = ([Match(0, 0, len(text))] if trusted == text else SequenceMatcher(
        None, trusted, text, autojunk=max(len(trusted), len(text)) > 4_000,
    ).get_matching_blocks())
    for edit in edits:
        if edit.kind not in {"person_name", "org_name"}:
            # 模型可以新造 password 等字段，不能把新字段的语义反推到原文。
            continue
        start = _mapped_reply_source_offset(trusted, text, edit, matching)
        if start is None:
            continue
        if policy is None:
            raise PrivateProcessingFailure("pii_reply_mapping_ambiguous")
        value = text[edit.start:edit.end]
        left = trusted.rfind("\n", 0, start) + 1
        right = trusted.find("\n", start + len(value))
        if right < 0:
            right = len(trusted)
        item = (trusted[left:right], replace(edit, start=start - left,
                                             end=start - left + len(value)))
        if item not in policy.reply_source_edits:
            policy.reply_source_edits.append(item)


def _protect_reply_source(text: str) -> str:
    """在回退来源和完整成稿上重放已确认编辑；无法唯一定位时拒绝交付。"""
    policy = current_egress_policy()
    if policy is None or not policy.reply_source_edits:
        return text
    edits = []
    for line, edit in policy.reply_source_edits:
        value = line[edit.start:edit.end]
        if value not in text:
            continue
        start = _unique_text_offset(text, line)
        if start is None or _unique_text_offset(text, value) is None:
            raise PrivateProcessingFailure("pii_reply_mapping_ambiguous")
        edits.append(replace(edit, start=start + edit.start, end=start + edit.end))
    protected = apply_redaction_spans(text, edits)[0]
    visible = _reply_visible_text(protected)
    decoded = _normalize_reply_text(unquote(html.unescape(protected)))
    for line, edit in policy.reply_source_edits:
        source = line[edit.start:edit.end]
        value = _reply_visible_text(source)
        raw_value = _normalize_reply_text(unquote(html.unescape(source)))
        if (_contains_reply_value(visible, value)
                or _contains_reply_value(decoded, raw_value)):
            raise PrivateProcessingFailure("pii_reply_mapping_ambiguous")
    return protected


def _reply_visible_text(text: str) -> str:
    """检测不能安全定位的等价展示形式，不能据此做全局替换。"""
    return _normalize_reply_text(rendered_inline_text(text))


def _normalize_reply_text(text: str) -> str:
    """统一字符宽度、大小写与不可见格式字符。"""
    visible = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(
        char for char in visible if unicodedata.category(char) != "Cf"
    ).split())


def _reply_value_pattern(value: str) -> str:
    left = r"(?<![a-z0-9_])" if value[0].isascii() and value[0].isalnum() else ""
    right = r"(?![a-z0-9_])" if value[-1].isascii() and value[-1].isalnum() else ""
    return left + re.escape(value) + right


def _contains_reply_value(text: str, value: str) -> bool:
    """拉丁名字按词边界核验，避免将技术词中的相同片段当成已知实体。"""
    return bool(value and re.search(_reply_value_pattern(value), text))


def _project_reply_affected_layouts(pages: Sequence[PageOCR]) -> None:
    """回复新增编辑复用唯一来源位置，无法确定的定位块不交付。"""
    policy = current_egress_policy()
    if policy is None or not policy.reply_source_edits:
        return
    for line, edit in policy.reply_source_edits:
        value = line[edit.start:edit.end]
        matches = [page for page in pages if value in page.raw_text]
        if (len(matches) > 1 or (matches
                and _unique_text_offset(matches[0].raw_text, value) is None)):
            raise PrivateProcessingFailure("pii_reply_mapping_ambiguous")
        if not matches:
            for page in pages:
                if page.layout_regions:
                    page.layout_regions = []
                    page.pii_layout_unavailable = True
            continue
        _project_reply_page_layout(matches[0], edit, value)


def _project_reply_page_layout(
    page: PageOCR, edit: RedactionSpan, value: str,
) -> None:
    """只重算可能与新编辑相交的区域，保留已检查的其他区域。"""
    start = page.raw_text.index(value)
    source_edit = replace(edit, start=start, end=start + len(value))
    checked = DocumentRedaction("", "complete", applied_spans=(source_edit,))
    regions = []
    for region in page.layout_regions:
        content = region.content
        if not content:
            regions.append(region)
            continue
        found = content in page.raw_text
        if found and not _layout_overlaps_edits(page.raw_text, content, (source_edit,)):
            regions.append(region)
            continue
        offset = _unique_text_offset(page.raw_text, content) if found else None
        if offset is not None:
            projected = checked.project(
                page.raw_text, offset, offset + len(content),
            )
        elif (not found
              and not _layout_may_contain_redaction_fragment(content, value)):
            projected = content
        else:
            projected = None
        if projected is None:
            page.pii_layout_unavailable = True
        else:
            regions.append(replace(region, content=projected))
    page.layout_regions = regions


def _layout_may_contain_redaction_fragment(content: str, value: str) -> bool:
    """不能对齐的块若可能含实体的一部分，不应作为定位文本发布。"""
    if content in value or value in content:
        return True
    matching = SequenceMatcher(None, value, content, autojunk=False)
    for match in matching.get_matching_blocks():
        fragment = value[match.a:match.a + match.size]
        if sum(char.isalnum() for char in fragment) >= 2 or any(
            "\u3400" <= char <= "\u9fff" for char in fragment
        ):
            return True
        if (len(fragment) == 1 and fragment.isalnum()
                and (match.b == 0 or not content[match.b - 1].isalnum())
                and (match.b + 1 == len(content)
                     or not content[match.b + 1].isalnum())):
            return True
    return False


def _check_untrusted_reply(
    reply: RefinedResult, guard: PIIGuard | None, *, slide: bool = False,
    trusted_text: str = "",
) -> tuple[RefinedResult | None, bool]:
    """模型回复及缓存均是新来源；检查全部文字字段后才能使用或缓存。"""
    if guard is None:
        return reply, False
    incomplete = False
    unsafe_projection = False

    def check(text: str, trusted: str = "") -> str:
        nonlocal incomplete, unsafe_projection
        result = guard.check_source_text(text)
        incomplete = incomplete or result.status == "incomplete"
        # 结构化规则可能吞并同范围的 NER 命中；来源回退仍需保留该实体证据。
        _record_reply_source_edits(text, trusted, result.entity_evidence)
        projected = _project_reply_redaction(text, result, trusted)
        if projected is None:
            unsafe_projection = True
            return text
        return projected

    markdown = check(reply.markdown, trusted_text)
    gaps = [] if slide else [replace(
        gap, after_image=check(gap.after_image),
        context_before=check(gap.context_before),
        context_after=check(gap.context_after),
        filled_content=check(gap.filled_content),
    ) for gap in reply.gaps]
    if incomplete:
        policy = current_egress_policy()
        if policy is not None:
            policy.entity_check_incomplete = True
            if guard.block_missing_entity_lexicon:
                policy.block_cloud = True
        if guard.block_missing_entity_lexicon:
            return None, True
    if unsafe_projection:
        policy = current_egress_policy()
        if policy is not None:
            policy.redaction_projection_failed = True
        return None, incomplete
    return replace(reply, markdown=markdown, gaps=gaps), incomplete


async def _refine_checked(
    refiner: LLMRefiner, text: str, context: RefineContext,
) -> RefinedResult:
    """向传输闸口提供此调用实际使用的来源及重叠文字。"""
    with egress_checked_texts(text, context.overlap_before, context.overlap_after):
        return await refiner.refine(text, context)


async def _final_refine_checked(
    refiner: LLMRefiner, text: str, *, index: int, total: int, retry_hint: str,
) -> RefinedResult:
    """并行块各自在协程内携带本块的已检查来源。"""
    with egress_checked_texts(text):
        return await refiner.final_refine(
            text, chunk_index=index, total_chunks=total, retry_hint=retry_hint,
        )


def _preserves_protected_records(
    source: str, output: str, *, prose: bool = True,
) -> bool:
    """脱敏后同形的表、章节和正文段落仍须各自保留。"""
    return source == output or (
        (not prose or preserves_page_positions(source, output))
        and preserves_ui_examples(source, output)
        and preserves_tables_and_images(source, output)
        and not (rendered_heading_counts(source) - rendered_heading_counts(output))
        and (not prose or preserves_prose_paragraphs(source, output))
    )


def _mark_record_preservation_failure() -> None:
    policy = current_egress_policy()
    if policy is not None:
        policy.record_preservation_failed = True


def _log_exception_details() -> bool:
    """脱敏任务的异常文本可能包含 OCR 原文，不写入公共日志。"""
    policy = current_egress_policy()
    return policy is None or not policy.pii_enabled


def _pick_cut_points(
    marker_starts: list[int],
    target_positions: list[int],
    total: int,
) -> list[int] | None:
    """从 marker 候选里给每个目标位置挑最近的切点。

    返回 None 表示找不到 N-1 个有效切点（含 marker_starts 耗尽或切点重叠）。
    """
    cut_points: list[int] = []
    used: set[int] = set()
    for target in target_positions:
        best = -1
        best_dist = total + 1
        for idx, pos in enumerate(marker_starts):
            if idx in used or pos == 0:
                continue
            d = abs(pos - target)
            if d < best_dist:
                best_dist = d
                best = idx
        if best < 0:
            return None
        used.add(best)
        cut_points.append(marker_starts[best])
    cut_points.sort()
    # 去重/乱序校验：相邻切点必须严格递增
    for i in range(1, len(cut_points)):
        if cut_points[i] <= cut_points[i - 1]:
            return None
    return cut_points


def _split_by_page_markers(
    markdown: str, n_chunks: int, page_names: Collection[str] | None,
) -> list[str]:
    """按 <!-- page: --> 边界把 markdown 切成近似等长的 N 块。

    策略：
    - 只在本轮已登记的唯一页标前切分。独立传入的归并稿若没有名单，按唯一候选划分请求
    - 目标切点 = 字符数均匀划分位置，取最接近的 page marker 起点
    - 切分后任何一块为空或切点不足 N-1 个 → 返回 [markdown] 让调用方回退

    返回的块之间无重叠，拼接起来等于原文（保序）。
    """
    if n_chunks <= 1:
        return [markdown]
    if page_names is None:
        page_names = page_marker_names(markdown)
    if len(page_names) < n_chunks:
        return [markdown]
    markers = list(iter_page_markers(markdown, page_names, unique_only=True))
    if len(markers) < n_chunks:
        return [markdown]

    total = len(markdown)
    marker_starts = [m.start() for m in markers]
    target_positions = [
        total * (i + 1) // n_chunks for i in range(n_chunks - 1)
    ]
    cut_points = _pick_cut_points(marker_starts, target_positions, total)
    if cut_points is None:
        return [markdown]

    chunks: list[str] = []
    prev = 0
    for cp in cut_points:
        chunks.append(markdown[prev:cp])
        prev = cp
    chunks.append(markdown[prev:])
    if any(not c.strip() for c in chunks):
        return [markdown]
    return chunks


def _has_syntax_dirty_diagnostic(
    diagnostics: list[CodeDiagnostic],
) -> bool:
    """是否存在需要 scoped repair 的语法诊断。"""
    return any(
        diagnostic.status == "syntax_dirty"
        and bool(diagnostic.failing_lines)
        for diagnostic in diagnostics
    )


def _make_repair_progress(
    report_fn: ReportFn, file_index: int, file_total: int,
) -> Callable[[int, int], None]:
    """构造 repair 逐窗口进度回调（#94）。

    病态大文件的 scoped repair 单文件要跑十几个窗口、每个 ~30s，原先只在整文件
    修完才上报一次，前端长时间停在「归类得到 N 个源文件」。此回调让每个窗口都推
    一帧（文件级 current/total 不变，message 带窗口进度），避免看起来卡死。
    """
    def _cb(window: int, windows: int) -> None:
        report_fn(
            "code_refine", file_index + 1, file_total,
            f"代码修复 第 {file_index + 1}/{file_total} 个文件"
            f"（窗口 {window}/{windows}）",
            message_key="progress.codeRepairWindow",
            message_params={
                "current": str(file_index + 1),
                "total": str(file_total),
                "window": str(window),
                "windows": str(windows),
            },
        )
    return _cb


def _attach_pdf_renders(
    image_dir: Path, results: list[PipelineResult],
    renders: Mapping[Path, PdfRenderResult],
) -> list[PipelineResult]:
    """预览、计划内的缺页和页数上限截断均取自同一次渲染，包含缓存命中。"""
    missing: dict[str, int] = {}
    truncated: dict[str, int] = {}
    for result in results:
        render = renders.get(image_dir / result.doc_dir)
        if render is not None:
            result.preview_pages = render.preview_pages
            missing[result.doc_dir] = render.expected - render.rendered
            truncated[result.doc_dir] = render.source_pages - render.expected
    return _apply_pdf_missing_warnings(results, missing, truncated)


def _apply_pdf_missing_warnings(
    results: list[PipelineResult], missing_by_doc: dict[str, int],
    truncated_by_doc: dict[str, int] | None = None,
) -> list[PipelineResult]:
    """按 doc_dir 记录 PDF 渲染失败和上限截断的页数（#96，就地修改）。

    单 PDF 落根=doc_dir ""、多 PDF=stem；坏页跳过后文档不完整但仍可用（任务仍
    COMPLETED，不翻 error），软降级 warning 让用户知道"缺了几页"。

    返回实际追加了缺页 warning 的结果，供上层重写 ``.doc_meta.json``（#5 审查
    F2：该 warning 在 sidecar 首次落盘之后才追加，需重写以让 JSON 导出同步）。
    """
    truncated_by_doc = truncated_by_doc or {}
    changed: list[PipelineResult] = []
    for r in results:
        notices = [
            PipelineWarning(code, {"count": count})
            for code, counts in (
                ("pdf_pages_missing", missing_by_doc),
                ("pdf_pages_truncated", truncated_by_doc),
            )
            if (count := counts.get(r.doc_dir, 0)) > 0
        ]
        if notices:
            r.warnings = [*r.warnings, *notices]
            changed.append(r)
    return changed


def _augment_metas_with_code_context(
    metas: list[IDEMeta],
    context_provider: CodeContextProvider,
) -> None:
    """把参考源码路径候选追加到 IDEMeta.path_candidates，不覆盖 OCR。"""
    from docrestore.processing.ide_meta_extract import PathCandidate

    for meta in metas:
        query = meta.path or meta.filename
        if not query:
            continue
        seen = {candidate.path for candidate in meta.path_candidates}
        for candidate in context_provider.search_paths(
            query, language=meta.language, limit=3,
        ):
            if candidate.path in seen:
                continue
            seen.add(candidate.path)
            meta.path_candidates.append(PathCandidate(
                path=candidate.path,
                filename=candidate.filename,
                language=candidate.language,
                source=candidate.source,
                confidence=candidate.score,
                raw_text=query,
            ))


def _ocr_config_force_pipeline(
    ocr: OCRConfig | None,
    default_ocr: OCRConfig,
    pipeline_name: str,
) -> OCRConfig | None:
    """把有效 OCR 配置强制为 Paddle provider 的指定 pipeline。

    请求本身是 Paddle 时保留其 model；否则优先采用服务默认的 Paddle model，
    默认也不是 Paddle 时回到项目基准 model。只改 ``paddle_pipeline`` 而保留
    DeepSeek provider 会创建错误引擎，代码模式拿不到 text_lines，PPT 也拿不到 VL。
    """
    base = ocr if ocr is not None else default_ocr
    if base.model.startswith("paddle-ocr/"):
        paddle_model = base.model
    elif default_ocr.model.startswith("paddle-ocr/"):
        paddle_model = default_ocr.model
    else:
        paddle_model = "paddle-ocr/ppocr-v4"
    if (
        base.model == paddle_model
        and base.paddle_pipeline == pipeline_name
    ):
        return ocr
    return base.model_copy(update={
        "model": paddle_model,
        "paddle_pipeline": pipeline_name,
    })


def _ocr_config_for_code_mode(
    ocr: OCRConfig | None,
    default_ocr: OCRConfig,
) -> OCRConfig | None:
    """代码模式所需的有效 OCR 配置：强制 PaddleOCR basic（产出行级 bbox）。

    basic(PP-OCRv6) 才产 ``text_lines``（行级 bbox）；vl 不产，代码模式会因无可
    组装内容而失败。统一强制使任何代码模式请求都走 basic（B4 H5）。
    """
    return _ocr_config_force_pipeline(ocr, default_ocr, "basic")


def _ocr_config_for_ppt_mode(
    ocr: OCRConfig | None,
    default_ocr: OCRConfig,
) -> OCRConfig | None:
    """PPT 模式所需的有效 OCR 配置：强制 PaddleOCR-VL。

    官方文档结论：PPT 还原所需输出（带格式 markdown + LaTeX 公式 + 化学结构/
    图表裁图 + 阅读序）只有 PaddleOCR-VL 端到端产出；basic(PP-OCRv6) 仅纯文本
    行、PP-StructureV3 无 markdown/无 VLM 语义。强制 ``paddle_pipeline="vl"`` 防止
    默认或误配 basic 让 PPT 静默降级为纯文字拼接（与代码模式强制 basic 对称）。
    """
    return _ocr_config_force_pipeline(ocr, default_ocr, "vl")


def _ocr_config_for_mode(
    *,
    code_enabled: bool,
    ppt_enabled: bool,
    ocr: OCRConfig | None,
    default_ocr: OCRConfig,
) -> OCRConfig | None:
    """按处理模式选有效 OCR 配置：代码模式强制 basic、PPT 模式强制 vl，
    文档模式（或都不启用）原样返回请求级 ``ocr``。code/ppt 互斥由 API 层保证。"""
    base = ocr if ocr is not None else default_ocr
    if (
        (code_enabled or ppt_enabled)
        and base.paddle_use_doc_unwarping
    ):
        mode_name = "代码" if code_enabled else "PPT"
        raise ValueError(
            f"{mode_name}模式不支持 paddle_use_doc_unwarping",
        )
    if code_enabled:
        return _ocr_config_for_code_mode(ocr, default_ocr)
    if ppt_enabled:
        return _ocr_config_for_ppt_mode(ocr, default_ocr)
    return ocr


def _make_regex_redactor(
    pii_cfg: PIIConfig,
    lexicon: EntityLexicon | None = None,
    request_aliases: CodeRequestAliases | None = None,
    *, positioned: bool = False,
) -> Callable[[str], str] | None:
    """构造代码请求的路径、片段和诊断字段脱敏函数，未开启时返回 None。

    实际代码流水线使用 ``positioned=True``，对每个新字段独立检测结构化值和
    实体位置；实体检查失败按任务策略阻断并记录。旧词表参数仅用于兼容其他调用方，
    不能把一个字段的实体命中传播为任务内全局替换。
    """
    if not pii_cfg.enable:
        return None
    guard = PIIGuard(pii_cfg)

    def _redact(text: str) -> str:
        if positioned:
            checked_text = (request_aliases.protected_text(text)
                            if request_aliases is not None else text)
            checked = _check_code_metadata_text(checked_text, guard)
            if checked.status == "incomplete":
                policy = current_egress_policy()
                if policy is not None:
                    policy.entity_check_incomplete = True
                    if guard.block_missing_entity_lexicon:
                        policy.block_cloud = True
                if guard.block_missing_entity_lexicon:
                    raise CloudEgressBlockedError("代码请求实体检查未完成")
            if request_aliases is not None:
                return request_aliases.encode(
                    checked_text,
                    ((span.start, span.end, span.placeholder)
                     for span in checked.applied_spans),
                )
            return checked.text
        return guard.redact_for_cloud(text, lexicon, request_aliases=request_aliases)

    return _redact


def _project_code(
    text: str, guard: PIIGuard, lexicon: EntityLexicon | None,
    request_aliases: CodeRequestAliases | None = None,
    *, incomplete: list[bool] | None = None,
) -> str:
    """源码注释按出现位置检查；正文仍使用保留代码结构的档位。"""
    del lexicon
    header, comment_text, body = _split_leading_comment(text)
    if request_aliases is not None:
        header = request_aliases.protected_text(header)
    # 结构化规则读取原文；字段和模型读取等长的注释正文，编辑仍落在源码坐标上。
    fields = guard.check_source_fields(header, markdown=False)
    masked = mask_source_ranges(comment_text, [
        *((span.start, span.end) for span in fields.applied_spans),
        *_code_license_ranges(comment_text),
    ])
    if isinstance(header, RedactedText):
        masked = RedactedText(masked, header.generated)
    detected = guard.check_source_text(masked, markdown=False) if header else fields
    edits: list[RedactionSpan] = []
    checked, _ = apply_redaction_spans(
        header,
        [*fields.applied_spans, *(span for span in detected.applied_spans
                                  if span.kind in {"person_name", "org_name"})],
        applied_spans=edits,
    )
    if detected.status == "incomplete":
        if incomplete is not None:
            incomplete.append(True)
        policy = current_egress_policy()
        if policy is not None:
            policy.entity_check_incomplete = True
            if guard.block_missing_entity_lexicon:
                policy.block_cloud = True
    if request_aliases is not None and edits:
        checked = request_aliases.encode(
            header, ((span.start, span.end, span.placeholder) for span in edits),
        )
    return (
        checked
        + guard.redact_for_cloud(
            body, profile="tokens_only", request_aliases=request_aliases,
        )
    )


def _check_code_metadata_text(text: str, guard: PIIGuard) -> DocumentRedaction:
    """结构化规则检查整个路径，NER 不把已知源码扩展名当作姓名或机构。"""
    from docrestore.processing.ide_meta_extract import EXT_TO_LANG

    suffix = PurePosixPath(text).suffix
    if not suffix or suffix[1:].lower() not in EXT_TO_LANG:
        return guard.check_source_text(text, markdown=False)
    fields = guard.check_source_fields(text, markdown=False)
    masked = mask_source_ranges(text, [(len(text) - len(suffix), len(text))])
    if isinstance(text, RedactedText):
        masked = RedactedText(masked, text.generated)
    checked = guard.check_source_text(masked, markdown=False)
    applied: list[RedactionSpan] = []
    result, _ = apply_redaction_spans(
        text,
        [*fields.applied_spans, *(span for span in checked.applied_spans
                                  if span.kind in {"person_name", "org_name"})],
        applied_spans=applied,
    )
    return replace(checked, text=result, applied_spans=tuple(applied))


def _private_code_flags(flags: Sequence[str]) -> list[str]:
    """保留稳定代码和数值标志，不交付来源或模型产生的自由文本。"""
    result = []
    for flag in flags:
        key, separator, value = flag.partition("=")
        if not re.fullmatch(r"code\.[a-z0-9_.-]+", key):
            continue
        if separator and re.fullmatch(r"[-+0-9.]+(?:vs[0-9]+)?", value):
            result.append(flag)
        else:
            result.append(key)
    return result


def _check_code_metadata(
    sources: Sequence[SourceFile], guard: PIIGuard, incomplete: list[bool],
) -> int:
    """脱敏输出标识并移除 OCR 原始候选；改名的页不再发布原图定位。"""
    renamed: dict[str, str] = {}
    original_stems = {page.page_stem for src in sources for page in src.pages}
    checked_values: dict[str, DocumentRedaction] = {}

    def check(text: str) -> str:
        checked = checked_values.get(text)
        if checked is None:
            checked = _check_code_metadata_text(text, guard)
            checked_values[text] = checked
        if checked.status == "incomplete":
            incomplete.append(True)
        return display_aliases(checked.text)

    for src in sources:
        src.path = check(src.path)
        src.filename = PurePosixPath(src.path).name
        if src.language is not None:
            src.language = check(src.language)
        src.flags = _private_code_flags(src.flags)
        for page in src.pages:
            stem = page.page_stem
            if stem not in renamed and check(stem) != stem:
                alias = f"page-{len(renamed) + 1:06}"
                while alias in original_stems or alias in renamed.values():
                    alias += "_"
                renamed[stem] = alias
            page.page_stem = renamed.get(stem, stem)
            page.meta.path = src.path
            page.meta.filename = src.filename
            if page.meta.language is not None:
                page.meta.language = check(page.meta.language)
            page.meta.flags = _private_code_flags(page.meta.flags)
            page.column.flags = _private_code_flags(page.column.flags)
            page.meta.path_candidates = [
                replace(candidate, path=None, filename=None, raw_text="",
                        language=(check(candidate.language)
                                  if candidate.language is not None else None),
                        flags=_private_code_flags(candidate.flags))
                for candidate in page.meta.path_candidates
            ]
        src.line_provenance = {
            line: renamed.get(stem, stem) for line, stem in src.line_provenance.items()
        }
    return len(renamed)


def _check_code_missing_pages(
    names: Sequence[str], guard: PIIGuard, incomplete: list[bool],
) -> list[str]:
    """缺失页的公开告警也不能绕过文件名检查。"""
    result = []
    for name in names:
        checked = _check_code_metadata_text(name, guard)
        if checked.status == "incomplete":
            incomplete.append(True)
        result.append(display_aliases(checked.text))
    return result


def resolve_excluded_paths(
    image_dir: Path,
    rels: Sequence[str],
) -> frozenset[Path]:
    """把任务级排除清单（相对 ``image_dir`` 的路径）解析为绝对路径集合。

    - 拒绝绝对路径与含 ``..`` 的 key（路径穿越防护，静默忽略）；
    - **不 resolve 软链**：stage 目录的源图是指向外部真实文件的软链，
      跟随会落到 image_dir 之外；``scan_images`` 返回的也是未 resolve
      路径，同构拼接即可精确比对。
    """
    out: set[Path] = set()
    for rel in rels:
        pure = PurePosixPath(rel)
        if pure.is_absolute() or ".." in pure.parts:
            continue
        out.add(image_dir / rel)
    return frozenset(out)


async def _filter_excluded_leaves(
    leaf_dirs: list[Path],
    overrides: ImageOverrides,
) -> list[Path]:
    """剔除"排除清单生效后剩余图为空"的叶子目录。"""
    kept: list[Path] = []
    for d in leaf_dirs:
        if await asyncio.to_thread(overrides.selected, d):
            kept.append(d)
    return kept


#: 裁剪框 (x0, y0, x1, y1)。与 content_crop.CropBoxTuple 同构；本地定义避免
#: 顶层 import content_crop 引入 cv2 硬依赖（cv2 调用均走分支内延迟导入）。
_CropBoxTuple = tuple[int, int, int, int]


def resolve_crop_boxes(
    image_dir: Path,
    boxes: Mapping[str, _CropBoxTuple],
) -> dict[Path, _CropBoxTuple]:
    """把用户裁剪框（相对 ``image_dir`` 的路径 → 框）解析为绝对路径键。

    净化规则与 ``resolve_excluded_paths`` 一致：拒绝绝对路径与含 ``..`` 的
    key（静默忽略），不 resolve 软链。
    """
    out: dict[Path, _CropBoxTuple] = {}
    for rel, box in boxes.items():
        pure = PurePosixPath(rel)
        if pure.is_absolute() or ".." in pure.parts:
            continue
        out[image_dir / rel] = box
    return out


@dataclass(frozen=True)
class ImageOverrides:
    """任务级输入图覆盖：排除清单 + 用户手动裁剪框（key 已解析为绝对路径）。

    key 相对**根** image_dir（与前端 detect / crop_boxes 同空间），必须在根
    入口解析后整体下传——叶子目录层按叶子相对路径解析会失配（多文档任务的
    子目录前缀 key 在叶子层拼不出存在的路径，覆盖静默失效）。
    """

    exclude: frozenset[Path]
    crop_boxes: dict[Path, _CropBoxTuple]
    renders: Mapping[Path, PdfRenderResult] = field(default_factory=dict)

    def with_renders(
        self, root: Path, renders: Mapping[Path, PdfRenderResult],
    ) -> ImageOverrides:
        """用本轮清单扩展改名页的选择，原始设置仍用于重试和未改名的照片。"""
        from docrestore.pipeline.render.pdf import renamed_input_pages

        choices = self.exclude.union(self.crop_boxes)
        renamed = renamed_input_pages(root, renders, choices)
        exclude = self.exclude.union(renamed[p] for p in self.exclude if p in renamed)
        boxes = self.crop_boxes.copy()
        for old, current in renamed.items():
            if current in exclude or current in self.crop_boxes:
                continue
            box = self.crop_boxes[old]
            if boxes.setdefault(current, box) != box:
                raise ValueError("同一 PDF 页的历史裁剪框不一致，请重新确认裁剪范围")
        return ImageOverrides(exclude, boxes, renders)

    def selected(self, directory: Path) -> list[Path]:
        """只接收本轮实际渲染的页。混入的普通照片仍保留，但不能据此绑定 PDF。"""
        images = scan_images(directory)
        if render := self.renders.get(directory):
            names = {name for name, _ in render.pages}
            previous = dict(render.previous_pages)
            images = [
                p for p in images if p.name in names or p.name not in previous
                or p.is_symlink() or _file_sha256(p) != previous[p.name]
            ]
            if names - {p.name for p in images}:
                raise ValueError("本轮 PDF 渲染页缺失")
        return [p for p in images if p not in self.exclude]

    @classmethod
    def resolve(cls, image_dir: Path, ocr: OCRConfig) -> ImageOverrides:
        """按 OCR 配置在 ``image_dir``（根）上解析两类覆盖。"""
        return cls(
            exclude=resolve_excluded_paths(image_dir, ocr.exclude_images),
            crop_boxes=resolve_crop_boxes(image_dir, ocr.crop_boxes),
        )


def _count_images(d: Path) -> int:
    """统计目录下图片文件数量（不递归，与 scan_images 一致）。"""
    try:
        return sum(
            1 for p in d.iterdir()
            if p.is_file() and p.suffix.lower() in _IMAGE_EXTS
        )
    except OSError:
        return 0


def find_image_dirs(root: Path) -> list[Path]:
    """递归扫描 root 下所有包含图片的叶子目录。

    - 如果某目录直接包含图片文件，收集该目录（不再递归其子目录）
    - 否则递归其子目录继续寻找
    """

    def _has_images(d: Path) -> bool:
        """检查目录是否直接包含图片文件。"""
        return any(
            p.suffix.lower() in _IMAGE_EXTS
            for p in d.iterdir() if p.is_file()
        )

    def _collect(d: Path) -> list[Path]:
        """递归收集包含图片的目录。"""
        if _has_images(d):
            return [d]
        results: list[Path] = []
        for child in sorted(d.iterdir()):
            if child.is_dir():
                results.extend(_collect(child))
        return results

    return _collect(root)


def _clear_generated_directory(
    output_dir: Path,
    dirname: str,
    *,
    allowed_name: Callable[[str], bool],
    remove_directory: bool = True,
) -> None:
    """清空并删除任务内部生成目录，拒绝越界、目录 symlink 和未知条目。"""
    root = output_dir.resolve(strict=False)
    directory = root / dirname
    if directory.is_symlink():
        raise OSError(f"{dirname} 不得是符号链接")
    if not directory.exists():
        return
    resolved = directory.resolve(strict=True)
    if resolved != directory or not resolved.is_relative_to(root):
        raise OSError(f"{dirname} 越出输出目录")
    if not directory.is_dir():
        raise OSError(f"{dirname} 不是目录")
    for entry in directory.iterdir():
        if not allowed_name(entry.name):
            raise OSError(f"{dirname} 含未知条目: {entry.name}")
        if entry.is_dir() and not entry.is_symlink():
            raise OSError(f"{dirname} 不得含子目录: {entry.name}")
        entry.unlink()
    if remove_directory:
        directory.rmdir()


def _file_sha256(path: Path) -> str:
    """流式计算文件 SHA-256，供逐页 geometry ref 绑定实际 OCR 输入。"""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _reset_geometry_run_state(
    output_dir: Path,
    *,
    authoritative: bool,
    pending_report: bool = False,
) -> None:
    """开跑前失效上一轮版面、语义与质量文件，保留本轮刚发布的待核验报告。"""
    root = output_dir.resolve(strict=False)
    sidecars = [
        ".layout.json", ".ppt_layout.json", ".code_layout.json", ORIGINAL_FILENAME,
        PPTX_IMAGES_FILENAME, DOC_META_FILENAME,
    ]
    if not pending_report:
        sidecars.append(".quality_report.json")
    for filename in sidecars:
        sidecar = root / filename
        if sidecar.is_symlink():
            sidecar.unlink()
        elif sidecar.exists():
            if not sidecar.is_file():
                raise OSError(f"旧 sidecar 不是普通文件: {filename}")
            sidecar.unlink()
    # 先删 legacy，geometry 模式下再原位清空权威目录而不制造“目录短暂消失”
    # 的回退窗口；非 geometry 模式最后移除权威目录，恢复其自身旧启发式。
    _clear_generated_directory(
        root,
        LEGACY_GEOMETRY_DIRNAME,
        allowed_name=lambda name: name.endswith("_ocr.png"),
    )
    _clear_generated_directory(
        root,
        GEOMETRY_REFERENCE_DIRNAME,
        allowed_name=lambda name: name.endswith((".json", ".tmp")),
        remove_directory=not authoritative,
    )
    if authoritative:
        initialize_geometry_reference_directory(root)


def _engine_provides_geometry(ocr: OCRConfig) -> bool:
    return (
        ocr.model.split("/", 1)[0] == "paddle-ocr"
        and ocr.paddle_pipeline in {"vl", "structure"}
    )


_PRIVATE_PROCESSING_REASONS = frozenset({
    "image_delivery_failed", "ocr_failed", "pipeline_failed",
    "pii_layout_mapping_ambiguous", "pii_layout_review_cancelled",
    "pii_layout_review_invalid", "pii_layout_review_protected",
    "pii_layout_review_required", "pii_layout_review_resource_failed",
    "pii_metadata_write_failed", "pii_reply_mapping_ambiguous",
})


class PrivateProcessingFailure(RuntimeError):
    """仅发布可枚举原因，避免异常消息携带 OCR 原文。"""

    def __init__(self, reason: str) -> None:
        if reason not in _PRIVATE_PROCESSING_REASONS:
            reason = "pipeline_failed"
        self.reason = reason
        super().__init__(f"脱敏文档处理失败（{reason}）；请查看质量报告")


class PrivateValidationFailure(ValueError):
    """保留输入或证据校验失败的类型，但不发布未经检查的异常文本。"""

    reason = "validation_failed"

    def __init__(self) -> None:
        super().__init__("脱敏文档校验失败（validation_failed）；请查看质量报告")


async def _publish_private_failure(
    output_dir: Path, exc: Exception, *, screen_document: bool,
) -> None:
    """在销毁私有工作区前，只发布白名单诊断。"""
    from docrestore.pipeline.canvas_ocr import CanvasCommandError

    diagnostic = QualityReport(include_document_excerpts=False)
    metadata: dict[str, str | int] = {"reason": "pipeline_failed"}
    message = "脱敏文档处理失败"
    if isinstance(exc, (PrivateProcessingFailure, PrivateValidationFailure)):
        metadata = {"reason": exc.reason}
    elif isinstance(exc, ProcessTerminationError):
        metadata = {"reason": ProcessTerminationError.code}
        message = "OCR 写入进程的终止尚未确认"
    elif isinstance(exc, CanvasCommandError):
        metadata = {"reason": exc.reason, "stage": exc.stage, "exit_code": exc.status}
        message = str(exc)
    elif isinstance(exc, TimeoutError):
        metadata = {"reason": "timeout"}
        message = "脱敏照片处理超时"
    await diagnostic.add(QualityIssue(
        stage="ocr",
        code="ppvl.audit_pending" if screen_document else "privacy.processing_pending",
        severity="error",
        message=message, metadata=metadata,
    ))
    await diagnostic.dump_to_file(output_dir / ".quality_report.json")


def _scan_pdfs(image_dir: Path) -> list[Path]:
    """扫描目录根层的 PDF 文件，排序返回（不递归，与 scan_images 同层语义）。"""
    return sorted(
        p
        for p in image_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".pdf"
    )


def _bind_pdf_result(
    render: PdfRenderResult, directory: Path, pages: list[PageOCR], output: Path,
) -> None:
    """完整有序的 OCR 来源与渲染字节都匹配时才证明原件与正文同版。"""
    if (not render.pdf_sha256 or len(render.pages) != render.source_pages
            or [page.image_path for page in pages] != [
                directory / name for name, _ in render.pages
            ]):
        return
    for (name, expected), page in zip(render.pages, pages, strict=True):
        if _file_sha256(directory / name) != expected:
            raise ValueError("PDF 渲染页在识别期间发生变化")
        # 绑定时页图已恢复也不能认可识别时命中的另一版缓存。
        if page.ocr_input_sha256 is None:
            return
        actual_input = page.ocr_input_path or page.image_path
        if actual_input != page.image_path:
            expected = _file_sha256(actual_input)
        if page.ocr_input_sha256 != expected:
            raise ValueError("PDF 渲染页在识别期间发生变化")
    bind_original(output, "pdf", render.pdf_sha256, pages=dict(render.pages))


def _raise_leaf_termination_failure(
    tasks: Sequence[asyncio.Task[PipelineResult]],
) -> None:
    """分册收尾完成后，受管进程错误优先于聚合层的取消。"""
    for task in tasks:
        if task.cancelled():
            continue
        if isinstance(error := task.exception(), ProcessTerminationError):
            raise error


def _scan_pptx(image_dir: Path) -> list[Path]:
    """扫描目录根层的 PPTX 文件，排序返回（不递归，与 PDF 输入同层语义）。"""
    return sorted(
        p
        for p in image_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".pptx"
    )


def has_foreign_images(
    image_dir: Path, word: str, cfg: PdfRenderConfig | None = None,
    *, verify_legacy_slides: bool = True,
) -> bool:
    """逐目录核对预览图。根目录已有旧预览时，仍须检查分册下的普通照片。"""
    from docrestore.pipeline.render import document_stems
    from docrestore.pipeline.render.pdf import verified_render_images

    documents: list[Path] = []
    if word == "page":
        documents = _scan_pdfs(image_dir)
    elif word == "slide" and verify_legacy_slides:
        documents = _scan_pptx(image_dir)
    sources = {stem: path for path, stem in document_stems(documents)}

    def mixed(directory: Path) -> bool:
        previews = None
        for path in directory.iterdir():
            if path.is_dir() and not path.is_symlink():
                if mixed(path):
                    return True
            elif path.suffix.lower() in _IMAGE_EXTS and path.is_file():
                if previews is None:
                    previews = verified_render_images(
                        directory, word, sources=sources,
                        cfg=cfg or PdfRenderConfig(),
                    )
                if path.name not in previews:
                    return True
        return False

    return mixed(image_dir)


class Pipeline:
    """核心编排器"""

    def __init__(self, config: PipelineConfig) -> None:
        self._config = config
        self._ocr_engine: OCREngine | None = None
        self._engine_manager: EngineManager | None = None
        self._refiner: LLMRefiner | None = None
        self._llm_semaphore: asyncio.Semaphore | None = None
        # 多文档共享 Pipeline 时，限制前置模型 worker 的同时驻留数量。
        self._canvas_lock = asyncio.Lock()

    @property
    def config(self) -> PipelineConfig:
        """默认 PipelineConfig，供上游合成请求级 Config 时读取。"""
        return self._config

    def set_ocr_engine(self, engine: OCREngine) -> None:
        """注入 OCR 引擎（允许外部传入 mock，测试用）"""
        self._ocr_engine = engine

    @property
    def engine_manager(self) -> EngineManager | None:
        """引擎管理器实例（只读，供路由层查询状态 / 触发预热）。"""
        return self._engine_manager

    def set_engine_manager(self, manager: EngineManager) -> None:
        """注入引擎管理器（生产环境使用，支持按需切换）"""
        self._engine_manager = manager

    def set_refiner(self, refiner: LLMRefiner) -> None:
        """注入 LLM 精修器（允许外部传入 mock）"""
        self._refiner = refiner

    def set_llm_semaphore(self, semaphore: asyncio.Semaphore) -> None:
        """注入全局 LLM 并发信号量（由 app.py 从 PipelineScheduler 传入）。

        必须在 initialize() 之前调用，否则默认 refiner 不受信号量保护。
        """
        self._llm_semaphore = semaphore

    @contextlib.asynccontextmanager
    async def _task_profiler(
        self, output_dir: Path, *, private: bool = False,
    ) -> AsyncIterator[tuple[Profiler, bool]]:
        """进入根任务时创建 Profiler，嵌套调用时复用上层 Profiler。

        - 若当前 context 已有非 Null profiler（嵌套调用）→ 直接复用
        - 否则（根调用）→ 创建 + 绑定 contextvar + 退出时导出 profile.json

        返回 `(profiler, is_root)`，is_root 给调用方判断是否需要做只在根
        执行的动作（目前只有 profile.json 导出，由本方法自己处理）。
        """
        if private:
            private_profiler = NullProfiler()
            token = set_current_profiler(private_profiler)
            try:
                yield private_profiler, True
            finally:
                reset_current_profiler(token)
            return
        existing = current_profiler()
        if not isinstance(existing, NullProfiler):
            yield existing, False
            return

        profiler = create_profiler(enable=self._config.profiling_enable)
        token = set_current_profiler(profiler)
        try:
            yield profiler, True
        finally:
            reset_current_profiler(token)
            if isinstance(profiler, MemoryProfiler):
                await self._export_profile(profiler, output_dir)

    async def _export_profile(
        self,
        profiler: MemoryProfiler,
        output_dir: Path,
    ) -> None:
        """落盘 profile.json + 打印扁平化汇总表到日志。"""
        configured = self._config.profiling_output_path
        out_path = (
            Path(configured) if configured
            else output_dir / "profile.json"
        )
        try:
            await _finish_before_cancel(
                asyncio.to_thread(profiler.export_json, out_path),
            )
            table = profiler.export_summary_table()
            if table:
                logger.info(
                    "Pipeline profile → %s\n%s", out_path, table,
                )
        except Exception:
            logger.warning(
                "导出 profile.json 失败: %s", out_path, exc_info=True,
            )

    async def _save_debug(
        self,
        output_dir: Path,
        name: str,
        content: str,
    ) -> None:
        """将中间结果写入 output_dir/debug/{name}（受 debug 开关控制）"""
        if not self._config.debug:
            return
        policy = current_egress_policy()
        if policy is not None and policy.pii_enabled and name != "rate_controller.json":
            # 正文尚可能含未检出的实体，不能把调试文件当成脱敏交付物。
            return
        debug_dir = output_dir / "debug"
        debug_dir.mkdir(parents=True, exist_ok=True)
        target = debug_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(target, "w", encoding="utf-8") as f:
            await f.write(display_aliases(content))

    def _create_refiner(self, llm_cfg: LLMConfig) -> BaseLLMRefiner:
        """根据 provider 创建对应的 LLM 精修器，并注入全局限流 semaphore。"""
        if llm_cfg.provider == "local":
            from docrestore.llm.local import LocalLLMRefiner

            return LocalLLMRefiner(llm_cfg, semaphore=self._llm_semaphore)
        return CloudLLMRefiner(llm_cfg, semaphore=self._llm_semaphore)

    async def initialize(self) -> None:
        """创建并初始化 OCR 引擎 + LLM 精修器

        当 EngineManager 已注入时，OCR 引擎延迟到首次任务时按需创建。
        """
        if self._engine_manager is None:
            # 无 EngineManager → 传统模式（测试或直接注入）
            if self._ocr_engine is None:
                from docrestore.ocr.router import create_engine
                self._ocr_engine = create_engine(
                    model=self._config.ocr.model,
                    config=self._config.ocr,
                )
            await self._ocr_engine.initialize()

        # 只要配置了 model 就预建 refiner —— 它是"LLM 客户端能力"，PII 实体
        # 检测 / 代码头脱敏也复用它，不受 enable_refine 影响。是否做精修的策略
        # 开关在 `_get_refiner(for_refine=True)` 里判 enable_refine，不在这里拦。
        if self._refiner is None and self._config.llm.model:
            self._refiner = self._create_refiner(self._config.llm)

    async def _ingest_pptx(
        self, image_dir: Path, output_dir: Path, pptxs: list[Path],
    ) -> list[PipelineResult]:
        """摄取入口 PPTX 直解析（#6）：根层 *.pptx → document.md + images/。

        - 单 PPTX → 输出到 output_dir 根（doc_dir=""）；
        - 多 PPTX → 各输出到 ``output_dir/{safe_stem}/``（一个 PPTX 一个结果）。

        PPTX 是结构化输入，直接用 python-pptx 解析，不进入 OCR、不持 gpu_lock。
        损坏 / 依赖缺失 PPTX 转占位失败结果，交 TaskManager 聚合部分失败。
        """
        from docrestore.pipeline.render import document_stems, pptx_to_markdown

        if not pptxs:
            return []

        # process_tree 的公开入口也做自防御：调用方若绕过 API 闸口混入图片/PDF，
        # 这里 fail-fast，避免静默忽略其它输入。
        has_pdf = bool(await asyncio.to_thread(_scan_pdfs, image_dir))
        # 忽略本流程自产的幻灯片渲染图，
        # 否则 resume 二次运行会把上一轮 *_slide_NNNN.png 误判成混合输入（docs §8.3）。
        has_images = await asyncio.to_thread(
            has_foreign_images, image_dir, "slide", self._config.pdf,
        )
        if has_pdf or has_images:
            msg = "PPTX 输入不能与图片或 PDF 混合"
            raise ValueError(msg)

        single = len(pptxs) == 1
        results: list[PipelineResult] = []
        for pptx, stem in document_stems(pptxs):
            doc_dir = "" if single else stem
            out_dir = output_dir if single else output_dir / stem
            try:
                # 取消协程不会终止写线程。等同一分册的正文、附件和原件绑定都退出。
                parsed = await _finish_before_cancel(asyncio.to_thread(
                    pptx_to_markdown, pptx, out_dir, safe_stem=stem,
                ))
            except Exception as exc:
                logger.warning(
                    "PPTX 解析失败（记为部分失败）: %s: %s",
                    pptx.name, exc, exc_info=exc,
                )
                results.append(
                    PipelineResult(
                        output_path=out_dir / "document.md",
                        markdown="",
                        doc_title=stem,
                        doc_dir=doc_dir,
                        error=f"{type(exc).__name__}: {str(exc)[:200]}",
                    ),
                )
                continue
            # 渲染每页幻灯片到 image_dir（单 PPTX 落根、多 PPTX 落 {stem}/），供左侧
            # 「原文件」预览逐页对比；渲染 fail-closed 不阻断 Markdown（docs §8）。
            slides_out = image_dir if single else image_dir / stem
            previews = await self._render_pptx_slides(
                pptx, slides_out, stem, parsed,
                alternate_dir=image_dir / stem if single else image_dir,
            )
            results.append(
                PipelineResult(
                    output_path=parsed.output_path,
                    markdown=parsed.markdown,
                    doc_title=parsed.title,
                    doc_dir=doc_dir,
                    preview_pages=previews,
                    page_keys={
                        preview_key(f"{stem}_slide_{idx:04d}.png")
                        for idx in range(1, max(1, parsed.slide_count) + 1)
                    },
                    warnings=(
                        [] if previews else [PipelineWarning("pptx_slides_unavailable")]
                    ),
                ),
            )
        return results

    async def _render_pptx_slides(
        self, pptx: Path, slides_out: Path, stem: str, parsed: PptxIngestResult,
        *, alternate_dir: Path,
    ) -> dict[str, str]:
        """渲染 PPTX 每页幻灯片到 ``slides_out``（供左侧原文件预览），**fail-closed**。

        渲染图命名 ``{stem}_slide_NNNN.png``，与 page marker 对齐（docs §8.2）。soffice
        不可用 / 转换失败 / 意外异常都只降级：记 ``pptx_slides_unavailable`` warning +
        日志留痕（含 traceback），**绝不阻断**已产出的 Markdown——预览是增强项，不该让
        整篇失败。成功时返回逐页预览摘要，空映射表示预览不可用。
        """
        from docrestore.pipeline.render import (
            PptxSlideRenderUnavailable,
            render_pptx_to_dir,
        )

        try:
            result = await _finish_before_cancel(asyncio.to_thread(
                render_pptx_to_dir,
                pptx, slides_out, cfg=self._config.pdf, name_prefix=f"{stem}_",
                source_sha256=parsed.source_sha256,
                alternate_dir=alternate_dir,
            ))
            expected = [
                f"{stem}_slide_{i:04d}.png" for i in range(1, parsed.slide_count + 1)
            ]
            original = await asyncio.to_thread(_file_sha256, pptx)
            if (not expected or result.source_pages != parsed.slide_count
                    or [name for name, _ in result.pages] != expected
                    or original != parsed.source_sha256):
                raise PptxSlideRenderUnavailable("预览与正文的原件或页序不一致")
        except PptxSlideRenderUnavailable as exc:
            logger.warning(
                "PPTX 幻灯片预览不可用（降级，左侧无预览）: %s: %s", pptx.name, exc,
            )
            return {}
        except Exception:  # noqa: BLE001 — 预览渲染绝不阻断主 Markdown 产出，降级并留痕
            logger.warning(
                "PPTX 幻灯片预览渲染异常（降级，左侧无预览）: %s",
                pptx.name, exc_info=True,
            )
            return {}
        return result.preview_pages

    async def _expand_pdfs(
        self, image_dir: Path, *, private: bool = False,
    ) -> tuple[list[PipelineResult], dict[Path, PdfRenderResult]]:
        """摄取入口 PDF 展开（Epic A）：image_dir 根层 *.pdf 逐页渲染成 PNG。

        - 单 PDF → 渲染到 image_dir 根（命中 process_many 快路）；
        - 多 PDF → 各渲染到 ``{safe_stem}/`` 子目录（多文档分支，一个 PDF 一个结果）。

        统一 ``{safe_stem}_`` 命名前缀保 basename 全局唯一（净化后撞名加后缀去重）。
        渲染纯 CPU/IO，用 ``asyncio.to_thread`` 包裹、不持 gpu_lock。坏 / 加密 PDF
        转占位失败结果返回，交 process_tree 合入 results（复用部分失败聚合）。
        """
        if not self._config.pdf.enable:
            return [], {}

        from docrestore.pipeline.render import document_stems, render_pdf_to_dir

        pdfs = await asyncio.to_thread(_scan_pdfs, image_dir)
        if not pdfs:
            return [], {}

        cfg = self._config.pdf
        single = len(pdfs) == 1
        failures: list[PipelineResult] = []
        renders: dict[Path, PdfRenderResult] = {}
        for pdf, stem in document_stems(pdfs):
            out_dir = image_dir if single else image_dir / stem
            doc_key = "" if single else stem
            cancelled = threading.Event()
            try:
                operation = asyncio.to_thread(
                    render_pdf_to_dir,
                    pdf,
                    out_dir,
                    cfg=cfg,
                    name_prefix=f"{stem}_",
                    cancelled=cancelled,
                    preserve_inputs=True,
                    alternate_dir=image_dir / stem if single else image_dir,
                )
                render = (
                    await _finish_before_cancel(operation, on_cancel=cancelled.set)
                    if private else await operation
                )
                if not render.rendered:
                    raise ValueError("PDF 未成功渲染任何页面")
            except asyncio.CancelledError:
                cancelled.set()
                raise
            except Exception as exc:
                if private:
                    logger.warning("PDF 渲染失败（记为部分失败）")
                    failure_message = "PDF 渲染失败（pdf_render_failed）"
                else:
                    logger.warning(
                        "PDF 渲染失败（记为部分失败）: %s: %s",
                        pdf.name, exc, exc_info=exc,
                    )
                    failure_message = f"{type(exc).__name__}: {str(exc)[:200]}"
                failures.append(
                    PipelineResult(
                        output_path=out_dir / "document.md",
                        markdown="",
                        doc_dir=doc_key,
                        error=failure_message,
                    ),
                )
                continue
            renders[out_dir] = render
        return failures, renders

    async def process_tree(
        self,
        image_dir: Path,
        output_dir: Path,
        on_progress: Callable[[TaskProgress], None]
        | None = None,
        llm: LLMConfig | None = None,
        gpu_lock: asyncio.Lock | None = None,
        pii: PIIConfig | None = None,
        ocr: OCRConfig | None = None,
        code: CodeRestoreConfig | None = None,
        ppt: PowerPointRestoreConfig | None = None,
    ) -> list[PipelineResult]:
        """统一入口：处理叶子目录，或多子目录 → warmup cold start 并发。

        - 输入目录本身含图片 → 直接 `process_many()`（单文档）
        - 含多个子目录 → 按页数降序，最长子目录先串行 warmup（让
          `RateController` 完成冷启动采样），再并发剩余子目录
        - 返回 `list[PipelineResult]`，每个子目录一份（单目录 list 长度 1）
        """
        private = (pii or self._config.pii).enable
        if private:
            await asyncio.to_thread(validate_private_output_tree, output_dir)
        pptxs = await asyncio.to_thread(_scan_pptx, image_dir)
        if private and pptxs:
            raise ValueError("PPTX 直解析尚不支持对正文、插图和预览执行隐私脱敏")
        async with self._task_profiler(output_dir, private=private) as (
            profiler, _is_root,
        ):
            with profiler.stage(
                "pipeline.total",
                image_dir=str(image_dir),
                mode="tree",
            ):
                # #6：PPTX 输入是结构化源，直接解析为 Markdown + images/，不进入 OCR。
                # 单 PPTX 落 output_dir 根，多 PPTX 分子目录；部分失败按
                # PipelineResult.error 交 TaskManager 聚合。
                pptx_results = await self._ingest_pptx(image_dir, output_dir, pptxs)
                if pptx_results:
                    return pptx_results

                # Epic A：PDF 输入 → 逐页 PNG 展开（摄取入口，未持 gpu_lock）。
                # 单 PDF 落根命中 process_many 快路，多 PDF 分子目录走多文档分支；
                # 坏 PDF 转占位失败结果，合入返回供 TaskManager 聚合。
                pdf_failures, renders = await self._expand_pdfs(
                    image_dir, private=private,
                )

                leaf_dirs = (
                    list(renders) if renders or pdf_failures
                    else await asyncio.to_thread(find_image_dirs, image_dir)
                )
                if not leaf_dirs:
                    if pdf_failures:
                        return pdf_failures  # 全部 PDF 渲染失败 → task FAILED
                    msg = "未找到图片文件" + ("" if private else f": {image_dir}")
                    raise FileNotFoundError(msg)

                # 任务级覆盖（排除清单 + 用户裁剪框，key 相对根 image_dir）：
                # 必须在根入口解析为绝对路径后整体下传（叶子层解析会失配）；
                # 剩余图为空的叶子目录整个跳过
                overrides = ImageOverrides.resolve(
                    image_dir, ocr or self._config.ocr,
                )
                if renders:
                    overrides = await asyncio.to_thread(
                        overrides.with_renders, image_dir, renders,
                    )
                if overrides.exclude:
                    leaf_dirs = await _filter_excluded_leaves(
                        leaf_dirs, overrides,
                    )
                    if not leaf_dirs:
                        msg = "图片已全部被排除" + ("" if private else f": {image_dir}")
                        raise FileNotFoundError(msg)

                code_cfg = code if code is not None else self._config.code

                # 单目录：直接委托 process_many（无需 warmup）
                if len(leaf_dirs) == 1 and leaf_dirs[0] == image_dir:
                    result = await self.process_many(
                        image_dir, output_dir, on_progress,
                        llm, gpu_lock, pii, ocr, code=code, ppt=ppt,
                        overrides=overrides,
                    )
                    results = [result]
                else:
                    # 多子目录共享相同的分册登记和缺页处理。
                    results = await self._process_subdirs(
                        leaf_dirs, image_dir, output_dir, on_progress,
                        llm, gpu_lock, pii, ocr, code, ppt, overrides,
                    )
                changed = _attach_pdf_renders(image_dir, results, renders)
                await self._rewrite_doc_meta_for_pdf(
                    changed, output_dir, code_enabled=code_cfg.enable, private=private,
                )
                return [*results, *pdf_failures]

    async def _process_subdirs(
        self,
        leaf_dirs: list[Path],
        image_dir: Path,
        output_dir: Path,
        on_progress: Callable[[TaskProgress], None] | None,
        llm: LLMConfig | None,
        gpu_lock: asyncio.Lock | None,
        pii: PIIConfig | None,
        ocr: OCRConfig | None,
        code: CodeRestoreConfig | None,
        ppt: PowerPointRestoreConfig | None,
        overrides: ImageOverrides,
    ) -> list[PipelineResult]:
        """多子目录分支：按页数降序 warmup cold start，再并发剩余子目录。

        - leaves 按页数降序（最长子目录作 warmup 样本源最稳）
        - RateController 全局共享：warmup 期间采集 3+ 个 LLM 样本，剩余子目录读到的
          target_segment_chars() 已是解析解 L*
        - 严格"先串行 warmup → 等 cold_start_done → 再 gather 剩余"，不再 LPT
          （LPT 在 gather 下 acquire 顺序被 async IO race 污染）
        - 容错：某子目录失败不拖垮其他，异常转占位 PipelineResult；CancelledError
          不吞，外层 cancel（shutdown / 用户取消）应一路传播
        """
        leaves_sorted = sorted(
            leaf_dirs,
            key=lambda p: (-_count_images(p), str(p)),
        )
        private = (pii or self._config.pii).enable
        controller = RateController(self._config.llm)
        warmup_leaf, *rest = leaves_sorted

        warmup_task = asyncio.create_task(
            self._process_leaf(
                0, warmup_leaf, image_dir, output_dir,
                on_progress, llm, gpu_lock, pii, ocr, code, ppt,
                total=len(leaves_sorted),
                controller=controller,
                overrides=overrides,
            ),
            name="warmup-leaf-1" if private else f"warmup-leaf-{warmup_leaf.name}",
        )
        # 仅云端流式文档精修才需冷启动校准段长 L*；code/PPT/关精修/未配 model 的
        # 多目录任务不走该路径，跳过 wait_cold_start 直接并发，免白等最长 60s（#44）。
        if self._will_stream_refine(llm, code, ppt):
            try:
                await controller.wait_cold_start()
            except BaseException:
                warmup_task.cancel()
                with contextlib.suppress(
                    asyncio.CancelledError, Exception,
                ):
                    await _finish_before_cancel(warmup_task)
                _raise_leaf_termination_failure((warmup_task,))
                raise

        rest_tasks = [
            asyncio.create_task(
                self._process_leaf(
                    i + 1, leaf, image_dir, output_dir,
                    on_progress, llm, gpu_lock, pii, ocr, code, ppt,
                    total=len(leaves_sorted),
                    controller=controller,
                    overrides=overrides,
                ),
                name=f"leaf-{i + 2}" if private else f"leaf-{leaf.name}",
            )
            for i, leaf in enumerate(rest)
        ]
        leaves = (warmup_task, *rest_tasks)
        try:
            raw = await asyncio.gather(*leaves, return_exceptions=True)
        except asyncio.CancelledError:
            # gather 在所有子任务收尾后才返回取消，即使某个子任务以真实失败结束。
            _raise_leaf_termination_failure(leaves)
            raise
        leaves_in_order = [warmup_leaf, *rest]
        results: list[PipelineResult] = []
        for leaf, item in zip(leaves_in_order, raw, strict=True):
            if isinstance(item, asyncio.CancelledError):
                raise item
            if isinstance(item, BaseException):
                rel = leaf.relative_to(image_dir)
                if private:
                    logger.warning("脱敏分册处理失败（记为部分失败）")
                    error = "脱敏分册处理失败，请查看质量报告"
                    if isinstance(
                        item, (PrivateProcessingFailure, PrivateValidationFailure),
                    ):
                        error = str(item)
                    elif isinstance(item, ProcessTerminationError):
                        error = ProcessTerminationError.code
                else:
                    logger.warning(
                        "子目录 %s 处理失败（记为部分失败）: %s",
                        rel, item, exc_info=item,
                    )
                    error = f"{type(item).__name__}: {str(item)[:200]}"
                results.append(
                    PipelineResult(
                        output_path=output_dir / rel / "document.md",
                        markdown="",
                        doc_dir=str(rel),
                        error=error,
                    ),
                )
            else:
                results.append(item)
        return results

    async def _process_leaf(
        self,
        index: int,
        leaf: Path,
        image_dir: Path,
        output_dir: Path,
        on_progress: Callable[[TaskProgress], None] | None,
        llm: LLMConfig | None,
        gpu_lock: asyncio.Lock | None,
        pii: PIIConfig | None,
        ocr: OCRConfig | None,
        code: CodeRestoreConfig | None,
        ppt: PowerPointRestoreConfig | None = None,
        *,
        total: int,
        controller: RateController | None = None,
        overrides: ImageOverrides | None = None,
    ) -> PipelineResult:
        """process_tree 并行分支：处理单个叶子目录并补全 doc_dir。

        `controller` 非空时使用共享实例（warmup cold start 复用）。
        `overrides` 为根入口解析好的任务级覆盖（排除 + 用户框），必须转传——
        漏传时 _stream_pipeline 会按叶子目录重解析，根相对 key 失配静默失效。
        """
        profiler = current_profiler()
        rel = leaf.relative_to(image_dir)
        sub_output = output_dir / rel

        if (pii or self._config.pii).enable:
            logger.info("process_tree: [%d/%d]", index + 1, total)
        else:
            logger.info("process_tree: [%d/%d] %s", index + 1, total, rel)

        wrapped_progress = self._wrap_progress(
            on_progress, str(rel), index, total,
        )

        with profiler.stage(
            "pipeline.subdir",
            subdir=str(rel),
            index=index + 1,
            total=total,
        ):
            result = await self.process_many(
                leaf, sub_output, wrapped_progress,
                llm, gpu_lock, pii, ocr,
                code=code, ppt=ppt,
                controller=controller,
                overrides=overrides,
            )

        result.doc_dir = (
            str(rel / result.doc_dir) if result.doc_dir else str(rel)
        )
        return result

    @staticmethod
    def _wrap_progress(
        on_progress: Callable[[TaskProgress], None] | None,
        dir_label: str,
        dir_index: int,
        dir_total: int,
    ) -> Callable[[TaskProgress], None] | None:
        """包装进度回调：标记 subtask + 附加 message 前缀。

        - `p.subtask = dir_label`：前端按该字段分轨渲染每个子目录进度条
        - message 前缀保留，供 CLI / 非结构化客户端阅读
        """
        if on_progress is None:
            return None

        def wrapped(p: TaskProgress) -> None:
            p.subtask = dir_label
            p.message = (
                f"[{dir_index + 1}/{dir_total} {dir_label}] "
                f"{p.message}"
            )
            on_progress(p)

        return wrapped

    async def process_many(  # noqa: C901
        self,
        image_dir: Path,
        output_dir: Path,
        on_progress: Callable[[TaskProgress], None]
        | None = None,
        llm: LLMConfig | None = None,
        gpu_lock: asyncio.Lock | None = None,
        pii: PIIConfig | None = None,
        ocr: OCRConfig | None = None,
        code: CodeRestoreConfig | None = None,
        ppt: PowerPointRestoreConfig | None = None,
        controller: RateController | None = None,
        overrides: ImageOverrides | None = None,
    ) -> PipelineResult:
        """单文档流式处理：OCR Producer + Stream Processor。

        OCR 边产出，LLM 边消费；RateController 运行时自适应段长。
        一个目录视为一篇文档（不做 LLM 文档聚合拆分）。

        `controller` 非空时跨 process_many 调用共享（process_tree 并行分支
        warmup cold start 使用），否则本次内部临时创建。

        `exclude_abs` 为任务级排除图的绝对路径集合（process_tree 在根目录
        解析后下传）；为 None 时按 ocr 配置对本目录自行解析（直调场景）。
        """
        from docrestore.pipeline.render import is_pdf_rendered_dir

        pii_cfg = pii or self._config.pii
        code_enabled = (code or self._config.code).enable
        ppt_enabled = (ppt or self._config.ppt).enable
        document_mode = not (code_enabled or ppt_enabled)
        screen_document = document_mode and not is_pdf_rendered_dir(image_dir)
        private_content = pii_cfg.enable
        if pii_cfg.enable:
            await asyncio.to_thread(validate_private_output_tree, output_dir)
            if code_enabled:
                await asyncio.to_thread(validate_private_code_leaf, output_dir)
            else:
                await asyncio.to_thread(validate_private_photo_leaf, output_dir)
        async with self._task_profiler(output_dir, private=pii_cfg.enable) as (
            profiler, is_root,
        ):
            root_stage = profiler.stage(
                "pipeline.total",
                image_dir=str(image_dir),
                mode="many",
            ) if is_root else contextlib.nullcontext()
            with root_stage:
                # 出云闸口（#67）：每个 leaf 在此安装任务级出云策略（ContextVar
                # task-local，process_tree 并发子目录互不串味）；guard 据请求级
                # pii_cfg 建一次，block_cloud/lexicon 由三模式就绪后 update。
                egress_guard = (
                    PIIGuard(pii_cfg) if pii_cfg.enable else None
                )
                policy = CloudEgressPolicy(
                    guard=egress_guard, pii_enabled=pii_cfg.enable,
                    document_mode=not code_enabled,
                    code_mode_scoped=code_enabled and pii_cfg.enable,
                )
                ocr_effective = _ocr_config_for_mode(
                    code_enabled=code_enabled, ppt_enabled=ppt_enabled,
                    ocr=ocr, default_ocr=self._config.ocr,
                )
                if screen_document or private_content:
                    pending = QualityReport(include_document_excerpts=False)
                    await pending.add(QualityIssue(
                        stage="ocr", severity="error",
                        code=("ppvl.audit_pending" if screen_document
                              else "privacy.processing_pending"),
                        message=("本轮 PP/VL 核验尚未完成" if screen_document
                                 else "本轮脱敏处理尚未完成"),
                    ))
                    await _finish_before_cancel(
                        pending.dump_to_file(output_dir / ".quality_report.json"),
                    )
                # 当前版面和坐标引用的生命周期属于整次文档运行，早于任何前置识别。
                await _finish_before_cancel(asyncio.to_thread(
                    _reset_geometry_run_state, output_dir,
                    pending_report=screen_document or private_content,
                    authoritative=(
                        screen_document or code_enabled
                        or _engine_provides_geometry(ocr_effective or self._config.ocr)
                    ),
                ))
                if screen_document:
                    from docrestore.pipeline.canvas_ocr import validate_canvas_request

                    validate_canvas_request(ocr_effective or self._config.ocr)
                document_refiner = self._get_refiner(llm) if document_mode else None
                local_document = document_mode and document_refiner is None
                if pii_cfg.enable:
                    await _finish_before_cancel(asyncio.to_thread(
                        _clear_unchecked_document_dumps, output_dir,
                    ))
                refs_config = None if local_document else pii_cfg
                if private_content:
                    await _finish_before_cancel(asyncio.to_thread(
                        output_dir.mkdir, parents=True, exist_ok=True,
                    ))
                with (
                    alias_scope(refs_config), egress_scope(policy),
                    document_work_directory(
                        output_dir, private_canvas=private_content,
                    ) as work,
                    private_ocr_write_scope(private_content, workspace=work),
                ):
                    try:
                        result = await self._stream_pipeline(
                            image_dir, work, on_progress,
                            llm, gpu_lock, pii, ocr_effective, code, ppt, controller,
                            overrides, local_document=local_document,
                            document_refiner=document_refiner,
                            screen_document=screen_document,
                            llm_cache_root=output_dir,
                        )
                        if private_content:
                            review = active_layout_review()
                            if (review is not None and review.mode == "interactive"
                                    and not review.applied):
                                raise PrivateProcessingFailure(
                                    "pii_layout_review_invalid",
                                )
                            await publish_private_document(
                                work, output_dir, screen_document=screen_document,
                                code_enabled=code_enabled,
                                code_incomplete=result.entity_check_incomplete,
                            )
                            result.output_path = output_dir / "document.md"
                            published_images = []
                            for region in result.images:
                                if region.cropped_path is None:
                                    continue
                                image = output_dir / region.cropped_path
                                if not image.is_file():
                                    raise PrivateProcessingFailure(
                                        "image_delivery_failed",
                                    )
                                published_images.append(
                                    replace(region, cropped_path=image),
                                )
                            result.images = published_images
                    except Exception as exc:
                        if private_content:
                            from docrestore.pipeline.canvas_ocr import (
                                CanvasCommandError,
                            )

                            safe_error: Exception
                            if isinstance(exc, (
                                CanvasCommandError, PrivateProcessingFailure,
                                ProcessTerminationError,
                            )):
                                safe_error = exc
                            elif isinstance(exc, ValueError):
                                safe_error = PrivateValidationFailure()
                            else:
                                safe_error = PrivateProcessingFailure("pipeline_failed")
                            try:
                                await _finish_before_cancel(_publish_private_failure(
                                    output_dir, safe_error,
                                    screen_document=screen_document,
                                ))
                            except (asyncio.CancelledError, Exception):
                                if not isinstance(safe_error, ProcessTerminationError):
                                    raise
                                logger.error("无法确认写者终止，发布失败诊断时发生中断")
                            raise safe_error from None
                        raise
                    return result

    async def _scan_task_images(
        self,
        image_dir: Path,
        overrides: ImageOverrides,
    ) -> list[Path]:
        """扫描输入图并应用任务级排除清单；剩余为空抛 FileNotFoundError。"""
        images = await asyncio.to_thread(overrides.selected, image_dir)
        if not images:
            msg = f"未找到图片文件: {image_dir}"
            raise FileNotFoundError(msg)
        from docrestore.source_formats import validate_single_page_images

        await asyncio.to_thread(validate_single_page_images, images)
        return images

    async def _stream_pipeline(  # noqa: C901 — 按模式协调预处理、OCR 和最终核验。
        self,
        image_dir: Path,
        output_dir: Path,
        on_progress: Callable[[TaskProgress], None] | None,
        llm: LLMConfig | None,
        gpu_lock: asyncio.Lock | None,
        pii: PIIConfig | None,
        ocr_effective: OCRConfig | None,
        code: CodeRestoreConfig | None,
        ppt: PowerPointRestoreConfig | None,
        controller: RateController | None,
        overrides: ImageOverrides | None = None,
        *,
        local_document: bool,
        document_refiner: LLMRefiner | None,
        screen_document: bool,
        llm_cache_root: Path,
    ) -> PipelineResult:
        """process_many 的实际实现：启动 OCR Producer + Stream Processor。"""
        await _finish_before_cancel(asyncio.to_thread(
            output_dir.mkdir, parents=True, exist_ok=True,
        ))

        def _report(
            stage: str,
            current: int,
            total: int,
            message: str = "",
            *,
            message_key: str = "",
            message_params: dict[str, str] | None = None,
        ) -> None:
            if on_progress is not None:
                percent = (
                    (current / total * 100) if total > 0 else 0
                )
                on_progress(TaskProgress(
                    stage=stage, current=current, total=total,
                    percent=round(percent, 1), message=message,
                    message_key=message_key,
                    message_params=dict(message_params or {}),
                ))

        # 任务级覆盖归一：process_tree 链路已在根目录解析并下传；
        # process_many 直调（本目录即根）按本目录解析
        if overrides is None:
            overrides = ImageOverrides.resolve(
                image_dir, ocr_effective or self._config.ocr,
            )
        images = await self._scan_task_images(image_dir, overrides)
        if self._engine_manager is None and self._ocr_engine is None:
            msg = "OCR 引擎未初始化"
            raise RuntimeError(msg)

        if controller is None:
            controller = RateController(self._config.llm)

        page_queue: asyncio.Queue[PageOCR | None] = asyncio.Queue()
        pages_ref: list[PageOCR] = []
        # #96：本任务 ensure() 时刻捕获的引擎降级原因（生产者同步写入）。绝不读共享
        # live 标志——并发混模式任务会互改全局 degraded_reason，造成误报/漏报。
        degraded_sink: list[str] = []
        pii_cfg = pii or self._config.pii

        # 质量报告收集：每阶段的异常信号汇总到 .quality_report.json
        references = PageReferences(private=pii_cfg.enable,
                                    page_names=(image.name for image in images))
        policy = current_egress_policy()
        if policy is not None and policy.document_mode and pii_cfg.enable:
            policy.guard = PIIGuard(pii_cfg, reference_ranges=references.request_ranges)
        quality = QualityReport(
            include_document_excerpts=not pii_cfg.enable,
            page_key=references.page_key if pii_cfg.enable else None,
        )

        # 请求级 code 覆盖优先；为 None 时回退到 pipeline 启动配置。
        code_cfg = code if code is not None else self._config.code
        # PPT 模式同理（与 code 互斥，由 API 层校验）。
        ppt_cfg = ppt if ppt is not None else self._config.ppt
        preserve_pdf_pages = (
            not screen_document and not code_cfg.enable and not ppt_cfg.enable
        )
        if preserve_pdf_pages and len(images) > 1:
            await quality.add(QualityIssue(
                stage="merger", code="merger.pdf_source_pages_preserved",
                severity="info",
                message="PDF 渲染目录按自然分页保留；跨页重拍请核对来源",
                metadata={"count": len(images)},
            ))

        canvas_run = None
        canvas_audit_supported = False
        if screen_document:
            from docrestore.pipeline.canvas_ocr import (
                prepare_canvas,
                supports_ppvl_audit,
            )

            canvas_ocr_cfg = ocr_effective or self._config.ocr
            canvas_audit_supported = supports_ppvl_audit(canvas_ocr_cfg)

            def report_canvas_progress(current: int, total: int) -> None:
                _report(
                    "preprocess", current, total,
                    f"画布和 PP 版面识别 {current}/{total}",
                    message_key="progress.canvasPreprocess",
                    message_params={"current": str(current), "total": str(total)},
                )

            report_canvas_progress(0, len(images))
            async with self._canvas_lock:
                canvas_run = await prepare_canvas(
                    images, output_dir, self._config.canvas_ocr, canvas_ocr_cfg,
                    gpu_lock, self._engine_manager,
                    auto_crop=(self._config.content_crop.enable
                               and canvas_ocr_cfg.enable_content_crop),
                    manual_boxes={image.name: overrides.crop_boxes[image]
                                  for image in images if image in overrides.crop_boxes},
                    on_progress=report_canvas_progress,
                )

        # 预处理可能失败；只在启动生产者前订阅并在消费者退出时撤销。
        llm_cfg_for_breaker = llm if llm is not None else self._config.llm
        unsub_breaker = await self._subscribe_breaker(
            llm_cfg_for_breaker.model,
            llm_cfg_for_breaker.api_base,
            _report,
        )

        ocr_task = asyncio.create_task(
            self._ocr_producer(
                images, output_dir, gpu_lock, page_queue,
                pages_ref, controller, _report, ocr_effective, pii_cfg,
                degraded_sink=degraded_sink,
                quality=quality, ppt=ppt_cfg,
                local_document=local_document,
                references=(references if references.private and not code_cfg.enable
                            else None),
                content_crop=self._config.content_crop,
                clean_screen_navigation=screen_document,
                preserve_page_boundaries=preserve_pdf_pages,
                overrides=overrides,
                input_geometry_references=code_cfg.enable,
                prepared_inputs=canvas_run.inputs if canvas_run else None,
                canvas_run=(
                    canvas_run if self._config.canvas_ocr.auto_correct
                    and canvas_audit_supported else None
                ),
                review_source_hashes=(
                    canvas_run.source_hashes
                    if canvas_run is not None and active_layout_review() is not None
                    else None
                ),
            ),
            name="ocr-producer" if pii_cfg.enable else f"ocr-producer-{image_dir.name}",
        )
        try:
            if code_cfg.enable:
                # AGE-8 代码模式：跳过 LLM 流式精修，OCR 收齐后跑 ide_layout
                # → ide_meta_extract → code_assembly → group_into_files →
                # render_code_files，按需 LLM 字符级修正每个 SourceFile
                result = await self._code_pipeline(
                    page_queue, pages_ref, output_dir,
                    llm, pii_cfg, _report, ocr_effective, code_cfg,
                    quality=quality, gpu_lock=gpu_lock,
                )
            elif ppt_cfg.enable:
                # PPT 模式：透视矫正在 producer 逐页完成，本分支逐页出队
                # → 按页精修（开关开时）→ 单页保序组装 document.md（不跨页去重）
                result = await self._ppt_pipeline(
                    page_queue, output_dir, _report,
                    llm=llm, total=len(images), pii_cfg=pii_cfg,
                    quality=quality, references=references,
                    llm_cache_root=llm_cache_root,
                )
            else:
                result = await self._stream_process(
                    page_queue, pages_ref, output_dir,
                    llm, gpu_lock, pii_cfg, controller, _report,
                    quality=quality, references=references, refiner=document_refiner,
                    llm_cache_root=llm_cache_root,
                )
        except BaseException as exc:
            # 消费者异常/取消 → 立即取消仍在跑的 OCR 生产者，避免它把剩余图全部
            # OCR 完才结束（持 gpu_lock 阻塞 shutdown / 遗弃任务 + GPU 空转）；
            # 吞掉其 CancelledError 等清理异常，保留消费者原异常向上抛。
            producer_failed = await self._cancel_producer_log_real(
                ocr_task, private=pii_cfg.enable,
            )
            if (pii_cfg.enable and producer_failed
                    and not isinstance(exc, asyncio.CancelledError)):
                producer_error = ocr_task.exception()
                if isinstance(producer_error, PrivateProcessingFailure):
                    raise producer_error from None
                raise PrivateProcessingFailure("ocr_failed") from None
            raise
        finally:
            unsub_breaker()
        # 成功路径：生产者已在自身 finally put(None) 收尾、随即结束；这里 await
        # 让其真实异常（如某页 OCR 失败）浮现为任务失败，而非静默产出截断文档。
        try:
            await ocr_task
        except (PrivateProcessingFailure, ProcessTerminationError):
            raise
        except Exception:
            if pii_cfg.enable:
                raise PrivateProcessingFailure("ocr_failed") from None
            raise

        if canvas_run is not None:
            from docrestore.pipeline.canvas_ocr import (
                audit_canvas,
                verify_canvas_inputs,
            )

            if canvas_audit_supported:
                _report("render", 0, 1, "核验 PP、VL 与成稿...")
                review = await audit_canvas(
                    canvas_run, output_dir, self._config.canvas_ocr,
                )
            else:
                await asyncio.to_thread(verify_canvas_inputs, canvas_run)
                review = None
            if pii_cfg.enable:
                await _finish_before_cancel(asyncio.to_thread(
                    project_private_layout, canvas_run, output_dir,
                ))
            if review is None:
                await quality.add(QualityIssue(
                    stage="ocr", code="ppvl.audit_unavailable", severity="warn",
                    message="所选 OCR 不支持 PP/VL 纠错与成稿核验，结果尚未经该核验",
                ))
                result.warnings.append(PipelineWarning("ppvl_audit_unavailable"))
            else:
                details = {} if pii_cfg.enable else {
                    "report_path": str(review.report.relative_to(output_dir.resolve())),
                }
                await quality.add(QualityIssue(
                    stage="ocr", code="ppvl.audit",
                    severity="warn" if review.remaining else "info",
                    message=(
                        f"PP/VL 纠错 {review.corrected} 处；"
                        f"待复核 {review.remaining} 条，分为 {review.groups} 组"
                    ),
                    metadata={"initial": review.initial, "resolved": review.resolved,
                              "remaining": review.remaining, "groups": review.groups,
                              "corrected": review.corrected,
                              "unretained": review.unretained, **details},
                ))
                if review.remaining:
                    result.warnings.append(PipelineWarning(
                        "ppvl_review_required",
                        {"count": review.remaining, "groups": review.groups},
                    ))

        if not code_cfg.enable:
            result.page_keys = {preview_key(page.image_path.name) for page in pages_ref}
        if pii_cfg.enable:
            if not code_cfg.enable:
                result.images = references.published_regions(pages_ref)
            if result.entity_check_incomplete:
                # 核验后再附交付说明，避免将它送入模型或当作来源正文。
                if code_cfg.enable:
                    result.markdown = await _finish_before_cancel(
                        _write_incomplete_code_notice(result.output_path),
                    )
                else:
                    result.output_path, result.markdown = await _finish_before_cancel(
                        Renderer.write_markdown(
                            with_entity_check_notice(result.markdown, incomplete=True),
                            output_dir,
                            page_names=set(references.source_names.values()),
                        ),
                    )
                await quality.add(QualityIssue(
                    stage="privacy", code="privacy.entity_check_incomplete",
                    severity="warn",
                    message="实体脱敏检查未完成，部分遮盖稿已在正文标注",
                ))

        for page_number, missing in references.missing_crop_counts():
            await quality.add(QualityIssue(
                stage="render", severity="warn", code="render.source_image_missing",
                message=f"第 {page_number} 页的 {missing} 个已引用源插图文件缺失",
                metadata={"page_number": page_number, "count": missing},
            ))

        # 写质量报告（只读操作，放在 finally 外，shutdown 异常时不写）
        try:
            await _finish_before_cancel(quality.dump_to_file(
                output_dir / ".quality_report.json",
                incomplete_code=(
                    pii_cfg.enable and code_cfg.enable
                    and result.entity_check_incomplete
                ),
            ))
        except OSError:
            if canvas_run is not None:
                raise
            if pii_cfg.enable:
                logger.warning("质量报告写入失败")
            else:
                logger.warning(
                    "质量报告写入失败 (path=%s)",
                    output_dir / ".quality_report.json",
                    exc_info=True,
                )
        # #96：VL 退本地推理降级，所有模式（doc/ppt/code）统一在此挂任务级 warning，让
        # "请求 VL 实际跑本地"在文档结果侧也可见。原因码由生产者在本任务 ensure() 时刻
        # 同步捕获（degraded_sink），不读共享 live 标志，避免并发任务互相污染。
        # 无降级时返回空列表，extend 为 no-op（不加分支）。
        captured_reason = degraded_sink[0] if degraded_sink else ""
        result.warnings = [
            *result.warnings, *self._engine_degraded_warnings(captured_reason),
        ]
        if any(issue.code == "llm.repeat_review_skipped" for issue in quality.issues):
            result.warnings.append(PipelineWarning("repeat_review_skipped"))
        elif any(issue.code in {"cleaner.repeat_review", "code.line.repeat_review"}
                 for issue in quality.issues):
            result.warnings.append(PipelineWarning("repeat_review_required"))
        if pii_cfg.enable and self._config.profiling_enable:
            result.warnings.append(PipelineWarning("pii_profiling_disabled"))
        render = overrides.renders.get(image_dir)
        if render:
            extra = {p.name for p in images}.difference(dict(render.pages))
            if extra:
                result.warnings.append(PipelineWarning("pdf_mixed_inputs", {
                    "count": len(extra),
                }))
        # JSON 导出 #5：doc/ppt 落文档语义 sidecar（代码模式内部跳过，不产 JSON）。
        # 此刻 warnings 已含引擎降级项，从最终 result 取 gaps/脱敏/warnings 落盘。
        await _finish_before_cancel(self._write_doc_meta_sidecar(
            output_dir, result, code_enabled=code_cfg.enable, private=pii_cfg.enable,
        ))
        if render and not (pii_cfg.enable or code_cfg.enable or result.error):
            await _finish_before_cancel(asyncio.to_thread(
                _bind_pdf_result, render, image_dir, pages_ref, output_dir,
            ))
        return result

    @staticmethod
    async def _cancel_producer_log_real(
        ocr_task: asyncio.Task[None],
        *, private: bool = False,
    ) -> bool:
        """取消并 await OCR 生产者，记录其真实异常（避免被消费者异常掩盖）。

        消费者异常（如「OCR producer 未产出任何页」）往往是生产者首图异常的
        二次结果；旧实现 ``suppress(Exception)`` 把根因吞掉，难以排障。此处取消
        后 await，对 ``CancelledError`` 静默、对真实异常 ``warning`` 记录后由调用
        方重新抛出消费者原异常（不改变抛出语义）。
        """
        ocr_task.cancel()
        parent = asyncio.current_task()
        initial_cancellations = parent.cancelling() if parent is not None else 0
        interrupted = False
        while not ocr_task.done():
            try:
                await asyncio.shield(ocr_task)
            except asyncio.CancelledError:
                interrupted = interrupted or (
                    parent is not None and parent.cancelling() > initial_cancellations
                )
            except Exception:
                break
        try:
            ocr_task.result()
        except ProcessTerminationError:
            raise
        except asyncio.CancelledError:
            failed = False
        except Exception:
            logger.warning(
                "OCR 生产者异常（被消费者异常掩盖，仅记录不改变抛出）",
                exc_info=not private,
            )
            failed = True
        else:
            failed = False
        if interrupted:
            raise asyncio.CancelledError
        return failed

    @staticmethod
    async def _subscribe_breaker(
        model: str,
        api_base: str,
        report_fn: ReportFn,
    ) -> Callable[[], None]:
        """订阅 per-(model, api_base) 熔断器的 OPEN 事件，翻译为
        ``llm_unavailable`` 进度帧。

        返回 unsubscribe 句柄；空 model 时返回 no-op。
        """
        if not model:
            return lambda: None
        from docrestore.llm.base import _normalize_model_id
        from docrestore.llm.circuit_breaker import get_breaker
        # 与 BaseLLMRefiner._call_llm 用同一 breaker key（#27）：_call_llm 的 key 来自
        # _build_kwargs → _normalize_model_id（自定义 api_base + 非 provider/ 前缀模型名
        # 时加 openai/ 前缀），此处必须同样归一。否则订阅落在永不 OPEN 的裸 key 上，
        # provider 故障时 llm_unavailable 进度帧永远推不给前端，与注释的契约矛盾。
        normalized_model = _normalize_model_id(model, api_base)
        breaker = await get_breaker(normalized_model, api_base)

        def listener(m: str, open_until: float) -> None:
            remain_s = max(0.0, open_until - time.monotonic())
            report_fn(
                "llm_unavailable", 0, 0,
                f"LLM provider 暂不可用 ({m})，"
                f"已熔断 {remain_s:.0f}s，段级精修降级",
                message_key="progress.llmUnavailable",
                message_params={
                    "model": m,
                    "cool_down_s": f"{remain_s:.0f}",
                },
            )

        return breaker.subscribe_open(listener)

    async def _ppt_pipeline(  # noqa: C901
        self,
        page_queue: asyncio.Queue[PageOCR | None],
        output_dir: Path,
        report_fn: ReportFn,
        *,
        llm: LLMConfig | None,
        total: int,
        pii_cfg: PIIConfig | None = None,
        quality: QualityReport | None = None,
        references: PageReferences | None = None,
        llm_cache_root: Path | None = None,
    ) -> PipelineResult:
        """PPT 模式分支：逐页 OCR 出队 → 重写图片引用 →（开关开时）按页 LLM
        精修 → 单页保序组装合并为单个 document.md（不跨页去重）。

        透视矫正在 ``_ocr_producer`` 逐页前处理。**按页精修在出队循环内完成**：
        精修第 i 页时 producer 可并行 OCR 第 i+1 页（与文档模式段级精修同样的
        OCR/LLM 重叠）。是否精修由 ``_get_refiner`` 统一开关控制
        （``llm.enable_refine=False`` → refiner=None → 跳过，回退原始组装）。
        ``total`` 为预期页数（``len(images)``），仅用于进度与精修上下文。
        """
        from docrestore.output.ppt_renderer import render_ppt_document

        refiner = self._get_refiner(llm)
        refining = refiner is not None
        llm_cfg = llm if llm is not None else self._config.llm
        # 实体脱敏：开 PII 时按已收页文本建一次 lexicon，每页送云端精修前替换
        # 人名/机构名；结构化 PII 已由 producer 入队前正则脱敏。
        pii = pii_cfg if pii_cfg is not None else PIIConfig()
        references = references or PageReferences(private=pii.enable)
        guard = (PIIGuard(pii, reference_ranges=references.request_ranges)
                 if pii.enable else None)
        entity_lexicon: EntityLexicon | None = None
        pii_done = False
        pii_incomplete = False
        raw_accum: list[str] = []
        # 段级精修缓存（resume 复用 output_dir 时按页命中）；enabled 关联 refiner：
        # 关精修（refiner=None）时禁用 → LLMCache 不建目录，不留空 .llm_cache/。
        cache = LLMCache(
            (_private_llm_cache_path(llm_cache_root or output_dir, pii) if pii.enable
             else output_dir / ".llm_cache"),
            enabled=llm_cfg.enable_cache and refining,
            private=pii.enable,
        )

        ordered_pages: list[PageOCR] = []
        bodies: list[str] = []
        pending: list[int] = []  # 早窗口推迟精修的页在 bodies 中的下标
        idx = 0

        async def _finish_page(bi: int) -> None:
            """精修 bodies[bi]（refining 时，送云端前用就绪词表脱敏人名/机构名）
            并报进度。闭包读 refiner/refining/entity_lexicon 调用时的当前值。"""
            nonlocal refiner, refining, pii_incomplete
            policy = current_egress_policy()
            if policy is not None:
                pii_incomplete = pii_incomplete or policy.entity_check_incomplete
                if policy.block_cloud:
                    refiner = None
                    refining = False
            if guard is not None:
                await self._save_debug(
                    output_dir, f"{ordered_pages[bi].artifact_stem}_cleaned.md",
                    guard.redact_for_cloud(bodies[bi], entity_lexicon),
                )
            repeat_skip = refining and ordered_pages[bi].repeat_review_required
            if repeat_skip and quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_segment", code="llm.repeat_review_skipped",
                    severity="warn", page=ordered_pages[bi].image_path.name,
                    message="本页含未确认长重复，已保留来源并跳过精修",
                ))
            page_refining = refining and not repeat_skip
            if page_refining:
                # slide_mode：用 SLIDE_REFINE_SYSTEM_PROMPT，只修格式不跨页去重
                result, _used = await self._refine_segment_with_cache(
                    refiner, bodies[bi], bi, total, cache, llm_cfg, quality,
                    slide_mode=True,
                    guard=guard, entity_lexicon=entity_lexicon,
                    source_checked=guard is not None,
                )
                bodies[bi] = result.markdown
            # 进度文案区分是否真精修：关精修时只是逐页组装，不报"精修"误导用户
            report_fn(
                "ppt_refine" if page_refining else "ppt_page", bi + 1, total,
                (
                    f"PPT 模式：精修第 {bi + 1}/{total} 页" if page_refining
                    else f"PPT 模式：处理第 {bi + 1}/{total} 页"
                ),
                message_key=(
                    "progress.pptPage" if page_refining
                    else "progress.pptPagePlain"
                ),
                message_params={"current": str(bi + 1), "total": str(total)},
            )

        while True:
            page = await page_queue.get()
            if page is None:
                break
            # 图片引用先加 OCR 目录前缀（与文档模式同一真相源），精修在其上做
            _, directory = references.register(page)
            if guard is not None:
                if not pii_done:
                    # 实体模型仍看得到署名的完整原始上下文，只有本机使用这份输入。
                    raw_accum.append(guard.redact_structured(
                        rewrite_image_refs_to_ocr_dir(page, directory).strip(),
                    ))
                page = await asyncio.to_thread(_check_slide_source, page, guard)
                if page.pii_check_incomplete:
                    pii_incomplete = True
                    if (page.pii_layout_mapping_incomplete
                            or pii.block_cloud_on_detect_failure):
                        refiner = None
                        refining = False
                        update_egress_policy(block_cloud=True, lexicon=entity_lexicon)
            body = rewrite_image_refs_to_ocr_dir(page, directory).strip()
            # 积累阈值页后建一次实体词表（仅开 name 开关时实际检测，否则 None）
            if (
                guard is not None
                and not pii_done
                and len(raw_accum) >= _PII_DETECT_THRESHOLD
            ):
                entity_lexicon = await self._detect_entities(
                    "\n".join(raw_accum), pii,
                )
                pii_incomplete = pii_incomplete or self._entity_check_incomplete(
                    entity_lexicon, pii,
                )
                pii_done = True
                ppt_block_cloud = (
                    self._should_block_cloud(entity_lexicon, pii)
                    or (pii_incomplete and pii.block_cloud_on_detect_failure)
                )
                # 出云闸口同步（#67）：按页精修发云端前写入 block_cloud + lexicon。
                update_egress_policy(
                    block_cloud=ppt_block_cloud, lexicon=entity_lexicon,
                )
                if ppt_block_cloud:
                    # fail-closed：检测失败 → 停用按页云端精修，后续页退原文
                    refiner = None
                    refining = False
                    logger.warning(
                        "PPT 模式 PII 实体检测失败且 block_cloud_on_detect_"
                        "failure=True：停用云端精修，后续页退原文（不外发"
                        "人名/机构名）",
                    )
            ordered_pages.append(page)
            bodies.append(body)
            # 早窗口防泄漏：要求实体脱敏且词表未就绪 → 推迟本页精修，避免人名/
            # 机构名在检测完成前外发；词表就绪后统一追平。
            if pii_done or not self._entity_redaction_pending(pii):
                await _finish_page(idx)
            else:
                pending.append(idx)
            idx += 1

        if not ordered_pages:
            msg = "PPT 模式：OCR producer 未产出任何页"
            raise RuntimeError(msg)

        # 短 PPT 兜底：页数不足阈值时上面未建过词表，这里补建一次（name 开关关 → None）
        if guard is not None and not pii_done:
            entity_lexicon = await self._detect_entities(
                "\n".join(raw_accum), pii,
            )
            pii_incomplete = pii_incomplete or self._entity_check_incomplete(
                entity_lexicon, pii,
            )
            pii_done = True
            ppt_block_cloud = (
                self._should_block_cloud(entity_lexicon, pii)
                or (pii_incomplete and pii.block_cloud_on_detect_failure)
            )
            # 出云闸口同步（#67）：短 PPT 推迟页精修发云端前写入策略。
            update_egress_policy(
                block_cloud=ppt_block_cloud, lexicon=entity_lexicon,
            )
            if ppt_block_cloud:
                refiner = None
                refining = False
                logger.warning(
                    "PPT 模式 PII 实体检测失败且 block_cloud_on_detect_failure="
                    "True：停用云端精修，推迟页退原文（不外发人名/机构名）",
                )

        # 早窗口推迟的页：词表就绪后统一精修（送云端前用词表脱敏人名/机构名）
        for bi in pending:
            await _finish_page(bi)

        # 实体脱敏输出兜底：词表就绪前已精修的早窗口页可能漏掉实体，对组装正文
        # 再脱敏一遍（已脱敏页为占位符，幂等无副作用）。
        if guard is not None:
            for i, body in enumerate(bodies):
                body = _protect_reply_source(body)
                checked, incomplete = await asyncio.to_thread(
                    _check_untrusted_reply, RefinedResult(markdown=body), guard,
                    slide=True, trusted_text=body,
                )
                if checked is not None:
                    bodies[i] = checked.markdown
                else:
                    bodies[i] = _protect_reply_source(body)
                pii_incomplete = pii_incomplete or incomplete
        policy = current_egress_policy()
        if policy is not None:
            pii_incomplete = pii_incomplete or policy.entity_check_incomplete

        report_fn(
            "ppt_render", len(ordered_pages), len(ordered_pages),
            "PPT 模式：组装文档",
            message_key="progress.pptRender",
            message_params={"total": str(len(ordered_pages))},
        )
        _project_reply_affected_layouts(ordered_pages)
        bodies = [_protect_reply_source(body) for body in bodies]
        # 单页保序组装 + 多页按文件序合并 document.md（复用 Renderer）；
        # bodies 为已重写 + 按页精修结果，render 直接拼装不再重复 rewrite。
        doc_path, memory_md = await _finish_before_cancel(render_ppt_document(
            ordered_pages, output_dir,
            output_config=self._config.output,
            bodies=bodies,
            references=references,
        ))
        await _finish_before_cancel(asyncio.to_thread(
            references.finish, ordered_pages, output_dir,
        ))
        # PPT 版面定位 sidecar（Phase-2b）：落 .ppt_layout.json 位置真相源，供
        # pptx 导出器按 bbox 定位。文字区域 content 过同一 PII 闸口（与
        # document.md 同口径脱敏），图片区域映射到最终输出引用；本子任务用捕获的
        # raw 区域内容（开精修按 idx 锚点重挂留待 subtask4）。非 VL/捕获失败 →
        # build 返回 None 不落盘，导出端 fail-safe 退竖排。
        await _finish_before_cancel(self._write_ppt_layout_sidecar(
            ordered_pages, output_dir, guard, entity_lexicon, references,
        ))
        warnings = ([PipelineWarning("pii_entity_check_incomplete")]
                    if pii_incomplete else [])
        unavailable = (sum(page.pii_layout_unavailable for page in ordered_pages)
                       if guard is not None else 0)
        if unavailable:
            warnings.append(PipelineWarning(
                "pii_layout_unavailable", {"count": unavailable},
            ))
        if policy is not None and policy.redaction_projection_failed:
            warnings.append(PipelineWarning("pii_reply_projection_failed"))
        if policy is not None and policy.record_preservation_failed:
            warnings.append(PipelineWarning("pii_record_preservation_fallback"))
        if policy is not None and policy.reply_redaction_fallback:
            warnings.append(PipelineWarning("pii_reply_redaction_fallback"))
        return PipelineResult(
            output_path=doc_path,
            markdown=memory_md,
            images=[r for page in ordered_pages for r in page.regions],
            warnings=warnings,
        )

    async def _write_ppt_layout_sidecar(
        self,
        ordered_pages: list[PageOCR],
        output_dir: Path,
        guard: PIIGuard | None,
        entity_lexicon: EntityLexicon | None,
        references: PageReferences,
    ) -> None:
        """落 PPT 版面定位 sidecar ``.ppt_layout.json``（Phase-2b 位置真相源）。

        每页把捕获的 ``layout_regions`` 转成 sidecar 区域：文字区域 content 过同一
        PII 出云闸口（``redact_for_cloud``，与 ``document.md`` 同口径脱敏，本地产物），
        图片区域映射到最终输出引用（``images/{stem}_N.ext``）。非 VL/无版面区域 →
        ``build_ppt_layout`` 返回 None 不落盘，导出端 fail-safe 退竖排。落盘失败仅告警，
        不阻断主流程（版面定位是增强，缺 sidecar 退竖排）。
        """
        del entity_lexicon
        from docrestore.output.ppt_layout import (
            build_ppt_layout,
            layout_region_from_ocr,
            write_ppt_layout,
        )

        layout_pages = [
            (
                page.image_path.name,
                page.image_size,
                [
                    layout_region_from_ocr(
                        region,
                        image_ref=references.layout_image(page, region.image_ref),
                        content=display_aliases(region.content),
                    )
                    for region in (
                        [] if guard is not None and page.pii_layout_unavailable
                        else page.layout_regions
                    )
                ],
            )
            for page in ordered_pages
        ]
        layout = build_ppt_layout(layout_pages)
        if layout is None:
            try:
                await asyncio.to_thread(
                    (output_dir / ".ppt_layout.json").unlink,
                    missing_ok=True,
                )
            except OSError:
                logger.warning(
                    "清理旧 PPT 版面 sidecar 失败（不返回错位 bbox）",
                    exc_info=guard is None,
                )
            return
        try:
            await asyncio.to_thread(write_ppt_layout, output_dir, layout)
        except OSError:
            if guard is not None:
                for page in ordered_pages:
                    if page.layout_regions:
                        page.pii_layout_unavailable = True
            logger.warning(
                "PPT 版面 sidecar 落盘失败（不阻断主流程，导出退竖排）",
                exc_info=guard is None,
            )

    async def _write_doc_meta_sidecar(
        self, output_dir: Path, result: PipelineResult, *, code_enabled: bool,
        private: bool = False,
    ) -> None:
        """落文档语义 sidecar ``.doc_meta.json``（JSON 导出 #5 的语义真相源）。

        代码模式（``code_enabled=True``）直接跳过——不产 JSON。从最终
        ``PipelineResult`` 取 ``gaps`` / ``redaction_records`` / ``warnings``
        （此刻已含 #96 引擎降级 warning），经 ``build_doc_meta`` PII 安全裁剪后落盘。
        隐私任务须交付检查告警。普通任务写入失败时沿用 JSON 的空语义字段回退。

        注（v1）：``redaction_records`` 当前管线恒空 → ``redaction_summary`` 诚实留空，
        待独立增量把 redactor 计数接入（见 json-export.md §7）。
        """
        if code_enabled and not private:
            return
        from docrestore.output.doc_meta_sidecar import (
            build_doc_meta,
            write_doc_meta,
        )

        meta = build_doc_meta(
            result.gaps, result.redaction_records, result.warnings,
        )
        try:
            await asyncio.to_thread(write_doc_meta, output_dir, meta)
        except OSError:
            if private:
                raise PrivateProcessingFailure("pii_metadata_write_failed") from None
            logger.warning(
                "文档语义 sidecar .doc_meta.json 落盘失败"
                "（不阻断主流程，JSON 导出退空语义字段）",
                exc_info=True,
            )

    async def _rewrite_doc_meta_for_pdf(
        self,
        changed: list[PipelineResult],
        output_dir: Path,
        *,
        code_enabled: bool,
        private: bool = False,
    ) -> None:
        """PDF 缺页 warning 追加后重写受影响文档的 ``.doc_meta.json``（#5 审查 F2）。

        缺页和截断告警是在 ``_stream_pipeline`` 首次落 sidecar **之后**才由
        ``_apply_pdf_missing_warnings`` 追加的，若不重写，JSON 导出（只读磁盘
        sidecar）会漏掉缺页降级信号，与 DB/`/results` 的 warnings 分叉。按最终
        ``result.warnings`` 重写，保证两条读取路径一致。仅重写实际有变化的结果。
        """
        for r in changed:
            doc_dir = output_dir / r.doc_dir if r.doc_dir else output_dir
            await _finish_before_cancel(self._write_doc_meta_sidecar(
                doc_dir, r, code_enabled=code_enabled, private=private,
            ))

    async def _write_doc_layout_sidecar(  # noqa: C901
        self,
        pages_ref: list[PageOCR],
        output_dir: Path,
        pii_cfg: PIIConfig,
        entity_lexicon: EntityLexicon | None,
        *,
        checked_document: tuple[str, DocumentRedaction] | None = None,
        references: PageReferences | None = None,
    ) -> None:
        """落通用版面 sidecar ``.layout.json``（Epic E 光标↔原图高亮真相源）。

        本地成稿的定位块复用成稿编辑；无法确定对应位置时省略该块。
        精修路径的文字沿用 ``redact_for_cloud``。
        非 VL / 无版面区域 → ``build_doc_layout`` 返回 None 不落盘，前端无数据不高亮。
        落盘失败仅告警，不阻断主流程（高亮是增强）。
        """
        del entity_lexicon
        from docrestore.output.layout_sidecar import (
            DOC_LAYOUT_FILENAME,
            LayoutBlock,
            build_doc_layout,
            layout_block_from_region,
            write_doc_layout,
        )
        guard = PIIGuard(pii_cfg) if pii_cfg.enable else None
        if references is None:
            references = PageReferences(private=pii_cfg.enable)
            await asyncio.to_thread(references.finish, pages_ref, output_dir)

        def _redact(
            page: PageOCR, content: str, page_range: tuple[int, int] | None,
        ) -> str | None:
            """只发布能对齐并应用正文编辑的本地定位文字。"""
            if guard is None:
                return content
            if checked_document is None:
                # 精修路径已在原页上下文中检查并投影了每个区域。
                return content
            return _project_doc_layout_text(
                content, page.text, page_range, checked_document,
            )

        def _blocks(
            page: PageOCR, page_range: tuple[int, int] | None,
        ) -> list[LayoutBlock]:
            if (guard is not None and checked_document is None
                    and not page.pii_layout_checked):
                checked_page = _check_slide_source(page, guard)
                page.pii_layout_unavailable = checked_page.pii_layout_unavailable
                regions = checked_page.layout_regions
            else:
                regions = page.layout_regions
            blocks = []
            for region in regions:
                text = _redact(page, region.content, page_range)
                if text is None:
                    page.pii_layout_unavailable = True
                    continue
                blocks.append(layout_block_from_region(
                    region, text=display_aliases(text),
                    image_ref=references.layout_image(page, region.image_ref),
                ))
            return blocks

        def _build_and_write() -> None:
            """在线程内应用对应位置的编辑并落盘。"""
            ranges = (
                _document_page_ranges(
                    checked_document[0], {p.image_path.name for p in pages_ref},
                )
                if checked_document else {}
            )
            filenames = Counter(page.image_path.name for page in pages_ref)
            layout_pages = [
                (
                    page.image_path.name,
                    page.image_size,
                    _blocks(
                        page,
                        ranges.get(page.image_path.name)
                        if filenames[page.image_path.name] == 1 else None,
                    ),
                )
                for page in pages_ref
            ]
            layout = build_doc_layout(layout_pages)
            if layout is not None:
                write_doc_layout(output_dir, layout)
            else:
                (output_dir / DOC_LAYOUT_FILENAME).unlink(missing_ok=True)

        try:
            await asyncio.to_thread(_build_and_write)
        except OSError:
            if guard is not None:
                for page in pages_ref:
                    if page.layout_regions:
                        page.pii_layout_unavailable = True
            logger.warning(
                "版面高亮 sidecar 落盘失败（不阻断主流程，前端不高亮）",
                exc_info=guard is None,
            )

    async def _write_code_layout_sidecar(
        self,
        sources: list[SourceFile],
        output_dir: Path,
    ) -> None:
        """落代码版面 sidecar ``.code_layout.json``（#93 悬停行↔原图放大真相源）。

        逐行取胜出页 bbox（``build_code_layout``，重叠区按 ``line_provenance``）；
        只含 ``line_no + page + bbox``、无正文 → 无 PII 面、无需脱敏。无任何行
        bbox（非 VL 引擎）→ ``build_code_layout`` 返回 None 不落盘，前端不放大。
        落盘失败仅告警，不阻断主流程（放大镜是增强）。
        """
        from docrestore.output.code_layout_sidecar import (
            build_code_layout,
            write_code_layout,
        )

        layout = build_code_layout(sources)
        if layout is None:
            return
        try:
            await asyncio.to_thread(write_code_layout, output_dir, layout)
        except OSError:
            logger.warning(
                "代码版面 sidecar 落盘失败（不阻断主流程，前端不放大）",
                exc_info=True,
            )

    async def _code_pipeline(  # noqa: C901
        self,
        page_queue: asyncio.Queue[PageOCR | None],
        pages_ref: list[PageOCR],
        output_dir: Path,
        llm: LLMConfig | None,
        pii_cfg: PIIConfig,
        report_fn: ReportFn,
        ocr_cfg: OCRConfig | None,
        code_cfg: CodeRestoreConfig,
        quality: QualityReport | None = None,
        gpu_lock: asyncio.Lock | None = None,
    ) -> PipelineResult:
        """AGE-8 代码模式分支：OCR 收齐 → 代码链 → render_code_files。

        只消费 page_queue 直到哨兵；不做 markdown 合并/精修。LLM 仅做单文件
        字符级修正（CodeLLMRefiner），失败/超时回退原文。
        """
        from docrestore.llm.code_refine import CodeLLMRefiner, CodeRefineResult
        from docrestore.output.code_renderer import render_code_files
        from docrestore.processing.code_assembly import assemble_columns
        from docrestore.processing.code_column_ocr import (
            ColumnOCRConfig,
            rerun_column_ocr,
        )
        from docrestore.processing.code_context import create_code_context_provider
        from docrestore.processing.code_file_grouping import (
            GroupingConfig,
            PageColumn,
            group_into_files,
        )
        from docrestore.processing.code_line_ledger import (
            LineLedger,
            build_line_ledger,
        )
        from docrestore.processing.code_metadata_ocr import (
            crossed_metadata_columns,
            retry_crossed_metadata,
        )
        from docrestore.processing.code_path_reconcile import (
            ReconcileConfig,
            build_vocabulary,
            reconcile_paths,
        )
        from docrestore.processing.ide_layout import analyze_layout
        from docrestore.processing.ide_meta_extract import extract_ide_metas
        context_provider = create_code_context_provider(code_cfg.context_root)

        # 1. 排空 OCR 队列；pages_ref 已被 producer 填充
        while True:
            page = await page_queue.get()
            if page is None:
                break

        if not pages_ref:
            msg = "代码模式：OCR producer 未产出任何页"
            raise RuntimeError(msg)

        # 2. 每张图跑 ide_layout / extract_metas / assemble_columns，组装 PageColumn
        report_fn(
            "code_layout", 0, len(pages_ref),
            "代码模式：分析 IDE 布局",
            message_key="progress.codeLayout",
            message_params={"current": "0", "total": str(len(pages_ref))},
        )
        all_pcs: list[PageColumn] = []
        ledgers: dict[tuple[str, int], LineLedger] = {}
        missing_line_pages: list[str] = []
        repeat_checker = OCRCleaner()
        for i, page in enumerate(pages_ref):
            text_lines = page.text_lines
            if not text_lines:
                missing_line_pages.append(page.image_path.name)
                logger.warning(
                    "代码模式：page %s 无 text_lines（当前 OCR 引擎未提供行级输出）",
                    f"第 {i + 1} 页" if pii_cfg.enable else page.image_path.stem,
                )
                continue
            # text_lines 与 image_size 同属实际 OCR 输入图坐标空间。手动裁剪后
            # image_path 已恢复为原图，仅可作为来源标识，不能再据其尺寸分析布局。
            layout = analyze_layout(text_lines, page.image_size)
            if code_cfg.secondary_column_ocr:
                async with self._locked_code_ocr_engine(
                    ocr_cfg, report_fn, gpu_lock,
                ) as secondary_ocr_engine:
                    with private_ocr_write_scope(pii_cfg.enable, workspace=output_dir):
                        layout = await rerun_column_ocr(
                            page,
                            layout,
                            secondary_ocr_engine,
                            output_dir,
                            ColumnOCRConfig(
                                enabled=True,
                                scale=code_cfg.secondary_column_ocr_scale,
                                padding_px=code_cfg.secondary_column_ocr_padding_px,
                                contrast=code_cfg.secondary_column_ocr_contrast,
                                sharpness=code_cfg.secondary_column_ocr_sharpness,
                            ),
                        )
            metas = extract_ide_metas(layout)
            if crossed_metadata_columns(layout):
                async with self._locked_code_ocr_engine(
                    ocr_cfg, report_fn, gpu_lock,
                ) as metadata_ocr_engine:
                    with private_ocr_write_scope(pii_cfg.enable, workspace=output_dir):
                        await retry_crossed_metadata(
                            page, layout, metas, metadata_ocr_engine, output_dir,
                        )
            if context_provider is not None:
                # search_paths 首次会 rglob 整个参考源码树 + 逐文件 stat/读取，
                # 是阻塞 IO，放到线程里跑避免阻塞事件循环（B7 S3）。
                await asyncio.to_thread(
                    _augment_metas_with_code_context, metas, context_provider,
                )
            columns = assemble_columns(layout)
            # 同名不同扩展的照片必须有不同的账本、同页约束与原图定位。
            # "/" 不可能出现在普通 stem 内，完整页名键与历史键不会相撞。
            page_stem = (
                f"./{page.image_path.name}" if page.asset_directory_key is not None
                else page.image_path.stem
            )
            for col, meta, col_lines in zip(
                columns, metas, layout.columns, strict=True,
            ):
                # 代码组装消费 text_lines，而非清洗后的 page.text；必须检查实际
                # 组装行。重复可能是合法字符串，只有线索，不改写源码。
                if any(repeat_checker.has_suspected_degenerate_run(line.text)
                       for line in col.lines):
                    col.flags.append("code.line.repeat_review")
                # Stage 0：行账本完整性校验（AGE-79）。用该栏的源 text_lines
                # （而非整页，兼容二次 column OCR）回查行号↔文本配对，把列级风险
                # flag 并入 col.flags，经 quality_report / code_renderer 暴露。
                ledger = build_line_ledger(page_stem, col, col_lines)
                col.flags.extend(ledger.flags)
                ledgers[(page_stem, col.column_index)] = ledger
                all_pcs.append(PageColumn(
                    page_stem=page_stem,
                    column_index=col.column_index,
                    meta=meta,
                    column=col,
                ))
            report_fn(
                "code_layout", i + 1, len(pages_ref),
                f"分析 {i + 1}/{len(pages_ref)}",
                message_key="progress.codeLayout",
                message_params={
                    "current": str(i + 1),
                    "total": str(len(pages_ref)),
                },
            )

        if not all_pcs:
            if missing_line_pages:
                pages = ", ".join(missing_line_pages[:5])
                suffix = ""
                if len(missing_line_pages) > 5:
                    suffix = f" 等 {len(missing_line_pages)} 页"
                msg = (
                    "代码模式需要 OCR 引擎在 PageOCR.text_lines 中提供行级 bbox；"
                    f"当前任务未获得任何行级 OCR 输出（{pages}{suffix}）。"
                    "请切换到支持行级输出的 OCR 引擎，或为当前引擎实现 text_lines。"
                )
            else:
                msg = "代码模式已获得行级 OCR 输出，但未识别出可组装的代码列。"
            raise RuntimeError(msg)

        # 3. Stage 1：全 batch 建词表，只保留近似路径候选，不改写来源身份。
        reconcile_cfg = ReconcileConfig(
            support_threshold=code_cfg.vocab_support_threshold,
            min_frequency=code_cfg.vocab_min_frequency,
            filename_max_distance=code_cfg.snap_filename_max_distance,
            dir_max_distance=code_cfg.snap_dir_max_distance,
            minority_ratio=code_cfg.snap_minority_ratio,
        )
        vocab = build_vocabulary(
            [pc.meta for pc in all_pcs], reconcile_cfg,
        )
        reconcile_paths(all_pcs, vocab, reconcile_cfg)

        # 4. 按独立观察路径归类；行账本用于标注重叠及待复核候选。
        grouping_cfg = GroupingConfig(
            overlap_min_lines=code_cfg.overlap_min_lines,
            overlap_confirm_ratio=code_cfg.overlap_confirm_ratio,
            overlap_conflict_ratio=code_cfg.overlap_conflict_ratio,
            rescue_max_orphan_pages=code_cfg.rescue_max_orphan_pages,
        )
        sources = group_into_files(all_pcs, ledgers, grouping_cfg)
        report_fn(
            "code_group", len(sources), len(sources),
            f"代码模式：归类得到 {len(sources)} 个源文件",
            message_key="progress.codeGroup",
            message_params={"count": str(len(sources))},
        )

        # 3.1 OCR 后处理：过滤 IDE UI 噪声 + 保守 OCR 纠错（行数保持）。
        # 必须在 PII 脱敏 / LLM refine 之前 —— 让下游看到的就是已纠错文本，
        # PII regex 才能正确命中邮箱里的 0/O，LLM 也少花精力修这类小毛病。
        from docrestore.processing.ocr_postfix import clean_code_ocr_text
        for src in sources:
            postfix_result = clean_code_ocr_text(src.merged_text, src.language)
            src.merged_text = postfix_result.text
            if postfix_result.flags:
                src.flags = list({*src.flags, *postfix_result.flags})

        # 共享一个 LLM 客户端：PII 实体检测 + 代码字符级精修都用它。用
        # for_refine=False 取——只要 model 配了就拿到客户端，不受 enable_refine
        # 影响（否则"关精修 + 开脱敏"会把代码头的人名/邮箱/公司名检测一并关掉）。
        # 是否做精修单独看 llm_cfg.enable_refine。
        llm_cfg = llm if llm is not None else self._config.llm
        repeat_skip = any(
            "code.line.repeat_review" in pc.column.flags for pc in all_pcs
        )
        refine_on = llm_cfg.enable_refine and not repeat_skip
        if (llm_cfg.enable_refine and llm_cfg.model and repeat_skip
                and sources and quality is not None):
            await quality.add(QualityIssue(
                stage="llm_segment", code="llm.repeat_review_skipped",
                severity="warn",
                message="代码含未确认长重复，已保留来源并跳过整批精修和审计",
            ))
        base_refiner = (
            self._get_refiner(llm, for_refine=False)
            if (llm_cfg.model and sources and (refine_on or pii_cfg.enable))
            else None
        )
        base_refiner_obj = (
            base_refiner if isinstance(base_refiner, BaseLLMRefiner) else None
        )
        pre_refine_diagnostics_by_path: dict[str, list[CodeDiagnostic]] = {}
        if refine_on and base_refiner_obj is not None and sources:
            from docrestore.processing.code_diagnostics import diagnose_source_files

            pre_refine_diagnostics = await asyncio.to_thread(
                diagnose_source_files, sources,
            )
            for diagnostic in pre_refine_diagnostics:
                pre_refine_diagnostics_by_path.setdefault(
                    diagnostic.path, [],
                ).append(diagnostic)

        # 3.5 PII：每个 SourceFile 脱敏——header 全量（regex + 实体 + 自定义词），
        # 正文 regex（结构化 PII + 凭据/token）+ 自定义词但不做实体脱敏（避免误伤
        # import 路径 / namespace / 标识符）。送云端 refine/repair/audit 前完成。
        pii_block_cloud = False
        code_lexicon: EntityLexicon | None = None
        code_incomplete: list[bool] = []
        # 请求投影与源码逐行对应，只有诊断入口可以取回原值。
        request_aliases = (
            CodeRequestAliases()
            if pii_cfg.enable and refine_on and base_refiner_obj else None
        )
        code_guard = PIIGuard(pii_cfg) if request_aliases else None
        if pii_cfg.enable and sources:
            pii_block_cloud, code_lexicon = await self._redact_code_pii(
                sources, pii_cfg, request_aliases=request_aliases,
                incomplete_sink=code_incomplete,
            )
        # 出云闸口同步（#67）：code refine/repair/audit 即将发云端，写入 block_cloud
        # 与 code lexicon——闸口据此对诊断自由文本（g++/clang 回显源码行）与
        # file_path 施实体替换，堵 N2（实体 lexicon 此前从未线程化到 code 诊断）。
        update_egress_policy(block_cloud=pii_block_cloud, lexicon=code_lexicon)

        # 4. 可选 LLM 字符级精修（每个 SourceFile 独立调用，失败回退原文）；
        # 受统一精修开关约束，关精修时跳过（但上面的 PII 头脱敏仍照常执行）。
        # fail-closed：实体检测失败且 block_cloud_on_detect_failure 为真时，
        # 跳过整段 refine / repair / audit 云端调用，避免 header 里未脱敏的
        # 人名/机构名外发（退化为不精修的本地输出）。
        if refine_on and base_refiner_obj is not None and not pii_block_cloud:
            from docrestore.llm.code_repair import (
                CodeConsistencyAuditor,
                DiagnosticCodeRepairer,
                diagnose_repair_candidate,
            )

            refine_mode = getattr(llm_cfg, "code_refine_mode", "refine")
            # #36：file_path / 源码片段 / 诊断拼进云端 prompt 前的脱敏函数（请求级
            # pii_cfg；未开 PII 则 None，不脱）。三类 refiner（refine/repair/audit）
            # 共用，确保任何送云端的 prompt 字段都先 redact_regex_only。
            prompt_redact = _make_regex_redactor(
                pii_cfg, code_lexicon, request_aliases, positioned=True,
            )
            code_refiner = CodeLLMRefiner(
                base_refiner_obj, mode=refine_mode, redact=prompt_redact,
            )
            code_repairer = DiagnosticCodeRepairer(
                base_refiner_obj,
                redact=prompt_redact,
                request_aliases=request_aliases,
                production_runtime=self._config.ocr.production_runtime,
            )
            code_auditor = CodeConsistencyAuditor(
                base_refiner_obj,
                redact=prompt_redact,
                request_aliases=request_aliases,
                production_runtime=self._config.ocr.production_runtime,
            )
            # #5：精修可能改行数（rewrite/repair），放大镜需「精修后行→原 OCR line_no」
            # 映射；在回写 merged_text 处按原文 vs 精修文 difflib 求映射挂到 src。
            from docrestore.output.code_layout_sidecar import build_refined_line_map
            for i, src in enumerate(sources):
                try:
                    diagnostics = pre_refine_diagnostics_by_path.get(
                        src.path, [],
                    )
                    if _has_syntax_dirty_diagnostic(diagnostics):
                        result = await code_repairer.repair(
                            src,
                            diagnostics,
                            related_sources=sources,
                            context_provider=context_provider,
                            progress_cb=_make_repair_progress(
                                report_fn, i, len(sources),
                            ),
                        )
                        if (
                            code_guard is not None
                            and result.refined_text != src.merged_text
                        ):
                            result.refined_text = _project_code(
                                result.refined_text, code_guard,
                                code_lexicon, request_aliases,
                            )
                            register_checked_code_source(result.refined_text)
                        audit_source = replace(
                            src,
                            merged_text=result.refined_text,
                            line_count=(
                                result.refined_text.count("\n") + 1
                                if result.refined_text else 0
                            ),
                        )
                        # repair 可能改变行数：audit 必须基于 refine 后文本重新
                        # 诊断（授权窗口行号对齐 + 正确的接受/拒绝基线），不能沿用
                        # 原文行号的 pre-refine 诊断把窗口打到错误行（B7 C3）。
                        if result.refined_text != src.merged_text:
                            audit_diagnostics = [await asyncio.to_thread(
                                diagnose_repair_candidate, audit_source,
                                audit_source.merged_text, sources,
                                request_aliases=request_aliases,
                            )]
                        else:
                            audit_diagnostics = diagnostics
                        audit_result = await code_auditor.audit(
                            audit_source,
                            audit_diagnostics,
                            previous_result=result,
                            related_sources=sources,
                            context_provider=context_provider,
                        )
                        if audit_result.refined_text != audit_source.merged_text:
                            result.refined_text = audit_result.refined_text
                        result.flags = list({*result.flags, *audit_result.flags})
                        result.unresolved = audit_result.unresolved
                    elif (
                        src.line_count
                        > _CODE_REPAIR_LARGE_FILE_LINE_THRESHOLD
                    ):
                        result = CodeRefineResult(
                            refined_text=src.merged_text,
                            flags=[
                                "code.repair.skipped_large_file_no_window"
                            ],
                        )
                    else:
                        result = await code_refiner.refine(src)
                    if (code_guard is not None
                            and result.refined_text != src.merged_text):
                        result.refined_text = _project_code(
                            result.refined_text, code_guard,
                            code_lexicon, request_aliases,
                        )
                        register_checked_code_source(result.refined_text)
                    # 先捕原文再覆盖：精修文已落 merged_text（即使下行映射计算异常也
                    # 不丢精修结果）；再按原文 vs 精修文求行映射（守恒→空=identity）。
                    original_text = src.merged_text
                    src.merged_text = result.refined_text
                    src.refined_line_map = build_refined_line_map(
                        original_text, src.merged_text, src.line_no_range[0],
                    )
                    if result.flags:
                        src.flags = list({*src.flags, *result.flags})
                except Exception:  # noqa: BLE001
                    if pii_cfg.enable:
                        logger.warning("代码模式 LLM 精修失败，回退已检查的来源")
                    else:
                        logger.exception(
                            "代码模式 LLM 精修失败 (path=%s)，回退原文", src.path,
                        )
                report_fn(
                    "code_refine", i + 1, len(sources),
                    f"LLM 精修 {i + 1}/{len(sources)}",
                    message_key="progress.codeRefine",
                    message_params={
                        "current": str(i + 1),
                        "total": str(len(sources)),
                    },
                )

        for src in sources:
            if code_guard is not None and request_aliases is not None:
                published = _project_code(
                    src.merged_text, code_guard, code_lexicon, request_aliases,
                )
                src.merged_text = request_aliases.display(published)
                checked_flags = (
                    code_guard.redact_for_cloud(
                        flag, code_lexicon, request_aliases=request_aliases,
                    ) for flag in src.flags
                )
                src.flags = [display_aliases(request_aliases.display(flag))
                             for flag in checked_flags]
            src.merged_text = display_aliases(src.merged_text)
        renamed_pages = 0
        if pii_cfg.enable:
            renamed_pages = await asyncio.to_thread(
                _check_code_metadata, sources, PIIGuard(pii_cfg), code_incomplete,
            )
        render_result = await _finish_before_cancel(render_code_files(
            sources, output_dir, enable_diagnostics=True, private=pii_cfg.enable,
        ))
        if pii_cfg.enable:
            missing_line_pages = await asyncio.to_thread(
                _check_code_missing_pages, missing_line_pages, PIIGuard(pii_cfg),
                code_incomplete,
            )
        # 落代码版面 sidecar（悬停行↔原图放大；失败仅告警不阻断）。
        if not renamed_pages:
            await _finish_before_cancel(
                self._write_code_layout_sidecar(
                    render_result.delivered_sources, output_dir,
                ),
            )
        if quality is not None:
            await detect_code_mode_quality(
                quality,
                sources,
                skipped_paths=render_result.skipped,
                diagnostics=render_result.diagnostics,
            )
        report_fn(
            "code_render", 1, 1,
            f"代码模式：写出 {len(render_result.written_files)} 个文件",
            message_key="progress.codeRender",
            message_params={
                "count": str(len(render_result.written_files)),
            },
        )

        # 5. 构造 PipelineResult：output_path 指向 document.md（兼容旧 UI），
        # markdown 暂留空（前端按 files-index.json 单独渲染）
        warnings = self._code_result_warnings(
            written_files=len(render_result.written_files),
            skipped=len(render_result.skipped),
            missing_line_pages=missing_line_pages,
        )
        policy = current_egress_policy()
        if code_incomplete or (policy is not None and policy.entity_check_incomplete):
            warnings.append(PipelineWarning("pii_entity_check_incomplete"))
            warnings[0] = PipelineWarning(
                "code_files_summary",
                {"files": 0, "skipped": len(render_result.written_files)},
            )
        if renamed_pages:
            warnings.append(PipelineWarning(
                "pii_layout_unavailable", {"count": renamed_pages},
            ))
        return PipelineResult(
            output_path=render_result.document_path,
            markdown="",
            warnings=warnings,
        )

    @staticmethod
    def _code_result_warnings(
        *,
        written_files: int,
        skipped: int,
        missing_line_pages: Sequence[str],
    ) -> list[PipelineWarning]:
        """代码模式 PipelineResult 的 warnings：文件汇总 + 缺行级 OCR 的页（#25）。

        部分页缺行级 OCR 输出被跳过（其它页正常、all_pcs 非空）时，成品 files/ 缺整页
        代码而任务照常 COMPLETED——把缺页透出到 result.warnings（前端软提示 + DB 落盘），
        不再仅打服务端日志静默丢失（"缺失项要透出到结果"红线）。
        """
        warnings = [
            PipelineWarning(
                "code_files_summary",
                {"files": written_files, "skipped": skipped},
            ),
        ]
        if missing_line_pages:
            warnings.append(
                PipelineWarning(
                    "code_pages_missing_lines",
                    {
                        "count": len(missing_line_pages),
                        "pages": ", ".join(missing_line_pages[:5]),
                    },
                ),
            )
        return warnings

    async def _redact_code_pii(
        self,
        sources: list[SourceFile],
        pii_cfg: PIIConfig,
        *, request_aliases: CodeRequestAliases | None = None,
        incomplete_sink: list[bool] | None = None,
    ) -> tuple[bool, EntityLexicon | None]:
        """对每个 SourceFile 脱敏（in-place），送云端 refine/repair/audit 前执行。

        每个文件的前置注释独立检查原文位置，不传播实体词到其他同形出现处；正文
        仍以 tokens_only 保护标识符。返回的空词表仅表示旧闸口的就绪状态，不携带
        用于全文替换的实体值。检测失败保留结构化遮盖，并按请求配置阻断传输。
        """
        if not sources:
            return False, None

        from docrestore.processing.code_file_grouping import line_conflict_observations

        guard = PIIGuard(pii_cfg)
        incomplete: list[bool] = []
        for src in sources:
            src.merged_text = await asyncio.to_thread(
                _project_code, src.merged_text, guard, None, request_aliases,
                incomplete=incomplete,
            )
            register_checked_code_source(src.merged_text)
            # 候选从原始栏取得，须在完整栏上下文中独立检查，不能复用胜出行的脱敏结果。
            pages = {
                id(page): page
                for rows in line_conflict_observations(src).values()
                for page, _ in rows
            }
            for page in pages.values():
                lines = [" " * line.indent + line.text for line in page.column.lines]
                if any("\n" in line or "\r" in line for line in lines):
                    incomplete.append(True)
                    page.reviewed_lines = ["[脱敏检查未完成]"] * len(lines)
                    continue
                before = len(incomplete)
                checked = await asyncio.to_thread(
                    _project_code, "\n".join(lines), guard, None, None,
                    incomplete=incomplete,
                )
                projected = checked.split("\n")
                if len(projected) != len(lines) or len(incomplete) != before:
                    if len(incomplete) == before:
                        incomplete.append(True)
                    page.reviewed_lines = ["[脱敏检查未完成]"] * len(lines)
                else:
                    page.reviewed_lines = [display_aliases(line) for line in projected]
        if incomplete and incomplete_sink is not None:
            incomplete_sink.append(True)
        lexicon = None if incomplete else EntityLexicon((), ())
        return bool(incomplete and guard.block_missing_entity_lexicon), lexicon

    @contextlib.asynccontextmanager
    async def _locked_code_ocr_engine(
        self,
        ocr: OCRConfig | None,
        report_fn: ReportFn,
        gpu_lock: asyncio.Lock | None,
    ) -> AsyncIterator[OCREngine]:
        """代码复识与引擎切换共用锁，等待期间换过引擎则重新获取。"""
        manager = self._engine_manager
        lock = gpu_lock if gpu_lock is not None else (
            manager.gpu_lock if manager else None
        )
        if lock is None:
            yield await self._resolve_ocr_engine(ocr, report_fn)
            return
        while True:
            engine = await self._resolve_ocr_engine(ocr, report_fn)
            async with lock:
                if manager is not None and manager.engine is not engine:
                    continue
                yield engine
                return

    async def _resolve_ocr_engine(
        self,
        ocr: OCRConfig | None,
        report_fn: ReportFn,
    ) -> OCREngine:
        """EngineManager 优先；无则用已注入的 `self._ocr_engine`（测试场景）。"""
        if self._engine_manager is not None:
            def _init_progress(msg: str) -> None:
                report_fn("init", 0, 0, msg)
            return await self._engine_manager.ensure(
                ocr, on_progress=_init_progress,
            )
        if self._ocr_engine is not None:
            return self._ocr_engine
        msg = "OCR 引擎未初始化"
        raise RuntimeError(msg)

    async def _prepare_ocr_input(
        self,
        img: Path,
        output_dir: Path,
        *,
        ppt: PowerPointRestoreConfig | None,
        content_crop: ContentCropConfig | None,
        overrides: ImageOverrides | None,
        rendered_sha256: str | None = None,
    ) -> Path:
        """处理代码、PPT、PDF 的手动框或幻灯片透视矫正。"""
        user_box = (
            None if overrides is None
            else overrides.crop_boxes.get(img)
        )
        if user_box is None and not (ppt and ppt.enable and ppt.rectify):
            return img
        with contextlib.ExitStack() as stack:
            source = img
            if rendered_sha256 is not None:
                from docrestore.pipeline.render.pdf import copy_render_source

                folder = stack.enter_context(tempfile.TemporaryDirectory())
                source = await asyncio.to_thread(
                    copy_render_source, img, Path(folder), rendered_sha256,
                )
            if user_box is not None:
                # 手动框独占，用户显式选定后不再叠加自动处理。
                from docrestore.processing.content_crop import crop_page_manual

                cc = content_crop or ContentCropConfig()
                result = await crop_page_manual(
                    source, output_dir, user_box,
                    save_debug=cc.save_debug, debug_dir=cc.debug_dir,
                )
            else:
                from docrestore.processing.slide_rectify import rectify_page

                assert ppt is not None
                result = await rectify_page(
                    source, output_dir,
                    save_debug=ppt.rectify_save_debug,
                    debug_dir=ppt.rectify_debug_dir,
                    top_extend_ratio=ppt.rectify_top_extend_ratio,
                )
            # 全页框、未检测到四角等情况直接使用原图，临时路径不能传出。
            return img if result == source else result

    @staticmethod
    def _engine_supports_ocr_batch(engine: OCREngine) -> bool:
        """判断引擎类是否显式实现 ocr_batch，避开 MagicMock 动态属性误判。"""
        return getattr(type(engine), "ocr_batch", None) is not None

    async def _run_ocr_pages(
        self,
        engine: OCREngine,
        image_paths: list[Path],
        output_dir: Path,
        gpu_lock: asyncio.Lock | None,
        *,
        use_batch: bool = False,
    ) -> list[PageOCR]:
        """按 profile 选择单张或 batch OCR，并统一套 gpu_lock。"""
        profiler = current_profiler()
        if use_batch:
            with profiler.stage("ocr.batch", batch_size=len(image_paths)):
                if gpu_lock is not None:
                    async with gpu_lock:
                        pages = await engine.ocr_batch(image_paths, output_dir)
                else:
                    pages = await engine.ocr_batch(image_paths, output_dir)
            if len(pages) != len(image_paths):
                msg = (
                    f"OCR batch 返回 {len(pages)}/{len(image_paths)} 页，"
                    "与请求页数不一致"
                )
                raise RuntimeError(msg)
            return pages

        img = image_paths[0]
        with profiler.stage("ocr.single", stem=img.stem):
            if gpu_lock is not None:
                async with gpu_lock:
                    return [await engine.ocr(img, output_dir)]
            return [await engine.ocr(img, output_dir)]

    async def _publish_ocr_page(  # noqa: C901 — OCR 与 geometry 原子发布分支
        self,
        *,
        page: PageOCR,
        original_image: Path,
        ocr_input: Path,
        output_dir: Path,
        engine_geometry_references: bool,
        input_geometry_references: bool,
        cleaner: OCRCleaner,
        sidebar: SidebarFilter | None,
        guard: PIIGuard | None,
        quality: QualityReport | None,
        controller: RateController,
        pages_ref: list[PageOCR],
        queue: asyncio.Queue[PageOCR | None],
        report_fn: ReportFn,
        started_at: float,
        current: int,
        total: int,
        defer_page_check: bool = False,
        page_buffer: _DocumentPageBuffer | None = None,
        local_document: bool = False,
        references: PageReferences | None = None,
        canvas_run: CanvasRun | None = None,
        review_source_hashes: Mapping[Path, str] | None = None,
        preserve_page_boundaries: bool = False,
        overlap_review: AdjacentSourceReview | None = None,
        ppt_top_extend_ratio: float | None = None,
        review_slide_regions: bool = False,
    ) -> None:
        """清洗单页 OCR 结果，入队并上报进度。"""
        # 归并决定只属于本次任务，复用 OCR 对象时不能继承旧任务的页边界。
        page.source_join = None
        page.source_overlap_before = None
        page.source_exact_overlap_review = None
        if preserve_page_boundaries:
            page.source_join = "\n\n"
            page.source_overlap_before = 0
        # 私有处理上游可能已发现未完成检查；不能因重检而丢弃该失败证据。
        # 关闭隐私时则不能把旧任务的状态带入本次普通处理。
        if guard is None:
            page.pii_check_incomplete = False
            page.pii_layout_unavailable = False
            page.pii_layout_mapping_incomplete = False
        page.pii_checked_sha256 = None
        page.pii_layout_checked = False
        page.pii_source_edits = ()
        page.pii_layout_ambiguous_edits = ()
        page.pii_layout_source_regions = ()
        page.pii_layout_pending_edits = ()
        log_page = f"第 {current} 页" if guard is not None else original_image.name
        # bbox / image_size 属于实际 OCR 输入图；先保留它，再把 image_path 恢复
        # 为原图来源标识。代码 basic 也据此逐页发布权威 input geometry ref。
        page.ocr_input_path = ocr_input
        if input_geometry_references:
            try:
                # 发布时要用识别过的版本校验磁盘。重新计算并直接采信会让旧行框
                # 与同尺寸的新原图或裁图错误配对。
                geometry_sha256 = page.ocr_input_sha256
                if geometry_sha256 is None:
                    geometry_sha256 = await asyncio.to_thread(_file_sha256, ocr_input)
                await asyncio.to_thread(
                    publish_geometry_reference,
                    output_dir=output_dir,
                    page_filename=original_image.name,
                    original_image_path=original_image,
                    geometry_image_path=ocr_input,
                    coordinate_space="input",
                    geometry_sha256=geometry_sha256,
                    image_size=page.image_size,
                )
                page.geometry_image_path = ocr_input
                page.coordinate_space = "input"
                page.geometry_sha256 = geometry_sha256
            except (OSError, ValueError):
                logger.warning(
                    "发布代码 OCR input geometry reference 失败: %s",
                    log_page,
                    exc_info=guard is None,
                )
                page.geometry_image_path = None
                page.coordinate_space = None
                page.geometry_sha256 = None
                try:
                    await asyncio.to_thread(
                        publish_unavailable_geometry_reference,
                        output_dir=output_dir,
                        page_filename=original_image.name,
                        image_size=page.image_size,
                    )
                except (OSError, ValueError):
                    logger.warning(
                        "写入代码 OCR unavailable geometry tombstone 失败: %s",
                        log_page,
                        exc_info=guard is None,
                    )
        elif engine_geometry_references:
            geometry_path = page.geometry_image_path
            coordinate_space = page.coordinate_space
            page_geometry_sha256 = page.geometry_sha256
            geometry_values = (
                geometry_path,
                coordinate_space,
                page_geometry_sha256,
            )
            try:
                if (
                    geometry_path is not None
                    and coordinate_space is not None
                    and page_geometry_sha256 is not None
                ):
                    await asyncio.to_thread(
                        publish_geometry_reference,
                        output_dir=output_dir,
                        page_filename=original_image.name,
                        original_image_path=original_image,
                        geometry_image_path=geometry_path,
                        coordinate_space=coordinate_space,
                        geometry_sha256=page_geometry_sha256,
                        image_size=page.image_size,
                    )
                else:
                    if any(value is not None for value in geometry_values):
                        logger.warning(
                            "OCR geometry 证据不完整，已丢弃本页 layout: %s",
                            log_page,
                        )
                    page.geometry_image_path = None
                    page.coordinate_space = None
                    page.geometry_sha256 = None
                    page.layout_regions = []
                    await asyncio.to_thread(
                        publish_unavailable_geometry_reference,
                        output_dir=output_dir,
                        page_filename=original_image.name,
                        image_size=page.image_size,
                    )
            except (OSError, ValueError):
                logger.warning(
                    "发布 OCR geometry reference 失败，已丢弃本页 layout: %s",
                    log_page,
                    exc_info=guard is None,
                )
                page.geometry_image_path = None
                page.coordinate_space = None
                page.geometry_sha256 = None
                page.layout_regions = []
                try:
                    await asyncio.to_thread(
                        publish_unavailable_geometry_reference,
                        output_dir=output_dir,
                        page_filename=original_image.name,
                        image_size=page.image_size,
                    )
                except (OSError, ValueError):
                    logger.warning(
                        "写入 unavailable geometry tombstone 失败: %s",
                        log_page,
                        exc_info=guard is None,
                    )
        if engine_geometry_references or input_geometry_references:
            try:
                await asyncio.to_thread(
                    remove_legacy_geometry_image,
                    output_dir,
                    original_image.name,
                )
            except (OSError, ValueError):
                logger.warning(
                    "清理旧 OCR 坐标图失败（新 ref 已禁止读取）: %s",
                    log_page,
                    exc_info=guard is None,
                )
        if ocr_input != original_image:
            page.image_path = original_image
        if (quality is not None and not page.raw_text.strip()
                and (not input_geometry_references
                     or not any(line.text.strip() for line in page.text_lines))):
            await quality.add(QualityIssue(
                stage="ocr", code="ocr.empty_page", severity="warn",
                page=original_image.name,
                message="本页未识别到文字，请核对原页是否为空白或有遗漏",
            ))
        if quality is not None and ppt_top_extend_ratio is not None:
            top_region_count = _ppt_extended_text_count(page, ppt_top_extend_ratio)
            if top_region_count:
                await quality.add(QualityIssue(
                    stage="ocr", code="ppt.rectified_top_review", severity="warn",
                    page=original_image.name,
                    message="PPT 顶部可能含上扩文字，请核对标题与编辑界面",
                    metadata={"regions": top_region_count},
                ))
        raw_before_clean = page.raw_text
        profiler = current_profiler()
        with profiler.stage("cleaner.page", stem=page.image_path.stem):
            await cleaner.clean(
                page, private=guard is not None,
                defer_structure=(
                    total > 1 and not input_geometry_references
                    and not review_slide_regions
                ),
            )

        if canvas_run is not None:
            from docrestore.pipeline.canvas_ocr import correct_canvas_page

            correction = await asyncio.to_thread(
                correct_canvas_page, canvas_run, original_image, page,
            )
            if correction is not None:
                page.cleaned_text = correction.text
                page.layout_regions = correction.regions
                applied = sum(
                    item.status == "corrected" for item in correction.attempts
                )
                if quality is not None:
                    await quality.add(QualityIssue(
                        stage="ocr", code="ppvl.correction", severity="info",
                        page=original_image.name,
                        message=f"PP/VL 局部纠错已应用 {applied} 处候选，成稿后复核",
                        metadata={
                            "applied_candidates": applied,
                            "review_candidates": len(correction.attempts) - applied,
                        },
                    ))

            from docrestore.processing.numbered_order import repair_numbered_order

            corrected, unresolved = repair_numbered_order(page)
            if quality is not None and (corrected or unresolved):
                await quality.add(QualityIssue(
                    stage="cleaner",
                    code="cleaner.numbered_order",
                    severity="warn" if unresolved else "info",
                    page=original_image.name,
                    message="已检查编号顺序；未能唯一定位的候选保留复核",
                    metadata={"corrected": corrected, "unresolved": unresolved},
                ))

        page.repeat_review_required = cleaner.has_suspected_degenerate_run(
            page.text,
        ) or (review_slide_regions and any(
            cleaner.has_suspected_degenerate_run(region.content)
            for region in page.layout_regions if region.content
        ))
        if quality is not None:
            await detect_cleaner_quality(
                quality,
                page_name=page.image_path.name,
                raw_text=raw_before_clean,
                cleaned_text=page.text,
            )
            repeated = cleaner.count_repeated_paragraph_candidates(page.text)
            if repeated:
                await quality.add(QualityIssue(
                    stage="cleaner", code="cleaner.paragraph_repeat_review",
                    severity="warn", page=page.image_path.name,
                    message="相邻同文段落已保留，请核对是否来自独立区域",
                    metadata={"count": repeated},
                ))
            if page.repeat_review_required:
                await quality.add(QualityIssue(
                    stage="cleaner", code="cleaner.repeat_review", severity="warn",
                    page=page.image_path.name,
                    message="OCR 结果仍含超长重复，已保留原文，请核对原图",
                ))

        if sidebar is not None:
            from docrestore.processing.sidebar import outline_evidence_needed

            outline_evidence = []
            if canvas_run is not None and outline_evidence_needed(page):
                from docrestore.pipeline.canvas_ocr import confirmed_canvas_outline

                outline_evidence = await asyncio.to_thread(
                    confirmed_canvas_outline, canvas_run, original_image, page,
                )
            regions, removed = sidebar.clean(page, outline_evidence=outline_evidence)
            if quality is not None and regions:
                await quality.add(QualityIssue(
                    stage="cleaner", code="cleaner.sidebar_navigation", severity="info",
                    page=page.image_path.name,
                    message=f"侧栏导航已对齐移除 {removed} 行",
                    metadata={"region_indices": regions, "removed_lines": removed},
                ))
            if quality is not None and sidebar.unverified_outline_lines:
                await quality.add(QualityIssue(
                    stage="cleaner", code="cleaner.sidebar_navigation_review",
                    severity="warn", page=page.image_path.name,
                    message="大纲候选含未获前置文字支持的行，已保留待核对",
                    metadata={"unverified_lines": sidebar.unverified_outline_lines},
                ))

        # 只能在结构化遮盖与实体投影之前比较紧邻原页；告警不复制正文。
        if overlap_review is not None and quality is not None:
            candidate = overlap_review.advance(page.text)
            exact = overlap_review.exact_candidate
            if exact is not None:
                page.source_exact_overlap_review = {
                    "previous_page_number": current - 1,
                    "page_number": current,
                    "previous_start_line": exact.previous_start_line,
                    "previous_end_line": exact.previous_end_line,
                    "following_start_line": exact.following_start_line,
                    "following_end_line": exact.following_end_line,
                    "matched_lines": exact.matched_lines,
                }
            if candidate is not None:
                await quality.add(QualityIssue(
                    stage="merger", code="merger.overlap_review", severity="warn",
                    page=page.image_path.name,
                    message="相邻来源存在未确认重叠，已保留并待核对",
                    metadata={
                        "previous_page_number": current - 1,
                        "page_number": current,
                        "previous_start_line": candidate.previous_start_line,
                        "previous_end_line": candidate.previous_end_line,
                        "following_start_line": candidate.following_start_line,
                        "following_end_line": candidate.following_end_line,
                        "matched_lines": candidate.matched_lines,
                    },
                ))

        controller.record_ocr(time.perf_counter() - started_at, chars=len(page.text))
        if references is not None:
            references.register(page)
        if (guard is not None and page.layout_regions
                and (page_buffer or local_document)):
            checked_layout = await asyncio.to_thread(
                _check_slide_source, page, guard, detect_source=not local_document,
                defer_ambiguous=local_document,
            )
            page.pii_source_edits = checked_layout.pii_source_edits
            page.pii_layout_ambiguous_edits = checked_layout.pii_layout_ambiguous_edits
            page.pii_check_incomplete = checked_layout.pii_check_incomplete
            page.pii_layout_unavailable = checked_layout.pii_layout_unavailable
            page.pii_layout_mapping_incomplete = (
                checked_layout.pii_layout_mapping_incomplete
            )
            if checked_layout.pii_check_incomplete:
                page.layout_regions = checked_layout.layout_regions
            if page_buffer is not None:
                page.pii_layout_source_regions = tuple(page.layout_regions)
                page.layout_regions = checked_layout.layout_regions
                page.pii_layout_checked = True
        if active_layout_review() is not None:
            if (review_source_hashes is None
                    or original_image not in review_source_hashes):
                raise PrivateProcessingFailure("pii_layout_review_invalid")
            page.pii_review_input_sha256 = review_source_hashes[original_image]
            page.pii_review_input_count = len(review_source_hashes)
        if page_buffer is not None:
            ready = await asyncio.to_thread(page_buffer.advance, page)
        else:
            if guard is not None and not defer_page_check:
                page.cleaned_text = guard.redact_structured(page.text)
            ready = page
        if ready is not None:
            await self._enqueue_clean_page(
                ready, output_dir, pages_ref, queue, defer_page_check,
            )
        controller.set_queue_depth(queue.qsize())
        report_fn(
            "ocr", current, total,
            f"OCR {current}/{total}...",
            message_key="progress.ocrPage",
            message_params={
                "current": str(current),
                "total": str(total),
            },
        )

    async def _enqueue_clean_page(
        self, page: PageOCR, output_dir: Path, pages_ref: list[PageOCR],
        queue: asyncio.Queue[PageOCR | None], defer_page_check: bool,
    ) -> None:
        if not defer_page_check:
            await self._save_debug(
                output_dir, f"{page.artifact_stem}_cleaned.md", page.text,
            )
        pages_ref.append(page)
        await queue.put(page)

    async def _ocr_producer(  # noqa: C901 — 同一位置协调页检查、入队与取消收尾
        self,
        images: list[Path],
        output_dir: Path,
        gpu_lock: asyncio.Lock | None,
        queue: asyncio.Queue[PageOCR | None],
        pages_ref: list[PageOCR],
        controller: RateController,
        report_fn: ReportFn,
        ocr: OCRConfig | None,
        pii_cfg: PIIConfig,
        degraded_sink: list[str] | None = None,
        quality: QualityReport | None = None,
        ppt: PowerPointRestoreConfig | None = None,
        content_crop: ContentCropConfig | None = None,
        overrides: ImageOverrides | None = None,
        input_geometry_references: bool = False,
        local_document: bool = False,
        references: PageReferences | None = None,
        prepared_inputs: Mapping[Path, Path] | None = None,
        canvas_run: CanvasRun | None = None,
        review_source_hashes: Mapping[Path, str] | None = None,
        clean_screen_navigation: bool = True,
        preserve_page_boundaries: bool = False,
    ) -> None:
        """OCR 生产者：OCR → 清洗 → 可选 regex-only PII → 入队。

        异常路径也必须发哨兵（finally），避免 _stream_process 永远阻塞在
        `await queue.get()`。

        ``degraded_sink`` 非空时在本任务 ensure() 返回后**同步**写入引擎降级原因码
        （#96）：ensure 已由 ``_switch_lock`` 序列化、读写间无 await，不被并发任务的
        ensure 抢改——避免读共享 live 标志的误报/漏报。
        """
        total = len(images)
        try:
            cleaner = OCRCleaner()
            sidebar = SidebarFilter() if clean_screen_navigation else None
            overlap_review = (
                AdjacentSourceReview(PageDeduplicator(self._config.dedup))
                if clean_screen_navigation and not preserve_page_boundaries
                and not input_geometry_references and not (ppt and ppt.enable)
                else None
            )
            ranges = references.request_ranges if references is not None else None
            guard = (PIIGuard(pii_cfg, reference_ranges=ranges)
                     if pii_cfg.enable else None)
            page_buffer = None
            if (guard and not local_document and not input_geometry_references
                    and not (ppt and ppt.enable)):
                page_buffer = _DocumentPageBuffer(
                    guard, PageDeduplicator(self._config.dedup),
                    references or PageReferences(private=True),
                    defer_until_complete=preserve_page_boundaries,
                    block_incomplete=pii_cfg.block_cloud_on_detect_failure,
                )
            ocr_cfg = ocr or self._config.ocr
            engine_geometry_references = _engine_provides_geometry(ocr_cfg)
            engine = await self._resolve_ocr_engine(ocr, report_fn)
            if (prepared_inputs is not None and self._engine_manager is not None
                    and self._engine_manager.degraded_reason):
                raise RuntimeError("画布 OCR 请求的引擎发生降级")
            # 紧跟 ensure() 同步捕获本任务降级原因（下一行不得插入 await）。
            if degraded_sink is not None and self._engine_manager is not None:
                degraded_sink.append(self._engine_manager.degraded_reason)
            batch_size = max(1, ocr_cfg.ocr_batch_size)
            if not self._engine_supports_ocr_batch(engine):
                batch_size = 1

            # 纳入本轮排除的同目录文件，确保过滤选页后仍使用同一份来源缓存。
            scoped_roots = (
                page_cache_roots(await asyncio.to_thread(scan_images, images[0].parent),
                                 output_dir)
                if images and prepared_inputs is None else {}
            )
            asset_keys = page_asset_keys(scoped_roots, prepared_inputs)
            batches = ocr_batches(images, scoped_roots, output_dir, batch_size)
            render = (
                overrides.renders.get(images[0].parent)
                if overrides and images else None
            )
            expected_inputs = dict(render.pages) if render else {}
            for page_root, group in batches:
                batch: list[tuple[int, Path, Path, float]] = []
                for i, img in group:
                    t0 = time.perf_counter()
                    ocr_input = (
                        prepared_inputs[img] if prepared_inputs is not None
                        else await _finish_before_cancel(self._prepare_ocr_input(
                            img, page_root, ppt=ppt, content_crop=content_crop,
                            overrides=overrides,
                            rendered_sha256=expected_inputs.get(img.name),
                        ))
                    )
                    if img.name in expected_inputs and ocr_input != img:
                        expected_inputs[img.name] = await asyncio.to_thread(
                            _file_sha256, ocr_input,
                        )
                    batch.append((i, img, ocr_input, t0))

                with private_ocr_write_scope(pii_cfg.enable, workspace=output_dir):
                    pages = await self._run_ocr_pages(
                        engine,
                        [item[2] for item in batch],
                        page_root,
                        gpu_lock,
                        use_batch=batch_size > 1,
                    )
                for (idx, original, input_path, started_at), page in zip(
                    batch, pages, strict=True,
                ):
                    expected = expected_inputs.get(original.name)
                    if (expected is not None and page.ocr_input_sha256 is not None
                            and page.ocr_input_sha256 != expected):
                        raise ValueError("PDF 渲染页在识别期间发生变化")
                    page.asset_directory_key = asset_keys.get(original)
                    ppt_top_ratio = (
                        ppt.rectify_top_extend_ratio
                        if ppt is not None and ppt.enable and ppt.rectify
                        and (overrides is None or original not in overrides.crop_boxes)
                        and input_path != original
                        and input_path.parent == page_root / ppt.rectify_debug_dir
                        else None
                    )
                    await _finish_before_cancel(self._publish_ocr_page(
                        page=page,
                        original_image=original,
                        ocr_input=input_path,
                        output_dir=output_dir,
                        engine_geometry_references=engine_geometry_references,
                        input_geometry_references=input_geometry_references,
                        cleaner=cleaner,
                        sidebar=sidebar,
                        guard=guard,
                        quality=quality,
                        controller=controller,
                        pages_ref=pages_ref,
                        queue=queue,
                        report_fn=report_fn,
                        started_at=started_at,
                        current=idx + 1,
                        total=total,
                        defer_page_check=(local_document and pii_cfg.enable) or bool(
                            guard and ppt and ppt.enable
                        ),
                        page_buffer=page_buffer,
                        local_document=local_document,
                        references=references,
                        canvas_run=canvas_run,
                        review_source_hashes=review_source_hashes,
                        preserve_page_boundaries=preserve_page_boundaries,
                        overlap_review=overlap_review,
                        ppt_top_extend_ratio=ppt_top_ratio,
                        review_slide_regions=bool(ppt and ppt.enable),
                    ))
            if page_buffer is not None:
                for last in await asyncio.to_thread(page_buffer.finish):
                    await self._enqueue_clean_page(
                        last, output_dir, pages_ref, queue, False,
                    )
            elif guard is not None and local_document and preserve_page_boundaries:
                await asyncio.to_thread(
                    _link_preserved_page_evidence, pages_ref,
                    PageDeduplicator(self._config.dedup),
                )
        finally:
            await queue.put(None)

    async def _stream_process(  # noqa: C901
        self,
        page_queue: asyncio.Queue[PageOCR | None],
        pages_ref: list[PageOCR],
        output_dir: Path,
        llm: LLMConfig | None,
        gpu_lock: asyncio.Lock | None,
        pii_cfg: PIIConfig,
        controller: RateController,
        report_fn: ReportFn,
        quality: QualityReport | None = None,
        *, refiner: LLMRefiner | None, references: PageReferences | None = None,
        llm_cache_root: Path | None = None,
    ) -> PipelineResult:
        """消费 OCR 队列：增量合并 → 按 L* 切段 → LLM 精修 → 收齐终结化。"""
        profiler = current_profiler()
        merger = IncrementalMerger(self._config.dedup)
        references = references or PageReferences(private=pii_cfg.enable)
        llm_cfg = llm if llm is not None else self._config.llm
        cache = LLMCache(
            (_private_llm_cache_path(llm_cache_root or output_dir, pii_cfg)
             if pii_cfg.enable else (llm_cache_root or output_dir) / ".llm_cache"),
            enabled=refiner is not None and llm_cfg.enable_cache,
            private=pii_cfg.enable,
        )
        if refiner is None:
            local_incomplete = False
            with profiler.stage("stream.consume"):
                while (page := await page_queue.get()) is not None:
                    local_incomplete = local_incomplete or (
                        pii_cfg.enable and page.pii_check_incomplete
                    )
                    _, directory = references.register(page)
                    merger.add_page(
                        page, ocr_dirname=directory, source_join=page.source_join,
                    )
                    await _report_unmerged_exact_overlap(page, quality)
                local_incomplete = local_incomplete or (
                    pii_cfg.enable
                    and any(page.pii_check_incomplete for page in pages_ref)
                )
            await self._save_debug(
                output_dir, "rate_controller.json",
                json.dumps(controller.snapshot(), indent=2),
            )
            return await self._finalize_single_doc(
                merger, pages_ref, [], [], output_dir, llm, gpu_lock, report_fn,
                None, cache, llm_cfg, quality, pii_cfg=pii_cfg, references=references,
                local_document=True, pii_incomplete=local_incomplete,
            )

        extractor = StreamSegmentExtractor(
            overlap_lines=self._config.llm.segment_overlap_lines,
        )
        delay_first_segments = self._entity_redaction_pending(pii_cfg)
        # 实体脱敏器：精修路径在送云端前复用词表
        # （结构化 PII 已由 producer 入队前正则脱敏）。
        guard = (PIIGuard(pii_cfg, reference_ranges=references.request_ranges)
                 if pii_cfg.enable else None)

        segmented_offset = 0
        segment_index = 0
        refined_results: list[RefinedResult] = []
        source_joins: list[str] = []
        all_gaps: list[Gap] = []
        entity_lexicon: EntityLexicon | None = None
        pii_entity_done = False
        detection_pages: list[str] = []
        pii_incomplete = False
        # fail-closed：实体检测失败且 block_cloud_on_detect_failure 为真时，停用
        # 云端精修（refiner→None：后续段/尾段/终结化一律退原文，不外发人名/机构名）。
        pii_block_cloud = False
        repeat_fallback = False

        with profiler.stage("stream.consume"):
            while True:
                page = await page_queue.get()
                if page is None:
                    break
                if page.repeat_review_required and not repeat_fallback:
                    repeat_fallback = True
                    if quality is not None:
                        await quality.add(QualityIssue(
                            stage="llm_segment", code="llm.repeat_review_skipped",
                            severity="warn", page=page.image_path.name,
                            message="含未确认长重复，已保留整篇来源并跳过后续精修",
                        ))
                name, directory = references.register(page)
                page_digest = references.source_check_digest(page.text)
                if guard is not None and page.pii_checked_sha256 != page_digest:
                    checked_page = await asyncio.to_thread(
                        _check_slide_source, page, guard,
                    )
                    page.cleaned_text = checked_page.cleaned_text
                    page.layout_regions = checked_page.layout_regions
                    page.pii_check_incomplete = checked_page.pii_check_incomplete
                    page.pii_layout_checked = checked_page.pii_layout_checked
                    page.pii_layout_unavailable = checked_page.pii_layout_unavailable
                    page.pii_layout_mapping_incomplete = (
                        checked_page.pii_layout_mapping_incomplete
                    )
                    page.pii_checked_sha256 = references.source_check_digest(page.text)
                if guard is not None and page.pii_check_incomplete:
                    pii_incomplete = True
                    if (page.pii_layout_mapping_incomplete
                            or pii_cfg.block_cloud_on_detect_failure):
                        refiner = None
                        pii_block_cloud = True
                        update_egress_policy(block_cloud=True, lexicon=entity_lexicon)
                if guard is not None and delay_first_segments and not pii_entity_done:
                    # 入队正文已执行字段保护；首窗 NER 仍在本地读取替换前的署名上下文。
                    detection_pages.append(guard.redact_structured(page.raw_text))
                start = len(merger.get_markdown())
                merger.add_page(page, page_name=name, ocr_dirname=directory,
                                source_join=page.source_join)
                await _report_unmerged_exact_overlap(page, quality)
                if references.private:
                    added = references.request_ranges(merger.get_markdown(), start)
                    extractor.register_ranges(added)

                if (
                    pii_cfg.enable and not pii_entity_done
                    and merger.page_count >= _PII_DETECT_THRESHOLD
                ):
                    pii_entity_done = True
                    entity_lexicon = await self._detect_entities(
                        "\n\n".join(detection_pages), pii_cfg,
                    )
                    pii_incomplete = pii_incomplete or self._entity_check_incomplete(
                        entity_lexicon, pii_cfg,
                    )
                    if self._should_block_cloud(entity_lexicon, pii_cfg):
                        refiner = None
                        pii_block_cloud = True
                        logger.warning("PII 实体检测失败，后续段退回本地组装")
                    update_egress_policy(
                        block_cloud=pii_block_cloud, lexicon=entity_lexicon,
                    )

                # 早窗口防泄漏：要求实体脱敏时，词表就绪前只攒页不送云端精修，
                # 避免人名/机构名在检测完成前外发；词表就绪后下一次调用一次性追平。
                if not repeat_fallback and (
                    pii_entity_done or not delay_first_segments
                ):
                    segmented_offset, segment_index = (
                        await self._try_extract_and_refine(
                            merger, extractor, refiner, controller,
                            segmented_offset, segment_index,
                            refined_results, all_gaps, report_fn,
                            cache, llm_cfg, quality,
                            source_joins=source_joins,
                            guard=guard, entity_lexicon=entity_lexicon,
                        )
                    )

        # 旧词表仅供精修。纯本地正文和版面在终结化阶段按同一位置脱敏。
        if pii_cfg.enable and entity_lexicon is None:
            entity_lexicon = await self._detect_entities(
                "\n\n".join(detection_pages), pii_cfg,
            )
            pii_incomplete = pii_incomplete or self._entity_check_incomplete(
                entity_lexicon, pii_cfg,
            )
            if self._should_block_cloud(entity_lexicon, pii_cfg):
                refiner = None
                pii_block_cloud = True
                logger.warning(
                    "PII 实体检测失败且 block_cloud_on_detect_failure=True："
                    "停用云端精修，尾段/终结化退原文（不外发人名/机构名）",
                )
            update_egress_policy(
                block_cloud=pii_block_cloud, lexicon=entity_lexicon,
            )

        # 早窗口推迟的分段：词表就绪后在此一次性追平（短文档 / 检测后才首次精修）。
        # ≥阈值文档循环内已追平，此处 try_extract 直接返回 None，幂等无副作用。
        if delay_first_segments and not repeat_fallback:
            segmented_offset, segment_index = (
                await self._try_extract_and_refine(
                    merger, extractor, refiner, controller,
                    segmented_offset, segment_index,
                    refined_results, all_gaps, report_fn,
                    cache, llm_cfg, quality,
                    source_joins=source_joins,
                    guard=guard, entity_lexicon=entity_lexicon,
                )
            )

        # 处理剩余文本（最后一段）
        md = merger.get_markdown()
        if segmented_offset < len(md) and not repeat_fallback:
            remaining, _ = extractor.extract_remaining(
                md, segmented_offset,
            )
            tail_overlap_n = extractor.last_overlap_lines
            if remaining.strip():
                t0 = time.perf_counter()
                with profiler.stage(
                    "llm.refine_one", index=segment_index, tail=True,
                ):
                    result, used_refiner = (
                        await self._refine_segment_with_cache(
                            refiner, remaining, segment_index, 0,
                            cache, llm_cfg, quality,
                            overlap_lines=tail_overlap_n,
                            guard=guard,
                            entity_lexicon=entity_lexicon,
                            source_checked=guard is not None,
                        )
                    )
                if used_refiner:
                    # tail 段无 target（extractor 的剩余），按 chars 归桶
                    controller.record_llm(
                        len(remaining), time.perf_counter() - t0,
                    )
                source_joins.append(_source_join(md, segmented_offset))
                refined_results.append(result)
                all_gaps.extend(result.gaps)
                segment_index += 1
                report_fn(
                    "refine", segment_index, 0,
                    f"流式精修 第 {segment_index} 小段",
                    message_key="progress.refineStream",
                    message_params={"index": str(segment_index)},
                )

        await self._save_debug(
            output_dir, "merged_raw.md", merger.get_markdown(),
        )
        await self._save_debug(
            output_dir,
            "rate_controller.json",
            json.dumps(controller.snapshot(), indent=2),
        )

        # 出云闸口同步（#67）：gap-fill / final_refine / dup-H2 重试此刻才发云端，
        # 此处一次性把 block_cloud（堵 N1）与实体 lexicon 写入任务策略——
        # final_refine 送云内容的实体保护此刻**仅靠闸口**（输出兜底 2212 在其后）。
        policy = current_egress_policy()
        if policy is not None:
            pii_block_cloud = pii_block_cloud or policy.block_cloud
            pii_incomplete = pii_incomplete or policy.entity_check_incomplete
        update_egress_policy(
            block_cloud=pii_block_cloud, lexicon=entity_lexicon,
        )
        return await self._finalize_single_doc(
            merger, pages_ref, refined_results, all_gaps,
            output_dir, llm, gpu_lock, report_fn, entity_lexicon,
            cache, llm_cfg, quality,
            pii_cfg=pii_cfg,
            source_joins=source_joins,
            block_cloud=pii_block_cloud,
            references=references,
            local_document=False,
            pii_incomplete=pii_incomplete,
            repeat_fallback=repeat_fallback,
        )

    async def _try_extract_and_refine(
        self,
        merger: IncrementalMerger,
        extractor: StreamSegmentExtractor,
        refiner: LLMRefiner | None,
        controller: RateController,
        segmented_offset: int,
        segment_index: int,
        refined_results: list[RefinedResult],
        all_gaps: list[Gap],
        report_fn: ReportFn,
        cache: LLMCache,
        llm_cfg: LLMConfig,
        quality: QualityReport | None = None,
        *,
        source_joins: list[str],
        guard: PIIGuard | None = None,
        entity_lexicon: EntityLexicon | None = None,
    ) -> tuple[int, int]:
        """合并器有新文本时按 controller.target L* 尝试切段精修。

        `guard` + `entity_lexicon` 透传到段级精修：词表就绪后的分段送云端前
        脱敏人名/机构名（早窗口段词表未就绪 → 由最终输出兜底覆盖）。
        """
        profiler = current_profiler()
        md = merger.get_markdown()
        logger.info(
            "_try_extract_and_refine: md_len=%d offset=%d pages=%d",
            len(md), segmented_offset, merger.page_count,
        )
        while True:
            target = controller.target_segment_chars()
            seg = extractor.try_extract(md, segmented_offset, target)
            if seg is None:
                logger.info(
                    "try_extract 返回 None (offset=%d target=%d md_len=%d)",
                    segmented_offset, target, len(md),
                )
                break
            seg_text, new_offset = seg
            # 立即捕获本段段首 overlap 行数（下一次 try_extract 会覆盖），
            # 供 _refine_segment_with_cache 在非 LLM 路径剥除、LLM 路径告知模型（#19）
            overlap_n = extractor.last_overlap_lines
            logger.info(
                "refine 开始: seg_index=%d chars=%d",
                segment_index, len(seg_text),
            )
            t0 = time.perf_counter()
            with profiler.stage(
                "llm.refine_one", index=segment_index,
                chars=len(seg_text), target=target,
            ):
                result, used_refiner = (
                    await self._refine_segment_with_cache(
                        refiner, seg_text, segment_index, 0,
                        cache, llm_cfg, quality,
                        overlap_lines=overlap_n,
                        guard=guard, entity_lexicon=entity_lexicon,
                        source_checked=guard is not None,
                    )
                )
            elapsed = time.perf_counter() - t0
            logger.info(
                "refine 完成: seg_index=%d chars=%d duration=%.2fs%s",
                segment_index, len(seg_text), elapsed,
                " (cached)" if not used_refiner else "",
            )
            # 缓存命中/refiner=None 不喂 RateController，避免低估 LLM 成本
            # target 传给 record_llm：按意图归桶，而不是按 segmenter 实际切出
            # 的 chars —— 防止 target=5250 切出 3000 时样本错归小桶
            if used_refiner:
                controller.record_llm(
                    len(seg_text), elapsed, target=target,
                )
            source_joins.append(_source_join(md, segmented_offset))
            refined_results.append(result)
            all_gaps.extend(result.gaps)
            segmented_offset = new_offset
            segment_index += 1
            report_fn(
                "refine", segment_index, 0,
                f"流式精修 第 {segment_index} 小段",
                message_key="progress.refineStream",
                message_params={"index": str(segment_index)},
            )
        return segmented_offset, segment_index

    async def _finalize_single_doc(  # noqa: C901
        self,
        merger: IncrementalMerger,
        pages_ref: list[PageOCR],
        refined_results: list[RefinedResult],
        all_gaps: list[Gap],
        output_dir: Path,
        llm: LLMConfig | None,
        gpu_lock: asyncio.Lock | None,
        report_fn: ReportFn,
        entity_lexicon: EntityLexicon | None,
        cache: LLMCache,
        llm_cfg: LLMConfig,
        quality: QualityReport | None = None,
        *,
        pii_cfg: PIIConfig,
        local_document: bool,
        source_joins: Sequence[str] = (),
        block_cloud: bool = False,
        references: PageReferences | None = None,
        pii_incomplete: bool = False,
        repeat_fallback: bool = False,
    ) -> PipelineResult:
        """单文档终结化：reassemble → gap fill → final refine → render。

        ``block_cloud=True``（PII fail-closed：实体检测失败）时跳过 gap fill 与
        final refine 两处云端调用，仅做本地 reassemble / 去重 / polish / render，
        避免把人名 / 机构名外发到云端。

        ``pii_cfg`` 为**请求级** PII 配置（#36）：gap fill re-OCR 文本送云端前的
        脱敏、以及输出实体兜底，全程以它为准，**禁止回落 ``self._config.pii``**
        （启动默认 ``enable=False``，会让前端单次开的 PII 在这两处静默失效）。
        """
        profiler = current_profiler()

        source_markdown = _protect_reply_source(merger.get_markdown())
        if repeat_fallback:
            # 已精修的前段不能与后续来源混拼，否则长行和页边界可能被改变。
            refined_results = []
            all_gaps = []
        base = MergedDocument(
            markdown=source_markdown if local_document or repeat_fallback else "",
            images=merger.get_all_images(),
            gaps=[],
        )
        with profiler.stage("reassemble"):
            doc = self._reassemble(refined_results, base, source_joins=source_joins)
        if pii_cfg.enable and not local_document:
            doc = replace(doc, markdown=_protect_reply_source(doc.markdown))
        if merger.page_count > 1 and OCRCleaner.needs_cleanup(source_markdown):
            # 此时才具备跨页的开闭定界信息。来源和候选按各自的完整结构清理，
            # 避免清除真实按钮后又因段落比较失败而恢复旧稿。
            clean = OCRCleaner().clean_text
            source = clean(source_markdown)
            candidate = (
                source if doc.markdown == source_markdown else clean(doc.markdown)
            )
            doc = replace(doc, markdown=candidate)
            source_markdown = source
        if (not local_document and not (
            _preserves_protected_records(source_markdown, doc.markdown)
            if pii_cfg.enable else preserves_plain_records(
                source_markdown, doc.markdown,
            )
        )):
            _mark_record_preservation_failure()
            cache.discard_used_segments()
            doc = replace(doc, markdown=source_markdown, gaps=[])
            all_gaps = []
        if not local_document:
            await self._save_debug(output_dir, "reassembled.md", doc.markdown)

        truncated = False
        # fail-closed：实体检测失败时跳过 gap fill 与 final refine 两处云端调用，
        # 仅保留本地组装/去重/polish/render，避免人名/机构名外发到云端。
        if not block_cloud and not local_document and not repeat_fallback:
            with profiler.stage(
                "llm.gap_fill_phase", num_gaps=len(all_gaps),
            ):
                doc = await self._maybe_fill_gaps(
                    doc, all_gaps, pages_ref, output_dir,
                    llm, gpu_lock, report_fn, entity_lexicon,
                    pii_cfg=pii_cfg,
                    references=references,
                    quality=quality,
                )
            with profiler.stage("llm.final_refine"):
                doc, truncated = await self._do_final_refine(
                    doc, output_dir, llm, report_fn, cache, llm_cfg,
                    page_names=references.source_names.keys() if references else None,
                )

        # A-2 信号 4：final_refine 输出仍有重复 H2 → 带提示重做一次
        # 出云闸口 N1 源头双保险（#67）：fail-closed（block_cloud）时不发起 dup-H2
        # 重试——此处从源头消除「重试在 block_cloud 守卫外」的物理缺陷；闸口层
        # 另在 _call_llm 兜底拒发，两层缺一仍安全。
        if not (truncated or block_cloud or local_document or repeat_fallback):
            doc, truncated = await self._maybe_retry_final_refine_on_dup_h2(
                doc, output_dir, llm, report_fn, cache, llm_cfg,
                quality, initial_truncated=truncated,
                include_titles=not pii_cfg.enable,
            )

        # 程序化 HTML 表格去重：LLM 对长表（200+ 字符 HTML）跨段去重不稳定，
        # 实测 U-Boot 两轮都有 4-8 对完全相同的 23 行表残留。这里 0 LLM 成本
        # 兜底删重复，比让 LLM 重做更可靠。
        new_md, removed = (
            (doc.markdown, []) if pii_cfg.enable or local_document or repeat_fallback
            else dedup_html_tables(doc.markdown)
        )
        if (removed and table_signature_counts(source_markdown)
                - table_signature_counts(new_md)):
            # 最终稿不能因为相似度而丢失归并后来源中仍存在的表格记录。
            logger.info("相似表格未通过来源记录核验，保留 %d 个候选", len(removed))
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_final_refine",
                    code="llm.final_duplicate_table_unverified",
                    severity="warn", message="无法确认相似表格为重复，已保留",
                    metadata={"count": len(removed)},
                ))
            new_md, removed = doc.markdown, []
        if removed:
            doc = MergedDocument(
                markdown=new_md,
                images=doc.images,
                gaps=doc.gaps,
            )
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_final_refine",
                    code="llm.final_duplicate_table_removed",
                    severity="info",
                    message=(
                        f"程序化去重删除 {len(removed)} 张重复 HTML 表"
                    ),
                    metadata=quality.removal_metadata(removed),
                ))

        # 程序化 H2 章节去重：signal 4 LLM retry 还是有 1-3 个残留（实测
        # 4/6 doc）。双轨判定：near_identical (ratio≥0.98 + 末尾匹配) 或
        # truncated_prefix (短的是长的截断版)。同名但内容差异大的章节不动。
        new_md, removed_h2 = (
            (doc.markdown, []) if pii_cfg.enable or local_document or repeat_fallback
            else dedup_h2_sections(doc.markdown)
        )
        if (removed_h2 and rendered_heading_counts(source_markdown, level=2)
                - rendered_heading_counts(new_md, level=2)):
            # 同名章节即便内容相近，也不能删除仍在来源中出现的章节。
            logger.info("同名章节未通过来源记录核验，保留 %d 个候选", len(removed_h2))
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_final_refine", code="llm.final_duplicate_h2_unverified",
                    severity="warn", message="无法确认同名章节为重复，已保留",
                    metadata={"count": len(removed_h2)},
                ))
            new_md, removed_h2 = doc.markdown, []
        if removed_h2:
            doc = MergedDocument(
                markdown=new_md,
                images=doc.images,
                gaps=doc.gaps,
            )
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_final_refine",
                    code="llm.final_duplicate_h2_removed",
                    severity="info",
                    message=(
                        f"程序化去重删除 {len(removed_h2)} 个重复 H2 章节"
                    ),
                    metadata=quality.removal_metadata(removed_h2),
                ))

        # 轻量 polish：剥代码块视觉行号（U-Boot 51 行 / EMMC 27 行实测残留）
        new_md, n_lineno = strip_code_block_line_numbers(doc.markdown)
        if n_lineno:
            doc = MergedDocument(
                markdown=new_md, images=doc.images, gaps=doc.gaps,
            )
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_final_refine",
                    code="polish.code_line_numbers_stripped",
                    severity="info",
                    message=f"剥离代码块视觉行号 {n_lineno} 行",
                    metadata={"count": n_lineno},
                ))

        # UI 噪音兜底：cleaner 已剥过一次，但 LLM 可能漏带回少数（如 EMMC
        # `Makefile 复制代码`）。复用同正则再扫一遍。
        new_md, n_ui = strip_residual_ui_noise(doc.markdown)
        if n_ui:
            doc = MergedDocument(
                markdown=new_md, images=doc.images, gaps=doc.gaps,
            )
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_final_refine",
                    code="polish.residual_ui_noise_stripped",
                    severity="info",
                    message=f"兜底删除残留 UI 噪音 {n_ui} 行",
                    metadata={"count": n_ui},
                ))

        # 整篇精修也可能新增来源编辑，比较和回退须使用相同的遮盖。
        source_markdown = _protect_reply_source(source_markdown)
        if pii_cfg.enable and not local_document:
            doc = replace(doc, markdown=_protect_reply_source(doc.markdown))
        # 补缺口和程序化清洗也可能改变跨页块，发布前仍以完整来源为准。
        if not (
            _preserves_protected_records(source_markdown, doc.markdown)
            if pii_cfg.enable or local_document else preserves_plain_records(
                source_markdown, doc.markdown,
            )
        ):
            _mark_record_preservation_failure()
            cache.discard_used_segments()
            doc = replace(doc, markdown=source_markdown, gaps=[])
            all_gaps = []

        if quality is not None:
            await detect_final_refine_quality(
                quality, output_markdown=doc.markdown,
            )

        # 本地成稿按原文位置脱敏。开启精修的旧链路仍使用请求级词表兜底。
        renderer = Renderer(self._config.output)
        checked_document: tuple[str, DocumentRedaction] | None = None
        redacted_md = doc.markdown
        if pii_cfg.enable:
            guard = PIIGuard(
                pii_cfg,
                reference_ranges=references.request_ranges if references else None,
            )
            if local_document:
                # 本地分支的归并器只插入原始页名，模型请求别名不属于此稿。
                page_names = {page.image_path.name for page in pages_ref}
                known_dirs = {
                    page.output_dir.name if page.output_dir is not None
                    else f"{page.image_path.stem}_OCR" for page in pages_ref
                }
                source, image_ranges = await asyncio.to_thread(
                    renderer.resolve_images, doc.markdown, output_dir,
                    known_dirs=known_dirs, references=references,
                )
                redaction = await asyncio.to_thread(
                    guard.redact_document, source,
                    protected_ranges=image_ranges,
                    page_names=page_names,
                )
                if active_layout_review() is not None:
                    # 本机复核须能撤销纯模型误检；可靠字段与结构化规则独立保留。
                    model_check = redaction
                    field_guard = PIIGuard(
                        pii_cfg.model_copy(update={"ner_backend": "none"}),
                        reference_ranges=(
                            references.request_ranges if references else None
                        ),
                    )
                    fields = await asyncio.to_thread(
                        field_guard.redact_document, source,
                        protected_ranges=image_ranges,
                        page_names=page_names,
                    )
                    redaction = replace(
                        fields, status=model_check.status,
                        entity_evidence=model_check.entity_evidence,
                        reviewed_spans=model_check.reviewed_spans,
                    )
                try:
                    redaction = await asyncio.to_thread(
                        _project_local_layout_edits, source, redaction, pages_ref,
                        _layout_protected_ranges(source, image_ranges),
                        pii_cfg,
                    )
                except asyncio.CancelledError:
                    review = active_layout_review()
                    if review is not None:
                        review.cancel()
                    raise
                checked_document = (source, redaction)
                redacted_md = redaction.text
                pii_incomplete = pii_incomplete or redaction.status == "incomplete"
            else:
                checked, incomplete = await asyncio.to_thread(
                    _check_untrusted_reply, RefinedResult(markdown=doc.markdown),
                    guard, trusted_text=doc.markdown,
                )
                if checked is not None:
                    redacted_md = checked.markdown
                else:
                    redacted_md = _protect_reply_source(doc.markdown)
                pii_incomplete = pii_incomplete or incomplete
        # 先从已检查的正文解析 GAP 语法，再展开字段里的展示代号。
        _, extra_gaps = parse_gaps(redacted_md)
        if redacted_md != doc.markdown:
            doc = MergedDocument(markdown=redacted_md, images=doc.images, gaps=doc.gaps)

        report_fn(
            "render", 1, 1, "渲染输出...",
            message_key="progress.render",
        )
        with profiler.stage("render.write"):
            if local_document and pii_cfg.enable:
                doc_path, final_md = await _finish_before_cancel(
                    renderer.write_markdown(
                        doc.markdown, output_dir, page_names=page_names,
                    ),
                )
            else:
                doc_path, final_md = await _finish_before_cancel(renderer.render(
                    doc, output_dir, references=references,
                ))
        # final_md 来自 renderer 返回值（带 <!-- page: xxx --> marker 的
        # 预览版），供前端左右同步滚动锚点定位。磁盘上的 document.md 是
        # 剥除 marker 的下载版，两者互不干扰。

        # Epic E：落通用版面 sidecar .layout.json（光标↔原图 bbox 高亮真相源）。
        # 用捕获期 layout_regions（OCR 期、按页原图，早于 dedup/精修），与
        # document.md 同口径脱敏；非 VL/无区域不落盘，fail-safe 不阻断主流程。
        if references:
            await _finish_before_cancel(asyncio.to_thread(
                references.finish, pages_ref, output_dir,
            ))
        _project_reply_affected_layouts(pages_ref)
        await _finish_before_cancel(self._write_doc_layout_sidecar(
            pages_ref, output_dir, pii_cfg, entity_lexicon,
            checked_document=checked_document, references=references,
        ))

        def display_page(name: str) -> str:
            if references and pii_cfg.enable:
                original = references.source_names.get(references.request_name(name))
                if original is not None:
                    protected = guard.redact_for_cloud(original, entity_lexicon)
                    return display_aliases(protected)
            return display_aliases(name)

        final_gaps = [replace(
            gap, after_image=display_page(gap.after_image),
            context_before=display_aliases(gap.context_before),
            context_after=display_aliases(gap.context_after),
            filled_content=display_aliases(gap.filled_content),
        ) for gap in (*all_gaps, *extra_gaps)]
        warnings = self._collect_warnings(refined_results, final_gaps, truncated)
        policy = current_egress_policy()
        if policy is not None:
            pii_incomplete = pii_incomplete or policy.entity_check_incomplete
        if pii_incomplete:
            warnings.append(PipelineWarning("pii_entity_check_incomplete"))
        unavailable = (sum(page.pii_layout_unavailable for page in pages_ref)
                       if pii_cfg.enable else 0)
        if unavailable:
            warnings.append(PipelineWarning(
                "pii_layout_unavailable", {"count": unavailable},
            ))
        if policy is not None and policy.redaction_projection_failed:
            warnings.append(PipelineWarning("pii_reply_projection_failed"))
        if policy is not None and policy.record_preservation_failed:
            warnings.append(PipelineWarning("pii_record_preservation_fallback"))
        if policy is not None and policy.reply_redaction_fallback:
            warnings.append(PipelineWarning("pii_reply_redaction_fallback"))
        title = extract_first_heading(final_md)

        return PipelineResult(
            output_path=doc_path,
            markdown=final_md,
            images=doc.images,
            gaps=final_gaps,
            warnings=warnings,
            redaction_records=[],
            doc_title=title,
            doc_dir="",
        )

    async def _detect_entities(
        self,
        text: str,
        pii_cfg: PIIConfig,
    ) -> EntityLexicon | None:
        """对给定文本做一次本地 NER 人名/机构名实体检测，返回 EntityLexicon。

        取代原云端 ``refiner.detect_pii_entities``——人名/机构名不出本机
        （pii-local-ner.md §3）。委托 ``PIIGuard.detect_entities``：未开 name 开关 /
        ``ner_backend="none"`` / 检测异常 → 返回 None（调用方按 ``_should_block_cloud``
        fail-closed，退化为仅正则结构化 PII）；成功（含查无实体）→ EntityLexicon。
        spaCy NER 为 CPU 阻塞 → ``to_thread`` 卸载，不阻塞事件循环（detector 内部
        ``threading.Lock`` 串行化首次加载）。
        """
        return await asyncio.to_thread(
            PIIGuard(pii_cfg).detect_entities, text,
        )

    @staticmethod
    def _entity_check_incomplete(
        lexicon: EntityLexicon | None, pii_cfg: PIIConfig,
    ) -> bool:
        """区分检测失败、显式关闭 NER 和已检查但没有命中。"""
        return bool(
            lexicon is None and pii_cfg.enable and pii_cfg.ner_backend != "none"
            and (pii_cfg.redact_person_name or pii_cfg.redact_org_name)
        )

    @staticmethod
    def _should_block_cloud(
        lexicon: EntityLexicon | None,
        pii_cfg: PIIConfig,
    ) -> bool:
        """实体检测已尝试但失败时，是否按 fail-closed 阻断云端精修。

        仅在「开 PII + 要求人名/机构名脱敏 + 检测返回 None（失败）+
        ``block_cloud_on_detect_failure`` 为真」时返回 True。

        调用点须保证 detection 已实际尝试过 —— 此处 ``lexicon=None`` 即代表
        检测失败，而非"早窗口尚未检测"。检测成功（含查无实体的空词表）返回
        非 None，故不会误判为失败。
        """
        return (Pipeline._entity_check_incomplete(lexicon, pii_cfg)
                and pii_cfg.block_cloud_on_detect_failure)

    @staticmethod
    def _entity_redaction_pending(pii_cfg: PIIConfig) -> bool:
        """是否需要 LLM 实体（人名/机构名）脱敏 —— 决定早窗口是否推迟云端精修。

        True 时：实体词表（lexicon）就绪前不送任何分段/页去云端精修，避免人名/
        机构名在检测完成前外发（结构化 PII / 凭据 / 自定义词已由 producer 入队前
        正则脱敏，不受影响）。代价是词表就绪前的"先攒后发"流式延迟。
        """
        return pii_cfg.enable and (
            pii_cfg.redact_person_name or pii_cfg.redact_org_name
        )

    @staticmethod
    async def _refine_segment_with_cache(  # noqa: C901
        refiner: LLMRefiner | None,
        text: str,
        index: int,
        total: int,
        cache: LLMCache,
        llm_cfg: LLMConfig,
        quality: QualityReport | None = None,
        *,
        overlap_lines: int = 0,
        slide_mode: bool = False,
        guard: PIIGuard | None = None,
        entity_lexicon: EntityLexicon | None = None,
        source_checked: bool = False,
    ) -> tuple[RefinedResult, bool]:
        """段级精修带磁盘缓存。返回 `(result, used_refiner)`。

        `used_refiner=False` 表示**未拿到真实模型输出**：缓存命中、refiner=None，
        或精修调用失败/熔断 fail-fast 回退原文（#45）。调用方据此决定是否把本次
        elapsed 喂给 RateController——缓存命中的"伪时延"会低估 LLM 成本，熔断
        fail-fast 的"极短耗时"会误判 LLM 极快，二者都污染 L* 估算，一律不计入。

        异常 fallback 不写缓存（put 只在 refine 成功分支后调用），下次
        resume 仍会重试该段。truncated=True 由 LLMCache.put 内部过滤。

        `quality` 非 None 时，每次实际 refine 调用后写入 LLM 段级质量信号
        （截断 / 回退到原文 / UI 噪音残留）。缓存命中路径不写信号，
        避免历史重放污染当次任务的质量报告。

        `slide_mode=True`（PPT 按页精修）：ctx 标记 is_slide → 用 slide prompt
        （不跨页去重），缓存走独立 slide 命名空间，与文档分段缓存互不串味。

        `guard` 存在且来源尚未检查时，在调用或查缓存前按原文位置检查整个片段；
        生产者已检查的来源由调用方标记。旧 `entity_lexicon` 不证明本段已检查，
        此处不将它扩散到同形词。模型回复和缓存命中分别重新检查。

        `overlap_lines` 为 `StreamSegmentExtractor` 组合进段首的 backward overlap
        行数（#19）：非 LLM 路径（refiner=None / 精修回退 / 熔断 / PII block_cloud）
        返回时按行数剥除段首 overlap，避免 `_reassemble` join 后段边界重复；LLM
        路径把段首 overlap 作为 `overlap_before` 定位串告知模型去重。默认 0（PPT
        按页等非流式调用无 overlap）。
        """
        del entity_lexicon
        source_incomplete = False
        if guard is not None and not source_checked:
            checked_source = await asyncio.to_thread(guard.check_source_text, text)
            text = checked_source.text
            source_incomplete = checked_source.status == "incomplete"
            if source_incomplete:
                policy = current_egress_policy()
                if policy is not None:
                    policy.entity_check_incomplete = True
                    if guard.block_missing_entity_lexicon:
                        policy.block_cloud = True
                if guard.block_missing_entity_lexicon:
                    refiner = None
        if guard is not None:
            text = _protect_reply_source(text)
        # 段首 backward overlap（#19）：在 redact 之后按行数切开（redact 不增删换行，
        # 行数稳定）。body=剥除段首 overlap 的正文，overlap_head=供 LLM 去重的定位串。
        # 缓存键仍用完整 text（含 overlap），resume 命中行为不变。
        overlap_head, body = _split_overlap_head(text, overlap_lines)

        policy = current_egress_policy()
        if refiner is None or (policy is not None and policy.block_cloud):
            # 精修器可能因检测失败被停用，旧缓存不能绕过这一回退决定。
            return RefinedResult(markdown=body), False

        if cache.enabled:
            cached = cache.get_segment(
                model=llm_cfg.model,
                api_base=llm_cfg.api_base,
                text=text,
                slide=slide_mode,
            )
            if cached is not None:
                previous_edits = len(policy.reply_source_edits) if policy else 0
                checked_cached, cache_incomplete = await asyncio.to_thread(
                    _check_untrusted_reply, cached, guard, slide=slide_mode,
                    trusted_text=text,
                )
                if (checked_cached is None
                        or (policy is not None and policy.block_cloud)):
                    return RefinedResult(markdown=_protect_reply_source(body)), False
                if (policy is not None
                        and len(policy.reply_source_edits) > previous_edits):
                    policy.reply_redaction_fallback = True
                    return RefinedResult(markdown=_protect_reply_source(body)), False
                logger.info(
                    "LLM 段级缓存命中 index=%d len=%d",
                    index + 1, len(text),
                )
                if not cache_incomplete:
                    if guard is not None and not _preserves_protected_records(
                        body, checked_cached.markdown, prose=slide_mode,
                    ):
                        _mark_record_preservation_failure()
                        cache.discard_segment(
                            model=llm_cfg.model, api_base=llm_cfg.api_base,
                            text=text, slide=slide_mode,
                        )
                        return RefinedResult(markdown=body), False
                    if checked_cached != cached:
                        cache.put_segment(
                            model=llm_cfg.model, api_base=llm_cfg.api_base,
                            text=text, result=checked_cached, slide=slide_mode,
                        )
                    return _without_echoed_context(checked_cached, text, body), False

        ctx = RefineContext(
            segment_index=index + 1,
            total_segments=total,
            overlap_before=overlap_head,
            overlap_after="",
            is_slide=slide_mode,
        )
        try:
            result = await _refine_checked(refiner, text, ctx)
        except Exception:
            logger.warning(
                "段 %d 精修失败，回退到原文",
                index + 1,
                exc_info=_log_exception_details(),
            )
            if quality is not None:
                await detect_llm_segment_quality(
                    quality,
                    segment_index=index + 1,
                    truncated=False,
                    fallback_to_raw=True,
                    output_markdown=body,
                )
            # used_refiner=False：精修失败/熔断回退原文，未拿到真实模型输出，
            # 不能以"失败的极短耗时"喂 RateController 污染吞吐桶（#45）。
            # 返回剥除段首 overlap 的正文，避免段边界重复（#19）。
            return RefinedResult(markdown=body), False

        previous_edits = len(policy.reply_source_edits) if policy else 0
        checked_result, reply_incomplete = await asyncio.to_thread(
            _check_untrusted_reply, result, guard, slide=slide_mode, trusted_text=text,
        )
        if checked_result is None or (policy is not None and policy.block_cloud):
            return RefinedResult(markdown=_protect_reply_source(body)), False
        if policy is not None and len(policy.reply_source_edits) > previous_edits:
            policy.reply_redaction_fallback = True
            return RefinedResult(markdown=_protect_reply_source(body)), False
        result = checked_result

        # A-2 信号 2：截断 → 递归二分重试，仍截断回退到原文。
        # 关键防护：流式 pipeline 历史 bug，截断后 LLM 输出会直接吞掉
        # 后半段（包括 page markers），导致 reassembled.md 比 merged_raw.md
        # 短一大截、文档尾页消失。这里强制做与批量版一致的截断检测兜底。
        if (
            result.truncated
            or Pipeline._heuristic_truncated(text, result.markdown, llm_cfg)
        ):
            result = await Pipeline._maybe_retry_on_truncation(
                refiner, text, ctx, result, llm_cfg, quality,
            )
            previous_edits = len(policy.reply_source_edits) if policy else 0
            checked_result, incomplete = await asyncio.to_thread(
                _check_untrusted_reply, result, guard, slide=slide_mode,
                trusted_text=text,
            )
            reply_incomplete = reply_incomplete or incomplete
            if checked_result is None:
                return RefinedResult(markdown=_protect_reply_source(body)), False
            if policy is not None and len(policy.reply_source_edits) > previous_edits:
                policy.reply_redaction_fallback = True
                return RefinedResult(markdown=_protect_reply_source(body)), False
            result = checked_result

        # A-2 信号 3：LLM 越权把整页替换成"本页重复已去除"注释。
        # 拍照页允许有大面积重叠，但不能用解释性注释代表整页内容；这会把
        # 重叠区中真实的新增文字和插图引用一起删掉。
        before_retry = result
        result = await Pipeline._maybe_retry_refine_on_page_drop(
            refiner, text, ctx, result, quality,
        )
        if result is not before_retry:
            previous_edits = len(policy.reply_source_edits) if policy else 0
            checked_result, incomplete = await asyncio.to_thread(
                _check_untrusted_reply, result, guard, slide=slide_mode,
                trusted_text=text,
            )
            reply_incomplete = reply_incomplete or incomplete
            if checked_result is None:
                return RefinedResult(markdown=_protect_reply_source(body)), False
            if policy is not None and len(policy.reply_source_edits) > previous_edits:
                policy.reply_redaction_fallback = True
                return RefinedResult(markdown=_protect_reply_source(body)), False
            result = checked_result

        # A-2 选择性重跑：段输出仍含 UI 噪音 → 最多重试 1 次，带重试提示
        before_retry = result
        result = await Pipeline._maybe_retry_refine_on_ui_noise(
            refiner, text, ctx, result, quality,
        )
        if result is not before_retry:
            previous_edits = len(policy.reply_source_edits) if policy else 0
            checked_result, incomplete = await asyncio.to_thread(
                _check_untrusted_reply, result, guard, slide=slide_mode,
                trusted_text=text,
            )
            reply_incomplete = reply_incomplete or incomplete
            if checked_result is None:
                return RefinedResult(markdown=_protect_reply_source(body)), False
            if policy is not None and len(policy.reply_source_edits) > previous_edits:
                policy.reply_redaction_fallback = True
                return RefinedResult(markdown=_protect_reply_source(body)), False
            result = checked_result

        if policy is not None and policy.block_cloud:
            return RefinedResult(markdown=body), False
        if guard is not None and not _preserves_protected_records(
            body, result.markdown, prose=slide_mode,
        ):
            _mark_record_preservation_failure()
            return RefinedResult(markdown=body), False

        if quality is not None:
            await detect_llm_segment_quality(
                quality,
                segment_index=index + 1,
                truncated=result.truncated,
                fallback_to_raw=False,
                output_markdown=result.markdown,
                streamed_source=text if not total and not slide_mode else "",
            )

        # refine 返回，尚未判 truncated — put 内部会按 truncated 过滤
        if not source_incomplete and not reply_incomplete:
            cache.put_segment(
                model=llm_cfg.model,
                api_base=llm_cfg.api_base,
                text=text,
                result=result,
                slide=slide_mode,
            )
        return _without_echoed_context(result, text, body), True

    @staticmethod
    def _heuristic_truncated(
        input_text: str,
        output_md: str,
        llm_cfg: LLMConfig,
    ) -> bool:
        """与批量版一致的截断启发式：输出行数 < 输入 *(1 - ratio) 视为截断。

        小输入（≤ truncation_min_input_lines 行）误判率高，跳过启发式。
        """
        input_lines = input_text.count("\n") + 1
        if input_lines <= llm_cfg.truncation_min_input_lines:
            return False
        output_lines = output_md.count("\n") + 1
        return (
            output_lines
            < input_lines * (1 - llm_cfg.truncation_ratio_threshold)
        )

    @staticmethod
    def _split_segment_in_half(  # noqa: C901
        text: str,
    ) -> list[str] | None:
        """把段文本对半切，**避开 page marker 周围**。

        切点优先级（heading > blank line > 任意换行），但**故意避免**在
        page marker 前后 `_PAGE_MARKER_AVOID_CHARS` 字符内切。

        为什么避开 page marker：跨页拍照重叠造成的重复内容（典型 1-3 行
        在前页末尾、后页开头各出现一次）就盘踞在 page marker 前后。如果
        在 marker 处切，那段重叠区被分到两个子段，LLM 单独看任一子段都
        以为内容是单一页、不会去重。等到 reassemble 后跨段重复才会暴露
        给 final_refine —— 而 final_refine 看的是整篇压缩后的输入，
        细粒度去重能力远不如段级。

        与 stream segmenter 的策略相反（segmenter 优先 page marker）。
        两者目标不同：segmenter 控制 prompt 长度；truncation 二分要让
        LLM 看见完整的重叠区。

        返回长度 2 的列表；无法切（太短 / 无换行）返回 None。
        """
        n = len(text)
        if n < 200:
            return None
        target = n // 2

        # page marker 周围禁止切的"禁区"，按字符数定（折算约等于 ~5 行）
        avoid_chars = 240
        marker_zones: list[tuple[int, int]] = []
        # 递归二分只见到局部文字，避开全部候选，不能靠当前片段判断跨页结构。
        for m in page_marker_candidates(text):
            zone_start = max(0, m.start() - avoid_chars)
            zone_end = min(n, m.end() + avoid_chars)
            marker_zones.append((zone_start, zone_end))

        def in_marker_zone(pos: int) -> bool:
            for zs, ze in marker_zones:
                if zs <= pos < ze:
                    return True
            return False

        def best_match(matches: list[tuple[int, int]]) -> int | None:
            """从候选切点中挑距离 target 最近、且不在禁区里的位置。"""
            best_pos: int | None = None
            best_dist = n
            for pos, _ in matches:
                if in_marker_zone(pos):
                    continue
                d = abs(pos - target)
                if d < best_dist:
                    best_dist = d
                    best_pos = pos
            # 限定切点距 target 不要太远（不超过 n//3），否则切偏严重
            if best_pos is not None and best_dist <= n // 3:
                return best_pos
            return None

        # 优先级 1：heading 行起始（## / ### / #### 等）
        heading_re = re.compile(r"^(#{1,6})\s+", re.MULTILINE)
        heading_candidates = [
            (m.start(), m.end()) for m in heading_re.finditer(text)
        ]
        cut = best_match(heading_candidates)
        if cut is not None:
            return [text[:cut].rstrip("\n"), text[cut:]]

        # 优先级 2：连续空行（段落边界）
        blank_re = re.compile(r"\n[\t ]*\n")
        blank_candidates = [
            (m.end(), m.end()) for m in blank_re.finditer(text)
        ]
        cut = best_match(blank_candidates)
        if cut is not None:
            return [text[:cut].rstrip("\n"), text[cut:]]

        # 优先级 3：中点附近的任意换行（仍尝试避禁区）
        # 在 [target - n//4, target + n//4] 区间扫所有换行
        window_lo = max(0, target - n // 4)
        window_hi = min(n, target + n // 4)
        nl_candidates: list[tuple[int, int]] = []
        idx = text.find("\n", window_lo)
        while 0 <= idx < window_hi:
            nl_candidates.append((idx + 1, idx + 1))
            idx = text.find("\n", idx + 1)
        cut = best_match(nl_candidates)
        if cut is not None and 0 < cut < n:
            return [text[:cut].rstrip("\n"), text[cut:]]

        # 兜底：如果所有合适位置都在 marker 禁区里（极小段 + 密集 marker
        # 的退化场景），允许切在禁区内，但仍按 heading > blank > line 找
        for cands in (heading_candidates, blank_candidates, nl_candidates):
            if not cands:
                continue
            best_pos: int | None = None
            best_dist = n
            for pos, _ in cands:
                d = abs(pos - target)
                if d < best_dist:
                    best_dist = d
                    best_pos = pos
            if best_pos is not None and 0 < best_pos < n:
                return [text[:best_pos].rstrip("\n"), text[best_pos:]]

        return None

    @staticmethod
    async def _maybe_retry_on_truncation(
        refiner: LLMRefiner,
        text: str,
        ctx: RefineContext,
        first_result: RefinedResult,  # noqa: ARG004 — API 对称占位
        llm_cfg: LLMConfig,
        quality: QualityReport | None,
        *,
        depth: int = 0,
        max_depth: int = 3,
        min_chunk_chars: int = 800,
    ) -> RefinedResult:
        """A-2 信号 2：段输出截断 → 递归二分重试。

        策略：
        - 把当前段对半切（page marker / 空行 / 换行优先），分别 refine
        - 任一子段仍截断 → 对它继续二分（depth+1）
        - depth ≥ max_depth 或 段长 < 2*min_chunk_chars → 回退原文
        - 二分子段调用异常 → 整段回退原文（保守）
        - 拼回时按原顺序 join，gaps 合并

        first_result 表示首轮截断输出。长段优先二分；短段无法二分时，
        带 retry_hint 对同一输入重试一次，避免 1KB 左右的小段因偶发短输出
        只能直接回退原文。

        重要：拼回的 markdown 长度可以 > LLM 单次 max_tokens，因为它由多段
        独立 refine 拼接，不再受单次响应 token 上限约束 —— 这正是修复
        U-Boot 尾页消失的核心：原本「LLM 截断 1 次就丢半段」的失败模式，
        被「截多少段就 refine 多少次」绕过。
        """
        if depth >= max_depth:
            logger.warning(
                "段 %d 截断递归到达上限 depth=%d，回退到原文",
                ctx.segment_index, depth,
            )
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_segment",
                    code="llm.seg_truncation_unrecoverable",
                    severity="warn",
                    message=(
                        f"段 {ctx.segment_index} 截断递归到达上限"
                        f" depth={depth}，回退原文"
                    ),
                    segment_index=ctx.segment_index,
                    metadata={
                        "depth": depth,
                        "input_chars": len(text),
                    },
                ))
            return RefinedResult(markdown=text, gaps=[], truncated=True)

        halves = Pipeline._split_segment_in_half(text)
        if halves is None or any(
            len(h) < min_chunk_chars for h in halves
        ):
            return await Pipeline._handle_unsplittable_truncation(
                refiner, text, ctx, first_result, llm_cfg, quality, depth,
            )

        sub_ctx_template = RefineContext(
            segment_index=ctx.segment_index,
            total_segments=ctx.total_segments,
            overlap_before="",
            overlap_after="",
            retry_hint=ctx.retry_hint,
            is_slide=ctx.is_slide,
        )
        sub_results: list[RefinedResult] = []
        for sub_text in halves:
            try:
                sub_result = await _refine_checked(refiner,
                    sub_text, sub_ctx_template,
                )
            except Exception:
                logger.warning(
                    "段 %d 二分子段精修失败 (depth=%d)，整段回退原文",
                    ctx.segment_index, depth, exc_info=_log_exception_details(),
                )
                return RefinedResult(
                    markdown=text, gaps=[], truncated=True,
                )
            if (
                sub_result.truncated
                or Pipeline._heuristic_truncated(
                    sub_text, sub_result.markdown, llm_cfg,
                )
            ):
                sub_result = await Pipeline._maybe_retry_on_truncation(
                    refiner, sub_text, sub_ctx_template, sub_result,
                    llm_cfg, quality,
                    depth=depth + 1,
                    max_depth=max_depth,
                    min_chunk_chars=min_chunk_chars,
                )
            sub_results.append(sub_result)

        merged_md = "\n".join(r.markdown for r in sub_results)
        merged_gaps = [g for r in sub_results for g in r.gaps]
        any_truncated = any(r.truncated for r in sub_results)
        if quality is not None:
            await quality.add(QualityIssue(
                stage="llm_segment",
                code="llm.seg_truncation_split",
                severity="info",
                message=(
                    f"段 {ctx.segment_index} 截断 → 二分重试"
                    f" depth={depth + 1}"
                    + ("（仍部分截断）" if any_truncated else "（已恢复）")
                ),
                segment_index=ctx.segment_index,
                metadata={
                    "depth": depth + 1,
                    "still_truncated": any_truncated,
                    "halves_chars": [len(h) for h in halves],
                },
            ))
        # any_truncated=False 表示二分后所有子段都成功 → 拼回的结果是完整的
        return RefinedResult(
            markdown=merged_md,
            gaps=merged_gaps,
            truncated=any_truncated,
        )

    @staticmethod
    async def _handle_unsplittable_truncation(
        refiner: LLMRefiner,
        text: str,
        ctx: RefineContext,
        first_result: RefinedResult,
        llm_cfg: LLMConfig,
        quality: QualityReport | None,
        depth: int,
    ) -> RefinedResult:
        """处理短到无法继续二分的截断段。"""
        if not ctx.retry_hint:
            retry_result = await Pipeline._retry_short_truncated_segment(
                refiner, text, ctx, first_result, llm_cfg, quality,
            )
            if retry_result is not None:
                return retry_result

        logger.warning(
            "段 %d 截断但无法继续二分（input=%d 字符）→ 回退原文",
            ctx.segment_index, len(text),
        )
        if quality is not None:
            await quality.add(QualityIssue(
                stage="llm_segment",
                code="llm.seg_truncation_unrecoverable",
                severity="warn",
                message=(
                    f"段 {ctx.segment_index} 截断且无法继续二分"
                    f"（input={len(text)} 字符），回退原文"
                ),
                segment_index=ctx.segment_index,
                metadata={
                    "input_chars": len(text),
                    "depth": depth,
                },
            ))
        return RefinedResult(markdown=text, gaps=[], truncated=True)

    @staticmethod
    async def _retry_short_truncated_segment(
        refiner: LLMRefiner,
        text: str,
        ctx: RefineContext,
        first_result: RefinedResult,
        llm_cfg: LLMConfig,
        quality: QualityReport | None,
    ) -> RefinedResult | None:
        """短段无法二分时，同段带提示重试一次；成功则返回结果。"""
        retry_ctx = RefineContext(
            segment_index=ctx.segment_index,
            total_segments=ctx.total_segments,
            overlap_before=ctx.overlap_before,
            overlap_after=ctx.overlap_after,
            retry_hint=(
                "上一轮精修输出疑似被截断，且当前段较短无法继续二分。"
                "请完整保留输入全部内容，只修复 Markdown 格式，"
                "不要省略、总结或提前结束。"
            ),
            is_slide=ctx.is_slide,
        )
        try:
            retry_result = await _refine_checked(refiner, text, retry_ctx)
        except Exception:
            logger.warning(
                "段 %d 短段截断重试失败，回退原文",
                ctx.segment_index, exc_info=_log_exception_details(),
            )
            return None

        retry_truncated = (
            retry_result.truncated
            or Pipeline._heuristic_truncated(
                text, retry_result.markdown, llm_cfg,
            )
        )
        if quality is not None:
            await quality.add(QualityIssue(
                stage="llm_segment",
                code="llm.seg_truncation_short_retry",
                severity="info",
                message=(
                    f"段 {ctx.segment_index} 短段截断同段重试"
                    + ("（仍截断）" if retry_truncated else "（已恢复）")
                ),
                segment_index=ctx.segment_index,
                metadata={
                    "input_chars": len(text),
                    "retry_truncated": retry_truncated,
                    "first_output_chars": len(first_result.markdown),
                },
            ))
        if retry_truncated:
            return None
        return retry_result

    @staticmethod
    async def _maybe_retry_refine_on_page_drop(
        refiner: LLMRefiner,
        text: str,
        ctx: RefineContext,
        first_result: RefinedResult,
        quality: QualityReport | None,
    ) -> RefinedResult:
        """LLM 把整页替换为重复删除注释时，重试一次；失败则回退原文。"""
        if _PAGE_DROP_COMMENT_RE.search(first_result.markdown) is None:
            return first_result
        if ctx.retry_hint:
            return RefinedResult(markdown=text, gaps=[], truncated=True)

        retry_ctx = RefineContext(
            segment_index=ctx.segment_index,
            total_segments=ctx.total_segments,
            overlap_before=ctx.overlap_before,
            overlap_after=ctx.overlap_after,
            retry_hint=(
                "上一轮输出把某一整页替换成“本页内容与上一页完全重复，"
                "已去除”这类解释性注释，这是错误的。拍照页可能高度重叠，"
                "但必须保留每个 page marker 后的有效正文和所有图片引用；"
                "只允许删除逐字重复的句子，不允许整页删除或添加解释性注释。"
            ),
            is_slide=ctx.is_slide,
        )
        try:
            retry_result = await _refine_checked(refiner, text, retry_ctx)
        except Exception:
            logger.warning(
                "段 %d 整页误删重试失败，回退原文",
                ctx.segment_index, exc_info=_log_exception_details(),
            )
            return RefinedResult(markdown=text, gaps=[], truncated=True)

        retry_still_bad = (
            _PAGE_DROP_COMMENT_RE.search(retry_result.markdown) is not None
        )
        if quality is not None:
            await quality.add(QualityIssue(
                stage="llm_segment",
                code="llm.seg_page_drop_retry",
                severity="warn" if retry_still_bad else "info",
                message=(
                    f"段 {ctx.segment_index} 整页误删重试"
                    + ("（仍误删，回退原文）" if retry_still_bad else "（已恢复）")
                ),
                segment_index=ctx.segment_index,
                metadata={"retry_still_bad": retry_still_bad},
            ))
        if retry_still_bad:
            return RefinedResult(markdown=text, gaps=[], truncated=True)
        return retry_result

    @staticmethod
    async def _maybe_retry_refine_on_ui_noise(
        refiner: LLMRefiner,
        text: str,
        ctx: RefineContext,
        first_result: RefinedResult,
        quality: QualityReport | None,
    ) -> RefinedResult:
        """A-2 信号 1：段输出残留 UI 噪音 → 带提示重试一次。

        比较两次结果，保留噪音少的那一份（同数时保留第一次）。
        重试失败（异常 / 噪音更多）则回退第一次结果，不影响主流程。
        """
        source = text if not ctx.total_segments and not ctx.is_slide else ""
        first_hits = find_ui_noise(first_result.markdown, streamed_source=source)
        if not first_hits:
            return first_result
        if ctx.retry_hint:
            # 已是重试结果，不再递归
            return first_result

        retry_ctx = RefineContext(
            segment_index=ctx.segment_index,
            total_segments=ctx.total_segments,
            overlap_before=ctx.overlap_before,
            overlap_after=ctx.overlap_after,
            retry_hint=(
                f"上一轮输出仍含 {len(first_hits)} 处网页 UI 噪音。请逐行删除所有 "
                "`{语言} 复制代码` / 独立 `复制代码` /"
                "以 `▶▼☐` 开头的视觉 UI 行。保留代码、公式、表格和正文中的同名示例。"
            ),
            is_slide=ctx.is_slide,
        )
        try:
            retry_result = await _refine_checked(refiner, text, retry_ctx)
        except Exception:
            logger.warning(
                "段 %d UI 噪音重试失败，保留首轮结果",
                ctx.segment_index, exc_info=_log_exception_details(),
            )
            return first_result

        retry_hits = find_ui_noise(retry_result.markdown, streamed_source=source)
        if quality is not None:
            await quality.add(QualityIssue(
                stage="llm_segment",
                code="llm.seg_ui_noise_retry",
                severity="info",
                message=(
                    f"段 {ctx.segment_index} UI 噪音重试："
                    f"{len(first_hits)} → {len(retry_hits)} 处"
                ),
                segment_index=ctx.segment_index,
                metadata={
                    "first_count": len(first_hits),
                    "retry_count": len(retry_hits),
                    "kept_retry": len(retry_hits) < len(first_hits),
                },
            ))
        if len(retry_hits) < len(first_hits):
            return retry_result
        return first_result

    async def shutdown(self) -> None:
        """释放所有资源"""
        if self._engine_manager is not None:
            await self._engine_manager.shutdown()
        elif self._ocr_engine is not None:
            await self._ocr_engine.shutdown()

    @staticmethod
    def _reassemble(
        refined_results: list[RefinedResult],
        merged_doc: MergedDocument,
        *, source_joins: Sequence[str] = (),
    ) -> MergedDocument:
        """拼接精修后的各段。"""
        if not refined_results:
            return merged_doc

        if source_joins:
            parts = [refined_results[0].markdown]
            for join, result in zip(source_joins[1:], refined_results[1:], strict=True):
                parts.append(_missing_join(parts[-1], result.markdown, join))
                parts.append(result.markdown)
            markdown = "".join(parts)
        else:
            markdown = "\n".join(r.markdown for r in refined_results)
        return MergedDocument(
            markdown=markdown,
            images=merged_doc.images,
            gaps=merged_doc.gaps,
        )

    async def _maybe_fill_gaps(
        self,
        doc: MergedDocument,
        gaps: list[Gap],
        pages: list[PageOCR],
        output_dir: Path,
        llm: LLMConfig | None,
        gpu_lock: asyncio.Lock | None,
        report_fn: ReportFn,
        entity_lexicon: EntityLexicon | None = None,
        *,
        pii_cfg: PIIConfig,
        references: PageReferences | None = None,
        quality: QualityReport | None = None,
    ) -> MergedDocument:
        """条件检查后调用 _fill_gaps，不满足条件直接返回原文档。

        ``pii_cfg`` 为请求级 PII 配置（#36），透传给 _fill_gaps → _fill_one_gap，
        让 gap re-OCR 文本在送云端前按请求级配置脱敏（不回落 self._config.pii）。
        """
        # 用请求级 llm 快照（非启动默认 self._config.llm）判开关，与 _get_refiner
        # 的 effective 语义一致——Task 契约：非空 llm 为完整 Config 快照（#30 U6）。
        effective_llm = llm if llm is not None else self._config.llm
        if not effective_llm.enable_gap_fill or not gaps:
            return doc

        # OCR 引擎必须支持 reocr_page
        active_engine = (
            self._engine_manager.engine
            if self._engine_manager is not None
            else self._ocr_engine
        )
        if not hasattr(active_engine, "reocr_page"):
            logger.info("OCR 引擎不支持 reocr_page，跳过缺口补充")
            return doc

        # 需要 refiner 且支持 fill_gap
        refiner = self._get_refiner(llm)
        if refiner is None or not hasattr(refiner, "fill_gap"):
            logger.info("LLM 精修器不支持 fill_gap，跳过缺口补充")
            return doc

        # 来源标识始终指向原页。保留首遍实际输入及其摘要供重识别时核对。
        page_map = {
            (references.register(p)[0] if references else p.image_path.name): p
            for p in pages
        }
        page_order = list(page_map)

        doc, filled_count = await self._fill_gaps(
            doc, gaps, page_map, page_order,
            gpu_lock, refiner, report_fn, entity_lexicon,
            pii_cfg=pii_cfg, references=references, quality=quality,
        )
        if filled_count > 0:
            await self._save_debug(
                output_dir, "after_gap_fill.md", doc.markdown,
            )
        return doc

    async def _fill_gaps(
        self,
        doc: MergedDocument,
        gaps: list[Gap],
        page_map: Mapping[str, PageOCR | Path],
        page_order: list[str],
        gpu_lock: asyncio.Lock | None,
        refiner: object,
        report_fn: ReportFn,
        entity_lexicon: EntityLexicon | None = None,
        *,
        pii_cfg: PIIConfig,
        references: PageReferences | None = None,
        quality: QualityReport | None = None,
    ) -> tuple[MergedDocument, int]:
        """遍历 gap 列表，re-OCR + LLM 提取缺失内容并插入文档。

        ``pii_cfg`` 请求级 PII 配置（#36），透传给 _fill_one_gap 脱敏 re-OCR 文本。
        """
        reocr_cache: dict[str, str] = {}
        markdown = doc.markdown
        filled_count = 0
        profiler = current_profiler()
        # PIIGuard 建一次复用（#66）：原 _fill_one_gap 每 gap 重建（含 NER 模型
        # 初始化），这里建一次下传；关 PII 时为 None。
        pii_guard = (PIIGuard(
            pii_cfg, reference_ranges=references.request_ranges if references else None,
        ) if pii_cfg.enable else None)

        for gi, gap in enumerate(gaps):
            report_fn(
                "gap_fill", gi + 1, len(gaps),
                f"补充缺口 {gi + 1}/{len(gaps)}...",
                message_key="progress.gapFill",
                message_params={
                    "current": str(gi + 1),
                    "total": str(len(gaps)),
                },
            )

            # 安全检查：after_image 必须在已知页面中
            name = (references.request_name(gap.after_image)
                    if references else gap.after_image)
            if name not in page_map:
                if pii_guard is not None:
                    logger.warning("缺口所指页面未登记，跳过")
                else:
                    logger.warning("gap.after_image=%s 不在已知页面中，跳过", name)
                continue

            try:
                with profiler.stage(
                    "llm.gap_fill_one",
                    after_image=gap.after_image,
                    index=gi + 1,
                    total=len(gaps),
                ):
                    request_gap = gap if gap.after_image == name else replace(
                        gap, after_image=name,
                    )
                    filled_text = await self._fill_one_gap(
                        request_gap, page_map, page_order,
                        reocr_cache, gpu_lock, refiner,
                        entity_lexicon,
                        pii_guard=pii_guard,
                    )
            except (OCRInputMismatch, _RepeatReviewRequired) as exc:
                if isinstance(exc, OCRInputMismatch):
                    code = "llm.gap_input_changed"
                    message = "缺口重识别无法核对首遍输入，保留缺口待复核"
                else:
                    code = "llm.repeat_review_skipped"
                    message = "重识别含未确认长重复，缺口保留待复核"
                await _warn_unfilled_gap(quality, name, code, message)
                continue
            except Exception:
                if pii_guard is not None:
                    logger.warning("缺口补充失败，跳过")
                else:
                    logger.warning(
                        "缺口补充失败（after_image=%s），跳过",
                        gap.after_image, exc_info=True,
                    )
                continue

            if not filled_text:
                continue

            try:
                markdown = self._insert_gap_content(
                    markdown, name, page_order, filled_text,
                )
            except ValueError:
                await _warn_unfilled_gap(
                    quality, name, "llm.gap_page_mismatch",
                    "补文含页标或无法确认插入所在页，保留缺口待复核",
                )
                continue
            gap.filled = True
            gap.filled_content = filled_text
            filled_count += 1

        return MergedDocument(
            markdown=markdown,
            images=doc.images,
            gaps=doc.gaps,
        ), filled_count

    async def _fill_one_gap(
        self,
        gap: Gap,
        page_map: Mapping[str, PageOCR | Path],
        page_order: list[str],
        reocr_cache: dict[str, str],
        gpu_lock: asyncio.Lock | None,
        refiner: object,
        entity_lexicon: EntityLexicon | None = None,
        *,
        pii_guard: PIIGuard | None,
    ) -> str:
        """对单个 gap 做 re-OCR + LLM 提取。

        返回填充内容（空字符串表示无法填充）。
        若启用 PII 脱敏，re-OCR 文本在送入 LLM 前先脱敏。

        ``pii_guard`` 由 ``_fill_gaps`` 用**请求级** pii_cfg 建一次下传（#66 复用 +
        #36 请求级）：gap 补全的 re-OCR 产生**全新文本**，绕过 producer 的逐页 regex
        脱敏，必须在送 fill_gap 云端前补脱；None 表示未开 PII。
        """
        del entity_lexicon
        if any(OCRCleaner().has_suspected_degenerate_run(text) for text in (
            gap.context_before, gap.context_after,
        )):
            raise _RepeatReviewRequired("缺口上下文存在未经确认的长重复")
        # re-OCR 当前页
        current_text = await self._reocr_cached(
            gap.after_image, page_map, reocr_cache, gpu_lock,
        )

        # re-OCR 下一页（如果有）
        idx = page_order.index(gap.after_image)
        next_page_name: str | None = None
        next_page_text: str | None = None
        if idx + 1 < len(page_order):
            next_page_name = page_order[idx + 1]
            next_page_text = await self._reocr_cached(
                next_page_name, page_map, reocr_cache, gpu_lock,
            )

        # 重识别及模型返回均是新的来源，不能沿用首窗词表的覆盖假设。
        if pii_guard is not None:
            checked_current, _ = await asyncio.to_thread(
                _check_untrusted_reply,
                RefinedResult(markdown=current_text, gaps=[gap]),
                pii_guard,
            )
            if checked_current is None:
                raise RuntimeError("缺口来源的实体检查未完成")
            current_text = checked_current.markdown
            gap = checked_current.gaps[0]
            if next_page_text is not None:
                checked_next, _ = await asyncio.to_thread(
                    _check_untrusted_reply, RefinedResult(markdown=next_page_text),
                    pii_guard,
                )
                if checked_next is None:
                    raise RuntimeError("缺口下一页的实体检查未完成")
                next_page_text = checked_next.markdown

        # LLM 提取缺失内容
        with egress_checked_texts(
            current_text, next_page_text or "", gap.after_image,
            gap.context_before, gap.context_after,
        ):
            filled: str = await refiner.fill_gap(  # type: ignore[attr-defined]
                gap, current_text, next_page_text, next_page_name,
            )
        checked_filled, _ = await asyncio.to_thread(
            _check_untrusted_reply, RefinedResult(markdown=filled), pii_guard,
        )
        return checked_filled.markdown if checked_filled is not None else ""

    async def _reocr_cached(
        self,
        page_name: str,
        page_map: Mapping[str, PageOCR | Path],
        cache: dict[str, str],
        gpu_lock: asyncio.Lock | None,
    ) -> str:
        """带缓存的 re-OCR，同一页只跑一次。"""
        text: str
        if page_name in cache:
            text = cache[page_name]
            if OCRCleaner().has_suspected_degenerate_run(text):
                raise _RepeatReviewRequired("重识别存在未经确认的长重复")
            return text

        page = page_map[page_name]
        options = {}
        if isinstance(page, PageOCR):
            image_path = page.ocr_input_path or page.image_path
            if page.ocr_input_sha256:
                options["expected_sha256"] = page.ocr_input_sha256
        else:
            image_path = page
        active_engine = (
            self._engine_manager.engine
            if self._engine_manager is not None
            else self._ocr_engine
        )
        reocr = getattr(active_engine, "reocr_page", None)
        if reocr is None:
            raise RuntimeError("当前 OCR 引擎不支持重识别")
        async with gpu_lock if gpu_lock is not None else contextlib.nullcontext():
            result: object = await reocr(image_path, **options)
        if not isinstance(result, str):
            raise TypeError("重识别结果必须为文本")
        text = result

        # reocr_page 绕过逐页清洗；不能在无来源证据时折叠或将长循环送入模型。
        cache[page_name] = text
        if OCRCleaner().has_suspected_degenerate_run(text):
            raise _RepeatReviewRequired("重识别存在未经确认的长重复")
        return text

    @staticmethod
    def _insert_gap_content(
        markdown: str,
        after_image: str,
        page_order: list[str],
        content: str,
    ) -> str:
        """补文不得引入额外页标。仅在目标边界独一且相邻时插入。"""
        markers = list(iter_page_markers(markdown, page_order))
        names = [match[1] for match in markers]
        if page_marker_names(content) or names.count(after_image) != 1:
            raise ValueError("补文或目标页标不唯一")
        after = page_order.index(after_image) + 1
        following = names.index(after_image) + 1
        if after == len(page_order) and following == len(names):
            return markdown + "\n" + content + "\n"
        if (after == len(page_order) or following == len(names)
                or names[following] != page_order[after]
                or names.count(page_order[after]) != 1):
            raise ValueError("下一页边界不明确")
        position = markers[following].start()
        return markdown[:position] + content + "\n\n" + markdown[position:]

    def _get_refiner(
        self,
        llm: LLMConfig | None,
        *,
        for_refine: bool = True,
    ) -> LLMRefiner | None:
        """获取 refiner 实例：llm 非空时按请求快照新建，否则复用默认实例。

        ``for_refine`` 区分两类用途，避免"精修开关"误伤"LLM 客户端能力"：
        - ``True``（默认，所有精修调用点）：受统一精修开关约束，有效
          ``LLMConfig.enable_refine`` 为 False 时直接返回 None —— 文档（分段）
          / 代码 / PPT（按页）三模式既有的 ``if refiner is None: 跳过`` 回退
          路径统一生效，改这一处即可关停所有模式的精修。
        - ``False``（PII 实体检测 / 代码头脱敏等非精修用途）：**不看**
          enable_refine，只要配置了 model 就返回客户端。否则用户"关精修但开
          脱敏"时，基于 LLM 的人名 / 机构名检测会被精修开关连带关掉，
          导致正则兜不住的隐私（人名 / 公司名）泄漏到云端 / 输出。

        llm 非空但 `llm.model` 为空串时返回 None —— 下游调用点已有
        `if refiner is None: 跳过` 的回退路径。否则 `_create_refiner` 会
        把 model="" 塞进去，litellm 调用时对每次都抛 BadRequestError 并
        在 stderr 打"Provider List: https://docs.litellm.ai/docs/providers"。
        """
        effective = llm if llm is not None else self._config.llm
        if for_refine and not effective.enable_refine:
            return None
        if llm is None:
            return self._refiner
        if not llm.model:
            return None
        return self._create_refiner(llm)

    def _will_stream_refine(
        self,
        llm: LLMConfig | None,
        code: CodeRestoreConfig | None,
        ppt: PowerPointRestoreConfig | None,
    ) -> bool:
        """多子目录是否会走云端流式文档精修（决定是否需 warmup 冷启动校准 L*）。

        代码 / PPT 模式有各自的精修路径、不经 RateController 段长冷启动；关精修
        （enable_refine=False）或未配 model 则根本不精修。任一成立 → 无需冷启动，
        直接并发所有子目录免白等最长 60s（#44）。
        """
        effective_code = code if code is not None else self._config.code
        if effective_code is not None and effective_code.enable:
            return False
        effective_ppt = ppt if ppt is not None else self._config.ppt
        if effective_ppt is not None and effective_ppt.enable:
            return False
        return self._get_refiner(llm, for_refine=True) is not None

    async def _maybe_retry_final_refine_on_dup_h2(
        self,
        doc: MergedDocument,
        output_dir: Path,
        llm: LLMConfig | None,
        report_fn: ReportFn,
        cache: LLMCache,
        llm_cfg: LLMConfig,
        quality: QualityReport | None,
        *,
        initial_truncated: bool,
        include_titles: bool = True,
    ) -> tuple[MergedDocument, bool]:
        """A-2 信号 4：final_refine 输出仍有重复 H2 → 带提示重做一次。

        重试流程：
        - 检测 `doc.markdown` 中出现 ≥ 2 次的 H2 标题
        - 无重复 → 直接返回（no-op）
        - 有重复 → 构造 retry_hint，调 `_do_final_refine(retry_hint=...)`
        - 比较两轮的重复 H2 数量，保留更少的那份；结果回写 quality report
        - 重试截断 / 重试反而更糟 → 保留首轮

        返回 `(文档, 是否截断)`。首轮已截断时不触发重试，直接原路返回。
        """
        if initial_truncated:
            return doc, initial_truncated

        first_dups = find_duplicate_h2_titles(doc.markdown)
        if not first_dups:
            return doc, initial_truncated

        titles = "：" + ", ".join(first_dups) if include_titles else ""
        hint = (
            f"输出仍有 {len(first_dups)} 个重复的 `##` 二级标题{titles}。"
            "请按 system 规则 2 清理——"
            "若两次出现的内容几乎一样（跨页拍照重叠导致），保留靠前的；"
            "若前一份明显被 OCR 截断（乱码/半句），改保留靠后的完整版。"
            "重复的标题必须合并为一次，正文也按完整版保留。"
        )
        logger.info(
            "final_refine 重复 H2 重试 (%d 个)",
            len(first_dups),
        )
        retry_doc, retry_trunc = await self._do_final_refine(
            MergedDocument(
                markdown=doc.markdown,
                images=doc.images,
                gaps=[],
            ),
            output_dir, llm, report_fn, cache, llm_cfg,
            retry_hint=hint,
        )
        if retry_trunc:
            logger.warning(
                "final_refine 重复 H2 重试截断，保留首轮",
            )
            if quality is not None:
                await quality.add(QualityIssue(
                    stage="llm_final_refine",
                    code="llm.final_duplicate_h2_retry",
                    severity="warn",
                    message="重复 H2 重试截断，已保留首轮结果",
                    metadata={
                        "first_dup_count": len(first_dups),
                        "retry_truncated": True,
                        "kept_retry": False,
                    },
                ))
            return doc, initial_truncated

        retry_dups = find_duplicate_h2_titles(retry_doc.markdown)
        if quality is not None:
            await quality.add(QualityIssue(
                stage="llm_final_refine",
                code="llm.final_duplicate_h2_retry",
                severity="info",
                message=(
                    f"重复 H2 重试：{len(first_dups)} → {len(retry_dups)} 个"
                ),
                metadata={
                    "first_dup_count": len(first_dups),
                    "retry_dup_count": len(retry_dups),
                    "kept_retry": len(retry_dups) < len(first_dups),
                },
            ))
        if len(retry_dups) < len(first_dups):
            # 重试更干净 → 采用；保留原 images，合并 gaps
            return MergedDocument(
                markdown=retry_doc.markdown,
                images=doc.images,
                gaps=doc.gaps + retry_doc.gaps,
            ), retry_trunc
        return doc, initial_truncated

    async def _do_final_refine(
        self,
        doc: MergedDocument,
        output_dir: Path,
        llm: LLMConfig | None,
        report_fn: ReportFn,
        cache: LLMCache,
        llm_cfg: LLMConfig,
        *,
        retry_hint: str = "",
        page_names: Collection[str] | None = None,
    ) -> tuple[MergedDocument, bool]:
        """整篇文档级精修（去跨段重复 + 页眉水印）。

        retry_hint 非空时视为 A-2 重试：强制 single-chunk（整篇看）+
        绕过缓存（旧结果已经被检测为有问题），把 hint 透传给 prompt。
        """
        refiner = self._get_refiner(llm)
        # 用请求级 llm 快照判开关（非启动默认），与 _get_refiner 一致（#30 U6）
        effective_llm = llm if llm is not None else self._config.llm
        if (
            not effective_llm.enable_final_refine
            or refiner is None
        ):
            return doc, False

        return await self._final_refine(
            refiner, doc, output_dir, report_fn, cache, llm_cfg,
            retry_hint=retry_hint, page_names=page_names,
        )

    async def _final_refine(  # noqa: C901
        self,
        refiner: LLMRefiner,
        doc: MergedDocument,
        output_dir: Path,
        report_fn: ReportFn,
        cache: LLMCache,
        llm_cfg: LLMConfig,
        *,
        retry_hint: str = "",
        page_names: Collection[str] | None = None,
    ) -> tuple[MergedDocument, bool]:
        """整篇文档级精修，失败时回退到原文。返回 (文档, 是否截断)。

        带磁盘缓存：命中直接返回，miss 才真正调 LLM 并落盘。
        大文档按 <!-- page: --> 边界切成多块并行调用，降低墙钟。

        retry_hint 非空（A-2 重跑）时：
        - 跳过缓存命中判断（旧结果已被检测为有问题）
        - 强制 single-chunk（重复 H2 这类问题是跨段全局问题，必须整篇看）
        - 不写缓存（重试结果不应覆盖后续真实运行）
        - 不覆盖 debug/final_refined.md（保留首轮输出供对比）
        """
        if not hasattr(refiner, "final_refine"):
            return doc, False

        is_retry = bool(retry_hint)
        policy = current_egress_policy()
        guard = (policy.guard if policy is not None and policy.document_mode else None)
        if policy is not None and policy.block_cloud:
            return replace(doc, markdown=_protect_reply_source(doc.markdown)), False
        previous_edits = len(policy.reply_source_edits) if policy else 0
        checked_input, input_incomplete = await asyncio.to_thread(
            _check_untrusted_reply, RefinedResult(markdown=doc.markdown), guard,
            trusted_text=doc.markdown,
        )
        if checked_input is None or (policy is not None and policy.block_cloud):
            return replace(doc, markdown=_protect_reply_source(doc.markdown)), False
        if guard is not None:
            doc = replace(doc, markdown=checked_input.markdown)
        if policy is not None and len(policy.reply_source_edits) > previous_edits:
            policy.reply_redaction_fallback = True
            return doc, False

        # 先查缓存 — 整文档级精修通常是最昂贵的一步
        # cache key 以完整 markdown 为准，分块是纯实现细节、对缓存透明
        # 重试路径绕过缓存：旧结果已被质量检测判定为有问题
        if cache.enabled and not is_retry:
            cached = cache.get_final(
                model=llm_cfg.model,
                api_base=llm_cfg.api_base,
                markdown=doc.markdown,
            )
            if cached is not None:
                previous_edits = len(policy.reply_source_edits) if policy else 0
                checked_cached, cache_incomplete = await asyncio.to_thread(
                    _check_untrusted_reply, cached, guard, trusted_text=doc.markdown,
                )
                if (checked_cached is None
                        or (policy is not None and policy.block_cloud)):
                    return replace(
                        doc, markdown=_protect_reply_source(doc.markdown),
                    ), False
                if (policy is not None
                        and len(policy.reply_source_edits) > previous_edits):
                    policy.reply_redaction_fallback = True
                    return replace(
                        doc, markdown=_protect_reply_source(doc.markdown),
                    ), False
                if cache_incomplete:
                    cached = None
                else:
                    if not (
                        _preserves_protected_records(
                            doc.markdown, checked_cached.markdown,
                        )
                        if guard is not None else preserves_plain_records(
                            doc.markdown, checked_cached.markdown,
                        )
                    ):
                        _mark_record_preservation_failure()
                        cache.discard_final(
                            model=llm_cfg.model, api_base=llm_cfg.api_base,
                            markdown=doc.markdown,
                        )
                        return doc, False
                    if checked_cached != cached:
                        cache.put_final(
                            model=llm_cfg.model, api_base=llm_cfg.api_base,
                            markdown=doc.markdown, result=checked_cached,
                        )
                    cached = checked_cached
            if cached is not None:
                logger.info(
                    "LLM 整文档精修缓存命中 input_len=%d",
                    len(doc.markdown),
                )
                return MergedDocument(
                    markdown=cached.markdown,
                    images=doc.images,
                    gaps=doc.gaps + cached.gaps,
                ), False

        # 决定是否分块：文档够大 + 配置允许（重试路径强制 single chunk）
        if is_retry:
            chunks = [doc.markdown]
        else:
            n_chunks = max(1, int(llm_cfg.final_refine_chunks))
            if (
                n_chunks <= 1
                or len(doc.markdown) < llm_cfg.final_refine_min_chars
            ):
                chunks = [doc.markdown]
            else:
                chunks = _split_by_page_markers(doc.markdown, n_chunks, page_names)
                # 切分失败（页边界不足以支撑 N 块）则回退单次
                if len(chunks) <= 1:
                    chunks = [doc.markdown]

        report_fn(
            "final_refine", 0, len(chunks),
            (
                "整篇文档级精修（重试）..."
                if is_retry
                else (
                    f"整篇文档级精修...（{len(chunks)} 块并行）"
                    if len(chunks) > 1 else "整篇文档级精修..."
                )
            ),
            message_key=(
                "progress.finalRefine"
                if is_retry or len(chunks) == 1
                else "progress.finalRefineChunks"
            ),
            message_params={"chunks": str(len(chunks))}
            if len(chunks) > 1 and not is_retry else {},
        )

        try:
            total = len(chunks)
            # 并行调用；任意一块失败或截断由后处理统一回退到原文
            results: list[RefinedResult | BaseException] = (
                await asyncio.gather(
                    *(
                        _final_refine_checked(
                            refiner, c, index=i + 1, total=total, retry_hint=retry_hint,
                        )
                        for i, c in enumerate(chunks)
                    ),
                    return_exceptions=True,
                )
            )
        except Exception:
            logger.warning(
                "整篇文档级精修调度失败，回退到原文",
                exc_info=_log_exception_details(),
            )
            return doc, False

        if policy is not None and policy.block_cloud:
            return doc, False

        # 汇总：任一块异常/截断 → 保守回退原文
        merged_parts: list[RefinedResult] = []
        merged_gaps: list[Gap] = []
        any_truncated = False
        result_incomplete = input_incomplete
        for i, r in enumerate(results):
            if isinstance(r, asyncio.CancelledError):
                # 取消须透传（项目约定 CancelledError 一路传播），不能当普通
                # "块失败"吞掉回退原文，否则破坏结构化取消 / 资源回收。
                raise r
            if isinstance(r, BaseException):
                if guard is not None:
                    logger.warning(
                        "整篇精修第 %d/%d 块失败，回退到原文", i + 1, len(chunks),
                    )
                else:
                    logger.warning(
                        "整篇精修第 %d/%d 块失败，回退到原文: %s",
                        i + 1, len(chunks), r,
                    )
                return doc, False
            if r.truncated:
                logger.warning(
                    "整篇精修第 %d/%d 块疑似截断，回退到原文",
                    i + 1, len(chunks),
                )
                return doc, True
            previous_edits = len(policy.reply_source_edits) if policy else 0
            checked_result, incomplete = await asyncio.to_thread(
                _check_untrusted_reply, r, guard, trusted_text=chunks[i],
            )
            result_incomplete = result_incomplete or incomplete
            if checked_result is None:
                return replace(doc, markdown=_protect_reply_source(doc.markdown)), False
            if policy is not None and len(policy.reply_source_edits) > previous_edits:
                policy.reply_redaction_fallback = True
                return replace(doc, markdown=_protect_reply_source(doc.markdown)), False
            r = checked_result
            if guard is not None and not _preserves_protected_records(
                chunks[i], r.markdown, prose=len(chunks) == 1,
            ):
                _mark_record_preservation_failure()
                return doc, False
            merged_parts.append(r)
            merged_gaps.extend(r.gaps)

        # 每个切点都在独立页标前，原分隔在前一块末尾。只补缺失部分，
        # 避免整篇替换换行或裁掉代码行末空格。
        joins = ["", *(_source_join(c, len(c)) for c in chunks[:-1])]
        merged_markdown = self._reassemble(
            merged_parts, doc, source_joins=joins,
        ).markdown
        if policy is not None and policy.block_cloud:
            return doc, False
        if not (
            _preserves_protected_records(doc.markdown, merged_markdown)
            if guard is not None else preserves_plain_records(
                doc.markdown, merged_markdown,
            )
        ):
            _mark_record_preservation_failure()
            return doc, False
        final_result = RefinedResult(
            markdown=merged_markdown,
            gaps=merged_gaps,
            truncated=False,
        )
        if is_retry:
            # 重试路径：另存文件便于对比，不覆盖首轮；不写缓存
            await self._save_debug(
                output_dir, "final_refined.retry.md", merged_markdown,
            )
        else:
            await self._save_debug(
                output_dir, "final_refined.md", merged_markdown,
            )
            # 真正成功才写缓存（重试路径跳过，避免污染主缓存）
            if not result_incomplete:
                cache.put_final(
                    model=llm_cfg.model,
                    api_base=llm_cfg.api_base,
                    markdown=doc.markdown,
                    result=final_result,
                )
        return MergedDocument(
            markdown=merged_markdown,
            images=doc.images,
            gaps=doc.gaps + merged_gaps,
        ), any_truncated

    @staticmethod
    def _engine_degraded_warnings(reason: str) -> list[PipelineWarning]:
        """引擎降级原因码（#96）转任务级结构化 warning（空原因返回空列表）。

        ``reason`` 由生产者在本任务 ensure() 时刻同步捕获并透传（**不**读共享 live
        标志），避免并发混模式任务互改引擎全局 degraded_reason 造成误报/漏报。返回
        i18n code+params（前端按 code 本地化渲染）；/ocr/status 另透 degraded_reason
        码供前端徽章本地化，两条通道各司其职。
        """
        if not reason:
            return []
        if reason in ("vl_no_server_python", "vl_server_python_missing"):
            return [PipelineWarning("vl_fell_back_to_local")]
        return [PipelineWarning("engine_degraded", {"reason": reason})]

    @staticmethod
    def _collect_warnings(
        refined_results: list[RefinedResult],
        all_gaps: list[Gap],
        final_truncated: bool,
    ) -> list[PipelineWarning]:
        """聚合所有警告信息（结构化 code+params，前端本地化渲染）。"""
        warnings: list[PipelineWarning] = []
        for i, r in enumerate(refined_results):
            if r.truncated:
                warnings.append(
                    PipelineWarning("segment_truncated", {"index": i + 1}),
                )
        if final_truncated:
            warnings.append(PipelineWarning("document_truncated"))
        for g in all_gaps:
            if not g.filled:
                warnings.append(
                    PipelineWarning(
                        "gap_unfilled", {"after_image": g.after_image},
                    ),
                )
        return warnings
