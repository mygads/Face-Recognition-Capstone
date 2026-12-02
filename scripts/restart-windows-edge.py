from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]


class StartupError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def command(args: list[str], env: dict[str, str], label: str, seconds: int = 15) -> str:
    result = subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=seconds,
        check=False,
        errors="replace",
    )
    if result.returncode:
        raise StartupError(label)
    return result.stdout.strip()


def health(url: str) -> bool:
    opener = build_opener(NoRedirect(), ProxyHandler({}))
    try:
        with opener.open(
            Request(url, headers={"Accept": "application/json"}), timeout=3
        ) as response:
            body = json.loads(response.read(4096))
            return (
                response.status == 200
                and isinstance(body, dict)
                and body.get("status") == "ok"
            )
    except (OSError, ValueError):
        return False


def port_free(port: int) -> bool:
    with socket.socket() as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def local_service_ids(project: str, service: str, env: dict[str, str]) -> list[str]:
    return command(
        [
            "docker",
            "ps",
            "--all",
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
            "--filter",
            "label=com.docker.compose.oneoff=False",
        ],
        env,
        "Inventaris container Docker tidak terbaca.",
    ).splitlines()


def owns_container(container: str, env: dict[str, str]) -> bool:
    owner = command(
        [
            "docker",
            "inspect",
            "--format",
            '{{index .Config.Labels "com.docker.compose.project.working_dir"}}',
            container,
        ],
        env,
        "Pemilik container lama tidak terbaca.",
    )
    return bool(owner) and Path(owner).resolve() == ROOT


def select_compose_project(default_project: str, env: dict[str, str]) -> str:
    # Volume labels alone cannot prove ownership by a specific checkout.
    # A normal reboot leaves containers in place. Compose down removes them.
    matches: list[str] = []
    for candidate in (default_project, "presensi-local-dev"):
        db_ids = local_service_ids(candidate, "db", env)
        api_ids = local_service_ids(candidate, "api", env)
        if (
            len(db_ids) == len(api_ids) == 1
            and owns_container(db_ids[0], env)
            and owns_container(api_ids[0], env)
        ):
            matches.append(candidate)
    if len(matches) == 1:
        return matches[0]
    raise StartupError(
        "Proyek instalasi tidak bisa ditentukan dengan aman. Jalankan "
        "Mulai-Presensi-Lokal.cmd --compose-project NAMA_PROYEK_AWAL."
    )


def wait_for_stack(
    project: str | None,
    default_project: str,
    api_port: int,
    env: dict[str, str],
    postgres_port: int | None,
) -> None:
    if not (ROOT / ".env").is_file():
        raise StartupError("File .env belum ada. Selesaikan instalasi lokal dulu.")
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
        "API_PROXY_TARGET",
    }
    if {name.upper() for name in os.environ} & forbidden:
        raise StartupError(
            "Hapus override Docker, Compose, port, atau kredensial dari PowerShell."
        )
    dotenv = (ROOT / ".env").read_text(encoding="utf-8-sig")
    if re.search(
        r"(?im)^\s*(?:export\s+)?(?:DOCKER_[A-Z_]+|COMPOSE_[A-Z_]+)\s*=", dotenv
    ):
        raise StartupError(
            "Konfigurasi .env tidak boleh mengalihkan Docker atau Compose."
        )
    env["API_PORT"] = str(api_port)
    if postgres_port is not None:
        env["POSTGRES_PORT"] = str(postgres_port)
    local_mode = re.search(
        r"(?im)^\s*PRESENSI_LOCAL_AI_PROFILE\s*=\s*['\"]?central\b", dotenv
    )
    if local_mode:
        raise StartupError(
            "Launcher restart ini hanya untuk AI Edge, bukan AI Central."
        )
    if not shutil.which("docker"):
        raise StartupError("Docker Desktop tidak ditemukan.")
    context = command(
        ["docker", "context", "show"], env, "Konteks Docker tidak terbaca."
    )
    endpoint = command(
        [
            "docker",
            "context",
            "inspect",
            "--format",
            "{{.Endpoints.docker.Host}}",
            context,
        ],
        env,
        "Endpoint Docker tidak terbaca.",
    )
    if not endpoint.lower().startswith("npipe:////./pipe/"):
        raise StartupError("Pilih Docker Desktop lokal, bukan Docker remote.")
    try:
        engine = command(
            ["docker", "info", "--format", "{{.OSType}}"], env, "Docker belum aktif.", 8
        )
    except (StartupError, subprocess.TimeoutExpired):
        desktop = (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Docker"
            / "Docker"
            / "Docker Desktop.exe"
        )
        if not desktop.is_file():
            raise StartupError(
                "Buka Docker Desktop, tunggu mesin Linux aktif, lalu klik lagi."
            ) from None
        print("Menunggu Docker Desktop...", flush=True)
        subprocess.Popen([str(desktop)], cwd=ROOT)
        deadline = time.monotonic() + 90
        while True:
            try:
                engine = command(
                    ["docker", "info", "--format", "{{.OSType}}"],
                    env,
                    "Docker belum aktif.",
                    8,
                )
                break
            except (StartupError, subprocess.TimeoutExpired):
                if time.monotonic() >= deadline:
                    raise StartupError(
                        "Docker belum siap. Buka Docker Desktop lalu ulangi."
                    ) from None
                time.sleep(2)
    if engine != "linux":
        raise StartupError("Docker Desktop harus memakai Linux containers.")

    project = project or select_compose_project(default_project, env)
    compose = ["docker", "compose", "--project-name", project]
    label = command(
        [
            "docker",
            "volume",
            "inspect",
            "--format",
            '{{index .Labels "com.docker.compose.project"}}:'
            '{{index .Labels "com.docker.compose.volume"}}',
            f"{project}_postgres-data",
        ],
        env,
        "Volume PostgreSQL lama tidak ditemukan. Cek nama proyek awal.",
    )
    if label != f"{project}:postgres-data":
        raise StartupError("Volume PostgreSQL tidak cocok dengan proyek yang dipilih.")
    db_ids = local_service_ids(project, "db", env)
    api_ids = local_service_ids(project, "api", env)
    if len(db_ids) > 1 or len(api_ids) > 1:
        raise StartupError("Ada container DB/Core ganda pada proyek ini.")
    if any(not owns_container(container, env) for container in db_ids + api_ids):
        raise StartupError(
            "Container proyek ini milik checkout lain; tidak ada yang dijalankan."
        )
    if db_ids:
        mounts = json.loads(
            command(
                ["docker", "inspect", "--format", "{{json .Mounts}}", db_ids[0]],
                env,
                "Mount database lama tidak terbaca.",
            )
        )
        if not any(
            item.get("Type") == "volume"
            and item.get("Name") == f"{project}_postgres-data"
            and item.get("Destination") == "/var/lib/postgresql/data"
            for item in mounts
        ):
            raise StartupError("Container DB tidak memakai volume PostgreSQL lama.")
    expected_port = str(api_port)
    raw = command(
        [*compose, "config", "--format", "json"],
        env,
        "Konfigurasi Compose tidak valid.",
    )
    compose_config = json.loads(raw)
    if compose_config["volumes"]["postgres-data"]["name"] != f"{project}_postgres-data":
        raise StartupError("Konfigurasi tidak memakai volume PostgreSQL lama.")
    published = compose_config["services"]["api"]["ports"]
    if len(published) != 1 or not any(
        item.get("host_ip") == "127.0.0.1"
        and str(item.get("published")) == expected_port
        and item.get("target") == 8000
        for item in published
    ):
        raise StartupError("Port Core tidak cocok dengan instalasi kamera.")
    # An existing installation owns its remembered named volume; never create a
    # new database or apply migrations from the daily runtime launcher.
    print("Menyalakan PostgreSQL dan Core yang sudah terpasang...", flush=True)
    command(
        [
            *compose,
            "up",
            "--no-build",
            "--pull",
            "never",
            "--no-recreate",
            "--wait",
            "--wait-timeout",
            "120",
            "db",
            "api",
        ],
        env,
        "DB/Core gagal siap. Periksa Docker Compose pada proyek yang sama.",
        145,
    )

    address = command(
        [*compose, "port", "api", "8000"], env, "Port aktual Core tidak terbaca."
    )
    if address != f"127.0.0.1:{api_port}":
        raise StartupError("Port container Core tidak cocok dengan konfigurasi kamera.")


def process_group_flags() -> int:
    if sys.platform == "win32":
        return subprocess.CREATE_NEW_PROCESS_GROUP
    return 0


def launch(args: list[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        args, cwd=ROOT, env=env, creationflags=process_group_flags()
    )


def stop_owned(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        process.wait(timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                print(
                    "Proses milik launcher tidak berhenti; periksa Task Manager.",
                    file=sys.stderr,
                )


def wait_health(url: str, process: subprocess.Popen[bytes] | None = None) -> bool:
    for _ in range(25):
        if process is not None and process.poll() is not None:
            return False
        if health(url):
            return True
        time.sleep(1)
    return False


def check_camera_env(env: dict[str, str]) -> None:
    for key, value in env.items():
        normalized = key.upper()
        if not normalized.startswith("PRESENSI_EDGE_"):
            continue
        if normalized == "PRESENSI_EDGE_PERFORMANCE_LOGS" and value in {"0", "1"}:
            continue
        raise StartupError("Hapus override PRESENSI_EDGE_* sebelum memakai launcher.")


def run_installed(
    local: bool,
    project: str | None,
    default_project: str,
    local_data: Path,
    postgres_port: int | None,
) -> int:
    data = local_data if local else local_data.parent.parent / "Presensi"
    venv = ROOT / (".venv-edge-local-dev" if local else ".venv-edge-agent") / "Scripts"
    agent = venv / "presensi-edge-agent.exe"
    config = (
        data / "edge-agent.yaml"
        if local
        else ROOT / "apps" / "edge-agent" / "config" / "edge-agent.yaml"
    )
    if not all(
        path.is_file()
        for path in (agent, venv / "python.exe", config, data / "device.token")
    ):
        raise StartupError(
            "Agen kamera belum dipasangkan pada checkout dan akun Windows ini."
        )
    env = os.environ.copy()
    check_camera_env(env)
    read_route = (
        "import json,sys,yaml; "
        "from pathlib import Path; "
        "c=yaml.safe_load(Path(sys.argv[1]).read_text(encoding='utf-8-sig')); "
        "print(json.dumps([c.get('mode'),c['api']['base_url'],"
        "c.get('preview',{}).get('allowed_origins',[])]))"
    )
    mode, base, origins = json.loads(
        command(
            [str(venv / "python.exe"), "-I", "-c", read_route, str(config)],
            env,
            "Konfigurasi kamera tidak terbaca.",
        )
    )
    parsed = urlsplit(base)
    if mode != "AI_EDGE" or parsed.username is not None or parsed.password is not None:
        raise StartupError(
            "Konfigurasi perangkat bukan AI Edge yang didukung launcher."
        )
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise StartupError("Origin Core tidak valid.")
    children: list[subprocess.Popen[bytes]] = []
    try:
        if local:
            if (
                parsed.scheme != "http"
                or parsed.hostname != "127.0.0.1"
                or not parsed.port
            ):
                raise StartupError("Konfigurasi lokal harus memakai Core di 127.0.0.1.")
            web_ports = {
                urlsplit(item).port
                for item in origins
                if urlsplit(item).scheme == "http"
                and urlsplit(item).hostname == "127.0.0.1"
            }
            if len(web_ports) != 1:
                raise StartupError(
                    "Port web lokal tidak ditemukan di konfigurasi kamera."
                )
            web_port = web_ports.pop()
            if (
                web_port is None
                or not 1024 <= web_port <= 65535
                or web_port == parsed.port
            ):
                raise StartupError("Port web lokal tidak valid.")
            node = shutil.which("node")
            vite = ROOT / "apps" / "web" / "node_modules" / "vite" / "bin" / "vite.js"
            if not node or not vite.is_file():
                raise StartupError(
                    "Node/Vite belum terpasang. Selesaikan instalasi lokal dulu."
                )
            if not port_free(web_port):
                raise StartupError(
                    "Port web sudah dipakai. Jangan jalankan launcher dua kali."
                )
            wait_for_stack(project, default_project, parsed.port, env, postgres_port)
            api = f"http://127.0.0.1:{parsed.port}"
            if not wait_health(api + "/api/v1/health"):
                raise StartupError("Core belum memberi status ok.")
            env["API_PROXY_TARGET"] = api
            web = subprocess.Popen(
                [
                    node,
                    str(vite),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(web_port),
                    "--strictPort",
                ],
                cwd=ROOT / "apps" / "web",
                env=env,
                creationflags=process_group_flags(),
            )
            children.append(web)
            address = f"http://127.0.0.1:{web_port}"
            if not wait_health(address + "/api/v1/health", web):
                raise StartupError("Web tidak siap atau proxy web tidak mencapai Core.")
            print(f"DB, Core dan proxy web siap. Buka {address}", flush=True)
        elif parsed.scheme != "https" or not parsed.hostname:
            raise StartupError("PC kamera lab membutuhkan origin Core sekolah HTTPS.")
        else:
            print(
                "Core/web/DB sekolah dinyalakan di servernya, bukan PC kamera.",
                flush=True,
            )

        camera = launch([str(agent), "--config", str(config), "run"], env)
        children.append(camera)
        print(
            "Agen mulai. Cek heartbeat Online dan gambar langsung di Perangkat.",
            flush=True,
        )
        print(
            "Jangan tutup jendela. Ctrl+C menghentikan agen dan web lokal.",
            flush=True,
        )
        while all(child.poll() is None for child in children):
            time.sleep(1)
        raise StartupError(
            "Agen atau web berhenti. Periksa pesan proses di jendela ini."
        )
    finally:
        for child in reversed(children):
            stop_owned(child)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Jalankan ulang instalasi Windows AI Edge."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local", action="store_true")
    mode.add_argument("--lab-camera", action="store_true")
    parser.add_argument("--compose-project")
    parser.add_argument("--postgres-port", type=int)
    args = parser.parse_args()
    if args.postgres_port is not None and (
        not args.local or not 1024 <= args.postgres_port <= 65535
    ):
        parser.error("--postgres-port requires local mode and an unprivileged port.")
    if sys.platform != "win32":
        parser.error("Launcher ini khusus Windows.")
        return 2
    import msvcrt

    def interrupt(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGBREAK, interrupt)

    if args.compose_project and (
        not args.local or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.compose_project)
    ):
        parser.error(
            "--compose-project hanya untuk lokal dan harus berupa nama proyek Compose."
        )
    key = hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:16]
    local_data = Path(os.environ["LOCALAPPDATA"]) / "PresensiLocalDev" / key
    lock_dir = (
        local_data if args.local else Path(os.environ["LOCALAPPDATA"]) / "Presensi"
    )
    if not lock_dir.is_dir():
        print("Instalasi belum ditemukan untuk akun Windows ini.", file=sys.stderr)
        return 1
    try:
        with (lock_dir / "restart-launcher.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise StartupError(
                    "Launcher sudah berjalan pada akun Windows ini."
                ) from None
            return run_installed(
                args.local,
                args.compose_project,
                f"presensi-edge-{key}",
                local_data,
                args.postgres_port,
            )
    except KeyboardInterrupt:
        return 0
    except StartupError as error:
        print(f"Belum siap: {error}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        print(
            "Belum siap: pemeriksaan gagal. Tidak ada instal ulang atau reset DB.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
