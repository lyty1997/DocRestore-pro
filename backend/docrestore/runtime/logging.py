# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux production runtime 的进程级日志脱敏。

应用内部与第三方 worker 的历史日志仍可能把输入文件名、绝对路径或异常 traceback
写进 ``LogRecord``。production host 在导入应用前安装本模块的 record factory，确保
后来创建的 logger/handler 同样经过脱敏；开发入口不安装，保留原有调试体验。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import logging
import os
from pathlib import Path
import re
from types import TracebackType
from typing import Any

from docrestore.api.log_redaction import redact_token_in_text

_REDACTED_PATH = "<path>"
_REDACTED_FILENAME = "<filename>"
_REDACTED_SECRET = "<redacted>"  # noqa: S105 — 占位符，不是凭据 pragma: allowlist secret

# 完整参数已格式化后再匹配，覆盖 ``image_dir=/...`` 与非绝对的目录值。
_NAMED_PATH_RE = re.compile(
    r"(?i)\b(?:image_dir|output_dir|upload_dir|input_path|output_path|"
    r"file_path|filename|path)\s*=\s*[^\s,;]+",
)
# 不匹配 URL 中 ``://`` 后的 slash；API 路径被打码也不影响诊断的稳定码。
_ABSOLUTE_PATH_RE = re.compile(r"(?<![:/A-Za-z0-9_.-])/(?:[^\s\"'(),;]+)")
_FILENAME_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])[^/\s\"'(),;=]+\."
    r"(?:png|jpe?g|webp|bmp|tiff?|pdf|pptx?|docx?|xlsx?|md|txt|zip|jsonl?)"
    r"(?![A-Za-z0-9_.-])",
)


def _normalize_sensitive_values(
    values: Iterable[str | os.PathLike[str]],
) -> tuple[str, ...]:
    """去空、去重并按长度降序，避免短前缀先替换破坏长值匹配。"""
    normalized = {
        os.fspath(value)
        for value in values
        if os.fspath(value).strip()
    }
    return tuple(sorted(normalized, key=len, reverse=True))


class RuntimeLogRedactor:
    """把 production 日志中的根、secret、文件名和 traceback 路径打码。"""

    def __init__(
        self,
        *,
        roots: Iterable[str | os.PathLike[str]],
        secrets: Iterable[str] = (),
    ) -> None:
        self._roots = _normalize_sensitive_values(roots)
        self._secrets = _normalize_sensitive_values(secrets)

    def redact(self, text: str) -> str:
        """返回脱敏后的文本，不改变调用方原字符串。"""
        redacted = redact_token_in_text(text)
        for secret in self._secrets:
            redacted = redacted.replace(secret, _REDACTED_SECRET)
        for root in self._roots:
            # 根后的相对段同属可识别路径，整体替换，避免只遮根却留下客户文件名。
            redacted = re.sub(
                re.escape(root) + r"(?:/[^\s\"'(),;]*)?",
                _REDACTED_PATH,
                redacted,
            )
        redacted = _NAMED_PATH_RE.sub(
            lambda match: match.group(0).split("=", 1)[0] + "=" + _REDACTED_PATH,
            redacted,
        )
        redacted = _ABSOLUTE_PATH_RE.sub(_REDACTED_PATH, redacted)
        return _FILENAME_RE.sub(_REDACTED_FILENAME, redacted)

    def redact_record(self, record: logging.LogRecord) -> logging.LogRecord:
        """就地改写一条 LogRecord，并保留已知结构化 formatter 的参数契约。"""
        args = record.args
        preserve_uvicorn_formatter_args = (
            record.name in {"uvicorn.access", "uvicorn.error"}
            and isinstance(args, tuple)
            and bool(args)
        )
        if isinstance(args, tuple):
            record.args = tuple(self._redact_arg(item) for item in args)
        elif isinstance(args, dict):
            record.args = {
                key: self._redact_arg(value) for key, value in args.items()
            }
        if preserve_uvicorn_formatter_args:
            # AccessFormatter 会解包五元组；DefaultFormatter 在 TTY 下会改用
            # Logger.makeRecord 之后才注入的 color_message 模板。两者都必须保留
            # 已逐项脱敏的 tuple，否则真实 handler 会抛异常或直接输出 %d/%s。
            record.msg = self.redact(str(record.msg))
        else:
            try:
                rendered = record.getMessage()
            except Exception:  # noqa: BLE001 — 脱敏器不能让业务日志反向打断服务
                rendered = str(record.msg)
            record.msg = self.redact(rendered)
            record.args = ()

        if record.exc_info is not None:
            formatter = logging.Formatter()
            exception_text = formatter.formatException(record.exc_info)
            record.exc_info = None
            record.exc_text = self.redact(exception_text)
        elif record.exc_text:
            record.exc_text = self.redact(record.exc_text)
        return record

    def _redact_arg(self, value: object) -> object:
        """先按参数边界处理 Path/完整根路径，覆盖含空格文件名。"""
        if isinstance(value, os.PathLike):
            return _REDACTED_PATH
        if not isinstance(value, str):
            return value
        if value in self._secrets:
            return _REDACTED_SECRET
        if any(value.startswith(root) for root in self._roots):
            return _REDACTED_PATH
        return self.redact(value)


_original_factory: Callable[..., logging.LogRecord] | None = None
_active_redactor: RuntimeLogRedactor | None = None


def install_runtime_log_redaction(
    *,
    roots: Iterable[str | os.PathLike[str] | Path],
    secrets: Iterable[str] = (),
) -> None:
    """幂等安装进程级 record factory；重复调用只更新脱敏策略。"""
    global _active_redactor, _original_factory  # noqa: PLW0603
    _active_redactor = RuntimeLogRedactor(roots=roots, secrets=secrets)
    if _original_factory is not None:
        return

    _original_factory = logging.getLogRecordFactory()
    upstream = _original_factory

    def _factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = upstream(*args, **kwargs)
        redactor = _active_redactor
        return record if redactor is None else redactor.redact_record(record)

    logging.setLogRecordFactory(_factory)


def _restore_runtime_log_factory_for_tests() -> None:
    """测试隔离辅助；production 不调用。"""
    global _active_redactor, _original_factory  # noqa: PLW0603
    if _original_factory is not None:
        logging.setLogRecordFactory(_original_factory)
    _original_factory = None
    _active_redactor = None


def redact_exception_text(
    redactor: RuntimeLogRedactor,
    exc_type: type[BaseException],
    exc: BaseException,
    traceback: TracebackType | None,
) -> str:
    """供 host 的顶层异常 JSON 使用同一 traceback 脱敏规则。"""
    formatter = logging.Formatter()
    return redactor.redact(formatter.formatException((exc_type, exc, traceback)))
