# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""Production runtime 日志脱敏契约。"""

from __future__ import annotations

from collections.abc import Iterator
from io import StringIO
import logging
from pathlib import Path
import re
import sys

import pytest
from uvicorn.logging import AccessFormatter, DefaultFormatter

from docrestore.processing import code_diagnostics as code_diagnostics_module
from docrestore.processing import content_crop as content_crop_module
from docrestore.processing import slide_rectify as slide_rectify_module
from docrestore.runtime.logging import (
    RuntimeLogRedactor,
    _restore_runtime_log_factory_for_tests,
    install_runtime_log_redaction,
)

_LOG_FAILURE_RE = re.compile(
    r"RUNTIME_LOG_EXCEPTION; ref=hmac-sha256:[0-9a-f]{64}",
)


@pytest.fixture(autouse=True)
def _restore_factory() -> Iterator[None]:
    yield
    _restore_runtime_log_factory_for_tests()


def test_false_exc_info_still_redacts_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """禁用异常信息时仍执行普通消息脱敏。"""
    marker = "synthetic-private-value"
    record = logging.LogRecord(
        "test", logging.INFO, __file__, 1, "msg=%s", (marker,), None,
    )
    monkeypatch.setattr(record, "exc_info", False)
    RuntimeLogRedactor(roots=[], secrets=[marker]).redact_record(record)
    assert record.getMessage().startswith("msg=")
    assert marker not in record.getMessage()


def test_redacts_root_tail_filename_token_and_exception(tmp_path: Path) -> None:
    """根之后的客户文件名、query token 与 traceback 路径都不可见。"""
    root = tmp_path / "inputs"
    token = "sentinel-secret-token"  # noqa: S105 — 测试哨兵
    redactor = RuntimeLogRedactor(roots=[root], secrets=[token])
    record = logging.LogRecord(
        name="docrestore.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="image_dir=%s file=%s?token=%s secret=%s",
        args=(root / "Acme-contract.pdf", "photo.jpg", token, token),
        exc_info=None,
    )

    redactor.redact_record(record)
    rendered = record.getMessage()

    assert "Acme" not in rendered
    assert "photo.jpg" not in rendered
    assert token not in rendered
    assert "<path>" in rendered


def test_record_factory_applies_to_loggers_created_after_install(
    tmp_path: Path,
) -> None:
    """host 安装后才创建的 uvicorn/业务 logger 也必须被处理。"""
    install_runtime_log_redaction(roots=[tmp_path], secrets=["top-secret"])
    logger = logging.getLogger("docrestore.runtime.late")
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        1,
        "写入 %s key=%s",
        (tmp_path / "customer.png", "top-secret"),
        None,
    )

    rendered = record.getMessage()
    assert str(tmp_path) not in rendered
    assert "customer.png" not in rendered
    assert "top-secret" not in rendered
    assert record.args == ()


def test_exception_info_becomes_stable_reference_without_traceback(
    tmp_path: Path,
) -> None:
    """exc_info 及同时作为 %s 参数的异常均不可回显正文。"""
    root = tmp_path / "inputs"
    token = "exception-token-sentinel"  # noqa: S105 — 测试哨兵
    body = "PRIVATE_EXCEPTION_BODY customer-secret.cc module.py BUILD Makefile"
    install_runtime_log_redaction(roots=[root], secrets=[token])
    try:
        code = compile(
            f'raise RuntimeError("{body} {token}")',
            str(root / "trace-source.py"),
            "exec",
        )
        exec(code, {})  # noqa: S102 — 只执行上方固定测试字节码
    except RuntimeError as exc:
        logger = logging.getLogger("uvicorn.error")
        record = logger.makeRecord(
            logger.name,
            logging.ERROR,
            __file__,
            1,
            f"Exception in ASGI application embedded={body}: %s",
            (exc,),
            sys.exc_info(),
        )

    rendered = DefaultFormatter(use_colors=False).format(record)

    assert "Traceback" not in rendered
    assert body not in rendered
    assert token not in rendered
    assert str(root) not in rendered
    assert record.exc_info is None
    assert _LOG_FAILURE_RE.search(rendered)


def test_cached_and_preformatted_tracebacks_become_stable_references() -> None:
    """formatter 缓存 exc_text 与 Starlette 普通 message 均不能绕过边界。"""
    body = "PRIVATE_TRACEBACK_BODY customer-secret.cc module.py BUILD Makefile"
    traceback_text = (
        "Traceback (most recent call last):\n"
        '  File "/customer/source/module.py", line 1, in <module>\n'
        f"RuntimeError: {body}"
    )
    redactor = RuntimeLogRedactor(roots=[], secrets=[])

    cached_record = logging.LogRecord(
        name="uvicorn.error",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Application shutdown failed",
        args=(),
        exc_info=None,
    )
    cached_record.exc_text = traceback_text
    redactor.redact_record(cached_record)

    message_record = logging.LogRecord(
        name="uvicorn.error",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=traceback_text,
        args=(),
        exc_info=None,
    )
    redactor.redact_record(message_record)

    for record in (cached_record, message_record):
        rendered = DefaultFormatter(use_colors=False).format(record)
        assert "Traceback" not in rendered
        assert body not in rendered
        assert "/customer/source" not in rendered
        assert _LOG_FAILURE_RE.search(rendered)


def test_development_formatter_retains_exception_diagnostics() -> None:
    """development 不安装 production factory，仍保留完整本地诊断。"""
    body = "DEVELOPMENT_EXCEPTION_DETAIL"
    try:
        raise RuntimeError(body)
    except RuntimeError:
        record = logging.LogRecord(
            name="docrestore.development",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="development failure",
            args=(),
            exc_info=sys.exc_info(),
        )

    rendered = logging.Formatter("%(message)s").format(record)

    assert "Traceback" in rendered
    assert body in rendered


def test_post_extra_boundary_redacts_exception_color_message(
    tmp_path: Path,
) -> None:
    """异常摘要必须覆盖 factory 返回后才合并的 Uvicorn 彩色模板。"""
    body = "PRIVATE_COLOR_EXCEPTION_BODY customer-secret.cc"
    install_runtime_log_redaction(roots=[tmp_path])
    logger = logging.getLogger("uvicorn.error")
    try:
        raise RuntimeError(body)
    except RuntimeError:
        record = logger.makeRecord(
            logger.name,
            logging.ERROR,
            __file__,
            1,
            f"plain {body}",
            (),
            sys.exc_info(),
            extra={"color_message": f"colored {body}"},
        )

    rendered = DefaultFormatter(use_colors=True).format(record)

    assert "Traceback" not in rendered
    assert body not in rendered
    assert record.args == ()
    assert _LOG_FAILURE_RE.fullmatch(rendered)
    assert record.__dict__["color_message"] == rendered


def test_post_extra_boundary_redacts_plain_color_message() -> None:
    """无参数的普通 Uvicorn 彩色模板也不能绕过 post-extra 边界。"""
    secret = "COLOR_EXTRA_SECRET_SENTINEL"  # noqa: S105 — 测试哨兵
    install_runtime_log_redaction(roots=[], secrets=[secret])
    logger = logging.getLogger("uvicorn.error")
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        1,
        "safe plain message",
        (),
        None,
        extra={"color_message": f"customer={secret}"},
    )

    rendered = DefaultFormatter(use_colors=True).format(record)

    assert secret not in rendered
    assert secret not in str(record.__dict__["color_message"])
    assert "<redacted>" in rendered
    assert record.args == ()


def test_exception_access_record_keeps_safe_five_tuple() -> None:
    """异常 access record 仍可由真实 AccessFormatter 解包且不泄漏。"""
    body = "PRIVATE_ACCESS_EXCEPTION_BODY customer-secret.cc"
    install_runtime_log_redaction(roots=[])
    logger = logging.getLogger("uvicorn.access")
    try:
        raise RuntimeError(body)
    except RuntimeError:
        record = logger.makeRecord(
            logger.name,
            logging.ERROR,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("client", "GET", f"/{body}", "1.1", 200),
            sys.exc_info(),
            extra={"color_message": f"colored {body}"},
        )

    rendered = AccessFormatter(use_colors=True).format(record)

    assert isinstance(record.args, tuple)
    assert len(record.args) == 5
    assert record.args[4] == 500
    assert "Traceback" not in rendered
    assert body not in rendered
    assert _LOG_FAILURE_RE.search(rendered)


@pytest.mark.parametrize("exception_as_message", [False, True])
def test_preformatted_or_direct_exception_message_becomes_reference(
    exception_as_message: bool,
) -> None:
    """无 exc_info 的 traceback 参数与异常 msg 也必须整体不可逆化。"""
    body = "PRIVATE_MESSAGE_EXCEPTION_BODY customer-secret.cc"
    traceback_text = (
        "Traceback (most recent call last):\n"
        '  File "/customer/module.py", line 1, in <module>\n'
        f"RuntimeError: {body}"
    )
    install_runtime_log_redaction(roots=[])
    logger = logging.getLogger("uvicorn.error")
    message: object = RuntimeError(body) if exception_as_message else "%s"
    args: tuple[object, ...] = () if exception_as_message else (traceback_text,)

    record = logger.makeRecord(
        logger.name,
        logging.ERROR,
        __file__,
        1,
        message,
        args,
        None,
    )
    rendered = DefaultFormatter(use_colors=False).format(record)

    assert "Traceback" not in rendered
    assert body not in rendered
    assert _LOG_FAILURE_RE.fullmatch(rendered)


def test_uvicorn_access_factory_keeps_formatter_tuple_and_redacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """真实 AccessFormatter/handler 可格式化脱敏后的固定五元组。"""
    root = tmp_path / "inputs"
    query_token = "query-token-sentinel"  # noqa: S105 — 测试哨兵
    explicit_secret = "explicit-secret-sentinel"  # noqa: S105 — 测试哨兵
    install_runtime_log_redaction(
        roots=[root],
        secrets=[query_token, explicit_secret],
    )
    logger = logging.getLogger("uvicorn.access")
    path = (
        "/api/v1/tasks/t1/source-images/customer-contract.pdf"
        f"?token={query_token}&input_path={root}/private-source.png"
    )
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        (f"client-{explicit_secret}", "GET", path, "1.1", 200),
        None,
    )

    assert isinstance(record.args, tuple)
    assert len(record.args) == 5
    assert record.args[4] == 200

    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(AccessFormatter(use_colors=False))
    monkeypatch.setattr(logging, "raiseExceptions", True)
    handler.handle(record)
    rendered = stream.getvalue()
    captured = capsys.readouterr()

    assert "--- Logging error ---" not in captured.err
    for sentinel in (
        query_token,
        explicit_secret,
        str(root),
        "customer-contract.pdf",
        "private-source.png",
    ):
        assert sentinel not in repr(record.args)
        assert sentinel not in rendered


def test_parameterized_business_log_formats_and_redacts(tmp_path: Path) -> None:
    """普通参数化日志保留数字格式，并在 formatter 前完成路径脱敏。"""
    install_runtime_log_redaction(roots=[tmp_path])
    logger = logging.getLogger("docrestore.runtime.parameterized")
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        1,
        "processed=%d source=%s",
        (3, tmp_path / "customer-contract.pdf"),
        None,
    )

    rendered = logging.Formatter("%(message)s").format(record)

    assert rendered == "processed=3 source=<path>"
    assert record.args == ()
    assert "customer-contract.pdf" not in rendered


@pytest.mark.parametrize(
    ("message", "args", "color_message", "expected"),
    [
        (
            "Started server process [%d]",
            (123,),
            "Started server process [%d]",
            "Started server process [123]",
        ),
        (
            "Uvicorn running on %s://%s:%d with source=%s",
            ("http", "127.0.0.1", 18146, Path("/runtime/customer.pdf")),
            "Uvicorn running on %s://%s:%d with source=%s",
            "Uvicorn running on http://127.0.0.1:18146 with source=<path>",
        ),
    ],
)
def test_uvicorn_default_formatter_keeps_redacted_parameter_tuple(
    message: str,
    args: tuple[object, ...],
    color_message: str,
    expected: str,
) -> None:
    """TTY 彩色模板可继续消费数值/字符串参数，且不泄露路径。"""
    install_runtime_log_redaction(roots=[Path("/runtime")])
    logger = logging.getLogger("uvicorn.error")
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        1,
        message,
        args,
        None,
        extra={"color_message": color_message},
    )

    rendered = DefaultFormatter(use_colors=True).format(record)

    assert rendered == expected
    assert isinstance(record.args, tuple)
    assert "customer.pdf" not in repr(record.args)
    assert "customer.pdf" not in rendered


@pytest.mark.parametrize(
    "filename",
    ["customer-secret.cc", "module.py", "BUILD", "Makefile"],
)
def test_code_diagnostic_filename_boundary_uses_pathlike_redaction(
    filename: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """真实诊断超大文件 warning 通过 PathLike 边界隐藏代码文件名。"""
    source = tmp_path / "customer-code" / filename
    source.parent.mkdir()
    with source.open("wb") as stream:
        stream.truncate(code_diagnostics_module._DIAG_MIRROR_MAX_FILE_BYTES + 1)
    install_runtime_log_redaction(roots=[tmp_path / "unrelated-runtime-root"])
    caplog.set_level(
        logging.WARNING,
        logger=code_diagnostics_module.__name__,
    )

    result = code_diagnostics_module._mirror_one_file(
        source,
        tmp_path / "shadow" / filename,
        "cpp",
    )

    assert result == 0
    assert filename not in caplog.text
    assert "<path>" in caplog.text


def test_slide_rectify_customer_basename_uses_pathlike_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """含空格且无已知扩展名的客户 basename 也不能依赖字符串正则猜测。"""
    install_runtime_log_redaction(roots=[tmp_path / "unrelated-root"])
    caplog.set_level(logging.INFO, logger=slide_rectify_module.__name__)
    monkeypatch.setattr(
        "docrestore.processing.slide_rectify.cv2.imread",
        lambda _path: object(),
    )
    monkeypatch.setattr(
        slide_rectify_module,
        "detect_slide_quad",
        lambda _image: None,
    )

    slide_rectify_module._rectify_sync(
        Path("Acme merger"),
        tmp_path,
        save_debug=False,
        debug_dir="debug",
        top_extend_ratio=0.0,
    )

    assert "Acme" not in caplog.text
    assert "merger" not in caplog.text
    assert "<path>" in caplog.text


def test_content_crop_customer_basename_uses_pathlike_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """content crop 的明确客户文件名参数必须作为 PathLike 交给日志边界。"""
    install_runtime_log_redaction(roots=[tmp_path / "unrelated-root"])
    caplog.set_level(logging.INFO, logger=content_crop_module.__name__)
    monkeypatch.setattr(
        "docrestore.processing.content_crop.cv2.imread",
        lambda _path: object(),
    )
    monkeypatch.setattr(
        content_crop_module,
        "compute_crop_box",
        lambda _image: None,
    )

    content_crop_module._crop_sync(
        Path("Acme BUILD"),
        tmp_path,
        save_debug=False,
        debug_dir="debug",
    )

    assert "Acme" not in caplog.text
    assert "BUILD" not in caplog.text
    assert "<path>" in caplog.text
