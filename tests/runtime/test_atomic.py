# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""Linux no-replace 原子文件发布回归。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
import errno
import os
from pathlib import Path
import stat
import sys
import threading

import pytest

from docrestore.runtime import _atomic as atomic_module
from docrestore.runtime._atomic import write_bytes_noreplace


def test_rename_noreplace_uses_exact_linux_ffi_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """锁定单次 RENAME_NOREPLACE syscall，禁止退化为 TOCTOU 组合。"""

    class FakeRenameAt2:
        def __init__(self) -> None:
            self.argtypes: list[object] | None = None
            self.restype: object = None
            self.result = 0
            self.calls: list[tuple[object, ...]] = []

        def __call__(self, *args: object) -> int:
            self.calls.append(args)
            return self.result

    class FakeLibC:
        def __init__(self, renameat2: FakeRenameAt2) -> None:
            self.renameat2 = renameat2

    fake_renameat2 = FakeRenameAt2()
    libc_calls: list[tuple[object, bool]] = []

    def load_libc(name: object, *, use_errno: bool) -> FakeLibC:
        libc_calls.append((name, use_errno))
        return FakeLibC(fake_renameat2)

    monkeypatch.setattr(ctypes, "CDLL", load_libc)
    source = tmp_path / "source.tmp"
    target = tmp_path / "target.json"

    atomic_module.rename_noreplace(source, target)

    assert libc_calls == [(None, True)]
    assert fake_renameat2.argtypes == [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    assert fake_renameat2.restype is ctypes.c_int
    assert fake_renameat2.calls == [
        (-100, os.fsencode(source), -100, os.fsencode(target), 1),
    ]

    fake_renameat2.result = -1
    monkeypatch.setattr(ctypes, "get_errno", lambda: errno.EEXIST)
    with pytest.raises(FileExistsError):
        atomic_module.rename_noreplace(source, target)


def test_write_noreplace_fails_before_temp_creation_off_linux(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Linux-only 原语在其他平台必须先失败关闭，不留临时文件。"""
    target = tmp_path / "result.json"

    with monkeypatch.context() as patcher:
        patcher.setattr(sys, "platform", "win32")
        with pytest.raises(OSError, match="仅支持 Linux") as caught:
            write_bytes_noreplace(target, b"payload\n")

    assert caught.value.errno == errno.ENOSYS
    assert not target.exists()
    assert not tuple(tmp_path.iterdir())


def test_write_bytes_noreplace_preserves_existing_target(tmp_path: Path) -> None:
    """既有 target 必须保持原 inode 内容，不能被检查后覆盖。"""
    target = tmp_path / "result.json"
    target.write_bytes(b"winner\n")

    with pytest.raises(FileExistsError):
        write_bytes_noreplace(target, b"loser\n")

    assert target.read_bytes() == b"winner\n"
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_successful_publish_has_no_postcommit_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功 rename 已消费临时名，不能再执行会令成功变失败的 cleanup。"""
    target = tmp_path / "result.json"

    def reject_unlink(_path: Path, missing_ok: bool = False) -> None:
        del missing_ok
        raise OSError("postcommit unlink must not run")

    monkeypatch.setattr(Path, "unlink", reject_unlink)

    write_bytes_noreplace(target, b"payload\n")

    assert target.read_bytes() == b"payload\n"
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_successful_publish_applies_requested_mode_and_mtime(tmp_path: Path) -> None:
    """发布后的普通文件必须保留发布前已同步的元数据。"""
    target = tmp_path / "result.json"
    mtime = 1_700_000_000

    write_bytes_noreplace(target, b"payload\n", mode=0o640, mtime=mtime)

    target_stat = target.stat()
    assert stat.S_IMODE(target_stat.st_mode) == 0o640
    assert target_stat.st_mtime_ns == mtime * 1_000_000_000


def test_concurrent_noreplace_publish_has_one_complete_winner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两个并发发布者只能有一个完整胜者，失败方不得覆盖。"""
    target = tmp_path / "result.json"
    payloads = (b"first\n", b"second\n")
    barrier = threading.Barrier(len(payloads))
    original_rename_noreplace = atomic_module.rename_noreplace

    def synchronized_rename(source: Path, destination: Path) -> None:
        barrier.wait(timeout=5)
        original_rename_noreplace(source, destination)

    monkeypatch.setattr(atomic_module, "rename_noreplace", synchronized_rename)

    def publish(payload: bytes) -> bool:
        try:
            write_bytes_noreplace(target, payload)
        except FileExistsError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(publish, payloads))

    assert sorted(results) == [False, True]
    assert target.read_bytes() in payloads
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_publish_failure_surfaces_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """普通发布失败后清理再失败时，不得只报 target 冲突。"""
    target = tmp_path / "result.json"
    target.write_bytes(b"winner\n")
    original_unlink = Path.unlink

    def fail_temporary_unlink(path: Path, missing_ok: bool = False) -> None:
        del missing_ok
        if path.name.startswith(f".{target.name}.tmp-"):
            raise OSError("fixture cleanup failure")
        original_unlink(path)

    monkeypatch.setattr(Path, "unlink", fail_temporary_unlink)

    with pytest.raises(OSError, match="fixture cleanup failure") as caught:
        write_bytes_noreplace(target, b"loser\n")

    assert isinstance(caught.value.__cause__, FileExistsError)
    assert target.read_bytes() == b"winner\n"
    residues = tuple(tmp_path.glob(f".{target.name}.tmp-*"))
    assert len(residues) == 1
    original_unlink(residues[0])


def test_cleanup_prioritizes_control_flow_over_later_unlink_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """close 中断不得被后发的普通 unlink 失败覆盖。"""
    target = tmp_path / "result.json"
    close_interruption = KeyboardInterrupt()
    captured_descriptor: int | None = None
    original_close = os.close
    original_unlink = Path.unlink

    def fail_write(_descriptor: int, _payload: object) -> int:
        raise OSError("fixture write failure")

    def interrupt_close(descriptor: int) -> None:
        nonlocal captured_descriptor
        captured_descriptor = descriptor
        raise close_interruption

    def fail_unlink(_path: Path, missing_ok: bool = False) -> None:
        del missing_ok
        raise OSError("fixture unlink failure")

    with monkeypatch.context() as patcher:
        patcher.setattr(os, "write", fail_write)
        patcher.setattr(os, "close", interrupt_close)
        patcher.setattr(Path, "unlink", fail_unlink)
        with pytest.raises(KeyboardInterrupt) as caught:
            write_bytes_noreplace(target, b"payload\n")

    assert caught.value is close_interruption
    assert isinstance(caught.value.__cause__, OSError)
    assert caught.value.__notes__ == [
        "原子写入 descriptor close 终态未知，未执行不安全重试",
        "原子写入的另一项临时资源清理也失败",
    ]
    assert captured_descriptor is not None
    original_close(captured_descriptor)
    residues = tuple(tmp_path.glob(f".{target.name}.tmp-*"))
    assert len(residues) == 1
    original_unlink(residues[0])


def test_explicit_close_interrupt_never_closes_reused_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """close 完成后同号同 inode 被复用时，绝不条件重试误关新 owner。"""
    target = tmp_path / "result.json"
    interruption = KeyboardInterrupt()
    original_close = os.close
    replacement_descriptor: int | None = None
    close_calls = 0

    def close_reopen_same_inode_then_interrupt(descriptor: int) -> None:
        nonlocal close_calls, replacement_descriptor
        close_calls += 1
        source = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        original_close(descriptor)
        replacement_descriptor = os.open(source, os.O_RDONLY)
        assert replacement_descriptor == descriptor
        raise interruption

    with monkeypatch.context() as patcher:
        patcher.setattr(os, "close", close_reopen_same_inode_then_interrupt)
        with pytest.raises(KeyboardInterrupt) as caught:
            write_bytes_noreplace(target, b"payload\n")

    assert caught.value is interruption
    assert caught.value.__notes__ == [
        "原子写入 descriptor close 终态未知，未执行不安全重试",
    ]
    assert close_calls == 1
    assert replacement_descriptor is not None
    os.fstat(replacement_descriptor)
    original_close(replacement_descriptor)
    assert not target.exists()
    assert not tuple(tmp_path.glob(f".{target.name}.tmp-*"))


def test_open_interrupt_unlinks_prerecorded_temporary_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """open 已创建但 FD 尚未登记时，中断仍不能留下具名临时文件。"""
    target = tmp_path / "result.json"
    interruption = KeyboardInterrupt()
    original_open = os.open
    original_close = os.close
    captured_descriptor: int | None = None

    def open_then_interrupt(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal captured_descriptor
        captured_descriptor = original_open(
            path,
            flags,
            mode,
            dir_fd=dir_fd,
        )
        raise interruption

    with monkeypatch.context() as patcher:
        patcher.setattr(os, "open", open_then_interrupt)
        with pytest.raises(KeyboardInterrupt) as caught:
            write_bytes_noreplace(target, b"payload\n")

    assert caught.value is interruption
    assert captured_descriptor is not None
    os.fstat(captured_descriptor)
    original_close(captured_descriptor)
    assert not target.exists()
    assert not tuple(tmp_path.iterdir())


def test_publish_interrupt_preserves_primary_when_cleanup_is_interrupted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清理阶段的二次 BaseException 不得改写原始中断。"""
    target = tmp_path / "result.json"

    class HostileInterrupt(KeyboardInterrupt):
        def add_note(self, note: str) -> None:
            del note
            raise SystemExit(99)

    interruption = HostileInterrupt()
    interruption.__dict__["__notes__"] = "corrupt"
    original_unlink = Path.unlink

    def interrupt_write(_descriptor: int, _payload: bytes) -> None:
        raise interruption

    def interrupt_cleanup(path: Path, missing_ok: bool = False) -> None:
        del path, missing_ok
        raise SystemExit(23)

    monkeypatch.setattr(atomic_module, "_write_all", interrupt_write)
    monkeypatch.setattr(Path, "unlink", interrupt_cleanup)

    with pytest.raises(HostileInterrupt) as caught:
        write_bytes_noreplace(target, b"payload\n")

    assert caught.value is interruption
    assert caught.value.__dict__["__notes__"] == "corrupt"
    residues = tuple(tmp_path.glob(f".{target.name}.tmp-*"))
    assert len(residues) == 1
    original_unlink(residues[0])


def test_noreplace_publish_interrupt_does_not_clean_unknown_path_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发布终态未知时保留原对象，且不按可能已复用的路径清理。"""
    target = tmp_path / "result.json"
    interruption = KeyboardInterrupt()
    original_unlink = Path.unlink

    def interrupt_publish(_source: Path, _target: Path) -> None:
        raise interruption

    monkeypatch.setattr(atomic_module, "rename_noreplace", interrupt_publish)

    with pytest.raises(KeyboardInterrupt) as caught:
        write_bytes_noreplace(target, b"payload\n")

    assert caught.value is interruption
    assert caught.value.__notes__ == [
        "原子发布终态未知，未按临时路径执行不安全清理",
    ]
    assert not target.exists()
    residues = tuple(tmp_path.glob(f".{target.name}.tmp-*"))
    assert len(residues) == 1
    original_unlink(residues[0])
