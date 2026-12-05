"""Opt-in Nginx smoke test on an isolated Docker network; no real application data."""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MOCK_API = """
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def do_GET(self):
        body = json.dumps({"forwarded":self.headers.get("X-Forwarded-For"),
                           "real_ip":self.headers.get("X-Real-IP")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "public, max-age=60")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length","0")))
        self.do_GET()
ThreadingHTTPServer(("0.0.0.0",8000),Handler).serve_forever()
"""


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


def request(
    url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None
) -> tuple[int, Message, bytes]:
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return int(response.status), response.headers, bytes(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def main() -> None:
    name = "presensi-origin-test-" + uuid4().hex[:8]
    api, connector, proxy = (name + suffix for suffix in ("-api", "-connector", "-web"))
    docker("network", "create", name)
    try:
        docker(
            "run",
            "-d",
            "--name",
            api,
            "--network",
            name,
            "--network-alias",
            "api",
            "python:3.12-slim",
            "python",
            "-u",
            "-c",
            MOCK_API,
        )
        docker(
            "run",
            "-d",
            "--name",
            connector,
            "--network",
            name,
            "--network-alias",
            "cloudflared",
            "python:3.12-slim",
            "sleep",
            "300",
        )
        nginx = ROOT / "infra/deployment/nginx"
        docker(
            "run",
            "-d",
            "--name",
            proxy,
            "--network",
            name,
            "--network-alias",
            "web",
            "-p",
            "127.0.0.1::80",
            "-e",
            "PRESENSI_CLOUDFLARED_PROXY_HOST=cloudflared",
            "--mount",
            f"type=bind,source={nginx / 'web-origin.conf'}"
            ",target=/etc/nginx/conf.d/default.conf,readonly",
            "--mount",
            f"type=bind,source={nginx / '00-cloudflare-realip.conf.template'}"
            ",target=/etc/nginx/templates/00-cloudflare-realip.conf.template,readonly",
            "nginx:1.30-alpine",
        )
        port = docker("port", proxy, "80/tcp").rsplit(":", 1)[-1]
        base = f"http://127.0.0.1:{port}"
        for _ in range(30):
            try:
                if request(base + "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError("Origin did not become healthy")
        docker("exec", proxy, "nginx", "-t")
        spoof = "198.51.100.23"
        code, headers, body = request(
            base + "/health",
            headers={
                "CF-Connecting-IP": spoof,
                "X-Forwarded-For": spoof,
                "X-Real-IP": spoof,
            },
        )
        result = json.loads(body)
        assert (
            code == 200 and result["forwarded"] != spoof and result["real_ip"] != spoof
        )
        assert headers["Strict-Transport-Security"] == "max-age=86400"
        assert headers["X-Frame-Options"] == "DENY"
        policy = headers["Content-Security-Policy-Report-Only"]
        assert "object-src 'none'" in policy
        assert "frame-ancestors 'none'" in policy
        assert "wasm-unsafe-eval" in policy
        enforced = headers.get_all("Content-Security-Policy")
        assert enforced == [
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; form-action 'self'"
        ]
        assert "script-src" not in enforced[0]
        print("PASS untrusted forwarded-IP spoof rejected; baseline CSP enforced")
        trusted = docker(
            "exec",
            connector,
            "python",
            "-c",
            "import urllib.request; "
            "print(urllib.request.urlopen(urllib.request.Request("
            "'http://web/health', headers={'CF-Connecting-IP':'198.51.100.23',"
            "'X-Forwarded-For':'203.0.113.8'})).read().decode())",
        )
        assert json.loads(trusted) == {"forwarded": spoof, "real_ip": spoof}
        print("PASS only the configured connector can assert client IP")
        for path in (
            "/api/v1/example",
            "/api/v1/browser-capture/leases/test/attempts/test",
        ):
            code, headers, _ = request(base + path)
            assert code == 200
            assert headers.get_all("Cache-Control") == ["private, no-store"]
        with ThreadPoolExecutor(max_workers=16) as workers:
            responses = list(
                workers.map(
                    lambda _: request(base + "/api/v1/auth/login", data=b"synthetic=1"),
                    range(20),
                )
            )
        codes = [code for code, _, _ in responses]
        for _, headers, _ in responses:
            assert headers.get_all("Cache-Control") == ["private, no-store"]
            assert headers.get_all("Content-Security-Policy") == enforced
        for path in ("/", "/app/dashboard", "/assets/not-found.js", "/docs"):
            _, headers, _ = request(base + path)
            assert headers.get_all("Content-Security-Policy") == enforced
            assert headers.get("Content-Security-Policy-Report-Only") == policy
        assert 200 in codes and 429 in codes, codes
        assert all(code in (200, 429) for code in codes), codes
        assert request(base + "/health")[0] == 200
        for path in ("/docs", "/openapi.json", "/internal/web-capture/burst"):
            assert request(base + path)[0] == 404
        print(
            f"PASS ingress rate cap ({codes.count(429)} blocked), "
            "health and private routes"
        )
    finally:
        for container in (proxy, connector, api):
            subprocess.run(
                ["docker", "rm", "-f", container], capture_output=True, check=False
            )
        subprocess.run(
            ["docker", "network", "rm", name], capture_output=True, check=False
        )


if __name__ == "__main__":
    main()
