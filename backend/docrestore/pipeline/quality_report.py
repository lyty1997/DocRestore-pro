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

"""质量检测器：收集每阶段的异常信号，产出 `.quality_report.json`。

设计原则：
- **只收集，不重做**：A-1 阶段只把怀疑项记录下来。重做由 A-2 消费本模块的
  事件触发。
- **非阻塞**：所有检测都是只读 + 简单正则/统计，不引入 LLM 调用。
- **稳定的 code**：每个 issue 带 code 字段（如 `cleaner.high_garbage_ratio`），
  供 UI / 下游 A-2 路由 / 用户筛选。

用法：
    report = QualityReport()
    await report.add(QualityIssue(stage="cleaner", code="cleaner.high_garbage_ratio",
                                  page="page04725.JPG", severity="warn", ...))
    await report.dump_to_file(output_dir / ".quality_report.json")
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any

from docrestore.privacy.aliases import active_aliases, display_aliases
from docrestore.processing.cleaner import ui_button_lines
from docrestore.processing.heading_dedup import h2_title_counts

if TYPE_CHECKING:
    from docrestore.processing.code_diagnostics import CodeDiagnostic
    from docrestore.processing.code_file_grouping import SourceFile

logger = logging.getLogger(__name__)

DOCUMENT_NOT_READY = "本轮文档尚未完成核验或发布"
PRIVATE_OUTPUT_CONFLICT = "脱敏任务不能复用含原始证据或未确认脱敏报告的目录，请换目录"
PRIVATE_LEGACY_CACHE_CONFLICT = (
    "脱敏任务不能复用含旧版未验证 LLM 缓存的目录；旧缓存未删除，请换目录"
)
PRIVATE_LEGACY_DEBUG_CONFLICT = (
    "脱敏任务不能复用含旧版失败调试文件的目录；原文件未删除，请换目录"
)
PRIVATE_LEGACY_PROFILE_CONFLICT = (
    "脱敏任务不能复用含旧版性能剖析文件的目录；原文件未删除，请换目录"
)
PRIVATE_REUSE_CONFLICTS = frozenset({
    PRIVATE_OUTPUT_CONFLICT, PRIVATE_LEGACY_CACHE_CONFLICT,
    PRIVATE_LEGACY_DEBUG_CONFLICT, PRIVATE_LEGACY_PROFILE_CONFLICT,
})


def quality_report_allows_private_reuse(report: object) -> bool:
    """按生成时的摘录策略识别可发布报告，兼容无正文可泄露的旧零计数报告。"""
    if not isinstance(report, dict):
        return False
    if report.get("include_document_excerpts") is False:
        return isinstance(report.get("issues"), list) and isinstance(
            report.get("summary"), dict,
        )
    summary = report.get("summary")
    return (
        report.keys() <= {"summary", "issues", "include_document_excerpts"}
        and report.get("issues") == []
        and isinstance(summary, dict) and summary.get("total") == 0
        and summary.keys() <= {"total", "by_stage", "by_severity", "by_code"}
        and all(value == {} for key, value in summary.items() if key != "total")
    )


def validate_private_output_tree(output_dir: Path) -> None:
    """在创建任务或改动产物前检查整个复用目录，包括已排除的叶子。"""
    if output_dir.is_symlink():
        raise ValueError(PRIVATE_OUTPUT_CONFLICT)
    if not output_dir.exists():
        return

    def raise_walk_error(error: OSError) -> None:
        raise error

    for parent, directories, files in os.walk(output_dir, onerror=raise_walk_error):
        root = Path(parent)
        legacy_debug = root / "debug" / "error.txt"
        if legacy_debug.is_symlink() or legacy_debug.exists():
            raise ValueError(PRIVATE_LEGACY_DEBUG_CONFLICT)
        legacy_cache = root / ".llm_cache"
        if legacy_cache.is_symlink() or ".llm_cache" in files or (
            ".llm_cache" in directories and any(legacy_cache.iterdir())
        ):
            # 旧缓存没有按当前策略检查全部回复，不能作为脱敏交付的一部分。
            raise ValueError(PRIVATE_LEGACY_CACHE_CONFLICT)
        if "profile.json" in files or "profile.json" in directories:
            raise ValueError(PRIVATE_LEGACY_PROFILE_CONFLICT)
        if (".ppvl_runs" in directories or ".ppvl_runs" in files
                or ".quality_report.json" in directories
                or any((root / name).is_symlink() for name in directories)):
            raise ValueError(PRIVATE_OUTPUT_CONFLICT)
        if ".quality_report.json" in files:
            document_delivery_ready(root, private=True, registered=False)


def document_delivery_ready(
    directory: Path, *, private: bool, registered: bool,
) -> bool:
    """画布交付需要本轮质量摘要和已登记的结果，历史普通目录沿用原契约。"""
    evidence = directory / ".ppvl_runs"
    report = directory / ".quality_report.json"
    has_evidence = evidence.exists() or evidence.is_symlink()
    if (private and has_evidence) or report.is_symlink():
        raise ValueError(PRIVATE_OUTPUT_CONFLICT)
    codes: set[str] = set()
    if report.exists():
        if not report.is_file():
            raise ValueError(PRIVATE_OUTPUT_CONFLICT)
        try:
            saved = json.loads(report.read_bytes())
        except ValueError as exc:
            raise ValueError(PRIVATE_OUTPUT_CONFLICT) from exc
        if private and not quality_report_allows_private_reuse(saved):
            raise ValueError(PRIVATE_OUTPUT_CONFLICT)
        issues = saved.get("issues", []) if isinstance(saved, dict) else []
        if isinstance(issues, list):
            codes = {issue["code"] for issue in issues if isinstance(issue, dict)
                     and isinstance(issue.get("code"), str)}
    if {"ppvl.audit_pending", "privacy.processing_pending"} & codes:
        return False
    completion = {"ppvl.audit", "ppvl.audit_unavailable"}
    if has_evidence or codes & completion:
        return registered and bool(codes & completion)
    return registered or not private


_published_reports: ContextVar[tuple[Path, set[str]] | None] = ContextVar(
    "published_reports", default=None,
)


@contextmanager
def track_report_publications(root: Path, paths: set[str]) -> Iterator[None]:
    """同一任务的并行分册共享发布记录，其他转换互不影响。"""
    token = _published_reports.set((root, paths))
    try:
        yield
    finally:
        _published_reports.reset(token)


def _publish_report(path: Path, content: str) -> None:
    """将完整报告一次替换为当前状态，读者始终读到完整 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False,
    ) as f:
        temporary = Path(f.name)
        try:
            f.write(content)
            f.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@dataclass
class QualityIssue:
    """单条质量异常记录。"""

    stage: str
    """阶段名：`cleaner` / `merger` / `llm_segment` / `llm_final_refine`。"""

    code: str
    """稳定标识符，用于 UI 路由、A-2 重做策略、指标统计。"""

    severity: str = "warn"
    """`info` / `warn` / `error`。决定前端是否弹警示。"""

    message: str = ""
    """人类可读描述（中文）。"""

    page: str = ""
    """关联图片文件名（如 `page04725.JPG`），无关联时空。"""

    segment_index: int = 0
    """关联段号，无关联时 0。段号从 1 起计。"""

    metadata: dict[str, Any] = field(default_factory=dict)
    """额外结构化数据：统计值 / 阈值 / 触发上下文。"""

    timestamp: str = ""
    """ISO 8601 UTC 时间戳，由 add() 自动填充。"""


class QualityReport:
    """任务级质量报告收集器（线程/协程安全）。"""

    def __init__(
        self, *, include_document_excerpts: bool = True,
        page_key: Callable[[str], str] | None = None,
    ) -> None:
        self._issues: list[QualityIssue] = []
        self._lock = asyncio.Lock()
        self.include_document_excerpts = include_document_excerpts
        self._page_key = page_key

    def removal_metadata(self, removed: list[dict[str, object]]) -> dict[str, object]:
        """去重依据留在本机。隐私报告只导出记录数和可核对的位置。"""
        details = removed if self.include_document_excerpts else [
            {"kept_index": item["kept_index"], "removed_index": item["removed_index"]}
            for item in removed
        ]
        return {"count": len(removed), "details": details}

    async def add(self, issue: QualityIssue) -> None:
        """追加一条 issue；自动填充 timestamp。

        并发调用安全（内部 asyncio.Lock）。
        """
        if issue.page and self._page_key:
            issue = replace(issue, page=self._page_key(issue.page))
        if not issue.timestamp:
            issue.timestamp = datetime.now(UTC).isoformat()
        async with self._lock:
            self._issues.append(issue)
        logger.debug(
            "quality issue: stage=%s code=%s page=%s seg=%d sev=%s",
            issue.stage, issue.code, issue.page,
            issue.segment_index, issue.severity,
        )

    @property
    def issues(self) -> list[QualityIssue]:
        """返回内部列表的浅拷贝（诊断用，避免外部乱改）。"""
        return list(self._issues)

    def summary(self) -> dict[str, Any]:
        """聚合统计：总数 + 按 stage / severity 分类计数。"""
        by_stage = Counter(i.stage for i in self._issues)
        by_severity = Counter(i.severity for i in self._issues)
        by_code = Counter(i.code for i in self._issues)
        return {
            "total": len(self._issues),
            "by_stage": dict(by_stage),
            "by_severity": dict(by_severity),
            "by_code": dict(by_code),
        }

    def to_dict(self) -> dict[str, Any]:
        """完整 JSON 可序列化字典。"""
        issues = [asdict(i) for i in self._issues]
        if active_aliases.get() is not None:
            issues = [_display_issue_values(issue) for issue in issues]
        return {
            "include_document_excerpts": self.include_document_excerpts,
            "summary": self.summary(),
            "issues": issues,
        }

    async def dump_to_file(
        self, path: Path, *, incomplete_code: bool = False,
    ) -> None:
        """写入 JSON 文件（异步）。父目录不存在则创建。"""
        report = self.to_dict()
        if incomplete_code:
            report = protect_incomplete_code_report(report)
        content = json.dumps(
            report, ensure_ascii=False, indent=2,
        )
        await asyncio.to_thread(_publish_report, path, content)
        publication = _published_reports.get()
        if publication is not None:
            root, paths = publication
            # 脱敏临时目录不属于交付。最终副本沿用已发布待核验报告的位置。
            if path.is_relative_to(root):
                paths.add(path.relative_to(root).as_posix())
        if self.include_document_excerpts:
            logger.info(
                "质量报告写入: %s (共 %d 条 issue)",
                path, len(self._issues),
            )
        else:
            logger.info("质量报告写入（共 %d 条 issue）", len(self._issues))


def _display_issue_values(value: Any) -> Any:
    """质量元数据支持任意 JSON 类型，在 JSON 序列化前展开其中的代号引用。"""
    if isinstance(value, str):
        return display_aliases(value)
    if isinstance(value, (list, tuple)):
        return [_display_issue_values(item) for item in value]
    if isinstance(value, dict):
        return {
            display_aliases(k) if isinstance(k, str) else k: _display_issue_values(v)
            for k, v in value.items()
        }
    return value


_SAFE_CODE_REPORT_ISSUES = {
    "code.render.path_safety_fallback": (
        "code_render", "warn", "代码文件路径处理失败或降级，来源已隐藏",
    ),
    "cleaner.near_empty": ("cleaner", "warn", "清洗后文本近乎为空，请核对来源"),
    "cleaner.high_garbage_ratio": ("cleaner", "warn", "清洗阶段移除比例过高"),
    "cleaner.repeat_review": ("cleaner", "warn", "OCR 结果仍含超长重复，请核对来源"),
    "cleaner.paragraph_repeat_review": (
        "cleaner", "warn", "相邻同文段落已保留，请核对来源",
    ),
    "llm.repeat_review_skipped": (
        "llm_segment", "warn", "长重复未确认，已跳过受影响的模型处理",
    ),
    "render.source_image_missing": ("render", "warn", "已引用的源插图文件缺失"),
}


def protect_incomplete_code_report(report: dict[str, object]) -> dict[str, object]:
    """未完成检查的代码报告只交付已知问题类型和数值，不信任自由文本。"""
    original = report.get("issues")
    if not isinstance(original, list):
        raise ValueError("未完成的代码质量报告无效")
    safe_issues = [_protected_code_issue(entry) for entry in original]
    if not any(
        item["code"] == "privacy.entity_check_incomplete" for item in safe_issues
    ):
        safe_issues.append(_protected_code_issue({
            "code": "privacy.entity_check_incomplete",
        }))
    by_stage = Counter(str(item["stage"]) for item in safe_issues)
    by_severity = Counter(str(item["severity"]) for item in safe_issues)
    by_code = Counter(str(item["code"]) for item in safe_issues)
    return {
        "include_document_excerpts": False,
        "summary": {"total": len(safe_issues), "by_stage": dict(by_stage),
                    "by_severity": dict(by_severity), "by_code": dict(by_code)},
        "issues": safe_issues,
    }


def _protected_code_issue(entry: object) -> dict[str, object]:
    """只保留已知静态说明和数值；未知条目显式降为隐藏详情。"""
    numeric_keys = {
        "line_count", "line_no_range", "source_page_count", "source_column_count",
        "failing_lines", "syntax_errors", "semantic_errors", "duration_ms",
        "count", "page_number", "raw_chars", "cleaned_chars",
    }
    item = entry if isinstance(entry, dict) else {}
    code = item.get("code")
    risk = _CODE_FLAG_RISKS.get(code) if isinstance(code, str) else None
    if risk is not None:
        stage, code, severity = risk.stage, risk.code, risk.severity
        message = risk.message.format(path="（来源已隐藏）")
    elif isinstance(code, str) and code in _SAFE_CODE_REPORT_ISSUES:
        stage, severity, message = _SAFE_CODE_REPORT_ISSUES[code]
    elif code == "privacy.entity_check_incomplete":
        stage, severity = "privacy", "warn"
        message = "实体脱敏检查未完成，报告已隐藏未核查的来源和诊断细节"
    else:
        stage, code, severity = "quality", "quality.detail_hidden", "warn"
        message = "实体脱敏检查未完成，此质量问题的详细来源已隐藏"
    metadata: dict[str, object] = {}
    values = item.get("metadata")
    if isinstance(values, dict):
        for key in numeric_keys:
            value = values.get(key)
            if type(value) is int:
                metadata[key] = value
            elif isinstance(value, list) and all(type(v) is int for v in value):
                metadata[key] = value
    segment_index = item.get("segment_index")
    return {
        "stage": stage, "code": code, "severity": severity, "message": message,
        "page": "", "segment_index": (
            segment_index if type(segment_index) is int else 0
        ),
        "metadata": metadata, "timestamp": "",
    }


def report_has_issue(
    report: dict[str, object], code: str, *, prefix: bool = False,
) -> bool:
    """检查质量报告的稳定代码；不依赖来源字段或显示文字。"""
    issues = report.get("issues")
    if not isinstance(issues, list):
        return False
    return any(
        isinstance(item, dict) and isinstance(item.get("code"), str)
        and (item["code"].startswith(code) if prefix else item["code"] == code)
        for item in issues
    )


# --- 具体检测器：无状态函数，直接调用写入 report ---

def find_ui_noise(markdown: str, *, streamed_source: str = "") -> list[str]:
    """只报告示例外的独立语言按钮。切段时同名来源行留到整篇核对。"""
    if "复制代码" not in markdown:
        return []
    pending = Counter(m[0].strip() for _, m, _ in ui_button_lines(streamed_source))
    hits = []
    for _, match, protected in ui_button_lines(markdown):
        if not protected and match["language"]:
            line = match[0].strip()
            if pending[line]:
                pending[line] -= 1
            else:
                hits.append(line)
    return hits


def find_duplicate_h2_titles(markdown: str) -> list[str]:
    """返回出现 ≥ 2 次的 H2 标题列表（按字母序）。

    A-2 信号 4 / final_refine 质量检测共用。
    """
    if "##" not in markdown:
        return []
    return sorted(t for t, count in h2_title_counts(markdown).items() if count >= 2)


async def detect_cleaner_quality(
    report: QualityReport,
    page_name: str,
    raw_text: str,
    cleaned_text: str,
    *,
    garbage_ratio_threshold: float = 0.15,
    min_content_chars: int = 30,
) -> None:
    """cleaner 阶段：检测被大量删除（OCR 整页烂）或清洗后近乎空。

    - `cleaner.high_garbage_ratio`：raw 被删除 ≥ 15% 字符
    - `cleaner.near_empty`：cleaned 少于 30 字符
    """
    raw_len = len(raw_text)
    cleaned_len = len(cleaned_text)

    if cleaned_len < min_content_chars and raw_len >= min_content_chars:
        await report.add(QualityIssue(
            stage="cleaner",
            code="cleaner.near_empty",
            severity="warn",
            message=(
                f"清洗后文本近乎为空（{cleaned_len} 字），"
                f"疑似 OCR 整页识别失败"
            ),
            page=page_name,
            metadata={"raw_chars": raw_len, "cleaned_chars": cleaned_len},
        ))
        return

    if raw_len > 0:
        removed_ratio = (raw_len - cleaned_len) / raw_len
        if removed_ratio >= garbage_ratio_threshold:
            await report.add(QualityIssue(
                stage="cleaner",
                code="cleaner.high_garbage_ratio",
                severity="warn",
                message=(
                    f"清洗阶段移除比例 {removed_ratio:.0%} ≥ "
                    f"{garbage_ratio_threshold:.0%}，疑似 OCR 质量差"
                ),
                page=page_name,
                metadata={
                    "raw_chars": raw_len,
                    "cleaned_chars": cleaned_len,
                    "removed_ratio": round(removed_ratio, 3),
                    "threshold": garbage_ratio_threshold,
                },
            ))


async def detect_merger_quality(
    report: QualityReport,
    prev_page_name: str,
    curr_page_name: str,
    overlap_lines: int,
    similarity: float,
) -> None:
    """merger 阶段：相邻页合并后的重叠质量。

    - `merger.weak_overlap`：similarity 在 0.3-0.8 之间（疑似漏合/误合边界）
    """
    if overlap_lines == 0 and 0.3 <= similarity < 0.8:
        await report.add(QualityIssue(
            stage="merger",
            code="merger.weak_overlap",
            severity="info",
            message=(
                f"页面 {prev_page_name} → {curr_page_name} 相似度 "
                f"{similarity:.2f} 但未合并，可能跨页重复未清"
            ),
            page=curr_page_name,
            metadata={
                "prev_page": prev_page_name,
                "similarity": round(similarity, 3),
                "overlap_lines": overlap_lines,
            },
        ))


async def detect_llm_segment_quality(
    report: QualityReport,
    segment_index: int,
    *,
    truncated: bool,
    fallback_to_raw: bool,
    output_markdown: str,
    streamed_source: str = "",
) -> None:
    """LLM 段级精修：截断 / 降级回退 / UI 噪音残留。"""
    if fallback_to_raw:
        await report.add(QualityIssue(
            stage="llm_segment",
            code="llm.seg_fallback_to_raw",
            severity="warn",
            message=f"段 {segment_index} LLM 调用失败，回退到原文",
            segment_index=segment_index,
        ))
        return

    if truncated:
        await report.add(QualityIssue(
            stage="llm_segment",
            code="llm.seg_truncated",
            severity="warn",
            message=f"段 {segment_index} LLM 输出因 token 上限截断",
            segment_index=segment_index,
        ))

    residual_hits = find_ui_noise(output_markdown, streamed_source=streamed_source)
    if residual_hits:
        message = f"段 {segment_index} 输出仍含 UI 噪音 {len(residual_hits)} 处"
        if report.include_document_excerpts:
            message += f"（示例：{residual_hits[0]!r}）"
        await report.add(QualityIssue(
            stage="llm_segment",
            code="llm.seg_ui_noise_residual",
            severity="info",
            message=message,
            segment_index=segment_index,
            metadata={"count": len(residual_hits)},
        ))


async def detect_final_refine_quality(
    report: QualityReport,
    output_markdown: str,
) -> None:
    """final_refine 阶段：UI 噪音残留 + 重复 H2 标题。"""
    residual_hits = find_ui_noise(output_markdown)
    if residual_hits:
        await report.add(QualityIssue(
            stage="llm_final_refine",
            code="llm.final_ui_noise_residual",
            severity="warn",
            message=(
                f"整篇精修后仍含 UI 噪音 {len(residual_hits)} 处，"
                "prompt 规则未命中"
            ),
            metadata={"count": len(residual_hits)},
        ))

    # H2 重复检测
    duplicates = find_duplicate_h2_titles(output_markdown)
    if duplicates:
        message = f"整篇精修后存在重复 H2 标题 {len(duplicates)} 个"
        if report.include_document_excerpts:
            examples = ", ".join(duplicates[:3])
            message += "：" + examples + ("..." if len(duplicates) > 3 else "")
            metadata: dict[str, object] = {"duplicates": duplicates}
        else:
            metadata = {"count": len(duplicates)}
        await report.add(QualityIssue(
            stage="llm_final_refine",
            code="llm.final_duplicate_h2",
            severity="warn",
            message=message,
            metadata=metadata,
        ))


async def detect_code_mode_quality(
    report: QualityReport,
    sources: list[SourceFile],
    *,
    skipped_paths: list[tuple[str, str]] | None = None,
    diagnostics: list[CodeDiagnostic] | None = None,
) -> None:
    """代码模式：汇总 SourceFile / PageColumn / CodeColumn 的风险 flags。

    只读取已有产物，不重新推断分组质量。``merged_pages`` 只作为规模信息
    记录，不单独产生 issue。
    """
    for src in sources:
        flags = _collect_source_code_flags(src)
        if not flags:
            continue
        await _record_source_flag_issues(report, src, flags)

    for raw_path, reason in skipped_paths or []:
        if not report.include_document_excerpts:
            await report.add(QualityIssue(
                stage="code_render", code="code.render.path_safety_fallback",
                severity="warn", message="代码文件路径处理失败或降级",
            ))
            continue
        await report.add(QualityIssue(
            stage="code_render",
            code="code.render.path_safety_fallback",
            severity="warn",
            message=f"代码文件路径 {raw_path!r} 因 {reason} 降级到 _unknown",
            metadata={"path": raw_path, "reason": reason},
        ))

    for diagnostic in diagnostics or []:
        await _record_code_diagnostic_issue(report, diagnostic)


def _collect_source_code_flags(src: SourceFile) -> list[str]:
    """收集单个 SourceFile 及其来源 column 的 flags，保留出现顺序。"""
    flags: list[str] = []
    seen: set[str] = set()

    def add(flag: str) -> None:
        if flag and flag not in seen:
            seen.add(flag)
            flags.append(flag)

    for flag in src.flags:
        add(flag)
    for page in src.pages:
        for flag in page.meta.flags:
            add(flag)
        for flag in page.column.flags:
            add(flag)
    return flags


async def _record_source_flag_issues(
    report: QualityReport,
    src: SourceFile,
    flags: list[str],
) -> None:
    """按稳定 code 聚合单文件 flags，并写入质量报告。"""
    source_pages = [
        f"{p.page_stem}.col{p.column_index}" for p in src.pages
    ]
    metadata: dict[str, Any] = {
        "path": src.path,
        "filename": src.filename,
        "language": src.language,
        "line_count": src.line_count,
        "line_no_range": list(src.line_no_range),
        "source_page_count": len(src.pages),
        "source_column_count": len(set(source_pages)),
        "source_pages": source_pages,
        "flags": flags,
    }

    grouped: dict[str, list[str]] = {}
    risks_by_code: dict[str, _CodeFlagRisk] = {}
    for flag in flags:
        risk = _classify_code_flag(flag)
        if risk is None:
            continue
        grouped.setdefault(risk.code, []).append(flag)
        risks_by_code[risk.code] = risk

    for code, matched_flags in grouped.items():
        risk = risks_by_code[code]
        issue_metadata = dict(metadata)
        issue_metadata["matched_flags"] = matched_flags
        if code == "code.merge.line_disagreement":
            locations = _code_disagreement_locations(src)
            issue_metadata["count"] = len(locations)
            if report.include_document_excerpts:
                issue_metadata["locations"] = locations
        elif code == "code.line.repeat_review":
            locations = _code_repeat_locations(src)
            issue_metadata["count"] = len(locations)
            if report.include_document_excerpts:
                issue_metadata["locations"] = locations
        elif code.startswith("code.column_ocr."):
            affected = [
                {"page": page.page_stem, "column": page.column_index}
                for page in src.pages if code in page.column.flags
            ]
            issue_metadata["count"] = len(affected)
            if report.include_document_excerpts:
                issue_metadata["affected_columns"] = affected
        await report.add(QualityIssue(
            stage=risk.stage,
            code=code,
            severity=risk.severity,
            message=risk.message.format(path=src.path),
            metadata=issue_metadata,
        ))


def _code_repeat_locations(src: SourceFile) -> list[dict[str, object]]:
    """定位代码行重复线索，仅输出坐标，不复制候选文字。"""
    from docrestore.processing.cleaner import OCRCleaner

    checker = OCRCleaner()
    return [
        {
            "page": page.page_stem,
            "column": page.column_index,
            "line_no": line.line_no,
            "bbox": list(line.bbox) if line.bbox is not None else None,
        }
        for page in src.pages for line in page.column.lines
        if checker.has_suspected_degenerate_run(line.text)
    ]


def _code_disagreement_locations(src: SourceFile) -> list[dict[str, object]]:
    """输出有分歧的行号和来源框，不复制未经确认的代码候选。"""
    observations: dict[int, list[tuple[str, dict[str, object]]]] = {}
    for page in src.pages:
        for line in page.column.lines:
            position: dict[str, object] = {
                "page": page.page_stem,
                "column": page.column_index,
                "bbox": list(line.bbox) if line.bbox is not None else None,
            }
            observations.setdefault(line.line_no, []).append((
                " " * line.indent + line.text, position,
            ))
    return [
        {"line_no": number, "observations": [position for _, position in rows]}
        for number, rows in sorted(observations.items())
        if len({text for text, _ in rows}) > 1
    ]


async def _record_code_diagnostic_issue(
    report: QualityReport,
    diagnostic: CodeDiagnostic,
) -> None:
    """把代码诊断结果写入质量报告。"""
    risk = _classify_code_diagnostic(diagnostic.status)
    if risk is None:
        return
    await report.add(QualityIssue(
        stage=risk.stage,
        code=risk.code,
        severity=risk.severity,
        message=risk.message.format(path=diagnostic.path),
        metadata={
            "path": diagnostic.path,
            "language": diagnostic.language,
            "status": diagnostic.status,
            "category": diagnostic.category,
            "summary": diagnostic.summary,
            "failing_lines": diagnostic.failing_lines,
            "syntax_errors": diagnostic.syntax_errors,
            "semantic_errors": diagnostic.semantic_errors,
            "tool": diagnostic.tool,
            "duration_ms": diagnostic.duration_ms,
        },
    ))


@dataclass(frozen=True)
class _CodeFlagRisk:
    code: str
    stage: str
    severity: str
    message: str


_CODE_FLAG_RISKS: dict[str, _CodeFlagRisk] = {
    "code.line.repeat_review": _CodeFlagRisk(
        code="code.line.repeat_review",
        stage="code_assembly",
        severity="warn",
        message="代码文件 {path} 存在超长重复行，已保留并待核对来源",
    ),
    "code.column_ocr.difference": _CodeFlagRisk(
        code="code.column_ocr.difference",
        stage="code_assembly",
        severity="warn",
        message="代码文件 {path} 的二次 OCR 与首轮不一致，组装使用首轮，请复核",
    ),
    "code.column_ocr.empty": _CodeFlagRisk(
        code="code.column_ocr.empty",
        stage="code_assembly",
        severity="warn",
        message="代码文件 {path} 的二次 OCR 无行级结果，组装使用首轮",
    ),
    "code.column_ocr.unavailable": _CodeFlagRisk(
        code="code.column_ocr.unavailable",
        stage="code_assembly",
        severity="warn",
        message="代码文件 {path} 的二次 OCR 裁图不可用，组装使用首轮",
    ),
    "code.merge.line_disagreement": _CodeFlagRisk(
        code="code.merge.line_disagreement",
        stage="code_grouping",
        severity="warn",
        message="代码文件 {path} 的同行号来源存在分歧，所选文本待复核",
    ),
    "code.group.overlap_weak": _CodeFlagRisk(
        code="code.group.overlap_weak",
        stage="code_grouping",
        severity="warn",
        message="代码文件 {path} 的部分跨页重叠尚未确认",
    ),
    "code.group.overlap_conflict": _CodeFlagRisk(
        code="code.group.overlap_conflict",
        stage="code_grouping",
        severity="warn",
        message="代码文件 {path} 的跨页来源存在冲突，需复核分组",
    ),
    "code.group.orphan_ambiguous": _CodeFlagRisk(
        code="code.group.orphan_ambiguous",
        stage="code_grouping",
        severity="warn",
        message="代码文件 {path} 存在多个可能的归属，已独立保留并待复核",
    ),
    "code.group.identity_unconfirmed": _CodeFlagRisk(
        code="code.group.identity_unconfirmed",
        stage="code_grouping",
        severity="warn",
        message="代码文件 {path} 的来源身份尚未确认，已独立保留并待复核",
    ),
    "code.refine.truncated": _CodeFlagRisk(
        code="code.refine.truncated",
        stage="code_refine",
        severity="warn",
        message="代码文件 {path} 的 LLM 精修被 token 上限截断，已回退原文",
    ),
    "code.grouping.large_gap_collapsed": _CodeFlagRisk(
        code="code.grouping.large_gap_collapsed",
        stage="code_grouping",
        severity="warn",
        message="代码文件 {path} 存在大段行号缺口折叠，请人工复核来源页",
    ),
    "code.grouping.missing_line_nos": _CodeFlagRisk(
        code="code.grouping.missing_line_nos",
        stage="code_grouping",
        severity="info",
        message="代码文件 {path} 存在缺失行号，可能是 OCR 漏行或拍照缺页",
    ),
    "code.grouping.no_filename": _CodeFlagRisk(
        code="code.grouping.no_filename",
        stage="code_grouping",
        severity="warn",
        message="代码文件 {path} 缺少可信文件名，已降级为未知文件",
    ),
    "code.assembly.unpaired_codes": _CodeFlagRisk(
        code="code.assembly.unpaired_codes",
        stage="code_assembly",
        severity="info",
        message="代码文件 {path} 的部分 OCR 文本未能配对到行号",
    ),
    "code.assembly.line_gap_count": _CodeFlagRisk(
        code="code.assembly.line_gap_count",
        stage="code_assembly",
        severity="info",
        message="代码文件 {path} 的来源 column 存在行号缺口",
    ),
    "code.assembly.suspect_line_number": _CodeFlagRisk(
        code="code.assembly.suspect_line_number",
        stage="code_assembly",
        severity="warn",
        message="代码文件 {path} 有孤立低置信数字未作为行号，需复核原图",
    ),
    "code.assembly.no_char_width": _CodeFlagRisk(
        code="code.assembly.no_char_width",
        stage="code_assembly",
        severity="warn",
        message="代码文件 {path} 的来源 column 无法估算字符宽度",
    ),
    "code.assembly.no_line_height": _CodeFlagRisk(
        code="code.assembly.no_line_height",
        stage="code_assembly",
        severity="warn",
        message="代码文件 {path} 的来源 column 无法估算行高",
    ),
    "code.tab_unreadable": _CodeFlagRisk(
        code="code.meta.tab_unreadable",
        stage="code_meta",
        severity="warn",
        message="代码文件 {path} 的来源页存在不可读 tab / 文件名",
    ),
    "code.tab_only_fallback": _CodeFlagRisk(
        code="code.meta.tab_only_fallback",
        stage="code_meta",
        severity="info",
        message="代码文件 {path} 的部分路径来自 tab 兜底，可信度低于 breadcrumb",
    ),
    "code.breadcrumb_missing": _CodeFlagRisk(
        code="code.meta.breadcrumb_missing",
        stage="code_meta",
        severity="info",
        message="代码文件 {path} 的来源页缺少 breadcrumb",
    ),
    "code.breadcrumb_path_missing": _CodeFlagRisk(
        code="code.meta.breadcrumb_path_missing",
        stage="code_meta",
        severity="info",
        message="代码文件 {path} 的来源页 breadcrumb 缺少完整路径",
    ),
    "code.path_inferred_from_peer": _CodeFlagRisk(
        code="code.meta.path_inferred_from_peer",
        stage="code_meta",
        severity="info",
        message="代码文件 {path} 的部分路径由同图其他 column 推断",
    ),
    "code.path_segments_recovered": _CodeFlagRisk(
        code="code.meta.path_segments_recovered",
        stage="code_meta",
        severity="info",
        message="代码文件 {path} 的部分路径分段由同图上下文恢复",
    ),
    "code.noise.filtered_ui_lines": _CodeFlagRisk(
        code="code.noise.filtered_ui_lines",
        stage="code_postfix",
        severity="info",
        message="代码文件 {path} 的 IDE UI 噪声行已在 OCR 后处理中置空",
    ),
    "code.noise.filtered_ocr_glyphs": _CodeFlagRisk(
        code="code.noise.filtered_ocr_glyphs",
        stage="code_postfix",
        severity="info",
        message="代码文件 {path} 的孤立 OCR 伪字形噪声行已在 OCR 后处理中置空",
    ),
    "code.ocr_postfix.line_count_preserved": _CodeFlagRisk(
        code="code.ocr_postfix.line_count_preserved",
        stage="code_postfix",
        severity="info",
        message="代码文件 {path} 的 OCR 后处理保留了原始行数",
    ),
    "code.diagnostic.syntax_dirty": _CodeFlagRisk(
        code="code.diagnostic.syntax_dirty",
        stage="code_diagnostic",
        severity="warn",
        message="代码文件 {path} 存在语法诊断失败行，需进入 LLM 修复窗口",
    ),
    "code.diagnostic.semantic_dirty": _CodeFlagRisk(
        code="code.diagnostic.semantic_dirty",
        stage="code_diagnostic",
        severity="info",
        message="代码文件 {path} 存在语义诊断失败，可能缺少项目上下文或依赖",
    ),
    "code.diagnostic.tool_unavailable": _CodeFlagRisk(
        code="code.diagnostic.tool_unavailable",
        stage="code_diagnostic",
        severity="info",
        message="代码文件 {path} 的诊断工具不可用，已跳过该语言检查",
    ),
    "code.diagnostic.failed": _CodeFlagRisk(
        code="code.diagnostic.failed",
        stage="code_diagnostic",
        severity="warn",
        message="代码文件 {path} 的诊断命令运行失败",
    ),
    "code.repair.truncated": _CodeFlagRisk(
        code="code.repair.truncated",
        stage="code_repair",
        severity="warn",
        message="代码文件 {path} 的 scoped repair 输出被截断，已回退该窗口",
    ),
    "code.repair.unresolved": _CodeFlagRisk(
        code="code.repair.unresolved",
        stage="code_repair",
        severity="info",
        message="代码文件 {path} 的 scoped repair 存在证据不足的未解决项",
    ),
    "code.repair.reject_diagnostic_worse": _CodeFlagRisk(
        code="code.repair.reject_diagnostic_worse",
        stage="code_repair",
        severity="warn",
        message="代码文件 {path} 的 scoped repair 诊断结果恶化，已回退 patch",
    ),
    "code.repair.skipped_large_file_no_window": _CodeFlagRisk(
        code="code.repair.skipped_large_file_no_window",
        stage="code_repair",
        severity="info",
        message="代码文件 {path} 过大且缺少诊断窗口，已跳过整文件 LLM 精修",
    ),
    "code.audit.reject_readonly_patch": _CodeFlagRisk(
        code="code.audit.reject_readonly_patch",
        stage="code_audit",
        severity="warn",
        message="代码文件 {path} 的全文件审计 patch 试图修改只读范围，已回退",
    ),
    "code.audit.reject_diagnostic_worse": _CodeFlagRisk(
        code="code.audit.reject_diagnostic_worse",
        stage="code_audit",
        severity="warn",
        message="代码文件 {path} 的全文件审计 patch 导致诊断恶化，已回退",
    ),
    "code.audit.truncated": _CodeFlagRisk(
        code="code.audit.truncated",
        stage="code_audit",
        severity="warn",
        message="代码文件 {path} 的全文件审计输出被截断，已回退",
    ),
    "code.audit.candidate_ranges": _CodeFlagRisk(
        code="code.audit.candidate_ranges",
        stage="code_audit",
        severity="info",
        message="代码文件 {path} 的全文件审计发现未授权候选修复范围",
    ),
}

_CODE_FLAG_PREFIX_RISKS: tuple[tuple[str, str], ...] = (
    ("code.merge.line_disagreement=", "code.merge.line_disagreement"),
    ("code.grouping.missing_line_nos=", "code.grouping.missing_line_nos"),
    ("code.assembly.unpaired_codes=", "code.assembly.unpaired_codes"),
    ("code.line_gap_count=", "code.assembly.line_gap_count"),
    ("code.assembly.suspect_line_number=", "code.assembly.suspect_line_number"),
    ("code.noise.filtered_ui_lines=", "code.noise.filtered_ui_lines"),
    ("code.noise.filtered_ocr_glyphs=", "code.noise.filtered_ocr_glyphs"),
    ("code.repair.truncated", "code.repair.truncated"),
    ("code.repair.unresolved", "code.repair.unresolved"),
    (
        "code.repair.reject_diagnostic_worse",
        "code.repair.reject_diagnostic_worse",
    ),
    ("code.audit.reject_readonly_patch", "code.audit.reject_readonly_patch"),
    (
        "code.audit.reject_diagnostic_worse",
        "code.audit.reject_diagnostic_worse",
    ),
    ("code.audit.truncated", "code.audit.truncated"),
    ("code.audit.candidate_ranges=", "code.audit.candidate_ranges"),
)


def _classify_code_flag(flag: str) -> _CodeFlagRisk | None:
    """把内部 code flag 映射到稳定质量报告 code。"""
    for prefix, risk_code in _CODE_FLAG_PREFIX_RISKS:
        if flag.startswith(prefix):
            return _CODE_FLAG_RISKS[risk_code]
    if flag.startswith("code.grouping.merged_pages="):
        return None
    return _CODE_FLAG_RISKS.get(flag)


def _classify_code_diagnostic(status: str) -> _CodeFlagRisk | None:
    """把诊断状态映射为质量报告 risk。"""
    if status == "syntax_dirty":
        return _CODE_FLAG_RISKS["code.diagnostic.syntax_dirty"]
    if status == "semantic_dirty":
        return _CODE_FLAG_RISKS["code.diagnostic.semantic_dirty"]
    if status == "tool_unavailable":
        return _CODE_FLAG_RISKS["code.diagnostic.tool_unavailable"]
    if status == "failed":
        return _CODE_FLAG_RISKS["code.diagnostic.failed"]
    return None
