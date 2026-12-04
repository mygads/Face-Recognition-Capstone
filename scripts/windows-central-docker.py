"""Manage one loopback-only central Docker demo per Windows checkout.

No production deployment, no native camera agent, no implicit profile switch.
Setup creates a separate local environment and database volume. Docker
Desktop must be configured to start at sign-in for restart policies to work.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import importlib.util
import json
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("central", "web-central")
ACTIONS = (
    "setup",
    "start",
    "stop",
    "status",
    "restart",
    "autostart-on",
    "autostart-off",
)


def project_name(root: Path = ROOT) -> str:
    key = hashlib.sha256(str(root.resolve()).casefold().encode()).hexdigest()[:16]
    return "presensi-central-local-" + key


def compose_args(profile: str, envfile: Path, project: str) -> list[str]:
    if profile not in PROFILES:
        raise ValueError("Invalid central profile.")
    return [
        "docker",
        "compose",
        "--project-name",
        project,
        "--project-directory",
        str(ROOT),
        "--env-file",
        str(envfile),
        "-f",
        str(ROOT / "docker-compose.yml"),
        "-f",
        str(ROOT / "infra/deployment/compose.windows-central-local.yml"),
        "--profile",
        profile,
        "--profile",
        "web-container",
    ]


def clean_env(policy: str) -> dict[str, str]:
    if any(
        os.environ.get(key)
        for key in (
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "COMPOSE_FILE",
            "COMPOSE_PROFILES",
            "COMPOSE_ENV_FILES",
        )
    ):
        raise ValueError("Remove custom Docker host and Compose overrides first.")
    if policy not in ("no", "unless-stopped"):
        raise ValueError("Invalid restart policy.")
    blocked = ("PRESENSI_", "POSTGRES_", "DATABASE_", "JWT_", "COMPOSE_", "AI_SERVICE_")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(blocked)
        and key.upper() not in {"API_PORT", "WEB_PORT", "API_PROXY_TARGET"}
    }
    env["PRESENSI_LOCAL_RESTART_POLICY"] = policy
    env["PRESENSI_WEB_CAPTURE_APPROVED"] = "false"
    return env


def initial_values(profile: str, base_port: int) -> dict[str, str]:
    if profile not in PROFILES or not 1024 <= base_port <= 65532:
        raise ValueError("Invalid profile or local base port.")
    return {
        "POSTGRES_DB": "presensi_local",
        "POSTGRES_USER": "presensi_local",
        "POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "POSTGRES_PORT": str(base_port + 3),
        "API_PORT": str(base_port),
        "AI_SERVICE_PORT": str(base_port + 1),
        "AI_SERVICE_BIND_ADDRESS": "127.0.0.1",
        "WEB_PORT": str(base_port + 2),
        "PRESENSI_LOCAL_AI_PROFILE": profile,
        "JWT_SECRET": secrets.token_hex(32),
        "PRESENSI_BOOTSTRAP_PASSWORD": secrets.token_urlsafe(24),
        "PRESENSI_AI_CONFIG_SYNC_TOKEN": secrets.token_urlsafe(48),
        "PRESENSI_WEB_CAPTURE_SHARED_SECRET": secrets.token_urlsafe(48),
        "PRESENSI_FACE_TEMPLATE_KEYS": json.dumps(
            {"local-v1": base64.b64encode(secrets.token_bytes(32)).decode()},
            separators=(",", ":"),
        ),
        "PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID": "local-v1",
        "PRESENSI_WEB_CAPTURE_APPROVED": "false",
        "PRESENSI_AI_LIVENESS_ENABLED": "false",
        "PRESENSI_AI_LIVENESS_REQUIRED": "false",
    }


def save_state(path: Path, data: dict[str, object]) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def installation_home() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "PresensiCentralLocal" / project_name()


@contextlib.contextmanager
def operation_lock(home: Path) -> Iterator[None]:
    if sys.platform != "win32":
        raise ValueError("This launcher targets Windows.")
    import msvcrt

    home.mkdir(parents=True, exist_ok=True)
    with (home / "operation.lock").open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError("Another central operation is running.") from None
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def manage(action: str, profile: str, base_port: int) -> None:
    if os.name != "nt":
        raise ValueError("This launcher targets Windows.")
    project = project_name()
    home = installation_home()
    envfile, statefile = home / "runtime.env", home / "state.json"
    env = clean_env("no")

    def docker(*args: str) -> str:
        return subprocess.check_output(
            ["docker", *args], cwd=ROOT, env=env, text=True
        ).strip()

    if docker("context", "show") not in {"default", "desktop-linux"}:
        raise ValueError("Select the local Docker Desktop context.")
    endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.lower().startswith(("npipe:////./pipe/", "npipe://./pipe/")):
        raise ValueError("Only a local Windows named-pipe Docker engine is allowed.")
    if docker("info", "--format", "{{.OSType}}") != "linux":
        raise ValueError("Docker Desktop Linux containers are required.")
    if statefile.exists():
        state = json.loads(statefile.read_text(encoding="utf-8"))
        if (
            not isinstance(state, dict)
            or state.get("restart") not in ("no", "unless-stopped")
            or not isinstance(state.get("base_port"), int)
        ):
            raise ValueError("Local state is invalid; review recovery instructions.")
        if state.get("profile") != profile or state.get("project") != project:
            raise ValueError("This installation already has a different profile.")
        if not envfile.is_file():
            raise ValueError("Existing local environment is missing; restore it first.")
    elif action == "setup":
        if docker(
            "ps", "-aq", "--filter", "label=com.docker.compose.project=" + project
        ):
            raise ValueError("Existing containers without an installation state.")
        if envfile.exists():
            raise ValueError(
                "Existing environment without state; review before recovery."
            )
        values = initial_values(profile, base_port)
        spec = importlib.util.spec_from_file_location(
            "local_setup", ROOT / "scripts/start-local.py"
        )
        assert spec is not None and spec.loader is not None
        local_setup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(local_setup)
        if local_setup.local_models_are_verified():
            values.update(local_setup.CENTRAL_MODEL_SETTINGS)
        else:
            print(
                "Model files are not verified; AI remains unavailable. "
                "See docs/models.md."
            )
        home.mkdir(parents=True, exist_ok=True)
        with envfile.open("x", encoding="utf-8") as handle:
            for key, value in values.items():
                handle.write(f"{key}={value}\n")
        state = {
            "profile": profile,
            "project": project,
            "ready": False,
            "base_port": base_port,
            "restart": "no",
        }
        save_state(statefile, state)
    else:
        raise ValueError("Run Setup for this central profile first.")
    # Profile is pinned in both state and private environment. Do not permit
    # accidental profile switching after a manual environment edit.
    profile_lines = [
        line.partition("=")[2].strip()
        for line in envfile.read_text(encoding="utf-8").splitlines()
        if line.startswith("PRESENSI_LOCAL_AI_PROFILE=")
    ]
    if profile_lines != [profile]:
        raise ValueError(
            "Local profile configuration does not match installation state."
        )
    env = clean_env(str(state["restart"]))
    command = compose_args(profile, envfile, project)

    def dc(*args: str) -> None:
        subprocess.run([*command, *args], cwd=ROOT, env=env, check=True)

    # No environment is displayed, and only this checkout's Compose project is
    # controlled. A different profile cannot reuse its database implicitly.
    dc("config", "--quiet")
    if action == "setup":
        if state.get("ready"):
            raise ValueError("Setup already complete; use Start or Restart.")
        dc("build", "api", "ai-service")
        dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "90", "db")
        dc("run", "--rm", "--no-deps", "api", "alembic", "upgrade", "head")
        dc(
            "run",
            "--rm",
            "--no-deps",
            "api",
            "python",
            "-m",
            "presensi_api.db.seed_roles",
        )
        dc(
            "run",
            "--rm",
            "--no-deps",
            "api",
            "python",
            "-m",
            "presensi_api.auth.bootstrap_admin",
        )
        dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "240")
        state["ready"] = True
        save_state(statefile, state)
        print("Local initial admin password is in the private runtime.env file.")
        print(
            "Biometric capture is not approved. See AI Setup and the calibration guide."
        )
    elif action in ("start", "restart"):
        if not state.get("ready"):
            raise ValueError("Setup is incomplete; rerun Setup.")
        if action == "restart":
            dc("stop")
        dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "240")
    elif action == "stop":
        dc("stop")
    elif action == "status":
        dc("ps", "-a")
    else:
        if not state.get("ready"):
            raise ValueError("Setup is incomplete.")
        policy = "unless-stopped" if action == "autostart-on" else "no"
        ids = docker(
            "ps", "-aq", "--filter", "label=com.docker.compose.project=" + project
        ).splitlines()
        if not ids:
            raise ValueError("No containers are available; run Start first.")
        docker("update", "--restart", policy, *ids)
        state["restart"] = policy
        save_state(statefile, state)
        print(
            "Restart policy updated. Enable Docker Desktop start at sign-in separately."
        )
    print(f"Profile {profile}; web http://127.0.0.1:{int(state['base_port']) + 2}")
    print(f"Local project: {project}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--base-port", type=int, default=19000)
    args = parser.parse_args()
    try:
        with operation_lock(installation_home()):
            manage(args.action, args.profile, args.base_port)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Do not print an exception containing environment values.
        if isinstance(exc, ValueError):
            print(str(exc))
        else:
            print(f"Central local operation failed: {type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
