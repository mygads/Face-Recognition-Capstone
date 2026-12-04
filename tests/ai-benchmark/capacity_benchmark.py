"""Model-compute capacity benchmark on non-person inputs; no recognition decisions.

Measures real YuNet/SFace/MN3 adapters, JPEG decoding, and exact gallery
matching with synthetic pixels/embeddings. No camera, DB or network access.
Not an accuracy benchmark or an end-to-end attendance benchmark.
"""

from __future__ import annotations

import argparse
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

from recognition_core.domain import FaceEmbedding, GalleryEntry
from recognition_core.onnx_liveness import ONNXRuntimeAntiSpoofMN3
from recognition_core.opencv_models import SFaceModel, YuNetFaceDetector
from recognition_core.prepared_matching import PreparedExactMatcher


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        raise ValueError("No timing samples")
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 2)


def run(models: Path, workers: int, rounds: int, gallery_size: int) -> None:
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    rng = np.random.default_rng(2026)
    frame = rng.integers(0, 256, (480, 640, 3), dtype=np.uint8)
    crop = rng.integers(0, 256, (112, 112, 3), dtype=np.uint8)
    ok, encoded = cv2.imencode(".jpg", frame)
    if not ok:
        raise RuntimeError("Synthetic JPEG encode failed")
    version = "compute-only"
    gallery = tuple(
        GalleryEntry(
            student_id=UUID(int=i + 1),
            embedding=FaceEmbedding(
                values=tuple(float(x) for x in row),
                model_name=SFaceModel.model_name,
                model_version=version,
                normalized=False,
            ),
        )
        for i, row in enumerate(rng.normal(size=(gallery_size, 128)))
    )
    matcher = PreparedExactMatcher(gallery)
    local = threading.local()

    def initialize() -> None:
        local.detector = YuNetFaceDetector(models / "face_detection_yunet_2023mar.onnx")
        local.embedder = SFaceModel(
            models / "face_recognition_sface_2021dec.onnx", model_version=version
        )
        local.liveness = ONNXRuntimeAntiSpoofMN3(
            models / "anti-spoof-mn3.onnx", model_version="omz-2022.1"
        )

    def burst(submitted: float) -> dict[str, float]:
        began = time.perf_counter()
        result = dict.fromkeys(("decode", "detect", "liveness", "embed", "match"), 0.0)
        for _ in range(5):
            start = time.perf_counter()
            image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
            assert image is not None
            now = time.perf_counter()
            result["decode"] += now - start
            detections = local.detector.detect(image)
            assert not detections, "Synthetic non-face input detected as a face"
            start = time.perf_counter()
            result["detect"] += start - now
            # Force the expensive model stages on a synthetic crop. Never use
            # the score/embedding as a biometric or attendance decision.
            decision = local.liveness.evaluate(crop)
            assert decision.live_score is not None
            now = time.perf_counter()
            result["liveness"] += now - start
            probe = local.embedder.embed(crop)
            assert len(probe.values) == 128
            start = time.perf_counter()
            result["embed"] += start - now
            assert len(matcher.match(probe, gallery, limit=2)) == 2
            result["match"] += time.perf_counter() - start
        result["queue"] = began - submitted
        result["compute"] = time.perf_counter() - began
        result["total"] = time.perf_counter() - submitted
        return {name: elapsed * 1000 for name, elapsed in result.items()}

    with ThreadPoolExecutor(max_workers=workers, initializer=initialize) as pool:
        # Warm models on all executor threads before timing.
        barrier = threading.Barrier(workers)

        def warm() -> None:
            barrier.wait(timeout=90)
            burst(time.perf_counter())

        warmups = [pool.submit(warm) for _ in range(workers)]
        for future in warmups:
            future.result()
        for stations in (1, 2, 4, 8, 16):
            samples: list[dict[str, float]] = []
            wall = 0.0
            for _ in range(rounds):
                start = time.perf_counter()
                futures = [
                    pool.submit(burst, time.perf_counter()) for _ in range(stations)
                ]
                samples.extend(future.result() for future in futures)
                wall += time.perf_counter() - start
            report: dict[str, Any] = {
                "stations": stations,
                "workers": workers,
                "gallery_size": gallery_size,
                "bursts": len(samples),
                "bursts_per_second": round(len(samples) / wall, 2),
                "p95_ms": {
                    stage: percentile([r[stage] for r in samples], 0.95)
                    for stage in samples[0]
                },
                "p50_compute_ms": percentile([r["compute"] for r in samples], 0.5),
            }
            print(json.dumps(report), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--rounds", type=int, choices=range(1, 6), default=3)
    parser.add_argument(
        "--gallery-size", type=int, choices=(40, 500, 6000), default=6000
    )
    args = parser.parse_args()
    run(args.models, args.workers, args.rounds, args.gallery_size)


if __name__ == "__main__":
    main()
