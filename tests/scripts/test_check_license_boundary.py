# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""商业许可证边界门禁的纯逻辑测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _load_checker() -> ModuleType:
    module_path = (
        Path(__file__).resolve().parents[2]
        / "scripts"
        / "check_license_boundary.py"
    )
    spec = importlib.util.spec_from_file_location(
        "docrestore_test_check_license_boundary",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 check_license_boundary.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_name_status_handles_modify_add_delete_and_rename() -> None:
    checker = _load_checker()

    changes = checker.parse_name_status(
        b"M\0README.md\0A\0new.py\0D\0old.py\0"
        b"R100\0old.jpg\0new.jpg\0",
    )

    assert changes == [
        checker.Change(status="M", path="README.md"),
        checker.Change(status="A", path="new.py"),
        checker.Change(status="D", path="old.py"),
        checker.Change(status="R100", path="new.jpg", old_path="old.jpg"),
    ]


def test_license_class_distinguishes_private_and_public_derived_additions() -> None:
    checker = _load_checker()

    assert checker.license_class(
        checker.Change(status="A", path="scripts/check_license_boundary.py"),
    ) == "commercial"
    assert checker.license_class(
        checker.Change(
            status="A",
            path="backend/docrestore/output/doc_meta_sidecar.py",
        ),
    ) == "mixed"
    assert checker.license_class(
        checker.Change(status="M", path="README.en.md"),
    ) == "mixed"
    assert checker.license_class(
        checker.Change(status="D", path="scripts/obsolete.py"),
    ) == "deleted"


def test_license_class_routes_notices_and_binary_assets_explicitly() -> None:
    checker = _load_checker()

    assert checker.license_class(
        checker.Change(status="A", path="OPEN_SOURCE_PROVENANCE.md"),
    ) == "special"
    assert checker.license_class(
        checker.Change(
            status="A",
            path="test_images/book_photos/IMG_20260713_173237.jpg",
        ),
    ) == "provenance"
