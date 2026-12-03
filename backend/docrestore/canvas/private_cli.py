# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""本地 OCR 命令的私有写入权限和离线环境，仅依赖标准库。"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_OFFLINE = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True",
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
}

_DIAGNOSTIC_CODES = frozenset({
    "model_missing", "model_unreadable", "input_decode_failed",
})


def record_failure(code: str) -> None:
    """只向受管父进程发送固定原因码，不发送异常文本或输入路径。"""
    target = os.environ.get("DOCRESTORE_CANVAS_DIAGNOSTIC")
    if target is None or code not in _DIAGNOSTIC_CODES:
        return
    path = Path(target)
    path.write_text(json.dumps({"code": code}), encoding="utf-8")
    path.chmod(0o600)


@contextmanager
def private_ocr_command() -> Iterator[None]:
    """独立 CLI 运行期间限制新文件权限，退出时恢复调用者的原始环境。"""
    previous = {key: os.environ.get(key) for key in _OFFLINE}
    previous_mask = os.umask(0o077)
    try:
        os.environ.update(_OFFLINE)
        yield
    finally:
        os.umask(previous_mask)
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
