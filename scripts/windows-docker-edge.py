"""Managed, loopback-only Windows Docker AI Edge installation."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


native = load("presensi_native_runtime", "windows-native-edge.py")
restart = load("presensi_docker_restart", "restart-windows-edge.py")
local = load("presensi_local_setup", "start-local.py")


def home() -> Path:
    return (
        Path(os.environ["LOCALAPPDATA"])
        / "PresensiDockerEdge"
        / str(native.fingerprint(ROOT))
    )


def namespace() -> str:
    return hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:16]


def project_name() -> str:
    return f"presensi-operator-{namespace()}"


def camera_home() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "PresensiLocalDev" / namespace()


def environment() -> dict[str, str]:
    env = os.environ.copy()
    forbidden = {
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
        "COMPOSE_FILE",
        "COMPOSE_PROFILES",
        "COMPOSE_ENV_FILES",
        "COMPOSE_PROJECT_NAME",
        "PRESENSI_BOOTSTRAP_PASSWORD",
        "PRESENSI_LOCAL_AI_PROFILE",
        "API_PORT",
        "POSTGRES_PORT",
        "WEB_PORT",
        "API_PROXY_TARGET",
    }
    if {name.upper() for name in env} & forbidden:
        raise native.LaunchError(
            "Remove Docker, Compose, port and bootstrap shell overrides."
        )
    restart.check_camera_env(env)
    dotenv = ROOT / ".env"
    if dotenv.exists():
        import re

        if re.search(
            r"(?im)^\s*(?:export\s+)?(?:DOCKER_[A-Z_]+|COMPOSE_[A-Z_]+)\s*=",
            dotenv.read_text(encoding="utf-8-sig"),
        ):
            raise native.LaunchError(
                "Docker and Compose redirects in .env are not supported."
            )
        if local.read_local_ai_profile() == "central":
            raise native.LaunchError(
                "Use a separate AI Edge checkout; AI Central settings retained."
            )
    return env


def require_local_context(env: dict[str, str]) -> None:
    context = restart.command(
        ["docker", "context", "show"], env, "Docker context unavailable."
    )
    endpoint = restart.command(
        [
            "docker",
            "context",
            "inspect",
            "--format",
            "{{.Endpoints.docker.Host}}",
            context,
        ],
        env,
        "Docker endpoint unavailable.",
    )
    if not endpoint.lower().startswith("npipe:////./pipe/"):
        raise native.LaunchError(
            "Only the local Windows Docker Desktop context is allowed."
        )


def ensure_engine(env: dict[str, str]) -> None:
    require_local_context(env)
    launched = False
    deadline = time.monotonic() + 90
    while True:
        try:
            engine = restart.command(
                ["docker", "info", "--format", "{{.OSType}}"],
                env,
                "Docker unavailable.",
                8,
            )
            if engine != "linux":
                raise native.LaunchError("Docker Desktop must use Linux containers.")
            return
        except (restart.StartupError, subprocess.TimeoutExpired):
            if not launched:
                desktop = (
                    Path(os.environ["ProgramFiles"])
                    / "Docker"
                    / "Docker"
                    / "Docker Desktop.exe"
                )
                if not desktop.is_file():
                    raise native.LaunchError(
                        "Install Docker Desktop with WSL2/Linux containers."
                    )
                subprocess.Popen([str(desktop)], cwd=ROOT)
                print("Waiting for local Docker Desktop...", flush=True)
                launched = True
            if time.monotonic() >= deadline:
                raise native.LaunchError("Docker engine did not become ready.")
            time.sleep(2)


def settings(directory: Path) -> dict[str, Any]:
    data = native.json_read(directory / "settings.json")
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or data.get("checkout") != str(ROOT)
        or data.get("project") != project_name()
    ):
        raise native.LaunchError("Docker settings do not match this checkout.")
    native.validate_ports(data["pg"], data["api"], data["web"])
    for key, name, default in (
        ("api", "API_PORT", 8000),
        ("pg", "POSTGRES_PORT", 5432),
        ("web", "WEB_PORT", 5173),
    ):
        if data[key] != local.local_port(name, default):
            raise native.LaunchError(
                "Configured ports changed. Restore this installation's .env ports."
            )
    return data


def compose(cfg: dict[str, Any]) -> list[str]:
    return ["docker", "compose", "--project-name", str(cfg["project"])]


def owned_ids(cfg: dict[str, Any], env: dict[str, str]) -> list[str]:
    ids: list[str] = []
    for service in ("db", "api"):
        found = restart.local_service_ids(cfg["project"], service, env)
        if len(found) > 1 or any(
            not restart.owns_container(item, env) for item in found
        ):
            raise native.LaunchError(
                "Docker project has duplicate or foreign containers."
            )
        ids.extend(found)
    return ids


def stop_stack(cfg: dict[str, Any], env: dict[str, str]) -> None:
    require_local_context(env)
    if owned_ids(cfg, env):
        restart.command(
            [*compose(cfg), "stop", "api", "db"],
            env,
            "Docker services did not stop cleanly.",
            90,
        )


def reject_legacy_checkout(cfg: dict[str, Any], env: dict[str, str]) -> None:
    found = restart.command(
        [
            "docker",
            "ps",
            "--all",
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project.working_dir={ROOT}",
        ],
        env,
        "Cannot inspect existing Docker installations.",
    ).splitlines()
    for container in found:
        name = restart.command(
            [
                "docker",
                "inspect",
                "--format",
                '{{index .Config.Labels "com.docker.compose.project"}}',
                container,
            ],
            env,
            "Cannot identify existing Docker project.",
        )
        if name != cfg["project"]:
            raise native.LaunchError(
                "An older Docker project belongs to this checkout. "
                "Use its original launcher or a separate checkout."
            )


def setup(directory: Path, skip_models: bool) -> int:
    with (
        native.lock(directory / "runtime.lock"),
        native.lock(directory / "commission.lock"),
    ):
        env = environment()
        ensure_engine(env)
        file = directory / "settings.json"
        if native.safe_path(file):
            cfg = settings(directory)
        else:
            cfg = {
                "version": 1,
                "checkout": str(ROOT),
                "project": project_name(),
                "api": local.local_port("API_PORT", 8000),
                "pg": local.local_port("POSTGRES_PORT", 5432),
                "web": local.local_port("WEB_PORT", 5173),
            }
            native.validate_ports(cfg["pg"], cfg["api"], cfg["web"])
            reject_legacy_checkout(cfg, env)
            if owned_ids(cfg, env) or restart.command(
                [
                    "docker",
                    "volume",
                    "ls",
                    "--quiet",
                    "--filter",
                    f"label=com.docker.compose.project={cfg['project']}",
                ],
                env,
                "Cannot inspect existing volumes.",
            ):
                raise native.LaunchError(
                    "Existing Docker data without managed settings; do not overwrite."
                )
            for key in ("pg", "api", "web"):
                if not restart.port_free(cfg[key]):
                    raise native.LaunchError(
                        f"Port {cfg[key]} is unavailable; choose a free port."
                    )
            native.json_write(file, cfg)
        for key in ("pg", "api", "web"):
            if not restart.port_free(cfg[key]):
                raise native.LaunchError(
                    f"Port {cfg[key]} is occupied; choose another checkout or port."
                )
        owned_ids(cfg, env)
        args = [
            sys.executable,
            str(ROOT / "scripts" / "start-local.py"),
            "--edge",
            "--windows-edge-setup",
            "--setup-only",
            "--compose-project",
            cfg["project"],
            "--web-port",
            str(cfg["web"]),
        ]
        if skip_models:
            args.append("--skip-model-download")
        (directory / "setup-ready.json").unlink(missing_ok=True)
        try:
            result = subprocess.run(args, cwd=ROOT, env=env, check=False)
            if result.returncode != 0:
                raise native.LaunchError(
                    "Setup failed; data retained. Retry setup after diagnosis."
                )
            restart.wait_for_stack(
                cfg["project"], cfg["project"], cfg["api"], env, cfg["pg"]
            )
            native.json_write(directory / "setup-ready.json", {"version": 1})
        finally:
            stop_stack(cfg, env)
        print("Docker setup complete. Start with Mulai-Presensi-Docker.cmd.")
        return 0


def binding(cfg: dict[str, Any], env: dict[str, str]) -> tuple[str, Path, Path] | None:
    data = camera_home()
    config, token = data / "edge-agent.yaml", data / "device.token"
    if not config.exists() and not token.exists():
        return None
    if not native.safe_path(config) or not native.safe_path(token):
        raise native.LaunchError(
            "Incomplete camera setup; repair pairing before starting."
        )
    bin_dir = ROOT / ".venv-edge-local-dev" / "Scripts"
    agent, py = bin_dir / "presensi-edge-agent.exe", bin_dir / "python.exe"
    if not agent.is_file() or not py.is_file():
        raise native.LaunchError(
            "Camera packages missing; repeat the camera installer."
        )
    core, web = native.endpoints(cfg)
    code = (
        "import pathlib,sys,yaml\n"
        "c=yaml.safe_load(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8-sig'))\n"
        "a=c['api']; assert c['mode']=='AI_EDGE' and a['base_url']==sys.argv[3]\n"
        "assert pathlib.Path(a['token_file']).resolve()=="
        "pathlib.Path(sys.argv[2]).resolve()\n"
        "assert not a.get('token') and sys.argv[4] in c['preview']['allowed_origins']\n"
        "print(c['device_id'])"
    )
    device = restart.command(
        [str(py), "-I", "-c", code, str(config), str(token), core, web],
        env,
        "Paired camera is not bound to this Core/web origin.",
    )
    return str(UUID(device)), agent, config


def camera_fresh(
    cfg: dict[str, Any], env: dict[str, str], device: str, since: float
) -> bool:
    # UUID is normalized before interpolation; DB password remains inside the container.
    identity = str(UUID(device))
    sql = (
        "SELECT 1 FROM devices "
        f"WHERE id = '{identity}' AND is_active AND camera_enabled "
        "AND camera_status = 'online' "
        f"AND EXTRACT(EPOCH FROM last_seen_at) >= {since:.6f} "
        "AND last_seen_at >= clock_timestamp() - interval '65 seconds'"
    )
    try:
        require_local_context(env)
        result = restart.command(
            [
                *compose(cfg),
                "exec",
                "-T",
                "db",
                "sh",
                "-c",
                'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"',
                "sh",
                sql,
            ],
            env,
            "Camera heartbeat unavailable.",
            8,
        )
        return bool(result == "1")
    except (native.LaunchError, restart.StartupError, subprocess.SubprocessError):
        return False


def start(
    directory: Path, cfg: dict[str, Any], owner: str, required: bool, bypass: bool
) -> int:
    with native.lock(directory / "runtime.lock"):
        if not native.safe_path(directory / "setup-ready.json"):
            raise native.LaunchError("Complete Docker setup first.")
        env = environment()
        ensure_engine(env)
        core, web = native.endpoints(cfg)
        if not restart.port_free(cfg["web"]):
            raise native.LaunchError("Web port is occupied; no second runtime started.")
        with native.lock(directory / "commission.lock"):
            camera = None if bypass else binding(cfg, env)
            if required and camera is None:
                raise native.LaunchError("Camera required but not paired.")
            data: dict[str, Any] = {
                "nonce": secrets.token_hex(16),
                "owner": owner,
                "phase": "starting",
                "camera": bool(camera),
                "camera_bypassed": bypass,
                "started": time.time(),
            }
            native.json_write(directory / "running.json", data)
        children: dict[str, subprocess.Popen[bytes]] = {}
        stack_checked = False
        try:
            native.stop_check(directory, data)
            owned_ids(cfg, env)
            stack_checked = True
            restart.wait_for_stack(
                cfg["project"], cfg["project"], cfg["api"], env, cfg["pg"]
            )
            native.stop_check(directory, data)
            env["API_PROXY_TARGET"] = core
            vite = ROOT / "apps" / "web" / "node_modules" / "vite" / "bin" / "vite.js"
            if not vite.is_file():
                raise native.LaunchError(
                    "Web dependencies missing; repeat Docker setup."
                )
            children["web"] = native.spawn(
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
                ],
                env,
            )
            native.wait_for(
                directory,
                data,
                children,
                "Web/API proxy",
                lambda: native.health(web + "/api/v1/health"),
            )
            if camera:
                device, agent, config = camera
                data["camera_id"] = device
                data["camera_since"] = time.time()
                children["camera"] = native.spawn(
                    directory,
                    "camera",
                    [str(agent), "--config", str(config), "run"],
                    env,
                )
                native.wait_for(
                    directory,
                    data,
                    children,
                    "Camera and authenticated heartbeat",
                    lambda: (
                        native.camera_opened(directory / "camera.log")
                        and camera_fresh(cfg, env, device, data["camera_since"])
                    ),
                    timeout=75,
                )
            else:
                print("Camera bypassed or not paired; Web/API only.", flush=True)
            data["phase"] = "ready"
            native.json_write(directory / "running.json", data)
            print(f"Ready: {web} | logs: {directory}", flush=True)
            while True:
                native.stop_check(directory, data)
                native.children_alive(children)
                if not native.health(web + "/api/v1/health"):
                    raise native.LaunchError("Web/API health failed.")
                if camera and not camera_fresh(
                    cfg, env, camera[0], data["camera_since"]
                ):
                    raise native.LaunchError("Camera heartbeat is stale.")
                time.sleep(4)
        except (KeyboardInterrupt, native.StopRequested):
            return 0
        finally:
            with contextlib.suppress(OSError):
                data["phase"] = "stopping"
                native.json_write(directory / "running.json", data)
            try:
                try:
                    native.shutdown(children)
                finally:
                    if stack_checked:
                        # Stop only the recorded project, never down --volumes or prune.
                        stop_stack(cfg, environment())
            except (
                OSError,
                native.LaunchError,
                restart.StartupError,
                subprocess.SubprocessError,
            ):
                data["phase"] = "cleanup-failed"
                native.json_write(directory / "running.json", data)
                raise
            (directory / "running.json").unlink(missing_ok=True)
            native.stop_file(directory, data).unlink(missing_ok=True)


def status(directory: Path, cfg: dict[str, Any], owner: str | None) -> int:
    current = native.instance_read(directory)
    if current is None:
        print("Managed Docker runtime is stopped. Data retained.")
        return 0
    if owner and current["owner"] != owner:
        raise native.LaunchError("Runtime owner does not match.")
    _, web = native.endpoints(cfg)
    web_ok = bool(native.health(web + "/api/v1/health"))
    camera_ok = (
        not current.get("camera")
        or camera_fresh(
            cfg, environment(), current["camera_id"], current["camera_since"]
        )
        if current["phase"] == "ready"
        else False
    )
    camera_status = (
        "Online" if current.get("camera") and camera_ok else "not active/ready"
    )
    print(
        f"Phase={current['phase']} Web/API={'OK' if web_ok else 'not ready'} "
        f"Camera={camera_status}"
    )
    print(f"Web: {web} | logs: {directory}")
    return 0 if current["phase"] == "ready" and web_ok and camera_ok else 1


def commission(
    directory: Path, cfg: dict[str, Any], bundle: Path, replace: bool
) -> int:
    with native.lock(directory / "commission.lock"):
        active = native.instance_read(directory)
        if not active or active["phase"] != "ready" or active.get("camera"):
            raise native.LaunchError(
                "Start managed Docker without camera before pairing."
            )
        core, _ = native.endpoints(cfg)
        args = [
            "powershell.exe",
            "-NoProfile",
            "-File",
            str(ROOT / "scripts" / "install-camera-device.ps1"),
            "-BundlePath",
            str(bundle.resolve(strict=True)),
            "-LocalDevelopment",
            "-CommissionOnly",
            "-LocalApiPort",
            str(cfg["api"]),
            "-LocalWebPort",
            str(cfg["web"]),
        ]
        if replace:
            args.extend(["-ReplaceRevokedDevice", "-ExpectedOldCoreOrigin", core])
        return subprocess.run(args, cwd=ROOT, env=environment(), check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    install = actions.add_parser("setup")
    install.add_argument("--skip-model-download", action="store_true")
    run = actions.add_parser("start")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--require-camera", action="store_true")
    mode.add_argument("--without-camera", action="store_true")
    stop = actions.add_parser("stop")
    inspect = actions.add_parser("status")
    for action in (run, stop, inspect):
        action.add_argument("--owner", default=None)
    pair = actions.add_parser("camera-setup")
    pair.add_argument("--bundle", type=Path, required=True)
    pair.add_argument("--replace-revoked-device", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Windows only.")
    if getattr(args, "owner", None) and not native.OWNER.fullmatch(args.owner):
        parser.error("Invalid owner.")
    if (
        args.action == "start"
        and (sigbreak := getattr(signal, "SIGBREAK", None)) is not None
    ):
        signal.signal(sigbreak, signal.default_int_handler)
    try:
        directory = home()
        native.private_home(directory, create=args.action == "setup")
        if args.action == "setup":
            return setup(directory, args.skip_model_download)
        cfg = settings(directory)
        if args.action == "start":
            return start(
                directory,
                cfg,
                args.owner or "manual",
                args.require_camera,
                args.without_camera,
            )
        if args.action == "stop":
            return int(native.stop(directory, args.owner or "manual"))
        if args.action == "status":
            return status(directory, cfg, args.owner)
        return commission(directory, cfg, args.bundle, args.replace_revoked_device)
    except (native.LaunchError, restart.StartupError) as exc:
        print(f"Docker AI Edge: {exc}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print(
            "Docker AI Edge check failed. Inspect local logs; no volume was removed.",
            file=sys.stderr,
        )
    except KeyboardInterrupt:
        return 130
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
