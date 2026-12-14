# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""读取已核实的代码子项。逐文件核验索引、已交付字节、可选行框与冲突。"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field, JsonValue, TypeAdapter, ValidationError

from docrestore.output.code_renderer import code_file_path

from .contracts import LibraryError, canonical, digest
from .delivery import Delivery, Material, Notice, ReadingUnit
from .spans import ReadingBudget

_INDEX = TypeAdapter(list[dict[str, JsonValue]])


class Entry(BaseModel):
    path: str
    source_binding: dict[str, str] = Field(default_factory=dict)
    source_pages: list[str] = Field(default_factory=list)
    source_page_ranges: list[dict[str, JsonValue]] = Field(default_factory=list)
    line_conflicts: list[dict[str, JsonValue]] = Field(default_factory=list)
    line_count: int | None = None
    line_no_range: list[int] = Field(default_factory=list)
    line_map_basis: str | None = None
    quality: dict[str, JsonValue] = Field(default_factory=dict)
    flags: list[str] = Field(default_factory=list)


class Box(BaseModel):
    line_no: int
    page: str
    bbox: list[int] = Field(min_length=4, max_length=4)


class Geometry(BaseModel):
    path: str
    lines: list[Box]
    line_map: list[int | None] = Field(default_factory=list)


class Layout(BaseModel):
    version: Literal[1]
    files: list[Geometry]


def _layouts(raw: bytes | None) -> dict[str, Geometry]:
    if raw is None:
        return {}
    try:
        layout = Layout.model_validate_json(raw, strict=True)
    except ValidationError:
        return {}
    result = {item.path: item for item in layout.files}
    if len(result) != len(layout.files):
        raise LibraryError("CODE_PATH_AMBIGUOUS", 422)
    return result


def _path(path: str) -> PurePosixPath:
    name = code_file_path(path)
    if name is None:
        raise LibraryError("CODE_PATH_AMBIGUOUS", 422)
    return name


def _eligible(conflict: dict[str, JsonValue] | None, box: Box) -> bool:
    """放大镜允许借同号页作参考，冲突行定位则必须指向实际选中的一栏。"""
    x1, y1, x2, y2 = box.bbox
    if not (0 <= x1 < x2 and 0 <= y1 < y2):
        return False
    if conflict is None:
        return True
    alternatives = conflict.get("alternatives")
    if not isinstance(alternatives, list):
        return False
    selected = [
        row for row in alternatives
        if isinstance(row, dict) and row.get("selected_by_merge") is True
    ]
    if len(selected) != 1:
        return False
    winner = selected[0]
    return (
        box.page == f"{winner.get('page')}.col{winner.get('column')}"
        and winner.get("bbox") == box.bbox
    )


def _source_lines(text: str, count: int | None) -> list[str]:
    """仅当多出一个终止空串，才是渲染器补的 LF。"""
    lines = text.split("\n")
    if lines[-1] == "" and len(lines) - 1 == count:
        lines.pop()
    return lines if len(lines) == count else []


def _line_boxes(
    entry: Entry, layout: Geometry, text: str,
) -> list[JsonValue]:
    if (
        digest(canonical(layout.model_dump(exclude_unset=True)))
        != entry.source_binding.get("layout")
        or len(entry.line_no_range) != 2
        or ("code.grouping.large_gap_collapsed" in entry.flags
            and (entry.line_map_basis != "ocr_numbers" or not layout.line_map))
    ):
        return []
    base, limit = entry.line_no_range
    by_number = {box.line_no: box for box in layout.lines}
    if len(by_number) != len(layout.lines) or base < 0 or limit < base:
        return []
    mapping: list[int | None] = list(layout.line_map)
    # 精修前的索引行数不能覆盖精修映射。
    lines = _source_lines(text, len(mapping) if mapping else entry.line_count)
    if not lines:
        return []
    if not mapping:
        if limit - base + 1 != len(lines):
            return []
        mapping = [base + i for i in range(len(lines))]
    boxes: list[JsonValue] = []
    conflicts = {
        n: row for row in entry.line_conflicts
        if isinstance(n := row.get("line_no"), int)
    }
    for i, number in enumerate(mapping):
        if number is None or not lines[i].strip():
            continue
        box = by_number.get(number)
        if not box or not base <= number <= limit or box.page not in entry.source_pages:
            continue
        if not _eligible(conflicts.get(number), box):
            continue
        boxes.append({"line": i + 1, **box.model_dump()})
    return boxes


def _read_source(delivery: Delivery, entry: Entry, budget: ReadingBudget) -> bytes:
    path = _path(entry.path)
    body = delivery.files.read(delivery.directory / "files" / path)
    if body is None:
        raise LibraryError("CODE_FILE_MISSING", 422)
    budget.take_lines(body)
    return body


def _inspect_file(
    delivery: Delivery, entry: Entry, raw: dict[str, JsonValue],
    geometry: Geometry | None, body: bytes,
) -> ReadingUnit:
    text = body.decode("utf-8")
    if "\0" in text:
        raise LibraryError("CODE_FILE_INVALID", 422)
    delivery.texts.append(text)
    unit = ReadingUnit(entry.path, body, {
        "precision": "file_line", "quality": entry.quality,
        "flags": list(entry.flags), "boxes": [],
    }, missing=["ORIGINAL_MISSING"])
    fields = {k: v for k, v in raw.items() if k != "source_binding"}
    if (
        entry.source_binding.get("body") != digest(body)
        or entry.source_binding.get("index") != digest(canonical(fields))
    ):
        unit.missing.append("CODE_MAPPING_UNVERIFIED")
        return unit
    unit.evidence["source_ranges"] = list(entry.source_page_ranges)
    unit.evidence["aligned_body"] = digest(body)
    if entry.line_conflicts:
        unit.evidence["conflict_lines"] = [
            item.get("line_no") for item in entry.line_conflicts
        ]
        unit.assets.append(Material(
            f"{entry.path}.conflicts.json", "application/json", "comparison",
            canonical(entry.line_conflicts), "ocr",
        ))
    boxes = _line_boxes(entry, geometry, text) if geometry else []
    if boxes:
        unit.evidence["precision"] = "line_box"
        unit.evidence["boxes"] = boxes
    else:
        unit.missing.append("CODE_BOXES_UNAVAILABLE")
    return unit


def _partial(delivery: Delivery, body: bytes | None) -> None:
    if not body or not body.strip():
        raise LibraryError("RESULT_NOT_DELIVERED")
    delivery.units = [ReadingUnit(
        "document.md", body, {"precision": "text"}, missing=["CODE_RESTRICTED"],
    )]


def inspect_code(
    delivery: Delivery, body: bytes | None, index: bytes | None, layout: bytes | None,
    warnings: list[Notice],
) -> None:
    if delivery.decision().isolated:
        _partial(delivery, body)
        return
    if not index:
        raise LibraryError("CODE_INDEX_REQUIRED", 422)
    try:
        fields = _INDEX.validate_json(index, strict=True)
        entries = [Entry.model_validate(row, strict=True) for row in fields]
    except ValidationError:
        raise LibraryError("CODE_INDEX_INVALID", 422) from None
    if not entries:
        raise LibraryError("CODE_INDEX_REQUIRED", 422)
    for warning in warnings:
        if warning.code == "code_files_summary" and "files" in warning.params:
            if str(warning.params["files"]) != str(len(entries)):
                raise LibraryError("CODE_INDEX_INCOMPLETE", 422)
    if len({entry.path for entry in entries}) != len(entries):
        raise LibraryError("CODE_PATH_AMBIGUOUS", 422)
    # 先按所有文件的实际字节核对总行数，避免超限后仍解析整份行框或相信旧索引。
    budget = ReadingBudget()
    sources = [_read_source(delivery, entry, budget) for entry in entries]
    geometries = _layouts(layout)
    delivery.units = [
        _inspect_file(delivery, entry, row, geometries.get(entry.path), source)
        for entry, row, source in zip(entries, fields, sources, strict=True)
    ]
    if delivery.decision().isolated:
        _partial(delivery, body)
