# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""OCR 内容与 identity 几何验收快照回归。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.verify_ocr_acceptance import (
    GeometryAcceptanceSnapshot,
    GeometryPageSpec,
    GeometrySnapshotSpec,
    TextAcceptanceSnapshot,
    TextPageSpec,
    TextResourceGate,
    TextSnapshotSpec,
    build_geometry_snapshot,
    build_text_snapshot,
    load_and_verify_snapshot,
    verify_geometry_snapshot,
    verify_text_snapshot,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = PROJECT_ROOT / "tests" / "ocr" / "fixtures"


def _geometry_snapshot_spec(
    tmp_path: Path,
) -> tuple[GeometrySnapshotSpec, Path]:
    """构造一页绑定正确的 v6 几何验收输入。"""
    input_path = tmp_path / "input.png"
    before_markdown = tmp_path / "before.md"
    after_markdown = tmp_path / "after.md"
    before_manifest = tmp_path / "before_coordinates.json"
    after_manifest = tmp_path / "after_coordinates.json"
    before_coordinate_png = tmp_path / "before_coordinate.png"

    input_path.write_bytes(b"test image bytes")
    before_markdown.write_text("same OCR result", encoding="utf-8")
    after_markdown.write_text("same OCR result", encoding="utf-8")
    before_coordinate_png.write_bytes(b"old coordinate png")
    coordinates = [{"label": "text", "bbox": [1, 2, 10, 20]}]
    before_manifest.write_text(
        json.dumps(
            {
                "schema_version": 5,
                "coordinate_space": "derived",
                "image_size": [32, 24],
                "coordinates": coordinates,
            },
        ),
        encoding="utf-8",
    )
    after_manifest.write_text(
        json.dumps(
            {
                "schema_version": 6,
                "coordinate_space": "input",
                "image_size": [32, 24],
                "input_sha256": hashlib.sha256(
                    input_path.read_bytes(),
                ).hexdigest(),
                "result_sha256": hashlib.sha256(
                    after_markdown.read_bytes(),
                ).hexdigest(),
                "coordinates": coordinates,
            },
        ),
        encoding="utf-8",
    )
    return (
        GeometrySnapshotSpec(
            schema_version=1,
            runtime_versions={"paddleocr": "test"},
            pages=[
                GeometryPageSpec(
                    page_id="page-01",
                    input_path=input_path,
                    before_markdown=before_markdown,
                    after_markdown=after_markdown,
                    before_manifest=before_manifest,
                    after_manifest=after_manifest,
                    before_coordinate_png=before_coordinate_png,
                    before_elapsed_seconds=1,
                    after_elapsed_seconds=1,
                ),
            ],
        ),
        after_manifest,
    )


def _promote_before_manifest_to_v6(spec: GeometrySnapshotSpec) -> Path:
    """把优化前清单改为绑定独立 before Markdown 的 v6 清单。"""
    page = spec.pages[0]
    page.before_markdown.write_text("before OCR result", encoding="utf-8")
    manifest_path = page.before_manifest
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(
        {
            "schema_version": 6,
            "coordinate_space": "input",
            "input_sha256": hashlib.sha256(
                page.input_path.read_bytes(),
            ).hexdigest(),
            "result_sha256": hashlib.sha256(
                page.before_markdown.read_bytes(),
            ).hexdigest(),
        },
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


def test_repository_content_snapshot_passes_artifact_derived_gates() -> None:
    """十页真实产物指纹必须继续满足召回、幻觉、好页和资源门禁。"""
    result = load_and_verify_snapshot(
        FIXTURE_ROOT / "issue_40_content_acceptance.json",
    )

    assert result.passed is True
    assert result.failures == []
    assert result.metrics["page_count"] == 10
    assert result.metrics["aggregate_character_ratio"] == 0.967749
    assert result.metrics["worst_trigram_precision"] == 0.910019
    assert result.metrics["worst_trigram_recall"] == 0.861282


def test_repository_geometry_snapshot_passes_exact_non_regression() -> None:
    """五页正文/bbox 摘要必须相同，identity 重复 PNG 必须归零。"""
    result = load_and_verify_snapshot(
        FIXTURE_ROOT / "issue_41_geometry_acceptance.json",
    )

    assert result.passed is True
    assert result.failures == []
    assert result.metrics["page_count"] == 5
    assert result.metrics["bbox_count"] == 40
    assert result.metrics["before_duplicate_png_count"] == 10
    assert result.metrics["after_duplicate_png_count"] == 0
    assert result.metrics["saved_bytes"] == 74_672_096


def test_content_snapshot_is_derived_from_artifacts_and_rejects_loss(
    tmp_path: Path,
) -> None:
    """正文只从两侧产物派生；删除半页并补噪声必须触发门禁。"""
    reference = "\n".join(
        f"section-{index:02d}: token-{index:02d}"
        for index in range(20)
    )
    candidate = reference[: len(reference) // 2] + ("x" * 120)
    reference_path = tmp_path / "reference.md"
    candidate_path = tmp_path / "candidate.md"
    reference_path.write_text(reference, encoding="utf-8")
    candidate_path.write_text(candidate, encoding="utf-8")
    snapshot = build_text_snapshot(
        TextSnapshotSpec(
            schema_version=1,
            reference_kind="test reference",
            pages=[
                TextPageSpec(
                    page_id="page-01",
                    role="good_page",
                    reference_markdown=reference_path,
                    candidate_markdown=candidate_path,
                ),
            ],
            resources=TextResourceGate(
                peak_rss_mib=1024,
                maximum_peak_rss_mib=8192,
                baseline_elapsed_seconds=2,
                candidate_elapsed_seconds=2,
                maximum_elapsed_ratio=1,
            ),
        ),
    )

    result = verify_text_snapshot(snapshot)

    assert result.passed is False
    assert len(result.failures) == 2
    assert result.pages[0].trigram_precision < 0.90
    assert result.pages[0].trigram_recall < 0.85


def test_content_snapshot_rejects_resource_regression() -> None:
    """内容通过也不能掩盖 RSS 或受控耗时越线。"""
    snapshot = TextAcceptanceSnapshot.model_validate_json(
        (FIXTURE_ROOT / "issue_40_content_acceptance.json").read_text(
            encoding="utf-8",
        ),
    )
    resources = snapshot.resources.model_copy(
        update={
            "peak_rss_mib": snapshot.resources.maximum_peak_rss_mib + 1,
            "candidate_elapsed_seconds": (
                snapshot.resources.baseline_elapsed_seconds
                * (snapshot.resources.maximum_elapsed_ratio + 0.01)
            ),
        },
    )
    changed = snapshot.model_copy(update={"resources": resources})

    result = verify_text_snapshot(changed)

    assert result.passed is False
    assert len(result.failures) == 2


def test_geometry_snapshot_rejects_content_geometry_and_storage_drift() -> None:
    """任一正文、坐标、bbox 或重复图片回归都必须失败。"""
    snapshot = GeometryAcceptanceSnapshot.model_validate_json(
        (FIXTURE_ROOT / "issue_41_geometry_acceptance.json").read_text(
            encoding="utf-8",
        ),
    )
    first = snapshot.pages[0]
    changed_page = first.model_copy(
        update={
            "after_result_sha256": "0" * 64,
            "after_geometry_sha256": "1" * 64,
            "after_bbox_count": first.after_bbox_count + 1,
            "after_duplicate_png_count": 1,
            "after_duplicate_png_bytes": 128,
        },
    )
    changed = snapshot.model_copy(
        update={"pages": [changed_page, *snapshot.pages[1:]]},
    )

    result = verify_geometry_snapshot(changed)

    assert result.passed is False
    assert len(result.failures) == 5


def test_geometry_snapshot_accepts_matching_v6_manifest_bindings(
    tmp_path: Path,
) -> None:
    """v6 清单绑定当前输入和正文时才能生成几何快照。"""
    spec, _manifest_path = _geometry_snapshot_spec(tmp_path)

    snapshot = build_geometry_snapshot(spec)

    assert snapshot.pages[0].input_sha256 == hashlib.sha256(
        spec.pages[0].input_path.read_bytes(),
    ).hexdigest()
    assert snapshot.pages[0].after_result_sha256 == hashlib.sha256(
        spec.pages[0].after_markdown.read_bytes(),
    ).hexdigest()


@pytest.mark.parametrize("binding_field", ["input_sha256", "result_sha256"])
def test_geometry_snapshot_rejects_mismatched_v6_manifest_bindings(
    tmp_path: Path,
    binding_field: str,
) -> None:
    """串页的 v6 输入或正文绑定不能生成表面合法的非回归快照。"""
    spec, manifest_path = _geometry_snapshot_spec(tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[binding_field] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(
        ValueError,
        match=rf"page-01: 优化后 schema v6 清单 {binding_field}",
    ):
        build_geometry_snapshot(spec)


@pytest.mark.parametrize("binding_field", ["input_sha256", "result_sha256"])
def test_geometry_snapshot_rejects_missing_v6_manifest_bindings(
    tmp_path: Path,
    binding_field: str,
) -> None:
    """v6 清单缺任一必需绑定字段时必须 fail-closed。"""
    spec, manifest_path = _geometry_snapshot_spec(tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.pop(binding_field)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(
        ValueError,
        match=rf"page-01: 优化后 schema v6 清单 {binding_field}",
    ):
        build_geometry_snapshot(spec)


def test_geometry_snapshot_accepts_v6_before_manifest_bound_to_before_result(
    tmp_path: Path,
) -> None:
    """优化前 v6 清单必须使用当前输入和独立 before Markdown。"""
    spec, _after_manifest = _geometry_snapshot_spec(tmp_path)
    _promote_before_manifest_to_v6(spec)

    snapshot = build_geometry_snapshot(spec)

    assert snapshot.pages[0].before_result_sha256 == hashlib.sha256(
        spec.pages[0].before_markdown.read_bytes(),
    ).hexdigest()
    assert (
        snapshot.pages[0].before_result_sha256
        != snapshot.pages[0].after_result_sha256
    )


@pytest.mark.parametrize("binding_field", ["input_sha256", "result_sha256"])
def test_geometry_snapshot_rejects_mismatched_v6_before_manifest_bindings(
    tmp_path: Path,
    binding_field: str,
) -> None:
    """优化前 v6 清单不能串用其他输入或正文摘要。"""
    spec, _after_manifest = _geometry_snapshot_spec(tmp_path)
    manifest_path = _promote_before_manifest_to_v6(spec)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[binding_field] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(
        ValueError,
        match=rf"page-01: 优化前 schema v6 清单 {binding_field}",
    ):
        build_geometry_snapshot(spec)


def test_page_thresholds_are_recomputed_from_fingerprints() -> None:
    """快照不能靠预写 passed 字段绕过重新计算。"""
    snapshot = TextAcceptanceSnapshot.model_validate_json(
        (FIXTURE_ROOT / "issue_40_content_acceptance.json").read_text(
            encoding="utf-8",
        ),
    )
    first = snapshot.pages[0]
    changed_page = first.model_copy(
        update={"minimum_trigram_precision": 1.0},
    )
    changed = snapshot.model_copy(
        update={"pages": [changed_page, *snapshot.pages[1:]]},
    )

    result = verify_text_snapshot(changed)

    assert result.passed is False
