from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any, BinaryIO

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "windows-native-edge.py"
SPEC = importlib.util.spec_from_file_location("windows_native_edge", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
launcher: ModuleType = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


@pytest.mark.parametrize("value", [0, 1023, 65536, True, "55432"])
def test_invalid_ports_fail_closed(value: object) -> None:
    with pytest.raises(launcher.LaunchError):
        launcher.port(value)


def test_ports_must_be_distinct() -> None:
    with pytest.raises(launcher.LaunchError, match="different"):
        launcher.validate_ports(55432, 18000, 18000)


def test_private_state_is_specific_to_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(launcher, "ROOT", tmp_path / "clone-a")
    first = launcher.home()
    monkeypatch.setattr(launcher, "ROOT", tmp_path / "clone-b")
    assert first != launcher.home()
    assert first.parent == launcher.home().parent == tmp_path / "PresensiNativeEdge"


def test_database_credentials_cannot_leak_from_inherited_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "DATABASE_URL",
        "database_host",
        "PGHOST",
        "PGSERVICE",
        "PRESENSI_EDGE_TOKEN",
        "POSTGRES_PASSWORD",
        "JWT_SESSION_COOKIE_SECURE",
        "PYTHONPATH",
        "API_PROXY_TARGET",
    ):
        monkeypatch.setenv(name, "do not retain")
    env = launcher.api_env(
        {
            "pg": 55432,
            "db_password": "new-db-secret",
            "jwt": "new-jwt",
            "face_key": "key",
            "bootstrap": "private-password",
        }
    )
    assert env["APP_ENV"] == "development"
    assert env["DATABASE_HOST"] == "127.0.0.1"
    assert env["DATABASE_PORT"] == "55432"
    assert env["DATABASE_PASSWORD"] == "new-db-secret"
    assert env["PRESENSI_LOCAL_AI_PROFILE"] == "edge"
    assert json.loads(env["PRESENSI_FACE_TEMPLATE_KEYS"]) == {"native-v1": "key"}
    assert "do not retain" not in env.values()
    assert "PRESENSI_BOOTSTRAP_PASSWORD" not in env


def test_stop_rejects_a_different_owner(tmp_path: Path) -> None:
    existing = {"owner": "task-other", "nonce": "a" * 32, "phase": "ready"}
    launcher.json_write(tmp_path / "running.json", existing)
    with pytest.raises(launcher.LaunchError, match="owner"):
        launcher.stop(tmp_path, "manual")
    assert list(tmp_path.glob("stop-*.json")) == []
    assert launcher.instance_read(tmp_path) == existing


def test_stop_request_applies_only_to_the_running_nonce(tmp_path: Path) -> None:
    old = {"owner": "manual", "nonce": "a" * 32}
    new = {"owner": "manual", "nonce": "b" * 32}
    launcher.json_write(launcher.stop_file(tmp_path, old), old)
    launcher.stop_check(tmp_path, new)
    with pytest.raises(launcher.StopRequested):
        launcher.stop_check(tmp_path, old)


def test_corrupt_or_unsafe_instance_nonce_never_yields_a_path(tmp_path: Path) -> None:
    launcher.json_write(
        tmp_path / "running.json", {"owner": "manual", "nonce": "../unexpected"}
    )
    with pytest.raises(launcher.LaunchError, match="Invalid"):
        launcher.instance_read(tmp_path)


def test_postgres_identity_is_checked_before_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher, "psql", lambda *_: str(tmp_path / "other-postgres"))
    with pytest.raises(launcher.LaunchError, match="not from this checkout"):
        launcher.pg_identity(tmp_path, {})


def test_camera_readiness_requires_literal_structured_event(tmp_path: Path) -> None:
    log = tmp_path / "camera.log"
    log.write_text('Not an event: camera_opened\n{"message":"camera_opened"}\n')
    assert not launcher.camera_opened(log)
    with log.open("a", encoding="utf-8") as handle:
        handle.write('{"event":"camera_opened"}\n')
    assert launcher.camera_opened(log)


def test_status_rechecks_state_after_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = {"owner": "manual", "nonce": "a" * 32, "phase": "ready", "camera": False}
    second = {**first, "nonce": "b" * 32}
    observed = iter((first, second))
    monkeypatch.setattr(launcher, "instance_read", lambda _: next(observed))
    monkeypatch.setattr(launcher, "health", lambda _: True)
    monkeypatch.setattr(launcher, "db_ready", lambda *_: True)
    assert launcher.status(tmp_path, {"api": 18000, "web": 15173}, None) == 2


@pytest.mark.parametrize("code", [0, 7])
def test_pg_up_uses_a_regular_log_not_an_inherited_output_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    monkeypatch.setattr(launcher, "pg_running", lambda *_: False)
    monkeypatch.setattr(launcher, "port_free", lambda _: True)
    observed: list[str] = []

    def run(
        command: list[str], *, stdout: BinaryIO, **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        info = os.fstat(stdout.fileno())
        assert stat.S_ISREG(info.st_mode)
        assert kwargs["stderr"] == subprocess.STDOUT
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert not kwargs.get("capture_output")
        assert kwargs["timeout"] == 55
        assert command[-1] == "start"
        assert command[command.index("-l") + 1] == str(tmp_path / "postgres.log")
        stdout.write(b"pg_ctl synthetic output\n")
        observed.append(command[0])
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(launcher.subprocess, "run", run)
    cfg = {"pg": 55432, "bin": str(tmp_path)}
    if code:
        with pytest.raises(launcher.LaunchError, match="exit 7") as error:
            launcher.pg_up(tmp_path, cfg)
        assert "synthetic output" not in str(error.value)
    else:
        launcher.pg_up(tmp_path, cfg)
    assert observed == [str(tmp_path / "pg_ctl.exe")]
    actual = (tmp_path / "postgres-control.log").read_bytes()
    assert actual == b"pg_ctl synthetic output\n"


def test_pg_down_refuses_to_signal_without_authenticated_cluster_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher, "pg_running", lambda *_: True)
    monkeypatch.setattr(
        launcher, "psql", lambda *_: str(tmp_path / "different-cluster")
    )

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("pg_ctl stop called before authenticated cluster identity")

    monkeypatch.setattr(launcher, "checked", forbidden)
    with pytest.raises(launcher.LaunchError, match="not from this checkout"):
        launcher.pg_down(tmp_path, {"pg": 55432, "bin": str(tmp_path)})


def test_initdb_password_file_grants_exact_user_and_system_then_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = "S-1-5-21-100-200-300-400"
    commands: list[list[str]] = []

    def checked(command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[0] == "whoami.exe":
            return subprocess.CompletedProcess(command, 0, f'"runner","{sid}"', "")
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(launcher, "checked", checked)
    with launcher.initdb_password_file(tmp_path, "synthetic-secret") as password_file:
        assert password_file.read_text(encoding="ascii") == "synthetic-secret\n"
        assert commands == [
            [
                "icacls.exe",
                str(password_file.parent),
                "/inheritance:r",
                "/grant:r",
                f"*{sid}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
            ],
            [
                "icacls.exe",
                str(password_file),
                "/inheritance:r",
                "/grant:r",
                f"*{sid}:F",
                "*S-1-5-18:F",
            ],
        ]
    assert not password_file.exists()


def test_vendor_archive_checksum_and_path_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    from zipfile import ZipFile

    archive = tmp_path / "vendor.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("pgsql/bin/postgres.exe", b"synthetic")
    target = tmp_path / "extracted"
    monkeypatch.setattr(launcher, "PG_VENDOR_SHA256", "0" * 64)
    with pytest.raises(launcher.LaunchError, match="checksum"):
        launcher.extract_vendor_postgres(archive, target)
    assert not target.exists()
    monkeypatch.setattr(
        launcher, "PG_VENDOR_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    launcher.extract_vendor_postgres(archive, target)
    assert (target / "pgsql" / "bin" / "postgres.exe").read_bytes() == b"synthetic"

    with ZipFile(archive, "w") as bundle:
        bundle.writestr("../escape.exe", b"synthetic")
    monkeypatch.setattr(
        launcher, "PG_VENDOR_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    with pytest.raises(launcher.LaunchError, match="Unsafe"):
        launcher.extract_vendor_postgres(archive, tmp_path / "bad")
    assert not (tmp_path / "escape.exe").exists()
