from __future__ import annotations

import importlib.util
import json
import os
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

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


@pytest.mark.parametrize("port", ("0", "65536", "bogus"))
def test_device_setup_rejects_invalid_origin_port(port: str) -> None:
    with pytest.raises(ValueError, match="valid port"):
        device_setup._url(
            f"https://example.invalid:{port}", "core_api_url", required=True
        )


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


def _setup_bundle(
    path: Path,
    token: str,
    *,
    device: str | None = None,
    model_version: str = "smoke-v1",
) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "deployment_profile": "AI_EDGE",
                "device_id": device or "9188ca03-26fc-4b85-ab40-8e30183d5f91",
                "token": token,
                "core_api_url": "https://example.invalid",
                "model_version": model_version,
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
    assert set(config.parent.iterdir()) == {
        config,
        config.with_name(f".{config.name}.setup-lock"),
    }
    assert set(token.parent.iterdir()) == {
        token,
        token.with_name(f".{token.name}.setup-lock"),
    }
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


@pytest.mark.parametrize("stop_after", ["journal", "config", "token", "tampered"])
def test_recovery_after_process_dies_between_promotions(
    setup_files: tuple[Path, Path, Path, Path], stop_after: str
) -> None:
    import sqlite3
    import subprocess

    from presensi_edge_agent.config import EdgeConfigError, load_config

    bundle, config, token, state = setup_files
    assert device_setup.main() == 0
    prior_config, prior_token = config.read_bytes(), token.read_bytes()
    queue_path = state / "edge-events.sqlite3"
    with closing(sqlite3.connect(queue_path)) as queue, queue:
        queue.execute("CREATE TABLE events (id TEXT PRIMARY KEY)")
        queue.execute("INSERT INTO events VALUES ('pending-test-event')")
    preserved_queue = queue_path.read_bytes()
    _setup_bundle(bundle, "b" * 43, model_version="smoke-v2")
    runner = """
import os, runpy, sys
path, target, *args = sys.argv[1:]
replace = os.replace
def interrupt(source, destination):
    result = replace(source, destination)
    if os.path.normcase(os.fspath(destination)) == os.path.normcase(target):
        os._exit(81)
    return result
os.replace = interrupt
sys.argv = [path, *args]
runpy.run_path(path, run_name="__main__")
"""
    target = {
        "journal": device_setup._journal_path(config),
        "config": config,
        "token": token,
        "tampered": config,
    }[stop_after]
    crashed = subprocess.run(
        [sys.executable, "-c", runner, str(SCRIPT), str(target), *sys.argv[1:]],
        capture_output=True,
        check=False,
    )
    assert crashed.returncode == 81, crashed.stderr
    assert (config.read_bytes() == prior_config) is (stop_after == "journal")
    assert (token.read_bytes() == prior_token) is (stop_after != "token")
    with pytest.raises(EdgeConfigError, match="interrupted or is in progress"):
        load_config(config)

    if stop_after == "tampered":
        config.write_bytes(config.read_bytes() + b"\n# synthetic external edit\n")
    before_recovery = config.read_bytes(), token.read_bytes()
    recovered = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--config",
            str(config),
            "--token-file",
            str(token),
            "--recover-only",
        ],
        capture_output=True,
        check=False,
    )
    if stop_after == "tampered":
        assert recovered.returncode == 2, recovered.stderr
        assert b"changed outside" in recovered.stderr
        assert (config.read_bytes(), token.read_bytes()) == before_recovery
        assert queue_path.read_bytes() == preserved_queue
        assert device_setup._journal_path(config).is_file()
        return
    assert recovered.returncode == 0, recovered.stderr
    assert (config.read_bytes() == prior_config) is (stop_after != "token")
    assert (token.read_bytes() == prior_token) is (stop_after != "token")
    assert load_config(config).models.version == (
        "smoke-v2" if stop_after == "token" else "smoke-v1"
    )
    assert queue_path.read_bytes() == preserved_queue
    assert not list(config.parent.glob("*.setup-journal*"))
    assert not list(token.parent.glob("*.setup-backup*"))
    assert b"a" * 43 not in recovered.stdout + recovered.stderr
    assert b"b" * 43 not in recovered.stdout + recovered.stderr


@pytest.mark.parametrize("locked_target", ["config", "token"])
def test_concurrent_installer_cannot_activate(
    setup_files: tuple[Path, Path, Path, Path], locked_target: str
) -> None:
    import subprocess

    _, config, token, _ = setup_files
    with device_setup._setup_lock(config if locked_target == "config" else token):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *sys.argv[1:]],
            capture_output=True,
            check=False,
        )
    assert result.returncode == 2
    assert b"Another device setup or recovery is in progress." in result.stderr
    assert not config.exists()
    assert not token.exists()


@pytest.mark.parametrize(
    ("platform", "local_web_port", "same_binding", "expected_backend"),
    [
        ("nt", 55173, False, "dshow"),
        ("nt", 55173, True, "msmf"),
        ("nt", None, False, "auto"),
        ("posix", 55173, False, "v4l2"),
    ],
)
def test_camera_dshow_default_for_new_windows_local_dev_binding_only(
    setup_files: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    local_web_port: int | None,
    same_binding: bool,
    expected_backend: str,
) -> None:
    bundle, _, token, state = setup_files
    current = {"camera": {"backend": "msmf", "index": 2, "fps": 25}}
    monkeypatch.setattr(device_setup, "os", SimpleNamespace(name=platform))
    config = yaml.safe_load(
        device_setup._build_config(
            json.loads(bundle.read_text(encoding="utf-8")),
            current,
            same_binding,
            token,
            state / "edge-events.sqlite3",
            local_preview_web_port=local_web_port,
        )
    )
    assert config["camera"]["backend"] == expected_backend
    assert config["camera"]["index"] == (2 if same_binding else 0)
    assert config["camera"]["fps"] == (25 if same_binding else 30)
