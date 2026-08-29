# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""D0 契约统一使用的严格 JSON 与域分离 SHA-256。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
import hashlib
import json
import unicodedata
from typing import TypeAlias

from pydantic import BaseModel


MAX_CONTRACT_JSON_BYTES = 16 * 1024 * 1024
MAX_CANONICAL_DEPTH = 64
MAX_CANONICAL_NODES = 100_000
MAX_CANONICAL_STRING_CHARS = 8 * 1024 * 1024
MIN_SIGNED_64 = -(2**63)
MAX_SIGNED_64 = 2**63 - 1

CanonicalScalar: TypeAlias = None | bool | int | str
CanonicalValue: TypeAlias = (
    CanonicalScalar | list["CanonicalValue"] | dict[str, "CanonicalValue"]
)


class CanonicalContractError(ValueError):
    """输入无法形成 D0 canonical JSON。"""


def _reject_duplicate_members(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise CanonicalContractError("JSON object 包含重复 member")
        result[key] = value
    return result


def _reject_float(_value: str) -> object:
    raise CanonicalContractError("D0 canonical JSON 禁止 float")


def _reject_constant(_value: str) -> object:
    raise CanonicalContractError("D0 canonical JSON 禁止非标准数值")


def _bounded_integer(value: str) -> int:
    parsed = int(value)
    if parsed < MIN_SIGNED_64 or parsed > MAX_SIGNED_64:
        raise CanonicalContractError("JSON integer 超出 signed 64-bit")
    return parsed


def _validate_string(value: str) -> str:
    if len(value) > MAX_CANONICAL_STRING_CHARS:
        raise CanonicalContractError("字符串超过长度上限")
    if unicodedata.normalize("NFC", value) != value:
        raise CanonicalContractError("字符串必须已经是 Unicode NFC")
    for character in value:
        codepoint = ord(character)
        if 0xD800 <= codepoint <= 0xDFFF:
            raise CanonicalContractError("字符串包含孤立 surrogate")
    return value


def _normalise(  # noqa: C901
    value: object,
    *,
    _depth: int = 0,
    _nodes: list[int] | None = None,
) -> CanonicalValue:
    if _depth > MAX_CANONICAL_DEPTH:
        raise CanonicalContractError("JSON 超过 depth 上限")
    nodes = _nodes if _nodes is not None else [0]
    nodes[0] += 1
    if nodes[0] > MAX_CANONICAL_NODES:
        raise CanonicalContractError("JSON 超过 node/entry 上限")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value < MIN_SIGNED_64 or value > MAX_SIGNED_64:
            raise CanonicalContractError("integer 超出 signed 64-bit")
        return value
    if isinstance(value, float):
        raise CanonicalContractError("D0 canonical JSON 禁止 float")
    if isinstance(value, str):
        return _validate_string(value)
    if isinstance(value, Enum):
        return _normalise(value.value, _depth=_depth, _nodes=nodes)
    if isinstance(value, BaseModel):
        return _normalise(
            value.model_dump(mode="json", by_alias=True),
            _depth=_depth,
            _nodes=nodes,
        )
    if isinstance(value, Mapping):
        normalised: dict[str, CanonicalValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalContractError("JSON object key 必须是 string")
            validated_key = _validate_string(key)
            if validated_key in normalised:
                raise CanonicalContractError("规范化后 object key 重复")
            normalised[validated_key] = _normalise(
                item,
                _depth=_depth + 1,
                _nodes=nodes,
            )
        return normalised
    if isinstance(value, Sequence) and not isinstance(
        value,
        bytes | bytearray | memoryview | str,
    ):
        return [_normalise(item, _depth=_depth + 1, _nodes=nodes) for item in value]
    raise CanonicalContractError(
        f"canonical JSON 不支持类型 {type(value).__name__}",
    )


def strict_json_loads(
    raw: bytes,
    *,
    max_bytes: int = MAX_CONTRACT_JSON_BYTES,
) -> CanonicalValue:
    """解析无 BOM、无重复 member、无 float 的严格 UTF-8 JSON。"""
    if len(raw) > max_bytes:
        raise CanonicalContractError("JSON 超过大小上限")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise CanonicalContractError("JSON 不得包含 UTF-8 BOM")
    try:
        text = raw.decode("utf-8", errors="strict")
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_members,
            parse_float=_reject_float,
            parse_int=_bounded_integer,
            parse_constant=_reject_constant,
        )
    except CanonicalContractError:
        raise
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise CanonicalContractError("JSON 损坏或不是严格 UTF-8") from exc
    return _normalise(parsed)


def canonical_json_bytes(value: object) -> bytes:
    """按 D0 规则返回无空白、无末尾换行的 canonical UTF-8 JSON。"""
    normalised = _normalise(value)
    return json.dumps(
        normalised,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def canonical_digest(domain: str, payload: object) -> str:
    """计算版本化 domain 与 typed payload 的完整小写 SHA-256。"""
    _validate_string(domain)
    if not domain or len(domain) > 128:
        raise CanonicalContractError("digest domain 长度无效")
    encoded = canonical_json_bytes({"domain": domain, "payload": payload})
    return hashlib.sha256(encoded).hexdigest()


def exact_bytes_sha256(raw: bytes) -> str:
    """对 catalog/raw legacy 等要求保留原始 bytes 的输入计算摘要。"""
    return hashlib.sha256(raw).hexdigest()


def as_canonical_mapping(value: object) -> dict[str, CanonicalValue]:
    """把模型/映射归一为 JSON object，供 schema bundle 导出复用。"""
    normalised = _normalise(value)
    if not isinstance(normalised, dict):
        raise CanonicalContractError("契约根必须是 JSON object")
    return normalised


__all__ = [
    "CanonicalContractError",
    "CanonicalValue",
    "MAX_CANONICAL_DEPTH",
    "MAX_CANONICAL_NODES",
    "MAX_CANONICAL_STRING_CHARS",
    "MAX_CONTRACT_JSON_BYTES",
    "as_canonical_mapping",
    "canonical_digest",
    "canonical_json_bytes",
    "exact_bytes_sha256",
    "strict_json_loads",
]
