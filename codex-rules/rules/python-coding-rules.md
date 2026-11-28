<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# Python 编码与资源安全

## 编码

- 函数参数、返回值和容器元素完整标注类型；`Any` 须说明理由。外部请求、配置、用户输入与文件解析结果
  用 Pydantic `BaseModel` 校验。
- 资源用上下文管理器或 `try/finally` 回收；SQL 参数化，子进程列表传参且禁用 `shell=True`。
  `eval` / `exec` 仅限有说明的安全沙箱。
- 新功能用 `pytest` / `pytest-asyncio` 验证行为；核心模块覆盖率目标不低于 80%。

## 生命周期

- `asyncio.create_task` 保存引用，shutdown 时 cancel；每次 cancel 后 await / gather。HTTP client、DB 与 WebSocket 订阅
  提供幂等关闭；长期线程 join，executor 用 `with` 或 `shutdown(wait=True)`。
- 长期子进程设置 `start_new_session=True`，Linux 尽量设置 `PDEATHSIG(SIGKILL)`；PIPE 持续 drain。
- 应用 shutdown 顺序：取消用户后台 task → 关闭 manager → 取消长循环 → 同步资源清理 → 关闭 pipeline
  → 关闭 DB。
- shell 启动脚本保留 `trap cleanup EXIT INT TERM`、SIGKILL fallback 与二次 Ctrl+C 强杀路径。
