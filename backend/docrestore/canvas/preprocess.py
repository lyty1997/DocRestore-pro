#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""在控制环境生成文档画布、正文候选与证据清单，由隔离的 Paddle 环境识别版面。"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from docrestore.models import LayoutRegion, TextLine
from docrestore.source_formats import PHOTO_SUFFIXES
from docrestore.pipeline.page_cache import page_cache_roots
from docrestore.processing.preocr_experiment import (
    Image,
    apply_screen_proposal,
    blank_navigation_boxes,
    detect_bright_quad,
    detect_navigation_boxes,
)
from docrestore.processing.ppvl_evidence import PageEvidence as _PageEvidence
from docrestore.processing.ppvl_audit import crop_conflicts
from docrestore.processing.structure_crop_experiment import (
    figure_candidates,
    propose_structure_crop,
)

from docrestore.canvas.private_cli import private_ocr_command, record_failure

_SUFFIXES = PHOTO_SUFFIXES | {".webp"}  # 独立对照命令也接受 WebP。


class CropPolicy(BaseModel):
    """本任务在来源照片坐标中选择的裁剪范围。"""

    model_config = ConfigDict(extra="forbid")
    auto_crop: bool = True
    manual_boxes: dict[str, tuple[int, int, int, int]] = Field(default_factory=dict)
    isolated_pages: list[str] = Field(default_factory=list)

    def source_box(
        self, path: Path, width: int, height: int
    ) -> tuple[int, int, int, int] | None:
        """手动框可在图像边缘截断，完全在图外或退化的框无法识别。"""
        box = self.manual_boxes.get(path.name)
        if box is None:
            return None
        x0, y0, x1, y1 = (
            max(0, box[0]),
            max(0, box[1]),
            min(width, box[2]),
            min(height, box[3]),
        )
        if x0 >= x1 or y0 >= y1:
            raise ValueError("手动裁框与来源图像没有有效交集")
        return x0, y0, x1, y1


def _profile_models(
    identity: list[str],
    paddle_python: Path,
) -> list[str]:
    """从已固定的安装 profile 验证解释器、模型身份和路径。"""
    from docrestore.runtime.paddle_profile import load_and_verify_paddle_profile

    path, profile_id, revision, digest = identity
    profile = load_and_verify_paddle_profile(
        Path(path),
        prefix=Path(os.environ["DOCRESTORE_RUNTIME_PREFIX"]),
        expected_id=profile_id,
        expected_revision=revision,
        expected_digest=digest,
    )
    if profile.client_python != paddle_python:
        raise ValueError("画布 worker 必须使用 profile 固定的 Paddle client 解释器")
    arguments: list[str] = []
    for slot in (
        "structure_layout",
        "canvas_text_detection",
        "canvas_text_recognition",
        "vl_layout",
    ):
        artifact = profile.artifact_for_slot(slot)
        arguments.extend(
            ("--model", slot, artifact.id, str(profile.model_dirs[artifact.key]))
        )
    return arguments


class _RuntimeEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    python: str
    opencv: str
    device: str
    cuda_visible_devices: str | None = None
    distributions: dict[str, str]
    model_sha256: dict[str, dict[str, str]]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run_worker(
    command: list[str], env: dict[str, str], *, managed_group: bool
) -> None:
    """集成运行继承 watchdog 的组；独立运行自行建组并在中断时回收。"""
    own_group = os.name == "posix" and not managed_group
    with subprocess.Popen(  # noqa: S603 — 可执行文件来自显式 CLI，不经过 shell。
        command,
        stdin=subprocess.DEVNULL,
        env=env,
        start_new_session=own_group,
    ) as process:
        try:
            status = process.wait()
        except BaseException:
            if process.poll() is None:
                if own_group:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if own_group:
                        with contextlib.suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.wait()
            raise
    if status:
        raise subprocess.CalledProcessError(status, command)


def _navigation_boxes(
    image: Image,
    data: _PageEvidence,
) -> list[tuple[int, int, int, int]]:
    """在同一处理图坐标系上结合 PP 版面和左右两侧的行识别。"""
    height, width = image.shape[:2]
    regions = []
    for layout_item in data.layout:
        regions.append(LayoutRegion(layout_item.bbox, layout_item.label, ""))
    lines = []
    for line_item in data.lines:
        lines.append(TextLine(line_item.bbox, line_item.text, line_item.score))
    return detect_navigation_boxes((width, height), lines, regions)


@private_ocr_command()
def main() -> None:  # noqa: C901 — 两阶段裁图共用清单，同时支持单阶段对照。
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_dir", type=Path, help="只读取此目录中的图片")
    parser.add_argument("output_dir", type=Path, help="新建私有目录存放候选和清单")
    parser.add_argument(
        "--mode",
        choices=("screen", "rect", "screen-nav", "structure-body", "canvas-structure"),
        default="screen-nav",
    )
    parser.add_argument(
        "--model-root", type=Path, help="源码对照的离线 Paddle 模型根"
    )
    parser.add_argument(
        "--paddle-profile", nargs=4, metavar=("PATH", "ID", "REV", "SHA256")
    )
    parser.add_argument(
        "--paddle-python", type=Path, help="独立 PaddleOCR 环境的 Python"
    )
    parser.add_argument("--device", default="cpu")
    parser.add_argument(
        "--managed-worker-group", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument("--crop-policy", type=Path, help="原图坐标的任务裁剪设置")
    parser.add_argument("--progress-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="NAME",
        help="只处理这些直接位于输入目录中的文件名；可重复指定",
    )
    parser.add_argument(
        "--guard-layout-v3",
        action="store_true",
        help="额外用 PP-DocLayoutV3 的图表框保护正文边界，仅供消融",
    )
    args = parser.parse_args()
    source = args.input_dir.resolve(strict=True)
    target = args.output_dir.resolve()
    if not source.is_dir() or target.is_relative_to(source):
        raise ValueError("来源必须为目录，输出不能位于来源目录内")
    images = sorted(
        p for p in source.iterdir() if p.is_file() and p.suffix.lower() in _SUFFIXES
    )
    if args.include:
        selected = set(args.include)
        if len(selected) != len(args.include) or any(
            Path(name).name != name or name in {".", ".."} for name in selected
        ):
            raise ValueError("所选输入文件名无效或重复")
        images = [p for p in images if p.name in selected]
        if {p.name for p in images} != selected:
            raise ValueError("所选输入图片不存在")
    if not images:
        raise ValueError("没有图片")
    policy = (
        CropPolicy.model_validate_json(args.crop_policy.read_bytes())
        if args.crop_policy
        else CropPolicy()
    )
    names = {p.name for p in images}
    if not (set(policy.manual_boxes) | set(policy.isolated_pages)) <= names:
        raise ValueError("裁剪设置引用了未选中的照片")
    isolated = {p.name for p in page_cache_roots(images, target)} | set(
        policy.isolated_pages
    )
    structure_mode = args.mode in {"structure-body", "canvas-structure"}
    if (args.mode == "screen-nav" or structure_mode) and args.paddle_python is None:
        raise ValueError("版面实验必须指定独立 PaddleOCR 环境的 --paddle-python")
    if args.guard_layout_v3 and not structure_mode:
        raise ValueError("版面保护模型仅支持 structure 实验")
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest: list[dict[str, Any]] = []
    runtime: dict[str, Any] = {}
    for path in images:
        if path.suffix.lower() in {".tif", ".tiff"} and cv2.imcount(str(path)) > 1:
            raise ValueError("单个 TIFF 含多页，请先拆为逐页图片以保留全部页面")
        raw = path.read_bytes()
        try:
            decoded = (
                cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                if raw else None
            )
        except cv2.error as exc:
            record_failure("input_decode_failed")
            raise ValueError("输入图片无法解码") from exc
        if decoded is None:
            record_failure("input_decode_failed")
            raise ValueError(f"无法解码输入：{path.name}")
        image = cast(Image, decoded)
        manual = policy.source_box(path, image.shape[1], image.shape[0])
        automatic = policy.auto_crop and manual is None
        proposal = (
            detect_bright_quad(image)
            if automatic and args.mode != "structure-body"
            else None
        )
        candidate = (
            apply_screen_proposal(image, proposal, perspective=args.mode != "rect")
            if proposal
            else image
        )
        if manual is not None:
            x0, y0, x1, y1 = manual
            candidate = image[y0:y1, x0:x1]
        stem = (
            "drpage_" + hashlib.sha256(path.name.encode()).hexdigest()
            if path.name in isolated
            else path.stem
        )
        dest = target / f"{stem}.png"
        if not cv2.imwrite(str(dest), candidate):
            raise OSError("无法写入候选图片")
        entry: dict[str, Any] = {
            "source": str(path),
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "candidate": dest.name,
            "screen_quad": proposal.quad if proposal else None,
            "screen_area_ratio": proposal.area_ratio if proposal else None,
            "navigation_boxes": [],
        }
        if args.mode == "canvas-structure":
            entry["canvas_status"] = (
                "candidate" if proposal else "uncertain_keep_original"
            )
            entry["crop_policy"] = (
                "auto" if automatic else ("manual" if manual else "full_page")
            )
            if not automatic:
                entry["canvas_status"] = entry["crop_policy"]
            entry["canvas_size"] = [candidate.shape[1], candidate.shape[0]]
            if proposal:
                width, height = candidate.shape[1], candidate.shape[0]
                corners = np.array(
                    [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
                    dtype=np.float32,
                )
                entry["canvas_to_source"] = cv2.getPerspectiveTransform(
                    corners,
                    np.asarray(proposal.quad, dtype=np.float32),
                ).tolist()
            else:
                matrix = np.eye(3)
                if manual:
                    matrix[:2, 2] = manual[:2]
                entry["canvas_to_source"] = matrix.tolist()
        manifest.append(entry)
    if args.mode == "screen-nav" or structure_mode:
        worker = Path(__file__).with_name("paddle_worker.py")
        env = {
            **os.environ,
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True",
        }
        # 控制环境与 Paddle 环境可以使用不同 Python/NumPy ABI，禁止交叉导入。
        env.pop("PYTHONPATH", None)
        if args.device.startswith("gpu:"):
            env["FLAGS_allocator_strategy"] = "auto_growth"
        with tempfile.TemporaryDirectory(prefix=".prelayout-", dir=target) as temp:
            command = [
                str(args.paddle_python),
                str(worker),
                str(target),
                temp,
                "--device",
                args.device,
                "--parent-pid",
                str(os.getpid()),
                "--pipeline",
                "structure" if structure_mode else "layout-lines",
            ]
            if args.paddle_profile:
                command.extend(_profile_models(args.paddle_profile, args.paddle_python))
            else:
                root = args.model_root or Path.home() / ".paddlex/official_models"
                command.extend(("--model-root", str(root)))
            if args.guard_layout_v3:
                command.append("--guard-layout-v3")
            if args.progress_file is not None:
                command.extend(("--progress-file", str(args.progress_file)))
            _run_worker(command, env, managed_group=args.managed_worker_group)
            runtime = _RuntimeEvidence.model_validate_json(
                (Path(temp) / "runtime/metadata.json").read_bytes(),
            ).model_dump(exclude_none=True)
            for entry in manifest:
                dest = target / str(entry["candidate"])
                decoded = cv2.imread(str(dest))
                if decoded is None:
                    raise ValueError("无法重新读取候选图片")
                image = cast(Image, decoded)
                data = _PageEvidence.model_validate_json(
                    (Path(temp) / f"{dest.stem}.json").read_bytes(),
                )
                if _sha256(dest) != data.input_sha256:
                    raise ValueError("版面与候选输入哈希不一致")
                evidence_path = target / ".layout_evidence" / f"{dest.stem}.json"
                evidence_path.parent.mkdir(mode=0o700, exist_ok=True)
                evidence_path.write_text(data.model_dump_json(), encoding="utf-8")
                entry["layout_evidence"] = str(evidence_path.relative_to(target))
                entry["layout_evidence_sha256"] = _sha256(evidence_path)
                if data.guard_layout and not args.guard_layout_v3:
                    raise ValueError("未启用保护模型却收到保护版面")
                entry["preprocess_image_sha256"] = data.input_sha256
                if structure_mode:
                    layout = [LayoutRegion(v.bbox, v.label, "") for v in data.layout]
                    lines = [TextLine(v.bbox, v.text, v.score) for v in data.lines]
                    if args.mode == "canvas-structure":
                        region_scores = {
                            (v.bbox, v.label): v.score for v in data.layout
                        }
                        figures = []
                        for number, region in enumerate(
                            figure_candidates((image.shape[1], image.shape[0]), layout),
                            start=1,
                        ):
                            x0, y0, x1, y1 = region.bbox
                            figure = (
                                target
                                / ".figure_candidates"
                                / dest.stem
                                / f"{number}.png"
                            )
                            figure.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                            if not cv2.imwrite(str(figure), image[y0:y1, x0:x1]):
                                raise OSError("无法写入待复核插图候选")
                            figures.append(
                                {
                                    "label": region.label,
                                    "bbox": region.bbox,
                                    "score": region_scores[(region.bbox, region.label)],
                                    "path": str(figure.relative_to(target)),
                                    "sha256": _sha256(figure),
                                }
                            )
                        entry["figure_candidates"] = figures
                    canvas_stage = (
                        args.mode == "canvas-structure"
                        and entry["screen_quad"] is not None
                    )
                    if args.guard_layout_v3:
                        without_guard = propose_structure_crop(
                            image,
                            layout,
                            lines,
                            canvas_stage=canvas_stage,
                        )
                        entry["without_guard"] = {
                            "content_box": without_guard.box,
                            "reason": without_guard.reason,
                        }
                    layout.extend(
                        LayoutRegion(v.bbox, v.label, "") for v in data.guard_layout
                    )
                    decision = propose_structure_crop(
                        image,
                        layout,
                        lines,
                        canvas_stage=canvas_stage,
                    )
                    stage_dir = (
                        ".canvas_input"
                        if args.mode == "canvas-structure"
                        else ".structure_input"
                    )
                    preserved = target / stage_dir / dest.name
                    preserved.parent.mkdir(mode=0o700, exist_ok=True)
                    shutil.copyfile(dest, preserved)
                    entry["preprocess_image"] = str(preserved.relative_to(target))
                    if args.mode == "structure-body":
                        entry["screen_quad"] = (
                            decision.screen.quad if decision.screen else None
                        )
                        entry["screen_area_ratio"] = (
                            decision.screen.area_ratio if decision.screen else None
                        )
                    entry["content_box"] = decision.box
                    entry["content_box_space"] = (
                        "canvas" if args.mode == "canvas-structure" else "source"
                    )
                    entry["decision_reason"] = decision.reason
                    entry["evidence"] = {
                        "left_lines": decision.left_lines,
                        "right_lines": decision.right_lines,
                        "body_blocks": decision.body_blocks,
                        "guard_layout_blocks": len(data.guard_layout),
                        "navigation_boxes": decision.navigation_boxes,
                        "outline_boxes": decision.outline_boxes,
                        "toolbar_boxes": decision.toolbar_boxes,
                        "header_boxes": decision.header_boxes,
                    }
                    if args.mode == "canvas-structure":
                        entry["layout_hypothesis"] = (
                            "three"
                            if decision.left_lines and decision.right_lines
                            else "two_left"
                            if decision.left_lines
                            else "two_right"
                            if decision.right_lines
                            else "one_or_unknown"
                        )
                        if decision.box:
                            conflicts = crop_conflicts(
                                data,
                                (image.shape[1], image.shape[0]),
                                decision.box,
                                excluded_boxes=[
                                    *decision.navigation_boxes,
                                    *decision.outline_boxes,
                                ],
                            )
                            threats = [
                                item
                                for item in conflicts
                                if item.coverage is not None and item.coverage >= 0.50
                            ]
                            entry["crop_guard_conflicts"] = [
                                asdict(item) for item in conflicts
                            ]
                            if threats:
                                entry["proposed_content_box"] = decision.box
                                entry["content_box"] = None
                                entry["decision_reason"] = "crop_guard_keep_canvas"
                    if entry.get("crop_policy") in {"manual", "full_page"}:
                        entry["content_box"] = None
                        entry["decision_reason"] = entry["crop_policy"]
                    actual_box = entry["content_box"]
                    if actual_box:
                        x0, y0, x1, y1 = actual_box
                        if not cv2.imwrite(str(dest), image[y0:y1, x0:x1]):
                            raise OSError("无法写入正文候选图片")
                else:
                    preserved = target / ".screen_input" / dest.name
                    preserved.parent.mkdir(mode=0o700, exist_ok=True)
                    shutil.copyfile(dest, preserved)
                    entry["preprocess_image"] = str(preserved.relative_to(target))
                    boxes = _navigation_boxes(image, data)
                    if boxes and not cv2.imwrite(
                        str(dest), blank_navigation_boxes(image, boxes)
                    ):
                        raise OSError("无法写入侧栏候选图片")
                    entry["navigation_boxes"] = boxes
    for entry in manifest:
        entry["candidate_sha256"] = _sha256(target / str(entry["candidate"]))
    (target / "manifest.json").write_text(
        json.dumps(
            {
                "mode": args.mode,
                "guard_layout_v3": args.guard_layout_v3,
                "opencv": cv2.__version__,
                "worker": runtime,
                "pages": manifest,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
