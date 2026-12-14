# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""对明确跨编辑器栏粘连的路径框做局部复识。"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image

from docrestore.processing.code_column_ocr import (
    ColumnOCRConfig, enhance_column_crop, remap_crop_text_line,
)
from docrestore.processing.ide_meta_extract import (
    FILENAME_RE, IDEMeta, PathCandidate, _extract_for_column,
)
from docrestore.supervisor.base import ProcessTerminationError
from docrestore.utils.async_lifecycle import finish_before_cancel

if TYPE_CHECKING:
    from docrestore.models import PageOCR
    from docrestore.ocr.base import OCREngine
    from docrestore.processing.ide_layout import IDELayout


def crossed_metadata_columns(layout: IDELayout) -> set[int]:
    """找包含多个文件名且明显横跨栏界的面包屑框。"""
    affected: set[int] = set()
    for index, anchor in enumerate(layout.anchors[1:], start=1):
        boundary = anchor.x1_min
        for line in layout.above_code:
            left, _, right, _ = line.bbox
            if not left < boundary < right:
                continue
            overlap = min(boundary - left, right - boundary)
            if overlap < max(20, (right - left) * 0.1):
                continue
            if ">" in line.text and len(FILENAME_RE.findall(line.text)) >= 2:
                affected.update((index - 1, index))
    return affected


async def retry_crossed_metadata(
    page: PageOCR,
    layout: IDELayout,
    metas: list[IDEMeta],
    engine: OCREngine,
    workspace: Path,
) -> None:
    """仅复识粘连框所在栏；两种裁图一致才选用完整 breadcrumb 路径。"""
    affected = crossed_metadata_columns(layout)
    if not affected:
        return
    image_path = page.ocr_input_path or page.image_path
    try:
        with Image.open(image_path) as source:
            if source.size != page.image_size:
                for index in affected:
                    _unresolved(metas[index])
                return
            source.load()
            image = source.copy()
    except (OSError, ValueError):
        for index in affected:
            _unresolved(metas[index])
        return

    with image:
        crop_dir = Path(tempfile.mkdtemp(prefix=".code-meta-ocr-", dir=workspace))
        unconfirmed_writer = False
        try:
            for index in sorted(affected):
                anchor = layout.anchors[index]
                padding = min(50, max(6, anchor.x2_max - anchor.x1_min))
                right = (
                    layout.anchors[index + 1].x1_min
                    if index + 1 < len(layout.anchors) else image.width
                )
                box = (
                    max(0, anchor.x1_min - padding), 0,
                    min(image.width, right),
                    max(0, min(image.height, anchor.y_top - 2)),
                )
                if box[2] <= box[0] or box[3] <= box[1]:
                    _unresolved(metas[index])
                    continue
                candidates = [
                    await _read_crop(
                        image, box, index, variant, scale, engine, crop_dir,
                    )
                    for variant, scale in (("plain", 1), ("enhanced", 2))
                ]
                metas[index].path_candidates.extend(
                    candidate for candidate in candidates if candidate is not None
                )
                _select_consensus(metas[index], candidates)
        except ProcessTerminationError:
            unconfirmed_writer = True
            raise
        finally:
            if not unconfirmed_writer:
                shutil.rmtree(crop_dir)


async def _read_crop(
    image: Image.Image,
    box: tuple[int, int, int, int],
    index: int,
    variant: str,
    scale: int,
    engine: OCREngine,
    crop_dir: Path,
) -> PathCandidate | None:
    crop_path = crop_dir / f"column-{index}-{variant}.png"
    with image.crop(box) as crop:
        result_image = (
            crop if scale == 1
            else enhance_column_crop(crop, ColumnOCRConfig(scale=2))
        )
        try:
            result_image.save(crop_path)
        finally:
            if result_image is not crop:
                result_image.close()
    result = await finish_before_cancel(
        engine.ocr(crop_path, crop_dir), propagate=(ProcessTerminationError,),
    )
    lines = [
        remap_crop_text_line(line, box, scale)
        for line in result.text_lines
    ]
    parsed = _extract_for_column(index, lines)
    observed = next((
        candidate for candidate in parsed.path_candidates
        if candidate.source == "breadcrumb" and candidate.path
        and candidate.path == parsed.path
    ), None)
    if observed is None:
        return None
    return PathCandidate(
        path=observed.path, filename=observed.filename,
        language=observed.language, source="anchor_ocr",
        confidence=observed.confidence, raw_text=observed.raw_text,
        flags=[f"code.meta.anchor_ocr_{variant}"],
    )


def _select_consensus(
    meta: IDEMeta, candidates: list[PathCandidate | None],
) -> None:
    first, second = candidates
    if (
        first is None or second is None or not first.path
        or first.path != second.path
        or first.filename != first.path.rsplit("/", 1)[-1]
        or second.filename != first.filename
    ):
        _unresolved(meta)
        return
    first.flags.append("code.meta.anchor_ocr_selected")
    meta.path = first.path
    meta.filename = first.filename
    meta.language = first.language
    meta.path_confidence = min(first.confidence, second.confidence)
    meta.flags.append("code.meta.cross_column_recovered")


def _unresolved(meta: IDEMeta) -> None:
    """粘连且未能复识时，保留候选但不把混栏文本当作身份。"""
    meta.path = None
    meta.filename = None
    meta.path_confidence = 0.0
    if "code.meta.cross_column_unresolved" not in meta.flags:
        meta.flags.append("code.meta.cross_column_unresolved")
