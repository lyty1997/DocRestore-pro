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

"""硬件感知 OCR 加速 profile 选择。"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from docrestore.ocr.gpu_detect import GPUInfo, list_gpus, pick_best_gpu
from docrestore.pipeline.config import OCRConfig

logger = logging.getLogger(__name__)

OCRAccelerationProfile = Literal[
    "auto",
    "manual",
    "gpu_server",
    "gpu_balanced",
    "gpu_low",
    "cpu",
    "cpu_structure",
]

_PROFILE_VALUES = {
    "auto", "manual", "gpu_server", "gpu_balanced", "gpu_low", "cpu",
    "cpu_structure",
}
_RESOLVED_PROFILES = {
    "manual", "gpu_server", "gpu_balanced", "gpu_low", "cpu", "cpu_structure",
}
_DEFAULT_CPU_THREAD_CAP = 16
_LOW_MEM_PPOCR_BACKEND_CONFIG = str(
    Path(__file__).resolve().parent.parent
    / "resources"
    / "ppocr_vl_backend_lowmem.yaml"
)


class OCRAccelerationDecision(BaseModel):
    """OCR 加速 profile 解析结果。"""

    requested_profile: str
    resolved_profile: str
    reason: str
    gpu_id: str | None = None
    gpu_name: str = ""
    memory_total_mb: int = 0
    memory_free_mb: int | None = None


class OCRAccelerationProfileError(ValueError):
    """OCR 加速 profile 配置非法。"""



def resolve_ocr_cpu_threads(
    requested_threads: int,
    *,
    cpu_count: int | None = None,
) -> int:
    """解析 CPU OCR 线程数；0 表示按本机逻辑核数自动。"""
    if requested_threads > 0:
        return requested_threads
    detected = cpu_count if cpu_count is not None else os.cpu_count()
    if detected is None or detected < 1:
        return 4
    return min(detected, _DEFAULT_CPU_THREAD_CAP)


def _compute_capability_value(value: str | None) -> tuple[int, int]:
    if value is None:
        return (-1, -1)
    parts = value.split(".", maxsplit=1)
    try:
        major = int(parts[0])
    except (IndexError, ValueError):
        major = -1
    try:
        minor = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        minor = -1
    return (major, minor)




def _auto_resolved_profile(gpu: GPUInfo | None) -> str:
    """按硬件阈值解析 auto profile。"""
    if gpu is None:
        return "cpu"
    free = (
        gpu.memory_free_mb
        if gpu.memory_free_mb is not None
        else gpu.memory_total_mb
    )
    cc_major, _ = _compute_capability_value(gpu.compute_capability)
    total = gpu.memory_total_mb
    if total >= 24 * 1024 and free >= 18 * 1024 and cc_major >= 8:
        return "gpu_server"
    if total >= 12_000 and free >= 8_000:
        return "gpu_balanced"
    return "gpu_low"


def _selected_gpu(
    config: OCRConfig,
    gpus: Sequence[GPUInfo],
) -> GPUInfo | None:
    if not gpus:
        return None
    if config.gpu_id:
        for gpu in gpus:
            if gpu.index == config.gpu_id:
                return gpu
        return None
    picked = pick_best_gpu(gpus)
    if picked is None:
        return None
    for gpu in gpus:
        if gpu.index == picked:
            return gpu
    return None


def resolve_ocr_acceleration_profile(
    config: OCRConfig,
    *,
    gpus: Sequence[GPUInfo] | None = None,
) -> OCRAccelerationDecision:
    """根据 OCRConfig 与硬件快照选择目标 profile。"""
    requested = config.ocr_acceleration_profile
    if requested not in _PROFILE_VALUES:
        msg = f"未知 OCR 加速 profile: {requested}"
        raise OCRAccelerationProfileError(msg)

    gpu_list = list(gpus) if gpus is not None else list_gpus()
    gpu = _selected_gpu(config, gpu_list)

    if requested == "manual":
        return OCRAccelerationDecision(
            requested_profile=requested,
            resolved_profile="manual",
            reason="手动 profile：保留显式 OCR 配置，不自动调参",
            gpu_id=gpu.index if gpu else None,
            gpu_name=gpu.name if gpu else "",
            memory_total_mb=gpu.memory_total_mb if gpu else 0,
            memory_free_mb=gpu.memory_free_mb if gpu else None,
        )

    resolved = (
        requested if requested in _RESOLVED_PROFILES
        else _auto_resolved_profile(gpu)
    )

    if gpu is None:
        reason = "未探测到可用 NVIDIA GPU，使用 CPU/basic OCR fallback"
    elif resolved == "gpu_server":
        reason = (
            f"检测到高显存 GPU {gpu.name} ({gpu.memory_total_mb}MiB)，"
            "启用高吞吐 OCR profile"
        )
    elif resolved == "gpu_balanced":
        reason = (
            f"检测到常规 GPU {gpu.name} ({gpu.memory_total_mb}MiB)，"
            "启用均衡 OCR profile"
        )
    elif resolved == "gpu_low":
        reason = (
            f"GPU {gpu.name} 可用显存不足以稳定运行 VL profile，"
            "降级为低显存 OCR profile"
        )
    elif resolved == "cpu":
        reason = "显式请求 CPU OCR profile"
    elif resolved == "cpu_structure":
        reason = "显式请求 CPU structure profile（低硬件保插图，PP-StructureV3 甜点）"
    else:
        reason = "手动 profile"

    return OCRAccelerationDecision(
        requested_profile=requested,
        resolved_profile=resolved,
        reason=reason,
        gpu_id=gpu.index if gpu else None,
        gpu_name=gpu.name if gpu else "",
        memory_total_mb=gpu.memory_total_mb if gpu else 0,
        memory_free_mb=gpu.memory_free_mb if gpu else None,
    )


def apply_ocr_acceleration_profile(
    config: OCRConfig,
    *,
    gpus: Sequence[GPUInfo] | None = None,
) -> tuple[OCRConfig, OCRAccelerationDecision]:
    """返回应用硬件 profile 后的新 OCRConfig 与决策记录。"""
    decision = resolve_ocr_acceleration_profile(config, gpus=gpus)
    profile = decision.resolved_profile

    update: dict[str, object] = {
        "resolved_ocr_acceleration_profile": profile,
        "ocr_acceleration_reason": decision.reason,
    }

    if profile == "manual":
        return config.model_copy(update=update), decision

    if profile == "gpu_server":
        update.update({
            "ocr_batch_size": 8,
            "gpu_memory_utilization": 0.90,
            "max_model_len": 8192,
            "max_tokens": 8192,
            "vllm_enforce_eager": False,
            "vllm_swap_space_gb": 0.0,
            "vllm_disable_mm_preprocessor_cache": True,
            "vllm_disable_log_stats": True,
            # 大显存机器优先让 PaddleOCR/vLLM 使用 CUDA graph 提速。
            "paddle_server_backend_config": "",
        })
    elif profile == "gpu_balanced":
        update.update({
            "ocr_batch_size": 2,
            "gpu_memory_utilization": 0.60,
            # max_model_len 必须与 _LOW_MEM_PPOCR_BACKEND_CONFIG(yaml) 同值且 > 6144：
            # PaddleOCR-VL 识别端把每块生成上限 max_new_tokens 写死 4096，加上单块图像
            # 输入 ~2048 token，vLLM 要求 prompt+max_tokens<=max_model_len，故取 8192。
            # max_tokens 保持 < max_model_len 以留输入余量（曾同为 4096 → 400 报错）。
            "max_model_len": 8192,
            "max_tokens": 4096,
            "vllm_enforce_eager": True,
            "vllm_swap_space_gb": 0.0,
            "vllm_disable_mm_preprocessor_cache": True,
            "vllm_disable_log_stats": True,
            "paddle_server_backend_config": _LOW_MEM_PPOCR_BACKEND_CONFIG,
        })
    elif profile == "gpu_low":
        update.update({
            "model": "paddle-ocr/ppocr-v4",
            "paddle_pipeline": "basic",
            "ocr_batch_size": 1,
            "gpu_memory_utilization": 0.35,
            "max_model_len": 2048,
            "max_tokens": 2048,
            "vllm_enforce_eager": True,
            "vllm_swap_space_gb": 0.0,
            "vllm_disable_mm_preprocessor_cache": True,
            "vllm_disable_log_stats": True,
            "paddle_server_backend_config": _LOW_MEM_PPOCR_BACKEND_CONFIG,
        })
    elif profile == "cpu":
        update.update({
            "model": "paddle-ocr/ppocr-v4",
            "gpu_id": None,
            "paddle_pipeline": "basic",
            "ocr_batch_size": 1,
            "gpu_monitor_enable": False,
            "paddle_server_backend_config": "",
            "max_model_len": 2048,
            "max_tokens": 2048,
            "ocr_cpu_threads": resolve_ocr_cpu_threads(
                config.ocr_cpu_threads,
            ),
        })
    elif profile == "cpu_structure":
        # 低硬件保插图：PP-StructureV3 甜点（轻 OCR + 大版面 + 关表/公式），
        # 与 cpu 同为纯 CPU（隐藏 GPU），仅 pipeline 换成 structure（见 issue #1）。
        update.update({
            "model": "paddle-ocr/ppocr-v4",
            "gpu_id": None,
            "paddle_pipeline": "structure",
            "ocr_batch_size": 1,
            "gpu_monitor_enable": False,
            "paddle_server_backend_config": "",
            "max_model_len": 2048,
            "max_tokens": 2048,
            "ocr_cpu_threads": resolve_ocr_cpu_threads(
                config.ocr_cpu_threads,
            ),
        })

    tuned = config.model_copy(update=update)
    logger.info(
        "OCR acceleration profile: requested=%s resolved=%s reason=%s",
        decision.requested_profile,
        decision.resolved_profile,
        decision.reason,
    )
    return tuned, decision
