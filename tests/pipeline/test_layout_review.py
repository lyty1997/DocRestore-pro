# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""本机歧义清单和逐处决定贯穿真实 Pipeline 入口。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from unittest.mock import MagicMock

import pytest
from PIL import Image

from docrestore.models import LayoutRegion
from docrestore.pipeline.config import PIIConfig
from docrestore.pipeline.pipeline import (
    _check_local_layout_variants,
    _check_slide_source,
    _collect_review_edits,
    _group_technical_review_items,
    _has_unmapped_layout_variant,
    _layout_entity_edits,
    _link_preserved_page_evidence,
    _project_local_layout_edits,
    _project_doc_layout_text,
    _review_overlap_groups,
)
from docrestore.privacy import document as document_mod
from docrestore.privacy import guard as guard_mod
from docrestore.privacy.guard import PIIGuard
from docrestore.privacy.document import DocumentRedaction
from docrestore.privacy.layout_review import (
    LayoutReviewResourceError,
    LayoutReviewSession,
    ReviewItem,
    candidate_id,
    layout_review_scope,
)
from docrestore.privacy.ner import EntityOccurrence
from docrestore.privacy.patterns import RedactionSpan
from docrestore.processing.dedup import PageDeduplicator
from docrestore.pipeline.config import DedupConfig
from tests.pipeline.test_pii_early_window import _make_page, _review_pipeline

pytestmark = pytest.mark.usefixtures("stub_canvas_stages")


def test_duplicate_layout_text_with_different_redactions_is_not_published() -> None:
    """同文位置的遮盖结果不同且无法绑定版面时，不能猜测区域对应哪一处。"""
    name = "Avery Vale"
    page = f"Author: {name}\n\nThe {name} protocol."
    source = f"<!-- page: page.png -->\n{page}"
    start = source.index(page)
    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))
    redaction = guard.check_source_fields(source)
    assert len(redaction.applied_spans) == 1
    assert _project_doc_layout_text(
        name, page, (start, len(source)), (source, redaction),
    ) is None


def test_pdf_review_candidates_include_ambiguous_overlapping_occurrence(
    tmp_path: Path,
) -> None:
    """首张的未决版面证据映射到保留的后页，复核须覆盖每个来源位置。"""
    person = "Avery Vale"
    shared = f"Presenter {person}\nShared explanation"
    first = _make_page(tmp_path / "out", "first", f"First {person}.\n{shared}")
    second = _make_page(tmp_path / "out", "second", f"{shared}\nClosing text")
    first.layout_regions = [
        LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}"),
    ]
    pii = PIIConfig(enable=True, ner_backend="none")
    guard = PIIGuard(pii)
    first = _check_slide_source(first, guard, detect_source=False, defer_ambiguous=True)
    assert len(first.pii_layout_ambiguous_edits) == 2
    first.source_overlap_before = second.source_overlap_before = 0
    _link_preserved_page_evidence([first, second], PageDeduplicator(DedupConfig()))
    source = "\n\n".join(
        f"<!-- page: {page.image_path.name} -->\n{page.text}"
        for page in (first, second)
    )
    redaction = guard.check_source_fields(source)
    edits, _ = _collect_review_edits(source, redaction, [first, second], ())
    assert len(edits) == 3
    assert all(source[edit.start:edit.end] == person for edit in edits)
    for page in (first, second):
        page.pii_review_input_sha256 = hashlib.sha256(
            page.image_path.read_bytes(),
        ).hexdigest()
        page.pii_review_input_count = 2
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "candidates.json"
    with layout_review_scope(LayoutReviewSession("plan", path)):
        with pytest.raises(RuntimeError, match="pii_layout_review_required"):
            _project_local_layout_edits(source, redaction, [first, second], (), pii)
    manifest = json.loads(path.read_text("utf-8"))
    assert [item["page"] for item in manifest["candidates"]] == [1, 1, 2]
    for item in manifest["candidates"]:
        item["decision"] = "sensitive"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with layout_review_scope(LayoutReviewSession("apply", path)):
        delivered = _project_local_layout_edits(
            source, redaction, [first, second], (), pii,
        )
    assert person not in delivered.text
    assert delivered.text.count(pii.person_name_placeholder) == 3


@pytest.mark.parametrize(("placeholder", "unmapped"), [
    ("[凭据]", False),
    ("Avery Vale", False),
    ("", True),
    ("\u200b", True),
    ("<span></span>", True),
    ("<span hidden>redacted</span>", True),
    ("<!-- generated -->", True),
])
def test_variant_check_uses_actual_redaction_output(
    placeholder: str, *, unmapped: bool,
) -> None:
    value = "Avery Vale"
    source = f"Avery SECRET Vale. {value}."
    start = source.index("SECRET")
    checked = DocumentRedaction(
        source, "complete", applied_spans=(RedactionSpan(
            start, start + len("SECRET"), "credential", placeholder,
        ),),
    )

    assert _has_unmapped_layout_variant(source, value, checked) is unmapped


@pytest.mark.parametrize(("placeholder", "blocked"), [
    ("[凭据]", False),
    ("", True),
    ("<span hidden>redacted</span>", True),
])
def test_layout_entity_mapping_uses_actual_redaction_boundary(
    tmp_path: Path, placeholder: str, *, blocked: bool,
) -> None:
    value = "Avery Vale"
    source = f"Avery SECRET Vale. {value}."
    layout = f"Presenter {value} at the meeting"
    page = _make_page(tmp_path / "out", "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    credential = source.index("SECRET")
    checked = DocumentRedaction(
        source, "complete", applied_spans=(RedactionSpan(
            credential, credential + len("SECRET"), "credential", placeholder,
        ),),
    )
    start = layout.index(value)
    layout_check = DocumentRedaction(
        layout, "complete", applied_spans=(RedactionSpan(
            start, start + len(value), "person_name", "[人名]", method="ner",
        ),),
    )
    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))

    if blocked:
        with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
            _layout_entity_edits(page, guard, checked, layout, layout_check)
        return
    extra, ambiguous = _layout_entity_edits(page, guard, checked, layout, layout_check)
    assert not ambiguous
    assert len(extra) == 1
    assert source[extra[0].start:extra[0].end] == value


@pytest.mark.parametrize("form", ["plain", "missing", "encoded"])
def test_fragmented_model_evidence_keeps_reliable_field_and_coverage(
    tmp_path: Path, form: str,
) -> None:
    layout = "Acme Research\n0"
    sources = {
        "plain": "Acme Research 0. Acme Research 0. Counter 0.",
        "missing": "Acme Research unknown 0. Counter 0.",
        "encoded": "Acme Research 0. Acme&#32;Research&#32;0.",
    }
    source = sources[form]
    page = _make_page(tmp_path / "out", "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    pii = PIIConfig(enable=True, ner_backend="none")
    guard = PIIGuard(pii)
    checked = guard.check_source_fields(source)
    zero = layout.index("0")
    layout_check = DocumentRedaction(
        layout, "complete",
        applied_spans=(
            RedactionSpan(0, zero - 1, "org_name", "[机构名]", method="ner"),
            RedactionSpan(zero, zero + 1, "org_name", "[机构名]", method="ner"),
        ),
        entity_evidence=(
            RedactionSpan(0, len(layout), "org_name", "[机构名]", method="ner"),
            RedactionSpan(0, len("Acme"), "person_name", "[人名]"),
        ),
    )
    if form != "plain":
        with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
            _layout_entity_edits(
                page, guard, checked, layout, layout_check, defer_ambiguous=True,
            )
        return
    extra, candidates = _layout_entity_edits(
        page, guard, checked, layout, layout_check, defer_ambiguous=True,
    )
    assert not extra
    assert len(candidates) == 2
    assert all(item.method == "field" for item in candidates)
    assert all(source[item.start:item.end] == "Acme Research 0" for item in candidates)


@pytest.mark.parametrize("reliable", [False, True])
def test_fragmented_model_punctuation_is_not_expanded_without_field_evidence(
    tmp_path: Path, *, reliable: bool,
) -> None:
    layout = "Acme Research\n。"
    source = "Acme Research。 Another sentence。"
    page = _make_page(tmp_path / "out", "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))
    point = layout.index("。")
    punctuation = RedactionSpan(point, point + 1, "org_name", "[机构名]", method="ner")
    evidence = [RedactionSpan(0, len(layout), "org_name", "[机构名]", method="ner")]
    if reliable:
        evidence.append(RedactionSpan(point, point + 1, "org_name", "[机构名]"))
    layout_check = DocumentRedaction(
        layout, "complete",
        applied_spans=(
            RedactionSpan(0, point - 1, "org_name", "[机构名]", method="ner"),
            punctuation,
        ),
        entity_evidence=tuple(evidence),
    )
    _, candidates = _layout_entity_edits(
        page, guard, guard.check_source_fields(source), layout, layout_check,
        defer_ambiguous=True,
    )
    periods = [item for item in candidates if source[item.start:item.end] == "。"]
    if reliable:
        assert periods
        assert all(item.method != "ner" for item in periods)
    else:
        assert not periods


@pytest.mark.parametrize("other_kind", ["person_name", "org_name"])
def test_fragmented_model_evidence_preserves_overlapping_categories(
    tmp_path: Path, other_kind: str,
) -> None:
    layout = "Acme Research\n0"
    source = "Acme Research  0. Counter 0."
    page = _make_page(tmp_path / "out", "page", source)
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))
    zero = layout.index("0")
    layout_check = DocumentRedaction(
        layout, "complete",
        applied_spans=(
            RedactionSpan(0, zero - 1, "org_name", "[机构名]", method="ner"),
            RedactionSpan(zero, zero + 1, "org_name", "[机构名]", method="ner"),
        ),
        entity_evidence=(
            RedactionSpan(0, len(layout), "org_name", "[机构名]", method="ner"),
            RedactionSpan(5, len(layout), other_kind, "[占位]", method="ner"),
        ),
    )
    extra, candidates = _layout_entity_edits(
        page, guard, guard.check_source_fields(source), layout, layout_check,
        defer_ambiguous=True,
    )
    assert not extra
    assert {item.kind for item in candidates} == {"org_name", other_kind}
    assert len(candidates) == len({"org_name", other_kind})
    assert all(source[item.start:item.end] == "Acme Research  0" for item in candidates)
    if other_kind == "person_name":
        assert _review_overlap_groups(candidates) == [1, 1]


def test_overlap_groups_include_transitive_intersections() -> None:
    edits = [
        RedactionSpan(start, end, "person_name", "[人名]", method="ner")
        for start, end in [(0, 4), (3, 6), (5, 8), (8, 10), (12, 14), (13, 15)]
    ]
    assert _review_overlap_groups(edits) == [1, 1, 1, None, 2, 2]


def test_technical_groups_require_same_value_kind_and_no_reliable_overlap() -> None:
    source = "same same same same same same"
    starts = (0, 5, 10, 15, 20, 25)
    edits = [RedactionSpan(start, start + 4, "person_name", "[人名]", method="ner")
             for start in starts]
    items = [
        ReviewItem(
            id=candidate_id("a" * 64, start, start + 4, "person_name"),
            page=1, line=1, column=start + 1, kind="person_name", context="⟦same⟧",
            requires_mask=False,
        )
        for start in starts
    ]
    items[2] = items[2].model_copy(update={"kind": "org_name"})
    items[3] = items[3].model_copy(update={"requires_mask": True, "overlap_group": 1})
    items[4] = items[4].model_copy(update={"overlap_group": 1})

    grouped = _group_technical_review_items(source, edits, items)
    assert [item.technical_group for item in grouped] == [1, 1, 2, None, None, 1]


def test_overlapping_layout_field_of_other_kind_cannot_be_released(
    tmp_path: Path,
) -> None:
    value = "Avery Vale Labs"
    page = _make_page(tmp_path / "out", "page", f"{value}\n\n{value}")
    layout = f"Author: {value}"
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    pii = PIIConfig(enable=True, ner_backend="none")
    guard = PIIGuard(pii)
    checked = guard.check_source_fields(page.text)
    start = layout.index(value)
    layout_check = DocumentRedaction(
        layout, "complete",
        applied_spans=(RedactionSpan(
            start, start + len(value), "org_name", "[机构名]", method="ner",
        ),),
        entity_evidence=(RedactionSpan(
            start, start + len("Avery Vale"), "person_name", "[人名]",
        ),),
    )
    _, ambiguous = _layout_entity_edits(
        page, guard, checked, layout, layout_check, defer_ambiguous=True,
    )
    assert len(ambiguous) == 2
    assert all(edit.method != "ner" for edit in ambiguous)


class _LayoutDetector:
    def __init__(self, person: str, layout: str) -> None:
        self.person = person
        self.layout = layout

    def detect(self, text: str) -> tuple[list[str], list[str]]:
        return [], []

    def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
        if self.layout not in text:
            return ()
        start = text.index(self.person)
        return (EntityOccurrence(start, start + len(self.person), "person_name"),)


class _OverlappingLayoutDetector:
    def __init__(self, layout: str) -> None:
        self.layout = layout

    def detect(self, text: str) -> tuple[list[str], list[str]]:
        return [], []

    def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
        if self.layout not in text:
            return ()
        person, org = "Avery Vale", "Vale Labs"
        person_start, org_start = text.index(person), text.index(org)
        return (
            EntityOccurrence(person_start, person_start + len(person), "person_name"),
            EntityOccurrence(org_start, org_start + len(org), "org_name"),
        )


class _MultilineLayoutDetector:
    def __init__(self, layout: str) -> None:
        self.layout = layout

    def detect(self, text: str) -> tuple[list[str], list[str]]:
        return [], []

    def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
        if self.layout not in text:
            return ()
        start = text.index(self.layout)
        return (EntityOccurrence(start, start + len(self.layout), "org_name"),)


class _BodyDetector:
    def __init__(self, terms: dict[str, str]) -> None:
        self.terms = terms

    def detect(self, text: str) -> tuple[list[str], list[str]]:
        return [], []

    def detect_occurrences(self, text: str) -> tuple[EntityOccurrence, ...]:
        found = []
        for value, kind in self.terms.items():
            start = text.find(value)
            if start >= 0:
                entity_kind: Literal["org_name", "person_name"] = (
                    "org_name" if kind == "org_name" else "person_name"
                )
                found.append(EntityOccurrence(start, start + len(value), entity_kind))
        return tuple(found)


async def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: Path, source: str,
    person: str, layout: str, session: LayoutReviewSession, pii: PIIConfig,
    *, changed_image: bool = False, detector: object | None = None,
    observed: list[MagicMock] | None = None,
    auto_correct: bool = True,
) -> str:
    detector = detector or _LayoutDetector(person, layout)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    page = _make_page(output, "page", source)
    if changed_image:
        with Image.new("RGB", (800, 600), "black") as image:
            image.save(page.image_path)
        page.geometry_sha256 = hashlib.sha256(page.image_path.read_bytes()).hexdigest()
    page.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    pipeline, llm, sent, engine = _review_pipeline([page], monkeypatch, refine=False)
    pipeline.config.canvas_ocr.auto_correct = auto_correct
    if observed is not None:
        observed.append(engine)
    with layout_review_scope(session):
        result = await pipeline.process_many(tmp_path, output, llm=llm, pii=pii)
    assert not sent
    return result.output_path.read_text("utf-8")


@pytest.mark.parametrize("layout_matches_body", [False, True])
async def test_review_can_keep_body_model_false_positive_and_mask_other_entity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, layout_matches_body: bool,
) -> None:
    technical, person, secret = "BRIDGE", "Avery Vale", "synthetic-secret-value"
    source = f"The {technical} transfer involved {person}; api_key={secret}."
    layout = source if layout_matches_body else "A separate diagram"
    detector = _BodyDetector({technical: "org_name", person: "person_name"})
    pii = PIIConfig(enable=True)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"

    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii,
                   detector=detector)
    manifest = json.loads(path.read_text("utf-8"))
    assert len(manifest["candidates"]) == 2
    assert secret not in path.read_text("utf-8")
    for item in manifest["candidates"]:
        context = item["context"]
        if f"⟦{technical}⟧" in context:
            assert person not in context
            item["decision"] = "technical"
        else:
            assert f"⟦{person}⟧" in context
            assert technical not in context
            item["decision"] = "sensitive"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, person,
        layout, LayoutReviewSession("apply", path), pii,
        detector=detector,
    )
    assert technical in result
    assert person not in result
    assert pii.person_name_placeholder in result
    assert secret not in result


async def test_body_model_review_cannot_release_reliable_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    technical, person = "BRIDGE", "Avery Vale"
    source = f"Author: {person}\n\nThe {technical} transfers messages."
    detector = _BodyDetector({technical: "org_name", person: "person_name"})
    pii = PIIConfig(enable=True)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   "A separate diagram", LayoutReviewSession("plan", path), pii,
                   detector=detector)
    manifest = json.loads(path.read_text("utf-8"))
    assert len(manifest["candidates"]) == 1
    assert f"⟦{technical}⟧" in manifest["candidates"][0]["context"]
    manifest["candidates"][0]["decision"] = "technical"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, person,
        "A separate diagram", LayoutReviewSession("apply", path), pii,
        detector=detector,
    )
    assert technical in result
    assert person not in result
    assert pii.person_name_placeholder in result


@pytest.mark.parametrize("decision", ["technical", "sensitive"])
async def test_unique_layout_model_hit_is_explicitly_reviewed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, decision: str,
) -> None:
    value = "Meridian"
    source = f"The {value} protocol transfers data."
    layout = f"Presenter {value} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, value,
                   layout, LayoutReviewSession("plan", path), pii)
    manifest = json.loads(path.read_text("utf-8"))
    assert len(manifest["candidates"]) == 1
    assert f"⟦{value}⟧" in manifest["candidates"][0]["context"]
    manifest["candidates"][0]["decision"] = decision
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, value,
        layout, LayoutReviewSession("apply", path), pii,
    )
    assert (value in result) is (decision == "technical")
    assert (pii.person_name_placeholder in result) is (decision == "sensitive")


@pytest.mark.parametrize("protect_host", [True, False])
async def test_technical_model_hit_keeps_independent_host_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, protect_host: bool,
) -> None:
    value = "adapter user@board"
    source = f"First {value} works.\n\nSecond {value} works."
    layout = f"Example {value} in a device diagram"
    pii = PIIConfig(enable=True, redact_org_name=False, redact_host=protect_host)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, value,
                   layout, LayoutReviewSession("plan", path), pii)
    manifest = json.loads(path.read_text("utf-8"))
    items = manifest["candidates"]
    assert len(items) == 2
    assert all(not item["requires_mask"] for item in items)
    assert all(pii.host_placeholder in item["context"] for item in items)
    for item in items:
        item["decision"] = "technical"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, value,
        layout, LayoutReviewSession("apply", path), pii,
    )
    if protect_host:
        assert result.count(f"adapter {pii.host_placeholder}") == 2
        assert "user@board" not in result
    else:
        assert result.count(value) == 2
    assert pii.person_name_placeholder not in result


async def test_overlapping_body_model_decisions_must_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization, person = "Meridian Device", "Device"
    source = f"The {organization} transfers messages."
    detector = _BodyDetector({organization: "org_name", person: "person_name"})
    pii = PIIConfig(enable=True)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   "A separate diagram", LayoutReviewSession("plan", path), pii,
                   detector=detector)
    manifest = json.loads(path.read_text("utf-8"))
    items = manifest["candidates"]
    assert len(items) == 2
    assert items[0]["overlap_group"] == items[1]["overlap_group"] is not None
    items[0]["decision"] = "technical"
    items[1]["decision"] = "sensitive"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
        await _run(tmp_path, monkeypatch, tmp_path / "rejected-out", source, person,
                   "A separate diagram", LayoutReviewSession("apply", path), pii,
                   detector=detector)
    assert not (tmp_path / "rejected-out" / "document.md").exists()


@pytest.mark.parametrize("auto_correct", [False, True])
async def test_markdown_interactive_review_uses_same_ocr_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, auto_correct: bool,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}."
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.md"
    output = tmp_path / "out"
    engines: list[MagicMock] = []

    def review(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled
        assert count == 2
        assert not retry
        assert not (output / "document.md").exists()
        text = path.read_text("utf-8")
        assert "# 本机隐私逐处复核" in text
        sections = text.split("### ")
        assert len(sections) == 3
        sections[1] = sections[1].replace("- [ ] 技术用语", "- [x] 技术用语")
        sections[2] = sections[2].replace("- [ ] 敏感信息", "- [x] 敏感信息")
        path.write_text("### ".join(sections), encoding="utf-8")
        return True

    session = LayoutReviewSession("interactive", path, waiter=review)
    result = await _run(
        tmp_path, monkeypatch, output, source, person, layout, session, pii,
        observed=engines, auto_correct=auto_correct,
    )
    assert session.applied
    assert len(engines) == 1
    assert engines[0].ocr.await_count == 1
    assert result.count(person) == 1
    assert result.count(pii.person_name_placeholder) == 1


async def test_technical_group_reaches_published_document_with_sensitive_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}.\n\nThird {person}."
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.md"

    def review(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, retry
        assert count == 3
        text = path.read_text("utf-8")
        text = text.replace("- [ ] 技术组 1：", "- [x] 技术组 1：")
        sections = text.split("### ")
        sections[2] = sections[2].replace("- [ ] 敏感信息", "- [x] 敏感信息")
        path.write_text("### ".join(sections), encoding="utf-8")
        return True

    result = await _run(
        tmp_path, monkeypatch, tmp_path / "out", source, person, layout,
        LayoutReviewSession("interactive", path, waiter=review), pii,
    )
    assert f"First {person}." in result
    assert f"Second {pii.person_name_placeholder}." in result
    assert f"Third {person}." in result


async def test_interactive_review_rejects_photo_change_while_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}."
    layout = f"Presenter {person} at the meeting"
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.md"
    output = tmp_path / "out"

    def review(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count, retry
        text = path.read_text("utf-8")
        path.write_text(
            text.replace("- [ ] 敏感信息", "- [x] 敏感信息"), encoding="utf-8",
        )
        with Image.new("RGB", (800, 600), "black") as image:
            image.save(output / "page.jpg")
        return True

    with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
        await _run(
            tmp_path, monkeypatch, output, source, person, layout,
            LayoutReviewSession("interactive", path, waiter=review),
            PIIConfig(enable=True, redact_org_name=False),
        )
    assert not (output / "document.md").exists()


@pytest.mark.parametrize("failure", ["cancel", "resource"])
async def test_interactive_failure_reports_safe_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}."
    layout = f"Presenter {person} at the meeting"
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.md"
    output = tmp_path / "out"

    def review(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count, retry
        if failure == "resource":
            raise LayoutReviewResourceError("无法释放 OCR 引擎")
        return False

    reason = ("pii_layout_review_cancelled" if failure == "cancel"
              else "pii_layout_review_resource_failed")
    with pytest.raises(RuntimeError, match=reason):
        await _run(
            tmp_path, monkeypatch, output, source, person, layout,
            LayoutReviewSession("interactive", path, waiter=review),
            PIIConfig(enable=True, redact_org_name=False),
        )
    assert not (output / "document.md").exists()
    report = json.loads((output / ".quality_report.json").read_text("utf-8"))
    assert any(item.get("metadata", {}).get("reason") == reason
               for item in report["issues"])
    assert person not in json.dumps(report)


async def test_interactive_cancellation_cleans_private_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docrestore.pipeline import pipeline as pipeline_mod
    from docrestore.pipeline.private_canvas import document_work_directory

    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}."
    layout = f"Presenter {person} at the meeting"
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.md"
    output = tmp_path / "out"
    started, exited = threading.Event(), threading.Event()
    original = document_work_directory
    workdirs: list[Path] = []

    @contextmanager
    def tracked(path: Path, *, private_canvas: bool) -> Iterator[Path]:
        with original(path, private_canvas=private_canvas) as work:
            workdirs.append(work)
            yield work

    def review(cancelled: threading.Event, count: int, retry: bool) -> bool:
        del count, retry
        started.set()
        cancelled.wait(5)
        exited.set()
        return False

    monkeypatch.setattr(pipeline_mod, "document_work_directory", tracked)
    task = asyncio.create_task(_run(
        tmp_path, monkeypatch, output, source, person, layout,
        LayoutReviewSession("interactive", path, waiter=review),
        PIIConfig(enable=True, redact_org_name=False),
    ))
    assert await asyncio.to_thread(started.wait, 5)
    assert workdirs
    assert workdirs[0].is_dir()
    assert not (output / "document.md").exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(exited.wait, 5)
    assert not workdirs[0].exists()
    assert not (output / "document.md").exists()


async def test_plan_and_apply_review_exact_occurrences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person, secret = "Avery Vale", "sample-secret-value"
    source = f"First {person}; api_key={secret}.\n\nSecond {person}."
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    plan = LayoutReviewSession("plan", path)
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, plan, pii)
    assert plan.created
    assert plan.count == 2
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (tmp_path / "plan-out" / "document.md").exists()
    text = path.read_text("utf-8")
    assert secret not in text
    manifest = json.loads(text)
    assert len(manifest["candidates"]) == 2
    assert all("⟦" in item["context"] and "⟧" in item["context"]
               for item in manifest["candidates"])
    manifest["candidates"][0]["decision"] = "technical"
    manifest["candidates"][1]["decision"] = "sensitive"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    apply = LayoutReviewSession("apply", path)
    delivered = await _run(tmp_path, monkeypatch, tmp_path / "final-out", source,
                           person, layout, apply, pii)
    assert apply.applied
    assert apply.count == 2
    assert delivered.count(person) == 1
    assert delivered.count(pii.person_name_placeholder) == 1
    assert secret not in delivered


async def test_review_rejects_pending_and_changed_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}."
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
        await _run(tmp_path, monkeypatch, tmp_path / "pending-out", source, person,
                   layout, LayoutReviewSession("apply", path), pii)
    assert not (tmp_path / "pending-out" / "document.md").exists()
    manifest = json.loads(path.read_text("utf-8"))
    for item in manifest["candidates"]:
        item["decision"] = "sensitive"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
        await _run(
            tmp_path, monkeypatch, tmp_path / "changed-out", source + "\nChanged.",
            person, layout, LayoutReviewSession("apply", path), pii,
        )
    assert not (tmp_path / "changed-out" / "document.md").exists()
    with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
        await _run(
            tmp_path, monkeypatch, tmp_path / "changed-photo", source,
            person, layout, LayoutReviewSession("apply", path), pii,
            changed_image=True,
        )
    assert not (tmp_path / "changed-photo" / "document.md").exists()


async def test_overlapping_layout_candidates_require_consistent_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person, org = "Avery Vale", "Vale Labs"
    source = "First Avery Vale Labs.\n\nSecond Avery Vale Labs."
    layout = f"{person} near separate {org}"
    detector = _OverlappingLayoutDetector(layout)
    pii = PIIConfig(enable=True)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    plan = LayoutReviewSession("plan", path)
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, plan, pii, detector=detector)
    manifest = json.loads(path.read_text("utf-8"))
    items = manifest["candidates"]
    assert len(items) == 4
    assert [item["overlap_group"] for item in items] == [1, 1, 2, 2]
    for item, decision in zip(
        items, ["technical", "sensitive", "sensitive", "sensitive"], strict=True,
    ):
        item["decision"] = decision
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
        await _run(tmp_path, monkeypatch, tmp_path / "conflict-out", source, person,
                   layout, LayoutReviewSession("apply", path), pii, detector=detector)
    assert not (tmp_path / "conflict-out" / "document.md").exists()
    items[1]["decision"] = "technical"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, person, layout,
        LayoutReviewSession("apply", path), pii, detector=detector,
    )
    assert result.count("Avery Vale Labs") == 1
    assert result.count(pii.person_name_placeholder) + result.count(
        pii.org_name_placeholder,
    ) == 1


async def test_protected_layout_candidate_requires_explicit_technical_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\n```text\n{person}\n```"
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    plan = LayoutReviewSession("plan", path)
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, plan, pii)
    manifest = json.loads(path.read_text("utf-8"))
    items = manifest["candidates"]
    assert len(items) == 2
    assert [item["protected"] for item in items] == [False, True]
    items[0]["decision"] = "sensitive"
    items[1]["decision"] = "sensitive"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pii_layout_review_protected"):
        await _run(tmp_path, monkeypatch, tmp_path / "protected-out", source, person,
                   layout, LayoutReviewSession("apply", path), pii)
    assert not (tmp_path / "protected-out" / "document.md").exists()
    items[1]["decision"] = "technical"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, person, layout,
        LayoutReviewSession("apply", path), pii,
    )
    assert f"First {pii.person_name_placeholder}." in result
    assert f"```text\n{person}\n```" in result


async def test_protected_reliable_field_cannot_be_released_by_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\n```text\n{person}\n```"
    layout = f"Author: {person}"
    pii = PIIConfig(enable=True, ner_backend="none")
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    manifest = json.loads(path.read_text("utf-8"))
    assert any(item["protected"] and item["requires_mask"]
               for item in manifest["candidates"])
    for item in manifest["candidates"]:
        item["decision"] = "sensitive"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pii_layout_review_protected"):
        await _run(tmp_path, monkeypatch, tmp_path / "final-out", source, person,
                   layout, LayoutReviewSession("apply", path), pii)
    assert not (tmp_path / "final-out" / "document.md").exists()


@pytest.mark.parametrize("reliable", [False, True])
@pytest.mark.parametrize("folded", [False, True])
@pytest.mark.parametrize("structure", ["block", "inline", "html"])
async def test_review_normalized_protected_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, reliable: bool, folded: bool,
    structure: str,
) -> None:
    person = "Avery Vale"
    variant = person.lower() if folded else person
    fragment = {
        "block": f"```text\n{variant}\n```",
        "inline": f"`{variant}`",
        "html": f'<span title="{variant}">Text</span>',
    }[structure]
    source = f"First {person}.\n\n{fragment}"
    layout = f"Author: {person}" if reliable else f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, ner_backend="none" if reliable else "spacy")
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    manifest = json.loads(path.read_text("utf-8"))
    items = manifest["candidates"]
    protected = next(item for item in items if item["protected"])
    assert protected["requires_mask"] is reliable
    for item in items:
        item["decision"] = "sensitive"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pii_layout_review_protected"):
        await _run(tmp_path, monkeypatch, tmp_path / "protected-out", source, person,
                   layout, LayoutReviewSession("apply", path), pii)
    assert not (tmp_path / "protected-out" / "document.md").exists()
    protected["decision"] = "technical"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    if reliable:
        with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
            await _run(tmp_path, monkeypatch, tmp_path / "final-out", source, person,
                       layout, LayoutReviewSession("apply", path), pii)
        assert not (tmp_path / "final-out" / "document.md").exists()
        return
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, person, layout,
        LayoutReviewSession("apply", path), pii,
    )
    assert f"First {pii.person_name_placeholder}." in result
    assert fragment in result


async def test_review_distinguishes_normalized_entity_occurrences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    lower, nbsp, invisible = "avery vale", "Avery\u00a0Vale", "Avery\u200b Vale"
    source = (
        f"First {lower}.\n\nSecond {nbsp}.\n\nThird {invisible}.\n\nExact {person}."
    )
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    plan = LayoutReviewSession("plan", path)
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, plan, pii)
    assert plan.count == 4
    manifest = json.loads(path.read_text("utf-8"))
    for item, decision in zip(
        manifest["candidates"], ["technical", "sensitive", "technical", "sensitive"],
        strict=True,
    ):
        item["decision"] = decision
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    delivered = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, person, layout,
        LayoutReviewSession("apply", path), pii,
    )
    assert lower in delivered
    assert invisible in delivered
    assert nbsp not in delivered
    assert person not in delivered
    assert delivered.count(pii.person_name_placeholder) == 2


@pytest.mark.parametrize("line_break", [False, True])
@pytest.mark.parametrize("decision", ["sensitive", "technical"])
async def test_multiline_model_hit_does_not_expand_numeric_fragment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, line_break: bool, decision: str,
) -> None:
    layout = "Acme Research\n0"
    middle = "\n  " if line_break else "  "
    source = f"Intro Acme Research{middle}0.\n\nCounter 0 and 0."
    pii = PIIConfig(enable=True, redact_person_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    detector = _MultilineLayoutDetector(layout)

    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, layout,
                   layout, LayoutReviewSession("plan", path), pii, detector=detector)
    manifest = json.loads(path.read_text("utf-8"))
    items = manifest["candidates"]
    assert len(items) == 1
    assert "Acme Research" in items[0]["context"]
    items[0]["decision"] = decision
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, layout, layout,
        LayoutReviewSession("apply", path), pii, detector=detector,
    )
    assert "Counter 0 and 0." in result
    if decision == "technical":
        assert f"Acme Research{middle}0." in result
    else:
        assert "Acme Research" not in result
        expected = ("[机构名]\n  [机构名]." if line_break else "[机构名].")
        assert expected in result


async def test_review_shows_complete_long_table_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    before = " ".join(f"field{i}" for i in range(100))
    after = " ".join(f"detail{i}" for i in range(100))
    source = f"<table><tr><td>{before} {person} / {person} {after}</td></tr></table>"
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"

    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    manifest = json.loads(path.read_text("utf-8"))
    assert len(manifest["candidates"]) == 2
    for item in manifest["candidates"]:
        assert before in item["context"]
        assert after in item["context"]
        assert f"⟦{person}⟧" in item["context"]


@pytest.mark.parametrize("unique_context", [False, True])
async def test_review_technical_variant_only_when_field_is_uniquely_mapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, unique_context: bool,
) -> None:
    person = "Avery Vale"
    variant = "avery vale"
    source = f"Author: {person}\nTopic: Systems\n\nThe {variant} protocol."
    layout = (f"Author: {person}\nTopic: Systems" if unique_context
              else f"Author: {person}\nUnmatched layout context")
    pii = PIIConfig(enable=True, ner_backend="none")
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    manifest = json.loads(path.read_text("utf-8"))
    items = manifest["candidates"]
    assert len(items) == 1
    assert items[0]["requires_mask"] is not unique_context
    items[0]["decision"] = "technical"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    if not unique_context:
        with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
            await _run(tmp_path, monkeypatch, tmp_path / "final-out", source, person,
                       layout, LayoutReviewSession("apply", path), pii)
        assert not (tmp_path / "final-out" / "document.md").exists()
        return
    result = await _run(
        tmp_path, monkeypatch, tmp_path / "final-out", source, person, layout,
        LayoutReviewSession("apply", path), pii,
    )
    assert f"Author: {pii.person_name_placeholder}" in result
    assert f"The {variant} protocol." in result


async def test_review_rejects_unmapped_encoded_variant_even_with_safe_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = "First avery vale.\n\nSecond Avery&#32;Vale."
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    assert not path.exists()


async def test_review_does_not_collapse_multiline_entity_into_one_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = "First avery\nvale."
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    assert not path.exists()


async def test_review_rejects_unicode_composition_without_exact_source_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Café Vale"
    source = "First Cafe\u0301 Vale."
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    assert not path.exists()


async def test_review_cannot_release_reliable_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    source = f"First {person}.\n\nSecond {person}."
    layout = f"Author: {person}"
    pii = PIIConfig(enable=True, ner_backend="none")
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", source, person,
                   layout, LayoutReviewSession("plan", path), pii)
    manifest = json.loads(path.read_text("utf-8"))
    assert all(item["requires_mask"] for item in manifest["candidates"])
    for item in manifest["candidates"]:
        item["decision"] = "technical"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pii_layout_review_invalid"):
        await _run(tmp_path, monkeypatch, tmp_path / "final-out", source, person,
                   layout, LayoutReviewSession("apply", path), pii)
    assert not (tmp_path / "final-out" / "document.md").exists()


async def test_empty_review_plan_still_publishes_only_after_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    layout = f"Presenter {person} at the meeting"
    pii = PIIConfig(enable=True, redact_org_name=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    plan = LayoutReviewSession("plan", path)
    with pytest.raises(RuntimeError, match="pii_layout_review_required"):
        await _run(tmp_path, monkeypatch, tmp_path / "plan-out", "Ordinary text.",
                   person, layout, plan, pii)
    assert plan.created
    assert plan.count == 0
    assert not (tmp_path / "plan-out" / "document.md").exists()
    apply = LayoutReviewSession("apply", path)
    result = await _run(tmp_path, monkeypatch, tmp_path / "final-out", "Ordinary text.",
                        person, layout, apply, pii)
    assert apply.applied
    assert "Ordinary text." in result


async def test_producer_failure_does_not_publish_partial_review_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = "Avery Vale"
    layout = f"Presenter {person} at the meeting"
    detector = _LayoutDetector(person, layout)
    monkeypatch.setattr(document_mod, "get_detector", lambda _: detector)
    monkeypatch.setattr(guard_mod, "get_detector", lambda _: detector)
    out = tmp_path / "out"
    first = _make_page(out, "first", f"First {person}.\n\nSecond {person}.")
    first.layout_regions = [LayoutRegion((0, 0, 100, 20), "text", layout)]
    second = _make_page(out, "second", "Presentation by Avery&#32;Vale.")
    second.layout_regions = [
        LayoutRegion((0, 0, 100, 20), "text", f"Author: {person}"),
    ]
    pipeline, llm, _, _ = _review_pipeline([first, second], monkeypatch, refine=False)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with layout_review_scope(LayoutReviewSession("plan", path)):
        with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
            await pipeline.process_many(
                tmp_path, out, llm=llm, pii=PIIConfig(enable=True),
            )
    assert not path.exists()
    assert not (out / "document.md").exists()
    report = json.loads((out / ".quality_report.json").read_text("utf-8"))
    assert any(
        item.get("metadata", {}).get("reason") == "pii_layout_mapping_ambiguous"
        for item in report["issues"]
    )
    assert person not in json.dumps(report)


@pytest.mark.parametrize("field", ["pii_source_edits", "pii_layout_ambiguous_edits"])
def test_layout_edit_cannot_disappear_into_encoded_final_document(
    tmp_path: Path, field: str,
) -> None:
    person = "Avery Vale"
    page = _make_page(tmp_path / "out", "page", person)
    edit = RedactionSpan(0, len(person), "person_name", "[人名]", method="ner")
    setattr(page, field, (edit,))
    source = f"<!-- page: {page.image_path.name} -->\nAvery&#32;Vale"
    pii = PIIConfig(enable=True, ner_backend="none")
    redaction = PIIGuard(pii).check_source_fields(source)
    with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
        _project_local_layout_edits(
            source, redaction, [page], (), pii,
        )


def test_layout_evidence_does_not_expand_to_unrelated_page_case_variant(
    tmp_path: Path,
) -> None:
    person = "Avery Vale"
    first = _make_page(tmp_path / "out", "first", person)
    second = _make_page(tmp_path / "out", "second", "The avery vale protocol.")
    first.pii_source_edits = (
        RedactionSpan(0, len(person), "person_name", "[人名]", method="field"),
    )
    source = (
        f"<!-- page: {first.image_path.name} -->\n{person}\n\n"
        f"<!-- page: {second.image_path.name} -->\n{second.raw_text}"
    )
    pii = PIIConfig(enable=True, ner_backend="none")
    redaction = PIIGuard(pii).check_source_fields(source)
    delivered = _project_local_layout_edits(
        source, redaction, [first, second], (), pii,
    )
    assert "[人名]" in delivered.text
    assert "The avery vale protocol." in delivered.text


@pytest.mark.parametrize(
    ("pending_kind", "pending_method", "blocked"),
    [("org_name", "ner", True), ("person_name", "ner", True),
     ("person_name", "field", False)],
)
def test_pending_variant_must_preserve_reliable_evidence(
    tmp_path: Path, pending_kind: str, pending_method: str, *, blocked: bool,
) -> None:
    person, variant = "Avery Vale", "avery vale"
    page = _make_page(tmp_path / "out", "page", f"{person} and {variant}.")
    page.pii_source_edits = (
        RedactionSpan(0, len(person), "person_name", "[人名]", method="field"),
    )
    source = f"<!-- page: {page.image_path.name} -->\n{page.raw_text}"
    start = source.index(variant)
    pending = (RedactionSpan(
        start, start + len(variant), pending_kind, "[占位]", method=pending_method,
    ),)
    guard = PIIGuard(PIIConfig(enable=True, ner_backend="none"))
    redaction = guard.check_source_fields(source)
    if blocked:
        with pytest.raises(RuntimeError, match="pii_layout_mapping_ambiguous"):
            _check_local_layout_variants(source, redaction, [page], pending)
    else:
        _check_local_layout_variants(source, redaction, [page], pending)


def test_known_layout_edit_in_protected_final_is_included_for_review(
    tmp_path: Path,
) -> None:
    from docrestore.privacy.markup import markdown_blocks

    person = "Avery Vale"
    page = _make_page(tmp_path / "out", "page", person)
    page.pii_source_edits = (
        RedactionSpan(0, len(person), "person_name", "[人名]", method="ner"),
    )
    page.pii_review_input_sha256 = hashlib.sha256(
        page.image_path.read_bytes(),
    ).hexdigest()
    page.pii_review_input_count = 1
    source = f"<!-- page: {page.image_path.name} -->\n```text\n{person}\n```"
    pii = PIIConfig(enable=True, ner_backend="none")
    redaction = PIIGuard(pii).check_source_fields(source)
    directory = tmp_path / "private-review"
    directory.mkdir(mode=0o700)
    path = directory / "review.json"
    with layout_review_scope(LayoutReviewSession("plan", path)):
        with pytest.raises(RuntimeError, match="pii_layout_review_required"):
            _project_local_layout_edits(
                source, redaction, [page],
                markdown_blocks(source).literal_ranges, pii,
            )
    items = json.loads(path.read_text("utf-8"))["candidates"]
    assert len(items) == 1
    assert items[0]["protected"]
    manifest = json.loads(path.read_text("utf-8"))
    manifest["candidates"][0]["decision"] = "technical"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with layout_review_scope(LayoutReviewSession("apply", path)):
        delivered = _project_local_layout_edits(
            source, redaction, [page],
            markdown_blocks(source).literal_ranges, pii,
        )
    assert delivered.text == source
