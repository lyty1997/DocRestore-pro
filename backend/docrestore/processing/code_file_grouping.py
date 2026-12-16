# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""跨张文件归类（AGE-8 Phase 2.3）

把"N 张图 × M 栏 = N×M 个 PageColumn"按文件路径聚到同一 source file，
同源文件内按行号排序拼接（重叠去重）。

**核心算法**：
  1. 按本栏直接观察到的完整路径分组，近似路径和内容只生成待复核提示。
  2. 缺少独立路径证据的栏单独保留，不借其他栏的目录认定其身份。
  3. 同文件内按行号排序；来源文本有分歧时记录全部候选。
  4. 行号 gap（OCR 漏识 / 拍照漏页）标记并输出占位。

**约束**（用户决策 #3）：
  同图不同栏 ≠ 同文件 → 跨栏只通过 (path, filename) 配对，不靠"内容相邻"

**输入约定**：caller 把每张图每栏组装成 PageColumn 传入。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from docrestore.processing.code_assembly import CodeColumn
    from docrestore.processing.code_line_ledger import LineEntry, LineLedger
    from docrestore.processing.ide_meta_extract import IDEMeta, PathCandidate

@dataclass
class PageColumn:
    """跨张归类的输入：一张图的一栏"""

    page_stem: str
    column_index: int
    meta: IDEMeta
    column: CodeColumn
    #: 仅在隐私检查完成后填充；顺序与 column.lines 对应。
    reviewed_lines: list[str] | None = None


@dataclass
class CodeSegment:
    """分组前的最小可审计代码来源单元。"""

    page_stem: str
    column_index: int
    bbox: tuple[int, int, int, int]
    line_no_range: tuple[int, int]
    path_candidates: list[PathCandidate]
    selected_path: str | None
    selected_path_confidence: float
    language: str | None
    flags: list[str] = field(default_factory=list)


@dataclass
class SourceFile:
    """跨张聚合后的源文件"""

    path: str                 # canonical path（dir/filename 或仅 filename）
    filename: str
    language: str | None
    pages: list[PageColumn]   # 来源（按行号顺序）
    merged_text: str          # 拼接后代码
    line_count: int
    line_no_range: tuple[int, int]
    flags: list[str] = field(default_factory=list)
    #: 行号 -> 贡献该行最终文本的来源页 stem（S3 可溯源；多页分歧时记胜出页）。
    line_provenance: dict[int, str] = field(default_factory=dict)
    #: 归并时实际胜出的来源对象和栏内行索引；不存放额外原文。
    line_selection: dict[int, tuple[PageColumn, int]] = field(default_factory=dict)
    #: 分歧行的暂选依据；只保存固定原因和数值，不保存来源文字。
    line_selection_evidence: dict[int, dict[str, str | float]] = field(
        default_factory=dict,
    )
    #: 精修后行序 → 精修前显示行号（首行号加下标），新增或改写行为 None。
    #: 空 = 精修未改行数（identity，前端按 displayLineNumber 直接查表，零回归）。
    #: 仅 LLM refine/repair 回写阶段填充（grouping/rescue 不填）。
    refined_line_map: list[int | None] = field(default_factory=list)
    #: 折叠大缺口时记录每个精修前显示行的实际 OCR 行号，占位行为 None。
    source_line_numbers: list[int | None] = field(default_factory=list)


@dataclass(frozen=True)
class GroupingConfig:
    """S2 行号锚定归类阈值（pipeline 从 ``CodeRestoreConfig`` 映射传入）。"""

    overlap_min_lines: int = 3
    overlap_confirm_ratio: float = 0.90
    overlap_conflict_ratio: float = 0.50
    rescue_max_orphan_pages: int = 3
    line_match_ratio: float = 0.80  # 单行视相等的相似度下限


def segment_from_page_column(page: PageColumn) -> CodeSegment:
    """把现有 PageColumn 转成 AGE-62 CodeSegment 审计模型。"""
    return CodeSegment(
        page_stem=page.page_stem,
        column_index=page.column_index,
        bbox=page.column.bbox,
        line_no_range=(
            _column_line_no_start(page.column),
            _column_line_no_end(page.column),
        ),
        path_candidates=list(page.meta.path_candidates),
        selected_path=page.meta.path,
        selected_path_confidence=page.meta.path_confidence,
        language=page.meta.language,
        flags=[
            *page.meta.flags,
            *page.column.flags,
        ],
    )


def group_into_files(
    page_columns: list[PageColumn],
    ledgers: dict[tuple[str, int], LineLedger] | None = None,
    config: GroupingConfig | None = None,
) -> list[SourceFile]:
    """按本栏观察到的精确路径归类，证据不足时独立保留。

    ``ledgers`` 为 S0 产出的 ``{(page_stem, column_index): LineLedger}``，供
    行号重合区内容一致性裁决；缺省（空）时退回纯文件名/路径归类（向后兼容）。
    返回的 SourceFile 列表按 path 字典序排序，便于稳定输出。
    """
    if not page_columns:
        return []
    cfg = config or GroupingConfig()
    ledger_map = ledgers or {}

    by_path: dict[str, list[PageColumn]] = {}
    uncertain: list[PageColumn] = []
    for pc in page_columns:
        observed = _observed_path(pc)
        if observed is None:
            uncertain.append(pc)
        else:
            by_path.setdefault(observed, []).append(pc)

    files: list[SourceFile] = []
    for path, group in by_path.items():
        for one_page_group in _enforce_one_page_one_file(group):
            source = _build_source_file(one_page_group, ledgers=ledger_map)
            source.path = path
            source.filename = path.rsplit("/", 1)[-1]
            if any("code.meta.path_candidate_review" in pc.meta.flags
                   for pc in one_page_group):
                _add_flag(source, "code.group.identity_unconfirmed")
            files.append(source)

    for pc in uncertain:
        flags = ["code.group.identity_unconfirmed"]
        if not pc.meta.filename:
            flags.append("code.grouping.no_filename")
        source = _build_source_file([pc], extra_flags=flags, ledgers=ledger_map)
        if pc.meta.filename:
            source.path = pc.meta.filename
            source.filename = pc.meta.filename
        files.append(source)

    _flag_path_candidates(files)
    _flag_cross_bucket_candidates(files, ledger_map, cfg)

    # 对最终页组重新裁决，避免救援后仍沿用救援前的确认标记。
    _annotate_overlap_status(files, ledger_map, cfg)

    # 5. path 去重：决策 #3 拆出来的多个 sub_group 可能 canonical_path 相同
    # （都是 status.h），加 :col<i> 后缀避免 AGE-47 写文件时覆盖
    _disambiguate_duplicate_paths(files)

    files.sort(key=lambda f: f.path)
    return files


def _observed_path(pc: PageColumn) -> str | None:
    """优先使用本栏 breadcrumb 的原始路径，不把词表或同栏推断当观察值。"""
    meta = pc.meta
    if "code.meta.cross_column_unresolved" in meta.flags:
        return None
    repeated = [candidate for candidate in meta.path_candidates
                if candidate.source == "anchor_ocr"
                and "code.meta.anchor_ocr_selected" in candidate.flags]
    if repeated:
        return repeated[0].path
    # 补全是同栏 tab 的推测。原面包屑已知缺前缀，两者都不能证明文件身份。
    if any("code.filename_completed_from_tab" in c.flags for c in meta.path_candidates):
        return None
    observed = [candidate for candidate in meta.path_candidates
                if candidate.source == "breadcrumb"]
    if observed:
        if len(observed) != 1 or "code.meta.breadcrumb_incomplete" in observed[0].flags:
            return None
        return observed[0].path
    if any(flag in meta.flags for flag in (
        "code.path_inferred_from_peer", "code.path_segments_recovered",
        "code.meta.snapped_to_vocab",
    )):
        return None
    return meta.path


def line_conflict_observations(
    source: SourceFile,
) -> dict[int, list[tuple[PageColumn, int]]]:
    """返回每个未决行的全部来源及其在栏中的索引。"""
    observations: dict[int, list[tuple[PageColumn, int]]] = {}
    for page in source.pages:
        for index, line in enumerate(page.column.lines):
            observations.setdefault(line.line_no, []).append((page, index))
    return {
        number: rows for number, rows in observations.items()
        if len({" " * page.column.lines[index].indent + page.column.lines[index].text
                for page, index in rows}) > 1
    }


def _flag_path_candidates(files: list[SourceFile]) -> None:
    """近名只提示复核，不能按组大小或编辑距离合并。"""
    for index, first in enumerate(files):
        for second in files[index + 1:]:
            if first.path == second.path:
                continue
            first_dir = first.path.rpartition("/")[0]
            second_dir = second.path.rpartition("/")[0]
            same_name_suffix = first.filename == second.filename and (
                first_dir.endswith("/" + second_dir)
                or second_dir.endswith("/" + first_dir)
            )
            near_name = first_dir == second_dir and (
                _is_near_duplicate(first, second)
                or _is_near_duplicate(second, first)
            )
            if same_name_suffix or near_name:
                _add_flag(first, "code.group.identity_unconfirmed")
                _add_flag(second, "code.group.identity_unconfirmed")


def _flag_cross_bucket_candidates(
    files: list[SourceFile], ledger_map: dict[tuple[str, int], LineLedger],
    cfg: GroupingConfig,
) -> None:
    """共享代码只能提示可能重拍，不据此更改文件归属。"""
    if not ledger_map:
        return
    runs = [
        source for source in files if len(source.pages) > cfg.rescue_max_orphan_pages
    ]
    for orphan in files:
        if len(orphan.pages) > cfg.rescue_max_orphan_pages:
            continue
        candidates = [run for run in runs if run is not orphan
                      and _orphan_matches_run(orphan, run, ledger_map, cfg)[1] > 0]
        if runs:
            _add_flag(orphan, "code.group.orphan_unrescued")
        if candidates:
            _add_flag(orphan, "code.group.identity_unconfirmed")
        if len(candidates) > 1:
            _add_flag(orphan, "code.group.orphan_ambiguous")


def _add_flag(src: SourceFile, flag: str) -> None:
    if flag not in src.flags:
        src.flags.append(flag)


def _entries_of(
    pc: PageColumn, ledger_map: dict[tuple[str, int], LineLedger],
) -> dict[int, LineEntry]:
    """取某页栏的行账本 entries；缺失返回空 dict。"""
    ledger = ledger_map.get((pc.page_stem, pc.column_index))
    return ledger.entries if ledger is not None else {}


def _line_matches(text_a: str, text_b: str, cfg: GroupingConfig) -> bool:
    """两行归一空白后是否视为相同（相等或相似度 ≥ 阈值）。"""
    norm_a = " ".join(text_a.split())
    norm_b = " ".join(text_b.split())
    if norm_a == norm_b:
        return True
    if not norm_a or not norm_b:
        return False
    return SequenceMatcher(None, norm_a, norm_b).ratio() >= cfg.line_match_ratio


def _overlap_verdict(
    entries_a: dict[int, LineEntry],
    entries_b: dict[int, LineEntry],
    cfg: GroupingConfig,
) -> tuple[str, float, int]:
    """两页在共享行号上的内容一致裁决。

    仅取双方都 ``anchor_trustable`` 的共享行。返回 ``(verdict, ratio, n_shared)``，
    verdict ∈ {``confirm``, ``conflict``, ``weak``, ``insufficient``}。
    """
    shared: list[int] = []
    for line_no, entry_a in entries_a.items():
        if not entry_a.anchor_trustable:
            continue
        entry_b = entries_b.get(line_no)
        if entry_b is None or not entry_b.anchor_trustable:
            continue
        shared.append(line_no)
    if len(shared) < cfg.overlap_min_lines:
        return "insufficient", 0.0, len(shared)
    matches = sum(
        1 for line_no in shared
        if _line_matches(
            entries_a[line_no].text, entries_b[line_no].text, cfg,
        )
    )
    ratio = matches / len(shared)
    exactly_equal = all(
        entries_a[line_no].text == entries_b[line_no].text
        and entries_a[line_no].indent == entries_b[line_no].indent
        for line_no in shared
    )
    if ratio >= cfg.overlap_confirm_ratio and exactly_equal:
        return "confirm", ratio, len(shared)
    if ratio <= cfg.overlap_conflict_ratio:
        return "conflict", ratio, len(shared)
    return "weak", ratio, len(shared)


def _annotate_overlap_status(
    files: list[SourceFile],
    ledger_map: dict[tuple[str, int], LineLedger],
    cfg: GroupingConfig,
) -> None:
    """标注多页文件组内相邻页的行号重合状态（仅打 flag，不移动页）。"""
    if not ledger_map:
        return
    for src in files:
        if len(src.pages) < 2:
            continue
        ordered = sorted(
            src.pages, key=lambda pc: _column_line_no_start(pc.column),
        )
        statuses: set[str] = set()
        for prev, curr in zip(ordered, ordered[1:], strict=False):
            verdict = _overlap_verdict(
                _entries_of(prev, ledger_map),
                _entries_of(curr, ledger_map),
                cfg,
            )[0]
            statuses.add(verdict)
        if any(flag.startswith("code.merge.line_disagreement=") for flag in src.flags):
            statuses.add("weak")
        if "conflict" in statuses:
            _add_flag(src, "code.group.overlap_conflict")
        if "weak" in statuses:
            _add_flag(src, "code.group.overlap_weak")
        if "insufficient" in statuses:
            _add_flag(src, "code.group.gap_no_overlap")
        if statuses == {"confirm"}:
            _add_flag(src, "code.group.overlap_confirmed")


def _trustable_line_nos(
    src: SourceFile, ledger_map: dict[tuple[str, int], LineLedger],
) -> set[int]:
    """SourceFile 所有页中 anchor_trustable 的行号并集。"""
    out: set[int] = set()
    for pc in src.pages:
        for line_no, entry in _entries_of(pc, ledger_map).items():
            if entry.anchor_trustable:
                out.add(line_no)
    return out


def _orphan_matches_run(
    orphan: SourceFile,
    run: SourceFile,
    ledger_map: dict[tuple[str, int], LineLedger],
    cfg: GroupingConfig,
) -> tuple[int, int, float]:
    """orphan 与 run 的最佳重合匹配，返回 ``(tier, n_shared, ratio)``。

    tier 2 = 任一对页可信共享行的相似度达到候选门槛；
    tier 1 = ``weak``（存在差异但未达到冲突阈值）**且**
    orphan 填补了 run 缺失的行号（结构桥接，决策 2026-05-31）；
    tier 0 = 无桥接的 weak 候选或不匹配（以共享行数区分）。weak 必须叠加行号桥接才救援，
    避免仅凭相似代码合并文件；无桥接候选仍参与竞争判断。
    """
    fills_gap = bool(
        _trustable_line_nos(orphan, ledger_map)
        - _trustable_line_nos(run, ledger_map)
    )
    best: tuple[int, int, float] = (0, 0, 0.0)
    for orphan_page in orphan.pages:
        orphan_entries = _entries_of(orphan_page, ledger_map)
        if not orphan_entries:
            continue
        for run_page in run.pages:
            if (
                orphan_page.page_stem == run_page.page_stem
                and orphan_page.column_index == run_page.column_index
            ):
                continue  # 同一页栏不跨桶（防御）
            verdict, ratio, n_shared = _overlap_verdict(
                orphan_entries, _entries_of(run_page, ledger_map), cfg,
            )
            if verdict == "confirm" or (
                verdict == "weak" and ratio >= cfg.overlap_confirm_ratio
            ):
                tier = 2
            elif verdict == "weak" and fills_gap:
                tier = 1
            elif verdict == "weak":
                tier = 0
            else:
                continue
            best = max(best, (tier, n_shared, ratio))
    return best


#: 近似文件名只用于提示人工复核。
_NEAR_DUP_MAX_EDIT_DISTANCE = 2


def _is_near_duplicate(big: SourceFile, small: SourceFile) -> bool:
    """两个 SourceFile 是否近重复：filename 编辑距离 ≤ 2 或一方是另一方后缀。"""
    big_name = big.filename.lower()
    small_name = small.filename.lower()
    if big_name.rpartition(".")[2] != small_name.rpartition(".")[2]:
        return False
    if big_name == small_name:
        return True
    # suffix 关系：``_decode_accelerator.cc`` 是 ``widget_video_decode_
    # accelerator.cc`` 的真后缀（小组的 stem 长度 < 大组的 stem 长度）
    if (
        len(small_name) < len(big_name)
        and big_name.endswith(small_name)
    ):
        return True
    # 编辑距离 ≤ 2：page06873 ``acceleratorr.cc`` vs ``accelerator.cc``
    if abs(len(big_name) - len(small_name)) <= _NEAR_DUP_MAX_EDIT_DISTANCE:
        return _edit_distance_within(
            big_name, small_name, _NEAR_DUP_MAX_EDIT_DISTANCE,
        )
    return False


def _edit_distance_within(a: str, b: str, threshold: int) -> bool:
    """Levenshtein 距离是否 ≤ threshold（早停优化）。"""
    if abs(len(a) - len(b)) > threshold:
        return False
    if len(a) > len(b):
        a, b = b, a
    prev = list(range(len(a) + 1))
    for j, cb in enumerate(b, 1):
        curr = [j] + [0] * len(a)
        row_min = curr[0]
        for i, ca in enumerate(a, 1):
            curr[i] = (
                prev[i - 1] if ca == cb
                else 1 + min(prev[i - 1], prev[i], curr[i - 1])
            )
            row_min = min(row_min, curr[i])
        if row_min > threshold:
            return False
        prev = curr
    return prev[-1] <= threshold


def _disambiguate_duplicate_paths(files: list[SourceFile]) -> None:
    """同 path 多 SourceFile 时加唯一后缀（in-place）。

    后缀以最小列号为基（``__col<idx>``），但仅列号不保证唯一——多个同 path
    文件的最小列号可能相同，会再次撞名被渲染层覆盖丢文件。故对已用路径递增序号
    直到全局唯一（B4 H3）。
    """
    used: set[str] = set()
    for src in files:
        if src.path not in used:
            used.add(src.path)
            continue
        col_indices = sorted({pc.column_index for pc in src.pages})
        base_suffix = f"__col{col_indices[0]}" if col_indices else "__dup"
        new_path, new_filename = _path_with_suffix(
            src.path, src.filename, base_suffix,
        )
        n = 1
        while new_path in used:
            n += 1
            new_path, new_filename = _path_with_suffix(
                src.path, src.filename, f"{base_suffix}_{n}",
            )
        used.add(new_path)
        src.path = new_path
        src.filename = new_filename
        src.flags.append("code.grouping.disambiguated_by_column")


def _path_with_suffix(
    path: str, filename: str, suffix: str,
) -> tuple[str, str]:
    """把后缀插到扩展名前：``foo.cc`` → ``foo<suffix>.cc``，并同步 path。"""
    if "." in filename:
        base, ext = filename.rsplit(".", 1)
        new_filename = f"{base}{suffix}.{ext}"
    else:
        new_filename = f"{filename}{suffix}"
    if "/" in path:
        head = path.rsplit("/", 1)[0]
        new_path = f"{head}/{new_filename}"
    else:
        new_path = new_filename
    return new_path, new_filename


def _enforce_one_page_one_file(
    group: list[PageColumn],
) -> list[list[PageColumn]]:
    """决策 #3 硬约束：同 page_stem 多个 column_index 必须分组

    一张图同 file 不可能出现两次（IDE 不允许同 file 在两个 split editor 栏），
    若 AGE-45 错识致同 page 多 column 进同组 → 这里强制按 column_index 拆。

    返回 ``max(per_page_count)`` 个子组：
      - sub_group[0]：每张图的 column_index 最小那个
      - sub_group[1]：每张图的 column_index 第二小（如有）
      - ...
    """
    by_page: dict[str, list[PageColumn]] = {}
    for pc in group:
        by_page.setdefault(pc.page_stem, []).append(pc)

    if all(len(cols) == 1 for cols in by_page.values()):
        return [group]

    max_cols = max(len(cols) for cols in by_page.values())
    sub_groups: list[list[PageColumn]] = [[] for _ in range(max_cols)]
    for cols in by_page.values():
        for slot, pc in enumerate(sorted(cols, key=lambda c: c.column_index)):
            sub_groups[slot].append(pc)
    return [g for g in sub_groups if g]


def _build_source_file(
    group: list[PageColumn],
    *,
    extra_flags: list[str] | None = None,
    ledgers: dict[tuple[str, int], LineLedger] | None = None,
) -> SourceFile:
    """从同文件多 PageColumn 构造 SourceFile"""
    # canonical path/filename：run 级加权共识（分段投票 + 段内字符共识，
    # 观测唯一时 no-op；S3）。
    canonical_path, canonical_filename, name_confidence = (
        recover_canonical_path(group)
    )

    # canonical language：第一个非空
    language: str | None = None
    for pc in group:
        if pc.meta.language:
            language = pc.meta.language
            break

    # 按行号合并代码（language 用于决定大 gap 占位注释前缀）
    merged_text, line_no_range, gap_flags, provenance, selections, evidence, numbers = (
        _merge_columns_by_line_no(group, language=language, ledgers=ledgers)
    )

    flags: list[str] = list(extra_flags or [])
    flags.extend(gap_flags)
    if len(group) > 1:
        flags.append(f"code.grouping.merged_pages={len(group)}")
        if any(_path_confidence(pc) < 0.6 for pc in group):
            flags.append("code.grouping.low_confidence_path_merged")
        if name_confidence < _NAME_CONSENSUS_LOW:
            flags.append("code.name.consensus_low")

    # pages 按 line_no_range 起点排序
    sorted_pages = sorted(
        group,
        key=lambda pc: _column_line_no_start(pc.column),
    )
    line_count = (
        merged_text.count("\n") + 1 if merged_text else 0
    )

    return SourceFile(
        path=canonical_path,
        filename=canonical_filename,
        language=language,
        pages=sorted_pages,
        merged_text=merged_text,
        line_count=line_count,
        line_no_range=line_no_range,
        flags=flags,
        line_provenance=provenance,
        line_selection=selections,
        line_selection_evidence=evidence,
        source_line_numbers=numbers,
    )


#: run 级命名共识：主选票权重占比低于此值标 code.name.consensus_low。
_NAME_CONSENSUS_LOW = 0.6
#: 分段投票时单段加权多数占比低于此值 → 放弃合成、退回最高权重观测整路径。
_SEGMENT_MIN_CONCENTRATION = 0.5


def recover_canonical_path(group: list[PageColumn]) -> tuple[str, str, float]:
    """run 级命名共识：从各页 path 观测恢复 canonical ``(path, filename, confidence)``。

    按 ``path_confidence`` 加权：
      - 观测唯一 → 直接返回（**no-op，防腐安全**：S1 归一后同 run 多为同一路径）。
      - 否则分段投票（从右逐段加权多数）重建路径，filename 段再做同长度变体的
        字符级共识；任一段多数占比 < 阈值则放弃合成、退回最高权重观测整路径。
    confidence = 各段多数占比的最小值（或退回时的整路径权重占比）。
    """
    obs: list[tuple[str, float]] = []
    for pc in group:
        candidate = pc.meta.path or pc.meta.filename
        if candidate:
            obs.append((candidate, _path_confidence(pc)))
    if not obs:
        return "_unknown", "_unknown", 0.0

    weight: dict[str, float] = {}
    for path, w in obs:
        weight[path] = weight.get(path, 0.0) + w
    if len(weight) == 1:
        only = next(iter(weight))
        return only, _filename_of_path(only), 1.0

    total = sum(weight.values())
    best_obs = max(weight, key=lambda p: weight[p])

    # filename：全体观测加权投票 + 同长度变体字符共识。
    filename, fn_conf = _weighted_vote(
        [(_filename_of_path(p), w) for p, w in obs],
    )
    filename = _filename_char_consensus(obs, filename)

    # dir：仅含 dir 的观测参与分段投票——dir-less 观测多是 OCR 漏识面包屑
    # 目录，不能让它把目录投没了（决策 2026-05-31）。
    dir_obs = [(p.rsplit("/", 1)[0], w) for p, w in obs if "/" in p]
    if dir_obs:
        dir_segments, dir_confs = _segment_vote(dir_obs)
        path = "/".join([*dir_segments, filename])
        confidence = min([fn_conf, *dir_confs]) if dir_confs else fn_conf
    else:
        path = filename
        confidence = fn_conf

    if confidence < _SEGMENT_MIN_CONCENTRATION:
        # 投票分散无明显多数 → 退回最高权重观测整路径（避免合成劣化）。
        return best_obs, _filename_of_path(best_obs), weight[best_obs] / total
    return path, filename, confidence


def _weighted_vote(items: list[tuple[str, float]]) -> tuple[str, float]:
    """加权多数投票，返回 ``(winner, 多数占比)``。"""
    agg: dict[str, float] = {}
    for value, w in items:
        agg[value] = agg.get(value, 0.0) + w
    total = sum(agg.values())
    winner = max(agg, key=lambda s: agg[s])
    return winner, (agg[winner] / total if total else 0.0)


def _filename_of_path(path: str) -> str:
    """full-path 的文件名段。"""
    return path.rsplit("/", 1)[-1] if "/" in path else path


def _segment_vote(
    obs: list[tuple[str, float]],
) -> tuple[list[str], list[float]]:
    """从右对齐逐段加权多数投票，返回 ``(segments_left_to_right, 各段多数占比)``。"""
    pos_votes: dict[int, dict[str, float]] = {}
    depth_votes: dict[int, float] = {}
    for path, w in obs:
        segs = path.split("/")
        depth_votes[len(segs)] = depth_votes.get(len(segs), 0.0) + w
        for right_idx, seg in enumerate(reversed(segs)):
            bucket = pos_votes.setdefault(right_idx, {})
            bucket[seg] = bucket.get(seg, 0.0) + w
    # 权重并列时偏好段数更多者：OCR 只会漏识目录段（变短），不会凭空加段。
    depth = max(depth_votes, key=lambda d: (depth_votes[d], d))
    chosen_rev: list[str] = []
    concentrations: list[float] = []
    for right_idx in range(depth):
        votes = pos_votes.get(right_idx, {})
        if not votes:
            continue
        seg_total = sum(votes.values())
        winner = max(votes, key=lambda s: votes[s])
        chosen_rev.append(winner)
        concentrations.append(votes[winner] / seg_total)
    return list(reversed(chosen_rev)), concentrations


def _filename_char_consensus(
    obs: list[tuple[str, float]], voted_filename: str,
) -> str:
    """对与 voted_filename 等长的观测 filename 做逐位加权多数字符共识。

    修分散的单字符 OCR 噪声（不同页错在不同位置）；同长度变体 < 2 个则原样返回。
    """
    fn_weight: dict[str, float] = {}
    for path, w in obs:
        fn_weight[_filename_of_path(path)] = (
            fn_weight.get(_filename_of_path(path), 0.0) + w
        )
    length = len(voted_filename)
    same_len = {fn: w for fn, w in fn_weight.items() if len(fn) == length}
    if len(same_len) <= 1:
        return voted_filename
    chars: list[str] = []
    for i in range(length):
        char_votes: dict[str, float] = {}
        for fn, w in same_len.items():
            char_votes[fn[i]] = char_votes.get(fn[i], 0.0) + w
        chars.append(max(char_votes, key=lambda c: char_votes[c]))
    return "".join(chars)


def _path_confidence(pc: PageColumn) -> float:
    """PageColumn 当前路径的置信度，旧 fixture 缺字段时按中等可信处理。"""
    confidence = getattr(pc.meta, "path_confidence", 0.0)
    return float(confidence) if confidence > 0 else 0.65


def _column_line_no_start(column: CodeColumn) -> int:
    """CodeColumn 的起始行号（用于多张图排序）"""
    if not column.lines:
        return 0
    return min(line.line_no for line in column.lines)


def _column_line_no_end(column: CodeColumn) -> int:
    """CodeColumn 的结束行号。"""
    if not column.lines:
        return 0
    return max(line.line_no for line in column.lines)


#: 单次行号 gap 超过此阈值 → 不再批量塞空行，改插单行注释占位。
#: page06953/07002 错归案例里，错归 + 行号大跳跃产生过 587 个连续空行
#: 把文件膨胀到肉眼不可读。50 行是经验值：50 行内的 gap 多是 OCR 漏识
#: 或代码折叠，仍当作空白；超过就明显是结构性错误（错归 / 漏页），
#: 用注释明确标注，避免污染。
_GAP_FILL_THRESHOLD = 50

#: 大 gap 注释占位的语言适配。除"#"系语言外，统一用 // —— C/C++/Java/
#: JS/TS/Rust/Go/Swift/Kotlin/Scala/Dart/Groovy 等大多数曲线语言都接受。
#: 未识别语言（language=None）走 //。
_HASH_COMMENT_LANGUAGES: frozenset[str] = frozenset({
    "python", "shell", "ruby", "yaml", "toml", "perl", "r",
    "makefile", "dockerfile", "gn",
})


def _format_gap_marker(missing_count: int, language: str | None) -> str:
    """大 gap 占位注释，按语言选 # 或 // 前缀"""
    prefix = "# " if language in _HASH_COMMENT_LANGUAGES else "// "
    return f"{prefix}... ({missing_count} lines missing, see flags) ..."


# 不按扩展名猜测语言。前后缀都可能决定字面量语义，包括 Ruby 的冒号。
_QUOTED_TOKEN = re.compile(
    r'''(?:(?<![\w$@#])[\w$@#]*|:)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')[\w$@#]*:?''',
)
_SPECIAL_NUMBER = re.compile(r"\b(?:nan|inf(?:inity)?)\b|∞", re.IGNORECASE)
_COMMENT_START = re.compile(r"//|/\*|#|--|^\s*\*")
_RUBY_UNQUOTED = re.compile(r"(?<!\w)\?[^ \t\r\n\f\v]|(?<![:\w]):[^:\s]")


def _mask_quoted_tokens(text: str) -> str:
    """在原位置遮住字符串，避免内部示例被当作行内语法。"""
    return _QUOTED_TOKEN.sub(lambda m: "x" * len(m[0]), text)


def _numeric_evidence(text: str) -> list[str]:
    """保护数值、表达式尾部和同一行的量值注释，不用单位白名单猜测量纲。"""
    evidence: list[str] = []
    for statement in text.split(";"):
        special = _SPECIAL_NUMBER.search(statement)
        for start, char in enumerate(statement):
            if char.isnumeric() or (special and start == special.start()):
                # 负号、比较符、括号和空白均可能属于此值。
                while start and not statement[start - 1].isalnum():
                    start -= 1
                evidence.append(statement[start:])
                break
    # 注释里可能先标单位再给数值，也可能隔着分号描述前面的量。无法确定时保留原票序。
    if evidence:
        # URL、标签和字符串示例里的注释符号不能遮住后面的参数，保留原文偏移。
        outside = _mask_quoted_tokens(text)
        if comment := _COMMENT_START.search(outside):
            evidence.append(text[comment.start():])
    return evidence


_MIN_DIRECT_CONFIDENCE = 0.8
_MIN_CONFIDENCE_GAP = Decimal("0.05")
_LineObservation = tuple[str, str, PageColumn, int]


def _line_entry_for_observation(
    observation: _LineObservation, number: int,
    ledgers: dict[tuple[str, int], LineLedger],
) -> LineEntry | None:
    """只采用仍与该栏实际行对应、分数有效的账本项。"""
    _, _, page, index = observation
    line = page.column.lines[index]
    ledger = ledgers.get((page.page_stem, page.column_index))
    entry = ledger.entries.get(number) if ledger is not None else None
    if (ledger is None or ledger.page_stem != page.page_stem
            or ledger.column_index != page.column_index
            or entry is None or entry.line_no != number or entry.text != line.text
            or entry.indent != line.indent or not math.isfinite(entry.confidence)
            or entry.bbox != line.bbox
            or not 0 <= entry.confidence <= 1
            or (entry.anchor_trustable
                and (line.is_inferred_line_no or line.bbox is None))):
        return None
    return entry


def _quoted_evidence(text: str) -> list[str] | None:
    """遇到可能嵌套同种引号的插值时，连同内层引号间的文字整体比对。"""
    tokens: list[str] = []
    start = end = 0
    for match in _QUOTED_TOKEN.finditer(text):
        gap = text[end:match.start()]
        if '"' in gap or "'" in gap:
            return None
        if not end:
            start = match.start()
        elif not gap.strip() or "/*" in gap:
            # "ab" "cd" 可以是一个字符串，不能仅比较引号而忽略中间新增的逗号。
            tokens.append(gap)
        end = match.end()
        tokens.append(match.group())
    if '"' in text[end:] or "'" in text[end:]:
        return None
    if len(tokens) > 1 and re.search(r"\{|\\#*\(", text[start:end]):
        return [text[start:end]]
    return tokens


def _literal_positions(text: str, language: str | None) -> tuple[str, str]:
    """保留各字面量之前的分隔符，防止相同值被高分候选移到另一条语句或实参。"""
    delimiters = ",;()[]{}"
    suffix = ""
    if (language == "ruby"
            and (literal := _RUBY_UNQUOTED.search(_mask_quoted_tokens(text)))):
        # ?x、?\C-a 和 :name 没有闭合引号。保留完整后文，不猜测转义的终点。
        text, suffix = text[:literal.start()], text[literal.start():]
    # 值及其内部内容另有精确比对。此处只关心位置，忽略普通标识符和末尾无关语句。
    positions = "".join(
        c for c in _SPECIAL_NUMBER.sub("0", text)
        if c in delimiters or c in "\"'" or c.isnumeric()
    )
    return (positions, suffix) if suffix else (positions.rstrip(delimiters), "")


def _safe_for_confidence_choice(first: str, second: str, language: str | None) -> bool:
    """分数不能决定数值、字符串或单纯缩进差异。"""
    # 单行无法可靠区分嵌套模板、插值、转义与跨行原始字符串。
    if "`" in first or "`" in second:
        return False
    if "".join(first.split()) == "".join(second.split()):
        return False
    if (_literal_positions(first, language) != _literal_positions(second, language)
            or _numeric_evidence(first) != _numeric_evidence(second)):
        return False
    if re.findall(r"[-+−＋－±∓]", first) != re.findall(r"[-+−＋－±∓]", second):
        return False
    quoted = _quoted_evidence(first)
    return quoted is not None and quoted == _quoted_evidence(second)


def _prefer_tied_observation(
    observations: list[_LineObservation], number: int,
    ledgers: dict[tuple[str, int], LineLedger], *, allow_scores: bool,
) -> tuple[_LineObservation, dict[str, str | float]] | None:
    """只对两份不同观测给出暂选依据；所有差异仍须报告。"""
    if (len(observations) != 2 or observations[0][0] == observations[1][0]
            or any(not item[0].strip() for item in observations)):
        # 空占位可能是漏识，也可能是正常空行；屏摄光标还能被识别为字符。
        return None
    first, second = (
        _line_entry_for_observation(item, number, ledgers) for item in observations
    )
    if first is None or second is None:
        return None
    if first.anchor_trustable != second.anchor_trustable:
        index = 0 if first.anchor_trustable else 1
        chosen = first if index == 0 else second
        _, _, other, line_index = observations[1 - index]
        if (other.column.lines[line_index].is_inferred_line_no
                and chosen.confidence >= _MIN_DIRECT_CONFIDENCE):
            return observations[index], {
                "method": "trusted_anchor", "selected_confidence": chosen.confidence,
            }
        return None
    gap = abs(Decimal(str(first.confidence)) - Decimal(str(second.confidence)))
    if (allow_scores and first.anchor_trustable and second.anchor_trustable
            and gap >= _MIN_CONFIDENCE_GAP
            and max(first.confidence, second.confidence) >= _MIN_DIRECT_CONFIDENCE
            and _safe_for_confidence_choice(
                observations[0][0], observations[1][0],
                observations[0][2].meta.language,
            )):
        index = 0 if first.confidence > second.confidence else 1
        chosen = first if index == 0 else second
        return observations[index], {
            "method": "ocr_confidence", "selected_confidence": chosen.confidence,
            "confidence_gap": float(gap),
        }
    return None


def _select_line_observation(
    observations: list[_LineObservation], number: int,
    ledgers: dict[tuple[str, int], LineLedger], *, allow_scores: bool,
) -> tuple[_LineObservation, dict[str, str | float] | None]:
    """选择一条实际观测；分歧时附上有限的选择依据。"""
    counts = Counter(text for text, _, _, _ in observations)
    if len(counts) == 1:
        return observations[0], None
    preferred = _prefer_tied_observation(
        observations, number, ledgers, allow_scores=allow_scores,
    )
    if preferred is not None:
        return preferred
    text, stem = _consensus_line([(text, stem) for text, stem, _, _ in observations])
    chosen = next(item for item in observations if (item[0], item[1]) == (text, stem))
    top = max(counts.values())
    method = (
        "majority" if list(counts.values()).count(top) == 1 else "first_observation"
    )
    return chosen, {"method": method}


# C++ 自定义分隔符、Rust 原始字符串的内容本身仍可含有引号。
_RAW_STRING_DELIMITER = re.compile(
    r'R"[^\s()\\]{0,16}\(|\)[^\s()\\]{0,16}"|r#+"|"#+',
)


def _may_span_lines(text: str, language: str) -> bool:
    """来源可能缺行或只有半个定界符，整组保守禁用分数暂选。"""
    if language == "lua" and re.search(r"\[=*\[|\]=*\]", text):
        return True
    if language == "ruby" and ("<<" in text or "%" in text):
        return True
    if language == "javascript" and re.search(
        r"</|<>|<[A-Za-z_$][\w.$:-]*(?:/?>|\s[^<>]*>|$)", text,
    ):
        return True
    return (
        any(text.count(quote) % 2 for quote in ("`", "'", '"'))
        or "\\`" in text or text.endswith("\\")
        or '"""' in text or "'''" in text
        or any(char in text for char in "“”‘’«»‹›「」『』＂＇")
        or (language in {"c", "cpp", "rust", "swift"}
            and _RAW_STRING_DELIMITER.search(text) is not None)
    )


def _can_compare_scores(group: list[PageColumn]) -> bool:
    """仅对语言提示一致、能分辨普通字符串边界的来源比较分数。"""
    languages = {pc.meta.language for pc in group}
    if len(languages) != 1:
        return False
    language = languages.pop()
    if language is None or language not in {
        "c", "cpp", "python", "gn", "javascript", "typescript", "rust", "go",
        "java", "kotlin", "ruby", "json", "toml", "protobuf", "swift", "dart", "lua",
    }:
        return False
    return not any(
        (pc.meta.filename or "").lower().endswith((".tsx", ".jsx"))
        or any(_may_span_lines(line.text, language) for line in pc.column.lines)
        for pc in group
    )


_COMMENT_EDGE = re.compile(r"/\*|\*/")
_CODE_EDGE = re.compile(r"//|/\*|\*/|" + _QUOTED_TOKEN.pattern)


def _comment_boundary(text: str, depth: int, language: str) -> tuple[bool, int]:
    """返回是否缺失前面的开头以及行末深度。块内的引号与行注释不再生效。"""
    if language == "ruby":
        if re.match(r"=end(?:\s|$)", text):
            return not depth, 0
        return False, 1 if re.match(r"=begin(?:\s|$)", text) else depth
    if "/*" not in text and "*/" not in text:
        return False, depth
    missing = False
    offset = 0
    while edge := (_COMMENT_EDGE if depth else _CODE_EDGE).search(text, offset):
        offset = edge.end()
        if edge[0] == "//":
            break
        if edge[0] == "*/":
            if depth:
                depth -= 1
            else:
                missing = True
        elif edge[0] == "/*" and (
            not depth or language in {"rust", "kotlin", "swift", "dart"}
        ):
            depth += 1
    return missing, depth


def _block_comment_lines(
    observations: dict[int, list[_LineObservation]], language: str | None,
) -> set[int]:
    """按原行号核对跨栏注释，不能先按分数选择定界符再推断哪些行可以比较。"""
    if language is None or language in {"python", "gn", "lua", "toml"}:
        return set()
    protected: set[int] = set()
    missing_until: int | None = None
    depth = 0
    for number in sorted(observations):
        ends = {
            _comment_boundary(obs[0], depth, language) for obs in observations[number]
        }
        if len(ends) != 1:
            return set(observations)
        missing, end = ends.pop()
        if missing:
            # 截图可能从注释中间开始，结束后同一行还可能开启下一段。
            missing_until = number
        if depth or end:
            protected.add(number)
        depth = end
    if missing_until is not None:
        protected.update(n for n in observations if n <= missing_until)
    return protected


def _merge_columns_by_line_no(
    group: list[PageColumn],
    *,
    language: str | None = None,
    ledgers: dict[tuple[str, int], LineLedger] | None = None,
) -> tuple[
    str, tuple[int, int], list[str], dict[int, str],
    dict[int, tuple[PageColumn, int]],
    dict[int, dict[str, str | float]],
    list[int | None],
]:
    """按 line_no 合并多个 column，同行号多页取多数共识（S3）。

    替换旧「保留首次」：同一 line_no 多页给出不同文本时按多数投票（并列取
    最早出现），分歧计入 ``code.merge.line_disagreement``。同时产出 provenance
    （line_no -> 胜出页 stem）。行号 gap：小 gap（≤ ``_GAP_FILL_THRESHOLD``）填
    空行；大 gap 单行注释占位。``language`` 控制注释前缀。
    """
    # line_no -> [(渲染行, 来源页 stem)]，保留出现顺序
    observations: dict[int, list[tuple[str, str, PageColumn, int]]] = {}
    for pc in group:
        for index, line in enumerate(pc.column.lines):
            rendered = " " * line.indent + line.text
            observations.setdefault(line.line_no, []).append(
                (rendered, pc.page_stem, pc, index),
            )
    if not observations:
        return "", (0, 0), [], {}, {}, {}, []

    by_line_no: dict[int, str] = {}
    provenance: dict[int, str] = {}
    selections: dict[int, tuple[PageColumn, int]] = {}
    selection_evidence: dict[int, dict[str, str | float]] = {}
    disagreements = 0
    allow_scores = bool(ledgers) and _can_compare_scores(group)
    comments = _block_comment_lines(observations, language) if allow_scores else set()
    for line_no, obs in observations.items():
        (text, stem, page, index), evidence = _select_line_observation(
            obs, line_no, ledgers or {},
            allow_scores=allow_scores and line_no not in comments,
        )
        by_line_no[line_no] = text
        provenance[line_no] = stem
        selections[line_no] = (page, index)
        if evidence is not None:
            disagreements += 1
            selection_evidence[line_no] = evidence

    sorted_nos = sorted(by_line_no)
    lo, hi = sorted_nos[0], sorted_nos[-1]

    flags: list[str] = []
    missing = hi - lo + 1 - len(sorted_nos)
    if missing:
        flags.append(f"code.grouping.missing_line_nos={missing}")
    if disagreements:
        flags.append(f"code.merge.line_disagreement={disagreements}")

    merged_text, numbers = _render_with_gaps(
        by_line_no, sorted_nos, language,
    )
    if numbers:
        flags.append("code.grouping.large_gap_collapsed")
    return (merged_text, (lo, hi), flags, provenance, selections,
            selection_evidence, numbers)


def _render_with_gaps(
    by_line_no: dict[int, str],
    sorted_nos: list[int],
    language: str | None,
) -> tuple[str, list[int | None]]:
    """占位、正文和行号同步生成。未折叠时仍使用连续行号。"""
    parts: list[str] = []
    numbers: list[int | None] = []
    prev_no = sorted_nos[0] - 1
    saw_large_gap = False
    for no in sorted_nos:
        gap = no - prev_no - 1
        if gap > _GAP_FILL_THRESHOLD:
            parts.append(_format_gap_marker(gap, language))
            numbers.append(None)
            saw_large_gap = True
        elif gap > 0:
            parts.extend([""] * gap)
            numbers.extend([None] * gap)
        parts.append(by_line_no[no])
        numbers.append(no)
        prev_no = no
    return "\n".join(parts), numbers if saw_large_gap else []


def _consensus_line(obs: list[tuple[str, str]]) -> tuple[str, str]:
    """同行号多页观测取多数共识：最高频文本，并列取最早出现。

    返回 ``(胜出文本, 该文本最早出现页 stem)``。
    """
    counts = Counter(text for text, _ in obs)
    first_index: dict[str, int] = {}
    for i, (text, _) in enumerate(obs):
        first_index.setdefault(text, i)
    winner = min(counts, key=lambda t: (-counts[t], first_index[t]))
    stem = next(stem for text, stem in obs if text == winner)
    return winner, stem
