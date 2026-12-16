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

"""PaddleOCR 引擎实现（subprocess 调用独立 conda 环境）

通过 JSON Lines 协议与 scripts/paddle_ocr_worker.py 通信，
实现环境隔离（PaddleOCR 与 DeepSeek-OCR-2 的依赖不兼容）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    TypeAdapter,
    ValidationError,
)

from docrestore.models import LayoutRegion, PageOCR, Region, TextLine
from docrestore.ocr.base import (
    OCRLifecycleObserver,
    OCRWorkerRecoveredTimeout,
    OCR_DEBUG_COORDS_FILENAME,
    OCR_RESULT_FILENAME,
    ProgressFn,
    WorkerBackedOCREngine,
    private_ocr_writes_active,
)
from docrestore.ocr.column_filter import ColumnFilter
from docrestore.ocr.crops import valid_crops, worker_crops
from docrestore.ocr.region_color import (
    estimate_white_balance,
    sample_region_color,
)
from docrestore.output.markdown_refs import rendered_images
from docrestore.pipeline.config import OCRConfig
from docrestore.runtime.subprocess_environment import (
    build_production_ocr_subprocess_environment,
)
from docrestore.supervisor.base import ProcessSupervisor
from docrestore.utils.async_lifecycle import finish_before_cancel

logger = logging.getLogger(__name__)

PADDLE_COORDINATE_IMAGE_FILENAME = "coordinate_image.png"
PADDLE_COORDINATES_FILENAME = "coordinates.json"
PADDLE_BASIC_CACHE_FILENAME = "basic_cache.json"
_GEOMETRY_CACHE_SCHEMA_VERSION = 6
_BASIC_CACHE_SCHEMA_VERSION = 1
_GEOMETRY_RUNTIME_VERSION_KEYS = frozenset({
    "paddleocr",
    "paddlex",
    "paddlepaddle",
})
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_SHA256_RE = re.compile(_SHA256_PATTERN)
_STRUCTURE_DETECTOR_PROFILE = {
    "text_det_thresh": 0.4,
    "text_det_box_thresh": 0.3,
    "text_det_unclip_ratio": 1.1,
    "text_det_limit_side_len": 3072,
    "text_det_limit_type": "max",
}


class _CoordinateCacheBase(BaseModel):
    """worker geometry manifest 的公共字段。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[6]
    image_size: tuple[PositiveInt, PositiveInt]
    input_sha256: str = Field(pattern=_SHA256_PATTERN)
    fingerprint: str
    result_sha256: str = Field(pattern=_SHA256_PATTERN)
    crop_sha256: dict[str, str] = Field(default_factory=dict)
    coordinates: list[dict[str, object]]


class _InputCoordinateCachePayload(_CoordinateCacheBase):
    """bbox 直接属于本次 OCR 输入，不额外保存图片。"""

    coordinate_space: Literal["input"]


class _DerivedCoordinateCachePayload(_CoordinateCacheBase):
    """bbox 属于 UVDoc 等派生像素平面，必须保存无损底图。"""

    coordinate_space: Literal["derived"]
    coordinate_image: str
    coordinate_image_sha256: str = Field(pattern=_SHA256_PATTERN)


_CoordinateCachePayload = Annotated[
    _InputCoordinateCachePayload | _DerivedCoordinateCachePayload,
    Field(discriminator="coordinate_space"),
]
_COORDINATE_CACHE_ADAPTER: TypeAdapter[_CoordinateCachePayload] = TypeAdapter(
    _CoordinateCachePayload,
)


class _BasicCachePayload(BaseModel):
    """Paddle basic 正文/行级 bbox 的权威缓存提交标记。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    image_size: tuple[PositiveInt, PositiveInt]
    input_sha256: str = Field(pattern=_SHA256_PATTERN)
    fingerprint: str = Field(pattern=_SHA256_PATTERN)
    result_sha256: str = Field(pattern=_SHA256_PATTERN)
    #: None 明确表示本轮没有行级 sidecar；非 None 时必须绑定普通文件摘要。
    text_lines_sha256: str | None = Field(
        default=None,
        pattern=_SHA256_PATTERN,
    )


@dataclass(frozen=True)
class _LoadedGeometry:
    """已完成正文、输入与底图完整性校验的 geometry cache。"""

    coordinate_space: Literal["input", "derived"]
    image_size: tuple[int, int]
    coordinates: list[dict[str, object]]
    geometry_path: Path
    geometry_sha256: str
    input_sha256: str
    text: str
    crop_sha256: dict[str, str]

    def verify_response(self, text: str, source: object) -> None:
        """初次识别与侧栏二次识别均要求 worker 响应和几何证据对应同一页。"""
        if self.text != text or (source is not None and source != self.input_sha256):
            raise RuntimeError("OCR 响应与几何证据的输入或正文不一致")


class _GeometryCacheMissError(RuntimeError):
    """structure/VL 几何证据无效；调用方应重跑 OCR，不能先读正文。"""


def _parse_image_refs(markdown: str) -> list[Region]:
    """从 markdown 中解析图片引用，构造 Region 列表。

    匹配 ![...](images/N.jpg) 和 <img src="images/..." /> 两种格式。
    """
    return [Region(bbox=(0, 0, 0, 0), label="image", cropped_path=Path(src))
            for src in _iter_image_refs(markdown)]


# image/chart 类版面区域：block_content 为空，按阅读序认领 raw_text 的 <img src>。
# vl / basic 默认集：table 走 HTML（无 <img>），不算图片区域。
_IMAGE_REGION_LABELS = frozenset({"image", "chart"})
# structure 甜点集（issue #1）：关表格识别后 table 也被裁成 <img>，故纳入图片区域；
# figure 与 image 同义纳入。用 pipeline 区分避免污染 vl 的图片引用认领顺序。
_STRUCTURE_IMAGE_REGION_LABELS = frozenset(
    {"image", "chart", "table", "figure"},
)

def _iter_image_refs(markdown: str) -> list[str]:
    """按显示顺序认领实际图片，源码中的示例不占用图片区域。"""
    return [src for _, src in rendered_images(markdown)]


def _coerce_bbox(raw: object) -> tuple[int, int, int, int] | None:
    """把 worker 的 bbox（[x1,y1,x2,y2]）收敛成整型四元组；非法返回 None。"""
    if not isinstance(raw, list) or len(raw) != 4:
        return None
    try:
        coords = [int(v) for v in raw]
    except (TypeError, ValueError):
        return None
    return (coords[0], coords[1], coords[2], coords[3])


def _build_layout_regions(
    coordinates: object,
    raw_text: str,
    image_labels: frozenset[str] = _IMAGE_REGION_LABELS,
) -> list[LayoutRegion]:
    """从 worker 的 coordinates + raw_text 构造版面区域（PPT 定位导出用）。

    - coordinates：[{label, bbox:[x1,y1,x2,y2], text}]，像素坐标、阅读序
      （非 VL 引擎为 None/[]，直接返回空，fail-safe）。
    - 文字类区域（标题/正文/表格等）：content = block 文字（spike 证实干净可用）。
    - image/chart 区域（block 文字为空）：content 留空，按**阅读序**认领 raw_text
      第 k 个 <img src="images/N.jpg"> 写入 image_ref（裁图实际落
      {stem}_OCR/images/，渲染期再解析为绝对路径）。
    - 已过滤图标不认领图片。bbox 非法仍占用本图的引用，避免后续错位；
      图片数不符时不猜测缺位。coordinates 非 list 返回空。
    """
    if not isinstance(coordinates, list):
        return []

    img_refs = _iter_image_refs(raw_text)
    expected = sum(
        isinstance(item, dict) and str(item.get("label")) in image_labels
        and item.get("crop_filtered") is not True
        for item in coordinates
    )
    if expected != len(img_refs):
        logger.warning("图片区域与实际引用数不符，不按序绑定图片")
        img_refs = []
    pending = iter(img_refs)
    regions: list[LayoutRegion] = []
    for item in coordinates:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", "text"))
        content = str(item.get("text", ""))
        image_ref = ""
        if label in image_labels:
            # 图片块内容为空，按阅读序认领下一张未认领的图片引用。
            if item.get("crop_filtered") is not True:
                image_ref = next(pending, "")
            content = ""
        bbox = _coerce_bbox(item.get("bbox"))
        if bbox is None:
            continue
        regions.append(LayoutRegion(
            bbox=bbox,
            label=label,
            content=content,
            image_ref=image_ref,
        ))
    return regions


def _attach_region_colors(
    image_path: Path,
    image_size: tuple[int, int],
    regions: list[LayoutRegion],
    production_runtime: bool = False,
) -> list[LayoutRegion]:
    """给文字类版面区域采样前景 / 背景色（§11）；fail-safe：失败原样返回。

    整页解码一次源图（image_path 即本次 OCR 跑的图，coordinates 同其像素空间）；
    逐区域采样，image/chart 区域跳过（走裁图、不需颜色）。解码失败 / 尺寸与
    image_size 不符（如内容裁剪改了坐标空间）/ 任何异常 → 原样返回（颜色留 None、
    渲染退默认黑字无填充），绝不炸 OCR 主流程。同步函数，async 调用方用 to_thread 包裹。
    """
    if not regions:
        return regions
    try:
        import cv2  # noqa: PLC0415 — 与 worker/Paddle img_reader 保持解码口径

        encoded = np.frombuffer(image_path.read_bytes(), dtype=np.uint8)
        bgr = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        if bgr is None:
            return regions
        arr: NDArray[np.uint8] = np.asarray(
            cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB),
            dtype=np.uint8,
        )
    except (OSError, ValueError, cv2.error):
        return regions
    h, w = arr.shape[:2]
    if (w, h) != image_size:  # 坐标空间与像素不符 → 不采样，保持 fail-safe
        return regions
    # 整页估一次白平衡增益，矫正相机偏色（偏蓝白底→采成蓝、误填蓝背景）。
    white_balance = estimate_white_balance(arr)
    out: list[LayoutRegion] = []
    for region in regions:
        if region.image_ref:  # 图片区域不采色
            out.append(region)
            continue
        sampled = sample_region_color(
            arr,
            region.bbox,
            white_balance,
            opaque_diagnostics=production_runtime,
        )
        if sampled is None:
            out.append(region)
            continue
        fg, bg = sampled
        out.append(replace(region, fg_color=fg, bg_color=bg))
    return out


class PaddleOCREngine(WorkerBackedOCREngine):
    """PaddleOCR 引擎（通过 subprocess 调用独立 conda 环境）"""

    engine_name = "PaddleOCR"
    worker_script_path = "scripts/paddle_ocr_worker.py"

    def __init__(
        self,
        config: OCRConfig,
        supervisor: ProcessSupervisor | None = None,
        *,
        lifecycle_observer: OCRLifecycleObserver | None = None,
    ) -> None:
        super().__init__(
            config,
            supervisor,
            lifecycle_observer=lifecycle_observer,
        )
        self._ocr_count = 0  # 已处理图片计数（重启阈值依据）
        # 配置指纹由主进程生成；最终指纹还要由 worker 混入真实运行时版本。
        # 两者分开保存，worker 重启时始终发送配置指纹，避免重复哈希。
        self._geometry_runtime_fingerprint: str | None = None
        self._column_filter = ColumnFilter(
            min_sidebar_count=config.column_filter_min_sidebar,
            thresholds=config.column_filter_thresholds,
            production_runtime=config.production_runtime,
        ) if config.enable_column_filter else None

    # ── 基类钩子实现 ──────────────────────────────────────

    def _get_python_path(self) -> str:
        return self._config.paddle_python

    def _get_timeout(self) -> int:
        return self._config.paddle_ocr_timeout

    def _resolve_worker_script(self) -> str:
        return (
            self._config.paddle_worker_script
            or self.worker_script_path
        )

    def _build_subprocess_env(self) -> dict[str, str]:
        # 与 ppocr-server 使用同一块 GPU；CPU profile（含 cpu_structure）隐藏 CUDA。
        if self._config.resolved_ocr_acceleration_profile in {
            "cpu", "cpu_structure",
        }:
            cuda_visible_devices = ""
        else:
            # gpu_id=None 兜底：pipeline 直接调 create_engine 时没走 engine_manager
            from docrestore.ocr.gpu_detect import pick_best_gpu
            cuda_visible_devices = (
                self._config.gpu_id or pick_best_gpu() or "0"
            )
        if self._production_runtime:
            return build_production_ocr_subprocess_environment(
                cuda_visible_devices=cuda_visible_devices,
            )
        env = {**os.environ}
        # 确保开发 worker 的 localhost 请求不经过代理。
        no_proxy = env.get("no_proxy", "")
        for host in ("localhost", "127.0.0.1"):
            if host not in no_proxy:
                no_proxy = f"{host},{no_proxy}" if no_proxy else host
        env["no_proxy"] = no_proxy
        env["NO_PROXY"] = no_proxy
        env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        env["CUDA_VISIBLE_DEVICES"] = cuda_visible_devices
        return env

    def _build_init_cmd(self) -> dict[str, object]:
        init_cmd: dict[str, object] = {
            "cmd": "initialize",
            "pipeline": self._config.paddle_pipeline,
            "paddle_use_doc_unwarping": (
                self._config.paddle_use_doc_unwarping
            ),
        }
        if self._config.production_runtime:
            init_cmd.update(
                {
                    "profile_path": self._config.paddle_profile_path,
                    "profile_id": self._config.paddle_profile_id,
                    "profile_revision": (
                        self._config.paddle_profile_revision
                    ),
                    "profile_manifest_digest": (
                        self._config.paddle_profile_manifest_digest
                    ),
                    "server_model_name": (
                        self._config.paddle_server_model_name
                    ),
                    "server_model_dir": (
                        self._config.paddle_server_model_dir
                    ),
                    "pipeline_version": (
                        self._config.paddle_pipeline_version
                    ),
                    "basic_text_det_model": (
                        self._config.paddle_basic_text_det_model
                    ),
                    "basic_text_det_model_dir": (
                        self._config.paddle_basic_text_det_model_dir
                    ),
                    "basic_text_rec_model": (
                        self._config.paddle_basic_text_rec_model
                    ),
                    "basic_text_rec_model_dir": (
                        self._config.paddle_basic_text_rec_model_dir
                    ),
                    "structure_layout_model_dir": (
                        self._config.paddle_structure_layout_model_dir
                    ),
                    "structure_text_det_model_dir": (
                        self._config.paddle_structure_text_det_model_dir
                    ),
                    "structure_text_rec_model_dir": (
                        self._config.paddle_structure_text_rec_model_dir
                    ),
                    "vl_layout_model": self._config.paddle_vl_layout_model,
                    "vl_layout_model_dir": (
                        self._config.paddle_vl_layout_model_dir
                    ),
                    "doc_unwarping_model": (
                        self._config.paddle_doc_unwarping_model
                    ),
                    "doc_unwarping_model_dir": (
                        self._config.paddle_doc_unwarping_model_dir
                    ),
                },
            )
        # vl 模式透传 pipeline_version（v1.6 等）；server_url 仅 server 模式需要
        if self._config.resolved_ocr_acceleration_profile in {
            "cpu", "cpu_structure",
        }:
            init_cmd["device"] = "cpu"
            init_cmd["cpu_threads"] = self._config.ocr_cpu_threads
        if self._config.paddle_pipeline == "basic":
            init_cmd["basic_text_det_model"] = (
                self._config.paddle_basic_text_det_model
            )
            init_cmd["basic_text_rec_model"] = (
                self._config.paddle_basic_text_rec_model
            )
        if self._config.paddle_pipeline == "structure":
            # structure 甜点模型档位透传给 worker（轻 OCR + 大版面，见 issue #1）
            init_cmd["structure_layout_model"] = (
                self._config.paddle_structure_layout_model
            )
            init_cmd["structure_text_det_model"] = (
                self._config.paddle_structure_text_det_model
            )
            init_cmd["structure_text_rec_model"] = (
                self._config.paddle_structure_text_rec_model
            )
            # detector 参数由主进程单一事实源透传；fingerprint 也哈希同一 dict，
            # 避免 worker 参数改了而缓存版本忘记同步。
            init_cmd.update({
                f"structure_{key}": value
                for key, value in _STRUCTURE_DETECTOR_PROFILE.items()
            })
        if self._config.paddle_pipeline == "vl":
            init_cmd["pipeline_version"] = self._config.paddle_pipeline_version
            if self._config.paddle_server_url:
                init_cmd["server_url"] = self._config.paddle_server_url
                init_cmd["server_model_name"] = (
                    self._config.paddle_server_model_name
                )
        # structure/VL 与 basic 都有权威 cache manifest；最终指纹由 worker
        # 再混入 PaddleOCR/PaddleX/PaddlePaddle 真实运行时版本。
        init_cmd["geometry_cache_fingerprint"] = (
            self._geometry_config_fingerprint()
        )
        return init_cmd

    async def _send_init_command(
        self,
        init_cmd: dict[str, object],
        on_progress: ProgressFn | None,
    ) -> dict[str, object]:
        """初始化并接收 worker 生成的运行时 OCR 缓存指纹。"""
        self._geometry_runtime_fingerprint = None
        resp = await super()._send_init_command(init_cmd, on_progress)
        if not resp.get("ok"):
            return resp

        fingerprint = resp.get("geometry_cache_fingerprint")
        versions = resp.get("runtime_versions")
        valid_versions = (
            isinstance(versions, dict)
            and _GEOMETRY_RUNTIME_VERSION_KEYS.issubset(versions)
            and all(
                isinstance(versions[key], str) and bool(versions[key].strip())
                for key in _GEOMETRY_RUNTIME_VERSION_KEYS
            )
        )
        if (
            not isinstance(fingerprint, str)
            or _SHA256_RE.fullmatch(fingerprint) is None
            or not valid_versions
        ):
            return {
                "ok": False,
                "error": "worker 未返回有效的 OCR 缓存运行时指纹握手",
            }
        self._geometry_runtime_fingerprint = fingerprint
        return resp

    async def initialize(
        self, on_progress: ProgressFn | None = None,
    ) -> None:
        """初始化 worker；任何初始化/几何契约失败都清理半成品并 fail-loud。

        structure 不能自动退为 basic：basic 不产出版面 bbox/插图，若把模型加载、
        PaddleX 运行态漂移或几何握手失败伪装成成功，会重现“字数接近但内容和
        bbox 都错误”的问题。资源不足应明确失败，由用户切换 profile 后重试。
        """
        if (
            self._config.paddle_pipeline == "basic"
            and self._config.paddle_use_doc_unwarping
        ):
            raise RuntimeError("basic pipeline 不支持文档去畸变")

        try:
            await super().initialize(on_progress)
        except RuntimeError:
            # 基类在 initialize 响应失败时会抛错，但不会替子类回收已启动的
            # worker。这里必须先关闭半初始化进程；否则直接使用引擎（未经过
            # EngineManager）时会泄漏子进程/stdio drain task。
            await self.shutdown(force=True)
            raise

    # worker 终止（terminate → grace → kill）已由基类经 ProcessSupervisor 统一
    # 处理，本引擎的 worker 不 fork 子进程，因此沿用基类默认的"不独占进程组"。

    async def _restart_worker(self) -> None:
        """重启 worker 并重置 _ocr_count。"""
        await super()._restart_worker()
        self._ocr_count = 0

    def _uses_geometry_cache(self) -> bool:
        """structure/VL 的 bbox 属于处理图坐标；basic 仍使用原图坐标。"""
        return self._config.paddle_pipeline != "basic"

    async def _sample_layout_colors(
        self,
        image_path: Path,
        image_size: tuple[int, int],
        regions: list[LayoutRegion],
    ) -> list[LayoutRegion]:
        """在线程中采样版面颜色，并保持开发入口既有三参数调用契约。"""
        if self._production_runtime:
            return await asyncio.to_thread(
                _attach_region_colors,
                image_path,
                image_size,
                regions,
                True,
            )
        return await asyncio.to_thread(
            _attach_region_colors,
            image_path,
            image_size,
            regions,
        )

    def _geometry_config_fingerprint(self) -> str:
        """主进程 OCR 缓存配置指纹；worker 再混入运行时版本。"""
        payload: dict[str, object] = {
            "schema": {
                "geometry": _GEOMETRY_CACHE_SCHEMA_VERSION,
                "basic": _BASIC_CACHE_SCHEMA_VERSION,
            },
            "model": self._config.model,
            "pipeline": self._config.paddle_pipeline,
            "pipeline_version": self._config.paddle_pipeline_version,
            "server_model": self._config.paddle_server_model_name,
            "server_model_dir": self._config.paddle_server_model_dir,
            "structure_layout_model": (
                self._config.paddle_structure_layout_model
            ),
            "structure_text_det_model": (
                self._config.paddle_structure_text_det_model
            ),
            "structure_text_rec_model": (
                self._config.paddle_structure_text_rec_model
            ),
            "model_profile": {
                "path": self._config.paddle_profile_path,
                "id": self._config.paddle_profile_id,
                "revision": self._config.paddle_profile_revision,
                "manifest_digest": (
                    self._config.paddle_profile_manifest_digest
                ),
                "basic_text_det_model": (
                    self._config.paddle_basic_text_det_model
                ),
                "basic_text_det_model_dir": (
                    self._config.paddle_basic_text_det_model_dir
                ),
                "basic_text_rec_model": (
                    self._config.paddle_basic_text_rec_model
                ),
                "basic_text_rec_model_dir": (
                    self._config.paddle_basic_text_rec_model_dir
                ),
                "structure_layout_model_dir": (
                    self._config.paddle_structure_layout_model_dir
                ),
                "structure_text_det_model_dir": (
                    self._config.paddle_structure_text_det_model_dir
                ),
                "structure_text_rec_model_dir": (
                    self._config.paddle_structure_text_rec_model_dir
                ),
                "vl_layout_model": self._config.paddle_vl_layout_model,
                "vl_layout_model_dir": (
                    self._config.paddle_vl_layout_model_dir
                ),
                "doc_unwarping_model": (
                    self._config.paddle_doc_unwarping_model
                ),
                "doc_unwarping_model_dir": (
                    self._config.paddle_doc_unwarping_model_dir
                ),
            },
            "structure_detector_profile": _STRUCTURE_DETECTOR_PROFILE,
            "min_image_size": self._config.paddle_min_image_size,
            "doc_preprocessing": {
                "first_pass_use_doc_orientation_classify": False,
                "first_pass_use_doc_unwarping": (
                    self._config.paddle_use_doc_unwarping
                ),
                "cropped_reocr_use_doc_orientation_classify": False,
                "cropped_reocr_use_doc_unwarping": False,
            },
            "column_filter": {
                "enabled": self._config.enable_column_filter,
                "min_sidebar": self._config.column_filter_min_sidebar,
                "thresholds": (
                    self._config.column_filter_thresholds.model_dump(
                        mode="json",
                    )
                ),
            },
            "basic_profile": {
                # worker 构造 PaddleOCR() 的显式模型配置；具体映射
                # 再由三项运行时包版本锁定，不能把遗留 provider ID 当真实模型名。
                "model_profile": "explicit-models",
                "text_detection_model_name": (
                    self._config.paddle_basic_text_det_model
                ),
                "text_recognition_model_name": (
                    self._config.paddle_basic_text_rec_model
                ),
                "use_doc_orientation_classify": False,
                "use_doc_unwarping": False,
                "use_textline_orientation": False,
                "text_det_box_thresh": 0.3,
                "text_det_unclip_ratio": 1.8,
            },
        }
        canonical = json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _geometry_cache_fingerprint(self) -> str:
        """返回 worker 握手后的最终缓存指纹；未初始化时禁止猜测。"""
        if self._geometry_runtime_fingerprint is None:
            raise RuntimeError("OCR 缓存运行时指纹握手尚未完成")
        return self._geometry_runtime_fingerprint

    @staticmethod
    def _resolve_geometry_image(
        raw_path: object,
        ocr_dir: Path,
        expected_size: tuple[int, int] | None = None,
    ) -> Path | None:
        """校验 geometry image 的目录、PNG 格式及实际像素尺寸。"""
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None
        root = ocr_dir.resolve(strict=False)
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        if candidate.is_symlink():
            return None
        try:
            resolved = candidate.resolve(strict=False)
        except (OSError, RuntimeError):
            return None
        if not resolved.is_relative_to(root):
            return None
        if resolved.name != PADDLE_COORDINATE_IMAGE_FILENAME:
            return None
        if not resolved.is_file():
            return None
        if not PaddleOCREngine._is_valid_image(
            resolved,
            expected_size=expected_size,
            expected_format="PNG",
        ):
            return None
        return resolved

    @staticmethod
    def _is_valid_image(
        image_path: Path,
        *,
        expected_size: tuple[int, int] | None,
        expected_format: str | None = None,
    ) -> bool:
        """校验图片可解码，并按需约束格式与像素尺寸。"""
        try:
            from PIL import Image  # noqa: PLC0415

            with Image.open(image_path) as image:
                actual_size = image.size
                if expected_format is not None and image.format != expected_format:
                    return False
                image.verify()
        except (OSError, ValueError):
            return False
        if expected_size is not None and actual_size != expected_size:
            return False
        return True

    @staticmethod
    def _resolve_input_geometry(
        input_path: Path,
        expected_sha256: str,
        expected_size: tuple[int, int] | None = None,
    ) -> Path | None:
        """把 input-space manifest 绑定到调用方提供的本次 OCR 输入。"""
        try:
            resolved = input_path.resolve(strict=True)
            if not resolved.is_file():
                return None
            image_bytes = resolved.read_bytes()
        except (OSError, RuntimeError):
            return None
        if hashlib.sha256(image_bytes).hexdigest() != expected_sha256:
            return None
        if expected_size is None:
            return resolved
        try:
            import cv2  # noqa: PLC0415 — 与 worker identity probe 保持解码口径

            encoded = np.frombuffer(image_bytes, dtype=np.uint8)
            decoded = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
            if decoded is None:
                return None
            actual_size = (int(decoded.shape[1]), int(decoded.shape[0]))
        except (OSError, ValueError, cv2.error):
            return None
        if actual_size != expected_size:
            return None
        return resolved

    @staticmethod
    def _verified_text(path: Path, expected_sha256: str) -> str | None:
        """只解码校验过的同一份字节，保留旧文本读取的换行规则。"""
        try:
            if not path.is_symlink() and path.is_file():
                raw = path.read_bytes()
                if hashlib.sha256(raw).hexdigest() == expected_sha256:
                    return raw.decode().replace("\r\n", "\n").replace("\r", "\n")
        except (OSError, UnicodeError):
            return None
        return None

    @classmethod
    def _basic_lines(cls, path: Path, expected: str | None) -> list[TextLine] | None:
        if expected is None:
            return None if path.exists() or path.is_symlink() else []
        raw = cls._verified_text(path, expected)
        if raw is None:
            return None
        try:
            items = [json.loads(s) for s in raw.splitlines() if s.strip()]
            lines = cls._parse_text_lines(items)
            return lines if len(lines) == len(items) else None
        except (TypeError, ValueError, OverflowError):
            return None

    @classmethod
    def _load_basic_cache_sync(
        cls, ocr_dir: Path, expected_fingerprint: str, expected_input_path: Path,
    ) -> PageOCR | None:
        """行框和正文必须来自同一份已核验的 basic 缓存。"""
        cache_path = ocr_dir / PADDLE_BASIC_CACHE_FILENAME
        if ocr_dir.is_symlink() or cache_path.is_symlink():
            return None
        try:
            payload = _BasicCachePayload.model_validate_json(cache_path.read_bytes())
        except (OSError, ValidationError):
            return None
        if payload.fingerprint != expected_fingerprint:
            return None
        text = cls._verified_text(ocr_dir / OCR_RESULT_FILENAME, payload.result_sha256)
        if text is None:
            return None
        lines = cls._basic_lines(
            ocr_dir / "text_lines.jsonl", payload.text_lines_sha256,
        )
        if lines is None:
            return None
        if cls._resolve_input_geometry(
            expected_input_path, payload.input_sha256, payload.image_size,
        ) is None:
            return None
        return PageOCR(
            image_path=expected_input_path, image_size=payload.image_size,
            raw_text=text, text_lines=lines, output_dir=ocr_dir,
            ocr_input_sha256=payload.input_sha256, crop_sha256={},
        )

    @classmethod
    def _load_derived_geometry(
        cls,
        payload: _DerivedCoordinateCachePayload,
        ocr_dir: Path,
        image_size: tuple[int, int],
        text: str,
    ) -> _LoadedGeometry | None:
        """校验并加载 OCR 目录内的派生 PNG。"""
        geometry_path = cls._resolve_geometry_image(
            payload.coordinate_image,
            ocr_dir,
            image_size,
        )
        if geometry_path is None:
            return None
        try:
            with geometry_path.open("rb") as coordinate_image_file:
                actual_sha256 = hashlib.file_digest(
                    coordinate_image_file,
                    "sha256",
                ).hexdigest()
        except OSError:
            return None
        if payload.coordinate_image_sha256 != actual_sha256:
            return None
        return _LoadedGeometry(
            coordinate_space="derived",
            image_size=image_size,
            coordinates=payload.coordinates,
            geometry_path=geometry_path,
            geometry_sha256=actual_sha256,
            input_sha256=payload.input_sha256,
            text=text, crop_sha256=payload.crop_sha256,
        )

    @classmethod
    def _load_coordinate_cache_sync(
        cls,
        ocr_dir: Path,
        expected_fingerprint: str,
        expected_input_path: Path,
    ) -> _LoadedGeometry | None:
        """读取并校验 structure/VL 几何缓存；损坏或越界一律判 cache miss。"""
        cache_path = ocr_dir / PADDLE_COORDINATES_FILENAME
        if ocr_dir.is_symlink() or cache_path.is_symlink():
            return None
        try:
            payload = _COORDINATE_CACHE_ADAPTER.validate_json(
                cache_path.read_text(encoding="utf-8"),
            )
        except (OSError, UnicodeError, ValidationError):
            return None
        if payload.fingerprint != expected_fingerprint:
            return None
        text = cls._verified_text(ocr_dir / OCR_RESULT_FILENAME, payload.result_sha256)
        if text is None or not valid_crops(ocr_dir, text, payload.crop_sha256):
            return None
        image_size = (int(payload.image_size[0]), int(payload.image_size[1]))
        input_geometry_path = cls._resolve_input_geometry(
            expected_input_path,
            payload.input_sha256,
            image_size if payload.coordinate_space == "input" else None,
        )
        if input_geometry_path is None:
            return None
        if payload.coordinate_space == "input":
            return _LoadedGeometry(
                coordinate_space="input",
                image_size=image_size,
                coordinates=payload.coordinates,
                geometry_path=input_geometry_path,
                geometry_sha256=payload.input_sha256,
                input_sha256=payload.input_sha256,
                text=text, crop_sha256=payload.crop_sha256,
            )

        return cls._load_derived_geometry(payload, ocr_dir, image_size, text)

    async def _load_existing_ocr(
        self,
        image_path: Path,
        ocr_dir: Path,
        *,
        geometry_input_path: Path | None = None,
    ) -> PageOCR:
        """恢复正文及权威 Paddle cache；验证通过前不读取正文。"""
        if not self._uses_geometry_cache():
            cached_basic = await asyncio.to_thread(
                self._load_basic_cache_sync,
                ocr_dir,
                self._geometry_cache_fingerprint(),
                geometry_input_path or image_path,
            )
            if cached_basic is None:
                raise _GeometryCacheMissError("OCR basic 缓存不可信")
            cached_basic.image_path = image_path
            return cached_basic
        cached_geometry = await asyncio.to_thread(
            self._load_coordinate_cache_sync,
            ocr_dir,
            self._geometry_cache_fingerprint(),
            geometry_input_path or image_path,
        )
        if cached_geometry is None:
            raise _GeometryCacheMissError("OCR 几何缓存不可信")
        page = PageOCR(
            image_path=image_path, image_size=cached_geometry.image_size,
            raw_text=cached_geometry.text, output_dir=ocr_dir,
            ocr_input_sha256=cached_geometry.input_sha256,
            crop_sha256=cached_geometry.crop_sha256,
        )
        image_labels = (
            _STRUCTURE_IMAGE_REGION_LABELS
            if self._config.paddle_pipeline == "structure"
            else _IMAGE_REGION_LABELS
        )
        page.coordinate_space = cached_geometry.coordinate_space
        page.geometry_image_path = cached_geometry.geometry_path
        page.geometry_sha256 = cached_geometry.geometry_sha256
        page.regions = _parse_image_refs(page.raw_text)
        for region in page.regions:
            if region.cropped_path is not None:
                region.cropped_path = ocr_dir / region.cropped_path
        page.layout_regions = _build_layout_regions(
            cached_geometry.coordinates, page.raw_text, image_labels,
        )
        page.layout_regions = await self._sample_layout_colors(
            cached_geometry.geometry_path,
            cached_geometry.image_size,
            page.layout_regions,
        )
        return page

    async def _load_reusable_cache(  # noqa: C901 — 三种 pipeline 严格缓存门禁
        self,
        image_path: Path,
        ocr_dir: Path,
        *,
        geometry_input_path: Path | None = None,
    ) -> PageOCR | None:
        """只复用正文非空且几何契约完整的缓存。"""
        result_mmd = ocr_dir / OCR_RESULT_FILENAME
        if result_mmd.is_symlink() or not result_mmd.is_file():
            return None
        text_lines_path = ocr_dir / "text_lines.jsonl"
        if text_lines_path.is_symlink():
            logger.warning(
                "OCR 行级缓存是符号链接，不读取并重新识别: %s",
                self._log_value(image_path.name),
            )
            return None
        coordinates_path = ocr_dir / PADDLE_COORDINATES_FILENAME
        basic_cache_path = ocr_dir / PADDLE_BASIC_CACHE_FILENAME
        if self._uses_geometry_cache() and (
            coordinates_path.is_symlink() or not coordinates_path.is_file()
        ):
            logger.info(
                "OCR 几何缓存不完整，将重新识别: %s",
                self._log_value(image_path.name),
            )
            return None
        if not self._uses_geometry_cache() and (
            (ocr_dir / PADDLE_COORDINATES_FILENAME).exists()
            or (ocr_dir / PADDLE_COORDINATE_IMAGE_FILENAME).exists()
        ):
            logger.info(
                "basic 发现上一个 structure/VL 几何缓存，"
                "将重新识别: %s",
                self._log_value(image_path.name),
            )
            return None
        if self._config.paddle_pipeline == "basic" and (
            basic_cache_path.is_symlink() or not basic_cache_path.is_file()
        ):
            logger.info(
                "OCR basic 缓存清单不完整，将重新识别: %s",
                self._log_value(image_path.name),
            )
            return None
        if self._uses_geometry_cache() and (
            basic_cache_path.exists() or basic_cache_path.is_symlink()
        ):
            logger.info(
                "structure/VL 发现上一个 basic 缓存清单，将重新识别: %s",
                self._log_value(image_path.name),
            )
            return None
        try:
            if geometry_input_path is None:
                cached = await self._load_existing_ocr(image_path, ocr_dir)
            else:
                cached = await self._load_existing_ocr(
                    image_path,
                    ocr_dir,
                    geometry_input_path=geometry_input_path,
                )
        except _GeometryCacheMissError:
            logger.warning(
                "已有 OCR 权威缓存损坏，不读取正文、重新 OCR: %s",
                self._log_value(image_path.name),
            )
            return None
        if not cached.raw_text.strip():
            logger.warning(
                "已有 OCR 结果为空，不复用空缓存、重新 OCR: %s",
                self._log_value(image_path.name),
            )
            return None
        if self._uses_geometry_cache() and (
            cached.coordinate_space is None
            or cached.geometry_image_path is None
            or cached.geometry_sha256 is None
        ):
            logger.warning(
                "已有 OCR 几何缓存损坏，不复用错位 bbox、重新 OCR: %s",
                self._log_value(image_path.name),
            )
            return None
        return cached

    def _cached_sidebar_crop_box(
        self,
        cached: PageOCR,
        image_name: str,
    ) -> tuple[int, int, int, int] | None:
        """用当前首遍缓存重放侧栏决策，返回需要重跑的裁剪框。"""
        if (
            self._column_filter is None
            or cached.geometry_image_path is None
            or not cached.layout_regions
        ):
            return None
        coordinates: list[dict[str, object]] = [
            {
                "label": region.label,
                "bbox": list(region.bbox),
                "text": region.content,
            }
            for region in cached.layout_regions
        ]
        normalized = self._normalize_coordinates(
            coordinates,
            cached.image_size,
        )
        if not normalized:
            return None
        has_sidebar, crop_box_norm = self._detect_sidebar(
            normalized,
            image_name,
        )
        if not has_sidebar:
            return None
        return crop_box_norm

    def _sidebar_pixels(
        self, source: Path, geometry_sha256: str | None,
        image_size: tuple[int, int], box: tuple[int, int, int, int],
    ) -> NDArray[np.uint8]:
        """校验与解码使用同一份底图字节，首识和缓存使用相同的像素框。"""
        import cv2  # noqa: PLC0415

        if source.is_symlink() or not source.is_file():
            raise RuntimeError("侧栏裁剪底图不可用")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != geometry_sha256:
            raise RuntimeError("侧栏裁剪底图在识别后发生变化")
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        width, height = image_size
        if image is None or image.shape[:2] != (height, width):
            raise RuntimeError("侧栏裁剪底图无法核对")
        coord_range = self._config.column_filter_thresholds.coord_range
        x1, x2 = (int(x * width / coord_range) for x in box[::2])
        y1, y2 = (int(y * height / coord_range) for y in box[1::2])
        cropped = np.asarray(image[y1:y2, x1:x2], dtype=np.uint8)
        if not cropped.size:
            raise ValueError("侧栏裁剪框为空")
        return cropped

    def _matching_crop_sha256(
        self, source: Path, crop: Path, image_size: tuple[int, int],
        box: tuple[int, int, int, int], geometry_sha256: str | None,
    ) -> str | None:
        """仅对已证实来自首遍底图和当前裁框的 PNG 返回输入摘要。"""
        import cv2  # noqa: PLC0415

        try:
            if crop.is_symlink() or not crop.is_file():
                return None
            expected = self._sidebar_pixels(source, geometry_sha256, image_size, box)
            data = crop.read_bytes()
            existing = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        except (OSError, cv2.error):
            return None
        if existing is None or not np.array_equal(expected, existing):
            return None
        return hashlib.sha256(data).hexdigest()

    async def _reuse_base_cache_or_recrop(
        self,
        cached: PageOCR,
        image_path: Path,
        output_dir: Path,
    ) -> PageOCR:
        """复用首遍缓存前重算侧栏决策；需要裁剪时补跑第二遍 OCR。

        首遍 structure/VL 会先落 base cache，再判断是否需要侧栏裁剪。若第二遍
        OCR 失败或进程被杀，resume 不能把这个 base cache 当最终结果直接返回；
        必须用缓存 bbox 重放同一决策，直到 cropped cache 真正完整。
        """
        crop_box_norm = self._cached_sidebar_crop_box(
            cached,
            image_path.name,
        )
        if crop_box_norm is None or cached.geometry_image_path is None:
            return cached
        restart_interval = self._config.paddle_restart_interval
        if restart_interval > 0 and self._ocr_count >= restart_interval:
            await self._restart_worker()
        cropped = await self._crop_and_reocr(
            image_path,
            cached.geometry_image_path,
            output_dir,
            cached.image_size,
            crop_box_norm,
            base_sha256=cached.geometry_sha256,
        )
        cropped.ocr_input_sha256 = cached.ocr_input_sha256
        return cropped

    # ── OCR 主流程 ────────────────────────────────────────

    async def ocr(  # noqa: C901
        self, image_path: Path, output_dir: Path
    ) -> PageOCR:
        """单张 OCR，结果写入 output_dir/{stem}_OCR/"""
        await self._resync_if_needed()

        # 增量 OCR：裁剪缓存必须先由首遍缓存证明仍绑定当前原图，不能只校验
        # 留在 output_dir 的旧 cropped.png，否则替换原图后会直接复用旧正文/bbox。
        cropped_input_path = output_dir / f"{image_path.stem}_cropped.png"
        cropped_ocr_dir = output_dir / f"{image_path.stem}_cropped_OCR"
        cropped_mmd = cropped_ocr_dir / OCR_RESULT_FILENAME
        ocr_dir = output_dir / f"{image_path.stem}_OCR"
        result_mmd = ocr_dir / OCR_RESULT_FILENAME
        # structure/VL 的正文、坐标和 UVDoc 输出图是不可拆分的缓存单元；basic
        # 仍只需正文（及可选 text_lines）。旧缓存缺几何时必须重跑，不能复用后
        # 把 UVDoc bbox 叠到原 crop。
        base_cached: PageOCR | None = None
        base_cache_checked = False
        if cropped_mmd.exists():
            base_cache_checked = True
            if result_mmd.exists():
                base_cached = await self._load_reusable_cache(
                    image_path,
                    ocr_dir,
                )
            if base_cached is not None:
                crop_box_norm = self._cached_sidebar_crop_box(
                    base_cached,
                    image_path.name,
                )
                checked = None
                if crop_box_norm is not None and base_cached.geometry_image_path:
                    checked = await asyncio.to_thread(
                        self._matching_crop_sha256,
                        base_cached.geometry_image_path,
                        cropped_input_path,
                        base_cached.image_size,
                        crop_box_norm,
                        base_cached.geometry_sha256,
                    )
                if checked is not None:
                    cropped_cached = await self._load_reusable_cache(
                        image_path,
                        cropped_ocr_dir,
                        geometry_input_path=cropped_input_path,
                    )
                    if (cropped_cached is not None
                            and cropped_cached.ocr_input_sha256 == checked):
                        cropped_cached.ocr_input_sha256 = base_cached.ocr_input_sha256
                        logger.info(
                            "跳过已有OCR结果(cropped): %s",
                            self._log_value(image_path.name),
                        )
                        return cropped_cached
                elif crop_box_norm is not None:
                    logger.info(
                        "裁剪输入与当前首遍决策不一致，将重新生成并识别: %s",
                        self._log_value(image_path.name),
                    )
            else:
                logger.info(
                    "裁剪 OCR 缓存缺少绑定当前原图的首遍缓存，将重新识别: %s",
                    self._log_value(image_path.name),
                )
        if result_mmd.exists():
            cached = (
                base_cached
                if base_cache_checked
                else await self._load_reusable_cache(image_path, ocr_dir)
            )
            if cached is not None:
                final = await self._reuse_base_cache_or_recrop(
                    cached,
                    image_path,
                    output_dir,
                )
                if final is cached:
                    logger.info(
                        "跳过已有OCR结果: %s",
                        self._log_value(image_path.name),
                    )
                else:
                    logger.info(
                        "首遍缓存仍需侧栏裁剪，已补跑第二遍 OCR: %s",
                        self._log_value(image_path.name),
                    )
                return final

        # 定期重启 worker（防止显存累积）
        restart_interval = self._config.paddle_restart_interval
        if restart_interval > 0 and self._ocr_count >= restart_interval:
            await self._restart_worker()

        # 执行 OCR，超时时重启并重试一次
        try:
            resp = await self._send_ocr_cmd(
                image_path,
                output_dir,
                use_doc_unwarping=self._config.paddle_use_doc_unwarping,
            )
        except RuntimeError as e:
            private = private_ocr_writes_active()
            if ("响应超时" in str(e)
                    and (not private or isinstance(e, OCRWorkerRecoveredTimeout))):
                logger.warning(
                    "OCR 超时，重启 worker 并重试: %s",
                    self._log_value(image_path.name),
                )
                if not private:
                    await self._restart_worker()
                resp = await self._send_ocr_cmd(
                    image_path,
                    output_dir,
                    use_doc_unwarping=(
                        self._config.paddle_use_doc_unwarping
                    ),
                )
            else:
                raise

        if not resp.get("ok"):
            error = resp.get("error", "未知错误")
            msg = self._worker_failure(
                "OCR_WORKER_REQUEST_FAILED",
                error,
                development_prefix="PaddleOCR 处理失败",
            )
            raise RuntimeError(msg)

        self._ocr_count += 1

        raw_text = str(resp.get("raw_text", ""))
        source = resp.get("input_sha256")
        input_sha256 = source if isinstance(source, str) else None
        crops = worker_crops(resp.get("crop_sha256"))
        if not raw_text.strip():
            # 整页 OCR 空结果（模糊/过暗）不静默：留痕告警。此页缓存虽落空 result.mmd，
            # 但缓存命中处已改为不复用空结果（重新 OCR），不会永久固化空页（#25）。
            logger.warning(
                "OCR 结果为空（整页无文本，可能模糊/过暗）: %s",
                self._log_value(image_path.name),
            )
        image_size = self._parse_image_size(resp.get("image_size", [0, 0]))
        text_lines = self._parse_text_lines(resp.get("text_lines", []))
        coordinate_space: Literal["input", "derived"] | None = None
        geometry_image_path: Path | None = None
        geometry_sha256: str | None = None
        coordinates_raw: object = resp.get("coordinates", [])
        if self._uses_geometry_cache():
            loaded_geometry = await asyncio.to_thread(
                self._load_coordinate_cache_sync,
                ocr_dir,
                self._geometry_cache_fingerprint(),
                image_path,
            )
            if loaded_geometry is None:
                if isinstance(coordinates_raw, list) and coordinates_raw:
                    logger.warning(
                        "worker 返回了 bbox 但 geometry manifest 不可信，"
                        "已丢弃 layout: %s",
                        self._log_value(image_path.name),
                    )
                coordinates_raw = []
            else:
                loaded_geometry.verify_response(raw_text, source)
                input_sha256 = loaded_geometry.input_sha256
                crops = loaded_geometry.crop_sha256
                image_size = loaded_geometry.image_size
                coordinates_raw = loaded_geometry.coordinates
                coordinate_space = loaded_geometry.coordinate_space
                geometry_image_path = loaded_geometry.geometry_path
                geometry_sha256 = loaded_geometry.geometry_sha256

        # 处理坐标并检测侧栏
        has_sidebar = False
        crop_box_norm = None
        if isinstance(coordinates_raw, list) and self._column_filter:
            normalized = self._normalize_coordinates(
                coordinates_raw, image_size
            )
            if normalized:
                # 保存归一化坐标到 debug 文件，方便排查侧栏检测
                self._dump_coordinates(
                    ocr_dir, image_path.name, normalized,
                )
                has_sidebar, crop_box_norm = self._detect_sidebar(
                    normalized, image_path.name,
                )

        # 如果检测到侧栏，裁剪重跑
        if has_sidebar and crop_box_norm:
            cropped = await self._crop_and_reocr(
                image_path,
                geometry_image_path or image_path,
                output_dir,
                image_size,
                crop_box_norm,
                base_sha256=geometry_sha256 or input_sha256,
            )
            cropped.ocr_input_sha256 = input_sha256
            return cropped

        # 从 markdown 解析图片引用
        regions = _parse_image_refs(raw_text)
        # 补全 cropped_path 为绝对路径
        for region in regions:
            if region.cropped_path is not None:
                region.cropped_path = ocr_dir / region.cropped_path

        # 版面区域与侧栏检测解耦：不受 column_filter 门控，非 VL 引擎自然为空。
        # 图片区域标签集按 pipeline 区分：structure 甜点下 table 也裁成 <img>，
        # 需纳入图片区域；vl 的 table 走 HTML，沿用默认集避免认领错位（issue #1）。
        image_labels = (
            _STRUCTURE_IMAGE_REGION_LABELS
            if self._config.paddle_pipeline == "structure"
            else _IMAGE_REGION_LABELS
        )
        layout_regions = _build_layout_regions(
            coordinates_raw, raw_text, image_labels,
        )
        # 文字区域捕获期采样前景 / 背景色（§11），纯 CPU numpy 走 to_thread。
        layout_regions = await self._sample_layout_colors(
            geometry_image_path or image_path,
            image_size,
            layout_regions,
        )

        return PageOCR(
            image_path=image_path,
            image_size=image_size,
            raw_text=raw_text,
            regions=regions,
            output_dir=ocr_dir,
            has_eos=True,
            text_lines=text_lines,
            ocr_input_sha256=input_sha256,
            crop_sha256=crops,
            layout_regions=layout_regions,
            coordinate_space=coordinate_space,
            geometry_image_path=geometry_image_path,
            geometry_sha256=geometry_sha256,
        )

    async def _send_ocr_cmd(
        self,
        image_path: Path,
        output_dir: Path,
        *,
        use_doc_unwarping: bool | None = None,
    ) -> dict[str, object]:
        """发送 ocr 命令。"""
        command: dict[str, object] = {
            "cmd": "ocr",
            "image_path": str(image_path),
            "output_dir": str(output_dir),
            "min_image_size": self._config.paddle_min_image_size,
        }
        if use_doc_unwarping is not None:
            command["use_doc_unwarping"] = use_doc_unwarping
        return await self._send_command(command)

    @staticmethod
    def _parse_image_size(
        raw: object,
    ) -> tuple[int, int]:
        """解析 worker 返回的 image_size。"""
        if not isinstance(raw, list) or len(raw) < 2:
            return (0, 0)
        return (int(raw[0]), int(raw[1]))

    @staticmethod
    def _parse_text_lines(raw: object) -> list[TextLine]:
        """basic pipeline 返回的行级 [{bbox, text, score}] 反序列化为 TextLine。

        vl pipeline 返回 None/[]，输出仍是空 list。
        """
        if not isinstance(raw, list) or not raw:
            return []
        out: list[TextLine] = []
        skipped = 0
        for item in raw:
            if not isinstance(item, dict):
                skipped += 1
                continue
            bbox = item.get("bbox")
            if not isinstance(bbox, list) or len(bbox) < 4:
                skipped += 1
                continue
            try:
                x1, y1, x2, y2 = (int(v) for v in bbox[:4])
            except (TypeError, ValueError):
                skipped += 1
                continue
            out.append(TextLine(
                bbox=(x1, y1, x2, y2),
                text=str(item.get("text", "")),
                score=float(item.get("score", 0.0) or 0.0),
            ))
        if skipped:
            # 缺页有硬校验抛错，缺行原本静默：记 debug 让 worker 输出退化可见。
            logger.debug(
                "basic pipeline text_lines 跳过 %d 个非法行（代码模式行映射"
                "可能缺行）", skipped,
            )
        return out

    # ── 侧栏检测与裁剪重跑 ──────────────────────────────

    def _dump_coordinates(
        self,
        ocr_dir: Path,
        image_name: str,
        normalized: list[dict[str, object]],
    ) -> None:
        """将归一化坐标写入 OCR 目录的 debug coords 文件，方便排查。"""
        try:
            ocr_dir.mkdir(parents=True, exist_ok=True)
            dump_path = ocr_dir / OCR_DEBUG_COORDS_FILENAME
            with open(dump_path, "w", encoding="utf-8") as f:
                for c in normalized:
                    f.write(json.dumps(c, ensure_ascii=False) + "\n")
            logger.debug(
                "坐标已保存: %s (%d 个)",
                self._log_value(dump_path),
                len(normalized),
            )
        except OSError:
            logger.debug("保存坐标失败: %s", self._log_value(image_name))

    def _normalize_coordinates(
        self,
        coordinates: list[dict[str, object]],
        image_size: tuple[int, int],
    ) -> list[dict[str, object]]:
        """将像素坐标归一化到 [0, coord_range]。"""
        if not coordinates or image_size[0] == 0 or image_size[1] == 0:
            return []

        width, height = image_size
        coord_range = self._config.column_filter_thresholds.coord_range
        normalized: list[dict[str, object]] = []

        for coord in coordinates:
            bbox = coord.get("bbox")
            if not isinstance(bbox, list) or len(bbox) != 4:
                continue

            x1, y1, x2, y2 = bbox
            normalized.append({
                "label": coord.get("label", "text"),
                "x1": int(x1 * coord_range / width),
                "y1": int(y1 * coord_range / height),
                "x2": int(x2 * coord_range / width),
                "y2": int(y2 * coord_range / height),
                "text": coord.get("text", ""),
            })

        return normalized

    def _detect_sidebar(
        self,
        normalized_coords: list[dict[str, object]],
        image_name: str,
    ) -> tuple[bool, tuple[int, int, int, int] | None]:
        """检测侧栏并返回裁剪框。

        Returns:
            (has_sidebar, crop_box)
            crop_box: (x1, y1, x2, y2) 归一化坐标，None 表示无需裁剪
        """
        if not self._column_filter:
            return (False, None)

        # 转换为 GroundingRegion 格式
        from docrestore.ocr.column_filter import GroundingRegion

        regions: list[GroundingRegion] = []
        for c in normalized_coords:
            x1_raw, y1_raw = c.get("x1", 0), c.get("y1", 0)
            x2_raw, y2_raw = c.get("x2", 0), c.get("y2", 0)
            if not (
                isinstance(x1_raw, int) and isinstance(y1_raw, int)
                and isinstance(x2_raw, int) and isinstance(y2_raw, int)
            ):
                continue
            x1, y1, x2, y2 = x1_raw, y1_raw, x2_raw, y2_raw

            regions.append(
                GroundingRegion(
                    label=str(c.get("label", "text")),
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    text=str(c.get("text", "")),
                    raw_block="",
                )
            )

        # debug: 输出归一化坐标，方便排查侧栏检测
        logger.debug(
            "%s: %d 个区域的归一化坐标:",
            self._log_value(image_name), len(regions),
        )
        for r in regions:
            if self._production_runtime:
                logger.debug(
                    "  region x1=%d y1=%d x2=%d y2=%d w=%d | %s",
                    r.x1, r.y1, r.x2, r.y2,
                    r.x2 - r.x1, self._log_value(r.text),
                )
            else:
                logger.debug(
                    "  [%s] x1=%d y1=%d x2=%d y2=%d w=%d | %.20s",
                    r.label, r.x1, r.y1, r.x2, r.y2,
                    r.x2 - r.x1, r.text,
                )

        boundaries = self._column_filter.detect_boundaries(regions)
        coord_range = self._config.column_filter_thresholds.coord_range
        if boundaries.has_sidebar:
            # 主内容区域：左边界到右边界之间
            # left_boundary=0 → 无左侧栏；right_boundary=coord_range → 无右侧栏
            main_left = boundaries.left_boundary
            main_right = boundaries.right_boundary

            # 只有主内容区域小于全图时才裁剪
            if main_left > 0 or main_right < coord_range:
                logger.warning(
                    "%s: 检测到侧栏 (左边界=%d, 右边界=%d)，将裁剪重跑",
                    self._log_value(image_name), main_left, main_right,
                )
                crop_box = (main_left, 0, main_right, coord_range)
                return (True, crop_box)

        return (False, None)

    async def _crop_and_reocr(
        self,
        image_path: Path,
        geometry_source_path: Path,
        output_dir: Path,
        image_size: tuple[int, int],
        crop_box_norm: tuple[int, int, int, int],
        *,
        base_sha256: str | None,
    ) -> PageOCR:
        """在 bbox 真相图上裁剪并重跑，禁止把 UVDoc 坐标用于原 crop。"""
        cropped_path = output_dir / f"{image_path.stem}_cropped.png"

        def _crop_to_file() -> str:
            import cv2  # noqa: PLC0415

            pixels = self._sidebar_pixels(
                geometry_source_path, base_sha256, image_size, crop_box_norm,
            )
            ok, encoded = cv2.imencode(".png", pixels)
            if not ok:
                raise OSError("侧栏裁剪图编码失败")
            data = encoded.tobytes()
            fd, temporary = tempfile.mkstemp(dir=output_dir, prefix=".sidebar-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                os.replace(temporary, cropped_path)
            finally:
                Path(temporary).unlink(missing_ok=True)
            return hashlib.sha256(data).hexdigest()

        expected_crop = await finish_before_cancel(asyncio.to_thread(_crop_to_file))

        logger.info(
            "裁剪图片: %s → %s",
            self._log_value(image_path.name),
            self._log_value(cropped_path.name),
        )

        resp = await self._send_ocr_cmd(
            cropped_path,
            output_dir,
            use_doc_unwarping=False,
        )

        if not resp.get("ok"):
            error = resp.get("error", "未知错误")
            msg = self._worker_failure(
                "OCR_WORKER_RECROP_FAILED",
                error,
                development_prefix="PaddleOCR 裁剪重跑失败",
            )
            raise RuntimeError(msg)

        self._ocr_count += 1
        if resp.get("input_sha256") != expected_crop:
            raise RuntimeError("侧栏二次识别输入与本轮裁剪不一致")

        raw_text = str(resp.get("raw_text", ""))
        crops = worker_crops(resp.get("crop_sha256"))
        # 使用裁剪后的图片名称构造 OCR 目录
        ocr_dir = output_dir / f"{cropped_path.stem}_OCR"
        cropped_image_size = self._parse_image_size(
            resp.get("image_size", [0, 0]),
        )
        coordinate_space: Literal["input", "derived"] | None = None
        geometry_image_path: Path | None = None
        geometry_sha256: str | None = None
        coordinates_raw: object = resp.get("coordinates", [])
        if self._uses_geometry_cache():
            loaded_geometry = await asyncio.to_thread(
                self._load_coordinate_cache_sync,
                ocr_dir,
                self._geometry_cache_fingerprint(),
                cropped_path,
            )
            if loaded_geometry is None:
                coordinates_raw = []
            else:
                loaded_geometry.verify_response(raw_text, resp.get("input_sha256"))
                crops = loaded_geometry.crop_sha256
                cropped_image_size = loaded_geometry.image_size
                coordinates_raw = loaded_geometry.coordinates
                coordinate_space = loaded_geometry.coordinate_space
                geometry_image_path = loaded_geometry.geometry_path
                geometry_sha256 = loaded_geometry.geometry_sha256

        regions = _parse_image_refs(raw_text)
        for region in regions:
            if region.cropped_path is not None:
                region.cropped_path = ocr_dir / region.cropped_path

        image_labels = (
            _STRUCTURE_IMAGE_REGION_LABELS
            if self._config.paddle_pipeline == "structure"
            else _IMAGE_REGION_LABELS
        )
        layout_regions = _build_layout_regions(
            coordinates_raw, raw_text, image_labels,
        )
        layout_regions = await self._sample_layout_colors(
            geometry_image_path or cropped_path,
            cropped_image_size,
            layout_regions,
        )

        return PageOCR(
            image_path=image_path,
            image_size=cropped_image_size,
            raw_text=raw_text,
            regions=regions,
            output_dir=ocr_dir,
            has_eos=True,
            text_lines=self._parse_text_lines(resp.get("text_lines", [])),
            crop_sha256=crops,
            layout_regions=layout_regions,
            coordinate_space=coordinate_space,
            geometry_image_path=geometry_image_path,
            geometry_sha256=geometry_sha256,
        )
