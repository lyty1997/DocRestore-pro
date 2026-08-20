# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""静态 Bearer Token 认证模块（fail-closed）。

鉴权基线：服务**永不以未鉴权状态对外可达**。Token 三种来源，按优先级：

1. 环境变量 ``DOCRESTORE_API_TOKEN`` 非空 → 用之。
2. 未设 token 但 ``DOCRESTORE_ALLOW_INSECURE`` 为真 → 无鉴权逃生口，仅供本机
   调试，且 bind 守卫只允许绑定环回地址。
3. 默认 → 自动生成强随机 device token，持久化到用户配置目录并复用（手机配对
   即用此 token），始终强制校验。

请求携带方式：HTTP 用 ``Authorization: Bearer <token>`` 或 ``?token=<token>``；
WebSocket 仅支持 ``?token=<token>``（浏览器原生 WS API 不支持自定义 Header）。
"""

from __future__ import annotations

import hmac
import errno
import logging
from contextlib import suppress
import os
import re
import secrets
import stat
import threading
from pathlib import Path
from typing import Literal

from fastapi import Depends, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from docrestore.api.errors import APIErrorCode, ApiBusinessError

logger = logging.getLogger(__name__)

# ── 环境变量名 ──────────────────────────────────────────────
_ENV_API_TOKEN = "DOCRESTORE_API_TOKEN"  # noqa: S105 — 变量名含 token 触发误报，此为环境变量名非密钥 pragma: allowlist secret
_ENV_ALLOW_INSECURE = "DOCRESTORE_ALLOW_INSECURE"
_ENV_BIND_HOST = "DOCRESTORE_BIND_HOST"
_ENV_CONFIG_ROOT = "DOCRESTORE_CONFIG_ROOT"

# ── device token 持久化 ─────────────────────────────────────
_DEVICE_TOKEN_FILENAME = "device_token"  # noqa: S105 — 文件名非密钥
_DEVICE_TOKEN_NBYTES = 32
_DEVICE_TOKEN_LENGTH = 43
_DEVICE_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_TOKEN_FILE_LOCK = threading.RLock()

# 视为「环回」（仅本机可达）的绑定地址
_LOOPBACK_HOSTS = frozenset(
    {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"},
)

# token 来源（供 GET /auth/info 给前端定制"如何获取 token"指引，绝不含 token 值）：
# - env：来自 DOCRESTORE_API_TOKEN 环境变量（部署者设定，前端向其索取）
# - device_file：默认自动生成并落地的 device token（前端 cat 配置文件获取）
# - insecure：无鉴权模式（前端无需设置 token）
# - unknown：直接经 configure_auth 注入（多为测试），按 env 同等对待
TokenSource = Literal["env", "device_file", "insecure", "unknown"]

# ── 模块级状态 ──────────────────────────────────────────────
_API_TOKEN: str = ""
_INSECURE_MODE: bool = False  # 显式无鉴权（DOCRESTORE_ALLOW_INSECURE）
_TOKEN_SOURCE: TokenSource = "unknown"  # noqa: S105 — 来源枚举非密钥
_bearer_scheme = HTTPBearer(auto_error=False)


def _is_truthy(value: str | None) -> bool:
    """环境变量真值判定（1/true/yes/on，大小写不敏感）。"""
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _config_dir() -> Path:
    """跨平台用户配置目录。

    production runtime 可用 ``DOCRESTORE_CONFIG_ROOT`` 显式钉住完整目录；
    Windows 用 ``%APPDATA%\\docrestore``；POSIX 用 ``$XDG_CONFIG_HOME/docrestore``，
    未设 XDG_CONFIG_HOME 时退化 ``~/.config/docrestore``。
    """
    explicit_root = os.environ.get(_ENV_CONFIG_ROOT, "").strip()
    if explicit_root:
        root = Path(explicit_root)
        if not root.is_absolute():
            raise RuntimeError(f"{_ENV_CONFIG_ROOT} 必须是绝对路径")
        return root

    # 用中间变量读取 os.name，避免静态分析器按当前平台把 Windows 分支判成死代码
    platform_name = os.name
    if platform_name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "docrestore"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "docrestore"


def device_token_path() -> Path:
    """device token 持久化文件完整路径（``<配置目录>/device_token``）。

    供启动日志提示用户「在哪读取 token」；不读取内容、不暴露 token 值。
    """
    return _config_dir() / _DEVICE_TOKEN_FILENAME


class DeviceTokenFileError(RuntimeError):
    """device token 文件不满足安全边界。"""


def _token_open_flags(base_flags: int) -> int:
    """追加当前平台可用的 descriptor 安全标志。"""
    return (
        base_flags
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )


def _validate_device_token_stat(file_stat: os.stat_result) -> None:
    """在已打开 descriptor 上验证类型、owner、链接数和权限。"""
    if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
        raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID")
    if os.name != "nt":
        if file_stat.st_uid != os.geteuid():
            raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID")
        if stat.S_IMODE(file_stat.st_mode) != 0o600:
            raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID")


def _validate_device_token_text(token: str) -> str:
    """只接受本模块生成器的固定 URL-safe token 形态。"""
    if (
        len(token) != _DEVICE_TOKEN_LENGTH
        or _DEVICE_TOKEN_PATTERN.fullmatch(token) is None
    ):
        raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID")
    return token


def _read_device_token(token_path: Path) -> str:
    """通过单一 descriptor 安全读取 token；仅不存在返回空串。"""
    if not hasattr(os, "O_NOFOLLOW"):
        with suppress(FileNotFoundError):
            if token_path.is_symlink():
                raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID")
    try:
        descriptor = os.open(token_path, _token_open_flags(os.O_RDONLY))
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID") from exc

    try:
        _validate_device_token_stat(os.fstat(descriptor))
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, _DEVICE_TOKEN_LENGTH + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > _DEVICE_TOKEN_LENGTH:
                raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID")
        try:
            token = b"".join(chunks).decode("ascii")
        except UnicodeDecodeError as exc:
            raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID") from exc
        return _validate_device_token_text(token)
    except OSError as exc:
        raise DeviceTokenFileError("DEVICE_TOKEN_FILE_INVALID") from exc
    finally:
        os.close(descriptor)


def _generate_device_token() -> str:
    """生成强随机 device token。"""
    return _validate_device_token_text(
        secrets.token_urlsafe(_DEVICE_TOKEN_NBYTES),
    )


def _write_all(descriptor: int, payload: bytes) -> None:
    """处理短写；零长度写入视为 I/O 失败。"""
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError(errno.EIO, "device token short write")
        view = view[written:]


def _fsync_directory(directory: Path) -> None:
    """POSIX 下持久化目录项；Windows 的 replace 自身保持既有语义。"""
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(directory, _token_open_flags(flags))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _safe_unlink_created_file(
    path: Path,
    *,
    device: int,
    inode: int,
) -> None:
    """只删除仍是本次创建 inode 的失败残留。"""
    try:
        current = path.lstat()
        if current.st_dev == device and current.st_ino == inode:
            path.unlink()
    except OSError:
        return


def _create_device_token(token_path: Path, token: str) -> None:
    """以 O_EXCL 创建首个 token，完整写入并同步文件。"""
    payload = _validate_device_token_text(token).encode("ascii")
    descriptor = os.open(
        token_path,
        _token_open_flags(os.O_CREAT | os.O_EXCL | os.O_WRONLY),
        stat.S_IRUSR | stat.S_IWUSR,
    )
    created = os.fstat(descriptor)
    try:
        if os.name != "nt":
            os.fchmod(descriptor, stat.S_IRUSR | stat.S_IWUSR)
        _write_all(descriptor, payload)
        os.fsync(descriptor)
        _validate_device_token_stat(os.fstat(descriptor))
    except BaseException:
        os.close(descriptor)
        _safe_unlink_created_file(
            token_path,
            device=created.st_dev,
            inode=created.st_ino,
        )
        raise
    os.close(descriptor)
    try:
        _fsync_directory(token_path.parent)
    except OSError:
        # rename/create 已提交；继续使用相同 token，避免磁盘与内存静默分叉。
        logger.warning("device token directory fsync failed: code=TOKEN_FSYNC_FAILED")


def _open_random_token_temp(token_path: Path) -> tuple[int, Path]:
    """在目标目录创建不可预测、独占且不跟随链接的临时文件。"""
    for _ in range(64):
        candidate = token_path.with_name(
            f".{token_path.name}.{secrets.token_hex(16)}.tmp",
        )
        try:
            descriptor = os.open(
                candidate,
                _token_open_flags(os.O_CREAT | os.O_EXCL | os.O_WRONLY),
                stat.S_IRUSR | stat.S_IWUSR,
            )
        except FileExistsError:
            continue
        return descriptor, candidate
    raise OSError(errno.EEXIST, "device token temp collision")


def _write_device_token(
    token_path: Path,
    token: str,
    *,
    expected_token: str,
) -> None:
    """校验旧文件后用随机独占临时文件原子轮换 token。"""
    current = _read_device_token(token_path)
    if not current or not hmac.compare_digest(current, expected_token):
        raise DeviceTokenFileError("DEVICE_TOKEN_FILE_CHANGED")

    payload = _validate_device_token_text(token).encode("ascii")
    token_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, tmp_path = _open_random_token_temp(token_path)
    try:
        try:
            if os.name != "nt":
                os.fchmod(descriptor, stat.S_IRUSR | stat.S_IWUSR)
            _write_all(descriptor, payload)
            os.fsync(descriptor)
            _validate_device_token_stat(os.fstat(descriptor))
        finally:
            os.close(descriptor)
        os.replace(tmp_path, token_path)
        try:
            _fsync_directory(token_path.parent)
        except OSError:
            # 原子替换已经提交；按新 token 成功返回，保持进程内外一致。
            logger.warning(
                "device token directory fsync failed: code=TOKEN_FSYNC_FAILED",
            )
    except BaseException:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def _load_or_create_device_token(
    *,
    allow_ephemeral: bool,
) -> tuple[str, bool]:
    """读取持久化 device token；不存在/为空则生成强随机 token 落地（POSIX 0600）。

    返回 ``(token, persisted)``。production 禁止临时 token；开发入口可在
    明确允许时回退进程内 token，但不得把来源伪装成 ``device_file``。
    """
    with _TOKEN_FILE_LOCK:
        token_path = device_token_path()
        existing = _read_device_token(token_path)
        if existing:
            return existing, True

        token = _generate_device_token()
        try:
            token_path.parent.mkdir(parents=True, exist_ok=True)
            _create_device_token(token_path, token)
            logger.info("已生成并落地 device token: %s", token_path)
            return token, True
        except FileExistsError:
            # 跨进程竞争创建：只能安全读回复用，异常文件不得降级。
            existing = _read_device_token(token_path)
            if not existing:
                raise DeviceTokenFileError(
                    "DEVICE_TOKEN_FILE_INVALID",
                ) from None
            return existing, True
        except DeviceTokenFileError:
            raise
        except OSError as exc:
            if not allow_ephemeral:
                raise DeviceTokenFileError("TOKEN_PERSIST_FAILED") from exc
            logger.warning(
                "device token persistence failed: code=TOKEN_PERSIST_FAILED; "
                "using ephemeral authenticated token",
            )
            return token, False


def configure_auth(token: str, *, source: TokenSource = "unknown") -> None:
    """底层 setter：直接设置全局 token（空字符串 = 无鉴权模式）。

    供测试与 :func:`configure_auth_from_env` 复用；生产启动应走
    :func:`configure_auth_from_env`。``source`` 标记 token 来源（仅供
    ``GET /auth/info`` 给前端定制"如何获取 token"指引；token 为空时恒记
    为 ``insecure``）。
    """
    global _API_TOKEN, _INSECURE_MODE, _TOKEN_SOURCE  # noqa: PLW0603
    _API_TOKEN = token.strip()
    _INSECURE_MODE = not _API_TOKEN
    _TOKEN_SOURCE = source if _API_TOKEN else "insecure"
    if _API_TOKEN:
        logger.info("API 认证已启用（静态 Bearer token）")
    else:
        logger.warning("API 处于无鉴权模式，所有接口放行（仅限本机调试）")


def configure_auth_from_env(*, allow_insecure: bool = True) -> None:
    """启动时从环境解析鉴权配置（fail-closed），三选一。

    见模块 docstring 的优先级说明。无论走哪条分支，除显式 insecure 外都保证
    ``_API_TOKEN`` 非空（始终强制校验）。
    """
    insecure_requested = _is_truthy(os.environ.get(_ENV_ALLOW_INSECURE))
    if insecure_requested and not allow_insecure:
        raise RuntimeError(
            "production runtime 禁止 DOCRESTORE_ALLOW_INSECURE",
        )

    explicit = os.environ.get(_ENV_API_TOKEN, "").strip()
    if explicit:
        configure_auth(explicit, source="env")
        return

    if insecure_requested:
        configure_auth("", source="insecure")
        logger.warning(
            "%s 已开启：API 无鉴权运行，bind 守卫仅允许绑定环回地址",
            _ENV_ALLOW_INSECURE,
        )
        return

    device_token, persisted = _load_or_create_device_token(
        allow_ephemeral=allow_insecure,
    )
    configure_auth(
        device_token,
        source="device_file" if persisted else "unknown",
    )
    if not persisted:
        return
    # 操作者友好：在服务端日志直说「如何拿到 token」（只打印路径与命令，绝不打印
    # token 值），让自部署用户无需翻源码就能在前端「Token 设置」完成配对。
    logger.info(
        "未设 %s：已启用 device token 鉴权（手机/前端配对用此 token）。获取方式："
        "本机运行 `cat %s` 查看 token 填入前端「Token 设置」；"
        "或设 %s=<自定义token> 后重启改用自定义 token。",
        _ENV_API_TOKEN, device_token_path(), _ENV_API_TOKEN,
    )


def is_device_token_manageable() -> bool:
    """当前 token 是否可由 UI 管理（仅默认 device_file 模式允许）。"""
    return _TOKEN_SOURCE == "device_file" and bool(_API_TOKEN)  # noqa: S105


def rotate_device_token() -> str:
    """轮换 device token 并立即让旧 token 失效。

    只允许默认 ``device_file`` 来源；环境变量 token 由部署配置管理，UI 不应改写。
    """
    with _TOKEN_FILE_LOCK:
        if not is_device_token_manageable():
            raise ApiBusinessError(
                APIErrorCode.TASK_ACTION_CONFLICT,
                status.HTTP_409_CONFLICT,
                "当前 API Token 来源不支持通过 UI 管理",
                params={"reason": _TOKEN_SOURCE},
            )

        token_path = device_token_path()
        old_token = _API_TOKEN
        new_token = _generate_device_token()
        try:
            _write_device_token(
                token_path,
                new_token,
                expected_token=old_token,
            )
        except (DeviceTokenFileError, OSError) as exc:
            raise ApiBusinessError(
                APIErrorCode.TASK_ACTION_CONFLICT,
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "写入 device token 文件失败",
                params={"reason": "DEVICE_TOKEN_WRITE_FAILED"},
            ) from exc
        configure_auth(new_token, source="device_file")
        logger.info("已轮换 device token: %s", token_path)
        return new_token


def _is_loopback_host(host: str) -> bool:
    """判定绑定地址是否为环回（仅本机可达）。"""
    return host.strip().lower() in _LOOPBACK_HOSTS


def enforce_bind_safety(bind_host: str | None = None) -> None:
    """fail-closed bind 守卫：无鉴权模式下禁止绑定非环回地址。

    ``bind_host`` 为 None 时从 ``DOCRESTORE_BIND_HOST`` 读取；仍无法判定则放行
    但告警。有 token 时任意地址都安全（每个请求都校验），直接返回。

    Raises:
        RuntimeError: 无鉴权模式且绑定非环回地址时拒绝启动。
    """
    if not _INSECURE_MODE:
        return  # 有 token，绑任意地址都校验，安全

    host = bind_host if bind_host is not None else os.environ.get(_ENV_BIND_HOST)
    if not host:
        # fail-closed：无鉴权模式下无法确认绑定地址（绕过 start.sh 直接 uvicorn
        # 且未设 _ENV_BIND_HOST）时，不能证明仅绑定环回 → 拒启而非放行（#62）。
        raise RuntimeError(
            f"拒绝启动：{_ENV_ALLOW_INSECURE} 无鉴权模式但无法确认绑定地址"
            f"（未设 {_ENV_BIND_HOST}）。无法证明仅绑定环回，fail-closed 拒绝。"
            f"请设 {_ENV_BIND_HOST}=127.0.0.1（仅本机），或配置 "
            f"{_ENV_API_TOKEN} 启用鉴权后再对外暴露。",
        )

    if _is_loopback_host(host):
        logger.warning("无鉴权模式：仅绑定环回地址 %s（本机可达）", host)
        return

    raise RuntimeError(
        f"拒绝启动：{_ENV_ALLOW_INSECURE} 无鉴权模式不允许绑定非环回地址 "
        f"{host!r}。要让局域网/远程设备访问，请配置 {_ENV_API_TOKEN}（推荐），"
        f"或仅绑定 127.0.0.1。",
    )


# ── HTTP 路由认证 ────────────────────────────────────────────

async def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(  # noqa: B008
        _bearer_scheme,
    ),
    token_query: str | None = Query(default=None, alias="token"),  # noqa: B008
) -> None:
    """HTTP 路由认证依赖。

    认证顺序：
    1. ``Authorization: Bearer <token>`` header（标准方式）
    2. ``?token=<token>`` query param（<img src> / <a href> 等无法设置 Header 的场景）

    无鉴权模式（``_API_TOKEN`` 为空）时放行。
    """
    if not _API_TOKEN:
        return  # 无鉴权模式放行

    provided: str | None = None
    if credentials is not None:
        provided = credentials.credentials
    elif token_query is not None:
        provided = token_query

    if provided is None or not _constant_time_equal(provided, _API_TOKEN):
        raise ApiBusinessError(
            APIErrorCode.UNAUTHORIZED,
            status.HTTP_401_UNAUTHORIZED,
            "缺少或无效的 API Token",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ── WebSocket 认证 ───────────────────────────────────────────

async def require_auth_ws(
    token: str | None = Query(default=None),  # noqa: B008
) -> None:
    """WebSocket 专用认证依赖。

    浏览器原生 ``WebSocket`` API 不支持自定义 Header，
    只能通过 ``?token=<token>`` query param 传递。
    """
    if not _API_TOKEN:
        return

    if token is None or not _constant_time_equal(token, _API_TOKEN):
        # FastAPI WS Depends 在 accept() 之前执行，
        # 抛出异常会导致握手被拒绝
        raise ApiBusinessError(
            APIErrorCode.UNAUTHORIZED,
            status.HTTP_401_UNAUTHORIZED,
            "缺少或无效的 API Token",
        )


def _constant_time_equal(a: str, b: str) -> bool:
    """防时序攻击的字符串比较。"""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# ── 公共鉴权信息（供 GET /auth/info；绝不暴露 token 值） ──────────

def is_auth_required() -> bool:
    """当前是否要求 token 鉴权（False = insecure 无鉴权模式，前端无需设 token）。"""
    return bool(_API_TOKEN)


def current_token_source() -> TokenSource:
    """当前 token 来源枚举（不含 token 值），供前端定制「如何获取 token」指引。"""
    return _TOKEN_SOURCE
