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

"""手动选区和插图裁剪工具，以及供离线实验对照的旧版横向投影算法。

普通文档照片由 pipeline.canvas_ocr 编排画布、PP 版面和成稿核验。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import cv2
import numpy as np
from cv2.typing import MatLike
from numpy.typing import NDArray

from docrestore.processing.slide_rectify import Quad, warp_quad
from docrestore.source_formats import PHOTO_SUFFIXES

logger = logging.getLogger(__name__)

#: OpenCV BGR 图像类型别名。
ImageBGR = MatLike

#: 垂直投影只取中间高度带 ``[top, bottom]``，避开顶部浏览器 UI 与底部设备 / 桌面。
_BAND_TOP = 0.18
_BAND_BOTTOM = 0.82
#: 抑制图像最外侧 ratio 宽度的二值化边缘伪影（伪影尖峰会污染列段）。
_EDGE_RATIO = 0.02
#: 文本列密度阈值（相对峰值）：正文列远高于此，与侧栏间深沟壑（~2–3%）低于此被分隔。
_LEVEL_RATIO = 0.08
#: 1D 闭运算核宽（相对图宽）：仅填正文内部小空隙（表格列缝等），须 < 侧栏沟壑宽。
_CLOSE_RATIO = 0.015
#: 横向膨胀核宽（相对图宽，单次迭代）：把每行文字连成实条，强化"列"结构。
#: 须 > 词间距；两侧膨胀合计 + 闭运算须 < 栏间沟壑，否则桥接侧栏。
#: 相对化为消除分辨率耦合——旧版固定 61px×2 次迭代在低分辨率图（截图 / 远拍 /
#: 压缩图）下把沟壑填平，同一版式高分辨率成功、低分辨率批量失效。
#: 取值在校准样本（w=3488）上与旧版"(61,3) 核 ×2 次迭代"严格等效：横向单侧
#: 扩 ~60px、纵向单侧扩 2px（故核高 5 而非 3——纵向少 1px 行条变薄，稀疏处
#: 投影掉下阈值列段碎裂，实测右边界收窄 76–216px 切进正文）。横向再小会让
#: 正文列在行尾 / 段落留白处碎裂。
_DILATE_W_RATIO = 0.0345
_DILATE_H = 5
#: 投影曲线平滑核宽（相对图宽；在校准样本 w=3488 上等于旧版固定 25px）。
_BLUR_RATIO = 0.007
#: 已知局限（实验证据，勿再尝试"竖线预滤"）：沟壑正中的长竖直分隔线（文档站
#: border）会经膨胀把侧栏桥进正文段。曾实现"二值图减除细长竖线"修复，真实
#: 照片回归 7/36：正文内部恰靠表格边框等细竖线维持投影连续，删线把正文拆成
#: 两段（最差丢半列）。该场景留待后端兜底（贴侧栏的分隔线无害，居中线少见）。
#: 歧义拒绝：选中段不含画面中心时，竞争段质量 ≥ 此比例×选中段且更靠中心
#: → 无法可靠分辨正文列，放行原图（裁错列丢正文远比不裁危险，宁可不裁）。
_AMBIGUOUS_MASS_RATIO = 0.25
#: 自适应二值化参数（blockSize 须为奇数 / C 为常数减项），经样本调校。
_ADAPTIVE_BLOCK = 31
_ADAPTIVE_C = 15


def _odd(v: int, lo: int) -> int:
    """夹取到 ≥ ``lo`` 的奇数（OpenCV 核 / blur 尺寸按惯例用奇数）。"""
    v = max(lo, v)
    return v if v % 2 == 1 else v + 1


def _runs(mask: NDArray[np.bool_]) -> list[tuple[int, int]]:
    """返回布尔序列里 True 的连续段 ``[(start, end_exclusive), ...]``。"""
    out: list[tuple[int, int]] = []
    start: int | None = None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, int(mask.shape[0])))
    return out


def _pick_segment(
    segs: list[tuple[int, int]],
    col: NDArray[np.float32],
    center: int,
) -> tuple[int, int] | None:
    """按"文本质量 × 中心距离衰减"挑正文列段；无法可靠分辨返回 ``None``。

    质量分 = 段内投影积分（宽 × 密度）× (1 − 段中心到画面中心的距离 / 图宽)。
    两个失效模式互相制衡：
    - 旧版"硬中心先验"在偏拍（正文不跨画面中心）时退化为最宽段碰运气，
      最差把宽侧栏当正文裁掉整列正文 → 质量项压制；
    - 纯质量分在稀疏正文页（短行术语表）会锚到更密的左导航（设计期踩坑①
      的变体）→ 中心距离衰减压制（侧栏贴边，衰减至 ~0.5–0.7）。
    居中构图（常态）下正文两项皆优，行为与旧版一致。

    兜底：极端形态（导航质量数倍于稀疏正文）衰减也压不住 → 选中段不含画面
    中心且存在更靠中心的可观竞争段（≥ ``_AMBIGUOUS_MASS_RATIO``×选中段质量）
    时判歧义返回 ``None``，由调用方放行原图——裁错列丢正文远比不裁危险。
    """
    def mass(seg: tuple[int, int]) -> float:
        return float(col[seg[0]:seg[1]].sum())

    def dist(seg: tuple[int, int]) -> float:
        return abs((seg[0] + seg[1]) / 2 - center)

    best = max(
        segs,
        key=lambda s: mass(s) * (1.0 - dist(s) / max(1, 2 * center)),
    )
    if best[0] <= center < best[1]:
        return best
    best_mass = mass(best)
    best_dist = dist(best)
    ambiguous = any(
        s != best
        and mass(s) >= _AMBIGUOUS_MASS_RATIO * best_mass
        and dist(s) < best_dist
        for s in segs
    )
    return None if ambiguous else best


def detect_content_lr(image_bgr: ImageBGR) -> tuple[int, int] | None:
    """检测正文主列左右边界 ``(x0, x1)``；检测不可靠返回 ``None``（不抛异常）。

    流程：自适应二值化取文字 → 滤除栏间长竖线 → 横向膨胀连行 → 中间高度带
    垂直投影 → 去边缘伪影 → 低阈值取文本列（正文列连续，与侧栏间的深沟壑被
    分隔）→ 按"文本质量 × 中心软先验"挑正文段。

    膨胀 / 平滑 / 闭运算核宽均按图宽等比缩放（在校准样本 w=3488 上与旧版固定
    像素值等效），同一版式在不同分辨率下行为一致。
    """
    if image_bgr.size == 0:
        return None
    h, w = image_bgr.shape[:2]
    if w < 10 or h < 10:
        return None
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    binary = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
        cv2.THRESH_BINARY_INV, _ADAPTIVE_BLOCK, _ADAPTIVE_C,
    )
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (_odd(int(_DILATE_W_RATIO * w), 9), _DILATE_H),
    )
    dil = cv2.dilate(binary, kernel, iterations=1)
    band = dil[int(_BAND_TOP * h):int(_BAND_BOTTOM * h), :]
    col = (band > 0).sum(axis=0).astype(np.float32)
    blur_w = _odd(int(_BLUR_RATIO * w), 11)
    col = cv2.blur(col.reshape(1, -1), (1, blur_w)).ravel().astype(np.float32)
    peak = float(col.max())
    if peak <= 0:
        return None
    edge = int(_EDGE_RATIO * w)
    if edge > 0:
        col[:edge] = 0.0
        col[-edge:] = 0.0
    mask: NDArray[np.bool_] = col > peak * _LEVEL_RATIO
    close_w = max(11, int(_CLOSE_RATIO * w))
    ck = cv2.getStructuringElement(cv2.MORPH_RECT, (close_w, 1))
    closed_src = (mask.astype(np.uint8) * 255).reshape(1, -1)
    closed: NDArray[np.bool_] = (
        cv2.morphologyEx(closed_src, cv2.MORPH_CLOSE, ck).ravel() > 0
    )
    segs = _runs(closed)
    if not segs:
        return None
    picked = _pick_segment(segs, col, w // 2)
    if picked is None:
        return None
    x0, x1 = picked
    if x1 - x0 < 2:
        return None
    return int(x0), int(x1)


#: 框宽 / 图宽 > 此比例 → 无明显侧栏（已人工裁剪 / 全屏文档）→ 跳过裁剪（恒等放行）。
_SKIP_RATIO = 0.9
#: 框宽 / 图宽 < 此比例 → 正文不应这么窄，视为误检 → 跳过回退原图（宁可不裁）。
_MIN_RATIO = 0.2


def _crosses_crop_boundary(image_bgr: ImageBGR, box: tuple[int, int]) -> bool:
    """检测候选裁剪线是否切进文字行、表格线或插图等横向结构。

    分别检查暗字和亮字，横向闭运算仅连接相近笔画。一个足够长的跨界结构
    或同侧多个跨界结构都视为裁剪有歧义；整页放行比只扩大一侧更能保护
    与被截断结构相连、但不直接穿过边界的内容。
    """
    h, w = image_bgr.shape[:2]
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(3, int(w * 0.012)), 3),
    )
    margin = max(1, int(w * 0.006))
    for threshold_type, offset in (
        (cv2.THRESH_BINARY_INV, 15), (cv2.THRESH_BINARY, -15),
    ):
        binary = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, threshold_type,
            _ADAPTIVE_BLOCK, offset,
        )
        band = binary[int(_BAND_TOP * h):int(_BAND_BOTTOM * h), :]
        closed = cv2.morphologyEx(band, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(
            closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE,
        )
        for boundary in box:
            crossings = 0
            for contour in contours:
                x, _, width, height = cv2.boundingRect(contour)
                if (x >= boundary - margin or x + width <= boundary + margin
                        or height <= 2 or height >= h * 0.08):
                    continue
                crossings += 1
                if width >= w * 0.2 or crossings >= 2:
                    return True
    return False


def compute_crop_box(image_bgr: ImageBGR) -> tuple[int, int] | None:
    """计算正文裁剪框 ``(x0, x1)``；应跳过则返回 ``None``（恒等放行原图）。

    在 ``detect_content_lr`` 基础上加"已裁剪 / 误检跳过"判据：

    - 框宽占比 > ``_SKIP_RATIO``：图中无明显侧栏（已人工裁剪 / 全屏文档）→ 跳过。
    - 框宽占比 < ``_MIN_RATIO``：正文不应这么窄，视为误检 → 跳过回退原图。
    - 文字或图形明显横跨候选边界：存在切入正文的歧义 → 跳过回退原图。

    其余（合理占比）返回裁剪框；纵向由调用方取整高（MVP）。
    """
    box = detect_content_lr(image_bgr)
    if box is None:
        return None
    x0, x1 = box
    w = int(image_bgr.shape[1])
    if w <= 0:
        return None
    ratio = (x1 - x0) / w
    if ratio > _SKIP_RATIO or ratio < _MIN_RATIO:
        return None
    if _crosses_crop_boundary(image_bgr, box):
        logger.debug("正文裁剪边界与横向内容相交，保留原图")
        return None
    return box


def _save_cropped(
    image: ImageBGR,
    image_path: Path,
    output_dir: Path,
    box_xyxy: tuple[int, int, int, int],
    *,
    save_debug: bool,
    debug_dir: str,
    lossless: bool = False,
) -> Path:
    """按 ``(x0,y0,x1,y1)`` 裁剪并落盘到 ``output_dir/<debug_dir>``。

    自动检测与用户手动框共用的落盘段。返回裁剪图路径；写盘失败回退原图路径
    （兑现"任何失败回退原图、不中断下游 OCR"契约，与 slide_rectify 一致）。
    """
    x0, y0, x1, y1 = box_xyxy
    cropped = image[y0:y1, x0:x1]
    crop_dir = output_dir / debug_dir
    stem = image_path.stem
    suffix = image_path.suffix or ".jpg"
    # 后缀区分同页处理阶段；与另一来源页的隔离由流水线分配的 output_dir 保证。
    after_path = crop_dir / (
        f"{stem}_content.png" if lossless else f"{stem}_crop{suffix}"
    )
    try:
        crop_dir.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(after_path), cropped):
            logger.warning("裁剪图写盘失败，回退原图：%s", Path(image_path.name))
            return image_path
        if save_debug:
            vis = image.copy()
            cv2.rectangle(
                vis, (x0, y0), (x1, max(y0, y1 - 1)), (0, 0, 255), 6,
            )
            cv2.imwrite(str(crop_dir / f"{stem}_box{suffix}"), vis)
    except (OSError, cv2.error):
        logger.warning(
            "裁剪图落盘异常，回退原图：%s", Path(image_path.name), exc_info=True,
        )
        return image_path
    return after_path


def _crop_sync(
    image_path: Path,
    output_dir: Path,
    *,
    save_debug: bool,
    debug_dir: str,
    lossless: bool = False,
) -> Path:
    """``crop_page`` 的同步实现（在 to_thread 中运行）。

    返回供下游 OCR 使用的图片路径：裁剪成功 → 裁剪图路径；任何失败 / 跳过 → 原图路径。
    """
    image = cv2.imread(str(image_path))
    if image is None:
        logger.warning("正文裁剪读图失败，回退原图：%s", image_path)
        return image_path
    box = compute_crop_box(image)
    if box is None:
        logger.info(
            "未检测到可裁剪正文区（已裁剪 / 无侧栏 / 检测不可靠），回退原图：%s",
            Path(image_path.name),
        )
        return image_path
    x0, x1 = box
    # 保存源图解码后的裁剪像素，避免 JPEG 再次量化细笔画。
    return _save_cropped(
        image, image_path, output_dir, (x0, 0, x1, int(image.shape[0])),
        save_debug=save_debug, debug_dir=debug_dir, lossless=lossless,
    )


def _crop_manual_sync(
    image_path: Path,
    output_dir: Path,
    box: tuple[int, int, int, int],
    *,
    save_debug: bool,
    debug_dir: str,
) -> Path:
    """``crop_page_manual`` 的同步实现：跳过检测，直接按用户框裁剪。

    框夹取到图内；全图框是显式“保持整图” sentinel，直接返回原图但仍由
    ``_prepare_ocr_input`` 的手动分支跳过模式自动预处理。读图失败 / 写盘失败
    回退原图（同 ``_crop_sync`` 契约）。
    """
    image = cv2.imread(str(image_path))
    if image is None:
        logger.warning("手动裁剪读图失败，回退原图：%s", image_path)
        return image_path
    h, w = image.shape[:2]
    x0 = max(0, min(box[0], w - 1))
    y0 = max(0, min(box[1], h - 1))
    x1 = max(x0 + 1, min(box[2], w))
    y1 = max(y0 + 1, min(box[3], h))
    if (x0, y0, x1, y1) == (0, 0, w, h):
        logger.info("手动裁剪为全图框，保持原图并跳过自动预处理：%s", image_path)
        return image_path
    return _save_cropped(
        image, image_path, output_dir, (x0, y0, x1, y1),
        save_debug=save_debug, debug_dir=debug_dir,
    )


async def crop_page_manual(
    image_path: Path,
    output_dir: Path,
    box: tuple[int, int, int, int],
    *,
    save_debug: bool = True,
    debug_dir: str = ".content_crop",
) -> Path:
    """按用户手动框（任务级 ``OCRConfig.crop_boxes``）裁剪一页，供 OCR 用。

    非全图裁剪落 ``output_dir/<debug_dir>``；全图框直接复用原图并作为显式
    no-op。**绝不写用户目录**——旧版"建任务前
    就地覆盖原图"在只读挂载（NAS）上 imwrite 静默失败、可写时又会毁原图，
    已废弃。任何失败回退原图路径，不中断下游 OCR。
    """
    return await asyncio.to_thread(
        _crop_manual_sync,
        image_path,
        output_dir,
        box,
        save_debug=save_debug,
        debug_dir=debug_dir,
    )


async def crop_page(
    image_path: Path,
    output_dir: Path,
    *,
    save_debug: bool = True,
    debug_dir: str = ".content_crop",
    lossless: bool = False,
) -> Path:
    """用于离线对照的旧版投影裁剪。OpenCV 阻塞调用走 to_thread。

    任何失败（读图失败 / 检测不可靠 / 已裁剪跳过 / 写盘失败）都回退原图路径，
    保证下游 OCR 不中断。返回供 OCR 使用的图片路径。
    """
    return await asyncio.to_thread(
        _crop_sync,
        image_path,
        output_dir,
        save_debug=save_debug,
        debug_dir=debug_dir,
        lossless=lossless,
    )


#: 检测框 (x0, y0, x1, y1)，原图像素坐标系。
CropBoxTuple = tuple[int, int, int, int]
#: 四角点 (左上, 右上, 右下, 左下)，每点 (x, y)，原图像素坐标系。顺序即角色，
#: 由调用方（前端固定角色手柄）保证，供四角透视校正。
QuadTuple = tuple[
    tuple[int, int], tuple[int, int], tuple[int, int], tuple[int, int],
]


class DegenerateQuadError(Exception):
    """四角校正的四边形退化（近共线 sliver），无法透视矫正。

    与"读图失败"区分：让路由把它映射成 400（区域无效）而非 404（源图不存在）。
    """


def list_crop_images(image_dir: Path) -> list[tuple[str, int, int]]:
    """返回手动画框所需的原图相对名、宽、高，自动裁图由任务内的 PP 负责。"""
    items: list[tuple[str, int, int]] = []
    for p in sorted(image_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in PHOTO_SUFFIXES:
            continue
        img = cv2.imread(str(p))
        if img is None:
            # 与 _crop_sync 对齐：读图失败要可见，否则整批损坏/权限问题被静默吞、
            # 前端无法区分"无需裁剪"与"读不出来"。
            logger.warning("手动裁剪清单读图失败，跳过: %s", p)
            continue
        h, w = img.shape[:2]
        items.append((str(p.relative_to(image_dir)), w, h))
    return items


#: 手动重截插图的文件名前缀（区别于 OCR 自动抽取的 ``{stem}_{N}``）。
_MANUAL_FIGURE_PREFIX = "manual_"


def _next_manual_figure_name(images_dir: Path) -> str:
    """扫描 images_dir 下现存 ``manual_N.jpg``，返回下一个空闲序号文件名。

    取最大现存序号 +1，避免覆盖 OCR 自动抽取的图或已有的手动截图。
    目录不存在视为无现存手动图（返回 ``manual_1.jpg``）。
    """
    max_n = 0
    if images_dir.is_dir():
        for p in images_dir.glob(f"{_MANUAL_FIGURE_PREFIX}*.jpg"):
            stem = p.stem[len(_MANUAL_FIGURE_PREFIX):]
            if stem.isdigit():
                max_n = max(max_n, int(stem))
    return f"{_MANUAL_FIGURE_PREFIX}{max_n + 1}.jpg"


def _figure_image(source: Path | bytes) -> ImageBGR:
    """派生图直接解码已核验的 PNG，普通照片继续按路径读取。"""
    if isinstance(source, bytes):
        image = cv2.imdecode(np.frombuffer(source, np.uint8), cv2.IMREAD_COLOR)
    else:
        image = cv2.imread(str(source))
    if image is None:
        raise ValueError("手动裁剪读图失败")
    return image


def crop_region_to_images(
    source_image: Path | bytes,
    images_dir: Path,
    box: CropBoxTuple,
) -> str:
    """从 source_image 按 box 裁一块，存进 images_dir，返回生成的文件名。

    供编辑模式"手动重截插图"：用户框选源图某区域 → 裁出 → 存为 ``manual_N.jpg``。
    box 越界自动夹取到图内有效范围。读图失败抛 ``ValueError``，写盘失败抛 ``OSError``，
    由调用方转成 API 错误（本函数不吞异常，与逐页裁剪"失败回退原图"语义不同——
    手动重截是显式用户动作，失败要让用户看到，不能静默）。
    """
    img = _figure_image(source_image)
    h, w = img.shape[:2]
    x0 = max(0, min(box[0], w - 1))
    y0 = max(0, min(box[1], h - 1))
    x1 = max(x0 + 1, min(box[2], w))
    y1 = max(y0 + 1, min(box[3], h))
    cropped = img[y0:y1, x0:x1]
    images_dir.mkdir(parents=True, exist_ok=True)
    name = _next_manual_figure_name(images_dir)
    out_path = images_dir / name
    if not cv2.imwrite(str(out_path), cropped):
        raise OSError(f"裁剪图写盘失败: {out_path}")
    return name


def crop_quad_to_images(
    source_image: Path | bytes,
    images_dir: Path,
    quad: QuadTuple,
) -> str:
    """从 source_image 按四角点透视矫正裁一块，存进 images_dir，返回文件名。

    供编辑模式"四角校正"：用户在源图上放 4 个角点（左上 / 右上 / 右下 / 左下）
    框住倾斜 / 透视变形的插图 → 透视变换矫正为正视矩形 → 存为 ``manual_N.jpg``。
    角点先夹取到图内（越界点会让透视矩阵异常）；**按给定角色顺序信任、不按几何
    重排**（否则旋转的插图会被重标角点而矫正成错向）。

    与 ``crop_region_to_images`` 同属显式用户动作：读图失败 / 退化四边形抛
    ``ValueError``、写盘失败抛 ``OSError``，由调用方转 API 错误（不静默回退）。
    """
    img = _figure_image(source_image)
    h, w = img.shape[:2]

    def _clamp(point: tuple[int, int]) -> tuple[int, int]:
        return (max(0, min(point[0], w - 1)), max(0, min(point[1], h - 1)))

    q = Quad(
        top_left=_clamp(quad[0]),
        top_right=_clamp(quad[1]),
        bottom_right=_clamp(quad[2]),
        bottom_left=_clamp(quad[3]),
    )
    warped = warp_quad(img, q)
    if warped is None:
        raise DegenerateQuadError(f"退化四边形，无法矫正: {quad}")
    images_dir.mkdir(parents=True, exist_ok=True)
    name = _next_manual_figure_name(images_dir)
    out_path = images_dir / name
    if not cv2.imwrite(str(out_path), warped):
        raise OSError(f"裁剪图写盘失败: {out_path}")
    return name


# 注：旧版 `apply_crop_boxes`（建任务前**就地覆盖**用户目录原图）已删除——
# 只读挂载（NAS CIFS）上 cv2.imwrite 静默失败致用户手动框默默丢失（2026-06-12
# 真实事故），可写目录又会不可逆毁坏原始照片；stage 软链源还因 resolve 守卫被
# 静默跳过。手动框现走任务级 `OCRConfig.crop_boxes`，OCR 前由 `crop_page_manual`
# 裁到任务输出目录，绝不写用户目录。
