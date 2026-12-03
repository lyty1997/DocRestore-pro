#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""校验 Apache-2.0 授权、公开基线来源与特殊素材记录。"""

from __future__ import annotations

import hashlib
import json
import re
import stat
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast


ROOT = Path(__file__).resolve().parent.parent
BASELINE = "19ca6b1444758d076d5c3e66b78f68d0066a4694"
LICENSE_MIGRATION_SHA = "20edfc7af9e205a06fa5c2db92f831aa0562fec1"

APACHE_MARKER = re.compile(
    r"(?m)^\s*(?:#|//|\*|<!--)?\s*SPDX-License-Identifier:\s*Apache-2\.0\s*$",
)
APACHE_LICENSE_SHA256 = "75fb541130ab8660b0cf4adbd05a0c0290f00f2b0bdf8dc8204f59e5350d9eb3"
MODIFICATION_NOTICE = "DocRestore Pro modified this file after 2026-07-03."

LicenseClass = Literal[
    "apache",
    "brand-binary",
    "deleted",
    "apache-derived",
    "provenance",
    "special",
]


@dataclass(frozen=True)
class Change:
    """一条相对公开基线的 Git 路径变化。"""

    status: str
    path: str
    old_path: str | None = None


# 低阈值 copy detection 命中的新增路径保守按公开代码派生处理。
DERIVED_ADDITIONS = {
    "backend/docrestore/output/doc_meta_sidecar.py",
    "backend/docrestore/resources/ppocr_vl_backend_lowmem.yaml",
    "backend/docrestore/storage/__init__.py",
    "backend/docrestore/supervisor/__init__.py",
    "scripts/check_commit_msg.sh",
    "scripts/check_diagrams.sh",
    "scripts/setup_frontend.sh",
    "tests/api/test_ws_next_progress.py",
    "tests/pipeline/render/test_pptx.py",
    "tests/pipeline/render/test_pptx_slides.py",
    "tests/pipeline/test_breaker_subscribe_key_27.py",
    "tests/pipeline/test_doc_meta_write.py",
    "tests/pipeline/test_output_path_guard_27.py",
    "tests/pipeline/test_pptx_ingest.py",
    "tests/storage/__init__.py",
    "tests/storage/conftest.py",
    "tests/supervisor/__init__.py",
    "tests/supervisor/conftest.py",
    "tests/support/pptx_fixtures.py",
    "tests/test_ocr_skip_guard.py",
}

# 不能安全嵌 SPDX 注释的品牌二进制资产：只允许精确路径 + 当前 payload，
# 禁止按扩展名整体放行。替换资产必须同步更新 provenance 与 SHA-256。
BRAND_BINARY_ASSETS = {
    "frontend/public/logo_dark.png": (
        "763dc8586d50ba294a4a5c3bdf74b28e2522d5b4e473b71916ceb4f0c8e4eee9"
    ),
    "frontend/public/logo_light.png": (
        "78515eb493f2884e0ef5b5d4eb51510083fa3313848455b6b6d136b4ba8d35c7"
    ),
}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

SPECIAL_PATHS = {
    "COPYRIGHT.md",
    "LICENSE",
    "LICENSES/Apache-2.0.txt",
    "LICENSES/LicenseRef-DocRestore-Commercial.txt",
    "OPEN_SOURCE_PROVENANCE.md",
    "THIRD_PARTY_NOTICES.md",
    "TRADEMARKS.md",
    "frontend/package-lock.json",
    "frontend/package.json",
    "mobile/modules/docrestore-platform/expo-module.config.json",
    "mobile/package-lock.json",
    "mobile/package.json",
    "legal/drafts/EULA.template.txt",
}

PROVENANCE_PATHS = {
    "test_images/book_photos/IMG_20260713_173237.jpg",
    "test_images/book_photos/IMG_20260713_173240.jpg",
    "test_images/book_photos/IMG_20260713_173247.jpg",
    "test_images/book_photos/IMG_20260713_173250.jpg",
    "test_images/book_photos/IMG_20260713_173258.jpg",
    "test_images/book_photos/IMG_20260713_173303.jpg",
    "test_images/book_photos/IMG_20260713_173312.jpg",
    "test_images/book_photos/IMG_20260713_173315.jpg",
    "test_images/book_photos/IMG_20260713_173323.jpg",
    "test_images/book_photos/IMG_20260713_173327.jpg",
    "test_images/screen_photos/1.jpg",
    "test_images/screen_photos/2.jpg",
    "test_images/screen_photos/3.jpg",
    "test_images/screen_photos/4.jpg",
    "test_images/screen_photos/5.jpg",
    "test_images/screen_photos/6.jpg",
    "test_images/screen_photos/7.jpg",
    "test_images/screen_photos/8.jpg",
    "test_images/screen_photos/9.jpg",
    "test_images/screen_photos/10.jpg",
    "test_images/screen_photos/11.jpg",
    "tests/ocr/fixtures/issue_40_content_acceptance.json",
    "tests/ocr/fixtures/issue_41_geometry_acceptance.json",
}


def _run_git(*args: str) -> bytes:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    return result.stdout


def parse_name_status(raw: bytes) -> list[Change]:
    """解析 ``git diff --name-status -z`` 的 NUL 分隔输出。"""

    fields = raw.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()

    changes: list[Change] = []
    index = 0
    while index < len(fields):
        status = fields[index].decode("ascii")
        index += 1
        if status.startswith(("R", "C")):
            if index + 1 >= len(fields):
                raise ValueError(f"Git rename/copy record is truncated: {status}")
            old_path = fields[index].decode("utf-8", errors="strict")
            path = fields[index + 1].decode("utf-8", errors="strict")
            index += 2
            changes.append(Change(status=status, path=path, old_path=old_path))
            continue
        if index >= len(fields):
            raise ValueError(f"Git path record is truncated: {status}")
        path = fields[index].decode("utf-8", errors="strict")
        index += 1
        changes.append(Change(status=status, path=path))
    return changes


def license_class(change: Change) -> LicenseClass:
    """返回当前路径必须使用的许可标记类别。"""

    if change.path in BRAND_BINARY_ASSETS:
        return "brand-binary"
    if change.path in SPECIAL_PATHS:
        return "special"
    if change.path in PROVENANCE_PATHS:
        return "provenance"
    if change.status == "D":
        return "deleted"
    if change.status == "A":
        if change.path in DERIVED_ADDITIONS:
            return "apache-derived"
        return "apache"
    if change.status.startswith(("M", "R", "C")):
        return "apache-derived"
    raise ValueError(
        f"{change.path}: unsupported change status {change.status}; "
        "classify deletions and other changes explicitly",
    )


def _load_json_object(path: Path) -> dict[str, object]:
    parsed = cast(object, json.loads(path.read_text(encoding="utf-8")))
    if not isinstance(parsed, dict):
        raise ValueError(f"{path.relative_to(ROOT)}: JSON root must be an object")
    return cast(dict[str, object], parsed)


def check_brand_binary_assets(
    root: Path,
    assets: Mapping[str, str],
) -> list[str]:
    """校验品牌资产的精确路径、文件类型、格式签名与内容哈希。"""

    errors: list[str] = []
    for relative_path, expected_sha256 in sorted(assets.items()):
        relative = Path(relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            errors.append(
                f"{relative_path}: invalid brand asset path",
            )
            continue

        path = root / relative
        if path.is_symlink():
            errors.append(
                f"{relative_path}: brand asset must not be a symlink",
            )
            continue
        try:
            file_stat = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            errors.append(
                f"{relative_path}: required brand asset is missing",
            )
            continue
        except OSError as exc:
            errors.append(
                f"{relative_path}: cannot stat brand asset: {exc}",
            )
            continue
        if not stat.S_ISREG(file_stat.st_mode):
            errors.append(
                f"{relative_path}: brand asset is not a regular file",
            )
            continue

        try:
            payload = path.read_bytes()
        except OSError as exc:
            errors.append(
                f"{relative_path}: cannot read brand asset: {exc}",
            )
            continue
        if not payload.startswith(PNG_SIGNATURE):
            errors.append(
                f"{relative_path}: brand asset is not a PNG",
            )
        actual_sha256 = hashlib.sha256(payload).hexdigest()
        if actual_sha256 != expected_sha256:
            errors.append(
                f"{relative_path}: brand asset SHA-256 mismatch "
                f"(expected {expected_sha256}, actual {actual_sha256})",
            )

    return errors


def check_repository_contract() -> list[str]:
    """校验根许可、保留的 Apache 正文和产品级许可声明。"""

    errors: list[str] = []
    errors.extend(check_brand_binary_assets(ROOT, BRAND_BINARY_ASSETS))

    root_license = (ROOT / "LICENSE").read_bytes()
    preserved_license = (ROOT / "LICENSES/Apache-2.0.txt").read_bytes()
    if root_license != preserved_license:
        errors.append(
            "LICENSE and LICENSES/Apache-2.0.txt differ",
        )
    if hashlib.sha256(root_license).hexdigest() != APACHE_LICENSE_SHA256:
        errors.append(
            "LICENSE does not match the original DocRestore license",
        )

    old_license = ROOT / "LICENSES/LicenseRef-DocRestore-Commercial.txt"
    if old_license.exists() and not old_license.read_text(
        encoding="utf-8",
    ).startswith("HISTORICAL NOTICE — SUPERSEDED"):
        errors.append("old commercial license must be marked historical")

    eula_path = ROOT / "legal/drafts/EULA.template.txt"
    if eula_path.exists():
        eula_template = eula_path.read_text(encoding="utf-8")
        if not eula_template.startswith(
            "DRAFT TEMPLATE — NOT AN AGREEMENT — DO NOT DISTRIBUTE WITH THE PRODUCT",
        ):
            errors.append("EULA template is missing its non-distribution warning")
        if "HISTORICAL DRAFT" not in eula_template:
            errors.append("old commercial EULA must be marked historical")

    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    if not notices.strip():
        errors.append("THIRD_PARTY_NOTICES.md must not be empty")

    provenance = (
        ROOT / "OPEN_SOURCE_PROVENANCE.md"
    ).read_text(encoding="utf-8")
    migration_anchor = f"LICENSE_MIGRATION_SHA = {LICENSE_MIGRATION_SHA}"
    if migration_anchor not in provenance:
        errors.append(
            "OPEN_SOURCE_PROVENANCE.md is missing frozen migration anchor: "
            f"{migration_anchor}",
        )
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if 'license = "Apache-2.0"' not in pyproject:
        errors.append("pyproject.toml must declare the Apache-2.0 license")
    for legal_file in (
        "LICENSE",
        "LICENSES/Apache-2.0.txt",
        "COPYRIGHT.md",
        "OPEN_SOURCE_PROVENANCE.md",
        "THIRD_PARTY_NOTICES.md",
        "TRADEMARKS.md",
    ):
        if f'"{legal_file}"' not in pyproject:
            errors.append(
                f"pyproject.toml license-files is missing {legal_file}",
            )
    if "EULA.template.txt" in pyproject:
        errors.append("pyproject.toml must not package the draft EULA template")
    if '"LICENSES/LicenseRef-DocRestore-Commercial.txt"' in pyproject:
        errors.append("pyproject.toml must not package the historical license")

    for package_root in ("frontend", "mobile"):
        package_json = _load_json_object(ROOT / package_root / "package.json")
        if package_json.get("license") != "Apache-2.0":
            errors.append(
                f"{package_root}/package.json license must be Apache-2.0",
            )

        lock_path = f"{package_root}/package-lock.json"
        package_lock = _load_json_object(ROOT / lock_path)
        if package_lock.get("license") != "Apache-2.0":
            errors.append(f"{lock_path} root license must be Apache-2.0")
        packages = package_lock.get("packages")
        if not isinstance(packages, dict):
            errors.append(f"{lock_path} packages must be an object")
        else:
            root_package = cast(dict[object, object], packages).get("")
            if not isinstance(root_package, dict):
                errors.append(f"{lock_path} is missing packages['']")
            elif (
                cast(dict[object, object], root_package).get("license")
                != "Apache-2.0"
            ):
                errors.append(
                    f"{lock_path} packages[''].license must be Apache-2.0",
                )

    sidebar = (
        ROOT / "frontend/src/components/Sidebar.tsx"
    ).read_text(encoding="utf-8")
    for key in ("sidebar.copyright", "sidebar.licenseSummary"):
        if key not in sidebar:
            errors.append(f"Sidebar is missing the {key} product notice")
    for language in ("zh-CN", "zh-TW", "en"):
        translations = (ROOT / f"frontend/src/i18n/{language}.ts").read_text(
            encoding="utf-8",
        )
        if '"sidebar.licenseSummary": "Apache License 2.0"' not in translations:
            errors.append(f"{language}: Sidebar must display Apache License 2.0")

    return errors


def check_changed_paths(changes: list[Change]) -> list[str]:
    """逐路径校验 Apache 声明、上游修改说明和素材来源。"""

    errors: list[str] = []
    provenance = (
        ROOT / "OPEN_SOURCE_PROVENANCE.md"
    ).read_text(encoding="utf-8")

    for change in changes:
        try:
            expected = license_class(change)
        except ValueError as error:
            errors.append(str(error))
            continue

        if expected == "brand-binary":
            if change.status == "D":
                errors.append(
                    f"{change.path}: required brand asset may not be deleted",
                )
            expected_sha256 = BRAND_BINARY_ASSETS[change.path]
            if (
                change.path not in provenance
                or expected_sha256 not in provenance
            ):
                errors.append(
                    f"{change.path}: missing exact path/SHA-256 "
                    "OPEN_SOURCE_PROVENANCE.md record",
                )
            continue
        if expected in {"deleted", "special"}:
            continue
        if expected == "provenance":
            if change.path not in provenance:
                errors.append(
                    f"{change.path}: missing explicit OPEN_SOURCE_PROVENANCE.md record",
                )
            continue

        path = ROOT / change.path
        try:
            head = path.read_text(encoding="utf-8")[:4096]
        except UnicodeDecodeError:
            errors.append(
                f"{change.path}: text license class {expected} is not UTF-8",
            )
            continue

        if not APACHE_MARKER.search(head):
            errors.append(
                f"{change.path}: first-party change must use Apache-2.0",
            )
        if expected == "apache-derived" and MODIFICATION_NOTICE not in head:
            errors.append(
                f"{change.path}: missing public-baseline modification notice",
            )

    return errors


def main() -> int:
    try:
        raw_changes = _run_git(
            "diff",
            "--name-status",
            "-z",
            "--find-renames=50%",
            BASELINE,
            "--",
        )
        changes = parse_name_status(raw_changes)
        existing = {change.path for change in changes}
        untracked = _run_git("ls-files", "--others", "--exclude-standard", "-z")
        changes.extend(
            Change(status="A", path=name)
            for raw in untracked.split(b"\0") if raw
            if (name := raw.decode("utf-8", errors="strict")) not in existing
        )
        errors = [
            *check_repository_contract(),
            *check_changed_paths(changes),
        ]
    except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError) as exc:
        print(f"check_license_boundary: 无法完成检查：{exc}", file=sys.stderr)
        return 2

    if errors:
        print("check_license_boundary: 许可证边界检查失败：", file=sys.stderr)
        for message in sorted(errors):
            print(f"  - {message}", file=sys.stderr)
        return 1

    print(
        "check_license_boundary: 通过 "
        f"（公开基线 {BASELINE[:7]}，检查 {len(changes)} 条路径变化）",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
