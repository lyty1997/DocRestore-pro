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

"""出云闸口（#67）：把 PII fail-closed 与实体脱敏从「每个云端调用点自觉执行」
下沉为「所有出云必经的单点强制」。

设计见 ``docs/zh/backend/pii-cloud-egress-gate.md``。机制：任务级
``CloudEgressPolicy`` 经 ``ContextVar`` 携带（task-local，``process_tree`` 并发
子目录互不串味），``BaseLLMRefiner._call_llm`` 入口调 ``enforce_egress``：

1. 所有目标均须有明确的任务策略；当前传输可能重定向，不能仅按 URL 短路。
2. ``block_cloud`` 为真 → 抛 ``CloudEgressBlockedError``（在熔断/限流之前，
   不占 semaphore、不计熔断；由各精修路径既有 ``except`` 回退为「该步退原文」）。
3. 文档及 PPT 检查实际消息、动态系统提示与 ``prediction.content``；只跳过固定系统
   模板，并校验已检查来源的边界。代码模式绑定已检查来源与本次请求。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    from docrestore.privacy.guard import PIIGuard
    from docrestore.privacy.patterns import RedactionSpan
    from docrestore.privacy.redactor import EntityLexicon


class CloudEgressBlockedError(RuntimeError):
    """策略缺失、不一致或按配置须阻断时拒绝发送。

    继承 ``RuntimeError``，与 ``LLMCircuitOpenError`` 同源——被各精修路径既有的
    ``except`` 回退接住，等价于「这一步退原文/reassembled」，不外发未脱敏内容。
    """


@dataclass
class CloudEgressPolicy:
    """任务级出云策略。

    在所属 leaf 任务内创建并 ``update_egress_policy`` 原地更新——``ContextVar``
    task-local，每个 ``process_tree`` 子目录是独立 ``asyncio`` task，互不串味。

    - ``block_cloud``：fail-closed 是否拒发（实体检测失败 + 配置要求阻断）。
    - ``lexicon``：兼容旧调用方的实体词表；新版代码流水线不做全局同词替换。
    - ``guard``：请求级 ``PIIGuard``（未开 PII 时为 None，闸口不脱敏）。
    - ``pii_enabled``：调用方显式声明的任务脱敏状态，缺失或与 guard 不一致时拒发。
    """

    block_cloud: bool = False
    lexicon: EntityLexicon | None = None
    guard: PIIGuard | None = None
    pii_enabled: bool | None = None
    document_mode: bool | None = None
    #: 代码流水线的请求须由已检查的来源和字段构造，并绑定本次实际载荷。
    code_mode_scoped: bool = False
    checked_code_sources: set[bytes] = field(default_factory=set, repr=False)
    entity_check_incomplete: bool = False
    redaction_projection_failed: bool = False
    record_preservation_failed: bool = False
    reply_redaction_fallback: bool = False
    #: 本任务中新发现的来源编辑，只在内存中保留原始行和相对位置。
    reply_source_edits: list[tuple[str, RedactionSpan]] = field(
        default_factory=list, repr=False,
    )


_egress_policy: ContextVar[CloudEgressPolicy | None] = ContextVar(
    "docrestore_cloud_egress_policy", default=None,
)
_checked_sources: ContextVar[tuple[str, ...]] = ContextVar(
    "docrestore_checked_egress_sources", default=(),
)
_checked_code_request: ContextVar[bytes | None] = ContextVar(
    "docrestore_checked_code_request", default=None,
)


def _code_request_digest(kwargs: dict[str, object]) -> bytes:
    """只接受本仓代码模板及已知参数；未支持的载荷字段不能被忽略。"""
    from docrestore.llm import prompts

    allowed = {"model", "messages", "num_retries", "timeout", "base_url", "api_key",
               "max_tokens"}
    messages = kwargs.get("messages")
    if kwargs.keys() - allowed or not isinstance(messages, list) or len(messages) != 2:
        raise CloudEgressBlockedError("代码请求包含未检查的字段")
    system, user = messages
    if (not isinstance(system, dict) or not isinstance(user, dict)
            or set(system) != {"role", "content"} or set(user) != {"role", "content"}
            or system.get("role") != "system" or user.get("role") != "user"
            or not isinstance(system.get("content"), str)
            or not isinstance(user.get("content"), str)
            or system["content"] not in (
                prompts.CODE_REFINE_SYSTEM_PROMPT, prompts.CODE_REWRITE_SYSTEM_PROMPT,
                prompts.CODE_REPAIR_SYSTEM_PROMPT,
                prompts.CODE_CONSISTENCY_AUDIT_SYSTEM_PROMPT,
            )):
        raise CloudEgressBlockedError("代码请求模板无法验证")
    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).digest()


@contextlib.contextmanager
def egress_checked_code_request(kwargs: dict[str, object]) -> Iterator[None]:
    """绑定已检查字段构造的当前请求，防止其他请求复用其检查状态。"""
    policy = _egress_policy.get()
    if policy is None or not policy.code_mode_scoped:
        yield
        return
    token = _checked_code_request.set(_code_request_digest(kwargs))
    try:
        yield
    finally:
        _checked_code_request.reset(token)


def _enforce_checked_code_request(kwargs: dict[str, object]) -> None:
    if _checked_code_request.get() != _code_request_digest(kwargs):
        raise CloudEgressBlockedError("代码请求尚未绑定本次检查结果")


def register_checked_code_source(text: str) -> None:
    """仅登记实际完成源码检查的字节，不保留原文。"""
    policy = _egress_policy.get()
    if policy is not None and policy.code_mode_scoped:
        policy.checked_code_sources.add(hashlib.sha256(text.encode("utf-8")).digest())


def require_checked_code_source(text: str, *, metadata_checked: bool) -> None:
    """请求构造器不得把未检查的源码或新增元数据声明为已检查。"""
    policy = _egress_policy.get()
    if policy is None or not policy.code_mode_scoped:
        return
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    if not metadata_checked or digest not in policy.checked_code_sources:
        raise CloudEgressBlockedError("代码来源或请求字段尚未检查")


@contextlib.contextmanager
def egress_checked_texts(*texts: str) -> Iterator[None]:
    """只在当前调用内携带已检查的原文片段，协程间不共享。"""
    token = _checked_sources.set(tuple(text for text in texts if text))
    try:
        yield
    finally:
        _checked_sources.reset(token)


@contextlib.contextmanager
def egress_scope(policy: CloudEgressPolicy) -> Iterator[CloudEgressPolicy]:
    """在当前任务作用域安装出云策略（**必须在 leaf 协程内调用**以保证隔离）。

    退出时 ``reset``，避免在 ``process_tree`` warmup→gather 同一父 task 内泄漏到
    后续子任务的 context 复制。
    """
    token = _egress_policy.set(policy)
    try:
        yield policy
    finally:
        _egress_policy.reset(token)


def current_egress_policy() -> CloudEgressPolicy | None:
    """读当前任务的出云策略；未安装返回 None。"""
    return _egress_policy.get()


def update_egress_policy(
    *, block_cloud: bool, lexicon: EntityLexicon | None,
) -> None:
    """更新当前任务策略的 ``block_cloud`` / ``lexicon``（二者就绪后调用）。

    未安装策略时不更新；真正调用出云闸口时会拒发。策略对象属于当前任务。
    """
    policy = _egress_policy.get()
    if policy is None:
        return
    policy.block_cloud = policy.block_cloud or block_cloud
    policy.lexicon = lexicon


def enforce_egress(kwargs: dict[str, object], provider: str) -> None:
    """出云闸口：检查任务策略与实际载荷，在 ``_call_llm`` 熔断前调用。

    ``kwargs`` 为 ``litellm.acompletion`` 入参，**原地**脱敏其 ``messages`` /
    ``prediction``（均为本次调用新建，可安全 mutate）。

    ``provider`` 和初始地址不能证明最终目标：代理、回退或重定向均可能改变路由。
    本地和云端调用都执行同一策略；显式关闭脱敏时保留本地直连的正常使用。
    """
    del provider
    policy = _egress_policy.get()
    if policy is None:
        raise CloudEgressBlockedError("出云策略缺失，已拒绝调用")
    guard = policy.guard
    if policy.pii_enabled is None or policy.pii_enabled != (
        guard is not None and guard.enabled
    ) or (guard is not None and not guard.enabled) or (
        policy.pii_enabled is False and policy.lexicon is not None
    ):
        raise CloudEgressBlockedError("出云策略不完整或与脱敏配置不一致，已拒绝调用")
    if policy.pii_enabled and policy.document_mode is None:
        raise CloudEgressBlockedError("出云策略缺少内容模式，已拒绝调用")
    if policy.block_cloud:
        msg = "PII fail-closed：实体检测失败，已拒绝出云调用（block_cloud）"
        raise CloudEgressBlockedError(msg)

    lexicon = policy.lexicon
    if (guard is not None and not policy.document_mode
            and guard.block_missing_entity_lexicon and lexicon is None):
        raise CloudEgressBlockedError("PII 实体词表尚未就绪，已拒绝出云调用")
    if guard is None:
        return
    if policy.document_mode:
        _check_document_egress(kwargs, guard, policy)
        return
    if policy.code_mode_scoped:
        _enforce_checked_code_request(kwargs)
        return
    if lexicon is None:
        return
    _redact_egress_kwargs(kwargs, guard, lexicon)


def _check_document_egress(
    kwargs: dict[str, object], guard: PIIGuard, policy: CloudEgressPolicy,
) -> None:
    """检查实际载荷；缺失或无法检查的文本结构不允许外发。"""
    allowed = {"model", "messages", "num_retries", "timeout", "base_url", "api_key",
               "prediction"}
    if kwargs.keys() - allowed:
        raise CloudEgressBlockedError("出云载荷含尚未检查的字段")
    messages = kwargs.get("messages")
    if not isinstance(messages, list):
        raise CloudEgressBlockedError("无法检查出云消息结构")

    for message in messages:
        if not isinstance(message, dict) or message.keys() - {"role", "content"}:
            raise CloudEgressBlockedError("无法检查出云消息结构")
        if message.get("role") not in ("system", "user"):
            raise CloudEgressBlockedError("无法检查出云消息角色")
        content = message.get("content")
        if not isinstance(content, str):
            raise CloudEgressBlockedError("无法检查出云消息内容")
        if message.get("role") == "system" and _known_document_system(content):
            continue
        message["content"] = _check_document_text(content, guard, policy)
    prediction = kwargs.get("prediction")
    if prediction is not None:
        if (not isinstance(prediction, dict)
                or prediction.keys() - {"type", "content"}
                or prediction.get("type", "content") != "content"
                or not isinstance(prediction.get("content"), str)):
            raise CloudEgressBlockedError("无法检查 prediction 内容")
        prediction["content"] = _check_document_text(
            prediction["content"], guard, policy,
        )


def _known_document_system(text: str) -> bool:
    """只有代码内固定模板可跳过内容检查，调用方提供的系统文本仍须检查。"""
    from docrestore.llm import prompts

    return text in (
        prompts.REFINE_SYSTEM_PROMPT, prompts.SLIDE_REFINE_SYSTEM_PROMPT,
        prompts.FINAL_REFINE_SYSTEM_PROMPT, prompts.GAP_FILL_SYSTEM_PROMPT,
    )


def _check_document_text(
    text: str, guard: PIIGuard, policy: CloudEgressPolicy,
) -> str:
    from docrestore.privacy.patterns import apply_redaction_spans

    ranges: list[tuple[int, int]] = []
    for source in _checked_sources.get():
        start = text.find(source)
        if (start >= 0 and text.find(source, start + 1) < 0
                and _source_envelope_matches(text, start, source)):
            # 相同字节可出现在新上下文中；无法确定来源时不复用检查结果。
            ranges.append((start, start + len(source)))
    result = guard.check_source_text(text)
    if result.status == "incomplete":
        policy.entity_check_incomplete = True
        if guard.block_missing_entity_lexicon:
            policy.block_cloud = True
            raise CloudEgressBlockedError("PII 实体检查未完成，已拒绝出云调用")
    edits = []
    for edit in result.applied_spans:
        if edit.method != "ner":
            if any(start <= edit.start and edit.end <= end for start, end in ranges):
                continue
            if any(start < edit.end and edit.start < end for start, end in ranges):
                raise CloudEgressBlockedError("出云脱敏范围跨越已检查来源，已拒绝调用")
        edits.append(edit)
    return apply_redaction_spans(text, edits)[0]


def _source_envelope_matches(text: str, start: int, source: str) -> bool:
    """只信任固定提示模板中的来源位置，不能凭子串相同推断来源。"""
    end = start + len(source)
    if start == 0 and end == len(text):
        return True
    before, after = text[:start], text[end:]
    if after.startswith("\n\n") and re.search(
        r"### (?:当前页|下一页)（[^（）\r\n]*）\n$", before,
    ):
        return True
    return any(before.endswith(left) and after.startswith(right) for left, right in (
        ("---正文开始---\n", "\n---正文结束---"),
        ("---文档开始---\n", "\n---文档结束---"),
        ("### 缺口前的内容\n", "\n\n"),
        ("### 缺口后的内容\n", "\n\n"),
        ("overlap_before_tail=", "\n"),
        ("overlap_after_head=", "\n"),
    ))


def _redact_egress_kwargs(
    kwargs: dict[str, object],
    guard: PIIGuard,
    lexicon: EntityLexicon,
) -> None:
    """对出云 ``kwargs`` 的 ``messages``（非 ``system``）与 ``prediction.content``
    施仅实体替换（原地）。"""
    messages = kwargs.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            if message.get("role") == "system":
                continue
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = guard.redact_entities_only(
                    content, lexicon,
                )

    prediction = kwargs.get("prediction")
    if isinstance(prediction, dict):
        pred_content = prediction.get("content")
        if isinstance(pred_content, str):
            prediction["content"] = guard.redact_entities_only(
                pred_content, lexicon,
            )
