# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""画布前置版面证据的共享校验契约。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class LayoutEvidence(BaseModel):
    """PP 版面框，历史产物可能没有保存模型置信分。"""

    model_config = ConfigDict(extra="forbid")
    bbox: tuple[int, int, int, int]
    label: str
    score: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class LineEvidence(BaseModel):
    """PP 行识别结果，分数属于文字识别而非版面框。"""

    model_config = ConfigDict(extra="forbid")
    bbox: tuple[int, int, int, int]
    text: str
    score: float = Field(ge=0, le=1, allow_inf_nan=False)


class PageEvidence(BaseModel):
    """同一张画布上的版面与逐行证据。"""

    model_config = ConfigDict(extra="forbid")
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    layout: list[LayoutEvidence]
    guard_layout: list[LayoutEvidence] = Field(default_factory=list)
    lines: list[LineEvidence]
