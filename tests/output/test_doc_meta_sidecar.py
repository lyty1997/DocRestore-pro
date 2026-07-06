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

"""``doc_meta_sidecar`` 纯模块测试（JSON 导出 #5）。

覆盖：build_doc_meta 裁剪（gap 只留 after_image/filled）、to_dict/from_dict 往返、
宽松反序列化（坏条目跳过）、版本不符 → None、缺文件 → None、磁盘 I/O。
"""

from __future__ import annotations

from pathlib import Path

from docrestore.models import Gap, PipelineWarning, RedactionRecord
from docrestore.output.doc_meta_sidecar import (
    DOC_META_FILENAME,
    DocMeta,
    GapSummary,
    RedactionEntry,
    WarningEntry,
    build_doc_meta,
    from_dict,
    load_doc_meta,
    to_dict,
    write_doc_meta,
)


def _sample_meta() -> DocMeta:
    """构造含三类条目的样本 meta。"""
    return build_doc_meta(
        gaps=[
            Gap(
                after_image="a.jpg", context_before="x",
                context_after="y", filled=True,
            ),
            Gap(
                after_image="b.jpg", context_before="",
                context_after="", filled=False,
            ),
        ],
        redaction_records=[
            RedactionRecord(
                kind="person_name", method="regex",
                placeholder="化名A", count=3,
            ),
        ],
        warnings=[PipelineWarning(code="SEGMENT_TRUNCATED", params={"n": 2})],
    )


def test_build_drops_gap_context() -> None:
    """build 只保留 gap 的 after_image + filled，丢弃上下文（PII lean）。"""
    meta = _sample_meta()
    assert meta.gaps == [
        GapSummary(after_image="a.jpg", filled=True),
        GapSummary(after_image="b.jpg", filled=False),
    ]


def test_build_maps_redaction_and_warnings() -> None:
    """脱敏摘要与警告字段忠实映射。"""
    meta = _sample_meta()
    assert meta.redaction_summary == [
        RedactionEntry(
            kind="person_name", method="regex", placeholder="化名A", count=3,
        ),
    ]
    assert meta.warnings == [WarningEntry(code="SEGMENT_TRUNCATED", params={"n": 2})]


def test_roundtrip_preserves_all_fields() -> None:
    """to_dict → from_dict 往返保真。"""
    meta = _sample_meta()
    restored = from_dict(to_dict(meta))
    assert restored == meta


def test_from_dict_version_mismatch_is_none() -> None:
    """版本不符 → None（当无数据）。"""
    payload = to_dict(_sample_meta())
    payload["version"] = 999
    assert from_dict(payload) is None


def test_from_dict_non_dict_is_none() -> None:
    """顶层非 dict → None。"""
    assert from_dict([1, 2, 3]) is None
    assert from_dict("nope") is None


def test_from_dict_skips_bad_entries() -> None:
    """坏条目逐个跳过、不整份失败：只保留合法项。"""
    payload: dict[str, object] = {
        "version": 1,
        "gaps": [
            {"after_image": "ok.jpg", "filled": True},
            {"after_image": 123, "filled": True},  # after_image 非 str
            {"filled": False},  # 缺 after_image
            "not-a-dict",
        ],
        "redaction_summary": [
            {"kind": "email", "method": "regex", "placeholder": "E", "count": 1},
            # count 为 bool → 非法（次数语义），被跳过
            {"kind": "email", "method": "regex", "placeholder": "E", "count": True},
        ],
        "warnings": [
            {"code": "OK_CODE", "params": {"k": "v", "bad": [1]}},  # bad 值被丢
            {"params": {}},  # 缺 code
        ],
    }
    meta = from_dict(payload)
    assert meta is not None
    assert meta.gaps == [GapSummary(after_image="ok.jpg", filled=True)]
    assert meta.redaction_summary == [
        RedactionEntry(kind="email", method="regex", placeholder="E", count=1),
    ]
    assert meta.warnings == [WarningEntry(code="OK_CODE", params={"k": "v"})]


def test_missing_gaps_key_defaults_empty() -> None:
    """缺 gaps / redaction / warnings 键 → 空列表，不报错。"""
    meta = from_dict({"version": 1})
    assert meta is not None
    assert meta.gaps == []
    assert meta.redaction_summary == []
    assert meta.warnings == []


def test_write_and_load_roundtrip(tmp_path: Path) -> None:
    """落盘后按目录读回一致。"""
    meta = _sample_meta()
    path = write_doc_meta(tmp_path, meta)
    assert path == tmp_path / DOC_META_FILENAME
    assert path.is_file()
    assert load_doc_meta(tmp_path) == meta


def test_load_missing_file_is_none(tmp_path: Path) -> None:
    """目录无 sidecar → load 返回 None。"""
    assert load_doc_meta(tmp_path) is None
