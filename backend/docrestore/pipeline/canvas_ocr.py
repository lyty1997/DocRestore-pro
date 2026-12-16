# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""文档照片的画布预处理、PP/VL 局部纠错与成稿证据核验。"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from docrestore.models import TextLine
from docrestore.ocr.base import private_ocr_workspace
from docrestore.pipeline.config import CanvasOCRConfig, OCRConfig
from docrestore.source_formats import is_page_filename, scan_images
from docrestore.supervisor.base import StdioSpec, SupervisedProcess
from docrestore.supervisor.posix import default_supervisor
from docrestore.utils.async_lifecycle import finish_before_cancel
from docrestore.utils.workspace_writers import (
    pending_workspace_writer, record_workspace_writer,
)

if TYPE_CHECKING:
    from docrestore.models import PageOCR
    from docrestore.ocr.engine_manager import EngineManager
    from docrestore.processing.ppvl_correction import CorrectionResult
    from docrestore.processing.ppvl_evidence import LineEvidence

_CANVAS_PACKAGE = Path(__file__).resolve().parents[1] / "canvas"
_HASH = r"^[0-9a-f]{64}$"


class _Signals(BaseModel):
    model_config = ConfigDict(extra="ignore")
    navigation_boxes: list[tuple[int, int, int, int]] = Field(default_factory=list)
    outline_boxes: list[tuple[int, int, int, int]] = Field(default_factory=list)


class _ManifestPage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source: str
    source_sha256: str = Field(pattern=_HASH)
    candidate: str
    candidate_sha256: str = Field(pattern=_HASH)
    preprocess_image: str
    preprocess_image_sha256: str = Field(pattern=_HASH)
    layout_evidence: str
    layout_evidence_sha256: str = Field(pattern=_HASH)
    canvas_size: tuple[int, int]
    content_box: tuple[int, int, int, int] | None
    content_box_space: Literal["canvas"]
    evidence: _Signals


class _CoordinateRegion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bbox: tuple[int, int, int, int]
    label: str
    text: str
    crop_filtered: bool = False


class _Coordinates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[6]
    coordinate_space: Literal["input"]
    image_size: tuple[int, int]
    input_sha256: str = Field(pattern=_HASH)
    result_sha256: str = Field(pattern=_HASH)
    crop_sha256: dict[str, str] = Field(default_factory=dict)
    fingerprint: str
    coordinates: list[_CoordinateRegion]


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["canvas-structure"]
    pages: list[_ManifestPage]


class _PageProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    completed: int = Field(ge=1)
    total: int = Field(ge=1)


@dataclass(frozen=True)
class _ProgressWatch:
    path: Path
    total: int
    on_progress: Callable[[int, int], None] | None


class _Summary(BaseModel):
    model_config = ConfigDict(extra="ignore")
    initial_review_issues: int = Field(ge=0)
    auto_resolved_issues: int = Field(ge=0)
    remaining_review_issues: int = Field(ge=0)
    review_groups: int = Field(ge=0)
    retained_corrections: int = Field(default=0, ge=0)
    unretained_corrections: int = Field(default=0, ge=0)


class _ReportPage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    page: str
    status: Literal["failed", "review_required", "auto_resolved", "no_detected_issue"]


class _Report(BaseModel):
    model_config = ConfigDict(extra="ignore")
    version: Literal[2]
    status: Literal["failed", "review_required", "no_detected_issue"]
    summary: _Summary
    pages: list[_ReportPage]


@dataclass(frozen=True)
class CanvasRun:
    """单次运行的原始快照、裁图和待发布的复核目录。"""

    source: Path
    preocr: Path
    review: Path
    inputs: dict[Path, Path]
    source_hashes: dict[Path, str]


@dataclass(frozen=True)
class CanvasReview:
    """供 Pipeline 写质量报告的核验摘要。"""

    report: Path
    initial: int
    resolved: int
    remaining: int
    groups: int
    corrected: int
    unretained: int


_FAILURE_MESSAGES = {
    "model_missing": (
        "画布模型缺失，请运行 bash scripts/setup_paddle_ocr.sh --client-only"
    ),
    "model_unreadable": "画布模型文件不可读取，请检查安装及文件权限",
    "input_decode_failed": "输入图片无法解码，请检查图片格式和文件完整性",
    "preprocess_failed": "画布前置子进程失败，请检查 Paddle 环境",
    "audit_failed": "PP/VL 成稿核验失败，请检查模型及本轮证据",
}


class CanvasCommandError(RuntimeError):
    """只携带白名单诊断，异常文本不会引用识别内容或临时路径。"""

    def __init__(self, stage: str, reason: str, status: int) -> None:
        self.stage, self.reason, self.status = stage, reason, status
        super().__init__(
            f"画布 OCR 子进程失败：{_FAILURE_MESSAGES[reason]}；退出码 {status}",
        )


def validate_canvas_request(ocr: OCRConfig) -> None:
    """未建立可靠证据契约的配置必须在任何模型工作前报错。"""
    if not sys.platform.startswith("linux"):
        raise ValueError("文档照片画布 OCR 当前只支持 Linux")
    if ocr.paddle_use_doc_unwarping or ocr.enable_column_filter:
        raise ValueError("画布 OCR 不支持额外去畸变或二次裁图")


def supports_ppvl_audit(ocr: OCRConfig) -> bool:
    """只有 VL 结果满足当前逐页纠错和核验的几何与原文契约。"""
    return ocr.model.split("/", 1)[0] == "paddle-ocr" and ocr.paddle_pipeline == "vl"


def _sha(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _snapshot(images: list[Path], directory: Path) -> dict[Path, str]:
    """复制任务已选择的页，兼容 stage 软链且不修改来源。"""
    if not images or len({p.name for p in images}) != len(images):
        raise ValueError("画布 OCR 的来源页为空或文件名重复")
    directory.mkdir(mode=0o700)
    hashes: dict[Path, str] = {}
    for image in images:
        if not is_page_filename(image.name) or not image.is_file():
            raise ValueError("画布 OCR 的来源文件非法")
        target = directory / image.name
        shutil.copyfile(image, target)
        digest = _sha(target)
        if _sha(image) != digest:
            raise ValueError("复制期间来源图片发生变化")
        hashes[image] = digest
    return hashes


def _candidate(root: Path, relative: str) -> Path:
    part = PurePosixPath(relative)
    if not relative or "\\" in relative or part.is_absolute() or ".." in part.parts:
        raise ValueError("画布 OCR 候选路径非法")
    path = root.joinpath(*part.parts)
    if any(p.is_symlink() for p in (path, *path.parents) if p != root.parent):
        raise ValueError("画布 OCR 候选路径不得包含符号链接")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root.resolve(strict=True)) or not resolved.is_file():
        raise ValueError("画布 OCR 候选路径越界")
    return resolved


def _inputs(
    images: list[Path], source_hashes: dict[Path, str], preocr: Path,
) -> dict[Path, Path]:
    manifest = _Manifest.model_validate_json((preocr / "manifest.json").read_bytes())
    by_name = {Path(page.source).name: page for page in manifest.pages}
    if len(by_name) != len(manifest.pages) or set(by_name) != {p.name for p in images}:
        raise ValueError("画布清单与本次选中的页不一致")
    result = {}
    for image in images:
        page = by_name[image.name]
        path = _candidate(preocr, page.candidate)
        if (page.source_sha256 != source_hashes[image]
                or _sha(path) != page.candidate_sha256):
            raise ValueError("画布输入或候选图片哈希不一致")
        result[image] = path
    if len({path.stem.casefold() for path in result.values()}) != len(images):
        raise ValueError("不同来源页共用画布 OCR 缓存身份")
    return result


def _verified_navigation(
    lines: Sequence[LineEvidence], boxes: set[tuple[int, int, int, int]], width: int,
) -> bool:
    """控件须来自同轮导航证据的同一栏。"""
    if not boxes.issubset(line.bbox for line in lines):
        raise ValueError("画布导航框没有对应逐行证据")
    controls = re.compile(
        r"^[\W_]*(?:q\s*)?(搜索|首页|目录|search|home|contents)\W*$", re.I,
    )
    candidates = [
        (line.bbox, match.group(1).casefold())
        for line in lines
        if line.score >= 0.45 and line.bbox[0] < 0.5 * width
        and (match := controls.fullmatch(line.text.strip()))
    ]
    # 每组控件必须共同对齐同一个导航框，且在纵向上相互独立。
    for left, _, right, _ in boxes:
        column = [
            (box, name) for box, name in candidates if (
                left - 0.03 * width <= (box[0] + box[2]) / 2 <= right + 0.03 * width
            )
        ]
        if any(a != b and first[3] <= second[1]
               for first, a in column for second, b in column):
            return True
    return False


def confirmed_canvas_outline(
    run: CanvasRun, original: Path, page: PageOCR,
) -> list[TextLine]:
    """读取并验证同轮画布左侧控件与右侧大纲的逐行证据。"""
    from docrestore.processing.ppvl_evidence import PageEvidence

    manifest = _Manifest.model_validate_json(
        (run.preocr / "manifest.json").read_bytes(),
    )
    matches = [
        item for item in manifest.pages if Path(item.source).name == original.name
    ]
    if len(matches) != 1:
        raise ValueError("画布大纲证据的来源页不唯一")
    item = matches[0]
    if not item.evidence.navigation_boxes or len(item.evidence.outline_boxes) < 8:
        return []
    evidence_path = _candidate(run.preocr, item.layout_evidence)
    canvas_path = _candidate(run.preocr, item.preprocess_image)
    input_path = _candidate(run.preocr, item.candidate)
    if (
        run.inputs.get(original) != input_path or page.ocr_input_path != input_path
        or page.coordinate_space != "input"
        or page.geometry_sha256 != item.candidate_sha256
        or item.source_sha256 != run.source_hashes.get(original)
        or _sha(original) != item.source_sha256
        or _sha(run.source / original.name) != item.source_sha256
        or _sha(canvas_path) != item.preprocess_image_sha256
        or _sha(input_path) != item.candidate_sha256
        or _sha(evidence_path) != item.layout_evidence_sha256
    ):
        raise ValueError("画布大纲证据与来源或识别底图不一致")
    evidence = PageEvidence.model_validate_json(evidence_path.read_bytes())
    if evidence.input_sha256 != item.preprocess_image_sha256:
        raise ValueError("画布大纲文字证据与底图不一致")
    crop = item.content_box or (0, 0, *item.canvas_size)
    width, height = item.canvas_size
    if not (0 <= crop[0] < crop[2] <= width and 0 <= crop[1] < crop[3] <= height
            and page.image_size == (crop[2] - crop[0], crop[3] - crop[1])):
        raise ValueError("画布大纲裁框与识别坐标不一致")
    boxes_to_check = [
        *item.evidence.navigation_boxes, *item.evidence.outline_boxes,
        *(line.bbox for line in evidence.lines),
    ]
    if any(not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height)
           for x0, y0, x1, y1 in boxes_to_check):
        raise ValueError("画布大纲文字框越出底图")
    import cv2
    import numpy as np

    canvas = cv2.imread(str(canvas_path), cv2.IMREAD_COLOR)
    actual = cv2.imread(str(input_path), cv2.IMREAD_COLOR)
    if (canvas is None or actual is None
            or (canvas.shape[1], canvas.shape[0]) != item.canvas_size
            or not np.array_equal(
                canvas[crop[1]:crop[3], crop[0]:crop[2]], actual,
            )):
        raise ValueError("画布大纲裁图像素与识别底图不一致")
    navigation_boxes = set(item.evidence.navigation_boxes)
    if not _verified_navigation(evidence.lines, navigation_boxes, width):
        return []
    boxes = set(item.evidence.outline_boxes)
    found = [line for line in evidence.lines if line.bbox in boxes]
    if {line.bbox for line in found} != boxes:
        raise ValueError("画布大纲框没有对应逐行证据")
    return [
        TextLine(
            (line.bbox[0] - crop[0], line.bbox[1] - crop[1],
             line.bbox[2] - crop[0], line.bbox[3] - crop[1]),
            line.text, line.score,
        )
        for line in found
        if (crop[0] <= line.bbox[0] < line.bbox[2] <= crop[2]
            and crop[1] <= line.bbox[1] < line.bbox[3] <= crop[3])
    ]


def verify_canvas_inputs(run: CanvasRun) -> None:
    """备用引擎无 VL 核验时仍检查同一轮来源、裁图和 PP 证据的完整性。"""
    import cv2
    import numpy as np

    from docrestore.processing.ppvl_evidence import PageEvidence

    images = list(run.source_hashes)
    if _inputs(images, run.source_hashes, run.preocr) != run.inputs:
        raise ValueError("画布输入与识别时不一致")
    manifest = _Manifest.model_validate_json(
        (run.preocr / "manifest.json").read_bytes(),
    )
    for image, page in zip(images, manifest.pages, strict=True):
        canvas = _candidate(run.preocr, page.preprocess_image)
        evidence_path = _candidate(run.preocr, page.layout_evidence)
        if (Path(page.source).name != image.name
                or _sha(image) != run.source_hashes[image]
                or _sha(run.source / image.name) != run.source_hashes[image]
                or _sha(canvas) != page.preprocess_image_sha256
                or _sha(evidence_path) != page.layout_evidence_sha256):
            raise ValueError("画布来源或 PP 证据在识别期间发生变化")
        evidence = PageEvidence.model_validate_json(evidence_path.read_bytes())
        if evidence.input_sha256 != page.preprocess_image_sha256:
            raise ValueError("PP 证据与画布底图不一致")
        pixels = cv2.imdecode(
            np.frombuffer(canvas.read_bytes(), np.uint8), cv2.IMREAD_COLOR,
        )
        candidate = cv2.imdecode(
            np.frombuffer(run.inputs[image].read_bytes(), np.uint8), cv2.IMREAD_COLOR,
        )
        if pixels is None or candidate is None:
            raise ValueError("画布或候选图无法解码")
        width, height = page.canvas_size
        if (pixels.shape[1], pixels.shape[0]) != (width, height):
            raise ValueError("画布尺寸与清单不一致")
        x0, y0, x1, y1 = page.content_box or (0, 0, width, height)
        if (not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height)
                or not np.array_equal(candidate, pixels[y0:y1, x0:x1])):
            raise ValueError("候选图像素与画布裁框不一致")


def correct_canvas_page(  # noqa: C901 — 证据绑定与落盘必须作为一个完整入口。
    run: CanvasRun, original: Path, page: PageOCR,
) -> CorrectionResult | None:
    """先绑定本页证据，再提出并记录清洗页上的局部修正。"""
    from docrestore.output.markdown_refs import exact_table_span
    from docrestore.processing.ppvl_audit import audit_page
    from docrestore.processing.ppvl_correction import (
        CorrectionResult,
        correct_table_columns,
    )
    from docrestore.processing.ppvl_evidence import PageEvidence
    from docrestore.processing.ppvl_table_audit import find_table_column_clues

    manifest_path = run.preocr / "manifest.json"
    manifest = _Manifest.model_validate_json(manifest_path.read_bytes())
    found = [item for item in manifest.pages if Path(item.source).name == original.name]
    if len(found) != 1:
        raise ValueError("纠错前置清单的页不唯一")
    item = found[0]
    evidence_path = _candidate(run.preocr, item.layout_evidence)
    if _sha(evidence_path) != item.layout_evidence_sha256:
        raise ValueError("纠错前置版面证据哈希不一致")
    evidence = PageEvidence.model_validate_json(evidence_path.read_bytes())
    crop = item.content_box or (0, 0, *item.canvas_size)
    excluded = item.evidence.navigation_boxes + item.evidence.outline_boxes
    clues = find_table_column_clues(evidence, crop, page.layout_regions, excluded)
    if not any(clue.code == "table_column_disagreement" for clue in clues):
        return None

    # 只有存在候选时才解码画布与裁图；任何不一致都令本次任务失败。
    import cv2
    import numpy as np

    canvas_path = _candidate(run.preocr, item.preprocess_image)
    input_path = _candidate(run.preocr, item.candidate)
    if (item.source_sha256 != run.source_hashes[original]
            or _sha(original) != item.source_sha256
            or _sha(run.source / original.name) != item.source_sha256
            or _sha(canvas_path) != item.preprocess_image_sha256
            or evidence.input_sha256 != item.preprocess_image_sha256
            or _sha(input_path) != item.candidate_sha256
            or run.inputs[original] != input_path
            or page.coordinate_space != "input"
            or page.geometry_sha256 != item.candidate_sha256
            or page.geometry_image_path is None
            or page.geometry_image_path.resolve(strict=True) != input_path):
        raise ValueError("纠错证据与来源或 VL 输入不一致")
    canvas = cv2.imread(str(canvas_path), cv2.IMREAD_COLOR)
    image = cv2.imread(str(input_path), cv2.IMREAD_COLOR)
    if canvas is None or image is None:
        raise ValueError("纠错画布或裁图无法解码")
    x0, y0, x1, y1 = crop
    if ((canvas.shape[1], canvas.shape[0]) != item.canvas_size
            or not (0 <= x0 < x1 <= item.canvas_size[0]
                    and 0 <= y0 < y1 <= item.canvas_size[1])
            or not np.array_equal(canvas[y0:y1, x0:x1], image)):
        raise ValueError("纠错裁图与画布像素不一致")
    if page.output_dir is None:
        raise ValueError("纠错缺少 VL 原始结果目录")
    raw_path = page.output_dir / "result.mmd"
    coordinates = _Coordinates.model_validate_json(
        (page.output_dir / "coordinates.json").read_bytes(),
    )
    raw = raw_path.read_text(encoding="utf-8")
    actual_regions = [(r.bbox, r.label, r.content) for r in page.layout_regions]
    recorded_regions = [(r.bbox, r.label, r.text) for r in coordinates.coordinates]
    if (coordinates.input_sha256 != item.candidate_sha256
            or coordinates.result_sha256 != _sha(raw_path)
            or coordinates.image_size != page.image_size
            or raw != page.raw_text or actual_regions != recorded_regions):
        raise ValueError("纠错 VL 原文、坐标或输入哈希不一致")
    # 复用正式核验的范围检查，避免非法框进入候选规则。
    audit_page(evidence, item.canvas_size, crop, coordinates.image_size,
               page.layout_regions, raw, page.text, excluded_boxes=excluded)
    proposed = correct_table_columns(evidence, crop, page.layout_regions, raw, excluded)
    text = page.text
    regions = list(page.layout_regions)
    attempts = []
    for attempt in proposed.attempts:
        if attempt.status == "corrected":
            span = exact_table_span(text, attempt.before)
            if span is None:
                attempt = replace(
                    attempt, status="review", reason="cleaned_table_changed",
                )
            else:
                text = text[:span[0]] + attempt.after + text[span[1]:]
                regions[attempt.region_index] = proposed.regions[attempt.region_index]
        attempts.append(attempt)
    result = CorrectionResult(text, regions, attempts)
    directory = run.review.parent / "corrections"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("纠错证据目录不得是符号链接")
    record = {
        "version": 1, "page": original.name,
        "raw_sha256": coordinates.result_sha256,
        "pp_evidence_sha256": item.layout_evidence_sha256,
        "vl_input_sha256": item.candidate_sha256,
        "attempts": [{**asdict(attempt), "before_sha256": attempt.before_sha256,
                      "after_sha256": attempt.after_sha256} for attempt in attempts],
    }
    path = directory / f"{run.inputs[original].stem}.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
    return result


def _read_page_progress(watch: _ProgressWatch, previous: int) -> int:
    """读取本轮原子页计数；没有首个已完成页面时保持原值。"""
    try:
        raw = watch.path.read_bytes()
    except FileNotFoundError:
        return previous
    progress = _PageProgress.model_validate_json(raw)
    if (progress.total != watch.total or progress.completed > watch.total
            or progress.completed < previous):
        raise ValueError("画布前置页数进度无效")
    return progress.completed


async def _wait_for_canvas_progress(
    process: SupervisedProcess, limit_seconds: float, watch: _ProgressWatch,
) -> int:
    """每有新页完成就重置空闲时限，同时转发到任务进度。"""
    waiter = asyncio.create_task(process.wait())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit_seconds
    previous = 0
    try:
        while True:
            remaining = max(0.0, deadline - loop.time())
            done, _ = await asyncio.wait({waiter}, timeout=min(0.5, remaining))
            completed = await asyncio.to_thread(_read_page_progress, watch, previous)
            if completed > previous:
                previous = completed
                deadline = loop.time() + limit_seconds
                if watch.on_progress is not None:
                    watch.on_progress(completed, watch.total)
            if done:
                return waiter.result()
            if loop.time() >= deadline:
                raise TimeoutError("画布前置在时限内没有完成新页面")
    finally:
        if not waiter.done():
            waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiter


async def _command(  # noqa: C901 — 在同一处协调进程身份、超时和取消清理。
    command: list[str], log: Path, limit_seconds: float, *,
    progress: _ProgressWatch | None = None,
) -> None:
    """在受管进程组执行画布子命令，宿主异常退出时 watchdog 回收整组。"""
    if "DOCRESTORE_RUNTIME_PREFIX" in os.environ:
        from docrestore.runtime.subprocess_environment import (
            build_production_ocr_subprocess_environment,
        )

        gpu = ""
        if "--device" in command:
            index = command.index("--device") + 1
            if command[index].startswith("gpu:"):
                gpu = command[index].removeprefix("gpu:")
                command = [*command[:index], "gpu:0", *command[index + 1:]]
        env = build_production_ocr_subprocess_environment(cuda_visible_devices=gpu)
        command = [command[0], "-I", *command[1:]]
    else:
        env = dict(os.environ)
        # editable/source 使用当前加载的包；隔离 Paddle worker 会清除该路径。
        env["PYTHONPATH"] = str(_CANVAS_PACKAGE.parents[1])
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True",
               LITELLM_LOCAL_MODEL_COST_MAP="True")
    diagnostic = log.with_suffix(".diagnostic.json")
    env["DOCRESTORE_CANVAS_DIAGNOSTIC"] = str(diagnostic)
    descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    supervisor = default_supervisor()
    workspace = private_ocr_workspace()
    with os.fdopen(descriptor, "wb") as stream, pending_workspace_writer(
        workspace,
    ) as transfer:
        process = await supervisor.spawn(
            command, env=env,
            stdio=StdioSpec(stdin=True, merged_log_fd=stream.fileno()),
            isolate_group=True, die_with_parent=True,
        )
        try:
            with record_workspace_writer(workspace, process):
                transfer()
                if process.stdin is not None:
                    process.stdin.close()
                if progress is None:
                    status = await asyncio.wait_for(
                        process.wait(), timeout=limit_seconds,
                    )
                else:
                    status = await _wait_for_canvas_progress(
                        process, limit_seconds, progress,
                    )
                # watchdog 在目标与其组内后代均退出后才返回退出码。
                supervisor.untrack(process)
        except BaseException:
            cleanup = asyncio.create_task(
                supervisor.terminate_tree(process, grace_seconds=5),
            )
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue
            await cleanup
            # 即使身份登记失败，已确认终止后也不必保留未知写者标记。
            transfer()
            raise
    if status:
        stage = "preprocess"
        if any(arg.endswith("/audit.py") for arg in command):
            stage = "audit"
        reason = "audit_failed" if stage == "audit" else "preprocess_failed"
        try:
            data = json.loads(diagnostic.read_bytes())
            code = data.get("code") if isinstance(data, dict) else None
            if stage == "preprocess" and isinstance(code, str) and code in {
                "model_missing", "model_unreadable", "input_decode_failed",
            }:
                reason = code
        except (OSError, ValueError):
            pass
        raise CanvasCommandError(stage, reason, status)


async def prepare_canvas(
    images: list[Path], output_dir: Path, config: CanvasOCRConfig, ocr: OCRConfig,
    gpu_lock: asyncio.Lock | None, manager: EngineManager | None,
    *, auto_crop: bool = True,
    manual_boxes: dict[str, tuple[int, int, int, int]] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> CanvasRun:
    """生成快照和裁图，显式 GPU 前置与 OCR 共用调度锁。"""
    if not ocr.paddle_python:
        raise ValueError("画布 OCR 必须显式配置 paddle_python")
    root = output_dir.resolve() / ".ppvl_runs"
    if root.is_symlink():
        raise ValueError("画布 OCR 目录不得是符号链接")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    run = root / uuid.uuid4().hex
    run.mkdir(mode=0o700)
    source, preocr, review = run / "source", run / "preocr", run / "review"
    snapshot = asyncio.to_thread(_snapshot, images, source)
    hashes = (
        await finish_before_cancel(snapshot)
        if private_ocr_workspace() is not None else await snapshot
    )
    from docrestore.pipeline.page_cache import page_cache_roots

    siblings = await asyncio.to_thread(scan_images, images[0].parent)
    isolated = [p.name for p in page_cache_roots(siblings, output_dir) if p in hashes]
    command = [
        sys.executable, str(_CANVAS_PACKAGE / "preprocess.py"),
        str(source), str(preocr), "--mode", "canvas-structure", "--paddle-python",
        ocr.paddle_python, "--device", config.device,
        "--guard-layout-v3", "--managed-worker-group",
    ]
    progress_file = run / ".page-progress.json"
    command.extend(("--progress-file", str(progress_file)))
    progress = _ProgressWatch(progress_file, len(images), on_progress)
    if not auto_crop or manual_boxes or isolated:
        policy_file = run / "crop-policy.json"
        policy_file.write_text(json.dumps({
            "auto_crop": auto_crop, "manual_boxes": manual_boxes or {},
            "isolated_pages": isolated,
        }), encoding="utf-8")
        command.extend(("--crop-policy", str(policy_file)))
    if ocr.production_runtime:
        identity = (
            ocr.paddle_profile_path, ocr.paddle_profile_id,
            ocr.paddle_profile_revision, ocr.paddle_profile_manifest_digest,
        )
        if not all(identity):
            raise ValueError("生产画布 OCR 缺少已验证的 Paddle profile")
        command.extend(("--paddle-profile", *identity))
    else:
        command.extend(("--model-root", config.model_root))
    if config.device.startswith("gpu:"):
        if gpu_lock is None or manager is None or manager.gpu_lock is not gpu_lock:
            raise ValueError("GPU 画布 OCR 必须共享 GPU 锁和 EngineManager")
        async with gpu_lock:
            await _command(
                command, run / "preocr.log", config.timeout_seconds, progress=progress,
            )
    else:
        await _command(
            command, run / "preocr.log", config.timeout_seconds, progress=progress,
        )
    inputs = await asyncio.to_thread(_inputs, images, hashes, preocr)
    return CanvasRun(source, preocr, review, inputs, hashes)


async def audit_canvas(
    run: CanvasRun, output_dir: Path, config: CanvasOCRConfig,
) -> CanvasReview:
    """核验本次成稿与同一批输入，不接受缺页、旧报告或证据错误。"""
    for image, digest in run.source_hashes.items():
        if await asyncio.to_thread(_sha, image) != digest:
            raise ValueError("OCR 期间来源图片发生变化")
    await _command([
        sys.executable, str(_CANVAS_PACKAGE / "audit.py"),
        str(run.source), str(run.preocr), str(output_dir.resolve()), str(run.review),
        "--pipeline-output",
    ], run.review.parent / "audit.log", config.timeout_seconds)
    report = _Report.model_validate_json((run.review / "核验报告.json").read_bytes())
    names = [p.name for p in run.source_hashes]
    if ([page.page for page in report.pages] != names or report.status == "failed"
            or any(page.status == "failed" for page in report.pages)):
        raise ValueError("PP/VL 核验页或状态与本次任务不一致")
    summary = report.summary
    if (summary.initial_review_issues != summary.auto_resolved_issues
            + summary.remaining_review_issues
            or (report.status == "review_required")
            != (summary.remaining_review_issues > 0)):
        raise ValueError("PP/VL 核验摘要不一致")
    return CanvasReview(run.review / "00_阅读报告.md", summary.initial_review_issues,
                        summary.auto_resolved_issues, summary.remaining_review_issues,
                        summary.review_groups, summary.retained_corrections,
                        summary.unretained_corrections)
