# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

"""RuntimeSettings 的绝对、互斥写入边界。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

import pytest

from docrestore.runtime import config as config_module
from docrestore.runtime.config import RuntimeConfigError, RuntimeSettings


def _settings(prefix: Path, roots_parent: Path, **updates: object) -> RuntimeSettings:
    interpreters = (
        prefix / "runtime/paddle-client/bin/python",
        prefix / "runtime/paddle-server/bin/python",
    )
    for executable in interpreters:
        if executable.exists():
            continue
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o755)
    values: dict[str, object] = {
        "prefix": prefix,
        "db_root": roots_parent / "db",
        "inputs_root": roots_parent / "inputs",
        "outputs_root": roots_parent / "outputs",
        "tasks_root": roots_parent / "tasks",
        "models_root": roots_parent / "models",
        "cache_root": roots_parent / "cache",
        "logs_root": roots_parent / "logs",
        "config_root": roots_parent / "config",
    }
    values.update(updates)
    return RuntimeSettings.model_validate(values)


def test_requires_absolute_paths(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()

    with pytest.raises(ValueError, match="绝对路径"):
        _settings(prefix, tmp_path / "data", db_root=Path("relative/db"))


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"inputs_root": "outputs"}, "彼此包含"),
        ({"inputs_root": "outputs/child"}, "彼此包含"),
    ],
)
def test_rejects_equal_or_nested_roots(
    tmp_path: Path,
    updates: dict[str, str],
    message: str,
) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()
    data = tmp_path / "data"
    absolute_updates = {key: data / value for key, value in updates.items()}

    with pytest.raises(ValueError, match=message):
        _settings(prefix, data, **absolute_updates)


def test_rejects_writable_root_overlapping_prefix(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()

    with pytest.raises(ValueError, match="prefix 重叠"):
        _settings(
            prefix,
            tmp_path / "data",
            logs_root=prefix / "logs",
        )


def test_rejects_symlink_root(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()
    real_root = tmp_path / "real-inputs"
    real_root.mkdir()
    linked_root = tmp_path / "linked-inputs"
    linked_root.symlink_to(real_root, target_is_directory=True)

    with pytest.raises(ValueError, match="符号链接"):
        _settings(
            prefix,
            tmp_path / "data",
            inputs_root=linked_root,
        )


def test_configure_environment_prepares_only_declared_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()
    settings = _settings(prefix, tmp_path / "data")
    previous_environment = dict(os.environ)
    previous_home = os.environ.get("HOME")
    previous_tempdir = tempfile.tempdir
    monkeypatch.setenv("PYTHONPATH", "/sentinel/source")
    monkeypatch.setenv("CONDA_PREFIX", "/sentinel/conda")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/sentinel/libs")
    monkeypatch.setenv("LD_PRELOAD", "/sentinel/preload.so")
    monkeypatch.setenv("VIRTUAL_ENV", "/sentinel/venv")
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:8080")
    monkeypatch.setenv("NO_PROXY", "internal.example")
    try:
        configured = settings.configure_environment()

        assert all(root.is_dir() for root in settings.writable_roots)
        assert settings.temp_root.is_dir()
        assert os.environ["DOCRESTORE_CONFIG_ROOT"] == str(
            settings.config_root,
        )
        assert os.environ["DOCRESTORE_LLM_TIMING_LOG"] == str(
            settings.logs_root / "llm_timing.log",
        )
        assert os.environ["TMPDIR"] == str(settings.temp_root)
        assert os.environ["PADDLE_PDX_CACHE_HOME"] == str(
            settings.cache_root / "paddlex",
        )
        assert os.environ["VLLM_CACHE_ROOT"] == str(
            settings.cache_root / "vllm",
        )
        assert os.environ["VLLM_CONFIG_ROOT"] == str(
            settings.config_root / "vllm",
        )
        assert os.environ["VLLM_NO_USAGE_STATS"] == "1"
        assert os.environ["VLLM_DO_NOT_TRACK"] == "1"
        assert os.environ["DO_NOT_TRACK"] == "1"
        assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"
        assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
        assert os.environ["TRITON_CACHE_DIR"] == str(
            settings.cache_root / "triton",
        )
        assert os.environ["CUDA_CACHE_PATH"] == str(
            settings.cache_root / "cuda",
        )
        assert os.environ["http_proxy"] == "http://proxy.invalid:8080"
        assert os.environ["NO_PROXY"] == ("localhost,127.0.0.1,::1,internal.example")
        assert os.environ["no_proxy"] == os.environ["NO_PROXY"]
        assert tempfile.gettempdir() == str(settings.temp_root)
        assert "PYTHONPATH" not in os.environ
        assert "CONDA_PREFIX" not in os.environ
        assert "LD_LIBRARY_PATH" not in os.environ
        assert "LD_PRELOAD" not in os.environ
        assert "VIRTUAL_ENV" not in os.environ
        assert os.environ.get("HOME") == previous_home
        assert os.environ["PYTHONNOUSERSITE"] == "1"
        assert configured["DOCRESTORE_WORK_ROOT"] == str(
            settings.outputs_root,
        )
    finally:
        os.environ.clear()
        os.environ.update(previous_environment)
        tempfile.tempdir = previous_tempdir


def test_prepare_directories_rejects_inode_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """字面不同的 roots 映射到同一实体时必须失败关闭。"""
    prefix = tmp_path / "release"
    prefix.mkdir()
    settings = _settings(prefix, tmp_path / "data")
    monkeypatch.setattr(
        config_module,
        "_directory_identity",
        lambda _descriptor: (7, 11),
    )

    with pytest.raises(RuntimeConfigError) as raised:
        settings.prepare_directories()

    assert raised.value.code == "RUNTIME_STORAGE_INVALID"
    assert not tuple(tmp_path.rglob(".docrestore-write-probe-*"))


def test_prepare_directories_probes_and_cleans_every_writable_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """每个 root 都必须完成 file/directory fsync 且不留下探针文件。"""
    prefix = tmp_path / "release"
    prefix.mkdir()
    settings = _settings(prefix, tmp_path / "data")
    real_fsync = os.fsync
    fsync_calls: list[int] = []

    def tracked_fsync(descriptor: int) -> None:
        fsync_calls.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", tracked_fsync)

    settings.prepare_directories()

    assert len(fsync_calls) == 2 * len(settings.writable_roots)
    assert not tuple(tmp_path.rglob(".docrestore-write-probe-*"))


def test_failed_write_probe_is_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """探针写失败也不能在客户声明目录留下半文件。"""
    prefix = tmp_path / "release"
    prefix.mkdir()
    settings = _settings(prefix, tmp_path / "data")

    def reject_write(_descriptor: int, _payload: object) -> int:
        raise OSError("sentinel write failure")

    monkeypatch.setattr(os, "write", reject_write)

    with pytest.raises(RuntimeConfigError) as raised:
        settings.prepare_directories()

    assert raised.value.code == "RUNTIME_STORAGE_INVALID"
    assert not tuple(tmp_path.rglob(".docrestore-write-probe-*"))


def test_rejects_non_loopback_bind(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()

    with pytest.raises(ValueError, match="loopback"):
        _settings(  # noqa: S104 - 明确验证 production 拒绝全接口绑定
            prefix,
            tmp_path / "data",
            bind_host="0.0.0.0",  # noqa: S104
        )


def test_manifest_defaults_inside_prefix(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()
    settings = _settings(prefix, tmp_path / "data")

    assert settings.manifest_path == (prefix / "share/docrestore/runtime-manifest.json")
    assert settings.graceful_shutdown_timeout == 30


@pytest.mark.parametrize("value", [0, 301])
def test_rejects_unbounded_graceful_shutdown_timeout(
    tmp_path: Path,
    value: int,
) -> None:
    """HTTP/task graceful shutdown 必须有 1..300 秒硬上限。"""
    prefix = tmp_path / "release"
    prefix.mkdir()

    with pytest.raises(ValueError, match="graceful_shutdown_timeout"):
        _settings(
            prefix,
            tmp_path / "data",
            graceful_shutdown_timeout=value,
        )


def test_requires_executable_paddle_interpreters(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()
    not_executable = prefix / "runtime/paddle-client/bin/python"
    not_executable.parent.mkdir(parents=True)
    not_executable.write_text("#!/bin/sh\n", encoding="utf-8")
    not_executable.chmod(0o644)

    with pytest.raises(ValueError, match="可执行普通文件"):
        _settings(prefix, tmp_path / "data")


def test_paddle_paths_are_fixed_inside_prefix(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()
    settings = _settings(prefix, tmp_path / "data")

    assert settings.paddle_python == prefix / "runtime/paddle-client/bin/python"
    assert settings.paddle_server_python == (
        prefix / "runtime/paddle-server/bin/python"
    )
    assert settings.paddle_profile_path == (
        prefix / "share/docrestore/paddle-runtime.json"
    )


def test_rejects_external_paddle_runtime_fields(tmp_path: Path) -> None:
    prefix = tmp_path / "release"
    prefix.mkdir()

    with pytest.raises(ValueError, match="Extra inputs"):
        _settings(
            prefix,
            tmp_path / "data",
            paddle_python=tmp_path / "external-python",
        )
