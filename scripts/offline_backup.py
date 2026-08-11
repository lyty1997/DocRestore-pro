#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""创建并复验 DocRestore Pro 私有仓离线备份（issue #50）。

最终备份目录只保留 OpenSSL 密文、脱敏结构化 benchmark snapshot 和不含绝对路径的
校验清单。Git bundle 明文只在调用方指定的临时恢复根内短暂存在，退出即清理。
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import cast


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "manifest.json"
MANIFEST_AUTH_NAME = "manifest.auth.json"
VERIFICATION_NAME = "verification.json"
VERIFICATION_AUTH_NAME = "verification.auth.json"
BUNDLE_CIPHERTEXT_NAME = "source.bundle.enc"
EVIDENCE_CIPHERTEXT_NAME = "benchmark-evidence.tar.gz.enc"
SNAPSHOT_ROOT = PurePosixPath("structured-snapshots")
DEFAULT_EVIDENCE_PATH = "output/bench"
MANIFEST_SCHEMA_VERSION = 2
VERIFICATION_SCHEMA_VERSION = 2
AUTH_SCHEMA_VERSION = 1
METADATA_MAC_ITERATIONS = 200_000
METADATA_MAC_SALT_BYTES = 16


class BackupError(RuntimeError):
    """备份输入、完整性或恢复演练不满足契约。"""


@dataclass(frozen=True, slots=True)
class FileTreeDigest:
    """一组相对仓库路径的规范摘要。"""

    file_count: int
    total_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class EvidenceFile:
    """待写入加密证据包的单个普通文件。"""

    relative_path: str
    source_path: Path
    size: int
    sha256: str


def _require_tool(name: str) -> str:
    """返回 PATH 上工具的绝对路径；不存在时 fail-loud。"""
    resolved = shutil.which(name)
    if resolved is None:
        raise BackupError(f"缺少必需工具: {name}")
    return resolved


def _run(
    args: Sequence[str],
    *,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    """运行不经 shell 的命令并捕获输出。"""
    try:
        return subprocess.run(
            list(args),
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        detail = f": {stderr}" if stderr else ""
        raise BackupError(f"命令执行失败（{Path(args[0]).name}）{detail}") from exc


def _run_bytes(
    args: Sequence[str],
    *,
    cwd: Path,
) -> subprocess.CompletedProcess[bytes]:
    """运行不经 shell 的命令并保留二进制 stdout。"""
    try:
        return subprocess.run(
            list(args),
            cwd=cwd,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        raw_stderr = exc.stderr
        stderr = (
            raw_stderr.decode(errors="replace").strip()
            if isinstance(raw_stderr, bytes)
            else ""
        )
        detail = f": {stderr}" if stderr else ""
        raise BackupError(
            f"命令执行失败（{Path(args[0]).name}）{detail}",
        ) from exc


def _git(repo_root: Path, *args: str) -> str:
    """运行 Git 并返回 stdout。"""
    git = _require_tool("git")
    return _run((git, *args), cwd=repo_root).stdout


def _git_bytes(repo_root: Path, *args: str) -> bytes:
    """运行 Git 并返回未经文本解码的 stdout。"""
    git = _require_tool("git")
    return _run_bytes((git, *args), cwd=repo_root).stdout


def _sha256_file(path: Path) -> str:
    """分块计算普通文件 SHA-256。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_tree_digest(
    entries: Sequence[tuple[str, int, str]],
) -> FileTreeDigest:
    """按相对路径排序生成稳定树摘要。"""
    canonical = "".join(
        f"{file_sha256}  {size}  {relative_path}\n"
        for relative_path, size, file_sha256 in sorted(entries)
    ).encode()
    return FileTreeDigest(
        file_count=len(entries),
        total_bytes=sum(size for _, size, _ in entries),
        sha256=hashlib.sha256(canonical).hexdigest(),
    )


def _is_relative_to(path: Path, root: Path) -> bool:
    """兼容清晰表达“路径位于根下”的判断。"""
    return path == root or path.is_relative_to(root)


def _paths_overlap(first: Path, second: Path) -> bool:
    """判断两个已解析路径是否相同或互为祖先。"""
    return _is_relative_to(first, second) or _is_relative_to(second, first)


def _validate_external_directory(path: Path, repo_root: Path, label: str) -> Path:
    """解析并确认目录与仓库树无包含关系。"""
    resolved = path.expanduser().resolve()
    repository = repo_root.resolve()
    if _paths_overlap(resolved, repository):
        raise BackupError(f"{label}必须位于仓库之外")
    resolved.mkdir(parents=True, exist_ok=True)
    if not resolved.is_dir():
        raise BackupError(f"{label}不是目录")
    return resolved


def _validate_disjoint_directories(
    first: Path,
    second: Path,
    *,
    first_label: str,
    second_label: str,
) -> None:
    """拒绝临时明文目录与备份目录相同或相互嵌套。"""
    if _paths_overlap(first.resolve(), second.resolve()):
        raise BackupError(
            f"{first_label}与{second_label}不得相同或相互嵌套",
        )


def _validate_passphrase_file(
    path: Path,
    *,
    repo_root: Path,
    backup_root: Path | None = None,
) -> Path:
    """口令必须为仓库外、非符号链接、仅当前用户可访问的普通文件。"""
    lexical = path.expanduser()
    if lexical.is_symlink():
        raise BackupError("恢复口令文件不得为符号链接")
    try:
        raw_stat = lexical.stat(follow_symlinks=False)
    except FileNotFoundError as exc:
        raise BackupError("恢复口令文件不存在") from exc
    if not stat.S_ISREG(raw_stat.st_mode):
        raise BackupError("恢复口令必须存放在普通文件中")
    if raw_stat.st_mode & 0o077:
        raise BackupError("恢复口令文件权限过宽，必须禁止 group/other 访问")
    if raw_stat.st_size == 0:
        raise BackupError("恢复口令文件不能为空")

    resolved = lexical.resolve()
    if _is_relative_to(resolved, repo_root.resolve()):
        raise BackupError("恢复口令文件不得放在仓库内")
    if backup_root is not None and _is_relative_to(
        resolved,
        backup_root.resolve(),
    ):
        raise BackupError("恢复口令文件不得与备份密文同目录")
    return resolved


def _safe_chmod(path: Path, mode: int) -> None:
    """尽力收紧权限；不依赖 CIFS 等不支持 POSIX mode 的目标。"""
    try:
        path.chmod(mode)
    except OSError:
        return


def _openssl_args(passphrase_file: Path, *, decrypt: bool) -> tuple[str, ...]:
    """返回固定的 OpenSSL AES/PBKDF2 参数，不把口令值放入 argv。"""
    args = [
        _require_tool("openssl"),
        "enc",
        "-aes-256-cbc",
        "-pbkdf2",
        "-iter",
        "600000",
        "-md",
        "sha512",
        "-pass",
        f"file:{passphrase_file}",
    ]
    if decrypt:
        args.append("-d")
    else:
        args.append("-salt")
    return tuple(args)


def _passphrase_material(path: Path) -> bytes:
    """按 OpenSSL ``file:`` 同一口径读取首行，用于派生独立 MAC key。"""
    with path.open("rb") as handle:
        material = handle.readline().rstrip(b"\r\n")
    if not material:
        raise BackupError("恢复口令首行不能为空")
    return material


def _ciphertext_hmac(path: Path, passphrase_file: Path) -> str:
    """用独立 PBKDF2 key 对完整密文做 Encrypt-then-MAC。"""
    with path.open("rb") as handle:
        header = handle.read(16)
        if len(header) != 16 or not header.startswith(b"Salted__"):
            raise BackupError("加密文件缺少 OpenSSL salt header")
        mac_key = hashlib.pbkdf2_hmac(
            "sha256",
            _passphrase_material(passphrase_file),
            b"DocRestore offline backup MAC v1\0" + header,
            200_000,
            dklen=32,
        )
        digest = hmac.new(mac_key, digestmod=hashlib.sha256)
        digest.update(header)
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _metadata_hmac(
    payload: bytes,
    passphrase_file: Path,
    *,
    purpose: str,
    salt: bytes,
) -> str:
    """以独立 domain 和随机 salt 认证一份明文审计元数据。"""
    purpose_bytes = purpose.encode("ascii")
    mac_key = hashlib.pbkdf2_hmac(
        "sha256",
        _passphrase_material(passphrase_file),
        b"DocRestore offline backup metadata MAC v1\0" + purpose_bytes + b"\0" + salt,
        METADATA_MAC_ITERATIONS,
        dklen=32,
    )
    digest = hmac.new(mac_key, digestmod=hashlib.sha256)
    digest.update(purpose_bytes)
    digest.update(b"\0")
    digest.update(payload)
    return digest.hexdigest()


def _encrypt_file(source: Path, target: Path, passphrase_file: Path) -> None:
    """把单个文件加密到临时密文，成功后原子落位。"""
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.unlink(missing_ok=True)
    try:
        _run(
            (
                *_openssl_args(passphrase_file, decrypt=False),
                "-in",
                str(source),
                "-out",
                str(temporary),
            ),
            cwd=source.parent,
        )
        os.replace(temporary, target)
        _safe_chmod(target, 0o600)
    finally:
        temporary.unlink(missing_ok=True)


def _decrypt_file(
    source: Path,
    target: Path,
    passphrase_file: Path,
) -> None:
    """把密文解到权限受限的临时文件。"""
    target.unlink(missing_ok=True)
    try:
        _run(
            (
                *_openssl_args(passphrase_file, decrypt=True),
                "-in",
                str(source),
                "-out",
                str(target),
            ),
            cwd=target.parent,
        )
        _safe_chmod(target, 0o600)
    except Exception:
        target.unlink(missing_ok=True)
        raise


def _validate_relative_evidence_path(raw: str) -> PurePosixPath:
    """校验 CLI 证据路径必须是规范仓库相对路径。"""
    candidate = PurePosixPath(raw)
    if (
        not raw
        or candidate.is_absolute()
        or any(part in {"", ".", ".."} for part in candidate.parts)
        or "\\" in raw
    ):
        raise BackupError(f"非法证据路径: {raw!r}")
    return candidate


def _path_has_symlink(repo_root: Path, relative: PurePosixPath) -> bool:
    """检查从仓库根到目标的任一现存段是否为符号链接。"""
    current = repo_root
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            return True
    return False


def _collect_evidence_files(
    repo_root: Path,
    raw_paths: Sequence[str],
) -> list[EvidenceFile]:
    """按显式 allowlist 收集证据文件，拒绝链接、越界与特殊文件。"""
    repository = repo_root.resolve()
    collected: dict[str, Path] = {}
    for raw in raw_paths:
        relative = _validate_relative_evidence_path(raw)
        if _path_has_symlink(repository, relative):
            raise BackupError(f"证据路径不得经过符号链接: {raw}")
        source = repository.joinpath(*relative.parts)
        try:
            source_stat = source.stat(follow_symlinks=False)
        except FileNotFoundError as exc:
            raise BackupError(f"证据路径不存在: {raw}") from exc

        if stat.S_ISREG(source_stat.st_mode):
            collected[relative.as_posix()] = source
            continue
        if not stat.S_ISDIR(source_stat.st_mode):
            raise BackupError(f"证据路径不是普通文件或目录: {raw}")

        for child in sorted(source.rglob("*")):
            child_relative = PurePosixPath(child.relative_to(repository).as_posix())
            if _path_has_symlink(repository, child_relative):
                raise BackupError(
                    f"证据目录内不得含符号链接: {child_relative.as_posix()}",
                )
            child_stat = child.stat(follow_symlinks=False)
            if stat.S_ISDIR(child_stat.st_mode):
                continue
            if not stat.S_ISREG(child_stat.st_mode):
                raise BackupError(
                    f"证据目录内含特殊文件: {child_relative.as_posix()}",
                )
            collected[child_relative.as_posix()] = child

    evidence: list[EvidenceFile] = []
    for relative_path, source_path in sorted(collected.items()):
        size = source_path.stat().st_size
        evidence.append(
            EvidenceFile(
                relative_path=relative_path,
                source_path=source_path,
                size=size,
                sha256=_sha256_file(source_path),
            ),
        )
    if not evidence:
        raise BackupError("证据 allowlist 没有收集到任何普通文件")
    return evidence


def _sanitized_tar_info(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """去掉本机用户、权限和时间元数据，并拒绝非普通文件。"""
    if not info.isfile():
        raise BackupError(f"证据归档仅允许普通文件: {info.name}")
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = 0
    info.mode = 0o600
    return info


def _encrypt_evidence_tar(
    evidence: Sequence[EvidenceFile],
    target: Path,
    passphrase_file: Path,
) -> FileTreeDigest:
    """把 allowlist 文件直接流式写入 OpenSSL，绝不落明文 tar。"""
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.unlink(missing_ok=True)
    try:
        with tempfile.TemporaryFile() as stderr_file:
            process = subprocess.Popen(
                [
                    *_openssl_args(passphrase_file, decrypt=False),
                    "-out",
                    str(temporary),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=stderr_file,
            )
            if process.stdin is None:
                process.kill()
                process.wait()
                raise BackupError("无法建立 OpenSSL 证据加密管道")

            try:
                with tarfile.open(
                    fileobj=process.stdin,
                    mode="w|gz",
                    format=tarfile.PAX_FORMAT,
                ) as archive:
                    for item in evidence:
                        archive.add(
                            item.source_path,
                            arcname=item.relative_path,
                            recursive=False,
                            filter=_sanitized_tar_info,
                        )
                if not process.stdin.closed:
                    with contextlib.suppress(BrokenPipeError, OSError):
                        process.stdin.close()
                return_code = process.wait()
                stderr_file.seek(0)
                stderr = stderr_file.read().decode(errors="replace").strip()
                if return_code != 0:
                    detail = f": {stderr}" if stderr else ""
                    raise BackupError(f"OpenSSL 证据加密失败{detail}")
            except BaseException:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                if not process.stdin.closed:
                    with contextlib.suppress(BrokenPipeError, OSError):
                        process.stdin.close()
                raise
        os.replace(temporary, target)
        _safe_chmod(target, 0o600)
    finally:
        temporary.unlink(missing_ok=True)

    return _canonical_tree_digest(
        [(item.relative_path, item.size, item.sha256) for item in evidence],
    )


def _digest_decrypted_evidence(
    source: Path,
    passphrase_file: Path,
) -> FileTreeDigest:
    """流式解密并读取 tar，不把 OCR 原始内容解压到磁盘。"""
    entries: list[tuple[str, int, str]] = []
    names: set[str] = set()
    with tempfile.TemporaryFile() as stderr_file:
        process = subprocess.Popen(
            [
                *_openssl_args(passphrase_file, decrypt=True),
                "-in",
                str(source),
            ],
            stdout=subprocess.PIPE,
            stderr=stderr_file,
        )
        if process.stdout is None:
            process.kill()
            process.wait()
            raise BackupError("无法建立 OpenSSL 证据解密管道")

        try:
            with tarfile.open(fileobj=process.stdout, mode="r|gz") as archive:
                for member in archive:
                    if not member.isfile():
                        raise BackupError(
                            f"证据包含非普通文件: {member.name}",
                        )
                    relative = PurePosixPath(member.name)
                    if (
                        relative.is_absolute()
                        or any(part in {"", ".", ".."} for part in relative.parts)
                        or "\\" in member.name
                    ):
                        raise BackupError(f"证据包路径非法: {member.name!r}")
                    normalized = relative.as_posix()
                    if normalized in names:
                        raise BackupError(f"证据包路径重复: {normalized}")
                    names.add(normalized)
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        raise BackupError(
                            f"无法读取证据包成员: {normalized}",
                        )
                    digest = hashlib.sha256()
                    size = 0
                    with extracted:
                        while chunk := extracted.read(1 << 20):
                            digest.update(chunk)
                            size += len(chunk)
                    if size != member.size:
                        raise BackupError(
                            f"证据包成员长度不一致: {normalized}",
                        )
                    entries.append((normalized, size, digest.hexdigest()))

            process.stdout.close()
            return_code = process.wait()
            stderr_file.seek(0)
            stderr = stderr_file.read().decode(errors="replace").strip()
            if return_code != 0:
                detail = f": {stderr}" if stderr else ""
                raise BackupError(f"OpenSSL 证据解密失败{detail}")
        except BaseException:
            if process.poll() is None:
                process.kill()
                process.wait()
            with contextlib.suppress(OSError):
                process.stdout.close()
            raise
    return _canonical_tree_digest(entries)


def _source_refs(repo_root: Path) -> tuple[list[str], str]:
    """返回排序后的 ``ref object-id`` 行及摘要。"""
    raw = _git(
        repo_root,
        "for-each-ref",
        "--format=%(refname) %(objectname)",
    )
    lines = sorted(line for line in raw.splitlines() if line)
    canonical = ("\n".join(lines) + "\n").encode()
    return lines, hashlib.sha256(canonical).hexdigest()


def _source_symbolic_refs(repo_root: Path) -> list[dict[str, str]]:
    """返回 `refs/` 下 symbolic ref 的直接目标。"""
    raw = _git(
        repo_root,
        "for-each-ref",
        "--format=%(refname)%09%(symref)",
    )
    records: list[dict[str, str]] = []
    for line in raw.splitlines():
        if not line:
            continue
        try:
            name, target = line.split("\t", 1)
        except ValueError as exc:
            raise BackupError("Git symbolic ref 清单格式异常") from exc
        if target:
            records.append({"name": name, "target": target})
    return sorted(records, key=lambda record: record["name"])


def _canonical_relative_path(raw: str, label: str) -> PurePosixPath:
    """校验备份清单路径是无控制字符的规范 POSIX 相对路径。"""
    relative = PurePosixPath(raw)
    if (
        not raw
        or relative.is_absolute()
        or relative.as_posix() != raw
        or any(part in {"", ".", ".."} for part in relative.parts)
        or "\\" in raw
        or any(ord(character) < 32 or ord(character) == 127 for character in raw)
    ):
        raise BackupError(f"非法相对路径: {label}")
    return relative


def _copy_structured_snapshots(
    repo_root: Path,
    backup_dir: Path,
    head: str,
) -> list[dict[str, object]]:
    """从 `HEAD` blob 导出 W0 snapshot，并返回相对清单。"""
    raw = _git_bytes(
        repo_root,
        "ls-tree",
        "-r",
        "-z",
        "--full-tree",
        head,
        "--",
        "benchmarks/w0",
    )
    tree_entries = sorted(entry for entry in raw.split(b"\0") if entry)
    if not tree_entries:
        raise BackupError("没有找到受 Git 跟踪的 benchmarks/w0 snapshot")

    records: list[dict[str, object]] = []
    for entry in tree_entries:
        try:
            metadata, raw_path = entry.split(b"\t", 1)
            mode, object_type, object_id = metadata.decode("ascii").split(" ")
            source_relative = raw_path.decode("utf-8")
        except (UnicodeDecodeError, ValueError) as exc:
            raise BackupError("结构化 snapshot 的 Git tree 记录格式异常") from exc
        if object_type != "blob" or mode not in {"100644", "100755"}:
            raise BackupError(
                f"结构化 snapshot 不是 Git 普通文件: {source_relative}",
            )
        source_path = _canonical_relative_path(
            source_relative,
            "structured snapshot source_path",
        )
        if (
            source_path.parts[:2] != ("benchmarks", "w0")
            or len(
                source_path.parts,
            )
            < 3
        ):
            raise BackupError(
                f"结构化 snapshot 不在 benchmarks/w0/ 下: {source_relative}",
            )
        relative_tail = PurePosixPath(source_relative).relative_to(
            PurePosixPath("benchmarks/w0"),
        )
        backup_relative = SNAPSHOT_ROOT / relative_tail
        target = backup_dir.joinpath(*backup_relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        blob = _git_bytes(repo_root, "cat-file", "blob", object_id)
        _write_bytes_atomic(target, blob)
        records.append(
            {
                "source_path": source_relative,
                "git_blob": object_id,
                "backup_path": backup_relative.as_posix(),
                "size": len(blob),
                "sha256": hashlib.sha256(blob).hexdigest(),
            },
        )
    return records


def _json_bytes(payload: dict[str, object]) -> bytes:
    """生成稳定、可直接认证的 UTF-8 JSON bytes。"""
    return (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    """用 O_EXCL 随机临时文件原子写入，避免固定 `.tmp` symlink。"""
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _safe_chmod(path, 0o600)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    """以 UTF-8 原子写 JSON，不输出绝对路径。"""
    _write_bytes_atomic(path, _json_bytes(payload))


def _write_authenticated_json(
    path: Path,
    auth_path: Path,
    payload: dict[str, object],
    passphrase_file: Path,
    *,
    purpose: str,
) -> None:
    """原子写明文 JSON，并用独立 sidecar 认证其精确 bytes。"""
    payload_bytes = _json_bytes(payload)
    salt = os.urandom(METADATA_MAC_SALT_BYTES)
    authentication: dict[str, object] = {
        "schema_version": AUTH_SCHEMA_VERSION,
        "purpose": purpose,
        "algorithm": "HMAC-SHA256",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": METADATA_MAC_ITERATIONS,
        "salt_hex": salt.hex(),
        "hmac_hex": _metadata_hmac(
            payload_bytes,
            passphrase_file,
            purpose=purpose,
            salt=salt,
        ),
    }
    _write_bytes_atomic(path, payload_bytes)
    _write_json_atomic(auth_path, authentication)


def _load_json_object(path: Path, label: str) -> tuple[dict[str, object], bytes]:
    """读取一个 UTF-8 JSON object，同时保留认证所需原始 bytes。"""
    try:
        payload = path.read_bytes()
        raw = cast(object, json.loads(payload.decode("utf-8")))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError(f"无法读取{label}") from exc
    if not isinstance(raw, dict) or not all(isinstance(key, str) for key in raw):
        raise BackupError(f"{label}不是 JSON object")
    return cast(dict[str, object], raw), payload


def _load_authenticated_json(
    backup_dir: Path,
    *,
    data_name: str,
    auth_name: str,
    purpose: str,
    passphrase_file: Path,
    schema_version: int,
) -> tuple[dict[str, object], bytes]:
    """先验证固定 sidecar，再返回可信的明文 JSON。"""
    data_path = _backup_member(backup_dir, data_name, data_name)
    auth_path = _backup_member(backup_dir, auth_name, auth_name)
    authentication, _ = _load_json_object(auth_path, auth_name)
    if authentication.get("schema_version") != AUTH_SCHEMA_VERSION:
        raise BackupError(f"{auth_name} schema 不受支持")
    expected_literals = {
        "purpose": purpose,
        "algorithm": "HMAC-SHA256",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": METADATA_MAC_ITERATIONS,
    }
    for field, expected in expected_literals.items():
        if authentication.get(field) != expected:
            raise BackupError(f"{auth_name} 的 {field} 不受支持")
    salt_hex = _string(authentication.get("salt_hex"), f"{auth_name}.salt_hex")
    expected_hmac = _string(
        authentication.get("hmac_hex"),
        f"{auth_name}.hmac_hex",
    )
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError as exc:
        raise BackupError(f"{auth_name} salt 格式非法") from exc
    if len(salt) != METADATA_MAC_SALT_BYTES:
        raise BackupError(f"{auth_name} salt 长度非法")
    try:
        payload_bytes = data_path.read_bytes()
    except OSError as exc:
        raise BackupError(f"无法读取{data_name}") from exc
    actual_hmac = _metadata_hmac(
        payload_bytes,
        passphrase_file,
        purpose=purpose,
        salt=salt,
    )
    if not hmac.compare_digest(actual_hmac, expected_hmac):
        raise BackupError(f"{data_name} HMAC 认证失败")
    try:
        raw_payload = cast(
            object,
            json.loads(payload_bytes.decode("utf-8")),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError(f"无法读取{data_name}") from exc
    if not isinstance(raw_payload, dict) or not all(
        isinstance(key, str) for key in raw_payload
    ):
        raise BackupError(f"{data_name}不是 JSON object")
    payload = cast(dict[str, object], raw_payload)
    if payload.get("schema_version") != schema_version:
        raise BackupError(f"{data_name} schema 不受支持")
    return payload, payload_bytes


def _load_manifest(
    backup_dir: Path,
    passphrase_file: Path,
) -> tuple[dict[str, object], bytes]:
    """认证并读取 manifest。"""
    return _load_authenticated_json(
        backup_dir,
        data_name=MANIFEST_NAME,
        auth_name=MANIFEST_AUTH_NAME,
        purpose="manifest",
        passphrase_file=passphrase_file,
        schema_version=MANIFEST_SCHEMA_VERSION,
    )


def _object_dict(value: object, label: str) -> dict[str, object]:
    """把 JSON 对象收窄为带字符串 key 的 dict。"""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise BackupError(f"manifest 字段不是对象: {label}")
    return cast(dict[str, object], value)


def _object_list(value: object, label: str) -> list[object]:
    """把 JSON 数组收窄。"""
    if not isinstance(value, list):
        raise BackupError(f"manifest 字段不是数组: {label}")
    return cast(list[object], value)


def _string(value: object, label: str) -> str:
    """读取必需字符串字段。"""
    if not isinstance(value, str) or not value:
        raise BackupError(f"manifest 字段不是非空字符串: {label}")
    return value


def _integer(value: object, label: str) -> int:
    """读取非负整数字段。"""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise BackupError(f"manifest 字段不是非负整数: {label}")
    return value


def _boolean(value: object, label: str) -> bool:
    """读取必需布尔字段。"""
    if not isinstance(value, bool):
        raise BackupError(f"manifest 字段不是布尔值: {label}")
    return value


def _object_id(value: object, label: str) -> str:
    """读取 SHA-1/SHA-256 Git object id。"""
    object_id = _string(value, label)
    if len(object_id) not in {40, 64} or any(
        character not in "0123456789abcdef" for character in object_id
    ):
        raise BackupError(f"manifest Git object id 非法: {label}")
    return object_id


def _full_ref(value: object, label: str) -> str:
    """读取不会进入 Git option 位置的完整 ref 名。"""
    ref = _string(value, label)
    if not ref.startswith("refs/") or any(
        ord(character) < 32 or ord(character) == 127 for character in ref
    ):
        raise BackupError(f"manifest Git ref 非法: {label}")
    return ref


def _backup_member(backup_dir: Path, raw: object, label: str) -> Path:
    """将相对文件名解析到备份根，并拒绝任一层 symlink/特殊文件。"""
    value = _string(raw, label)
    relative = _canonical_relative_path(value, label)
    root = backup_dir.resolve()
    if _path_has_symlink(root, relative):
        raise BackupError(f"备份成员路径不得经过符号链接: {label}")
    lexical = root.joinpath(*relative.parts)
    try:
        member_stat = lexical.stat(follow_symlinks=False)
    except FileNotFoundError as exc:
        raise BackupError(f"备份成员不存在: {label}") from exc
    if not stat.S_ISREG(member_stat.st_mode):
        raise BackupError(f"备份成员不是普通文件: {label}")
    resolved = lexical.resolve()
    if not resolved.is_relative_to(root):
        raise BackupError(f"manifest 路径越界: {label}")
    return lexical


def _symbolic_ref_records(value: object) -> list[dict[str, str]]:
    """读取、去重并校验 manifest 的 symbolic refs。"""
    raw_records = _object_list(value, "source.symbolic_refs")
    records: list[dict[str, str]] = []
    names: set[str] = set()
    for index, raw_record in enumerate(raw_records):
        record = _object_dict(raw_record, f"source.symbolic_refs[{index}]")
        name = _full_ref(record.get("name"), f"source.symbolic_refs[{index}].name")
        target = _full_ref(
            record.get("target"),
            f"source.symbolic_refs[{index}].target",
        )
        if name in names:
            raise BackupError(f"manifest symbolic ref 重复: {name}")
        names.add(name)
        records.append({"name": name, "target": target})
    return sorted(records, key=lambda record: record["name"])


def _validate_existing_verification(
    backup: Path,
    passphrase: Path,
    manifest_sha256: str,
) -> None:
    """复验前先确认上一次审计记录未被篡改或替换。"""
    verification, _ = _load_authenticated_json(
        backup,
        data_name=VERIFICATION_NAME,
        auth_name=VERIFICATION_AUTH_NAME,
        purpose="verification",
        passphrase_file=passphrase,
        schema_version=VERIFICATION_SCHEMA_VERSION,
    )
    if (
        _string(
            verification.get("manifest_sha256"),
            "verification.manifest_sha256",
        )
        != manifest_sha256
    ):
        raise BackupError("verification.json 未绑定当前 manifest.json")
    true_fields = (
        "manifest_authenticated",
        "verification_record_authenticated",
        "bundle_ciphertext_verified",
        "bundle_restore_verified",
        "git_fsck_verified",
        "evidence_ciphertext_verified",
        "evidence_tree_verified",
    )
    for field in true_fields:
        if not _boolean(verification.get(field), f"verification.{field}"):
            raise BackupError(f"既有 verification 未通过: {field}")
    if _boolean(
        verification.get("remote_ci_verified"),
        "verification.remote_ci_verified",
    ):
        raise BackupError("离线 verification 不得声明远端 CI 已通过")


def _verify_backup(
    *,
    backup_dir: Path,
    restore_root: Path,
    passphrase_file: Path,
    require_existing_verification: bool,
) -> dict[str, object]:
    """复验认证元数据、密文、Git refs 与 benchmark 证据树。"""
    backup = backup_dir.expanduser().resolve()
    project = PROJECT_ROOT.resolve()
    if not backup.is_dir():
        raise BackupError("备份运行目录不存在")
    if _paths_overlap(backup, project):
        raise BackupError("备份运行目录必须位于仓库之外")
    restore = _validate_external_directory(
        restore_root,
        PROJECT_ROOT,
        "临时恢复根",
    )
    _validate_disjoint_directories(
        backup,
        restore,
        first_label="备份运行目录",
        second_label="临时恢复根",
    )
    passphrase = _validate_passphrase_file(
        passphrase_file,
        repo_root=PROJECT_ROOT,
        backup_root=backup.parent,
    )
    manifest, manifest_bytes = _load_manifest(backup, passphrase)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    if require_existing_verification:
        _validate_existing_verification(
            backup,
            passphrase,
            manifest_sha256,
        )
    elif (backup / VERIFICATION_NAME).exists() or (
        backup / VERIFICATION_AUTH_NAME
    ).exists():
        raise BackupError("首次恢复演练前不应存在 verification 审计记录")

    source = _object_dict(manifest.get("source"), "source")
    bundle = _object_dict(manifest.get("bundle"), "bundle")
    evidence = _object_dict(manifest.get("evidence"), "evidence")
    policy = _object_dict(manifest.get("policy"), "policy")
    for field in (
        "public_remote_upload_allowed",
        "third_party_drive_upload_allowed",
        "remote_ci_verified",
    ):
        if _boolean(policy.get(field), f"policy.{field}"):
            raise BackupError(f"离线备份 policy 不得启用: {field}")
    working_tree_clean = _boolean(
        source.get("working_tree_clean"),
        "source.working_tree_clean",
    )
    working_tree_change_count = _integer(
        source.get("working_tree_change_count"),
        "source.working_tree_change_count",
    )
    if working_tree_clean != (working_tree_change_count == 0):
        raise BackupError("manifest 工作树状态与变更计数矛盾")
    if _boolean(
        source.get("working_tree_contents_in_bundle"),
        "source.working_tree_contents_in_bundle",
    ):
        raise BackupError("git bundle 不得声明包含工作树内容")

    source_head = _object_id(source.get("head"), "source.head")
    branch = _string(source.get("branch"), "source.branch")
    head_symbolic_ref = _full_ref(
        source.get("head_symbolic_ref"),
        "source.head_symbolic_ref",
    )
    if head_symbolic_ref != f"refs/heads/{branch}":
        raise BackupError("manifest branch 与 HEAD symbolic ref 不一致")
    symbolic_refs = _symbolic_ref_records(source.get("symbolic_refs"))

    encrypted_bundle = _backup_member(
        backup,
        bundle.get("ciphertext_file"),
        "bundle.ciphertext_file",
    )
    if encrypted_bundle.stat().st_size != _integer(
        bundle.get("ciphertext_size"),
        "bundle.ciphertext_size",
    ):
        raise BackupError("source.bundle.enc 密文长度不一致")
    if _sha256_file(encrypted_bundle) != _string(
        bundle.get("ciphertext_sha256"),
        "bundle.ciphertext_sha256",
    ):
        raise BackupError("source.bundle.enc 密文 SHA-256 不一致")

    snapshots = _object_list(
        manifest.get("structured_snapshots"),
        "structured_snapshots",
    )
    if not snapshots:
        raise BackupError("manifest 没有结构化 snapshot")
    snapshot_records: list[tuple[str, str, Path, int, str]] = []
    source_paths: set[str] = set()
    backup_paths: set[str] = set()
    for index, raw_record in enumerate(snapshots):
        label = f"structured_snapshots[{index}]"
        record = _object_dict(raw_record, label)
        source_path = _canonical_relative_path(
            _string(record.get("source_path"), f"{label}.source_path"),
            f"{label}.source_path",
        )
        if (
            source_path.parts[:2] != ("benchmarks", "w0")
            or len(
                source_path.parts,
            )
            < 3
        ):
            raise BackupError("结构化 snapshot source_path 越界")
        expected_backup_path = (
            SNAPSHOT_ROOT / source_path.relative_to(PurePosixPath("benchmarks/w0"))
        ).as_posix()
        backup_path = _string(record.get("backup_path"), f"{label}.backup_path")
        if backup_path != expected_backup_path:
            raise BackupError("结构化 snapshot source/backup 路径不匹配")
        if source_path.as_posix() in source_paths or backup_path in backup_paths:
            raise BackupError("结构化 snapshot 路径重复")
        source_paths.add(source_path.as_posix())
        backup_paths.add(backup_path)
        snapshot = _backup_member(backup, backup_path, f"{label}.backup_path")
        size = _integer(record.get("size"), f"{label}.size")
        sha256 = _string(record.get("sha256"), f"{label}.sha256")
        git_blob = _object_id(record.get("git_blob"), f"{label}.git_blob")
        if snapshot.stat().st_size != size:
            raise BackupError("结构化 snapshot 长度不一致")
        if _sha256_file(snapshot) != sha256:
            raise BackupError("结构化 snapshot SHA-256 不一致")
        snapshot_records.append(
            (source_path.as_posix(), git_blob, snapshot, size, sha256),
        )

    with tempfile.TemporaryDirectory(
        prefix="docrestore-offline-restore-",
        dir=restore,
    ) as temporary_name:
        temporary = Path(temporary_name)
        plain_bundle = temporary / "source.bundle"
        if not hmac.compare_digest(
            _ciphertext_hmac(encrypted_bundle, passphrase),
            _string(bundle.get("ciphertext_hmac"), "bundle.ciphertext_hmac"),
        ):
            raise BackupError("source.bundle.enc 密文 HMAC 不一致")
        _decrypt_file(encrypted_bundle, plain_bundle, passphrase)
        if plain_bundle.stat().st_size != _integer(
            bundle.get("plaintext_size"),
            "bundle.plaintext_size",
        ):
            raise BackupError("解密后的 bundle 长度不一致")
        if _sha256_file(plain_bundle) != _string(
            bundle.get("plaintext_sha256"),
            "bundle.plaintext_sha256",
        ):
            raise BackupError("解密后的 bundle SHA-256 不一致")

        git = _require_tool("git")
        recovered = temporary / "recovered.git"
        _run((git, "init", "--bare", str(recovered)), cwd=temporary)
        _run(
            (git, "-C", str(recovered), "bundle", "verify", str(plain_bundle)),
            cwd=temporary,
        )
        _run(
            (
                git,
                "-C",
                str(recovered),
                "fetch",
                str(plain_bundle),
                "+refs/*:refs/*",
            ),
            cwd=temporary,
        )
        for symbolic_record in symbolic_refs:
            _run(
                (git, "check-ref-format", symbolic_record["name"]),
                cwd=temporary,
            )
            _run(
                (git, "check-ref-format", symbolic_record["target"]),
                cwd=temporary,
            )
            _run(
                (
                    git,
                    "-C",
                    str(recovered),
                    "symbolic-ref",
                    symbolic_record["name"],
                    symbolic_record["target"],
                ),
                cwd=temporary,
            )
        _run(
            (
                git,
                "-C",
                str(recovered),
                "symbolic-ref",
                "HEAD",
                head_symbolic_ref,
            ),
            cwd=temporary,
        )
        restored_head_symbolic_ref = _run(
            (git, "-C", str(recovered), "symbolic-ref", "HEAD"),
            cwd=temporary,
        ).stdout.strip()
        if restored_head_symbolic_ref != head_symbolic_ref:
            raise BackupError("恢复后的 HEAD symbolic ref 不一致")
        restored_symbolic_refs = _source_symbolic_refs(recovered)
        if restored_symbolic_refs != symbolic_refs:
            raise BackupError("恢复后的 symbolic ref 清单不一致")

        _run(
            (git, "-C", str(recovered), "fsck", "--full"),
            cwd=temporary,
        )
        restored_refs, restored_refs_sha256 = _source_refs(recovered)
        if len(restored_refs) != _integer(
            source.get("ref_count"),
            "source.ref_count",
        ):
            raise BackupError("恢复后的 ref 数量不一致")
        if restored_refs_sha256 != _string(
            source.get("refs_sha256"),
            "source.refs_sha256",
        ):
            raise BackupError("恢复后的 ref/object-id 清单不一致")

        restored_head = _git(recovered, "rev-parse", "HEAD").strip()
        if restored_head != source_head:
            raise BackupError("恢复后的 HEAD 不一致")
        restored_commit_count = int(
            _git(recovered, "rev-list", "--all", "--count").strip(),
        )
        if restored_commit_count != _integer(
            source.get("commit_count"),
            "source.commit_count",
        ):
            raise BackupError("恢复后的 commit 数量不一致")

        for (
            snapshot_source_path,
            git_blob,
            _snapshot,
            size,
            sha256,
        ) in snapshot_records:
            restored_blob = _git(
                recovered,
                "rev-parse",
                f"{source_head}:{snapshot_source_path}",
            ).strip()
            if restored_blob != git_blob:
                raise BackupError("结构化 snapshot 的 HEAD blob 不一致")
            blob = _git_bytes(recovered, "cat-file", "blob", git_blob)
            if len(blob) != size or hashlib.sha256(blob).hexdigest() != sha256:
                raise BackupError("结构化 snapshot 与恢复 Git blob 不一致")

    evidence_ciphertext = _backup_member(
        backup,
        evidence.get("ciphertext_file"),
        "evidence.ciphertext_file",
    )
    if evidence_ciphertext.stat().st_size != _integer(
        evidence.get("ciphertext_size"),
        "evidence.ciphertext_size",
    ):
        raise BackupError("benchmark 证据密文长度不一致")
    if _sha256_file(evidence_ciphertext) != _string(
        evidence.get("ciphertext_sha256"),
        "evidence.ciphertext_sha256",
    ):
        raise BackupError("benchmark 证据密文 SHA-256 不一致")
    if not hmac.compare_digest(
        _ciphertext_hmac(evidence_ciphertext, passphrase),
        _string(
            evidence.get("ciphertext_hmac"),
            "evidence.ciphertext_hmac",
        ),
    ):
        raise BackupError("benchmark 证据密文 HMAC 不一致")
    restored_evidence = _digest_decrypted_evidence(
        evidence_ciphertext,
        passphrase,
    )
    if restored_evidence.file_count != _integer(
        evidence.get("file_count"),
        "evidence.file_count",
    ):
        raise BackupError("恢复后的 benchmark 证据文件数不一致")
    if restored_evidence.total_bytes != _integer(
        evidence.get("total_bytes"),
        "evidence.total_bytes",
    ):
        raise BackupError("恢复后的 benchmark 证据总字节数不一致")
    if restored_evidence.sha256 != _string(
        evidence.get("tree_sha256"),
        "evidence.tree_sha256",
    ):
        raise BackupError("恢复后的 benchmark 证据树摘要不一致")

    verification: dict[str, object] = {
        "schema_version": VERIFICATION_SCHEMA_VERSION,
        "verified_at_utc": datetime.now(UTC).isoformat(),
        "manifest_sha256": manifest_sha256,
        "manifest_authenticated": True,
        "verification_record_authenticated": True,
        "source_head": source_head,
        "branch": branch,
        "head_symbolic_ref": head_symbolic_ref,
        "ref_count": _integer(source.get("ref_count"), "source.ref_count"),
        "symbolic_ref_count": len(symbolic_refs),
        "commit_count": _integer(
            source.get("commit_count"),
            "source.commit_count",
        ),
        "bundle_ciphertext_verified": True,
        "bundle_restore_verified": True,
        "git_fsck_verified": True,
        "structured_snapshots_verified": len(snapshots),
        "evidence_ciphertext_verified": True,
        "evidence_tree_verified": True,
        "remote_ci_verified": False,
    }
    _write_authenticated_json(
        backup / VERIFICATION_NAME,
        backup / VERIFICATION_AUTH_NAME,
        verification,
        passphrase,
        purpose="verification",
    )
    return verification


def verify_backup(
    *,
    backup_dir: Path,
    restore_root: Path,
    passphrase_file: Path,
) -> dict[str, object]:
    """独立复验完整备份，并要求既有审计记录认证通过。"""
    return _verify_backup(
        backup_dir=backup_dir,
        restore_root=restore_root,
        passphrase_file=passphrase_file,
        require_existing_verification=True,
    )


def create_backup(
    *,
    repo_root: Path,
    destination: Path,
    restore_root: Path,
    passphrase_file: Path,
    extra_evidence_paths: Sequence[str] = (),
    allow_dirty: bool = False,
) -> Path:
    """创建密文备份并立即执行一次独立恢复演练。"""
    repository = repo_root.resolve()
    if not (repository / ".git").exists():
        raise BackupError("源目录不是 Git 工作树")
    backup_root = _validate_external_directory(
        destination,
        repository,
        "备份目标",
    )
    restore = _validate_external_directory(
        restore_root,
        repository,
        "临时恢复根",
    )
    _validate_disjoint_directories(
        backup_root,
        restore,
        first_label="备份目标",
        second_label="临时恢复根",
    )
    passphrase = _validate_passphrase_file(
        passphrase_file,
        repo_root=repository,
        backup_root=backup_root,
    )

    _git(repository, "fsck", "--full")
    dirty_lines = [
        line
        for line in _git(
            repository,
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
        ).splitlines()
        if line
    ]
    if dirty_lines and not allow_dirty:
        raise BackupError(
            "工作区存在未提交修改；提交后重试，或显式使用 --allow-dirty "
            "并另行保护这些修改",
        )

    head = _git(repository, "rev-parse", "HEAD").strip()
    head_symbolic_ref = _git(repository, "symbolic-ref", "HEAD").strip()
    if not head_symbolic_ref.startswith("refs/heads/"):
        raise BackupError("源仓 HEAD 必须指向本地分支")
    branch = head_symbolic_ref.removeprefix("refs/heads/")
    refs, refs_sha256 = _source_refs(repository)
    symbolic_refs = _source_symbolic_refs(repository)
    commit_count = int(_git(repository, "rev-list", "--all", "--count").strip())
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_name = f"docrestore-pro-{timestamp}-{head[:12]}"
    partial = backup_root / f".{run_name}.partial"
    final = backup_root / run_name
    if partial.exists() or final.exists():
        raise BackupError("同名备份运行目录已存在，请稍后重试")
    partial.mkdir(mode=0o700)
    _safe_chmod(partial, 0o700)

    try:
        snapshots = _copy_structured_snapshots(repository, partial, head)
        evidence_paths = [DEFAULT_EVIDENCE_PATH, *extra_evidence_paths]
        evidence_files = _collect_evidence_files(
            repository,
            evidence_paths,
        )
        evidence_target = partial / EVIDENCE_CIPHERTEXT_NAME
        evidence_digest = _encrypt_evidence_tar(
            evidence_files,
            evidence_target,
            passphrase,
        )

        with tempfile.TemporaryDirectory(
            prefix="docrestore-offline-create-",
            dir=restore,
        ) as temporary_name:
            plain_bundle = Path(temporary_name) / "source.bundle"
            git = _require_tool("git")
            _run(
                (git, "bundle", "create", str(plain_bundle), "--all"),
                cwd=repository,
            )
            _safe_chmod(plain_bundle, 0o600)
            _run(
                (git, "bundle", "verify", str(plain_bundle)),
                cwd=repository,
            )
            bundle_plaintext_sha256 = _sha256_file(plain_bundle)
            bundle_plaintext_size = plain_bundle.stat().st_size
            bundle_target = partial / BUNDLE_CIPHERTEXT_NAME
            _encrypt_file(plain_bundle, bundle_target, passphrase)

        manifest: dict[str, object] = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "classification": "private_internal_backup",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "source": {
                "repository": repository.name,
                "branch": branch,
                "head_symbolic_ref": head_symbolic_ref,
                "head": head,
                "ref_count": len(refs),
                "refs_sha256": refs_sha256,
                "symbolic_refs": symbolic_refs,
                "commit_count": commit_count,
                "working_tree_clean": not dirty_lines,
                "working_tree_change_count": len(dirty_lines),
                "working_tree_contents_in_bundle": False,
            },
            "bundle": {
                "ciphertext_file": BUNDLE_CIPHERTEXT_NAME,
                "ciphertext_size": bundle_target.stat().st_size,
                "ciphertext_sha256": _sha256_file(bundle_target),
                "ciphertext_hmac": _ciphertext_hmac(
                    bundle_target,
                    passphrase,
                ),
                "plaintext_size": bundle_plaintext_size,
                "plaintext_sha256": bundle_plaintext_sha256,
                "encryption": (
                    "OpenSSL AES-256-CBC PBKDF2-HMAC-SHA512 + Encrypt-then-HMAC-SHA256"
                ),
            },
            "structured_snapshots": snapshots,
            "evidence": {
                "ciphertext_file": EVIDENCE_CIPHERTEXT_NAME,
                "ciphertext_size": evidence_target.stat().st_size,
                "ciphertext_sha256": _sha256_file(evidence_target),
                "ciphertext_hmac": _ciphertext_hmac(
                    evidence_target,
                    passphrase,
                ),
                "file_count": evidence_digest.file_count,
                "total_bytes": evidence_digest.total_bytes,
                "tree_sha256": evidence_digest.sha256,
                "encryption": (
                    "OpenSSL AES-256-CBC PBKDF2-HMAC-SHA512 + Encrypt-then-HMAC-SHA256"
                ),
                "contains_ocr_or_input_content": True,
            },
            "policy": {
                "public_remote_upload_allowed": False,
                "third_party_drive_upload_allowed": False,
                "remote_ci_verified": False,
            },
        }
        _write_authenticated_json(
            partial / MANIFEST_NAME,
            partial / MANIFEST_AUTH_NAME,
            manifest,
            passphrase,
            purpose="manifest",
        )
        _verify_backup(
            backup_dir=partial,
            restore_root=restore,
            passphrase_file=passphrase,
            require_existing_verification=False,
        )
        os.replace(partial, final)
        return final
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise


def _build_parser() -> argparse.ArgumentParser:
    """构造 CLI。"""
    parser = argparse.ArgumentParser(
        description="创建或复验 DocRestore Pro 私有离线备份",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create", help="创建并立即恢复验证")
    create.add_argument("--destination", type=Path, required=True)
    create.add_argument("--restore-root", type=Path, required=True)
    create.add_argument("--passphrase-file", type=Path, required=True)
    create.add_argument(
        "--extra-evidence-path",
        action="append",
        default=[],
        help="额外纳入加密证据包的仓库相对文件/目录，可重复",
    )
    create.add_argument(
        "--allow-dirty",
        action="store_true",
        help="允许脏工作区；manifest 会明确 bundle 不含工作树修改",
    )

    verify = subparsers.add_parser("verify", help="独立复验既有备份")
    verify.add_argument("--backup-dir", type=Path, required=True)
    verify.add_argument("--restore-root", type=Path, required=True)
    verify.add_argument("--passphrase-file", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口。"""
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "create":
            backup_dir = create_backup(
                repo_root=PROJECT_ROOT,
                destination=cast(Path, args.destination),
                restore_root=cast(Path, args.restore_root),
                passphrase_file=cast(Path, args.passphrase_file),
                extra_evidence_paths=cast(
                    list[str],
                    args.extra_evidence_path,
                ),
                allow_dirty=cast(bool, args.allow_dirty),
            )
            print(f"离线备份及恢复演练通过: {backup_dir}")
            return 0

        verification = verify_backup(
            backup_dir=cast(Path, args.backup_dir),
            restore_root=cast(Path, args.restore_root),
            passphrase_file=cast(Path, args.passphrase_file),
        )
        print(
            "离线备份复验通过: "
            f"HEAD={verification['source_head']} "
            f"refs={verification['ref_count']} "
            f"commits={verification['commit_count']}",
        )
        return 0
    except (BackupError, OSError, ValueError) as exc:
        print(f"离线备份失败: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
