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

"""UVDoc 离线评估器的轻量预处理测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import numpy as np
from PIL import Image


def _load_evaluator_module() -> ModuleType:
    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    module_path = scripts_dir / "evaluate_doc_unwarping.py"
    spec = importlib.util.spec_from_file_location(
        "docrestore_test_evaluate_doc_unwarping",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 evaluate_doc_unwarping.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(scripts_dir))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(scripts_dir))
    return module


def test_candidate_padding_preserves_pixels_and_uses_border_background(
    tmp_path: Path,
) -> None:
    """候选补边必须无损保留正文像素，并使用输入边缘的稳健背景色。"""
    module = _load_evaluator_module()
    background = np.array([240, 242, 244], dtype=np.uint8)
    pixels = np.broadcast_to(background, (8, 10, 3)).copy()
    pixels[2:6, 3:7] = np.array([30, 50, 70], dtype=np.uint8)
    input_path = tmp_path / "input.png"
    Image.fromarray(pixels).save(input_path, format="PNG")

    padded_path = module._prepare_candidate_input(
        input_path,
        tmp_path / "page",
        padding_ratio=0.10,
    )

    with Image.open(padded_path) as padded_image:
        padded = np.asarray(padded_image.convert("RGB"), dtype=np.uint8)
    assert padded.shape == (10, 12, 3)
    assert np.array_equal(padded[1:9, 1:11], pixels)
    assert np.array_equal(padded[0, 0], background)


def test_zero_candidate_padding_reuses_original_input(tmp_path: Path) -> None:
    """关闭补边时不得重编码输入或创建伪候选文件。"""
    module = _load_evaluator_module()
    input_path = tmp_path / "input.jpg"
    input_path.write_bytes(b"not-decoded-when-padding-is-disabled")

    prepared = module._prepare_candidate_input(
        input_path,
        tmp_path / "page",
        padding_ratio=0.0,
    )

    assert prepared == input_path
    assert not (tmp_path / "page").exists()
