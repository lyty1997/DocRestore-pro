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

"""OCR Router 单元测试"""

import pytest

from docrestore.ocr.router import _parse_model, create_engine
from docrestore.pipeline.config import OCRConfig


class TestParseModel:
    """测试模型标识符解析"""

    def test_parse_with_provider_and_model(self) -> None:
        """解析完整格式"""
        provider, model = _parse_model("paddle-ocr/ppocr-v4")
        assert provider == "paddle-ocr"
        assert model == "ppocr-v4"

    def test_parse_provider_only(self) -> None:
        """只有 provider，使用默认模型"""
        provider, model = _parse_model("paddle-ocr")
        assert provider == "paddle-ocr"
        assert model == "ppocr-v4"

    def test_parse_deepseek_with_model(self) -> None:
        """解析 DeepSeek 完整格式"""
        provider, model = _parse_model("deepseek/ocr-2")
        assert provider == "deepseek"
        assert model == "ocr-2"

    def test_parse_deepseek_provider_only(self) -> None:
        """只有 deepseek provider，使用默认模型"""
        provider, model = _parse_model("deepseek")
        assert provider == "deepseek"
        assert model == "ocr-2"


class TestCreateEngine:
    """测试引擎创建"""

    def test_create_paddle_ocr_engine(self) -> None:
        """paddle-ocr/* → PaddleOCREngine 实例"""
        from docrestore.ocr.paddle_ocr import PaddleOCREngine

        config = OCRConfig(model="paddle-ocr/ppocr-v4")
        engine = create_engine("paddle-ocr/ppocr-v4", config)
        assert isinstance(engine, PaddleOCREngine)

    def test_create_deepseek_engine(self) -> None:
        """deepseek/* → DeepSeekOCR2Engine 实例"""
        from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine

        config = OCRConfig(model="deepseek/ocr-2")
        engine = create_engine("deepseek/ocr-2", config)
        assert isinstance(engine, DeepSeekOCR2Engine)

    def test_create_deepseek_with_provider_only(self) -> None:
        """只指定 deepseek provider → 默认模型，仍是 DeepSeekOCR2Engine"""
        from docrestore.ocr.deepseek_ocr2 import DeepSeekOCR2Engine

        config = OCRConfig(model="deepseek")
        engine = create_engine("deepseek", config)
        assert isinstance(engine, DeepSeekOCR2Engine)

    def test_deepseek_rejects_paddle_doc_unwarping(self) -> None:
        """直接调用工厂也不能静默忽略 Paddle 专用 UVDoc 选项。"""
        config = OCRConfig(
            model="deepseek/ocr-2",
            paddle_use_doc_unwarping=True,
        )
        with pytest.raises(ValueError, match="仅适用于 PaddleOCR"):
            create_engine(config.model, config)

    def test_paddle_basic_rejects_doc_unwarping(self) -> None:
        """basic 在创建边界即拒绝 UVDoc，不启动 worker 后再猜。"""
        config = OCRConfig(
            model="paddle-ocr/ppocr-v4",
            paddle_pipeline="basic",
            paddle_use_doc_unwarping=True,
        )
        with pytest.raises(ValueError, match="basic pipeline"):
            create_engine(config.model, config)

    def test_unsupported_provider(self) -> None:
        """不支持的 provider 抛出异常"""
        config = OCRConfig(model="unknown/model")
        with pytest.raises(ValueError, match="不支持的 OCR provider"):
            create_engine("unknown/model", config)

    def test_manifest_provider_allowlist_is_fail_closed(self) -> None:
        """制品未打包 DeepSeek worker 时不得回退开发脚本。"""
        config = OCRConfig(
            model="deepseek/ocr-2",
            allowed_providers=("paddle-ocr",),
        )

        with pytest.raises(ValueError, match="runtime manifest"):
            create_engine(config.model, config)
