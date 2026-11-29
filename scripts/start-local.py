from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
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


def run(command: list[str], *, cwd: Path = ROOT) -> int:
    print("+ " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=cwd, check=False).returncode


def npm_command(*arguments: str) -> list[str]:
    command = "npm " + " ".join(arguments)
    if os.name == "nt":
        return ["cmd.exe", "/d", "/s", "/c", command]
    return ["npm", *arguments]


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
    if not ENV_FILE.is_file():
        return None
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == LOCAL_AI_PROFILE_KEY:
            profile = value.strip().lower()
            return profile if profile in {"edge", "central"} else None
    return None


def save_local_ai_profile(profile: str) -> None:
    save_local_env_setting(LOCAL_AI_PROFILE_KEY, profile)


def read_local_env_setting(name: str) -> str | None:
    if not ENV_FILE.exists():
        return None
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            return value.strip()
    return None


def save_local_env_setting(name: str, value: str) -> None:
    if not ENV_FILE.exists():
        ENV_FILE.write_text(ENV_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        print("Created .env from .env.example.")
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    replacement = f"{name}={value}"
    for index, line in enumerate(lines):
        key, separator, _value = line.partition("=")
        if separator and key.strip() == name:
            lines[index] = replacement
            break
    else:
        lines.append(replacement)
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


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
        if profile == "central":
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
    if profile == "central":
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
            choice = input("Pilih 1 atau 2 [1]: ").strip()
            if choice not in {"", "1", "2"}:
                raise ValueError("Pilihan harus 1 (AI_EDGE) atau 2 (AI_CENTRAL).")
            profile = "central" if choice == "2" else "edge"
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
        choices=("edge", "central"),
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
    args = parser.parse_args()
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
            "and npm first.",
            file=sys.stderr,
        )
        return 2

    try:
        local_profile = choose_local_ai_profile(args.profile)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    try:
        models_ready = setup_local_models(local_profile, args.model_setup)
    except ValueError as error:
        print(error, file=sys.stderr)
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
    if local_profile == "central":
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
    if run(dev_command) != 0:
        if args.compose_project is not None:
            print(f"Stop the named project if it partially started: {stop_command}")
        return 1
    if not ensure_web_dependencies():
        print(
            "Web dependency installation failed. PostgreSQL and API may still "
            "be running."
        )
        if args.compose_project is not None:
            print(f"Stop the API and database later with: {stop_command}")
        return 1

    print("Open http://127.0.0.1:5173. Press Ctrl+C to stop Vite.")
    print(f"Stop the API and database later with: {stop_command}")
    try:
        return run(npm_command("--prefix", "apps/web", "run", "dev"))
    except KeyboardInterrupt:
        print("Vite stopped. PostgreSQL and API remain running.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
