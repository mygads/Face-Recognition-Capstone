from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from presensi_edge_agent.api import (
    ApiCallError,
    CoreApiClient,
    GalleryNotModified,
)
from presensi_edge_agent.cache import (
    ActiveSessionCache,
    CacheSchemaError,
    SessionCacheBundle,
    parse_preview_gallery,
    parse_session_cache,
)
from presensi_edge_agent.camera import CameraUnavailableError
from presensi_edge_agent.camera_diagnostics import (
    CameraFrameInspector,
    build_camera_frame_inspector,
)
from presensi_edge_agent.camera_metrics import CameraRuntimeMetrics, read_camera_frame
from presensi_edge_agent.config import (
    EdgeConfig,
    managed_configuration_poll_interval,
    resolve_api_token,
)
from presensi_edge_agent.events import event_payload
from presensi_edge_agent.local_preview import LocalCameraPreview
from presensi_edge_agent.logging import log_event
from presensi_edge_agent.managed_config import (
    apply_managed_configuration,
    persist_managed_configuration,
)
from presensi_edge_agent.outbox import EventOutbox, OutboxFullError
from presensi_edge_agent.performance import EdgePerformanceMonitor
from recognition_core.domain import GalleryEntry, TrackDecision
from recognition_core.opencv_models import SFaceModel

logger = logging.getLogger("presensi_edge_agent")

# Match the preview's stale-frame window; merely opening a driver does not
# demonstrate that it has delivered a usable image.
_CAMERA_STATUS_FRAME_MAX_AGE_SECONDS = 3.0


class CameraSource(Protocol):
    def open(self) -> None: ...

    def read(self) -> tuple[bool, object | None]: ...

    def close(self) -> None: ...


class FrameRecognizer(Protocol):
    def process(
        self,
        frame: object,
        gallery: tuple[GalleryEntry, ...],
        captured_at: datetime,
    ) -> TrackDecision: ...

    def reset(self) -> None: ...


CacheFetch = Callable[[], dict[str, object]]


def require_attendance_recognizer(recognizer: object) -> None:
    """Fail closed if a diagnostic-only recognizer reaches the event submit path."""
    if getattr(recognizer, "diagnostic_only", False):
        raise RuntimeError(
            "Diagnostic recognizers must never enqueue attendance events."
        )


class EdgeService:
    """Run camera inference independently from API synchronization and retries."""

    def __init__(
        self,
        config: EdgeConfig,
        camera: CameraSource,
        api: CoreApiClient,
        outbox: EventOutbox,
        recognizer: FrameRecognizer,
        cache_fetch: CacheFetch,
    ) -> None:
        if config.device_id is None:
            raise ValueError("device_id is required to run the edge service.")
        self.config = config
        self.device_id = config.device_id
        self.camera = camera
        self.api = api
        self.camera_metrics = CameraRuntimeMetrics(config.camera.fps)
        if isinstance(api, CoreApiClient):
            api.set_camera_status_provider(self._camera_status_snapshot)
            api.set_camera_metrics_provider(self.camera_metrics.snapshot)
            api.set_latency_summary_provider(self._latency_summary_snapshot)
            api.set_queue_status_provider(self._queue_status_snapshot)
            api.set_gallery_version_provider(self._gallery_version_hint)
        self.outbox = outbox
        self.recognizer = recognizer
        self.performance = EdgePerformanceMonitor.from_environment()
        self._set_recognizer_timing_observer(recognizer)
        self.cache_fetch = cache_fetch
        self.cache = ActiveSessionCache()
        self.stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._capture_thread: threading.Thread | None = None
        self._preview_thread: threading.Thread | None = None
        self._frame_condition = threading.Condition()
        self._latest_frame: object | None = None
        self._latest_frame_at = 0.0
        self._latest_frame_at_utc: datetime | None = None
        self._latest_frame_attendance_epoch = 0
        self._processed_attendance_epoch = 0
        self._frame_sequence = 0
        self._camera_generation = 0
        self._decision_policy_epoch = 0
        self._preview_attendance_lock = threading.Lock()
        self._active_session_id: UUID | None = None
        self._active_bundle: SessionCacheBundle | None = None
        self._preview_bundle: SessionCacheBundle | None = None
        self._gallery: tuple[GalleryEntry, ...] = ()
        self._last_decision: tuple[str, str | None, str | None] | None = None
        self._queue_full_retry: (
            tuple[tuple[str, str | None, str | None], float, int] | None
        ) = None
        self._calibration_recognizer: FrameRecognizer | None = None
        self._preview_recognizer: FrameRecognizer | None = None
        self._last_preview_probe_at = 0.0
        self._preview_diagnostic_error_reported = False
        self._camera_frame_inspector: CameraFrameInspector | None = None
        self._camera_inspector_attempted = False
        self._last_camera_inspection = 0.0
        self._camera_inspector_error_reported = False
        self._last_camera_metrics_publish = 0.0
        self._camera_open = False
        self._camera_enabled = True
        self.preview_cache = ActiveSessionCache()
        # Independent operator-only gallery. No identity preview decision can
        # reach the attendance recognizer, session roster or durable outbox.
        self._identity_snapshot: (
            tuple[str, SessionCacheBundle, tuple[GalleryEntry, ...]] | None
        ) = None
        self._identity_attempt_at = 0.0
        self._identity_attempt_owner: str | None = None
        self._identity_recognizer: FrameRecognizer | None = None
        self._identity_recognizer_key: tuple[datetime, int, int] | None = None
        self._last_identity_probe_at = 0.0
        self.preview = (
            LocalCameraPreview(
                config,
                identity_authorizer=getattr(api, "authorize_identity_preview", None),
            )
            if config.mode == "AI_EDGE" and config.preview.enabled
            else None
        )

    def _queue_status_snapshot(self) -> dict[str, object] | None:
        try:
            pending, dead_letter = self.outbox.counts()
        except sqlite3.Error as exc:
            # Queue depth is optional. Do not block heartbeat and the worker's
            # subsequent delivery on an unavailable measurement.
            log_event(
                logger,
                logging.WARNING,
                "heartbeat_queue_metrics_unavailable",
                exception_type=type(exc).__name__,
            )
            return None
        return {
            "pending_events": pending,
            "dead_letter_events": dead_letter,
            "is_saturated": pending >= self.outbox.max_pending,
        }

    def _camera_status_snapshot(self) -> Literal["online", "offline", "disabled"]:
        with self._frame_condition:
            if not self._camera_enabled:
                return "disabled"
            if (
                self._camera_open
                and self._latest_frame is not None
                and time.monotonic() - self._latest_frame_at
                < _CAMERA_STATUS_FRAME_MAX_AGE_SECONDS
            ):
                return "online"
            return "offline"

    def _latency_summary_snapshot(self) -> dict[str, float] | None:
        if self._camera_status_snapshot() != "online":
            return None
        return self.camera_metrics.latency_summary()

    def _gallery_version_hint(self) -> str | None:
        current = self.cache.current()
        if current is None:
            return None
        return current.generated_at.isoformat()

    def status(self) -> dict[str, object]:
        bundle = self.cache.current()
        pending, dead_letter = self.outbox.counts()
        return {
            "service": "presensi-edge-agent",
            "profile": "AI_EDGE",
            "device_id_configured": self.config.device_id is not None,
            "camera_open": self._camera_open,
            "camera_enabled": self._camera_enabled,
            "session_cache_loaded": bundle is not None,
            "active_session_id": str(bundle.session_id) if bundle else None,
            "cached_student_count": len(bundle.students) if bundle else 0,
            "cached_template_count": (
                sum(len(student.templates) for student in bundle.students)
                if bundle
                else 0
            ),
            "pending_events": pending,
            "dead_letter_events": dead_letter,
            "runtime_config_revision": self.config.runtime_config_revision,
            "recognition_ready": (
                self.config.recognition.min_top1_similarity is not None
                and self.config.recognition.min_top1_top2_margin is not None
            ),
        }

    def run(self) -> None:
        token = resolve_api_token(self.config)
        self.config.require_runtime(api_token=token, allow_unconfigured_thresholds=True)
        log_event(
            logger,
            logging.INFO,
            "edge_agent_starting",
            profile="AI_EDGE",
            camera_index=self.config.camera.index,
            capture_width=self.config.camera.width,
            capture_height=self.config.camera.height,
            requested_camera_fps=self.config.camera.fps,
            ai_sample_every_n_frames=self.config.recognition.sample_every_n_frames,
            performance_logging_enabled=self.performance is not None,
        )
        self._worker = threading.Thread(
            target=self._sync_worker,
            name="edge-api-sync",
            daemon=True,
        )
        self._worker.start()
        if self.preview is not None:
            try:
                self.preview.start()
                with self._frame_condition:
                    # Core control may have arrived while the preview server
                    # was starting. Keep the current pause visible.
                    self.preview.update_status(
                        camera_open=False,
                        session_active=False,
                        recognition_state=(
                            "starting" if self._camera_enabled else "camera_disabled"
                        ),
                        recognition_reason_code=None,
                    )
                log_event(
                    logger,
                    logging.INFO,
                    "local_camera_preview_started",
                    bind_host=self.config.preview.bind_host,
                    port=self.config.preview.port,
                )
            except OSError as exc:
                self.preview = None
                log_event(
                    logger,
                    logging.WARNING,
                    "local_camera_preview_unavailable",
                    exception_type=type(exc).__name__,
                )
        try:
            if self.preview is not None:
                self._preview_thread = threading.Thread(
                    target=self._preview_loop,
                    name="edge-camera-preview-encode",
                    daemon=True,
                )
                self._preview_thread.start()
            self._capture_thread = threading.Thread(
                target=self._capture_loop,
                name="edge-camera-capture",
                daemon=True,
            )
            self._capture_thread.start()
            last_sequence = 0
            previous_generation: int | None = None
            while not self.stop_event.is_set():
                captured = self._next_camera_frame(last_sequence)
                if captured is None:
                    continue
                (
                    last_sequence,
                    frame,
                    _,
                    captured_at_utc,
                    generation,
                    attendance_epoch,
                ) = captured
                if frame is None or not self._camera_generation_is_current(generation):
                    continue
                if (
                    previous_generation is not None
                    and previous_generation != generation
                ):
                    self.recognizer.reset()
                    for diagnostic in (
                        self._preview_recognizer,
                        self._calibration_recognizer,
                    ):
                        if diagnostic is not None:
                            diagnostic.reset()
                    self._last_decision = None
                    self._queue_full_retry = None
                previous_generation = generation
                if self.preview is not None:
                    self._update_camera_diagnostics(frame, camera_generation=generation)
                    if not self._camera_generation_is_current(generation):
                        continue
                try:
                    self._process_frame(
                        frame,
                        captured_at=captured_at_utc,
                        camera_generation=generation,
                        attendance_epoch=attendance_epoch,
                    )
                except Exception as exc:
                    self.recognizer.reset()
                    self._last_decision = None
                    self._queue_full_retry = None
                    log_event(
                        logger,
                        logging.ERROR,
                        "recognition_frame_failed",
                        exception_type=type(exc).__name__,
                    )
                if self.performance is not None:
                    self.performance.maybe_log()
        finally:
            self.stop_event.set()
            with self._frame_condition:
                self._frame_condition.notify_all()
            if self._capture_thread is not None:
                self._capture_thread.join(
                    timeout=max(2.0, self.config.api.timeout_seconds)
                )
            if self._preview_thread is not None:
                self._preview_thread.join(
                    timeout=max(2.0, self.config.api.timeout_seconds)
                )
            if self._worker is not None:
                self._worker.join(timeout=self.config.api.timeout_seconds + 1)
            self.camera.close()
            self._camera_open = False
            if self.preview is not None:
                self.preview.update_status(
                    camera_open=False,
                    recognition_state="stopped",
                    recognition_reason_code=None,
                    display_name=None,
                )
                self.preview.stop()
            self.api.close()
            self.outbox.close()
            log_event(logger, logging.INFO, "edge_agent_stopped")

    def _capture_loop(self) -> None:
        try:
            while not self.stop_event.is_set():
                with self._frame_condition:
                    enabled = self._camera_enabled
                    generation = self._camera_generation
                    camera_open = self._camera_open
                    if not enabled:
                        self._camera_open = False
                if not enabled:
                    if camera_open:
                        self.camera.close()
                    # The camera control already invalidated the frame and
                    # preview. Closing a slow driver must not rewrite them.
                    self.stop_event.wait(0.25)
                    continue
                try:
                    if not camera_open:
                        self.camera.open()
                        if not self._camera_generation_is_current(generation):
                            self.camera.close()
                            continue
                        actual_mode = self._reported_camera_mode() or {}
                        with self._frame_condition:
                            opened_current = self._camera_generation_is_current(
                                generation
                            )
                            if opened_current:
                                self._camera_open = True
                                if self.preview is not None:
                                    self.preview.update_status(camera_open=True)
                                self.camera_metrics.set_driver_mode(actual_mode)
                        if not opened_current:
                            self.camera.close()
                            continue
                        log_event(
                            logger,
                            logging.INFO,
                            "camera_opened",
                            camera_index=self.config.camera.index,
                            requested_width=self.config.camera.width,
                            requested_height=self.config.camera.height,
                            requested_fps=self.config.camera.fps,
                            actual_width=actual_mode.get("width"),
                            actual_height=actual_mode.get("height"),
                            actual_fps=actual_mode.get("fps"),
                        )
                    if not self._camera_generation_is_current(generation):
                        continue
                    attendance_epoch, _ = self._attendance_state()
                    ok, frame, read_duration_ms = read_camera_frame(self.camera)
                    captured_at = time.monotonic()
                    # Use the time the camera read completed for attendance.
                    # A later inference/preview delay must not cross a cutoff
                    # for an image already delivered by the camera.
                    captured_at_utc = (
                        datetime.now(UTC) if ok and frame is not None else None
                    )
                    if self.performance is not None:
                        self.performance.observe("camera_read_ms", read_duration_ms)
                    if not ok or frame is None:
                        raise CameraUnavailableError("Camera frame read failed.")
                    with self._frame_condition:
                        if not self._camera_generation_is_current(generation):
                            continue
                        if self.performance is not None:
                            self.performance.increment("camera_frames")
                        self.camera_metrics.record_read_latency(read_duration_ms)
                        self.camera_metrics.record_frame(frame)
                        self._publish_camera_metrics()
                        self._publish_camera_frame(
                            frame,
                            captured_at=captured_at,
                            captured_at_utc=captured_at_utc,
                            camera_generation=generation,
                            attendance_epoch=attendance_epoch,
                        )
                    if self.performance is not None:
                        self.performance.maybe_log()
                except Exception as exc:
                    with self._frame_condition:
                        failure_current = self._camera_generation_is_current(generation)
                        self._camera_open = False
                        if failure_current:
                            self._publish_camera_frame(None)
                            if self.preview is not None:
                                self.preview.clear_frame()
                                self.preview.update_status(
                                    camera_open=False,
                                    recognition_state="camera_unavailable",
                                    recognition_reason_code=None,
                                    display_name=None,
                                )
                    self.camera.close()
                    if not failure_current:
                        continue
                    log_event(
                        logger,
                        logging.WARNING,
                        "camera_capture_retry",
                        camera_index=self.config.camera.index,
                        exception_type=type(exc).__name__,
                    )
                    self.stop_event.wait(self.config.camera.reconnect_seconds)
        finally:
            self.camera.close()
            self._camera_open = False
            self._publish_camera_frame(None)

    def _preview_loop(self) -> None:
        """Encode the latest camera frame outside the latency-sensitive capture loop."""
        preview = self.preview
        if preview is None:
            return
        last_sequence = 0
        while not self.stop_event.is_set():
            captured = self._next_camera_frame(last_sequence)
            if captured is None:
                continue
            last_sequence, frame, captured_at, captured_at_utc, generation, _ = captured
            if frame is None or not self._camera_generation_is_current(generation):
                preview.clear_frame()
                continue
            if not (preview.has_active_viewer() or preview.has_kiosk_stream_consumer()):
                continue
            preview_started = time.perf_counter_ns()
            if (
                preview.update_frame(frame, captured_at=captured_at)
                and self.performance is not None
            ):
                self.performance.increment("preview_frames")
                self.performance.observe(
                    "preview_encode_ms",
                    (time.perf_counter_ns() - preview_started) / 1_000_000,
                )
            self._process_identity_frame(
                frame, captured_at=captured_at_utc, camera_generation=generation
            )

    def _publish_camera_frame(
        self,
        frame: object | None,
        *,
        captured_at: float | None = None,
        captured_at_utc: datetime | None = None,
        camera_generation: int | None = None,
        attendance_epoch: int = 0,
    ) -> None:
        with self._frame_condition:
            if frame is None:
                # The latest-frame buffer can overwrite this sentinel before
                # inference sees it, but the next frame carries the new epoch.
                self._camera_generation += 1
            elif not self._camera_generation_is_current(camera_generation):
                return
            self._latest_frame = frame
            self._latest_frame_at = (
                time.monotonic() if captured_at is None else captured_at
            )
            self._latest_frame_at_utc = (
                None if frame is None else captured_at_utc or datetime.now(UTC)
            )
            self._latest_frame_attendance_epoch = attendance_epoch
            self._frame_sequence += 1
            self._frame_condition.notify_all()

    def _next_camera_frame(
        self, last_sequence: int
    ) -> tuple[int, object | None, float, datetime | None, int, int] | None:
        with self._frame_condition:
            self._frame_condition.wait_for(
                lambda: (
                    self._frame_sequence > last_sequence or self.stop_event.is_set()
                ),
                timeout=0.25,
            )
            if self._frame_sequence <= last_sequence:
                return None
            return (
                self._frame_sequence,
                self._latest_frame,
                self._latest_frame_at,
                self._latest_frame_at_utc,
                self._camera_generation,
                self._latest_frame_attendance_epoch,
            )

    def _camera_generation_is_current(self, generation: int | None) -> bool:
        with self._frame_condition:
            return (
                self._camera_enabled
                and not self.stop_event.is_set()
                and (generation is None or generation == self._camera_generation)
            )

    def _set_camera_enabled(self, enabled: bool) -> None:
        with self._frame_condition:
            if self._camera_enabled == enabled:
                return
            self._camera_enabled = enabled
            self._publish_camera_frame(None)
            if self.preview is not None:
                # The driver may still be inside a blocking read. Change the
                # operator display as soon as the control invalidates the feed.
                self.preview.clear_frame()
                self.preview.update_status(
                    camera_open=enabled and self._camera_open,
                    recognition_state="starting" if enabled else "camera_disabled",
                    recognition_reason_code=None,
                    display_name=None,
                )

    def stop(self) -> None:
        self.stop_event.set()

    def _set_recognizer_timing_observer(self, recognizer: FrameRecognizer) -> None:
        configure_observer = getattr(recognizer, "set_timing_observer", None)
        if callable(configure_observer):
            configure_observer(
                self.performance.observe if self.performance is not None else None
            )

    def _reported_camera_mode(self) -> dict[str, int | float] | None:
        get_mode = getattr(self.camera, "reported_mode", None)
        if not callable(get_mode):
            return None
        try:
            mode = get_mode()
        except Exception:
            return None
        return mode if isinstance(mode, dict) else None

    def _update_camera_diagnostics(
        self, frame: object, *, camera_generation: int | None = None
    ) -> None:
        preview = self.preview
        if preview is None or not (
            preview.has_active_viewer() or preview.has_kiosk_hint_consumer()
        ):
            return
        now = time.monotonic()
        if now - self._last_camera_inspection < 0.75:
            return
        with self._frame_condition:
            if not self._camera_generation_is_current(camera_generation):
                return
            generation = self._camera_generation
        self._last_camera_inspection = now
        try:
            if not self._camera_inspector_attempted:
                pipeline = getattr(self.recognizer, "pipeline", None)
                detector = getattr(pipeline, "detector", None)
                quality_assessor = getattr(pipeline, "quality_assessor", None)
                if detector is not None and quality_assessor is not None:
                    self._camera_frame_inspector = CameraFrameInspector(
                        detector,
                        quality_assessor,
                    )
                else:
                    self._camera_frame_inspector = build_camera_frame_inspector(
                        self.config
                    )
                self._camera_inspector_attempted = True
            assert self._camera_frame_inspector is not None
            inspect_started = time.perf_counter_ns()
            observation = self._camera_frame_inspector.inspect(frame)
            if self.performance is not None:
                self.performance.observe(
                    "camera_diagnostics_ms",
                    (time.perf_counter_ns() - inspect_started) / 1_000_000,
                )
            if self._publish_camera_diagnostic_observation(
                preview, generation, observation.state, observation.as_payload()
            ):
                self._camera_inspector_error_reported = False
        except Exception as exc:
            message = (
                "Model deteksi wajah belum tersedia. Jalankan installer model AI_EDGE."
                if isinstance(exc, FileNotFoundError)
                else "Pemeriksaan wajah gagal. Periksa model YuNet dan log agent."
            )
            if not self._publish_camera_diagnostic_observation(
                preview,
                generation,
                "unavailable",
                {
                    "state": "unavailable",
                    "message": message,
                    "frame_width": 0,
                    "frame_height": 0,
                    "face_count": 0,
                    "faces": [],
                },
            ):
                return
            if not self._camera_inspector_error_reported:
                log_event(
                    logger,
                    logging.WARNING,
                    "camera_preview_diagnostics_unavailable",
                    exception_type=type(exc).__name__,
                )
                self._camera_inspector_error_reported = True

    def _publish_camera_diagnostic_observation(
        self,
        preview: LocalCameraPreview,
        generation: int,
        quality_state: str,
        observation: dict[str, object],
    ) -> bool:
        # Serialize this small publication with pause/disconnect invalidation.
        # Detection itself stays outside the lock, away from the capture path.
        with self._frame_condition:
            if not self._camera_generation_is_current(generation):
                return False
            self.camera_metrics.set_quality_state(quality_state, source="face_check")
            self._publish_camera_metrics(force=True)
            preview.update_camera_observation(observation)
            return True

    def _publish_camera_metrics(self, *, force: bool = False) -> None:
        preview = self.preview
        if preview is None:
            return
        now = time.monotonic()
        if not force and now - self._last_camera_metrics_publish < 1.0:
            return
        self._last_camera_metrics_publish = now
        preview.update_camera_metrics(self.camera_metrics.snapshot())

    def _attendance_state(self) -> tuple[int, bool]:
        if self.preview is not None:
            with self.preview.attendance_gate() as state:
                return state
        return 0, False

    def _process_frame(
        self,
        frame: object,
        *,
        captured_at: datetime | None = None,
        camera_generation: int | None = None,
        attendance_epoch: int | None = None,
    ) -> None:
        current_epoch, camera_test = self._attendance_state()
        if current_epoch != self._processed_attendance_epoch:
            # No temporal recognition evidence carries across test mode.
            self.recognizer.reset()
            if self._calibration_recognizer is not None:
                self._calibration_recognizer.reset()
            self._last_decision = None
            self._queue_full_retry = None
            self._processed_attendance_epoch = current_epoch
        if camera_test or (
            attendance_epoch is not None and attendance_epoch != current_epoch
        ):
            return
        bundle = self.cache.current()
        if bundle is None:
            session_ended = self._active_session_id is not None
            if session_ended:
                expired_session_id = str(self._active_session_id)
                with self._preview_attendance_lock:
                    self._active_session_id = None
                    self._active_bundle = None
                    if self.preview is not None:
                        self.preview.update_attendance_result(None)
                self._gallery = ()
                self._last_decision = None
                self._queue_full_retry = None
                self.recognizer.reset()
                if self._calibration_recognizer is not None:
                    self._calibration_recognizer.reset()
                    self._calibration_recognizer = None
                if self.preview is not None:
                    self.preview.update_status(
                        session_active=False,
                        recognition_state="waiting_for_session",
                        recognition_reason_code=None,
                        display_name=None,
                    )
                    self.preview.clear_calibration_session()
                log_event(
                    logger,
                    logging.WARNING,
                    "active_session_cache_expired_or_cleared",
                    session_id=expired_session_id,
                )
            preview_bundle = self.preview_cache.current()
            if preview_bundle is not None:
                self._process_preview_only_frame(frame, preview_bundle)
                return
            self._preview_bundle = None
            if self.preview is not None:
                if not session_ended:
                    self.preview.clear_calibration_session()
                self.preview.update_status(
                    session_active=False,
                    recognition_state="waiting_for_session",
                    recognition_reason_code=None,
                    display_name=None,
                )
                self.preview.update_diagnostic_candidate(None, None)
                self.preview.update_attendance_result(None)
            return
        self.preview_cache.clear()
        self._preview_bundle = None
        if bundle.session_id is None:
            return
        session_changed = bundle.session_id != self._active_session_id
        cache_changed = (
            session_changed
            or self._active_bundle is None
            or bundle.generated_at != self._active_bundle.generated_at
        )
        if session_changed:
            with self._preview_attendance_lock:
                self._active_session_id = bundle.session_id
                self._active_bundle = None
                if self.preview is not None:
                    self.preview.update_attendance_result(None)
            self._last_decision = None
            self._queue_full_retry = None
            self.recognizer.reset()
            log_event(
                logger,
                logging.INFO,
                "active_session_cache_loaded",
                cached_student_count=len(bundle.students),
                cached_template_count=sum(
                    len(student.templates) for student in bundle.students
                ),
            )
            if self.preview is not None:
                self.preview.clear_calibration_session()
                self.preview.update_status(
                    session_active=True,
                    recognition_state="waiting_for_calibration"
                    if self.config.recognition.min_top1_similarity is None
                    or self.config.recognition.min_top1_top2_margin is None
                    else "checking",
                    recognition_reason_code=None,
                    display_name=None,
                )
                self.preview.update_diagnostic_candidate(None, None)
        if cache_changed:
            next_gallery = bundle.gallery()
            # Compare the existing in-memory entries only on cache refresh,
            # without logging or retaining another copy of biometric templates.
            templates_changed = self._gallery != next_gallery
            if templates_changed and not session_changed:
                # Evidence collected before a revocation or re-enrollment must
                # not count towards consensus on the new roster revision.
                self.recognizer.reset()
                self._last_decision = None
                self._queue_full_retry = None
                if self.preview is not None:
                    self.preview.update_diagnostic_candidate(None, None)
            if (session_changed or templates_changed) and (
                self._calibration_recognizer is not None
            ):
                self._calibration_recognizer.reset()
                self._calibration_recognizer = None
            if self._preview_recognizer is not None:
                self._preview_recognizer.reset()
                self._preview_recognizer = None
            self._last_preview_probe_at = 0.0
            self._preview_diagnostic_error_reported = False
            self._gallery = next_gallery
            if self.preview is not None:
                self.preview.update_calibration_students(
                    tuple(
                        (student.student_id, student.full_name)
                        for student in bundle.students
                        if student.templates
                    ),
                    gallery_identity_count=len(
                        {entry.student_id for entry in self._gallery}
                    ),
                    templates_changed=templates_changed,
                )
        with self._preview_attendance_lock:
            self._active_bundle = bundle
        captured_at = captured_at or datetime.now(UTC)
        # Inference may see a newly opened session after this frame was read.
        # Do not let that old frame consume the new session's match signature.
        if (
            bundle.session_starts_at is not None
            and captured_at < bundle.session_starts_at
        ):
            return
        if self.preview is not None and self.preview.calibration_request() is not None:
            self._process_calibration_frame(frame, camera_generation=camera_generation)
            return
        if self.preview is not None:
            # Keep a low-rate, operator-only candidate preview available even
            # when production recognition is calibrated. This recognizer is
            # diagnostic_only and never enters the attendance outbox path.
            has_viewer = self.preview.has_diagnostic_viewer()
            if not has_viewer or not self._gallery:
                self.preview.update_diagnostic_candidate(None, None)
                if not has_viewer and self._preview_recognizer is not None:
                    self._preview_recognizer.reset()
                    self._preview_recognizer = None
            else:
                now = time.monotonic()
                if now - self._last_preview_probe_at >= 1.0:
                    self._last_preview_probe_at = now
                    self._process_live_preview_candidate(frame, bundle)
        policy_epoch = self._decision_policy_epoch
        if policy_epoch % 2:
            return  # A policy is durably saved but not yet active.
        if (
            self.config.recognition.min_top1_similarity is None
            or self.config.recognition.min_top1_top2_margin is None
        ):
            if self.preview is not None:
                self.preview.update_status(
                    session_active=True,
                    recognition_state="waiting_for_calibration",
                    recognition_reason_code=None,
                    display_name=None,
                )
            return
        decision = self.recognizer.process(frame, self._gallery, captured_at)
        if (
            self._attendance_state() != (current_epoch, False)
            or policy_epoch != self._decision_policy_epoch
            or not self._camera_generation_is_current(camera_generation)
        ):
            return
        if self.preview is not None:
            display_name = None
            if (
                decision.state == "accepted"
                and decision.decision.student_id is not None
            ):
                matched_student = next(
                    (
                        student
                        for student in bundle.students
                        if student.student_id == decision.decision.student_id
                    ),
                    None,
                )
                display_name = matched_student.full_name if matched_student else None
            with self._frame_condition:
                # The display-name lookup above runs without the capture lock.
                # A concurrent pause must win over this older recognition.
                if (
                    policy_epoch != self._decision_policy_epoch
                    or not self._camera_generation_is_current(camera_generation)
                ):
                    return
                self.preview.update_status(
                    session_active=True,
                    recognition_state=decision.state,
                    recognition_reason_code=decision.decision.reason_code,
                    display_name=display_name,
                )
        if (
            decision.state == "collecting"
            and decision.decision.reason_code == "no_face"
        ):
            self._last_decision = None
            self._queue_full_retry = None
        if decision.state == "collecting":
            return
        signature = (
            decision.state,
            str(decision.decision.student_id)
            if decision.decision.student_id is not None
            else None,
            decision.decision.reason_code,
        )
        if signature == self._last_decision:
            return
        capacity_version = self.outbox.capacity_version
        full_retry = self._queue_full_retry
        if full_retry is not None:
            failed_signature, retry_at, failed_capacity_version = full_retry
            if (
                signature == failed_signature
                and capacity_version == failed_capacity_version
                and time.monotonic() < retry_at
            ):
                return
            self._queue_full_retry = None
        payload = event_payload(
            decision,
            device_id=self.device_id,
            session_id=bundle.session_id,
            occurred_at=captured_at,
            model_name=SFaceModel.model_name,
            model_version=self.config.models.version,
            liveness_required=self.config.liveness.required,
            liveness_enabled=self.config.liveness.enabled,
            min_live_score=self.config.liveness.min_live_score,
        )
        require_attendance_recognizer(self.recognizer)
        try:
            # Publish "pending" before the sync worker may publish a terminal
            # reply, and only after this generation durably queues the event.
            # Neither lock protects model work or network I/O.
            gate = (
                self.preview.attendance_gate()
                if self.preview is not None
                else nullcontext((0, False))
            )
            with (
                self._preview_attendance_lock,
                self._frame_condition,
                gate as admission,
            ):
                if (
                    admission != (current_epoch, False)
                    or policy_epoch != self._decision_policy_epoch
                    or not self._camera_generation_is_current(camera_generation)
                ):
                    return
                self.outbox.enqueue(payload)
                self._last_decision = signature
                if self.preview is not None and payload.get("outcome") == "matched":
                    live_bundle = self.cache.current()
                    if (
                        live_bundle is not None
                        and live_bundle.session_id == bundle.session_id
                    ):
                        self.preview.update_attendance_result("pending")
        except OutboxFullError:
            # Transient pressure: the event was NOT durably queued, so the
            # signature stays open. Pace only repeated identical decisions,
            # without delaying a different student or flooding storage/logs
            # with one failed admission per frame during an outage.
            with self._frame_condition:
                if policy_epoch != self._decision_policy_epoch:
                    return
                self._queue_full_retry = (
                    signature,
                    time.monotonic() + 0.5,
                    capacity_version,
                )
            log_event(logger, logging.ERROR, "event_queue_full")
            return
        except ValueError as exc:
            # Deterministically rejected payloads (contract violation) would
            # only spam the log on every frame; suppress like a duplicate.
            with self._frame_condition:
                if policy_epoch != self._decision_policy_epoch:
                    return
                self._last_decision = signature
            log_event(
                logger,
                logging.ERROR,
                "event_queue_rejected",
                exception_type=type(exc).__name__,
            )
            return
        pending: int | None = None
        try:
            pending, _ = self.outbox.counts()
        except sqlite3.Error as exc:
            # The event is already committed. An optional telemetry read must
            # not reset the decision and enqueue the same sighting again.
            log_event(
                logger,
                logging.WARNING,
                "event_queue_count_failed",
                exception_type=type(exc).__name__,
            )
        log_event(
            logger,
            logging.INFO,
            "recognition_event_queued",
            recognition_outcome=str(payload["outcome"]),
            pending_events=pending,
        )

    def _process_preview_only_frame(
        self, frame: object, bundle: SessionCacheBundle
    ) -> None:
        """Identify a lab-scoped candidate for display only; never make attendance."""
        preview = self.preview
        if preview is None:
            return
        changed = (
            self._preview_bundle is None
            or bundle.generated_at != self._preview_bundle.generated_at
        )
        if changed:
            self._preview_bundle = bundle
            self._gallery = bundle.gallery()
            if self._preview_recognizer is not None:
                self._preview_recognizer.reset()
                self._preview_recognizer = None
            self._last_preview_probe_at = 0.0
        preview.update_status(
            session_active=False,
            recognition_state="preview_only",
            recognition_reason_code=None,
            display_name=None,
        )
        preview.update_attendance_result(None)
        if not preview.has_diagnostic_viewer() or not self._gallery:
            preview.update_diagnostic_candidate(None, None)
            if self._preview_recognizer is not None:
                self._preview_recognizer.reset()
                self._preview_recognizer = None
            return
        now = time.monotonic()
        if now - self._last_preview_probe_at >= 0.8:
            self._last_preview_probe_at = now
            self._process_live_preview_candidate(frame, bundle)

    def _process_live_preview_candidate(
        self, frame: object, bundle: SessionCacheBundle
    ) -> None:
        """Show an ephemeral top candidate to an operator; never enqueue an event."""
        preview = self.preview
        if preview is None:
            return
        try:
            if self._preview_recognizer is None:
                self._preview_recognizer = self._create_preview_recognizer()
                self._set_recognizer_timing_observer(self._preview_recognizer)
            decision = self._preview_recognizer.process(
                frame,
                self._gallery,
                datetime.now(UTC),
            )
            self._preview_diagnostic_error_reported = False
            student_id = decision.decision.student_id
            confidence = decision.decision.confidence
            if decision.state != "accepted" or student_id is None or confidence is None:
                preview.update_diagnostic_candidate(None, None)
                return
            student = next(
                (item for item in bundle.students if item.student_id == student_id),
                None,
            )
            if student is None:
                preview.update_diagnostic_candidate(None, None)
                return
            # recognition-core normalizes cosine similarity to [0, 1] for its
            # decision object; restore the raw cosine value for an honest label.
            preview.update_diagnostic_candidate(
                student.full_name,
                2 * confidence - 1,
                " · ".join(student.class_names),
            )
        except Exception as exc:
            preview.update_diagnostic_candidate(None, None)
            self._last_preview_probe_at = time.monotonic() + 4.0
            if not self._preview_diagnostic_error_reported:
                log_event(
                    logger,
                    logging.WARNING,
                    "live_preview_diagnostic_unavailable",
                    exception_type=type(exc).__name__,
                )
                self._preview_diagnostic_error_reported = True
            self._preview_recognizer = None
        finally:
            if self._preview_recognizer is not None:
                self._preview_recognizer.reset()

    def _refresh_identity_gallery(self) -> None:
        preview = self.preview
        operator = preview.identity_operator() if preview is not None else None
        if operator is None or not self._camera_enabled:
            self._identity_snapshot = None
            self._identity_attempt_owner = None
            return
        if (
            self.config.recognition.min_top1_similarity is None
            or self.config.recognition.min_top1_top2_margin is None
        ):
            self._identity_snapshot = None
            if preview is not None:
                preview.update_identity_candidate("waiting_for_calibration")
            return
        owner, operator_token = operator
        snapshot = self._identity_snapshot
        now = datetime.now(UTC)
        if (
            snapshot is not None
            and snapshot[0] == owner
            and (snapshot[1].expires_at - now).total_seconds() > 5.0
        ):
            return
        if (
            self._identity_attempt_owner == owner
            and time.monotonic() - self._identity_attempt_at < 5.0
        ):
            return
        self._identity_attempt_owner = owner
        self._identity_attempt_at = time.monotonic()
        self._identity_snapshot = None
        fetch = getattr(self.api, "fetch_identity_preview_gallery", None)
        if not callable(fetch):
            if preview is not None:
                preview.update_identity_candidate("unavailable")
            return
        try:
            bundle = parse_preview_gallery(
                fetch(operator_token),
                device_id=self.device_id,
                model_name=SFaceModel.model_name,
                model_version=self.config.models.version,
                max_offline_seconds=30.0,
            )
            if preview is not None and preview.identity_operator() == operator:
                self._identity_snapshot = (owner, bundle, bundle.gallery())
                preview.update_identity_candidate(
                    "checking" if bundle.students else "empty_gallery"
                )
        except (ApiCallError, CacheSchemaError, ValueError) as exc:
            if preview is not None:
                preview.update_identity_candidate("unavailable")
                if isinstance(exc, ApiCallError) and exc.status_code in {401, 403}:
                    preview._close_session(owner)
            log_event(
                logger,
                logging.WARNING,
                "identity_preview_gallery_unavailable",
                exception_type=type(exc).__name__,
            )

    def _create_identity_recognizer(self) -> FrameRecognizer:
        from presensi_edge_agent.recognition import LocalRecognizer, build_pipeline

        # Use the actual calibrated thresholds and multi-frame consensus.
        # Preview runs at a lower rate and samples each frame presented to it.
        settings = replace(self.config.recognition, sample_every_n_frames=1)
        config = replace(self.config, recognition=settings)
        return LocalRecognizer(
            build_pipeline(config), self.device_id, diagnostic_only=True
        )

    def _process_identity_frame(
        self,
        frame: object,
        *,
        captured_at: datetime | None = None,
        camera_generation: int | None = None,
    ) -> None:
        preview = self.preview
        if preview is None:
            return
        operator = preview.identity_operator()
        if operator is None or not self._camera_generation_is_current(
            camera_generation
        ):
            self._identity_recognizer = None
            self._identity_recognizer_key = None
            return
        if preview.calibration_request() is not None:
            preview.update_identity_candidate("paused_for_calibration")
            self._identity_recognizer = None
            self._identity_recognizer_key = None
            return
        if (
            self.config.recognition.min_top1_similarity is None
            or self.config.recognition.min_top1_top2_margin is None
        ):
            preview.update_identity_candidate("waiting_for_calibration")
            return
        snapshot = self._identity_snapshot
        if (
            snapshot is None
            or snapshot[0] != operator[0]
            or snapshot[1].expires_at <= datetime.now(UTC)
        ):
            preview.update_identity_candidate("loading_gallery")
            return
        _, bundle, gallery = snapshot
        if not gallery:
            preview.update_identity_candidate("empty_gallery")
            return
        now = time.monotonic()
        if now - self._last_identity_probe_at < 0.25:
            return
        self._last_identity_probe_at = now
        policy_epoch = self._decision_policy_epoch
        config = self.config
        key = (bundle.generated_at, id(config), self._camera_generation)
        try:
            if (
                self._identity_recognizer is None
                or self._identity_recognizer_key != key
            ):
                self._identity_recognizer = self._create_identity_recognizer()
                self._identity_recognizer_key = key
            decision = self._identity_recognizer.process(
                frame, gallery, captured_at or datetime.now(UTC)
            )
            if (
                self._identity_snapshot is not snapshot
                or preview.identity_operator() != operator
                or bundle.expires_at <= datetime.now(UTC)
                or self.config is not config
                or self._decision_policy_epoch != policy_epoch
                or not self._camera_generation_is_current(camera_generation)
                or preview.calibration_request() is not None
            ):
                return
            matched = next(
                (
                    student
                    for student in bundle.students
                    if student.student_id == decision.decision.student_id
                ),
                None,
            )
            if (
                decision.state == "accepted"
                and decision.decision.outcome == "matched"
                and matched is not None
            ):
                preview.update_identity_candidate(
                    "matched",
                    display_name=matched.full_name,
                    student_number=matched.student_number,
                    class_names=matched.class_names,
                )
            else:
                preview.update_identity_candidate(
                    "checking" if decision.state == "collecting" else "no_match"
                )
        except Exception as exc:
            self._identity_recognizer = None
            self._identity_recognizer_key = None
            self._last_identity_probe_at = time.monotonic() + 4.0
            preview.update_identity_candidate("unavailable")
            log_event(
                logger,
                logging.WARNING,
                "identity_preview_inference_unavailable",
                exception_type=type(exc).__name__,
            )

    def _create_preview_recognizer(self) -> FrameRecognizer:
        """Use one quality-checked frame for a non-attendance camera preview."""
        if self.config.device_id is None:
            raise ValueError("device_id is required for live preview diagnostics.")
        from presensi_edge_agent.recognition import LocalRecognizer, build_pipeline

        diagnostic_recognition = replace(
            self.config.recognition,
            min_top1_similarity=-1.0,
            min_top1_top2_margin=0.0,
            minimum_agreeing_frames=1,
            sample_every_n_frames=1,
            best_frame_count=1,
            max_history_frames=1,
        )
        diagnostic_config = replace(self.config, recognition=diagnostic_recognition)
        return LocalRecognizer(
            build_pipeline(diagnostic_config), self.device_id, diagnostic_only=True
        )

    def _process_calibration_frame(
        self, frame: object, *, camera_generation: int | None = None
    ) -> None:
        preview = self.preview
        if preview is None:
            return
        with self._frame_condition:
            if not self._camera_generation_is_current(camera_generation):
                return
            generation = self._camera_generation
        try:
            if self._calibration_recognizer is None:
                self._calibration_recognizer = self._create_calibration_recognizer()
                self._set_recognizer_timing_observer(self._calibration_recognizer)
            decision = self._calibration_recognizer.process(
                frame,
                self._gallery,
                datetime.now(UTC),
            )
        except Exception:
            self._calibration_recognizer = None
            with self._frame_condition:
                if not self._camera_generation_is_current(generation):
                    return
                preview.fail_calibration_sample("calibration_error")
            log_event(logger, logging.ERROR, "local_calibration_probe_failed")
            return
        if decision.state == "collecting":
            return
        try:
            # A pause/reconnect may have cancelled the old request and
            # the operator may already have started a new sample.
            with self._frame_condition:
                if not self._camera_generation_is_current(generation):
                    return
                request = preview.calibration_request()
                if request is None:
                    return
                if decision.state != "accepted" or decision.decision.student_id is None:
                    preview.fail_calibration_sample(
                        decision.decision.reason_code
                        or (
                            "no_candidate"
                            if decision.state == "rejected"
                            else "liveness_inconclusive"
                            if decision.state == "retry_frontal"
                            else "try_again"
                        )
                    )
                    return
                confidence = decision.decision.confidence
                margin = decision.decision.margin
                if confidence is None or margin is None:
                    preview.fail_calibration_sample("invalid_score")
                    return
                phase = request["phase"]
                expected_student_id = request["student_id"]
                expected_identity_match = (
                    str(decision.decision.student_id) == expected_student_id
                    if phase == "genuine"
                    else None
                )
                preview.complete_calibration_sample(
                    top1_similarity=2 * confidence - 1,
                    top1_top2_margin=2 * margin,
                    expected_identity_match=expected_identity_match,
                )
        finally:
            if self._calibration_recognizer is not None:
                self._calibration_recognizer.reset()

    def _create_calibration_recognizer(self) -> FrameRecognizer:
        """Build an ephemeral permissive probe; it never submits attendance events."""
        if self.config.device_id is None:
            raise ValueError("device_id is required for local calibration.")
        from presensi_edge_agent.recognition import LocalRecognizer, build_pipeline

        diagnostic_recognition = replace(
            self.config.recognition,
            min_top1_similarity=-1.0,
            min_top1_top2_margin=0.0,
        )
        diagnostic_config = replace(self.config, recognition=diagnostic_recognition)
        return LocalRecognizer(
            build_pipeline(diagnostic_config), self.device_id, diagnostic_only=True
        )

    def _sync_worker(self) -> None:
        next_heartbeat = 0.0
        next_cache_refresh = 0.0
        next_configuration_refresh = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            try:
                if now >= next_heartbeat:
                    self._send_heartbeat()
                    next_heartbeat = now + self.config.api.heartbeat_interval_seconds
                # Let a request already in flight finish, but do not start a
                # different phase when shutdown was requested during it.
                if self.stop_event.is_set():
                    break
                if now >= next_cache_refresh:
                    refreshed = self._refresh_cache()
                    retry_delay = self.config.api.cache_refresh_seconds
                    if not refreshed:
                        retry_delay = max(retry_delay, 30.0)
                    next_cache_refresh = now + retry_delay
                if self.stop_event.is_set():
                    break
                if now >= next_configuration_refresh:
                    self._sync_managed_configuration()
                    next_configuration_refresh = (
                        now
                        + managed_configuration_poll_interval(
                            self.config.api.heartbeat_interval_seconds
                        )
                    )
                if self.stop_event.is_set():
                    break
                self._flush_outbox(
                    next_control_poll_at=min(
                        next_heartbeat, next_cache_refresh, next_configuration_refresh
                    )
                )
                if not self.stop_event.is_set():
                    self._refresh_identity_gallery()
            except Exception as exc:
                log_event(
                    logger,
                    logging.ERROR,
                    "edge_sync_cycle_failed",
                    exception_type=type(exc).__name__,
                )
            self.stop_event.wait(1.0)

    def _sync_managed_configuration(self) -> None:
        fetch = getattr(self.api, "fetch_runtime_configuration", None)
        report = getattr(self.api, "report_runtime_configuration", None)
        if not callable(fetch) or not callable(report):
            return
        attempted_revision = self.config.runtime_config_revision
        try:
            payload = fetch()
            camera_enabled = payload.get("camera_enabled", self._camera_enabled)
            if not isinstance(camera_enabled, bool):
                raise ValueError("invalid_camera_enabled")
            self._set_camera_enabled(camera_enabled)
            revision = payload.get("revision")
            settings = payload.get("settings")
            if type(revision) is not int or revision < 0:
                raise ValueError("invalid_revision")
            attempted_revision = revision
            if revision == 0:
                return
            if revision < self.config.runtime_config_revision:
                raise ValueError("revision_rollback")
            if revision != self.config.runtime_config_revision:
                updated_config = apply_managed_configuration(
                    self.config, revision=revision, settings=settings
                )
                if not isinstance(settings, dict):
                    raise ValueError("invalid_settings")

                def persist_revision() -> None:
                    persist_managed_configuration(
                        self.config, revision=revision, settings=settings
                    )

                if updated_config.mode == "AI_EDGE":
                    apply_recognition = getattr(
                        self.recognizer, "apply_configuration", None
                    )
                    if not callable(apply_recognition):
                        raise ValueError("recognition_reconfigure_unavailable")

                    def begin_policy_publish() -> None:
                        persist_revision()
                        # Finish disk I/O before invalidating an in-flight
                        # decision. Do not hold the frame lock while taking
                        # the recognizer lock.
                        with self._frame_condition:
                            self._decision_policy_epoch += 1

                    try:
                        apply_recognition(
                            updated_config, before_publish=begin_policy_publish
                        )
                        self.recognizer.reset()
                        with self._frame_condition:
                            self.config = updated_config
                            self._last_decision = None
                            self._queue_full_retry = None
                    finally:
                        with self._frame_condition:
                            if self._decision_policy_epoch % 2:
                                self._decision_policy_epoch += 1
                else:
                    persist_revision()
                    self.config = updated_config
                if self._preview_recognizer is not None:
                    self._preview_recognizer.reset()
                    self._preview_recognizer = None
                if self._calibration_recognizer is not None:
                    self._calibration_recognizer.reset()
                    self._calibration_recognizer = None
                self._last_preview_probe_at = 0.0
                self._preview_diagnostic_error_reported = False
                if self.preview is not None:
                    self.preview.update_diagnostic_candidate(None, None)
                self._camera_frame_inspector = None
                self._camera_inspector_attempted = False
            report(revision=revision, status="applied")
            log_event(
                logger,
                logging.INFO,
                "runtime_configuration_applied",
                config_revision=revision,
            )
        except ApiCallError as exc:
            log_event(
                logger,
                logging.WARNING,
                "runtime_configuration_fetch_failed",
                status_code=exc.status_code,
                retryable=exc.retryable,
            )
        except Exception as exc:
            error_code = (
                str(exc)
                if isinstance(exc, ValueError) and str(exc).replace("_", "").isalnum()
                else "configuration_apply_failed"
            )[:64]
            try:
                if callable(report) and attempted_revision > 0:
                    report(
                        revision=attempted_revision,
                        status="error",
                        error_code=error_code,
                    )
            except ApiCallError:
                pass
            log_event(
                logger,
                logging.ERROR,
                "runtime_configuration_apply_failed",
                error_code=error_code,
            )

    def _send_heartbeat(self) -> None:
        try:
            self.api.heartbeat()
        except ApiCallError as exc:
            log_event(
                logger,
                logging.WARNING,
                "device_heartbeat_failed",
                status_code=exc.status_code,
                retryable=exc.retryable,
            )
            return
        log_event(logger, logging.DEBUG, "device_heartbeat_sent")

    def _refresh_cache(self) -> bool:
        try:
            try:
                payload = self.cache_fetch()
            except GalleryNotModified:
                # The server confirmed the gallery is unchanged and the
                # session is still active. Keep the snapshot, but renew its
                # offline lease from this successful contact (bounded by the
                # session end) rather than by the older content-version time.
                if self.cache.refresh_freshness(
                    max_offline_seconds=self.config.api.cache_max_offline_seconds
                ):
                    log_event(logger, logging.DEBUG, "session_cache_not_modified")
                    return True
                # The lease expired during the conditional GET. The cache
                # now has no version hint, so one retry requests a full roster.
                # A second 304 is a failed refresh, not an invitation to loop.
                payload = self.cache_fetch()
            bundle = parse_session_cache(
                payload,
                device_id=self.device_id,
                model_name=SFaceModel.model_name,
                model_version=self.config.models.version,
                max_offline_seconds=self.config.api.cache_max_offline_seconds,
            )
        except ApiCallError as exc:
            if exc.status_code in {404, 409}:
                self.cache.clear()
                if exc.status_code == 409:
                    self.preview_cache.clear()
                    return True
                return self._refresh_preview_gallery()
            log_event(
                logger,
                logging.WARNING,
                "session_cache_refresh_failed",
                status_code=exc.status_code,
                retryable=exc.retryable,
            )
            return False
        except CacheSchemaError as exc:
            log_event(
                logger,
                logging.WARNING,
                "session_cache_rejected",
                reason=str(exc),
            )
            return False
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "session_cache_refresh_failed",
                exception_type=type(exc).__name__,
            )
            return False
        self.cache.replace(bundle)
        self.preview_cache.clear()
        log_event(
            logger,
            logging.DEBUG,
            "session_cache_refreshed",
            cached_student_count=len(bundle.students),
            cached_template_count=sum(
                len(student.templates) for student in bundle.students
            ),
        )
        return True

    def _refresh_preview_gallery(self) -> bool:
        # Preview gallery has no conditional 304 path and generated_at is
        # now() per request: refetching every cache poll wastes bandwidth and
        # CPU. Reuse the cached bundle while it is still valid.
        if self.preview_cache.current() is not None:
            return True
        fetch = getattr(self.api, "fetch_preview_gallery", None)
        if not callable(fetch):
            self.preview_cache.clear()
            return False
        try:
            payload = fetch()
            bundle = parse_preview_gallery(
                payload,
                device_id=self.device_id,
                model_name=SFaceModel.model_name,
                model_version=self.config.models.version,
                max_offline_seconds=self.config.api.cache_max_offline_seconds,
            )
        except ApiCallError as exc:
            if exc.status_code in {404, 409}:
                self.preview_cache.clear()
                return True
            log_event(
                logger,
                logging.WARNING,
                "preview_gallery_refresh_failed",
                status_code=exc.status_code,
                retryable=exc.retryable,
            )
            return False
        except CacheSchemaError as exc:
            log_event(
                logger,
                logging.WARNING,
                "preview_gallery_rejected",
                reason=str(exc),
            )
            self.preview_cache.clear()
            return False
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "preview_gallery_refresh_failed",
                exception_type=type(exc).__name__,
            )
            return False
        self.preview_cache.replace(bundle)
        return True

    def _flush_outbox(self, *, next_control_poll_at: float | None = None) -> None:
        for index, queued_event in enumerate(self.outbox.due(limit=50)):
            if self.stop_event.is_set():
                break
            if (
                index > 0
                and next_control_poll_at is not None
                and time.monotonic() >= next_control_poll_at
            ):
                # Slow replay must not starve heartbeat, roster, or camera
                # controls. Always give one due FIFO event a turn per cycle,
                # even if the preceding control requests ran over budget.
                break
            delivery_started = time.perf_counter_ns()
            try:
                response = self.api.submit_recognition_event(queued_event.payload)
            except ApiCallError as exc:
                if self.performance is not None:
                    self.performance.observe(
                        "event_delivery_ms",
                        (time.perf_counter_ns() - delivery_started) / 1_000_000,
                    )
                    self.performance.increment("event_failed")
                if exc.retry_outbox(queued_event.last_error_status):
                    self.outbox.retry(
                        queued_event.event_id,
                        max_delay_seconds=self.config.runtime.max_retry_seconds,
                        status_code=exc.status_code,
                        retry_after_seconds=exc.retry_after_seconds,
                    )
                    log_event(
                        logger,
                        logging.WARNING,
                        "recognition_event_delivery_retry",
                        status_code=exc.status_code,
                        attempt=queued_event.attempts + 1,
                        acknowledgement_uncertain=exc.acknowledgement_uncertain,
                    )
                    break
                previous_status = queued_event.last_error_status
                confirmation_unavailable = exc.acknowledgement_uncertain or (
                    previous_status is not None and 100 <= previous_status < 400
                )
                self.outbox.dead_letter(
                    queued_event.event_id,
                    status_code=exc.status_code,
                )
                self._update_preview_attendance_result(
                    queued_event.payload,
                    None,
                    delivery_failure=(
                        "confirmation_unavailable"
                        if confirmation_unavailable
                        else "delivery_failed"
                    ),
                )
                log_event(
                    logger,
                    logging.ERROR,
                    "recognition_event_dead_lettered",
                    status_code=exc.status_code,
                    acknowledgement_uncertain=confirmation_unavailable,
                )
            else:
                if self.performance is not None:
                    self.performance.observe(
                        "event_delivery_ms",
                        (time.perf_counter_ns() - delivery_started) / 1_000_000,
                    )
                    self.performance.increment("event_delivered")
                self._update_preview_attendance_result(
                    queued_event.payload,
                    response,
                )
                self.outbox.acknowledge(queued_event.event_id)
                log_event(logger, logging.INFO, "recognition_event_delivered")

    def _update_preview_attendance_result(
        self,
        payload: dict[str, object],
        response: object,
        *,
        delivery_failure: Literal["confirmation_unavailable", "delivery_failed"]
        | None = None,
    ) -> None:
        preview = self.preview
        if preview is None:
            return
        # The sync worker can finish an old event after the agent has moved to
        # another session, or after Core has cleared the cache but before the
        # next inference frame notices. Still drain and audit the original
        # event; only publish live feedback owned by the current session.
        with self._preview_attendance_lock:
            bundle = self.cache.current()
            if (
                bundle is None
                or bundle.session_id is None
                or bundle.session_id != self._active_session_id
                or payload.get("session_id") != str(bundle.session_id)
            ):
                return
            if delivery_failure is not None:
                if payload.get("outcome") != "matched":
                    return  # Background diagnostic events are not attendance attempts.
                display_name, class_name = self._preview_student_identity(
                    payload.get("student_id")
                )
                preview.update_attendance_result(
                    delivery_failure,
                    display_name=display_name,
                    class_name=class_name,
                )
                return
            if isinstance(response, dict):
                self._apply_preview_attendance_response(preview, payload, response)

    def _apply_preview_attendance_response(
        self,
        preview: LocalCameraPreview,
        payload: dict[str, object],
        response: dict[str, object],
    ) -> None:
        decision = response.get("decision")
        if decision == "attendance_recorded":
            attendance = response.get("attendance")
            status = attendance.get("status") if isinstance(attendance, dict) else None
            student_id = (
                attendance.get("student_id") if isinstance(attendance, dict) else None
            )
            bundle = self._active_bundle
            display_name = None
            class_name = None
            if (
                status in {"present", "late"}
                and isinstance(student_id, str)
                and bundle is not None
                and bundle.session_id == self._active_session_id
            ):
                matched_student = next(
                    (
                        student
                        for student in bundle.students
                        if str(student.student_id) == student_id
                    ),
                    None,
                )
                if matched_student is not None:
                    display_name = matched_student.full_name
                    class_name = " · ".join(matched_student.class_names)
            preview.update_attendance_result(
                "recorded",
                status if status in {"present", "late"} else None,
                display_name,
                class_name,
            )
        elif decision == "no_attendance":
            if response.get("reason") == "attendance_already_recorded":
                display_name, class_name = self._preview_student_identity(
                    payload.get("student_id")
                )
                preview.update_attendance_result(
                    "already_recorded",
                    display_name=display_name,
                    class_name=class_name,
                )
            elif response.get("outcome") == "matched":
                preview.update_attendance_result("not_recorded")

    def _preview_student_identity(
        self, student_id: object
    ) -> tuple[str | None, str | None]:
        bundle = self._active_bundle
        if bundle is None or not isinstance(student_id, str):
            return None, None
        student = next(
            (item for item in bundle.students if str(item.student_id) == student_id),
            None,
        )
        if student is None:
            return None, None
        class_name = " · ".join(student.class_names) or None
        return student.full_name, class_name
