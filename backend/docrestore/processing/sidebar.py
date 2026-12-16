# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""从同页版面与正文的精确对应中清除屏幕导航。原始 OCR 和坐标保留供核对。"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from itertools import accumulate

from docrestore.models import LayoutRegion, PageOCR, TextLine
from docrestore.output.exporters.html_table import TABLE_RE, parse_one_table
from docrestore.output.markdown_refs import literal_ranges, markdown_lines

_TREE = re.compile(r"^(?:[✓✔➜▶▼▸›>🔓]+\s*)")
_HEADING = re.compile(r"^#{1,6}\s+")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_CONTROL = re.compile(r"^(?:(?:q\s*)?搜索|首页|目录|search|home|contents)$", re.I)
_OUTLINE = re.compile(r"^(?:大纲|outline)\s*[:：]\s*[二≡☰=]+$", re.I)
_PAIRED_OUTLINE = re.compile(r"^(?:大纲|outline)\s*(?:[:：]?\s*[二≡☰=]+)?$", re.I)
_PACKED_OUTLINE = re.compile(
    r"^(?:大纲|outline)\s*(?:🔍\s*✏\ufe0f?|✏\ufe0f?\s*🔍)\s*$", re.I,
)
_ELLIPSIS = re.compile(r"(?:\.{2,}|…)$")
_LABELS = {"text", "paragraph_title", "doc_title", "algorithm", "table", "content"}


LineKey = str | tuple[str, ...]


def _table_rows(
    content: str, *, allow_spans: bool = False,
) -> list[list[tuple[str, int, int]]]:
    """只接受简单表结构；合并单元格仅供界面控件的严格识别。"""
    if "<!" in content or "<?" in content:
        return []
    tags = re.findall(r"</?([\w:-]+)\b", content.casefold())
    if set(tags) - {"table", "tbody", "tr", "td"} or tags.count("table") != 2:
        return []
    rows = parse_one_table(content)
    if not all(row and all(allow_spans or cell[1:] == (1, 1) for cell in row)
               for row in rows):
        return []
    return rows


def _merged_control_entries(content: str) -> list[str]:
    """控件表须只有三种独立按钮和短图标，禁止把数据表当作侧栏。"""
    rows = _table_rows(content, allow_spans=True)
    cells = [cell for row in rows for cell in row]
    if not 3 <= len(rows) <= 6 or not any(cell[1:] != (1, 1) for cell in cells):
        return []
    labels: list[str] = []
    control_rows: set[int] = set()
    icons = 0
    control = re.compile(
        r"^\W*(?:q\s*)?(搜索|首页|目录|search|home|contents)\W*$", re.I,
    )
    icon = re.compile(r"^\W*[a-z]?\W*$", re.I)
    for index, row in enumerate(rows):
        for value, _, _ in row:
            value = value.strip()
            match = control.fullmatch(value)
            if match:
                labels.append(match.group(1).casefold())
                control_rows.add(index)
            elif value and len(value) <= 8 and icon.fullmatch(value):
                icons += 1
            elif value:
                return []
    if (len(labels) != 3 or len(control_rows) != 3 or icons < 2 or set(labels) not in (
        {"搜索", "首页", "目录"}, {"search", "home", "contents"},
    )):
        return []
    return labels


def _table_entries(content: str) -> list[str]:
    """单列表或有搜索、首页、目录及对应图标证据的双列界面表。"""
    merged_controls = _merged_control_entries(content)
    if merged_controls:
        return merged_controls
    rows = _table_rows(content)
    if rows and all(len(row) == 1 for row in rows):
        return [row[0][0] for row in rows]
    if not rows or not all(len(row) == 2 for row in rows):
        return []
    pairs = [(row[0][0].strip().casefold(), row[1][0].strip()) for row in rows]
    icons = {"", "+", "＋", "三", "≡", "☰", "…", "..."}
    if not all(icon in icons for _, icon in pairs):
        return []
    labels = {_TREE.sub("", value).strip().removeprefix("q").strip()
              for value, _ in pairs}
    controls = (
        {"首页", "搜索", "目录"} <= labels or {"home", "search", "contents"} <= labels
    )
    search_icon = any(
        _TREE.sub("", value).strip().removeprefix("q").strip() in {"搜索", "search"}
        and icon in {"+", "＋"} for value, icon in pairs
    )
    directory_icon = any(
        _TREE.sub("", value).strip() in {"目录", "contents"}
        and icon in {"三", "≡", "☰"}
        for value, icon in pairs
    )
    if not (controls and search_icon and directory_icon):
        return []
    return [
        line.strip() for row in rows for line in markdown_lines(row[0][0])
        if line.strip()
    ]


def _key(line: str) -> LineKey:
    """忽略标题包装；OCR 导出可改表格样式，整表要求单元格文本及次序完全相同。"""
    text = _HEADING.sub("", line.strip())
    if TABLE_RE.fullmatch(text) and _table_entries(text):
        # 所有单元格均参与身份，避免两列表共享首列但值不同被当成同一张表。
        return tuple(
            "".join(f"{len(cell[0])}:{cell[0]}:{cell[1]}:{cell[2]}" for cell in row)
            for row in _table_rows(text, allow_spans=True)
        )
    return text


def _entries(region: LayoutRegion) -> list[str]:
    """一列 HTML 单元格、纵向菜单或独立标签。保留正文表、公式与代码。"""
    if region.label not in _LABELS:
        return []
    content = region.content.strip()
    if TABLE_RE.fullmatch(content):
        lines = _table_entries(content)
        rows = _table_rows(content)
        # OCR 会把多个菜单项折进同一单元格，解析器再把其中换行折成空格。
        max_length = 160 if rows and len(rows[0]) == 2 else 56
    else:
        lines = [s.strip() for s in markdown_lines(content) if s.strip()]
        max_length = 56
    # 多行块只当作完整的一组短标签；一旦包含正文或代码结构即整块退出。
    if any(len(s) > max_length or not any(c.isalnum() for c in s)
           or re.search(r"[。；;{}<>`=]|://", s.lstrip(">")) for s in lines):
        return []
    return lines


def _labels(lines: list[str]) -> list[str]:
    return [_TREE.sub("", s).strip().casefold() for s in lines]


def _menu(lines: list[str], *, right: bool = False) -> bool:
    values = set(_labels(lines))
    if len(values) < 5:
        return False
    controls = {v.removeprefix("q").strip() for v in values if _CONTROL.fullmatch(v)}
    clipped = sum(bool(_ELLIPSIS.search(v)) for v in values)
    outline = right and len(values) >= 8 and any(_OUTLINE.fullmatch(v) for v in values)
    return outline or (
        (len(controls) >= 2 and any(v not in {"目录", "contents"} for v in controls))
        or (clipped >= 2 and any(_TREE.match(s) for s in lines))
    )


def _sequences(lines: list[str]) -> set[tuple[str, ...]]:
    """至少连续四个相异标签顺序相同，防止正文词汇表碰巧复用菜单名称。"""
    labels = _labels(lines)
    runs = (tuple(labels[i:i + 4]) for i in range(len(labels) - 3))
    return {run for run in runs if len(set(run)) == 4}


def _matches_known(lines: list[str], shared: set[str]) -> bool:
    values = set(_labels(lines))
    if values.issubset(shared):
        return True
    # 整栏有时被识别为单块，边缘个别字会漂移。多条截断标签、至少四个有序
    # 匹配和过半相同标签同时存在，才采纳完整的多行框。
    return (len(values & shared) >= 4 and len(values & shared) * 2 >= len(values)
            and sum(bool(_ELLIPSIS.search(v)) for v in values) >= 3)


def _menu_indices(
    group: list[int], entries: dict[int, list[str]], known: set[tuple[str, ...]], *,
    regions: list[LayoutRegion], right: bool, paired_outline: set[int],
) -> set[int]:
    lines = [s for i in group for s in entries[i]]
    if _menu(lines, right=right):
        merged = {i for i in group if _merged_control_entries(regions[i].content)}
        if merged:
            other = [s for i in group if i not in merged for s in entries[i]]
            if (len(set(_labels(other))) < 4
                    or (sum(bool(_ELLIPSIS.search(s)) for s in other) < 2
                        and not any(_TREE.match(s) for s in other))):
                return set()
        return set(group)
    if group and set(group).issubset(paired_outline):
        return set(group)
    if not known:
        return set()
    shared = {s for run in _sequences(lines) & known for s in run}
    return {i for i in group if _matches_known(entries[i], shared)}


def _column_groups(
    indices: list[int], regions: list[LayoutRegion], entries: dict[int, list[str]],
) -> Iterator[list[int]]:
    """各行直接对齐界面锚点，允许树形缩进；无锚点时要求整栏共享横坐标。"""
    anchors = {
        (regions[i].bbox[0], regions[i].bbox[2]) for i in indices
        if any(_CONTROL.fullmatch(label) or _PAIRED_OUTLINE.fullmatch(label)
               or (regions[i].label == "algorithm"
                   and len(set(_labels(entries[i]))) >= 8
                   and _PACKED_OUTLINE.fullmatch(label))
               for label in _labels(entries[i]))
    }
    emitted: set[tuple[int, ...]] = set()
    for left, end in sorted(anchors):
        column = tuple(i for i in indices if regions[i].bbox[0] < end
                       and regions[i].bbox[2] > left)
        if column not in emitted:
            emitted.add(column)
            yield list(column)
    group: list[int] = []
    right = 0
    for i in sorted(indices, key=lambda n: regions[n].bbox[0]):
        left, _, end, _ = regions[i].bbox
        if group and left >= right:
            if tuple(sorted(group)) not in emitted:
                yield group
            group = []
        right = min(right, end) if group else end
        group.append(i)
    if group and tuple(sorted(group)) not in emitted:
        yield group


def _vertical_groups(
    indices: list[int], regions: list[LayoutRegion], height: int,
) -> Iterator[list[int]]:
    """连续的纵向菜单。一段明显留白隔开的其他栏块单独判定。"""
    group: list[int] = []
    bottom = 0
    for i in sorted(indices, key=lambda n: regions[n].bbox[1]):
        y, end = regions[i].bbox[1], regions[i].bbox[3]
        if group and y - bottom > height * 0.055:
            yield group
            group = []
        bottom = max(bottom, end)
        group.append(i)
    if group:
        yield group


def _independent_boxes(indices: set[int], regions: list[LayoutRegion]) -> set[int]:
    """图内 UI、表内文字或叠在正文上的框属于文档内容，保留对应行。"""
    others = [r.bbox for i, r in enumerate(regions) if i not in indices]
    independent: set[int] = set()
    for i in indices:
        x, y, right, bottom = regions[i].bbox
        area = (right - x) * (bottom - y)
        for left, top, end, lower in others:
            dx = max(0, min(right, end) - max(x, left))
            dy = max(0, min(bottom, lower) - max(y, top))
            if dx * dy > area * 0.15:
                break
        else:
            independent.add(i)
    return independent


def _paired_heading(
    page: PageOCR, group: list[int], entries: dict[int, list[str]],
) -> int | None:
    """只把纵向顶部附近的大纲标题当作该组起点。"""
    if not group:
        return None
    top = page.layout_regions[group[0]].bbox[1]
    for position, index in enumerate(group):
        if page.layout_regions[index].bbox[1] - top > 0.1 * page.image_size[1]:
            break
        if any(_PAIRED_OUTLINE.fullmatch(value)
               or (page.layout_regions[index].label == "algorithm"
                   and _PACKED_OUTLINE.fullmatch(value))
               for value in _labels(entries[index])):
            return position
    return None


def _paired_outline_lines(
    page: PageOCR, group: list[int], entries: dict[int, list[str]],
) -> bool:
    """同页确认左侧 UI 后，识别右侧连续的窄长大纲行。"""
    w, h = page.image_size
    packed = (
        len(group) == 1 and page.layout_regions[group[0]].label == "algorithm"
        and len(set(_labels(entries[group[0]]))) >= 8
        and bool(_PACKED_OUTLINE.fullmatch(_labels(entries[group[0]])[0]))
    )
    if (not packed and len(group) < 8) or _paired_heading(page, group, entries) is None:
        return False
    boxes = [page.layout_regions[i].bbox for i in group]
    return (
        (packed or all(page.layout_regions[i].label in {"text", "paragraph_title"}
                       for i in group))
        and all(x0 >= 0.72 * w and x1 - x0 <= 0.22 * w
                for x0, _, x1, _ in boxes)
        and max(box[2] for box in boxes) >= 0.87 * w
        and max(box[3] for box in boxes) - min(box[1] for box in boxes) >= 0.3 * h
    )


def _paired_group(
    page: PageOCR, group: list[int], entries: dict[int, list[str]],
    paired_outline: set[int], *, eligible: bool,
) -> tuple[list[int], set[int]]:
    """忽略大纲标题前的按钮；独立性过滤后必须重新确认完整证据。"""
    lines = [value for index in group for value in entries[index]]
    if (not eligible or _menu(lines, right=True)
            or not _paired_outline_lines(page, group, entries)):
        return group, paired_outline
    heading = _paired_heading(page, group, entries)
    assert heading is not None
    trimmed = group[heading:]
    if not _paired_outline_lines(page, trimmed, entries):
        return group, paired_outline
    return trimmed, paired_outline | set(trimmed)


def _rail(
    page: PageOCR, entries: dict[int, list[str]], known: set[tuple[str, ...]], *,
    right: bool, paired_ui: bool = False,
) -> list[set[int]]:
    w, h = page.image_size
    regions = page.layout_regions
    # 右侧整列大纲单独出现时有歧义；仅对同页另有明确界面菜单的窄长单列表放行。
    paired_outline = {
        i for i, lines in entries.items()
        if right and paired_ui and regions[i].label == "table"
        and len(lines) >= 8 and lines[0].strip().casefold() in {"大纲", "outline"}
        and (rows := _table_rows(regions[i].content))
        and all(len(row) == 1 for row in rows)
        and regions[i].bbox[0] >= 0.72 * w and regions[i].bbox[2] >= 0.9 * w
        and regions[i].bbox[2] - regions[i].bbox[0] <= 0.22 * w
        and regions[i].bbox[3] - regions[i].bbox[1] >= 0.4 * h
    }
    # 镜像右侧栏到相同坐标系。宽正文块的内侧边缘提供分栏证据。
    xs = [
        (w - r.bbox[2], w - r.bbox[0]) if right else (r.bbox[0], r.bbox[2])
        for r in regions
    ]
    anchors = [
        i for i, (start, end) in enumerate(xs)
        if 0.13 * w <= start <= 0.64 * w and end - start >= 0.23 * w
        and (regions[i].content.strip() or regions[i].label in {"image", "chart"})
    ]
    for anchor in sorted(anchors, key=lambda i: xs[i][0]):
        boundary = min(xs[anchor][0] - 0.004 * w, 0.43 * w)
        indices = [i for i in entries if xs[i][1] <= boundary and xs[i][0] < 0.26 * w]
        selected: list[set[int]] = []
        groups = (group for column in _column_groups(indices, regions, entries)
                  for group in _vertical_groups(column, regions, h))
        for group in groups:
            group, paired = _paired_group(
                page, group, entries, paired_outline, eligible=right and paired_ui,
            )
            candidates = _menu_indices(
                group, entries, known, regions=regions, right=right,
                paired_outline=paired,
            )
            if not candidates:
                continue
            # 右大纲标题还限定栏的横向范围；靠近右栏的独立正文标签不能仅
            # 因同处纵向序列就被删除，嵌套项目仍可相对标题内缩。
            outline_heads = [
                i for i in candidates if right
                and any(_OUTLINE.fullmatch(v) for v in _labels(entries[i]))
            ]
            if outline_heads:
                limit = max(xs[i][1] for i in outline_heads) + 0.04 * w
                group = [i for i in group if xs[i][1] <= limit]
                candidates = _menu_indices(
                    group, entries, known, regions=regions, right=right,
                    paired_outline=paired_outline,
                )
                if not candidates:
                    continue
            # 只为已具菜单特征的组检查相交。嵌图中的控件不能证明图外短句是导航。
            independent = _independent_boxes(candidates, regions)
            if independent != candidates:
                group = [i for i in group if i in independent]
                group, paired = _paired_group(
                    page, group, entries, paired_outline, eligible=right and paired_ui,
                )
                candidates = _menu_indices(
                    group, entries, known, regions=regions, right=right,
                    paired_outline=paired,
                )
            if not candidates:
                continue
            top = min(regions[i].bbox[1] for i in candidates)
            bottom = max(regions[i].bbox[3] for i in candidates)
            if (bottom - top < 0.12 * h or regions[anchor].bbox[1] >= bottom
                    or regions[anchor].bbox[3] <= top):
                continue
            selected.append(candidates)
        if selected:
            return selected
    return []


class SidebarFilter:
    """每次文档任务持有一个实例，跨页只复用上次确认的菜单词作为辅助证据。"""

    def __init__(self) -> None:
        self._left: set[tuple[str, ...]] = set()
        self._right: set[tuple[str, ...]] = set()
        self.unverified_outline_lines = 0

    def clean(
        self, page: PageOCR, *, outline_evidence: list[TextLine] | None = None,
    ) -> tuple[list[int], int]:
        """返回证据 region 序号和移除行数，仅更改有唯一对应关系的成稿行。"""
        self.unverified_outline_lines = 0
        w, h = page.image_size
        if w <= 0 or h <= 0:
            return [], 0
        regions = page.layout_regions
        entries = {
            i: rows for i, r in enumerate(regions)
            if 0 <= r.bbox[0] < r.bbox[2] <= w and 0 <= r.bbox[1] < r.bbox[3] <= h
            and (r.bbox[2] <= 0.43 * w or r.bbox[0] >= 0.57 * w)
            and (rows := _entries(r))
        }
        if not entries:
            return [], 0
        selected: set[int] = set()
        paired_ui = False
        for right, known in ((False, self._left), (True, self._right)):
            sequences: set[tuple[str, ...]] = set()
            for found in _rail(page, entries, known, right=right, paired_ui=paired_ui):
                ordered = sorted(found, key=lambda n: (regions[n].bbox[1], n))
                labels = [s for i in ordered for s in entries[i]]
                # 序列证据只在同一栏内成立，不能用不同栏的相邻词拼出模板。
                if _menu(labels, right=right):
                    sequences.update(_sequences(labels))
                selected.update(found)
            if sequences:
                known.clear()
                known.update(sequences)
                if not right:
                    paired_ui = True
        confirmed = _verified_outline_regions(page, outline_evidence or [])
        self.unverified_outline_lines = sum(
            1 for index, supported in confirmed.items()
            for line in markdown_lines(regions[index].content)
            if line.strip() and _key(line) not in supported
        )
        selected.update(confirmed)
        if not selected:
            return [], 0
        text, count = _remove_matched(
            page.text, regions, selected, confirmed_outline=confirmed,
        )
        if count:
            page.cleaned_text = text
        return sorted(selected), count


def outline_evidence_needed(page: PageOCR) -> bool:
    """只有可能命中独立右侧大纲的页才读取同轮画布证据。"""
    return bool(_outline_regions(page))


def _outline_regions(page: PageOCR) -> list[int]:
    width, height = page.image_size
    if width <= 0 or height <= 0:
        return []
    result: list[int] = []
    for index, region in enumerate(page.layout_regions):
        if region.label not in {"text", "algorithm"}:
            continue
        entries = _entries(region)
        if (len(set(_labels(entries))) < 8 or not entries
                or not re.match(r"^(?:大纲|outline)(?:\W|$)", entries[0], re.I)):
            continue
        x0, y0, x1, y1 = region.bbox
        if not (0.72 * width <= x0 < x1 <= width and 0 <= y0 < y1 <= height
                and x1 - x0 <= 0.22 * width and x1 >= 0.87 * width
                and y1 - y0 >= 0.3 * height):
            continue
        if index not in _independent_boxes({index}, page.layout_regions):
            continue
        if not any(
            other.label in {"text", "algorithm", "table", "image"}
            and other.bbox[2] <= x0 and other.bbox[2] - other.bbox[0] >= 0.23 * width
            and other.bbox[1] < y1 and other.bbox[3] > y0
            for other in page.layout_regions
        ):
            continue
        result.append(index)
    return result


def _verified_outline_regions(
    page: PageOCR, evidence: list[TextLine],
) -> dict[int, set[LineKey]]:
    """要求同轮 PP 逐行文字及位置同时支持 VL 整块大纲。"""
    if not evidence:
        return {}
    selected: dict[int, set[LineKey]] = {}
    positions = Counter(line.bbox for line in evidence)
    for index in _outline_regions(page):
        region = page.layout_regions[index]
        x0, y0, x1, y1 = region.bbox
        inside = [
            line.text.strip() for line in evidence
            if 0.45 <= line.score <= 1 and positions[line.bbox] == 1
            and x0 <= (line.bbox[0] + line.bbox[2]) / 2 <= x1
            and y0 <= (line.bbox[1] + line.bbox[3]) / 2 <= y1
        ]
        if not any(re.match(r"^(?:大纲|outline)(?:\W|$)", x.strip(), re.I)
                   for x in inside):
            continue
        entries = _entries(region)
        # 文字核对不能沿用菜单发现时的大小写折叠或符号清除（mV / MV、> 等）。
        support = Counter(inside)
        counts = Counter(_key(entry) for entry in entries)
        matches = {
            _key(entry) for entry in entries
            if support[entry] == 1 and counts[_key(entry)] == 1
        }
        if len(matches) >= 8 and len(matches) * 2 >= len(counts):
            heading = entries[0].casefold()
            if (_PAIRED_OUTLINE.fullmatch(heading) or _PACKED_OUTLINE.fullmatch(heading)
                    or re.fullmatch(r"(?:大纲|outline)\s*□□", heading)):
                if counts[_key(entries[0])] == 1:
                    matches.add(_key(entries[0]))
            selected[index] = matches
    return selected


def _plain_lines(lines: list[str]) -> Iterator[tuple[int, LineKey]]:
    """枚举结构外文字和整行完整表格，保持围栏代码、多行表格及缩进代码。"""
    fence = ""
    in_table = False
    for i, line in enumerate(lines):
        mark = _FENCE.match(line)
        if fence:
            if line.strip().rstrip(fence[0]) == "" and len(line.strip()) >= len(fence):
                fence = ""
        elif mark:
            fence = mark[1]
        elif not in_table and not line.startswith(("    ", "\t")):
            if "<" not in line or TABLE_RE.fullmatch(line.strip()):
                yield i, _key(line)
        if "<table" in line.lower():
            in_table = True
        if "</table>" in line.lower():
            in_table = False


def _plain_multiline_tables(lines: list[str]) -> Iterator[tuple[int, int, LineKey]]:
    """枚举围栏之外独占多行的整表，不能按单元格或表中换行删除。"""
    fence = ""
    start: int | None = None
    for i, line in enumerate(lines):
        if start is not None:
            if "</table>" in line.lower():
                table = "".join(lines[start:i + 1]).strip()
                if TABLE_RE.fullmatch(table):
                    yield start, i + 1, _key(table)
                start = None
            continue
        if fence:
            if line.strip().rstrip(fence[0]) == "" and len(line.strip()) >= len(fence):
                fence = ""
        elif mark := _FENCE.match(line):
            fence = mark[1]
        elif (line.lstrip().lower().startswith("<table")
              and "</table>" not in line.lower()):
            start = i


def _remove_matched(
    text: str, regions: list[LayoutRegion], selected: set[int], *,
    confirmed_outline: dict[int, set[LineKey]] | None = None,
) -> tuple[str, int]:
    """保护同名正文。某行同时属于正文或在 Markdown 多出一次，就保留所有对应行。"""
    target: Counter[LineKey] = Counter()
    others: set[LineKey] = set()
    for i, r in enumerate(regions):
        content = r.content.strip()
        keys = ([_key(content)] if TABLE_RE.fullmatch(content)
                else [_key(s) for s in markdown_lines(r.content) if s.strip()])
        if i in selected:
            if confirmed_outline is not None and i in confirmed_outline:
                keys = [key for key in keys if key in confirmed_outline[i]]
            target.update(keys)
        else:
            others.update(keys)
    lines = markdown_lines(text, keepends=True)
    counts = Counter(
        _key(line) for line in lines if not TABLE_RE.fullmatch(line.strip())
    )
    counts.update(_key(match.group()) for match in TABLE_RE.finditer(text))
    allowed = {k for k, n in target.items() if counts[k] == n and k not in others}
    starts = list(accumulate(map(len, lines), initial=0))
    protected = {
        i for start, stop in literal_ranges(text)
        for i in range(bisect_right(starts, start) - 1, bisect_right(starts, stop - 1))
    }
    removed = {i for i, key in _plain_lines(lines) if key in allowed} - protected
    tables = [(start, end) for start, end, key in _plain_multiline_tables(lines)
              if key in allowed and protected.isdisjoint(range(start, end))]
    if not removed and not tables:
        return text, 0
    # 仅收走被清理行后的空白，保留其余代码、段落和表格中的原始空白。
    drop = removed | {
        i + 1 for i in removed if i + 1 < len(lines) and not lines[i + 1].strip()
    }
    for start, end in tables:
        drop.update(range(start, end))
        if end < len(lines) and not lines[end].strip():
            drop.add(end)
    clean = "".join(line for i, line in enumerate(lines) if i not in drop)
    if not clean.strip():
        return text, 0
    return clean, len(removed) + sum(end - start for start, end in tables)
