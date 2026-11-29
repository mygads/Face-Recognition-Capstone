from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "apply_device_setup.py"
SPEC = importlib.util.spec_from_file_location("presensi_apply_device_setup", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
device_setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(device_setup)


@pytest.mark.parametrize(
    "url",
    ("http://127.0.0.1:8000", "http://localhost:8001", "https://presensi.internal"),
)
def test_device_setup_accepts_localhost_or_https_origins(url: str) -> None:
    assert device_setup._url(url, "core_api_url", required=True) == url


def test_device_setup_rejects_unencrypted_remote_origin() -> None:
    with pytest.raises(ValueError, match="HTTP\\(S\\) origin"):
        device_setup._url("http://192.168.10.20:8000", "core_api_url", required=True)


@pytest.fixture
def setup_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path, Path]:
    bundle = tmp_path / "bundle.json"
    config = tmp_path / "config" / "edge-agent.yaml"
    token = tmp_path / "private" / "device.token"
    state = tmp_path / "state"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "apply_device_setup.py",
            "--bundle",
            str(bundle),
            "--config",
            str(config),
            "--token-file",
            str(token),
            "--state-dir",
            str(state),
            "--replace-token",
        ],
    )
    _setup_bundle(bundle, "a" * 43)
    return bundle, config, token, state


def _setup_bundle(path: Path, token: str, *, device: str | None = None) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "deployment_profile": "AI_EDGE",
                "device_id": device or "9188ca03-26fc-4b85-ab40-8e30183d5f91",
                "token": token,
                "core_api_url": "https://example.invalid",
                "model_version": "smoke-v1",
            }
        ),
        encoding="utf-8",
    )


def test_reapply_preserves_camera_and_keeps_pending_outbox(
    setup_files: tuple[Path, Path, Path, Path],
) -> None:
    _, config, token, state = setup_files
    assert device_setup.main() == 0
    configured = yaml.safe_load(config.read_text(encoding="utf-8"))
    configured["camera"].update(backend="dshow", index=2, width=848, height=480, fps=25)
    config.write_text(yaml.safe_dump(configured), encoding="utf-8")
    outbox = state / "edge-events.sqlite3"
    outbox.write_bytes(b"synthetic pending outbox bytes")
    token_before = token.stat().st_mtime_ns
    assert device_setup.main() == 0
    assert (
        yaml.safe_load(config.read_text(encoding="utf-8"))["camera"]
        == configured["camera"]
    )
    assert token.stat().st_mtime_ns == token_before
    assert outbox.read_bytes() == b"synthetic pending outbox bytes"


def test_config_staging_failure_leaves_old_token_and_config(
    setup_files: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle, config, token, _ = setup_files
    assert device_setup.main() == 0
    previous_config, previous_token = config.read_bytes(), token.read_bytes()
    broken_parent = config.parent.with_name("not-a-directory")
    broken_parent.write_text("an ordinary file", encoding="utf-8")
    args = sys.argv.copy()
    args[args.index("--config") + 1] = str(broken_parent / config.name)
    monkeypatch.setattr(sys, "argv", args)
    _setup_bundle(bundle, "b" * 43)
    assert device_setup.main() == 2
    assert config.read_bytes() == previous_config
    assert token.read_bytes() == previous_token


def test_failed_token_promotion_undoes_config_promotion(
    setup_files: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle, config, token, state = setup_files
    assert device_setup.main() == 0
    previous_config, previous_token = config.read_bytes(), token.read_bytes()
    _setup_bundle(bundle, "b" * 43, device="ad4bf654-1717-44e5-a9e7-94f88c41301d")
    replace = os.replace
    observed_config_promotion = False

    def deny_new_token(source: Path, target: Path) -> None:
        nonlocal observed_config_promotion
        if target == token:
            observed_config_promotion = config.read_bytes() != previous_config
            raise PermissionError("synthetic denied token rename")
        replace(source, target)

    monkeypatch.setattr(device_setup.os, "replace", deny_new_token)
    assert device_setup.main() == 2
    assert observed_config_promotion
    assert config.read_bytes() == previous_config
    assert token.read_bytes() == previous_token
    assert list(config.parent.iterdir()) == [config]
    assert list(token.parent.iterdir()) == [token]
    assert not list(state.iterdir())


def test_first_install_undoes_config_when_token_cannot_be_promoted(
    setup_files: tuple[Path, Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, config, token, _ = setup_files
    replace = os.replace

    def deny_new_token(source: Path, target: Path) -> None:
        if target == token:
            assert config.exists()
            raise PermissionError("synthetic denied token rename")
        replace(source, target)

    monkeypatch.setattr(device_setup.os, "replace", deny_new_token)
    assert device_setup.main() == 2
    assert not config.exists()
    assert not token.exists()
