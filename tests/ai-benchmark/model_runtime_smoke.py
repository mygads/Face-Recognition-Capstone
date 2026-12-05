"""Smoke approved model artifacts using synthetic non-face tensors only."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from pathlib import Path

import cv2
import numpy as np

from recognition_core.opencv_models import SFaceModel, YuNetFaceDetector

ASSETS = {
    "face_detection_yunet_2023mar.onnx": (
        232589,
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "face_recognition_sface_2021dec.onnx": (
        38696353,
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}


def verified_path(directory: Path, name: str) -> Path:
    path = directory / name
    size, digest = ASSETS[name]
    if path.stat().st_size != size:
        raise ValueError(f"Unexpected asset size: {name}")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError(f"Unexpected asset digest: {name}")
    return path


def summary(samples: list[float]) -> dict[str, float | int]:
    ordered = sorted(samples)
    return {
        "samples": len(ordered),
        "p50_ms": round(ordered[math.ceil(len(ordered) * 0.5) - 1], 3),
        "p95_ms": round(ordered[math.ceil(len(ordered) * 0.95) - 1], 3),
    }


def run(directory: Path, count: int) -> dict[str, object]:
    if not 1 <= count <= 100:
        raise ValueError("Sample count must be 1..100")
    cv2.setNumThreads(1)
    yunet = verified_path(directory, "face_detection_yunet_2023mar.onnx")
    sface = verified_path(directory, "face_recognition_sface_2021dec.onnx")
    start = time.perf_counter()
    detector = YuNetFaceDetector(yunet)
    embedder = SFaceModel(sface, model_version=sface.stem)
    load_ms = round((time.perf_counter() - start) * 1000, 3)
    # These arrays deliberately contain no people and do not exercise matching,
    # alignment on real faces, liveness, or the attendance business rules.
    blank = np.zeros((480, 640, 3), dtype=np.uint8)
    tensor = np.full((112, 112, 3), 128, dtype=np.uint8)
    detection: list[float] = []
    embedding: list[float] = []
    for index in range(count + 1):
        start = time.perf_counter()
        faces = detector.detect(blank)
        elapsed = (time.perf_counter() - start) * 1000
        if faces:
            raise RuntimeError("Unexpected detection on constant blank image")
        if index:
            detection.append(elapsed)
        start = time.perf_counter()
        feature = embedder.embed(tensor)
        elapsed = (time.perf_counter() - start) * 1000
        if len(feature.values) != 128:
            raise RuntimeError("Unexpected embedding dimension")
        if not math.isclose(sum(v * v for v in feature.values), 1, abs_tol=1e-6):
            raise RuntimeError("Invalid normalized feature")
        if index:
            embedding.append(elapsed)
    return {
        "scope": "synthetic non-face tensors; not recognition accuracy",
        "asset_hashes_verified": True,
        "opencv_version": cv2.__version__,
        "load_ms": load_ms,
        "blank_detection": summary(detection),
        "synthetic_feature": summary(embedding),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()
    print(json.dumps(run(args.models, args.samples), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
