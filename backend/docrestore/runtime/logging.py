# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux production runtime 的进程级日志脱敏。

应用内部与第三方 worker 的历史日志仍可能把输入文件名、绝对路径或异常 traceback
写进 ``LogRecord``。production host 在导入应用前安装本模块的 ``Logger.makeRecord``
后置边界，确保 ``extra`` 已合并后再统一脱敏；开发入口不安装，保留原有调试体验。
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
from docrestore.privacy.sanitization import stable_failure_summary

_REDACTED_PATH = "<path>"
_REDACTED_FILENAME = "<filename>"
_REDACTED_SECRET = "<redacted>"  # noqa: S105 — 占位符，不是凭据 pragma: allowlist secret
_RUNTIME_LOG_EXCEPTION = "RUNTIME_LOG_EXCEPTION"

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
_TRACEBACK_TEXT_RE = re.compile(
    r"Traceback \(most recent call last\):",
)
_UVICORN_ACCESS_MESSAGE = '%s - "%s %s HTTP/%s" %d'


def _stable_log_failure(detail: str | BaseException) -> str:
    """把任意异常诊断收敛为稳定码与进程内 HMAC 引用。"""
    try:
        return stable_failure_summary(_RUNTIME_LOG_EXCEPTION, detail)
    except BaseException:  # noqa: BLE001 — 恶意 __str__ 也不得穿透隐私边界
        failure_type = type(detail)
        type_name = f"{failure_type.__module__}.{failure_type.__qualname__}"
        return stable_failure_summary(_RUNTIME_LOG_EXCEPTION, type_name)


def _traceback_summary(value: object) -> str | None:
    """识别异常对象或已格式化 traceback，并返回不可逆引用。"""
    if isinstance(value, BaseException):
        return _stable_log_failure(value)
    if isinstance(value, str) and _TRACEBACK_TEXT_RE.search(value):
        return _stable_log_failure(value)
    return None


def _record_failure_summary(record: logging.LogRecord) -> str | None:
    """从完整 LogRecord 中识别异常、traceback 或 stack_info。"""
    if record.exc_info is not None:
        exception = record.exc_info[1]
        return _stable_log_failure(
            exception
            if isinstance(exception, BaseException)
            else "invalid-exc-info"
        )
    if record.exc_text:
        return _stable_log_failure(record.exc_text)
    if record.stack_info:
        return _stable_log_failure(record.stack_info)

    candidates: list[object] = [record.msg]
    if isinstance(record.args, tuple):
        candidates.extend(record.args)
    elif isinstance(record.args, dict):
        candidates.extend(record.args.values())
    color_message = record.__dict__.get("color_message")
    if color_message is not None:
        candidates.append(color_message)
    return next(
        (
            summary
            for candidate in candidates
            if (summary := _traceback_summary(candidate)) is not None
        ),
        None,
    )


def _is_uvicorn_access_record(record: logging.LogRecord) -> bool:
    """只为真实 AccessFormatter 五元组保留结构化参数。"""
    return (
        record.name == "uvicorn.access"
        and isinstance(record.args, tuple)
        and len(record.args) == 5
    )


def _replace_failure_record(
    record: logging.LogRecord,
    *,
    summary: str,
    is_access_record: bool,
    has_color_message: bool,
) -> None:
    """整条替换失败记录，同时保持 Uvicorn formatter 的固定形状。"""
    if is_access_record:
        record.msg = _UVICORN_ACCESS_MESSAGE
        record.args = (summary, "ERROR", _REDACTED_PATH, "1.1", 500)
        if has_color_message:
            record.__dict__["color_message"] = _UVICORN_ACCESS_MESSAGE
        return
    record.msg = summary
    record.args = ()
    if has_color_message:
        record.__dict__["color_message"] = summary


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
        """在 extra 合并后改写 LogRecord，并保留结构化 formatter 契约。"""
        failure_summary = _record_failure_summary(record)
        color_message = record.__dict__.get("color_message")
        # production 绝不把 traceback 或 stack_info 交给 formatter。
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        is_access_record = _is_uvicorn_access_record(record)
        if failure_summary is not None:
            _replace_failure_record(
                record,
                summary=failure_summary,
                is_access_record=is_access_record,
                has_color_message=color_message is not None,
            )
            return record

        args = record.args
        preserve_uvicorn_formatter_args = (
            is_access_record
            or (
                record.name == "uvicorn.error"
                and color_message is not None
                and isinstance(args, tuple)
                and bool(args)
            )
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
            if color_message is not None:
                record.__dict__["color_message"] = self.redact(
                    str(color_message),
                )
        else:
            try:
                rendered = record.getMessage()
            except Exception:  # noqa: BLE001 — 脱敏器不能让业务日志反向打断服务
                rendered = str(record.msg)
            record.msg = self.redact(rendered)
            record.args = ()
            if color_message is not None:
                # DefaultFormatter(use_colors=True) 会优先选 extra 中的
                # color_message；即使没有位置参数，也必须同步脱敏，不能只改 msg。
                record.__dict__["color_message"] = self.redact(
                    str(color_message),
                )

        return record

    def _redact_arg(self, value: object) -> object:
        """先按参数边界处理 Path/完整根路径，覆盖含空格文件名。"""
        if isinstance(value, BaseException):
            return _stable_log_failure(value)
        if isinstance(value, os.PathLike):
            return _REDACTED_PATH
        if not isinstance(value, str):
            return value
        if value in self._secrets:
            return _REDACTED_SECRET
        if any(value.startswith(root) for root in self._roots):
            return _REDACTED_PATH
        return self.redact(value)


_original_make_record: Callable[..., logging.LogRecord] | None = None
_active_redactor: RuntimeLogRedactor | None = None


def install_runtime_log_redaction(
    *,
    roots: Iterable[str | os.PathLike[str] | Path],
    secrets: Iterable[str] = (),
) -> None:
    """幂等安装 post-extra record 边界；重复调用只更新脱敏策略。"""
    global _active_redactor, _original_make_record  # noqa: PLW0603
    _active_redactor = RuntimeLogRedactor(roots=roots, secrets=secrets)
    if _original_make_record is not None:
        return

    _original_make_record = logging.Logger.makeRecord
    upstream = _original_make_record

    def _make_record(
        logger: logging.Logger,
        *args: Any,
        **kwargs: Any,
    ) -> logging.LogRecord:
        record = upstream(logger, *args, **kwargs)
        redactor = _active_redactor
        return record if redactor is None else redactor.redact_record(record)

    setattr(logging.Logger, "makeRecord", _make_record)  # noqa: B010


def _restore_runtime_log_factory_for_tests() -> None:
    """测试隔离辅助；production 不调用。"""
    global _active_redactor, _original_make_record  # noqa: PLW0603
    if _original_make_record is not None:
        setattr(logging.Logger, "makeRecord", _original_make_record)  # noqa: B010
    _original_make_record = None
    _active_redactor = None


def redact_exception_text(
    redactor: RuntimeLogRedactor,
    exc_type: type[BaseException],
    exc: BaseException,
    traceback: TracebackType | None,
) -> str:
    """供顶层边界把异常收敛为同一不可逆诊断引用。"""
    del redactor, exc_type, traceback
    return _stable_log_failure(exc)
