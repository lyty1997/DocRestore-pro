# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""为 Wiki 的录入、限域和反证验收生成合成输入，不预填资料库。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from docrestore.output.doc_meta_sidecar import DocMeta, WarningEntry, write_doc_meta
from docrestore.output.renderer import ANCHORED_DOCUMENT_FILENAME


@dataclass(frozen=True)
class WikiSamples:
    """A 为已有成稿，B 为手册，C 只属于标签范围外的库。"""

    result: Path
    manual: Path
    distractor: Path
    pages: tuple[str, str]
    query: str
    warning: WarningEntry


def _table(value: str, note: str | None = None) -> str:
    if note is not None:
        return (
            "| 站点 | 开始时间 | 备注 |\n"
            "| --- | --- | --- |\n"
            f"| 东滩 | {value} | {note} |\n"
        )
    return f"| 站点 | 开始时间 |\n| --- | --- |\n| 东滩 | {value} |\n"


def make_wiki_samples(root: Path) -> WikiSamples:
    """在新的临时目录下生成缺原件的两页成稿和两份独立 Markdown。"""
    out = root / "result"
    out.mkdir(parents=True)
    (out / "images").mkdir()
    query = "快门"
    repeated = "请核对现场记录。"
    pages = ("first.jpg", "second.jpg")
    first = f"# 拍摄记录\n\n{query}速度 1/175 秒。\n\n{repeated}\n\n"
    second = f"## 补记\n\n{repeated}\n"
    result = out / "document.md"
    result.write_bytes((first + second).encode())
    anchored = f"<!-- page: {pages[0]} -->\n{first}<!-- page: {pages[1]} -->\n{second}"
    (out / ANCHORED_DOCUMENT_FILENAME).write_bytes(anchored.encode())
    warning = WarningEntry(code="SEGMENT_TRUNCATED", params={"n": 1})
    write_doc_meta(out, DocMeta(warnings=[warning]))

    manual = root / "manual.md"
    body = f"# 操作手册\n\n{query}优先时选择曝光时间。\n\n" + _table("06:20")
    manual.write_bytes(body.encode())
    distractor = root / "other.md"
    distractor.write_bytes(f"{query}\n".encode())
    return WikiSamples(result, manual, distractor, pages, query, warning)


def make_original_variant(root: Path) -> tuple[WikiSamples, Path]:
    """为另一份成稿提供独立的首张原图，只验证保留与取消，不推断文字或行框。"""
    sample = make_wiki_samples(root)
    photo = root / "originals" / sample.pages[0]
    photo.parent.mkdir()
    with Image.new("RGB", (96, 64), color=(45, 102, 160)) as image:
        image.save(photo)
    return sample, photo


def make_scope_distractors(root: Path, query: str, count: int = 30) -> tuple[Path, ...]:
    """用不同的短正文占满通道限额，供全库与先限域的对照使用。"""
    root.mkdir(parents=True)
    paths = []
    for ordinal in range(count):
        path = root / f"{ordinal:04d}.md"
        path.write_bytes(f"{query} {ordinal:04d}\n".encode())
        paths.append(path)
    return tuple(paths)


def make_group_budget_table(root: Path, *, conflict: bool) -> Path:
    """六个主体加一条异值，或七个不同主体。每行都能复核表头、行键和单位。"""
    root.mkdir(parents=True)
    path = root / "measurements.md"
    rows = ["| 站点 | 水深 (cm) |", "| --- | --- |"]
    for ordinal in range(1, 8):
        subject = 1 if conflict and ordinal == 7 else ordinal
        rows.append(f"| 观测点 {subject} | {10 + ordinal} |")
    path.write_bytes(("\n".join(rows) + "\n").encode())
    return path


def make_correction_batch(
    root: Path, count: int, *, note_in_row: bool = False,
) -> tuple[Path, ...]:
    """唯一勘误附长注。按行分块时把长注放入同一行，避免表外说明被拆走。"""
    if count < 2:
        raise ValueError("反证至少需要两份记录")
    root.mkdir(parents=True)
    paths = []
    for ordinal in range(1, count + 1):
        path = root / f"{ordinal:04d}.md"
        correction = ordinal == count
        note = "补记：潮汐 天气 器材 值班 日志 已复核。" if correction else ""
        text = _table("08:20" if correction else "06:20", note if note_in_row else None)
        if note and not note_in_row:
            text += f"\n{note}\n"
        path.write_bytes(text.encode())
        paths.append(path)
    return tuple(paths)
