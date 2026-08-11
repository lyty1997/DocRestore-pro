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
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""#27.1 回归：熔断告警订阅 key 必须与 _call_llm 一致（走 _normalize_model_id）。

原实现 _subscribe_breaker 用原始 llm_cfg.model 作 key，而 _call_llm 的 breaker key
经 _normalize_model_id 归一（自定义 api_base + 非 provider/ 前缀模型名时加 openai/
前缀）。二者不同 → 订阅落在永不 OPEN 的 breaker 上，provider 故障时 llm_unavailable
进度帧永远推不给前端。修复后订阅与 _call_llm 落在同一个 breaker 单例上。
"""

from __future__ import annotations

import pytest

from docrestore.llm.base import _normalize_model_id
from docrestore.llm.circuit_breaker import get_breaker
from docrestore.pipeline.pipeline import Pipeline


@pytest.mark.asyncio
async def test_subscribe_lands_on_normalized_call_llm_breaker() -> None:
    """订阅的 breaker == _call_llm 归一化 key 的 breaker；打开它能触发进度帧。"""
    # 唯一模型名避免污染模块级 breaker 注册表；非 provider/ 前缀 + 自定义 api_base
    model = "docrestore-regr27-v4-flash"
    api_base = "https://relay.example/v1"
    normalized = _normalize_model_id(model, api_base)
    # 前置约束：_call_llm 确会归一（否则本回归无意义）
    assert normalized == f"openai/{model}"
    assert normalized != model

    frames: list[str] = []

    def _report(
        stage: str,
        current: int,
        total: int,
        message: str = "",
        *,
        message_key: str = "",
        message_params: dict[str, str] | None = None,
    ) -> None:
        frames.append(stage)

    unsub = await Pipeline._subscribe_breaker(model, api_base, _report)  # noqa: SLF001
    try:
        # _call_llm 记录失败/OPEN 用的正是归一化 key 的 breaker
        call_llm_breaker = await get_breaker(normalized, api_base)
        # 打到 OPEN（触发监听器）——修复前订阅在裸 key breaker 上，这里收不到
        call_llm_breaker._trip(call_llm_breaker._clock())  # noqa: SLF001
        assert "llm_unavailable" in frames, (
            "订阅未落在 _call_llm 归一化 key 的 breaker 上"
        )

        # 反向对照：裸 model key 是另一个独立 breaker，打开它不应触发本订阅
        frames.clear()
        raw_breaker = await get_breaker(model, api_base)
        assert raw_breaker is not call_llm_breaker, (
            "裸 key 与归一化 key 应是不同 breaker 单例"
        )
        raw_breaker._trip(raw_breaker._clock())  # noqa: SLF001
        assert not frames, "订阅不应挂在从未被 _call_llm 使用的裸 key breaker 上"
    finally:
        unsub()


@pytest.mark.asyncio
async def test_empty_model_returns_noop() -> None:
    """空 model：返回 no-op unsubscribe，不订阅任何 breaker。"""
    unsub = await Pipeline._subscribe_breaker("", "https://x/v1", lambda *a, **k: None)  # noqa: SLF001
    # 可安全调用且无副作用
    unsub()
