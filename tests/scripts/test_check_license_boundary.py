# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""商业许可证边界门禁的纯逻辑测试。"""

from __future__ import annotations

import hashlib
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

    expected_logo_paths = {
        "frontend/public/logo_dark.png",
        "frontend/public/logo_light.png",
    }
    assert set(checker.COMMERCIAL_BINARY_ASSETS) == expected_logo_paths
    for path in expected_logo_paths:
        assert checker.license_class(
            checker.Change(status="M", path=path),
        ) == "commercial-binary"

    assert checker.license_class(
        checker.Change(status="A", path="OPEN_SOURCE_PROVENANCE.md"),
    ) == "special"
    assert checker.license_class(
        checker.Change(status="A", path="mobile/package.json"),
    ) == "special"
    assert checker.license_class(
        checker.Change(
            status="A",
            path=(
                "mobile/modules/docrestore-platform/"
                "expo-module.config.json"
            ),
        ),
    ) == "special"
    assert checker.license_class(
        checker.Change(
            status="A",
            path="test_images/book_photos/IMG_20260713_173237.jpg",
        ),
    ) == "provenance"
    assert checker.license_class(
        checker.Change(status="M", path="frontend/public/logo-dark.png"),
    ) == "mixed"
    assert checker.license_class(
        checker.Change(status="M", path="frontend/public/other.png"),
    ) == "mixed"
    assert checker.license_class(
        checker.Change(status="A", path="frontend/public/other.png"),
    ) == "commercial"


def test_commercial_binary_assets_accept_exact_regular_png(
    tmp_path: Path,
) -> None:
    checker = _load_checker()
    payload = checker.PNG_SIGNATURE + b"payload"
    relative = "frontend/public/logo.png"
    asset = tmp_path / relative
    asset.parent.mkdir(parents=True)
    asset.write_bytes(payload)

    errors = checker.check_commercial_binary_assets(
        tmp_path,
        {relative: hashlib.sha256(payload).hexdigest()},
    )

    assert errors == []


def test_commercial_binary_assets_reject_missing_or_renamed_path(
    tmp_path: Path,
) -> None:
    checker = _load_checker()
    payload = checker.PNG_SIGNATURE + b"payload"
    expected = "frontend/public/logo.png"
    renamed = tmp_path / "frontend/public/logo-renamed.png"
    renamed.parent.mkdir(parents=True)
    renamed.write_bytes(payload)

    errors = checker.check_commercial_binary_assets(
        tmp_path,
        {expected: hashlib.sha256(payload).hexdigest()},
    )

    assert errors == [
        f"{expected}: required commercial binary asset is missing",
    ]


def test_commercial_binary_assets_reject_symlink(
    tmp_path: Path,
) -> None:
    checker = _load_checker()
    payload = checker.PNG_SIGNATURE + b"payload"
    target = tmp_path / "target.png"
    target.write_bytes(payload)
    relative = "frontend/public/logo.png"
    asset = tmp_path / relative
    asset.parent.mkdir(parents=True)
    asset.symlink_to(target)

    errors = checker.check_commercial_binary_assets(
        tmp_path,
        {relative: hashlib.sha256(payload).hexdigest()},
    )

    assert errors == [
        f"{relative}: commercial binary asset must not be a symlink",
    ]


def test_commercial_binary_assets_reject_bad_signature_and_hash(
    tmp_path: Path,
) -> None:
    checker = _load_checker()
    payload = b"not-a-png"
    relative = "frontend/public/logo.png"
    asset = tmp_path / relative
    asset.parent.mkdir(parents=True)
    asset.write_bytes(payload)

    errors = checker.check_commercial_binary_assets(
        tmp_path,
        {relative: "0" * 64},
    )

    assert f"{relative}: commercial binary asset is not a PNG" in errors
    assert any("SHA-256 mismatch" in error for error in errors)


def test_changed_paths_reject_required_logo_deletion() -> None:
    checker = _load_checker()
    path = "frontend/public/logo_dark.png"

    errors = checker.check_changed_paths([
        checker.Change(status="D", path=path),
    ])

    assert f"{path}: required commercial binary asset may not be deleted" in errors


def test_changed_paths_require_exact_logo_hash_provenance() -> None:
    checker = _load_checker()
    path = "frontend/public/logo_dark.png"
    checker.COMMERCIAL_BINARY_ASSETS[path] = "0" * 64

    errors = checker.check_changed_paths([
        checker.Change(status="M", path=path),
    ])

    assert (
        f"{path}: missing exact path/SHA-256 "
        "OPEN_SOURCE_PROVENANCE.md record"
    ) in errors
