# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""验证固定模型安装、失败保护和无网络检查。"""

import json
from pathlib import Path

import pytest
from docrestore.runtime.paddle_profile import (
    PADDLE_ARTIFACT_IDS,
    PADDLE_ARTIFACT_REVISIONS,
)
from scripts import prepare_canvas_models as setup


def _model(source: Path, key: str) -> None:
    name = PADDLE_ARTIFACT_IDS[key]
    path = source / name
    path.mkdir()
    data: dict[str, object] = {"Global": {"model_name": name}}
    if key in {"structure-layout", "vl-layout"}:
        data["arch"] = "DETR"
    elif key == "canvas-text-detection":
        data["PostProcess"] = {"name": "DBPostProcess"}
    else:
        data["PostProcess"] = {"name": "CTCLabelDecode", "character_dict": ["a"]}
    # JSON 是 YAML 子集，可用来构造无外部夹具的合法合成元数据。
    (path / "inference.yml").write_text(json.dumps(data))
    (path / "inference.json").write_text(json.dumps({
        "base_code": {"magic": "pir"}, "program": {"regions": [{}]},
    }))
    (path / "inference.pdiparams").write_bytes(b"synthetic weights")


def test_installs_pinned_files_then_checks_offline(tmp_path: Path) -> None:
    source, root = tmp_path / "source", tmp_path / "models"
    source.mkdir()
    for key in setup._KEYS:
        _model(source, key)
    calls: list[tuple[str, str, str]] = []

    def download(name: str, revision: str, filename: str) -> Path:
        calls.append((name, revision, filename))
        return source / name / filename

    manifest = setup.prepare_models(root, downloader=download)
    assert len(calls) == 12
    for key in setup._KEYS:
        name = PADDLE_ARTIFACT_IDS[key]
        assert {item[1] for item in calls if item[0] == name} == {
            PADDLE_ARTIFACT_REVISIONS[key],
        }
        assert manifest[name]["revision"] == PADDLE_ARTIFACT_REVISIONS[key]
    calls.clear()
    checked = setup.prepare_models(root, check_only=True, downloader=download)
    assert not calls
    assert all(item["revision"] == "existing-unverified-revision"
               for item in checked.values())


def test_incomplete_existing_model_is_not_replaced(tmp_path: Path) -> None:
    root = tmp_path / "models"
    existing = root / PADDLE_ARTIFACT_IDS[setup._KEYS[0]]
    existing.mkdir(parents=True)
    sentinel = existing / "inference.yml"
    sentinel.write_text("user data")
    with pytest.raises(FileNotFoundError):
        setup.prepare_models(root)
    assert sentinel.read_text() == "user data"
    assert list(existing.iterdir()) == [sentinel]


def test_invalid_download_does_not_publish_partial_model(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    key = setup._KEYS[0]
    _model(source, key)
    (source / PADDLE_ARTIFACT_IDS[key] / "inference.json").write_text("invalid")

    def download(name: str, revision: str, filename: str) -> Path:
        return source / name / filename

    root = tmp_path / "models"
    with pytest.raises(RuntimeError):
        setup.prepare_models(root, downloader=download)
    assert not (root / PADDLE_ARTIFACT_IDS[key]).exists()


def test_concurrent_target_is_never_replaced(tmp_path: Path) -> None:
    source, root = tmp_path / "source", tmp_path / "models"
    source.mkdir()
    key = setup._KEYS[0]
    name = PADDLE_ARTIFACT_IDS[key]
    _model(source, key)
    target = root / name

    def download(model: str, revision: str, filename: str) -> Path:
        if not target.exists():
            target.mkdir()
            (target / "user-data").write_text("keep")
        return source / model / filename

    with pytest.raises(FileExistsError):
        setup.prepare_models(root, downloader=download)
    assert (target / "user-data").read_text() == "keep"
    assert list(target.iterdir()) == [target / "user-data"]


def test_public_model_download_uses_pinned_revision_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    import huggingface_hub

    download = Mock(return_value=str(tmp_path / "file"))
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", download)
    key = setup._KEYS[0]
    name, revision = PADDLE_ARTIFACT_IDS[key], PADDLE_ARTIFACT_REVISIONS[key]
    assert setup._download(name, revision, "inference.json") == tmp_path / "file"
    download.assert_called_once_with(
        repo_id=f"PaddlePaddle/{name}", revision=revision,
        filename="inference.json", token=False,
    )
