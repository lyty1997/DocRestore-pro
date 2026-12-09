# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""复核文件的权限、来源绑定和完整决定。"""

import json
import os
import threading
from pathlib import Path

import pytest

from docrestore.pipeline.config import PIIConfig
from docrestore.privacy import layout_review as layout_review_mod
from docrestore.privacy.layout_review import (
    LayoutReviewError,
    LayoutReviewProtectedError,
    LayoutReviewSession,
    ReviewItem,
    candidate_id,
    source_digest,
)


def _item(source: str, *, requires_mask: bool = False) -> ReviewItem:
    return ReviewItem(
        id=candidate_id(source_digest(source), 0, 4, "person_name"),
        page=1, line=1, column=1, kind="person_name", context="⟦name⟧",
        requires_mask=requires_mask,
    )


def test_review_requires_private_directory_and_rejects_overwrite(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o755)
    path = directory / "items.json"
    with pytest.raises(LayoutReviewError):
        LayoutReviewSession("plan", path)
    directory.chmod(0o700)
    path.write_text("existing", encoding="utf-8")
    with pytest.raises(LayoutReviewError):
        LayoutReviewSession("plan", path)
    assert path.read_text("utf-8") == "existing"


@pytest.mark.parametrize(
    "unsafe", ["permissions", "symlink", "hardlink", "invalid", "fifo"],
)
def test_review_apply_rejects_unsafe_files(tmp_path: Path, unsafe: str) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    target = directory / "target.json"
    target.write_text("{}", encoding="utf-8")
    target.chmod(0o600 if unsafe != "permissions" else 0o644)
    path = directory / "items.json"
    if unsafe == "symlink":
        path.symlink_to(target)
    elif unsafe == "hardlink":
        os.link(target, path)
    elif unsafe == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path = target
    with pytest.raises(LayoutReviewError):
        LayoutReviewSession("apply", path)


def test_review_rejects_changed_directory_during_ocr(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.json"
    session = LayoutReviewSession("plan", path)
    directory.rename(tmp_path / "old-review")
    directory.mkdir(mode=0o700)
    with pytest.raises(LayoutReviewError, match="目录已变化"):
        session.resolve("name", PIIConfig(enable=True), "a" * 64, [_item("name")])
    assert not path.exists()


def test_review_validates_all_decisions_source_and_configuration(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.json"
    source = "name"
    config = PIIConfig(enable=True)
    item = _item(source, requires_mask=True)
    assert (
        LayoutReviewSession("plan", path).resolve(source, config, "a" * 64, [item])
        is None
    )
    saved = json.loads(path.read_text("utf-8"))
    saved["candidates"][0]["decision"] = "technical"
    path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(LayoutReviewError, match="可靠字段"):
        LayoutReviewSession("apply", path).resolve(source, config, "a" * 64, [item])
    saved["candidates"][0]["decision"] = "sensitive"
    path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(LayoutReviewError, match="来源已变化"):
        LayoutReviewSession("apply", path).resolve(
            source + "!", config, "a" * 64, [item],
        )
    with pytest.raises(LayoutReviewError, match="照片已变化"):
        LayoutReviewSession("apply", path).resolve(source, config, "b" * 64, [item])
    changed = config.model_copy(update={"person_name_placeholder": "[other]"})
    with pytest.raises(LayoutReviewError, match="配置已变化"):
        LayoutReviewSession("apply", path).resolve(source, changed, "a" * 64, [item])
    decisions = LayoutReviewSession("apply", path).resolve(
        source, config, "a" * 64, [item],
    )
    assert decisions == {item.id: "sensitive"}


def test_review_rejects_changes_during_ocr(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.json"
    item = _item("name")
    config = PIIConfig(enable=True)
    LayoutReviewSession("plan", path).resolve("name", config, "a" * 64, [item])
    saved = json.loads(path.read_text("utf-8"))
    saved["candidates"][0]["decision"] = "technical"
    path.write_text(json.dumps(saved), encoding="utf-8")
    session = LayoutReviewSession("apply", path)
    saved["candidates"][0]["decision"] = "sensitive"
    path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(LayoutReviewError, match="处理期间发生变化"):
        session.resolve("name", config, "a" * 64, [item])


def test_empty_plan_still_requires_separate_apply(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.json"
    config = PIIConfig(enable=True)
    plan = LayoutReviewSession("plan", path)
    assert plan.resolve("source", config, "a" * 64, []) is None
    assert plan.created
    assert plan.count == 0
    apply = LayoutReviewSession("apply", path)
    assert apply.resolve("source", config, "a" * 64, []) == {}
    assert apply.applied


def test_overlap_group_with_reliable_field_must_be_masked_together(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.json"
    source = "names"
    config = PIIConfig(enable=True)
    first = _item(source, requires_mask=True).model_copy(update={"overlap_group": 1})
    second = _item(source).model_copy(update={
        "id": candidate_id(source_digest(source), 1, 5, "person_name"),
        "overlap_group": 1,
    })
    candidates = [first, second]
    LayoutReviewSession("plan", path).resolve(source, config, "a" * 64, candidates)
    saved = json.loads(path.read_text("utf-8"))
    saved["candidates"][0]["decision"] = "sensitive"
    saved["candidates"][1]["decision"] = "technical"
    path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(LayoutReviewError, match="重叠候选"):
        LayoutReviewSession("apply", path).resolve(source, config, "a" * 64, candidates)
    saved["candidates"][1]["decision"] = "sensitive"
    path.write_text(json.dumps(saved), encoding="utf-8")
    assert LayoutReviewSession("apply", path).resolve(
        source, config, "a" * 64, candidates,
    ) == {first.id: "sensitive", second.id: "sensitive"}


def test_interactive_markdown_retries_unfinished_or_modified_review(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    item = _item("name").model_copy(update={"context": "⟦name⟧ ```demo```\u2028next"})
    attempts: list[bool] = []
    original = ""

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        nonlocal original
        del cancelled
        assert count == 1
        attempts.append(retry)
        if len(attempts) == 1:
            original = path.read_text("utf-8")
            assert original.startswith("# 本机隐私逐处复核")
            assert "⟦name⟧ ```demo``` ⏎ next" in original
            assert "````text" in original
            path.write_text(original.replace("需要判断", "伪造"), encoding="utf-8")
        elif len(attempts) == 2:
            path.write_text(original, encoding="utf-8")
        else:
            path.write_text(
                original.replace("- [ ] 技术用语", "- [x] 技术用语"),
                encoding="utf-8",
            )
        return True

    session = LayoutReviewSession("interactive", path, waiter=waiter)
    assert session.resolve("name", PIIConfig(enable=True), "a" * 64, [item]) == {
        item.id: "technical",
    }
    assert attempts == [False, True, True]
    assert session.applied
    assert path.stat().st_mode & 0o777 == 0o600


def test_interactive_protected_sensitive_content_stops(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    item = _item("name").model_copy(update={"protected": True})

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count, retry
        path.write_text(
            path.read_text("utf-8").replace("- [ ] 敏感信息", "- [x] 敏感信息"),
            encoding="utf-8",
        )
        return True

    session = LayoutReviewSession("interactive", path, waiter=waiter)
    with pytest.raises(LayoutReviewProtectedError):
        session.resolve("name", PIIConfig(enable=True), "a" * 64, [item])
    assert not session.applied


def test_interactive_markdown_explains_group_mask_requirement(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    first = _item("names", requires_mask=True).model_copy(update={"overlap_group": 1})
    second = _item("names").model_copy(update={
        "id": candidate_id(source_digest("names"), 1, 5, "person_name"),
        "overlap_group": 1,
    })

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count, retry
        content = path.read_text("utf-8")
        assert "规则：必须遮盖（同组可靠字段）" in content
        path.write_text(
            content.replace("- [ ] 敏感信息", "- [x] 敏感信息"), encoding="utf-8",
        )
        return True

    session = LayoutReviewSession("interactive", path, waiter=waiter)
    decisions = session.resolve(
        "names", PIIConfig(enable=True), "a" * 64, [first, second],
    )
    assert decisions == {
        first.id: "sensitive", second.id: "sensitive",
    }


def test_interactive_required_group_covers_reliable_overlap(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    first = _item("names", requires_mask=True).model_copy(update={"overlap_group": 1})
    second = _item("names").model_copy(update={
        "id": candidate_id(source_digest("names"), 1, 5, "person_name"),
        "overlap_group": 1,
    })

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count
        assert not retry
        content = path.read_text("utf-8")
        assert "必须遮盖组" in content
        content = content.replace("- [ ] 必须遮盖组：", "- [x] 必须遮盖组：")
        path.write_text(content, encoding="utf-8")
        return True

    decisions = LayoutReviewSession("interactive", path, waiter=waiter).resolve(
        "names", PIIConfig(enable=True), "a" * 64, [first, second],
    )
    assert decisions == {first.id: "sensitive", second.id: "sensitive"}


@pytest.mark.parametrize("overridden", [1, 2])
def test_required_group_rejects_technical_override(
    tmp_path: Path, *, overridden: int,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    first = _item("names", requires_mask=True).model_copy(update={"overlap_group": 1})
    second = _item("names").model_copy(update={
        "id": candidate_id(source_digest("names"), 1, 5, "person_name"),
        "overlap_group": 1,
    })
    attempts: list[bool] = []
    original = ""

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        nonlocal original
        del cancelled, count
        attempts.append(retry)
        if not retry:
            original = path.read_text("utf-8")
            text = original.replace("- [ ] 必须遮盖组：", "- [x] 必须遮盖组：")
            sections = text.split("### ")
            sections[overridden] = sections[overridden].replace(
                "- [ ] 技术用语", "- [x] 技术用语",
            )
            text = "### ".join(sections)
        else:
            text = original.replace("- [ ] 必须遮盖组：", "- [x] 必须遮盖组：")
        path.write_text(text, encoding="utf-8")
        return True

    decisions = LayoutReviewSession("interactive", path, waiter=waiter).resolve(
        "names", PIIConfig(enable=True), "a" * 64, [first, second],
    )
    assert attempts == [False, True]
    assert decisions == {first.id: "sensitive", second.id: "sensitive"}


def test_interactive_technical_group_respects_individual_sensitive_override(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    source = "name name name author"
    config = PIIConfig(enable=True)
    items = [
        _item(source).model_copy(update={
            "id": candidate_id(source_digest(source), start, start + 4, "person_name"),
            "column": start + 1, "technical_group": 1,
        })
        for start in (0, 5, 10)
    ]
    required = _item(source, requires_mask=True).model_copy(update={
        "id": candidate_id(source_digest(source), 15, 21, "person_name"),
        "column": 16,
    })
    items.append(required)

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, retry
        assert count == 4
        text = path.read_text("utf-8")
        assert "技术组 1" in text
        text = text.replace("- [ ] 技术组 1：", "- [x] 技术组 1：")
        sections = text.split("### ")
        sections[3] = sections[3].replace("- [ ] 敏感信息", "- [x] 敏感信息")
        sections[4] = sections[4].replace("- [ ] 敏感信息", "- [x] 敏感信息")
        path.write_text("### ".join(sections), encoding="utf-8")
        return True

    session = LayoutReviewSession("interactive", path, waiter=waiter)
    assert session.resolve(source, config, "a" * 64, items) == {
        items[0].id: "technical", items[1].id: "technical",
        items[2].id: "sensitive", required.id: "sensitive",
    }


def test_interactive_sensitive_group_respects_individual_technical_override(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    source = "name name name"
    items = [
        _item(source).model_copy(update={
            "id": candidate_id(source_digest(source), start, start + 4, "person_name"),
            "column": start + 1, "technical_group": 1,
        })
        for start in (0, 5, 10)
    ]

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count, retry
        text = path.read_text("utf-8")
        assert "敏感组 1" in text
        text = text.replace("- [ ] 敏感组 1：", "- [x] 敏感组 1：")
        sections = text.split("### ")
        sections[2] = sections[2].replace("- [ ] 技术用语", "- [x] 技术用语")
        path.write_text("### ".join(sections), encoding="utf-8")
        return True

    decisions = LayoutReviewSession("interactive", path, waiter=waiter).resolve(
        source, PIIConfig(enable=True), "a" * 64, items,
    )
    assert decisions == {
        items[0].id: "sensitive", items[1].id: "technical", items[2].id: "sensitive",
    }


def test_interactive_group_requires_one_decision_and_accepts_singleton(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    source = "name"
    item = _item(source).model_copy(update={"technical_group": 1})
    attempts: list[bool] = []

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count
        attempts.append(retry)
        text = path.read_text("utf-8")
        if not retry:
            text = text.replace("- [ ] 技术组 1：", "- [x] 技术组 1：")
            text = text.replace("- [ ] 敏感组 1：", "- [x] 敏感组 1：")
        else:
            text = text.replace("- [x] 技术组 1：", "- [ ] 技术组 1：")
        path.write_text(text, encoding="utf-8")
        return True

    decisions = LayoutReviewSession("interactive", path, waiter=waiter).resolve(
        source, PIIConfig(enable=True), "a" * 64, [item],
    )
    assert attempts == [False, True]
    assert decisions == {item.id: "sensitive"}


def test_technical_group_cannot_include_reliable_field(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    source = "names"
    item = _item(source, requires_mask=True).model_copy(update={"technical_group": 1})
    second = _item(source).model_copy(update={
        "id": candidate_id(source_digest(source), 1, 5, "person_name"),
        "technical_group": 1,
    })
    session = LayoutReviewSession("interactive", path, waiter=lambda *_: True)
    with pytest.raises(LayoutReviewError, match="可靠字段"):
        session.resolve(source, PIIConfig(enable=True), "a" * 64, [item, second])
    assert not path.exists()


def test_technical_group_label_may_contain_checkbox_text(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    source = "names"
    first = _item(source).model_copy(update={
        "technical_group": 1, "context": "⟦term[ ]⟧",
    })
    second = first.model_copy(update={
        "id": candidate_id(source_digest(source), 1, 5, "person_name"),
    })

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count
        assert not retry
        text = path.read_text("utf-8")
        assert "term[ ]" in text
        path.write_text(text.replace("- [ ] 技术组 1：", "- [x] 技术组 1："),
                        encoding="utf-8")
        return True

    decisions = LayoutReviewSession("interactive", path, waiter=waiter).resolve(
        source, PIIConfig(enable=True), "a" * 64, [first, second],
    )
    assert decisions == {first.id: "technical", second.id: "technical"}


def test_technical_group_label_does_not_guess_ambiguous_markers(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    source = "names"
    first = _item(source).model_copy(update={
        "technical_group": 1, "context": "⟦原文符号⟧ ⟦候选⟧",
    })
    second = first.model_copy(update={
        "id": candidate_id(source_digest(source), 1, 5, "person_name"),
    })

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        del cancelled, count, retry
        text = path.read_text("utf-8")
        group_line = next(line for line in text.splitlines() if "技术组 1：" in line)
        assert "详见下方各项" in group_line
        path.write_text(text.replace("- [ ] 技术组 1：", "- [x] 技术组 1："),
                        encoding="utf-8")
        return True

    decisions = LayoutReviewSession("interactive", path, waiter=waiter).resolve(
        source, PIIConfig(enable=True), "a" * 64, [first, second],
    )
    assert decisions == {first.id: "technical", second.id: "technical"}


def test_oversized_review_fails_without_publishing_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    item = _item("name").model_copy(update={"context": "⟦name⟧" + "x" * 500})
    monkeypatch.setattr(layout_review_mod, "_MAX_REVIEW_BYTES", 256)
    session = LayoutReviewSession("interactive", path, waiter=lambda *_: True)
    with pytest.raises(LayoutReviewError, match="超过大小上限"):
        session.resolve("name", PIIConfig(enable=True), "a" * 64, [item])
    assert not path.exists()


def test_technical_group_cannot_override_overlapping_sensitive_decision(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"
    source = "names"
    first = _item(source).model_copy(update={"technical_group": 1, "overlap_group": 1})
    second = first.model_copy(update={
        "id": candidate_id(source_digest(source), 1, 5, "person_name"),
    })
    attempts: list[bool] = []
    original = ""

    def waiter(cancelled: object, count: int, retry: bool) -> bool:
        nonlocal original
        del cancelled, count
        attempts.append(retry)
        if not retry:
            original = path.read_text("utf-8")
            text = original.replace("- [ ] 技术组 1：", "- [x] 技术组 1：")
            sections = text.split("### ")
            sections[1] = sections[1].replace("- [ ] 敏感信息", "- [x] 敏感信息")
            path.write_text("### ".join(sections), encoding="utf-8")
        else:
            path.write_text(original.replace("- [ ] 敏感信息", "- [x] 敏感信息"),
                            encoding="utf-8")
        return True

    decisions = LayoutReviewSession("interactive", path, waiter=waiter).resolve(
        source, PIIConfig(enable=True), "a" * 64, [first, second],
    )
    assert attempts == [False, True]
    assert decisions == {first.id: "sensitive", second.id: "sensitive"}


def test_interactive_cancel_keeps_no_decision(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    session = LayoutReviewSession(
        "interactive", directory / "items.md", waiter=lambda *_: False,
    )
    with pytest.raises(LayoutReviewError, match="已取消"):
        session.resolve("name", PIIConfig(enable=True), "a" * 64, [_item("name")])
    assert not session.applied


def test_interactive_cancel_wins_over_simultaneous_confirmation(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir(mode=0o700)
    path = directory / "items.md"

    def waiter(cancelled: threading.Event, count: int, retry: bool) -> bool:
        del count, retry
        path.write_text(
            path.read_text("utf-8").replace("- [ ] 敏感信息", "- [x] 敏感信息"),
            encoding="utf-8",
        )
        cancelled.set()
        return True

    session = LayoutReviewSession("interactive", path, waiter=waiter)
    with pytest.raises(LayoutReviewError, match="已取消"):
        session.resolve("name", PIIConfig(enable=True), "a" * 64, [_item("name")])
    assert not session.applied
