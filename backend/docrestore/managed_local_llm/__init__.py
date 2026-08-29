# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""托管本地 LLM 的版本化契约。

D0 只提供机器可读 schema、canonical identity 与状态/迁移判定；不创建
registry、不下载模型，也不启动推理进程。
"""

from docrestore.managed_local_llm.canonical import (
    CanonicalContractError,
    canonical_digest,
    canonical_json_bytes,
    strict_json_loads,
)

__all__ = [
    "CanonicalContractError",
    "canonical_digest",
    "canonical_json_bytes",
    "strict_json_loads",
]
