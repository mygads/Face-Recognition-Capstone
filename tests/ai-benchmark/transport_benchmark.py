"""Synthetic same-host TLS transport benchmark; no faces or production endpoints."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import inspect
import ipaddress
import json
import math
import secrets
import socket
import ssl
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect

MAX_BYTES = 512 * 1024


async def http_echo(request: Request) -> Response:
    body = await request.body()
    if len(body) > MAX_BYTES:
        return Response(status_code=413)
    return Response(
        hashlib.sha256(body).digest(), media_type="application/octet-stream"
    )


async def ws_echo(ws: WebSocket) -> None:
    await ws.accept()
    try:
        while True:
            body = await ws.receive_bytes()
            if len(body) > MAX_BYTES:
                await ws.close(code=1009)
                return
            await ws.send_bytes(hashlib.sha256(body).digest())
    except WebSocketDisconnect:
        return


def make_tls(directory: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "local-transport-qa")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_path = directory / "key.pem"
    cert_path = directory / "cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def summarize(samples: list[float]) -> dict[str, float | int]:
    if not samples:
        raise ValueError("No successful samples")
    ordered = sorted(samples)
    return {
        "samples": len(ordered),
        "p50_ms": round(ordered[math.ceil(len(ordered) * 0.50) - 1], 3),
        "p95_ms": round(ordered[math.ceil(len(ordered) * 0.95) - 1], 3),
        "max_ms": round(ordered[-1], 3),
    }


async def bench(
    port: int,
    context: ssl.SSLContext,
    payload: bytes,
    stations: int,
    count: int,
    protocol: str,
) -> dict[str, float | int]:
    digest = hashlib.sha256(payload).digest()
    start_gate = asyncio.Barrier(stations)

    async def worker() -> list[float]:
        times: list[float] = []
        if protocol == "https":
            async with httpx.AsyncClient(
                verify=context,
                trust_env=False,
                timeout=10,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            ) as client:
                url = f"https://127.0.0.1:{port}/echo"
                warm = await client.post(url, content=payload)
                warm.raise_for_status()
                if warm.content != digest:
                    raise RuntimeError("HTTPS warmup mismatch")
                await start_gate.wait()
                for _ in range(count):
                    start = time.perf_counter()
                    reply = await client.post(url, content=payload)
                    reply.raise_for_status()
                    if reply.content != digest:
                        raise RuntimeError("HTTPS response mismatch")
                    times.append((time.perf_counter() - start) * 1000)
        else:
            options: dict[str, Any] = {}
            if "proxy" in inspect.signature(connect).parameters:
                options["proxy"] = None
            async with connect(
                f"wss://127.0.0.1:{port}/echo",
                ssl=context,
                compression=None,
                open_timeout=10,
                max_size=MAX_BYTES,
                **options,
            ) as ws:
                await ws.send(payload)
                if await asyncio.wait_for(ws.recv(), timeout=10) != digest:
                    raise RuntimeError("WSS warmup mismatch")
                await start_gate.wait()
                for _ in range(count):
                    start = time.perf_counter()
                    await ws.send(payload)
                    if await asyncio.wait_for(ws.recv(), timeout=10) != digest:
                        raise RuntimeError("WSS response mismatch")
                    times.append((time.perf_counter() - start) * 1000)
        return times

    results = await asyncio.wait_for(
        asyncio.gather(*(worker() for _ in range(stations))), timeout=120
    )
    return summarize([value for row in results for value in row])


def run(stations: list[int], count: int, size: int) -> dict[str, Any]:
    if not (1 <= count <= 100 and 1 <= size <= MAX_BYTES):
        raise ValueError("Invalid benchmark size")
    if not stations or any(not 1 <= item <= 16 for item in stations):
        raise ValueError("Invalid station count")
    payload = secrets.token_bytes(size)
    app = Starlette(
        routes=[
            Route("/echo", http_echo, methods=["POST"]),
            WebSocketRoute("/echo", ws_echo),
        ]
    )
    with tempfile.TemporaryDirectory(prefix="presensi-transport-") as tmp:
        cert, key = make_tls(Path(tmp))
        context = ssl.create_default_context(cafile=str(cert))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(64)
            port = listener.getsockname()[1]
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=port,
                    lifespan="off",
                    loop="asyncio",
                    http="h11",
                    access_log=False,
                    log_level="error",
                    ssl_certfile=str(cert),
                    ssl_keyfile=str(key),
                    ws_max_size=MAX_BYTES,
                    ws_per_message_deflate=False,
                )
            )
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [listener]}, daemon=True
            )
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while (
                    not server.started
                    and thread.is_alive()
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.05)
                if not server.started:
                    raise RuntimeError("Local TLS server failed to start")

                async def execute() -> list[dict[str, Any]]:
                    rows = []
                    for index, number in enumerate(stations):
                        # Alternate protocol order to reduce systematic warmup bias.
                        order = ("https", "wss") if index % 2 == 0 else ("wss", "https")
                        row: dict[str, Any] = {"stations": number}
                        for protocol in order:
                            row[protocol] = await bench(
                                port, context, payload, number, count, protocol
                            )
                        rows.append(row)
                    return rows

                rows = asyncio.run(execute())
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError("Local TLS server failed to stop")
    return {
        "scope": ("loopback TLS, warmed connections, synthetic bytes and SHA256 ACK"),
        "payload_bytes": size,
        "requests_per_station": count,
        "results": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stations", type=int, nargs="+", default=[1, 4, 8, 16])
    parser.add_argument("--requests", type=int, default=30)
    parser.add_argument("--bytes", type=int, default=256 * 1024)
    args = parser.parse_args()
    print(json.dumps(run(args.stations, args.requests, args.bytes), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
