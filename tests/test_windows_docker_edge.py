from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "windows-docker-edge.py"
SPEC = importlib.util.spec_from_file_location("windows_docker_edge_test", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
launcher: ModuleType = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData"))
    return {
        "version": 1,
        "checkout": str(tmp_path),
        "project": launcher.project_name(),
        "api": 8000,
        "pg": 5432,
        "web": 5173,
    }


def test_project_and_state_bound_to_checkout(
    cfg: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = launcher.home()
    assert before.parent.name == "PresensiDockerEdge"
    assert launcher.camera_home().parent.name == "PresensiLocalDev"
    monkeypatch.setattr(launcher, "ROOT", tmp_path / "another")
    assert before != launcher.home()
    assert cfg["project"] != launcher.project_name()


@pytest.mark.parametrize(
    "variable",
    [
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "COMPOSE_FILE",
        "WEB_PORT",
        "PRESENSI_BOOTSTRAP_PASSWORD",
    ],
)
def test_environment_blocks_external_overrides(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "foreign")
    with pytest.raises(launcher.native.LaunchError, match="overrides"):
        launcher.environment()


def test_refuse_foreign_container_before_stopping(
    cfg: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher, "require_local_context", lambda _: None)
    monkeypatch.setattr(launcher.restart, "local_service_ids", lambda *_: ["other"])
    monkeypatch.setattr(launcher.restart, "owns_container", lambda *_: False)
    monkeypatch.setattr(
        launcher.restart, "command", lambda *_: pytest.fail("Unexpected stop")
    )
    with pytest.raises(launcher.native.LaunchError, match="foreign"):
        launcher.stop_stack(cfg, {})


def test_stop_keeps_volumes(
    cfg: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher, "require_local_context", lambda _: None)
    monkeypatch.setattr(launcher.restart, "local_service_ids", lambda *args: [args[1]])
    monkeypatch.setattr(launcher.restart, "owns_container", lambda *_: True)
    seen: list[list[str]] = []

    def command(args: list[str], *_: Any) -> str:
        seen.append(args)
        return ""

    monkeypatch.setattr(launcher.restart, "command", command)
    launcher.stop_stack(cfg, {})
    assert seen == [
        ["docker", "compose", "--project-name", cfg["project"], "stop", "api", "db"]
    ]


def test_stopped_status_does_not_start_engine(
    cfg: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        launcher, "ensure_engine", lambda *_: pytest.fail("Engine started")
    )
    assert launcher.status(tmp_path, cfg, None) == 0


def test_no_camera_is_not_an_installation_error(cfg: dict[str, Any]) -> None:
    assert launcher.binding(cfg, {}) is None


def test_partial_camera_state_is_rejected(cfg: dict[str, Any]) -> None:
    root = launcher.camera_home()
    root.mkdir(parents=True)
    (root / "device.token").write_text("synthetic", encoding="utf-8")
    with pytest.raises(launcher.native.LaunchError, match="Incomplete"):
        launcher.binding(cfg, {})


def test_foreign_context_does_not_start_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    def command(args: list[str], *_: Any) -> str:
        return "remote" if args[-1] == "show" else "ssh://foreign.example"

    monkeypatch.setattr(launcher.restart, "command", command)
    monkeypatch.setattr(
        launcher.subprocess, "Popen", lambda *_: pytest.fail("Engine started")
    )
    with pytest.raises(launcher.native.LaunchError, match="local Windows"):
        launcher.ensure_engine({})
