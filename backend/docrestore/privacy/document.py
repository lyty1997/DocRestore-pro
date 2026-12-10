# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""文档实体脱敏：规则字段与模型命中均使用原文位置。"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from bisect import bisect_left
from collections.abc import Collection, Iterator
from dataclasses import dataclass, replace
from itertools import chain
from typing import Literal

from docrestore.models import RedactionRecord
from docrestore.pipeline.config import PIIConfig
from docrestore.privacy.aliases import RedactedText, generated_ranges
from docrestore.privacy.markup import (
    DocumentBody,
    MarkdownBlocks,
    MarkdownTableRow,
    contains_source_range,
    editable_source_ranges,
    markdown_blocks,
    structured_blocks,
    mask_source_ranges,
    mask_structure,
    multiline_content_ranges,
    visible_field_line,
)
from docrestore.privacy.ner import EntityKind, EntityOccurrence, get_detector
from docrestore.privacy.patterns import _EMAIL_RE, RedactionSpan, apply_redaction_spans
from docrestore.privacy.redactor import EntityLexicon, PIIRedactor, _looks_like_name

logger = logging.getLogger(__name__)

_PERSON_FIELD = (
    r"authors?|full[ \t]+name|presenter|speaker|姓名|作者|署名|签名|"
    r"(?:审批|答辩|汇报|报告|主讲|演讲|联系|负责)人"
)
_ORG_FIELD = r"affiliation|organi[sz]ation|作者单位|单位名称|机构名称|所属机构|单位"
_AMBIGUOUS_ORG_FIELDS = {"单位", "organization", "organisation"}
_FIELD_LINES = re.compile(r"[^\r\n]+")
_FIELD_LABEL = re.compile(rf"(?:{_PERSON_FIELD}|{_ORG_FIELD})", re.IGNORECASE)
_FIELD_RE = re.compile(
    rf"^[ \t]*(?P<leading_pipe>\|[ \t]*)?"
    rf"(?:(?P<person>{_PERSON_FIELD})|(?P<org>{_ORG_FIELD}))"
    r"[ \t]*(?P<separator>[:：]|\|)[ \t]*(?P<value>[^|\r\n]+)",
    re.IGNORECASE | re.MULTILINE,
)
_SENTENCE_END_RE = re.compile(r"[。！？；;]|(?<!\b[A-Z])[.!?](?=[ \t]|$)")
_NAME_PREFIX_RE = re.compile(r"\b(?:Dr|Mr|Mrs|Ms|Prof|Rev|St|Ste|Mt|Ft|Univ)\.$")
_ORG_SUFFIX_RE = re.compile(r"(?:公司|集团|大学|学院|研究院|研究所|中心|协会|委员会)$")
_ENGLISH_ORG_NAME_RE = re.compile(
    r"[A-Z][\w&.'’-]*(?:[ \t]+(?:[A-Z][\w&.'’-]*|of|for|and|the|&))*",
)
_ENGLISH_ORG_MARKER_RE = re.compile(
    r"^(?:University|Institute|College|Department|Agency) of "
    r"|[ \t](?:Inc|LLC|Ltd|Corp|GmbH|Company|Group|University|College|Institute"
    r"|Laboratory|Labs|Foundation|Association|Center|Centre|Agency|Authority)\.?$",
)
_NAME_WORD_RE = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*\.?")
_NAME_PARTICLES = frozenset({"al", "da", "de", "del", "di", "la", "van", "von"})
_TRAILING_ANNOTATION = re.compile(
    r"[ \t]*(?:（([^（）\r\n]+)）|\(([^()\r\n]+)\))[ \t]*$",
)
_DETACHED_SIGNATURE = re.compile(
    rf"^[ \t]*(?:{_PERSON_FIELD})[ \t]*[:：][ \t]*\r?\n(?:[ \t]*\r?\n)?"
    r"[ \t]*(?P<name>[^|\r\n]+?)[ \t]*$", re.IGNORECASE | re.MULTILINE,
)
_ROLE_ANNOTATION = re.compile(
    r"(?:博士|硕士|本科|学士|研究生|教授|副教授|工程师|讲师|学生|"
    r"Ph\.?D\.?|presenter|speaker)",
    re.IGNORECASE,
)
_CONTACT_CREDIT = re.compile(
    r"(?<![\w-])"
    r"(?:author|maintainer|from|to|(?:signed-off|co-authored|reviewed|acked|tested)-by|作者|联系人)"
    r"[ \t]*[:：][ \t]*(?P<name>[^<>|\r\n]{1,80}?)[ \t]+"
    rf"<(?:mailto:)?{_EMAIL_RE.pattern}>", re.IGNORECASE | re.MULTILINE,
)
_CONTACT_HANDLE = re.compile(r"@?[\w]+(?:[.-][\w]+)*")
_COPYRIGHT_OWNER = re.compile(
    r"(?i:\bcopyright|©)[ \t]*(?:\([cC]\)|©)?[ ,\t]*\d{4}(?:[-–]\d{4})?[ ,\t]+"
    r"(?:(?P<account>@[\w]+(?:[-.][\w]+)*)(?![/\w])|"
    r"(?P<company>(?:[A-Z][\w&'’-]*[., \t]+){1,8}"
    r"(?:Company|Corporation|Ltd|Limited|Inc|LLC|GmbH))\b)",
)

DocumentCheck = Literal["disabled", "complete", "review_required", "incomplete"]


@dataclass(frozen=True)
class DocumentRedaction:
    """脱敏正文、检查状态和复核范围。复核范围始终相对输入原文。"""

    text: str
    status: DocumentCheck
    records: tuple[RedactionRecord, ...] = ()
    review_spans: tuple[EntityOccurrence, ...] = ()
    applied_spans: tuple[RedactionSpan, ...] = ()
    review_ids: tuple[str, ...] = ()  # 与 review_spans 一一对应。
    #: 合并重叠规则之前的实体证据，不能当作最终实际编辑。
    entity_evidence: tuple[RedactionSpan, ...] = ()
    #: 用户在这份完整输入上放行的精确模型命中，仅供本机投影。
    reviewed_spans: tuple[EntityOccurrence, ...] = ()

    def project(self, source: str, start: int, end: int) -> str | None:
        """把已执行的编辑投影到原文子区间，无法完整覆盖的子区间不发布。"""
        if self.status in ("incomplete", "review_required"):
            return None
        index = bisect_left(self.applied_spans, start + 1, key=lambda span: span.end)
        parts: list[str] = []
        cursor = start
        while index < len(self.applied_spans):
            span = self.applied_spans[index]
            if span.start >= end:
                break
            if span.start < start or span.end > end:
                return None
            parts.extend((source[cursor:span.start], span.placeholder))
            cursor = span.end
            index += 1
        parts.append(source[cursor:end])
        return "".join(parts)


def _looks_like_signature(value: str) -> bool:
    """字段值须能单独成立，避免把后续正文当作姓名。"""
    value = unicodedata.normalize("NFC", value)
    if any(ch.lower() != ch.upper() for ch in value):
        if _NAME_PREFIX_RE.fullmatch(value.rstrip(".") + "."):
            return False
        words = value.split()
        return 0 < len(words) <= 5 and words[0] not in _NAME_PARTICLES and all(
            word in _NAME_PARTICLES or (
                _NAME_WORD_RE.fullmatch(word)
                and (word[0].isupper() or (word[:2] in {"d'", "d’", "l'", "l’"}
                                           and word[2:3].isupper()))
            )
            for word in words
        )
    return len(value) <= 8 and all(
        ch.isalpha() or ch in " ·・-’'" for ch in value
    )


def _is_reliable_field_name(value: str, kind: EntityKind, label: str) -> bool:
    """可靠字段仍须满足名称形态。有歧义的机构标签另需机构标志。"""
    if not _looks_like_name(value) or any(ch in value for ch in "*~"):
        return False
    if kind == "person_name":
        return _looks_like_signature(value)
    if label.casefold() not in _AMBIGUOUS_ORG_FIELDS:
        return True
    return bool(_ORG_SUFFIX_RE.search(value) or (
        _ENGLISH_ORG_NAME_RE.fullmatch(value) and _ENGLISH_ORG_MARKER_RE.search(value)
    ))


def _name_parts(match: re.Match[str], kind: EntityKind) -> Iterator[tuple[int, int]]:
    """返回名称与可能的括注别名的可见范围，保留括号、编号和说明。"""
    raw = match["value"]
    raw = raw[:_entity_before_sentence(raw)]
    annotation = _TRAILING_ANNOTATION.search(raw) if kind == "person_name" else None
    main = raw[:annotation.start()] if annotation else raw
    if not _is_reliable_field_name(main.strip(), kind, match["org"] or ""):
        return
    offset = match.start("value")
    yield offset + len(main) - len(main.lstrip()), offset + len(main.rstrip())
    if annotation:
        group = 1 if annotation[1] is not None else 2
        alias = annotation[group]
        spelling = alias.strip()
        if not _ROLE_ANNOTATION.fullmatch(spelling) and _looks_like_signature(spelling):
            start = offset + annotation.start(group)
            yield start + len(alias) - len(alias.lstrip()), start + len(alias.rstrip())


def _credit_occurrences(
    text: str, masked: str, enabled: dict[EntityKind, str],
) -> Iterator[EntityOccurrence]:
    """采信独立一行的署名、有紧邻邮箱的提交记录和带年份的版权行。"""
    if "person_name" in enabled:
        for detached in _DETACHED_SIGNATURE.finditer(masked):
            a, b = detached.span("name")
            value = text[a:b]
            if (value == detached["name"]
                    and _is_reliable_field_name(value, "person_name", "")):
                yield EntityOccurrence(a, b, "person_name")
        for credit in _CONTACT_CREDIT.finditer(text):
            value = credit["name"]
            if _looks_like_signature(value) or _CONTACT_HANDLE.fullmatch(value):
                yield EntityOccurrence(*credit.span("name"), "person_name")
    for owner in _COPYRIGHT_OWNER.finditer(text):
        kind: EntityKind = "person_name" if owner["account"] else "org_name"
        if kind in enabled:
            value_range = owner.span("account" if owner["account"] else "company")
            yield EntityOccurrence(*value_range, kind)


def _field_occurrences(
    text: str, masked: str, enabled: dict[EntityKind, str],
    table_rows: tuple[MarkdownTableRow, ...], placeholders: tuple[tuple[int, int], ...],
) -> tuple[list[EntityOccurrence], list[tuple[int, int]]]:
    """识别可靠字段的值范围，裸单位需要可识别的机构后缀。"""
    found: list[EntityOccurrence] = []
    delimiters: list[tuple[int, int]] = []
    rows = {row.start: row for row in table_rows}
    for line in _FIELD_LINES.finditer(masked):
        row = rows.get(line.start())
        if (row is not None and row.is_header) or not _FIELD_LABEL.search(line.group()):
            continue
        visible = visible_field_line(line.group(), line.start())
        match = _FIELD_RE.match(visible.text)
        if match is None:
            continue
        delimiters.extend(visible.delimiters)
        kind: EntityKind = "person_name" if match.group("person") else "org_name"
        if kind not in enabled:
            continue
        if match.group("separator") == "|":
            pipe = visible.positions[match.start("separator")]
            is_cell = (
                pipe in row.separators if row else bool(match.group("leading_pipe"))
            )
            if not is_cell:
                continue
        ranges = [(a, b) for left, right in _name_parts(match, kind)
                  for a, b in visible.ranges(left, right)]
        if any(text[a:b] != masked[a:b] for a, b in ranges):
            continue
        found.extend(EntityOccurrence(a, b, kind) for a, b in ranges
                     if not contains_source_range(placeholders, a, b))
    found.extend(hit for hit in _credit_occurrences(text, masked, enabled)
                 if not contains_source_range(placeholders, hit.start, hit.end))
    return sorted(set(found), key=lambda h: (h.start, h.end)), delimiters


def _entity_before_sentence(value: str) -> int:
    """允许名称中的前缀缩写，保留名称后真正的句界。"""
    for stop in _SENTENCE_END_RE.finditer(value):
        rest = value[stop.end():].lstrip()
        if rest[:1].isupper() and _NAME_PREFIX_RE.search(value[:stop.end()]):
            continue
        return len(value[:stop.start()].rstrip())
    return len(value)


def _unconfirmed_occurrences(
    detected: tuple[EntityOccurrence, ...], fields: list[EntityOccurrence],
    text: str, masked: str, enabled: dict[EntityKind, str],
    placeholders: tuple[tuple[int, int], ...],
) -> list[EntityOccurrence]:
    """保留对可靠字段的有效扩展，略过已经被覆盖的命中。"""
    field_ranges = [(field.start, field.end) for field in fields]
    hits: list[EntityOccurrence] = []
    for hit in detected:
        if hit.kind not in enabled:
            continue
        value = text[hit.start:hit.end]
        if value != masked[hit.start:hit.end]:
            continue
        before_end = bisect_left(field_ranges, hit.end, key=lambda span: span[0]) - 1
        if before_end >= 0 and hit.start < field_ranges[before_end][1]:
            length = _entity_before_sentence(value)
            hit = replace(hit, end=hit.start + length)
            value = value[:length]
        if not _looks_like_name(value):
            continue
        if not (
            contains_source_range(field_ranges, hit.start, hit.end)
            or contains_source_range(placeholders, hit.start, hit.end)
        ):
            hits.append(hit)
    return list(dict.fromkeys(hits))


def redact_document(
    text: str, cfg: PIIConfig, redactor: PIIRedactor, *, for_review: bool,
    protected_ranges: tuple[tuple[int, int], ...] = (),
    page_names: Collection[str] = (),
) -> DocumentRedaction:
    """保真脱敏。一处命中不传播到其它同形字符串。"""
    if not cfg.enable:
        return DocumentRedaction(text, "disabled")
    source_digest = (hashlib.sha256(text.encode("utf-8")).hexdigest()
                     if for_review or cfg.reviewed_local_entities else "")
    if page_names and "<!-- page: " in text:
        body_view = DocumentBody(text, page_names)
        if body_view.text != text:
            visible = RedactedText(
                body_view.text, body_view.visible_ranges(generated_ranges(text)),
            )
            checked = _check_document_body(
                visible, cfg, redactor, for_review,
                body_view.visible_ranges(protected_ranges),
                source_digest=source_digest,
            )
            return _restore_page_anchors(text, body_view, checked)
    return _check_document_body(
        text, cfg, redactor, for_review, protected_ranges, source_digest=source_digest,
    )


def _review_id(digest: str, hit: EntityOccurrence) -> str:
    data = f"{digest}/{hit.start}/{hit.end}/{hit.kind}".encode("ascii")
    return hashlib.sha256(data).hexdigest()


def _pending_model_hit(
    hit: EntityOccurrence, digest: str, reviewed: frozenset[str],
    fields: list[EntityOccurrence],
) -> bool:
    """复核仅能放行该次模型命中，不能缩小确定署名的保护范围。"""
    return (not reviewed or not digest or _review_id(digest, hit) not in reviewed
            or any(f.start < hit.end and hit.start < f.end for f in fields))


def _entity_detection_body(text: str, blocks: MarkdownBlocks, enabled: bool) -> str:
    """保留注释正文供模型检查，代码块及注释定界符不进入模型。"""
    if not enabled:
        return text
    body = mask_source_ranges(text, blocks.literal_ranges)
    parts: list[str] = []
    position = 0
    while (start := body.find("<!--", position)) >= 0:
        end = body.find("-->", start + 4)
        if end < 0:
            parts.extend((body[position:start], " " * 4, body[start + 4:]))
            position = len(body)
            break
        parts.extend((body[position:start], " " * 4, body[start + 4:end], " " * 3))
        position = end + 3
    parts.append(body[position:])
    return "".join(parts)


def _detect_body_occurrences(
    body: str, cfg: PIIConfig, enabled: bool, *, markdown: bool,
) -> tuple[DocumentCheck, tuple[EntityOccurrence, ...]]:
    if not enabled or cfg.ner_backend == "none":
        return "disabled", ()
    try:
        detector = get_detector(cfg.ner_models)
        detected = (detector.detect_occurrences(body) if markdown
                    else detector.detect_occurrences(body, markdown=False))
        if any(not 0 <= hit.start < hit.end <= len(body) for hit in detected):
            raise ValueError("实体检测返回越界位置")
        return "complete", detected
    except Exception:
        logger.warning("文档实体脱敏检查未完成")
        return "incomplete", ()


def _crosses_protected_range(
    candidates: list[EntityOccurrence], protected: tuple[tuple[int, int], ...],
) -> bool:
    return any(
        any(left < hit.end and hit.start < right for left, right in protected)
        and not any(left <= hit.start and hit.end <= right for left, right in protected)
        for hit in candidates
    )


def _check_document_body(
    text: str, cfg: PIIConfig, redactor: PIIRedactor, for_review: bool,
    protected_ranges: tuple[tuple[int, int], ...],
    *, blocks: MarkdownBlocks | None = None, detect_model: bool = True,
    markdown: bool = True,
    source_digest: str = "", lexicon: EntityLexicon | None = None,
) -> DocumentRedaction:
    """结构化规则、字段与实体识别共用连续正文的坐标。"""
    enabled: dict[EntityKind, str] = {}
    if cfg.redact_person_name:
        enabled["person_name"] = cfg.person_name_placeholder
    if cfg.redact_org_name:
        enabled["org_name"] = cfg.org_name_placeholder

    if not markdown:
        blocks = MarkdownBlocks(table_rows=(), literal_ranges=())
    elif blocks is None:
        blocks = markdown_blocks(text) if enabled else structured_blocks(text)
    body = _entity_detection_body(text, blocks, bool(enabled) and markdown)
    masked = mask_structure(body, preserve_lines=True) if enabled and markdown else text
    placeholders = generated_ranges(text) if enabled else ()
    fields, delimiters = _field_occurrences(
        text, masked, enabled, blocks.table_rows, placeholders,
    ) if enabled else ([], [])
    masked = mask_source_ranges(masked, delimiters)
    editable = tuple(editable_source_ranges(len(text), protected_ranges))
    fields = [
        hit for hit in fields if contains_source_range(editable, hit.start, hit.end)
    ]
    status, detected = _detect_body_occurrences(
        body, cfg, bool(detect_model and enabled), markdown=markdown,
    )

    candidates = _unconfirmed_occurrences(
        detected, fields, text, masked, enabled, placeholders,
    )
    if status == "complete" and _crosses_protected_range(candidates, protected_ranges):
        status = "incomplete"
    hits = [
        hit
        for hit in candidates
        if contains_source_range(editable, hit.start, hit.end)
        and _pending_model_hit(hit, source_digest, cfg.reviewed_local_entities, fields)
    ]
    reviewed = tuple(
        hit for hit in candidates
        if contains_source_range(editable, hit.start, hit.end)
        and not _pending_model_hit(
            hit, source_digest, cfg.reviewed_local_entities, fields,
        )
    )
    field_spans = tuple(
        RedactionSpan(hit.start, hit.end, hit.kind, enabled[hit.kind]) for hit in fields
    )
    model_spans = tuple(
        RedactionSpan(hit.start, hit.end, hit.kind, enabled[hit.kind], method="ner")
        for hit in (() if for_review else hits)
    )
    applied_spans: list[RedactionSpan] = []
    result, records = redactor.redact_snippet(
        text, lexicon, extra_spans=chain(field_spans, model_spans),
        applied_spans=applied_spans, blocks=blocks,
        protected_ranges=protected_ranges,
    )
    review: tuple[EntityOccurrence, ...] = ()
    if for_review and hits:
        covered: list[tuple[int, int]] = []
        original_ranges = chain(placeholders, ((e.start, e.end) for e in applied_spans))
        for start, end in sorted(original_ranges):
            if covered and covered[-1][1] >= start:
                covered[-1] = (covered[-1][0], max(end, covered[-1][1]))
            else:
                covered.append((start, end))
        review = tuple(hit for hit in hits
                       if not contains_source_range(covered, hit.start, hit.end))
        if review:
            status = "review_required"
    return DocumentRedaction(
        result, status, tuple(records), review, tuple(applied_spans),
        tuple(_review_id(source_digest, hit) for hit in review),
        (*field_spans, *model_spans), reviewed,
    )


def check_source_fields(
    text: str, cfg: PIIConfig, redactor: PIIRedactor, blocks: MarkdownBlocks | None,
    protected_ranges: tuple[tuple[int, int], ...], lexicon: EntityLexicon | None = None,
    *, markdown: bool = True,
) -> DocumentRedaction:
    """页或连续页窗口中有直接证据的字段，与自定义词、结构化规则共用原文坐标。"""
    if not cfg.enable:
        return DocumentRedaction(text, "disabled")
    return _check_document_body(
        text, cfg, redactor, False, protected_ranges, blocks=blocks,
        detect_model=False, lexicon=lexicon, markdown=markdown,
    )


def check_source_text(
    text: str, cfg: PIIConfig, redactor: PIIRedactor,
    blocks: MarkdownBlocks | None,
    protected_ranges: tuple[tuple[int, int], ...],
    lexicon: EntityLexicon | None = None,
    *, markdown: bool = True,
) -> DocumentRedaction:
    """在原文坐标上完整检查规则与模型，不传播实体值到其他位置。"""
    if not cfg.enable:
        return DocumentRedaction(text, "disabled")
    return _check_document_body(
        text, cfg, redactor, False, protected_ranges, blocks=blocks, lexicon=lexicon,
        markdown=markdown,
    )


def _restore_page_anchors(
    source: str, view: DocumentBody, checked: DocumentRedaction,
) -> DocumentRedaction:
    """成稿、定位和复核记录共用一次检测的编辑，把坐标映回带锚点的原文。"""
    edits: list[RedactionSpan] = []
    for edit in checked.applied_spans:
        ranges = list(view.ranges(edit.start, edit.end))
        if len(ranges) == 1:
            a, b = ranges[0]
            edits.append(replace(edit, start=a, end=b))
        else:
            # 跨页显式词只展示一次代号，同时保留页标记所在行的边界。
            placeholder = edit.placeholder
            for start, end in ranges:
                for a, b in multiline_content_ranges(source, start, end):
                    edits.append(replace(edit, start=a, end=b, placeholder=placeholder))
                    placeholder = ""
    candidates = zip(checked.review_spans, checked.review_ids, strict=True)
    projected = [(replace(hit, start=a, end=b), review_id)
                 for hit, review_id in candidates
                 for a, b in view.ranges(hit.start, hit.end)]
    applied: list[RedactionSpan] = []
    result, _ = apply_redaction_spans(source, edits, applied_spans=applied)
    entity_evidence = tuple(
        replace(hit, start=a, end=b)
        for hit in checked.entity_evidence for a, b in view.ranges(hit.start, hit.end)
    )
    reviewed = []
    for hit in checked.reviewed_spans:
        ranges = list(view.ranges(hit.start, hit.end))
        if len(ranges) == 1:
            a, b = ranges[0]
            reviewed.append(replace(hit, start=a, end=b))
    return replace(checked, text=result, applied_spans=tuple(applied),
                   review_spans=tuple(hit for hit, _ in projected),
                   review_ids=tuple(key for _, key in projected),
                   entity_evidence=entity_evidence, reviewed_spans=tuple(reviewed))
