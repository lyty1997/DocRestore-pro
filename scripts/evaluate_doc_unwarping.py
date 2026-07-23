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

"""离线评估 UVDoc 自动候选择优，不改正常任务与缓存。

脚本必须在 ``ppocr_client`` 环境运行。它复用 production Paddle worker 的
``CPU structure`` 初始化路径，只初始化一次 UVDoc，然后对每张输入依次执行
关闭/开启两次 OCR。候选写入隔离目录，逐行 evidence 交给纯规则选择器判断。

示例::

    /path/to/ppocr_client/bin/python scripts/evaluate_doc_unwarping.py \
        --output output/doc_unwarping_eval/run \
        --images path/to/flat.jpg path/to/curved.jpg
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from docrestore.ocr.doc_unwarping_quality import (  # noqa: E402
    DocUnwarpingDecision,
    select_doc_unwarping_candidate,
)
from docrestore.processing.content_crop import _crop_sync  # noqa: E402
from scripts.paddle_ocr_worker import Worker  # noqa: E402

_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"})
_EVALUATOR_VERSION = "doc-unwarping-selector-v3"


class EvaluationArguments(BaseModel):
    """经过校验的命令行输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    images: list[Path] = Field(min_length=1)
    output_dir: Path
    threads: int = Field(ge=1, le=64)
    content_crop: bool
    candidate_padding_ratio: float = Field(ge=0.0, le=0.20)

    @field_validator("images")
    @classmethod
    def validate_images(cls, images: list[Path]) -> list[Path]:
        """只接受存在的常见位图，保留调用方顺序。"""
        resolved: list[Path] = []
        for image in images:
            candidate = image.expanduser().resolve(strict=False)
            if not candidate.is_file():
                raise ValueError(f"输入图片不存在或不是普通文件: {image}")
            if candidate.suffix.lower() not in _IMAGE_SUFFIXES:
                raise ValueError(f"不支持的图片后缀: {image.suffix}")
            resolved.append(candidate)
        return resolved

    @field_validator("output_dir")
    @classmethod
    def validate_output_dir(cls, output_dir: Path) -> Path:
        """实验目录必须全新，避免覆盖既有 A/B 证据。"""
        candidate = output_dir.expanduser().resolve(strict=False)
        if candidate.exists():
            raise ValueError(f"输出目录已存在，拒绝覆盖: {candidate}")
        return candidate


class CandidateRun(BaseModel):
    """单个 off/on 候选的可审计运行记录。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["baseline", "candidate"]
    use_doc_unwarping: bool
    input_path: Path
    elapsed_seconds: float
    output_dir: Path
    result_markdown: Path
    # 几何审计图：input 空间复用本轮 OCR 输入，derived 空间指向派生图；
    # worker 几何软降级时允许为空，正文与逐行证据仍可用。
    coordinate_image: Path | None
    raw_text_sha256: str
    evidence_file: Path


class PageEvaluation(BaseModel):
    """单页 A/B 结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    index: int
    input_path: Path
    input_sha256: str
    ocr_input_path: Path
    content_crop_applied: bool
    baseline: CandidateRun
    candidate: CandidateRun
    decision: DocUnwarpingDecision


class PageFailure(BaseModel):
    """单页评估失败记录：隔离后继续处理其余页，并透出到汇总与报告。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    index: int
    input_path: Path
    error: str


class EvaluationSummary(BaseModel):
    """整轮实测结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evaluator_version: str
    started_at: datetime
    finished_at: datetime
    runtime_versions: dict[str, str]
    requested_threads: int
    content_crop_enabled: bool
    candidate_padding_ratio: float
    page_count: int
    candidate_selected_count: int
    failed_page_count: int
    peak_rss_mib: float
    pages: list[PageEvaluation]
    failed_pages: list[PageFailure]


def _parse_args() -> EvaluationArguments:
    parser = argparse.ArgumentParser(
        description="离线评估 UVDoc 关闭/开启候选并保守择优",
    )
    parser.add_argument("--images", nargs="+", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument(
        "--content-crop",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="先运行 production 文档正文裁剪（默认开启）",
    )
    parser.add_argument(
        "--candidate-padding-ratio",
        type=float,
        default=0.0,
        help="仅给 UVDoc 候选增加的安全边距比例（默认 0）",
    )
    parsed = parser.parse_args()
    return EvaluationArguments.model_validate({
        "images": parsed.images,
        "output_dir": parsed.output,
        "threads": parsed.threads,
        "content_crop": parsed.content_crop,
        "candidate_padding_ratio": parsed.candidate_padding_ratio,
    })


def _sha256_file(path: Path) -> str:
    """流式计算普通文件 SHA-256（复用 stdlib 分块摘要，不再手写读循环）。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_json(path: Path, payload: object) -> None:
    """原子写 JSON，避免中断留下看似完整的报告。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)


def _response_dict(response: object) -> dict[str, object]:
    """把 worker 外部响应收敛为字符串键字典。"""
    if not isinstance(response, dict):
        raise RuntimeError("Paddle worker 返回值不是对象")
    result: dict[str, object] = {}
    for key, value in response.items():
        if not isinstance(key, str):
            raise RuntimeError("Paddle worker 响应包含非字符串键")
        result[key] = value
    return result


def _runtime_versions(response: dict[str, object]) -> dict[str, str]:
    raw = response.get("runtime_versions")
    if not isinstance(raw, dict):
        raise RuntimeError("Paddle worker 初始化未返回运行时版本")
    versions: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str) or not value:
            raise RuntimeError("Paddle worker 运行时版本格式非法")
        versions[key] = value
    return versions


def _require_worker_success(response: dict[str, object], context: str) -> None:
    if response.get("ok") is True:
        return
    error = str(response.get("error", "未知错误"))
    raise RuntimeError(f"{context}失败: {error}")


def _quality_evidence(response: dict[str, object]) -> dict[str, object]:
    raw = response.get("quality_evidence")
    if not isinstance(raw, dict) or not raw:
        reason = str(response.get("quality_evidence_error", "未说明原因"))
        raise RuntimeError(f"逐行质量证据不可用: {reason}")
    evidence: dict[str, object] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise RuntimeError("逐行质量证据包含非字符串键")
        evidence[key] = value
    return evidence


def _candidate_paths(
    response: dict[str, object],
    *,
    candidate_input: Path | None = None,
) -> tuple[Path, Path, Path | None]:
    """解析候选输出目录、正文与（可选）几何审计图。

    几何图只是审计用可视化，不参与择优决策。v6 协议中：

    - ``coordinate_space=input`` 时，bbox 属于本轮已知 OCR 输入，不信任
      worker 额外返回的图路径；
    - ``coordinate_space=derived`` 时，只接受 OCR 输出目录内的派生图；
    - 空间未知、缺失或对应图缺失时软降级为 ``None``，不猜测坐标空间。

    OCR 输出目录与正文缺失才是真错误，仍然抛出。
    """
    raw_output_dir = response.get("ocr_dir")
    if not isinstance(raw_output_dir, str) or not raw_output_dir:
        raise RuntimeError("worker 未返回 OCR 输出目录")
    output_dir = Path(raw_output_dir).resolve(strict=True)
    result_markdown = (output_dir / "result.mmd").resolve(strict=True)
    if not result_markdown.is_file():
        raise RuntimeError("候选正文不是普通文件")

    coordinate_space = response.get("coordinate_space")
    if coordinate_space == "input":
        if candidate_input is None:
            return output_dir, result_markdown, None
        try:
            input_geometry = candidate_input.resolve(strict=True)
        except (OSError, RuntimeError):
            return output_dir, result_markdown, None
        if not input_geometry.is_file():
            return output_dir, result_markdown, None
        return output_dir, result_markdown, input_geometry

    if coordinate_space != "derived":
        return output_dir, result_markdown, None

    raw_coordinate_image = response.get("coordinate_image_path")
    if not isinstance(raw_coordinate_image, str) or not raw_coordinate_image:
        return output_dir, result_markdown, None
    coordinate_image = Path(raw_coordinate_image).resolve(strict=True)
    if not coordinate_image.is_file():
        raise RuntimeError("候选坐标图不是普通文件")
    if not coordinate_image.is_relative_to(output_dir):
        raise RuntimeError("候选坐标图越出 OCR 输出目录")
    return output_dir, result_markdown, coordinate_image


def _run_candidate(
    worker: Worker,
    image_path: Path,
    output_root: Path,
    *,
    mode: Literal["baseline", "candidate"],
    use_doc_unwarping: bool,
) -> tuple[CandidateRun, dict[str, object]]:
    started = time.perf_counter()
    response = _response_dict(worker.handle_ocr(
        str(image_path),
        str(output_root),
        use_doc_unwarping=use_doc_unwarping,
        include_quality_evidence=True,
    ))
    elapsed = time.perf_counter() - started
    _require_worker_success(response, f"{mode} OCR")
    evidence = _quality_evidence(response)
    output_dir, result_markdown, coordinate_image = _candidate_paths(
        response,
        candidate_input=image_path,
    )
    if coordinate_image is None:
        # 几何软降级留痕：正文与逐行证据仍参与择优，仅缺失审计可视化。
        print(
            f"[degrade] {mode} 几何审计图不可用"
            "（坐标空间未知或派生图未提交），"
            f"仅用正文与逐行证据继续: {image_path.name}",
            file=sys.stderr,
            flush=True,
        )
    raw_text = response.get("raw_text")
    if not isinstance(raw_text, str):
        raise RuntimeError("worker 未返回 OCR 正文")
    evidence_file = output_root.parent / f"{mode}_evidence.json"
    _write_json(evidence_file, evidence)
    return (
        CandidateRun(
            mode=mode,
            use_doc_unwarping=use_doc_unwarping,
            input_path=image_path,
            elapsed_seconds=round(elapsed, 3),
            output_dir=output_dir,
            result_markdown=result_markdown,
            coordinate_image=coordinate_image,
            raw_text_sha256=_sha256_text(raw_text),
            evidence_file=evidence_file,
        ),
        evidence,
    )


def _prepare_ocr_input(
    image_path: Path,
    page_root: Path,
    *,
    content_crop_enabled: bool,
) -> Path:
    """复用 production 文档正文裁剪，返回本轮真实 OCR 输入。"""
    if not content_crop_enabled:
        return image_path
    # 当前脚本本身是同步 CLI，直接调用 production 异步包装器内部的同步核心。
    # 若逐页使用 asyncio.run(crop_page(...))，临时事件循环关闭默认 executor
    # 时会等待 OpenCV 工作线程，污染 OCR 耗时甚至在部分运行时无法退出。
    prepared = _crop_sync(
        image_path,
        page_root / "preprocess",
        save_debug=True,
        debug_dir=".content_crop",
    ).resolve(strict=True)
    if not prepared.is_file():
        raise RuntimeError("content_crop 返回值不是普通文件")
    return prepared


def _prepare_candidate_input(
    image_path: Path,
    page_root: Path,
    *,
    padding_ratio: float,
) -> Path:
    """给 UVDoc 候选增加背景色安全边距，避免固定画布截掉页边文字。"""
    if padding_ratio <= 0.0:
        return image_path
    try:
        with Image.open(image_path) as source:
            rgb = source.convert("RGB")
            image = np.asarray(rgb, dtype=np.uint8)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"候选安全边距读取失败: {image_path}") from exc
    height, width = image.shape[:2]
    if height < 1 or width < 1:
        raise RuntimeError("候选安全边距输入尺寸非法")

    strip = max(1, round(min(width, height) * 0.02))
    border_samples = np.concatenate((
        image[:strip, :, :].reshape(-1, 3),
        image[-strip:, :, :].reshape(-1, 3),
        image[:, :strip, :].reshape(-1, 3),
        image[:, -strip:, :].reshape(-1, 3),
    ))
    background = tuple(
        int(round(value))
        for value in np.median(border_samples, axis=0)
    )
    pad_x = max(1, round(width * padding_ratio))
    pad_y = max(1, round(height * padding_ratio))
    padded = Image.new(
        "RGB",
        (width + 2 * pad_x, height + 2 * pad_y),
        color=background,
    )
    # rgb 是 source.convert("RGB") 的独立副本，border 采样只读不改；直接
    # 粘贴即可，无需再 Image.fromarray(image) 复制一份全分辨率图。
    padded.paste(rgb, (pad_x, pad_y))
    candidate_dir = page_root / "preprocess"
    candidate_dir.mkdir(parents=True, exist_ok=True)
    padded_path = candidate_dir / f"{image_path.stem}_uvdoc_padded.png"
    try:
        padded.save(padded_path, format="PNG", optimize=True)
    except OSError as exc:
        raise RuntimeError(f"候选安全边距写盘失败: {padded_path}") from exc
    return padded_path.resolve(strict=True)


def _evaluate_page(
    worker: Worker,
    image_path: Path,
    output_root: Path,
    index: int,
    *,
    content_crop_enabled: bool,
    candidate_padding_ratio: float,
) -> PageEvaluation:
    input_sha256 = _sha256_file(image_path)
    page_root = output_root / "pages" / f"{index:03d}_{input_sha256[:12]}"
    ocr_input_path = _prepare_ocr_input(
        image_path,
        page_root,
        content_crop_enabled=content_crop_enabled,
    )
    content_crop_applied = ocr_input_path != image_path
    candidate_input_path = _prepare_candidate_input(
        ocr_input_path,
        page_root,
        padding_ratio=candidate_padding_ratio,
    )
    print(
        f"[{index}] baseline: {image_path.name} "
        f"content_crop={'applied' if content_crop_applied else 'unchanged'}",
        flush=True,
    )
    baseline, baseline_evidence = _run_candidate(
        worker,
        ocr_input_path,
        page_root / "baseline",
        mode="baseline",
        use_doc_unwarping=False,
    )
    print(
        f"[{index}] candidate: {image_path.name} "
        f"(baseline {baseline.elapsed_seconds:.1f}s)",
        flush=True,
    )
    candidate, candidate_evidence = _run_candidate(
        worker,
        candidate_input_path,
        page_root / "candidate",
        mode="candidate",
        use_doc_unwarping=True,
    )
    decision = select_doc_unwarping_candidate(
        baseline_evidence,
        candidate_evidence,
        # 仅候选补边时，原页面边缘被机械移入新画布内部。两份 edge ratio
        # 不在同一坐标基准上，只记录而不参与硬拒绝或综合分。
        compare_edge_metrics=candidate_padding_ratio <= 0.0,
    )
    page = PageEvaluation(
        index=index,
        input_path=image_path,
        input_sha256=input_sha256,
        ocr_input_path=ocr_input_path,
        content_crop_applied=content_crop_applied,
        baseline=baseline,
        candidate=candidate,
        decision=decision,
    )
    _write_json(
        page_root / "decision.json",
        page.model_dump(mode="json"),
    )
    print(
        f"[{index}] decision={decision.selected} reason={decision.reason} "
        f"D={decision.composite_gain:.3f} "
        f"candidate={candidate.elapsed_seconds:.1f}s",
        flush=True,
    )
    return page


def _peak_rss_mib() -> float:
    """Linux ``ru_maxrss`` 单位为 KiB。"""
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _render_report(summary: EvaluationSummary) -> str:
    lines = [
        "# UVDoc 自动候选择优离线报告",
        "",
        f"- evaluator: `{summary.evaluator_version}`",
        f"- pages: `{summary.page_count}`",
        f"- candidate selected: `{summary.candidate_selected_count}`",
        f"- failed pages: `{summary.failed_page_count}`",
        f"- content crop: `{'enabled' if summary.content_crop_enabled else 'disabled'}`",
        f"- candidate padding ratio: `{summary.candidate_padding_ratio:.3f}`",
        "- edge metric comparison: "
        f"`{'enabled' if summary.candidate_padding_ratio <= 0.0 else 'disabled (different padded frame)'}`",
        f"- peak RSS: `{summary.peak_rss_mib:.1f} MiB`",
        f"- runtime: `{json.dumps(summary.runtime_versions, ensure_ascii=False, sort_keys=True)}`",
        "",
        "| # | input SHA | crop | selected | reason | recall bag/order | D | mean off/on | P10 off/on | tilt off/on | edge off/on | time off/on (s) |",
        "|---:|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for page in summary.pages:
        decision = page.decision
        baseline = decision.baseline_metrics
        candidate = decision.candidate_metrics
        lines.append(
            f"| {page.index} | `{page.input_sha256[:12]}` | "
            f"{'yes' if page.content_crop_applied else 'no'} | "
            f"{decision.selected} | {decision.reason} | "
            f"{decision.baseline_internal_trigram_recall:.3f}/"
            f"{decision.baseline_internal_ordered_recall:.3f} | "
            f"{decision.composite_gain:.3f} | "
            f"{baseline.character_weighted_mean_score:.3f}/"
            f"{candidate.character_weighted_mean_score:.3f} | "
            f"{baseline.score_p10:.3f}/{candidate.score_p10:.3f} | "
            f"{baseline.robust_line_tilt_degrees:.2f}/"
            f"{candidate.robust_line_tilt_degrees:.2f} | "
            f"{baseline.left_right_edge_character_ratio:.3f}/"
            f"{candidate.left_right_edge_character_ratio:.3f} | "
            f"{page.baseline.elapsed_seconds:.1f}/"
            f"{page.candidate.elapsed_seconds:.1f} |"
        )
    lines.extend([
        "",
        "说明：候选未被选择不等于 UVDoc 没有视觉变化，只表示自动规则没有足够证据安全采用。",
        "",
    ])
    if summary.failed_pages:
        lines.extend([
            f"## 失败页（已隔离，未计入 A/B 统计，共 {summary.failed_page_count} 页）",
            "",
            "| # | input | error |",
            "|---:|---|---|",
        ])
        for failure in summary.failed_pages:
            lines.append(
                f"| {failure.index} | `{failure.input_path.name}` | "
                f"{failure.error} |"
            )
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    args = _parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=False)
    started_at = datetime.now(UTC)
    worker = Worker()
    pages: list[PageEvaluation] = []
    failures: list[PageFailure] = []
    runtime_versions: dict[str, str] = {}
    try:
        print("初始化 production CPU structure + UVDoc…", flush=True)
        initialized = _response_dict(worker.handle_initialize(
            pipeline="structure",
            device="cpu",
            cpu_threads=args.threads,
            paddle_use_doc_unwarping=True,
            geometry_cache_fingerprint=_EVALUATOR_VERSION,
        ))
        _require_worker_success(initialized, "worker 初始化")
        runtime_versions = _runtime_versions(initialized)
        for index, image_path in enumerate(args.images, start=1):
            # 单页隔离：一页坏图/软降级抛错时记录并继续，避免整轮聚合结果
            # （summary.json / report.md）随一页失败一起丢失。批处理评测里
            # 宽 except 是合理隔离，且失败会透到 stderr、summary 与 report，
            # 不是静默吞异常。KeyboardInterrupt 不属 Exception，Ctrl+C 仍生效。
            try:
                pages.append(_evaluate_page(
                    worker,
                    image_path,
                    args.output_dir,
                    index,
                    content_crop_enabled=args.content_crop,
                    candidate_padding_ratio=args.candidate_padding_ratio,
                ))
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                print(
                    f"[{index}] 评估失败，隔离并跳过该页: {message}",
                    file=sys.stderr,
                    flush=True,
                )
                failures.append(PageFailure(
                    index=index,
                    input_path=image_path,
                    error=message,
                ))
    finally:
        shutdown = _response_dict(worker.handle_shutdown())
        if shutdown.get("ok") is not True:
            print(f"worker 关闭异常: {shutdown}", file=sys.stderr)

    summary = EvaluationSummary(
        evaluator_version=_EVALUATOR_VERSION,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        runtime_versions=runtime_versions,
        requested_threads=args.threads,
        content_crop_enabled=args.content_crop,
        candidate_padding_ratio=args.candidate_padding_ratio,
        page_count=len(pages),
        candidate_selected_count=sum(
            page.decision.use_candidate for page in pages
        ),
        failed_page_count=len(failures),
        peak_rss_mib=_peak_rss_mib(),
        pages=pages,
        failed_pages=failures,
    )
    _write_json(
        args.output_dir / "summary.json",
        summary.model_dump(mode="json"),
    )
    report_path = args.output_dir / "report.md"
    report_path.write_text(_render_report(summary), encoding="utf-8")
    print(
        f"完成：candidate={summary.candidate_selected_count}/{summary.page_count} "
        f"failed={summary.failed_page_count} "
        f"peak_rss={summary.peak_rss_mib:.1f} MiB → {report_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
