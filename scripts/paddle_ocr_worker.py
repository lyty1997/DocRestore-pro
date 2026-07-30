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

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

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
import importlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Protocol, cast

# 禁用 PaddleOCR 的模型源连接检查，加速启动
os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"

_BASIC_CACHE_FILENAME = "basic_cache.json"
_BASIC_CACHE_TMP_FILENAME = ".basic_cache.tmp.json"


class _PipelineConfigLoader(Protocol):
    """PaddleX pipeline 配置加载函数的最小类型契约。"""

    def __call__(self, pipeline_name: str, /) -> object:
        """加载指定 pipeline 的原始配置。"""


def _load_paddlex_pipeline_config(pipeline_name: str) -> dict[str, object]:
    """动态加载 PaddleX 配置，并在进入业务逻辑前校验其类型。"""
    inference_module = importlib.import_module("paddlex.inference")
    loader_candidate = getattr(
        inference_module,
        "load_pipeline_config",
        None,
    )
    if not callable(loader_candidate):
        raise RuntimeError("PaddleX 未提供 load_pipeline_config")
    loader = cast(_PipelineConfigLoader, loader_candidate)
    raw_config = loader(pipeline_name)
    if not isinstance(raw_config, dict):
        raise TypeError(f"{pipeline_name} pipeline 配置必须是 dict")
    untyped_config = cast(dict[object, object], raw_config)
    config: dict[str, object] = {}
    for key, value in untyped_config.items():
        if not isinstance(key, str):
            raise TypeError(f"{pipeline_name} pipeline 配置键必须是 str")
        config[key] = value
    return config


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


def _runtime_ocr_versions() -> dict[str, str]:
    """读取真正执行推理的 OCR 运行时版本，供几何缓存握手使用。"""
    versions: dict[str, str] = {}
    for label, module_name in (
        ("paddleocr", "paddleocr"),
        ("paddlex", "paddlex"),
        ("paddlepaddle", "paddle"),
    ):
        module = importlib.import_module(module_name)
        version = getattr(module, "__version__", None)
        if version is None or not str(version).strip():
            raise RuntimeError(f"无法读取 {label} 运行时版本")
        versions[label] = str(version)
    return versions


def _extract_quality_evidence(
    json_data: dict[str, object],
) -> dict[str, object] | None:
    """提取 UVDoc 候选择优所需的 structure/VL 逐行证据。

    Paddle 把页面尺寸放在结果顶层，把文字框、多边形、正文和识别置信度
    放在 ``overall_ocr_res``。这里只做字段投影，不吞掉数组错位或非法数值；
    主进程选择器会用 Pydantic 严格校验，证据缺字段时则明确返回不可用。
    """
    payload = json_data.get("res", json_data)
    if not isinstance(payload, dict):
        return None
    width = payload.get("width")
    height = payload.get("height")
    overall = payload.get("overall_ocr_res")
    if width is None or height is None or not isinstance(overall, dict):
        return None
    required = ("rec_boxes", "rec_polys", "rec_texts", "rec_scores")
    if any(key not in overall for key in required):
        return None
    return {
        "width": width,
        "height": height,
        "overall_ocr_res": {
            key: overall[key]
            for key in required
        },
    }


def _finalize_geometry_cache_fingerprint(
    config_fingerprint: str,
    runtime_versions: dict[str, str],
) -> str:
    """把配置指纹与运行时版本合成为最终几何缓存指纹。"""
    canonical = json.dumps(
        {
            "config_fingerprint": config_fingerprint,
            "runtime_versions": runtime_versions,
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Worker:
    """PaddleOCR worker 主类。"""

    def __init__(self) -> None:
        # pipeline 类型在外部 conda 环境中定义，主项目 mypy 无法解析
        from typing import Any

        self._pipeline: Any = None
        self._device = ""
        self._pipeline_kind = "vl"
        self._geometry_cache_fingerprint = ""
        self._doc_unwarping_enabled = False

    def _initialize_success(
        self,
        config_fingerprint: str,
        *,
        use_doc_unwarping: bool,
    ) -> dict[str, object]:
        """提交初始化状态，并完成配置/运行时版本指纹握手。"""
        self._doc_unwarping_enabled = use_doc_unwarping
        if not config_fingerprint:
            self._geometry_cache_fingerprint = ""
            return {"ok": True}
        runtime_versions = _runtime_ocr_versions()
        final_fingerprint = _finalize_geometry_cache_fingerprint(
            config_fingerprint,
            runtime_versions,
        )
        self._geometry_cache_fingerprint = final_fingerprint
        return {
            "ok": True,
            "geometry_cache_fingerprint": final_fingerprint,
            "runtime_versions": runtime_versions,
        }

    def _reject_inconsistent_doc_preprocessor(self, message: str) -> None:
        """关闭并清空初始化不一致的 pipeline，然后 fail-loud。"""
        pipeline = self._pipeline
        try:
            close = getattr(pipeline, "close", None)
            if callable(close):
                close()
        finally:
            self._pipeline = None
        raise RuntimeError(message)

    def _validate_doc_preprocessor_runtime(
        self,
        expected_unwarping: bool,
    ) -> None:
        """核对 PaddleX 实际构造出的预处理运行态，防默认值漂移。"""
        paddlex_pipeline = getattr(self._pipeline, "paddlex_pipeline", None)
        actual_preprocessor = getattr(
            paddlex_pipeline,
            "use_doc_preprocessor",
            None,
        )
        if actual_preprocessor is not expected_unwarping:
            self._reject_inconsistent_doc_preprocessor(
                "PaddleX 文档预处理运行态与 paddle_use_doc_unwarping 不一致",
            )
        if not expected_unwarping:
            return
        doc_preprocessor = getattr(
            paddlex_pipeline,
            "doc_preprocessor_pipeline",
            None,
        )
        actual_unwarping = getattr(
            doc_preprocessor,
            "use_doc_unwarping",
            None,
        )
        if actual_unwarping is not True:
            self._reject_inconsistent_doc_preprocessor(
                "PaddleX 已启用文档预处理但 UVDoc 运行态未启用",
            )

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
        paddle_use_doc_unwarping: bool = False,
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
            self._geometry_cache_fingerprint = ""
            self._doc_unwarping_enabled = False
            if pipeline == "basic" and paddle_use_doc_unwarping:
                raise ValueError("basic pipeline 不支持文档去畸变")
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
                paddlex_config = _load_paddlex_pipeline_config(
                    "PP-StructureV3",
                )
                # PaddleX LayoutParsingPipelineV2 会读取这三个顶层字段并用
                # 缺省 True 做 OR。必须全部显式写入，才能真正关闭 UVDoc。
                paddlex_config["use_doc_preprocessor"] = (
                    paddle_use_doc_unwarping
                )
                paddlex_config["use_doc_orientation_classify"] = False
                paddlex_config["use_doc_unwarping"] = (
                    paddle_use_doc_unwarping
                )

                struct_kwargs: dict[str, object] = {
                    "paddlex_config": paddlex_config,
                    "use_doc_orientation_classify": False,
                    "use_doc_unwarping": paddle_use_doc_unwarping,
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
                self._validate_doc_preprocessor_runtime(
                    paddle_use_doc_unwarping,
                )
                print(
                    "PPStructureV3 初始化完成（structure 甜点配置）",
                    file=sys.stderr,
                )
                return self._initialize_success(
                    geometry_cache_fingerprint,
                    use_doc_unwarping=paddle_use_doc_unwarping,
                )
            if pipeline == "basic":
                # PP-OCRv5 基础 pipeline：DBNet text_det + CRNN text_rec
                # 输出行级 rec_boxes + texts + scores（填充 PageOCR.text_lines）
                # 不需要 vllm-server。参数来自项目内低显存调优结果。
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
                return self._initialize_success(
                    geometry_cache_fingerprint,
                    use_doc_unwarping=False,
                )

            from paddleocr import PaddleOCRVL

            if server_url:
                self._pipeline = PaddleOCRVL(
                    pipeline_version=pipeline_version,
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=paddle_use_doc_unwarping,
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
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=paddle_use_doc_unwarping,
                )
                print(
                    "PaddleOCRVL 初始化完成（本地模式）",
                    file=sys.stderr,
                )
            self._validate_doc_preprocessor_runtime(
                paddle_use_doc_unwarping,
            )
            return self._initialize_success(
                geometry_cache_fingerprint,
                use_doc_unwarping=paddle_use_doc_unwarping,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def handle_ocr(
        self,
        image_path: str,
        output_dir: str,
        min_image_size: int = 0,
        use_doc_unwarping: bool | None = None,
        include_quality_evidence: bool = False,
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
            include_quality_evidence: 是否返回离线 A/B 所需逐行证据。
                默认关闭，避免正常任务承担额外序列化与 IPC 开销。
        """
        if self._pipeline is None:
            return {"ok": False, "error": "引擎未初始化"}

        img_path = Path(image_path)
        out_dir = Path(output_dir)
        stem = img_path.stem

        # 目录安全校验必须与后续业务异常清理隔离。若候选目录本身是指向
        # 外部的 symlink，校验失败后绝不能再调用清理函数触碰其目标。
        try:
            ocr_dir = self._prepare_ocr_directory(out_dir, stem)
        except Exception as exc:
            print(f"OCR 输出目录安全校验失败: {exc}", file=sys.stderr)
            return {"ok": False, "error": str(exc)}

        try:
            pipeline_kind = getattr(self, "_pipeline_kind", "vl")

            # 同一 OCR 目录可能来自失败重跑或 structure/basic/VL 切换。
            # 推理前必须清空上一轮正文、Paddle 临时产物和几何 commit；任一
            # 清理失败都停止推理，不能让新 bbox/新识别结果绑定旧正文。
            self._remove_previous_ocr_artifacts(ocr_dir)

            effective_unwarping = False
            # 非 basic 每次推理都显式传方向分类与去畸变开关，禁止 PaddleX
            # 默认值悄悄改变坐标空间。二次裁剪图由主进程显式传 False。
            if pipeline_kind != "basic":
                effective_unwarping = (
                    self._doc_unwarping_enabled
                    if use_doc_unwarping is None
                    else use_doc_unwarping
                )
                if effective_unwarping and not self._doc_unwarping_enabled:
                    raise RuntimeError(
                        "当前 pipeline 初始化时未加载文档去畸变模型",
                    )
                output = self._pipeline.predict(
                    str(img_path),
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=effective_unwarping,
                )
            else:
                output = self._pipeline.predict(str(img_path))

            raw_text = ""
            coordinates: list[dict[str, object]] = []
            text_lines: list[dict[str, object]] = []
            coordinate_image_path: Path | None = None
            coordinate_image_size: tuple[int, int] | None = None
            coordinate_space: str | None = None
            geometry_result: object | None = None
            geometry_coordinates: list[dict[str, object]] = []
            quality_evidence: dict[str, object] | None = None
            quality_result_count = 0
            quality_evidence_error = "Paddle 结果缺少逐行质量证据"

            for res in output:
                if pipeline_kind == "basic":
                    # PP-OCRv5 行级输出：res.json 含 rec_boxes + rec_texts +
                    # rec_scores 一一对应。无 markdown，写空 raw_text 由主进程
                    # 自行处理。
                    text_lines = self._extract_text_lines(res)
                    continue

                # vl 分支：写 markdown + 提取 layout 块级 coords（保留旧路径）
                quality_result_count += 1
                res.save_to_markdown(save_path=str(ocr_dir))
                candidate_coordinates: list[dict[str, object]] = []
                coordinates_extracted = False
                json_data: dict[str, object] | None = None
                if hasattr(res, "json"):
                    try:
                        raw_json_data = res.json
                        if not isinstance(raw_json_data, dict):
                            raise TypeError("Paddle JSON 结果不是对象")
                        json_data = raw_json_data
                        nested_result = json_data.get("res")
                        if isinstance(nested_result, dict):
                            candidate_coordinates = self._extract_coordinates(
                                nested_result,
                            )
                        else:
                            candidate_coordinates = self._extract_coordinates(
                                json_data,
                            )
                        coordinates_extracted = True
                    except Exception as e:
                        print(f"坐标提取失败: {e}", file=sys.stderr)
                if include_quality_evidence and json_data is not None:
                    extracted_evidence = _extract_quality_evidence(json_data)
                    if extracted_evidence is not None:
                        quality_evidence = extracted_evidence
                        quality_evidence_error = ""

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
                # _reorganize_output 已证明这是本轮 save_to_markdown 新建并
                # 提交的普通文件；禁止退回 res.text 或复用旧 result.mmd。
                markdown_content = md_path.read_text(encoding="utf-8")
                geometry = (
                    self._persist_coordinate_artifacts(
                        geometry_result,
                        geometry_coordinates,
                        ocr_dir,
                        md_path,
                        img_path,
                        effective_unwarping=effective_unwarping,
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
                    (
                        coordinate_space,
                        coordinate_image_path,
                        coordinate_image_size,
                    ) = geometry
                    coordinates = geometry_coordinates

            # structure/VL 的 bbox 属于 UVDoc output_img；basic 未启用 UVDoc，
            # 保持原协议，继续使用输入图尺寸。
            image_size = (
                coordinate_image_size
                if pipeline_kind != "basic" and coordinate_image_size is not None
                else self._get_image_size(img_path)
            )
            if pipeline_kind == "basic":
                # result.mmd 与 text_lines.jsonl 都完整落盘后，最后原子提交
                # basic manifest。提交失败不污染本轮内存结果，但下次必定 miss。
                self._persist_basic_cache_manifest(
                    ocr_dir,
                    md_path,
                    lines_path,
                    img_path,
                    image_size,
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
                response["coordinate_space"] = coordinate_space or "none"
                response["coordinate_image_path"] = (
                    str(coordinate_image_path)
                    if coordinate_image_path is not None
                    else ""
                )
                if include_quality_evidence:
                    if quality_result_count != 1:
                        # 单张输入必须恰好返回一个结果；否则逐行证据与最终
                        # 合并 Markdown 无法建立一一对应关系。
                        quality_evidence = None
                        quality_evidence_error = (
                            "单张 OCR 输入未恰好返回一份逐行质量证据"
                        )
                    response["quality_evidence"] = quality_evidence or {}
                    response["quality_evidence_error"] = quality_evidence_error
            return response
        except Exception as exc:
            # 失败响应不得留下可被主进程误判为缓存命中的半成品。
            self._remove_content_artifacts(ocr_dir)
            self._remove_coordinate_artifacts(ocr_dir)
            self._remove_basic_cache_artifacts(ocr_dir)
            print(
                f"OCR 失败: {exc}", file=sys.stderr
            )
            return {"ok": False, "error": str(exc)}

    @staticmethod
    def _prepare_ocr_directory(out_dir: Path, stem: str) -> Path:
        """验证并创建受控 OCR 目录，允许输出根自身是合法 symlink。"""
        absolute_out_dir = Path(os.path.abspath(out_dir))
        # output_dir 可能合法指向挂载/软链目录，因此以其解析结果为可信根；
        # 后续所有 page OCR 目录必须始终落在这个物理根之下。
        output_root = absolute_out_dir.resolve(strict=False)
        absolute_out_dir.mkdir(parents=True, exist_ok=True)
        if not absolute_out_dir.is_dir():
            raise OSError("output_dir 不是普通目录")
        actual_output_root = absolute_out_dir.resolve(strict=True)
        if actual_output_root != output_root:
            raise OSError("output_dir 在创建期间发生路径漂移")

        ocr_dir = absolute_out_dir / f"{stem}_OCR"
        if ocr_dir.is_symlink():
            raise OSError(f"OCR 输出目录不能是符号链接: {ocr_dir}")
        candidate = ocr_dir.resolve(strict=False)
        if not candidate.is_relative_to(actual_output_root):
            raise OSError("OCR 输出目录越出 output_dir")

        ocr_dir.mkdir(parents=False, exist_ok=True)
        if ocr_dir.is_symlink() or not ocr_dir.is_dir():
            raise OSError("OCR 输出目录不是普通目录")
        resolved_ocr_dir = ocr_dir.resolve(strict=True)
        if not resolved_ocr_dir.is_relative_to(actual_output_root):
            raise OSError("OCR 输出目录创建后越出 output_dir")
        return ocr_dir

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

    @staticmethod
    def _remove_basic_cache_artifacts(
        ocr_dir: Path,
        *,
        fail_on_error: bool = False,
    ) -> None:
        """删除 basic cache commit marker；清理失败时禁止开始新推理。"""
        failures: list[str] = []
        for name in (_BASIC_CACHE_FILENAME, _BASIC_CACHE_TMP_FILENAME):
            path = ocr_dir / name
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                print(f"清理旧 basic 缓存清单失败 {path}: {exc}", file=sys.stderr)
                failures.append(f"{path}: {exc}")
        if failures and fail_on_error:
            raise OSError("无法清理旧 basic 缓存清单: " + "; ".join(failures))

    @staticmethod
    def _remove_content_artifacts(
        ocr_dir: Path,
        *,
        fail_on_error: bool = False,
    ) -> None:
        """清理旧正文及 Paddle 临时 Markdown/图片，且不跟随符号链接。"""
        failures: list[str] = []
        try:
            entries = list(ocr_dir.iterdir())
        except OSError as exc:
            entries = []
            failures.append(f"{ocr_dir}: {exc}")

        managed_names = {
            "result.mmd",
            "text_lines.jsonl",
            "imgs",
            "images",
        }
        for path in entries:
            if path.name not in managed_names and path.suffix.lower() != ".md":
                continue
            try:
                # is_symlink 必须先判断；shutil.rmtree 不得递归进入目录链接。
                if path.is_symlink() or not path.is_dir():
                    path.unlink(missing_ok=True)
                else:
                    shutil.rmtree(path)
            except OSError as exc:
                print(f"清理旧正文产物失败 {path}: {exc}", file=sys.stderr)
                failures.append(f"{path}: {exc}")

        if failures and fail_on_error:
            raise OSError("无法清理旧正文产物: " + "; ".join(failures))

    @staticmethod
    def _remove_previous_ocr_artifacts(ocr_dir: Path) -> None:
        """推理前尽力清理正文和几何两组旧产物，任一失败均 fail-loud。"""
        failures: list[str] = []
        for cleanup in (
            Worker._remove_content_artifacts,
            Worker._remove_coordinate_artifacts,
            Worker._remove_basic_cache_artifacts,
        ):
            try:
                cleanup(ocr_dir, fail_on_error=True)
            except OSError as exc:
                failures.append(str(exc))
        if failures:
            raise OSError("无法清理旧 OCR 产物: " + "; ".join(failures))

    def _persist_basic_cache_manifest(
        self,
        ocr_dir: Path,
        result_path: Path,
        text_lines_path: Path | None,
        input_path: Path,
        image_size: tuple[int, int],
    ) -> bool:
        """绑定 basic 输入/正文/行级输出，并以 manifest 作为最后提交标记。"""
        manifest_path = ocr_dir / _BASIC_CACHE_FILENAME
        manifest_tmp = ocr_dir / _BASIC_CACHE_TMP_FILENAME
        try:
            self._remove_basic_cache_artifacts(ocr_dir, fail_on_error=True)
            if not self._geometry_cache_fingerprint:
                raise RuntimeError("basic 缓存运行时指纹未初始化")
            width, height = image_size
            if width <= 0 or height <= 0:
                raise ValueError(f"basic 输入尺寸无效: {width}x{height}")
            if result_path.is_symlink() or not result_path.is_file():
                raise OSError("本轮 result.mmd 不是普通文件")
            if input_path.is_symlink():
                input_path.resolve(strict=True)
            if not input_path.is_file():
                raise OSError("本轮 OCR 输入不是可读取文件")

            text_lines_sha256: str | None = None
            if text_lines_path is not None:
                if text_lines_path.is_symlink() or not text_lines_path.is_file():
                    raise OSError("本轮 text_lines.jsonl 不是普通文件")
                text_lines_sha256 = hashlib.sha256(
                    text_lines_path.read_bytes(),
                ).hexdigest()
            manifest = {
                "schema_version": 1,
                "image_size": [width, height],
                "input_sha256": hashlib.sha256(
                    input_path.read_bytes(),
                ).hexdigest(),
                "fingerprint": self._geometry_cache_fingerprint,
                "result_sha256": hashlib.sha256(
                    result_path.read_bytes(),
                ).hexdigest(),
                "text_lines_sha256": text_lines_sha256,
            }
            manifest_tmp.write_text(
                json.dumps(manifest, ensure_ascii=False),
                encoding="utf-8",
            )
            manifest_tmp.replace(manifest_path)
        except Exception as exc:
            self._remove_basic_cache_artifacts(ocr_dir)
            print(f"basic 缓存清单保存失败: {exc}", file=sys.stderr)
            return False
        return True

    @staticmethod
    def _geometry_matches_input(
        res: dict[str, object],
        image: object,
        input_bytes: bytes,
        *,
        effective_unwarping: bool,
    ) -> bool:
        """本轮 Paddle 输出是否可证明与 OCR 输入处于同一像素空间。"""
        if effective_unwarping:
            return False
        model_settings = res.get("model_settings")
        if (
            not isinstance(model_settings, dict)
            or model_settings.get("use_doc_preprocessor") is not False
        ):
            return False

        import cv2
        import numpy as np

        if not isinstance(image, np.ndarray):
            return False
        encoded = np.frombuffer(input_bytes, dtype=np.uint8)
        decoded = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        return (
            isinstance(decoded, np.ndarray)
            and decoded.shape == image.shape
            and decoded.dtype == image.dtype
            and bool(np.array_equal(decoded, image))
        )

    def _persist_coordinate_artifacts(
        self,
        res: object,
        coordinates: list[dict[str, object]],
        ocr_dir: Path,
        result_path: Path,
        input_path: Path,
        *,
        effective_unwarping: bool,
    ) -> tuple[str, Path, tuple[int, int]] | None:
        """在正文完成后事务式保存 geometry manifest 与必要的派生坐标图。

        PaddleOCR 的 layout bbox 属于 ``doc_preprocessor_res.output_img``。
        只有运行态和逐像素比较都证明其等于输入时才直接引用输入图；否则保存
        无损 PNG。任一提交失败都删除整组产物并返回 ``None``。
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
            if input_path.is_symlink():
                # 输入 staging 允许是 symlink；这里只拒绝链接本身消失，摘要绑定
                # 当前解析目标的实际字节，不把路径写进 manifest。
                input_path.resolve(strict=True)
            if not input_path.is_file():
                raise OSError("本轮 OCR 输入不是可读取文件")
            input_bytes = input_path.read_bytes()
            input_sha256 = hashlib.sha256(input_bytes).hexdigest()
            coordinate_space = (
                "input"
                if self._geometry_matches_input(
                    res,
                    image,
                    input_bytes,
                    effective_unwarping=effective_unwarping,
                )
                else "derived"
            )

            coordinate_image_sha256: str | None = None
            if coordinate_space == "derived":
                if not cv2.imwrite(str(image_tmp), image):
                    raise OSError("OpenCV 写入 coordinate_image.png 失败")
                # 必须对编码器实际写出的 PNG 字节取摘要，而不是对 ndarray
                # 取摘要；临时文件随后只做原子 rename，最终字节保持不变。
                with image_tmp.open("rb") as coordinate_image_file:
                    coordinate_image_sha256 = hashlib.file_digest(
                        coordinate_image_file,
                        "sha256",
                    ).hexdigest()

            if result_path.is_symlink() or not result_path.is_file():
                raise OSError("本轮 result.mmd 不是普通文件，拒绝签署几何 manifest")
            manifest: dict[str, object] = {
                "schema_version": 6,
                "coordinate_space": coordinate_space,
                "image_size": [width, height],
                "input_sha256": input_sha256,
                "fingerprint": self._geometry_cache_fingerprint,
                "result_sha256": hashlib.sha256(
                    result_path.read_bytes(),
                ).hexdigest(),
                "coordinates": coordinates,
            }
            if coordinate_space == "derived":
                manifest["coordinate_image"] = image_path.name
                manifest["coordinate_image_sha256"] = (
                    coordinate_image_sha256
                )
            manifest_tmp.write_text(
                json.dumps(manifest, ensure_ascii=False),
                encoding="utf-8",
            )
            # manifest 是最后的 commit marker；只有它存在，主进程才会复用
            # result.mmd + coordinate_image.png 这一整组缓存。
            if coordinate_space == "derived":
                image_tmp.replace(image_path)
            manifest_tmp.replace(manifest_path)
        except Exception as exc:
            Worker._remove_coordinate_artifacts(ocr_dir)
            print(f"坐标真相源保存失败: {exc}", file=sys.stderr)
            return None

        geometry_path = (
            input_path.resolve(strict=True)
            if coordinate_space == "input"
            else image_path.resolve(strict=True)
        )
        return coordinate_space, geometry_path, (width, height)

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
        if src_md.is_symlink() or not src_md.is_file():
            raise FileNotFoundError(
                f"PaddleOCR 本轮未生成普通 Markdown 文件: {src_md.name}",
            )
        src_md.replace(dst_md)

        # 重命名图片目录 imgs/ → images/
        src_imgs = ocr_dir / "imgs"
        dst_imgs = ocr_dir / "images"
        image_count = 0

        if src_imgs.exists() or src_imgs.is_symlink():
            if src_imgs.is_symlink() or not src_imgs.is_dir():
                raise OSError("PaddleOCR imgs 产物不是普通目录")
            if dst_imgs.exists() or dst_imgs.is_symlink():
                if dst_imgs.is_symlink() or not dst_imgs.is_dir():
                    raise OSError("PaddleOCR images 产物不是普通目录")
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
            if dst_imgs.is_symlink() or (
                dst_imgs.exists() and not dst_imgs.is_dir()
            ):
                raise OSError("PaddleOCR images 产物不是普通目录")
            dst_imgs.mkdir(exist_ok=True)

        if dst_md.is_symlink() or not dst_md.is_file():
            raise OSError("本轮 result.mmd 不是普通文件")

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
        all_img_files: list[Path] = []
        for path in images_dir.iterdir():
            if path.is_symlink():
                raise OSError(f"PaddleOCR 图片产物不能是符号链接: {path.name}")
            if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            if not path.is_file():
                raise OSError(f"PaddleOCR 图片产物不是普通文件: {path.name}")
            all_img_files.append(path)
        all_img_files.sort()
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
        """按主进程同一 OpenCV 口径解码尺寸（含 EXIF Orientation）。"""
        try:
            import cv2
            import numpy as np
        except ImportError as exc:
            raise RuntimeError("读取 OCR 输入尺寸需要 OpenCV 与 NumPy") from exc
        try:
            encoded = np.frombuffer(image_path.read_bytes(), dtype=np.uint8)
            decoded = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        except (OSError, ValueError, cv2.error) as exc:
            raise RuntimeError(f"无法读取 OCR 输入尺寸: {image_path}") from exc
        if decoded is None:
            raise RuntimeError(f"无法解码 OCR 输入尺寸: {image_path}")
        return (int(decoded.shape[1]), int(decoded.shape[0]))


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
            doc_unwarping_raw = request.get(
                "paddle_use_doc_unwarping", False,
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
                paddle_use_doc_unwarping=(
                    doc_unwarping_raw
                    if isinstance(doc_unwarping_raw, bool)
                    else False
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
            include_quality_evidence_raw = request.get(
                "include_quality_evidence", False,
            )
            _send(
                worker.handle_ocr(
                    str(request.get("image_path", "")),
                    str(request.get("output_dir", "")),
                    min_image_size=min_img,
                    use_doc_unwarping=use_doc_unwarping,
                    include_quality_evidence=(
                        include_quality_evidence_raw
                        if isinstance(include_quality_evidence_raw, bool)
                        else False
                    ),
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
