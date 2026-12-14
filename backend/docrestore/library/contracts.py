# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""工作台权限、稳定业务错误和确定性序列化。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict


def new_id() -> str:
    return uuid4().hex


def canonical(value: object) -> bytes:
    """用于快照、回执和限制记录。数组保序，对象排序。"""
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False,
        allow_nan=False, separators=(",", ":"),
    ).encode()


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class Contract(BaseModel):
    """在 API 与持久化边界拒绝未知字段和隐式类型转换。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class LibraryError(Exception):
    """只携带预定义原因。文件名、路径和原文不进入错误响应。"""

    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class Principal:
    """只能由入口绑定。受控只读身份仅用于验证，暂不签发外部授权。"""

    library_id: str
    owner_id: str
    purpose: Literal["workbench", "read_only", "worker"] = "workbench"
    local: bool = True
    grant_id: str | None = None

    def require(self, library_id: str, *, write: bool = False) -> None:
        if (
            self.library_id != library_id
            or self.owner_id != "owner"
            or self.purpose not in ("workbench", "read_only")
            or (write and self.purpose != "workbench")
        ):
            raise LibraryError("LIBRARY_NOT_FOUND", 404)
