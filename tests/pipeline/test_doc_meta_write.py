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
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""``Pipeline._write_doc_meta_sidecar`` 输出层落盘测试（JSON 导出 #5）。

直接驱动收尾时的 ``.doc_meta.json`` 落盘：doc/ppt 从最终 ``PipelineResult`` 取
gaps/脱敏/warnings 忠实落盘；代码模式（code_enabled=True）跳过不落。
"""

from __future__ import annotations

from pathlib import Path

from docrestore.models import (
    Gap,
    PipelineResult,
    PipelineWarning,
    RedactionRecord,
)
from docrestore.output.doc_meta_sidecar import (
    DOC_META_FILENAME,
    GapSummary,
    RedactionEntry,
    WarningEntry,
    load_doc_meta,
)
from docrestore.pipeline.config import LLMConfig, PipelineConfig
from docrestore.pipeline.pipeline import Pipeline, _apply_pdf_missing_warnings


def _cfg() -> PipelineConfig:
    """关精修最小配置。"""
    return PipelineConfig(
        llm=LLMConfig(model="stub", enable_refine=False, enable_cache=False),
    )


def _result(out: Path) -> PipelineResult:
    """构造含三类语义字段的最终结果（redaction 非空以验证接线，管线 v1 恒空）。"""
    return PipelineResult(
        output_path=out / "document.md",
        markdown="# 标题\n\n正文",
        gaps=[
            Gap(
                after_image="p1.jpg", context_before="a",
                context_after="b", filled=True,
            ),
        ],
        warnings=[PipelineWarning(code="SEGMENT_TRUNCATED", params={"n": 1})],
        redaction_records=[
            RedactionRecord(
                kind="person_name", method="regex",
                placeholder="化名A", count=2,
            ),
        ],
    )


async def test_writes_meta_for_doc_mode(tmp_path: Path) -> None:
    """code_enabled=False：落 .doc_meta.json，三类字段忠实落盘。"""
    out = tmp_path / "out"
    out.mkdir()
    pipeline = Pipeline(_cfg())
    await pipeline._write_doc_meta_sidecar(
        out, _result(out), code_enabled=False,
    )

    assert (out / DOC_META_FILENAME).is_file()
    meta = load_doc_meta(out)
    assert meta is not None
    assert meta.gaps == [GapSummary(after_image="p1.jpg", filled=True)]
    assert meta.warnings == [
        WarningEntry(code="SEGMENT_TRUNCATED", params={"n": 1}),
    ]
    assert meta.redaction_summary == [
        RedactionEntry(
            kind="person_name", method="regex", placeholder="化名A", count=2,
        ),
    ]


async def test_skips_meta_for_code_mode(tmp_path: Path) -> None:
    """code_enabled=True：代码模式不落 .doc_meta.json。"""
    out = tmp_path / "out"
    out.mkdir()
    pipeline = Pipeline(_cfg())
    await pipeline._write_doc_meta_sidecar(
        out, _result(out), code_enabled=True,
    )
    assert not (out / DOC_META_FILENAME).exists()


def test_apply_pdf_missing_warnings_returns_changed(tmp_path: Path) -> None:
    """#5 审查 F2：追加缺页 warning 就地改，并返回实际变更的结果供重写。"""
    out = tmp_path / "out"
    r = _result(out)  # doc_dir 默认 ""
    changed = _apply_pdf_missing_warnings([r], {"": 3})
    assert changed == [r]
    assert any(
        w.code == "pdf_pages_missing" and w.params.get("count") == 3
        for w in r.warnings
    )
    # 无缺页映射 → 不改、返回空
    r2 = _result(out)
    assert _apply_pdf_missing_warnings([r2], {}) == []
    assert all(w.code != "pdf_pages_missing" for w in r2.warnings)


async def test_rewrite_doc_meta_syncs_pdf_missing_warning(tmp_path: Path) -> None:
    """#5 审查 F2：缺页 warning 在首次落盘后追加，重写让 sidecar 与 DB 一致。"""
    out = tmp_path / "out"
    out.mkdir()
    pipeline = Pipeline(_cfg())
    result = _result(out)  # doc_dir="" → 落根
    # 首次落盘（尚无缺页 warning）
    await pipeline._write_doc_meta_sidecar(out, result, code_enabled=False)
    meta0 = load_doc_meta(out)
    assert meta0 is not None
    assert all(w.code != "pdf_pages_missing" for w in meta0.warnings)
    # 追加缺页 warning 后重写
    changed = _apply_pdf_missing_warnings([result], {"": 3})
    await pipeline._rewrite_doc_meta_for_pdf(changed, out, code_enabled=False)
    meta1 = load_doc_meta(out)
    assert meta1 is not None
    assert any(
        w.code == "pdf_pages_missing" and w.params.get("count") == 3
        for w in meta1.warnings
    )
