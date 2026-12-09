# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""离线画布 OCR 命令的输入、配置和资源回收契约。"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from pathlib import Path

import pytest

from docrestore.models import PipelineResult
from docrestore.pipeline.config import PipelineConfig
from scripts import run_canvas_ocr


def _args(tmp_path: Path) -> run_canvas_ocr.CanvasCommand:
    source = tmp_path / "source"
    source.mkdir()
    (source / "page.png").write_bytes(b"fixture")
    models = tmp_path / "models"
    models.mkdir()
    return run_canvas_ocr.CanvasCommand(
        source=source, output=tmp_path / "output", paddle_python=Path(sys.executable),
        paddle_server_python=Path(sys.executable), model_root=models,
        preocr_device="cpu", gpu_id="0", server_port=18291,
    )


def test_command_exposes_ablation_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    arguments = [
        "run_canvas_ocr.py", "source", "output", "--paddle-python", sys.executable,
        "--paddle-server-python", sys.executable,
    ]
    monkeypatch.setattr(sys, "argv", arguments)
    assert run_canvas_ocr._arguments().auto_correct
    monkeypatch.setattr(sys, "argv", [*arguments, "--no-auto-correct"])
    assert not run_canvas_ocr._arguments().auto_correct
    monkeypatch.setattr(sys, "argv", [*arguments, "--pii-review-session", "review.md"])
    assert run_canvas_ocr._arguments().pii_review_session == Path("review.md")
    assert not run_canvas_ocr._arguments().keep_host_addresses
    monkeypatch.setattr(sys, "argv", [*arguments, "--keep-host-addresses"])
    assert run_canvas_ocr._arguments().keep_host_addresses


def test_keep_host_addresses_requires_review_session(tmp_path: Path) -> None:
    args = _args(tmp_path)
    args.keep_host_addresses = True
    with pytest.raises(ValueError, match="需要本机复核会话"):
        run_canvas_ocr._validate(args)
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    args.pii_review_session = directory / "items.md"
    assert run_canvas_ocr._validate(args) == (args.source, args.output)


def test_review_path_must_be_separate_and_single_leaf(tmp_path: Path) -> None:
    args = _args(tmp_path)
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    args.pii_review_session = directory / "items.md"
    assert run_canvas_ocr._validate(args) == (args.source, args.output)
    args.pii_review_session = args.source / "items.md"
    with pytest.raises(ValueError, match="独立于来源"):
        run_canvas_ocr._validate(args)
    args.pii_review_session = directory / "items.md"
    (args.source / "page.png").unlink()
    for name in ("one", "two"):
        child = args.source / name
        child.mkdir()
        (child / "page.png").write_bytes(b"fixture")
    with pytest.raises(ValueError, match="单个照片目录"):
        run_canvas_ocr._validate(args)


@pytest.mark.parametrize("keep_host_addresses", [False, True])
async def test_review_session_cli_returns_only_safe_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    *, keep_host_addresses: bool,
) -> None:
    from docrestore.privacy.layout_review import (
        ReviewItem, active_layout_review, candidate_id, source_digest,
    )

    args = _args(tmp_path)
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    args.pii_review_session = directory / "items.md"
    args.keep_host_addresses = keep_host_addresses
    engine_stopped = threading.Event()

    def complete(cancelled: threading.Event, count: int, retry: bool) -> bool:
        del cancelled, retry
        assert count == 1
        assert engine_stopped.is_set()
        assert args.pii_review_session is not None
        content = args.pii_review_session.read_text("utf-8")
        args.pii_review_session.write_text(
            content.replace("- [ ] 敏感信息", "- [x] 敏感信息"), encoding="utf-8",
        )
        return True

    class FakePipeline:
        def __init__(self, config: PipelineConfig) -> None:
            self.config = config

        def set_engine_manager(self, manager: object) -> None:
            pass

        async def process_tree(
            self, *values: object, **kwargs: object,
        ) -> list[PipelineResult]:
            assert self.config.pii.enable
            assert self.config.pii.redact_host is not keep_host_addresses
            assert self.config.pii.redact_credential
            assert self.config.pii.redact_email
            session = active_layout_review()
            assert session is not None
            source = "name"
            item = ReviewItem(
                id=candidate_id(source_digest(source), 0, 4, "person_name"),
                page=1, line=1, column=1, kind="person_name", context="⟦name⟧",
                requires_mask=False,
            )
            decisions = await asyncio.to_thread(
                session.resolve, source, self.config.pii, "a" * 64, [item],
            )
            assert decisions == {
                item.id: "sensitive",
            }
            return [PipelineResult(
                output_path=args.output / "document.md", markdown="",
            )]

        async def shutdown(self) -> None:
            engine_stopped.set()

    monkeypatch.setattr("docrestore.pipeline.pipeline.Pipeline", FakePipeline)
    monkeypatch.setattr(
        "docrestore.ocr.engine_manager.EngineManager", lambda *_: object(),
    )
    monkeypatch.setattr(run_canvas_ocr, "_wait_for_review", complete)
    await run_canvas_ocr._run(args)
    assert args.pii_review_session.is_file()
    captured = capsys.readouterr()
    assert "已完成" in captured.out
    assert "name" not in captured.out + captured.err
    assert not (args.output / "document.md").exists()


@pytest.mark.parametrize(("command", "expected"), [(b"confirm\n", True),
                                                    (b"cancel\n", False),
                                                    (b"", False)])
def test_review_wait_requires_explicit_confirmation(
    monkeypatch: pytest.MonkeyPatch, command: bytes, *, expected: bool,
) -> None:
    reader, writer = os.pipe()

    class Input:
        def fileno(self) -> int:
            return reader

    monkeypatch.setattr(sys, "stdin", Input())
    try:
        os.write(writer, command)
        os.close(writer)
        assert run_canvas_ocr._wait_for_review(threading.Event(), 1, False) is expected
    finally:
        os.close(reader)


def test_command_rejects_overwrite_and_mixed_sources_and_accepts_gpu_batch(
    tmp_path: Path,
) -> None:
    args = _args(tmp_path)
    assert run_canvas_ocr._validate(args) == (args.source, args.output)
    args.output.mkdir()
    with pytest.raises(ValueError, match="新目录"):
        run_canvas_ocr._validate(args)
    args.output = args.source / "nested"
    with pytest.raises(ValueError, match="新目录"):
        run_canvas_ocr._validate(args)
    args.output = tmp_path / "other"
    (args.source / "extra.pdf").write_bytes(b"fixture")
    with pytest.raises(ValueError, match="只处理照片"):
        run_canvas_ocr._validate(args)
    (args.source / "extra.pdf").unlink()
    (args.source / "page.png").unlink()
    for name in ("one", "two"):
        child = args.source / name
        child.mkdir()
        (child / "page.png").write_bytes(b"fixture")
    args.preocr_device = "gpu"
    assert run_canvas_ocr._validate(args) == (args.source, args.output)
    args.preocr_device = "cpu"
    assert run_canvas_ocr._validate(args) == (args.source, args.output)


@pytest.mark.parametrize("nested", [False, True])
def test_command_rejects_pdf_page_markers_before_output(
    tmp_path: Path, nested: bool,
) -> None:
    args = _args(tmp_path)
    leaf = args.source
    if nested:
        leaf = args.source / "rendered"
        leaf.mkdir()
        (args.source / "page.png").rename(leaf / "page.png")
        photos = args.source / "photos"
        photos.mkdir()
        (photos / "page.png").write_bytes(b"fixture")
    (leaf / ".render_done.json").write_text("{}")
    with pytest.raises(ValueError, match="PDF"):
        run_canvas_ocr._validate(args)
    assert not args.output.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_command_uses_offline_pipeline_and_always_shuts_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: bool,
) -> None:
    args = _args(tmp_path)
    client, server = tmp_path / "client-python", tmp_path / "server-python"
    client.symlink_to(sys.executable)
    server.symlink_to(sys.executable)
    args.paddle_python, args.paddle_server_python = client, server
    observed: dict[str, object] = {}
    for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE",
                "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK",
                "LITELLM_LOCAL_MODEL_COST_MAP"):
        monkeypatch.delenv(key, raising=False)

    class FakePipeline:
        def __init__(self, config: PipelineConfig) -> None:
            assert os.environ["HF_HUB_OFFLINE"] == "1"
            observed["config"] = config

        def set_engine_manager(self, manager: object) -> None:
            observed["manager"] = manager

        async def process_tree(
            self, *values: object, **kwargs: object,
        ) -> list[PipelineResult]:
            observed["call"] = (values, kwargs)
            return [PipelineResult(output_path=args.output / "document.md", markdown="",
                                   error="synthetic failure" if fail else "")]

        async def shutdown(self) -> None:
            observed["shutdown"] = True

    monkeypatch.setattr("docrestore.pipeline.pipeline.Pipeline", FakePipeline)
    monkeypatch.setattr(
        "docrestore.ocr.engine_manager.EngineManager", lambda *_: object(),
    )
    if fail:
        with pytest.raises(RuntimeError, match="文档处理失败"):
            await run_canvas_ocr._run(args)
    else:
        await run_canvas_ocr._run(args)
    config = observed["config"]
    assert isinstance(config, PipelineConfig)
    assert config.ocr.paddle_python == str(client)
    assert config.ocr.paddle_server_python == str(server)
    assert config.canvas_ocr.enable
    assert config.canvas_ocr.device == "cpu"
    assert config.ocr.paddle_server_host == "127.0.0.1"
    assert not config.llm.model
    assert not config.llm.enable_refine
    assert not config.llm.enable_final_refine
    assert not config.llm.enable_gap_fill
    assert observed["shutdown"] is True
    assert "HF_HUB_OFFLINE" not in os.environ
    assert args.output.is_dir()
    assert args.output.stat().st_mode & 0o077 == 0
