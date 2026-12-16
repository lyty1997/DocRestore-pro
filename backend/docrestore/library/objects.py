# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""流式写入、无覆盖发布、按独立引用回收资料库对象。"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Literal

from pydantic import Field

from docrestore.runtime._atomic import rename_noreplace

from .contracts import Contract, LibraryError, digest, new_id
from .files import private_dir, read_file, regular, sync_dir
from .schema import connect

if TYPE_CHECKING:
    from .store import Store

Role = Literal["body", "original", "attachment", "comparison", "preview"]
Scope = Literal["upload", "operation", "stage", "revision", "backup"]
LEASE_SECONDS = 3600
MAX_OBJECT = 200 * 1024 * 1024


@dataclass(frozen=True)
class Holder:
    scope: Scope
    id: str


class Ref(Contract):
    id: str = Field(pattern="^[0-9a-f]{32}$")
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    size: int = Field(ge=0, le=MAX_OBJECT)
    role: Role


def transfer(
    db: sqlite3.Connection, ref: Ref, source: Holder, target: Holder,
    *, expires: float | None = None,
) -> None:
    """只能转交本持有人当前已有的确切引用，不按摘要复制权限。"""
    changed = db.execute(
        """UPDATE refs SET scope=?,holder=?,expires=?
        WHERE id=? AND digest=? AND role=? AND scope=? AND holder=?""",
        (target.scope, target.id, expires, ref.id, ref.sha256, ref.role,
         source.scope, source.id),
    )
    if changed.rowcount != 1:
        raise LibraryError("SNAPSHOT_CHANGED")


def drop_refs(db: sqlite3.Connection, holder: Holder) -> None:
    db.execute("DELETE FROM refs WHERE scope=? AND holder=?", (holder.scope, holder.id))


def _stream(stream: BinaryIO, tmp: Path, expected: int) -> str:
    checksum = hashlib.sha256()
    count = 0
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        while chunk := stream.read(min(1024 * 1024, expected + 1 - count)):
            count += len(chunk)
            if count > expected:
                raise LibraryError("OBJECT_SIZE_MISMATCH", 422)
            checksum.update(chunk)
            out.write(chunk)
        if count != expected:
            raise LibraryError("OBJECT_SIZE_MISMATCH", 422)
        out.flush()
        os.fsync(out.fileno())
    return checksum.hexdigest()


def _identity(path: Path) -> str:
    info = regular(path)
    return f"{info.st_dev}:{info.st_ino}"


class RemovalDeferred(LibraryError):
    """清理中的无主对象暂时无法移除，不影响身份核对和其他引用。"""


class Objects:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.root = store.settings.library_root / "objects"
        self.incoming = self.root.parent / "incoming"
        self._writing: set[str] = set()

    def bind_generation(self) -> None:
        """切换主库时由同一文件选中对象代次，原目录不重新开放。"""
        with connect(self.store.path) as db:
            row = db.execute("SELECT token FROM storage_generation").fetchone()
        if row:
            if not re.fullmatch("[0-9a-f]{32}", row[0]):
                raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
            folder = self.store.settings.library_root / "restored" / row[0]
            if folder.resolve() != folder or not folder.is_dir():
                raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
            self.root = folder / "objects"
            self.incoming = folder / "incoming"

    def object_path(self, sha256: str) -> Path:
        if not re.fullmatch("[0-9a-f]{64}", sha256) or self.root.is_symlink():
            raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
        return self.root / sha256

    def _reserve(self, expected: int) -> str:
        if not 0 <= expected <= MAX_OBJECT:
            raise LibraryError("LIBRARY_FILE_TOO_LARGE", 413)
        token = new_id()
        with connect(self.store.path, write=True) as db:
            occupied, reserved = self._account(db)
            quota = self.store.settings.quota_bytes
            if (
                (quota is not None and occupied + reserved + expected > quota)
                or reserved + expected > shutil.disk_usage(self.root).free
            ):
                raise LibraryError("LIBRARY_QUOTA_EXCEEDED", 507)
            db.execute(
                "INSERT INTO leases(token,expected,expires) VALUES(?,?,?)",
                (token, expected, self.store.clock() + LEASE_SECONDS),
            )
        return token

    def put(self, holder: Holder, role: Role, data: bytes) -> Ref:
        return self.publish(holder, role, io.BytesIO(data), len(data))

    def publish(
        self, holder: Holder, role: Role, stream: BinaryIO, expected: int,
        *, checksum: str | None = None,
    ) -> Ref:
        """独立预留允许并发传输，串行窗口仅覆盖最终发布和登记。"""
        if self.incoming.is_symlink():
            raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
        with self.store.lock:
            token = self._reserve(expected)
            self._writing.add(token)
        temp = self.incoming / token
        try:
            actual = _stream(stream, temp, expected)
            if checksum is not None and checksum != actual:
                raise LibraryError("OBJECT_DIGEST_MISMATCH", 422)
            ref = Ref(id=new_id(), sha256=actual, size=expected, role=role)
            with self.store.lock:
                with connect(self.store.path, write=True) as db:
                    updated = db.execute(
                        """UPDATE leases SET digest=?,identity=?
                        WHERE token=? AND expires>?""",
                        (actual, _identity(temp), token, self.store.clock()),
                    )
                    if updated.rowcount != 1:
                        raise LibraryError("LEASE_EXPIRED")
                self._install(temp, ref)
                self._register(token, ref, holder)
            return ref
        except Exception:
            with self.store.lock:
                self._abandon(token)
            raise
        finally:
            with self.store.lock:
                self._writing.discard(token)

    def _install(self, temp: Path, ref: Ref) -> None:
        target = self.object_path(ref.sha256)
        try:
            rename_noreplace(temp, target)
        except FileExistsError:
            if digest(read_file(target, ref.size)) != ref.sha256:
                raise LibraryError("OBJECT_DIGEST_MISMATCH", 503) from None
            with connect(self.store.path) as db:
                known = db.execute(
                    "SELECT state FROM objects WHERE digest=?", (ref.sha256,)
                ).fetchone()
            if not known or known[0] != "ready":
                raise LibraryError("OBJECT_NOT_AVAILABLE", 503) from None
            temp.unlink()
        sync_dir(self.root)
        sync_dir(self.incoming)

    def _register(self, token: str, ref: Ref, holder: Holder) -> None:
        expires = None
        now = self.store.clock()
        if holder.scope in ("operation", "upload"):
            expires = now + LEASE_SECONDS
        with connect(self.store.path, write=True) as db:
            consumed = db.execute(
                "DELETE FROM leases WHERE token=? AND digest=? AND expires>?",
                (token, ref.sha256, now),
            )
            if consumed.rowcount != 1:
                raise LibraryError("LEASE_EXPIRED")
            db.execute(
                """INSERT INTO objects VALUES(?,?,'ready')
                ON CONFLICT(digest) DO NOTHING""",
                (ref.sha256, ref.size),
            )
            inserted = db.execute(
                """INSERT INTO refs SELECT ?,digest,?,?,?,? FROM objects
                WHERE digest=? AND size=? AND state='ready'""",
                (ref.id, holder.scope, holder.id, ref.role, expires,
                 ref.sha256, ref.size),
            )
            if not inserted.rowcount:
                raise LibraryError("OBJECT_COLLECTING")

    def read(self, holder: Holder, ref: Ref) -> bytes:
        with self.store.lock, connect(self.store.path) as db:
            row = db.execute(
                """SELECT 1 FROM refs JOIN objects USING(digest)
                WHERE id=? AND scope=? AND holder=? AND role=? AND digest=?
                AND size=? AND state='ready' AND (expires IS NULL OR expires>?)""",
                (ref.id, holder.scope, holder.id, ref.role, ref.sha256, ref.size,
                 self.store.clock()),
            ).fetchone()
            if not row:
                raise LibraryError("LIBRARY_NOT_FOUND", 404)
            return self.verify(ref)

    def verify(self, ref: Ref) -> bytes:
        data = read_file(self.object_path(ref.sha256), ref.size)
        if len(data) != ref.size or digest(data) != ref.sha256:
            raise LibraryError("OBJECT_DIGEST_MISMATCH", 503)
        return data

    def release(self, holder: Holder, refs: list[Ref] | None = None) -> None:
        with self.store.lock:
            with connect(self.store.path, write=True) as db:
                if refs is None:
                    drop_refs(db, holder)
                else:
                    db.executemany(
                        "DELETE FROM refs WHERE scope=? AND holder=? AND id=?",
                        [(holder.scope, holder.id, ref.id) for ref in refs],
                    )
            self.collect()

    @staticmethod
    def _unlink_unpublished(path: Path, lease: sqlite3.Row) -> None:
        if not path.exists():
            return
        if lease["digest"] and (
            _identity(path) != lease["identity"]
            or regular(path).st_size != lease["expected"]
            or digest(read_file(path, MAX_OBJECT)) != lease["digest"]
        ):
            logging.getLogger(__name__).warning("待回收文件已换版，保留供对账")
            return
        path.unlink()

    def _abandon(self, token: str) -> None:
        """只清除本租约留下的文件，已提交同摘要引用始终优先。"""
        if not re.fullmatch("[0-9a-f]{32}", token) or self.incoming.is_symlink():
            raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
        with connect(self.store.path, write=True) as db:
            row = db.execute(
                "SELECT digest,identity,expected FROM leases WHERE token=?", (token,),
            ).fetchone()
            if not row:
                return
            self._unlink_unpublished(self.incoming / token, row)
            sync_dir(self.incoming)
            if row[0] and not db.execute(
                "SELECT 1 FROM objects WHERE digest=?", (row[0],),
            ).fetchone():
                self._unlink_unpublished(self.object_path(row[0]), row)
                sync_dir(self.root)
            db.execute("DELETE FROM leases WHERE token=?", (token,))

    def recover(self) -> None:
        """实例独占锁保证前一进程已无在途写入。"""
        with connect(self.store.path) as db:
            if not self.root.exists() and db.execute(
                "SELECT 1 FROM objects WHERE state='ready' LIMIT 1"
            ).fetchone():
                raise LibraryError("LIBRARY_STORAGE_INVALID", 503)
        private_dir(self.root)
        private_dir(self.incoming)
        with connect(self.store.path) as db:
            tokens = [r[0] for r in db.execute("SELECT token FROM leases")]
        for token in tokens:
            self._abandon(token)
        try:
            self.collect()
        except RemovalDeferred:
            logging.getLogger(__name__).warning("仍有无主文件待清理，服务启动后重试")

    def collect(self) -> None:
        """先提交认领，失败保留 collecting。再次运行可完成未同步的删除。"""
        with self.store.lock:
            first: OSError | LibraryError | None = None
            with connect(self.store.path) as db:
                expired = db.execute(
                    "SELECT token FROM leases WHERE expires<=?", (self.store.clock(),),
                ).fetchall()
            for (token,) in expired:
                if token not in self._writing:
                    try:
                        self._abandon(token)
                    except (OSError, LibraryError) as error:
                        if first is None:
                            first = error
            with connect(self.store.path, write=True) as db:
                now = self.store.clock()
                db.execute("DELETE FROM uploads WHERE expires<=?", (now,))
                db.execute("DELETE FROM refs WHERE expires<=?", (now,))
                db.execute(
                    """UPDATE objects SET state='collecting'
                    WHERE NOT EXISTS (SELECT 1 FROM refs
                                      WHERE refs.digest=objects.digest)
                    AND NOT EXISTS (SELECT 1 FROM leases
                                    WHERE leases.digest=objects.digest)"""
                )
                pending = db.execute(
                    "SELECT digest FROM objects WHERE state='collecting'"
                ).fetchall()
            for row in pending:
                try:
                    self._remove(row[0])
                except (OSError, LibraryError) as error:
                    if first is None:
                        first = error
            if first is not None:
                code = (
                    first.code if isinstance(first, LibraryError) else "CLEANUP_FAILED"
                )
                raise RemovalDeferred(code, 503) from first

    def _remove(self, sha256: str) -> None:
        path = self.object_path(sha256)
        if path.exists() or path.is_symlink():
            if digest(read_file(path, MAX_OBJECT)) != sha256:
                raise LibraryError("OBJECT_DIGEST_MISMATCH", 503)
            path.unlink()
        sync_dir(self.root)
        with connect(self.store.path, write=True) as db:
            db.execute(
                "DELETE FROM objects WHERE digest=? AND state='collecting'", (sha256,),
            )

    @staticmethod
    def _account(db: sqlite3.Connection) -> tuple[int, int]:
        occupied = db.execute("SELECT coalesce(sum(size),0) FROM objects").fetchone()[0]
        reserved = db.execute(
            "SELECT coalesce(sum(expected),0) FROM leases"
        ).fetchone()[0]
        return occupied, reserved

    def usage(self) -> dict[str, int]:
        """对账只输出计数，不显示路径和内容标识。"""
        with self.store.lock, connect(self.store.path) as db:
            occupied, reserved = self._account(db)
            actual = sum(
                regular(item).st_size for root in (self.root, self.incoming)
                for item in root.iterdir()
            )
            return {
                "registered": occupied, "reserved": reserved, "actual": actual,
                "extra": max(0, actual - occupied),
                "refs": db.execute("SELECT count(*) FROM refs").fetchone()[0],
                "leases": db.execute("SELECT count(*) FROM leases").fetchone()[0],
                "collecting": db.execute(
                    "SELECT count(*) FROM objects WHERE state='collecting'"
                ).fetchone()[0],
            }
