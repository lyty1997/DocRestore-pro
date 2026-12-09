# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""本机版面歧义复核：清单与决定绑定完整来源、配置和逐次候选。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from docrestore.pipeline.config import PIIConfig

_MAX_REVIEW_BYTES = 5_000_000


class LayoutReviewError(ValueError):
    """复核清单不存在、不安全或与当前来源不一致。"""


class LayoutReviewProtectedError(LayoutReviewError):
    """敏感内容位于不能自动更改的受保护结构中。"""


class LayoutReviewCancelledError(LayoutReviewError):
    """用户取消会话或确认输入已关闭。"""


class LayoutReviewResourceError(LayoutReviewError):
    """等待复核前无法安全释放 OCR 资源。"""


class ReviewItem(BaseModel):
    """展示给本机用户的一次候选；不包含文件路径。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[0-9a-f]{64}$")
    page: int = Field(ge=1)
    line: int = Field(ge=1)
    column: int = Field(ge=1)
    kind: Literal["person_name", "org_name"]
    context: str = Field(max_length=_MAX_REVIEW_BYTES)
    requires_mask: bool
    protected: bool = False
    overlap_group: int | None = Field(default=None, ge=1)
    technical_group: int | None = Field(default=None, ge=1)
    decision: Literal["pending", "sensitive", "technical"] = "pending"


class ReviewManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1] = 1
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    inputs_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidates: list[ReviewItem] = Field(max_length=10000)


def source_digest(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def candidate_id(digest: str, start: int, end: int, kind: str) -> str:
    return hashlib.sha256(f"{digest}/{start}/{end}/{kind}".encode("ascii")).hexdigest()


def _config_digest(config: PIIConfig) -> str:
    values = config.model_dump(mode="json")
    values["reviewed_local_entities"] = sorted(config.reviewed_local_entities)
    payload = json.dumps(
        values, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@contextmanager
def _private_parent(path: Path) -> Iterator[int]:
    """持有用户自有 0700 目录描述符，避免跟随清单或目录符号链接。"""
    if not path.is_absolute() or not path.name or not hasattr(os, "O_NOFOLLOW"):
        raise LayoutReviewError("复核路径必须是安全的绝对路径")
    descriptor = -1
    try:
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise LayoutReviewError("复核目录必须归当前用户所有且权限为 0700")
        yield descriptor
    except OSError:
        raise LayoutReviewError("无法安全访问本机复核清单") from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _read_private(path: Path) -> ReviewManifest:
    payload = _read_private_bytes(path)
    try:
        return ReviewManifest.model_validate_json(payload)
    except ValidationError:
        raise LayoutReviewError("复核清单格式或权限无效") from None


def _read_private_bytes(path: Path) -> bytes:
    try:
        with _private_parent(path) as directory:
            descriptor = os.open(
                path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory,
            )
            with os.fdopen(descriptor, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o600
                        or info.st_size > _MAX_REVIEW_BYTES):
                    raise LayoutReviewError(
                        "复核文件必须为当前用户所有的 0600 普通文件",
                    )
                payload = stream.read(_MAX_REVIEW_BYTES + 1)
        if len(payload) > _MAX_REVIEW_BYTES:
            raise LayoutReviewError("复核文件超过大小上限")
        return payload
    except OSError:
        raise LayoutReviewError("复核清单格式或权限无效") from None


def _write_private(
    path: Path, manifest: ReviewManifest, parent_identity: tuple[int, int],
) -> None:
    payload = manifest.model_dump_json(indent=2).encode("utf-8")
    _write_private_bytes(path, payload, parent_identity)


def _write_private_bytes(
    path: Path, payload: bytes, parent_identity: tuple[int, int],
) -> None:
    if len(payload) > _MAX_REVIEW_BYTES:
        raise LayoutReviewError("复核清单超过大小上限")
    with _private_parent(path) as directory:
        info = os.fstat(directory)
        if (info.st_dev, info.st_ino) != parent_identity:
            raise LayoutReviewError("复核目录已变化")
        descriptor = os.open(
            path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600, dir_fd=directory,
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
        except BaseException:
            with suppress(OSError):
                os.close(descriptor)
            with suppress(OSError):
                os.unlink(path.name, dir_fd=directory)
            raise


def _context_line(context: str) -> str:
    """将控制字符显式显示，避免候选内容伪装清单结构。"""
    return "".join(
        " ⏎ " if char in "\r\n\u2028\u2029" else
        f"\\u{ord(char):04x}" if unicodedata.category(char) == "Cc" else char
        for char in context
    )


def _technical_group_label(item: ReviewItem) -> str:
    if item.context.count("⟦") != 1 or item.context.count("⟧") != 1:
        return "详见下方各项"
    match = re.search(r"⟦(.*?)⟧", item.context, re.DOTALL)
    if match is None or len(match.group(1)) > 120:
        return "详见下方各项"
    value = _context_line(match.group(1))
    longest = max((len(m.group()) for m in re.finditer(r"`+", value)), default=0)
    fence = "`" * max(1, longest + 1)
    return f"{fence} {value} {fence}"


def _markdown_lines(
    manifest: ReviewManifest,
) -> list[tuple[str, tuple[int, str] | None]]:
    required_groups = {
        item.overlap_group for item in manifest.candidates
        if item.requires_mask and item.overlap_group is not None
    }
    protected_groups = {
        item.overlap_group for item in manifest.candidates
        if item.protected and item.overlap_group is not None
    }
    lines: list[tuple[str, tuple[int, str] | None]] = [
        ("# 本机隐私逐处复核\n", None),
        ("\n", None),
        ("> 本文件含用户内容，请只在本机私有目录中查看。\n", None),
        ("> 每项只勾选一个选项：将 `[ ]` 改为 `[x]`，不要修改其他文字。\n", None),
        ("> 每组可选择全部保留或全部遮盖；单项选择优先。\n", None),
        ("> 同一重叠组必须选择一致；标记必须遮盖的项不能选择技术用语。\n", None),
        ("> 受保护结构中的敏感信息须先处理来源，本次不能生成正式稿。\n", None),
        ("\n", None),
        (f"<!-- source:{manifest.source_sha256} inputs:{manifest.inputs_sha256} "
         f"config:{manifest.config_sha256} -->\n", None),
        ("\n", None),
    ]
    groups: dict[int, list[ReviewItem]] = {}
    for item in manifest.candidates:
        if item.technical_group is not None:
            groups.setdefault(item.technical_group, []).append(item)
    required = [item for item in manifest.candidates
                if item.requires_mask or item.overlap_group in required_groups]
    if groups or required:
        lines.extend([
            ("## 相同内容快速选择\n", None),
            ("\n", None),
            ("> 请先核对下方同组各处上下文，再选择保留或遮盖。\n", None),
            ("\n", None),
        ])
        for group, items in groups.items():
            label = _technical_group_label(items[0])
            lines.append((
                f"- [ ] 技术组 {group}：全部保留为技术内容"
                f"（{len(items)} 处；{label}）\n",
                (group, "technical_group"),
            ))
            lines.append((
                f"- [ ] 敏感组 {group}：全部遮盖为敏感信息"
                f"（{len(items)} 处；{label}）\n",
                (group, "sensitive_group"),
            ))
        if required:
            lines.append((
                f"- [ ] 必须遮盖组：确认全部遮盖（{len(required)} 处）\n",
                (0, "required_group"),
            ))
        lines.append(("\n", None))
    for index, item in enumerate(manifest.candidates):
        label = "人名" if item.kind == "person_name" else "机构名"
        overlap = str(item.overlap_group) if item.overlap_group is not None else "无"
        rule = (
            "必须遮盖" if item.requires_mask else
            "必须遮盖（同组可靠字段）" if item.overlap_group in required_groups else
            "需要判断"
        )
        protected = (
            "是" if item.protected else
            "同组包含受保护结构" if item.overlap_group in protected_groups else "否"
        )
        context = _context_line(item.context)
        longest = max((len(m.group()) for m in re.finditer(r"`+", context)), default=0)
        fence = "`" * max(3, longest + 1)
        lines.extend([
            (f"### {index + 1}. 第 {item.page} 页 · {label}\n", None),
            (f"- 位置：第 {item.line} 行，第 {item.column} 列\n", None),
            (f"- 规则：{rule}\n", None),
            (f"- 重叠组：{overlap}\n", None),
            (f"- 技术组：{item.technical_group or '无'}\n", None),
            (f"- 受保护结构：{protected}\n", None),
            ("- 上下文：\n", None),
            (f"{fence}text\n", None),
            (f"{context}\n", None),
            (f"{fence}\n", None),
            ("- [ ] 敏感信息（遮盖）\n", (index, "sensitive")),
            ("- [ ] 技术用语（保留）\n", (index, "technical")),
            (f"<!-- candidate:{item.id} -->\n", None),
            ("\n", None),
        ])
    return lines


def _render_review_markdown(manifest: ReviewManifest) -> bytes:
    return "".join(line for line, _ in _markdown_lines(manifest)).encode("utf-8")


def _choose_review_group(selected: dict[int, str], choice: tuple[int, str]) -> None:
    if choice[0] in selected:
        raise LayoutReviewError("每组只能勾选一个决定")
    selected[choice[0]] = choice[1].removesuffix("_group")


def _parse_review_markdown(payload: bytes, expected: ReviewManifest) -> ReviewManifest:
    try:
        text = payload.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise LayoutReviewError("复核清单必须使用 UTF-8") from None
    actual = text.splitlines(keepends=True)
    template = _markdown_lines(expected)
    if len(actual) != len(template):
        raise LayoutReviewError("复核清单正文或候选已变化")
    selected: list[list[str]] = [[] for _ in expected.candidates]
    selected_groups: dict[int, str] = {}
    selected_required = False
    for line, (original, choice) in zip(actual, template, strict=True):
        if choice is None:
            if line != original:
                raise LayoutReviewError("复核清单正文或候选已变化")
            continue
        if line not in {original, original.replace("[ ]", "[x]", 1),
                        original.replace("[ ]", "[X]", 1)}:
            raise LayoutReviewError("复核选项格式无效")
        if line != original:
            if choice[1] == "required_group":
                selected_required = True
            elif choice[1] in {"technical_group", "sensitive_group"}:
                _choose_review_group(selected_groups, choice)
            else:
                selected[choice[0]].append(choice[1])
    candidates = _review_items_with_decisions(
        expected.candidates, selected, selected_groups, selected_required,
    )
    return expected.model_copy(update={"candidates": candidates})


def _review_items_with_decisions(
    items: Sequence[ReviewItem], selected: Sequence[list[str]],
    selected_groups: dict[int, str], selected_required: bool,
) -> list[ReviewItem]:
    candidates = []
    required_groups = {
        item.overlap_group for item in items
        if item.requires_mask and item.overlap_group is not None
    }
    for item, decisions in zip(items, selected, strict=True):
        if len(decisions) > 1:
            raise LayoutReviewError("每项只能勾选一个决定")
        group_decision = (selected_groups.get(item.technical_group, "pending")
                          if item.technical_group is not None else "pending")
        if selected_required and (
            item.requires_mask or item.overlap_group in required_groups
        ):
            group_decision = "sensitive"
        candidates.append(item.model_copy(update={
            "decision": decisions[0] if decisions else group_decision,
        }))
    return candidates


class LayoutReviewSession:
    """计划只写新清单；应用仅接受同一来源及完整的逐项决定。"""

    def __init__(
        self, mode: Literal["plan", "apply", "interactive"], path: Path, *,
        waiter: Callable[[threading.Event, int, bool], bool] | None = None,
    ) -> None:
        if mode not in {"plan", "apply", "interactive"}:
            raise LayoutReviewError("复核模式无效")
        if mode == "interactive" and waiter is None:
            raise LayoutReviewError("复核会话缺少确认入口")
        self.mode = mode
        self.path = path
        self._waiter = waiter
        self._cancelled = threading.Event()
        self.created = False
        self.applied = False
        self.count = 0
        self._parent_identity: tuple[int, int] | None = None
        self._saved = _read_private(path) if mode == "apply" else None
        if mode in {"plan", "interactive"}:
            with _private_parent(path) as directory:
                info = os.fstat(directory)
                self._parent_identity = (info.st_dev, info.st_ino)
                try:
                    os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise LayoutReviewError("复核清单已存在，不能覆盖")

    def cancel(self) -> None:
        """通知等待中的复核会话退出，供协程取消与资源回收使用。"""
        self._cancelled.set()

    def _interactive_decisions(self, expected: ReviewManifest) -> dict[str, str]:
        if self._waiter is None or self._parent_identity is None:
            raise LayoutReviewError("复核会话不可用")
        retry = False
        while not self._cancelled.is_set():
            if not self._waiter(self._cancelled, self.count, retry):
                raise LayoutReviewCancelledError("复核会话已取消")
            if self._cancelled.is_set():
                raise LayoutReviewCancelledError("复核会话已取消")
            try:
                with _private_parent(self.path) as directory:
                    info = os.fstat(directory)
                    if (info.st_dev, info.st_ino) != self._parent_identity:
                        raise LayoutReviewError("复核目录已变化")
                payload = _read_private_bytes(self.path)
                saved = _parse_review_markdown(payload, expected)
                if payload != _read_private_bytes(self.path):
                    raise LayoutReviewError("复核清单在处理期间发生变化")
                decisions = _validate_decisions(saved, expected)
                if self._cancelled.is_set():
                    raise LayoutReviewCancelledError("复核会话已取消")
                return decisions
            except (LayoutReviewProtectedError, LayoutReviewCancelledError):
                raise
            except LayoutReviewError:
                retry = True
        raise LayoutReviewCancelledError("复核会话已取消")

    def resolve(
        self, source: str, config: PIIConfig, inputs_sha256: str,
        candidates: Sequence[ReviewItem],
    ) -> dict[str, str] | None:
        _validate_technical_groups(candidates)
        expected = ReviewManifest(
            source_sha256=source_digest(source), inputs_sha256=inputs_sha256,
            config_sha256=_config_digest(config),
            candidates=list(candidates),
        )
        if self.mode in {"plan", "interactive"}:
            if self._parent_identity is None:
                raise LayoutReviewError("复核目录不可用")
            if self.mode == "interactive":
                _write_private_bytes(
                    self.path, _render_review_markdown(expected), self._parent_identity,
                )
            else:
                _write_private(self.path, expected, self._parent_identity)
            self.created = True
            self.count = len(candidates)
            if self.mode == "plan":
                return None
            decisions = self._interactive_decisions(expected)
            self.applied = True
            self.count = len(decisions)
            return decisions
        saved = self._saved
        if saved != _read_private(self.path):
            raise LayoutReviewError("复核清单在处理期间发生变化")
        decisions = _validate_decisions(saved, expected)
        self.applied = True
        self.count = len(decisions)
        return decisions


def _validate_decisions(
    saved: ReviewManifest | None, expected: ReviewManifest,
) -> dict[str, str]:
    if saved is None or saved.source_sha256 != expected.source_sha256:
        raise LayoutReviewError("复核来源已变化")
    if saved.inputs_sha256 != expected.inputs_sha256:
        raise LayoutReviewError("复核照片已变化")
    if saved.config_sha256 != expected.config_sha256:
        raise LayoutReviewError("复核配置已变化")
    if len(saved.candidates) != len(expected.candidates):
        raise LayoutReviewError("复核候选集合已变化")
    decisions: dict[str, str] = {}
    for item, fresh in zip(saved.candidates, expected.candidates, strict=True):
        if item.model_dump(exclude={"decision"}) != fresh.model_dump(
            exclude={"decision"},
        ):
            raise LayoutReviewError("复核候选已变化")
        if item.id in decisions or item.decision == "pending":
            raise LayoutReviewError("每个候选都需要唯一且明确的决定")
        if item.requires_mask and item.decision != "sensitive":
            raise LayoutReviewError("可靠字段不能作为技术用语放行")
        if item.protected and item.decision == "sensitive":
            raise LayoutReviewProtectedError("受保护结构中的敏感内容须先处理来源")
        decisions[item.id] = item.decision
    _validate_overlap_groups(saved.candidates)
    return decisions


def _validate_technical_groups(candidates: Sequence[ReviewItem]) -> None:
    required_groups = {
        item.overlap_group for item in candidates
        if item.requires_mask and item.overlap_group is not None
    }
    groups: dict[int, list[ReviewItem]] = {}
    for item in candidates:
        if item.technical_group is None:
            continue
        if item.requires_mask or item.overlap_group in required_groups:
            raise LayoutReviewError("可靠字段不能加入批量技术组")
        groups.setdefault(item.technical_group, []).append(item)
    if any(len({item.kind for item in items}) != 1 for items in groups.values()):
        raise LayoutReviewError("批量技术组无效")


def _validate_overlap_groups(candidates: Sequence[ReviewItem]) -> None:
    decisions: dict[int, str] = {}
    for item in candidates:
        if item.overlap_group is None:
            continue
        previous = decisions.setdefault(item.overlap_group, item.decision)
        if previous != item.decision:
            raise LayoutReviewError("重叠候选须使用相同决定")


_ACTIVE_REVIEW: ContextVar[LayoutReviewSession | None] = ContextVar(
    "layout_review", default=None,
)


def active_layout_review() -> LayoutReviewSession | None:
    return _ACTIVE_REVIEW.get()


@contextmanager
def layout_review_scope(session: LayoutReviewSession) -> Iterator[None]:
    token = _ACTIVE_REVIEW.set(session)
    try:
        yield
    finally:
        _ACTIVE_REVIEW.reset(token)
