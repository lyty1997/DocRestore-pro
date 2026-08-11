<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# Python 编码与资源安全

## Python

- 所有函数签名完整标注参数和返回值类型；禁止无说明使用 `Any`，泛型容器标注元素类型，例如 `list[str]`。
- 外部输入（API 请求、用户输入、配置、文件解析结果）必须用 Pydantic `BaseModel` 校验。
- 文件、数据库连接、网络会话和锁必须用 `with`、`async with`、`contextlib.closing` 或 `try/finally` 管理。
- 禁止拼接 SQL；禁止 `eval()` / `exec()`，除非有明确安全沙箱和注释说明。
- 子进程调用禁止 `shell=True`，使用列表形式传参。
- 日志和输出禁止打印密钥、token、密码等敏感信息。
- 测试使用 `pytest` + `pytest-asyncio`；新功能必须有单元测试，核心模块目标覆盖率不低于 80%。

## 并发与资源生命周期

- 禁止裸 `asyncio.create_task(coro())`；必须保存引用，并在 shutdown 时 `cancel` 后 `await` / `gather`。
- `task.cancel()` 后必须 await，避免 pending task 被销毁。
- 长生命周期子进程设置 `start_new_session=True`，并在 Linux 下尽量设置 `PDEATHSIG(SIGKILL)`。
- `stdout=PIPE` / `stderr=PIPE` 必须持续 drain，避免 pipe buffer 写满导致子进程卡死。
- shutdown 顺序固定为：取消用户后台 task、关闭 manager、取消长循环、同步资源清理、关闭 pipeline、关闭 DB。
- 长期线程必须 join；`ThreadPoolExecutor` 必须用 `with` 或 `shutdown(wait=True)`。
- HTTP client、数据库和 WebSocket 订阅必须有幂等关闭或取消链路。
- shell 启动脚本必须有 `trap cleanup EXIT INT TERM`，并提供 SIGKILL fallback 与二次 Ctrl+C 强杀路径。
