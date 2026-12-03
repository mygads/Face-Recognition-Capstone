from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "apply_device_setup.py"
SPEC = importlib.util.spec_from_file_location("outbox_replacement_setup", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)

OLD_ID = "11111111-1111-1111-1111-111111111111"
NEW_ID = "22222222-2222-2222-2222-222222222222"
ORIGIN = "https://school.example.test"


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = tmp_path.resolve()
    monkeypatch.setattr(setup, "ROOT", root)
    config = root / "apps" / "edge-agent" / "config" / "edge-agent.yaml"
    appdata = root / "AppData"
    token = appdata / "Presensi" / "device.token"
    state = token.parent / "state"
    outbox = state / "edge-events.sqlite3"
    config.parent.mkdir(parents=True)
    state.mkdir(parents=True)
    config.write_text("untouched config", encoding="utf-8")
    token.write_text("untouched token", encoding="utf-8")
    return dict(
        current=dict(
            mode="AI_EDGE",
            device_id=OLD_ID,
            api={"base_url": ORIGIN, "token_file": str(token)},
            runtime={"outbox_path": str(outbox)},
        ),
        bundle=dict(
            deployment_profile="AI_EDGE", device_id=NEW_ID, core_api_url=ORIGIN
        ),
        config_path=config,
        token_path=token,
        state_dir=state,
        expected_old_id=OLD_ID,
        expected_origin=ORIGIN,
        local_appdata=appdata,
    )


def test_moves_complete_queue_group_and_preserves_binding_files(
    installation: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = installation["state_dir"]
    files = {
        "edge-events.sqlite3": b"database test fixture",
        "edge-events.sqlite3-wal": b"pending WAL fixture",
        "edge-events.sqlite3-shm": b"SHM fixture",
        "edge-events.sqlite3-journal": b"journal fixture",
        f"managed-config-{OLD_ID}.json": b"cached settings fixture",
    }
    for name, body in files.items():
        (state / name).write_bytes(body)
    watched: list[tuple[Path, ...]] = []
    monkeypatch.setattr(setup, "_verify_windows_outbox_idle", watched.append)
    allowed = setup._replacement_preflight(**installation)
    assert not watched
    archive = state.with_name("state-archive-fixture")
    setup._archive_queue(state, allowed, archive)
    assert [allowed] == watched
    assert {p.name: p.read_bytes() for p in archive.iterdir()} == files
    assert not state.exists()
    assert installation["config_path"].read_text() == "untouched config"
    assert installation["token_path"].read_text() == "untouched token"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("uuid", "does not match"),
        ("same-device", "token rotation"),
        ("origin", "approved HTTPS"),
        ("custom", "custom queue"),
        ("other-file", "other data"),
    ],
)
def test_invalid_replacement_keeps_queue(
    installation: dict[str, Any], change: str, error: str
) -> None:
    outbox = installation["state_dir"] / "edge-events.sqlite3"
    outbox.write_bytes(b"unchanged")
    if change == "uuid":
        installation["expected_old_id"] = NEW_ID
    elif change == "same-device":
        installation["bundle"]["device_id"] = OLD_ID
    elif change == "origin":
        installation["bundle"]["core_api_url"] = "https://other.example.test"
    elif change == "custom":
        installation["current"]["runtime"]["outbox_path"] = str(outbox) + ".custom"
    else:
        outbox.with_name("unrelated.txt").write_bytes(b"unrelated")
    with pytest.raises(ValueError, match=error):
        setup._replacement_preflight(**installation)
    assert outbox.read_bytes() == b"unchanged"
    assert not list(outbox.parent.parent.glob("state-archive-*"))


def test_failed_idle_check_moves_nothing(
    installation: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = installation["state_dir"]
    outbox = state / "edge-events.sqlite3"
    outbox.write_bytes(b"unchanged")

    def busy(files: tuple[Path, ...]) -> None:
        raise ValueError("agent busy")

    monkeypatch.setattr(setup, "_verify_windows_outbox_idle", busy)
    with pytest.raises(ValueError, match="busy"):
        setup._archive_queue(
            state,
            setup._replacement_preflight(**installation),
            state.with_name("state-archive-fixture"),
        )
    assert outbox.read_bytes() == b"unchanged"


def test_default_setup_still_refuses_rebinding_existing_queue(
    installation: dict[str, Any],
) -> None:
    state = installation["state_dir"]
    wal = state / "edge-events.sqlite3-wal"
    wal.write_bytes(b"unchanged")
    with pytest.raises(ValueError, match="Cannot change device binding"):
        setup._setup_outbox(
            installation["bundle"],
            installation["current"],
            installation["config_path"],
            state,
        )
    assert wal.read_bytes() == b"unchanged"


def test_interrupted_replacement_restores_previous_queue_and_binding(
    installation: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = installation["state_dir"]
    outbox = state / "edge-events.sqlite3"
    outbox.write_bytes(b"pending old rows fixture")
    monkeypatch.setattr(setup, "_verify_windows_outbox_idle", lambda files: None)
    real_replace = setup.os.replace
    config = installation["config_path"]
    token = installation["token_path"]

    def fail_closed(source: Path, destination: Path) -> None:
        if destination == token:
            raise OSError("simulated credential write failure")
        real_replace(source, destination)

    monkeypatch.setattr(setup.os, "replace", fail_closed)
    with pytest.raises(OSError, match="simulated credential"):
        setup._apply_files(
            config,
            b"new config",
            config.read_bytes(),
            token,
            b"new token",
            replace_queue=setup._replacement_preflight(**installation),
        )
    assert outbox.read_bytes() == b"pending old rows fixture"
    assert config.read_text() == "untouched config"
    assert token.read_text() == "untouched token"
    assert not setup._journal_path(config).exists()
    assert not list(state.parent.glob("state-archive-*"))


def test_crash_recovery_keeps_archive_on_completed_activation(
    installation: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = installation["state_dir"]
    outbox = state / "edge-events.sqlite3"
    outbox.write_bytes(b"pending old rows fixture")
    monkeypatch.setattr(setup, "_verify_windows_outbox_idle", lambda files: None)
    original_recover = setup._recover_files

    def simulated_crash(config: Path, token: Path) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(setup, "_recover_files", simulated_crash)
    config = installation["config_path"]
    token = installation["token_path"]
    with pytest.raises(KeyboardInterrupt):
        setup._apply_files(
            config,
            b"new config",
            config.read_bytes(),
            token,
            b"new token",
            replace_queue=setup._replacement_preflight(**installation),
        )
    assert setup._journal_path(config).is_file()
    assert original_recover(config, token) == "kept the completed activation"
    assert config.read_bytes() == b"new config"
    assert token.read_bytes() == b"new token"
    archive = next(state.parent.glob("state-archive-*"))
    assert (archive / outbox.name).read_bytes() == b"pending old rows fixture"
    assert not state.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="uses real Windows sharing modes")
def test_windows_probe_refuses_live_sqlite_and_accepts_closed_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Suppress only global process enumeration in the fixture. The actual
    # PowerShell executable and FileStream(Open, ReadWrite, None) are unmocked.
    fake_process_inventory = """
function Get-CimInstance {
    param([string]$ClassName)
    if ($ClassName -ne 'Win32_Process') { throw 'Unexpected fixture query.' }
}
"""
    monkeypatch.setattr(
        setup,
        "_WINDOWS_OUTBOX_IDLE_CHECK",
        fake_process_inventory + setup._WINDOWS_OUTBOX_IDLE_CHECK,
    )
    db = tmp_path / "edge-events.sqlite3"
    with closing(sqlite3.connect(db)) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE fake_outbox (status TEXT NOT NULL)")
        live.execute("INSERT INTO fake_outbox VALUES ('pending')")
        live.commit()
        with pytest.raises(ValueError, match="Stop the old agent"):
            setup._verify_windows_outbox_idle((db,))
    before = db.read_bytes()
    setup._verify_windows_outbox_idle((db,))
    assert db.read_bytes() == before


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows PowerShell parser")
def test_parse_windows_camera_installer_without_executing_it() -> None:
    script = SCRIPT.with_name("install-camera-device.ps1")
    windows_root = Path(os.environ["SystemRoot"])
    powershell = windows_root / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {**os.environ, "PRESENSI_TEST_INSTALLER_PATH": str(script)}
    command = r"""
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile(
    $env:PRESENSI_TEST_INSTALLER_PATH, [ref]$tokens, [ref]$errors
)
if ($errors.Count -ne 0) {
    $errors | ForEach-Object { Write-Error $_.Message -ErrorAction Continue }
    exit 1
}
"""
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_aggregate_count_only_from_disposable_copy(tmp_path: Path) -> None:
    snapshot = tmp_path / "edge-events.sqlite3"
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute("CREATE TABLE edge_event_outbox (status TEXT, payload_json TEXT)")
        conn.executemany(
            "INSERT INTO edge_event_outbox VALUES (?, ?)",
            [("pending", "synthetic"), ("pending", "synthetic"), ("dead_letter", "{}")],
        )
        conn.commit()
    assert setup._count_queue_copy(snapshot) == (2, 1)
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute("INSERT INTO edge_event_outbox VALUES ('unexpected', '{}')")
        conn.commit()
    with pytest.raises(ValueError, match="Unknown queue statuses"):
        setup._count_queue_copy(snapshot)


def test_cancelling_review_never_confirms_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup, "_verify_windows_outbox_idle", lambda files: None)
    monkeypatch.setattr(setup, "_snapshot_queue", lambda files, root: None)
    monkeypatch.setattr("builtins.input", lambda prompt: "ARCHIVE")
    with pytest.raises(ValueError, match="cancelled"):
        setup._review_replacement_outbox((), tmp_path)


def test_changed_queue_fingerprint_restores_old_binding(
    installation: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = installation["state_dir"]
    outbox = state / "edge-events.sqlite3"
    outbox.write_bytes(b"captured old queue")
    config = installation["config_path"]
    token = installation["token_path"]
    monkeypatch.setattr(setup, "_verify_windows_outbox_idle", lambda files: None)
    monkeypatch.setattr(
        setup,
        "_snapshot_queue",
        lambda files, root: setup.QueueSnapshot(1, 0, "changed"),
    )
    with pytest.raises(ValueError, match="changed or could not be checked"):
        setup._apply_files(
            config,
            b"new config",
            config.read_bytes(),
            token,
            b"new token",
            replace_queue=setup._replacement_preflight(**installation),
            reviewed_queue=setup.QueueSnapshot(1, 0, "known"),
        )
    assert outbox.read_bytes() == b"captured old queue"
    assert config.read_text() == "untouched config"
    assert token.read_text() == "untouched token"
    assert not setup._journal_path(config).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows ACL and share modes")
def test_windows_count_includes_copied_wal_without_opening_source(
    tmp_path: Path,
) -> None:
    private = tmp_path / "private"
    private.mkdir()
    who = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    match = re.search(r"\bS-1-\d+(?:-\d+)+\b", who.stdout)
    assert match is not None
    subprocess.run(
        [
            "icacls.exe",
            str(private),
            "/inheritance:r",
            "/grant:r",
            f"*{match[0]}:(OI)(CI)F",
            "*S-1-5-18:(OI)(CI)F",
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )
    staged = private / "state"
    staged.mkdir()
    producer = tmp_path / "producer.sqlite3"
    db = staged / "edge-events.sqlite3"
    wal = db.with_name(f"{db.name}-wal")
    with closing(sqlite3.connect(producer)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE edge_event_outbox (status TEXT)")
        conn.commit()
        assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
        conn.execute("INSERT INTO edge_event_outbox VALUES ('pending')")
        conn.commit()
        # Synthetic producer is idle and directly owned by this test.
        shutil.copyfile(producer, db)
        shutil.copyfile(producer.with_name(f"{producer.name}-wal"), wal)
    original = (db.read_bytes(), wal.read_bytes())
    snapshot = setup._snapshot_queue((db, wal), private, diagnose=True)
    assert snapshot is not None and (snapshot.pending, snapshot.dead_letter) == (1, 0)
    assert (db.read_bytes(), wal.read_bytes()) == original
    assert sorted(path.name for path in staged.iterdir()) == sorted((db.name, wal.name))
    assert [path.name for path in private.iterdir()] == ["state"]


@pytest.mark.parametrize("kind", ["docker", "native"])
def test_local_replacement_scopes_queue_and_rolls_back(
    installation: dict[str, Any], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import hashlib

    root = setup.ROOT
    namespace = "PresensiLocalDev" if kind == "docker" else "PresensiNativeEdge"
    normalized = str(root).lower() if kind == "docker" else os.path.normcase(str(root))
    key = hashlib.sha256(normalized.encode()).hexdigest()[
        : 16 if kind == "docker" else 20
    ]
    home = installation["local_appdata"] / namespace / key
    home.mkdir(parents=True)
    state = home / ("state" if kind == "docker" else "camera-state")
    state.mkdir()
    config, token = home / "edge-agent.yaml", home / "device.token"
    outbox = state / "edge-events.sqlite3"
    config.write_bytes(b"old config")
    token.write_bytes(b"old token")
    outbox.write_bytes(b"pending events")
    origin = "http://127.0.0.1:18000"
    installation.update(
        config_path=config,
        token_path=token,
        state_dir=state,
        expected_origin=origin,
        local_kind=kind,
    )
    installation["bundle"]["core_api_url"] = origin
    installation["current"]["api"] = {"base_url": origin, "token_file": str(token)}
    installation["current"]["runtime"]["outbox_path"] = str(outbox)
    monkeypatch.setattr(setup, "_verify_windows_outbox_idle", lambda _: None)
    allowed = setup._replacement_preflight(**installation)
    with pytest.raises(ValueError, match="approved HTTPS"):
        setup._replacement_preflight(**{**installation, "local_kind": None})
    real_replace = setup.os.replace

    def fail_token(source: Path, destination: Path) -> None:
        if destination == token:
            raise OSError("write failed")
        real_replace(source, destination)

    monkeypatch.setattr(setup.os, "replace", fail_token)
    with pytest.raises(OSError, match="write failed"):
        setup._apply_files(
            config,
            b"new config",
            config.read_bytes(),
            token,
            b"new token",
            replace_queue=allowed,
            replacement_state_name=state.name,
        )
    assert outbox.read_bytes() == b"pending events"
    assert config.read_bytes() == b"old config"
    assert token.read_bytes() == b"old token"
    monkeypatch.setattr(setup.os, "replace", real_replace)
    setup._apply_files(
        config,
        b"new config",
        config.read_bytes(),
        token,
        b"new token",
        replace_queue=allowed,
        replacement_state_name=state.name,
    )
    assert token.read_bytes() == b"new token"
    assert not state.exists()
    assert (
        next(home.glob("state-archive-*")) / outbox.name
    ).read_bytes() == b"pending events"


def test_local_replacement_credential_never_calls_non_loopback() -> None:
    with pytest.raises(ValueError, match="loopback"):
        setup._verify_local_replacement_credential(
            {"core_api_url": ORIGIN, "device_id": NEW_ID, "token": "fixture"}
        )
