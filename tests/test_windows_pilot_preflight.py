"""Camera-free preflight checks using PowerShell, a throwaway repo and HTTP."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL = shutil.which("pwsh") or shutil.which("powershell")
pytestmark = pytest.mark.skipif(
    not SHELL or not shutil.which("git"), reason="PowerShell and Git are required"
)


class _HealthyHTTP(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        status = 200 if self.path in ("/api/v1/health", "/auth/login") else 404
        self.send_response(status)
        if self.path == "/api/v1/health":
            self.send_header("Content-Type", "application/json; charset=utf-8")
            body = b'{"status":"ok"}'
        else:
            self.send_header("Content-Type", "text/html")
            body = b"<html>Login</html>"
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def healthy_loopback() -> Iterator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), _HealthyHTTP) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _git(worktree: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(worktree), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()


@pytest.mark.parametrize(
    ("scenario", "exit_code", "clean", "tracked", "untracked"),
    [
        ("clean", 0, True, 0, 0),
        ("ignored", 0, True, 0, 0),
        ("tracked", 1, False, 1, 0),
        ("staged", 1, False, 1, 0),
        ("untracked", 1, False, 0, 1),
        ("wrong-commit", 1, True, 0, 0),
        ("no-git-data", 1, None, None, None),
        ("unreadable-index", 1, None, None, None),
        ("unpinned-diagnostic", 0, False, 1, 0),
    ],
)
def test_preflight_checkout_gate(
    tmp_path: Path,
    healthy_loopback: str,
    scenario: str,
    exit_code: int,
    clean: bool | None,
    tracked: int | None,
    untracked: int | None,
) -> None:
    script = tmp_path / "scripts" / "check-windows-pilot.ps1"
    script.parent.mkdir()
    shutil.copyfile(ROOT / "scripts" / script.name, script)
    commit = "0" * 40
    if scenario != "no-git-data":
        _git(tmp_path, "init", "-q")
        (tmp_path / "tracked.txt").write_text("pinned", encoding="utf-8")
        (tmp_path / ".gitignore").write_text("ignored.tmp\n", encoding="utf-8")
        _git(tmp_path, "add", ".")
        _git(
            tmp_path,
            "-c",
            "user.name=Pilot Test",
            "-c",
            "user.email=pilot@example.test",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "Fixture release",
        )
        if scenario != "wrong-commit":
            commit = _git(tmp_path, "rev-parse", "HEAD")
    if scenario in ("tracked", "staged", "unpinned-diagnostic"):
        (tmp_path / "tracked.txt").write_text("locally changed", encoding="utf-8")
        if scenario == "staged":
            _git(tmp_path, "add", "tracked.txt")
    if scenario == "untracked":
        (tmp_path / "untracked.txt").touch()
    if scenario == "unreadable-index":
        (tmp_path / ".git" / "index").write_bytes(b"not an index")
    if scenario == "ignored":
        (tmp_path / "ignored.tmp").touch()

    assert SHELL is not None
    args = [
        SHELL,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-CoreOrigin",
        healthy_loopback,
        "-WebOrigin",
        healthy_loopback,
        "-SkipCameraInventory",
    ]
    if scenario != "unpinned-diagnostic":
        args += ["-ExpectedCommit", commit]
    result = subprocess.run(
        args, check=False, capture_output=True, text=True, timeout=25
    )
    assert result.returncode == exit_code, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["core_http_200"] and report["web_http_200"]
    assert report["core_health_ok"] is True
    assert report["cek_dasar_lulus"] is (exit_code == 0)
    assert report["checkout_bersih"] is clean
    assert report["perubahan_tracked"] == tracked
    assert report["berkas_untracked"] == untracked
    match = (
        None
        if scenario == "unpinned-diagnostic"
        else scenario
        not in (
            "wrong-commit",
            "no-git-data",
        )
    )
    assert report["cocok_commit_diharapkan"] is match
    assert report["presensi_otomatis_terverifikasi"] is False


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/html", b"<html>Reverse proxy placeholder</html>"),
        ("text/plain", b'{"status":"ok"}'),
        ("application/json", b'{"status":"degraded"}'),
        ("application/json", b'{"status":'),
        ("application/json", b'[{"status":"ok"}]'),
    ],
)
def test_pilot_rejects_unhealthy_core_even_with_http_200(
    content_type: str, body: bytes
) -> None:
    class CoreHTTP(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            assert self.path == "/api/v1/health"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), CoreHTTP) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            assert SHELL is not None
            result = subprocess.run(
                [
                    SHELL,
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(ROOT / "scripts" / "check-windows-pilot.ps1"),
                    "-CoreOrigin",
                    f"http://127.0.0.1:{server.server_port}",
                    "-SkipCameraInventory",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=25,
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert result.returncode == 1, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["core_http_200"] is True
    assert report["core_health_ok"] is False
    assert report["cek_dasar_lulus"] is False
    assert report["presensi_otomatis_terverifikasi"] is False
