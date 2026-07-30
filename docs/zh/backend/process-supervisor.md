<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# ProcessSupervisor 抽象与 POSIX 实现（#11 / Pro P0.3）

> 状态：已实现（2026-07-26，签名与本文一致）
> 关联：[pro-architecture.md](../pro-architecture.md) §5.1、issue #11（父 issue #8）、[ocr.md](ocr.md)、
> [Windows/WSL2 产品架构](../windows-wsl2-product-architecture.md)
>
> Windows 首版的 FastAPI/Pipeline/OCR 全部运行在 WSL2 内，因此直接复用本文已实现的 POSIX
> Supervisor。Windows Launcher 对 `wsl.exe` 和产品发行版的管理属于外层生命周期，不扩进本 Protocol；
> Job Object 仅保留给未来 Windows 原生兼容轨。

## 1. 范围与目标

把散落在 `ocr/` 里的 POSIX 进程管理收进单一抽象，让调用方只依赖接口：

- **收口对象**：`engine_manager.py` 模块级四层兜底、ppocr-server 启停、两个 OCR worker 的启动与终止。
- **不改行为**：Linux 侧对外可观察行为不变（信号时序、兜底覆盖面、日志语义），这是本期唯一的硬验收线。
- **保留跨平台形状**：接口不出现 `pgid` / `killpg` / `SIGHUP` 等 POSIX 词汇；未来若落 Windows
  原生进程树，可增加 Job Object 实现，但它不是 WSL 首版前置。

非目标：不做进程池、不做重启策略、不接管 `privacy/ner_install.py` 与 `output/exporters/base.py`（见 §7）。

## 2. 现状盘点

### 2.1 四层兜底（`engine_manager.py` 第 46–255 行，约 210 行模块级代码）

| 层 | 覆盖场景 | 现状实现 |
|---|---|---|
| A. atexit | uvicorn force-quit / `sys.exit` | `_track_pgid` 注册每 pgid 一个闭包 → `_kill_pgid_sync` |
| B. PDEATHSIG(SIGKILL) | 后端被 `kill -9` | `preexec_fn=_prctl_set_pdeathsig`（ctypes 调 `prctl`） |
| C. SIGHUP handler | 终端关闭 / SSH 断开 | `_sighup_handler`：遍历 `_tracked_pgids` 发 SIGTERM，再转发 SIGTERM 给自己 |
| D. 启动扫描 | 上次 `kill -9` 遗留的 vLLM 孤儿 | `cleanup_stale_ppocr_servers` 遍历 `/proc` 匹配 cmdline |

残存盲区（现状文档已记录，本期不改变）：后端被 SIGKILL 时 ppocr-server 被 PDEATHSIG 杀掉，但它 fork 的 vLLM EngineCore 未继承 PDEATHSIG → 靠 D 下次启动兜底。

### 2.2 三处 spawn / terminate 调用点

| 调用点 | spawn 参数 | terminate 现状 |
|---|---|---|
| `EngineManager._start_ppocr_server` | stdout/stderr PIPE、`start_new_session=True`、`preexec_fn=PDEATHSIG` | `killpg(TERM)` → `wait_for(shutdown_timeout)` → `TimeoutError` 升 `killpg(KILL)`；`CancelledError` 也升 KILL 再重抛；`finally` 里 `_untrack_pgid`（#26） |
| `DeepSeekOCR2Engine`（经 `base._start_worker_process`） | stdin/stdout/stderr PIPE、`limit=worker_stdio_buffer_bytes`、`start_new_session=True` | `killpg(TERM)` → `wait_for(worker_terminate_timeout)` → 捕获 `(TimeoutError, Exception)` 后 `killpg(KILL)` |
| `PaddleOCREngine`（同上） | 同上，但 `start_new_session=False` | `proc.terminate()` → `wait_for(...)` → 捕获 `(TimeoutError, ProcessLookupError, OSError)` 后 `proc.kill()` |

三者语义高度重合（TERM → grace → KILL），差别只在**信号发给进程组还是单进程**、以及 except 子句宽窄不一。这正是收口的价值点。

## 3. 组件图

```plantuml
@startuml
skinparam componentStyle rectangle
skinparam defaultTextAlignment center
skinparam nodesep 25
skinparam ranksep 45

package "调用方（ocr/ + api/）" {
  [EngineManager\nppocr-server 启停] as EM
  [WorkerBackedOCREngine\nworker 启停] as WORKER
  [api.app lifespan\n启动扫描] as APP
}

package "docrestore.supervisor" {
  interface "ProcessSupervisor\n(Protocol)" as SUP
  [SupervisedProcess / StdioSpec\nStaleScanRule / StaleProcess] as TYPES
  [PosixProcessSupervisor] as POSIX
  [WindowsProcessSupervisor\n(原生兼容轨，未排期)] as WIN
}

package "OS 原语（仅实现类可见）" {
  [start_new_session + killpg] as PG
  [prctl PDEATHSIG] as PD
  [atexit + SIGHUP] as SIG
  [/proc 扫描/] as PROC
  [Job Object] as JOB
}

EM -down-> SUP
WORKER -down-> SUP
APP -down-> SUP
SUP .right.> TYPES : 使用数据类型
POSIX -up-|> SUP
WIN -up-|> SUP

POSIX -down-> PG : 进程树整体终止
POSIX -down-> PD : 父死子亡
POSIX -down-> SIG : 紧急兜底
POSIX -down-> PROC : 残留扫描
WIN -down-> JOB

note right of WIN
  P1 接入点：一击全灭 +
  KILL_ON_JOB_CLOSE
  天然覆盖 kill -9 场景
end note

note left of SUP
  接口不出现 pgid /
  信号量 / SIGHUP
  等 POSIX 词汇
end note
@enduml
```

## 4. 冻结 API

模块位置 `backend/docrestore/supervisor/`（与 `storage/` 平级）：`base.py` 放协议与数据类型，`posix.py` 放实现。

### 4.1 数据类型

```python
@dataclass(frozen=True, slots=True)
class StdioSpec:
    """子进程三条标准流是否走管道，以及 StreamReader 单行上限。"""
    stdin: bool = False
    stdout: bool = False
    stderr: bool = False
    buffer_limit: int | None = None      # None = asyncio 默认 64KB


@dataclass(frozen=True, slots=True)
class SupervisedProcess:
    """受管子进程句柄。平台实现可继承并追加自己的令牌（如 Windows job handle）。"""
    raw: asyncio.subprocess.Process
    isolate_group: bool                  # spawn 时是否要求独占进程组/作业对象

    @property
    def pid(self) -> int: ...
    @property
    def returncode(self) -> int | None: ...
    @property
    def stdin(self) -> asyncio.StreamWriter | None: ...
    @property
    def stdout(self) -> asyncio.StreamReader | None: ...
    @property
    def stderr(self) -> asyncio.StreamReader | None: ...
    async def wait(self) -> int: ...


@dataclass(frozen=True, slots=True)
class StaleScanRule:
    """残留进程匹配规则：all_of 全部命中 cmdline 才算命中。"""
    all_of: tuple[str, ...]
    require_orphan: bool = False         # 仅当父进程已是 init 才算残留


@dataclass(frozen=True, slots=True)
class StaleProcess:
    """扫描命中的残留进程。group_token 由实现解释（POSIX = pgid）。"""
    pid: int
    group_token: int
    cmdline: str
```

### 4.2 Protocol

```python
class ProcessSupervisor(Protocol):
    async def spawn(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdio: StdioSpec,
        isolate_group: bool = False,
        die_with_parent: bool = False,
    ) -> SupervisedProcess: ...

    async def terminate_tree(
        self, proc: SupervisedProcess, *, grace_seconds: float,
    ) -> None: ...

    def track_for_emergency_cleanup(self, proc: SupervisedProcess) -> None: ...
    def untrack(self, proc: SupervisedProcess) -> None: ...

    def scan_stale(self, rules: Sequence[StaleScanRule]) -> list[StaleProcess]: ...
    def terminate_stale(
        self, stale: StaleProcess, *, grace_seconds: float = 3.0,
    ) -> None: ...
```

### 4.3 每方法契约

| 方法 | 语义 | 失败形态 |
|---|---|---|
| `spawn` | 按 `stdio` 开管道启动 `argv`；`isolate_group=True` 时子进程独占进程组/作业；`die_with_parent=True` 时父进程死亡触发内核强杀子进程。**不**自动登记兜底名单（由调用方显式 `track_*`，保持"谁 spawn 谁负责"可读） | 透传 `OSError` / `FileNotFoundError`，不吞 |
| `terminate_tree` | TERM → 最长 `grace_seconds` → KILL；`isolate_group` 决定信号发给整组还是单进程。**内部 `finally` 调用 `untrack`**，保证"先杀后摘名单"不变式（#26） | 进程已退出 → 静默返回；被 cancel → 先 KILL 兜底再重抛 `CancelledError`；其余 `OSError` → `logger.debug` 后返回 |
| `track_for_emergency_cleanup` | 幂等登记到 atexit + SIGHUP 兜底名单；首次登记时安装 SIGHUP handler | 安装失败（Windows/非主线程）→ `logger.debug`，不阻断 |
| `untrack` | 幂等移除；未登记过也不报错 | 无 |
| `scan_stale` | 按规则扫描全系统残留进程，只查不杀 | 非 Linux 或 `/proc` 不可读 → 返回 `[]` |
| `terminate_stale` | 同步（可在 atexit/signal 上下文调用）TERM → 轮询 grace → KILL | 全部 `OSError` 静默吞（退出路径上 logging 可能已失效） |

### 4.4 与 issue 草案签名的差异

| 差异 | 理由 |
|---|---|
| `spawn` 增加 `die_with_parent` | ppocr-server 设 PDEATHSIG、两个 worker 不设。无此开关就得二选一改变现状行为 |
| `scan_stale` 参数从 `list[str]` 改为 `Sequence[StaleScanRule]` | vLLM 孤儿判定是"cmdline 命中 **且** ppid==1"，纯字符串列表表达不了 |
| 新增 `terminate_stale` | 启动扫描要"扫完就杀"；没有这个原语，`killpg` 会重新漏回 `engine_manager` |
| `terminate_tree` 内部 untrack | #26 的不变式（先杀后摘）放进抽象内部，调用方无从写错 |

## 5. POSIX 实现语义对照

| 条目 | 现状 | 收口后 | 判定 |
|---|---|---|---|
| ppocr-server TERM→grace→KILL | `_stop_ppocr_server` | `terminate_tree(grace=paddle_server_shutdown_timeout)` | 等价 |
| ppocr-server 取消路径 KILL 后重抛 | 有（#26） | `terminate_tree` 统一实现 | 等价 |
| ppocr-server 先杀后 untrack | `finally: _untrack_pgid` | `terminate_tree` 内 `finally: untrack` | 等价 |
| DeepSeek worker `killpg` | `except (TimeoutError, Exception)` 兜底 KILL | `terminate_tree(isolate_group=True)` | **收敛**：不再吞非预期异常（原写法会把编程错误伪装成"已处理"，违反不埋雷红线） |
| Paddle worker `terminate()/kill()` | 单进程信号 | `terminate_tree(isolate_group=False)` | 等价 |
| worker 取消路径 | 无 KILL 兜底，`CancelledError` 直接穿出 | 统一获得 KILL 兜底后重抛 | **收敛**：与 ppocr-server 对齐，方向安全（原行为会留孤儿 worker） |
| worker PDEATHSIG | 不设 | 仍不设（`die_with_parent=False`） | 等价（增强项登记为后续） |
| `/proc` 扫描双规则 | `is_ppocr or (is_vllm and ppid==1)` | 两条 `StaleScanRule` 取并集 | 等价（同时命中两规则时按第一条计入，与现状 `or` 一致） |

并发/资源纪律沿用 `codex-rules`：`stdout`/`stderr` 开了 PIPE 就必须有 drain 协程（drain 仍归调用方，因为 ppocr-server 的 stderr 在 ready 前后有独占读者切换，抽象层不该知道这件事）。

### 5.1 进程级状态的归属

atexit 与信号处理天然是进程级的，但 Protocol 是实例方法。取舍：

- 兜底名单（pgid → atexit 闭包）放**实例**属性 → 测试可隔离，不需要 test-only 的全局 reset。
- SIGHUP handler 放**模块级**函数 + 模块级"已安装"标志，遍历 `WeakSet[PosixProcessSupervisor]` 里所有存活实例的名单 → 两个实例并存时不会互相覆盖 handler（现状是单例，不存在该问题；抽象后必须显式处理）。
- `default_supervisor()` 返回进程级懒加载单例，`EngineManager` / worker 引擎构造参数 `supervisor: ProcessSupervisor | None = None` 默认取它 —— 与 `storage.default_roots()` 同一注入套路。

## 6. 调用点改造清单

| 文件 | 改动 |
|---|---|
| `ocr/engine_manager.py` | 删除模块级四层兜底（约 210 行）；`_start_ppocr_server` 改 `supervisor.spawn(...)` + `track_for_emergency_cleanup`；`_stop_ppocr_server` 改 `terminate_tree`；`cleanup_stale_ppocr_servers` 保留为**领域包装**（它持有 paddleocr/vLLM 的匹配知识），内部 `scan_stale` + `terminate_stale` |
| `ocr/base.py` | `_start_worker_process` 改 `supervisor.spawn(stdio=StdioSpec(...))`；`self._process` 类型改 `SupervisedProcess | None`；`shutdown` 直接调 `terminate_tree`，删除抽象方法 `_terminate_process` |
| `ocr/deepseek_ocr2.py` | 删除 `_terminate_process`；`_start_new_session` 改名 `_isolate_process_group`（去 POSIX 词汇） |
| `ocr/paddle_ocr.py` | 删除 `_terminate_process` |
| `ocr/router.py` | `create_engine` 透传 supervisor（可选参数） |
| `api/app.py` | 启动扫描调用点签名不变（仍 `asyncio.to_thread(cleanup_stale_ppocr_servers)`） |

**不留兼容 shim**：模块级 `_track_pgid` / `_kill_pgid_sync` 等直接删除。留薄壳会出现"两个入口做同一件事"，属于典型的埋雷。代价是打桩在这些函数上的测试要迁移（见 §8）。

## 7. 不在本期范围

| 项 | 原因 |
|---|---|
| Windows Job Object 实现 | WSL 首版不需要；留给 Windows 原生兼容轨，本文只保证接口形状能容纳 |
| `privacy/ner_install.py` 的 killpg | issue #11 未列入；它是 pip 安装子进程，生命周期语义不同（一次性任务 vs 常驻服务），单独评估 |
| `output/exporters/base.py` `_kill_export_group` | 同步 `subprocess.Popen` + `communicate` 超时模型，与 async Protocol 形状不匹配，强收会把两套模型糅在一起 |
| worker 补 PDEATHSIG | 是增强不是收口，会改变现状行为，另开 issue |
| `psutil` 替代 `/proc` 扫描 | 架构文档提到 Windows 侧可用 psutil 统一；本期不引新依赖，Linux 保持 `/proc` |

## 8. 测试与验收

### 8.1 单测（新增 `tests/supervisor/`）

- `terminate_tree` 时序：TERM → grace → KILL；进程在 grace 内退出则**不**升级 KILL；`isolate_group` 决定 killpg vs terminate；`ProcessLookupError` 静默；`CancelledError` 先 KILL 再重抛；untrack 在 KILL 之后（#26 不变式）。
- `track/untrack` 幂等：重复 track 只注册一次 atexit；untrack 未登记过不抛。
- `scan_stale`：ppocr 本体命中、vLLM 孤儿（ppid==1）命中、vLLM 非孤儿（ppid≠1）不命中、非 Linux 返回空、`/proc` 读失败返回空。
- `spawn`：`StdioSpec` 正确映射到 PIPE / `limit`，`isolate_group` / `die_with_parent` 正确映射到 `start_new_session` / `preexec_fn`。
- SIGHUP handler：多实例并存时两个实例的名单都被清理。

### 8.2 迁移的既有测试

`tests/ocr/test_engine_manager.py`（`TestKillPgidSync` / track/untrack / `_extract_paddleocr_pgid` / `cleanup_stale_*`，约 300 行）与 `tests/ocr/test_stop_ppocr_cancel_26.py` 打桩在模块级函数上，随实现迁到 `tests/supervisor/`；`engine_manager` 侧保留**编排断言**（drain 挂起时机、句柄清空），改为对 spy supervisor 断言。

### 8.3 实机等价验证（本期唯一必须真跑的一条）

`scripts/verify_supervisor_orphan.py` 用**真实进程 + 真实信号**验证四层兜底，
不需要 GPU / vLLM：三层替身复现 ppocr-server 的进程形态，且替身 cmdline 带的是真实
匹配关键字（`paddleocr genai_server` / `VLLM::EngineCore`），所以 `/proc` 扫描命中的
是真 cmdline 而非打桩。

```bash
python scripts/verify_supervisor_orphan.py                # 收口后
python scripts/verify_supervisor_orphan.py --impl legacy   # 改造前（旧树对照）
```

判据（两种实现必须逐条一致）：

| 判定 | 覆盖的层 |
|---|---|
| server 独占进程组（pgid == pid） | 进程组隔离 |
| engine 与 server 同进程组 | killpg 能整树带走 |
| `kill -9` 后端 → server 被内核带走 | B 层 PDEATHSIG |
| engine 成孤儿（ppid==1）存活 | 已知盲区，与 §2.1 记录一致 |
| 启动扫描命中孤儿所在进程组并清理干净 | D 层 |
| 优雅关停 → server 与 engine 一起消失 | terminate_tree 整组终止 |

2026-07-26 实测：收口后与改造前（worktree 检出 `1143303`）各跑一轮，**7 条判定输出
完全一致**（`diff` 无差异），两轮结束后 `ps` 无残留替身。

替身构造上的坑（已修，见脚本注释）：engine 替身最初往继承来的 stdout 管道写日志，
backend 被 `kill -9` 后读端关闭 → 下一次写吃 SIGPIPE 直接死掉，把"孤儿存活 → 靠启动
扫描兜底"这条要验的性质掩盖成"看起来自己就清理干净了"。改为 `DEVNULL` 后结论稳定。

### 8.4 门禁

`bash scripts/check_quality.sh` 全绿（`mypy --strict` + `ruff` + 全量 pytest + 文档链接 + 图编译）。
本机 pytest 一步因 editable 安装指向另一个 checkout 而 `ModuleNotFoundError`，属
[已知环境坑](../known-issues.md)；真实回归信号用
`PYTHONPATH=backend python -m pytest`（2026-07-26：2077 passed / 29 skipped）。

## 9. 工程度自评

**刚刚好**。判据：

- 不是过度工程——接口只有 6 个方法，全部对应现存调用点，没有一个"将来可能用得上"的方法；Windows 实现只留形状不写代码。
- 不是欠工程——若只把三处 terminate 抽成一个函数而不引进程句柄类型，`pgid`/`killpg` 仍会散在 `ocr/` 里，P1 Windows 时得重做一遍。
- 主要成本在测试迁移（约 300 行），这是"不留兼容 shim"的必然代价，也是收口是否真的完成的检验。

实现后的实际规模：`supervisor/` 新增 2 个模块（`base.py` 198 行 + `posix.py` 400 行），
`engine_manager.py` 净减 187 行（+71 / -258），两个引擎子类各删掉一份
`_terminate_process`；测试
净增 29 例（迁走 16 例、新增 45 例），全部落在 `tests/supervisor/`（36 例）与
`engine_manager` 的编排断言（9 例）。

## 10. 相关文档

- [pro-architecture.md](../pro-architecture.md) §5.1 —— ProcessSupervisor 在 Pro 路线里的位置
- [Windows/WSL2 产品架构](../windows-wsl2-product-architecture.md) —— WSL 内 POSIX 与 Windows 外壳的
  生命周期边界
- [storage.md](storage.md) —— 同批 P0 平台抽象（#9），注入套路与文档结构对齐
- [ocr.md](ocr.md) —— 引擎生命周期与 worker 协议现状
- [known-issues.md](../known-issues.md) —— #26（先杀后摘名单）、#38（stdout drain 时机）
