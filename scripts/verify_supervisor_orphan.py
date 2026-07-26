#!/usr/bin/env python3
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

"""#11 实机验收：进程组隔离 + 四层兜底的等价验证（真实进程、真实信号）。

不需要 GPU / vLLM。用三层替身进程复现 ppocr-server 的进程形态：

    verifier（本脚本）
      └── backend  —— 扮演 docrestore 后端，经受测实现启动 server
            └── server  —— 独占进程组 + PDEATHSIG，cmdline 含
            │              "paddleocr genai_server"
                  └── engine —— server fork 的孙进程，cmdline 含
                                "VLLM::EngineCore"，不继承 PDEATHSIG

替身的 cmdline 带的是**真实匹配关键字**，所以 ``/proc`` 扫描命中的是真 cmdline
而非打桩。验证四件事：

1. 进程组隔离：server.pgid == server.pid，engine 与 server 同组
2. B 层（PDEATHSIG）：``kill -9`` backend → server 被内核带走
3. 已知盲区：engine 成孤儿（ppid==1）存活 —— 与设计文档一致，靠 D 层兜底
4. D 层（启动扫描）：扫描命中 engine 所在进程组并清理干净

另有一轮优雅关停验证：backend 主动终止 → server 与 engine 一起消失。

用法（两种实现跑出的证据应一致）::

    python scripts/verify_supervisor_orphan.py                # 收口后（supervisor）
    python scripts/verify_supervisor_orphan.py --impl legacy   # 改造前（模块级函数）

``--role`` 由脚本自身递归启动，不要手工传。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Coroutine
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

# 各阶段等待上限（秒）：真实信号传播是毫秒级，给足余量仍不拖慢验收
WAIT_TIMEOUT = 10.0
POLL_INTERVAL = 0.05


# ─────────────────────────────────────────────────────────────
# 进程状态查询（直接读 /proc，与被测实现的扫描口径一致）
# ─────────────────────────────────────────────────────────────


def proc_info(pid: int) -> dict[str, object] | None:
    """返回 pid 的 ppid / pgid / cmdline；进程不存在返回 None。"""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            stat = f.read()
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read().replace(b"\x00", b" ").decode(
                "utf-8", errors="replace",
            ).strip()
    except OSError:
        return None
    fields = stat[stat.rindex(")") + 2:].split()
    # 僵尸进程（state == "Z"）已退出、只等父进程收割，按"已不存在"处理
    if fields[0] == "Z":
        return None
    return {
        "pid": pid,
        "ppid": int(fields[1]),
        "pgid": int(fields[2]),
        "cmdline": cmdline,
    }


def ps_snapshot(label: str, pids: dict[str, int]) -> None:
    """打印一组 pid 的 ps 风格快照（证据留档用）。"""
    print(f"\n--- ps: {label} ---")
    print(f"{'ROLE':<8} {'PID':>7} {'PPID':>7} {'PGID':>7}  CMD")
    for role, pid in pids.items():
        info = proc_info(pid)
        if info is None:
            print(f"{role:<8} {pid:>7} {'-':>7} {'-':>7}  <已退出>")
            continue
        cmd = str(info["cmdline"])
        print(
            f"{role:<8} {pid:>7} {info['ppid']:>7} {info['pgid']:>7}  "
            f"{cmd[:96]}",
        )


def wait_until_gone(pid: int, timeout: float = WAIT_TIMEOUT) -> bool:
    """轮询等待 pid 消失；超时返回 False。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc_info(pid) is None:
            return True
        time.sleep(POLL_INTERVAL)
    return False


def wait_until_reparented(pid: int, timeout: float = WAIT_TIMEOUT) -> bool:
    """轮询等待 pid 被 init 接管（ppid==1）；进程消失或超时返回 False。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        info = proc_info(pid)
        if info is None:
            return False
        if info["ppid"] == 1:
            return True
        time.sleep(POLL_INTERVAL)
    return False


# ─────────────────────────────────────────────────────────────
# 替身角色：engine（最内层）与 server（独占进程组）
# ─────────────────────────────────────────────────────────────


def run_engine() -> None:
    """最内层替身：什么都不做，等着被杀（模拟 vLLM EngineCore）。

    刻意不往 stdout 写任何东西：它的 stdout 是继承来的管道，读端在 backend
    手里；backend 被 kill -9 后再写会吃 SIGPIPE 直接死掉，那是替身自身的
    构造缺陷，会把"孤儿存活 → 靠启动扫描兜底"这条要验的性质掩盖掉。
    """
    while True:
        time.sleep(POLL_INTERVAL)


def run_server() -> None:
    """server 替身：fork 一个 engine 孙进程（同进程组），然后长驻。

    engine 用普通 ``Popen`` 启动 —— 它**不该**继承 PDEATHSIG，这正是设计文档
    里记录的残存盲区，需要靠启动扫描兜底。
    """
    engine = subprocess.Popen(  # noqa: S603 — 命令由本脚本固定构造，无 shell
        [
            sys.executable, str(Path(__file__).resolve()),
            "--role", "engine", "--tag", "VLLM::EngineCore",
        ],
        # 不共用 server 的 stdout 管道：避免与 server 的 json 上报抢同一条流，
        # 也避免 backend 死后写管道吃 SIGPIPE（见 run_engine 注释）
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(json.dumps({"engine_pid": engine.pid}), flush=True)
    while True:
        time.sleep(POLL_INTERVAL)


# ─────────────────────────────────────────────────────────────
# backend 替身：分别用「收口后」与「改造前」两种实现启动 server
# ─────────────────────────────────────────────────────────────

SERVER_ARGV = [
    sys.executable, str(Path(__file__).resolve()),
    "--role", "server",
    # 让 cmdline 命中真实的 ppocr 残留匹配规则
    "--tag", "paddleocr", "--tag", "genai_server",
]


async def _backend_supervisor() -> None:
    """收口后实现：经 ProcessSupervisor 启动 + 登记兜底 + 优雅终止。"""
    from docrestore.supervisor.base import StdioSpec
    from docrestore.supervisor.posix import PosixProcessSupervisor

    supervisor = PosixProcessSupervisor()
    proc = await supervisor.spawn(
        SERVER_ARGV,
        env=dict(os.environ),
        stdio=StdioSpec(stdout=True, stderr=True),
        isolate_group=True,
        die_with_parent=True,
    )
    supervisor.track_for_emergency_cleanup(proc)
    await _report_and_wait(
        proc.pid,
        proc.stdout,
        lambda: supervisor.terminate_tree(proc, grace_seconds=3.0),
    )


async def _backend_legacy() -> None:
    """改造前实现：模块级 preexec_fn / _track_pgid + 手写 killpg 终止。"""
    from docrestore.ocr import engine_manager as em

    # 这些模块级函数在收口后已删除，只在改造前的旧树里存在 → 动态取
    set_pdeathsig = getattr(em, "_prctl_set_pdeathsig")  # noqa: B009
    track_pgid = getattr(em, "_track_pgid")  # noqa: B009
    untrack_pgid = getattr(em, "_untrack_pgid")  # noqa: B009

    proc = await asyncio.create_subprocess_exec(
        *SERVER_ARGV,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(os.environ),
        start_new_session=True,
        preexec_fn=set_pdeathsig,
    )
    track_pgid(proc.pid)

    async def _terminate() -> None:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except TimeoutError:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
        untrack_pgid(proc.pid)

    await _report_and_wait(proc.pid, proc.stdout, _terminate)


async def _report_and_wait(
    server_pid: int,
    server_stdout: asyncio.StreamReader | None,
    terminate: Callable[[], Coroutine[None, None, None]],
) -> None:
    """上报 server/engine pid，然后等 stdin 指令决定长驻还是优雅终止。"""
    if server_stdout is None:
        msg = "server stdout 管道缺失"
        raise RuntimeError(msg)
    line = await server_stdout.readline()
    engine_pid = int(json.loads(line)["engine_pid"])
    print(
        json.dumps({"server_pid": server_pid, "engine_pid": engine_pid}),
        flush=True,
    )

    # 读到 "terminate" 就走优雅关停；verifier 若直接 kill -9 则永远读不到
    command = await asyncio.to_thread(sys.stdin.readline)
    if command.strip() == "terminate":
        await terminate()
        print("terminated", flush=True)
        return
    # 未收到指令：长驻等 verifier 的 kill -9
    await asyncio.Event().wait()


# ─────────────────────────────────────────────────────────────
# verifier：拉起 backend、施加信号、断言并打印证据
# ─────────────────────────────────────────────────────────────


def _spawn_backend(impl: str) -> tuple[subprocess.Popen[str], dict[str, int]]:
    """启动 backend 替身并读回 server / engine 的 pid。"""
    proc = subprocess.Popen(  # noqa: S603 — 命令由本脚本固定构造，无 shell
        [
            sys.executable, str(Path(__file__).resolve()),
            "--role", "backend", "--impl", impl,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    if proc.stdout is None:
        msg = "backend stdout 管道缺失"
        raise RuntimeError(msg)
    line = proc.stdout.readline()
    if not line:
        proc.wait(timeout=WAIT_TIMEOUT)
        msg = f"backend 未上报 pid（exit={proc.returncode}）"
        raise RuntimeError(msg)
    payload = json.loads(line)
    pids = {
        "backend": proc.pid,
        "server": int(payload["server_pid"]),
        "engine": int(payload["engine_pid"]),
    }
    return proc, pids


def _check(label: str, ok: bool) -> bool:  # noqa: FBT001
    """打印单条判定结果并回传。"""
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
    return ok


def verify_kill9_path(impl: str) -> bool:
    """kill -9 backend：PDEATHSIG 带走 server，孤儿 engine 由启动扫描兜底。"""
    print(f"\n=== 场景 1：kill -9 后端（impl={impl}）===")
    backend, pids = _spawn_backend(impl)
    ps_snapshot("spawn 之后", pids)

    server_info = proc_info(pids["server"])
    engine_info = proc_info(pids["engine"])
    if server_info is None or engine_info is None:
        print("  [FAIL] server/engine 未存活")
        return False

    results = [
        _check(
            "server 独占进程组（pgid == pid）",
            server_info["pgid"] == pids["server"],
        ),
        _check(
            "engine 与 server 同进程组（killpg 能整树带走）",
            engine_info["pgid"] == pids["server"],
        ),
    ]

    os.kill(backend.pid, signal.SIGKILL)
    backend.wait(timeout=WAIT_TIMEOUT)
    results.append(
        _check(
            "PDEATHSIG 生效：server 随后端 kill -9 一起消失",
            wait_until_gone(pids["server"]),
        ),
    )
    results.append(
        _check(
            "已知盲区：engine 成孤儿（ppid==1）存活，待启动扫描兜底",
            wait_until_reparented(pids["engine"]),
        ),
    )
    ps_snapshot("kill -9 后端之后", pids)

    from docrestore.ocr.engine_manager import cleanup_stale_ppocr_servers
    cleaned = cleanup_stale_ppocr_servers()
    print(f"  启动扫描清理的进程组: {cleaned}")
    results.append(
        _check(
            "启动扫描命中孤儿 engine 所在进程组",
            engine_info["pgid"] in cleaned,
        ),
    )
    results.append(
        _check("启动扫描后 engine 已被清理", wait_until_gone(pids["engine"])),
    )
    ps_snapshot("启动扫描之后", pids)
    return all(results)


def verify_graceful_path(impl: str) -> bool:
    """优雅关停：backend 主动终止 → server 与 engine 一起消失，无残留。"""
    print(f"\n=== 场景 2：优雅关停（impl={impl}）===")
    backend, pids = _spawn_backend(impl)
    ps_snapshot("spawn 之后", pids)

    if backend.stdin is None or backend.stdout is None:
        print("  [FAIL] backend 管道缺失")
        return False
    backend.stdin.write("terminate\n")
    backend.stdin.flush()
    ack = backend.stdout.readline().strip()
    backend.wait(timeout=WAIT_TIMEOUT)

    results = [
        _check("backend 上报终止完成", ack == "terminated"),
        _check("server 已退出", wait_until_gone(pids["server"])),
        _check("engine 随进程组一起退出（无孤儿）",
               wait_until_gone(pids["engine"])),
    ]
    ps_snapshot("优雅关停之后", pids)
    return all(results)


def main() -> int:
    """按角色分派：verifier 跑验收，其余角色是替身进程。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--role",
        choices=("verifier", "backend", "server", "engine"),
        default="verifier",
    )
    parser.add_argument(
        "--impl", choices=("supervisor", "legacy"), default="supervisor",
        help="supervisor=收口后实现；legacy=改造前模块级实现（旧树对照用）",
    )
    parser.add_argument(
        "--tag", action="append", default=[],
        help="仅用于把匹配关键字塞进 cmdline，程序本身不读取",
    )
    args = parser.parse_args()

    if args.role == "engine":
        run_engine()
        return 0
    if args.role == "server":
        run_server()
        return 0
    if args.role == "backend":
        runner = (
            _backend_supervisor if args.impl == "supervisor"
            else _backend_legacy
        )
        asyncio.run(runner())
        return 0

    if sys.platform != "linux":
        print("本验收依赖 /proc 与 POSIX 信号，仅支持 Linux")
        return 2

    ok = verify_kill9_path(args.impl) and verify_graceful_path(args.impl)
    print(f"\n==== 结论（impl={args.impl}）：{'全部通过' if ok else '存在失败'} ====")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
