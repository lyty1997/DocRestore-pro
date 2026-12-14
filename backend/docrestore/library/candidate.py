# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""文本、任务和后续归档入口共用的准入判定及有序清单。"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, JsonValue, model_validator

from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE

from .contracts import Contract, LibraryError, canonical, digest
from .objects import Holder, Ref
from .spans import Reading

Origin = Literal["personal", "unknown", "delivered"]
Format = Literal["markdown", "txt", "document", "ppt", "code"]


class Policy(Contract):
    """本次固定为本机操作。永久本机限制与未来另行授权分开。"""

    local_only: bool = False
    version: int = Field(default=1, ge=1)
    processing: Literal["local"] = "local"

    @property
    def hash(self) -> str:
        return digest(canonical(self.model_dump()))


class Decision(Contract):
    origin: Origin
    policy: Policy
    signals: list[str]
    private_task: bool
    check: Literal["unknown", "unchecked", "verified", "incomplete"]

    @property
    def isolated(self) -> bool:
        return self.check == "incomplete"


def decide(
    *, delivered: bool, origin: Origin, policy: Policy, texts: list[str],
    incomplete: bool = False, warning_codes: tuple[str, ...] = (),
    verified: bool = False, private_task: bool = False,
) -> Decision:
    """任何未完成信号优先。无信号只说明没有观察到，不能据此宣称检查通过。"""
    if not delivered:
        raise LibraryError("RESULT_NOT_DELIVERED", 409)
    signals: list[str] = []
    if incomplete:
        signals.append("task")
    if "pii_entity_check_incomplete" in warning_codes:
        signals.append("warning")
    for text in texts:
        first = text.lstrip().lstrip("\ufeff").lstrip()
        if first.startswith(INCOMPLETE_ENTITY_NOTICE):
            signals.append("notice")
            break
    policy = policy.model_copy(update={
        "local_only": policy.local_only or private_task or origin == "unknown",
    })
    return Decision(
        origin=origin, policy=policy, signals=signals, private_task=private_task,
        check="incomplete" if signals else (
            "verified" if verified and origin == "delivered"
            else "unchecked" if origin == "personal" else "unknown"
        ),
    )


class Asset(Contract):
    name: str
    media_type: str
    ref: Ref
    retainable: bool = True
    requires_original: str | None = None
    comparison_kind: Literal["native", "reviewed", "ocr"] | None = None


class Unit(Contract):
    """字节范围始终指向独立的阅读正文，不使用 OCR 文本的偏移。"""

    name: str
    body: Ref
    assets: list[Asset] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    evidence: dict[str, JsonValue] = Field(default_factory=dict)
    reading: Reading | None = None

    @model_validator(mode="after")
    def roles(self) -> Self:
        if self.body.role != "body" or any(a.ref.role == "body" for a in self.assets):
            raise ValueError("正文与附属文件角色不匹配")
        return self


class Attempt(Contract):
    operation_id: str
    item_id: str
    attempt: int = Field(default=1, ge=1)

    @property
    def holder(self) -> Holder:
        return Holder("operation", digest(canonical(self.model_dump())))


class Candidate(Contract):
    attempt: Attempt
    name: str
    format: Format
    units: list[Unit] = Field(min_length=1)
    decision: Decision
    quality: dict[str, JsonValue] = Field(default_factory=dict)
    provenance: dict[str, JsonValue] = Field(default_factory=dict)
    format_version: Literal[1] = 1

    @property
    def refs(self) -> list[Ref]:
        return [ref for unit in self.units
                for ref in (unit.body, *(asset.ref for asset in unit.assets))]

    @property
    def snapshot(self) -> str:
        return digest(canonical(self.model_dump(mode="json")))

    @model_validator(mode="after")
    def references(self) -> Self:
        if len({ref.id for ref in self.refs}) != len(self.refs):
            raise ValueError("清单内引用标识必须唯一")
        return self
