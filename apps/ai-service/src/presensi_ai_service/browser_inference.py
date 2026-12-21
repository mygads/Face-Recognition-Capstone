"""Private, bounded browser inference path. Only Core may submit a roster.

There is no public identity lookup, no disk-backed frame queue and no browser
authority over candidate IDs or attendance. Admission precedes decode.
"""

from __future__ import annotations

import math
import os
import queue
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from presensi_ai_service.config import AISettings
from presensi_ai_service.image_decode import ImageDecodeError, decode_image_bytes
from presensi_ai_service.inference import RecognitionRunner, build_model_runner
from recognition_core.blink import EyeMeter, Eyes, blink_pattern
from recognition_core.browser_protocol import (
    MAX_FRAME_BYTES,
    burst_feedback,
    unpack_internal,
)
from recognition_core.domain import (
    CandidateMatch,
    FaceDetection,
    FaceEmbedding,
    FrameObservation,
    GalleryEntry,
)
from recognition_core.opencv_models import SFaceModel
from recognition_core.prepared_matching import PreparedExactMatcher

MAX_TEMPLATES = 6000
MAX_CACHED_TEMPLATES = 12000
GALLERY_TTL = 30.0
router = APIRouter(include_in_schema=False)


class TemplateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    student_id: UUID
    values: list[float] = Field(min_length=128, max_length=128, repr=False)


class InternalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    station_id: UUID
    session_id: UUID
    attempt_id: UUID
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_version: str = Field(min_length=1, max_length=80)
    templates: list[TemplateInput] | None = Field(
        default=None, max_length=MAX_TEMPLATES, repr=False
    )


@dataclass(frozen=True, slots=True)
class PreparedGallery:
    entries: tuple[GalleryEntry, ...] = field(repr=False)
    matcher: PreparedExactMatcher = field(repr=False)
    expires: float


class BrowserStageMetrics:
    """Bounded, aggregate timing samples; never retain frames or identities."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = {"processed": 0, "busy": 0, "error": 0}
        self._error_counts = dict.fromkeys(
            (
                "gallery_missing",
                "model_version_mismatch",
                "invalid_burst",
                "inference_timeout",
                "other",
            ),
            0,
        )
        self._rejection_counts = {
            "capture_quality": 0,
            "liveness": 0,
            "matching": 0,
            "consensus": 0,
            "other": 0,
        }
        self._frame_counts = dict.fromkeys(
            (
                "matched",
                "frame_blurry",
                "no_face",
                "multiple_faces",
                "face_too_small",
                "lighting_out_of_range",
                "awaiting_consensus",
                "top1_below_threshold",
                "top1_top2_margin_too_small",
                "liveness",
                "other",
            ),
            0,
        )
        self._lost_consensus = 0
        self._quality_counts = dict.fromkeys(
            (
                "no_face",
                "multiple_faces",
                "face_too_small",
                "frame_blurry",
                "lighting_out_of_range",
                "other",
            ),
            0,
        )
        self._samples: dict[str, deque[float]] = {
            stage: deque(maxlen=256)
            for stage in (
                "queue_wait",
                "unpack",
                "gallery",
                "decode",
                "detect",
                "liveness",
                "embed",
                "match",
                "motion",
                "inference",
                "total",
            )
        }

    def record(
        self, outcome: str, timings: dict[str, float], error_code: str = "other"
    ) -> None:
        with self._lock:
            self._counts[outcome] += 1
            if outcome == "error":
                category = error_code if error_code in self._error_counts else "other"
                self._error_counts[category] += 1
            for stage, duration in timings.items():
                self._samples[stage].append(max(0.0, duration * 1000))

    def record_frames(self, reasons: list[str], accepted: bool) -> None:
        """Aggregate intermediate decisions without retaining probes or identities."""
        with self._lock:
            for reason in reasons:
                if reason == "spoof" or reason.startswith("liveness_"):
                    reason = "liveness"
                key = reason if reason in self._frame_counts else "other"
                self._frame_counts[key] += 1
            if not accepted and "matched" in reasons:
                self._lost_consensus += 1

    def record_rejection(self, reason: str | None) -> None:
        # Keep only bounded stage-level counts. Never expose identities, scores,
        # image data, candidate information, or per-attempt metadata.
        if reason in {
            "no_face",
            "multiple_faces",
            "quality_rejected",
            "face_crop_empty",
            "quality_unavailable",
            "face_too_small",
            "frame_blurry",
            "lighting_out_of_range",
        }:
            category = "capture_quality"
        elif reason == "awaiting_consensus":
            category = "consensus"
        elif reason in {
            "spoof",
            "liveness_rejected",
            "liveness_inconclusive",
            "liveness_motion",
            "liveness_below_threshold",
            "liveness_score_missing",
        }:
            category = "liveness"
        elif reason in {
            "top1_below_threshold",
            "top1_top2_margin_too_small",
            "single_identity_gallery",
            "no_candidate",
        }:
            category = "matching"
        else:
            category = "other"
        with self._lock:
            self._rejection_counts[category] += 1
            if category == "capture_quality":
                key = reason if reason and reason in self._quality_counts else "other"
                self._quality_counts[key] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counts = dict(self._counts)
            error_counts = dict(self._error_counts)
            rejection_counts = dict(self._rejection_counts)
            quality_counts = dict(self._quality_counts)
            frame_counts = dict(self._frame_counts)
            lost_consensus = self._lost_consensus
            samples = {key: sorted(values) for key, values in self._samples.items()}
        return {
            "counts": counts,
            "error_counts": error_counts,
            "rejection_counts": rejection_counts,
            "quality_counts": quality_counts,
            "frame_counts": frame_counts,
            "lost_consensus_bursts": lost_consensus,
            "window": 256,
            "stages": {
                key: {
                    "samples": len(values),
                    "p50_ms": round(values[math.ceil(len(values) * 0.5) - 1], 2),
                    "p95_ms": round(values[math.ceil(len(values) * 0.95) - 1], 2),
                }
                for key, values in samples.items()
                if values
            },
        }


class BrowserPool:
    def __init__(
        self,
        settings: AISettings,
        workers: list[RecognitionRunner],
        *,
        meters: Sequence[Callable[[Any, FaceDetection], Eyes | None]],
        closed_ratio: float,
        max_waiting: int = 6,
        wait_seconds: float = 0.25,
    ) -> None:
        if not workers:
            raise ValueError("At least one model worker is required.")
        if (
            not 0 <= max_waiting <= 6
            or not math.isfinite(wait_seconds)
            or not 0 <= wait_seconds <= 0.25
        ):
            raise ValueError("Invalid bounded browser worker admission.")
        if not 0 < closed_ratio < 1 or settings.sample_every_n_frames != 1:
            raise ValueError(
                "Web blink verification requires a valid ratio and stride one."
            )
        self._meters = dict(zip(workers, meters, strict=True))
        self._closed_ratio = closed_ratio
        self._condition = threading.Condition()
        self._waiters: deque[object] = deque()
        self._max_waiting = max_waiting
        self._wait_seconds = wait_seconds
        self.settings = settings
        self._available: queue.LifoQueue[RecognitionRunner] = queue.LifoQueue()
        for worker in workers:
            self._available.put_nowait(worker)
        self._cache: OrderedDict[tuple[UUID, str], PreparedGallery] = OrderedDict()
        self._lock = threading.Lock()
        self._size = len(workers)
        self.metrics = BrowserStageMetrics()

    def status_snapshot(self) -> dict[str, Any]:
        """Report bounded aggregate admission gauges without identities or frames."""
        with self._condition:
            waiting = len(self._waiters)
            available = self._available.qsize()
        return {
            **self.metrics.snapshot(),
            "admission": {
                "workers": self._size,
                "workers_busy": self._size - available,
                "waiting": waiting,
                "max_waiting": self._max_waiting,
                "wait_limit_ms": round(self._wait_seconds * 1000),
            },
        }

    def prune(self) -> None:
        now = time.monotonic()
        with self._lock:
            for key in tuple(self._cache):
                if self._cache[key].expires <= now:
                    del self._cache[key]

    def _gallery(self, data: InternalInput) -> PreparedGallery:
        key = data.session_id, data.revision
        self.prune()
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        if not data.templates:
            raise HTTPException(409, "gallery_missing")
        entries = tuple(
            GalleryEntry(
                student_id=item.student_id,
                embedding=FaceEmbedding(
                    values=tuple(item.values),
                    model_name=SFaceModel.model_name,
                    model_version=data.model_version,
                    normalized=True,
                ),
            )
            for item in data.templates
        )
        gallery = PreparedGallery(
            entries, PreparedExactMatcher(entries), time.monotonic() + GALLERY_TTL
        )
        with self._lock:
            # Cache only an exact revision and keep total memory bounded.
            self._cache[key] = gallery
            while (
                len(self._cache) > 16
                or sum(len(item.entries) for item in self._cache.values())
                > MAX_CACHED_TEMPLATES
            ):
                self._cache.popitem(last=False)
        return gallery

    def _claim(self) -> RecognitionRunner:
        """Bounded FIFO admission. New arrivals cannot overtake admitted waiters."""
        deadline = time.monotonic() + self._wait_seconds
        with self._condition:
            if not self._waiters:
                try:
                    return self._available.get_nowait()
                except queue.Empty:
                    pass
            if len(self._waiters) >= self._max_waiting or not self._wait_seconds:
                raise queue.Empty
            ticket = object()
            self._waiters.append(ticket)
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise queue.Empty
                    if self._waiters[0] is ticket:
                        try:
                            runner = self._available.get_nowait()
                        except queue.Empty:
                            pass
                        else:
                            self._waiters.popleft()
                            self._condition.notify_all()
                            return runner
                    self._condition.wait(remaining)
            finally:
                if ticket in self._waiters:
                    self._waiters.remove(ticket)
                    self._condition.notify_all()

    def _release(self, runner: RecognitionRunner) -> None:
        with self._condition:
            self._available.put_nowait(runner)
            self._condition.notify_all()

    def infer(self, body: bytes) -> dict[str, Any]:
        arrival = time.monotonic()
        try:
            runner = self._claim()
        except queue.Empty as exc:
            self.metrics.record("busy", {"queue_wait": time.monotonic() - arrival})
            raise HTTPException(
                503, "inference_busy", headers={"Retry-After": "1"}
            ) from exc
        started = time.monotonic()
        timings: dict[str, float] = {"queue_wait": started - arrival}
        outcome = "error"
        error_code = "other"
        track_id: str | None = None
        old_matcher = runner.pipeline.matcher
        try:
            try:
                metadata, frames = unpack_internal(body)
                data = InternalInput.model_validate(metadata)
                if data.model_version != self.settings.model_version:
                    raise HTTPException(409, "model_version_mismatch")
                if len(frames) > self.settings.max_frames_per_burst:
                    raise ValueError("Too many frames.")
                timings["unpack"] = time.monotonic() - started
                phase = time.monotonic()
                gallery = self._gallery(data)
                timings["gallery"] = time.monotonic() - phase
                phase = time.monotonic()
                decoded = tuple(
                    decode_image_bytes(
                        raw,
                        "image/jpeg",
                        max_encoded_bytes=MAX_FRAME_BYTES,
                        max_width=1280,
                        max_height=1280,
                        max_pixels=1280 * 960,
                    )
                    for raw in frames
                )
                timings["decode"] = time.monotonic() - phase
            except (ValueError, ImageDecodeError) as exc:
                raise HTTPException(422, "invalid_burst") from exc
            runner.pipeline.matcher = gallery.matcher
            runner.pipeline.max_candidates = 2
            # Use recognition-core foreground selection and track continuity.
            # Ambiguous or overlapping faces still fail before matching.
            runner.pipeline.require_single_face = False
            track_id = f"{data.station_id}:{data.session_id}:{data.attempt_id}"
            captured = datetime.now(UTC)
            decision = None
            frame_reasons: list[str] = []
            # The pipeline reports milliseconds per frame. Accumulate only
            # stages actually run, in seconds per completed burst.
            stage_totals: dict[str, float] = {}

            def observe(stage: str, milliseconds: float) -> None:
                if stage in ("detect", "liveness", "embed", "match"):
                    stage_totals[stage] = (
                        stage_totals.get(stage, 0.0) + milliseconds / 1000
                    )

            phase = time.monotonic()
            selected: list[
                tuple[FaceDetection, bool, CandidateMatch | None] | None
            ] = []

            def target(
                face: FaceDetection, switched: bool, best: CandidateMatch | None
            ) -> None:
                selected[-1] = (face, switched, best)

            for index, image in enumerate(decoded):
                selected.append(None)
                if (
                    time.monotonic() - started
                    >= self.settings.inference_timeout_seconds
                ):
                    raise HTTPException(504, "inference_timeout")
                decision = runner.pipeline.process(
                    image,
                    gallery.entries,
                    FrameObservation(
                        track_id, captured + timedelta(milliseconds=100 * index)
                    ),
                    timing_observer=observe,
                    target_observer=target,
                )
                frame_reasons.append(
                    "matched"
                    if decision.state == "accepted"
                    else decision.decision.reason_code or "other"
                )
            if time.monotonic() - started >= self.settings.inference_timeout_seconds:
                raise HTTPException(504, "inference_timeout")
            timings["inference"] = time.monotonic() - phase
            timings.update(stage_totals)
            assert decision is not None
            result = decision.decision
            accepted = (
                decision.state == "accepted"
                and result.outcome == "matched"
                and result.student_id is not None
                and result.liveness_score is not None
                and self.settings.liveness_required
                and self.settings.liveness_enabled
            )
            # Open, blink, then fresh open samples. Never trust a client flag.
            # Only check the same continuously selected, live, matching subject.
            rejection = result.reason_code
            if accepted:
                start_motion = time.monotonic()
                meter = self._meters[runner]
                evidence: list[Eyes | None] = []
                for i, item in enumerate(selected):
                    if not item or item[1]:
                        break
                    face, _, best = item
                    if frame_reasons[i] == "frame_blurry" and 1 < i < len(selected) - 1:
                        continue
                    if (
                        frame_reasons[i] not in {"matched", "awaiting_consensus"}
                        or best is None
                        or best.student_id != result.student_id
                    ):
                        break
                    if i in (0, 1, len(selected) - 1):
                        evidence.append(meter(decoded[i], face))
                if len(evidence) != 3 or not blink_pattern(
                    evidence[0], evidence[1], evidence[2], self._closed_ratio
                ):
                    accepted = False
                    rejection = "liveness_motion"
                timings["motion"] = time.monotonic() - start_motion
                if (
                    time.monotonic() - started
                    >= self.settings.inference_timeout_seconds
                ):
                    raise HTTPException(504, "inference_timeout")
            outcome = "processed"
            self.metrics.record_frames(frame_reasons, accepted)
            if not accepted:
                self.metrics.record_rejection(rejection)
            return {
                "attempt_id": str(data.attempt_id),
                "revision": data.revision,
                "model_version": data.model_version,
                "accepted": accepted,
                "student_id": str(result.student_id) if accepted else None,
                "confidence": result.confidence if accepted else None,
                "margin": result.margin if accepted else None,
                "liveness_score": result.liveness_score if accepted else None,
                "reason": None if accepted else burst_feedback(frame_reasons),
            }
        except HTTPException as exc:
            if isinstance(exc.detail, str):
                error_code = exc.detail
            raise
        finally:
            # A timed-out HTTP caller does not release the worker until this
            # synchronous inference actually ends. Never mix track evidence.
            if track_id is not None:
                runner.pipeline.temporal_decision.reset_track(track_id)
                runner.pipeline.target_tracker.clear(track_id)
            runner.pipeline.matcher = old_matcher
            self._release(runner)
            timings["total"] = time.monotonic() - arrival
            self.metrics.record(outcome, timings, error_code)


def browser_secret() -> str:
    secret = os.getenv("PRESENSI_WEB_CAPTURE_SHARED_SECRET", "")
    if len(secret) < 32 or not secret.isascii():
        raise ValueError("Web capture secret must have at least 32 ASCII characters.")
    return secret


def build_browser_pool(settings: AISettings) -> BrowserPool | None:
    if settings.max_frames_per_burst != 5:
        raise ValueError("Web Central requires the five-frame capture configuration.")
    if not (settings.liveness_enabled and settings.liveness_required):
        return None
    count = int(os.getenv("PRESENSI_WEB_AI_WORKERS", "2"))
    if not 1 <= count <= 8:
        raise ValueError("PRESENSI_WEB_AI_WORKERS must be between 1 and 8.")
    import cv2

    cv2.setNumThreads(1)
    workers = []
    for _ in range(count):
        runner = build_model_runner(settings, browser_burst=True)
        if runner is None:
            return None
        workers.append(runner)
    path = os.environ.get("PRESENSI_WEB_BLINK_MODEL_PATH", "").strip()
    ratio = float(os.environ.get("PRESENSI_WEB_BLINK_CLOSED_RATIO", "0"))
    if not path or not 0 < ratio < 1:
        raise ValueError(
            "Configure a local landmark model and blink ratio for Web Central."
        )
    meters = [EyeMeter(Path(path)) for _ in workers]
    return BrowserPool(settings, workers, meters=meters, closed_ratio=ratio)


@router.post("/internal/web-capture/burst")
def browser_burst(
    request: Request,
    body: Annotated[bytes, Body(media_type="application/octet-stream")],
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    if not request.app.state.web_profile:
        raise HTTPException(404, "profile_inactive")
    if authorization is None or not secrets.compare_digest(
        authorization, "Bearer " + browser_secret()
    ):
        raise HTTPException(401, "invalid_service_credentials")
    if (
        request.headers.get("content-type", "").split(";", 1)[0]
        != "application/octet-stream"
    ):
        raise HTTPException(415, "binary_burst_required")
    pool: BrowserPool | None = request.app.state.browser_pool
    if pool is None or request.app.state.central_config_sync_status not in {
        "disabled",
        "applied",
    }:
        raise HTTPException(503, "model_not_ready")
    result = pool.infer(body)
    if (
        request.app.state.browser_pool is not pool
        or request.app.state.central_config_sync_status not in {"disabled", "applied"}
    ):
        raise HTTPException(409, "configuration_changed")
    return result


@router.get("/internal/web-capture/metrics")
def browser_metrics(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    if not request.app.state.web_profile:
        raise HTTPException(404, "profile_inactive")
    if authorization is None or not secrets.compare_digest(
        authorization, "Bearer " + browser_secret()
    ):
        raise HTTPException(401, "invalid_service_credentials")
    pool: BrowserPool | None = request.app.state.browser_pool
    if pool is None:
        raise HTTPException(503, "model_not_ready")
    return pool.status_snapshot()
