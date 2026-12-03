# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""显式下载并检查开发环境的画布模型；OCR 任务本身始终离线。"""

from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict

from docrestore.runtime.paddle_profile import (
    PADDLE_ARTIFACT_IDS,
    PADDLE_ARTIFACT_REVISIONS,
    verify_paddle_model_content,
)

_KEYS = ("structure-layout", "canvas-text-detection", "canvas-text-recognition", "vl-layout")
_FILES = ("inference.yml", "inference.json", "inference.pdiparams")
Downloader = Callable[[str, str, str], Path]


class ModelCheck(TypedDict):
    revision: str
    sha256: dict[str, str]


def _download(name: str, revision: str, filename: str) -> Path:
    """从 Paddle 官方模型仓固定 revision 获取文件，不依赖浮动默认分支。"""
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(
        repo_id=f"PaddlePaddle/{name}", revision=revision, filename=filename, token=False,
    ))


def _copy_required(source: Path, destination: Path) -> None:
    destination.mkdir()
    for filename in _FILES:
        shutil.copyfile(source / filename, destination / filename)


def _hashes(directory: Path) -> dict[str, str]:
    result = {}
    for filename in _FILES:
        with (directory / filename).open("rb") as stream:
            result[filename] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def _publish_model(ready: Path, target: Path) -> None:
    """原子发布完整目录，任何并发创建均报错，不能替换已有用户数据。"""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, "系统不支持原子发布画布模型")
    rename.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
    ]
    rename.restype = ctypes.c_int
    # AT_FDCWD + RENAME_NOREPLACE；两目录均在同一文件系统。
    if rename(-100, os.fsencode(ready), -100, os.fsencode(target), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, "无法原子发布画布模型", str(target))


def prepare_models(root: Path, *, check_only: bool = False,
                   downloader: Downloader = _download) -> dict[str, ModelCheck]:
    """验证已有目录；只在目录缺失时准备新目录，不删除或覆盖已有权重。"""
    if not check_only:
        root.mkdir(parents=True, exist_ok=True)
    result: dict[str, ModelCheck] = {}
    for key in _KEYS:
        name, revision = PADDLE_ARTIFACT_IDS[key], PADDLE_ARTIFACT_REVISIONS[key]
        target = root / name
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise ValueError(f"模型目录不是普通目录：{name}")
        existed = target.exists()
        if not existed and check_only:
            raise FileNotFoundError(f"画布模型缺失：{name}")
        with tempfile.TemporaryDirectory(prefix="docrestore-canvas-model-") as temporary:
            stage = Path(temporary) / name
            if existed:
                # PaddleX 缓存可能含 .cache；只检查 worker 实际加载的三个文件。
                _copy_required(target, stage)
                origin = "existing-unverified-revision"
            else:
                stage.mkdir()
                for filename in _FILES:
                    shutil.copyfile(downloader(name, revision, filename), stage / filename)
                origin = revision
            verify_paddle_model_content(key, stage)
            hashes = _hashes(stage)
            if not existed:
                # 在目标文件系统准备完整目录；并发出现的目标不会被替换。
                with tempfile.TemporaryDirectory(prefix=".canvas-model-", dir=root) as tmp:
                    ready = Path(tmp) / name
                    _copy_required(stage, ready)
                    _publish_model(ready, target)
            result[name] = {"revision": origin, "sha256": hashes}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-root", type=Path, default=Path.home() / ".paddlex/official_models")
    parser.add_argument("--check-only", action="store_true", help="只检查现有权重，不联网")
    args = parser.parse_args()
    result = prepare_models(args.model_root, check_only=args.check_only)
    print(json.dumps(result, ensure_ascii=False, indent=2))  # noqa: T201 — 仅模型身份与摘要。


if __name__ == "__main__":
    main()
