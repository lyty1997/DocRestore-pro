#!/usr/bin/env python3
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

"""从 OCR 产物派生并复验内容/几何验收快照。

内容快照只保存产物摘要、归一化字符数和不可读的三字符片段摘要。测试由
参考产物与候选产物的片段多重集合重新计算 precision/recall/F1，不在代码
或 fixture 中写死正文关键字。

几何快照保存输入、正文和 ``label+bbox`` 规范 JSON 的摘要，并记录优化前后
重复图片计数/字节数。CLI 可从真实产物重新生成快照，也可在 CI 中离线复验。
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_HTML_IMAGE_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_TRIGRAM_DIGEST_RE = re.compile(r"[0-9a-f]{32}")
_TRIGRAM_PERSON = b"docrestore-ocr"

UnitRatio = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveSeconds = Annotated[float, Field(gt=0.0)]


class TextFingerprint(BaseModel):
    """单个 Markdown 产物的不可读内容指纹。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_sha256: str
    normalized_character_count: int = Field(ge=3)
    trigram_counts: dict[str, int]

    @field_validator("source_sha256")
    @classmethod
    def validate_source_sha256(cls, value: str) -> str:
        """产物摘要必须是规范的小写 SHA-256。"""
        if _SHA256_RE.fullmatch(value) is None:
            raise ValueError("source_sha256 必须是 64 位小写十六进制")
        return value

    @field_validator("trigram_counts")
    @classmethod
    def validate_trigram_counts(
        cls,
        value: dict[str, int],
    ) -> dict[str, int]:
        """片段摘要必须非空、规范且计数为正。"""
        if not value:
            raise ValueError("trigram_counts 不能为空")
        for digest, count in value.items():
            if _TRIGRAM_DIGEST_RE.fullmatch(digest) is None:
                raise ValueError("三字符片段摘要格式非法")
            if count <= 0:
                raise ValueError("三字符片段计数必须为正")
        expected_total = cls._expected_trigram_total(value)
        if expected_total <= 0:
            raise ValueError("三字符片段总数必须为正")
        return value

    @staticmethod
    def _expected_trigram_total(value: dict[str, int]) -> int:
        return sum(value.values())

    @model_validator(mode="after")
    def validate_trigram_total(self) -> TextFingerprint:
        """长度为 N 的正文必须派生 N-2 个三字符片段。"""
        expected = self.normalized_character_count - 2
        actual = sum(self.trigram_counts.values())
        if actual != expected:
            raise ValueError(
                f"三字符片段总数与正文长度不一致: {actual} != {expected}",
            )
        return self


class TextPageSnapshot(BaseModel):
    """一页参考/候选内容及其验收阈值。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_id: str = Field(min_length=1)
    role: Literal["regular", "good_page"] = "regular"
    reference: TextFingerprint
    candidate: TextFingerprint
    minimum_character_ratio: UnitRatio = 0.85
    minimum_trigram_precision: UnitRatio = 0.90
    minimum_trigram_recall: UnitRatio = 0.85


class TextResourceGate(BaseModel):
    """硬件成本与受控耗时门禁。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    peak_rss_mib: float = Field(gt=0.0)
    maximum_peak_rss_mib: float = Field(gt=0.0)
    baseline_elapsed_seconds: PositiveSeconds
    candidate_elapsed_seconds: PositiveSeconds
    maximum_elapsed_ratio: float = Field(ge=1.0)


class TextAcceptanceSnapshot(BaseModel):
    """内容级验收快照。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    kind: Literal["text_content"]
    reference_kind: str = Field(min_length=1)
    minimum_aggregate_character_ratio: UnitRatio = 0.85
    pages: list[TextPageSnapshot] = Field(min_length=1)
    resources: TextResourceGate

    @model_validator(mode="after")
    def validate_page_ids(self) -> TextAcceptanceSnapshot:
        """页标识必须唯一，且至少有一页承担好页回归门禁。"""
        page_ids = [page.page_id for page in self.pages]
        if len(page_ids) != len(set(page_ids)):
            raise ValueError("page_id 不能重复")
        if not any(page.role == "good_page" for page in self.pages):
            raise ValueError("至少需要一页 good_page 回归样本")
        return self


class TextPageSpec(BaseModel):
    """从原始 Markdown 生成一页内容快照的输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_id: str = Field(min_length=1)
    role: Literal["regular", "good_page"] = "regular"
    reference_markdown: Path
    candidate_markdown: Path
    minimum_character_ratio: UnitRatio = 0.85
    minimum_trigram_precision: UnitRatio = 0.90
    minimum_trigram_recall: UnitRatio = 0.85


class TextSnapshotSpec(BaseModel):
    """内容快照生成规格。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    reference_kind: str = Field(min_length=1)
    minimum_aggregate_character_ratio: UnitRatio = 0.85
    pages: list[TextPageSpec] = Field(min_length=1)
    resources: TextResourceGate


class GeometryCoordinate(BaseModel):
    """用于几何摘要的最小坐标条目。"""

    model_config = ConfigDict(extra="ignore", frozen=True)

    label: str
    bbox: tuple[int, int, int, int]


class GeometryManifest(BaseModel):
    """兼容旧清单和 schema v6 的只读投影。"""

    model_config = ConfigDict(extra="ignore", frozen=True)

    schema_version: int | None = None
    coordinate_space: str | None = None
    image_size: tuple[int, int]
    input_sha256: str | None = None
    result_sha256: str | None = None
    coordinates: list[GeometryCoordinate]

    @field_validator("input_sha256", "result_sha256")
    @classmethod
    def validate_binding_sha256(cls, value: str | None) -> str | None:
        """存在的清单绑定摘要必须是规范 SHA-256。"""
        if value is not None and _SHA256_RE.fullmatch(value) is None:
            raise ValueError("清单绑定摘要必须是 64 位小写十六进制")
        return value


class GeometryPageSnapshot(BaseModel):
    """同一页优化前后的正文、几何和存储证据。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_id: str = Field(min_length=1)
    input_sha256: str
    image_size: tuple[int, int]
    before_result_sha256: str
    after_result_sha256: str
    before_geometry_sha256: str
    after_geometry_sha256: str
    before_bbox_count: int = Field(ge=0)
    after_bbox_count: int = Field(ge=0)
    after_schema_version: Literal[6]
    after_coordinate_space: Literal["input"]
    before_duplicate_png_count: int = Field(ge=1)
    after_duplicate_png_count: int = Field(ge=0)
    before_duplicate_png_bytes: int = Field(ge=1)
    after_duplicate_png_bytes: int = Field(ge=0)
    before_elapsed_seconds: PositiveSeconds
    after_elapsed_seconds: PositiveSeconds

    @field_validator(
        "input_sha256",
        "before_result_sha256",
        "after_result_sha256",
        "before_geometry_sha256",
        "after_geometry_sha256",
    )
    @classmethod
    def validate_sha256(cls, value: str) -> str:
        """所有摘要必须使用规范 SHA-256。"""
        if _SHA256_RE.fullmatch(value) is None:
            raise ValueError("摘要必须是 64 位小写十六进制")
        return value


class GeometryAcceptanceSnapshot(BaseModel):
    """identity 几何零复制验收快照。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    kind: Literal["identity_geometry"]
    runtime_versions: dict[str, str]
    input_total_bytes: int = Field(gt=0)
    pages: list[GeometryPageSnapshot] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_page_ids(self) -> GeometryAcceptanceSnapshot:
        """页标识必须唯一。"""
        page_ids = [page.page_id for page in self.pages]
        if len(page_ids) != len(set(page_ids)):
            raise ValueError("page_id 不能重复")
        return self


class GeometryPageSpec(BaseModel):
    """从真实产物生成一页几何快照的输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_id: str = Field(min_length=1)
    input_path: Path
    before_markdown: Path
    after_markdown: Path
    before_manifest: Path
    after_manifest: Path
    before_coordinate_png: Path
    before_pipeline_copy_count: int = Field(default=1, ge=0)
    after_pipeline_copy_count: int = Field(default=0, ge=0)
    before_elapsed_seconds: PositiveSeconds
    after_elapsed_seconds: PositiveSeconds


class GeometrySnapshotSpec(BaseModel):
    """几何快照生成规格。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    runtime_versions: dict[str, str]
    pages: list[GeometryPageSpec] = Field(min_length=1)


class TextPageResult(BaseModel):
    """一页内容验收结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_id: str
    character_ratio: float
    trigram_precision: float
    trigram_recall: float
    trigram_f1: float
    passed: bool


class AcceptanceResult(BaseModel):
    """统一验收结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["text_content", "identity_geometry"]
    passed: bool
    failures: list[str]
    metrics: dict[str, int | float | str]
    pages: list[TextPageResult] = Field(default_factory=list)


def normalize_markdown(text: str) -> str:
    """移除结构标记和空白，保留正文标点、代码符号与顺序。"""
    text = _MD_IMAGE_RE.sub("", text)
    text = _HTML_IMAGE_RE.sub("", text)
    text = _HTML_TAG_RE.sub("", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    text = unicodedata.normalize("NFKC", text).lower()
    return "".join(char for char in text if not char.isspace())


def _trigram_digest(value: str) -> str:
    """把三字符片段转为不可读、稳定的 128-bit 摘要。"""
    return hashlib.blake2b(
        value.encode("utf-8"),
        digest_size=16,
        person=_TRIGRAM_PERSON,
    ).hexdigest()


def fingerprint_markdown(path: Path) -> TextFingerprint:
    """读取 Markdown 并生成内容指纹。"""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Markdown 产物不存在或不是普通文件: {path}")
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    normalized = normalize_markdown(text)
    if len(normalized) < 3:
        raise ValueError(f"Markdown 归一化后不足三个字符: {path}")
    trigrams = Counter(
        _trigram_digest(normalized[index:index + 3])
        for index in range(len(normalized) - 2)
    )
    return TextFingerprint(
        source_sha256=hashlib.sha256(raw).hexdigest(),
        normalized_character_count=len(normalized),
        trigram_counts=dict(sorted(trigrams.items())),
    )


def score_text_page(page: TextPageSnapshot) -> TextPageResult:
    """由两侧指纹重新计算一页内容指标。"""
    reference = Counter(page.reference.trigram_counts)
    candidate = Counter(page.candidate.trigram_counts)
    matched = sum((reference & candidate).values())
    reference_total = sum(reference.values())
    candidate_total = sum(candidate.values())
    precision = matched / candidate_total
    recall = matched / reference_total
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    character_ratio = (
        page.candidate.normalized_character_count
        / page.reference.normalized_character_count
    )
    passed = (
        character_ratio >= page.minimum_character_ratio
        and precision >= page.minimum_trigram_precision
        and recall >= page.minimum_trigram_recall
    )
    return TextPageResult(
        page_id=page.page_id,
        character_ratio=round(character_ratio, 6),
        trigram_precision=round(precision, 6),
        trigram_recall=round(recall, 6),
        trigram_f1=round(f1, 6),
        passed=passed,
    )


def verify_text_snapshot(snapshot: TextAcceptanceSnapshot) -> AcceptanceResult:
    """复验内容快照的逐页、聚合与资源门禁。"""
    failures: list[str] = []
    page_results = [score_text_page(page) for page in snapshot.pages]
    page_by_id = {page.page_id: page for page in snapshot.pages}
    for result in page_results:
        if result.passed:
            continue
        page = page_by_id[result.page_id]
        failures.append(
            f"{result.page_id}: character={result.character_ratio:.4f}"
            f"/{page.minimum_character_ratio:.4f}, "
            f"precision={result.trigram_precision:.4f}"
            f"/{page.minimum_trigram_precision:.4f}, "
            f"recall={result.trigram_recall:.4f}"
            f"/{page.minimum_trigram_recall:.4f}",
        )

    reference_chars = sum(
        page.reference.normalized_character_count
        for page in snapshot.pages
    )
    candidate_chars = sum(
        page.candidate.normalized_character_count
        for page in snapshot.pages
    )
    aggregate_ratio = candidate_chars / reference_chars
    if aggregate_ratio < snapshot.minimum_aggregate_character_ratio:
        failures.append(
            "aggregate character ratio "
            f"{aggregate_ratio:.4f} < "
            f"{snapshot.minimum_aggregate_character_ratio:.4f}",
        )

    resources = snapshot.resources
    elapsed_ratio = (
        resources.candidate_elapsed_seconds
        / resources.baseline_elapsed_seconds
    )
    if resources.peak_rss_mib > resources.maximum_peak_rss_mib:
        failures.append(
            f"peak RSS {resources.peak_rss_mib:.1f} MiB > "
            f"{resources.maximum_peak_rss_mib:.1f} MiB",
        )
    if elapsed_ratio > resources.maximum_elapsed_ratio:
        failures.append(
            f"elapsed ratio {elapsed_ratio:.4f} > "
            f"{resources.maximum_elapsed_ratio:.4f}",
        )

    return AcceptanceResult(
        kind="text_content",
        passed=not failures,
        failures=failures,
        metrics={
            "page_count": len(snapshot.pages),
            "reference_characters": reference_chars,
            "candidate_characters": candidate_chars,
            "aggregate_character_ratio": round(aggregate_ratio, 6),
            "worst_trigram_precision": min(
                result.trigram_precision for result in page_results
            ),
            "worst_trigram_recall": min(
                result.trigram_recall for result in page_results
            ),
            "worst_trigram_f1": min(
                result.trigram_f1 for result in page_results
            ),
            "peak_rss_mib": resources.peak_rss_mib,
            "elapsed_ratio": round(elapsed_ratio, 6),
        },
        pages=page_results,
    )


def _sha256_file(path: Path) -> str:
    """计算普通文件 SHA-256。"""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"文件不存在或不是普通文件: {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _load_geometry_manifest(path: Path) -> GeometryManifest:
    """读取并校验几何清单的最小投影。"""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"几何清单不存在或不是普通文件: {path}")
    return GeometryManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _geometry_sha256(manifest: GeometryManifest) -> str:
    """只对 label+bbox 规范 JSON 取摘要，排除正文变化干扰。"""
    payload = [
        {"label": coordinate.label, "bbox": list(coordinate.bbox)}
        for coordinate in manifest.coordinates
    ]
    canonical = json.dumps(
        payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_v6_geometry_bindings(
    manifest: GeometryManifest,
    *,
    page_id: str,
    stage: str,
    input_sha256: str,
    result_sha256: str,
) -> None:
    """校验 schema v6 清单确实绑定本页输入与对应正文。"""
    if manifest.schema_version != 6:
        return
    if manifest.input_sha256 != input_sha256:
        raise ValueError(
            f"{page_id}: {stage} schema v6 清单 input_sha256 "
            "与实际输入不一致",
        )
    if manifest.result_sha256 != result_sha256:
        raise ValueError(
            f"{page_id}: {stage} schema v6 清单 result_sha256 "
            "与实际 Markdown 不一致",
        )


def build_text_snapshot(spec: TextSnapshotSpec) -> TextAcceptanceSnapshot:
    """从真实 Markdown 对生成脱敏内容快照。"""
    pages = [
        TextPageSnapshot(
            page_id=page.page_id,
            role=page.role,
            reference=fingerprint_markdown(page.reference_markdown),
            candidate=fingerprint_markdown(page.candidate_markdown),
            minimum_character_ratio=page.minimum_character_ratio,
            minimum_trigram_precision=page.minimum_trigram_precision,
            minimum_trigram_recall=page.minimum_trigram_recall,
        )
        for page in spec.pages
    ]
    return TextAcceptanceSnapshot(
        schema_version=1,
        kind="text_content",
        reference_kind=spec.reference_kind,
        minimum_aggregate_character_ratio=(
            spec.minimum_aggregate_character_ratio
        ),
        pages=pages,
        resources=spec.resources,
    )


def build_geometry_snapshot(
    spec: GeometrySnapshotSpec,
) -> GeometryAcceptanceSnapshot:
    """从同页优化前后产物生成几何快照。"""
    pages: list[GeometryPageSnapshot] = []
    input_total_bytes = 0
    for page in spec.pages:
        before_manifest = _load_geometry_manifest(page.before_manifest)
        after_manifest = _load_geometry_manifest(page.after_manifest)
        if (
            after_manifest.schema_version != 6
            or after_manifest.coordinate_space != "input"
        ):
            raise ValueError(
                f"{page.page_id}: 优化后清单不是 schema v6 input",
            )
        if page.input_path.is_symlink() or not page.input_path.is_file():
            raise ValueError(f"{page.page_id}: 输入不存在或不是普通文件")
        if page.before_coordinate_png.is_symlink() or (
            not page.before_coordinate_png.is_file()
        ):
            raise ValueError(f"{page.page_id}: 优化前坐标 PNG 无效")

        input_sha256 = _sha256_file(page.input_path)
        before_result_sha256 = _sha256_file(page.before_markdown)
        after_result_sha256 = _sha256_file(page.after_markdown)
        _validate_v6_geometry_bindings(
            before_manifest,
            page_id=page.page_id,
            stage="优化前",
            input_sha256=input_sha256,
            result_sha256=before_result_sha256,
        )
        _validate_v6_geometry_bindings(
            after_manifest,
            page_id=page.page_id,
            stage="优化后",
            input_sha256=input_sha256,
            result_sha256=after_result_sha256,
        )

        input_total_bytes += page.input_path.stat().st_size
        before_png_bytes = page.before_coordinate_png.stat().st_size
        after_worker_png = page.after_manifest.parent / "coordinate_image.png"
        after_worker_count = int(after_worker_png.is_file())
        after_worker_bytes = (
            after_worker_png.stat().st_size if after_worker_count else 0
        )
        before_duplicate_count = 1 + page.before_pipeline_copy_count
        after_duplicate_count = (
            after_worker_count + page.after_pipeline_copy_count
        )
        pages.append(
            GeometryPageSnapshot(
                page_id=page.page_id,
                input_sha256=input_sha256,
                image_size=after_manifest.image_size,
                before_result_sha256=before_result_sha256,
                after_result_sha256=after_result_sha256,
                before_geometry_sha256=_geometry_sha256(before_manifest),
                after_geometry_sha256=_geometry_sha256(after_manifest),
                before_bbox_count=len(before_manifest.coordinates),
                after_bbox_count=len(after_manifest.coordinates),
                after_schema_version=6,
                after_coordinate_space="input",
                before_duplicate_png_count=before_duplicate_count,
                after_duplicate_png_count=after_duplicate_count,
                before_duplicate_png_bytes=(
                    before_png_bytes * before_duplicate_count
                ),
                after_duplicate_png_bytes=(
                    after_worker_bytes
                    + (
                        after_worker_bytes
                        * page.after_pipeline_copy_count
                    )
                ),
                before_elapsed_seconds=page.before_elapsed_seconds,
                after_elapsed_seconds=page.after_elapsed_seconds,
            ),
        )
    return GeometryAcceptanceSnapshot(
        schema_version=1,
        kind="identity_geometry",
        runtime_versions=spec.runtime_versions,
        input_total_bytes=input_total_bytes,
        pages=pages,
    )


def verify_geometry_snapshot(
    snapshot: GeometryAcceptanceSnapshot,
) -> AcceptanceResult:
    """复验逐页正文/几何等价与 identity 零复制。"""
    failures: list[str] = []
    for page in snapshot.pages:
        if page.before_result_sha256 != page.after_result_sha256:
            failures.append(f"{page.page_id}: OCR 正文摘要变化")
        if page.before_geometry_sha256 != page.after_geometry_sha256:
            failures.append(f"{page.page_id}: bbox 坐标摘要变化")
        if page.before_bbox_count != page.after_bbox_count:
            failures.append(f"{page.page_id}: bbox 数量变化")
        if page.after_duplicate_png_count != 0:
            failures.append(f"{page.page_id}: 优化后仍存在重复 PNG")
        if page.after_duplicate_png_bytes != 0:
            failures.append(f"{page.page_id}: 优化后仍占用重复 PNG 字节")

    before_png_count = sum(
        page.before_duplicate_png_count for page in snapshot.pages
    )
    after_png_count = sum(
        page.after_duplicate_png_count for page in snapshot.pages
    )
    before_png_bytes = sum(
        page.before_duplicate_png_bytes for page in snapshot.pages
    )
    after_png_bytes = sum(
        page.after_duplicate_png_bytes for page in snapshot.pages
    )
    return AcceptanceResult(
        kind="identity_geometry",
        passed=not failures,
        failures=failures,
        metrics={
            "page_count": len(snapshot.pages),
            "bbox_count": sum(
                page.after_bbox_count for page in snapshot.pages
            ),
            "input_total_bytes": snapshot.input_total_bytes,
            "before_duplicate_png_count": before_png_count,
            "after_duplicate_png_count": after_png_count,
            "before_duplicate_png_bytes": before_png_bytes,
            "after_duplicate_png_bytes": after_png_bytes,
            "saved_bytes": before_png_bytes - after_png_bytes,
            "before_elapsed_seconds": round(
                sum(page.before_elapsed_seconds for page in snapshot.pages),
                3,
            ),
            "after_elapsed_seconds": round(
                sum(page.after_elapsed_seconds for page in snapshot.pages),
                3,
            ),
        },
    )


def load_and_verify_snapshot(path: Path) -> AcceptanceResult:
    """按 kind 解析并复验快照。"""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"验收快照不存在或不是普通文件: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("验收快照顶层必须是对象")
    kind = raw.get("kind")
    if kind == "text_content":
        text_snapshot = TextAcceptanceSnapshot.model_validate(raw)
        return verify_text_snapshot(text_snapshot)
    if kind == "identity_geometry":
        geometry_snapshot = GeometryAcceptanceSnapshot.model_validate(raw)
        return verify_geometry_snapshot(geometry_snapshot)
    raise ValueError(f"未知验收快照类型: {kind}")


def _write_model(path: Path, model: BaseModel) -> None:
    """原子写入 Pydantic 模型 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        model.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("snapshot", type=Path)

    text_parser = subparsers.add_parser("create-text")
    text_parser.add_argument("spec", type=Path)
    text_parser.add_argument("output", type=Path)

    geometry_parser = subparsers.add_parser("create-geometry")
    geometry_parser.add_argument("spec", type=Path)
    geometry_parser.add_argument("output", type=Path)
    return parser.parse_args()


def main() -> int:
    """执行快照生成或复验。"""
    args = _parse_args()
    command = str(args.command)
    if command == "verify":
        result = load_and_verify_snapshot(Path(args.snapshot))
        print(result.model_dump_json(indent=2))
        return 0 if result.passed else 1

    spec_path = Path(args.spec)
    if spec_path.is_symlink() or not spec_path.is_file():
        raise ValueError(f"生成规格不存在或不是普通文件: {spec_path}")
    spec_text = spec_path.read_text(encoding="utf-8")
    output_path = Path(args.output)
    if command == "create-text":
        text_spec = TextSnapshotSpec.model_validate_json(spec_text)
        text_snapshot = build_text_snapshot(text_spec)
        _write_model(output_path, text_snapshot)
        result = verify_text_snapshot(text_snapshot)
    elif command == "create-geometry":
        geometry_spec = GeometrySnapshotSpec.model_validate_json(spec_text)
        geometry_snapshot = build_geometry_snapshot(geometry_spec)
        _write_model(output_path, geometry_snapshot)
        result = verify_geometry_snapshot(geometry_snapshot)
    else:
        raise ValueError(f"未知命令: {command}")

    print(result.model_dump_json(indent=2))
    return 0 if result.passed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        print(f"验收失败: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
