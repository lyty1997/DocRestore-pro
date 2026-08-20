# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""合并受控 base 与 Paddle-only runtime prefix 的逐文件 provenance。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from email.message import Message
from email.parser import Parser
from pathlib import Path, PurePosixPath
from typing import cast
from urllib.parse import quote

from pydantic import ValidationError

from docrestore.runtime import rootfs as rootfs_module
from docrestore.runtime import staging as staging_module
from docrestore.runtime.base_rootfs import BASE_ROOTFS_FILENAME
from docrestore.runtime.manifest import (
    DEFAULT_MANIFEST_RELATIVE_PATH,
    RuntimeFileManifest,
    RuntimeManifest,
    RuntimeManifestError,
    load_runtime_manifest,
)
from docrestore.runtime.paddle_profile import (
    PADDLE_PROFILE_RELATIVE_PATH,
    PaddleModelArtifact,
    PaddleRuntimeProfile,
)
from docrestore.runtime.rootfs import (
    RootfsArtifactError,
    RootfsProvenance,
)


_MAX_JSON_BYTES = 64 * 1024 * 1024
_MAX_METADATA_BYTES = 16 * 1024 * 1024
_MAX_LICENSE_MATERIAL_BYTES = 16 * 1024 * 1024
_MAX_MODEL_CARD_PREFIX_BYTES = 64 * 1024
_PYTHON_ENVIRONMENTS = (
    ("control", PurePosixPath("runtime/control")),
    ("paddle-client", PurePosixPath("runtime/paddle-client")),
    ("paddle-server", PurePosixPath("runtime/paddle-server")),
)
_PLACEHOLDER_LICENSES = frozenset(
    {
        "",
        "dual license",
        "n/a",
        "noassertion",
        "none",
        "not-applicable",
        "tbd",
        "unknown",
    },
)
_CLASSIFIER_LICENSES: Mapping[str, str] = {
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: BSD License": "BSD-3-Clause",
    (
        "License :: OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)"
    ): "LGPL-2.0-only",
    (
        "License :: OSI Approved :: GNU Lesser General Public License v2 or "
        "later (LGPLv2+)"
    ): "LGPL-2.0-or-later",
    (
        "License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)"
    ): "LGPL-3.0-only",
    (
        "License :: OSI Approved :: GNU Library or Lesser General Public License (LGPL)"
    ): "LGPL-2.0-or-later",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
    "License :: OSI Approved :: MIT License": "MIT",
    ("License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)"): "MPL-2.0",
    ("License :: OSI Approved :: Python Software Foundation License"): "PSF-2.0",
    "License :: OSI Approved :: The Unlicense (Unlicense)": "Unlicense",
    "License :: Other/Proprietary License": "LicenseRef-Proprietary-Metadata",
    "License :: Public Domain": "LicenseRef-Public-Domain",
}
_MODEL_LICENSES: Mapping[str, str] = {
    "apache-2.0": "Apache-2.0",
    "mit": "MIT",
}
_PROJECT_MIXED_LICENSE = "Apache-2.0 AND LicenseRef-DocRestore-Commercial"
_COMMERCIAL_LICENSE = "LicenseRef-DocRestore-Commercial"
_ROLE_LICENSES: Mapping[str, str] = {
    "config": _PROJECT_MIXED_LICENSE,
    "entrypoint": _COMMERCIAL_LICENSE,
    "frontend": _PROJECT_MIXED_LICENSE,
    "metadata": _COMMERCIAL_LICENSE,
    "paddle-profile": _COMMERCIAL_LICENSE,
    "server-bootstrap": _COMMERCIAL_LICENSE,
    "worker": _PROJECT_MIXED_LICENSE,
}
_MODEL_LICENSE_LINE = re.compile(
    rb"^license:[ \t]*([A-Za-z0-9.+-]+)[ \t]*$",
    re.IGNORECASE,
)
_AUDIT_TEXT_PATTERN = re.compile(r"^[^\x00-\x1f\x7f]{1,512}$")


class ProvenanceBuildError(RuntimeError):
    """combined provenance 输入或归属不满足 fail-closed 契约。"""


@dataclass(frozen=True, slots=True)
class ProvenanceBuildSpec:
    """一次 schema v2 provenance 合并的全部显式输入。"""

    base_fragment: Path
    runtime_prefix: Path
    target: Path


@dataclass(frozen=True, slots=True)
class ProvenanceBuildResult:
    """成功写出的稳定摘要。"""

    target: Path
    sha256: str
    prefix_file_count: int
    distribution_count: int
    model_count: int


@dataclass(frozen=True, slots=True)
class _VerifiedPrefix:
    """完整 #46 verifier 已确认且供归属阶段使用的最小事实。"""

    prefix: Path
    manifest: RuntimeManifest
    manifest_sha256: str
    profile: PaddleRuntimeProfile
    python_version: str
    frontend_lock_sha256: str


@dataclass(frozen=True, slots=True)
class _Distribution:
    """一个由唯一 RECORD 和 METADATA 共同绑定的 distribution。"""

    environment: str
    name: str
    normalized_name: str
    version: str
    license: str
    metadata_path: Path
    metadata_sha256: str
    owner: str


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
    except OSError as exc:
        raise ProvenanceBuildError("无法读取 provenance 构建输入") from exc
    return digest.hexdigest()


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON object 含重复 key")
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> object:
    raise ValueError(f"JSON 含非标准常量: {value}")


def _load_json(path: Path) -> object:
    try:
        path_stat = path.lstat()
        if (
            not stat.S_ISREG(path_stat.st_mode)
            or stat.S_ISLNK(path_stat.st_mode)
            or path_stat.st_size > _MAX_JSON_BYTES
        ):
            raise ProvenanceBuildError("JSON 输入必须是大小受限的普通文件")
        return cast(
            object,
            json.loads(
                path.read_text(encoding="utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_non_json_constant,
            ),
        )
    except ProvenanceBuildError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ProvenanceBuildError("JSON 输入无法读取或格式无效") from exc


def _canonical_existing_file(path: Path, *, label: str) -> Path:
    if not isinstance(path, Path) or not path.is_absolute() or ".." in path.parts:
        raise ProvenanceBuildError(f"{label}必须是规范绝对路径")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            current_stat = current.lstat()
        except OSError as exc:
            raise ProvenanceBuildError(f"{label}不存在或不可访问") from exc
        if stat.S_ISLNK(current_stat.st_mode):
            raise ProvenanceBuildError(f"{label}不得经过符号链接")
    try:
        resolved = path.resolve(strict=True)
        path_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise ProvenanceBuildError(f"{label}不存在或不可访问") from exc
    if not stat.S_ISREG(path_stat.st_mode):
        raise ProvenanceBuildError(f"{label}必须是普通文件")
    return resolved


def _canonical_existing_directory(path: Path, *, label: str) -> Path:
    if not isinstance(path, Path) or not path.is_absolute() or ".." in path.parts:
        raise ProvenanceBuildError(f"{label}必须是规范绝对路径")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            current_stat = current.lstat()
        except OSError as exc:
            raise ProvenanceBuildError(f"{label}不存在或不可访问") from exc
        if stat.S_ISLNK(current_stat.st_mode):
            raise ProvenanceBuildError(f"{label}不得经过符号链接")
    try:
        resolved = path.resolve(strict=True)
        path_stat = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise ProvenanceBuildError(f"{label}不存在或不可访问") from exc
    if not stat.S_ISDIR(path_stat.st_mode):
        raise ProvenanceBuildError(f"{label}必须是目录")
    return resolved


def _validated_target(path: Path, *, source_root: Path) -> Path:
    if not isinstance(path, Path) or not path.is_absolute() or ".." in path.parts:
        raise ProvenanceBuildError("target 必须是规范绝对路径")
    if path.name in {"", ".", ".."} or any(ord(char) < 32 for char in path.name):
        raise ProvenanceBuildError("target 文件名无效")
    parent = _canonical_existing_directory(path.parent, label="target parent")
    if parent != source_root:
        raise ProvenanceBuildError("target 必须与 base fragment 位于同一 source_root")
    try:
        path.lstat()
    except FileNotFoundError:
        return parent / path.name
    except OSError as exc:
        raise ProvenanceBuildError("无法检查 target") from exc
    raise ProvenanceBuildError("target 必须不存在")


def _source_regular_file(source_root: Path, relative: str, *, label: str) -> Path:
    path = PurePosixPath(relative)
    if (
        not relative
        or path.is_absolute()
        or path.as_posix() != relative
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ProvenanceBuildError(f"{label}路径无效")
    candidate = source_root.joinpath(*path.parts)
    current = source_root
    for part in path.parts:
        current /= part
        try:
            current_stat = current.lstat()
        except OSError as exc:
            raise ProvenanceBuildError(f"{label}不存在或不可访问") from exc
        if stat.S_ISLNK(current_stat.st_mode):
            raise ProvenanceBuildError(f"{label}不得经过符号链接")
    try:
        candidate_stat = candidate.stat(follow_symlinks=False)
    except OSError as exc:
        raise ProvenanceBuildError(f"{label}不存在或不可访问") from exc
    if not stat.S_ISREG(candidate_stat.st_mode):
        raise ProvenanceBuildError(f"{label}必须是普通文件")
    return candidate


def _validated_base_fragment(
    path: Path,
) -> tuple[dict[str, object], RootfsProvenance, Path, str]:
    fragment_path = _canonical_existing_file(path, label="base fragment")
    parsed = _load_json(fragment_path)
    if not isinstance(parsed, dict) or not all(isinstance(key, str) for key in parsed):
        raise ProvenanceBuildError("base fragment 必须是 JSON object")
    raw = cast(dict[str, object], parsed)
    try:
        fragment = RootfsProvenance.model_validate(raw)
    except ValidationError as exc:
        raise ProvenanceBuildError("base fragment 不符合 schema v2") from exc
    if fragment.schema_version != 2 or fragment.base_build is None:
        raise ProvenanceBuildError("base fragment 必须使用 schema v2")
    if any(item.scope != "base-rootfs" for item in fragment.files):
        raise ProvenanceBuildError("base fragment 不得预置 runtime-prefix 记录")
    if any(item.kind is None or item.owner is None for item in fragment.files):
        raise ProvenanceBuildError("base fragment 文件缺少 kind 或 owner")

    source_root = fragment_path.parent
    base_rootfs = _source_regular_file(
        source_root,
        BASE_ROOTFS_FILENAME,
        label="base rootfs",
    )
    base_sha256 = _sha256_file(base_rootfs)
    if base_sha256 != fragment.base_build.base_rootfs_sha256:
        raise ProvenanceBuildError("base rootfs SHA-256 与 fragment 不一致")
    for notice in fragment.notices:
        notice_path = _source_regular_file(
            source_root,
            notice.path,
            label="base notice",
        )
        if _sha256_file(notice_path) != notice.sha256:
            raise ProvenanceBuildError("base notice SHA-256 与 fragment 不一致")
    try:
        rootfs_module._verify_component_hash_bindings(  # noqa: SLF001
            fragment,
            base_rootfs_sha256=base_sha256,
        )
    except RootfsArtifactError as exc:
        raise ProvenanceBuildError("base component 未绑定真实构建输入") from exc
    return raw, fragment, source_root, base_sha256


def _load_profile(path: Path) -> PaddleRuntimeProfile:
    parsed = _load_json(path)
    try:
        return PaddleRuntimeProfile.model_validate(parsed)
    except ValidationError as exc:
        raise ProvenanceBuildError("Paddle profile 不符合严格 schema") from exc


def _verify_prefix_contract(prefix: Path) -> _VerifiedPrefix:
    canonical = _canonical_existing_directory(prefix, label="runtime prefix")
    manifest_path = canonical / DEFAULT_MANIFEST_RELATIVE_PATH.as_posix()
    try:
        (
            _runtime_version,
            manifest_sha256,
            dependencies,
            _dependencies_sha256,
        ) = rootfs_module._verify_prefix(canonical)  # noqa: SLF001
        manifest = load_runtime_manifest(manifest_path)
    except (OSError, RootfsArtifactError, RuntimeManifestError) as exc:
        raise ProvenanceBuildError("runtime prefix 未通过完整 #46 verifier") from exc

    paddle_models = tuple(
        model
        for model in manifest.models
        if model.engine == "paddle" and model.required
    )
    if len(paddle_models) != 1 or len(manifest.models) != 1:
        raise ProvenanceBuildError("runtime prefix 缺少唯一 required Paddle profile")
    declaration = paddle_models[0]
    profile_path = canonical / PADDLE_PROFILE_RELATIVE_PATH.as_posix()
    profile = _load_profile(profile_path)
    if (
        _sha256_file(profile_path) != declaration.manifest_digest
        or profile.profile.id != declaration.id
        or profile.profile.revision != declaration.revision
    ):
        raise ProvenanceBuildError("Paddle profile 与 manifest 身份不一致")
    return _VerifiedPrefix(
        prefix=canonical,
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        profile=profile,
        python_version=dependencies.python.runtime.version,
        frontend_lock_sha256=dependencies.frontend.package_lock_sha256,
    )


def _normalise_audit_text(value: str, *, label: str) -> str:
    normalized = " ".join(value.split())
    if (
        _AUDIT_TEXT_PATTERN.fullmatch(normalized) is None
        or normalized.casefold() in _PLACEHOLDER_LICENSES
    ):
        raise ProvenanceBuildError(f"{label}缺失或不可审计")
    return normalized


def _single_metadata_field(message: Message, name: str) -> str:
    values = message.get_all(name, [])
    if len(values) != 1:
        raise ProvenanceBuildError(f"distribution METADATA 缺少唯一 {name}")
    return _normalise_audit_text(values[0], label=f"METADATA {name}")


def _license_ids_from_text(value: str) -> frozenset[str]:
    """只按完整、相互独立的许可证正文特征识别受控 SPDX 身份。"""
    normalized = " ".join(value.split()).casefold()
    result: set[str] = set()
    if (
        "apache license version 2.0, january 2004" in normalized
        and "terms and conditions for use, reproduction, and distribution" in normalized
    ):
        result.add("Apache-2.0")
    if (
        "permission is hereby granted, free of charge, to any person obtaining"
        in normalized
        and 'the software is provided "as is", without warranty of any kind'
        in normalized
    ):
        result.add("MIT")
    if (
        "redistribution and use in source and binary forms, with or without"
        in normalized
        and "neither the name of the copyright holder nor the names of its"
        in normalized
    ):
        result.add("BSD-3-Clause")
    return frozenset(result)


def _license_material_ids(dist_info: Path) -> frozenset[str]:
    try:
        materials = staging_module._distribution_license_material_files(  # noqa: SLF001
            dist_info,
        )
    except staging_module.StagingError as exc:
        raise ProvenanceBuildError("distribution 许可证材料无法枚举") from exc
    identities: set[str] = set()
    for path in materials:
        try:
            path_stat = path.stat(follow_symlinks=False)
            if (
                not stat.S_ISREG(path_stat.st_mode)
                or stat.S_ISLNK(path_stat.st_mode)
                or path_stat.st_size <= 0
                or path_stat.st_size > _MAX_LICENSE_MATERIAL_BYTES
            ):
                raise ProvenanceBuildError("distribution 许可证材料类型或大小无效")
            text = path.read_text(encoding="utf-8")
        except ProvenanceBuildError:
            raise
        except (OSError, UnicodeError) as exc:
            raise ProvenanceBuildError("distribution 许可证材料无法读取") from exc
        identities.update(_license_ids_from_text(text))
    return frozenset(identities)


def _metadata_license(message: Message, *, dist_info: Path | None = None) -> str:
    expressions = message.get_all("License-Expression", [])
    if len(expressions) > 1:
        raise ProvenanceBuildError("distribution License-Expression 重复")
    if expressions:
        return _normalise_audit_text(
            expressions[0],
            label="METADATA License-Expression",
        )

    licenses = message.get_all("License", [])
    if len(licenses) > 1:
        raise ProvenanceBuildError("distribution License 字段重复")
    if licenses:
        raw = " ".join(licenses[0].split())
        inline_identities = _license_ids_from_text(licenses[0])
        if len(inline_identities) == 1:
            return next(iter(inline_identities))
        is_copyright_notice = raw.casefold().startswith("copyright ")
        if (
            raw.casefold() not in _PLACEHOLDER_LICENSES
            and not is_copyright_notice
            and _AUDIT_TEXT_PATTERN.fullmatch(raw) is not None
        ):
            return raw

    classifier_licenses = {
        _CLASSIFIER_LICENSES[classifier]
        for classifier in message.get_all("Classifier", [])
        if classifier in _CLASSIFIER_LICENSES
    }
    if len(classifier_licenses) == 1:
        return next(iter(classifier_licenses))

    material_licenses = (
        _license_material_ids(dist_info) if dist_info is not None else frozenset()
    )
    if len(material_licenses) == 1:
        return next(iter(material_licenses))
    raw_license = " ".join(licenses[0].split()).casefold() if licenses else ""
    combined = material_licenses or frozenset(classifier_licenses)
    if raw_license == "dual license" and len(combined) > 1:
        return " OR ".join(sorted(combined))
    raise ProvenanceBuildError("distribution 许可证元数据无法唯一解释")


def _read_distribution_metadata(path: Path) -> tuple[str, str, str]:
    try:
        path_stat = path.stat(follow_symlinks=False)
        if (
            not stat.S_ISREG(path_stat.st_mode)
            or stat.S_ISLNK(path_stat.st_mode)
            or path_stat.st_size > _MAX_METADATA_BYTES
        ):
            raise ProvenanceBuildError("distribution METADATA 类型或大小无效")
        text = path.read_text(encoding="utf-8")
        message = Parser().parsestr(text)
    except ProvenanceBuildError:
        raise
    except (OSError, UnicodeError) as exc:
        raise ProvenanceBuildError("distribution METADATA 无法读取") from exc
    name = _single_metadata_field(message, "Name")
    version = _single_metadata_field(message, "Version")
    return name, version, _metadata_license(message, dist_info=path.parent)


def _environment_distributions(  # noqa: C901 — 三环境 RECORD 闭包集中复核
    verified: _VerifiedPrefix,
) -> tuple[dict[Path, _Distribution], tuple[_Distribution, ...]]:
    owners_by_path: dict[Path, _Distribution] = {}
    distributions: list[_Distribution] = []
    for environment, relative_root in _PYTHON_ENVIRONMENTS:
        root = verified.prefix / relative_root.as_posix()
        preserved = (
            staging_module._paddle_server_runtime_subtrees(root)  # noqa: SLF001
            if environment == "paddle-server"
            else frozenset()
        )
        try:
            staging_module._verify_control_distribution_files(  # noqa: SLF001
                root,
                preserved_runtime_subtrees=preserved,
            )
            records = staging_module._installed_distribution_records(  # noqa: SLF001
                root,
            )
            record_owners = staging_module._record_owner_index(records)  # noqa: SLF001
        except staging_module.StagingError as exc:
            raise ProvenanceBuildError(
                "runtime distribution RECORD 未通过 staging 复核",
            ) from exc

        by_document: dict[Path, _Distribution] = {}
        for document in records:
            metadata_path = document.path.parent / "METADATA"
            metadata_owners = record_owners.get(metadata_path, [])
            if len(metadata_owners) != 1 or metadata_owners[0][0].path != document.path:
                raise ProvenanceBuildError(
                    "distribution METADATA 缺少唯一 RECORD owner",
                )
            try:
                staging_module._verify_record_owned_file(  # noqa: SLF001
                    metadata_path,
                    metadata_owners[0][1],
                    require_hash_and_size=True,
                )
            except staging_module.StagingError as exc:
                raise ProvenanceBuildError(
                    "distribution METADATA hash/size 与 RECORD 不一致",
                ) from exc
            name, version, license_name = _read_distribution_metadata(metadata_path)
            normalized_name = staging_module._normalise_distribution_name(  # noqa: SLF001
                name,
            )
            owner = f"python:{environment}:{normalized_name}@{version}"
            distribution = _Distribution(
                environment=environment,
                name=name,
                normalized_name=normalized_name,
                version=version,
                license=license_name,
                metadata_path=metadata_path,
                metadata_sha256=_sha256_file(metadata_path),
                owner=owner,
            )
            if document.path in by_document:
                raise ProvenanceBuildError("distribution RECORD 身份重复")
            by_document[document.path] = distribution
            distributions.append(distribution)

        for target_path, target_owners in record_owners.items():
            site_roots = {document.path.parent.parent for document in records}
            if not any(
                target_path.is_relative_to(site_root) for site_root in site_roots
            ):
                continue
            if len(target_owners) != 1:
                raise ProvenanceBuildError("site-packages 文件缺少唯一 RECORD owner")
            document, entry = target_owners[0]
            owner_distribution = by_document.get(document.path)
            if owner_distribution is None:
                raise ProvenanceBuildError("RECORD owner 缺少 distribution metadata")
            try:
                staging_module._verify_record_owned_file(  # noqa: SLF001
                    target_path,
                    entry,
                    require_hash_and_size=target_path != document.path,
                )
            except staging_module.StagingError as exc:
                raise ProvenanceBuildError(
                    "site-packages 文件 hash/size 与 RECORD 不一致",
                ) from exc
            if target_path in owners_by_path:
                raise ProvenanceBuildError("site-packages 文件跨环境 owner 重复")
            owners_by_path[target_path] = owner_distribution
    identities = tuple(
        (item.environment, item.normalized_name, item.version) for item in distributions
    )
    if len(identities) != len(set(identities)):
        raise ProvenanceBuildError("同一环境 distribution 身份重复")
    return owners_by_path, tuple(
        sorted(
            distributions,
            key=lambda item: (
                item.environment,
                item.normalized_name,
                item.version,
            ),
        ),
    )


def _model_license(model_root: Path) -> tuple[str, Path]:
    readme = model_root / "README.md"
    try:
        readme_stat = readme.stat(follow_symlinks=False)
        if (
            not stat.S_ISREG(readme_stat.st_mode)
            or stat.S_ISLNK(readme_stat.st_mode)
            or readme_stat.st_size <= 0
        ):
            raise ProvenanceBuildError("模型 README.md 类型或大小无效")
        with readme.open("rb") as handle:
            prefix = handle.read(_MAX_MODEL_CARD_PREFIX_BYTES + 1)
    except ProvenanceBuildError:
        raise
    except OSError as exc:
        raise ProvenanceBuildError("无法读取模型 README.md") from exc
    lines = prefix.splitlines()
    if not lines or lines[0] != b"---":
        raise ProvenanceBuildError("模型 README.md 缺少 YAML front matter")
    try:
        end = lines[1:].index(b"---") + 1
    except ValueError as exc:
        raise ProvenanceBuildError("模型 README.md front matter 未闭合") from exc
    declarations = []
    for line in lines[1:end]:
        match = _MODEL_LICENSE_LINE.fullmatch(line)
        if match is not None:
            declarations.append(match.group(1).decode("ascii").casefold())
    if len(declarations) != 1 or declarations[0] not in _MODEL_LICENSES:
        raise ProvenanceBuildError("模型许可证声明缺失或不受支持")
    return _MODEL_LICENSES[declarations[0]], readme


def _model_ownership(
    verified: _VerifiedPrefix,
    manifest_files: Mapping[str, RuntimeFileManifest],
) -> tuple[
    dict[str, tuple[PaddleModelArtifact, str]],
    tuple[dict[str, object], ...],
]:
    owners: dict[str, tuple[PaddleModelArtifact, str]] = {}
    components: list[dict[str, object]] = []
    for artifact in verified.profile.artifacts:
        license_name, readme = _model_license(verified.prefix / artifact.path)
        readme_relative = readme.relative_to(verified.prefix).as_posix()
        readme_record = manifest_files.get(readme_relative)
        if readme_record is None or readme_record.role != "paddle-model":
            raise ProvenanceBuildError("模型许可证声明未绑定 manifest allowlist")
        prefix = f"{artifact.path}/"
        model_paths = tuple(
            path
            for path, record in manifest_files.items()
            if path.startswith(prefix) and record.role == "paddle-model"
        )
        if not model_paths:
            raise ProvenanceBuildError("Paddle artifact 没有 manifest 文件")
        for path in model_paths:
            if path in owners:
                raise ProvenanceBuildError("Paddle artifact 文件归属重叠")
            owners[path] = (artifact, license_name)
        components.append(
            {
                "bom_ref": (
                    "pkg:huggingface/PaddlePaddle/"
                    f"{quote(artifact.id, safe='._+-')}@{artifact.revision}"
                ),
                "licenses": [license_name],
                "name": artifact.id,
                "sha256": readme_record.sha256,
                "source": f"paddle-profile:{artifact.key}",
                "type": "machine-learning-model",
                "version": artifact.revision,
            },
        )
    return owners, tuple(components)


def _prefix_files(prefix: Path) -> Iterator[str]:
    pending = [(prefix, PurePosixPath())]
    while pending:
        directory, relative_root = pending.pop()
        try:
            children = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise ProvenanceBuildError("无法遍历 runtime prefix") from exc
        for child in reversed(children):
            relative = relative_root / child.name
            try:
                child_stat = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise ProvenanceBuildError("runtime prefix 条目不可访问") from exc
            if stat.S_ISLNK(child_stat.st_mode):
                raise ProvenanceBuildError("runtime prefix 不得包含 symlink")
            if stat.S_ISDIR(child_stat.st_mode):
                pending.append((Path(child.path), relative))
            elif stat.S_ISREG(child_stat.st_mode):
                yield relative.as_posix()
            else:
                raise ProvenanceBuildError("runtime prefix 不得包含特殊文件")


def _role_identity(
    verified: _VerifiedPrefix,
    record: RuntimeFileManifest,
) -> tuple[str, str, str, str]:
    if record.role in {
        "control-runtime",
        "paddle-client-runtime",
        "paddle-server-runtime",
    }:
        environment = record.role.removesuffix("-runtime")
        return (
            f"cpython-venv:{environment}",
            verified.python_version,
            "PSF-2.0",
            f"python-venv:{environment}",
        )
    license_name = _ROLE_LICENSES.get(record.role)
    if license_name is None:
        raise ProvenanceBuildError("manifest role 没有精确 provenance 映射")
    version = (
        verified.manifest.frontend.version
        if record.role == "frontend"
        else verified.manifest.build.runtime_version
    )
    source = f"docrestore-runtime:{record.role}"
    if record.role == "frontend":
        source = f"docrestore-frontend-lock:{verified.frontend_lock_sha256}"
    return source, version, license_name, f"manifest-role:{record.role}"


def _distribution_component(distribution: _Distribution) -> dict[str, object]:
    name = quote(distribution.normalized_name, safe="._+-")
    version = quote(distribution.version, safe="._+!~-:")
    environment = quote(distribution.environment, safe="-")
    return {
        "bom_ref": f"pkg:pypi/{name}@{version}?environment={environment}",
        "licenses": [distribution.license],
        "name": distribution.name,
        "sha256": distribution.metadata_sha256,
        "source": f"installed-wheel-record:{distribution.environment}",
        "type": "library",
        "version": distribution.version,
    }


def _runtime_component(verified: _VerifiedPrefix) -> dict[str, object]:
    return {
        "bom_ref": (
            "pkg:generic/docrestore-runtime@"
            f"{quote(verified.manifest.build.runtime_version, safe='._+-')}"
        ),
        "licenses": [_PROJECT_MIXED_LICENSE],
        "name": "docrestore-runtime-prefix",
        "sha256": verified.manifest_sha256,
        "source": f"internal-staging:{verified.manifest.build.source_revision}",
        "type": "application",
        "version": verified.manifest.build.runtime_version,
    }


def _prefix_provenance(
    verified: _VerifiedPrefix,
) -> tuple[list[dict[str, object]], list[dict[str, object]], int, int]:
    manifest_files = {record.path: record for record in verified.manifest.files}
    distribution_owners, distributions = _environment_distributions(verified)
    model_owners, model_components = _model_ownership(verified, manifest_files)
    records: list[dict[str, object]] = []
    for relative, manifest_record in sorted(manifest_files.items()):
        physical = verified.prefix / relative
        distribution = distribution_owners.get(physical)
        model_owner = model_owners.get(relative)
        if distribution is not None and model_owner is not None:
            raise ProvenanceBuildError("runtime prefix 文件存在重叠 provenance owner")
        if distribution is not None:
            source = f"python-distribution:{distribution.name}"
            version = distribution.version
            license_name = distribution.license
            owner = distribution.owner
        elif model_owner is not None:
            artifact, license_name = model_owner
            source = f"paddle-model:{artifact.id}"
            version = artifact.revision
            owner = f"model:{artifact.id}@{artifact.revision}"
        else:
            if "/site-packages/" in f"/{relative}":
                raise ProvenanceBuildError(
                    "site-packages 文件未映射到唯一 distribution",
                )
            source, version, license_name, owner = _role_identity(
                verified,
                manifest_record,
            )
        records.append(
            {
                "kind": "file",
                "license": license_name,
                "owner": owner,
                "path": relative,
                "scope": "runtime-prefix",
                "sha256": manifest_record.sha256,
                "source": source,
                "version": version,
            },
        )

    manifest_path = verified.prefix / DEFAULT_MANIFEST_RELATIVE_PATH.as_posix()
    manifest_sha256 = _sha256_file(manifest_path)
    if manifest_sha256 != verified.manifest_sha256:
        raise ProvenanceBuildError("runtime manifest 在 provenance 构建期间变化")
    records.append(
        {
            "kind": "file",
            "license": _COMMERCIAL_LICENSE,
            "owner": "manifest-role:metadata",
            "path": DEFAULT_MANIFEST_RELATIVE_PATH.as_posix(),
            "scope": "runtime-prefix",
            "sha256": manifest_sha256,
            "source": "docrestore-runtime:manifest",
            "version": verified.manifest.build.runtime_version,
        },
    )
    records.sort(key=lambda item: str(item["path"]))
    expected = {record.path for record in verified.manifest.files} | {
        DEFAULT_MANIFEST_RELATIVE_PATH.as_posix(),
    }
    actual = set(_prefix_files(verified.prefix))
    if actual != expected or {str(item["path"]) for item in records} != actual:
        raise ProvenanceBuildError(
            "runtime-prefix provenance 未精确覆盖全部普通文件",
        )

    components = [
        _runtime_component(verified),
        *(_distribution_component(item) for item in distributions),
        *model_components,
    ]
    return records, components, len(distributions), len(model_components)


def _canonical_json(payload: Mapping[str, object]) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")


def _write_exclusive(path: Path, payload: bytes) -> None:
    descriptor: int | None = None
    temporary: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.tmp-",
            dir=path.parent,
        )
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = None
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o644)
        os.link(temporary, path)
    except FileExistsError as exc:
        raise ProvenanceBuildError("target 在构建期间已存在") from exc
    except OSError as exc:
        raise ProvenanceBuildError("无法原子写出 combined provenance") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ProvenanceBuildError("无法清理 provenance 临时文件") from exc


def build_combined_provenance(
    spec: ProvenanceBuildSpec,
) -> ProvenanceBuildResult:
    """生成严格 schema v2、精确覆盖 base/prefix 的 combined provenance。"""
    raw, _fragment, source_root, base_sha256 = _validated_base_fragment(
        spec.base_fragment,
    )
    target = _validated_target(spec.target, source_root=source_root)
    verified = _verify_prefix_contract(spec.runtime_prefix)
    prefix_files, prefix_components, distribution_count, model_count = (
        _prefix_provenance(verified)
    )

    base_files = raw.get("files")
    base_components = raw.get("components")
    if not isinstance(base_files, list) or not isinstance(base_components, list):
        raise ProvenanceBuildError("base fragment array 字段类型无效")
    payload = dict(raw)
    payload["files"] = [*base_files, *prefix_files]
    payload["components"] = sorted(
        [*base_components, *prefix_components],
        key=lambda item: str(cast(dict[str, object], item).get("bom_ref", "")),
    )
    try:
        combined = RootfsProvenance.model_validate(payload)
        rootfs_module._verify_component_hash_bindings(  # noqa: SLF001
            combined,
            base_rootfs_sha256=base_sha256,
        )
    except (RootfsArtifactError, ValidationError) as exc:
        raise ProvenanceBuildError(
            "combined provenance 未通过最终 schema/绑定复核",
        ) from exc
    encoded = _canonical_json(payload)
    if len(encoded) > _MAX_JSON_BYTES:
        raise ProvenanceBuildError("combined provenance 超过大小上限")
    _write_exclusive(target, encoded)
    return ProvenanceBuildResult(
        target=target,
        sha256=hashlib.sha256(encoded).hexdigest(),
        prefix_file_count=len(prefix_files),
        distribution_count=distribution_count,
        model_count=model_count,
    )


__all__ = [
    "ProvenanceBuildError",
    "ProvenanceBuildResult",
    "ProvenanceBuildSpec",
    "build_combined_provenance",
]
