#!/usr/bin/env python3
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

"""PaddleOCR worker — 在 PaddleOCR conda 环境中运行

通信协议（JSON Lines over stdin/stdout）：
  请求: {"cmd": "initialize"}
      | {"cmd": "ocr", "image_path": "...", "output_dir": "..."}
      | {"cmd": "shutdown"}
  响应: {"ok": true, ...}
      | {"ok": false, "error": "..."}

注意：所有日志输出到 stderr，stdout 专用于 JSON 协议通信。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

# 禁用 PaddleOCR 的模型源连接检查，加速启动
os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"


def _resolve_cpu_threads(requested_threads: int) -> int:
    """解析 worker CPU 线程数；主进程未传时兜底按逻辑核数自动。"""
    if requested_threads > 0:
        return requested_threads
    detected = os.cpu_count()
    if detected is None or detected < 1:
        return 4
    return min(detected, 16)


def _send(data: dict[str, object], *, seq: object = None) -> None:
    """向 stdout 写一行 JSON；seq 非空时注入 `seq` 字段以便主进程对齐响应。"""
    if seq is not None and "seq" not in data:
        data = {**data, "seq": seq}
    sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _recv() -> dict[str, object] | None:
    """从 stdin 读一行 JSON，EOF 时返回 None。"""
    line = sys.stdin.readline()
    if not line:
        return None
    return json.loads(line)  # type: ignore[no-any-return]


class Worker:
    """PaddleOCR worker 主类。"""

    def __init__(self) -> None:
        # pipeline 类型在外部 conda 环境中定义，主项目 mypy 无法解析
        from typing import Any

        self._pipeline: Any = None
        self._device = ""
        self._pipeline_kind = "vl"
        self._geometry_cache_fingerprint = ""

    def handle_initialize(
        self,
        server_url: str = "",
        server_model_name: str = "",
        pipeline: str = "vl",
        pipeline_version: str = "v1.6",
        device: str = "",
        cpu_threads: int = 0,
        structure_layout_model: str = "PP-DocLayout_plus-L",
        structure_text_det_model: str = "PP-OCRv6_medium_det",
        structure_text_rec_model: str = "PP-OCRv6_medium_rec",
        structure_text_det_thresh: float = 0.4,
        structure_text_det_box_thresh: float = 0.3,
        structure_text_det_unclip_ratio: float = 1.1,
        structure_text_det_limit_side_len: int = 3072,
        structure_text_det_limit_type: str = "max",
        geometry_cache_fingerprint: str = "",
    ) -> dict[str, object]:
        """初始化 PaddleOCR pipeline。

        Args:
            server_url: vllm-server URL（vl pipeline 启用 server 模式）
            server_model_name: server 端模型名称（vl 用）
            pipeline: ``vl``（PaddleOCR-VL，文档默认）或 ``basic``
                （PP-OCRv5 行级 bbox，IDE 代码场景）
            pipeline_version: PaddleOCR-VL 版本（``v1`` / ``v1.5`` / ``v1.6``，
                仅 vl pipeline 生效）；VL-1.5 已废弃，默认 ``v1.6``
            device: PaddleOCR 设备选择；CPU profile 传入 ``cpu``，避免 Paddle
                自动探测并占用 GPU。
            cpu_threads: CPU profile 下 PaddleOCR 使用的线程数；0 时 worker 兜底
                按逻辑核数自动。
        """
        try:
            self._pipeline_kind = pipeline
            self._device = device
            self._geometry_cache_fingerprint = geometry_cache_fingerprint
            if device == "cpu":
                os.environ["CUDA_VISIBLE_DEVICES"] = ""
                # CPU profile 目标是稳定可跑，禁用 oneDNN/MKLDNN。部分
                # Paddle 版本在 oneDNN executor 中会触发 PIR attribute 转换错误。
                os.environ["FLAGS_use_mkldnn"] = "0"
                os.environ["FLAGS_enable_mkldnn"] = "0"
                thread_count = _resolve_cpu_threads(cpu_threads)
                os.environ["FLAGS_use_onednn"] = "0"
                os.environ["OMP_NUM_THREADS"] = str(thread_count)
                os.environ["MKL_NUM_THREADS"] = str(thread_count)
            if pipeline == "structure":
                if not 0 <= structure_text_det_thresh <= 1:
                    raise ValueError("structure text_det_thresh 必须在 [0,1]")
                if not 0 <= structure_text_det_box_thresh <= 1:
                    raise ValueError("structure text_det_box_thresh 必须在 [0,1]")
                if structure_text_det_unclip_ratio <= 0:
                    raise ValueError("structure text_det_unclip_ratio 必须大于 0")
                if structure_text_det_limit_side_len <= 0:
                    raise ValueError("structure detector 尺寸必须大于 0")
                if structure_text_det_limit_type not in {"min", "max"}:
                    raise ValueError("structure detector limit_type 非法")
                # PP-StructureV3 CPU"甜点"（issue #1）：版面检测 + 轻量 OCR +
                # 图表区域裁图，关表格/公式识别。输出 markdown + parsing_res_list，
                # 与 vl 同构，故 handle_ocr 走同一条非-basic 路径。
                from paddleocr import PPStructureV3

                struct_kwargs: dict[str, object] = {
                    "use_table_recognition": False,
                    "use_formula_recognition": False,
                    "use_chart_recognition": False,
                    "layout_detection_model_name": structure_layout_model,
                    "text_detection_model_name": structure_text_det_model,
                    "text_recognition_model_name": structure_text_rec_model,
                    # issue #40 内容级 CPU/GPU 联合矩阵：.30 位于共同稳定区
                    # (.25~.3125)，.325 已在最差页出现真实召回断崖。
                    "text_det_thresh": structure_text_det_thresh,
                    "text_det_box_thresh": structure_text_det_box_thresh,
                    "text_det_unclip_ratio": structure_text_det_unclip_ratio,
                    # 只限制 DB detector；UVDoc/layout 保留原始输入分辨率。
                    "text_det_limit_side_len": structure_text_det_limit_side_len,
                    "text_det_limit_type": structure_text_det_limit_type,
                }
                if device:
                    struct_kwargs["device"] = device
                if device == "cpu":
                    # 必须显式禁 mkldnn：paddle 3.3 的 oneDNN executor 在 PIR 下
                    # 抛 ConvertPirAttribute2RuntimeAttribute（仅环境变量不够）。
                    struct_kwargs["enable_mkldnn"] = False
                    struct_kwargs["cpu_threads"] = int(
                        os.environ["OMP_NUM_THREADS"],
                    )
                self._pipeline = PPStructureV3(**struct_kwargs)
                print(
                    "PPStructureV3 初始化完成（structure 甜点配置）",
                    file=sys.stderr,
                )
                return {"ok": True}
            if pipeline == "basic":
                # PP-OCRv5 基础 pipeline：DBNet text_det + CRNN text_rec
                # 输出行级 rec_boxes + texts + scores（填充 PageOCR.text_lines）
                # 不需要 vllm-server。参数借鉴 MinerU 的调优值。
                from paddleocr import PaddleOCR

                ocr_kwargs: dict[str, object] = {
                    "use_doc_orientation_classify": False,
                    "use_doc_unwarping": False,
                    "use_textline_orientation": False,
                    "text_det_box_thresh": 0.3,
                    "text_det_unclip_ratio": 1.8,
                }
                if device:
                    ocr_kwargs["device"] = device
                if device == "cpu":
                    ocr_kwargs.update({
                        "enable_mkldnn": False,
                        "mkldnn_cache_capacity": 0,
                        "cpu_threads": int(os.environ["OMP_NUM_THREADS"]),
                    })
                self._pipeline = PaddleOCR(**ocr_kwargs)
                print(
                    "PaddleOCR(basic) 初始化完成",
                    file=sys.stderr,
                )
                return {"ok": True}

            from paddleocr import PaddleOCRVL

            if server_url:
                self._pipeline = PaddleOCRVL(
                    pipeline_version=pipeline_version,
                    vl_rec_backend="vllm-server",
                    vl_rec_server_url=server_url,
                    vl_rec_api_model_name=server_model_name,
                )
                print(
                    f"PaddleOCRVL 初始化完成（server 模式: {server_url}）",
                    file=sys.stderr,
                )
            else:
                self._pipeline = PaddleOCRVL(
                    pipeline_version=pipeline_version,
                )
                print(
                    "PaddleOCRVL 初始化完成（本地模式）",
                    file=sys.stderr,
                )
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def handle_ocr(
        self,
        image_path: str,
        output_dir: str,
        min_image_size: int = 0,
        use_doc_unwarping: bool | None = None,
    ) -> dict[str, object]:
        """对单张图片执行 OCR。

        1. 调用 pipeline.predict()
        2. save_to_markdown() 保存到临时目录
        3. 提取坐标信息（res.json()）
        4. 整理输出目录结构（重命名为 OCREngine 约定格式）
        5. 返回元数据 + 坐标

        Args:
            min_image_size: 过滤宽或高小于此值的小图标（px），0 禁用
            use_doc_unwarping: structure/VL 单次请求的 UVDoc 开关。
                仅用于已处于 UVDoc 坐标空间的裁剪图二次 OCR，
                避免重复非线性去畸变。
        """
        if self._pipeline is None:
            return {"ok": False, "error": "引擎未初始化"}

        img_path = Path(image_path)
        out_dir = Path(output_dir)
        stem = img_path.stem

        # 目标目录：{output_dir}/{stem}_OCR/
        ocr_dir = out_dir / f"{stem}_OCR"
        ocr_dir.mkdir(parents=True, exist_ok=True)

        try:
            pipeline_kind = getattr(self, "_pipeline_kind", "vl")

            # 同一 OCR 目录可能来自失败重跑或 structure→basic 降级。推理前
            # 严格清理旧几何，失败就 fail-loud，不能继续覆盖正文后拼上旧 bbox。
            self._remove_coordinate_artifacts(ocr_dir, fail_on_error=True)

            # PaddleOCR(VL).predict() 返回结果迭代器。已是 UVDoc
            # 输出的二次裁剪图必须显式关闭再次去畸变；basic 不接受
            # 该参数，保持原协议。
            if pipeline_kind != "basic" and use_doc_unwarping is not None:
                output = self._pipeline.predict(
                    str(img_path),
                    use_doc_unwarping=use_doc_unwarping,
                )
            else:
                output = self._pipeline.predict(str(img_path))

            raw_text = ""
            coordinates: list[dict[str, object]] = []
            text_lines: list[dict[str, object]] = []
            coordinate_image_path: Path | None = None
            coordinate_image_size: tuple[int, int] | None = None
            geometry_result: object | None = None
            geometry_coordinates: list[dict[str, object]] = []

            for res in output:
                if pipeline_kind == "basic":
                    # PP-OCRv5 行级输出：res.json 含 rec_boxes + rec_texts +
                    # rec_scores 一一对应。无 markdown，写空 raw_text 由主进程
                    # 自行处理。
                    text_lines = self._extract_text_lines(res)
                    continue

                # vl 分支：写 markdown + 提取 layout 块级 coords（保留旧路径）
                res.save_to_markdown(save_path=str(ocr_dir))
                if hasattr(res, "text"):
                    raw_text = str(res.text)
                candidate_coordinates: list[dict[str, object]] = []
                coordinates_extracted = False
                if hasattr(res, "json"):
                    try:
                        json_data = res.json
                        if "res" in json_data:
                            candidate_coordinates = self._extract_coordinates(
                                json_data["res"]
                            )
                        else:
                            candidate_coordinates = self._extract_coordinates(
                                json_data,
                            )
                        coordinates_extracted = True
                    except Exception as e:
                        print(f"坐标提取失败: {e}", file=sys.stderr)

                # result.mmd 尚未完成，此处只保留引用；geometry manifest 必须在
                # 最终 Markdown 落盘后最后提交，避免进程中断留下“新 bbox + 旧正文”。
                geometry_result = res if coordinates_extracted else None
                geometry_coordinates = (
                    candidate_coordinates if coordinates_extracted else []
                )

            # vl: 整理 markdown + 图片；basic: 跳过（无 markdown 产物）
            if pipeline_kind == "basic":
                # 与 vl 分支统一用 "result.mmd"：paddle_ocr.py 的 OCR 缓存
                # 检查 (`if result_mmd.exists()`) 和 cleaner 的读取路径都靠
                # 这个固定文件名。曾经误写成 `{stem}.md` 导致 cache 永远 miss
                # + cleaner 刷 "result.mmd 不存在，回退使用 raw_text" 警告。
                md_path = ocr_dir / "result.mmd"
                image_count = 0
                # basic 模式 raw_text 用 lines 的 text 顺序拼接，给 OCR cache /
                # 旧路径兼容（PageOCR.raw_text 仍非空）
                raw_text = "\n".join(
                    str(ln.get("text", "")) for ln in text_lines
                )
                md_path.write_text(raw_text, encoding="utf-8")
                # 同时把行级数据 dump 出来供缓存命中时重建 PageOCR.text_lines
                lines_path = ocr_dir / "text_lines.jsonl"
                lines_path.write_text(
                    "\n".join(
                        json.dumps(ln, ensure_ascii=False)
                        for ln in text_lines
                    ),
                    encoding="utf-8",
                )
                markdown_content = raw_text
            else:
                md_path, image_count = self._reorganize_output(
                    ocr_dir, stem, min_image_size,
                )
                markdown_content = (
                    md_path.read_text(encoding="utf-8")
                    if md_path.exists() else raw_text
                )
                geometry = (
                    self._persist_coordinate_artifacts(
                        geometry_result,
                        geometry_coordinates,
                        ocr_dir,
                        md_path,
                    )
                    if geometry_result is not None and md_path.is_file()
                    else None
                )
                if geometry is None:
                    self._remove_coordinate_artifacts(ocr_dir)
                    # UVDoc 是非线性形变。缺少与正文绑定的坐标真相图时绝不能
                    # 把 bbox 叠加到输入 crop；正文仍可返回，layout 明确降为空。
                    coordinates = []
                else:
                    coordinate_image_path, coordinate_image_size = geometry
                    coordinates = geometry_coordinates

            # structure/VL 的 bbox 属于 UVDoc output_img；basic 未启用 UVDoc，
            # 保持原协议，继续使用输入图尺寸。
            image_size = (
                coordinate_image_size
                if pipeline_kind != "basic" and coordinate_image_size is not None
                else self._get_image_size(img_path)
            )

            # CPU profile 不触碰 torch/cuda；GPU/VL 路径才清理 CUDA cache。
            if self._device != "cpu":
                self._clear_gpu_cache()

            response: dict[str, object] = {
                "ok": True,
                "raw_text": markdown_content,
                "image_size": list(image_size),
                "image_count": image_count,
                "ocr_dir": str(ocr_dir),
                "coordinates": coordinates,
                "text_lines": text_lines,
            }
            if pipeline_kind != "basic":
                response["coordinate_image_path"] = (
                    str(coordinate_image_path)
                    if coordinate_image_path is not None
                    else ""
                )
            return response
        except Exception as exc:
            if getattr(self, "_pipeline_kind", "vl") != "basic":
                self._remove_coordinate_artifacts(ocr_dir)
            print(
                f"OCR 失败: {exc}", file=sys.stderr
            )
            return {"ok": False, "error": str(exc)}

    def handle_shutdown(self) -> dict[str, object]:
        """关闭 pipeline。"""
        if self._pipeline is not None:
            if hasattr(self._pipeline, "close"):
                self._pipeline.close()
            self._pipeline = None
        return {"ok": True}

    @staticmethod
    def _clear_gpu_cache() -> None:
        """清理 GPU 显存缓存，防止 KV cache 累积。"""
        import gc

        gc.collect()

        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                print("GPU 缓存已清理", file=sys.stderr)
        except ImportError:
            pass

    @staticmethod
    def _extract_from_layout(
        layout_data: object,
    ) -> list[dict[str, object]]:
        """从 layout_res 提取坐标信息。

        返回格式：[{"label": str, "bbox": [x1, y1, x2, y2], "text": str}, ...]
        """
        coordinates: list[dict[str, object]] = []

        if not isinstance(layout_data, list):
            return coordinates

        for item in layout_data:
            if not isinstance(item, dict):
                continue

            label = str(item.get("block_label", "text"))
            bbox_data = item.get("block_bbox")
            if not bbox_data:
                continue

            bbox = Worker._parse_bbox(bbox_data)
            if not bbox:
                continue

            text = str(item.get("block_content", ""))

            coordinates.append({
                "label": label,
                "bbox": bbox,
                "text": text,
            })

        return coordinates

    @staticmethod
    def _extract_text_lines(res: object) -> list[dict[str, object]]:
        """从 PP-OCRv5 basic 结果对象提取行级 (bbox, text, score)。

        ``res.json`` 结构：``{"res": {"rec_boxes": [[x1,y1,x2,y2], ...],
        "rec_texts": [...], "rec_scores": [...]}}``。
        """
        out: list[dict[str, object]] = []
        try:
            data = res.json  # type: ignore[attr-defined]
        except Exception:
            return out
        if not isinstance(data, dict):
            return out
        inner = data.get("res", data)
        if not isinstance(inner, dict):
            return out
        rec_boxes = inner.get("rec_boxes") or []
        rec_texts = inner.get("rec_texts") or []
        rec_scores = inner.get("rec_scores") or []
        if not isinstance(rec_boxes, list):
            return out
        for i, box in enumerate(rec_boxes):
            if not isinstance(box, (list, tuple)) or len(box) < 4:
                continue
            try:
                x1, y1, x2, y2 = (int(v) for v in box[:4])
            except (TypeError, ValueError):
                continue
            text = (
                str(rec_texts[i])
                if i < len(rec_texts) and rec_texts[i] is not None
                else ""
            )
            score = (
                float(rec_scores[i])
                if i < len(rec_scores) and rec_scores[i] is not None
                else 0.0
            )
            out.append({
                "bbox": [x1, y1, x2, y2],
                "text": text,
                "score": score,
            })
        return out

    @staticmethod
    def _extract_coordinates(
        json_data: dict[str, object],
    ) -> list[dict[str, object]]:
        """从 PaddleOCR JSON 数据提取坐标信息。

        返回格式：[{"label": str, "bbox": [x1, y1, x2, y2], "text": str}, ...]
        坐标为像素坐标，需要在主进程中归一化。
        """
        coordinates: list[dict[str, object]] = []

        # PaddleOCR 输出在 parsing_res_list 中
        parsing_res = json_data.get("parsing_res_list")
        if not isinstance(parsing_res, list):
            return coordinates

        for item in parsing_res:
            if not isinstance(item, dict):
                continue

            label = str(item.get("block_label", "text"))
            bbox_data = item.get("block_bbox")
            if not bbox_data:
                continue

            bbox = Worker._parse_bbox(bbox_data)
            if not bbox:
                continue

            text = str(item.get("block_content", ""))

            coordinates.append({
                "label": label,
                "bbox": bbox,
                "text": text,
            })

        return coordinates

    @staticmethod
    def _remove_coordinate_artifacts(
        ocr_dir: Path,
        *,
        fail_on_error: bool = False,
    ) -> None:
        """删除坐标产物；开始新一轮 OCR 时清理失败必须显式失败。"""
        failures: list[str] = []
        for name in (
            "coordinate_image.png",
            "coordinates.json",
            ".coordinate_image.tmp.png",
            ".coordinates.tmp.json",
        ):
            path = ocr_dir / name
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                print(f"清理旧坐标产物失败 {path}: {exc}", file=sys.stderr)
                failures.append(f"{path}: {exc}")
        if failures and fail_on_error:
            raise OSError("无法清理旧坐标产物: " + "; ".join(failures))

    def _persist_coordinate_artifacts(
        self,
        res: object,
        coordinates: list[dict[str, object]],
        ocr_dir: Path,
        result_path: Path,
    ) -> tuple[Path, tuple[int, int]] | None:
        """在正文完成后事务式保存 UVDoc 坐标图和最终 commit manifest。

        PaddleOCR 的 layout bbox 属于 ``doc_preprocessor_res.output_img``。
        PNG 或 JSON 任一落盘失败时删除整组产物并返回 ``None``，调用方据此
        丢弃 bbox，避免把非线性 UVDoc 坐标误用到输入 crop。
        """
        image_path = ocr_dir / "coordinate_image.png"
        manifest_path = ocr_dir / "coordinates.json"
        image_tmp = ocr_dir / ".coordinate_image.tmp.png"
        manifest_tmp = ocr_dir / ".coordinates.tmp.json"

        try:
            Worker._remove_coordinate_artifacts(
                ocr_dir,
                fail_on_error=True,
            )
            if not isinstance(res, dict):
                raise TypeError("PaddleOCR 结果不是字典")
            preprocessor = res.get("doc_preprocessor_res")
            if not isinstance(preprocessor, dict):
                raise KeyError("doc_preprocessor_res 缺失")
            image = preprocessor.get("output_img")
            shape = getattr(image, "shape", None)
            if not isinstance(shape, tuple) or len(shape) < 2:
                raise ValueError("doc_preprocessor_res.output_img 无有效 shape")
            height = int(shape[0])
            width = int(shape[1])
            if width <= 0 or height <= 0:
                raise ValueError(f"UVDoc 输出尺寸无效: {width}x{height}")

            import cv2
            import numpy as np

            if not isinstance(image, np.ndarray):
                raise TypeError("doc_preprocessor_res.output_img 不是 ndarray")

            if not cv2.imwrite(str(image_tmp), image):
                raise OSError("OpenCV 写入 coordinate_image.png 失败")

            manifest: dict[str, object] = {
                "image_size": [width, height],
                "coordinate_image": image_path.name,
                "fingerprint": self._geometry_cache_fingerprint,
                "result_sha256": hashlib.sha256(
                    result_path.read_bytes(),
                ).hexdigest(),
                "coordinates": coordinates,
            }
            manifest_tmp.write_text(
                json.dumps(manifest, ensure_ascii=False),
                encoding="utf-8",
            )
            # manifest 是最后的 commit marker；只有它存在，主进程才会复用
            # result.mmd + coordinate_image.png 这一整组缓存。
            image_tmp.replace(image_path)
            manifest_tmp.replace(manifest_path)
        except Exception as exc:
            Worker._remove_coordinate_artifacts(ocr_dir)
            print(f"坐标真相源保存失败: {exc}", file=sys.stderr)
            return None

        return image_path.resolve(), (width, height)

    @staticmethod
    def _parse_bbox(
        bbox_data: object,
    ) -> list[int] | None:
        """解析 bbox 数据为 [x1, y1, x2, y2] 格式。"""
        if not isinstance(bbox_data, list):
            return None

        # rect 格式：[x1, y1, x2, y2]
        if (
            len(bbox_data) == 4
            and all(isinstance(x, (int, float)) for x in bbox_data)
        ):
            return [int(bbox_data[0]), int(bbox_data[1]),
                    int(bbox_data[2]), int(bbox_data[3])]

        # quad/poly 格式：[[x,y], ...]
        if all(isinstance(p, list) and len(p) == 2 for p in bbox_data):
            xs = [int(p[0]) for p in bbox_data]
            ys = [int(p[1]) for p in bbox_data]
            return [min(xs), min(ys), max(xs), max(ys)]

        return None

    @staticmethod
    def _reorganize_output(
        ocr_dir: Path,
        stem: str,
        min_image_size: int = 0,
    ) -> tuple[Path, int]:
        """整理 PaddleOCR 输出为 OCREngine 约定格式。

        PaddleOCR 输出：{ocr_dir}/{stem}.md + {ocr_dir}/imgs/*.jpg
        OCREngine 约定：{ocr_dir}/result.mmd + {ocr_dir}/images/*.jpg

        Args:
            min_image_size: 过滤宽或高小于此值的小图标（px），0 禁用

        返回 (result.mmd 路径, 图片数量)。
        """
        # 重命名 markdown 文件
        src_md = ocr_dir / f"{stem}.md"
        dst_md = ocr_dir / "result.mmd"
        if src_md.exists() and src_md != dst_md:
            src_md.rename(dst_md)

        # 重命名图片目录 imgs/ → images/
        src_imgs = ocr_dir / "imgs"
        dst_imgs = ocr_dir / "images"
        image_count = 0

        if src_imgs.exists():
            if dst_imgs.exists():
                shutil.rmtree(dst_imgs)
            src_imgs.rename(dst_imgs)

            # 过滤小图标 + 重命名
            img_files, removed_names, old_to_new = (
                Worker._filter_and_rename_images(
                    dst_imgs, min_image_size,
                )
            )
            image_count = len(img_files)

            # 更新 markdown 中的图片引用
            if dst_md.exists():
                md_text = dst_md.read_text(encoding="utf-8")
                md_text = Worker._update_image_refs_in_markdown(
                    md_text, removed_names, old_to_new,
                )
                dst_md.write_text(md_text, encoding="utf-8")

        elif dst_md.exists():
            # 没有图片目录，只清理 markdown 中的引用路径
            md_text = dst_md.read_text(encoding="utf-8")
            md_text = md_text.replace("imgs/", "images/")
            dst_md.write_text(md_text, encoding="utf-8")
            dst_imgs.mkdir(exist_ok=True)

        return dst_md, image_count

    @staticmethod
    def _filter_and_rename_images(
        images_dir: Path,
        min_image_size: int,
    ) -> tuple[list[Path], set[str], dict[str, str]]:
        """过滤小图标并重命名为 0.jpg, 1.jpg, ...

        Returns:
            (保留的图片列表, 被移除的原始文件名集合, 旧名→新名映射)
        """
        all_img_files = sorted(
            p
            for p in images_dir.iterdir()
            if p.suffix.lower() in (".jpg", ".jpeg", ".png")
        )
        img_files: list[Path] = []
        removed_names: set[str] = set()
        for img_file in all_img_files:
            if min_image_size > 0 and Worker._is_image_too_small(
                img_file, min_image_size,
            ):
                print(
                    f"过滤小图标: {img_file.name}",
                    file=sys.stderr,
                )
                removed_names.add(img_file.name)
                img_file.unlink()
                continue
            img_files.append(img_file)

        old_to_new: dict[str, str] = {}
        for idx, img_file in enumerate(img_files):
            new_name = f"{idx}.jpg"
            old_to_new[img_file.name] = new_name
            if img_file.name != new_name:
                img_file.rename(images_dir / new_name)

        return img_files, removed_names, old_to_new

    @staticmethod
    def _update_image_refs_in_markdown(
        md_text: str,
        removed_names: set[str],
        old_to_new: dict[str, str],
    ) -> str:
        """更新 markdown 中的图片引用：替换路径 + 移除被过滤的引用。"""
        # 替换 imgs/ → images/ 的引用
        md_text = md_text.replace("imgs/", "images/")
        # 移除被过滤图片的整行引用（含外层 div）
        for name in removed_names:
            md_text = Worker._remove_image_ref(
                md_text, f"imgs/{name}",
            )
            md_text = Worker._remove_image_ref(
                md_text, f"images/{name}",
            )
        # 替换旧文件名为新文件名
        for old_name, new_name in old_to_new.items():
            md_text = md_text.replace(
                f"images/{old_name}",
                f"images/{new_name}",
            )
        return md_text

    @staticmethod
    def _is_image_too_small(
        img_path: Path, min_size: int,
    ) -> bool:
        """检查图片的宽或高是否小于 min_size。"""
        try:
            from PIL import Image

            with Image.open(img_path) as img:
                w, h = img.size
                return bool(w < min_size or h < min_size)
        except Exception:
            return False

    @staticmethod
    def _remove_image_ref(
        md_text: str, image_ref: str,
    ) -> str:
        """从 markdown 中移除包含指定图片引用的整行（含外层 div 包裹）。

        匹配两种格式：
        - <div ...><img src="image_ref" ...></div> （含前后空行）
        - ![...](image_ref) （含前后空行）
        """
        import re

        # HTML div 包裹格式
        escaped = re.escape(image_ref)
        md_text = re.sub(
            r"\n*<div[^>]*><img[^>]*"
            + escaped
            + r"[^>]*/>\s*</div>\s*\n*",
            "\n",
            md_text,
        )
        # markdown 格式
        return re.sub(
            r"\n*!\[[^\]]*\]\(" + escaped + r"\)\s*\n*",
            "\n",
            md_text,
        )

    @staticmethod
    def _get_image_size(
        image_path: Path,
    ) -> tuple[int, int]:
        """获取图片尺寸（不依赖 PIL，用最简方式）。"""
        try:
            from PIL import Image

            with Image.open(image_path) as img:
                size: tuple[int, int] = img.size
                return size
        except ImportError:
            # PIL 不可用时返回占位值
            return (0, 0)


def main() -> None:
    """Worker 主循环。"""
    worker = Worker()

    while True:
        request = _recv()
        if request is None:
            # stdin 关闭，退出
            break

        cmd = request.get("cmd", "")
        seq = request.get("seq")

        if cmd == "initialize":
            # 先取出局部量再收窄：request.get(...) 返回 object，两次分开调用
            # mypy 无法把 isinstance 的收窄传递给 int(...)，绑定同一变量才能收窄。
            cpu_threads_raw = request.get("cpu_threads", 0)
            det_thresh_raw = request.get("structure_text_det_thresh", 0.4)
            box_thresh_raw = request.get(
                "structure_text_det_box_thresh", 0.3,
            )
            unclip_raw = request.get(
                "structure_text_det_unclip_ratio", 1.1,
            )
            limit_len_raw = request.get(
                "structure_text_det_limit_side_len", 3072,
            )
            limit_type_raw = request.get(
                "structure_text_det_limit_type", "max",
            )
            _send(worker.handle_initialize(
                server_url=str(request.get("server_url", "")),
                server_model_name=str(
                    request.get("server_model_name", "")
                ),
                pipeline=str(request.get("pipeline", "vl")),
                pipeline_version=str(
                    request.get("pipeline_version", "v1.6")
                ),
                device=str(request.get("device", "")),
                cpu_threads=(
                    int(cpu_threads_raw)
                    if isinstance(cpu_threads_raw, (int, float))
                    else 0
                ),
                structure_layout_model=str(
                    request.get(
                        "structure_layout_model", "PP-DocLayout_plus-L",
                    )
                ),
                structure_text_det_model=str(
                    request.get(
                        "structure_text_det_model", "PP-OCRv6_medium_det",
                    )
                ),
                structure_text_rec_model=str(
                    request.get(
                        "structure_text_rec_model", "PP-OCRv6_medium_rec",
                    )
                ),
                structure_text_det_thresh=(
                    float(det_thresh_raw)
                    if isinstance(det_thresh_raw, (int, float))
                    else 0.4
                ),
                structure_text_det_box_thresh=(
                    float(box_thresh_raw)
                    if isinstance(box_thresh_raw, (int, float))
                    else 0.3
                ),
                structure_text_det_unclip_ratio=(
                    float(unclip_raw)
                    if isinstance(unclip_raw, (int, float))
                    else 1.1
                ),
                structure_text_det_limit_side_len=(
                    int(limit_len_raw)
                    if isinstance(limit_len_raw, (int, float))
                    else 3072
                ),
                structure_text_det_limit_type=(
                    limit_type_raw
                    if isinstance(limit_type_raw, str)
                    and limit_type_raw in {"min", "max"}
                    else "max"
                ),
                geometry_cache_fingerprint=str(
                    request.get("geometry_cache_fingerprint", "")
                ),
            ), seq=seq)
        elif cmd == "ocr":
            min_img_raw = request.get("min_image_size", 0)
            min_img = (
                int(min_img_raw)
                if isinstance(min_img_raw, (int, float))
                else 0
            )
            unwarping_raw = request.get("use_doc_unwarping")
            use_doc_unwarping = (
                unwarping_raw if isinstance(unwarping_raw, bool) else None
            )
            _send(
                worker.handle_ocr(
                    str(request.get("image_path", "")),
                    str(request.get("output_dir", "")),
                    min_image_size=min_img,
                    use_doc_unwarping=use_doc_unwarping,
                ),
                seq=seq,
            )
        elif cmd == "shutdown":
            _send(worker.handle_shutdown(), seq=seq)
            break
        else:
            _send(
                {
                    "ok": False,
                    "error": f"未知命令: {cmd}",
                },
                seq=seq,
            )


if __name__ == "__main__":
    main()
