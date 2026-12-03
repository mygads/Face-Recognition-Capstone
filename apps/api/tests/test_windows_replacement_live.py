"""Windows integration: real Core HTTP routes, installer CLI and SQLite outbox.

All identities and data are generated inside the disposable API test database.
No installed service, camera, school database or operational device is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn
import yaml
from sqlalchemy.orm import Session, sessionmaker
from test_master_data import api_database  # noqa: F401

from presensi_api.main import app
from presensi_edge_agent.outbox import EventOutbox

ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / "scripts" / "apply_device_setup.py"

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="requires actual Windows file sharing and ACLs"
)


@pytest.fixture
def core_http(
    api_database: sessionmaker[Session],  # noqa: F811
) -> Generator[httpx.Client, None, None]:
    # The existing API fixture overrides the database with an in-memory test
    # schema and supplies a synthetic admin principal. Device authentication
    # is NOT overridden. Serve the actual ASGI application over loopback.
    assert api_database.kw["bind"].url.database is None
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                loop="asyncio",
                http="h11",
                lifespan="off",
                access_log=False,
                log_level="error",
                proxy_headers=False,
            )
        )
        worker = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while (
                not server.started and worker.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            assert server.started, "Disposable Core HTTP server did not start"
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False
            ) as client:
                yield client
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            assert not worker.is_alive(), "Disposable Core failed to stop"


def synthetic_event(device: str) -> dict[str, object]:
    # Only the recognition event contract; no biometric data or actual student.
    return {
        "event_id": str(uuid4()),
        "device_id": device,
        "session_id": str(uuid4()),
        "student_id": None,
        "outcome": "unknown",
        "similarity": None,
        "confidence": None,
        "margin": None,
        "liveness_passed": None,
        "liveness_score": None,
        "occurred_at": datetime.now(UTC).isoformat(),
        "model_name": "synthetic",
        "model_version": "replacement-test",
    }


@pytest.mark.parametrize("kind", ["docker", "native"])
def test_real_windows_replacement_with_pending_outbox(
    tmp_path: Path, core_http: httpx.Client, kind: str
) -> None:
    root = ROOT.resolve()
    origin = str(core_http.base_url).rstrip("/")
    local_data = (tmp_path / "isolated-appdata").resolve()
    local_data.mkdir()
    namespace = "PresensiLocalDev" if kind == "docker" else "PresensiNativeEdge"
    normalized = str(root).lower() if kind == "docker" else os.path.normcase(str(root))
    key = hashlib.sha256(normalized.encode()).hexdigest()[
        : 16 if kind == "docker" else 20
    ]
    home = local_data / namespace / key
    home.mkdir(parents=True)
    state = home / ("state" if kind == "docker" else "camera-state")
    config = home / "edge-agent.yaml"
    binding_file = home / "device.token"
    outbox = state / "edge-events.sqlite3"

    lab = core_http.post(
        "/api/v1/laboratories", json={"code": "LAB-REP", "name": "Synthetic Lab"}
    )
    assert lab.status_code == 201

    def provision(name: str) -> tuple[str, str, Path]:
        created = core_http.post(
            "/api/v1/devices",
            json={
                "laboratory_id": lab.json()["id"],
                "name": name,
                "device_type": "edge_pc",
                "deployment_profile": "AI_EDGE",
            },
        )
        assert created.status_code == 201
        device = str(created.json()["device_id"])
        issued = core_http.post(f"/api/v1/devices/{device}/credentials")
        assert issued.status_code == 201
        fixture_credential = str(issued.json()["token"])
        bundle = home / f"{name}.json"
        bundle.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "deployment_profile": "AI_EDGE",
                    "device_id": device,
                    "core_api_url": origin,
                    "token": fixture_credential,
                }
            ),
            encoding="utf-8",
        )
        return device, fixture_credential, bundle

    old, old_fixture, old_bundle = provision("old")
    new, new_fixture, new_bundle = provision("new")
    env = {**os.environ, "LOCALAPPDATA": str(local_data)}

    def invoke(
        bundle: Path, *, extra: list[str] | None = None, answer: str = ""
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [
                sys.executable,
                str(HELPER),
                "--bundle",
                str(bundle),
                "--config",
                str(config),
                "--token-file",
                str(binding_file),
                "--state-dir",
                str(state),
                "--local-preview-web-port",
                "15175",
                *(extra or []),
            ],
            env=env,
            cwd=root,
            input=answer,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
            timeout=100,
        )
        # Test-only values must not appear in operator logs.
        assert all(
            value not in result.stdout + result.stderr
            for value in (old_fixture, new_fixture)
        )
        return result

    def device_headers(device: str, fixture_value: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {fixture_value}", "X-Device-ID": device}

    def device_status(device: str, fixture_value: str) -> int:
        return core_http.get(
            f"/api/v1/devices/{device}/device-status",
            headers=device_headers(device, fixture_value),
        ).status_code

    def files() -> dict[str, bytes]:
        return {item.name: item.read_bytes() for item in state.iterdir()}

    assert invoke(old_bundle).returncode == 0
    assert device_status(old, old_fixture) == 200
    assert yaml.safe_load(config.read_bytes())["device_id"] == old
    assert core_http.delete(f"/api/v1/devices/{old}").status_code == 204
    assert device_status(old, old_fixture) in (401, 403, 404)
    assert device_status(new, new_fixture) == 200

    queue = EventOutbox(outbox, max_pending=20)
    try:
        pending_event = queue.enqueue(synthetic_event(old))
        failed_event = queue.enqueue(synthetic_event(old))
        queue.dead_letter(failed_event, status_code=422)
        assert queue.counts() == (1, 1)
        assert outbox.with_name(outbox.name + "-wal").is_file()
        original_config = config.read_bytes()
        original_binding = binding_file.read_bytes()
        replacement = [
            "--replace-token",
            "--replace-revoked-device",
            old,
            "--expected-old-core-origin",
            origin,
            "--review-replacement-queue",
            "--local-replacement-kind",
            kind,
        ]
        default = invoke(new_bundle, extra=["--replace-token"])
        assert default.returncode == 2
        assert "Cannot change device binding" in default.stderr
        busy = invoke(new_bundle, extra=replacement, answer="ARCHIVE\n")
        assert busy.returncode == 2
        assert "Stop the old agent" in busy.stderr
        assert queue.counts() == (1, 1)
        assert queue.due()[0].event_id == pending_event
        assert config.read_bytes() == original_config
        assert binding_file.read_bytes() == original_binding
        assert not list(home.glob("state-archive-*"))
    finally:
        queue.close()

    old_files = files()
    # A wrong replacement bundle must fail authentication before archiving.
    wrong_bundle = home / "wrong.json"
    wrong = json.loads(new_bundle.read_text(encoding="utf-8"))
    wrong["token"] = old_fixture
    wrong_bundle.write_text(json.dumps(wrong), encoding="utf-8")
    rejected = invoke(wrong_bundle, extra=replacement, answer="ARCHIVE\n")
    assert rejected.returncode == 2
    assert "New credential was not verified" in rejected.stderr
    assert files() == old_files

    cancelled = invoke(new_bundle, extra=replacement, answer="\n")
    assert cancelled.returncode == 2
    assert "1 pending, 1 dead-letter" in cancelled.stdout
    assert "Replacement cancelled" in cancelled.stderr
    assert files() == old_files
    assert config.read_bytes() == original_config
    assert binding_file.read_bytes() == original_binding
    assert not list(home.glob("state-archive-*"))

    archived = invoke(new_bundle, extra=replacement, answer="ARCHIVE\n")
    assert archived.returncode == 0, archived.stderr
    assert "1 pending, 1 dead-letter" in archived.stdout
    archives = list(home.glob("state-archive-*"))
    assert len(archives) == 1
    assert {item.name: item.read_bytes() for item in archives[0].iterdir()} == old_files
    assert not state.exists()
    updated = yaml.safe_load(config.read_bytes())
    assert updated["device_id"] == new
    assert Path(updated["runtime"]["outbox_path"]) == outbox

    # New runtime receives a fresh SQLite database; archived events never replay.
    fresh = EventOutbox(outbox, max_pending=20)
    try:
        assert fresh.counts() == (0, 0)
        assert fresh.due() == []
        fresh.enqueue(synthetic_event(new))
        assert fresh.due()[0].payload["device_id"] == new
    finally:
        fresh.close()
    assert {item.name: item.read_bytes() for item in archives[0].iterdir()} == old_files
    assert device_status(new, new_fixture) == 200
    assert device_status(old, old_fixture) in (401, 403, 404)
    heartbeat = core_http.post(
        f"/api/v1/devices/{new}/device-heartbeat",
        headers=device_headers(new, new_fixture),
        json={
            "camera_status": "online",
            "queue_status": {"pending_events": 1, "dead_letter_events": 0},
        },
    )
    assert heartbeat.status_code == 200
