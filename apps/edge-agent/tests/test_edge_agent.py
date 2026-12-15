from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest

from presensi_edge_agent import camera as camera_module
from presensi_edge_agent import cli as cli_module
from presensi_edge_agent.api import (
    ApiCallError,
    ApiHealth,
    CoreApiClient,
    _retry_after_seconds,
)
from presensi_edge_agent.cache import (
    ActiveSessionCache,
    CachedStudent,
    CacheSchemaError,
    SessionCacheBundle,
    parse_preview_gallery,
    parse_session_cache,
)
from presensi_edge_agent.config import (
    ApiSettings,
    CameraSettings,
    EdgeConfig,
    EdgeConfigError,
    LivenessSettings,
    ModelSettings,
    QualitySettings,
    RecognitionSettings,
    RuntimeSettings,
    load_config,
    managed_configuration_poll_interval,
)
from presensi_edge_agent.events import _api_score, event_payload
from presensi_edge_agent.logging import JsonLogFormatter
from presensi_edge_agent.managed_config import apply_managed_configuration
from presensi_edge_agent.outbox import (
    EventOutbox,
    OutboxEventConflict,
    OutboxFullError,
)
from presensi_edge_agent.recognition import LocalRecognizer
from presensi_edge_agent.service import EdgeService
from recognition_core.domain import (
    FaceEmbedding,
    GalleryEntry,
    RecognitionDecision,
    TrackDecision,
)

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE_CONFIG = ROOT / "apps" / "edge-agent" / "config" / "edge-agent.example.yaml"
DEVICE_ID = UUID("33000000-0000-4000-8000-000000000001")
SESSION_ID = UUID("33000000-0000-4000-8000-000000000002")
STUDENT_ID = UUID("33000000-0000-4000-8000-000000000003")
MODEL_NAME = "opencv-zoo-sface"


def test_managed_configuration_poll_interval_keeps_camera_controls_responsive() -> None:
    assert managed_configuration_poll_interval(15.0) == 5.0
    assert managed_configuration_poll_interval(3.0) == 3.0
    assert managed_configuration_poll_interval(0.5) == 1.0


MODEL_VERSION = "test-version"


def sample_bundle_payload(
    *,
    now: datetime | None = None,
    device_id: UUID = DEVICE_ID,
    model_version: str = MODEL_VERSION,
) -> dict[str, object]:
    created_at = now or datetime.now(UTC)
    return {
        "device_id": str(device_id),
        "session_id": str(SESSION_ID),
        "session_status": "active",
        "generated_at": created_at.isoformat(),
        "session_ends_at": (created_at + timedelta(hours=2)).isoformat(),
        "expires_at": (created_at + timedelta(minutes=1)).isoformat(),
        "model_name": MODEL_NAME,
        "model_version": model_version,
        "roster": [
            {
                "student_id": str(STUDENT_ID),
                "student_number": "SYN-01",
                "full_name": "Synthetic Student",
                "templates": [
                    {
                        "model_name": MODEL_NAME,
                        "model_version": model_version,
                        "normalized": True,
                        "values": [1.0, 0.0, 0.0],
                    }
                ],
            },
            {
                "student_id": "33000000-0000-4000-8000-000000000004",
                "student_number": "SYN-02",
                "full_name": "Not Enrolled",
                "templates": [],
            },
        ],
    }


def test_yaml_config_accepts_environment_overrides_without_a_secret_in_yaml() -> None:
    config = load_config(
        EXAMPLE_CONFIG,
        environ={
            "PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID),
            "PRESENSI_EDGE_CAMERA_INDEX": "2",
            "PRESENSI_EDGE_SAMPLE_EVERY_N_FRAMES": "7",
            "PRESENSI_EDGE_CACHE_MAX_OFFLINE_SECONDS": "90",
            "PRESENSI_EDGE_API_TOKEN": "test-token-is-in-environment-only",
        },
    )

    assert config.device_id == DEVICE_ID
    assert config.camera.index == 2
    assert config.camera.width == 640
    assert config.camera.height == 480
    assert config.camera.fps == 30
    assert config.recognition.sample_every_n_frames == 7
    assert config.api.cache_max_offline_seconds == 90
    assert config.recognition.min_top1_similarity is None
    assert "test-token-is-in-environment-only" not in repr(config)


def test_ai_edge_camera_fps_defaults_to_30_when_omitted(tmp_path: Path) -> None:
    config_text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert "  fps: 30\n" in config_text
    config_path = tmp_path / "edge-agent.yaml"
    config_path.write_text(config_text.replace("  fps: 30\n", "", 1), encoding="utf-8")

    config = load_config(
        config_path, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )

    assert config.camera.fps == 30


def test_runtime_config_requires_calibrated_thresholds_and_model_files(
    tmp_path: Path,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )

    with pytest.raises(EdgeConfigError, match="API_TOKEN"):
        config.require_runtime(api_token=None)
    # Provision dummy local paths so this check reaches the calibration guard.
    fake_model_path = tmp_path / "unused-model-test.onnx"
    fake_model_path.write_bytes(b"not-a-real-model")
    model_config = replace(
        config.models,
        yunet_path=fake_model_path,
        sface_path=fake_model_path,
    )
    config = replace(config, models=model_config)
    with pytest.raises(EdgeConfigError, match="thresholds"):
        config.require_runtime(api_token="injected-test-token")


def test_status_allows_safe_edge_start_while_thresholds_wait_for_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    model_path = tmp_path / "model.onnx"
    model_path.write_bytes(b"synthetic model placeholder")
    config = replace(
        config,
        models=replace(
            config.models,
            yunet_path=model_path,
            sface_path=model_path,
        ),
    )

    class FakeApi:
        def health(self) -> ApiHealth:
            return ApiHealth(reachable=True, status_code=200)

        def fetch_active_session_cache(self) -> None:
            return None

        def close(self) -> None:
            return None

    monkeypatch.setattr(cli_module, "load_cached_configuration", lambda item: item)
    monkeypatch.setattr(cli_module, "_api_client", lambda _config: FakeApi())
    monkeypatch.setattr(cli_module, "_camera_indices", lambda _config: [0])
    monkeypatch.setattr(
        cli_module, "resolve_api_token", lambda _config: "synthetic-token"
    )
    monkeypatch.setattr(cli_module, "resolve_ai_token", lambda _config: None)

    exit_code = cli_module._diagnostics(config, include_cameras=True)

    result = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert result["status"] == "waiting_for_calibration"
    assert result["runtime_ready"] is True
    assert result["recognition_ready"] is False
    assert result["selected_camera_available"] is True
    assert result["configuration_error"] is None


def test_managed_edge_defaults_can_apply_without_enabling_recognition() -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    settings: dict[str, object] = {
        "min_face_pixels": 80,
        "min_laplacian_variance": 45.0,
        "min_brightness": 25.0,
        "max_brightness": 235.0,
        "min_top1_similarity": None,
        "min_top1_top2_margin": None,
        "minimum_agreeing_frames": 3,
        "sample_every_n_frames": 5,
        "best_frame_count": 5,
        "max_history_frames": 10,
        "yunet_score_threshold": 0.9,
        "yunet_nms_threshold": 0.3,
        "calibration_reference": None,
    }

    updated = apply_managed_configuration(config, revision=1, settings=settings)
    recognizer = LocalRecognizer(None, DEVICE_ID)
    recognizer.apply_configuration(updated)

    assert updated.runtime_config_revision == 1
    assert updated.quality.min_face_pixels == 80
    assert updated.recognition.sample_every_n_frames == 5
    assert updated.recognition.min_top1_similarity is None
    assert updated.recognition.min_top1_top2_margin is None
    assert updated.recognition.yunet_score_threshold == 0.9
    assert updated.recognition.yunet_nms_threshold == 0.3
    assert recognizer.pipeline is None


def test_detection_max_width_defaults_to_640_and_accepts_env_override() -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    assert config.recognition.detection_max_width == 640

    config = load_config(
        EXAMPLE_CONFIG,
        environ={
            "PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID),
            "PRESENSI_EDGE_DETECTION_MAX_WIDTH": "640",
        },
    )
    assert config.recognition.detection_max_width == 640


def test_detection_max_width_rejects_out_of_range_values() -> None:
    for raw in ("100", "2000", "-640", "wide"):
        with pytest.raises(EdgeConfigError):
            load_config(
                EXAMPLE_CONFIG,
                environ={
                    "PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID),
                    "PRESENSI_EDGE_DETECTION_MAX_WIDTH": raw,
                },
            )


def test_downscaling_detector_maps_boxes_back_to_full_resolution() -> None:
    numpy = pytest.importorskip("numpy")
    from presensi_edge_agent.recognition import DownscalingDetector
    from recognition_core.domain import BoundingBox, FaceDetection

    seen_shapes: list[tuple[int, ...]] = []

    class FakeDetector:
        def detect(self, frame: object) -> tuple[FaceDetection, ...]:
            seen_shapes.append(tuple(int(v) for v in frame.shape[:2]))
            return (
                FaceDetection(
                    box=BoundingBox(64.0, 36.0, 128.0, 72.0),
                    confidence=0.95,
                    landmarks=((96.0, 54.0),),
                ),
            )

    detector = DownscalingDetector(FakeDetector(), max_width=640)
    frame = numpy.zeros((720, 1280, 3), dtype=numpy.uint8)
    (detection,) = detector.detect(frame)

    assert seen_shapes == [(360, 640)]
    assert detection.box.x == pytest.approx(128.0)
    assert detection.box.y == pytest.approx(72.0)
    assert detection.box.width == pytest.approx(256.0)
    assert detection.box.height == pytest.approx(144.0)
    assert detection.landmarks == ((192.0, 108.0),)
    assert detection.confidence == 0.95

    (odd,) = detector.detect(numpy.zeros((721, 1280, 3), dtype=numpy.uint8))
    assert odd.box.height == pytest.approx(72 * 721 / seen_shapes[-1][0])
    assert odd.landmarks[0][1] == pytest.approx(54 * 721 / seen_shapes[-1][0])


def test_build_pipeline_wraps_detector_when_downscale_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import presensi_edge_agent.recognition as recognition_module
    from presensi_edge_agent.recognition import DownscalingDetector

    yunet_path = tmp_path / "yunet.onnx"
    sface_path = tmp_path / "sface.onnx"
    yunet_path.write_bytes(b"fake")
    sface_path.write_bytes(b"fake")

    class FakeDetector:
        def __init__(self, *args: object, **kwargs: object) -> None: ...

        def detect(self, frame: object) -> tuple[()]:
            return ()

    class FakeModel:
        def __init__(self, *args: object, **kwargs: object) -> None: ...

    monkeypatch.setattr(recognition_module, "YuNetFaceDetector", FakeDetector)
    monkeypatch.setattr(recognition_module, "SFaceModel", FakeModel)
    config = load_config(
        EXAMPLE_CONFIG,
        environ={
            "PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID),
            "PRESENSI_EDGE_DETECTION_MAX_WIDTH": "640",
            "PRESENSI_EDGE_MIN_TOP1_SIMILARITY": "0.4",
            "PRESENSI_EDGE_MIN_TOP1_TOP2_MARGIN": "0.2",
            "PRESENSI_EDGE_YUNET_MODEL_PATH": str(yunet_path),
            "PRESENSI_EDGE_SFACE_MODEL_PATH": str(sface_path),
        },
    )
    pipeline = recognition_module.build_pipeline(config)
    assert isinstance(pipeline.detector, DownscalingDetector)

    plain = replace(
        config, recognition=replace(config.recognition, detection_max_width=0)
    )
    pipeline = recognition_module.build_pipeline(plain)
    assert isinstance(pipeline.detector, FakeDetector)


def test_downscaling_detector_passes_through_small_frames() -> None:
    numpy = pytest.importorskip("numpy")
    from presensi_edge_agent.recognition import DownscalingDetector
    from recognition_core.domain import BoundingBox, FaceDetection

    calls = 0

    class FakeDetector:
        def detect(self, frame: object) -> tuple[FaceDetection, ...]:
            nonlocal calls
            calls += 1
            assert tuple(int(v) for v in frame.shape[:2]) == (360, 640)
            return (
                FaceDetection(
                    box=BoundingBox(10.0, 10.0, 100.0, 100.0),
                    confidence=0.9,
                ),
            )

    detector = DownscalingDetector(FakeDetector(), max_width=640)
    (detection,) = detector.detect(numpy.zeros((360, 640, 3), dtype=numpy.uint8))
    assert calls == 1
    assert (detection.box.x, detection.box.width) == (10.0, 100.0)

    with pytest.raises(ValueError, match="at least 320"):
        DownscalingDetector(FakeDetector(), max_width=100)


def test_managed_edge_config_rejects_partial_or_uncalibrated_thresholds() -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    settings: dict[str, object] = {
        "min_face_pixels": 80,
        "min_laplacian_variance": 45.0,
        "min_brightness": 25.0,
        "max_brightness": 235.0,
        "min_top1_similarity": 0.7,
        "min_top1_top2_margin": None,
        "minimum_agreeing_frames": 3,
        "sample_every_n_frames": 5,
        "best_frame_count": 5,
        "max_history_frames": 10,
        "yunet_score_threshold": 0.9,
        "yunet_nms_threshold": 0.3,
        "calibration_reference": None,
    }

    with pytest.raises(EdgeConfigError, match="not usable"):
        apply_managed_configuration(config, revision=1, settings=settings)

    settings["min_top1_top2_margin"] = 0.12
    with pytest.raises(EdgeConfigError, match="not usable"):
        apply_managed_configuration(config, revision=1, settings=settings)


def test_local_calibration_sample_never_enqueues_attendance(
    tmp_path: Path,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class FakeRecognizer:
        process_calls = 0

        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            self.process_calls += 1
            raise AssertionError("Diagnostic frames must bypass live recognition.")

        def reset(self) -> None: ...

    class DiagnosticRecognizer:
        process_calls = 0
        reset_calls = 0

        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            self.process_calls += 1
            return TrackDecision(
                track_id="local-diagnostic",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched",
                    student_id=STUDENT_ID,
                    confidence=0.9,
                    margin=0.1,
                ),
                observation_count=3,
            )

        def reset(self) -> None:
            self.reset_calls += 1

    outbox = EventOutbox(tmp_path / "diagnostic-outbox.sqlite3", max_pending=10)
    normal_recognizer = FakeRecognizer()
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        normal_recognizer,  # type: ignore[arg-type]
        lambda: {},
    )
    diagnostic_recognizer = DiagnosticRecognizer()
    service._create_calibration_recognizer = lambda: diagnostic_recognizer  # type: ignore[method-assign]
    service.cache.replace(bundle)
    try:
        service._process_frame(object())
        assert service.preview is not None
        service.preview.update_status(camera_open=True, session_active=True)
        assert (
            service.preview.request_calibration_sample("genuine", str(STUDENT_ID))
            is None
        )

        service._process_frame(object())

        assert diagnostic_recognizer.process_calls == 1
        assert diagnostic_recognizer.reset_calls == 1
        assert normal_recognizer.process_calls == 0
        assert outbox.counts() == (0, 0)
        calibration = service.preview.status()["calibration"]
        assert isinstance(calibration, dict)
        assert calibration["genuine"]["sample_count"] == 1
        assert calibration["genuine"]["identity_match_count"] == 1
    finally:
        outbox.close()


def test_live_operator_preview_shows_diagnostic_candidate_without_attendance(
    tmp_path: Path,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class AttendanceRecognizer:
        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            raise AssertionError(
                "Preview diagnostics must bypass attendance recognition."
            )

        def reset(self) -> None: ...

    class DiagnosticRecognizer:
        reset_calls = 0

        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            return TrackDecision(
                track_id="local-preview",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched",
                    student_id=STUDENT_ID,
                    confidence=0.951,
                    margin=0.1,
                ),
                observation_count=1,
            )

        def reset(self) -> None:
            self.reset_calls += 1

    outbox = EventOutbox(tmp_path / "preview-outbox.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        AttendanceRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    probe = DiagnosticRecognizer()
    service._create_preview_recognizer = lambda: probe  # type: ignore[method-assign]
    service.cache.replace(bundle)
    assert service.preview is not None
    service.preview._sessions["synthetic-operator-viewer"] = time.monotonic() + 30

    try:
        service._process_frame(object())

        status = service.preview.status()
        candidate = status["diagnostic_candidate"]
        assert status["recognition_state"] == "waiting_for_calibration"
        assert isinstance(candidate, dict)
        assert candidate["display_name"] == "Synthetic Student"
        assert candidate["similarity"] == pytest.approx(0.902)
        assert probe.reset_calls == 1
        assert outbox.counts() == (0, 0)
    finally:
        outbox.close()


def test_calibrated_active_operator_preview_keeps_candidate_diagnostic_only(
    tmp_path: Path,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG,
        environ={
            "PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID),
            "PRESENSI_EDGE_MIN_TOP1_SIMILARITY": "0.65",
            "PRESENSI_EDGE_MIN_TOP1_TOP2_MARGIN": "0.2",
        },
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class AttendanceRecognizer:
        process_calls = 0

        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            self.process_calls += 1
            return TrackDecision(
                track_id="active-session",
                state="collecting",
                decision=RecognitionDecision(
                    outcome="retry", reason_code="single_identity_gallery"
                ),
                observation_count=1,
            )

        def reset(self) -> None: ...

    class DiagnosticRecognizer:
        process_calls = 0
        reset_calls = 0

        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            self.process_calls += 1
            return TrackDecision(
                track_id="operator-preview",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched",
                    student_id=STUDENT_ID,
                    confidence=0.951,
                    margin=0.1,
                ),
                observation_count=1,
            )

        def reset(self) -> None:
            self.reset_calls += 1

    outbox = EventOutbox(tmp_path / "calibrated-preview-outbox.sqlite3", max_pending=10)
    attendance = AttendanceRecognizer()
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        attendance,  # type: ignore[arg-type]
        lambda: {},
    )
    diagnostic = DiagnosticRecognizer()
    service._create_preview_recognizer = lambda: diagnostic  # type: ignore[method-assign]
    service.cache.replace(bundle)
    assert service.preview is not None
    service.preview._sessions["synthetic-operator-viewer"] = time.monotonic() + 30

    try:
        service._process_frame(object())

        status = service.preview.status()
        candidate = status["diagnostic_candidate"]
        assert status["session_active"] is True
        assert status["recognition_reason_code"] == "single_identity_gallery"
        assert isinstance(candidate, dict)
        assert candidate["display_name"] == "Synthetic Student"
        assert candidate["similarity"] == pytest.approx(0.902)
        assert attendance.process_calls == 1
        assert diagnostic.process_calls == 1
        assert diagnostic.reset_calls == 1
        assert outbox.counts() == (0, 0)
    finally:
        outbox.close()


@pytest.mark.parametrize("expire_active", [False, True])
def test_off_session_preview_identifies_candidate_without_queuing_attendance(
    tmp_path: Path,
    expire_active: bool,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    payload = sample_bundle_payload()
    raw_roster = payload["roster"]
    assert isinstance(raw_roster, list)
    for raw_student in raw_roster:
        assert isinstance(raw_student, dict)
        raw_student["class_names"] = ["Kelas Sintetis"]
    bundle = parse_preview_gallery(
        payload,
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class AttendanceRecognizer:
        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            if not expire_active or not service._active_session_id:
                raise AssertionError(
                    "Off-session preview must never run attendance logic."
                )
            return TrackDecision(
                track_id="synthetic",
                state="collecting",
                decision=RecognitionDecision(outcome="no_face"),
                observation_count=1,
            )

        def reset(self) -> None: ...

    class DiagnosticRecognizer:
        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            return TrackDecision(
                track_id="local-preview",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched",
                    student_id=STUDENT_ID,
                    confidence=0.951,
                    margin=0.1,
                ),
                observation_count=1,
            )

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "off-session-preview.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        AttendanceRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    service._create_preview_recognizer = lambda: DiagnosticRecognizer()  # type: ignore[method-assign]

    assert service.preview is not None
    service.preview._sessions["synthetic-operator-viewer"] = time.monotonic() + 30

    try:
        if expire_active:
            service.cache.replace(
                parse_session_cache(
                    payload,
                    device_id=DEVICE_ID,
                    model_name=MODEL_NAME,
                    model_version=MODEL_VERSION,
                )
            )
            service._process_frame(object())
            service.preview.update_status(camera_open=True, session_active=True)
            assert (
                service.preview.request_calibration_sample("genuine", str(STUDENT_ID))
                is None
            )
            service.preview.complete_calibration_sample(
                top1_similarity=0.8, top1_top2_margin=0.1, expected_identity_match=True
            )
            assert service.preview.request_calibration_sample("impostor", None) is None
            service.cache.clear()
        service.preview_cache.replace(bundle)
        service._process_frame(object())

        status = service.preview.status()
        candidate = status["diagnostic_candidate"]
        assert status["session_active"] is False
        assert status["recognition_state"] == "preview_only"
        calibration = status["calibration"]
        assert isinstance(calibration, dict)
        assert calibration["sample_pending"] is False
        assert calibration["students"] == []
        assert calibration["genuine"]["sample_count"] == 0
        assert service.preview.reset_calibration()
        assert isinstance(candidate, dict)
        assert candidate["display_name"] == "Synthetic Student"
        assert candidate["class_name"] == "Kelas Sintetis"
        assert outbox.counts() == (0, 0)
    finally:
        outbox.close()


def test_config_rejects_liveness_required_without_enabling_it(tmp_path: Path) -> None:
    config_path = tmp_path / "edge.yaml"
    config_path.write_text(
        "liveness:\n  enabled: false\n  required: true\n", encoding="utf-8"
    )
    with pytest.raises(EdgeConfigError, match="Required liveness"):
        load_config(config_path, environ={})


def _synthetic_core_ack(
    payload: dict[str, object], *, replayed: bool = False
) -> dict[str, object]:
    return {
        "event_id": payload["event_id"],
        "recognition_event_id": str(uuid4()),
        "outcome": payload["outcome"],
        "decision": "no_attendance",
        "reason": "recognition_not_matched",
        "attendance": None,
        "replayed": replayed,
    }


@pytest.mark.parametrize(
    ("case", "status", "server_hint", "expected_delay"),
    [
        ("recovered", 200, None, 0),
        ("quarantined", 200, None, 0),
        ("service_unavailable", 503, None, 0),
        ("rate_limited", 429, "17", 17),
        ("overloaded", 503, "9999", 60),
    ],
)
def test_outbox_requires_a_matching_ack_and_retries_fifo_across_reopen(
    tmp_path: Path,
    case: str,
    status: int,
    server_hint: str | None,
    expected_delay: int,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    path = tmp_path / "unconfirmed-ack.sqlite3"
    base_payload = {
        "event_id": str(uuid4()),
        "device_id": str(DEVICE_ID),
        "session_id": str(SESSION_ID),
        "student_id": None,
        "outcome": "no_match",
        "similarity": None,
        "confidence": None,
        "margin": None,
        "liveness_passed": None,
        "liveness_score": None,
        "occurred_at": datetime.now(UTC).isoformat(),
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
    }
    later_payload = {**base_payload, "event_id": str(uuid4())}
    requests: list[tuple[object, bytes]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append((payload["event_id"], request.content))
        if len(requests) == 1:
            if status >= 400:
                headers = {} if server_hint is None else {"Retry-After": server_hint}
                return httpx.Response(status, headers=headers)
            # Synthetic stand-in for a health or maintenance response routed
            # to the wrong endpoint. This JSON is not a recognition decision.
            return httpx.Response(200, json={"status": "ok"})
        if len(requests) == 2 and case == "quarantined":
            return httpx.Response(
                200, json={**_synthetic_core_ack(payload), "event_id": str(uuid4())}
            )
        return httpx.Response(
            200, json=_synthetic_core_ack(payload, replayed=len(requests) == 2)
        )

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical camera allowed.")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical frames allowed.")

        def close(self) -> None: ...

    class NoRecognition:
        def reset(self) -> None: ...

    with httpx.Client(
        base_url="https://api.example.test", transport=httpx.MockTransport(respond)
    ) as http:
        api = CoreApiClient(config.api, DEVICE_ID, lambda: "fixture-token", client=http)

        def flush(outbox: EventOutbox) -> None:
            service = EdgeService(
                config,
                NoCamera(),
                api,
                outbox,
                NoRecognition(),  # type: ignore[arg-type]
                dict,
            )
            service._flush_outbox()

        outbox = EventOutbox(path, max_pending=10)
        try:
            first = outbox.enqueue(base_payload)
            later = outbox.enqueue(later_payload)
            before_flush = datetime.now(UTC)
            flush(outbox)
            after_flush = datetime.now(UTC)
            assert [event_id for event_id, _ in requests] == [str(first)]
            assert outbox.counts() == (2, 0)
            assert not outbox.due()
        finally:
            outbox.close()

        recovered = EventOutbox(path, max_pending=10)
        try:
            if expected_delay:
                latest_due = after_flush + timedelta(seconds=expected_delay)
                assert not recovered.due(
                    now=before_flush + timedelta(seconds=expected_delay - 1)
                )
                assert recovered.due(now=latest_due)[0].event_id == first
            # Visit the persisted due instant without waiting on real time.
            with recovered._db:
                recovered._db.execute(
                    "UPDATE edge_event_outbox SET next_attempt_at = ? "
                    "WHERE event_id = ?",
                    (
                        (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                        str(first),
                    ),
                )
            assert recovered.due()[0].attempts == 1
            flush(recovered)
            assert [event_id for event_id, _ in requests] == [
                str(first),
                str(first),
                str(later),
            ]
            assert requests[0][1] == requests[1][1]
            if case == "quarantined":
                assert recovered.counts() == (0, 1)
                row = recovered._db.execute(
                    "SELECT status, payload_json FROM edge_event_outbox "
                    "WHERE event_id = ?",
                    (str(first),),
                ).fetchone()
                assert row is not None
                assert row["status"] == "dead_letter"
                assert json.loads(row["payload_json"]) == base_payload
            else:
                assert recovered.counts() == (0, 0)
        finally:
            recovered.close()


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (" 17 ", 17.0),
        ("Sun, 29 Nov 2026 00:00:23 GMT", 23.0),
        ("Sunday, 29-Nov-26 00:00:23 GMT", 23.0),
        ("Sun Nov 29 00:00:23 2026", 23.0),
        ("Sat, 28 Nov 2026 23:59:59 GMT", 0.0),
        ("Sun, 29 Nov 2026 00:00:23 GMT, 36", None),
        ("Sun, 39 Nov 2026 00:00:23 GMT", None),
        ("-1", None),
        ("1.5", None),
        ("1e8", None),
        ("9" * 129, None),
        ("", None),
    ],
)
def test_retry_after_parses_only_http_seconds_or_dates(
    value: str,
    seconds: float | None,
) -> None:
    assert (
        _retry_after_seconds(value, now=datetime(2026, 11, 29, tzinfo=UTC)) == seconds
    )


@pytest.mark.parametrize(
    ("status", "headers", "seconds"),
    [
        (429, [("Retry-After", "15")], 15.0),
        (503, [("Retry-After", "15")], 15.0),
        (503, [("Retry-After", "15"), ("Retry-After", "16")], None),
        (500, [("Retry-After", "15")], None),
        (408, [("Retry-After", "15")], None),
    ],
)
def test_retry_after_is_scoped_to_429_and_503_outbox_requests(
    status: int,
    headers: list[tuple[str, str]],
    seconds: float | None,
) -> None:
    config = load_config(EXAMPLE_CONFIG, environ={})
    with httpx.Client(
        base_url=config.api.base_url,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(status, headers=headers),
        ),
    ) as http:
        api = CoreApiClient(config.api, DEVICE_ID, lambda: "fixture-token", client=http)
        with pytest.raises(ApiCallError) as event_error:
            api.submit_recognition_event({"event_id": str(uuid4())})
        assert event_error.value.retryable
        assert event_error.value.retry_after_seconds == seconds
        with pytest.raises(ApiCallError) as heartbeat_error:
            api.heartbeat()
        assert heartbeat_error.value.retry_after_seconds is None


def test_core_api_client_uses_bearer_header_for_heartbeat_and_event() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/recognition-events"):
            return httpx.Response(
                200, json=_synthetic_core_ack(json.loads(request.content))
            )
        return httpx.Response(200, json={"status": "ok"})

    http = httpx.Client(
        base_url="https://api.example.test",
        transport=httpx.MockTransport(respond),
    )
    client = CoreApiClient(
        ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        DEVICE_ID,
        lambda: "short-lived-test-token",
        client=http,
    )
    client.heartbeat()
    event_id = str(uuid4())
    decision = client.submit_recognition_event(
        {"event_id": event_id, "outcome": "no_match"}
    )

    assert requests[0].url.path == f"/api/v1/devices/{DEVICE_ID}/device-heartbeat"
    assert requests[0].headers["X-Device-ID"] == str(DEVICE_ID)
    assert requests[0].headers["Authorization"] == "Bearer short-lived-test-token"
    assert requests[1].url.path == f"/api/v1/devices/{DEVICE_ID}/recognition-events"
    assert requests[1].headers["X-Device-ID"] == str(DEVICE_ID)
    assert decision["event_id"] == event_id
    assert decision["decision"] == "no_attendance"
    client.close()
    http.close()


@pytest.mark.parametrize(
    "case", ["valid", "redirect", "unknown-decision", "wrong-student"]
)
def test_submit_event_requires_expected_decision_for_matching_id(case: str) -> None:
    payload = {
        "event_id": str(uuid4()),
        "session_id": str(SESSION_ID),
        "student_id": str(STUDENT_ID),
        "outcome": "matched",
    }
    body = {
        **_synthetic_core_ack(payload, replayed=True),
        "decision": "attendance_recorded",
        "reason": None,
        "attendance": {
            "session_id": str(SESSION_ID),
            "student_id": str(STUDENT_ID) if case != "wrong-student" else str(uuid4()),
            "status": "late",
        },
    }
    if case == "unknown-decision":
        body["decision"] = "none"
    status = 302 if case == "redirect" else 200
    with httpx.Client(
        base_url="https://api.example.test",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(status, json=body)
        ),
    ) as http:
        config = load_config(EXAMPLE_CONFIG, environ={})
        client = CoreApiClient(
            config.api, DEVICE_ID, lambda: "fixture-token", client=http
        )
        if case == "valid":
            assert client.submit_recognition_event(payload) == body
        else:
            with pytest.raises(ApiCallError) as failure:
                client.submit_recognition_event(payload)
            assert failure.value.acknowledgement_uncertain is True


def test_submit_event_with_unparseable_success_body_is_uncertain() -> None:
    """A 200 with a broken body must never count as delivered."""
    for body, json_body in ((b"<html>proxy error</html>", None), (None, [1, 2])):

        def respond(
            request: httpx.Request,
            *,
            raw: bytes | None = body,
            data: object = json_body,
        ) -> httpx.Response:
            if data is not None:
                return httpx.Response(200, json=data)
            assert raw is not None
            return httpx.Response(
                200, content=raw, headers={"Content-Type": "text/html"}
            )

        http = httpx.Client(
            base_url="https://api.example.test",
            transport=httpx.MockTransport(respond),
        )
        client = CoreApiClient(
            ApiSettings(
                base_url="https://api.example.test",
                timeout_seconds=1,
                heartbeat_interval_seconds=5,
                cache_refresh_seconds=3,
                cache_path="/api/v1/devices/{device_id}/active-session-cache",
                token_file=None,
            ),
            DEVICE_ID,
            lambda: "short-lived-test-token",
            client=http,
        )
        with pytest.raises(ApiCallError) as failure:
            client.submit_recognition_event({"event_id": str(uuid4())})
        assert failure.value.status_code == 200
        assert failure.value.retryable is False
        assert failure.value.acknowledgement_uncertain is True
        assert failure.value.retry_outbox(None)
        assert not failure.value.retry_outbox(200)
        assert not failure.value.retry_outbox(302)
        client.close()
        http.close()


def test_camera_preview_skips_face_detection_without_an_active_viewer(
    tmp_path: Path,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG,
        environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)},
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class FakeRecognizer:
        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "preview-viewer.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    try:
        assert service.preview is not None
        assert service.preview.has_active_viewer() is False

        service._update_camera_diagnostics(object())

        assert service._camera_inspector_attempted is False
    finally:
        outbox.close()


def test_confirmed_attendance_feedback_shows_only_roster_verified_student_name(
    tmp_path: Path,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG,
        environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)},
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class FakeRecognizer:
        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "preview-feedback.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    service._active_session_id = SESSION_ID
    now = datetime.now(UTC)
    service._active_bundle = SessionCacheBundle(
        device_id=DEVICE_ID,
        session_id=SESSION_ID,
        session_status="active",
        generated_at=now,
        session_ends_at=now + timedelta(hours=1),
        expires_at=now + timedelta(minutes=5),
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
        students=(
            CachedStudent(
                student_id=STUDENT_ID,
                student_number="synthetic-001",
                full_name="Synthetic Adult Volunteer",
                templates=(),
            ),
        ),
    )
    try:
        assert service._active_bundle is not None
        service.cache.replace(service._active_bundle)
        service._update_preview_attendance_result(
            {"session_id": str(SESSION_ID)},
            {
                "decision": "attendance_recorded",
                "attendance": {
                    "status": "present",
                    "student_id": str(STUDENT_ID),
                },
            },
        )

        assert service.preview is not None
        status = service.preview.status()
        assert status["attendance_result"]["decision"] == "recorded"  # type: ignore[index]
        assert status["attendance_result"]["attendance_status"] == "present"  # type: ignore[index]
        assert (
            status["attendance_result"]["display_name"]  # type: ignore[index]
            == "Synthetic Adult Volunteer"
        )
        assert str(STUDENT_ID) not in json.dumps(status["attendance_result"])

        service._active_bundle = None
        service._update_preview_attendance_result(
            {"session_id": str(SESSION_ID)},
            {
                "decision": "attendance_recorded",
                "attendance": {"status": "present", "student_id": str(STUDENT_ID)},
            },
        )
        result_without_roster = service.preview.status()["attendance_result"]
        assert "display_name" not in result_without_roster  # type: ignore[operator]
    finally:
        outbox.close()


def test_core_api_client_renews_device_credential_from_protected_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PRESENSI_EDGE_API_TOKEN", raising=False)
    token_file = tmp_path / "device.token"
    token_file.write_text("old-device-token\n", encoding="utf-8")
    requests: list[httpx.Request] = []
    renewed_expiry = datetime.now(UTC) + timedelta(days=90)

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/device-heartbeat"):
            return httpx.Response(
                200,
                json={
                    "device_id": str(DEVICE_ID),
                    "last_seen_at": datetime.now(UTC).isoformat(),
                    "credential_expires_at": (
                        datetime.now(UTC) + timedelta(days=1)
                    ).isoformat(),
                },
            )
        assert request.url.path.endswith("/credentials/renew")
        return httpx.Response(
            200,
            json={
                "device_id": str(DEVICE_ID),
                "token": "new-device-token",
                "expires_at": renewed_expiry.isoformat(),
            },
        )

    http = httpx.Client(
        base_url="https://api.example.test", transport=httpx.MockTransport(respond)
    )
    client = CoreApiClient(
        ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=token_file,
        ),
        DEVICE_ID,
        lambda: token_file.read_text(encoding="utf-8").strip(),
        client=http,
    )

    client.heartbeat()

    assert len(requests) == 2
    assert requests[0].headers["Authorization"] == "Bearer old-device-token"
    assert requests[1].url.path == f"/api/v1/devices/{DEVICE_ID}/credentials/renew"
    assert token_file.read_text(encoding="utf-8") == "new-device-token\n"
    client.close()
    http.close()


@pytest.mark.parametrize(
    ("status", "kind", "healthy"),
    [
        (200, "core", True),
        (200, "not_core", False),
        (200, "html", False),
        (200, "wrong_type", False),
        (200, "bad_json", False),
        (302, "core", False),
        (503, "core", False),
    ],
)
def test_core_health_requires_versioned_json_contract_without_credentials(
    status: int,
    kind: str,
    healthy: bool,
) -> None:
    config = load_config(EXAMPLE_CONFIG, environ={})
    requests: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if kind == "html":
            return httpx.Response(
                status,
                content=b"<html>SPA fallback</html>",
                headers={"Content-Type": "text/html"},
            )
        if kind == "wrong_type" or kind == "bad_json":
            return httpx.Response(
                status,
                content=b'{"status":"ok"}' if kind == "wrong_type" else b"{?",
                headers={
                    "Content-Type": "text/plain"
                    if kind == "wrong_type"
                    else "application/json"
                },
            )
        return httpx.Response(
            status,
            json={"status": "ok" if kind == "core" else "starting"},
            headers={"Location": "/auth/login"} if status == 302 else {},
        )

    with httpx.Client(
        base_url=config.api.base_url,
        transport=httpx.MockTransport(serve),
        follow_redirects=False,
    ) as http:
        client = CoreApiClient(
            config.api, DEVICE_ID, lambda: "fixture-token", client=http
        )
        assert client.health() == ApiHealth(reachable=healthy, status_code=status)
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/api/v1/health"
    assert "Authorization" not in requests[0].headers
    assert "X-Device-ID" not in requests[0].headers


def test_api_5xx_is_retryable_and_does_not_include_response_body() -> None:
    http = httpx.Client(
        base_url="https://api.example.test",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, text="private response detail")
        ),
    )
    client = CoreApiClient(
        ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        DEVICE_ID,
        lambda: "test-token",
        client=http,
    )

    with pytest.raises(ApiCallError) as failure:
        client.heartbeat()

    assert failure.value.retryable is True
    assert failure.value.status_code == 503
    assert "private response detail" not in str(failure.value)
    client.close()
    http.close()


@pytest.mark.parametrize("status_code", [401, 403])
def test_api_auth_rejection_is_not_retryable(status_code: int) -> None:
    http = httpx.Client(
        base_url="https://api.example.test",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(status_code, text="credential rejected")
        ),
    )
    client = CoreApiClient(
        ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        DEVICE_ID,
        lambda: "test-token",
        client=http,
    )

    with pytest.raises(ApiCallError) as failure:
        client.heartbeat()

    assert failure.value.retryable is False
    assert failure.value.status_code == status_code
    client.close()
    http.close()


def test_cache_accepts_manual_override_as_running_session() -> None:
    payload = sample_bundle_payload()
    payload["session_status"] = "manual_override"
    bundle = parse_session_cache(
        payload,
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    assert bundle.session_status == "manual_override"
    assert len(bundle.students) == 2


def test_cache_parses_memory_only_gallery_and_keeps_unenrolled_roster() -> None:
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    cache = ActiveSessionCache()
    cache.replace(bundle)

    assert bundle.session_starts_at is None  # Legacy Core without the field.
    assert len(bundle.students) == 2
    assert len(bundle.gallery()) == 1
    assert len(bundle.gallery()[0].embedding.values) == 3
    assert cache.current() == bundle
    assert "1.0" not in repr(bundle)


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("device_id", str(uuid4()), "different device"),
        ("session_status", "closed", "not active"),
        ("generated_at", "not-a-date", "generated_at"),
        ("session_starts_at", "2026-01-01T20:10:00", "session_starts_at"),
        ("session_starts_at", "2100-01-01T20:10:00Z", "invalid timestamp"),
    ],
)
def test_cache_rejects_invalid_session_scope_and_timestamps(
    key: str, value: str, expected: str
) -> None:
    payload = sample_bundle_payload()
    payload[key] = value

    with pytest.raises(CacheSchemaError, match=expected):
        parse_session_cache(
            payload,
            device_id=DEVICE_ID,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )


def test_cache_expiry_is_capped_by_session_end_and_local_offline_policy() -> None:
    now = datetime.now(UTC)
    payload = sample_bundle_payload(now=now)
    session_end = now + timedelta(minutes=2)
    payload["expires_at"] = (now + timedelta(hours=1)).isoformat()
    payload["session_ends_at"] = session_end.isoformat()
    bundle = parse_session_cache(
        payload,
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
        max_offline_seconds=300,
        now=now,
    )
    assert bundle.expires_at == session_end

    cache = ActiveSessionCache()
    cache.replace(bundle)
    assert cache.current(now=session_end) is None

    unchanged_version_payload = sample_bundle_payload(now=now - timedelta(minutes=6))
    unchanged_version_payload["expires_at"] = (now + timedelta(hours=1)).isoformat()
    unchanged_version_payload["session_ends_at"] = (
        now + timedelta(hours=1)
    ).isoformat()
    unchanged_version = parse_session_cache(
        unchanged_version_payload,
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
        max_offline_seconds=300,
        now=now,
    )
    assert unchanged_version.generated_at == now - timedelta(minutes=6)
    assert unchanged_version.expires_at == now + timedelta(seconds=300)


def test_expired_cache_prevents_service_from_running_another_decision(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    bundle = parse_session_cache(
        sample_bundle_payload(now=now),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    expired_bundle = replace(bundle, expires_at=now - timedelta(seconds=1))
    config = EdgeConfig(
        config_path=tmp_path / "edge.yaml",
        device_id=DEVICE_ID,
        api=ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        camera=CameraSettings(0, 1920, 1080, 30, "auto", 4, 1),
        models=ModelSettings(None, None, MODEL_VERSION, None, None),
        quality=QualitySettings(80, 45, 25, 235),
        recognition=RecognitionSettings(None, None, 3, 5, 5, 10, 3),
        liveness=LivenessSettings(False, False, None),
        runtime=RuntimeSettings(tmp_path / "expired.sqlite3", 10, 1, "INFO"),
    )

    class NeverCalledApi:
        def heartbeat(self) -> None: ...

        def submit_recognition_event(self, _payload: dict[str, object]) -> None: ...

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class CountingRecognizer:
        calls = 0

        def process(
            self,
            _frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            self.calls += 1
            raise AssertionError("Expired cache must not reach recognition.")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "expired.sqlite3", max_pending=10)
    recognizer = CountingRecognizer()
    service = EdgeService(
        config,
        FakeCamera(),
        NeverCalledApi(),  # type: ignore[arg-type]
        outbox,
        recognizer,  # type: ignore[arg-type]
        lambda: {},
    )
    service.cache.replace(expired_bundle)
    service._active_session_id = bundle.session_id
    service._active_bundle = bundle
    service._gallery = bundle.gallery()

    service._process_frame(object())

    assert recognizer.calls == 0
    assert service.cache.current() is None
    assert service._active_session_id is None
    assert service._gallery == ()
    assert outbox.counts() == (0, 0)
    outbox.close()


def test_outbox_due_returns_nothing_while_head_event_backs_off(
    tmp_path: Path,
) -> None:
    """A backing-off head event must not cost payload parsing on every poll.

    The cheap head check returns early while preserving strict FIFO: events
    behind the head are never skipped ahead of it.
    """
    outbox = EventOutbox(tmp_path / "head-blocked.sqlite3", max_pending=10)
    first = outbox.enqueue(
        {
            "event_id": str(uuid4()),
            "device_id": str(DEVICE_ID),
            "session_id": str(SESSION_ID),
            "student_id": str(STUDENT_ID),
            "outcome": "matched",
            "similarity": 0.9,
            "confidence": 0.9,
            "margin": 0.4,
            "liveness_passed": None,
            "liveness_score": None,
            "occurred_at": datetime.now(UTC).isoformat(),
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
        }
    )
    outbox.enqueue(
        {
            "event_id": str(uuid4()),
            "device_id": str(DEVICE_ID),
            "session_id": str(SESSION_ID),
            "student_id": str(STUDENT_ID),
            "outcome": "ambiguous",
            "similarity": None,
            "confidence": None,
            "margin": None,
            "liveness_passed": None,
            "liveness_score": None,
            "occurred_at": datetime.now(UTC).isoformat(),
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
        }
    )
    outbox.retry(first, max_delay_seconds=3600, status_code=503)
    assert outbox.due() == []
    outbox.close()


def test_outbox_retry_applies_jitter_within_bounded_range(tmp_path: Path) -> None:
    """Retry backoff must spread load instead of retrying in lockstep.

    After a shared API outage, deterministic 2**attempts delays make every
    device retry on the same tick. Jitter keeps the delay within
    [0.8, 1.0] of the exponential base (capped by max_delay_seconds).
    """
    outbox = EventOutbox(tmp_path / "jitter.sqlite3", max_pending=10)
    event_id = outbox.enqueue(
        {
            "event_id": str(uuid4()),
            "device_id": str(DEVICE_ID),
            "session_id": str(SESSION_ID),
            "student_id": str(STUDENT_ID),
            "outcome": "matched",
            "similarity": 0.9,
            "confidence": 0.9,
            "margin": 0.4,
            "liveness_passed": None,
            "liveness_score": None,
            "occurred_at": datetime.now(UTC).isoformat(),
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
        }
    )
    before = datetime.now(UTC)
    outbox.retry(event_id, max_delay_seconds=3600, status_code=503)
    after = datetime.now(UTC)
    row = outbox._db.execute(
        "SELECT next_attempt_at FROM edge_event_outbox WHERE event_id = ?",
        (str(event_id),),
    ).fetchone()
    scheduled = datetime.fromisoformat(str(row["next_attempt_at"]))
    delay = (scheduled - before).total_seconds()
    # Base delay for the first attempt is 2**0 = 1s; jitter band [0.8, 1.2].
    assert 0.75 <= delay <= (after - before).total_seconds() + 1.25
    outbox.close()


def test_outbox_keeps_idempotent_event_payloads_across_retry(tmp_path: Path) -> None:
    outbox = EventOutbox(tmp_path / "events.sqlite3", max_pending=2)
    payload = event_payload(
        TrackDecision(
            track_id="test-camera",
            state="accepted",
            decision=RecognitionDecision(
                outcome="matched",
                student_id=STUDENT_ID,
                confidence=0.95,
                margin=0.4,
            ),
            observation_count=3,
        ),
        device_id=DEVICE_ID,
        session_id=SESSION_ID,
        occurred_at=datetime.now(UTC),
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
        liveness_required=False,
        liveness_enabled=False,
        min_live_score=None,
    )
    event_id = outbox.enqueue(payload)
    assert outbox.enqueue(payload) == event_id
    assert outbox.counts() == (1, 0)
    queued = outbox.due()[0]
    assert queued.event_id == event_id
    assert queued.payload == payload
    assert set(queued.payload) == {
        "event_id",
        "device_id",
        "session_id",
        "student_id",
        "outcome",
        "similarity",
        "confidence",
        "margin",
        "liveness_passed",
        "liveness_score",
        "occurred_at",
        "model_name",
        "model_version",
    }
    outbox.retry(event_id, max_delay_seconds=4, status_code=503)
    assert outbox.due() == []
    due_time = datetime.now(UTC) + timedelta(seconds=5)
    assert outbox.due(now=due_time)[0].attempts == 1
    outbox.acknowledge(event_id)
    assert outbox.counts() == (0, 0)
    outbox.close()


def test_api_score_maps_non_finite_scores_to_none() -> None:
    """Replaceable models must never leak NaN/inf into the outbox payload.

    The outbox serializes with ``allow_nan=False``, so a single non-finite
    score would reject the whole attendance event. Finite scores keep the
    six-decimal API contract.
    """
    assert _api_score(None) is None
    assert _api_score(float("nan")) is None
    assert _api_score(float("inf")) is None
    assert _api_score(float("-inf")) is None
    assert _api_score(0.123456789) == 0.123457


def test_event_payload_drops_non_finite_liveness_score(
    tmp_path: Path,
) -> None:
    """A non-finite liveness score must not kill a matched attendance event.

    Domain dataclasses reject NaN at construction, so duck-typed decisions
    stand in for a future/custom model that bypasses validation: the payload
    must carry ``liveness_score=None`` and stay enqueuable instead of raising
    ``ValueError`` from the outbox JSON encoder.
    """
    from types import SimpleNamespace

    for raw in (float("nan"), float("inf"), float("-inf")):
        stub = SimpleNamespace(
            state="accepted",
            decision=SimpleNamespace(
                outcome="matched",
                student_id=STUDENT_ID,
                confidence=0.95,
                margin=0.4,
                liveness_score=raw,
                reason_code=None,
            ),
        )
        payload = event_payload(
            stub,  # type: ignore[arg-type]
            device_id=DEVICE_ID,
            session_id=SESSION_ID,
            occurred_at=datetime.now(UTC),
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
            liveness_required=False,
            liveness_enabled=True,
            min_live_score=0.5,
        )
        assert payload["liveness_score"] is None
        outbox = EventOutbox(tmp_path / f"nonfinite-{raw}.sqlite3", max_pending=10)
        try:
            outbox.enqueue(payload)
            assert outbox.counts() == (1, 0)
        finally:
            outbox.close()


def test_outbox_refuses_biometrics_and_detects_local_id_reuse(tmp_path: Path) -> None:
    outbox = EventOutbox(tmp_path / "events.sqlite3", max_pending=1)
    payload: dict[str, object] = {
        "event_id": str(uuid4()),
        "device_id": str(DEVICE_ID),
        "session_id": str(SESSION_ID),
        "student_id": str(STUDENT_ID),
        "outcome": "matched",
        "similarity": 0.9,
        "confidence": 0.95,
        "margin": 0.2,
        "liveness_passed": None,
        "liveness_score": None,
        "occurred_at": datetime.now(UTC).isoformat(),
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
    }
    outbox.enqueue(payload)
    with pytest.raises(ValueError, match="recognition event contract"):
        outbox.enqueue({**payload, "embedding": [1.0]})
    with pytest.raises(OutboxEventConflict):
        outbox.enqueue({**payload, "confidence": 0.94})
    with pytest.raises(OutboxFullError):
        outbox.enqueue({**payload, "event_id": str(uuid4())})
    outbox.close()


def test_outbox_migrates_prior_sqlite_schema_without_losing_fifo_order(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-events.sqlite3"
    legacy = sqlite3.connect(path)
    legacy.execute(
        """CREATE TABLE edge_event_outbox (
            event_id TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            last_error_status INTEGER,
            created_at TEXT NOT NULL
        )"""
    )
    legacy.execute(
        "CREATE INDEX ix_edge_event_outbox_due "
        "ON edge_event_outbox(status, next_attempt_at, created_at)"
    )
    base_time = datetime.now(UTC)
    expected: list[str] = []
    for index in range(3):
        event_id = str(UUID(int=9000 + index))
        expected.append(event_id)
        payload = {
            "event_id": event_id,
            "device_id": str(DEVICE_ID),
            "session_id": str(SESSION_ID),
            "student_id": str(STUDENT_ID),
            "outcome": "matched",
            "similarity": 0.8,
            "confidence": 0.9,
            "margin": 0.3,
            "liveness_passed": None,
            "liveness_score": None,
            "occurred_at": (base_time + timedelta(seconds=index)).isoformat(),
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
        }
        legacy.execute(
            """INSERT INTO edge_event_outbox
               (event_id, payload_json, attempts, next_attempt_at, status,
                last_error_status, created_at)
               VALUES (?, ?, 0, ?, 'pending', NULL, ?)""",
            (
                event_id,
                json.dumps(payload, sort_keys=True),
                base_time.isoformat(),
                (base_time + timedelta(seconds=index)).isoformat(),
            ),
        )
    legacy.commit()
    legacy.close()

    migrated = EventOutbox(path, max_pending=10)
    assert [str(event.event_id) for event in migrated.due()] == expected
    migrated.close()


class FakeCapture:
    MJPG_FOURCC = 1196444237  # little-endian 'MJPG'

    def __init__(self, opened: bool) -> None:
        self.opened = opened
        self.released = False
        self.properties: list[tuple[int, float]] = []

    def isOpened(self) -> bool:
        return self.opened

    def release(self) -> None:
        self.released = True

    def set(self, prop: int, value: float) -> bool:
        self.properties.append((prop, value))
        return True

    def get(self, prop: int) -> float:
        negotiated = {
            3: 640,
            4: 480,
            5: 15,
            7: FakeCapture.MJPG_FOURCC,
        }
        if prop in negotiated:
            return negotiated[prop]
        raise AssertionError(f"unexpected capture property {prop}")

    def read(self) -> tuple[bool, object]:
        return True, object()


def test_camera_enumeration_and_capture_apply_requested_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captures: list[FakeCapture] = []

    def factory(index: int, _backend: str) -> FakeCapture:
        capture = FakeCapture(opened=index == 1)
        captures.append(capture)
        return capture

    found = camera_module.enumerate_cameras(2, capture_factory=factory)
    assert [camera.index for camera in found] == [1]
    assert all(capture.released for capture in captures)

    fake_cv2 = type(
        "FakeCV2",
        (),
        {
            "CAP_PROP_FRAME_WIDTH": 3,
            "CAP_PROP_FRAME_HEIGHT": 4,
            "CAP_PROP_FPS": 5,
            "CAP_PROP_BUFFERSIZE": 6,
            "CAP_PROP_FOURCC": 7,
            "VideoWriter_fourcc": staticmethod(lambda *chars: FakeCapture.MJPG_FOURCC),
            "VideoCapture": staticmethod(lambda _index: video_capture),
        },
    )()
    video_capture = FakeCapture(opened=True)
    monkeypatch.setattr(camera_module, "_cv2", lambda: fake_cv2)
    camera = camera_module.OpenCVCamera(
        CameraSettings(
            index=0,
            width=1920,
            height=1080,
            fps=30,
            backend="auto",
            scan_max_index=2,
            reconnect_seconds=1,
        )
    )
    camera.open()
    ok, frame = camera.read()
    assert ok and frame is not None
    assert video_capture.properties == [
        (3, 1920),
        (4, 1080),
        (5, 30),
        (7, FakeCapture.MJPG_FOURCC),
        (6, 1),
    ]
    assert camera.reported_mode() == {
        "width": 640,
        "height": 480,
        "fps": 15,
        "fourcc": "MJPG",
    }
    camera.close()
    assert video_capture.released


def test_recognizer_keeps_all_template_candidates_for_distinct_student_margin() -> None:
    class FakePipeline:
        max_candidates = 2

        def process(
            self,
            _frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _observation: object,
            **_: object,
        ) -> TrackDecision:
            return TrackDecision(
                track_id="test",
                state="collecting",
                decision=RecognitionDecision(outcome="retry"),
                observation_count=0,
            )

    pipeline = FakePipeline()
    recognizer = LocalRecognizer(pipeline, DEVICE_ID)  # type: ignore[arg-type]
    gallery = tuple(
        GalleryEntry(
            student_id=STUDENT_ID if index < 3 else UUID(int=4),
            embedding=FaceEmbedding(
                values=(1.0, float(index + 1)),
                model_name=MODEL_NAME,
                model_version=MODEL_VERSION,
                normalized=True,
            ),
        )
        for index in range(5)
    )

    recognizer.process(object(), gallery, datetime.now(UTC))

    assert pipeline.max_candidates == 5

    from recognition_core.matching import CosineSimilarityMatcher
    from recognition_core.prepared_matching import PreparedExactMatcher

    pipeline.matcher = CosineSimilarityMatcher()
    recognizer.process(object(), gallery, datetime.now(UTC))
    prepared = pipeline.matcher
    assert isinstance(prepared, PreparedExactMatcher)
    assert pipeline.max_candidates == 2
    recognizer.process(object(), gallery, datetime.now(UTC))
    assert pipeline.matcher is prepared
    recognizer.process(object(), gallery[::-1], datetime.now(UTC))
    assert pipeline.matcher is not prepared
    recognizer.process(object(), (), datetime.now(UTC))
    assert isinstance(pipeline.matcher, CosineSimilarityMatcher)


def test_transient_api_failures_leave_edge_service_and_outbox_usable(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = EdgeConfig(
        config_path=tmp_path / "config.yaml",
        device_id=DEVICE_ID,
        api=ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        camera=CameraSettings(0, 1920, 1080, 30, "auto", 4, 1),
        models=ModelSettings(None, None, MODEL_VERSION, None, None),
        quality=QualitySettings(80, 45, 25, 235),
        recognition=RecognitionSettings(None, None, 3, 5, 5, 10, 3),
        liveness=LivenessSettings(False, False, None),
        runtime=RuntimeSettings(tmp_path / "outbox.sqlite3", 10, 8, "INFO"),
    )

    class FakeApi:
        def heartbeat(self) -> None:
            raise ApiCallError(503, retryable=True)

        def submit_recognition_event(self, _payload: dict[str, object]) -> None:
            raise ApiCallError(503, retryable=True)

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeRecognizer:
        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            raise AssertionError("No camera frame should be processed in this test.")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "outbox.sqlite3", max_pending=10)
    payload = {
        "event_id": str(uuid4()),
        "device_id": str(DEVICE_ID),
        "session_id": str(SESSION_ID),
        "student_id": str(STUDENT_ID),
        "outcome": "matched",
        "similarity": 0.8,
        "confidence": 0.9,
        "margin": 0.3,
        "liveness_passed": None,
        "liveness_score": None,
        "occurred_at": datetime.now(UTC).isoformat(),
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
    }
    event_id = outbox.enqueue(payload)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: (_ for _ in ()).throw(ApiCallError(503, retryable=True)),
    )

    with caplog.at_level(logging.WARNING):
        service._send_heartbeat()
        service._refresh_cache()
        service._flush_outbox()

    assert service.status()["session_cache_loaded"] is False
    assert service.status()["pending_events"] == 1
    assert (
        outbox.due(now=datetime.now(UTC) + timedelta(seconds=5))[0].event_id == event_id
    )
    serialized_logs = JsonLogFormatter().format(caplog.records[-1])
    assert "embedding" not in serialized_logs.lower()
    assert "short-lived-test-token" not in serialized_logs
    outbox.close()


@pytest.mark.parametrize(
    "case",
    [
        "session_replaced",
        "server_closed",
        "lease_expired",
        "current_unmatched",
        "current_matched",
        "uncertain_matched",
        "uncertain_then_rejected",
        "server_closed_audited",
    ],
)
def test_edge_outbox_delivery_feedback_stays_in_the_live_session(
    tmp_path: Path, case: str
) -> None:
    config = load_config(
        EXAMPLE_CONFIG,
        environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)},
    )

    class FakeApi:
        sent_events: list[object]

        def __init__(self) -> None:
            self.sent_events = []

        def submit_recognition_event(self, payload: dict[str, object]) -> object:
            self.sent_events.append(payload["event_id"])
            if case == "server_closed_audited":
                return {
                    "decision": "no_attendance",
                    "reason": "session_inactive",
                    "outcome": "matched",
                }
            if case == "uncertain_matched":
                raise ApiCallError(200, retryable=False, acknowledgement_uncertain=True)
            raise ApiCallError(422, retryable=False)

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("Physical camera must not be opened.")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("Physical camera must not be read.")

        def close(self) -> None: ...

    class NoRecognizer:
        def reset(self) -> None: ...

    def no_active_session() -> dict[str, object]:
        raise ApiCallError(409, retryable=False)

    original = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    outbox = EventOutbox(tmp_path / "session-owned-feedback.sqlite3", max_pending=10)
    api = FakeApi()
    service = EdgeService(
        config,
        NoCamera(),
        api,  # type: ignore[arg-type]
        outbox,
        NoRecognizer(),  # type: ignore[arg-type]
        no_active_session,
    )
    assert service.preview is not None
    try:
        service.cache.replace(original)
        service._process_frame(object())
        event_id = outbox.enqueue(
            {
                "event_id": str(uuid4()),
                "device_id": str(DEVICE_ID),
                "session_id": str(SESSION_ID),
                "student_id": None if case == "current_unmatched" else str(STUDENT_ID),
                "outcome": "no_match" if case == "current_unmatched" else "matched",
                "similarity": 0.8,
                "confidence": 0.9,
                "margin": 0.3,
                "liveness_passed": None,
                "liveness_score": None,
                "occurred_at": datetime.now(UTC).isoformat(),
                "model_name": MODEL_NAME,
                "model_version": MODEL_VERSION,
            },
        )

        if case == "session_replaced":
            # The same student can appear in the next lab class/session.
            service.cache.replace(replace(original, session_id=uuid4()))
            service._process_frame(object())
        elif case in {"server_closed", "server_closed_audited"}:
            # The API worker learns the session closed before another camera
            # frame consumes the cache change.
            assert service._refresh_cache()
        elif case == "lease_expired":
            service.cache.replace(
                replace(original, expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )

        if case in {"uncertain_matched", "uncertain_then_rejected"}:
            # The persisted queue reports that the previous attempt got a
            # response without a trustworthy confirmation.
            outbox.retry(event_id, max_delay_seconds=0, status_code=200)

        service.preview.update_attendance_result("pending")
        previous_feedback = service.preview.status()["attendance_result"]
        service._flush_outbox()

        assert api.sent_events == [str(event_id)]
        assert service.status()["pending_events"] == 0
        assert service.status()["dead_letter_events"] == (
            0 if case == "server_closed_audited" else 1
        )
        feedback = service.preview.status()["attendance_result"]
        if case == "current_matched":
            assert isinstance(feedback, dict)
            assert feedback["decision"] == "delivery_failed"
            assert feedback["display_name"] == "Synthetic Student"
        elif case in {"uncertain_matched", "uncertain_then_rejected"}:
            assert isinstance(feedback, dict)
            assert feedback["decision"] == "confirmation_unavailable"
            assert feedback["attendance_status"] is None
            assert feedback["display_name"] == "Synthetic Student"
            assert service.preview.kiosk_hint()["attendance_result"] is None
        else:
            assert feedback == previous_feedback
    finally:
        outbox.close()


def test_refresh_cache_keeps_current_gallery_when_server_reports_not_modified(
    tmp_path: Path,
) -> None:
    """HTTP 304 must not disturb the gallery that inference is using."""
    from presensi_edge_agent.api import GalleryNotModified

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )

    def not_modified() -> dict[str, object]:
        raise GalleryNotModified("unchanged")

    class Camera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class Api:
        def close(self) -> None: ...

    class Recognizer:
        def process(self, _frame, _gallery, _captured_at):  # type: ignore[no-untyped-def]
            raise AssertionError("no inference expected")

        def reset(self) -> None: ...

    service = EdgeService(
        config,
        Camera(),
        Api(),  # type: ignore[arg-type]
        EventOutbox(tmp_path / "not-modified.sqlite3", max_pending=10),
        Recognizer(),  # type: ignore[arg-type]
        not_modified,
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    service.cache.replace(bundle)
    assert service._refresh_cache() is True
    refreshed = service.cache.current()
    assert refreshed is not None
    assert refreshed.expires_at > bundle.expires_at
    service.outbox.close()


def test_ten_offline_events_survive_restart_and_reconnect_in_fifo_idempotently(
    tmp_path: Path,
) -> None:
    second_student_id = UUID("33000000-0000-4000-8000-000000000004")
    config = EdgeConfig(
        config_path=tmp_path / "edge.yaml",
        device_id=DEVICE_ID,
        api=ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        camera=CameraSettings(0, 1920, 1080, 30, "auto", 4, 1),
        models=ModelSettings(None, None, MODEL_VERSION, None, None),
        quality=QualitySettings(80, 45, 25, 235),
        # Synthetic calibrated values let this offline-queue test exercise the
        # mocked decision path. Production values still come from calibration.
        recognition=RecognitionSettings(0.5, 0.1, 3, 5, 5, 10, 3),
        liveness=LivenessSettings(False, False, None),
        runtime=RuntimeSettings(tmp_path / "queue.sqlite3", 20, 0.5, "INFO"),
    )

    class IdempotentFakeApi:
        available = False
        lose_response_for: str | None = None

        def __init__(self) -> None:
            self.attempted: list[str] = []
            self.accepted: list[str] = []
            self._accepted_ids: set[str] = set()

        def heartbeat(self) -> None:
            if not self.available:
                raise ApiCallError(503, retryable=True)

        def submit_recognition_event(self, payload: dict[str, object]) -> None:
            event_id = str(payload["event_id"])
            self.attempted.append(event_id)
            if not self.available:
                raise ApiCallError(503, retryable=True)
            if event_id not in self._accepted_ids:
                self._accepted_ids.add(event_id)
                self.accepted.append(event_id)
            if self.lose_response_for == event_id:
                self.lose_response_for = None
                raise ApiCallError(None, retryable=True)

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeRecognizer:
        def __init__(self) -> None:
            self.candidate_ids = [STUDENT_ID, second_student_id] * 5
            self.processed = 0
            self.reset_count = 0

        def process(
            self,
            _frame: object,
            gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            assert len(gallery) == 2
            candidate = self.candidate_ids[self.processed]
            self.processed += 1
            return TrackDecision(
                track_id="offline-test-camera",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched",
                    student_id=candidate,
                    confidence=0.95,
                    margin=0.4,
                ),
                observation_count=3,
            )

        def reset(self) -> None:
            self.reset_count += 1

    cache_payload = sample_bundle_payload()
    roster = cache_payload["roster"]
    assert isinstance(roster, list)
    second_student = roster[1]
    first_student = roster[0]
    assert isinstance(second_student, dict) and isinstance(first_student, dict)
    second_student["templates"] = first_student["templates"]
    bundle = parse_session_cache(
        cache_payload,
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )

    api = IdempotentFakeApi()
    outbox = EventOutbox(config.runtime.outbox_path, max_pending=20)
    recognizer = FakeRecognizer()
    first_process = EdgeService(
        config,
        FakeCamera(),
        api,  # type: ignore[arg-type]
        outbox,
        recognizer,  # type: ignore[arg-type]
        lambda: {},
    )
    first_process.cache.replace(bundle)
    for _ in range(10):
        first_process._process_frame(object())
    assert recognizer.processed == 10
    assert first_process.preview is not None
    assert first_process.preview._status["recognition_state"] == "accepted"
    assert first_process.preview._status["display_name"] == "Not Enrolled"
    assert outbox.counts() == (10, 0)

    # The API is unavailable while decisions keep being queued locally.
    first_process._flush_outbox()
    expected_order = [
        str(event.event_id)
        for event in outbox.due(now=datetime.now(UTC) + timedelta(minutes=1))
    ]
    assert len(expected_order) == 10
    assert api.attempted == [expected_order[0]]
    assert outbox.due(now=datetime.now(UTC) + timedelta(milliseconds=100)) == []
    outbox.close()

    # A new process opens the same SQLite file and resumes the pending queue.
    reopened_outbox = EventOutbox(config.runtime.outbox_path, max_pending=20)
    assert reopened_outbox.counts() == (10, 0)
    restarted_process = EdgeService(
        config,
        FakeCamera(),
        api,  # type: ignore[arg-type]
        reopened_outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    time.sleep(0.55)
    api.available = True
    api.lose_response_for = expected_order[0]
    restarted_process._flush_outbox()
    assert api.accepted == [expected_order[0]]
    assert (
        reopened_outbox.due(now=datetime.now(UTC) + timedelta(milliseconds=100)) == []
    )

    # The simulated server already committed the first UUID before its response
    # was lost. Replaying that UUID is idempotent, then later UUIDs drain FIFO.
    time.sleep(0.55)
    restarted_process._flush_outbox()
    restarted_process._flush_outbox()
    assert api.accepted == expected_order
    assert len(set(api.accepted)) == 10
    assert api.attempted.count(expected_order[0]) == 3
    assert reopened_outbox.counts() == (0, 0)
    reopened_outbox.close()


def test_diagnostic_recognizers_are_flagged_and_blocked_from_submit_path(
    tmp_path: Path,
) -> None:
    from presensi_edge_agent.service import require_attendance_recognizer

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    outbox = EventOutbox(tmp_path / "guard-outbox.sqlite3", max_pending=10)

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    production = LocalRecognizer(None, DEVICE_ID)
    assert production.diagnostic_only is False
    require_attendance_recognizer(production)
    flagged = LocalRecognizer(None, DEVICE_ID, diagnostic_only=True)
    with pytest.raises(RuntimeError, match="Diagnostic recognizers must never enqueue"):
        require_attendance_recognizer(flagged)

    import presensi_edge_agent.recognition as recognition_module

    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        production,  # type: ignore[arg-type]
        lambda: {},
    )
    real_build_pipeline = recognition_module.build_pipeline
    recognition_module.build_pipeline = lambda _config: None  # type: ignore[assignment]
    try:
        preview_recognizer = service._create_preview_recognizer()
        calibration_recognizer = service._create_calibration_recognizer()
    finally:
        recognition_module.build_pipeline = real_build_pipeline
    assert preview_recognizer.diagnostic_only is True
    assert calibration_recognizer.diagnostic_only is True
    outbox.close()


def test_heartbeat_reports_outbox_backlog_to_core_api(tmp_path: Path) -> None:
    captured: list[dict[str, object]] = []
    renewed_expiry = datetime.now(UTC) + timedelta(days=90)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/device-heartbeat")
        payload = json.loads(request.content.decode("utf-8"))
        assert isinstance(payload, dict)
        captured.append(payload)
        return httpx.Response(
            200,
            json={
                "device_id": str(DEVICE_ID),
                "last_seen_at": datetime.now(UTC).isoformat(),
                "credential_expires_at": renewed_expiry.isoformat(),
            },
        )

    http = httpx.Client(
        base_url="https://api.example.test", transport=httpx.MockTransport(respond)
    )
    client = CoreApiClient(
        ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        DEVICE_ID,
        lambda: "test-token",
        client=http,
    )
    client.set_queue_status_provider(
        lambda: {"pending_events": 4, "dead_letter_events": 1}
    )
    try:
        client.heartbeat()
    finally:
        client.close()
        http.close()

    assert len(captured) == 1
    assert captured[0]["queue_status"] == {
        "pending_events": 4,
        "dead_letter_events": 1,
    }


def test_heartbeat_queue_saturation_negotiates_literal_capability_and_rollback() -> (
    None
):
    captured: list[dict[str, object]] = []
    answers = iter(
        (
            httpx.Response(200, json={"queue_saturation_supported": 1}),
            httpx.Response(200, json={"queue_saturation_supported": True}),
            httpx.Response(422, json={"detail": "legacy strict schema"}),
            httpx.Response(200, json={}),
            httpx.Response(200, json={"queue_saturation_supported": True}),
            httpx.Response(200, text="malformed"),
            httpx.Response(200, json={}),
        )
    )

    def respond(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content)["queue_status"])
        return next(answers)

    config = load_config(EXAMPLE_CONFIG)
    client_transport = httpx.MockTransport(respond)
    with httpx.Client(
        base_url="https://api.example.test", transport=client_transport
    ) as http:
        client = CoreApiClient(
            config.api, DEVICE_ID, lambda: "synthetic-token", client=http
        )
        sample: dict[str, object] = {
            "pending_events": 2,
            "dead_letter_events": 0,
            "is_saturated": True,
        }
        client.set_queue_status_provider(lambda: sample)
        client.heartbeat()
        client.heartbeat()
        with pytest.raises(ApiCallError) as rejected:
            client.heartbeat()
        assert rejected.value.status_code == 422
        for _ in range(4):
            client.heartbeat()

    legacy = {"pending_events": 2, "dead_letter_events": 0}
    assert captured == [legacy, legacy, sample, legacy, legacy, sample, legacy]
    assert sample["is_saturated"] is True


def test_edge_service_wires_outbox_queue_provider(tmp_path: Path) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    captured: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        assert isinstance(payload, dict)
        captured.append(payload)
        return httpx.Response(
            200,
            json={
                "device_id": str(DEVICE_ID),
                "last_seen_at": datetime.now(UTC).isoformat(),
                "credential_expires_at": renewed_expiry.isoformat(),
            },
        )

    renewed_expiry = datetime.now(UTC) + timedelta(days=90)
    http = httpx.Client(
        base_url="https://api.example.test", transport=httpx.MockTransport(respond)
    )
    client = CoreApiClient(
        config.api,
        DEVICE_ID,
        lambda: "test-token",
        client=http,
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeRecognizer:
        def process(self, _frame, _gallery, _captured_at):  # type: ignore[no-untyped-def]
            raise AssertionError("no frames expected")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "queue-wired.sqlite3", max_pending=1)
    service = EdgeService(
        config,
        FakeCamera(),
        client,  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    try:
        outbox.enqueue(
            {
                "event_id": str(uuid4()),
                "device_id": str(DEVICE_ID),
                "session_id": str(uuid4()),
                "student_id": None,
                "outcome": "no_match",
                "similarity": 0.1,
                "confidence": 0.2,
                "margin": 0.0,
                "liveness_passed": None,
                "liveness_score": None,
                "occurred_at": datetime.now(UTC).isoformat(),
                "model_name": MODEL_NAME,
                "model_version": MODEL_VERSION,
            }
        )
        assert service._queue_status_snapshot() == {
            "pending_events": 1,
            "dead_letter_events": 0,
            "is_saturated": True,
        }
        service._camera_open = True
        service._publish_camera_frame(object())
        for _ in range(20):
            service.camera_metrics.record_read_latency(18.4)
        service._send_heartbeat()
    finally:
        service.outbox.close()
        client.close()
        http.close()

    assert len(captured) == 1
    assert captured[0]["queue_status"] == {
        "pending_events": 1,
        "dead_letter_events": 0,
    }
    assert captured[0]["latency_summary"] == {"p50_ms": 18.4, "p95_ms": 18.4}


def test_preview_gallery_reuses_valid_cache_without_refetch(tmp_path: Path) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    payload = sample_bundle_payload()
    bundle = parse_preview_gallery(
        payload,
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class CountingApi:
        def __init__(self) -> None:
            self.calls = 0

        def fetch_preview_gallery(self) -> dict[str, object]:
            self.calls += 1
            raise AssertionError("must not refetch while cache is valid")

        def close(self) -> None: ...

    class FakeRecognizer:
        def process(self, _frame, _gallery, _captured_at):  # type: ignore[no-untyped-def]
            raise AssertionError("no inference in this test")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "preview-reuse.sqlite3", max_pending=10)
    api = CountingApi()
    service = EdgeService(
        config,
        FakeCamera(),
        api,  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    try:
        service.preview_cache.replace(bundle)
        assert service._refresh_preview_gallery() is True
        assert api.calls == 0
    finally:
        outbox.close()


def test_require_runtime_rejects_unreachable_sampling(tmp_path: Path) -> None:
    """Startup must fail fast when the stride can never reach consensus.

    At 5 fps with a 3 s track TTL and stride 6 only ~3 frames per track are
    evaluated, so requiring 4 agreeing frames would stall every track in
    "collecting" with no attendance and no error.
    """
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    model_path = tmp_path / "model.onnx"
    model_path.write_bytes(b"synthetic model placeholder")
    config = replace(
        config,
        models=replace(config.models, yunet_path=model_path, sface_path=model_path),
        camera=replace(config.camera, fps=5),
        recognition=replace(
            config.recognition,
            min_top1_similarity=0.7,
            min_top1_top2_margin=0.1,
            minimum_agreeing_frames=4,
            sample_every_n_frames=6,
            track_ttl_seconds=3.0,
        ),
    )
    with pytest.raises(EdgeConfigError, match="cannot reach consensus"):
        config.require_runtime(api_token="injected-test-token")


def test_require_runtime_accepts_reachable_default_sampling(
    tmp_path: Path,
) -> None:
    """The shipped example (30 fps, TTL 3 s, stride 6) evaluates ~15 frames
    per track, comfortably covering the default minimum of 3."""
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    model_path = tmp_path / "model.onnx"
    model_path.write_bytes(b"synthetic model placeholder")
    config = replace(
        config,
        models=replace(config.models, yunet_path=model_path, sface_path=model_path),
        recognition=replace(
            config.recognition,
            min_top1_similarity=0.7,
            min_top1_top2_margin=0.1,
        ),
    )
    config.require_runtime(api_token="injected-test-token")


def test_managed_edge_config_rejects_unreachable_sampling() -> None:
    """A pushed policy whose stride starves consensus must be refused."""
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    settings: dict[str, object] = {
        "min_face_pixels": 80,
        "min_laplacian_variance": 45.0,
        "min_brightness": 25.0,
        "max_brightness": 235.0,
        "min_top1_similarity": 0.7,
        "min_top1_top2_margin": 0.1,
        "minimum_agreeing_frames": 10,
        "sample_every_n_frames": 60,
        "best_frame_count": 10,
        "max_history_frames": 10,
        "yunet_score_threshold": 0.9,
        "yunet_nms_threshold": 0.3,
        "calibration_reference": "synthetic-test",
    }
    with pytest.raises(EdgeConfigError, match="not usable"):
        apply_managed_configuration(config, revision=2, settings=settings)


@pytest.mark.parametrize("failure", [None, "persistence", "pipeline", "inflight"])
def test_managed_reconfiguration_clears_stale_signature_and_applies_camera_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str | None,
) -> None:
    """After a managed threshold push, the first decision of the recalibrated
    pipeline must not be suppressed by the previous pipeline's signature."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from presensi_edge_agent import managed_config
    from presensi_edge_agent import recognition as recognition_module

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    model_path = tmp_path / "model.onnx"
    model_path.write_bytes(b"synthetic model placeholder")
    config = replace(
        config,
        models=replace(config.models, yunet_path=model_path, sface_path=model_path),
        recognition=replace(
            config.recognition,
            min_top1_similarity=0.7,
            min_top1_top2_margin=0.1,
        ),
        runtime=replace(config.runtime, outbox_path=tmp_path / "edge.sqlite3"),
    )

    reported: list[tuple[int, str]] = []

    class FakeApi:
        def heartbeat(self) -> None: ...

        def submit_recognition_event(self, _payload: dict[str, object]) -> None: ...

        def fetch_runtime_configuration(self) -> dict[str, object]:
            return {
                "revision": 2,
                "camera_enabled": failure == "inflight",
                "settings": {
                    "min_face_pixels": 80,
                    "min_laplacian_variance": 45.0,
                    "min_brightness": 25.0,
                    "max_brightness": 235.0,
                    "min_top1_similarity": 0.75,
                    "min_top1_top2_margin": 0.15,
                    "minimum_agreeing_frames": 3,
                    "sample_every_n_frames": 5,
                    "best_frame_count": 5,
                    "max_history_frames": 10,
                    "yunet_score_threshold": 0.9,
                    "yunet_nms_threshold": 0.3,
                    "calibration_reference": "synthetic-test",
                },
            }

        def report_runtime_configuration(
            self, *, revision: int, status: str, **_kwargs: object
        ) -> None:
            reported.append((revision, status))

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    old_pipeline, next_pipeline = Mock(), Mock()
    recognizer = LocalRecognizer(old_pipeline, DEVICE_ID)
    first_error = failure
    real_replace = managed_config.os.replace

    def build_next(_config: EdgeConfig) -> Mock:
        if first_error == "pipeline":
            raise ValueError("synthetic_invalid_pipeline")
        return next_pipeline

    def write_config(source: Path, destination: Path) -> None:
        if first_error == "persistence":
            raise OSError("synthetic disk failure")
        real_replace(source, destination)

    api = FakeApi()
    prior_settings = api.fetch_runtime_configuration()["settings"]
    assert isinstance(prior_settings, dict)
    prior_settings["min_top1_similarity"] = 0.70
    prior_settings["min_top1_top2_margin"] = 0.10
    config = apply_managed_configuration(config, revision=1, settings=prior_settings)
    managed_path = managed_config.managed_config_path(config)
    managed_config.persist_managed_configuration(
        config, revision=1, settings=prior_settings
    )
    cached_before = managed_path.read_bytes()

    monkeypatch.setattr(recognition_module, "build_pipeline", build_next)
    monkeypatch.setattr(managed_config.os, "replace", write_config)

    outbox = EventOutbox(tmp_path / "edge.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        api,  # type: ignore[arg-type]
        outbox,
        recognizer,
        lambda: {},
    )
    service._last_decision = ("rejected", None, "top1_below_threshold")
    try:
        if failure == "inflight":
            service.cache.replace(
                parse_session_cache(
                    sample_bundle_payload(),
                    device_id=DEVICE_ID,
                    model_name=MODEL_NAME,
                    model_version=MODEL_VERSION,
                )
            )
            started, resume = Event(), Event()
            accepted = TrackDecision(
                track_id="synthetic-frame",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched", student_id=STUDENT_ID, confidence=0.95
                ),
                observation_count=3,
            )
            old_pipeline.process.return_value = accepted
            next_pipeline.process.return_value = accepted
            original_process = recognizer.process

            def hold_old_decision(*args: object) -> TrackDecision:
                result = original_process(*args)  # type: ignore[arg-type]
                started.set()
                assert resume.wait(3)
                return result

            monkeypatch.setattr(recognizer, "process", hold_old_decision)
            with ThreadPoolExecutor(max_workers=1) as executor:
                old = executor.submit(service._process_frame, object())
                try:
                    assert started.wait(3)
                    service._sync_managed_configuration()
                    assert reported == [(2, "applied")]
                finally:
                    resume.set()
                old.result(timeout=3)
            assert outbox.counts() == (0, 0)
            assert service._last_decision is None
            monkeypatch.setattr(recognizer, "process", original_process)
            service._process_frame(object())
            assert outbox.counts() == (1, 0)
            return
        if failure is not None:
            service._sync_managed_configuration()
            assert reported == [(2, "error")]
            assert recognizer.pipeline is old_pipeline
            assert service.config is config
            assert managed_path.read_bytes() == cached_before
            assert managed_config.load_cached_configuration(config) == config
            first_error = None
        service._sync_managed_configuration()
        assert service._last_decision is None
        assert service._camera_enabled is False
        assert service.config.runtime_config_revision == 2
        assert recognizer.pipeline is next_pipeline
        assert managed_config.load_cached_configuration(config) == service.config
        assert reported == (
            [(2, "error"), (2, "applied")] if failure else [(2, "applied")]
        )
    finally:
        outbox.close()


@pytest.mark.parametrize(
    "resume",
    ["elapsed", "new_student", "new_session", "local_ack", "local_dead_letter"],
)
def test_full_outbox_does_not_suppress_walkthrough_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    resume: str,
) -> None:
    """A walk-through lost to a full outbox must be retried, not suppressed.

    The duplicate-signature guard exists to stop re-queueing the same
    lingering person every frame — but if the first sighting hit
    OutboxFullError, nothing was durably queued, so stamping the signature
    would drop attendance silently while the lab is offline. A later frame
    must re-attempt the enqueue once space frees up.
    """
    config = EdgeConfig(
        config_path=tmp_path / "edge.yaml",
        device_id=DEVICE_ID,
        api=ApiSettings(
            base_url="https://api.example.test",
            timeout_seconds=1,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=3,
            cache_path="/api/v1/devices/{device_id}/active-session-cache",
            token_file=None,
        ),
        camera=CameraSettings(0, 640, 360, 30, "auto", 4, 1),
        models=ModelSettings(None, None, MODEL_VERSION, None, None),
        quality=QualitySettings(80, 45, 25, 235),
        recognition=RecognitionSettings(0.5, 0.1, 3, 5, 5, 10, 3.0),
        liveness=LivenessSettings(False, False, None),
        runtime=RuntimeSettings(tmp_path / "queue.sqlite3", 1, 0.5, "INFO"),
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    student_id = STUDENT_ID

    class FakeRecognizer:
        def process(
            self,
            _frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            return TrackDecision(
                track_id="offline-test-camera",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched",
                    student_id=student_id,
                    confidence=0.95,
                    margin=0.4,
                ),
                observation_count=3,
            )

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "queue.sqlite3", max_pending=1)
    filler = {
        "event_id": str(uuid4()),
        "device_id": str(DEVICE_ID),
        "session_id": str(SESSION_ID),
        "student_id": str(uuid4()),
        "outcome": "matched",
        "similarity": 0.9,
        "confidence": 0.95,
        "margin": 0.2,
        "liveness_passed": None,
        "liveness_score": None,
        "occurred_at": datetime.now(UTC).isoformat(),
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
    }
    outbox.enqueue(filler)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    service.cache.replace(
        parse_session_cache(
            sample_bundle_payload(),
            device_id=DEVICE_ID,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )
    )
    tick = [10.0]
    monkeypatch.setattr("presensi_edge_agent.service.time.monotonic", lambda: tick[0])
    admissions = []
    outbox._db.set_trace_callback(
        lambda sql: (
            admissions.append(sql) if sql.startswith("BEGIN IMMEDIATE") else None
        )
    )
    try:
        # First sighting while the lab is offline: the queue is full, the
        # event is lost, but the signature must stay open.
        service._process_frame(object())
        assert outbox.counts() == (1, 0)
        assert service._last_decision is None

        for frame in range(1, 51) if resume.startswith("local_") else range(1, 60):
            tick[0] = 10.0 + frame / 20
            service._process_frame(object())
        assert len(admissions) == 6
        assert (
            sum(record.message == "event_queue_full" for record in caplog.records) == 6
        )
        assert service._last_decision is None

        # Space frees up (sync worker drained the filler): the same
        # lingering person must now be queued instead of suppressed.
        filler_id = outbox.due()[0].event_id
        if resume == "local_ack":
            outbox.acknowledge(filler_id)
        elif resume == "local_dead_letter":
            outbox.dead_letter(filler_id, status_code=400)
        else:
            external_outbox = EventOutbox(outbox.path, max_pending=1)
            try:
                external_outbox.acknowledge(filler_id)
            finally:
                external_outbox.close()
        dead_count = int(resume == "local_dead_letter")
        assert outbox.counts() == (0, dead_count)
        if resume == "new_student":
            # One more eligible frame inside the old decision's last cooldown.
            student_id = uuid4()
        elif resume == "new_session":
            # A new session must not inherit the previous session's cooldown.
            next_bundle = service.cache.current()
            assert next_bundle is not None
            service.cache.replace(replace(next_bundle, session_id=uuid4()))
        elif resume == "elapsed":
            tick[0] = 13.0
        if resume.startswith("local_"):
            tick[0] = 12.55  # The very next frame, 50 ms after admission failed.
        service._process_frame(object())
        assert outbox.counts() == (1, dead_count)
        assert service._last_decision is not None
        queued = outbox.due()[0]
        assert queued.payload["student_id"] == str(student_id)
        assert queued.payload["session_id"] == str(service._active_session_id)

        # ...and from here the normal duplicate guard applies again.
        service._process_frame(object())
        assert outbox.counts() == (1, dead_count)
    finally:
        outbox.close()


def test_fast_core_reply_cannot_be_overwritten_by_pending_feedback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event, Thread

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        recognition=replace(
            config.recognition, min_top1_similarity=0.50, min_top1_top2_margin=0.10
        ),
    )
    sent, committed = Event(), Event()

    class FakeApi:
        def submit_recognition_event(self, _payload: dict[str, object]) -> object:
            sent.set()
            return {
                "decision": "attendance_recorded",
                "attendance": {"status": "present", "student_id": str(STUDENT_ID)},
            }

    class FakeRecognizer:
        def reset(self) -> None: ...

        def process(
            self, _frame: object, _gallery: tuple[GalleryEntry, ...], _at: datetime
        ) -> TrackDecision:
            return TrackDecision(
                track_id="test",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched", student_id=STUDENT_ID, confidence=0.95
                ),
                observation_count=3,
            )

    outbox = EventOutbox(tmp_path / "fast-feedback.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        object(),  # type: ignore[arg-type]
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    service.cache.replace(bundle)
    enqueue = outbox.enqueue

    def drain_once() -> None:
        service._flush_outbox()
        committed.set()

    worker = Thread(target=drain_once, daemon=True)

    def enqueue_then_interleave(payload: dict[str, object]) -> UUID:
        event_id = enqueue(payload)
        worker.start()
        assert sent.wait(2.0)
        # If no ordering lock exists, force the fast reply to publish first.
        # Otherwise the worker waits for the inference thread's pending signal.
        if not service._preview_attendance_lock.locked():
            assert committed.wait(2.0)
        return event_id

    monkeypatch.setattr(outbox, "enqueue", enqueue_then_interleave)
    try:
        service._process_frame(object())
        assert committed.wait(2.0)
        assert service.preview is not None
        result = service.preview.status()["attendance_result"]
        assert isinstance(result, dict)
        assert result["decision"] == "recorded"
        assert outbox.counts() == (0, 0)
    finally:
        if worker.ident is not None:
            worker.join(timeout=2)
        outbox.close()


def test_kiosk_stream_consumer_fills_jpeg_without_operator_viewer(
    tmp_path: Path,
) -> None:
    """Regresi P0: kios tanpa sesi operator tetap mengisi buffer JPEG.

    Jalur integrasi penuh: frame sintetis mengalir lewat
    ``EdgeService._capture_loop`` (bukan ``update_frame`` manual).
    Tanpa konsumen -> buffer kosong (hemat CPU/encode). Setelah kios
    menandai konsumen stream -> buffer terisi -> /v1/kiosk-stream 200.
    """
    import threading

    import numpy as np

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            time.sleep(0.005)
            return True, np.zeros((480, 640, 3), dtype=np.uint8)

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class NeverRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("capture loop tidak memakai recognizer.")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "kiosk-stream-outbox.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        NeverRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    assert service.preview is not None
    assert not service.preview.has_active_viewer()
    assert not service.preview.has_kiosk_stream_consumer()

    def run_loop(seconds: float) -> None:
        service.stop_event.clear()
        preview_worker = threading.Thread(target=service._preview_loop, daemon=True)
        worker = threading.Thread(target=service._capture_loop, daemon=True)
        preview_worker.start()
        worker.start()
        try:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            service.stop_event.set()
            worker.join(timeout=10)
            preview_worker.join(timeout=10)

    try:
        run_loop(0.6)
        assert service.preview._jpeg_frame is None

        service.stop_event.clear()
        service.preview.note_kiosk_stream_hit()
        preview_worker = threading.Thread(target=service._preview_loop, daemon=True)
        worker = threading.Thread(target=service._capture_loop, daemon=True)
        preview_worker.start()
        worker.start()
        try:
            deadline = time.monotonic() + 2.0
            while service.preview._jpeg_frame is None and time.monotonic() < deadline:
                service.preview.note_kiosk_stream_hit()
                time.sleep(0.05)
            assert service.preview._jpeg_frame is not None
        finally:
            service.stop_event.set()
            worker.join(timeout=10)
            preview_worker.join(timeout=10)
        assert service.preview.has_kiosk_stream_consumer()
    finally:
        outbox.close()


def test_slow_preview_encode_does_not_block_camera_capture(tmp_path: Path) -> None:
    """JPEG encoding runs away from the camera's frame acquisition thread."""
    import threading

    import numpy as np

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    reads = 0
    reads_lock = threading.Lock()

    class FakeCamera:
        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            nonlocal reads
            time.sleep(0.01)
            with reads_lock:
                reads += 1
            return True, np.zeros((64, 64, 3), dtype=np.uint8)

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class NeverRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("capture loop tidak memakai recognizer.")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "slow-preview-outbox.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        NeverRecognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    assert service.preview is not None
    service.preview.note_kiosk_stream_hit()
    encode_started = threading.Event()
    release_encode = threading.Event()

    def slow_encode(_frame: object, *, captured_at: float | None = None) -> bool:
        assert captured_at is not None
        encode_started.set()
        release_encode.wait(timeout=2)
        return True

    service.preview.update_frame = slow_encode  # type: ignore[method-assign]
    preview_worker = threading.Thread(target=service._preview_loop, daemon=True)
    capture_worker = threading.Thread(target=service._capture_loop, daemon=True)
    preview_worker.start()
    capture_worker.start()
    try:
        assert encode_started.wait(timeout=2)
        time.sleep(0.2)
        with reads_lock:
            captured_during_encode = reads
        assert captured_during_encode >= 5
    finally:
        release_encode.set()
        service.stop_event.set()
        capture_worker.join(timeout=5)
        preview_worker.join(timeout=5)
        outbox.close()


@pytest.mark.parametrize("gap", ["read_failure", "pause_resume"])
def test_camera_lifecycle_discards_cross_generation_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gap: str
) -> None:
    """Run actual worker entry point with numbered synthetic frames only."""
    import threading

    monkeypatch.setenv("PRESENSI_EDGE_API_TOKEN", "synthetic-token")
    model = tmp_path / "fake-model.onnx"
    model.touch()
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        camera=replace(config.camera, reconnect_seconds=0.01),
        models=replace(
            config.models, yunet_path=model, sface_path=model, version=MODEL_VERSION
        ),
        recognition=replace(
            config.recognition, min_top1_similarity=0.5, min_top1_top2_margin=0.1
        ),
        preview=replace(config.preview, enabled=False),
    )
    first = threading.Event()
    processing_second = threading.Event()
    third_published = threading.Event()
    complete = threading.Event()
    release_second = threading.Event()
    release_obsolete_read = threading.Event()
    obsolete_read_started = threading.Event()
    closing = threading.Event()
    decisions: list[int] = []
    queued: list[dict[str, object]] = []
    run_errors: list[BaseException] = []

    class FakeCamera:
        reads = 0
        opens = 0

        def open(self) -> None:
            self.opens += 1

        def read(self) -> tuple[bool, object | None]:
            self.reads += 1
            if self.reads == 1:
                return True, 1
            if self.reads == 2:
                assert first.wait(5)
                return True, 2
            if self.reads == 3:
                assert processing_second.wait(5)
                if gap == "read_failure":
                    return False, None
                # This frame was exposed before the commanded pause.
                obsolete_read_started.set()
                assert release_obsolete_read.wait(5)
                return True, 3
            if self.reads == 4:
                return True, 4
            assert closing.wait(5)
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        camera_enabled = True

        def fetch_runtime_configuration(self) -> dict[str, object]:
            return {"revision": 0, "camera_enabled": self.camera_enabled}

        def report_runtime_configuration(self, **_kwargs: object) -> None: ...

        def close(self) -> None: ...

    class FakeRecognizer:
        evidence = 0

        def process(
            self,
            frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            self.evidence += 1
            if frame == 1:
                first.set()
            if frame == 2:
                processing_second.set()
                if gap == "read_failure":
                    assert third_published.wait(5)
                else:
                    assert release_second.wait(5)
            count = self.evidence
            if gap == "pause_resume" and frame == 2:
                # Simulate a completed result racing with the pause command.
                return TrackDecision(
                    track_id="synthetic",
                    state="accepted",
                    decision=RecognitionDecision(
                        outcome="matched", student_id=STUDENT_ID, confidence=0.99
                    ),
                    observation_count=count,
                )
            decisions.append(count)
            if frame == 4:
                complete.set()
            return TrackDecision(
                track_id="synthetic",
                state="collecting",
                decision=RecognitionDecision(outcome="retry"),
                observation_count=count,
            )

        def reset(self) -> None:
            self.evidence = 0

    api = FakeApi()
    camera = FakeCamera()
    outbox = EventOutbox(tmp_path / "camera-lifecycle.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        camera,
        api,  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),
        lambda: {},
    )
    service.cache.replace(
        parse_session_cache(
            sample_bundle_payload(),
            device_id=DEVICE_ID,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )
    )
    monkeypatch.setattr(service, "_sync_worker", service.stop_event.wait)
    monkeypatch.setattr(outbox, "enqueue", lambda payload: queued.append(payload))
    publish = service._publish_camera_frame

    def track_publication(frame: object, **kwargs: object) -> None:
        publish(frame, **kwargs)  # type: ignore[arg-type]
        if frame == 4:
            third_published.set()

    monkeypatch.setattr(service, "_publish_camera_frame", track_publication)

    def run_service() -> None:
        try:
            service.run()
        except BaseException as exc:
            run_errors.append(exc)
            complete.set()

    worker = threading.Thread(target=run_service)
    worker.start()
    try:
        if gap == "pause_resume":
            assert processing_second.wait(5)
            assert obsolete_read_started.wait(5)
            api.camera_enabled = False
            service._sync_managed_configuration()
            api.camera_enabled = True
            service._sync_managed_configuration()
            release_obsolete_read.set()
            release_second.set()
        assert complete.wait(5)
        assert not run_errors
        if gap == "read_failure":
            assert camera.opens == 2
            assert decisions == [1, 2, 1]
        else:
            assert queued == []
            assert decisions[-1] == 1
    finally:
        service.stop()
        release_second.set()
        release_obsolete_read.set()
        closing.set()
        worker.join(5)
        assert not worker.is_alive()


@pytest.mark.parametrize("changed", [False, True])
def test_calibration_uses_exact_template_gallery_after_cache_refresh(
    tmp_path: Path,
    changed: bool,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )

    class FakeCamera:
        def open(self) -> None: ...
        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("Only synthetic frames are allowed")

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class DiagnosticRecognizer:
        reset_calls = 0
        process_calls = 0

        def process(self, _frame, _gallery, _captured_at) -> TrackDecision:
            self.process_calls += 1
            return TrackDecision(
                track_id="synthetic-track",
                state="collecting",
                decision=RecognitionDecision(outcome="no_face"),
                observation_count=1,
            )

        def reset(self) -> None:
            self.reset_calls += 1

    outbox = EventOutbox(tmp_path / "calibration-gallery.sqlite3", max_pending=10)
    probe = DiagnosticRecognizer()
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        DiagnosticRecognizer(),
        lambda: {},
    )
    service._create_calibration_recognizer = lambda: probe  # type: ignore[method-assign]
    service.cache.replace(bundle)
    try:
        service._process_frame(object())
        preview = service.preview
        assert preview is not None
        preview.update_status(camera_open=True, session_active=True)

        assert preview.request_calibration_sample("genuine", str(STUDENT_ID)) is None
        preview.complete_calibration_sample(
            top1_similarity=0.8, top1_top2_margin=0.1, expected_identity_match=True
        )
        assert preview.request_calibration_sample("impostor", None) is None
        service._process_frame(object())
        assert probe.process_calls == 1

        previous_resets = service.recognizer.reset_calls
        student = bundle.students[0]
        template = replace(
            student.templates[0],
            values=(0.0, 1.0, 0.0) if changed else student.templates[0].values,
        )
        service.cache.replace(
            replace(
                bundle,
                generated_at=bundle.generated_at + timedelta(milliseconds=100),
                students=(
                    replace(student, templates=(template,)),
                    *bundle.students[1:],
                ),
            )
        )
        service._process_frame(object())
        calibration = preview.status()["calibration"]
        assert isinstance(calibration, dict)
        assert calibration["sample_pending"] is not changed
        assert service.recognizer.reset_calls == previous_resets + int(changed)
        assert calibration["genuine"]["sample_count"] == int(not changed)
        assert probe.reset_calls == int(changed)
        assert probe.process_calls == (1 if changed else 2)
        assert outbox.counts() == (0, 0)
    finally:
        outbox.close()


@pytest.mark.parametrize("gap", ["pause_resume", "read_failure"])
@pytest.mark.parametrize("inspection_fails", [False, True])
def test_slow_camera_diagnostics_do_not_republish_disconnected_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gap: str, inspection_fails: bool
) -> None:
    import threading

    from presensi_edge_agent.camera_diagnostics import CameraFrameDiagnostics

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(config, camera=replace(config.camera, reconnect_seconds=0.01))
    inspecting = threading.Event()
    finish_inspecting = threading.Event()
    camera_reopened = threading.Event()
    finish_capture = threading.Event()

    class FakeCamera:
        reads = 0

        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            self.reads += 1
            if self.reads == 1:
                return False, None
            camera_reopened.set()
            assert finish_capture.wait(3)
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class NeverRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("Diagnostics must not run recognition")

        def reset(self) -> None: ...

    class Inspector:
        def inspect(self, frame: object) -> CameraFrameDiagnostics:
            if frame == "old frame":
                inspecting.set()
                assert finish_inspecting.wait(3)
                if inspection_fails:
                    raise ValueError("Synthetic delayed image error")
            return CameraFrameDiagnostics(
                state="ready",
                message=str(frame),
                frame_width=640,
                frame_height=480,
                face_count=1,
                faces=(
                    {
                        "x": 0.1,
                        "y": 0.1,
                        "width": 0.2,
                        "height": 0.2,
                        "acceptable": True,
                        "role": "primary",
                    },
                ),
            )

    outbox = EventOutbox(tmp_path / "camera-diagnostics.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        NeverRecognizer(),
        lambda: {},
    )
    preview = service.preview
    assert preview is not None
    monkeypatch.setattr(
        "presensi_edge_agent.service.build_camera_frame_inspector",
        lambda _config: Inspector(),
    )
    preview.note_kiosk_hint_hit()
    preview.update_status(camera_open=True)
    worker = threading.Thread(
        target=service._update_camera_diagnostics,
        args=("old frame",),
    )
    worker.start()
    capture_worker = threading.Thread(target=service._capture_loop)
    try:
        assert inspecting.wait(3)
        if gap == "pause_resume":
            service._set_camera_enabled(False)
            preview.update_status(camera_open=False)
            service._set_camera_enabled(True)
            preview.update_status(camera_open=True)
        else:
            capture_worker.start()
            assert camera_reopened.wait(3)
        finish_inspecting.set()
        worker.join(3)
        assert not worker.is_alive()

        operator = preview.status()
        kiosk = preview.kiosk_hint()
        assert operator["camera_observation"]["state"] == "unavailable"
        assert operator["camera_observation"]["message"] == "Frame kamera terputus."
        assert operator["camera_metrics"]["quality_state"] == "not_checked"
        assert kiosk["observation_fresh"] is False
        assert kiosk["faces"] == []
        assert kiosk["face_present"] is False

        # New frames remain publishable after the reconnect.
        monkeypatch.setattr(service, "_last_camera_inspection", 0.0)
        preview.note_kiosk_hint_hit()
        service._update_camera_diagnostics("new frame")
        assert preview.status()["camera_observation"]["message"] == "new frame"
        assert preview.kiosk_hint()["face_present"] is True
        assert outbox.counts() == (0, 0)
    finally:
        finish_inspecting.set()
        worker.join(3)
        service.stop()
        finish_capture.set()
        if capture_worker.ident is not None:
            capture_worker.join(3)
        outbox.close()


@pytest.mark.parametrize("recovery_status", [200, 304, 409, 503])
@pytest.mark.parametrize("inference_consumes_expiry", [False, True])
def test_conditional_gallery_refresh_recovers_if_local_lease_expires_mid_request(
    tmp_path: Path,
    recovery_status: int,
    inference_consumes_expiry: bool,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(config, models=replace(config.models, version=MODEL_VERSION))
    # Both server timestamps must already be in the past even if the mocked
    # response returns within one millisecond on a fast test worker.
    old_bundle = parse_session_cache(
        sample_bundle_payload(now=datetime.now(UTC) - timedelta(seconds=2)),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    new_payload = sample_bundle_payload(
        now=old_bundle.generated_at + timedelta(milliseconds=1),
    )
    new_session_id = uuid4()
    new_payload["session_id"] = str(new_session_id)
    received_versions: list[str | None] = []

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("Do not open a real camera")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("Do not read a real camera")

        def close(self) -> None: ...

    class NoRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("Do not run recognition")

        def reset(self) -> None: ...

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        received_versions.append(request.url.params.get("known_generated_at"))
        if len(received_versions) == 1:
            # Expire the offline lease after constructing the conditional GET;
            # inference may or may not reach the cache before the answer.
            service.cache.replace(
                replace(old_bundle, expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            if inference_consumes_expiry:
                assert service.cache.current() is None
            return httpx.Response(304)
        assert len(received_versions) == 2
        if recovery_status == 200:
            return httpx.Response(200, json=new_payload)
        return httpx.Response(recovery_status)

    outbox = EventOutbox(tmp_path / "expired-cache.sqlite3", max_pending=10)
    try:
        with httpx.Client(
            base_url="https://api.example.test", transport=httpx.MockTransport(respond)
        ) as http:
            api = CoreApiClient(
                config.api,
                DEVICE_ID,
                lambda: "synthetic-token",
                heartbeat_metadata={"model_version": MODEL_VERSION},
                client=http,
            )
            service = EdgeService(
                config,
                NoCamera(),
                api,
                outbox,
                NoRecognizer(),
                api.fetch_active_session_cache,
            )
            service.cache.replace(old_bundle)
            refreshed = service._refresh_cache()
            assert received_versions == [old_bundle.generated_at.isoformat(), None]
            assert refreshed is (recovery_status in {200, 409})
            bundle = service.cache.current()
            if recovery_status == 200:
                assert bundle is not None
                assert bundle.session_id == new_session_id
            else:
                assert bundle is None
            assert outbox.counts() == (0, 0)
    finally:
        outbox.close()


def test_attendance_uses_camera_delivery_time_across_grace_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from presensi_edge_agent import service as service_module

    monkeypatch.setenv("PRESENSI_EDGE_API_TOKEN", "synthetic-token")
    model = tmp_path / "fake-model.onnx"
    model.touch()
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        models=replace(
            config.models, yunet_path=model, sface_path=model, version=MODEL_VERSION
        ),
        recognition=replace(
            config.recognition, min_top1_similarity=0.5, min_top1_top2_margin=0.1
        ),
        preview=replace(config.preview, enabled=False),
    )
    cutoff = datetime(2026, 1, 12, 5, 15, tzinfo=UTC)
    read_time = cutoff - timedelta(milliseconds=100)
    processing_time = cutoff + timedelta(milliseconds=100)
    second_read_release = threading.Event()
    inference_stamps: list[datetime] = []
    queued: list[dict[str, object]] = []

    class ThreadClock:
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            assert tz is UTC
            if threading.current_thread().name == "edge-camera-capture":
                return read_time
            return processing_time

    class FakeCamera:
        reads = 0

        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            self.reads += 1
            if self.reads == 1:
                return True, object()
            assert second_read_release.wait(5)
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class FakeRecognizer:
        def process(
            self,
            _frame: object,
            _gallery: tuple[GalleryEntry, ...],
            captured_at: datetime,
        ) -> TrackDecision:
            inference_stamps.append(captured_at)
            return TrackDecision(
                track_id="synthetic",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched", student_id=STUDENT_ID, confidence=0.99
                ),
                observation_count=3,
            )

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "timestamp.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),
        lambda: {},
    )
    service.cache.replace(
        parse_session_cache(
            sample_bundle_payload(),
            device_id=DEVICE_ID,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )
    )
    real_enqueue = outbox.enqueue

    def capture_payload(payload: dict[str, object]) -> UUID:
        event_id = real_enqueue(payload)
        queued.append(payload)
        service.stop()
        second_read_release.set()
        return event_id

    monkeypatch.setattr(service_module, "datetime", ThreadClock)
    monkeypatch.setattr(service, "_sync_worker", service.stop_event.wait)
    monkeypatch.setattr(outbox, "enqueue", capture_payload)
    completed = threading.Event()

    def abort_if_stalled() -> None:
        if not completed.wait(5):
            service.stop()
            second_read_release.set()

    watchdog = threading.Thread(target=abort_if_stalled)
    watchdog.start()
    try:
        service.run()
    finally:
        completed.set()
        watchdog.join(5)
    assert inference_stamps == [read_time]
    assert len(queued) == 1
    assert queued[0]["occurred_at"] == read_time.isoformat()


def test_post_commit_queue_count_io_error_does_not_duplicate_attendance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    monkeypatch.setenv("PRESENSI_EDGE_API_TOKEN", "synthetic-token")
    model = tmp_path / "fake-model.onnx"
    model.touch()
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        models=replace(
            config.models, yunet_path=model, sface_path=model, version=MODEL_VERSION
        ),
        recognition=replace(
            config.recognition, min_top1_similarity=0.5, min_top1_top2_margin=0.1
        ),
        preview=replace(config.preview, enabled=False),
    )
    first_processed = threading.Event()
    close_capture = threading.Event()
    second_processed = threading.Event()
    processed: list[object] = []
    committed_ids: list[UUID] = []

    class FakeCamera:
        reads = 0

        def open(self) -> None: ...

        def read(self) -> tuple[bool, object | None]:
            self.reads += 1
            if self.reads == 1:
                return True, 1
            if self.reads == 2 and first_processed.wait(3):
                return True, 2
            close_capture.wait(3)
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class FakeRecognizer:
        def process(
            self,
            frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            processed.append(frame)
            return TrackDecision(
                track_id="synthetic-track",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched", student_id=STUDENT_ID, confidence=0.99
                ),
                observation_count=3,
            )

        def reset(self) -> None: ...

    sqlite_path = tmp_path / "postcommit.sqlite3"
    outbox = EventOutbox(sqlite_path, max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),
        lambda: {},
    )
    service.cache.replace(
        parse_session_cache(
            sample_bundle_payload(),
            device_id=DEVICE_ID,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )
    )
    process_frame = service._process_frame
    counts = outbox.counts

    def transient_count_read() -> tuple[int, int]:
        if not committed_ids:
            [already_committed] = outbox.due()
            committed_ids.append(already_committed.event_id)
            raise sqlite3.OperationalError("simulated telemetry I/O failure")
        return counts()

    def process_and_mark(frame: object, **kwargs: object) -> None:
        try:
            process_frame(frame, **kwargs)  # type: ignore[arg-type]
        finally:
            if frame == 1:
                first_processed.set()
            if frame == 2:
                second_processed.set()

    monkeypatch.setattr(outbox, "counts", transient_count_read)
    monkeypatch.setattr(service, "_process_frame", process_and_mark)
    monkeypatch.setattr(service, "_sync_worker", service.stop_event.wait)
    worker = threading.Thread(target=service.run)
    worker.start()
    try:
        assert second_processed.wait(4)
    finally:
        service.stop()
        first_processed.set()
        close_capture.set()
        worker.join(4)
    assert not worker.is_alive()
    assert processed == [1, 2]

    reopened = EventOutbox(sqlite_path, max_pending=10)
    try:
        assert len(committed_ids) == 1
        assert [event.event_id for event in reopened.due()] == committed_ids
        assert reopened.counts() == (1, 0)
    finally:
        reopened.close()


@pytest.mark.parametrize("phase", ["heartbeat", "cache", "configuration"])
def test_sync_stop_does_not_start_another_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    outbox = EventOutbox(tmp_path / "stopping.sqlite3", max_pending=10)
    persisted = outbox.enqueue(
        {
            "event_id": str(uuid4()),
            "device_id": str(DEVICE_ID),
            "session_id": str(SESSION_ID),
            "student_id": None,
            "outcome": "no_match",
            "similarity": None,
            "confidence": None,
            "margin": None,
            "liveness_passed": None,
            "liveness_score": None,
            "occurred_at": datetime.now(UTC).isoformat(),
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
        }
    )
    service = EdgeService(config, Mock(), Mock(), outbox, Mock(), lambda: {})
    calls: list[str] = []
    entered, released = Event(), Event()

    def visit(name: str) -> bool:
        calls.append(name)
        if name == phase:
            entered.set()
            assert released.wait(3)
        return True

    monkeypatch.setattr(service, "_send_heartbeat", lambda: visit("heartbeat"))
    monkeypatch.setattr(service, "_refresh_cache", lambda: visit("cache"))
    monkeypatch.setattr(
        service, "_sync_managed_configuration", lambda: visit("configuration")
    )
    with monkeypatch.context() as faults:
        due_spy = Mock(side_effect=outbox.due)
        faults.setattr(outbox, "due", due_spy)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                worker = executor.submit(service._sync_worker)
                try:
                    assert entered.wait(3)
                    service.stop()
                finally:
                    released.set()
                worker.result(timeout=3)
            phases = ["heartbeat", "cache", "configuration"]
            assert calls == phases[: phases.index(phase) + 1]
            due_spy.assert_not_called()
            faults.undo()
            assert [event.event_id for event in outbox.due()] == [persisted]
        finally:
            outbox.close()


def test_failed_queue_telemetry_does_not_block_heartbeat_or_attendance_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(config, models=replace(config.models, version=MODEL_VERSION))
    paths: list[str] = []
    heartbeats: list[dict[str, object]] = []
    delivered: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        paths.append(endpoint)
        if endpoint == "device-heartbeat":
            heartbeats.append(json.loads(request.content))
            return httpx.Response(200, json={})
        if endpoint == "active-session-cache":
            return httpx.Response(200, json=sample_bundle_payload())
        if endpoint == "runtime-configuration":
            return httpx.Response(200, json={"revision": 0, "camera_enabled": True})
        assert endpoint == "recognition-events"
        payload = json.loads(request.content)
        delivered.append(payload["event_id"])
        return httpx.Response(200, json=_synthetic_core_ack(payload))

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical cameras")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical cameras")

        def close(self) -> None: ...

    class NoRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("No live recognition")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "heartbeat-queue.sqlite3", max_pending=10)
    try:
        event_id = outbox.enqueue(
            event_payload(
                TrackDecision(
                    track_id="synthetic",
                    state="accepted",
                    decision=RecognitionDecision(
                        outcome="matched", student_id=STUDENT_ID, confidence=0.99
                    ),
                    observation_count=3,
                ),
                device_id=DEVICE_ID,
                session_id=SESSION_ID,
                occurred_at=datetime.now(UTC),
                model_name=MODEL_NAME,
                model_version=MODEL_VERSION,
                liveness_required=False,
                liveness_enabled=False,
                min_live_score=None,
            )
        )
        with httpx.Client(
            base_url="https://api.example.test", transport=httpx.MockTransport(respond)
        ) as http:
            api = CoreApiClient(
                config.api,
                DEVICE_ID,
                lambda: "synthetic-token",
                heartbeat_metadata={"model_version": MODEL_VERSION},
                client=http,
            )
            service = EdgeService(
                config,
                NoCamera(),
                api,
                outbox,
                NoRecognizer(),
                api.fetch_active_session_cache,
            )

            def fail_count_read() -> tuple[int, int]:
                raise sqlite3.OperationalError("simulated telemetry read error")

            def stop_after_first_cycle(_timeout: float) -> bool:
                service.stop()
                return True

            with monkeypatch.context() as faults:
                faults.setattr(outbox, "counts", fail_count_read)
                faults.setattr(service.stop_event, "wait", stop_after_first_cycle)
                service._sync_worker()

            assert paths == [
                "device-heartbeat",
                "active-session-cache",
                "runtime-configuration",
                "recognition-events",
            ]
            assert len(heartbeats) == 1
            assert heartbeats[0]["model_version"] == MODEL_VERSION
            assert heartbeats[0]["camera_status"] == "offline"
            assert "queue_status" not in heartbeats[0]
            assert delivered == [str(event_id)]
            assert outbox.counts() == (0, 0)

            # Normal telemetry resumes when the optional read recovers.
            service._send_heartbeat()
            assert heartbeats[1]["queue_status"] == {
                "pending_events": 0,
                "dead_letter_events": 0,
            }
    finally:
        outbox.close()


@pytest.mark.parametrize("prior_session", [False, True])
def test_buffered_frame_before_session_open_does_not_consume_new_attendance(
    tmp_path: Path,
    prior_session: bool,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        models=replace(config.models, version=MODEL_VERSION),
        recognition=replace(
            config.recognition, min_top1_similarity=0.5, min_top1_top2_margin=0.1
        ),
        preview=replace(config.preview, enabled=False),
    )
    opened_at = datetime.now(UTC) - timedelta(seconds=1)
    old_capture = opened_at - timedelta(milliseconds=1)
    new_session_id = uuid4()
    new_payload = sample_bundle_payload()
    new_payload.update(
        session_id=str(new_session_id), session_starts_at=opened_at.isoformat()
    )
    existing_ids: list[UUID] = []
    inference_frames: list[object] = []
    can_fetch_session = False

    def fetch() -> dict[str, object]:
        if not can_fetch_session:
            raise ApiCallError(404, retryable=False)
        return new_payload

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical camera")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical camera")

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class FakeRecognizer:
        def process(
            self,
            frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            inference_frames.append(frame)
            return TrackDecision(
                track_id="synthetic-same-track",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched", student_id=STUDENT_ID, confidence=0.99
                ),
                observation_count=3,
            )

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "session-opening.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        NoCamera(),
        FakeApi(),  # type: ignore[arg-type]
        outbox,
        FakeRecognizer(),
        fetch,
    )
    try:
        if prior_session:
            service.cache.replace(
                parse_session_cache(
                    sample_bundle_payload(now=opened_at - timedelta(seconds=5)),
                    device_id=DEVICE_ID,
                    model_name=MODEL_NAME,
                    model_version=MODEL_VERSION,
                )
            )
            service._process_frame("old-session", captured_at=old_capture)
            [existing_event] = outbox.due()
            assert existing_event.payload["session_id"] == str(SESSION_ID)
            existing_ids.append(existing_event.event_id)
            service._refresh_cache()
            assert service.cache.current() is None

        can_fetch_session = True
        assert service._refresh_cache()
        service._process_frame("buffered-before-open", captured_at=old_capture)
        assert outbox.counts() == (int(prior_session), 0)
        service._process_frame("first-valid-frame", captured_at=opened_at)
        service._process_frame("same-student-later", captured_at=datetime.now(UTC))

        queued = outbox.due()
        assert len(queued) == int(prior_session) + 1
        assert [event.event_id for event in queued[:-1]] == existing_ids
        assert queued[-1].payload["session_id"] == str(new_session_id)
        assert queued[-1].payload["occurred_at"] == opened_at.isoformat()
        assert "buffered-before-open" not in inference_frames
        assert "first-valid-frame" in inference_frames
    finally:
        outbox.close()


@pytest.mark.parametrize(
    ("heartbeat_cost", "events_per_cycle"),
    [(0.0, 2), (5.0, 1)],
)
def test_outbox_yields_to_overdue_control_polls_without_starving_fifo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    heartbeat_cost: float,
    events_per_cycle: int,
) -> None:
    from presensi_edge_agent import service as service_module

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        api=replace(
            config.api,
            heartbeat_interval_seconds=5,
            cache_refresh_seconds=4,
        ),
        models=replace(config.models, version=MODEL_VERSION),
        preview=replace(config.preview, enabled=False),
    )
    clock = 100.0
    requests: list[str] = []
    queued_ids: list[UUID] = []
    sent_ids: list[UUID] = []
    completed_cycles = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal clock
        endpoint = request.url.path.rsplit("/", 1)[-1]
        requests.append(endpoint)
        if endpoint == "device-heartbeat":
            clock += heartbeat_cost
            return httpx.Response(200, json={})
        if endpoint == "active-session-cache":
            return httpx.Response(200, json=sample_bundle_payload())
        if endpoint == "runtime-configuration":
            return httpx.Response(200, json={"revision": 0, "camera_enabled": True})
        assert endpoint == "recognition-events"
        clock += 2
        payload = json.loads(request.content)
        sent_ids.append(UUID(payload["event_id"]))
        return httpx.Response(200, json=_synthetic_core_ack(payload))

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical cameras")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical cameras")

        def close(self) -> None: ...

    class NoRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("No live recognition")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "delivery-fairness.sqlite3", max_pending=10)
    try:
        for _ in range(8):
            queued_ids.append(
                outbox.enqueue(
                    event_payload(
                        TrackDecision(
                            track_id="synthetic",
                            state="accepted",
                            decision=RecognitionDecision(
                                outcome="matched",
                                student_id=STUDENT_ID,
                                confidence=0.99,
                            ),
                            observation_count=3,
                        ),
                        device_id=DEVICE_ID,
                        session_id=SESSION_ID,
                        occurred_at=datetime.now(UTC),
                        model_name=MODEL_NAME,
                        model_version=MODEL_VERSION,
                        liveness_required=False,
                        liveness_enabled=False,
                        min_live_score=None,
                    )
                )
            )
        with httpx.Client(
            base_url="https://api.example.test", transport=httpx.MockTransport(respond)
        ) as http:
            api = CoreApiClient(
                config.api,
                DEVICE_ID,
                lambda: "fixture-token",
                heartbeat_metadata={"model_version": MODEL_VERSION},
                client=http,
            )
            service = EdgeService(
                config,
                NoCamera(),
                api,
                outbox,
                NoRecognizer(),
                api.fetch_active_session_cache,
            )

            def advance_cycle(timeout: float) -> bool:
                nonlocal clock, completed_cycles
                clock += timeout
                completed_cycles += 1
                if completed_cycles == 2:
                    service.stop()
                return service.stop_event.is_set()

            with monkeypatch.context() as controls:
                controls.setattr(service_module.time, "monotonic", lambda: clock)
                controls.setattr(service.stop_event, "wait", advance_cycle)
                service._sync_worker()

        assert requests == (
            [
                "device-heartbeat",
                "active-session-cache",
                "runtime-configuration",
                *(["recognition-events"] * events_per_cycle),
            ]
            * 2
        )
        assert sent_ids == queued_ids[: 2 * events_per_cycle]
        assert [event.event_id for event in outbox.due()] == queued_ids[
            2 * events_per_cycle :
        ]
    finally:
        outbox.close()


def _synthetic_gallery_with_second_template(
    second_vector: list[float],
    *,
    second_version: str = MODEL_VERSION,
    now: datetime | None = None,
) -> dict[str, object]:
    payload = sample_bundle_payload(now=now)
    payload["roster"] = [
        {
            "student_id": str(student_id),
            "student_number": f"SYN-{index}",
            "full_name": f"Synthetic {index}",
            "templates": [
                {
                    "model_name": MODEL_NAME,
                    "model_version": version,
                    "normalized": True,
                    "values": vector,
                }
            ],
        }
        for index, (student_id, vector, version) in enumerate(
            (
                (STUDENT_ID, [1.0, 0.0, 0.0], MODEL_VERSION),
                (UUID(int=1234), second_vector, second_version),
            ),
            start=1,
        )
    ]
    return payload


@pytest.mark.parametrize("scope", ["attendance", "preview"])
@pytest.mark.parametrize(
    ("vector", "version", "error"),
    [
        ([0.0, 0.99995, 0.0], MODEL_VERSION, None),
        ([0.0, 1.0], MODEL_VERSION, "dimensions"),
        ([0.0, 0.0, 0.0], MODEL_VERSION, "normalized"),
        ([0.0, 0.8, 0.0], MODEL_VERSION, "normalized"),
        ([0.0, 1.0, 0.0], "different-version", "model version"),
    ],
)
def test_edge_gallery_cache_validates_shape_and_normalization_like_central(
    scope: str,
    vector: list[float],
    version: str,
    error: str | None,
) -> None:
    parser = parse_session_cache if scope == "attendance" else parse_preview_gallery
    payload = _synthetic_gallery_with_second_template(vector, second_version=version)

    def parse_snapshot() -> SessionCacheBundle:
        return parser(
            payload,
            device_id=DEVICE_ID,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )

    if error is not None:
        with pytest.raises(CacheSchemaError, match=error):
            parse_snapshot()
        return
    bundle = parse_snapshot()
    assert len(bundle.gallery()) == 2


def test_active_cache_rejects_mixed_dimension_update_and_recovers(
    tmp_path: Path,
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(config, models=replace(config.models, version=MODEL_VERSION))
    now = datetime.now(UTC)
    snapshots = iter(
        (
            _synthetic_gallery_with_second_template(
                [0.0, 1.0, 0.0], now=now - timedelta(milliseconds=10)
            ),
            _synthetic_gallery_with_second_template(
                [0.0, 1.0], now=now - timedelta(milliseconds=5)
            ),
            _synthetic_gallery_with_second_template([0.0, 0.0, 1.0], now=now),
        )
    )

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical cameras")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical cameras")

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class NoRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("No live recognition")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "cache-shape.sqlite3", max_pending=10)
    try:
        service = EdgeService(
            config,
            NoCamera(),
            FakeApi(),
            outbox,
            NoRecognizer(),  # type: ignore[arg-type]
            lambda: next(snapshots),
        )
        assert service._refresh_cache()
        trusted = service.cache.current()
        assert trusted is not None
        assert not service._refresh_cache()
        assert service.cache.current() is trusted  # No bad install or TTL extension.
        assert service.status()["cached_template_count"] == 2
        assert service._refresh_cache()
        recovered = service.cache.current()
        assert recovered is not None
        assert recovered.generated_at == now
        assert len(recovered.gallery()) == 2
        assert outbox.counts() == (0, 0)
    finally:
        outbox.close()


def test_heartbeat_camera_readiness_tracks_frames_not_open_handle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from presensi_edge_agent import service as service_module

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(config, preview=replace(config.preview, enabled=False))
    clock = 100.0
    captured: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/device-heartbeat")
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={})

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical camera")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical camera")

        def close(self) -> None: ...

    class NoRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("No live recognition")

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "camera-health.sqlite3", max_pending=10)
    try:
        with httpx.Client(
            base_url="https://api.example.test", transport=httpx.MockTransport(respond)
        ) as http:
            api = CoreApiClient(
                config.api, DEVICE_ID, lambda: "test-token", client=http
            )
            service = EdgeService(
                config,
                NoCamera(),
                api,
                outbox,
                NoRecognizer(),
                lambda: {},
            )
            monkeypatch.setattr(service_module.time, "monotonic", lambda: clock)
            # Open handle but no first frame. Old diagnostics alone cannot
            # make the current capture feed appear online.
            service._camera_open = True
            for _ in range(20):
                service.camera_metrics.record_read_latency(18.4)
            service._send_heartbeat()

            generation = service._camera_generation
            service._publish_camera_frame(object(), camera_generation=generation)
            service._send_heartbeat()

            clock += 3.1  # A blocked camera read never closed the handle.
            service._send_heartbeat()
            service._publish_camera_frame(object(), camera_generation=generation)
            service._send_heartbeat()

            service._set_camera_enabled(False)
            service._send_heartbeat()
            service._set_camera_enabled(True)
            # Late result from the old read after the reconnect command.
            service._publish_camera_frame(object(), camera_generation=generation)
            service._send_heartbeat()

            service._publish_camera_frame(
                object(), camera_generation=service._camera_generation
            )
            service._send_heartbeat()
        assert [payload["camera_status"] for payload in captured] == [
            "offline",
            "online",
            "offline",
            "online",
            "disabled",
            "offline",
            "online",
        ]
        assert [payload["latency_summary"] is not None for payload in captured] == [
            False,
            True,
            False,
            True,
            False,
            False,
            True,
        ]
    finally:
        outbox.close()


@pytest.mark.parametrize("overlay_in_progress", [False, True])
def test_camera_pause_hides_live_identity_before_capture_loop_can_react(
    tmp_path: Path,
    overlay_in_progress: bool,
) -> None:
    import threading
    from collections.abc import Iterator

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        recognition=replace(
            config.recognition, min_top1_similarity=0.5, min_top1_top2_margin=0.1
        ),
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    looking_up_display_name = threading.Event()
    finish_lookup = threading.Event()
    recognize_finished = False
    errors: list[BaseException] = []

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical camera")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical camera")

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class ControlledRoster(tuple[CachedStudent, ...]):
        def __iter__(self) -> Iterator[CachedStudent]:
            nonlocal recognize_finished
            if recognize_finished:
                recognize_finished = False
                looking_up_display_name.set()
                assert finish_lookup.wait(3)
            return super().__iter__()

    class Recognizer:
        def process(
            self,
            _frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            nonlocal recognize_finished
            recognize_finished = overlay_in_progress
            return TrackDecision(
                track_id="synthetic",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched", student_id=STUDENT_ID, confidence=0.99
                ),
                observation_count=3,
            )

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "paused-preview.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        NoCamera(),
        FakeApi(),
        outbox,  # type: ignore[arg-type]
        Recognizer(),
        lambda: {},
    )
    service.cache.replace(replace(bundle, students=ControlledRoster(bundle.students)))
    preview = service.preview
    assert preview is not None
    service._camera_open = True
    preview.update_status(camera_open=True)
    generation = service._camera_generation

    def publish_detection() -> None:
        try:
            service._process_frame(object(), camera_generation=generation)
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=publish_detection)
    worker.start()
    try:
        if overlay_in_progress:
            assert looking_up_display_name.wait(3)
        else:
            worker.join(3)
            assert preview.status()["display_name"] == "Synthetic Student"
        # The capture loop has not yet gotten back from its read to close
        # the handle. The control response should still update the preview.
        service._set_camera_enabled(False)
        finish_lookup.set()
        worker.join(3)
        assert not worker.is_alive()
        assert errors == []
        status = preview.status()
        assert status["camera_open"] is False
        assert status["recognition_state"] == "camera_disabled"
        assert status["display_name"] is None
        assert outbox.counts() == (int(not overlay_in_progress), 0)
    finally:
        finish_lookup.set()
        worker.join(3)
        outbox.close()


@pytest.mark.parametrize(
    "late_driver_result",
    ["open", "read_success", "read_failure", "read_failure_resume"],
)
def test_obsolete_camera_driver_completion_cannot_publish_status_or_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    late_driver_result: str,
) -> None:
    import threading

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(config, camera=replace(config.camera, reconnect_seconds=7.0))
    operation_started = threading.Event()
    release_operation = threading.Event()
    next_read_started = threading.Event()
    driver_settled = threading.Event()
    release_cleanup = threading.Event()
    wait_delays: list[float] = []
    published_frames: list[object] = []
    read_latencies: list[float] = []
    errors: list[BaseException] = []

    class FakeCamera:
        opens = 0
        reads = 0

        def open(self) -> None:
            self.opens += 1
            if self.opens == 1 and late_driver_result == "open":
                operation_started.set()
                assert release_operation.wait(3)

        def read(self) -> tuple[bool, object | None]:
            self.reads += 1
            if self.reads == 1 and late_driver_result != "open":
                operation_started.set()
                assert release_operation.wait(3)
                if late_driver_result.startswith("read_failure"):
                    return False, None
                return True, "obsolete frame"
            next_read_started.set()
            driver_settled.set()
            assert release_cleanup.wait(3)
            return False, None

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class NeverRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("No live recognition")

        def reset(self) -> None: ...

    camera = FakeCamera()
    outbox = EventOutbox(tmp_path / "obsolete-camera-driver.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        camera,
        FakeApi(),
        outbox,  # type: ignore[arg-type]
        NeverRecognizer(),
        lambda: {},
    )
    preview = service.preview
    assert preview is not None
    monkeypatch.setattr(service.camera_metrics, "record_frame", published_frames.append)
    monkeypatch.setattr(
        service.camera_metrics,
        "record_read_latency",
        read_latencies.append,
    )

    def observe_wait(timeout: float) -> bool:
        wait_delays.append(timeout)
        driver_settled.set()
        release_cleanup.wait(3)
        return service.stop_event.is_set()

    monkeypatch.setattr(service.stop_event, "wait", observe_wait)

    def capture() -> None:
        try:
            service._capture_loop()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=capture)
    worker.start()
    try:
        assert operation_started.wait(3)
        service._set_camera_enabled(False)
        if late_driver_result != "read_failure":
            service._set_camera_enabled(True)
        release_operation.set()

        assert driver_settled.wait(3)
        if late_driver_result == "read_failure":
            assert preview.status()["recognition_state"] == "camera_disabled"
            assert wait_delays == [0.25]
        else:
            assert next_read_started.is_set()
            assert wait_delays == []
            assert preview.status()["recognition_state"] == "starting"
            if late_driver_result in {"open", "read_failure_resume"}:
                assert camera.opens == 2  # Stale handle was closed, then reopened.
        assert published_frames == []
        assert read_latencies == []
        assert outbox.counts() == (0, 0)
        assert errors == []
    finally:
        service.stop()
        release_operation.set()
        release_cleanup.set()
        worker.join(3)
        assert not worker.is_alive()
        outbox.close()


@pytest.mark.parametrize("stale_probe_fails", [False, True])
def test_camera_pause_does_not_complete_calibration_from_an_old_frame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stale_probe_fails: bool,
) -> None:
    import threading

    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    bundle = parse_session_cache(
        sample_bundle_payload(),
        device_id=DEVICE_ID,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
    )
    old_probe_in_progress = threading.Event()
    finish_old_probe = threading.Event()
    errors: list[BaseException] = []

    class NoCamera:
        def open(self) -> None:
            raise AssertionError("No physical camera")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical camera")

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class NoRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("Calibration must never run attendance inference")

        def reset(self) -> None: ...

    class CalibrationProbe:
        def process(
            self,
            frame: object,
            _gallery: tuple[GalleryEntry, ...],
            _captured_at: datetime,
        ) -> TrackDecision:
            if frame == "old":
                old_probe_in_progress.set()
                assert finish_old_probe.wait(3)
                if stale_probe_fails:
                    raise ValueError("synthetic interrupted inference")
            return TrackDecision(
                track_id="synthetic-calibration",
                state="accepted",
                decision=RecognitionDecision(
                    outcome="matched",
                    student_id=STUDENT_ID,
                    confidence=0.97,
                    margin=0.2,
                ),
                observation_count=3,
            )

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "calibration-interruption.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        NoCamera(),
        FakeApi(),
        outbox,  # type: ignore[arg-type]
        NoRecognizer(),
        lambda: {},
    )
    monkeypatch.setattr(service, "_create_calibration_recognizer", CalibrationProbe)
    service.cache.replace(bundle)
    preview = service.preview
    assert preview is not None
    service._process_frame("sync")
    service._camera_open = True
    preview.update_status(camera_open=True)
    student_id = str(STUDENT_ID)
    assert preview.request_calibration_sample("genuine", student_id) is None
    preview.complete_calibration_sample(
        top1_similarity=0.8,
        top1_top2_margin=0.1,
        expected_identity_match=True,
    )
    assert preview.request_calibration_sample("genuine", student_id) is None
    old_generation = service._camera_generation

    def run_old_probe() -> None:
        try:
            service._process_frame("old", camera_generation=old_generation)
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run_old_probe)
    worker.start()
    try:
        assert old_probe_in_progress.wait(3)
        service._set_camera_enabled(False)
        paused = preview.status()["calibration"]
        assert isinstance(paused, dict)
        assert paused["sample_pending"] is False
        assert paused["genuine"]["sample_count"] == 1
        assert "Kamera" in paused["last_result"]["message"]

        service._set_camera_enabled(True)
        assert preview.request_calibration_sample("genuine", student_id) is None
        finish_old_probe.set()
        worker.join(3)
        assert not worker.is_alive()
        assert errors == []

        resumed = preview.status()["calibration"]
        assert isinstance(resumed, dict)
        assert resumed["sample_pending"] is True
        assert resumed["genuine"]["sample_count"] == 1
        service._process_frame("new", camera_generation=service._camera_generation)
        completed = preview.status()["calibration"]
        assert isinstance(completed, dict)
        assert completed["sample_pending"] is False
        assert completed["genuine"]["sample_count"] == 2
        assert outbox.counts() == (0, 0)
    finally:
        finish_old_probe.set()
        worker.join(3)
        outbox.close()


def test_startup_keeps_camera_disabled_when_core_control_arrives_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    monkeypatch.setenv("PRESENSI_EDGE_API_TOKEN", "synthetic-token")
    model = tmp_path / "fake-model.onnx"
    model.touch()
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        models=replace(
            config.models, yunet_path=model, sface_path=model, version=MODEL_VERSION
        ),
    )
    control_applied = threading.Event()
    capture_started = threading.Event()
    errors: list[BaseException] = []

    class NoCamera:
        calls: list[str] = []

        def open(self) -> None:
            self.calls.append("open")
            raise AssertionError("Disabled camera must never open")

        def read(self) -> tuple[bool, object | None]:
            self.calls.append("read")
            raise AssertionError("Disabled camera must never read")

        def close(self) -> None: ...

    class FakeApi:
        def fetch_runtime_configuration(self) -> dict[str, object]:
            return {"revision": 0, "camera_enabled": False}

        def report_runtime_configuration(self, **_kwargs: object) -> None: ...

        def close(self) -> None: ...

    class NoRecognizer:
        def process(self, *_args: object, **_kwargs: object) -> TrackDecision:
            raise AssertionError("Calibration has not started")

        def reset(self) -> None: ...

    camera = NoCamera()
    outbox = EventOutbox(tmp_path / "startup-camera-paused.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        camera,
        FakeApi(),
        outbox,  # type: ignore[arg-type]
        NoRecognizer(),
        lambda: {},
    )
    preview = service.preview
    assert preview is not None
    real_capture = service._capture_loop

    def apply_control_first() -> None:
        service._sync_managed_configuration()
        control_applied.set()
        service.stop_event.wait()

    def start_preview_after_control() -> None:
        assert control_applied.wait(3)
        assert preview.status()["recognition_state"] == "camera_disabled"

    def capture() -> None:
        capture_started.set()
        real_capture()

    def run() -> None:
        try:
            service.run()
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(service, "_sync_worker", apply_control_first)
    monkeypatch.setattr(preview, "start", start_preview_after_control)
    monkeypatch.setattr(service, "_capture_loop", capture)
    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert capture_started.wait(3)
        status = preview.status()
        assert status["camera_open"] is False
        assert status["recognition_state"] == "camera_disabled"
        assert camera.calls == []
        assert errors == []
    finally:
        service.stop()
        worker.join(3)
        assert not worker.is_alive()


@pytest.mark.parametrize("race", ["buffered", "inference", "before_enqueue"])
def test_camera_test_lease_discards_attendance_across_both_transitions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    race: str,
) -> None:
    from presensi_edge_agent import service as service_module

    config = load_config(
        EXAMPLE_CONFIG,
        environ={
            "PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID),
            "PRESENSI_EDGE_MIN_TOP1_SIMILARITY": "0.65",
            "PRESENSI_EDGE_MIN_TOP1_TOP2_MARGIN": "0.2",
        },
    )
    matched = TrackDecision(
        track_id="synthetic-test",
        state="accepted",
        decision=RecognitionDecision(
            outcome="matched", student_id=STUDENT_ID, confidence=0.99
        ),
        observation_count=3,
    )
    calls = 0
    transition_done = False

    def transition() -> None:
        nonlocal transition_done
        assert preview is not None
        assert not transition_done
        transition_done = True
        preview._open_session("temporary-test", camera_test=True)
        preview._close_session("temporary-test")

    class FakeCamera:
        def open(self) -> None:
            raise AssertionError("No physical camera")

        def read(self) -> tuple[bool, object | None]:
            raise AssertionError("No physical camera")

        def close(self) -> None: ...

    class FakeApi:
        def close(self) -> None: ...

    class Recognizer:
        def process(
            self,
            frame: object,
            gallery: tuple[GalleryEntry, ...],
            captured_at: datetime,
        ) -> TrackDecision:
            nonlocal calls
            calls += 1
            if race == "inference" and not transition_done:
                transition()
            return matched

        def reset(self) -> None: ...

    outbox = EventOutbox(tmp_path / "camera-test-mode.sqlite3", max_pending=10)
    service = EdgeService(
        config,
        FakeCamera(),
        FakeApi(),
        outbox,
        Recognizer(),  # type: ignore[arg-type]
        lambda: {},
    )
    service.cache.replace(
        parse_session_cache(
            sample_bundle_payload(),
            device_id=DEVICE_ID,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )
    )
    preview = service.preview
    assert preview is not None
    try:
        if race == "before_enqueue":
            original = service_module.event_payload

            def create_event(*args: object, **kwargs: object) -> dict[str, object]:
                payload = original(*args, **kwargs)  # type: ignore[arg-type]
                if not transition_done:
                    transition()
                return payload

            monkeypatch.setattr(service_module, "event_payload", create_event)
        if race == "buffered":
            preview._open_session("first-test", camera_test=True)
            lease_epoch, _ = service._attendance_state()
            service._process_frame(object(), attendance_epoch=lease_epoch)
            assert calls == 0
            preview._close_session("first-test")
            service._process_frame(object(), attendance_epoch=lease_epoch)
            assert calls == 0
        else:
            service._process_frame(object())
            assert transition_done
        assert outbox.counts() == (0, 0)
        service._process_frame(object())
        assert outbox.counts() == (1, 0)
    finally:
        outbox.close()


def test_identity_preview_uses_separate_calibrated_gallery_and_never_enqueues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = load_config(
        EXAMPLE_CONFIG, environ={"PRESENSI_EDGE_DEVICE_ID": str(DEVICE_ID)}
    )
    config = replace(
        config,
        recognition=replace(
            config.recognition, min_top1_similarity=0.5, min_top1_top2_margin=0.1
        ),
    )
    payload = sample_bundle_payload(model_version=config.models.version)
    roster = payload["roster"]
    assert isinstance(roster, list)
    roster[0]["class_names"] = ["Synthetic Class"]
    api = Mock()
    api.fetch_identity_preview_gallery.return_value = payload
    attendance = Mock()
    diagnostic = Mock()
    diagnostic.process.return_value = TrackDecision(
        track_id="identity",
        state="accepted",
        decision=RecognitionDecision(
            outcome="matched", student_id=STUDENT_ID, confidence=0.95, margin=0.1
        ),
        observation_count=1,
    )
    outbox = EventOutbox(tmp_path / "identity-preview.sqlite3", max_pending=10)
    service = EdgeService(config, Mock(), api, outbox, attendance, lambda: {})
    assert service.preview is not None
    try:
        service.preview._open_identity_session("synthetic-lease", "synthetic-operator")
        monkeypatch.setattr(service, "_create_identity_recognizer", lambda: diagnostic)
        service._refresh_identity_gallery()
        service._process_identity_frame(object())
        assert service.preview._identity_candidate == {
            "display_name": "Synthetic Student",
            "student_number": "SYN-01",
            "class_names": ["Synthetic Class"],
        }
        assert "identity_candidate" not in service.preview.status()
        attendance.process.assert_not_called()
        assert outbox.counts()[0] == 0
        service.preview._close_session("synthetic-lease")
        service._refresh_identity_gallery()
        assert service._identity_snapshot is None
        assert service.preview._identity_candidate is None
    finally:
        outbox.close()
