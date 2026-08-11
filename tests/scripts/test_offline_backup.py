# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""私有仓离线 bundle、密文证据与恢复演练测试。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import cast

import pytest

from scripts.offline_backup import (
    BUNDLE_CIPHERTEXT_NAME,
    EVIDENCE_CIPHERTEXT_NAME,
    MANIFEST_AUTH_NAME,
    VERIFICATION_AUTH_NAME,
    BackupError,
    create_backup,
    verify_backup,
)


def _git(repo: Path, *args: str) -> str:
    """运行测试 Git 仓命令。"""
    git = shutil.which("git")
    assert git is not None
    result = subprocess.run(  # noqa: S603
        [git, *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _make_repo(tmp_path: Path) -> Path:
    """建立含 branch/tag/remote ref、snapshot 和 ignored 证据的最小仓。"""
    repo = tmp_path / "source"
    repo.mkdir()
    _git(repo, "init", "-b", "dev")
    _git(repo, "config", "user.name", "DocRestore Test")
    _git(repo, "config", "user.email", "test@example.invalid")

    (repo / ".gitignore").write_text("/output/\n/test_images/private/\n")
    snapshot_dir = repo / "benchmarks" / "w0"
    snapshot_dir.mkdir(parents=True)
    (snapshot_dir / "snapshot.yaml").write_text(
        "schema_version: 1\nstatus: test\n",
    )
    (repo / "tracked.txt").write_text("tracked\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    _git(repo, "tag", "v-test")
    _git(repo, "branch", "feature/test")
    head = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "update-ref", "refs/remotes/origin/dev", head)
    _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/dev")

    evidence = repo / "output" / "bench" / "run"
    evidence.mkdir(parents=True)
    (evidence / "summary.json").write_text('{"ok": true}\n')
    private_input = repo / "test_images" / "private" / "page.png"
    private_input.parent.mkdir(parents=True)
    private_input.write_bytes(b"private benchmark input")
    return repo


def _make_passphrase(tmp_path: Path, *, mode: int = 0o600) -> Path:
    """创建不会写入仓库的测试口令。"""
    path = tmp_path / "recovery.passphrase"
    path.write_text("unit-test-passphrase\n")
    path.chmod(mode)
    return path


@pytest.mark.skipif(shutil.which("openssl") is None, reason="需要 openssl")
def test_create_and_verify_round_trip(tmp_path: Path) -> None:
    """全部 refs、结构化 snapshot、raw 和额外输入必须可独立恢复。"""
    repo = _make_repo(tmp_path)
    destination = tmp_path / "backup-device"
    restore_root = tmp_path / "restore"
    passphrase = _make_passphrase(tmp_path)

    backup_dir = create_backup(
        repo_root=repo,
        destination=destination,
        restore_root=restore_root,
        passphrase_file=passphrase,
        extra_evidence_paths=["test_images/private/page.png"],
    )

    assert (backup_dir / BUNDLE_CIPHERTEXT_NAME).is_file()
    assert (backup_dir / EVIDENCE_CIPHERTEXT_NAME).is_file()
    assert (backup_dir / MANIFEST_AUTH_NAME).is_file()
    assert (backup_dir / VERIFICATION_AUTH_NAME).is_file()
    assert not (backup_dir / "source.bundle").exists()
    manifest = cast(
        dict[str, object],
        json.loads((backup_dir / "manifest.json").read_text()),
    )
    source = cast(dict[str, object], manifest["source"])
    assert source["head"] == _git(repo, "rev-parse", "HEAD").strip()
    assert source["working_tree_clean"] is True
    assert source["working_tree_contents_in_bundle"] is False
    manifest_text = json.dumps(manifest)
    assert str(repo) not in manifest_text
    assert str(destination) not in manifest_text
    assert str(passphrase) not in manifest_text

    verification = verify_backup(
        backup_dir=backup_dir,
        restore_root=restore_root,
        passphrase_file=passphrase,
    )
    assert verification["bundle_restore_verified"] is True
    assert verification["evidence_tree_verified"] is True
    assert verification["ref_count"] == 5
    assert verification["symbolic_ref_count"] == 1


@pytest.mark.skipif(shutil.which("openssl") is None, reason="需要 openssl")
def test_dirty_worktree_requires_explicit_opt_in(tmp_path: Path) -> None:
    """显式允许脏树时，明文 snapshot 仍只能来自 HEAD blob。"""
    repo = _make_repo(tmp_path)
    (repo / "tracked.txt").write_text("changed\n")
    snapshot = repo / "benchmarks" / "w0" / "snapshot.yaml"
    committed_snapshot = snapshot.read_bytes()
    snapshot.write_text("uncommitted_secret: true\n")
    passphrase = _make_passphrase(tmp_path)

    with pytest.raises(BackupError, match="工作区存在未提交修改"):
        create_backup(
            repo_root=repo,
            destination=tmp_path / "backup-device",
            restore_root=tmp_path / "restore",
            passphrase_file=passphrase,
        )

    backup_dir = create_backup(
        repo_root=repo,
        destination=tmp_path / "backup-device",
        restore_root=tmp_path / "restore",
        passphrase_file=passphrase,
        allow_dirty=True,
    )
    assert (
        backup_dir / "structured-snapshots" / "snapshot.yaml"
    ).read_bytes() == committed_snapshot
    manifest = cast(
        dict[str, object],
        json.loads((backup_dir / "manifest.json").read_text()),
    )
    source = cast(dict[str, object], manifest["source"])
    assert source["working_tree_clean"] is False
    assert cast(int, source["working_tree_change_count"]) >= 2


@pytest.mark.skipif(shutil.which("openssl") is None, reason="需要 openssl")
def test_tampered_manifest_and_matching_snapshot_hash_are_rejected(
    tmp_path: Path,
) -> None:
    """攻击者不能连同明文 snapshot 摘要一起篡改审计事实。"""
    repo = _make_repo(tmp_path)
    passphrase = _make_passphrase(tmp_path)
    restore_root = tmp_path / "restore"
    backup_dir = create_backup(
        repo_root=repo,
        destination=tmp_path / "backup-device",
        restore_root=restore_root,
        passphrase_file=passphrase,
    )

    snapshot = backup_dir / "structured-snapshots" / "snapshot.yaml"
    replacement = b"tampered: accepted-before-auth\n"
    snapshot.write_bytes(replacement)
    manifest_path = backup_dir / "manifest.json"
    manifest = cast(
        dict[str, object],
        json.loads(manifest_path.read_text()),
    )
    source = cast(dict[str, object], manifest["source"])
    policy = cast(dict[str, object], manifest["policy"])
    records = cast(list[object], manifest["structured_snapshots"])
    record = cast(dict[str, object], records[0])
    source["working_tree_clean"] = False
    source["working_tree_change_count"] = 1
    policy["remote_ci_verified"] = True
    record["size"] = len(replacement)
    record["sha256"] = hashlib.sha256(replacement).hexdigest()
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    )

    with pytest.raises(BackupError, match="manifest.json HMAC 认证失败"):
        verify_backup(
            backup_dir=backup_dir,
            restore_root=restore_root,
            passphrase_file=passphrase,
        )


@pytest.mark.skipif(shutil.which("openssl") is None, reason="需要 openssl")
def test_tampered_verification_is_rejected(tmp_path: Path) -> None:
    """既有 verification 不能被改成远端 CI 已通过后再静默覆盖。"""
    repo = _make_repo(tmp_path)
    passphrase = _make_passphrase(tmp_path)
    restore_root = tmp_path / "restore"
    backup_dir = create_backup(
        repo_root=repo,
        destination=tmp_path / "backup-device",
        restore_root=restore_root,
        passphrase_file=passphrase,
    )
    verification_path = backup_dir / "verification.json"
    verification = cast(
        dict[str, object],
        json.loads(verification_path.read_text()),
    )
    verification["remote_ci_verified"] = True
    verification_path.write_text(
        json.dumps(verification, indent=2, sort_keys=True) + "\n",
    )

    with pytest.raises(BackupError, match="verification.json HMAC 认证失败"):
        verify_backup(
            backup_dir=backup_dir,
            restore_root=restore_root,
            passphrase_file=passphrase,
        )


@pytest.mark.skipif(shutil.which("openssl") is None, reason="需要 openssl")
def test_verification_atomic_write_ignores_fixed_tmp_symlink(
    tmp_path: Path,
) -> None:
    """恶意备份中的旧固定临时名不能覆盖仓外文件。"""
    repo = _make_repo(tmp_path)
    passphrase = _make_passphrase(tmp_path)
    restore_root = tmp_path / "restore"
    backup_dir = create_backup(
        repo_root=repo,
        destination=tmp_path / "backup-device",
        restore_root=restore_root,
        passphrase_file=passphrase,
    )
    victim = tmp_path / "victim.txt"
    victim.write_text("do not overwrite\n")
    (backup_dir / ".verification.json.tmp").symlink_to(victim)

    verify_backup(
        backup_dir=backup_dir,
        restore_root=restore_root,
        passphrase_file=passphrase,
    )
    assert victim.read_text() == "do not overwrite\n"


@pytest.mark.parametrize(
    ("destination_parts", "restore_parts"),
    [
        (("shared",), ("shared",)),
        (("shared",), ("shared", "restore")),
        (("shared", "destination"), ("shared",)),
    ],
)
def test_rejects_overlapping_destination_and_restore_root(
    tmp_path: Path,
    destination_parts: tuple[str, ...],
    restore_parts: tuple[str, ...],
) -> None:
    """密文根与临时明文根不得相同或互相包含。"""
    repo = _make_repo(tmp_path)
    passphrase = _make_passphrase(tmp_path)

    with pytest.raises(BackupError, match="不得相同或相互嵌套"):
        create_backup(
            repo_root=repo,
            destination=tmp_path.joinpath(*destination_parts),
            restore_root=tmp_path.joinpath(*restore_parts),
            passphrase_file=passphrase,
        )


def test_rejects_destination_inside_repository(tmp_path: Path) -> None:
    """密文目标不能落回仓库树。"""
    repo = _make_repo(tmp_path)
    passphrase = _make_passphrase(tmp_path)

    with pytest.raises(BackupError, match="备份目标必须位于仓库之外"):
        create_backup(
            repo_root=repo,
            destination=repo / "backup",
            restore_root=tmp_path / "restore",
            passphrase_file=passphrase,
        )


def test_rejects_group_readable_passphrase(tmp_path: Path) -> None:
    """口令权限过宽必须 fail-loud。"""
    repo = _make_repo(tmp_path)
    passphrase = _make_passphrase(tmp_path, mode=0o640)
    assert os.stat(passphrase).st_mode & 0o040

    with pytest.raises(BackupError, match="权限过宽"):
        create_backup(
            repo_root=repo,
            destination=tmp_path / "backup-device",
            restore_root=tmp_path / "restore",
            passphrase_file=passphrase,
        )


def test_rejects_evidence_path_traversal(tmp_path: Path) -> None:
    """额外证据 allowlist 不允许逃出仓库。"""
    repo = _make_repo(tmp_path)
    passphrase = _make_passphrase(tmp_path)

    with pytest.raises(BackupError, match="非法证据路径"):
        create_backup(
            repo_root=repo,
            destination=tmp_path / "backup-device",
            restore_root=tmp_path / "restore",
            passphrase_file=passphrase,
            extra_evidence_paths=["../outside"],
        )
