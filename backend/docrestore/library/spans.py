# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""阅读快照中的有序字节范围。存储坐标不经过渲染或空白清洗。"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Literal, Self

from pydantic import Field, JsonValue, model_validator

from .contracts import Contract, LibraryError


@dataclass
class ReadingBudget:
    """仅在新建快照时按整份成稿计数。物理行包含空行，CRLF 计一次。"""

    lines: int = 16_384
    blocks: int = 16_384
    anchors: int = 32_768

    def take_lines(self, data: str | bytes) -> None:
        if isinstance(data, str):
            count = data.count("\n") + data.count("\r") - data.count("\r\n")
            tail = not data.endswith(("\n", "\r"))
        else:
            count = data.count(b"\n") + data.count(b"\r") - data.count(b"\r\n")
            tail = not data.endswith((b"\n", b"\r"))
        self.lines -= count + int(tail)
        self.check()

    def check(self) -> None:
        if min(self.lines, self.blocks, self.anchors) < 0:
            raise LibraryError("READING_LIMIT_EXCEEDED", 413)


class Span(Contract):
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    first_line: int = Field(ge=1)
    last_line: int = Field(ge=1)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end < self.start or self.last_line < self.first_line:
            raise ValueError("阅读范围逆序")
        return self


class Cell(Contract):
    number: int
    row: int
    column: int
    rowspan: int
    colspan: int
    header: bool
    element: Span
    value: Span
    headers: list[int]
    row_keys: list[int]


class Table(Contract):
    cells: list[Cell]
    grid: list[list[int]]


class Anchor(Contract):
    kind: Literal[
        "text", "candidate", "line_box", "file_line", "cell", "formula",
        "footnote", "attachment",
    ]
    span: Span
    detail: dict[str, JsonValue] = Field(default_factory=dict)


class Block(Contract):
    ordinal: int
    kind: str
    parent: int | None
    headings: list[int]
    span: Span
    anchors: list[Anchor]
    table: Table | None = None
    reason: str | None = None


class Reading(Contract):
    version: Literal[1] = 1
    body_sha256: str
    line_starts: list[int]
    blocks: list[Block]


class Lines:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.starts = [0, *(m.end() for m in re.finditer(rb"\r\n?|\n", data))]

    def span(self, start: int, end: int) -> Span:
        if start < 0 or end < start or end > len(self.data):
            raise LibraryError("READING_INVALID", 422)
        return Span(
            start=start, end=end, first_line=bisect_right(self.starts, start),
            last_line=bisect_right(self.starts, max(start, end - 1)),
        )

    def rows(self, first: int, stop: int) -> Span:
        """解析器给零基半开行号。只去掉末行的行分隔符，保留代码空格。"""
        if not 0 <= first < stop <= len(self.starts):
            raise LibraryError("READING_INVALID", 422)
        end = len(self.data)
        if stop < len(self.starts):
            end = self.starts[stop]
            end -= 2 if self.data[end - 2:end] == b"\r\n" else 1
        return self.span(self.starts[first], end)

    def read(self, span: Span) -> str:
        return self.data[span.start:span.end].decode()
