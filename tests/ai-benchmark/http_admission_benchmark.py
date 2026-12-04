"""Loopback-only synthetic HTTP admission rehearsal for Web Central.

Run only in a disposable network-disabled container, with read-only evaluation
models. No database, enrollment, real photos, camera, or production endpoint.
Thresholds are deliberately rejection-only fixtures, not calibration.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import secrets
import socket
import threading
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from recognition_core.browser_protocol import pack_internal


def percentile(values: list[float], fraction: float) -> float:
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 2)


def run(models: Path, workers: int) -> None:
    import cv2
    import httpx
    import numpy as np
    import uvicorn

    from presensi_ai_service.config import AISettings
    from presensi_ai_service.main import create_app

    os.environ["PRESENSI_LOCAL_AI_PROFILE"] = "web-central"
    os.environ["PRESENSI_WEB_AI_WORKERS"] = str(workers)
    token = secrets.token_urlsafe(40)
    os.environ["PRESENSI_WEB_CAPTURE_SHARED_SECRET"] = token
    version = "synthetic-http-rejection-only"
    settings = AISettings(
        yunet_model_path=models / "face_detection_yunet_2023mar.onnx",
        sface_model_path=models / "face_recognition_sface_2021dec.onnx",
        model_version=version,
        min_top1_similarity=1.0,
        min_top1_top2_margin=1.0,
        liveness_enabled=True,
        liveness_required=True,
        liveness_min_score=1.0,
        liveness_model_path=models / "anti-spoof-mn3.onnx",
        liveness_model_version="evaluation-only",
    )
    app = create_app(settings=settings)
    rng = np.random.default_rng(2026)
    frames = []
    for _ in range(5):
        pixels = rng.integers(0, 256, (360, 640, 3), dtype=np.uint8)
        ok, raw = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 65])
        assert ok
        frames.append(raw.tobytes())

    # Generated vectors, never derived from any person's image.
    templates = [
        {"student_id": str(UUID(int=i + 1)), "values": [1.0] + [0.0] * 127}
        for i in range(6000)
    ]
    session = str(uuid4())
    revision = "c" * 64
    stations = [str(uuid4()) for _ in range(16)]
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    base = f"http://127.0.0.1:{port}"
    endpoint = "/internal/web-capture/burst"
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/octet-stream",
    }

    def body(index: int, *, include_gallery: bool = False) -> tuple[str, bytes]:
        attempt = str(uuid4())
        metadata: dict[str, Any] = {
            "attempt_id": attempt,
            "station_id": stations[index],
            "session_id": session,
            "revision": revision,
            "model_version": version,
        }
        if include_gallery:
            metadata["templates"] = templates
        return attempt, pack_internal(metadata, frames)

    def verify(response: httpx.Response, attempt: str) -> None:
        assert response.status_code == 200, response.status_code
        data = response.json()
        assert data["attempt_id"] == attempt
        assert data["accepted"] is False
        assert data["student_id"] is None
        assert data["confidence"] is None
        assert data["liveness_score"] is None

    try:
        for _ in range(100):
            if server.started:
                break
            if not thread.is_alive():
                raise RuntimeError("Isolated AI service did not start")
            time.sleep(0.1)
        assert server.started
        with httpx.Client(
            base_url=base,
            trust_env=False,
            timeout=8.0,
            headers=headers,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=16),
        ) as client:
            health = client.get("/health").json()
            assert health["recognition_ready"] is True
            assert (
                client.get(
                    "/internal/web-capture/metrics",
                    headers={"Authorization": "Bearer not-a-valid-test-token"},
                ).status_code
                == 401
            )
            assert client.post(endpoint, content=b"malformed").status_code == 422
            attempt, request_body = body(0)
            assert client.post(endpoint, content=request_body).status_code == 409
            attempt, request_body = body(0, include_gallery=True)
            verify(client.post(endpoint, content=request_body), attempt)
            print(
                "PASS auth, malformed input, missing gallery, real-model warmup",
                flush=True,
            )

            def submit(
                index: int, barrier: threading.Barrier
            ) -> tuple[float, int, float]:
                attempt_id, payload = body(index)
                barrier.wait(timeout=5.0)
                start = time.perf_counter()
                busy = 0
                first_ms = 0.0
                for _ in range(12):
                    response = client.post(endpoint, content=payload)
                    if first_ms == 0:
                        first_ms = (time.perf_counter() - start) * 1000
                    if response.status_code == 503:
                        assert response.json()["detail"] == "inference_busy"
                        assert response.headers.get("Retry-After") == "1"
                        busy += 1
                        time.sleep(1 + index * 0.013)
                        continue
                    verify(response, attempt_id)
                    return (time.perf_counter() - start) * 1000, busy, first_ms
                raise RuntimeError("Station exhausted bounded retries")

            for count in (1, 2, 4, 8, 16):
                # A distinct revision produces a real cache miss and a fresh
                # TTL for each group. Never refresh an existing stale revision.
                revision = f"{count:064x}"
                attempt_id, payload = body(0, include_gallery=True)
                cold_start = time.perf_counter()
                verify(client.post(endpoint, content=payload), attempt_id)
                cold_ms = round((time.perf_counter() - cold_start) * 1000, 2)
                results: list[tuple[float, int, float]] = []
                for _ in range(3):
                    barrier = threading.Barrier(count)
                    with concurrent.futures.ThreadPoolExecutor(
                        max_workers=count
                    ) as executor:
                        pending = [
                            executor.submit(submit, i, barrier) for i in range(count)
                        ]
                        results.extend(future.result() for future in pending)
                print(
                    json.dumps(
                        {
                            "workers": workers,
                            "stations": count,
                            "completed": len(results),
                            "cold_cache_ms": cold_ms,
                            "busy_replies": sum(row[1] for row in results),
                            "p95_first_reply_ms": percentile(
                                [row[2] for row in results], 0.95
                            ),
                            "p95_with_retry_ms": percentile(
                                [row[0] for row in results], 0.95
                            ),
                        }
                    ),
                    flush=True,
                )
            report = client.get("/internal/web-capture/metrics").json()
            print(json.dumps({"metrics": report}), flush=True)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
    assert not thread.is_alive()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(2, 3), default=2)
    args = parser.parse_args()
    run(args.models, args.workers)
