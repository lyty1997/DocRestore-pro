# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""从已交付的任务子项冻结候选。持有任务输出前缀时逐文件核验。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field, JsonValue, ValidationError

from docrestore.models import PipelineResult
from docrestore.output.code_renderer import CODE_MODE_MARKER_FILENAME
from docrestore.output.doc_meta_sidecar import DOC_META_FILENAME
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME, IMAGE_MANIFESTS
from docrestore.pipeline.quality_report import document_delivery_ready
from docrestore.pipeline.task_manager import (
    OutputDirectoryBusyError, OutputOwnershipUnavailable, Task, TaskManager, TaskStatus,
)
from docrestore.source_links import (
    STAGE_RECORD, SelectedInputs, link_identity, managed_directory,
)
from docrestore.storage.base import StorageArea, StorageKeyInvalidError

from .candidate import Asset, Attempt, Candidate, Decision, Format, Policy, Unit, decide
from .contracts import Contract, LibraryError, Principal, canonical, digest
from .files import read_file, regular
from .objects import MAX_OBJECT, Ref, Role
from .store import Store


class TaskInput(Contract):
    kind: Literal["task_result"]
    task_id: str = Field(min_length=1, max_length=128)
    result_index: int = Field(ge=0)
    processing_policy: Policy = Policy()


class QualityIssue(BaseModel):
    code: str
    stage: str = ""
    severity: str = ""
    segment_index: int = 0
    page: str = ""
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class Report(BaseModel):
    issues: list[QualityIssue]


class Notice(BaseModel):
    code: str
    params: dict[str, str | int] = Field(default_factory=dict)


class Gap(BaseModel):
    after_image: str
    filled: bool


class Sidecar(BaseModel):
    version: Literal[1]
    warnings: list[Notice] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    redaction_summary: list[JsonValue] = Field(default_factory=list)


class WatchedFiles:
    """只登记本项允许读取的相对文件，不遍历任务树、调试目录或缓存。"""

    def __init__(self, registered_root: Path, output_root: Path) -> None:
        self._roots = [(registered_root, output_root)]
        self._observed: dict[Path, tuple[int, int, int, str] | None] = {}
        self._selections: dict[Path, SelectedInputs] = {}
        self._links: dict[Path, str] = {}

    def watch_input(self, registered: Path) -> Path | None:
        """只解析任务登记的输入根。与输出一样，后续核对实际文件和根路径的指向。"""
        try:
            root = registered.resolve(strict=True)
            if not root.is_dir():
                return None
        except (OSError, RuntimeError, ValueError):
            return None
        self._roots.append((registered, root))
        return root

    def _observe(self, path: Path) -> bytes | None:
        if path.resolve() != path or path.is_symlink():
            raise LibraryError("RESULT_NOT_DELIVERED")
        data = None
        stamp = None
        if path.exists():
            info = regular(path)
            # 超限的原件也登记身份和变更时间，复核时不把整个大文件读入内存。
            if info.st_size <= MAX_OBJECT:
                data = read_file(path, MAX_OBJECT)
            stamp = (
                info.st_dev, info.st_ino, info.st_ctime_ns,
                digest(data) if data is not None else "oversize",
            )
        if self._observed.setdefault(path, stamp) != stamp:
            raise LibraryError("SNAPSHOT_CHANGED")
        return data

    def read(self, path: Path) -> bytes | None:
        data = self._observe(path)
        if data is None and self._observed[path] is not None:
            raise LibraryError("LIBRARY_FILE_TOO_LARGE", 413)
        return data

    def optional(self, path: Path) -> bytes | None:
        """不可验证的可选原件或证明按缺件处理，读取期间的变动仍拒绝整次快照。"""
        try:
            return self.read(path)
        except (OSError, RuntimeError, ValueError):
            return None
        except LibraryError as exc:
            if exc.code in {"RESULT_NOT_DELIVERED", "LIBRARY_STORAGE_INVALID"}:
                return None
            raise

    def original(self, path: Path, root: Path) -> bytes | None:
        """只有已登记的单层输入链接能指向根外，交付物仍由 read 严格检查。"""
        try:
            if path.parent != root or not managed_directory(root):
                return self.optional(path)
            if root not in self._selections:
                raw = self.optional(root / STAGE_RECORD)
                if not raw:
                    return None
                self._selections[root] = SelectedInputs.model_validate_json(
                    raw, strict=True,
                )
            expected = self._selections[root].entries.get(path.name)
            if expected is None:
                return None
            target, actual = link_identity(path)
            if actual != expected:
                return None
            self._links[path] = actual
            return self.optional(target)
        except (OSError, ValueError, RuntimeError):
            return None

    def verify(self) -> str:
        # 文件都从规范目录读取。登记根改指时旧文件可以完全没变，须独立复核。
        try:
            if any(path.resolve(strict=True) != root for path, root in self._roots):
                raise LibraryError("SNAPSHOT_CHANGED")
        except (OSError, RuntimeError, ValueError):
            raise LibraryError("SNAPSHOT_CHANGED") from None
        for path in self._observed:
            self._observe(path)
        for link, expected in self._links.items():
            try:
                if (not managed_directory(link.parent)
                        or link_identity(link)[1] != expected):
                    raise LibraryError("SNAPSHOT_CHANGED")
            except (OSError, ValueError, RuntimeError):
                raise LibraryError("SNAPSHOT_CHANGED") from None
        return digest(canonical([
            (digest(str(path).encode()), stamp[3] if stamp else None)
            for path, stamp in self._observed.items()
        ]))


@dataclass
class Material:
    name: str
    media_type: str
    role: Role
    # 仅内联生成的小型对照材料。受监视文件在发布时逐件复读，路径不进入清单。
    data: bytes | Path
    comparison_kind: Literal["native", "reviewed", "ocr"] | None = None


@dataclass
class ReadingUnit:
    name: str
    body: bytes
    evidence: dict[str, JsonValue] = field(default_factory=dict)
    assets: list[Material] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


@dataclass
class Delivery:
    directory: Path
    registered_input: Path | None
    result: PipelineResult
    request: TaskInput
    private: bool
    format: Format
    files: WatchedFiles
    units: list[ReadingUnit] = field(default_factory=list)
    quality: dict[str, JsonValue] = field(default_factory=dict)
    codes: set[str] = field(default_factory=set)
    texts: list[str] = field(default_factory=list)
    seal: str = ""

    @cached_property
    def source_root(self) -> Path | None:
        """仅在交付允许核验原件时访问输入目录，保留同一个实际落点。"""
        if self.registered_input is None:
            return None
        return self.files.watch_input(self.registered_input)

    def decision(self) -> Decision:
        return decide(
            delivered=True, origin="delivered", policy=self.request.processing_policy,
            texts=self.texts, warning_codes=tuple(self.codes),
            incomplete=self.result.entity_check_incomplete, private_task=self.private,
        )

    def ready(self) -> None:
        if not document_delivery_ready(
            self.directory, private=self.private, registered=True,
        ):
            raise LibraryError("RESULT_NOT_DELIVERED")

    def inspect_quality(self) -> list[Notice]:
        raw = self.files.read(self.directory / ".quality_report.json")
        report = (
            Report.model_validate_json(raw, strict=True) if raw is not None else None
        )
        issues = report.issues if report else []
        if self.format != "code" and any(i.code.startswith("code.") for i in issues):
            raise LibraryError("RESULT_NOT_DELIVERED")
        if any(issue.code == "privacy.entity_check_incomplete" for issue in issues):
            self.codes.add("pii_entity_check_incomplete")
        meta_raw = self.files.read(self.directory / DOC_META_FILENAME)
        meta = (
            Sidecar.model_validate_json(meta_raw, strict=True)
            if meta_raw is not None else None
        )
        warnings = [Notice.model_validate(w.to_dict()) for w in self.result.warnings]
        for warning in (meta.warnings if meta else []):
            if warning not in warnings:
                warnings.append(warning)
        self.codes.update(w.code for w in warnings)
        self.quality = {
            "warnings": [w.model_dump() for w in warnings],
            "gaps": [gap.model_dump() for gap in meta.gaps] if meta else None,
            "issues": [_quality_entry(item) for item in issues] if report else None,
            "redaction_hash": (
                digest(canonical(meta.redaction_summary)) if meta else None
            ),
            "redaction_scope": "unverified",
            "meta_present": meta is not None,
        }
        return warnings

    def inspect(self, task: Task) -> None:
        self.ready()
        warnings = self.inspect_quality()
        for name in IMAGE_MANIFESTS:
            self.files.read(self.directory / name)
        body = self.files.read(self.directory / "document.md")
        anchored = self.files.read(self.directory / ANCHORED_DOCUMENT_FILENAME)
        self.texts = [self.result.markdown]
        for data in (body, anchored):
            if data:
                self.texts.append(data.decode("utf-8"))
        markers = [
            self.files.read(self.directory / name)
            for name in (
                "files-index.json", ".code_layout.json", CODE_MODE_MARKER_FILENAME,
            )
        ]
        if self.format == "code":
            from .code import inspect_code
            inspect_code(self, body, markers[0], markers[1], warnings)
        else:
            if ("code_files_summary" in self.codes
                    or any(m is not None for m in markers)):
                raise LibraryError("RESULT_NOT_DELIVERED")
            from .document import inspect_document
            inspect_document(self, body, anchored)
        self.ready()
        self.seal = digest(canonical([
            self.files.verify(), self.quality, self.result.doc_dir,
            self.decision().model_dump(), self.format, self.result.doc_title,
            task.status.value,
        ]))

    def save(self, store: Store, attempt: Attempt) -> Candidate:
        owned: list[Ref] = []

        def put(role: Role, data: bytes | Path) -> Ref:
            if isinstance(data, Path):
                payload = (
                    self.files.original(data, self.source_root)
                    if role == "original" and self.source_root
                    else self.files.read(data)
                )
                if payload is None:
                    raise LibraryError("SNAPSHOT_CHANGED")
                data = payload
            ref = store.objects.put(attempt.holder, role, data)
            owned.append(ref)
            return ref

        try:
            units = [
                Unit(
                    name=unit.name, body=put("body", unit.body),
                    assets=[Asset(name=asset.name, media_type=asset.media_type,
                                  comparison_kind=asset.comparison_kind,
                                  ref=put(asset.role, asset.data))
                            for asset in unit.assets],
                    evidence=unit.evidence, missing=unit.missing,
                ) for unit in self.units
            ]
            self.files.verify()
            return Candidate(
                attempt=attempt, name=self.result.doc_title.strip() or units[0].name,
                format=self.format, units=units, decision=self.decision(),
                quality=self.quality, provenance={
                    "kind": "task_result", "task_id": self.request.task_id,
                    "result_index": self.request.result_index,
                    "doc_dir": self.result.doc_dir, "seal": self.seal,
                },
            )
        except Exception:
            if owned:
                store.objects.release(attempt.holder, owned)
            raise


def _quality_entry(issue: QualityIssue) -> dict[str, JsonValue]:
    """只传档内结构化参数与位置。摘录、时间戳和路径不进入快照。"""
    return {
        "code": issue.code, "stage": issue.stage, "severity": issue.severity,
        "page": Path(issue.page).name, "segment_index": issue.segment_index,
        "params": {k: v for k, v in issue.metadata.items()
                   if isinstance(v, (int, float, bool))},
        "details_hash": digest(canonical(issue.metadata)),
    }


def _select(manager: TaskManager, task: Task, request: TaskInput) -> Delivery:
    if task.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED):
        raise LibraryError("RESULT_NOT_DELIVERED")
    if request.result_index >= len(task.results):
        raise LibraryError("RESULT_NOT_DELIVERED")
    result = task.results[request.result_index]
    rel = PurePosixPath(result.doc_dir)
    if (
        result.error or rel.is_absolute() or ".." in rel.parts or "\\" in result.doc_dir
        or (result.doc_dir and (not rel.parts or rel.as_posix() != result.doc_dir))
        or any(part.startswith(".") for part in rel.parts)
        or sum(item.doc_dir == result.doc_dir for item in task.results) != 1
    ):
        raise LibraryError("RESULT_NOT_DELIVERED")
    # 只还原任务登记根。根以下仍须逐段与工作区实际交付路径一致。
    registered = Path(task.output_dir)
    prefix = manager.storage.key_for_path(StorageArea.OUTPUTS, registered)
    root = manager.storage.path_for_key(prefix)
    directory = root / rel
    if (
        directory.resolve() != directory or not directory.is_dir()
        or result.output_path != directory / "document.md"
    ):
        raise LibraryError("RESULT_NOT_DELIVERED")
    code = result.doc_dir in task.code_directories()
    ppt = task.ppt is not None and task.ppt.enable
    private = task.pii is None or task.pii.enable
    return Delivery(
        directory, Path(task.image_dir) if task.image_dir else None,
        result, request, private, "code" if code else "ppt" if ppt else "document",
        WatchedFiles(registered, root),
    )


@asynccontextmanager
async def current_delivery(
    store: Store, manager: TaskManager, request: TaskInput,
) -> AsyncIterator[Delivery]:
    task = manager.get_task(request.task_id)
    if task is None:
        raise LibraryError("RESULT_NOT_DELIVERED")
    try:
        async with store.delivery_queue(request.task_id):
            try:
                delivery = await store.run(_select, manager, task, request)
            except (StorageKeyInvalidError, OSError, ValueError, ValidationError):
                raise LibraryError("RESULT_NOT_DELIVERED") from None
            async with manager.hold_delivery(task, delivery.directory):
                try:
                    await store.run(delivery.inspect, task)
                except (StorageKeyInvalidError, OSError, ValueError, ValidationError):
                    raise LibraryError("RESULT_NOT_DELIVERED") from None
                yield delivery
    except OutputOwnershipUnavailable:
        raise LibraryError("OUTPUT_OWNERSHIP_UNAVAILABLE", 503) from None
    except OutputDirectoryBusyError:
        raise LibraryError("SNAPSHOT_CHANGED") from None


async def prepare_task(
    store: Store, principal: Principal, manager: TaskManager,
    request: TaskInput, attempt: Attempt,
) -> Candidate:
    principal.require(store.id, write=True)
    async with current_delivery(store, manager, request) as delivery:
        return await store.run(delivery.save, store, attempt)
