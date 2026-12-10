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
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""OCR 引擎 Protocol 与 subprocess 基类。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import NoReturn, Protocol

from docrestore.models import PageOCR
from docrestore.pipeline.config import OCRConfig
from docrestore.privacy.sanitization import (
    opaque_text_metadata,
    stable_failure_summary,
)
from docrestore.supervisor.base import (
    ProcessTerminationError,
    ProcessSupervisor,
    StdioSpec,
    SupervisedProcess,
)
from docrestore.supervisor.posix import default_supervisor
from docrestore.utils.async_lifecycle import finish_before_cancel
from docrestore.utils.workspace_writers import record_workspace_writer

logger = logging.getLogger(__name__)

# 模型加载/初始化进度回调
ProgressFn = Callable[[str], None]


class OCRWorkerRecoveredTimeout(RuntimeError):
    """私有 OCR 命令超时，旧 worker 已终止且新 worker 已就绪。"""

# OCR 引擎与 Pipeline 共享的契约文件名
# 说明：worker 脚本运行在独立 conda 环境里无法 import 本模块，因此
# scripts/*_ocr_worker.py 中同名字面量需要手工同步。
OCR_RESULT_FILENAME = "result.mmd"
OCR_RAW_RESULT_FILENAME = "result_ori.mmd"
OCR_DEBUG_COORDS_FILENAME = "debug_coords.jsonl"

_PRIVATE_OCR_WRITES: ContextVar[bool | Path] = ContextVar(
    "private_ocr_writes", default=False,
)
_FILE_COMMANDS = frozenset({"ocr", "ocr_batch"})


@contextmanager
def private_ocr_write_scope(
    enabled: bool, *, workspace: Path | None = None,
) -> Iterator[None]:
    """仅为当前 OCR 任务声明私有工作区，避免跨并发任务改变引擎状态。"""
    scope = workspace if enabled and workspace is not None else enabled
    token = _PRIVATE_OCR_WRITES.set(scope)
    try:
        yield
    finally:
        _PRIVATE_OCR_WRITES.reset(token)


def private_ocr_writes_active() -> bool:
    """当前 OCR 调用是否向需要安全收尾的私有工作区写入。"""
    return bool(_PRIVATE_OCR_WRITES.get())


def private_ocr_workspace() -> Path | None:
    """返回当前私有 OCR 工作区；未启用或未指定目录时返回 None。"""
    scope = _PRIVATE_OCR_WRITES.get()
    return scope if isinstance(scope, Path) else None


async def finish_private_ocr_write(operation: Awaitable[None]) -> None:
    """私有任务等待阻塞写入结束，其余任务保持原有取消行为。"""
    if private_ocr_writes_active():
        await finish_before_cancel(operation)
    else:
        await operation


async def _drain_stream_to_logger(
    stream: asyncio.StreamReader,
    log_prefix: str,
    *,
    tail: deque[str] | None = None,
    on_line: Callable[[str], None] | None = None,
    opaque_content: bool = False,
) -> None:
    """持续消费 stream，避免 64KB pipe buffer 写满后子进程阻塞在 write()。

    - 按行读取 → debug 级别转发到 logger
    - 可选写入 tail（deque maxlen 自动丢头），供进程退出后取最后 N 行诊断
    - 可选 ``on_line`` 逐行回调：drain 作为 stderr 的**唯一**读者，把行转给上层
      （如 DeepSeek 初始化进度解析），避免另起协程并发 readline 同一
      StreamReader 触发 RuntimeError。
    - EOF（readline 返回空 bytes）正常退出；CancelledError 透传
    """
    try:
        while True:
            raw = await stream.readline()
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").rstrip()
            diagnostic = (
                opaque_text_metadata(line) if opaque_content else line
            )
            if tail is not None:
                tail.append(diagnostic)
            if on_line is not None:
                on_line(line)
            logger.debug("%s %s", log_prefix, diagnostic)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # drain 退出 = 64KB pipe buffer 防护失效，worker 下次写 stderr 可能阻塞
        # 到上层超时；这是会引发卡死的健康事件，须 warning 可见而非 debug 淹没。
        if opaque_content:
            logger.warning(
                "%s drain 协程异常退出（pipe 防护失效，worker 可能卡死）: %s",
                log_prefix,
                stable_failure_summary("OCR_STREAM_DRAIN_FAILED", exc),
            )
        else:
            logger.warning(
                "%s drain 协程异常退出（pipe 防护失效，worker 可能卡死）",
                log_prefix, exc_info=True,
            )


class OCREngine(Protocol):
    """OCR 引擎接口。"""

    async def initialize(
        self, on_progress: ProgressFn | None = None,
    ) -> None:
        """加载模型到 GPU。on_progress 用于推送长耗时初始化的分阶段进度。"""
        ...

    async def ocr(
        self, image_path: Path, output_dir: Path
    ) -> PageOCR:
        """单张 OCR，结果写入 output_dir/{image_stem}_OCR/"""
        ...

    async def ocr_batch(
        self,
        image_paths: list[Path],
        output_dir: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[PageOCR]:
        """逐张调用 ocr()，每完成一张回调 on_progress(current, total)"""
        ...

    async def shutdown(self) -> None:
        """释放 GPU 资源"""
        ...

    @property
    def is_ready(self) -> bool:
        """引擎是否就绪"""
        ...

class OCRLifecycleObserver(Protocol):
    """同步观察已就绪 OCR worker 的 teardown/reinitialize 边界。"""

    def on_switch_starting(self) -> None:
        """worker teardown 前撤销 readiness。"""

    def on_switch_ready(self, runtime_versions: Mapping[str, str]) -> None:
        """新 worker 完成真实握手后恢复 readiness。"""

    def on_switch_failed(self) -> None:
        """worker 重建失败。"""


class WorkerBackedOCREngine(ABC):
    """通过 subprocess 调用独立 conda 环境的 OCR 引擎基类。

    吸收两类 worker 引擎的共用流程：
    - worker 脚本定位、subprocess 启动（16MB stdio 缓冲）
    - JSON Lines 命令往返（stdin 写命令，stdout 读响应）
    - 协议失步标志（被 cancel 时残留响应）与重启恢复
    - 批量 ocr、已有结果加载、shutdown 骨架

    子类必须实现：
    - 类属性 engine_name / worker_script_path
    - _get_python_path / _get_timeout
    - _build_subprocess_env / _build_init_cmd
    - ocr（单张处理，逻辑各不相同）

    子类可选覆盖：
    - _isolate_process_group（worker 是否独占进程组）
    - _send_init_command（初始化期间推送进度）
    - _read_response（跳过非 JSON 行等自定义解析）
    - _restart_worker（重置计数器等）

    进程启动与终止统一走 ``ProcessSupervisor``（#11）：子类不再各写一份
    terminate / killpg，只用 ``_isolate_process_group`` 声明"要不要独占进程组"。
    """

    engine_name: str = ""
    worker_script_path: str = ""

    def __init__(
        self,
        config: OCRConfig,
        supervisor: ProcessSupervisor | None = None,
        *,
        lifecycle_observer: OCRLifecycleObserver | None = None,
    ) -> None:
        self._config = config
        # 默认取进程级单例 supervisor；测试可注入隔离实例。
        self._supervisor = (
            default_supervisor() if supervisor is None else supervisor
        )
        self._process: SupervisedProcess | None = None
        self._ready = False
        # JSON Lines 命令序列号。每次 `_send_command` 前自增；worker 在响应里
        # 回显该 seq 以便协议失步时定位、丢弃旧响应。
        self._seq: int = 0
        # 前一条命令被 cancel 等中断，响应还在 worker stdout 缓冲区里未消费。
        # 下次 `_send_command` 前先走 `_resync_if_needed` 按 `_pending_seq`
        # 把残留响应 drain 掉；drain 超时才回退 `_restart_worker`。
        self._pending_resync: bool = False
        self._pending_seq: int | None = None
        # worker stderr drain 任务 + 最近 N 行缓冲（供 _raise_worker_exited 取）
        self._stderr_drain_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=200)
        # 可选 stderr 逐行钩子：drain 是 stderr 唯一读者，子类（如 DeepSeek init
        # 进度）经它接收行，不再另起协程并发 readline 同一 StreamReader。
        self._stderr_line_hook: Callable[[str], None] | None = None
        # initialize 握手返回的真实运行时版本。readiness 只能暴露这份由 worker
        # 实际进程报告的值，不能用控制面依赖版本或配置值冒充。
        self._runtime_versions: dict[str, str] = {}
        self._lifecycle_observer = lifecycle_observer
        # 一旦无法证明旧 worker 树已经消失，本 engine 实例永久禁止再 spawn。
        # 只有完整重建上层 host/manager 才能重新取得所有权并恢复。
        self._termination_failure_process_id: int | None = None

    @property
    def is_ready(self) -> bool:
        """引擎握手完成且受管 worker 进程仍存活。"""
        return (
            self._ready
            and self._process is not None
            and self._process.returncode is None
        )

    @property
    def runtime_versions(self) -> dict[str, str]:
        """worker initialize 握手报告的真实运行时版本副本。"""
        return dict(self._runtime_versions)

    @property
    def termination_failure_process_id(self) -> int | None:
        """返回已锁存的终止失败 ID；当前 engine 实例不可再 spawn。"""
        return self._termination_failure_process_id

    @property
    def managed_process_id(self) -> int | None:
        """返回仍由本 engine 持有的 worker ID；仅用于所有权收口判断。"""
        return self._process.pid if self._process is not None else None

    @property
    def _production_runtime(self) -> bool:
        """是否启用不可回显客户内容的 production 诊断边界。"""
        return self._config.production_runtime

    def _log_value(self, value: str | Path) -> str:
        """开发入口保留原值，production 只返回长度和不可逆摘要。"""
        text = str(value)
        return opaque_text_metadata(text) if self._production_runtime else text

    def _worker_failure(
        self,
        code: str,
        detail: object,
        *,
        development_prefix: str,
    ) -> str:
        """构造 worker 失败文本；production 不回显响应原文。"""
        detail_text = str(detail)
        if self._production_runtime:
            return stable_failure_summary(code, detail_text)
        return f"{development_prefix}: {detail_text}"

    # ── 子类必须实现 ──────────────────────────────────────

    @abstractmethod
    def _get_python_path(self) -> str:
        """返回 worker 子进程使用的 python 路径（来自 OCRConfig）。"""

    @abstractmethod
    def _get_timeout(self) -> int:
        """返回 _send_command 读取响应的超时秒数（来自 OCRConfig）。"""

    @abstractmethod
    def _build_subprocess_env(self) -> dict[str, str]:
        """构造 worker subprocess 的环境变量（含 CUDA 相关）。"""

    @abstractmethod
    def _build_init_cmd(self) -> dict[str, object]:
        """构造发送给 worker 的 initialize 命令负载。"""

    @abstractmethod
    async def ocr(
        self, image_path: Path, output_dir: Path
    ) -> PageOCR:
        """单张 OCR（子类实现响应解析与侧栏/裁剪等特有逻辑）。"""

    # ── 子类可选覆盖 ──────────────────────────────────────

    def _isolate_process_group(self) -> bool:
        """worker 是否独占进程组（它自己 fork 子进程时才需要，便于整树终止）。"""
        return False

    async def _send_init_command(
        self,
        init_cmd: dict[str, object],
        on_progress: ProgressFn | None,
    ) -> dict[str, object]:
        """发送初始化命令。默认直接走 _send_command；子类可覆盖以推送进度。"""
        del on_progress  # 默认实现忽略
        return await self._send_command(init_cmd)

    async def _read_response(
        self,
        raw: bytes,
        stdout: asyncio.StreamReader,
        read_timeout: int,
    ) -> dict[str, object]:
        """从 worker stdout 解析 JSON 响应。

        worker stdout 不一定是干净的 ndjson —— PaddleOCR genai_server / vLLM /
        transformers 偶发把空行或日志（如 ``INFO: ...``）刷到 stdout，与正
        常的 JSON 协议响应混在同一通道。原先默认实现直接 ``json.loads``，
        遇到空行就 ``JSONDecodeError`` 把整次 OCR 任务推到 task failed。

        现行实现：
          - 跳过 ``raw.decode().strip() == ""`` 的空行（worker EOL 残留 / IDE
            打印 ``\\n`` 等）
          - 跳过解析不出 JSON 的行（视为日志噪声），DEBUG 级日志记录前 200 字
          - 直到拿到有效 JSON 或 readline 返回 EOF（worker 退出）/ 超时
        """
        buffered = raw
        while True:
            # 与 _drain_stream_to_logger 对齐用 errors="replace"（#39）：worker
            # stdout 偶混非法字节，严格解码会 UnicodeDecodeError 崩整个 task；
            # 替换为 U+FFFD 后解析失败的行按非 JSON 噪声跳过即可。
            text = buffered.decode("utf-8", errors="replace").strip()
            if text:
                try:
                    result: dict[str, object] = json.loads(text)
                    return result
                except json.JSONDecodeError:
                    logger.debug(
                        "%s worker stdout 跳过非 JSON 行: %s",
                        self.engine_name,
                        (
                            opaque_text_metadata(text)
                            if self._production_runtime
                            else text[:200]
                        ),
                    )
            try:
                buffered = await asyncio.wait_for(
                    stdout.readline(), timeout=read_timeout,
                )
            except TimeoutError:
                msg = (
                    f"{self.engine_name} worker 响应超时({read_timeout}s)"
                )
                raise RuntimeError(msg) from None
            if not buffered:
                # readline 返回空 bytes 即 EOF —— worker 退出
                await self._raise_worker_exited()

    # ── 通用骨架 ──────────────────────────────────────────

    def _resolve_worker_script(self) -> str:
        """返回 worker 脚本路径（子类可覆盖以读取 OCRConfig 字段）。"""
        return self.worker_script_path

    def _find_worker_script(self) -> Path:
        """定位 worker 脚本。

        - 子类通过 _resolve_worker_script 返回路径；
        - 绝对路径直接校验存在即返回；
        - 相对路径沿 backend 模块所在目录向上查找。
        """
        configured = self._resolve_worker_script()
        if not configured:
            msg = f"未配置 {self.engine_name} worker 脚本路径"
            raise ValueError(msg)

        path = Path(configured)
        if path.is_absolute():
            if path.exists():
                return path
            msg = self._worker_failure(
                "OCR_WORKER_SCRIPT_MISSING",
                path,
                development_prefix=f"{self.engine_name} worker 脚本不存在",
            )
            raise FileNotFoundError(msg)

        current = Path(__file__).resolve().parent
        for parent in (current, *current.parents):
            candidate = parent / path
            if candidate.exists():
                return candidate

        if self._production_runtime:
            msg = stable_failure_summary(
                "OCR_WORKER_SCRIPT_MISSING", configured,
            )
        else:
            msg = (
                f"找不到 {self.engine_name} worker 脚本: "
                f"{configured}\n"
                "请确认项目结构完整，或通过 OCRConfig 显式配置绝对路径。"
            )
        raise FileNotFoundError(msg)

    async def _start_worker_process(self) -> None:
        """启动 worker subprocess（通用逻辑）。"""
        if self._termination_failure_process_id is not None:
            raise ProcessTerminationError(
                self._termination_failure_process_id,
            )
        python_path = self._get_python_path()
        if not python_path:
            msg = f"未配置 {self.engine_name} python 路径"
            raise ValueError(msg)

        python_exists = await asyncio.to_thread(
            Path(python_path).exists
        )
        if not python_exists:
            msg = self._worker_failure(
                "OCR_WORKER_PYTHON_MISSING",
                python_path,
                development_prefix=f"{self.engine_name} python 不存在",
            )
            raise FileNotFoundError(msg)

        worker_script = self._find_worker_script()
        env = self._build_subprocess_env()

        # buffer_limit: worker 单行 JSON 可能很大（含坐标/图片数据），
        # 默认 64KB 不够，提升到 OCRConfig.worker_stdio_buffer_bytes
        argv = [python_path]
        if self._production_runtime:
            argv.extend(("-B", "-I"))
        argv.append(str(worker_script))
        isolate_group = self._isolate_process_group() or self._production_runtime
        self._process = await self._supervisor.spawn(
            argv,
            env=env,
            stdio=StdioSpec(
                stdin=True,
                stdout=True,
                stderr=True,
                buffer_limit=self._config.worker_stdio_buffer_bytes,
            ),
            isolate_group=isolate_group,
            # production host 被 SIGKILL 时直属 worker 由内核立即带走；
            # 它的独占组指纹仍会持久化，供下次 host 回收孙进程。
            die_with_parent=self._production_runtime,
        )
        if self._production_runtime:
            try:
                self._supervisor.track_for_emergency_cleanup(self._process)
            except BaseException:
                termination_confirmed = False
                try:
                    await self._supervisor.terminate_tree(
                        self._process,
                        grace_seconds=self._config.worker_terminate_timeout,
                    )
                    termination_confirmed = True
                except ProcessTerminationError as exc:
                    self._termination_failure_process_id = exc.process_id
                    raise
                finally:
                    if termination_confirmed:
                        self._process = None
                raise
        # 启动 stderr drain task：worker 日志都写 stderr（stdout 是 JSON Lines
        # 协议通道，绝对不能被 drain）。不做这一步的话，worker 跑久了 stderr
        # pipe buffer（默认 64KB）写满，worker 内任何 print/logging 都会阻塞
        # 在 write()，下一条 OCR 命令的响应永远发不出来 → 主进程 300s 超时。
        self._stderr_tail.clear()
        if self._process.stderr is not None:
            self._stderr_drain_task = asyncio.create_task(
                _drain_stream_to_logger(
                    self._process.stderr,
                    f"[{self.engine_name} stderr]",
                    tail=self._stderr_tail,
                    on_line=self._dispatch_stderr_line,
                    opaque_content=self._production_runtime,
                ),
                name=f"{self.engine_name}-stderr-drain",
            )

    def _dispatch_stderr_line(self, line: str) -> None:
        """把 drain 读到的每行 stderr 转给当前钩子（如有），异常吞掉不影响 drain。"""
        hook = self._stderr_line_hook
        if hook is None:
            return
        try:
            hook(line)
        except Exception as exc:  # noqa: BLE001 — 钩子异常绝不能拖垮 drain
            if self._production_runtime:
                logger.debug(
                    "stderr 行钩子异常: %s",
                    stable_failure_summary("OCR_STDERR_HOOK_FAILED", exc),
                )
            else:
                logger.debug("stderr 行钩子异常", exc_info=True)

    async def initialize(
        self, on_progress: ProgressFn | None = None,
    ) -> None:
        """初始化 worker；production 统一阻断底层异常原文外溢。"""
        try:
            await self._initialize_worker(on_progress)
        except asyncio.CancelledError:
            raise
        except ProcessTerminationError:
            raise
        except Exception as exc:
            if not self._production_runtime:
                raise
            message = stable_failure_summary(
                "OCR_WORKER_INITIALIZE_FAILED", exc,
            )
            raise RuntimeError(message) from None

    async def _initialize_worker(
        self, on_progress: ProgressFn | None = None,
    ) -> None:
        """启动 worker 子进程并发送 initialize 命令。"""
        await self._start_worker_process()

        init_cmd = self._build_init_cmd()
        resp = await self._send_init_command(init_cmd, on_progress)
        if not resp.get("ok"):
            error = resp.get("error", "未知错误")
            msg = self._worker_failure(
                "OCR_WORKER_INIT_FAILED",
                error,
                development_prefix=f"{self.engine_name} 初始化失败",
            )
            raise RuntimeError(msg)

        versions = resp.get("runtime_versions")
        if isinstance(versions, dict):
            self._runtime_versions = {
                key: value.strip()
                for key, value in versions.items()
                if isinstance(key, str)
                and isinstance(value, str)
                and value.strip()
            }
        else:
            self._runtime_versions = {}

        if self._production_runtime and self._process is not None:
            # initialize 期间 worker 可能创建子进程；握手后刷新成员
            # 指纹，使 host SIGKILL 后的定向恢复能覆盖完整组。
            self._supervisor.track_for_emergency_cleanup(self._process)
        self._ready = True
        logger.info("%s 引擎初始化完成", self.engine_name)

    # 优雅 shutdown 命令等 worker 响应的最长时间（秒）。
    # 远短于 _get_timeout() 的 OCR 超时（300s+），避免 worker 假死时 shutdown 雪崩。
    SHUTDOWN_COMMAND_TIMEOUT_SECONDS = 3.0

    async def _send_graceful_shutdown_command(self) -> None:
        """发送有界 graceful 命令；失败只影响诊断，不跳过强制收口。"""
        try:
            await asyncio.wait_for(
                self._send_command({"cmd": "shutdown"}),
                timeout=self.SHUTDOWN_COMMAND_TIMEOUT_SECONDS,
            )
        except (Exception, TimeoutError) as exc:
            if self._production_runtime:
                logger.debug(
                    "发送 shutdown 命令失败/超时（worker 可能假死）: %s",
                    stable_failure_summary(
                        "OCR_WORKER_SHUTDOWN_FAILED",
                        exc,
                    ),
                )
            else:
                logger.debug(
                    "发送 shutdown 命令失败/超时（worker 可能假死）",
                    exc_info=True,
                )

    async def _close_worker_streams(
        self,
        *,
        termination_unconfirmed: bool,
    ) -> None:
        """收口 worker 管道；终止未确认时保留受管句柄以便诊断/重试。"""
        if self._stderr_drain_task is not None:
            self._stderr_drain_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._stderr_drain_task
            self._stderr_drain_task = None
        if self._process is not None and self._process.stdin:
            try:
                self._process.stdin.close()
                await self._process.stdin.wait_closed()
            except Exception:
                if not termination_unconfirmed:
                    raise
                logger.error(
                    "worker 终止失败后的 stdin 收口异常: code=%s",
                    ProcessTerminationError.code,
                )
        if not termination_unconfirmed:
            self._process = None

    async def _confirm_termination_after_cancel(
        self,
        proc: SupervisedProcess,
    ) -> bool:
        """取消后用同一句柄再次强杀并确认；失败时锁存所有权。"""
        try:
            await self._supervisor.terminate_tree(proc, grace_seconds=0.0)
        except BaseException:
            self._termination_failure_process_id = proc.pid
            logger.error(
                "worker 取消收口未确认: code=%s",
                ProcessTerminationError.code,
            )
            return False
        return True

    async def shutdown(self, *, force: bool = False) -> None:
        """通用 shutdown：可选 graceful 命令 → 终止进程 → 关闭 stdin。

        - force=False（默认）：先发 shutdown 命令（短超时 3s），
          让 worker 自行清理；超时/异常立刻跳到 terminate。
        - force=True：跳过 graceful 命令，直接 terminate。
          供 _restart_worker 等"worker 假死"场景使用。
        """
        self._ready = False
        self._runtime_versions = {}
        if self._process is not None:
            proc = self._process
            cancellation: asyncio.CancelledError | None = None
            if not force:
                try:
                    await self._send_graceful_shutdown_command()
                except asyncio.CancelledError as exc:
                    # 取消可能发生在 supervisor 接管前；仍须用原句柄强杀。
                    cancellation = exc
            termination_unconfirmed = False
            try:
                # 终止收口到 supervisor：独占进程组的 worker（DeepSeek）整树
                # 带走，普通 worker 单进程终止；两者都是 TERM → grace → KILL，
                # 取消路径也会强杀兜底后重抛，不留孤儿（#11）。
                await self._supervisor.terminate_tree(
                    proc,
                    grace_seconds=(
                        0.0
                        if cancellation is not None
                        else self._config.worker_terminate_timeout
                    ),
                )
            except asyncio.CancelledError as exc:
                if cancellation is None:
                    cancellation = exc
                termination_unconfirmed = not (
                    await self._confirm_termination_after_cancel(proc)
                )
            except ProcessTerminationError as exc:
                termination_unconfirmed = True
                self._termination_failure_process_id = exc.process_id
                if cancellation is None:
                    raise
            finally:
                await self._close_worker_streams(
                    termination_unconfirmed=termination_unconfirmed,
                )
            if cancellation is not None:
                raise cancellation

        logger.info("%s 引擎已关闭", self.engine_name)

    async def _restart_worker(self) -> None:
        """重启 worker 进程（用于清理累积显存或最终兜底 resync）。

        restart 场景下 worker 往往已经假死/卡住，graceful 命令没有意义，
        直接 force=True 终止进程避免再次在 shutdown 命令上阻塞。重启后
        seq 归零、pending_resync 清空——worker 是新进程。
        """
        logger.info("重启 %s worker...", self.engine_name)
        observer = self._lifecycle_observer
        if observer is not None:
            observer.on_switch_starting()
        try:
            await self.shutdown(force=True)
            self._seq = 0
            self._pending_resync = False
            self._pending_seq = None
            await self.initialize()
            if observer is not None:
                observer.on_switch_ready(self.runtime_versions)
        except BaseException:
            # on_switch_ready 失败也要 fail-close 清掉已重建 worker。清理与失败
            # observer 都是 best-effort，绝不能替换原异常或 CancelledError。
            try:
                await self.shutdown(force=True)
            except BaseException as cleanup_exc:
                self._log_restart_lifecycle_failure(
                    "OCR_WORKER_RESTART_CLEANUP_FAILED",
                    cleanup_exc,
                )
            if observer is not None:
                try:
                    observer.on_switch_failed()
                except BaseException as observer_exc:
                    self._log_restart_lifecycle_failure(
                        "OCR_WORKER_RESTART_NOTIFICATION_FAILED",
                        observer_exc,
                    )
            raise
        logger.info("%s worker 重启完成", self.engine_name)

    def _log_restart_lifecycle_failure(
        self,
        code: str,
        exc: BaseException,
    ) -> None:
        """记录重启收口异常；production 只写稳定码且不附 traceback。"""
        if self._production_runtime:
            logger.error("production OCR worker lifecycle 异常: code=%s", code)
            return
        logger.warning("OCR worker lifecycle 异常: %s", code, exc_info=exc)

    async def _resync_if_needed(self) -> None:
        """若上次命令被 cancel 导致响应残留，drain 残留直到 seq 对齐。

        流程：
        1. `_pending_seq` 不为空时，循环从 stdout 读下一行 JSON 响应；
        2. `seq == pending_seq` → 残留已消费完毕，协议同步；
        3. `seq < pending_seq` → 更早的残留（理论不应出现），继续丢弃；
        4. `seq > pending_seq` / 缺失 seq / 解析失败 / 超时 → 无法安全恢复，
           fallback `_restart_worker()`。
        """
        if not self._pending_resync:
            return
        expected = self._pending_seq
        if expected is None or self._process is None:
            # 异常状态：置位但无信息 → 只能重启兜底
            await self._restart_worker()
            return
        stdout = self._process.stdout
        if stdout is None:
            await self._restart_worker()
            return

        read_timeout = self._get_timeout()
        logger.info(
            "检测到协议残留，开始 drain %s worker stdout 至 seq=%d",
            self.engine_name, expected,
        )
        try:
            while True:
                resp = await self._read_next_response(stdout, read_timeout)
                resp_seq = resp.get("seq")
                if isinstance(resp_seq, int):
                    if resp_seq == expected:
                        logger.info(
                            "%s resync 成功：已消费残留响应 seq=%d",
                            self.engine_name, expected,
                        )
                        self._pending_resync = False
                        self._pending_seq = None
                        return
                    if resp_seq < expected:
                        logger.debug(
                            "resync 丢弃更早残留响应 seq=%d（期望 %d）",
                            resp_seq, expected,
                        )
                        continue
                # seq > expected / seq 缺失：协议错乱，走 restart 兜底
                seq_detail = (
                    opaque_text_metadata(str(resp_seq))
                    if self._production_runtime
                    else repr(resp_seq)
                )
                logger.warning(
                    "%s resync 读到异常响应 seq=%s（期望 %d），重启 worker",
                    self.engine_name, seq_detail, expected,
                )
                break
        except (TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            detail = (
                stable_failure_summary("OCR_WORKER_RESYNC_FAILED", exc)
                if self._production_runtime
                else str(exc)
            )
            logger.warning(
                "%s resync 失败 (%s)，重启 worker 兜底",
                self.engine_name, detail,
            )
        await self._restart_worker()

    async def ocr_batch(
        self,
        image_paths: list[Path],
        output_dir: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[PageOCR]:
        """逐张调用 ocr()。"""
        results: list[PageOCR] = []
        total = len(image_paths)
        for i, path in enumerate(image_paths):
            page = await self.ocr(path, output_dir)
            results.append(page)
            if on_progress is not None:
                on_progress(i + 1, total)
        return results

    async def _load_existing_ocr(
        self, image_path: Path, ocr_dir: Path
    ) -> PageOCR:
        """从 ocr_dir/OCR_RESULT_FILENAME 加载已有 OCR 结果。

        若同目录有 ``text_lines.jsonl``（PaddleOCR basic pipeline 产出），
        重建 ``PageOCR.text_lines`` 让缓存命中也能跑 IDE 布局识别（AGE-8）。
        """
        import json

        import aiofiles
        from PIL import Image

        from docrestore.models import TextLine

        result_mmd = ocr_dir / OCR_RESULT_FILENAME
        async with aiofiles.open(result_mmd, encoding="utf-8") as f:
            raw_text = await f.read()

        img = Image.open(image_path)
        image_size = img.size
        img.close()

        # 重建 text_lines（仅 basic pipeline 写过该文件）
        text_lines: list[TextLine] = []
        lines_path = ocr_dir / "text_lines.jsonl"
        if lines_path.exists():
            async with aiofiles.open(lines_path, encoding="utf-8") as f:
                content = await f.read()
            skipped_lines = 0
            for line in content.splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    bbox = item.get("bbox")
                    if isinstance(bbox, list) and len(bbox) >= 4:
                        x1, y1, x2, y2 = (int(v) for v in bbox[:4])
                        text_lines.append(TextLine(
                            bbox=(x1, y1, x2, y2),
                            text=str(item.get("text", "")),
                            score=float(item.get("score", 0.0) or 0.0),
                        ))
                except (json.JSONDecodeError, TypeError, ValueError):
                    skipped_lines += 1
                    continue
            if skipped_lines:
                logger.warning(
                    "缓存 text_lines.jsonl %d 行损坏已跳过（代码模式行映射可能"
                    "缺行）: %s", skipped_lines, self._log_value(lines_path),
                )

        return PageOCR(
            image_path=image_path,
            raw_text=raw_text,
            regions=[],
            output_dir=ocr_dir,
            image_size=image_size,
            has_eos=True,
            text_lines=text_lines,
        )

    async def _send_command(
        self, cmd: dict[str, object]
    ) -> dict[str, object]:
        """私有 OCR 命令已发出后，等待可能仍在写盘的 worker 收尾。"""
        if private_ocr_writes_active() and cmd.get("cmd") in _FILE_COMMANDS:
            return await finish_before_cancel(
                self._private_write_command(cmd), propagate=(ProcessTerminationError,),
            )
        return await self._send_command_unprotected(cmd)

    async def _private_write_command(
        self, cmd: dict[str, object],
    ) -> dict[str, object]:
        """登记当前写者，文件系统拒绝登记时不要向 worker 发送命令。"""
        process = self._process
        scope = _PRIVATE_OCR_WRITES.get()
        directory = scope if isinstance(scope, Path) else None
        with record_workspace_writer(directory, process):
            return await self._send_private_command_with_recovery(cmd, process)

    async def _send_private_command_with_recovery(
        self, cmd: dict[str, object], process: SupervisedProcess | None,
    ) -> dict[str, object]:
        """未收到完整响应不能证明 worker 停止写入，先终止并重建 worker。"""
        timeout = self._get_timeout()
        try:
            return await asyncio.wait_for(
                self._send_command_unprotected(cmd), timeout=timeout,
            )
        except TimeoutError:
            if process is None:
                raise
            if self._process is process:
                await self._restart_worker()
            elif not self.is_ready:
                raise
            message = f"{self.engine_name} worker 响应超时({timeout}s)"
            raise OCRWorkerRecoveredTimeout(message) from None
        except ProcessTerminationError:
            # 终止未确认必须保留原始受管进程证据，不再悄悄尝试启动新 worker。
            raise
        except Exception as exc:
            recovered = False
            if process is not None and self._process is process:
                await self._restart_worker()
                recovered = True
            elif process is not None and self.is_ready:
                recovered = True
            if (recovered and isinstance(exc, RuntimeError)
                    and "响应超时" in str(exc)):
                raise OCRWorkerRecoveredTimeout(str(exc)) from None
            raise

    async def _send_command_unprotected(
        self, cmd: dict[str, object],
    ) -> dict[str, object]:
        """向 worker stdin 写 JSON，从 stdout 读 seq 匹配的 JSON 响应。

        协议：
        - 请求注入自增 `seq`；worker 回显 `seq`
        - cancel 打断时只记下 `_pending_seq`，下次 `_resync_if_needed` 负责
          drain 残留，避免整个 worker 重启
        - 读响应时 `seq < expected` 的旧帧直接丢弃（通常是 resync 未清完）
        """
        if self._process is None:
            msg = "Worker 进程未启动"
            raise RuntimeError(msg)

        stdin = self._process.stdin
        stdout = self._process.stdout
        if stdin is None or stdout is None:
            msg = "Worker 进程 stdin/stdout 不可用"
            raise RuntimeError(msg)

        self._seq += 1
        seq = self._seq
        payload = {**cmd, "seq": seq}

        line = json.dumps(payload, ensure_ascii=False) + "\n"
        stdin.write(line.encode("utf-8"))
        try:
            await stdin.drain()
        except asyncio.CancelledError:
            # 命令可能已部分/全部写入，worker 可能产生响应残留
            self._pending_resync = True
            self._pending_seq = seq
            raise

        read_timeout = self._get_timeout()
        require_seq = private_ocr_writes_active() and cmd.get("cmd") in _FILE_COMMANDS
        while True:
            resp = await self._read_command_response(stdout, read_timeout, seq)

            resp_seq = resp.get("seq")
            if type(resp_seq) is int:
                if resp_seq == seq:
                    return resp
                if resp_seq < seq:
                    logger.debug(
                        "丢弃滞留响应 seq=%d（期望 %d）", resp_seq, seq,
                    )
                    continue
                # seq 超前：worker 协议错乱
                msg = (
                    f"{self.engine_name} 响应 seq={resp_seq} 超前于"
                    f"期望 seq={seq}，协议错乱"
                )
                raise RuntimeError(msg)
            if require_seq:
                # 无法归属本次写入的帧不能撤销写者登记。整条私有命令有响应时限。
                continue
            # 其他命令仍支持没有 seq 的旧 worker。
            logger.debug(
                "响应未携带 seq（期望 %d），按当前响应返回", seq,
            )
            return resp

    async def _read_command_response(
        self,
        stdout: asyncio.StreamReader,
        read_timeout: float,
        seq: int,
    ) -> dict[str, object]:
        """读一条 worker 响应，统一处理取消残留 / 超时 / 超长行重启。

        分三类失败：
        - CancelledError：worker 仍在处理，记 pending 让 _resync 后续 drain，不重启
        - TimeoutError：转 RuntimeError（上层回退原文）
        - LimitOverrunError / ValueError（#39）：单行超 worker_stdio_buffer_bytes
          （readline 内部把 LimitOverrunError 转 ValueError；readuntil 直抛
          LimitOverrunError），协议已失同步且超长行无法重读，重启 worker 丢弃残留，
          后续页可继续——原先此异常逃逸到 task failed 且不重启。
        """
        try:
            return await self._read_next_response(stdout, read_timeout)
        except asyncio.CancelledError:
            self._pending_resync = True
            self._pending_seq = seq
            raise
        except TimeoutError:
            msg = f"{self.engine_name} worker 响应超时({read_timeout}s)"
            raise RuntimeError(msg) from None
        except (asyncio.LimitOverrunError, ValueError) as exc:
            detail = (
                stable_failure_summary(
                    "OCR_WORKER_RESPONSE_OVERSIZE", exc,
                )
                if self._production_runtime
                else str(exc)
            )
            logger.warning(
                "%s worker stdout 单行超 buffer 限额，重启 worker: %s",
                self.engine_name, detail,
            )
            await self._restart_worker()
            msg = f"{self.engine_name} worker 单行响应超 buffer 限额，已重启"
            raise RuntimeError(msg) from exc

    async def _read_next_response(
        self,
        stdout: asyncio.StreamReader,
        read_timeout: float,
    ) -> dict[str, object]:
        """从 stdout 读下一行并解析为响应 dict。

        保留子类覆盖 `_read_response` 以跳过非 JSON 行（如 vLLM 日志混入）的
        能力；在此做一层 readline + worker-exit 兜底。
        """
        raw = await asyncio.wait_for(
            stdout.readline(), timeout=read_timeout,
        )
        if not raw:
            # 永远 raise，返回路径不可达
            await self._raise_worker_exited()
        return await self._read_response(raw, stdout, int(read_timeout))

    async def _raise_worker_exited(self) -> NoReturn:
        """worker 进程退出时，从 stderr tail 取最后 N 行抛出 RuntimeError。

        stderr 已由 drain task 持续消费写入 self._stderr_tail；这里等 drain
        task 把 EOF 前的残留读完（给它 1s 窗口），再把最近行拼起来当错误信息。
        """
        if self._stderr_drain_task is not None:
            # 不吞 CancelledError：取消须透传给上层结构化取消/资源回收，与本类
            # _send_command/_read_command_response 的取消处理一致，避免把取消悄悄
            # 转写成下面的 RuntimeError。这里只 best-effort 等 drain 收尾
            # （TimeoutError 是 Exception 子类，由 Exception 覆盖）。
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    self._stderr_drain_task, timeout=1.0,
                )
        stderr_text = "\n".join(self._stderr_tail)
        if self._production_runtime:
            msg = stable_failure_summary(
                "OCR_WORKER_EXITED", stderr_text or self.engine_name,
            )
        else:
            msg = (
                f"{self.engine_name} worker 意外退出: "
                f"{stderr_text[-500:]}"
            )
        raise RuntimeError(msg)
