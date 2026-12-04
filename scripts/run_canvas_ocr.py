#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""在本机离线生成文档照片的正式成稿和 PP/VL 核验报告。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import select
import sys
import threading
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from docrestore.models import TaskProgress

from docrestore.canvas.private_cli import private_ocr_command


class CanvasCommand(BaseModel):
    """解析并校验命令行传入的类型与数值边界。"""

    model_config = ConfigDict(extra="forbid")
    source: Path
    output: Path
    paddle_python: Path
    paddle_server_python: Path
    model_root: Path
    preocr_device: Literal["cpu", "gpu"] = "cpu"
    auto_correct: bool = True
    gpu_id: str = Field(default="0", pattern=r"^(0|[1-9][0-9]{0,2})$")
    server_port: int = Field(default=18291, ge=1, le=65535)
    pii_review_session: Path | None = None
    keep_host_addresses: bool = False


def _arguments() -> CanvasCommand:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="文档照片或照片目录树，只读")
    parser.add_argument("output", type=Path, help="新的私有输出目录")
    parser.add_argument("--paddle-python", required=True, type=Path)
    parser.add_argument("--paddle-server-python", required=True, type=Path)
    parser.add_argument(
        "--model-root", type=Path, default=Path.home() / ".paddlex/official_models",
    )
    parser.add_argument("--preocr-device", choices=("cpu", "gpu"), default="cpu")
    parser.add_argument("--no-auto-correct", action="store_false", dest="auto_correct",
                        help="只生成复核线索，不自动修正")
    parser.add_argument("--gpu-id", default="0", help="VL 与可选 PP 前置的 GPU 编号")
    parser.add_argument("--server-port", type=int, default=18291)
    parser.add_argument(
        "--pii-review-session", type=Path, help="生成本机 Markdown 清单并等待复核",
    )
    parser.add_argument(
        "--keep-host-addresses", action="store_true",
        help="本机复核时保留主机地址，其他敏感规则仍生效",
    )
    return CanvasCommand.model_validate(vars(parser.parse_args()))


def _validate(args: CanvasCommand) -> tuple[Path, Path]:
    from docrestore.pipeline.pipeline import find_image_dirs
    from docrestore.pipeline.render import is_pdf_rendered_dir

    source = args.source.resolve(strict=True)
    output = args.output.resolve()
    if not source.is_dir() or output.is_relative_to(source) or output.exists():
        raise ValueError("来源必须为目录；输出必须是来源目录之外的新目录")
    if not 1 <= args.server_port <= 65535:
        raise ValueError("server-port 必须在 1 到 65535 之间")
    if not args.paddle_python.is_file() or not args.paddle_server_python.is_file():
        raise ValueError("必须提供本机 PaddleOCR client 和 VL server Python")
    if not args.model_root.is_dir():
        raise ValueError("本机模型目录不存在")
    if any(path.suffix.lower() in {".pdf", ".pptx"} for path in source.rglob("*")):
        raise ValueError("该命令只处理照片；PDF 和 PPTX 请使用既有入口")
    leaves = find_image_dirs(source)
    if not leaves:
        raise ValueError("来源目录没有可处理的照片")
    if any(is_pdf_rendered_dir(leaf) for leaf in leaves):
        raise ValueError("该命令只处理照片；PDF 渲染页请使用既有入口")
    review = args.pii_review_session
    if args.keep_host_addresses and review is None:
        raise ValueError("保留主机地址需要本机复核会话")
    if review is not None:
        if len(leaves) != 1 or not review.is_absolute():
            raise ValueError("本机逐处复核要求单个照片目录及绝对清单路径")
        parent = review.parent.resolve(strict=True)
        if (parent.is_relative_to(source) or source.is_relative_to(parent)
                or parent.is_relative_to(output) or output.is_relative_to(parent)):
            raise ValueError("复核清单目录必须独立于来源和正式输出")
    return source, output


async def _run(args: CanvasCommand) -> None:
    with private_ocr_command():
        previous = logging.root.manager.disable
        if args.pii_review_session:
            logging.disable(logging.CRITICAL)
        try:
            await _run_pipeline(args)
        finally:
            logging.disable(previous)


def _wait_for_review(cancelled: threading.Event, count: int, retry: bool) -> bool:
    """等待用户在同一会话中明确继续；取消或输入关闭时停止交付。"""
    if retry:
        print("清单未完成或已修改其他内容，请修正后重新输入 confirm。", flush=True)
    else:
        print(f"已生成受保护的复核清单（{count} 项）；完成后输入 confirm 并回车。",
              flush=True)
    try:
        descriptor = sys.stdin.fileno()
        buffer = bytearray()
        while not cancelled.is_set():
            ready, _, _ = select.select([descriptor], [], [], 0.25)
            if not ready:
                continue
            chunk = os.read(descriptor, 256)
            if not chunk:
                return False
            buffer.extend(chunk)
            if len(buffer) > 1024:
                return False
            while b"\n" in buffer:
                line, _, remainder = buffer.partition(b"\n")
                buffer = bytearray(remainder)
                if line.strip() == b"confirm":
                    return True
                if line.strip() == b"cancel":
                    return False
                print("请输入 confirm 继续，或输入 cancel 停止。", flush=True)
    except (OSError, ValueError):
        return False
    return False


async def _run_pipeline(args: CanvasCommand) -> None:
    # 在离线环境生效后导入 OCR 依赖；通用 LLM 和补缺在配置中显式关闭。
    from docrestore.ocr.engine_manager import EngineManager
    from docrestore.pipeline.config import (
        CanvasOCRConfig,
        LLMConfig,
        OCRConfig,
        PIIConfig,
        PipelineConfig,
    )
    from docrestore.pipeline.pipeline import Pipeline
    from docrestore.pipeline.scheduler import PipelineScheduler
    from docrestore.privacy.layout_review import (
        LayoutReviewResourceError,
        LayoutReviewSession,
        layout_review_scope,
    )

    source, output = _validate(args)
    loop = asyncio.get_running_loop()
    pipeline: Pipeline | None = None

    def wait_for_review(cancelled: threading.Event, count: int, retry: bool) -> bool:
        if not retry:
            if pipeline is None:
                raise LayoutReviewResourceError("无法释放 OCR 引擎")
            shutdown = asyncio.run_coroutine_threadsafe(pipeline.shutdown(), loop)
            try:
                shutdown.result(timeout=30)
            except Exception:  # noqa: BLE001 — 无法安全释放资源时终止复核会话
                shutdown.cancel()
                raise LayoutReviewResourceError("无法释放 OCR 引擎") from None
        return _wait_for_review(cancelled, count, retry)

    session = (LayoutReviewSession(
        "interactive", args.pii_review_session, waiter=wait_for_review,
    ) if args.pii_review_session else None)
    model_root = args.model_root.resolve(strict=True)
    ocr = OCRConfig(
        model="paddle-ocr/ppocr-v4", paddle_pipeline="vl", gpu_id=args.gpu_id,
        ocr_acceleration_profile="gpu_balanced", ocr_batch_size=1,
        # venv 通过调用路径定位 pyvenv.cfg，解开解释器软链会进入基础环境。
        paddle_python=str(args.paddle_python.absolute()),
        paddle_server_python=str(args.paddle_server_python.absolute()),
        paddle_server_host="127.0.0.1", paddle_server_port=args.server_port,
        paddle_server_model_dir=str(model_root / "PaddleOCR-VL-1.6"),
        paddle_vl_layout_model_dir=str(model_root / "PP-DocLayoutV3"),
    )
    config = PipelineConfig(
        ocr=ocr,
        canvas_ocr=CanvasOCRConfig(
            auto_correct=args.auto_correct, model_root=str(model_root),
            device=f"gpu:{args.gpu_id}" if args.preocr_device == "gpu" else "cpu",
        ),
        llm=LLMConfig(model="", enable_refine=False, enable_final_refine=False,
                      enable_gap_fill=False),
        pii=PIIConfig(enable=session is not None, redact_host=not args.keep_host_addresses),
    )
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    scheduler = PipelineScheduler()
    pipeline = Pipeline(config)
    pipeline.set_engine_manager(EngineManager(ocr, scheduler.gpu_lock))

    def progress(event: TaskProgress) -> None:
        stage = "文本合并（无 LLM）" if event.stage == "refine" else event.stage
        suffix = f": {event.current}/{event.total}" if event.total > 0 else "..."
        print(f"{stage}{suffix}", flush=True)

    try:
        with layout_review_scope(session) if session is not None else nullcontext():
            results = await pipeline.process_tree(
                source, output, progress, gpu_lock=scheduler.gpu_lock,
            )
        failures = [result for result in results if result.error]
        for result in results:
            status = "失败" if result.error else "已完成"
            if session is not None:
                print(f"{status}；警告 {len(result.warnings)} 条")
            else:
                print(f"{status}: {result.doc_dir or '.'}；警告 {len(result.warnings)} 条")
        if failures:
            raise RuntimeError(f"{len(failures)} 篇文档处理失败，请检查任务输出")
        if session is not None and not session.applied:
            raise RuntimeError("本机复核会话未完成，不能交付")
        print("质量摘要位于各文档的 .quality_report.json；详细报告见其中 report_path。")
    finally:
        if session is not None:
            session.cancel()
        await pipeline.shutdown()


def main() -> None:
    asyncio.run(_run(_arguments()))


if __name__ == "__main__":
    main()
