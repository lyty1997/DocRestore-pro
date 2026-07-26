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

"""残留扫描：``/proc`` 解析与 ``StaleScanRule`` 匹配语义（#11）。

原 ``tests/ocr/test_engine_manager.py::TestExtractPaddleocrPgid`` 迁移并扩展：
规则化之后要额外覆盖"孤儿要求"的两侧（ppid==1 命中 / ppid≠1 不命中）——
后者是"别家还活着的 vLLM 不能误杀"这条安全线。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from docrestore.supervisor.base import StaleScanRule
from docrestore.supervisor.posix import PosixProcessSupervisor

# ``supervisor`` fixture 见 conftest.py

PPOCR_RULE = StaleScanRule(all_of=("paddleocr", "genai_server"))
ORPHAN_VLLM_RULE = StaleScanRule(
    all_of=("VLLM::EngineCore",), require_orphan=True,
)


def _write_proc_entry(
    root: Path,
    pid: str,
    *,
    cmdline: bytes,
    ppid: int,
    pgid: int,
) -> None:
    """在临时目录里造一个 ``/proc/<pid>/`` 条目（stat 用真实字段顺序）。"""
    proc_dir = root / "proc" / pid
    proc_dir.mkdir(parents=True)
    (proc_dir / "cmdline").write_bytes(cmdline)
    # 格式：pid (comm) state ppid pgid sid ...
    (proc_dir / "stat").write_text(
        f"{pid} (python) S {ppid} {pgid} {pgid} 0 0",
    )


@pytest.fixture
def proc_fs(tmp_path: Path) -> Any:  # noqa: ANN401 — patch 需覆盖 open 全签名
    """把对 ``/proc/...`` 的 open 重定向到临时目录的假 procfs。"""
    real_open = open

    def fake_open(path: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        text = str(path)
        if text.startswith("/proc/"):
            return real_open(tmp_path / text.lstrip("/"), *args, **kwargs)
        msg = f"unexpected path: {text}"
        raise OSError(msg)

    return fake_open


class TestScanStale:
    """``scan_stale``：规则匹配 + ``/proc`` 解析。"""

    def test_ppocr_body_matches_regardless_of_parent(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """ppocr 本体不要求孤儿：父进程还在也算残留。"""
        _write_proc_entry(
            tmp_path, "1234",
            cmdline=b"python\x00-m\x00paddleocr\x00genai_server\x00--port"
                    b"\x008119",
            ppid=999, pgid=5678,
        )

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["1234", "self", "abc"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            found = supervisor.scan_stale([PPOCR_RULE, ORPHAN_VLLM_RULE])

        assert [(s.pid, s.group_token) for s in found] == [(1234, 5678)]
        assert "genai_server" in found[0].cmdline

    def test_orphan_vllm_matches(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """vLLM EngineCore 且 ppid==1（被 init 接管）→ 残留。"""
        _write_proc_entry(
            tmp_path, "222",
            cmdline=b"VLLM::EngineCore", ppid=1, pgid=3000,
        )

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["222"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            found = supervisor.scan_stale([PPOCR_RULE, ORPHAN_VLLM_RULE])

        assert [s.group_token for s in found] == [3000]

    def test_live_vllm_with_parent_is_not_stale(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """vLLM EngineCore 但父进程仍在 → 别家活着的推理进程，绝不能杀。"""
        _write_proc_entry(
            tmp_path, "333",
            cmdline=b"VLLM::EngineCore", ppid=4242, pgid=3000,
        )

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["333"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            found = supervisor.scan_stale([PPOCR_RULE, ORPHAN_VLLM_RULE])

        assert found == []

    def test_ppocr_hit_wins_over_orphan_requirement(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """同时命中两条规则时按"不要求孤儿"的那条算（与收口前 ``or`` 等价）。"""
        _write_proc_entry(
            tmp_path, "444",
            cmdline=b"paddleocr\x00genai_server\x00VLLM::EngineCore",
            ppid=888, pgid=4000,
        )

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["444"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            found = supervisor.scan_stale([PPOCR_RULE, ORPHAN_VLLM_RULE])

        assert [s.group_token for s in found] == [4000]

    def test_unrelated_process_not_matched(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """cmdline 不含任何规则子串 → 不命中。"""
        _write_proc_entry(
            tmp_path, "555",
            cmdline=b"python\x00app.py\x00--port\x008000", ppid=1, pgid=5000,
        )

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["555"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            assert supervisor.scan_stale([PPOCR_RULE, ORPHAN_VLLM_RULE]) == []

    def test_same_group_reports_every_pid(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """扫描如实报告每个命中进程，去重责任在调用方。"""
        _write_proc_entry(
            tmp_path, "10",
            cmdline=b"paddleocr\x00genai_server", ppid=1, pgid=7000,
        )
        _write_proc_entry(
            tmp_path, "11",
            cmdline=b"VLLM::EngineCore", ppid=1, pgid=7000,
        )

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["10", "11"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            found = supervisor.scan_stale([PPOCR_RULE, ORPHAN_VLLM_RULE])

        assert [s.pid for s in found] == [10, 11]
        assert {s.group_token for s in found} == {7000}

    def test_cmdline_read_failure_skips_entry(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """读不到 cmdline（进程刚退出 / 权限不足）→ 跳过，不炸。"""
        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["1234"],
            ),
            patch("builtins.open", side_effect=OSError("no such file")),
        ):
            assert supervisor.scan_stale([PPOCR_RULE]) == []

    def test_missing_stat_skips_entry(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """cmdline 命中但 stat 读不到 → 拿不到 pgid，只能跳过。"""
        proc_dir = tmp_path / "proc" / "666"
        proc_dir.mkdir(parents=True)
        (proc_dir / "cmdline").write_bytes(b"paddleocr\x00genai_server")

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["666"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            assert supervisor.scan_stale([PPOCR_RULE]) == []

    def test_non_linux_returns_empty(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """非 Linux 没有 /proc → 空列表（扫描不可用不该阻断启动）。"""
        with patch("docrestore.supervisor.posix.sys.platform", "darwin"):
            assert supervisor.scan_stale([PPOCR_RULE]) == []

    def test_listdir_oserror_returns_empty(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """``/proc`` 读失败 → 空列表。"""
        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir", side_effect=OSError,
            ),
        ):
            assert supervisor.scan_stale([PPOCR_RULE]) == []

    def test_empty_rules_skips_scan(
        self, supervisor: PosixProcessSupervisor,
    ) -> None:
        """没有规则时直接返回，不去遍历 /proc。"""
        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch("docrestore.supervisor.posix.os.listdir") as listdir,
        ):
            assert supervisor.scan_stale([]) == []

        listdir.assert_not_called()

    def test_rule_with_empty_all_of_matches_nothing(
        self,
        supervisor: PosixProcessSupervisor,
        tmp_path: Path,
        proc_fs: Any,  # noqa: ANN401
    ) -> None:
        """``all_of=()`` 不能退化成"匹配一切"——那会杀掉系统里所有进程。"""
        _write_proc_entry(
            tmp_path, "777",
            cmdline=b"python\x00app.py", ppid=1, pgid=7770,
        )

        with (
            patch("docrestore.supervisor.posix.sys.platform", "linux"),
            patch(
                "docrestore.supervisor.posix.os.listdir",
                return_value=["777"],
            ),
            patch("builtins.open", side_effect=proc_fs),
        ):
            assert supervisor.scan_stale([StaleScanRule(all_of=())]) == []
