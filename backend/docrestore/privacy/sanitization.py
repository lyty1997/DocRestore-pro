# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Production 边界使用的不可逆诊断摘要。

客户正文、路径、token 或第三方异常原文不得进入 production 日志和任务错误。
本模块只暴露长度、进程随机密钥 HMAC-SHA256 与调用方给定的稳定错误码；
开发入口仍可保留原始诊断。摘要用于同一进程内关联故障，不用于恢复或展示原文，
密钥不落盘、不进日志，避免短文本和文件名被离线字典枚举。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

_STABLE_FAILURE_RE = re.compile(
    r"^[A-Z][A-Z0-9_]*; ref=(?:hmac-)?sha256:[0-9a-f]{64}$",
)
_PROCESS_HMAC_KEY = secrets.token_bytes(32)


def _hmac_digest(payload: bytes) -> str:
    """用仅存活于当前进程内的随机密钥生成不可离线枚举的摘要。"""
    return hmac.new(_PROCESS_HMAC_KEY, payload, hashlib.sha256).hexdigest()


def opaque_text_metadata(value: str | bytes) -> str:
    """返回内容长度和进程内 HMAC，不回显输入的任何片段。"""
    payload = value.encode("utf-8", errors="surrogatepass") if isinstance(
        value, str,
    ) else value
    return (
        f"length={len(payload)}, "
        f"hmac-sha256={_hmac_digest(payload)}"
    )


def _exception_type_identity(detail: BaseException) -> str:
    """不调用异常或 metaclass 自定义渲染，取得可哈希的类型身份。"""
    try:
        detail_type = type(detail)
        module = object.__getattribute__(detail_type, "__module__")
        qualname = object.__getattribute__(detail_type, "__qualname__")
        if isinstance(module, str) and isinstance(qualname, str):
            return f"{module}.{qualname}"
    except BaseException:
        return "builtins.BaseException"
    return "builtins.BaseException"


def stable_failure_summary(
    code: str,
    detail: str | BaseException,
) -> str:
    """把任意失败细节映射为稳定码与不可逆关联摘要。

    已经生成的稳定摘要保持原样，避免 DB 水合或 API 读取时重复哈希导致同一
    失败的引用不断变化。
    """
    if isinstance(detail, str) and _STABLE_FAILURE_RE.fullmatch(detail):
        return detail
    if isinstance(detail, BaseException):
        type_identity = _exception_type_identity(detail)
        try:
            text = f"{type_identity}\0{detail}"
        except BaseException:
            # 第三方异常允许实现任意 __str__；摘要边界不能因此再抛异常。
            text = type_identity
        fallback_text = type_identity
    else:
        text = detail
        fallback_text = "builtins.str"
    try:
        payload = text.encode("utf-8", errors="surrogatepass")
    except BaseException:
        # str 子类也可覆盖 encode；最终兜底只消费本模块自有 ASCII 常量。
        payload = fallback_text.encode("ascii")
    digest = _hmac_digest(payload)
    return f"{code}; ref=hmac-sha256:{digest}"


__all__ = ["opaque_text_metadata", "stable_failure_summary"]
