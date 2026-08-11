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

"""storage 测试公共 fixture：两个独立受管区根 + 本地实现。"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.storage.base import StorageArea
from docrestore.storage.local import LocalFileSystemStorage


@pytest.fixture
def roots(tmp_path: Path) -> dict[StorageArea, Path]:
    """两个受管区各给一个独立根，模拟"产物在工作根、上传在临时目录"的现实分叉。"""
    mapping = {
        StorageArea.OUTPUTS: tmp_path / "work",
        StorageArea.UPLOADS: tmp_path / "upl",
    }
    for path in mapping.values():
        path.mkdir()
    return mapping


@pytest.fixture
def storage(roots: dict[StorageArea, Path]) -> LocalFileSystemStorage:
    """待测本地实现（根已 resolve，与 key 解析同一口径）。"""
    return LocalFileSystemStorage(roots)
