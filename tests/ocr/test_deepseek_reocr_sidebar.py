# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""缺口重识别沿用任务的侧栏过滤配置。"""

import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
from docrestore.ocr.column_filter import ColumnFilter
from docrestore.pipeline.config import OCRConfig
from scripts import deepseek_ocr_worker
from scripts.deepseek_ocr_worker import Worker


def _grounded_page() -> tuple[str, list[str], list[str]]:
    navigation = [f"菜单项目{i}" for i in range(6)]
    body = [f"正文记录{i}" for i in range(10)]
    blocks = []
    for i, value in enumerate(navigation):
        y = 120 + i * 100
        blocks.append(
            f"<|ref|>text<|/ref|><|det|>[[10,{y},200,{y + 20}]]<|/det|>\n{value}",
        )
    for i, value in enumerate(body):
        y = 120 + i * 75
        blocks.append(
            f"<|ref|>text<|/ref|><|det|>[[250,{y},750,{y + 30}]]<|/det|>\n{value}",
        )
    return "\n".join(blocks), navigation, body


async def test_engine_passes_reocr_filter_options() -> None:
    engine = DeepSeekOCR2Engine(OCRConfig(
        enable_column_filter=True, column_filter_min_sidebar=6,
    ))
    engine._resync_if_needed = AsyncMock()  # type: ignore[method-assign]
    engine._send_command = AsyncMock(  # type: ignore[method-assign]
        return_value={"ok": True, "raw_text": "正文"},
    )
    assert await engine.reocr_page(Path("page.png")) == "正文"
    engine._send_command.assert_awaited_once_with({
        "cmd": "reocr_page",
        "image_path": "page.png",
        "enable_column_filter": True,
        "column_filter_min_sidebar": 6,
    })


@pytest.mark.parametrize("enabled", [True, False])
async def test_worker_reocr_uses_same_column_filter(
    tmp_path: Path, enabled: bool,
) -> None:
    page, navigation, body = _grounded_page()
    worker = Worker()
    worker._engine = object()
    worker._preprocessor = MagicMock()
    worker._preprocessor.load_image.return_value = Image.new("RGB", (1000, 1000))
    worker._reocr = AsyncMock(return_value=page)  # type: ignore[method-assign]

    source = tmp_path / "page.png"
    worker._preprocessor.load_image.return_value.save(source)
    response = await worker.handle_reocr_page(
        str(source), enable_column_filter=enabled, column_filter_min_sidebar=5,
    )
    assert response["ok"] is True
    assert response["input_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    text = str(response["raw_text"])
    assert all(value in text for value in body)
    assert all((value in text) is not enabled for value in navigation)


async def test_worker_reocr_can_crop_again_without_writing_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    page, _, body = _grounded_page()
    worker = Worker()
    worker._engine = object()
    worker._preprocessor = MagicMock()
    worker._preprocessor.load_image.return_value = Image.new("RGB", (1000, 1000))
    worker._reocr = AsyncMock(side_effect=[page, body[0]])  # type: ignore[method-assign]
    monkeypatch.setattr(ColumnFilter, "needs_reocr", lambda *_: True)

    source = tmp_path / "page.png"
    worker._preprocessor.load_image.return_value.save(source)
    response = await worker.handle_reocr_page(str(source), enable_column_filter=True)
    assert response["raw_text"] == body[0]
    assert worker._reocr.await_count == 2
    cropped = worker._reocr.await_args_list[1].args[0]
    assert 0 < cropped.size[0] < 1000
    assert list(tmp_path.iterdir()) == [source]


def test_worker_dispatch_passes_reocr_filter_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = MagicMock()
    worker.handle_reocr_page = AsyncMock(return_value={"ok": True, "raw_text": "正文"})
    worker.handle_shutdown = AsyncMock(return_value={"ok": True})
    requests = iter([
        {
            "cmd": "reocr_page", "image_path": "page.png", "seq": 1,
            "enable_column_filter": True, "column_filter_min_sidebar": 6,
        },
        {"cmd": "shutdown", "seq": 2},
    ])
    monkeypatch.setattr(deepseek_ocr_worker, "Worker", lambda: worker)
    monkeypatch.setattr(deepseek_ocr_worker, "_recv", lambda: next(requests))
    monkeypatch.setattr(deepseek_ocr_worker, "_send", lambda *_args, **_kwargs: None)
    deepseek_ocr_worker.main()
    worker.handle_reocr_page.assert_awaited_once_with(
        image_path="page.png", enable_column_filter=True, column_filter_min_sidebar=6,
    )
