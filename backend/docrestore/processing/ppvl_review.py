# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""对 PP/VL 原始线索做可追溯的精确消解和保守的区域归组。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from markdown_it import MarkdownIt

from docrestore.models import LayoutRegion
from docrestore.output.markdown_refs import configure_markdown, html_example_rows
from docrestore.processing.ppvl_audit import AuditIssue
from docrestore.processing.ppvl_evidence import PageEvidence
from docrestore.processing.preocr_experiment import Box

_PARSER = configure_markdown(MarkdownIt("commonmark").enable("table"))
_PLAIN_LABELS = frozenset({"text", "doc_title", "paragraph_title", "figure_title"})
_STRUCTURE = re.compile(r"[`|{}<>;]")
_NUMBER = re.compile(r"[0-9]{1,4}\Z")
_NumberItem = tuple[int, int, Box]


@dataclass(frozen=True)
class ReviewPage:
    """已由调用方验证哈希和坐标的单页证据。"""

    name: str
    evidence: PageEvidence
    regions: list[LayoutRegion]
    crop: Box | None
    raw: str
    final: str
    raw_image_hashes: list[str]
    final_image_hashes: list[str]
    issues: list[AuditIssue]


@dataclass(frozen=True)
class Resolution:
    """精确材料在相邻页成稿中的证据，不证明发生了跨页去重。"""

    method: str
    retained_page: str
    content_sha256: str


@dataclass(frozen=True)
class ReviewGroup:
    """面向阅读的待核查区域，成员索引指向完整原始线索。"""

    kind: str
    members: tuple[int, ...]
    bbox: Box | None


def _plain_region(page: ReviewPage, issue: AuditIssue) -> tuple[str, str] | None:
    indices: tuple[int, ...]
    if issue.code == "vl_block_missing_final" and issue.source == "vl_region":
        indices = (issue.index,)
    elif issue.code == "matched_text_missing_final" and issue.source == "pp_line":
        indices = issue.related
    else:
        return None
    if len(indices) != 1 or not 0 <= indices[0] < len(page.regions):
        return None
    region = page.regions[indices[0]]
    text = region.content
    if (region.label not in _PLAIN_LABELS or len(text.strip()) < 12
            or _STRUCTURE.search(text) or "\n" in text or page.raw.count(text) != 1):
        return None
    if sum(item.content == text and item.label == region.label
           for item in page.regions) != 1:
        return None
    if issue.source == "pp_line":
        if not 0 <= issue.index < len(page.evidence.lines):
            return None
        if page.evidence.lines[issue.index].text not in text:
            return None
    return region.label, text


def _final_has_plain_block(markdown: str, text: str) -> bool:
    """完整段落或标题等于目标时才成立，排除代码和表格中的同一子串。"""
    in_table = False
    examples = html_example_rows(markdown)
    matches = 0
    for token in _PARSER.parse(markdown):
        if token.type == "table_open":
            in_table = True
        elif token.type == "table_close":
            in_table = False
        elif (token.type == "inline" and not in_table and token.content == text
              and token.map and token.map[0] not in examples):
            matches += 1
    return matches == 1


def _text_resolution(
    content: tuple[str, str], pages: list[ReviewPage | None],
    neighbors: list[ReviewPage],
) -> Resolution | None:
    label, text = content
    total = sum(other.final.count(text) for other in pages if other is not None)
    matches = [p for p in neighbors
               if p.raw.count(text) == 1 and p.final.count(text) == 1
               and sum(r.content == text and r.label == label for r in p.regions) == 1
               and _final_has_plain_block(p.final, text)]
    if total == 1 and len(matches) == 1:
        return Resolution("exact_text_in_adjacent_final", matches[0].name,
                          hashlib.sha256(text.encode("utf-8")).hexdigest())
    return None


def _image_resolution(
    page: ReviewPage, issue: AuditIssue,
    pages: list[ReviewPage | None], neighbors: list[ReviewPage],
) -> Resolution | None:
    if (issue.code != "vl_image_missing_final" or issue.source != "vl_image"
            or not 0 <= issue.index < len(page.raw_image_hashes)):
        return None
    digest = page.raw_image_hashes[issue.index]
    if page.raw_image_hashes.count(digest) != 1:
        return None
    total = sum(other.final_image_hashes.count(digest)
                for other in pages if other is not None)
    matches = [p for p in neighbors if p.raw_image_hashes.count(digest) == 1
               and p.final_image_hashes.count(digest) == 1]
    if total == 1 and len(matches) == 1:
        return Resolution("exact_image_in_adjacent_final", matches[0].name, digest)
    return None


def resolve_document_issues(
    pages: list[ReviewPage | None],
) -> dict[str, dict[int, Resolution]]:
    """只消解有相邻页原文和成稿精确见证的材料；缺页不可跨越。"""
    # 任一页证据失败时，无法确认成稿中是否有多个相同材料。
    if any(page is None for page in pages):
        return {}
    result: dict[str, dict[int, Resolution]] = {}
    for page_index, page in enumerate(pages):
        if page is None:
            continue
        found: dict[int, Resolution] = {}
        neighbors = [other for i in (page_index - 1, page_index + 1)
                     if 0 <= i < len(pages) and (other := pages[i]) is not None]
        for issue_index, issue in enumerate(page.issues):
            if issue.severity != "review":
                continue
            text = _plain_region(page, issue)
            resolution = (_text_resolution(text, pages, neighbors) if text is not None
                          else _image_resolution(page, issue, pages, neighbors))
            if resolution is not None:
                found[issue_index] = resolution
        result[page.name] = found
    return result


def _union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _number_candidates(
    page: ReviewPage, pending: set[int],
) -> dict[int, list[_NumberItem]]:
    by_region: dict[int, list[_NumberItem]] = {}
    offset_x = page.crop[0] if page.crop else 0
    for index in sorted(pending):
        issue = page.issues[index]
        if issue.code != "text_disagreement" or issue.source != "pp_line":
            continue
        line = page.evidence.lines[issue.index]
        if not _NUMBER.fullmatch(line.text.strip()):
            continue
        algorithms = [i for i in issue.related if page.regions[i].label == "algorithm"]
        if len(algorithms) != 1:
            continue
        region_index = algorithms[0]
        region = page.regions[region_index]
        left, _, right, _ = region.bbox
        left, right = left + offset_x, right + offset_x
        box = line.bbox
        if not (left <= box[0] < box[2] <= left + (right - left) * 0.25):
            continue
        by_region.setdefault(region_index, []).append((index, int(line.text), box))
    return by_region


def _number_runs(items: list[_NumberItem]) -> list[list[_NumberItem]]:
    items.sort(key=lambda item: (item[2][1], item[2][0]))
    runs: list[list[_NumberItem]] = []
    for item in items:
        if (not runs or item[1] != runs[-1][-1][1] + 1
                or abs(item[2][0] - runs[-1][-1][2][0]) > 30):
            runs.append([])
        runs[-1].append(item)
    return runs


def _aligned_code_count(
    page: ReviewPage, region: LayoutRegion, run: list[_NumberItem],
) -> int:
    offset_x = page.crop[0] if page.crop else 0
    aligned = 0
    for _, _, number_box in run:
        for line in page.evidence.lines:
            y_overlap = (min(number_box[3], line.bbox[3])
                         - max(number_box[1], line.bbox[1]))
            if (line.bbox[0] <= number_box[2] or len(line.text.strip()) < 3
                    or _NUMBER.fullmatch(line.text.strip())
                    or y_overlap < (number_box[3] - number_box[1]) * 0.5):
                continue
            if (line.bbox[2] <= region.bbox[2] + offset_x
                    and line.text.strip() in region.content):
                aligned += 1
                break
    return aligned


def _code_line_number_groups(page: ReviewPage, pending: set[int]) -> list[ReviewGroup]:
    """数字列只是启发式归组，绝不据此消解数字差异。"""
    offset_x, offset_y = (page.crop[0], page.crop[1]) if page.crop else (0, 0)
    groups: list[ReviewGroup] = []
    for region_index, items in _number_candidates(page, pending).items():
        region = page.regions[region_index]
        for run in _number_runs(items):
            if len(run) < 5 or _aligned_code_count(page, region, run) < 3:
                continue
            x0, y0, x1, y1 = _union([item[2] for item in run])
            # 包含行号右侧的代码上下文，不能扩大到画布外。
            x1 = min(region.bbox[2] + offset_x, max(x1, x0 + 800))
            y0 = max(y0, region.bbox[1] + offset_y)
            y1 = min(y1, region.bbox[3] + offset_y)
            groups.append(ReviewGroup("possible_code_line_numbers",
                                      tuple(item[0] for item in run), (x0, y0, x1, y1)))
    return groups


def group_review_issues(page: ReviewPage, resolved: set[int]) -> list[ReviewGroup]:
    """仅将仍待核查的线索按代码行号或相邻位置归组。"""
    pending = {i for i, issue in enumerate(page.issues)
               if issue.severity == "review" and i not in resolved}
    groups = _code_line_number_groups(page, pending)
    pending.difference_update(i for group in groups for i in group.members)
    located = sorted((i for i in pending if page.issues[i].bbox is not None),
                     key=lambda i: (page.issues[i].code,
                                    page.issues[i].bbox or (0, 0, 0, 0)))
    current: list[int] = []
    for index in located:
        issue = page.issues[index]
        assert issue.bbox is not None
        if current:
            first = page.issues[current[0]]
            boxes = [page.issues[i].bbox for i in current]
            prior = _union([b for b in boxes if b is not None])
            combined = _union([prior, issue.bbox])
            dx = max(0, max(prior[0], issue.bbox[0]) - min(prior[2], issue.bbox[2]))
            dy = max(0, max(prior[1], issue.bbox[1]) - min(prior[3], issue.bbox[3]))
            if (issue.code != first.code or issue.source != first.source
                    or len(current) >= 12
                    or dx > 90 or dy > 40 or combined[3] - combined[1] > 450
                    or combined[2] - combined[0] > 1600):
                groups.append(ReviewGroup(first.code, tuple(current), prior))
                current = []
        current.append(index)
    if current:
        boxes = [page.issues[i].bbox for i in current]
        groups.append(ReviewGroup(page.issues[current[0]].code, tuple(current),
                                  _union([b for b in boxes if b is not None])))
    without_box: dict[str, list[int]] = {}
    for index in sorted(pending):
        issue = page.issues[index]
        if issue.bbox is None:
            without_box.setdefault(issue.code, []).append(index)
    groups.extend(ReviewGroup(code, tuple(indices), None)
                  for code, indices in without_box.items())
    return sorted(groups, key=lambda group: (group.bbox is None,
                  group.bbox[1] if group.bbox else 0,
                  group.bbox[0] if group.bbox else 0, group.kind))
