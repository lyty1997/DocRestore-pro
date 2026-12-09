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

"""出云闸口（#67）测试：fail-closed 拒发（堵 N1）+ 仅实体兜底（堵 N2）。

断言一律从输入派生（构造的人名/机构名），不写死数据集标识符。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import litellm

from docrestore.llm.cloud import CloudLLMRefiner
from docrestore.llm.egress_gate import (
    CloudEgressBlockedError,
    CloudEgressPolicy,
    current_egress_policy,
    egress_checked_texts,
    egress_scope,
    enforce_egress,
)
from docrestore.llm.local import LocalLLMRefiner
from docrestore.models import Gap, RefineContext
from docrestore.pipeline.config import CustomWord, LLMConfig, PIIConfig
from docrestore.privacy import document as document_mod
from docrestore.privacy.guard import PIIGuard
from docrestore.privacy.ner import EntityOccurrence, NERUnavailableError
from docrestore.privacy.redactor import EntityLexicon

# 测试用人名/机构名（断言从此派生：脱敏后这些原串不得出现，占位符须出现）
_PERSON = "张三"
_ORG = "示例机构"


def _make_response(content: str = "ok") -> SimpleNamespace:
    message = SimpleNamespace(content=content)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(choices=[choice])


def _make_context() -> RefineContext:
    return RefineContext(
        segment_index=1, total_segments=1,
        overlap_before="", overlap_after="",
    )


def _make_gap() -> Gap:
    return Gap(
        after_image="b.jpg", context_before="before", context_after="after",
    )


def _pii_cfg() -> PIIConfig:
    return PIIConfig(
        enable=True, redact_person_name=True, redact_org_name=True,
    )


def _lexicon() -> EntityLexicon:
    return EntityLexicon(person_names=(_PERSON,), org_names=(_ORG,))


def _policy(*, block_cloud: bool, with_pii: bool = True) -> CloudEgressPolicy:
    cfg = _pii_cfg()
    return CloudEgressPolicy(
        block_cloud=block_cloud,
        lexicon=_lexicon() if with_pii else None,
        guard=PIIGuard(cfg) if with_pii else None,
        pii_enabled=with_pii,
        document_mode=False,
    )


async def test_document_egress_checks_actual_messages_and_prediction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未登记来源不能借用首窗词表，实际传输两种载荷均做位置检查。"""
    name = "Rowan Alder"
    person = f"A colleague met {name} yesterday."
    technical = f"The {name} protocol is enabled."

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(person)
            if start < 0:
                return ()
            start += person.index(name)
            return (EntityOccurrence(start, start + len(name), "person_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PIIConfig(enable=True, redact_person_name=True, redact_org_name=False)
    refiner = CloudLLMRefiner(LLMConfig(model="stub", api_key="fixture"))
    payload: dict[str, object] = {
        "messages": [
            {"role": "system", "content": f"{person}\n{technical}"},
            {"role": "user", "content": f"{person}\n{technical}"},
        ],
        "prediction": {"type": "content", "content": f"{person}\n{technical}"},
    }
    send = AsyncMock(return_value=_make_response())
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    with egress_scope(CloudEgressPolicy(
        guard=PIIGuard(cfg), pii_enabled=True, document_mode=True,
    )):
        await refiner._call_llm(payload)
    sent = send.await_args
    assert sent is not None
    for text in (sent.kwargs["messages"][0]["content"],
                 sent.kwargs["messages"][1]["content"],
                 sent.kwargs["prediction"]["content"]):
        assert person not in text
        assert technical in text


@pytest.mark.parametrize("target", ["", "http://127.0.0.1:11434/v1", "https://model.invalid/v1"])
async def test_document_all_targets_check_retry_gap_and_prediction(
    monkeypatch: pytest.MonkeyPatch, target: str,
) -> None:
    """使用真实提示构造器，逐字段检查传输实际收到的分段、重试、整篇和补缺请求。"""
    words = [f"SyntheticMarker{i}" for i in range(7)]
    cfg = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word=word, code=f"Public{i}") for i, word in enumerate(words)
    ])
    refiner = LocalLLMRefiner(LLMConfig(
        provider="local", model="mock", api_base=target, enable_prediction=True,
    ))
    send = AsyncMock(return_value=_make_response())
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    ctx = RefineContext(segment_index=1, total_segments=2,
                        overlap_before=words[1], overlap_after=words[2])
    with egress_scope(CloudEgressPolicy(
        guard=PIIGuard(cfg), pii_enabled=True, document_mode=True,
    )):
        await refiner.refine(words[0], ctx)
        await refiner.refine(words[0], RefineContext(
            segment_index=1, total_segments=2, overlap_before=words[1],
            overlap_after=words[2], retry_hint=words[3],
        ))
        await refiner.final_refine(words[0], retry_hint=words[3])
        await refiner.fill_gap(
            Gap(after_image="page-000001.img", context_before=words[4],
                context_after=words[5]), words[0], words[6], "page-000002.img",
        )
    assert send.await_count == 4
    expected_fields = ((0, 1, 2), (0, 1, 2, 3), (0, 3), (0, 4, 5, 6))
    for call, expected in zip(send.await_args_list, expected_fields, strict=True):
        fields = [msg["content"] for msg in call.kwargs["messages"]]
        assert all(word not in field for word in words for field in fields)
        assert all(f"Public{i}" in "\n".join(fields) for i in expected)
        if "prediction" in call.kwargs:
            assert call.kwargs["prediction"]["content"] == "Public0"
    assert ["prediction" in call.kwargs for call in send.await_args_list] == [
        True, True, True, False,
    ]


async def test_document_egress_failure_stops_actual_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """载荷检测异常在实际网络发送前阻断并锁存失败。"""
    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            raise NERUnavailableError("fixture")

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PIIConfig(enable=True, redact_person_name=True, redact_org_name=False)
    policy = CloudEgressPolicy(
        guard=PIIGuard(cfg), pii_enabled=True, document_mode=True,
    )
    refiner = CloudLLMRefiner(LLMConfig(model="stub", api_key="fixture"))
    send = AsyncMock(return_value=_make_response())
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    with egress_scope(policy), pytest.raises(CloudEgressBlockedError):
        await refiner._call_llm({"messages": [{"role": "user", "content": "source"}]})
    send.assert_not_awaited()
    assert policy.entity_check_incomplete
    assert policy.block_cloud


@pytest.mark.parametrize("payload", [
    {"messages": [{"role": "user", "content": [{"type": "text", "text": "raw"}]}]},
    {"messages": [{"role": "system", "content": [{"type": "text", "text": "raw"}]}]},
    {"messages": [], "prediction": {"content": ["raw"]}},
    {"messages": "raw"},
    {"messages": [{"role": "user", "content": "safe", "name": "raw"}]},
    {"messages": [{"role": "raw", "content": "safe"}]},
    {"messages": [], "prediction": {"type": "raw", "content": "safe"}},
    {"messages": [], "metadata": {"unreviewed": "raw"}},
])
def test_document_egress_rejects_uninspectable_payloads(
    payload: dict[str, object],
) -> None:
    """未知消息结构不能被静默当成已检查。"""
    policy = CloudEgressPolicy(
        guard=PIIGuard(PIIConfig(enable=True, ner_backend="none")),
        pii_enabled=True, document_mode=True,
    )
    with egress_scope(policy), pytest.raises(CloudEgressBlockedError):
        enforce_egress(payload, "cloud")


def test_entity_crossing_checked_fragment_is_still_scanned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """实体横跨已检查片段与新文本时，不能因部分有凭据而整段放行。"""
    person = "Alice Johnson"

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            start = text.find(person)
            return ((EntityOccurrence(start, start + len(person), "person_name"),)
                    if start >= 0 else ())

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    policy = CloudEgressPolicy(
        guard=PIIGuard(PIIConfig(enable=True, redact_org_name=False)),
        pii_enabled=True, document_mode=True,
    )
    message = {"role": "user", "content": person}
    with egress_scope(policy), egress_checked_texts("Alice"):
        enforce_egress({"messages": [message]}, "cloud")
    assert person not in message["content"]


def test_credential_crossing_checked_fragment_is_redacted() -> None:
    """未绑定到模板位置的片段不能保护其后的凭据值。"""
    policy = CloudEgressPolicy(
        guard=PIIGuard(PIIConfig(enable=True, ner_backend="none")),
        pii_enabled=True, document_mode=True,
    )
    message = {"role": "user", "content": "password=presecret"}
    with egress_scope(policy), egress_checked_texts("password=pre"):
        enforce_egress({"messages": [message]}, "cloud")
    assert "presecret" not in message["content"]


def test_checked_text_does_not_protect_an_identical_new_credential() -> None:
    """同形文本若再次出现为凭据值，不能借用来源片段的检查状态。"""
    value = "fixture-value"
    policy = CloudEgressPolicy(
        guard=PIIGuard(PIIConfig(enable=True, ner_backend="none")),
        pii_enabled=True, document_mode=True,
    )
    message = {"role": "user", "content": f"{value}\npassword={value}"}
    with egress_scope(policy), egress_checked_texts(value):
        enforce_egress({"messages": [message]}, "cloud")
    assert f"password={value}" not in message["content"]
    assert message["content"].startswith(value + "\n")


def test_checked_substring_without_template_position_is_not_trusted() -> None:
    """唯一同形子串也不能从新凭据上下文中借用来源状态。"""
    value = "fixture-value"
    policy = CloudEgressPolicy(
        guard=PIIGuard(PIIConfig(enable=True, ner_backend="none")),
        pii_enabled=True, document_mode=True,
    )
    message = {"role": "user", "content": f"password={value}"}
    with egress_scope(policy), egress_checked_texts(value):
        enforce_egress({"messages": [message]}, "cloud")
    assert value not in message["content"]


class TestEnforceEgressUnit:
    """enforce_egress 纯函数行为（不经 litellm）。"""

    def test_raw_author_equal_to_configured_alias(self) -> None:
        name = "Morgan Reed"
        cfg = PIIConfig(
            enable=True, custom_sensitive_words=[CustomWord(word="Orchid", code=name)],
        )
        policy = CloudEgressPolicy(
            guard=PIIGuard(cfg), lexicon=EntityLexicon((name,), ()),
            pii_enabled=True, document_mode=False,
        )
        raw = f"Author: {name}"
        message = {"role": "user", "content": raw}
        prediction = {"type": "content", "content": raw}
        with egress_scope(policy):
            enforce_egress({"messages": [message], "prediction": prediction}, "cloud")
        assert message["content"] == prediction["content"] == raw.replace(
            name, cfg.person_name_placeholder,
        )

    def test_block_cloud_cloud_provider_raises(self) -> None:
        """cloud provider + block_cloud → 抛 CloudEgressBlockedError。"""
        with egress_scope(_policy(block_cloud=True)):
            with pytest.raises(CloudEgressBlockedError):
                enforce_egress({"messages": []}, "cloud")

    def test_block_cloud_local_provider_is_blocked(self) -> None:
        """初始环回 URL 也不能绕过策略，传输可能重定向。"""
        with egress_scope(_policy(block_cloud=True)):
            with pytest.raises(CloudEgressBlockedError):
                enforce_egress({"messages": [], "model": "openai/m",
                                "base_url": "http://127.0.0.1:11434"}, "local")

    def test_no_policy_blocks_unknown_target(self) -> None:
        """没有策略无法判断是否要求保护，未知目标不得直接发送。"""
        kwargs: dict[str, Any] = {
            "messages": [{"role": "user", "content": f"作者 {_PERSON}"}],
        }
        with pytest.raises(CloudEgressBlockedError):
            enforce_egress(kwargs, "cloud")

    @pytest.mark.parametrize("base_url", [None, "", " ", "//localhost:1234", "http://[::1"])
    def test_local_provider_unknown_target_does_not_bypass(
        self, base_url: object,
    ) -> None:
        """缺省、畸形或缺协议的目标均不能作为本机证据。"""
        with egress_scope(_policy(block_cloud=True)):
            with pytest.raises(CloudEgressBlockedError):
                enforce_egress({"messages": [], "model": "openai/m",
                                "base_url": base_url}, "local")

    def test_requested_entities_without_lexicon_block_by_default(self) -> None:
        """开启实体检测但未完成，不能当作已检查且无命中。"""
        policy = CloudEgressPolicy(
            guard=PIIGuard(_pii_cfg()), pii_enabled=True, document_mode=False,
        )
        with egress_scope(policy), pytest.raises(CloudEgressBlockedError):
            enforce_egress({"messages": []}, "cloud")

    @pytest.mark.parametrize("policy", [
        CloudEgressPolicy(),
        CloudEgressPolicy(pii_enabled=True),
        CloudEgressPolicy(pii_enabled=False, guard=PIIGuard(PIIConfig(enable=True))),
        CloudEgressPolicy(pii_enabled=False, guard=PIIGuard(PIIConfig(enable=False))),
        CloudEgressPolicy(pii_enabled=False, lexicon=EntityLexicon((), ())),
        CloudEgressPolicy(
            guard=PIIGuard(_pii_cfg()), pii_enabled=True, lexicon=EntityLexicon((), ()),
        ),
    ])
    def test_inconsistent_or_missing_declaration_blocks(
        self, policy: CloudEgressPolicy,
    ) -> None:
        with egress_scope(policy), pytest.raises(CloudEgressBlockedError):
            enforce_egress({"messages": []}, "cloud")

    def test_empty_detection_result_is_complete(self) -> None:
        policy = CloudEgressPolicy(
            guard=PIIGuard(_pii_cfg()), pii_enabled=True, lexicon=EntityLexicon((), ()),
            document_mode=False,
        )
        with egress_scope(policy):
            enforce_egress({"messages": []}, "cloud")

    @pytest.mark.parametrize("config", [
        PIIConfig(enable=True, ner_backend="none"),
        PIIConfig(enable=True, block_cloud_on_detect_failure=False),
        PIIConfig(enable=True, redact_person_name=False, redact_org_name=False),
    ])
    def test_explicit_detection_opt_out_allows_no_lexicon(
        self, config: PIIConfig,
    ) -> None:
        with egress_scope(CloudEgressPolicy(
            guard=PIIGuard(config), pii_enabled=True, document_mode=False,
        )):
            enforce_egress({"messages": []}, "cloud")

    @pytest.mark.parametrize("base_url", [
        "http://127.0.0.1:11434/v1", "http://localhost/v1", "http://[::1]:80/v1",
        "http://[::ffff:127.0.0.1]/v1",
    ])
    def test_loopback_requires_explicit_policy(self, base_url: str) -> None:
        kwargs: dict[str, object] = {
            "messages": [], "model": "openai/m", "base_url": base_url,
        }
        with pytest.raises(CloudEgressBlockedError):
            enforce_egress(kwargs, "local")
        with egress_scope(CloudEgressPolicy(pii_enabled=False)):
            enforce_egress(kwargs, "local")

    @pytest.mark.parametrize("overrides", [
        {"model": "bedrock/m"}, {"model": "m"}, {"client": object()},
        {"fallbacks": ["remote"]}, {"model_list": []},
    ])
    def test_unverified_model_or_custom_transport_does_not_bypass(
        self, overrides: dict[str, object],
    ) -> None:
        kwargs: dict[str, object] = {
            "messages": [], "model": "openai/m",
            "base_url": "http://localhost:11434/v1", **overrides,
        }
        with egress_scope(_policy(block_cloud=True)):
            with pytest.raises(CloudEgressBlockedError):
                enforce_egress(kwargs, "local")

    def test_entity_redaction_on_user_messages(self) -> None:
        """非 system 消息的人名/机构名被替换为占位符。"""
        kwargs: dict[str, Any] = {
            "messages": [
                {"role": "user", "content": f"作者 {_PERSON} 来自 {_ORG}"},
            ],
        }
        with egress_scope(_policy(block_cloud=False)):
            enforce_egress(kwargs, "cloud")
        out = kwargs["messages"][0]["content"]
        assert _PERSON not in out
        assert _ORG not in out

    def test_system_message_not_redacted(self) -> None:
        """system 指令文本不被脱敏（避免污染 LLM 指令）。"""
        sys_text = f"示例占位 {_PERSON}（请勿改写本指令）"
        kwargs: dict[str, Any] = {
            "messages": [
                {"role": "system", "content": sys_text},
                {"role": "user", "content": f"正文 {_PERSON}"},
            ],
        }
        with egress_scope(_policy(block_cloud=False)):
            enforce_egress(kwargs, "cloud")
        assert kwargs["messages"][0]["content"] == sys_text  # system 原样
        assert _PERSON not in kwargs["messages"][1]["content"]  # user 被脱

    def test_prediction_content_redacted(self) -> None:
        """prediction.content（同源出云第二载荷）一并实体脱敏。"""
        kwargs: dict[str, Any] = {
            "messages": [{"role": "user", "content": "x"}],
            "prediction": {"type": "content", "content": f"原文 {_PERSON}"},
        }
        with egress_scope(_policy(block_cloud=False)):
            enforce_egress(kwargs, "cloud")
        assert _PERSON not in kwargs["prediction"]["content"]

    def test_guard_none_no_redaction(self) -> None:
        """未开 PII（guard/lexicon 为 None）→ 不脱敏。"""
        kwargs: dict[str, Any] = {
            "messages": [{"role": "user", "content": f"作者 {_PERSON}"}],
        }
        with egress_scope(_policy(block_cloud=False, with_pii=False)):
            enforce_egress(kwargs, "cloud")
        assert kwargs["messages"][0]["content"] == f"作者 {_PERSON}"

    def test_idempotent(self) -> None:
        """对已脱敏 kwargs 再过闸口，结果不变（占位符不被二次匹配）。"""
        kwargs: dict[str, Any] = {
            "messages": [{"role": "user", "content": f"作者 {_PERSON}"}],
        }
        with egress_scope(_policy(block_cloud=False)):
            enforce_egress(kwargs, "cloud")
            once = kwargs["messages"][0]["content"]
            enforce_egress(kwargs, "cloud")
        assert kwargs["messages"][0]["content"] == once

    # ── provider=local 也执行策略（#144）──────────────────────

    def test_local_provider_loopback_base_url_passes(self) -> None:
        """local + 环回 + 显式关闭脱敏 → 保留本地 vLLM 正常路径。"""
        kwargs: dict[str, Any] = {
            "messages": [], "model": "openai/m", "base_url": "http://127.0.0.1:11434/v1",
        }
        with egress_scope(_policy(block_cloud=False, with_pii=False)):
            enforce_egress(kwargs, "local")  # 不抛即通过

    def test_local_provider_localhost_base_url_passes(self) -> None:
        """local + localhost base_url → 放行。"""
        kwargs: dict[str, Any] = {
            "messages": [], "model": "openai/m", "base_url": "http://localhost:11434/v1",
        }
        with egress_scope(_policy(block_cloud=False, with_pii=False)):
            enforce_egress(kwargs, "local")

    def test_local_provider_cloud_base_url_still_blocked(self) -> None:
        """local 标签 + 非环回（公网）base_url + block_cloud → 仍拒发（#30 U12）。"""
        kwargs: dict[str, Any] = {
            "messages": [], "model": "openai/m",
            "base_url": "https://api.example.com/v1",
        }
        with egress_scope(_policy(block_cloud=True)):
            with pytest.raises(CloudEgressBlockedError):
                enforce_egress(kwargs, "local")

    def test_local_provider_cloud_base_url_redacts_entities(self) -> None:
        """local 标签 + 非环回 base_url → 实体脱敏照常（不据 client 标签跳过）。"""
        kwargs: dict[str, Any] = {
            "messages": [{"role": "user", "content": f"作者 {_PERSON}"}],
            "model": "openai/m",
            "base_url": "https://api.example.com/v1",
        }
        with egress_scope(_policy(block_cloud=False)):
            enforce_egress(kwargs, "local")
        assert _PERSON not in kwargs["messages"][0]["content"]


def _cloud_refiner() -> CloudLLMRefiner:
    return CloudLLMRefiner(LLMConfig(model="m", api_key="k"))


def _local_refiner() -> LocalLLMRefiner:
    return LocalLLMRefiner(
        LLMConfig(
            model="m", provider="local",
            api_base="http://localhost:11434/v1", api_key="k",
        ),
    )


class TestCallLlmGate:
    """经 BaseLLMRefiner._call_llm 的闸口（mock litellm.acompletion）。"""

    @pytest.mark.asyncio
    async def test_block_cloud_blocks_all_entry_points(self) -> None:
        """fail-closed 时 refine/fill_gap/final_refine 全部拒发，litellm 0 次调用。

        这是 N1 类绕过的结构兜底：任何出云路径必经 _call_llm，block_cloud=True
        时一律抛 CloudEgressBlockedError，整篇/段内容一字不出云。
        """
        calls = 0

        async def fake_acompletion(**_: Any) -> SimpleNamespace:
            nonlocal calls
            calls += 1
            return _make_response("ok")

        refiner = _cloud_refiner()
        with patch(
            "docrestore.llm.base.litellm.acompletion",
            side_effect=fake_acompletion,
        ), egress_scope(_policy(block_cloud=True)):
            with pytest.raises(CloudEgressBlockedError):
                await refiner.refine(f"段 {_PERSON}", _make_context())
            with pytest.raises(CloudEgressBlockedError):
                await refiner.fill_gap(_make_gap(), "cur", "nxt", "b.jpg")
            with pytest.raises(CloudEgressBlockedError):
                await refiner.final_refine(f"整篇 {_PERSON}")
        assert calls == 0

    @pytest.mark.parametrize("api_base", ["", "http://127.0.0.1:11434/v1"])
    @pytest.mark.asyncio
    async def test_local_label_does_not_bypass_block(self, api_base: str) -> None:
        """经真实参数构造，空地址和环回地址均不能绕过拒发。"""
        refiner = LocalLLMRefiner(LLMConfig(
            provider="local", model="m", api_base=api_base,
        ))
        with patch("docrestore.llm.base.litellm.acompletion") as send:
            with egress_scope(_policy(block_cloud=True)):
                with pytest.raises(CloudEgressBlockedError):
                    await refiner.final_refine(f"正文 {_PERSON}")
        send.assert_not_called()

    @pytest.mark.parametrize("override", ["api_base", "model_fallbacks"])
    @pytest.mark.asyncio
    async def test_global_routing_override_prevents_local_bypass(
        self, monkeypatch: pytest.MonkeyPatch, override: str,
    ) -> None:
        """LiteLLM 全局路由可覆盖 Ollama 目的地或回退到其他模型。"""
        value: object = "https://remote.invalid" if override == "api_base" else [
            {"ollama/m": ["openai/other"]},
        ]
        monkeypatch.setattr(litellm, override, value)
        refiner = LocalLLMRefiner(LLMConfig(
            provider="local", model="ollama/m", api_base="http://localhost:11434",
        ))
        with patch("docrestore.llm.base.litellm.acompletion") as send:
            with egress_scope(_policy(block_cloud=True)):
                with pytest.raises(CloudEgressBlockedError):
                    await refiner.final_refine("private fixture")
        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_absent_policy_blocks_real_call(self) -> None:
        refiner = _cloud_refiner()
        with patch("docrestore.llm.base.litellm.acompletion") as send:
            with pytest.raises(CloudEgressBlockedError):
                await refiner.refine(f"正文 {_PERSON}", _make_context())
        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_explicit_pii_off_allows_real_call(self) -> None:
        refiner = _cloud_refiner()
        with patch(
            "docrestore.llm.base.litellm.acompletion", return_value=_make_response(),
        ) as send, egress_scope(CloudEgressPolicy(pii_enabled=False)):
            await refiner.refine(f"正文 {_PERSON}", _make_context())
        send.assert_awaited_once()

    @pytest.mark.parametrize("api_base", ["", "http://127.0.0.1:11434/v1"])
    @pytest.mark.asyncio
    async def test_local_provider_still_redacts_payload(self, api_base: str) -> None:
        refiner = LocalLLMRefiner(LLMConfig(
            provider="local", model="m", api_base=api_base, enable_prediction=True,
        ))
        with patch(
            "docrestore.llm.base.litellm.acompletion", return_value=_make_response(),
        ) as send, egress_scope(_policy(block_cloud=False)):
            await refiner.final_refine(f"正文 {_PERSON}")
        send.assert_awaited_once()
        assert send.await_args is not None
        kwargs = send.await_args.kwargs
        assert _PERSON not in kwargs["prediction"]["content"]
        assert all(_PERSON not in msg["content"] for msg in kwargs["messages"])

    @pytest.mark.asyncio
    async def test_gate_redacts_entities_before_cloud(self) -> None:
        """非 block 时，送达 litellm 的 messages/prediction 已实体脱敏（堵 N2）。"""
        captured: dict[str, Any] = {}

        async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
            captured.update(kwargs)
            return _make_response("ok")

        # 开 prediction：final_refine 把 markdown 作为预测载荷，验证闸口连同
        # prediction.content（同源出云第二载荷）一并脱敏，不留 fail-open。
        refiner = CloudLLMRefiner(
            LLMConfig(model="m", api_key="k", enable_prediction=True),
        )
        with patch(
            "docrestore.llm.base.litellm.acompletion",
            side_effect=fake_acompletion,
        ), egress_scope(_policy(block_cloud=False)):
            await refiner.final_refine(f"作者 {_PERSON} 来自 {_ORG}")

        # 非 system 消息正文不得含原始人名/机构名
        for msg in captured["messages"]:
            if msg.get("role") == "system":
                continue
            assert _PERSON not in msg["content"]
            assert _ORG not in msg["content"]
        # prediction.content（final_refine 把 markdown 作为预测载荷）同样脱敏
        assert _PERSON not in captured["prediction"]["content"]

    @pytest.mark.asyncio
    async def test_local_provider_not_redacted_not_blocked(self) -> None:
        """明确关闭脱敏时，本机调用保留原文并进入传输。"""
        captured: dict[str, Any] = {}

        async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
            captured.update(kwargs)
            return _make_response("ok")

        refiner = _local_refiner()
        with patch(
            "docrestore.llm.base.litellm.acompletion",
            side_effect=fake_acompletion,
        ), egress_scope(_policy(block_cloud=False, with_pii=False)):
            await refiner.final_refine(f"本地 {_PERSON}")

        joined = " ".join(
            str(m.get("content", "")) for m in captured["messages"]
        )
        assert _PERSON in joined


class TestConcurrencyIsolation:
    """ContextVar task-local：并发子目录的出云策略互不串味。"""

    @pytest.mark.asyncio
    async def test_two_tasks_independent_policies(self) -> None:
        """两协程各持不同 block_cloud，并发交错后互不影响。

        block 协程应拒发（不进 litellm），非 block 协程应成功且其内容被实体脱敏。
        若 ContextVar 串味，第二个 set 会覆盖第一个 → 行为错乱。
        """
        contents: list[str] = []

        async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
            msgs = kwargs.get("messages", [])
            contents.append(
                " ".join(str(m.get("content", "")) for m in msgs)
            )
            await asyncio.sleep(0.01)
            return _make_response("ok")

        refiner = _cloud_refiner()

        async def worker(*, block: bool, tag: str) -> str:
            with egress_scope(_policy(block_cloud=block)):
                # 让出事件循环，确保两协程的策略同时"在场"，最大化串味暴露
                await asyncio.sleep(0.01)
                assert current_egress_policy() is not None
                await refiner.final_refine(f"{tag} {_PERSON}")
                return tag

        with patch(
            "docrestore.llm.base.litellm.acompletion",
            side_effect=fake_acompletion,
        ):
            results = await asyncio.gather(
                worker(block=True, tag="BLOCK"),
                worker(block=False, tag="PASS"),
                return_exceptions=True,
            )

        blocked, passed = results
        assert isinstance(blocked, CloudEgressBlockedError)
        assert passed == "PASS"
        # 只有非 block 协程进了 litellm，且其内容被实体脱敏
        assert len(contents) == 1
        assert _PERSON not in contents[0]


async def test_readme_cloud_example_has_explicit_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公开 README 样本须安装明确的非脱敏策略才能通过真实闸口。"""
    from tests.llm import test_cloud

    monkeypatch.setattr(test_cloud, "_API_KEY", "synthetic")
    send = AsyncMock(return_value=_make_response("Markdown OCR"))
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    await test_cloud.TestCloudLLMRefiner().test_refine_basic()
    send.assert_awaited_once()


@pytest.mark.parametrize("fail", [False, True])
async def test_real_ocr_example_installs_private_egress_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], *, fail: bool,
) -> None:
    """本机 OCR 数据使用脱敏策略，实体检查失败时不发送。"""
    from docrestore.models import PageOCR
    from docrestore.processing.cleaner import OCRCleaner
    from tests import test_integration

    phone = "13812345678"
    raw = f"Contact: {phone}\n\nDocument body."
    monkeypatch.setattr(test_integration, "_GLM_API_KEY", "synthetic")
    monkeypatch.setattr(test_integration, "TEST_IMAGE_DIR", tmp_path)
    monkeypatch.setattr(test_integration, "TEST_STEMS", ["sample"])
    monkeypatch.setattr(
        test_integration, "get_test_image_path", lambda root, stem: root / stem,
    )

    async def clean(self: object, page: PageOCR) -> None:
        del self
        page.cleaned_text = raw

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            del text
            if fail:
                raise NERUnavailableError("synthetic")
            return ()

    monkeypatch.setattr(OCRCleaner, "clean", clean)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    send = AsyncMock(return_value=_make_response("Document body."))
    monkeypatch.setattr("docrestore.llm.base.litellm.acompletion", send)
    task = test_integration.TestMultiPagePipeline().test_full_chain_with_llm()
    if fail:
        with pytest.raises(CloudEgressBlockedError):
            await task
        send.assert_not_awaited()
    else:
        await task
        send.assert_awaited_once()
        assert send.await_args is not None
        assert phone not in str(send.await_args.kwargs["messages"])
    captured = capsys.readouterr()
    assert phone not in captured.out
    assert "Document body." not in captured.out
