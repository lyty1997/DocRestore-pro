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

"""PIIGuard S1 等价性测试：闸口行为与现有 PIIRedactor 逐字节一致。

S1 是行为保持的重构——guard.redact_structured / redact_for_cloud 必须等价于现状
PIIRedactor.redact_regex_only / redact_snippet，断言由「两者比较」给出，不写死占位符。
"""

from __future__ import annotations

import re

import pytest

from docrestore.pipeline.config import CustomWord, PIIConfig
from docrestore.privacy import document as document_mod
from docrestore.privacy import guard as guard_mod
from docrestore.privacy import ner as ner_mod
from docrestore.privacy.aliases import alias_scope, display_aliases
from docrestore.privacy.guard import PIIGuard
from docrestore.privacy.ner import EntityOccurrence, NERUnavailableError
from docrestore.privacy.redactor import EntityLexicon, PIIRedactor

# 含多类结构化 PII + 人名的样本（构造输入，断言从输入派生）
_SAMPLE = "负责人张三 13800138000 邮箱 dev@corp.example 卡 6222021234567890123"

# 合成高置信密钥 token（sk- + 30 位字母数字）与正文 KV 代码表达式（不该被改坏）
_PLANTED_SK = "sk-abcdefghijklmnopqrstuvwxyz0123"
_CODE_KV = "password = get_secret()"


def test_enabled_reflects_config() -> None:
    """enabled 透传 pii_cfg.enable。"""
    assert PIIGuard(PIIConfig(enable=True)).enabled is True
    assert PIIGuard(PIIConfig(enable=False)).enabled is False


def test_local_review_binds_input_kind_and_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    word = "Meridian"
    marker = "<!-- page: origin.img -->"
    source = f"{word} uses a buffer.\n{marker}\nMeet {word}.\nPresenter: {word}."
    kind = "person_name"

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            label: ner_mod.EntityKind = (
                "person_name" if kind == "person_name" else "org_name"
            )
            return tuple(EntityOccurrence(*m.span(), label)
                         for m in re.finditer(word, text))

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PIIConfig(enable=True)
    pages = ["origin.img"]
    raw = PIIGuard(cfg).redact_document(source, for_review=True, page_names=pages)
    assert len(raw.review_ids) == len(raw.review_spans) == 2
    assert raw.review_ids[0] != raw.review_ids[1]
    assert all(source[h.start:h.end] == word for h in raw.review_spans)
    cfg.reviewed_local_entities = frozenset(raw.review_ids[:1])
    guard = PIIGuard(cfg)
    final = guard.redact_document(source, page_names=pages)
    expected = word + source[len(word):].replace(word, cfg.person_name_placeholder)
    assert final.text == expected
    assert len(final.entity_evidence) == 2
    assert all(source[hit.start:hit.end] == word for hit in final.entity_evidence)
    assert final.project(source, 0, len(word)) == word
    assert word not in guard.redact_document(source + "!", page_names=pages).text
    lex = EntityLexicon((word,), ())
    assert word not in guard.redact_for_cloud(source, lex)
    kind = "org_name"
    assert word not in guard.redact_document(source, page_names=pages).text
    cfg.custom_sensitive_words = [CustomWord(word=word, code="X")]
    kind = "person_name"
    assert word not in guard.redact_document(source, page_names=pages).text


def test_attribution_protects_names_but_keeps_syntax_and_annotations() -> None:
    person, contact, alias, org = "Arden Vale", "av.dev", "相远", "Willow Systems Ltd"
    cfg = PIIConfig(enable=True, ner_backend="none")
    lines = [
        f"答辩人：{person}（{alias}）", f"主讲人：{person}（第2组）",
        f"Speaker: {person} (PhD)", f"Presenter:\n\n{person}",
        "```text", f"  27 * Author: {contact} <a@fixture.test>",
        f"+ Signed-off-by: {contact} <a@fixture.test>",
        f"Copyright (C), 2024, {org}. All rights reserved.", "```",
    ]
    source = "\n".join(lines)
    expected = (source.replace(person, cfg.person_name_placeholder)
                .replace(alias, cfg.person_name_placeholder)
                .replace(contact, cfg.person_name_placeholder)
                .replace("a@fixture.test", cfg.email_placeholder)
                .replace(org, cfg.org_name_placeholder))
    guard = PIIGuard(cfg)
    assert guard.redact_document(source).text == expected
    assert guard.redact_for_cloud(source) == expected
    assert guard.redact_for_cloud(expected) == expected
    person_off = cfg.model_copy(update={"redact_person_name": False})
    assert contact in PIIGuard(person_off).redact_for_cloud(source)


def test_code_request_roundtrip_preserves_lines_and_protects_moved_values() -> None:
    from docrestore.privacy.aliases import CodeRequestAliases

    secret, word = "demo|tail", "first_line\r\n    second_line"
    cfg = PIIConfig(enable=True, custom_sensitive_words=[
        CustomWord(word=word, code="X"),
    ])
    guard = PIIGuard(cfg)
    scope = CodeRequestAliases()
    with alias_scope(cfg):
        labelled = f"// password='{secret}'"
        line = guard.redact_for_cloud(labelled, request_aliases=scope)
        reference = line.split("'")[1]
        assert reference.isidentifier()
        assert reference != secret
        assert scope.restore(line) == labelled
        # 模型把注释凭据复制进普通字符串，此处的 tokens_only 本身识别不了裸值。
        moved = f'char const* x = "{reference}";'
        checked = guard.redact_for_cloud(
            moved, profile="tokens_only", request_aliases=scope,
        )
        expected = moved.replace(reference, cfg.credential_placeholder)
        assert scope.display(checked) == expected
        source = f"before\n{word}\nafter"
        wire = guard.redact_for_cloud(
            source, profile="tokens_only", request_aliases=scope,
        )
        assert wire.splitlines()[2].startswith("    ")
        assert wire.count("\r\n") == source.count("\r\n")
        assert len(wire.splitlines()) == len(source.splitlines())
        assert scope.restore(wire) == source
        assert display_aliases(scope.display(wire)).split() == ["before", "X", "after"]
        assert CodeRequestAliases().restore(wire) == wire


def test_recognise_whole_name_before_applying_partial_custom_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name, code = "Morgan Stone", "Jordan"
    word = name.split()[0]
    source = f"Reviewed by {name}.\nProject {word}"
    cfg = PIIConfig(enable=True, custom_sensitive_words=[
        CustomWord(word=word, code=code),
    ])
    guard = PIIGuard(cfg)

    class Detector:
        def detect(self, text: str) -> tuple[list[str], list[str]]:
            assert text == source
            return [name], []

    monkeypatch.setattr(guard_mod, "get_detector", lambda _: Detector())
    with alias_scope(cfg):
        first = guard.redact_structured(source)
        lexicon = guard.detect_entities(first)
        assert lexicon == EntityLexicon(person_names=(name,), org_names=())
        checked = display_aliases(guard.redact_for_cloud(first, lexicon))
        expected = source.replace(name, cfg.person_name_placeholder).replace(word, code)
        assert checked == expected


def test_redact_structured_equiv_regex_only() -> None:
    """redact_structured("full") == PIIRedactor.redact_regex_only（逐字节）。"""
    cfg = PIIConfig(enable=True)
    guard = PIIGuard(cfg)
    expected, _ = PIIRedactor(cfg).redact_regex_only(_SAMPLE)
    assert guard.redact_structured(_SAMPLE) == expected


def test_redact_for_cloud_with_lexicon_equiv_snippet() -> None:
    """redact_for_cloud(text, lexicon) == PIIRedactor.redact_snippet（逐字节）。"""
    cfg = PIIConfig(enable=True, redact_person_name=True)
    guard = PIIGuard(cfg)
    lexicon = EntityLexicon(person_names=("张三",), org_names=())
    expected, _ = PIIRedactor(cfg).redact_snippet(_SAMPLE, lexicon)
    assert guard.redact_for_cloud(_SAMPLE, lexicon) == expected


def test_redact_for_cloud_no_lexicon_equiv_regex_only() -> None:
    """redact_for_cloud(text, None) 退化为仅结构化（== redact_regex_only）。"""
    cfg = PIIConfig(enable=True)
    guard = PIIGuard(cfg)
    expected, _ = PIIRedactor(cfg).redact_regex_only(_SAMPLE)
    assert guard.redact_for_cloud(_SAMPLE, None) == expected


def test_redact_idempotent() -> None:
    """对已脱敏文本再调一次，结果不变（幂等，下游可安全重复脱）。"""
    cfg = PIIConfig(enable=True)
    guard = PIIGuard(cfg)
    once = guard.redact_for_cloud(_SAMPLE, None)
    twice = guard.redact_for_cloud(once, None)
    assert once == twice


@pytest.mark.parametrize("in_code", ["Canary", "person@example.test"])
def test_exact_sensitive_term_across_inline_code(in_code: str) -> None:
    """显式敏感词可跨行内代码，且短邮箱命中不能让完整词组漏脱。"""
    sensitive = f"Project `{in_code}`"
    cfg = PIIConfig(enable=True, custom_sensitive_words=[CustomWord(word=sensitive)])
    guard = PIIGuard(cfg)
    prefix, suffix = "## ", "\n运行 `make` 构建"
    text = prefix + sensitive + suffix
    expected = prefix + cfg.custom_words_placeholder + suffix
    assert guard.redact_structured(text) == expected
    assert guard.redact_for_cloud(text) == expected
    assert guard.redact_structured(expected) == expected


def test_document_keeps_homograph_sentence_and_units() -> None:
    """即使关闭 NER，可靠字段只遮盖自身的值。"""
    name, org = "Morgan Reed", "示例研究院"
    keep = f"Run make to build firmware.\n\n{name} is a protocol identifier."
    units = "单位：毫米\n| 单位 | 纳秒 |"
    cfg = PIIConfig(enable=True, ner_backend="none")
    source = f"## Author: {name}. {keep}\n\n{units}\n| 单位 | {org} |"
    result = PIIGuard(cfg).redact_document(source)
    expected = (
        f"## Author: {cfg.person_name_placeholder}. {keep}\n\n{units}\n"
        f"| 单位 | {cfg.org_name_placeholder} |"
    )
    assert result.text == expected
    assert result.status == "disabled"


@pytest.mark.parametrize(("prefix", "label", "wrap", "value", "kind"), [
    ("", "Author", "", "Dr. Jane Smith", "person"),
    ("", "Author", "", "José García", "person"),
    ("", "Author", "", "Jose\u0301 Garci\u0301a", "person"),
    ("- ", "Author", "**", "Élodie de l’Orme", "person"),
    ("- ", "Author", "**", "Morgan Reed", "person"),
    ("> 1. ", "**Author**", "***", "Prof. Jane Smith", "person"),
    ("", "Affiliation", "_", "Northstar Labs", "org"),
    ("- ", "Affiliation", "~~", "St. Example Research Hospital", "org"),
])
def test_field_edits_only_visible_name(
    prefix: str, label: str, wrap: str, value: str, kind: str,
) -> None:
    cfg = PIIConfig(enable=True, ner_backend="none")
    text = f"{prefix}{label}: {wrap}{value}{wrap}. Run make."
    source = f"{text}\n\n`Author: {value}`\n\nElsewhere {value}."
    result = PIIGuard(cfg).redact_document(source)
    replacement = (
        cfg.person_name_placeholder if kind == "person" else cfg.org_name_placeholder
    )
    assert result.text == source.replace(value, replacement, 1)
    start = source.index(value)
    assert result.project(source, start, start + len(value)) == replacement


def test_field_preserves_delimiters_between_name_parts() -> None:
    first, last = "Morgan", "Reed"
    source = f"- **Author:** **{first}** _{last}_. Run make."
    cfg = PIIConfig(enable=True, ner_backend="none")
    result = PIIGuard(cfg).redact_document(source)
    expected = source.replace(first, cfg.person_name_placeholder).replace(
        last, cfg.person_name_placeholder,
    )
    assert result.text == expected
    assert result.project(source, 0, len(source)) == expected


def test_anchored_document_projects_edits_and_retains_alias_origin() -> None:
    page = "token=local.png"
    marker = f"<!-- page: {page} -->"
    source = f"Author: Orchard\nProject\n{marker}\nOrchid\nKept"
    cfg = PIIConfig(enable=True, ner_backend="none", custom_sensitive_words=[
        CustomWord(word="Orchard", code="Morgan Reed"),
        CustomWord(word="Project\nOrchid", code="Flower"),
    ])
    guard = PIIGuard(cfg)
    checked = guard.redact_document(source, page_names=[page])
    expected = f"Author: Morgan Reed\nFlower\n{marker}\n\nKept"
    assert checked.text == expected
    projected = checked.project(source, source.index("Project"), source.index(marker))
    assert projected == "Flower\n"
    assert sum(r.count for r in checked.records) == 2
    assert guard.redact_document(checked.text, page_names=[page]).text == expected


@pytest.mark.parametrize("partial", [False, True])
def test_review_status_uses_edits_actually_covering_source(
    monkeypatch: pytest.MonkeyPatch, *, partial: bool,
) -> None:
    name = "Morgan Reed"
    word = name.split()[0] if partial else name
    cfg = PIIConfig(enable=True, custom_sensitive_words=[
        CustomWord(word=word, code="Alias"),
    ])
    source = "Contacted " + name
    hit = EntityOccurrence(source.index(name), len(source), "person_name")

    class Detector:
        def detect_occurrences(self, _: str) -> tuple[EntityOccurrence, ...]:
            return (hit,)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    result = PIIGuard(cfg).redact_document(source, for_review=True)
    assert result.text == source.replace(word, "Alias")
    assert result.review_spans == ((hit,) if partial else ())
    assert result.status == ("review_required" if partial else "complete")
    assert result.project(source, 0, len(source)) == (None if partial else result.text)


@pytest.mark.parametrize("label", ["Organization", "Organisation"])
def test_document_organization_field_requires_institution_evidence(label: str) -> None:
    """组织说明保真，带机构名称证据的字段仍遮盖。"""
    instruction = "Group related modules in the same directory."
    institution = "Orchard Research Labs"
    cfg = PIIConfig(enable=True, ner_backend="none")
    source = f"{label}: {instruction}\n| {label} | {institution} |"
    result = PIIGuard(cfg).redact_document(source)
    assert result.text == source.replace(institution, cfg.org_name_placeholder)


@pytest.mark.parametrize(("label", "column", "value"), [
    ("Author", "Title", "Jordan Quinn"),
    ("Affiliation", "Country", "Orchard Research Labs"),
])
def test_document_field_redaction_distinguishes_table_head_and_body(
    label: str, column: str, value: str,
) -> None:
    """表头、对齐行和无竖线数据行原样保留，实际字段值仍遮盖。"""
    header = f"| {label} | {column} |\r\n| :--- | ---: |\r\nFirst cell only\r\n"
    body = f"| {label} | {value} |\r\n"
    cfg = PIIConfig(enable=True, ner_backend="none")
    result = PIIGuard(cfg).redact_document(header + body)
    placeholder = (
        cfg.person_name_placeholder if label == "Author" else cfg.org_name_placeholder
    )
    assert result.text == header + body.replace(value, placeholder)


@pytest.mark.parametrize("wrapper", ["indent", "fence"])
def test_document_block_keeps_example_fields_and_redacts_real_signature(
    wrapper: str,
) -> None:
    """表头形状的代码示例不会被实体字段规则改写。"""
    example = "| Author | Title |\n| --- | --- |\n| Author | Jordan Quinn |"
    code = (
        "\n".join("    " + line for line in example.splitlines())
        if wrapper == "indent" else f"~~~markdown\n{example}\n~~~"
    )
    name = "Morgan Reed"
    source = f"{code}\n\nAuthor: {name}"
    cfg = PIIConfig(enable=True, ner_backend="none")
    assert PIIGuard(cfg).redact_document(source).text == source.replace(
        name, cfg.person_name_placeholder,
    )


@pytest.mark.parametrize("use_default_alias", [False, True])
def test_document_alias_protection_compares_complete_occurrences(
    monkeypatch: pytest.MonkeyPatch, *, use_default_alias: bool,
) -> None:
    """只保护代号自身，字段与 NER 都能读到含同形前缀的完整姓名。"""
    alias, surname = "Morgan", "Reed"
    name = f"{alias} {surname}"
    word = "Orchard Research Labs"
    raw = f"Author: {word}\nAuthor: {name}\nContacted {name}."
    cfg = PIIConfig(
        enable=True, custom_words_placeholder=alias,
        custom_sensitive_words=[
            CustomWord(word=word, code="" if use_default_alias else alias),
        ],
    )
    guard = PIIGuard(cfg)
    source = guard.redact_structured(raw)
    starts = (source.index(alias), source.rindex(name))

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            assert text == source
            return (
                EntityOccurrence(starts[0], starts[0] + len(alias), "person_name"),
                EntityOccurrence(starts[1], starts[1] + len(name), "person_name"),
            )

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    assert guard.redact_document(source).text == source.replace(
        name, cfg.person_name_placeholder,
    )
    assert guard.redact_document(source, for_review=True).review_spans == (
        EntityOccurrence(starts[1], starts[1] + len(name), "person_name"),
    )
    assert PIIGuard(cfg.model_copy(update={"ner_backend": "none"})).redact_document(
        source,
    ).text == source.replace(name, cfg.person_name_placeholder, 1)


def test_alias_homographs_require_evidence_of_an_actual_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一个字串可来自配置代号或原文作者，单次与重复调用都按各自来源判断。"""
    word, person = "Project Orchid", "Morgan Reed"
    cfg = PIIConfig(
        enable=True, custom_sensitive_words=[CustomWord(word=word, code=person)],
    )
    guard = PIIGuard(cfg)
    lexicon = EntityLexicon((person,), ())

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            return tuple(
                EntityOccurrence(m.start(), m.end(), "person_name")
                for m in re.finditer(re.escape(person), text)
            )

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    raw = f"Author: {person}\nCode: {word}\nMet {person}."
    expected = raw.replace(person, cfg.person_name_placeholder).replace(word, person)
    structured = guard.redact_structured(raw)
    for source in (raw, structured):
        assert guard.redact_document(source).text == expected
        assert guard.redact_for_cloud(source, lexicon) == expected
    formal = guard.redact_document(raw)
    assert guard.redact_document(formal.text).text == expected
    assert guard.redact_entities_only(formal.text, lexicon) == expected
    # 新原文即使与刚生成的代号逐字相同，也没有继承上次调用的编辑区间。
    generated = guard.redact_structured(word)
    assert guard.redact_entities_only(generated, lexicon) == person
    assert guard.redact_entities_only(person, lexicon) == cfg.person_name_placeholder
    assert guard.redact_document(person).text == cfg.person_name_placeholder


@pytest.mark.parametrize("split", [False, True])
def test_document_model_can_extend_field_without_swallowing_next_sentence(
    monkeypatch: pytest.MonkeyPatch, *, split: bool,
) -> None:
    """模型扩展字段前缀时合并范围，并保留下一句。"""
    institution = "St. Example" + ("\n" if split else " ") + "Research Hospital"
    source = f"Affiliation: {institution}. Run make to build firmware."
    start = source.index(institution)
    end = start + len(institution)
    cfg = PIIConfig(enable=True)

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            return (
                EntityOccurrence(start, end, "org_name"),
                EntityOccurrence(start, len(text), "org_name"),
            )

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    guard = PIIGuard(cfg)
    formal = guard.redact_document(source)
    replacement = "\n".join(cfg.org_name_placeholder for _ in institution.splitlines())
    assert formal.text == source.replace(institution, replacement)
    assert formal.project(source, start, len(source)) == replacement + source[end:]
    review = guard.redact_document(source, for_review=True)
    expected = (EntityOccurrence(start, end, "org_name"),) if split else ()
    assert review.review_spans == expected
    assert review.status == ("review_required" if split else "complete")


@pytest.mark.parametrize("separator", ["\n", "\r\n  \r\n  ", "\n\n## "])
def test_multiline_entity_preserves_block_and_image_positions(
    monkeypatch: pytest.MonkeyPatch, separator: str,
) -> None:
    """检测器可以跨行认出一个值，正文和按行定位使用同一份保留结构的实际编辑。"""
    first, last = "Morgan", "Reed"
    name = first + separator + last
    raw = f"Signed by {name}.\n\n![figure](images/figure.png)"
    start = raw.index(name)
    occurrence = EntityOccurrence(start, start + len(name), "person_name")
    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            assert text[occurrence.start:occurrence.end] == name
            return (occurrence,)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PIIConfig(enable=True)
    guard = PIIGuard(cfg)
    expected = raw.replace(first, cfg.person_name_placeholder).replace(
        last, cfg.person_name_placeholder,
    )
    formal = guard.redact_document(raw)
    assert formal.text == expected
    assert formal.project(raw, start, start + len(first)) == cfg.person_name_placeholder
    assert [r.count for r in formal.records] == [1]
    assert guard.redact_document(raw, for_review=True).review_spans == (occurrence,)
    assert guard.redact_for_cloud(raw, EntityLexicon((name,), ())) == expected


def test_document_review_keeps_unconfirmed_occurrence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复核稿只保留待核验的实体，两种文档都遮盖结构化邮箱。"""
    value = "Jordan Quinn"
    email = "person@example.test"
    header = "发信给 <"
    body = f">\n\nContacted {value}. Protocol: {value}."
    source = header + email + body
    start = source.index(value)
    hit = EntityOccurrence(start, start + len(value), "person_name")

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            assert text[hit.start:hit.end] == value
            return (hit,)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PIIConfig(enable=True)
    guard = PIIGuard(cfg)
    candidate = guard.redact_document(source, for_review=True)
    assert candidate.review_spans == (hit,)
    assert candidate.status == "review_required"
    assert candidate.text == header + cfg.email_placeholder + body
    formal = guard.redact_document(source)
    assert formal.status == "complete"
    assert formal.review_spans == ()
    assert formal.text == header + cfg.email_placeholder + body.replace(
        value, cfg.person_name_placeholder, 1,
    )


def test_missing_document_model_preserves_confirmed_protection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """检测异常与成功空结果的状态不同，已有可靠命中仍要遮盖。"""
    name, email = "Morgan Reed", "person@example.test"
    source = f"Author: {name}\nEmail: {email}"

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            raise NERUnavailableError("fixture")

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    cfg = PIIConfig(enable=True)
    result = PIIGuard(cfg).redact_document(source)
    assert result.status == "incomplete"
    assert result.text == (
        f"Author: {cfg.person_name_placeholder}\nEmail: {cfg.email_placeholder}"
    )


def test_mid_document_detector_failure_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后续窗口失败时，整次检查应报告未完成。"""
    calls = 0

    class BrokenNLP:
        max_length = 40

        def __call__(self, text: str) -> object:
            nonlocal calls
            calls += 1
            assert len(text) <= self.max_length
            if calls > 1:
                raise RuntimeError("第二个窗口失败")
            return type("Doc", (), {"ents": ()})()

    monkeypatch.setattr(ner_mod, "_load_models", lambda _: [BrokenNLP()])
    detector = ner_mod.SpacyEntityDetector(["fixture"])
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    email = "person@example.test"
    source = ("保留此段技术说明。\n" * 8) + f"联系 <{email}>"
    cfg = PIIConfig(enable=True)
    result = PIIGuard(cfg).redact_document(source, for_review=True)
    assert calls == 2
    assert result.status == "incomplete"
    assert result.text == source.replace(email, cfg.email_placeholder)


@pytest.mark.parametrize(("start", "end"), [(-1, 3), (2, 100), (4, 4)])
def test_invalid_entity_offsets_are_incomplete(
    monkeypatch: pytest.MonkeyPatch, start: int, end: int,
) -> None:
    """模型返回无效位置时不能把本次检查记为成功。"""
    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            return (EntityOccurrence(start, end, "person_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    result = PIIGuard(PIIConfig(enable=True)).check_source_text("Morgan Reed")
    assert result.status == "incomplete"


def test_entity_crossing_protected_source_range_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """实体越过不可修改范围时，不能只跳过它并报告检查成功。"""
    source = "Contact Morgan Reed today."
    start = source.index("Morgan Reed")

    class Detector:
        def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
            return (EntityOccurrence(start, start + len("Morgan Reed"), "person_name"),)

    monkeypatch.setattr(document_mod, "get_detector", lambda _: Detector())
    result = PIIGuard(PIIConfig(enable=True)).check_source_text(
        source, protected_ranges=((start + 3, start + 5),),
    )
    assert result.status == "incomplete"


def test_tokens_only_redacts_high_confidence_token() -> None:
    """tokens_only 脱高置信密钥 token（sk-/AKIA/JWT）。"""
    cfg = PIIConfig(enable=True)
    guard = PIIGuard(cfg)
    out = guard.redact_structured(f"key = {_PLANTED_SK}", profile="tokens_only")
    assert _PLANTED_SK not in out
    assert cfg.credential_placeholder in out


def test_tokens_only_keeps_kv_and_structured_pii() -> None:
    """tokens_only 不跑 KV/手机/邮箱全量正则 → 正文代码与非 token PII 原样保留。"""
    cfg = PIIConfig(enable=True)
    guard = PIIGuard(cfg)
    out = guard.redact_structured(f"{_SAMPLE}\n{_CODE_KV}", profile="tokens_only")
    # 手机/邮箱（结构化 PII）未脱 —— 断言派生自输入
    assert "13800138000" in out
    assert "dev@corp.example" in out
    # KV 代码表达式不被改坏（核心：password = get_secret() 原样保留）
    assert _CODE_KV in out


def test_full_vs_tokens_only_differ_on_structured_pii() -> None:
    """同一输入：full 脱手机、tokens_only 不脱 —— 证明档位真实生效、非空转。"""
    guard = PIIGuard(PIIConfig(enable=True))
    full_out = guard.redact_structured(_SAMPLE, profile="full")
    tok_out = guard.redact_structured(_SAMPLE, profile="tokens_only")
    assert "13800138000" not in full_out  # full 脱手机
    assert "13800138000" in tok_out  # tokens_only 不脱
    assert full_out != tok_out


def test_redact_for_cloud_tokens_only_ignores_lexicon() -> None:
    """redact_for_cloud(tokens_only)：脱 token，但忽略 lexicon（不替实体保标识符）。"""
    cfg = PIIConfig(enable=True, redact_person_name=True)
    guard = PIIGuard(cfg)
    lexicon = EntityLexicon(person_names=("张三",), org_names=())
    out = guard.redact_for_cloud(
        f"张三 写了 key = {_PLANTED_SK}", lexicon, profile="tokens_only",
    )
    assert _PLANTED_SK not in out  # token 脱
    assert "张三" in out  # 实体未替（lexicon 忽略，保护标识符）


# --- S3：PIIGuard.detect_entities（本地 NER 接缝，注入 fake detector）---------


class _FakeDetector:
    """假本地检测器：返回预置实体，或在 detect 时抛指定异常（测 fail-closed）。"""

    def __init__(
        self,
        persons: tuple[str, ...] = (),
        orgs: tuple[str, ...] = (),
        *,
        raises: Exception | None = None,
    ) -> None:
        """记录预置实体或待抛异常。"""
        self._persons = persons
        self._orgs = orgs
        self._raises = raises

    def detect(self, text: str) -> tuple[list[str], list[str]]:
        """返回预置 (persons, orgs)；若配置了 raises 则抛出。"""
        if self._raises is not None:
            raise self._raises
        return list(self._persons), list(self._orgs)


def test_detect_entities_off_returns_none() -> None:
    """人名/机构名脱敏全关 → None（不请求实体检测）。"""
    cfg = PIIConfig(
        enable=True, redact_person_name=False, redact_org_name=False,
    )
    assert PIIGuard(cfg).detect_entities("张三 在 示例集团") is None


def test_detect_entities_backend_none_skips_detector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ner_backend="none" → None 且不构造 detector（知情放弃，即便可用也不调）。"""
    calls = {"n": 0}

    def _factory(models: list[str]) -> _FakeDetector:
        """计数版 get_detector 替身。"""
        calls["n"] += 1
        return _FakeDetector(persons=("张三",))

    monkeypatch.setattr(guard_mod, "get_detector", _factory)
    cfg = PIIConfig(enable=True, redact_person_name=True, ner_backend="none")
    assert PIIGuard(cfg).detect_entities("张三") is None
    assert calls["n"] == 0


def test_detect_entities_builds_lexicon(monkeypatch: pytest.MonkeyPatch) -> None:
    """检测到实体 → EntityLexicon（persons/orgs 来自 detector）。"""
    monkeypatch.setattr(
        guard_mod, "get_detector",
        lambda models: _FakeDetector(persons=("张三",), orgs=("示例集团",)),
    )
    cfg = PIIConfig(enable=True, redact_person_name=True, redact_org_name=True)
    lex = PIIGuard(cfg).detect_entities("张三 在 示例集团")
    assert lex == EntityLexicon(person_names=("张三",), org_names=("示例集团",))


def test_detect_entities_empty_result_is_lexicon_not_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """检测成功但没找到实体 → 空 EntityLexicon（非 None，与失败区分）。"""
    monkeypatch.setattr(
        guard_mod, "get_detector", lambda models: _FakeDetector(),
    )
    cfg = PIIConfig(enable=True, redact_person_name=True)
    lex = PIIGuard(cfg).detect_entities("没有任何实体")
    assert lex == EntityLexicon(person_names=(), org_names=())


def test_detect_entities_unavailable_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """detector 抛 NERUnavailableError → None（上层据此 fail-closed）。"""
    monkeypatch.setattr(
        guard_mod, "get_detector",
        lambda models: _FakeDetector(raises=NERUnavailableError("no spacy")),
    )
    cfg = PIIConfig(enable=True, redact_person_name=True)
    assert PIIGuard(cfg).detect_entities("张三") is None


def test_detect_entities_runtime_error_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """detector 运行期异常 → None（fail-closed 兜底，绝不外泄）。"""
    monkeypatch.setattr(
        guard_mod, "get_detector",
        lambda models: _FakeDetector(raises=RuntimeError("model crashed")),
    )
    cfg = PIIConfig(enable=True, redact_org_name=True)
    assert PIIGuard(cfg).detect_entities("示例集团") is None
