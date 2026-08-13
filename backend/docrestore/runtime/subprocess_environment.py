# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Production OCR 子进程的最小环境边界。"""

from __future__ import annotations

import os
from collections.abc import Mapping


_INHERITED_PRODUCTION_OCR_ENVIRONMENT = (
    "DOCRESTORE_RUNTIME_PREFIX",
    "DOCRESTORE_RUNTIME_MANIFEST",
    "DOCRESTORE_DB_ROOT",
    "DOCRESTORE_INPUTS_ROOT",
    "DOCRESTORE_WORK_ROOT",
    "DOCRESTORE_TASKS_ROOT",
    "DOCRESTORE_MODELS_ROOT",
    "DOCRESTORE_CACHE_ROOT",
    "DOCRESTORE_LOGS_ROOT",
    "DOCRESTORE_CONFIG_ROOT",
    "DOCRESTORE_LLM_TIMING_LOG",
    "TMPDIR",
    "TMP",
    "TEMP",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "HF_HOME",
    "HF_HUB_CACHE",
    "HUGGINGFACE_HUB_CACHE",
    "TRANSFORMERS_CACHE",
    "TORCH_HOME",
    "PADDLE_HOME",
    "PADDLE_PDX_CACHE_HOME",
    "VLLM_CACHE_ROOT",
    "VLLM_CONFIG_ROOT",
    "TRITON_CACHE_DIR",
    "CUDA_CACHE_PATH",
    "MPLCONFIGDIR",
    "NUMBA_CACHE_DIR",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
)

_FIXED_PRODUCTION_OCR_ENVIRONMENT = {
    "PATH": "/usr/bin:/bin:/usr/sbin",
    "NO_PROXY": "localhost,127.0.0.1,::1",
    "no_proxy": "localhost,127.0.0.1,::1",
    "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True",
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "VLLM_NO_USAGE_STATS": "1",
    "VLLM_DO_NOT_TRACK": "1",
    "DO_NOT_TRACK": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONNOUSERSITE": "1",
    "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
}


def build_production_ocr_subprocess_environment(
    *,
    cuda_visible_devices: str,
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """只向 Paddle worker/server 传递运行所需的非 secret 环境。"""
    inherited = os.environ if source is None else source
    environment = {
        name: inherited[name]
        for name in _INHERITED_PRODUCTION_OCR_ENVIRONMENT
        if name in inherited
    }
    environment.update(_FIXED_PRODUCTION_OCR_ENVIRONMENT)
    environment["CUDA_VISIBLE_DEVICES"] = cuda_visible_devices
    return environment


__all__ = ["build_production_ocr_subprocess_environment"]
