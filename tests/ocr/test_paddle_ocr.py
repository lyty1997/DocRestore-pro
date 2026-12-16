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

"""PaddleOCREngine 单元测试（mock subprocess）"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import hashlib
import json
import logging
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from docrestore.models import LayoutRegion, PageOCR, TextLine
from docrestore.ocr.base import OCR_RESULT_FILENAME
from docrestore.ocr.paddle_ocr import PaddleOCREngine
from docrestore.pipeline.config import OCRConfig
from docrestore.supervisor.base import ProcessTerminationError
from tests.ocr.conftest import SpySupervisor, make_supervised_process

_TEST_GEOMETRY_FINGERPRINT = "a" * 64
_TEST_RUNTIME_VERSIONS = {
    "paddleocr": "3.7.0",
    "paddlex": "3.7.2",
    "paddlepaddle": "3.3.0",
}


class _RecordingLifecycleObserver:
    """记录 Paddle worker 内部重启边界。"""

    def __init__(self, *, fail_notification: bool = False) -> None:
        self.events: list[object] = []
        self._fail_notification = fail_notification

    def on_switch_starting(self) -> None:
        self.events.append("starting")

    def on_switch_ready(self, runtime_versions: Mapping[str, str]) -> None:
        self.events.append(("ready", dict(runtime_versions)))

    def on_switch_failed(self) -> None:
        self.events.append("failed")
        if self._fail_notification:
            raise RuntimeError("observer-sensitive-failure")


def _geometry_init_response(**extra: object) -> dict[str, object]:
    """构造带完整几何版本握手的 worker 初始化响应。"""
    return {
        "ok": True,
        "geometry_cache_fingerprint": _TEST_GEOMETRY_FINGERPRINT,
        "runtime_versions": _TEST_RUNTIME_VERSIONS,
        **extra,
    }


def _write_geometry_manifest(
    *,
    ocr_dir: Path,
    input_path: Path,
    result_text: str,
    image_size: tuple[int, int],
    coordinates: list[dict[str, object]],
    coordinate_space: str,
    coordinate_image: Path | None = None,
    fingerprint: str = _TEST_GEOMETRY_FINGERPRINT,
    crops: dict[str, str] | None = None,
) -> None:
    """写入测试用 v6 geometry manifest，并绑定正文与实际 OCR 输入。"""
    result_path = ocr_dir / OCR_RESULT_FILENAME
    result_path.write_text(result_text, encoding="utf-8")
    payload: dict[str, object] = {
        "schema_version": 6,
        "coordinate_space": coordinate_space,
        "image_size": list(image_size),
        "input_sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
        "fingerprint": fingerprint,
        "result_sha256": hashlib.sha256(result_path.read_bytes()).hexdigest(),
        "coordinates": coordinates,
    }
    if crops is not None:
        payload["crop_sha256"] = crops
    if coordinate_image is not None:
        payload["coordinate_image"] = coordinate_image.name
        payload["coordinate_image_sha256"] = hashlib.sha256(
            coordinate_image.read_bytes(),
        ).hexdigest()
    (ocr_dir / "coordinates.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


def _write_basic_manifest(
    *,
    ocr_dir: Path,
    input_path: Path,
    image_size: tuple[int, int],
    fingerprint: str = _TEST_GEOMETRY_FINGERPRINT,
) -> None:
    """为现有 result/text_lines 写测试用 basic 权威缓存清单。"""
    result_path = ocr_dir / OCR_RESULT_FILENAME
    text_lines_path = ocr_dir / "text_lines.jsonl"
    payload = {
        "schema_version": 1,
        "image_size": list(image_size),
        "input_sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
        "fingerprint": fingerprint,
        "result_sha256": hashlib.sha256(result_path.read_bytes()).hexdigest(),
        "text_lines_sha256": (
            hashlib.sha256(text_lines_path.read_bytes()).hexdigest()
            if text_lines_path.is_file()
            else None
        ),
    }
    (ocr_dir / "basic_cache.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


@pytest.fixture
def paddle_config() -> OCRConfig:
    """PaddleOCR 配置。"""
    return OCRConfig(
        model="paddle-ocr/ppocr-v4",
        paddle_python="/fake/conda/bin/python",
        paddle_ocr_timeout=60,
    )


@pytest.mark.asyncio
async def test_production_worker_isolated_dies_with_parent_and_tracks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Paddle client worker 在 production 与 server 一样受 host 所有权约束。"""
    python_path = tmp_path / "python"
    python_path.write_text("", encoding="utf-8")
    worker = tmp_path / "worker.py"
    worker.write_text("", encoding="utf-8")
    proc = make_supervised_process(
        isolate_group=True,
        stdout=AsyncMock(),
        stderr=None,
    )
    supervisor = SpySupervisor(proc)
    config = OCRConfig(
        production_runtime=True,
        paddle_python=str(python_path),
        paddle_worker_script=str(worker),
    )
    engine = PaddleOCREngine(config, supervisor)

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)
    await engine._start_worker_process()  # noqa: SLF001

    call = supervisor.spawn_calls[0]
    assert call["isolate_group"] is True
    assert call["die_with_parent"] is True
    assert supervisor.tracked == [proc]
    assert call["argv"] == [
        str(python_path),
        "-B",
        "-I",
        str(worker),
    ]


@pytest.mark.asyncio
async def test_development_paddle_worker_keeps_single_process_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#46 只收紧 production，源码开发 worker 不改为独占组。"""
    python_path = tmp_path / "python"
    python_path.write_text("", encoding="utf-8")
    worker = tmp_path / "worker.py"
    worker.write_text("", encoding="utf-8")
    proc = make_supervised_process(
        isolate_group=False,
        stdout=AsyncMock(),
        stderr=None,
    )
    supervisor = SpySupervisor(proc)
    engine = PaddleOCREngine(
        OCRConfig(
            paddle_python=str(python_path),
            paddle_worker_script=str(worker),
        ),
        supervisor,
    )

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)
    await engine._start_worker_process()  # noqa: SLF001

    call = supervisor.spawn_calls[0]
    assert call["isolate_group"] is False
    assert call["die_with_parent"] is False
    assert supervisor.tracked == []


@pytest.mark.asyncio
async def test_unconfirmed_worker_keeps_handle_and_blocks_restart() -> None:
    """worker KILL 未确认时保留句柄，当前 engine 实例不得再 spawn。"""
    proc = make_supervised_process(isolate_group=True)
    supervisor = SpySupervisor(proc)
    supervisor.terminate_error = ProcessTerminationError(proc.pid)
    engine = PaddleOCREngine(
        OCRConfig(
            paddle_pipeline="basic",
            production_runtime=True,
        ),
        supervisor,
    )
    engine._process = proc  # noqa: SLF001
    engine._ready = True  # noqa: SLF001

    with pytest.raises(ProcessTerminationError) as caught:
        await engine.shutdown(force=True)

    assert caught.value.process_id == proc.pid
    assert engine._process is proc  # noqa: SLF001
    assert engine.termination_failure_process_id == proc.pid
    assert not engine.is_ready
    assert supervisor.untracked == []

    with pytest.raises(ProcessTerminationError):
        await engine._start_worker_process()  # noqa: SLF001
    assert supervisor.spawn_calls == []


@pytest.mark.asyncio
async def test_cancelled_graceful_shutdown_still_force_terminates_worker() -> None:
    """取消落在 graceful command 时仍用原句柄零宽限收口，再传播取消。"""
    proc = make_supervised_process(isolate_group=True)
    proc.raw.stdin = None
    supervisor = SpySupervisor(proc)
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"), supervisor)
    engine._process = proc  # noqa: SLF001
    engine._ready = True  # noqa: SLF001
    graceful = AsyncMock(side_effect=asyncio.CancelledError())
    engine._send_graceful_shutdown_command = graceful  # type: ignore[method-assign]

    with pytest.raises(asyncio.CancelledError):
        await engine.shutdown()

    graceful.assert_awaited_once()
    assert supervisor.terminated == [(proc, 0.0)]
    assert engine.managed_process_id is None
    assert engine.termination_failure_process_id is None


@pytest.mark.asyncio
async def test_cancelled_worker_confirmation_failure_keeps_handle_and_latch() -> None:
    """terminate 被取消且二次确认失败时优先传播取消，但保留所有权。"""
    proc = make_supervised_process(isolate_group=True)
    proc.raw.stdin = None
    supervisor = SpySupervisor(proc)
    terminate = AsyncMock(
        side_effect=[
            asyncio.CancelledError(),
            ProcessTerminationError(proc.pid),
        ],
    )
    supervisor.terminate_tree = terminate  # type: ignore[method-assign]
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"), supervisor)
    engine._process = proc  # noqa: SLF001
    engine._ready = True  # noqa: SLF001

    with pytest.raises(asyncio.CancelledError):
        await engine.shutdown(force=True)

    assert terminate.await_count == 2
    assert engine.managed_process_id == proc.pid
    assert engine.termination_failure_process_id == proc.pid


class MockProcess:
    """模拟 asyncio.subprocess.Process。"""

    def __init__(self) -> None:
        # supervisor 的终止路径要读 pid（日志与非独占进程组判定都用它）
        self.pid = 12345
        # stdin: write/close 是同步方法，drain/wait_closed 是异步方法
        self.stdin = MagicMock()
        self.stdin.drain = AsyncMock()
        self.stdin.wait_closed = AsyncMock()
        self.stdout = AsyncMock()
        self.stderr = AsyncMock()
        # drain task 会立刻 readline → 返回 b"" 表示 EOF，干净退出
        self.stderr.readline = AsyncMock(return_value=b"")
        self.returncode: int | None = None
        self._responses: list[dict[str, object]] = []
        self._terminated = False
        self._killed = False

    def set_responses(
        self, responses: list[dict[str, object]]
    ) -> None:
        """设置预定义的响应队列。"""
        self._responses = responses

    async def wait(self) -> int:
        """等待进程结束。"""
        self.returncode = 0
        return 0

    def terminate(self) -> None:
        """终止进程。"""
        self.returncode = -15
        self._terminated = True

    def kill(self) -> None:
        """强制杀死进程。"""
        self.returncode = -9
        self._killed = True


@pytest.fixture
def mock_process() -> MockProcess:
    """创建 mock 进程。"""
    proc = MockProcess()

    # 模拟 stdout.readline() 返回 JSON 响应
    async def readline() -> bytes:
        if proc._responses:
            resp = dict(proc._responses.pop(0))
            if proc.stdin.write.call_args_list:
                request = json.loads(
                    proc.stdin.write.call_args_list[-1].args[0].decode(
                        "utf-8",
                    ),
                )
                if (
                    request.get("cmd") == "initialize"
                    and resp.get("ok")
                    and "geometry_cache_fingerprint" not in resp
                ):
                    resp["geometry_cache_fingerprint"] = (
                        _TEST_GEOMETRY_FINGERPRINT
                    )
                    resp["runtime_versions"] = _TEST_RUNTIME_VERSIONS
            line = json.dumps(resp) + "\n"
            return line.encode("utf-8")
        return b""

    proc.stdout.readline = readline
    return proc


@pytest.fixture(autouse=True)
def inline_asyncio_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """本文件不验证线程调度，统一内联同步辅助函数以确保事件循环可退出。"""

    async def run_in_place(
        func: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        assert callable(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", run_in_place)


def test_cpu_profile_hides_cuda_and_requests_cpu_device() -> None:
    """CPU profile 不只隐藏 CUDA，还必须显式请求 PaddleOCR CPU 设备。"""
    config = OCRConfig(
        model="paddle-ocr/ppocr-v4",
        paddle_pipeline="basic",
        resolved_ocr_acceleration_profile="cpu",
        ocr_cpu_threads=8,
    )

    engine = PaddleOCREngine(config)

    env = engine._build_subprocess_env()
    init_cmd = engine._build_init_cmd()

    assert env["CUDA_VISIBLE_DEVICES"] == ""
    assert init_cmd["pipeline"] == "basic"
    assert init_cmd["basic_text_det_model"] == "PP-OCRv6_medium_det"
    assert init_cmd["basic_text_rec_model"] == "PP-OCRv6_medium_rec"
    assert init_cmd["device"] == "cpu"
    assert init_cmd["cpu_threads"] == 8
    assert init_cmd["paddle_use_doc_unwarping"] is False


def test_structure_profile_passes_sweetspot_models_on_cpu() -> None:
    """cpu_structure：init 命令走 structure pipeline + CPU 设备，透传甜点模型档。"""
    config = OCRConfig(
        model="paddle-ocr/ppocr-v4",
        paddle_pipeline="structure",
        resolved_ocr_acceleration_profile="cpu_structure",
        ocr_cpu_threads=6,
    )

    engine = PaddleOCREngine(config)

    env = engine._build_subprocess_env()
    init_cmd = engine._build_init_cmd()

    assert env["CUDA_VISIBLE_DEVICES"] == ""
    assert init_cmd["pipeline"] == "structure"
    assert init_cmd["device"] == "cpu"
    assert init_cmd["cpu_threads"] == 6
    assert init_cmd["structure_layout_model"] == "PP-DocLayout_plus-L"
    assert init_cmd["structure_text_det_model"] == "PP-OCRv6_medium_det"
    assert init_cmd["structure_text_rec_model"] == "PP-OCRv6_medium_rec"
    assert init_cmd["structure_text_det_thresh"] == 0.4
    assert init_cmd["structure_text_det_box_thresh"] == 0.3
    assert init_cmd["structure_text_det_unclip_ratio"] == 1.1
    assert init_cmd["structure_text_det_limit_side_len"] == 3072
    assert init_cmd["structure_text_det_limit_type"] == "max"
    assert isinstance(init_cmd["geometry_cache_fingerprint"], str)
    assert len(init_cmd["geometry_cache_fingerprint"]) == 64
    assert init_cmd["paddle_use_doc_unwarping"] is False
    # structure 不复用 vl 的 server 透传字段。
    assert "server_url" not in init_cmd
    assert "pipeline_version" not in init_cmd


def test_production_init_binds_complete_paddle_profile() -> None:
    """production worker 初始化只能接收已验证 profile 的显式模型槽位。"""
    config = OCRConfig(
        model="paddle-ocr/docrestore-paddle-suite",
        production_runtime=True,
        paddle_profile_path="/release/share/docrestore/paddle-runtime.json",
        paddle_profile_id="docrestore-paddle-suite",
        paddle_profile_revision="paddleocr-3.7.0-v2",
        paddle_profile_manifest_digest="a" * 64,
        paddle_server_model_name="PaddleOCR-VL-1.6-0.9B",
        paddle_server_model_dir="/release/models/vl-recognition",
        paddle_basic_text_det_model="detector",
        paddle_basic_text_det_model_dir="/release/models/detector",
        paddle_basic_text_rec_model="recognizer",
        paddle_basic_text_rec_model_dir="/release/models/recognizer",
        paddle_structure_layout_model_dir="/release/models/structure-layout",
        paddle_structure_text_det_model_dir="/release/models/detector",
        paddle_structure_text_rec_model_dir="/release/models/recognizer",
        paddle_vl_layout_model="vl-layout",
        paddle_vl_layout_model_dir="/release/models/vl-layout",
        paddle_doc_unwarping_model="uvdoc",
        paddle_doc_unwarping_model_dir="/release/models/uvdoc",
    )

    engine = PaddleOCREngine(config)
    init_cmd = engine._build_init_cmd()
    environment = engine._build_subprocess_env()

    assert init_cmd["profile_id"] == "docrestore-paddle-suite"
    assert init_cmd["profile_revision"] == "paddleocr-3.7.0-v2"
    assert init_cmd["profile_manifest_digest"] == "a" * 64
    assert init_cmd["server_model_name"] == "PaddleOCR-VL-1.6-0.9B"
    assert init_cmd["pipeline_version"] == "v1.6"
    assert init_cmd["server_model_dir"] == "/release/models/vl-recognition"
    assert init_cmd["basic_text_det_model_dir"] == "/release/models/detector"
    assert init_cmd["structure_text_rec_model_dir"] == (
        "/release/models/recognizer"
    )
    assert init_cmd["vl_layout_model_dir"] == "/release/models/vl-layout"
    assert init_cmd["doc_unwarping_model_dir"] == "/release/models/uvdoc"
    assert environment["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] == "True"
    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["TRANSFORMERS_OFFLINE"] == "1"


def test_production_worker_environment_drops_host_secrets_and_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 只继承固定 roots/locale，不接收 token、代理或编译器注入。"""
    contaminated = {
        "DOCRESTORE_API_TOKEN": "fixture-token",
        "OPENAI_API_KEY": "fixture-provider-key",
        "HTTP_PROXY": "http://user:secret@proxy.invalid",
        "HTTPS_PROXY": "http://user:secret@proxy.invalid",
        "ALL_PROXY": "socks5://user:secret@proxy.invalid",
        "CC": "/fixture/cc",
        "CXX": "/fixture/cxx",
        "PYTHONPATH": "/fixture/python",
        "CONDA_PREFIX": "/fixture/conda",
        "LD_PRELOAD": "/fixture/libinject.so",
    }
    for name, value in contaminated.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PATH", "/fixture/bin")
    monkeypatch.setenv("NO_PROXY", "internal.customer.invalid")
    monkeypatch.setenv("DOCRESTORE_CACHE_ROOT", "/runtime/cache")
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setenv("VLLM_NO_USAGE_STATS", "0")
    engine = PaddleOCREngine(
        OCRConfig(
            model="paddle-ocr/docrestore-paddle-suite",
            production_runtime=True,
            gpu_id="2",
        ),
    )

    environment = engine._build_subprocess_env()

    assert not contaminated.keys() & environment.keys()
    assert environment["PATH"] == "/usr/bin:/bin:/usr/sbin"
    assert environment["NO_PROXY"] == "localhost,127.0.0.1,::1"
    assert environment["no_proxy"] == "localhost,127.0.0.1,::1"
    assert environment["DOCRESTORE_CACHE_ROOT"] == "/runtime/cache"
    assert environment["LANG"] == "C.UTF-8"
    assert environment["CUDA_VISIBLE_DEVICES"] == "2"
    assert environment["VLLM_NO_USAGE_STATS"] == "1"


@pytest.mark.asyncio
async def test_initialize_success(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """测试初始化成功。"""
    mock_process.set_responses([{"ok": True}])

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    async def run_in_place(func: object, *args: object) -> object:
        assert callable(func)
        return func(*args)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
        patch("asyncio.to_thread", side_effect=run_in_place),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()
        try:
            assert engine.is_ready
            # 验证发送了 initialize 命令
            mock_process.stdin.write.assert_called_once()
            call_args = mock_process.stdin.write.call_args[0][0]
            cmd = json.loads(call_args.decode("utf-8"))
            assert cmd["cmd"] == "initialize"
        finally:
            await engine.shutdown(force=True)


@pytest.mark.asyncio
async def test_initialize_worker_error(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """测试 worker 初始化失败。"""
    mock_process.set_responses([
        {"ok": False, "error": "模型加载失败"}
    ])

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    async def run_in_place(func: object, *args: object) -> object:
        assert callable(func)
        return func(*args)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
        patch("asyncio.to_thread", side_effect=run_in_place),
    ):
        engine = PaddleOCREngine(paddle_config)
        with pytest.raises(RuntimeError, match="模型加载失败"):
            await engine.initialize()

    assert mock_process._terminated is True
    assert engine.is_ready is False


@pytest.mark.asyncio
async def test_structure_init_failure_fails_loud_without_basic_fallback(
    mock_process: MockProcess,
) -> None:
    """structure 初始化失败必须暴露，不能伪装成无 bbox 的 basic 成功。"""
    config = OCRConfig(
        model="paddle-ocr/ppocr-v4",
        paddle_python="/fake/conda/bin/python",
        paddle_pipeline="structure",
        resolved_ocr_acceleration_profile="cpu_structure",
        paddle_ocr_timeout=60,
    )
    mock_process.set_responses([
        {"ok": False, "error": "大版面模型加载失败"},
    ])

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == config.paddle_python:
            return True
        return original_exists(path_self)

    async def run_in_place(func: object, *args: object) -> object:
        assert callable(func)
        return func(*args)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
        patch("asyncio.to_thread", side_effect=run_in_place),
    ):
        engine = PaddleOCREngine(config)
        with pytest.raises(RuntimeError, match="大版面模型加载失败"):
            await engine.initialize()

    assert engine.is_ready is False
    assert engine._config.paddle_pipeline == "structure"
    assert mock_process._terminated is True
    init_cmds = [
        json.loads(call.args[0].decode("utf-8"))
        for call in mock_process.stdin.write.call_args_list
        if json.loads(call.args[0].decode("utf-8")).get("cmd") == "initialize"
    ]
    assert [c["pipeline"] for c in init_cmds] == ["structure"]


@pytest.mark.asyncio
async def test_structure_invalid_geometry_handshake_fails_loud(
    mock_process: MockProcess,
) -> None:
    """几何握手漂移不得触发 basic fallback 或留下半初始化 worker。"""
    config = OCRConfig(
        paddle_python="/fake/conda/bin/python",
        paddle_pipeline="structure",
    )
    mock_process.set_responses([{
        "ok": True,
        "geometry_cache_fingerprint": "invalid",
        "runtime_versions": _TEST_RUNTIME_VERSIONS,
    }])

    with (
        patch.object(Path, "exists", return_value=True),
        patch("asyncio.create_subprocess_exec", return_value=mock_process),
    ):
        engine = PaddleOCREngine(config)
        with pytest.raises(RuntimeError, match="OCR 缓存运行时指纹握手"):
            await engine.initialize()

    init_cmds = [
        payload for payload in _sent_payloads(mock_process)
        if payload["cmd"] == "initialize"
    ]
    assert len(init_cmds) == 1
    assert init_cmds[0]["pipeline"] == "structure"
    assert mock_process._terminated is True
    assert engine.is_ready is False


@pytest.mark.asyncio
async def test_structure_unwarping_init_failure_does_not_degrade(
    mock_process: MockProcess,
) -> None:
    """显式要求 UVDoc 时 structure 初始化失败不得悄悄降为 basic。"""
    config = OCRConfig(
        paddle_python="/fake/conda/bin/python",
        paddle_pipeline="structure",
        paddle_use_doc_unwarping=True,
    )
    mock_process.set_responses([
        {"ok": False, "error": "UVDoc 模型加载失败"},
    ])

    async def run_in_place(func: object, *args: object) -> object:
        assert callable(func)
        return func(*args)

    with (
        patch.object(Path, "exists", return_value=True),
        patch("asyncio.create_subprocess_exec", return_value=mock_process),
        patch("asyncio.to_thread", side_effect=run_in_place),
    ):
        engine = PaddleOCREngine(config)
        with pytest.raises(RuntimeError, match="UVDoc 模型加载失败"):
            await engine.initialize()

    init_cmds = [
        payload for payload in _sent_payloads(mock_process)
        if payload["cmd"] == "initialize"
    ]
    assert len(init_cmds) == 1
    assert init_cmds[0]["pipeline"] == "structure"
    assert init_cmds[0]["paddle_use_doc_unwarping"] is True
    assert mock_process._terminated is True
    assert engine.is_ready is False


@pytest.mark.asyncio
async def test_basic_unwarping_fails_before_worker_start() -> None:
    """basic + 去畸变是非法组合，不能启动子进程后再猜测降级。"""
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="basic",
        paddle_use_doc_unwarping=True,
    ))

    with patch("asyncio.create_subprocess_exec") as create_process:
        with pytest.raises(RuntimeError, match="basic pipeline"):
            await engine.initialize()

    create_process.assert_not_called()


@pytest.mark.asyncio
async def test_geometry_handshake_uses_raw_config_fingerprint_on_restart() -> None:
    """重启继续发送原始配置指纹，不能把最终指纹再哈希一遍。"""
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="structure"))
    raw_fingerprint = engine._geometry_config_fingerprint()
    responses = [
        {
            "ok": True,
            "geometry_cache_fingerprint": _TEST_GEOMETRY_FINGERPRINT,
            "runtime_versions": _TEST_RUNTIME_VERSIONS,
        },
        {
            "ok": True,
            "geometry_cache_fingerprint": _TEST_GEOMETRY_FINGERPRINT,
            "runtime_versions": _TEST_RUNTIME_VERSIONS,
        },
    ]
    with patch.object(
        engine,
        "_send_command",
        AsyncMock(side_effect=responses),
    ):
        first_cmd = engine._build_init_cmd()
        await engine._send_init_command(first_cmd, None)
        first_final = engine._geometry_cache_fingerprint()
        second_cmd = engine._build_init_cmd()
        await engine._send_init_command(second_cmd, None)

    assert first_cmd["geometry_cache_fingerprint"] == raw_fingerprint
    assert second_cmd["geometry_cache_fingerprint"] == raw_fingerprint
    assert first_final == _TEST_GEOMETRY_FINGERPRINT
    assert engine._geometry_cache_fingerprint() == first_final


def test_geometry_config_fingerprint_contains_unwarping_policy() -> None:
    """首遍 UVDoc 策略变化必须使几何缓存失效。"""
    disabled = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure",
        paddle_use_doc_unwarping=False,
    ))
    enabled = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure",
        paddle_use_doc_unwarping=True,
    ))

    assert (
        disabled._geometry_config_fingerprint()
        != enabled._geometry_config_fingerprint()
    )


def test_geometry_config_fingerprint_tracks_basic_model_names() -> None:
    """basic 模型名变化必须使缓存指纹失效。"""
    default_v6 = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"))
    small_v6 = PaddleOCREngine(OCRConfig(
        paddle_pipeline="basic",
        paddle_basic_text_det_model="PP-OCRv6_small_det",
        paddle_basic_text_rec_model="PP-OCRv6_small_rec",
    ))
    legacy_v5 = PaddleOCREngine(OCRConfig(
        paddle_pipeline="basic",
        paddle_basic_text_det_model="PP-OCRv5_server_det",
        paddle_basic_text_rec_model="PP-OCRv5_server_rec",
    ))

    assert (
        default_v6._geometry_config_fingerprint()
        != small_v6._geometry_config_fingerprint()
    )
    assert (
        default_v6._geometry_config_fingerprint()
        != legacy_v5._geometry_config_fingerprint()
    )


@pytest.mark.asyncio
async def test_ocr_success(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
    tmp_path: Path,
) -> None:
    """测试 OCR 成功。"""
    from PIL import Image

    ocr_dir = tmp_path / "test_OCR"
    ocr_dir.mkdir()
    coordinate_image_path = ocr_dir / "coordinate_image.png"
    Image.new("RGB", (320, 240), "white").save(coordinate_image_path)
    raw_text = "# 标题\n\n![](images/0.jpg)"
    (ocr_dir / "images").mkdir()
    (ocr_dir / "images/0.jpg").write_bytes(b"test crop")
    coordinates: list[dict[str, object]] = [
        {"label": "paragraph_title", "bbox": [10, 20, 100, 40],
         "text": "标题"},
        {"label": "image", "bbox": [10, 60, 200, 220], "text": ""},
    ]
    mock_process.set_responses([
        {"ok": True},  # initialize
        {  # ocr
            "ok": True,
            "raw_text": raw_text,
            "image_size": [320, 240],
            "image_count": 1,
            "ocr_dir": str(ocr_dir),
            "coordinate_image_path": str(coordinate_image_path),
            "coordinates": coordinates,
        },
    ])

    image_path = tmp_path / "test.jpg"
    image_path.write_bytes(b"fake")

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        # 只让 conda python 路径返回 True，其他走真实判断
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    async def run_in_place(func: object, *args: object) -> object:
        assert callable(func)
        if getattr(func, "__name__", "") == "_load_coordinate_cache_sync":
            _write_geometry_manifest(
                ocr_dir=ocr_dir,
                input_path=image_path,
                result_text=raw_text,
                image_size=(320, 240),
                coordinates=coordinates,
                coordinate_space="derived",
                coordinate_image=coordinate_image_path,
                crops={"images/0.jpg": hashlib.sha256(b"test crop").hexdigest()},
            )
        return func(*args)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
        patch(
            "docrestore.ocr.paddle_ocr._attach_region_colors",
            side_effect=lambda _path, _size, regions: regions,
        ),
        patch("asyncio.to_thread", side_effect=run_in_place),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()

        try:
            result = await asyncio.wait_for(
                engine.ocr(image_path, tmp_path),
                timeout=10,
            )
        finally:
            await engine.shutdown(force=True)

        assert result.image_path == image_path
        assert result.image_size == (320, 240)
        assert result.coordinate_space == "derived"
        assert result.geometry_image_path == coordinate_image_path.resolve()
        assert result.geometry_sha256 == hashlib.sha256(
            coordinate_image_path.read_bytes(),
        ).hexdigest()
        assert "标题" in result.raw_text
        assert len(result.regions) == 1
        assert result.regions[0].label == "image"
        # 版面区域：与侧栏检测解耦，直接从 coordinates 捕获并挂在 PageOCR 上。
        assert len(result.layout_regions) == 2
        title_region = result.layout_regions[0]
        assert title_region.label == "paragraph_title"
        assert title_region.content == "标题"
        assert title_region.image_ref == ""
        image_region = result.layout_regions[1]
        assert image_region.label == "image"
        assert image_region.content == ""
        # 图片区域按阅读序认领 raw_text 的图片引用
        assert image_region.image_ref == "images/0.jpg"
        ocr_payloads = [
            payload for payload in _sent_payloads(mock_process)
            if payload["cmd"] == "ocr"
        ]
        assert ocr_payloads[0]["use_doc_unwarping"] is False


@pytest.mark.asyncio
async def test_shutdown(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """测试关闭引擎。"""
    mock_process.set_responses([
        {"ok": True},  # initialize
        {"ok": True},  # shutdown
    ])

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()
        await engine.shutdown()

        assert not engine.is_ready
        assert mock_process._terminated


@pytest.mark.asyncio
async def test_shutdown_fast_when_worker_unresponsive(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """worker 假死（readline 永不返回）时，shutdown 仍能快速完成。

    回归保护：修复前 _send_command 会等满 paddle_ocr_timeout=60s；
    修复后由 SHUTDOWN_COMMAND_TIMEOUT_SECONDS=3.0s 控制，总时长 < 5s。
    """
    import time

    mock_process.set_responses([{"ok": True}])  # only initialize

    # shutdown 期间 readline 永远 hang
    call_count = {"n": 0}

    async def readline() -> bytes:
        call_count["n"] += 1
        if call_count["n"] == 1:
            # 第一次是 initialize 的响应
            return (
                json.dumps(_geometry_init_response()) + "\n"
            ).encode("utf-8")
        # 后续（shutdown 命令的响应）永远挂起
        await asyncio.Future()
        return b""  # 不会到达

    mock_process.stdout.readline = readline

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()

        start = time.monotonic()
        await engine.shutdown()
        elapsed = time.monotonic() - start

        # SHUTDOWN_COMMAND_TIMEOUT_SECONDS=3.0s + terminate 缓冲，总 < 5s
        assert elapsed < 5.0, (
            f"shutdown 耗时 {elapsed:.1f}s，远超 3s 超时"
        )
        assert mock_process._terminated
        assert not engine.is_ready


@pytest.mark.asyncio
async def test_shutdown_force_skips_graceful_command(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """shutdown(force=True) 跳过 graceful 命令，直接 terminate 进程。

    _restart_worker 场景：worker 已假死，发 shutdown 命令无意义。
    """
    import time

    mock_process.set_responses([{"ok": True}])  # only initialize

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()
        # 记录 initialize 后的 write 调用次数基线
        init_write_count = mock_process.stdin.write.call_count

        start = time.monotonic()
        await engine.shutdown(force=True)
        elapsed = time.monotonic() - start

        # force=True 应立即 terminate，不走 3s 超时
        assert elapsed < 1.0, f"force shutdown 耗时 {elapsed:.1f}s，应瞬时"
        # 没有新的 write 调用（没发 shutdown 命令）
        assert mock_process.stdin.write.call_count == init_write_count
        assert mock_process._terminated


@pytest.mark.asyncio
async def test_restart_worker_uses_force_shutdown(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """_restart_worker 内部调用 shutdown(force=True)，不发 graceful 命令。

    保证 OCR 超时后重启路径不会在 shutdown 命令上二次阻塞。
    """
    # initialize 两次响应（原始 + 重启后）
    mock_process.set_responses([{"ok": True}, {"ok": True}])
    observer = _RecordingLifecycleObserver()

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
    ):
        engine = PaddleOCREngine(
            paddle_config,
            lifecycle_observer=observer,
        )
        await engine.initialize()
        assert observer.events == []

        # 记录 initialize 后所有 write 调用的 cmd 字段
        sent_cmds_before = [
            json.loads(call.args[0].decode("utf-8"))["cmd"]
            for call in mock_process.stdin.write.call_args_list
        ]

        await engine._restart_worker()

        sent_cmds_after = [
            json.loads(call.args[0].decode("utf-8"))["cmd"]
            for call in mock_process.stdin.write.call_args_list
        ]
        # restart 期间不应发送 "shutdown" 命令
        new_cmds = sent_cmds_after[len(sent_cmds_before):]
        assert "shutdown" not in new_cmds, (
            f"_restart_worker 仍发送 shutdown 命令: {new_cmds}"
        )
        # initialize 命令被重新发送
        assert "initialize" in new_cmds
        assert observer.events == [
            "starting",
            ("ready", _TEST_RUNTIME_VERSIONS),
        ]


@pytest.mark.asyncio
async def test_restart_failure_observer_cannot_replace_cancelled_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """重启取消必须原样传播，failure observer 异常只记稳定码。"""
    observer = _RecordingLifecycleObserver(fail_notification=True)
    engine = PaddleOCREngine(
        OCRConfig(
            paddle_pipeline="basic",
            production_runtime=True,
        ),
        lifecycle_observer=observer,
    )
    shutdown = AsyncMock()
    initialize = AsyncMock(side_effect=asyncio.CancelledError())
    caplog.set_level(logging.ERROR, logger="docrestore.ocr.base")

    with (
        patch.object(engine, "shutdown", shutdown),
        patch.object(engine, "initialize", initialize),
        pytest.raises(asyncio.CancelledError),
    ):
        await engine._restart_worker()

    assert observer.events == ["starting", "failed"]
    assert shutdown.await_count == 2
    assert "code=OCR_WORKER_RESTART_NOTIFICATION_FAILED" in caplog.text
    assert "observer-sensitive-failure" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.asyncio
async def test_planned_restart_runs_at_configured_page_threshold(
    tmp_path: Path,
) -> None:
    """已完成 20 张后的下一请求必须先走计划重启。"""
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="basic",
        paddle_restart_interval=20,
    ))
    engine._ocr_count = 20
    restart = AsyncMock()
    send = AsyncMock(return_value={
        "ok": True,
        "raw_text": "page",
        "image_size": [10, 10],
        "text_lines": [],
    })

    with (
        patch.object(engine, "_resync_if_needed", new=AsyncMock()),
        patch.object(engine, "_restart_worker", restart),
        patch.object(engine, "_send_ocr_cmd", send),
        patch.object(
            engine,
            "_sample_layout_colors",
            new=AsyncMock(return_value=[]),
        ),
    ):
        result = await engine.ocr(tmp_path / "page.png", tmp_path)

    restart.assert_awaited_once()
    send.assert_awaited_once()
    assert result.raw_text == "page"


@pytest.mark.asyncio
async def test_timeout_restart_emits_starting_then_ready(
    tmp_path: Path,
) -> None:
    """OCR 超时重试使用真实 worker lifecycle observer 边界。"""
    observer = _RecordingLifecycleObserver()
    engine = PaddleOCREngine(
        OCRConfig(paddle_pipeline="basic", paddle_restart_interval=0),
        lifecycle_observer=observer,
    )
    engine._ready = True
    engine._process = MagicMock(returncode=None)

    async def shutdown(*, force: bool = False) -> None:
        assert force is True
        engine._ready = False
        engine._process = None

    async def initialize(_on_progress: object = None) -> None:
        engine._ready = True
        engine._process = MagicMock(returncode=None)
        engine._runtime_versions = dict(_TEST_RUNTIME_VERSIONS)

    send = AsyncMock(side_effect=[
        RuntimeError("PaddleOCR worker 响应超时(1s)"),
        {
            "ok": True,
            "raw_text": "retried",
            "image_size": [10, 10],
            "text_lines": [],
        },
    ])
    with (
        patch.object(engine, "_resync_if_needed", new=AsyncMock()),
        patch.object(engine, "shutdown", shutdown),
        patch.object(engine, "initialize", initialize),
        patch.object(engine, "_send_ocr_cmd", send),
        patch.object(
            engine,
            "_sample_layout_colors",
            new=AsyncMock(return_value=[]),
        ),
    ):
        result = await engine.ocr(tmp_path / "page.png", tmp_path)

    assert result.raw_text == "retried"
    assert observer.events == [
        "starting",
        ("ready", _TEST_RUNTIME_VERSIONS),
    ]


@pytest.mark.asyncio
async def test_resync_restart_emits_starting_then_ready() -> None:
    """resync 状态不完整的重启也不得绕过 observer。"""
    observer = _RecordingLifecycleObserver()
    engine = PaddleOCREngine(
        OCRConfig(paddle_pipeline="basic"),
        lifecycle_observer=observer,
    )
    engine._ready = True
    engine._process = MagicMock(returncode=None)
    engine._pending_resync = True
    engine._pending_seq = None

    async def shutdown(*, force: bool = False) -> None:
        assert force is True
        engine._ready = False
        engine._process = None

    async def initialize(_on_progress: object = None) -> None:
        engine._ready = True
        engine._process = MagicMock(returncode=None)
        engine._runtime_versions = dict(_TEST_RUNTIME_VERSIONS)

    with (
        patch.object(engine, "shutdown", shutdown),
        patch.object(engine, "initialize", initialize),
    ):
        await engine._resync_if_needed()

    assert observer.events == [
        "starting",
        ("ready", _TEST_RUNTIME_VERSIONS),
    ]


# ── seq 协议与 resync 回归 ──────────────────────────────

def _sent_payloads(mock_process: MockProcess) -> list[dict[str, object]]:
    """取所有已写入 stdin 的 JSON payload。"""
    return [
        json.loads(call.args[0].decode("utf-8"))
        for call in mock_process.stdin.write.call_args_list
    ]


def _make_readline(responses: list[bytes]) -> object:
    """把一串字节响应串成 stdout.readline 的 async mock。"""

    async def readline() -> bytes:
        if responses:
            return responses.pop(0)
        return b""

    return readline


@pytest.mark.asyncio
async def test_send_command_injects_monotonic_seq(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """每次 _send_command 请求 payload 必须带自增 seq。"""
    mock_process.set_responses([
        {"ok": True, "seq": 1},  # initialize
        {"ok": True, "seq": 2},  # shutdown
    ])
    original_exists = Path.exists

    def mock_exists(p: Path) -> bool:
        return True if str(p) == paddle_config.paddle_python else original_exists(p)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch("asyncio.create_subprocess_exec", return_value=mock_process),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()
        await engine.shutdown()

    payloads = _sent_payloads(mock_process)
    seqs = [p["seq"] for p in payloads]
    assert seqs == [1, 2], f"seq 非严格单调递增: {seqs}"


@pytest.mark.asyncio
async def test_send_command_drops_stale_response(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """响应 seq 落后于期望时应被丢弃，继续读下一条直到 seq 对齐。"""
    responses = [
        json.dumps(_geometry_init_response(seq=1)).encode() + b"\n",
        # OCR 命令对应 seq=2；先混入一条旧残留 seq=1、再给出 seq=2 真响应
        json.dumps({"ok": True, "stale": True, "seq": 1}).encode() + b"\n",
        json.dumps({
            "ok": True,
            "seq": 2,
            "raw_text": "# t",
            "image_size": [10, 10],
            "image_count": 0,
            "ocr_dir": "",
        }).encode() + b"\n",
    ]
    mock_process.stdout.readline = _make_readline(responses)

    original_exists = Path.exists

    def mock_exists(p: Path) -> bool:
        return True if str(p) == paddle_config.paddle_python else original_exists(p)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch("asyncio.create_subprocess_exec", return_value=mock_process),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()
        # 直接构造最小 ocr 命令，绕开 PaddleOCREngine.ocr 的文件系统副作用
        resp = await engine._send_command({"cmd": "ocr"})
        assert resp["seq"] == 2
        assert resp.get("stale") is not True


@pytest.mark.asyncio
async def test_cancel_records_pending_seq_and_resync_drains(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """_send_command 被 cancel 时记下 pending_seq；下次 _resync_if_needed
    读到匹配 seq 的残留响应即完成同步，不触发 _restart_worker。"""
    # initialize 正常；cancel 发生后 worker 仍会把请求响应写出
    init_resp = json.dumps(_geometry_init_response(seq=1)).encode() + b"\n"
    # cancel 期间模拟 readline 抛 CancelledError
    # resync 时模拟 worker 先写出一条更早的残留再写出 pending seq=2
    resync_resps = [
        json.dumps({"ok": True, "stale": True, "seq": 0}).encode() + b"\n",
        json.dumps({"ok": True, "seq": 2}).encode() + b"\n",
    ]
    readline_plan = [init_resp, "CANCEL", *resync_resps]

    async def readline() -> bytes:
        if not readline_plan:
            return b""
        item = readline_plan.pop(0)
        if item == "CANCEL":
            raise asyncio.CancelledError
        assert isinstance(item, bytes)
        return item

    mock_process.stdout.readline = readline

    original_exists = Path.exists

    def mock_exists(p: Path) -> bool:
        return True if str(p) == paddle_config.paddle_python else original_exists(p)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch("asyncio.create_subprocess_exec", return_value=mock_process),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()

        # 第一次 send 遇到 CancelledError → 记录 pending
        with pytest.raises(asyncio.CancelledError):
            await engine._send_command({"cmd": "ocr"})
        assert engine._pending_resync is True
        assert engine._pending_seq == 2

        # 预期：resync 丢弃 seq=0 残留、对齐 seq=2 完成
        with patch.object(
            engine, "_restart_worker", new=AsyncMock(),
        ) as restart_mock:
            await engine._resync_if_needed()
            restart_mock.assert_not_called()

        assert engine._pending_resync is False
        assert engine._pending_seq is None


@pytest.mark.asyncio
async def test_resync_timeout_falls_back_to_restart(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
) -> None:
    """resync 读超时应回退 _restart_worker 兜底。"""
    mock_process.set_responses([{"ok": True, "seq": 1}])  # initialize

    original_exists = Path.exists

    def mock_exists(p: Path) -> bool:
        return True if str(p) == paddle_config.paddle_python else original_exists(p)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch("asyncio.create_subprocess_exec", return_value=mock_process),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()
        # 手动置位 pending
        engine._pending_resync = True
        engine._pending_seq = 99

        async def hang_forever() -> bytes:
            await asyncio.sleep(10)
            return b""

        mock_process.stdout.readline = hang_forever

        with (
            patch.object(
                engine, "_restart_worker", new=AsyncMock(),
            ) as restart_mock,
            patch.object(engine, "_get_timeout", return_value=0),
        ):
            await engine._resync_if_needed()
            restart_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_initialize_skips_blank_and_log_lines(
    paddle_config: OCRConfig,
) -> None:
    """回归 2026-04-27：worker stdout 在 init 期间夹带空行 / 日志行时，
    不应抛 JSONDecodeError 把整个 task 推到 failed —— 应跳过非 JSON 行
    继续读到合法响应。
    """
    proc = MockProcess()

    # readline 返回序列：空行 → 日志噪声 → 合法 JSON
    lines: list[bytes] = [
        b"\n",                                        # 空行（用户报告的
                                                      # 直接触发条件）
        b"INFO 04-27 09:00 vllm.engine: warming up\n",  # vLLM 日志混入
        b"\n",                                        # 又一个空行
        (json.dumps(_geometry_init_response()) + "\n").encode("utf-8"),
                                                      # 合法握手响应
    ]
    idx = {"i": 0}

    async def staged_readline() -> bytes:
        i = idx["i"]
        if i >= len(lines):
            return b""
        idx["i"] = i + 1
        return lines[i]

    proc.stdout.readline = staged_readline

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=proc,
        ),
    ):
        engine = PaddleOCREngine(paddle_config)
        await engine.initialize()
        try:
            assert engine.is_ready
            # 4 行 stdout 全部消费完
            assert idx["i"] == len(lines)
        finally:
            await engine.shutdown(force=True)


@pytest.mark.asyncio
async def test_empty_cached_result_not_reused_reocr(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """空 result.mmd 缓存不复用、不固化：重新 OCR 拿到非空结果（#25）。

    模糊/过暗产出空 result.mmd（或 worker 崩溃留 0 字节）时，缓存命中处
    过去仅凭 exists() 直接复用空文件，永久固化空页。修复后校验内容非空，
    空缓存 → 重新 OCR。
    """
    stem = "blurred"
    ocr_dir = tmp_path / f"{stem}_OCR"
    ocr_dir.mkdir(parents=True)
    # 预置空缓存（0 内容）
    (ocr_dir / OCR_RESULT_FILENAME).write_text("", encoding="utf-8")

    non_empty_text = "# 重新识别的标题\n正文内容"
    mock_process.set_responses([
        {"ok": True},  # initialize
        {  # 重新 OCR 的非空结果
            "ok": True,
            "raw_text": non_empty_text,
            "image_size": [1920, 1080],
            "image_count": 0,
            "ocr_dir": str(ocr_dir),
            "coordinates": [],
        },
    ])

    image_path = tmp_path / f"{stem}.jpg"
    # 有效小图供缓存验证输入尺寸。
    from PIL import Image
    Image.new("RGB", (8, 8), "white").save(image_path)
    _write_basic_manifest(
        ocr_dir=ocr_dir,
        input_path=image_path,
        image_size=(8, 8),
    )

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == paddle_config.paddle_python:
            return True
        return original_exists(path_self)

    # 此用例只验证正文缓存语义；structure/VL 另有几何缓存完整性用例覆盖。
    basic_config = paddle_config.model_copy(
        update={"paddle_pipeline": "basic"},
    )
    empty_cached_page = PageOCR(
        image_path=image_path,
        image_size=(8, 8),
        raw_text="",
        output_dir=ocr_dir,
    )
    load_existing = AsyncMock(return_value=empty_cached_page)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch(
            "asyncio.create_subprocess_exec",
            return_value=mock_process,
        ),
        patch.object(
            PaddleOCREngine,
            "_load_existing_ocr",
            load_existing,
        ),
        caplog.at_level("WARNING"),
    ):
        engine = PaddleOCREngine(basic_config)
        await engine.initialize()
        try:
            result = await engine.ocr(image_path, tmp_path)
        finally:
            await engine.shutdown(force=True)

    # 空缓存未被复用 → 拿到重新 OCR 的非空结果（断言从 mock 输入派生）
    assert result.raw_text == non_empty_text
    # 留痕：空缓存不复用有告警
    assert any("不复用空缓存" in r.message for r in caplog.records)
    load_existing.assert_awaited_once_with(image_path, ocr_dir)


@pytest.mark.asyncio
async def test_nonempty_cached_result_reused(
    paddle_config: OCRConfig,
    tmp_path: Path,
) -> None:
    """basic 的非空 result.mmd 缓存仍正常复用（不误伤有效缓存，#25）。"""
    basic_config = paddle_config.model_copy(
        update={"paddle_pipeline": "basic"},
    )
    stem = "cached"
    ocr_dir = tmp_path / f"{stem}_OCR"
    ocr_dir.mkdir(parents=True)
    cached_text = "# 已缓存的有效内容\n正文"
    (ocr_dir / OCR_RESULT_FILENAME).write_text(cached_text, encoding="utf-8")
    (ocr_dir / "text_lines.jsonl").write_text(
        json.dumps({
            "bbox": [1, 2, 7, 6],
            "text": "正文",
            "score": 0.98,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    image_path = tmp_path / f"{stem}.jpg"
    from PIL import Image
    Image.new("RGB", (8, 8), "white").save(image_path)
    _write_basic_manifest(
        ocr_dir=ocr_dir,
        input_path=image_path,
        image_size=(8, 8),
    )
    engine = PaddleOCREngine(basic_config)
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    result = await engine._load_reusable_cache(image_path, ocr_dir)

    assert result is not None
    assert result.raw_text == cached_text
    assert result.image_size == (8, 8)
    assert result.text_lines == [TextLine((1, 2, 7, 6), "正文", 0.98)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_kind",
    [
        "missing_manifest",
        "replaced_input",
        "replaced_result",
        "replaced_text_lines",
        "deleted_text_lines",
        "added_text_lines",
        "fingerprint",
    ],
)
async def test_basic_cache_manifest_rejects_stale_or_tampered_artifacts(
    tmp_path: Path,
    invalid_kind: str,
) -> None:
    """basic 缓存任一绑定项漂移都必须在读取正文前 miss。"""
    from PIL import Image

    image_path = tmp_path / "column_0.png"
    Image.new("RGB", (8, 8), "white").save(image_path)
    ocr_dir = tmp_path / "column_0_OCR"
    ocr_dir.mkdir()
    (ocr_dir / OCR_RESULT_FILENAME).write_text("cached", encoding="utf-8")
    text_lines_path = ocr_dir / "text_lines.jsonl"
    if invalid_kind != "added_text_lines":
        text_lines_path.write_text(
            '{"bbox":[1,2,7,6],"text":"cached","score":0.9}',
            encoding="utf-8",
        )
    _write_basic_manifest(
        ocr_dir=ocr_dir,
        input_path=image_path,
        image_size=(8, 8),
        fingerprint=(
            "b" * 64
            if invalid_kind == "fingerprint"
            else _TEST_GEOMETRY_FINGERPRINT
        ),
    )

    if invalid_kind == "missing_manifest":
        (ocr_dir / "basic_cache.json").unlink()
    elif invalid_kind == "replaced_input":
        Image.new("RGB", (8, 8), "black").save(image_path)
    elif invalid_kind == "replaced_result":
        (ocr_dir / OCR_RESULT_FILENAME).write_text("tampered", encoding="utf-8")
    elif invalid_kind == "replaced_text_lines":
        text_lines_path.write_text("tampered", encoding="utf-8")
    elif invalid_kind == "deleted_text_lines":
        text_lines_path.unlink()
    elif invalid_kind == "added_text_lines":
        text_lines_path.write_text("unexpected", encoding="utf-8")

    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    cached = await engine._load_reusable_cache(image_path, ocr_dir)
    assert cached is None


@pytest.mark.asyncio
async def test_basic_ocr_changed_same_path_input_calls_worker(
    tmp_path: Path,
) -> None:
    """稳定 column 路径像素变化后不得复用旧 secondary OCR 缓存。"""
    from PIL import Image

    image_path = tmp_path / "column_0.png"
    Image.new("RGB", (8, 8), "white").save(image_path)
    ocr_dir = tmp_path / "column_0_OCR"
    ocr_dir.mkdir()
    (ocr_dir / OCR_RESULT_FILENAME).write_text("old", encoding="utf-8")
    (ocr_dir / "text_lines.jsonl").write_text(
        '{"bbox":[1,2,7,6],"text":"old","score":0.9}',
        encoding="utf-8",
    )
    _write_basic_manifest(
        ocr_dir=ocr_dir,
        input_path=image_path,
        image_size=(8, 8),
    )
    # 同路径、同尺寸但像素变化：模拟改手动框/首轮布局后重写 column_0.png。
    Image.new("RGB", (8, 8), "black").save(image_path)

    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    worker_call = AsyncMock(return_value={
        "ok": True,
        "raw_text": "new",
        "image_size": [8, 8],
        "image_count": 0,
        "ocr_dir": str(ocr_dir),
        "coordinates": [],
        "text_lines": [{
            "bbox": [1, 2, 7, 6],
            "text": "new",
            "score": 0.99,
        }],
    })
    with patch.object(engine, "_send_ocr_cmd", new=worker_call):
        result = await engine.ocr(image_path, tmp_path)

    assert result.raw_text == "new"
    worker_call.assert_awaited_once()


@pytest.mark.asyncio
async def test_basic_ocr_unchanged_input_reuses_cache_without_worker(
    tmp_path: Path,
) -> None:
    """输入与三份摘要未变时，engine.ocr 应命中 basic 行级缓存。"""
    from PIL import Image

    image_path = tmp_path / "page.png"
    Image.new("RGB", (8, 8), "white").save(image_path)
    ocr_dir = tmp_path / "page_OCR"
    ocr_dir.mkdir()
    (ocr_dir / OCR_RESULT_FILENAME).write_text("cached", encoding="utf-8")
    (ocr_dir / "text_lines.jsonl").write_text(
        '{"bbox":[1,2,7,6],"text":"cached","score":0.9}',
        encoding="utf-8",
    )
    _write_basic_manifest(
        ocr_dir=ocr_dir,
        input_path=image_path,
        image_size=(8, 8),
    )
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    worker_call = AsyncMock(side_effect=AssertionError("不应调用 worker"))
    with patch.object(engine, "_send_ocr_cmd", new=worker_call):
        result = await engine.ocr(image_path, tmp_path)

    assert result.raw_text == "cached"
    assert result.text_lines == [TextLine((1, 2, 7, 6), "cached", 0.9)]
    assert result.ocr_input_sha256 == hashlib.sha256(
        image_path.read_bytes(),
    ).hexdigest()
    worker_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_base_cache_replays_sidebar_decision_and_repairs_crop(
    tmp_path: Path,
) -> None:
    """cropped cache 缺失时不得直接返回首遍缓存，必须重放侧栏决策。"""
    config = OCRConfig(
        paddle_pipeline="structure",
        enable_column_filter=True,
    )
    engine = PaddleOCREngine(config)
    image_path = tmp_path / "page.jpg"
    ocr_dir = tmp_path / "page_OCR"
    ocr_dir.mkdir()
    (ocr_dir / OCR_RESULT_FILENAME).write_text("首遍正文", encoding="utf-8")
    geometry_path = ocr_dir / "coordinate_image.png"
    cached_page = PageOCR(
        image_path=image_path,
        image_size=(100, 200),
        raw_text="首遍正文",
        output_dir=ocr_dir,
        geometry_image_path=geometry_path,
        geometry_sha256="a" * 64,
        layout_regions=[LayoutRegion(
            bbox=(10, 20, 90, 180),
            label="text",
            content="首遍正文",
        )],
    )
    repaired_page = PageOCR(
        image_path=image_path,
        image_size=(80, 200),
        raw_text="裁剪后正文",
    )

    with (
        patch.object(
            engine,
            "_load_reusable_cache",
            new=AsyncMock(return_value=cached_page),
        ),
        patch.object(
            engine,
            "_detect_sidebar",
            return_value=(True, (100, 0, 900, 1000)),
        ),
        patch.object(
            engine,
            "_crop_and_reocr",
            new=AsyncMock(return_value=repaired_page),
        ) as crop_and_reocr,
    ):
        result = await engine.ocr(image_path, tmp_path)

    assert result is repaired_page
    crop_and_reocr.assert_awaited_once_with(
        image_path,
        geometry_path,
        tmp_path,
        (100, 200),
        (100, 0, 900, 1000),
        base_sha256=cached_page.geometry_sha256,
    )


def test_geometry_image_path_outside_ocr_dir_is_rejected(
    tmp_path: Path,
) -> None:
    """worker 路径即使真实存在，越出本页 OCR 目录也不能被信任。"""
    ocr_dir = tmp_path / "page_OCR"
    ocr_dir.mkdir()
    outside = tmp_path / "coordinate_image.png"
    outside.write_bytes(b"outside")

    assert PaddleOCREngine._resolve_geometry_image(outside, ocr_dir) is None


@pytest.mark.parametrize(
    "invalid_artifact",
    [
        "non_png",
        "size_mismatch",
        "invalid_utf8_manifest",
        "fingerprint_mismatch",
        "result_hash_mismatch",
        "coordinate_image_hash_missing",
        "coordinate_image_hash_invalid",
        "coordinate_image_hash_mismatch",
        "coordinate_image_replaced",
    ],
)
def test_invalid_coordinate_artifacts_are_cache_miss(
    tmp_path: Path,
    invalid_artifact: str,
) -> None:
    """几何图格式、尺寸、内容摘要任一不可信都必须判 cache miss。"""
    from PIL import Image

    ocr_dir = tmp_path / "invalid_geometry_OCR"
    ocr_dir.mkdir()
    coordinate_image = ocr_dir / "coordinate_image.png"
    manifest_path = ocr_dir / "coordinates.json"
    result_path = ocr_dir / OCR_RESULT_FILENAME
    result_path.write_text("缓存正文", encoding="utf-8")
    input_path = tmp_path / "invalid_geometry.jpg"
    input_path.write_bytes(b"input-sentinel")
    expected_result_hash = hashlib.sha256(
        result_path.read_bytes(),
    ).hexdigest()
    expected_size = (16, 12)
    expected_fingerprint = "geometry-cache-sentinel"

    if invalid_artifact == "non_png":
        Image.new("RGB", expected_size, "white").save(
            coordinate_image,
            format="JPEG",
        )
    else:
        Image.new("RGB", expected_size, "white").save(
            coordinate_image,
            format="PNG",
        )
    expected_coordinate_image_hash = hashlib.sha256(
        coordinate_image.read_bytes(),
    ).hexdigest()

    if invalid_artifact == "invalid_utf8_manifest":
        manifest_path.write_bytes(
            b'{"fingerprint":"geometry-cache-sentinel"}\xff',
        )
    else:
        manifest_size = (
            [32, 24]
            if invalid_artifact == "size_mismatch"
            else list(expected_size)
        )
        manifest: dict[str, object] = {
            "schema_version": 6,
            "coordinate_space": "derived",
            "image_size": manifest_size,
            "input_sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
            "coordinate_image": "coordinate_image.png",
            "coordinate_image_sha256": (
                "not-a-sha256"
                if invalid_artifact == "coordinate_image_hash_invalid"
                else (
                    "0" * 64
                    if invalid_artifact == "coordinate_image_hash_mismatch"
                    else expected_coordinate_image_hash
                )
            ),
            "fingerprint": (
                "stale-geometry-cache"
                if invalid_artifact == "fingerprint_mismatch"
                else expected_fingerprint
            ),
            "result_sha256": (
                "0" * 64
                if invalid_artifact == "result_hash_mismatch"
                else expected_result_hash
            ),
            "coordinates": [],
        }
        if invalid_artifact == "coordinate_image_hash_missing":
            manifest.pop("coordinate_image_sha256")
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        if invalid_artifact == "coordinate_image_replaced":
            # 保持路径、格式和像素尺寸完全一致，只替换 PNG 内容。
            Image.new("RGB", expected_size, "black").save(
                coordinate_image,
                format="PNG",
            )
            assert hashlib.sha256(
                coordinate_image.read_bytes(),
            ).hexdigest() != expected_coordinate_image_hash

    assert PaddleOCREngine._load_coordinate_cache_sync(
        ocr_dir,
        expected_fingerprint,
        input_path,
    ) is None


@pytest.mark.asyncio
async def test_structure_cache_restores_coordinates_and_geometry(
    paddle_config: OCRConfig,
    mock_process: MockProcess,
    tmp_path: Path,
) -> None:
    """structure 缓存命中必须同时恢复 UVDoc 尺寸、bbox 和坐标图。"""
    from PIL import Image

    config = paddle_config.model_copy(update={"paddle_pipeline": "structure"})
    stem = "cached_structure"
    image_path = tmp_path / f"{stem}.jpg"
    Image.new("RGB", (8, 8), "black").save(image_path)
    ocr_dir = tmp_path / f"{stem}_OCR"
    ocr_dir.mkdir()
    cached_text = "缓存正文"
    (ocr_dir / OCR_RESULT_FILENAME).write_text(cached_text, encoding="utf-8")
    coordinate_image = ocr_dir / "coordinate_image.png"
    Image.new("RGB", (16, 12), "white").save(coordinate_image)
    (ocr_dir / "coordinates.json").write_text(
        json.dumps({
            "schema_version": 6,
            "coordinate_space": "derived",
            "image_size": [16, 12],
            "input_sha256": hashlib.sha256(
                image_path.read_bytes(),
            ).hexdigest(),
            "coordinate_image": "coordinate_image.png",
            "coordinate_image_sha256": hashlib.sha256(
                coordinate_image.read_bytes(),
            ).hexdigest(),
            "fingerprint": _TEST_GEOMETRY_FINGERPRINT,
            "result_sha256": hashlib.sha256(
                cached_text.encode("utf-8"),
            ).hexdigest(),
            "coordinates": [{
                "label": "text",
                "bbox": [1, 2, 15, 10],
                "text": cached_text,
            }],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    # 只提供 initialize；若几何缓存误判 miss，额外 OCR 会因无响应失败。
    mock_process.set_responses([{"ok": True}])

    original_exists = Path.exists

    def mock_exists(path_self: Path) -> bool:
        if str(path_self) == config.paddle_python:
            return True
        return original_exists(path_self)

    async def run_in_place(func: object, *args: object) -> object:
        assert callable(func)
        return func(*args)

    with (
        patch.object(Path, "exists", lambda p: mock_exists(p)),
        patch("asyncio.create_subprocess_exec", return_value=mock_process),
        patch("asyncio.to_thread", side_effect=run_in_place),
    ):
        engine = PaddleOCREngine(config)
        await engine.initialize()
        try:
            result = await engine.ocr(image_path, tmp_path)
        finally:
            await engine.shutdown(force=True)

    assert result.raw_text == cached_text
    assert result.image_size == (16, 12)
    assert result.coordinate_space == "derived"
    assert result.ocr_input_sha256 == hashlib.sha256(
        image_path.read_bytes(),
    ).hexdigest()
    assert result.geometry_image_path == coordinate_image.resolve()
    assert result.geometry_sha256 == hashlib.sha256(
        coordinate_image.read_bytes(),
    ).hexdigest()
    assert [region.content for region in result.layout_regions] == [cached_text]
    assert [payload["cmd"] for payload in _sent_payloads(mock_process)] == [
        "initialize",
    ]


@pytest.mark.parametrize("change", ["text", "lines", "unrelated_lines", "image"])
@pytest.mark.parametrize("pipeline", ["basic", "structure"])
async def test_cache_returns_only_verified_files(
    tmp_path: Path, pipeline: str, change: str,
) -> None:
    """核验过的正文和行框不能再从可能已换版的路径重读。"""
    from PIL import Image

    path = tmp_path / "source.png"
    Image.new("RGB", (18, 14), "red").save(path)
    ocr = tmp_path / "source_OCR"
    ocr.mkdir()
    text, lines = ocr / "result.mmd", ocr / "text_lines.jsonl"
    body = "verified"
    raw_line = '{"text":"verified","bbox":[1,1,2,2],"score":0.8}'
    if change == "image":
        body += "\n![](images/0.jpg)"
        (ocr / "images").mkdir()
        Image.new("RGB", (9, 9), "blue").save(ocr / "images/0.jpg")
    text.write_text(body)
    if pipeline == "basic":
        if change != "unrelated_lines":
            lines.write_text(raw_line)
        _write_basic_manifest(ocr_dir=ocr, input_path=path, image_size=(18, 14))
        method = "_load_basic_cache_sync"
        engine = PaddleOCREngine(OCRConfig(paddle_pipeline="basic"))
    else:
        _write_geometry_manifest(
            ocr_dir=ocr, input_path=path, result_text=body,
            image_size=(18, 14), coordinates=[], coordinate_space="input",
        )
        method = "_load_coordinate_cache_sync"
        engine = PaddleOCREngine(OCRConfig(paddle_pipeline="structure"))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    read = getattr(engine, method)

    def replace_after_read(*args: object) -> object:
        result: object = read(*args)
        if change == "text":
            text.write_text("unverified")
        elif change in {"lines", "unrelated_lines"}:
            lines.write_text(raw_line.replace("verified", "unverified"))
        return result

    with patch.object(engine, method, side_effect=replace_after_read):
        page = await engine._load_reusable_cache(path, ocr)
    if change == "image" and pipeline != "basic":
        # 旧版插图没有产物摘要，不可证明同版。
        assert page is None
    else:
        assert page is not None
        assert page.raw_text == body
        expect_lines = pipeline == "basic" and change != "unrelated_lines"
        assert [line.text for line in page.text_lines] == (
            ["verified"] if expect_lines else []
        )


@pytest.mark.parametrize("pipeline", ["structure", "vl"])
async def test_image_slot_after_filtered_icon_survives_cache(
    tmp_path: Path, pipeline: Literal["structure", "vl"],
) -> None:
    from PIL import Image

    source = tmp_path / "page.png"
    Image.new("RGB", (100, 100), "white").save(source)
    directory = tmp_path / "page_OCR"
    (directory / "images").mkdir(parents=True)
    raw = "images/0.jpg"
    (directory / raw).write_bytes(b"chart")
    _write_geometry_manifest(
        ocr_dir=directory, input_path=source, result_text=f"![图]({raw})",
        image_size=(100, 100), coordinate_space="input",
        crops={raw: hashlib.sha256(b"chart").hexdigest()},
        coordinates=[
            {"label": "image", "text": "", "bbox": [0, 0, 10, 10],
             "crop_filtered": True},
            {"label": "chart", "text": "", "bbox": [0, 20, 75, 95]},
        ],
    )
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline=pipeline))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    cached = await engine._load_reusable_cache(source, directory)
    assert cached is not None
    icon, chart = cached.layout_regions
    assert not icon.image_ref
    assert chart.image_ref == raw


@pytest.mark.asyncio
async def test_input_geometry_cache_restores_without_coordinate_png(
    tmp_path: Path,
) -> None:
    """input-space cache 绑定实际 OCR 输入，并恢复 PageOCR 而不要求 PNG。"""
    from PIL import Image

    image_path = tmp_path / "identity.jpg"
    Image.new("RGB", (18, 14), "white").save(image_path)
    ocr_dir = tmp_path / "identity_OCR"
    ocr_dir.mkdir()
    cached_text = "identity 缓存正文"
    coordinates: list[dict[str, object]] = [{
        "label": "text",
        "bbox": [1, 2, 17, 12],
        "text": cached_text,
    }]
    _write_geometry_manifest(
        ocr_dir=ocr_dir,
        input_path=image_path,
        result_text=cached_text,
        image_size=(18, 14),
        coordinates=coordinates,
        coordinate_space="input",
    )
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="structure"))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT

    result = await engine._load_existing_ocr(image_path, ocr_dir)

    assert result.coordinate_space == "input"
    assert result.geometry_image_path == image_path.resolve()
    assert result.ocr_input_sha256 == hashlib.sha256(
        image_path.read_bytes(),
    ).hexdigest()
    assert result.geometry_sha256 == hashlib.sha256(
        image_path.read_bytes(),
    ).hexdigest()
    assert result.image_size == (18, 14)
    assert [region.content for region in result.layout_regions] == [cached_text]
    assert not (ocr_dir / "coordinate_image.png").exists()


@pytest.mark.parametrize("invalid_kind", ["replaced_input", "mixed_fields", "v5"])
def test_input_geometry_cache_rejects_ambiguous_or_stale_manifest(
    tmp_path: Path,
    invalid_kind: str,
) -> None:
    """input 文件替换、分支字段混用和旧 schema 都必须判 cache miss。"""
    from PIL import Image

    image_path = tmp_path / "input.jpg"
    Image.new("RGB", (16, 12), "white").save(image_path)
    ocr_dir = tmp_path / "input_OCR"
    ocr_dir.mkdir()
    _write_geometry_manifest(
        ocr_dir=ocr_dir,
        input_path=image_path,
        result_text="缓存正文",
        image_size=(16, 12),
        coordinates=[],
        coordinate_space="input",
    )
    manifest_path = ocr_dir / "coordinates.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if invalid_kind == "replaced_input":
        Image.new("RGB", (16, 12), "black").save(image_path)
    elif invalid_kind == "mixed_fields":
        coordinate_image = ocr_dir / "coordinate_image.png"
        Image.new("RGB", (16, 12), "white").save(coordinate_image)
        manifest["coordinate_image"] = coordinate_image.name
        manifest["coordinate_image_sha256"] = hashlib.sha256(
            coordinate_image.read_bytes(),
        ).hexdigest()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    else:
        manifest.pop("schema_version")
        manifest.pop("coordinate_space")
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    assert PaddleOCREngine._load_coordinate_cache_sync(
        ocr_dir,
        _TEST_GEOMETRY_FINGERPRINT,
        image_path,
    ) is None


@pytest.mark.asyncio
async def test_result_symlink_is_rejected_before_cached_text_is_read(
    tmp_path: Path,
) -> None:
    """越界 result symlink 必须在打开文件读取正文之前判 cache miss。"""
    from PIL import Image

    image_path = tmp_path / "input.jpg"
    Image.new("RGB", (16, 12), "white").save(image_path)
    ocr_dir = tmp_path / "input_OCR"
    ocr_dir.mkdir()
    outside_result = tmp_path / "outside.mmd"
    outside_result.write_text("不得读取的正文", encoding="utf-8")
    result_path = ocr_dir / OCR_RESULT_FILENAME
    result_path.symlink_to(outside_result)
    manifest = {
        "schema_version": 6,
        "coordinate_space": "input",
        "image_size": [16, 12],
        "input_sha256": hashlib.sha256(image_path.read_bytes()).hexdigest(),
        "fingerprint": _TEST_GEOMETRY_FINGERPRINT,
        "result_sha256": hashlib.sha256(outside_result.read_bytes()).hexdigest(),
        "coordinates": [],
    }
    (ocr_dir / "coordinates.json").write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="structure"))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT

    read_bytes = Path.read_bytes

    def checked_read(path: Path) -> bytes:
        assert path not in {result_path, outside_result}
        return read_bytes(path)

    with patch.object(Path, "read_bytes", checked_read):
        cached = await engine._load_reusable_cache(image_path, ocr_dir)

    assert cached is None


def _publish_sidebar_crop(crop: Path, second: Path) -> str:
    from PIL import Image

    with Image.open(crop) as image:
        text = "本页" if image.getpixel((1, 1)) == (255, 255, 255) else "另一页"
    _write_geometry_manifest(
        ocr_dir=second, input_path=crop, result_text=text,
        image_size=(10, 20), coordinates=[], coordinate_space="input",
    )
    return text


@pytest.mark.parametrize("change", [
    "none", "cached", "source", "worker", "restored", "cached_swap",
])
@pytest.mark.parametrize("derived", [False, True])
async def test_sidebar_recognition_keeps_base_and_crop_in_sync(
    tmp_path: Path, change: str, derived: bool,
) -> None:
    """首遍来源、实际裁剪的像素和第二遍读入的 PNG 必须属于同一页。"""
    from PIL import Image

    original = tmp_path / "page.png"
    Image.new("RGB", (20, 20), "white").save(original)
    base_sha = hashlib.sha256(original.read_bytes()).hexdigest()
    base = tmp_path / "page_OCR"
    base.mkdir()
    plane = base / "coordinate_image.png" if derived else original
    if derived:
        Image.new("RGB", (20, 20), "white").save(plane, compress_level=0)
    _write_geometry_manifest(
        ocr_dir=base, input_path=original, result_text="首遍", image_size=(20, 20),
        coordinates=[{"label": "text", "bbox": [0, 0, 10, 20], "text": "首遍"}],
        coordinate_space="derived" if derived else "input",
        coordinate_image=plane if derived else None,
    )
    crop = tmp_path / "page_cropped.png"
    second = tmp_path / "page_cropped_OCR"
    second.mkdir()

    if change.startswith("cached"):
        Image.new("RGB", (10, 20), "white").save(crop)
        _publish_sidebar_crop(crop, second)
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure", enable_column_filter=True,
    ))
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    load = engine._load_existing_ocr

    async def read(
        path: Path, directory: Path, *, geometry_input_path: Path | None = None,
    ) -> PageOCR:
        if directory == second and change == "cached_swap":
            Image.new("RGB", (10, 20), "black").save(crop)
            _publish_sidebar_crop(crop, second)
        result = await load(path, directory, geometry_input_path=geometry_input_path)
        if directory == base and change == "source":
            Image.new("RGB", (20, 20), "black").save(plane)
        return result

    async def worker(
        path: Path, output: Path, *, use_doc_unwarping: bool,
    ) -> dict[str, object]:
        assert path == crop
        assert output == tmp_path
        assert not use_doc_unwarping
        before = path.read_bytes()
        if change in ("worker", "restored"):
            Image.new("RGB", (10, 20), "black").save(path)
        result = {
            "ok": True, "raw_text": _publish_sidebar_crop(crop, second),
            "image_size": [10, 20],
            "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        if change == "restored":
            path.write_bytes(before)
        return result

    with (
        patch.object(engine, "_load_existing_ocr", side_effect=read),
        patch.object(engine, "_detect_sidebar", return_value=(True, (0, 0, 500, 1000))),
        patch.object(engine, "_send_ocr_cmd", side_effect=worker) as send,
    ):
        if change in ("source", "worker", "restored"):
            with pytest.raises(RuntimeError, match="侧栏"):
                await engine.ocr(original, tmp_path)
            return
        page = await engine.ocr(original, tmp_path)
    assert page.raw_text == "本页"
    assert page.ocr_input_sha256 == base_sha
    assert send.await_count == (0 if change == "cached" else 1)


@pytest.mark.asyncio
async def test_cropped_cache_uses_cropped_image_as_geometry_input(
    tmp_path: Path,
) -> None:
    """当前首遍决策仍匹配时，cropped resume 才校验并复用裁剪缓存。"""
    from PIL import Image

    original = tmp_path / "page.jpg"
    Image.new("RGB", (20, 20), "white").save(original)
    cropped_input = tmp_path / "page_cropped.png"
    Image.new("RGB", (10, 20), "white").save(cropped_input)
    cropped_ocr_dir = tmp_path / "page_cropped_OCR"
    cropped_ocr_dir.mkdir()
    (cropped_ocr_dir / OCR_RESULT_FILENAME).write_text(
        "裁剪缓存",
        encoding="utf-8",
    )
    base_ocr_dir = tmp_path / "page_OCR"
    base_ocr_dir.mkdir()
    (base_ocr_dir / OCR_RESULT_FILENAME).write_text(
        "首遍缓存",
        encoding="utf-8",
    )
    base_cached = PageOCR(
        image_path=original,
        image_size=(20, 20),
        raw_text="首遍缓存",
        output_dir=base_ocr_dir,
        geometry_image_path=original,
        geometry_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
        layout_regions=[LayoutRegion(
            bbox=(0, 0, 10, 20),
            label="text",
            content="首遍缓存",
        )],
    )
    cached = PageOCR(
        image_path=original,
        image_size=(10, 20),
        raw_text="裁剪缓存",
        output_dir=cropped_ocr_dir,
        coordinate_space="input",
        geometry_image_path=cropped_input,
        geometry_sha256=hashlib.sha256(cropped_input.read_bytes()).hexdigest(),
        ocr_input_sha256=hashlib.sha256(cropped_input.read_bytes()).hexdigest(),
    )
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure",
        enable_column_filter=True,
    ))
    load_cache = AsyncMock(side_effect=[base_cached, cached])

    with (
        patch.object(engine, "_resync_if_needed", new=AsyncMock()),
        patch.object(engine, "_load_reusable_cache", load_cache),
        patch.object(
            engine,
            "_detect_sidebar",
            return_value=(True, (0, 0, 500, 1000)),
        ),
    ):
        result = await engine.ocr(original, tmp_path)

    assert result is cached
    assert load_cache.await_args_list == [
        ((original, base_ocr_dir), {}),
        (
            (original, cropped_ocr_dir),
            {"geometry_input_path": cropped_input},
        ),
    ]


@pytest.mark.asyncio
async def test_stale_cropped_cache_is_ignored_when_current_base_needs_no_crop(
    tmp_path: Path,
) -> None:
    """源图替换后当前首遍不再裁剪时，后续 resume 必须返回当前正文。"""
    from PIL import Image

    original = tmp_path / "page.jpg"
    Image.new("RGB", (20, 20), "white").save(original)
    base_ocr_dir = tmp_path / "page_OCR"
    base_ocr_dir.mkdir()
    (base_ocr_dir / OCR_RESULT_FILENAME).write_text(
        "当前首遍正文",
        encoding="utf-8",
    )
    cropped_ocr_dir = tmp_path / "page_cropped_OCR"
    cropped_ocr_dir.mkdir()
    (cropped_ocr_dir / OCR_RESULT_FILENAME).write_text(
        "上一张图的裁剪正文",
        encoding="utf-8",
    )
    base_cached = PageOCR(
        image_path=original,
        image_size=(20, 20),
        raw_text="当前首遍正文",
        output_dir=base_ocr_dir,
        geometry_image_path=original,
        geometry_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
        layout_regions=[LayoutRegion(
            bbox=(0, 0, 20, 20),
            label="text",
            content="当前首遍正文",
        )],
    )
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure",
        enable_column_filter=True,
    ))
    load_cache = AsyncMock(side_effect=[
        base_cached,
        AssertionError("不得读取上一张图的 cropped cache"),
    ])

    with (
        patch.object(engine, "_resync_if_needed", new=AsyncMock()),
        patch.object(engine, "_load_reusable_cache", load_cache),
        patch.object(
            engine,
            "_detect_sidebar",
            return_value=(False, None),
        ) as detect_sidebar,
    ):
        result = await engine.ocr(original, tmp_path)

    assert result is base_cached
    load_cache.assert_awaited_once_with(original, base_ocr_dir)
    assert detect_sidebar.called


@pytest.mark.asyncio
async def test_stale_cropped_input_is_rebuilt_from_current_base(
    tmp_path: Path,
) -> None:
    """当前裁剪像素变化时，不得读取旧 cropped 正文，必须重建第二遍输入。"""
    from PIL import Image

    original = tmp_path / "page.jpg"
    Image.new("RGB", (20, 20), "white").save(original)
    base_ocr_dir = tmp_path / "page_OCR"
    base_ocr_dir.mkdir()
    (base_ocr_dir / OCR_RESULT_FILENAME).write_text(
        "当前首遍正文",
        encoding="utf-8",
    )
    cropped_input = tmp_path / "page_cropped.png"
    Image.new("RGB", (10, 20), "black").save(cropped_input)
    cropped_ocr_dir = tmp_path / "page_cropped_OCR"
    cropped_ocr_dir.mkdir()
    (cropped_ocr_dir / OCR_RESULT_FILENAME).write_text(
        "上一张图的裁剪正文",
        encoding="utf-8",
    )
    base_cached = PageOCR(
        image_path=original,
        image_size=(20, 20),
        raw_text="当前首遍正文",
        output_dir=base_ocr_dir,
        geometry_image_path=original,
        geometry_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
        layout_regions=[LayoutRegion(
            bbox=(0, 0, 10, 20),
            label="text",
            content="当前首遍正文",
        )],
    )
    rebuilt = PageOCR(
        image_path=original,
        image_size=(10, 20),
        raw_text="当前裁剪正文",
    )
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure",
        enable_column_filter=True,
    ))
    load_cache = AsyncMock(side_effect=[
        base_cached,
        AssertionError("不得读取像素已过期的 cropped cache"),
    ])
    crop_and_reocr = AsyncMock(return_value=rebuilt)

    with (
        patch.object(engine, "_resync_if_needed", new=AsyncMock()),
        patch.object(engine, "_load_reusable_cache", load_cache),
        patch.object(
            engine,
            "_detect_sidebar",
            return_value=(True, (0, 0, 500, 1000)),
        ),
        patch.object(engine, "_crop_and_reocr", crop_and_reocr),
    ):
        result = await engine.ocr(original, tmp_path)

    assert result is rebuilt
    load_cache.assert_awaited_once_with(original, base_ocr_dir)
    crop_and_reocr.assert_awaited_once_with(
        original,
        original,
        tmp_path,
        (20, 20),
        (0, 0, 500, 1000),
        base_sha256=base_cached.geometry_sha256,
    )


def test_corrupt_cropped_input_is_treated_as_cache_miss(
    tmp_path: Path,
) -> None:
    """空 cropped PNG 解码异常时应 fail-closed 重建，不能让 resume 崩溃。"""
    from PIL import Image

    geometry_source = tmp_path / "page.jpg"
    Image.new("RGB", (20, 20), "white").save(geometry_source)
    cropped_input = tmp_path / "page_cropped.png"
    cropped_input.write_bytes(b"")
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure",
        enable_column_filter=True,
    ))

    assert engine._matching_crop_sha256(
        geometry_source,
        cropped_input,
        (20, 20),
        (0, 0, 500, 1000),
        hashlib.sha256(geometry_source.read_bytes()).hexdigest(),
    ) is None


def test_non_regular_cropped_input_is_treated_as_cache_miss(
    tmp_path: Path,
) -> None:
    """cropped 输入为目录或 symlink 时不得进入可能阻塞的读取。"""
    from PIL import Image

    geometry_source = tmp_path / "page.jpg"
    Image.new("RGB", (20, 20), "white").save(geometry_source)
    engine = PaddleOCREngine(OCRConfig(
        paddle_pipeline="structure",
        enable_column_filter=True,
    ))
    cropped_directory = tmp_path / "cropped-directory"
    cropped_directory.mkdir()
    cropped_symlink = tmp_path / "page_cropped.png"
    cropped_symlink.symlink_to(geometry_source)

    for cropped_input in (cropped_directory, cropped_symlink):
        assert engine._matching_crop_sha256(
            geometry_source,
            cropped_input,
            (20, 20),
            (0, 0, 500, 1000),
            hashlib.sha256(geometry_source.read_bytes()).hexdigest(),
        ) is None


@pytest.mark.asyncio
async def test_cropped_cache_is_not_loaded_when_parent_cache_is_stale(
    tmp_path: Path,
) -> None:
    """当前原图无法通过首遍 v6 绑定时，不得绕过它直接复用旧 cropped cache。"""
    original = tmp_path / "page.jpg"
    original.write_bytes(b"new-parent")
    base_ocr_dir = tmp_path / "page_OCR"
    base_ocr_dir.mkdir()
    (base_ocr_dir / OCR_RESULT_FILENAME).write_text("旧首遍", encoding="utf-8")
    cropped_ocr_dir = tmp_path / "page_cropped_OCR"
    cropped_ocr_dir.mkdir()
    (cropped_ocr_dir / OCR_RESULT_FILENAME).write_text(
        "旧裁剪正文",
        encoding="utf-8",
    )
    engine = PaddleOCREngine(OCRConfig(paddle_pipeline="structure"))
    load_cache = AsyncMock(return_value=None)

    with (
        patch.object(engine, "_resync_if_needed", new=AsyncMock()),
        patch.object(engine, "_load_reusable_cache", load_cache),
        patch.object(
            engine,
            "_send_ocr_cmd",
            new=AsyncMock(side_effect=RuntimeError("fresh OCR sentinel")),
        ),
        pytest.raises(RuntimeError, match="fresh OCR sentinel"),
    ):
        await engine.ocr(original, tmp_path)

    load_cache.assert_awaited_once_with(original, base_ocr_dir)


@pytest.mark.asyncio
async def test_column_crop_stays_png_and_disables_second_unwarping(
    tmp_path: Path,
) -> None:
    """UVDoc 坐标图裁剪后必须无损保存，且不得再跑 UVDoc。"""
    from PIL import Image

    config = OCRConfig(paddle_pipeline="structure")
    engine = PaddleOCREngine(config)
    engine._geometry_runtime_fingerprint = _TEST_GEOMETRY_FINGERPRINT
    source = tmp_path / "coordinate_image.png"
    Image.new("RGB", (80, 100), "white").save(source)
    cropped_ocr_dir = tmp_path / "page_cropped_OCR"
    cropped_ocr_dir.mkdir()
    cropped_input = tmp_path / "page_cropped.png"

    async def fake_send(
        input_path: Path,
        output_dir: Path,
        *,
        use_doc_unwarping: bool | None = None,
    ) -> dict[str, object]:
        assert input_path == cropped_input
        assert output_dir == tmp_path
        assert use_doc_unwarping is False
        _write_geometry_manifest(
            ocr_dir=cropped_ocr_dir,
            input_path=input_path,
            result_text="裁剪后正文",
            image_size=(40, 100),
            coordinates=[],
            coordinate_space="input",
        )
        return {
            "ok": True,
            "raw_text": "裁剪后正文",
            "input_sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
            "image_size": [40, 100],
            "coordinates": [],
            "text_lines": [],
            "coordinate_space": "input",
        }

    send = AsyncMock(side_effect=fake_send)
    async def run_in_place(func: object, *args: object) -> object:
        assert callable(func)
        return func(*args)

    with (
        patch.object(engine, "_send_ocr_cmd", send),
        patch("asyncio.to_thread", side_effect=run_in_place),
    ):
        result = await engine._crop_and_reocr(
            tmp_path / "page.jpg",
            source,
            tmp_path,
            (80, 100),
            (0, 0, 500, 999),
            base_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        )

    assert cropped_input.is_file()
    with Image.open(cropped_input) as image:
        assert image.format == "PNG"
        assert image.size == (40, 100)
    send.assert_awaited_once_with(
        cropped_input,
        tmp_path,
        use_doc_unwarping=False,
    )
    assert result.raw_text == "裁剪后正文"
    assert result.coordinate_space == "input"
    assert result.geometry_image_path == cropped_input.resolve()
    assert result.geometry_sha256 == hashlib.sha256(
        cropped_input.read_bytes(),
    ).hexdigest()
    assert not (cropped_ocr_dir / "coordinate_image.png").exists()
