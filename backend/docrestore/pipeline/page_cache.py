# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""分配逐页 OCR 的写入目录，旧引擎仍可按实际输入的 stem 写缓存。"""

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from itertools import groupby, islice
from pathlib import Path


def page_cache_roots(siblings: Iterable[Path], output: Path) -> dict[Path, Path]:
    """同名或可互为派生名的来源使用独占目录；普通文档沿用原缓存。"""
    names: dict[str, list[Path]] = defaultdict(list)
    for image in siblings:
        names[image.stem.casefold()].append(image)
    isolated: set[str] = set()
    for stem, pages in names.items():
        if len(pages) > 1 or stem.startswith("drpage_"):
            isolated.add(stem)
        # 裁图、矫正和引擎二次裁图均以“来源 stem + 下划线 + 阶段”命名。
        for index, char in enumerate(stem):
            if char == "_" and stem[:index] in names:
                isolated.update((stem, stem[:index]))
    return {
        page: output / ".ocr_pages" / (
            "drpage_" + hashlib.sha256(page.name.encode()).hexdigest()
        )
        for stem in isolated for page in names[stem]
    }


def prepare_cache_root(path: Path) -> None:
    """只在任务自己的普通目录中建立隔离缓存。"""
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("逐页 OCR 缓存目录不得是符号链接")
    path.mkdir(parents=True, exist_ok=True)


def page_asset_keys(
    scoped_roots: Mapping[Path, Path], prepared_inputs: Mapping[Path, Path] | None,
) -> dict[Path, str]:
    """从实际缓存布局推导可发布的唯一插图和调试标识。"""
    if prepared_inputs is None:
        return {page: f"{root.name}_OCR" for page, root in scoped_roots.items()}
    return {
        page: f"{image.stem}_OCR" for page, image in prepared_inputs.items()
        if image.stem != page.stem
    }


def ocr_batches(
    images: list[Path], scoped_roots: dict[Path, Path], output: Path, size: int,
) -> Iterator[tuple[Path, list[tuple[int, Path]]]]:
    """同批共享写入目录，保持来源顺序，并在来源隔离边界处提前结束本批。"""
    groups = groupby(enumerate(images), lambda item: scoped_roots.get(item[1], output))
    for root, group in groups:
        if root != output:
            prepare_cache_root(root)
        while batch := list(islice(group, size)):
            yield root, batch
