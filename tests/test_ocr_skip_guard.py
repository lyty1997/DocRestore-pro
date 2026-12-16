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

"""#24 回归：OCR fixture 缺失 skip 的数量告警守卫纯逻辑。

守卫的终端横幅 / 退出码整合由门禁环境实跑（无 GPU → 19 条 skip）验证；
此处只锁定可确定性单测的纯函数：上限解析（env 覆盖 / 非法回退基线）与
skip 理由文本提取。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from tests.conftest import (
    OCR_SKIP_BASELINE,
    OCR_SKIP_MAX_ENV,
    _ocr_skip_cap,
    _skip_reason_text,
    get_test_image_path,
)


@pytest.mark.parametrize("suffix", [".JPEG", ".pNg", ".jpg", ".JPG"])
def test_resolve_scanned_sample_with_original_case(tmp_path: Path, suffix: str) -> None:
    image = tmp_path / f"page{suffix}"
    image.touch()
    assert get_test_image_path(tmp_path, image.stem) == image


class TestOcrSkipCap:
    """上限解析：env 覆盖、非法回退基线，保证硬告警不被误配悄悄关掉。"""

    def test_unset_env_uses_baseline(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv(OCR_SKIP_MAX_ENV, raising=False)
        assert _ocr_skip_cap() == OCR_SKIP_BASELINE

    def test_env_overrides_baseline(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(OCR_SKIP_MAX_ENV, str(OCR_SKIP_BASELINE + 7))
        assert _ocr_skip_cap() == OCR_SKIP_BASELINE + 7

    def test_invalid_env_falls_back_to_baseline(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(OCR_SKIP_MAX_ENV, "not-an-int")
        assert _ocr_skip_cap() == OCR_SKIP_BASELINE

    def test_baseline_is_positive_int(self) -> None:
        # 基线是正整数（门禁环境实际 skip 数），防手误设成 0/负数关掉守卫
        assert isinstance(OCR_SKIP_BASELINE, int)
        assert OCR_SKIP_BASELINE > 0


class TestSkipReasonText:
    """skip 理由提取：longrepr 三元组取 reason，其它形态字符串化。"""

    @staticmethod
    def _report(longrepr: object) -> pytest.TestReport:
        # 只读取 .longrepr，duck-type 即可（cast 满足类型标注）
        return cast("pytest.TestReport", SimpleNamespace(longrepr=longrepr))

    def test_extracts_reason_from_tuple_longrepr(self) -> None:
        reason = "Skipped: 无 OCR 数据（无 GPU 或无图片）"
        text = _skip_reason_text(self._report(("file.py", 12, reason)))
        assert text == reason

    def test_non_tuple_longrepr_stringified(self) -> None:
        assert _skip_reason_text(self._report("plain reason")) == "plain reason"

    def test_none_longrepr_stringified(self) -> None:
        assert _skip_reason_text(self._report(None)) == "None"
