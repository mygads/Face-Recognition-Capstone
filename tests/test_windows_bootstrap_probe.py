"""Stop bootstrapping safely when the synthetic Core probe makes no progress."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "bootstrap-camera-device.ps1"
SHELL = shutil.which("pwsh") or shutil.which("powershell")
pytestmark = pytest.mark.skipif(not SHELL, reason="PowerShell is required")
SHELL_STARTUP_SECONDS = 20
PROBE_EXIT_SECONDS = 5
SERVER_STALL_SECONDS = 9


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_bootstrap_probe_aborts_an_unresponsive_core(
    tmp_path: Path, phase: str
) -> None:
    seen = threading.Event()
    stop = threading.Event()

    class SlowCore(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.set()
            if phase == "body":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"{")
                self.wfile.flush()
            stop.wait(timeout=SERVER_STALL_SECONDS)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    assert SHELL is not None
    with ThreadingHTTPServer(("127.0.0.1", 0), SlowCore) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            bundle = tmp_path / "synthetic.json"
            device_id = str(uuid4())
            bundle.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "deployment_profile": "AI_EDGE",
                        "core_api_url": f"http://127.0.0.1:{server.server_port}",
                        "device_id": device_id,
                        "model_version": "fixture-v1",
                        "token": "synthetic_fixture_" + "t" * 40,
                    }
                )
            )
            environment = {
                key: value
                for key, value in os.environ.items()
                if not key.lower().endswith("_proxy")
                and not key.startswith("PRESENSI_")
            }
            environment.update(
                TEST_BOOTSTRAP_SCRIPT=str(SCRIPT),
                TEST_BUNDLE_PATH=str(bundle),
                LOCALAPPDATA=str(tmp_path / "must-not-be-created"),
            )
            with subprocess.Popen(
                [
                    SHELL,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    (
                        "function py { $global:LASTEXITCODE = 0 }; "
                        "& $env:TEST_BOOTSTRAP_SCRIPT -UseWorkingCopy "
                        "-BundlePath $env:TEST_BUNDLE_PATH -CoreProbeTimeoutSeconds 1"
                    ),
                ],
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
            ) as process:
                try:
                    # PowerShell launch/JIT/setup is separate from the actual
                    # timeout regression. Start the exit budget when Core has
                    # received the request, while it is still deliberately stalled.
                    startup_deadline = monotonic() + SHELL_STARTUP_SECONDS
                    while not seen.wait(timeout=0.1):
                        assert process.poll() is None, (
                            "Bootstrap exited before probing Core."
                        )
                        assert monotonic() < startup_deadline, (
                            "Bootstrap did not reach Core."
                        )
                    stdout, stderr = process.communicate(timeout=PROBE_EXIT_SECONDS)
                    returncode = process.returncode
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate(timeout=3)
        finally:
            stop.set()
            server.shutdown()
            worker.join(timeout=3)

    assert seen.is_set()
    assert returncode != 0
    assert "tidak dapat dijangkau" in stderr
    assert "synthetic_fixture_" not in stdout + stderr
    assert not (tmp_path / "must-not-be-created").exists()
