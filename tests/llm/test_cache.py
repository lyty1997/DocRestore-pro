# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""LLMCache 单元测试

覆盖：
- 段级 / 整文档级的 get-put round trip
- 同 text 不同 model / api_base 不得误命中
- truncated=True 的结果绝不落盘（resume 时必须重试）
- enabled=False 行为等价于"永远 miss / 永不 put"
- 配置变化后的 invalidation（换 model 后原 key miss）
- 缓存目录创建失败时静默降级
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from docrestore.llm.cache import LLMCache
from docrestore.models import Gap, RefinedResult
from docrestore.pipeline.config import CustomWord, PIIConfig
from docrestore.privacy.aliases import alias_scope, display_aliases
from docrestore.privacy.guard import PIIGuard


def test_alias_cache_roundtrip_rebinds_only_generated_positions(tmp_path: Path) -> None:
    word, alias = "Project Orchid", 'Morgan "Reed"'
    cfg = PIIConfig(
        enable=True, custom_sensitive_words=[CustomWord(word=word, code=alias)],
    )
    cache = LLMCache(tmp_path)
    guard = PIIGuard(cfg)
    with alias_scope(cfg):
        ref = guard.redact_structured(word)
        assert ref != alias
        text = f"{alias} / {ref}"
        result = RefinedResult(markdown=text, gaps=[Gap("page.jpg", text, ref)])
        cache.put_segment(model="model", api_base="", text=text, result=result)
    with alias_scope(cfg):
        new_ref = guard.redact_structured(word)
        assert new_ref != ref
        assert display_aliases(ref) == ref
        raw = f"{alias} / {alias}"
        assert cache.get_segment(model="model", api_base="", text=raw) is None
        expected = f"{alias} / {new_ref}"
        cached = cache.get_segment(model="model", api_base="", text=expected)
        assert cached == RefinedResult(
            markdown=expected, gaps=[Gap("page.jpg", expected, new_ref)],
        )


def _make_result(
    md: str = "refined",
    *,
    truncated: bool = False,
    gap_count: int = 0,
) -> RefinedResult:
    gaps = [
        Gap(
            after_image=f"{i}.jpg",
            context_before="pre",
            context_after="post",
        )
        for i in range(gap_count)
    ]
    return RefinedResult(markdown=md, gaps=gaps, truncated=truncated)


def _segment_path(cache: LLMCache, text: str) -> Path:
    key = cache._make_key("seg", model="m", api_base="", text=text)
    return cache._path("seg", key)


@pytest.mark.parametrize("private", [False, True])
def test_cache_write_does_not_follow_existing_temporary_link(
    tmp_path: Path, *, private: bool,
) -> None:
    cache = LLMCache(tmp_path / "out" / ".cache" / "config", private=private)
    path = _segment_path(cache, "source")
    outside = tmp_path / "outside.txt"
    sentinel = "synthetic outside data"
    outside.write_text(sentinel, encoding="utf-8")
    old_temporary = path.with_suffix(".json.tmp")
    old_temporary.symlink_to(outside)

    cache.put_segment(model="m", api_base="", text="source", result=_make_result())

    assert outside.read_text("utf-8") == sentinel
    assert old_temporary.is_symlink()
    assert not path.is_symlink()
    assert path.stat().st_mode & 0o077 == 0
    assert cache.get_segment(model="m", api_base="", text="source") == _make_result()


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("kind", ["seg", "slide", "final"])
def test_cache_does_not_read_or_replace_existing_result_link(
    tmp_path: Path, *, private: bool, kind: str,
) -> None:
    cache = LLMCache(tmp_path / "out" / ".cache" / "config", private=private)
    key = cache._make_key(kind, model="m", api_base="", text="source")
    path = cache._path(kind, key)
    outside = tmp_path / "outside.json"
    contents = '{"markdown": "synthetic outside data", "gaps": []}'
    outside.write_text(contents, encoding="utf-8")
    path.symlink_to(outside)

    if kind == "final":
        assert cache.get_final(model="m", api_base="", markdown="source") is None
        cache.put_final(
            model="m", api_base="", markdown="source", result=_make_result(),
        )
    else:
        slide = kind == "slide"
        assert cache.get_segment(
            model="m", api_base="", text="source", slide=slide,
        ) is None
        cache.put_segment(
            model="m", api_base="", text="source", result=_make_result(), slide=slide,
        )
    assert path.is_symlink()
    assert outside.read_text("utf-8") == contents


def test_private_cache_rejects_hard_links_and_insecure_file_permissions(
    tmp_path: Path,
) -> None:
    cache = LLMCache(tmp_path / "out" / ".cache" / "config", private=True)
    path = _segment_path(cache, "source")
    outside = tmp_path / "outside.json"
    outside.write_text('{"markdown": "external", "gaps": []}', encoding="utf-8")
    outside.chmod(0o600)
    os.link(outside, path)
    assert cache.get_segment(model="m", api_base="", text="source") is None
    path.unlink()

    cache.put_segment(model="m", api_base="", text="source", result=_make_result())
    path.chmod(0o644)
    assert cache.get_segment(model="m", api_base="", text="source") is None


@pytest.mark.skipif(
    not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"),
    reason="平台不支持非阻塞 FIFO 测试",
)
def test_cache_rejects_fifo_without_waiting_for_a_writer(tmp_path: Path) -> None:
    cache = LLMCache(tmp_path / ".cache" / "config", private=True)
    os.mkfifo(_segment_path(cache, "source"), 0o600)
    assert cache.get_segment(model="m", api_base="", text="source") is None


def test_private_cache_errors_do_not_log_paths_or_exception_details(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "SYNTHETIC_PRIVATE_PATH_MARKER"
    blocked = tmp_path / marker
    blocked.write_text("file instead of directory", encoding="utf-8")
    caplog.set_level(logging.WARNING)
    cache = LLMCache(blocked / "child", private=True)
    assert not cache.enabled
    assert marker not in caplog.text

    caplog.clear()
    blocked.unlink()
    cache = LLMCache(tmp_path / marker / "cache" / "config", private=True)
    path = _segment_path(cache, "source")
    path.write_text("invalid json", encoding="utf-8")
    path.chmod(0o600)
    assert cache.get_segment(model="m", api_base="", text="source") is None
    assert marker not in caplog.text

    caplog.clear()
    path.write_bytes(b"\xff")
    assert cache.get_segment(model="m", api_base="", text="source") is None
    assert marker not in caplog.text


def test_private_cache_write_failure_cleans_temporary_without_logging_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "SYNTHETIC_PRIVATE_EXCEPTION_MARKER"
    cache = LLMCache(tmp_path / ".cache" / "config", private=True)
    caplog.set_level(logging.WARNING)

    def fail_replace(self: Path, target: Path) -> Path:
        del self, target
        raise OSError(marker)

    monkeypatch.setattr(Path, "replace", fail_replace)
    cache.put_segment(model="m", api_base="", text="source", result=_make_result())
    assert not list(cache._dir.iterdir())
    assert marker not in caplog.text
    assert "写入失败" in caplog.text


def test_without_nofollow_private_cache_misses_and_normal_cache_checks_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = LLMCache(tmp_path / "private" / "cache" / "config", private=True)
    normal = LLMCache(tmp_path / "normal" / "cache" / "config")
    for cache in (private, normal):
        cache.put_segment(model="m", api_base="", text="source", result=_make_result())
    outside = tmp_path / "outside.json"
    outside.write_text('{"markdown": "external"}', encoding="utf-8")

    with monkeypatch.context() as patch:
        patch.delattr(os, "O_NOFOLLOW", raising=False)
        assert private.get_segment(model="m", api_base="", text="source") is None
        assert normal.get_segment(
            model="m", api_base="", text="source",
        ) == _make_result()
        path = _segment_path(normal, "source")
        path.unlink()
        path.symlink_to(outside)
        assert normal.get_segment(model="m", api_base="", text="source") is None


class TestSegmentCache:
    def test_discard_only_segments_used_by_this_instance(self, tmp_path: Path) -> None:
        old = LLMCache(tmp_path)
        for text in ("used", "unrelated"):
            old.put_segment(model="m", api_base="", text=text, result=_make_result())
        old.put_segment(model="m", api_base="", text="slide", result=_make_result(),
                        slide=True)
        old.put_final(model="m", api_base="", markdown="final", result=_make_result())
        current = LLMCache(tmp_path)
        assert current.get_segment(model="m", api_base="", text="used") is not None
        current.put_segment(model="m", api_base="", text="new", result=_make_result())
        current.discard_used_segments()
        assert old.get_segment(model="m", api_base="", text="used") is None
        assert old.get_segment(model="m", api_base="", text="new") is None
        assert old.get_segment(model="m", api_base="", text="unrelated") is not None
        assert old.get_segment(
            model="m", api_base="", text="slide", slide=True,
        ) is not None
        assert old.get_final(model="m", api_base="", markdown="final") is not None

    def test_put_then_get_roundtrip(self, tmp_path: Path) -> None:
        cache = LLMCache(tmp_path / ".llm_cache")
        assert cache.enabled
        r = _make_result("refined text", gap_count=2)
        cache.put_segment(
            model="openai/glm-5", api_base="", text="raw", result=r,
        )
        hit = cache.get_segment(
            model="openai/glm-5", api_base="", text="raw",
        )
        assert hit is not None
        assert hit.markdown == "refined text"
        assert len(hit.gaps) == 2
        assert hit.gaps[0].after_image == "0.jpg"
        assert hit.truncated is False

    def test_different_text_misses(self, tmp_path: Path) -> None:
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="", text="A", result=_make_result(),
        )
        assert cache.get_segment(
            model="m", api_base="", text="B",
        ) is None

    def test_different_model_misses(self, tmp_path: Path) -> None:
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m1", api_base="", text="X", result=_make_result(),
        )
        assert cache.get_segment(
            model="m2", api_base="", text="X",
        ) is None

    def test_different_api_base_misses(self, tmp_path: Path) -> None:
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="https://a/v1",
            text="X", result=_make_result(),
        )
        assert cache.get_segment(
            model="m", api_base="https://b/v1", text="X",
        ) is None

    def test_truncated_result_never_stored(self, tmp_path: Path) -> None:
        """这是关键不变式：截断结果写进去 → resume 永远拿半截输出。"""
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="",
            text="raw",
            result=_make_result("half", truncated=True),
        )
        assert cache.get_segment(
            model="m", api_base="", text="raw",
        ) is None


class TestFinalCache:
    def test_put_then_get_roundtrip(self, tmp_path: Path) -> None:
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_final(
            model="m", api_base="",
            markdown="raw doc",
            result=_make_result("clean doc"),
        )
        hit = cache.get_final(
            model="m", api_base="", markdown="raw doc",
        )
        assert hit is not None
        assert hit.markdown == "clean doc"

    def test_segment_and_final_are_separate_namespaces(
        self, tmp_path: Path,
    ) -> None:
        """同 text 分别写 segment 和 final，查询互不干扰。"""
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="", text="same",
            result=_make_result("seg_out"),
        )
        cache.put_final(
            model="m", api_base="", markdown="same",
            result=_make_result("final_out"),
        )
        seg_hit = cache.get_segment(
            model="m", api_base="", text="same",
        )
        fin_hit = cache.get_final(
            model="m", api_base="", markdown="same",
        )
        assert seg_hit is not None
        assert seg_hit.markdown == "seg_out"
        assert fin_hit is not None
        assert fin_hit.markdown == "final_out"


class TestSlideCache:
    def test_slide_roundtrip(self, tmp_path: Path) -> None:
        """slide=True 段缓存 put/get round trip。"""
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="", text="raw",
            result=_make_result("slide_out"), slide=True,
        )
        hit = cache.get_segment(
            model="m", api_base="", text="raw", slide=True,
        )
        assert hit is not None
        assert hit.markdown == "slide_out"

    def test_slide_and_segment_separate_namespaces(
        self, tmp_path: Path,
    ) -> None:
        """同 text + 同 model：PPT slide 与文档分段缓存各走独立命名空间。

        回归（max-effort review #2 配套）：slide 用 SLIDE_REFINE_SYSTEM_PROMPT，
        与文档分段 prompt 不同，必须独立 key，否则一页幻灯片可能命中文档段缓存
        （另一套 prompt 产出）而拿到错误正文。
        """
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="", text="same",
            result=_make_result("doc_out"),
        )
        cache.put_segment(
            model="m", api_base="", text="same",
            result=_make_result("slide_out"), slide=True,
        )
        doc_hit = cache.get_segment(model="m", api_base="", text="same")
        slide_hit = cache.get_segment(
            model="m", api_base="", text="same", slide=True,
        )
        assert doc_hit is not None
        assert slide_hit is not None
        assert doc_hit.markdown == "doc_out"
        assert slide_hit.markdown == "slide_out"
        # 独立文件前缀，互不覆盖
        assert list((tmp_path / ".llm_cache").glob("slide_*.json"))
        assert list((tmp_path / ".llm_cache").glob("seg_*.json"))


class TestDisabled:
    def test_disabled_never_hits(self, tmp_path: Path) -> None:
        cache = LLMCache(tmp_path / ".llm_cache", enabled=False)
        cache.put_segment(
            model="m", api_base="", text="X",
            result=_make_result(),
        )
        assert cache.get_segment(
            model="m", api_base="", text="X",
        ) is None
        # 目录不应被创建（disabled 完全无副作用）
        assert not (tmp_path / ".llm_cache").exists()


class TestCorruptedCacheFile:
    def test_broken_json_is_treated_as_miss(
        self, tmp_path: Path,
    ) -> None:
        """手工塞一个坏 json 文件，读取应静默降级为 miss。"""
        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="", text="valid",
            result=_make_result(),
        )
        # 找到刚写入的文件，破坏内容
        files = list((tmp_path / ".llm_cache").glob("seg_*.json"))
        assert len(files) == 1
        files[0].write_text("{ not json", encoding="utf-8")
        assert cache.get_segment(
            model="m", api_base="", text="valid",
        ) is None


class TestPromptFingerprint:
    def test_prompt_change_invalidates(
        self, tmp_path: Path, monkeypatch: object,
    ) -> None:
        """monkeypatch REFINE_SYSTEM_PROMPT 改动后，原 key 不再命中。

        防止"改 prompt 后仍拿旧结果"的陷阱。
        """
        from docrestore.llm import prompts

        cache = LLMCache(tmp_path / ".llm_cache")
        cache.put_segment(
            model="m", api_base="", text="raw",
            result=_make_result("with_v1_prompt"),
        )
        # hit
        assert cache.get_segment(
            model="m", api_base="", text="raw",
        ) is not None

        # 改 prompt → 新 fingerprint → miss
        import pytest
        mp = pytest.MonkeyPatch()
        try:
            mp.setattr(
                prompts, "REFINE_SYSTEM_PROMPT",
                "TOTALLY DIFFERENT PROMPT",
            )
            assert cache.get_segment(
                model="m", api_base="", text="raw",
            ) is None
        finally:
            mp.undo()
