# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Production runtime 日志脱敏契约。"""

from __future__ import annotations

from collections.abc import Iterator
from io import StringIO
import logging
from pathlib import Path

import pytest
from uvicorn.logging import AccessFormatter, DefaultFormatter

from docrestore.runtime.logging import (
    RuntimeLogRedactor,
    _restore_runtime_log_factory_for_tests,
    install_runtime_log_redaction,
)


@pytest.fixture(autouse=True)
def _restore_factory() -> Iterator[None]:
    yield
    _restore_runtime_log_factory_for_tests()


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
