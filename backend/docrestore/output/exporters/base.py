# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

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

"""导出器协议与公共工具（Epic D）。

导出在**下载环节**按需运行：输入是已落盘的 ``document.md`` + ``images/``，
输出对应格式文件（docx/pdf/...）。不进 pipeline，不碰任务配置。
详见 ``docs/zh/export-mode.md``。

所有导出器都是阻塞的子进程 / 库调用，由下载路由用 ``asyncio.to_thread`` 包裹后调用。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol, runtime_checkable

from docrestore.output.doc_meta_sidecar import INCOMPLETE_ENTITY_NOTICE
from docrestore.output.markdown_refs import markdown_blocks
from docrestore.output.ppt_layout import PPT_LAYOUT_FILENAME
from docrestore.output.renderer import published_images

try:
    import resource as _resource
except ImportError:  # pragma: no cover - 非 POSIX 平台
    _resource = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

#: 导出产物缓存目录名（落在每个 doc_dir 下，不进 asset 白名单、不裸打进 zip）
EXPORT_CACHE_DIRNAME = ".exports"
_BARE_CR = re.compile(rb"\r(?!\n)")

#: 导出子进程资源限额（POSIX）：墙钟超时为主，rlimit 为辅
_EXPORT_RLIMIT_CPU_SECONDS = 60
#: 单个产物大小上限（挡失控写盘；pandoc/weasyprint 正常产物远小于此）
_EXPORT_RLIMIT_FSIZE_BYTES = 256 * 1024 * 1024
#: 导出子进程墙钟超时
_EXPORT_TIMEOUT_SECONDS = 120


class ExportError(Exception):
    """导出相关异常基类。"""


class ExportToolUnavailable(ExportError):
    """外部导出依赖（pandoc / weasyprint）缺失 —— fail-closed。"""

    def __init__(self, tool: str) -> None:
        """记录缺失的工具名，供上层映射 503 + i18n params。"""
        super().__init__(f"导出依赖不可用: {tool}")
        self.tool = tool


class ExportFailed(ExportError):
    """导出过程失败（子进程非零退出 / 渲染异常）。"""

    def __init__(self, tool: str, fmt: str, reason: str) -> None:
        """携带工具名、格式与原因，供上层映射 500 + i18n params。"""
        super().__init__(f"导出失败[{fmt}/{tool}]: {reason}")
        self.tool = tool
        self.fmt = fmt
        self.reason = reason


@runtime_checkable
class Exporter(Protocol):
    """把 ``document.md`` (+``images/``) 导出为某格式的协议。

    实现类需提供：
    - ``suffix``：输出文件扩展名（不含点），如 ``"docx"`` / ``"pdf"``。
    - ``tool``：底层工具名（错误提示 / i18n params 用）。
    - ``ensure_available()``：依赖缺失时抛 :class:`ExportToolUnavailable`。
    - ``export()``：生成产物；失败抛 :class:`ExportFailed`。
    """

    #: 输出文件扩展名（不含点）
    suffix: str
    #: 底层工具名（错误提示用）
    tool: str

    def ensure_available(self) -> None:
        """依赖缺失时抛 :class:`ExportToolUnavailable`。"""
        ...

    def export(self, doc_md: Path, assets_dir: Path, out_path: Path) -> None:
        """从 ``doc_md`` (+``assets_dir``) 生成 ``out_path``。

        失败抛 :class:`ExportFailed`；依赖缺失抛 :class:`ExportToolUnavailable`。
        """
        ...


def _companions(
    directory: Path, fmt: str, published: frozenset[str] | None,
) -> Iterator[Path]:
    """同一套文件既参与摘要，也决定导出工具能在工作目录找到哪些附件。"""
    if published is None:
        paths = sorted((directory / "images").rglob("*"))
    else:
        paths = [directory / name for name in sorted(published)]
    if fmt == "pptx":
        paths.append(directory / PPT_LAYOUT_FILENAME)
    root = directory.resolve()
    for path in paths:
        if path.is_file() and path.resolve() == root / path.relative_to(directory):
            yield path


def export_content_hash(doc_md: Path, fmt: str = "") -> str:
    """含图导出逐文件校验本轮输入，正文相同也能识别同名换图和版面变动。"""
    data = doc_md.read_bytes()
    digest = hashlib.sha256(data)
    if fmt in ("pdf", "docx") and _BARE_CR.search(data):
        digest.update(b"\0pandoc-lines-v1\0")
    if fmt in ("pdf", "docx") and b"$$" in data:
        digest.update(b"\0display-math-v2\0")
    if fmt == "pptx":
        digest.update(b"\0markdown-slides-v2\0")
    if fmt == "xlsx" and any(c.encode() in data for c in "\x85\u2028\u2029"):
        digest.update(b"\0markdown-lines-v1\0")
    if fmt in ("pdf", "docx", "xlsx") and b"<table" in data.lower():
        digest.update(b"\0complete-table-v1\0")
    if fmt in ("pptx", "xlsx") and any(mark in data for mark in (b"$", rb"\(", rb"\[")):
        digest.update(b"\0math-literals-v1\0")
    if fmt in ("pptx", "xlsx") and INCOMPLETE_ENTITY_NOTICE.encode() in data:
        digest.update(b"\0entity-notice-v2\0")
    if fmt in ("pdf", "docx", "pptx"):
        directory = doc_md.parent
        published = published_images(directory, directory)
        digest.update(b"\0published\0" if published is not None else b"\0legacy\0")
        for path in _companions(directory, fmt, published):
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            with path.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
    return digest.hexdigest()[:16]


def pandoc_source(doc_md: Path, temporary: Path) -> Path:
    """在临时排版稿中隔开表格和后文，去掉会让 Pandoc 切断展示公式的空行。"""
    data = doc_md.read_bytes()
    # Pandoc 会直接丢弃单独的 CR，只在临时排版稿中按原行数换行。
    normalized = _BARE_CR.sub(b"\n", data)
    if normalized == data and b"$$" not in data and b"<table" not in data.lower():
        return doc_md
    source = normalized.decode("utf-8")
    parts: list[str] = []
    cursor = 0
    for start, end, token in markdown_blocks(source, {"math_flow", "html_block"}):
        block = source[start:end]
        if token.type == "html_block":
            if not token.meta.get("separate_after"):
                continue
            rendered = block + ("\r\n" if block.endswith("\r\n") else "\n")
        else:
            rendered = re.sub(r"(?m)^[ \t]*\r?\n", "", block)
        if rendered != block:
            parts.extend((source[cursor:start], rendered))
            cursor = end
    if not parts and normalized == data:
        return doc_md
    parts.append(source[cursor:])
    path = temporary / "typeset.md"
    path.write_bytes("".join(parts).encode("utf-8"))
    return path


@contextlib.contextmanager
def _export_source(
    doc_md: Path, assets_dir: Path, fmt: str,
) -> Iterator[tuple[Path, Path]]:
    """按清单准备相对引用。旧交付没有清单时沿用原来的资源目录。"""
    directory = doc_md.parent
    published = published_images(directory, directory)
    if published is None or fmt not in ("pdf", "docx", "pptx"):
        yield doc_md, assets_dir
        return
    with tempfile.TemporaryDirectory(prefix="docrestore-export-") as temporary:
        root = Path(temporary)
        (root / "images").mkdir()
        shutil.copyfile(doc_md, root / "document.md")
        for path in _companions(directory, fmt, published):
            shutil.copyfile(path, root / path.relative_to(directory))
        yield root / "document.md", root / "images"


def export_cache_path(doc_dir: Path, suffix: str, content_hash: str) -> Path:
    """按格式和内容复用缓存。XLSX 旧版缺脱敏提示或未识别含空白的结束标签。"""
    if suffix == "xlsx":
        content_hash = f"v3-{content_hash}"
    return doc_dir / EXPORT_CACHE_DIRNAME / f"{content_hash}.{suffix}"


def export_to_cache(
    exporter: Exporter,
    doc_md: Path,
    assets_dir: Path,
    cache: Path,
) -> None:
    """原子地把导出产物写入 ``cache``：先写同目录临时文件，再 ``os.replace`` 落位。

    解决并发下载竞态：缓存命中走 ``cache.is_file()`` 这条「存在即用」路径，若产物
    直接写最终路径，另一个并发请求可能读到尚未写完的半成品并打进 zip。临时文件
    与 ``cache`` 同目录（同一文件系统）保证 ``os.replace`` 是原子 rename；读者只会
    看到「不存在」或「完整产物」。重复导出（两请求都 miss）仍可能各跑一遍，但
    「最后写者胜」是原子的，两份都是完整产物，无损坏。

    任一步失败都清理临时文件并向上抛原异常（:class:`ExportFailed` /
    :class:`ExportToolUnavailable`），由调用方映射 HTTP 状态。
    """
    cache.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{cache.stem}.",
        suffix=f".{exporter.suffix}.tmp",
        dir=str(cache.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with _export_source(doc_md, assets_dir, exporter.suffix) as (body, images):
            exporter.export(body, images, tmp_path)
        os.replace(tmp_path, cache)
    finally:
        tmp_path.unlink(missing_ok=True)


def clear_export_caches(root: Path) -> int:
    """删除 ``root`` 子树下所有导出缓存目录（``.exports/``），返回删除的目录数。

    续跑（resume）复用同一 ``output_dir`` 时，``document.md`` 可能字节不变（LLM
    缓存命中产出相同字节）而附属输入（图片 / ``.ppt_layout.json``）已变；导出缓存键
    早期只取正文摘要，不能跨轮复用旧缓存。
    续跑前清空缓存即关闭该窗口（#3），下次下载按新产物重新导出。

    逐目录删除：良性 race（``FileNotFoundError``，遍历途中消失）静默；其它
    ``OSError``（如权限）记 warning——清理半途而废会让 #3 stale 窗口重新打开、
    用户下次下载拿到旧产物，不能静默 no-op。``removed`` 只计真正删成功的目录。
    """
    removed = 0
    try:
        cache_dirs = list(root.rglob(EXPORT_CACHE_DIRNAME))
    except OSError as exc:
        logger.warning("遍历导出缓存目录失败: %s: %s", root, exc)
        return removed
    for cache_dir in cache_dirs:
        if not cache_dir.is_dir():
            continue
        try:
            shutil.rmtree(cache_dir)
            removed += 1
        except FileNotFoundError:
            pass  # 遍历途中消失，良性 race
        except OSError as exc:
            logger.warning(
                "清理导出缓存失败（stale 窗口可能未关闭）: %s: %s",
                cache_dir, exc,
            )
    return removed


def resolve_tool(tool: str) -> str | None:
    """定位外部工具二进制（``shutil.which``）；不存在返回 ``None``。"""
    return shutil.which(tool)


def _export_preexec() -> None:  # pragma: no cover - 仅子进程 fork 后执行
    """导出子进程资源限额（仅 POSIX）：CPU + 产物大小，挡失控渲染。"""
    if _resource is None:
        return
    for res, limit in (
        (_resource.RLIMIT_CPU, _EXPORT_RLIMIT_CPU_SECONDS),
        (_resource.RLIMIT_FSIZE, _EXPORT_RLIMIT_FSIZE_BYTES),
    ):
        with contextlib.suppress(ValueError, OSError):
            _resource.setrlimit(res, (limit, limit))


def _kill_export_group(proc: subprocess.Popen[bytes]) -> None:
    """超时后强杀子进程组（POSIX），回退到只杀直接子进程。"""
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    proc.kill()


def run_export_command(
    cmd: list[str],
    *,
    cwd: Path,
    tool: str,
    fmt: str,
    timeout_s: int = _EXPORT_TIMEOUT_SECONDS,
) -> None:
    """运行外部导出命令（pandoc 等），fail-closed。

    复用项目子进程纪律：``start_new_session`` 独占进程组、POSIX rlimit 限额、
    ``communicate`` 墙钟超时、超时 ``killpg`` + 二次回收避免僵尸/孤儿。
    非零退出 / 超时 → :class:`ExportFailed`（带 stderr 摘要）；
    二进制在校验后被移走的竞态 → :class:`ExportToolUnavailable`。
    """
    try:
        with subprocess.Popen(  # noqa: S603 — cmd 由本模块固定构造，无 shell
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_export_preexec if os.name == "posix" else None,  # noqa: PLW1509
        ) as proc:
            try:
                _, stderr = proc.communicate(timeout=timeout_s)
            except subprocess.TimeoutExpired as exc:
                _kill_export_group(proc)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.communicate(timeout=10)
                raise ExportFailed(tool, fmt, f"超时 {timeout_s}s") from exc
            if proc.returncode != 0:
                detail = (stderr or b"").decode("utf-8", "replace").strip()
                raise ExportFailed(
                    tool, fmt, detail[:500] or f"exit {proc.returncode}",
                )
    except FileNotFoundError as exc:  # 二进制在 ensure_available 后被移走
        raise ExportToolUnavailable(tool) from exc
    except OSError as exc:
        raise ExportFailed(tool, fmt, str(exc)) from exc
