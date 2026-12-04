from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "apps" / "web"
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"
LOCAL_AI_PROFILE_KEY = "PRESENSI_LOCAL_AI_PROFILE"
LOCAL_MODEL_SETUP_KEY = "PRESENSI_LOCAL_MODEL_SETUP"
MODEL_DOWNLOAD_SCRIPT = "scripts/download_face_models.py"
CENTRAL_MODEL_SETTINGS = {
    "PRESENSI_AI_YUNET_MODEL_PATH": "/models/face_detection_yunet_2023mar.onnx",
    "PRESENSI_AI_SFACE_MODEL_PATH": "/models/face_recognition_sface_2021dec.onnx",
    "PRESENSI_AI_MODEL_VERSION": "opencv-zoo-sface-2021dec",
}


def run(
    command: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None
) -> int:
    print("+ " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=cwd, env=env, check=False).returncode


def local_port(name: str, default: int, override: int | None = None) -> int:
    raw = os.environ.get(name) or read_local_env_setting(name)
    value = override if override is not None else int(raw) if raw else default
    if not 1024 <= value <= 65535:
        raise ValueError(f"{name} must be an unprivileged port (1024 to 65535).")
    return value


def local_edge_project_name() -> str:
    namespace = hashlib.sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()[:16]
    return f"presensi-edge-{namespace}"


def prepare_windows_edge(api_port: int) -> dict[str, str]:
    env = os.environ.copy()
    forbidden = (
        "DOCKER_HOST",
        "COMPOSE_FILE",
        "COMPOSE_PROFILES",
        "COMPOSE_ENV_FILES",
    )
    if any(env.get(key) or read_local_env_setting(key) for key in forbidden):
        raise ValueError(
            "Remove custom Docker host and Compose overrides for this run."
        )
    if env.get("PRESENSI_BOOTSTRAP_PASSWORD"):
        raise ValueError("Use the local .env, not a shell bootstrap password override.")
    env["API_PORT"] = str(api_port)
    env["API_PROXY_TARGET"] = f"http://127.0.0.1:{api_port}"
    env["PRESENSI_LOCAL_AI_PROFILE"] = "edge"
    return env


def require_local_windows_docker(env: dict[str, str]) -> None:
    def docker_value(*args: str) -> str:
        result = subprocess.run(
            ["docker", *args],
            cwd=ROOT,
            env=env,
            timeout=15,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()

    context = docker_value("context", "show")
    endpoint = docker_value(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", context
    )
    if not endpoint.lower().startswith("npipe:////./pipe/"):
        raise ValueError(
            "The active Docker context must use a local Windows named pipe."
        )
    if docker_value("info", "--format", "{{.OSType}}") != "linux":
        raise ValueError("Switch Docker Desktop to Linux containers.")


def ensure_windows_bootstrap_password() -> None:
    if not read_local_env_setting("PRESENSI_BOOTSTRAP_PASSWORD"):
        save_local_env_setting("PRESENSI_BOOTSTRAP_PASSWORD", secrets.token_urlsafe(24))
    print(
        "Initial admin password (empty DB only) is in .env: "
        "PRESENSI_BOOTSTRAP_PASSWORD."
    )


def open_windows_edge_setup(api_port: int, web_port: int) -> None:
    script = ROOT / "scripts" / "install-camera-device.ps1"
    # Prevent inherited device credentials/modes from replacing this checkout's
    # loopback-only bundle settings. Never print environment or device tokens.
    agent_env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("PRESENSI_EDGE_")
    }
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NoExit",
            "-File",
            str(script),
            "-LocalDevelopment",
            "-LocalApiPort",
            str(api_port),
            "-LocalWebPort",
            str(web_port),
        ],
        cwd=ROOT,
        env=agent_env,
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010),
    )


def npm_command(*arguments: str) -> list[str]:
    command = "npm " + " ".join(arguments)
    if os.name == "nt":
        return ["cmd.exe", "/d", "/s", "/c", command]
    return ["npm", *arguments]


def version_tuple(value: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"v?([0-9]+)(?:\.([0-9]+)\.([0-9]+))?", value.strip())
    if not match:
        raise ValueError("Expected a stable version number.")
    major, minor, patch = match.groups()
    return int(major), int(minor or 0), int(patch or 0)


def engine_accepts(version: tuple[int, int, int], requirement: str) -> bool:
    matches = []
    for alternative in requirement.split("||"):
        match = re.fullmatch(r"\s*(\^|>=)([0-9]+(?:\.[0-9]+\.[0-9]+)?)\s*", alternative)
        if not match:
            raise ValueError("Unsupported engine range; check apps/web/package.json.")
        operator, minimum_text = match.groups()
        minimum = version_tuple(minimum_text)
        matches.append(
            version >= minimum
            and (operator != "^" or (minimum[0] > 0 and version[0] == minimum[0]))
        )
        if operator == "^" and minimum[0] == 0:
            raise ValueError("Unsupported engine range; check apps/web/package.json.")
    return any(matches)


def validate_web_tools() -> None:
    manifest = WEB_ROOT / "package.json"
    try:
        engines = json.loads(manifest.read_text(encoding="utf-8"))["engines"]
        if not isinstance(engines, dict):
            raise TypeError("Invalid engines object.")
        requirements = [engines[tool] for tool in ("node", "npm")]
        if not all(isinstance(requirement, str) for requirement in requirements):
            raise ValueError("Invalid engine value.")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ValueError(
            "Cannot read Node/npm requirements in apps/web/package.json."
        ) from error
    for command, tool, requirement in zip(
        (["node", "--version"], npm_command("--version")),
        ("node", "npm"),
        requirements,
        strict=True,
    ):
        try:
            probe = subprocess.run(
                command,
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            installed = version_tuple(probe.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(
                f"Cannot verify installed {tool}; required {requirement}."
            ) from error
        if not engine_accepts(installed, requirement):
            raise ValueError(
                f"{tool} {probe.stdout.strip()} does not meet {requirement} "
                "(apps/web/package.json)."
            )


def ensure_web_dependencies() -> bool:
    node_modules = WEB_ROOT / "node_modules"
    installed_lock = node_modules / ".package-lock.json"
    lock_file = WEB_ROOT / "package-lock.json"
    dependencies_are_current = (
        node_modules.is_dir()
        and installed_lock.is_file()
        and installed_lock.stat().st_mtime >= lock_file.stat().st_mtime
    )
    if dependencies_are_current:
        print("Web dependencies are already installed.")
        return True
    return run(npm_command("--prefix", "apps/web", "ci")) == 0


def read_local_ai_profile() -> str | None:
    profile = (read_local_env_setting(LOCAL_AI_PROFILE_KEY) or "").lower()
    return profile if profile in {"edge", "central", "web-central"} else None


def save_local_ai_profile(profile: str) -> None:
    save_local_env_setting(LOCAL_AI_PROFILE_KEY, profile)


def read_local_env_setting(name: str) -> str | None:
    if not ENV_FILE.exists():
        return None
    if not ENV_FILE.is_file():
        raise ValueError(".env must refer to a regular local file.")
    for line in reversed(ENV_FILE.read_text(encoding="utf-8").splitlines()):
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            return value.strip()
    return None


def save_local_env_setting(name: str, value: str) -> None:
    # Resolve linked local configuration before replacement so the link survives.
    target = ENV_FILE.resolve()
    try:
        target_stat = target.stat()
    except FileNotFoundError:
        target_stat = None
    if target_stat is not None and not stat.S_ISREG(target_stat.st_mode):
        raise ValueError(".env must refer to a regular local file.")
    original = (target if target_stat is not None else ENV_EXAMPLE).read_bytes()
    existing = original.decode("utf-8")
    lines = existing.splitlines(keepends=True)
    replacement = f"{name}={value}"
    # For duplicate plain assignments the last entry is effective. Keeping
    # preceding lines intact preserves operator comments and file formatting.
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        content = line.rstrip("\r\n")
        key, separator, _value = content.partition("=")
        if separator and key.strip() == name:
            lines[index] = replacement + line[len(content) :]
            break
    else:
        newline = "\r\n" if "\r\n" in existing else "\n"
        if lines and not lines[-1].endswith(("\r", "\n")):
            lines.append(newline)
        lines.append(replacement + newline)
    updated = "".join(lines).encode("utf-8")
    if target_stat is not None and updated == original:
        return

    # Stage on the same filesystem. If a write/flush fails, the existing file
    # remains intact; on first launch no partial .env is published.
    fd, staged_name = tempfile.mkstemp(prefix=".env.presensi-", dir=target.parent)
    staged = Path(staged_name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(updated)
            output.flush()
            if sys.platform != "win32":
                if target_stat is not None:
                    os.fchmod(output.fileno(), stat.S_IMODE(target_stat.st_mode))
            os.fsync(output.fileno())
        staged.replace(target)
    finally:
        with contextlib.suppress(OSError):
            staged.unlink()
    if target_stat is None:
        print("Created .env from .env.example.")


def local_models_are_verified() -> bool:
    return run([sys.executable, MODEL_DOWNLOAD_SCRIPT, "--check"]) == 0


def download_local_models() -> bool:
    return run([sys.executable, MODEL_DOWNLOAD_SCRIPT]) == 0


def configure_central_model_paths() -> None:
    for name, default_value in CENTRAL_MODEL_SETTINGS.items():
        if not read_local_env_setting(name):
            save_local_env_setting(name, default_value)


def setup_local_models(profile: str, requested: str | None) -> bool:
    if local_models_are_verified():
        if profile in {"central", "web-central"}:
            configure_central_model_paths()
        print("Checksum-pinned YuNet/SFace models are ready in models/weights.")
        return True

    previous_choice = read_local_env_setting(LOCAL_MODEL_SETUP_KEY)
    if requested == "skip":
        save_local_env_setting(LOCAL_MODEL_SETUP_KEY, "skipped")
        print(
            "Model download skipped. Later run `py -3 scripts/start-local.py "
            "--download-models` (or python3 on Ubuntu)."
        )
        return False
    if requested is None and previous_choice == "skipped":
        print(
            "Model download skipped. Later run `py -3 scripts/start-local.py "
            "--download-models` (or python3 on Ubuntu)."
        )
        return False

    # Provision recognition models automatically on first local setup. A user
    # who explicitly skipped on an earlier run can still opt in with
    # --download-models, or keep skipping with --skip-model-download.
    should_download = requested != "skip"

    if not should_download:
        save_local_env_setting(LOCAL_MODEL_SETUP_KEY, "skipped")
        print(
            "Model belum diunduh. Web/API tetap dapat dijalankan; enrollment dan "
            "recognition perlu model lokal."
        )
        return False

    print(
        "Mengunduh YuNet + SFace untuk evaluasi lokal. SFace belum disetujui "
        "untuk deployment operasional sekolah."
    )
    if not download_local_models():
        print("Download model gagal; web/API tetap akan dijalankan tanpa inference.")
        return False

    save_local_env_setting(LOCAL_MODEL_SETUP_KEY, "downloaded")
    if profile in {"central", "web-central"}:
        configure_central_model_paths()
    return True


def choose_local_ai_profile(requested: str | None) -> str:
    profile: str | None = requested
    if profile is None:
        profile = read_local_ai_profile()
        if profile is None and sys.stdin.isatty():
            print("Pilih service inference yang dijalankan di komputer ini:")
            print("  1. AI_EDGE  — Core API + web; inference berjalan di PC kamera")
            print("  2. AI_CENTRAL — Core API + web + AI service untuk gateway STB")
            print("  3. AI_WEB_CENTRAL - kamera browser, inference di server")
            choice = input("Pilih 1, 2 atau 3 [1]: ").strip()
            if choice not in {"", "1", "2", "3"}:
                raise ValueError("Pilihan harus 1, 2, atau 3.")
            profile = {"2": "central", "3": "web-central"}.get(choice, "edge")
        elif profile is None:
            profile = "edge"
            print("No terminal selection available; using AI_EDGE profile.")
    save_local_ai_profile(profile)
    return profile


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Start the local Presensi development stack and Vue web app."
    )
    profile_group = parser.add_mutually_exclusive_group()
    profile_group.add_argument(
        "--central",
        dest="profile",
        action="store_const",
        const="central",
        help="start the optional AI_CENTRAL service (same as --profile central)",
    )
    profile_group.add_argument(
        "--edge",
        dest="profile",
        action="store_const",
        const="edge",
        help="start Core API/web only; inference stays on AI_EDGE devices",
    )
    profile_group.add_argument(
        "--profile",
        choices=("edge", "central", "web-central"),
        help="select which inference service to start locally",
    )
    model_group = parser.add_mutually_exclusive_group()
    model_group.add_argument(
        "--download-models",
        dest="model_setup",
        action="store_const",
        const="download",
        help="download and checksum-verify local YuNet/SFace assets",
    )
    model_group.add_argument(
        "--skip-model-download",
        dest="model_setup",
        action="store_const",
        const="skip",
        help="skip model provisioning for this run",
    )
    parser.add_argument(
        "--compose-project",
        metavar="NAME",
        help="use an explicit Docker Compose project (does not change host ports)",
    )
    parser.add_argument(
        "--windows-edge-setup",
        action="store_true",
        help="start isolated Windows AI_EDGE development and camera commissioning",
    )
    parser.add_argument(
        "--web-port", type=int, help="Vite loopback port for --windows-edge-setup"
    )
    parser.add_argument(
        "--setup-only",
        action="store_true",
        help="Prepare Windows Edge DB/Core/dependencies without starting web/camera.",
    )
    args = parser.parse_args()
    if args.setup_only and not args.windows_edge_setup:
        parser.error("--setup-only requires --windows-edge-setup")
    local_env: dict[str, str] | None = None
    api_port = 8000
    web_port = 5173
    if args.web_port is not None and not args.windows_edge_setup:
        parser.error("--web-port requires --windows-edge-setup")
    if args.windows_edge_setup:
        if os.name != "nt" or args.profile not in {None, "edge"}:
            parser.error("--windows-edge-setup requires Windows and AI_EDGE")
        args.profile = "edge"
        if args.compose_project is None:
            args.compose_project = local_edge_project_name()
        try:
            api_port = local_port("API_PORT", 8000)
            web_port = local_port("WEB_PORT", 5173, args.web_port)
            if api_port == web_port:
                raise ValueError("API_PORT and WEB_PORT must be different.")
            local_env = prepare_windows_edge(api_port)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    if args.compose_project is not None and not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]*", args.compose_project
    ):
        parser.error(
            "--compose-project must start with a lowercase letter or digit, "
            "and contain only lowercase letters, digits, hyphens, or underscores"
        )

    missing = [tool for tool in ("docker", "node", "npm") if shutil.which(tool) is None]
    if missing:
        print(
            "Missing host tools: "
            + ", ".join(missing)
            + ". Install Docker Desktop/Engine with Compose, Node.js 22 or 24, "
            "and npm matching apps/web/package.json first.",
            file=sys.stderr,
        )
        return 2

    try:
        validate_web_tools()
        if local_env is not None:
            require_local_windows_docker(local_env)
        local_profile = choose_local_ai_profile(args.profile)
        if local_env is not None:
            ensure_windows_bootstrap_password()
        models_ready = setup_local_models(local_profile, args.model_setup)
    except subprocess.SubprocessError:
        print(
            "Docker Desktop could not be verified. Is the local Linux engine running?",
            file=sys.stderr,
        )
        return 2
    except (OSError, ValueError) as error:
        print(f"Local setup could not complete: {error}", file=sys.stderr)
        return 2
    if not models_ready:
        print(
            "Recognition/enrollment will stay unavailable until the model files "
            "are provisioned. Recognition also needs calibrated thresholds."
        )
    else:
        print(
            "Model files are checksum-verified. Recognition still needs local "
            "threshold calibration; SFace is for evaluation pending school review."
        )

    print(
        "Starting local PostgreSQL and FastAPI, applying migrations, then "
        "starting Vue Vite."
    )
    dev_command = [sys.executable, "scripts/dev.py", "dev-up"]
    stop_command = (
        "py -3 scripts/dev.py dev-down"
        if os.name == "nt"
        else "python3 scripts/dev.py dev-down"
    )
    if args.compose_project is not None:
        dev_command.extend(("--compose-project", args.compose_project))
        stop_command += f" --compose-project {args.compose_project}"
    if local_profile == "web-central":
        dev_command.append("--web-central")
        print(
            "AI_WEB_CENTRAL: gunakan browser HTTPS/localhost; agent tidak diperlukan. "
            "Verifikasi memerlukan izin, liveness, model, dan kalibrasi yang disetujui."
        )
    elif local_profile == "central":
        dev_command.append("--central")
        print(
            "AI_CENTRAL is enabled for the STB_GATEWAY development profile. "
            "Inference stays unavailable until approved local models and calibrated "
            "thresholds are configured."
        )
    else:
        print(
            "AI_CENTRAL is disabled; AI_EDGE devices use local inference after "
            "their model files and thresholds are configured."
        )
    dev_result = (
        run(dev_command) if local_env is None else run(dev_command, env=local_env)
    )
    if dev_result != 0:
        if args.compose_project is not None:
            print(f"Stop the named project if it partially started: {stop_command}")
        return 1

    def report_web_failure(message: str) -> None:
        print(f"{message} PostgreSQL and API may still be running.", file=sys.stderr)
        print(f"Stop the API and database later with: {stop_command}", file=sys.stderr)

    try:
        web_dependencies_ready = ensure_web_dependencies()
    except KeyboardInterrupt:
        report_web_failure("Web dependency installation interrupted.")
        return 130
    except OSError:
        report_web_failure(
            "Could not prepare web dependencies. Check the npm launcher and filesystem."
        )
        return 1
    if not web_dependencies_ready:
        report_web_failure("Web dependency installation failed.")
        return 1

    if args.setup_only:
        # Provision the optional browser model before the daily runtime.
        if (
            run(
                ["node", "scripts/ensure-face-landmarker.mjs"],
                cwd=WEB_ROOT,
            )
            != 0
        ):
            report_web_failure("Browser model preparation failed.")
            return 1
        print(
            "Windows Edge setup ready; use the managed runtime to start Web and camera."
        )
        return 0

    print("Starting Vite. Open the URL printed by Vite only after it reports ready.")
    print("Press Ctrl+C to stop Vite.")
    print(f"Stop the API and database later with: {stop_command}")
    try:
        if local_env is None:
            result = run(npm_command("--prefix", "apps/web", "run", "dev"))
        else:
            print(f"Local web: http://127.0.0.1:{web_port}")
            print(
                f"Set Core API URL in the device bundle to http://127.0.0.1:{api_port}."
            )
            print(
                "The camera console needs a test device setup bundle from this local "
                "web app. Stop the agent in its own console. Ctrl+C here stops Vite."
            )
            open_windows_edge_setup(api_port, web_port)
            result = run(
                npm_command(
                    "--prefix", "apps/web", "run", "dev", "--", "--port", str(web_port)
                ),
                env=local_env,
            )
    except KeyboardInterrupt:
        print("Vite stopped. PostgreSQL and API remain running.")
        return 0
    except OSError:
        report_web_failure("Could not start Vite. Check the npm launcher.")
        return 1
    if result != 0:
        report_web_failure("Vite exited with an error. Do not use its URL.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
