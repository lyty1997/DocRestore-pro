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

"""硬件感知 OCR 加速 profile 测试。"""

from __future__ import annotations

import pytest

from docrestore.ocr.gpu_detect import GPUInfo
from docrestore.ocr.hardware_profile import (
    OCRAccelerationProfileError,
    apply_ocr_acceleration_profile,
    resolve_ocr_cpu_threads,
)
from docrestore.pipeline.config import OCRConfig


def test_auto_profile_selects_gpu_server_for_large_modern_gpu() -> None:
    """大显存新架构 GPU 走高吞吐 profile，拉高 batch。"""
    cfg, decision = apply_ocr_acceleration_profile(
        OCRConfig(),
        gpus=[
            GPUInfo(
                index="0",
                name="NVIDIA L40S",
                memory_total_mb=46068,
                memory_free_mb=43000,
                compute_capability="8.9",
            ),
        ],
    )

    assert decision.resolved_profile == "gpu_server"
    assert cfg.resolved_ocr_acceleration_profile == "gpu_server"
    assert cfg.ocr_batch_size == 8
    assert cfg.vllm_enforce_eager is False
    assert cfg.paddle_server_backend_config == ""


def test_auto_profile_selects_balanced_for_12gb_desktop_gpu() -> None:
    """12GB 桌面卡保留 VL 能力，但降低上下文和 batch。"""
    cfg, decision = apply_ocr_acceleration_profile(
        OCRConfig(),
        gpus=[
            GPUInfo(
                index="0",
                name="NVIDIA GeForce RTX 4070 SUPER",
                memory_total_mb=12282,
                memory_free_mb=11600,
                compute_capability="8.9",
            ),
        ],
    )

    assert decision.resolved_profile == "gpu_balanced"
    assert cfg.paddle_pipeline == "vl"
    assert cfg.ocr_batch_size == 2
    # 不变式：PaddleOCR-VL 识别端把每块生成上限写死 4096，单块图像输入 ~2048，
    # vLLM 要求 prompt+max_tokens<=max_model_len，故上下文须 > 6144（取 8192），
    # 且 max_tokens 必须严格 < max_model_len 留输入余量。曾同为 4096 → 400 报错。
    assert cfg.max_model_len == 8192
    assert cfg.max_tokens == 4096
    assert cfg.max_tokens < cfg.max_model_len
    assert cfg.gpu_memory_utilization == 0.60
    assert cfg.paddle_server_backend_config.endswith("lowmem.yaml")


def test_auto_profile_downgrades_low_memory_gpu_to_basic() -> None:
    """低显存 GPU 自动降级到能跑的 Paddle basic。"""
    cfg, decision = apply_ocr_acceleration_profile(
        OCRConfig(),
        gpus=[
            GPUInfo(
                index="0",
                name="NVIDIA GTX 1650",
                memory_total_mb=4096,
                memory_free_mb=3500,
                compute_capability="7.5",
            ),
        ],
    )

    assert decision.resolved_profile == "gpu_low"
    assert cfg.model == "paddle-ocr/ppocr-v4"
    assert cfg.paddle_pipeline == "basic"
    assert cfg.ocr_batch_size == 1
    assert cfg.max_model_len == 2048


def test_auto_profile_uses_cpu_when_no_gpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无 NVIDIA GPU 时走 CPU/basic fallback，不启动 VL server。"""
    monkeypatch.setattr(
        "docrestore.ocr.hardware_profile.os.cpu_count",
        lambda: 12,
    )
    cfg, decision = apply_ocr_acceleration_profile(OCRConfig(), gpus=[])

    assert decision.resolved_profile == "cpu"
    assert cfg.resolved_ocr_acceleration_profile == "cpu"
    assert cfg.model == "paddle-ocr/ppocr-v4"
    assert cfg.paddle_pipeline == "basic"
    assert cfg.gpu_monitor_enable is False
    assert cfg.paddle_server_backend_config == ""
    assert cfg.ocr_cpu_threads == 12


def test_cpu_structure_profile_keeps_structure_pipeline_on_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式 cpu_structure：纯 CPU 保插图，pipeline 换 structure 甜点档（issue #1）。"""
    monkeypatch.setattr(
        "docrestore.ocr.hardware_profile.os.cpu_count",
        lambda: 8,
    )
    cfg, decision = apply_ocr_acceleration_profile(
        OCRConfig(ocr_acceleration_profile="cpu_structure"),
        gpus=[
            GPUInfo(
                index="0",
                name="NVIDIA L40S",
                memory_total_mb=46068,
                memory_free_mb=43000,
                compute_capability="8.9",
            ),
        ],
    )

    # 显式请求优先于硬件探测：即便有大 GPU，也强制走 CPU structure。
    assert decision.resolved_profile == "cpu_structure"
    assert cfg.resolved_ocr_acceleration_profile == "cpu_structure"
    assert cfg.paddle_pipeline == "structure"
    assert cfg.gpu_id is None
    assert cfg.gpu_monitor_enable is False
    assert cfg.ocr_batch_size == 1
    assert cfg.paddle_server_backend_config == ""
    assert cfg.ocr_cpu_threads == 8
    # 甜点模型档保持默认（轻 OCR + 大版面），不被 profile 覆盖。
    assert cfg.paddle_structure_layout_model == "PP-DocLayout_plus-L"
    assert cfg.paddle_structure_text_det_model == "PP-OCRv6_medium_det"
    assert cfg.paddle_structure_text_rec_model == "PP-OCRv6_medium_rec"


def test_resolve_cpu_threads_uses_cpu_count_with_cap() -> None:
    """CPU 线程默认按逻辑核数自动，上限封顶避免无界抢占。"""
    assert resolve_ocr_cpu_threads(0, cpu_count=12) == 12
    assert resolve_ocr_cpu_threads(0, cpu_count=64) == 16
    assert resolve_ocr_cpu_threads(0, cpu_count=1) == 1
    assert resolve_ocr_cpu_threads(24, cpu_count=8) == 24


def test_manual_profile_preserves_explicit_config() -> None:
    """manual profile 只记录决策，不覆盖用户显式参数。"""
    cfg, decision = apply_ocr_acceleration_profile(
        OCRConfig(
            ocr_acceleration_profile="manual",
            model="deepseek/ocr-2",
            max_model_len=1234,
            ocr_batch_size=3,
        ),
        gpus=[],
    )

    assert decision.resolved_profile == "manual"
    assert cfg.model == "deepseek/ocr-2"
    assert cfg.max_model_len == 1234
    assert cfg.ocr_batch_size == 3


def test_invalid_profile_fails_fast() -> None:
    """非法 profile 要暴露配置错误，不静默退到默认。"""
    cfg = OCRConfig.model_construct(ocr_acceleration_profile="bad")

    with pytest.raises(OCRAccelerationProfileError, match="未知 OCR 加速 profile"):
        apply_ocr_acceleration_profile(cfg, gpus=[])
