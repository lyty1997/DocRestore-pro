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

"""文档语义 sidecar ``.doc_meta.json``（JSON 导出 #5，设计 json-export.md §7）。

``PipelineResult`` 的 ``gaps`` / ``redaction_records`` 仅内存态、重启即丢
（``warnings`` 虽入 DB，但为让导出器离线自足一并收录）。本 sidecar 在输出层
落盘这三类**语义**信息，使对外 JSON 离线可重现、重启不丢。纯函数（dataclass
+ 序列化），复用 ``sidecar_common``。

**PII 面**：``redaction_summary`` 只留 kind/method/placeholder/count
（``RedactionRecord`` 设计即不含原文）；``gaps`` 只留 ``after_image`` +
``filled``（补充正文已在 ``document.md`` 内，不重复暴露上下文）；``warnings``
是 i18n code+params。全字段 PII 安全。

反序列化宽松：坏条目跳过、不整份失败（向后兼容、容损）；版本不符 → None（当无数据）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from docrestore.models import Gap, PipelineWarning, RedactionRecord
from docrestore.output.sidecar_common import (
    load_json_sidecar,
    write_json_sidecar,
)

#: sidecar 文件名：dot 前缀=内部文件，不进下载 zip / asset 白名单。
DOC_META_FILENAME = ".doc_meta.json"
INCOMPLETE_ENTITY_NOTICE = (
    "脱敏检查未完成。本稿仅作了部分遮盖，仍可能含有人名、机构名等敏感内容。"
)


def entity_check_notice_end(markdown: str) -> int | None:
    """返回首段提示后的原串偏移，兼容旧稿的 BOM、空行及缩进。"""
    first = markdown.lstrip().lstrip("\ufeff").lstrip()
    if first.startswith(INCOMPLETE_ENTITY_NOTICE):
        return len(markdown) - len(first) + len(INCOMPLETE_ENTITY_NOTICE)
    return None


def has_entity_check_notice(markdown: str) -> bool:
    """交付和资料库共用首段提示判断。"""
    return entity_check_notice_end(markdown) is not None


def with_entity_check_notice(markdown: str, *, incomplete: bool) -> str:
    """未完成的交付稿在可见首段保留一次说明，兼容旧稿和人工编辑。"""
    if not incomplete or has_entity_check_notice(markdown):
        return markdown
    return INCOMPLETE_ENTITY_NOTICE + "\n\n" + markdown


#: schema 版本：读到不匹配版本即视为无数据（fail-safe）。
_META_VERSION = 1


@dataclass(frozen=True)
class GapSummary:
    """内容缺口摘要：出现在哪张照片之后 + 是否已自动补充。"""

    after_image: str
    filled: bool


@dataclass(frozen=True)
class RedactionEntry:
    """脱敏摘要条目（不含原文 PII）。"""

    kind: str  # phone/email/id_card/bank_card/person_name/org_name
    method: str  # regex / llm
    placeholder: str
    count: int


@dataclass(frozen=True)
class WarningEntry:
    """软降级警告：i18n code + 插值参数（值仅 str/int）。"""

    code: str
    params: dict[str, str | int] = field(default_factory=dict)


@dataclass(frozen=True)
class DocMeta:
    """文档语义信息：缺口 + 脱敏摘要 + 警告。"""

    gaps: list[GapSummary] = field(default_factory=list)
    redaction_summary: list[RedactionEntry] = field(default_factory=list)
    warnings: list[WarningEntry] = field(default_factory=list)
    version: int = _META_VERSION


# ── 构造：PipelineResult 字段 → sidecar ───────────────────────


def build_doc_meta(
    gaps: Sequence[Gap],
    redaction_records: Sequence[RedactionRecord],
    warnings: Sequence[PipelineWarning],
) -> DocMeta:
    """从 ``PipelineResult`` 的三类字段构造 ``DocMeta``（PII 安全裁剪）。"""
    return DocMeta(
        gaps=[GapSummary(after_image=g.after_image, filled=g.filled) for g in gaps],
        redaction_summary=[
            RedactionEntry(
                kind=r.kind, method=r.method,
                placeholder=r.placeholder, count=r.count,
            )
            for r in redaction_records
        ],
        warnings=[WarningEntry(code=w.code, params=dict(w.params)) for w in warnings],
    )


# ── 序列化 ────────────────────────────────────────────────────


def to_dict(meta: DocMeta) -> dict[str, object]:
    """``DocMeta`` → JSON 可序列化 dict。"""
    return {
        "version": meta.version,
        "gaps": [
            {"after_image": g.after_image, "filled": g.filled} for g in meta.gaps
        ],
        "redaction_summary": [
            {
                "kind": r.kind, "method": r.method,
                "placeholder": r.placeholder, "count": r.count,
            }
            for r in meta.redaction_summary
        ],
        "warnings": [
            {"code": w.code, "params": dict(w.params)} for w in meta.warnings
        ],
    }


# ── 反序列化（宽松：坏条目跳过、不整份失败）──────────────────


def _gap_from_dict(raw: object) -> GapSummary | None:
    """单缺口 dict → ``GapSummary``；字段非法返回 None。"""
    if not isinstance(raw, dict):
        return None
    after = raw.get("after_image")
    filled = raw.get("filled")
    if not isinstance(after, str) or not isinstance(filled, bool):
        return None
    return GapSummary(after_image=after, filled=filled)


def _redaction_from_dict(raw: object) -> RedactionEntry | None:
    """单脱敏 dict → ``RedactionEntry``；字段非法返回 None。"""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    method = raw.get("method")
    placeholder = raw.get("placeholder")
    count = raw.get("count")
    # bool 是 int 子类，但 count 语义为次数，bool 视为非法。
    if (
        not isinstance(kind, str)
        or not isinstance(method, str)
        or not isinstance(placeholder, str)
        or not isinstance(count, int)
        or isinstance(count, bool)
    ):
        return None
    return RedactionEntry(
        kind=kind, method=method, placeholder=placeholder, count=count,
    )


def _warning_from_dict(raw: object) -> WarningEntry | None:
    """单警告 dict → ``WarningEntry``；code 非法返回 None，params 逐项收窄。"""
    if not isinstance(raw, dict):
        return None
    code = raw.get("code")
    if not isinstance(code, str):
        return None
    params: dict[str, str | int] = {}
    raw_params = raw.get("params")
    if isinstance(raw_params, dict):
        for key, val in raw_params.items():
            if isinstance(key, str) and isinstance(val, (str, int)):
                params[key] = val
    return WarningEntry(code=code, params=params)


def from_dict(data: object) -> DocMeta | None:
    """JSON dict → ``DocMeta``；版本不符 / 顶层非法 → None（当无数据）。

    三类列表逐条宽松解析，坏条目跳过；缺列表按空处理，不致整份失败。
    """
    if not isinstance(data, dict) or data.get("version") != _META_VERSION:
        return None
    gaps = [
        g for g in map(_gap_from_dict, _as_list(data.get("gaps"))) if g is not None
    ]
    redactions = [
        r
        for r in map(_redaction_from_dict, _as_list(data.get("redaction_summary")))
        if r is not None
    ]
    warnings = [
        w
        for w in map(_warning_from_dict, _as_list(data.get("warnings")))
        if w is not None
    ]
    return DocMeta(
        gaps=gaps, redaction_summary=redactions, warnings=warnings,
    )


def _as_list(raw: object) -> list[object]:
    """把任意值收敛为 list（非 list → 空），供逐条解析。"""
    return list(raw) if isinstance(raw, list) else []


# ── 磁盘 I/O（同步；async 调用方用 asyncio.to_thread 包裹）─────


def write_doc_meta(output_dir: Path, meta: DocMeta) -> Path:
    """把 ``DocMeta`` 写到 ``output_dir/.doc_meta.json``，返回路径。"""
    return write_json_sidecar(output_dir / DOC_META_FILENAME, to_dict(meta))


def load_doc_meta(output_dir: Path) -> DocMeta | None:
    """读 ``.doc_meta.json`` → ``DocMeta``；缺失 / 损坏 / 版本不符 → None。"""
    data = load_json_sidecar(output_dir / DOC_META_FILENAME)
    return None if data is None else from_dict(data)
