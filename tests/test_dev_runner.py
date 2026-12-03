from __future__ import annotations

import importlib.util
from pathlib import Path

from pytest import CaptureFixture, MonkeyPatch, fail, raises

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dev.py"
SPEC = importlib.util.spec_from_file_location("presensi_dev_runner", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
dev_runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev_runner)


def test_dev_up_runs_migrations_roles_and_bootstrap_after_compose(
    monkeypatch: MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: None)
    monkeypatch.setattr(dev_runner, "run", lambda command: calls.append(command) or 0)
    monkeypatch.setattr("sys.argv", ["scripts/dev.py", "dev-up"])

    monkeypatch.delenv("PRESENSI_LOCAL_AI_PROFILE", raising=False)
    assert dev_runner.main() == 0
    assert dev_runner.os.environ["PRESENSI_LOCAL_AI_PROFILE"] == "edge"
    assert calls[0] == [
        "docker",
        "compose",
        "--profile",
        "central",
        "stop",
        "ai-service",
    ]
    assert calls[1] == ["docker", "compose", "up", "--build", "--detach"]
    assert calls[2] == [
        "docker",
        "compose",
        "run",
        "--rm",
        "api",
        "alembic",
        "upgrade",
        "head",
    ]
    assert calls[3][-1] == "presensi_api.db.seed_roles"
    assert calls[4][-1] == "presensi_api.auth.bootstrap_admin"
    assert calls[5] == [
        "docker",
        "compose",
        "up",
        "--no-build",
        "--no-recreate",
        "--wait",
        "--wait-timeout",
        "120",
    ]


def test_named_dev_up_uses_one_project_for_start_migration_roles_and_admin(
    monkeypatch: MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: None)
    monkeypatch.setattr(dev_runner, "run", lambda command: calls.append(command) or 0)
    monkeypatch.setattr(
        "sys.argv",
        [
            "scripts/dev.py",
            "dev-up",
            "--compose-project",
            "lab-pilot_2",
            "--central",
            "--web-container",
        ],
    )

    assert dev_runner.main() == 0
    project = ["docker", "compose", "--project-name", "lab-pilot_2"]
    assert calls == [
        [
            *project,
            "--profile",
            "central",
            "--profile",
            "web-container",
            "up",
            "--build",
            "--detach",
        ],
        [*project, "run", "--rm", "api", "alembic", "upgrade", "head"],
        [*project, "run", "--rm", "api", "python", "-m", "presensi_api.db.seed_roles"],
        [
            *project,
            "run",
            "--rm",
            "api",
            "python",
            "-m",
            "presensi_api.auth.bootstrap_admin",
        ],
        [
            *project,
            "--profile",
            "central",
            "--profile",
            "web-container",
            "up",
            "--no-build",
            "--no-recreate",
            "--wait",
            "--wait-timeout",
            "120",
        ],
    ]


def test_dev_up_does_not_report_ready_when_application_unhealthy(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture[str],
) -> None:
    calls: list[list[str]] = []

    def command_result(command: list[str]) -> int:
        calls.append(command)
        # Successful migration/bootstrap are not proof the long-lived API is healthy.
        return 7 if "--wait" in command else 0

    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: None)
    monkeypatch.setattr(dev_runner, "run", command_result)
    monkeypatch.setattr(
        "sys.argv", ["scripts/dev.py", "dev-up", "--compose-project", "lab-pilot"]
    )

    assert dev_runner.main() == 1
    assert calls[-2][-1] == "presensi_api.auth.bootstrap_admin"
    assert calls[-1] == [
        "docker",
        "compose",
        "--project-name",
        "lab-pilot",
        "up",
        "--no-build",
        "--no-recreate",
        "--wait",
        "--wait-timeout",
        "120",
    ]
    diagnostic = capsys.readouterr().err
    assert "docker compose --project-name lab-pilot ps" in diagnostic


def test_named_down_targets_project_without_removing_volumes(
    monkeypatch: MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: None)
    monkeypatch.setattr(dev_runner, "run", lambda command: calls.append(command) or 0)
    monkeypatch.setattr(
        "sys.argv", ["scripts/dev.py", "dev-down", "--compose-project", "lab-pilot"]
    )

    assert dev_runner.main() == 0
    assert calls == [
        [
            "docker",
            "compose",
            "--project-name",
            "lab-pilot",
            "--profile",
            "central",
            "--profile",
            "web-central",
            "--profile",
            "web-container",
            "down",
        ]
    ]


def test_named_test_targets_project_for_config_and_both_test_containers(
    monkeypatch: MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: None)
    monkeypatch.setattr(dev_runner, "run", lambda command: calls.append(command) or 0)
    monkeypatch.setattr(dev_runner, "run_web_build", lambda: 0)
    monkeypatch.setattr(
        "sys.argv", ["scripts/dev.py", "test", "--compose-project=lab-pilot"]
    )

    assert dev_runner.main() == 0
    project = ["docker", "compose", "--project-name", "lab-pilot"]
    assert len(calls) == 3
    assert all(command[:4] == project for command in calls)
    assert calls[0][4:] == ["config", "--quiet"]
    assert calls[1][4:8] == ["run", "--build", "--rm", "--no-deps"]
    assert calls[1][-1] == "/workspace/apps/api/tests"
    assert calls[2][4:11] == [
        "--profile",
        "central",
        "run",
        "--build",
        "--rm",
        "--no-deps",
        "ai-service",
    ]


def test_invalid_project_stops_before_environment_setup(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: fail("env setup called"))
    monkeypatch.setattr(
        "sys.argv", ["scripts/dev.py", "dev-up", "--compose-project", "Lab/A"]
    )

    with raises(SystemExit, match="2"):
        dev_runner.main()


def test_web_central_starts_only_selected_profile(monkeypatch: MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setenv("PRESENSI_LOCAL_AI_PROFILE", "central")
    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: None)
    monkeypatch.setattr(dev_runner, "run", lambda command: calls.append(command) or 0)
    monkeypatch.setattr("sys.argv", ["scripts/dev.py", "dev-up", "--web-central"])

    assert dev_runner.main() == 0
    assert dev_runner.os.environ["PRESENSI_LOCAL_AI_PROFILE"] == "web-central"
    assert calls[0] == [
        "docker",
        "compose",
        "--profile",
        "web-central",
        "up",
        "--build",
        "--detach",
    ]
    assert calls[-1][:5] == ["docker", "compose", "--profile", "web-central", "up"]
    assert all("central" not in command for command in calls)
    assert calls[1][-3:] == ["alembic", "upgrade", "head"]


def test_multiple_ai_profiles_rejected_before_setup(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(dev_runner, "ensure_env_file", lambda: fail("env setup called"))
    monkeypatch.setattr(
        "sys.argv", ["scripts/dev.py", "dev-up", "--central", "--web-central"]
    )
    with raises(SystemExit, match="2"):
        dev_runner.main()
