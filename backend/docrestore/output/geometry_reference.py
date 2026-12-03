# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""逐页 bbox 底图权威引用。

新任务只保存实际 OCR 底图，并在 ``.ocr_geometry`` 中原子提交一份小型引用；
API 以目录是否存在区分新旧契约。目录一旦存在，即使引用损坏也不得回退到旧版
目录猜测，避免 resume 后把本轮 bbox 叠到上轮遗留的裁剪图。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal, Self

from docrestore.source_formats import is_page_filename

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

GEOMETRY_REFERENCE_DIRNAME = ".ocr_geometry"
LEGACY_GEOMETRY_DIRNAME = ".ocr_processed"
_REFERENCE_VERSION: Literal[1] = 1
_MAX_REFERENCE_BYTES = 64 * 1024
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"})

CoordinateSpace = Literal["input", "derived"]
GeometrySourceKind = Literal["original", "output", "unavailable"]


class GeometryReference(BaseModel):
    """磁盘上的单页底图引用；所有字段均视为不可信文件输入。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = _REFERENCE_VERSION
    page_filename: str
    source_kind: GeometrySourceKind
    coordinate_space: CoordinateSpace | None = None
    relative_path: str | None = None
    geometry_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    image_size: tuple[int, int]

    @field_validator("page_filename")
    @classmethod
    def _validate_page_filename(cls, value: str) -> str:
        _page_stem(value)
        return value

    @field_validator("relative_path")
    @classmethod
    def _validate_relative_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = PurePosixPath(value)
        if (
            not value
            or "\\" in value
            or path.is_absolute()
            or ".." in path.parts
            or "." in path.parts
        ):
            raise ValueError("geometry relative_path 非法")
        return path.as_posix()

    @model_validator(mode="after")
    def _validate_contract(self) -> Self:
        width, height = self.image_size
        if width < 0 or height < 0:
            raise ValueError("geometry image_size 不能为负数")
        if self.source_kind == "unavailable":
            if any((
                self.coordinate_space is not None,
                self.relative_path is not None,
                self.geometry_sha256 is not None,
            )):
                raise ValueError("unavailable geometry 不得携带路径、空间或哈希")
            return self
        if width <= 0 or height <= 0:
            raise ValueError("可用 geometry 的 image_size 必须为正数")
        if self.coordinate_space is None or self.geometry_sha256 is None:
            raise ValueError("可用 geometry 缺少坐标空间或哈希")
        if self.source_kind == "original":
            if self.coordinate_space != "input" or self.relative_path is not None:
                raise ValueError("原图 geometry 必须是 input 且不带相对路径")
        elif self.relative_path is None:
            raise ValueError("任务输出 geometry 缺少相对路径")
        return self


@dataclass(frozen=True)
class GeometryReferenceLookup:
    """引用查询结果；``authoritative`` 用于禁止错误回退 legacy。"""

    authoritative: bool
    reference: GeometryReference | None = None
    image_path: Path | None = None


def _page_stem(page_filename: str) -> str:
    """校验 API page key，并返回与历史产物一致的 stem。"""
    if not is_page_filename(page_filename):
        raise ValueError(f"非法 geometry page filename: {page_filename}")
    stem = Path(page_filename).stem
    if not stem or stem in {".", ".."}:
        raise ValueError(f"非法 geometry page stem: {stem}")
    return stem


def _root(output_dir: Path) -> Path:
    return output_dir.resolve(strict=False)


def _reference_directory(output_dir: Path) -> Path:
    return _root(output_dir) / GEOMETRY_REFERENCE_DIRNAME


def geometry_references_are_authoritative(output_dir: Path) -> bool:
    """目录存在或是 broken symlink 都表示新契约，禁止回退旧猜测。"""
    directory = _reference_directory(output_dir)
    return directory.exists() or directory.is_symlink()


def initialize_geometry_reference_directory(output_dir: Path) -> Path:
    """建立权威目录；拒绝 symlink、普通文件和输出根越界。"""
    root = _root(output_dir)
    directory = root / GEOMETRY_REFERENCE_DIRNAME
    if directory.is_symlink():
        raise OSError(f"{GEOMETRY_REFERENCE_DIRNAME} 不得是符号链接")
    directory.mkdir(parents=True, exist_ok=True)
    if not directory.is_dir():
        raise OSError(f"{GEOMETRY_REFERENCE_DIRNAME} 不是目录")
    resolved = directory.resolve(strict=True)
    if resolved != directory or not resolved.is_relative_to(root):
        raise OSError(f"{GEOMETRY_REFERENCE_DIRNAME} 越出输出目录")
    return resolved


def _filename_reference(directory: Path, page_filename: str) -> Path:
    key = hashlib.sha256(page_filename.encode()).hexdigest()
    return directory / f".source-{key}.json"


def geometry_reference_path(output_dir: Path, page_filename: str) -> Path:
    """返回页引用路径；本函数不创建目录。"""
    stem = _page_stem(page_filename)
    directory = _reference_directory(output_dir)
    alternate = _filename_reference(directory, page_filename)
    if (stem.casefold().startswith(".source-") or alternate.exists()
            or alternate.is_symlink()):
        return alternate
    return directory / f"{stem}.json"


def _verify_image(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: tuple[int, int],
    allow_final_symlink: bool = False,
) -> bool:
    """校验图片字节、OpenCV 解码尺寸和文件类型；异常统一返回 False。

    ``IMREAD_COLOR`` 与 worker/v6 的 identity probe 使用同一解码口径，尤其避免
    EXIF Orientation JPEG 被 Pillow 元数据尺寸误判。任务输出不允许 symlink；
    ``original`` 可显式放行最后一级 symlink，以兼容服务端 stage 输入。
    """
    try:
        import cv2  # noqa: PLC0415 — 与 worker/v6 identity probe 保持一致
        import numpy as np  # noqa: PLC0415
    except ImportError:
        return False
    try:
        mode = path.stat(follow_symlinks=allow_final_symlink).st_mode
        if not stat.S_ISREG(mode) or path.suffix.lower() not in _IMAGE_SUFFIXES:
            return False
        image_bytes = path.read_bytes()
        actual_sha256 = hashlib.sha256(image_bytes).hexdigest()
        if not hmac.compare_digest(actual_sha256, expected_sha256):
            return False

        encoded = np.frombuffer(image_bytes, dtype=np.uint8)
        decoded = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        if decoded is None:
            return False
        actual_size = (int(decoded.shape[1]), int(decoded.shape[0]))
        return actual_size == expected_size
    except (OSError, ValueError, cv2.error):
        return False


def _has_symlink_component(root: Path, relative_path: PurePosixPath) -> bool:
    """逐层 lstat，拒绝引用路径中的任意 symlink。"""
    current = root
    for part in relative_path.parts:
        current /= part
        if current.is_symlink():
            return True
    return False


def _resolve_output_image(
    output_dir: Path,
    reference: GeometryReference,
) -> Path | None:
    """把 output ref 收敛为输出根内、无 symlink 且 hash/尺寸匹配的图片。"""
    if reference.source_kind != "output" or reference.relative_path is None:
        return None
    root = _root(output_dir)
    relative = PurePosixPath(reference.relative_path)
    if _has_symlink_component(root, relative):
        return None
    lexical = root.joinpath(*relative.parts)
    try:
        resolved = lexical.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root):
        return None
    digest = reference.geometry_sha256
    if digest is None or not _verify_image(
        resolved,
        expected_sha256=digest,
        expected_size=reference.image_size,
    ):
        return None
    return resolved


def _load_reference_file(path: Path) -> GeometryReference | None:
    if path.is_symlink():
        return None
    try:
        file_stat = path.stat(follow_symlinks=False)
        if (
            not stat.S_ISREG(file_stat.st_mode)
            or file_stat.st_size > _MAX_REFERENCE_BYTES
        ):
            return None
        return GeometryReference.model_validate_json(path.read_bytes())
    except (OSError, ValueError):
        return None


def load_geometry_reference(
    output_dir: Path,
    page_filename: str,
    *,
    original_image_path: Path | None = None,
) -> GeometryReferenceLookup:
    """查询逐页权威引用；权威目录内任何异常均 fail-closed。

    ``original`` 不保存图片路径，读取方必须传入本次任务当前源页的词法路径；该
    路径可在最后一级是服务创建的 stage symlink，但当前字节哈希和 OpenCV 解码尺寸
    必须仍与 ref 一致。未绑定源页时 ``original`` 也视为不可用，避免旧 ref 在源图
    被替换、删除或重命名后继续承载 bbox。
    """
    directory = _reference_directory(output_dir)
    authoritative = directory.exists() or directory.is_symlink()
    if not authoritative:
        return GeometryReferenceLookup(authoritative=False)
    if directory.is_symlink() or not directory.is_dir():
        return GeometryReferenceLookup(authoritative=True)
    try:
        if directory.resolve(strict=True) != directory:
            return GeometryReferenceLookup(authoritative=True)
        path = geometry_reference_path(output_dir, page_filename)
    except (OSError, RuntimeError, ValueError):
        return GeometryReferenceLookup(authoritative=True)
    reference = _load_reference_file(path)
    if reference is None or reference.page_filename != page_filename:
        return GeometryReferenceLookup(authoritative=True)
    if reference.source_kind == "output":
        image_path = _resolve_output_image(output_dir, reference)
        if image_path is None:
            return GeometryReferenceLookup(authoritative=True)
        return GeometryReferenceLookup(True, reference, image_path)
    if reference.source_kind == "original":
        digest = reference.geometry_sha256
        if (
            original_image_path is None
            or original_image_path.name != page_filename
            or digest is None
            or not _verify_image(
                original_image_path,
                expected_sha256=digest,
                expected_size=reference.image_size,
                allow_final_symlink=True,
            )
        ):
            return GeometryReferenceLookup(authoritative=True)
    return GeometryReferenceLookup(True, reference, None)


def _atomic_write_reference(path: Path, reference: GeometryReference) -> None:
    """同目录临时文件 + fsync + replace，避免 API 读到半份 JSON。"""
    directory = path.parent
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=directory,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(
                reference.model_dump(mode="json"),
                target,
                ensure_ascii=False,
                indent=2,
            )
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def write_geometry_reference(
    output_dir: Path,
    reference: GeometryReference,
) -> Path:
    """原子写入已验证的引用。"""
    directory = initialize_geometry_reference_directory(output_dir)
    path = geometry_reference_path(output_dir, reference.page_filename)
    previous = _load_reference_file(path)
    if previous is not None and previous.page_filename != reference.page_filename:
        path = _filename_reference(directory, reference.page_filename)
    _atomic_write_reference(path, reference)
    return path


def publish_geometry_reference(
    *,
    output_dir: Path,
    page_filename: str,
    original_image_path: Path,
    geometry_image_path: Path,
    coordinate_space: CoordinateSpace,
    geometry_sha256: str,
    image_size: tuple[int, int],
) -> GeometryReference:
    """验证 PageOCR 几何证据、分类原图/任务输出并提交 ref。"""
    geometry = geometry_image_path.resolve(strict=True)
    original = original_image_path.resolve(strict=True)
    if not _verify_image(
        geometry,
        expected_sha256=geometry_sha256,
        expected_size=image_size,
    ):
        raise ValueError("geometry 图片的哈希、尺寸或格式不可信")
    if geometry.samefile(original):
        if coordinate_space != "input":
            raise ValueError("derived geometry 不得绑定原图")
        reference = GeometryReference(
            page_filename=page_filename,
            source_kind="original",
            coordinate_space=coordinate_space,
            geometry_sha256=geometry_sha256,
            image_size=image_size,
        )
    else:
        root = _root(output_dir)
        if not geometry.is_relative_to(root):
            raise ValueError("geometry 图片越出任务输出目录")
        relative = geometry.relative_to(root)
        if _has_symlink_component(root, PurePosixPath(relative.as_posix())):
            raise ValueError("geometry 图片路径不得包含符号链接")
        reference = GeometryReference(
            page_filename=page_filename,
            source_kind="output",
            coordinate_space=coordinate_space,
            relative_path=relative.as_posix(),
            geometry_sha256=geometry_sha256,
            image_size=image_size,
        )
    write_geometry_reference(output_dir, reference)
    return reference


def publish_unavailable_geometry_reference(
    *,
    output_dir: Path,
    page_filename: str,
    image_size: tuple[int, int],
) -> GeometryReference:
    """原子覆盖旧页引用，明确禁止 API 猜测旧处理图。"""
    reference = GeometryReference(
        page_filename=page_filename,
        source_kind="unavailable",
        image_size=image_size,
    )
    write_geometry_reference(output_dir, reference)
    return reference


def any_processed_geometry_reference(output_dir: Path) -> bool | None:
    """新契约返回是否存在可信 output ref；旧任务返回 None。"""
    directory = _reference_directory(output_dir)
    if not (directory.exists() or directory.is_symlink()):
        return None
    if directory.is_symlink() or not directory.is_dir():
        return False
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        reference = _load_reference_file(entry)
        if reference is None:
            continue
        expected = geometry_reference_path(output_dir, reference.page_filename)
        if entry != expected:
            continue
        lookup = load_geometry_reference(output_dir, reference.page_filename)
        if lookup.image_path is not None:
            return True
    return False


def remove_legacy_geometry_image(output_dir: Path, page_filename: str) -> None:
    """安全清理旧 ``.ocr_processed`` 副本；ref 已权威，失败可由调用方告警。"""
    root = _root(output_dir)
    directory = root / LEGACY_GEOMETRY_DIRNAME
    if directory.is_symlink():
        raise OSError(f"{LEGACY_GEOMETRY_DIRNAME} 不得是符号链接")
    if directory.exists():
        resolved = directory.resolve(strict=True)
        if not resolved.is_dir() or not resolved.is_relative_to(root):
            raise OSError(f"{LEGACY_GEOMETRY_DIRNAME} 越出输出目录")
    target = directory / f"{_page_stem(page_filename)}_ocr.png"
    target.unlink(missing_ok=True)
