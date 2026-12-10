# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""脱敏照片的本机临时证据和核验后的交付边界。"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import stat
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from pydantic import BaseModel, FiniteFloat

from docrestore.output.code_renderer import CODE_MODE_MARKER_FILENAME
from docrestore.output.doc_meta_sidecar import DOC_META_FILENAME
from docrestore.output.geometry_reference import (
    GEOMETRY_REFERENCE_DIRNAME,
    GeometryReference,
    load_geometry_reference,
    publish_geometry_reference,
)
from docrestore.output.layout_sidecar import (
    DOC_LAYOUT_FILENAME,
    LayoutPage,
    load_doc_layout,
    write_doc_layout,
)
from docrestore.output.renderer import (
    ANCHORED_DOCUMENT_FILENAME,
    PUBLISHED_IMAGES_FILENAME,
    published_images,
)
from docrestore.pipeline.canvas_ocr import CanvasRun, _candidate
from docrestore.pipeline.quality_report import (
    PRIVATE_OUTPUT_CONFLICT, protect_incomplete_code_report,
)
from docrestore.utils.workspace_writers import workspace_may_have_writer

_Row = tuple[FiniteFloat, FiniteFloat, FiniteFloat]


def validate_private_photo_leaf(output: Path) -> None:
    """拒绝会由 ZIP、插图或代码导出器解释为本次交付的异类历史产物。"""
    legacy = ("files", "files-index.json", ".ocr_pages", CODE_MODE_MARKER_FILENAME)
    if (any((output / name).exists() for name in legacy)
            or ((output / "document.md").exists()
                and not (output / PUBLISHED_IMAGES_FILENAME).is_file())
            or any(output.glob("*_OCR/result.mmd"))):
        raise ValueError(PRIVATE_OUTPUT_CONFLICT)


def validate_private_code_leaf(output: Path) -> None:
    """旧代码产物无法证明已通过当前隐私检查，保留原文件并拒绝复用。"""
    if not output.exists():
        return
    for item in output.iterdir():
        if item.name == ".quality_report.json":
            continue
        if (item.name == GEOMETRY_REFERENCE_DIRNAME and not item.is_symlink()
                and item.is_dir() and not any(item.iterdir())):
            continue
        raise ValueError(PRIVATE_OUTPUT_CONFLICT)


class _Transform(BaseModel):
    source: str
    preprocess_image: str
    screen_quad: tuple[tuple[FiniteFloat, FiniteFloat], ...] | None = None
    canvas_to_source: tuple[_Row, _Row, _Row]
    content_box: tuple[int, int, int, int] | None

    def verify_source(self, original: Path, preocr: Path) -> tuple[int, int]:
        """按原图重新采样，以画布像素核实投影或手动裁框。"""
        import cv2
        import numpy as np

        image = cv2.imread(str(original), cv2.IMREAD_COLOR)
        reference = _candidate(preocr, self.preprocess_image)
        canvas = cv2.imread(str(reference), cv2.IMREAD_COLOR)
        if image is None or canvas is None:
            raise ValueError("无法绑定脱敏版面与原图")
        height, width = canvas.shape[:2]
        matrix = np.array(self.canvas_to_source)
        if self.screen_quad is not None:
            if len(self.screen_quad) != 4:
                raise ValueError("原图画布四角不完整")
            quad = np.array(self.screen_quad, dtype=np.float32)
            corners = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1],
                                [0, height - 1]], dtype=np.float32)
            wanted = cv2.getPerspectiveTransform(corners, quad)
            restored = cv2.warpPerspective(
                image, cv2.getPerspectiveTransform(quad, corners), (width, height),
            )
        else:
            x, y = round(matrix[0, 2]), round(matrix[1, 2])
            if (x < 0 or y < 0 or x + width > image.shape[1]
                    or y + height > image.shape[0]):
                raise ValueError("脱敏版面的画布裁框越出来源照片")
            wanted = np.eye(3)
            wanted[:2, 2] = (x, y)
            restored = image[y:y + height, x:x + width]
        if (not np.allclose(matrix, wanted, rtol=0, atol=1e-9)
                or not np.array_equal(canvas, restored)):
            raise ValueError("脱敏版面的画布投影与原图像素不一致")
        return image.shape[1], image.shape[0]

    def source_box(
        self, bbox: tuple[int, int, int, int], size: tuple[int, int],
    ) -> tuple[int, int, int, int]:
        """将裁图方框的四个顶点投影到拍摄原图并取外接框。"""
        x0, y0, x1, y1 = bbox
        dx, dy = self.content_box[:2] if self.content_box else (0, 0)
        a, b, c = self.canvas_to_source
        xs, ys = [], []
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            x, y = x + dx, y + dy
            scale = c[0] * x + c[1] * y + c[2]
            if not scale:
                raise ValueError("画布到原图的投影无效")
            xs.append((a[0] * x + a[1] * y + a[2]) / scale)
            ys.append((b[0] * x + b[1] * y + b[2]) / scale)
        box = (max(0, math.floor(min(xs))), max(0, math.floor(min(ys))),
               min(size[0], math.ceil(max(xs))), min(size[1], math.ceil(max(ys))))
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("画布定位框投影到原图后为空")
        return box


class _Transforms(BaseModel):
    pages: list[_Transform]


def project_private_layout(run: CanvasRun, work: Path) -> None:
    """只从已脱敏定位块生成原图坐标，几何引用不携带画布或 OCR 底图。"""
    layout = load_doc_layout(work)
    if layout is None:
        if (work / DOC_LAYOUT_FILENAME).exists():
            raise ValueError("脱敏版面文件不可读")
        return
    manifest = _Transforms.model_validate_json(
        (run.preocr / "manifest.json").read_bytes(),
    )
    transforms = {Path(page.source).name: page for page in manifest.pages}
    originals = {path.name: path for path in run.source_hashes}
    projected: list[LayoutPage] = []
    for page in layout.pages:
        original = originals[page.filename]
        transform = transforms[page.filename]
        size = transform.verify_source(original, run.preocr)
        projected.append(replace(page, image_size=size, blocks=[
            replace(block, bbox=transform.source_box(block.bbox, size))
            for block in page.blocks
        ]))
        publish_geometry_reference(
            output_dir=work / "delivery", page_filename=page.filename,
            original_image_path=original, geometry_image_path=original,
            coordinate_space="input", geometry_sha256=run.source_hashes[original],
            image_size=size,
        )
    write_doc_layout(work / "delivery", replace(layout, pages=projected))


def _private_geometry_sources(work: Path) -> list[Path]:
    """只选择通过几何引用校验的底图和引用文件。"""
    geometry = work / GEOMETRY_REFERENCE_DIRNAME
    if geometry.is_symlink():
        raise ValueError("脱敏几何引用目录不能是符号链接")
    if not geometry.is_dir():
        return []
    sources: list[Path] = []
    for path in geometry.iterdir():
        if (path.is_symlink() or not path.is_file()
                or path.stat().st_size > 64 * 1024):
            raise ValueError("脱敏几何引用无效")
        reference = GeometryReference.model_validate_json(path.read_bytes())
        if reference.source_kind == "output":
            lookup = load_geometry_reference(work, reference.page_filename)
            if lookup.reference != reference or lookup.image_path is None:
                raise ValueError("脱敏几何底图未通过校验")
            if lookup.image_path not in sources:
                sources.append(lookup.image_path)
        sources.append(path)
    return sources


def _stage_delivery(
    work: Path, stage: Path, *, screen_document: bool, code_enabled: bool,
    code_incomplete: bool,
) -> list[tuple[Path, Path]]:
    """在目标文件系统备好全部已核验字节，暂存文件名不会被当成任务产物。"""
    if code_enabled:
        return _stage_code_delivery(work, stage, incomplete=code_incomplete)
    assets = published_images(work, work)
    if assets is None:
        raise ValueError("脱敏成稿缺少交付插图清单")
    sources = [work / name for name in (
        *sorted(assets), PUBLISHED_IMAGES_FILENAME, ANCHORED_DOCUMENT_FILENAME,
        "document.md", DOC_META_FILENAME,
    )]
    delivery = work / "delivery"
    if (delivery / DOC_LAYOUT_FILENAME).is_file():
        sources.extend((delivery / GEOMETRY_REFERENCE_DIRNAME).iterdir())
        sources.append(delivery / DOC_LAYOUT_FILENAME)
    elif not screen_document:
        # PDF 和 PPT 没有画布投影，复制自身已检查版面及明确登记的底图。
        for name in (DOC_LAYOUT_FILENAME, ".ppt_layout.json"):
            if (work / name).is_file():
                sources.append(work / name)
        sources.extend(_private_geometry_sources(work))
    sources.append(work / ".quality_report.json")
    files = []
    for index, source in enumerate(sources):
        if source.is_symlink() or not source.is_file():
            raise ValueError("脱敏成稿的交付文件不完整")
        temporary = stage / str(index)
        with source.open("rb") as src, temporary.open("xb") as dest:
            shutil.copyfileobj(src, dest)
        temporary.chmod(0o600)
        root = delivery if source.is_relative_to(delivery) else work
        files.append((temporary, source.relative_to(root)))
    return files


def _private_code_index(index_path: Path) -> set[str]:
    """读取并核验每个源码的相对路径。"""
    index = json.loads(index_path.read_bytes())
    if not isinstance(index, list):
        raise ValueError("脱敏代码索引无效")
    expected: set[str] = set()
    for entry in index:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ValueError("脱敏代码索引无效")
        relative = Path(entry["path"])
        if (relative.is_absolute() or not relative.parts or ".." in relative.parts
                or relative.as_posix() in expected):
            raise ValueError("脱敏代码索引路径无效")
        expected.add(relative.as_posix())
    return expected


def _private_code_sources(work: Path, *, incomplete: bool) -> list[Path]:
    """核对源码目录和索引，收集可以交付的文件。"""
    files_root = work / "files"
    index_path = work / "files-index.json"
    if files_root.is_symlink() or not files_root.is_dir() or index_path.is_symlink():
        raise ValueError("脱敏代码交付目录无效")
    expected = _private_code_index(index_path)
    sources = [work / name for name in ("document.md", DOC_META_FILENAME)]
    if not incomplete:
        sources.append(index_path)
    actual: set[str] = set()
    for path in files_root.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("脱敏代码交付含无效文件")
        if path.is_file():
            actual.add(path.relative_to(files_root).as_posix())
            if not incomplete:
                sources.append(path)
    if actual != expected:
        raise ValueError("脱敏代码文件与索引不一致")
    if not incomplete and (work / ".code_layout.json").exists():
        sources.append(work / ".code_layout.json")
        sources.extend(_private_geometry_sources(work))
    sources.append(work / ".quality_report.json")
    return sources


def _stage_code_delivery(
    work: Path, stage: Path, *, incomplete: bool,
) -> list[tuple[Path, Path]]:
    """仅交付索引登记的源码、兼容正文、状态和已验证的定位底图。"""
    files = []
    for index_number, source in enumerate(
        _private_code_sources(work, incomplete=incomplete),
    ):
        if source.is_symlink() or not source.is_file():
            raise ValueError("脱敏代码交付文件不完整")
        temporary = stage / str(index_number)
        if incomplete and source.name == ".quality_report.json":
            report = json.loads(source.read_bytes())
            if not isinstance(report, dict):
                raise ValueError("未完成的代码质量报告无效")
            temporary.write_text(json.dumps(
                protect_incomplete_code_report(report), ensure_ascii=False, indent=2,
            ), encoding="utf-8")
        else:
            with source.open("rb") as src, temporary.open("xb") as dest:
                shutil.copyfileobj(src, dest)
        temporary.chmod(0o600)
        files.append((temporary, source.relative_to(work)))
    marker = stage / str(len(files))
    marker.touch(mode=0o600, exist_ok=False)
    files.insert(0, (marker, Path(CODE_MODE_MARKER_FILENAME)))
    return files


async def publish_private_document(
    work: Path, output: Path, *, screen_document: bool = True,
    code_enabled: bool = False, code_incomplete: bool = False,
) -> None:
    """大文件复制在线程中完成。取消时等待它退出，成功后最后提交质量摘要。"""
    from docrestore.output.exporters.base import EXPORT_CACHE_DIRNAME

    with TemporaryDirectory(prefix=".delivery-", dir=output) as directory:
        stage = asyncio.create_task(
            asyncio.to_thread(
                _stage_delivery, work, Path(directory), screen_document=screen_document,
                code_enabled=code_enabled, code_incomplete=code_incomplete,
            ),
        )
        try:
            files = await asyncio.shield(stage)
        except asyncio.CancelledError:
            while not stage.done():
                try:
                    await asyncio.shield(stage)
                except asyncio.CancelledError:
                    continue
            stage.result()
            raise
        export_cache = output / EXPORT_CACHE_DIRNAME
        if export_cache.is_symlink():
            raise ValueError("脱敏文档导出目录无效")
        if export_cache.exists():
            shutil.rmtree(export_cache)
        for temporary, relative in files:
            target = output / relative
            if target.parent.is_symlink():
                raise ValueError("脱敏交付路径无效")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary.replace(target)


@contextmanager
def _private_directory_lock(path: Path, *, wait: bool) -> Iterator[None]:
    """在目录 inode 上持有进程租约；内核在宿主异常退出时释放。"""
    import fcntl

    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        identity = os.fstat(descriptor)
        if identity.st_uid != os.getuid() or stat.S_IMODE(identity.st_mode) != 0o700:
            raise ValueError("脱敏画布工作区的所有者或权限不正确")
        flags = fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB)
        fcntl.flock(descriptor, flags)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def document_work_directory(output: Path, *, private_canvas: bool) -> Iterator[Path]:
    """在交付树外持有目录租约，退出和遗留回收都须先确认没有写者。"""
    if not private_canvas:
        yield output
        return
    base = Path(gettempdir()).resolve() / f"docrestore-private-{os.getuid()}"
    if base.is_relative_to(output.resolve()) or output.resolve().is_relative_to(base):
        raise ValueError("脱敏画布工作区必须位于任务输出树之外")
    base.mkdir(mode=0o700, exist_ok=True)
    with ExitStack() as run:
        with _private_directory_lock(base, wait=True):
            # 根锁覆盖「创建再租用」的窗口，其他实例只能清理已无宿主持锁的任务。
            for child in base.iterdir():
                if not re.fullmatch(r"run-[0-9a-f]{32}", child.name):
                    continue
                try:
                    with _private_directory_lock(child, wait=False):
                        _remove_idle_workspace(child)
                except (BlockingIOError, FileNotFoundError):
                    continue
            path = base / f"run-{uuid.uuid4().hex}"
            path.mkdir(mode=0o700)
            run.enter_context(_private_directory_lock(path, wait=False))
            run.callback(_remove_idle_workspace, path)
        yield path


def _remove_idle_workspace(path: Path) -> None:
    """仅在持有此目录的独占锁时调用，未知写者保留原目录及登记。"""
    if not workspace_may_have_writer(path):
        shutil.rmtree(path)
