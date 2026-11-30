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

"""结构化 PII 正则检测与替换

各规则读取原文，以原文位置合并相交命中，再一次性替换。
"""

from __future__ import annotations

import ipaddress
import re
import shlex
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from itertools import chain

from docrestore.models import RedactionRecord
from docrestore.pipeline.config import PIIConfig
from docrestore.privacy.aliases import RedactedText, generated_ranges
from docrestore.privacy.markup import (
    MarkdownBlocks,
    contains_source_range,
    editable_source_ranges,
    multiline_content_ranges,
    structured_blocks,
    structured_value_ranges,
)

# --- 正则模式 ---

# 手机号：+86 前缀可选，1[3-9] 开头，中间可有空格/短横线
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d[-\s]?\d{4}[-\s]?\d{4}(?!\d)"
)

# 邮箱
_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
)

# 身份证号（18 位）：6 位地址码 + 出生日期 + 3 位顺序码 + 校验位
_ID_CARD_RE = re.compile(
    r"(?<!\d)"
    r"[1-9]\d{5}"
    r"(?:19|20)\d{2}"
    r"(?:0[1-9]|1[0-2])"
    r"(?:0[1-9]|[12]\d|3[01])"
    r"\d{3}[\dXx]"
    r"(?!\d)"
)

# 银行卡号（16-19 位数字，中间可有空格/短横线）
_BANK_CARD_RE = re.compile(
    r"(?<!\d)"
    r"\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}"
    r"(?:[-\s]?\d{1,3})?"
    r"(?!\d)"
)

# 凭据键值对：label 锚定（password=/token:/账号: 等），只替换 value、保留 label。
# label 全锚定，避免误伤普通词；value 支持引号包裹，未包裹时止于空白/引号/分隔符。
# 不收纳裸 ``key``/``user``（"key features"/"user manual" 等高频正文误报）。
_CRED_LABEL_RE = re.compile(
    r"(?:password|passwd|pwd|secret(?:[_-]?key)?|api[_-]?key|access[_-]?key"
    r"|token|username|account|密码|口令|私钥|密钥|用户名|账号|账户)"
    r"\s*[:：=]",
    re.IGNORECASE,
)
_SHELL_WORD_PART = (
    r"(?:'[^'\r\n]*'|"
    r'"(?:[^"\\\r\n]|\\[^\r\n])*"'
    r"""|\\[^\r\n]|[^\s'"`\\;,&|<>()#\]}])"""
)
_SHELL_WORD_END = r"""(?=$|[\s`;,&|<>)#\]}])"""
_ESCAPED_SINGLE = r"""'(?P<single>(?:[^'\\\r\n]|\\[^\r\n])*)'"""
_ESCAPED_LITERAL = re.compile(_ESCAPED_SINGLE)
_ESCAPED_SINGLE_VALUE = re.compile(_ESCAPED_SINGLE + _SHELL_WORD_END)
_LINE_END = re.compile(r"[\r\n]")
_CRED_VALUE_RE = re.compile(
    r"\s*"
    r'(?:"(?P<double>(?:[^"\\\r\n]|\\[^\r\n])*)"'
    # POSIX 赋值由相邻的引号片段与裸字符组成一个词。单引号内部没有转义。
    rf"|(?P<shell>'[^'\r\n]*'{_SHELL_WORD_PART}*){_SHELL_WORD_END}"
    # 文档也包含使用反斜杠转义撇号的字符串，不能构成完整 shell 词时按该语法读取。
    rf"|{_ESCAPED_SINGLE}"
    r"|(?P<ticks>`+)(?!`)(?P<code>[^\r\n]+?)(?<!`)(?P=ticks)(?!`)"
    r"""|['"`]+(?P<unclosed>[^\r\n]*)"""
    r"""|(?P<raw>[^\s'";,&]+))""",
)


# URL 内联凭据：替换 user:pass，保留 scheme 和 @host。
# 形如 scheme://user:pass@host  pragma: allowlist secret
_URL_CRED_RE = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)"
    r"(?P<cred>[^/\s:@]+:[^/\s:@]+)@"
)

# 已知高置信 token 格式（无需 label）：OpenAI sk- / GitHub gh?_ / AWS AKIA / JWT。
# 前置非字母数字断言防止匹配到 ``task-xxxx`` 之类词内子串。
_TOKEN_FORMAT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"(?:"
    r"sk-[A-Za-z0-9]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r")"
)

# user@host 连接目标（scp/ssh/rsync 目标，无 scheme / 无 password）。user 常含
# 人名（如 qiangming@host），整体脱。只接两类：user@IPv4、user@单 label 主机名
# （无点）。**带点的 FQDN / 邮箱域名（user@a.b.com）一律不收**——交给邮箱步骤；
# 这样即便用户关掉 redact_email，user@domain.com 也不会被 host 误切成
# [主机地址].com。主机名分支末尾 lookahead 拦住 FQDN 前缀；lookbehind 排除
# @/./-/词字符，避免匹配 a.b@c 中段或路径内片段。
_HOST_TARGET_RE = re.compile(
    r"(?<![\w@./-])"
    r"[A-Za-z0-9_][A-Za-z0-9._-]*@"
    r"(?:"
    r"\d{1,3}(?:\.\d{1,3}){3}"                      # IPv4
    r"|[A-Za-z][A-Za-z0-9-]*(?![A-Za-z0-9.-])"      # 单 label 主机名（无 TLD）
    r")"
    r"(?::\d{1,5})?"                               # 可选端口
)

# 内部 URL：私有内网 IP（10/172.16-31/192.168/127）的 URL 一律脱；host 命中
# sensitive_url_domains（用户配置后缀，如 antfin.com）的也脱。支持无 scheme 的
# 裸域名（OCR 文档常无 http://）。回调按 host 判定，非私有 / 非敏感域名原样保留，
# 不误伤公网链接。host 域名分支要求 ≥1 个点（FQDN），避免吞普通词。
_URL_HOST_RE = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"""(?:(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*://)(?:[^/\s"'@`<>?#]+@)?|(?P<suffix>\*?\.))?"""
    r"(?P<host>"
    r"\[[0-9A-Fa-f:.]+\]"                       # [IPv6] 含 :: 压缩 / IPv4-mapped
    r"|\d{1,3}(?:\.\d{1,3}){3}(?![a-zA-Z0-9_]|\.[\w-]|-(?!\d))"  # IPv4
    r"|[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+"  # FQDN（≥1 点）
    r")"
    r"(?::\d{1,5})?"
)
_URL_TAIL_RE = re.compile(r"""[/?#](?:\[[0-9A-Fa-f:.]+\]|[^\s"'`<>)）】\]])*""")


def _host_matches_domains(host: str, domains: list[str]) -> bool:
    """host 等于某敏感域名或为其子域（大小写无关的后缀匹配）。"""
    host_l = host.lower().rstrip(".")
    for raw in domains:
        d = raw.strip().lower().lstrip(".")
        if not d:
            continue
        if host_l == d or host_l.endswith("." + d):
            return True
    return False


def _is_internal_ip(host: str) -> bool:
    """host 是私有 / 回环 IP（IPv4 或 ``[IPv6]``）。非 IP 形态返回 False。"""
    candidate = host
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]  # 去 URL 里的 IPv6 方括号
    candidate = candidate.split("%", 1)[0]  # 去 IPv6 scope id（fe80::1%eth0）
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def _normalize_digits(raw: str) -> str:
    """去掉空格和短横线，只保留数字和 Xx。"""
    return re.sub(r"[-\s]", "", raw)


def _is_valid_phone(raw: str) -> bool:
    """归一化后验证手机号格式。"""
    digits = _normalize_digits(raw)
    # 去掉可能的 +86 前缀
    if digits.startswith("+86"):
        digits = digits[3:]
    elif digits.startswith("86"):
        digits = digits[2:]
    return bool(re.fullmatch(r"1[3-9]\d{9}", digits))


def _luhn_check(card_number: str) -> bool:
    """Luhn 校验算法验证银行卡号。"""
    digits = [int(d) for d in card_number]
    # 从右向左，偶数位（从 1 开始计数）乘以 2
    checksum = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
    return checksum % 10 == 0


def redact_structured_pii(
    text: str,
    config: PIIConfig,
    *,
    extra_spans: Iterable[RedactionSpan] = (),
    applied_spans: list[RedactionSpan] | None = None,
    blocks: MarkdownBlocks | None = None,
    protected_ranges: tuple[tuple[int, int], ...] = (),
) -> tuple[str, list[RedactionRecord]]:
    """正则替换结构化 PII，返回 (脱敏文本, 记录列表)。

    相交命中共用一个替换区间。覆盖范围最大的规则决定占位符，范围相同则按
    凭据、身份证、邮箱、连接目标、手机号、银行卡、内链的既有优先级决定。
    """
    if blocks is None:
        blocks = structured_blocks(text)
    editable = tuple(editable_source_ranges(len(text), protected_ranges))
    spans = list(structured_spans_in(text, config, blocks, editable))
    spans.extend(
        span for span in extra_spans
        if contains_source_range(editable, span.start, span.end)
    )
    return apply_redaction_spans(text, spans, applied_spans=applied_spans)


def structured_spans_in(
    text: str, config: PIIConfig, blocks: MarkdownBlocks,
    ranges: Iterable[tuple[int, int]],
) -> Iterator[RedactionSpan]:
    """按来源范围收集结构化命中，保留整份输入的坐标。"""
    for start, end in ranges:
        for left, right in structured_value_ranges(blocks.table_rows, start, end):
            yield from _structured_spans(text, config, blocks, left, right)


def _structured_spans(
    text: str, config: PIIConfig, blocks: MarkdownBlocks, start: int, end: int,
) -> Iterator[RedactionSpan]:
    """只在当前可编辑区间识别结构化值，保留原文坐标。"""
    auth_ranges: list[tuple[int, int]] = []
    if config.redact_credential:
        auth_ranges = [
            match.span("cred") for match in _URL_CRED_RE.finditer(text, start, end)
        ]
        for left, right in chain(
            _credential_ranges(text, blocks, start, end), auth_ranges,
        ):
            yield RedactionSpan(
                left, right, "credential", config.credential_placeholder,
            )
    steps = (
        (config.redact_id_card, _ID_CARD_RE, "id_card", config.id_card_placeholder),
        (config.redact_email, _EMAIL_RE, "email", config.email_placeholder),
        (config.redact_host, _HOST_TARGET_RE, "host", config.host_placeholder),
        (config.redact_phone, _PHONE_RE, "phone", config.phone_placeholder),
        (
            config.redact_bank_card, _BANK_CARD_RE,
            "bank_card", config.bank_card_placeholder,
        ),
    )
    for enabled, pattern, kind, placeholder in steps:
        if not enabled:
            continue
        yield from (
            RedactionSpan(match.start(), match.end(), kind, placeholder)
            for match in pattern.finditer(text, start, end)
            if _valid_structured_match(kind, match)
            and not (
                kind in {"email", "host"}
                and _inside_url_auth(match.start(), auth_ranges)
            )
        )
    if config.redact_internal_url:
        for left, right in _internal_url_ranges(text, config, start, end):
            yield RedactionSpan(
                left, right, "internal_url", config.internal_url_placeholder,
            )


def _ipv4(host: str) -> bool:
    try:
        ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        return False
    return True


def _internal_url_ranges(
    text: str, config: PIIConfig, start: int, end: int,
) -> Iterator[tuple[int, int]]:
    """逐个检查主机。公开 URL 内显式嵌入的地址仍在当前扫描范围中。"""
    position = start
    query_start = outer_end = start
    ipv4_range_start = -1
    while match := _URL_HOST_RE.search(text, position, end):
        position = match.end()
        host = match.group("host")
        after_hyphen = match.start() > start and text[match.start() - 1] == "-"
        if (after_hyphen and not host.startswith("[")
                and (match.start() != ipv4_range_start or not _ipv4(host))):
            continue
        ipv4_range_start = (
            position + 1 if text.startswith("-", position) and _ipv4(host) else -1
        )
        if match.start() < outer_end and not match.group("scheme"):
            # 公网路径里的 IP 形文件名或域名形目录仍属于该路径。无 scheme 的
            # 嵌套目标须从参数值起始处独立成址。
            if match.start() < query_start or text[match.start() - 1] not in "=?&":
                continue
        if _is_internal_ip(host) or _host_matches_domains(
            host, config.sensitive_url_domains,
        ):
            limit = end
            if query_start <= match.start() < outer_end:
                # 外层查询参数中的明文目标止于其参数边界，后续参数独立检查。
                amp = text.find("&", position, outer_end)
                limit = amp if amp >= 0 else outer_end
            tail = _URL_TAIL_RE.match(text, position, limit)
            if tail:
                position = tail.end()
            # 代理列表的点和通配符属于配置语法，保留它们，只替换主机值。
            yield match.start("host") if match["suffix"] else match.start(), position
        elif match.start() >= outer_end:
            tail = _URL_TAIL_RE.match(text, position, end)
            outer_end = tail.end() if tail else position
            query = text.find("?", position, outer_end)
            query_start = query + 1 if query >= 0 else outer_end


def _inside_url_auth(position: int, ranges: list[tuple[int, int]]) -> bool:
    """URL 中的 pass@host 是认证语法，不能当作邮箱或 SSH 目标吞掉公开主机名。"""
    index = bisect_left(ranges, (position + 1,)) - 1
    return index >= 0 and position < ranges[index][1]


@dataclass(frozen=True)
class RedactionSpan:
    """已确认的原文替换范围。"""

    start: int
    end: int
    kind: str
    placeholder: str
    method: str = "regex"


def _merged_spans(spans: Iterable[RedactionSpan]) -> Iterator[RedactionSpan]:
    """相交命中归并为一个逻辑值，取最长命中的类别和占位符。"""
    ordered = sorted(spans, key=lambda span: (span.start, -span.end))
    index = 0
    while index < len(ordered):
        chosen = ordered[index]
        start, end = chosen.start, chosen.end
        index += 1
        while index < len(ordered) and ordered[index].start < end:
            candidate = ordered[index]
            end = max(end, candidate.end)
            if candidate.end - candidate.start > chosen.end - chosen.start:
                chosen = candidate
            index += 1
        yield replace(chosen, start=start, end=end)


def apply_redaction_spans(
    text: str, spans: list[RedactionSpan],
    *, applied_spans: list[RedactionSpan] | None = None,
) -> tuple[str, list[RedactionRecord]]:
    """按逻辑命中计数，按实际可编辑的物理区间写回并投影。"""
    previous = generated_ranges(text)
    matches = _merged_spans(
        span for span in spans if text[span.start:span.end] != span.placeholder
        and not contains_source_range(previous, span.start, span.end)
    )
    edits: list[RedactionSpan] = []
    counts: Counter[tuple[str, str, str]] = Counter()
    for hit in matches:
        if hit.kind != "custom_word" and _LINE_END.search(text, hit.start, hit.end):
            edits.extend(
                replace(hit, start=a, end=b)
                for a, b in multiline_content_ranges(text, hit.start, hit.end)
            )
        else:
            edits.append(hit)
        counts[hit.kind, hit.placeholder, hit.method] += 1
    if not edits:
        return text, []
    if applied_spans is not None:
        applied_spans.extend(edits)
    parts: list[str] = []
    generated: list[tuple[int, int]] = []
    copied = prior = shift = 0
    for edit in edits:
        start, end = edit.start, edit.end
        parts.extend((text[copied:start], edit.placeholder))
        while prior < len(previous) and previous[prior][1] <= start:
            left, right = previous[prior]
            generated.append((left + shift, right + shift))
            prior += 1
        while prior < len(previous) and previous[prior][0] < end:
            prior += 1
        if edit.placeholder:
            generated.append((start + shift, start + shift + len(edit.placeholder)))
        shift += len(edit.placeholder) - (end - start)
        copied = end
    parts.append(text[copied:])
    generated.extend((left + shift, right + shift) for left, right in previous[prior:])
    return RedactedText("".join(parts), generated), [
        RedactionRecord(
            kind=kind,
            method=method,
            placeholder=placeholder,
            count=count,
        )
        for (kind, placeholder, method), count in counts.items()
    ]


def _valid_structured_match(kind: str, match: re.Match[str]) -> bool:
    """过滤需要额外校验的正则候选。"""
    if kind == "phone":
        return _is_valid_phone(match.group())
    if kind == "bank_card":
        digits = _normalize_digits(match.group())
        return len(digits) >= 16 and _luhn_check(digits)
    return True


def redact_tokens_only_pii(
    text: str,
    config: PIIConfig,
    *, extra_spans: Iterable[RedactionSpan] = (),
    applied_spans: list[RedactionSpan] | None = None,
) -> tuple[str, list[RedactionRecord]]:
    """仅替换高置信密钥 token（``sk-`` / ``gh?_`` / ``AKIA`` / JWT），其余正则不跑。

    给**代码正文**用：固定前缀 + 20+ 字符的 token 格式碰不到正常代码，却拦得住
    硬编码 API key；而 KV 凭据 / 手机 / 邮箱 / 卡 / host / url 等全量正则会把
    ``password = get_secret()`` 之类正常代码改坏（见 pii-unification.md §4.2），
    故正文不跑。受 ``config.redact_credential`` 开关控制（token 属凭据类）。
    """
    spans = [
        RedactionSpan(m.start(), m.end(), "credential", config.credential_placeholder)
        for m in _TOKEN_FORMAT_RE.finditer(text)
    ] if config.redact_credential else []
    spans.extend(extra_spans)
    return apply_redaction_spans(text, spans, applied_spans=applied_spans)


def _shell_value_range(
    text: str, blocks: MarkdownBlocks, left: int, right: int, end: int,
) -> tuple[int, int, int]:
    """优先保留完整 shell 词后的命令。另一种引号语法可解释 shell 无法闭合的行。"""
    style = blocks.quote_style(left)
    if style == "escaped" and (literal := _ESCAPED_LITERAL.match(text, left, end)):
        start, stop = literal.span("single")
        return start, stop, literal.end()
    if text[right - 1] != "'":
        return left, right, right
    if style is None and text[right - 2:right] == "\\'" and right < end:
        escaped = _ESCAPED_SINGLE_VALUE.match(text, left, end)
        if escaped and escaped.end() > right:
            # 两种词法均找到了闭引号，检查剩下的是完整 shell 命令还是字符串的后半段。
            newline = _LINE_END.search(text, right, end)
            remainder = text[right:newline.start() if newline else end]
            try:
                shlex.split(remainder, comments=True)
            except ValueError:
                start, stop = escaped.span("single")
                return start, stop, escaped.end()
    return left + 1, right - 1, right


def _credential_ranges(
    text: str, blocks: MarkdownBlocks, start: int, end: int,
) -> Iterator[tuple[int, int]]:
    """在调用方已经划定的文本范围内解析凭据的键和值。"""
    position = start
    while (label := _CRED_LABEL_RE.search(text, position, end)) is not None:
        position = label.end()
        match = _CRED_VALUE_RE.match(text, position, end)
        if match is None:
            continue
        position = match.end()
        group = match.lastgroup
        assert group is not None
        left, right = match.span(group)
        if group == "shell":
            left, right, position = _shell_value_range(text, blocks, left, right, end)
        if group == "unclosed":
            right = left + len(text[left:right].rstrip(" \t"))
        if left < right:
            yield left, right
    yield from (match.span() for match in _TOKEN_FORMAT_RE.finditer(text, start, end))
