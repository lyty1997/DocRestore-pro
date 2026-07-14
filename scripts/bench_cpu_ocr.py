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

"""CPU-OCR 路线基准 —— issue #1 调研 spike。

对比路线 3（PP-StructureV3 CPU 版面/结构管线）与路线 4（PaddleOCR-VL CPU）在
纯 CPU 下的硬件成本、性能与输出质量。强制隐藏 GPU；用 ``--threads N`` 配合外层
``taskset -c 0-(N-1)`` 模拟低配机核数上限。

运行环境：``ppocr_client`` conda 环境（paddleocr 3.7 + paddle 3.3）。本脚本
**独立**，不 import docrestore 主包（该包未装进此环境）。

用法::

    P=/home/lyty/work/ai/env/anaconda3/envs/ppocr_client/bin/python
    # 路线 3（structure），8 核
    taskset -c 0-7 "$P" scripts/bench_cpu_ocr.py \\
        --route structure --threads 8 \\
        --images test_images/1.jpg test_images/2.jpg \\
        --output output/spike1/structure_8c
    # 路线 4（vl 本地 CPU）
    taskset -c 0-7 "$P" scripts/bench_cpu_ocr.py \\
        --route vl --threads 8 --images ... --output output/spike1/vl_8c
    # GPU VL 质量参照（不加 taskset，--device gpu）
    "$P" scripts/bench_cpu_ocr.py --route vl --device gpu --images ... \\
        --output output/spike1/vl_gpu_ref

产物::

    output_dir/summary.json         汇总指标（init/单页/批量耗时、RSS 峰值、质量）
    output_dir/pages/<stem>/        每页 markdown + 裁图 + res_*.json + quality.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

# 供报告标注：识别哪些质量标签来源，避免把"schema 没解析出来"冒充成"检出为 0"。
_LABEL_SOURCE_LAYOUT = "layout_det_res"
_LABEL_SOURCE_RECURSIVE = "recursive_scan"
_LABEL_SOURCE_NONE = "unrecognized_schema"

# markdown 质量正则（从产物 markdown 派生，不写死数据集关键字）。
# PP-StructureV3 的 save_to_markdown 用 HTML 语法：插图是 <img src="imgs/...">、
# 表格是内联 <table>、公式是行内单 $...$ LaTeX（非 $$ 块）——三者都不能只按
# markdown ![]() / $$ 语法匹配，否则会把真实保留的插图/公式漏计成 0。
_RE_MD_IMG = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_RE_HTML_IMG = re.compile(r"<img\s[^>]*src=", re.IGNORECASE)
_RE_HTML_TABLE = re.compile(r"<table[\s>]", re.IGNORECASE)
_RE_MD_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}.*\|", re.MULTILINE)
# 行内 $...$、块级 $$...$$、\(...\)、\[...\] 全部计入 LaTeX 数学存在性。
_RE_LATEX = re.compile(
    r"\$\$.+?\$\$|\$[^$\n]+?\$|\\\(.+?\\\)|\\\[.+?\\\]", re.DOTALL,
)


def force_cpu_env(threads: int) -> None:
    """在 import paddle 之前设置环境：隐藏 GPU、锁线程数、禁 mkldnn。

    必须在任何 paddle 相关 import 之前调用，否则线程/设备设置不生效。
    """
    import os

    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    # 部分 paddle 版本的 oneDNN executor 在 PIR 下会崩，CPU profile 一律禁用。
    os.environ["FLAGS_use_mkldnn"] = "0"
    os.environ["FLAGS_enable_mkldnn"] = "0"
    os.environ["FLAGS_use_onednn"] = "0"
    os.environ["OMP_NUM_THREADS"] = str(threads)
    os.environ["MKL_NUM_THREADS"] = str(threads)
    os.environ["OPENBLAS_NUM_THREADS"] = str(threads)


def read_proc_status_kb(key: str) -> int:
    """读取 /proc/self/status 的某项（kB）；读不到返回 0。"""
    try:
        text = Path("/proc/self/status").read_text(encoding="utf-8")
    except OSError:
        return 0
    for line in text.splitlines():
        if line.startswith(key + ":"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return 0


def peak_rss_mb() -> float:
    """进程生命周期 RSS 峰值（MiB），取 /proc VmHWM。"""
    return round(read_proc_status_kb("VmHWM") / 1024, 1)


def current_rss_mb() -> float:
    """当前 RSS（MiB），取 /proc VmRSS。"""
    return round(read_proc_status_kb("VmRSS") / 1024, 1)


def _collect_labels(node: object, out: dict[str, int]) -> None:
    """递归遍历 res.json，统计 label/type 字段出现次数（fallback 用）。"""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"label", "type", "cls_id_name"} and isinstance(
                value, str
            ):
                out[value] = out.get(value, 0) + 1
            else:
                _collect_labels(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_labels(item, out)


def extract_layout_labels(res_json: dict[str, Any]) -> tuple[dict[str, int], str]:
    """从单个 res.json 提取版面块标签计数 + 标签来源。

    优先读 PP-StructureV3 的 ``layout_det_res.boxes[].label``；识别不到再退回
    全树递归扫描；仍为空则标记 schema 未识别，供报告如实标注而非伪装成 0。
    """
    labels: dict[str, int] = {}
    res = res_json.get("res", res_json)
    layout = res.get("layout_det_res") if isinstance(res, dict) else None
    boxes = layout.get("boxes") if isinstance(layout, dict) else None
    if isinstance(boxes, list):
        for box in boxes:
            if isinstance(box, dict):
                label = box.get("label")
                if isinstance(label, str):
                    labels[label] = labels.get(label, 0) + 1
        if labels:
            return labels, _LABEL_SOURCE_LAYOUT

    _collect_labels(res_json, labels)
    if labels:
        return labels, _LABEL_SOURCE_RECURSIVE
    return labels, _LABEL_SOURCE_NONE


def scan_markdown_quality(page_dir: Path) -> dict[str, int]:
    """扫描页产物目录里所有 markdown，派生插图/表格/公式指标。"""
    img_refs = 0
    html_tables = 0
    md_tables = 0
    latex_spans = 0
    md_files = sorted(page_dir.rglob("*.md")) + sorted(page_dir.rglob("*.mmd"))
    for md in md_files:
        try:
            text = md.read_text(encoding="utf-8")
        except OSError:
            continue
        img_refs += len(_RE_MD_IMG.findall(text)) + len(
            _RE_HTML_IMG.findall(text),
        )
        html_tables += len(_RE_HTML_TABLE.findall(text))
        md_tables += len(_RE_MD_TABLE_SEP.findall(text))
        latex_spans += len(_RE_LATEX.findall(text))
    # 裁图统计排除本脚本降采样产生的 _work_ 输入图，只算 OCR 裁出的图块。
    cropped = [
        p for p in page_dir.rglob("*")
        if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
        and not p.name.startswith("_work_")
    ]
    return {
        "image_refs": img_refs,
        "html_tables": html_tables,
        "markdown_tables": md_tables,
        "latex_math_spans": latex_spans,
        "cropped_image_files": len(cropped),
    }


def _try_construct(cls: Any, rich: dict[str, Any], base: dict[str, Any]) -> Any:
    """先用完整 kwargs 构造；paddle 版本不认某个开关（TypeError）时退回 base。"""
    try:
        return cls(**rich)
    except TypeError as exc:
        print(f"  · 完整 kwargs 失败({exc})，退回基础 kwargs", flush=True)
        return cls(**base)


def _cpu_kwargs(device: str, threads: int) -> dict[str, Any]:
    """CPU 设备下必须显式禁 mkldnn：paddle 3.3 的 oneDNN executor 在 PIR 下
    对部分算子抛 ConvertPirAttribute2RuntimeAttribute NotImplementedError，
    只设环境变量不够，需构造器传 enable_mkldnn=False（经 **kwargs 转发）。"""
    if device != "cpu":
        return {}
    return {"enable_mkldnn": False, "cpu_threads": threads}


# 轻量模型集：复用现状 basic profile 已在用的 PP-OCRv6_medium（比 PP-StructureV3
# 默认的 server 版小一个数量级）+ 小号版面模型 PP-DocLayout-S。即"复用现有 PP-OCR
# + 加一个小版面检测"的架构——降 RSS/耗时的主杠杆，且无需额外下载。
_MOBILE_MODELS: dict[str, str] = {
    "layout_detection_model_name": "PP-DocLayout-S",
    "text_detection_model_name": "PP-OCRv6_medium_det",
    "text_recognition_model_name": "PP-OCRv6_medium_rec",
}


def build_pipeline(
    route: str,
    device: str,
    *,
    threads: int = 8,
    table: bool = True,
    formula: bool = True,
    chart: bool = False,
    mobile: bool = False,
    big_layout: bool = False,
) -> Any:
    """按路线构造 paddle 管线；device 为 ``cpu`` / ``gpu``。

    structure 路线的表格/公式/图表识别子模块可分别开关：图表识别
    （PP-Chart2Table 生成式）在 CPU 上极慢且模型较大，默认关闭，只保留
    layout 检测对 figure/chart 区域的标注（用于裁剪），可用 ``chart=True``
    单独测其成本。``mobile=True`` 把版面/文本检测/识别换成 mobile 版，压 RSS。
    """
    cpu = _cpu_kwargs(device, threads)
    if route == "structure":
        from paddleocr import PPStructureV3

        models = dict(_MOBILE_MODELS) if mobile else {}
        if big_layout:
            # 保留默认大版面模型（PP-DocLayout_plus-L，高召回），只换轻量 OCR。
            models.pop("layout_detection_model_name", None)
        base: dict[str, Any] = {"device": device, **cpu, **models}
        rich: dict[str, Any] = {
            "device": device,
            "use_table_recognition": table,
            "use_formula_recognition": formula,
            "use_chart_recognition": chart,
            **cpu,
            **models,
        }
        return _try_construct(PPStructureV3, rich, base)
    if route == "vl":
        from paddleocr import PaddleOCRVL

        vl_base: dict[str, Any] = {"pipeline_version": "v1.6"}
        vl_rich: dict[str, Any] = {
            "pipeline_version": "v1.6", "device": device, **cpu,
        }
        return _try_construct(PaddleOCRVL, vl_rich, vl_base)
    if route == "basic":
        from paddleocr import PaddleOCR

        basic_base: dict[str, Any] = {
            "use_doc_orientation_classify": False,
            "use_doc_unwarping": False,
            "use_textline_orientation": False,
            "device": device,
            **cpu,
        }
        return _try_construct(PaddleOCR, dict(basic_base), basic_base)
    msg = f"未知 route: {route}"
    raise ValueError(msg)


def _res_to_json(res: Any) -> dict[str, Any]:
    """兼容 res.json 为属性或方法两种形态，取不到返回空 dict。"""
    raw = getattr(res, "json", None)
    if callable(raw):
        try:
            raw = raw()
        except Exception as exc:  # noqa: BLE001 — 第三方结果对象，形态不定
            print(f"  · res.json() 调用失败: {exc}", flush=True)
            return {}
    if isinstance(raw, dict):
        return raw
    return {}


def _prepare_input(image_path: Path, page_dir: Path, max_side: int) -> tuple[
    str, list[int], list[int],
]:
    """按 max_side 降采样长边（0=原生），返回 (实际预测路径, 原生wh, 工作wh)。

    降采样只对位图；PDF 直接交给 paddle（其内部按页处理），工作分辨率记为空。
    """
    if image_path.suffix.lower() == ".pdf":
        return str(image_path), [], []
    from PIL import Image

    with Image.open(image_path) as img:
        native = [img.width, img.height]
        if max_side <= 0 or max(img.width, img.height) <= max_side:
            return str(image_path), native, native
        scale = max_side / max(img.width, img.height)
        work_w, work_h = int(img.width * scale), int(img.height * scale)
        resized = img.convert("RGB").resize((work_w, work_h))
        work_path = page_dir / f"_work_{image_path.stem}.jpg"
        resized.save(work_path, quality=95)
    return str(work_path), native, [work_w, work_h]


def run_page(
    pipeline: Any, image_path: Path, page_dir: Path, max_side: int = 0,
) -> dict[str, Any]:
    """对单图预测 + 落盘 markdown/json + 提取质量指标，返回本页记录。"""
    page_dir.mkdir(parents=True, exist_ok=True)
    predict_path, native_wh, work_wh = _prepare_input(
        image_path, page_dir, max_side,
    )
    t0 = time.perf_counter()
    results = list(pipeline.predict(predict_path))
    elapsed = round(time.perf_counter() - t0, 3)

    labels: dict[str, int] = {}
    label_source = _LABEL_SOURCE_NONE
    for idx, res in enumerate(results):
        for saver in ("save_to_markdown", "save_to_json"):
            fn = getattr(res, saver, None)
            if callable(fn):
                try:
                    fn(save_path=str(page_dir))
                except Exception as exc:  # noqa: BLE001 — 落盘尽力而为
                    print(f"  · {saver} 失败: {exc}", flush=True)
        res_json = _res_to_json(res)
        if res_json:
            (page_dir / f"res_{idx}.json").write_text(
                json.dumps(res_json, ensure_ascii=False, default=str),
                encoding="utf-8",
            )
            page_labels, src = extract_layout_labels(res_json)
            for key, val in page_labels.items():
                labels[key] = labels.get(key, 0) + val
            if src != _LABEL_SOURCE_NONE:
                label_source = src

    quality = scan_markdown_quality(page_dir)
    return {
        "image": image_path.name,
        "native_wh": native_wh,
        "work_wh": work_wh,
        "predict_elapsed_s": elapsed,
        "result_count": len(results),
        "layout_labels": labels,
        "label_source": label_source,
        "rss_after_mb": current_rss_mb(),
        **quality,
    }


def main() -> None:
    """CLI 入口。"""
    parser = argparse.ArgumentParser(description="CPU-OCR 路线基准 (issue #1)")
    parser.add_argument(
        "--route", required=True, choices=["structure", "vl", "basic"],
    )
    parser.add_argument("--device", default="cpu", choices=["cpu", "gpu"])
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--images", nargs="*", default=[])
    parser.add_argument("--image-dir", default="")
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--warmup", action="store_true",
        help="首页作预热单独计时，避免懒加载污染均值",
    )
    parser.add_argument(
        "--table", action=argparse.BooleanOptionalAction, default=True,
        help="structure 路线是否开启表格识别（默认开）",
    )
    parser.add_argument(
        "--formula", action=argparse.BooleanOptionalAction, default=True,
        help="structure 路线是否开启公式识别（默认开）",
    )
    parser.add_argument(
        "--chart", action="store_true",
        help="structure 路线开启图表识别（PP-Chart2Table，CPU 极慢，默认关）",
    )
    parser.add_argument(
        "--max-side", type=int, default=0,
        help="降采样长边到该像素（0=原生）；统一工作分辨率便于跨图公平对比",
    )
    parser.add_argument(
        "--mobile", action="store_true",
        help="structure 路线换 mobile 版版面/OCR 模型（压 RSS 与耗时）",
    )
    parser.add_argument(
        "--big-layout", action="store_true",
        help="与 --mobile 合用：只换轻量 OCR，保留默认大版面模型（高召回）",
    )
    args = parser.parse_args()

    images: list[Path] = [Path(p) for p in args.images]
    if args.image_dir:
        for pat in ("*.jpg", "*.JPG", "*.jpeg", "*.png", "*.pdf"):
            images.extend(sorted(Path(args.image_dir).glob(pat)))
    images = [p for p in images if p.exists()]
    if not images:
        print("无有效样张，退出", file=sys.stderr)
        raise SystemExit(2)

    if args.device == "cpu":
        force_cpu_env(args.threads)

    import paddle

    out_dir = Path(args.output)
    (out_dir / "pages").mkdir(parents=True, exist_ok=True)

    print(f"[{args.route}/{args.device}/{args.threads}t] 构造管线…", flush=True)
    t_init = time.perf_counter()
    pipeline = build_pipeline(
        args.route, args.device, threads=args.threads,
        table=args.table, formula=args.formula, chart=args.chart,
        mobile=args.mobile, big_layout=args.big_layout,
    )
    init_elapsed = round(time.perf_counter() - t_init, 3)
    paddle_device = str(paddle.get_device())
    print(
        f"  init={init_elapsed}s paddle_device={paddle_device} "
        f"rss={current_rss_mb()}MiB",
        flush=True,
    )

    warmup_rec: dict[str, Any] | None = None
    todo = list(images)
    if args.warmup and todo:
        first = todo[0]
        print(f"  warmup: {first.name}", flush=True)
        warmup_rec = run_page(
            pipeline, first, out_dir / "pages" / f"_warmup_{first.stem}",
            args.max_side,
        )
        print(f"    warmup={warmup_rec['predict_elapsed_s']}s", flush=True)

    pages: list[dict[str, Any]] = []
    for img in todo:
        print(f"  page: {img.name}", flush=True)
        rec = run_page(pipeline, img, out_dir / "pages" / img.stem, args.max_side)
        pages.append(rec)
        print(
            f"    {rec['predict_elapsed_s']}s labels={rec['layout_labels']} "
            f"imgs={rec['image_refs']} tbl={rec['html_tables']}"
            f"+{rec['markdown_tables']} latex={rec['latex_math_spans']}",
            flush=True,
        )

    per_page = [p["predict_elapsed_s"] for p in pages]
    warmed = per_page[1:] if len(per_page) > 1 else per_page
    summary: dict[str, Any] = {
        "route": args.route,
        "device": args.device,
        "requested_threads": args.threads,
        "modules": {
            "table": bool(args.table),
            "formula": bool(args.formula),
            "chart": bool(args.chart),
            "mobile": bool(args.mobile),
            "big_layout": bool(args.big_layout),
        } if args.route == "structure" else None,
        "paddle_device": paddle_device,
        "gpu_hidden": args.device == "cpu",
        "max_side": args.max_side,
        "image_count": len(images),
        "init_elapsed_s": init_elapsed,
        "per_page_elapsed_s": per_page,
        "first_page_s": per_page[0] if per_page else None,
        "warmed_mean_s": round(sum(warmed) / len(warmed), 3) if warmed else None,
        "batch5_s": round(sum(per_page[:5]), 3),
        "peak_rss_mb": peak_rss_mb(),
        "warmup": warmup_rec,
        "pages": pages,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"完成：init={init_elapsed}s warmed_mean={summary['warmed_mean_s']}s "
        f"peak_rss={summary['peak_rss_mb']}MiB → {out_dir}/summary.json",
        flush=True,
    )
    if hasattr(pipeline, "close"):
        try:
            pipeline.close()
        except Exception as exc:  # noqa: BLE001 — 关闭尽力而为
            print(f"pipeline.close 失败: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
