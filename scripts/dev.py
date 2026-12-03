from __future__ import annotations

import argparse
import base64
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"


def ensure_env_file() -> None:
    if not ENV_FILE.exists():
        shutil.copyfile(ENV_EXAMPLE, ENV_FILE)
        print("Created .env from .env.example (local development values).")
    env_text = ENV_FILE.read_text(encoding="utf-8")
    lines = env_text.splitlines()
    secret_factories: dict[str, Callable[[], str]] = {
        "POSTGRES_PASSWORD": lambda: secrets.token_urlsafe(32),
        "JWT_SECRET": lambda: secrets.token_hex(32),
        "PRESENSI_AI_CONFIG_SYNC_TOKEN": lambda: secrets.token_urlsafe(48),
        "PRESENSI_WEB_CAPTURE_SHARED_SECRET": lambda: secrets.token_urlsafe(48),
        "PRESENSI_FACE_TEMPLATE_KEYS": lambda: (
            '{"local-v1":"' + base64.b64encode(secrets.token_bytes(32)).decode() + '"}'
        ),
    }
    generated = False
    for key, create_secret in secret_factories.items():
        for index, line in enumerate(lines):
            if line.startswith(f"{key}="):
                if not line.partition("=")[2].strip():
                    lines[index] = f"{key}={create_secret()}"
                    generated = True
                break
        else:
            lines.append(f"{key}={create_secret()}")
            generated = True
    if generated:
        ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("Generated local database/auth secrets in the ignored .env file.")


def run(command: list[str]) -> int:
    print("+ " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=False).returncode


def run_web_build() -> int:
    if os.name == "nt":
        return run(["cmd.exe", "/d", "/s", "/c", "npm --prefix apps/web run build"])
    return run(["npm", "--prefix", "apps/web", "run", "build"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Local development task runner")
    parser.add_argument("task", choices=("dev-up", "dev-down", "test"))
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument(
        "--central", action="store_true", help="start the central STB AI service"
    )
    profile.add_argument(
        "--web-central",
        action="store_true",
        help="start browser-only central AI service",
    )
    parser.add_argument(
        "--web-container",
        action="store_true",
        help="run the optional web HMR container",
    )
    parser.add_argument(
        "--compose-project",
        metavar="NAME",
        help="use an explicit Docker Compose project (does not change host ports)",
    )
    args = parser.parse_args()
    if args.compose_project is not None and not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]*", args.compose_project
    ):
        parser.error(
            "--compose-project must start with a lowercase letter or digit, "
            "and contain only lowercase letters, digits, hyphens, or underscores"
        )

    ensure_env_file()
    compose = ["docker", "compose"]
    if args.compose_project is not None:
        compose.extend(("--project-name", args.compose_project))

    if args.task == "dev-up":
        os.environ["PRESENSI_LOCAL_AI_PROFILE"] = (
            "web-central" if args.web_central else "central" if args.central else "edge"
        )
        active_profiles = list(compose)
        if args.web_central:
            active_profiles.extend(("--profile", "web-central"))
        if args.central:
            active_profiles.extend(("--profile", "central"))
        if args.web_container:
            active_profiles.extend(("--profile", "web-container"))
        if not args.central and not args.web_central:
            if run([*compose, "--profile", "central", "stop", "ai-service"]) != 0:
                return 1
        if run([*active_profiles, "up", "--build", "--detach"]) != 0:
            return 1

        setup_commands = [
            [
                *compose,
                "run",
                "--rm",
                "api",
                "alembic",
                "upgrade",
                "head",
            ],
            [
                *compose,
                "run",
                "--rm",
                "api",
                "python",
                "-m",
                "presensi_api.db.seed_roles",
            ],
            [
                *compose,
                "run",
                "--rm",
                "api",
                "python",
                "-m",
                "presensi_api.auth.bootstrap_admin",
            ],
        ]
        for setup_command in setup_commands:
            if run(setup_command) != 0:
                return 1
        # One-off migration/bootstrap containers succeeding do not prove the
        # long-lived API and optional profile services passed their probes.
        readiness = [
            *active_profiles,
            "up",
            "--no-build",
            "--no-recreate",
            "--wait",
            "--wait-timeout",
            "120",
        ]
        if run(readiness) != 0:
            print(
                "Compose readiness did not pass. Use "
                f"`{' '.join([*active_profiles, 'ps'])}` to inspect the same stack. "
                "Docker Compose must support up --wait and --wait-timeout.",
                file=sys.stderr,
            )
            return 1
        return 0

    if args.task == "dev-down":
        return run(
            [
                *compose,
                "--profile",
                "central",
                "--profile",
                "web-central",
                "--profile",
                "web-container",
                "down",
            ]
        )

    if run([*compose, "config", "--quiet"]) != 0:
        return 1
    if run_web_build() != 0:
        return 1

    api_test = [
        *compose,
        "run",
        "--build",
        "--rm",
        "--no-deps",
        "--workdir",
        "/workspace",
        "--volume",
        "./apps/api:/workspace/apps/api:ro",
        "--volume",
        "./apps/edge-agent:/workspace/apps/edge-agent:ro",
        "--volume",
        "./libs/recognition-core:/workspace/libs/recognition-core:ro",
        "--volume",
        "./apps/web/src/api/generated/schema.d.ts:/workspace/apps/web/src/api/generated/schema.d.ts:ro",
        "--volume",
        "./pyproject.toml:/workspace/pyproject.toml:ro",
        "--env",
        "PYTHONPATH=/workspace/apps/api/src:/workspace/apps/edge-agent/src:/workspace/libs/recognition-core/src",
        "api",
        "python",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "/workspace/apps/api/tests",
    ]
    if run(api_test) != 0:
        return 1

    ai_test = [
        *compose,
        "--profile",
        "central",
        "run",
        "--build",
        "--rm",
        "--no-deps",
        "ai-service",
        "python",
        "-m",
        "pytest",
        "-q",
        "/service/tests",
    ]
    return run(ai_test)


if __name__ == "__main__":
    sys.exit(main())
