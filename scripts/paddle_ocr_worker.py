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
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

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
import importlib.metadata
import json
import os
import re
import shutil
import stat
import struct
import sys
import sysconfig
from copy import copy
from html.parser import HTMLParser
from pathlib import Path
from pathlib import PurePosixPath
from typing import Protocol, cast
from uuid import uuid4

import yaml  # type: ignore[import-untyped]
from packaging.version import InvalidVersion, Version

# 禁用 PaddleOCR 的模型源连接检查，加速启动
os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"


# 独立客户端无法导入控制进程。与 output.markdown_refs 的定界符做跨进程对照。
_MATH = re.compile(
    r"(?P<display>\$\$(?:[^$\\]++|\\[\s\S]|\$(?!\$))++\$\$"
    r"|\\\[(?:[^\\]++|\\[^\[\]])++\\\])"
    r"|(?P<inline>\$(?![\s$])(?:[^$\\\r\n]++|\\[^\r\n]"
    r"|(?:\r\n?+|\n)(?![ \t]*[\r\n]))++(?<!\s)\$(?!\d)"
    r"|\\\((?:[^\\]++|\\[^()])++\\\))", re.ASCII,
)


class _TableEnd(HTMLParser):
    """独立部署时与成稿端采用相同的外层表格边界，忽略标签属性和字面量。"""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.finished = False
        self.literal: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag in {"code", "pre", "textarea", "template", "title", "script", "style"}:
            self.literal.append(tag)
        elif tag == "table" and not self.literal:
            self.depth += 1

    def handle_endtag(self, tag: str) -> None:
        if self.literal:
            if tag == self.literal[-1]:
                self.literal.pop()
        elif tag == "table" and self.depth:
            self.depth -= 1
            self.finished = self.depth == 0


def _render_image_order(text: str) -> str:
    """保留实际图片的顺序，公式示例和代码只作为文字送给 HTML 解析器。"""
    from markdown_it import MarkdownIt
    from markdown_it.rules_block import StateBlock, html_block
    from markdown_it.rules_block.fence import make_fence_rule
    from markdown_it.rules_inline import StateInline

    fence = make_fence_rule(
        markers=("$",), min_markers=2, exact_match=True,
        token_type="code_block", disallow_marker_in_info=("$",),  # noqa: S106
    )

    def display(state: StateBlock, start: int, stop: int, silent: bool) -> bool:
        pos = state.bMarks[start] + state.tShift[start]
        if state.level or state.src[pos:state.eMarks[start]].rstrip(" \t") != "$$":
            return False
        # 代码围栏可以自动闭合。公式只有找到独占行的结束符时才能遮住后续图片。
        trial = copy(state)
        trial.tokens = []
        if not fence(trial, start, stop, False):
            return False
        last = trial.line - 1
        end = state.bMarks[last] + state.tShift[last]
        if (last <= start + 1 or state.is_code_block(last)
                or not trial.tokens[0].content.strip()
                or state.src[end:state.eMarks[last]].rstrip(" \t") != "$$"):
            return False
        if not silent:
            state.line = trial.line
            state.tokens.extend(trial.tokens)
        return True

    def inline(state: StateInline, silent: bool) -> bool:
        match = _MATH.match(state.src, state.pos, state.posMax)
        if not match:
            return False
        if not silent:
            state.push("code_inline", "code", 0).content = match[0]
        state.pos = match.end()
        return True

    table_start = re.compile(r"<table(?=[\t >]|$)", re.I)

    def _table_limit(state: StateBlock, start: int, stop: int) -> int | None:
        """只限制表格最后一段的终点。空行和独立页标仍由原解析器分块。"""
        if state.tokens:
            pending = state.tokens[-1].meta.get("table_limit")
            if isinstance(pending, int) and start < pending <= stop:
                return pending
        pos = state.bMarks[start] + state.tShift[start]
        if not table_start.match(state.src, pos, state.eMarks[start]):
            return None
        tags = _TableEnd()
        for row in range(start, stop):
            if state.isEmpty(row):
                continue
            if state.sCount[row] < state.blkIndent:
                break
            # 空行后重新起表由下一块处理，不能重复扫描后续全文或越过普通正文和围栏。
            if row > start and state.isEmpty(row - 1):
                pos = state.bMarks[row] + state.tShift[row]
                if (table_start.match(state.src, pos, state.eMarks[row])
                        or not html_block(state, row, stop, True)):
                    break
            tags.feed(state.getLines(row, row + 1, state.blkIndent, True))
            if tags.finished and not tags.depth and not tags.literal:
                return row + 1
        return None

    def table(state: StateBlock, start: int, stop: int, silent: bool) -> bool:
        """独立的 OCR 表格以最外层闭合行结束。其余 HTML 仍遵循原解析器。"""
        if silent or state.is_code_block(start):
            return False
        limit = _table_limit(state, start, stop)
        if limit is None or not html_block(state, start, limit, False):
            return False
        if state.line < limit:
            state.tokens[-1].meta["table_limit"] = limit
        return True

    parser = MarkdownIt("commonmark").enable("table")
    parser.inline.ruler.before("escape", "math_inline", inline)
    parser.block.ruler.before("html_block", "complete_table", table)
    parser.block.ruler.before("fence", "math_flow", display, {"alt": ["paragraph", "reference"]})
    return cast(str, parser.render(text))


class _ImageOrder(HTMLParser):
    """记录渲染后可见图片的源引用序号，避免重写围栏及行内代码。"""

    def __init__(self, marker: str) -> None:
        super().__init__()
        self.marker = marker
        self.indices: list[int] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # 独立运行的 worker 与成稿解析保持一致，只看首个 src 的有效目标。
        src = (dict(reversed(attrs)).get("src") or "").strip(" \t\n\r\f")
        if tag == "img" and src.startswith(self.marker):
            self.indices.append(int(src[len(self.marker):].split("/", 1)[0]))


_BASIC_CACHE_FILENAME = "basic_cache.json"
_BASIC_CACHE_TMP_FILENAME = ".basic_cache.tmp.json"

_PADDLE_PROFILE_RELATIVE_PATH = PurePosixPath(
    "share/docrestore/paddle-runtime.json",
)
_PADDLE_PROFILE_ID = "docrestore-paddle-suite"
_PADDLE_PROFILE_REVISION = "paddleocr-3.7.0-v2"
_PADDLE_MODELS_RELATIVE_ROOT = PurePosixPath(
    "share/docrestore/models/paddle",
)
_PADDLE_CLIENT_INTERPRETER = "runtime/paddle-client/bin/python"
_PADDLE_SERVER_INTERPRETER = "runtime/paddle-server/bin/python"
_PADDLE_CAPABILITIES = ("basic", "structure", "vl")
_PADDLE_VL_ARTIFACT_ID = "PaddleOCR-VL-1.6"
_PADDLE_VL_SERVER_MODEL_NAME = "PaddleOCR-VL-1.6-0.9B"
_PADDLE_VL_PIPELINE_VERSION = "v1.6"
_PADDLE_ARTIFACT_KEYS = (
    "canvas-text-detection",
    "canvas-text-recognition",
    "doc-unwarping",
    "structure-layout",
    "text-detection",
    "text-recognition",
    "vl-layout",
    "vl-recognition",
)
_PADDLE_ARTIFACT_IDS = {
    "canvas-text-detection": "PP-OCRv5_mobile_det",
    "canvas-text-recognition": "PP-OCRv5_server_rec",
    "doc-unwarping": "UVDoc",
    "structure-layout": "PP-DocLayout_plus-L",
    "text-detection": "PP-OCRv6_medium_det",
    "text-recognition": "PP-OCRv6_medium_rec",
    "vl-layout": "PP-DocLayoutV3",
    "vl-recognition": _PADDLE_VL_ARTIFACT_ID,
}
_PADDLE_ARTIFACT_REVISIONS = {
    "canvas-text-detection": "0d63e78e2b680928f6b1747d76a08db6e645efb7",
    "canvas-text-recognition": "b26c3587fda8da3c8ec0ce357214b4d661ff1558",
    "doc-unwarping": "16c3f0ea9c2f0c6a57e24160f7eeaa7574613fa3",
    "structure-layout": "aa52b8528c84f9b1a34ac3a88fe0e576edb9d11d",
    "text-detection": "8e0f56fb2ef86b461d99cfc7ac5c137738985f61",
    "text-recognition": "e5a92bcbc5cc1b494628e458d267778f0704fd7c",
    "vl-layout": "759fee3ee5c7f6038d721b0932fbac806ea39040",
    "vl-recognition": "676e2aad67375fec9c7dcc9740babec7a0d0d110",
}
_PADDLE_SLOT_TO_ARTIFACT = {
    "canvas_text_detection": "canvas-text-detection",
    "canvas_text_recognition": "canvas-text-recognition",
    "basic_text_detection": "text-detection",
    "basic_text_recognition": "text-recognition",
    "doc_unwarping": "doc-unwarping",
    "structure_layout": "structure-layout",
    "structure_text_detection": "text-detection",
    "structure_text_recognition": "text-recognition",
    "vl_layout": "vl-layout",
    "vl_recognition": "vl-recognition",
}
_PROFILE_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "profile",
        "environments",
        "runtime_versions",
        "server",
        "artifacts",
        "slots",
    },
)
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_REVISION_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_SAFE_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}$")
_WHEEL_NAME_NORMALIZE = re.compile(r"[-_.]+")
_FORBIDDEN_MODEL_PARTS = frozenset(
    {
        ".cache",
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "node_modules",
    },
)
_FORBIDDEN_MODEL_SUFFIXES = frozenset({".lock", ".pyc", ".pyo"})
_MAX_PROFILE_BYTES = 64 * 1024 * 1024
_MAX_MODEL_METADATA_BYTES = 64 * 1024 * 1024
_MAX_SAFETENSORS_HEADER_BYTES = 64 * 1024 * 1024
_MAX_MODEL_FILES = 1_000_000
_MAX_MODEL_BYTES = 64 * 1024 * 1024 * 1024
_GIT_LFS_VERSION_LINE = b"version " + b"https://git-lfs.github.com/spec/v1"
_PADDLE_INFERENCE_KEYS = frozenset(_PADDLE_ARTIFACT_KEYS[:-1])
_PADDLE_INFERENCE_ARCH = {
    "structure-layout": "DETR",
    "vl-layout": "DETR",
}
_PADDLE_INFERENCE_POSTPROCESS = {
    "canvas-text-detection": "DBPostProcess",
    "canvas-text-recognition": "CTCLabelDecode",
    "text-detection": "DBPostProcess",
    "text-recognition": "CTCLabelDecode",
}
_VL_CONFIG_AUTO_MAP = {
    "AutoConfig": "configuration_paddleocr_vl.PaddleOCRVLConfig",
    "AutoModel": "modeling_paddleocr_vl.PaddleOCRVLForConditionalGeneration",
    "AutoModelForCausalLM": (
        "modeling_paddleocr_vl.PaddleOCRVLForConditionalGeneration"
    ),
}
_VL_PROCESSOR_AUTO_MAP = {
    "AutoProcessor": "processing_paddleocr_vl.PaddleOCRVLProcessor",
}
_VL_PREPROCESSOR_AUTO_MAP = {
    "AutoImageProcessor": (
        "image_processing_paddleocr_vl.PaddleOCRVLImageProcessor"
    ),
    "AutoProcessor": "processing_paddleocr_vl.PaddleOCRVLProcessor",
}
_VL_REMOTE_CODE_FILES = (
    "configuration_paddleocr_vl.py",
    "image_processing_paddleocr_vl.py",
    "modeling_paddleocr_vl.py",
    "processing_paddleocr_vl.py",
)


class _ProfileValidationError(RuntimeError):
    """聚合 Paddle profile 不满足 worker production 契约。"""


class _YamlNode(Protocol):
    """PyYAML mapping node 的最小运行时接口。"""

    value: list[tuple[object, object]]


class _YamlLoader(Protocol):
    """PyYAML loader 构造值所需的最小接口。"""

    def construct_object(self, node: object, *, deep: bool = False) -> object:
        """构造一个 safe YAML node。"""


class _UniqueKeySafeLoader(yaml.SafeLoader):  # type: ignore[misc]
    """拒绝任意层级重复 mapping key 的 SafeLoader。"""


def _construct_unique_yaml_mapping(
    loader: _YamlLoader,
    node: _YamlNode,
    *,
    deep: bool = False,
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise ValueError("YAML mapping key 必须是唯一字符串")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_yaml_mapping,
)


def _profile_object(
    value: object,
    *,
    label: str,
    keys: frozenset[str],
) -> dict[str, object]:
    """收窄严格 JSON object，并拒绝漏字段和扩展字段。"""
    if not isinstance(value, dict) or set(value) != keys:
        raise _ProfileValidationError(f"Paddle profile {label} schema 无效")
    if not all(isinstance(key, str) for key in value):
        raise _ProfileValidationError(f"Paddle profile {label} schema 无效")
    return cast(dict[str, object], value)


def _profile_array(value: object, *, label: str) -> list[object]:
    if not isinstance(value, list):
        raise _ProfileValidationError(f"Paddle profile {label} 必须是 array")
    return cast(list[object], value)


def _profile_string(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_LABEL_PATTERN.fullmatch(value):
        raise _ProfileValidationError(f"Paddle profile {label} 格式无效")
    return value


def _profile_sha256(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_PATTERN.fullmatch(value):
        raise _ProfileValidationError(f"Paddle profile {label} 格式无效")
    return value


def _profile_positive_int(
    value: object,
    *,
    label: str,
    maximum: int,
) -> int:
    if type(value) is not int or not 0 < value <= maximum:
        raise _ProfileValidationError(f"Paddle profile {label} 格式无效")
    return value


def _release_relative_path(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise _ProfileValidationError(f"Paddle profile {label} 路径无效")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(ord(char) < 32 for char in value)
    ):
        raise _ProfileValidationError(f"Paddle profile {label} 路径无效")
    return value


def _reject_duplicate_json_pairs(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON key 重复")
        result[key] = value
    return result


def _worker_runtime_prefix() -> Path:
    """从固定 ``libexec/docrestore`` worker 位置解析 runtime prefix。"""
    worker_path = Path(__file__)
    if not worker_path.is_absolute():
        worker_path = Path.cwd() / worker_path
    if worker_path.name != "paddle_ocr_worker.py":
        raise _ProfileValidationError("Paddle worker release path 无效")
    return worker_path.parent.parent.parent


def _require_prefix_path(
    prefix: Path,
    path: Path,
    *,
    final_kind: str,
) -> None:
    """要求 prefix 内路径全链路不含 symlink，且末项类型固定。"""
    try:
        relative = path.relative_to(prefix)
    except ValueError as exc:
        raise _ProfileValidationError("Paddle profile 路径逃逸 runtime prefix") from exc
    if not relative.parts:
        raise _ProfileValidationError("Paddle profile 路径不能等于 runtime prefix")

    current = prefix
    chain = (Path(), *tuple(Path(part) for part in relative.parts))
    for index, component in enumerate(chain):
        if index:
            current /= component
        try:
            path_stat = current.lstat()
        except OSError as exc:
            raise _ProfileValidationError("Paddle profile 声明路径不可访问") from exc
        if stat.S_ISLNK(path_stat.st_mode):
            raise _ProfileValidationError("Paddle profile 声明路径不得包含 symlink")
        is_final = index == len(chain) - 1
        if not is_final and not stat.S_ISDIR(path_stat.st_mode):
            raise _ProfileValidationError("Paddle profile 声明路径父项不是目录")
        if is_final:
            expected = stat.S_ISREG if final_kind == "file" else stat.S_ISDIR
            if not expected(path_stat.st_mode):
                raise _ProfileValidationError("Paddle profile 声明路径类型无效")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _input_version(path: Path) -> tuple[int, int, int, int, int]:
    """模型自行按路径读图。除摘要外，核对期间换回同内容的改写或替换。"""
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _reject_git_lfs_pointer(path: Path) -> None:
    """拒绝常见或损坏的 Git LFS v1 pointer，而不依赖后续字段。"""
    try:
        with path.open("rb") as handle:
            first_line = handle.readline(1024).rstrip(b"\r\n")
    except OSError as exc:
        raise _ProfileValidationError("无法读取 Paddle 模型文件") from exc
    if first_line == _GIT_LFS_VERSION_LINE:
        raise _ProfileValidationError("Paddle 模型包含 Git LFS pointer")


def _validate_model_relative(relative: PurePosixPath) -> None:
    if any(part in _FORBIDDEN_MODEL_PARTS for part in relative.parts):
        raise _ProfileValidationError("Paddle 模型包含禁止目录")
    if relative.suffix.lower() in _FORBIDDEN_MODEL_SUFFIXES:
        raise _ProfileValidationError("Paddle 模型包含禁止文件")
    try:
        encoded = relative.as_posix().encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _ProfileValidationError("Paddle 模型路径不是 UTF-8") from exc
    if any(byte < 32 for byte in encoded):
        raise _ProfileValidationError("Paddle 模型路径包含控制字符")


def _compute_model_tree(root: Path) -> tuple[str, int, int]:
    """独立计算 ``sha256-model-tree-v1``，不依赖控制面 package。"""
    rows: list[tuple[bytes, bytes, int]] = []
    pending = [(root, PurePosixPath())]
    while pending:
        directory, relative_root = pending.pop()
        try:
            children = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            raise _ProfileValidationError("无法遍历 Paddle 模型目录") from exc
        for child in reversed(children):
            path = Path(child.path)
            relative = relative_root / child.name
            _validate_model_relative(relative)
            try:
                path_stat = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise _ProfileValidationError("Paddle 模型文件不可访问") from exc
            if stat.S_ISDIR(path_stat.st_mode):
                pending.append((path, relative))
                continue
            if not stat.S_ISREG(path_stat.st_mode) or stat.S_ISLNK(path_stat.st_mode):
                raise _ProfileValidationError(
                    "Paddle 模型只能包含普通文件和目录",
                )
            if stat.S_IMODE(path_stat.st_mode) & 0o111:
                raise _ProfileValidationError("Paddle 模型文件不得可执行")
            _reject_git_lfs_pointer(path)
            relative_bytes = relative.as_posix().encode("utf-8")
            # 与控制面 sha256-model-tree-v1 一致：交付模型普通文件固定 0644。
            mode = 0o644
            row = (
                relative_bytes
                + b"\0"
                + f"{mode:04o}".encode("ascii")
                + b"\0"
                + str(path_stat.st_size).encode("ascii")
                + b"\0"
                + _sha256_file(path).encode("ascii")
                + b"\n"
            )
            rows.append((relative_bytes, row, path_stat.st_size))
            if len(rows) > _MAX_MODEL_FILES:
                raise _ProfileValidationError("Paddle 模型文件数超过上限")

    if not rows:
        raise _ProfileValidationError("Paddle 模型目录不能为空")
    rows.sort(key=lambda item: item[0])
    total_bytes = sum(item[2] for item in rows)
    if total_bytes > _MAX_MODEL_BYTES:
        raise _ProfileValidationError("Paddle 模型总字节超过上限")
    digest = hashlib.sha256()
    for _relative, row, _size in rows:
        digest.update(row)
    return digest.hexdigest(), len(rows), total_bytes


def _required_model_file(
    root: Path,
    filename: str,
    *,
    max_bytes: int | None = None,
) -> Path:
    path = root / filename
    try:
        path_stat = path.lstat()
    except OSError as exc:
        raise _ProfileValidationError("Paddle 模型缺少必需文件") from exc
    if (
        not stat.S_ISREG(path_stat.st_mode)
        or stat.S_ISLNK(path_stat.st_mode)
        or path_stat.st_size <= 0
        or (max_bytes is not None and path_stat.st_size > max_bytes)
    ):
        raise _ProfileValidationError("Paddle 模型必需文件类型或大小无效")
    _reject_git_lfs_pointer(path)
    return path


def _string_object_mapping(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(
        isinstance(key, str) for key in value
    ):
        raise _ProfileValidationError(f"Paddle 模型 {label} 必须是 object")
    return cast(dict[str, object], value)


def _read_model_json(root: Path, filename: str) -> dict[str, object]:
    path = _required_model_file(
        root,
        filename,
        max_bytes=_MAX_MODEL_METADATA_BYTES,
    )
    try:
        parsed = cast(
            object,
            json.loads(
                path.read_bytes(),
                object_pairs_hook=_reject_duplicate_json_pairs,
            ),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise _ProfileValidationError("Paddle 模型 JSON 格式无效") from exc
    return _string_object_mapping(parsed, label=filename)


def _read_model_yaml(root: Path, filename: str) -> dict[str, object]:
    path = _required_model_file(
        root,
        filename,
        max_bytes=_MAX_MODEL_METADATA_BYTES,
    )
    try:
        text = path.read_bytes().decode("utf-8")
        parsed = cast(
            object,
            yaml.load(
                text,
                Loader=_UniqueKeySafeLoader,  # noqa: S506 - SafeLoader 子类
            ),
        )
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        raise _ProfileValidationError("Paddle 模型 YAML 格式无效") from exc
    return _string_object_mapping(parsed, label=filename)


def _verify_pir_inference_artifact(artifact_key: str, root: Path) -> None:
    inference = _read_model_yaml(root, "inference.yml")
    global_config = _string_object_mapping(
        inference.get("Global"),
        label="inference.yml Global",
    )
    if global_config.get("model_name") != _PADDLE_ARTIFACT_IDS[artifact_key]:
        raise _ProfileValidationError("Paddle inference model_name 不匹配")
    expected_arch = _PADDLE_INFERENCE_ARCH.get(artifact_key)
    if expected_arch is not None and inference.get("arch") != expected_arch:
        raise _ProfileValidationError("Paddle layout arch 不匹配")
    expected_postprocess = _PADDLE_INFERENCE_POSTPROCESS.get(artifact_key)
    if expected_postprocess is not None:
        postprocess = _string_object_mapping(
            inference.get("PostProcess"),
            label="inference.yml PostProcess",
        )
        if postprocess.get("name") != expected_postprocess:
            raise _ProfileValidationError("Paddle PostProcess 身份不匹配")
        if expected_postprocess == "CTCLabelDecode":
            character_dict = postprocess.get("character_dict")
            if (
                not isinstance(character_dict, list)
                or not character_dict
                or not all(isinstance(item, str) for item in character_dict)
            ):
                raise _ProfileValidationError(
                    "Paddle recognizer character_dict 无效",
                )

    pir = _read_model_json(root, "inference.json")
    base_code = _string_object_mapping(
        pir.get("base_code"),
        label="inference.json base_code",
    )
    program = _string_object_mapping(
        pir.get("program"),
        label="inference.json program",
    )
    regions = program.get("regions")
    if base_code.get("magic") != "pir" or not isinstance(regions, list) or not regions:
        raise _ProfileValidationError("Paddle inference PIR 身份无效")
    _required_model_file(root, "inference.pdiparams")


def _optional_model_file_exists(root: Path, filename: str) -> bool:
    try:
        (root / filename).lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise _ProfileValidationError("Paddle 模型文件不可访问") from exc
    return True


def _safe_weight_filename(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise _ProfileValidationError("Paddle VL 权重分片路径无效")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or len(path.parts) != 1
        or path.name != value
        or path.suffix != ".safetensors"
        or any(ord(char) < 32 for char in value)
    ):
        raise _ProfileValidationError("Paddle VL 权重分片路径无效")
    return value


def _safetensors_weight_files(root: Path) -> tuple[Path, ...]:
    has_single = _optional_model_file_exists(root, "model.safetensors")
    has_index = _optional_model_file_exists(root, "model.safetensors.index.json")
    if has_single == has_index:
        raise _ProfileValidationError("Paddle VL 权重入口必须唯一")
    if has_single:
        return (_required_model_file(root, "model.safetensors"),)

    index = _read_model_json(root, "model.safetensors.index.json")
    weight_map = _string_object_mapping(
        index.get("weight_map"),
        label="safetensors weight_map",
    )
    if not weight_map or any(not key for key in weight_map):
        raise _ProfileValidationError("Paddle VL weight_map 为空")
    filenames = tuple(
        sorted({_safe_weight_filename(value) for value in weight_map.values()})
    )
    return tuple(_required_model_file(root, filename) for filename in filenames)


def _verify_safetensors_file(path: Path) -> None:
    try:
        file_size = path.lstat().st_size
        with path.open("rb") as handle:
            prefix = handle.read(8)
            if len(prefix) != 8:
                raise _ProfileValidationError(
                    "Paddle VL safetensors header 无效",
                )
            header_size = struct.unpack("<Q", prefix)[0]
            if (
                header_size <= 0
                or header_size > _MAX_SAFETENSORS_HEADER_BYTES
                or header_size > file_size - 8
            ):
                raise _ProfileValidationError(
                    "Paddle VL safetensors header 无效",
                )
            header_bytes = handle.read(header_size)
    except _ProfileValidationError:
        raise
    except (OSError, struct.error) as exc:
        raise _ProfileValidationError(
            "Paddle VL safetensors 不可读取",
        ) from exc
    try:
        parsed = cast(
            object,
            json.loads(
                header_bytes,
                object_pairs_hook=_reject_duplicate_json_pairs,
            ),
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise _ProfileValidationError(
            "Paddle VL safetensors header JSON 无效",
        ) from exc
    header = _string_object_mapping(parsed, label="safetensors header")
    data_size = file_size - 8 - header_size
    tensor_count = 0
    for tensor_name, raw_tensor in header.items():
        if tensor_name == "__metadata__":
            continue
        tensor = _string_object_mapping(
            raw_tensor,
            label="safetensors tensor",
        )
        shape = tensor.get("shape")
        offsets = tensor.get("data_offsets")
        if (
            not isinstance(tensor.get("dtype"), str)
            or not tensor["dtype"]
            or not isinstance(shape, list)
            or not all(type(dimension) is int and dimension >= 0 for dimension in shape)
            or not isinstance(offsets, list)
            or len(offsets) != 2
            or not all(type(offset) is int for offset in offsets)
        ):
            raise _ProfileValidationError("Paddle VL safetensors tensor 无效")
        start, end = cast(list[int], offsets)
        if start < 0 or end < start or end > data_size:
            raise _ProfileValidationError("Paddle VL safetensors offset 无效")
        tensor_count += 1
    if tensor_count == 0:
        raise _ProfileValidationError("Paddle VL safetensors 不含 tensor")


def _verify_vl_recognition_artifact(root: Path) -> None:
    inference = _read_model_yaml(root, "inference.yml")
    global_config = _string_object_mapping(
        inference.get("Global"),
        label="inference.yml Global",
    )
    if global_config.get("model_name") != _PADDLE_VL_SERVER_MODEL_NAME:
        raise _ProfileValidationError("Paddle VL inference model_name 不匹配")

    for filename in _VL_REMOTE_CODE_FILES:
        _required_model_file(root, filename, max_bytes=_MAX_MODEL_METADATA_BYTES)
    config = _read_model_json(root, "config.json")
    config_auto_map = _string_object_mapping(
        config.get("auto_map"),
        label="config.json auto_map",
    )
    if (
        config.get("architectures")
        != ["PaddleOCRVLForConditionalGeneration"]
        or config.get("model_type") != "paddleocr_vl"
        or config_auto_map != _VL_CONFIG_AUTO_MAP
    ):
        raise _ProfileValidationError("Paddle VL config 身份不匹配")

    tokenizer_config = _read_model_json(root, "tokenizer_config.json")
    tokenizer_auto_map = _string_object_mapping(
        tokenizer_config.get("auto_map"),
        label="tokenizer_config.json auto_map",
    )
    if (
        tokenizer_auto_map != _VL_PROCESSOR_AUTO_MAP
        or tokenizer_config.get("processor_class") != "PaddleOCRVLProcessor"
        or tokenizer_config.get("tokenizer_class") != "LlamaTokenizer"
    ):
        raise _ProfileValidationError(
            "Paddle VL tokenizer config 身份不匹配",
        )

    processor_config = _read_model_json(root, "processor_config.json")
    processor_auto_map = _string_object_mapping(
        processor_config.get("auto_map"),
        label="processor_config.json auto_map",
    )
    if (
        processor_auto_map != _VL_PROCESSOR_AUTO_MAP
        or processor_config.get("processor_class") != "PaddleOCRVLProcessor"
    ):
        raise _ProfileValidationError(
            "Paddle VL processor config 身份不匹配",
        )

    preprocessor_config = _read_model_json(root, "preprocessor_config.json")
    preprocessor_auto_map = _string_object_mapping(
        preprocessor_config.get("auto_map"),
        label="preprocessor_config.json auto_map",
    )
    if (
        preprocessor_auto_map != _VL_PREPROCESSOR_AUTO_MAP
        or preprocessor_config.get("processor_class")
        != "PaddleOCRVLProcessor"
        or preprocessor_config.get("image_processor_type")
        != "PaddleOCRVLImageProcessor"
    ):
        raise _ProfileValidationError(
            "Paddle VL preprocessor config 身份不匹配",
        )

    tokenizer = _read_model_json(root, "tokenizer.json")
    tokenizer_model = _string_object_mapping(
        tokenizer.get("model"),
        label="tokenizer.json model",
    )
    vocab = _string_object_mapping(
        tokenizer_model.get("vocab"),
        label="tokenizer.json vocab",
    )
    if (
        tokenizer_model.get("type") != "BPE"
        or not vocab
        or not all(type(token_id) is int and token_id >= 0 for token_id in vocab.values())
    ):
        raise _ProfileValidationError("Paddle VL tokenizer identity 无效")
    _required_model_file(root, "tokenizer.model")
    for weight_file in _safetensors_weight_files(root):
        _verify_safetensors_file(weight_file)


def _verify_paddle_model_content(artifact_key: str, root: Path) -> None:
    """验证固定 Paddle artifact 的模型格式与可加载内容身份。"""
    if artifact_key in _PADDLE_INFERENCE_KEYS:
        _verify_pir_inference_artifact(artifact_key, root)
        return
    if artifact_key != "vl-recognition":
        raise _ProfileValidationError("未知 Paddle artifact key")
    _verify_vl_recognition_artifact(root)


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


def _validate_basic_model_runtime(det_model: str, rec_model: str) -> None:
    """在构造 v6 basic 模型前检查实际加载的运行时，避免旧环境隐式降级。"""
    if not any(name.startswith("PP-OCRv6_") for name in (det_model, rec_model)):
        return
    for module_name in ("paddleocr", "paddlex"):
        module = importlib.import_module(module_name)
        raw_version = getattr(module, "__version__", None)
        try:
            version = Version(str(raw_version))
        except InvalidVersion as exc:
            raise RuntimeError(
                f"无法确认 {module_name} 运行时版本，PP-OCRv6 需要 "
                "PaddleOCR 和 PaddleX 3.7.0 或更新版本；"
                "请检查环境或运行 bash scripts/setup_paddle_ocr.sh --client-only 升级"
            ) from exc
        if version < Version("3.7.0"):
            raise RuntimeError(
                f"PP-OCRv6 需要 PaddleOCR 和 PaddleX 3.7.0 或更新版本；"
                f"当前 {module_name} 为 {version}。请运行 "
                "bash scripts/setup_paddle_ocr.sh --client-only 升级开发环境，"
                "或显式配置 PP-OCRv5 检测和识别模型"
            )


def _installed_distribution_versions() -> dict[str, str]:
    """枚举当前隔离解释器的完整 distribution 集。"""
    versions: dict[str, str] = {}
    try:
        roots = sorted(
            {
                sysconfig.get_path("purelib"),
                sysconfig.get_path("platlib"),
            },
        )
        distributions = importlib.metadata.distributions(path=roots)
        for distribution in distributions:
            name = distribution.metadata["Name"]
            version = distribution.version
            if (
                not isinstance(name, str)
                or not name.strip()
                or not isinstance(version, str)
                or not version.strip()
            ):
                raise _ProfileValidationError(
                    "Paddle worker distribution metadata 无效",
                )
            normalized = _WHEEL_NAME_NORMALIZE.sub("-", name).lower()
            if normalized in versions:
                raise _ProfileValidationError(
                    "Paddle worker distribution metadata 重复",
                )
            versions[normalized] = version
    except _ProfileValidationError:
        raise
    except (KeyError, OSError, UnicodeError, ValueError) as exc:
        raise _ProfileValidationError(
            "无法枚举 Paddle worker distribution",
        ) from exc
    return versions


def _validate_profile_wheels(
    value: object,
    *,
    label: str,
) -> dict[str, str]:
    """校验 wheel 身份数组并返回规范化 distribution 版本。"""
    wheel_values = _profile_array(value, label=f"{label}.wheels")
    if not wheel_values:
        raise _ProfileValidationError(f"Paddle profile {label}.wheels 不能为空")
    identities: list[tuple[str, str, str]] = []
    versions: dict[str, str] = {}
    wheel_keys = frozenset({"filename", "name", "version", "sha256", "size"})
    for wheel_value in wheel_values:
        wheel = _profile_object(
            wheel_value,
            label=f"{label}.wheel",
            keys=wheel_keys,
        )
        filename = _profile_string(
            wheel["filename"],
            label=f"{label}.wheel.filename",
        )
        name = _profile_string(
            wheel["name"],
            label=f"{label}.wheel.name",
        )
        version = _profile_string(
            wheel["version"],
            label=f"{label}.wheel.version",
        )
        _profile_sha256(
            wheel["sha256"],
            label=f"{label}.wheel.sha256",
        )
        _profile_positive_int(
            wheel["size"],
            label=f"{label}.wheel.size",
            maximum=2**63 - 1,
        )
        normalized = _WHEEL_NAME_NORMALIZE.sub("-", name).lower()
        if normalized in versions:
            raise _ProfileValidationError(
                f"Paddle profile {label}.wheels distribution 重复",
            )
        versions[normalized] = version
        identities.append((normalized, version, filename))
    if identities != sorted(identities):
        raise _ProfileValidationError(
            f"Paddle profile {label}.wheels 未按身份排序",
        )
    return versions


def _validate_profile_environments(
    value: object,
) -> tuple[dict[str, str], dict[str, str]]:
    environments = _profile_object(
        value,
        label="environments",
        keys=frozenset({"client", "server"}),
    )
    results: list[dict[str, str]] = []
    for label, expected_interpreter in (
        ("client", _PADDLE_CLIENT_INTERPRETER),
        ("server", _PADDLE_SERVER_INTERPRETER),
    ):
        environment = _profile_object(
            environments[label],
            label=f"environments.{label}",
            keys=frozenset({"interpreter", "wheels"}),
        )
        interpreter = _release_relative_path(
            environment["interpreter"],
            label=f"environments.{label}.interpreter",
        )
        if interpreter != expected_interpreter:
            raise _ProfileValidationError(
                f"Paddle profile {label} interpreter 路径不固定",
            )
        results.append(
            _validate_profile_wheels(
                environment["wheels"],
                label=f"environments.{label}",
            ),
        )
    return results[0], results[1]


def _validate_profile_runtime_versions(
    value: object,
    *,
    client_wheels: dict[str, str],
    server_wheels: dict[str, str],
) -> dict[str, str]:
    keys = frozenset({"paddlepaddle", "paddleocr", "paddlex", "torch", "vllm"})
    raw_versions = _profile_object(
        value,
        label="runtime_versions",
        keys=keys,
    )
    versions = {
        key: _profile_string(raw_versions[key], label=f"runtime_versions.{key}")
        for key in keys
    }
    paddle_families = [
        name for name in ("paddlepaddle", "paddlepaddle-gpu") if name in client_wheels
    ]
    if len(paddle_families) != 1:
        raise _ProfileValidationError(
            "Paddle profile client 缺少唯一 PaddlePaddle distribution",
        )
    if (
        client_wheels[paddle_families[0]] != versions["paddlepaddle"]
        or client_wheels.get("paddleocr") != versions["paddleocr"]
        or client_wheels.get("paddlex") != versions["paddlex"]
        or server_wheels.get("paddlex") != versions["paddlex"]
        or server_wheels.get("torch") != versions["torch"]
        or server_wheels.get("vllm") != versions["vllm"]
    ):
        raise _ProfileValidationError(
            "Paddle profile runtime_versions 与 wheel 集不一致",
        )
    return versions


def _validate_profile_artifacts(
    value: object,
    *,
    prefix: Path,
) -> dict[str, dict[str, object]]:
    artifact_values = _profile_array(value, label="artifacts")
    if len(artifact_values) != len(_PADDLE_ARTIFACT_KEYS):
        raise _ProfileValidationError("Paddle profile artifacts 不完整")
    artifact_keys = frozenset(
        {
            "key",
            "id",
            "revision",
            "path",
            "digest_algorithm",
            "digest",
            "file_count",
            "total_bytes",
        },
    )
    artifacts: dict[str, dict[str, object]] = {}
    identities: set[tuple[str, str]] = set()
    paths: set[str] = set()
    ordered_keys: list[str] = []
    for artifact_value in artifact_values:
        artifact = _profile_object(
            artifact_value,
            label="artifact",
            keys=artifact_keys,
        )
        key = _profile_string(artifact["key"], label="artifact.key")
        model_id = _profile_string(artifact["id"], label="artifact.id")
        if _PADDLE_ARTIFACT_IDS.get(key) != model_id:
            raise _ProfileValidationError(
                "Paddle profile artifact key 与固定模型 ID 不一致",
            )
        revision = _profile_string(
            artifact["revision"],
            label="artifact.revision",
        )
        if (
            not _COMMIT_REVISION_PATTERN.fullmatch(revision)
            or _PADDLE_ARTIFACT_REVISIONS.get(key) != revision
        ):
            raise _ProfileValidationError(
                "Paddle profile artifact key 与固定 revision 不一致",
            )
        relative_path = _release_relative_path(
            artifact["path"],
            label="artifact.path",
        )
        expected_path = (_PADDLE_MODELS_RELATIVE_ROOT / key).as_posix()
        if relative_path != expected_path:
            raise _ProfileValidationError(
                "Paddle profile artifact 未使用固定 release path",
            )
        if artifact["digest_algorithm"] != "sha256-model-tree-v1":
            raise _ProfileValidationError(
                "Paddle profile artifact digest algorithm 无效",
            )
        expected_digest = _profile_sha256(
            artifact["digest"],
            label="artifact.digest",
        )
        expected_file_count = _profile_positive_int(
            artifact["file_count"],
            label="artifact.file_count",
            maximum=_MAX_MODEL_FILES,
        )
        expected_total_bytes = _profile_positive_int(
            artifact["total_bytes"],
            label="artifact.total_bytes",
            maximum=_MAX_MODEL_BYTES,
        )
        identity = (model_id, revision)
        if identity in identities or relative_path in paths or key in artifacts:
            raise _ProfileValidationError(
                "Paddle profile artifact 身份或路径重复",
            )
        identities.add(identity)
        paths.add(relative_path)
        ordered_keys.append(key)

        model_dir = prefix / relative_path
        _require_prefix_path(prefix, model_dir, final_kind="directory")
        digest, file_count, total_bytes = _compute_model_tree(model_dir)
        if (
            digest != expected_digest
            or file_count != expected_file_count
            or total_bytes != expected_total_bytes
        ):
            raise _ProfileValidationError("Paddle 模型树与 profile 不一致")
        _verify_paddle_model_content(key, model_dir)
        artifacts[key] = artifact

    if tuple(ordered_keys) != _PADDLE_ARTIFACT_KEYS:
        raise _ProfileValidationError(
            "Paddle profile artifacts 未按固定 key 排序",
        )
    return artifacts


def _artifact_string(
    artifacts: dict[str, dict[str, object]],
    key: str,
    field: str,
) -> str:
    value = artifacts[key][field]
    if not isinstance(value, str):
        raise _ProfileValidationError("Paddle profile artifact 字段类型无效")
    return value


def _verify_paddle_profile(
    *,
    profile_path: str,
    profile_id: str,
    profile_revision: str,
    profile_manifest_digest: str,
    pipeline: str,
    pipeline_version: str,
    server_url: str,
    server_model_name: str,
    server_model_dir: str,
    structure_layout_model: str,
    structure_layout_model_dir: str,
    structure_text_det_model: str,
    structure_text_det_model_dir: str,
    structure_text_rec_model: str,
    structure_text_rec_model_dir: str,
    basic_text_det_model: str,
    basic_text_det_model_dir: str,
    basic_text_rec_model: str,
    basic_text_rec_model_dir: str,
    vl_layout_model: str,
    vl_layout_model_dir: str,
    doc_unwarping_model: str,
    doc_unwarping_model_dir: str,
) -> dict[str, str]:
    """独立验证 aggregate profile，返回可进入握手的模型身份。"""
    profile_inputs = (
        profile_path,
        profile_id,
        profile_revision,
        profile_manifest_digest,
    )
    if not any(profile_inputs):
        return {}
    if not all(profile_inputs):
        raise _ProfileValidationError("Paddle profile 参数必须完整提供")
    expected_id = _profile_string(profile_id, label="expected profile id")
    expected_revision = _profile_string(
        profile_revision,
        label="expected profile revision",
    )
    if (
        expected_id != _PADDLE_PROFILE_ID
        or expected_revision != _PADDLE_PROFILE_REVISION
    ):
        raise _ProfileValidationError(
            "Paddle aggregate profile 未使用固定供应链身份",
        )
    expected_digest = _profile_sha256(
        profile_manifest_digest,
        label="expected profile digest",
    )

    prefix = _worker_runtime_prefix()
    candidate_path = Path(profile_path)
    expected_path = prefix / _PADDLE_PROFILE_RELATIVE_PATH.as_posix()
    if not candidate_path.is_absolute() or candidate_path != expected_path:
        raise _ProfileValidationError(
            "Paddle profile 未使用固定 release path",
        )
    _require_prefix_path(prefix, candidate_path, final_kind="file")
    try:
        profile_stat = candidate_path.lstat()
        if profile_stat.st_size > _MAX_PROFILE_BYTES:
            raise _ProfileValidationError("Paddle profile 文件超过大小上限")
        payload = candidate_path.read_bytes()
    except OSError as exc:
        raise _ProfileValidationError("Paddle profile 文件不可访问") from exc
    if hashlib.sha256(payload).hexdigest() != expected_digest:
        raise _ProfileValidationError("Paddle profile 字节摘要不一致")
    try:
        parsed = json.loads(
            payload,
            object_pairs_hook=_reject_duplicate_json_pairs,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise _ProfileValidationError("Paddle profile JSON 格式无效") from exc
    profile = _profile_object(
        parsed,
        label="root",
        keys=_PROFILE_TOP_LEVEL_KEYS,
    )
    if type(profile["schema_version"]) is not int or profile["schema_version"] != 2:
        raise _ProfileValidationError("Paddle profile schema_version 无效")

    identity = _profile_object(
        profile["profile"],
        label="profile",
        keys=frozenset({"id", "revision", "capabilities"}),
    )
    actual_id = _profile_string(identity["id"], label="profile.id")
    actual_revision = _profile_string(
        identity["revision"],
        label="profile.revision",
    )
    capabilities = _profile_array(
        identity["capabilities"],
        label="profile.capabilities",
    )
    if (
        actual_id != _PADDLE_PROFILE_ID
        or actual_revision != _PADDLE_PROFILE_REVISION
    ):
        raise _ProfileValidationError(
            "Paddle aggregate profile 未使用固定供应链身份",
        )
    if (
        actual_id != expected_id
        or actual_revision != expected_revision
        or tuple(capabilities) != _PADDLE_CAPABILITIES
        or pipeline not in _PADDLE_CAPABILITIES
    ):
        raise _ProfileValidationError("Paddle profile 身份或 capability 不一致")

    client_wheels, server_wheels = _validate_profile_environments(
        profile["environments"],
    )
    expected_client_python = prefix / _PADDLE_CLIENT_INTERPRETER
    _require_prefix_path(
        prefix,
        expected_client_python,
        final_kind="file",
    )
    if Path(sys.executable) != expected_client_python or not os.access(
        expected_client_python, os.X_OK
    ):
        raise _ProfileValidationError(
            "Paddle worker 未使用 profile 固定 client interpreter",
        )
    if _installed_distribution_versions() != client_wheels:
        raise _ProfileValidationError(
            "Paddle worker distribution 与 profile 不一致",
        )
    expected_versions = _validate_profile_runtime_versions(
        profile["runtime_versions"],
        client_wheels=client_wheels,
        server_wheels=server_wheels,
    )
    server = _profile_object(
        profile["server"],
        label="server",
        keys=frozenset(
            {"backend_config", "model_name", "pipeline_version"},
        ),
    )
    backend_config = _release_relative_path(
        server["backend_config"],
        label="server.backend_config",
    )
    backend_path = PurePosixPath(backend_config)
    if backend_path.parent != PurePosixPath(
        "share/docrestore/config"
    ) or backend_path.suffix.lower() not in {".json", ".yaml", ".yml"}:
        raise _ProfileValidationError("Paddle server backend config 路径不固定")
    _require_prefix_path(
        prefix,
        prefix / backend_config,
        final_kind="file",
    )
    expected_server_model_name = _profile_string(
        server["model_name"],
        label="server.model_name",
    )
    expected_pipeline_version = _profile_string(
        server["pipeline_version"],
        label="server.pipeline_version",
    )
    if (
        expected_server_model_name != _PADDLE_VL_SERVER_MODEL_NAME
        or expected_pipeline_version != _PADDLE_VL_PIPELINE_VERSION
        or server_model_name != expected_server_model_name
        or pipeline_version != expected_pipeline_version
    ):
        raise _ProfileValidationError(
            "Paddle VL 模型与 pipeline version 不一致",
        )
    if pipeline == "vl" and not server_url:
        raise _ProfileValidationError("Paddle VL production 必须使用固定 server")

    artifacts = _validate_profile_artifacts(
        profile["artifacts"],
        prefix=prefix,
    )
    slots = _profile_object(
        profile["slots"],
        label="slots",
        keys=frozenset(_PADDLE_SLOT_TO_ARTIFACT),
    )
    if slots != _PADDLE_SLOT_TO_ARTIFACT:
        raise _ProfileValidationError("Paddle profile slots 映射不固定")

    expected_server_model_dir = prefix / _artifact_string(
        artifacts,
        _PADDLE_SLOT_TO_ARTIFACT["vl_recognition"],
        "path",
    )
    expected_server_artifact_id = _artifact_string(
        artifacts,
        _PADDLE_SLOT_TO_ARTIFACT["vl_recognition"],
        "id",
    )
    if (
        expected_server_artifact_id != _PADDLE_VL_ARTIFACT_ID
        or Path(server_model_dir) != expected_server_model_dir
    ):
        raise _ProfileValidationError(
            "Paddle server 模型与 vl_recognition 槽位不一致",
        )

    model_bindings = {
        "basic_text_detection": (
            basic_text_det_model,
            basic_text_det_model_dir,
        ),
        "basic_text_recognition": (
            basic_text_rec_model,
            basic_text_rec_model_dir,
        ),
        "doc_unwarping": (
            doc_unwarping_model,
            doc_unwarping_model_dir,
        ),
        "structure_layout": (
            structure_layout_model,
            structure_layout_model_dir,
        ),
        "structure_text_detection": (
            structure_text_det_model,
            structure_text_det_model_dir,
        ),
        "structure_text_recognition": (
            structure_text_rec_model,
            structure_text_rec_model_dir,
        ),
        "vl_layout": (vl_layout_model, vl_layout_model_dir),
    }
    for slot, (actual_name, actual_dir) in model_bindings.items():
        artifact_key = _PADDLE_SLOT_TO_ARTIFACT[slot]
        expected_name = _artifact_string(artifacts, artifact_key, "id")
        expected_dir = prefix / _artifact_string(
            artifacts,
            artifact_key,
            "path",
        )
        if actual_name != expected_name or Path(actual_dir) != expected_dir:
            raise _ProfileValidationError(
                f"Paddle pipeline 模型槽位 {slot} 与 profile 不一致",
            )

    actual_versions = _runtime_ocr_versions()
    if any(
        actual_versions[key] != expected_versions[key]
        for key in ("paddlepaddle", "paddleocr", "paddlex")
    ):
        raise _ProfileValidationError("Paddle worker runtime 版本与 profile 不一致")
    return {
        "model_engine": "paddle",
        "model_id": actual_id,
        "model_revision": actual_revision,
        "model_manifest_digest": expected_digest,
    }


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
        "overall_ocr_res": {key: overall[key] for key in required},
    }


def _finalize_geometry_cache_fingerprint(
    config_fingerprint: str,
    runtime_versions: dict[str, str],
    *, pipeline: str,
) -> str:
    """配置、运行时和实际参与正文生成的图片规则共同决定能否复用。"""
    payload: dict[str, object] = {
        "config_fingerprint": config_fingerprint,
        "runtime_versions": runtime_versions,
    }
    if pipeline != "basic":
        payload["image_references"] = 3
    canonical = json.dumps(
        payload,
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
        self._model_identity: dict[str, str] = {}

    def _initialize_success(
        self,
        config_fingerprint: str,
        *,
        use_doc_unwarping: bool,
    ) -> dict[str, object]:
        """提交初始化状态，并完成配置/运行时版本指纹握手。"""
        self._doc_unwarping_enabled = use_doc_unwarping
        if not config_fingerprint and not self._model_identity:
            self._geometry_cache_fingerprint = ""
            return {"ok": True}
        runtime_versions = _runtime_ocr_versions()
        runtime_versions.update(self._model_identity)
        if not config_fingerprint:
            self._geometry_cache_fingerprint = ""
            if self._model_identity:
                return {
                    "ok": True,
                    "runtime_versions": runtime_versions,
                }
            return {"ok": True}
        final_fingerprint = _finalize_geometry_cache_fingerprint(
            config_fingerprint,
            runtime_versions,
            pipeline=self._pipeline_kind,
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
        server_model_dir: str = "",
        pipeline: str = "vl",
        pipeline_version: str = "v1.6",
        device: str = "",
        cpu_threads: int = 0,
        structure_layout_model: str = "PP-DocLayout_plus-L",
        structure_layout_model_dir: str = "",
        structure_text_det_model: str = "PP-OCRv6_medium_det",
        structure_text_det_model_dir: str = "",
        structure_text_rec_model: str = "PP-OCRv6_medium_rec",
        structure_text_rec_model_dir: str = "",
        basic_text_det_model: str = "PP-OCRv6_medium_det",
        basic_text_det_model_dir: str = "",
        basic_text_rec_model: str = "PP-OCRv6_medium_rec",
        basic_text_rec_model_dir: str = "",
        vl_layout_model: str = "PP-DocLayoutV3",
        vl_layout_model_dir: str = "",
        doc_unwarping_model: str = "UVDoc",
        doc_unwarping_model_dir: str = "",
        profile_path: str = "",
        profile_id: str = "",
        profile_revision: str = "",
        profile_manifest_digest: str = "",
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
                （PP-OCRv6 行级 bbox，IDE 代码场景）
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
            self._model_identity = {}
            if pipeline == "basic" and paddle_use_doc_unwarping:
                raise ValueError("basic pipeline 不支持文档去畸变")
            self._model_identity = _verify_paddle_profile(
                profile_path=profile_path,
                profile_id=profile_id,
                profile_revision=profile_revision,
                profile_manifest_digest=profile_manifest_digest,
                pipeline=pipeline,
                pipeline_version=pipeline_version,
                server_url=server_url,
                server_model_name=server_model_name,
                server_model_dir=server_model_dir,
                structure_layout_model=structure_layout_model,
                structure_layout_model_dir=structure_layout_model_dir,
                structure_text_det_model=structure_text_det_model,
                structure_text_det_model_dir=structure_text_det_model_dir,
                structure_text_rec_model=structure_text_rec_model,
                structure_text_rec_model_dir=structure_text_rec_model_dir,
                basic_text_det_model=basic_text_det_model,
                basic_text_det_model_dir=basic_text_det_model_dir,
                basic_text_rec_model=basic_text_rec_model,
                basic_text_rec_model_dir=basic_text_rec_model_dir,
                vl_layout_model=vl_layout_model,
                vl_layout_model_dir=vl_layout_model_dir,
                doc_unwarping_model=doc_unwarping_model,
                doc_unwarping_model_dir=doc_unwarping_model_dir,
            )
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
                paddlex_config["use_doc_preprocessor"] = paddle_use_doc_unwarping
                paddlex_config["use_doc_orientation_classify"] = False
                paddlex_config["use_doc_unwarping"] = paddle_use_doc_unwarping
                # 默认 PP-StructureV3 还会启用独立 RegionDetection 与文字行
                # 方向分类，二者不属于项目甜点配置且会隐式下载额外模型。
                paddlex_config["use_region_detection"] = False

                struct_kwargs: dict[str, object] = {
                    "paddlex_config": paddlex_config,
                    "use_doc_orientation_classify": False,
                    "use_doc_unwarping": paddle_use_doc_unwarping,
                    "use_table_recognition": False,
                    "use_formula_recognition": False,
                    "use_chart_recognition": False,
                    "use_region_detection": False,
                    "use_textline_orientation": False,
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
                if structure_layout_model_dir:
                    struct_kwargs["layout_detection_model_dir"] = (
                        structure_layout_model_dir
                    )
                if structure_text_det_model_dir:
                    struct_kwargs["text_detection_model_dir"] = (
                        structure_text_det_model_dir
                    )
                if structure_text_rec_model_dir:
                    struct_kwargs["text_recognition_model_dir"] = (
                        structure_text_rec_model_dir
                    )
                if doc_unwarping_model_dir:
                    struct_kwargs["doc_unwarping_model_name"] = doc_unwarping_model
                    struct_kwargs["doc_unwarping_model_dir"] = doc_unwarping_model_dir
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
                # PP-OCRv6 基础 pipeline：DBNet text_det + SVTR/CTC text_rec
                # 输出行级 rec_boxes + texts + scores（填充 PageOCR.text_lines）
                # 不需要 vllm-server。参数来自项目内低显存调优结果。
                _validate_basic_model_runtime(
                    basic_text_det_model, basic_text_rec_model,
                )
                from paddleocr import PaddleOCR

                ocr_kwargs: dict[str, object] = {
                    "use_doc_orientation_classify": False,
                    "use_doc_unwarping": False,
                    "use_textline_orientation": False,
                    "text_det_box_thresh": 0.3,
                    "text_det_unclip_ratio": 1.8,
                }
                if basic_text_det_model:
                    ocr_kwargs["text_detection_model_name"] = basic_text_det_model
                if basic_text_det_model_dir:
                    ocr_kwargs["text_detection_model_dir"] = basic_text_det_model_dir
                if basic_text_rec_model:
                    ocr_kwargs["text_recognition_model_name"] = basic_text_rec_model
                if basic_text_rec_model_dir:
                    ocr_kwargs["text_recognition_model_dir"] = basic_text_rec_model_dir
                if device:
                    ocr_kwargs["device"] = device
                if device == "cpu":
                    ocr_kwargs.update(
                        {
                            "enable_mkldnn": False,
                            "mkldnn_cache_capacity": 0,
                            "cpu_threads": int(os.environ["OMP_NUM_THREADS"]),
                        }
                    )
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
                vl_kwargs: dict[str, object] = {
                    "pipeline_version": pipeline_version,
                    "use_doc_orientation_classify": False,
                    "use_doc_unwarping": paddle_use_doc_unwarping,
                    "vl_rec_backend": "vllm-server",
                    "vl_rec_server_url": server_url,
                    "vl_rec_api_model_name": server_model_name,
                }
                if vl_layout_model_dir:
                    vl_kwargs["layout_detection_model_name"] = vl_layout_model
                    vl_kwargs["layout_detection_model_dir"] = vl_layout_model_dir
                if doc_unwarping_model_dir:
                    vl_kwargs["doc_unwarping_model_name"] = doc_unwarping_model
                    vl_kwargs["doc_unwarping_model_dir"] = doc_unwarping_model_dir
                self._pipeline = PaddleOCRVL(**vl_kwargs)
                print(
                    f"PaddleOCRVL 初始化完成（server 模式: {server_url}）",
                    file=sys.stderr,
                )
            else:
                local_vl_kwargs: dict[str, object] = {
                    "pipeline_version": pipeline_version,
                    "use_doc_orientation_classify": False,
                    "use_doc_unwarping": paddle_use_doc_unwarping,
                }
                if vl_layout_model_dir:
                    local_vl_kwargs["layout_detection_model_name"] = vl_layout_model
                    local_vl_kwargs["layout_detection_model_dir"] = vl_layout_model_dir
                if doc_unwarping_model_dir:
                    local_vl_kwargs["doc_unwarping_model_name"] = doc_unwarping_model
                    local_vl_kwargs["doc_unwarping_model_dir"] = doc_unwarping_model_dir
                self._pipeline = PaddleOCRVL(**local_vl_kwargs)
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
            self._model_identity = {}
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
            version = _input_version(img_path)
            input_sha256 = _sha256_file(img_path)
            crop_sha256: dict[str, str] = {}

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
                    # PP-OCRv6 行级输出：res.json 含 rec_boxes + rec_texts +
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
            if (_sha256_file(img_path) != input_sha256
                    or _input_version(img_path) != version):
                raise ValueError("OCR 输入在推理期间发生变化")
            if pipeline_kind == "basic":
                # 与 vl 分支统一用 "result.mmd"：paddle_ocr.py 的 OCR 缓存
                # 检查 (`if result_mmd.exists()`) 和 cleaner 的读取路径都靠
                # 这个固定文件名。曾经误写成 `{stem}.md` 导致 cache 永远 miss
                # + cleaner 刷 "result.mmd 不存在，回退使用 raw_text" 警告。
                md_path = ocr_dir / "result.mmd"
                image_count = 0
                # basic 模式 raw_text 用 lines 的 text 顺序拼接，给 OCR cache /
                # 旧路径兼容（PageOCR.raw_text 仍非空）
                raw_text = "\n".join(str(ln.get("text", "")) for ln in text_lines)
                md_path.write_text(raw_text, encoding="utf-8")
                # 同时把行级数据 dump 出来供缓存命中时重建 PageOCR.text_lines
                lines_path = ocr_dir / "text_lines.jsonl"
                lines_path.write_text(
                    "\n".join(json.dumps(ln, ensure_ascii=False) for ln in text_lines),
                    encoding="utf-8",
                )
                markdown_content = raw_text
            else:
                image_labels = {"image", "chart"}
                if pipeline_kind == "structure":
                    image_labels.update({"figure", "table"})
                md_path, image_count = self._reorganize_output(
                    ocr_dir,
                    stem,
                    min_image_size,
                    image_regions=[item for item in geometry_coordinates
                                   if item["label"] in image_labels],
                )
                # _reorganize_output 已证明这是本轮 save_to_markdown 新建并
                # 提交的普通文件；禁止退回 res.text 或复用旧 result.mmd。
                markdown_content = md_path.read_text(encoding="utf-8")
                for index in range(image_count):
                    name = f"images/{index}.jpg"
                    crop_sha256[name] = _sha256_file(ocr_dir / name)
                geometry = (
                    self._persist_coordinate_artifacts(
                        geometry_result,
                        geometry_coordinates,
                        ocr_dir,
                        md_path,
                        img_path,
                        effective_unwarping=effective_unwarping,
                        expected_input=input_sha256, crop_sha256=crop_sha256,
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
                    input_sha256,
                )

            # CPU profile 不触碰 torch/cuda；GPU/VL 路径才清理 CUDA cache。
            if self._device != "cpu":
                self._clear_gpu_cache()

            if (_sha256_file(img_path) != input_sha256
                    or _input_version(img_path) != version):
                raise ValueError("OCR 输入在返回前发生变化")
            response: dict[str, object] = {
                "ok": True,
                "input_sha256": input_sha256,
                "crop_sha256": crop_sha256,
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
            print(f"OCR 失败: {exc}", file=sys.stderr)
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

            coordinates.append(
                {
                    "label": label,
                    "bbox": bbox,
                    "text": text,
                }
            )

        return coordinates

    @staticmethod
    def _extract_text_lines(res: object) -> list[dict[str, object]]:
        """从 PP-OCRv6 basic 结果对象提取行级 (bbox, text, score)。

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
            out.append(
                {
                    "bbox": [x1, y1, x2, y2],
                    "text": text,
                    "score": score,
                }
            )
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

            coordinates.append(
                {
                    "label": label,
                    "bbox": bbox,
                    "text": text,
                }
            )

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
        input_sha256: str,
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
                "input_sha256": input_sha256,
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
        expected_input: str,
        crop_sha256: dict[str, str],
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
            if input_sha256 != expected_input:
                raise ValueError("OCR 输入与本轮推理不符")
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
            if crop_sha256:
                manifest["crop_sha256"] = crop_sha256
            if coordinate_space == "derived":
                manifest["coordinate_image"] = image_path.name
                manifest["coordinate_image_sha256"] = coordinate_image_sha256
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
        if len(bbox_data) == 4 and all(isinstance(x, (int, float)) for x in bbox_data):
            return [
                int(bbox_data[0]),
                int(bbox_data[1]),
                int(bbox_data[2]),
                int(bbox_data[3]),
            ]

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
        *,
        image_regions: list[dict[str, object]] | None = None,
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
            dst_imgs.mkdir()

            # 过滤小图标 + 重命名
            img_files, removed_names, old_to_new = Worker._filter_and_rename_images(
                src_imgs,
                dst_imgs,
                min_image_size,
            )
            if not any(src_imgs.iterdir()):
                src_imgs.rmdir()
            image_count = len(img_files)

            # 更新 markdown 中的图片引用
            if dst_md.exists():
                md_text = dst_md.read_text(encoding="utf-8")
                md_text = Worker._update_image_refs_in_markdown(
                    md_text,
                    removed_names,
                    old_to_new,
                    image_regions=image_regions,
                )
                dst_md.write_text(md_text, encoding="utf-8")

        elif dst_md.exists():
            # 没有图片目录，只清理 markdown 中的引用路径
            md_text = dst_md.read_text(encoding="utf-8")
            md_text = Worker._update_image_refs_in_markdown(md_text, set(), {})
            dst_md.write_text(md_text, encoding="utf-8")
            if dst_imgs.is_symlink() or (dst_imgs.exists() and not dst_imgs.is_dir()):
                raise OSError("PaddleOCR images 产物不是普通目录")
            dst_imgs.mkdir(exist_ok=True)

        if dst_md.is_symlink() or not dst_md.is_file():
            raise OSError("本轮 result.mmd 不是普通文件")

        return dst_md, image_count

    @staticmethod
    def _filter_and_rename_images(
        images_dir: Path,
        destination: Path,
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
                img_file,
                min_image_size,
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
            # 在另一个空目录内接收数字新名，不能覆盖尚未移动的同名图片。
            img_files[idx] = img_file.rename(destination / new_name)

        return img_files, removed_names, old_to_new

    @staticmethod
    def _update_image_refs_in_markdown(
        md_text: str,
        removed_names: set[str],
        old_to_new: dict[str, str],
        *,
        image_regions: list[dict[str, object]] | None = None,
    ) -> str:
        """按真实引用一次映射旧名，正文中的示例和已改完的新名不参加替换。"""
        pattern = re.compile(
            r"""(?:imgs|images)/(?P<name>[^/"'<>\r\n]+?\.(?:jpe?g|png))(?=[)"'>\s]|$)""",
            re.I,
        )
        matches = list(pattern.finditer(md_text))
        if not matches:
            return md_text
        # Worker 在独立的 Paddle 环境中，不能导入后端包。只在临时解析副本
        # 加唯一的路径前缀，原目标保留，避免把原本语法无效的文字改成图片。
        marker = f"images/{uuid4().hex}/"
        order = _ImageOrder(marker)
        indexes = iter(range(len(matches)))
        marked = pattern.sub(lambda m: f"{marker}{next(indexes)}/{m[0]}", md_text)
        order.feed(_render_image_order(marked))
        order.close()
        if image_regions and len(order.indices) == len(image_regions):
            for region, index in zip(image_regions, order.indices, strict=True):
                if matches[index]["name"] in removed_names:
                    region["crop_filtered"] = True

        parts: list[str] = []
        cursor = 0
        filtered = marker + "filtered"
        for index in sorted(set(order.indices)):
            target = matches[index]
            name = target["name"]
            if name in removed_names:
                replacement = filtered
            elif name in old_to_new:
                replacement = "images/" + old_to_new[name]
            elif old_to_new or removed_names:
                raise ValueError("图片引用缺少对应的本轮裁图")
            else:
                replacement = "images/" + name
            parts.extend((md_text[cursor:target.start()], replacement))
            cursor = target.end()
        parts.append(md_text[cursor:])
        updated = "".join(parts)
        if filtered in updated:
            updated = Worker._remove_image_ref(updated, filtered)
        return updated

    @staticmethod
    def _is_image_too_small(
        img_path: Path,
        min_size: int,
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
    def _remove_image_ref(md_text: str, image_ref: str) -> str:
        """仅移除已核验的图标，不吞掉相邻正文或下一段代码的缩进。"""
        escaped = re.escape(image_ref)
        img = rf"<img\b[^>]*{escaped}[^>]*>"
        md_text = re.sub(
            rf"<div\b[^>]*>\s*{img}\s*</div>|{img}", "", md_text, flags=re.I,
        )
        md_text = re.sub(
            rf"""!\[[^\]\r\n]*\]\(\s*<?{escaped}>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""",
            "", md_text,
        )
        # 引用式图片可能共享一个定义，保留图注，目标置空。
        return md_text.replace(f"<{image_ref}>", "<>").replace(image_ref, "<>")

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
                "structure_text_det_box_thresh",
                0.3,
            )
            unclip_raw = request.get(
                "structure_text_det_unclip_ratio",
                1.1,
            )
            limit_len_raw = request.get(
                "structure_text_det_limit_side_len",
                3072,
            )
            limit_type_raw = request.get(
                "structure_text_det_limit_type",
                "max",
            )
            doc_unwarping_raw = request.get(
                "paddle_use_doc_unwarping",
                False,
            )
            _send(
                worker.handle_initialize(
                    server_url=str(request.get("server_url", "")),
                    server_model_name=str(request.get("server_model_name", "")),
                    server_model_dir=str(request.get("server_model_dir", "")),
                    pipeline=str(request.get("pipeline", "vl")),
                    pipeline_version=str(request.get("pipeline_version", "v1.6")),
                    device=str(request.get("device", "")),
                    cpu_threads=(
                        int(cpu_threads_raw)
                        if isinstance(cpu_threads_raw, (int, float))
                        else 0
                    ),
                    structure_layout_model=str(
                        request.get(
                            "structure_layout_model",
                            "PP-DocLayout_plus-L",
                        )
                    ),
                    structure_layout_model_dir=str(
                        request.get("structure_layout_model_dir", "")
                    ),
                    structure_text_det_model=str(
                        request.get(
                            "structure_text_det_model",
                            "PP-OCRv6_medium_det",
                        )
                    ),
                    structure_text_det_model_dir=str(
                        request.get("structure_text_det_model_dir", "")
                    ),
                    structure_text_rec_model=str(
                        request.get(
                            "structure_text_rec_model",
                            "PP-OCRv6_medium_rec",
                        )
                    ),
                    structure_text_rec_model_dir=str(
                        request.get("structure_text_rec_model_dir", "")
                    ),
                    basic_text_det_model=str(
                        request.get(
                            "basic_text_det_model",
                            "PP-OCRv6_medium_det",
                        )
                    ),
                    basic_text_det_model_dir=str(
                        request.get("basic_text_det_model_dir", "")
                    ),
                    basic_text_rec_model=str(
                        request.get(
                            "basic_text_rec_model",
                            "PP-OCRv6_medium_rec",
                        )
                    ),
                    basic_text_rec_model_dir=str(
                        request.get("basic_text_rec_model_dir", "")
                    ),
                    vl_layout_model=str(
                        request.get("vl_layout_model", "PP-DocLayoutV3")
                    ),
                    vl_layout_model_dir=str(request.get("vl_layout_model_dir", "")),
                    doc_unwarping_model=str(
                        request.get("doc_unwarping_model", "UVDoc")
                    ),
                    doc_unwarping_model_dir=str(
                        request.get("doc_unwarping_model_dir", "")
                    ),
                    profile_path=str(request.get("profile_path", "")),
                    profile_id=str(request.get("profile_id", "")),
                    profile_revision=str(request.get("profile_revision", "")),
                    profile_manifest_digest=str(
                        request.get("profile_manifest_digest", "")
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
                ),
                seq=seq,
            )
        elif cmd == "ocr":
            min_img_raw = request.get("min_image_size", 0)
            min_img = int(min_img_raw) if isinstance(min_img_raw, (int, float)) else 0
            unwarping_raw = request.get("use_doc_unwarping")
            use_doc_unwarping = (
                unwarping_raw if isinstance(unwarping_raw, bool) else None
            )
            include_quality_evidence_raw = request.get(
                "include_quality_evidence",
                False,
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
