from __future__ import annotations

import argparse
import base64
import contextlib
import csv
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener, urlopen
from uuid import UUID
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
OWNER = re.compile(r"[A-Za-z0-9._-]{1,100}\Z")
NAME = "presensi_native"
WINDOWS_REPARSE_POINT = 0x400
HEALTH_TIMEOUT = 60
PG_VENDOR_URL = (
    "https://get.enterprisedb.com/postgresql/"
    "postgresql-16.16-2-windows-x64-binaries.zip"
)
PG_VENDOR_SHA256 = "add1de261b150e6923266abee293f05050795e73f5356158aee4221a2170c073"


class LaunchError(Exception):
    pass


class StopRequested(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def fingerprint(path: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()[:20]


def home() -> Path:
    path = os.environ.get("LOCALAPPDATA")
    if not path or not Path(path).is_absolute():
        raise LaunchError("LOCALAPPDATA must point to the signed-in Windows user.")
    return Path(path) / "PresensiNativeEdge" / fingerprint(ROOT)


def safe_path(path: Path, *, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if getattr(info, "st_file_attributes", 0) & WINDOWS_REPARSE_POINT:
        raise LaunchError(f"Reparse points are not allowed here: {path}")
    wanted = stat.S_ISDIR if directory else stat.S_ISREG
    if not wanted(info.st_mode):
        raise LaunchError(f"Unexpected file type: {path}")
    return True


def lock_acl(path: Path, *, directory: bool) -> None:
    raw = checked(["whoami.exe", "/user", "/fo", "csv", "/nh"]).stdout
    sid = next(csv.reader(raw.strip().splitlines()))[-1]
    if not re.fullmatch(r"S-1-(?:[0-9]+-)*[0-9]+", sid):
        raise LaunchError("Could not determine the current Windows account.")
    flags = "(OI)(CI)" if directory else ""
    checked(
        [
            "icacls.exe",
            str(path),
            "/inheritance:r",
            "/grant:r",
            f"*{sid}:{flags}F",
            f"*S-1-5-18:{flags}F",
        ]
    )


def private_home(path: Path, *, create: bool) -> None:
    for directory in (path.parent, path):
        if safe_path(directory, directory=True):
            continue
        if not create:
            raise LaunchError("Native setup is not installed for this checkout.")
        directory.mkdir()
        lock_acl(directory, directory=True)


@contextlib.contextmanager
def initdb_password_file(directory: Path, password: str) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(dir=directory) as secret_dir:
        location = Path(secret_dir)
        # A Windows tempfile's private DACL need not propagate to new files.
        # initdb drops Administrators: grant the exact user and SYSTEM only.
        lock_acl(location, directory=True)
        path = location / "pw.txt"
        with path.open("x", encoding="ascii") as handle:
            handle.write(password + "\n")
        lock_acl(path, directory=False)
        yield path


def json_write(path: Path, value: Any) -> None:
    fd, name = tempfile.mkstemp(prefix=".native-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def json_read(path: Path) -> Any:
    if not safe_path(path):
        raise LaunchError(f"Missing {path.name}; run setup or check launcher status.")
    if path.stat().st_size > 1024 * 1024:
        raise LaunchError(f"{path.name} is too large.")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, ValueError):
        raise LaunchError(f"{path.name} is invalid.") from None


def clean_env() -> dict[str, str]:
    exclusions = (
        "DATABASE_",
        "PG",
        "PRESENSI_",
        "JWT_",
        "POSTGRES_",
        "UVICORN_",
        "VITE_",
        "PYTHON",
        "API_PROXY_",
        "NPM_CONFIG_",
        "NODE_OPTIONS",
    )
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(exclusions)}


def checked(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: int = 30,
    label: str | None = None,
    show: bool = False,
) -> subprocess.CompletedProcess[str]:
    identity = label or Path(command[0]).name
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=clean_env() if env is None else env,
        check=False,
        capture_output=not show,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if result.returncode:
        message = f"{identity} failed (exit {result.returncode})."
        if identity == "Initialize the dedicated native PostgreSQL cluster":
            # PostgreSQL errors may print paths, roles, or configuration.
            # Keep diagnostics useful without returning those values.
            stderr = (result.stderr or "").lower()
            categories = (
                (("permission denied", "access is denied"), "permission-denied"),
                (("exists but is not empty",), "nonempty"),
                (("required file", "not found"), "missing-file"),
                (("could not determine", "invalid locale"), "locale-or-environment"),
                (
                    ("could not create restricted token", "could not re-execute"),
                    "restricted-token",
                ),
                (("could not execute", "child process exited"), "child-process"),
            )
            kind = next(
                (
                    key
                    for phrases, key in categories
                    if any(phrase in stderr for phrase in phrases)
                ),
                "missing-dll"
                if result.returncode & 0xFFFFFFFF == 0xC0000135
                else "unclassified",
            )
            if kind == "permission-denied":
                # Disclose the operation, not the reported path or credential.
                denied = next(
                    (
                        line
                        for line in stderr.splitlines()
                        if "permission denied" in line or "access is denied" in line
                    ),
                    "",
                )
                operations = (
                    ("could not change permissions", "chmod"),
                    ("could not create directory", "mkdir"),
                    ("could not access directory", "access-dir"),
                    ("could not open", "open"),
                    ("could not read", "read"),
                    ("could not write", "write"),
                    ("could not execute", "exec"),
                )
                detail = next(
                    (tag for phrase, tag in operations if phrase in denied), "other"
                )
                # File identities are fixed labels; never return the native path.
                if detail in {"open", "read", "write"}:
                    target = next(
                        (
                            tag
                            for marker, tag in (
                                ("pw.txt", "password-file"),
                                ("postgres.bki", "bootstrap-file"),
                                ("postgres-data", "data-file"),
                                ("postgres.exe", "server-binary"),
                            )
                            if marker in denied
                        ),
                        "unknown-file",
                    )
                    detail = f"{detail}-{target}"
                kind = f"{kind}-{detail}"
            message += f" See initdb diagnostics: {kind}."
        raise LaunchError(message)
    return result


@contextlib.contextmanager
def lock(path: Path) -> Iterator[None]:
    if sys.platform != "win32":
        raise LaunchError("Windows only.")
    import msvcrt

    safe_path(path)
    with path.open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise LaunchError(
                "Another operation is already using this checkout."
            ) from None
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def port(raw: int) -> int:
    if type(raw) is not int or not 1024 <= raw <= 65535:
        raise LaunchError("Use a port from 1024 through 65535.")
    return raw


def port_free(number: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if sys.platform == "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", number))
        except OSError:
            return False
    return True


def validate_ports(pg: int, api: int, web: int) -> None:
    if len({port(pg), port(api), port(web)}) != 3:
        raise LaunchError("PostgreSQL, API and web must use different ports.")


def resolve_pg(value: str | None) -> Path:
    directory = (
        Path(value)
        if value is not None
        else (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "PostgreSQL"
            / "16"
            / "bin"
        )
    )
    if not directory.is_absolute():
        raise LaunchError("--pg-bin must be an absolute directory path.")
    directory = directory.resolve()
    for name in ("postgres", "pg_ctl", "initdb", "psql"):
        exe = directory / f"{name}.exe"
        if not exe.is_file():
            raise LaunchError(f"Missing {name}.exe in PostgreSQL 16 --pg-bin.")
        version = checked([str(exe), "--version"]).stdout
        if not re.search(r"\bPostgreSQL\)\s+16(?:[.\s]|$)", version):
            raise LaunchError("Use PostgreSQL 16 binaries from one distribution.")
    return directory


def extract_vendor_postgres(archive: Path, target: Path) -> None:
    with archive.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != PG_VENDOR_SHA256:
            raise LaunchError(
                "PostgreSQL archive checksum mismatch; nothing was installed."
            )
    try:
        with ZipFile(archive) as bundle:
            for info in bundle.infolist():
                name = info.filename
                path = PurePosixPath(name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in name
                    or ":" in name
                    or stat.S_ISLNK(info.external_attr >> 16)
                ):
                    raise LaunchError("Unsafe PostgreSQL archive entry.")
            bundle.extractall(target)
    except BadZipFile:
        raise LaunchError("Invalid PostgreSQL vendor archive.") from None


def provision_postgres(directory: Path, archive: Path | None = None) -> Path:
    # Never replace a system installation or a previously provisioned binary set.
    target = directory / "postgres-vendor"
    if safe_path(target, directory=True):
        return resolve_pg(str(target / "pgsql" / "bin"))
    default = (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "PostgreSQL"
        / "16"
        / "bin"
    )
    if archive is None and default.is_dir():
        return resolve_pg(str(default))
    print(
        "Preparing checksum-verified PostgreSQL 16 binaries (no Windows service).",
        flush=True,
    )
    with tempfile.TemporaryDirectory(prefix="postgres-setup-", dir=directory) as raw:
        staging = Path(raw)
        lock_acl(staging, directory=True)
        downloaded = staging / "postgres.zip"
        if archive is None:
            with (
                urlopen(PG_VENDOR_URL, timeout=60) as source,
                downloaded.open("xb") as output,
            ):
                import shutil

                shutil.copyfileobj(source, output, length=1024 * 1024)
        else:
            downloaded = archive
        extracted = staging / "vendor"
        extract_vendor_postgres(downloaded, extracted)
        resolve_pg(str(extracted / "pgsql" / "bin"))
        if safe_path(target, directory=True):
            raise LaunchError("PostgreSQL binary directory already exists.")
        os.replace(extracted, target)
    return resolve_pg(str(target / "pgsql" / "bin"))


def cfg_read(directory: Path) -> dict[str, Any]:
    cfg = json_read(directory / "settings.json")
    if not isinstance(cfg, dict) or cfg.get("version") != 1:
        raise LaunchError("Native settings version not recognized.")
    if cfg.get("checkout") != str(ROOT):
        raise LaunchError("Settings belong to another checkout.")
    try:
        validate_ports(cfg["pg"], cfg["api"], cfg["web"])
        if not isinstance(cfg["bin"], str) or not Path(cfg["bin"]).is_absolute():
            raise ValueError
        for key in ("db_password", "bootstrap", "jwt", "face_key"):
            if not isinstance(cfg[key], str) or not 32 <= len(cfg[key]) <= 128:
                raise ValueError
    except (ValueError, KeyError):
        raise LaunchError("Native settings are incomplete or invalid.") from None
    return cfg


def endpoints(cfg: dict[str, Any]) -> tuple[str, str]:
    return f"http://127.0.0.1:{cfg['api']}", f"http://127.0.0.1:{cfg['web']}"


def api_env(cfg: dict[str, Any], *, bootstrap: bool = False) -> dict[str, str]:
    env = clean_env()
    model = ROOT / "models" / "weights"
    env.update(
        APP_ENV="development",
        PRESENSI_LOCAL_AI_PROFILE="edge",
        DATABASE_HOST="127.0.0.1",
        DATABASE_PORT=str(cfg["pg"]),
        DATABASE_NAME=NAME,
        DATABASE_USER=NAME,
        DATABASE_PASSWORD=cfg["db_password"],
        JWT_SECRET=cfg["jwt"],
        PRESENSI_FACE_TEMPLATE_KEYS=json.dumps({"native-v1": cfg["face_key"]}),
        PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID="native-v1",
        PRESENSI_ENROLLMENT_YUNET_MODEL_PATH=str(
            model / "face_detection_yunet_2023mar.onnx"
        ),
        PRESENSI_ENROLLMENT_SFACE_MODEL_PATH=str(
            model / "face_recognition_sface_2021dec.onnx"
        ),
        PRESENSI_ENROLLMENT_MODEL_VERSION="opencv-zoo-sface-2021dec",
    )
    if bootstrap:
        env["PRESENSI_BOOTSTRAP_PASSWORD"] = cfg["bootstrap"]
    return env


def pg_cmd(cfg: dict[str, Any], name: str) -> str:
    return str(Path(cfg["bin"]) / f"{name}.exe")


def cluster(directory: Path) -> Path:
    return directory / "postgres-data"


def pg_ctl(directory: Path, cfg: dict[str, Any], *args: str) -> list[str]:
    return [pg_cmd(cfg, "pg_ctl"), "-D", str(cluster(directory)), *args]


def pg_running(directory: Path, cfg: dict[str, Any]) -> bool:
    if not safe_path(cluster(directory), directory=True):
        return False
    if not safe_path(cluster(directory) / "PG_VERSION"):
        return False
    result = subprocess.run(
        pg_ctl(directory, cfg, "status"),
        env=clean_env(),
        cwd=ROOT,
        capture_output=True,
        timeout=5,
    )
    if result.returncode not in (0, 3):
        raise LaunchError("Could not verify this checkout's PostgreSQL process.")
    return result.returncode == 0


def psql(cfg: dict[str, Any], database: str, sql: str) -> str:
    env = clean_env()
    env.update(
        PGPASSWORD=cfg["db_password"], PGCONNECT_TIMEOUT="3", PGCLIENTENCODING="UTF8"
    )
    return checked(
        [
            pg_cmd(cfg, "psql"),
            "--no-psqlrc",
            "--no-password",
            "-XAt",
            "-h",
            "127.0.0.1",
            "-p",
            str(cfg["pg"]),
            "-U",
            NAME,
            "-d",
            database,
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        ],
        env=env,
        label="Local authenticated PostgreSQL query",
        timeout=8,
    ).stdout.strip()


def pg_identity(directory: Path, cfg: dict[str, Any], database: str = NAME) -> None:
    value = psql(cfg, database, "SHOW data_directory")
    if os.path.normcase(str(Path(value).resolve())) != os.path.normcase(
        str(cluster(directory).resolve())
    ):
        raise LaunchError(
            "Database is not from this checkout; no further action taken."
        )


def pg_up(directory: Path, cfg: dict[str, Any]) -> None:
    if pg_running(directory, cfg):
        pg_identity(directory, cfg, "postgres")
        return
    if not port_free(cfg["pg"]):
        raise LaunchError(f"PostgreSQL port {cfg['pg']} is already in use.")
    server_log = directory / "postgres.log"
    control_log = directory / "postgres-control.log"
    safe_path(server_log)
    safe_path(control_log)
    command = pg_ctl(
        directory,
        cfg,
        "-l",
        str(server_log),
        "-o",
        f"-h 127.0.0.1 -p {cfg['pg']}",
        "-w",
        "-t",
        "45",
        "start",
    )
    # On Windows pg_ctl launches a CMD child with inherited standard handles.
    # A pipe can stay open for the life of Postgres even after pg_ctl exits.
    # A regular private file retains diagnostics without waiting for pipe EOF.
    with control_log.open("ab") as output:
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=clean_env(),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=55,
        )
    if result.returncode:
        raise LaunchError(
            f"PostgreSQL startup failed (exit {result.returncode}). "
            f"See {control_log} and {server_log}."
        )


def pg_down(directory: Path, cfg: dict[str, Any]) -> None:
    if pg_running(directory, cfg):
        # PID existence alone can be stale or reused after an unclean shutdown.
        pg_identity(directory, cfg, "postgres")
        checked(
            pg_ctl(directory, cfg, "-w", "-t", "30", "-m", "fast", "stop"),
            label="PostgreSQL shutdown",
            timeout=40,
        )


def python_exe(directory: Path) -> Path:
    return directory / "venv" / "Scripts" / "python.exe"


def model_setup(download: bool) -> None:
    if download:
        checked(
            [sys.executable, str(ROOT / "scripts" / "download_face_models.py")],
            timeout=240,
            show=True,
            label="Checksum-pinned evaluation models",
        )


def setup_stage(stage: str) -> None:
    # The smoke harness accepts only static IDs from its own allowlist.
    print(f"Native setup stage: {stage}", flush=True)


def setup(directory: Path, args: argparse.Namespace) -> int:
    setup_stage("checkout-state")
    with lock(directory / "runtime.lock"), lock(directory / "commission.lock"):
        file = directory / "settings.json"
        exists = safe_path(file)
        if exists:
            cfg = cfg_read(directory)
            if any(getattr(args, name) is not None for name in ("pg", "api", "web")):
                raise LaunchError(
                    "Existing native ports are fixed; use a separate checkout."
                )
            if args.pg_bin is not None and resolve_pg(args.pg_bin) != Path(cfg["bin"]):
                raise LaunchError("Existing PostgreSQL binary path is fixed.")
        else:
            pg, api, web = (
                default if value is None else value
                for value, default in (
                    (args.pg, 55432),
                    (args.api, 18000),
                    (args.web, 15173),
                )
            )
            validate_ports(pg, api, web)
            for name, number in (("PostgreSQL", pg), ("API", api), ("Web", web)):
                if not port_free(number):
                    raise LaunchError(f"{name} port {number} is already in use.")
            if safe_path(cluster(directory), directory=True):
                raise LaunchError(
                    "Existing data without settings; restore settings first."
                )
            setup_stage("postgres-binary-check")
            pg_bin = (
                provision_postgres(directory, args.pg_archive)
                if args.auto_postgres
                else resolve_pg(args.pg_bin)
            )
            cfg = {
                "version": 1,
                "checkout": str(ROOT),
                "bin": str(pg_bin),
                "pg": pg,
                "api": api,
                "web": web,
                "db_password": secrets.token_urlsafe(36),
                "jwt": secrets.token_urlsafe(48),
                "face_key": base64.b64encode(secrets.token_bytes(32)).decode(),
                "bootstrap": secrets.token_urlsafe(24),
            }
            json_write(file, cfg)
        setup_stage("postgres-binary-check")
        resolve_pg(cfg["bin"])
        setup_stage("python-venv")
        exe = python_exe(directory)
        if not exe.is_file():
            checked(
                [sys.executable, "-m", "venv", str(directory / "venv")], timeout=180
            )
        setup_stage("python-dependencies")
        checked(
            [
                str(exe),
                "-I",
                "-m",
                "pip",
                "install",
                "-e",
                "./apps/api",
                "-e",
                "./apps/edge-agent[camera]",
                "-e",
                "./libs/recognition-core[opencv]",
            ],
            timeout=900,
            show=True,
            label="Python dependencies",
        )
        setup_stage("web-dependencies")
        checked(
            ["cmd.exe", "/d", "/s", "/c", "npm --prefix apps/web ci"],
            timeout=900,
            show=True,
            label="Web dependencies",
        )
        setup_stage("web-camera-model")
        checked(
            [
                "node.exe",
                "apps/web/scripts/ensure-face-landmarker.mjs",
                "--allow-missing",
            ],
            timeout=240,
            show=True,
            label="Web camera model",
        )
        setup_stage("evaluation-models")
        model_setup(not args.skip_model_download)
        setup_stage("postgres-init")
        if not safe_path(cluster(directory) / "PG_VERSION"):
            # initdb refuses a non-empty or partially initialized directory.
            with initdb_password_file(directory, cfg["db_password"]) as pwfile:
                checked(
                    [
                        pg_cmd(cfg, "initdb"),
                        "-D",
                        str(cluster(directory)),
                        "-U",
                        NAME,
                        "--auth=scram-sha-256",
                        "--encoding=UTF8",
                        "--no-locale",
                        f"--pwfile={pwfile}",
                    ],
                    timeout=120,
                    label="Initialize the dedicated native PostgreSQL cluster",
                )
        setup_stage("postgres-preflight")
        if pg_running(directory, cfg):
            # Both locks are held. An interrupted setup may be resumed only
            # against this same authenticated private cluster.
            pg_identity(directory, cfg, "postgres")
        try:
            setup_stage("postgres-start")
            pg_up(directory, cfg)
            setup_stage("postgres-auth")
            pg_identity(directory, cfg, "postgres")
            present = psql(
                cfg, "postgres", f"SELECT 1 FROM pg_database WHERE datname = '{NAME}'"
            )
            if present != "1":
                psql(cfg, "postgres", f'CREATE DATABASE "{NAME}"')
            pg_identity(directory, cfg)
            env = api_env(cfg, bootstrap=True)
            commands = (
                (
                    "migrations",
                    "Database migrations",
                    ["-m", "alembic", "-c", "apps/api/alembic.ini", "upgrade", "head"],
                ),
                ("role-seeds", "Role seeds", ["-m", "presensi_api.db.seed_roles"]),
                (
                    "admin-bootstrap",
                    "Initial admin",
                    ["-m", "presensi_api.auth.bootstrap_admin"],
                ),
            )
            for stage, label, tail in commands:
                setup_stage(stage)
                checked([str(exe), "-I", *tail], env=env, timeout=120, label=label)
            setup_stage("postgres-stop")
        finally:
            pg_down(directory, cfg)
        setup_stage("setup-marker")
        json_write(directory / "setup-ready.json", {"version": 1})
        print("Native setup complete. Existing accounts were not reset.")
        print(f"First admin: admin@local.test; password field (bootstrap): {file}")
        print("Run: py -3 scripts/windows-native-edge.py start")
        return 0


def health(url: str) -> bool:
    try:
        opener = build_opener(ProxyHandler({}), NoRedirect)
        with opener.open(url, timeout=2) as response:
            if response.status != 200:
                return False
            value = json.loads(response.read(8192))
    except (OSError, URLError, ValueError):
        return False
    return isinstance(value, dict) and value.get("status") == "ok"


def camera_paths(directory: Path) -> tuple[Path, Path]:
    return directory / "edge-agent.yaml", directory / "device.token"


def camera_identity(directory: Path, cfg: dict[str, Any]) -> str | None:
    config, token = camera_paths(directory)
    if not safe_path(config):
        return None
    if not safe_path(token):
        raise LaunchError("Native camera token is missing; repeat camera setup.")
    core, _ = endpoints(cfg)
    payload = checked(
        [
            str(python_exe(directory)),
            "-I",
            "-c",
            "import pathlib, sys, yaml\n"
            "path, token, origin = sys.argv[1:]\n"
            "c = yaml.safe_load(pathlib.Path(path).read_text(encoding='utf-8'))\n"
            "a = c['api']\n"
            "assert c['mode'] == 'AI_EDGE' and a['base_url'] == origin\n"
            "token_file = pathlib.Path(a['token_file']).resolve()\n"
            "assert token_file == pathlib.Path(token).resolve()\n"
            "assert not a.get('token')\n"
            "print(c['device_id'])",
            str(config),
            str(token),
            core,
        ],
        timeout=8,
        label="Local AI Edge configuration",
    ).stdout.strip()
    try:
        return str(UUID(payload))
    except ValueError:
        raise LaunchError(
            "No valid device ID in native camera configuration."
        ) from None


def camera_args(directory: Path, command: str) -> list[str]:
    cfg, _ = camera_paths(directory)
    return [
        str(python_exe(directory).with_name("presensi-edge-agent.exe")),
        "--config",
        str(cfg),
        command,
    ]


def camera_setup(
    directory: Path,
    cfg: dict[str, Any],
    bundle: Path,
    replace_old: str | None = None,
) -> int:
    with lock(directory / "commission.lock"):
        if not safe_path(directory / "setup-ready.json"):
            raise LaunchError("Complete native setup first.")
        core, _ = endpoints(cfg)
        if not health(core + "/health"):
            raise LaunchError("Start this checkout's native Core before camera setup.")
        active = instance_read(directory)
        if active is None or active.get("phase") != "ready" or active.get("camera"):
            raise LaunchError(
                "Camera first pairing requires a ready native runtime without a camera."
            )
        existing = camera_identity(directory, cfg)
        if replace_old is not None:
            if existing is None or existing != replace_old:
                raise LaunchError(
                    "Typed old device UUID does not match native pairing."
                )
            if not active.get("camera_bypassed"):
                raise LaunchError("Restart with --without-camera before replacement.")
        elif existing is not None:
            raise LaunchError(
                "Camera already paired. Use explicit replacement for revoked devices."
            )
        raw = json_read(bundle)
        if (
            not isinstance(raw, dict)
            or raw.get("core_api_url") != core
            or raw.get("deployment_profile") != "AI_EDGE"
        ):
            raise LaunchError(f"Use an AI_EDGE bundle for {core}.")
        config, token = camera_paths(directory)
        replacement_args = (
            [
                "--replace-token",
                "--replace-revoked-device",
                replace_old,
                "--expected-old-core-origin",
                core,
                "--review-replacement-queue",
                "--local-replacement-kind",
                "native",
            ]
            if replace_old is not None
            else []
        )
        checked(
            [
                str(python_exe(directory)),
                "-I",
                str(ROOT / "scripts" / "apply_device_setup.py"),
                "--bundle",
                str(bundle),
                "--config",
                str(config),
                "--token-file",
                str(token),
                "--state-dir",
                str(directory / "camera-state"),
                "--local-preview-web-port",
                str(cfg["web"]),
                *replacement_args,
            ],
            timeout=300 if replace_old is not None else 45,
            show=True,
            label="Pair local AI Edge device",
        )
        print(
            "Paired. Run stop and start --require-camera to check camera and heartbeat."
        )
        return 0


def instance_read(directory: Path) -> dict[str, Any] | None:
    file = directory / "running.json"
    if not safe_path(file):
        return None
    try:
        data = json_read(file)
    except LaunchError:
        if not file.exists():  # concurrent clean stop
            return None
        raise
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("nonce"), str)
        or not re.fullmatch(r"[a-f0-9]{32}", data["nonce"])
        or not isinstance(data.get("owner"), str)
        or not OWNER.fullmatch(data["owner"])
    ):
        raise LaunchError("Invalid native runtime state; nothing was stopped.")
    return data


def stop_file(directory: Path, data: dict[str, Any]) -> Path:
    return directory / f"stop-{data['nonce']}.json"


def stop_check(directory: Path, data: dict[str, Any]) -> None:
    request = stop_file(directory, data)
    if safe_path(request):
        if json_read(request) == {"nonce": data["nonce"], "owner": data["owner"]}:
            raise StopRequested
        raise LaunchError("Invalid stop request.")


def stop(directory: Path, owner: str) -> int:
    current = instance_read(directory)
    if current is None:
        print("Native runner is already stopped.")
        return 0
    if current["owner"] != owner:
        raise LaunchError("This owner does not match the running instance.")
    json_write(
        stop_file(directory, current), {"nonce": current["nonce"], "owner": owner}
    )
    deadline = time.monotonic() + 95
    while time.monotonic() < deadline:
        observed = instance_read(directory)
        if observed is None or observed["nonce"] != current["nonce"]:
            stop_file(directory, current).unlink(missing_ok=True)
            print("Native runner stopped.")
            return 0
        if observed.get("phase") == "cleanup-failed":
            raise LaunchError(
                "Native shutdown needs attention; check the runtime console."
            )
        time.sleep(0.5)
    raise LaunchError("Native runner did not acknowledge stop within 95 seconds.")


def camera_fresh(cfg: dict[str, Any], device: str, since: float) -> bool:
    identity = str(UUID(device))
    return (
        psql(
            cfg,
            NAME,
            "SELECT 1 FROM devices "
            f"WHERE id = '{identity}' AND is_active AND camera_enabled "
            "AND camera_status = 'online' "
            f"AND EXTRACT(EPOCH FROM last_seen_at) >= {since:.6f} "
            "AND last_seen_at >= clock_timestamp() - interval '65 seconds'",
        )
        == "1"
    )


def camera_opened(path: Path) -> bool:
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - 256 * 1024))
        data = handle.read(256 * 1024)
    for line in data.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(event, dict) and event.get("event") == "camera_opened":
            return True
    return False


def spawn(
    directory: Path,
    name: str,
    command: list[str],
    env: dict[str, str],
) -> subprocess.Popen[bytes]:
    path = directory / f"{name}.log"
    safe_path(path)
    with path.open("wb") as log:
        return subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )


def children_alive(children: dict[str, subprocess.Popen[bytes]]) -> None:
    for name, child in children.items():
        if (code := child.poll()) is not None:
            raise LaunchError(f"{name} exited (code {code}). Check {name}.log.")


def wait_for(
    directory: Path,
    data: dict[str, Any],
    children: dict[str, subprocess.Popen[bytes]],
    label: str,
    probe: Callable[[], bool],
    *,
    timeout: int = HEALTH_TIMEOUT,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        stop_check(directory, data)
        children_alive(children)
        if probe():
            return
        time.sleep(0.5)
    raise LaunchError(f"{label} did not become ready; see logs in {directory}.")


def shutdown(children: dict[str, subprocess.Popen[bytes]]) -> None:
    for child in reversed(children.values()):
        if child.poll() is not None:
            continue
        with contextlib.suppress(OSError):
            child.send_signal(getattr(signal, "CTRL_BREAK_EVENT", 1))
        try:
            child.wait(6)
        except subprocess.TimeoutExpired:
            # Popen retains the specific child handle; do not terminate by a saved PID.
            child.terminate()
            child.wait(5)


def db_ready(directory: Path, cfg: dict[str, Any]) -> bool:
    try:
        pg_identity(directory, cfg)
        return psql(cfg, NAME, "SELECT 1 FROM alembic_version LIMIT 1") == "1"
    except (OSError, LaunchError, subprocess.SubprocessError):
        return False


def start(
    directory: Path, cfg: dict[str, Any], owner: str, required: bool, bypass: bool
) -> int:
    with lock(directory / "runtime.lock"):
        if not safe_path(directory / "setup-ready.json"):
            raise LaunchError(
                "Run native setup first; start never installs or migrates."
            )
        if instance_read(directory) is not None:
            # Lock is now ours; previous runner was terminated without cleanup.
            # Do not remove stale child processes or switch to a different instance.
            print("Previous runner did not exit cleanly; checking ports and database.")
        core, web = endpoints(cfg)
        for label, key in (("API", "api"), ("Web", "web")):
            if not port_free(cfg[key]):
                raise LaunchError(f"{label} port {cfg[key]} is already in use.")
        with lock(directory / "commission.lock"):
            device = None if bypass else camera_identity(directory, cfg)
            if required and not device:
                raise LaunchError(
                    "Camera required but not paired. Run camera-setup first."
                )
            data: dict[str, Any] = {
                "nonce": secrets.token_hex(16),
                "owner": owner,
                "phase": "starting",
                "camera": bool(device),
                "camera_bypassed": bypass,
                "started": time.time(),
            }
            json_write(directory / "running.json", data)
        children: dict[str, subprocess.Popen[bytes]] = {}
        pg_owned = False
        try:
            stop_check(directory, data)
            if pg_running(directory, cfg):
                pg_identity(directory, cfg)
            pg_owned = True
            pg_up(directory, cfg)
            pg_identity(directory, cfg)
            if not db_ready(directory, cfg):
                raise LaunchError(
                    "Native database schema not ready; run setup after stop."
                )
            py = python_exe(directory)
            base = [
                str(py),
                "-I",
                "-m",
                "uvicorn",
                "presensi_api.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(cfg["api"]),
            ]
            children["api"] = spawn(directory, "api", base, api_env(cfg))
            wait_for(
                directory, data, children, "Core API", lambda: health(core + "/health")
            )
            env = clean_env()
            env["API_PROXY_TARGET"] = core
            vite = ROOT / "apps" / "web" / "node_modules" / "vite" / "bin" / "vite.js"
            children["web"] = spawn(
                directory,
                "web",
                [
                    "node.exe",
                    str(vite),
                    str(ROOT / "apps" / "web"),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(cfg["web"]),
                    "--strictPort",
                    "--config",
                    str(ROOT / "apps" / "web" / "vite.config.ts"),
                ],
                env,
            )
            wait_for(
                directory,
                data,
                children,
                "Web/API proxy",
                lambda: health(web + "/api/v1/health"),
            )
            if device is not None:
                agent = camera_args(directory, "run")
                since = float(
                    psql(cfg, NAME, "SELECT EXTRACT(EPOCH FROM clock_timestamp())")
                )
                data["camera_since"] = since
                data["device_id"] = device
                children["camera"] = spawn(directory, "camera", agent, clean_env())
                camera_id = device
                wait_for(
                    directory,
                    data,
                    children,
                    "Camera and authenticated heartbeat",
                    lambda: (
                        camera_opened(directory / "camera.log")
                        and camera_fresh(cfg, camera_id, since)
                    ),
                    timeout=75,
                )
            else:
                print(
                    "Camera explicitly bypassed. Web/API only."
                    if bypass
                    else "Camera not paired. Web/API only; use camera-setup to pair."
                )
            data["phase"] = "ready"
            json_write(directory / "running.json", data)
            print(f"Ready: {web} | data and logs {directory}", flush=True)
            interval = 0
            while True:
                stop_check(directory, data)
                children_alive(children)
                if interval % 8 == 0:
                    if not db_ready(directory, cfg) or not health(
                        web + "/api/v1/health"
                    ):
                        raise LaunchError("PostgreSQL or web/API stopped responding.")
                    if device and not camera_fresh(cfg, device, data["camera_since"]):
                        raise LaunchError(
                            "Authenticated camera heartbeat is stale or offline."
                        )
                interval += 1
                time.sleep(0.5)
        except (KeyboardInterrupt, StopRequested):
            return 0
        finally:
            with contextlib.suppress(OSError):
                data["phase"] = "stopping"
                json_write(directory / "running.json", data)
            try:
                try:
                    shutdown(children)
                finally:
                    if pg_owned:
                        pg_down(directory, cfg)
            except (OSError, LaunchError, subprocess.SubprocessError):
                data["phase"] = "cleanup-failed"
                json_write(directory / "running.json", data)
                raise
            (directory / "running.json").unlink(missing_ok=True)
            stop_file(directory, data).unlink(missing_ok=True)


def status(directory: Path, cfg: dict[str, Any], owner: str | None) -> int:
    current = instance_read(directory)
    if current is None:
        print("Native stack stopped.")
        return 2
    if owner and current["owner"] != owner:
        print("Native stack belongs to another owner.")
        return 2
    if current.get("phase") != "ready":
        print(f"Native stack phase: {current.get('phase')}.")
        return 2
    core, web = endpoints(cfg)
    pg = db_ready(directory, cfg)
    api = health(core + "/health")
    proxy = health(web + "/api/v1/health")
    device = current.get("device_id")
    camera: bool | None = None
    if current.get("camera") and pg and isinstance(device, str):
        camera = camera_fresh(cfg, device, current["camera_since"])
    print(
        f"DB={'OK' if pg else 'FAIL'} Core={'OK' if api else 'FAIL'} "
        f"Web={'OK' if proxy else 'FAIL'}"
    )
    print(
        "Camera=OK (fresh authenticated heartbeat)"
        if camera
        else "Camera=FAIL"
        if current.get("camera")
        else "Camera=Bypassed"
        if current.get("camera_bypassed")
        else "Camera=Not paired"
    )
    observed = instance_read(directory)
    consistent = (
        observed is not None
        and observed["nonce"] == current["nonce"]
        and observed.get("phase") == "ready"
    )
    return (
        0
        if consistent
        and pg
        and api
        and proxy
        and (not current.get("camera") or camera is True)
        else 2
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Windows native AI Edge development stack."
    )
    actions = parser.add_subparsers(dest="action", required=True)
    install = actions.add_parser(
        "setup", help="Install/init only this clone's native stack."
    )
    pg_mode = install.add_mutually_exclusive_group()
    pg_mode.add_argument("--pg-bin", help="Absolute path to native PostgreSQL 16 bin.")
    pg_mode.add_argument(
        "--auto-postgres",
        action="store_true",
        help="Install a checksum-verified private PostgreSQL 16 binary set.",
    )
    install.add_argument(
        "--pg-archive",
        type=Path,
        help="Use a local copy of the pinned vendor ZIP instead of downloading.",
    )
    install.add_argument("--pg-port", dest="pg", type=int)
    install.add_argument("--api-port", dest="api", type=int)
    install.add_argument("--web-port", dest="web", type=int)
    install.add_argument("--skip-model-download", action="store_true")
    run = actions.add_parser("start", help="Start and monitor an existing stack.")
    camera_mode = run.add_mutually_exclusive_group()
    camera_mode.add_argument("--require-camera", action="store_true")
    camera_mode.add_argument("--without-camera", action="store_true")
    halt = actions.add_parser("stop", help="Ask this launcher's owned runtime to stop.")
    inspect = actions.add_parser(
        "status", help="Check database, web/API and camera heartbeat."
    )
    for action in (run, halt, inspect):
        action.add_argument("--owner", default=None)
    commission = actions.add_parser("camera-setup", help="Pair a local AI Edge device.")
    commission.add_argument("--bundle", type=Path, required=True)
    commission.add_argument("--replace-revoked-device", metavar="TYPED_OLD_UUID")
    actions.add_parser("camera-configure", help="Tune the paired camera while stopped.")
    args = parser.parse_args()
    if (
        args.action == "setup"
        and args.pg_archive is not None
        and not args.auto_postgres
    ):
        parser.error("--pg-archive requires --auto-postgres")
    if sys.platform != "win32":
        parser.error("Native launcher is for Windows only.")
    if getattr(args, "owner", None) and not OWNER.fullmatch(args.owner):
        parser.error(
            "Invalid --owner (1–100 letters, digits, dot, underscore or hyphen)."
        )
    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is not None and args.action == "start":
        signal.signal(sigbreak, signal.default_int_handler)
    try:
        if args.action == "setup":
            setup_stage("state-directory")
        directory = home()
        private_home(directory, create=args.action == "setup")
        if args.action == "setup":
            return setup(directory, args)
        cfg = cfg_read(directory)
        if args.action == "start":
            return start(
                directory,
                cfg,
                args.owner or "manual",
                args.require_camera,
                args.without_camera,
            )
        if args.action == "stop":
            return stop(directory, args.owner or "manual")
        if args.action == "status":
            return status(directory, cfg, args.owner)
        if args.action == "camera-setup":
            return camera_setup(
                directory,
                cfg,
                args.bundle.resolve(strict=True),
                args.replace_revoked_device,
            )
        with lock(directory / "runtime.lock"), lock(directory / "commission.lock"):
            if not camera_identity(directory, cfg):
                raise LaunchError("Pair the local camera first.")
            checked(camera_args(directory, "configure-camera"), timeout=300, show=True)
        return 0
    except LaunchError as exc:
        print(f"Native AI Edge: {exc}", file=sys.stderr)
        return 2
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        # Don't print arbitrary exceptions/connection details containing credentials.
        print(
            f"Native AI Edge failed ({type(exc).__name__}). Check local logs.",
            file=sys.stderr,
        )
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
