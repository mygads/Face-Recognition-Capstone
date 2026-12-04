from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "central_local", ROOT / "scripts/windows-central-docker.py"
)
assert spec is not None and spec.loader is not None
central = importlib.util.module_from_spec(spec)
spec.loader.exec_module(central)


@pytest.mark.parametrize("profile", ("central", "web-central"))
def test_profile_and_private_local_ports(profile: str, tmp_path: Path) -> None:
    values = central.initial_values(profile, 19000)
    assert values["PRESENSI_LOCAL_AI_PROFILE"] == profile
    assert values["PRESENSI_WEB_CAPTURE_APPROVED"] == "false"
    assert values["AI_SERVICE_BIND_ADDRESS"] == "127.0.0.1"
    assert {
        values[key]
        for key in ("API_PORT", "AI_SERVICE_PORT", "WEB_PORT", "POSTGRES_PORT")
    } == {"19000", "19001", "19002", "19003"}
    assert len(values["PRESENSI_BOOTSTRAP_PASSWORD"]) >= 24
    assert central.initial_values(profile, 19000)["JWT_SECRET"] != values["JWT_SECRET"]
    command = central.compose_args(profile, tmp_path / "private.env", "local-test")
    selected = [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--profile"
    ]
    assert selected == [profile, "web-container"]


def test_inherited_environment_cannot_enable_biometrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_APPROVED", "true")
    monkeypatch.setenv("PRESENSI_LOCAL_AI_PROFILE", "edge")
    monkeypatch.setenv("API_PORT", "8080")
    env = central.clean_env("unless-stopped")
    assert env["PRESENSI_WEB_CAPTURE_APPROVED"] == "false"
    assert env["PRESENSI_LOCAL_RESTART_POLICY"] == "unless-stopped"
    assert "PRESENSI_LOCAL_AI_PROFILE" not in env
    assert "API_PORT" not in env
    monkeypatch.setenv("DOCKER_HOST", "tcp://example.invalid:2375")
    with pytest.raises(ValueError):
        central.clean_env("no")


def test_invalid_profile_port_and_distinct_checkouts(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        central.initial_values("edge", 19000)
    with pytest.raises(ValueError):
        central.initial_values("central", 65534)
    assert central.project_name(tmp_path / "one") != central.project_name(
        tmp_path / "two"
    )
