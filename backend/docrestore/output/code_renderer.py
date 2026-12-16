# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""代码源文件渲染器（AGE-8 Phase 2.4）

把 ``code_file_grouping.SourceFile`` 写到磁盘：
  - 每个 SourceFile → ``output_dir/<files_dir>/<relative-path>``
  - 索引：``output_dir/files-index.json``（含 path / language / source_pages /
    line_count / line_no_range / quality flags）
  - 兼容旧 UI：``output_dir/document.md``（每文件 H2 标题 + 围栏代码块）

**安全**：路径穿越防护——拒绝 ``..`` / 绝对路径，统一 rel 到 ``files/``。
路径含非法字符 → 替换为 ``_unknown/`` 兜底，不抛异常打断 batch。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import aiofiles

from docrestore.output.code_layout_sidecar import source_binding
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME, PUBLIC_IMAGES_FILENAME, write_image_manifest,
)

if TYPE_CHECKING:
    from docrestore.processing.code_file_grouping import PageColumn, SourceFile
    from docrestore.processing.code_diagnostics import (
        CodeDiagnostic,
        CodeDiagnosticRunner,
    )

logger = logging.getLogger(__name__)

#: 路径穿越/非法字符兜底目录
_UNKNOWN_DIR = "_unknown"
_INDEX_FILENAME = "files-index.json"
_COMPAT_DOCUMENT_FILENAME = "document.md"
#: 不含源码或路径的模式标记，供未交付索引的代码部分稿使用。
CODE_MODE_MARKER_FILENAME = ".code_mode"


@dataclass
class CodeRenderResult:
    """渲染结果"""

    files_dir: Path                 # output_dir/<files_dir>/
    index_path: Path                # files-index.json
    document_path: Path             # 兼容 document.md
    written_files: list[Path]       # 实际写出的源文件路径
    skipped: list[tuple[str, str]] = field(default_factory=list)
    # ↑ (canonical_path, reason) 路径被拒/降级的记录
    diagnostics: list[CodeDiagnostic] = field(default_factory=list)
    # ↑ AGE-65 多语言语法诊断结果
    delivered_sources: list[SourceFile] = field(default_factory=list)


async def render_code_files(
    sources: list[SourceFile],
    output_dir: Path,
    *,
    files_subdir: str = "files",
    enable_diagnostics: bool = False,
    diagnostic_runner: CodeDiagnosticRunner | None = None,
    private: bool = False,
) -> CodeRenderResult:
    """把 list[SourceFile] 写出到 output_dir，附带索引与兼容 markdown。

    Args:
        sources: ``code_file_grouping.group_into_files()`` 的输出
        output_dir: 任务输出根目录（``output/<task>/``）
        files_subdir: 源文件子目录名（默认 ``files``）
        enable_diagnostics: 是否运行 AGE-65 多语言轻量诊断
        diagnostic_runner: 测试/定制时注入的诊断运行器

    Returns:
        CodeRenderResult：files_dir / index_path / document_path 等。
    """
    files_dir = output_dir / files_subdir
    files_dir.mkdir(parents=True, exist_ok=True)
    from docrestore.processing.code_file_grouping import segment_from_page_column
    from docrestore.processing.code_diagnostics import (
        CodeDiagnosticRunner,
        CodeDiagnosticTarget,
    )

    written: list[Path] = []
    skipped: list[tuple[str, str]] = []
    safe_sources: list[tuple[SourceFile, str, Path]] = []
    index_entries: list[dict[str, object]] = []
    document_chunks: list[str] = []
    # 在写入任何源码之前检查私有候选，避免缺少检查结果时留下部分交付。
    conflicts = {id(src): _line_conflicts(src, private=private) for src in sources}

    paths = [(src, *_safe_relative_path(src.path)) for src in sources]
    # 先保留每个目录名，防止 .config 映射成 _config 后与 _config/init.py 互相遮挡。
    used_rel = {
        parent.as_posix() for _, path, _ in paths
        for parent in PurePosixPath(path).parents if parent.parts
    }
    for src, rel_path, reason in paths:
        if reason:
            skipped.append((src.path, reason))
        # 同 rel_path（降级后同 basename、或上游消歧未尽）会互相覆盖丢文件，
        # 这里兜底加唯一后缀（B4 H2）。
        rel_path = _dedup_rel_path(rel_path, used_rel)
        target = files_dir / rel_path
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            async with aiofiles.open(target, "w", encoding="utf-8") as f:
                await f.write(src.merged_text)
                if src.merged_text and not src.merged_text.endswith("\n"):
                    await f.write("\n")
        except (OSError, ValueError) as exc:
            # 单文件写失败（残留非法路径/权限/超长等）不应中断整批渲染。
            skipped.append((src.path, f"write_failed:{exc}"))
            continue
        # 写成功后才占用该名，失败的路径不预留，避免后续同名文件被多余加后缀
        # （自审 followup）。
        used_rel.add(rel_path)
        written.append(target)
        safe_sources.append((src, rel_path, target))

    diagnostics: list[CodeDiagnostic] = []
    if enable_diagnostics and safe_sources:
        runner = diagnostic_runner or CodeDiagnosticRunner()
        targets = [
            CodeDiagnosticTarget(
                path=rel_path,
                file_path=target,
                language=src.language,
                include_root=files_dir,
            )
            for src, rel_path, target in safe_sources
        ]
        diagnostics = await asyncio.to_thread(runner.run_targets, targets)
        if private:
            diagnostics = [
                replace(item, summary="", tool="", items=[
                    replace(detail, message="", source="", code="")
                    for detail in item.items
                ]) for item in diagnostics
            ]
    diagnostics_by_path = {item.path: item for item in diagnostics}
    delivered: list[SourceFile] = []

    for src, rel_path, _target in safe_sources:
        flags = _collect_code_flags(src)
        diagnostic = diagnostics_by_path.get(rel_path)
        entry: dict[str, object] = {
            "path": rel_path,
            # 用去重/清洗后的 basename，与磁盘 path 一致（自审 followup）
            "filename": rel_path.rsplit("/", 1)[-1],
            "language": src.language,
            "source_pages": [
                f"{p.page_stem}.col{p.column_index}" for p in src.pages
            ],
            "source_page_ranges": [
                {
                    "page": f"{p.page_stem}.col{p.column_index}",
                    "start_line": _column_line_no_start(p),
                    "end_line": _column_line_no_end(p),
                }
                for p in src.pages
            ],
            "source_page_count": len(src.pages),
            "source_column_count": len({
                f"{p.page_stem}.col{p.column_index}" for p in src.pages
            }),
            "line_count": src.line_count,
            "line_no_range": list(src.line_no_range),
            "flags": flags,
            "source_file_flags": list(src.flags),
            "source_column_flags": [
                {
                    "page": f"{p.page_stem}.col{p.column_index}",
                    "meta_flags": list(p.meta.flags),
                    "column_flags": list(p.column.flags),
                }
                for p in src.pages
                if p.meta.flags or p.column.flags
            ],
            "path_confidence": _source_path_confidence(src),
            "source_segments": [
                asdict(segment_from_page_column(p)) for p in src.pages
            ],
            "line_conflicts": conflicts[id(src)],
            "quality": _quality_summary(flags, diagnostic),
        }
        if diagnostic is not None:
            entry.update(_diagnostic_index_fields(diagnostic))
        _record_source(entry, src, rel_path, private)
        published = replace(src, path=rel_path, filename=Path(rel_path).name)
        delivered.append(published)
        entry["source_binding"] = source_binding(published, entry)
        index_entries.append(entry)

        document_chunks.append(_render_document_chunk(rel_path, src))

    index_path = output_dir / _INDEX_FILENAME
    async with aiofiles.open(index_path, "w", encoding="utf-8") as f:
        await f.write(json.dumps(index_entries, ensure_ascii=False, indent=2))

    document_path = output_dir / _COMPAT_DOCUMENT_FILENAME
    async with aiofiles.open(document_path, "w", encoding="utf-8") as f:
        await f.write("\n\n".join(document_chunks) + "\n")
    if not private:
        # 代码只发布索引、源码和兼容正文，重启后也不能读回旧预览。
        (output_dir / ANCHORED_DOCUMENT_FILENAME).unlink(missing_ok=True)
        write_image_manifest(output_dir / PUBLIC_IMAGES_FILENAME, ())

    return CodeRenderResult(
        files_dir=files_dir,
        index_path=index_path,
        document_path=document_path,
        written_files=written,
        skipped=skipped,
        diagnostics=diagnostics,
        delivered_sources=delivered,
    )


def _record_source(
    entry: dict[str, object], src: SourceFile, rel_path: str, private: bool,
) -> None:
    """将实际的行号依据和允许保留的原始路径一起纳入索引摘要。"""
    if src.source_line_numbers:
        entry["line_map_basis"] = "ocr_numbers"
    if (src.path != rel_path and not private and _path_rejection(src.path) is None
            and "\\" not in src.path and ":" not in src.path
            and not _ILLEGAL_CHARS_RE.search(src.path)):
        entry["original_path"] = src.path


def _line_conflicts(src: SourceFile, *, private: bool) -> list[dict[str, object]]:
    """输出所有分歧候选；私有任务只读取已完成检查的逐行文本。"""
    from docrestore.processing.code_file_grouping import line_conflict_observations

    result: list[dict[str, object]] = []
    for number, rows in sorted(line_conflict_observations(src).items()):
        alternatives: list[dict[str, object]] = []
        winner = src.line_selection.get(number)
        for page, index in rows:
            line = page.column.lines[index]
            raw_text = " " * line.indent + line.text
            if private:
                if page.reviewed_lines is None or len(page.reviewed_lines) != len(
                    page.column.lines,
                ):
                    raise ValueError("私有代码候选缺少已检查的逐行来源")
                text = page.reviewed_lines[index]
            else:
                text = raw_text
            is_selected = (
                winner is not None and page is winner[0] and index == winner[1]
            )
            alternatives.append({
                "page": page.page_stem,
                "column": page.column_index,
                "bbox": list(line.bbox) if line.bbox is not None else None,
                "text": text,
                "selected_by_merge": is_selected,
            })
        result.append({
            "line_no": number,
            "alternatives": alternatives,
            "selection_evidence": src.line_selection_evidence.get(number, {}),
        })
    return result


def code_file_path(path: str) -> PurePosixPath | None:
    """源码、索引与资料库只接受同一规范相对路径，禁止隐藏路径段。"""
    name = PurePosixPath(path)
    if (not name.parts or name.as_posix() != path or name.is_absolute()
            or any(p.startswith(".") for p in name.parts)
            or "\\" in path or ":" in path or _ILLEGAL_CHARS_RE.search(path)):
        return None
    return name


def _path_rejection(raw_path: str) -> str | None:
    path = Path(raw_path)
    if not path.parts or not raw_path.strip():
        return "empty"
    if path.is_absolute():
        return "absolute"
    if ".." in path.parts:
        return "traversal"
    return None


def _safe_relative_path(raw_path: str) -> tuple[str, str | None]:
    """把 SourceFile.path 规范化为安全的相对路径。

    返回 ``(safe_relative_path, reason)``：
      - reason=None：路径合法，原样使用
      - reason="absolute" / "traversal" / "empty"：触发降级，路径放到
        ``_unknown/<sanitized>``
    """
    p = Path(raw_path)
    reason = _path_rejection(raw_path)
    if reason == "empty":
        return f"{_UNKNOWN_DIR}/_empty", "empty"
    if reason:
        return f"{_UNKNOWN_DIR}/{_sanitize_segment(p.name)}", reason
    return "/".join(_sanitize_segment(seg) for seg in p.parts), None


# 文件名非法字符（NUL / 控制符）会让 mkdir/open 抛 ValueError 中断整批渲染，
# 统一替换为下划线（B4 H2）。
_ILLEGAL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def _sanitize_segment(seg: str) -> str:
    """清洗单个路径段的非法字符；全非法/空白则回退为 ``_``。"""
    cleaned = _ILLEGAL_CHARS_RE.sub("_", seg).strip()
    cleaned = cleaned.replace("\\", "_").replace(":", "_")
    if cleaned.startswith("."):
        return "_" + cleaned[1:]
    return cleaned or "_"


def _dedup_rel_path(rel: str, used: set[str]) -> str:
    """rel_path 已被占用时在扩展名前插入 ``__N`` 直到全局唯一（B4 H2）。"""
    if rel not in used:
        return rel
    prefix, name = (rel.rsplit("/", 1)[0] + "/", rel.rsplit("/", 1)[1]) \
        if "/" in rel else ("", rel)
    if "." in name:
        base, ext = name.rsplit(".", 1)
        stem, tail = base, f".{ext}"
    else:
        stem, tail = name, ""
    n = 1
    while True:
        cand = f"{prefix}{stem}__{n}{tail}"
        if cand not in used:
            return cand
        n += 1


def _render_document_chunk(rel_path: str, src: SourceFile) -> str:
    """单个 SourceFile 的 markdown 块（H2 + 围栏代码）"""
    lang = src.language or ""
    flags = _collect_code_flags(src)
    flag_line = (
        f"<!-- flags: {', '.join(flags)} -->\n" if flags else ""
    )
    pages_line = (
        "<!-- source_pages: "
        f"{', '.join(p.page_stem + '.col' + str(p.column_index) for p in src.pages)}"
        " -->\n"
    )
    return (
        f"## `{rel_path}`\n\n"
        f"{pages_line}"
        f"{flag_line}"
        f"```{lang}\n"
        f"{src.merged_text}\n"
        f"```"
    )


def _collect_code_flags(src: SourceFile) -> list[str]:
    """收集 SourceFile 及其来源 column 的代码质量 flags。"""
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


def _quality_summary(
    flags: list[str],
    diagnostic: CodeDiagnostic | None = None,
) -> dict[str, object]:
    """给 files-index.json 提供向后兼容的轻量质量摘要。"""
    risk_codes = [_flag_to_risk_code(flag) for flag in flags]
    risk_codes = [code for code in risk_codes if code]
    if diagnostic is not None:
        risk = _diagnostic_risk_code(diagnostic)
        if risk:
            risk_codes.append(risk)
    severity = "ok"
    if any(code in _WARN_RISK_CODES for code in risk_codes):
        severity = "warn"
    elif risk_codes:
        severity = "info"
    return {
        "severity": severity,
        "risk_codes": risk_codes,
        "flag_count": len(flags),
    }


_WARN_RISK_CODES: frozenset[str] = frozenset({
    "code.line.repeat_review",
    "code.column_ocr.difference",
    "code.column_ocr.empty",
    "code.column_ocr.unavailable",
    "code.merge.line_disagreement",
    "code.group.overlap_weak",
    "code.group.overlap_conflict",
    "code.group.orphan_ambiguous",
    "code.group.identity_unconfirmed",
    "code.refine.truncated",
    "code.grouping.large_gap_collapsed",
    "code.grouping.no_filename",
    "code.grouping.path_safety",
    "code.assembly.no_char_width",
    "code.assembly.no_line_height",
    "code.assembly.suspect_line_number",
    "code.diagnostic.syntax_dirty",
    "code.diagnostic.failed",
    "code.repair.truncated",
    "code.repair.reject_diagnostic_worse",
    "code.audit.reject_diagnostic_worse",
    "code.audit.reject_readonly_patch",
})

_COUNTED_RISK_PREFIXES: tuple[tuple[str, str], ...] = (
    ("code.merge.line_disagreement=", "code.merge.line_disagreement"),
    ("code.grouping.missing_line_nos=", "code.grouping.missing_line_nos"),
    ("code.line_gap_count=", "code.assembly.line_gap_count"),
    ("code.assembly.unpaired_codes=", "code.assembly.unpaired_codes"),
    ("code.assembly.suspect_line_number=", "code.assembly.suspect_line_number"),
)


def _flag_to_risk_code(flag: str) -> str:
    """把内部 flag 归一为稳定风险 code；未知 flag 原样保留。"""
    for prefix, risk_code in _COUNTED_RISK_PREFIXES:
        if flag.startswith(prefix):
            return risk_code
    if flag.startswith("code.repair.truncated"):
        return "code.repair.truncated"
    if flag.startswith("code.repair.unresolved"):
        return "code.repair.unresolved"
    if flag.startswith("code.repair.reject_diagnostic_worse"):
        return "code.repair.reject_diagnostic_worse"
    if flag.startswith("code.audit.reject_diagnostic_worse"):
        return "code.audit.reject_diagnostic_worse"
    if flag.startswith("code.audit.reject_readonly_patch"):
        return "code.audit.reject_readonly_patch"
    if flag.startswith("code.grouping.merged_pages="):
        return ""
    return flag


def _diagnostic_index_fields(
    diagnostic: CodeDiagnostic,
) -> dict[str, object]:
    """生成新 diagnostic 字段和旧 compile_* 兼容字段。"""
    fields: dict[str, object] = {
        "diagnostic": diagnostic.to_index_dict(),
        "compile_status": _legacy_compile_status(diagnostic.status),
        "compile_failing_lines": list(diagnostic.failing_lines),
        "compile_syntax_errors": diagnostic.syntax_errors,
        "compile_semantic_errors": diagnostic.semantic_errors,
    }
    if diagnostic.summary:
        fields["compile_error"] = diagnostic.summary[:1000]
    if diagnostic.status in {"tool_unavailable", "unsupported"}:
        fields["compile_skip_reason"] = diagnostic.summary
    return fields


def _legacy_compile_status(status: str) -> str:
    """把 AGE-65 诊断状态映射到旧前端可识别 compile_status。"""
    if status == "syntax_clean":
        return "passed"
    if status in {"tool_unavailable", "unsupported"}:
        return "skipped"
    return "failed"


def _diagnostic_risk_code(diagnostic: CodeDiagnostic) -> str:
    """把诊断状态映射为质量摘要 code。"""
    if diagnostic.status == "syntax_dirty":
        return "code.diagnostic.syntax_dirty"
    if diagnostic.status == "semantic_dirty":
        return "code.diagnostic.semantic_dirty"
    if diagnostic.status == "dependency_dirty":
        return "code.diagnostic.dependency_dirty"
    if diagnostic.status == "tool_unavailable":
        return "code.diagnostic.tool_unavailable"
    if diagnostic.status == "failed":
        return "code.diagnostic.failed"
    return ""


def _source_path_confidence(src: SourceFile) -> float:
    """SourceFile 的保守路径置信度：取来源 column 的最低非零值。"""
    values = [
        page.meta.path_confidence
        for page in src.pages
        if page.meta.path_confidence > 0
    ]
    if not values:
        return 0.0
    return round(min(values), 3)


def _column_line_no_start(page: PageColumn) -> int:
    """返回来源页代码列的最小行号。"""
    if not page.column.lines:
        return 0
    return min(line.line_no for line in page.column.lines)


def _column_line_no_end(page: PageColumn) -> int:
    """返回来源页代码列的最大行号。"""
    if not page.column.lines:
        return 0
    return max(line.line_no for line in page.column.lines)
