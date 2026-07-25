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

"""key 词法校验与 key ↔ 路径映射（#9）。

覆盖 ``docs/zh/backend/storage.md`` §4 的五条校验规则，以及本地实现吸收的
``path_guard`` 越界语义（符号链接逃逸、等于受管区根本身）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docrestore.storage.base import (
    StorageArea,
    StorageKeyInvalidError,
    make_key,
    validate_key_syntax,
)
from docrestore.storage.local import LocalFileSystemStorage, default_roots


# ``roots`` / ``storage`` fixture 见 conftest.py

# ── 词法校验（与实现无关）────────────────────────────────────────


def test_validate_splits_area_and_rel_path() -> None:
    """合法 key 拆成受管区 + 相对路径，多层相对路径原样保留。"""
    area, rel_path = validate_key_syntax("outputs/docrestore_t1/images/0.jpg")
    assert area is StorageArea.OUTPUTS
    assert rel_path == "docrestore_t1/images/0.jpg"


def test_validate_accepts_hidden_dir_segment() -> None:
    """``.exports/`` 这类隐藏目录段合法——导出缓存就落在那里。"""
    _, rel_path = validate_key_syntax("outputs/t1/.exports/abc.pdf")
    assert rel_path == "t1/.exports/abc.pdf"


@pytest.mark.parametrize(
    "bad_key",
    [
        "",                          # 空值
        "/outputs/t1/a.md",          # 绝对路径
        "outputs",                   # 只有受管区 = 受管区根本身
        "outputs/",                  # 相对路径为空
        "outputs/t1/",               # 尾部空段
        "outputs//t1/a.md",          # 中间空段
        "outputs/./a.md",            # 当前目录段
        "outputs/../etc/passwd",     # 父目录穿越
        "outputs/t1/../../a.md",     # 多级穿越
        "outputs/t1\\a.md",          # 反斜杠（Windows 分隔符混入 key 空间）
        "outputs/t1/a\x00.md",       # NUL
        "outputs/t1/a\nb.md",        # 控制字符
        "uploads",                   # 另一个受管区的根本身
        "unknown/t1/a.md",           # 未知受管区
        "OUTPUTS/t1/a.md",           # 受管区大小写敏感
    ],
)
def test_validate_rejects_illegal_keys(bad_key: str) -> None:
    """非法 key 一律 ``StorageKeyInvalidError``，且错误信息带上原值便于定位。"""
    with pytest.raises(StorageKeyInvalidError) as excinfo:
        validate_key_syntax(bad_key)
    assert repr(bad_key) in str(excinfo.value)


def test_storage_key_invalid_is_value_error() -> None:
    """与 ``path_guard.OutputDirRejected`` 同构，api 层可按 400 统一映射。"""
    assert issubclass(StorageKeyInvalidError, ValueError)


def test_make_key_joins_and_validates() -> None:
    """``make_key`` 允许片段自带 ``/``，拼完统一重新分段校验。"""
    assert make_key(StorageArea.OUTPUTS, "t1", "images/0.jpg") == (
        "outputs/t1/images/0.jpg"
    )
    with pytest.raises(StorageKeyInvalidError):
        make_key(StorageArea.OUTPUTS, "..", "escape")


# ── 边界判定（本地实现内部，吸收 path_guard 语义）──────────────


def test_path_for_key_maps_under_area_root(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path],
) -> None:
    """key → 路径落在对应受管区根下，两个 area 互不串味。"""
    out = storage.path_for_key("outputs/t1/document.md")
    upl = storage.path_for_key("uploads/sess1/a.jpg")
    assert out == roots[StorageArea.OUTPUTS].resolve() / "t1" / "document.md"
    assert upl == roots[StorageArea.UPLOADS].resolve() / "sess1" / "a.jpg"


def test_path_for_key_allows_not_yet_existing_path(
    storage: LocalFileSystemStorage,
) -> None:
    """目标尚未创建时也能校验——建目录前的守卫必须有效（同 path_guard）。"""
    target = storage.path_for_key("outputs/t_new/sub/deep.md")
    assert not target.exists()


def test_path_for_key_rejects_symlink_escape(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path], tmp_path: Path,
) -> None:
    """根内的符号链接指向根外时必须拒——``resolve()`` 跟随链接后判定越界。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (roots[StorageArea.OUTPUTS] / "escape").symlink_to(outside)

    with pytest.raises(StorageKeyInvalidError):
        storage.path_for_key("outputs/escape/loot.md")


def test_key_for_path_round_trip(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path],
) -> None:
    """过渡桥双向自洽：路径 → key → 路径回到原点。"""
    path = roots[StorageArea.OUTPUTS] / "t1" / "images" / "0.jpg"
    key = storage.key_for_path(StorageArea.OUTPUTS, path)
    assert key == "outputs/t1/images/0.jpg"
    assert storage.path_for_key(key) == path.resolve()


def test_key_for_path_rejects_outside_and_root_itself(
    storage: LocalFileSystemStorage, roots: dict[StorageArea, Path], tmp_path: Path,
) -> None:
    """根外路径与"正好等于根"都拒——后者等于授权操作整个受管区。"""
    with pytest.raises(StorageKeyInvalidError):
        storage.key_for_path(StorageArea.OUTPUTS, tmp_path / "elsewhere" / "a.md")
    with pytest.raises(StorageKeyInvalidError):
        storage.key_for_path(StorageArea.OUTPUTS, roots[StorageArea.OUTPUTS])


# ── 构造与默认根 ──────────────────────────────────────────────


def test_missing_area_root_fails_loud(tmp_path: Path) -> None:
    """缺受管区根 → 直接抛，不静默回退（否则该 area 会悄悄写错地方）。"""
    with pytest.raises(ValueError, match="uploads"):
        LocalFileSystemStorage({StorageArea.OUTPUTS: tmp_path})


def test_default_roots_follow_work_root_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``outputs`` 根跟随 ``DOCRESTORE_WORK_ROOT``（与 path_guard 同一真相源）。"""
    work_root = tmp_path / "persist"
    work_root.mkdir()
    monkeypatch.setenv("DOCRESTORE_WORK_ROOT", str(work_root))

    mapping = default_roots()

    assert mapping[StorageArea.OUTPUTS] == work_root.resolve()
    assert set(mapping) == set(StorageArea)


def test_default_roots_cover_every_area(monkeypatch: pytest.MonkeyPatch) -> None:
    """未设 env 时两个受管区都有根，且能直接构造出实现（不抛）。"""
    monkeypatch.delenv("DOCRESTORE_WORK_ROOT", raising=False)

    storage = LocalFileSystemStorage(default_roots())

    assert storage.path_for_key("outputs/t1/a.md").is_absolute()
