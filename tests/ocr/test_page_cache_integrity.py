# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""以真实 OCR 缓存、裁图及交付路径核验换版，仅替换模型推理。"""

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from docrestore.models import PageOCR
from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine
from docrestore.output.renderer import PageReferences
from docrestore.pipeline.config import OCRConfig
from docrestore.processing.cleaner import OCRCleaner
from scripts.deepseek_ocr_worker import Worker


async def _infer(path: Path, output: Path, text: str) -> dict[str, object]:
    async def generate(*args: object) -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(outputs=[SimpleNamespace(text=text)])

    worker = Worker()
    worker._preprocessor = MagicMock()
    worker._preprocessor.load_image.side_effect = lambda source: (
        Image.open(source).convert("RGB")
    )
    worker._engine = SimpleNamespace(generate=generate)
    with patch.object(worker, "_save_visualization"):
        return await worker._process_one_image(str(path), str(output))


_IMAGE = "<|ref|>image<|/ref|><|det|>[[0,0,620,620]]<|/det|>"


@pytest.mark.parametrize("batch", [1, 2])
async def test_worker_reading_another_version_cannot_sign_restored_input(
    tmp_path: Path, batch: int,
) -> None:
    source = tmp_path / "page.png"
    Image.new("RGB", (30, 30), "red").save(source)
    original = source.read_bytes()
    engine = DeepSeekOCR2Engine(OCRConfig(ocr_batch_size=batch))

    async def send(cmd: dict[str, object]) -> dict[str, object]:
        Image.new("RGB", (30, 30), "blue").save(source)
        try:
            item = await _infer(source, tmp_path, "blue")
            return item if batch == 1 else {"ok": True, "results": [item]}
        finally:
            source.write_bytes(original)

    with (
        patch.object(engine, "_send_command", side_effect=send),
        pytest.raises(RuntimeError, match="输入"),
    ):
        await engine.ocr_batch([source], tmp_path)
    assert not (tmp_path / "page_OCR/.deepseek-cache.json").exists()


@pytest.mark.parametrize("change", ["reverse", "directory", "extra", "unproven", "ok"])
async def test_batch_response_checks_each_page_before_cache_commit(
    tmp_path: Path, change: str,
) -> None:
    paths = [tmp_path / name for name in ("a.png", "b.png")]
    for path in paths:
        Image.new("RGB", (20, 30)).save(path)
    items = [await _infer(path, tmp_path, path.name) for path in paths]
    if change == "reverse":
        items.reverse()
    elif change == "extra":
        items.append(items[0])
    elif change == "directory":
        items[1]["ocr_dir"] = items[0]["ocr_dir"]
    elif change == "unproven":
        items[0].pop("input_sha256", None)
    engine = DeepSeekOCR2Engine(OCRConfig(ocr_batch_size=2))
    reply = {"ok": True, "results": items}
    with patch.object(engine, "_send_command", return_value=reply):
        if change == "ok":
            pages = await engine.ocr_batch(paths, tmp_path)
            assert [p.raw_text for p in pages] == ["a.png", "b.png"]
            assert pages[0].ocr_input_sha256 == hashlib.sha256(
                paths[0].read_bytes(),
            ).hexdigest()
        else:
            with pytest.raises(RuntimeError, match="输入|页数不一致"):
                await engine.ocr_batch(paths, tmp_path)
            assert not list(tmp_path.rglob(".deepseek-cache.json"))


def _publish(page: PageOCR, output: Path) -> tuple[str, bytes]:
    references = PageReferences(private=False)
    _, key = references.register(page)
    (output / "images").mkdir(exist_ok=True)
    name = references.copy_image(key, "images/0.jpg", output)
    return name, (output / name).read_bytes() if name else b""


@pytest.mark.parametrize("batch", [1, 2])
@pytest.mark.parametrize("change", ["none", "edited", "missing", "post_lookup"])
async def test_deepseek_cache_replays_only_current_crops(
    tmp_path: Path, batch: int, change: str,
) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (30, 30), "red").save(source)
    engine = DeepSeekOCR2Engine(OCRConfig(ocr_batch_size=batch))

    async def run() -> PageOCR:
        if batch == 1:
            return await engine.ocr(source, tmp_path)
        page, = await engine.ocr_batch([source], tmp_path)
        return page

    async def worker(cmd: dict[str, object]) -> dict[str, object]:
        response = await _infer(source, tmp_path, "body\n" + _IMAGE)
        return response if batch == 1 else {"ok": True, "results": [response]}

    with patch.object(engine, "_send_command", side_effect=worker) as send:
        first = await run()
        crop = tmp_path / "source_OCR/images/0.jpg"
        expected = crop.read_bytes()
        if change == "edited":
            Image.new("RGB", (18, 18), "blue").save(crop)
        elif change == "missing":
            crop.unlink()
        replay = await run()
        assert send.call_count == (2 if change in {"edited", "missing"} else 1)
        if change == "post_lookup":
            crop.write_bytes(b"later replacement")
            assert not _publish(replay, tmp_path)[0]
        else:
            assert _publish(replay, tmp_path)[1] == expected
            assert replay.regions == first.regions
            assert replay.regions


@pytest.mark.parametrize("body", ["", "verified body"])
async def test_cleaning_uses_verified_engine_body(tmp_path: Path, body: str) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (30, 30), "red").save(source)
    engine = DeepSeekOCR2Engine(OCRConfig())
    response = await _infer(source, tmp_path, body)
    with patch.object(engine, "_send_command", return_value=response):
        page = await engine.ocr(source, tmp_path)
    (tmp_path / "source_OCR/result.mmd").write_text("different version")
    await OCRCleaner().clean(page)
    assert page.text.strip() == body


async def test_deepseek_failed_crop_cannot_publish_previous_file(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (30, 30), "red").save(source)
    crop = tmp_path / "source_OCR/images/0.jpg"
    crop.parent.mkdir(parents=True)
    crop.write_bytes(b"previous crop")
    engine = DeepSeekOCR2Engine(OCRConfig())
    body = "body\n" + _IMAGE.replace("620,620", "0,0") + "\n" + _IMAGE
    response = await _infer(source, tmp_path, body)
    with patch.object(engine, "_send_command", return_value=response):
        page = await engine.ocr(source, tmp_path)
    assert not _publish(page, tmp_path)[0]
    assert page.regions[0].cropped_path is None
    assert page.regions[1].cropped_path == crop.with_name("1.jpg")


async def test_deepseek_one_tag_with_two_crops_keeps_both(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (30, 30), "red").save(source)
    response = await _infer(
        source, tmp_path, _IMAGE.replace("]]", "],[620,620,999,999]]"),
    )
    assert str(response["raw_text"]).split() == [
        "![](images/0.jpg)", "![](images/1.jpg)",
    ]
