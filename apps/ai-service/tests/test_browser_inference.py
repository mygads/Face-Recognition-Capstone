"""Private binary inference integration tests using synthetic, non-person images."""

from __future__ import annotations

import io
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from presensi_ai_service.browser_inference import BrowserPool
from presensi_ai_service.config import AISettings
from presensi_ai_service.inference import RecognitionRunner
from presensi_ai_service.main import create_app
from recognition_core.blink import blink_pattern
from recognition_core.browser_protocol import burst_feedback, pack_internal
from recognition_core.domain import (
    BoundingBox,
    FaceDetection,
    FaceEmbedding,
    FaceQuality,
    LivenessDecision,
)
from recognition_core.liveness import LivenessConfig
from recognition_core.matching import CosineSimilarityMatcher
from recognition_core.pipeline import RecognitionPipeline
from recognition_core.temporal import MultiFrameDecisionEngine, TemporalDecisionConfig
from recognition_core.testing import (
    FakeFaceAligner,
    FakeFaceDetector,
    FakeFaceEmbedder,
    FakeFaceQualityAssessor,
    FakeLivenessModel,
    FakePreprocessor,
)

VERSION = "synthetic-v1"
FIRST = UUID(int=1)
SECOND = UUID(int=2)
SECRET = "synthetic-private-service-token-for-tests-only"


def _settings(tmp_path: Path) -> AISettings:
    return AISettings(
        model_version=VERSION,
        liveness_enabled=True,
        liveness_required=True,
        liveness_min_score=0.7,
        liveness_model_path=tmp_path / "synthetic.onnx",
        liveness_model_version="synthetic",
        min_top1_similarity=0.7,
        min_top1_top2_margin=0.1,
    )


def _pool(
    tmp_path: Path,
    *,
    two_faces: bool = False,
    spoof: bool = False,
    background: bool = False,
) -> BrowserPool:
    calls: list[str] = []
    face = FaceDetection(box=BoundingBox(10, 10, 60, 60), confidence=0.99)
    other = FaceDetection(box=BoundingBox(65, 65, 80, 80), confidence=0.95)
    if background:
        other = FaceDetection(box=BoundingBox(74, 5, 18, 18), confidence=0.96)
    detector = FakeFaceDetector(
        calls, (other, face) if two_faces or background else (face,)
    )
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=detector,
        quality_assessor=FakeFaceQualityAssessor(
            calls, FaceQuality(score=0.95, acceptable=True)
        ),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=True, required=True, min_live_score=0.7),
        liveness_model=FakeLivenessModel(
            calls,
            LivenessDecision(
                state="spoof" if spoof else "live", live_score=0.1 if spoof else 0.95
            ),
        ),
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding(
                values=(1.0,) + (0.0,) * 127,
                model_name="opencv-zoo-sface",
                model_version=VERSION,
                normalized=True,
            ),
        ),
        matcher=CosineSimilarityMatcher(),
        temporal_decision=MultiFrameDecisionEngine(
            TemporalDecisionConfig(
                min_top1_similarity=0.7,
                min_top1_top2_margin=0.1,
                minimum_agreeing_frames=3,
                sample_every_n_frames=1,
                best_frame_count=5,
                max_history_frames=10,
                allow_single_blur_gap=True,
            )
        ),
    )

    def meter(image: Any, _: FaceDetection) -> tuple[float, float]:
        opening = 0.05 if image[0, 0, 2] in range(15, 26) else 0.3
        return opening, opening

    return BrowserPool(
        _settings(tmp_path),
        [RecognitionRunner(pipeline)],
        meters=[meter],
        closed_ratio=0.5,
    )


def _input() -> tuple[dict[str, Any], tuple[bytes, ...]]:
    metadata: dict[str, Any] = {
        "session_id": str(uuid4()),
        "station_id": str(uuid4()),
        "attempt_id": str(uuid4()),
        "revision": "a" * 64,
        "model_version": VERSION,
        "templates": [
            {"student_id": str(FIRST), "values": [1.0] + [0.0] * 127},
            {"student_id": str(SECOND), "values": [0.0, 1.0] + [0.0] * 126},
        ],
    }
    frames = []
    for i in range(5):
        output = io.BytesIO()
        Image.new("RGB", (96, 96), color=(i * 20, 30, 70)).save(output, format="JPEG")
        frames.append(output.getvalue())
    return metadata, tuple(frames)


def test_private_route_binary_decode_consensus_cache_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRESENSI_LOCAL_AI_PROFILE", "web-central")
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_SHARED_SECRET", SECRET)
    # Deliberately do not load real face models in CI. Test actual decoder,
    # temporal consensus, matrix cache, authentication and worker lifecycle.
    monkeypatch.setattr(
        "presensi_ai_service.main.build_browser_pool", lambda _: _pool(tmp_path)
    )
    app = create_app(settings=_settings(tmp_path))
    metadata, frames = _input()
    headers = {
        "Content-Type": "application/octet-stream",
        "Authorization": "Bearer " + SECRET,
    }
    with TestClient(app) as client:
        path = "/internal/web-capture/burst"
        assert (
            client.post(
                path,
                content=pack_internal(metadata, frames),
                headers={"Content-Type": "application/octet-stream"},
            ).status_code
            == 401
        )
        response = client.post(
            path, content=pack_internal(metadata, frames), headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.json()["accepted"] is True
        assert response.json()["student_id"] == str(FIRST)
        metadata.pop("templates")
        metadata["attempt_id"] = str(uuid4())
        response = client.post(
            path, content=pack_internal(metadata, frames), headers=headers
        )
        assert response.json()["accepted"] is True
        metadata["revision"] = "b" * 64
        response = client.post(
            path, content=pack_internal(metadata, frames), headers=headers
        )
        assert response.status_code == 409
        metrics_path = "/internal/web-capture/metrics"
        assert client.get(metrics_path).status_code == 401
        stats = client.get(metrics_path, headers=headers)
        assert stats.status_code == 200
        report = stats.json()
        assert report["counts"] == {"processed": 2, "busy": 0, "error": 1}
        assert report["error_counts"]["gallery_missing"] == 1
        assert sum(report["error_counts"].values()) == 1
        assert report["admission"] == {
            "workers": 1,
            "workers_busy": 0,
            "waiting": 0,
            "max_waiting": 6,
            "wait_limit_ms": 250,
        }
        assert report["stages"]["total"]["samples"] == 3
        assert report["stages"]["inference"]["samples"] == 2
        for stage in ("detect", "liveness", "embed", "match"):
            assert report["stages"][stage]["samples"] == 2
        assert str(FIRST) not in stats.text


@pytest.mark.parametrize("two_faces,spoof", [(True, False), (False, True)])
def test_rejected_frames_never_return_candidate(
    tmp_path: Path, two_faces: bool, spoof: bool
) -> None:
    pool = _pool(tmp_path, two_faces=two_faces, spoof=spoof)
    metadata, frames = _input()
    result = pool.infer(pack_internal(metadata, frames))
    assert result["accepted"] is False
    assert result["reason"] == ("multiple_faces" if two_faces else "face_not_verified")
    assert result["student_id"] is None
    assert result["confidence"] is None
    stats = pool.metrics.snapshot()
    assert sum(stats["rejection_counts"].values()) == 1
    assert stats["quality_counts"]["multiple_faces"] == int(two_faces)
    assert "embed" not in stats["stages"]
    assert (
        stats["rejection_counts"]["capture_quality" if two_faces else "liveness"] == 1
    )
    assert str(FIRST) not in str(stats)


def test_busy_worker_rejects_before_decode(tmp_path: Path) -> None:
    pool = _pool(tmp_path)
    worker = pool._available.get_nowait()
    try:
        with pytest.raises(HTTPException) as error:
            pool.infer(b"bad-image")
        assert error.value.status_code == 503
    finally:
        pool._available.put_nowait(worker)
    with pytest.raises(HTTPException) as error:
        pool.infer(b"bad-image")
    assert error.value.status_code == 422
    metadata, frames = _input()
    assert pool.infer(pack_internal(metadata, frames))["accepted"] is True
    assert pool.metrics.snapshot()["counts"] == {"processed": 1, "busy": 1, "error": 1}
    assert pool.metrics.snapshot()["error_counts"]["invalid_burst"] == 1
    pool.metrics.record("error", {}, str(FIRST))
    stats = pool.metrics.snapshot()
    assert stats["error_counts"]["other"] == 1
    assert str(FIRST) not in str(stats)


def test_fifo_waiters_cannot_be_overtaken(tmp_path: Path) -> None:
    pool = _pool(tmp_path)
    # Test actual admission independent of model execution time.
    # Generous test-only deadline avoids depending on the OS scheduler speed.
    pool._wait_seconds = 3.0
    held = pool._claim()
    assert pool.status_snapshot()["admission"]["workers_busy"] == 1
    order: list[int] = []
    first_release = threading.Event()

    def wait_for_count(count: int) -> None:
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with pool._condition:
                if len(pool._waiters) == count:
                    return
            time.sleep(0.001)
        pytest.fail("Waiter was not admitted")

    def take(index: int) -> None:
        worker = pool._claim()
        try:
            order.append(index)
            if index == 1:
                assert first_release.wait(2.0)
        finally:
            pool._release(worker)

    with ThreadPoolExecutor(max_workers=2) as executor:
        a = executor.submit(take, 1)
        wait_for_count(1)
        b = executor.submit(take, 2)
        wait_for_count(2)
        pool._release(held)
        first_release.set()
        a.result(timeout=1)
        b.result(timeout=1)
    assert order == [1, 2]
    assert not pool._waiters


def test_bounded_admission_timeout_releases_ticket(tmp_path: Path) -> None:
    pool = _pool(tmp_path)
    worker = pool._claim()
    try:
        with pytest.raises(queue.Empty):
            pool._claim()
        assert not pool._waiters
    finally:
        pool._release(worker)
    worker = pool._claim()
    pool._release(worker)


def test_roster_hint_requires_consistent_evidence() -> None:
    low = "top1_below_threshold"
    assert burst_feedback([low] * 3) == "no_roster_match"
    assert burst_feedback([low] * 2) == "face_not_verified"
    for other in ("spoof", "matched", "no_face", "frame_blurry", "awaiting_consensus"):
        assert burst_feedback([low, other, low, low, low]) == "face_not_verified"


@pytest.mark.parametrize("case", ["unknown", "ambiguous", "second"])
def test_browser_gallery_identity_boundaries(tmp_path: Path, case: str) -> None:
    pool = _pool(tmp_path)
    metadata, frames = _input()
    first, second = metadata["templates"]
    if case == "unknown":
        first["values"] = [0.0, 0.0, 1.0] + [0.0] * 125
    elif case == "ambiguous":
        second["values"] = [0.99, 0.14106736] + [0.0] * 126
    else:
        first["values"], second["values"] = second["values"], first["values"]
    result = pool.infer(pack_internal(metadata, frames))
    if case == "second":
        assert result["accepted"] is True
        assert result["student_id"] == str(SECOND)
    else:
        assert result["accepted"] is False
        assert result["reason"] == (
            "no_roster_match" if case == "unknown" else "face_not_verified"
        )
        for field in ("student_id", "confidence", "margin", "liveness_score"):
            assert result[field] is None


@pytest.mark.parametrize(
    ("sequence", "accepted"),
    [
        ("ggbgg", True),
        ("ggbbg", False),
        ("ggbgb", False),
        ("ggsgg", False),
        ("sgggg", False),
        ("gsggg", False),
        ("gbggg", False),
        ("ggmgg", False),
        ("ggngg", False),
        ("ggbgs", False),
        ("ggbgt", False),
    ],
)
def test_browser_focus_gap_requires_fresh_live_consensus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sequence: str, accepted: bool
) -> None:
    pool = _pool(tmp_path)
    pipeline = pool._available.queue[0].pipeline
    good = FaceQuality(score=0.95, acceptable=True)
    blur = FaceQuality(score=0.1, acceptable=False, reason_codes=("frame_blurry",))
    first = FaceDetection(box=BoundingBox(10, 10, 32, 32), confidence=0.99)
    second = FaceDetection(box=BoundingBox(60, 60, 32, 32), confidence=0.99)
    steps = iter(sequence)
    step = ""

    def detect(_: object) -> tuple[FaceDetection, ...]:
        nonlocal step
        step = next(steps)
        if step == "n":
            return ()
        if step == "m":
            return (first, second)
        return (second if step == "t" else first,)

    monkeypatch.setattr(pipeline.detector, "detect", detect)
    monkeypatch.setattr(
        pipeline.quality_assessor, "assess", lambda *_: blur if step == "b" else good
    )
    monkeypatch.setattr(
        pipeline.liveness_model,
        "evaluate",
        lambda *_: (
            LivenessDecision(state="spoof", live_score=0.1)
            if step == "s"
            else LivenessDecision(state="live", live_score=0.95)
        ),
    )
    result = pool.infer(pack_internal(*_input()))
    assert result["accepted"] is accepted
    assert result["student_id"] == (str(FIRST) if accepted else None)


def test_trailing_blur_is_diagnosed_without_reusing_stale_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = _pool(tmp_path)
    pipeline = pool._available.queue[0].pipeline
    good = FaceQuality(score=0.95, acceptable=True)
    blurry = FaceQuality(score=0.1, acceptable=False, reason_codes=("frame_blurry",))
    sequence = iter([good, good, good, good, blurry])
    monkeypatch.setattr(pipeline.quality_assessor, "assess", lambda *_: next(sequence))
    metadata, frames = _input()
    result = pool.infer(pack_internal(metadata, frames))
    assert not result["accepted"] and result["student_id"] is None
    assert result["reason"] == "frame_blurry"
    stats = pool.status_snapshot()
    assert stats["frame_counts"]["matched"] == 2
    assert stats["frame_counts"]["frame_blurry"] == 1
    assert stats["lost_consensus_bursts"] == 1
    assert str(FIRST) not in str(stats)


@pytest.mark.parametrize("spoof", [False, True])
def test_separate_background_keeps_foreground_liveness(
    tmp_path: Path, spoof: bool
) -> None:
    pool = _pool(tmp_path, background=True, spoof=spoof)
    result = pool.infer(pack_internal(*_input()))
    assert result["accepted"] is not spoof
    assert result["student_id"] == (None if spoof else str(FIRST))


def test_blink_needs_both_eyes_to_close_and_reopen() -> None:
    eyes = (0.30, 0.35)
    shut = (0.04, 0.06)
    assert blink_pattern(eyes, shut, eyes, 0.5)
    for wrong in (eyes, None, (0.04, 0.34), (float("nan"), 0.04), (0.15, 0.10)):
        assert not blink_pattern(eyes, wrong, eyes, 0.5)
    assert not blink_pattern(eyes, shut, shut, 0.5)
    assert not blink_pattern(shut, shut, eyes, 0.5)


def test_no_identity_from_static_burst_even_if_passive_pad_passes(
    tmp_path: Path,
) -> None:
    pool = _pool(tmp_path)
    worker = pool._available.queue[0]
    pool._meters[worker] = lambda *_: (0.3, 0.3)
    response = pool.infer(pack_internal(*_input()))
    assert not response["accepted"]
    assert response["reason"] == "face_not_verified"
    for key in ("student_id", "confidence", "margin", "liveness_score"):
        assert response[key] is None
    assert pool.metrics.snapshot()["rejection_counts"]["liveness"] == 1
