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

"""测试配置和公共 fixture"""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from docrestore.api.routes import router, set_task_manager, ws_router
from docrestore.api.upload import (
    UploadRuntime,
    cleanup_all_sessions,
    upload_router,
)
from docrestore.ocr.base import OCR_RESULT_FILENAME
from docrestore.pipeline.config import PipelineConfig
from docrestore.pipeline.pipeline import Pipeline
from docrestore.pipeline.task_manager import TaskManager
from docrestore.privacy.ner_install import NERSetupManager

from .support.ocr_engine import FixtureOCREngine


@pytest.fixture
def explicit_unredacted_egress() -> Iterator[None]:
    """非隐私测试显式选择不脱敏；隐私闸口测试不使用此 fixture。"""
    from docrestore.llm.egress_gate import CloudEgressPolicy, egress_scope

    with egress_scope(CloudEgressPolicy(pii_enabled=False)):
        yield


@pytest.fixture
def stub_canvas_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离只验证归并、脱敏或调度的合成用例；画布契约另由整链测试执行。"""
    import hashlib
    import json
    import shutil
    from unittest.mock import Mock

    from docrestore.pipeline import canvas_ocr

    async def prepare(
        images: list[Path], output: Path, *args: object, **kwargs: object,
    ) -> canvas_ocr.CanvasRun:
        run = output / ".ppvl_runs" / "synthetic"
        preocr = run / "preocr"
        preocr.mkdir(parents=True, exist_ok=True)
        hashes = {
            image: hashlib.sha256(image.read_bytes()).hexdigest() for image in images
        }
        manifest = {"pages": [
            {"source": str(image), "content_box": None, "preprocess_image": image.name,
             "canvas_to_source": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}
            for image in images
        ]}
        for image in images:
            shutil.copyfile(image, preocr / image.name)
        (preocr / "manifest.json").write_text(json.dumps(manifest))
        return canvas_ocr.CanvasRun(
            images[0].parent, preocr, run / "review", {p: p for p in images}, hashes,
        )

    async def audit(
        run: canvas_ocr.CanvasRun, output: Path, config: object,
    ) -> canvas_ocr.CanvasReview:
        report = run.review / "summary.md"
        report.parent.mkdir(exist_ok=True)
        report.write_text("合成核验结果")
        return canvas_ocr.CanvasReview(report.resolve(), 0, 0, 0, 0, 0, 0)

    monkeypatch.setattr(canvas_ocr, "prepare_canvas", prepare)
    monkeypatch.setattr(canvas_ocr, "correct_canvas_page", Mock(return_value=None))
    monkeypatch.setattr(canvas_ocr, "audit_canvas", audit)

#: 无 OCR fixture 数据（无 GPU 生成、也未入库 _OCR 目录）时 require_ocr_data 的统一
#: skip 理由。单一真相源：session 级统计钩子据此识别并计数（避免字符串漂移），
#: 在门禁环境醒目呈现"这些用例零执行"，消除 CI 全绿的安全错觉（#24）。
OCR_DATA_SKIP_REASON = "无 OCR 数据（无 GPU 或无图片）"

# 测试数据根目录
TEST_IMAGES_ROOT = Path(__file__).parent.parent / "test_images"

# 支持的图片后缀（大小写不敏感）
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


@dataclass(frozen=True)
class WsTestEnv:
    """WebSocket 测试环境。"""

    client: TestClient
    manager: TaskManager


def get_test_image_path(directory: Path, stem: str) -> Path:
    """根据 stem 找到实际存在的图片路径。

    说明：Linux/macOS（默认）文件系统大小写敏感，`1.jpg` 与 `1.JPG`
    是两个不同的文件名。历史测试用例里大量使用 `.JPG`，因此这里做
    一层兼容：按常见后缀顺序尝试，返回第一个存在的文件。
    """
    priority = {".JPG": 0, ".jpg": 1, ".jpeg": 2, ".png": 3}
    candidates = [p for p in _find_test_images(directory) if p.stem == stem]
    if candidates:
        return min(candidates, key=lambda p: priority.get(p.suffix, len(priority)))

    raise FileNotFoundError(
        f"测试图片不存在：stem={stem!r}, directory={directory}"
    )


def _find_test_image_dir() -> Path | None:
    """找到 test_images/ 下第一个含图片的目录。

    兼容两种布局：
    1) test_images/<子目录>/*.jpg
    2) test_images/*.jpg（根目录直接放图片）

    说明：为保持历史行为，优先选择“子目录”中的第一组图片；
    若子目录均无图片，再回退到根目录。
    """
    if not TEST_IMAGES_ROOT.exists():
        return None

    # 优先：test_images/ 下的子目录
    for sub in sorted(TEST_IMAGES_ROOT.iterdir()):
        if sub.is_dir():
            images = [
                p
                for p in sub.iterdir()
                if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES
            ]
            if images:
                return sub

    # 回退：test_images/ 根目录直接放图片
    root_images = [
        p
        for p in TEST_IMAGES_ROOT.iterdir()
        if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES
    ]
    if root_images:
        return TEST_IMAGES_ROOT

    return None


def _find_test_images(directory: Path) -> list[Path]:
    """扫描目录下所有图片，排序返回"""
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES
    )


def _get_test_stems(directory: Path | None) -> list[str]:
    """从图片文件名提取 stem 列表"""
    if directory is None:
        return []
    return [p.stem for p in _find_test_images(directory)]


def _has_gpu() -> bool:
    """检查是否有可用 GPU"""
    try:
        import torch

        return bool(torch.cuda.is_available())
    except ImportError:
        return False


def _has_model() -> bool:
    """检查模型是否可加载（vllm 可 import 且 vendor 路径存在）"""
    try:
        import vllm  # noqa: F401
    except ImportError:
        return False
    try:
        root = Path(__file__).resolve().parent.parent
        vendor_code_dir = (
            root
            / "vendor"
            / "DeepSeek-OCR-2"
            / "DeepSeek-OCR2-master"
            / "DeepSeek-OCR2-vllm"
        )
        return vendor_code_dir.exists()
    except Exception:
        return False


# 模块级常量，供各测试文件 import
TEST_IMAGE_DIR = _find_test_image_dir()
TEST_STEMS = _get_test_stems(TEST_IMAGE_DIR)


def _has_ocr_data(
    directory: Path | None, stems: list[str], count: int = 4
) -> bool:
    """检查前 count 个 stem 的 OCR 目录是否都存在"""
    if not directory or not stems:
        return False
    return all(
        (directory / f"{s}_OCR" / OCR_RESULT_FILENAME).exists()
        for s in stems[:count]
    )


def prepare_work_dir(
    tmp_path: Path,
    require_ocr_data: Path,
    *,
    count: int = 4,
    copy_real_images: bool = False,
) -> Path:
    """准备测试工作目录。"""
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    output_dir.mkdir()

    stems = TEST_STEMS[:count]
    for stem in stems:
        src = require_ocr_data / f"{stem}_OCR"
        if src.exists():
            shutil.copytree(src, output_dir / f"{stem}_OCR")

        if copy_real_images:
            real_img = get_test_image_path(require_ocr_data, stem)
            shutil.copy2(real_img, input_dir / real_img.name)
        else:
            (input_dir / f"{stem}.JPG").write_bytes(b"fake")

    return tmp_path


async def wait_task_done(
    client: AsyncClient,
    task_id: str,
    *,
    max_attempts: int = 200,
    interval_seconds: float = 0.05,
) -> None:
    """轮询等待任务进入终态。"""
    for _ in range(max_attempts):
        resp = await client.get(f"/api/v1/tasks/{task_id}")
        assert resp.status_code == 200
        status = resp.json()["status"]
        if status in ("completed", "failed"):
            return
        await asyncio.sleep(interval_seconds)

    raise AssertionError("任务未在预期时间内结束")


@pytest.fixture
def test_images_dir() -> Path | None:
    """测试图片目录"""
    return TEST_IMAGE_DIR


@pytest.fixture
def sample_ocr_dir() -> Path | None:
    """样例 OCR 输出目录（第一个 stem 的 _OCR 目录）"""
    if TEST_IMAGE_DIR and TEST_STEMS:
        d = TEST_IMAGE_DIR / f"{TEST_STEMS[0]}_OCR"
        if d.exists():
            return d
    return None


@pytest.fixture(scope="session")
async def ocr_data_dir() -> Path | None:
    """session 级 fixture：有 GPU 时自动跑 OCR 生成测试数据"""
    img_dir = _find_test_image_dir()
    if img_dir is None:
        return None

    images = _find_test_images(img_dir)[:4]  # 只取前 4 张
    stems = [p.stem for p in images]

    # 幂等：已有 OCR 数据则跳过
    all_exist = all(
        (img_dir / f"{s}_OCR" / OCR_RESULT_FILENAME).exists()
        for s in stems
    )
    if all_exist:
        return img_dir

    # 无 GPU 或无模型则放弃
    if not _has_gpu() or not _has_model():
        return None

    # 跑 OCR
    from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
    from docrestore.pipeline.config import OCRConfig

    engine = DeepSeekOCR2Engine(OCRConfig())
    await engine.initialize()
    try:
        await engine.ocr_batch(images, img_dir)
    finally:
        await engine.shutdown()

    return img_dir


@pytest.fixture
def require_ocr_data(
    ocr_data_dir: Path | None,
) -> Path:
    """依赖 ocr_data_dir，无数据时 skip"""
    if ocr_data_dir is None:
        pytest.skip(OCR_DATA_SKIP_REASON)
    return ocr_data_dir


@pytest.fixture
def work_dir(tmp_path: Path, require_ocr_data: Path) -> Path:
    """准备 API/WS 测试使用的工作目录。"""
    return prepare_work_dir(tmp_path, require_ocr_data, count=4)


@pytest.fixture
def pipeline_work_dir(tmp_path: Path, require_ocr_data: Path) -> Path:
    """准备 Pipeline 测试使用的工作目录（复制真实图片）。"""
    return prepare_work_dir(
        tmp_path,
        require_ocr_data,
        count=4,
        copy_real_images=True,
    )


@pytest.fixture
async def api_client() -> AsyncIterator[AsyncClient]:
    """创建 API 测试客户端，手动初始化 Pipeline + TaskManager。"""
    config = PipelineConfig()
    pipeline = Pipeline(config)
    engine = FixtureOCREngine()
    pipeline.set_ocr_engine(engine)
    await pipeline.initialize()

    manager = TaskManager(pipeline)
    set_task_manager(manager)

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.include_router(upload_router, prefix="/api/v1")
    app.state.ner_setup = NERSetupManager()
    upload_runtime = UploadRuntime(manager.storage)
    app.state.upload_runtime = upload_runtime

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        yield ac

    await manager.shutdown()
    await cleanup_all_sessions(upload_runtime)
    await app.state.ner_setup.shutdown()
    await pipeline.shutdown()
    set_task_manager(None)


@pytest.fixture
def ws_env() -> Iterator[WsTestEnv]:
    """创建 WebSocket 测试环境：手动初始化 Pipeline + TaskManager。"""
    config = PipelineConfig()
    pipeline = Pipeline(config)
    engine = FixtureOCREngine()
    pipeline.set_ocr_engine(engine)
    asyncio.run(pipeline.initialize())

    manager = TaskManager(pipeline)
    set_task_manager(manager)

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.include_router(upload_router, prefix="/api/v1")
    app.include_router(ws_router, prefix="/api/v1")
    app.state.upload_runtime = UploadRuntime(manager.storage)

    with TestClient(app) as tc:
        yield WsTestEnv(client=tc, manager=manager)

    asyncio.run(pipeline.shutdown())
    set_task_manager(None)


# ── OCR fixture 数据缺失的 skip 统计与告警（#24）──────────────────────────
#
# 19 条依赖 require_ocr_data 的测试（WS 进度契约 / assets 路径穿越安全断言 /
# pipeline e2e / routes / integration）在无 GPU、且未入库 _OCR fixture 的门禁环境
# 永久 skip。裸 pytest 只汇总"47 skipped"，这些安全/契约/e2e 断言零执行却被 CI
# 全绿掩盖。下面的钩子把这类 skip 单独计数、在终端摘要醒目呈现受影响用例，并可
# 选地对数量设上限告警（DOCRESTORE_OCR_SKIP_MAX），防止零覆盖面在无人察觉中扩大。

#: 本 session 内因缺 OCR fixture 数据被 skip 的用例 nodeid（去重）
_ocr_skipped_nodeids: set[str] = set()

#: 数量上限告警的环境变量名：设为整数 N 覆盖默认基线。
OCR_SKIP_MAX_ENV = "DOCRESTORE_OCR_SKIP_MAX"

#: 当前无 GPU 门禁环境下该类 skip 的基线数量（本地 + CI 默认启用硬告警）。
#: 若此类 skip 数 > 基线则判定 session 失败——迫使"新增缺 OCR fixture 用例导致零
#: 覆盖面扩大"在提交时暴露，而非悄悄合入。GPU 环境这些用例真实执行、count=0 不触发。
#: 需新增此类用例时，补 fixture 让其可跑、或显式上调本基线（可见的确认动作）。
OCR_SKIP_BASELINE = 19


def _skip_reason_text(report: pytest.TestReport) -> str:
    """从 skipped 报告提取 skip 理由（longrepr 为 (path, lineno, reason) 三元组）。"""
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


def _ocr_skip_cap() -> int:
    """OCR fixture skip 数量上限：DOCRESTORE_OCR_SKIP_MAX 覆盖，否则用基线。

    环境变量非法（非整数）时回退基线，保证硬告警始终生效、不被误配悄悄关掉。
    """
    raw = os.environ.get(OCR_SKIP_MAX_ENV)
    if raw is None:
        return OCR_SKIP_BASELINE
    try:
        return int(raw)
    except ValueError:
        return OCR_SKIP_BASELINE


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """收集因缺 OCR fixture 数据而 skip 的用例（按 nodeid 去重，#24）。"""
    if report.skipped and OCR_DATA_SKIP_REASON in _skip_reason_text(report):
        _ocr_skipped_nodeids.add(report.nodeid)


def pytest_sessionfinish(session: pytest.Session) -> None:
    """OCR fixture skip 数超过基线上限时判定 session 失败（#24 数量告警）。"""
    count = len(_ocr_skipped_nodeids)
    if count > _ocr_skip_cap() and session.exitstatus == 0:
        # 仅在原本全绿时转红，不覆盖已有失败态
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter: object) -> None:
    """终端摘要醒目呈现 OCR fixture skip 数、受影响用例与上限告警（#24）。"""
    count = len(_ocr_skipped_nodeids)
    if count == 0:
        return
    write_sep = getattr(terminalreporter, "write_sep", None)
    write_line = getattr(terminalreporter, "write_line", None)
    if not callable(write_sep) or not callable(write_line):
        return
    write_sep(
        "=", f"OCR fixture 数据缺失：{count} 条测试零执行（#24）",
        red=True, bold=True,
    )
    write_line(f"⚠️  skip 理由：{OCR_DATA_SKIP_REASON}")
    write_line(
        "    覆盖 WS 进度契约 / assets 路径穿越安全断言 / pipeline e2e / routes /"
        " integration，",
    )
    write_line(
        "    在无 GPU、未入库 _OCR fixture 的门禁环境零执行——"
        "CI 全绿不代表这些路径已验证。",
    )
    for nodeid in sorted(_ocr_skipped_nodeids):
        write_line(f"      - {nodeid}")
    cap = _ocr_skip_cap()
    if count > cap:
        write_line(
            f"❌ 超过基线上限 {cap}（{OCR_SKIP_MAX_ENV} 或 OCR_SKIP_BASELINE）："
            "新增缺 OCR fixture 的用例，零覆盖面在扩大——"
            "请补 fixture 让其可跑，或显式上调基线确认。",
        )
    else:
        write_line(f"    数量告警：{count}/{cap}（基线内，未扩大零覆盖面）。")
