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

"""DeepSeek-OCR-2 引擎实现（subprocess 调用独立 conda 环境）

通过 JSON Lines 协议与 scripts/deepseek_ocr_worker.py 通信，
实现环境隔离（DeepSeek-OCR-2 与 PaddleOCR 的依赖不兼容）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from docrestore.models import PageOCR, Region
from docrestore.ocr.base import (
    OCRInputMismatch,
    OCR_RESULT_FILENAME,
    ProgressFn,
    WorkerBackedOCREngine,
)
from docrestore.ocr.crops import valid_crops, worker_crops
from docrestore.utils.async_lifecycle import finish_before_cancel

logger = logging.getLogger(__name__)
_CACHE_NAME = ".deepseek-cache.json"


class _CachedRegion(BaseModel):
    bbox: tuple[int, int, int, int]
    label: str
    crop: str | None


class _PageCache(BaseModel):
    input_sha256: str
    result_sha256: str
    fingerprint: str
    image_size: tuple[int, int]
    has_eos: bool
    regions: list[_CachedRegion]
    crop_sha256: dict[str, str]


def _input_digest(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        # 保留 worker 的输入错误处理，不能凭不可读的文件命中或发布缓存。
        return None


def _lookup(
    image: Path, directory: Path, fingerprint: str,
) -> tuple[str | None, PageOCR | None]:
    source = _input_digest(image)
    marker, result = directory / _CACHE_NAME, directory / OCR_RESULT_FILENAME
    if (source is None or directory.is_symlink() or marker.is_symlink()
            or result.is_symlink() or not marker.is_file() or not result.is_file()):
        return source, None
    try:
        record = _PageCache.model_validate_json(marker.read_bytes(), strict=True)
        if record.input_sha256 == source and record.fingerprint == fingerprint:
            body = result.read_bytes()
            if (body.strip()
                    and hashlib.sha256(body).hexdigest() == record.result_sha256
                    and all(r.crop is None or r.crop in record.crop_sha256
                            for r in record.regions)
                    and valid_crops(directory, body.decode(), record.crop_sha256)):
                return source, PageOCR(
                    image_path=image, image_size=record.image_size,
                    output_dir=directory,
                    raw_text=body.decode(), has_eos=record.has_eos,
                    ocr_input_sha256=source,
                    crop_sha256=record.crop_sha256,
                    regions=[
                        Region(r.bbox, r.label, directory / r.crop if r.crop else None)
                        for r in record.regions
                    ],
                )
    except (ValueError, OSError):
        logger.warning("DeepSeek OCR 缓存不可读，将重新识别")
    return source, None


def _commit_cache(page: PageOCR, source: str | None, fingerprint: str) -> None:
    """只为本轮推理的输入和响应签发记录，不能把旧磁盘正文登记为本轮结果。"""
    if (source is None or page.ocr_input_sha256 != source
            or source != _input_digest(page.image_path)):
        raise RuntimeError("DeepSeek OCR 输入在识别期间不可用或发生变化")
    directory = page.output_dir
    if directory is None or directory.is_symlink() or not page.raw_text.strip():
        return
    crops = page.crop_sha256 or {}
    if not valid_crops(directory, page.raw_text, crops):
        logger.warning("DeepSeek OCR 本轮裁图不完整，不复用本页缓存")
        return
    regions = [
        _CachedRegion(
            bbox=r.bbox, label=r.label,
            crop=(r.cropped_path.relative_to(directory).as_posix()
                  if r.cropped_path else None),
        )
        for r in page.regions
    ]
    record = _PageCache(
        input_sha256=source,
        result_sha256=hashlib.sha256(page.raw_text.encode()).hexdigest(),
        fingerprint=fingerprint, image_size=page.image_size, has_eos=page.has_eos,
        regions=regions, crop_sha256=crops,
    )
    try:
        fd, name = tempfile.mkstemp(dir=directory, prefix=".deepseek-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(record.model_dump_json().encode())
            os.replace(name, directory / _CACHE_NAME)
        finally:
            Path(name).unlink(missing_ok=True)
    except OSError:
        logger.warning("DeepSeek OCR 缓存清单写入失败，本轮使用推理结果")


class _OOMError(RuntimeError):
    """Worker 侧显存不足 —— 触发 batch_size 降级重试。"""


def _extract_stderr_message(line: str) -> str | None:
    """从 worker stderr 行中提取用户可读的进度信息。

    返回 None 表示该行不值得展示给用户。
    模式与 EngineManager._extract_stderr_message 对齐（vLLM 通用）。
    """
    # 模型权重加载进度：Loading safetensors checkpoint shards:  50% ...
    m = re.search(r"Loading.*shards:\s+(\d+%)", line)
    if m:
        return f"加载模型权重... {m.group(1)}"

    # 使用缓存模型
    if "Using cached" in line or "already exist" in line:
        return "模型文件已缓存，跳过下载"

    # 网络检查
    if "Checking connectivity" in line:
        return "检查模型源连通性..."

    # vLLM 引擎初始化
    if "EngineCore" in line and "pid=" in line:
        return "vLLM 推理引擎初始化中..."

    # vLLM GPU 显存分配
    if "gpu_memory_utilization" in line or "GPU blocks" in line:
        return "GPU 显存分配中..."

    # 模型下载进度
    m = re.search(r"Downloading.*?(\d+%)", line)
    if m:
        return f"下载模型文件... {m.group(1)}"

    # worker 自身日志：初始化阶段
    if "创建 vLLM 引擎" in line or "Creating engine" in line:
        return "创建 vLLM 推理引擎..."

    if "初始化完成" in line or "initialized" in line.lower():
        return "模型加载完成"

    return None


class DeepSeekOCR2Engine(WorkerBackedOCREngine):
    """DeepSeek-OCR-2 引擎（通过 subprocess 调用独立 conda 环境）"""

    engine_name = "DeepSeek-OCR-2"
    worker_script_path = "scripts/deepseek_ocr_worker.py"

    # ── 基类钩子实现 ──────────────────────────────────────

    def _get_python_path(self) -> str:
        return self._config.deepseek_python

    def _get_timeout(self) -> int:
        return self._config.deepseek_ocr_timeout

    def _resolve_worker_script(self) -> str:
        return (
            self._config.deepseek_worker_script
            or self.worker_script_path
        )

    def _build_subprocess_env(self) -> dict[str, str]:
        env = {**os.environ}
        env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        # gpu_id 通常由 engine_manager.ensure() 落地；pipeline 直接调 create_engine
        # 时可能仍是 None，此处兜底调 pick_best_gpu。
        from docrestore.ocr.gpu_detect import pick_best_gpu
        gpu_id = self._config.gpu_id or pick_best_gpu() or "0"
        env["CUDA_VISIBLE_DEVICES"] = gpu_id
        logger.info("DeepSeek worker GPU: %s", gpu_id)
        return env

    def _isolate_process_group(self) -> bool:
        # worker 内的 vLLM 会 fork 子进程，必须独占进程组才能整树终止
        return True

    def _build_init_cmd(self) -> dict[str, object]:
        cmd: dict[str, object] = {
            "cmd": "initialize",
            "model_path": self._config.model_path,
            "gpu_memory_utilization": self._config.gpu_memory_utilization,
            "max_model_len": self._config.max_model_len,
            "max_tokens": self._config.max_tokens,
            "base_size": self._config.base_size,
            "crop_size": self._config.crop_size,
            "min_crops": self._config.min_crops,
            "max_crops": self._config.max_crops,
            "ngram_size": self._config.ngram_size,
            "ngram_window_size": self._config.ngram_window_size,
            "ngram_whitelist_token_ids": sorted(
                self._config.ngram_whitelist_token_ids,
            ),
            "normalize_mean": list(self._config.normalize_mean),
            "normalize_std": list(self._config.normalize_std),
            "prompt": self._config.prompt,
            # 两引擎共有的 vLLM 优化参数透传（None 时 worker 不覆盖默认值）
            "vllm_enforce_eager": self._config.vllm_enforce_eager,
            "vllm_block_size": self._config.vllm_block_size,
            "vllm_swap_space_gb": self._config.vllm_swap_space_gb,
            "vllm_disable_mm_preprocessor_cache": (
                self._config.vllm_disable_mm_preprocessor_cache
            ),
            "vllm_disable_log_stats": self._config.vllm_disable_log_stats,
            # GPU 监控配置（worker 内后台 task）
            "gpu_monitor_enable": self._config.gpu_monitor_enable,
            "gpu_monitor_interval_s": self._config.gpu_monitor_interval_s,
            "gpu_memory_safety_margin_mib": (
                self._config.gpu_memory_safety_margin_mib
            ),
            "vendor_code_dir": self._config.deepseek_vendor_path,
            "control_package_path": (
                self._config.deepseek_control_package_path
            ),
            "production_runtime": self._config.production_runtime,
        }
        return cmd

    async def _send_init_command(
        self,
        init_cmd: dict[str, object],
        on_progress: ProgressFn | None,
    ) -> dict[str, object]:
        """init 期间经基类 stderr drain 的逐行 hook 推送进度（vLLM 加载耗时长）。

        历史 bug：另起协程 readline 同一 ``process.stderr``，与基类 stderr drain
        并发读 → ``StreamReader`` 抛 RuntimeError，init 进度静默失效（且潜在 drain
        死亡 → stderr pipe 写满挂死）。改为复用 drain 这唯一读者：装一个逐行 hook
        解析进度，init 结束（成功/异常/取消）即在 finally 摘除。
        """
        def _on_line(line: str) -> None:
            if on_progress is None:
                return
            msg = _extract_stderr_message(line)
            if msg is not None:
                on_progress(msg)

        self._stderr_line_hook = _on_line
        try:
            return await self._send_command(init_cmd)
        finally:
            self._stderr_line_hook = None

    # worker 终止（整组 SIGTERM → grace → SIGKILL，清理 vLLM 子进程）由基类经
    # ProcessSupervisor 统一处理，本类只需上面的 _isolate_process_group 声明。

    # _read_response：跳过 worker stdout 混入的 vLLM/transformers 日志，
    # 已上提到 ``base.WorkerBackedOCREngine._read_response``，DeepSeek 与
    # PaddleOCR 共用同一套兜底（2026-04-27）。

    # ── OCR 主流程 ────────────────────────────────────────

    def _cache_fingerprint(self) -> str:
        config = self._build_init_cmd()
        config.update(
            worker_input="sha256",
            enable_column_filter=self._config.enable_column_filter,
            column_filter_min_sidebar=self._config.column_filter_min_sidebar,
        )
        return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()

    async def ocr(
        self, image_path: Path, output_dir: Path
    ) -> PageOCR:
        """单张 OCR，结果写入 output_dir/{stem}_OCR/"""
        await self._resync_if_needed()

        ocr_dir = output_dir / f"{image_path.stem}_OCR"
        fingerprint = self._cache_fingerprint()
        source, cached = await asyncio.to_thread(
            _lookup, image_path, ocr_dir, fingerprint,
        )
        if cached is not None:
            return cached

        resp = await self._send_command({
            "cmd": "ocr",
            "image_path": str(image_path),
            "output_dir": str(output_dir),
            "enable_column_filter": self._config.enable_column_filter,
            "column_filter_min_sidebar": self._config.column_filter_min_sidebar,
        })

        if not resp.get("ok"):
            error = str(resp.get("error", "未知错误"))
            if self._is_oom_error(error):
                raise _OOMError(self._worker_failure(
                    "OCR_WORKER_OOM",
                    error,
                    development_prefix="DeepSeek-OCR-2 显存不足",
                ))
            msg = self._worker_failure(
                "OCR_WORKER_REQUEST_FAILED",
                error,
                development_prefix="DeepSeek-OCR-2 处理失败",
            )
            raise RuntimeError(msg)

        page = self._parse_single_result(resp, image_path, ocr_dir)
        await finish_before_cancel(asyncio.to_thread(
            _commit_cache, page, source, fingerprint,
        ))
        return page

    async def ocr_batch(
        self,
        image_paths: list[Path],
        output_dir: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[PageOCR]:
        """批量 OCR：一次向 worker 提交 N 张图，worker 内并发处理。

        - batch_size < 2 时回退基类逐张实现（保留对照路径）。
        - 实际输入、参数和正文均可核实时才跳过 worker。
        - OOM 时按 batch_size 对半降级重试，单图仍 OOM 才抛 RuntimeError。
        """
        await self._resync_if_needed()

        batch_size = max(1, self._config.ocr_batch_size)
        if batch_size < 2:
            return await super().ocr_batch(
                image_paths, output_dir, on_progress,
            )

        total = len(image_paths)
        results: dict[Path, PageOCR] = {}
        pending: list[Path] = []
        sources: dict[Path, str | None] = {}
        fingerprint = self._cache_fingerprint()

        completed = 0
        for path in image_paths:
            ocr_dir = output_dir / f"{path.stem}_OCR"
            source, cached = await asyncio.to_thread(
                _lookup, path, ocr_dir, fingerprint,
            )
            if cached is not None:
                results[path] = cached
                completed += 1
                if on_progress is not None:
                    on_progress(completed, total)
            else:
                pending.append(path)
                sources[path] = source

        if pending:
            processed = await self._send_ocr_batch_with_oom_retry(
                pending, output_dir, batch_size,
                on_progress, completed, total,
            )
            for path, page in processed.items():
                await finish_before_cancel(asyncio.to_thread(
                    _commit_cache, page, sources[path], fingerprint,
                ))
            results.update(processed)

        # 不静默丢页：每张输入图都必须有结果，否则返回的页列比输入短、下游索引
        # 错位。缺失即抛（_send_ocr_batch_all 已逐 chunk 校验，这里是兜底防线）。
        missing = [p for p in image_paths if p not in results]
        if missing:
            names = ", ".join(p.name for p in missing[:5])
            msg = self._worker_failure(
                "OCR_WORKER_BATCH_INCOMPLETE",
                f"missing_count={len(missing)}; names={names}",
                development_prefix=(
                    f"{self.engine_name} 批量 OCR 缺失 {len(missing)} 页"
                ),
            )
            raise RuntimeError(msg)
        return [results[p] for p in image_paths]

    async def _send_ocr_batch_with_oom_retry(
        self,
        pending: list[Path],
        output_dir: Path,
        batch_size: int,
        on_progress: Callable[[int, int], None] | None,
        already_done: int,
        total: int,
    ) -> dict[Path, PageOCR]:
        """按 batch_size 分块发送；遇 OOM 对半降级，不再回升避免震荡。"""
        results: dict[Path, PageOCR] = {}
        i = 0
        current_size = max(1, batch_size)
        completed = already_done
        while i < len(pending):
            chunk = pending[i : i + current_size]
            try:
                chunk_results = await self._send_ocr_batch_all(
                    chunk, output_dir,
                )
            except _OOMError as exc:
                if current_size == 1:
                    msg = self._worker_failure(
                        "OCR_WORKER_OOM",
                        exc,
                        development_prefix="DeepSeek-OCR-2 单图 OCR 显存不足",
                    )
                    raise RuntimeError(msg) from exc
                new_size = max(1, current_size // 2)
                logger.warning(
                    "DeepSeek-OCR-2 batch OOM，降级 %d → %d",
                    current_size, new_size,
                )
                current_size = new_size
                continue

            results.update(chunk_results)
            i += len(chunk)
            completed += len(chunk)
            if on_progress is not None:
                on_progress(completed, total)

        return results

    async def _send_ocr_batch_all(
        self,
        chunk: list[Path],
        output_dir: Path,
    ) -> dict[Path, PageOCR]:
        """发送单个 chunk 并解析 worker 的 batch 响应。"""
        resp = await self._send_command({
            "cmd": "ocr_batch",
            "image_paths": [str(p) for p in chunk],
            "output_dir": str(output_dir),
            "enable_column_filter": self._config.enable_column_filter,
            "column_filter_min_sidebar": self._config.column_filter_min_sidebar,
        })

        if not resp.get("ok"):
            error = str(resp.get("error", "未知错误"))
            if self._is_oom_error(error):
                raise _OOMError(self._worker_failure(
                    "OCR_WORKER_OOM",
                    error,
                    development_prefix="DeepSeek-OCR-2 显存不足",
                ))
            msg = self._worker_failure(
                "OCR_WORKER_BATCH_FAILED",
                error,
                development_prefix="DeepSeek-OCR-2 batch 处理失败",
            )
            raise RuntimeError(msg)

        items_raw = resp.get("results", [])
        if not isinstance(items_raw, list):
            msg = (
                "DeepSeek-OCR-2 batch 返回 results 非列表: "
                f"{type(items_raw).__name__}"
            )
            raise RuntimeError(msg)

        if len(items_raw) != len(chunk):
            raise RuntimeError(self._worker_failure(
                "OCR_WORKER_BATCH_INCOMPLETE",
                f"returned={len(items_raw)}; requested={len(chunk)}",
                development_prefix="DeepSeek-OCR-2 worker 响应与请求页数不一致",
            ))
        results: dict[Path, PageOCR] = {}
        for idx, item in enumerate(items_raw):
            if not isinstance(item, dict):
                continue
            image_path = chunk[idx]

            if not item.get("ok"):
                error = str(item.get("error", "未知错误"))
                if self._is_oom_error(error):
                    raise _OOMError(self._worker_failure(
                        "OCR_WORKER_OOM",
                        error,
                        development_prefix="DeepSeek-OCR-2 显存不足",
                    ))
                detail = f"{image_path.name}\0{error}"
                msg = self._worker_failure(
                    "OCR_WORKER_BATCH_ITEM_FAILED",
                    detail,
                    development_prefix=(
                        f"DeepSeek-OCR-2 处理 {image_path.name} 失败"
                    ),
                )
                raise RuntimeError(msg)

            ocr_dir = output_dir / f"{image_path.stem}_OCR"
            results[image_path] = self._parse_single_result(
                item, image_path, ocr_dir,
            )

        # 非字典项或重复路径也会造成丢页。
        if len(results) != len(chunk):
            missing = [p.name for p in chunk if p not in results]
            detail = (
                f"returned={len(results)}; requested={len(chunk)}; "
                f"missing={missing[:5]}"
            )
            msg = self._worker_failure(
                "OCR_WORKER_BATCH_INCOMPLETE",
                detail,
                development_prefix=(
                    f"DeepSeek-OCR-2 batch 返回 {len(results)}/{len(chunk)} 页，"
                    f"缺失 {missing[:5]}：worker 响应与请求页数不一致"
                ),
            )
            raise RuntimeError(msg)

        return results

    async def reocr_page(
        self, image_path: Path, *, expected_sha256: str | None = None,
    ) -> str:
        """对整页图片重新 OCR，返回清洗后的 markdown（gap fill 用）。"""
        await self._resync_if_needed()

        resp = await self._send_command({
            "cmd": "reocr_page",
            "image_path": str(image_path),
            "enable_column_filter": self._config.enable_column_filter,
            "column_filter_min_sidebar": self._config.column_filter_min_sidebar,
        })

        if not resp.get("ok"):
            error = resp.get("error", "未知错误")
            msg = self._worker_failure(
                "OCR_WORKER_REOCR_FAILED",
                error,
                development_prefix="DeepSeek-OCR-2 reocr_page 失败",
            )
            raise RuntimeError(msg)

        if expected_sha256 is not None and resp.get("input_sha256") != expected_sha256:
            raise OCRInputMismatch("缺口重识别与首遍输入不一致")
        return str(resp.get("raw_text", ""))

    def _parse_single_result(
        self,
        item: dict[str, object],
        image_path: Path,
        ocr_dir: Path,
    ) -> PageOCR:
        """从 worker 单张/批响应项构造 PageOCR（ocr/ocr_batch 共用）。"""
        raw_text = item.get("raw_text")
        source = item.get("input_sha256")
        if (item.get("image_path") != str(image_path)
                or item.get("ocr_dir") != str(ocr_dir)
                or not isinstance(raw_text, str) or not isinstance(source, str)):
            raise RuntimeError("DeepSeek OCR 响应与请求输入不匹配")
        image_size_raw = item.get("image_size", [0, 0])
        if not isinstance(image_size_raw, list) or len(image_size_raw) < 2:
            image_size_raw = [0, 0]
        image_size: tuple[int, int] = (
            int(image_size_raw[0]),
            int(image_size_raw[1]),
        )
        has_eos = bool(item.get("has_eos", True))
        regions = self._parse_regions(item.get("regions", []), ocr_dir)

        return PageOCR(
            image_path=image_path,
            image_size=image_size,
            raw_text=raw_text,
            regions=regions,
            crop_sha256=worker_crops(item.get("crop_sha256")),
            output_dir=ocr_dir,
            ocr_input_sha256=source,
            has_eos=has_eos,
        )

    @staticmethod
    def _is_oom_error(err: str) -> bool:
        """判定错误字符串是否为 CUDA OOM（触发 batch 降级重试）。"""
        low = err.lower()
        return (
            "out of memory" in low
            or "cuda out of memory" in low
            or "oom" in low
        )

    @staticmethod
    def _parse_regions(
        regions_data: object,
        ocr_dir: Path,
    ) -> list[Region]:
        """将 worker 返回的 regions JSON 转换为 Region 列表。"""
        if not isinstance(regions_data, list):
            return []

        regions: list[Region] = []
        for item in regions_data:
            if not isinstance(item, dict):
                continue
            bbox_raw = item.get("bbox", [0, 0, 0, 0])
            if not isinstance(bbox_raw, list) or len(bbox_raw) != 4:
                continue
            bbox = (
                int(bbox_raw[0]), int(bbox_raw[1]),
                int(bbox_raw[2]), int(bbox_raw[3]),
            )
            label = str(item.get("label", ""))
            cropped_path_str = item.get("cropped_path")
            cropped_path: Path | None = None
            if cropped_path_str is not None:
                cropped_path = ocr_dir / str(cropped_path_str)

            regions.append(Region(
                bbox=bbox,
                label=label,
                cropped_path=cropped_path,
            ))

        return regions
