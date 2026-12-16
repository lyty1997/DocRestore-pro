<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0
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

### 2.1 历史四层兜底（`engine_manager.py` 第 46–255 行，约 210 行模块级代码）

| 层 | 覆盖场景 | 现状实现 |
|---|---|---|
| A. atexit | uvicorn force-quit / `sys.exit` | `_track_pgid` 注册每 pgid 一个闭包 → `_kill_pgid_sync` |
| B. PDEATHSIG(SIGKILL) | 后端被 `kill -9` | `preexec_fn=_prctl_set_pdeathsig`（ctypes 调 `prctl`） |
| C. SIGHUP handler | 终端关闭 / SSH 断开 | `_sighup_handler`：遍历 `_tracked_pgids` 发 SIGTERM，再转发 SIGTERM 给自己 |
| D. 启动扫描 | 上次 `kill -9` 遗留的 vLLM 孤儿 | `cleanup_stale_ppocr_servers` 遍历 `/proc` 匹配 cmdline |

上表是 #11 收口时的开发入口历史。#46 Linux production 不再用 D 层 cmdline 扫描，
也不再使用 fork 后执行 Python 的 `preexec_fn` / `PDEATHSIG`。它用本文 §5.2 的精确
持久化身份恢复，并用 §5.3 的常驻 liveness-pipe watchdog 覆盖 host 从 spawn 开始到
track / ready 之间的所有 `SIGKILL` 窗口。

### 2.2 三处 spawn / terminate 调用点

| 调用点 | spawn 参数 | terminate 现状 |
|---|---|---|
| `EngineManager._start_ppocr_server` | stdout/stderr PIPE；production 由 watchdog 独占 session 并原样 exec server argv | `killpg(TERM)` → `wait_for(shutdown_timeout)` → `TimeoutError` 升 `killpg(KILL)`；`CancelledError` 也升 KILL 再重抛；`finally` 里 `_untrack_pgid`（#26） |
| `DeepSeekOCR2Engine`（经 `base._start_worker_process`） | stdin/stdout/stderr PIPE、`limit=worker_stdio_buffer_bytes`、`start_new_session=True` | `killpg(TERM)` → `wait_for(worker_terminate_timeout)` → 捕获 `(TimeoutError, Exception)` 后 `killpg(KILL)` |
| `PaddleOCREngine`（同上） | 开发模式保留单进程；production 强制 watchdog 独占进程组 + liveness pipe + lease 登记 | 统一 `terminate_tree` |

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
  [liveness pipe watchdog] as WD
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
POSIX -down-> WD : 父死整组收口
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
    merged_log_fd: int | None = None     # 可选的已打开日志，独占 stdout 与 stderr


@dataclass(frozen=True, slots=True)
class SupervisedProcess:
    """受管子进程句柄。平台实现可继承并追加自己的令牌（如 Windows job handle）。"""
    raw: asyncio.subprocess.Process
    isolate_group: bool                  # spawn 时是否要求独占进程组/作业对象
    cleanup_handle: ProcessCleanupHandle | None = None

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


class ProcessTerminationError(RuntimeError):
    """受管进程树终止或持久所有权摘管未能完整确认。"""

    code = "PROCESS_TERMINATION_UNCONFIRMED"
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
| `spawn` | 按 `stdio` 开管道启动 `argv`；`isolate_group=True` 时子进程独占进程组/作业；Linux `die_with_parent=True` 时强制同时开启 `isolate_group`，由常驻 watchdog 监视 host 持有的 liveness pipe，host 死亡便整组 KILL。**不**自动登记兜底名单（由调用方显式 `track_*`） | 透传 `OSError` / `FileNotFoundError`；`die_with_parent=True` 但未独占组、非 Linux 或 watchdog 契约无法建立时 fail-closed |
| `terminate_tree` | TERM → 最长 `grace_seconds` → KILL；`isolate_group` 决定信号发给整组还是单进程。只有平台实现已经证明整个受管树消失且持久登记已经成功 `untrack` 时才算收口完成，保证“先证实清理、后摘名单”不变式（#26） | 进程已退出且 `untrack` 成功 → 静默返回；被 cancel → 先 KILL 兜底，摘管失败则保留句柄/登记，随后仍重抛原 `CancelledError`；非取消路径的 KILL 确认超时、信号/确认 `OSError`，或进程树已消失但持久 `untrack` 失败 → 保留句柄/兜底登记并抛稳定 `ProcessTerminationError(code=PROCESS_TERMINATION_UNCONFIRMED)` |
| `track_for_emergency_cleanup` | 幂等登记到 atexit + SIGHUP 兜底名单；首次登记时安装 SIGHUP handler | 安装失败（Windows/非主线程）→ `logger.debug`，不阻断 |
| `untrack` | 幂等移除；只有整组已确认消失的正常终止路径才关闭句柄中的 liveness writer | 持久登记移除失败则保留 writer 与内存兜底 |
| `scan_stale` | 按规则扫描全系统残留进程，只查不杀 | 非 Linux 或 `/proc` 不可读 → 返回 `[]` |
| `terminate_stale` | 同步（可在 atexit/signal 上下文调用）TERM → 轮询 grace → KILL | 全部 `OSError` 静默吞（退出路径上 logging 可能已失效） |

### 4.4 与 issue 草案签名的差异

| 差异 | 理由 |
|---|---|
| `spawn` 增加 `die_with_parent` | production ppocr-server / worker 需要 host 死亡时整组收口，开发形态不强制该语义；开关映射到 watchdog，不再映射到 `preexec_fn` |
| `scan_stale` 参数从 `list[str]` 改为 `Sequence[StaleScanRule]` | vLLM 孤儿判定是"cmdline 命中 **且** ppid==1"，纯字符串列表表达不了 |
| 新增 `terminate_stale` | 启动扫描要"扫完就杀"；没有这个原语，`killpg` 会重新漏回 `engine_manager` |
| `terminate_tree` 内部条件 untrack | #26 的不变式（先证实清理、后摘）放进抽象内部；失败时保留内存与持久化登记，调用方无从伪装成功 |

## 5. POSIX 实现语义对照

| 条目 | 现状 | 收口后 | 判定 |
|---|---|---|---|
| ppocr-server TERM→grace→KILL | `_stop_ppocr_server` | `terminate_tree(grace=paddle_server_shutdown_timeout)` | 等价 |
| ppocr-server 取消路径 KILL 后重抛 | 有（#26） | `terminate_tree` 统一实现 | 等价 |
| ppocr-server 先杀后 untrack | `finally: _untrack_pgid` | `terminate_tree` 在确认树消失后的成功路径条件摘管 | **收紧**：持久摘管失败不再伪装完成 |
| DeepSeek worker `killpg` | `except (TimeoutError, Exception)` 兜底 KILL | `terminate_tree(isolate_group=True)` | **收敛**：不再吞非预期异常（原写法会把编程错误伪装成"已处理"，违反不埋雷红线） |
| Paddle worker `terminate()/kill()` | 单进程信号 | 开发模式保留；production 使用 `terminate_tree(isolate_group=True)` | **#46 收紧** |
| worker 取消路径 | 无 KILL 兜底，`CancelledError` 直接穿出 | 统一获得 KILL 兜底后重抛 | **收敛**：与 ppocr-server 对齐，方向安全（原行为会留孤儿 worker） |
| worker 父死收口 | 不设 | production worker 经 liveness watchdog 启动，开发入口不改 | **#46 收紧** |
| `/proc` 扫描双规则 | `is_ppocr or (is_vllm and ppid==1)` | 两条 `StaleScanRule` 取并集 | 等价（同时命中两规则时按第一条计入，与现状 `or` 一致） |

并发/资源纪律沿用 [Python 与资源安全](../../../.agents/rules/python-coding-rules.md)：`stdout`/`stderr` 开了 PIPE 就必须有 drain 协程（drain 仍归调用方，因为 ppocr-server 的 stderr 在 ready 前后有独占读者切换，抽象层不该知道这件事）。

### 5.1 进程级状态的归属

atexit 与信号处理天然是进程级的，但 Protocol 是实例方法。取舍：

- 兜底名单（pgid → atexit 闭包）放**实例**属性 → 测试可隔离，不需要 test-only 的全局 reset。
- SIGHUP handler 放**模块级**函数 + 模块级"已安装"标志，遍历 `WeakSet[PosixProcessSupervisor]` 里所有存活实例的名单 → 两个实例并存时不会互相覆盖 handler（现状是单例，不存在该问题；抽象后必须显式处理）。
- `default_supervisor()` 返回进程级懒加载单例，`EngineManager` / worker 引擎构造参数 `supervisor: ProcessSupervisor | None = None` 默认取它 —— 与 `storage.default_roots()` 同一注入套路。

### 5.2 #46 production 持久化所有权

`runtime-host` 在获得 `tasks-root/runtime-host.lock` 的排他 `flock` 后，把同一进程级
supervisor 绑定到 `runtime-host.processes.json`。登记用同目录临时文件 `fsync` 后
`os.replace` 并再 `fsync` 目录；只接受当前 euid 所有、单链接的普通文件。
`runtime-host.processes.json` 是恢复授权的唯一真相源；lease inode 只承担 `flock` 与当前实例诊断。
恢复不得依赖 lease JSON 内容，因为 host 可能在 registry 原子提交后、诊断覆盖前被 SIGKILL，旧诊断
与新 registry 不存在可原子提交的跨文件事务。新 host 必须校验 registry 自身 schema、owner、release、
boot 与当前 lease device/inode；build id 是格式受校验的审计字段，不参与恢复授权，同一 release scope
原地升级可回收旧 build。lease JSON 缺失、污染或仍指向前一实例不影响安全恢复。

每个独占组记录组长及已观测成员的 `pid/starttime/pgid/sid/uid`。初始 track 至少固定组长；
Paddle server 完成真实 ready 后再次 track，把已 fork 的 EngineCore 收入指纹。重启恢复只在
同一 boot 的 registry owner 已死且至少一个已登记成员仍精确存在时定向 `killpg`；TERM 与 KILL
两个阶段各自发送前都重新验证，TERM 后全部已登记成员消失便不得再向复用的同数字 PGID 发 KILL。
无匹配成员时视为旧组已消失或组号复用，不发信号。production 路径不读 cmdline，也不使用
`scan_stale()` 的全局关键字规则。

进程内的 atexit/SIGHUP 名单保存并刷新同一 `ManagedProcessGroup` 身份快照，而不是裸 PGID。
SIGHUP 发 TERM、atexit 发 TERM 和宽限后发 KILL 前都至少要求一个已保存成员精确命中当前 `/proc`；
否则 fail-safe 跳过信号并把持久化登记留给下一次启动判断。

production 的 `track_for_emergency_cleanup` 必须按“registry 原子提交并返回 snapshot →
`atexit.register` → 发布进程内 snapshot/callback”的顺序执行。`atexit.register` 失败时启动原样失败，
但不得回滚已经提交的 registry；下一 host 仍须能恢复这组进程。重复 track 先刷新 registry，再让既有
callback 在执行时读取最新 snapshot，不能把 ready 前只含 leader 的旧 snapshot 固化进闭包。
`terminate_tree` 获取 snapshot 的顺序固定为进程内 snapshot → registry 已提交 snapshot → 现场 `/proc`
采集，覆盖“registry 已提交、callback 尚未发布”窗口内 leader 已退但已登记孙进程仍活的情形。

同步恢复/atexit helper 在 SIGKILL 后还要有界轮询保存身份与当前 PGID，返回明确的 confirmed bool；
atexit 可忽略该返回值，但 registry 恢复收到 `false` 必须保留旧登记并拒绝启动，不能在信号刚投递时
立刻单次探测并制造调度相关的假失败或假成功。
production track 的提交顺序固定为：先采集一次快照并原子提交 registry，再用同一快照注册 atexit、
发布内存名单并安装 SIGHUP handler。`atexit.register` 或后续发布失败不得撤销已提交 registry；
`terminate_tree` 必须能从 registry 取回该快照，下一 host 也必须能恢复，避免“进程已启动但还没有
持久所有权”的强杀窗口。同步恢复终止器在 KILL 后有界轮询并返回确认结果；未确认时 registry 保留并
拒绝新 host 启动，不能靠调用后立即抽样制造调度假失败或假成功。

### 5.3 #46 Linux 常驻 liveness watchdog

`die_with_parent=True` 仅允许与 `isolate_group=True` 同时使用，且 Linux 实现必须走固定
watchdog；无法建立该拓扑时拒绝 spawn，不降级为普通子进程。host 先用
`pipe2(O_CLOEXEC)` 建立专用 liveness pipe，只把 read fd 通过 `pass_fds` 交给以控制面
`sys.executable -B -I -m docrestore.supervisor.watchdog` 启动的 watchdog；write fd 封装在
`SupervisedProcess.cleanup_handle` 中，不放入按 PID 索引的旁路 map。

watchdog 是 session / process-group leader，不使用 `preexec_fn`。它先把 read fd 设为非阻塞并
确认 host writer 存在，再用 `Popen` 原样传递目标 argv；目标继承 watchdog 的 cwd、
stdin/stdout/stderr 与调用方指定的 env，但 `close_fds=True` 确保目标及其孙进程都不持有
liveness read fd。watchdog 自身捕获 SIGTERM 但不退出，exec 后的目标恢复系统默认
信号处置。这保证 host 正常 TERM 整组时 watchdog 仍能收割目标。

`expected_parent_pid=1` 是合法协议值：直接作为容器 PID namespace init 运行的 `runtime-host`
本身就是 PID 1，并非“父进程未知”或孤儿标记。watchdog 对该形态仍同时要求当前 `PPID` 与
`expected_parent_pid` 精确相等且专用 liveness pipe 的 writer 存活；任一条件不成立仍立即整组
fail-closed。参数解析只拒绝小于 1 的 PID，不因 host 位于 namespace 根而放宽身份或 EOF 检查。

pipe EOF 或 watchdog 发现预期父 PID 已消失时，立即向自身进程组发 SIGKILL，
覆盖 fork/exec、spawn 返回、registry track 与 ready 之间的所有 host `SIGKILL` 窗口。
目标先行退出时，watchdog 先对同组其余成员 TERM，有界等待后 KILL，然后镜像
目标的退出码或恢复默认 handler 后向自身转发目标的终止信号。它不写 stdout，
stderr 也不携带 argv、env、路径或异常正文。

watchdog 只能为 `signal.valid_signals()` 中可由 Python 配置且非 `SIGKILL` / `SIGSTOP` 的信号恢复默认
handler 并解除阻塞。`SIGKILL` 不可捕获或屏蔽，Linux 32/33 等 libc 保留信号也不能交给
`signal.signal()`；这些信号必须跳过 handler/mask 操作并直接向自身转发。所有路径都必须让外层观察到
目标的原始负信号返回码，不能把 OOM、外部强杀或保留信号终止改报成 watchdog 内部 125。

host 只在 `terminate_tree` 已证明整组消失并完成持久化 untrack 后关闭 writer。spawn
失败或被取消时 host 关闭管道两端；若 watchdog 已存在，writer 关闭会驱动它立即整组
收口。registry 中的稳定 leader 因此是 watchdog，listener 与 ready 后孙进程仍按同一
PGID/SID 归属。

`terminate_tree` 对独占组不以组长 `wait()` 作为整树完成：组长先退但忽略 TERM 的孙进程
仍存活时，宽限到期后必须向整组 KILL，并等 `/proc` 证明无非 zombie 组成员后才能
untrack。若信号失败、无法确认整组消失或持久摘管失败，内存兜底与持久化登记都必须保留。取消路径中的
摘管失败也不得改写原 `CancelledError`；调用方可用同一句柄继续确认并锁存所有权失败。其余“进程或
所有权不能证明已收口”的路径必须 fail-loud 抛 `ProcessTerminationError`，不能只写 debug 后正常返回。
异常正文固定为稳定 code，不携带 argv、路径或第三方输出。

Paddle worker/server 调用链不得把该异常当作普通 shutdown warning：worker 与 server 的受管句柄必须
保留，`EngineManager` 记录不可恢复的 termination failure latch，并在当前 manager 的后续 `ensure()`
进入任何快速路径或 spawn 前再次抛 `ProcessTerminationError`。即使稍后的 best-effort shutdown 终于确认
旧组消失，本 manager 也不能重建；只有完整重启 host、重新取得 lease 并执行启动恢复后才能创建下一组。
这样不会在旧组状态未知时叠加第二套 worker/server 或第二份 GPU 占用。

取消可能先落在 worker 的 graceful command，也可能落在 `terminate_tree` 内部。前者必须跳过剩余 graceful
等待，立即用原受管句柄进入强制终止；后者在传播 `CancelledError` 前后仍须用同一句柄完成一次有界确认。
只有确认整组已经消失的路径才能清除 worker/server 句柄；确认本身失败或再次被取消时，调用方必须保留
句柄并锁存 termination failure。`CancelledError` 的传播不构成放弃进程所有权的授权。

#46 的持久化恢复仅对 Paddle-only 实际拓扑成立：server ready 后刷新所有当时存在的
EngineCore，每次 worker/server 重建后再刷新。任意未来 provider 若能在 ready 后生成持久孙进程，
须重新证明所有权链。无任何旧成员指纹命中时不得凭 PGID/SID/uid 杀组，因为新 session
可在 PID 复用后获得同一数值；这一边界选择 fail-safe，而非误杀另一实例。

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
| 开发模式 worker 补父死收口 | #46 仅收紧 production；源码开发入口不改变现有调试语义 |
| `psutil` 替代 `/proc` 扫描 | 架构文档提到 Windows 侧可用 psutil 统一；本期不引新依赖，Linux 保持 `/proc` |

## 8. 测试与验收

### 8.1 单测（新增 `tests/supervisor/`）

- `terminate_tree` 时序：TERM → grace → KILL；进程在 grace 内退出则**不**升级 KILL；`isolate_group` 决定 killpg vs terminate；`ProcessLookupError` 仅在确认已消失时静默；`CancelledError` 先 KILL 再重抛；untrack 在确认之后（#26 不变式）。
- KILL 后确认超时与信号/确认 `OSError` 都抛稳定 `ProcessTerminationError`，且兜底登记保持；Paddle worker/server 编排测试还须证明异常不被 warning 分支吞掉、失败 manager 不再调用 `create_engine` / `spawn`。
- `track/untrack` 幂等：重复 track 只注册一次 atexit，但会刷新已保存成员；untrack 未登记过不抛。
- ownership 故障注入：registry 当前空记录提交后、lease 诊断覆盖前 host 死亡可在下次启动自愈且不发
  信号；lease 诊断污染不影响恢复；registry 的 release/lease inode 漂移或同 boot owner 仍活时必须
  拒绝；同一 release scope 的跨 build 恢复必须成功并把审计字段替换为当前 build。
- track 故障注入：registry 组快照提交后、atexit/内存发布前强杀或 `atexit.register` 抛错，登记仍保留；
  leader 随后退出但已登记孙进程仍存时，当前 terminate 或下一 host 都能使用同一快照定向回收。
- PGID 复用守卫：无保存身份命中时 atexit/SIGHUP/恢复都不发信号；至少一个成员命中时允许 TERM；
  TERM 与 KILL 之间身份全部失配时禁止 KILL；重复 track 后使用刷新后的成员快照。
- `scan_stale`：ppocr 本体命中、vLLM 孤儿（ppid==1）命中、vLLM 非孤儿（ppid≠1）不命中、非 Linux 返回空、`/proc` 读失败返回空。
- `spawn`：`StdioSpec` 正确映射到 PIPE / `limit`；`die_with_parent` 使用固定
  `sys.executable -B -I -m docrestore.supervisor.watchdog` argv、`pass_fds=(read_fd,)`、
  `close_fds=True` 与独占 session，且 kwargs 中不存在 `preexec_fn`。
- SIGHUP handler：多实例并存时两个实例的名单都被清理。

### 8.2 迁移的既有测试

`tests/ocr/test_engine_manager.py`（`TestKillPgidSync` / track/untrack / `_extract_paddleocr_pgid` / `cleanup_stale_*`，约 300 行）与 `tests/ocr/test_stop_ppocr_cancel_26.py` 打桩在模块级函数上，随实现迁到 `tests/supervisor/`；`engine_manager` 侧保留**编排断言**（drain 挂起时机、句柄清空），改为对 spy supervisor 断言。

### 8.3 实机 watchdog 验证

真实进程测试在隔离 control tree 中以 `-I -m` 导入已安装 watchdog，不依赖
editable checkout 或 `PYTHONPATH`。判据：

| 判定 | 覆盖的层 |
|---|---|
| watchdog 独占进程组（pgid == sid == pid） | 进程组隔离 |
| 目标与 fork 孙进程同组，且不持有 liveness fd | watchdog 可观测 EOF，killpg 可整树带走 |
| target fork 之前真实 `SIGKILL` host | watchdog 恢复运行后不启动 target，整组消失 |
| target 及孙进程已存在后真实 `SIGKILL` host | pipe EOF 当下收口 watchdog/target/孙进程 |
| `expected_parent_pid=1` + 真实 liveness pipe | 容器 namespace init 可启动目标；writer EOF 仍判定 parent lost |
| 目标正常退出或被信号终止 | watchdog 镜像退出码/信号 |
| 目标先退但孙进程忽略 TERM | watchdog 有界 TERM 后 KILL，确认整组消失 |

production ownership 的次启恢复仍作为 watchdog 故障或内核/硬件级中断后的
最后一层，但正常 host `SIGKILL` 不再以“故意留孤儿等下次启动”为期望行为。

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
