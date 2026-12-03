"""Isolated native Windows smoke. Run from a committed candidate checkout.

    py -3 scripts/test-windows-native-smoke.py [--pg-archive LOCAL_VENDOR_ZIP]

Only synthetic accounts and loopback sockets are used. No camera, Docker,
scheduler, administrator privileges, or machine-wide install is requested.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlencode
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
    urlopen,
)
from zipfile import ZipFile

PG_URL = (
    "https://get.enterprisedb.com/postgresql/"
    "postgresql-16.16-2-windows-x64-binaries.zip"
)
PG_SHA256 = "add1de261b150e6923266abee293f05050795e73f5356158aee4221a2170c073"
ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = Path("scripts/windows-native-edge.py")
HEALTH_ROUTE = "/api/v1/health"
ADMIN = "admin@local.test"
DB = "presensi_native"


class SmokeError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def require(condition: bool, label: str) -> None:
    if not condition:
        raise SmokeError(label)


# Report fixed categories only: raw output can contain paths, URLs or secrets.
DIAGNOSTIC_TAIL_BYTES = 24 * 1024
SETUP_STAGES = frozenset(
    {
        "state-directory",
        "checkout-state",
        "postgres-binary-check",
        "python-venv",
        "python-dependencies",
        "web-dependencies",
        "web-camera-model",
        "evaluation-models",
        "postgres-init",
        "postgres-preflight",
        "postgres-start",
        "postgres-auth",
        "migrations",
        "role-seeds",
        "admin-bootstrap",
        "postgres-stop",
        "setup-marker",
    }
)
CHECKED_LABELS = frozenset(
    {
        "whoami.exe",
        "icacls.exe",
        "python.exe",
        "postgres.exe",
        "pg_ctl.exe",
        "initdb.exe",
        "psql.exe",
        "Python dependencies",
        "Web dependencies",
        "Web camera model",
        "Checksum-pinned evaluation models",
        "Initialize the dedicated native PostgreSQL cluster",
        "Local authenticated PostgreSQL query",
        "PostgreSQL startup",
        "PostgreSQL shutdown",
        "Database migrations",
        "Role seeds",
        "Initial admin",
    }
)
EXCEPTION_NAMES = frozenset(
    {
        "TimeoutExpired",
        "CalledProcessError",
        "OSError",
        "FileNotFoundError",
        "PermissionError",
        "ValueError",
        "KeyError",
        "TypeError",
        "UnicodeDecodeError",
        "NotADirectoryError",
        "FileExistsError",
    }
)
GUARD_MESSAGES = {
    "Could not determine the current Windows account.": "windows-account",
    "Use PostgreSQL 16 binaries from one distribution.": "postgres-version",
    "Could not verify this checkout's PostgreSQL process.": "postgres-status",
    "Database is not from this checkout; no further action taken.": "postgres-identity",
    "PostgreSQL, API and web must use different ports.": "port-conflict",
}
POSTGRES_ISSUES = (
    (("permission denied", "access is denied"), "permission-denied"),
    (("sharing violation", "already being used by another process"), "sharing"),
    (("address already in use", "could not bind"), "bind-failed"),
    (("authentication failed", "no pg_hba.conf entry"), "authentication-failed"),
    (("incompatible with server", "incompatible database files"), "incompatible-data"),
    (("not a database cluster directory", "is not a database cluster"), "invalid-data"),
    (("not shut down", "abnormal database system shutdown"), "unclean-shutdown"),
    (("could not start server", "could not launch"), "start-failed"),
    (("does not shut down", "could not stop server"), "stop-failed"),
    (("timed out", "timeout expired"), "timeout"),
    (("fatal:", "panic:"), "fatal"),
)
POSTGRES_PROGRESS = (
    (("database system is shut down", "server stopped"), "stopped"),
    (("ready to accept connections", "server started"), "ready"),
    (("waiting for server to start", "starting postgresql"), "starting"),
)


def diagnostic_tail(path: Path) -> str:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & 0x400
        ):
            return ""
        with path.open("rb") as source:
            end = source.seek(0, os.SEEK_END)
            offset = max(0, end - DIAGNOSTIC_TAIL_BYTES)
            source.seek(offset)
            data = source.read(DIAGNOSTIC_TAIL_BYTES)
    except OSError:
        return ""
    if offset:
        _, _, data = data.partition(b"\n")
    return data.decode("utf-8", errors="replace")


def launcher_diagnostics(log: str) -> tuple[str, str]:
    stage, issue = "unknown", "unclassified"
    for raw in reversed(log.splitlines()):
        line = raw.strip()
        if stage == "unknown" and line.startswith("Native setup stage: "):
            candidate = line.removeprefix("Native setup stage: ")
            if candidate in SETUP_STAGES:
                stage = candidate
        if issue == "unclassified":
            if line.startswith("Native AI Edge: "):
                guard = GUARD_MESSAGES.get(line.removeprefix("Native AI Edge: "))
                if guard is not None:
                    issue = guard
            match = re.match(
                r"^Native AI Edge: ([\w .-]{1,64}) failed \(exit (-?\d{1,10})\)\."
                r"(?:$| See )",
                line,
                flags=re.ASCII,
            )
            if match and match[1] in CHECKED_LABELS:
                issue = f"{match[1]} exit {int(match[2])}"
                category = re.search(
                    r"See initdb diagnostics: "
                    r"(permission-denied-(?:chmod|mkdir|access-dir|exec|other|"
                    r"(?:open|read|write)-(?:password-file|bootstrap-file|data-file|"
                    r"server-binary|unknown-file))|"
                    r"nonempty|missing-file|locale-or-environment|"
                    r"restricted-token|child-process|missing-dll|unclassified)\.$",
                    line,
                )
                if category:
                    issue += f" ({category[1]})"
            failure = re.fullmatch(
                r"Native AI Edge failed \(([A-Za-z]+)\)\. Check local logs\.", line
            )
            if failure and failure[1] in EXCEPTION_NAMES:
                issue = failure[1]
        if stage != "unknown" and issue != "unclassified":
            break
    return stage, issue


def postgres_diagnostics(log: str) -> str:
    progress = "unavailable"
    for raw in reversed(log.splitlines()):
        line = raw.lower()
        for phrases, issue in POSTGRES_ISSUES:
            if any(phrase in line for phrase in phrases):
                return issue
        if progress == "unavailable":
            for phrases, candidate in POSTGRES_PROGRESS:
                if any(phrase in line for phrase in phrases):
                    progress = candidate
                    break
    return progress


def report_setup_diagnostics(log: Path, state: Path, code: int) -> None:
    stage, issue = launcher_diagnostics(diagnostic_tail(log))
    control = postgres_diagnostics(diagnostic_tail(state / "postgres-control.log"))
    server = postgres_diagnostics(diagnostic_tail(state / "postgres.log"))
    print(
        f"Native setup diagnostics: exit={code}; stage={stage}; launcher={issue}; "
        f"pg_ctl={control}; postgres={server}",
        file=sys.stderr,
    )


def extract(archive: Path, target: Path) -> None:
    with ZipFile(archive) as bundle:
        for name in bundle.namelist():
            path = PurePosixPath(name)
            require(
                not path.is_absolute()
                and ".." not in path.parts
                and "\\" not in name
                and ":" not in name,
                "Unexpected archive path.",
            )
        bundle.extractall(target)


def isolate_fixture_acl(path: Path) -> None:
    # PostgreSQL strips Administrators from its Windows child token.
    # Grant only this fixture's owner directly, before extracting its binaries.
    identity = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    sid = re.search(r"\bS-1-\d+(?:-\d+)+\b", identity.stdout, re.IGNORECASE)
    if identity.returncode != 0 or sid is None:
        raise SmokeError("Cannot identify fixture owner.")
    acl = subprocess.run(
        ["icacls.exe", str(path), "/grant:r", f"*{sid[0]}:(OI)(CI)F", "/Q"],
        capture_output=True,
        timeout=15,
        check=False,
    )
    require(acl.returncode == 0, "Cannot set private fixture owner ACL.")


def vendor_archive(tmp: Path, local_archive: Path | None) -> Path:
    archive = local_archive or tmp / "postgres-vendor.zip"
    if local_archive is None:
        with urlopen(PG_URL, timeout=60) as source, archive.open("xb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
    with archive.open("rb") as source:
        require(
            hashlib.file_digest(source, "sha256").hexdigest() == PG_SHA256,
            "PostgreSQL archive does not match the vendor SHA-256.",
        )
    return archive


def spare_ports() -> tuple[int, int, int]:
    # Reserve all three at once, release as a group. If another process claims
    # a port later, the launcher must refuse rather than attach to that app.
    with (
        socket.socket() as pg,
        socket.socket() as api,
        socket.socket() as web,
    ):
        for listener in (pg, api, web):
            listener.bind(("127.0.0.1", 0))
        return pg.getsockname()[1], api.getsockname()[1], web.getsockname()[1]


class Harness:
    def __init__(self, temp: Path) -> None:
        self.temp = temp
        self.checkout = (temp / "repo").resolve()
        self.profile = temp / "profile"
        local = self.profile / "AppData" / "Local"
        roaming = self.profile / "AppData" / "Roaming"
        for directory in (local, roaming, temp / "scratch"):
            directory.mkdir(parents=True)
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("PIP_", "PG"))
        }
        self.env.update(
            LOCALAPPDATA=str(local),
            APPDATA=str(roaming),
            USERPROFILE=str(self.profile),
            HOME=str(self.profile),
            TEMP=str(temp / "scratch"),
            TMP=str(temp / "scratch"),
            PIP_CONFIG_FILE=os.devnull,
            PIP_DISABLE_PIP_VERSION_CHECK="1",
        )
        key = hashlib.sha256(os.path.normcase(str(self.checkout)).encode()).hexdigest()[
            :20
        ]
        self.state = local / "PresensiNativeEdge" / key
        self.owner = "native-smoke-" + secrets.token_hex(8)
        self.pg, self.api, self.web = spare_ports()
        self.origin = f"http://127.0.0.1:{self.web}"
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def command(self, *args: str) -> list[str]:
        return [sys.executable, str(self.checkout / LAUNCHER), *args]

    def quick(self, *args: str, timeout: int = 20) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self.command(*args),
            cwd=self.checkout,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    def request(
        self,
        route: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[str, bytes]:
        req = Request(self.origin + route, data=data, headers=headers or {})
        with self.http.open(req, timeout=8) as response:
            require(response.status == 200, f"HTTP check returned {response.status}.")
            return response.headers.get_content_type(), response.read(1024 * 1024)

    def login(self, password: str, must_change: bool) -> str:
        _, body = self.request(
            "/api/v1/auth/login",
            urlencode({"username": ADMIN, "password": password}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        data = json.loads(body)
        if not isinstance(data, dict):
            raise SmokeError("Synthetic admin login returned an unexpected result.")
        token = data.get("access_token")
        if (
            not isinstance(token, str)
            or not token
            or (data.get("password_change_required") is not must_change)
        ):
            raise SmokeError("Synthetic admin had unexpected password-change status.")
        return token

    def ensure_stopped(self, binary: Path) -> None:
        require(
            self.quick("status", "--owner", self.owner).returncode == 2,
            "Launcher still reports ready after stop.",
        )
        require(
            not (self.state / "running.json").exists(),
            "Launcher run marker was not removed.",
        )
        pg = subprocess.run(
            [
                str(binary / "pg_ctl.exe"),
                "-D",
                str(self.state / "postgres-data"),
                "status",
            ],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        require(pg.returncode == 3, "Private PostgreSQL did not report stopped.")
        for number in (self.pg, self.api, self.web):
            with socket.socket() as listener:
                listener.settimeout(1)
                require(
                    listener.connect_ex(("127.0.0.1", number)) != 0,
                    "A smoke-test loopback port is still listening.",
                )

    def prepare(self, vendor: Path) -> tuple[Path, dict[str, str]]:
        archive = self.temp / "candidate.zip"
        subprocess.run(
            [
                "git",
                "-C",
                str(ROOT),
                "archive",
                "--format=zip",
                f"--output={archive}",
                "HEAD",
            ],
            check=True,
            timeout=90,
        )
        extract(archive, self.checkout)
        require(
            (self.checkout / LAUNCHER).is_file(),
            "Native launcher is not in the committed candidate HEAD.",
        )
        setup_log = self.temp / "setup.log"
        with setup_log.open("wb") as log:
            setup = subprocess.run(
                self.command(
                    "setup",
                    "--auto-postgres",
                    "--pg-archive",
                    str(vendor),
                    "--pg-port",
                    str(self.pg),
                    "--api-port",
                    str(self.api),
                    "--web-port",
                    str(self.web),
                    "--skip-model-download",
                ),
                cwd=self.checkout,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=2200,
                check=False,
            )
        if setup.returncode != 0:
            report_setup_diagnostics(setup_log, self.state, setup.returncode)
            raise SmokeError("Native setup failed; inspect setup.log locally.")
        require((self.state / "setup-ready.json").is_file(), "Setup marker missing.")
        cfg = json.loads((self.state / "settings.json").read_bytes())
        if not isinstance(cfg, dict):
            raise SmokeError("Native fixture settings were not created.")
        binary = self.state / "postgres-vendor" / "pgsql" / "bin"
        require(cfg.get("bin") == str(binary), "Setup did not use private PostgreSQL.")
        self.ensure_stopped(binary)
        bootstrap, db_password = cfg.get("bootstrap"), cfg.get("db_password")
        if not isinstance(bootstrap, str) or not isinstance(db_password, str):
            raise SmokeError("Native fixture secrets were not created.")
        absent_camera = self.quick("start", "--require-camera")
        require(
            absent_camera.returncode == 2
            and "Camera required but not paired" in absent_camera.stderr,
            "Camera-required start did not refuse the unpaired fixture.",
        )
        return binary, {"bootstrap": bootstrap, "db_password": db_password}

    def desired_migration(self) -> str:
        python = self.state / "venv" / "Scripts" / "python.exe"
        heads = subprocess.run(
            [str(python), "-I", "-m", "alembic", "-c", "apps/api/alembic.ini", "heads"],
            cwd=self.checkout,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        desired = re.findall(r"(?m)^([0-9a-f]+) \(head\)$", heads.stdout)
        if heads.returncode != 0 or not desired:
            raise SmokeError("Could not determine the expected Alembic head.")
        return "\n".join(sorted(desired))

    def migration(self, binary: Path, cfg: dict[str, str]) -> str:
        env = {
            key: value
            for key, value in self.env.items()
            if not key.upper().startswith("PG")
        }
        env.update(PGPASSWORD=cfg["db_password"], PGCONNECT_TIMEOUT="3")
        result = subprocess.run(
            [
                str(binary / "psql.exe"),
                "-XAt",
                "-w",
                "-h",
                "127.0.0.1",
                "-p",
                str(self.pg),
                "-U",
                DB,
                "-d",
                DB,
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "SELECT version_num FROM alembic_version ORDER BY version_num",
            ],
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=8,
            check=False,
        )
        require(
            result.returncode == 0 and bool(result.stdout.strip()),
            "Authenticated isolated database migration query failed.",
        )
        return result.stdout.strip()

    def cycle(
        self,
        binary: Path,
        cfg: dict[str, str],
        new_password: str,
        attempt: int,
        expected_head: str,
    ) -> None:
        with (self.temp / f"start-{attempt}.log").open("wb") as output:
            process = subprocess.Popen(
                self.command("start", "--without-camera", "--owner", self.owner),
                cwd=self.checkout,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 200
                while time.monotonic() < deadline:
                    require(
                        process.poll() is None,
                        "Native runner exited before ready.",
                    )
                    result = self.quick("status", "--owner", self.owner)
                    if result.returncode == 0:
                        require(
                            all(
                                flag in result.stdout
                                for flag in (
                                    "DB=OK",
                                    "Core=OK",
                                    "Web=OK",
                                    "Camera=Bypassed",
                                )
                            ),
                            "Runtime status did not confirm required services.",
                        )
                        break
                    time.sleep(1)
                else:
                    raise SmokeError("Timed out waiting for native readiness.")
                require(
                    json.loads(self.request(HEALTH_ROUTE)[1]) == {"status": "ok"},
                    "Same-origin API health was incorrect.",
                )
                require(self.request("/")[0] == "text/html", "Web HTML not served.")
                require(
                    self.migration(binary, cfg) == expected_head,
                    "Private database does not have the expected Alembic head.",
                )
                if attempt == 1:
                    require(
                        self.quick("stop").returncode == 2,
                        "Wrong owner was allowed to stop the native runner.",
                    )
                    previous = cfg["bootstrap"]
                    token = self.login(previous, True)
                    _, body = self.request(
                        "/api/v1/auth/change-password",
                        json.dumps(
                            {"current_password": previous, "new_password": new_password}
                        ).encode(),
                        {
                            "Content-Type": "application/json",
                            "Authorization": "Bearer " + token,
                        },
                    )
                    require(
                        json.loads(body).get("password_changed") is True,
                        "Synthetic admin password change failed.",
                    )
                self.login(new_password, False)
            finally:
                if process.poll() is None:
                    stopped = self.quick("stop", "--owner", self.owner, timeout=110)
                    require(stopped.returncode == 0, "Cooperative stop failed.")
                require(
                    process.wait(timeout=30) == 0,
                    "Native runner exit was nonzero.",
                )
                self.ensure_stopped(binary)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-archive", type=Path)
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info < (3, 11):
        parser.error("This smoke requires Windows and Python 3.11 or newer.")
    # The GitHub worker profile's inherited TEMP is not guaranteed to be
    # accessible to PostgreSQL's restricted child. Use the job's temp volume,
    # then explicitly grant the current SID inside the disposable fixture only.
    runner_temp = (
        os.environ.get("RUNNER_TEMP") if os.environ.get("GITHUB_ACTIONS") else None
    )
    temp = Path(
        tempfile.mkdtemp(prefix="presensi-native-smoke-", dir=runner_temp)
    ).resolve()
    try:
        isolate_fixture_acl(temp)
        vendor = vendor_archive(temp, args.pg_archive)
        fixture = Harness(temp)
        binary, cfg = fixture.prepare(vendor)
        new_password = "Smoke-" + secrets.token_urlsafe(26) + "-9aZ"
        expected = fixture.desired_migration()
        fixture.cycle(binary, cfg, new_password, 1, expected)
        fixture.cycle(binary, cfg, new_password, 2, expected)
        shutil.rmtree(temp)
    except (
        SmokeError,
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
    ) as err:
        # Auth/connection exceptions and process diagnostics are not echoed.
        info = str(err) if isinstance(err, SmokeError) else type(err).__name__
        print(f"FAIL {info}; isolated evidence retained at {temp}", file=sys.stderr)
        return 1
    print(
        "PASS automatic private PostgreSQL/native setup, same-origin health/login, "
        "two clean starts/stops, "
        "and changed synthetic admin password persistence; camera not run."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
