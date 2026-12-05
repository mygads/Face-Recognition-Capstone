"""Private network transport rehearsal over an owner-managed SSH forward.

Server binds only loopback and automatically exits. The client accepts only
a loopback port and a pinned rehearsal certificate. No production traffic,
camera frames, account credentials or face data are used.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import ssl
import threading
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.routing import Route, WebSocketRoute
from transport_benchmark import MAX_BYTES, bench, http_echo, make_tls, ws_echo


def serve(directory: Path, port: int, seconds: int) -> None:
    if not 1024 <= port <= 65535 or not 10 <= seconds <= 300:
        raise ValueError("Invalid rehearsal port or lifetime")
    if not directory.is_dir():
        raise ValueError("Provide an existing dedicated private directory")
    for name in ("cert.pem", "key.pem"):
        if (directory / name).exists():
            raise ValueError("Rehearsal certificate directory must be fresh")
    cert, key = make_tls(directory)
    key.chmod(0o600)
    app = Starlette(
        routes=[
            Route("/echo", http_echo, methods=["POST"]),
            WebSocketRoute("/echo", ws_echo),
        ]
    )
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            lifespan="off",
            loop="asyncio",
            http="h11",
            access_log=False,
            log_level="warning",
            ssl_certfile=str(cert),
            ssl_keyfile=str(key),
            ws_max_size=MAX_BYTES,
            ws_per_message_deflate=False,
        )
    )

    def expire() -> None:
        server.should_exit = True

    timer = threading.Timer(seconds, expire)
    timer.daemon = True
    timer.start()
    try:
        server.run()
    finally:
        timer.cancel()
        key.unlink(missing_ok=True)


def client(
    port: int, certificate: Path, stations: list[int], count: int, size: int
) -> dict[str, Any]:
    if not 1024 <= port <= 65535:
        raise ValueError("Invalid loopback port")
    if not stations or any(not 1 <= n <= 16 for n in stations):
        raise ValueError("Invalid station count")
    if not 1 <= count <= 20 or not 1 <= size <= MAX_BYTES:
        raise ValueError("Invalid request count or payload")
    context = ssl.create_default_context(cafile=str(certificate))
    payload = secrets.token_bytes(size)

    async def execute() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for index, number in enumerate(stations):
            order = ("https", "wss") if index % 2 == 0 else ("wss", "https")
            row: dict[str, Any] = {"stations": number}
            for protocol in order:
                row[protocol] = await bench(
                    port, context, payload, number, count, protocol
                )
            rows.append(row)
        return rows

    return {
        "scope": "loopback client via private forward; synthetic TLS transport",
        "payload_bytes": size,
        "requests_per_station": count,
        "results": asyncio.run(execute()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    server = modes.add_parser("serve")
    server.add_argument("--directory", required=True, type=Path)
    server.add_argument("--port", required=True, type=int)
    server.add_argument("--seconds", type=int, default=180)
    probe = modes.add_parser("client")
    probe.add_argument("--cert", required=True, type=Path)
    probe.add_argument("--port", required=True, type=int)
    probe.add_argument("--stations", type=int, nargs="+", default=[1, 4, 8, 16])
    probe.add_argument("--requests", type=int, default=5)
    probe.add_argument("--bytes", type=int, default=262144)
    args = parser.parse_args()
    if args.mode == "serve":
        serve(args.directory, args.port, args.seconds)
    else:
        print(
            json.dumps(
                client(args.port, args.cert, args.stations, args.requests, args.bytes),
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
